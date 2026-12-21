# -*- coding: utf-8 -*-
import json
import os
import time
from types import SimpleNamespace

import pytest

import browser_addon as ba


class FakeHeaders(dict):
    def get(self, key, default=None):
        if key in self:
            return self[key]
        low = str(key).lower()
        for k, v in self.items():
            if str(k).lower() == low:
                return v
        return default


def make_flow(url, *, status=200, headers=None, body=b"", req_headers=None,
              req_content=b"", method="GET"):
    from urllib.parse import urlparse
    u = urlparse(url)
    path = u.path or "/"
    if u.query:
        path += "?" + u.query
    req = SimpleNamespace(
        host=u.hostname or "",
        path=path,
        pretty_url=url,
        url=url,
        headers=FakeHeaders(req_headers or {}),
        content=req_content,
        method=method,
    )
    resp = SimpleNamespace(status_code=status, headers=FakeHeaders(headers or {}), content=body)
    return SimpleNamespace(request=req, response=resp, metadata={})


@pytest.fixture(autouse=True)
def _reset_addon_state():
    with ba._LOCK:
        ba._QUEUED.clear()
        ba._QUEUED_AT.clear()
        ba._PAGE_SEEN.clear()
        ba._FAILED_KEYS.clear()
        ba._YT_STREAMS.clear()
        ba._YT_PENDING.clear()
        ba._YT_LAST_QUEUED.clear()
        ba._LAST_YT_ID.update({"id": "", "title": "", "ts": 0.0})
        ba._TITLES = {} if hasattr(ba, "_TITLES") else None
        for name in ("_HOST_TITLES", "_URL_TITLES"):
            if hasattr(ba, name):
                getattr(ba, name).clear()
        for name in ("_BILI_CID_MAP", "_BILI_PENDING_CIDS", "_BILI_AV2BV", "_BILI_BV2AID"):
            if hasattr(ba, name):
                getattr(ba, name).clear()
        ba._FAILED_SCAN_TS = 0.0
        ba._FAILED_SCAN_SIZE = 0
        ba._LAST_COOKIE_SAVE = 0.0
        ba._COOKIES.clear()
        if hasattr(ba, "_LAST_SITE_PAGE"):
            ba._LAST_SITE_PAGE.clear()
    for p in (ba.JOBS, ba.STREAMS, ba.AUTOLOG, ba.LIVE_HINTS, ba.COOKIES):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass


def _jobs():
    if not os.path.isfile(ba.JOBS):
        return []
    with open(ba.JOBS, "r", encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def test_enqueue_job_dedupes_within_window_and_allows_after_ttl(monkeypatch):
    assert ba._enqueue_job("k1", "page", "https://example.com/v", "Example", "Title") is True
    assert ba._enqueue_job("k1", "page", "https://example.com/v", "Example", "Title") is False
    jobs = _jobs()
    assert len(jobs) == 1 and jobs[0]["key"] == "k1"
    # Simulate dedupe window expiry
    ba._QUEUED_AT["k1"] = time.time() - ba._QUEUE_TTL - 1
    assert ba._enqueue_job("k1", "page", "https://example.com/v", "Example", "Title") is True
    assert len(_jobs()) == 2


def test_enqueue_job_writes_failure_and_rolls_back_on_error(monkeypatch, capture_root):
    # Make JOBS path a directory so opening it for append fails
    os.remove(ba.JOBS) if os.path.exists(ba.JOBS) else None
    os.makedirs(ba.JOBS, exist_ok=True)
    try:
        ok = ba._enqueue_job("failkey", "page", "https://example.com/v", "Example", "Title")
        assert ok is False
        assert "failkey" not in ba._QUEUED
        assert "failkey" not in ba._QUEUED_AT
    finally:
        os.rmdir(ba.JOBS)


def test_scan_failed_keys_does_not_consume_partial_line():
    with open(ba.AUTOLOG, "w", encoding="utf-8") as f:
        f.write(json.dumps({"event": "browser-failed", "key": "a"}) + "\n")
        f.write('{"event": "browser-failed", "key": "b"}')  # partial, no newline
    ba._FAILED_SCAN_SIZE = 0
    ba._FAILED_SCAN_TS = 0.0
    ba._scan_failed_keys(now=time.time())
    assert "a" in ba._FAILED_KEYS and "b" not in ba._FAILED_KEYS
    # Complete the line; next scan must pick up "b" too.
    with open(ba.AUTOLOG, "a", encoding="utf-8") as f:
        f.write("\n")
    ba._scan_failed_keys(now=time.time() + 3.0)
    assert "b" in ba._FAILED_KEYS


def test_page_seen_recent_retries_after_failed_event(monkeypatch):
    now = time.time()
    key = "site:abc"
    ba._PAGE_SEEN[key] = now - ba._QUEUE_TTL - 5
    with open(ba.AUTOLOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"event": "browser-failed", "key": key}) + "\n")
    ba._FAILED_KEYS[key] = now + 1
    ba._FAILED_SCAN_TS = 0.0
    assert ba._page_seen_recent(key) is False


