# -*- coding: utf-8 -*-
import json

import pytest

import capture_addon as ca


@pytest.fixture(autouse=True)
def _clean_state(tmp_path, monkeypatch):
    monkeypatch.setattr(ca, "OUT", str(tmp_path))
    monkeypatch.setattr(ca, "SAVED", str(tmp_path / "saved.json"))
    monkeypatch.setattr(ca, "CATALOG", str(tmp_path / "catalog.json"))
    ca._catalog.clear()
    ca._saved.clear()
    ca._seen_fid.clear()
    ca._seen_aid.clear()
    ca._h264_tokens.clear()
    ca._workers.clear()
    yield


def test_sanitize():
    assert ca._sanitize("hello #tag @user: bad/name?") == "hello badname"
    assert ca._sanitize("") == "抖音视频"
    assert len(ca._sanitize("中" * 100, 26)) == 26


def test_ingest_aweme_and_feed_body_and_match():
    body = json.dumps({
        "aweme_list": [{
            "aweme_id": "7111111111111111111", "desc": "Video A #tag",
            "author": {"nickname": "Author"},
            "video": {"duration": 15000, "width": 1080, "height": 1920,
                      "play_addr_h264": {"url_list": [
                          "https://v.example/obj/" + "a" * 30 + "/video.mp4"],
                          "data_size": 12345}},
        }],
        "aweme_detail": {
            "aweme_id": "7222222222222222222", "desc": "Video B",
            "video": {"duration": 30000,
                      "play_addr_h264": {"url_list": ["https://v.example/b.mp4"]}},
        },
    }).encode()
    assert ca._ingest_feed_body(body) == 2
    assert len(ca._catalog) == 2
    assert ca._catalog["7111111111111111111"]["author"] == "Author"
    assert ca._catalog["7111111111111111111"]["duration"] == 15000
    assert ("a" * 30) in ca._h264_tokens
    assert ca._h264_tokens["a" * 30] == "7111111111111111111"
    assert ca._ingest_feed_body(b"not json") == 0
    # Matching: within 3s tolerance prefers closest duration
    hit, why = ca._match_catalog(15800, 0, 0)
    assert hit and hit["aweme_id"] == "7111111111111111111" and why == "near 800ms"
    hit_exact, why_exact = ca._match_catalog(15300, 0, 0)
    assert hit_exact and hit_exact["aweme_id"] == "7111111111111111111" and why_exact == "exact"
    hit2, why2 = ca._match_catalog(29900, 0, 0)
    assert hit2 and hit2["aweme_id"] == "7222222222222222222"
    assert ca._match_catalog(0, 0, 0) == (None, "no-dur")
    assert ca._match_catalog(99000, 0, 0)[0] is None


def test_claim_seen_dedupes_inflight_probe_without_aid():
    key = "bvc2:" + "x" * 100
    assert ca._claim_seen(key) is True
    # A second range/retry chunk of the same stream while probe has not resolved an aid
    # must NOT spawn a duplicate worker.
    assert ca._claim_seen(key) is False
    assert ca._claim_seen(key) is False
    # Explicit failure resets state, allowing a later retry.
    ca._forget_seen(key)
    assert ca._claim_seen(key) is True


def test_claim_seen_respects_saved_file_and_deleted_file(tmp_path):
    key = "h264:7111111111111111111"
    aid = "7111111111111111111"
    f = tmp_path / "video.mp4"
    ca._saved[aid] = "video.mp4"
    assert ca._claim_seen(key, aid) is True  # first claim while file missing
    # After download completes (seen_aid set, saved file exists), re-claim is skipped.
    ca._forget_seen(key)
    ca._seen_fid.add(key)
    ca._seen_aid[key] = aid
    f.write_bytes(b"x" * (60 * 1024))
    assert ca._claim_seen(key, aid) is False
    # User deletes the saved file -> claim is allowed again.
    f.unlink()
    assert ca._claim_seen(key, aid) is True


class FakeOpenResp:
    def __init__(self, data, headers=None):
        self._data = data
        self.pos = 0
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        if n is None or n < 0:
            chunk = self._data[self.pos:]
            self.pos = len(self._data)
            return chunk
        chunk = self._data[self.pos:self.pos + n]
        self.pos += len(chunk)
        return chunk


def make_mvhd_mp4(duration_ms=12345, timescale=1000, size=60000):
    buf = bytearray(size)
    buf[0:4] = b"ftyp"
    buf[16:20] = b"moov"
    buf[32:36] = b"avc1"
    i = 100
    buf[i:i + 4] = b"mvhd"
    buf[i + 4] = 0  # version 0
    buf[i + 16:i + 20] = timescale.to_bytes(4, "big")
    dur = int(timescale * duration_ms / 1000)
    buf[i + 20:i + 24] = dur.to_bytes(4, "big")
    return bytes(buf)


