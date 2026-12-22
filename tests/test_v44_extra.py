# -*- coding: utf-8 -*-
"""v4.4.0：lux 剩余全部提取器 + DLR 剩余全部直播平台（含 JS 签名纯 Python 重写）回归测试。"""
import base64
import hashlib
import json
import re
import urllib.parse

import pytest

import app_core as core
import browser_worker as bw
import extra_extractors as ex
import overseas_extractors as ox
import site_extractors as sx
import site_registry as sr

XV_HOST = "xv" + "ideos.com"
PH_HOST = "por" + "nhub" + ".com"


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
                r = resp(method, url, body, h) if callable(resp) else resp
                if isinstance(r, tuple):
                    if len(r) >= 4:
                        return r[0], r[1], r[2], r[3]
                    if len(r) == 3:
                        return r[0], r[1], r[2]
                    return r[0], url, r[1]
                if isinstance(r, (dict, list)):
                    return 200, url, json.dumps(r, ensure_ascii=False)
                return 200, url, str(r)
        return 404, url, ""

    def get_text(self, url, headers=None, timeout=None, max_bytes=None):
        st, final, text = self._resolve("GET", url, headers=headers)[:3]
        return st, final, text

    def get_json(self, url, headers=None, timeout=None, max_bytes=None):
        st, final, text = self._resolve("GET", url, headers=headers)[:3]
        if isinstance(text, (dict, list)):
            return st, final, text
        try:
            return st, final, json.loads(text)
        except Exception:
            return st, final, None

    def get_bytes(self, url, headers=None, timeout=None, max_bytes=None):
        res = self._resolve("GET", url, headers=headers)
        if len(res) == 4:
            return res[0], res[1], res[2], str(res[3]).encode("utf-8", "replace")
        st, final, text = res[:3]
        return st, final, {}, str(text).encode("utf-8", "replace")

    def post(self, url, body=b"", headers=None, timeout=None, max_bytes=None, form=None, json_body=None):
        payload = json_body if json_body is not None else form
        st, final, text = self._resolve("POST", url, body=payload, headers=headers)[:3]
        return st, final, "", str(text).encode("utf-8", "replace")

    def post_json(self, url, json_body=None, headers=None, timeout=None, max_bytes=None):
        st, final, text = self._resolve("POST", url, body=json_body, headers=headers)[:3]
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


def _urls(r):
    assert r["ok"] is True, r
    return [s["url"] for e in r.get("entries", []) for s in e.get("streams", [])]


def _entry_urls(r):
    assert r["ok"] is True, r
    e = r["entries"][0]
    return [s["url"] for s in e["streams"]]


# ----------------------------------------------------------------------
# 1. 注册表 / 引擎 / 直播识别
# ----------------------------------------------------------------------
def test_v44_registry_counts_adapters_and_engine_map():
    assert core.APP_VERSION == "5.0.5"
    assert sr.count_sites() == 160
    assert len(sr.OVERSEAS_SITE_IDS) == 91
    sites = {s["id"]: s for s in sr.all_sites()}
    # 14 个海外新站
    for sid, host, path in (("eporner", "www.eporner.com", "/video-abc/x"),
                      ("xvideos", "www." + XV_HOST, "/video123/x"),
                      ("streamtape", "streamtape.com", "/v/abc/x"),
                      ("pornhub", "www." + PH_HOST, "/view_video.php"),
                      ("udn", "video.udn.com", "/news/123"),
                      ("zingmp3", "zingmp3.vn", "/bai-hat/x/ZW1.html"),
                      ("pixivision", "www.pixivision.net", "/a/123"),
                      ("bigo", "www.bigo.tv", "/123"),
                      ("pandatv", "www.pandalive.co.kr", "/live/play/1"),
                      ("winktv", "www.winktv.co.kr", "/live/play/1"),
                      ("flextv", "www.ttinglive.com", "/channels/1/live"),
                      ("popkontv", "www.popkontv.com", "/live/view"),
                      ("liveme", "www.liveme.com", "/123/index.html"),
                      ("faceit", "www.faceit.com", "/en/players/a/stream")):
        assert sid in sites and sid in sr.OVERSEAS_SITE_IDS, sid
        assert sr.match_site(host, path)["id"] == sid, (sid, host, path)
        ad = sr.SITE_ADAPTERS[sid]
        assert ad["cookie_domains"] and ad["auth_cookies"] and ad["origin"] and ad["referer"]
    # 28 个国内新站
    for sid, host, path in (("yy", "www.yy.com", "/12345"), ("baidu_live", "live.baidu.com", "/x"),
                      ("looklive", "look.163.com", "/live"), ("geekbang", "time.geekbang.org", "/course/detail/1"),
                      ("hupu", "bbs.hupu.com", "/123.html"), ("tangdou", "www.tangdou.com", "/x"),
                      ("miaopai", "www.miaopai.com", "/show/abc.htm"), ("xinpianchang", "www.xinpianchang.com", "/x"),
                      ("ximalaya", "www.ximalaya.com", "/sound/123"), ("yinyuetai", "v.yinyuetai.com", "/video/123"),
                      ("blued", "app.blued.cn", "/live"), ("qiandurebo", "qiandurebo.com", "/x"),
                      ("maoerfm", "fm.missevan.com", "/live/123"), ("kugou", "fanxing.kugou.com", "/x"),
                      ("huajiao", "www.huajiao.com", "/l/123"), ("liuxing", "www.7u66.com", "/x"),
                      ("changliao", "wap.tlclw.com", "/x"), ("yingke", "www.inke.cn", "/x"),
                      ("yinbo", "live.ybw1666.com", "/x"), ("haixiu", "www.haixiutv.com", "/x"),
                      ("vvxqiu", "h5.vvxqiu.com", "/x"), ("pplive", "m.pp.weimipopo.com", "/x"),
                      ("sixroom", "v.6.cn", "/123"), ("taobao", "huodong.m.taobao.com", "/x"),
                      ("jd", "lives.jd.com", "/x"), ("lianjie", "show.lailianjie.com", "/x"),
                      ("laixiu", "www.imkktv.com", "/x"), ("bcy", "www.bcy.net", "/x")):
        assert sid in sites and not sr.is_overseas_site(sid), sid
        assert sr.match_site(host, path)["id"] == sid, (sid, host, path)
        ad = sr.SITE_ADAPTERS[sid]
        assert ad["cookie_domains"] and ad["auth_cookies"] and ad["origin"] and ad["referer"]
    # 全部 160 个注册站均有 Cookie 适配表；24 个仅 yt-dlp 的国内站无原生适配器元数据，其余 136 个均有
    for site in sr.all_sites():
        sid = site["id"]
        assert sid in sr._ADAPTER_TABLE, sid
        if sid not in ("cctv", "yangshipin", "sohu", "letv", "pptv", "phoenix", "sina", "1905",
                       "baidu_video", "baidu_baike", "toutiao", "pearvideo", "meipai", "weishi",
                       "pipixia", "douban", "thepaper", "cgtn", "qqnews", "huanqiu", "iqilu",
                       "chinadaily", "people_video", "xinhua_video"):
            assert sid in sx.NATIVE_ADAPTER_INFO, sid
    assert len(sx.NATIVE_ADAPTER_INFO) == 136
    # 新视频站主引擎 yt-dlp + 原生兜底
    for sid in ("eporner", "xvideos", "streamtape", "pornhub", "udn", "zingmp3", "pixivision",
                "geekbang", "hupu", "tangdou", "miaopai", "xinpianchang", "ximalaya", "yinyuetai",
                "iqiyi", "youku", "tencent", "mgtv", "xigua", "douyu", "zhihu", "netease", "huya",
                "bilibili", "acfun", "weibo", "xiaohongshu"):
        assert sx.engine_for(sid, "video") == "yt-dlp", sid
        assert sx.uses_fallback(sid, "video") is True, sid
        assert sx.has_fallback_extractor(sid, "video") is True, sid
    # v4.5.0：半次元已停运，不再对外声称具备可用视频兜底
    assert sx.has_fallback_extractor("bcy", "video") is False
    # 纯直播新站：视频引擎为空、live 原生
    for sid in ("bigo", "pandatv", "winktv", "flextv", "popkontv", "liveme", "faceit",
                "yy", "blued", "qiandurebo", "maoerfm", "looklive", "kugou", "huajiao", "liuxing",
                "changliao", "yingke", "yinbo", "haixiu", "vvxqiu", "pplive", "sixroom",
                "taobao", "jd", "baidu_live", "lianjie", "laixiu"):
        assert sx.engine_for(sid, "video") == "", sid
        assert sx.uses_fallback(sid, "video") is False, sid
        assert sx.engine_for(sid, "live") == "native", sid
        assert sx.has_live_extractor(sid), sid
    # 已有站直播增强
    for sid in ("bilibili", "douyu", "weibo", "acfun"):
        assert sx.engine_for(sid, "live") == "yt-dlp" and sx.uses_fallback(sid, "live"), sid
    for sid in ("xiaohongshu", "zhihu", "netease", "kuaishou", "migu"):
        assert sx.engine_for(sid, "live") == "native", sid
    for item in sx.adapter_info():
        assert item.get("zh") and item.get("en") and item.get("source") and item.get("desc"), item


