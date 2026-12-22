# -*- coding: utf-8 -*-
"""v4.4.1 全盘复查回归：gzip 解压、斗鱼 WebEncrypt V1、花椒主页、京东 fragment、图集阈值等。"""
import gzip
import hashlib
import http.server
import json
import socketserver
import threading
import urllib.parse
import zlib

import pytest

import app_core as core
import browser_worker as bw
import extra_extractors as ex
import site_extractors as sx


class _Http:
    routes = []
    calls = []
    raw_bytes = None

    def __init__(self, headers=None, cookie="", proxy="", timeout=10.0, max_bytes=3_000_000, **kw):
        self.headers = dict(headers or {})
        self.cookie = cookie or ""
        self.proxy = proxy or ""
        self.cookies = {}

    def add_cookie(self, k, v):
        self.cookies[str(k)] = str(v)

    def cookie_string(self):
        return "; ".join("%s=%s" % kv for kv in self.cookies.items())

    def _resolve(self, method, url, body=None, headers=None):
        _Http.calls.append((method, url, body, dict(headers or {}), self.proxy))
        for pat, resp in _Http.routes:
            if pat.search(url):
                r = resp(method, url, body, headers) if callable(resp) else resp
                if isinstance(r, tuple):
                    return r
                if isinstance(r, (dict, list)):
                    return 200, url, json.dumps(r, ensure_ascii=False)
                if isinstance(r, bytes):
                    return 200, url, r.decode("utf-8", "replace")
                return 200, url, str(r)
        return 404, url, ""

    def get_text(self, url, headers=None, timeout=None, max_bytes=None):
        res = self._resolve("GET", url, headers=headers)
        return res[0], res[1], res[2]

    def get_json(self, url, headers=None, timeout=None, max_bytes=None):
        st, final, txt = self.get_text(url, headers=headers)
        try:
            return st, final, json.loads(txt) if isinstance(txt, str) else txt
        except Exception:
            return st, final, None

    def get_bytes(self, url, headers=None, timeout=None, max_bytes=None):
        res = self._resolve("GET", url, headers=headers)
        if _Http.raw_bytes is not None:
            return res[0], res[1], {}, _Http.raw_bytes
        return res[0], res[1], {}, str(res[2]).encode("utf-8", "replace")

    def post(self, url, body=b"", headers=None, timeout=None, max_bytes=None, form=None, json_body=None):
        payload = json_body if json_body is not None else form
        st, final, txt = self._resolve("POST", url, body=payload, headers=headers)
        return st, final, {}, str(txt).encode("utf-8", "replace")

    def post_json(self, url, json_body=None, headers=None, timeout=None, max_bytes=None):
        st, final, txt = self._resolve("POST", url, body=json_body, headers=headers)
        return st, json.loads(txt) if isinstance(txt, str) else txt


@pytest.fixture
def fake_http(monkeypatch):
    def _install(routes):
        _Http.routes = [(p if hasattr(p, "search") else __import__("re").compile(p), r) for p, r in routes]
        _Http.calls = []
        _Http.raw_bytes = None
        monkeypatch.setattr(sx, "_Http", _Http)
        return _Http
    return _install


def test_decompress_gzip_deflate_and_truncated():
    txt = b"<html><title>gzip ok</title></html>" * 20
    gz = gzip.compress(txt)
    class H:
        def __init__(self, v): self.v = v
        def get(self, k, default=None): return self.v if k == "Content-Encoding" else default
    assert sx._decompress_body(gz, H("gzip")) == txt
    assert bw._decode_http_body(gz, H("gzip")) == txt
    df = zlib.compress(txt)
    assert sx._decompress_body(df, H("deflate")) == txt
    # 截断的 gzip 流尽量返回已解出的文本前缀，而不是原样乱码
    partial = sx._decompress_body(gz[:10], H("gzip"))
    assert isinstance(partial, bytes)


def test_http_client_decompresses_gzip_and_deflate():
    text = "斗鱼压缩页面 OK " * 100

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def do_GET(self):
            if self.path == "/gzip":
                raw, enc = gzip.compress(text.encode("utf-8")), "gzip"
            elif self.path == "/deflate":
                raw, enc = zlib.compress(text.encode("utf-8")), "deflate"
            else:
                raw, enc = text.encode("utf-8"), "identity"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Encoding", enc)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = socketserver.TCPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        hc = sx._Http(timeout=5)
        for p in ("/gzip", "/deflate", "/plain"):
            st, _f, body = hc.get_text("http://127.0.0.1:%d%s" % (port, p), max_bytes=100_000)
            assert st == 200 and body == text
        body = bw._http_get_text("http://127.0.0.1:%d/gzip" % port, timeout=5)
        assert body == text
    finally:
        srv.shutdown()
        srv.server_close()