def test_yt_stream_sig_ignores_request_variants_but_tracks_signed_refresh():
    base = ("https://rr1---sn-x.googlevideo.com/videoplayback?id=abc&itag=137"
            "&expire=111&sig=AAA&mime=video%2Fmp4&range=0-100&rn=1&rbuf=0&cpn=XYZ")
    a = ba._yt_stream_sig(base)
    b = ba._yt_stream_sig(base.replace("range=0-100", "range=101-200")
                          .replace("rn=1", "rn=5").replace("cpn=XYZ", "cpn=OTHER"))
    assert a == b
    # Re-signed / refreshed URL must be recognized as changed.
    c = ba._yt_stream_sig(base.replace("expire=111", "expire=222").replace("sig=AAA", "sig=BBB"))
    assert c != a
    assert "expire=222" in c and "sig=BBB" in c


def _store_yt_stream(vid, itag, mime, height, clen, url=None, muxed=False):
    with ba._LOCK:
        ent = ba._YT_STREAMS.setdefault(vid, {"title": "Test Video", "streams": {}})
        ent["streams"][itag] = {
            "url": url or ("https://rr1---sn-x.googlevideo.com/videoplayback?id=%s&itag=%s" % (vid, itag)),
            "itag": itag, "mime": mime, "clen": clen, "muxed": muxed,
            "height": height, "sig": "sig-%s" % itag,
            "kind": "audio" if mime.startswith("audio/") else "video",
        }


def test_pick_ytstreams_h264_prefers_avc1_even_if_av01_is_taller(monkeypatch):
    monkeypatch.setenv("DY_LINK_FORMAT", "h264")
    if os.path.exists(os.path.join(ba.ROOT, "runtime_settings.json")):
        os.remove(os.path.join(ba.ROOT, "runtime_settings.json"))
    vid = "abcdefghijk"
    _store_yt_stream(vid, "401", 'video/mp4; codecs="av01.0.08M.08"', 2160, 900)
    _store_yt_stream(vid, "137", 'video/mp4; codecs="avc1.640028"', 1080, 500)
    _store_yt_stream(vid, "140", 'audio/mp4; codecs="mp4a.40.2"', 0, 100)
    pick, quality, title = ba._pick_ytstreams(vid)
    assert pick and "video" in pick
    assert pick["video"]["itag"] == "137"
    assert quality == "dash-137-140"
    assert title == "Test Video"


def test_pick_ytstreams_h264_prefers_muxed_avc1_over_dash_av01(monkeypatch):
    monkeypatch.setenv("DY_LINK_FORMAT", "h264")
    if os.path.exists(os.path.join(ba.ROOT, "runtime_settings.json")):
        os.remove(os.path.join(ba.ROOT, "runtime_settings.json"))
    vid = "mnopqrstuvw"
    _store_yt_stream(vid, "401", 'video/mp4; codecs="av01.0.08M.08"', 2160, 900)
    _store_yt_stream(vid, "140", 'audio/mp4; codecs="mp4a.40.2"', 0, 100)
    _store_yt_stream(vid, "22", 'video/mp4; codecs="avc1.64001F, mp4a.40.2"', 720, 800, muxed=True)
    pick, quality, _title = ba._pick_ytstreams(vid)
    assert pick and "muxed" in pick
    assert pick["muxed"]["itag"] == "22"
    assert quality == "muxed-22"


def test_pick_ytstreams_h264_dash_avc1_beats_muxed_lower(monkeypatch):
    monkeypatch.setenv("DY_LINK_FORMAT", "h264")
    if os.path.exists(os.path.join(ba.ROOT, "runtime_settings.json")):
        os.remove(os.path.join(ba.ROOT, "runtime_settings.json"))
    vid = "qrstuvwxyz0"
    _store_yt_stream(vid, "137", 'video/mp4; codecs="avc1.640028"', 1080, 500)
    _store_yt_stream(vid, "140", 'audio/mp4; codecs="mp4a.40.2"', 0, 100)
    _store_yt_stream(vid, "18", 'video/mp4; codecs="avc1.42001E, mp4a.40.2"', 360, 300, muxed=True)
    pick, quality, _title = ba._pick_ytstreams(vid)
    assert "video" in pick and pick["video"]["itag"] == "137"
    assert quality == "dash-137-140"


