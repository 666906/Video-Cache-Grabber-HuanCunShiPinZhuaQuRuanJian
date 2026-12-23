# -*- coding: utf-8 -*-
"""v4.2.0 上游引擎选型 + 原生移植（抖音/抖音直播/快手/好看/虎牙直播）回归测试。

覆盖：
  · 站点引擎选型表：yt-dlp 完整提取器 vs 原生移植；yt-dlp 站点不再被原生简化版抢先/降级
  · DTDA 移植：ABogus / x-secsdk-web-signature / 访客令牌 / 直播 web-enter 接口 /
    视频详情接口（仅 Cookie 带 UIFID 时才请求）/ SDK stream_data 原画流解析
  · 抖音分享页 cookie 优先详情接口、失败/无 UIFID 回退
  · 好看（lux 方案 + __PRELOADED_STATE__）、快手（lux Cookie 引导 + photoUrl）、
    虎牙直播（DLR profileRoom）夹具测试
  · app_core：链接下载注入浏览器 Cookie 临时 jar（按关联域过滤、并发安全、用完即删）、
    yt-dlp 站点不走原生、原生站点带 Cookie 提取、失败回退原链接、开关关闭
  · browser_worker：页面任务只对原生站点调用原生提取器、抖音传 Cookie、直播原生优先

抖音 API 夹具来自上游 Evil0ctal/Douyin_TikTok_Download_API（Apache-2.0）的合成测试数据
（tests/fixtures/douyin/*.json，域名均为 *.example-cdn.invalid）。
"""
import json
import os
import re
import time

import pytest

import app_core as core
import browser_worker as bw
import douyin_share as ds
import douyin_web as dw
import site_extractors as sx
import site_registry as sr

_FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "douyin")


def _fixture(name):
    with open(os.path.join(_FIX, name), "r", encoding="utf-8") as f:
        return json.load(f)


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
# 1. 引擎选型 / 注册表 / 开关 / 检测
# ----------------------------------------------------------------------
def test_native_site_adapters_flag_default_on_and_in_gui():
    assert core.DEFAULT_FEATURE_FLAGS["native_site_adapters"] is True
    assert core.feature_on({}, "native_site_adapters") is True
    assert core.feature_on({"feature_flags": {"native_site_adapters": False}}, "native_site_adapters") is False
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "douyin_helper.py"),
               encoding="utf-8").read()
    assert any(row[0] == "native_site_adapters" for row in core.FEATURE_FLAG_HELP)
    assert "core.FEATURE_FLAG_HELP" in src


def test_engine_selection_map_and_native_lists():
    expected_video = {
        "bilibili": "yt-dlp", "tencent": "yt-dlp", "acfun": "yt-dlp", "youtube": "yt-dlp",
        "tiktok": "yt-dlp", "weibo": "yt-dlp", "xiaohongshu": "yt-dlp", "xigua": "yt-dlp",
        "huya": "yt-dlp", "douyin": "native", "kuaishou": "native", "haokan": "native",
    }
    for sid, eng in expected_video.items():
        assert sx.engine_for(sid, "video") == eng, sid
        assert sx.uses_native(sid, "video") is (eng == "native"), sid
    assert set(sx.native_video_ids()) == {"douyin", "haokan", "kuaishou", "kwai", "ok", "threads", "triller"}
    assert {"douyin", "huya", "langlive", "shopee_live"}.issubset(set(sx.native_live_ids()))
    assert sx.engine_for("douyin", "live") == "native" and sx.engine_for("huya", "live") == "native"
    assert sx.engine_for("bilibili", "live") == "yt-dlp"
    for sid in expected_video:
        assert sx.has_extractor(sid) is True
        assert sid in sx.supported_ids()
    assert sx.has_live_extractor("douyin") and sx.has_live_extractor("huya")
    assert sx.has_live_extractor("bilibili")
    info = {x["site_id"]: x for x in sx.adapter_info()}
    assert info["bilibili"]["engine"] == "yt-dlp" and info["bilibili"]["video"] is True
    assert info["huya"]["engine"] == "yt-dlp" and info["huya"]["live_engine"] == "native"
    assert info["douyin"]["engine"] == "native" and info["douyin"]["live_engine"] == "native"
    for item in info.values():
        assert item.get("zh") and item.get("source") and item.get("desc")
    sites = {s["id"]: s for s in sr.all_sites()}
    assert sites["bilibili"].get("native", {}).get("verified") == "live"
    assert sites["huya"].get("native", {}).get("live") is True
    assert sr.has_native_extractor("acfun") is True and sr.has_native_extractor("iqiyi") is True
    assert sr.has_native_extractor("sohu") is False
    assert core.APP_VERSION == "5.2.7"


