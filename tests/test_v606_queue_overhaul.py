# -*- coding: utf-8 -*-
"""v6.0.6 下载列表与队列重构回归：
- 活动任务取消等待真实线程出口事件（不提前写 cancelled）
- 排队任务“开始所选”置顶、worker remove 彻底清理与 tombstone
- 合并行/勾选列对所有 task_id 生效
- 活动任务（worker 与链接）可暂挂；链接暂停/恢复与置顶
"""
import ast
import os
import queue
import shutil
import tempfile
import threading
import time
import types

import pytest

import browser_worker as bw
import douyin_helper as dh
import task_store as ts


@pytest.fixture(autouse=True)
def _fresh_worker_state():
    fresh_root = tempfile.mkdtemp(prefix="vcg_v606_tasks_")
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
    old_obj = bw._CURRENT_JOB
    bw._CURRENT_JOB = threading.local()
    try:
        yield
    finally:
        bw._CURRENT_JOB = old_obj
        try:
            ts.set_root(os.path.abspath(os.environ.get("DY_CAPTURE_ROOT") or fresh_root))
        except Exception:
            pass
        shutil.rmtree(fresh_root, ignore_errors=True)




def _job(key, **kw):
    d = {
        "key": key, "ts": time.time(), "kind": "page",
        "url": "https://example.com/watch/1", "site": "example", "title": "测试任务",
        "headers": {"Referer": "https://example.com/watch/1"},
    }
    d.update(kw)
    return d


def _bind(win, *names):
    for name in names:
        setattr(win, name, types.MethodType(getattr(dh.MainWindow, name), win))


# ---------------------------------------------------------------------------
# worker 取消/开始/移除
# ---------------------------------------------------------------------------
def test_worker_active_cancel_waits_for_thread_exit_event():
    tid = "v606-active-cancel"
    rid = ts.new_run_id()
    job = _job(tid, task_id=tid, run_id=rid)
    ts.update_task(tid, source="auto", kind="page", url=job["url"], title="活动取消",
                   status="downloading", run_id=rid)
    with bw._CTL_LOCK:
        bw._JOB_SPECS[tid] = dict(job)
        bw._TASK_ID_BY_JOBKEY[tid] = tid
        bw._RUN_ID_BY_JOBKEY[tid] = rid
        bw._ACTIVE_NORMAL["key"] = tid
        bw._ACTIVE_NORMAL["task_id"] = tid
    bw._CURRENT_JOB.key = tid
    bw._CURRENT_JOB.task_id = tid
    bw._CURRENT_JOB.run_id = rid
    try:
        processed = {}
        bw._handle_control_command({"action": "cancel", "task_id": tid, "id": "cmd-c1"}, {}, processed)
        cur = ts.get_task(tid)
        assert cur["status"] == "downloading", "活动任务取消不能提前写 cancelled"
        assert cur["run_id"] == rid, "活动任务取消不能提前 bump_run"
        assert "正在取消" in (cur.get("detail") or "")
        assert bw._JOB_CANCEL[tid].is_set()
        assert bw._JOB_CANCEL_RID[tid] == rid
        # 旧线程真正退出后通过 browser-cancelled 事件落终态，旧 run 仍可正常写入
        bw._task_sync_from_event("browser-cancelled", {
            "key": tid, "task_id": tid, "run_id": rid, "why": "已取消下载"})
        cur2 = ts.get_task(tid)
        assert cur2["status"] == "cancelled"
        assert cur2["run_id"] == rid
    finally:
        bw._CURRENT_JOB.key = ""
        bw._CURRENT_JOB.task_id = ""
        bw._CURRENT_JOB.run_id = ""


def test_worker_queued_cancel_still_immediate_with_new_run_id():
    tid = "v606-queued-cancel"
    rid = ts.new_run_id()
    job = _job(tid, task_id=tid, run_id=rid)
    ts.update_task(tid, source="auto", kind="page", url=job["url"], status="queued", run_id=rid)
    with bw._CTL_LOCK:
        bw._JOB_SPECS[tid] = dict(job)
        bw._TASK_ID_BY_JOBKEY[tid] = tid
        bw._RUN_ID_BY_JOBKEY[tid] = rid
    bw._handle_control_command({"action": "cancel", "task_id": tid, "id": "cmd-c2"}, {}, {})
    cur = ts.get_task(tid)
    assert cur["status"] == "cancelled" and cur["run_id"] != rid
    assert bw._JOB_CANCEL[tid].is_set()


