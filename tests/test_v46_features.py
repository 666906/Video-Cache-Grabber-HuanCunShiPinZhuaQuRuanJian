# -*- coding: utf-8 -*-
"""v4.6.0 功能回归测试：
  选择性 TLS 透传 / 媒体正文有限嗅探 / HLS 广告状态机 / 直播自愈重试 /
  HLS 手动密钥修复（AES-128 / MAP / BYTERANGE / 主清单 / 校验）/ GUI 配置与验证。
"""
import base64
import http.server
import json
import os
import threading
import urllib.parse
from types import SimpleNamespace

import pytest

import app_core as core
import browser_addon as ba
import browser_worker as bw
import hls_repair as hr


# ======================================================================
# 通用辅助
# ======================================================================
def _write(path, data, binary=False):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    mode = "wb" if binary else "w"
    kw = {} if binary else {"encoding": "utf-8"}
    with open(str(path), mode, **kw) as f:
        f.write(data)


class FakeHeaders(dict):
    def get(self, key, default=None):
        if key in self:
            return self[key]
        low = str(key).lower()
        for k, v in self.items():
            if str(k).lower() == low:
                return v
        return default


def _flow(url, *, status=200, headers=None, body=b"", req_headers=None):
    u = urllib.parse.urlparse(url)
    req = SimpleNamespace(
        host=u.hostname or "", path=u.path or "/", pretty_url=url, url=url,
        headers=FakeHeaders(req_headers or {}), content=b"", method="GET",
    )
    resp = SimpleNamespace(status_code=status, headers=FakeHeaders(headers or {}), content=body)
    return SimpleNamespace(request=req, response=resp, metadata={})


@pytest.fixture(autouse=True)
def _clean_addon_state():
    with ba._LOCK:
        ba._QUEUED.clear()
        ba._QUEUED_AT.clear()
        ba._PAGE_SEEN.clear()
        ba._FAILED_KEYS.clear()
        if hasattr(ba, "_LAST_SITE_PAGE"):
            ba._LAST_SITE_PAGE.clear()
    ba._TLS_RULES_CACHE["key"] = "init"
    ba._TLS_RULES_CACHE["rules"] = None
    ba._TLS_RULES_CACHE["logged"] = {}
    for p in (ba.JOBS, ba.AUTOLOG):
        try:
            os.remove(p)
        except Exception:
            pass
    yield


