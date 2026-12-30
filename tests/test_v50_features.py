# -*- coding: utf-8 -*-
"""v5.0.0 新功能回归测试：
清晰度/编码/自定义格式策略、HLS 清晰度选流与 DRM 识别、DASH 修复器、
JSON/API 嗅探增强、深度嗅探自动注入与白名单扩展、MediaRecorder 分片上传、
非标准媒体（公众号文章/音乐/图集）适配、CLI / MCP / HTTP API。
"""
import json
import os
import threading
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

import app_core as core
import alt_media
import browser_addon as ba
import browser_worker as bw
import dash_repair
import format_policy as fp
import hls_repair
import vc_cli
import vc_mcp


class FakeHeaders(dict):
    def get(self, key, default=None):
        if key in self:
            return self[key]
        low = str(key).lower()
        for k, v in self.items():
            if str(k).lower() == low:
                return v
        return default


def _flow(url, *, method="GET", status=200, headers=None, body=b"", req_headers=None, req_body=b""):
    import urllib.parse
    u = urllib.parse.urlparse(url)
    req = SimpleNamespace(
        host=u.hostname or "", path=(u.path or "/") + (("?" + u.query) if u.query else ""),
        pretty_url=url, url=url, headers=FakeHeaders(req_headers or {}),
        content=req_body if isinstance(req_body, (bytes, bytearray)) else str(req_body).encode("utf-8"),
        method=method,
    )
    resp = SimpleNamespace(status_code=status, headers=FakeHeaders(headers or {}), content=body) if status else None
    return SimpleNamespace(request=req, response=resp, metadata={})


# ======================================================================
# 1. 版本 / 配置 / 格式策略
# ======================================================================
def test_v50_version_defaults_and_validation():
    assert core.APP_VERSION == "6.0.11"
    d = core.DEFAULT_CONFIG
    assert d["video_quality"] == "best" and d["video_codec"] == "auto" and d["custom_format"] == ""
    assert core.DEFAULT_FEATURE_FLAGS["dash_manual_repair"] is True
    assert core.DEFAULT_FEATURE_FLAGS["alt_media_adapters"] is True
    assert core.DEFAULT_FEATURE_FLAGS["deep_sniff_auto"] is True
    assert core.validate_config(dict(d)) == []
    bad = dict(d)
    bad["video_quality"] = "9999p"
    bad["video_codec"] = "mpeg2"
    bad["custom_format"] = "bv; rm -rf /"
    errs = core.validate_config(bad)
    assert len(errs) >= 3
    good = dict(d)
    good["video_quality"] = "1080"
    good["video_codec"] = "h265"
    good["custom_format"] = "bv*[height<=1080]+ba/b"
    assert core.validate_config(good) == []


def test_v50_format_policy_defaults_and_combinations():
    # 默认行为与 v4.9.0 完全一致
    assert fp.selector("h264", "best", "auto", True, False, "") == (
        "bv*[vcodec^=avc1][ext=mp4]+ba[ext=m4a]/"
        "b[ext=mp4][vcodec^=avc1]/bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b")
    assert fp.selector("best", "best", "auto", True, False, "") == (
        "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b[ext=mp4]/b")
    assert fp.selector("best", "best", "auto", False, False, "") == (
        "b[ext=mp4][acodec!=none]/b[ext=mp4]/b[acodec!=none][ext=mp4]/b[acodec!=none]/b")
    # 720p + H.264：受约束且带编码过滤
    sel = fp.selector("best", "720", "h264", True, False, "")
    assert "height<=720" in sel and "vcodec^=avc1" in sel
    # 仅音频
    assert "ba" in fp.selector("h264", "audio", "auto", True, False, "")
    # 自定义优先；非法表达式忽略并回退
    assert fp.selector("h264", "720", "h264", True, False, "bv*[height<=1080]+ba") == "bv*[height<=1080]+ba"
    assert fp.selector("h264", "720", "h264", True, False, "x; rm -rf /").find("height<=720") >= 0
    assert fp.norm_custom_format("bv*[height<=1080]+ba/b") == "bv*[height<=1080]+ba/b"
    assert fp.norm_custom_format("not a format") == ""
    assert fp.norm_custom_format("bv\nba") == ""
    # 归一化别名
    assert fp.norm_quality("1080P") == "1080"
    assert fp.norm_quality("audio_only") == "audio"
    assert fp.norm_codec("h265") == "h265" and fp.norm_codec("AVC") == "h264"


