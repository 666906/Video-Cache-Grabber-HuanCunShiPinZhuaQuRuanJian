# -*- coding: utf-8 -*-
"""v4.3.0 海外站点适配（lux / DTDA TikTok 签名 / DLR 直播 + 通用兜底）回归测试。

覆盖：
  · 站点注册表新增 Threads / SOOP / CHZZK，海外站点集合与 Cookie 适配；
  · 主引擎仍是 yt-dlp，海外站点提供二级原生兜底（extract_fallback），
    Threads/OK.ru/Kwai/Triller（yt-dlp 无提取器）走原生主引擎；
  · lux 14 站海外视频解析器：YouTube / X / Facebook / Instagram / TikTok / Vimeo /
    Reddit / Pinterest / Tumblr / VK / Odysee / BitChute / Rumble / Threads；
  · OK.ru / Kwai / Triller 原生解析 + 任意海外网页通用兜底；
  · DTDA TikTok Web 签名（X-Dynosaur / X-Gnarly / X-Bogus）与签名请求参数；
  · DLR 海外直播：YouTube / Twitch / TikTok / SOOP / CHZZK；
  · app_core 链接下载 yt-dlp 失败后自动走原生兜底（含 YouTube bot-check 重试后兜底）；
  · browser_worker 页面任务与直播分类的「yt-dlp 主引擎优先、原生兜底」顺序。
"""
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import app_core as core
import browser_addon as ba
import browser_worker as bw
import overseas_extractors as ox
import site_extractors as sx
import site_registry as sr
import tiktok_sign as tsig


# ----------------------------------------------------------------------
# 通用假 HTTP 会话
# ----------------------------------------------------------------------
class _FakeHttp:
    routes = []
    calls = []

    def __init__(self, headers=None, cookie="", proxy="", timeout=10.0, max_bytes=3_000_000, **kw):
        self.headers = dict(headers or {})
        self.cookie = cookie or ""
        self.proxy = proxy or ""
        self.cookies = {}
        for part in str(cookie or "").split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip():
                    self.cookies[k.strip()] = v.strip()

    def add_cookie(self, k, v):
        self.cookies[str(k)] = str(v)

    def cookie_string(self):
        return "; ".join("%s=%s" % kv for kv in self.cookies.items())

    def _resolve(self, method, url, body=None, headers=None):
        h = dict(self.headers)
        ck = self.cookie_string()
        if ck:
            h["Cookie"] = ck
        if headers:
            h.update({str(k): str(v) for k, v in headers.items()})
        _FakeHttp.calls.append((method, url, body, h, self.proxy))
        for pattern, resp in _FakeHttp.routes:
            if re.search(pattern, url):
                if callable(resp):
                    r = resp(method, url, body, h)
                else:
                    r = resp
                if isinstance(r, tuple):
                    if len(r) >= 3:
                        return r[0], r[1], r[2]
                    return r[0], url, r[1]
                if isinstance(r, (dict, list)):
                    return 200, url, json.dumps(r, ensure_ascii=False)
                return 200, url, str(r)
        return 404, url, ""

    def get_text(self, url, headers=None, timeout=None, max_bytes=None):
        st, final, text = self._resolve("GET", url, headers=headers)
        return st, final, text

    def get_json(self, url, headers=None, timeout=None, max_bytes=None):
        st, final, text = self._resolve("GET", url, headers=headers)
        if isinstance(text, (dict, list)):
            return st, final, text
        try:
            return st, final, json.loads(text)
        except Exception:
            return st, final, None

    def get_bytes(self, url, headers=None, timeout=None, max_bytes=None):
        st, final, text = self._resolve("GET", url, headers=headers)
        return st, final, "", str(text).encode("utf-8", "replace")

    def post(self, url, body=b"", headers=None, timeout=None, max_bytes=None, form=None, json_body=None):
        payload = json_body if json_body is not None else form
        st, final, text = self._resolve("POST", url, body=payload, headers=headers)
        return st, final, "", str(text).encode("utf-8", "replace")

    def post_json(self, url, json_body=None, headers=None, timeout=None, max_bytes=None):
        st, final, text = self._resolve("POST", url, body=json_body, headers=headers)
        if isinstance(text, (dict, list)):
            return st, text
        try:
            return st, json.loads(text)
        except Exception:
            return st, None


@pytest.fixture
def fake_http(monkeypatch):
    def _install(routes):
        _FakeHttp.routes = list(routes)
        _FakeHttp.calls = []
        monkeypatch.setattr(sx, "_Http", _FakeHttp)
        return _FakeHttp
    return _install


def _stream_urls(res):
    entry = res["entries"][0]
    return [s["url"] for s in entry["streams"]]


# ----------------------------------------------------------------------
# 1. 注册表 / 引擎选型 / 站点识别
# ----------------------------------------------------------------------
def test_v43_registry_sites_and_engine_fallback_map():
    assert core.APP_VERSION == "5.1.0"
    sites = {s["id"]: s for s in sr.all_sites()}
    assert sr.count_sites() == 160
    for sid, host, path in (("threads", "www.threads.net", "/@user/post/ABC123"),
                            ("soop", "play.sooplive.co.kr", "/bj/12345"),
                            ("chzzk", "chzzk.naver.com", "/live/abc123")):
        assert sid in sites
        m = sr.match_site(host, path)
        assert m and m["id"] == sid
        ad = sr.SITE_ADAPTERS[sid]
        assert ad["cookie_domains"] and ad["auth_cookies"] and ad["origin"] and ad["referer"]
    assert "cdninstagram.com" in sr.SITE_ADAPTERS["threads"]["cookie_domains"]
    assert sr.is_overseas_site("youtube") and sr.is_overseas_site("threads")
    assert sr.is_overseas_site("soop") and sr.is_overseas_site("bbc")
    assert not sr.is_overseas_site("bilibili") and not sr.is_overseas_site("cgtn")
    assert len(sr.OVERSEAS_SITE_IDS) == 91

    # 海外主引擎仍为 yt-dlp，native 为二级兜底
    for sid in ("youtube", "x", "facebook", "instagram", "tiktok", "vimeo", "reddit",
                "twitch", "rumble", "bitchute", "odysee", "pinterest", "tumblr", "vk"):
        assert sx.engine_for(sid, "video") == "yt-dlp", sid
        assert sx.uses_native(sid, "video") is False, sid
        assert sx.uses_fallback(sid, "video") is True, sid
        assert sx.has_fallback_extractor(sid, "video") is True, sid
        assert sx.has_fallback_extractor(sid) is True, sid
    # yt-dlp 无提取器的海外站点 -> 原生主引擎
    for sid in ("threads", "ok", "kwai", "triller"):
        assert sx.engine_for(sid, "video") == "native", sid
        assert sx.uses_native(sid, "video") is True, sid
        assert sx.uses_fallback(sid, "video") is False, sid
    assert set(sx.native_video_ids()) == {"douyin", "haokan", "kuaishou", "kwai", "ok", "threads", "triller"}
    assert {"douyin", "huya", "langlive", "shopee_live"}.issubset(set(sx.native_live_ids()))
    assert {"bilibili", "douyu", "weibo", "acfun"} <= set(sx.fallback_live_ids())
    assert {"chzzk", "soop", "tiktok", "twitch", "youtube",
            "twitcasting", "showroom", "17live", "picarto"} <= set(sx.fallback_live_ids())
    for sid in ("youtube", "twitch", "tiktok", "soop", "chzzk",
                "twitcasting", "showroom", "17live", "picarto"):
        assert sx.engine_for(sid, "live") == "yt-dlp", sid
        assert sx.uses_fallback(sid, "live") is True, sid
    for sid in ("langlive", "shopee_live"):
        assert sx.uses_native(sid, "live") is True, sid
    # 没有专属原生解析器的海外站点（BBC 等）也有通用页面兜底
    assert sx.uses_fallback("bbc", "video") is True
    assert sx.has_fallback_extractor("bbc", "video") is True
    assert sx.uses_fallback("sohu", "video") is False
    # v4.5.0 起通用页面兜底覆盖国内页面型站点
    assert sx.has_fallback_extractor("sohu", "video") is True
    info = {x["site_id"]: x for x in sx.adapter_info()}
    for sid, item in info.items():
        assert item.get("zh") and item.get("en") and item.get("source") and item.get("desc"), sid
    assert info["youtube"]["fallback_engine"] == "native"
    assert info["threads"]["engine"] == "native"
    assert info["tiktok"]["live_fallback"] is True


