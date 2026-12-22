"""退出清理回归：界面关闭时后台守卫/worker/端口/下载子进程必须全部收尾。"""
import sys
import threading

import pytest

import app_core as core
import douyin_helper as ui


@pytest.fixture(autouse=True)
def _reset_shutdown_state():
    core.reset_shutdown()
    yield
    core.reset_shutdown()


def _cfg(tmp_path, port=18082):
    return {
        "port": port, "save_dir": str(tmp_path / "out"), "link_dir": str(tmp_path / "links"),
        "douyin_exe": str(tmp_path / "douyin.exe"), "restore_on_exit": True,
        "use_watchdog": True, "client_auto_reopen": True, "browser_auto_reopen": True,
    }


def test_background_shutdown_needed_includes_douyin_watcher_only():
    assert core.background_shutdown_needed({}) is False
    assert core.background_shutdown_needed({"douyin_watcher_pids": [4321]}) is True
    assert core.background_shutdown_needed({"running": True}) is True
    assert core.background_shutdown_needed({"watchdog_pids": [1]}) is True
    assert core.background_shutdown_needed({"browser_worker_pids": [2]}) is True
    assert core.background_shutdown_needed({"proxy_risky": True}) is True


def test_cleanup_background_processes_kills_all_kinds_and_verifies(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    states = [
        {"watchdog_pids": [10], "douyin_watcher_pids": [11], "mitm_pids": [12],
         "browser_worker_pids": [13], "mitm_worker_ports": [{"pid": 12, "port": 18082}]},
        {}, {},
    ]
    killed = []

    def fake_snap(c):
        return states.pop(0) if states else {}

    monkeypatch.setattr(core, "snapshot", fake_snap)
    monkeypatch.setattr(core, "_kill_pids", lambda pids, timeout=5.0: killed.append(list(pids)))
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)

    logs = []
    remaining, busy = core.cleanup_background_processes(cfg, logs.append)
    assert remaining == [] and busy == []
    assert killed and set(killed[0]) == {10, 11, 12, 13}
    assert any("清理" in s for s in logs)


def test_cleanup_background_processes_releases_own_port_and_reports_leftover(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, port=18083)
    listening = {18083: True}
    states = [
        {"mitm_pids": [], "watchdog_pids": [], "douyin_watcher_pids": [],
         "browser_worker_pids": [], "mitm_worker_ports": []},
        {}, {},
    ]
    killed_ports = []

    monkeypatch.setattr(core, "snapshot", lambda c: states.pop(0) if states else {})
    monkeypatch.setattr(core, "port_listening", lambda p: bool(listening.get(int(p))))
    monkeypatch.setattr(core, "_our_mitm_pid_on_port", lambda p: 777 if int(p) == 18083 else 0)

    def fake_kill_port(p, timeout=2.0):
        killed_ports.append(int(p))
        listening[int(p)] = False
        return True

    monkeypatch.setattr(core, "_kill_mitm_listener_on_port", fake_kill_port)
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)

    remaining, busy = core.cleanup_background_processes(cfg)
    assert remaining == [] and busy == []
    assert killed_ports == [18083]

    # 端口杀不掉时必须把残留如实报告出来
    monkeypatch.setattr(core, "snapshot", lambda c: {})
    monkeypatch.setattr(core, "port_listening", lambda p: int(p) == 18083)
    monkeypatch.setattr(core, "_our_mitm_pid_on_port", lambda p: 777)
    monkeypatch.setattr(core, "_kill_mitm_listener_on_port", lambda p, timeout=2.0: True)
    remaining, busy = core.cleanup_background_processes(cfg)
    assert busy == [18083]


def test_stop_capture_reports_leftover_background(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "kill_aux", lambda *a, **k: None)
    monkeypatch.setattr(core, "snapshot", lambda c: {"mitm_pids": [], "browser_worker_pids": []})
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "clean_system_proxy", lambda p, log=None: (False, []))
    monkeypatch.setattr(core, "get_douyin_proxied_procs", lambda c: [])
    monkeypatch.setattr(core, "restore_browsers_plain", lambda *a, **k: ([], []))
    monkeypatch.setattr(core, "cleanup_background_processes", lambda c, log=None: ([999], [18082]))

    ok, msg = core.stop_capture(cfg, restart_douyin_plain=False, restore_browsers=False)
    assert ok is False
    assert "后台未完全退出" in msg and "999" in msg and "18082" in msg


class _FakeEvent:
    def __init__(self):
        self.accepted = False

    def accept(self):
        self.accepted = True


