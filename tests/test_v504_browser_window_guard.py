# -*- coding: utf-8 -*-
"""v5.0.4 回归：只重启真正有可见窗口的浏览器，绝不自动拉起未打开/后台残留的浏览器。"""
import app_core as core
import worker_guard as guard


class _Proc:
    def __init__(self, pid, cmd):
        self.pid = pid
        self._cmd = cmd

    def cmdline(self):
        return self._cmd


class _SaveProc:
    def __init__(self, pid=1):
        self.pid = pid

    def poll(self):
        return None


def _cfg(tmp_path, **kw):
    save = tmp_path / "save"
    link = tmp_path / "link"
    save.mkdir(exist_ok=True)
    link.mkdir(exist_ok=True)
    cfg = dict(core.DEFAULT_CONFIG, douyin_exe="", bili_capture=False, browser_capture=True,
               browser_edge=True, browser_chrome=True, use_watchdog=False, port=18080,
               save_dir=str(save), link_dir=str(link), language="zh")
    cfg.update(kw)
    return cfg


def _patch_fresh_start(monkeypatch, tmp_path, restart_fn, open_keys=()):
    edge = tmp_path / "msedge.exe"
    chrome = tmp_path / "chrome.exe"
    edge.write_bytes(b"")
    chrome.write_bytes(b"")

    def fake_snapshot(c):
        return {
            "running": False, "listening": False, "mitm_pids": [], "mitm_worker_ports": [],
            "watchdog_pids": [], "douyin_watcher_pids": [], "browser_worker_pids": [],
            "douyin_all": 0, "douyin_main": 0, "douyin_proxied": 0, "douyin_proxy_ports": [],
            "browser_proxied": 0, "browser_worker": False, "proxy_risky": False,
            "bili": {"installed": False, "watching": False},
        }

    monkeypatch.setattr(core, "snapshot", fake_snapshot)
    monkeypatch.setattr(core, "ensure_douyin_exe", lambda c: "")
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": str(edge), "chrome": str(chrome)})
    monkeypatch.setattr(core, "selected_browsers", lambda c: [
        {"key": "edge", "name": "Edge", "exe": str(edge)},
        {"key": "chrome", "name": "Chrome", "exe": str(chrome)},
    ])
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
    monkeypatch.setattr(core, "_launch_mitm_worker", lambda c, up, log=None: (True, "", _SaveProc()))
    monkeypatch.setattr(core, "ensure_ca_trusted", lambda log=None: (True, "证书测试"))
    monkeypatch.setattr(core, "test_proxy_https", lambda p, *a, **k: (True, "HTTPS 自检通过 (200)"))
    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "browser_is_open", lambda k: k in open_keys)
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda k, p: False)
    monkeypatch.setattr(core, "start_browser_worker", lambda c, up, log=None: (True, ""))
    monkeypatch.setattr(core, "ensure_bili_watcher", lambda c, up, log=None: (False, ""))
    monkeypatch.setattr(core, "_ensure_aux", lambda c, log=None, start_ts=None: True)
    monkeypatch.setattr(core, "restart_browser", restart_fn)
    return edge, chrome


def test_browser_is_open_needs_real_visible_window(monkeypatch):
    proc = _Proc(501, ["chrome.exe", "--profile-directory=Default"])
    monkeypatch.setattr(core, "get_browser_procs", lambda key: [proc])
    monkeypatch.setattr(core, "get_browser_main_procs", lambda key: [proc])

    # 进程存在但没有任何可见顶层窗口（后台/启动增强残留）→ 不算已打开
    monkeypatch.setattr(core, "_visible_window_pids", lambda: {999})
    assert core.browser_is_open("chrome") is False
    # 只有该浏览器进程拥有可见窗口才算已打开
    monkeypatch.setattr(core, "_visible_window_pids", lambda: {501})
    assert core.browser_is_open("chrome") is True
    # 即使进程被枚举到窗口，带无窗口启动标记仍不算打开
    bg = _Proc(502, ["msedge.exe", "--no-startup-window"])
    monkeypatch.setattr(core, "get_browser_procs", lambda key: [bg])
    monkeypatch.setattr(core, "get_browser_main_procs", lambda key: [bg])
    monkeypatch.setattr(core, "_visible_window_pids", lambda: {502})
    assert core.browser_is_open("edge") is False