def _jobs():
    if not os.path.isfile(ba.JOBS):
        return []
    with open(ba.JOBS, "r", encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


# ======================================================================
# 1. 配置与校验
# ======================================================================
def test_v46_defaults_flags_and_config_fields():
    assert core.APP_VERSION == "5.2.7"
    flags = core.DEFAULT_FEATURE_FLAGS
    for name in ("hls_strict_fragments", "hls_manual_repair", "selective_mitm",
                 "media_body_sniff", "live_segment_recover", "hls_ad_filter"):
        assert flags.get(name) is True
    d = core.DEFAULT_CONFIG
    assert d["tls_passthrough"] == "" and d["hls_custom_key"] == "" and d["hls_custom_iv"] == ""
    assert core.validate_config(dict(d)) == []


@pytest.mark.parametrize("raw,want", [
    ("Example.COM\n*.Example.com, !force.example.com", "example.com,*.example.com,!force.example.com"),
    ("https://user:pass@Host.Example:8443/a/b?x=1", "host.example"),
    ("host.example:8080", "host.example"),
    ("a.example，b.example；c.example", "a.example,b.example,c.example"),
    (["a.example", "A.example", "bad host/path", "!", "...", "!b.example"], "a.example,!b.example"),
    (None, ""),
])
def test_normalize_tls_passthrough(raw, want):
    assert core.normalize_tls_passthrough(raw) == want


def test_parse_hls_material_formats():
    key = bytes(range(16))
    assert core.parse_hls_material(key.hex()) == (key, "")
    assert core.parse_hls_material("0x" + key.hex().upper()) == (key, "")
    assert core.parse_hls_material(base64.b64encode(key).decode()) == (key, "")
    assert core.parse_hls_material("abcdefghijklmnop") == (b"abcdefghijklmnop", "")
    assert core.parse_hls_material("  abcd efgh ijkl mnop  ") == (b"abcdefghijklmnop", "")
    assert core.parse_hls_material("") == (None, "")
    assert core.parse_hls_material("not-a-valid-key") == (None, "invalid")


def test_validate_config_tls_and_hls_errors():
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["save_dir"] = os.path.abspath(".")
    cfg["link_dir"] = os.path.abspath(".")
    cfg["language"] = "zh"
    cfg["tls_passthrough"] = "ok.example\nbad host/xx"
    errs = core.validate_config(cfg)
    assert any("TLS" in e for e in errs)
    cfg["tls_passthrough"] = "*.ok.example, !force.ok.example"
    cfg["hls_custom_key"] = "xyz"
    errs = core.validate_config(cfg)
    assert any("HLS 手动密钥" in e for e in errs)
    cfg["hls_custom_key"] = "00" * 16
    cfg["hls_custom_iv"] = "12345"
    errs = core.validate_config(cfg)
    assert any("HLS 手动 IV" in e for e in errs)
    cfg["hls_custom_iv"] = "0x" + "11" * 16
    assert core.validate_config(cfg) == []


def test_save_config_writes_tls_rules_file_and_worker_env(monkeypatch, tmp_path):
    cfgp = str(tmp_path / "config.json")
    tlsf = str(tmp_path / "tls_passthrough.txt")
    fff = str(tmp_path / "feature_flags.json")
    monkeypatch.setattr(core, "TLS_RULES_FILE", tlsf)
    monkeypatch.setattr(core, "FEATURE_FLAGS_FILE", fff)
    cfg = dict(core.DEFAULT_CONFIG)
    cfg.update({
        "save_dir": str(tmp_path / "out"), "link_dir": str(tmp_path / "link"),
        "tls_passthrough": "Example.com, https://Foo.Example:443/x, !force.example",
        "hls_custom_key": "  " + "ab" * 16 + "  ", "hls_custom_iv": "cd" * 16,
    })
    core.save_config(cfg, path=cfgp)
    with open(tlsf, "r", encoding="utf-8") as f:
        assert f.read() == "example.com,foo.example,!force.example"
    with open(fff, "r", encoding="utf-8") as f:
        assert json.load(f)["feature_flags"]["selective_mitm"] is True
    loaded = core.load_config(cfgp)
    assert loaded["tls_passthrough"] == "example.com,foo.example,!force.example"
    assert loaded["hls_custom_key"] == "ab" * 16 and loaded["hls_custom_iv"] == "cd" * 16
    env = core._worker_env(str(tmp_path / "out"), "", loaded)
    assert env["DY_TLS_PASSTHROUGH"] == "example.com,foo.example,!force.example"
    assert env["DY_HLS_CUSTOM_KEY"] == "ab" * 16 and env["DY_HLS_CUSTOM_IV"] == "cd" * 16


def test_translate_event_v46(monkeypatch):
    monkeypatch.setattr(core._i18n, "get_language", lambda: "zh")
    assert "TLS 透传" in core.translate_event({"event": "tls-passthrough", "host": "x.example", "t": "1"})
    assert "HLS 修复成功" in core.translate_event({"event": "hls-repair-saved", "title": "t", "file": "a.mp4", "t": "1"})
    zh = core.translate_event({"event": "tls-passthrough", "host": "x.example", "t": "1"}, lang="en")
    assert "TLS passthrough" in zh


# ======================================================================
# 2. 选择性 TLS 透传与流式响应
# ======================================================================
def test_tls_rules_builtin_user_negation_and_hot_reload(monkeypatch, tmp_path):
    rulef = str(tmp_path / "tls.txt")
    monkeypatch.setattr(ba, "TLS_RULES_FILE", rulef)
    monkeypatch.setattr(ba, "_DEFAULT_TLS_PASSTHROUGH", ("secure.example",))
    monkeypatch.setattr(ba, "_flag", lambda name: True)
    _write(rulef, "*.bypass.test\n!force.bypass.test\nhttps://url.example:8443/x\nhost.example:8080\n")
    assert ba._tls_should_bypass("secure.example") is True
    assert ba._tls_should_bypass("sub.secure.example") is True
    assert ba._tls_should_bypass("bypass.test") is True and ba._tls_should_bypass("a.b.bypass.test") is True
    assert ba._tls_should_bypass("force.bypass.test") is False
    assert ba._tls_should_bypass("url.example") is True and ba._tls_should_bypass("host.example") is True
    assert ba._tls_should_bypass("localhost") is False and ba._tls_should_bypass("127.0.0.1") is False
    # 文件热更新：第二次写入不同大小内容，缓存 key 变化立即生效
    _write(rulef, "other.example\n!secure.example\n")
    assert ba._tls_should_bypass("other.example") is True
    assert ba._tls_should_bypass("secure.example") is False
    # 环境变量兜底
    monkeypatch.setattr(ba, "TLS_RULES_FILE", str(tmp_path / "missing.txt"))
    monkeypatch.setenv("DY_TLS_PASSTHROUGH", "env.example")
    assert ba._tls_should_bypass("env.example") is True
    # 开关关闭
    monkeypatch.setattr(ba, "_flag", lambda name: name != "selective_mitm")
    assert ba._tls_should_bypass("env.example") is False


def test_tls_clienthello_sets_ignore_connection_and_logs_once(monkeypatch):
    logs = []
    monkeypatch.setattr(ba, "_flag", lambda name: True)
    monkeypatch.setattr(ba, "_tls_should_bypass", lambda h: h == "secure.example")
    monkeypatch.setattr(ba, "_log", lambda ev: logs.append(ev))
    cap = ba.BrowserCapture()
    d = SimpleNamespace(client_hello=SimpleNamespace(sni="Secure.Example"), ignore_connection=False)
    cap.tls_clienthello(d)
    assert d.ignore_connection is True
    assert len(logs) == 1 and logs[0]["event"] == "tls-passthrough"
    cap.tls_clienthello(d)
    assert len(logs) == 1  # 600s 内去重
    d2 = SimpleNamespace(client_hello=SimpleNamespace(sni="normal.example"), ignore_connection=False)
    cap.tls_clienthello(d2)
    assert d2.ignore_connection is False
    cap.tls_clienthello(SimpleNamespace())  # 异常形态静默忽略


def test_responseheaders_streams_large_media_only(monkeypatch):
    cap = ba.BrowserCapture()

    def check(url, headers, want_stream):
        fl = _flow(url, headers=headers)
        cap.responseheaders(fl)
        assert bool(getattr(fl.response, "stream", False)) is want_stream, url
        assert bool(fl.metadata.get("dy_streamed")) is want_stream, url

    check("https://cdn.example/movie.mp4", {"content-type": "video/mp4", "content-length": str(5 * 1024 * 1024)}, True)
    check("https://cdn.example/small.mp4", {"content-type": "video/mp4", "content-length": "100000"}, False)
    check("https://cdn.example/blob", {"content-type": "application/octet-stream", "content-length": str(17 * 1024 * 1024)}, True)
    check("https://cdn.example/blob", {"content-type": "application/octet-stream", "content-length": str(9 * 1024 * 1024)}, False)
    check("https://cdn.example/blob", {"content-type": "application/octet-stream", "content-length": "100000"}, False)
    # v4.6.0 审查修复：chunked / 无 Content-Length 的二进制或媒体后缀响应直接流式，避免整段缓冲进内存
    check("https://cdn.example/blob", {"content-type": "application/octet-stream"}, True)
    check("https://cdn.example/movie.mp4", {"content-type": "video/mp4"}, True)
    check("https://cdn.example/unknown", {}, True)
    check("https://cdn.example/api", {"content-type": "application/json"}, False)
    check("https://cdn.example/live.m3u8", {"content-type": "application/vnd.apple.mpegurl", "content-length": "5000000"}, False)
    check("https://cdn.example/audio.m4a", {"content-type": "audio/mp4", "content-length": str(3 * 1024 * 1024)}, True)
    check("https://cdn.example/live", {"content-type": "audio/mpegurl", "content-length": str(3 * 1024 * 1024)}, False)
    bad = _flow("https://cdn.example/x.mp4", status=404, headers={"content-type": "video/mp4", "content-length": "5000000"})
    cap.responseheaders(bad)
    assert not getattr(bad.response, "stream", False)


# ======================================================================
# 3. 正文/魔数/JSON 有限嗅探
# ======================================================================
def test_sniff_response_body_skips_known_media_without_reading():
    # v4.6.0 审查修复：URL 后缀/Content-Type 已明确媒体时不应再访问 resp.content（防止整段视频被读入内存）
    accessed = {"n": 0}

    class _R:
        status_code = 200
        headers = FakeHeaders({"content-type": "application/octet-stream", "content-length": "1000000"})

        @property
        def content(self):
            accessed["n"] += 1
            return b"x" * 100

    fl = SimpleNamespace(request=SimpleNamespace(), response=_R(), metadata={})
    assert ba._sniff_response_body(fl, "application/octet-stream", "https://cdn.example/movie.mp4") is None
    assert ba._sniff_response_body(fl, "video/mp4", "https://cdn.example/noext") is None
    assert accessed["n"] == 0


def test_sniff_media_bytes_cases():
    assert ba._sniff_media_bytes(b"#EXTM3U\n#EXT-X-ENDLIST\n") == {"kind": "hls", "ext": ".m3u8", "live_hint": False}
    assert ba._sniff_media_bytes(b"#EXTM3U\n#EXTINF:4,\nseg.ts\n")["live_hint"] is True
    master = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=100\nlow.m3u8\n"
    assert ba._sniff_media_bytes(master)["live_hint"] is False
    assert ba._sniff_media_bytes(b'<?xml version="1.0"?><MPD><Period/></MPD>')["kind"] == "dash"
    mp4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 32
    assert ba._sniff_media_bytes(mp4)["ext"] == ".mp4"
    assert ba._sniff_media_bytes(b"\x00\x00\x00\x18ftypqt  " + b"\x00" * 32)["ext"] == ".mov"
    assert ba._sniff_media_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 16)["ext"] == ".webm"
    assert ba._sniff_media_bytes(b"FLV\x01" + b"\x00" * 16)["ext"] == ".flv"
    assert ba._sniff_media_bytes(b"\x47" + b"\x00" * 187) is None  # TS 分片不按正文嗅探为完整视频
    assert ba._sniff_media_bytes(b"<html><body>hello</body></html>", "text/html") is None
    assert ba._sniff_media_bytes(b"", "video/mp4") is None


