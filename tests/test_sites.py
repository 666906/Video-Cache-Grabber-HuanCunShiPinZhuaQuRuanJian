# -*- coding: utf-8 -*-
import pytest

import browser_addon as ba
import site_registry as sr


def test_registry_integrity_and_valid_modes():
    sites = sr.all_sites()
    assert sr.count_sites() == len(sites) >= 30
    ids = [s["id"] for s in sites]
    assert len(ids) == len(set(ids))
    for s in sites:
        assert s["zh"] and s["en"]
        assert isinstance(s["domains"], list) and s["domains"]
        assert s["mode"] in ("page", "special", "sniff")
        assert s["category"]
    m = sr.site_en_map()
    assert m["哔哩哔哩"] == "Bilibili"
    assert m["YouTube"] == "YouTube"


@pytest.mark.parametrize("host,path,site_id", [
    ("www.youtube.com", "/watch", "youtube"),
    ("youtu.be", "/dQw4w9WgXcQ", "youtube"),
    ("www.bilibili.com", "/video/BV1xx411c7mD", "bilibili"),
    ("www.douyin.com", "/video/7123456789012345678", "douyin"),
    ("vimeo.com", "/12345", "vimeo"),
    ("www.facebook.com", "/watch", "facebook"),
    ("www.facebook.com", "/watch/", "facebook"),
    ("www.facebook.com", "/share/r/abc/", "facebook"),
    ("www.twitch.tv", "/videos/123", "twitch"),
    ("www.twitch.tv", "/somechannel", "twitch"),
    ("kick.com", "/somechannel", "kick"),
    ("www.douyu.com", "/12345", "douyu"),
    ("www.huya.com", "/660000", "huya"),
])
def test_match_site_extended_rules(host, path, site_id):
    site = sr.match_site(host, path)
    assert site and site["id"] == site_id


@pytest.mark.parametrize("host,path", [
    ("www.twitch.tv", "/directory"),
    ("www.twitch.tv", "/videos"),
    ("www.kick.com", "/categories"),
    ("www.kick.com", "/videos"),
    ("www.douyu.com", "/"),
    ("www.huya.com", "/"),
])
def test_match_site_excludes_non_video_pages(host, path):
    site = sr.match_site(host, path)
    assert not site or site["id"] not in ("twitch", "kick", "douyu", "huya")


def test_parse_youtube_variants():
    vid = "dQw4w9WgXcQ"
    cases = [
        "https://www.youtube.com/watch?v=%s" % vid,
        "https://youtu.be/%s?t=10" % vid,
        "https://www.youtube.com/shorts/%s" % vid,
        "https://www.youtube.com/embed/%s" % vid,
        "https://m.youtube.com/watch?v=%s&feature=share" % vid,
    ]
    for u in cases:
        ref = ba.parse_page_url(u)
        assert ref and ref["key"] == "yt:" + vid and ref["id"] == vid
        assert ref["url"] == "https://www.youtube.com/watch?v=" + vid
        assert ref["site"] == "YouTube" and ref["enqueue"] is True
        assert ref["live_hint"] is False
    live = ba.parse_page_url("https://www.youtube.com/live/" + vid)
    assert live["key"] == "yt:" + vid and live["live_hint"] is True
    assert ba.parse_page_url("https://www.youtube.com/watch?v=bad") is None


def test_parse_x_status_and_broadcast():
    ref = ba.parse_page_url("https://x.com/someone/status/1234567890?s=20")
    assert ref["key"] == "x:1234567890"
    assert ref["url"] == "https://x.com/i/status/1234567890"
    assert ref["site"] == "X" and ref["enqueue"] is True
    bc = ba.parse_page_url("https://x.com/i/broadcasts/abc_DEF-1")
    assert bc["key"] == "xbc:abc_DEF-1" and bc["live_hint"] is True
    assert ba.parse_page_url("https://x.com/someone") is None


