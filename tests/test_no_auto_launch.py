# -*- coding: utf-8 -*-
"""Regression tests: no unexpected app launches, port ownership validation, safe settings restart."""
import app_core as core
import worker_guard as guard


class _FakeProc:
    def __init__(self, pid=43210):
        self.pid = pid

    def poll(self):
        return None


def _snapshot_stubs(monkeypatch, port=18080):
    monkeypatch.setattr(core, "_classify_system_proxy",
                        lambda port=None: {"enabled": False, "external": False, "risky": False,
                                           "local": None, "owner": "", "server": "", "upstream_url": ""})
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": "", "chrome": ""})
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda key, p: False)
    monkeypatch.setattr(core, "get_bili_runtime",
                        lambda cfg: {"installed": False, "exe": "", "watching": False})


def _fake_cfg(tmp_path, **kw):
    save = tmp_path / "save"
    link = tmp_path / "link"
    save.mkdir(exist_ok=True)
    link.mkdir(exist_ok=True)
    cfg = dict(core.DEFAULT_CONFIG, bili_capture=False, browser_capture=False,
               browser_edge=False, browser_chrome=False, use_watchdog=False, port=18080,
               save_dir=str(save), link_dir=str(link), language="zh")
    cfg.update(kw)
    return cfg


def _patch_fresh_start_common(monkeypatch, tmp_path, restart_fn, open_keys=()):
    """Stub the full start_capture fresh-start path; return (fake_edge, cleanup_calls, aux_calls)."""
    fake_edge = tmp_path / "msedge.exe"
    fake_edge.write_bytes(b"")
    cleanup_calls = []
    aux_calls = []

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
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": str(fake_edge), "chrome": ""})
    monkeypatch.setattr(core, "selected_browsers",
                        lambda c: [{"key": "edge", "name": "Edge", "exe": str(fake_edge)}])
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
    monkeypatch.setattr(core, "_launch_mitm_worker", lambda c, up, log=None: (True, "", _FakeProc()))
    monkeypatch.setattr(core, "ensure_ca_trusted", lambda log=None: (True, "证书测试"))
    monkeypatch.setattr(core, "test_proxy_https", lambda p, *a, **k: (True, "HTTPS 自检通过 (200)"))
    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "douyin_proxied_on_port", lambda c: False)
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda k, p: False)
    monkeypatch.setattr(core, "browser_is_open", lambda k: k in open_keys)
    monkeypatch.setattr(core, "count_estab", lambda p: 0)
    monkeypatch.setattr(core, "start_browser_worker", lambda c, up, log=None: (True, ""))
    monkeypatch.setattr(core, "ensure_bili_watcher", lambda c, up, log=None: (False, ""))
    monkeypatch.setattr(core, "_ensure_aux",
                        lambda c, log=None, start_ts=None: aux_calls.append(start_ts) or True)
    monkeypatch.setattr(core, "restart_browser", restart_fn)
    monkeypatch.setattr(core, "_cleanup_proxy",
                        lambda c, log=None: cleanup_calls.append(dict(c)) or (True, ""))
    return fake_edge, cleanup_calls, aux_calls


