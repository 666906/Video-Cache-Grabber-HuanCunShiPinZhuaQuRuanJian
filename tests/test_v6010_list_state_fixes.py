# -*- coding: utf-8 -*-
"""v6.0.11 列表状态/移除/清空/暂挂真实语义回归：
- 启动时复选框角色必须写入（否则 Qt 不绘制复选框）
- 链接媒体行默认“未开始”，仅入队/运行时显示排队中/下载中/暂挂/完成
- 活动/排队/暂挂任务可移除且真正停止、清持久化队列、写 tombstone 防复活
- 清空记录停止并移除所有活动/排队/暂挂任务（含 worker clear_all）
- worker 暂挂真正冻结子进程，继续后恢复产出
- 迟到事件/worker browser-queued 不能复活已删除任务
"""
import os
import queue
import subprocess
import sys
import threading
import time
import types
import shutil

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTreeWidgetItem

import automation as auto
import browser_worker as bw
import douyin_helper as dh
import task_store as ts


@pytest.fixture(autouse=True)
def _fresh(tmp_path, monkeypatch):
    root = str(tmp_path / "tasks")
    ts.set_root(root)
    monkeypatch.setattr(bw, "_task_store", ts)
    with bw._CTL_LOCK:
        bw._JOB_CANCEL.clear(); bw._JOB_CANCEL_RID.clear()
        bw._ACTIVE_PROCS.clear(); bw._SUSPENDED_PROCS.clear()
        bw._ACTIVE_NORMAL["key"] = ""; bw._ACTIVE_NORMAL["task_id"] = ""
        bw._PAUSED_TASKS.clear(); bw._APPROVED_KEYS.clear()
        bw._DEFERRED_JOBS.clear(); bw._HELD_JOBS.clear(); bw._JOB_SPECS.clear()
        bw._TASK_ID_BY_JOBKEY.clear(); bw._RUN_ID_BY_JOBKEY.clear()
        bw._PAUSED_RUN_BY_KEY.clear(); bw._COLLIDED_JOBS.clear()
        with bw._LIVE_LOCK:
            bw._LIVE_ACTIVE.clear(); bw._LIVE_CLASSIFY_PENDING.clear(); bw._LIVE_FP_KEYS.clear()
        with bw._PAUSE_LOCK:
            for ev in list(bw._PAUSE_EVENTS.values()):
                ev.clear()
            bw._PAUSE_EVENTS.clear()
    while True:
        try:
            bw._MAIN_QUEUE.get_nowait()
        except queue.Empty:
            break
        except Exception:
            break
    old_obj = bw._CURRENT_JOB
    bw._CURRENT_JOB = threading.local()
    yield
    bw._CURRENT_JOB = old_obj
    with bw._PROCS_LOCK:
        procs = [p for s in bw._ACTIVE_PROCS.values() for p in s]
    for p in procs:
        try:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=3)
        except Exception:
            pass
    shutil.rmtree(root, ignore_errors=True)


def _bind(win, *names):
    for n in names:
        setattr(win, n, types.MethodType(getattr(dh.MainWindow, n), win))
    return win


class _Btn:
    def __init__(self):
        self.enabled = True; self.tooltip = ""; self.text = ""
    def setEnabled(self, v): self.enabled = bool(v)
    def setToolTip(self, v): self.tooltip = str(v)
    def setText(self, v): self.text = str(v)


def _task(tid, status="downloading", source="link", kind="link", **kw):
    base = dict(source=source, kind=kind, status=status, url="https://example.com/page",
                title="T-" + tid, media_sel="", updated=time.time())
    base.update(kw)
    ok = ts.update_task(tid, **base)
    assert ok, ts.get_last_reject()
    return ts.get_task(tid)


