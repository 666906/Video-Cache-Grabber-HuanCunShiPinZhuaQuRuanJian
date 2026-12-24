# -*- coding: utf-8 -*-
"""逐站 Cookie/请求头适配回归测试：覆盖全部注册站点（v4.3.0 起 118 个）、Cookie 属性、域/路径/过期筛选。"""
import json
import os
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

import browser_addon as ba
import browser_worker as bw
import site_registry as sr


class FakeHeaders(dict):
    def get(self, key, default=None):
        if key in self:
            return self[key]
        low = str(key).lower()
        for k, v in self.items():
            if str(k).lower() == low:
                return v
        return default


def make_flow(url, *, status=200, headers=None, body=b"", req_headers=None):
    u = urlparse(url)
    path = u.path or "/"
    if u.query:
        path += "?" + u.query
    req = SimpleNamespace(
        host=u.hostname or "",
        path=path,
        pretty_url=url,
        url=url,
        headers=FakeHeaders(req_headers or {}),
        content=b"",
        method="GET",
    )
    resp = SimpleNamespace(status_code=status, headers=FakeHeaders(headers or {}), content=body)
    return SimpleNamespace(request=req, response=resp, metadata={})


@pytest.fixture(autouse=True)
def _reset_site_cookie_state():
    """保持各测试相互独立：清空插件/worker 模块级状态并删除临时文件。"""
    with ba._LOCK:
        for name in ("_QUEUED", "_QUEUED_AT", "_PAGE_SEEN", "_FAILED_KEYS", "_YT_STREAMS",
                     "_YT_PENDING", "_YT_LAST_QUEUED", "_COOKIES", "_LAST_SITE_PAGE"):
            obj = getattr(ba, name, None)
            if hasattr(obj, "clear"):
                obj.clear()
        ba._LAST_COOKIE_SAVE = 0.0
    for p in (ba.JOBS, ba.STREAMS, ba.AUTOLOG, ba.LIVE_HINTS, ba.COOKIES,
              bw.STATE, bw.YT_META, bw.DIRECT_META, bw.AUTOLOG, bw.LIVE_HINTS,
              bw.COOKIES, bw.COOKIE_JAR):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
    prev_snap = getattr(bw._FLAGS_TLS, "snap", None)
    # 本文件聚焦 Cookie/请求头适配，假录制器只跑单次；显式关闭直播断流重试，避免外部 feature_flags.json 影响结果
    bw._FLAGS_TLS.snap = {"live_segment_recover": False}
    yield
    bw._FLAGS_TLS.snap = prev_snap
    with ba._LOCK:
        for name in ("_QUEUED", "_QUEUED_AT", "_PAGE_SEEN", "_FAILED_KEYS", "_COOKIES", "_LAST_SITE_PAGE"):
            obj = getattr(ba, name, None)
            if hasattr(obj, "clear"):
                obj.clear()


# ------------------------------------------------------------------ 注册表

def test_all_109_sites_have_explicit_cookie_adapter():
    sites = sr.all_sites()
    assert len(sites) == 160
    for site in sites:
        sid = site["id"]
        assert sid in sr._ADAPTER_TABLE, sid
        ad = sr.SITE_ADAPTERS[sid]
        assert ad["site_id"] == sid and ad["zh"] == site["zh"] and ad["en"] == site["en"]
        assert sr.site_id_from_label(site["zh"]) == sid and sr.site_id_from_label(site["en"]) == sid
        assert ad["cookie_domains"], sid
        for dom in site["domains"]:
            assert dom in ad["cookie_domains"], (sid, dom)
        assert ad["origin"].startswith("https://"), (sid, ad["origin"])
        assert ad["referer"].startswith("https://"), (sid, ad["referer"])
        assert ad["referer"].startswith(ad["origin"]), (sid, ad["origin"], ad["referer"])
        assert isinstance(ad["auth_cookies"], list) and ad["auth_cookies"], sid
        assert isinstance(ad["media_domains"], list) and ad["media_domains"], sid
        for md in ad["media_domains"]:
            # 每个媒体 CDN 域都必须被关联 Cookie 域覆盖，否则直链下载时 belongs 判定会拒绝携带本站 Cookie
            assert md in ad["cookie_domains"], (sid, md)
        # 返回副本，不能通过调用方修改污染注册表
        copy_ad = sr.get_site_adapter(site_id=sid)
        copy_ad["cookie_domains"].append("mutated.invalid")
        assert "mutated.invalid" not in sr.SITE_ADAPTERS[sid]["cookie_domains"]


def test_representative_site_specific_cookie_profiles():
    bili = sr.get_site_adapter(site_id="bilibili")
    assert "bilivideo.com" in bili["cookie_domains"]
    assert {"SESSDATA", "bili_jct", "DedeUserID"} <= set(bili["auth_cookies"])
    assert bili["origin"] == "https://www.bilibili.com"

    yt = sr.get_site_adapter(site_id="youtube")
    assert "googlevideo.com" in yt["media_domains"]
    assert {"SID", "HSID", "SAPISID", "LOGIN_INFO", "VISITOR_INFO1_LIVE"} <= set(yt["auth_cookies"])
    assert yt["origin"] == "https://www.youtube.com"

    x = sr.get_site_adapter(site_id="x")
    assert "twimg.com" in x["media_domains"]
    assert {"auth_token", "ct0", "twid"} <= set(x["auth_cookies"])

    dy = sr.get_site_adapter(site_id="douyin")
    assert "douyinvod.com" in dy["cookie_domains"]
    assert {"sessionid", "ttwid", "msToken"} <= set(dy["auth_cookies"])

    tencent = sr.get_site_adapter(site_id="tencent")
    assert "qq.com" in tencent["cookie_domains"] and "vqq_vusession" in tencent["auth_cookies"]

    xhs = sr.get_site_adapter(site_id="xiaohongshu")
    assert {"a1", "web_session", "webId"} <= set(xhs["auth_cookies"])

    udemy = sr.get_site_adapter(site_id="udemy")
    assert "udemycdn.com" in udemy["media_domains"] and "access_token" in udemy["auth_cookies"]


def test_adapter_lookup_host_media_label_and_headers():
    assert sr.get_site_adapter(host="upos-sz-mirrorcos.bilivideo.com")["site_id"] == "bilibili"
    assert sr.get_site_adapter(host="video.twimg.com")["site_id"] == "x"
    assert sr.get_site_adapter(host="mbd.baidu.com")["site_id"] == "baidu_video"
    assert sr.get_site_adapter(host="haokan.baidu.com")["site_id"] == "haokan"
    assert sr.get_site_adapter(host="weishi.qq.com")["site_id"] == "weishi"
    assert sr.get_site_adapter(host="v.qq.com")["site_id"] == "tencent"
    assert sr.get_site_adapter(label="B站")["site_id"] == "bilibili"
    assert sr.get_site_adapter(label="百度好看")["site_id"] == "haokan"
    assert sr.get_site_adapter(label="腾讯视频")["site_id"] == "tencent"
    assert sr.get_site_adapter(host="unknown.invalid") is None
    # 共享父域媒体 CDN：显式站点标签优先于媒体域推断
    assert sr.get_site_adapter(url="https://qq.com/x.mp4", label="微视")["site_id"] == "weishi"
    assert sr.get_site_adapter(url="https://qq.com/x.mp4", label="腾讯视频")["site_id"] == "tencent"
    hdr = sr.adapter_headers(host="www.youtube.com")
    assert hdr == {"referer": "https://www.youtube.com/", "origin": "https://www.youtube.com"}
    assert "bilivideo.com" in sr.cookie_domains_for(host="www.bilibili.com")


# ------------------------------------------------------------------ 插件 Cookie 采集

def test_addon_captures_set_cookie_attributes_and_deletion():
    now = time.time()
    flow = make_flow(
        "https://www.bilibili.com/video/BV1xx411c7mD",
        headers={"set-cookie": [
            "SESSDATA=abc%2C123; Domain=.bilibili.com; Path=/; HttpOnly; Secure; Max-Age=3600",
            "buvid3=xyz; Path=/video; SameSite=Lax",
        ]},
        req_headers={"user-agent": "Mozilla/5.0 Chrome/126.0"},
    )
    assert ba._update_response_cookies(flow) is True
    jar = ba._COOKIES["www.bilibili.com"]["jar"]
    by_name = {x["name"]: x for x in jar}
    s = by_name["SESSDATA"]
    assert s["value"] == "abc%2C123"
    assert s["domain"] == "bilibili.com" and s["host_only"] is False
    assert s["path"] == "/" and s["secure"] is True and s["httponly"] is True
    assert s["expires"] > now + 3000
    b = by_name["buvid3"]
    assert b["domain"] == "www.bilibili.com" and b["host_only"] is True
    assert b["path"] == "/video" and b["secure"] is False
    assert ba._COOKIES["www.bilibili.com"]["cookies"]["SESSDATA"] == "abc%2C123"
    assert ba._COOKIES["www.bilibili.com"]["cookies"]["buvid3"] == "xyz"

    # 删除事件：Max-Age=0 从 jar 与旧字段中一起移除
    flow_del = make_flow(
        "https://www.bilibili.com/video/BV1xx411c7mD",
        headers={"set-cookie": "buvid3=; Path=/video; Max-Age=0"},
        req_headers={"user-agent": "Mozilla/5.0 Chrome/126.0"},
    )
    assert ba._update_response_cookies(flow_del) is True
    jar2 = ba._COOKIES["www.bilibili.com"]["jar"]
    assert not any(x["name"] == "buvid3" for x in jar2)
    assert "buvid3" not in ba._COOKIES["www.bilibili.com"]["cookies"]
    assert any(x["name"] == "SESSDATA" for x in jar2)


