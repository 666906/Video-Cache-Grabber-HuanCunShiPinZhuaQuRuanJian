# -*- coding: utf-8 -*-
"""v6.0.x 排队任务控制回归：自动保存重试回归 worker、归属判断、队列暂停闸门、
活动任务取消时序、开始所选、worker 健康恢复、旧队列迁移与移除提示。"""
import json
import os
import queue
import shutil
import tempfile
import threading
import time
import types

import pytest

import automation as auto
import browser_worker as bw
import douyin_helper as dh
import task_store as ts


@pytest.fixture(autouse=True)
def _reset_worker_and_pause():
    # 其他测试可能调用 task_store.set_root() 指向临时目录且未恢复；这里在每个用例前
    # 独立建库，避免任务串库（全量顺序执行时尤其重要）。
    fresh_root = tempfile.mkdtemp(prefix="vcg_v600_tasks_")
    ts.set_root(fresh_root)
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
    for p in (bw.RETRY_JOBS,):
        try:
            if os.path.isfile(p):
                os.remove(p)
        except Exception:
            pass
    try:
        dh.core.set_queue_paused(False)
    except Exception:
        pass
    try:
        yield
    finally:
        try:
            dh.core.set_queue_paused(False)
        except Exception:
            pass
        default_root = os.path.abspath(os.environ.get("DY_CAPTURE_ROOT") or fresh_root)
        ts.set_root(default_root)
        shutil.rmtree(fresh_root, ignore_errors=True)


class _Btn:
    def __init__(self):
        self.enabled = True
        self.tooltip = ""

    def setEnabled(self, v):
        self.enabled = bool(v)

    def setToolTip(self, v):
        self.tooltip = str(v)


class _Label:
    def __init__(self):
        self.text = ""
        self.visible = False

    def setText(self, v):
        self.text = str(v)

    def setStyleSheet(self, _s):
        pass

    def setVisible(self, v):
        self.visible = bool(v)


def _bind(win, *names):
    for name in names:
        setattr(win, name, types.MethodType(getattr(dh.MainWindow, name), win))


def _make_win(**attrs):
    win = types.SimpleNamespace(
        _link_queue=[], _link_paused={}, _link_active=None,
        dl_running=False, dl_cancel=None, dl_proc_holder={},
        _closing=False, busy=False,
        cfg={"language": "zh", "task_center": True, "browser_capture": True},
        _hub_task_rows={}, _hub_worker_pending={}, _hub_worker_actions_after_recover=[],
        _worker_missing_since=0.0, _worker_recover_last=0.0,
        _worker_recover_inflight=False, _worker_recover_notice=False,
        _link_seq=0, _HUB_FEEDBACK_TTL=5.0,
        _hub_feedback_expire=lambda: None,
        feedback=[], banners=[], messages=[], refresh_calls=[], watched=[],
        watched_cancels=[], pump_calls=[], link_enqueue_calls=[],
        _link_known_keys=lambda: set(),
        _link_known_urls=lambda: [],
        _link_task_media_item=lambda _t: None,
        _sync_persist_queue=lambda *a, **k: None,
        _update_link_queue_ui=lambda: None,
        _link_pump=lambda: win.pump_calls.append("pump"),
        _link_item_media=types.MethodType(dh.MainWindow._link_item_media, types.SimpleNamespace()),
        _task_store_enabled=lambda: True,
        _task_upsert_safe=lambda tid, **fields: ts.update_task(tid, **fields),
        _hub_worker_snapshot=lambda: (True, True),
        _hub_worker_expected=lambda: True,
        _hub_request_worker_recovery=lambda: False,
        _hub_task_is_live=lambda _t: False,
        _hub_pick_url=lambda r: (r or {}).get("url") or (r or {}).get("page_url") or "",
        _auto_save_running=lambda: True,
        txt_dl=types.SimpleNamespace(append=lambda *a, **k: None),
    )
    win._link_item_media = types.MethodType(dh.MainWindow._link_item_media, win)
    win._link_queue_key = types.MethodType(dh.MainWindow._link_queue_key, win)
    win._hub_row_removable = dh.MainWindow._hub_row_removable
    _bind(win,
          "_link_task_state", "_task_queue_backend", "_hub_queue_paused", "_hub_queue_paused_detail",
          "_hub_selected_task_row_map", "_selected_task_objs", "_hub_mark_task_action_result",
          "_hub_send_worker_action", "_hub_sync_remove_button", "_hub_set_action_banner",
          "_hub_watch_worker_command", "_hub_watch_worker_cancel",
          "_hub_requeue_link_task", "_resume_link_task", "_pause_link_task", "_cancel_link_task",
          "retry_selected_hub_rows", "start_selected_tasks", "pause_selected_tasks",
          "resume_selected_tasks", "cancel_selected_tasks",
          "_queue_worker_action_after_recover", "_on_worker_recover_done",
          "_observe_worker_health", "_fail_orphan_worker_tasks",
          "_restore_link_queue", "_enqueue_link_jobs", "_link_pump_if_ready")
    win._hub_set_action_feedback = lambda text, group, task=None, row=None, url="", detail="", ttl=None: (
        win.feedback.append((text, group, detail)) or win.banners.append((text, group, detail)) or True
    )
    win._hub_set_action_banner = lambda text, group="pending": win.banners.append((text, group, ""))
    win.set_msg = lambda msg, ok=True: win.messages.append((msg, ok))
    win.refresh_downloads = lambda **kw: win.refresh_calls.append(kw)
    win._hub_watch_worker_command = lambda tid, row, label, action="", timeout=6.0: win.watched.append(
        (tid, label, action))
    win._hub_watch_worker_cancel = lambda tid, row, timeout=8.0: win.watched_cancels.append(tid)
    for k, v in attrs.items():
        setattr(win, k, v)
    return win