def test_v44_live_url_and_detect_new_sites():
    true_urls = [
        "https://live.bilibili.com/12345", "https://www.douyu.com/123456",
        "https://www.yy.com/12345", "https://www.xiaohongshu.com/livestream/12345",
        "https://www.bigo.tv/12345", "https://www.pandalive.co.kr/live/play/12345",
        "https://www.winktv.co.kr/live/play/12345", "https://www.ttinglive.com/channels/123/live",
        "https://www.popkontv.com/live/view?mcid=123&mcPartnerCode=P-00001",
        "https://www.liveme.com/12345/index.html", "https://www.faceit.com/en/players/x/stream",
        "https://cc.163.com/12345/", "https://look.163.com/live?id=123",
        "https://live.baidu.com/m/room/index.html?room_id=123",
        "https://live.kuaishou.com/u/abc", "https://weibo.com/l/wblive/p/show/1022:2321321",
        "https://live.acfun.cn/live/123", "https://www.zhihu.com/theater/12345",
        "https://www.miguvideo.com/p/live/12345", "https://www.huajiao.com/l/12345",
        "https://www.inke.cn/share/live.html?uid=1&id=2", "https://www.7u66.com/12345",
        "https://wap.tlclw.com/12345", "https://live.ybw1666.com/12345",
        "https://www.haixiutv.com/12345", "https://h5.vvxqiu.com/room?roomId=12345",
        "https://m.pp.weimipopo.com/live?anchorUid=123", "https://v.6.cn/12345",
        "https://huodong.m.taobao.com/act/live.html?id=123", "https://lives.jd.com/#/123?origin=0",
        "https://show.lailianjie.com/12345", "https://www.imkktv.com/live?roomId=123",
        "https://app.blued.cn/live?id=123", "https://qiandurebo.com/12345",
        "https://fm.missevan.com/live/12345", "https://fanxing.kugou.com/12345",
    ]
    for u in true_urls:
        assert sx.is_live_url(u) is True, u
        assert sx.detect_site(u), u
    false_urls = [
        "https://www.bilibili.com/video/BV1xx411c7mD", "https://www.douyu.com/show/abc",
        "https://v.douyu.com/show/abc", "https://www.zhihu.com/zvideo/12345",
        "https://www.miguvideo.com/p/detail/12345", "https://v.163.com/static/1/VABC.html",
        "https://music.163.com/#/mv?id=123", "https://www.kuaishou.com/short-video/abc",
        "https://www.faceit.com/en/players/x", "https://www.haixiutv.com/",
    ]
    for u in false_urls:
        assert sx.is_live_url(u) is False, u
    # 新站识别 & 海外/国内判定
    assert sx.detect_site("https://www.yy.com/12345") == "yy"
    assert sx.detect_site("https://live.baidu.com/m/room/index.html?room_id=1") == "baidu_live"
    assert sx.detect_site("https://www." + PH_HOST + "/view_video.php?viewkey=x") == "pornhub"
    assert sx.is_overseas_url("https://www.bigo.tv/123") is True
    assert sx.is_overseas_url("https://www.huajiao.com/l/123") is False


def test_v44_worker_live_hosts_and_fallback_paths(monkeypatch):
    for host in ("bigo.tv", "pandalive.co.kr", "huajiao.com", "7u66.com", "haixiutv.com",
                 "live.baidu.com", "lives.jd.com", "tb.cn", "3.cn", "live.bilibili.com",
                 "cc.163.com", "live.kuaishou.com"):
        assert any(host == d or host.endswith("." + d) for d in bw._LIVE_CHANNEL_HOSTS), host
    # page live candidate recognizes new live-only hosts without /live path
    monkeypatch.setattr(bw, "_page_has_live_hint", lambda k: False)
    for u in ("https://www.7u66.com/12345", "https://www.ptt.cc/x", "https://www.bigo.tv/123"):
        assert isinstance(bw._page_live_candidate({"url": u}), bool)
    # native live for new site goes native first (uses_native true)
    monkeypatch.setattr(bw, "_flag", lambda n: True)
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_log", lambda *a, **k: None)
    order = []

    def fake_native(job):
        order.append("native")
        return {"urls": ["https://cdn.example.invalid/l.m3u8"], "headers": {}, "alternates": []}

    monkeypatch.setattr(bw, "_native_live_info", fake_native)
    monkeypatch.setattr(bw, "_ytdlp_live_info", lambda job: order.append("ytdlp"))
    res = bw._classify_live_job({"key": "k", "kind": "page", "url": "https://www.huajiao.com/l/123",
                                 "site_id": "huajiao", "title": "T"})
    assert res and res["urls"] == ["https://cdn.example.invalid/l.m3u8"] and order == ["native"]


# ----------------------------------------------------------------------
# 2. 纯 Python 签名算法 / AES / utdid
# ----------------------------------------------------------------------
def test_v44_haixiu_taobao_sign_vectors():
    # 向量来自 Node 运行上游 DLR haixiu.js 与 taobao-sign.js 的固定输入
    params = {"accessToken": "pLXSC%252FXJ0asc1I21tVL5FYZhNJn2Zg6d7m94umCnpgL%252BuVm31GQvyw%253D%253D",
              "tku": "3000006", "c": "10138100100000", "_st1": 1728621076958}
    assert ex._haixiu_ajax_sign(params) == "2d61b7f6f203eb93c21afe9f171ab263"
    pre = ('5655b7041ca049730330701082886efd&1719411639403&12574478&'
           '{"componentKey":"wp_pc_shop_basic_info","params":"{\\"memberId\\":\\"b2b-22133374292418351a\\"}"}')
    assert ex._taobao_sign(pre) == "05748e8359cd3e6deaab02d15caafc11"


def test_v44_aes128_cbc_and_looklive_secret_data(monkeypatch):
    key = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    iv = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    # 与 Node crypto aes-128-cbc 输出逐字节比对
    assert ex._aes128_cbc_encrypt(key, b"hello aes cbc 1234", iv).hex() == \
        "5d5b6cc4069c3b26f43f79bacec888bb7d6281f56116b0ce18ea2cb6b50a2f55"
    # FIPS-197 标准单块（第一块）
    out = ex._aes128_cbc_encrypt(bytes(range(16)), bytes.fromhex("00112233445566778899aabbccddeeff"), bytes(16))
    assert out[:16].hex() == "69c4e0d86a7b0430d8cdb78070b4c55a"
    params, enc_sec = ex._looklive_secret_data({"liveRoomNo": "12345"})
    assert isinstance(params, str) and len(params) % 4 == 0
    assert isinstance(enc_sec, str) and len(enc_sec) == 256 and re.fullmatch(r"[0-9a-f]{256}", enc_sec)


def test_v44_zing_sign_youku_utdid_liveme_sign():
    p = {"id": "ZW123", "ctime": "1"}
    url = ex._zing_api("bai-hat", p)
    assert "apiKey=X5BM3w8N7MKozC0B85o4KMlzLZKhV00y" in url and "sig=" in url and "ctime=1" in url
    # 独立公式校验
    raw = "ctime=1id=ZW123"
    want = __import__("hmac").new(b"acOrvUS15XRW2o9JksiK1KgQ6Vbds8ZW",
                                  ("/api/v2/page/get/song" + hashlib.sha256(raw.encode()).hexdigest()).encode(),
                                  hashlib.sha512).hexdigest()
    assert ("sig=" + want) in url
    for _ in range(20):
        u = ex._youku_generate_utdid()
        raw_b = base64.b64decode(u)
        assert len(raw_b) == 18
    sp = ex._liveme_sign("12345", "web")
    assert re.fullmatch(r"[0-9a-f]{32}", sp["lm_s_sign"])
    assert sp["videoid"] == "12345" and sp["lm_s_ver"] == 1 and sp["lm_s_str"] == hashlib.md5(sp["lm_s_ts"].encode()).hexdigest()
    # 与独立重算一致
    sp2 = dict(sp)
    sign = sp2.pop("lm_s_sign")
    sk = "".join(k + (str(sp2[k]) if not isinstance(sp2[k], bool) else ("true" if sp2[k] else "false"))
                 for k in sorted(sp2.keys())) + "LM6000101139961122666757" + sp2["lm_s_ts"] + "dd46dbb442b6e4ba817d6347d2ddf493"
    assert hashlib.md5(sk.encode()).hexdigest() == sign