# ----------------------------------------------------------------------
# 1. 启动即绘制复选框：CheckStateRole 必须有显式值
# ----------------------------------------------------------------------
def test_startup_checkbox_role_is_explicitly_written():
    win = types.SimpleNamespace(_hub_checked_keys=set())
    item = QTreeWidgetItem([""] * 9)
    assert item.data(0, Qt.CheckStateRole) is None  # Qt 默认不绘制复选框的根因
    dh.MainWindow._apply_hub_item_view(win, item, "k1", [""] * 9)
    assert item.data(0, Qt.CheckStateRole) is not None
    assert item.checkState(0) == Qt.Unchecked
    win._hub_checked_keys = {"k2"}
    item2 = QTreeWidgetItem([""] * 9)
    dh.MainWindow._apply_hub_item_view(win, item2, "k2", [""] * 9)
    assert item2.checkState(0) == Qt.Checked


# ----------------------------------------------------------------------
# 2. 媒体列表状态：默认未开始；入队/运行/暂挂/完成语义
# ----------------------------------------------------------------------
def _status_win():
    lst = {"video": [{"url": "https://cdn.example/a.mp4", "title": "A"}]}
    win = types.SimpleNamespace(
        _link_lists_page_url="https://example.com/page", _link_lists=lst,
        _link_active=None, _link_queue=[], _link_paused={}, dl_pct=0.0,
        _task_store_enabled=lambda: True)
    return _bind(win, "_link_item_media", "_link_task_media_item", "_link_media_status_snapshot",
                 "_link_media_status_display")


def _media_item(idx=0):
    letter = "abcd"[idx % 4]
    return {"list_key": "video", "index": idx, "url": "https://cdn.example/%s.mp4" % letter,
            "label": "视频%d" % (idx + 1), "title": "A"}


def test_link_media_status_default_not_started_and_runtime_transitions():
    win = _status_win()
    assert dh.MainWindow._link_media_status_snapshot(win) == {}
    label, color, prog = win._link_media_status_display("not_started", 0)
    assert label == "未开始" and prog == "-"

    page = "https://example.com/page"
    qit = {"url": page, "task_id": "t-q", "media_item": _media_item()}
    win._link_queue = [qit]
    assert win._link_media_status_snapshot() == {("video", 0): ("queued", 0)}
    assert win._link_media_status_display("queued", 0)[0] == "排队中"

    act = {"url": page, "task_id": "t-a", "media_item": _media_item()}
    win._link_active = act; win._link_queue = []; win.dl_pct = 37.6
    assert win._link_media_status_snapshot() == {("video", 0): ("downloading", 38)}
    assert win._link_media_status_display("downloading", 38) == ("下载中", "#2563eb", "38%")

    win._link_active = None; win._link_paused = {"t-p": {"url": page, "task_id": "t-p",
                                                        "media_item": _media_item(), "progress": 55}}
    assert win._link_media_status_snapshot() == {("video", 0): ("paused", 55)}

    # 任务库已完成时显示已完成 100%
    win._link_paused = {}
    _task("t-done", status="saved", source="link", kind="link", page_url=page,
          media_sel=dh.json.dumps(_media_item(), ensure_ascii=False), progress=100)
    assert win._link_media_status_snapshot() == {("video", 0): ("saved", 100)}
    assert win._link_media_status_display("saved", 100) == ("已完成", "#00a870", "100%")


