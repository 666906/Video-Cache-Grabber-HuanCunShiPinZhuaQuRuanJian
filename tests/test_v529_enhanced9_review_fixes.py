# -*- coding: utf-8 -*-
"""enhanced8 审查报告回归修复（enhanced9）：P1-01 / P3-01 / P3-02 / P3-03。"""
from __future__ import annotations

import json
import threading
import time
import types

import automation as auto
import douyin_helper as dh
import proxy_router
import ssrf_guard
import task_store
import uninstall_core as uc


# ----------------------------------------------------------------------
# P1-01：任务持久化保留 ssrf_strict，恢复/重试/暂停继续链路不丢严格标记
# ----------------------------------------------------------------------
def test_p1_01_task_store_persists_normalizes_and_never_downgrades_strict(tmp_path):
    task_store.set_root(str(tmp_path / "capture"))
    tid = task_store.new_task_id("link")
    task_store.update_task(tid, source="link", kind="link", url="https://example.com/a.mp4",
                           status="queued", ssrf_strict=True, title="strict")
    row = task_store.get_task(tid)
    assert row["ssrf_strict"] is True

    tid2 = task_store.new_task_id("link")
    task_store.update_task(tid2, source="link", kind="link", url="https://example.com/b.mp4",
                           status="queued", ssrf_strict="false")
    assert task_store.get_task(tid2)["ssrf_strict"] is False
    task_store.update_task(tid2, ssrf_strict="yes")
    assert task_store.get_task(tid2)["ssrf_strict"] is True
    task_store.update_task(tid2, ssrf_strict="1")
    assert task_store.get_task(tid2)["ssrf_strict"] is True

    # 一般字段更新不丢标记；显式尝试降级也会被阻止（严格属性单调）
    task_store.update_task(tid, status="paused", detail="paused")
    assert task_store.get_task(tid)["ssrf_strict"] is True
    task_store.update_task(tid, ssrf_strict=False)
    assert task_store.get_task(tid)["ssrf_strict"] is True


def _fake_link_win(**attrs):
    win = types.SimpleNamespace(**attrs)
    win._link_item_media = types.MethodType(dh.MainWindow._link_item_media, win)
    win._link_queue_key = types.MethodType(dh.MainWindow._link_queue_key, win)
    win._link_known_keys = lambda: set()
    win._link_known_urls = lambda: []
    win._link_task_media_item = lambda _t: None
    win._sync_persist_queue = lambda *a, **k: None
    win._update_link_queue_ui = lambda: None
    win._link_pump = lambda: None
    win._task_upsert_safe = lambda tid, **fields: win.task_calls.append((tid, fields))
    win.task_calls = []
    return win


def test_p1_01_restore_queued_link_task_from_db_preserves_ssrf_strict(tmp_path, monkeypatch):
    root = str(tmp_path / "capture")
    monkeypatch.setenv("DY_CAPTURE_ROOT", root)
    task_store.set_root(root)
    auto.save_queue([], root=root)
    tid = task_store.new_task_id("link")
    url = "https://example.com/restore-strict.mp4"
    task_store.update_task(tid, source="link", kind="link", url=url, status="queued",
                           title="queued strict", ssrf_strict=True, run_id="run-x")
    win = _fake_link_win(cfg={"language": "zh", "task_center": True},
                         _link_queue=[], _link_paused={}, _link_active=None,
                         pending=[])
    win._task_store_enabled = lambda: True
    win._task_upsert_safe = lambda tid, **fields: win.task_calls.append((tid, fields))
    win._reconcile_link_tasks_after_restore = lambda **kw: None
    win.set_msg = lambda *a, **k: None

    def _capture_mixed(jobs, **kw):
        win.pending.extend(jobs)
        return len(jobs)
    win._enqueue_mixed_jobs = _capture_mixed
    dh.MainWindow._restore_link_queue(win)
    matched = [j for j in win.pending if j.get("url") == url]
    assert matched and matched[0].get("ssrf_strict") is True, win.pending


