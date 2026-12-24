# -*- coding: utf-8 -*-
"""enhanced9 审查报告回归修复（enhanced10）：P2-01 / P3-01 / P3-02 / P3-03。"""
from __future__ import annotations

import ipaddress
import threading
import time
import types

import automation as auto
import douyin_helper as dh
import ssrf_guard
import task_store


# ----------------------------------------------------------------------
# P2-01：失败自动恢复必须走 task_store restart 状态机并换新 run_id
# ----------------------------------------------------------------------
def _resume_win(cfg=None):
    win = types.SimpleNamespace(
        cfg=cfg or {"language": "zh", "task_center": True,
                    "auto_resume_failed": True, "auto_resume_max": 3},
        _link_queue=[], _link_paused={}, _link_active=None,
        _link_seq=0, dl_running=False, busy=False,
        txt_calls=[],
        txt_dl=types.SimpleNamespace(append=lambda s: win.txt_calls.append(s)),
    )
    win._task_store_enabled = lambda: True
    win._link_item_media = types.MethodType(dh.MainWindow._link_item_media, win)
    win._link_queue_key = types.MethodType(dh.MainWindow._link_queue_key, win)
    win._link_task_media_item = types.MethodType(dh.MainWindow._link_task_media_item, win)
    win._link_queue_display = types.MethodType(dh.MainWindow._link_queue_display, win)
    win._task_upsert_safe = types.MethodType(dh.MainWindow._task_upsert_safe, win)
    win._enqueue_mixed_jobs = types.MethodType(dh.MainWindow._enqueue_mixed_jobs, win)
    win._enqueue_link_urls = types.MethodType(dh.MainWindow._enqueue_link_urls, win)
    win._enqueue_link_jobs = types.MethodType(dh.MainWindow._enqueue_link_jobs, win)
    win._link_known_keys = lambda: set()
    win._link_known_urls = lambda: []
    win._sync_persist_queue = lambda *a, **k: None
    win._update_link_queue_ui = lambda: None
    win._link_pump = lambda: None
    win.set_msg = lambda *a, **k: None
    return win


def test_p2_01_auto_resume_failed_restarts_task_and_reaches_saved(tmp_path, monkeypatch):
    root = str(tmp_path / "capture")
    monkeypatch.setenv("DY_CAPTURE_ROOT", root)
    task_store.set_root(root)
    auto.save_queue([], root=root)
    tid = task_store.new_task_id("link")
    url = "https://example.com/failed-auto.mp4"
    assert task_store.update_task(
        tid, source="link", kind="link", url=url, site="example.com", title="failed-auto",
        status="failed", progress=42, err="old failure", finished=time.time() - 10,
        ssrf_strict=True, run_id="run-old", ts=time.time() - 100)
    win = _resume_win()
    dh.MainWindow._auto_resume_failed_once(win)
    assert len(win._link_queue) == 1
    item = win._link_queue[0]
    assert item["task_id"] == tid and item.get("ssrf_strict") is True
    row1 = task_store.get_task(tid)
    assert row1["status"] == "queued", row1
    assert row1["run_id"] == item["run_id"] and row1["run_id"] != "run-old", row1
    assert row1["ssrf_strict"] is True and row1["err"] == "" and row1["why"] == ""
    assert row1["attempt"] == 1
    # 真实状态机：复用原 task_id + 新 run_id，后续 downloading / saved 必须被接受
    assert task_store.update_task(tid, status="downloading", progress=5,
                                  run_id=item["run_id"], updated=time.time()) is True
    assert task_store.get_task(tid)["status"] == "downloading"
    assert task_store.update_task(tid, status="saved", progress=100,
                                  file="auto.mp4", run_id=item["run_id"],
                                  updated=time.time()) is True
    row_saved = task_store.get_task(tid)
    assert row_saved["status"] == "saved" and row_saved["file"] == "auto.mp4", row_saved
    # 模拟第二次启动：saved 任务不得再次自动入队，run_id 不变
    win2 = _resume_win()
    dh.MainWindow._auto_resume_failed_once(win2)
    assert win2._link_queue == []
    row2 = task_store.get_task(tid)
    assert row2["status"] == "saved" and row2["run_id"] == row_saved["run_id"]