def _row_for(task, **extra):
    row = {"task_id": task.get("id"), "status": task.get("status"),
           "has_task": True, "url": task.get("url") or "", "page_url": task.get("page_url") or ""}
    row.update(extra)
    return row


def _worker_job(key, **kw):
    d = {
        "key": key, "ts": time.time(), "kind": "page",
        "url": "https://example.com/watch/1", "site": "example", "title": "自动保存测试",
        "headers": {"Cookie": "sid=secret-1", "Referer": "https://example.com/watch/1",
                    "User-Agent": "TestUA/1.0"},
        "cached_m3u8": "https://cdn.example.com/index.m3u8",
        "media_type": "hls", "ext": "mp4",
    }
    d.update(kw)
    return d


# ----------------------------------------------------------------------
# 1. 自动保存重试必须回到 worker，保留 headers / 缓存清单与保存目录语义
# ----------------------------------------------------------------------
def test_auto_retry_uses_worker_and_disk_job_spec_keeps_context():
    tid = "auto-retry-ctx-1"
    url = "https://example.com/watch/ctx1"
    job_on_disk = _worker_job(tid, url=url)
    # 真实 browser_jobs.jsonl 由插件写入：只有 key，没有 task_id 字段
    with open(bw.JOBS, "w", encoding="utf-8") as f:
        f.write(json.dumps(job_on_disk, ensure_ascii=False) + "\n")
    old_rid = ts.new_run_id()
    assert ts.update_task(tid, source="auto", kind="page", url=url, title="自动保存测试",
                          status="failed", err="network", run_id=old_rid)
    task = ts.get_task(tid)
    # 模拟 worker 重启后内存 _JOB_SPECS 为空，必须从 JOBS 日志找回完整定义
    assert bw._JOB_SPECS == {} and bw._TASK_ID_BY_JOBKEY == {}
    win = _make_win(_hub_task_rows={tid: task},
                    _hub_selected_rows=lambda: [_row_for(task)],
                    _link_queue=[], _link_paused={}, _link_active=None,
                    _enqueue_link_jobs=lambda *a, **k: win.link_enqueue_calls.append((a, k)) or 0)
    win._hub_worker_snapshot = lambda: (True, True)

    win.retry_selected_hub_rows()

    # GUI 绝不把自动保存任务塞进链接队列，也不调用链接入队
    assert win.link_enqueue_calls == [] and win._link_queue == []
    assert win.watched and win.watched[0][:3] == (tid, "重试", "retry")
    cmds = [c for c in ts.read_commands(0)[1] if c.get("task_id") == tid]
    assert cmds and cmds[-1]["action"] == "retry"

    bw._handle_control_command(cmds[-1], {}, {})
    cur = ts.get_task(tid)
    assert cur["status"] == "queued" and cur["run_id"] != old_rid
    mjob, mkey, mtid, _ = bw._MAIN_QUEUE.get_nowait()
    assert mtid == tid and mjob["task_id"] == tid and mkey != tid
    assert mjob["headers"] == job_on_disk["headers"]
    assert mjob["cached_m3u8"] == job_on_disk["cached_m3u8"]
    assert mjob["media_type"] == "hls" and mjob["ext"] == "mp4"
    assert mjob["url"] == url
    assert bw.RETRY_JOBS and os.path.isfile(bw.RETRY_JOBS)


