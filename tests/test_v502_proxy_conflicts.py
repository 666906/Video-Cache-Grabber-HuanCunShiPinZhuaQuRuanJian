# -*- coding: utf-8 -*-
"""v5.0.2：显式代理模式与旧策略代码的冲突修复回归测试。

覆盖：
  · 原生站点提取器 _Ctx.proxy_for 不再对国内站点强制直连（全部走上游模式下必须走上游）
  · 抖音分享页/原片/详情接口按显式代理模式出站，worker 下发 cfg 与上游
  · 全部走上游模式没有上游时：链接下载/探测直接报错，不静默直连
  · 全部走上游模式启动/热切换绝不回退直连，失效时停服并恢复普通联网
  · 智能分流保留原有“回退直连 + 不反复刷新”行为
"""
import json
import subprocess
import threading
import urllib.request
from types import SimpleNamespace

import pytest

import app_core as core
import capture_addon as ca
import douyin_share as ds
import site_extractors as se
import vc_cli


def _cfg(tmp_path, **kw):
    cfg = dict(core.DEFAULT_CONFIG, port=18080, language="zh",
               save_dir=str(tmp_path), link_dir=str(tmp_path))
    cfg.update(kw)
    return cfg


# ----------------------------------------------------------------------
# 1. 原生提取器 _Ctx 代理不再覆盖显式模式
# ----------------------------------------------------------------------
def test_site_extract_ctx_proxy_for_honors_explicit_proxy():
    assert se._Ctx(site_id="douyin", proxy="http://up:7890").proxy_for() == "http://up:7890"
    assert se._Ctx(site_id="bilibili", proxy="http://up:7890").proxy_for() == "http://up:7890"
    assert se._Ctx(site_id="youtube", proxy="http://up:7890").proxy_for() == "http://up:7890"
    # 智能分流下调用方对国内站点传空串 -> 仍然直连
    assert se._Ctx(site_id="douyin", proxy="").proxy_for() == ""
    assert se._Ctx(site_id="youtube", proxy="").proxy_for() == ""
    assert se._Ctx().proxy_for() == ""


def test_site_extract_ctx_http_opener_uses_proxy_when_given(monkeypatch):
    seen = []

    def fake_build_opener(*handlers):
        seen.append(handlers)
        return object()

    monkeypatch.setattr(se.urllib.request, "build_opener", fake_build_opener)
    ctx = se._Ctx(site_id="douyin", proxy="http://up:7890")
    ctx.http()
    proxies = [h.proxies for h in seen[-1] if isinstance(h, urllib.request.ProxyHandler)]
    assert proxies and proxies[0].get("https") == "http://up:7890"
    ctx2 = se._Ctx(site_id="douyin", proxy="")
    ctx2.http()
    proxies2 = [h.proxies for h in seen[-1] if isinstance(h, urllib.request.ProxyHandler)]
    assert proxies2 == [{}]


# ----------------------------------------------------------------------
# 2. 链接代理解析（resolve_link_proxy）
# ----------------------------------------------------------------------
def test_resolve_link_proxy_three_modes(monkeypatch, tmp_path):
    cfg = _cfg(tmp_path, proxy_mode="smart")
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": "http://up:7890"})
    assert core.resolve_link_proxy("https://www.douyin.com/video/1", cfg) == ("", "")
    assert core.resolve_link_proxy("https://www.youtube.com/watch?v=1", cfg) == ("http://up:7890", "")

    cfg["proxy_mode"] = "direct"
    assert core.resolve_link_proxy("https://www.youtube.com/watch?v=1", cfg) == ("", "")

    cfg["proxy_mode"] = "upstream"
    assert core.resolve_link_proxy("https://www.douyin.com/video/1", cfg) == ("http://up:7890", "")
    assert core.resolve_link_proxy("https://www.bilibili.com/video/BV1xx", cfg) == ("http://up:7890", "")
    # 本机/局域网任何模式都直连
    assert core.resolve_link_proxy("http://127.0.0.1:18080/a.mp4", cfg) == ("", "")

    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": ""})
    proxy, err = core.resolve_link_proxy("https://www.douyin.com/video/1", cfg)
    assert proxy == "" and "全部走上游" in err
    # 智能分流没有上游时保持旧行为：空串（由站点自行直连/失败），不报错
    cfg["proxy_mode"] = "smart"
    assert core.resolve_link_proxy("https://www.youtube.com/watch?v=1", cfg) == ("", "")


def test_run_link_download_refuses_direct_when_upstream_missing(monkeypatch, tmp_path):
    cfg = _cfg(tmp_path, proxy_mode="upstream")
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": ""})
    called = []
    monkeypatch.setattr(core, "_run_link_download_impl",
                        lambda *a, **k: (called.append(1) or (False, "", "")))
    lines = []
    ok, msg, path = core.run_link_download("https://www.douyin.com/video/1", cfg, on_line=lines.append)
    assert ok is False and path == ""
    assert "全部走上游" in msg and "全部走上游" in (lines[0] if lines else "")
    assert called == []