def test_sniff_json_media_urls_nested_relative_limit_and_ads():
    data = json.dumps({
        "data": {
            "play": {"url": "/media/v.mp4?token=1"},
            "stream": "//cdn.example.com/live/a.m3u8",
            "items": [
                "https://cdn.example.com/x.m3u8", "https://cdn.example.com/x.m3u8",
                "https://ad.doubleclick.net/ad/a.mp4", "https://cdn.example.com/b.webm",
            ],
        },
        "extra": ["https://cdn.example.com/c.mp4", "https://cdn.example.com/d.mp4"],
    }).encode("utf-8")
    got = ba._sniff_json_media_urls(data, "https://site.example/page/index.html")
    urls = [x[0] for x in got]
    assert "https://site.example/media/v.mp4?token=1" in urls
    assert "https://cdn.example.com/live/a.m3u8" in urls
    assert not any("doubleclick" in u for u in urls)
    assert len(got) <= 4 and len(urls) == len(set(urls))
    assert ("https://cdn.example.com/x.m3u8", "hls", ".m3u8") in got
    assert ba._sniff_json_media_urls(b"not json", "https://x/") == []
    assert ba._sniff_json_media_urls(b"{}", "https://x/") == []


def test_sniff_response_body_guards(monkeypatch):
    m3 = b"#EXTM3U\n#EXT-X-ENDLIST\n"
    fl = _flow("https://cdn.example/list", headers={"content-length": "30"}, body=m3)
    assert ba._sniff_response_body(fl, "application/octet-stream", "https://cdn.example/list")["kind"] == "hls"
    fl.metadata["dy_streamed"] = True
    assert ba._sniff_response_body(fl, "application/octet-stream", fl.request.pretty_url) is None
    fl2 = _flow("https://cdn.example/big", headers={"content-length": str(20 * 1024 * 1024)}, body=m3)
    assert ba._sniff_response_body(fl2, "application/octet-stream", fl2.request.pretty_url) is None
    fl3 = _flow("https://cdn.example/x", status=404, body=m3)
    assert ba._sniff_response_body(fl3, "application/octet-stream", fl3.request.pretty_url) is None
    monkeypatch.setattr(ba, "_flag", lambda name: name != "media_body_sniff")
    assert ba._sniff_response_body(_flow("https://cdn.example/list", body=m3), "application/octet-stream", "https://cdn.example/list") is None