def test_worker_start_and_resume_missing_spec_fail_loudly_not_queue_forever():
    # 旧 waiting 任务在内存/磁盘都找不到定义：不能假装改成 queued
    tid_wait = "auto-start-missing-1"
    ts.update_task(tid_wait, source="auto", kind="page",
                   url="https://example.com/watch/missing-start", status="waiting",
                   run_id=ts.new_run_id())
    bw._handle_control_command({"action": "start", "task_id": tid_wait, "id": "cmd-start-miss"}, {}, {})
    cur = ts.get_task(tid_wait)
    assert cur["status"] == "failed" and "原任务定义已丢失" in (cur.get("detail") or "")
    assert bw._MAIN_QUEUE.qsize() == 0

    # 旧 paused 任务同样不能被改成 queued 后无声卡死
    tid_res = "auto-resume-missing-1"
    ts.update_task(tid_res, source="auto", kind="page",
                   url="https://example.com/watch/missing-resume", status="paused",
                   run_id=ts.new_run_id())
    bw._handle_control_command({"action": "resume_task", "task_id": tid_res, "id": "cmd-resume-miss"}, {}, {})
    cur2 = ts.get_task(tid_res)
    assert cur2["status"] == "failed" and "原任务定义已丢失" in (cur2.get("detail") or "")
    assert bw._MAIN_QUEUE.qsize() == 0


# ----------------------------------------------------------------------
# 2. 统一任务归属：旧版本 source 错位的队列项也能暂挂/继续/取消
# ----------------------------------------------------------------------
def test_legacy_source_mismatch_queued_item_can_pause_resume_cancel_via_link_queue():
    tid = "legacy-mismatch-1"
    url = "https://example.com/watch/legacy.mp4"
    rid = ts.new_run_id()
    ts.update_task(tid, source="auto", kind="page", url=url, title="旧跨队列任务",
                   status="queued", run_id=rid)
    item = {"seq": 1, "url": url, "task_id": tid, "run_id": rid,
            "cancel": threading.Event(), "proc_holder": {}, "site": "example.com",
            "priority": "normal"}
    win = _make_win(_link_queue=[item], _link_paused={}, _link_active=None,
                    dl_running=False, dl_cancel=threading.Event(),
                    cfg={"language": "zh", "task_center": True, "browser_capture": True})
    win._hub_selected_rows = lambda: [_row_for(ts.get_task(tid))]
    win._hub_selected_task_row_map = lambda: {tid: _row_for(ts.get_task(tid))}
    win._selected_task_objs = lambda: [ts.get_task(tid)]

    # 暂挂：按实际所在队列走 _pause_link_task，而不因 source=auto 误走 worker
    win.pause_selected_tasks()
    assert ts.get_task(tid)["status"] == "paused"
    assert win._link_queue == [] and tid in win._link_paused
    assert not any(c.get("action") == "pause_task" for c in ts.read_commands(0)[1])

    # 继续：恢复回链接队列
    win.resume_selected_tasks()
    assert ts.get_task(tid)["status"] == "queued"
    assert tid not in win._link_paused and len(win._link_queue) == 1
    assert win.pump_calls, "恢复后应推动队列"

    # 取消：移出队列并落 cancelled，不留下仍可被调度的队列项
    win.cancel_selected_tasks()
    cur = ts.get_task(tid)
    assert cur["status"] == "cancelled"
    assert win._link_queue == [] and tid not in win._link_paused
    assert not any(c.get("action") == "cancel" for c in ts.read_commands(0)[1])


