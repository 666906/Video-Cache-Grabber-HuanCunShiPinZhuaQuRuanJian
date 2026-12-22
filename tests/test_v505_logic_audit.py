# -*- coding: utf-8 -*-
"""v5.0.5 逻辑审计专项回归：
- 可见窗口口径与 UI 状态一致（后台残留不算运行中）
- 自动重启/停止清理绝不拉起未打开或仅托盘驻留的客户端
- 启动清理不删除保存目录中用户未完成的可见 .part/.ytdl
- 重放历史任务不会把终态任务重新挂起/覆盖
- 大文件确认等待可被取消及时打断；阈值提示动态显示
- CLI 不对用户取消/拒绝/磁盘不足做无意义重试
"""
import os
import threading
import time

import pytest

import app_core as core
import browser_worker as bw
import download_confirm as dc
import vc_cli
import worker_guard as guard


class _FakeProc:
    def __init__(self, pid, cmd=None, name="", info=None):
        self.pid = pid
        self._cmd = list(cmd or [])
        self.info = info

    def cmdline(self):
        return list(self._cmd)


def _cfg(tmp_path, **kw):
    save = tmp_path / "save"
    link = tmp_path / "link"
    save.mkdir(exist_ok=True)
    link.mkdir(exist_ok=True)
    cfg = dict(core.DEFAULT_CONFIG, port=18080, save_dir=str(save), link_dir=str(link),
               douyin_exe=str(tmp_path / "douyin.exe"), bili_exe=str(tmp_path / "bilibili.exe"),
               bili_capture=False, language="zh")
    cfg.update(kw)
    return cfg


def _visible_tests_stubs(monkeypatch):
    monkeypatch.setattr(core, "_classify_system_proxy",
                        lambda port=None: {"enabled": False, "external": False, "risky": False,
                                           "local": None, "owner": "", "server": "", "upstream_url": ""})
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": "msedge.exe", "chrome": ""})
    monkeypatch.setattr(core, "get_bili_runtime",
                        lambda cfg: {"installed": True, "exe": "", "watching": False})
    monkeypatch.setattr(core, "port_listening", lambda port: False)
    monkeypatch.setattr(core, "_pid_listening_on", lambda port: 0)
    monkeypatch.setattr(core, "count_estab", lambda port: 0)


def test_v505_snapshot_ui_running_uses_visible_window(tmp_path, monkeypatch):
    (tmp_path / "douyin.exe").write_bytes(b"")
    (tmp_path / "bilibili.exe").write_bytes(b"")
    def _snap_proc(pid, cmd, name):
        return _FakeProc(pid, cmd, name=name, info={"pid": pid, "name": name, "cmdline": cmd})
    procs = [
        _snap_proc(601, ["msedge.exe", "--profile-directory=Default"], "msedge.exe"),
        _snap_proc(701, ["bilibili.exe"], "bilibili.exe"),
        _snap_proc(801, ["douyin.exe"], "douyin.exe"),
    ]
    monkeypatch.setattr(core.psutil, "process_iter", lambda *a, **k: iter(procs))
    _visible_tests_stubs(monkeypatch)

    monkeypatch.setattr(core, "_visible_window_pids", lambda: set())
    snap = core.snapshot(_cfg(tmp_path))
    assert snap["browsers"]["edge"]["running"] is False
    assert snap["browsers"]["edge"]["has_background"] is True
    assert snap["bili"]["running"] is False
    assert snap["bili"]["has_background"] is True
    assert snap["bili_running"] is False
    assert snap["douyin_visible"] == 0 and snap["bili_visible"] == 0
    # 兼容旧字段仍保留主进程统计，不破坏旧调用方
    assert snap["browser_main_counts"]["edge"] == 1
    assert snap["bili_main"] == 1 and snap["douyin_main"] == 1

    monkeypatch.setattr(core, "_visible_window_pids", lambda: {601, 701, 801})
    snap2 = core.snapshot(_cfg(tmp_path))
    assert snap2["browsers"]["edge"]["running"] is True
    assert snap2["browsers"]["edge"]["has_background"] is False
    assert snap2["bili"]["running"] is True
    assert snap2["bili"]["has_background"] is False
    assert snap2["bili_running"] is True
    assert snap2["douyin_visible"] == 1 and snap2["bili_visible"] == 1