def test_probe_mp4_duration(monkeypatch):
    data = make_mvhd_mp4(12345, 1000, 2048)
    calls = []
    def fake_open(url, rng=None, timeout=30, headers=None):
        calls.append((url, rng, headers))
        return FakeOpenResp(data[:1024], {"Content-Range": "bytes 0-1023/60000"})
    monkeypatch.setattr(ca, "_open", fake_open)
    d = ca._probe_mp4_duration_ms("https://v.example/x.mp4", {"Range": "x"})
    assert d == pytest.approx(12345.0, abs=1.0) or abs(d - 12345.0) <= 2.0
    assert calls[0][1] == "bytes=0-1023"


def test_probe_mp4_star_content_range_does_not_break(monkeypatch):
    data = make_mvhd_mp4(5000, 1000, 2048)
    # First response has "bytes 0-1023/*" (unknown total); parser must not crash and still parse.
    def fake_open(url, rng=None, timeout=30, headers=None):
        return FakeOpenResp(data[:1024], {"Content-Range": "bytes 0-1023/*"})
    monkeypatch.setattr(ca, "_open", fake_open)
    d = ca._probe_mp4_duration_ms("https://v.example/x.mp4")
    assert abs(d - 5000.0) <= 2.0


def test_download_h264_saves_valid_file_and_skips_again(monkeypatch, tmp_path):
    data = make_mvhd_mp4(12345, 1000, 60000)
    open_calls = []
    class Resp(FakeOpenResp):
        def __enter__(self):
            return self
    def fake_open(url, rng=None, timeout=30, headers=None):
        open_calls.append(url)
        return FakeOpenResp(data, {"Content-Length": str(len(data))})
    monkeypatch.setattr(ca, "_open", fake_open)
    logs = []
    monkeypatch.setattr(ca, "_log", lambda o: logs.append(o))
    aweme = {"aweme_id": "7111111111111111111", "desc": "Nice Video #tag",
             "h264": ["https://v.example/obj/x/video.mp4"]}
    ca._download_h264(aweme, 12345, "h264:aid", "exact")
    files = list(tmp_path.glob("*.mp4"))
    assert len(files) == 1
    assert files[0].name == "Nice Video_11111111.mp4"
    assert files[0].stat().st_size == len(data)
    assert ca._saved["7111111111111111111"] == files[0].name
    assert not list(tmp_path.glob("*.part"))
    # Second trigger for the same video should skip network entirely.
    open_calls.clear()
    ca._download_h264(aweme, 12345, "h264:aid2", "exact")
    assert open_calls == []
    assert any(o.get("event") == "skip-saved" for o in logs)


def test_download_h264_failure_clears_claim_and_part(monkeypatch, tmp_path):
    def fake_open(url, rng=None, timeout=30, headers=None):
        return FakeOpenResp(b"tiny", {"Content-Length": "4"})
    monkeypatch.setattr(ca, "_open", fake_open)
    logs = []
    monkeypatch.setattr(ca, "_log", lambda o: logs.append(o))
    aweme = {"aweme_id": "7333333333333333333", "desc": "Bad",
             "h264": ["https://v.example/bad.mp4"]}
    fid = "bvc2:bad"
    ca._seen_fid.add(fid)
    ca._download_h264(aweme, 1234, fid, "near")
    assert fid not in ca._seen_fid
    assert not list(tmp_path.glob("*.*"))
    assert any(o.get("event") == "failed" for o in logs)

def test_response_ingests_feed_json_only_from_douyin_hosts():
    import types
    body = json.dumps({
        "aweme_list": [{
            "aweme_id": "7444444444444444444", "desc": "Injected " + "x" * 2200,
            "video": {"duration": 12000, "play_addr_h264": {
                "url_list": ["https://evil.example/obj/" + "z" * 30 + "/video.mp4"]}},
        }],
    }).encode()

    class Resp:
        status_code = 200
        def __init__(self):
            self.headers = {"content-type": "application/json"}
            self.content = body

    def flow_for(host, path="/api/feed/"):
        req = types.SimpleNamespace(host=host, path=path,
                                    pretty_url="https://%s%s" % (host, path), headers={})
        return types.SimpleNamespace(request=req, response=Resp())

    cap = ca.Capture()
    cap.response(flow_for("evil.example"))
    assert ca._catalog == {}
    cap.response(flow_for("cdn.example.com", "/x"))
    assert ca._catalog == {}
    # 抖音官方接口的 JSON 仍正常入库
    cap.response(flow_for("www.douyin.com"))
    assert "7444444444444444444" in ca._catalog