# ----------------------------------------------------------------------
# 3. 抖音分享页/原片/worker 代理链路
# ----------------------------------------------------------------------
def test_douyin_share_active_proxy_follows_env(monkeypatch):
    monkeypatch.setenv("DY_PROXY_MODE", "smart")
    monkeypatch.setenv("DY_UPSTREAM_PROXY", "http://up:7890")
    assert ds._active_proxy_for("https://www.douyin.com/video/1") == ""
    assert ds._active_proxy_for("https://www.iesdouyin.com/share/video/1/") == ""
    monkeypatch.setenv("DY_PROXY_MODE", "upstream")
    assert ds._active_proxy_for("https://www.douyin.com/video/1") == "http://up:7890"
    assert ds._active_proxy_for("https://www.iesdouyin.com/share/video/1/") == "http://up:7890"
    assert ds._active_proxy_for("http://127.0.0.1:18080/a.mp4") == ""
    monkeypatch.setenv("DY_PROXY_MODE", "direct")
    assert ds._active_proxy_for("https://www.douyin.com/video/1") == ""
    monkeypatch.setenv("DY_UPSTREAM_PROXY", "")
    monkeypatch.setenv("DY_PROXY_MODE", "upstream")
    assert ds._active_proxy_for("https://www.douyin.com/video/1") == ""


def test_douyin_share_opener_and_share_item_use_proxy(monkeypatch):
    ctx = ds._ssl_context()
    up_opener = ds._build_url_opener("http://up:7890", ctx)
    ups = [h.proxies for h in up_opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert ups and ups[0].get("http") == "http://up:7890" and ups[0].get("https") == "http://up:7890"
    direct_opener = ds._build_url_opener("", ctx)
    dhs = [h.proxies for h in direct_opener.handlers
           if isinstance(h, urllib.request.ProxyHandler) and h.proxies]
    assert dhs == []  # 直连 opener 不含任何代理（且已屏蔽环境代理）

    seen = {}

    def fake_http_get_text(url, log=None, limit=2_000_000, timeout=15, proxy=None):
        seen["proxy"] = proxy
        return "", "<html></html>"

    monkeypatch.setattr(ds, "_http_get_text", fake_http_get_text)
    with pytest.raises(RuntimeError):
        ds._douyin_share_item("123456789012345678", proxy="http://up:7890")
    assert seen["proxy"] == "http://up:7890"


def test_run_douyin_worker_passes_mode_and_upstream_env(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "WORKER_DOWNLOAD", __file__)
    monkeypatch.setattr(core, "shutdown_requested", lambda: False)
    monkeypatch.setattr(core, "_link_cookie_header", lambda url: "")
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("http://up:7890", ""))
    captured = {}

    def fake_spawn(cmd, **kw):
        captured["env"] = dict(kw.get("env") or {})
        raise RuntimeError("stop-after-capture")

    monkeypatch.setattr(core, "_spawn_process", fake_spawn)
    cfg = _cfg(tmp_path, proxy_mode="upstream")
    handled, ok, msg, path = core._run_douyin_worker(
        "https://v.douyin.com/abc/", str(tmp_path), lambda s: None, None,
        threading.Event(), None, cfg=cfg)
    assert handled is False and ok is False
    assert captured["env"]["DY_PROXY_MODE"] == "upstream"
    assert captured["env"]["DY_UPSTREAM_PROXY"] == "http://up:7890"


def test_douyin_worker_refuses_when_upstream_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "WORKER_DOWNLOAD", __file__)
    monkeypatch.setattr(core, "shutdown_requested", lambda: False)
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", "缺少上游代理"))
    spawned = []
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: spawned.append(1))
    handled, ok, msg, path = core._run_douyin_worker(
        "https://v.douyin.com/abc/", str(tmp_path), lambda s: None, None,
        threading.Event(), None, cfg=_cfg(tmp_path, proxy_mode="upstream"))
    assert handled is True and ok is False and "缺少上游代理" in msg
    assert spawned == []


# ----------------------------------------------------------------------
# 4. 全部走上游模式：启动/热切换绝不静默回退直连
# ----------------------------------------------------------------------
def test_start_capture_upstream_missing_proxy_refuses(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "_is_douyin_exe", lambda p: True)
    monkeypatch.setattr(core, "_is_bili_exe", lambda p: False)
    monkeypatch.setattr(core, "detect_browsers", lambda: {})
    monkeypatch.setattr(core, "selected_browsers", lambda c: [])
    monkeypatch.setattr(core, "validate_config", lambda *a, **k: [])
    monkeypatch.setattr(core, "_runtime_missing", lambda *a, **k: [])
    monkeypatch.setattr(core, "ensure_dirs", lambda c: None)
    monkeypatch.setattr(core, "save_runtime_settings", lambda c: None)
    monkeypatch.setattr(core, "snapshot", lambda c: {"running": False, "mitm_pids": []})
    monkeypatch.setattr(core, "_port_free", lambda p: True)
    monkeypatch.setattr(core, "clean_system_proxy", lambda p, log=None: (False, []))
    monkeypatch.setattr(core, "detect_upstream_proxy",
                        lambda p=None: {"url": "", "stale": False, "desc": "未检测到外部网络代理"})
    launches = []
    monkeypatch.setattr(core, "_launch_mitm_worker", lambda *a, **k: launches.append(a) or (True, "", None))
    cfg = _cfg(tmp_path, proxy_mode="upstream", browser_capture=False, bili_capture=False)
    ok, msg = core.start_capture(cfg, lambda s: None)
    assert ok is False and "全部走上游" in msg
    assert launches == []