def test_p1_01_pause_resume_and_retry_keep_ssrf_strict():
    item = {"seq": 1, "url": "https://example.com/p.mp4", "task_id": "t-strict",
            "run_id": "r1", "ssrf_strict": True, "cancel": threading.Event(),
            "proc_holder": {}, "site": "example.com", "priority": "normal"}
    win = _fake_link_win(_link_queue=[item], _link_paused={}, _link_active=None,
                         dl_running=False, cfg={"language": "zh"}, _link_seq=0,
                         txt_dl=types.SimpleNamespace(append=lambda *a: None))
    dh.MainWindow._pause_link_task(win, "t-strict")
    assert win.task_calls[-1][1].get("ssrf_strict") is True
    assert "t-strict" in win._link_paused
    # 清空队列断言，确保 resume 从 _link_paused 恢复并继续携带 strict
    dh.MainWindow._resume_link_task(win, "t-strict")
    assert win.task_calls[-1][1].get("ssrf_strict") is True
    assert win._link_queue and win._link_queue[0].get("ssrf_strict") is True

    task = {"id": "t-fail", "source": "link", "url": "https://example.com/retry.mp4",
            "status": "failed", "ssrf_strict": True, "run_id": "r2"}
    row = {"task_id": "t-fail", "task_ids": ["t-fail"], "status": "failed", "has_task": True,
           "url": task["url"]}
    captured = []
    win2 = _fake_link_win(_hub_selected_rows=lambda: [row],
                          _hub_task_rows={"t-fail": task},
                          _link_task_media_item=lambda _t: None,
                          _hub_pick_url=lambda r: r.get("url"),
                          _auto_save_running=lambda: False,
                          set_msg=lambda *a, **k: None,
                          refresh_downloads=lambda **k: None)
    win2._link_queue = []
    win2._link_paused = {}
    win2._link_active = None
    win2._enqueue_mixed_jobs = lambda jobs, **kw: (captured.extend(jobs), len(jobs))[1]
    def _fake_requeue_link(task, row=None):
        job = {"url": task.get("url") or "", "task_hint": dict(task)}
        if task.get("ssrf_strict"):
            job["ssrf_strict"] = True
        captured.append(job)
        return True
    win2._hub_requeue_link_task = _fake_requeue_link
    win2._hub_set_action_feedback = lambda *a, **k: None
    # retry_selected_hub_rows 的 _old_failed_ids 会读取 _hub_task_rows / live ids
    task_store.set_root(str(__import__("pathlib").Path(__import__("tempfile").gettempdir()) /
                            ("vcg_test_retry_" + str(time.time_ns()))))
    dh.MainWindow.retry_selected_hub_rows(win2)
    assert captured and captured[0].get("url") == task["url"]
    assert captured[0].get("ssrf_strict") is True


def test_p1_01_interrupted_downloading_and_paused_restore_keep_strict(tmp_path, monkeypatch):
    root = str(tmp_path / "capture")
    monkeypatch.setenv("DY_CAPTURE_ROOT", root)
    task_store.set_root(root)
    auto.save_queue([], root=root)
    tid_down = task_store.new_task_id("link")
    task_store.update_task(tid_down, source="link", kind="link",
                           url="https://example.com/interrupted.mp4", status="downloading",
                           title="downloading strict", ssrf_strict=True, run_id="run-down")
    tid_paused = task_store.new_task_id("link")
    task_store.update_task(tid_paused, source="link", kind="link",
                           url="https://example.com/paused.mp4", status="paused",
                           title="paused strict", ssrf_strict=True, run_id="run-paused")
    captured = []
    win = _fake_link_win(cfg={"language": "zh", "task_center": True,
                              "auto_resume_failed": True, "auto_resume_max": 5},
                         _link_queue=[], _link_paused={}, _link_active=None, pending=[])
    win._task_store_enabled = lambda: True
    win._task_upsert_safe = lambda tid, **fields: task_store.update_task(tid, **fields)
    win._reconcile_link_tasks_after_restore = lambda **kw: None
    win.set_msg = lambda *a, **k: None
    win._enqueue_mixed_jobs = lambda jobs, **kw: (captured.extend(jobs), len(jobs))[1]
    dh.MainWindow._restore_link_queue(win)
    # 中断的 downloading 变 failed 且严格标记不丢；暂停行恢复为 paused 队列项也带 strict
    row_down = task_store.get_task(tid_down)
    assert row_down["status"] == "failed" and row_down["ssrf_strict"] is True, row_down
    assert win._link_paused[tid_paused].get("ssrf_strict") is True
    dh.MainWindow._resume_link_task(win, tid_paused)
    assert win._link_queue and win._link_queue[0].get("ssrf_strict") is True
    row_paused = task_store.get_task(tid_paused)
    assert row_paused["status"] == "queued" and row_paused["ssrf_strict"] is True, row_paused

    # 失败自动重试：从持久化任务库重建 job 时保留 strict
    captured.clear()
    win._enqueue_mixed_jobs = lambda jobs, **kw: (captured.extend(jobs), len(jobs))[1]
    dh.MainWindow._auto_resume_failed_once(win)
    matched = [j for j in captured if j.get("url") == "https://example.com/interrupted.mp4"]
    assert matched and matched[0].get("ssrf_strict") is True, captured