def test_pick_ytstreams_best_mode_prefers_highest_and_muxed_if_taller(monkeypatch):
    vid = "bestmodevid"
    monkeypatch.setenv("DY_LINK_FORMAT", "best")
    if os.path.exists(os.path.join(ba.ROOT, "runtime_settings.json")):
        os.remove(os.path.join(ba.ROOT, "runtime_settings.json"))
    _store_yt_stream(vid, "137", 'video/mp4; codecs="avc1.640028"', 1080, 500)
    _store_yt_stream(vid, "140", 'audio/mp4; codecs="mp4a.40.2"', 0, 100)
    _store_yt_stream(vid, "22", 'video/mp4; codecs="avc1.64001F"', 720, 700, muxed=True)
    pick, quality, _t = ba._pick_ytstreams(vid)
    assert "video" in pick and pick["video"]["itag"] == "137"
    # If only a taller muxed stream was captured, don't force lower DASH.
    _store_yt_stream(vid, "22", 'video/mp4; codecs="avc1.64001F"', 1440, 700, muxed=True)
    pick2, quality2, _t = ba._pick_ytstreams(vid)
    assert "muxed" in pick2 and pick2["muxed"]["itag"] == "22"


def test_pick_ytstreams_empty_returns_none():
    assert ba._pick_ytstreams("missingvid1") == (None, None, "")


def test_handle_youtube_player_response_live_and_vod():
    vid = "dQw4w9WgXcQ"
    flow = make_flow("https://www.youtube.com/youtubei/v1/player",
                     req_headers={"referer": "https://www.youtube.com/watch?v=" + vid,
                                  "user-agent": "UA", "cookie": "C=1"},
                     req_content=json.dumps({"videoId": vid}).encode())
    live_body = json.dumps({
        "videoDetails": {"videoId": vid, "title": "Live Now", "isLive": True},
        "playabilityStatus": {"status": "OK"},
        "streamingData": {"adaptiveFormats": []},
    }).encode()
    ba._handle_youtube_player_response(flow, live_body)
    jobs = _jobs()
    assert len(jobs) == 1
    job = jobs[0]
    assert job["key"] == "yt:" + vid and job["kind"] == "page"
    assert job.get("live_hint") is True
    assert job["headers"]["referer"] == "https://www.youtube.com/watch?v=" + vid
    # live hint file written too
    assert os.path.isfile(ba.LIVE_HINTS)
    with open(ba.LIVE_HINTS, encoding="utf-8") as f:
        hints = json.load(f)
    assert "yt:" + vid in hints
    # Second player response for same video within TTL is deduped
    ba._handle_youtube_player_response(flow, live_body)
    assert len(_jobs()) == 1


def test_handle_youtube_player_response_vod_no_live_hint():
    vid = "abcdefghijk"
    flow = make_flow("https://www.youtube.com/youtubei/v1/player",
                     req_headers={"referer": "https://www.youtube.com/watch?v=" + vid},
                     req_content=json.dumps({"videoId": vid}).encode())
    body = json.dumps({"videoDetails": {"videoId": vid, "title": "VOD", "isLive": False},
                       "playabilityStatus": {"status": "OK"},
                       "streamingData": {}}).encode()
    ba._handle_youtube_player_response(flow, body)
    jobs = _jobs()
    assert len(jobs) == 1 and not jobs[0].get("live_hint")


def test_handle_youtube_player_response_ignores_ad():
    flow = make_flow("https://www.youtube.com/youtubei/v1/player",
                     req_headers={"referer": "https://www.youtube.com/watch?v=abcdefghijk"},
                     req_content=json.dumps({"videoId": "zzzzzzzzzzz"}).encode())
    body = json.dumps({"videoDetails": {"videoId": "zzzzzzzzzzz", "title": "Ad"},
                       "adPlacements": [{}], "streamingData": {}}).encode()
    ba._handle_youtube_player_response(flow, body)
    assert _jobs() == []


