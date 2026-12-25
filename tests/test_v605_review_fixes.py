# -*- coding: utf-8 -*-
"""v6.0.5 复审边界修复回归：
1) 磁盘不足重试不消耗普通失败额度、不误置 needs_refresh；
2) 关闭抖音客户端自动保存时仅消费网页侧 web_only 待办，旧客户端待办保留，提示条如实区分；
3) bvc2 video 待办首次匹配后保存 aweme/dur 快照、暂停重入保留快照、重播/保存按 aweme_id 清理陈旧待办。"""
import copy
import json
import os
import shutil
import tempfile
import time

import pytest

import capture_addon as ca
import douyin_helper as dh
import task_store as ts


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    root = tempfile.mkdtemp(prefix="vcg_v605_tasks_")
    ts.set_root(root)
    qp = str(tmp_path / "queue_pause.json")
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


def _aweme(aid="7555555555555555555", url="https://v.example/a.mp4", dur=12000):
    return {"aweme_id": aid, "desc": "快照测试", "h264": [url], "duration": dur}


# ---------------------------------------------------------------------------
# 1. 磁盘不足重试不消耗普通 attempts / 不误置 needs_refresh
# ---------------------------------------------------------------------------
def test_worker_no_space_requeue_does_not_count_attempt(monkeypatch):
    job = {"kind": "h264", "aweme_id": "disk1", "ts": 1.0, "attempts": 3}
    dh.core.set_queue_paused(False)
    with ca._lock:
        ca._pending["h264:disk1"] = dict(job)
    calls = []

    def fake_requeue(key, job, err="", permanent=False, delay=None, count_attempt=True):
        calls.append({"key": key, "err": err, "permanent": permanent,
                      "delay": delay, "count_attempt": count_attempt})
        raise SystemExit("stop")

    monkeypatch.setattr(ca, "_PENDING_WORKER_ENABLED", True)
    monkeypatch.setattr(ca, "_run_pending_job", lambda j: "no_space")
    monkeypatch.setattr(ca, "_requeue_pending_failure", fake_requeue)
    with pytest.raises(SystemExit):
        ca._pending_worker_main()
    assert calls == [{"key": "h264:disk1", "err": "no_space", "permanent": False,
                      "delay": ca._PENDING_DISK_RETRY_DELAY, "count_attempt": False}]


def test_disk_no_space_repeated_retries_never_flip_needs_refresh_and_resume_later():
    now = time.time()
    job = {"kind": "h264", "aweme_id": "disk2", "ts": 1.0, "attempts": 3}
    for i in range(6):
        ca._requeue_pending_failure("h264:disk2", job, "no_space",
                                    delay=ca._PENDING_DISK_RETRY_DELAY, count_attempt=False)
        job = ca._pending["h264:disk2"]
        assert job["attempts"] == 3, i
        assert not job.get("needs_refresh"), i
        assert job["last_err"] == "no_space"
        assert job["next_ts"] >= now + ca._PENDING_DISK_RETRY_DELAY - 5
        ca._pending.pop("h264:disk2")
    # 磁盘恢复后真正失败 1 次才累计到第 4 次并等待刷新
    ca._requeue_pending_failure("h264:disk2", job, "http-403")
    j = ca._pending["h264:disk2"]
    assert j["attempts"] == 4 and j.get("needs_refresh") is True


# ---------------------------------------------------------------------------
# 2. 关闭抖音客户端自动保存：只消费 web_only 待办 + 提示条区分
# ---------------------------------------------------------------------------
def test_defer_job_marks_web_only_when_douyin_capture_disabled(monkeypatch):
    monkeypatch.setattr(ca, "_DOUYIN_CAPTURE_ENABLED", False)
    aw = _aweme("webmark")
    ca._defer_job("h264:webmark", {"kind": "h264", "aweme_id": "webmark", "aweme": aw,
                                   "dur_ms": 500, "fid": "f", "why": "direct"},
                  "deferred-h264")
    assert ca._pending["h264:webmark"].get("web_only") is True
    with open(ca.PENDING_FILE, encoding="utf-8") as f:
        assert json.load(f)["h264:webmark"].get("web_only") is True


