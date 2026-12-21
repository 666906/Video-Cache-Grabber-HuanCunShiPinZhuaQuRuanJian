# -*- coding: utf-8 -*-
"""v4.1.0 逐站原生提取适配器回归测试。

覆盖：
  · 原生适配器注册表 / 检测 / 分类（视频 / 直播）/ 开关默认值 / 站点注册表标注
  · 12 个站点解析逻辑（真实样例夹具：B站 / 腾讯 / AcFun / 好看 / 抖音直播 / 虎牙直播 /
    YouTube / TikTok / 微博 / 快手 / 小红书 / 西瓜）
  · 异常与边界：加密页 / 未开播 / 图文笔记 / 多段 durl / 未知站点 / 异常不抛
  · 与 app_core.run_link_download、browser_worker._run_page_job、_native_live_info 的集成与回退
"""
import base64
import json
import os
import re

import pytest

import app_core as core
import browser_worker as bw
import site_extractors as sx
import site_registry as sr


# ----------------------------------------------------------------------
# 通用：假 HTTP 会话（按 URL 正则返回夹具）
# ----------------------------------------------------------------------
class _FakeHttp:
    routes = []
    calls = []

    def __init__(self, headers=None, cookie="", proxy="", timeout=10.0, max_bytes=3_000_000, **kw):
        self.headers = dict(headers or {})
        self.cookie = cookie or ""
        self.proxy = proxy or ""
        self.cookies = {}

    def add_cookie(self, k, v):
        self.cookies[str(k)] = str(v)

    def cookie_string(self):
        return "; ".join("%s=%s" % kv for kv in self.cookies.items())

    def _resolve(self, method, url, body=None):
        _hdrs = dict(self.headers)
        _ck = self.cookie_string()
        if _ck:
            _hdrs["Cookie"] = _ck
        _FakeHttp.calls.append((method, url, body, _hdrs, self.proxy))
        for pattern, resp in _FakeHttp.routes:
            if re.search(pattern, url):
                if callable(resp):
                    r = resp(method, url, body, self.headers)
                else:
                    r = resp
                if isinstance(r, tuple):
                    return r
                if isinstance(r, (dict, list)):
                    return 200, url, json.dumps(r, ensure_ascii=False)
                return 200, url, str(r)
        return 404, url, ""

    def get_text(self, url, headers=None, timeout=None, max_bytes=None):
        st, final, text = self._resolve("GET", url)
        return st, final, text

    def get_json(self, url, headers=None, timeout=None, max_bytes=None):
        st, final, text = self._resolve("GET", url)
        try:
            return st, final, json.loads(text)
        except Exception:
            return st, final, None

    def get_bytes(self, url, headers=None, timeout=None, max_bytes=None):
        st, final, text = self._resolve("GET", url)
        return st, final, "", text.encode("utf-8", "replace")

    def post(self, url, body=b"", headers=None, timeout=None, max_bytes=None, form=None, json_body=None):
        payload = json_body if json_body is not None else form
        st, final, text = self._resolve("POST", url, payload)
        return st, final, "", text.encode("utf-8", "replace")

    def post_json(self, url, json_body=None, headers=None, timeout=None, max_bytes=None):
        st, final, text = self._resolve("POST", url, json_body)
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


# ----------------------------------------------------------------------
# 1. 注册表 / 开关 / 检测
# ----------------------------------------------------------------------
def test_native_site_adapters_flag_default_on_and_in_gui():
    assert core.DEFAULT_FEATURE_FLAGS["native_site_adapters"] is True
    assert core.feature_on({}, "native_site_adapters") is True
    assert core.feature_on({"feature_flags": {"native_site_adapters": False}}, "native_site_adapters") is False
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "douyin_helper.py"),
               encoding="utf-8").read()
    assert '("native_site_adapters",' in src


def test_adapter_info_covers_expected_sites_and_kinds():
    ids = sx.supported_ids()
    for sid in ("bilibili", "tencent", "acfun", "haokan", "douyin", "huya",
                "youtube", "tiktok", "weibo", "kuaishou", "xiaohongshu", "xigua"):
        assert sid in ids, sid
        assert sx.has_extractor(sid), sid
    assert sx.has_live_extractor("douyin") and sx.has_live_extractor("huya")
    assert not sx.has_live_extractor("bilibili")
    info = {x["site_id"]: x for x in sx.adapter_info()}
    assert info["bilibili"]["verified"] == "live" and info["bilibili"]["video"] is True
    assert info["douyin"]["live"] is True and info["douyin"]["video"] is True
    for item in info.values():
        assert item.get("zh") and item.get("source") and item.get("desc")
    # GUI / 站点注册表标注
    sites = {s["id"]: s for s in sr.all_sites()}
    assert sites["bilibili"].get("native", {}).get("verified") == "live"
    assert sites["huya"].get("native", {}).get("live") is True
    assert sr.has_native_extractor("acfun") is True and sr.has_native_extractor("iqiyi") is False


def test_detect_site_and_live_url():
    assert sx.detect_site("https://www.bilibili.com/video/BV1GJ411x7h7") == "bilibili"
    assert sx.detect_site("https://v.qq.com/x/page/u4103uim003.html") == "tencent"
    assert sx.detect_site("https://www.acfun.cn/v/ac49083582") == "acfun"
    assert sx.detect_site("https://haokan.baidu.com/v?vid=123") == "haokan"
    assert sx.detect_site("https://live.douyin.com/80017709309") == "douyin"
    assert sx.detect_site("https://www.huya.com/660000") == "huya"
    assert sx.detect_site("https://www.youtube.com/watch?v=abc") == "youtube"
    assert sx.detect_site("https://example.invalid/x") == ""
    assert sx.is_live_url("https://live.douyin.com/80017709309") is True
    assert sx.is_live_url("https://www.douyin.com/video/7123456789012345678") is False
    assert sx.is_live_url("https://www.huya.com/660000") is True
    assert sx.is_live_url("https://www.bilibili.com/video/BV1GJ411x7h7") is False
    # 直播链接不能当普通视频提取
    r = sx.extract("https://example.invalid/x")
    assert r["ok"] is False and "error" in r
    r2 = sx.extract_live("https://example.invalid/x")
    assert r2["ok"] is False


def test_unknown_or_bad_input_never_raises():
    for bad in ("", "not a url", "ftp://x/y", None, 123):
        r = sx.extract(bad)
        assert isinstance(r, dict) and r.get("ok") is False
    r = sx.extract_live(None)
    assert r.get("ok") is False
    assert sx.best_stream(None) is None and sx.best_stream({"entries": []}) is None
    assert sx.ytdlp_header_args(None) == []
    assert sx.summarize(None) == ""


