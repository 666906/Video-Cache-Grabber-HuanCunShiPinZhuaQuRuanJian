# -*- coding: utf-8 -*-
"""v5.2.8 任务一致性回归：状态机/run_id 防串写、控制命令不丢、重试幂等与崩溃恢复、
跨进程锁不被抢锁、旧 JSONL 迁移、SQLite 多进程并发写入。"""
import json
import os
import queue
import subprocess
import sys
import threading
import time

import pytest

import browser_worker as bw
import task_store as ts


@pytest.fixture(autouse=True)
def _reset_state():
    with bw._CTL_LOCK:
        bw._JOB_CANCEL.clear()
        bw._JOB_CANCEL_RID.clear()
        bw._ACTIVE_PROCS.clear()
        bw._ACTIVE_NORMAL["key"] = ""
        bw._ACTIVE_NORMAL["task_id"] = ""
        bw._PAUSED_TASKS.clear()
        bw._APPROVED_KEYS.clear()
        bw._DEFERRED_JOBS.clear()
        bw._HELD_JOBS.clear()
        bw._JOB_SPECS.clear()
        bw._TASK_ID_BY_JOBKEY.clear()
        bw._RUN_ID_BY_JOBKEY.clear()
        bw._PAUSED_RUN_BY_KEY.clear()
        bw._COLLIDED_JOBS.clear()
        with bw._LIVE_LOCK:
            bw._LIVE_ACTIVE.clear()
            bw._LIVE_CLASSIFY_PENDING.clear()
            bw._LIVE_FP_KEYS.clear()
        with bw._PAUSE_LOCK:
            for _ev in list(bw._PAUSE_EVENTS.values()):
                _ev.clear()
            bw._PAUSE_EVENTS.clear()
    while True:
        try:
            bw._MAIN_QUEUE.get_nowait()
        except queue.Empty:
            break
    try:
        if os.path.isfile(bw.RETRY_JOBS):
            os.remove(bw.RETRY_JOBS)
    except Exception:
        pass
    yield


def _job(key, **kw):
    d = {"key": key, "ts": time.time(), "kind": "page",
         "url": "https://example.com/video/1", "site": "example", "title": "测试任务"}
    d.update(kw)
    return d