def _patch_reuse_start_common(monkeypatch, tmp_path, restart_fn, open_keys=()):
    """Stub the reuse-running-service start_capture path; return (fake_edge, cleanup_calls, aux_calls)."""
    fake_edge = tmp_path / "msedge.exe"
    fake_edge.write_bytes(b"")
    cleanup_calls = []
    aux_calls = []

    def fake_snapshot(c):
        return {
            "running": True, "listening": True, "mitm_pids": [7],
            "mitm_worker_ports": [{"pid": 7, "port": 18080}],
            "watchdog_pids": [], "douyin_watcher_pids": [], "browser_worker_pids": [],
            "douyin_all": 0, "douyin_main": 0, "douyin_proxied": 0, "douyin_proxy_ports": [],
            "browser_proxied": 0, "browser_worker": False, "proxy_risky": False,
            "bili": {"installed": False, "watching": False},
        }

    monkeypatch.setattr(core, "snapshot", fake_snapshot)
    monkeypatch.setattr(core, "_pid_listening_on", lambda p: 7)
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": str(fake_edge), "chrome": ""})
    monkeypatch.setattr(core, "selected_browsers",
                        lambda c: [{"key": "edge", "name": "Edge", "exe": str(fake_edge)}])
    monkeypatch.setattr(core, "_runtime_missing", lambda cfg=None: [])
    monkeypatch.setattr(core, "ensure_dirs", lambda c: None)
    monkeypatch.setattr(core, "save_runtime_settings", lambda c: None)
    monkeypatch.setattr(core, "clean_system_proxy", lambda p, log=None: (False, []))
    monkeypatch.setattr(core, "upstream_needs_refresh", lambda c, s: False)
    monkeypatch.setattr(core, "ensure_ca_trusted", lambda log=None: (True, "证书测试"))
    monkeypatch.setattr(core, "ensure_browser_worker", lambda c, up, log=None: (True, ""))
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda k, p: False)
    monkeypatch.setattr(core, "browser_is_open", lambda k: k in open_keys)
    monkeypatch.setattr(core, "worker_upstream_now", lambda p: {"url": "", "source": "", "desc": ""})
    monkeypatch.setattr(core, "_ensure_aux",
                        lambda c, log=None, start_ts=None: aux_calls.append(start_ts) or True)
    monkeypatch.setattr(core, "restart_browser", restart_fn)
    monkeypatch.setattr(core, "_stale_mitm_pids", lambda s, p: [])
    monkeypatch.setattr(core, "_cleanup_proxy",
                        lambda c, log=None: cleanup_calls.append(dict(c)) or (True, ""))
    return fake_edge, cleanup_calls, aux_calls


def test_snapshot_running_requires_own_worker_on_current_port(tmp_path, monkeypatch):
    """其它端口的残留 worker + 当前端口被外部程序占用时，不能误判为正在运行。"""
    class FakeProc:
        def __init__(self, pid, name, cmd):
            self.pid = pid
            self.info = {"pid": pid, "name": name, "cmdline": cmd}

    procs = [
        FakeProc(301, "python.exe", ["python", "worker_mitm.py", "--listen-host", "127.0.0.1",
                                     "--listen-port", "18081", "--set",
                                     "confdir=%s\\mitmproxy" % core.DATA_DIR]),
    ]
    monkeypatch.setattr(core.psutil, "process_iter", lambda *a, **k: iter(procs))
    monkeypatch.setattr(core, "port_listening", lambda port: True)
    monkeypatch.setattr(core, "_pid_listening_on", lambda port: 999)  # 外部程序占着当前端口
    monkeypatch.setattr(core, "_our_mitm_pid_on_port", lambda port: 0)
    _snapshot_stubs(monkeypatch)
    cfg = _fake_cfg(tmp_path, port=18080)
    snap = core.snapshot(cfg)
    assert snap["mitm_pids"] == [301]
    assert snap["mitm_worker_ports"] == [{"pid": 301, "port": 18081}]
    assert snap["listening"] is True
    assert snap["running"] is False
    assert snap["state"] == "off"

    # 当前端口监听者确实就是本软件在该端口上的 worker 时才算运行
    procs[:] = [FakeProc(302, "python.exe", ["python", "worker_mitm.py", "--listen-host", "127.0.0.1",
                                             "--listen-port", "18080", "--set",
                                             "confdir=%s\\mitmproxy" % core.DATA_DIR])]
    monkeypatch.setattr(core, "_pid_listening_on", lambda port: 302)
    snap2 = core.snapshot(cfg)
    assert snap2["running"] is True
    assert snap2["state"] == "on"