def test_p2_01_auto_resume_failed_new_run_queued_restores_and_downloads(tmp_path, monkeypatch):
    root = str(tmp_path / "capture2")
    monkeypatch.setenv("DY_CAPTURE_ROOT", root)
    task_store.set_root(root)
    auto.save_queue([], root=root)
    tid = task_store.new_task_id("link")
    url = "https://example.com/failed-then-restart.mp4"
    task_store.update_task(tid, source="link", kind="link", url=url, site="example.com",
                           title="again", status="failed", ssrf_strict=True,
                           run_id="run-old2")
    win = _resume_win()
    dh.MainWindow._auto_resume_failed_once(win)
    queued = win._link_queue[0]
    assert queued["run_id"] != "run-old2"
    # 启动后先处于 queued（仍未开始下载），再次进程重启：队列应原样恢复且 run_id 不变
    win_r = _resume_win(cfg={"language": "zh", "task_center": True})
    win_r._restore_link_queue = types.MethodType(dh.MainWindow._restore_link_queue, win_r)
    win_r._reconcile_link_tasks_after_restore = lambda **kw: None
    win_r._restore_link_queue()
    row = task_store.get_task(tid)
    assert row["status"] == "queued" and row["run_id"] == queued["run_id"], row
    restored = [it for it in win_r._link_queue if it.get("task_id") == tid]
    assert restored and restored[0]["run_id"] == row["run_id"]
    assert restored[0].get("ssrf_strict") is True
    # 真实状态推进仍不被状态机拒绝
    assert task_store.update_task(tid, status="downloading", run_id=row["run_id"]) is True
    assert task_store.update_task(tid, status="saved", run_id=row["run_id"]) is True
    assert task_store.get_task(tid)["status"] == "saved"


def test_p2_01_hint_saved_task_is_not_revived_and_update_failure_skips_queue(tmp_path, monkeypatch):
    root = str(tmp_path / "capture3")
    monkeypatch.setenv("DY_CAPTURE_ROOT", root)
    task_store.set_root(root)
    auto.save_queue([], root=root)
    tid = task_store.new_task_id("link")
    url = "https://example.com/already-saved.mp4"
    task_store.update_task(tid, source="link", kind="link", url=url, status="saved",
                           ssrf_strict=True, run_id="run-saved", file="x.mp4")
    win = _resume_win()
    win._enqueue_link_jobs = types.MethodType(dh.MainWindow._enqueue_link_jobs, win)
    added = win._enqueue_link_jobs([{"url": url, "task_hint": task_store.get_task(tid),
                                     "ssrf_strict": True}], pump=False)
    assert added == 0 and win._link_queue == []
    assert task_store.get_task(tid)["status"] == "saved"

    # 任务库拒绝更新时不得静默把任务塞进队列（不能假装修好）
    tid2 = task_store.new_task_id("link")
    url2 = "https://example.com/reject-me.mp4"
    task_store.update_task(tid2, source="link", kind="link", url=url2, status="failed",
                           ssrf_strict=True, run_id="run-f")
    win2 = _resume_win()
    win2._enqueue_link_jobs = types.MethodType(dh.MainWindow._enqueue_link_jobs, win2)
    win2._task_upsert_safe = lambda tid, **fields: False
    added2 = win2._enqueue_link_jobs([{"url": url2, "task_hint": task_store.get_task(tid2),
                                       "ssrf_strict": True}], pump=False)
    assert added2 == 0 and win2._link_queue == []
    assert any("入队失败" in s for s in win2.txt_calls), win2.txt_calls
    assert task_store.get_task(tid2)["status"] == "failed"