def test_handle_direct_media_sniffs_octet_stream_and_json(monkeypatch):
    mp4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 200000
    url = "https://cdn.example.com/download?id=5"
    fl = _flow(url, headers={"content-type": "application/octet-stream", "content-length": str(9 * 1024 * 1024)},
               body=mp4, req_headers={"referer": "https://page.example/watch/1"})
    fl.request.headers = FakeHeaders({"referer": "https://page.example/watch/1"})
    ba.BrowserCapture().responseheaders(fl)
    assert not getattr(fl.response, "stream", False)  # 8–16MB 未知类型不能流式，否则正文嗅探拿不到文件头
    ba._handle_direct_media(fl, url, "application/octet-stream", "/download")
    jobs = _jobs()
    assert len(jobs) == 1 and jobs[0]["ext"] == ".mp4" and jobs[0]["media_type"] == "progressive"
    assert jobs[0]["live_hint"] is False and jobs[0]["clen"] == 9 * 1024 * 1024

    # JSON 接口里嗅探出的候选直链分别入队
    with ba._LOCK:
        ba._QUEUED.clear(); ba._QUEUED_AT.clear()
    try:
        os.remove(ba.JOBS)
    except Exception:
        pass
    jurl = "https://api.example.com/playinfo"
    body = json.dumps({"video": {"url": "https://cdn.example.com/a.m3u8"},
                       "backup": "https://cdn.example.com/b.mp4"}).encode()
    fl2 = _flow(jurl, headers={"content-type": "application/json", "content-length": str(len(body))}, body=body)
    ba._handle_direct_media(fl2, jurl, "application/json", "/playinfo")
    jobs = _jobs()
    exts = sorted(j["ext"] for j in jobs)
    assert exts == [".m3u8", ".mp4"]
    assert {j["media_type"] for j in jobs} == {"hls", "progressive"}

    # 伪装成 text/plain 的错误 HTML/文本，既非媒体也非 JSON → 不入队
    with ba._LOCK:
        ba._QUEUED.clear(); ba._QUEUED_AT.clear()
    try:
        os.remove(ba.JOBS)
    except Exception:
        pass
    turl = "https://cdn.example.com/video.mp4"
    fl3 = _flow(turl, headers={"content-type": "text/html", "content-length": "5000"},
                body=b"<html>403 forbidden</html>")
    ba._handle_direct_media(fl3, turl, "text/html", "/video.mp4")
    assert _jobs() == []


# ======================================================================
# 4. HLS 广告状态机 / VOD 严格缺片参数
# ======================================================================
def test_filter_m3u8_ads_preserves_key_map_state_tags():
    text = ("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:4\n"
            "#EXT-X-KEY:METHOD=AES-128,URI=\"main.key\"\n"
            "#EXTINF:4.0,\nmain1.ts\n"
            "#EXT-X-CUE-OUT:30\n"
            "#EXT-X-KEY:METHOD=AES-128,URI=\"ad.key\"\n"
            "#EXT-X-MAP:URI=\"init.mp4\"\n"
            "#EXTINF:4.0,\n/ad/ad1.ts\n"
            "#EXT-X-CUE-OUT-CONT:ElapsedTime=4\n"
            "#EXTINF:4.0,\n/ad/ad2.ts\n"
            "#EXT-X-CUE-IN\n"
            "#EXT-X-KEY:METHOD=AES-128,URI=\"main2.key\"\n"
            "#EXTINF:4.0,\nmain2.ts\n#EXT-X-ENDLIST\n")
    out, removed = bw._filter_m3u8_ads(text, base_url="https://cdn.example/live/index.m3u8")
    assert removed == 2
    lines = out.splitlines()
    assert "https://cdn.example/live/main1.ts" in lines and "https://cdn.example/live/main2.ts" in lines
    assert not any("ad1.ts" in l or "ad2.ts" in l for l in lines)
    assert any("ad.key" in l for l in lines) and any("init.mp4" in l for l in lines)
    assert any("main2.key" in l for l in lines)
    # main2 前最后一个 KEY 必须是 main2.key（广告 key 不会覆盖正片密钥）
    idx_main2 = lines.index("https://cdn.example/live/main2.ts")
    prev_keys = [l for l in lines[:idx_main2] if l.startswith("#EXT-X-KEY")]
    assert prev_keys and "main2.key" in prev_keys[-1]
    assert "CUE" not in out and "DATERANGE" not in out


def test_filter_m3u8_ads_strips_utf8_bom_and_keeps_extm3u():
    # v4.6.0 审查修复：带 UTF-8 BOM 的清单不能把 BOM 行当成 URI 导致 #EXTM3U 丢失
    text = ("\ufeff#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\nmain1.ts\n"
            "#EXT-X-CUE-OUT\n#EXTINF:4.0,\n/ads/ad1.ts\n#EXT-X-CUE-IN\n#EXTINF:4.0,\nmain2.ts\n#EXT-X-ENDLIST\n")
    out, removed = bw._filter_m3u8_ads(text, base_url="https://cdn.example/v/index.m3u8")
    assert removed == 1
    lines = out.splitlines()
    assert lines[0] == "#EXTM3U"
    assert "https://cdn.example/v/main1.ts" in lines and "https://cdn.example/v/main2.ts" in lines
    assert not any("ad1.ts" in l for l in lines)


