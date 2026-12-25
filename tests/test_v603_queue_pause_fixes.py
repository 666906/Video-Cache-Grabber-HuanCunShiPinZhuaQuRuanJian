# -*- coding: utf-8 -*-
"""v6.0.3 保存队列暂停闸门回归：抖音客户端抓流插件/后台 worker/GUI 均不得绕过暂停。"""
import json
import os
import queue
import shutil
import tempfile
import time
import types

import pytest

import browser_worker as bw
import capture_addon as ca
import douyin_helper as dh
import task_store as ts


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    root = tempfile.mkdtemp(prefix="vcg_v603_tasks_")
    ts.set_root(root)
    qp = str(tmp_path / "queue_pause.json")
    monkeypatch.setattr(bw, "QUEUE_PAUSE_FILE", qp)
    monkeypatch.setattr(dh.core, "QUEUE_PAUSE_FILE", qp)
    monkeypatch.setattr(ca, "QUEUE_PAUSE_FILE", qp)
    monkeypatch.setattr(ca, "PENDING_FILE", str(tmp_path / "capture_pending.json"))
    monkeypatch.setattr(ca, "AUTOLOG", str(tmp_path / "auto_log.jsonl"))
    monkeypatch.setattr(ca, "SAVED", str(tmp_path / "saved.json"))
    monkeypatch.setattr(ca, "CATALOG", str(tmp_path / "catalog.json"))
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(ca, "OUT", str(out))
    monkeypatch.setattr(ca, "_PENDING_WORKER_ENABLED", False)
    monkeypatch.setattr(ca, "_DOUYIN_CAPTURE_ENABLED", True)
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
    with ca._lock:
        ca._pending.clear()
        ca._saved.clear()
        ca._catalog.clear()
        ca._seen_fid.clear()
        ca._seen_aid.clear()
        ca._h264_tokens.clear()
        ca._workers.clear()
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
        with ca._lock:
            ca._pending.clear()
            ca._workers.clear()
        ts.set_root(os.path.abspath(os.environ.get("DY_CAPTURE_ROOT") or root))
        shutil.rmtree(root, ignore_errors=True)


# ---------------------------------------------------------------------------
# 1. 抖音客户端抓流插件（capture_addon）：暂停期间不得启动新下载
# ---------------------------------------------------------------------------
def _aweme(aid="7111111111111111111", url="https://v.example/a.mp4"):
    return {"aweme_id": aid, "desc": "测试视频", "h264": [url], "duration": 12000}


def test_capture_addon_queue_pause_parser(tmp_path):
    qf = ca.QUEUE_PAUSE_FILE
    assert ca._queue_is_paused() is False
    with open(qf, "w", encoding="utf-8") as f:
        json.dump({"paused": True}, f)
    assert ca._queue_is_paused() is True
    with open(qf, "w", encoding="utf-8") as f:
        json.dump({"paused": "false"}, f)
    assert ca._queue_is_paused() is False
    with open(qf, "w", encoding="utf-8") as f:
        f.write("{bad json")
    assert ca._queue_is_paused() is False


def test_capture_addon_download_defers_when_queue_paused(monkeypatch):
    dh.core.set_queue_paused(True)
    opened = []
    monkeypatch.setattr(ca, "_open", lambda *a, **k: opened.append(a) or (_ for _ in ()).throw(AssertionError("must not download")))
    aw = _aweme()
    ca._seen_fid.add("h264:7111111111111111111")
    ca._seen_aid["h264:7111111111111111111"] = "7111111111111111111"
    ca._download_h264(aw, 12000, "h264:7111111111111111111", "direct")
    assert opened == []
    assert ca._workers == {}
    assert "h264:7111111111111111111" in ca._pending
    assert "h264:7111111111111111111" in ca._seen_fid  # 暂停不算失败，保留去重标记
    assert os.path.isfile(ca.PENDING_FILE)
    with open(ca.AUTOLOG, encoding="utf-8") as f:
        evs = [json.loads(x) for x in f if x.strip()]
    assert any(e.get("event") == "deferred-h264" for e in evs)