# ----------------------------------------------------------------------
# P3-01：卸载器只拦截“保存目录位于本次确实要删除的目录内”
# ----------------------------------------------------------------------
def _uninstall_app(tmp_path, name="app"):
    app = tmp_path / name
    app.mkdir(parents=True)
    (app / "缓存视频抓取软件.exe").write_bytes(b"MZ-fake")
    return app


def _uninstall_data(path, raw=b"test-cert"):
    path.mkdir(parents=True)
    (path / "mitmproxy").mkdir()
    (path / "mitmproxy" / "mitmproxy-ca-cert.cer").write_bytes(raw)
    (path / "config.json").write_text('{"language":"zh"}', encoding="utf-8")
    return path


def _patch_uninstall_noop(monkeypatch):
    monkeypatch.setattr(uc, "_cert_reg_installed", lambda store, thumb: False)
    monkeypatch.setattr(uc, "_delete_cert_in_store", lambda store, thumb: (False, "absent"))
    monkeypatch.setattr(uc, "is_cert_installed_anywhere", lambda thumb: False)
    monkeypatch.setattr(uc, "find_processes_under", lambda root: [])
    monkeypatch.setattr(uc, "terminate_app_processes", lambda root, **k: ([], []))
    monkeypatch.setattr(uc, "restore_network_via_engine",
                        lambda *a, **k: {"ok": True, "skipped": True, "message": ""})


def test_p3_01_save_dir_parent_of_app_and_data_allowed_with_notice(tmp_path, monkeypatch):
    app = _uninstall_app(tmp_path)
    data = _uninstall_data(tmp_path / "DouyinVideoHelper")
    saved = tmp_path / "keep_parent_saved.mp4"
    saved.write_bytes(b"precious")
    (data / "config.json").write_text(
        json.dumps({"language": "zh", "save_dir": str(tmp_path)}, ensure_ascii=False),
        encoding="utf-8")
    _patch_uninstall_noop(monkeypatch)
    result = uc.perform_uninstall(str(app), str(data), delete_data=False)
    assert result["ok"] is True, result
    assert not app.exists()
    assert saved.read_bytes() == b"precious"
    assert any("上级目录" in w and "不会删除保存目录" in w for w in result["warnings"]), result["warnings"]


def test_p3_01_save_dir_inside_data_without_delete_data_allowed(tmp_path, monkeypatch):
    app = _uninstall_app(tmp_path)
    data = _uninstall_data(tmp_path / "DouyinVideoHelper")
    videos = data / "videos"
    videos.mkdir()
    keep = videos / "keep.mp4"
    keep.write_bytes(b"precious")
    (data / "config.json").write_text(
        json.dumps({"language": "zh", "save_dir": str(videos)}, ensure_ascii=False), encoding="utf-8")
    _patch_uninstall_noop(monkeypatch)
    result = uc.perform_uninstall(str(app), str(data), delete_data=False)
    assert result["ok"] is True, result
    assert not app.exists()
    assert data.exists() and keep.read_bytes() == b"precious"
    assert any("本次未选择删除数据" in w for w in result["warnings"]), result["warnings"]


