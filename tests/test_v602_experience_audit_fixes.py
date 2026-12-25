# -*- coding: utf-8 -*-
"""v6.0.2 下载记录/保存队列体验审计修复回归。

覆盖删除/取消抑制账本、停止对账、暂停确认、失败反馈、清空/移除失败保护、
链接任务降级与不删行合并、FIFO 恢复、剪贴板抑制清理等。"""
import inspect
import os
import queue
import shutil
import tempfile
import types

import pytest

import browser_worker as bw
import douyin_helper as dh
import task_store as ts


@pytest.fixture(autouse=True)
def _isolated_task_store():
    root = tempfile.mkdtemp(prefix="vcg_v602_tasks_")
    ts.set_root(root)
    with bw._CTL_LOCK:
        for name in ("_JOB_CANCEL", "_JOB_CANCEL_RID", "_ACTIVE_PROCS",
                     "_PAUSED_TASKS", "_APPROVED_KEYS", "_DEFERRED_JOBS",
                     "_HELD_JOBS", "_JOB_SPECS", "_TASK_ID_BY_JOBKEY",
                     "_RUN_ID_BY_JOBKEY", "_PAUSED_RUN_BY_KEY", "_COLLIDED_JOBS"):
            getattr(bw, name).clear()
    while True:
        try:
            bw._MAIN_QUEUE.get_nowait()
        except queue.Empty:
            break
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
        ts.set_root(os.path.abspath(os.environ.get("DY_CAPTURE_ROOT") or root))
        shutil.rmtree(root, ignore_errors=True)


class _Btn:
    def __init__(self):
        self.enabled = True
        self.tooltip = ""

    def setEnabled(self, v):
        self.enabled = bool(v)

    def setToolTip(self, v):
        self.tooltip = str(v)


def _bind(win, *names):
    for name in names:
        raw = inspect.getattr_static(dh.MainWindow, name)
        if isinstance(raw, staticmethod):
            setattr(win, name, raw.__func__)
        else:
            setattr(win, name, types.MethodType(raw, win))


def _base_win(**attrs):
    win = types.SimpleNamespace(
        cfg={"language": "zh", "browser_capture": True, "bili_capture": True,
             "capture_history": True},
        _closing=False,
        _link_queue=[], _link_paused={}, _link_active=None, _link_seq=0,
        _link_known_keys=lambda: set(), _link_known_urls=lambda: [],
        _link_item_media=lambda _r: None,
        _task_store_enabled=lambda: True,
        _task_upsert_safe=lambda tid, **fields: ts.update_task(tid, **fields),
        _sync_persist_queue=lambda *a, **k: None,
        _update_link_queue_ui=lambda: None,
        _link_pump=lambda: None,
        _hub_set_action_feedback=lambda *a, **k: True,
        _hub_set_action_banner=lambda *a, **k: True,
        feedback=[], banners=[], messages=[], refreshes=0,
        txt_dl=types.SimpleNamespace(append=lambda *a, **k: None),
    )
    def _msg(msg, ok=True):
        win.messages.append((msg, bool(ok)))
    def _refresh(**kw):
        win.refreshes += 1
    win.set_msg = _msg
    win.refresh_downloads = _refresh
    win._hub_set_action_feedback = lambda text, group, task=None, row=None, url="", detail="", ttl=None: (
        win.feedback.append((text, group, detail)) or True)
    win._hub_set_action_banner = lambda text, group="pending": (
        win.banners.append((text, group)) or True)
    for k, v in attrs.items():
        setattr(win, k, v)
    return win


