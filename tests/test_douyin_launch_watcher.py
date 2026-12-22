# -*- coding: utf-8 -*-
"""Tests for the manual-Douyin launch takeover logic and start_capture boundary."""
import app_core as core
import worker_guard as guard


def _proc(pid, created, cmd="D:\\douyin\\douyin.exe"):
    return {"pid": pid, "created": created, "cmdline": cmd}


class _Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


def test_proxy_port_from_cmdline():
    assert guard.proxy_port_from_cmdline(
        r"D:\douyin\douyin.exe --proxy-server=http://127.0.0.1:8080") == 8080
    assert guard.proxy_port_from_cmdline(
        "douyin.exe --proxy-server=http://localhost:9001 --foo") == 9001
    assert guard.proxy_port_from_cmdline(
        "douyin.exe --proxy-server=http://127.0.0.1:80800") == 80800
    assert guard.proxy_port_from_cmdline("douyin.exe") == 0
    assert guard.proxy_port_from_cmdline("douyin.exe --proxy-server=direct://") == 0


def test_watcher_ignores_preexisting_and_switches_only_after_manual_reopen():
    clock = _Clock(1000.0)
    procs = [_proc(10, 900.0)]
    calls = []

    def on_switch():
        calls.append("switch")
        # guard 结束旧进程并以 --proxy-server 重新拉起
        procs[:] = [_proc(11, clock.t + 0.1, "D:\\douyin\\douyin.exe --proxy-server=http://127.0.0.1:8080")]
        return True

    w = guard.DouyinLaunchWatcher(8080, "D:\\douyin\\douyin.exe", start_ts=1000.0,
                                  list_main=lambda: list(procs), on_switch=on_switch,
                                  now=clock)
    # 启动前已打开的普通模式抖音：不关闭、不切换
    assert w.poll() == "idle"
    assert calls == []
    assert w.poll() == "idle"
    assert calls == []
    # 用户关闭旧抖音
    procs[:] = []
    clock.advance(1.0)
    assert w.poll() == "idle"
    assert calls == []
    # 用户自己重新打开普通模式抖音（新 PID + 新创建时间）→ 触发一次切换
    procs[:] = [_proc(12, 1002.0)]
    clock.advance(1.0)
    assert w.poll() == "switching"
    assert calls == ["switch"]
    assert w.switch_count == 1
    # 守卫重新拉起后看到代理模式进程
    clock.advance(1.0)
    assert w.poll() == "capturing"
    assert w.pending is False
    # 后续普通轮询不再重复触发
    clock.advance(1.0)
    assert w.poll() == "capturing"
    assert calls == ["switch"]


def test_watcher_skips_old_processes_sharing_scan_after_start():
    """即使启动前已存在的抖音在守卫首次扫描之后才被看到（created <= start_ts），也不动它。"""
    clock = _Clock(1000.0)
    procs = []
    calls = []
    w = guard.DouyinLaunchWatcher(8080, "douyin.exe", start_ts=1000.0,
                                  list_main=lambda: list(procs),
                                  on_switch=lambda: calls.append(1) or True, now=clock)
    assert w.poll() == "idle"  # 初始化时没有进程
    procs[:] = [_proc(21, 990.0)]
    clock.advance(1.0)
    assert w.poll() == "idle"
    assert calls == []


def test_watcher_no_douyin_no_launch():
    clock = _Clock(1000.0)
    calls = []
    w = guard.DouyinLaunchWatcher(8080, "douyin.exe", start_ts=1000.0,
                                  list_main=lambda: [], on_switch=lambda: calls.append(1) or True,
                                  now=clock)
    for _ in range(20):
        clock.advance(0.5)
        assert w.poll() == "idle"
    assert calls == []