def test_v43_detect_site_live_urls_and_plugin_refs():
    assert sx.detect_site("https://www.tiktok.com/@someone/live") == "tiktok"
    assert sx.detect_site("https://www.threads.net/@user/post/ABC123") == "threads"
    assert sx.detect_site("https://chzzk.naver.com/live/abc123") == "chzzk"
    assert sx.is_live_url("https://www.youtube.com/live/abcdefghijk") is True
    assert sx.is_live_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ", live_hint=False) is False
    assert sx.is_live_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ", live_hint=True) is True
    assert sx.is_live_url("https://www.twitch.tv/somechannel") is True
    assert sx.is_live_url("https://www.twitch.tv/videos/12345") is False
    assert sx.is_live_url("https://www.tiktok.com/@someone/live") is True
    assert sx.is_live_url("https://www.tiktok.com/@someone/video/1234567890123456789") is False
    assert sx.is_live_url("https://play.sooplive.co.kr/bj/12345") is True
    assert sx.is_live_url("https://chzzk.naver.com/live/abc123") is True
    assert sx.is_overseas_url("https://www.bbc.com/news/videos/abc") is True
    assert sx.is_overseas_url("https://example.invalid/watch/1") is True
    assert sx.is_overseas_url("https://www.bilibili.com/video/BV1xx411c7mD") is False
    assert sx.is_overseas_url("http://127.0.0.1:8000/a.mp4") is False
    assert sx.is_overseas_url("https://www.iqiyi.com/v_abc.html") is False
    # 浏览器插件通过注册表自动识别新站点
    ref = ba.parse_page_url("https://www.threads.net/@user/post/ABC123")
    assert ref and ref["site"] == "Threads" and ref["enqueue"] is True
    ref2 = ba.parse_page_url("https://chzzk.naver.com/live/abc123")
    assert ref2 and ref2["site"] == "CHZZK" and ref2["enqueue"] is True
    ref3 = ba.parse_page_url("https://www.tiktok.com/@someone/live")
    assert ref3 and ref3["site"] == "TikTok" and ref3.get("live_hint") is True


def test_v43_primary_extract_still_skips_overseas_native(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("yt-dlp primary overseas site must not enter native extract")
    monkeypatch.setattr(sx, "_make_ctx", boom)
    monkeypatch.setattr(sx, "_Http", boom)
    for sid, url in (("facebook", "https://www.facebook.com/watch/?v=123"),
                     ("vimeo", "https://vimeo.com/123456"),
                     ("twitch", "https://www.twitch.tv/videos/12345"),
                     ("bbc", "https://www.bbc.com/news/videos/abc")):
        r = sx.extract(url, site_id=sid)
        assert r["ok"] is False and r.get("engine") == "yt-dlp", sid
        assert "yt-dlp" in r["error"]


def test_v43_fallback_unknown_and_domestic_handling(fake_http):
    fake_http([(r"https://news\.example\.invalid/watch", (
        200,
        '<html><head><title>Fallback Title</title>'
        '<meta property="og:video" content="https://cdn.example.invalid/og.mp4"></head>'
        '<body><video><source src="https://cdn.example.invalid/v720.mp4"></video>'
        '<script type="application/ld+json">{"@type":"VideoObject","name":"LD Name",'
        '"contentUrl":"https://cdn.example.invalid/ld1080.mp4"}</script></body></html>'))])
    r = sx.extract_fallback("https://news.example.invalid/watch")
    assert r["ok"] is True and r.get("fallback") is True
    assert r["entries"][0]["streams"][0]["quality"] == "1080P"
    assert any("ld1080.mp4" in u for u in _stream_urls(r))
    assert sx.summarize(r).startswith("原生兜底命中")
    # v4.5.0：国内无原生适配站点也走通用页面兜底（页面 404 时返回请求失败）
    r2 = sx.extract_fallback("https://tv.cctv.com/2024/01/01/VIDEunknown.shtml")
    assert r2["ok"] is False and "页面请求失败" in r2["error"]
    # 非 URL/异常输入永不抛出
    for bad in (None, "", "not a url", 123):
        rr = sx.extract_fallback(bad)
        assert rr["ok"] is False


# ----------------------------------------------------------------------
# 2. 海外视频提取器夹具测试
# ----------------------------------------------------------------------
def test_fb_youtube_fallback_and_live(fake_http):
    player = {
        "playabilityStatus": {"status": "OK"},
        "videoDetails": {"videoId": "dQw4w9WgXcQ", "title": "YT 测试", "author": "作者A"},
        "streamingData": {
            "formats": [
                {"url": "https://cdn.example.invalid/yt720.mp4", "mimeType": "video/mp4; codecs=avc1",
                 "qualityLabel": "720p", "height": 720, "contentLength": "1000", "acodec": "mp4a"},
                {"url": "https://cdn.example.invalid/yt360.mp4", "mimeType": "video/mp4",
                 "qualityLabel": "360p", "height": 360, "acodec": "mp4a"},
            ],
            "hlsManifestUrl": "https://cdn.example.invalid/live.m3u8",
        },
    }
    html = "<html><script>var ytInitialPlayerResponse = %s;var meta=1;</script></html>" % json.dumps(player)
    fake_http([(r"youtube\.com/watch", (200, "https://www.youtube.com/watch?v=dQw4w9WgXcQ", html))])
    r = sx.extract_fallback("https://www.youtube.com/watch?v=dQw4w9WgXcQ", site_id="youtube")
    assert r["ok"] is True and r["title"] == "YT 测试" and r["author"] == "作者A"
    assert _stream_urls(r)[0].endswith("yt720.mp4")
    assert any(c[1].startswith("https://www.youtube.com/watch?v=dQw4w9WgXcQ") for c in _FakeHttp.calls)

    # 直播：isLive + hlsManifestUrl，主清单有 2 档
    live_player = {
        "playabilityStatus": {"status": "OK", "liveStreamability": {"liveStreamabilityRenderer": {}}},
        "videoDetails": {"videoId": "live1234567", "title": "直播标题", "author": "直播主", "isLive": True},
        "streamingData": {"hlsManifestUrl": "https://cdn.example.invalid/live/master.m3u8"},
    }
    live_html = "<script>var ytInitialPlayerResponse = %s;</script>" % json.dumps(live_player)
    manifest = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720,NAME=\"720p\"\n"
                "720p/index.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360,NAME=\"360p\"\n360p/index.m3u8\n")
    fake_http([(r"youtube\.com", lambda m, u, b, h: (200, u, live_html)),
               (r"live/master\.m3u8", lambda m, u, b, h: (200, u, manifest))])
    lr = sx.extract_live("https://www.youtube.com/live/live1234567", site_id="youtube")
    assert lr["ok"] is True and lr["live"] is True and lr["title"] == "直播标题"
    assert len(lr["hls"]) == 2 and "720p/index.m3u8" in lr["hls"][0]
    # 点播视频因不是直播而失败
    fake_http([(r"youtube\.com", (200, "https://www.youtube.com/watch?v=dQw4w9WgXcQ", html))])
    assert sx.extract_live("https://www.youtube.com/live/dQw4w9WgXcQ", site_id="youtube")["ok"] is False


def test_fb_x_fallback(fake_http):
    fake_http([
        (r"api\.twitter\.com/1\.1/videos/tweet/config/1234567890\.json", {
            "track": {"playbackUrl": "https://cdn.example.invalid/x/1280x720/abc.mp4",
                      "contentId": "tw-title"},
            "variants": [{"url": "https://cdn.example.invalid/x/640x360/b.mp4"}],
        }),
        (r"https://x\.com/", (200, (
            '<meta property="og:title" content="推文作者"><meta property="og:video" '
            'content="https://cdn.example.invalid/x/page.mp4">'))),
    ])
    r = sx.extract_fallback("https://x.com/someone/status/1234567890", site_id="x")
    assert r["ok"] is True and _stream_urls(r)[0].endswith("abc.mp4")
    assert any(c[1].startswith("https://api.twitter.com/") and
               c[3].get("Authorization", "").startswith("Bearer ") for c in _FakeHttp.calls)
    # API 404 时用页面视频地址兜底
    fake_http([(r"api\.twitter\.com", (404, "{}")),
               (r"https://x\.com/", ('<meta property="og:title" content="页面标题">'
                                     '<video src="https://video.twimg.com/ext_tw_video/1/pu/vid/720x1280/a.mp4?tag=1"></video>'))])
    r2 = sx.extract_fallback("https://x.com/someone/status/111", site_id="x")
    assert r2["ok"] is True and "video.twimg.com" in _stream_urls(r2)[0]
    assert r2["title"] == "页面标题"