# ----------------------------------------------------------------------
# 3. 链接任务移除：活动/排队/暂挂 + 持久化队列 + 剪贴板抑制
# ----------------------------------------------------------------------
def _link_win():
    page = "https://example.com/page"
    ck1 = threading.Event(); ck2 = threading.Event(); ck3 = threading.Event(); dck = threading.Event()
    act = {"url": page, "task_id": "t-a", "media_item": _media_item(0), "cancel": ck1,
           "proc_holder": {}}
    q1 = {"url": page, "task_id": "t-b", "media_item": _media_item(1), "cancel": ck2}
    q2 = {"url": page, "task_id": "t-z", "media_item": _media_item(2), "cancel": threading.Event()}
    p1 = {"url": page, "task_id": "t-p", "media_item": _media_item(3), "cancel": ck3}
    win = types.SimpleNamespace(
        _link_lists_page_url=page, _link_lists={"video": [
            {"url": "https://cdn.example/a.mp4"}, {"url": "https://cdn.example/b.mp4"},
            {"url": "https://cdn.example/c.mp4"}, {"url": "https://cdn.example/d.mp4"},
        ]},
        _link_active=act, _link_queue=[q1, q2], _link_paused={"t-p": p1},
        dl_cancel=dck, dl_proc_holder={"proc": None},
        _remove_intent=False, _pause_intent=False, _cancel_intent=False,
        clip_handled={page}, _task_store_enabled=lambda: True,
        _synced=[], _link_ui=0, _status_ui=0,
        _sync_persist_queue=lambda remove_url=None, remove_key=None: win._synced.append(
            ("url", remove_url) if remove_url else ("key", remove_key)),
        _update_link_queue_ui=lambda: setattr(win, "_link_ui", win._link_ui + 1),
        _refresh_link_media_statuses=lambda: setattr(win, "_status_ui", win._status_ui + 1),
    )
    return _bind(win, "_link_item_media", "_link_queue_key", "_link_task_state",
                 "_clip_forget_url", "_mark_link_item_removed", "_remove_link_tasks")


def test_remove_link_tasks_stops_active_queue_paused_and_persisted(monkeypatch):
    win = _link_win()
    act = win._link_active; q1 = win._link_queue[0]; p1 = win._link_paused["t-p"]
    saved = []
    monkeypatch.setattr(auto, "save_queue", lambda q: saved.append(list(q)))
    n = win._remove_link_tasks({"t-a", "t-b", "t-p"})
    assert n == 3
    assert act["_remove_intent"] is True and act["cancel"].is_set()
    assert win.dl_cancel.is_set()
    assert q1["_remove_intent"] is True and q1["cancel"].is_set()
    assert p1["_remove_intent"] is True and p1["cancel"].is_set()
    assert [x["task_id"] for x in win._link_queue] == ["t-z"]
    assert win._link_paused == {}
    assert "https://example.com/page" not in win.clip_handled  # 剪贴板链接抑制被解除，可再次复制重试
    keys = [k for tag, k in win._synced if tag == "key"]
    assert set(keys) >= {"https://example.com/page#media:video:0:https://cdn.example/a.mp4",
                         "https://example.com/page#media:video:1:https://cdn.example/b.mp4"}
    assert saved == []  # 未 include_untracked 时不能把未选中的队列项一起清掉
    assert win._link_ui >= 1 and win._status_ui >= 1


def test_remove_link_tasks_include_untracked_clears_persisted_queue(monkeypatch):
    win = _link_win()
    saved = []
    monkeypatch.setattr(auto, "save_queue", lambda q: saved.append(list(q)))
    n = win._remove_link_tasks(set(), include_untracked=True)
    assert n == 4
    assert win._link_queue == [] and win._link_paused == {}
    assert win._link_active["_remove_intent"] is True
    assert saved == [[]]  # 持久化 auto 队列真的写空