def test_handle_page_document_gates_youtube_without_player_response():
    vid = "dQw4w9WgXcQ"
    url = "https://www.youtube.com/watch?v=" + vid
    # Consent / captcha style page with no ytInitialPlayerResponse: don't enqueue yet.
    flow = make_flow(url, body=b"<html><title>Before you continue</title></html>")
    ba._handle_page_document(flow, url)
    assert _jobs() == []
    # Page with embedded ytInitialPlayerResponse (VOD) enqueues normally.
    pr = json.dumps({"videoDetails": {"videoId": vid, "title": "VOD", "isLive": False},
                     "playabilityStatus": {"status": "OK"}})
    html = ("<html><title>VOD - YouTube</title><script>var ytInitialPlayerResponse = "
            + pr + ";</script></html>").encode()
    flow2 = make_flow(url, body=html)
    ba._handle_page_document(flow2, url)
    jobs = _jobs()
    assert len(jobs) == 1 and jobs[0]["key"] == "yt:" + vid
    assert not jobs[0].get("live_hint")


def test_handle_page_document_youtube_live_html_sets_live_hint():
    vid = "dQw4w9WgXcQ"
    url = "https://www.youtube.com/watch?v=" + vid
    pr = json.dumps({"videoDetails": {"videoId": vid, "title": "Live", "isLive": True},
                     "playabilityStatus": {"status": "OK"}})
    html = ("<html><title>Live - YouTube</title><script>var ytInitialPlayerResponse = "
            + pr + ";</script></html>").encode()
    ba._handle_page_document(make_flow(url, body=html), url)
    jobs = _jobs()
    assert len(jobs) == 1 and jobs[0].get("live_hint") is True
    with open(ba.LIVE_HINTS, encoding="utf-8") as f:
        assert "yt:" + vid in json.load(f)


def test_handle_page_document_douyin_modal_url_enqueues():
    url = "https://www.douyin.com/?modal_id=7123456789012345678"
    html = b"<html><title>Douyin Video</title></html>"
    ba._handle_page_document(make_flow(url, body=html), url)
    jobs = _jobs()
    assert len(jobs) == 1
    assert jobs[0]["key"] == "dy:7123456789012345678"
    assert jobs[0]["url"] == "https://www.douyin.com/video/7123456789012345678"
    assert jobs[0]["kind"] == "page"


def test_handle_page_document_non_enqueue_site_does_not_job():
    url = "https://www.haokan.baidu.com/v?vid=123"
    html = b"<html><title>Haokan</title></html>"
    ba._handle_page_document(make_flow(url, body=html), url)
    assert _jobs() == []


def test_handle_youtube_player_response_retries_failed_page_job_as_live():
    vid = "retrylive01"
    key = "yt:" + vid
    ba._enqueue_job(key, "page", "https://www.youtube.com/watch?v=" + vid, "YouTube", "Live")
    # Mark it failed in the autolog
    with open(ba.AUTOLOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"event": "browser-failed", "key": key}) + "\n")
    with open(ba.AUTOLOG, "rb") as f:
        f.seek(0, os.SEEK_END)
    # Fresh scan should see the complete line
    ba._FAILED_SCAN_SIZE = 0
    ba._FAILED_SCAN_TS = 0.0
    flow = make_flow("https://www.youtube.com/youtubei/v1/player",
                     req_headers={"referer": "https://www.youtube.com/watch?v=" + vid},
                     req_content=json.dumps({"videoId": vid}).encode())
    body = json.dumps({"videoDetails": {"videoId": vid, "title": "Live", "isLive": True},
                       "playabilityStatus": {"status": "OK"},
                       "streamingData": {}}).encode()
    ba._handle_youtube_player_response(flow, body)
    jobs = _jobs()
    assert len(jobs) == 2
    assert jobs[-1]["key"] == key and jobs[-1].get("live_hint") is True

def _direct_flow(url, headers=None, ct="video/mp4", status=200):
    return make_flow(url, status=status, headers=dict({"content-type": ct}, **(headers or {})))


def test_handle_direct_media_mp4_and_range_total():
    url = "https://cdn.example.com/media/clip.mp4?token=abc"
    flow = _direct_flow(url, {"content-length": "120000", "content-range": "bytes 1000-120999/1000000"})
    flow.request.headers = FakeHeaders({"referer": "https://example.com/watch/xyz"})
    ba._handle_direct_media(flow, url, "video/mp4", "/media/clip.mp4")
    jobs = _jobs()
    assert len(jobs) == 1
    j = jobs[0]
    assert j["kind"] == "direct" and j["ext"] == ".mp4"
    assert j["clen"] == 1000000
    assert j["media_type"] == "progressive"
    assert j.get("live_hint") is False
    assert j["group"].startswith("ref:")