# ----------------------------------------------------------------------
# P3-01：定时计划网络校验移出 schedules.json 文件锁，界面并发操作不超时
# ----------------------------------------------------------------------
def test_p3_01_collect_due_validator_outside_lock_allows_concurrent_writes(tmp_path):
    root = str(tmp_path / "auto1")
    now = time.time() + 120
    s1 = auto.add_schedule({"url": "https://example.com/slow1.mp4",
                            "at": "2020-01-01 00:00", "repeat": "once",
                            "title": "slow1", "ssrf_strict": True}, root=root)
    s2 = auto.add_schedule({"url": "https://example.com/slow2.mp4",
                            "at": "2020-01-01 00:00", "repeat": "daily",
                            "title": "slow2", "ssrf_strict": True}, root=root)
    started = threading.Event()

    def slow_validator(s):
        started.set()
        time.sleep(0.6)
        return ""

    out = {}

    def run_collect():
        hist = []
        rej = []
        t0 = time.time()
        out["due"] = auto.collect_due_schedules(now=now, root=root,
                                                validator=slow_validator,
                                                rejected=rej, history=hist)
        out["history"] = hist
        out["rejected"] = rej
        out["elapsed"] = time.time() - t0

    th = threading.Thread(target=run_collect)
    th.start()
    assert started.wait(2.0)
    t0 = time.time()
    s3 = auto.add_schedule({"url": "https://example.com/added-during.mp4",
                            "at": "2020-01-01 00:00", "repeat": "once",
                            "title": "added-during"}, root=root)
    add_elapsed = time.time() - t0
    t0 = time.time()
    hit, on = auto.toggle_schedule(s3["id"], root=root)
    toggle_elapsed = time.time() - t0
    t0 = time.time()
    removed = auto.delete_schedule(s3["id"], root=root)
    del_elapsed = time.time() - t0
    th.join(5.0)
    assert not th.is_alive()
    assert out["elapsed"] >= 1.0
    assert add_elapsed < 0.5, add_elapsed
    assert toggle_elapsed < 0.5 and hit is True and on is False, (toggle_elapsed, hit, on)
    assert del_elapsed < 0.5 and removed is True, del_elapsed
    assert {x["id"] for x in out["due"]} == {s1["id"], s2["id"]}, out["due"]
    assert len(out["history"]) == 2 and out["rejected"] == []
    rows = {x["id"]: x for x in auto.load_schedules(root)}
    assert rows[s1["id"]]["enabled"] is False and float(rows[s1["id"]]["last_run"]) > 0
    assert rows[s2["id"]]["enabled"] is True and float(rows[s2["id"]]["last_run"]) > 0
    assert s3["id"] not in rows


def test_p3_01_worker_slow_dns_does_not_block_ui_schedule_ops(tmp_path, monkeypatch):
    root = str(tmp_path / "auto2")
    monkeypatch.setenv("DY_CAPTURE_ROOT", root)
    now = time.time() + 120
    s1 = auto.add_schedule({"url": "https://slow-a.example/1.mp4",
                            "at": "2020-01-01 00:00", "repeat": "once",
                            "title": "slow-a", "ssrf_strict": True}, root=root)
    s2 = auto.add_schedule({"url": "https://slow-b.example/2.mp4",
                            "at": "2020-01-01 00:00", "repeat": "daily",
                            "title": "slow-b", "ssrf_strict": True}, root=root)
    entered = threading.Event()
    lock = threading.Lock()
    active = [0]

    def slow_url_error(*a, **k):
        with lock:
            active[0] += 1
            if active[0] >= 1:
                entered.set()
        time.sleep(0.55)
        return ""

    monkeypatch.setattr(ssrf_guard, "url_error", slow_url_error)
    win = _sched_win()
    emitted = []
    win.bridge = types.SimpleNamespace(sig=types.SimpleNamespace(
        emit=lambda kind, payload: emitted.append((kind, payload))))
    history, rejected = [], []
    th = threading.Thread(target=dh.MainWindow._auto_sched_worker,
                          args=(win, now, history, rejected))
    th.start()
    assert entered.wait(2.0)
    timings = []
    t0 = time.time()
    s3 = auto.add_schedule({"url": "https://added.example/3.mp4",
                            "at": "2020-01-01 00:00", "repeat": "once"}, root=root)
    timings.append(time.time() - t0)
    t0 = time.time()
    assert auto.toggle_schedule(s3["id"], root=root)[0] is True
    timings.append(time.time() - t0)
    t0 = time.time()
    assert auto.delete_schedule(s3["id"], root=root) is True
    timings.append(time.time() - t0)
    th.join(5.0)
    assert not th.is_alive()
    assert all(x < 0.5 for x in timings), timings
    assert history == [] and rejected == []
    payload = emitted[-1][1]
    assert payload["ok"] is True
    assert [x["id"] for x in payload["candidates"]] == [s1["id"], s2["id"]]
    # 后台线程不消费，计划仍可触发
    rows = {x["id"]: x for x in auto.load_schedules(root)}
    for sid in (s1["id"], s2["id"]):
        assert rows[sid]["enabled"] is True and float(rows[sid].get("last_run") or 0) == 0