def test_ytdlp_sites_never_run_native_extractor(monkeypatch):
    called = {"n": 0}

    def boom(*a, **k):
        called["n"] += 1
        raise AssertionError("yt-dlp sites must not enter native extractor")

    for name in ("_make_ctx", "_Http"):
        monkeypatch.setattr(sx, name, boom)
    for sid, url in (("bilibili", "https://www.bilibili.com/video/BV1GJ411x7h7"),
                     ("tencent", "https://v.qq.com/x/page/u4103uim003.html"),
                     ("acfun", "https://www.acfun.cn/v/ac49083582"),
                     ("youtube", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
                     ("tiktok", "https://www.tiktok.com/@a/video/7300000000000000001"),
                     ("weibo", "https://weibo.com/tv/show/1034:4900000000000000"),
                     ("xiaohongshu", "https://www.xiaohongshu.com/explore/66aa11bb22cc33dd44ee55ff"),
                     ("xigua", "https://www.ixigua.com/7300000000000000001")):
        r = sx.extract(url, site_id=sid)
        assert r["ok"] is False and r.get("engine") == "yt-dlp", sid
        assert "yt-dlp" in r["error"], sid
        # 明确按 site_id 调用也不会走原生
        r2 = sx.extract(url, site_id=sid)
        assert r2.get("engine") == "yt-dlp"
    assert called["n"] == 0
    # 虎牙视频（非直播）也是 yt-dlp
    r = sx.extract("https://v.huya.com/play/123456.html", site_id="huya")
    assert r["ok"] is False and r.get("engine") == "yt-dlp"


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


def test_unknown_or_bad_input_never_raises():
    for bad in ("", "not a url", "ftp://x/y", None, 123):
        r = sx.extract(bad)
        assert isinstance(r, dict) and r.get("ok") is False
    r = sx.extract_live(None)
    assert r.get("ok") is False
    assert sx.extract_live("https://www.bilibili.com/video/BV1GJ411x7h7")["ok"] is False
    assert sx.best_stream(None) is None and sx.best_stream({"entries": []}) is None
    assert sx.ytdlp_header_args(None) == []
    assert sx.summarize(None) == ""


def test_http_exceptions_are_swallowed(monkeypatch):
    def _boom(url, ctx):
        raise RuntimeError("boom")
    monkeypatch.setitem(sx._VIDEO_HANDLERS, "haokan", _boom)
    r = sx.extract("https://haokan.baidu.com/v?vid=10224499218379417706", site_id="haokan")
    assert r["ok"] is False and "异常" in r["error"]
    monkeypatch.setitem(sx._LIVE_HANDLERS, "huya", _boom)
    r2 = sx.extract_live("https://www.huya.com/660000", site_id="huya")
    assert r2["ok"] is False and "异常" in r2["error"]


def test_video_extract_rejects_live_link_after_live_hit(monkeypatch):
    monkeypatch.setitem(sx._LIVE_HANDLERS, "douyin", lambda url, ctx: {
        "ok": True, "live": True, "id": "80017709309",
        "hls": ["https://pull.example/live.m3u8"], "flv": []})
    rv = sx.extract("https://live.douyin.com/80017709309")
    assert rv["ok"] is False and "直播" in rv["error"]


# ----------------------------------------------------------------------
# 2. DTDA 移植：令牌 / 签名 / 直播 / 视频详情
# ----------------------------------------------------------------------
def test_tokens_and_uifid_detection():
    tok = dw.gen_false_ms_token()
    assert len(tok) == 128 and tok.endswith("==")
    assert all(c.isalnum() or c in "+-" for c in tok[:-2])
    short = dw.gen_false_ms_token(10)
    assert len(short) == 12 and short.endswith("==") and all(c.isalnum() or c in "+-" for c in short[:-2])
    fp = dw.gen_verify_fp()
    assert fp.startswith("verify_") and len(fp.split("_", 2)[2]) == 36
    tail = fp.split("_", 2)[2]
    assert [i for i, c in enumerate(tail) if c == "_"] == [8, 13, 18, 23]
    assert tail[14] == "4"
    assert tail[19].lower() in "89ab"
    assert len({dw.gen_verify_fp() for _ in range(5)}) == 5
    assert dw.cookie_has_uifid("UIFID=abc; x=1") is True
    assert dw.cookie_has_uifid("uifid_temp=z") is True
    assert dw.cookie_has_uifid("ttwid=1; s_v_web_id=x") is False
    assert dw.cookie_has_uifid("") is False and dw.cookie_has_uifid(None) is False


def test_signed_query_adds_abogus_and_websign_only_with_uifid():
    q1, h1 = dw._signed_query({"aweme_id": "123", "msToken": "abc"}, dw._DESKTOP_UA, {})
    assert "a_bogus=" in q1 and "x-secsdk-web-signature" not in q1 and h1 == {}
    cookies = {"UIFID": "UIFID-VAL", "s_v_web_id": "verify_abc_def"}
    q2, h2 = dw._signed_query({"aweme_id": "123"}, dw._DESKTOP_UA, cookies)
    assert "a_bogus=" in q2 and "x-secsdk-web-signature=" in q2
    assert "uifid=UIFID-VAL" in q2 and "verifyFp=verify_abc_def" in q2 and "fp=verify_abc_def" in q2
    assert h2.get("x-secsdk-web-signature") and h2.get("uifid") == "UIFID-VAL"
    sig = re.search(r"x-secsdk-web-signature=([0-9a-f]{32})", q2).group(1)
    assert h2["x-secsdk-web-signature"] == sig


def test_live_stream_lists_sdk_and_maps_sorted_dedup():
    assert dw._rank_of_quality("FULL_HD1") == 2 and dw._rank_of_quality("full_hd") == 2
    assert dw._rank_of_quality("HD1") == 3 and dw._rank_of_quality("sd") == 5
    sdk = {"data": {
        "sd": {"main": {"hls": "https://pull.example/sd.m3u8", "flv": "https://pull.example/sd.flv"}},
        "origin": {"main": {"hls": "https://pull.example/origin.m3u8", "flv": "https://pull.example/origin.flv"},
                   "backup": {"hls": "https://bak.example/origin2.m3u8"}},
        "hd": {"main": {"hls": "https://pull.example/sd.m3u8"}},
        "ld": {"main": {"hls": "not-a-url"}},
    }}
    su = {
        "live_core_sdk_data": {"pull_data": {"stream_data": json.dumps(sdk)}},
        "hls_pull_url_map": {"FULL_HD1": "https://pull.example/full.m3u8",
                             "HD1": "https://pull.example/origin.m3u8"},
        "flv_pull_url": {"HD1": "https://pull.example/origin.flv"},
        "hls_pull_url": "https://pull.example/default.m3u8",
        "pull_datas": {"origin": "https://pull.example/extra.flv"},
    }
    hls, flv = dw.live_stream_lists(su)
    assert hls[0] == "https://pull.example/origin.m3u8"           # 原画第一，且与 map 里的同地址去重
    assert "https://bak.example/origin2.m3u8" in hls
    assert len(hls) == len(set(hls)) and "not-a-url" not in hls
    # 清晰度顺序：原画(0) < FULL_HD1(2) < HD1(3) < 默认(6)
    assert hls.index("https://pull.example/origin.m3u8") < hls.index("https://pull.example/full.m3u8")
    assert hls.index("https://pull.example/full.m3u8") < hls.index("https://pull.example/sd.m3u8")
    assert hls.index("https://pull.example/sd.m3u8") < hls.index("https://pull.example/default.m3u8")
    assert flv[0] == "https://pull.example/origin.flv"
    assert "https://pull.example/extra.flv" in flv
    assert flv.index("https://pull.example/origin.flv") < flv.index("https://pull.example/sd.flv")
    assert dw.live_stream_lists(None) == ([], [])
    assert dw.live_stream_lists({"live_core_sdk_data": {"pull_data": {"stream_data": "{bad json"}}}) == ([], [])


class _FakeDySession:
    """模拟 douyin_web._Session：记录请求，按队列返回 (status, raw_bytes)。"""
    script = []
    instances = []

    def __init__(self, cookie="", proxy="", timeout=10.0):
        self.incoming = dw._parse_cookie_header(cookie)
        self.cookies = {}
        self.requests = []
        self.timeout = float(timeout or 10.0)
        _FakeDySession.instances.append(self)

    def cookie_map(self, extra=None):
        out = {k: v for k, v in self.incoming.items() if v}
        out.update(self.cookies)
        for k, v in (extra or {}).items():
            if v:
                out[k] = v
        return out

    def request(self, method, url, headers=None, data=None, timeout=None, max_bytes=3_000_000):
        self.requests.append({"method": method, "url": url, "headers": dict(headers or {}), "data": data})
        if method == "POST" and "ttwid" in url:
            self.cookies["ttwid"] = "TTWID-TEST"
            return 200, b""
        if _FakeDySession.script:
            return _FakeDySession.script.pop(0)
        return 200, b"{}"


@pytest.fixture
def fake_dy_session(monkeypatch):
    _FakeDySession.script = []
    _FakeDySession.instances = []
    monkeypatch.setattr(dw, "_Session", _FakeDySession)
    return _FakeDySession


def test_extract_live_fixture_via_signed_api(fake_dy_session):
    fixture = _fixture("live_room_on.json")
    fake_dy_session.script = [(200, json.dumps(fixture, ensure_ascii=False).encode("utf-8"))]
    logs = []
    r = dw.extract_live("80017709309", log=logs.append)
    assert r["ok"] is True and r["live"] is True and r["id"] == "80017709309"
    assert r["title"] == "Synthetic live title" and r["engine"] == "douyin_web_abogus"
    assert r["hls"] and r["hls"][0] == "https://pull-hls-q11.example-cdn.invalid/third/stream-synthetic_uhd.m3u8?expire=0"
    assert len(r["hls"]) >= 2 and len(r["hls"]) == len(set(r["hls"]))
    assert r["flv"] and r["flv"][0].startswith("https://pull-flv-q11.example-cdn.invalid/") and ".flv?" in r["flv"][0]
    assert r["headers"]["referer"] == "https://live.douyin.com/"
    sess = fake_dy_session.instances[0]
    methods = [(q["method"], q["url"]) for q in sess.requests]
    assert methods[0][0] == "POST" and "ttwid" in methods[0][1]
    get_req = [q for q in sess.requests if q["method"] == "GET"][0]
    assert "live.douyin.com/webcast/room/web/enter/" in get_req["url"]
    assert "a_bogus=" in get_req["url"] and "web_rid=80017709309" in get_req["url"]
    assert "msToken=" in get_req["url"]
    hdr_ck = get_req["headers"].get("Cookie", "")
    assert "ttwid=TTWID-TEST" in hdr_ck and "s_v_web_id=verify_" in hdr_ck and "msToken=" in hdr_ck
    sm = sx.summarize(r)
    assert "直播" in sm and "http" not in sm
    assert any("抖音直播接口命中" in x for x in logs)


def test_real_session_cookie_priority_and_fresh_ms_token(monkeypatch):
    sess = dw._Session(cookie="ttwid=OLD; UIFID=U1; msToken=STALE; s_v_web_id=verify_keep")
    # 服务端本次 Set-Cookie 必须压过浏览器旧快照；extra 显式刷新优先级最高
    from http.cookiejar import Cookie
    c = Cookie(0, "ttwid", "NEW", None, False, ".douyin.com", True, True, "/", True, True,
               None, True, None, None, {})
    sess.jar.set_cookie(c)
    m = sess.cookie_map({"msToken": "FRESH"})
    assert m["ttwid"] == "NEW" and m["UIFID"] == "U1"
    assert m["s_v_web_id"] == "verify_keep" and m["msToken"] == "FRESH"
    # 用假会话再验证两个接口都会把新鲜 msToken 同时放进查询串与 Cookie 头
    captured = {}
    class S:
        def __init__(self, cookie="", proxy="", timeout=10.0):
            self.timeout = float(timeout or 10.0)
            self.incoming = dw._parse_cookie_header(cookie)
            self.cookies = {"ttwid": "T"}
        def cookie_map(self, extra=None):
            out = dict(self.incoming); out.update(self.cookies); out.update(extra or {}); return out
        def request(self, method, url, headers=None, data=None, timeout=None, max_bytes=0):
            captured["url"] = url; captured["headers"] = dict(headers or {})
            if "ttwid" in url:
                self.cookies["ttwid"] = "T2"; return 200, b""
            return 200, b'{"status_code":0,"aweme_detail":{"aweme_id":"7121925069625937165","desc":"x","video":{"play_addr":{"url_list":["https://v.example/a.mp4"],"width":720,"height":1280,"data_size":1}}}}'
    monkeypatch.setattr(dw, "_Session", S)
    res = dw.extract_video_item("7121925069625937165", cookie="UIFID=U1; msToken=STALE; s_v_web_id=verify_x")
    assert res["ok"] is True
    import urllib.parse as _up
    q = _up.parse_qs(_up.urlsplit(captured["url"]).query)
    fresh = q.get("msToken", [""])[0]
    assert fresh and fresh != "STALE" and len(fresh) == 128
    assert ("msToken=" + fresh) in captured["headers"].get("Cookie", "")
    assert "msToken=STALE" not in captured["url"]


def test_extract_live_offline_and_errors(fake_dy_session):
    off = _fixture("live_room_off.json")
    fake_dy_session.script = [(200, json.dumps(off, ensure_ascii=False).encode("utf-8"))]
    r = dw.extract_live("80017709309")
    assert r["ok"] is False and r.get("offline") is True
    fake_dy_session.script = [(403, b"forbidden")]
    r2 = dw.extract_live("80017709309")
    assert r2["ok"] is False and "403" in r2["error"]
    fake_dy_session.script = [(200, b"<html>")]
    r3 = dw.extract_live("80017709309")
    assert r3["ok"] is False and "JSON" in r3["error"]
    assert dw.extract_live("abc")["ok"] is False
    assert dw.extract_live("")["ok"] is False


def test_extract_live_never_raises_on_session_exception(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("net down")
    monkeypatch.setattr(dw, "_Session", boom)
    r = dw.extract_live("80017709309")
    assert r["ok"] is False and "异常" in r["error"]


def test_extract_video_item_requires_uifid_and_signs_when_present(fake_dy_session):
    r = dw.extract_video_item("7121925069625937165", cookie="ttwid=x; s_v_web_id=y")
    assert r["ok"] is False and r.get("skipped") is True
    assert fake_dy_session.instances == []          # 无 UIFID 不发任何请求
    fixture = _fixture("video_normal.json")
    fake_dy_session.script = [(200, json.dumps(fixture, ensure_ascii=False).encode("utf-8"))]
    res = dw.extract_video_item("7121925069625937165", cookie="UIFID=U1; s_v_web_id=verify_abc")
    assert res["ok"] is True and isinstance(res.get("item"), dict)
    assert res["engine"] == "douyin_web_abogus"
    get_req = [q for q in fake_dy_session.instances[0].requests if q["method"] == "GET"][0]
    assert "/aweme/v1/web/aweme/detail/" in get_req["url"]
    assert "aweme_id=7121925069625937165" in get_req["url"] and "a_bogus=" in get_req["url"]
    assert "x-secsdk-web-signature=" in get_req["url"]
    assert get_req["headers"].get("x-secsdk-web-signature")
    assert "UIFID=U1" in get_req["headers"].get("Cookie", "")
    # 接口返回空作品
    fake_dy_session.script = [(200, json.dumps({"status_code": 0, "aweme_detail": None}).encode("utf-8"))]
    r2 = dw.extract_video_item("7121925069625937165", cookie="UIFID=U1")
    assert r2["ok"] is False and "没有作品数据" in r2["error"]
    # HTTP 错误
    fake_dy_session.script = [(500, b"")]
    r3 = dw.extract_video_item("7121925069625937165", cookie="UIFID=U1")
    assert r3["ok"] is False and "500" in r3["error"]
    assert dw.extract_video_item("bad-id", cookie="UIFID=U1").get("skipped") is True


def test_video_streams_from_fixture_and_playwm():
    item = _fixture("video_normal.json")["aweme_detail"]
    streams = dw._video_streams(item)
    assert len(streams) >= 2
    hs = [s["height"] for s in streams]
    assert hs == sorted(hs, reverse=True)
    assert all(s["url"].startswith("https://v3-web.example-cdn.invalid/") for s in streams)
    assert all("playwm" not in s["url"] for s in streams)
    assert streams[0]["quality"].endswith("P") and streams[0]["size"] > 0
    # 自定义：playwm 主机/路径替换 + 去重
    custom = {"video": {
        "play_addr": {"url_list": ["https://playwm.douyin.example/playwm/abc/?x=playwm"], "width": 720, "height": 1280, "data_size": 5},
        "bit_rate": [{"play_addr": {"url_list": ["https://playwm.douyin.example/playwm/abc/?x=playwm"], "width": 720, "height": 1280, "data_size": 5}},
                     {"play_addr": {"url_list": ["https://v.example/play/def.mp4"], "width": 1080, "height": 1920, "data_size": 9}}],
    }}
    st = dw._video_streams(custom)
    assert len(st) == 2 and st[0]["height"] == 1080
    assert st[1]["url"] == "https://play.douyin.example/play/abc/?x=playwm"   # 只替换主机/路径，查询串原样保留
    assert dw._video_streams({}) == [] and dw._video_streams({"video": "x"}) == []
    album = _fixture("video_image_album.json")["aweme_detail"]
    assert dw._video_streams(album) == []


def test_extract_video_result_ok_and_no_streams(monkeypatch):
    item = _fixture("video_normal.json")["aweme_detail"]
    monkeypatch.setattr(dw, "extract_video_item", lambda *a, **k: {"ok": True, "item": item})
    r = dw.extract_video_result("7121925069625937165")
    assert r["ok"] is True and r["id"] and r["title"] == str(item.get("desc")).strip()
    assert r["streams"] and r["engine"] == "douyin_web_abogus"
    monkeypatch.setattr(dw, "extract_video_item", lambda *a, **k: {"ok": True, "item": _fixture("video_image_album.json")["aweme_detail"]})
    r2 = dw.extract_video_result("7121925069625937165")
    assert r2["ok"] is False and "没有视频流" in r2["error"]
    monkeypatch.setattr(dw, "extract_video_item", lambda *a, **k: {"ok": False, "skipped": True, "error": "x"})
    assert dw.extract_video_result("7121925069625937165")["ok"] is False


# ----------------------------------------------------------------------
# 3. site_extractors 原生处理器
# ----------------------------------------------------------------------
def test_douyin_native_uses_web_detail_when_available(monkeypatch):
    captured = {}

    def fake_result(aid, **kw):
        captured.update(kw)
        captured["aid"] = aid
        return {"ok": True, "title": "抖音测试", "author": "作者", "engine": "douyin_web_abogus",
                "streams": [{"url": "https://v.example/play/a.mp4", "quality": "1080P", "height": 1080,
                             "ext": ".mp4", "size": 1000, "backup": ["https://b.example/b.mp4"],
                             "referer": "https://www.douyin.com/", "origin": "https://www.douyin.com"}]}

    monkeypatch.setattr(dw, "extract_video_result", fake_result)
    r = sx.extract("https://www.douyin.com/video/7121925069625937165", cookie="UIFID=U1; x=2")
    assert r["ok"] is True and r["engine"] == "douyin_web_abogus" and r["title"] == "抖音测试"
    assert captured["aid"] == "7121925069625937165" and "UIFID=U1" in captured["cookie"]
    st = sx.best_stream(r)
    assert st["url"] == "https://v.example/play/a.mp4" and st["height"] == 1080
    assert st["backup"] == ["https://b.example/b.mp4"] and st["referer"] == "https://www.douyin.com/"


def test_douyin_native_falls_back_to_share_page(monkeypatch):
    logs = []
    monkeypatch.setattr(dw, "extract_video_result", lambda *a, **k: {"ok": False, "skipped": True})
    share_item = {"desc": "分享页标题", "author": {"nickname": "分享作者"},
                  "video": {"play_addr": {"url_list": ["https://v.example/playwm/s.mp4"], "width": 720, "height": 1280, "data_size": 7}}}
    monkeypatch.setattr(ds, "_douyin_share_item", lambda aid, log, depth=0, cookie="", proxy=None: share_item)
    r = sx.extract("https://www.douyin.com/video/7121925069625937165", log=logs.append)
    assert r["ok"] is True and r["engine"] == "douyin_share" and r["title"] == "分享页标题"
    assert r["author"] == "分享作者" and sx.best_stream(r)["url"] == "https://v.example/play/s.mp4"
    assert sx.best_stream(r)["height"] == 720
    # 图文作品（分享页没有视频地址）
    monkeypatch.setattr(ds, "_douyin_share_item", lambda aid, log, depth=0, cookie="", proxy=None: {"desc": "图文", "video": {}})
    r2 = sx.extract("https://www.douyin.com/video/7121925069625937165", log=logs.append)
    assert r2["ok"] is False and "图文" in r2["error"]
    # 分享页异常
    def boom(*a, **k):
        raise RuntimeError("share boom")
    monkeypatch.setattr(ds, "_douyin_share_item", boom)
    r3 = sx.extract("https://www.douyin.com/video/7121925069625937165")
    assert r3["ok"] is False and "分享页" in r3["error"]
    assert sx.extract("https://www.douyin.com/video/abc")["ok"] is False


def test_douyin_live_prefers_api_and_offline_blocks_fallback(monkeypatch, fake_http):
    api_res = {"ok": True, "site": "douyin", "live": True, "id": "80017709309", "title": "API直播",
               "author": "主播", "hls": ["https://pull.example/api.m3u8", "https://pull.example/api2.m3u8"],
               "flv": ["https://pull.example/api.flv"],
               "headers": {"referer": "https://live.douyin.com/", "user_agent": "UA-API"},
               "engine": "douyin_web_abogus"}
    monkeypatch.setattr(dw, "extract_live", lambda *a, **k: api_res)
    fh = fake_http([])
    r = sx.extract_live("https://live.douyin.com/80017709309", site_id="douyin")
    assert r["ok"] is True and r["engine"] == "douyin_web_abogus" and r["title"] == "API直播"
    assert fh.calls == []                       # 接口命中时不再抓页面
    assert r["hls"][0] == "https://pull.example/api.m3u8"
    # 未开播：直接失败，不再回退页面
    monkeypatch.setattr(dw, "extract_live", lambda *a, **k: {"ok": False, "offline": True, "error": "主播当前未开播"})
    r2 = sx.extract_live("https://live.douyin.com/80017709309")
    assert r2["ok"] is False and "未开播" in r2["error"] and fh.calls == []


_DY_LIVE_HTML = ('<html><script>self.__pace_f.push([1,"{\\"state\\":{\\"roomStore\\":{\\"roomInfo\\":{\\"room\\":{'
                 '\\"stream_url\\":{\\"hls_pull_url_map\\":{\\"FULL_HD1\\":\\"https://pull.douyinliving.com/live/full.m3u8?auth_key=1\\",'
                 '\\"HD1\\":\\"https://pull.douyinliving.com/live/hd.m3u8?auth_key=1\\",'
                 '\\"SD1\\":\\"https://pull.douyinliving.com/live/sd.m3u8?auth_key=1\\"},'
                 '\\"hls_pull_url\\":\\"https://pull.douyinliving.com/live/default.m3u8\\",'
                 '\\"flv_pull_url\\":{\\"FULL_HD1\\":\\"https://pull.douyinliving.com/live/full.flv\\",'
                 '\\"HD1\\":\\"https://pull.douyinliving.com/live/hd.flv\\"}},'
                 '\\"nickname\\":\\"东方甄选\\",\\"title\\":\\"直播标题\\"}}}}}"])</script></html>')


def test_douyin_live_falls_back_to_page_when_api_errors(monkeypatch, fake_http):
    monkeypatch.setattr(dw, "extract_live", lambda *a, **k: {"ok": False, "error": "HTTP 403"})
    fake_http([
        (r"live\.douyin\.com/80017709309", _DY_LIVE_HTML),
        (r"live\.douyin\.com/123456", "<html>直播已结束</html>"),
    ])
    logs = []
    r = sx.extract_live("https://live.douyin.com/80017709309", log=logs.append)
    assert r["ok"] is True and r["engine"] == "douyin_live_page"
    assert r["hls"][0].endswith("full.m3u8?auth_key=1") and len(r["hls"]) >= 4
    assert r["flv"][0].endswith("full.flv") and len(r["flv"]) == 2
    assert r["title"] == "东方甄选"
    assert r["headers"]["referer"] == "https://live.douyin.com/"
    assert any("改用页面内嵌数据兜底" in x for x in logs)
    r2 = sx.extract_live("https://live.douyin.com/123456")
    assert r2["ok"] is False and "未开播" in r2["error"]
    assert sx.extract_live("https://live.douyin.com/")["ok"] is False
    assert sx.extract_live("https://example.com/live")["ok"] is False


def test_douyin_live_page_skips_null_stream_url_occurrence(monkeypatch, fake_http):
    monkeypatch.setattr(dw, "extract_live", lambda *a, **k: {"ok": False, "error": "x"})
    html = ('<html><script>x = {"stream_url":null,"other":1,"stream_url":{"hls_pull_url_map":'
            '{"HD1":"https://pull.douyinliving.com/live/hd.m3u8?auth_key=9"},'
            '"flv_pull_url":{"HD1":"https://pull.douyinliving.com/live/hd.flv"}},'
            '"nickname":"第二处主播"}</script></html>')
    fake_http([(r"live\.douyin\.com/123456", html)])
    r = sx.extract_live("https://live.douyin.com/123456")
    assert r["ok"] is True
    assert r["hls"][0] == "https://pull.douyinliving.com/live/hd.m3u8?auth_key=9"
    assert r["title"] == "第二处主播"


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
    assert r["engine"] == "native"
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


def _hk_page(state):
    return "<html><script>window.__PRELOADED_STATE__ = %s</script></html>" % json.dumps(state, ensure_ascii=False)


def test_haokan_legacy_state_hit(fake_http):
    fake_http([
        (r"www\.baidu\.com", "<html>baidu</html>"),
        (r"haokan\.baidu\.com/v", _hk_page({
            "curVideoMeta": {"title": "好看测试", "author": "好看作者", "clarity": "高清",
                             "playurl": "https://vd-test.bdstatic.com/v.mp4?token=1",
                             "clarityUrl": [{"title": "超清 720P", "url": "https://vd-test.bdstatic.com/v720.mp4"}]}})),
    ])
    r = sx.extract("https://haokan.baidu.com/v?vid=10224499218379417706")
    assert r["ok"] is True and r["title"] == "好看测试" and r["author"] == "好看作者"
    assert r["engine"] == "native" and sx.best_stream(r)["height"] == 720


def test_haokan_lux_regex_fallback_and_encrypted(fake_http):
    page = ('<html><head><meta property="og:title" content="旧版好看标题"></head>'
            '<body><video class="video" src="https://vd-test.bdstatic.com/lux.mp4?auth=1"></video></body></html>')
    fake_http([
        (r"www\.baidu\.com", "<html>baidu</html>"),
        (r"haokan\.baidu\.com/v", page),
    ])
    r = sx.extract("https://haokan.baidu.com/v?vid=10224499218379417706")
    assert r["ok"] is True and r["title"] == "旧版好看标题"
    assert sx.best_stream(r)["url"].startswith("https://vd-test.bdstatic.com/lux.mp4")
    fake_http([
        (r"www\.baidu\.com", "<html>baidu</html>"),
        (r"haokan\.baidu\.com/v", _hk_page({"curVideoMeta": None, "encrptedVideoMeta": "HFcICkVSV1gE..."})),
    ])
    r2 = sx.extract("https://haokan.baidu.com/v?vid=10224499218379417706")
    assert r2["ok"] is False and "加密" in r2["error"] and "yt-dlp" in r2["error"]
    assert sx.extract("https://haokan.baidu.com/")["ok"] is False


def test_kuaishou_cookie_bootstrap_photo_url_and_fallbacks(fake_http):
    page = ('<html><head><meta property="og:title" content="快手标题"></head>'
            '<body><script>window.__INIT_DATA__={"photoUrl":"https:\\/\\/alimov2.a.kwimgs.com\\/upic\\/p.mp4?k=1"}</script></body></html>')
    fh = fake_http([(r"kuaishou\.com/short-video/3xabc123", page)])
    r = sx.extract("https://www.kuaishou.com/short-video/3xabc123")
    assert r["ok"] is True and r["title"] == "快手标题" and r["engine"] == "native"
    assert sx.best_stream(r)["url"] == "https://alimov2.a.kwimgs.com/upic/p.mp4?k=1"
    hits = [c for c in fh.calls if "short-video/3xabc123" in c[1]]
    assert len(hits) >= 2                     # lux：先请求一次领 Cookie，再请求作品页
    # __APOLLO_STATE__ 多流 + caption/userName
    state = {"VisionVideoDetailPhoto:abc": {"caption": "快手测试", "userName": "快手作者",
                                             "mainMvUrls": [{"url": "https://alimov2.a.kwimgs.com/upic/1.mp4?k=1"}]}}
    page2 = "<html><script>window.__APOLLO_STATE__=%s;</script></html>" % json.dumps(state)
    fake_http([(r"kuaishou\.com/short-video/3xabc123", page2)])
    r2 = sx.extract("https://www.kuaishou.com/short-video/3xabc123")
    assert r2["ok"] is True and r2["title"] == "快手测试" and r2["author"] == "快手作者"
    # video 标签兜底
    page3 = '<html><video src="https:\\/\\/alimov2.a.kwimgs.com\\/upic\\/raw.mp4?k=2"></video></html>'
    fake_http([(r"kuaishou\.com", page3)])
    r3 = sx.extract("https://www.kuaishou.com/short-video/3xabc123")
    assert r3["ok"] is True and "raw.mp4" in sx.best_stream(r3)["url"]
    fake_http([(r"kuaishou\.com", "<html>验证</html>")])
    assert sx.extract("https://www.kuaishou.com/short-video/3xabc123")["ok"] is False
    assert sx.extract("https://www.kuaishou.com/")["ok"] is False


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
    r = sx._ok("haokan", title="标题", author="作者", vid="V1",
               streams=[{"url": "https://cdn.example/v.mp4?auth_key=SUPERSECRET", "quality": "720P", "height": 720}])
    sm = sx.summarize(r)
    assert "标题" in sm and "720P" in sm and "SUPERSECRET" not in sm and "http" not in sm
    assert sx.summarize({"ok": False, "error": "原因"}) == "原生适配未命中：原因"
    assert sx.summarize({"ok": True, "entries": [{"streams": []}]}) == "原生适配未返回可用流"


# ----------------------------------------------------------------------
# 4. douyin_share：Cookie 带 UIFID 时优先详情接口，失败/无 UIFID 回退分享页
# ----------------------------------------------------------------------
def test_douyin_share_item_cookie_paths(monkeypatch):
    seen = {}

    def fake_detail(aid, **kw):
        seen["aid"] = aid
        seen["kw"] = kw
        return {"ok": True, "item": {"desc": "详情接口标题"}}

    monkeypatch.setattr(dw, "extract_video_item", fake_detail)
    item = ds._douyin_share_item("7121925069625937165", cookie="UIFID=U1; ttwid=x")
    assert item["desc"] == "详情接口标题" and seen["kw"]["cookie"] == "UIFID=U1; ttwid=x"
    # Cookie 无 UIFID：不调用详情接口，走分享页
    called = {"n": 0}
    monkeypatch.setattr(dw, "extract_video_item", lambda *a, **k: called.__setitem__("n", 1))
    monkeypatch.setattr(ds, "_http_get_text", lambda *a, **k: ("https://www.iesdouyin.com/share/video/7121925069625937165/",
                                                               "<html>no data</html>"))
    with pytest.raises(RuntimeError):
        ds._douyin_share_item("7121925069625937165", cookie="ttwid=x; s_v_web_id=y")
    assert called["n"] == 0
    # 详情接口失败：日志提示并回退分享页
    monkeypatch.setattr(dw, "extract_video_item", lambda *a, **k: {"ok": False, "error": "HTTP 403"})
    logs = []
    share_html = ('<script>window._ROUTER_DATA = {"loaderData":{"video_(id)/page":{"videoInfoRes":'
                  '{"item_list":[{"desc":"分享页标题","video":{"play_addr":{"url_list":["https://v.example/play/s.mp4"]}}}]}}}}</script>')
    monkeypatch.setattr(ds, "_http_get_text", lambda *a, **k: ("https://www.iesdouyin.com/share/video/7121925069625937165/", share_html))
    item2 = ds._douyin_share_item("7121925069625937165", log=logs.append, cookie="UIFID=U1")
    assert item2["desc"] == "分享页标题"
    assert any("回退分享页" in x for x in logs)
    # 异常也不抛出，照常回退
    monkeypatch.setattr(dw, "extract_video_item", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    logs2 = []
    item3 = ds._douyin_share_item("7121925069625937165", log=logs2.append, cookie="UIFID=U1")
    assert item3["desc"] == "分享页标题" and any("接口异常" in x for x in logs2)


# ----------------------------------------------------------------------
# 5. app_core：Cookie jar 过滤 / 链接下载集成
# ----------------------------------------------------------------------
def _write_cookies(tmp_path, data):
    cap = tmp_path / "capture"
    cap.mkdir(exist_ok=True)
    (cap / "browser_cookies.json").write_text(json.dumps(data), encoding="utf-8")
    return cap


_NOW = int(time.time())
_COOKIE_DATA = {
    "www.bilibili.com": {"ts": 200, "jar": [
        {"name": "SESSDATA", "value": "sess1", "domain": "bilibili.com", "host_only": False, "path": "/", "secure": True, "expires": 0},
        {"name": "bili_jct", "value": "jct1", "domain": "bilibili.com", "host_only": False, "path": "/", "secure": False, "expires": 0},
        {"name": "hostonly", "value": "h1", "domain": "www.bilibili.com", "host_only": True, "path": "/", "secure": False, "expires": 0},
        {"name": "expired", "value": "x", "domain": "bilibili.com", "expires": _NOW - 10},
        {"name": "pathck", "value": "p1", "domain": "bilibili.com", "path": "/video", "expires": 0},
    ], "cookies": {"legacy_ck": "leg1", "SESSDATA": "old"}},
    "www.youtube.com": {"ts": 100, "jar": [
        {"name": "SID", "value": "yt1", "domain": "youtube.com", "host_only": False, "expires": 0}]},
    "evil.example.com": {"ts": 100, "jar": [
        {"name": "evil", "value": "e1", "domain": "evil.example.com", "host_only": True, "expires": 0}]},
}


def test_link_cookie_records_filters_domains_expiry_and_hostonly(monkeypatch, tmp_path):
    cap = _write_cookies(tmp_path, _COOKIE_DATA)
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(cap))
    recs = core._link_cookie_records("https://www.bilibili.com/video/BV1GJ411x7h7?p=1")
    names = {r[5]: r for r in recs}
    assert "SESSDATA" in names and names["SESSDATA"][6] == "sess1"          # 新值覆盖旧 legacy
    assert "bili_jct" in names and "hostonly" in names and "legacy_ck" in names
    assert "expired" not in names and "SID" not in names and "evil" not in names
    assert names["hostonly"][0] == "www.bilibili.com" and names["hostonly"][1] == "FALSE"
    assert names["bili_jct"][0] == ".bilibili.com" and names["bili_jct"][1] == "TRUE"
    assert names["pathck"][2] == "/video"
    hdr = core._link_cookie_header("https://www.bilibili.com/video/BV1GJ411x7h7?p=1")
    assert "SESSDATA=sess1" in hdr and "hostonly=h1" in hdr and "legacy_ck=leg1" in hdr
    assert "pathck=p1" in hdr                       # /video 路径 Cookie 只发给 /video 下
    assert "SID=" not in hdr and "evil=" not in hdr
    hdr_home = core._link_cookie_header("https://www.bilibili.com/")
    assert "SESSDATA=sess1" in hdr_home and "pathck=" not in hdr_home
    # 不同站点只用自己域下的 Cookie
    yt = {r[5] for r in core._link_cookie_records("https://www.youtube.com/watch?v=abc")}
    assert "SID" in yt and "SESSDATA" not in yt and "evil" not in yt
    # 无关联 Cookie 的站点 → 空
    assert core._link_cookie_records("https://example.invalid/x") == []
    assert core._link_cookie_header("https://example.invalid/x") == ""
    assert core._link_cookie_jar_for("https://example.invalid/x") == ""
    # Netscape 临时 jar：存在、格式正确、每次路径唯一
    p1 = core._link_cookie_jar_for("https://www.bilibili.com/video/BV1GJ411x7h7")
    p2 = core._link_cookie_jar_for("https://www.bilibili.com/video/BV1GJ411x7h7")
    try:
        assert p1 and p2 and p1 != p2 and os.path.isfile(p1) and os.path.isfile(p2)
        lines = [l for l in open(p1, encoding="utf-8").read().splitlines() if l and not l.startswith("#")]
        assert len(lines) == len(recs)
        assert any(l.startswith(".bilibili.com\tTRUE\t/\tTRUE\t0\tSESSDATA\tsess1") for l in lines)
        assert any(l.startswith("www.bilibili.com\tFALSE\t/\tFALSE\t0\thostonly\th1") for l in lines)
    finally:
        for p in (p1, p2):
            if p and os.path.exists(p):
                os.remove(p)


def test_cookie_base_domain_protects_multi_level_suffix():
    assert core._cookie_base_domain("www.bilibili.com") == "bilibili.com"
    assert core._cookie_base_domain("www.bbc.co.uk") == "bbc.co.uk"
    assert core._cookie_base_domain("youtu.be") == "youtu.be"
    assert core._cookie_base_domain("v.douyin.com") == "douyin.com"


def test_link_cookie_records_excludes_public_suffix_parent(monkeypatch, tmp_path):
    cap = _write_cookies(tmp_path, {
        "www.bbc.co.uk": {"ts": 1, "jar": [
            {"name": "BBCSEC", "value": "ok", "domain": "bbc.co.uk", "host_only": False, "expires": 0}]},
        "other.bbc.co.uk": {"ts": 1, "jar": [
            {"name": "OTHERSEC", "value": "no", "domain": ".co.uk", "host_only": False, "expires": 0}]},
    })
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(cap))
    names = {r[5] for r in core._link_cookie_records("https://www.bbc.co.uk/news")}
    assert names == {"BBCSEC"}


def test_link_cookie_records_corrupt_json_safe(monkeypatch, tmp_path):
    cap = tmp_path / "capture"
    cap.mkdir()
    (cap / "browser_cookies.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(cap))
    assert core._link_cookie_records("https://www.bilibili.com/video/BV1") == []
    assert core._link_cookie_jar_for("https://www.bilibili.com/video/BV1") == ""


def test_build_ytdlp_args_cookie_jar_option(tmp_path):
    cfg = dict(core.DEFAULT_CONFIG)
    cfg.update(link_dir=str(tmp_path), language="zh")
    plain = core.build_ytdlp_args("https://x/v", cfg, str(tmp_path))
    assert "--cookies" not in plain
    jar = str(tmp_path / "c.txt")
    with_ck = core.build_ytdlp_args("https://x/v", cfg, str(tmp_path), cookie_jar=jar)
    i = with_ck.index("--cookies")
    assert with_ck[i + 1] == jar and with_ck[-1] == "https://x/v"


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


def test_run_link_download_ytdlp_site_skips_native_and_uses_temp_cookie_jar(monkeypatch, tmp_path):
    cap = _write_cookies(tmp_path, _COOKIE_DATA)
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(cap))
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "video.mp4"
    fp.write_bytes(b"\x00" * 64)
    captured = []

    def spawn(args, **kw):
        captured.append(list(args))
        i = args.index("--cookies") if "--cookies" in args else -1
        jar = args[i + 1] if i >= 0 else ""
        txt = open(jar, encoding="utf-8").read() if jar and os.path.isfile(jar) else ""
        captured.append({"jar": jar, "exists": bool(jar and os.path.isfile(jar)), "text": txt})
        return _FakeProc(["FILE:%s\n" % fp, "[download] 100.0%%\n"], 0)

    monkeypatch.setattr(sx, "extract", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not call native for bilibili")))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "_spawn_process", spawn)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    lines = []
    ok, msg, path = core.run_link_download("https://www.bilibili.com/video/BV1GJ411x7h7", _cfg(tmp_path), on_line=lines.append)
    assert ok is True and path == str(fp)
    args = captured[0]
    assert args[-1] == "https://www.bilibili.com/video/BV1GJ411x7h7"      # 直接走 yt-dlp 原链接
    assert "--cookies" in args and captured[1]["exists"] is True
    jar_text = captured[1]["text"]
    assert "SESSDATA\tsess1" in jar_text and "SID\tyt1" not in jar_text
    assert not os.path.exists(captured[1]["jar"])                          # 下载结束即删除临时 jar
    assert not any("原生适配" in x for x in lines)


def test_run_link_download_native_site_uses_extractor_with_cookie_and_falls_back(monkeypatch, tmp_path):
    cap = _write_cookies(tmp_path, {
        "www.kuaishou.com": {"ts": 1, "jar": [
            {"name": "did", "value": "DID1", "domain": "kuaishou.com", "host_only": False, "expires": 0}]}})
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(cap))
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "native.mp4"
    fp.write_bytes(b"\x00" * 64)
    seen = {}
    spawn_calls = []

    def fake_extract(url, **kw):
        seen["url"] = url
        seen["kw"] = kw
        return sx._ok("kuaishou", title="快手原生", author="作者", vid="3xabc123",
                      streams=[{"url": "https://alimov2.a.kwimgs.com/upic/v.mp4?k=1", "quality": "720P", "height": 720,
                                "ext": ".mp4", "referer": "https://www.kuaishou.com/", "origin": "https://www.kuaishou.com",
                                "headers": {}}], extra={"engine": "native"})

    def spawn(args, **kw):
        spawn_calls.append(list(args))
        if len(spawn_calls) == 1:
            return _FakeProc(["[download] ERROR: native stream failed\n"], 1)
        return _FakeProc(["FILE:%s\n" % fp], 0)

    monkeypatch.setattr(sx, "extract", fake_extract)
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "_spawn_process", spawn)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    lines = []
    url = "https://www.kuaishou.com/short-video/3xabc123"
    ok, msg, path = core.run_link_download(url, _cfg(tmp_path), on_line=lines.append)
    assert ok is True and path == str(fp) and len(spawn_calls) == 2
    assert seen["url"] == url and "did=DID1" in seen["kw"].get("cookie", "")
    assert spawn_calls[0][-1].startswith("https://alimov2.a.kwimgs.com/upic/v.mp4")
    assert "Origin:https://www.kuaishou.com" in spawn_calls[0]
    assert spawn_calls[1][-1] == url and "--cookies" in spawn_calls[1]
    assert any("原生适配命中" in x for x in lines) and any("回退" in x for x in lines)
    assert not any("k=1" in x for x in lines)       # 带签名 URL 不写入提示文字
    jar = spawn_calls[1][spawn_calls[1].index("--cookies") + 1]
    assert not os.path.exists(jar)
    # 开关关闭：不调用原生，一次 yt-dlp 成功
    seen.clear()
    calls2 = []
    monkeypatch.setattr(core, "_spawn_process", lambda args, **kw: (calls2.append(list(args)) or _FakeProc(["FILE:%s\n" % fp], 0)))
    ok2, _m2, path2 = core.run_link_download(url, _cfg(tmp_path, feature_flags={"native_site_adapters": False}))
    assert ok2 is True and path2 == str(fp) and "url" not in seen and len(calls2) == 1
    assert calls2[0][-1] == url