def test_http_exceptions_are_swallowed(monkeypatch):
    def _boom(url, ctx):
        raise RuntimeError("boom")
    monkeypatch.setitem(sx._VIDEO_HANDLERS, "bilibili", _boom)
    r = sx.extract("https://www.bilibili.com/video/BV1GJ411x7h7", site_id="bilibili")
    assert r["ok"] is False and "异常" in r["error"]
    monkeypatch.setitem(sx._LIVE_HANDLERS, "huya", _boom)
    r2 = sx.extract_live("https://www.huya.com/660000", site_id="huya")
    assert r2["ok"] is False and "异常" in r2["error"]


# ----------------------------------------------------------------------
# 2. 哔哩哔哩
# ----------------------------------------------------------------------
_BILI_SPI = {"code": 0, "data": {"b_3": "BUVID3-TEST", "b_4": "BUVID4-TEST"}}
_BILI_VIEW = {"code": 0, "data": {
    "bvid": "BV1GJ411x7h7", "aid": 12345, "title": "测试视频标题", "cid": 137649199,
    "owner": {"name": "测试UP主"}, "duration": 213,
    "pages": [{"cid": 137649199, "page": 1, "part": "正片"}]}}
_BILI_PLAY = {"code": 0, "data": {
    "quality": 64, "format": "mp4720", "accept_description": ["高清 720P", "标清 480P", "流畅 360P"],
    "durl": [{"order": 1, "size": 51234567, "url": "https://upos-test.bilivideo.com/v/abc.mp4?deadline=1",
              "backup_url": ["https://bak-test.bilivideo.com/v/abc.mp4"]}]}}


def test_bilibili_native_hit(fake_http):
    fh = fake_http([
        (r"api\.bilibili\.com/x/frontend/finger/spi", _BILI_SPI),
        (r"api\.bilibili\.com/x/web-interface/view", _BILI_VIEW),
        (r"api\.bilibili\.com/x/player/playurl", _BILI_PLAY),
    ])
    r = sx.extract("https://www.bilibili.com/video/BV1GJ411x7h7")
    assert r["ok"] is True and r["site"] == "bilibili"
    assert r["title"] == "测试视频标题" and r["author"] == "测试UP主" and r["id"] == "BV1GJ411x7h7"
    s = sx.best_stream(r)
    assert s["quality"] == "720P" and s["height"] == 720 and s["ext"] == ".mp4"
    assert s["url"].startswith("https://upos-test.bilivideo.com/") and s["size"] == 51234567
    assert s["backup"] == ["https://bak-test.bilivideo.com/v/abc.mp4"]
    assert s["referer"] == "https://www.bilibili.com/" and s["origin"] == "https://www.bilibili.com"
    # 指纹 Cookie 已补进会话；playurl 请求带 platform=html5
    assert any("finger/spi" in c[1] for c in fh.calls)
    play_call = [c for c in fh.calls if "playurl" in c[1]][0]
    assert "platform=html5" in play_call[1] and "fnval=1" in play_call[1] and "qn=64" in play_call[1]
    assert "buvid3=BUVID3-TEST" in (play_call[3].get("Cookie") or "")
    # 摘要不泄露签名 URL
    sm = sx.summarize(r)
    assert "测试视频标题" in sm and "http" not in sm and "deadline" not in sm


def test_bilibili_multipart_durl_falls_back(fake_http):
    fake_http([
        (r"finger/spi", _BILI_SPI),
        (r"web-interface/view", _BILI_VIEW),
        (r"player/playurl", {"code": 0, "data": {"quality": 64, "durl": [
            {"url": "https://upos-test.bilivideo.com/1.mp4", "size": 1},
            {"url": "https://upos-test.bilivideo.com/2.mp4", "size": 1}]}}),
    ])
    r = sx.extract("https://www.bilibili.com/video/BV1GJ411x7h7")
    assert r["ok"] is False and "durl" in r["error"]


def test_bilibili_view_code_error_falls_back(fake_http):
    fake_http([
        (r"finger/spi", _BILI_SPI),
        (r"web-interface/view", {"code": -404, "message": "啥都木有"}),
    ])
    r = sx.extract("https://www.bilibili.com/video/BV1GJ411x7h7")
    assert r["ok"] is False and "-404" in r["error"]


def test_bilibili_part_title_appended(fake_http):
    view = json.loads(json.dumps(_BILI_VIEW))
    view["data"]["title"] = "合集标题"
    view["data"]["pages"] = [{"cid": 111, "page": 1, "part": "P1"}, {"cid": 222, "page": 2, "part": "第二集"}]
    play = json.loads(json.dumps(_BILI_PLAY))
    fake_http([
        (r"finger/spi", _BILI_SPI),
        (r"web-interface/view", view),
        (r"player/playurl", play),
    ])
    r = sx.extract("https://www.bilibili.com/video/BV1GJ411x7h7?p=2")
    assert r["ok"] is True and r["title"] == "合集标题 - 第二集"
    assert "cid=222" in [c[1] for c in _FakeHttp.calls if "playurl" in c[1]][0]


# ----------------------------------------------------------------------
# 3. 腾讯视频
# ----------------------------------------------------------------------
_TENCENT_GETINFO = ('QZOutputJson={"em":0,"fl":{"fi":[{"id":"fhd"},{"id":"shd"}]},"vl":{"vi":[{"ti":"腾讯测试标题",'
                    '"fn":"u4103uim003.mp4","fvkey":"FVKEY123","vh":720,"vw":1280,"fs":6078904,"td":95,'
                    '"ul":{"ui":[{"url":"https://apd-test.v.smtcdns.com/"},{"url":"https://apd-bak.v.smtcdns.com/"}]}}]}};')


def test_tencent_native_hit_with_cover_id(fake_http):
    fake_http([
        (r"node\.video\.qq\.com/x/api/float_vinfo2", {"c": {"video_ids": ["u4103uim003"], "title": "封面标题"}}),
        (r"vv\.video\.qq\.com/getinfo", _TENCENT_GETINFO),
    ])
    r = sx.extract("https://v.qq.com/x/cover/mzc002000tqsinr.html")
    assert r["ok"] is True and r["site"] == "tencent"
    s = sx.best_stream(r)
    assert r["title"] == "腾讯测试标题" and s["quality"] == "720P" and s["height"] == 720
    assert s["url"] == "https://apd-test.v.smtcdns.com/u4103uim003.mp4?vkey=FVKEY123"
    assert s["backup"] == ["https://apd-bak.v.smtcdns.com/u4103uim003.mp4?vkey=FVKEY123"]
    assert s["size"] == 6078904 and r["duration"] == 95
    assert "defn=fhd" in [c[1] for c in _FakeHttp.calls if "getinfo" in c[1]][0]
    sm = sx.summarize(r)
    assert "腾讯测试标题" in sm and "http" not in sm


def test_tencent_em_error_and_empty_vi(fake_http):
    fake_http([(r"vv\.video\.qq\.com/getinfo", 'QZOutputJson={"em":2,"msg":"需要会员"};')])
    r = sx.extract("https://v.qq.com/x/page/u4103uim003.html")
    assert r["ok"] is False and "em=2" in r["error"]
    fake_http([(r"vv\.video\.qq\.com/getinfo", 'QZOutputJson={"em":0,"vl":{"vi":[]}};')])
    r2 = sx.extract("https://v.qq.com/x/page/u4103uim003.html")
    assert r2["ok"] is False