class _FakeWin:
    def __init__(self, restore_on_exit=True, proc="dlproc"):
        self.busy = False
        self.dl_running = proc is not None
        self.dl_cancel = threading.Event()
        self.dl_proc_holder = {"proc": proc} if proc is not None else {}
        self.diag_dialog = None
        self.cfg = {"restore_on_exit": restore_on_exit, "port": 18084}
        self.hidden = False

    def hide(self):
        self.hidden = True


def test_close_event_cancels_download_tree_stops_capture_and_cleans_fallback(monkeypatch):
    win = _FakeWin(restore_on_exit=True)
    ev = _FakeEvent()
    calls = []
    monkeypatch.setattr(ui.core, "terminate_process_tree",
                        lambda proc, timeout=5.0: calls.append(("tree", proc, timeout)))
    monkeypatch.setattr(ui.core, "snapshot", lambda c: {"douyin_watcher_pids": [4321]})
    monkeypatch.setattr(ui.core, "stop_capture",
                        lambda c, **k: calls.append(("stop", c.get("port"))) or (True, ""))
    monkeypatch.setattr(ui.core, "cleanup_background_processes",
                        lambda c, log=None: calls.append(("cleanup", c.get("port"))) or ([], []))
    monkeypatch.setattr(ui, "QApplication", type("QA", (), {"processEvents": staticmethod(lambda: None)}))

    ui.MainWindow.closeEvent(win, ev)

    assert win.dl_cancel.is_set()
    assert calls[0][0] == "tree" and calls[0][1] == "dlproc"
    assert ("stop", 18084) in calls
    assert ("cleanup", 18084) in calls
    assert win.hidden is True and ev.accepted is True


def test_close_event_cleans_fallback_when_stop_capture_raises(monkeypatch):
    win = _FakeWin(restore_on_exit=True, proc=None)
    ev = _FakeEvent()
    calls = []
    monkeypatch.setattr(ui.core, "snapshot", lambda c: {"watchdog_pids": [1]})
    monkeypatch.setattr(ui.core, "stop_capture", lambda c, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(ui.core, "cleanup_background_processes",
                        lambda c, log=None: calls.append("cleanup") or ([], []))
    monkeypatch.setattr(ui, "QApplication", type("QA", (), {"processEvents": staticmethod(lambda: None)}))

    ui.MainWindow.closeEvent(win, ev)
    assert calls == ["cleanup"]
    assert ev.accepted is True


def test_close_event_respects_restore_on_exit_false(monkeypatch):
    win = _FakeWin(restore_on_exit=False, proc=None)
    ev = _FakeEvent()
    called = []
    monkeypatch.setattr(ui.core, "snapshot", lambda c: {"watchdog_pids": [1]})
    monkeypatch.setattr(ui.core, "stop_capture", lambda *a, **k: called.append("stop"))
    monkeypatch.setattr(ui.core, "cleanup_background_processes", lambda *a, **k: called.append("cleanup"))
    ui.MainWindow.closeEvent(win, ev)
    assert called == []
    assert ev.accepted is True
    # 即使保留后台自动保存，界面退出后也不能再由倒计时/后台线程新拉起进程
    assert core.shutdown_requested() is True


def test_close_event_sets_shutdown_flag_before_snapshot(monkeypatch):
    win = _FakeWin(restore_on_exit=True, proc=None)
    ev = _FakeEvent()
    seen = {}

    def fake_snap(c):
        seen["flag"] = core.shutdown_requested()
        return {"watchdog_pids": [1]}

    monkeypatch.setattr(ui.core, "snapshot", fake_snap)
    monkeypatch.setattr(ui.core, "stop_capture", lambda c, **k: (True, ""))
    monkeypatch.setattr(ui.core, "cleanup_background_processes", lambda c, log=None: ([], []))
    monkeypatch.setattr(ui, "QApplication", type("QA", (), {"processEvents": staticmethod(lambda: None)}))
    ui.MainWindow.closeEvent(win, ev)
    assert seen.get("flag") is True


def test_spawn_process_blocked_after_begin_shutdown_and_tracks_holder():
    holder = {}

    def fake_popen(args, **kw):
        return "POPEN:" + " ".join(args)

    real = core.subprocess.Popen
    core.subprocess.Popen = fake_popen
    try:
        proc = core._spawn_process(["x", "y"], track=holder)
        assert proc == "POPEN:x y" and holder.get("proc") == proc
        core.begin_shutdown()
        with pytest.raises(RuntimeError):
            core._spawn_process(["x"])
        # 退出时仍允许把用户客户端以普通模式恢复启动（仅此例外）
        assert core._spawn_process(["douyin.exe"], allow_shutdown=True) == "POPEN:douyin.exe"
        assert core.shutdown_requested() is True
    finally:
        core.subprocess.Popen = real
        core.reset_shutdown()


def test_restart_browser_uses_plain_fallback_during_shutdown(tmp_path, monkeypatch):
    exe = tmp_path / "msedge.exe"
    exe.write_bytes(b"")
    cfg = _cfg(tmp_path)
    launched = []
    monkeypatch.setattr(core, "get_browser_procs", lambda key: [])
    monkeypatch.setattr(core, "get_browser_main_procs", lambda key: [object()])
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda key, port: False)
    monkeypatch.setattr(core.subprocess, "Popen",
                        lambda args, **kw: launched.append(list(args)) or type("P", (), {"pid": 1})())
    core.begin_shutdown()
    ok, msg = core.restart_browser(cfg, "edge", with_proxy=True, exe=str(exe), launch_if_missing=True)
    assert ok is False and "普通模式" in msg
    assert len(launched) == 1
    assert launched[0][0] == str(exe)
    assert not any("--proxy-server" in a for a in launched[0])