# ----------------------------------------------------------------------
# P3-02：信号失联 / 窗口关闭 / 入队失败 / 入队返回 0 都不丢一次性计划
# ----------------------------------------------------------------------
def _sched_win():
    win = types.SimpleNamespace(
        cfg={"schedule_enabled": True, "watch_enabled": False},
        _closing=False, _link_queue=[], dl_running=False, busy=False,
        task_calls=[], lbl_calls=[], txt_calls=[], msgs=[], enqueued=[],
        lbl_sched_msg=types.SimpleNamespace(setText=lambda s: win.lbl_calls.append(s)),
        txt_dl=types.SimpleNamespace(append=lambda s: win.txt_calls.append(s)),
    )
    win.set_msg = lambda msg, **kw: win.msgs.append((msg, kw))
    win._refresh_schedules_ui = lambda: None
    return win


def test_p3_02_signal_loss_closing_enqueue_zero_keep_plan_triggerable(tmp_path, monkeypatch):
    root = str(tmp_path / "auto3")
    monkeypatch.setenv("DY_CAPTURE_ROOT", root)
    url = "https://example.com/p3-02-once.mp4"
    s = auto.add_schedule({"url": url, "at": "2020-01-01 00:00", "repeat": "once",
                       "title": "p3-02", "ssrf_strict": True}, root=root)
    now = time.time() + 120
    monkeypatch.setattr(ssrf_guard, "url_error", lambda *a, **k: "")
    win = _sched_win()

    # 1) emit 抛异常（窗口已销毁/信号不可用）：后台校验不消费任何计划
    def broken_emit(*a, **k):
        raise RuntimeError("qt object deleted")

    win.bridge = types.SimpleNamespace(sig=types.SimpleNamespace(emit=broken_emit))
    history, rejected = [], []
    dh.MainWindow._auto_sched_worker(win, now, history, rejected)
    assert history == [] and rejected == []
    row = auto.load_schedules(root)[0]
    assert row["enabled"] is True and float(row.get("last_run") or 0) == 0, row
    assert auto.schedule_due(row, now=now + 1) is True
    assert win._auto_sched_busy is False

    # 正常拿到只校验未消费的 payload
    emitted = []
    win.bridge = types.SimpleNamespace(sig=types.SimpleNamespace(
        emit=lambda kind, payload: emitted.append((kind, payload))))
    dh.MainWindow._auto_sched_worker(win, now, history, rejected)
    payload = emitted[-1][1]
    assert payload["ok"] is True and payload["due"][0]["id"] == s["id"]

    # 2) 窗口关闭：不消费、不入队
    win._closing = True
    win._enqueue_link_urls = lambda urls, **kw: win.enqueued.append((list(urls), kw)) or 1
    dh.MainWindow._auto_schedules_done(win, payload)
    assert win.enqueued == []
    row = auto.load_schedules(root)[0]
    assert row["enabled"] is True and float(row.get("last_run") or 0) == 0
    win._closing = False

    # 3) 入队返回 0：计划保持可触发并显示错误
    win._enqueue_link_urls = lambda urls, **kw: 0
    dh.MainWindow._auto_schedules_done(win, payload)
    row = auto.load_schedules(root)[0]
    assert row["enabled"] is True and float(row.get("last_run") or 0) == 0
    assert win.enqueued == [] and any("入队失败" in x for x in win.lbl_calls), win.lbl_calls

    # 4) 入队抛异常：计划保持可触发
    def boom(*a, **k):
        raise RuntimeError("queue broken")

    win._enqueue_link_urls = boom
    dh.MainWindow._auto_schedules_done(win, payload)
    row = auto.load_schedules(root)[0]
    assert row["enabled"] is True and float(row.get("last_run") or 0) == 0
    assert any("queue broken" in x for x in win.lbl_calls), win.lbl_calls

    # 5) 正常入队：此时才消费一次性计划
    ok_calls = []
    win._enqueue_link_urls = lambda urls, **kw: (ok_calls.append((list(urls), kw)), 1)[1]
    dh.MainWindow._auto_schedules_done(win, payload)
    assert len(ok_calls) == 1 and ok_calls[0][0] == [url]
    assert ok_calls[0][1].get("prevalidated") is True
    row = auto.load_schedules(root)[0]
    assert row["enabled"] is False and float(row["last_run"]) > 0
    assert auto.schedule_due(row, now=now + 1) is False


