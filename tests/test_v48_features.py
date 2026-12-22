# -*- coding: utf-8 -*-
"""v4.8.0 功能回归测试：任务中心/逐任务控制、资源过滤、手动入队模式、记录删除、
深度嗅探临时授权与 m3u8 缓存、HLS 修复器离线清单、配置下发。"""
import json
import os
import queue
import time

import pytest

import app_core as core
import browser_addon as ba
import browser_worker as bw
import hls_repair
import resource_filter as rf
import task_store as ts


@pytest.fixture(autouse=True)
def _reset_v48():
    # 重置模块内缓存与 worker 任务控制全局状态，保证每个用例独立
    for d, k, v in ((ts._CACHE, "sig", None), (ts._CACHE, "tasks", {}),
                    (ba._DEEP_ONCE_CACHE, "sig", None), (ba._DEEP_ONCE_CACHE, "map", {}),
                    (ba._M3U8_INDEX_CACHE, "sig", None), (ba._M3U8_INDEX_CACHE, "map", {})):
        d[k] = v
    with ba._LOCK:
        ba._QUEUED.clear()
        ba._QUEUED_AT.clear()
    with bw._CTL_LOCK:
        bw._JOB_CANCEL.clear()
        bw._ACTIVE_PROCS.clear()
        bw._ACTIVE_NORMAL["key"] = ""
        bw._ACTIVE_NORMAL["task_id"] = ""
        bw._PAUSED_TASKS.clear()
        bw._APPROVED_KEYS.clear()
        bw._DEFERRED_JOBS.clear()
        bw._HELD_JOBS.clear()
        bw._JOB_SPECS.clear()
        bw._TASK_ID_BY_JOBKEY.clear()
    while True:
        try:
            bw._MAIN_QUEUE.get_nowait()
        except queue.Empty:
            break
    yield


# ----------------------------------------------------------------------
# 任务存储 task_store
# ----------------------------------------------------------------------
def test_task_store_crud_filter_and_counts():
    tid = ts.new_task_id("deep")
    ts.update_task(tid, source="deep", kind="hls", url="https://example.com/a.m3u8",
                   site="example", title="示例视频", status="queued", progress=0, ts=100.0, updated=100.0)
    ts.update_task(tid, status="downloading", progress=42.5, bytes=1024, updated=101.0)
    t = ts.get_task(tid)
    assert t["status"] == "downloading" and abs(t["progress"] - 42.5) < 1e-6 and t["bytes"] == 1024
    ts.update_task(tid, status="saved", progress=100, file="/tmp/a.mp4", finished=102.0, updated=102.0)
    rows = ts.load_tasks(query="示例", source="deep")
    assert len(rows) == 1 and rows[0]["id"] == tid and rows[0]["status"] == "saved"
    assert ts.load_tasks(status="failed") == []
    counts = ts.task_counts(rows)
    assert counts["saved"] == 1
    assert ts.delete_tasks([tid]) is True
    assert ts.get_task(tid) is None


def test_task_store_unknown_fields_are_dropped():
    tid = ts.new_task_id("t")
    ts.update_task(tid, status="queued", evil="should-drop", progress="oops")
    t = ts.get_task(tid)
    assert "evil" not in t
    # progress 非数字保持默认/被规整为 0，不抛异常
    assert t["progress"] == 0


def test_task_store_commands_roundtrip_and_offset():
    c1 = ts.send_command("cancel", "task-1")
    c2 = ts.send_command("retry", "task-2")
    assert c1 and c2
    off, cmds = ts.read_commands(0)
    assert len(cmds) == 2 and cmds[0]["action"] == "cancel" and cmds[1]["task_id"] == "task-2"
    off2, cmds2 = ts.read_commands(off)
    assert cmds2 == [] and off2 == off
    # 不存在的动作不写命令
    assert ts.send_command("bogus", "task-3") is None
    # worker 读取命令并推进偏移状态
    w1 = ts.read_worker_commands()
    assert [c["action"] for c in w1] == ["cancel", "retry"]
    assert ts.read_worker_commands() == []
    ts.reset_worker_command_offset(0)
    assert len(ts.read_worker_commands()) == 2