def test_watcher_switch_failure_cooldown_and_no_loop():
    clock = _Clock(1000.0)
    procs = [_proc(30, 1001.0)]
    calls = []

    def fail():
        calls.append("fail")
        return False

    w = guard.DouyinLaunchWatcher(8080, "douyin.exe", start_ts=1000.0,
                                  list_main=lambda: list(procs), on_switch=fail, now=clock)
    # 新启动的普通抖音：首次尝试失败
    assert w.poll() == "failed"
    assert calls == ["fail"]
    # 冷却期内即使进程还在，也不循环尝试
    for _ in range(5):
        clock.advance(1.0)
        w.poll()
    assert calls == ["fail"]
    # 冷却结束后不会主动再试（失败后该进程已列入忽略名单）
    clock.advance(20.0)
    assert w.poll() == "idle"
    assert calls == ["fail"]
    # 用户关掉再重新打开新的实例，才会再试一次
    procs[:] = [_proc(31, clock.t + 0.1)]
    assert w.poll() == "failed"
    assert calls == ["fail", "fail"]


def test_watcher_timeout_does_not_loop_forever():
    clock = _Clock(1000.0)
    procs = [_proc(40, 1001.0)]
    calls = []

    def switch_but_stays_plain():
        calls.append("switch")
        return True  # 拉起失败/未出现带代理进程，进程仍是普通模式

    w = guard.DouyinLaunchWatcher(8080, "douyin.exe", start_ts=1000.0,
                                  list_main=lambda: list(procs),
                                  on_switch=switch_but_stays_plain, now=clock)
    assert w.poll() == "switching"
    for _ in range(4):
        clock.advance(1.0)
        assert w.poll() == "switching"
    clock.advance(10.0)
    assert w.poll() == "timeout"
    assert calls == ["switch"]
    for _ in range(5):
        clock.advance(5.0)
        w.poll()
    assert calls == ["switch"]  # 超时后不无限循环切换


def test_watcher_wrong_port_counts_as_unproxied_and_triggers():
    clock = _Clock(1000.0)
    procs = [_proc(50, 1001.0, "douyin.exe --proxy-server=http://127.0.0.1:9999")]
    calls = []
    w = guard.DouyinLaunchWatcher(8080, "douyin.exe", start_ts=1000.0,
                                  list_main=lambda: list(procs),
                                  on_switch=lambda: calls.append("switch") or False, now=clock)
    assert w.poll() == "failed"
    assert calls == ["switch"]


def test_watcher_new_proxied_launch_after_user_open_settles():
    clock = _Clock(1000.0)
    procs = []
    calls = []

    def on_switch():
        calls.append("switch")
        procs[:] = [_proc(60, clock.t + 0.1, "douyin.exe --proxy-server=http://127.0.0.1:8080")]
        return True

    w = guard.DouyinLaunchWatcher(8080, "douyin.exe", start_ts=1000.0,
                                  list_main=lambda: list(procs), on_switch=on_switch, now=clock)
    procs[:] = [_proc(61, 1001.0)]
    assert w.poll() == "switching"
    clock.advance(0.8)
    assert w.poll() == "capturing"
    # 同一代理进程连续轮询，不应再次触发切换
    for _ in range(3):
        clock.advance(0.8)
        w.poll()
    assert calls == ["switch"]
    assert w.switch_count == 1


class _FakeProc:
    def __init__(self, pid=43210):
        self.pid = pid

    def poll(self):
        return None


def _base_cfg(tmp_path, **kw):
    d = tmp_path / "douyin.exe"
    d.write_bytes(b"")
    save = tmp_path / "save"
    link = tmp_path / "link"
    save.mkdir()
    link.mkdir()
    cfg = dict(core.DEFAULT_CONFIG, douyin_exe=str(d), bili_capture=False,
               browser_capture=False, browser_edge=False, browser_chrome=False,
               use_watchdog=False, port=18080, save_dir=str(save), link_dir=str(link),
               language="zh")
    cfg.update(kw)
    return cfg