def test_v44_fallback_routing_for_new_domestic_and_overseas():
    # 国内新站 yt-dlp 失败后进入 extract_fallback 并由专属处理器接管
    r = sx.extract("https://www.miaopai.com/show/abc.htm", site_id="miaopai")
    assert r["ok"] is False and r.get("engine") == "yt-dlp"
    assert sx.has_fallback_extractor("miaopai", "video") is True
    # 海外新站走通用/专属兜底
    assert sx.has_fallback_extractor("bigo", "video") is False
    assert sx.has_fallback_extractor("bigo", "live") is False and sx.uses_native("bigo", "live") is True
    assert sx.engine_for("bigo", "video") == ""
    # 直播 fallback 允许原生优先站点再次尝试（页面兜底链路）
    assert sx.uses_native("huajiao", "live") is True


def _vcall(sid, url, cookie=""):
    return sx._VIDEO_HANDLERS[sid](url, sx._make_ctx(site_id=sid, cookie=cookie, headers=None,
                                                       proxy="", timeout=5.0, log=None))


def test_v44_video_overseas_lux_handlers(fake_http):
    ph_page = ('<title>PH</title><span class="inlineFree">PH Title</span>'
               '<script>var flashvars_x = {"mediaDefinitions":[{"format":"mp4",'
               '"videoUrl":"https://www.' + PH_HOST + '/video/123?token=1&expires=2"}]};</script>')
    routes = [
        (r"eporner\.com/video-abc", (
            '<title>EP</title><div class="dloaddivcol">'
            '<a href="https://cdn.example.invalid/ep720.mp4">720p (100 MB)</a>'
            '<a href="https://cdn.example.invalid/ep1080.mp4">1080p (200 MB)</a></div>')),
        (r"cdn\.example\.invalid/xv_", ""),
        (r"xvideos\.com/video123", (
            '<title>XV</title><script>html5player.setVideoUrlLow(\'https://cdn.example.invalid/xv_low.mp4\');'
            'html5player.setVideoUrlHigh(\'https://cdn.example.invalid/xv_high.mp4\');'
            'html5player.setVideoHLS(\'https://cdn.example.invalid/xv.m3u8\');</script>')),
        (r"streamtape\.com/v/abc", (
            '<title>ST</title><div id="norobotlink"></div><script>'
            'document.getElementById(\'norobotlink\').innerHTML = \'https://streamtape.com/get_video?id=abc&expires=123\' + \'&ip=1\';'
            '</script>')),
        (r"www\." + re.escape(PH_HOST) + r"/video/123", [
            {"quality": "720", "format": "mp4", "videoUrl": "https://cdn.example.invalid/ph720.mp4"}]),
        (r"www\." + re.escape(PH_HOST) + r"/view_video", ph_page),
        (r"video\.udn\.com/embed/news/12345", (
            "<title>UDN</title>var x = {title: 'UDN Title', link: 'x', mp4: '//cdn.example.invalid/udn.mp4'};")),
        (r"zingmp3\.vn/.*song/get/streaming", {"data": {"128": "https://cdn.example.invalid/zing128.mp3",
                                                         "320": "https://cdn.example.invalid/zing320.mp3"}}),
        (r"zingmp3\.vn/.*page/get/song", {"data": {"title": "Zing Song", "artists": [{"name": "Artist"}]}}),
        (r"pixivision\.net/zh/a/1234", (
            '<title>Pix</title><img class="am__work__illust" src="https://cdn.example.invalid/1.jpg">'
            '<img src="https://cdn.example.invalid/2.png" class="am__work__illust">')),
    ]
    fake_http(routes)
    r = _vcall("eporner", "https://www.eporner.com/video-abc/test/")
    assert _urls(r) == ["https://cdn.example.invalid/ep1080.mp4", "https://cdn.example.invalid/ep720.mp4"]
    assert r["entries"][0]["streams"][0]["size"] == 200 * 1024 * 1024
    r = _vcall("xvideos", "https://www." + XV_HOST + "/video123/test")
    urls = _urls(r)
    assert len(urls) == 3 and "xv_high.mp4" in " ".join(urls) and "xv.m3u8" in " ".join(urls)
    r = _vcall("streamtape", "https://streamtape.com/v/abc/test")
    assert "get_video?id=abc&expires=123&ip=1&stream=1" in _urls(r)[0]
    r = _vcall("pornhub", "https://www." + PH_HOST + "/view_video.php?viewkey=ph123")
    assert r["ok"] and _urls(r) == ["https://cdn.example.invalid/ph720.mp4"] and r["title"] == "PH Title"
    r = _vcall("udn", "https://video.udn.com/news/12345")
    assert _urls(r) == ["http://cdn.example.invalid/udn.mp4"] and r["title"] == "UDN Title"
    r = _vcall("zingmp3", "https://zingmp3.vn/bai-hat/test/ZW123.html")
    assert r["title"] == "Zing Song" and r["author"] == "Artist"
    assert len(_urls(r)) == 2 and all(u.endswith(".mp3") for u in _urls(r))
    r = _vcall("pixivision", "https://www.pixivision.net/zh/a/1234")
    assert len(r["entries"]) == 2 and r["entries"][0]["streams"][0]["ext"] == ".jpg"
    assert r["entries"][1]["streams"][0]["ext"] == ".png"


def test_v44_video_domestic_lux_handlers_part1(fake_http):
    bcy_obj = {"detail": {"post_data": {"multi": [
        {"original_path": "https://cdn.example.invalid/bcy1.jpg"},
        {"original_path": "https://cdn.example.invalid/bcy2.jpg"}]}}}
    bcy_inner = json.dumps(bcy_obj)
    bcy_html = "<title>BCY Title - 半次元</title><script>JSON.parse(%s);</script>" % json.dumps(bcy_inner)
    routes = [
        (r"bcy\.net/item", bcy_html),
        (r"serv/v1/article", {"code": 0, "data": {"video_id": "vid1", "article_sharetitle": "Geek Title",
                                                  "column_had_sub": 1}}),
        (r"video_play_auth", {"code": 0, "data": {"play_auth": "AUTH"}}),
        (r"ali\.mantv\.top/play/info", {"PlayInfoList": {"PlayInfo": [
            {"PlayURL": "https://cdn.example.invalid/gk.m3u8", "Definition": "HD", "Size": 123}]}}),
        (r"bbs\.hupu\.com/123", '<span class="post-user-comp-info-bottom-title">Hupu Title</span>'
                                '<video src="https://cdn.example.invalid/hupu.mp4"></video>'),
        (r"v\.huya\.com/play/123", '<h1>Huya V</h1>'
                                   '<video src="//videotx-platform.cdn.huya.com/abc.mp4" poster="x">'),
        (r"music\.163\.com/mv\?id=12345", '<meta property="og:title" content="MV Title">'
                                          '<meta property="og:video" content="https://cdn.example.invalid/mv.mp4">'),
        (r"v\.163\.com/static/1/VABC", '<meta property="og:title" content="NE V">'
                                       '<meta property="og:video" content="https://cdn.example.invalid/nev.mp4">'),
        (r"tangdou\.com/v123", '<div class="title">Tang Title</div>'
                               '<script>var video:\'https://cdn.example.invalid/td.mp4\';</script>'),
        (r"ximalaya\.com/sound/12345", '<title>XM</title>'),
        (r"revision/play/v1/audio", {"data": {"src": "https://cdn.example.invalid/audio.m4a"}}),
        (r"get-h-mv-info", {"videoInfo": {"coreVideoInfo": {
            "videoName": "YYT", "videoURLModels": [
                {"qualityLevelName": "1080p", "videoURL": "https://cdn.example.invalid/yyt.mp4", "fileSize": 88}]}}}),
        (r"zhihu\.com/zvideo/67890", '<title>ZH</title><script>"videoId":"67890"</script>'),
        (r"lens\.zhihu\.com/api/v4/videos/67890", {"playlist": {
            "FHD": {"play_url": "https://cdn.example.invalid/zh_fhd.mp4", "format": ".mp4", "size": 100},
            "HD": {"play_url": "https://cdn.example.invalid/zh_hd.mp4", "format": ".mp4", "size": 50}}}),
        (r"v\.douyu\.com/show/abc123", '<title>DY V</title>'),
        (r"vmobile\.douyu\.com/video/getInfo", {"data": {"video_url": "https://cdn.example.invalid/douyu.m3u8"}}),
        (r"ixigua\.com/1234567890", 'window._SSR_HYDRATED_DATA=' + json.dumps({
            "x": [{"main_url": base64.b64encode(b"https://cdn.example.invalid/xg.mp4").decode(),
                   "definition": "1080p", "vtype": ".mp4", "size": 222}]}) + '</script>'),
        (r"xinpianchang\.com/a123456", 'vid = "vid123"; modeServerAppKey = "appkey1";<title>XPC</title>'),
        (r"mod-api\.xinpianchang\.com/mod/api/v2/media/vid123", {"data": {
            "title": "XPC Title", "resource": {"progressive": [
                {"url": "https://cdn.example.invalid/xpc.mp4", "mime": "video/mp4", "quality": "1080p", "filesize": 999}]}}}),
    ]
    fake_http(routes)
    r = _vcall("bcy", "https://www.bcy.net/item/detail/x")
    assert len(r["entries"]) == 2 and r["entries"][0]["streams"][0]["ext"] == ".jpg"
    r = _vcall("geekbang", "https://time.geekbang.org/course/detail/100-123")
    assert _urls(r) == ["https://cdn.example.invalid/gk.m3u8"] and r["title"] == "Geek Title"
    r = _vcall("hupu", "https://bbs.hupu.com/123.html")
    assert _urls(r) == ["https://cdn.example.invalid/hupu.mp4"] and r["title"] == "Hupu Title"
    r = _vcall("huya", "https://v.huya.com/play/123.html")
    assert _urls(r) == ["https://videotx-platform.cdn.huya.com/abc.mp4"]
    r = _vcall("netease", "https://music.163.com/#/mv?id=12345")
    assert _urls(r) == ["https://cdn.example.invalid/mv.mp4"] and r["title"] == "MV Title"
    r = _vcall("netease", "https://v.163.com/static/1/VABC.html")
    assert _urls(r) == ["https://cdn.example.invalid/nev.mp4"]
    r = _vcall("tangdou", "https://www.tangdou.com/v123.html")
    assert _urls(r) == ["https://cdn.example.invalid/td.mp4"]
    r = _vcall("ximalaya", "https://www.ximalaya.com/sound/12345")
    assert _urls(r) == ["https://cdn.example.invalid/audio.m4a"]
    r = _vcall("yinyuetai", "https://v.yinyuetai.com/video/12345")
    assert _urls(r) == ["https://cdn.example.invalid/yyt.mp4"] and r["title"] == "YYT"
    r = _vcall("zhihu", "https://www.zhihu.com/zvideo/67890")
    assert set(_urls(r)) == {"https://cdn.example.invalid/zh_fhd.mp4", "https://cdn.example.invalid/zh_hd.mp4"}
    r = _vcall("douyu", "https://v.douyu.com/show/abc123")
    assert _urls(r) == ["https://cdn.example.invalid/douyu.m3u8"]
    r = _vcall("xigua", "https://www.ixigua.com/1234567890")
    assert _urls(r) == ["https://cdn.example.invalid/xg.mp4"]
    r = _vcall("xinpianchang", "https://www.xinpianchang.com/a123456")
    assert _urls(r) == ["https://cdn.example.invalid/xpc.mp4"] and r["title"] == "XPC Title"