# ---------------------------------------------------------------------------
# 1. 删除/取消抑制账本
# ---------------------------------------------------------------------------
def test_tombstone_delete_blocks_old_job_and_clears_on_new_capture():
    ts.update_task("t-del", source="auto", kind="page", url="https://example.com/v",
                   status="saved", ts=100.0, finished=110.0, run_id="r1")
    assert ts.delete_tasks(["t-del"]) is True
    assert ts.is_tombstoned("t-del") is True
    old_job = {"key": "page-key", "task_id": "t-del", "ts": 100.0, "run_id": "r1"}
    assert bw._should_skip_by_task("t-del", old_job) is True
    # 删除后用户立刻重播同页面：新 job.ts 晚于删除时间，不能被误杀
    deleted_ts = ts.tombstone_times(["t-del"])["t-del"]
    new_job = {"key": "page-key", "task_id": "t-del", "ts": deleted_ts + 5.0,
               "run_id": "r-new"}
    assert bw._should_skip_by_task("t-del", new_job) is False
    # 新捕获任务写入后抑制解除
    assert ts.update_task("t-del", source="auto", kind="page", url="https://example.com/v2",
                          status="queued", ts=deleted_ts + 5.0, run_id="r-new") is True
    assert ts.is_tombstoned("t-del") is False


def test_tombstone_cancel_blocks_old_job_and_retry_clears_it():
    ts.update_task("t-can", source="auto", kind="page", url="https://example.com/c",
                   status="queued", ts=50.0, run_id="r-old")
    assert ts.update_task("t-can", status="cancelled", bump_run=True) is True
    assert ts.is_tombstoned("t-can") is True
    cur = ts.get_task("t-can")
    old_job = {"key": "k-can", "task_id": "t-can", "ts": 50.0, "run_id": "r-old"}
    assert bw._should_skip_by_task("t-can", old_job) is True
    # 显式重试（restart）解除取消抑制，新的 run 可以正常处理
    assert ts.update_task("t-can", status="queued", restart=True, ts=51.0) is True
    assert ts.is_tombstoned("t-can") is False
    fresh = ts.get_task("t-can")
    assert fresh["run_id"] != cur["run_id"]
    retry_job = {"key": "k-can", "task_id": "t-can", "ts": 51.0,
                 "run_id": fresh["run_id"]}
    assert bw._should_skip_by_task("t-can", retry_job) is False


def test_clear_tasks_tombstones_only_terminal_rows():
    ts.update_task("t-done", source="auto", kind="page", url="https://e/1",
                   status="saved", ts=1.0, finished=2.0, run_id="r1")
    ts.update_task("t-fail", source="auto", kind="page", url="https://e/2",
                   status="failed", ts=1.0, finished=2.0, run_id="r2")
    ts.update_task("t-run", source="auto", kind="page", url="https://e/3",
                   status="downloading", ts=1.0, run_id="r3")
    assert ts.clear_tasks(statuses=list(ts.TERMINAL_STATUSES)) is True
    assert ts.is_tombstoned("t-done") is True
    assert ts.is_tombstoned("t-fail") is True
    assert ts.is_tombstoned("t-run") is False
    assert ts.get_task("t-run") is not None
    assert ts.clear_tasks(statuses=[]) is True


# ---------------------------------------------------------------------------
# 2. 停止自动保存后的任务对账
# ---------------------------------------------------------------------------
def test_reconcile_worker_tasks_after_stop_only_when_really_stopped():
    ts.update_task("w-wait", source="auto", kind="page", url="https://e/w1",
                   status="waiting", run_id="rw1")
    ts.update_task("w-down", source="auto", kind="page", url="https://e/w2",
                   status="downloading", run_id="rw2")
    ts.update_task("w-pause", source="auto", kind="page", url="https://e/w3",
                   status="paused", run_id="rw3")
    ts.update_task("w-saved", source="auto", kind="page", url="https://e/w4",
                   status="saved", run_id="rw4")
    ts.update_task("l-queue", source="link", kind="link", url="https://e/w5",
                   status="queued", run_id="rl5")
    snap = {"value": (False, True)}
    win = _base_win()
    win._hub_worker_snapshot = lambda: snap["value"]
    _bind(win, "_task_queue_backend", "_reconcile_worker_tasks_after_stop")
    assert win._reconcile_worker_tasks_after_stop() == 0
    snap["value"] = (False, False)
    assert win._reconcile_worker_tasks_after_stop() == 2
    assert ts.get_task("w-wait")["status"] == "failed"
    assert ts.get_task("w-down")["status"] == "failed"
    assert "自动保存已停止" in (ts.get_task("w-wait")["detail"] or "")
    assert ts.get_task("w-pause")["status"] == "paused"
    assert ts.get_task("w-saved")["status"] == "saved"
    assert ts.get_task("l-queue")["status"] == "queued"