# ----------------------------------------------------------------------
# 3. 全局“暂停保存队列”统一闸门，任何路径都不能绕过
# ----------------------------------------------------------------------
def test_link_pump_and_enqueue_respect_global_queue_pause():
    assert dh.core.set_queue_paused(True) is True
    win = _make_win()
    # 入队时 pump=True：能入队但不得开跑
    added = win._enqueue_link_jobs([{"url": "https://example.com/pause-gate.mp4"}], pump=True)
    assert added == 1 and len(win._link_queue) == 1
    assert win.pump_calls == [] and win._link_active is None
    # 即使外部直接调用 _link_pump，也必须在入口被闸门挡住，队列项不被弹出
    dh.MainWindow._link_pump(win)
    assert len(win._link_queue) == 1 and win._link_active is None
    assert dh.core.set_queue_paused(False) is True
    # 队列未暂停时 _link_pump_if_ready 才会调用推动函数
    win._link_pump = lambda: win.pump_calls.append("pump")
    assert win._link_pump_if_ready() is True and win.pump_calls == ["pump"]


# ----------------------------------------------------------------------
# 4. 活动任务取消不能提前 bump_run，worker 才能匹配旧线程的 run_id
# ----------------------------------------------------------------------
def test_cancel_active_auto_task_does_not_prebump_run_id_before_worker():
    tid = "auto-cancel-active-1"
    rid = ts.new_run_id()
    url = "https://example.com/watch/cancel-active"
    job = _worker_job(tid, url=url, task_id=tid, run_id=rid)
    ts.update_task(tid, source="auto", kind="page", url=url, title="活动任务",
                   status="downloading", run_id=rid)
    task = ts.get_task(tid)
    win = _make_win(_hub_task_rows={tid: task},
                    _hub_selected_rows=lambda: [_row_for(task)])
    win._hub_worker_snapshot = lambda: (True, True)

    win.cancel_selected_tasks()

    # GUI 只发命令，不提前改 run_id/状态
    cur = ts.get_task(tid)
    assert cur["status"] == "downloading" and cur["run_id"] == rid
    assert win.watched_cancels == [tid]
    cmds = [c for c in ts.read_commands(0)[1] if c.get("task_id") == tid]
    assert cmds and cmds[-1]["action"] == "cancel"

    # worker 用旧 run_id 设置取消标记，并等待真实线程退出事件后落终态
    with bw._CTL_LOCK:
        bw._JOB_SPECS[tid] = dict(job)
        bw._TASK_ID_BY_JOBKEY[tid] = tid
        bw._RUN_ID_BY_JOBKEY[tid] = rid
        bw._ACTIVE_NORMAL["key"] = tid
        bw._ACTIVE_NORMAL["task_id"] = tid
    old_obj = bw._CURRENT_JOB
    bw._CURRENT_JOB = types.SimpleNamespace(key=tid, task_id=tid, run_id=rid)
    try:
        bw._handle_control_command(cmds[-1], {}, {})
        assert bw._JOB_CANCEL_RID.get(tid) == rid
        cur2 = ts.get_task(tid)
        assert cur2["status"] == "downloading" and cur2["run_id"] == rid
        assert "正在取消" in (cur2.get("detail") or "")
        bw._task_sync_from_event("browser-cancelled", {
            "key": tid, "task_id": tid, "run_id": rid, "why": "已取消下载"})
        cur3 = ts.get_task(tid)
        assert cur3["status"] == "cancelled" and cur3["run_id"] == rid
    finally:
        bw._CURRENT_JOB = old_obj
        with bw._CTL_LOCK:
            bw._ACTIVE_NORMAL["key"] = ""
            bw._ACTIVE_NORMAL["task_id"] = ""


