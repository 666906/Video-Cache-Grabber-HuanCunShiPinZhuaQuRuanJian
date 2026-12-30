"""v6.0.9 回归：链接下载视频列表优先显示视频原标题。"""
import app_core as core
import media_parser_bridge as mpb


def test_video_list_prefers_original_title_and_numbers_duplicates():
    parsed = {
        "ok": True, "platform": "抖音",
        "title": "  第一行\n第二行  #话题  ",
        "video_url": "https://v.example/1.mp4",
        "video_list": ["https://v.example/2.mp4", "https://v.example/1.mp4"],
        "audio_url": "", "image_list": [],
    }
    zh = mpb.media_lists(parsed, lang="zh")
    assert [x["url"] for x in zh["video"]] == ["https://v.example/1.mp4", "https://v.example/2.mp4"]
    assert zh["video"][0]["title"] == "第一行 第二行 #话题"
    assert [x["label"] for x in zh["video"]] == ["第一行 第二行 #话题", "第一行 第二行 #话题 (2)"]
    en = mpb.media_lists(parsed, lang="en")
    assert [x["label"] for x in en["video"]] == ["第一行 第二行 #话题", "第一行 第二行 #话题 (2)"]


def test_video_list_title_falls_back_to_desc_then_generic_number():
    desc_only = {
        "ok": True, "platform": "抖音", "title": "", "desc": "描述里的标题",
        "video_url": "https://v.example/1.mp4", "video_list": [], "audio_url": "", "image_list": [],
    }
    assert mpb.media_lists(desc_only)["video"][0]["label"] == "描述里的标题"
    untitled = {
        "ok": True, "platform": "抖音", "title": "", "desc": "",
        "video_url": "https://v.example/1.mp4",
        "video_list": ["https://v.example/2.mp4"], "audio_url": "", "image_list": [],
    }
    assert [x["label"] for x in mpb.media_lists(untitled, lang="zh")["video"]] == ["视频 1", "视频 2"]
    assert [x["label"] for x in mpb.media_lists(untitled, lang="en")["video"]] == ["Video 1", "Video 2"]


def test_preview_link_media_lists_publishes_video_title(monkeypatch):
    monkeypatch.setattr(core._media_parser_bridge, "available", lambda: True)
    monkeypatch.setattr(core._media_parser_bridge, "detect_platform", lambda u: "抖音")
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    monkeypatch.setattr(core, "_link_cookie_header_cfg", lambda url, cfg=None: "")
    res = {
        "ok": True, "platform": "抖音", "title": "原标题视频",
        "video_url": "https://v.example/1.mp4", "video_list": ["https://v.example/1.mp4"],
        "audio_url": "", "image_list": [],
    }
    monkeypatch.setattr(core._media_parser_bridge, "parse_url", lambda url, **kw: dict(res))
    data = core.preview_link_media_lists("https://v.douyin.com/x", {"language": "zh"})
    assert data["ok"] is True
    assert data["video"][0]["title"] == "原标题视频"
    assert data["video"][0]["label"] == "原标题视频"