def test_run_link_download_native_miss_speaks_and_non_native_site_silent(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "v.mp4"
    fp.write_bytes(b"\x00" * 64)
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "no_cookies"))
    monkeypatch.setattr(sx, "extract", lambda url, **kw: sx._fail("kuaishou", "页面未解析到播放地址"))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: _FakeProc(["FILE:%s\n" % fp], 0))
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    lines = []
    ok, _m, path = core.run_link_download("https://www.kuaishou.com/short-video/3xabc123", _cfg(tmp_path), on_line=lines.append)
    assert ok is True and path == str(fp)
    assert any("原生适配未命中" in x for x in lines)
    # 没有原生/yt-dlp 适配的站点保持安静
    lines2 = []
    ok2, _m2, _p2 = core.run_link_download("https://example.invalid/video/123", _cfg(tmp_path), on_line=lines2.append)
    assert ok2 is True and not any("原生适配" in x for x in lines2)


# ----------------------------------------------------------------------
# 6. browser_worker 集成：页面任务只对原生站点用原生 / 抖音传 Cookie / 直播
# ----------------------------------------------------------------------
def _worker_job(url, site="哔哩哔哩", **kw):
    j = {"key": "k1", "kind": "page", "url": url, "site": site, "title": "页面标题",
         "headers": {"referer": "https://www.bilibili.com/", "user_agent": "UA-PAGE"}, "ts": 1}
    j.update(kw)
    return j