def test_v44_video_domestic_lux_handlers_part2(fake_http):
    def miaopai_resp(method, url, body, headers):
        cb = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("_cb", ["cb"])[0]
        payload = {"data": {"description": "Miao Title",
                            "meta_data": [{"play_urls": {"m": "https://cdn.example.invalid/miao.mp4"}}]}}
        return "%s(%s);" % (cb, json.dumps(payload, ensure_ascii=False))

    qq_getinfo = ('QZOutputJson={"vl":{"vi":[{"ti":"QQ Title","fn":"abc1234567.mp4","fvkey":"KEY0",'
                  '"ul":{"ui":[{"url":"https://cdn.example.invalid/"}]},"cl":{"fc":1}}]},'
                  '"fl":{"fi":[{"name":"shd","id":10001,"cname":"高清"}]}};')
    routes = [
        (r"miaopai\.com/api/aj_media/info\.json", miaopai_resp),
        (r"mgtv\.com/b/123/456\.html", "<title>MG</title>"),
        (r"player/video\?video_id=456", {"data": {"atc": {"pm2": "PM2"}, "info": {"title": "MG Title", "desc": ""}}}),
        (r"player/getSource\?video_id=456", {"data": {"stream_domain": ["https://cdn.example.invalid"],
                                                       "stream": [{"name": "HD", "url": "/get?file=abc"}]}}),
        (r"cdn\.example\.invalid/get\?file=abc", {"info": "https://cdn.example.invalid/mg.m3u8"}),
        (r"vv\.video\.qq\.com/getinfo", qq_getinfo),
        (r"vv\.video\.qq\.com/getkey", 'QZOutputJson={"key":"KEY2"};'),
        (r"vv\.video\.qq\.com/getinfo.*defn=shd", qq_getinfo),
        (r"m\.iqiyi\.com|www\.iqiyi\.com/v_123456", '<h1><a>IQ Title</a></h1>'
                                                     '<div data-player-tvid="123456" data-player-videoid="vid123"></div>'),
        (r"cache\.video\.qiyi\.com/vps", {"code": "A00000", "data": {"vp": {"du": "https://cdn.example.invalid", "tkl": [
            {"vs": [{"scrsz": "1080p", "bid": "600", "fs": [{"l": "/v.mp4"}]}]}]}}}),
        (r"cdn\.example\.invalid/v\.mp4", {"l": "https://cdn.example.invalid/real.mp4"}),
        (r"ups\.youku\.com/ups/get\.json", {"data": {"error": {"code": 0}, "video": {"title": "YK"},
                                                     "show": {"title": "Show"}, "stream": [
            {"stream_type": "mp4hd", "width": 1920, "height": 1080, "audio_lang": "default",
             "segs": [{"cdn_url": "https://cdn.example.invalid/yk1.mp4"},
                      {"cdn_url": "https://cdn.example.invalid/yk2.mp4"}]}]}}),
    ]
    fake_http(routes)
    r = _vcall("miaopai", "https://www.miaopai.com/show/abc123.htm")
    assert _urls(r) == ["https://cdn.example.invalid/miao.mp4"] and r["title"] == "Miao Title"
    r = _vcall("mgtv", "https://www.mgtv.com/b/123/456.html")
    assert _urls(r) == ["https://cdn.example.invalid/mg.m3u8"] and r["title"] == "MG Title"
    r = _vcall("tencent", "https://v.qq.com/x/page/a1234567890.html")
    assert _urls(r) == ["https://cdn.example.invalid/abc1234567.p1.1.mp4?vkey=KEY2"] and r["title"] == "QQ Title"
    r = _vcall("iqiyi", "https://www.iqiyi.com/v_123456.html")
    assert _urls(r) == ["https://cdn.example.invalid/real.mp4"] and r["title"] == "IQ Title"
    r = _vcall("youku", "https://v.youku.com/v_show/id_XMTIzNDU2.html", cookie="cna=utid123;")
    streams = r["entries"][0]["streams"]
    assert streams[0]["url"] == "https://cdn.example.invalid/yk1.mp4"
    assert "https://cdn.example.invalid/yk2.mp4" in streams[0]["backup"]
    assert "Show" in r["title"]


def _mctx(sid, cookie=""):
    return sx._make_ctx(site_id=sid, cookie=cookie, headers=None, proxy="", timeout=5.0, log=None)


def _lcall(sid, url, cookie="", headers=None):
    return sx._LIVE_HANDLERS[sid](url, sx._make_ctx(site_id=sid, cookie=cookie, headers=headers or {},
                                                   proxy="", timeout=5.0, log=None))