def test_tencent_bad_json_and_bad_id(fake_http):
    fake_http([(r"vv\.video\.qq\.com/getinfo", "not json at all")])
    assert sx.extract("https://v.qq.com/x/page/u4103uim003.html")["ok"] is False
    assert sx.extract("https://v.qq.com/x/")["ok"] is False


# ----------------------------------------------------------------------
# 4. AcFun
# ----------------------------------------------------------------------
_AC_KS = {
    "adaptationSet": [{"representation": [
        {"url": "https://tx-safety-video.acfun.cn/v-360p.m3u8?pkey=1", "backupUrl": ["https://ali-safety-video.acfun.cn/v-360p.m3u8"],
         "qualityLabel": "360P", "height": 640, "width": 360},
        {"url": "https://tx-safety-video.acfun.cn/v-720p.m3u8?pkey=1", "backupUrl": ["https://ali-safety-video.acfun.cn/v-720p.m3u8"],
         "qualityLabel": "720P", "height": 1280, "width": 720},
        {"url": "https://tx-safety-video.acfun.cn/v-540p.m3u8?pkey=1", "backupUrl": [],
         "qualityLabel": "540P", "height": 960, "width": 540},
    ]}]
}
_AC_PAGE = ('<html><script>window.pageInfo = %s; window.other = 1;</script></html>' % json.dumps({
    "title": "AcFun测试视频", "user": {"name": "樱桃UP"}, "durationMillis": 61000,
    "currentVideoInfo": {"ksPlayJson": json.dumps(_AC_KS, ensure_ascii=False), "durationMillis": 61000},
}, ensure_ascii=False))


def test_acfun_native_hit_sorted(fake_http):
    fake_http([(r"www\.acfun\.cn/v/ac49083582", _AC_PAGE)])
    r = sx.extract("https://www.acfun.cn/v/ac49083582")
    assert r["ok"] is True and r["title"] == "AcFun测试视频" and r["author"] == "樱桃UP"
    assert r["duration"] == 61.0
    q = [s["quality"] for s in r["entries"][0]["streams"]]
    assert q == ["720P", "540P", "360P"]
    s = sx.best_stream(r)
    assert s["ext"] == ".m3u8" and s["referer"] == "https://www.acfun.cn/"
    assert s["backup"] == ["https://ali-safety-video.acfun.cn/v-720p.m3u8"]


def test_acfun_missing_pageinfo_or_bad_id(fake_http):
    fake_http([(r"acfun\.cn", "<html>验证码</html>")])
    assert sx.extract("https://www.acfun.cn/v/ac49083582")["ok"] is False
    assert sx.extract("https://www.acfun.cn/")["ok"] is False


# ----------------------------------------------------------------------
# 5. 好看视频（旧版结构 vs 加密页）
# ----------------------------------------------------------------------
def _hk_page(state):
    return "<html><script>window.__PRELOADED_STATE__ = %s</script></html>" % json.dumps(state, ensure_ascii=False)


def test_haokan_legacy_state_hit(fake_http):
    fake_http([(r"haokan\.baidu\.com/v", _hk_page({
        "curVideoMeta": {"title": "好看测试", "author": "好看作者", "clarity": "高清",
                         "playurl": "https://vd-test.bdstatic.com/v.mp4?token=1",
                         "clarityUrl": [{"title": "超清 720P", "url": "https://vd-test.bdstatic.com/v720.mp4"}]}}))])
    r = sx.extract("https://haokan.baidu.com/v?vid=10224499218379417706")
    assert r["ok"] is True and r["title"] == "好看测试" and r["author"] == "好看作者"
    assert sx.best_stream(r)["height"] == 720


def test_haokan_encrypted_page_falls_back_cleanly(fake_http):
    fake_http([
        (r"www\.baidu\.com", "<html>baidu</html>"),
        (r"haokan\.baidu\.com/v", _hk_page({"curVideoMeta": None, "encrptedVideoMeta": "HFcICkVSV1gE..."})),
    ])
    r = sx.extract("https://haokan.baidu.com/v?vid=10224499218379417706")
    assert r["ok"] is False and "加密" in r["error"] and "yt-dlp" in r["error"]
    assert sx.extract("https://haokan.baidu.com/")["ok"] is False


# ----------------------------------------------------------------------
# 6. 抖音直播
# ----------------------------------------------------------------------
_DY_LIVE_HTML = ('<html><script>self.__pace_f.push([1,"{\\"state\\":{\\"roomStore\\":{\\"roomInfo\\":{\\"room\\":{'
                 '\\"stream_url\\":{\\"hls_pull_url_map\\":{\\"FULL_HD1\\":\\"https://pull.douyinliving.com/live/full.m3u8?auth_key=1\\",'
                 '\\"HD1\\":\\"https://pull.douyinliving.com/live/hd.m3u8?auth_key=1\\",'
                 '\\"SD1\\":\\"https://pull.douyinliving.com/live/sd.m3u8?auth_key=1\\"},'
                 '\\"hls_pull_url\\":\\"https://pull.douyinliving.com/live/default.m3u8\\",'
                 '\\"flv_pull_url\\":{\\"FULL_HD1\\":\\"https://pull.douyinliving.com/live/full.flv\\",'
                 '\\"HD1\\":\\"https://pull.douyinliving.com/live/hd.flv\\"}},'
                 '\\"nickname\\":\\"东方甄选\\",\\"title\\":\\"直播标题\\"}}}}}"])</script></html>')


def test_douyin_live_native_hit(fake_http):
    fake_http([(r"live\.douyin\.com/80017709309", _DY_LIVE_HTML)])
    r = sx.extract_live("https://live.douyin.com/80017709309")
    assert r["ok"] is True and r["live"] is True and r["id"] == "80017709309"
    assert r["hls"][0].endswith("full.m3u8?auth_key=1") and len(r["hls"]) >= 4
    assert r["flv"][0].endswith("full.flv") and len(r["flv"]) == 2
    assert r["title"] == "东方甄选"
    assert r["headers"]["referer"] == "https://live.douyin.com/"
    sm = sx.summarize(r)
    assert "直播" in sm and "http" not in sm
    # 直播链接走视频提取要明确拒绝
    rv = sx.extract("https://live.douyin.com/80017709309")
    assert rv["ok"] is False and "直播" in rv["error"]


def test_douyin_live_offline_and_bad_html(fake_http):
    fake_http([(r"live\.douyin\.com/1", "<html>直播已结束</html>")])
    r = sx.extract_live("https://live.douyin.com/123456")
    assert r["ok"] is False and "未开播" in r["error"]
    fake_http([(r"live\.douyin\.com/2", "<html>普通页面</html>")])
    assert sx.extract_live("https://live.douyin.com/234567")["ok"] is False
    assert sx.extract_live("https://live.douyin.com/")["ok"] is False