def test_worker_page_job_ytdlp_site_does_not_call_native(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "tencent.mp4"
    fp.write_bytes(b"\x00" * 64)
    seen = {"n": 0}

    def run_ytdlp(url, **kw):
        seen["n"] += 1
        seen["url"] = url
        seen["kw"] = kw
        return str(fp), ""

    monkeypatch.setattr(bw, "OUT", str(out))
    monkeypatch.setattr(bw, "_flag", lambda name: True)
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_run_ytdlp", run_ytdlp)
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda u: False)
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_repair_file", lambda p, *a: True)
    monkeypatch.setattr(sx, "extract", lambda *a, **k: (_ for _ in ()).throw(AssertionError("native must not be called")))
    res = bw._run_page_job(_worker_job("https://v.qq.com/x/page/u4103uim003.html", site="腾讯视频"))
    assert res == (str(fp), "") and seen["n"] == 1
    assert seen["url"] == "https://v.qq.com/x/page/u4103uim003.html"
    assert seen["kw"].get("site_id") == "tencent"


def test_worker_page_job_native_site_uses_extract_with_cookie_and_out_base(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "x.mp4"
    fp.write_bytes(b"\x00" * 64)
    seen = {}

    def fake_extract(url, **kw):
        seen["extract_kw"] = kw
        return sx._ok("kuaishou", title="100%快手标题", author="作者", vid="KS1",
                      streams=[{"url": "https://cdn-test.example/v.mp4", "quality": "720P", "height": 720,
                                "ext": ".mp4", "referer": "https://www.kuaishou.com/", "origin": "https://www.kuaishou.com",
                                "headers": {}}], extra={"engine": "native"})

    def fake_run_ytdlp(url, **kw):
        seen["url"] = url
        seen["kw"] = kw
        return str(fp), ""

    monkeypatch.setattr(bw, "OUT", str(out))
    monkeypatch.setattr(bw, "_flag", lambda name: True)
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "did=DID9")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda *a, **k: "")
    monkeypatch.setattr(sx, "extract", fake_extract)
    monkeypatch.setattr(bw, "_run_ytdlp", fake_run_ytdlp)
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda u: False)
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_repair_file", lambda p, *a: True)
    res = bw._run_page_job(_worker_job("https://www.kuaishou.com/short-video/3xabc123", site="快手"))
    assert res == (str(fp), "")
    assert seen["extract_kw"].get("cookie") == "did=DID9"
    assert seen["url"].startswith("https://cdn-test.example/v.mp4")
    # 100% 只保持单份 %，由 _run_ytdlp 的 out_base 统一转义一次
    assert seen["kw"].get("out_base") == "100%快手标题_KS1"
    assert seen["kw"].get("site_id") == "kuaishou"
    assert "--referer" in seen["kw"].get("stream_headers")