def test_addon_set_cookie_validation_and_paths():
    # 非父域 Domain 必须被拒绝
    assert ba._parse_set_cookie("a=1; Domain=evil.com", "www.bilibili.com", "/", 1000) is None
    # 裸公共后缀 Domain 必须被拒绝
    assert ba._parse_set_cookie("a=1; Domain=.com", "www.bilibili.com", "/", 1000) is None
    # 默认路径按 RFC6265 取请求目录
    rec = ba._parse_set_cookie("a=1", "www.bilibili.com", "/foo/bar?x=1", 1000)
    assert rec["path"] == "/foo" and rec["host_only"] is True and rec["domain"] == "www.bilibili.com"
    # 过期 Expires 直接作为删除事件
    rec2 = ba._parse_set_cookie("a=1; Expires=Thu, 01 Jan 1970 00:00:00 GMT", "www.bilibili.com", "/", 1000)
    assert rec2 and rec2.get("delete") is True


def test_addon_request_cookie_update_preserves_structured_attrs():
    flow = make_flow(
        "https://www.bilibili.com/video/BV1xx411c7mD",
        headers={"set-cookie": "SESSDATA=old; Domain=.bilibili.com; Path=/; HttpOnly; Secure; Max-Age=3600"},
        req_headers={"user-agent": "Mozilla/5.0 Chrome/126.0"},
    )
    ba._update_response_cookies(flow)
    flow2 = make_flow(
        "https://www.bilibili.com/video/BV1xx411c7mD",
        req_headers={"user-agent": "Mozilla/5.0 Chrome/126.0",
                     "cookie": "SESSDATA=new; buvid4=four"},
    )
    ba._update_cookies(flow2)
    jar = {x["name"]: x for x in ba._COOKIES["www.bilibili.com"]["jar"]}
    assert jar["SESSDATA"]["value"] == "new"
    assert jar["SESSDATA"]["domain"] == "bilibili.com"
    assert jar["SESSDATA"]["host_only"] is False
    assert jar["SESSDATA"]["secure"] is True
    assert jar["buvid4"]["value"] == "four" and jar["buvid4"]["host_only"] is True


def test_enqueue_forces_cookie_flush_even_within_throttle(monkeypatch):
    # 模拟刚保存过导致普通 _save_cookies() 被节流，但入队必须强制落盘
    ba._LAST_COOKIE_SAVE = time.time()
    flow = make_flow(
        "https://www.bilibili.com/video/BV1xx411c7mD",
        headers={"set-cookie": "FRESH=1; Domain=.bilibili.com; Path=/"},
        req_headers={"user-agent": "Mozilla/5.0 Chrome/126.0"},
    )
    ba._update_response_cookies(flow)
    assert ba._COOKIES["www.bilibili.com"]["cookies"]["FRESH"] == "1"
    assert ba._enqueue_job("bili:BV1xx411c7mD", "page",
                           "https://www.bilibili.com/video/BV1xx411c7mD",
                           "B站", "标题", headers={"cookie": "FRESH=1"}) is True
    saved = json.load(open(ba.COOKIES, "r", encoding="utf-8"))
    assert saved["www.bilibili.com"]["cookies"]["FRESH"] == "1"
    assert saved["www.bilibili.com"]["jar"][-1]["name"] == "FRESH"


def test_enqueue_adds_site_adapter_headers_and_site_id():
    job_url = "https://v.qq.com/x/cover/demo.html"
    assert ba._enqueue_job("tencent:demo", "page", job_url, "腾讯视频", "演示", headers={"cookie": "vqq_vusession=1"}) is True
    jobs = [json.loads(x) for x in open(ba.JOBS, "r", encoding="utf-8") if x.strip()]
    job = jobs[-1]
    assert job["site_id"] == "tencent"
    assert job["headers"]["referer"] == "https://v.qq.com/"
    assert job["headers"]["origin"] == "https://v.qq.com"
    assert job["headers"]["cookie"] == "vqq_vusession=1"


def test_media_headers_fallback_by_site_and_no_cross_site():
    ba._note_site_page("https://www.bilibili.com/video/BV1xx411c7mD")
    flow = make_flow("https://upos-sz-mirrorcos.bilivideo.com/x.m4s",
                     req_headers={"user-agent": "Mozilla/5.0 Chrome/126.0"})
    hdr = ba._headers_for_media(flow)
    assert hdr["referer"] == "https://www.bilibili.com/video/BV1xx411c7mD"
    assert hdr["origin"] == "https://www.bilibili.com"
    assert ba._site_label("upos-sz-mirrorcos.bilivideo.com") == "哔哩哔哩"

    # 没有最近页面时，按媒体 CDN 域的适配表回退默认 Referer/Origin
    flow_tx = make_flow("https://vhot1.video.qq.com/abc.mp4",
                        req_headers={"user-agent": "Mozilla/5.0 Chrome/126.0"})
    hdr_tx = ba._headers_for_media(flow_tx)
    assert hdr_tx["referer"] == "https://v.qq.com/"
    assert hdr_tx["origin"] == "https://v.qq.com"
    assert ba._site_label("vhot1.video.qq.com") == "腾讯视频"

    # 无关 CDN 不借用其它站点的最近观看页/Origin
    flow_other = make_flow("https://cdn.example.com/abc.mp4",
                           req_headers={"user-agent": "Mozilla/5.0 Chrome/126.0"})
    hdr_other = ba._headers_for_media(flow_other)
    assert hdr_other["referer"] == "" and hdr_other["origin"] == ""


def test_direct_media_job_uses_media_site_label_and_adapter():
    flow = make_flow(
        "https://vhot1.video.qq.com/abc.mp4",
        headers={"content-type": "video/mp4", "content-length": "200000",
                 "content-range": "bytes 0-199999/200000"},
        req_headers={"referer": "https://v.qq.com/x/cover/demo.html",
                     "user-agent": "Mozilla/5.0 Chrome/126.0", "cookie": "vqq_vusession=token"},
    )
    ba._handle_direct_media(flow, flow.request.pretty_url, "video/mp4", "/abc.mp4")
    jobs = [json.loads(x) for x in open(ba.JOBS, "r", encoding="utf-8") if x.strip()]
    assert len(jobs) == 1
    job = jobs[0]
    assert job["kind"] == "direct" and job["site"] == "腾讯视频"
    assert job["site_id"] == "tencent"
    assert job["headers"]["referer"] == "https://v.qq.com/x/cover/demo.html"
    assert job["headers"]["origin"] == "https://v.qq.com"
    assert job["headers"]["cookie"] == "vqq_vusession=token"


# ------------------------------------------------------------------ worker Cookie jar / 逐站头

def _write_cookies(data):
    with open(bw.COOKIES, "w", encoding="utf-8") as f:
        json.dump(data, f)