def test_strip_cross_domain_cookie_helper():
    h1 = {"cookie": "a=1", "referer": "https://x"}
    h2 = {"cookie": "a=1"}
    # 同域（子域名）：保留
    bw._strip_cross_domain_cookie(["https://a.example.com/1.m3u8", "https://cdn.example.com/2.m3u8"], [h1, h2])
    assert h1.get("cookie") == "a=1" and h2.get("cookie") == "a=1"
    # 跨注册域：两份都剥离，其他头保留
    bw._strip_cross_domain_cookie(["https://a.example.com/1.m3u8", "https://other.test/2.m3u8"], [h1, h2])
    assert "cookie" not in h1 and "cookie" not in h2 and h1.get("referer") == "https://x"


def test_build_args_abort_on_unavailable_fragments_flag(monkeypatch, tmp_path):
    outfile = str(tmp_path / "v.mp4")
    _write(outfile, b"\x00" * 40000, binary=True)
    monkeypatch.setattr(bw, "_SAFE_MODE", False)
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda u: False)
    monkeypatch.setattr(bw, "_ytdlp_path", lambda: "/fake/yt-dlp")
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    monkeypatch.setattr(bw, "_write_cookie_jar", lambda: "")
    monkeypatch.setattr(bw, "_youtube_fallback_arg_sets", lambda u: [])
    monkeypatch.setattr(bw, "_proxy_for_request", lambda u: "")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_site_adapter_for", lambda **k: None)
    monkeypatch.setattr(bw, "_http_get_text", lambda *a, **k: "")
    monkeypatch.setattr(bw, "ROOT", str(tmp_path / "root"))
    os.makedirs(bw.ROOT, exist_ok=True)
    monkeypatch.setattr(bw, "OUT", str(tmp_path / "out"))
    os.makedirs(bw.OUT, exist_ok=True)
    seen = []
    monkeypatch.setattr(bw, "_run_ytdlp_once",
                        lambda args, out_dir, **k: seen.append(list(args)) or (0, outfile, False, []))
    fp, err = bw._run_ytdlp("https://cdn.example/v/index.m3u8", title_hint="t", site="s", extra_kind="hls")
    assert err == "" and fp == outfile
    assert "--abort-on-unavailable-fragments" in seen[-1]
    bw._FLAGS_TLS.snap = {"hls_strict_fragments": False}
    try:
        fp2, err2 = bw._run_ytdlp("https://cdn.example/v/index.m3u8", title_hint="t", site="s", extra_kind="hls")
    finally:
        bw._FLAGS_TLS.snap = None
    assert err2 == "" and fp2 == outfile
    assert "--abort-on-unavailable-fragments" not in seen[-1]
    # 页面任务不使用该 HLS 选项
    fp3, err3 = bw._run_ytdlp("https://example.com/watch/1", title_hint="t", site="s", extra_kind="page")
    assert err3 == "" and "--abort-on-unavailable-fragments" not in seen[-1]


# ======================================================================
# 5. 直播自愈重试
# ======================================================================
def _live_setup(monkeypatch, tmp_path, fake_record, fake_finalize=None):
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", -1)
    monkeypatch.setattr(bw, "LIVE_SEGMENT_SECONDS", 0)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_site_adapter_for", lambda **k: None)
    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    monkeypatch.setenv("DY_LIVE_RETRY_DELAY", "0")
    events = []
    monkeypatch.setattr(bw, "_event", lambda ev, **kw: events.append((ev, kw)))

    def default_finalize(temp_ts, safe, tag):
        fp = str(tmp_path / (safe + ".mp4"))
        _write(fp, b"\x00" * (40 * 1024), binary=True)
        return fp

    monkeypatch.setattr(bw, "_finalize_live_ts", fake_finalize or default_finalize)
    return events


def test_refresh_live_source_strips_cookie_for_cross_domain_inputs(monkeypatch):
    # v4.6.0 审查修复：刷新直播源后多个输入流跨注册域时也必须重新剥离 Cookie
    monkeypatch.setattr(bw, "_classify_live_job", lambda job: {
        "type": "page", "urls": ["https://a.example.com/v.m3u8", "https://other.test/a.m3u8"],
        "headers": {"referer": "https://page.example/watch"}, "stream_cookie_explicit": False})
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "sid=secret")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    job = {"kind": "page", "url": "https://page.example/watch", "title": "t"}
    out = bw._refresh_live_source(job, {"type": "page"}, {"cookie": "old=1"}, {"cookie": "old=1"},
                                  "https://page.example/watch", "测试站")
    assert out is not None
    urls, hdr, raw, info, proxy = out
    assert "cookie" not in hdr and "cookie" not in raw
    assert hdr.get("referer") == "https://page.example/watch"


def test_live_recover_retries_retryable_error_and_succeeds(monkeypatch, tmp_path):
    calls = []

    def fake_record(urls, temp_ts, hdr, max_sec, proxy=""):
        calls.append(list(urls))
        if len(calls) == 1:
            return False, "ffmpeg exited with code 1", False
        _write(temp_ts, b"\x00" * (40 * 1024), binary=True)
        return True, "", False

    events = _live_setup(monkeypatch, tmp_path, fake_record)
    job = {"key": "lr1", "kind": "direct", "url": "https://cdn.example/live.m3u8", "site": "网页视频",
           "title": "直播自愈", "headers": {"referer": "https://live.example/x"}}
    res = bw._process_live_job(job, {"type": "direct"})
    assert res["status"] == "saved" and len(calls) == 2
    assert any("重试" in str(kw.get("msg") or "") for ev, kw in events if ev == "browser-progress")