def test_v50_worker_env_and_ytdlp_args_selectors(monkeypatch, tmp_path):
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["link_dir"] = str(tmp_path)
    cfg["video_quality"] = "720"
    cfg["video_codec"] = "h265"
    args = core.build_ytdlp_args("https://example.com/v", cfg, str(tmp_path))
    sel = args[args.index("-f") + 1]
    assert "height<=720" in sel and "vcodec^=hev" in sel
    # worker 环境变量
    monkeypatch.setenv("DY_LINK_FORMAT", "best")
    monkeypatch.setenv("DY_VIDEO_QUALITY", "480")
    monkeypatch.setenv("DY_VIDEO_CODEC", "av1")
    monkeypatch.delenv("DY_CUSTOM_FORMAT", raising=False)
    sel2 = bw._format_selector_env(True, hls=False)
    assert "height<=480" in sel2 and "vcodec^=av01" in sel2
    monkeypatch.setenv("DY_CUSTOM_FORMAT", "bv*[height<=360]+ba")
    assert bw._format_selector_env(True, hls=True) == "bv*[height<=360]+ba"
    monkeypatch.setenv("DY_CUSTOM_FORMAT", "bad;format")
    assert "height<=480" in bw._format_selector_env(True, hls=False)


def test_v50_gui_has_quality_controls_statically():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "douyin_helper.py")
    src = open(path, encoding="utf-8").read()
    for token in ("cmb_quality", "cmb_codec", "edt_custom_format", '"video_quality"', '"video_codec"', '"custom_format"'):
        assert token in src


# ======================================================================
# 2. HLS：DRM 识别 + 清晰度选流
# ======================================================================
def test_v50_hls_drm_detection_and_quality_pick():
    plain = "#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"k.key\"\n#EXTINF:4,\na.ts\n#EXT-X-ENDLIST\n"
    assert hls_repair.detect_hls_drm(plain) == ""
    assert "SAMPLE-AES" in hls_repair.detect_hls_drm("#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"k\"\n")
    assert "KEYFORMAT" in hls_repair.detect_hls_drm(
        "#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"k\",KEYFORMAT=\"urn:uuid:edef8ba9\"\n")
    assert hls_repair.detect_hls_drm("#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"k\",KEYFORMAT=\"identity\"\n") == ""
    variants = [(5000000, "1920x1080", "u1080"), (2500000, "1280x720", "u720"),
                (1200000, "854x480", "u480"), (800000, "", "uunk")]
    sel, ordered = fp.pick_hls_variant(variants, "720")
    assert sel[2] == "u720"
    assert [v[2] for v in ordered[:2]] == ["u720", "u480"]
    # 只有高于上限的档位：选最接近上限的
    sel2, _ = fp.pick_hls_variant([(5000000, "1920x1080", "u1080")], "720")
    assert sel2[2] == "u1080"
    # best 仍取最高码率
    sel3, _ = fp.pick_hls_variant(variants, "best")
    assert sel3[2] == "u1080"


def test_v50_hls_repair_rejects_drm_from_cached_playlist(tmp_path):
    text = "#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"k\"\n#EXTINF:4,\na.ts\n#EXT-X-ENDLIST\n"
    out, err = hls_repair.repair_hls_to_file("https://example.com/a.m3u8", str(tmp_path / "x.mp4"),
                                             playlist_text=text)
    assert out == "" and "DRM" in err


# ======================================================================
# 3. DASH 修复器
# ======================================================================
MPD_TEMPLATE = """<?xml version="1.0"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT12S">
  <Period>
    <AdaptationSet mimeType="video/mp4">
      <SegmentTemplate timescale="1000" duration="4000" startNumber="1" initialization="v_init.mp4" media="v_$Number%03d$.m4s"/>
      <Representation id="v1080" bandwidth="3000000" width="1920" height="1080" codecs="avc1.640028"/>
      <Representation id="v720" bandwidth="1500000" width="1280" height="720" codecs="avc1.64001f"/>
    </AdaptationSet>
    <AdaptationSet mimeType="audio/mp4">
      <SegmentTemplate timescale="1000" duration="4000" initialization="a_init.mp4" media="a_$Number$.m4s"/>
      <Representation id="a1" bandwidth="128000" codecs="mp4a.40.2"/>
    </AdaptationSet>
  </Period>
</MPD>"""

