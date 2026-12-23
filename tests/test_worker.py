# -*- coding: utf-8 -*-
import json
import os
import sys
import time
import types

import pytest

import browser_worker as bw


@pytest.fixture(autouse=True)
def _reset_worker_state():
    with bw._LIVE_LOCK:
        bw._LIVE_ACTIVE.clear()
        bw._LIVE_CLASSIFY_PENDING.clear()
        bw._LIVE_FP_KEYS.clear()
    bw._LIVE_HINT_CACHE.update({"ts": 0.0, "mtime": 0.0, "size": -1, "data": {}})
    for p in (bw.STATE, bw.YT_META, bw.DIRECT_META, bw.AUTOLOG, bw.LIVE_HINTS,
              bw.COOKIES, bw.COOKIE_JAR):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass


def test_safe_title_and_base_domain_and_fmt_bytes():
    assert bw._safe_title('  a/b:c*d?e "f"  ') == "a b c d e f"
    assert bw._safe_title("", "视频") == "视频"
    assert len(bw._safe_title("长" * 200)) == 68
    assert bw._base_domain("www.youtube.com") == "youtube.com"
    assert bw._base_domain("a.b.example.com.cn") == "example.com.cn"
    assert bw._base_domain("127.0.0.1") == "127.0.0.1"
    assert bw._fmt_bytes(2 * 1024 * 1024) == "2.00 MB"
    assert bw._fmt_bytes(1024 ** 3) == "1.00 GB"


def test_format_selector_modes():
    h = bw._format_selector("h264", True, hls=False)
    assert "avc1" in h and "m4a" in h
    no_ff = bw._format_selector("h264", False, hls=False)
    assert "acodec!=none" in no_ff and "b[ext=mp4]" in no_ff
    best = bw._format_selector("best", True, hls=False)
    assert "bv*[ext=mp4]+ba[ext=m4a]" in best
    hls = bw._format_selector("h264", True, hls=True)
    assert "bv*[vcodec^=avc1]+ba" in hls


def test_clean_media_url_removes_range_only_for_googlevideo():
    u = "https://rr1---sn-x.googlevideo.com/videoplayback?id=1&range=0-999&itag=137&expire=123"
    out = bw._clean_media_url(u)
    assert "range=" not in out and "itag=137" in out and "expire=123" in out
    other = "https://cdn.example.com/video.mp4?range=0-10"
    assert bw._clean_media_url(other) == other


def test_quick_file_ok(tmp_path):
    from media_fixtures import VALID_MP4, VALID_FLV, ZERO_MDAT_MP4
    small = tmp_path / "small.mp4"
    small.write_bytes(b"\x00" * 100)
    assert bw._quick_file_ok(str(small), ".mp4") is False
    mp4 = tmp_path / "ok.mp4"
    mp4.write_bytes(VALID_MP4)
    assert bw._quick_file_ok(str(mp4), ".mp4") is True
    # 合法 moov + 全零 mdat 必须拒绝（真实 ffmpeg 资产）
    zero = tmp_path / "zero.mp4"
    zero.write_bytes(ZERO_MDAT_MP4)
    assert bw._quick_file_ok(str(zero), ".mp4") is False
    flv = tmp_path / "ok.flv"
    flv.write_bytes(VALID_FLV)
    assert bw._quick_file_ok(str(flv), ".flv") is True
    bad_mp4 = tmp_path / "bad.mp4"
    bad_mp4.write_bytes(b"notmp4" + b"\x00" * 40000)
    assert bw._quick_file_ok(str(bad_mp4), ".mp4") is False
    assert bw._quick_file_ok(str(tmp_path / "missing.mp4"), ".mp4") is False


def test_is_partial_download_name_and_cleanup(tmp_path):
    for name in ("a.mp4.part", "a.mp4.ytdl", "a.tmp", "a.f137.mp4", "a.f251.webm",
                 "a-frag1.mp4"):
        assert bw._is_partial_download_name(name), name
    for name in ("a.mp4", "video.mp4", "preview.jpg", "a.f137.mp4.fixed.mp4", "Movie.final.mp4"):
        assert not bw._is_partial_download_name(name), name
    (tmp_path / "keep.mp4").write_bytes(b"keep")
    (tmp_path / "old.part").write_bytes(b"old")
    (tmp_path / "new.part").write_bytes(b"new")
    (tmp_path / "new.f137.mp4").write_bytes(b"frag")
    bw._cleanup_partial_files(str(tmp_path), {"keep.mp4", "old.part"})
    assert (tmp_path / "keep.mp4").exists()
    assert (tmp_path / "old.part").exists()
    assert not (tmp_path / "new.part").exists()
    assert not (tmp_path / "new.f137.mp4").exists()


