# -*- coding: utf-8 -*-
import os
import struct
import threading

import douyin_share as ds


def make_box(typ, payload=b""):
    return struct.pack(">I", 8 + len(payload)) + typ + payload


def make_valid_mp4_bytes(size=8192):
    ftyp = make_box(b"ftyp", b"isom\x00\x00\x02\x00isommp41")
    moov_payload = b"\x00" * 16 + b"avc1" + b"\x00" * 64
    pad_len = max(0, size - len(ftyp) - 8 - len(moov_payload))
    moov = make_box(b"moov", moov_payload + b"\x00" * pad_len)
    return ftyp + moov


def test_douyin_url_and_id_helpers():
    aid = "7123456789012345678"
    assert ds.is_douyin_video_url("https://www.douyin.com/video/" + aid)
    assert ds.is_douyin_video_url("https://v.douyin.com/AbC/")
    assert ds.is_douyin_video_url("https://www.douyin.com/?modal_id=" + aid)
    assert ds.is_douyin_video_url("https://www.iesdouyin.com/share/video/" + aid + "/")
    assert not ds.is_douyin_video_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert not ds.is_douyin_video_url("")
    assert ds.douyin_aweme_id("https://www.douyin.com/video/" + aid) == aid
    assert ds.douyin_aweme_id("https://www.iesdouyin.com/share/video/" + aid + "/") == aid
    assert ds.douyin_aweme_id("https://www.douyin.com/note/" + aid) == aid
    assert ds.douyin_aweme_id("https://www.douyin.com/?modal_id=" + aid) == aid
    assert ds.douyin_aweme_id("https://www.douyin.com/?aweme_id=" + aid) == aid
    assert ds.douyin_aweme_id("https://www.douyin.com/video/123") == ""  # too short


def test_mp4_quick_ok_accepts_valid_and_rejects_broken(tmp_path):
    good = make_valid_mp4_bytes(8192)
    p = tmp_path / "good.mp4"
    p.write_bytes(good)
    assert ds.mp4_quick_ok(str(p)) is True
    # Truncated one byte -> top-level box extends beyond EOF
    bad = tmp_path / "trunc.mp4"
    bad.write_bytes(good[:-1])
    assert ds.mp4_quick_ok(str(bad)) is False
    # Missing avc1/moov video codec
    no_codec = make_box(b"ftyp", b"isom\x00\x00\x02\x00") + make_box(b"moov", b"\x00" * 4000)
    p2 = tmp_path / "nocodec.mp4"
    p2.write_bytes(no_codec)
    assert ds.mp4_quick_ok(str(p2)) is False
    assert ds.mp4_quick_ok(str(tmp_path / "missing.mp4")) is False
    small = tmp_path / "small.mp4"
    small.write_bytes(b"0" * 100)
    assert ds.mp4_quick_ok(str(small)) is False


class FakeResp:
    def __init__(self, chunks, headers=None):
        self._chunks = list(chunks)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n):
        if not self._chunks:
            return b""
        return self._chunks.pop(0)


def test_stream_download_url_progress_and_validation(monkeypatch, tmp_path):
    part = tmp_path / "v.part"
    data = b"x" * 10000
    chunks = [data[i:i + 1000] for i in range(0, len(data), 1000)]
    class Opener:
        def open(self, req, timeout=30):
            return FakeResp(chunks, {"Content-Length": "10000"})
    monkeypatch.setattr(ds.urllib.request, "build_opener", lambda *a, **k: Opener())
    seen = []
    ok, err, total = ds._stream_download_url("https://cdn.example/v.mp4", str(part), 0,
                                             on_progress=seen.append)
    assert ok is True and err == "" and total == 10000
    assert part.read_bytes() == data
    # Progress callback fires once for the 99% plateau, not on every trailing chunk.
    assert seen.count(99.0) == 1
    assert max(seen) == 99.0

    # Content-Length mismatch -> incomplete
    part2 = tmp_path / "v2.part"
    chunks2 = [b"x" * 5000]
    class Opener2:
        def open(self, req, timeout=30):
            return FakeResp(chunks2, {"Content-Length": "10000"})
    monkeypatch.setattr(ds.urllib.request, "build_opener", lambda *a, **k: Opener2())
    ok2, err2, _ = ds._stream_download_url("https://cdn.example/v.mp4", str(part2), 0)
    assert ok2 is False and "不完整" in err2

    # Too small -> rejected
    part3 = tmp_path / "v3.part"
    class Opener3:
        def open(self, req, timeout=30):
            return FakeResp([b"x" * 100], {"Content-Length": "100"})
    monkeypatch.setattr(ds.urllib.request, "build_opener", lambda *a, **k: Opener3())
    ok3, err3, _ = ds._stream_download_url("https://cdn.example/v.mp4", str(part3), 0)
    assert ok3 is False and "过小" in err3