def test_fb_facebook_fallback(fake_http):
    html = ('<html><head><title>FB 视频</title></head><body>'
            '{"playable_url_quality_hd":"https:\\/\\/cdn.example.invalid\\/fb_hd.mp4?x=1\\u0026y=2",'
            '"playable_url":"https://cdn.example.invalid/fb_sd.mp4"}</body></html>')
    fake_http([(r"facebook\.com", html)])
    r = sx.extract_fallback("https://www.facebook.com/someone/videos/424557726111987", site_id="facebook")
    assert r["ok"] is True and r["title"] == "FB 视频"
    urls = _stream_urls(r)
    assert urls[0] == "https://cdn.example.invalid/fb_hd.mp4?x=1&y=2"
    assert r["entries"][0]["streams"][0]["quality"] == "HD"
    # 无视频字段
    fake_http([(r"facebook\.com", "<html><title>登录</title></html>")])
    assert sx.extract_fallback("https://www.facebook.com/watch/?v=1", site_id="facebook")["ok"] is False


def test_fb_instagram_fallback(fake_http):
    gql = {"shortcode_media": {
        "id": "999", "is_video": True, "video_url": "https://cdn.example.invalid/ig_main.mp4",
        "dimensions": {"height": 1080},
        "owner": {"username": "iguser"},
        "edge_media_to_caption": {"edges": [{"node": {"text": "IG 标题"}}]},
        "edge_sidecar_to_children": {"edges": [
            {"node": {"is_video": True, "video_url": "https://cdn.example.invalid/ig_child.mp4"}}]},
    }}
    raw = json.dumps({"gql_data": gql})
    esc = raw.replace('"', '\\"')
    embed = '<html><script>s.handle({"gql_data":%s});</script></html>' % esc
    fake_http([(r"instagram\.com/.*/embed/captioned/", embed)])
    r = sx.extract_fallback("https://www.instagram.com/reel/Cxyz_123/", site_id="instagram")
    assert r["ok"] is True and r["title"] == "IG 标题" and r["author"] == "iguser"
    urls = _stream_urls(r)
    assert "https://cdn.example.invalid/ig_main.mp4" in urls
    assert "https://cdn.example.invalid/ig_child.mp4" in urls
    # embed 无内容时主页面 og:video 兜底
    fake_http([(r"instagram\.com/.*/embed/captioned/", "<html></html>"),
               (r"instagram\.com/p/ABC/", '<meta property="og:title" content="IG 页">'
                                           '<meta property="og:video" content="https://cdn.example.invalid/og.mp4">')])
    r2 = sx.extract_fallback("https://www.instagram.com/p/ABC/", site_id="instagram")
    assert r2["ok"] is True and "og.mp4" in _stream_urls(r2)[0]


def test_fb_tiktok_signed_api_and_page_fallback(fake_http):
    item = {
        "id": "7300000000000000001",
        "desc": "TikTok 测试视频",
        "author": {"nickname": "TikToker", "uniqueId": "tiktoker"},
        "video": {
            "height": 1080, "width": 1920, "size": 12345,
            "playAddr": "https://cdn.example.invalid/tt/play.mp4?x=1",
            "downloadAddr": "https://cdn.example.invalid/tt/download.mp4?x=1",
            "bitrateInfo": [
                {"Bitrate": 2500000, "PlayAddr": {"DataSize": 22222, "UrlList": [
                    "https://cdn.example.invalid/tt/bitrate_1080.mp4?x=1"]}},
            ],
        },
    }
    rehyd = {"__DEFAULT_SCOPE__": {"webapp.app-context": {"wid": "7300000000000000099"}}}

    def tiktok_page(m, u, b, h):
        return 200, u, ('<html><title>TikTok</title>'
                        '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">%s</script>'
                        '<script id="SIGI_STATE" type="application/json">{}</script></html>'
                        % json.dumps(rehyd))
    fake_http([
        (r"tiktok\.com/@tiktoker/video/", tiktok_page),
        (r"tiktok\.com/api/item/detail/", {"statusCode": 0, "itemInfo": {"itemStruct": item}}),
    ])
    r = sx.extract_fallback("https://www.tiktok.com/@tiktoker/video/7300000000000000001",
                            site_id="tiktok", cookie="msToken=REALTOKEN; ttwid=TTWID1")
    assert r["ok"] is True and r["title"] == "TikTok 测试视频" and r["author"] == "TikToker"
    assert r["engine"] == "tiktok_dtda"
    urls = _stream_urls(r)
    assert any("play.mp4" in u for u in urls)
    api_calls = [c for c in _FakeHttp.calls if "/api/item/detail/" in c[1]]
    assert len(api_calls) == 1
    api_url = api_calls[0][1]
    assert "itemId=7300000000000000001" in api_url
    assert "device_id=7300000000000000099" in api_url
    assert "X-Dynosaur=" in api_url and "X-Gnarly=" in api_url and "X-Bogus=1" in api_url
    assert "msToken=REALTOKEN" in api_url      # 有真实 msToken 就传真实值，不伪造
    assert "Cookie" in api_calls[0][3] and "ttwid=TTWID1" in api_calls[0][3]["Cookie"]

    # API 返回空 -> 页面 SIGI_STATE 兜底
    sigi = {"ItemModule": {"7300000000000000002": {
        "id": "7300000000000000002", "desc": "页内标题", "author": "pageauthor",
        "video": {"height": 720, "playAddr": "https://cdn.example.invalid/tt/page_play.mp4",
                  "downloadAddr": "https://cdn.example.invalid/tt/page_down.mp4"}}}}
    fake_http([
        (r"tiktok\.com/", lambda m, u, b, h: (200, u,
            '<script id="SIGI_STATE" type="application/json">%s</script>' % json.dumps(sigi))),
        (r"tiktok\.com/api/item/detail/", (200, "{}")),
    ])
    r2 = sx.extract_fallback("https://www.tiktok.com/@a/video/7300000000000000002", site_id="tiktok")
    assert r2["ok"] is True and r2["title"] == "页内标题" and r2["engine"] == "tiktok_lux_page"
    assert any("page_play.mp4" in u for u in _stream_urls(r2))

    # 短链跳转后在最终 URL 中拿到视频 ID
    fake_http([
        (r"vm\.tiktok\.com", lambda m, u, b, h: (200, "https://www.tiktok.com/@a/video/7300000000000000003",
            '<script id="SIGI_STATE">%s</script>' % json.dumps(sigi))),
        (r"tiktok\.com/api/item/detail/", {"statusCode": 0, "itemInfo": {"itemStruct": item}}),
    ])
    r3 = sx.extract_fallback("https://vm.tiktok.com/ZTestShort/", site_id="tiktok")
    assert r3["ok"] is True
    assert any("/api/item/detail/" in c[1] and "itemId=7300000000000000003" in c[1] for c in _FakeHttp.calls)