def test_cookie_jar_and_header(tmp_path, monkeypatch):
    cookies = {
        "www.example.com": {"cookies": {"a": "1", "b": "2"}, "ts": 100},
        "example.com": {"cookies": {"a": "old", "c": "3"}, "ts": 50},
        "sub.other.com": {"cookies": {"x": "y\nz"}, "ts": 10},
    }
    with open(bw.COOKIES, "w", encoding="utf-8") as f:
        json.dump(cookies, f)
    jar = bw._write_cookie_jar()
    assert jar == bw.COOKIE_JAR and os.path.isfile(jar)
    text = open(jar, encoding="utf-8").read()
    assert "# Netscape HTTP Cookie File" in text
    lines = [l for l in text.splitlines() if l and not l.startswith("#")]
    # Merged into .example.com: a should be the newest (1), b=2, c=3
    ex = [l.split("\t") for l in lines if l.startswith(".example.com\t")]
    got = {p[5]: p[6] for p in ex}
    assert got == {"a": "1", "b": "2", "c": "3"}
    hdr = bw._cookie_header_for_url("https://www.example.com/video.mp4")
    assert "a=1" in hdr and "c=3" in hdr
    # Newlines/tabs in values are sanitized
    other = [l.split("\t") for l in lines if l.startswith(".other.com\t")]
    assert other and other[0][6] == "y z"


def test_hls_live_state_and_dash_probe(monkeypatch):
    assert bw._hls_live_state("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\na.ts\n") is True
    assert bw._hls_live_state("#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXTINF:4,\na.ts\n#EXT-X-ENDLIST\n") is False
    assert bw._hls_live_state("#EXTM3U\n#EXT-X-ENDLIST\n") is False
    st = bw._hls_live_state("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\n720p.m3u8\n")
    assert st == ("master", "720p.m3u8")
    assert bw._hls_live_state("not a playlist") is None
    assert bw._hls_live_state("#EXTM3U\n") is None

    calls = {}
    def fake_get(url, hdr=None, proxy="", timeout=6.0, max_bytes=300000):
        calls["url"] = url
        if url.endswith("master.m3u8"):
            return "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nsub.m3u8\n"
        return "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:1\n#EXTINF:4,\na.ts\n"
    monkeypatch.setattr(bw, "_http_get_text", fake_get)
    assert bw._probe_hls_live("https://x/master.m3u8", {}) is True
    assert calls["url"] == "https://x/sub.m3u8"

    monkeypatch.setattr(bw, "_http_get_text", lambda *a, **k: '<MPD type="dynamic"></MPD>')
    assert bw._probe_dash_live("https://x/a.mpd", {}) is True
    monkeypatch.setattr(bw, "_http_get_text", lambda *a, **k: '<MPD type="static"></MPD>')
    assert bw._probe_dash_live("https://x/a.mpd", {}) is False
    monkeypatch.setattr(bw, "_http_get_text", lambda *a, **k: "<html></html>")
    assert bw._probe_dash_live("https://x/a.mpd", {}) is None