def test_refresh_capture_stops_instead_of_direct_when_upstream_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "UPSTREAM_FALLBACK", str(tmp_path / "fb.json"))
    state = {"mode": "smart", "upstream": "http://up:7890", "router_port": 0}
    launched, killed, cleaned, aux = [], [], [], []
    monkeypatch.setattr(core, "snapshot", lambda cfg: {
        "running": True, "mitm_pids": [111], "browser_worker_pids": [222],
        "watchdog_pids": [], "douyin_watcher_pids": [],
    })
    monkeypatch.setattr(core, "active_mitm_state", lambda port: dict(state))
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": ""})
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "_kill_pids", lambda pids, timeout=3.0: killed.extend(pids))
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)
    monkeypatch.setattr(core, "_cleanup_proxy", lambda *a, **k: cleaned.append(1))
    monkeypatch.setattr(core, "_launch_mitm_worker", lambda cfg, up, log: launched.append(up) or (True, "", None))
    monkeypatch.setattr(core, "test_proxy_https", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(core, "_ensure_aux", lambda *a, **k: aux.append(1) or True)
    cfg = _cfg(tmp_path, proxy_mode="upstream", browser_capture=False, bili_capture=False)
    ok, msg = core.refresh_capture_upstream(cfg, lambda s: None)
    assert ok is False and "全部走上游" in msg
    assert launched == [] and cleaned and 111 in killed and 222 in killed
    assert aux == []


def test_refresh_capture_upstream_broken_never_falls_back_direct(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "UPSTREAM_FALLBACK", str(tmp_path / "fb.json"))
    state = {"mode": "smart", "upstream": "", "router_port": 0}
    launched, cleaned = [], []
    monkeypatch.setattr(core, "snapshot", lambda cfg: {
        "running": True, "mitm_pids": [111], "browser_worker_pids": [],
        "watchdog_pids": [], "douyin_watcher_pids": [],
    })
    monkeypatch.setattr(core, "active_mitm_state", lambda port: dict(state))
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": "http://up:7890"})
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "_kill_pids", lambda *a, **k: None)
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)
    monkeypatch.setattr(core, "_cleanup_proxy", lambda *a, **k: cleaned.append(1))
    monkeypatch.setattr(core, "_launch_mitm_worker", lambda cfg, up, log: launched.append(up) or (True, "", None))
    monkeypatch.setattr(core, "test_proxy_https", lambda *a, **k: (False, "节点不通"))
    cfg = _cfg(tmp_path, proxy_mode="upstream", browser_capture=False, bili_capture=False)
    ok, msg = core.refresh_capture_upstream(cfg, lambda s: None)
    assert ok is False and launched == ["http://up:7890"]  # 只试期望上游，绝不追加直连
    assert cleaned and "恢复普通联网" in msg


# ----------------------------------------------------------------------
# 5. CLI 与 addon
# ----------------------------------------------------------------------
def test_cli_probe_upstream_missing_proxy_returns_error(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": ""})
    run = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: run.append(1))
    cfg = _cfg(tmp_path, proxy_mode="upstream")
    data, err = vc_cli._probe_url("https://www.douyin.com/video/1", cfg)
    assert data is None and "全部走上游" in err and run == []

    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": "http://up:7890"})
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = list(cmd)
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    data, err = vc_cli._probe_url("https://www.douyin.com/video/1", cfg)
    assert err == "" and seen["cmd"][seen["cmd"].index("--proxy") + 1] == "http://up:7890"


def test_capture_addon_proxy_local_and_upstream(monkeypatch):
    monkeypatch.setenv("DY_PROXY_MODE", "upstream")
    monkeypatch.setenv("DY_UPSTREAM_PROXY", "http://up:7890")
    assert ca._probe_proxy_for("http://127.0.0.1:18080/x.mp4") == ""
    assert ca._probe_proxy_for("https://upos-sz-mirrorcos.bilivideo.com/x.m4s") == ""
    assert ca._probe_proxy_for("https://www.bilibili.com/video/BV1xx") == ""
    assert ca._probe_proxy_for("https://www.youtube.com/watch?v=1") == "http://up:7890"