def test_cancel_queued_auto_task_targets_old_run_if_worker_just_started_it():
    """排队态取消（GUI 先 bump_run）与主线程刚取走旧 job 的竞态：取消标记必须瞄准旧 run。"""
    tid = "auto-cancel-race-1"
    rid_old = ts.new_run_id()
    url = "https://example.com/watch/cancel-race"
    job = _worker_job(tid, url=url, task_id=tid, run_id=rid_old)
    ts.update_task(tid, source="auto", kind="page", url=url, title="竞态任务",
                   status="queued", run_id=rid_old)
    # 模拟 worker 主线程已把旧 run 的 job 取走并进入执行
    with bw._CTL_LOCK:
        bw._JOB_SPECS[tid] = dict(job)
        bw._TASK_ID_BY_JOBKEY[tid] = tid
        bw._RUN_ID_BY_JOBKEY[tid] = rid_old
        bw._ACTIVE_NORMAL["key"] = tid
        bw._ACTIVE_NORMAL["task_id"] = tid
    old_obj = bw._CURRENT_JOB
    bw._CURRENT_JOB = types.SimpleNamespace(key=tid, task_id=tid, run_id=rid_old)
    try:
        # GUI 对 queued 状态先落 cancelled + bump_run 到新 run，再发 cancel 命令
        assert ts.update_task(tid, status="cancelled", err="已取消下载", why="已取消下载",
                              finished=time.time(), updated=time.time(), bump_run=True)
        cur = ts.get_task(tid)
        rid_new = cur["run_id"]
        assert cur["status"] == "cancelled" and rid_new != rid_old
        bw._handle_control_command({"action": "cancel", "task_id": tid, "id": "cmd-race-cancel"}, {}, {})
        assert bw._JOB_CANCEL.get(tid) is not None and bw._JOB_CANCEL[tid].is_set()
        assert bw._JOB_CANCEL_RID.get(tid) == rid_old, "取消标记应针对仍可能运行的旧 run"
        assert bw._is_cancel_requested() is True, "已被主线程取走的旧 job 必须能感知取消"
    finally:
        bw._CURRENT_JOB = old_obj


# ----------------------------------------------------------------------
# 5. “开始所选”支持已取消/失败/跳过；等待任务仍走 start
# ----------------------------------------------------------------------
def test_start_selected_supports_cancelled_failed_and_waiting():
    link_tid, worker_failed, worker_cancelled, worker_waiting = (
        "start-link-1", "start-wf-1", "start-wc-1", "start-ww-1")
    ts.update_task(link_tid, source="link", kind="link", url="https://example.com/l.mp4",
                   status="cancelled", run_id=ts.new_run_id())
    ts.update_task(worker_failed, source="auto", kind="page", url="https://example.com/wf",
                   status="failed", run_id=ts.new_run_id())
    ts.update_task(worker_cancelled, source="auto", kind="page", url="https://example.com/wc",
                   status="cancelled", run_id=ts.new_run_id())
    ts.update_task(worker_waiting, source="auto", kind="page", url="https://example.com/ww",
                   status="waiting", run_id=ts.new_run_id())
    tasks = {t: ts.get_task(t) for t in (link_tid, worker_failed, worker_cancelled, worker_waiting)}
    rows = [_row_for(t) for t in tasks.values()]
    win = _make_win(_hub_task_rows=tasks, _hub_selected_rows=lambda: rows)
    link_calls = []
    worker_calls = []
    win._hub_requeue_link_task = lambda task, row=None: link_calls.append(task["id"]) or True
    win._hub_send_worker_action = lambda task, row, action, label, **kw: (
        worker_calls.append((task["id"], action)) or ("sent", "ok"))

    win.start_selected_tasks()

    assert link_calls == [link_tid]
    assert sorted(worker_calls) == sorted([
        (worker_failed, "retry"), (worker_cancelled, "retry"), (worker_waiting, "start")])