def test_fb_vimeo_reddit_pinterest_tumblr(fake_http):
    # Vimeo playerConfig
    cfg = {"video": {"title": "Vimeo 标题", "owner": {"name": "Vimeo 作者"}},
           "request": {"files": {
               "progressive": [{"url": "https://cdn.example.invalid/vimeo720.mp4", "quality": "720p", "height": 720}],
               "hls": {"default_cdn": "ak", "cdns": {"ak": {"url": "https://cdn.example.invalid/v.hls.m3u8"}}}}}}
    html = "<script>window.playerConfig = %s;</script>" % json.dumps(cfg)
    fake_http([(r"player\.vimeo\.com/video/123456", html)])
    r = sx.extract_fallback("https://vimeo.com/123456/abcdef", site_id="vimeo")
    assert r["ok"] is True and r["title"] == "Vimeo 标题" and _stream_urls(r)[0].endswith("vimeo720.mp4")
    assert any("h=abcdef" in c[1] for c in _FakeHttp.calls)

    # Reddit JSON
    rj = [{"data": {"children": [{"data": {
        "title": "Reddit 视频", "author": "ruser", "is_video": True,
        "secure_media": {"reddit_video": {
            "height": 720, "hls_url": "https://cdn.example.invalid/reddit/hls.m3u8",
            "fallback_url": "https://cdn.example.invalid/reddit/DASH_720.mp4"}}}}]}}]
    fake_http([(r"reddit\.com/comments/abc123\.json", rj)])
    r2 = sx.extract_fallback("https://www.reddit.com/r/test/comments/abc123/title/", site_id="reddit")
    assert r2["ok"] is True and r2["title"] == "Reddit 视频" and r2["author"] == "ruser"
    urls = _stream_urls(r2)
    assert "https://cdn.example.invalid/reddit/hls.m3u8" in urls
    assert "https://cdn.example.invalid/reddit/DASH_720.mp4" in urls
    # Reddit 页面 HTML 兜底
    fake_http([(r"reddit\.com/comments/def456", (404, "{}")),
               (r"reddit\.com/r/test/comments/def456", '<title>Reddit 页</title>'
                '<meta property="og:video" content="https://v.redd.it/vid999/HLSPlaylist.m3u8">')])
    r2b = sx.extract_fallback("https://www.reddit.com/r/test/comments/def456/", site_id="reddit")
    assert r2b["ok"] is True and "v.redd.it/vid999/HLSPlaylist.m3u8" in _stream_urls(r2b)[0]

    # Pinterest
    pin_html = ('<title>Pin 标题 | Pinterest</title>'
                '<script type="application/ld+json">{"@type":"VideoObject","name":"PinVideo",'
                '"contentUrl":"https://v1.pinimg.com/videos/mc/720p/aa/bb.mp4"}</script>')
    fake_http([(r"pinterest\.com/pin/368450813272292084", pin_html)])
    r3 = sx.extract_fallback("https://www.pinterest.com/pin/368450813272292084/", site_id="pinterest")
    assert r3["ok"] is True and "pinimg.com/videos/mc/720p" in _stream_urls(r3)[0]
    fake_http([(r"pinterest\.com/pin/1", "<title>image pin</title>")])
    assert sx.extract_fallback("https://www.pinterest.com/pin/1/", site_id="pinterest")["ok"] is False

    # Tumblr iframe -> source
    fake_http([
        (r"tumblr\.com/post/1703", '<title>Tumblr 标题</title><iframe src="https://www.tumblr.com/video/a/1703/1"></iframe>'),
        (r"tumblr\.com/video/a/1703/1", '<video><source src="https://va.media.tumblr.com/tumblr_abc.mp4"></video>'),
    ])
    r4 = sx.extract_fallback("https://foo.tumblr.com/post/170392654141", site_id="tumblr")
    assert r4["ok"] is True and "va.media.tumblr.com" in _stream_urls(r4)[0]


def test_fb_vk_odysee_bitchute_rumble_threads(fake_http):
    # VK
    vk_html = ('<title>VK</title><h1 class="VideoPageInfoRow__title">VK 标题</h1>'
               '<video><source src="https://vk-cdn.net/videos/720.mp4?quality=720"></video>'
               '<video><source src="https://vk.com/preview.mp4"></video>')
    fake_http([(r"m\.vk\.com/video-1_2", vk_html)])
    r = sx.extract_fallback("https://vk.com/video-1_2", site_id="vk")
    assert r["ok"] is True and r["title"] == "VK 标题" and len(_stream_urls(r)) == 1
    assert "vk-cdn.net" in _stream_urls(r)[0]
    assert any("m.vk.com" in c[1] and "remixlang=0" in c[3].get("Cookie", "") for c in _FakeHttp.calls)

    # Odysee
    fake_http([(r"odysee\.com/", '<title>O</title><script type="application/ld+json">'
               '{"@type":"VideoObject","name":"Odysee 标题","contentUrl":"https://cdn.example.invalid/od.mp4"}'
               '</script>')])
    r2 = sx.extract_fallback("https://odysee.com/@a/b:1", site_id="odysee")
    assert r2["ok"] is True and r2["title"] == "Odysee 标题" and "od.mp4" in _stream_urls(r2)[0]

    # BitChute
    embed = 'var media_url = "https://cdn.example.invalid/bc.mp4";\nvar video_name = "BC 标题";'
    fake_http([(r"bitchute\.com/api/beta9/embed/\?videoID=C17naZ6WlWPo", embed)])
    r3 = sx.extract_fallback("https://www.bitchute.com/video/C17naZ6WlWPo/", site_id="bitchute")
    assert r3["ok"] is True and r3["title"] == "BC 标题" and "bc.mp4" in _stream_urls(r3)[0]

    # Rumble
    rumble_page = ('<title>Rumble 标题</title><script type="application/ld+json">'
                   '{"@type":"VideoObject","name":"Rumble 标题","embedUrl":"https://rumble.com/embed/vabc123/"}</script>')
    ua = {"ua": {
        "mp4": {"720": {"url": "https://cdn.example.invalid/r720.mp4", "meta": {"h": 720, "size": 100}},
                "1080": {"url": "https://cdn.example.invalid/r1080.mp4", "meta": {"h": 1080, "size": 200}}},
        "webm": {"480": {"url": "https://cdn.example.invalid/r480.webm", "meta": {"h": 480}}},
        "hls": {"auto": {"url": "https://cdn.example.invalid/r.hls.m3u8"}},
    }}
    fake_http([(r"rumble\.com/v[a-z0-9]+", rumble_page),
               (r"rumble\.com/embedJS/u3/", ua)])
    r4 = sx.extract_fallback("https://rumble.com/vabc123-title.html", site_id="rumble")
    assert r4["ok"] is True and r4["title"] == "Rumble 标题"
    urls = _stream_urls(r4)
    assert urls[0].endswith("r1080.mp4") and urls[1].endswith("r720.mp4")
    assert any("embedJS" in c[1] and "vabc123" in c[1] for c in _FakeHttp.calls)

    # Threads（原生主引擎）
    th_html = ('<html><head><meta property="og:title" content="Threads 标题"></head>'
               '<div class="SingleInnerMediaContainer"><video><source src="https://cdn.example.invalid/th.mp4"></video></div></html>')
    fake_http([(r"threads\.(?:net|com)/@user/post/ABC123/embed", th_html)])
    r5 = sx.extract_fallback("https://www.threads.net/@user/post/ABC123", site_id="threads")
    assert r5["ok"] is True and r5["title"] == "Threads 标题" and "th.mp4" in _stream_urls(r5)[0]
    r5b = sx.extract("https://www.threads.net/@user/post/ABC123", site_id="threads")
    assert r5b["ok"] is True and r5b["engine"] == "threads_lux"


def test_fb_ok_kwai_triller(fake_http):
    # OK.ru metadata API
    ok_json = {"movie": {"title": "OK 标题", "user": "OK 作者"},
               "videos": [{"name": "720p", "url": "https://vd123.okcdn.ru/v720.mp4", "size": 999},
                          {"name": "480p", "url": "https://vd123.okcdn.ru/v480.mp4", "size": 555}]}
    fake_http([(r"ok\.ru/dk\?cmd=videoPlayerMetadata&mid=123456", ok_json)])
    r = sx.extract_fallback("https://ok.ru/video/123456", site_id="ok")
    assert r["ok"] is True and r["title"] == "OK 标题" and _stream_urls(r)[0].endswith("v720.mp4")

    # Kwai state + photoUrl
    kwai_state = {"props": {"video": {"photoUrl": "https://cdn.example.invalid/kwai/photo.mp4",
                                      "caption": "Kwai 标题", "authorName": "Kwai 作者"}}}
    fake_http([(r"kwai\.com/", '<title>Kwai</title><script>window.__INITIAL_STATE__=%s</script>' %
               json.dumps(kwai_state))])
    r2 = sx.extract_fallback("https://www.kwai.com/video/abc123", site_id="kwai")
    assert r2["ok"] is True and "photo.mp4" in _stream_urls(r2)[0]
    assert r2["title"] == "Kwai 标题" and r2["author"] == "Kwai 作者"

    # Triller JSON-LD
    fake_http([(r"triller\.co/", '<title>T</title><script type="application/ld+json">'
               '{"@type":"VideoObject","name":"Triller 标题","contentUrl":"https://cdn.example.invalid/tr.mp4"}'
               '</script>')])
    r3 = sx.extract_fallback("https://triller.co/@a/video/123", site_id="triller")
    assert r3["ok"] is True and r3["title"] == "Triller 标题" and "tr.mp4" in _stream_urls(r3)[0]


