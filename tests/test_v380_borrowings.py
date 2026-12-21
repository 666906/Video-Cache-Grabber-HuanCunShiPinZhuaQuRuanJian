# -*- coding: utf-8 -*-
"""v3.8.0 借鉴开源实现的回归测试。

覆盖三处改动：
  1) yt-dlp 分片并发（--concurrent-fragments）：普通模式 4，安全模式 1
     —— 借鉴 N_m3u8DL-RE / 猫抓的多线程分片思路
  2) 直播备选流回退：yt-dlp formats 里有其它清晰度/协议时，首选流失败自动降档重试
     —— 借鉴 DouyinLiveRecorder 的清晰度回退思路
  3) 直链多连接 Range 分片下载（>=8MB 且服务端 Accept-Ranges: bytes），不支持时回退单连接
     —— 借鉴 putyy/res-downloader 的 FileDownloader 思路
"""
import json
import os
import re
import threading

import app_core as core
import browser_worker as bw


# ---------------------------------------------------------------------------
# 1) yt-dlp --concurrent-fragments
# ---------------------------------------------------------------------------

def test_build_ytdlp_args_concurrent_fragments_normal_and_safe(monkeypatch, tmp_path):
    monkeypatch.setattr(core.os.path, "isfile", lambda p: str(p) == core.FFMPEG)
    args = core.build_ytdlp_args("https://example.com/v",
                                 {"link_format": "h264", "capture_mode": "normal"}, str(tmp_path))
    assert "--concurrent-fragments" in args
    assert args[args.index("--concurrent-fragments") + 1] == "4"
    args_safe = core.build_ytdlp_args("https://example.com/v",
                                      {"link_format": "h264", "capture_mode": "safe"}, str(tmp_path))
    assert args_safe[args_safe.index("--concurrent-fragments") + 1] == "1"


def test_worker_ytdlp_concurrent_fragments_normal_and_safe(monkeypatch, tmp_path):
    calls = []
    outfile = tmp_path / "x.mp4"
    outfile.write_bytes(b"\x00" * 40000)
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda url: False)
    monkeypatch.setattr(bw, "_ytdlp_path", lambda: "/fake/yt-dlp")
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    monkeypatch.setattr(bw, "_write_cookie_jar", lambda: "")
    monkeypatch.setattr(bw, "_youtube_fallback_arg_sets", lambda url: [])
    monkeypatch.setattr(bw, "_proxy_for_request", lambda url: "")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda url: "")

    def fake_once(args, out_dir, site="", title_hint="", progress_key=""):
        calls.append(list(args))
        return 0, str(outfile), False, []

    monkeypatch.setattr(bw, "_run_ytdlp_once", fake_once)
    bw._run_ytdlp("https://example.com/v", site="网页视频")
    a = calls[0]
    assert a[a.index("--concurrent-fragments") + 1] == "4"
    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    calls.clear()
    bw._run_ytdlp("https://example.com/v", site="网页视频")
    a2 = calls[0]
    assert a2[a2.index("--concurrent-fragments") + 1] == "1"


# ---------------------------------------------------------------------------
# 2) 直播备选流回退
# ---------------------------------------------------------------------------

def _fake_live_payload():
    return {
        "is_live": True,
        "title": "My Live",
        "requested_formats": [
            {"url": "https://vv.example/live_high.m3u8", "vcodec": "avc1", "acodec": "none"},
            {"url": "https://aa.example/live_audio.m3u8", "vcodec": "none", "acodec": "mp4a"},
        ],
        "formats": [
            {"url": "https://vv.example/live_high.m3u8", "vcodec": "avc1", "acodec": "none"},
            {"url": "https://aa.example/live_audio.m3u8", "vcodec": "none", "acodec": "mp4a"},
            {"url": "https://vv.example/live_mid.m3u8", "vcodec": "avc1", "acodec": "none"},
            {"url": "https://vv.example/live_muxed.flv", "vcodec": "avc1", "acodec": "mp4a"},
        ],
    }


def test_ytdlp_live_info_collects_alternates(monkeypatch):
    payload = _fake_live_payload()

    class R:
        returncode = 0
        stdout = json.dumps(payload).encode()
        stderr = b""

    monkeypatch.setattr(bw, "_ytdlp_path", lambda: "/fake/yt-dlp")
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    monkeypatch.setattr(bw, "_write_cookie_jar", lambda: "")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda u: "")
    monkeypatch.setattr(bw, "_youtube_fallback_arg_sets", lambda u: [])
    monkeypatch.setattr(bw.subprocess, "run", lambda *a, **k: R())
    job = {"url": "https://www.youtube.com/watch?v=livevid00001", "title": "Fallback",
           "key": "yt:livevid00001", "headers": {"referer": "https://www.youtube.com/watch?v=livevid00001"}}
    info = bw._ytdlp_live_info(job)
    assert info and info["urls"] == ["https://vv.example/live_high.m3u8", "https://aa.example/live_audio.m3u8"]
    alts = info["alternates"]
    assert alts == [
        ["https://vv.example/live_mid.m3u8", "https://aa.example/live_audio.m3u8"],
        ["https://vv.example/live_muxed.flv"],
    ]