def test_launch_mitm_worker_rejects_foreign_listener_and_accepts_own(tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    logs.mkdir()
    mitm_out = tmp_path / "mitm.out"
    mitm_err = tmp_path / "mitm.err"
    mitm_out.write_bytes(b"")
    mitm_err.write_bytes(b"")
    killed = []
    popens = []

    def fake_popen(args, **kwargs):
        p = _FakeProc(4242)
        popens.append(p)
        return p

    monkeypatch.setattr(core, "PYTHON", "python-stub")
    monkeypatch.setattr(core, "WORKER_MITM", str(tmp_path / "worker_mitm.py"))
    monkeypatch.setattr(core, "ADDON", str(tmp_path / "capture_addon.py"))
    monkeypatch.setattr(core, "MITM_CONF", str(tmp_path / "mitmproxy"))
    monkeypatch.setattr(core, "LOGS_DIR", str(logs))
    monkeypatch.setattr(core, "MITM_OUT", str(mitm_out))
    monkeypatch.setattr(core, "MITM_ERR", str(mitm_err))
    monkeypatch.setattr(core, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(core, "_worker_env", lambda *a, **k: {})
    monkeypatch.setattr(core.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(core, "_kill_pids", lambda pids, timeout=3.0: killed.extend(pids))
    monkeypatch.setattr(core, "snapshot", lambda cfg: {"mitm_pids": []})
    monkeypatch.setattr(core.time, "sleep", lambda s: None)

    tick = [0.0]

    def fake_time():
        tick[0] += 1.0
        return tick[0]

    monkeypatch.setattr(core.time, "time", fake_time)
    cfg = _fake_cfg(tmp_path, port=18080)

    # 端口先被外部程序占用，虽然 Popen 的进程还活着，也不能误报启动成功
    monkeypatch.setattr(core, "port_listening", lambda p: True)
    monkeypatch.setattr(core, "_pid_listening_on", lambda p: 999)
    monkeypatch.setattr(core, "_our_mitm_pid_on_port", lambda p: 0)
    ok, msg, proc = core._launch_mitm_worker(cfg, "", lambda s: None)
    assert ok is False
    assert proc is None
    assert "没能在端口 18080 启动" in msg
    assert killed == [4242]

    # 监听者 PID 就是刚启动的 worker 时才接受
    killed.clear()
    popens.clear()
    tick[0] = 0.0
    monkeypatch.setattr(core, "_pid_listening_on", lambda p: 4242)
    ok2, msg2, proc2 = core._launch_mitm_worker(cfg, "", lambda s: None)
    assert ok2 is True
    assert msg2 == ""
    assert proc2 is not None and proc2.pid == 4242
    assert killed == []


def test_start_capture_manual_mode_never_opens_or_restarts_browsers(tmp_path, monkeypatch):
    cfg = _fake_cfg(tmp_path, douyin_exe="", browser_capture=True, browser_edge=True,
                    browser_chrome=False, browser_auto_reopen=False)
    fake_edge = tmp_path / "msedge.exe"
    fake_edge.write_bytes(b"")
    logs = []
    ensure_calls = []
    restart_browser_calls = []
    restart_douyin_calls = []
    popen_calls = []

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
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": str(fake_edge), "chrome": ""})
    monkeypatch.setattr(core, "selected_browsers",
                        lambda c: [{"key": "edge", "name": "Edge", "exe": str(fake_edge)}])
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
    monkeypatch.setattr(core, "_launch_mitm_worker", lambda c, up, log=None: (True, "", _FakeProc()))
    monkeypatch.setattr(core, "ensure_ca_trusted", lambda log=None: (True, "证书测试"))
    monkeypatch.setattr(core, "test_proxy_https", lambda p, *a, **k: (True, "HTTPS 自检通过 (200)"))
    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "douyin_proxied_on_port", lambda c: False)
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda k, p: False)
    monkeypatch.setattr(core, "count_estab", lambda p: 0)
    monkeypatch.setattr(core, "start_browser_worker", lambda c, up, log=None: (True, ""))
    monkeypatch.setattr(core, "ensure_bili_watcher", lambda c, up, log=None: (False, ""))
    monkeypatch.setattr(core, "_ensure_aux",
                        lambda c, log=None, start_ts=None: ensure_calls.append(start_ts) or True)
    monkeypatch.setattr(core, "restart_browser",
                        lambda *a, **k: restart_browser_calls.append(a) or (True, "no"))
    monkeypatch.setattr(core, "restart_douyin",
                        lambda *a, **k: restart_douyin_calls.append(a) or (True, "no"))
    monkeypatch.setattr(core.subprocess, "Popen", lambda *a, **k: popen_calls.append((a, k)))

    ok, msg = core.start_capture(cfg, logs.append)
    assert ok is True
    assert restart_browser_calls == []  # 关键：开启自动保存不弹出/重启 Edge/Chrome
    assert restart_douyin_calls == []
    assert popen_calls == []
    assert ensure_calls and ensure_calls[0] is not None
    assert "手动重启模式" in msg and "重新打开所选浏览器" in msg
    assert any("手动重启模式" in x for x in logs)


def test_start_capture_reuse_manual_mode_does_not_restart_browser_or_douyin(tmp_path, monkeypatch):
    cfg = _fake_cfg(tmp_path, douyin_exe="", browser_capture=True, browser_edge=True,
                    browser_chrome=False, browser_auto_reopen=False)
    fake_edge = tmp_path / "msedge.exe"
    fake_edge.write_bytes(b"")
    logs = []
    restart_browser_calls = []
    ensure_aux_calls = []

    def fake_snapshot(c):
        return {
            "running": True, "listening": True, "mitm_pids": [7],
            "mitm_worker_ports": [{"pid": 7, "port": 18080}],
            "watchdog_pids": [], "douyin_watcher_pids": [], "browser_worker_pids": [],
            "douyin_all": 0, "douyin_main": 0, "douyin_proxied": 0, "douyin_proxy_ports": [],
            "browser_proxied": 0, "browser_worker": False, "proxy_risky": False,
            "bili": {"installed": False, "watching": False},
        }

    monkeypatch.setattr(core, "snapshot", fake_snapshot)
    monkeypatch.setattr(core, "_pid_listening_on", lambda p: 7)
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": str(fake_edge), "chrome": ""})
    monkeypatch.setattr(core, "selected_browsers",
                        lambda c: [{"key": "edge", "name": "Edge", "exe": str(fake_edge)}])
    monkeypatch.setattr(core, "_runtime_missing", lambda cfg=None: [])
    monkeypatch.setattr(core, "ensure_dirs", lambda c: None)
    monkeypatch.setattr(core, "save_runtime_settings", lambda c: None)
    monkeypatch.setattr(core, "clean_system_proxy", lambda p, log=None: (False, []))
    monkeypatch.setattr(core, "upstream_needs_refresh", lambda c, s: False)
    monkeypatch.setattr(core, "ensure_ca_trusted", lambda log=None: (True, "证书测试"))
    monkeypatch.setattr(core, "ensure_browser_worker", lambda c, up, log=None: (True, ""))
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda k, p: False)
    monkeypatch.setattr(core, "worker_upstream_now",
                        lambda p: {"url": "", "source": "", "desc": ""})
    monkeypatch.setattr(core, "_ensure_aux",
                        lambda c, log=None, start_ts=None: ensure_aux_calls.append(start_ts) or True)
    monkeypatch.setattr(core, "restart_browser",
                        lambda *a, **k: restart_browser_calls.append(a) or (True, "no"))
    monkeypatch.setattr(core, "_stale_mitm_pids", lambda s, p: [])

    ok, msg = core.start_capture(cfg, logs.append)
    assert ok is True
    assert restart_browser_calls == []
    assert ensure_aux_calls and ensure_aux_calls[0] is not None
    assert "手动重启模式" in msg
    assert any("手动重启模式" in x for x in logs)