def test_p3_01_data_dir_inside_app_aborts_even_with_external_save_dir(tmp_path, monkeypatch):
    app = _uninstall_app(tmp_path)
    data = _uninstall_data(app / "runtime_data")
    videos = tmp_path / "Videos"
    videos.mkdir()
    keep = videos / "keep.mp4"
    keep.write_bytes(b"precious")
    (data / "config.json").write_text(
        json.dumps({"language": "zh", "save_dir": str(videos)}, ensure_ascii=False), encoding="utf-8")
    _patch_uninstall_noop(monkeypatch)
    result = uc.perform_uninstall(str(app), str(data), delete_data=False)
    assert result["ok"] is False
    assert any("包含关系" in e for e in result["errors"]), result["errors"]
    assert app.exists() and data.exists()
    assert keep.read_bytes() == b"precious"
    assert result["app_dir_removed"] is False


def test_p3_01_conflict_helper_only_flags_dirs_actually_deleted(tmp_path):
    app = str(tmp_path / "app")
    data = str(tmp_path / "data")
    videos = str(tmp_path / "data" / "videos")
    assert uc._save_dir_conflict([("save_dir", str(tmp_path))], app_dir=app, data_dir=data,
                                 delete_data=True) == ""
    assert uc._save_dir_conflict([("save_dir", videos)], app_dir=app, data_dir=data,
                                 delete_data=False) == ""
    assert "包含关系" in uc._save_dir_conflict([("save_dir", videos)], app_dir=app,
                                              data_dir=data, delete_data=True)
    assert "包含关系" in uc._save_dir_conflict([("save_dir", app)], app_dir=app,
                                              data_dir=data, delete_data=False)
    # 数据目录嵌套在软件目录内仍属危险包含关系（审查报告 P3-01 修复建议明确要求中止）
    assert "包含关系" in uc._save_dir_conflict([], app_dir=app,
                                              data_dir=str(tmp_path / "app" / "runtime_data"),
                                              delete_data=False)


# ----------------------------------------------------------------------
# P3-02：严格代理 IPv6 origin-form / 上游 absolute-form authority 方括号
# ----------------------------------------------------------------------
class _FakeSock:
    def __init__(self):
        self.sent = []
        self.closed = False

    def sendall(self, data):
        self.sent.append(bytes(data))

    def close(self):
        self.closed = True


def test_p3_02_format_authority_and_proxy_router_url_ipv6():
    assert proxy_router._format_host_literal("2001:4860:4860::8888") == "[2001:4860:4860::8888]"
    assert proxy_router._format_host_literal("[2001:4860:4860::8888]") == "[2001:4860:4860::8888]"
    assert proxy_router._format_authority("2001:4860:4860::8888", 8080) == "[2001:4860:4860::8888]:8080"
    assert proxy_router._format_authority("2001:4860:4860::8888", 80,
                                          omit_default_port=True) == "[2001:4860:4860::8888]"
    obj = types.SimpleNamespace(_server=types.SimpleNamespace(server_address=("::1", 12345, 0, 0)))
    assert proxy_router.ProxyRouter.url.fget(obj) == "http://[::1]:12345"


class _StrictRouterStub:
    strict_ssrf = True
    upstream = None
    fallback_direct = False

    def __init__(self):
        self.validated = []
        self.pinned = []
        self.routes = []
        self.upstream_conns = 0

    def strict_validate(self, target):
        self.validated.append(target)
        err, info = ssrf_guard.validate_target(target, allow_private=False, strict_dns=True)
        return err, info

    def should_use_upstream(self, host):
        return False

    def _note_route(self, *args):
        self.routes.append(args)

    def _connect_pinned(self, ips, port):
        self.pinned.append((list(ips), port))
        return _FakeSock()

    def _connect(self, host, port):
        raise AssertionError("strict mode must use pinned IP")