MPD_TIMELINE = """<MPD type="static"><Period><AdaptationSet mimeType="video/mp4">
<SegmentTemplate timescale="1000" media="seg_$Time$.m4s" initialization="init.mp4">
<SegmentTimeline><S t="0" d="2000" r="1"/><S t="4000" d="3000"/></SegmentTimeline>
</SegmentTemplate>
<Representation id="v" bandwidth="1000000" width="1280" height="720" codecs="avc1"/>
</AdaptationSet></Period></MPD>"""

MPD_LIST = """<MPD type="static"><Period><AdaptationSet mimeType="video/mp4">
<Representation id="v" bandwidth="1000000" width="640" height="360">
<SegmentList><Initialization sourceURL="i.mp4"/>
<SegmentURL media="s1.m4s"/><SegmentURL media="s2.m4s" mediaRange="0-99"/></SegmentList>
<BaseURL>v/</BaseURL>
</Representation></AdaptationSet></Period></MPD>"""


def test_v50_dash_parse_template_timeline_list_and_drm():
    p = dash_repair.parse_mpd(MPD_TEMPLATE, "https://cdn.example.com/v/m.mpd")
    assert not p["error"] and p["drm"] == "" and p["dynamic"] is False
    reps = {r["id"]: r for r in p["representations"]}
    assert reps["v1080"]["segment"]["init_url"] == "https://cdn.example.com/v/v_init.mp4"
    assert len(reps["v1080"]["segment"]["segments"]) == 3
    assert reps["v1080"]["segment"]["segments"][0]["url"] == "https://cdn.example.com/v/v_001.m4s"
    assert reps["a1"]["segment"]["segments"][2]["url"] == "https://cdn.example.com/v/a_3.m4s"

    p2 = dash_repair.parse_mpd(MPD_TIMELINE, "https://cdn.example.com/t/m.mpd")
    segs = p2["representations"][0]["segment"]["segments"]
    assert [s["url"] for s in segs] == ["https://cdn.example.com/t/seg_0.m4s",
                                        "https://cdn.example.com/t/seg_2000.m4s",
                                        "https://cdn.example.com/t/seg_4000.m4s"]

    p3 = dash_repair.parse_mpd(MPD_LIST, "https://cdn.example.com/list/m.mpd")
    seg = p3["representations"][0]["segment"]
    assert seg["init_url"] == "https://cdn.example.com/list/v/i.mp4"
    assert seg["segments"][0]["url"] == "https://cdn.example.com/list/v/s1.m4s"
    assert seg["segments"][1]["range"] == (0, 99)

    drm = dash_repair.parse_mpd(
        '<MPD type="static"><Period><AdaptationSet mimeType="video/mp4">'
        '<ContentProtection schemeIdUri="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"/>'
        '<Representation id="v" bandwidth="1" height="720"/></AdaptationSet></Period></MPD>')
    assert "edef8ba9" in drm["drm"]
    out, err = dash_repair.repair_dash_to_file("https://x/y.mpd", "x.mp4", mpd_text=(
        '<MPD type="static"><Period><AdaptationSet mimeType="video/mp4">'
        '<ContentProtection schemeIdUri="urn:uuid:edef8ba9"/>'
        '<Representation id="v" bandwidth="1"><BaseURL>a.mp4</BaseURL></Representation>'
        '</AdaptationSet></Period></MPD>'))
    assert out == "" and "DRM" in err


def test_v50_dash_pick_quality_and_codec():
    p = dash_repair.parse_mpd(MPD_TEMPLATE)
    v, a = dash_repair.pick_representations(p, "720", "h264")
    assert v["id"] == "v720" and a["id"] == "a1"
    v2, a2 = dash_repair.pick_representations(p, "best", "auto")
    assert v2["id"] == "v1080" and a2["id"] == "a1"
    v3, _ = dash_repair.pick_representations(p, "audio", "auto")
    assert v3 is None
    # 编码过滤无匹配时回退可用视频流，避免直接失败
    v4, _ = dash_repair.pick_representations(p, "best", "av1")
    assert v4["id"] == "v1080"