def test_browser_auto_reopen_defaults_true_and_loads_false(tmp_path):
    assert core.DEFAULT_CONFIG["browser_auto_reopen"] is True
    p = tmp_path / "config.json"
    p.write_text('{"port": 8082}', encoding="utf-8")
    assert core.load_config(str(p))["browser_auto_reopen"] is True
    p.write_text('{"browser_auto_reopen": false}', encoding="utf-8")
    assert core.load_config(str(p))["browser_auto_reopen"] is False


def test_start_capture_auto_mode_never_launches_closed_browser(tmp_path, monkeypatch):
    cfg = _fake_cfg(tmp_path, douyin_exe="", browser_capture=True, browser_edge=True,
                    browser_chrome=False)
    assert cfg["browser_auto_reopen"] is True
    logs = []
    restart_calls = []

    def fake_restart(*a, **k):
        restart_calls.append((a, k))
        return True, ""

    _fake_edge, cleanup_calls, aux_calls = _patch_fresh_start_common(
        monkeypatch, tmp_path, fake_restart, open_keys=())
    ok, msg = core.start_capture(cfg, logs.append)
    assert ok is True  # 未打开浏览器不能算启动失败，自动保存服务照常启动
    assert restart_calls == []  # 关键：开启自动保存绝不主动弹出未打开的浏览器
    assert cleanup_calls == []
    assert aux_calls and aux_calls[0] is not None
    assert "浏览器当前未打开" in msg and "不会主动弹出" in msg
    assert "重新打开所选浏览器" in msg
    assert "自动重启失败" not in msg
    assert any("当前未打开" in x and "不会主动弹出" in x for x in logs)
    assert not any("已连接" in x for x in logs)