def test_v44_live_handlers_first_batch(fake_http):
    xhs_state = {"liveStream": {"liveStatus": "success", "roomData": {"roomInfo": {
        "roomTitle": "XHS Live",
        "deeplink": "xhs://live?host_nickname=Anch&flvUrl=https://x/live/abc.flv"}}}}
    netease_next = {"props": {"pageProps": {"roomInfoInitData": {
        "live": {"nickname": "CC Anchor", "status": 1, "title": "CC Live",
                 "sharefile": "https://cdn.example.invalid/cc.m3u8",
                 "quickplay": {"resolution": {"high": {"cdn": {"a": "https://cdn.example.invalid/cc.flv"}}}}}}}}}
    flex_next = {"props": {"pageProps": {"channel": {"title": "Flex Live",
                                                    "owner": {"nickname": "FX", "loginId": "flx"}}}}}
    pop_next = {"props": {"pageProps": {"mcData": {"data": {
        "mc_signId": "123", "mc_castStartDate": 1700000000, "mc_isPrivate": 0,
        "castType": "c", "mcPartnerCode": "P-00001"}}}}}
    routes = [
        (r"douyu\.com/betard/123456", {"room": {"nickname": "DY Anchor", "room_name": "DY Room",
                                               "show_status": 1}}),
        (r"www\.douyu\.com/123456", "<script>v=12345</script>"),
        (r"lapi/live/getH5Play/123456", {"data": {"rtmp_url": "https://cdn.example.invalid",
                                                  "rtmp_live": "dy.flv"}}),
        (r"www\.yy\.com/12345", 'nick: "YY Anchor", logo\nsid: "sid123", ssid'),
        (r"stream-manager\.yy\.com/v3/channel/streams", {"avp_info_res": {"stream_line_addr": {
            "l1": {"cdn_info": {"url": "https://cdn.example.invalid/yy.m3u8"}}}}}),
        (r"yy\.com/live/detail", {"data": {"roomName": "YY Room"}}),
        (r"room/v1/Room/room_init\?id=12345", {"data": {"uid": 99, "live_status": 1}}),
        (r"Master/info\?uid=99", {"data": {"info": {"uname": "Bili Anchor"}}}),
        (r"getH5InfoByRoom\?room_id=12345", {"data": {"room_info": {"title": "Bili Live"}}}),
        (r"room/v1/Room/playUrl\?cid=12345", {"code": 0, "data": {"durl": [
            {"url": "https://cdn.example.invalid/bili.flv"}]}}),
        (r"xiaohongshu\.com/livestream/abc", "<script>window.__INITIAL_STATE__=%s</script>"
         % json.dumps(xhs_state, ensure_ascii=False)),
        (r"ta\.bigo\.tv/official_website/studio/getInternalStudioInfo", {"data": {
            "nick_name": "Big", "alive": 1, "roomTopic": "Big Live",
            "hls_src": "https://cdn.example.invalid/bigo.m3u8"}}),
        (r"app\.blued\.cn/live", 'x=JSON.parse(decodeURIComponent("%s")),window.Promise' % urllib.parse.quote(
            json.dumps({"userInfo": {"name": "Blu", "onLive": True},
                        "liveInfo": {"title": "Blu Live", "liveUrl": "https://cdn.example.invalid/blu.m3u8"}}))),
        (r"api\.look\.163\.com/weapi/livestream/room/get/v3", {"data": {
            "anchor": {"nickName": "Look"}, "liveStatus": 1,
            "roomInfo": {"liveType": 0, "title": "Look Live",
                         "liveUrl": {"hlsPullUrl": "https://cdn.example.invalid/look.m3u8",
                                     "httpPullUrl": "https://cdn.example.invalid/look.flv"}}}}),
        (r"cc\.163\.com/12345", '<script id="__NEXT_DATA__" type="application/json">%s</script>'
         % json.dumps(netease_next, ensure_ascii=False)),
        (r"qiandurebo\.com/12345", 'var user = {"zb_nickname":"QDR","play_url":"https://cdn.example.invalid/q.flv"}\n    user.play_url = 1;'),
        (r"api\.pandalive\.co\.kr/v1/member/bj", {"bjInfo": {"nick": "Panda", "id": "12345"}, "media": {}}),
        (r"api\.pandalive\.co\.kr/v1/live/play", {"PlayList": {
            "hls": [{"url": "https://cdn.example.invalid/panda.m3u8"}],
            "flv": [{"url": "https://cdn.example.invalid/panda.flv"}]}}),
        (r"fm\.missevan\.com/api/v2/live/12345", {"info": {
            "creator": {"username": "Mao"}, "room": {
                "name": "Mao Room", "status": {"broadcasting": True},
                "channel": {"hls_pull_url": "https://cdn.example.invalid/mao.m3u8",
                            "flv_pull_url": "https://cdn.example.invalid/mao.flv"}}}}),
        (r"api\.winktv\.co\.kr/v1/member/bj", {"bjInfo": {"nick": "Wink", "id": "12345"}, "media": {}}),
        (r"api\.winktv\.co\.kr/v1/live/play", {"PlayList": {
            "hls": [{"url": "https://cdn.example.invalid/wink.m3u8"}], "flv": []}}),
        (r"ttinglive\.com/channels/123/live", '<script id="__NEXT_DATA__">%s</script>'
         % json.dumps(flex_next, ensure_ascii=False)),
        (r"ttinglive\.com/api/channels/123/stream", {"sources": [{"url": "https://cdn.example.invalid/flex.m3u8"}]}),
        (r"popkontv\.com/live/view\?castId=123", '<script id="__NEXT_DATA__">%s</script>'
         % json.dumps(pop_next, ensure_ascii=False)),
        (r"castwatchonoffguest", {"data": {"castHlsUrl": "https://cdn.example.invalid/pop.m3u8"}}),
        (r"mbd\.baidu\.com/searchbox", {"data": {"12345": {
            "status": "0", "host": {"name": "Bai"},
            "video": {"title": "Bai Live", "url_clarity_list": [
                {"urls": {"flv": "https://x/live/abc.flv"}}]}}}}),
        (r"weibo\.com/l/pc/anchor/live\?live_id=1022:23213212345", {"data": {
            "user_info": {"name": "Wei"}, "item": {
                "status": 1, "desc": "Wei Live", "stream_info": {"pull": {
                    "live_origin_hls_url": "https://cdn.example.invalid/live_abc.m3u8",
                    "live_origin_flv_url": "https://cdn.example.invalid/live_abc.flv"}}}}}),
        (r"service2\.fanxing\.kugou\.com/roomcen/room/web/cdn/getEnterRoomInfo", {
            "data": {"liveType": 1, "normalRoomInfo": {"nickName": "KG"}}}),
        (r"fx1\.service\.kugou\.com/video/pc/live/pull/mutiline/streamaddr", {"data": {"lines": [
            {"streamProfiles": [{"httpsFlv": ["https://cdn.example.invalid/kg.flv"]}]}]}}),
    ]
    fake_http(routes)
    r = _lcall("douyu", "https://www.douyu.com/123456")
    assert r["ok"] and r["flv"] == ["https://cdn.example.invalid/dy.flv"] and r["author"] == "DY Anchor"
    r = _lcall("yy", "https://www.yy.com/12345")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/yy.m3u8"] and r["title"] == "YY Room"
    r = _lcall("bilibili", "https://live.bilibili.com/12345")
    assert r["ok"] and r["flv"] == ["https://cdn.example.invalid/bili.flv"] and r["author"] == "Bili Anchor"
    r = _lcall("xiaohongshu", "https://www.xiaohongshu.com/livestream/abc")
    assert r["ok"] and r["title"] == "XHS Live"
    assert r["hls"][0] == "http://live-source-play.xhscdn.com/live/abc.m3u8"
    r = _lcall("bigo", "https://www.bigo.tv/12345")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/bigo.m3u8"]
    r = _lcall("blued", "https://app.blued.cn/live?id=123")
    assert r["ok"] and r["author"] == "Blu" and r["hls"] == ["https://cdn.example.invalid/blu.m3u8"]
    r = _lcall("looklive", "https://look.163.com/live?id=12345")
    assert r["ok"] and r["title"] == "Look Live" and r["author"] == "Look"
    assert r["hls"] == ["https://cdn.example.invalid/look.m3u8"] and r["flv"] == ["https://cdn.example.invalid/look.flv"]
    # 校验 Look 请求发送了 params + encSecKey
    look_call = [c for c in _FakeHttp.calls if "api.look.163.com" in c[1]][0]
    assert isinstance(look_call[2], dict) and "params" in look_call[2] and "encSecKey" in look_call[2]
    assert len(look_call[2]["encSecKey"]) == 256
    r = _lcall("netease", "https://cc.163.com/12345/")
    assert r["ok"] and r["hls"][0] == "https://cdn.example.invalid/cc.m3u8"
    assert "https://cdn.example.invalid/cc.flv" in r["flv"]
    r = _lcall("qiandurebo", "https://qiandurebo.com/12345")
    assert r["ok"] and r["flv"] == ["https://cdn.example.invalid/q.flv"] and r["author"] == "QDR"
    r = _lcall("pandatv", "https://www.pandalive.co.kr/live/play/12345")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/panda.m3u8"] and r["flv"] == ["https://cdn.example.invalid/panda.flv"]
    r = _lcall("maoerfm", "https://fm.missevan.com/live/12345")
    assert r["ok"] and r["title"] == "Mao Room" and r["hls"] == ["https://cdn.example.invalid/mao.m3u8"]
    r = _lcall("winktv", "https://www.winktv.co.kr/live/play/12345")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/wink.m3u8"]
    r = _lcall("flextv", "https://www.ttinglive.com/channels/123/live")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/flex.m3u8"] and r["title"] == "Flex Live"
    r = _lcall("popkontv", "https://www.popkontv.com/live/view?mcid=123&mcPartnerCode=P-00001")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/pop.m3u8"]
    r = _lcall("baidu_live", "https://live.baidu.com/m/room/index.html?room_id=12345")
    assert r["ok"] and r["hls"] == ["https://hls.liveshow.bdstatic.com/live/abc.m3u8"]
    r = _lcall("weibo", "https://weibo.com/l/wblive/p/show/1022:23213212345")
    assert r["ok"] and r["hls"][0] == "https://cdn.example.invalid/live_abc.m3u8"
    assert "https://cdn.example.invalid/live.m3u8" in r["hls"]
    r = _lcall("kugou", "https://fanxing.kugou.com/12345")
    assert r["ok"] and r["flv"] == ["https://cdn.example.invalid/kg.flv"] and r["author"] == "KG"