# ---------------------------------------------------------------------------
# 3. 暂挂：后台确认、失败反馈与超时
# ---------------------------------------------------------------------------
def test_pause_worker_task_waits_for_worker_ack_and_never_fakes_success(monkeypatch):
    ts.update_task("w-p1", source="auto", kind="page", url="https://e/p1",
                   status="queued", run_id="rp1")
    task = ts.get_task("w-p1")
    row = {"task_id": "w-p1", "status": "queued", "has_task": True}
    calls = []
    win = _base_win()
    win._selected_task_objs = lambda: [task]
    win._hub_selected_task_row_map = lambda: {"w-p1": row}
    win._hub_worker_snapshot = lambda: (True, True)
    win._hub_watch_worker_pause = lambda tid, row, timeout=6.0: calls.append(("watch", tid))
    _bind(win, "_task_queue_backend", "pause_selected_tasks")
    monkeypatch.setattr(ts, "send_command", lambda action, tid: {"action": action, "task_id": tid})
    win.pause_selected_tasks()
    assert calls == [("watch", "w-p1")]
    # 不能抢先在 GUI 本地把任务写成 paused 假成功
    assert ts.get_task("w-p1")["status"] == "queued"
    assert any("正在暂挂" in m for m, _ok in win.messages)


def test_pause_command_send_failure_reports_error(monkeypatch):
    ts.update_task("w-p2", source="auto", kind="page", url="https://e/p2",
                   status="waiting", run_id="rp2")
    task = ts.get_task("w-p2")
    row = {"task_id": "w-p2", "status": "waiting", "has_task": True}
    win = _base_win()
    win._selected_task_objs = lambda: [task]
    win._hub_selected_task_row_map = lambda: {"w-p2": row}
    win._hub_worker_snapshot = lambda: (True, True)
    _bind(win, "_task_queue_backend", "pause_selected_tasks")
    monkeypatch.setattr(ts, "send_command", lambda action, tid: None)
    win.pause_selected_tasks()
    assert ts.get_task("w-p2")["status"] == "waiting"
    assert any(t == "✖ 暂挂失败" and g == "failed" for t, g, _d in win.feedback)
    assert any(ok is False for _m, ok in win.messages)


def test_pause_offline_worker_writes_paused_with_explicit_notice():
    ts.update_task("w-p3", source="auto", kind="page", url="https://e/p3",
                   status="queued", run_id="rp3")
    task = ts.get_task("w-p3")
    row = {"task_id": "w-p3", "status": "queued", "has_task": True}
    win = _base_win()
    win._selected_task_objs = lambda: [task]
    win._hub_selected_task_row_map = lambda: {"w-p3": row}
    win._hub_worker_snapshot = lambda: (False, True)
    _bind(win, "_task_queue_backend", "pause_selected_tasks")
    win.pause_selected_tasks()
    assert ts.get_task("w-p3")["status"] == "paused"
    assert any("启动后生效" in d for _t, _g, d in win.feedback)