def test_douyu_v1_wechencrypt_signature(monkeypatch, fake_http):
    monkeypatch.setattr(ex.time, "time", lambda: 1700000000)
    key = {
        "key": "testkey123", "rand_str": "rand456", "enc_time": 2, "is_special": 0,
        "enc_data": "ENC_DATA", "expire_at": 9999999999,
    }
    routes = [
        (r"douyu\.com/betard/123456", {"room": {"nickname": "DY", "room_name": "Room", "show_status": 1}}),
        (r"websec/getEncryption\?did=did123", {"error": 0, "data": key}),
        (r"lapi/live/getH5PlayV1/123456", {"error": 0, "data": {
            "rtmp_url": "https://cdn.example/live", "rtmp_live": "abc.flv?token=1"}}),
    ]
    fh = fake_http(routes)
    ctx = sx._make_ctx("douyu", "dy_did=did123", None, "", 5, None)
    r = ex._live_douyu("https://www.douyu.com/123456", ctx)
    assert r["ok"] and r["flv"] == ["https://cdn.example/live/abc.flv?token=1"]
    post = [c for c in fh.calls if "getH5PlayV1" in c[1]][0][2]
    s = "rand456"
    for _ in range(2):
        s = hashlib.md5((s + "testkey123").encode()).hexdigest()
    auth = hashlib.md5((s + "testkey123" + "1234561700000000").encode()).hexdigest()
    assert post["auth"] == auth and post["tt"] == 1700000000 and post["enc_data"] == "ENC_DATA"
    assert post["ver"] == "Douyu_new" and post["did"] == "did123"


def test_douyu_v1_special_key_omits_rid_ts(monkeypatch, fake_http):
    monkeypatch.setattr(ex.time, "time", lambda: 1700000000)
    key = {"key": "K", "rand_str": "R", "enc_time": 0, "is_special": 1, "enc_data": "E"}
    fh = fake_http([
        (r"douyu\.com/betard/77", {"room": {"nickname": "N", "room_name": "T", "show_status": 1}}),
        (r"getEncryption", {"error": 0, "data": key}),
        (r"getH5PlayV1/77", {"error": 0, "data": {"rtmp_url": "https://c", "rtmp_live": "x.m3u8"}}),
    ])
    ctx = sx._make_ctx("douyu", "", None, "", 5, None)
    r = ex._live_douyu("https://www.douyu.com/77", ctx)
    assert r["ok"] and r["hls"] == ["https://c/x.m3u8"]
    post = [c for c in fh.calls if "getH5PlayV1" in c[1]][0][2]
    assert post["auth"] == hashlib.md5(b"RK").hexdigest()


def test_huajiao_anchor_homepage(fake_http):
    html = '<script>var feed = {"feed":{"sn":"SN1","title":"H Live","relateid":"L1"},' \
           '"author":{"nickname":"HA","uid":"U1"}};</script>'
    fh = fake_http([
        (r"webh\.huajiao\.com/User/getUserFeeds\?.*uid=U1", {"errno": 0, "data": {"feeds": [
            {"feed": {"sn": "SN1", "title": "H Live", "relateid": "L1"}}]}}),
        (r"huajiao\.com/user/U1", "<html><title>主播甲的主页</title></html>"),
        (r"huajiao\.com/l/U1", html),
        (r"live\.huajiao\.com/live/substream", {"data": {"h264_url": "https://cdn.example/h.flv"}}),
    ])
    ctx = sx._make_ctx("huajiao", "cookie=1", None, "", 5, None)
    r = ex._live_huajiao("https://www.huajiao.com/user/U1", ctx)
    assert r["ok"] and r["author"] == "主播甲" and r["flv"] == ["https://cdn.example/h.flv"]
    assert any("getUserFeeds" in c[1] for c in fh.calls)


def test_jd_fragment_survives_redirect_dropping_hash(monkeypatch, fake_http):
    monkeypatch.setattr(ex.time, "time", lambda: 1700000000)
    routes = [
        (r"api\.m\.jd\.com/client\.action\?.*liveId", {"data": {
            "status": 1, "h5VideoUrl": "https://cdn.example/jd.m3u8", "videoUrl": "https://cdn.example/jd.flv"}}),
        (r"lives\.jd\.com", (200, "https://lives.jd.com/", "<html></html>")),
    ]
    fake_http(routes)
    ctx = sx._make_ctx("jd", "", None, "", 5, None)
    r = ex._live_jd("https://lives.jd.com/#/12345?origin=0", ctx)
    assert r["ok"] and r["hls"] == ["https://cdn.example/jd.m3u8"]
    assert r["flv"] == ["https://cdn.example/jd.flv"] and r["author"] == "jd_12345"
    body = [c for c in _Http.calls if "client.action" in c[1]][0][1]
    assert "12345" in urllib.parse.unquote(body)