# ----------------------------------------------------------------------
# 7. 虎牙直播
# ----------------------------------------------------------------------
_HY_JSON = {"status": 200, "data": {
    "liveStatus": "ON",
    "liveData": {"roomName": "虎牙测试间", "introduction": "虎牙测试标题", "nick": "虎牙主播"},
    "stream": {
        "hls": {"multiLine": [
            {"url": "http://al.hls.huya.com/stream.m3u8", "webPriorityRate": 10, "cdnType": "AL"},
            {"url": "http://tx.hls.huya.com/stream.m3u8", "webPriorityRate": 30, "cdnType": "TX"},
            {"url": "http://hs.hls.huya.com/stream.m3u8", "webPriorityRate": 30, "cdnType": "HS"},
        ]},
        "flv": {"multiLine": [
            {"url": "http://al.flv.huya.com/stream.flv", "webPriorityRate": 5},
            {"url": "http://tx.flv.huya.com/stream.flv", "webPriorityRate": 20},
        ]},
    }}}


def test_huya_live_native_hit_sorted(fake_http):
    fake_http([(r"mp\.huya\.com/cache\.php", _HY_JSON)])
    r = sx.extract_live("https://www.huya.com/660000")
    assert r["ok"] is True and r["title"] == "虎牙测试标题" and r["author"] == "虎牙主播"
    assert r["hls"][0] in ("http://tx.hls.huya.com/stream.m3u8", "http://hs.hls.huya.com/stream.m3u8")
    assert r["hls"][-1] == "http://al.hls.huya.com/stream.m3u8"   # 低优先级 AL 节点排最后
    assert r["flv"][0] == "http://tx.flv.huya.com/stream.flv"
    assert r["headers"]["referer"] == "https://www.huya.com/660000"


def test_huya_live_offline_and_bad(fake_http):
    off = json.loads(json.dumps(_HY_JSON))
    off["data"]["liveStatus"] = "OFF"
    fake_http([(r"profileRoom", off)])
    r = sx.extract_live("https://www.huya.com/660000")
    assert r["ok"] is False and "未开播" in r["error"]
    fake_http([(r"profileRoom", {"status": 500})])
    assert sx.extract_live("https://www.huya.com/660000")["ok"] is False
    assert sx.extract_live("https://www.huya.com/")["ok"] is False


# ----------------------------------------------------------------------
# 8. YouTube（InnerTube）
# ----------------------------------------------------------------------
_YT_OK = {"playabilityStatus": {"status": "OK"}, "videoDetails": {
    "title": "YT测试", "author": "YT作者", "lengthSeconds": "212"}, "streamingData": {"formats": [
    {"url": "https://rr1.googlevideo.com/videoplayback?itag=18", "mimeType": 'video/mp4; codecs="avc1.42001E, mp4a.40.2"',
     "qualityLabel": "360p", "height": 360, "contentLength": "1000"},
    {"url": "https://rr1.googlevideo.com/videoplayback?itag=22", "mimeType": 'video/mp4; codecs="avc1.64001F, mp4a.40.2"',
     "qualityLabel": "720p", "height": 720, "contentLength": "2000"},
    {"url": "https://rr1.googlevideo.com/videoplayback?itag=248", "mimeType": 'video/webm; codecs="vp9"',
     "qualityLabel": "1080p", "height": 1080},
]}}


