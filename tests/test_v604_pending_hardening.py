# -*- coding: utf-8 -*-
"""v6.0.4 保存队列暂停加固回归：待办并发落盘、无上限/TTL 丢弃、失败重试与刷新、
关闭抖音自动保存门控、恢复不绕过暂停、开播监控冷却、主队列保序。"""
import json
import os
import queue
import shutil
import tempfile
import threading
import time
import types

import pytest

import browser_worker as bw
import capture_addon as ca
import douyin_helper as dh
import task_store as ts


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    root = tempfile.mkdtemp(prefix="vcg_v604_tasks_")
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
    monkeypatch.setattr(ca, "_download_confirm", None)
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
    with bw._LIVE_MONITOR_LOCK:
        bw._LIVE_MONITOR_ACTIVE.clear()
        bw._LIVE_MONITOR_ENDED.clear()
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
        with bw._LIVE_MONITOR_LOCK:
            bw._LIVE_MONITOR_ACTIVE.clear()
            bw._LIVE_MONITOR_ENDED.clear()
        ts.set_root(os.path.abspath(os.environ.get("DY_CAPTURE_ROOT") or root))
        shutil.rmtree(root, ignore_errors=True)


def _aweme(aid="7333333333333333333", url="https://v.example/a.mp4"):
    return {"aweme_id": aid, "desc": "测试视频", "h264": [url], "duration": 12000}