def test_parse_bilibili_variants_and_parts():
    ref = ba.parse_page_url("https://www.bilibili.com/video/BV1xx411c7mD?p=2&spm_id_from=333")
    assert ref["key"] == "bili:BV1xx411c7mD:p2"
    assert ref["url"] == "https://www.bilibili.com/video/BV1xx411c7mD?p=2"
    assert ref["id"] == "BV1xx411c7mD"
    p1 = ba.parse_page_url("https://www.bilibili.com/video/bv1xx411c7mD")
    assert p1["key"] == "bili:BV1xx411c7mD"
    assert p1["url"] == "https://www.bilibili.com/video/BV1xx411c7mD"
    av = ba.parse_page_url("https://www.bilibili.com/video/av12345")
    assert av["key"] == "bili:av12345" and av["id"] == "av12345"
    ep = ba.parse_page_url("https://www.bilibili.com/bangumi/play/EP12345?x=1")
    assert ep["key"] == "bili:ep12345" and ep["id"] == "ep12345"
    short = ba.parse_page_url("https://b23.tv/AbCd")
    assert short["key"] == "bili:short:AbCd"
    live = ba.parse_page_url("https://live.bilibili.com/123456?visit_id=x")
    assert live["key"] == "bili:live:123456"
    assert live["url"] == "https://live.bilibili.com/123456"
    assert live["live_hint"] is True and live["enqueue"] is True


def test_parse_douyin_and_modal_via_spa():
    ref = ba.parse_page_url("https://www.douyin.com/video/7123456789012345678?foo=bar")
    assert ref["key"] == "dy:7123456789012345678"
    assert ref["url"] == "https://www.douyin.com/video/7123456789012345678"
    short = ba.parse_page_url("https://v.douyin.com/AbC/")
    assert short["key"] == "dy:short:AbC" and short["enqueue"] is True
    assert ba.parse_page_url("https://www.douyin.com/?modal_id=7123456789012345678") is None
    spa = ba._spa_ref_from_url("https://www.douyin.com/?modal_id=7123456789012345678")
    assert spa and spa["key"] == "dy:7123456789012345678"
    assert spa["url"] == "https://www.douyin.com/video/7123456789012345678"


def test_parse_extended_sites_and_short_links():
    assert ba.parse_page_url("https://vimeo.com/12345")["site"] == "Vimeo"
    assert ba.parse_page_url("https://www.facebook.com/watch?v=123")["site"] == "Facebook"
    assert ba.parse_page_url("https://www.facebook.com/watch/?v=123")["site"] == "Facebook"
    fbw = ba.parse_page_url("https://fb.watch/abc_1/")
    assert fbw["site"] == "Facebook" and fbw["key"] == "facebook:short:abc_1"
    assert fbw["enqueue"] is True
    tw = ba.parse_page_url("https://www.twitch.tv/somechannel")
    assert tw["site"] == "Twitch" and tw["enqueue"] is True
    kick = ba.parse_page_url("https://kick.com/somechannel")
    assert kick["site"] == "Kick" and kick["enqueue"] is True
    douyu = ba.parse_page_url("https://www.douyu.com/12345")
    assert douyu["site"] == "斗鱼视频" and douyu["enqueue"] is True
    huya = ba.parse_page_url("https://www.huya.com/660000")
    assert huya["site"] == "虎牙视频" and huya["enqueue"] is True


def test_sniff_only_sites_do_not_enqueue_page_jobs():
    for u in ("https://www.haokan.baidu.com/v?vid=123",
              "https://mbd.baidu.com/newspage/data/videolanding?nid=abc",
              "https://baike.baidu.com/video/123"):
        ref = ba.parse_page_url(u)
        assert ref and ref["enqueue"] is False


def test_norm_page_url_strips_tracking_and_sorts_query():
    u = "HTTPS://Example.COM/video?a=2&utm_source=x&p=1&b=3#frag"
    out = ba._norm_page_url(u)
    assert out == "https://example.com/video?a=2&b=3&p=1"
    assert ba.parse_page_url("https://example.com/nothing.mp4") is None