def test_youtube_innertube_hit(fake_http):
    fake_http([(r"youtubei/v1/player", _YT_OK)])
    r = sx.extract("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert r["ok"] is True and r["title"] == "YT测试" and r["author"] == "YT作者" and r["duration"] == 212.0
    s = sx.best_stream(r)
    assert s["quality"] == "720p" and s["height"] == 720 and s["ext"] == ".mp4" and s["size"] == 2000
    body = _FakeHttp.calls[0][2]
    assert body["videoId"] == "dQw4w9WgXcQ" and body["context"]["client"]["clientName"] == "ANDROID"


def test_youtube_login_required_then_ios_fallback(fake_http):
    def responder(method, url, body, headers):
        if body["context"]["client"]["clientName"] == "ANDROID":
            return {"playabilityStatus": {"status": "LOGIN_REQUIRED", "reason": "Sign in to confirm you’re not a bot"}}
        return _YT_OK
    fake_http([(r"youtubei/v1/player", responder)])
    r = sx.extract("https://youtu.be/dQw4w9WgXcQ")
    assert r["ok"] is True and "IOS" in r.get("note", "")
    assert len(_FakeHttp.calls) == 2


def test_youtube_all_clients_fail_and_bad_id(fake_http):
    fake_http([(r"youtubei/v1/player", {"playabilityStatus": {"status": "ERROR", "reason": "Video unavailable"}})])
    r = sx.extract("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert r["ok"] is False and "Video unavailable" in r["error"]
    assert sx.extract("https://www.youtube.com/")["ok"] is False


# ----------------------------------------------------------------------
# 9. TikTok
# ----------------------------------------------------------------------
def test_tiktok_embed_hit(fake_http):
    html = ('<html><script>var x = {"playAddr":"https:\\/\\/cdn-test.tiktokcdn.com\\/video\\/v.mp4?k=1",'
            '"desc":"TikTok测试", "uniqueId":"tester"};</script></html>')
    fake_http([(r"tiktok\.com/embed/v2/7106594312292453675", html)])
    r = sx.extract("https://www.tiktok.com/@tester/video/7106594312292453675")
    assert r["ok"] is True and r["title"] == "TikTok测试" and r["author"] == "tester"
    assert sx.best_stream(r)["url"] == "https://cdn-test.tiktokcdn.com/video/v.mp4?k=1"


def test_tiktok_universal_data_hit(fake_http):
    data = {"__DEFAULT_SCOPE__": {"webapp.video-detail": {"itemInfo": {"itemStruct": {
        "id": "7106594312292453675", "desc": "结构化测试", "author": {"uniqueId": "u2"},
        "video": {"playAddr": "https://cdn-test.tiktokcdn.com/p.mp4", "downloadAddr": "https://cdn-test.tiktokcdn.com/d.mp4"}}}}}}
    html = '<html><script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">%s</script></html>' % json.dumps(data)
    fake_http([
        (r"embed/v2", "<html></html>"),
        (r"tiktok\.com/@_/video", html),
    ])
    r = sx.extract("https://www.tiktok.com/@x/video/7106594312292453675")
    assert r["ok"] is True and r["title"] == "结构化测试" and r["author"] == "u2"
    assert len(r["entries"][0]["streams"]) >= 2


def test_tiktok_short_link_and_failure(fake_http):
    def responder(method, url, body, headers):
        if "vm.tiktok.com" in url:
            return 200, "https://www.tiktok.com/@t/video/7106594312292453675", "<html></html>"
        return 200, url, "<html>nothing</html>"
    fake_http([(r"vm\.tiktok\.com|tiktok\.com", responder)])
    r = sx.extract("https://vm.tiktok.com/ZMabc123/")
    assert r["ok"] is False and "播放地址" in r["error"]
    assert sx.extract("https://www.tiktok.com/")["ok"] is False


# ----------------------------------------------------------------------
# 10. 微博
# ----------------------------------------------------------------------
def test_weibo_mobile_status_hit(fake_http):
    fake_http([(r"m\.weibo\.cn/statuses/show", {"data": {
        "text_raw": "微博正文", "user": {"screen_name": "微博作者"},
        "page_info": {"title": "微博视频标题", "media_info": {
            "stream_url_hd": "https://f.video.weibocdn.com/hd.mp4?token=1",
            "stream_url": "https://f.video.weibocdn.com/sd.mp4?token=1"}}}})])
    r = sx.extract("https://weibo.com/tv/show/1034:5000000000000000")
    assert r["ok"] is True and r["title"] == "微博视频标题" and r["author"] == "微博作者"
    assert sx.best_stream(r)["quality"] == "高清" and len(r["entries"][0]["streams"]) == 2


def test_weibo_tv_component_fallback(fake_http):
    page = '<html><script>var a = {"Component_Play_Playinfo":{"oid":"1034:500","title":"TV标题","author":"TV作者"}}</script></html>'
    def post_resp(method, url, body, headers):
        return {"data": {"Component_Play_Playinfo": {"urls": {
            "高清 1080P": "https://f.video.weibocdn.com/1080.mp4?a=1&b=2",
            "标清 480P": "https://f.video.weibocdn.com/480.mp4"}}}}
    fake_http([
        (r"m\.weibo\.cn", "<html></html>"),
        (r"weibo\.com/tv/api/component", post_resp),
        (r"weibo\.com/tv/show", page),
    ])
    r = sx.extract("https://weibo.com/tv/show/1034:5000000000000000")
    assert r["ok"] is True and r["title"] == "TV标题" or r["title"] == "TV作者" or r["title"].startswith("TV")
    assert sx.best_stream(r)["height"] == 1080
    assert any(c[0] == "POST" for c in _FakeHttp.calls)


def test_weibo_no_media_fails(fake_http):
    fake_http([(r"weibo", "<html></html>")])
    r = sx.extract("https://weibo.com/tv/show/1034:5000000000000000")
    assert r["ok"] is False
    assert sx.extract("https://weibo.com/")["ok"] is False


# ----------------------------------------------------------------------
# 11. 快手
# ----------------------------------------------------------------------
def test_kuaishou_apollo_state_hit(fake_http):
    state = {"VisionVideoDetailPhoto:abc": {"caption": "快手测试", "userName": "快手作者",
                                             "mainMvUrls": [{"url": "https://alimov2.a.kwimgs.com/upic/1.mp4?k=1"}]}}
    page = "<html><script>window.__APOLLO_STATE__=%s;</script></html>" % json.dumps(state)
    fake_http([(r"kuaishou\.com/short-video/3xabc123", page)])
    r = sx.extract("https://www.kuaishou.com/short-video/3xabc123")
    assert r["ok"] is True and r["title"] == "快手测试" and r["author"] == "快手作者"
    assert sx.best_stream(r)["url"].startswith("https://alimov2.a.kwimgs.com/upic/1.mp4")


def test_kuaishou_regex_fallback_and_failure(fake_http):
    page = '<html><video src="https:\\/\\/alimov2.a.kwimgs.com\\/upic\\/raw.mp4?k=2"></video></html>'
    fake_http([(r"kuaishou\.com", page)])
    r = sx.extract("https://www.kuaishou.com/short-video/3xabc123")
    assert r["ok"] is True and "raw.mp4" in sx.best_stream(r)["url"]
    fake_http([(r"kuaishou\.com", "<html>验证</html>")])
    assert sx.extract("https://www.kuaishou.com/short-video/3xabc123")["ok"] is False
    assert sx.extract("https://www.kuaishou.com/")["ok"] is False


# ----------------------------------------------------------------------
# 12. 小红书
# ----------------------------------------------------------------------
def test_xiaohongshu_video_note_hit(fake_http):
    state = {"note": {"noteDetailMap": {"66aa11bb22cc33dd44ee55ff": {"note": {
        "title": "小红书测试", "user": {"nickname": "红书作者"},
        "video": {"media": {"stream": {
            "h264": [{"masterUrl": "https://sns-video-test.xhscdn.com/720.mp4", "height": 720, "width": 1280, "size": 1000,
                      "backupUrls": ["https://sns-video-test.xhscdn.com/720-bak.mp4"]}],
            "h265": [{"masterUrl": "https://sns-video-test.xhscdn.com/1080.mp4", "height": 1080, "width": 1920, "size": 2000}],
        }}}}}}}}
    page = "<html><script>window.__INITIAL_STATE__=%s</script></html>" % json.dumps(state)
    fake_http([(r"xiaohongshu\.com/explore/66aa", page)])
    r = sx.extract("https://www.xiaohongshu.com/explore/66aa11bb22cc33dd44ee55ff?xsec_token=abc")
    assert r["ok"] is True and r["title"] == "小红书测试" and r["author"] == "红书作者"
    s = sx.best_stream(r)
    assert s["height"] == 1080 and s["codec"] == "h265"
    s720 = [x for x in r["entries"][0]["streams"] if x["height"] == 720][0]
    assert s720["backup"] == ["https://sns-video-test.xhscdn.com/720-bak.mp4"]


def test_xiaohongshu_image_note_and_bad_input(fake_http):
    state = {"note": {"noteDetailMap": {"66aa11bb22cc33dd44ee55ff": {"note": {
        "title": "图文笔记", "imageList": [{"url": "x.jpg"}]}}}}}
    fake_http([(r"xiaohongshu\.com/explore/66aa", "<html>window.__INITIAL_STATE__=%s</html>" % json.dumps(state))])
    r = sx.extract("https://www.xiaohongshu.com/explore/66aa11bb22cc33dd44ee55ff")
    assert r["ok"] is False and "图文" in r["error"]
    assert sx.extract("https://www.xiaohongshu.com/")["ok"] is False


# ----------------------------------------------------------------------
# 13. 西瓜视频
# ----------------------------------------------------------------------
def test_xigua_base64_video_list_hit(fake_http):
    u = "https://v6-test.ixigua.com/video/tos/cn/1080p/video.mp4?a=1"
    state = {"any": {"videoResource": {"normal": {"video_list": {
        "video_1": {"main_url": base64.b64encode(u.encode()).decode(), "backup_url": base64.b64encode(
            "https://v6-test.ixigua.com/backup/video.mp4".encode()).decode()},
        "video_2": {"main_url": base64.b64encode("https://v6-test.ixigua.com/video/720p/video.mp4".encode()).decode()},
    }}}, "title": "西瓜测试", "userInfo": {"name": "西瓜作者"}}}
    page = "<html><script>window._SSR_HYDRATED_DATA=%s</script></html>" % json.dumps(state, ensure_ascii=False)
    fake_http([(r"ixigua\.com", page)])
    r = sx.extract("https://www.ixigua.com/7123456789012345678")
    assert r["ok"] is True and r["title"] == "西瓜测试"
    urls = [s["url"] for s in r["entries"][0]["streams"]]
    assert any("v6-test.ixigua.com/video/tos/cn/1080p/video.mp4" in x for x in urls)
    assert all(x.startswith("http") for x in urls)


def test_xigua_failure_and_bad_id(fake_http):
    fake_http([(r"ixigua\.com", "<html>空壳</html>")])
    assert sx.extract("https://www.ixigua.com/7123456789012345678")["ok"] is False
    assert sx.extract("https://www.ixigua.com/")["ok"] is False


# ----------------------------------------------------------------------
# 14. 工具函数
# ----------------------------------------------------------------------
def test_json_after_marker_handles_escapes_and_undefined():
    text = 'xx var s = {"a":"}","b":{"c":[1,2]},"d":undefined, "e":"中文"}; yy'
    j = sx.json_after_marker(text, "var s =")
    assert j["a"] == "}" and j["b"]["c"] == [1, 2] and j["d"] is None and j["e"] == "中文"
    assert sx.json_after_marker("nothing", "var s =") is None
    assert sx._json_block_at('{"a": "unterminated', 0) == ""


def test_mk_stream_sort_and_header_args():
    a = sx._mk_stream("http://x.com/v.mp4", quality="480p", height=0, ext="")
    b = sx._mk_stream("https://x.com/v.m3u8?t=1", quality="", ext="", referer="https://r/")
    c = sx._mk_stream("javascript:alert(1)")
    assert a["height"] == 480 and a["ext"] == ".mp4"
    assert b["ext"] == ".m3u8"
    assert c is None
    st = sx._sort_streams([a, b, a])
    assert st[0]["url"].endswith(".mp4")       # 有清晰度(480)的排在无清晰度的前面
    assert ".m3u8" in st[1]["url"] and len(st) == 2
    # 头参数
    args = sx.ytdlp_header_args({"referer": "https://v.qq.com/", "origin": "https://v.qq.com",
                                 "user_agent": "UA-1", "headers": {"X-Test": "1", "Bad Key": "x",
                                                                   "X-Newline": "a\r\nb", "Cookie": "secret"}})
    assert "--referer" in args and "--user-agent" in args and "--add-header" in args
    assert "Origin:https://v.qq.com" in args
    joined = " ".join(args)
    assert "X-Test:1" in joined and "Bad Key" not in joined and "Cookie" not in joined
    assert "\r" not in joined and "\n" not in joined
    assert sx.ytdlp_header_args({"referer": ""}) == []


def test_summarize_never_leaks_signed_urls():
    r = sx._ok("bilibili", title="标题", author="作者", vid="BV1",
               streams=[{"url": "https://cdn.example/v.mp4?auth_key=SUPERSECRET", "quality": "720P", "height": 720}])
    sm = sx.summarize(r)
    assert "标题" in sm and "720P" in sm and "SUPERSECRET" not in sm and "http" not in sm
    assert sx.summarize({"ok": False, "error": "原因"}) == "原生适配未命中：原因"
    assert sx.summarize({"ok": True, "entries": [{"streams": []}]}) == "原生适配未返回可用流"


# ----------------------------------------------------------------------
# 15. app_core.run_link_download 集成（命中 / 失败回退 / 开关关闭）
# ----------------------------------------------------------------------
def _cfg(tmp_path, **kw):
    c = dict(core.DEFAULT_CONFIG)
    c.update(link_dir=str(tmp_path / "out"), language="zh")
    c.update(kw)
    return c


class _FakeProc:
    def __init__(self, lines, rc=0):
        self.stdout = iter(lines)
        self.pid = 999999
        self._rc = rc

    def wait(self, timeout=None):
        return self._rc


def test_run_link_download_uses_native_stream_and_headers(monkeypatch, tmp_path, fake_http):
    hist = str(tmp_path / "history.jsonl")
    monkeypatch.setattr(core, "HISTORY_FILE", hist)
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "测试视频_BV1GJ411x7h7.mp4"
    fp.write_bytes(b"\x00" * 64)
    captured = []

    def spawn(args, **kw):
        captured.append(list(args))
        return _FakeProc(["FILE:%s\n" % fp, "[download] 100.0%%\n"], 0)

    fake_http([
        (r"finger/spi", _BILI_SPI),
        (r"web-interface/view", _BILI_VIEW),
        (r"player/playurl", _BILI_PLAY),
    ])
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "_spawn_process", spawn)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    lines = []
    ok, msg, path = core.run_link_download("https://www.bilibili.com/video/BV1GJ411x7h7", _cfg(tmp_path), on_line=lines.append)
    assert ok is True and path == str(fp)
    args = captured[0]
    assert args[-1].startswith("https://upos-test.bilivideo.com/v/abc.mp4")
    assert "--referer" in args and "https://www.bilibili.com/" in args
    assert "Origin:https://www.bilibili.com" in args
    assert any("原生适配" in x for x in lines)
    # 原生直链地址带签名参数，不出现在提示文字里
    assert not any("deadline" in x for x in lines)


def test_run_link_download_native_failure_falls_back_to_original_url(monkeypatch, tmp_path, fake_http):
    hist = str(tmp_path / "history.jsonl")
    monkeypatch.setattr(core, "HISTORY_FILE", hist)
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "fallback.mp4"
    fp.write_bytes(b"\x00" * 64)
    captured = []

    def spawn(args, **kw):
        captured.append(list(args))
        if len(captured) == 1:
            return _FakeProc(["[download] ERROR: native stream failed\n"], 1)
        return _FakeProc(["FILE:%s\n" % fp], 0)

    fake_http([
        (r"finger/spi", _BILI_SPI),
        (r"web-interface/view", _BILI_VIEW),
        (r"player/playurl", _BILI_PLAY),
    ])
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "_spawn_process", spawn)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    lines = []
    ok, msg, path = core.run_link_download("https://www.bilibili.com/video/BV1GJ411x7h7", _cfg(tmp_path), on_line=lines.append)
    assert ok is True and path == str(fp) and len(captured) == 2
    assert captured[0][-1].startswith("https://upos-test.bilivideo.com/")
    assert captured[1][-1] == "https://www.bilibili.com/video/BV1GJ411x7h7"
    assert any("回退" in x for x in lines)