def test_process_live_job_falls_back_to_alternate_when_primary_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(bw, "ROOT", str(tmp_path))
    monkeypatch.setattr(bw, "OUT", str(tmp_path))
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", -1)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    calls = []

    def fake_record(urls, dest, hdr, max_sec, proxy=""):
        calls.append(list(urls))
        if len(calls) == 1:
            return False, "HTTP error 403", False
        with open(dest, "wb") as f:
            f.write(b"0" * 40000)
        return True, "", False

    def fake_finalize(temp_ts, safe, tag):
        fp = os.path.join(str(tmp_path), "out_%s.mp4" % tag)
        with open(fp, "wb") as f:
            f.write(b"0" * 40000)
        return fp

    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    monkeypatch.setattr(bw, "_finalize_live_ts", fake_finalize)
    job = {"key": "live:alt", "kind": "page", "url": "https://live.example/1",
           "site": "示例", "title": "直播", "headers": {"user_agent": "UA"}}
    info = {"type": "page", "urls": ["https://cdn.example/live_high.m3u8"], "headers": {},
            "alternates": [["https://cdn.example/live_mid.m3u8"]]}
    res = bw._process_live_job(job, info)
    assert res["status"] == "saved"
    assert calls == [["https://cdn.example/live_high.m3u8"], ["https://cdn.example/live_mid.m3u8"]]


# ---------------------------------------------------------------------------
# 3) 直链多连接 Range 分片下载
# ---------------------------------------------------------------------------

class _FakeResp:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self._body = body
        self._pos = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        if n is None or n < 0:
            out = self._body[self._pos:]
            self._pos = len(self._body)
            return out
        out = self._body[self._pos:self._pos + n]
        self._pos += len(out)
        return out

    def close(self):
        pass


class _FakeRangeOpener:
    def __init__(self, data, accept_ranges=True, honor_range=True):
        self.data = data
        self.accept_ranges = accept_ranges
        self.honor_range = honor_range
        self.requests = []
        self.lock = threading.Lock()

    def open(self, req, timeout=45):
        rng = req.get_header("Range")
        with self.lock:
            self.requests.append(rng or "")
        if rng and self.honor_range:
            m = re.match(r"bytes=(\d+)-(\d+)$", rng)
            a, b = int(m.group(1)), int(m.group(2))
            body = self.data[a:b + 1]
            hdrs = {"Content-Range": "bytes %d-%d/%d" % (a, b, len(self.data)),
                    "Content-Length": str(len(body))}
            if self.accept_ranges:
                hdrs["Accept-Ranges"] = "bytes"
            return _FakeResp(206, hdrs, body)
        hdrs = {"Content-Length": str(len(self.data))}
        if self.accept_ranges:
            hdrs["Accept-Ranges"] = "bytes"
        return _FakeResp(200, hdrs, self.data)


def _pattern_bytes(n):
    return (b"0123456789abcdef" * ((n // 16) + 1))[:n]


def test_download_direct_uses_parallel_ranges_for_large_file(monkeypatch, tmp_path):
    total = 9 * 1024 * 1024  # 9MB → 2 片
    data = _pattern_bytes(total)
    opener = _FakeRangeOpener(data, accept_ranges=True, honor_range=True)
    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: opener)
    monkeypatch.setattr(bw, "_SAFE_MODE", False)
    dest = tmp_path / "v.bin"
    size = bw._download_direct("https://cdn.example.com/v.mp4", str(dest), {}, site="网页视频")
    assert size == total
    assert dest.read_bytes() == data
    ranged = [r for r in opener.requests if r]
    assert len(ranged) >= 2
    assert not list(tmp_path.glob("*.part*"))


def test_download_direct_falls_back_when_server_ignores_range(monkeypatch, tmp_path):
    total = 9 * 1024 * 1024
    data = _pattern_bytes(total)
    opener = _FakeRangeOpener(data, accept_ranges=True, honor_range=False)
    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: opener)
    monkeypatch.setattr(bw, "_SAFE_MODE", False)
    dest = tmp_path / "v.bin"
    size = bw._download_direct("https://cdn.example.com/v.mp4", str(dest), {}, site="网页视频")
    assert size == total
    assert dest.read_bytes() == data
    assert not list(tmp_path.glob("*.part*"))


def test_download_direct_small_file_stays_single_stream(monkeypatch, tmp_path):
    total = 40000
    data = _pattern_bytes(total)
    opener = _FakeRangeOpener(data, accept_ranges=True, honor_range=True)
    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: opener)
    monkeypatch.setattr(bw, "_SAFE_MODE", False)
    dest = tmp_path / "small.bin"
    size = bw._download_direct("https://cdn.example.com/small.mp4", str(dest), {}, site="网页视频")
    assert size == total
    assert dest.read_bytes() == data
    assert opener.requests == [""]