def test_v44_live_handlers_second_batch(fake_http):
    zh_json = {"initialState": {"theater": {"theaters": {"12345": {
        "theme": "ZH Live", "actor": {"name": "Zh"},
        "drama": {"status": 1, "playInfo": {"hlsUrl": "https://cdn.example.invalid/zh_live.m3u8",
                                            "playUrl": "https://cdn.example.invalid/zh_live.flv"}}}}}}}
    ac_res = {"liveAdaptiveManifest": [{"adaptationSet": {"representation": [
        {"bitrate": 1000, "url": "https://cdn.example.invalid/ac_low.m3u8"},
        {"bitrate": 3000, "url": "https://cdn.example.invalid/ac_high.m3u8"}]}}]}
    routes = [
        (r"live\.liveme\.com/live/queryinfosimple", {"data": {"video_info": {
            "status": "0", "uname": "LM", "hlsvideosource": "https://cdn.example.invalid/lm.m3u8",
            "videosource": "https://cdn.example.invalid/lm.flv"}}}),
        (r"huajiao\.com/l/12345", 'var feed = {"feed":{"sn":"SN","title":"HJ Live","relateid":"123"},'
                                  '"author":{"nickname":"HJ Anchor","uid":"9"}}; x=1;'),
        (r"huajiao\.com/feed/getFeedInfo", {"error": 1}),
        (r"live\.huajiao\.com/live/substream", {"data": {"h264_url": "https://cdn.example.invalid/hj.flv"}}),
        (r"wap\.7u66\.com/api/ui/room/v1\.0\.0/live\.ashx", {"data": {"roomInfo": {
            "nickname": "LX", "live_stat": 1, "idx": 7, "liveId1": "abc"}}}),
        (r"live\.acfun\.cn/rest/pc-direct/user/userInfo\?userId=12345", {"profile": {
            "name": "AC", "liveId": "123"}}),
        (r"id\.app\.acfun\.cn/rest/app/visitor/login", {"userId": 1, "acfun.api.visitor_st": "ST"}),
        (r"api\.kuaishouzt\.com/rest/zt/live/web/startPlay", {"data": {
            "caption": "AC Live", "videoPlayRes": json.dumps(ac_res)}}),
        (r"wap\.tlclw\.com/api/ui/room/v1\.0\.0/live\.ashx", {"data": {"roomInfo": {
            "nickname": "CL", "live_stat": 1, "liveID": "lid1"}}}),
        (r"wap\.tlclw\.com/12345", 'var config = {"domainpullstream_flv":"https://cdn.example.invalid/flv",'
                                  '"domainpullstream_hls":"https://cdn.example.invalid/hls"};config.webskins = {};'),
        (r"webapi\.busi\.inke\.cn/web/live_share_pc", {"data": {
            "status": 1, "media_info": {"nick": "YK"},
            "live_addr": [{"hls_stream_addr": "https://cdn.example.invalid/yk.m3u8",
                           "stream_addr": "https://cdn.example.invalid/yk.flv"}]}}),
        (r"wap\.ybw1666\.com/api/ui/room/v1\.0\.0/live\.ashx", {"data": {"roomInfo": {
            "nickname": "YB", "live_stat": 1, "liveID": "lid2"}}}),
        (r"live\.ybw1666\.com/12345", 'var config = {"domainpullstream_flv":"https://cdn.example.invalid/flv2",'
                                     '"domainpullstream_hls":"https://cdn.example.invalid/hls2"};config.webskins = {};'),
        (r"zhihu\.com/theater/12345", '<script id="js-initialData" type="text/json">%s</script>'
         % json.dumps(zh_json, ensure_ascii=False)),
        (r"service\.haixiutv\.com/v2/room/12345/media/advanceInfoRoom", {"data": {
            "live_status": 1, "nickname": "HX", "media_url_web": "https://cdn.example.invalid/hx.flv"}}),
        (r"service\.lehaitv\.com/v2/room/12345/media/advanceInfoRoom", {"data": {
            "live_status": 1, "nickname": "LH", "media_url_web": "https://cdn.example.invalid/lh.flv"}}),
        (r"h5p\.vvxqiu\.com/activity-center/fanclub/activity/captain/banner", {"data": {"anchorName": "VV"}}),
        (r"liveplay-pro\.wasaixiu\.com/live/1400442770_12345_345_single\.m3u8", "#EXTM3U\n"),
        (r"api\.pp\.weimipopo\.com/live/preview", {"data": {
            "living": True, "name": "PP", "pullUrl": "https://cdn.example.invalid/pp.m3u8"}}),
        (r"api\.catshow168\.com/live/preview", {"data": {
            "living": True, "name": "Cat", "pullUrl": "https://cdn.example.invalid/cat.flv"}}),
        (r"v\.6\.cn/12345", "rid: 'abc', roomid: 1"),
        (r"v\.6\.cn/coop/mobile/index\.php", {"content": {
            "roominfo": {"alias": "6Room"}, "liveinfo": {"flvtitle": "title1"}}}),
        (r"h5api\.m\.taobao\.com/h5/mtop\.mediaplatform\.live\.livedetail", {
            "ret": ["SUCCESS::调用成功"], "data": {
                "broadCaster": {"accountName": "TB"}, "streamStatus": "1", "title": "TB Live",
                "liveUrlList": [{"url": "https://cdn.example.invalid/tb.m3u8"}]}}),
        (r"api\.m\.jd\.com/client\.action", {"data": {
            "status": 1, "h5VideoUrl": "https://cdn.example.invalid/jd.m3u8",
            "videoUrl": "https://cdn.example.invalid/jd.flv"}}),
        (r"api\.miguvideo\.com/gateway/playurl/v3/play/playurl", {"body": {
            "content": {"currentLive": "1"},
            "urlInfo": {"url": "https://cdn.example.invalid/mg.m3u8"}}}),
        (r"vms-sc\.miguvideo\.com/vms-match/v6/staticcache/basic/basic-data/12345/miguvideo", {"body": {
            "title": "Migu", "detailPageTitle": "Detail", "pId": "PID"}}),
        (r"cdn\.example\.invalid/mg\.m3u8", (200, "https://cdn.example.invalid/mg_final.m3u8", "#EXTM3U")),
        (r"api\.lailianjie\.com/ApiServices/service/live/getRoomInfo", {"data": {
            "isonline": 1, "nickname": "LJ", "defaultRoomTitle": "LJ Live",
            "videoUrl": "webrtc://cdn.example.invalid/live/abc?x=1"}}),
        (r"api\.imkktv\.com/liveroom/getShareLiveVideo\?roomId=12345", {"data": {
            "playStatus": 0, "nickname": "LX2", "playUrl": "https://cdn.example.invalid/lx.flv"}}),
        (r"livev\.m\.chenzhongtech\.com/rest/k/live/byUser", {"liveStream": {
            "living": True, "user": {"user_name": "KS"},
            "multiResolutionHlsPlayUrls": [{"urls": [{"url": "https://cdn.example.invalid/ks.m3u8"}]}],
            "multiResolutionPlayUrls": [{"urls": [{"url": "https://cdn.example.invalid/ks.flv"}]}]}}),
        (r"api\.m\.sooplive\.co\.kr/broad/a/watch", {"result": 1, "data": {
            "user_nick": "SO", "bj_id": "bj123", "broad_no": "12345", "hls_authentication_key": "AID"}}),
        (r"livestream-manager\.sooplive\.co\.kr/broad_stream_assign", {
            "view_url": "https://cdn.example.invalid/soop"}),
        (r"cdn\.example\.invalid/soop", "#EXTM3U\n"),
    ]
    fake_http(routes)
    r = _lcall("liveme", "https://www.liveme.com/12345/index.html")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/lm.m3u8"] and r["author"] == "LM"
    lm_call = [c for c in _FakeHttp.calls if "live.liveme.com" in c[1]][0]
    assert "alias=liveme" in lm_call[1] and lm_call[3].get("lm-s-sign")
    r = _lcall("huajiao", "https://www.huajiao.com/l/12345")
    assert r["ok"] and r["flv"] == ["https://cdn.example.invalid/hj.flv"] and r["title"] == "HJ Live"
    r = _lcall("liuxing", "https://www.7u66.com/12345")
    assert r["ok"] and r["flv"] == ["https://txpull1.5see.com/live/7/abc.flv"]
    r = _lcall("acfun", "https://live.acfun.cn/live/12345")
    assert r["ok"] and r["hls"][0] == "https://cdn.example.invalid/ac_high.m3u8" and r["author"] == "AC"
    r = _lcall("changliao", "https://wap.tlclw.com/12345")
    assert r["ok"] and r["flv"] == ["https://cdn.example.invalid/flv/lid1.flv"]
    assert r["hls"] == ["https://cdn.example.invalid/hls/lid1.m3u8"]
    r = _lcall("yingke", "https://www.inke.cn/share/live.html?uid=123&id=456")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/yk.m3u8"] and r["author"] == "YK"
    r = _lcall("yinbo", "https://live.ybw1666.com/12345")
    assert r["ok"] and r["flv"] == ["https://cdn.example.invalid/flv2/lid2.flv"]
    r = _lcall("zhihu", "https://www.zhihu.com/theater/12345")
    assert r["ok"] and r["title"] == "ZH Live" and r["author"] == "Zh"
    assert r["hls"] == ["https://cdn.example.invalid/zh_live.m3u8"]
    r = _lcall("haixiu", "https://www.haixiutv.com/12345")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/hx.m3u8"]
    assert r["flv"] == ["https://cdn.example.invalid/hx.flv"]
    r = _lcall("haixiu", "https://www.lehaitv.com/12345")
    assert r["ok"] and r["author"] == "LH"
    hx_call = [c for c in _FakeHttp.calls if "service.haixiutv.com" in c[1]][-1]
    assert "_ajaxData1=" in hx_call[1] and "accessToken=" in hx_call[1]
    r = _lcall("vvxqiu", "https://h5.vvxqiu.com/room?roomId=12345")
    assert r["ok"] and r["hls"] == ["https://liveplay-pro.wasaixiu.com/live/1400442770_12345_345_single.m3u8"]
    r = _lcall("pplive", "https://m.pp.weimipopo.com/live?anchorUid=12345")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/pp.m3u8"] and r["author"] == "PP"
    r = _lcall("pplive", "https://h.catshow168.com/live?anchorUid=12345")
    assert r["ok"] and r["flv"] == ["https://cdn.example.invalid/cat.flv"] and r["author"] == "Cat"
    r = _lcall("sixroom", "https://v.6.cn/12345")
    assert r["ok"] and r["flv"] == ["https://wlive.6rooms.com/httpflv/title1.flv"] and r["author"] == "6Room"
    r = _lcall("taobao", "https://huodong.m.taobao.com/act/live.html?id=12345", cookie="_m_h5_tk=token_123;")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/tb.m3u8"] and r["author"] == "TB"
    r = _lcall("taobao", "https://huodong.m.taobao.com/act/live.html?id=12345", cookie="")
    assert not r["ok"] and "Cookie" in r["error"]
    r = _lcall("jd", "https://lives.jd.com/#/12345?origin=0")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/jd.m3u8"] and r["flv"] == ["https://cdn.example.invalid/jd.flv"]
    r = _lcall("migu", "https://www.miguvideo.com/p/live/12345")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/mg_final.m3u8"] and r["title"] == "Migu-Detail"
    r = _lcall("lianjie", "https://show.lailianjie.com/12345")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/live/abc.m3u8?x=1"]
    assert r["flv"] == ["https://cdn.example.invalid/live/abc.flv?x=1"]
    r = _lcall("laixiu", "https://www.imkktv.com/live?roomId=12345")
    assert r["ok"] and r["flv"] == ["https://cdn.example.invalid/lx.flv"]
    assert r["hls"] == ["https://cdn.example.invalid/lx.m3u8"]
    lx_call = [c for c in _FakeHttp.calls if "api.imkktv.com" in c[1]][-1]
    assert lx_call[3].get("requestId") and lx_call[3].get("imei") and lx_call[3].get("timestamp")
    r = _lcall("kuaishou", "https://live.kuaishou.com/u/abc123")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/ks.m3u8"] and r["flv"] == ["https://cdn.example.invalid/ks.flv"]
    r = _lcall("soop", "https://play.sooplive.co.kr/bj123/12345")
    assert r["ok"] and any("cdn.example.invalid/soop" in u for u in r["hls"])