# ----------------------------------------------------------------------
# 6. 移除按钮提示 & 常驻反馈条
# ----------------------------------------------------------------------
def test_remove_button_tooltip_explains_active_and_local_only_rows():
    win = _make_win()
    win.btn_hub_remove = _Btn()
    dh.MainWindow._hub_sync_remove_button(win, [_row_for({"status": "queued"})])
    assert win.btn_hub_remove.enabled is True
    assert "停止并取消" in win.btn_hub_remove.tooltip
    dh.MainWindow._hub_sync_remove_button(win, [_row_for({"status": "failed"})])
    assert win.btn_hub_remove.enabled is True
    assert "不删除视频文件" in win.btn_hub_remove.tooltip
    dh.MainWindow._hub_sync_remove_button(win, [{"status": "saved", "has_task": False,
                                                 "has_record": False}])
    assert win.btn_hub_remove.enabled is False
    assert "纯本地文件" in win.btn_hub_remove.tooltip


def test_action_feedback_banner_persists_after_row_feedback_expires():
    win = _make_win()
    win.lbl_hub_action_msg = _Label()
    win._hub_action_feedback = {}
    win._hub_feedback_keys = lambda task=None, row=None, url="": [("task", "banner-1")]
    win._hub_set_action_banner = types.MethodType(dh.MainWindow._hub_set_action_banner, win)
    orig_ss = dh.QTimer.singleShot
    dh.QTimer.singleShot = staticmethod(lambda *a, **k: None)
    try:
        assert dh.MainWindow._hub_set_action_feedback(
            win, "✔ 已重试", "success", task={"id": "banner-1"}, detail="已重新加入队列") is True
        assert win.lbl_hub_action_msg.visible is True
        assert "已重试" in win.lbl_hub_action_msg.text
        # 模拟 5 秒 TTL 过后清理行反馈：顶部常驻提示仍在
        win._hub_action_feedback["task" , "banner-1"]["until"] = time.time() - 1
        win._hub_feedback_cleanup = types.MethodType(dh.MainWindow._hub_feedback_cleanup, win)
        assert win._hub_feedback_cleanup() is True
        assert win.lbl_hub_action_msg.visible is True and "已重试" in win.lbl_hub_action_msg.text
    finally:
        dh.QTimer.singleShot = orig_ss


# ----------------------------------------------------------------------
# 7. worker 失联自动恢复只做一次，失败后不再无限拉起；孤儿任务落 failed
# ----------------------------------------------------------------------
def test_worker_health_recovery_is_bounded_and_marks_orphans():
    now = [1000.0]
    orig_time = dh.time.time
    dh.time.time = lambda: now[0]
    try:
        win = _make_win()
        win._hub_worker_expected = lambda: True
        attempts = []
        win._hub_request_worker_recovery = lambda: attempts.append(now[0]) or True
        snap_missing = {"running": True, "browser_worker": False}
        win._observe_worker_health(snap_missing)
        now[0] += 1.0
        win._observe_worker_health(snap_missing)
        assert attempts == []
        now[0] += 1.5
        win._observe_worker_health(snap_missing)
        assert len(attempts) == 1
        # 模拟恢复失败：记录失败并清空 missing_since；后续快照不再无限触发恢复
        win._fail_orphan_worker_tasks = lambda reason: 0
        win._on_worker_recover_done((False, "spawn failed"))
        assert win._worker_recover_notice is True
        now[0] += 5.0
        win._observe_worker_health(snap_missing)
        now[0] += 5.0
        win._observe_worker_health(snap_missing)
        assert len(attempts) == 1
        # worker 恢复后重新允许下一轮失联恢复
        win._observe_worker_health({"running": True, "browser_worker": True})
        assert win._worker_recover_notice is False
    finally:
        dh.time.time = orig_time

    # 孤儿任务：queued/waiting/downloading/recording 的 worker 任务置为可重试失败；
    # 已暂挂、链接队列与终态任务不动。
    t_q, t_w, t_d, t_r, t_p, t_l, t_s = (
        "orph-q", "orph-w", "orph-d", "orph-r", "orph-p", "orph-l", "orph-s")
    rid = ts.new_run_id()
    ts.update_task(t_q, source="auto", kind="page", url="https://example.com/q",
                   status="queued", run_id=rid)
    ts.update_task(t_w, source="deep", kind="page", url="https://example.com/w",
                   status="waiting", run_id=rid)
    ts.update_task(t_d, source="auto", kind="page", url="https://example.com/d",
                   status="downloading", run_id=rid)
    ts.update_task(t_r, source="auto", kind="live", url="https://example.com/r",
                   status="recording", run_id=rid)
    ts.update_task(t_p, source="auto", kind="page", url="https://example.com/p",
                   status="paused", run_id=rid)
    ts.update_task(t_l, source="link", kind="link", url="https://example.com/l",
                   status="queued", run_id=rid)
    ts.update_task(t_s, source="auto", kind="page", url="https://example.com/s",
                   status="saved", run_id=rid)
    win2 = _make_win()
    count = win2._fail_orphan_worker_tasks("spawn failed")
    assert count == 4
    assert ts.get_task(t_q)["status"] == "failed" and "后台保存进程未运行" in ts.get_task(t_q)["detail"]
    assert ts.get_task(t_w)["status"] == "failed"
    assert ts.get_task(t_d)["status"] == "failed"
    assert ts.get_task(t_r)["status"] == "failed"
    assert ts.get_task(t_p)["status"] == "paused"
    assert ts.get_task(t_l)["status"] == "queued"
    assert ts.get_task(t_s)["status"] == "saved"