def test_worker_page_job_native_miss_falls_back_to_original_once(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "fallback.mp4"
    fp.write_bytes(b"\x00" * 64)
    urls = []

    def fake_run_ytdlp(url, **kw):
        urls.append(url)
        return str(fp), ""

    monkeypatch.setattr(bw, "OUT", str(out))
    monkeypatch.setattr(bw, "_flag", lambda name: True)
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_run_ytdlp", fake_run_ytdlp)
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda u: False)
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_repair_file", lambda p, *a: True)
    monkeypatch.setattr(sx, "extract", lambda url, **kw: sx._fail("kuaishou", "页面未解析到播放地址"))
    orig = "https://www.kuaishou.com/short-video/3xabc123"
    res = bw._run_page_job(_worker_job(orig, site="快手"))
    assert res[0] == str(fp) and urls == [orig]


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
    monkeypatch.setattr(sx, "extract", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not call")))
    res = bw._run_page_job(_worker_job("https://www.acfun.cn/v/ac49083582", site="AcFun"))
    assert res[0] == str(fp) and called["n"] == 1


def test_worker_page_job_douyin_passes_cookie_to_share_download(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "dy.mp4"
    fp.write_bytes(b"\x00" * 64)
    seen = {}
    monkeypatch.setattr(bw, "OUT", str(out))
    monkeypatch.setattr(bw, "_flag", lambda name: True)
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "UIFID=U9; ttwid=t1")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_repair_file", lambda p, *a: True)
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda u: False)

    def fake_dl(url, out_dir, on_line=None, on_progress=None, cookie=""):
        seen["url"] = url
        seen["cookie"] = cookie
        return True, True, "下载完成", str(fp)

    monkeypatch.setattr(ds, "download_douyin_share", fake_dl)
    url = "https://www.douyin.com/video/7121925069625937165"
    res = bw._run_page_job(_worker_job(url, site="抖音"))
    assert res == (str(fp), "")
    assert seen["url"] == url and seen["cookie"] == "UIFID=U9; ttwid=t1"


