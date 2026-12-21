# -*- coding: utf-8 -*-
import json
import os
import time

import browser_worker as bw


def make_watcher(monkeypatch, tmp_path, main_text="", req_text=""):
    main_log = tmp_path / "main.log"
    req_log = tmp_path / "request.log"
    if main_text:
        main_log.write_text(main_text, encoding="utf-8")
    if req_text:
        req_log.write_text(req_text, encoding="utf-8")
    monkeypatch.setattr(bw, "_bili_log_paths", lambda: (str(main_log), str(req_log)))
    return bw.BiliLogWatcher(), main_log, req_log


def read_jobs():
    if not os.path.isfile(bw.JOBS):
        return []
    out = []
    with open(bw.JOBS, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if ln:
                out.append(json.loads(ln))
    return out


def test_bili_norm_bv():
    w = bw.BiliLogWatcher()
    assert w._norm_bv("bv1xx411c7mD") == "BV1xx411c7mD"
    assert w._norm_bv("BV1xx411c7mD") == "BV1xx411c7mD"
    assert w._norm_bv("BV123") == ""
    assert w._norm_bv("") == ""
    assert w._norm_bv("av12345") == ""


def test_bili_watcher_restores_last_open_without_enqueue(monkeypatch, tmp_path):
    old_ln = 'Open player window: {"type":"ugc","bvid":"BV1xx411c7mD","p":1}'
    new_ln = 'Open player window: {"type":"ugc","bvid":"BV1yy411c7mE","p":3}'
    w, _, _ = make_watcher(monkeypatch, tmp_path, main_text=old_ln + "\n" + new_ln + "\n")
    assert w.last_ugc["bvid"] == "BV1yy411c7mE"
    assert w.last_ugc["page"] == 3
    assert read_jobs() == []


def test_bili_watcher_open_event_enqueues_once_and_part_url(monkeypatch, tmp_path):
    w, main_log, _ = make_watcher(monkeypatch, tmp_path)
    with open(main_log, "a", encoding="utf-8") as f:
        f.write('Open player window: {"type":"ugc","bvid":"bv1xx411c7mD","p":2}\n')
    w.poll()
    jobs = read_jobs()
    assert len(jobs) == 1
    j = jobs[0]
    assert j["key"] == "bili:BV1xx411c7mD:p2"
    assert j["url"] == "https://www.bilibili.com/video/BV1xx411c7mD?p=2"
    assert j["site"] == "B站" and j["via"] == "bili-desktop:open"
    # duplicate open event within gap -> deduped
    with open(main_log, "a", encoding="utf-8") as f:
        f.write('Open player window: {"type":"ugc","bvid":"BV1xx411c7mD","p":2}\n')
    w.poll()
    assert len(read_jobs()) == 1


def test_bili_watcher_half_line_waits_for_newline(monkeypatch, tmp_path):
    w, main_log, _ = make_watcher(monkeypatch, tmp_path)
    line = 'Open player window: {"type":"ugc","bvid":"BV1xx411c7mD","p":1}\n'
    with open(main_log, "a", encoding="utf-8", newline="") as f:
        f.write(line[:20])
    w.poll()
    assert w.main_off == 0 and read_jobs() == []
    with open(main_log, "a", encoding="utf-8", newline="") as f:
        f.write(line[20:])
    w.poll()
    assert len(read_jobs()) == 1 and w.main_off == len(line.encode("utf-8"))


def test_bili_watcher_request_cid_maps_to_part_and_dedups_open(monkeypatch, tmp_path):
    w, main_log, req_log = make_watcher(monkeypatch, tmp_path)
    monkeypatch.setattr(w, "_get_view_map", lambda bvid, force=False: {
        "ts": time.time(), "title": "T",
        "cid_map": {"111111111": ("BV1xx411c7mD", 1, "P1"),
                    "222222222": ("BV1xx411c7mD", 2, "P2")},
        "pages": 2})
    with open(main_log, "a", encoding="utf-8") as f:
        f.write('Open player window: {"type":"ugc","bvid":"BV1xx411c7mD","p":2}\n')
    with open(req_log, "a", encoding="utf-8") as f:
        f.write("GET https://upos.example/bilipc/player.html/upgcxcode/1/2/222222222/abc.m4s\n")
    w.poll()
    jobs = read_jobs()
    # open P2 enqueued; same cid within dedup window must not enqueue twice
    assert [j["key"] for j in jobs] == ["bili:BV1xx411c7mD:p2"]
    # After dedup window expires, switching media cid to the other part enqueues P1
    w.opened_keys["bili:BV1xx411c7mD:p2"] = time.time() - 3600
    w.seen_cids["222222222"] = time.time() - 3600
    w.last_enq["bili:BV1xx411c7mD:p2"] = time.time() - 3600
    with open(req_log, "a", encoding="utf-8") as f:
        f.write("GET https://upos.example/bilipc/player.html/upgcxcode/1/2/222222222/def.m4s\n")
    w.poll()
    jobs = read_jobs()
    assert [j["key"] for j in jobs] == ["bili:BV1xx411c7mD:p2", "bili:BV1xx411c7mD:p2"]
    # Different part cid
    with open(req_log, "a", encoding="utf-8") as f:
        f.write("GET https://upos.example/bilipc/player.html/upgcxcode/1/2/111111111/ghi.m4s\n")
    w.poll()
    keys = [j["key"] for j in read_jobs()]
    assert "bili:BV1xx411c7mD" in keys
    assert keys[-1] == "bili:BV1xx411c7mD"


def test_bili_watcher_bangumi_open_and_cid_resolution(monkeypatch, tmp_path):
    w, main_log, req_log = make_watcher(monkeypatch, tmp_path)
    view = {"code": 0, "result": {"episodes": [
        {"cid": 333333333, "id": 9001, "share_copy": "EP1", "long_title": "第一话"}]}}
    monkeypatch.setattr(bw, "_bili_http_json", lambda url, timeout=4.5: view)
    with open(main_log, "a", encoding="utf-8") as f:
        f.write('Open player window: {"type":"ogv","seasonId":123}\n')
    with open(req_log, "a", encoding="utf-8") as f:
        f.write("GET https://upos.example/bilipc/player.html/upgcxcode/1/2/333333333/abc.flv\n")
    w.poll()
    jobs = read_jobs()
    assert len(jobs) == 1
    assert jobs[0]["key"] == "bili:ep9001"
    assert jobs[0]["url"] == "https://www.bilibili.com/bangumi/play/ep9001"
    assert jobs[0]["title"] == "EP1"


def test_bili_watcher_pending_cid_retries_after_open_arrives(monkeypatch, tmp_path):
    w, main_log, req_log = make_watcher(monkeypatch, tmp_path)
    now = time.time()
    monkeypatch.setattr(w, "_get_view_map", lambda bvid, force=False: {
        "ts": now, "title": "T",
        "cid_map": {"444444444": ("BV1xx411c7mD", 1, "P1")}, "pages": 1})
    # media line arrives before main.log open line
    with open(req_log, "a", encoding="utf-8") as f:
        f.write("GET https://upos.example/bilipc/player.html/upgcxcode/1/2/444444444/abc.m4s\n")
    w.poll()
    assert "444444444" in w.pending_cids
    assert read_jobs() == []
    with open(main_log, "a", encoding="utf-8") as f:
        f.write('Open player window: {"type":"ugc","bvid":"BV1xx411c7mD","p":1}\n')
    w.pending_cids["444444444"] = time.time() - 2
    w.poll()
    # Open event enqueues the video; pending cid resolves to same key and is deduped.
    assert [j["key"] for j in read_jobs()] == ["bili:BV1xx411c7mD"]
    assert "444444444" not in w.pending_cids