# ----------------------------------------------------------------------
# 4. 清空记录：停止并移除活动 worker + 活动/排队/暂挂链接任务，tombstone 防复活
# ----------------------------------------------------------------------
def _clear_win(monkeypatch):
    page = "https://example.com/page"
    t_w = _task("t-w", status="downloading", source="auto", kind="page", page_url="https://x.com/v")
    t_l = _task("t-l", status="downloading", source="link", kind="link", page_url=page,
                media_sel=dh.json.dumps(_media_item(0), ensure_ascii=False))
    t_q = _task("t-q", status="queued", source="link", kind="link", page_url=page,
                media_sel=dh.json.dumps(_media_item(1), ensure_ascii=False))
    t_p = _task("t-p", status="paused", source="link", kind="link", page_url=page,
                media_sel=dh.json.dumps(_media_item(2), ensure_ascii=False))
    ck = threading.Event()
    act = {"url": page, "task_id": "t-l", "media_item": _media_item(0), "cancel": ck,
           "proc_holder": {}}
    q1 = {"url": page, "task_id": "t-q", "media_item": _media_item(1)}
    p1 = {"url": page, "task_id": "t-p", "media_item": _media_item(2)}
    rows = []
    for t in (t_w, t_l, t_q, t_p):
        rows.append({"key": "k-" + t["id"], "task_id": t["id"], "task_ids": [t["id"]],
                     "status": t["status"], "has_task": True, "has_record": True,
                     "title": t["title"], "file": "", "ts": time.time()})
    msgs, sent, cleared, refreshed, saved = [], [], [], [], []
    monkeypatch.setattr(ts, "send_command",
                        lambda action, tid="", **kw: sent.append((action, tid)) or {"id": "c-" + action})
    monkeypatch.setattr(auto, "save_queue", lambda q: saved.append(list(q)))
    monkeypatch.setattr(dh.core, "clear_download_history", lambda: cleared.append(True) or True)
    win = types.SimpleNamespace(
        cfg={"language": "zh", "task_center": True, "capture_history": True},
        _hub_all_rows=rows, _hub_task_rows={t["id"]: t for t in (t_w, t_l, t_q, t_p)},
        _hub_worker_pending={"t-w": True}, _hub_checked_keys={"k-t-l"},
        _hub_action_feedback={"x": 1},
        _link_active=act, _link_queue=[q1], _link_paused={"t-p": p1},
        _link_lists_page_url=page,
        _link_lists={"video": [{"url": "https://cdn.example/a.mp4"}, {"url": "https://cdn.example/b.mp4"},
                               {"url": "https://cdn.example/c.mp4"}]},
        dl_cancel=threading.Event(), dl_proc_holder={"proc": None},
        _clip_recent=[], _task_store_enabled=lambda: True,
        hub_mark_files_cleared=lambda *a, **k: None, mark_cleared=lambda: None,
        refresh_downloads=lambda *a, **k: refreshed.append(True),
        set_msg=lambda *a, **k: msgs.append(a),
        _sync_persist_queue=lambda remove_url=None, remove_key=None: None,
        _update_link_queue_ui=lambda: None, _refresh_link_media_statuses=lambda: None,
        _hub_sync_clear_button=lambda *a, **k: None, _hub_sync_remove_button=lambda *a, **k: None,
        _hub_update_checked_label=lambda *a, **k: None, _render_hub=lambda: None,
        _update_hub_action_bar=lambda: None,
        _hub_requeue_link_task=lambda *a, **k: False,
        _hub_send_worker_action=lambda *a, **k: ("sent", "ok"),
        _topic_sub=None, _topic_connected=False,
    )
    _bind(win, "_hub_clearable_counts", "_task_upsert_safe",
          "_link_item_media", "_link_task_media_item", "_link_queue_key",
          "_link_task_state", "_task_queue_backend", "_clip_forget_url",
          "_mark_link_item_removed", "_remove_link_tasks", "_hard_remove_task_ids",
          "_hub_send_worker_remove", "_link_media_status_snapshot",
          "_refresh_link_media_statuses", "clear_hub_records")
    monkeypatch.setattr(dh.QMessageBox, "question", lambda *a, **k: dh.QMessageBox.Yes)
    monkeypatch.setattr(dh.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(dh.QMessageBox, "warning", lambda *a, **k: None)
    return win, (t_w, t_l, t_q, t_p), act, q1, p1, sent, cleared, refreshed, saved, msgs


def test_clear_hub_records_stops_and_removes_active_tasks_no_ghosts(monkeypatch):
    win, tasks, act, q1, p1, sent, cleared, refreshed, saved, msgs = _clear_win(monkeypatch)
    win.clear_hub_records()
    assert ("clear_all", "*") in sent
    assert ("remove", "t-w") in sent
    assert ("remove", "t-l") not in sent  # 链接任务由 GUI 链接队列自己停，不发给 worker
    assert act["_remove_intent"] is True and act["cancel"].is_set()
    assert q1["_remove_intent"] is True
    assert p1["_remove_intent"] is True
    assert win._link_queue == [] and win._link_paused == {}
    assert saved == [[]]
    assert refreshed and cleared
    for t in tasks:
        assert ts.get_task(t["id"]) is None
        # GUI 迟到回调 + worker browser-queued 都不能复活
        assert win._task_upsert_safe(t["id"], status="downloading", ts=time.time() + 5) is False
        res = ts.update_task(t["id"], source="link", status="downloading", allow_resurrect=False,
                             ts=time.time() + 6, run_id="late-run")
        rej = ts.get_last_reject() or {}
        reason = rej.get("reason") if isinstance(rej, dict) else rej
        assert not res and reason in ("tombstoned", "stale")
    # worker 迟到 browser-queued 事件也不能复活
    bw._TASK_ID_BY_JOBKEY["late-key"] = tasks[0]["id"]
    bw._task_sync_from_event("browser-queued", {
        "key": "late-key", "task_id": tasks[0]["id"], "kind": "page", "url": "https://x.com/v",
        "title": "late", "run_id": "r-late", "ts": time.time() + 10})
    assert ts.get_task(tasks[0]["id"]) is None
    assert msgs  # 成功提示存在


# ----------------------------------------------------------------------
# 5. worker 暂挂：真实冻结子进程，继续后恢复产出；clear_all 清理所有任务
# ----------------------------------------------------------------------
def _spawn_writer(path):
    code = (
        "import sys,time\n"
        "f=open(sys.argv[1],'a',buffering=1)\n"
        "while True:\n"
        "    f.write('x'); f.flush(); time.sleep(0.05)\n"
    )
    return subprocess.Popen([sys.executable, "-u", "-c", code, path],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_worker_pause_really_suspends_child_and_resume_continues(tmp_path):
    path = str(tmp_path / "grow.txt")
    tid = "t-susp"
    _task(tid, status="downloading", source="auto", kind="page",
          run_id="r-susp", result_path=path)
    key = "job-susp"
    with bw._CTL_LOCK:
        bw._JOB_SPECS[key] = {"key": key, "task_id": tid, "run_id": "r-susp", "kind": "page",
                              "url": "https://x.com/v"}
        bw._TASK_ID_BY_JOBKEY[key] = tid
        bw._RUN_ID_BY_JOBKEY[key] = "r-susp"
        bw._ACTIVE_NORMAL.update(key=key, task_id=tid)
    proc = _spawn_writer(path)
    with bw._PROCS_LOCK:
        bw._ACTIVE_PROCS[key] = {proc}
    try:
        for _ in range(100):
            if os.path.exists(path) and os.path.getsize(path) >= 3:
                break
            time.sleep(0.05)
        assert os.path.getsize(path) >= 3
        proc2 = bw._handle_control_command({"action": "pause_task", "task_id": tid, "id": "c-p1"}, {}, {})
        assert proc2 is None
        assert (ts.get_task(tid) or {}).get("status") == "paused"
        # 等待挂起落定后再量两次文件大小，必须完全停止增长
        time.sleep(0.25)
        s1 = os.path.getsize(path)
        time.sleep(0.6)
        s2 = os.path.getsize(path)
        assert s2 == s1, "暂停后子进程仍在写文件（假暂停）: %s -> %s" % (s1, s2)
        bw._handle_control_command({"action": "resume_task", "task_id": tid, "id": "c-p2"}, {}, {})
        deadline = time.time() + 5
        s3 = s1
        while time.time() < deadline and s3 <= s2:
            time.sleep(0.1)
            s3 = os.path.getsize(path)
        assert s3 > s2, "继续后子进程没有恢复产出"
        assert (ts.get_task(tid) or {}).get("status") in ("queued", "downloading")
    finally:
        try:
            bw._handle_control_command({"action": "remove", "task_id": tid, "id": "c-p3"}, {}, {})
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.kill(); proc.wait(timeout=3)
        except Exception:
            pass


def test_worker_clear_all_command_stops_all_and_tombstones(tmp_path):
    path = str(tmp_path / "grow2.txt")
    _task("t-c1", status="downloading", source="auto", kind="page", run_id="r-c1")
    _task("t-c2", status="paused", source="auto", kind="page", run_id="r-c2")
    _task("t-c3", status="queued", source="auto", kind="page", run_id="r-c3")
    key = "job-c1"
    proc = _spawn_writer(path)
    with bw._CTL_LOCK:
        bw._JOB_SPECS[key] = {"key": key, "task_id": "t-c1", "run_id": "r-c1", "kind": "page",
                              "url": "https://x.com/v"}
        bw._JOB_SPECS["job-c2"] = {"key": "job-c2", "task_id": "t-c2", "run_id": "r-c2", "kind": "page",
                                   "url": "https://x.com/v2"}
        bw._DEFERRED_JOBS["job-c2"] = bw._JOB_SPECS["job-c2"]
        bw._HELD_JOBS["job-c3"] = {"key": "job-c3", "task_id": "t-c3", "kind": "page",
                                   "url": "https://x.com/v3"}
        bw._TASK_ID_BY_JOBKEY.update({"job-c1": "t-c1", "job-c2": "t-c2", "job-c3": "t-c3"})
        bw._ACTIVE_NORMAL.update(key=key, task_id="t-c1")
        bw._PAUSED_TASKS.add("job-c2")
        bw._set_pause_key("job-c2", True)
    with bw._PROCS_LOCK:
        bw._ACTIVE_PROCS[key] = {proc}
    try:
        for _ in range(100):
            if os.path.exists(path):
                break
            time.sleep(0.05)
        processed = {}
        bw._handle_control_command({"action": "clear_all", "task_id": "*", "id": "c-clear"}, {}, processed)
        assert bw._JOB_SPECS == {} and bw._HELD_JOBS == {} and bw._DEFERRED_JOBS == {}
        assert bw._ACTIVE_NORMAL["key"] == "" and bw._ACTIVE_NORMAL["task_id"] == ""
        assert bw._PAUSED_TASKS == set()
        with bw._PROCS_LOCK:
            assert bw._ACTIVE_PROCS == {}
        # 子进程必须已经退出，文件不再增长
        deadline = time.time() + 3
        while time.time() < deadline and proc.poll() is None:
            time.sleep(0.05)
        assert proc.poll() is not None
        s1 = os.path.getsize(path); time.sleep(0.3); s2 = os.path.getsize(path)
        assert s2 == s1
        for tid in ("t-c1", "t-c2", "t-c3"):
            assert ts.get_task(tid) is None
            assert not ts.update_task(tid, source="auto", status="queued", allow_resurrect=False,
                                      ts=time.time() + 5, run_id="late")
        assert any(isinstance(v, dict) and v.get("status") == "cancelled" for v in processed.values())
    finally:
        if proc.poll() is None:
            proc.kill(); proc.wait(timeout=3)


# ----------------------------------------------------------------------
# 6. 链接 dl_done 对移除标记的任务直接退出：不写库、不弹失败反馈
# ----------------------------------------------------------------------
def test_link_dl_done_after_remove_does_not_resurrect_or_feedback(tmp_path):
    page = "https://example.com/page"
    act = {"url": page, "task_id": "t-gone", "media_item": _media_item(0),
           "_remove_intent": True, "cancel": threading.Event(), "proc_holder": {}}
    feedback, pumped = [], []
    btn = _Btn(); btn_cancel = _Btn()
    win = types.SimpleNamespace(
        _link_active=act, dl_job=77, dl_running=True, dl_pct=30.0,
        btn_dl=btn, btn_dl_cancel=btn_cancel, busy=False, _closing=False,
        _link_queue=[], _link_paused={}, _pause_intent=False,
        _link_lists_page_url=page, _link_lists={"video": [{"url": "https://cdn.example/a.mp4"}]},
        _task_store_enabled=lambda: True,
        _update_link_queue_ui=lambda: setattr(win, "_ui", 1),
        _refresh_link_media_statuses=lambda: setattr(win, "_st", 1),
        _link_pump=lambda: pumped.append(True),
        _link_feedback=lambda *a, **k: feedback.append((a, k)),
        _set_link_url_msg=lambda *a, **k: None,
        _update_link_status=lambda *a, **k: None,
        _task_upsert_safe=lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应写库")),
    )
    _bind(win, "_link_item_media", "_link_task_media_item", "_link_queue_key",
          "on_ui_event")
    win.on_ui_event("dl_done", (77, False, "已取消", ""))
    assert win._link_active is None
    assert win.dl_running is False
    assert feedback == []
    assert pumped == [True]
    assert ts.get_task("t-gone") is None


# ----------------------------------------------------------------------
# 7. 清空水位：延迟执行的 clear_all 不能误杀清空后新建的任务；主循环回放旧行跳过
# ----------------------------------------------------------------------
def test_clear_all_cutoff_preserves_new_task_and_sets_replay_watermark():
    _task("t-old", status="downloading", source="auto", kind="page", ts=1000.0, run_id="r-old")
    _task("t-new", status="queued", source="auto", kind="page", ts=2000.0, run_id="r-new")
    old_job = {"key": "k-old", "task_id": "t-old", "ts": 1000.0, "run_id": "r-old", "kind": "page"}
    new_job = {"key": "k-new", "task_id": "t-new", "ts": 2000.0, "run_id": "r-new", "kind": "page"}
    with bw._CTL_LOCK:
        bw._JOB_SPECS["k-old"] = old_job
        bw._JOB_SPECS["k-new"] = new_job
        bw._TASK_ID_BY_JOBKEY.update({"k-old": "t-old", "k-new": "t-new"})
    bw._MAIN_QUEUE.put((old_job, "k-old", "t-old", False))
    bw._MAIN_QUEUE.put((new_job, "k-new", "t-new", False))
    state = {"processed": {}}
    processed = state["processed"]
    bw._handle_control_command({"action": "clear_all", "task_id": "*", "id": "c-cut", "ts": 1500.0},
                               state, processed)
    assert ts.get_task("t-old") is None and ts.is_tombstoned("t-old")
    assert ts.get_task("t-new") is not None and not ts.is_tombstoned("t-new")
    assert "k-old" not in bw._JOB_SPECS and "k-new" in bw._JOB_SPECS
    # 队列：旧项被丢弃，新项原样保留
    kept = []
    while True:
        try:
            kept.append(bw._MAIN_QUEUE.get_nowait())
        except queue.Empty:
            break
    assert [x[1] for x in kept] == ["k-new"], kept
    # 水位已写入 state，主循环回放旧 job 行会被拦截，新 job 行放行
    assert state.get("clear_cutoff") == 1500.0
    assert bw._job_before_clear_cutoff({"ts": 1000.0}, state) is True
    assert bw._job_before_clear_cutoff({"ts": 2000.0}, state) is False
    assert bw._job_before_clear_cutoff({"ts": 1500.0}, state) is True


def test_worker_updates_and_events_cannot_resurrect_tombstoned_tasks():
    _task("t-ghost", status="downloading", source="auto", kind="page", ts=100.0, run_id="r-g")
    assert ts.delete_tasks(["t-ghost"]) is True
    # worker 控制命令统一入口带 allow_resurrect=False；即使 restart=True 也不能绕过删除账本
    assert bw._update_task_existing("t-ghost", status="queued", run_id="r-late") is False
    assert ts.update_task("t-ghost", status="queued", restart=True, allow_resurrect=False,
                          run_id="r-late", ts=200.0) is False
    rej = ts.get_last_reject() or {}
    assert (rej.get("reason") if isinstance(rej, dict) else rej) == "tombstoned"
    assert ts.get_task("t-ghost") is None
    # worker 各类事件也全被拦截
    bw._TASK_ID_BY_JOBKEY["ghost-key"] = "t-ghost"
    for ev in ("browser-queued", "browser-start", "browser-progress", "browser-cancelled",
               "browser-saved", "browser-failed"):
        bw._task_sync_from_event(ev, {"key": "ghost-key", "task_id": "t-ghost", "kind": "page",
                                      "run_id": "r-late", "ts": 300.0, "percent": 50})
        assert ts.get_task("t-ghost") is None, ev