def test_worker_action_queued_during_recovery_is_sent_after_restart():
    tid = "auto-recover-action-1"
    url = "https://example.com/watch/recover"
    ts.update_task(tid, source="auto", kind="page", url=url, status="failed",
                   run_id=ts.new_run_id())
    task = ts.get_task(tid)
    win = _make_win(_hub_task_rows={tid: task})
    win._hub_worker_snapshot = lambda: (False, True)
    win._hub_request_worker_recovery = lambda: True
    state, detail = win._hub_send_worker_action(task, None, "retry", "重试")
    assert state == "recovering"
    assert win._hub_worker_actions_after_recover == [{"tid": tid, "action": "retry", "label": "重试"}]
    assert not [c for c in ts.read_commands(0)[1] if c.get("task_id") == tid]

    win._fail_orphan_worker_tasks = lambda reason: 0
    win._on_worker_recover_done((True, "ok"))
    assert win.watched and win.watched[0][:3] == (tid, "重试", "retry")
    cmds = [c for c in ts.read_commands(0)[1] if c.get("task_id") == tid]
    assert cmds and cmds[-1]["action"] == "retry"


# ----------------------------------------------------------------------
# 8. 真实状态轮询：任务定义丢失/失败立即报错，成功才报成功，旧轮询不覆盖新操作
# ----------------------------------------------------------------------
def test_worker_command_watcher_reports_real_failure_and_success():
    tid = "watch-cmd-1"
    ts.update_task(tid, source="auto", kind="page", url="https://example.com/watch/1",
                   status="failed", err="old", detail="旧错误", run_id=ts.new_run_id())
    callbacks = []
    orig_ss = dh.QTimer.singleShot
    dh.QTimer.singleShot = staticmethod(lambda _ms, fn: callbacks.append(fn))
    try:
        win = _make_win()
        dh.MainWindow._hub_watch_worker_command(win, tid, None, "重试", action="retry", timeout=6.0)
        assert len(callbacks) == 1
        # worker 真正处理失败：把错误说明写回任务，轮询应立刻报失败而不是等超时假成功
        ts.update_task(tid, detail="原任务定义已丢失，无法自动重试（可重新播放该页面或粘贴链接下载）")
        callbacks.pop(0)()
        assert win.feedback and win.feedback[-1][0] == "✖ 重试失败"
        assert "原任务定义已丢失" in win.feedback[-1][2]

        # 成功路径：任务真的变为 queued 才报“已重试”
        tid2 = "watch-cmd-2"
        ts.update_task(tid2, source="auto", kind="page", url="https://example.com/watch/2",
                       status="cancelled", run_id=ts.new_run_id())
        win2 = _make_win()
        dh.MainWindow._hub_watch_worker_command(win2, tid2, None, "重试", action="retry", timeout=6.0)
        cb = callbacks.pop(0)
        ts.update_task(tid2, status="queued", restart=True)
        cb()
        assert win2.feedback and win2.feedback[-1][0] == "✔ 已重试"

        # 旧轮询在用户发起新操作后失效，不能用旧结果覆盖新操作反馈
        tid3 = "watch-cmd-3"
        ts.update_task(tid3, source="auto", kind="page", url="https://example.com/watch/3",
                       status="failed", detail="old", run_id=ts.new_run_id())
        win3 = _make_win()
        dh.MainWindow._hub_watch_worker_command(win3, tid3, None, "重试", action="retry", timeout=6.0)
        old_cb = callbacks.pop(0)
        dh.MainWindow._hub_watch_worker_command(win3, tid3, None, "重试", action="retry", timeout=6.0)
        new_cb = callbacks.pop(0)
        before = len(win3.feedback)
        ts.update_task(tid3, status="queued", restart=True)
        old_cb()
        assert len(win3.feedback) == before, "过期轮询不应写反馈"
        new_cb()
        assert win3.feedback[-1][0] == "✔ 已重试"
    finally:
        dh.QTimer.singleShot = orig_ss