def test_handle_direct_media_ignores_small_or_ignored_requests():
    # Small progressive file below minimum threshold is ignored
    url = "https://cdn.example.com/small.mp4"
    flow = _direct_flow(url, {"content-length": "10000"})
    ba._handle_direct_media(flow, url, "video/mp4", "/small.mp4")
    assert _jobs() == []
    # Ignored host
    url = "https://rr1---sn-x.googlevideo.com/videoplayback?id=1&itag=137"
    flow = _direct_flow(url, {"content-length": "2000000"})
    ba._handle_direct_media(flow, url, "video/mp4", "/videoplayback")
    assert _jobs() == []
    # Segment extensions ignored
    url = "https://cdn.example.com/seg-1.m4s"
    flow = _direct_flow(url, {"content-length": "2000000"})
    ba._handle_direct_media(flow, url, "video/iso.segment", "/seg-1.m4s")
    assert _jobs() == []


def test_handle_direct_media_hls_and_flv_live_hints():
    url = "https://cdn.example.com/live/master.m3u8?token=t"
    flow = _direct_flow(url, {"content-length": "300"}, ct="application/vnd.apple.mpegurl")
    flow.request.headers = FakeHeaders({})
    ba._handle_direct_media(flow, url, "application/vnd.apple.mpegurl", "/live/master.m3u8")
    jobs = _jobs()
    assert len(jobs) == 1
    assert jobs[0]["ext"] == ".m3u8" and jobs[0]["media_type"] == "hls"
    assert jobs[0].get("live_hint") is False
    # Second identical manifest request is deduped
    ba._handle_direct_media(flow, url, "application/vnd.apple.mpegurl", "/live/master.m3u8")
    assert len(_jobs()) == 1

    flv = "https://cdn.example.com/live/stream.flv"
    flow2 = _direct_flow(flv, {}, ct="video/x-flv")
    flow2.request.headers = FakeHeaders({})
    ba._handle_direct_media(flow2, flv, "video/x-flv", "/live/stream.flv")
    jobs2 = _jobs()
    assert len(jobs2) == 2
    assert jobs2[-1]["ext"] == ".flv" and jobs2[-1].get("live_hint") is True


def test_handle_direct_media_bilibili_flv_allowed_but_m3u8_live():
    flv = "https://pull.example.bilivideo.com/live/123.flv?expires=1"
    flow = _direct_flow(flv, {}, ct="video/x-flv")
    flow.request.headers = FakeHeaders({})
    ba._handle_direct_media(flow, flv, "video/x-flv", "/live/123.flv")
    jobs = _jobs()
    assert len(jobs) == 1 and jobs[0]["ext"] == ".flv" and jobs[0].get("live_hint") is True
    # Bilibili VOD segment still ignored
    m4s = "https://upos.example.bilivideo.com/upgcxcode/1/2/3/x.m4s"
    flow2 = _direct_flow(m4s, {"content-length": "2000000"}, ct="video/iso.segment")
    ba._handle_direct_media(flow2, m4s, "video/iso.segment", "/upgcxcode/1/2/3/x.m4s")
    assert len(_jobs()) == 1


def test_handle_direct_media_skipped_when_page_job_queued():
    ref = "https://vimeo.com/12345"
    page_ref = ba.parse_page_url(ref)
    ba._enqueue_job(page_ref["key"], "page", page_ref["url"], page_ref["site"], "Vimeo")
    url = "https://cdn.example.com/v.mp4"
    flow = _direct_flow(url, {"content-length": "200000"})
    flow.request.headers = FakeHeaders({"referer": ref})
    ba._handle_direct_media(flow, url, "video/mp4", "/v.mp4")
    assert len(_jobs()) == 1  # only the page job
    # Once worker reports the page job failed, the direct sniffer is allowed as fallback.
    with open(ba.AUTOLOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"event": "browser-failed", "key": page_ref["key"]}) + "\n")
    ba._FAILED_SCAN_SIZE = 0
    ba._FAILED_SCAN_TS = 0.0
    ba._handle_direct_media(flow, url, "video/mp4", "/v.mp4")
    jobs = _jobs()
    assert len(jobs) == 2 and jobs[-1]["kind"] == "direct"