def test_capture_addon_pending_resumes_after_unpause(monkeypatch):
    dh.core.set_queue_paused(True)
    aw = _aweme()
    ca._catalog[aw["aweme_id"]] = dict(aw)
    ca._download_h264(aw, 12000, "h264:7111111111111111111", "direct")
    job, key = ca._pop_pending_job()
    assert key == "h264:7111111111111111111" and job["aweme_id"] == "7111111111111111111"
    assert ca._pending == {}
    calls = []
    monkeypatch.setattr(ca, "_download_h264", lambda *a, **k: calls.append((a, k)))
    dh.core.set_queue_paused(False)
    ca._run_pending_job(job)
    assert len(calls) == 1
    assert calls[0][0][0]["aweme_id"] == "7111111111111111111"
    assert calls[0][0][3] == "direct"


def test_capture_addon_background_worker_only_drains_after_unpause(monkeypatch):
    dh.core.set_queue_paused(True)
    aw = _aweme()
    ca._catalog[aw["aweme_id"]] = dict(aw)
    ca._download_h264(aw, 12000, "h264:7111111111111111111", "direct")
    assert "h264:7111111111111111111" in ca._pending
    calls = []
    monkeypatch.setattr(ca, "_download_h264", lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(ca, "_PENDING_WORKER_ENABLED", True)
    ca._pending_wake.set()
    time.sleep(0.75)
    assert calls == [], "后台续跑线程在暂停期间不能下载"
    dh.core.set_queue_paused(False)
    ca._pending_wake.set()
    deadline = time.time() + 3.0
    while time.time() < deadline and not calls:
        time.sleep(0.05)
    assert len(calls) == 1
    assert calls[0][0][0]["aweme_id"] == "7111111111111111111"
    assert ca._pending == {}


def test_capture_addon_retry_loop_redefers_if_paused_midway(monkeypatch):
    aw = _aweme(url="https://v.example/one.mp4")
    aw["h264"].append("https://v.example/two.mp4")
    calls = []

    def fake_open(*a, **k):
        calls.append(a)
        dh.core.set_queue_paused(True)  # 第一个候选地址失败的同时用户点了暂停
        raise OSError("network down")

    monkeypatch.setattr(ca, "_open", fake_open)
    ca._seen_fid.add("h264:7111111111111111111")
    ca._seen_aid["h264:7111111111111111111"] = "7111111111111111111"
    ca._download_h264(aw, 12000, "h264:7111111111111111111", "direct")
    assert len(calls) == 1, "暂停后不能再尝试第二个候选地址"
    assert ca._workers == {}
    assert "h264:7111111111111111111" in ca._pending
    assert "h264:7111111111111111111" in ca._seen_fid


def test_capture_addon_video_handler_defers_without_probe_when_paused(monkeypatch):
    dh.core.set_queue_paused(True)
    monkeypatch.setattr(ca, "_probe_mp4_duration_ms",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not probe while paused")))
    ca._handle_video("https://v.example/media-video/x", "bvc2:" + "x" * 80, None)
    assert "video:bvc2:" + "x" * 80 in ca._pending
    assert ca._pending["video:bvc2:" + "x" * 80]["kind"] == "video"


class _FakeThread:
    def __init__(self, *a, **k):
        raise AssertionError("paused response hook must not start download threads")


def test_capture_addon_response_hook_defers_h264_without_thread(monkeypatch):
    dh.core.set_queue_paused(True)
    token = "t" * 30
    url = "https://v.douyinvod.com/obj/%s/video.mp4" % token
    ca._ingest_aweme({
        "aweme_id": "7222222222222222222", "desc": "Hook视频",
        "video": {"duration": 15000,
                  "play_addr_h264": {"url_list": [url]}},
    })
    monkeypatch.setattr(ca.threading, "Thread", _FakeThread)
    flow = types.SimpleNamespace(
        request=types.SimpleNamespace(pretty_url=url, host="v.douyinvod.com",
                                      path="/obj/%s/video.mp4" % token, headers={}),
        response=types.SimpleNamespace(status_code=200,
                                       headers={"content-type": "video/mp4"}, content=b""),
    )
    ca.Capture().response(flow)
    assert "h264:7222222222222222222" in ca._pending


# ---------------------------------------------------------------------------
# 2. browser_worker：暂停闸门覆盖控制命令/分类线程/开播监控/主派发
# ---------------------------------------------------------------------------
def test_worker_task_dispatch_requeues_while_paused():
    dh.core.set_queue_paused(True)
    job = {"key": "k1", "task_id": "t1", "ts": 1.0, "url": "https://e/1"}
    bw._task_main_dispatch(job, "k1", {}, {}, task_id="t1")
    item = bw._MAIN_QUEUE.get_nowait()
    assert item[0]["key"] == "k1" and item[1] == "k1" and item[2] == "t1"


def test_worker_resume_task_rejected_while_global_queue_paused():
    tid = "w-res"
    ts.update_task(tid, source="auto", kind="page", url="https://e/r",
                   status="paused", detail="已暂挂", run_id="r-res")
    dh.core.set_queue_paused(True)
    bw._handle_control_command({"action": "resume_task", "task_id": tid, "id": "c1"}, {}, {})
    task = ts.get_task(tid)
    assert task["status"] == "paused"
    assert "保存队列已暂停" in str(task.get("detail") or "")
    with pytest.raises(queue.Empty):
        bw._MAIN_QUEUE.get_nowait()


def test_worker_live_classify_requeues_when_paused_instead_of_recording(monkeypatch):
    tid = "w-live"
    key = "w-live-key"
    job = {"key": key, "task_id": tid, "ts": 1.0, "url": "https://e/live",
           "kind": "page", "site": "抖音", "run_id": "r-live"}
    ts.update_task(tid, source="auto", kind="page", url="https://e/live",
                   status="queued", run_id="r-live")
    bw._JOB_SPECS[key] = dict(job)
    bw._TASK_ID_BY_JOBKEY[key] = tid
    bw._RUN_ID_BY_JOBKEY[key] = "r-live"
    bw._LIVE_CLASSIFY_PENDING.add(key)
    dh.core.set_queue_paused(True)
    monkeypatch.setattr(bw, "_classify_live_job", lambda _j: {"is_live": True})
    monkeypatch.setattr(bw, "_check_cancel", lambda: None)
    monkeypatch.setattr(bw, "_should_skip_by_task", lambda *_a, **_k: False)
    monkeypatch.setattr(bw, "_live_thread_main",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not record while paused")))
    bw._live_classify_thread_inner(job, key, {"processed": {}}, {})
    item = bw._MAIN_QUEUE.get_nowait()
    assert item[0]["key"] == key and item[1] == key
    assert key not in bw._LIVE_ACTIVE
    assert key not in bw._LIVE_CLASSIFY_PENDING


def test_worker_live_monitor_tick_skips_paused_without_loading_watch(monkeypatch):
    dh.core.set_queue_paused(True)
    monkeypatch.setattr(bw, "_flag", lambda _n: True)
    monkeypatch.setattr(bw, "_load_live_watch",
                        lambda: (_ for _ in ()).throw(AssertionError("must not poll watch list while paused")))
    assert bw._live_monitor_tick() == 0


# ---------------------------------------------------------------------------
# 3. GUI：全局暂停时“继续”暂挂任务必须明确拒绝，不能假称进等待队列
# ---------------------------------------------------------------------------
def _bind(win, *names):
    import inspect
    for name in names:
        raw = inspect.getattr_static(dh.MainWindow, name)
        if isinstance(raw, staticmethod):
            setattr(win, name, raw.__func__)
        else:
            setattr(win, name, types.MethodType(raw, win))


def test_gui_resume_selected_blocked_while_queue_paused():
    messages = []
    calls = []
    win = types.SimpleNamespace(
        _selected_task_objs=lambda: [{"id": "w-p", "status": "paused", "source": "auto"}],
        _hub_send_worker_action=lambda *a, **k: calls.append(("worker", a, k)) or ("sent", "ok"),
        _hub_requeue_link_task=lambda *a, **k: calls.append(("link", a, k)) or True,
        set_msg=lambda m, ok=True: messages.append((m, bool(ok))),
    )
    _bind(win, "resume_selected_tasks")
    dh.core.set_queue_paused(True)
    win.resume_selected_tasks()
    assert calls == []
    assert messages and messages[-1][1] is False and "保存队列已暂停" in messages[-1][0]


def test_gui_worker_action_resume_rejected_while_queue_paused():
    dh.core.set_queue_paused(True)
    win = types.SimpleNamespace()
    _bind(win, "_hub_send_worker_action")
    task = {"id": "w-r2", "source": "auto", "kind": "page", "url": "https://e/x",
            "status": "paused"}
    state, detail = win._hub_send_worker_action(task, None, "resume_task", "继续")
    assert state == "failed" and "保存队列已暂停" in detail