def test_start_capture_auto_mode_reopens_only_open_browser(tmp_path, monkeypatch):
    cfg = _fake_cfg(tmp_path, douyin_exe="", browser_capture=True, browser_edge=True,
                    browser_chrome=False)
    logs = []
    restart_calls = []
    proxied = [False]

    def fake_restart(c, key, with_proxy, log=None, exe=None, launch_if_missing=True):
        restart_calls.append((key, bool(with_proxy), exe, launch_if_missing))
        proxied[0] = True
        return True, ""

    fake_edge, cleanup_calls, aux_calls = _patch_fresh_start_common(
        monkeypatch, tmp_path, fake_restart, open_keys=("edge",))
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda k, p: proxied[0])
    ok, msg = core.start_capture(cfg, logs.append)
    assert ok is True
    assert restart_calls == [("edge", True, str(fake_edge), False)]
    assert cleanup_calls == []
    assert aux_calls and aux_calls[0] is not None
    assert "自动保存已开启：Edge" in msg
    assert "当前未打开" not in msg
    assert any("检测到 Edge 已打开" in x for x in logs)
    assert any("网页视频保存已连接：Edge" in x for x in logs)


def test_start_capture_reuse_auto_mode_closed_browser_never_launches(tmp_path, monkeypatch):
    cfg = _fake_cfg(tmp_path, douyin_exe="", browser_capture=True, browser_edge=True,
                    browser_chrome=False, port=18080)
    logs = []
    restart_calls = []

    def fake_restart(*a, **k):
        restart_calls.append((a, k))
        return True, ""

    _fake_edge, cleanup_calls, aux_calls = _patch_reuse_start_common(
        monkeypatch, tmp_path, fake_restart, open_keys=())
    ok, msg = core.start_capture(cfg, logs.append)
    assert ok is True
    assert restart_calls == []
    assert cleanup_calls == []
    assert aux_calls and aux_calls[0] is not None
    assert "浏览器当前未打开" in msg and "不会主动弹出" in msg
    assert "自动重启失败" not in msg
    assert any("当前未打开" in x and "不会主动弹出" in x for x in logs)


def test_start_capture_reuse_auto_mode_reopens_only_open_browser(tmp_path, monkeypatch):
    cfg = _fake_cfg(tmp_path, douyin_exe="", browser_capture=True, browser_edge=True,
                    browser_chrome=False, port=18080)
    logs = []
    restart_calls = []
    proxied = [False]

    def fake_restart(c, key, with_proxy, log=None, exe=None, launch_if_missing=True):
        restart_calls.append((key, bool(with_proxy), exe, launch_if_missing))
        proxied[0] = True
        return True, ""

    fake_edge, cleanup_calls, _aux = _patch_reuse_start_common(
        monkeypatch, tmp_path, fake_restart, open_keys=("edge",))
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda k, p: proxied[0])
    ok, msg = core.start_capture(cfg, logs.append)
    assert ok is True
    assert restart_calls == [("edge", True, str(fake_edge), False)]
    assert cleanup_calls == []
    assert "自动保存已在运行" in msg
    assert "当前未打开" not in msg
    assert any("检测到 Edge 已打开" in x for x in logs)
    assert any("网页视频保存已在运行：Edge" in x for x in logs)