def _retry_file():
    try:
        with open(bw.RETRY_JOBS, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


# ----------------------------------------------------------------------
# run_id / 状态机防旧回调覆盖
# ----------------------------------------------------------------------
def test_stale_event_after_cancel_cannot_overwrite():
    tid = "cancel-race-1"
    rid1 = ts.new_run_id()
    assert ts.update_task(tid, source="auto", kind="page", status="queued", run_id=rid1)
    bw._TASK_ID_BY_JOBKEY[tid] = tid
    bw._RUN_ID_BY_JOBKEY[tid] = rid1
    bw._task_sync_from_event("browser-start", {"key": tid})
    assert ts.get_task(tid)["status"] == "downloading"
    # 用户取消：立即换新 run，旧线程随后返回的 saved/progress 全部必须被拒绝
    bw._handle_control_command({"action": "cancel", "task_id": tid}, {}, {})
    cur = ts.get_task(tid)
    assert cur["status"] == "cancelled" and cur["run_id"] and cur["run_id"] != rid1
    bw._task_sync_from_event("browser-progress", {"key": tid, "percent": 80})
    bw._task_sync_from_event("browser-saved", {"key": tid, "file": "/tmp/stale.mp4", "bytes": 10})
    cur = ts.get_task(tid)
    assert cur["status"] == "cancelled" and not cur.get("file")


def test_stale_event_after_retry_cannot_overwrite_new_run():
    tid = "retry-race-1"
    old_rid = ts.new_run_id()
    job = _job(tid)
    assert ts.update_task(tid, source="auto", kind="page", status="failed", err="old", run_id=old_rid)
    bw._JOB_SPECS[tid] = dict(job)
    bw._TASK_ID_BY_JOBKEY[tid] = tid
    bw._RUN_ID_BY_JOBKEY[tid] = old_rid
    bw._handle_control_command({"action": "retry", "task_id": tid, "id": "cmd-retry-race-1"}, {}, {})
    cur = ts.get_task(tid)
    assert cur["status"] == "queued" and cur["attempt"] == 1
    new_rid = cur["run_id"]
    assert new_rid and new_rid != old_rid
    njob, nkey, ntid, _ = bw._MAIN_QUEUE.get_nowait()
    assert ntid == tid and njob["run_id"] == new_rid
    # 旧 run 的 key/回调迟到：不能覆盖新 run 的 queued 状态
    bw._task_sync_from_event("browser-failed", {"key": tid, "err": "旧线程失败"})
    assert ts.get_task(tid)["status"] == "queued" and ts.get_task(tid)["err"] == ""
    # 新 run 的事件正常生效
    bw._task_sync_from_event("browser-saved", {"key": nkey, "file": "/tmp/new.mp4", "bytes": 20})
    cur = ts.get_task(tid)
    assert cur["status"] == "saved" and cur["file"] == "/tmp/new.mp4"


def test_expected_run_id_and_bump_run_guards():
    tid = "guard-1"
    rid = ts.new_run_id()
    assert ts.update_task(tid, status="queued", run_id=rid)
    assert ts.update_task(tid, status="downloading", expected_run_id="wrong-run") is False
    assert ts.get_task(tid)["status"] == "queued"
    assert ts.update_task(tid, status="downloading", expected_run_id=rid)
    # cancel 用 bump_run 换 run 后，旧 run_id 的迟到写入被拒绝
    assert ts.update_task(tid, status="cancelled", bump_run=True)
    new_rid = ts.get_task(tid)["run_id"]
    assert new_rid != rid
    assert ts.update_task(tid, status="saved", run_id=rid) is False
    assert ts.get_task(tid)["status"] == "cancelled"
    # 终态不能普通改回运行态，必须显式 restart
    assert ts.update_task(tid, status="queued") is False
    assert ts.update_task(tid, status="queued", restart=True)
    cur = ts.get_task(tid)
    assert cur["status"] == "queued" and cur["attempt"] == 1 and cur["run_id"] != new_rid


def test_worker_pause_on_failed_job_keeps_consistent_run_id_for_resume():
    key = "pause-failed-1"
    old_rid = ts.new_run_id()
    job = _job(key)
    ts.update_task(key, status="failed", err="old", run_id=old_rid)
    bw._JOB_SPECS[key] = dict(job)
    bw._TASK_ID_BY_JOBKEY[key] = key
    bw._RUN_ID_BY_JOBKEY[key] = old_rid
    bw._PAUSED_TASKS.add(key)
    bw._task_main_dispatch(job, key, {}, {})
    cur = ts.get_task(key)
    assert cur["status"] == "paused"
    new_rid = cur["run_id"]
    assert new_rid and new_rid != old_rid
    assert bw._DEFERRED_JOBS[key]["run_id"] == new_rid
    bw._handle_control_command({"action": "resume_task", "task_id": key}, {}, {})
    cur = ts.get_task(key)
    assert cur["status"] == "queued" and cur["run_id"] == new_rid
    rjob, rkey, rtid, _ = bw._MAIN_QUEUE.get_nowait()
    assert rkey == key and rtid == key and rjob["run_id"] == new_rid


# ----------------------------------------------------------------------
# 重试幂等 + 持久化崩溃恢复
# ----------------------------------------------------------------------
def test_duplicate_retry_commands_are_idempotent():
    tid = "retry-dup-1"
    job = _job(tid)
    ts.update_task(tid, source="auto", kind="page", status="failed", err="boom")
    bw._JOB_SPECS[tid] = dict(job)
    cmd = {"action": "retry", "task_id": tid, "id": "retry-dup-command-1"}
    bw._handle_control_command(dict(cmd), {}, {})
    bw._handle_control_command(dict(cmd), {}, {})
    bw._handle_control_command({"action": "retry", "task_id": tid, "id": "retry-dup-command-2"}, {}, {})
    assert bw._MAIN_QUEUE.qsize() == 1
    assert ts.get_task(tid)["status"] == "queued"
    njob, nkey, _, _ = bw._MAIN_QUEUE.get_nowait()
    assert len([k for k, j in bw._JOB_SPECS.items() if j.get("task_id") == tid]) == 1
    assert list(_retry_file().keys()) == [nkey]


def test_retry_crash_between_log_and_task_update_recovers():
    tid = "retry-crash-1"
    old_rid = ts.new_run_id()
    ts.update_task(tid, status="failed", err="boom", run_id=old_rid)
    job = _job(tid, task_id=tid)
    new_key = tid + "_rcrash"
    new_rid = ts.new_run_id()
    job["key"] = new_key
    job["run_id"] = new_rid
    # 模拟：重试日志已落盘，但进程在 update_task 之前退出
    assert bw._persist_retry_job(job)
    assert ts.get_task(tid)["status"] == "failed"
    recovered = bw._recover_retry_jobs()
    assert len(recovered) == 1
    cur = ts.get_task(tid)
    assert cur["status"] == "queued" and cur["run_id"] == new_rid and cur["attempt"] == 1
    rjob, rkey, rtid, _ = bw._MAIN_QUEUE.get_nowait()
    assert rkey == new_key and rtid == tid and rjob["run_id"] == new_rid
    assert bw._should_skip_by_task(tid, rjob) is False
    # 再触发一次恢复不会重复入队
    bw._recover_retry_jobs()
    assert bw._MAIN_QUEUE.qsize() == 0


def test_retry_crash_mid_run_recovers_queued_job():
    tid = "retry-crash-2"
    rid = ts.new_run_id()
    ts.update_task(tid, status="queued", run_id=rid)
    job = _job(tid, task_id=tid, run_id=rid)
    job["key"] = tid + "_mid"
    assert bw._persist_retry_job(job)
    recovered = bw._recover_retry_jobs()
    assert len(recovered) == 1 and bw._MAIN_QUEUE.qsize() == 1
    assert bw._should_skip_by_task(tid, bw._MAIN_QUEUE.get_nowait()[0]) is False


def test_retry_log_cleaned_when_task_saved_or_stale():
    tid = "retry-clean-1"
    rid = ts.new_run_id()
    ts.update_task(tid, status="saved", run_id=rid)
    job = _job(tid, task_id=tid, run_id=rid)
    job["key"] = tid + "_clean"
    assert bw._persist_retry_job(job)
    bw._recover_retry_jobs()
    assert bw._MAIN_QUEUE.qsize() == 0
    assert _retry_file() == {}
    # run_id 已被更新任务取代的陈旧日志也直接丢弃
    tid2 = "retry-clean-2"
    ts.update_task(tid2, status="queued", run_id=ts.new_run_id())
    job2 = _job(tid2, task_id=tid2, run_id=ts.new_run_id())
    job2["key"] = tid2 + "_stale"
    bw._persist_retry_job(job2)
    bw._recover_retry_jobs()
    assert bw._MAIN_QUEUE.qsize() == 0 and _retry_file() == {}


def test_retry_log_cleaned_after_terminal_event():
    tid = "retry-clean-3"
    job = _job(tid)
    ts.update_task(tid, status="failed", err="x")
    bw._JOB_SPECS[tid] = dict(job)
    bw._handle_control_command({"action": "retry", "task_id": tid, "id": "cmd-clean-3"}, {}, {})
    njob, nkey, ntid, _ = bw._MAIN_QUEUE.get_nowait()
    assert nkey in _retry_file()
    bw._task_sync_from_event("browser-saved", {"key": nkey, "file": "/tmp/done.mp4"})
    assert ts.get_task(tid)["status"] == "saved"
    assert _retry_file() == {}


# ----------------------------------------------------------------------
# 控制命令 claim / ack / 崩溃重投 / 损坏状态不重放
# ----------------------------------------------------------------------
def test_command_claim_ack_and_redelivery_after_crash():
    cmd = ts.send_command("retry", "cmd-task-1")
    assert cmd and cmd["id"]
    got = ts.read_worker_commands(owner=os.getpid())
    assert [c["id"] for c in got] == [cmd["id"]]
    assert ts.read_worker_commands(owner=os.getpid()) == []
    # 模拟 worker 崩溃：owner 变为 0 -> 租约立即过期，命令重新投递
    with ts._FileLock(ts.CMD_STATE_FILE):
        st = ts._load_cmd_state_unlocked()
        for item in st["inflight"].values():
            item["owner"] = 0
        ts._save_cmd_state_unlocked(st)
    got2 = ts.read_worker_commands(owner=os.getpid())
    assert [c["id"] for c in got2] == [cmd["id"]]
    assert ts.ack_worker_command(cmd["id"]) is True
    assert ts.ack_worker_command(cmd["id"]) is False
    assert ts.read_worker_commands(owner=os.getpid()) == []


def test_command_release_retries_then_fails_after_max_attempts():
    cmd = ts.send_command("cancel", "cmd-task-2")
    for attempt in range(1, ts.CMD_MAX_ATTEMPTS):
        got = ts.read_worker_commands(owner=os.getpid())
        assert [c["id"] for c in got] == [cmd["id"]], attempt
        assert ts.release_worker_command(cmd["id"], "boom") is True
    got = ts.read_worker_commands(owner=os.getpid())
    assert [c["id"] for c in got] == [cmd["id"]]
    assert ts.release_worker_command(cmd["id"], "final") is True
    assert ts.read_worker_commands(owner=os.getpid()) == []
    with open(ts.CMD_STATE_FILE, "r", encoding="utf-8") as f:
        st = json.load(f)
    assert any(x.get("id") == cmd["id"] for x in st.get("failed") or [])


def test_corrupted_command_state_skips_history_but_keeps_new_commands():
    old = ts.send_command("retry", "cmd-task-old")
    assert ts.read_worker_commands(owner=os.getpid())[0]["id"] == old["id"]
    assert ts.ack_worker_command(old["id"])
    with open(ts.CMD_STATE_FILE, "w", encoding="utf-8") as f:
        f.write("{broken json")
    new_cmd = ts.send_command("start", "cmd-task-new")
    # 损坏恢复会跳过损坏前已存在的日志（宁丢旧命令不重放），随后新命令必须能读到
    assert ts.read_worker_commands(owner=os.getpid()) == []
    newest = ts.send_command("cancel", "cmd-task-newest")
    got = ts.read_worker_commands(owner=os.getpid())
    assert [c["id"] for c in got] == [newest["id"]], (new_cmd, got)


# ----------------------------------------------------------------------
# 文件锁：长事务不被抢锁；释放/进程崩溃后自动解锁
# ----------------------------------------------------------------------
def test_file_lock_long_hold_is_not_stolen_and_times_out_cleanly():
    target = os.path.join(ts.ROOT, "lock_target.txt")
    entered = threading.Event()
    release = threading.Event()

    def holder():
        with ts._FileLock(target, timeout=1.0, stale=0.01):
            entered.set()
            release.wait(3.0)

    th = threading.Thread(target=holder, daemon=True)
    th.start()
    assert entered.wait(1.0)
    # 另一线程等待超过 stale（0.01 秒）也不得抢锁，应在 timeout 后抛超时
    with pytest.raises(TimeoutError):
        with ts._FileLock(target, timeout=0.25, stale=0.01):
            pass
    # 锁仍被持有：文件未被删除/重建
    assert os.path.isfile(target + ".lock")
    release.set()
    th.join(2.0)
    with ts._FileLock(target, timeout=1.0, stale=0.01):
        pass


def test_file_lock_cross_process_crash_releases_automatically():
    target = os.path.join(ts.ROOT, "xproc_lock.txt")
    script = (
        "import sys, time\n"
        "sys.path.insert(0, %r)\n"
        "import task_store as ts\n"
        "lk = ts._FileLock(%r, timeout=1.0)\n"
        "lk.__enter__()\n"
        "print('LOCKED', flush=True)\n"
        "time.sleep(0.1)\n"
        "import os\n"
        "os._exit(0)\n"
    ) % (os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"), target)
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    line = proc.stdout.readline().strip()
    assert line == "LOCKED", line
    proc.wait(timeout=5)
    # 子进程进程内 os._exit 跳过 __exit__：操作系统锁必须自动失效，父进程立即可获取
    with ts._FileLock(target, timeout=1.0, stale=0.01):
        pass


# ----------------------------------------------------------------------
# 旧 JSONL 迁移、SQLite 并发
# ----------------------------------------------------------------------
def test_legacy_task_events_migrate_once():
    assert not os.path.isfile(ts.DB_FILE)
    with open(ts.EVENTS_FILE, "w", encoding="utf-8") as f:
        f.write(json.dumps({"op": "upsert", "id": "legacy-1", "ts": 100.0,
                            "fields": {"status": "downloading", "title": "旧任务", "progress": 30}}) + "\n")
        f.write(json.dumps({"op": "upsert", "id": "legacy-2", "ts": 101.0,
                            "fields": {"status": "saved", "title": "待删任务"}}) + "\n")
        f.write(json.dumps({"op": "delete", "ids": ["legacy-2"]}) + "\n")
    rows = {t["id"]: t for t in ts.load_tasks(limit=0)}
    assert set(rows) == {"legacy-1"}
    assert rows["legacy-1"]["status"] == "downloading" and rows["legacy-1"]["title"] == "旧任务"
    assert ts.delete_tasks(["legacy-1"])
    # 迁移标记已落库：旧 JSONL 不会在下次启动时把删掉的任务重新复活
    assert ts.get_task("legacy-1") is None
    assert ts.load_tasks(limit=0) == []


def test_sqlite_concurrent_process_updates_keep_versions_consistent():
    tid = "concurrent-1"
    rid = ts.new_run_id()
    assert ts.update_task(tid, status="queued", run_id=rid)
    src_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    child = (
        "import sys\n"
        "sys.path.insert(0, %r)\n"
        "import task_store as ts\n"
        "ok = 0\n"
        "for i in range(15):\n"
        "    if ts.update_task(%r, status='downloading', progress=i, run_id=%r):\n"
        "        ok += 1\n"
        "assert ok == 15, ok\n"
    ) % (src_dir, tid, rid)
    procs = [subprocess.Popen([sys.executable, "-c", child], env=dict(os.environ)) for _ in range(3)]
    for p in procs:
        assert p.wait(timeout=30) == 0
    cur = ts.get_task(tid)
    assert cur["status"] == "downloading"
    assert cur["version"] == 1 + 45
    assert cur["progress"] in (0, 14)


def test_task_store_no_longer_writes_legacy_event_log():
    tid = "no-legacy-log"
    assert ts.update_task(tid, status="queued")
    assert ts.update_task(tid, status="saved", file="/tmp/x.mp4")
    assert not os.path.isfile(ts.EVENTS_FILE)


# ----------------------------------------------------------------------
# 插件捕获 ↔ 任务库 run_id 协同（重播已保存视频、接管旧占位、手工等待）
# ----------------------------------------------------------------------
def test_addon_replay_of_saved_video_restarts_task_instead_of_being_skipped(monkeypatch):
    import browser_addon as ba
    orig_flag = ba._flag
    monkeypatch.setattr(ba, "_flag", lambda name: True if name == "task_center" else orig_flag(name))
    key = "addon-replay-1"
    old_rid = ts.new_run_id()
    ts.update_task(key, source="auto", kind="page", status="saved", file="/tmp/old.mp4",
                   finished=time.time(), updated=time.time(), run_id=old_rid)
    assert ba._enqueue_job(key, "page", "https://example.com/watch/1", "Example", "重播") is True
    with open(ba.JOBS, "r", encoding="utf-8") as f:
        job = json.loads([ln for ln in f.read().splitlines() if ln.strip()][-1])
    assert job.get("task_id") == key and job.get("run_id")
    cur = ts.get_task(key)
    assert cur["status"] == "queued" and cur["run_id"] == job["run_id"] and cur["run_id"] != old_rid
    assert cur["attempt"] == 1 and cur["file"] == ""
    assert bw._should_skip_by_task(key, job) is False


def test_addon_uses_same_run_id_when_taking_over_stale_queued_task(monkeypatch):
    import browser_addon as ba
    orig_flag = ba._flag
    monkeypatch.setattr(ba, "_flag", lambda name: True if name == "task_center" else orig_flag(name))
    key = "addon-takeover-1"
    old_rid = ts.new_run_id()
    ts.update_task(key, source="auto", kind="page", status="queued", run_id=old_rid)
    assert ba._enqueue_job(key, "page", "https://example.com/watch/2", "Example", "重播2") is True
    with open(ba.JOBS, "r", encoding="utf-8") as f:
        job = json.loads([ln for ln in f.read().splitlines() if ln.strip()][-1])
    cur = ts.get_task(key)
    assert cur["status"] == "queued" and cur["run_id"] == job["run_id"] and cur["run_id"] != old_rid
    assert cur["attempt"] == 1
    assert job["key"] == key and job["task_id"] == key
    assert bw._should_skip_by_task(key, dict(job, run_id=old_rid)) is True
    assert bw._should_skip_by_task(key, job) is False
    # 旧 run 的迟到写入被任务库拒绝；新 run 事件正常推进
    bw._TASK_ID_BY_JOBKEY[key] = key
    bw._RUN_ID_BY_JOBKEY[key] = job["run_id"]
    bw._task_sync_from_event("browser-start", {"key": key})
    assert ts.get_task(key)["status"] == "downloading"
    assert ts.update_task(key, status="failed", err="stale", run_id=old_rid) is False
    assert ts.get_task(key)["status"] == "downloading"


def test_task_store_takeover_only_for_replaceable_states():
    tid = "takeover-guard-1"
    rid = ts.new_run_id()
    assert ts.update_task(tid, status="saved", run_id=rid)
    assert ts.update_task(tid, status="queued", run_id=ts.new_run_id(), takeover=True) is False
    assert ts.get_task(tid)["status"] == "saved"
    assert ts.update_task(tid, status="queued", restart=True)
    assert ts.update_task(tid, status="downloading")
    assert ts.update_task(tid, status="queued", run_id=ts.new_run_id(), takeover=True) is False
    assert ts.get_task(tid)["status"] == "downloading"


def test_worker_restart_keeps_db_paused_task_paused_until_resume():
    key = "paused-restart-1"
    rid = ts.new_run_id()
    job = _job(key, task_id=key, run_id=rid)
    ts.update_task(key, status="paused", run_id=rid)
    bw._task_main_dispatch(job, key, {}, {})
    assert key in bw._DEFERRED_JOBS and key in bw._PAUSED_TASKS
    assert ts.get_task(key)["status"] == "paused"
    assert bw._MAIN_QUEUE.qsize() == 0
    bw._handle_control_command({"action": "resume_task", "task_id": key}, {}, {})
    assert ts.get_task(key)["status"] == "queued" and ts.get_task(key)["run_id"] == rid
    rjob, rkey, _, _ = bw._MAIN_QUEUE.get_nowait()
    assert rkey == key and rjob["run_id"] == rid


def test_paused_task_can_still_finish_if_save_races_pause():
    key = "paused-finish-1"
    rid = ts.new_run_id()
    ts.update_task(key, status="paused", run_id=rid)
    bw._TASK_ID_BY_JOBKEY[key] = key
    bw._RUN_ID_BY_JOBKEY[key] = rid
    bw._task_sync_from_event("browser-progress", {"key": key, "percent": 90})
    assert ts.get_task(key)["status"] == "paused"
    bw._task_sync_from_event("browser-saved", {"key": key, "file": "/tmp/done.mp4", "bytes": 99})
    cur = ts.get_task(key)
    assert cur["status"] == "saved" and cur["file"] == "/tmp/done.mp4"


def test_redelivered_retry_command_after_task_saved_is_ignored():
    tid = "retry-redeliver-saved-1"
    job = _job(tid)
    ts.update_task(tid, status="failed", err="x")
    bw._JOB_SPECS[tid] = dict(job)
    cmd = {"action": "retry", "task_id": tid, "id": "cmd-redeliver-saved-1"}
    bw._handle_control_command(dict(cmd), {}, {})
    njob, nkey, ntid, _ = bw._MAIN_QUEUE.get_nowait()
    bw._TASK_ID_BY_JOBKEY[nkey] = tid
    bw._RUN_ID_BY_JOBKEY[nkey] = njob["run_id"]
    bw._task_sync_from_event("browser-saved", {"key": nkey, "file": "/tmp/done.mp4"})
    assert ts.get_task(tid)["status"] == "saved"
    specs_before = set(bw._JOB_SPECS.keys())
    # ack 前崩溃/状态保存失败导致同一命令被重投：任务已 saved，不得再次重启下载
    bw._handle_control_command(dict(cmd), {}, {})
    assert ts.get_task(tid)["status"] == "saved"
    assert set(bw._JOB_SPECS.keys()) == specs_before
    assert bw._MAIN_QUEUE.qsize() == 0


def test_late_pause_on_finished_task_does_not_poison_next_run():
    key = "late-pause-finished-1"
    job = _job(key)
    ts.update_task(key, status="saved", file="/tmp/a.mp4", run_id=ts.new_run_id())
    bw._JOB_SPECS[key] = dict(job)
    bw._handle_control_command({"action": "pause_task", "task_id": key}, {}, {})
    assert key not in bw._PAUSED_TASKS and key not in bw._DEFERRED_JOBS
    assert ts.get_task(key)["status"] == "saved"


def test_duplicate_resume_does_not_reset_downloading_to_queued():
    key = "dup-resume-running-1"
    rid = ts.new_run_id()
    ts.update_task(key, status="downloading", run_id=rid)
    bw._TASK_ID_BY_JOBKEY[key] = key
    bw._RUN_ID_BY_JOBKEY[key] = rid
    bw._handle_control_command({"action": "resume_task", "task_id": key}, {}, {})
    assert ts.get_task(key)["status"] == "downloading"
    assert bw._MAIN_QUEUE.qsize() == 0


def test_started_manual_task_runs_after_restart_instead_of_reholding(monkeypatch):
    key = "manual-started-restart-1"
    rid = ts.new_run_id()
    job = _job(key, task_id=key, run_id=rid, manual_hold=True, kind="live", live_hint=True)
    ts.update_task(key, status="queued", run_id=rid)
    called = []
    monkeypatch.setattr(bw, "_handle_normal_job", lambda *a, **k: called.append(a))
    bw._task_main_dispatch(job, key, {}, {})
    assert key not in bw._HELD_JOBS
    assert ts.get_task(key)["status"] == "queued"


def test_retry_cross_process_crash_before_task_update_is_recovered():
    tid = "retry-xproc-crash-1"
    old_rid = ts.new_run_id()
    ts.update_task(tid, status="failed", err="boom", run_id=old_rid)
    src_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    child = (
        "import os, sys, time\n"
        "sys.path.insert(0, %r)\n"
        "import task_store as ts, browser_worker as bw\n"
        "ts.update_task = lambda *a, **k: os._exit(42)\n"
        "bw._JOB_SPECS[%r] = {'key': %r, 'ts': time.time(), 'kind': 'page', "
        "'url': 'https://example.com/v', 'site': 'example', 'title': 'crash'}\n"
        "bw._handle_control_command({'action': 'retry', 'task_id': %r, 'id': 'xproc-crash-cmd'}, {}, {})\n"
        "os._exit(0)\n"
    ) % (src_dir, tid, tid, tid)
    proc = subprocess.run([sys.executable, "-c", child], env=dict(os.environ), timeout=20)
    assert proc.returncode == 42, proc.returncode
    assert ts.get_task(tid)["status"] == "failed"
    recovered = bw._recover_retry_jobs()
    assert len(recovered) == 1
    cur = ts.get_task(tid)
    assert cur["status"] == "queued" and cur["run_id"] != old_rid and cur["attempt"] == 1
    rjob, rkey, rtid, _ = bw._MAIN_QUEUE.get_nowait()
    assert rtid == tid and rjob["run_id"] == cur["run_id"]
    assert bw._should_skip_by_task(tid, rjob) is False


def test_retry_task_update_failure_rolls_back_and_redelivery_succeeds(monkeypatch):
    tid = "retry-update-fail-1"
    ts.update_task(tid, status="failed", err="boom")
    bw._JOB_SPECS[tid] = _job(tid)
    cmd = {"action": "retry", "task_id": tid, "id": "cmd-retry-update-fail-1"}
    orig = ts.update_task
    def fail_queued(task_id, **kw):
        if kw.get("status") == "queued" and kw.get("restart"):
            return False
        return orig(task_id, **kw)
    monkeypatch.setattr(ts, "update_task", fail_queued)
    with pytest.raises(RuntimeError):
        bw._handle_control_command(dict(cmd), {}, {})
    # 落盘失败必须回滚内存 job、重试日志，并保留原 failed 状态，等命令重投后重试
    assert ts.get_task(tid)["status"] == "failed"
    assert bw._MAIN_QUEUE.qsize() == 0
    assert _retry_file() == {}
    assert tid not in bw._TASK_ID_BY_JOBKEY
    monkeypatch.setattr(ts, "update_task", orig)
    bw._handle_control_command(dict(cmd), {}, {})
    cur = ts.get_task(tid)
    assert cur["status"] == "queued"
    job, key, q_tid, _ = bw._MAIN_QUEUE.get_nowait()
    assert q_tid == tid and job["run_id"] == cur["run_id"]
    assert key in _retry_file()


def test_cancel_task_update_failure_is_not_silently_acked(monkeypatch):
    tid = "cancel-update-fail-1"
    ts.update_task(tid, status="queued")
    bw._JOB_SPECS[tid] = _job(tid)
    cmd = {"action": "cancel", "task_id": tid, "id": "cmd-cancel-update-fail-1"}
    orig = ts.update_task
    def fail_cancel(task_id, **kw):
        if kw.get("status") == "cancelled":
            return False
        return orig(task_id, **kw)
    monkeypatch.setattr(ts, "update_task", fail_cancel)
    with pytest.raises(RuntimeError):
        bw._handle_control_command(dict(cmd), {}, {})
    assert ts.get_task(tid)["status"] == "queued"
    monkeypatch.setattr(ts, "update_task", orig)
    bw._handle_control_command(dict(cmd), {}, {})
    assert ts.get_task(tid)["status"] == "cancelled"


def test_pause_race_with_completion_does_not_leave_pause_flag_poisoning(monkeypatch):
    key = "pause-race-saved-1"
    rid = ts.new_run_id()
    ts.update_task(key, status="downloading", run_id=rid)
    bw._TASK_ID_BY_JOBKEY[key] = key
    bw._RUN_ID_BY_JOBKEY[key] = rid
    bw._ACTIVE_NORMAL["key"] = key
    bw._ACTIVE_NORMAL["task_id"] = key
    orig = ts.update_task
    def race_pause(task_id, **kw):
        if kw.get("status") == "paused":
            orig(task_id, status="saved", file="/tmp/race.mp4", run_id=rid)
            return False
        return orig(task_id, **kw)
    monkeypatch.setattr(ts, "update_task", race_pause)
    bw._handle_control_command({"action": "pause_task", "task_id": key}, {}, {})
    assert ts.get_task(key)["status"] == "saved"
    assert bw._is_paused_key(key) is False


def test_queued_pause_sets_event_and_resume_requeues_without_fake_downloading():
    key = "pause-queued-event-1"
    rid = ts.new_run_id()
    job = _job(key, task_id=key, run_id=rid)
    ts.update_task(key, status="queued", run_id=rid)
    bw._JOB_SPECS[key] = dict(job)
    bw._TASK_ID_BY_JOBKEY[key] = key
    bw._RUN_ID_BY_JOBKEY[key] = rid
    bw._handle_control_command({"action": "pause_task", "task_id": key}, {}, {})
    assert ts.get_task(key)["status"] == "paused"
    assert key in bw._PAUSED_TASKS and bw._is_paused_key(key) is True
    assert bw._PAUSED_RUN_BY_KEY.get(key) == rid
    # 恢复纯排队任务：不能误判为活动线程而把任务假装改成 downloading，必须重新入队
    bw._handle_control_command({"action": "resume_task", "task_id": key}, {}, {})
    assert ts.get_task(key)["status"] == "queued"
    assert bw._is_paused_key(key) is False
    rjob, rkey, rtid, _ = bw._MAIN_QUEUE.get_nowait()
    assert rkey == key and rtid == key and rjob["run_id"] == rid


def test_new_run_takeover_clears_stale_pause_and_deferred(monkeypatch):
    key = "pause-takeover-newrun-1"
    old_rid = ts.new_run_id()
    new_rid = ts.new_run_id()
    old_job = _job(key, task_id=key, run_id=old_rid)
    ts.update_task(key, status="queued", run_id=old_rid)
    bw._JOB_SPECS[key] = dict(old_job)
    bw._TASK_ID_BY_JOBKEY[key] = key
    bw._RUN_ID_BY_JOBKEY[key] = old_rid
    bw._handle_control_command({"action": "pause_task", "task_id": key}, {}, {})
    assert ts.get_task(key)["status"] == "paused"
    assert key in bw._DEFERRED_JOBS
    # 同 key 新 run 接管（插件重播/重试）
    assert ts.update_task(key, status="queued", run_id=new_rid, takeover=True) is True
    new_job = _job(key, task_id=key, run_id=new_rid)
    called = []
    monkeypatch.setattr(bw, "_handle_normal_job", lambda *a, **k: called.append(a))
    bw._task_main_dispatch(new_job, key, {}, {})
    assert ts.get_task(key)["status"] == "queued"
    assert key not in bw._PAUSED_TASKS and key not in bw._DEFERRED_JOBS
    assert bw._is_paused_key(key) is False
    assert called and called[0][1] == key


def test_collided_new_run_job_is_deferred_not_dropped(monkeypatch):
    key = "collided-newrun-1"
    old_rid, new_rid = ts.new_run_id(), ts.new_run_id()
    ts.update_task(key, status="queued", run_id=new_rid)
    bw._TASK_ID_BY_JOBKEY[key] = key
    bw._RUN_ID_BY_JOBKEY[key] = old_rid
    with bw._LIVE_LOCK:
        bw._LIVE_CLASSIFY_PENDING.add(key)
    job = _job(key, task_id=key, run_id=new_rid)
    bw._task_main_dispatch(job, key, {}, {})
    assert key in bw._COLLIDED_JOBS and key not in bw._DEFERRED_JOBS or key in bw._COLLIDED_JOBS
    called = []
    monkeypatch.setattr(bw, "_handle_normal_job", lambda *a, **k: called.append(a))
    # 旧直播探测还没结束：不能抢先派发
    bw._drain_collided_jobs({}, {})
    assert not called and key in bw._COLLIDED_JOBS
    with bw._LIVE_LOCK:
        bw._LIVE_CLASSIFY_PENDING.discard(key)
    bw._drain_collided_jobs({}, {})
    assert called and called[0][1] == key and key not in bw._COLLIDED_JOBS


def test_explicit_old_run_id_event_cannot_touch_new_run():
    key = "event-run-ctx-1"
    old_rid, new_rid = ts.new_run_id(), ts.new_run_id()
    ts.update_task(key, status="queued", run_id=new_rid)
    bw._TASK_ID_BY_JOBKEY[key] = key
    bw._RUN_ID_BY_JOBKEY[key] = new_rid
    assert bw._processed_job_run_current(key, old_rid) is False
    assert bw._processed_job_run_current(key, new_rid) is True
    bw._event("browser-progress", key=key, run_id=old_rid, percent=77, msg="旧进度")
    assert ts.get_task(key)["status"] == "queued"
    bw._event("browser-progress", key=key, run_id=new_rid, percent=23, msg="新进度")
    cur = ts.get_task(key)
    assert cur["status"] == "downloading" and abs(float(cur["progress"]) - 23) < 0.01


def test_normal_job_waits_when_pause_lands_before_job_start(monkeypatch):
    key = "pause-dispatch-race-1"
    rid = ts.new_run_id()
    job = _job(key, task_id=key, run_id=rid)
    ts.update_task(key, status="queued", run_id=rid)
    bw._JOB_SPECS[key] = dict(job)
    bw._TASK_ID_BY_JOBKEY[key] = key
    bw._RUN_ID_BY_JOBKEY[key] = rid
    bw._handle_control_command({"action": "pause_task", "task_id": key}, {}, {})
    assert key in bw._PAUSED_TASKS and bw._is_paused_key(key) is True
    processed = {}
    called = []
    def fake_process(j):
        called.append(j.get("key"))
        return {"status": "saved", "file": "/tmp/race-ok.mp4", "ts": time.time()}
    monkeypatch.setattr(bw, "process_job", fake_process)
    t = threading.Thread(target=bw._handle_normal_job, args=(dict(job), key, {}, processed),
                         kwargs={"task_id": key}, daemon=True)
    t.start()
    deadline = time.time() + 2.0
    while time.time() < deadline and not bw._ACTIVE_NORMAL.get("key"):
        time.sleep(0.02)
    time.sleep(0.15)
    assert not called, "暂停期间任务不应绕过暂停直接开始下载"
    bw._handle_control_command({"action": "resume_task", "task_id": key}, {}, {})
    t.join(timeout=3.0)
    assert not t.is_alive()
    assert called == [key]
    assert ts.get_task(key)["status"] == "downloading"


def test_stale_run_dispatch_does_not_overwrite_specs_or_run_map(monkeypatch):
    key = "stale-dispatch-specs-1"
    old_rid, new_rid = ts.new_run_id(), ts.new_run_id()
    ts.update_task(key, status="queued", run_id=new_rid)
    new_job = _job(key, task_id=key, run_id=new_rid, title="新任务")
    old_job = _job(key, task_id=key, run_id=old_rid, title="旧任务")
    bw._JOB_SPECS[key] = dict(new_job)
    bw._RUN_ID_BY_JOBKEY[key] = new_rid
    called = []
    monkeypatch.setattr(bw, "_handle_normal_job", lambda *a, **k: called.append(a))
    bw._task_main_dispatch(old_job, key, {}, {})
    assert bw._JOB_SPECS[key].get("title") == "新任务"
    assert bw._RUN_ID_BY_JOBKEY[key] == new_rid
    assert not called
    assert ts.get_task(key)["status"] == "queued"


def test_retry_recovery_does_not_restart_task_saved_just_after_log_write():
    tid = "retry-recover-race-saved-1"
    old_rid = ts.new_run_id()
    new_rid = ts.new_run_id()
    ts.update_task(tid, status="failed", err="old", run_id=old_rid, finished=time.time() - 5)
    job = _job(tid, task_id=tid, run_id=new_rid)
    bw._persist_retry_job(job)
    # 日志写入后 0.2 秒内另一条链路以另一个新 run 接管并把任务保存了
    other_rid = ts.new_run_id()
    assert ts.update_task(tid, status="queued", run_id=other_rid, restart=True) is True
    now = time.time()
    assert ts.update_task(tid, status="saved", run_id=other_rid, file="/tmp/other.mp4",
                          finished=now + 0.2, updated=now + 0.2) is True
    recovered = bw._recover_retry_jobs()
    assert recovered == []
    cur = ts.get_task(tid)
    assert cur["status"] == "saved" and cur["file"] == "/tmp/other.mp4"
    assert bw._MAIN_QUEUE.qsize() == 0


def test_stale_cancel_event_does_not_kill_new_run_on_same_key(monkeypatch):
    key = "cancel-stale-newrun-1"
    rid1, rid2 = ts.new_run_id(), ts.new_run_id()
    assert ts.update_task(key, status="queued", run_id=rid1) is True
    bw._JOB_SPECS[key] = dict(_job(key, task_id=key, run_id=rid1))
    bw._TASK_ID_BY_JOBKEY[key] = key
    bw._RUN_ID_BY_JOBKEY[key] = rid1
    bw._handle_control_command({"action": "cancel", "task_id": key}, {}, {})
    assert ts.get_task(key)["status"] == "cancelled"
    assert bw._JOB_CANCEL[key].is_set() is True
    # 旧 run 线程仍应被取消事件拦住
    bw._CURRENT_JOB.key, bw._CURRENT_JOB.run_id = key, rid1
    try:
        assert bw._is_cancel_requested() is True
    finally:
        bw._CURRENT_JOB.key, bw._CURRENT_JOB.run_id = "", ""
    # 插件重播同 key：新 run 接管为 queued
    assert ts.update_task(key, status="queued", run_id=rid2, restart=True) is True
    called = []
    monkeypatch.setattr(bw, "_handle_normal_job", lambda *a, **k: called.append(a))
    bw._task_main_dispatch(_job(key, task_id=key, run_id=rid2, ts=time.time() + 1), key, {}, {})
    assert called and called[0][1] == key
    assert ts.get_task(key)["status"] == "queued"
    assert key not in bw._JOB_CANCEL and key not in bw._JOB_CANCEL_RID
    bw._CURRENT_JOB.key, bw._CURRENT_JOB.run_id = key, rid2
    try:
        assert bw._is_cancel_requested() is False
    finally:
        bw._CURRENT_JOB.key, bw._CURRENT_JOB.run_id = "", ""


def test_same_live_fingerprint_other_key_is_deferred_not_dropped(monkeypatch):
    old_key = "live-fp-old-1"
    new_key = "live-fp-new-1"
    rid = ts.new_run_id()
    assert ts.update_task(new_key, status="queued", run_id=rid) is True
    bw._TASK_ID_BY_JOBKEY[new_key] = new_key
    job = _job(new_key, task_id=new_key, run_id=rid, url="https://live.example.com/room/2")
    monkeypatch.setattr(bw, "_is_live_candidate", lambda j: True)
    monkeypatch.setattr(bw, "_live_stream_fp", lambda j: "fp-same-live-1")
    with bw._LIVE_LOCK:
        bw._LIVE_ACTIVE.add(old_key)
        bw._LIVE_FP_KEYS.setdefault("fp-same-live-1", set()).add(old_key)
    bw._task_main_dispatch(job, new_key, {}, {})
    assert new_key in bw._COLLIDED_JOBS
    assert ts.get_task(new_key)["status"] == "queued"
    # 旧直播占用未释放前，继续等待
    bw._drain_collided_jobs({}, {})
    assert new_key in bw._COLLIDED_JOBS
    started = []
    class _FakeThread:
        def __init__(self, target=None, args=(), **kw):
            self.target, self.args = target, args
        def start(self):
            started.append((self.target, self.args))
    monkeypatch.setattr(bw.threading, "Thread", _FakeThread)
    with bw._LIVE_LOCK:
        bw._LIVE_ACTIVE.discard(old_key)
        bw._LIVE_FP_KEYS["fp-same-live-1"].discard(old_key)
    bw._drain_collided_jobs({}, {})
    assert new_key not in bw._COLLIDED_JOBS
    assert started and started[0][1][1] == new_key
    with bw._LIVE_LOCK:
        assert new_key in bw._LIVE_CLASSIFY_PENDING
        assert new_key in bw._LIVE_FP_KEYS["fp-same-live-1"]


def test_late_events_do_not_resurrect_removed_task():
    tid = "deleted-task-no-ghost-1"
    rid = ts.new_run_id()
    assert ts.update_task(tid, status="downloading", run_id=rid) is True
    assert ts.delete_tasks([tid]) >= 1
    assert ts.get_task(tid) is None
    for ev, extra in (
        ("browser-progress", {"percent": 50, "msg": "下载中"}),
        ("browser-saved", {"file": "/tmp/x.mp4", "bytes": 100}),
        ("browser-cancelled", {"why": "已取消下载"}),
        ("browser-upgraded", {"file": "/tmp/x2.mp4", "msg": "升级"}),
    ):
        bw._event(ev, key=tid, run_id=rid, task_id=tid, **extra)
        assert ts.get_task(tid) is None, ev
    # 入队事件仍可正常创建新任务
    bw._event("browser-queued", key="queued-create-ok-1", kind="page", title="新任务", run_id=ts.new_run_id())
    assert (ts.get_task("queued-create-ok-1") or {}).get("status") == "queued"