def test_structured_cookie_jar_domains_paths_secure_expiry_and_legacy_merge():
    now = int(time.time())
    _write_cookies({
        "www.bilibili.com": {
            "cookies": {"SESSDATA": "legacy", "bili_jct": "jct-legacy", "kept_legacy": "L"},
            "ts": 200,
            "jar": [
                {"name": "SESSDATA", "value": "fresh", "domain": "bilibili.com", "host_only": False,
                 "path": "/", "secure": True, "httponly": True, "expires": now + 3600, "ts": 200},
                {"name": "short", "value": "video", "domain": "bilibili.com", "host_only": False,
                 "path": "/video", "secure": False, "httponly": False, "expires": 0, "ts": 190},
                {"name": "old", "value": "expired", "domain": "bilibili.com", "host_only": False,
                 "path": "/", "secure": False, "httponly": False, "expires": now - 5, "ts": 180},
            ],
        },
        "passport.bilibili.com": {
            "cookies": {"bili_jct": "jct-legacy-2"},
            "ts": 210,
            "jar": [
                {"name": "bili_jct", "value": "jct-new", "domain": "bilibili.com", "host_only": False,
                 "path": "/", "secure": False, "httponly": False, "expires": now + 3600, "ts": 210},
            ],
        },
        "www.other.com": {"cookies": {"bad": "1"}, "ts": 999},
    })
    jar = bw._write_cookie_jar()
    assert jar == bw.COOKIE_JAR and os.path.isfile(jar)
    text = open(jar, "r", encoding="utf-8").read()
    rows = [l.split("\t") for l in text.splitlines() if l and not l.startswith("#")]
    by_name = {}
    for r in rows:
        by_name.setdefault(r[5], []).append(r)
    sess = by_name["SESSDATA"][0]
    assert sess[0] == ".bilibili.com" and sess[1] == "TRUE"
    assert sess[2] == "/" and sess[3] == "TRUE" and int(sess[4]) > now
    assert sess[6] == "fresh"       # 结构化记录覆盖旧字段
    short = by_name["short"][0]
    assert short[0] == ".bilibili.com" and short[2] == "/video" and short[3] == "FALSE"
    assert short[6] == "video"
    assert "old" not in by_name          # 过期 Cookie 不写入
    jct = by_name["bili_jct"][0]
    assert jct[6] == "jct-new"           # 跨子域同名取结构化最新记录
    assert by_name["kept_legacy"][0][6] == "L"  # 结构化 jar 未覆盖的旧字段仍保留
    assert by_name["bad"][0][0] == ".other.com"

    # 路径匹配与 Secure 过滤
    h_https = bw._cookie_header_for_url("https://www.bilibili.com/video/BV1xx411c7mD")
    assert "SESSDATA=fresh" in h_https and "short=video" in h_https and "bili_jct=jct-new" in h_https
    assert "old=expired" not in h_https
    h_root = bw._cookie_header_for_url("https://www.bilibili.com/")
    assert "short=video" not in h_root and "SESSDATA=fresh" in h_root
    h_http = bw._cookie_header_for_url("http://www.bilibili.com/video/BV1xx411c7mD")
    assert "SESSDATA=fresh" not in h_http and "short=video" in h_http


def test_cookie_header_per_site_cross_domain_and_third_party_boundary():
    now = int(time.time())
    _write_cookies({
        "www.bilibili.com": {
            "cookies": {"SESSDATA": "auth", "hostonly": "h"},
            "ts": 100,
            "jar": [
                {"name": "SESSDATA", "value": "auth", "domain": "bilibili.com", "host_only": False,
                 "path": "/", "secure": True, "httponly": True, "expires": now + 3600, "ts": 100},
                {"name": "hostonly", "value": "h", "domain": "www.bilibili.com", "host_only": True,
                 "path": "/", "secure": False, "httponly": False, "expires": now + 3600, "ts": 100},
            ],
        },
        "www.youtube.com": {
            "cookies": {"SAPISID": "yt"},
            "ts": 100,
            "jar": [
                {"name": "SAPISID", "value": "yt", "domain": "youtube.com", "host_only": False,
                 "path": "/", "secure": True, "httponly": False, "expires": now + 3600, "ts": 100},
            ],
        },
    })
    page = "https://www.bilibili.com/video/BV1xx411c7mD"
    # 官方媒体 CDN 域：允许带同运营方站点的非 host-only Cookie
    h_cdn = bw._cookie_header_for_url("https://upos-sz-mirrorcos.bilivideo.com/x.m4s",
                                      page_url=page, site="B站")
    assert "SESSDATA=auth" in h_cdn
    assert "hostonly=h" not in h_cdn          # host-only Cookie 不能外发给 CDN 子域
    # 第三方 CDN 域：不论标签/Referer 都不能带 B站 Cookie
    h_third = bw._cookie_header_for_url("https://cdn.example.com/x.m4s",
                                        page_url=page, site="B站")
    assert "SESSDATA" not in h_third and "hostonly" not in h_third
    # 错误站点标签不能把 B站 Cookie 带给无关域名
    h_wrong = bw._cookie_header_for_url("https://evil.example/x", site="B站")
    assert "SESSDATA" not in h_wrong
    # 匹配 URL 的站点正常带 Cookie
    h_yt = bw._cookie_header_for_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert "SAPISID=yt" in h_yt
    # host-only Cookie 只发送给原始主机
    assert "hostonly=h" in bw._cookie_header_for_url("https://www.bilibili.com/video/BV1")
    assert "hostonly" not in bw._cookie_header_for_url("https://sub.bilibili.com/video/BV1")


def _valid_mp4(size=40000):
    from media_fixtures import build_valid_mp4
    return build_valid_mp4(size)


def test_download_direct_uses_site_referer_origin_and_cookie(monkeypatch, tmp_path):
    now = int(time.time())
    _write_cookies({
        "www.bilibili.com": {
            "cookies": {"SESSDATA": "auth"},
            "ts": 100,
            "jar": [
                {"name": "SESSDATA", "value": "auth", "domain": "bilibili.com", "host_only": False,
                 "path": "/", "secure": True, "httponly": True, "expires": now + 3600, "ts": 100},
            ],
        },
    })
    captured = {}

    class FakeResp:
        status = 200
        headers = {"Content-Length": str(40000)}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            if getattr(self, "_done", False):
                return b""
            self._done = True
            return _valid_mp4(40000)

    class FakeOpener:
        def open(self, req, timeout=45):
            captured["req"] = req
            return FakeResp()

    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: FakeOpener())
    out = tmp_path / "video.mp4"
    size = bw._download_direct(
        "https://upos-sz-mirrorcos.bilivideo.com/x.mp4", str(out), {},
        site="B站", page_url="https://www.bilibili.com/video/BV1xx411c7mD")
    assert size == 40000 and out.exists()
    h = {k.lower(): v for k, v in captured["req"].headers.items()}
    assert h.get("referer") == "https://www.bilibili.com/video/BV1xx411c7mD"
    assert h.get("origin") == "https://www.bilibili.com"
    assert "SESSDATA=auth" in h.get("cookie", "")
    # 第三方 CDN 虽会带 Referer，但绝不能外泄 Cookie
    out2 = tmp_path / "third.mp4"
    bw._download_direct(
        "https://cdn.example.com/x.mp4", str(out2), {},
        site="B站", page_url="https://www.bilibili.com/video/BV1xx411c7mD")
    h2 = {k.lower(): v for k, v in captured["req"].headers.items()}
    assert "cookie" not in h2 or "SESSDATA" not in h2.get("cookie", "")


def test_worker_run_ytdlp_uses_site_default_referer_when_missing(monkeypatch, tmp_path):
    calls = []
    outfile = tmp_path / "x.mp4"
    outfile.write_bytes(b"\x00" * 40000)
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda url: False)
    monkeypatch.setattr(bw, "_ytdlp_path", lambda: "/fake/yt-dlp")
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    monkeypatch.setattr(bw, "_write_cookie_jar", lambda: "")
    monkeypatch.setattr(bw, "_youtube_fallback_arg_sets", lambda url: [])
    monkeypatch.setattr(bw, "_proxy_for_request", lambda url: "")

    def fake_once(args, out_dir, site="", title_hint="", progress_key=""):
        calls.append(args)
        return 0, str(outfile), False, []

    monkeypatch.setattr(bw, "_run_ytdlp_once", fake_once)
    fp, err = bw._run_ytdlp("https://www.youtube.com/watch?v=dQw4w9WgXcQ", site="YouTube")
    assert fp == str(outfile) and err == ""
    args = calls[0]
    assert "--referer" in args
    assert args[args.index("--referer") + 1] == "https://www.youtube.com/"

def test_domain_cookie_cross_subdomain_update_delete_and_prefix_rules():
    # 父域 Domain Cookie 在 www 子域设置，passport 子域请求携带时只更新同一条记录，不产生重复副本
    f1 = make_flow(
        "https://www.bilibili.com/video/BV1xx411c7mD",
        headers={"set-cookie": "SESSDATA=one; Domain=.bilibili.com; Path=/; Secure; HttpOnly"},
        req_headers={"cookie": "SESSDATA=one"},
    )
    assert ba._update_response_cookies(f1) is True
    f2 = make_flow(
        "https://passport.bilibili.com/login",
        req_headers={"cookie": "SESSDATA=two; buvid4=passport-only"},
    )
    ba._update_cookies(f2)
    records = []
    for hk, ent in ba._COOKIES.items():
        for rec in ent.get("jar", []):
            if rec.get("name") == "SESSDATA":
                records.append((hk, rec["value"], rec["domain"], rec["host_only"]))
    assert records == [("www.bilibili.com", "two", "bilibili.com", False)]
    # buvid4 在 passport 子域未登录态记录里是 host-only，只归属 passport
    assert any(r["name"] == "buvid4" and r["domain"] == "passport.bilibili.com" and r["host_only"]
               for r in ba._COOKIES["passport.bilibili.com"]["jar"])

    # passport 子域下发同名父域删除 Cookie：必须跨条目彻底删除，不能留下 www 里的旧副本
    f3 = make_flow(
        "https://passport.bilibili.com/logout",
        headers={"set-cookie": "SESSDATA=; Domain=.bilibili.com; Path=/; Max-Age=0"},
        req_headers={"cookie": "SESSDATA=two"},
    )
    assert ba._update_response_cookies(f3) is True
    for hk, ent in ba._COOKIES.items():
        assert not any(r.get("name") == "SESSDATA" for r in ent.get("jar", [])), hk
        assert "SESSDATA" not in (ent.get("cookies") or {}), hk
    # passport 的 host-only buvid4 不应被父域删除误伤
    assert any(r["name"] == "buvid4" for r in ba._COOKIES["passport.bilibili.com"]["jar"])

    # Cookie 前缀规则
    assert ba._parse_set_cookie("__Secure-1PSID=x", "www.youtube.com", "/", 1000) is None
    ok = ba._parse_set_cookie("__Secure-1PSID=x; Secure; Path=/", "www.youtube.com", "/", 1000)
    assert ok and ok["value"] == "x" and ok["secure"] is True
    assert ba._parse_set_cookie("__Host-abc=1; Path=/", "www.youtube.com", "/", 1000) is None
    assert ba._parse_set_cookie("__Host-abc=1; Secure; Path=/; Domain=www.youtube.com",
                                "www.youtube.com", "/", 1000) is None
    assert ba._parse_set_cookie("__Host-abc=1; Secure; Path=/sub", "www.youtube.com", "/", 1000) is None
    h_ok = ba._parse_set_cookie("__Host-abc=1; Secure; Path=/", "www.youtube.com", "/", 1000)
    assert h_ok and h_ok["host_only"] is True and h_ok["path"] == "/"