def test_p3_02_concurrent_edit_between_validate_and_enqueue_is_not_stale_triggered(tmp_path, monkeypatch):
    root = str(tmp_path / "auto4")
    monkeypatch.setenv("DY_CAPTURE_ROOT", root)
    auto.add_schedule({"url": "https://example.com/before-edit.mp4",
                       "at": "2020-01-01 00:00", "repeat": "once",
                       "title": "edit", "ssrf_strict": True}, root=root)
    now = time.time() + 120
    monkeypatch.setattr(ssrf_guard, "url_error", lambda *a, **k: "")
    win = _sched_win()
    emitted = []
    win.bridge = types.SimpleNamespace(sig=types.SimpleNamespace(
        emit=lambda kind, payload: emitted.append((kind, payload))))
    dh.MainWindow._auto_sched_worker(win, now, [], [])
    payload = emitted[-1][1]
    # 校验后用户修改了同一计划的 URL：GUI 乐观复核必须拒绝旧快照，不能把旧 URL 入队
    items = auto.load_schedules(root)
    items[0]["url"] = "https://example.com/after-edit.mp4"
    auto.save_schedules(items, root=root)
    enq = []
    win._enqueue_link_urls = lambda urls, **kw: (enq.append(list(urls)), len(urls))[1]
    dh.MainWindow._auto_schedules_done(win, payload)
    assert enq == []
    row = auto.load_schedules(root)[0]
    assert row["url"] == "https://example.com/after-edit.mp4"
    assert row["enabled"] is True and float(row.get("last_run") or 0) == 0


def test_p3_02_existing_queue_duplicate_is_satisfied_without_double_queue(tmp_path, monkeypatch):
    root = str(tmp_path / "auto5")
    monkeypatch.setenv("DY_CAPTURE_ROOT", root)
    auto.add_schedule({"url": "https://example.com/dupe.mp4",
                       "at": "2020-01-01 00:00", "repeat": "once",
                       "title": "dupe", "ssrf_strict": True}, root=root)
    now = time.time() + 120
    monkeypatch.setattr(ssrf_guard, "url_error", lambda *a, **k: "")
    win = _sched_win()
    win._link_known_keys = lambda: {"https://example.com/dupe.mp4"}
    emitted = []
    win.bridge = types.SimpleNamespace(sig=types.SimpleNamespace(
        emit=lambda kind, payload: emitted.append((kind, payload))))
    dh.MainWindow._auto_sched_worker(win, now, [], [])
    called = []
    win._enqueue_link_urls = lambda urls, **kw: called.append(list(urls)) or len(urls)
    dh.MainWindow._auto_schedules_done(win, emitted[-1][1])
    assert called == []
    row = auto.load_schedules(root)[0]
    assert row["enabled"] is False and float(row["last_run"]) > 0