def _make_handler(router):
    errs = []
    handler = types.SimpleNamespace(
        server=types.SimpleNamespace(router=router),
        request=_FakeSock(),
        _send_error=lambda code, reason: errs.append((code, reason)),
    )
    handler.errs = errs
    return handler


def test_p3_02_strict_origin_form_ipv6_host_validates_and_connects(monkeypatch):
    monkeypatch.setattr(proxy_router, "_relay", lambda *a, **k: None)
    router = _StrictRouterStub()
    handler = _make_handler(router)
    headers = [("Host", "[2001:4860:4860::8888]:8080")]
    proxy_router._RouterHandler._handle_http(
        handler, handler.request, "GET", "/v.mp4", "HTTP/1.1", headers, b"")
    assert router.validated == ["http://[2001:4860:4860::8888]:8080/v.mp4"], router.validated
    assert "invalid url" not in router.validated[0]
    assert router.pinned == [(["2001:4860:4860::8888"], 8080)], router.pinned
    assert handler.errs == []


def test_p3_02_strict_absolute_form_ipv6_target_accepted(monkeypatch):
    monkeypatch.setattr(proxy_router, "_relay", lambda *a, **k: None)
    router = _StrictRouterStub()
    handler = _make_handler(router)
    target = "http://[2001:4860:4860::8888]:8080/abs.mp4?x=1"
    headers = [("Host", "[2001:4860:4860::8888]:8080")]
    proxy_router._RouterHandler._handle_http(
        handler, handler.request, "GET", target, "HTTP/1.1", headers, b"")
    assert router.validated == [target], router.validated
    assert router.pinned == [(["2001:4860:4860::8888"], 8080)], router.pinned
    assert handler.errs == []


def test_p3_02_strict_upstream_absolute_form_ipv6_bracketed(monkeypatch):
    monkeypatch.setattr(proxy_router, "_relay", lambda *a, **k: None)
    router = _StrictRouterStub()
    router.upstream = {"scheme": "http", "auth": ""}
    router.should_use_upstream = lambda host: True
    out_sock = _FakeSock()
    router._connect_upstream = lambda: out_sock
    handler = _make_handler(router)
    headers = [("Host", "[2001:4860:4860::8888]:8080")]
    proxy_router._RouterHandler._handle_http(
        handler, handler.request, "GET", "/v.mp4", "HTTP/1.1", headers, b"")
    assert router.validated == ["http://[2001:4860:4860::8888]:8080/v.mp4"], router.validated
    assert out_sock.sent
    first_line = out_sock.sent[0].split(b"\r\n", 1)[0].decode("latin-1")
    assert first_line.startswith("GET http://[2001:4860:4860::8888]:8080/v.mp4 HTTP/1.1"), first_line
    text = out_sock.sent[0].decode("latin-1")
    assert "Host: [2001:4860:4860::8888]:8080" in text
    assert handler.errs == []


# ----------------------------------------------------------------------
# P3-03：DNS 超时、后台计划校验/入队回滚、严格链接后台预检
# ----------------------------------------------------------------------
def test_p3_03_dns_timeout_fails_closed_in_strict_but_not_lenient(monkeypatch):
    release = threading.Event()

    def slow(host, port):
        release.wait(2.0)
        return []

    monkeypatch.setattr(ssrf_guard, "_resolve_host", slow)
    t0 = time.time()
    err = ssrf_guard.url_error("https://slow.example/v.mp4", allow_private=False,
                               strict_dns=True, dns_timeout=0.15)
    elapsed = time.time() - t0
    assert err == "url target resolution timed out", err
    assert elapsed < 1.0, elapsed
    release.set()
    t0 = time.time()
    err2 = ssrf_guard.url_error("https://slow.example/v.mp4", allow_private=True,
                                strict_dns=False, dns_timeout=0.15)
    assert err2 == ""
    assert time.time() - t0 < 1.0