def test_start_capture_auto_mode_restarts_already_open_douyin(tmp_path, monkeypatch):
    cfg = _base_cfg(tmp_path)
    assert cfg["client_auto_reopen"] is True
    logs = []
    ensure_calls = []
    restart_calls = []

    snap_state = {"mitm": [], "running": False, "douyin_all": 1, "douyin_main": 1,
                  "douyin_proxied": 0, "douyin_proxy_ports": []}

    def fake_snapshot(c):
        return {
            "running": snap_state["running"], "listening": False,
            "mitm_pids": list(snap_state["mitm"]), "mitm_worker_ports": [],
            "watchdog_pids": [], "douyin_watcher_pids": [], "browser_worker_pids": [],
            "douyin_all": snap_state["douyin_all"], "douyin_main": snap_state["douyin_main"],
            "douyin_proxied": snap_state["douyin_proxied"],
            "douyin_proxy_ports": list(snap_state["douyin_proxy_ports"]),
            "browser_proxied": 0, "browser_worker": False, "proxy_risky": False,
            "bili": {"installed": False, "watching": False},
        }

    def fake_restart_douyin(c, with_proxy, log=None, launch_if_missing=True):
        restart_calls.append((bool(with_proxy), bool(launch_if_missing)))
        assert launch_if_missing is False  # 自动模式只重开已打开的抖音，绝不凭空弹出
        if not (snap_state["douyin_all"] > 0):
            return True, "抖音当前未运行，未自动启动"
        snap_state["douyin_proxied"] = 1
        snap_state["douyin_proxy_ports"] = [int(c.get("port", 18080))]
        return True, "抖音已以自动保存模式启动"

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
    monkeypatch.setattr(core, "_launch_mitm_worker", lambda c, up, log=None: (True, "", _FakeProc()))
    monkeypatch.setattr(core, "ensure_ca_trusted", lambda log=None: (True, "证书测试"))
    monkeypatch.setattr(core, "test_proxy_https", lambda p, *a, **k: (True, "HTTPS 自检通过 (200)"))
    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "douyin_proxied_on_port", lambda c: snap_state["douyin_proxied"] > 0)
    monkeypatch.setattr(core, "count_estab", lambda p: 1)
    monkeypatch.setattr(core.time, "sleep", lambda s: None)
    monkeypatch.setattr(core, "restart_douyin", fake_restart_douyin)

    def fake_ensure_aux(c, log=None, start_ts=None):
        ensure_calls.append(start_ts)
        return True

    monkeypatch.setattr(core, "_ensure_aux", fake_ensure_aux)

    ok, msg = core.start_capture(cfg, logs.append)
    assert ok is True
    assert restart_calls == [(True, False)]
    assert ensure_calls and ensure_calls[0] is not None
    assert "自动保存已开启：抖音" in msg
    assert "自动重启没有成功" not in msg
    assert any("抖音已自动重启并进入自动保存模式" in x for x in logs)


def test_start_capture_manual_mode_never_restarts_already_open_douyin(tmp_path, monkeypatch):
    cfg = _base_cfg(tmp_path, client_auto_reopen=False)
    logs = []
    restart_calls = []
    snap_state = {"running": False, "douyin_all": 1, "douyin_main": 1, "douyin_proxied": 0,
                  "douyin_proxy_ports": []}

    def fake_snapshot(c):
        return {
            "running": False, "listening": False, "mitm_pids": [], "mitm_worker_ports": [],
            "watchdog_pids": [], "douyin_watcher_pids": [], "browser_worker_pids": [],
            "douyin_all": snap_state["douyin_all"], "douyin_main": snap_state["douyin_main"],
            "douyin_proxied": snap_state["douyin_proxied"],
            "douyin_proxy_ports": list(snap_state["douyin_proxy_ports"]),
            "browser_proxied": 0, "browser_worker": False, "proxy_risky": False,
            "bili": {"installed": False, "watching": False},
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
    monkeypatch.setattr(core, "_launch_mitm_worker", lambda c, up, log=None: (True, "", _FakeProc()))
    monkeypatch.setattr(core, "ensure_ca_trusted", lambda log=None: (True, "证书测试"))
    monkeypatch.setattr(core, "test_proxy_https", lambda p, *a, **k: (True, "HTTPS 自检通过 (200)"))
    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "douyin_proxied_on_port", lambda c: False)
    monkeypatch.setattr(core, "restart_douyin",
                        lambda *a, **k: restart_calls.append(a) or (True, "should not be called"))
    monkeypatch.setattr(core, "_ensure_aux", lambda c, log=None, start_ts=None: True)

    ok, msg = core.start_capture(cfg, logs.append)
    assert ok is True
    assert restart_calls == []
    assert "手动重启模式：抖音当前已打开但未接入保存" in msg
    assert "重新打开所选客户端" in msg
    assert any("手动重启模式：不会自动重开抖音" in x for x in logs)