def test_restart_douyin_uses_plain_fallback_during_shutdown(tmp_path, monkeypatch):
    exe = tmp_path / "douyin.exe"
    exe.write_bytes(b"")
    cfg = _cfg(tmp_path)
    cfg["douyin_exe"] = str(exe)
    launched = []
    monkeypatch.setattr(core, "get_douyin_procs", lambda c: [])
    monkeypatch.setattr(core, "snapshot", lambda c: {"douyin_main": 1})
    monkeypatch.setattr(core, "LOGS_DIR", str(tmp_path))
    monkeypatch.setattr(core, "DOUYIN_LAUNCH_LOG", str(tmp_path / "launch.log"))
    monkeypatch.setattr(core.time, "sleep", lambda s: None)
    monkeypatch.setattr(core.subprocess, "Popen",
                        lambda args, **kw: launched.append(list(args)) or type("P", (), {"pid": 1})())
    core.begin_shutdown()
    ok, msg = core.restart_douyin(cfg, True, launch_if_missing=True)
    assert ok is False and "普通模式" in msg
    assert launched == [[str(exe)]]


def test_shutdown_blocks_start_capture_and_link_download(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    core.begin_shutdown()
    ok, msg = core.start_capture(cfg)
    assert ok is False and "退出" in msg
    called = []
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a: called.append("cleanup"))
    ok2, msg2, path = core.run_link_download("https://example.com/v.mp4", cfg)
    assert ok2 is False and path == "" and ("取消" in msg2 or "Cancelled" in msg2)
    assert called  # 退出时清理可能残留的半成品文件


def test_our_mitm_pid_on_port_is_isolated_by_data_dir(tmp_path, monkeypatch):
    mine = tmp_path / "mine"
    other = tmp_path / "other"
    monkeypatch.setattr(core, "DATA_DIR", str(mine))
    monkeypatch.setattr(core, "_pid_listening_on", lambda p: 424242)

    class _Proc:
        def __init__(self, cmd):
            self._cmd = cmd

        def cmdline(self):
            return self._cmd

    other_cmd = ["python.exe", r"C:\app\worker_mitm.py", "--listen-port", "18085",
                 "--set", f"confdir={other / 'mitmproxy'}"]
    monkeypatch.setattr(core.psutil, "Process", lambda pid: _Proc(other_cmd))
    assert core._our_mitm_pid_on_port(18085) == 0

    mine_cmd = ["python.exe", r"C:\app\worker_mitm.py", "--listen-port", "18085",
                "--set", f"confdir={str(mine).replace(chr(92), '/')}/mitmproxy"]
    monkeypatch.setattr(core.psutil, "Process", lambda pid: _Proc(mine_cmd))
    assert core._our_mitm_pid_on_port(18085) == 424242


def test_cleanup_uses_fallback_scan_when_snapshot_raises(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, port=18086)
    states = [
        {"mitm_pids": [601], "mitm_worker_ports": [{"pid": 601, "port": 18086}],
         "watchdog_pids": [602], "douyin_watcher_pids": [], "browser_worker_pids": []},
        {}, {},
    ]
    killed = []
    monkeypatch.setattr(core, "snapshot", lambda c: (_ for _ in ()).throw(RuntimeError("snapshot boom")))
    monkeypatch.setattr(core, "_scan_own_background_snapshot", lambda: states.pop(0) if states else {})
    monkeypatch.setattr(core, "_kill_pids", lambda pids, timeout=5.0: killed.append(list(pids)))
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)

    remaining, busy = core.cleanup_background_processes(cfg)
    assert remaining == [] and busy == []
    assert killed and set(killed[0]) == {601, 602}