def test_v505_client_open_and_visible_window_helpers(tmp_path, monkeypatch):
    (tmp_path / "douyin.exe").write_bytes(b"")
    (tmp_path / "bilibili.exe").write_bytes(b"")
    cfg = _cfg(tmp_path)
    main = _FakeProc(901, ["douyin.exe"])
    child = _FakeProc(902, ["douyin.exe", "--type=renderer"])
    monkeypatch.setattr(core, "get_douyin_procs", lambda c=None: [main, child])
    monkeypatch.setattr(core, "get_bili_procs", lambda c=None: [main, child])
    monkeypatch.setattr(core, "_visible_window_pids", lambda: set())
    assert core.douyin_is_open(cfg) is False
    assert core.bili_is_open(cfg) is False
    # 只有子进程/渲染进程即使 PID 可见也不算主窗口
    assert core._procs_have_visible_window([child]) is False
    monkeypatch.setattr(core, "_visible_window_pids", lambda: {901})
    assert core.douyin_is_open(cfg) is True
    assert core.bili_is_open(cfg) is True
    # 非 Windows/无法枚举窗口时保守退回“有主进程即已打开”
    monkeypatch.setattr(core, "_visible_window_pids", lambda: None)
    assert core._procs_have_visible_window([main]) is True
    assert core._procs_have_visible_window([]) is False


def test_v505_restart_douyin_tray_only_cleans_without_launch(tmp_path, monkeypatch):
    exe = tmp_path / "douyin.exe"
    exe.write_bytes(b"")
    cfg = _cfg(tmp_path)
    proc = _FakeProc(921, ["douyin.exe"])
    killed, spawned = [], []
    monkeypatch.setattr(core, "get_douyin_procs", lambda c=None: [proc])
    monkeypatch.setattr(core, "_visible_window_pids", lambda: set())
    monkeypatch.setattr(core, "_kill_pids", lambda pids, timeout=6.0: killed.extend(pids))
    monkeypatch.setattr(core, "_wait_no_douyin", lambda c, t=6.0: True)
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: spawned.append(a))
    ok, msg = core.restart_douyin(cfg, True, launch_if_missing=False)
    assert ok is True
    assert "未自动弹出" in msg
    assert killed == [921]
    assert spawned == []
    # 未运行时不启动
    killed.clear()
    monkeypatch.setattr(core, "get_douyin_procs", lambda c=None: [])
    ok2, msg2 = core.restart_douyin(cfg, True, launch_if_missing=False)
    assert ok2 is True and "未自动启动" in msg2
    assert killed == [] and spawned == []


def test_v505_restart_bili_tray_only_cleans_without_launch(tmp_path, monkeypatch):
    exe = tmp_path / "bilibili.exe"
    exe.write_bytes(b"")
    cfg = _cfg(tmp_path)
    proc = _FakeProc(931, ["bilibili.exe"])
    killed, spawned = [], []
    monkeypatch.setattr(core, "_is_bili_exe", lambda p: bool(p))
    monkeypatch.setattr(core, "get_bili_procs", lambda c=None: [proc])
    monkeypatch.setattr(core, "_visible_window_pids", lambda: set())
    monkeypatch.setattr(core, "_kill_pids", lambda pids, timeout=6.0: killed.extend(pids))
    monkeypatch.setattr(core, "_wait_no_bili", lambda t=6.0: True)
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: spawned.append(a))
    ok, msg = core.restart_bili_client(cfg, exe=str(exe), launch_if_missing=False)
    assert ok is True and "未自动弹出" in msg
    assert killed == [931] and spawned == []
    killed.clear()
    monkeypatch.setattr(core, "get_bili_procs", lambda c=None: [])
    ok2, msg2 = core.restart_bili_client(cfg, exe=str(exe), launch_if_missing=False)
    assert ok2 is True and "未自动启动" in msg2
    assert killed == [] and spawned == []