def test_p3_03_collect_and_restore_history_exact_rollback(tmp_path):
    root = str(tmp_path / "auto")
    s1 = auto.add_schedule({"url": "https://example.com/one.mp4", "at": "2020-01-01 00:00",
                            "repeat": "once", "title": "one"}, root=root)
    s2 = auto.add_schedule({"url": "https://example.com/two.mp4", "at": "2020-01-01 00:00",
                            "repeat": "daily", "title": "two"}, root=root)
    now = time.time() + 120
    history = []
    due = auto.collect_due_schedules(now=now, root=root, validator=lambda _s: "", history=history)
    assert {x["id"] for x in due} == {s1["id"], s2["id"]}
    assert len(history) == 2
    rows = {x["id"]: x for x in auto.load_schedules(root)}
    assert rows[s1["id"]]["enabled"] is False and rows[s2["id"]]["enabled"] is True
    assert auto.restore_consumed_schedules(history, root=root) == 2
    rows = {x["id"]: x for x in auto.load_schedules(root)}
    assert rows[s1["id"]]["enabled"] is True
    assert float(rows[s1["id"]].get("last_run") or 0) == 0
    assert float(rows[s2["id"]].get("last_run") or 0) == 0
    # 同一 history 再次回滚不得覆盖后续新的消费
    due2 = auto.collect_due_schedules(now=now + 60, root=root, validator=lambda _s: "",
                                      history=[])
    assert len(due2) == 2
    assert auto.restore_consumed_schedules(history, root=root) == 0


def _sched_win():
    win = types.SimpleNamespace(
        cfg={"schedule_enabled": True, "watch_enabled": False},
        _closing=False,
        _link_queue=[],
        dl_running=False,
        busy=False,
        task_calls=[],
        lbl_calls=[],
        txt_calls=[],
        msgs=[],
        enqueued=[],
        lbl_sched_msg=types.SimpleNamespace(setText=lambda s: win.lbl_calls.append(s)),
        txt_dl=types.SimpleNamespace(append=lambda s: win.txt_calls.append(s)),
    )
    win.set_msg = lambda msg, **kw: win.msgs.append((msg, kw))
    win._refresh_schedules_ui = lambda: None
    return win


def test_p3_03_auto_tick_enqueue_failure_rolls_back_schedule_and_shows_error(tmp_path, monkeypatch):
    root = str(tmp_path / "auto")
    monkeypatch.setenv("DY_CAPTURE_ROOT", root)
    s = auto.add_schedule({"url": "https://example.com/fail-queue.mp4",
                           "at": "2020-01-01 00:00", "repeat": "once",
                           "title": "once-fail"}, root=root)
    win = _sched_win()
    win.tree_schedules = object()

    def boom(*a, **k):
        raise RuntimeError("queue broken")

    win._enqueue_link_urls = boom
    dh.MainWindow._auto_tick(win)
    row = [x for x in auto.load_schedules(root) if x["id"] == s["id"]][0]
    assert row["enabled"] is True and float(row.get("last_run") or 0) == 0, row
    assert any("回滚" in x and "queue broken" in x for x in win.lbl_calls), win.lbl_calls
    assert any("queue broken" in x for x in win.txt_calls), win.txt_calls


def test_p3_03_rejected_schedule_visible_and_auto_tick_defers_strict_off_gui(tmp_path, monkeypatch):
    root = str(tmp_path / "auto")
    monkeypatch.setenv("DY_CAPTURE_ROOT", root)
    s = auto.add_schedule({"url": "http://127.0.0.1:18080/blocked.m3u8",
                           "at": "2020-01-01 00:00", "repeat": "once",
                           "title": "blocked-strict", "ssrf_strict": True}, root=root)
    win = _sched_win()
    # 被拒绝的计划通过 payload 进入 UI 提示，不消耗计划
    dh.MainWindow._complete_due_schedules(win, {
        "ok": True, "due": [], "history": [],
        "rejected": [{"schedule": s, "error": "url target is not allowed (local/private host)"}],
    })
    assert any("跳过" in x and "blocked-strict" in x for x in win.lbl_calls), win.lbl_calls
    row = auto.load_schedules(root)[0]
    assert row["enabled"] is True and float(row.get("last_run") or 0) == 0

    # 严格到期计划在 _auto_tick 中不得在 GUI 线程同步调用 url_error/getaddrinfo
    started = []

    class _CaptureThread:
        def __init__(self, target=None, args=(), daemon=None, name=None):
            self.target = target
            self.args = args
            self.name = name
            started.append(self)

        def start(self):
            pass

    def no_sync_dns(*a, **k):
        raise AssertionError("GUI thread must not call strict DNS validation")

    monkeypatch.setattr(dh.threading, "Thread", _CaptureThread)
    monkeypatch.setattr(ssrf_guard, "url_error", no_sync_dns)
    dh.MainWindow._auto_tick(win)
    assert len(started) == 1 and started[0].name == "vcg-schedule-validate"
    row = auto.load_schedules(root)[0]
    assert row["enabled"] is True and float(row.get("last_run") or 0) == 0
    assert win.enqueued == []