def test_page_live_hint_file_and_candidates():
    now = time.time()
    with open(bw.LIVE_HINTS, "w", encoding="utf-8") as f:
        json.dump({"yt:abc": now, "yt:old": now - 700}, f)
    bw._LIVE_HINT_CACHE.update({"ts": 0.0, "mtime": 0.0, "size": -1, "data": {}})
    assert bw._page_has_live_hint("yt:abc") is True
    assert bw._page_has_live_hint("yt:old") is False
    assert bw._page_has_live_hint("yt:none") is False
    assert bw._page_live_candidate({"key": "yt:abc", "url": "https://www.youtube.com/watch?v=x", "kind": "page"}) is True
    assert bw._page_live_candidate({"key": "x:1", "url": "https://www.twitch.tv/foo", "kind": "page"}) is True
    assert bw._page_live_candidate({"key": "x:2", "url": "https://kick.com/foo", "kind": "page"}) is True
    assert bw._page_live_candidate({"key": "x:3", "url": "https://live.bilibili.com/123", "kind": "page"}) is True
    assert bw._page_live_candidate({"key": "x:4", "url": "https://x.com/i/broadcasts/abc", "kind": "page"}) is True
    assert bw._page_live_candidate({"key": "x:5", "url": "https://vimeo.com/123", "kind": "page"}) is False
    assert bw._page_live_candidate({"key": "x:6", "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "kind": "page"}) is False


def test_is_live_candidate():
    assert bw._is_live_candidate({"kind": "direct", "url": "https://x/a.m3u8", "ext": ".m3u8"}) is True
    assert bw._is_live_candidate({"kind": "direct", "url": "https://x/a.mpd", "ext": ".mpd"}) is True
    assert bw._is_live_candidate({"kind": "direct", "url": "https://x/a.flv", "ext": ".flv", "clen": 0}) is True
    assert bw._is_live_candidate({"kind": "direct", "url": "https://x/a.flv", "ext": ".flv", "clen": 10000}) is False
    assert bw._is_live_candidate({"kind": "direct", "url": "https://x/a.mp4", "ext": ".mp4", "clen": 10000}) is False
    assert bw._is_live_candidate({"kind": "page", "url": "https://twitch.tv/foo", "key": "tw"}) is True
    assert bw._is_live_candidate({"kind": "page", "url": "https://vimeo.com/1", "key": "v"}) is False
    assert bw._is_live_candidate({"kind": "ytstreams", "url": "https://www.youtube.com/watch?v=x", "live_hint": True}) is False


def test_classify_live_job_direct(monkeypatch):
    monkeypatch.setattr(bw, "_probe_hls_live", lambda url, hdr, proxy="": True)
    info = bw._classify_live_job({"kind": "direct", "url": "https://x/a.m3u8", "ext": ".m3u8"})
    assert info == {"type": "direct", "live_kind": "hls"}
    monkeypatch.setattr(bw, "_probe_hls_live", lambda url, hdr, proxy="": False)
    assert bw._classify_live_job({"kind": "direct", "url": "https://x/a.m3u8", "ext": ".m3u8"}) is None
    monkeypatch.setattr(bw, "_probe_dash_live", lambda url, hdr, proxy="": True)
    assert bw._classify_live_job({"kind": "direct", "url": "https://x/a.mpd", "ext": ".mpd"}) == {"type": "direct", "live_kind": "dash"}
    assert bw._classify_live_job({"kind": "direct", "url": "https://x/a.flv", "ext": ".flv", "clen": 0}) == {"type": "direct", "live_kind": "flv"}
    assert bw._classify_live_job({"kind": "direct", "url": "https://x/a.flv", "ext": ".flv", "clen": 99}) is None


def test_classify_live_job_page_uses_hint_and_ytdlp_live_info(monkeypatch):
    monkeypatch.setattr(bw, "_ytdlp_live_info", lambda job: {"urls": ["u"], "headers": {}, "title": "Live"})
    job = {"kind": "page", "url": "https://twitch.tv/foo", "key": "k"}
    info = bw._classify_live_job(job)
    assert info["type"] == "page" and info["live_kind"] == "page" and info["urls"] == ["u"]
    assert bw._classify_live_job({"kind": "page", "url": "https://vimeo.com/1", "key": "v"}) is None


def test_should_skip_live_records_allow_new_session(tmp_path):
    fp = tmp_path / "live.mp4"
    fp.write_bytes(b"0" * 40000)
    rec = {"status": "saved", "live": True, "file": str(fp), "job_ts": 100.0}
    # Same/older job is replayed history -> skip
    assert bw._should_skip(rec, {"ts": 100.0}) is True
    assert bw._should_skip(rec, {"ts": 99.0}) is True
    # New live session job (newer ts) -> record again even if old file exists
    assert bw._should_skip(rec, {"ts": 101.0}) is False
    # Missing file and newer job also records
    rec2 = dict(rec, file=str(tmp_path / "missing.mp4"))
    assert bw._should_skip(rec2, {"ts": 101.0}) is False


def test_should_skip_vod_and_failed_records(tmp_path):
    fp = tmp_path / "vod.mp4"
    fp.write_bytes(b"0" * 40000)
    rec = {"status": "saved", "file": str(fp), "job_ts": 100.0}
    assert bw._should_skip(rec, {"ts": 200.0}) is True  # exists -> never duplicate VOD
    rec_missing = dict(rec, file=str(tmp_path / "missing.mp4"))
    assert bw._should_skip(rec_missing, {"ts": 100.0}) is True
    assert bw._should_skip(rec_missing, {"ts": 101.0}) is False
    assert bw._should_skip({"status": "recording"}, {"ts": 100.0}) is False
    failed = {"status": "failed", "job_ts": 100.0}
    assert bw._should_skip(failed, {"ts": 100.0}) is True
    assert bw._should_skip(failed, {"ts": 101.0}) is False
    assert bw._should_skip({}, {"ts": 1.0}) is False


def test_install_bili_backup_patch_missing_method_returns_false(monkeypatch):
    fake_yt = types.ModuleType("yt_dlp")
    fake_ext = types.ModuleType("yt_dlp.extractor")
    fake_bili = types.ModuleType("yt_dlp.extractor.bilibili")

    class NoMethodIE:
        pass

    fake_bili.BiliBiliIE = NoMethodIE
    for name, mod in (("yt_dlp", fake_yt), ("yt_dlp.extractor", fake_ext),
                      ("yt_dlp.extractor.bilibili", fake_bili)):
        monkeypatch.setitem(sys.modules, name, mod)
    assert bw._install_bili_backup_patch() is False


def test_install_bili_backup_patch_replaces_urls_with_fast_backup(monkeypatch):
    fake_yt = types.ModuleType("yt_dlp")
    fake_ext = types.ModuleType("yt_dlp.extractor")
    fake_bili = types.ModuleType("yt_dlp.extractor.bilibili")

    class FakeIE:
        def _download_playinfo(self, *a, **k):
            return {
                "dash": {
                    "video": [{
                        "baseUrl": "https://mcdn.bilivideo.com/upgcxcode/1/2/3/x.m4s",
                        "backupUrl": [
                            "https://mcdn.bilivideo.com/upgcxcode/1/2/3/x.m4s",
                            "https://cn-shanghai.bilivideo.com/upgcxcode/1/2/3/x.m4s",
                            "https://upos-sz-mirrorcos.bilivideo.com/upgcxcode/1/2/3/x.m4s",
                        ],
                    }],
                    "audio": [],
                },
                "durl": [{"url": "https://mcdn.bilivideo.com/upgcxcode/1/2/3/a.flv",
                          "backup_url": ["https://upos-sz-mirrorhw.bilivideo.com/upgcxcode/1/2/3/a.flv"]}],
            }

        def download(self, *a, **k):
            return self._download_playinfo()

    fake_bili.BiliBiliIE = FakeIE
    for name, mod in (("yt_dlp", fake_yt), ("yt_dlp.extractor", fake_ext),
                      ("yt_dlp.extractor.bilibili", fake_bili)):
        monkeypatch.setitem(sys.modules, name, mod)
    assert bw._install_bili_backup_patch() is True
    ie = FakeIE()
    out = ie._download_playinfo()
    assert out["dash"]["video"][0]["baseUrl"].startswith("https://upos-sz-mirrorcos.bilivideo.com/")
    assert out["dash"]["video"][0]["base_url"].startswith("https://upos-sz-mirrorcos.bilivideo.com/")
    assert out["durl"][0]["url"].startswith("https://upos-sz-mirrorhw.bilivideo.com/")


def test_run_ytdlp_falls_back_to_generic_when_bili_path_raises(monkeypatch, tmp_path):
    outfile = tmp_path / "fell_back.mp4"
    outfile.write_bytes(b"\x00" * 40000)
    calls = []
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda url: True)
    def boom(*a, **k):
        raise AttributeError("simulated missing yt_dlp bili method")
    monkeypatch.setattr(bw, "_run_bili_ytdlp", boom)
    monkeypatch.setattr(bw, "_ytdlp_path", lambda: "/fake/yt-dlp")
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    monkeypatch.setattr(bw, "_write_cookie_jar", lambda: "")
    monkeypatch.setattr(bw, "_youtube_fallback_arg_sets", lambda url: [])
    monkeypatch.setattr(bw, "_proxy_for_request", lambda url: "")
    def fake_once(args, out_dir, site="", title_hint="", progress_key=""):
        calls.append(args)
        return 0, str(outfile), False, []
    monkeypatch.setattr(bw, "_run_ytdlp_once", fake_once)
    fp, err = bw._run_ytdlp("https://www.bilibili.com/video/BV1xx411c7mD", title_hint="t", site="B站")
    assert fp == str(outfile) and err == ""
    assert len(calls) == 1


def test_ytdlp_live_info_parses_live_formats(monkeypatch):
    vid = "livevid0001"
    payload = {
        "is_live": True,
        "title": "My Live",
        "requested_formats": [
            {"url": "https://vv.example/live.m3u8", "vcodec": "avc1", "acodec": "none",
             "http_headers": {"User-Agent": "FmtUA", "Referer": "https://site/ref"}},
            {"url": "https://aa.example/live.m3u8", "vcodec": "none", "acodec": "mp4a"},
        ],
    }
    class R:
        returncode = 0
        stdout = json.dumps(payload).encode()
        stderr = b""
    captured = {}
    def fake_run(args, **kw):
        captured["args"] = args
        return R()
    monkeypatch.setattr(bw, "_ytdlp_path", lambda: "/fake/yt-dlp")
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    monkeypatch.setattr(bw, "_write_cookie_jar", lambda: "")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda u: "")
    monkeypatch.setattr(bw, "_youtube_fallback_arg_sets", lambda u: [])
    monkeypatch.setattr(bw.subprocess, "run", fake_run)
    job = {"url": "https://www.youtube.com/watch?v=" + vid, "title": "Fallback", "key": "yt:" + vid,
           "headers": {"referer": "https://www.youtube.com/watch?v=" + vid,
                       "user_agent": "BrowserUA", "cookie": "c=1"}}
    info = bw._ytdlp_live_info(job)
    assert info and info["urls"] == ["https://vv.example/live.m3u8", "https://aa.example/live.m3u8"]
    assert info["title"] == "My Live"
    assert info["headers"]["user_agent"] == "FmtUA"
    assert info["headers"]["referer"] == "https://site/ref"
    # 页面 Cookie 不再混入格式 headers（由 _process_live_job 按实际流地址重算），避免跨域外发
    assert info["headers"]["cookie"] == ""
    assert info.get("stream_cookie_explicit") is False
    # Non-live info returns None
    payload["is_live"] = False
    payload["live_status"] = "not_live"
    class R2:
        returncode = 0
        stdout = json.dumps(payload).encode()
        stderr = b""
    monkeypatch.setattr(bw.subprocess, "run", lambda *a, **k: R2())
    assert bw._ytdlp_live_info(job) is None