def test_v50_dash_repair_direct_baseurl_local_server(tmp_path):
    from media_fixtures import VALID_MP4
    payload = VALID_MP4
    mpd = ('<MPD type="static"><Period><AdaptationSet mimeType="video/mp4">'
           '<Representation id="v" bandwidth="1000000" width="1280" height="720">'
           '<BaseURL>video.mp4</BaseURL></Representation></AdaptationSet></Period></MPD>').encode()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def do_GET(self):
            if self.path == "/m.mpd":
                self.send_response(200); self.send_header("Content-Type", "application/dash+xml")
                self.send_header("Content-Length", str(len(mpd))); self.end_headers(); self.wfile.write(mpd)
            elif self.path == "/video.mp4":
                self.send_response(200); self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(payload))); self.end_headers(); self.wfile.write(payload)
            else:
                self.send_response(404); self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True); th.start()
    try:
        dest = str(tmp_path / "out.mp4")
        out, err = dash_repair.repair_dash_to_file("http://127.0.0.1:%d/m.mpd" % port, dest,
                                                    preferred_quality="720", ffmpeg_path="")
        assert err == "" and out == dest and os.path.isfile(dest)
        assert os.path.getsize(dest) == len(payload)
    finally:
        srv.shutdown(); srv.server_close()


# ======================================================================
# 4. 深度嗅探增强 / 自动注入 / MediaRecorder 分片上传 / JSON 嗅探
# ======================================================================
def test_v50_deep_sniff_hosts_auto_inject_and_drm_sniff():
    assert ba._deep_sniff_allowed("www.bilibili.com") is True
    assert ba._deep_sniff_allowed("channels.weixin.qq.com") is True
    assert ba._deep_sniff_allowed("mp.weixin.qq.com") is True
    # 未列入白名单但 HTML 有 <video> 线索 → auto 模式注入
    url = "https://video.example.net/watch/1"
    html = b"<html><body><video src='/a.mp4'></video></body></html>"
    flow = _flow(url, headers={"content-type": "text/html"}, body=html,
                 req_headers={"sec-fetch-dest": "document"})
    assert ba._deep_sniff_inject(flow, url) is True
    assert b"/__dy_deep_sniff.js" in flow.response.content
    # 没视频线索仍不注入
    url2 = "https://docs.example.net/page"
    html2 = b"<html><body><h1>hello</h1></body></html>"
    flow2 = _flow(url2, headers={"content-type": "text/html"}, body=html2,
                  req_headers={"sec-fetch-dest": "document"})
    assert ba._deep_sniff_inject(flow2, url2) is False
    # DRM 清单标记但不入队
    info = ba._sniff_media_bytes(b"#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"k\"\n#EXTINF:4,\na.ts\n#EXT-X-ENDLIST\n")
    assert info and info.get("drm")
    mpd = b'<MPD><Period><AdaptationSet><ContentProtection schemeIdUri="urn:uuid:edef8ba9"/></AdaptationSet></Period></MPD>'
    assert ba._sniff_media_bytes(mpd).get("drm")


def test_v50_json_sniff_handles_double_escaped_and_nested_json():
    body = json.dumps({"play": json.dumps({"playAddr": "https:\\/\\/cdn.example.com\\/v\\/main.mp4?x=1"})}).encode()
    urls = ba._sniff_json_media_urls(body, "https://api.example.com/")
    assert any("main.mp4" in u[0] for u in urls)