def test_worker_start_queued_prioritizes_existing_job():
    tid = "v606-start-queued"
    rid = ts.new_run_id()
    job = _job(tid, task_id=tid, run_id=rid)
    ts.update_task(tid, source="auto", kind="page", url=job["url"], status="queued", run_id=rid)
    with bw._CTL_LOCK:
        bw._JOB_SPECS[tid] = dict(job)
        bw._TASK_ID_BY_JOBKEY[tid] = tid
        bw._RUN_ID_BY_JOBKEY[tid] = rid
    bw._MAIN_QUEUE.put(("sentinel", "other", "other", False))
    try:
        bw._handle_control_command({"action": "start", "task_id": tid, "id": "cmd-s1"}, {}, {})
        cur = ts.get_task(tid)
        assert cur["status"] == "queued"
        assert "置顶" in (cur.get("detail") or "")
        first = bw._MAIN_QUEUE.get_nowait()
        assert first[1] == tid and first[2] == tid, "排队任务开始必须插到主队列队首"
        assert first[0].get("ts", 0) >= job.get("ts", 0)
        second = bw._MAIN_QUEUE.get_nowait()
        assert second[0] == "sentinel"
    finally:
        while True:
            try:
                bw._MAIN_QUEUE.get_nowait()
            except queue.Empty:
                break


def test_worker_remove_kills_cleans_memory_and_writes_tombstone():
    tid = "v606-remove"
    rid = ts.new_run_id()
    job = _job(tid, task_id=tid, run_id=rid)
    ts.update_task(tid, source="auto", kind="page", url=job["url"], status="failed", run_id=rid)
    jk = tid + "_old"
    with bw._CTL_LOCK:
        bw._JOB_SPECS[jk] = dict(job, key=jk)
        bw._HELD_JOBS[jk] = dict(job, key=jk)
        bw._DEFERRED_JOBS[jk] = dict(job, key=jk)
        bw._PAUSED_TASKS.add(jk)
        bw._TASK_ID_BY_JOBKEY[jk] = tid
        bw._RUN_ID_BY_JOBKEY[jk] = rid
    processed = {}
    bw._handle_control_command({"action": "remove", "task_id": tid, "id": "cmd-rm1"}, {}, processed)
    assert ts.get_task(tid) is None
    assert tid in ts.tombstone_times([tid])
    assert jk not in bw._JOB_SPECS and jk not in bw._HELD_JOBS and jk not in bw._DEFERRED_JOBS
    assert jk not in bw._PAUSED_TASKS and jk not in bw._TASK_ID_BY_JOBKEY
    assert bw._JOB_CANCEL[jk].is_set()
    assert processed.get(jk, {}).get("status") == "cancelled"
    assert bw._keys_for_task(tid) == {tid}


# ---------------------------------------------------------------------------
# UI 勾选列 / 合并行全任务 ID
# ---------------------------------------------------------------------------
class _FakeItem:
    def __init__(self, ncols=7):
        self.texts = {i: "" for i in range(ncols + 1)}
        self.tips = {}
        self.data_map = {}
        self.flags_val = dh.Qt.NoItemFlags
        self.check = 0
        self.fg = {}
        self.font_bold = {i: False for i in range(ncols + 1)}

    def text(self, i):
        return self.texts.get(i, "")

    def setText(self, i, v):
        self.texts[i] = v

    def setData(self, col, role, val):
        self.data_map[(col, role)] = val

    def data(self, col, role):
        return self.data_map.get((col, role))

    def flags(self):
        return self.flags_val

    def setFlags(self, v):
        self.flags_val = v

    def checkState(self, col):
        return self.check

    def setCheckState(self, col, st):
        self.check = st

    def toolTip(self, col):
        return self.tips.get(col, "")

    def setToolTip(self, col, v):
        self.tips[col] = v

    def setForeground(self, col, color):
        self.fg[col] = color

    def font(self, col):
        holder = self

        class _F:
            def bold(self):
                return holder.font_bold.get(col, False)

            def setBold(self, v):
                holder.font_bold[col] = bool(v)

        return _F()

    def setFont(self, col, f):
        self.font_bold[col] = bool(f.bold())