def test_start_capture_when_no_douyin_running_enters_wait_without_launch(tmp_path, monkeypatch):
    cfg = _base_cfg(tmp_path)
    logs = []
    ensure_calls = []
    restart_calls = []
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
    monkeypatch.setattr(core, "_launch_mitm_worker", lambda c, up, log=None: (True, "", _FakeProc()))
    monkeypatch.setattr(core, "ensure_ca_trusted", lambda log=None: (True, "证书测试"))
    monkeypatch.setattr(core, "test_proxy_https", lambda p, *a, **k: (True, "HTTPS 自检通过 (200)"))
    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "douyin_proxied_on_port", lambda c: False)
    monkeypatch.setattr(core, "count_estab", lambda p: 0)
    monkeypatch.setattr(core, "restart_douyin",
                        lambda *a, **k: restart_calls.append(a) or (True, "no"))
    monkeypatch.setattr(core, "_ensure_aux",
                        lambda c, log=None, start_ts=None: ensure_calls.append(start_ts) or True)
    monkeypatch.setattr(core.subprocess, "Popen",
                        lambda *a, **k: popen_calls.append((a, k)))

    ok, msg = core.start_capture(cfg, logs.append)
    assert ok is True
    assert restart_calls == []
    assert popen_calls == []  # 没有拉起抖音
    assert ensure_calls and ensure_calls[0] is not None
    assert "不会主动弹出抖音" in msg
    assert "你自己打开抖音后自动启用保存" in msg
    assert any("软件不会主动弹出抖音" in x for x in logs)


def test_start_capture_reuse_manual_mode_kills_stale_worker_and_does_not_restart_douyin(tmp_path, monkeypatch):
    cfg = _base_cfg(tmp_path, client_auto_reopen=False)
    logs = []
    killed = []
    ensure_calls = []
    restart_calls = []

    def fake_snapshot(c):
        return {
            "running": True, "listening": True, "mitm_pids": [101, 102],
            "mitm_worker_ports": [{"pid": 101, "port": 8081}, {"pid": 102, "port": 18080}],
            "watchdog_pids": [], "douyin_watcher_pids": [], "browser_worker_pids": [],
            "douyin_all": 1, "douyin_main": 1, "douyin_proxied": 0, "douyin_proxy_ports": [],
            "browser_proxied": 0, "browser_worker": False, "proxy_risky": False,
            "bili": {"installed": False, "watching": False},
        }

    monkeypatch.setattr(core, "snapshot", fake_snapshot)
    monkeypatch.setattr(core, "_pid_listening_on", lambda p: 102)
    monkeypatch.setattr(core, "_kill_pids", lambda pids, timeout=4.0: killed.extend(list(pids)))
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": "", "chrome": ""})
    monkeypatch.setattr(core, "_runtime_missing", lambda cfg=None: [])
    monkeypatch.setattr(core, "ensure_dirs", lambda c: None)
    monkeypatch.setattr(core, "save_runtime_settings", lambda c: None)
    monkeypatch.setattr(core, "clean_system_proxy", lambda p, log=None: (False, []))
    monkeypatch.setattr(core, "upstream_needs_refresh", lambda c, s: False)
    monkeypatch.setattr(core, "ensure_ca_trusted", lambda log=None: (True, "证书测试"))
    monkeypatch.setattr(core, "douyin_proxied_on_port", lambda c: False)
    monkeypatch.setattr(core, "restart_douyin",
                        lambda *a, **k: restart_calls.append(a) or (True, "no"))
    monkeypatch.setattr(core, "_ensure_aux",
                        lambda c, log=None, start_ts=None: ensure_calls.append(start_ts) or True)

    ok, msg = core.start_capture(cfg, logs.append)
    assert ok is True
    # 仅清理端口不符的残留 worker 101，保留当前端口监听者 102
    assert killed == [101]
    assert restart_calls == []
    assert ensure_calls and ensure_calls[0] is not None
    assert "手动重启模式：抖音当前已打开但未接入保存" in msg