def test_kuaishou_malformed_multiresolution_does_not_crash(fake_http):
    page = '<script>window.__INITIAL_STATE__={"liveStream":{"playUrls":{"h264":' \
           '{"adaptationSet":{"representation":[{"url":"https://cdn.example/ks.m3u8"}]}}}}' \
           ',"gameInfo":{}};' \
           '(function(){var s;})();</script>'
    fake_http([
        (r"byUser", {"liveStream": {"living": True, "user": {"user_name": "KS"},
                                   "multiResolutionHlsPlayUrls": [None, {"urls": [None, {"url": 1}]}],
                                   "multiResolutionPlayUrls": [{"urls": "bad"}],
                                   "playUrls": {"h264": {}}}}),
        (r"live\.kuaishou\.com/u/abc", page),
    ])
    ctx = sx._make_ctx("kuaishou", "", None, "", 5, None)
    r = ex._live_kuaishou("https://live.kuaishou.com/u/abc", ctx)
    assert r["ok"] and r["hls"] == ["https://cdn.example/ks.m3u8"]


def test_flextv_collects_all_sources(fake_http):
    nxt = {"props": {"pageProps": {"channel": {"title": "T", "owner": {"nickname": "O", "loginId": "u"}}}}}
    fake_http([
        (r"tinglive\.com/channels/9/live", '<script id="__NEXT_DATA__">%s</script>' % json.dumps(nxt)),
        (r"tinglive\.com/api/channels/9/stream", {"sources": [
            {"url": "https://cdn.example/a.m3u8"}, {"url": "https://cdn.example/b.flv"},
            "bad", {"url": ""}]}),
    ])
    ctx = sx._make_ctx("flextv", "", None, "", 5, None)
    r = ex._live_flextv("https://www.ttinglive.com/channels/9/live", ctx)
    assert r["ok"] and "https://cdn.example/a.m3u8" in r["hls"]
    assert r["flv"] == ["https://cdn.example/b.flv"]


def test_popkontv_uses_partner_from_room(fake_http):
    room = {"props": {"pageProps": {"mcData": {"data": {
        "mc_signId": "9", "mc_castStartDate": 1700000000, "mc_isPrivate": 0,
        "castType": "c", "mcPartnerCode": "P-99999"}}}}}
    fh = fake_http([
        (r"popkontv\.com/live/view\?castId=9&partnerCode=", '<script id="__NEXT_DATA__">%s</script>' % json.dumps(room)),
        (r"castwatchonoffguest", {"data": {"castHlsUrl": "https://cdn.example/pop.m3u8"}}),
    ])
    ctx = sx._make_ctx("popkontv", "", None, "", 5, None)
    r = ex._live_popkontv("https://www.popkontv.com/live/view?mcid=9", ctx)
    assert r["ok"] and r["hls"] == ["https://cdn.example/pop.m3u8"]
    body = [c for c in fh.calls if "castwatchonoffguest" in c[1]][0][2]
    assert body["partnerCode"] == "P-99999" and body["castPartnerCode"] == "P-99999"


def test_weibo_non_dict_stream_info_returns_fail_not_exception(fake_http):
    fake_http([(r"weibo\.com/l/pc/anchor/live\?live_id=", {"data": {
        "user_info": {"name": "W"}, "item": {"status": 1, "desc": "x", "stream_info": "bad"}}})])
    ctx = sx._make_ctx("weibo", "", None, "", 5, None)
    r = ex._live_weibo("https://weibo.com/l/wblive/p/show/1022:2321321", ctx)
    assert isinstance(r, dict) and not r.get("ok")


def test_zhihu_video_slug_supported(fake_http):
    page = '<html><title>知乎视频</title><script>"videoId":"888"</script></html>'
    fake_http([
        (r"zhihu\.com/video/888", page),
        (r"lens\.zhihu\.com/api/v4/videos/888", {"playlist": {
            "HD": {"play_url": "https://cdn.example/zh.mp4", "format": ".mp4", "size": 12345}}}),
    ])
    ctx = sx._make_ctx("zhihu", "", None, "", 5, None)
    r = ex._ex_zhihu("https://www.zhihu.com/video/888", ctx)
    assert r["ok"] and r["entries"][0]["streams"][0]["url"] == "https://cdn.example/zh.mp4"