def test_fetch_link_cover_caches_image_and_page_alias(monkeypatch, tmp_path):
    import os
    import download_center as dc

    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cap"))
    monkeypatch.setattr(core, "resolve_link_proxy", lambda u, cfg: ("", ""))
    png = b"\x89PNG\r\n\x1a\n" + b"cover-bytes" * 20
    calls = []

    class _Resp:
        headers = {"Content-Type": "image/png"}

        def __init__(self, data):
            self._data = data
            self._pos = 0

        def read(self, n=65536):
            chunk = self._data[self._pos:self._pos + n]
            self._pos += len(chunk)
            return chunk

        def close(self):
            pass

    def fake_urlopen(req, proxy="", timeout=10):
        calls.append((req.full_url, timeout))
        return _Resp(png)

    monkeypatch.setattr(core, "_cover_urlopen", fake_urlopen)
    cu = "https://img.example.com/cover.png"
    pu = "https://v.example.com/post/123"
    p1 = core.fetch_link_cover(cu, {}, referer=pu, page_url=pu)
    assert p1 and os.path.isfile(p1)
    assert open(p1, "rb").read() == png
    assert core.cached_link_cover_path(cu) == p1
    assert core.cached_link_cover_path(pu) and os.path.isfile(core.cached_link_cover_path(pu))
    assert len(calls) == 1
    # 第二次命中磁盘缓存，不再访问网络
    assert core.fetch_link_cover(cu, {}, referer=pu, page_url=pu) == p1
    assert len(calls) == 1

    # 磁盘上已有损坏/非图片缓存时不得直接当成功返回，应重新下载并覆盖
    with open(p1, "wb") as f:
        f.write(b"not-an-image" * 20)
    assert core.cached_link_cover_path(cu) == ""
    monkeypatch.setattr(core, "_cover_urlopen", lambda req, proxy="", timeout=10: _Resp(png))
    assert core.fetch_link_cover(cu, {}, referer=pu, page_url=pu) == p1
    assert open(p1, "rb").read() == png
    assert core.cached_link_cover_path(cu) == p1

    # 非图片响应（HTML / 纯文本）不得落盘
    monkeypatch.setattr(core, "_cover_urlopen", lambda req, proxy="", timeout=10: _Resp(b"<html>no</html>"))
    bad = core.fetch_link_cover("https://img.example.com/bad.jpg", {})
    assert bad == ""
    assert not os.path.exists(core.link_cover_cache_path("https://img.example.com/bad.jpg"))

    # 下载记录行保留任务封面或 media_sel 里的封面
    t1 = {"id": "t-cover", "status": "failed", "title": "封面任务", "url": pu,
          "source": "link", "kind": "link", "cover_url": cu}
    rows = dc.build_hub_rows(tasks=[t1], records=[], saved_files=[])
    assert rows and rows[0]["cover_url"] == cu
    t2 = {"id": "t-cover2", "status": "queued", "title": "封面任务2", "url": pu,
          "source": "link", "kind": "link",
          "media_sel": '{"list_key":"video","index":0,"url":"https://v.example/v.mp4","cover_url":"https://img.example.com/c2.webp"}'}
    rows2 = dc.build_hub_rows(tasks=[t2], records=[], saved_files=[])
    assert rows2 and rows2[0]["cover_url"] == "https://img.example.com/c2.webp"


def test_cover_redirect_handler_blocks_private_targets_and_strips_referer():
    import urllib.request as _ur
    h = core._SafeCoverRedirectHandler()
    req = _ur.Request("https://img.example.com/a.jpg", headers={"Referer": "https://v.example.com/post/1"})
    # 重定向到内网/回环被拒绝
    assert h.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1/admin") is None
    assert h.redirect_request(req, None, 302, "Found", {}, "http://169.254.169.254/latest") is None
    # 跨源公网重定向保留请求但剥离 Referer
    nreq = h.redirect_request(req, None, 302, "Found", {},
                              "https://cdn.example.net/b.jpg?x=1")
    assert nreq is not None and nreq.full_url.startswith("https://cdn.example.net/")
    assert not nreq.has_header("Referer")


def test_fetch_link_cover_respects_proxy_error_and_preview_error_shape(monkeypatch, tmp_path):
    """封面缓存不得在「全部走上游」等代理策略失败时静默回退直连；错误结果也带完整键。"""
    import os
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cap"))
    monkeypatch.setattr(core, "resolve_link_proxy", lambda u, cfg: ("", "缺少上游代理"))
    called = []

    def boom(req, proxy="", timeout=10):
        called.append(req.full_url)
        raise AssertionError("must not open direct connection when proxy policy fails")

    monkeypatch.setattr(core, "_cover_urlopen", boom)
    cu = "https://img.example.com/overseas-cover.png"
    assert core.fetch_link_cover(cu, {"proxy_mode": "upstream"}) == ""
    assert called == []
    assert not os.path.exists(core.link_cover_cache_path(cu))

    monkeypatch.setattr(core._media_parser_bridge, "available", lambda: False)
    bad = core.preview_link_media_lists("https://v.douyin.com/x", {"language": "zh"})
    assert bad["ok"] is False and bad.get("cover_url") == ""