def test_pause_watcher_reports_success_only_after_db_paused(monkeypatch):
    ts.update_task("w-pw", source="auto", kind="page", url="https://e/pw",
                   status="queued", run_id="rpw")
    callbacks = []
    monkeypatch.setattr(dh.QTimer, "singleShot",
                        staticmethod(lambda _ms, fn: callbacks.append(fn)))
    win = _base_win()
    _bind(win, "pause_selected_tasks", "_hub_watch_worker_pause")
    win._hub_watch_worker_pause("w-pw", None, timeout=3.0)
    assert len(callbacks) == 1
    ts.update_task("w-pw", status="paused", detail="已暂挂")
    callbacks.pop(0)()
    assert any(t == "✔ 已暂挂" and g == "pending" for t, g, _d in win.feedback)
    assert any("已暂挂任务" in m and ok for m, ok in win.messages)


def test_pause_watcher_timeout_marks_error(monkeypatch):
    ts.update_task("w-pt", source="auto", kind="page", url="https://e/pt",
                   status="queued", run_id="rpt")
    callbacks = []
    monkeypatch.setattr(dh.QTimer, "singleShot",
                        staticmethod(lambda _ms, fn: callbacks.append(fn)))
    marks = []
    win = _base_win()
    win._hub_mark_task_action_result = lambda task, row, ok, label, detail="": marks.append(
        (ok, label, detail))
    orig_time = dh.time.time
    clock = {"now": orig_time()}
    monkeypatch.setattr(dh.time, "time", lambda: clock["now"])
    _bind(win, "pause_selected_tasks", "_hub_watch_worker_pause")
    win._hub_watch_worker_pause("w-pt", None, timeout=1.0)
    clock["now"] += 5.0
    callbacks.pop(0)()
    assert marks and marks[0][0] is False and "未响应" in marks[0][2]


# ---------------------------------------------------------------------------
# 4. 自动保存开关关闭时的准确提示
# ---------------------------------------------------------------------------
def test_worker_action_reports_exact_switch_off_reason():
    task = {"id": "w-sw", "source": "auto", "kind": "page", "url": "https://e/sw",
            "status": "waiting"}
    cases = [
        ({"browser_capture": False, "bili_capture": False}, "均已关闭"),
        ({"browser_capture": False, "bili_capture": True}, "网页视频自动保存已关闭"),
        ({"browser_capture": True, "bili_capture": False}, "B站客户端自动保存已关闭"),
    ]
    for cfg, expect in cases:
        t = dict(task)
        if "B站" in expect:
            t["source"] = "bilibili"
        win = _base_win(cfg=dict({"language": "zh", "capture_history": True}, **cfg))
        win._hub_worker_snapshot = lambda: (False, True)
        win._hub_worker_expected = lambda: False
        win._hub_task_is_live = lambda _t: False
        _bind(win, "_task_queue_backend", "_hub_send_worker_action")
        state, detail = win._hub_send_worker_action(t, None, "retry", "重试")
        assert state == "failed"
        assert expect in detail


# ---------------------------------------------------------------------------
# 5. 清空/移除失败保护与空内容提示
# ---------------------------------------------------------------------------
def test_remove_selected_rows_failure_keeps_files_unsuppressed(monkeypatch):
    suppressed = []
    win = _base_win(_hub_selected_rows=lambda: [{
        "task_id": "t-rm", "has_task": True, "status": "failed",
        "file": "C:/videos/a.mp4", "history_key": "h1", "has_record": True,
    }])
    _bind(win, "_hub_row_removable", "remove_selected_hub_rows")
    monkeypatch.setattr(dh.QMessageBox, "question", staticmethod(lambda *a, **k: dh.QMessageBox.Yes))
    warnings = []
    monkeypatch.setattr(dh.QMessageBox, "warning",
                        staticmethod(lambda *a, **k: warnings.append(a)))
    monkeypatch.setattr(ts, "delete_tasks", lambda ids: False)
    monkeypatch.setattr(dh.core, "delete_capture_records", lambda keys: 1)
    monkeypatch.setattr(dh._hub, "hub_mark_files_suppressed",
                        lambda *a, **k: suppressed.append(a))
    win.remove_selected_hub_rows()
    assert warnings
    assert suppressed == []
    assert any(ok is False and "移除失败" in m for m, ok in win.messages)