# ----------------------------------------------------------------------
# 9. v6.0.0 持久化队列里的旧跨队列自动保存任务迁移
# ----------------------------------------------------------------------
def test_restore_migrates_legacy_auto_task_out_of_link_queue():
    tid = "legacy-restore-auto-1"
    url = "https://example.com/watch/legacy-restore"
    ts.update_task(tid, source="auto", kind="page", url=url, title="旧自动保存任务",
                   status="queued", run_id=ts.new_run_id())
    auto.save_queue([{"url": url, "status": "queued", "priority": "normal"}])
    pending = []
    win = _make_win()
    win._enqueue_mixed_jobs = lambda jobs, **kw: pending.extend(jobs) or len(jobs)
    win._reconcile_link_tasks_after_restore = lambda **kw: 0
    win._link_task_media_item = lambda _t: None

    dh.MainWindow._restore_link_queue(win)

    cur = ts.get_task(tid)
    assert cur["status"] == "failed"
    assert "旧版本跨队列任务已跳过" in (cur.get("detail") or "")
    assert pending == []
    assert auto.load_queue() == []

def test_restore_drops_stale_queue_item_for_legacy_terminal_auto_task():
    """v6.0.0 误入链接队列的自动保存任务已结束（取消/失败/完成）时，旧 link_queue.json 不能让它复活下载。"""
    tid = "legacy-cancelled-auto-1"
    url = "https://example.com/watch/legacy-cancelled"
    ts.update_task(tid, source="auto", kind="page", url=url, title="已取消的旧自动保存任务",
                   status="cancelled", err="已取消下载", why="已取消下载",
                   run_id=ts.new_run_id())
    tid_failed = "legacy-failed-auto-1"
    url_failed = "https://example.com/watch/legacy-failed"
    ts.update_task(tid_failed, source="deep", kind="page", url=url_failed, title="旧失败自动保存任务",
                   status="failed", err="旧链接下载失败", run_id=ts.new_run_id())
    auto.save_queue([
        {"url": url, "status": "queued", "priority": "normal"},
        {"url": url_failed, "status": "queued", "priority": "normal"},
    ])
    pending = []
    win = _make_win()
    win._enqueue_mixed_jobs = lambda jobs, **kw: pending.extend(jobs) or len(jobs)
    win._reconcile_link_tasks_after_restore = lambda **kw: 0

    dh.MainWindow._restore_link_queue(win)

    cur = ts.get_task(tid)
    assert cur["status"] == "cancelled"
    cur_failed = ts.get_task(tid_failed)
    assert cur_failed["status"] == "failed"
    assert pending == []
    assert auto.load_queue() == []