def test_run_live_ffmpeg_unlimited_and_idle(monkeypatch, tmp_path):
    # Missing ffmpeg
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    rc, err, timed_out = bw._run_live_ffmpeg_once(["u"], str(tmp_path / "x.ts"), {}, -1)
    assert rc == -1 and "ffmpeg" in err and timed_out is False

    # Simulated ffmpeg: writes growing data then exits; verify unlimited builds no -t
    dest = tmp_path / "live.ts"
    seen = {}
    class P:
        def __init__(self, cmd, **kw):
            seen["cmd"] = cmd
            self.returncode = 0
            self.stderr = types.SimpleNamespace(read=lambda: "done")
        def poll(self):
            if not dest.exists():
                dest.write_bytes(b"FLV" + b"0" * 100)
            return 0
        def wait(self, timeout=None):
            return 0
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(bw.subprocess, "Popen", lambda cmd, **kw: P(cmd, **kw))
    rc, err, timed_out = bw._run_live_ffmpeg_once(["https://a/live"], str(dest), {}, -1, idle_timeout=5)
    assert rc == 0 and timed_out is False
    assert "-t" not in seen["cmd"]
    assert "-f" in seen["cmd"] and "mpegts" in seen["cmd"]

    # Timed mode includes -t N
    class P2(P):
        def __init__(self, cmd, **kw):
            super().__init__(cmd, **kw)
        def communicate(self, timeout=None):
            return "", ""
        def wait(self, timeout=None):
            return 0
    monkeypatch.setattr(bw.subprocess, "Popen", lambda cmd, **kw: P2(cmd, **kw))
    rc, err, timed_out = bw._run_live_ffmpeg_once(["https://a/live"], str(tmp_path / "t.ts"), {}, 30)
    assert rc == 0 and "-t" in seen["cmd"]
    assert seen["cmd"][seen["cmd"].index("-t") + 1] == "30"