def test_cleanup_tracked_kinds_differ_between_shutdown_and_normal_stop(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, port=18087)
    monkeypatch.setattr(core, "snapshot", lambda c: {})
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)
    seen = []
    monkeypatch.setattr(core, "cleanup_tracked_processes",
                        lambda kinds=None, log=None: seen.append(kinds) or [])

    core.reset_shutdown()
    core.cleanup_background_processes(cfg)
    assert seen[-1] == ("background",)
    core.begin_shutdown()
    core.cleanup_background_processes(cfg)
    assert seen[-1] is None


def test_cleanup_tracked_real_process_only_kills_its_kind(monkeypatch):
    kw = dict(stdin=core.subprocess.DEVNULL, stdout=core.subprocess.DEVNULL,
              stderr=core.subprocess.DEVNULL, creationflags=core.CREATE_NO_WINDOW)
    p = core._spawn_process([sys.executable, "-c", "import time; time.sleep(30)"],
                            kind="transient", **kw)
    user_app = core._spawn_process([sys.executable, "-c", "import time; time.sleep(30)"], **kw)
    try:
        alive = core.cleanup_tracked_processes(kinds=("transient",))
        assert p.pid not in alive
        p.wait(timeout=4)
        assert p.poll() is not None
        # kind=None 的用户客户端进程不应被退出清理误杀
        assert user_app.poll() is None
    finally:
        if user_app.poll() is None:
            user_app.kill()
            user_app.wait(timeout=4)
        core.cleanup_tracked_processes()


def test_run_capture_output_and_shutdown_guard():
    p = core._run_capture([sys.executable, "-c", "print('hello-capture')"], timeout=10, text=True)
    assert p.returncode == 0 and "hello-capture" in (p.stdout or "")
    core.begin_shutdown()
    with pytest.raises(RuntimeError):
        core._run_capture([sys.executable, "-c", "print('blocked')"], timeout=5, text=True)


def test_snapshot_survives_detection_failures(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, port=18088)
    monkeypatch.setattr(core.psutil, "process_iter", lambda attrs=None: [])
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "_classify_system_proxy", lambda p: {})
    monkeypatch.setattr(core, "detect_browsers", lambda: (_ for _ in ()).throw(RuntimeError("browser boom")))
    monkeypatch.setattr(core, "get_bili_runtime", lambda c: (_ for _ in ()).throw(RuntimeError("bili boom")))
    snap = core.snapshot(cfg)
    assert snap["state"] == "off" and snap["running"] is False
    assert snap["bili_watching"] is False
    assert snap["browsers"]["edge"]["exe"] == ""


def test_listening_ports_for_pids_collects_worker_ports(monkeypatch):
    class _Addr:
        def __init__(self, port):
            self.port = port

    class _Conn:
        def __init__(self, pid, port, status):
            self.pid = pid
            self.laddr = _Addr(port)
            self.status = status

    conns = [
        _Conn(55, 19090, core.psutil.CONN_LISTEN),
        _Conn(66, 19091, core.psutil.CONN_LISTEN),
        _Conn(55, 19092, core.psutil.CONN_ESTABLISHED),
    ]
    monkeypatch.setattr(core.psutil, "net_connections", lambda kind="tcp": conns)
    assert core._listening_ports_for_pids([55]) == {19090}


def test_stop_capture_leftover_wording_without_restore_errors(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "kill_aux", lambda *a, **k: None)
    monkeypatch.setattr(core, "snapshot", lambda c: {"mitm_pids": [], "browser_worker_pids": []})
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "clean_system_proxy", lambda p, log=None: (False, []))
    monkeypatch.setattr(core, "get_douyin_proxied_procs", lambda c: [])
    monkeypatch.setattr(core, "restore_browsers_plain", lambda *a, **k: ([], []))
    monkeypatch.setattr(core, "cleanup_background_processes", lambda c, log=None: ([], [18082]))
    ok, msg = core.stop_capture(cfg, restart_douyin_plain=False, restore_browsers=False)
    assert ok is False and "后台未完全退出" in msg and "恢复时出错" not in msg


def test_close_event_restore_false_cleans_transient_and_download_processes(monkeypatch):
    win = _FakeWin(restore_on_exit=False, proc=None)
    ev = _FakeEvent()
    seen = []
    monkeypatch.setattr(ui.core, "cleanup_tracked_processes",
                        lambda kinds=None, log=None: seen.append(kinds) or [])
    ui.MainWindow.closeEvent(win, ev)
    assert ("transient", "download") in seen
    assert ev.accepted is True