def test_p3_03_auto_sched_worker_validates_once_and_enqueues_prevalidated(tmp_path, monkeypatch):
    root = str(tmp_path / "auto")
    monkeypatch.setenv("DY_CAPTURE_ROOT", root)
    url = "https://example.com/strict-once.mp4"
    s = auto.add_schedule({"url": url, "at": "2020-01-01 00:00", "repeat": "once",
                           "title": "strict-once", "ssrf_strict": True}, root=root)
    win = _sched_win()
    emitted = []
    win.bridge = types.SimpleNamespace(sig=types.SimpleNamespace(
        emit=lambda kind, payload: emitted.append((kind, payload))))
    called = []

    def fake_url_error(u, allow_private=False, strict_dns=True, **kw):
        called.append((u, allow_private, strict_dns))
        return ""

    monkeypatch.setattr(ssrf_guard, "url_error", fake_url_error)
    history = []
    rejected = []
    dh.MainWindow._auto_sched_worker(win, time.time() + 60, history, rejected)
    assert emitted and emitted[-1][0] == "auto_schedules_done"
    payload = emitted[-1][1]
    assert payload["ok"] is True and [x["id"] for x in payload["due"]] == [s["id"]]
    # enhanced10：后台线程只校验候选，绝不提前消费计划（信号丢失也不丢计划）
    assert history == [] and rejected == []
    row_before = auto.load_schedules(root)[0]
    assert row_before["enabled"] is True and float(row_before.get("last_run") or 0) == 0

    win._enqueue_link_urls = lambda urls, **kw: win.enqueued.append((list(urls), kw))
    dh.MainWindow._auto_schedules_done(win, payload)
    assert len(win.enqueued) == 1
    urls, kw = win.enqueued[0]
    assert urls == [url] and kw.get("prevalidated") is True
    assert kw.get("strict_by_url") == {url: True}
    # 只校验了一次（worker 内），入队与 GUI 回调均未再次调用 url_error/DNS
    assert called == [(url, False, True)], called
    row = auto.load_schedules(root)[0]
    assert row["enabled"] is False and float(row["last_run"]) > 0


def test_p3_03_worker_rejects_without_consuming_and_shows_visible_error(tmp_path, monkeypatch):
    root = str(tmp_path / "auto")
    monkeypatch.setenv("DY_CAPTURE_ROOT", root)
    s = auto.add_schedule({"url": "https://slow.example/strict.mp4",
                           "at": "2020-01-01 00:00", "repeat": "once",
                           "title": "slow-strict", "ssrf_strict": True}, root=root)
    win = _sched_win()
    emitted = []
    win.bridge = types.SimpleNamespace(sig=types.SimpleNamespace(
        emit=lambda kind, payload: emitted.append((kind, payload))))
    monkeypatch.setattr(ssrf_guard, "url_error",
                        lambda *a, **k: "url target resolution timed out")
    history = []
    rejected = []
    dh.MainWindow._auto_sched_worker(win, time.time() + 60, history, rejected)
    payload = emitted[-1][1]
    assert payload["ok"] is True and payload["due"] == []
    assert rejected and rejected[0]["schedule"]["id"] == s["id"]
    assert "resolution timed out" in rejected[0]["error"]
    dh.MainWindow._auto_schedules_done(win, payload)
    assert any("跳过" in x and "slow-strict" in x and "timed out" in x
               for x in win.lbl_calls), win.lbl_calls
    row = auto.load_schedules(root)[0]
    assert row["enabled"] is True and float(row.get("last_run") or 0) == 0
    assert win.enqueued == []