def test_live_recover_stops_on_non_retryable_error_and_respects_flag(monkeypatch, tmp_path):
    calls = []

    def fake_no_data(urls, temp_ts, hdr, max_sec, proxy=""):
        calls.append(1)
        return False, "没有新数据，直播可能已结束", False

    _live_setup(monkeypatch, tmp_path, fake_no_data)
    job = {"key": "lr2", "kind": "direct", "url": "https://cdn.example/live.m3u8", "site": "网页视频",
           "title": "直播结束", "headers": {}}
    res = bw._process_live_job(job, {"type": "direct"})
    assert res["status"] == "failed" and len(calls) == 1

    calls.clear()

    def fake_err(urls, temp_ts, hdr, max_sec, proxy=""):
        calls.append(1)
        return False, "ffmpeg exited with code 1", False

    monkeypatch.setattr(bw, "_record_live_ts", fake_err)
    bw._FLAGS_TLS.snap = {"live_segment_recover": False}
    try:
        res2 = bw._process_live_job(job, {"type": "direct"})
    finally:
        bw._FLAGS_TLS.snap = None
    assert res2["status"] == "failed" and len(calls) == 1


# ======================================================================
# 6. HLS 修复器：清单解析、本地 HTTP 端到端、校验与 worker 接入
# ======================================================================
class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        r = self.server.routes.get(path)
        if r is None:
            self.send_response(404)
            self.end_headers()
            return
        data = r["body"]
        status = int(r.get("status", 200))
        hdrs = dict(r.get("headers") or {})
        rng = self.headers.get("Range") if r.get("support_range") else None
        if rng and rng.startswith("bytes=") and status == 200:
            try:
                a, b = rng[6:].split("-", 1)
                a = int(a)
                b = int(b) if b else len(data) - 1
                data = data[a:b + 1]
                status = 206
                hdrs["Content-Range"] = "bytes %d-%d/%d" % (a, b, len(r["body"]))
            except Exception:
                pass
        self.send_response(status)
        hdrs.setdefault("Content-Type", "application/octet-stream")
        hdrs["Content-Length"] = str(len(data))
        for k, v in hdrs.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)


class _Server:
    def __init__(self, routes):
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.routes = routes
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.httpd.shutdown()
        self.httpd.server_close()

    def url(self, path):
        return "http://127.0.0.1:%d%s" % (self.port, path)


def _ts_bytes(packets=210, seed=1):
    out = bytearray()
    for i in range(packets):
        out.append(0x47)
        out.extend(bytes(((i * 7 + j * 13 + seed) % 256) for j in range(187)))
    return bytes(out)


def _aes_encrypt(data, key, iv):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    pad = 16 - (len(data) % 16)
    pt = data + bytes([pad]) * pad
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return enc.update(pt) + enc.finalize()


def test_parse_media_sequence_byterange_map_and_master():
    text = ("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-MEDIA-SEQUENCE:7\n"
            "#EXT-X-KEY:METHOD=AES-128,URI=\"k.bin\",IV=0x00000000000000000000000000000001\n"
            "#EXT-X-MAP:URI=\"init.mp4\"\n"
            "#EXT-X-BYTERANGE:100@0\n#EXTINF:4.0,\nseg.m4s\n"
            "#EXT-X-BYTERANGE:50\n#EXTINF:4.0,\nseg.m4s\n"
            "#EXT-X-KEY:METHOD=NONE\n#EXTINF:4.0,\nplain.ts\n#EXT-X-ENDLIST\n")
    parsed = hr._parse_media(text, "https://cdn.example/v/index.m3u8")
    assert parsed["has_endlist"] is True
    segs = parsed["segments"]
    assert [s["seq"] for s in segs] == [7, 8, 9]
    assert segs[0]["uri"] == "https://cdn.example/v/seg.m4s"
    assert segs[0]["byterange"] == (100, 0) and segs[1]["byterange"] == (50, 100)
    assert segs[0]["map"]["uri"] == "https://cdn.example/v/init.mp4"
    assert segs[0]["key"]["method"] == "AES-128" and segs[2]["key"] is None
    master = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=1280x720\nhi.m3u8\n" \
             "#EXT-X-STREAM-INF:BANDWIDTH=300000\nlo.m3u8\n"
    vs = hr._parse_master(master, "https://cdn.example/v/master.m3u8")
    assert [(v[0], v[2]) for v in vs] == [(800000, "https://cdn.example/v/hi.m3u8"),
                                           (300000, "https://cdn.example/v/lo.m3u8")]


def test_hls_repair_redirect_handler_strips_credentials_cross_host():
    # v4.6.0 审查修复：跨域名重定向不把 Cookie/Authorization/Origin 带给第三方域，同域重定向保留
    import urllib.request
    h = hr._SafeRepairRedirectHandler()
    req = urllib.request.Request("https://origin.example/a.m3u8", headers={
        "Cookie": "sid=1", "Authorization": "Bearer t", "Origin": "https://origin.example",
        "Referer": "https://origin.example/page"})
    cross = h.redirect_request(req, None, 302, "Found", {}, "https://cdn.other.example/b.m3u8")
    keys = {k.lower() for k in cross.headers.keys()}
    assert not (keys & {"cookie", "authorization", "origin"})
    assert "referer" in keys
    same = h.redirect_request(req, None, 302, "Found", {}, "https://origin.example/c.m3u8")
    keys2 = {k.lower() for k in same.headers.keys()}
    assert "cookie" in keys2 and "authorization" in keys2