def test_restart_browser_launch_if_missing_false_never_spawns(tmp_path, monkeypatch):
    cfg = _fake_cfg(tmp_path, port=18080)
    fake_edge = tmp_path / "msedge.exe"
    fake_edge.write_bytes(b"")
    spawned = []
    monkeypatch.setattr(core, "browser_is_open", lambda key: False)
    monkeypatch.setattr(core, "get_browser_procs", lambda key: [])
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: spawned.append((a, k)))
    ok, msg = core.restart_browser(cfg, "edge", True, exe=str(fake_edge), launch_if_missing=False)
    assert ok is True
    assert "未自动启动" in msg
    assert spawned == []


def test_browser_is_open_ignores_windowless_background_processes(monkeypatch):
    class FakeP:
        def __init__(self, cmd):
            self._cmd = cmd

        def cmdline(self):
            return self._cmd

    monkeypatch.setattr(core, "get_browser_procs", lambda key: [
        FakeP(["msedge.exe", "--no-startup-window"]),
        FakeP(["msedge.exe", "--type=renderer"]),
    ])
    assert core.browser_is_open("edge") is False
    monkeypatch.setattr(core, "get_browser_procs", lambda key: [
        FakeP(["msedge.exe", "--no-startup-window"]),
        FakeP(["msedge.exe", "--profile-directory=Default"]),
    ])
    assert core.browser_is_open("edge") is True
    monkeypatch.setattr(core, "get_browser_procs", lambda key: [
        FakeP(["msedge.exe", "--headless=new"]),
    ])
    assert core.browser_is_open("edge") is False


def test_snapshot_ignores_windowless_background_browser(tmp_path, monkeypatch):
    class FakeProc:
        def __init__(self, pid, name, cmd):
            self.pid = pid
            self.info = {"pid": pid, "name": name, "cmdline": cmd}

    proc_list = [FakeProc(501, "msedge.exe", ["msedge.exe", "--no-startup-window"])]
    monkeypatch.setattr(core.psutil, "process_iter", lambda *a, **k: iter(proc_list))
    monkeypatch.setattr(core, "port_listening", lambda port: False)
    monkeypatch.setattr(core, "_pid_listening_on", lambda port: 0)
    monkeypatch.setattr(core, "_visible_window_pids", lambda: {502})
    _snapshot_stubs(monkeypatch)
    cfg = _fake_cfg(tmp_path, port=18080)
    snap = core.snapshot(cfg)
    assert snap["browsers"]["edge"]["running"] is False
    proc_list[:] = [FakeProc(502, "msedge.exe", ["msedge.exe", "--profile-directory=Default"])]
    snap2 = core.snapshot(cfg)
    assert snap2["browsers"]["edge"]["running"] is True


def test_closed_browser_waiting_message_is_localized():
    zh = "自动保存已开启；浏览器当前未打开，不会主动弹出；打开后请点「网页视频」里的「重新打开所选浏览器」接入保存"
    en = core.localize_ui_message(zh, lang="en")
    assert "not running and was not launched automatically" in en
    assert "Reopen selected browsers" in en


def test_restart_capture_for_settings_never_restarts_user_apps(tmp_path, monkeypatch):
    calls = []

    def fake_stop(cfg, log=None, restart_douyin_plain=True, restore_browsers=True):
        calls.append(("stop", dict(cfg), restart_douyin_plain, restore_browsers))
        return True, ""

    def fake_start(cfg, log=None, **kw):
        calls.append(("start", dict(cfg), dict(kw)))
        return True, "Auto-save started"

    monkeypatch.setattr(core, "stop_capture", fake_stop)
    monkeypatch.setattr(core, "start_capture", fake_start)
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda k, p: False)
    monkeypatch.setattr(core, "selected_browsers", lambda c: [])
    old = _fake_cfg(tmp_path, port=18080)
    new = dict(old, save_dir="new_save_dir")
    ok, msg = core.restart_capture_for_settings(old, new, lambda s: None)
    assert ok is True and msg == "Auto-save started"
    assert calls[0][0] == "stop"
    assert calls[0][2] is False and calls[0][3] is False
    assert calls[1][0] == "start" and calls[1][1]["save_dir"] == "new_save_dir"
    assert calls[1][2] == {}