def test_apply_hub_item_view_maps_checkbox_and_shifted_columns():
    win = types.SimpleNamespace(_hub_checked_keys={"k1"})
    item = _FakeItem(7)
    view = ("12-30 10:00", "网页自动保存", "下载中", "42%", "抖音", "标题A", "10 MB", "active", "提示")
    dh.MainWindow._apply_hub_item_view(win, item, "k1", view)
    assert item.text(1) == "12-30 10:00"
    assert item.text(3) == "下载中"
    assert item.text(6) == "标题A"
    assert item.text(7) == "10 MB"
    assert item.toolTip(6) == "提示"
    assert item.checkState(0) == dh.Qt.Checked
    assert item.flags_val & dh.Qt.ItemIsUserCheckable
    assert 3 in item.fg and 3 in item.font_bold
    # 未勾选行取消选中状态且不被误标
    win2 = types.SimpleNamespace(_hub_checked_keys=set())
    item2 = _FakeItem(7)
    item2.check = dh.Qt.Checked
    dh.MainWindow._apply_hub_item_view(win2, item2, "k2", view)
    assert item2.checkState(0) == dh.Qt.Unchecked


def test_hub_checked_rows_expand_all_merged_tasks_and_removable_full():
    saved = {"id": "t-saved", "status": "saved"}
    failed = {"id": "t-failed", "status": "failed"}
    row = {"key": "k1", "task_id": "t-saved", "task_ids": ["t-saved", "t-failed"],
           "status": "saved", "has_task": True, "history_key": "", "history_keys": []}
    win = types.SimpleNamespace(
        _hub_all_rows=[row], _hub_rows={"k1": row}, _hub_task_rows={"t-saved": saved, "t-failed": failed},
        _hub_checked_keys={"k1"},
        _hub_selected_rows=lambda: [],
    )
    _bind(win, "_hub_action_rows", "_hub_action_targets", "_selected_task_objs",
          "_hub_selected_task_row_map", "_hub_row_removable_full")
    win._hub_row_removable = dh.MainWindow._hub_row_removable
    assert [r["key"] for r in win._hub_action_targets()] == ["k1"]
    assert [t["id"] for t in win._selected_task_objs()] == ["t-saved", "t-failed"]
    assert set(win._hub_selected_task_row_map().keys()) == {"t-saved", "t-failed"}
    assert win._hub_row_removable_full(row) is True
    failed["status"] = "downloading"
    assert win._hub_row_removable_full(row) is True