def test_defer_job_enabled_does_not_mark_web_only():
    aw = _aweme("deskmark")
    ca._defer_job("h264:deskmark", {"kind": "h264", "aweme_id": "deskmark", "aweme": aw,
                                    "dur_ms": 500, "fid": "f", "why": "direct"},
                  "deferred-h264")
    assert not ca._pending["h264:deskmark"].get("web_only")


def test_pending_worker_disabled_consumes_web_only_and_keeps_desktop(monkeypatch):
    aw_web = _aweme("webOnly1")
    aw_desk = _aweme("deskOnly1")
    with ca._lock:
        ca._pending["h264:deskOnly1"] = {
            "kind": "h264", "aweme_id": "deskOnly1", "aweme": aw_desk,
            "dur_ms": 12000, "fid": "f-desk", "why": "direct", "ts": 1.0}
        ca._pending["h264:webOnly1"] = {
            "kind": "h264", "aweme_id": "webOnly1", "aweme": aw_web,
            "dur_ms": 12000, "fid": "f-web", "why": "direct", "ts": 2.0, "web_only": True}
    calls = []
    monkeypatch.setattr(ca, "_PENDING_WORKER_ENABLED", True)
    monkeypatch.setattr(ca, "_DOUYIN_CAPTURE_ENABLED", False)
    monkeypatch.setattr(ca, "_run_pending_job", lambda j: calls.append(j) or "saved")
    orig_wait = ca._pending_wake.wait
    main_ident = __import__("threading").get_ident()

    def wait_stop_in_main(timeout=None):
        if __import__("threading").get_ident() == main_ident:
            raise SystemExit("stop")
        return orig_wait(timeout)

    monkeypatch.setattr(ca._pending_wake, "wait", wait_stop_in_main)
    dh.core.set_queue_paused(False)
    with pytest.raises(SystemExit):
        ca._pending_worker_main()
    assert [c["aweme_id"] for c in calls] == ["webOnly1"]
    assert "h264:webOnly1" not in ca._pending
    assert "h264:deskOnly1" in ca._pending
    with ca._lock:
        ca._pending["h264:deskOnly1"]["next_ts"] = 0.0
    # 重新开启客户端自动保存后，旧客户端待办恢复消费
    monkeypatch.setattr(ca, "_DOUYIN_CAPTURE_ENABLED", True)
    with pytest.raises(SystemExit):
        ca._pending_worker_main()
    assert [c["aweme_id"] for c in calls] == ["webOnly1", "deskOnly1"]
    assert ca._pending == {}