def test_v505_stop_cleanup_and_emergency_never_launch_client(tmp_path, monkeypatch):
    exe = tmp_path / "douyin.exe"
    exe.write_bytes(b"")
    cfg = _cfg(tmp_path)
    calls = []

    def fake_restart(c, with_proxy, log=None, launch_if_missing=True):
        calls.append(("restart_douyin", bool(with_proxy), bool(launch_if_missing)))
        return True, "ok"

    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "kill_aux", lambda *a, **k: None)
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "clean_system_proxy", lambda p, log=None: (False, []))
    monkeypatch.setattr(core, "get_douyin_proxied_procs", lambda c: [object()])
    monkeypatch.setattr(core, "restart_douyin", fake_restart)
    monkeypatch.setattr(core, "restore_browsers_plain", lambda c, log=None, keys=None: ([], []))
    monkeypatch.setattr(core, "cleanup_background_processes", lambda c, log=None: ([], []))
    monkeypatch.setattr(core, "_snapshot_for_cleanup", lambda c: {})
    monkeypatch.setattr(core, "snapshot", lambda c: {})
    monkeypatch.setattr(core, "_classify_system_proxy",
                        lambda port=None: {"enabled": False, "external": False, "risky": False})
    monkeypatch.setattr(core, "test_direct_net", lambda t=8: (True, 200))

    ok, _ = core.stop_capture(cfg, lambda s: None)
    assert ok is True
    assert calls[-1] == ("restart_douyin", False, False)

    calls.clear()
    core._cleanup_proxy(cfg, lambda s: None)
    assert calls == [("restart_douyin", False, False)]

    calls.clear()
    ok3, _ = core.emergency_restore(cfg, lambda s: None)
    assert ok3 is True
    assert calls == [("restart_douyin", False, False)]


def test_v505_worker_guard_douyin_visible_helper():
    main = _FakeProc(941, ["douyin.exe"])
    child = _FakeProc(942, ["douyin.exe", "--type=renderer"])
    cmd_of = lambda p: " ".join(p.cmdline())
    assert guard.douyin_had_visible_window([main, child], cmd_of, set()) is False
    assert guard.douyin_had_visible_window([main, child], cmd_of, {942}) is False
    assert guard.douyin_had_visible_window([main, child], cmd_of, {941}) is True
    assert guard.douyin_had_visible_window([child], cmd_of, {942}) is False
    # 无法枚举窗口时保守认为有可见窗口（保持旧行为）
    assert guard.douyin_had_visible_window([main], cmd_of, None) is True
    assert guard.douyin_had_visible_window([], cmd_of, None) is False


def test_v505_task_dispatch_replay_does_not_rehold_terminal_job(monkeypatch):
    key = "v505_replay_key"
    job = {"key": key, "ts": 100.0, "manual_hold": True, "url": "https://example.com/x"}
    rec = {"status": "failed", "err": "old failure", "ts": 101.0, "job_ts": 100.0}
    processed = {key: rec}
    state = {"processed": processed}
    with bw._CTL_LOCK:
        bw._HELD_JOBS.pop(key, None)
        bw._APPROVED_KEYS.discard(key)
        bw._JOB_SPECS.pop(key, None)
    monkeypatch.setattr(bw, "_task_store", None)
    bw._task_main_dispatch(job, key, state, processed)
    with bw._CTL_LOCK:
        assert key not in bw._HELD_JOBS
        assert key in bw._JOB_SPECS  # 保留重试所需的原任务定义
    assert processed[key] == rec  # 不覆盖原终态记录

    # 对照：真正新的手动等待任务仍应正常挂起
    key2 = "v505_fresh_hold_key"
    job2 = {"key": key2, "ts": 200.0, "manual_hold": True}
    with bw._CTL_LOCK:
        bw._HELD_JOBS.pop(key2, None)
        bw._JOB_SPECS.pop(key2, None)
    bw._task_main_dispatch(job2, key2, state, {})
    with bw._CTL_LOCK:
        assert key2 in bw._HELD_JOBS
        bw._HELD_JOBS.pop(key2, None)
        bw._JOB_SPECS.pop(key2, None)