def test_run_link_download_native_switch_off_skips_extractor(monkeypatch, tmp_path, fake_http):
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "yt.mp4"
    fp.write_bytes(b"\x00" * 64)
    fake_http([])
    called = {"n": 0}
    monkeypatch.setattr(sx, "extract", lambda *a, **k: called.__setitem__("n", called["n"] + 1))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: _FakeProc(["FILE:%s\n" % fp], 0))
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    cfg = _cfg(tmp_path, feature_flags={"native_site_adapters": False})
    ok, msg, path = core.run_link_download("https://www.bilibili.com/video/BV1GJ411x7h7", cfg)
    assert ok is True and called["n"] == 0


def test_run_link_download_native_miss_falls_back_silently_for_unsupported_site(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "v.mp4"
    fp.write_bytes(b"\x00" * 64)
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: _FakeProc(["FILE:%s\n" % fp], 0))
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    lines = []
    ok, msg, path = core.run_link_download("https://example.invalid/video/123", _cfg(tmp_path), on_line=lines.append)
    assert ok is True and not any("原生适配" in x for x in lines)


# ----------------------------------------------------------------------
# 16. browser_worker 集成：页面任务原生提取 / 直播原生提取 / 开关
# ----------------------------------------------------------------------
def _worker_job(url, site="哔哩哔哩", **kw):
    j = {"key": "k1", "kind": "page", "url": url, "site": site, "title": "页面标题",
         "headers": {"referer": "https://www.bilibili.com/", "user_agent": "UA-PAGE"}, "ts": 1}
    j.update(kw)
    return j