def _make_file(path, size):
    with open(path, "wb") as f:
        f.write(b"0" * size)
    return str(path)


def test_direct_group_skip_rules():
    old = _make_file(os.path.join(bw.OUT, "old.mp4"), 40000)
    bw._meta_save(bw.DIRECT_META, {"g": {"file": old, "clen": 50000, "is_hls": False, "key": "k1"}})
    assert bw._direct_group_skip("g", 49000) is not None
    assert bw._direct_group_skip("g", 50000) is not None
    assert bw._direct_group_skip("g", 51000) is None
    assert bw._direct_group_skip("g", 0) is None
    assert bw._direct_group_skip("missing", 1) is None
    # HLS: same key/protocol skip, different key allowed, non-HLS existing allowed
    bw._meta_save(bw.DIRECT_META, {"h": {"file": old, "clen": 1000, "is_hls": True, "key": "hk"}})
    assert bw._direct_group_skip("h", 500, True, "hk") is not None
    assert bw._direct_group_skip("h", 500, True, "hk2") is None
    assert bw._direct_group_skip("h", 100, False) is not None
    assert bw._direct_group_skip("h", 2000, False) is None
    # Non-HLS existing + new HLS allowed (different protocol)
    bw._meta_save(bw.DIRECT_META, {"n": {"file": old, "clen": 1000, "is_hls": False, "key": "nk"}})
    assert bw._direct_group_skip("n", 200, True, "nk") is None


