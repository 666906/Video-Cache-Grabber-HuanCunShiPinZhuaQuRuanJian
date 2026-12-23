# -*- coding: utf-8 -*-
"""v5.2.6：客户端自动保存与网页视频拆分后的独立开关与后端生命周期回归。"""
import app_core as core


def _cfg(tmp_path, **kw):
    save = tmp_path / "save"
    link = tmp_path / "link"
    save.mkdir(exist_ok=True)
    link.mkdir(exist_ok=True)
    cfg = dict(core.DEFAULT_CONFIG, douyin_exe="", bili_exe="", bili_capture=False,
               browser_capture=False, browser_edge=False, browser_chrome=False,
               use_watchdog=False, port=18085, save_dir=str(save), link_dir=str(link),
               language="zh")
    cfg.update(kw)
    return cfg


def _snapshot_stub(monkeypatch, cfg, bili_running=False):
    def fake_snapshot(c):
        has_bili = bool(c.get("bili_capture")) and core._is_bili_exe(c.get("bili_exe") or "")
        return {
            "running": False, "listening": False, "mitm_pids": [], "mitm_worker_ports": [],
            "watchdog_pids": [], "douyin_watcher_pids": [], "browser_worker_pids": [],
            "douyin_all": 0, "douyin_main": 0, "douyin_proxied": 0, "douyin_proxy_ports": [],
            "browser_proxied": 0, "browser_worker": False, "proxy_risky": False,
            "bili": {"installed": has_bili, "exe": c.get("bili_exe", ""),
                     "watching": bool(has_bili and bili_running), "running": bool(bili_running)},
        }

    monkeypatch.setattr(core, "snapshot", fake_snapshot)
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": "", "chrome": ""})
    monkeypatch.setattr(core, "_runtime_missing", lambda cfg=None: [])
    monkeypatch.setattr(core, "ensure_dirs", lambda c: None)
    monkeypatch.setattr(core, "save_runtime_settings", lambda c: None)
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "_port_free", lambda p: True)
    monkeypatch.setattr(core, "kill_aux", lambda *a, **k: None)
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)
    monkeypatch.setattr(core, "clean_system_proxy", lambda p, log=None: (False, []))
    monkeypatch.setattr(core, "detect_upstream_proxy",
                        lambda p=None: {"url": "", "stale": False, "source": "", "desc": "直连"})
    monkeypatch.setattr(core, "_launch_mitm_worker",
                        lambda c, up, log=None: (True, "", type("P", (), {"pid": 555})()))
    monkeypatch.setattr(core, "ensure_ca_trusted", lambda log=None: (True, "证书测试"))
    monkeypatch.setattr(core, "test_proxy_https", lambda p, *a, **k: (True, "HTTPS 自检通过 (200)"))
    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "douyin_proxied_on_port", lambda c: False)
    monkeypatch.setattr(core, "count_estab", lambda p: 0)
    monkeypatch.setattr(core, "_ensure_aux", lambda c, log=None, start_ts=None: True)
    monkeypatch.setattr(core.time, "sleep", lambda s: None)


def test_douyin_capture_default_and_backward_compatible_load(tmp_path):
    assert core.DEFAULT_CONFIG["douyin_capture"] is True
    p = tmp_path / "config.json"
    p.write_text('{"port": 8082}', encoding="utf-8")
    assert core.load_config(str(p))["douyin_capture"] is True
    p.write_text('{"douyin_capture": false}', encoding="utf-8")
    assert core.load_config(str(p))["douyin_capture"] is False