def test_hls_repair_unencrypted_byterange_map_and_master_selection(tmp_path):
    init = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 24 + b"moov" + b"\x00" * (4096 - 40)
    seg1 = b"\x00\x00\x00\x20moof" + b"\x01" * (16000 - 8)
    seg2 = b"\x00\x00\x00\x20moof" + b"\x02" * (16000 - 8)
    media_file = seg1 + seg2
    routes = {
        "/v/master.m3u8": {"body": (b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=100000\nlow.m3u8\n"
                                    b"#EXT-X-STREAM-INF:BANDWIDTH=900000\nhigh.m3u8\n")},
        "/v/low.m3u8": {"body": b"#EXTM3U\n#EXTINF:1,\nlow.ts\n#EXT-X-ENDLIST\n"},
        "/v/low.ts": {"body": b"\x47" + b"\x00" * 100},
        "/v/high.m3u8": {"body": (b"#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-MAP:URI=\"init.mp4\"\n"
                                  b"#EXT-X-BYTERANGE:16000@0\n#EXTINF:4,\nseg.m4s\n"
                                  b"#EXT-X-BYTERANGE:16000\n#EXTINF:4,\nseg.m4s\n#EXT-X-ENDLIST\n")},
        "/v/init.mp4": {"body": init},
        "/v/seg.m4s": {"body": media_file, "support_range": True},
    }
    with _Server(routes) as srv:
        out_mp4 = str(tmp_path / "out.mp4")
        fp, err = hr.repair_hls_to_file(srv.url("/v/master.m3u8"), out_mp4, ffmpeg_path="",
                                        work_dir=str(tmp_path / "work"))
        assert err == "" and fp == out_mp4
        with open(fp, "rb") as f:
            got = f.read()
        assert got == init + seg1 + seg2
    assert os.listdir(str(tmp_path / "work")) == []  # 临时目录清理


def test_hls_repair_aes128_playlist_key_and_sequence_iv(tmp_path):
    key = bytes(range(16))
    iv0 = bytes(16)
    iv6 = (6).to_bytes(16, "big")
    iv7 = (7).to_bytes(16, "big")
    ts0, ts1, ts2 = _ts_bytes(seed=1), _ts_bytes(seed=2), _ts_bytes(seed=3)
    routes = {
        "/aes/key.bin": {"body": key},
        "/aes/index.m3u8": {"body": (b'#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n'
                                    b'#EXT-X-MEDIA-SEQUENCE:5\n'
                                    b'#EXT-X-KEY:METHOD=AES-128,URI="key.bin",IV=0x' + iv0.hex().encode() + b'\n'
                                    b'#EXTINF:4,\nseg0.ts\n'
                                    b'#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n'
                                    b'#EXTINF:4,\nseg1.ts\n#EXTINF:4,\nseg2.ts\n#EXT-X-ENDLIST\n')},
        "/aes/seg0.ts": {"body": _aes_encrypt(ts0, key, iv0)},
        "/aes/seg1.ts": {"body": _aes_encrypt(ts1, key, iv6)},
        "/aes/seg2.ts": {"body": _aes_encrypt(ts2, key, iv7)},
    }
    with _Server(routes) as srv:
        dest_mp4 = str(tmp_path / "a.mp4")
        dest_ts = str(tmp_path / "a.ts")
        seen = []
        fp, err = hr.repair_hls_to_file(srv.url("/aes/index.m3u8"), dest_mp4, dest_ts=dest_ts,
                                        ffmpeg_path="", progress=lambda d, t: seen.append((d, t)),
                                        work_dir=str(tmp_path))
        assert err == "" and fp == dest_ts
        with open(fp, "rb") as f:
            assert f.read() == ts0 + ts1 + ts2
        assert seen == [(1, 3), (2, 3), (3, 3)]


def test_hls_repair_custom_key_override_wrong_key_and_unencrypted_regression(tmp_path):
    key = b"0123456789abcdef"
    iv = bytes(range(16))
    ts = _ts_bytes(seed=9)
    plain = _ts_bytes(seed=10)
    routes = {
        "/c/key.bin": {"body": b"x", "status": 403},
        "/c/index.m3u8": {"body": (b'#EXTM3U\n#EXT-X-TARGETDURATION:4\n'
                                   b'#EXT-X-KEY:METHOD=AES-128,URI="key.bin",IV=0x' + iv.hex().encode() + b'\n'
                                   b'#EXTINF:4,\nseg.ts\n#EXT-X-ENDLIST\n')},
        "/c/seg.ts": {"body": _aes_encrypt(ts, key, iv)},
        "/u/index.m3u8": {"body": b"#EXTM3U\n#EXTINF:4,\nseg.ts\n#EXT-X-ENDLIST\n"},
        "/u/seg.ts": {"body": plain},
    }
    with _Server(routes) as srv:
        # 清单里的密钥 URI 返回 403，用户手动填 16 字节文本密钥 + hex IV 覆盖成功
        out1 = str(tmp_path / "c1.ts")
        fp, err = hr.repair_hls_to_file(srv.url("/c/index.m3u8"), str(tmp_path / "c1.mp4"), dest_ts=out1,
                                        custom_key=key.decode(), custom_iv="0x" + iv.hex(),
                                        ffmpeg_path="", work_dir=str(tmp_path))
        assert err == "" and fp == out1
        with open(fp, "rb") as f:
            assert f.read() == ts
        # 错误密钥：明确报校验失败且不产出文件
        out2 = str(tmp_path / "c2.ts")
        fp2, err2 = hr.repair_hls_to_file(srv.url("/c/index.m3u8"), str(tmp_path / "c2.mp4"), dest_ts=out2,
                                         custom_key="00" * 16, ffmpeg_path="", work_dir=str(tmp_path))
        assert fp2 == "" and "校验失败" in err2 and not os.path.exists(out2)
        # 回归：未加密清单 + 用户填了密钥，正片不应被误当密文解密
        out3 = str(tmp_path / "u1.ts")
        fp3, err3 = hr.repair_hls_to_file(srv.url("/u/index.m3u8"), str(tmp_path / "u1.mp4"), dest_ts=out3,
                                         custom_key="ab" * 16, ffmpeg_path="", work_dir=str(tmp_path))
        assert err3 == "" and fp3 == out3
        with open(fp3, "rb") as f:
            assert f.read() == plain