# ----------------------------------------------------------------------
# 3. TikTok 签名模块
# ----------------------------------------------------------------------
def test_tiktok_sign_shape_and_roundtrip():
    q, added = tsig.sign(
        [("aid", "1988"), ("browser_version", "5.0 (Windows)"),
         ("root_referer", "https://www.tiktok.com/"), ("itemId", "123456")],
        "Mozilla/5.0 Chrome/124",
        ms_token="", timestamp=1700000000, nonce=123, nonce2=456,
        key=tuple(range(12)), key2=tuple(range(12)), rng=__import__("random").Random(1))
    assert q.startswith("aid=1988&browser_version=5.0%20(Windows)"
                        "&root_referer=https://www.tiktok.com/&itemId=123456&X-Dynosaur=")
    assert "&msToken=&X-Bogus=1&X-Gnarly=" in q
    assert set(added) == {"X-Dynosaur", "msToken", "X-Bogus", "X-Gnarly"}
    assert added["msToken"] == "" and added["X-Bogus"] == "1"
    # 未公开的 payload 可解封（自洽性）
    body, key = tsig.unseal(added["X-Dynosaur"])
    assert len(body) >= 60 and len(key) == 12
    build = tsig.read_build(added["X-Dynosaur"])
    assert build == tsig.CURRENT_BUILD
    assert tsig.pick_ms_token({"msToken": "ABC"}) == "ABC" and tsig.pick_ms_token(None) == ""


def test_get_json_helper_works_with_real_http_local_server():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"ok": True, "n": 7}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        url = "http://127.0.0.1:%d/test.json" % srv.server_address[1]
        http = sx._Http()
        st, j = ox._get_json(http, url)
        assert st == 200 and j == {"ok": True, "n": 7}
    finally:
        srv.shutdown()
        srv.server_close()


# ----------------------------------------------------------------------
# 4. 海外直播：Twitch / TikTok / SOOP / CHZZK
# ----------------------------------------------------------------------
def test_live_twitch_dlr(fake_http):
    token_resp = [{"data": {"streamPlaybackAccessToken": {
        "value": "TOKVAL", "signature": "SIGVAL",
        "authorization": {"isForbidden": False, "forbiddenReasonCode": None}}}}]
    shell_resp = [{"data": {"userOrError": {"login": "somechannel", "displayName": "频道显示名",
                                            "stream": {"title": "Twitch 直播标题"}}}}]
    manifest = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1920x1080,NAME=\"1080p60\"\n"
                "chunked/high.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=1280x720,NAME=\"720p60\"\n"
                "chunked/low.m3u8\n")
    def gql(m, u, b, h):
        if isinstance(b, dict) and b.get("operationName") == "PlaybackAccessToken_Template":
            return json.dumps(token_resp)
        if isinstance(b, list) and b and b[0].get("operationName") == "ChannelShell":
            return json.dumps(shell_resp)
        return "{}"
    fake_http([
        (r"gql\.twitch\.tv/gql", gql),
        (r"usher\.ttvnw\.net/api/channel/hls/somechannel\.m3u8", manifest),
    ])
    r = sx.extract_live("https://www.twitch.tv/somechannel", site_id="twitch")
    assert r["ok"] is True and r["live"] is True and r["title"] == "Twitch 直播标题"
    assert r["author"] == "频道显示名" and len(r["hls"]) == 2
    assert "high.m3u8" in r["hls"][0]
    assert any(c[1].startswith("https://usher.ttvnw.net/") and "sig=SIGVAL" in c[1]
               and "token=TOKVAL" in c[1] for c in _FakeHttp.calls)

    # 未开播：token 为空
    fake_http([(r"gql\.twitch\.tv/gql", [{"data": {"streamPlaybackAccessToken": None}}])])
    r2 = sx.extract_live("https://www.twitch.tv/offlinechannel", site_id="twitch")
    assert r2["ok"] is False and "未开播" in r2["error"]
    # 保留路径不是频道名
    assert sx.extract_live("https://www.twitch.tv/directory", site_id="twitch")["ok"] is False


def test_live_tiktok_dtda_and_page_fallback(fake_http):
    pull = {"data": {
        "origin": {"main": {"hls": "https://pull.example.invalid/origin.m3u8",
                            "flv": "https://pull.example.invalid/origin.flv"}},
        "hd": {"main": {"hls": "https://pull.example.invalid/hd.m3u8",
                        "flv": "https://pull.example.invalid/hd.flv"}},
    }}
    room = {"statusCode": 0, "data": {
        "user": {"nickname": "主播名", "uniqueId": "liveuser"},
        "liveRoom": {"status": 2, "title": "TikTok 直播标题",
                     "streamData": {"pull_data": {"stream_data": json.dumps(pull)}}},
    }}
    rehyd = {"__DEFAULT_SCOPE__": {"webapp.app-context": {"wid": "7300000000000000088"}}}
    live_html = ('<html><title>Live</title><script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" '
                 'type="application/json">%s</script></html>' % json.dumps(rehyd))
    fake_http([
        (r"tiktok\.com/@liveuser/live", live_html),
        (r"tiktok\.com/api-live/user/room/", room),
    ])
    r = sx.extract_live("https://www.tiktok.com/@liveuser/live", site_id="tiktok")
    assert r["ok"] is True and r["title"] == "TikTok 直播标题" and r["author"] == "主播名"
    assert len(r["hls"]) == 2 and len(r["flv"]) == 2
    api_call = [c for c in _FakeHttp.calls if "/api-live/user/room/" in c[1]][0]
    assert "uniqueId=liveuser" in api_call[1] and "sourceType=54" in api_call[1]
    assert "device_id=7300000000000000088" in api_call[1]
    assert "X-Dynosaur=" in api_call[1] and "X-Gnarly=" in api_call[1]

    # 接口未开播 / 失败 -> 页面 SIGI_STATE 兜底
    sigi = {"LiveRoom": {"liveRoomUserInfo": {"liveRoom": {
        "status": 2, "title": "页内直播",
        "streamData": {"pull_data": {"stream_data": json.dumps(pull)}}}}}}
    fake_http([
        (r"tiktok\.com/@another/live", '<script id="SIGI_STATE" type="application/json">%s</script>'
         % json.dumps(sigi)),
        (r"tiktok\.com/api-live/user/room/", {"statusCode": 0, "data": {"liveRoom": {"status": 4}}}),
    ])
    r2 = sx.extract_live("https://www.tiktok.com/@another/live", site_id="tiktok")
    assert r2["ok"] is True and r2["engine"] == "tiktok_live_page" and len(r2["hls"]) == 2


def test_live_soop_and_chzzk(fake_http):
    master = '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080\nplaylist_1080.m3u8\n'
    fake_http([
        (r"api\.sooplive\.com/v2/stream/info/bj123", {"data": {"isStream": True, "title": "SOOP 直播标题"}}),
        (r"api\.sooplive\.com/v2/channel/info/bj123", {"data": {"streamerChannelInfo": {
            "nickname": "SOOP 作者", "channelId": "bj123"}}}),
        (r"global-media\.sooplive\.com/live/bj123/master\.m3u8", master),
    ])
    r = sx.extract_live("https://play.sooplive.co.kr/bj123/12345", site_id="soop")
    assert r["ok"] is True and r["title"] == "SOOP 直播标题" and r["author"] == "SOOP 作者 - bj123"
    assert len(r["hls"]) == 1 and r["hls"][0].endswith("playlist_1080.m3u8")
    fake_http([(r"api\.sooplive\.com/v2/stream/info/bj123", {"data": {"isStream": False}})])
    assert sx.extract_live("https://www.sooplive.co.kr/station/bj123", site_id="soop")["ok"] is False

    playback = {"media": [{"path": "https://cdn.example.invalid/chzzk/master.m3u8"}]}
    fake_http([
        (r"api\.chzzk\.naver\.com/service/v3/channels/abc123/live-detail", {"content": {
            "status": "OPEN", "liveTitle": "CHZZK 直播标题",
            "channel": {"channelName": "CHZZK 作者"},
            "livePlaybackJson": json.dumps(playback)}}),
        (r"cdn\.example\.invalid/chzzk/master\.m3u8", master),
    ])
    r2 = sx.extract_live("https://chzzk.naver.com/live/abc123", site_id="chzzk")
    assert r2["ok"] is True and r2["title"] == "CHZZK 直播标题" and r2["author"] == "CHZZK 作者"
    assert len(r2["hls"]) >= 1
    fake_http([(r"api\.chzzk\.naver\.com/", {"content": {"status": "CLOSE"}})])
    assert sx.extract_live("https://chzzk.naver.com/live/abc123", site_id="chzzk")["ok"] is False