def test_capture_pending_summary_and_resume_hint_split_gated_pending(monkeypatch):
    data = {
        "h264:desk": {"kind": "h264", "aweme_id": "desk", "needs_refresh": True},
        "video:web1": {"kind": "video", "fid": "web1", "web_only": True},
        "h264:web2": {"kind": "h264", "aweme_id": "web2", "web_only": True,
                      "needs_refresh": True},
        "bad": {"kind": "other"},
    }
    with open(ca.PENDING_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)
    monkeypatch.setattr(dh.core, "douyin_capture_enabled", lambda cfg: False)
    off = dh.core.capture_pending_summary(ca.PENDING_FILE, cfg={"douyin_capture": False})
    assert off == {"total": 3, "needs_refresh": 2,
                   "eligible": 2, "eligible_needs_refresh": 1, "blocked_client": 1}
    cn, en = dh.queue_resume_pending_hint(off)
    assert "另有 2 条暂停期间识别的视频待补存" in cn
    assert "其中 1 条链接已失效" in cn
    assert "另有 1 条抖音客户端待办已保留，需开启抖音客户端自动保存后再补存" in cn
    assert "2 capture(s) deferred while paused will be saved" in en
    assert "1 Douyin app capture(s) are kept until Douyin app auto-save is enabled" in en

    monkeypatch.setattr(dh.core, "douyin_capture_enabled", lambda cfg: True)
    on = dh.core.capture_pending_summary(ca.PENDING_FILE, cfg={"douyin_capture": True})
    assert on == {"total": 3, "needs_refresh": 2,
                  "eligible": 3, "eligible_needs_refresh": 2, "blocked_client": 0}
    cn_on, _ = dh.queue_resume_pending_hint(on)
    assert "另有 3 条暂停期间识别的视频待补存" in cn_on
    assert "抖音客户端待办已保留" not in cn_on

    # 仅剩被门控的客户端待办时，提示不再承诺立刻补存
    only_blocked = {"total": 1, "needs_refresh": 1, "eligible": 0,
                    "eligible_needs_refresh": 0, "blocked_client": 1}
    cn_b, en_b = dh.queue_resume_pending_hint(only_blocked)
    assert cn_b == "；另有 1 条抖音客户端待办已保留，需开启抖音客户端自动保存后再补存"
    assert "deferred while paused will be saved" not in en_b
    assert "kept until Douyin app auto-save is enabled" in en_b
    assert dh.queue_resume_pending_hint({"total": 0}) == ("", "")
    # 兼容旧统计字典（无 eligible 字段）
    cn_old, _ = dh.queue_resume_pending_hint({"total": 2, "needs_refresh": 1})
    assert "另有 2 条暂停期间识别的视频待补存" in cn_old
    assert "抖音客户端待办已保留" not in cn_old