def test_task_store_clear_only_terminal_statuses():
    a, b = ts.new_task_id("a"), ts.new_task_id("b")
    ts.update_task(a, status="saved", updated=1.0)
    ts.update_task(b, status="downloading", updated=2.0)
    ts.clear_tasks(list(ts.TERMINAL_STATUSES))
    assert ts.get_task(a) is None
    assert ts.get_task(b) is not None and ts.get_task(b)["status"] == "downloading"


# ----------------------------------------------------------------------
# 资源过滤 resource_filter
# ----------------------------------------------------------------------
def test_resource_filter_suffix_mime_size_and_url_rules():
    rules = rf.normalize_rules({
        "ext_allow": "mp4, m3u8",
        "ext_block": ".jpg;png",
        "mime_allow": "video/",
        "size_min_mb": 1,
        "size_max_mb": 100,
        "url_include": r"/media/",
        "url_exclude": r"advert|/ads/",
    })
    assert rf.check_url("https://cdn.example.com/media/a.mp4", "video/mp4", 5 * 1024 * 1024, rules)[0] is True
    # 后缀不在白名单 / 命中黑名单（resource_filter 返回稳定原因代码）
    ok, why = rf.check_extension_hint("https://cdn.example.com/media/a.webm", "webm", "video/webm", 5 * 1024 * 1024, rules)
    assert ok is False and why == "ext_not_allowed"
    block_only = rf.normalize_rules({"ext_block": ".jpg;png"})
    ok, why = rf.check_extension_hint("https://cdn.example.com/media/a.jpg", "jpg", "image/jpeg", 5 * 1024 * 1024, block_only)
    assert ok is False and why == "ext_blocked"
    # MIME 不匹配
    ok, why = rf.check_url("https://cdn.example.com/media/a.mp4", "image/png", 5 * 1024 * 1024, rules)
    assert ok is False and why == "mime_not_allowed"
    # 大小超出范围
    ok, why = rf.check_url("https://cdn.example.com/media/a.mp4", "video/mp4", 200 * 1024 * 1024, rules)
    assert ok is False and why == "size_too_large"
    assert rf.check_url("https://cdn.example.com/media/a.mp4", "video/mp4", None, rules)[0] is True
    # 排除规则优先
    ok, why = rf.check_url("https://cdn.example.com/media/ads/ad.mp4", "video/mp4", 5 * 1024 * 1024, rules)
    assert ok is False and why == "url_exclude"
    # 包含规则不匹配
    ok, why = rf.check_url("https://cdn.example.com/other/a.mp4", "video/mp4", 5 * 1024 * 1024, rules)
    assert ok is False and why == "url_include"
    # 空规则全部放行
    assert rf.check_url("https://x/y.jpg", "image/jpeg", 10, rf.normalize_rules({}))[0] is True


def test_resource_filter_validate_reports_bad_regex_and_range():
    errs = rf.validate_rules({"url_include": "(unclosed"})
    assert errs and any("正则" in e for e in errs)
    errs = rf.validate_rules({"size_min_mb": 10, "size_max_mb": 5})
    assert errs and any("不能大于" in e for e in errs)
    assert rf.validate_rules({"ext_allow": "mp4, .m3u8"}) == []


def test_resource_filter_roundtrip_file():
    rf.write_rules_file({"ext_block": "jpg", "size_max_mb": 50})
    rules = rf.load_rules()
    assert "jpg" in rules["ext_block"] and abs(rules["size_max_mb"] - 50) < 1e-6
    with open(rf.FILTER_FILE, "r", encoding="utf-8") as f:
        raw = json.load(f)
    assert "ext_block" in raw