def test_remove_sends_worker_remove_for_all_worker_task_ids(monkeypatch):
    t1 = {"id": "t-rm-w", "status": "cancelled", "source": "auto", "kind": "page"}
    t2 = {"id": "t-rm-l", "status": "cancelled", "source": "link", "kind": "link"}
    row = {"key": "kr", "task_id": "t-rm-w", "task_ids": ["t-rm-w", "t-rm-l"],
           "status": "cancelled", "has_task": True, "file": ""}
    sent, deleted = [], []

    def _send(action, tid):
        sent.append((action, tid))
        return "cmd-" + tid

    win = types.SimpleNamespace(
        _hub_all_rows=[row], _hub_rows={"kr": row},
        _hub_task_rows={"t-rm-w": t1, "t-rm-l": t2},
        _hub_checked_keys={"kr"}, _hub_selected_rows=lambda: [row],
        cfg={"language": "zh", "task_center": True}, messages=[],
        _task_store_enabled=lambda: True,
        _task_upsert_safe=lambda *a, **k: True,
    )
    _bind(win, "_hub_action_rows", "_hub_action_targets", "_hub_row_removable_full",
          "_hub_selected_task_row_map", "_task_queue_backend", "_hub_send_worker_remove",
          "remove_selected_hub_rows", "_hub_update_checked_label")
    win._hub_row_removable = dh.MainWindow._hub_row_removable
    win.refresh_downloads = lambda **kw: None
    win.set_msg = lambda msg, ok=True: win.messages.append((msg, ok))
    win._link_task_state = lambda tid: ("", None)
    monkeypatch.setattr(dh, "_task_store", ts)
    monkeypatch.setattr(dh.QMessageBox, "question", staticmethod(lambda *a, **k: dh.QMessageBox.Yes))
    monkeypatch.setattr(dh.QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(ts, "send_command", _send)
    monkeypatch.setattr(ts, "delete_tasks", lambda ids: deleted.extend(ids) or True)
    monkeypatch.setattr(dh._hub, "hub_mark_files_suppressed", lambda *a, **k: None)
    win.remove_selected_hub_rows()
    assert sent == [("remove", "t-rm-w")], "链接任务不发给 worker，worker 合并任务必须发 remove"
    assert set(deleted) == {"t-rm-w", "t-rm-l"}
    assert "kr" not in win._hub_checked_keys


# ---------------------------------------------------------------------------
# 开始所选 / 暂挂所选 / 链接暂停恢复
# ---------------------------------------------------------------------------
def _make_ui_win(**attrs):
    win = types.SimpleNamespace(
        _link_queue=[], _link_paused={}, _link_active=None,
        dl_running=False, dl_cancel=None, dl_proc_holder={},
        _closing=False, busy=False,
        cfg={"language": "zh", "task_center": True, "browser_capture": True},
        _hub_task_rows={}, _hub_worker_pending={}, _hub_worker_actions_after_recover=[],
        _hub_all_rows=[], _hub_rows={}, _hub_checked_keys=set(),
        _worker_missing_since=0.0, _worker_recover_last=0.0,
        _worker_recover_inflight=False, _worker_recover_notice=False,
        feedback=[], banners=[], messages=[], refresh_calls=[], watched=[], watched_pauses=[],
        _link_known_keys=lambda: set(), _link_known_urls=lambda: [],
        _link_task_media_item=lambda _t: None,
        _sync_persist_queue=lambda *a, **k: None,
        _update_link_queue_ui=lambda: None,
        _link_pump=lambda: None,
        _task_store_enabled=lambda: True,
        _task_upsert_safe=lambda tid, **fields: ts.update_task(tid, **fields),
        _hub_worker_snapshot=lambda: (True, True),
        _hub_worker_expected=lambda: True,
        _hub_request_worker_recovery=lambda: False,
        _hub_task_is_live=lambda _t: False,
        _hub_pick_url=lambda r: (r or {}).get("url") or (r or {}).get("page_url") or "",
        _hub_queue_paused=lambda: False,
        _hub_queue_paused_detail=lambda default="": default,
        _hub_watch_worker_pause=lambda tid, row, timeout=10.0: win.watched_pauses.append(tid),
        _hub_watch_worker_cancel=lambda tid, row, timeout=8.0: win.watched.append(tid),
    )
    _bind(win, "_hub_action_rows", "_hub_action_targets", "_selected_task_objs",
          "_hub_selected_task_row_map", "_hub_row_removable", "_hub_row_removable_full",
          "_task_queue_backend", "_link_task_state", "_pause_link_task", "_resume_link_task",
          "_hub_move_active_link_to_paused", "pause_selected_tasks", "start_selected_tasks",
          "resume_selected_tasks", "cancel_selected_tasks")
    win._hub_set_action_feedback = lambda text, group, task=None, row=None, url="", detail="", ttl=None: (
        win.feedback.append((text, group, detail)) or True)
    win._hub_mark_task_action_result = lambda task, row, ok, label, detail="": None
    win.set_msg = lambda msg, ok=True: win.messages.append((msg, ok))
    win.refresh_downloads = lambda **kw: win.refresh_calls.append(kw)
    for k, v in attrs.items():
        setattr(win, k, v)
    return win


def test_start_selected_handles_queued_and_paused_for_worker_and_link():
    ts.update_task("s-wq", source="auto", kind="page", url="https://e.com/1", status="queued", run_id=ts.new_run_id())
    ts.update_task("s-wp", source="auto", kind="page", url="https://e.com/2", status="paused", run_id=ts.new_run_id())
    ts.update_task("s-lq", source="link", kind="link", url="https://e.com/3", status="queued", run_id=ts.new_run_id())
    ts.update_task("s-lp", source="link", kind="link", url="https://e.com/4", status="paused", run_id=ts.new_run_id())
    tasks = {t: ts.get_task(t) for t in ("s-wq", "s-wp", "s-lq", "s-lp")}
    rows = [{"key": t, "task_id": t, "task_ids": [t], "status": tasks[t]["status"],
             "has_task": True, "url": tasks[t]["url"]} for t in tasks]
    win = _make_ui_win(_hub_task_rows=tasks, _hub_all_rows=rows,
                       _hub_rows={r["key"]: r for r in rows},
                       _hub_checked_keys={r["key"] for r in rows})
    worker_calls, link_calls = [], []
    win._hub_send_worker_action = lambda task, row, action, label, **kw: (
        worker_calls.append((task["id"], action)) or ("sent", "ok"))
    win._hub_requeue_link_task = lambda task, row=None, front=False: (
        link_calls.append((task["id"], bool(front))) or True)
    win.start_selected_tasks()
    assert sorted(worker_calls) == [("s-wp", "resume_task"), ("s-wq", "start")]
    assert sorted(link_calls) == [("s-lp", True), ("s-lq", True)]


def test_pause_selected_allows_worker_active_task_and_does_not_fake_paused():
    tid = "p-active"
    ts.update_task(tid, source="auto", kind="page", url="https://e.com/p", status="downloading",
                   run_id=ts.new_run_id())
    task = ts.get_task(tid)
    row = {"key": tid, "task_id": tid, "task_ids": [tid], "status": "downloading", "has_task": True}
    win = _make_ui_win(
        _hub_task_rows={tid: task}, _hub_all_rows=[row], _hub_rows={tid: row},
        _hub_checked_keys={tid},
    )
    win._hub_selected_rows = lambda: [row]
    win._hub_send_worker_action = lambda *a, **k: ("sent", "ok")
    win.pause_selected_tasks()
    assert ts.get_task(tid)["status"] == "downloading"
    assert win.watched_pauses == [tid]
    cmds = [c for c in ts.read_commands(0)[1] if c.get("task_id") == tid]
    assert cmds and cmds[-1]["action"] == "pause_task"


def test_pause_selected_link_active_sets_pause_intent_and_watch():
    tid = "lp-active"
    rid = ts.new_run_id()
    ts.update_task(tid, source="link", kind="link", url="https://e.com/v.mp4", status="downloading", run_id=rid)
    task = ts.get_task(tid)
    act = {"task_id": tid, "run_id": rid, "url": "https://e.com/v.mp4", "cancel": threading.Event(), "proc_holder": {}}
    win = _make_ui_win(
        _link_active=act, dl_running=True, dl_cancel=threading.Event(),
        _hub_task_rows={tid: task}, _hub_all_rows=[{"key": tid, "task_id": tid, "task_ids": [tid],
                                                     "status": "downloading", "has_task": True}],
    )
    win._hub_rows = {tid: win._hub_all_rows[0]}
    win._hub_checked_keys = {tid}
    win._hub_selected_rows = lambda: win._hub_all_rows
    win.pause_selected_tasks()
    assert act.get("_pause_intent") is True
    assert win.dl_cancel.is_set()
    assert ts.get_task(tid)["status"] == "downloading"
    assert "正在暂停" in ts.get_task(tid)["detail"]
    assert win.watched_pauses == [tid]
    # 完成“进程停止”回调后：转入暂挂、状态 paused、保留上下文
    pit = win._hub_move_active_link_to_paused(act, tid)
    assert ts.get_task(tid)["status"] == "paused"
    assert tid in win._link_paused and pit["url"] == "https://e.com/v.mp4"
    assert not win._link_paused[tid]["cancel"].is_set()


def test_resume_link_task_front_puts_paused_item_at_head():
    win = _make_ui_win()
    item = {"task_id": "lp1", "url": "https://e.com/a.mp4", "run_id": "r1",
            "cancel": threading.Event(), "proc_holder": {"proc": object()}}
    win._link_paused["lp1"] = item
    win._link_queue.append({"task_id": "q2", "url": "https://e.com/b.mp4"})
    assert win._resume_link_task("lp1", front=True) is True
    assert [it["task_id"] for it in win._link_queue] == ["lp1", "q2"]
    assert win._link_queue[0]["proc_holder"] == {}
    assert not win._link_queue[0]["cancel"].is_set()
    assert ts.get_task("lp1")["status"] == "queued"
    assert "置顶" in (ts.get_task("lp1").get("detail") or "")


def test_v606_static_checkbox_column_and_panel_layout():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "douyin_helper.py")
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
    lines = src.splitlines()
    methods = {n.name: "\n".join(lines[n.lineno - 1:n.end_lineno])
               for n in cls.body if isinstance(n, ast.FunctionDef)}
    b = methods["_build_downloads"]
    assert "setColumnCount(8)" in b
    assert "勾选" in b and "选择" in b
    assert "itemChanged.connect(self._on_hub_item_changed)" in b
    assert "sectionClicked.connect(self._on_hub_header_clicked)" in b
    assert "_hub_checked_keys = set()" in b
    assert "lbl_hub_checked" in b
    assert "_hub_action_rows" in methods and "_on_hub_item_changed" in methods