def test_config_roundtrip_preserves_independent_flags(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.json"
    monkeypatch.setattr(core, "CONFIG", str(cfg_path))
    cfg = _cfg(tmp_path, douyin_capture=False, bili_capture=True,
               browser_capture=True, browser_edge=False, browser_chrome=True)
    core.save_config(cfg, str(cfg_path))
    loaded = core.load_config(str(cfg_path))
    assert loaded["douyin_capture"] is False
    assert loaded["bili_capture"] is True
    assert loaded["browser_capture"] is True
    assert loaded["browser_edge"] is False and loaded["browser_chrome"] is True


def test_douyin_capture_enabled_requires_switch_and_valid_exe(tmp_path):
    d = tmp_path / "douyin.exe"
    d.write_bytes(b"")
    assert core.douyin_capture_enabled({"douyin_capture": True, "douyin_exe": str(d)}) is True
    assert core.douyin_capture_enabled({"douyin_capture": False, "douyin_exe": str(d)}) is False
    assert core.douyin_capture_enabled({"douyin_capture": True, "douyin_exe": ""}) is False
    assert core.douyin_capture_enabled({"douyin_exe": str(d)}) is True  # 旧配置缺键默认开启


def test_has_capture_target_respects_each_split_switch(tmp_path, monkeypatch):
    d = tmp_path / "douyin.exe"
    b = tmp_path / "bilibili.exe"
    e = tmp_path / "msedge.exe"
    for f in (d, b, e):
        f.write_bytes(b"")
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": str(e), "chrome": ""})
    base = _cfg(tmp_path, douyin_exe=str(d), bili_exe=str(b), douyin_capture=False)

    assert core.has_capture_target(base) is False  # 全部关闭
    assert core.has_capture_target(dict(base, douyin_capture=True)) is True
    assert core.has_capture_target(dict(base, douyin_capture=False, bili_capture=True)) is True
    assert core.has_capture_target(dict(base, douyin_capture=False, bili_capture=False,
                                        browser_capture=True, browser_edge=True)) is True
    # 浏览器总开关关闭时，即使子项勾选也不算目标
    assert core.has_capture_target(dict(base, douyin_capture=False, bili_capture=False,
                                        browser_capture=False, browser_edge=True)) is False
    # 浏览器只勾选未安装的 Chrome 也不算目标
    assert core.has_capture_target(dict(base, douyin_capture=False, bili_capture=False,
                                        browser_capture=True, browser_edge=False,
                                        browser_chrome=True)) is False


def test_worker_env_relays_douyin_capture_switch(tmp_path):
    d = tmp_path / "douyin.exe"
    d.write_bytes(b"")
    assert core._worker_env(str(tmp_path), "", None)["DY_DOUYIN_CAPTURE"] == "1"
    on = _cfg(tmp_path, douyin_exe=str(d), douyin_capture=True)
    off = _cfg(tmp_path, douyin_exe=str(d), douyin_capture=False)
    assert core._worker_env(str(tmp_path), "", on)["DY_DOUYIN_CAPTURE"] == "1"
    assert core._worker_env(str(tmp_path), "", off)["DY_DOUYIN_CAPTURE"] == "0"
    # 关闭抖音客户端保存但开启 B 站客户端保存时，两个环境变量互不影响
    mixed = dict(off, bili_capture=True, bili_exe=str(d))
    env = core._worker_env(str(tmp_path), "", mixed)
    assert env["DY_DOUYIN_CAPTURE"] == "0" and env["DY_BILI_CAPTURE"] == "1"


def test_restart_selected_clients_respects_douyin_capture(tmp_path, monkeypatch):
    d = tmp_path / "douyin.exe"
    b = tmp_path / "bilibili.exe"
    d.write_bytes(b"")
    b.write_bytes(b"")
    calls = []
    open_state = {"douyin": True, "bili": True}
    monkeypatch.setattr(core, "douyin_is_open", lambda c: open_state["douyin"])
    monkeypatch.setattr(core, "bili_is_open", lambda c=None: open_state["bili"])
    monkeypatch.setattr(core, "get_douyin_procs", lambda c: [])
    monkeypatch.setattr(core, "restart_douyin",
                        lambda cfg, with_proxy, log=None, launch_if_missing=True:
                        calls.append(("douyin", bool(with_proxy), bool(launch_if_missing))) or (True, "ok"))
    monkeypatch.setattr(core, "restart_bili_client",
                        lambda cfg, log=None, exe=None, launch_if_missing=True:
                        calls.append(("bili", exe, bool(launch_if_missing))) or (True, "ok"))

    cfg = _cfg(tmp_path, douyin_exe=str(d), bili_exe=str(b), douyin_capture=False, bili_capture=True)
    res, errs = core.restart_selected_clients(cfg, lambda s: None)
    assert [r[0] for r in res] == ["哔哩哔哩客户端"] and errs == []
    assert calls == [("bili", str(b), False)]

    calls.clear()
    cfg_none = _cfg(tmp_path, douyin_exe=str(d), bili_exe=str(b),
                    douyin_capture=False, bili_capture=False)
    res2, errs2 = core.restart_selected_clients(cfg_none, lambda s: None)
    assert res2 == [] and calls == []
    assert errs2 and "未检测到已打开的" in errs2[0]


def test_ensure_aux_does_not_watch_douyin_when_disabled(tmp_path, monkeypatch):
    d = tmp_path / "douyin.exe"
    d.write_bytes(b"")
    calls = []
    monkeypatch.setattr(core, "kill_aux", lambda *a, **k: None)
    monkeypatch.setattr(core.time, "sleep", lambda s: None)
    monkeypatch.setattr(core, "start_watchdog",
                        lambda c, log=None, watch_douyin=False, recover_service=True, start_ts=None:
                        calls.append((watch_douyin, recover_service)) or True)

    cfg_wd = _cfg(tmp_path, douyin_exe=str(d), douyin_capture=False,
                  client_auto_reopen=True, use_watchdog=True)
    assert core._ensure_aux(cfg_wd, lambda s: None, start_ts=1.0) is True
    assert calls == [(False, True)]  # 只保留服务崩溃恢复，不接管抖音

    calls.clear()
    cfg_none = _cfg(tmp_path, douyin_exe=str(d), douyin_capture=False,
                    client_auto_reopen=True, use_watchdog=False)
    assert core._ensure_aux(cfg_none, lambda s: None, start_ts=1.0) is True
    assert calls == []


def test_start_capture_all_targets_off_clear_message(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, douyin_capture=False, bili_capture=False, browser_capture=False)
    logs = []
    ok, msg = core.start_capture(cfg, logs.append)
    assert ok is False
    assert "都已关闭" in msg and "至少开启一项" in msg, msg


def test_start_capture_disabled_douyin_releases_old_proxy_and_skips_detect(tmp_path, monkeypatch):
    d = tmp_path / "douyin.exe"
    b = tmp_path / "bilibili.exe"
    d.write_bytes(b"")
    b.write_bytes(b"")
    cfg = _cfg(tmp_path, douyin_exe=str(d), bili_exe=str(b),
               douyin_capture=False, bili_capture=True, client_auto_reopen=True)
    _snapshot_stub(monkeypatch, cfg, bili_running=False)
    events = []
    monkeypatch.setattr(core, "get_douyin_proxied_procs", lambda c: [object()])
    monkeypatch.setattr(core, "ensure_douyin_exe", lambda c: events.append("detect_douyin") or str(d))
    monkeypatch.setattr(core, "restart_douyin",
                        lambda c, with_proxy, log=None, launch_if_missing=True:
                        events.append(("restart_douyin", bool(with_proxy), bool(launch_if_missing))) or (True, "ok"))
    monkeypatch.setattr(core, "get_bili_procs", lambda c=None: [])
    monkeypatch.setattr(core, "start_browser_worker", lambda c, up, log=None: (True, ""))
    monkeypatch.setattr(core, "ensure_bili_watcher", lambda c, up, log=None: (True, ""))
    logs = []
    ok, msg = core.start_capture(cfg, logs.append)
    assert ok is True, (ok, msg, logs)
    assert "detect_douyin" not in events
    assert ("restart_douyin", False, False) in events
    assert any("抖音客户端自动保存已关闭，正在把抖音恢复为普通联网" in x for x in logs), logs
    assert any("抖音客户端自动保存已关闭，跳过抖音接管" in x for x in logs), logs


def test_stop_capture_never_closes_user_douyin_when_disabled(tmp_path, monkeypatch):
    d = tmp_path / "douyin.exe"
    d.write_bytes(b"")
    called = []
    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "kill_aux", lambda *a, **k: None)
    monkeypatch.setattr(core, "snapshot", lambda c: {"mitm_pids": [], "browser_worker_pids": []})
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "clean_system_proxy", lambda p, log=None: (False, []))
    monkeypatch.setattr(core, "cleanup_background_processes", lambda c, log=None: ([], []))
    monkeypatch.setattr(core, "restore_browsers_plain", lambda *a, **k: ([], []))
    monkeypatch.setattr(core, "close_douyin",
                        lambda c, log=None: called.append("close") or (True, "抖音已关闭"))
    monkeypatch.setattr(core, "restart_douyin",
                        lambda *a, **k: called.append("restart_plain") or (True, ""))

    # 关闭抖音自动保存时：软件退出绝不能顺手关掉用户自己的抖音（即便它没有走代理）
    monkeypatch.setattr(core, "get_douyin_proxied_procs", lambda c: [])
    cfg_off = _cfg(tmp_path, douyin_exe=str(d), douyin_capture=False)
    ok, _msg = core.stop_capture(cfg_off, close_douyin_on_exit=True)
    assert ok is True and called == []

    # 若发现抖音异常挂在旧代理上，应恢复普通联网而不是关闭
    monkeypatch.setattr(core, "get_douyin_proxied_procs", lambda c: [object()])
    ok2, _msg2 = core.stop_capture(cfg_off, close_douyin_on_exit=True)
    assert ok2 is True and called == ["restart_plain"]

    # 开启抖音自动保存时，按用户原本的退出设置关闭抖音
    called.clear()
    monkeypatch.setattr(core, "get_douyin_proxied_procs", lambda c: [])
    cfg_on = _cfg(tmp_path, douyin_exe=str(d), douyin_capture=True)
    ok3, _msg3 = core.stop_capture(cfg_on, close_douyin_on_exit=True)
    assert ok3 is True and called == ["close"]