def test_direct_media_group_matches_spa_douyin_page():
    url = "https://cdn.example.com/douyin.mp4"
    flow = _direct_flow(url, {"content-length": "200000"})
    flow.request.headers = FakeHeaders({"referer": "https://www.douyin.com/?modal_id=7123456789012345678"})
    ba._handle_direct_media(flow, url, "video/mp4", "/douyin.mp4")
    jobs = _jobs()
    assert len(jobs) == 1
    assert jobs[0]["group"] == "page:dy:7123456789012345678"


def test_bilibili_view_map_and_playurl_enqueues_correct_part():
    bvid = "BV1xx411c7mD"
    cid1, cid2 = 111111, 222222
    view = {"code": 0, "data": {
        "bvid": bvid, "aid": 12345, "title": "Multi Part",
        "pages": [{"cid": cid1, "page": 1, "part": "P1"},
                  {"cid": cid2, "page": 2, "part": "P2"}],
    }}
    ba._bili_learn_view_map(view)
    assert ba._BILI_CID_MAP[(bvid.lower(), str(cid1))]["pno"] == 1
    assert ba._BILI_CID_MAP[(bvid.lower(), str(cid2))]["pno"] == 2
    assert ba._BILI_AV2BV["12345"] == bvid
    # Page P2 is open in the browser; playurl request for cid2 enqueues P2, not P1.
    ref = "https://www.bilibili.com/video/%s?p=2" % bvid
    url = ("https://api.bilibili.com/x/player/playurl?bvid=%s&cid=%s&qn=80&fnval=4048"
           % (bvid, cid2))
    flow = make_flow(url, req_headers={"referer": ref, "user-agent": "UA-B", "cookie": "SESS=1"})
    ba._handle_bilibili_api_request(flow)
    jobs = _jobs()
    assert len(jobs) == 1
    j = jobs[0]
    assert j["key"] == "bili:%s:p2" % bvid
    assert j["url"] == "https://www.bilibili.com/video/%s?p=2" % bvid
    assert j["headers"]["referer"] == ref
    assert j["headers"]["cookie"] == "SESS=1"
    assert j["headers"]["user_agent"] == "UA-B"


def test_bilibili_playurl_unknown_cid_then_view_map_late_enqueue():
    bvid = "BV1xx411c7mD"
    cid2 = 333333
    ref = "https://www.bilibili.com/video/%s" % bvid
    # The P1 page itself was already enqueued by the document hook, so the fallback ref
    # enqueue is suppressed; playurl asks for a different, not-yet-mapped cid (P2).
    ba._note_page_seen("bili:" + bvid)
    url = "https://api.bilibili.com/x/player/playurl?bvid=%s&cid=%s&qn=80" % (bvid, cid2)
    flow = make_flow(url, req_headers={"referer": ref, "user-agent": "UA-C", "cookie": "SESS=2"})
    ba._handle_bilibili_api_request(flow)
    assert _jobs() == []
    assert (bvid.lower(), str(cid2)) in ba._BILI_PENDING_CIDS
    # View response arrives later with page mapping -> pending part gets enqueued with preserved headers.
    view = {"code": 0, "data": {
        "bvid": bvid, "aid": 999, "title": "Late View",
        "pages": [{"cid": 111111, "page": 1, "part": "P1"},
                  {"cid": cid2, "page": 2, "part": "P2"}],
    }}
    ba._bili_learn_view_map(view)
    jobs = _jobs()
    assert len(jobs) == 1
    assert jobs[0]["key"] == "bili:%s:p2" % bvid
    assert jobs[0]["headers"]["cookie"] == "SESS=2"
    assert jobs[0]["headers"]["referer"] == ref


def test_bilibili_spa_view_switch_enqueues_new_video():
    old = "https://www.bilibili.com/video/BV1xx411c7mD"
    new_bv = "BV1yy411c7mE"
    url = "https://api.bilibili.com/x/web-interface/view?bvid=" + new_bv
    flow = make_flow(url, req_headers={"referer": old})
    ba._handle_bilibili_api_request(flow)
    jobs = _jobs()
    assert len(jobs) == 1
    assert jobs[0]["key"] == "bili:" + new_bv
    assert jobs[0]["url"] == "https://www.bilibili.com/video/" + new_bv
    assert jobs[0]["page_url"] == old


def test_bilibili_api_ignores_non_video_referer():
    url = "https://api.bilibili.com/x/player/playurl?bvid=BV1xx411c7mD&cid=111111&qn=80"
    flow = make_flow(url, req_headers={"referer": "https://www.bilibili.com/"})
    ba._handle_bilibili_api_request(flow)
    assert _jobs() == []