def test_restart_capture_for_settings_restores_only_deselected_browsers(tmp_path, monkeypatch):
    calls = []
    restored = []

    def fake_snapshot(c):
        return {"running": False, "mitm_pids": [], "browser_worker_pids": [],
                "watchdog_pids": [], "douyin_watcher_pids": []}

    monkeypatch.setattr(core, "stop_capture",
                        lambda cfg, log=None, restart_douyin_plain=True, restore_browsers=True:
                        calls.append(("stop", restart_douyin_plain, restore_browsers)) or (True, ""))
    monkeypatch.setattr(core, "start_capture", lambda cfg, log=None, **kw: (True, "ok"))
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda k, p: k == "edge")
    monkeypatch.setattr(core, "selected_browsers",
                        lambda c: [{"key": "edge", "name": "Edge", "exe": "e"}]
                        if c.get("browser_edge") else [])
    monkeypatch.setattr(core, "restore_browsers_plain",
                        lambda cfg, log=None, keys=None: restored.append(list(keys or [])) or ([], []))
    old = _fake_cfg(tmp_path, port=18080, browser_capture=True, browser_edge=True)
    new = dict(old, browser_edge=False)
    ok, _ = core.restart_capture_for_settings(old, new, lambda s: None)
    assert ok is True
    assert calls[0] == ("stop", False, False)
    assert restored == [["edge"]]


def test_stop_capture_flags_skip_restoring_apps(tmp_path, monkeypatch):
    douyin_exe = tmp_path / "douyin.exe"
    douyin_exe.write_bytes(b"")
    cfg = _fake_cfg(tmp_path, douyin_exe=str(douyin_exe))
    called = []

    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "kill_aux", lambda *a, **k: None)
    monkeypatch.setattr(core, "snapshot", lambda c: {"mitm_pids": [], "browser_worker_pids": []})
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "clean_system_proxy", lambda p, log=None: (False, []))
    monkeypatch.setattr(core, "get_douyin_proxied_procs", lambda c: [object()])
    monkeypatch.setattr(core, "restart_douyin",
                        lambda *a, **k: called.append("douyin") or (True, ""))
    monkeypatch.setattr(core, "restore_browsers_plain",
                        lambda *a, **k: called.append("browsers") or ([], []))

    ok, _msg = core.stop_capture(cfg, restart_douyin_plain=False, restore_browsers=False)
    assert ok is True
    assert called == []

    ok2, _msg2 = core.stop_capture(cfg)
    assert ok2 is True
    assert called == ["douyin", "browsers"]


def test_worker_guard_listener_ownership(monkeypatch):
    assert guard.proxy_port_from_cmdline(
        "douyin.exe --proxy-server=http://[::1]:8080") == 8080
    assert guard.listener_is_ours(123, 123, "C:\\data") is True
    assert guard.listener_is_ours(0, 123, "C:\\data") is False

    class FakeP:
        def __init__(self, cmd):
            self._cmd = cmd

        def cmdline(self):
            return self._cmd

    monkeypatch.setattr(guard.psutil, "Process",
                        lambda pid: FakeP(["python", "worker_mitm.py", "--listen-host", "127.0.0.1",
                                           "--listen-port", "18080", "--set",
                                           "confdir=C:\\data\\mitmproxy"]))
    assert guard._is_our_mitm_process(55, "c:\\data") is True
    assert guard._is_our_mitm_process(55, "C:\\other") is False
    assert guard.listener_is_ours(55, 123, "c:\\data") is True
    assert guard.listener_is_ours(55, 123, "C:\\other") is False

    monkeypatch.setattr(guard.psutil, "Process",
                        lambda pid: FakeP(["chrome.exe", "--proxy-server=http://127.0.0.1:18080"]))
    assert guard.listener_is_ours(999, 0, "c:\\data") is False
    assert guard.listener_is_ours(999, 123, "c:\\data") is False