# ----------------------------------------------------------------------
# 5. app_core 链接下载集成：yt-dlp 失败 -> 海外原生兜底
# ----------------------------------------------------------------------
class _FakeProc:
    def __init__(self, lines, rc=0):
        self.stdout = iter(lines)
        self.pid = 999999
        self._rc = rc

    def wait(self, timeout=None):
        return self._rc


def _cfg(tmp_path, **kw):
    c = dict(core.DEFAULT_CONFIG)
    c.update(link_dir=str(tmp_path / "out"), language="zh")
    c.update(kw)
    return c


def _prep_out(tmp_path, name="fb.mp4"):
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    fp = out / name
    fp.write_bytes(b"\x00" * 64)
    return fp


def test_link_download_overseas_fallback_after_ytdlp_failure(monkeypatch, tmp_path):
    fp = _prep_out(tmp_path)
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "no_cookies"))
    monkeypatch.setattr(core, "browser_cookie_sources", lambda cfg: [])
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda url: "")
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    seen = {}
    spawn_calls = []

    def fake_fb(url, **kw):
        seen["url"] = url
        seen["kw"] = kw
        return sx._ok("facebook", title="FB 兜底", author="作者", vid="123",
                      streams=[{"url": "https://cdn.example.invalid/fb_hd.mp4?token=SECRET",
                                "quality": "HD", "height": 720, "ext": ".mp4",
                                "referer": "https://www.facebook.com/", "origin": "https://www.facebook.com",
                                "user_agent": "UA-FB", "headers": {}}],
                      extra={"engine": "facebook_lux", "fallback": True})

    def spawn(args, **kw):
        spawn_calls.append(list(args))
        if len(spawn_calls) == 1:
            return _FakeProc(["[download] ERROR: yt-dlp failed\n"], 1)
        return _FakeProc(["FILE:%s\n" % fp, "[download] 100.0%\n"], 0)

    monkeypatch.setattr(sx, "extract_fallback", fake_fb)
    monkeypatch.setattr(core, "_spawn_process", spawn)
    lines = []
    url = "https://www.facebook.com/watch/?v=123"
    ok, msg, path = core.run_link_download(url, _cfg(tmp_path), on_line=lines.append)
    assert ok is True and path == str(fp) and len(spawn_calls) == 2
    assert spawn_calls[0][-1] == url
    assert spawn_calls[1][-1].startswith("https://cdn.example.invalid/fb_hd.mp4")
    assert "UA-FB" in spawn_calls[1] and "--referer" in spawn_calls[1]
    assert any("原生兜底适配" in x and "FB 兜底" in x for x in lines)
    assert not any("SECRET" in x for x in lines)
    assert seen["kw"].get("site_id") == "facebook"

    # 开关关闭：不再尝试原生兜底，仅 1 次 yt-dlp 失败
    calls2 = []
    monkeypatch.setattr(core, "_spawn_process", lambda args, **kw: (calls2.append(list(args)) or _FakeProc(["ERR\n"], 1)))
    ok2, msg2, path2 = core.run_link_download(url, _cfg(tmp_path, feature_flags={"native_site_adapters": False}))
    assert ok2 is False and path2 == "" and len(calls2) == 1
    assert "ERR" in msg2


def test_link_download_overseas_fallback_miss_returns_original_error(monkeypatch, tmp_path):
    _prep_out(tmp_path)
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "no_cookies"))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: _FakeProc(["ORIGINAL_ERR\n"], 1))
    monkeypatch.setattr(sx, "extract_fallback", lambda *a, **k: sx._fail("vimeo", "接口不可用"))
    lines = []
    ok, msg, path = core.run_link_download("https://vimeo.com/123456", _cfg(tmp_path), on_line=lines.append)
    assert ok is False and path == "" and "ORIGINAL_ERR" in msg and "接口不可用" in msg
    assert any("原生兜底未命中" in x for x in lines)


def test_link_download_youtube_bot_retry_then_overseas_fallback(monkeypatch, tmp_path):
    fp = _prep_out(tmp_path, "yt.mp4")
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "no_cookies"))
    monkeypatch.setattr(core, "browser_cookie_sources", lambda cfg: [])
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda url: "")
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    spawn_calls = []

    def spawn(args, **kw):
        spawn_calls.append(list(args))
        if args[-1].startswith("https://www.youtube.com/watch?v="):
            return _FakeProc(["ERROR: Sign in to confirm you're not a bot\n"], 1)
        return _FakeProc(["FILE:%s\n" % fp], 0)

    monkeypatch.setattr(sx, "extract_fallback", lambda *a, **k: sx._ok(
        "youtube", title="YT 兜底", vid="dQw4w9WgXcQ",
        streams=[{"url": "https://cdn.example.invalid/yt720.mp4", "quality": "720p",
                  "height": 720, "ext": ".mp4", "headers": {}}],
        extra={"fallback": True}))
    monkeypatch.setattr(core, "_spawn_process", spawn)
    url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    lines = []
    ok, msg, path = core.run_link_download(url, _cfg(tmp_path), on_line=lines.append)
    assert ok is True and path == str(fp)
    # 1 次默认 + 2 次 YouTube 人机验证参数组 = 3 次失败，然后第 4 次用原生兜底直链成功
    assert len(spawn_calls) == 4
    assert spawn_calls[0][-1] == url and spawn_calls[2][-1] == url
    assert spawn_calls[3][-1].startswith("https://cdn.example.invalid/yt720.mp4")
    assert sum("--extractor-args" in a for a in spawn_calls[:3]) == 2
    assert any("人机验证" in x for x in lines) and any("原生兜底适配" in x for x in lines)


# ----------------------------------------------------------------------
# 6. browser_worker 集成：页面任务兜底 / 直播顺序
# ----------------------------------------------------------------------
def _worker_job(url, site="Facebook", **kw):
    j = {"key": "k1", "kind": "page", "url": url, "site": site, "title": "页面标题",
         "headers": {"referer": url, "user_agent": "UA-PAGE"}, "ts": 1}
    j.update(kw)
    return j