def test_hls_repair_rejects_live_playlist_bad_segments_and_bad_proxy(tmp_path):
    routes = {
        "/live.m3u8": {"body": b"#EXTM3U\n#EXTINF:4,\nseg.ts\n"},
        "/gap.m3u8": {"body": b"#EXTM3U\n#EXT-X-GAP\n#EXTINF:4,\nseg.ts\n#EXT-X-ENDLIST\n"},
        "/bad.ts": {"body": b"not-media" * 5000},
        "/bad.m3u8": {"body": b"#EXTM3U\n#EXTINF:4,\nbad.ts\n#EXT-X-ENDLIST\n"},
        "/short.m3u8": {"body": b"#EXTM3U\n#EXTINF:4,\nshort.ts\n#EXT-X-ENDLIST\n"},
        "/short.ts": {"body": _ts_bytes(1)},
        "/drm.m3u8": {"body": b'#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://x"\n'
                              b"#EXTINF:4,\nshort.ts\n#EXT-X-ENDLIST\n"},
    }
    with _Server(routes) as srv:
        fp, err = hr.repair_hls_to_file(srv.url("/live.m3u8"), str(tmp_path / "l.mp4"), ffmpeg_path="", work_dir=str(tmp_path))
        assert fp == "" and "直播" in err
        fp, err = hr.repair_hls_to_file(srv.url("/gap.m3u8"), str(tmp_path / "g.mp4"), ffmpeg_path="", work_dir=str(tmp_path))
        assert fp == "" and "不可用" in err
        fp, err = hr.repair_hls_to_file(srv.url("/bad.m3u8"), str(tmp_path / "b.mp4"), ffmpeg_path="", work_dir=str(tmp_path))
        assert fp == "" and "不是有效" in err
        fp, err = hr.repair_hls_to_file(srv.url("/short.m3u8"), str(tmp_path / "s.mp4"), ffmpeg_path="", work_dir=str(tmp_path))
        assert fp == "" and "过小" in err
        fp, err = hr.repair_hls_to_file(srv.url("/drm.m3u8"), str(tmp_path / "d.mp4"), ffmpeg_path="", work_dir=str(tmp_path))
        assert fp == "" and "SAMPLE-AES" in err
    with pytest.raises(hr.HlsRepairError) as ei:
        hr._http_get("http://127.0.0.1:1/x", proxy="socks5://127.0.0.1:9999")
    assert "不支持该代理协议" in str(ei.value)
    assert hr._looks_like_media(b"\x00" * 1000) is False
    assert hr._looks_like_media(_ts_bytes(2)) is True
    assert hr.parse_key_material("0x" + "0f" * 16) == bytes([15] * 16)
    with pytest.raises(hr.HlsRepairError):
        hr.parse_key_material("bad")


def test_save_direct_job_falls_back_to_hls_repair(monkeypatch, tmp_path):
    ts = _ts_bytes(seed=21)
    routes = {
        "/w/index.m3u8": {"body": b"#EXTM3U\n#EXTINF:4,\nseg.ts\n#EXT-X-ENDLIST\n"},
        "/w/seg.ts": {"body": ts},
        "/w/live.m3u8": {"body": b"#EXTM3U\n#EXTINF:4,\nseg.ts\n"},
    }
    monkeypatch.setattr(bw, "OUT", str(tmp_path / "out"))
    os.makedirs(bw.OUT, exist_ok=True)
    monkeypatch.setattr(bw, "ROOT", str(tmp_path / "root"))
    os.makedirs(bw.ROOT, exist_ok=True)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_sanitize_active", lambda: False)
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_log", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_run_ytdlp", lambda *a, **k: (None, "yt-dlp 模拟失败"))
    with _Server(routes) as srv:
        job = {"key": "hk1", "kind": "direct", "url": srv.url("/w/index.m3u8"), "title": "修复测试",
               "site": "网页视频", "ext": ".m3u8", "headers": {"referer": srv.url("/w/")}}
        fp, err = bw._save_direct_job(job)
        assert err == "" and fp and os.path.isfile(fp) and fp.endswith(".ts")
        with open(fp, "rb") as f:
            assert f.read() == ts
        # 修复也失败（直播清单缺 ENDLIST）：返回组合错误，且不残留半成品文件
        before = set(os.listdir(bw.OUT))
        job2 = dict(job, key="hk2", url=srv.url("/w/live.m3u8"), title="修复失败测试")
        fp2, err2 = bw._save_direct_job(job2)
        assert fp2 is None and "yt-dlp 模拟失败" in err2 and "HLS 修复" in err2 and "ENDLIST" in err2
        assert set(os.listdir(bw.OUT)) == before
        # 超过大文件阈值：修复通道同样遵守 1GB 确认规则（测试用 20000 字节阈值模拟）
        monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "20000")
        monkeypatch.setenv("DY_AUTO_CONFIRM_LARGE", "0")
        job3 = dict(job, key="hk3", title="修复大文件拒绝测试")
        fp3, err3 = bw._save_direct_job(job3)
        assert fp3 is None and ("取消下载" in err3 or "用户取消" in err3)
        assert set(os.listdir(bw.OUT)) == before
        # 用户在主通道 yt-dlp 阶段已拒绝大文件：不得启动修复通道再次下载
        called = []
        monkeypatch.setattr(hr, "repair_hls_to_file", lambda *a, **k: called.append(1) or ("", "x"))
        monkeypatch.setattr(bw, "_run_ytdlp", lambda *a, **k: (None, "用户取消下载（文件约 2.00 GB，超过 1 GB）"))
        fp4, err4 = bw._save_direct_job(dict(job, key="hk4", title="主通道已拒绝"))
        assert fp4 is None and "用户取消下载" in err4 and called == []