def test_worker_page_job_uses_native_adapter_and_out_base(monkeypatch, tmp_path, fake_http):
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "测试视频标题_腾讯测试_TX1.mp4"
    fp.write_bytes(b"\x00" * 64)
    captured = {}

    def fake_run_ytdlp(url, **kw):
        captured["url"] = url
        captured["kw"] = kw
        return str(fp), ""

    fake_http([
        (r"node\.video\.qq\.com", {"c": {"video_ids": ["u4103uim003"]}}),
        (r"vv\.video\.qq\.com/getinfo", _TENCENT_GETINFO),
    ])
    monkeypatch.setattr(bw, "OUT", str(out))
    monkeypatch.setattr(bw, "_FLAGS_TLS", bw.threading.local())
    monkeypatch.setattr(bw, "_flag", lambda name: True)
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_run_ytdlp", fake_run_ytdlp)
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda u: False)
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_repair_file", lambda p, *a: os.path.isfile(p))
    res = bw._run_page_job(_worker_job("https://v.qq.com/x/cover/mzc002000tqsinr.html", site="腾讯视频"))
    assert res == (str(fp), "")
    assert captured["url"].startswith("https://apd-test.v.smtcdns.com/u4103uim003.mp4?vkey=")
    kw = captured["kw"]
    assert kw.get("site_id") == "tencent"
    assert kw.get("out_base") and "百分号" not in kw["out_base"]
    assert "腾讯测试标题" in kw["out_base"] and "u4103uim003" in kw["out_base"]
    assert kw.get("referer") == "https://v.qq.com/" and kw.get("user_agent") == "UA-PAGE"
    assert "--referer" in kw.get("stream_headers") and "--add-header" in kw.get("stream_headers")


def test_worker_page_job_falls_back_to_original_on_native_download_failure(monkeypatch, tmp_path, fake_http):
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "orig.mp4"
    fp.write_bytes(b"\x00" * 64)
    urls = []

    def fake_run_ytdlp(url, **kw):
        urls.append(url)
        if len(urls) == 1:
            return None, "原生直链下载失败"
        return str(fp), ""

    fake_http([(r"vv\.video\.qq\.com/getinfo", _TENCENT_GETINFO)])
    monkeypatch.setattr(bw, "OUT", str(out))
    monkeypatch.setattr(bw, "_flag", lambda name: True)
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_run_ytdlp", fake_run_ytdlp)
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda u: False)
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_repair_file", lambda p, *a: os.path.isfile(p))
    orig = "https://v.qq.com/x/page/u4103uim003.html"
    res = bw._run_page_job(_worker_job(orig, site="腾讯视频"))
    assert res == (str(fp), "") and len(urls) == 2
    assert urls[0].startswith("https://apd-test.v.smtcdns.com/") and urls[1] == orig