def test_kugou_live_url_disambiguation_and_page_candidate():
    assert sx.is_live_url("https://fanxing.kugou.com/12345") is True
    assert sx.is_live_url("https://www.kugou.com/live/12345") is True
    assert sx.is_live_url("https://www.kugou.com/song/abc.html") is False
    assert bw._page_live_candidate({"url": "https://www.miguvideo.com/channel/123"}) is True
    assert bw._page_live_candidate({"url": "https://www.miguvideo.com/match/123"}) is True
    assert bw._page_live_candidate({"url": "https://www.miguvideo.com/p/detail/1?liveid=2"}) is True
    assert bw._page_live_candidate({"url": "https://www.kugou.com/song/abc.html"}) is False


def test_url_should_use_upstream_covers_new_domestic_and_overseas():
    for u in ("https://www.douyu.com/123", "https://bbs.hupu.com/123.html",
              "https://www.tangdou.com/v123.html", "https://www.bigou.example.cn/x"):
        assert core._url_should_use_upstream(u) is False, u
    assert core._url_should_use_upstream("https://www.bigo.tv/12345") is True
    assert core._url_should_use_upstream("https://www.youtube.com/watch?v=x") is True


def test_repair_file_thresholds_allow_small_images_audio(tmp_path):
    jpg = tmp_path / "a.jpg"; jpg.write_bytes(b"\xff\xd8" + b"0" * 2000)
    mp3 = tmp_path / "a.mp3"; mp3.write_bytes(b"ID3" + b"0" * 10000)
    tiny = tmp_path / "tiny.jpg"; tiny.write_bytes(b"0" * 100)
    video = tmp_path / "a.mp4"; video.write_bytes(b"0" * 20000)
    assert bw._repair_file(str(jpg)) is True
    assert bw._repair_file(str(mp3)) is True
    assert bw._repair_file(str(tiny)) is False
    assert bw._repair_file(str(video)) is False


def test_taobao_live_url_priority_sorted(fake_http):
    j = {"ret": ["SUCCESS::调用成功"], "data": {
        "broadCaster": {"accountName": "TB"}, "streamStatus": "1", "title": "T",
        "liveUrlList": [
            {"definition": "ld", "url": "https://cdn.example/low.flv"},
            {"definition": "ud", "url": "https://cdn.example/high.flv"},
            {"newDefinition": "hd", "url": "https://cdn.example/mid.m3u8"},
        ]}}
    raw = ("mtopjsonp1(" + json.dumps(j) + ")").encode("utf-8")
    fake_http([(r"h5api\.m\.taobao\.com", (200, "x", {}, raw))])
    _Http.raw_bytes = raw
    ctx = sx._make_ctx("taobao", "_m_h5_tk=abc_123", None, "", 5, None)
    r = ex._live_taobao("https://huodong.m.taobao.com/act/live.html?id=12345", ctx)
    assert r["ok"] and r["flv"] == ["https://cdn.example/high.flv", "https://cdn.example/low.flv"]
    assert r["hls"] == ["https://cdn.example/mid.m3u8"]


def test_proxy_policy_overseas_uses_proxy_domestic_direct(fake_http):
    fh = fake_http([
        (r"eporner\.com/video-", "<html><title>EP</title></html>"),
        (r"douyu\.com/betard/123", {"room": {"nickname": "N", "room_name": "R", "show_status": 1}}),
    ])
    px = "http://127.0.0.1:7890"
    ctx_o = sx._make_ctx("eporner", "", None, px, 5, None)
    ex._ex_eporner("https://www.eporner.com/video-abc/test/", ctx_o)
    assert fh.calls and all(c[4] == px for c in fh.calls)
    fh.calls.clear()
    # v5.0.2：调用方按代理模式决定是否传上游；智能分流对国内站点传空串 -> 直连
    ctx_d_direct = sx._make_ctx("douyu", "", None, "", 5, None)
    ex._live_douyu("https://www.douyu.com/123", ctx_d_direct)
    assert fh.calls and all(c[4] == "" for c in fh.calls)
    fh.calls.clear()
    # 全部走上游：调用方对国内站点也传入上游 -> 提取器必须遵循，不再被旧逻辑强制改回直连
    ctx_d_up = sx._make_ctx("douyu", "", None, px, 5, None)
    ex._live_douyu("https://www.douyu.com/123", ctx_d_up)
    assert fh.calls and all(c[4] == px for c in fh.calls)