def test_stream_download_url_cancel(monkeypatch, tmp_path):
    part = tmp_path / "cancel.part"
    ev = threading.Event()
    class Opener:
        def open(self, req, timeout=30):
            return FakeResp([b"x" * 5000, b"x" * 5000], {"Content-Length": "10000"})
    monkeypatch.setattr(ds.urllib.request, "build_opener", lambda *a, **k: Opener())
    def progress(p):
        ev.set()
    ok, err, _ = ds._stream_download_url("https://cdn.example/v.mp4", str(part), 0,
                                         on_progress=progress, cancel_event=ev)
    assert ok is False and err == "已取消"


def test_download_douyin_share_watermark_only_refused(monkeypatch, tmp_path):
    aid = "7123456789012345678"
    monkeypatch.setattr(ds, "_douyin_share_item", lambda aid, log, depth=0, proxy=None: {
        "aweme_id": aid, "desc": "Title #tag",
        "video": {"play_addr": {"url_list": ["https://cdn.example/aweme/v1/PLAYWM/?video_id=1"]}},
    })
    called = []
    monkeypatch.setattr(ds, "_stream_download_url", lambda *a, **k: called.append(1) or (True, "", 0))
    handled, ok, msg, path = ds.download_douyin_share(
        "https://www.douyin.com/video/" + aid, str(tmp_path))
    assert handled is True and ok is False and path == ""
    assert "带水印" in msg and not called


def test_download_douyin_share_success_and_candidate_fallback(monkeypatch, tmp_path):
    aid = "7123456789012345678"
    good = make_valid_mp4_bytes(8192)
    item = {
        "aweme_id": aid, "desc": "My Video #tag",
        "video": {
            "play_addr": {"url_list": ["https://cdn.example/bad.mp4?x=1",
                                        "https://cdn.example/aweme/v1/playwm/?id=2"]},
            "bit_rate": [{"play_addr": {"url_list": ["https://cdn.example/play/good.mp4"],
                                          "data_size": len(good)}}],
        },
    }
    monkeypatch.setattr(ds, "_douyin_share_item", lambda aid, log, depth=0, proxy=None: item)
    def fake_stream(url, part, hint, on_progress=None, cancel_event=None, timeout=30, proxy=None):
        if "bad.mp4" in url:
            return False, "HTTP 403", 0
        with open(part, "wb") as f:
            f.write(good)
        if on_progress:
            on_progress(99.0)
        return True, "", len(good)
    monkeypatch.setattr(ds, "_stream_download_url", fake_stream)
    lines = []
    handled, ok, msg, path = ds.download_douyin_share(
        "https://www.douyin.com/video/" + aid, str(tmp_path), on_line=lines.append)
    assert handled is True and ok is True
    assert path and os.path.isfile(path)
    assert os.path.basename(path) == "My Video_%s.mp4" % aid[-8:]
    assert open(path, "rb").read() == good
    # Watermark candidate was converted to /play/ (not downloaded directly with playwm)
    assert any("已保存原片" in x for x in lines)


def test_download_douyin_share_all_candidates_invalid_removes_part(monkeypatch, tmp_path):
    aid = "7123456789012345678"
    item = {"aweme_id": aid, "desc": "Bad", "video": {
        "play_addr": {"url_list": ["https://cdn.example/a.mp4"]}}}
    monkeypatch.setattr(ds, "_douyin_share_item", lambda aid, log, depth=0, proxy=None: item)
    def fake_stream(url, part, hint, on_progress=None, cancel_event=None, timeout=30, proxy=None):
        with open(part, "wb") as f:
            f.write(b"not an mp4" * 1000)
        return True, "", 10000
    monkeypatch.setattr(ds, "_stream_download_url", fake_stream)
    handled, ok, msg, path = ds.download_douyin_share(
        "https://www.douyin.com/video/" + aid, str(tmp_path))
    assert handled is True and ok is False and path == ""
    assert "校验未通过" in msg
    assert not list(tmp_path.glob("*.part"))
    assert not list(tmp_path.glob("*.mp4"))


def test_download_douyin_share_bad_url_unhandled(tmp_path):
    assert ds.download_douyin_share("https://example.com/video/1", str(tmp_path)) == (False, False, "", "")

def test_replace_playwm_only_touches_path_segment():
    u = "https://cdn.example/aweme/v1/playwm/?sig=abcplaywmxyz&id=2"
    out = ds._replace_playwm_url(u)
    assert "/aweme/v1/play/" in out
    assert "sig=abcplaywmxyz" in out  # 签名查询串里的 playwm 不能被误改
    # 仅大小写不同的 PLAYWM 不转换，由上层按“只有带水印地址”拒绝
    assert "PLAYWM" in ds._replace_playwm_url("https://cdn.example/aweme/v1/PLAYWM/?id=1")
    assert ds._replace_playwm_url("https://playwm.example/a") == "https://play.example/a"