def test_worker_native_live_info_uses_site_extractors(monkeypatch, fake_http):
    fake_live = {"ok": True, "site": "douyin", "live": True, "id": "80017709309", "title": "东方甄选",
                 "hls": ["https://pull.example/a.m3u8", "https://pull.example/b.m3u8", "https://pull.example/c.m3u8"],
                 "flv": ["https://pull.example/a.flv"],
                 "headers": {"referer": "https://live.douyin.com/", "user_agent": "UA-LIVE"}}
    monkeypatch.setitem(sx._LIVE_HANDLERS, "douyin", lambda url, ctx: fake_live)
    fake_http([(r"mp\.huya\.com/cache\.php", _HY_JSON)])
    monkeypatch.setattr(bw, "_flag", lambda name: True)
    monkeypatch.setattr(bw, "_SAFE_MODE", False)
    monkeypatch.setattr(bw, "_sanitize_active", lambda: False)
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_log", lambda *a, **k: None)
    info = bw._native_live_info({"key": "k", "kind": "page", "url": "https://live.douyin.com/80017709309",
                                 "site": "抖音", "headers": {"referer": "https://live.douyin.com/"}})
    assert info and info["urls"][0] == "https://pull.example/a.m3u8"
    assert info["alternates"] == ["https://pull.example/b.m3u8", "https://pull.example/c.m3u8", "https://pull.example/a.flv"]
    assert info["headers"]["referer"] == "https://live.douyin.com/" and info["title"] == "东方甄选"
    info2 = bw._native_live_info({"key": "k2", "kind": "page", "url": "https://www.huya.com/660000",
                                  "site": "虎牙视频", "headers": {}})
    assert info2 and info2["urls"][0].startswith(("http://tx.hls.huya.com", "http://hs.hls.huya.com"))
    assert "http://al.hls.huya.com/stream.m3u8" not in info2["urls"]
    assert info2["headers"]["referer"] == "https://www.huya.com/660000"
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