def test_start_capture_auto_mode_restarts_only_open_browser_never_chrome(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    calls = []

    def fake_restart(c, key, with_proxy, log=None, exe=None, launch_if_missing=True):
        calls.append((key, bool(with_proxy), bool(launch_if_missing)))
        return True, ""

    _patch_fresh_start(monkeypatch, tmp_path, fake_restart, open_keys=("edge",))
    ok, msg = core.start_capture(cfg, lambda s: None)
    assert ok is True
    assert calls == [("edge", True, False)]  # 只重启打开着的 Edge，绝不拉起 Chrome
    assert "Chrome" not in msg.split("自动保存已开启：")[-1].split("；")[0]


def test_start_capture_auto_mode_both_closed_never_launches_either(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    calls = []

    def fake_restart(*a, **k):
        calls.append((a, k))
        return True, ""

    _patch_fresh_start(monkeypatch, tmp_path, fake_restart, open_keys=())
    ok, msg = core.start_capture(cfg, lambda s: None)
    assert ok is True
    assert calls == []
    assert "当前未打开" in msg and "不会主动弹出" in msg


def test_restart_selected_browsers_only_open_skips_closed_chrome(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    edge = tmp_path / "msedge.exe"
    chrome = tmp_path / "chrome.exe"
    edge.write_bytes(b"")
    chrome.write_bytes(b"")
    monkeypatch.setattr(core, "selected_browsers", lambda c: [
        {"key": "edge", "name": "Edge", "exe": str(edge)},
        {"key": "chrome", "name": "Chrome", "exe": str(chrome)},
    ])
    monkeypatch.setattr(core, "browser_is_open", lambda k: k == "edge")
    calls = []
    monkeypatch.setattr(core, "restart_browser",
                        lambda c, key, with_proxy, log=None, exe=None, launch_if_missing=True:
                        calls.append((key, bool(with_proxy), exe, launch_if_missing)) or (True, "ok"))
    logs = []
    res, errs = core.restart_selected_browsers(cfg, True, logs.append)
    assert errs == []
    assert [r[0] for r in res] == ["Edge"]
    assert calls == [("edge", True, str(edge), False)]
    assert any("Chrome 当前未打开，不自动拉起" in x for x in logs)


def test_restart_selected_browsers_none_open_never_calls_restart(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    edge = tmp_path / "msedge.exe"
    chrome = tmp_path / "chrome.exe"
    edge.write_bytes(b"")
    chrome.write_bytes(b"")
    monkeypatch.setattr(core, "selected_browsers", lambda c: [
        {"key": "edge", "name": "Edge", "exe": str(edge)},
        {"key": "chrome", "name": "Chrome", "exe": str(chrome)},
    ])
    monkeypatch.setattr(core, "browser_is_open", lambda k: False)
    called = []
    monkeypatch.setattr(core, "restart_browser", lambda *a, **k: called.append(1) or (True, "ok"))
    res, errs = core.restart_selected_browsers(cfg, True, lambda s: None)
    assert res == []
    assert called == []
    assert errs and "不会自动拉起未打开的浏览器" in errs[0]


def test_restore_browsers_plain_kills_background_only_without_launch(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    edge = tmp_path / "msedge.exe"
    chrome = tmp_path / "chrome.exe"
    edge.write_bytes(b"")
    chrome.write_bytes(b"")
    monkeypatch.setattr(core, "browser_proxied_ours", lambda k, p: k in ("edge", "chrome"))
    monkeypatch.setattr(core, "detect_browser_exe", lambda k: str(edge if k == "edge" else chrome))
    monkeypatch.setattr(core, "browser_is_open", lambda k: k == "edge")
    closed = []
    monkeypatch.setattr(core, "_close_browser", lambda k, log=None: closed.append(k) or True)
    calls = []
    monkeypatch.setattr(core, "restart_browser",
                        lambda c, key, with_proxy, log=None, exe=None, launch_if_missing=True:
                        calls.append((key, bool(with_proxy), launch_if_missing)) or (True, "ok"))
    logs = []
    restored, errs = core.restore_browsers_plain(cfg, logs.append)
    assert errs == []
    assert restored == ["Edge"]
    assert calls == [("edge", False, False)]  # 只有真正打开的 Edge 被重启回普通模式
    assert closed == ["chrome"]  # 后台残留 Chrome 只清理，不拉起
    assert any("Chrome" in x and "未自动弹出" in x for x in logs)


def test_open_deep_sniff_does_not_launch_closed_chrome_when_edge_open_plain(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    edge = tmp_path / "msedge.exe"
    chrome = tmp_path / "chrome.exe"
    edge.write_bytes(b"")
    chrome.write_bytes(b"")
    monkeypatch.setattr(core, "snapshot", lambda c: {"running": True})
    monkeypatch.setattr(core, "arm_deep_sniff_url", lambda u: (True, "example.com", ""))
    monkeypatch.setattr(core, "selected_browsers", lambda c: [
        {"key": "edge", "name": "Edge", "exe": str(edge)},
        {"key": "chrome", "name": "Chrome", "exe": str(chrome)},
    ])
    monkeypatch.setattr(core, "browser_is_open", lambda k: k == "edge")
    monkeypatch.setattr(core, "browser_proxied_ours", lambda k, p: False)
    spawned = []
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: spawned.append((a, k)))
    ok, msg = core.open_url_for_deep_sniff(cfg, "https://example.com/video")
    assert ok is False
    assert spawned == []  # 不拉起未打开的 Chrome，也不重复打开 Edge
    assert "Edge" in msg and "不会自动打开其他浏览器" in msg


def test_open_deep_sniff_uses_open_proxied_browser(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    edge = tmp_path / "msedge.exe"
    chrome = tmp_path / "chrome.exe"
    edge.write_bytes(b"")
    chrome.write_bytes(b"")
    monkeypatch.setattr(core, "snapshot", lambda c: {"running": True})
    monkeypatch.setattr(core, "arm_deep_sniff_url", lambda u: (True, "example.com", ""))
    monkeypatch.setattr(core, "selected_browsers", lambda c: [
        {"key": "edge", "name": "Edge", "exe": str(edge)},
        {"key": "chrome", "name": "Chrome", "exe": str(chrome)},
    ])
    monkeypatch.setattr(core, "browser_is_open", lambda k: k == "edge")
    monkeypatch.setattr(core, "browser_proxied_ours", lambda k, p: k == "edge")
    spawned = []
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: spawned.append((a, k)))
    ok, msg = core.open_url_for_deep_sniff(cfg, "https://example.com/video")
    assert ok is True
    assert len(spawned) == 1
    args = spawned[0][0][0]
    assert args[0] == str(edge)
    assert "--new-window" in args and "https://example.com/video" in args


def test_worker_guard_browser_had_visible_window_requires_visible_pid(monkeypatch):
    p = _Proc(601, ["chrome.exe", "--profile-directory=Default"])
    fn = lambda proc: " ".join(proc.cmdline())
    assert guard.browser_had_visible_window([p], fn, set()) is False
    assert guard.browser_had_visible_window([p], fn, {601}) is True
    bg = _Proc(602, ["msedge.exe", "--no-startup-window"])
    assert guard.browser_had_visible_window([bg], fn, {602}) is False
    assert guard.browser_had_visible_window([p], fn, None) is True
    assert guard.browser_had_visible_window([bg], fn, None) is False


def test_localize_ui_message_new_no_browser_message():
    zh = "未检测到已打开的 Edge/Chrome；请先自行打开要抓取的浏览器，不会自动拉起未打开的浏览器"
    en = core.localize_ui_message(zh, lang="en")
    assert "No running Edge/Chrome window detected" in en
    assert "closed browsers are never launched automatically" in en