def test_remove_selected_rows_reports_db_success_when_history_fails(monkeypatch):
    suppressed = []
    win = _base_win(_hub_selected_rows=lambda: [{
        "task_id": "t-rm2", "has_task": True, "status": "saved",
        "file": "C:/videos/b.mp4", "history_key": "h2", "has_record": True,
    }])
    _bind(win, "_hub_row_removable", "remove_selected_hub_rows")
    monkeypatch.setattr(dh.QMessageBox, "question", staticmethod(lambda *a, **k: dh.QMessageBox.Yes))
    monkeypatch.setattr(dh.QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(ts, "delete_tasks", lambda ids: True)
    monkeypatch.setattr(dh.core, "delete_capture_records", lambda keys: -1)
    monkeypatch.setattr(dh._hub, "hub_mark_files_suppressed",
                        lambda *a, **k: suppressed.append(a))
    win.remove_selected_hub_rows()
    assert suppressed == []
    assert any(ok is False for _m, ok in win.messages)


def test_clear_hub_records_empty_no_confirm_and_keeps_decisions(monkeypatch):
    asked = []
    mentions = []
    win = _base_win(_hub_all_rows=[], btn_hub_clear=_Btn())
    _bind(win, "_hub_clearable_counts", "_hub_sync_clear_button", "clear_hub_records")
    monkeypatch.setattr(dh.QMessageBox, "question",
                        staticmethod(lambda *a, **k: asked.append(a) or dh.QMessageBox.Yes))
    monkeypatch.setattr(dh._hub, "hub_mark_cleared", lambda *a, **k: mentions.append(a))
    win.clear_hub_records()
    assert asked == []
    assert mentions == []
    assert win.btn_hub_clear.enabled is False
    assert any(ok is True for _m, ok in win.messages)


def test_clear_hub_records_failure_warns_without_marking_cleared(monkeypatch):
    ts.update_task("t-cl", source="auto", kind="page", url="https://e/cl",
                   status="saved", ts=1.0, finished=2.0, run_id="rcl")
    row = {"task_id": "t-cl", "has_task": True, "status": "saved", "file": "C:/v/cl.mp4"}
    win = _base_win(_hub_all_rows=[row], btn_hub_clear=_Btn())
    _bind(win, "_hub_clearable_counts", "_hub_sync_clear_button", "clear_hub_records")
    mentions = []
    warnings = []
    monkeypatch.setattr(dh.QMessageBox, "question", staticmethod(lambda *a, **k: dh.QMessageBox.Yes))
    monkeypatch.setattr(dh.QMessageBox, "warning",
                        staticmethod(lambda *a, **k: warnings.append(a)))
    monkeypatch.setattr(ts, "clear_tasks", lambda statuses=None: False)
    monkeypatch.setattr(dh.core, "clear_download_history", lambda: True)
    monkeypatch.setattr(dh._hub, "hub_mark_cleared", lambda *a, **k: mentions.append(a))
    win.clear_hub_records()
    assert warnings
    assert mentions == []
    assert any(ok is False for _m, ok in win.messages)


# ---------------------------------------------------------------------------
# 6. 链接队列 FIFO、剪贴板抑制清理与合并提示
# ---------------------------------------------------------------------------
def test_resume_link_task_appends_fifo_and_cancel_clears_clip_suppression():
    u_existing = "https://example.com/existing"
    u_paused = "https://example.com/paused"
    item_existing = {"seq": 1, "url": u_existing, "task_id": "l-ex", "run_id": "re1"}
    item_paused = {"seq": 2, "url": u_paused, "task_id": "t-p", "run_id": "rp"}
    win = _base_win(
        _link_queue=[item_existing],
        _link_paused={"t-p": item_paused},
        clip_handled={u_paused},
    )
    _bind(win, "_resume_link_task", "_clip_forget_url", "_link_queue_key", "_link_item_media")
    win._task_upsert_safe = lambda tid, **fields: True
    # 直接验证内存队列顺序：继续后追加到末尾而不是插队到队首
    assert win._resume_link_task("t-p") is True
    assert [it["task_id"] for it in win._link_queue] == ["l-ex", "t-p"]

    # 取消暂挂任务后，剪贴板里记住的同一链接应被释放，允许再次复制重试
    win._task_upsert_safe = lambda tid, **fields: ts.update_task(tid, **fields)
    win.clip_handled = {u_paused}
    win._link_queue = []
    win._link_paused = {"t-p2": {"url": u_paused, "task_id": "t-p2", "run_id": "rp2"}}
    ts.update_task("t-p2", source="link", kind="link", url=u_paused,
                   status="paused", run_id="rp2")
    _bind(win, "_cancel_link_task")
    assert win._cancel_link_task("t-p2") is True
    assert u_paused not in win.clip_handled
    assert ts.get_task("t-p2")["status"] == "cancelled"


# ---------------------------------------------------------------------------
# 7. 任务定义丢失后知情降级到链接下载，不删行不重复排队
# ---------------------------------------------------------------------------
def test_retry_definition_lost_falls_back_to_link_queue():
    ts.update_task("t-lost", source="auto", kind="page", url="https://example.com/lost",
                   status="failed", err="原任务定义已丢失，无法自动重试",
                   why="原任务定义已丢失", detail="原任务定义已丢失", ts=10.0,
                   run_id="rlost")
    task = ts.get_task("t-lost")
    row = {"task_id": "t-lost", "status": "failed", "has_task": True,
           "url": "https://example.com/lost"}
    win = _base_win(_hub_task_rows={"t-lost": task},
                    _hub_selected_rows=lambda: [row],
                    _hub_pick_url=lambda r: r.get("url") or "",
                    _hub_send_worker_action=lambda *a, **k: ("failed", "不应走 worker"))
    _bind(win, "retry_selected_hub_rows", "_hub_link_fallback_from_task",
          "_enqueue_link_jobs", "_task_queue_backend", "_link_queue_key",
          "_link_item_media", "_link_task_state", "_hub_queue_paused",
          "_hub_queue_paused_detail")
    assert win._link_queue == []
    win.retry_selected_hub_rows()
    cur = ts.get_task("t-lost")
    assert cur["status"] == "queued"
    assert cur["source"] == "link" and cur["kind"] == "link"
    assert len(win._link_queue) == 1 and win._link_queue[0]["task_id"] == "t-lost"
    assert any("改用链接下载" in d for _t, _g, d in win.feedback)


def test_retry_definition_lost_duplicate_merges_without_deleting_row():
    u = "https://example.com/dup"
    ts.update_task("t-old", source="auto", kind="page", url=u, status="failed",
                   err="原任务定义已丢失", why="原任务定义已丢失",
                   detail="原任务定义已丢失", ts=10.0, run_id="rold")
    old_task = ts.get_task("t-old")
    ts.update_task("t-exist", source="link", kind="link", url=u, status="queued",
                   ts=20.0, run_id="rex")
    existing = {"task_id": "t-exist", "url": u, "run_id": "rex"}
    row = {"task_id": "t-old", "status": "failed", "has_task": True, "url": u}
    win = _base_win(_hub_task_rows={"t-old": old_task},
                    _hub_selected_rows=lambda: [row],
                    _hub_pick_url=lambda r: r.get("url") or "")
    win._link_queue = []
    win._link_known_keys = lambda: {u}
    win._link_find_duplicate = lambda _key: ("queued", existing)
    _bind(win, "retry_selected_hub_rows", "_hub_link_fallback_from_task",
          "_enqueue_link_jobs", "_task_queue_backend", "_link_queue_key",
          "_link_item_media", "_link_task_state", "_hub_queue_paused",
          "_hub_queue_paused_detail", "_hub_merged_link_detail")
    win.retry_selected_hub_rows()
    cur = ts.get_task("t-old")
    assert cur is not None  # 被点击的行必须保留，不能 delete_tasks
    assert cur["status"] == "cancelled"
    assert "已在下载队列" in (cur["detail"] or "")
    # 已有队列项不受影响
    assert ts.get_task("t-exist")["status"] == "queued"
    assert any("无" not in t and ("已在队列" in t or "已重试" in t)
               for t, _g, _d in win.feedback)


# ---------------------------------------------------------------------------
# 8. 状态不支持操作时的跳过提示（不静默）
# ---------------------------------------------------------------------------
def test_retry_saved_row_reports_unsupported_status():
    row = {"task_id": "t-saved", "status": "saved", "has_task": False}
    win = _base_win(_hub_selected_rows=lambda: [row])
    _bind(win, "retry_selected_hub_rows", "_hub_link_fallback_from_task")
    win.retry_selected_hub_rows()
    assert win.messages and win.messages[-1][1] is False
    assert "不支持重试" in win.messages[-1][0] or "状态" in win.messages[-1][0]


# ---------------------------------------------------------------------------
# 9. 恢复结果的代际作废，不会用旧成功误报
# ---------------------------------------------------------------------------
def test_worker_recover_done_stale_epoch_never_claims_success():
    ts.update_task("t-rec", source="auto", kind="page", url="https://e/rec",
                   status="failed", run_id="rrec")
    win = _base_win(_capture_epoch=5, _worker_recover_inflight=True,
                    _hub_worker_actions_after_recover=[
                        {"tid": "t-rec", "action": "retry", "label": "重试"}],
                    _hub_worker_snapshot=lambda: (False, False))
    _bind(win, "_on_worker_recover_done", "_replay_worker_actions_after_recover")
    win._on_worker_recover_done((True, "ok", 4, False))
    assert win._hub_worker_actions_after_recover == []
    assert not any(t == "✔ 后台保存进程已自动重启" for t, _g in win.banners)
    assert not win.feedback


def test_worker_recover_done_aborted_does_not_report_failure_or_success():
    win = _base_win(_capture_epoch=3, _worker_recover_inflight=True,
                    _worker_recover_notice=False, _worker_recover_last=999.0,
                    _hub_worker_snapshot=lambda: (False, True))
    _bind(win, "_on_worker_recover_done")
    win._on_worker_recover_done((False, "用户停止", 3, True))
    assert win._worker_recover_inflight is False
    assert win._worker_recover_notice is False
    assert win._worker_recover_last == 0.0
    assert not win.banners


def test_browser_worker_bootstraps_own_dir_before_local_imports():
    """便携版 runtime/python.exe 带 ._pth 隔离模式，脚本目录不会自动进 sys.path；
    browser_worker 必须在任何本地模块 import 之前把自身目录放进 sys.path。"""
    import ast
    src_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    path = os.path.join(src_dir, "browser_worker.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    local_roots = {f[:-3] for f in os.listdir(src_dir) if f.endswith(".py")}
    local_roots |= {d for d in os.listdir(src_dir)
                    if os.path.isdir(os.path.join(src_dir, d)) and not d.startswith("__")}
    bootstrap_line = None
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "insert" and isinstance(node.func.value, ast.Attribute) \
                and node.func.value.attr == "path":
            bootstrap_line = node.lineno
            break
    assert bootstrap_line is not None, "browser_worker 缺少 sys.path.insert 引导"
    for node in tree.body:
        if isinstance(node, ast.Import):
            names = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module.split(".")[0]]
        else:
            continue
        early = [n for n in names if n in local_roots]
        assert not early or node.lineno > bootstrap_line, \
            f"browser_worker 在第 {node.lineno} 行先 import 了本地模块 {early}，早于 sys.path 引导"
        if "safe_headers" in names:
            assert node.lineno > bootstrap_line