def test_worker_page_job_overseas_fallback_after_ytdlp_fail(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "fb_fallback.mp4"
    fp.write_bytes(b"\x00" * 64)
    calls = []

    def run_ytdlp(url, **kw):
        calls.append((url, kw))
        if len(calls) == 1:
            return None, "yt-dlp failed"
        return str(fp), ""

    monkeypatch.setattr(bw, "OUT", str(out))
    monkeypatch.setattr(bw, "_flag", lambda name: True)
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "c_user=1")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda *a, **k: "http://127.0.0.1:7890")
    monkeypatch.setattr(bw, "_run_ytdlp", run_ytdlp)
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda u: False)
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_repair_file", lambda p, *a: True)
    monkeypatch.setattr(bw, "_log", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_render_save_name", lambda vals, tmpl, default: default)
    seen = {}
    def fb(url, **kw):
        seen["url"] = url; seen["kw"] = kw
        return sx._ok("facebook", title="FB 页面兜底", vid="123",
                      streams=[{"url": "https://cdn.example.invalid/fb720.mp4",
                                "quality": "HD", "height": 720, "ext": ".mp4",
                                "referer": "https://www.facebook.com/", "headers": {}}],
                      extra={"fallback": True})
    monkeypatch.setattr(sx, "extract_fallback", fb)
    url = "https://www.facebook.com/watch/?v=123"
    res = bw._run_page_job(_worker_job(url, site="Facebook"))
    assert res == (str(fp), "") and len(calls) == 2
    assert calls[0][0] == url and calls[1][0].startswith("https://cdn.example.invalid/fb720.mp4")
    assert seen["url"] == url and seen["kw"].get("site_id") == "facebook"
    assert "c_user=1" in seen["kw"].get("cookie", "")
    assert calls[1][1].get("site_id") == "facebook" and calls[1][1].get("out_base")


def test_worker_classify_live_overseas_ytdlp_first_then_native_fallback(monkeypatch):
    order = []
    monkeypatch.setattr(bw, "_page_live_candidate", lambda job: True)
    monkeypatch.setattr(bw, "_flag", lambda name: True)
    monkeypatch.setattr(bw, "_page_has_live_hint", lambda key: False)
    monkeypatch.setattr(sx, "detect_site", lambda u: "twitch")
    monkeypatch.setattr(sx, "uses_native", lambda sid, kind="live": False)
    monkeypatch.setattr(sx, "is_live_url", lambda u, sid="", live_hint=False: True)
    monkeypatch.setattr(sx, "has_fallback_extractor", lambda sid, kind="live": True)
    monkeypatch.setattr(bw, "_ytdlp_live_info", lambda job: (order.append("ytdlp") or None))
    monkeypatch.setattr(bw, "_native_live_info", lambda job: (order.append("native") or {
        "urls": ["https://cdn.example.invalid/live.m3u8"], "headers": {},
        "alternates": [], "title": "Twitch 直播"}))
    res = bw._classify_live_job({"key": "k", "kind": "page", "url": "https://www.twitch.tv/somechannel",
                                 "title": "直播"})
    assert order == ["ytdlp", "native"] and res and res["live_kind"] == "page"
    assert res["urls"] == ["https://cdn.example.invalid/live.m3u8"]

    # 国内原生直播仍是原生优先
    order.clear()
    monkeypatch.setattr(sx, "detect_site", lambda u: "douyin")
    monkeypatch.setattr(sx, "uses_native", lambda sid, kind="live": True)
    monkeypatch.setattr(bw, "_native_live_info", lambda job: (order.append("native") or {
        "urls": ["https://cdn.example.invalid/dy.m3u8"], "headers": {}, "alternates": []}))
    res2 = bw._classify_live_job({"key": "k2", "kind": "page", "url": "https://live.douyin.com/123",
                                  "title": "抖音直播"})
    assert order == ["native"] and res2 and res2["urls"] == ["https://cdn.example.invalid/dy.m3u8"]

def test_v43_every_generic_overseas_site_has_generic_fallback(fake_http):
    """全部没有专属解析器的海外注册站点，都必须能走通用页面兜底（不抛异常、不落空）。"""
    generic_page = (
        '<html><head><title>Generic</title><script type="application/ld+json">'
        '{"@type":"VideoObject","name":"Generic Video",'
        '"contentUrl":"https://cdn.example.invalid/generic720.mp4"}</script></head></html>')
    dedicated = set(ox.VIDEO_HANDLERS) | set(getattr(sx._extra, "VIDEO_HANDLERS", {}))
    generic_ids = sorted(sid for sid in sr.OVERSEAS_SITE_IDS
                         if sid not in dedicated and sx.engine_for(sid, "video") == "yt-dlp")
    assert len(generic_ids) >= 50
    fake_http([(r".*", generic_page)])
    for sid in generic_ids:
        r = sx.extract_fallback("https://www.example.com/video/1", site_id=sid)
        assert isinstance(r, dict), sid
        assert r["ok"] is True and r.get("fallback") is True, (sid, r.get("error"))
        assert r["entries"][0]["streams"][0]["url"].endswith("generic720.mp4"), sid


def test_v43_vk_vkvideo_url_and_tiktok_live_numeric_room(fake_http):
    vk_html = ('<title>VK</title><h1 class="VideoPageInfoRow__title">VK2</h1>'
               '<video><source src="https://vk-cdn.net/videos/480.mp4?quality=480"></video>')
    fake_http([(r"m\.vk\.com/video-1_2", vk_html)])
    r = sx.extract_fallback("https://vkvideo.ru/video-1_2", site_id="vk")
    assert r["ok"] is True and "vk-cdn.net" in _stream_urls(r)[0]
    assert any(c[1] == "https://m.vk.com/video-1_2" for c in _FakeHttp.calls)

    pull = {"data": {"origin": {"main": {"hls": "https://pull.example.invalid/r.m3u8",
                                         "flv": "https://pull.example.invalid/r.flv"}}}}
    room = {"statusCode": 0, "data": {
        "status": 2, "title": "数字房间直播",
        "owner": {"nickname": "数字主播", "display_id": "numuser"},
        "stream_url": {"live_core_sdk_data": {"pull_data": {"stream_data": json.dumps(pull)}}},
    }}
    rehyd = {"__DEFAULT_SCOPE__": {"webapp.app-context": {"wid": "7300000000000000077"}}}
    fake_http([
        (r"tiktok\.com/live/", '<html><script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" '
         'type="application/json">%s</script></html>' % json.dumps(rehyd)),
        (r"webcast\.tiktok\.com/webcast/room/info/", room),
    ])
    r2 = sx.extract_live("https://www.tiktok.com/live/7123456789012345678", site_id="tiktok")
    assert r2["ok"] is True and r2["title"] == "数字房间直播" and r2["author"] == "数字主播"
    call = [c for c in _FakeHttp.calls if "webcast/room/info" in c[1]][0]
    assert "room_id=7123456789012345678" in call[1] and "device_id=7300000000000000077" in call[1]


def test_v43_malformed_payloads_never_raise(fake_http):
    # 各类脏 JSON / 空响应都应返回 ok=False 或容错结果，绝不能向外抛异常
    dirty = '{"videos": [{"name": "720p", "url": "https://cdn.example.invalid/ok.mp4", "size": "bad"}], "height": "x"}'
    fake_http([
        (r"ok\.ru/dk", dirty),
        (r"tiktok\.com/", "<html>not json</html>"),
        (r"tiktok\.com/api/item/detail/", "<html>blocked</html>"),
        (r"rumble\.com/", "<html>oops</html>"),
        (r"vimeo\.com/", "<html>oops</html>"),
    ])
    assert sx.extract_fallback("https://ok.ru/video/123", site_id="ok")["ok"] is True
    r_tt = sx.extract_fallback("https://www.tiktok.com/@a/video/7300000000000000009", site_id="tiktok")
    assert r_tt["ok"] is False
    assert sx.extract_fallback("https://rumble.com/vbad.html", site_id="rumble")["ok"] is False
    assert sx.extract_fallback("https://vimeo.com/999", site_id="vimeo")["ok"] is False


def test_live_showroom_twitcasting_17live_langlive_picarto_shopee(fake_http):
    master = ('#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720\n'
              '720p.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=640x360\n360p.m3u8\n')

    # SHOWROOM
    fake_http([
        (r"showroom-live\.com/api/live/live_info\?room_id=12345",
         {"room_name": "SR 房间", "main_name": "SR 主播", "live_status": 2}),
        (r"showroom-live\.com/api/live/streaming_url\?room_id=12345",
         {"streaming_url_list": [{"type": "hls_all", "url": "https://cdn.example.invalid/sr/master.m3u8"}]}),
        (r"cdn\.example\.invalid/sr/master\.m3u8", master),
    ])
    r = sx.extract_live("https://www.showroom-live.com/r/12345", site_id="showroom")
    assert r["ok"] is True and r["title"] == "SR 房间" and r["author"] == "SR 主播"
    assert len(r["hls"]) == 2 and "720p.m3u8" in r["hls"][0]
    fake_http([(r"live_info", {"room_name": "SR", "live_status": 1})])
    assert sx.extract_live("https://www.showroom-live.com/r/12345", site_id="showroom")["ok"] is False

    # TwitCasting
    tw_page = ('<title>Twit 主播 (@twuser)  的直播 - Twit</title>'
               '<meta name="twitter:title" content="Twit 直播标题">\n  <meta>'
               'data-is-onlive="true"\n  data-view-mode="pc"')
    fake_http([
        (r"twitcasting\.tv/twuser", tw_page),
        (r"twitcasting\.tv/streamserver\.php\?target=twuser", {"tc-hls": {"streams": {
            "low": "https://cdn.example.invalid/tw/low.m3u8",
            "high": "https://cdn.example.invalid/tw/high.m3u8",
            "medium": "https://cdn.example.invalid/tw/mid.m3u8"}}}),
    ])
    r2 = sx.extract_live("https://twitcasting.tv/twuser", site_id="twitcasting")
    assert r2["ok"] is True and r2["title"] == "Twit 直播标题" and r2["author"] == "twuser"
    assert [u.rsplit("/", 1)[1] for u in r2["hls"]] == ["high.m3u8", "mid.m3u8", "low.m3u8"]
    fake_http([(r"twitcasting\.tv/twuser", '<title>x</title>data-is-onlive="false"\n data-view-mode="pc"')])
    assert sx.extract_live("https://twitcasting.tv/twuser", site_id="twitcasting")["ok"] is False

    # 17LIVE
    fake_http([
        (r"wap-api\.17app\.co/api/v1/user/room/room17", {"displayName": "主播17"}),
        (r"wap-api\.17app\.co/api/v1/lives/room17/viewers/alive",
         {"status": 2, "pullURLsInfo": {"rtmpURLs": [
             {"urlHighQuality": "https://cdn.example.invalid/17/high.flv",
              "urlLowQuality": "https://cdn.example.invalid/17/low.flv"}]}}),
    ])
    r3 = sx.extract_live("https://17.live/room17", site_id="17live")
    assert r3["ok"] is True and r3["author"] == "主播17"
    assert r3["flv"][0].endswith("high.flv") and "low.flv" in r3["flv"][1]
    fake_http([(r"api/v1/user/room/room17", {"displayName": "主播17"}),
               (r"viewers/alive", {"status": 1})])
    assert sx.extract_live("https://17.live/room17", site_id="17live")["ok"] is False

    # LangLive
    fake_http([(r"api\.lang\.live/langweb/v1/room/liveinfo\?room_id=roomll",
                {"data": {"live_info": {
                    "nickname": "LL主播", "live_status": 1, "room_name": "LL房间",
                    "liveurl": "https://cdn.example.invalid/ll.flv",
                    "liveurl_hls": "https://cdn.example.invalid/ll/master.m3u8"}}}),
               (r"cdn\.example\.invalid/ll/master\.m3u8", master)])
    r4 = sx.extract_live("https://www.lang.live/roomll", site_id="langlive")
    assert r4["ok"] is True and r4["title"] == "LL房间" and r4["author"] == "LL主播"
    assert r4["flv"] == ["https://cdn.example.invalid/ll.flv"] and len(r4["hls"]) == 2

    # Picarto
    fake_http([(r"ptvintern\.picarto\.tv/api/channel/detail/pchan",
                {"channel": {"name": "pchan", "online": True, "title": "P 标题"}})])
    r5 = sx.extract_live("https://picarto.tv/pchan", site_id="picarto")
    assert r5["ok"] is True and r5["title"] == "P 标题"
    assert "golive+pchan/index.m3u8" in r5["hls"][0]
    fake_http([(r"ptvintern\.picarto\.tv", {"channel": {"name": "pchan", "online": False}})])
    assert sx.extract_live("https://picarto.tv/pchan", site_id="picarto")["ok"] is False

    # Shopee Live（分享链接 -> 跟随跳转 -> session 接口）
    fake_http([
        (r"https://s\.shopee\.sg/share/abc", lambda m, u, b, h: (
            200, "https://live.shopee.sg/share?from=live&session=802458&uid=42", "<html>ok</html>")),
        (r"live\.shopee\.sg/api/v1/session/802458", {"data": {"session": {
            "status": 1, "title": "Shopee 标题", "nickname": "S主播",
            "play_url": "https://cdn.example.invalid/shopee.flv", "uid": 42}}}),
    ])
    r6 = sx.extract_live("https://s.shopee.sg/share/abc", site_id="shopee_live")
    assert r6["ok"] is True and r6["title"] == "Shopee 标题" and r6["author"] == "S主播"
    assert r6["flv"] == ["https://cdn.example.invalid/shopee.flv"]
    fake_http([(r"live\.shopee\.sg/share\?", (200, "https://live.shopee.sg/share?session=1", "")),
               (r"live\.shopee\.sg/api/v1/session/1", {"data": {"session": {"status": 0}}})])
    assert sx.extract_live("https://live.shopee.sg/share?session=1", site_id="shopee_live")["ok"] is False


def test_v43_runtime_missing_checks_overseas_modules(monkeypatch, tmp_path):
    eng = tmp_path / "engine"
    eng.mkdir()
    sp = tmp_path / "site-packages"
    (sp / "mitmproxy").mkdir(parents=True)
    (sp / "yt_dlp").mkdir(parents=True)
    py = tmp_path / "python.exe"; py.write_text("x")
    ff = tmp_path / "ffmpeg.exe"; ff.write_text("x")
    for name in ("worker_mitm.py", "capture_addon.py", "worker_download.py", "douyin_share.py",
                 "browser_addon.py", "browser_worker.py", "worker_guard.py",
                 "site_registry.py", "site_extractors.py"):
        (eng / name).write_text("# stub")
    monkeypatch.setattr(core, "PYTHON", str(py))
    monkeypatch.setattr(core, "ENGINE", str(eng))
    monkeypatch.setattr(core, "FFMPEG", str(ff))
    monkeypatch.setattr(core, "SITE_PACKAGES", str(sp))
    monkeypatch.setattr(core, "WORKER_MITM", str(eng / "worker_mitm.py"))
    monkeypatch.setattr(core, "ADDON", str(eng / "capture_addon.py"))
    monkeypatch.setattr(core, "WORKER_DOWNLOAD", str(eng / "worker_download.py"))
    monkeypatch.setattr(core, "BROWSER_ADDON", str(eng / "browser_addon.py"))
    monkeypatch.setattr(core, "WORKER_BROWSER", str(eng / "browser_worker.py"))
    monkeypatch.setattr(core, "WORKER_GUARD", str(eng / "worker_guard.py"))
    miss = core._runtime_missing()
    assert any("overseas_extractors.py" in m for m in miss)
    assert any("extra_extractors.py" in m for m in miss)
    assert any("tiktok_sign.py" in m for m in miss)
    (eng / "overseas_extractors.py").write_text("# stub")
    (eng / "extra_extractors.py").write_text("# stub")
    (eng / "tiktok_sign.py").write_text("# stub")
    assert core._runtime_missing() == []


def test_v43_worker_native_live_info_honors_live_hint_for_youtube(monkeypatch):
    seen = {}
    monkeypatch.setattr(bw, "_flag", lambda n: True)
    monkeypatch.setattr(bw, "_page_has_live_hint", lambda k: False)
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "SID=1")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_log", lambda *a, **k: None)
    def fake_live(url, **kw):
        seen["url"] = url; seen["kw"] = kw
        return {"ok": True, "live": True, "title": "YT Live", "hls": ["https://cdn.example.invalid/l.m3u8"],
                "flv": [], "headers": {"referer": "https://www.youtube.com/", "user_agent": "UA"}}
    monkeypatch.setattr(sx, "extract_live", fake_live)
    job = {"key": "k", "kind": "page", "url": "https://www.youtube.com/watch?v=live1234567",
           "site": "YouTube", "site_id": "youtube", "title": "直播", "headers": {}, "live_hint": True}
    info = bw._native_live_info(job)
    assert info and info["urls"] == ["https://cdn.example.invalid/l.m3u8"]
    assert seen["url"].startswith("https://www.youtube.com/watch?v=live1234567")
    assert seen["kw"].get("site_id") == "youtube"