def test_run_link_download_live_link_skips_native_extractor(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "live.mp4"
    fp.write_bytes(b"\x00" * 64)
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "no_cookies"))
    monkeypatch.setattr(sx, "extract", lambda *a, **k: (_ for _ in ()).throw(AssertionError("live link must not call video extractor")))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: _FakeProc(["FILE:%s\n" % fp], 0))
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    lines = []
    ok, _m, path = core.run_link_download("https://live.douyin.com/80017709309", _cfg(tmp_path), on_line=lines.append)
    assert ok is True and path == str(fp) and not any("原生适配" in x for x in lines)


def test_worker_download_reads_cookie_from_env(monkeypatch, tmp_path, capsys):
    import sys
    import worker_download as wd
    seen = {}

    def fake_dl(url, out_dir, on_line=None, on_progress=None, cancel_event=None, cookie=""):
        seen["cookie"] = cookie
        on_line("ok")
        return True, True, "下载完成", str(tmp_path / "out.mp4")

    monkeypatch.setattr(wd.ds, "download_douyin_share", fake_dl)
    monkeypatch.setenv("DY_DOUYIN_COOKIE", "UIFID=U1; ttwid=t1")
    monkeypatch.setattr(sys, "argv", ["worker_download.py", "--url", "https://v.douyin.com/x/",
                                      "--out-dir", str(tmp_path)])
    assert wd.main() == 0
    assert seen["cookie"] == "UIFID=U1; ttwid=t1"
    assert "FILE:" in capsys.readouterr().out