def test_auth_cookie_priority_in_eviction_and_header_sorting():
    # 超出 600 条 jar / 200 条旧字段时，适配表登记的登录态 Cookie 优先保留
    ent = {
        "jar": ([{"name": "SESSDATA", "value": "auth", "domain": "bilibili.com", "host_only": False,
                  "path": "/", "secure": True, "httponly": True, "expires": 0, "ts": 1.0}]
                + [{"name": "x%d" % i, "value": "v", "domain": "bilibili.com", "host_only": False,
                    "path": "/", "secure": False, "httponly": False, "expires": 0, "ts": 10.0 + i}
                   for i in range(605)]),
        "cookies": dict([("SESSDATA", "auth")] + [("o%d" % i, "v") for i in range(205)]),
    }
    ba._cookie_trim_entry(ent, "www.bilibili.com")
    assert len(ent["jar"]) == 600 and len(ent["cookies"]) == 200
    assert any(r["name"] == "SESSDATA" for r in ent["jar"])
    assert "SESSDATA" in ent["cookies"]

    now = int(time.time())
    _write_cookies({
        "www.bilibili.com": {
            "cookies": {},
            "ts": 100,
            "jar": [
                {"name": "aaa_other", "value": "1", "domain": "bilibili.com", "host_only": False,
                 "path": "/", "secure": False, "httponly": False, "expires": now + 3600, "ts": 200},
                {"name": "SESSDATA", "value": "auth", "domain": "bilibili.com", "host_only": False,
                 "path": "/", "secure": True, "httponly": True, "expires": now + 3600, "ts": 100},
            ],
        },
    })
    hdr = bw._cookie_header_for_url("https://www.bilibili.com/video/BV1xx411c7mD")
    assert hdr.startswith("SESSDATA=auth;") and "aaa_other=1" in hdr


def test_cookie_jar_rejects_malformed_host_only_scope_and_preserves_http_only_value():
    now = int(time.time())
    _write_cookies({
        "www.bilibili.com": {
            "cookies": {},
            "ts": 100,
            "jar": [
                # 非法：host-only 却声称属于父域，写 jar 时必须拒绝，避免扩大作用域
                {"name": "evil_ho", "value": "x", "domain": "bilibili.com", "host_only": True,
                 "path": "/", "secure": False, "httponly": False, "expires": now + 3600, "ts": 100},
                {"name": "ok_ho", "value": "y", "domain": "www.bilibili.com", "host_only": True,
                 "path": "/", "secure": True, "httponly": True, "expires": now + 3600, "ts": 100},
            ],
        },
    })
    jar = bw._write_cookie_jar()
    text = open(jar, "r", encoding="utf-8").read()
    rows = [l.split("\t") for l in text.splitlines() if l and not l.startswith("#")]
    names = {r[5]: r for r in rows}
    assert "evil_ho" not in names
    assert names["ok_ho"][0] == "www.bilibili.com" and names["ok_ho"][1] == "FALSE"
    assert names["ok_ho"][6] == "y"

def test_all_109_sites_media_cookie_propagation_and_third_party_isolation():
    now = int(time.time())
    for site in sr.all_sites():
        sid = site["id"]
        ad = sr.get_site_adapter(site_id=sid)
        cookie_name = ad["auth_cookies"][0]
        cookie_domain = ad["cookie_domains"][0]
        token = "tok_" + sid
        _write_cookies({
            cookie_domain: {
                "cookies": {}, "ts": 100,
                "jar": [{
                    "name": cookie_name, "value": token, "domain": cookie_domain,
                    "host_only": False, "path": "/", "secure": True, "httponly": True,
                    "expires": now + 3600, "ts": 100,
                }],
            },
        })
        for md in ad["media_domains"]:
            hdr = bw._cookie_header_for_url(
                "https://%s/video.m4s" % md, page_url=ad["referer"],
                site_id=sid, site=ad["zh"])
            assert "%s=%s" % (cookie_name, token) in hdr, (sid, md, cookie_name, hdr)
        bad = bw._cookie_header_for_url(
            "https://evil.example/video.m4s", page_url=ad["referer"],
            site_id=sid, site=ad["zh"])
        assert token not in bad, (sid, bad)


def test_shared_parent_subdomain_cookie_not_leaked_to_sibling_site():
    now = int(time.time())
    _write_cookies({
        "v.qq.com": {
            "cookies": {"vqq_vusession": "legacy_tx"},
            "ts": 100,
            "jar": [{
                "name": "vqq_vusession", "value": "tx", "domain": "v.qq.com",
                "host_only": False, "path": "/", "secure": True, "httponly": True,
                "expires": now + 3600, "ts": 100,
            }],
        },
        "qq.com": {
            "cookies": {"pgv_pvid": "shared"},
            "ts": 100,
            "jar": [{
                "name": "pgv_pvid", "value": "shared", "domain": "qq.com",
                "host_only": False, "path": "/", "secure": True, "httponly": False,
                "expires": now + 3600, "ts": 100,
            }],
        },
    })
    # 微视适配表不含 v.qq.com：即使同属 qq.com 父域，也不能把腾讯视频子域 Cookie 发给微视
    h_weishi = bw._cookie_header_for_url(
        "https://weishi.qq.com/video", page_url="https://weishi.qq.com/",
        site_id="weishi", site="微视")
    assert "vqq_vusession" not in h_weishi and "legacy_tx" not in h_weishi
    assert "pgv_pvid=shared" in h_weishi   # qq.com 父域 Cookie 浏览器标准允许
    # 腾讯视频自己（站点域和媒体域）正常携带
    h_tx = bw._cookie_header_for_url(
        "https://v.qq.com/x/cover/demo.html", page_url="https://v.qq.com/",
        site_id="tencent", site="腾讯视频")
    assert "vqq_vusession=tx" in h_tx
    h_tx_cdn = bw._cookie_header_for_url(
        "https://qq.com/abc.mp4", page_url="https://v.qq.com/x/cover/demo.html",
        site_id="tencent", site="腾讯视频")
    assert "vqq_vusession=tx" in h_tx_cdn
    # 仅旧字段（无结构化 jar）的 v.qq.com Cookie 也不能被微视误带
    _write_cookies({"v.qq.com": {"cookies": {"vqq_vusession": "legacy_tx"}, "ts": 100}})
    h_weishi2 = bw._cookie_header_for_url(
        "https://weishi.qq.com/video", page_url="https://weishi.qq.com/",
        site_id="weishi", site="微视")
    assert "legacy_tx" not in h_weishi2

def test_shared_parent_direct_media_uses_referer_site_not_media_host():
    flow = make_flow(
        "https://qq.com/weishi-demo.mp4",
        headers={"content-type": "video/mp4", "content-length": "200000",
                 "content-range": "bytes 0-199999/200000"},
        req_headers={"referer": "https://weishi.qq.com/x/cover/demo.html",
                     "origin": "https://weishi.qq.com",
                     "user-agent": "Mozilla/5.0 Chrome/126.0",
                     "cookie": "pgv_pvid=1"},
    )
    ba._handle_direct_media(flow, flow.request.pretty_url, "video/mp4", "/weishi-demo.mp4")
    jobs = [json.loads(x) for x in open(ba.JOBS, "r", encoding="utf-8") if x.strip()]
    assert len(jobs) == 1
    job = jobs[0]
    assert job["site"] == "微视" and job["site_id"] == "weishi"
    assert job["headers"]["referer"] == "https://weishi.qq.com/x/cover/demo.html"
    assert job["headers"]["origin"] == "https://weishi.qq.com"