def test_start_watchdog_passes_watch_and_recover_flags(tmp_path, monkeypatch):
    guard_script = tmp_path / "worker_guard.py"
    guard_script.write_text("# stub", encoding="utf-8")
    calls = []
    logs = []

    class FakePopen:
        def __init__(self, args, **kwargs):
            calls.append((list(args), kwargs))

    monkeypatch.setattr(core, "WORKER_GUARD", str(guard_script))
    monkeypatch.setattr(core, "PYTHONW", "pythonw-stub")
    monkeypatch.setattr(core, "GUARD_LOG", str(tmp_path / "guard.log"))
    monkeypatch.setattr(core, "LOGS_DIR", str(tmp_path))
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": "", "chrome": ""})
    monkeypatch.setattr(core, "_our_mitm_pid_on_port", lambda p: 555)
    monkeypatch.setattr(core, "subprocess", core.subprocess)
    monkeypatch.setattr(core.subprocess, "Popen", FakePopen)
    cfg = _base_cfg(tmp_path)

    ok = core.start_watchdog(cfg, logs.append, watch_douyin=True, recover_service=False,
                             start_ts=1234.5)
    assert ok is True
    assert len(calls) == 1
    args = calls[0][0]
    assert "worker_guard.py" in args[2]
    assert "--watch-douyin" in args and "--no-recover-service" in args
    assert args[args.index("--start-ts") + 1] == "1234.5"
    assert args[args.index("--mitm-pid") + 1] == "555"

    calls.clear()
    ok = core.start_watchdog(cfg, logs.append, watch_douyin=True, recover_service=True,
                             start_ts=99.0)
    assert ok is True
    args = calls[0][0]
    assert "--watch-douyin" in args and "--no-recover-service" not in args


def test_snapshot_distinguishes_douyin_watcher_and_records_mitm_ports(monkeypatch):
    class FakeProc:
        def __init__(self, pid, name, cmd):
            self.pid = pid
            self.info = {"pid": pid, "name": name, "cmdline": cmd}

    procs = [
        FakeProc(201, "python.exe", ["python", "worker_guard.py", "--watch-douyin",
                                     "--data-dir", core.DATA_DIR]),
        FakeProc(202, "python.exe", ["python", "worker_guard.py", "--no-recover-service",
                                     "--watch-douyin", "--data-dir", core.DATA_DIR]),
        FakeProc(203, "python.exe", ["python", "worker_mitm.py", "--listen-host", "127.0.0.1",
                                     "--listen-port", "18080", "--set",
                                     "confdir=%s\\mitmproxy" % core.DATA_DIR]),
    ]
    monkeypatch.setattr(core.psutil, "process_iter", lambda *a, **k: iter(procs))
    monkeypatch.setattr(core, "port_listening", lambda port: True)
    monkeypatch.setattr(core, "_classify_system_proxy",
                        lambda port=None: {"enabled": False, "external": False, "risky": False,
                                           "local": None, "owner": "", "server": "", "upstream_url": ""})
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": "", "chrome": ""})
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda key, port: False)
    monkeypatch.setattr(core, "get_bili_runtime", lambda cfg: {"installed": False, "exe": "",
                                                               "watching": False})
    cfg = dict(core.DEFAULT_CONFIG, port=18080)
    snap = core.snapshot(cfg)
    assert snap["watchdog_pids"] == [201]
    assert snap["douyin_watcher_pids"] == [202]
    assert snap["mitm_pids"] == [203]
    assert snap["mitm_worker_ports"] == [{"pid": 203, "port": 18080}]
    assert snap["watchdog"] is True and snap["douyin_watcher"] is True
    assert snap["running"] is True


def test_stale_mitm_pids_keeps_listener_on_current_port(monkeypatch):
    snap = {"mitm_worker_ports": [{"pid": 1, "port": 8080},
                                  {"pid": 2, "port": 8080},
                                  {"pid": 3, "port": 8081}]}
    monkeypatch.setattr(core, "_pid_listening_on", lambda p: 2)
    assert sorted(core._stale_mitm_pids(snap, 8080)) == [1, 3]
    monkeypatch.setattr(core, "_pid_listening_on", lambda p: 0)
    assert sorted(core._stale_mitm_pids(snap, 8080)) == [2, 3]