def test_run_douyin_worker_passes_cookie_env_and_returns_file(monkeypatch, tmp_path):
    import threading
    cap = _write_cookies(tmp_path, {
        "www.douyin.com": {"ts": 1, "jar": [
            {"name": "UIFID", "value": "U9", "domain": "douyin.com", "host_only": False, "expires": 0}]}})
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(cap))
    wfile = tmp_path / "worker_download.py"
    wfile.write_text("# stub\n", encoding="utf-8")
    monkeypatch.setattr(core, "WORKER_DOWNLOAD", str(wfile))
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "dy.mp4"
    fp.write_bytes(b"\x00" * 64)
    captured = {}

    def spawn(args, **kw):
        captured["env"] = dict(kw.get("env") or {})
        return _FakeProc(["LOG:开始", "PROGRESS:50.00", "FILE:%s\n" % fp], 0)

    monkeypatch.setattr(core, "_spawn_process", spawn)
    lines = []
    handled, ok, msg, path = core._run_douyin_worker("https://www.douyin.com/video/7121925069625937165",
                                                     str(out), lines.append, lambda p: None,
                                                     threading.Event(), None)
    assert handled is True and ok is True and path == str(fp)
    assert "UIFID=U9" in captured["env"].get("DY_DOUYIN_COOKIE", "")
    assert any("开始" in x for x in lines)