def test_all_109_sites_addon_captures_site_cookie_and_worker_delivers_to_media():
    """全量 118 站：按各站 Origin 下发带 Domain/Path/Secure 的 Set-Cookie -> 插件采集 -> 入队强制落盘
    -> worker 对该站全部媒体 CDN 域携带该 Cookie，且不泄露给第三方域。"""
    now = int(time.time())
    assert os.path.abspath(ba.COOKIES) == os.path.abspath(bw.COOKIES)
    for site in sr.all_sites():
        sid = site["id"]
        ad = sr.get_site_adapter(site_id=sid)
        origin_host = urlparse(ad["origin"]).hostname or ""
        dom = next(d for d in ad["cookie_domains"]
                   if origin_host == d or origin_host.endswith("." + d))
        name = ad["auth_cookies"][0]
        token = "v_" + sid
        with ba._LOCK:
            ba._COOKIES.clear()
        page_url = ad["origin"].rstrip("/") + "/watch/demo"
        flow = make_flow(
            page_url,
            headers={"set-cookie": "%s=%s; Domain=.%s; Path=/; Secure; HttpOnly; Max-Age=3600" % (name, token, dom)},
            req_headers={"user-agent": "Mozilla/5.0 Chrome/126.0", "referer": ad["referer"]},
        )
        assert ba._update_response_cookies(flow) is True, sid
        # 入队必须强制落盘新 Cookie
        assert ba._enqueue_job("sitecookie:" + sid, "page", page_url, ad["zh"], "演示") is True, sid
        saved = json.load(open(ba.COOKIES, "r", encoding="utf-8"))
        jar = saved.get(origin_host, {}).get("jar") or []
        rec = [x for x in jar if x.get("name") == name]
        assert rec and rec[0]["value"] == token and rec[0]["domain"] == dom, (sid, saved)
        assert rec[0]["secure"] is True and rec[0]["httponly"] is True
        assert rec[0]["expires"] > now + 3000
        for md in ad["media_domains"]:
            hdr = bw._cookie_header_for_url(
                "https://%s/video.m4s" % md, page_url=page_url, site_id=sid, site=ad["zh"])
            assert "%s=%s" % (name, token) in hdr, (sid, md, name, hdr)
        assert token not in bw._cookie_header_for_url(
            "https://evil.example/v.m4s", page_url=page_url, site_id=sid, site=ad["zh"]), sid