def test_v50_media_recorder_chunk_upload(tmp_path, monkeypatch):
    old_out = ba.OUT
    monkeypatch.setattr(ba, "OUT", str(tmp_path / "out"))
    monkeypatch.setattr(ba, "_DEEP_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(ba, "_DEEP_SNIFF_MAX_UPLOAD", 4096)
    monkeypatch.setattr(ba, "_DEEP_SNIFF_MAX_TOTAL_UPLOAD", 200000)
    # 关闭历史避免影响共享文件
    try:
        f1 = _flow("https://www.ixigua.com/__dy_deep_upload?ext=webm&title=chunk&upload_id=abcdef0123456789"
                   "&chunk_index=0&chunks=2&final=0&page=https%3A%2F%2Fwww.ixigua.com%2F1",
                   status=None, method="POST", req_body=b"A" * 3000,
                   req_headers={"content-type": "video/webm"})
        ba._deep_sniff_handle_upload(f1)
        assert f1.response.status_code == 200
        f2 = _flow("https://www.ixigua.com/__dy_deep_upload?ext=webm&title=chunk&upload_id=abcdef0123456789"
                   "&chunk_index=1&chunks=2&final=1&page=https%3A%2F%2Fwww.ixigua.com%2F1",
                   status=None, method="POST", req_body=b"B" * 2500,
                   req_headers={"content-type": "video/webm"})
        ba._deep_sniff_handle_upload(f2)
        assert f2.response.status_code == 200
        files = []
        for root, _dirs, fs in os.walk(str(tmp_path / "out")):
            for fn in fs:
                files.append(os.path.join(root, fn))
        assert len(files) == 1
        data = open(files[0], "rb").read()
        assert data == b"A" * 3000 + b"B" * 2500
    finally:
        monkeypatch.setattr(ba, "OUT", old_out)


# ======================================================================
# 5. 非标准媒体适配（公众号/音乐/图集）
# ======================================================================
def test_v50_alt_media_classify_and_extract():
    assert alt_media.classify_url("https://channels.weixin.qq.com/web/pages/feed") == "wechat_channels"
    assert alt_media.classify_url("https://mp.weixin.qq.com/s/abc") == "wechat_article"
    assert alt_media.classify_url("https://y.qq.com/n/ryqq/songDetail/123") == "music"
    assert alt_media.classify_url("https://weibo.com/u/1/photos") == "image_gallery"
    assert alt_media.classify_url("https://www.xiaohongshu.com/explore/abc") == "image_gallery"
    assert alt_media.classify_url("https://example.com/v") == ""

    music_html = """<html><head><title>Song</title>
    <script type="application/ld+json">{"@type":"MusicRecording","name":"Song","audio":{"@type":"AudioObject","contentUrl":"https://cdn.example.com/a.mp3"}}</script>
    </head><body><audio src="/media/b.m4a"></audio></body></html>"""
    r = alt_media.extract_media_from_html(music_html, "https://music.example.com/song", "music")
    assert r["kind"] == "audio"
    urls = [x["url"] for x in r["items"]]
    assert "https://cdn.example.com/a.mp3" in urls and "https://music.example.com/media/b.m4a" in urls

    img_html = """<html><body>
    <img src="/static/logo.png"><img data-src="https://img.example.com/p1.jpg">
    <img srcset="https://img.example.com/p2-small.jpg 320w, https://img.example.com/p2-large.jpg 1280w">
    <img src="/static/avatar.jpg"></body></html>"""
    r2 = alt_media.extract_media_from_html(img_html, "https://img.example.com/post", "image_gallery")
    urls2 = [x["url"] for x in r2["items"]]
    assert "https://img.example.com/p1.jpg" in urls2
    assert "https://img.example.com/p2-large.jpg" in urls2
    assert all("logo" not in u and "avatar" not in u for u in urls2)

    wx = '<html><body><script>var v="https:\\/\\/mpvideo.qpic.cn\\/0\\/abc.f10002.mp4"</script></body></html>'
    r3 = alt_media.extract_media_from_html(wx, "https://mp.weixin.qq.com/s/x", "wechat_article")
    assert any("mpvideo.qpic.cn" in x["url"] for x in r3["items"])


def test_v50_alt_media_download_and_channels_hint(tmp_path, monkeypatch):
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 2048
    html = b"<html><body>not media" + b" " * 2048 + b"</body></html>"

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def do_GET(self):
            if self.path == "/a.png":
                self.send_response(200); self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png))); self.end_headers(); self.wfile.write(png)
            else:
                self.send_response(200); self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(html))); self.end_headers(); self.wfile.write(html)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True); th.start()
    try:
        res = {"ok": True, "kind": "image_gallery", "title": "图集",
               "items": [{"url": "http://127.0.0.1:%d/a.png" % port, "type": "image", "ext": "png"},
                         {"url": "http://127.0.0.1:%d/bad.html" % port, "type": "image", "ext": "jpg"}],
               "page_url": "http://127.0.0.1:%d/page" % port}
        files, err = alt_media.download_media(res, str(tmp_path), max_items=5)
        assert len(files) == 1 and files[0]["file"].endswith(".png")
        assert os.path.getsize(files[0]["file"]) == len(png)

        # 视频号：无公开媒体时给出明确提示
        monkeypatch.setattr(alt_media, "_http_get",
                            lambda *a, **k: (b"<html><body>encrypted</body></html>", {"Content-Type": "text/html"}, 200))
        res2 = alt_media.fetch_and_extract("https://channels.weixin.qq.com/web/pages/feed")
        assert res2["ok"] is False and "视频号" in res2["error"] and "嗅探" in res2["error"]
    finally:
        srv.shutdown(); srv.server_close()