def test_p3_03_gui_enqueue_strict_skips_dns_and_link_pump_prechecks_in_worker(monkeypatch):
    def no_sync_dns(*a, **k):
        raise AssertionError("strict enqueue/pump must not resolve DNS on GUI thread")

    monkeypatch.setattr(ssrf_guard, "url_error", no_sync_dns)
    win = _fake_link_win(
        _closing=False, dl_running=False, cfg={"language": "zh"},
        _link_queue=[], _link_paused={}, _link_active=None, _link_seq=0,
        txt_dl=types.SimpleNamespace(append=lambda *a: None),
        lbl_dl=types.SimpleNamespace(setText=lambda *a: None),
    )
    added = dh.MainWindow._enqueue_link_jobs(
        win, [{"url": "https://example.com/gui-strict.mp4", "ssrf_strict": True}], pump=False)
    assert added == 1 and win._link_queue
    item = win._link_queue[0]
    assert item.get("ssrf_strict") is True and not item.get("_ssrf_prevalidated")

    started = []

    class _CaptureThread:
        def __init__(self, target=None, args=(), daemon=None, name=None):
            self.target = target
            self.args = args
            self.name = name
            started.append(self)

        def start(self):
            pass

    monkeypatch.setattr(dh.threading, "Thread", _CaptureThread)
    dh.MainWindow._link_pump(win)
    assert started and started[0].name == "link-ssrf-check"
    assert started[0].args[0] is win and started[0].args[1] is item
    assert win._link_queue and item.get("_ssrf_validating") is True

    # 预检通过后才进入原有下载线程；拒绝时从队列移除并把任务标失败且 UI 可见
    emitted = []
    win.bridge = types.SimpleNamespace(sig=types.SimpleNamespace(
        emit=lambda kind, payload: emitted.append((kind, payload))))
    monkeypatch.setattr(ssrf_guard, "url_error", lambda *a, **k: "")
    dh.MainWindow._link_precheck_worker(win, item)
    _it, err = emitted[-1][1]
    assert _it is item and err == ""

    started2 = []
    monkeypatch.setattr(dh.threading, "Thread", _CaptureThread)
    started = started2
    win.dl_running = False
    dh.MainWindow._apply_link_precheck_result(win, item, "")
    assert win._link_queue == []
    assert item.get("_ssrf_prevalidated") is True
    assert started2 and started2[0].name.startswith("link-dl-")
    # 阻止真实 worker 继续（捕获线程未启动，无需清理）

    # 拒绝路径：直接调用结果处理，验证失败任务与可见日志
    win2 = _fake_link_win(
        _closing=False, dl_running=False, cfg={"language": "zh"},
        _link_queue=[dict(item, _ssrf_prevalidated=False, _ssrf_validating=True)],
        _link_paused={}, _link_active=None, _link_seq=0,
        txt_dl=types.SimpleNamespace(append=lambda s: win2.txt_calls.append(s)),
        txt_calls=[],
        lbl_dl=types.SimpleNamespace(setText=lambda s: win2.lbl_texts.append(s)),
        lbl_texts=[],
    )
    bad = win2._link_queue[0]
    dh.MainWindow._apply_link_precheck_result(win2, bad, "url target resolution timed out")
    assert win2._link_queue == []
    assert win2.task_calls and win2.task_calls[-1][1]["status"] == "failed"
    assert "resolution timed out" in win2.task_calls[-1][1]["err"]
    assert win2.txt_calls and "resolution timed out" in win2.txt_calls[-1]
    assert win2.lbl_texts and "resolution timed out" in win2.lbl_texts[-1]