def test_run_ytdlp_hls_uses_site_label_and_origin_for_shared_parent_domain(monkeypatch, tmp_path):
    calls = []
    outfile = tmp_path / "live.mp4"
    outfile.write_bytes(b"\x00" * 40000)
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda url: False)
    monkeypatch.setattr(bw, "_ytdlp_path", lambda: "/fake/yt-dlp")
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    monkeypatch.setattr(bw, "_write_cookie_jar", lambda: "")
    monkeypatch.setattr(bw, "_youtube_fallback_arg_sets", lambda url: [])
    monkeypatch.setattr(bw, "_proxy_for_request", lambda url: "")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda url: "")

    def fake_once(args, out_dir, site="", title_hint="", progress_key=""):
        calls.append(args)
        return 0, str(outfile), False, []

    monkeypatch.setattr(bw, "_run_ytdlp_once", fake_once)
    fp, err = bw._run_ytdlp("https://qq.com/live/master.m3u8", site="微视", extra_kind="hls")
    assert fp == str(outfile) and err == ""
    args = calls[0]
    assert args[args.index("--referer") + 1] == "https://weishi.qq.com/"
    assert args[args.index("--add-header") + 1] == "Origin:https://weishi.qq.com"
    calls.clear()
    # 普通 page 任务不强行加 Origin，避免影响站点页面提取
    fp2, err2 = bw._run_ytdlp("https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                              site="YouTube", extra_kind="page")
    assert fp2 == str(outfile) and err2 == ""
    args2 = calls[0]
    assert "--add-header" not in args2

def test_cross_subdomain_duplicate_record_cleanup_removes_stale_legacy_value():
    now = int(time.time())
    with ba._LOCK:
        ba._COOKIES.clear()
        ba._COOKIES["www.bilibili.com"] = {
            "ts": 300,
            "jar": [{"name": "SESSDATA", "value": "old", "domain": "bilibili.com", "host_only": False,
                     "path": "/", "secure": True, "httponly": True, "expires": now + 3600, "ts": 100}],
            "cookies": {"SESSDATA": "old"},
        }
        ba._COOKIES["passport.bilibili.com"] = {
            "ts": 200,
            "jar": [{"name": "SESSDATA", "value": "new", "domain": "bilibili.com", "host_only": False,
                     "path": "/", "secure": True, "httponly": True, "expires": now + 3600, "ts": 200}],
            "cookies": {"SESSDATA": "new"},
        }
    rec = ba._parse_set_cookie("SESSDATA=newest; Domain=.bilibili.com; Path=/; Secure; HttpOnly; Max-Age=3600",
                               "passport.bilibili.com", "/", now)
    assert ba._apply_cookie_record("passport.bilibili.com", rec) is True
    with ba._LOCK:
        assert not any(x["name"] == "SESSDATA" for x in ba._COOKIES["www.bilibili.com"]["jar"])
        assert ba._COOKIES["www.bilibili.com"]["cookies"].get("SESSDATA") in (None, "newest")
        assert any(x["name"] == "SESSDATA" and x["value"] == "newest"
                   for x in ba._COOKIES["passport.bilibili.com"]["jar"])
        assert ba._COOKIES["passport.bilibili.com"]["cookies"]["SESSDATA"] == "newest"
    ba._save_cookies(force=True)
    hdr = bw._cookie_header_for_url("https://www.bilibili.com/video/BV1xx411c7mD")
    assert hdr == "SESSDATA=newest"

def test_cross_domain_media_only_forwards_registered_auth_cookies():
    now = int(time.time())
    _write_cookies({
        "www.bilibili.com": {
            "cookies": {},
            "ts": 100,
            "jar": [
                {"name": "SESSDATA", "value": "auth", "domain": "bilibili.com", "host_only": False,
                 "path": "/", "secure": True, "httponly": True, "expires": now + 3600, "ts": 100},
                {"name": "private_note", "value": "secret", "domain": "bilibili.com", "host_only": False,
                 "path": "/", "secure": True, "httponly": False, "expires": now + 3600, "ts": 100},
            ],
        },
        "v.qq.com": {
            "cookies": {"vqq_vusession": "legacy_tx", "private_tx": "secret_tx"},
            "ts": 100,
        },
    })
    # 跨站媒体 CDN（bilivideo）：只带适配表登记的登录态 Cookie
    h_cdn = bw._cookie_header_for_url(
        "https://upos-sz-mirrorcos.bilivideo.com/x.m4s",
        page_url="https://www.bilibili.com/video/BV1xx411c7mD",
        site_id="bilibili", site="哔哩哔哩")
    assert "SESSDATA=auth" in h_cdn and "private_note" not in h_cdn
    # 标准同域/B站页面：浏览器本来就会带的非登录态 Cookie 仍正常携带
    h_std = bw._cookie_header_for_url("https://www.bilibili.com/video/BV1xx411c7mD")
    assert "SESSDATA=auth" in h_std and "private_note=secret" in h_std
    # 旧字段跨域映射同样只允许登录态 Cookie
    h_tx = bw._cookie_header_for_url(
        "https://qq.com/video.m4s", page_url="https://v.qq.com/x/cover/demo.html",
        site_id="tencent", site="腾讯视频")
    assert "vqq_vusession=legacy_tx" in h_tx and "private_tx" not in h_tx

def test_redirect_handler_recomputes_or_strips_cookie_across_hosts():
    import urllib.request
    req = urllib.request.Request(
        "https://upos-sz-mirrorcos.bilivideo.com/a.mp4",
        headers={"Cookie": "SESSDATA=secret", "Referer": "https://www.bilibili.com/video/BV1xx411c7mD"},
    )
    handler = bw._SafeRedirectHandler(
        lambda newurl: bw._cookie_header_for_url(newurl, page_url="https://www.bilibili.com/video/BV1xx411c7mD",
                                                site_id="bilibili", site="哔哩哔哩"))
    # 同主机的重定向原样保留 Cookie/Referer
    same = handler.redirect_request(req, None, 302, "Found", {}, "https://upos-sz-mirrorcos.bilivideo.com/b.mp4")
    assert same is not None and same.get_header("Cookie") == "SESSDATA=secret"
    # 跳到无关主机：剥离 Cookie，避免凭证泄露
    evil = handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/b.mp4")
    assert evil is not None and not evil.get_header("Cookie")
    # 跳到本站另一合法域名：按适配表和新 URL 重新计算应带的 Cookie，而不是照搬旧头
    with open(bw.COOKIES, "w", encoding="utf-8") as f:
        json.dump({
            "www.bilibili.com": {
                "ts": 100,
                "jar": [{"name": "SESSDATA", "value": "fresh", "domain": "bilibili.com", "host_only": False,
                         "path": "/", "secure": True, "httponly": True, "expires": int(time.time()) + 3600,
                         "ts": 100}],
                "cookies": {"SESSDATA": "fresh"},
            },
        }, f)
    req2 = urllib.request.Request("https://www.bilibili.com/a", headers={"Cookie": "SESSDATA=old"})
    h2 = bw._SafeRedirectHandler(
        lambda newurl: bw._cookie_header_for_url(newurl, page_url="https://www.bilibili.com/video/BV1xx411c7mD",
                                                site_id="bilibili", site="哔哩哔哩"))
    good = h2.redirect_request(req2, None, 302, "Found", {}, "https://upos-sz-mirrorcos.bilivideo.com/b.mp4")
    assert good is not None and good.get_header("Cookie") == "SESSDATA=fresh"

def test_live_page_job_recomputes_stream_cookie_instead_of_forwarding_page_cookie(monkeypatch):
    now = int(time.time())
    _write_cookies({
        "live.bilibili.com": {
            "cookies": {"SESSDATA": "auth_stream", "private_page": "secret"},
            "ts": 100,
            "jar": [
                {"name": "SESSDATA", "value": "auth_stream", "domain": "bilibili.com", "host_only": False,
                 "path": "/", "secure": True, "httponly": True, "expires": now + 3600, "ts": 100},
                {"name": "private_page", "value": "secret", "domain": "bilibili.com", "host_only": False,
                 "path": "/", "secure": True, "httponly": False, "expires": now + 3600, "ts": 100},
            ],
        },
    })
    captured = {}
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    def fake_record(urls, dest, hdr, max_sec, proxy=""):
        captured.update(urls=list(urls), hdr=dict(hdr))
        return False, "simulated stop", False
    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    job = {
        "key": "live:test", "kind": "page", "url": "https://live.bilibili.com/123",
        "site": "B站", "site_id": "bilibili", "title": "直播测试",
        "page_url": "https://live.bilibili.com/123",
        "headers": {
            "referer": "https://live.bilibili.com/123",
            "origin": "https://live.bilibili.com",
            "user_agent": "UA",
            "cookie": "SESSDATA=page_old; private_page=secret",
        },
    }
    live_info = {
        "type": "page",
        "urls": ["https://pull-flv.bilivideo.com/live/stream.flv"],
        # 即使旧格式/解析器 info 里混入了页面 Cookie，只要没标记本流明确给出，也要按流地址重算
        "headers": {"Referer": "https://live.bilibili.com/123?from=info",
                    "cookie": "SESSDATA=page_old; private_page=secret"},
    }
    res = bw._process_live_job(job, live_info)
    assert res["status"] == "failed"
    ck = captured["hdr"].get("cookie") or captured["hdr"].get("Cookie") or ""
    assert "SESSDATA=auth_stream" in ck and "private_page" not in ck, ck
    assert captured["hdr"].get("referer") == "https://live.bilibili.com/123?from=info"
    # 直链直播任务的头来自媒体请求本身，保持原样
    captured.clear()
    direct_job = {
        "key": "live:direct", "kind": "direct", "url": "https://pull-flv.bilivideo.com/live/stream.flv",
        "site": "B站", "site_id": "bilibili", "title": "直链直播",
        "headers": {"referer": "https://live.bilibili.com/123", "user_agent": "UA",
                    "cookie": "SESSDATA=media_request_cookie"},
    }
    bw._process_live_job(direct_job, {})
    ck2 = captured["hdr"].get("cookie") or ""
    assert "SESSDATA=media_request_cookie" in ck2

def test_redirect_handler_keeps_same_host_cookie_when_provider_empty_and_strips_on_downgrade():
    import urllib.request
    req = urllib.request.Request("https://www.bilibili.com/a", headers={"Cookie": "SESSDATA=manual"})
    # 同主机、provider 暂时查不到（例如未落盘的手动 Cookie）：保留原 Cookie 避免误丢登录态
    h = bw._SafeRedirectHandler(lambda u: "")
    same = h.redirect_request(req, None, 302, "Found", {}, "https://www.bilibili.com/b")
    assert same is not None and same.get_header("Cookie") == "SESSDATA=manual"
    # HTTPS -> HTTP 降级：即使同主机也剥离 Cookie
    h_none = bw._SafeRedirectHandler()
    down = h_none.redirect_request(req, None, 302, "Found", {}, "http://www.bilibili.com/b")
    assert down is not None and not down.get_header("Cookie")
    cross = h.redirect_request(req, None, 302, "Found", {}, "https://evil.example/b")
    assert cross is not None and not cross.get_header("Cookie")


def test_live_page_job_strips_page_cookie_when_no_stream_cookie_available(monkeypatch):
    _write_cookies({})
    captured = {}
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    def fake_record(urls, dest, hdr, max_sec, proxy=""):
        captured.update(hdr=dict(hdr))
        return False, "simulated stop", False
    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    job = {
        "key": "live:empty", "kind": "page", "url": "https://live.bilibili.com/999",
        "site": "B站", "site_id": "bilibili", "title": "无 Cookie 直播",
        "page_url": "https://live.bilibili.com/999",
        "headers": {"cookie": "SESSDATA=page_only_secret", "user_agent": "UA"},
    }
    bw._process_live_job(job, {
        "type": "page",
        "urls": ["https://pull-flv.bilivideo.com/live/stream.flv"],
        "headers": {"Referer": "https://live.bilibili.com/999"},
    })
    assert not captured["hdr"].get("cookie") and not captured["hdr"].get("Cookie")


def test_live_page_job_uses_explicit_stream_cookie_only_when_tagged(monkeypatch):
    _write_cookies({})
    captured = {}
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    def fake_record(urls, dest, hdr, max_sec, proxy=""):
        captured.update(hdr=dict(hdr))
        return False, "simulated stop", False
    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    base_job = {
        "key": "live:explicit", "kind": "page", "url": "https://live.bilibili.com/1",
        "site": "B站", "site_id": "bilibili", "title": "测试",
        "page_url": "https://live.bilibili.com/1",
        "headers": {"cookie": "SESSDATA=page_cookie", "user_agent": "UA"},
    }
    info = {"type": "page", "urls": ["https://pull-flv.bilivideo.com/live/stream.flv"],
            "headers": {"cookie": "STREAM_TOKEN=from_extractor"}, "stream_cookie_explicit": True}
    bw._process_live_job(base_job, info)
    assert (captured["hdr"].get("cookie") or "") == "STREAM_TOKEN=from_extractor"


def test_probe_hls_live_recomputes_cookie_for_cross_host_sub_playlist(monkeypatch):
    now = int(time.time())
    _write_cookies({
        "live.bilibili.com": {
            "ts": 100,
            "cookies": {"SESSDATA": "auth", "private_page": "secret"},
            "jar": [
                {"name": "SESSDATA", "value": "auth", "domain": "bilibili.com", "host_only": False,
                 "path": "/", "secure": True, "httponly": True, "expires": now + 3600, "ts": 100},
                {"name": "private_page", "value": "secret", "domain": "bilibili.com", "host_only": False,
                 "path": "/", "secure": True, "httponly": False, "expires": now + 3600, "ts": 100},
            ],
        },
    })
    calls = []
    def fake_get(url, hdr=None, proxy="", timeout=6.0, max_bytes=300000):
        calls.append((url, dict(hdr or {})))
        if len(calls) == 1:
            return "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\nhttps://other-cdn.bilivideo.com/live/sub/playlist.m3u8\n"
        return "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\nseg1.ts\n"
    monkeypatch.setattr(bw, "_http_get_text", fake_get)
    hdr = {"referer": "https://live.bilibili.com/1", "cookie": "SESSDATA=page; private_page=secret"}
    assert bw._probe_hls_live("https://pull-flv.bilivideo.com/live/master.m3u8", hdr,
                              site_id="bilibili", site="B站",
                              page_url="https://live.bilibili.com/1") is True
    assert len(calls) == 2
    assert "SESSDATA=auth" in calls[1][1].get("cookie", "")
    assert "private_page" not in calls[1][1].get("cookie", "")


def test_site_label_prefix_does_not_false_match_single_char_x_alias():
    assert sr.site_id_from_label("X") == "x"
    assert sr.site_id_from_label("XHamster") == ""
    assert sr.site_id_from_label("Xvideos") == "xvideos"
    assert sr.site_id_from_label("B站直播") == "bilibili"
    assert sr.site_id_from_label("腾讯视频 1080P") == "tencent"


@pytest.mark.parametrize("suffix", ["org.cn", "net.cn", "gov.cn", "com.vn", "co.id", "co.th", "com.my", "co.il"])
def test_cookie_domain_rejects_common_multilevel_public_suffixes(suffix):
    host = "foo." + suffix
    assert ba._cookie_domain_allowed(host, suffix) is False
    assert ba._parse_set_cookie("sid=1; Domain=." + suffix + "; Path=/", host, "/", 1000) is None


def test_request_observed_cookie_refresh_clears_expired_timestamp():
    now = int(time.time())
    ba._COOKIES.clear()
    ba._COOKIES["www.bilibili.com"] = {
        "ts": now - 100,
        "jar": [{"name": "SESSDATA", "value": "old", "domain": "bilibili.com", "host_only": False,
                 "path": "/", "secure": True, "httponly": True, "expires": now - 10, "ts": now - 100}],
        "cookies": {"SESSDATA": "old"},
    }
    flow = make_flow("https://www.bilibili.com/video/BV1xx411c7mD",
                     req_headers={"cookie": "SESSDATA=refreshed"})
    ba._update_cookies(flow)
    rec = ba._COOKIES["www.bilibili.com"]["jar"][0]
    assert rec["value"] == "refreshed" and int(rec.get("expires") or 0) == 0
    # 插件落盘后 worker 必须能再次带上刷新后的登录态
    ba._save_cookies(force=True)
    h = bw._cookie_header_for_url("https://www.bilibili.com/video/BV1xx411c7mD",
                                  site_id="bilibili", site="B站")
    assert "SESSDATA=refreshed" in h


def test_corrupted_cookie_timestamp_does_not_drop_cookie_or_crash_jar_export():
    _write_cookies({
        "live.bilibili.com": {
            "ts": "bad-ts",
            "jar": [{"name": "SESSDATA", "value": "still-good", "domain": "bilibili.com",
                     "host_only": False, "path": "/", "secure": True, "httponly": True,
                     "expires": 0, "ts": "bad-ts"}],
            "cookies": {},
        },
    })
    h = bw._cookie_header_for_url("https://live.bilibili.com/1", site_id="bilibili", site="B站")
    assert "SESSDATA=still-good" in h
    jar = bw._write_cookie_jar()
    assert jar and os.path.isfile(jar)
    content = open(jar, "r", encoding="utf-8").read()
    assert "SESSDATA" in content and "still-good" in content


def test_atomic_json_and_cookie_jar_use_unique_temp_files_under_concurrency(monkeypatch, tmp_path):
    # 共享临时文件并发写会互相截断；验证每个线程使用独立临时文件并最终得到合法 JSON
    barrier = threading.Barrier(2)
    replace_sources = []
    orig_replace = ba.os.replace
    def slow_replace(src, dst):
        replace_sources.append(src)
        try:
            barrier.wait(timeout=2)
        except Exception:
            pass
        orig_replace(src, dst)
    monkeypatch.setattr(ba.os, "replace", slow_replace)
    target = str(tmp_path / "state.json")
    errs = []
    def worker_addon(idx):
        try:
            ba._atomic_json(target, {"idx": idx, "data": "x" * 1000})
        except Exception as e:
            errs.append(e)
    threads = [threading.Thread(target=worker_addon, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errs
    # Windows 上目标文件可能被短暂占用，_atomic_json 会原样重试同一个线程独立临时文件；
    # 关键断言是每个线程各自使用不同的临时文件，且最终 JSON 完整可读。
    assert len(replace_sources) >= 2 and len(set(replace_sources)) == 2
    assert json.load(open(target, "r", encoding="utf-8"))["data"] == "x" * 1000

    # worker 导出 cookies.txt 同样使用线程独立临时文件
    _write_cookies({
        "www.bilibili.com": {
            "ts": 100,
            "jar": [{"name": "SESSDATA", "value": "v", "domain": "bilibili.com", "host_only": False,
                     "path": "/", "secure": True, "httponly": True, "expires": 0, "ts": 100}],
            "cookies": {},
        },
    })
    barrier2 = threading.Barrier(2)
    jar_sources = []
    orig_replace2 = bw.os.replace
    def slow_replace2(src, dst):
        jar_sources.append(src)
        try:
            barrier2.wait(timeout=2)
        except Exception:
            pass
        orig_replace2(src, dst)
    monkeypatch.setattr(bw.os, "replace", slow_replace2)
    errs2 = []
    def worker_jar():
        try:
            assert bw._write_cookie_jar()
        except Exception as e:
            errs2.append(e)
    threads2 = [threading.Thread(target=worker_jar) for _ in range(2)]
    for t in threads2:
        t.start()
    for t in threads2:
        t.join()
    assert not errs2
    assert len(jar_sources) >= 2 and len(set(jar_sources)) == 2
    assert os.path.isfile(bw.COOKIE_JAR)

def test_download_direct_validates_mp4_structure_even_without_content_length(monkeypatch, tmp_path):
    class FakeResp:
        status = 200
        def __init__(self, data):
            self.headers = {}
            self._data = data
            self._done = False
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self, n=-1):
            if self._done:
                return b""
            self._done = True
            return self._data

    class FakeOpener:
        data = b""
        def open(self, req, timeout=45):
            return FakeResp(self.data)

    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: FakeOpener())
    # 完整 MP4 且服务器未给 Content-Length：应正常保存
    FakeOpener.data = _valid_mp4(40000)
    ok_path = tmp_path / "ok_no_len.mp4"
    assert bw._download_direct("https://cdn.example.com/ok.mp4", str(ok_path), {}) == 40000
    assert ok_path.exists()
    # 同一 MP4 被截断（mdat 声明长度超出实际 EOF）：必须拒绝，不能保存残片
    FakeOpener.data = _valid_mp4(40000)[:35000]
    bad_path = tmp_path / "truncated.mp4"
    with pytest.raises(RuntimeError, match="MP4"):
        bw._download_direct("https://cdn.example.com/bad.mp4", str(bad_path), {})
    assert not bad_path.exists() and not (tmp_path / "bad.mp4.part").exists()
    # 非 MP4 垃圾内容（例如被拦截返回的大错误页）同样拒绝
    FakeOpener.data = b"0" * 40000
    bad2 = tmp_path / "garbage.mp4"
    with pytest.raises(RuntimeError, match="MP4"):
        bw._download_direct("https://cdn.example.com/garbage.mp4", str(bad2), {})
    assert not bad2.exists()


def test_quick_file_ok_requires_webm_ebml_header(monkeypatch, tmp_path):
    fake = tmp_path / "fake.webm"
    fake.write_bytes(b"0" * (200 * 1024))
    assert bw._quick_file_ok(str(fake), ".webm") is False
    from media_fixtures import VALID_WEBM
    real = tmp_path / "real.webm"
    real.write_bytes(VALID_WEBM)
    assert bw._quick_file_ok(str(real), ".webm") is True


def test_multilevel_cc_suffix_not_collapsed_to_public_suffix():
    assert bw._base_domain("www.foo.com.vn") == "foo.com.vn"
    assert bw._base_domain("a.b.co.th") == "b.co.th"
    assert bw._base_domain("cdn.shop.co.id") == "shop.co.id"
    # 旧版兼容字段导出的 Cookie 域也必须归一化到注册域，不能写成 .com.vn 跨站共享
    _write_cookies({
        "www.foo.com.vn": {"ts": 100, "cookies": {"SESSION": "secret"}, "jar": []},
    })
    jar = bw._write_cookie_jar()
    text = open(jar, "r", encoding="utf-8").read()
    assert ".foo.com.vn" in text
    assert not any(line.startswith(".com.vn\t") for line in text.splitlines())


def test_headers_for_media_origin_only_prefers_recent_page_not_origin_root():
    ba._note_site_page("https://www.bilibili.com/video/BV1xx411c7mD")
    flow = make_flow("https://upos-sz-mirrorcos.bilivideo.com/x.m4s",
                     req_headers={"user-agent": "Mozilla/5.0", "origin": "https://www.bilibili.com"})
    hdr = ba._headers_for_media(flow)
    assert hdr["referer"] == "https://www.bilibili.com/video/BV1xx411c7mD"
    assert hdr["origin"] == "https://www.bilibili.com"
    # 未知站点只有 Origin 时仍保留 Origin 作为兜底 Referer
    flow2 = make_flow("https://cdn.example.com/x.mp4",
                      req_headers={"origin": "https://unknown.example"})
    assert ba._headers_for_media(flow2)["referer"] == "https://unknown.example"


def test_direct_media_quicktime_keeps_mov_extension():
    flow = make_flow(
        "https://cdn.example.com/clip.mov",
        headers={"content-type": "video/quicktime", "content-length": "200000"},
        req_headers={"user-agent": "Mozilla/5.0"},
    )
    ba._handle_direct_media(flow, flow.request.pretty_url, "video/quicktime", "/clip.mov")
    jobs = [json.loads(x) for x in open(ba.JOBS, "r", encoding="utf-8") if x.strip()]
    assert jobs and jobs[-1]["ext"] == ".mov"


def test_apply_cookie_record_tolerates_corrupted_owner_ts():
    with ba._LOCK:
        ba._COOKIES.clear()
        ba._COOKIES.update({
            "www.bilibili.com": {
                "ts": "bad",
                "jar": [{"name": "SESSDATA", "value": "old", "domain": "bilibili.com",
                         "host_only": False, "path": "/", "secure": True, "httponly": True,
                         "expires": 0, "ts": 1}],
                "cookies": {"SESSDATA": "old"},
            },
            "live.bilibili.com": {
                "ts": 10,
                "jar": [{"name": "SESSDATA", "value": "newer", "domain": "bilibili.com",
                         "host_only": False, "path": "/", "secure": True, "httponly": True,
                         "expires": 0, "ts": 10}],
                "cookies": {"SESSDATA": "newer"},
            },
        })
    rec = {"name": "SESSDATA", "value": "fresh", "domain": "bilibili.com", "host_only": False,
           "path": "/", "secure": True, "httponly": True, "expires": 0, "ts": 20}
    assert ba._apply_cookie_record("live.bilibili.com", rec) is True
    assert ba._COOKIES["live.bilibili.com"]["cookies"]["SESSDATA"] == "fresh"
    assert not any(x.get("name") == "SESSDATA" for x in ba._COOKIES["www.bilibili.com"]["jar"])
    # 旧版 cookies 字段会同步为最新值（兼容旧 worker），绝不能保留旧值
    assert ba._COOKIES["www.bilibili.com"]["cookies"]["SESSDATA"] == "fresh"


def test_update_cookies_tolerates_corrupted_record_ts():
    with ba._LOCK:
        ba._COOKIES.clear()
        ba._COOKIES.update({
            "www.bilibili.com": {
                "ts": 100,
                "jar": [
                    {"name": "SESSDATA", "value": "v1", "domain": "www.bilibili.com",
                     "host_only": True, "path": "/", "secure": False, "httponly": False,
                     "expires": 0, "ts": "bad"},
                    {"name": "SESSDATA", "value": "v2", "domain": "www.bilibili.com",
                     "host_only": True, "path": "/", "secure": False, "httponly": False,
                     "expires": 0, "ts": 5},
                ],
                "cookies": {"SESSDATA": "v2"},
            },
        })
    flow = make_flow("https://www.bilibili.com/video/BV1xx411c7mD",
                     req_headers={"cookie": "SESSDATA=refreshed"})
    ba._update_cookies(flow)
    recs = [x for x in ba._COOKIES["www.bilibili.com"]["jar"] if x.get("name") == "SESSDATA"]
    newest = max(recs, key=lambda x: bw._safe_float(x.get("ts"), 0.0))
    assert newest["value"] == "refreshed"
    assert ba._COOKIES["www.bilibili.com"]["cookies"]["SESSDATA"] == "refreshed"
    hdr = bw._cookie_header_for_url("https://www.bilibili.com/video/BV1xx411c7mD")
    assert "SESSDATA=refreshed" in hdr and "SESSDATA=v1" not in hdr


def test_atomic_json_retries_permission_error_like_windows_reader(monkeypatch, tmp_path):
    calls = {"n": 0}
    real_replace = ba.os.replace
    def flaky_replace(src, dst):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError("file in use")
        return real_replace(src, dst)
    monkeypatch.setattr(ba.os, "replace", flaky_replace)
    target = str(tmp_path / "retry.json")
    ba._atomic_json(target, {"ok": 1})
    assert calls["n"] == 3
    assert json.load(open(target, "r", encoding="utf-8")) == {"ok": 1}

def test_enqueue_job_separates_stale_partial_json_line():
    # 模拟上次进程半途退出留下没有换行的残缺 JSON：新任务必须另起一行，不能被粘成坏行
    os.makedirs(os.path.dirname(ba.JOBS), exist_ok=True)
    with open(ba.JOBS, "w", encoding="utf-8") as f:
        f.write('{"key":"truncated","kind":"page"')
    assert ba._enqueue_job("demo:recover", "page", "https://www.bilibili.com/video/BV1xx411c7mD",
                           "B站", "恢复测试", headers={"cookie": "x=1"}) is True
    lines = open(ba.JOBS, "r", encoding="utf-8").read().splitlines()
    assert len(lines) == 2
    # 第一行是旧残行（跳过即可），第二行必须是完整可解析的新任务
    with pytest.raises(Exception):
        json.loads(lines[0])
    job = json.loads(lines[1])
    assert job["key"] == "demo:recover" and job["title"] == "恢复测试"

def test_live_multi_url_across_different_base_domains_strips_cookie(monkeypatch):
    now = int(time.time())
    _write_cookies({
        "live.bilibili.com": {
            "ts": 100,
            "jar": [{"name": "SESSDATA", "value": "auth_stream", "domain": "bilibili.com",
                     "host_only": False, "path": "/", "secure": True, "httponly": True,
                     "expires": now + 3600, "ts": 100}],
            "cookies": {"SESSDATA": "auth_stream"},
        },
    })
    captured = {}
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    def fake_record(urls, dest, hdr, max_sec, proxy=""):
        captured.update(urls=list(urls), hdr=dict(hdr))
        return False, "simulated stop", False
    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    job = {
        "key": "live:multi", "kind": "page", "url": "https://live.bilibili.com/123",
        "site": "B站", "site_id": "bilibili", "title": "多流测试",
        "page_url": "https://live.bilibili.com/123",
        "headers": {"cookie": "SESSDATA=page_old", "user_agent": "UA"},
    }
    # 两个输入流属于不同注册域：不能把 B站 Cookie 一起发给另一个域
    bw._process_live_job(job, {"type": "page", "urls": [
        "https://pull-a.bilivideo.com/live/video.m3u8",
        "https://cdn.other.example/live/audio.m3u8",
    ]})
    assert not captured["hdr"].get("cookie") and not captured["hdr"].get("Cookie")
    # 同一注册域下的不同子域（CDN 多节点）保留重算后的 Cookie
    captured.clear()
    bw._process_live_job(job, {"type": "page", "urls": [
        "https://pull-a.bilivideo.com/live/video.m3u8",
        "https://pull-b.bilivideo.com/live/audio.m3u8",
    ]})
    ck = captured["hdr"].get("cookie") or ""
    assert "SESSDATA=auth_stream" in ck



@pytest.mark.parametrize("suffix", ["cloudfront.net", "github.io", "pages.dev", "vercel.app"])
def test_cookie_domain_rejects_private_public_suffixes(suffix):
    host = "tenant-a." + suffix
    assert ba._cookie_domain_allowed(host, suffix) is False
    assert ba._parse_set_cookie("sid=1; Domain=." + suffix + "; Path=/", host, "/", 1000) is None


def test_worker_base_domain_keeps_private_cdn_tenant_isolated():
    assert bw._base_domain("d123.cloudfront.net") == "d123.cloudfront.net"
    assert bw._base_domain("demo.pages.dev") == "demo.pages.dev"
    _write_cookies({
        "d123.cloudfront.net": {"ts": 100, "cookies": {"SESSION": "tenant"}, "jar": []},
    })
    text = open(bw._write_cookie_jar(), "r", encoding="utf-8").read()
    assert ".d123.cloudfront.net" in text
    assert not any(line.startswith(".cloudfront.net\t") for line in text.splitlines())


def test_worker_rejects_existing_public_suffix_cookie_records_and_legacy():
    # 旧版本可能已把 Domain=.cloudfront.net 写进 JSON；升级后不得继续导出/发送给任意租户子域
    _write_cookies({
        "d123.cloudfront.net": {
            "ts": 100,
            "jar": [{"name": "SHARED", "value": "leak", "domain": "cloudfront.net",
                     "host_only": False, "path": "/", "secure": True, "httponly": True,
                     "expires": 0, "ts": 100}],
            "cookies": {"OLD": "leak2"},
        },
    })
    jar = bw._write_cookie_jar()
    lines = open(jar, "r", encoding="utf-8").read().splitlines() if jar else []
    assert not any(line.startswith(".cloudfront.net\t") for line in lines)
    assert not any("SHARED" in line for line in lines)
    hdr = bw._cookie_header_for_url("https://d123.cloudfront.net/a.m3u8")
    assert "SHARED" not in hdr
    assert "OLD=leak2" in hdr  # 该 Cookie 属于租户自己的具体子域，可继续用于本子域

    _write_cookies({
        "cloudfront.net": {"ts": 100, "cookies": {"OLD": "leak3"}, "jar": []},
    })
    assert bw._cookie_header_for_url("https://d123.cloudfront.net/a.m3u8") == ""
    jar2 = bw._write_cookie_jar()
    lines2 = open(jar2, "r", encoding="utf-8").read().splitlines() if jar2 else []
    assert not any(line.startswith(".cloudfront.net\t") for line in lines2)
    assert bw._cookie_header_for_url("https://cloudfront.net/a.m3u8") == ""


def test_quick_file_ok_requires_mkv_ebml_header(tmp_path):
    bad = tmp_path / "fake.mkv"
    bad.write_bytes(b"<html><body>403 forbidden" + b"x" * 40000)
    assert bw._quick_file_ok(str(bad), ".mkv") is False
    from media_fixtures import VALID_MKV
    good = tmp_path / "real.mkv"
    good.write_bytes(VALID_MKV)
    assert bw._quick_file_ok(str(good), ".mkv") is True