def test_v43_link_fallback_carries_cookie_jar_and_cleans_it(monkeypatch, tmp_path):
    cap = tmp_path / "capture"
    cap.mkdir()
    (cap / "browser_cookies.json").write_text(json.dumps({
        "www.facebook.com": {"ts": 1, "jar": [
            {"name": "c_user", "value": "FBCOOKIE", "domain": "facebook.com",
             "host_only": False, "path": "/", "secure": True, "expires": 0}]}}), encoding="utf-8")
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(cap))
    out = tmp_path / "out"; out.mkdir()
    fp = out / "fb.mp4"; fp.write_bytes(b"\x00" * 64)
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    jars = []

    def spawn(args, **kw):
        if "--cookies" in args:
            jp = args[args.index("--cookies") + 1]
            jars.append((jp, os.path.isfile(jp), open(jp, encoding="utf-8").read() if os.path.isfile(jp) else ""))
        if args[-1].startswith("https://www.facebook.com/"):
            return _FakeProc(["[download] ERROR: fail\n"], 1)
        return _FakeProc(["FILE:%s\n" % fp], 0)

    monkeypatch.setattr(sx, "extract_fallback", lambda *a, **k: sx._ok(
        "facebook", title="FB", vid="1",
        streams=[{"url": "https://cdn.example.invalid/fb720.mp4", "quality": "HD",
                  "height": 720, "ext": ".mp4", "headers": {}}], extra={"fallback": True}))
    monkeypatch.setattr(core, "_spawn_process", spawn)
    ok, msg, path = core.run_link_download("https://www.facebook.com/watch/?v=1", _cfg(tmp_path))
    assert ok is True and path == str(fp) and len(jars) >= 2
    assert all(exists and "FBCOOKIE" in txt for _jp, exists, txt in jars)
    assert all(not os.path.exists(jp) for jp, _ex, _t in jars)