# ---------------------------------------------------------------------------
# 3. bvc2 video 待办快照、暂停保留、匹配清理与保存清理
# ---------------------------------------------------------------------------
def test_video_pending_snapshot_skips_probe_and_survives_catalog_loss(monkeypatch):
    aw = _aweme("snapVideo1")
    fid = "bvc2:" + "p" * 60
    job = {"kind": "video", "url": "https://v.example/media-video/old", "fid": fid,
           "headers": {}, "ts": 50.0, "aweme_id": aw["aweme_id"],
           "dur_ms": 12000, "aweme": copy.deepcopy(aw)}
    with ca._lock:
        ca._catalog.clear()
    monkeypatch.setattr(ca, "_probe_mp4_duration_ms",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not probe")))
    calls = []
    monkeypatch.setattr(ca, "_download_h264",
                        lambda *a, **k: calls.append((a, k)) or "saved")
    assert ca._run_pending_job(job) == "saved"
    assert len(calls) == 1
    a0, k0 = calls[0]
    assert a0[0]["aweme_id"] == aw["aweme_id"]
    assert a0[1] == 12000.0
    assert a0[2] == fid
    assert a0[3] == "pending-snapshot"
    assert k0.get("_pending_ts") == 50.0
    with ca._lock:
        assert ca._seen_aid.get(fid) == aw["aweme_id"]


def test_video_pending_paused_retry_preserves_snapshot_and_web_only(monkeypatch):
    aw = _aweme("snapVideo2")
    fid = "bvc2:" + "q" * 60
    hint = {"kind": "video", "url": "https://v.example/media-video/x", "fid": fid,
            "headers": {}, "ts": 88.0, "aweme_id": aw["aweme_id"],
            "dur_ms": 12000, "aweme": copy.deepcopy(aw), "web_only": True}
    dh.core.set_queue_paused(True)
    monkeypatch.setattr(ca, "_probe_mp4_duration_ms",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not probe")))
    res = ca._handle_video(hint["url"], fid, None, _from_pending=True,
                           _pending_ts=88.0, _pending_job=hint)
    assert res == "deferred"
    out = ca._pending["video:" + fid]
    assert out["ts"] == 88.0
    assert out["aweme_id"] == aw["aweme_id"]
    assert out["dur_ms"] == 12000
    assert out["aweme"]["aweme_id"] == aw["aweme_id"]
    assert out.get("web_only") is True


def test_video_match_writes_snapshot_and_cleans_superseded_pending(monkeypatch):
    aw = _aweme("snapVideo3")
    fid = "bvc2:" + "r" * 60
    ca._catalog[aw["aweme_id"]] = copy.deepcopy(aw)
    job = {"kind": "video", "url": "https://v.example/media-video/new", "fid": fid,
           "headers": {}, "ts": 77.0}
    with ca._lock:
        ca._pending["video:old-path"] = {
            "kind": "video", "url": "https://v.example/media-video/old", "fid": "old-path",
            "ts": 10.0, "aweme_id": aw["aweme_id"], "aweme": copy.deepcopy(aw),
            "attempts": 4, "needs_refresh": True}
        ca._pending["video:other"] = {
            "kind": "video", "url": "https://v.example/media-video/other", "fid": "other",
            "ts": 11.0, "aweme_id": "anotherAid"}
    monkeypatch.setattr(ca, "_probe_mp4_duration_ms", lambda *a, **k: 12000)
    monkeypatch.setattr(ca, "_match_catalog", lambda dur, *a, **k: (copy.deepcopy(aw), "duration"))
    calls = []

    def fake_download(*a, **k):
        calls.append((a, k))
        return "failed"

    monkeypatch.setattr(ca, "_download_h264", fake_download)
    assert ca._run_pending_job(job) == "failed"
    assert job["aweme_id"] == aw["aweme_id"]
    assert job["dur_ms"] == 12000
    assert job["aweme"]["aweme_id"] == aw["aweme_id"]
    assert "video:old-path" not in ca._pending
    assert "video:other" in ca._pending
    assert calls[0][0][0]["aweme_id"] == aw["aweme_id"]
    with open(ca.PENDING_FILE, encoding="utf-8") as f:
        saved = json.load(f)
    assert "video:old-path" not in saved and "video:other" in saved


def test_video_failed_after_match_requeues_with_snapshot_json(monkeypatch):
    aw = _aweme("snapVideo4")
    fid = "bvc2:" + "s" * 60
    job = {"kind": "video", "url": "https://v.example/media-video/new", "fid": fid,
           "headers": {}, "ts": 70.0}
    monkeypatch.setattr(ca, "_probe_mp4_duration_ms", lambda *a, **k: 12000)
    monkeypatch.setattr(ca, "_match_catalog", lambda dur, *a, **k: (copy.deepcopy(aw), "duration"))
    monkeypatch.setattr(ca, "_download_h264", lambda *a, **k: "failed")
    assert ca._run_pending_job(job) == "failed"
    ca._requeue_pending_failure("video:" + fid, job, "failed")
    with open(ca.PENDING_FILE, encoding="utf-8") as f:
        saved = json.load(f)["video:" + fid]
    assert saved["aweme_id"] == aw["aweme_id"]
    assert saved["dur_ms"] == 12000
    assert saved["aweme"]["aweme_id"] == aw["aweme_id"]
    assert saved["attempts"] == 1


def test_saved_skips_and_cleans_related_h264_and_video_pending(monkeypatch):
    aw = _aweme("snapVideo5")
    aid = aw["aweme_id"]
    ok_path = os.path.join(ca.OUT, "done.mp4")
    with open(ok_path, "wb") as f:
        f.write(b"x" * (60 * 1024))
    with ca._lock:
        ca._saved[aid] = "done.mp4"
        ca._pending["h264:" + aid] = {"kind": "h264", "aweme_id": aid, "ts": 1.0}
        ca._pending["video:old-path"] = {"kind": "video", "fid": "old-path", "ts": 2.0,
                                          "aweme_id": aid}
        ca._pending["video:other"] = {"kind": "video", "fid": "other", "ts": 3.0,
                                       "aweme_id": "otherAid"}
    assert ca._download_h264(aw, 12000, "h264:" + aid, "direct") == "saved"
    assert "h264:" + aid not in ca._pending
    assert "video:old-path" not in ca._pending
    assert "video:other" in ca._pending
    with open(ca.PENDING_FILE, encoding="utf-8") as f:
        saved = json.load(f)
    assert "video:old-path" not in saved and "video:other" in saved