# ----------------------------------------------------------------------
# app_core 配置 / 开关 / 记录删除 / 深度嗅探授权
# ----------------------------------------------------------------------
def test_feature_flags_and_config_roundtrip(tmp_path, monkeypatch):
    flags = core.DEFAULT_FEATURE_FLAGS
    for name in ("task_center", "resource_filter", "deep_sniff_cache", "record_management"):
        assert flags.get(name) is True
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["config_path"] = str(tmp_path / "config.json")
    cfg["sniff_queue_mode"] = "manual"
    cfg["capture_ext_block"] = ".jpg, png"
    cfg["capture_size_min_mb"] = 2
    cfg["capture_size_max_mb"] = 20
    cfg["capture_url_exclude"] = r"advert"
    cfg_path = str(tmp_path / "config.json")
    core.save_config(cfg, path=cfg_path)
    loaded = core.load_config(cfg_path)
    assert loaded["sniff_queue_mode"] == "manual"
    assert "jpg" in loaded["capture_ext_block"]
    assert abs(float(loaded["capture_size_min_mb"]) - 2) < 1e-6
    assert loaded["capture_url_exclude"] == "advert"
    assert core.validate_config(cfg) == []
    bad = dict(cfg); bad["sniff_queue_mode"] = "weird"
    assert core.validate_config(bad)
    bad2 = dict(cfg); bad2["capture_url_include"] = "(oops"
    assert core.validate_config(bad2)
    bad3 = dict(cfg); bad3["capture_size_min_mb"] = 50; bad3["capture_size_max_mb"] = 10
    assert core.validate_config(bad3)


def test_save_runtime_settings_partial_and_new_fields():
    rp = os.path.join(core.CAPTURE_ROOT, "runtime_settings.json")
    core.save_runtime_settings({"link_format": "best"})
    with open(rp, "r", encoding="utf-8") as f:
        d = json.load(f)
    assert d == {"link_format": "best"}
    core.save_runtime_settings({"link_format": "h264", "sniff_queue_mode": "manual",
                                "capture_ext_block": "ts,jpg", "capture_size_max_mb": 30})
    with open(rp, "r", encoding="utf-8") as f:
        d = json.load(f)
    assert d["sniff_queue_mode"] == "manual"
    assert "jpg" in d["resource_filter"]["ext_block"]
    assert abs(d["resource_filter"]["size_max_mb"] - 30) < 1e-6
    env = core._worker_env("", "", {"link_format": "h264", "sniff_queue_mode": "manual",
                                    "capture_ext_block": "ts"})
    assert env["DY_SNIFF_QUEUE_MODE"] == "manual"
    rf_env = json.loads(env["DY_RESOURCE_FILTER"])
    assert rf_env["ext_block"] == ["ts"]