def test_direct_group_commit_replace_and_keep_old(monkeypatch):
    old = _make_file(os.path.join(bw.OUT, "old.mp4"), 40000)
    new = _make_file(os.path.join(bw.OUT, "new.mp4"), 60000)
    bw._meta_save(bw.DIRECT_META, {"g": {"file": old, "clen": 40000, "is_hls": False, "key": "k"}})
    monkeypatch.setattr(bw, "REPLACE_OLD_ON_UPGRADE", True)
    fp, kept = bw._direct_group_commit({"group": "g", "key": "k2", "title": "T"}, new)
    assert fp == new and kept is False
    assert os.path.isfile(new) and not os.path.exists(old)
    rec = bw._meta_load(bw.DIRECT_META)["g"]
    assert rec["file"] == new and rec["size"] == 60000

    # New smaller than old -> delete new, keep old, report kept_old True
    old2 = _make_file(os.path.join(bw.OUT, "old2.mp4"), 70000)
    new2 = _make_file(os.path.join(bw.OUT, "new2.mp4"), 50000)
    bw._meta_save(bw.DIRECT_META, {"g": {"file": old2, "clen": 70000, "is_hls": False, "key": "k"}})
    fp, kept = bw._direct_group_commit({"group": "g", "key": "k3"}, new2)
    assert fp == old2 and kept is True and not os.path.exists(new2) and os.path.exists(old2)

    # replace disabled: keep old file, point meta to new
    old3 = _make_file(os.path.join(bw.OUT, "old3.mp4"), 40000)
    new3 = _make_file(os.path.join(bw.OUT, "new3.mp4"), 60000)
    bw._meta_save(bw.DIRECT_META, {"g": {"file": old3, "clen": 40000, "is_hls": False, "key": "k"}})
    monkeypatch.setattr(bw, "REPLACE_OLD_ON_UPGRADE", False)
    fp, kept = bw._direct_group_commit({"group": "g", "key": "k4"}, new3)
    assert fp == new3 and kept is False
    assert os.path.isfile(old3) and os.path.isfile(new3)
    assert bw._meta_load(bw.DIRECT_META)["g"]["file"] == new3


def test_process_job_direct_upgrade_and_skip(monkeypatch):
    old = _make_file(os.path.join(bw.OUT, "old.mp4"), 40000)
    bw._meta_save(bw.DIRECT_META, {"g": {"file": old, "clen": 40000, "is_hls": False, "key": "k"}})
    # Higher clarity: download writes a bigger new file
    def fake_save_new(job):
        p = _make_file(os.path.join(bw.OUT, "new.mp4"), 60000)
        return p, ""
    monkeypatch.setattr(bw, "_save_direct_job", fake_save_new)
    monkeypatch.setattr(bw, "REPLACE_OLD_ON_UPGRADE", True)
    res = bw.process_job({"kind": "direct", "url": "https://x/v.mp4", "key": "d1", "group": "g",
                          "clen": 60000, "title": "V", "site": "网页视频", "ts": 100})
    assert res["status"] == "saved" and res["file"].endswith("new.mp4")
    assert not os.path.exists(old)

    # Then a lower-clarity direct request should be skipped before downloading
    called = []
    monkeypatch.setattr(bw, "_save_direct_job", lambda job: called.append(1) or (None, "no"))
    res2 = bw.process_job({"kind": "direct", "url": "https://x/v.mp4", "key": "d2", "group": "g",
                           "clen": 30000, "title": "V2", "site": "网页视频", "ts": 101})
    assert res2["status"] == "skipped" and not called