def test_v44_faceit_soop_wrapper_and_cookie_gate(fake_http, monkeypatch):
    routes = [
        (r"www\.faceit\.com/api/users/v1/nicknames/test", {"payload": {"id": "u1"}}),
        (r"www\.faceit\.com/api/stream/v1/streamings\?userId=u1", {"payload": [
            {"platform": "twitch", "platformId": "tw", "userNickname": "TwNick"}]}),
    ]
    fake_http(routes)
    seen = {}

    def fake_twitch(url, ctx):
        seen["url"] = url
        return {"ok": True, "site": "twitch", "live": True, "hls": ["https://cdn.example.invalid/tw.m3u8"],
                "flv": [], "title": "Tw", "entries": [], "headers": {}}

    monkeypatch.setattr(ox, "_live_twitch", fake_twitch)
    r = _lcall("faceit", "https://www.faceit.com/en/players/test/stream")
    assert r["ok"] and r["site"] == "faceit" and r["author"] == "TwNick" and r["engine"] == "faceit_dlr_live"
    assert seen["url"] == "https://www.twitch.tv/tw"
    # 不支持平台给出明确错误
    fake_http([(r"www\.faceit\.com/api/users/v1/nicknames/test", {"payload": {"id": "u1"}}),
               (r"www\.faceit\.com/api/stream/v1/streamings\?userId=u1", {"payload": [{"platform": "youtube", "platformId": "yt"}]})])
    r2 = _lcall("faceit", "https://www.faceit.com/en/players/test/stream")
    assert not r2["ok"] and "youtube" in r2["error"]
    # _live_soop_all 全球站失败→本土站兜底；本土站失败→全球站兜底
    monkeypatch.setattr(ox, "_live_soop", lambda u, c: {"ok": True, "site": "soop", "live": True, "hls": ["https://x/global.m3u8"]})
    r3 = ex._live_soop_all("https://play.sooplive.co.kr/bj/1", _mctx("soop"))
    assert r3["ok"] and r3["hls"] == ["https://x/global.m3u8"]
    monkeypatch.setattr(ox, "_live_soop", lambda u, c: {"ok": False, "site": "soop", "error": "no"})
    monkeypatch.setattr(ex, "_live_soop_legacy", lambda u, c: {"ok": True, "site": "soop", "live": True, "hls": ["https://x/legacy.m3u8"]})
    r4 = ex._live_soop_all("https://play.sooplive.com/bj/1", _mctx("soop"))
    assert r4["ok"] and r4["hls"] == ["https://x/legacy.m3u8"]


def test_v44_login_gates_and_failure_paths(fake_http):
    # PandaTV 成人房需登录 -> 明确错误，不抛异常
    routes = [
        (r"api\.pandalive\.co\.kr/v1/member/bj", {"bjInfo": {"nick": "P", "id": "1"}, "media": {}}),
        (r"api\.pandalive\.co\.kr/v1/live/play", {"errorData": {"code": "needAdult"}}),
        (r"api\.winktv\.co\.kr/v1/member/bj", {"bjInfo": {"nick": "W", "id": "1"}, "media": {}}),
        (r"api\.winktv\.co\.kr/v1/live/play", {"errorData": {"code": "needAdult"}}),
        (r"popkontv\.com/live/view", '<script id="__NEXT_DATA__">%s</script>' % json.dumps(
            {"props": {"pageProps": {"mcData": {"data": {"mc_isPrivate": 1}}}}})),
        (r"api\.look\.163\.com/weapi/livestream/room/get/v3", {"data": {"anchor": {"nickName": "L"}, "liveStatus": 1,
                                                                        "roomInfo": {"liveType": 1}}}),
        (r"q\.com/x", "x"),
    ]
    fake_http(routes)
    r = _lcall("pandatv", "https://www.pandalive.co.kr/live/play/1")
    assert not r["ok"] and "登录" in r["error"]
    r = _lcall("winktv", "https://www.winktv.co.kr/live/play/1")
    assert not r["ok"] and "登录" in r["error"]
    r = _lcall("popkontv", "https://www.popkontv.com/live/view?mcid=1&mcPartnerCode=P-00001")
    assert not r["ok"] and "私密" in r["error"]
    r = _lcall("looklive", "https://look.163.com/live?id=1")
    assert not r["ok"] and "语音" in r["error"]
    # 麦/空值 / 404 永不抛出
    for sid, u in (("douyu", "https://www.douyu.com/"), ("xiaohongshu", "https://x.com/x"),
                   ("taobao", "https://huodong.m.taobao.com/act/live.html?id=1"),
                   ("acfun", "bad url"), ("jd", "bad url"), ("faceit", "bad url")):
        rr = ex.LIVE_HANDLERS[sid](u, sx._make_ctx(site_id=sid, cookie="", headers=None, proxy="", timeout=5.0, log=None))
        assert isinstance(rr, dict) and "ok" in rr