# ----------------------------------------------------------------------
# P3-03：DNS 超时有界线程池、同主机合并在途查询、池满严格失败关闭
# ----------------------------------------------------------------------
def _wait_dns_idle(limit=3.0):
    deadline = time.time() + limit
    while time.time() < deadline:
        with ssrf_guard._DNS_LOCK:
            if not ssrf_guard._DNS_JOBS:
                return True
        time.sleep(0.02)
    return False


def test_p3_03_dns_thread_pool_bounded_and_saturated_fails_closed(monkeypatch):
    release = threading.Event()
    calls = []
    lock = threading.Lock()

    def slow(host, port):
        with lock:
            calls.append((host, port))
        release.wait(5.0)
        return [ipaddress.ip_address("93.184.216.34")]

    monkeypatch.setattr(ssrf_guard, "_resolve_host", slow)
    base_threads = sum(1 for t in threading.enumerate() if t.name == "vcg-dns-resolve")
    n = ssrf_guard.DNS_MAX_WORKERS + 6
    try:
        for i in range(n):
            t0 = time.time()
            err = ssrf_guard.url_error("https://host%d.example/slow.mp4" % i,
                                       allow_private=False, strict_dns=True, dns_timeout=0.05)
            elapsed = time.time() - t0
            assert err == "url target resolution timed out", err
            assert elapsed < 0.8, elapsed
        now_threads = sum(1 for t in threading.enumerate() if t.name == "vcg-dns-resolve")
        assert now_threads <= ssrf_guard.DNS_MAX_WORKERS, now_threads
        assert now_threads - base_threads <= ssrf_guard.DNS_MAX_WORKERS
        # 池满后不再启动新线程，也不再提交新的底层解析
        assert len(calls) <= ssrf_guard.DNS_MAX_WORKERS, len(calls)
        # 非严格模式保持原有“超时放行”设计
        err2 = ssrf_guard.url_error("https://another.example/x.mp4", allow_private=True,
                                    strict_dns=False, dns_timeout=0.03)
        assert err2 == ""
    finally:
        release.set()
        assert _wait_dns_idle(4.0)
    # 释放后复用已有守护线程，继续多次查询线程数不增长
    before = sum(1 for t in threading.enumerate() if t.name == "vcg-dns-resolve")
    for i in range(5):
        assert ssrf_guard.url_error("https://fast%d.example/f.mp4" % i,
                                    allow_private=False, strict_dns=True,
                                    dns_timeout=1.0) == ""
    after = sum(1 for t in threading.enumerate() if t.name == "vcg-dns-resolve")
    assert after <= ssrf_guard.DNS_MAX_WORKERS and after <= max(before, ssrf_guard.DNS_MAX_WORKERS)
    assert _wait_dns_idle(3.0)


def test_p3_03_same_host_inflight_lookup_is_coalesced(monkeypatch):
    release = threading.Event()
    calls = []
    lock = threading.Lock()
    entered = threading.Event()

    def slow(host, port):
        with lock:
            calls.append((host, port))
            entered.set()
        release.wait(3.0)
        return [ipaddress.ip_address("93.184.216.34")]

    monkeypatch.setattr(ssrf_guard, "_resolve_host", slow)
    errs = []

    def one(idx):
        errs.append(ssrf_guard.url_error("https://same-host.example/%d.mp4" % idx,
                                         allow_private=False, strict_dns=True,
                                         dns_timeout=2.0))

    try:
        ths = [threading.Thread(target=one, args=(i,)) for i in range(3)]
        for th in ths:
            th.start()
        assert entered.wait(1.5)
        time.sleep(0.15)  # 其余线程已加入等待同一在途查询
        release.set()
        for th in ths:
            th.join(3.0)
            assert not th.is_alive()
        assert errs == ["", "", ""], errs
        assert len(calls) == 1, calls
        assert _wait_dns_idle(2.0)
    finally:
        release.set()
        _wait_dns_idle(2.0)