def test_process_job_youtube_upgrade_replace_and_restore_on_failure(monkeypatch):
    vid = "dQw4w9WgXcQ"
    old_fp = _make_file(os.path.join(bw.OUT, "Old Video_%s.mp4" % vid), 40000)
    bw._yt_record_saved(vid, old_fp, {"kind": "ytstreams", "quality_rank": 100, "quality": "dash-1-2"})
    # Higher rank ytstreams job fails -> old file restored from preserved rename
    monkeypatch.setattr(bw, "_run_ytstreams_job", lambda job: (None, "simulated fail"))
    monkeypatch.setattr(bw, "REPLACE_OLD_ON_UPGRADE", True)
    job = {"kind": "ytstreams", "site": "YouTube", "url": "https://www.youtube.com/watch?v=" + vid,
           "key": "ytstream:" + vid + ":q:high", "title": "New Title", "video_id": vid,
           "quality_rank": 200, "ts": 200}
    res = bw.process_job(job)
    assert res["status"] == "failed"
    assert os.path.isfile(old_fp)
    assert open(old_fp, "rb").read(1) == b"0"
    leftovers = [n for n in os.listdir(bw.OUT) if "旧版" in n or "未完成" in n]
    assert leftovers == []
    # Meta still points old file
    assert bw._meta_load(bw.YT_META)[vid]["file"] == old_fp

    # Now successful upgrade replaces old file
    def fake_ytstreams(job2):
        new_fp = _make_file(os.path.join(bw.OUT, "HD Title_%s.mp4" % vid), 60000)
        return new_fp, ""
    monkeypatch.setattr(bw, "_run_ytstreams_job", fake_ytstreams)
    res2 = bw.process_job(dict(job, key="ytstream:" + vid + ":q:high2", ts=201))
    assert res2["status"] == "saved"
    assert res2["file"] == old_fp  # replaced back at the original filename
    assert os.path.getsize(old_fp) == 60000
    assert not [n for n in os.listdir(bw.OUT) if "旧版" in n]
    assert bw._meta_load(bw.YT_META)[vid]["rank"] == 200


def test_process_job_youtube_upgrade_keep_old_when_replace_disabled(monkeypatch):
    vid = "keepoldvid1"
    old_fp = _make_file(os.path.join(bw.OUT, "Old_%s.mp4" % vid), 40000)
    bw._yt_record_saved(vid, old_fp, {"kind": "ytstreams", "quality_rank": 10, "quality": "dash"})
    monkeypatch.setattr(bw, "REPLACE_OLD_ON_UPGRADE", False)
    def fake_page(job):
        return _make_file(os.path.join(bw.OUT, "NewHD_%s.mp4" % vid), 60000), ""
    monkeypatch.setattr(bw, "_run_page_job", fake_page)
    job = {"kind": "page", "site": "YouTube", "url": "https://www.youtube.com/watch?v=" + vid,
           "key": "yt:" + vid, "title": "NewHD", "ts": 300}
    res = bw.process_job(job)
    assert res["status"] == "saved"
    assert res["file"].endswith("NewHD_%s.mp4" % vid)
    assert os.path.isfile(res["file"])
    # Original was renamed to a backup kept file, new file kept separately
    kept = [n for n in os.listdir(bw.OUT) if "旧版" in n]
    assert len(kept) == 1
    assert not os.path.exists(old_fp)
    assert bw._meta_load(bw.YT_META)[vid]["file"] == res["file"]


def test_process_live_job_disabled_returns_skipped(monkeypatch):
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", 0)
    res = bw._process_live_job({"kind": "direct", "url": "https://x/live.m3u8", "key": "lk",
                                "site": "网页视频", "title": "Live", "ts": 5},
                               {"type": "direct", "live_kind": "hls"})
    assert res["status"] == "skipped"
    assert "关闭" in res["err"]
    # Skipped record with same job ts is skipped, newer ts retries
    assert bw._should_skip(res, {"ts": 5}) is True
    assert bw._should_skip(res, {"ts": 6}) is False


def test_process_live_job_unlimited_records_and_finalizes(monkeypatch):
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", -1)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    calls = {}
    def fake_record(urls, dest, hdr, max_sec, proxy=""):
        calls["max_sec"] = max_sec
        calls["urls"] = urls
        _make_file(dest, 40000)
        return True, "", False
    def fake_finalize(temp_ts, safe, tag):
        dest = os.path.join(bw.OUT, "%s_live.mp4" % safe)
        os.replace(temp_ts, dest)
        return dest
    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    monkeypatch.setattr(bw, "_finalize_live_ts", fake_finalize)
    res = bw._process_live_job({"kind": "page", "url": "https://twitch.tv/foo", "key": "twk",
                                "site": "Twitch", "title": "主播/测试", "headers": {"a": "b"}, "ts": 7},
                               {"type": "page", "urls": ["https://m/live.m3u8", "https://a/live.m3u8"],
                                "headers": {"referer": "https://twitch.tv/foo"}, "title": "Live Title"})
    assert res["status"] == "saved" and res.get("live") is True
    assert res["job_ts"] == 7
    assert calls["max_sec"] == -1
    assert calls["urls"] == ["https://m/live.m3u8", "https://a/live.m3u8"]
    assert os.path.isfile(res["file"])