def test_start_capture_douyin_disabled_without_old_proxy_does_not_restart_it(tmp_path, monkeypatch):
    d = tmp_path / "douyin.exe"
    b = tmp_path / "bilibili.exe"
    d.write_bytes(b"")
    b.write_bytes(b"")
    cfg = _cfg(tmp_path, douyin_exe=str(d), bili_exe=str(b),
               douyin_capture=False, bili_capture=True)
    _snapshot_stub(monkeypatch, cfg, bili_running=False)
    called = []
    monkeypatch.setattr(core, "get_douyin_proxied_procs", lambda c: [])
    monkeypatch.setattr(core, "restart_douyin", lambda *a, **k: called.append("douyin") or (True, ""))
    monkeypatch.setattr(core, "get_bili_procs", lambda c=None: [])
    monkeypatch.setattr(core, "start_browser_worker", lambda c, up, log=None: (True, ""))
    monkeypatch.setattr(core, "ensure_bili_watcher", lambda c, up, log=None: (True, ""))
    logs = []
    ok, msg = core.start_capture(cfg, logs.append)
    assert ok is True, (ok, msg, logs)
    assert called == []
    assert not any("抖音已自动重启" in x or "抖音当前未打开" in x for x in logs), logs

# ======================================================================
# v5.2.6 自检修复回归：回滚结果、无隐式写盘、重置默认不串栏
# ======================================================================
def test_restart_capture_for_settings_reports_rollback_outcome(monkeypatch):
    monkeypatch.setattr(core, "shutdown_requested", lambda: False)
    monkeypatch.setattr(core, "stop_capture", lambda *a, **k: None)
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda k, p: False)
    monkeypatch.setattr(core, "selected_browsers", lambda cfg: [])
    old_cfg = dict(core.DEFAULT_CONFIG, proxy_mode="smart")
    new_cfg = dict(core.DEFAULT_CONFIG, proxy_mode="upstream")

    def fake_start(cfg, log):
        if cfg.get("proxy_mode") == "upstream":
            return False, "new failed"
        return True, "restored"

    monkeypatch.setattr(core, "start_capture", fake_start)
    ok, msg, outcome = core.restart_capture_for_settings(old_cfg, new_cfg, lambda s: None, with_outcome=True)
    assert ok is False and outcome == "rolled_back" and "已自动恢复原设置" in msg
    # 默认调用方式保持 2 元组兼容
    two = core.restart_capture_for_settings(old_cfg, new_cfg, lambda s: None)
    assert len(two) == 2 and two[0] is False