def test_worker_page_job_switch_off_skips_native(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "o.mp4"
    fp.write_bytes(b"\x00" * 64)
    called = {"n": 0}
    monkeypatch.setattr(bw, "OUT", str(out))
    monkeypatch.setattr(bw, "_flag", lambda name: False)
    monkeypatch.setattr(bw, "_run_ytdlp", lambda url, **kw: (called.__setitem__("n", called["n"] + 1) or str(fp), ""))
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda u: False)
    monkeypatch.setattr(bw, "_repair_file", lambda p, *a: True)
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    # 原生适配器若被调用会抛异常被日志吞掉；这里直接断言 extract 未被调用
    monkeypatch.setattr(sx, "extract", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not call")))
    res = bw._run_page_job(_worker_job("https://www.acfun.cn/v/ac49083582", site="AcFun"))
    assert res[0] == str(fp) and called["n"] == 1


def test_worker_native_live_info_douyin_and_huya(monkeypatch, fake_http):
    fake_http([
        (r"live\.douyin\.com/80017709309", _DY_LIVE_HTML),
        (r"mp\.huya\.com/cache\.php", _HY_JSON),
    ])
    monkeypatch.setattr(bw, "_flag", lambda name: True)
    monkeypatch.setattr(bw, "_SAFE_MODE", False)
    monkeypatch.setattr(bw, "_sanitize_active", lambda: False)
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_log", lambda *a, **k: None)
    # 抖音直播
    info = bw._native_live_info({"key": "k", "kind": "page", "url": "https://live.douyin.com/80017709309",
                                 "site": "抖音", "headers": {"referer": "https://live.douyin.com/"}})
    assert info and info["urls"][0].endswith("full.m3u8?auth_key=1")
    assert len(info["alternates"]) == 5 and info["headers"]["referer"] == "https://live.douyin.com/"
    assert info["title"] == "东方甄选"
    # 虎牙直播：AL 节点 403 排最后进入备选，TX/HS 优先
    info2 = bw._native_live_info({"key": "k2", "kind": "page", "url": "https://www.huya.com/660000",
                                  "site": "虎牙视频", "headers": {}})
    assert info2 and info2["urls"][0].startswith("http://tx.hls.huya.com") or info2["urls"][0].startswith("http://hs.hls.huya.com")
    assert "http://al.hls.huya.com/stream.m3u8" not in info2["urls"]
    assert info2["headers"]["referer"] == "https://www.huya.com/660000"
    # 非直播页面 → None
    assert bw._native_live_info({"key": "k3", "kind": "page", "url": "https://www.bilibili.com/video/BV1GJ411x7h7"}) is None


def test_worker_native_live_conservative_and_off(monkeypatch, fake_http):
    fake_http([(r"mp\.huya\.com/cache\.php", _HY_JSON)])
    monkeypatch.setattr(bw, "_flag", lambda name: True)
    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    monkeypatch.setattr(bw, "_sanitize_active", lambda: False)
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_log", lambda *a, **k: None)
    info = bw._native_live_info({"key": "k", "kind": "page", "url": "https://www.huya.com/660000"})
    assert info and len(info["alternates"]) == 1     # 安全模式最多 1 个备选
    monkeypatch.setattr(bw, "_flag", lambda name: False)
    assert bw._native_live_info({"key": "k", "kind": "page", "url": "https://www.huya.com/660000"}) is None


def test_worker_classify_live_job_prefers_native_then_ytdlp(monkeypatch):
    calls = {"native": 0, "ytdlp": 0}

    def nat(job):
        calls["native"] += 1
        return {"urls": ["https://cdn.example/live.m3u8"], "headers": {"referer": "https://live.douyin.com/"},
                "alternates": [], "stream_cookie_explicit": False, "title": "T"}

    def yt(job):
        calls["ytdlp"] += 1
        return None

    monkeypatch.setattr(bw, "_native_live_info", nat)
    monkeypatch.setattr(bw, "_ytdlp_live_info", yt)
    monkeypatch.setattr(bw, "_page_live_candidate", lambda job: True)
    out = bw._classify_live_job({"kind": "page", "url": "https://live.douyin.com/80017709309"})
    assert out and out["type"] == "page" and out["live_kind"] == "page"
    assert out["urls"] == ["https://cdn.example/live.m3u8"]
    assert calls == {"native": 1, "ytdlp": 0}


def test_worker_run_ytdlp_build_args_suppresses_duplicate_headers(monkeypatch, tmp_path):
    """_run_ytdlp 收到 stream_headers 时不再重复追加 --referer/--user-agent，避免后写的默认值覆盖提取器给的值。"""
    out = tmp_path / "out"
    out.mkdir()
    captured = {}

    def fake_once(args, out_dir, site="", title_hint="", progress_key=""):
        captured["args"] = list(args)
        fp = str(out / "x.mp4")
        with open(fp, "wb") as f:
            f.write(b"\x00" * (40 * 1024))
        return 0, fp, False, []

    monkeypatch.setattr(bw, "OUT", str(out))
    monkeypatch.setattr(bw, "_ytdlp_path", lambda: "/usr/bin/true")
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    monkeypatch.setattr(bw, "_write_cookie_jar", lambda: "")
    monkeypatch.setattr(bw, "_sanitize_active", lambda: False)
    monkeypatch.setattr(bw, "_flag", lambda name: True)
    monkeypatch.setattr(bw, "_proxy_for_request", lambda u: "")
    monkeypatch.setattr(bw, "_site_adapter_for", lambda **k: {"referer": "https://adapter-default.example/"})
    monkeypatch.setattr(bw, "_extra_ytdlp_args", lambda ffmpeg=None: [])
    monkeypatch.setattr(bw, "_run_ytdlp_once", fake_once)
    monkeypatch.setattr(bw, "_youtube_fallback_arg_sets", lambda u: [])
    monkeypatch.setattr(bw, "_cleanup_partial_files", lambda *a, **k: None)
    fp, err = bw._run_ytdlp("https://cdn.example/v.mp4", title_hint="t", site="测试", referer="https://page-ref/",
                             user_agent="UA-PAGE", stream_headers=["--referer", "https://stream-ref/",
                                                                    "--add-header", "Origin:https://stream-origin/"],
                             out_base="我的%视频_123")
    assert fp and not err
    args = captured["args"]
    refs = [args[i + 1] for i, a in enumerate(args) if a == "--referer"]
    assert refs == ["https://stream-ref/"]
    assert "Origin:https://stream-origin/" in args
    oi = args.index("-o")
    assert args[oi + 1] == "我的%%视频_123.%(ext)s"
    assert args[-1] == "https://cdn.example/v.mp4"

# ----------------------------------------------------------------------
# 17. 补充回归：b23 短链 / 直播多 stream_url / 百分号只转义一次
# ----------------------------------------------------------------------
def test_bilibili_b23_short_link_follows_redirect(fake_http):
    fake_http([
        (r"b23\.tv/abc", (200, "https://www.bilibili.com/video/BV1GJ411x7h7?p=1", "<html></html>")),
        (r"finger/spi", _BILI_SPI),
        (r"web-interface/view", _BILI_VIEW),
        (r"player/playurl", _BILI_PLAY),
    ])
    assert sx.detect_site("https://b23.tv/abc") == "bilibili"
    r = sx.extract("https://b23.tv/abc")
    assert r["ok"] is True and r["id"] == "BV1GJ411x7h7" and sx.best_stream(r)["quality"] == "720P"


def test_bilibili_b23_redirect_without_id_fails_cleanly(fake_http):
    fake_http([(r"b23\.tv/xyz", (200, "https://m.bilibili.com/", "<html></html>"))])
    r = sx.extract("https://b23.tv/xyz")
    assert r["ok"] is False and "B 站视频 ID" in r["error"]


def test_douyin_live_skips_null_stream_url_occurrence(fake_http):
    html = ('<html><script>x = {"stream_url":null,"other":1,"stream_url":{"hls_pull_url_map":'
            '{"HD1":"https://pull.douyinliving.com/live/hd.m3u8?auth_key=9"},'
            '"flv_pull_url":{"HD1":"https://pull.douyinliving.com/live/hd.flv"}},'
            '"nickname":"第二处主播"}</script></html>')
    fake_http([(r"live\.douyin\.com/123456", html)])
    r = sx.extract_live("https://live.douyin.com/123456")
    assert r["ok"] is True
    assert r["hls"][0] == "https://pull.douyinliving.com/live/hd.m3u8?auth_key=9"
    assert r["title"] == "第二处主播"


def test_worker_page_job_out_base_percent_escaped_only_once_in_ytdlp(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "x.mp4"
    fp.write_bytes(b"\x00" * 64)
    seen = {}
    fake_res = sx._ok("tencent", title="100%测试标题", author="作者", vid="TX1",
                      streams=[{"url": "https://cdn-test.example/v.mp4", "quality": "720P", "height": 720,
                                "ext": ".mp4", "referer": "https://v.qq.com/", "origin": "https://v.qq.com",
                                "headers": {}}])
    monkeypatch.setattr(bw, "OUT", str(out))
    monkeypatch.setattr(bw, "_flag", lambda name: True)
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda u: False)
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_repair_file", lambda p, *a: True)
    monkeypatch.setattr(sx, "detect_site", lambda u: "tencent")
    monkeypatch.setattr(sx, "extract", lambda *a, **k: fake_res)
    monkeypatch.setattr(bw, "_run_ytdlp", lambda url, **kw: (seen.update(kw) or str(fp), ""))
    res = bw._run_page_job(_worker_job("https://v.qq.com/x/page/abc.html", site="腾讯视频"))
    assert res[0] == str(fp)
    # 100% 只在这里保持单份 %，由 _run_ytdlp 的 out_base 统一转义一次，最终文件名才是 100%测试标题_TX1.mp4
    assert seen["out_base"] == "100%测试标题_TX1"