def test_v505_large_confirm_prompt_cancellable_and_threshold_dynamic(tmp_path, monkeypatch):
    # 阈值显示使用当前覆盖值，而不是写死 1 GB
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", str(2 * 1024 ** 3))
    assert dc.threshold_text() == "2 GB"
    assert "超过 2 GB" in dc.declined_message(3 * 1024 ** 3)
    monkeypatch.delenv("DY_LARGE_CONFIRM_BYTES", raising=False)
    assert dc.threshold_text() == "1 GB"
    assert "超过 1 GB" in dc.declined_message(2 * 1024 ** 3)

    # 大文件确认等待期间用户取消：应立刻抛 _JobCancelled，而不是卡到 300 秒确认超时
    key = "v505_confirm_cancel"
    ev = threading.Event()
    captured = {}

    class FakeProc:
        pid = 0

        def __init__(self):
            self.stdout = iter(["__DY_SIZE__:2097152\n"])
            self.killed = False

        def wait(self):
            return 0

    def fake_confirm(proc, size, title="", site="", kind="", cancel_event=None):
        captured["cancel_event"] = cancel_event
        assert cancel_event is not None and not cancel_event.is_set()
        ev.set()
        return False, "cancelled"

    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "1048576")
    monkeypatch.setattr(dc, "maybe_pause_and_confirm", fake_confirm)
    monkeypatch.setattr(bw, "_popen_tracked", lambda *a, **k: FakeProc())
    monkeypatch.setattr(bw, "_kill_proc_tree", lambda proc: setattr(proc, "killed", True))
    with bw._CTL_LOCK:
        bw._JOB_CANCEL[key] = ev
    bw._CURRENT_JOB.key = key
    try:
        with pytest.raises(bw._JobCancelled):
            bw._run_ytdlp_once(["yt-dlp"], str(tmp_path))
    finally:
        bw._CURRENT_JOB.key = ""
        with bw._CTL_LOCK:
            bw._JOB_CANCEL.pop(key, None)
    assert captured.get("cancel_event") is not None
    assert captured["cancel_event"].is_set() is True


def test_v505_cli_does_not_retry_user_cancel_or_denied(monkeypatch):
    attempts = []

    def fake_dl(url, cfg, on_line=None, on_progress=None):
        attempts.append(url)
        return False, "用户取消下载（文件约 2 GB，超过 1 GB）", ""

    monkeypatch.setattr(vc_cli.core, "run_link_download", fake_dl)
    monkeypatch.setattr(vc_cli.time, "sleep", lambda s: None)
    res = vc_cli._download_one("https://example.com/v", {"link_dir": "."}, quiet=True, retries=4)
    assert res["ok"] is False and res["attempts"] == 1
    assert len(attempts) == 1

    # 普通网络失败仍然按 retries 重试
    attempts.clear()
    monkeypatch.setattr(vc_cli.core, "run_link_download",
                        lambda url, cfg, on_line=None, on_progress=None:
                        attempts.append(url) or (False, "连接超时", ""))
    res2 = vc_cli._download_one("https://example.com/v", {"link_dir": "."}, quiet=True, retries=2)
    assert res2["attempts"] == 3 and len(attempts) == 3