# ======================================================================
# 6. CLI / MCP / HTTP API
# ======================================================================
def test_v50_cli_parser_and_cfg(monkeypatch, tmp_path, capsys):
    rc = vc_cli.main(["version", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["version"] == "6.0.11" and "1080" in out["quality_choices"]
    cfg = vc_cli._build_cfg(SimpleNamespace(
        out=str(tmp_path), quality="720p", codec="hevc", custom_format="",
        format="best", playlist=False, live_minutes=None))
    assert cfg["link_dir"] == str(tmp_path) and cfg["video_quality"] == "720"
    assert cfg["video_codec"] == "h265" and cfg["link_format"] == "best"
    with pytest.raises(ValueError):
        vc_cli._build_cfg(SimpleNamespace(out="", quality="", codec="", custom_format="bad;x",
                                          format="", playlist=False, live_minutes=None))


def test_v50_cli_batch_priority_retries_report_and_retry_failed(monkeypatch, tmp_path, capsys):
    urls_file = tmp_path / "urls.txt"
    urls_file.write_text("https://example.com/a\nhttps://example.com/b\nhttps://example.com/c\n", encoding="utf-8")
    prio_file = tmp_path / "prio.txt"
    prio_file.write_text("https://example.com/c\n", encoding="utf-8")
    report = tmp_path / "report.json"
    calls = []

    def fake_dl(url, cfg, index=0, total=1, quiet=False, retries=0):
        calls.append(url)
        if url.endswith("/b"):
            return {"url": url, "ok": False, "message": "boom", "file": "", "attempts": retries + 1, "elapsed": 0}
        return {"url": url, "ok": True, "message": "ok", "file": "/tmp/x.mp4", "attempts": 1, "elapsed": 0}

    monkeypatch.setattr(vc_cli, "_download_one", fake_dl)
    rc = vc_cli.main(["batch", str(urls_file), "--jobs", "1", "--priority", str(prio_file),
                      "--retries", "1", "--report", str(report), "-o", str(tmp_path / "out")])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["total"] == 3 and out["failed"] == 1 and out["retries"] == 1
    # 优先列表里的 c 排在第一位
    assert out["results"][0]["url"].endswith("/c")
    assert report.is_file()
    saved = json.loads(report.read_text(encoding="utf-8"))
    assert [r["url"][-1] for r in saved["results"]] == ["c", "a", "b"]

    # 集中重试只跑失败的 b，且这次成功
    calls.clear()
    monkeypatch.setattr(vc_cli, "_download_one",
                        lambda url, cfg, *a, **kw: (calls.append(url) or {"url": url, "ok": True, "message": "ok",
                                                                     "file": "/tmp/x.mp4", "attempts": 1, "elapsed": 0}))
    rc2 = vc_cli.main(["retry-failed", str(report), "--jobs", "1", "-o", str(tmp_path / "out")])
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0 and out2["total"] == 1 and calls == ["https://example.com/b"]


def test_v50_mcp_protocol_and_tools(monkeypatch):
    r = vc_mcp.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                              "params": {"protocolVersion": "2024-11-05"}})
    assert r["result"]["serverInfo"]["version"] == "6.0.11"
    assert vc_mcp.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    tl = vc_mcp.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {t["name"] for t in tl["result"]["tools"]}
    assert {"vcg_version", "vcg_formats", "vcg_download", "vcg_tasks"} <= names
    call = vc_mcp.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                 "params": {"name": "vcg_version", "arguments": {}}})
    payload = json.loads(call["result"]["content"][0]["text"])
    assert payload["version"] == "6.0.11"
    monkeypatch.setattr(core, "run_link_download",
                        lambda url, cfg, **kw: (True, "下载完成", "/tmp/a.mp4"))
    call2 = vc_mcp.handle_message({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                  "params": {"name": "vcg_download", "arguments": {"url": "https://example.com/v"}}})
    payload2 = json.loads(call2["result"]["content"][0]["text"])
    # M2：默认脱敏本机路径，显式 reveal 才返回原文
    assert payload2["ok"] is True and payload2["file"] == "…/a.mp4"
    call2r = vc_mcp.handle_message({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                                   "params": {"name": "vcg_download",
                                              "arguments": {"url": "https://example.com/v", "reveal": True}}})
    payload2r = json.loads(call2r["result"]["content"][0]["text"])
    assert payload2r["ok"] is True and payload2r["file"] == "/tmp/a.mp4"
    unk = vc_mcp.handle_message({"jsonrpc": "2.0", "id": 5, "method": "nope"})
    assert unk["error"]["code"] == -32601