def test_restart_capture_for_settings_outcome_stopped_when_rollback_fails(monkeypatch):
    monkeypatch.setattr(core, "shutdown_requested", lambda: False)
    monkeypatch.setattr(core, "stop_capture", lambda *a, **k: None)
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda k, p: False)
    monkeypatch.setattr(core, "selected_browsers", lambda cfg: [])
    cleanup = []
    monkeypatch.setattr(core, "start_capture", lambda cfg, log: (False, "all failed"))
    monkeypatch.setattr(core, "_cleanup_proxy", lambda *a, **k: cleanup.append(1))
    old_cfg = dict(core.DEFAULT_CONFIG, proxy_mode="smart")
    new_cfg = dict(core.DEFAULT_CONFIG, proxy_mode="upstream")
    ok, msg, outcome = core.restart_capture_for_settings(old_cfg, new_cfg, lambda s: None, with_outcome=True)
    assert ok is False and outcome == "stopped" and "已恢复普通联网" in msg and cleanup == [1]


def test_ensure_exe_detection_does_not_write_config_by_default(tmp_path, monkeypatch):
    d = tmp_path / "douyin.exe"
    b = tmp_path / "bilibili.exe"
    d.write_bytes(b"")
    b.write_bytes(b"")
    saves = []
    monkeypatch.setattr(core, "detect_douyin_exe", lambda old="": str(d))
    monkeypatch.setattr(core, "detect_bili_exe", lambda old="", use_cache=True: str(b))
    monkeypatch.setattr(core, "save_config", lambda *a, **k: saves.append((a, k)))
    cfg = {}
    assert core.ensure_douyin_exe(cfg) == str(d) and cfg.get("douyin_exe") == str(d)
    assert core.ensure_bili_exe(cfg) == str(b) and cfg.get("bili_exe") == str(b)
    assert saves == []
    assert core.ensure_douyin_exe({"douyin_exe": ""}, save=True) == str(d)
    assert len(saves) == 1


def test_gui_reset_defaults_does_not_cross_touch_home_capture_cards():
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "src", "douyin_helper.py"), encoding="utf-8").read()
    assert "_reset_browser_defaults_pending" not in src
    i0 = src.index("def reset_defaults(self):")
    i1 = src.index("def refresh_log(", i0)
    block = src[i0:i1]
    for attr in ("chk_douyin_capture", "chk_bili_capture", "chk_browser_capture",
                 "chk_browser_edge", "chk_browser_chrome",
                 "cmb_client_reopen", "cmb_browser_reopen"):
        assert attr not in block, attr
    i2 = src.index("def save_settings(self):")
    i3 = src.index("def reset_defaults(self):", i2)
    sb = src[i2:i3]
    assert "if running and not core.has_capture_target(new_cfg):" in sb
    assert "close_douyin_on_exit=False" in sb
    assert "_restart_capture_job(old_cfg, new_cfg, log)" in sb
    assert "def _restart_capture_job(self, old, new, log):" in src
    assert "with_outcome=True" in src and 'outcome == "rolled_back"' in src
    assert "self._pending_cfg_rollback" in src