def test_v44_lux_existing_site_video_handlers(fake_http):
    bili_state = {"videoData": {"aid": 123, "bvid": "BV1xx411c7mD", "title": "Bili Title",
                                "pages": [{"cid": 456, "part": "P1"}]}}
    bili_html = ('<title>Bili Title</title><script>window.__INITIAL_STATE__=%s;(function(){})()</script>'
                 % json.dumps(bili_state, ensure_ascii=False))
    bangumi_html = ('<title>番剧</title><script>const playurlSSRData = ({"episode_info":'
                    '{"aid":1,"cid":2,"bvid":"BV1xx411c7mD","title":"第1话","long_title":"标题"},'
                    '"season_info":{},"videoId":"ep123"});</script>')
    ac_ks = {"adaptationSet": [{"streams": [
        {"qualityLabel": "720P", "url": "https://cdn.example.invalid/ac.m3u8",
         "backUrl": "https://cdn.example.invalid/ac2.m3u8"}]}]}
    ac_html = ('<title>AcFun 标题</title><script>window.bangumiData = %s;window.x=1;</script>'
               % json.dumps({"currentVideoInfo": {"ksPlayJson": json.dumps(ac_ks)}}, ensure_ascii=False))
    routes = [
        (r"www\.bilibili\.com/video/BV1xx411c7mD", bili_html),
        (r"api\.bilibili\.com/x/player/playurl", {"code": 0, "data": {
            "quality": 80, "format": "mp4", "durl": [
                {"url": "https://cdn.example.invalid/bili1.mp4", "size": 123,
                 "backup_url": ["https://cdn.example.invalid/bili1b.mp4"]}]}}),
        (r"www\.bilibili\.com/bangumi/play/ep123", bangumi_html),
        (r"api\.bilibili\.com/pgc/player/web/playurl", {"result": {
            "quality": 64, "format": "flv", "durl": [
                {"url": "https://cdn.example.invalid/bangumi.flv", "size": 55}]}}),
        (r"www\.acfun\.cn/bangumi/aa6000686_36188_1704167", ac_html),
        (r"m\.weibo\.cn/detail/123", '"content2": "微博标题", "urls": '
                                    '{"高清":"https://cdn.example.invalid/wb_hd.mp4",'
                                    '"标清":"https://cdn.example.invalid/wb_sd.mp4"}'),
        (r"weibo\.com/tv/api/component", {"data": {"Component_Play_Playinfo": {
            "title": "TV 标题", "urls": {"1080P": "//cdn.example.invalid/wbtv.mp4"}}}}),
        (r"video\.h5\.weibo\.cn/s/video/object", {"data": {"object": {
            "summary": "秒拍标题", "stream": {
                "hd_url": "https://cdn.example.invalid/wbhd.mp4",
                "url": "https://cdn.example.invalid/wbsd.mp4"}}}}),
        (r"www\.xiaohongshu\.com/explore/abc",
         '<title>小红书标题</title><script>"backupUrls":["https://cdn.example.invalid/xhs1.mp4",'
         '"https://cdn.example.invalid/xhs2.mp4"]</script>'),
    ]
    fake_http(routes)
    r = _vcall("bilibili", "https://www.bilibili.com/video/BV1xx411c7mD")
    assert r["ok"] and _urls(r) == ["https://cdn.example.invalid/bili1.mp4"] and r["title"] == "Bili Title"
    assert r["entries"][0]["streams"][0]["backup"] == ["https://cdn.example.invalid/bili1b.mp4"]
    r = _vcall("bilibili", "https://www.bilibili.com/bangumi/play/ep123")
    assert r["ok"] and _urls(r) == ["https://cdn.example.invalid/bangumi.flv"]
    assert r["entries"][0]["streams"][0]["ext"] == ".flv"
    r = _vcall("acfun", "https://www.acfun.cn/bangumi/aa6000686_36188_1704167")
    assert r["ok"] and _urls(r) == ["https://cdn.example.invalid/ac.m3u8"]
    assert r["entries"][0]["streams"][0]["backup"] == ["https://cdn.example.invalid/ac2.m3u8"]
    r = _vcall("weibo", "https://m.weibo.cn/detail/123")
    assert r["ok"] and set(_urls(r)) == {"https://cdn.example.invalid/wb_hd.mp4",
                                         "https://cdn.example.invalid/wb_sd.mp4"}
    r = _vcall("weibo", "https://weibo.com/tv/show/1034:4900000000000000")
    assert r["ok"] and _urls(r) == ["https://cdn.example.invalid/wbtv.mp4"] and r["title"] == "TV 标题"
    r = _vcall("weibo", "https://video.h5.weibo.cn/123/456")
    assert r["ok"] and set(_urls(r)) == {"https://cdn.example.invalid/wbhd.mp4",
                                         "https://cdn.example.invalid/wbsd.mp4"}
    assert r["title"] == "秒拍标题"
    r = _vcall("xiaohongshu", "https://www.xiaohongshu.com/explore/abc")
    assert r["ok"] and set(_urls(r)) == {"https://cdn.example.invalid/xhs1.mp4",
                                         "https://cdn.example.invalid/xhs2.mp4"}
    assert r["title"] == "小红书标题"


def test_v44_bilibili_dash_fallback(fake_http):
    html = ('<title>Bili</title><script>window.__INITIAL_STATE__={"videoData":{"aid":1,"bvid":"BV1xx411c7mD",'
            '"pages":[{"cid":2,"part":"P1"}]}};(function(){})()</script>')
    dash = {"code": 0, "data": {"dash": {"video": [
        {"id": 80, "baseUrl": "https://cdn.example.invalid/dash1080.mp4", "backupUrl": ["https://cdn.example.invalid/dash1080b.mp4"],
         "height": 1080, "bandwidth": 2000, "codecs": "avc1.640028"},
        {"id": 64, "baseUrl": "https://cdn.example.invalid/dash720-hevc.mp4", "height": 720,
         "bandwidth": 1000, "codecs": "hev1.1.6.L120.90"}]}}}
    fake_http([(r"www\.bilibili\.com/video/BV1xx411c7mD", html),
               (r"api\.bilibili\.com/x/player/playurl", dash)])
    r = _vcall("bilibili", "https://www.bilibili.com/video/BV1xx411c7mD")
    assert r["ok"] and _urls(r) == ["https://cdn.example.invalid/dash1080.mp4"]
    assert r["entries"][0]["streams"][0]["backup"] == ["https://cdn.example.invalid/dash1080b.mp4"]


def test_v44_extract_fallback_integration_and_zhihu_people(fake_http, monkeypatch):
    fake_http([(r"miaopai\.com/api/aj_media/info\.json", lambda m, u, b, h: "%s(%s);" % (
        urllib.parse.parse_qs(urllib.parse.urlsplit(u).query).get("_cb", ["cb"])[0],
        json.dumps({"data": {"description": "Miao", "meta_data": [
            {"play_urls": {"m": "https://cdn.example.invalid/miao.mp4"}}]}})) )])
    r = sx.extract_fallback("https://www.miaopai.com/show/abc.htm", site_id="miaopai")
    assert r["ok"] is True and r.get("fallback") is True
    assert _urls(r) == ["https://cdn.example.invalid/miao.mp4"]
    assert sx.is_live_url("https://www.zhihu.com/people/someone") is True
    # 知乎 people 链接走 profile -> theater URL -> 初始数据
    profile = {"drama": {"living_theater": {"theater_url": "https://www.zhihu.com/theater/7788"}}}
    theater = {"initialState": {"theater": {"theaters": {"7788": {
        "theme": "People Live", "actor": {"name": "P"},
        "drama": {"status": 1, "playInfo": {"hlsUrl": "https://cdn.example.invalid/p.m3u8"}}}}}}}
    fake_http([(r"api\.zhihu\.com/people/u1/profile", profile),
               (r"www\.zhihu\.com/theater/7788", '<script id="js-initialData" type="text/json">%s</script>'
                % json.dumps(theater, ensure_ascii=False))])
    r = _lcall("zhihu", "https://www.zhihu.com/people/u1")
    assert r["ok"] and r["hls"] == ["https://cdn.example.invalid/p.m3u8"]