def test_delete_capture_records_keeps_files(tmp_path, monkeypatch):
    hist = tmp_path / "history.jsonl"
    vf = tmp_path / "video.mp4"
    vf.write_bytes(b"123")
    recs = [
        {"file": str(vf), "ts": 1, "title": "A", "status": "saved"},
        {"file": str(tmp_path / "b.mp4"), "ts": 2, "title": "B", "status": "failed"},
    ]
    with open(hist, "w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    monkeypatch.setattr(core, "history_path", lambda p=None: str(hist))
    key = core.capture_record_key(recs[0])
    assert core.delete_capture_records([key]) == 1
    lines = [json.loads(x) for x in hist.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(lines) == 1 and lines[0]["title"] == "B"
    assert vf.is_file()
    assert core.delete_capture_records(["nonexistent"]) == 0


def test_arm_deep_sniff_url_and_addon_once_auth():
    ok, host, msg = core.arm_deep_sniff_url("https://Sub.Example.com/watch?v=1", ttl=120)
    assert ok and host == "sub.example.com"
    assert ba._deep_sniff_once_allowed("sub.example.com") is True
    assert ba._deep_sniff_once_allowed("deep.sub.example.com") is True
    assert ba._deep_sniff_once_allowed("example.org") is False
    ok2, _, msg2 = core.arm_deep_sniff_url("http://127.0.0.1:8080/a")
    assert ok2 is False and msg2
    ok3, _, _ = core.arm_deep_sniff_url("not a url")
    assert ok3 is False


# ----------------------------------------------------------------------
# HLS 修复器：cached_m3u8 / playlist_text
# ----------------------------------------------------------------------
def test_hls_repair_uses_cached_playlist_text(monkeypatch, tmp_path):
    calls = {"load": 0, "segment": 0}

    def fake_load(*a, **k):
        calls["load"] += 1
        raise AssertionError("播放列表缓存命中时不应联网重新拉取 m3u8")

    class _StopAtSegments(Exception):
        pass

    def fake_fetcher(*a, **k):
        calls["segment"] += 1
        assert a[0] == "https://cdn.example.com/live/index.m3u8?token=old"
        raise _StopAtSegments("reached-segment-fetch")

    def no_confirm_check(*a, **k):
        return None

    monkeypatch.setattr(hls_repair, "_load_media_playlist", fake_load)
    monkeypatch.setattr(hls_repair, "_SegmentFetcher", fake_fetcher)
    out = tmp_path / "out.mp4"
    cached = "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nseg1.ts\n#EXT-X-ENDLIST\n"
    out_path, err = hls_repair.repair_hls_to_file(
        "https://cdn.example.com/live/index.m3u8?token=old", str(out), headers={}, proxy="",
        playlist_text=cached, work_dir=str(tmp_path), ffmpeg_path="ffmpeg")
    assert calls["load"] == 0 and calls["segment"] == 1
    assert out_path == "" and "reached-segment-fetch" in err
    # 无效缓存正文应当直接判错，且不联网、不进入分片下载
    bad_path, bad_err = hls_repair.repair_hls_to_file(
        "https://cdn.example.com/live/index.m3u8", str(out), headers={}, proxy="",
        playlist_text="not a playlist", work_dir=str(tmp_path), ffmpeg_path="ffmpeg")
    assert bad_path == "" and bad_err and calls["load"] == 0 and calls["segment"] == 1


# ----------------------------------------------------------------------
# 插件：手动模式 / 资源过滤 / m3u8 缓存与 key 线索
# ----------------------------------------------------------------------
def test_addon_manual_mode_sets_hold_and_waiting_task():
    core.save_runtime_settings({"sniff_queue_mode": "manual"})
    ba._FF_CACHE["mtime"] = "init"
    ba._FF_CACHE["flags"] = {}
    key = "manual-key-1"
    ok = ba._enqueue_job(key, "direct", "https://cdn.example.com/v.mp4", site="example", title="手动测试")
    assert ok is True
    job = [j for j in (json.loads(x) for x in open(ba.JOBS, encoding="utf-8") if x.strip()) if j.get("key") == key][0]
    assert job.get("manual_hold") is True
    t = ts.get_task(key)
    assert t is not None and t["status"] == "waiting"


def test_addon_auto_mode_has_no_hold_and_task_queued():
    core.save_runtime_settings({"sniff_queue_mode": "auto"})
    ba._FF_CACHE["mtime"] = "init"
    ba._FF_CACHE["flags"] = {}
    key = "auto-key-1"
    assert ba._enqueue_job(key, "direct", "https://cdn.example.com/v.mp4", site="example", title="自动测试") is True
    job = [j for j in (json.loads(x) for x in open(ba.JOBS, encoding="utf-8") if x.strip()) if j.get("key") == key][0]
    assert "manual_hold" not in job
    t = ts.get_task(key)
    assert t is not None and t["status"] == "queued"


def test_addon_resource_filter_blocks_direct_candidate():
    rf.write_rules_file({"ext_block": "jpg"})
    core.save_runtime_settings({"sniff_queue_mode": "auto", "capture_ext_block": "jpg"})
    ba._FF_CACHE["mtime"] = "init"
    ba._FF_CACHE["flags"] = {}
    key = "filter-key-1"
    ok = ba._enqueue_job(key, "direct", "https://cdn.example.com/pic.jpg", site="example",
                         extra={"content_type": "image/jpeg", "ext": "jpg"})
    assert ok is False
    events = [json.loads(x) for x in open(ba.AUTOLOG, encoding="utf-8") if x.strip()] if os.path.isfile(ba.AUTOLOG) else []
    assert any(e.get("event") == "browser-filtered" and e.get("key") == key for e in events)
    assert ts.get_task(key) is None


def test_addon_m3u8_cache_and_key_clues():
    assert ba._extract_m3u8_key_clues(
        '#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="keys/k1.key"\n#EXT-X-KEY:METHOD=AES-128,URI="/k2.key"\n#EXTINF:4,\na.ts\n'
    ) == ["keys/k1.key", "/k2.key"]
    flow = type("F", (), {"request": type("R", (), {"headers": {"referer": "https://page.example.com/watch"}})()})()
    text = ('#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n'
            '#EXTINF:4,\nseg1.ts\n#EXT-X-ENDLIST\n')
    rec = ba._cache_m3u8_response(flow, "https://cdn.example.com/path/index.m3u8", text.encode(), "https://page.example.com/watch")
    assert rec and os.path.isfile(rec["file"]) and rec["keys"] == ["https://cdn.example.com/path/key.bin"]
    data = open(rec["file"], encoding="utf-8").read()
    assert "https://cdn.example.com/path/seg1.ts" in data
    found = ba._m3u8_cache_lookup("https://cdn.example.com/path/index.m3u8")
    assert found and found["file"] == rec["file"] and found["live"] is False


# ----------------------------------------------------------------------
# worker：事件同步 + 任务控制（手动开始/取消/暂挂/继续/重试）
# ----------------------------------------------------------------------
def _job(key, ts_val=None, **kw):
    d = {"key": key, "ts": ts_val if ts_val is not None else time.time(),
         "kind": "page", "url": "https://example.com/video/1", "site": "example", "title": "测试任务"}
    d.update(kw)
    return d


def test_worker_event_sync_status_transitions():
    key = "evt-key-1"
    ts.update_task(key, source="deep", kind="hls", status="queued", ts=10.0, updated=10.0)
    bw._TASK_ID_BY_JOBKEY[key] = key
    bw._task_sync_from_event("browser-start", {"key": key, "url": "https://cdn/a.m3u8"})
    assert ts.get_task(key)["status"] == "downloading"
    bw._task_sync_from_event("browser-progress", {"key": key, "percent": 42.5, "msg": "下载中", "bytes": 1234})
    t = ts.get_task(key)
    assert t["status"] == "downloading" and 40 < t["progress"] < 45 and t["bytes"] == 1234
    # 直播录制中的进度事件不能把状态改回 downloading
    bw._task_sync_from_event("browser-live", {"key": key, "kind": "live", "unlimited": True, "minutes": 0})
    assert ts.get_task(key)["status"] == "recording"
    bw._task_sync_from_event("browser-progress", {"key": key, "kind": "live", "msg": "直播已分段保存第 1 段"})
    assert ts.get_task(key)["status"] == "recording" and ts.get_task(key)["live"] is True
    bw._task_sync_from_event("browser-saved", {"key": key, "file": "/tmp/out.mp4", "bytes": 999, "live": True})
    t = ts.get_task(key)
    assert t["status"] == "saved" and t["progress"] == 100 and t["bytes"] == 999 and t["file"] == "/tmp/out.mp4"
    # 失败 / 取消 / 跳过
    k2 = "evt-key-2"
    bw._TASK_ID_BY_JOBKEY[k2] = k2
    ts.update_task(k2, status="downloading", ts=1.0)
    bw._task_sync_from_event("browser-failed", {"key": k2, "err": "HTTP 403"})
    assert ts.get_task(k2)["status"] == "failed" and "403" in ts.get_task(k2)["err"]
    bw._task_sync_from_event("browser-cancelled", {"key": k2, "why": "已取消下载"})
    assert ts.get_task(k2)["status"] == "cancelled"


def test_worker_manual_hold_then_start_dispatches():
    key = "hold-key-1"
    job = _job(key, 111.0, manual_hold=True)
    ts.update_task(key, source="auto", kind="page", status="waiting", ts=111.0)
    bw._task_main_dispatch(job, key, {}, {})
    assert key in bw._HELD_JOBS
    assert ts.get_task(key)["status"] == "waiting"
    # 手动开始：移出等待并投递主队列
    bw._handle_control_command({"action": "start", "task_id": key}, {}, {})
    assert key not in bw._HELD_JOBS
    mjob, mkey, mtid, _ = bw._MAIN_QUEUE.get_nowait()
    assert mkey == key and mtid == key and "manual_hold" not in mjob
    assert ts.get_task(key)["status"] == "queued"


def test_worker_pause_and_resume_queued_job():
    key = "pause-key-1"
    job = _job(key, 222.0)
    ts.update_task(key, status="queued", ts=222.0)
    bw._task_main_dispatch(job, key, {}, {})
    bw._PAUSED_TASKS.add(key)  # 模拟控制命令暂停（_JOB_SPECS 已记录）
    bw._JOB_SPECS[key] = job
    # 暂停标记在派发时保存到 deferred
    bw._task_main_dispatch(job, key, {}, {})
    assert key in bw._DEFERRED_JOBS and ts.get_task(key)["status"] == "paused"
    bw._handle_control_command({"action": "resume_task", "task_id": key}, {}, {})
    assert key not in bw._DEFERRED_JOBS and key not in bw._PAUSED_TASKS
    mjob, mkey, _, _ = bw._MAIN_QUEUE.get_nowait()
    assert mkey == key and ts.get_task(key)["status"] == "queued"


def test_worker_cancel_held_and_processed_pending():
    key = "cancel-held-1"
    job = _job(key, 333.0, manual_hold=True)
    ts.update_task(key, status="waiting", ts=333.0)
    bw._task_main_dispatch(job, key, {}, {})
    assert key in bw._HELD_JOBS
    state = {}
    bw._handle_control_command({"action": "cancel", "task_id": key}, state, {})
    assert key not in bw._HELD_JOBS
    assert ts.get_task(key)["status"] == "cancelled"
    # 取消一个尚未读到的 job：写入取消标记，之后派发时被跳过并标记 processed
    key2 = "cancel-later-1"
    job2 = _job(key2, 444.0)
    bw._handle_control_command({"action": "cancel", "task_id": key2}, state, {})
    processed = {}
    bw._task_main_dispatch(job2, key2, state, processed)
    assert processed[key2]["status"] == "cancelled"
    assert ts.get_task(key2) is None or ts.get_task(key2)["status"] != "saved"


def test_worker_cancel_active_process_kill_and_flag():
    key = "active-1"
    bw._ACTIVE_NORMAL["key"] = key
    bw._ACTIVE_NORMAL["task_id"] = key
    ev = bw._job_cancel_event(key)
    ev.clear()
    bw._task_main_dispatch.__globals__  # noqa
    killed = []
    orig = bw._kill_job_procs
    bw._kill_job_procs = lambda k: (killed.append(k) or 0)
    try:
        bw._handle_control_command({"action": "cancel", "task_id": key}, {}, {})
    finally:
        bw._kill_job_procs = orig
    assert ev.is_set() is True and key in killed


def test_worker_retry_reuses_task_id_with_new_job_key():
    key = "retry-key-1"
    job = _job(key, 555.0)
    ts.update_task(key, source="auto", kind="page", status="failed", err="boom", ts=555.0)
    bw._JOB_SPECS[key] = dict(job)
    bw._task_main_dispatch(job, key, {}, {})
    bw._handle_control_command({"action": "retry", "task_id": key}, {}, {})
    njob, nkey, ntid, _ = bw._MAIN_QUEUE.get_nowait()
    assert nkey != key and ntid == key and njob["key"] == nkey
    assert ts.get_task(key)["status"] == "queued" and ts.get_task(key)["err"] == ""
    assert bw._TASK_ID_BY_JOBKEY[nkey] == key


def test_worker_task_flag_off_skips_store_writes():
    key = "flagoff-1"
    orig_flag = bw._flag
    bw._flag = lambda name, default=True: False if name == "task_center" else orig_flag(name, default)
    try:
        bw._task_sync_from_event("browser-saved", {"key": key, "file": "/tmp/x.mp4"})
    finally:
        bw._flag = orig_flag
    assert ts.get_task(key) is None