def _events():
    if not os.path.isfile(ca.AUTOLOG):
        return []
    with open(ca.AUTOLOG, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


# ---------------------------------------------------------------------------
# 1. 待办并发持久化不损坏 / 不丢
# ---------------------------------------------------------------------------
def test_persist_pending_concurrent_threads_keep_valid_json_and_all_jobs():
    n_threads, per_thread = 8, 12
    barrier = threading.Barrier(n_threads)
    errors = []

    def worker(tid):
        try:
            barrier.wait(timeout=5)
            for i in range(per_thread):
                key = "h264:concurrent-%d-%d" % (tid, i)
                ca._defer_job(key, {"kind": "h264", "aweme_id": "a%d%d" % (tid, i),
                                    "dur_ms": 1000, "fid": "f", "why": "direct",
                                    "aweme": _aweme("a%d%d" % (tid, i))}, "deferred-h264")
        except Exception as e:  # pragma: no cover
            errors.append(repr(e))

    ths = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(timeout=15)
    assert errors == []
    ca._persist_pending()
    with open(ca.PENDING_FILE, encoding="utf-8") as f:
        saved = json.load(f)
    assert len(saved) == n_threads * per_thread
    assert set(saved.keys()) == set(ca._pending.keys())
    leftovers = [n for n in os.listdir(os.path.dirname(ca.PENDING_FILE))
                 if n.startswith(os.path.basename(ca.PENDING_FILE)) and n.endswith(".tmp")]
    assert leftovers == []
    assert not any(e.get("event") == "pending-persist-error" for e in _events())


def test_load_pending_keeps_more_than_60_and_old_entries():
    now = time.time()
    data = {}
    for i in range(75):
        aid = "old%03d" % i
        data["h264:" + aid] = {"kind": "h264", "aweme_id": aid, "dur_ms": 500,
                               "fid": "f", "why": "direct", "ts": now - 10 * 86400}
    data["bad"] = {"kind": "unknown", "ts": now}
    with open(ca.PENDING_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)
    loaded = ca._load_pending()
    assert len(loaded) == 75
    assert "h264:old000" in loaded and "h264:old074" in loaded
    assert "bad" not in loaded


def test_load_pending_bad_json_logs_instead_of_silent_drop():
    with open(ca.PENDING_FILE, "w", encoding="utf-8") as f:
        f.write("{broken")
    assert ca._load_pending() == {}
    assert any(e.get("event") == "pending-load-error" for e in _events())


# ---------------------------------------------------------------------------
# 2. 旧条目兼容 / aweme 快照 / 刷新 / 重试状态机
# ---------------------------------------------------------------------------
def test_pending_h264_uses_snapshot_when_catalog_missing(monkeypatch):
    dh.core.set_queue_paused(True)
    aw = _aweme()
    ca._download_h264(aw, 12000, "h264:7333333333333333333", "direct")
    job, key = ca._pop_pending_job()
    assert job["aweme"]["aweme_id"] == aw["aweme_id"]
    assert key == "h264:7333333333333333333"
    dh.core.set_queue_paused(False)
    with ca._lock:
        ca._catalog.clear()
    calls = []
    monkeypatch.setattr(ca, "_download_h264", lambda *a, **k: calls.append((a, k)) or "saved")
    res = ca._run_pending_job(job)
    assert res == "saved"
    assert len(calls) == 1
    assert calls[0][0][0]["h264"] == aw["h264"]
    assert calls[0][1].get("_pending_ts") == job["ts"]


def test_pending_legacy_without_aweme_falls_back_to_catalog_and_missing(monkeypatch):
    dh.core.set_queue_paused(True)
    aw = _aweme()
    ca._catalog[aw["aweme_id"]] = dict(aw)
    legacy_job = {"kind": "h264", "aweme_id": aw["aweme_id"], "dur_ms": 12000,
                  "fid": "h264:" + aw["aweme_id"], "why": "direct", "ts": 10.0}
    calls = []
    monkeypatch.setattr(ca, "_download_h264", lambda *a, **k: calls.append((a, k)) or "saved")
    assert ca._run_pending_job(legacy_job) == "saved"
    assert calls[0][0][0]["aweme_id"] == aw["aweme_id"]
    with ca._lock:
        ca._catalog.clear()
    assert ca._run_pending_job(legacy_job) == "missing"


def test_defer_existing_refreshes_job_and_keeps_order():
    first = {"kind": "h264", "aweme_id": "7333333333333333333", "dur_ms": 1000,
             "fid": "f1", "why": "direct", "live_url": "https://old",
             "aweme": _aweme(), "ts": 100.0, "attempts": 3, "next_ts": 9999999999.0,
             "needs_refresh": True, "last_err": "stale"}
    with ca._lock:
        ca._pending["h264:7333333333333333333"] = first
    ca._defer_job("h264:7333333333333333333",
                  {"kind": "h264", "aweme_id": "7333333333333333333", "dur_ms": 0,
                   "fid": "f2", "why": "direct", "live_url": "https://new",
                   "aweme": _aweme(url="https://new.mp4")}, "deferred-h264")
    job = ca._pending["h264:7333333333333333333"]
    assert job["ts"] == 100.0
    assert job["fid"] == "f2" and job["live_url"] == "https://new"
    assert job["aweme"]["h264"] == ["https://new.mp4"]
    for k in ("attempts", "next_ts", "needs_refresh", "last_err"):
        assert k not in job, k
    with open(ca.PENDING_FILE, encoding="utf-8") as f:
        assert "h264:7333333333333333333" in json.load(f)


def test_requeue_failure_backoff_and_needs_refresh():
    now = time.time()
    job = {"kind": "h264", "aweme_id": "aid", "ts": 50.0}
    ca._requeue_pending_failure("k1", job, "boom1")
    j1 = ca._pending["k1"]
    assert j1["attempts"] == 1 and j1["ts"] == 50.0
    assert j1["next_ts"] >= now + 29
    assert not j1.get("needs_refresh")
    ca._pending.pop("k1")
    j1["attempts"] = 3
    ca._requeue_pending_failure("k1", j1, "boom4")
    j4 = ca._pending["k1"]
    assert j4["attempts"] == 4 and j4.get("needs_refresh") is True
    assert j4["next_ts"] == 0.0
    # needs_refresh 条目不阻塞后面的待办
    with ca._lock:
        ca._pending["k2"] = {"kind": "video", "url": "https://v/2", "fid": "f2", "ts": 60.0}
    picked, pkey = ca._pop_pending_job(ready_only=True, now=time.time())
    assert pkey == "k2" and picked["kind"] == "video"
    assert "k1" in ca._pending
    # 同 key 被新播放事件刷新后，旧失败不得覆盖新任务
    with ca._lock:
        ca._pending["k3"] = {"kind": "h264", "aweme_id": "a3", "ts": 1.0, "live_url": "fresh"}
    ca._requeue_pending_failure("k3", {"kind": "h264", "aweme_id": "a3", "ts": 1.0}, "old-fail")
    assert ca._pending["k3"].get("live_url") == "fresh"
    assert "last_err" not in ca._pending["k3"]


def test_ingest_aweme_refreshes_pending_h264_with_new_urls(monkeypatch):
    dh.core.set_queue_paused(True)
    token = "z" * 30
    url1 = "https://v.douyinvod.com/obj/%s/v1.mp4" % token
    ca._ingest_aweme({"aweme_id": "7444444444444444444", "desc": "刷新测试",
                      "video": {"duration": 9000,
                                "play_addr_h264": {"url_list": [url1]}}})
    aw = dict(ca._catalog["7444444444444444444"])
    ca._download_h264(aw, 9000, "h264:7444444444444444444", "direct")
    key = "h264:7444444444444444444"
    with ca._lock:
        ca._pending[key]["attempts"] = 4
        ca._pending[key]["needs_refresh"] = True
        ca._pending[key]["next_ts"] = 0
        ca._pending[key]["last_err"] = "expired"
        ca._pending[key]["live_url"] = url1
    calls = []
    monkeypatch.setattr(ca, "_download_h264", lambda *a, **k: calls.append((a, k)) or "saved")
    url2 = "https://v.douyinvod.com/obj/%s/v2.mp4?sign=new" % token
    ca._ingest_aweme({"aweme_id": "7444444444444444444", "desc": "刷新测试",
                      "video": {"duration": 9000,
                                "play_addr_h264": {"url_list": [url2]}}})
    job = ca._pending[key]
    assert job["aweme"]["h264"] == [url2]
    assert job["live_url"] == ""
    assert "attempts" not in job and "needs_refresh" not in job
    popped, pkey = ca._pop_pending_job(ready_only=True)
    assert pkey == key
    dh.core.set_queue_paused(False)
    assert ca._run_pending_job(popped) == "saved"
    assert calls[0][0][0]["h264"] == [url2]


def test_refresh_pending_does_not_reset_attempts_when_urls_unchanged():
    aw = _aweme()
    with ca._lock:
        ca._pending["h264:" + aw["aweme_id"]] = {
            "kind": "h264", "aweme_id": aw["aweme_id"], "ts": 1.0,
            "aweme": dict(aw), "attempts": 2, "next_ts": time.time() + 100,
            "last_err": "x"}
    ca._refresh_pending_h264(dict(aw))
    job = ca._pending["h264:" + aw["aweme_id"]]
    assert job.get("attempts") == 2 and job.get("next_ts") > time.time()


# ---------------------------------------------------------------------------
# 3. 关闭抖音自动保存/暂停恢复边界
# ---------------------------------------------------------------------------
def test_pending_worker_does_not_drain_when_douyin_capture_disabled(monkeypatch):
    dh.core.set_queue_paused(True)
    aw = _aweme()
    ca._download_h264(aw, 12000, "h264:" + aw["aweme_id"], "direct")
    assert "h264:" + aw["aweme_id"] in ca._pending
    calls = []
    monkeypatch.setattr(ca, "_run_pending_job", lambda j: calls.append(j) or "saved")
    monkeypatch.setattr(ca, "_PENDING_WORKER_ENABLED", True)
    monkeypatch.setattr(ca, "_DOUYIN_CAPTURE_ENABLED", False)
    orig_wait = ca._pending_wake.wait
    main_ident = threading.get_ident()

    def wait_stop_in_main(timeout=None):
        if threading.get_ident() == main_ident:
            raise SystemExit("stop")
        return orig_wait(timeout)

    monkeypatch.setattr(ca._pending_wake, "wait", wait_stop_in_main)
    dh.core.set_queue_paused(False)
    with pytest.raises(SystemExit):
        ca._pending_worker_main()
    assert calls == []
    assert "h264:" + aw["aweme_id"] in ca._pending
    monkeypatch.setattr(ca, "_DOUYIN_CAPTURE_ENABLED", True)
    with pytest.raises(SystemExit):
        ca._pending_worker_main()
    assert len(calls) == 1
    assert ca._pending == {}


def test_handle_video_from_pending_paused_does_not_probe_and_keeps_ts(monkeypatch):
    dh.core.set_queue_paused(True)
    monkeypatch.setattr(ca, "_probe_mp4_duration_ms",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not probe")))
    fid = "bvc2:" + "y" * 80
    res = ca._handle_video("https://v.example/media-video/x", fid, None,
                           _from_pending=True, _pending_ts=123.0)
    assert res == "deferred"
    job = ca._pending["video:" + fid]
    assert job["ts"] == 123.0 and job["url"].endswith("/x")


def _resp(cl=0, body=b""):
    class R:
        def __init__(self):
            self.headers = {"Content-Length": str(cl)} if cl else {}

        def read(self, n=-1):
            if not body:
                return b""
            chunk, self._b = body[:n] if n and n > 0 else body, body[n:] if n and n > 0 else b""
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    return R()


class _Confirm:
    def needs_confirm(self, n):
        return n >= 100

    def request_confirmation(self, n, **kw):
        return False, "too-big"

    def declined_message(self, n, why):
        return "用户拒绝超过 1GB 下载"

    def disk_space_problem(self, path, rem):
        return "磁盘空间不足"


def test_download_h264_returns_status_for_saved_busy_declined_no_space(monkeypatch):
    aw = _aweme()
    aid = aw["aweme_id"]
    fkey = "h264:" + aid
    # saved
    ok_path = os.path.join(ca.OUT, "exists.mp4")
    with open(ok_path, "wb") as f:
        f.write(b"x" * (60 * 1024))
    ca._saved[aid] = "exists.mp4"
    assert ca._download_h264(aw, 1000, fkey, "direct") == "saved"
    ca._saved.pop(aid, None)
    # busy
    ca._workers[aid] = True
    assert ca._download_h264(aw, 1000, fkey, "direct") == "busy"
    ca._workers.pop(aid, None)
    # declined
    ca._seen_fid.add(fkey)
    monkeypatch.setattr(ca, "_open", lambda *a, **k: _resp(cl=200))
    monkeypatch.setattr(ca, "_download_confirm", _Confirm())
    assert ca._download_h264(aw, 1000, fkey, "direct") == "declined"
    assert fkey not in ca._seen_fid
    # no_space
    class _NoSpace(_Confirm):
        def needs_confirm(self, n):
            return False

        def disk_space_problem(self, path, rem):
            return "磁盘空间不足"
    ca._seen_fid.add(fkey)
    monkeypatch.setattr(ca, "_download_confirm", _NoSpace())
    assert ca._download_h264(aw, 1000, fkey, "direct") == "no_space"
    assert fkey not in ca._seen_fid
    assert not any(n.endswith(".part") for n in os.listdir(ca.OUT))


# ---------------------------------------------------------------------------
# 4. browser_worker：开播监控暂停不冷却 / 主队列保序
# ---------------------------------------------------------------------------
def test_live_monitor_worker_paused_does_not_set_cooldown(monkeypatch):
    dh.core.set_queue_paused(True)
    monkeypatch.setattr(bw, "_process_live_job",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not record")))
    bw._LIVE_MONITOR_ACTIVE["wk1"] = time.time()
    bw._live_monitor_worker({"key": "wk1"}, {"is_live": True}, "wk1")
    assert "wk1" not in bw._LIVE_MONITOR_ACTIVE
    assert "wk1" not in bw._LIVE_MONITOR_ENDED
    dh.core.set_queue_paused(False)
    monkeypatch.setattr(bw, "_process_live_job", lambda *a, **k: {"status": "done", "file": "x.mp4"})
    bw._LIVE_MONITOR_ACTIVE["wk1"] = time.time()
    bw._live_monitor_worker({"key": "wk1"}, {"is_live": True}, "wk1")
    assert "wk1" not in bw._LIVE_MONITOR_ACTIVE
    assert "wk1" in bw._LIVE_MONITOR_ENDED


def test_saved_or_fresh_unpaused_capture_clears_stale_pending(monkeypatch):
    aw = _aweme()
    aid = aw["aweme_id"]
    fkey = "h264:" + aid
    ok_path = os.path.join(ca.OUT, "already.mp4")
    with open(ok_path, "wb") as f:
        f.write(b"x" * (60 * 1024))
    with ca._lock:
        ca._pending[fkey] = {"kind": "h264", "aweme_id": aid, "aweme": dict(aw),
                             "ts": 1.0, "needs_refresh": True}
        ca._saved[aid] = "already.mp4"
    assert ca._download_h264(aw, 1000, fkey, "direct") == "saved"
    assert fkey not in ca._pending

    # 未暂停时重新播放：新请求接管，陈旧待办（含 needs_refresh）应即时清理
    ca._saved.pop(aid, None)
    ca._seen_fid.clear()
    ca._seen_aid.clear()
    token = "q" * 30
    url = "https://v.douyinvod.com/obj/%s/video.mp4" % token
    ca._ingest_aweme({"aweme_id": aid, "desc": "hook",
                      "video": {"duration": 12000,
                                "play_addr_h264": {"url_list": [url]}}})
    with ca._lock:
        ca._pending[fkey] = {"kind": "h264", "aweme_id": aid, "ts": 1.0, "needs_refresh": True}
    started = []

    class _FakeThread:
        def __init__(self, *a, **k):
            self.a, self.k = a, k

        def start(self):
            started.append((self.a, self.k))

    monkeypatch.setattr(ca.threading, "Thread", _FakeThread)
    flow = types.SimpleNamespace(
        request=types.SimpleNamespace(pretty_url=url, host="v.douyinvod.com",
                                      path="/obj/%s/video.mp4" % token, headers={}),
        response=types.SimpleNamespace(status_code=200,
                                       headers={"content-type": "video/mp4"}, content=b""),
    )
    ca.Capture().response(flow)
    assert fkey not in ca._pending
    assert len(started) == 1


def test_capture_pending_summary_counts_waiting_and_refresh():
    data = {
        "h264:a": {"kind": "h264", "aweme_id": "a", "needs_refresh": True},
        "video:b": {"kind": "video", "fid": "b"},
        "bad": {"kind": "other"},
    }
    with open(ca.PENDING_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)
    s = dh.core.capture_pending_summary(ca.PENDING_FILE)
    assert s == {"total": 2, "needs_refresh": 1,
                 "eligible": 2, "eligible_needs_refresh": 1, "blocked_client": 0}
    assert dh.core.capture_pending_summary(str(ca.PENDING_FILE) + ".missing") == {
        "total": 0, "needs_refresh": 0,
        "eligible": 0, "eligible_needs_refresh": 0, "blocked_client": 0}


def test_worker_task_dispatch_paused_requeues_to_front_preserving_order():
    dh.core.set_queue_paused(True)
    bw._MAIN_QUEUE.put(("second", "k2", "t2", False))
    job = {"key": "k1", "task_id": "t1", "ts": 1.0, "url": "https://e/1"}
    bw._task_main_dispatch(job, "k1", {}, {}, task_id="t1")
    first = bw._MAIN_QUEUE.get_nowait()
    second = bw._MAIN_QUEUE.get_nowait()
    assert first[1] == "k1" and second[1] == "k2"
    with pytest.raises(queue.Empty):
        bw._MAIN_QUEUE.get_nowait()