def test_mp4_structure_ok_rejects_truncated_and_accepts_extended_boxes(tmp_path):
    import struct
    from media_fixtures import VALID_MP4
    ok = tmp_path / "ok.mp4"
    ok.write_bytes(VALID_MP4)
    assert bw._mp4_structure_ok(str(ok)) is True
    trunc = tmp_path / "trunc.mp4"
    trunc.write_bytes(VALID_MP4[:-120])
    assert bw._mp4_structure_ok(str(trunc)) is False
    # 64 位扩展盒大小（size==1，后续 8 字节为真实大小）也能正确扫描：把真实样本 mdat 改成扩展盒
    pos = 0
    parts = []
    n = len(VALID_MP4)
    while pos + 8 <= n:
        sz = struct.unpack(">I", VALID_MP4[pos:pos + 4])[0]
        typ = VALID_MP4[pos + 4:pos + 8]
        if typ == b"mdat":
            payload = VALID_MP4[pos + 8:pos + sz]
            parts.append(struct.pack(">I", 1) + b"mdat" + struct.pack(">Q", len(payload) + 16) + payload)
        else:
            parts.append(VALID_MP4[pos:pos + sz])
        pos += sz
    ext = tmp_path / "ext.mp4"
    ext.write_bytes(b"".join(parts))
    assert bw._mp4_structure_ok(str(ext)) is True
    # 只有 ftyp+moov+free，没有实际 mdat 的空壳/恰好截断在媒体数据之前 -> 拒绝
    ftyp_moov = VALID_MP4[:VALID_MP4.index(b"mdat") - 4]
    empty_payload = (40000).to_bytes(4, "big") + b"free" + b"\x00" * (40000 - 8)
    no_mdat = tmp_path / "nomdat.mp4"
    no_mdat.write_bytes(ftyp_moov + empty_payload)
    assert bw._mp4_structure_ok(str(no_mdat)) is False
    # 旧版 QuickTime .mov 可以没有 ftyp；只要有真实 moov + 实际 mdat 且盒边界完整就应接受
    ftyp_end = struct.unpack(">I", VALID_MP4[:4])[0]
    legacy_mov = tmp_path / "legacy.mov"
    legacy_mov.write_bytes(VALID_MP4[ftyp_end:])
    assert bw._mp4_structure_ok(str(legacy_mov)) is True


def test_write_cookie_jar_retries_permission_error(monkeypatch):
    bw.COOKIES  # noqa: B018 - 确保导入
    with open(bw.COOKIES, "w", encoding="utf-8") as f:
        json.dump({
            "www.bilibili.com": {
                "ts": 1,
                "jar": [{"name": "SESSDATA", "value": "v", "domain": "bilibili.com",
                         "host_only": False, "path": "/", "secure": True, "httponly": True,
                         "expires": 0, "ts": 1}],
                "cookies": {},
            },
        }, f)
    calls = {"n": 0}
    real_replace = bw.os.replace
    def flaky_replace(src, dst):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError("busy")
        return real_replace(src, dst)
    monkeypatch.setattr(bw.os, "replace", flaky_replace)
    jar = bw._write_cookie_jar()
    assert jar == bw.COOKIE_JAR and calls["n"] == 3
    assert "SESSDATA" in open(jar, "r", encoding="utf-8").read()



def test_finalize_live_ts_rejects_corrupt_remux_mp4_and_keeps_ts(tmp_path, monkeypatch):
    import types
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "/fake/ffmpeg")
    def fake_run(cmd, **kw):
        # 模拟 ffmpeg 返回 0 却只写出 ftyp+moov+free 空壳（无 mdat）：不能当完整 MP4 交付
        ftyp = (24).to_bytes(4, "big") + b"ftypisom" + b"\x00\x00\x02\x00" + b"isommp41"
        moov = (16).to_bytes(4, "big") + b"moov" + b"\x00" * 8
        free = (40000).to_bytes(4, "big") + b"free" + b"\x00" * (40000 - 8)
        with open(cmd[-1], "wb") as f:
            f.write(ftyp + moov + free)
        return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
    monkeypatch.setattr(bw.subprocess, "run", fake_run)
    from media_fixtures import VALID_TS_LONG
    ts = tmp_path / "temp_live.ts"
    ts.write_bytes(VALID_TS_LONG)
    fp = bw._finalize_live_ts(str(ts), "测试直播", "tag")
    assert fp.endswith(".ts") and os.path.isfile(fp) and os.path.getsize(fp) == len(VALID_TS_LONG)