def test_v50_http_api_health_auth_and_download(monkeypatch):
    import vc_api
    srv = ThreadingHTTPServer(("127.0.0.1", 0), vc_api._Handler)
    srv.vcg_token = "tok123"
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True); th.start()
    try:
        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen("http://127.0.0.1:%d/health" % port, timeout=5)
        assert ei.value.code == 401
        req = urllib.request.Request("http://127.0.0.1:%d/health" % port, headers={"X-VCG-Token": "tok123"})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert json.loads(r.read().decode())["version"] == "6.0.11"
        monkeypatch.setattr(core, "run_link_download",
                            lambda url, cfg, **kw: (True, "下载完成", "/tmp/x.mp4"))
        body = json.dumps({"url": "https://example.com/v", "quality": "720"}).encode()
        req2 = urllib.request.Request("http://127.0.0.1:%d/v1/download" % port, data=body,
                                      headers={"X-VCG-Token": "tok123", "Content-Type": "application/json"})
        with urllib.request.urlopen(req2, timeout=10) as r:
            j = json.loads(r.read().decode())
            assert j["ok"] is True and j["file"] == "…/x.mp4"
        req2r = urllib.request.Request("http://127.0.0.1:%d/v1/download?reveal=1" % port, data=body,
                                       headers={"X-VCG-Token": "tok123", "Content-Type": "application/json"})
        with urllib.request.urlopen(req2r, timeout=10) as r:
            jr = json.loads(r.read().decode())
            assert jr["ok"] is True and jr["file"] == "/tmp/x.mp4"
    finally:
        srv.shutdown(); srv.server_close()


# ======================================================================
# 7. 直链校验增强
# ======================================================================
def test_v50_format_unavailable_error_gets_actionable_hint(monkeypatch):
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda url: "")
    monkeypatch.setattr(core, "_run_link_download_impl",
                        lambda url, cfg, **kw: (False, "ERROR: Requested format is not available. Use --list-formats", ""))
    cfg = dict(core.DEFAULT_CONFIG)
    ok, msg, fp = core.run_link_download("https://example.com/v", cfg)
    assert ok is False and "Requested format is not available" in msg
    assert "清晰度上限" in msg and "自动" in msg


def test_v50_gui_ux_reset_reload_and_text_guards_statically():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "douyin_helper.py")
    src = open(path, encoding="utf-8").read()
    # 恢复默认必须重置清晰度/编码/自定义格式
    assert 'norm_quality(d.get("video_quality"' in src
    assert 'norm_codec(d.get("video_codec"' in src
    assert 'edt_custom_format.setText(str(d.get("custom_format"' in src
    # 运行中修改画质/编码必须触发 worker 热重载
    assert '"video_quality", "video_codec", "custom_format"' in src
    assert '"advanced_features"' in src and 'core.FEATURE_FLAG_HELP' in src and 'FEATURE_FLAG_HELP' in open(path.replace("douyin_helper.py", "app_core.py"), encoding="utf-8").read()
    assert 'v4.9.0）' not in src


def test_v50_quick_file_ok_rejects_html_even_with_media_extension(tmp_path):
    p = tmp_path / "fake.mp4"
    p.write_bytes(b"<!DOCTYPE html><html><body>" + b"x" * 40000 + b"</body></html>")
    assert bw._quick_file_ok(str(p), ".mp4") is False
    from media_fixtures import VALID_MP4
    ok = tmp_path / "ok.mp4"
    ok.write_bytes(VALID_MP4)
    assert bw._quick_file_ok(str(ok), ".mp4") is True
    bad_ext = tmp_path / "fake.m3u8"
    bad_ext.write_bytes(b"#EXTM3U\n" + b"a" * 40000)
    assert bw._quick_file_ok(str(bad_ext), ".m3u8") is False