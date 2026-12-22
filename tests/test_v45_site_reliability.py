# -*- coding: utf-8 -*-
"""v4.5.0 站点可靠性增强回归测试。

覆盖：
  · 已停服站点标注（半次元 / 连接直播）与可用站点计数；
  · 链接下载失败后使用 Edge/Chrome 登录 Cookie 重试；
  · 已有 Cookie jar 时不重复读取浏览器登录态；
  · 通用页面兜底从内嵌 JSON 状态 / data-src / MPD 中识别媒体地址并过滤图片。
"""
import json
import os
import re

import app_core as core
import site_extractors as sx
import site_registry as sr


class _FakeProc:
    def __init__(self, lines, rc):
        self.stdout = list(lines or [])
        self._rc = rc

    def wait(self, timeout=None):
        return self._rc

    def kill(self):
        pass


def _cfg(tmp_path, **kw):
    c = {
        "link_dir": str(tmp_path / "out"),
        "link_format": "h264",
        "capture_mode": "normal",
        "feature_flags": {},
        "language": "zh",
    }
    c.update(kw)
    return c


def _prep_out(tmp_path, name="out.mp4"):
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    fp = out / name
    fp.write_bytes(b"\x00" * 64)
    return fp


class _FakeHttp:
    routes = []
    calls = []

    def __init__(self, **kw):
        pass

    def get_text(self, url, headers=None, timeout=None, max_bytes=None):
        for pat, body in _FakeHttp.routes:
            if re.search(pat, url):
                return 200, url, body
        return 404, url, ""

    def get_json(self, *a, **k):
        return 404, None, None


def test_offline_sites_are_marked_and_not_counted_active():
    assert sr.is_site_offline("bcy") is True
    assert sr.is_site_offline("lianjie") is True
    assert sr.is_site_offline("bilibili") is False
    assert sr.count_sites() == 160
    assert sr.count_active_sites() == 158
    assert {s["id"] for s in sr.offline_sites()} == {"bcy", "lianjie"}


def test_browser_cookie_source_requires_windows_installed_and_enabled(monkeypatch, tmp_path):
    monkeypatch.setattr(core.os, "name", "posix", raising=False)
    assert core.browser_cookie_source({}) == ""
    monkeypatch.setattr(core.os, "name", "nt", raising=False)
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": "/x/msedge.exe", "chrome": ""})
    monkeypatch.setattr(core.os, "environ", {"LOCALAPPDATA": str(tmp_path)})
    (tmp_path / "Microsoft" / "Edge" / "User Data").mkdir(parents=True)
    assert core.browser_cookie_source({}) == "edge"
    assert core.browser_cookie_sources({}) == ["edge"]
    assert core.browser_cookie_source({"browser_edge": False}) == ""
    assert core.browser_cookie_source({"browser_capture": False}) == ""
    # Edge、Chrome 都安装且存在 User Data 时两者都返回（按 Edge → Chrome 顺序）
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": "/x/msedge.exe", "chrome": "/x/chrome.exe"})
    (tmp_path / "Google" / "Chrome" / "User Data").mkdir(parents=True)
    assert core.browser_cookie_sources({}) == ["edge", "chrome"]
    assert core.browser_cookie_sources({"browser_edge": False}) == ["chrome"]


def test_build_ytdlp_args_browser_cookies_only_without_cookie_jar(tmp_path):
    cfg = _cfg(tmp_path)
    args = core.build_ytdlp_args("https://example.com/v", cfg, str(tmp_path / "out"),
                                 cookies_from_browser="edge")
    assert "--cookies-from-browser" in args
    assert args[args.index("--cookies-from-browser") + 1] == "edge"
    assert args[-1] == "https://example.com/v"
    jar = str(tmp_path / "cookies.txt")
    args2 = core.build_ytdlp_args("https://example.com/v", cfg, str(tmp_path / "out"),
                                  cookie_jar=jar, cookies_from_browser="edge")
    assert "--cookies-from-browser" not in args2
    assert "--cookies" in args2


def test_link_download_retries_with_edge_cookies_after_first_failure(monkeypatch, tmp_path):
    fp = _prep_out(tmp_path)
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cookies"))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    monkeypatch.setattr(core, "browser_cookie_sources", lambda cfg: ["edge"])
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda url: "")
    calls = []
    lines = []

    def spawn(args, **kw):
        calls.append(list(args))
        if "--cookies-from-browser" not in args:
            return _FakeProc(["ERROR: Sign in to confirm you're not a bot\n"], 1)
        return _FakeProc(["FILE:%s\n" % fp, "[download] 100.0%\n"], 0)

    monkeypatch.setattr(core, "_spawn_process", spawn)
    monkeypatch.setattr(sx, "extract_fallback", lambda *a, **k: sx._fail("youtube", "未命中"))
    url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    ok, msg, path = core.run_link_download(url, _cfg(tmp_path), on_line=lines.append)
    assert ok is True and path == str(fp)
    assert len(calls) >= 2
    retry = [c for c in calls if "--cookies-from-browser" in c][0]
    assert retry[retry.index("--cookies-from-browser") + 1] == "edge"
    assert retry[-1] == url
    assert any("登录 Cookie" in x and "Edge" in x for x in lines)


def test_link_download_no_browser_retry_when_cookie_jar_exists(monkeypatch, tmp_path):
    fp = _prep_out(tmp_path)
    jar = tmp_path / "jar.txt"
    jar.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cookies"))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    monkeypatch.setattr(core, "browser_cookie_sources", lambda cfg: ["edge"])
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda url: str(jar))
    calls = []

    def spawn(args, **kw):
        calls.append(list(args))
        return _FakeProc(["FILE:%s\n" % fp], 0)

    monkeypatch.setattr(core, "_spawn_process", spawn)
    ok, msg, path = core.run_link_download("https://www.newgrounds.com/portal/view/1",
                                            _cfg(tmp_path))
    assert ok is True and len(calls) == 1
    assert "--cookies" in calls[0] and "--cookies-from-browser" not in calls[0]


def test_generic_page_reads_next_data_and_data_src_and_filters_images(monkeypatch):
    html = (
        '<html><head><title>News</title></head><body>'
        '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps({
            "props": {"pageProps": {"video": {"src": "https://cdn.example.invalid/state720.mp4?t=1",
                                               "playUrl": "//cdn.example.invalid/proto360.mp4"},
                                    "thumb": {"url": "https://cdn.example.invalid/cover.jpg"}}},
            "other": {"url": "https://analytics.example.invalid/tr?x=1"},
        }) + '</script>'
        '<video data-src="https://cdn.example.invalid/datasrc1080.mp4"></video>'
        '</body></html>')
    _FakeHttp.routes = [(r".*", html)]
    monkeypatch.setattr(sx, "_Http", _FakeHttp)
    res = sx.extract_fallback("https://www.example.com/news/video-1", site_id="newgrounds")
    assert res["ok"] is True
    urls = [s["url"] for s in res["entries"][0]["streams"]]
    assert any("state720.mp4" in u for u in urls)
    assert any("datasrc1080.mp4" in u for u in urls)
    assert any(u == "https://cdn.example.invalid/proto360.mp4" for u in urls)
    assert not any("cover.jpg" in u for u in urls)


def test_domestic_generic_fallback_and_live_only_sites(monkeypatch):
    assert sx.has_fallback_extractor("sohu", "video") is True
    assert sx.has_fallback_extractor("cctv", "video") is True
    assert sx.has_fallback_extractor("bigo", "video") is False
    assert sx.has_fallback_extractor("bcy", "video") is False
    html = ('<html><head><title>Sohu</title><meta property="og:video" '
            'content="https://cdn.example.invalid/sohu.mp4"></head></html>')
    _FakeHttp.routes = [(r"tv\.sohu\.com", html)]
    monkeypatch.setattr(sx, "_Http", _FakeHttp)
    res = sx.extract_fallback("https://tv.sohu.com/v/demo.html", site_id="sohu")
    assert res["ok"] is True
    assert any("sohu.mp4" in s["url"] for s in res["entries"][0]["streams"])


def test_dedicated_handler_failure_falls_back_to_generic_page(monkeypatch):
    monkeypatch.setitem(sx._VIDEO_HANDLERS, "hupu",
                        lambda url, ctx: sx._fail("hupu", "专用接口风控"))
    html = ('<html><head><title>Hupu</title><meta property="og:video" '
            'content="https://cdn.example.invalid/hupu_generic.mp4"></head></html>')
    _FakeHttp.routes = [(r"hupu\.com", html)]
    monkeypatch.setattr(sx, "_Http", _FakeHttp)
    res = sx.extract_fallback("https://bbs.hupu.com/video-123.html", site_id="hupu")
    assert res["ok"] is True
    assert res.get("fallback") is True
    assert any("hupu_generic.mp4" in s["url"] for s in res["entries"][0]["streams"])


def test_link_download_tries_both_browsers_when_first_has_no_login(monkeypatch, tmp_path):
    fp = _prep_out(tmp_path)
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cookies"))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    monkeypatch.setattr(core, "browser_cookie_sources", lambda cfg: ["edge", "chrome"])
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda url: "")
    monkeypatch.setattr(sx, "extract_fallback", lambda *a, **k: sx._fail("vimeo", "未命中"))
    calls = []
    lines = []

    def spawn(args, **kw):
        calls.append(list(args))
        if "--cookies-from-browser" in args and "chrome" in args:
            return _FakeProc(["FILE:%s\n" % fp], 0)
        return _FakeProc(["ERROR: login required\n"], 1)

    monkeypatch.setattr(core, "_spawn_process", spawn)
    ok, msg, path = core.run_link_download("https://vimeo.com/123456", _cfg(tmp_path),
                                            on_line=lines.append)
    assert ok is True and path == str(fp)
    cookie_attempts = [c[c.index("--cookies-from-browser") + 1]
                       for c in calls if "--cookies-from-browser" in c]
    assert cookie_attempts == ["edge", "chrome"]
    assert any("Chrome" in x and "登录 Cookie" in x for x in lines)


def test_youtube_non_bot_error_still_tries_browser_cookies_first(monkeypatch, tmp_path):
    """YouTube 因年龄限制/403 等非人机验证原因失败时，也要先试浏览器登录态。"""
    fp = _prep_out(tmp_path)
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cookies"))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    monkeypatch.setattr(core, "browser_cookie_sources", lambda cfg: ["edge"])
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda url: "")
    monkeypatch.setattr(sx, "extract_fallback", lambda *a, **k: sx._fail("youtube", "未命中"))
    calls = []

    def spawn(args, **kw):
        calls.append(list(args))
        if "--cookies-from-browser" in args:
            return _FakeProc(["FILE:%s\n" % fp], 0)
        return _FakeProc(["ERROR: This video is age-restricted\n"], 1)

    monkeypatch.setattr(core, "_spawn_process", spawn)
    ok, msg, path = core.run_link_download("https://www.youtube.com/watch?v=ageTest12345",
                                            _cfg(tmp_path))
    assert ok is True and path == str(fp)
    assert "--cookies-from-browser" in calls[1]
    assert calls[1][-1] == "https://www.youtube.com/watch?v=ageTest12345"


def test_youtube_cookie_read_failure_still_tries_bot_variants(monkeypatch, tmp_path):
    """Cookie 读取失败（非人机验证错误）后继续尝试 YouTube 人机验证参数组。"""
    fp = _prep_out(tmp_path)
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cookies"))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    monkeypatch.setattr(core, "browser_cookie_sources", lambda cfg: ["edge"])
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda url: "")
    monkeypatch.setattr(sx, "extract_fallback", lambda *a, **k: sx._fail("youtube", "未命中"))
    calls = []

    def spawn(args, **kw):
        calls.append(list(args))
        if "--cookies-from-browser" in args:
            return _FakeProc(["ERROR: could not decrypt browser cookies"], 1)
        if "--extractor-args" in args:
            return _FakeProc(["FILE:%s" % fp], 0)
        return _FakeProc(["ERROR: Sign in to confirm you're not a bot"], 1)

    monkeypatch.setattr(core, "_spawn_process", spawn)
    ok, msg, path = core.run_link_download("https://www.youtube.com/watch?v=cookieFail123",
                                            _cfg(tmp_path))
    assert ok is True and path == str(fp)
    assert "--cookies-from-browser" in calls[1]
    assert "--extractor-args" in calls[2]


def test_cookie_dpapi_error_keeps_original_error_and_skips_other_browser(monkeypatch, tmp_path):
    """浏览器 Cookie 解密失败时，不应把 DPAPI 报错当成最终原因，也不应继续试下一个浏览器。"""
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cookies"))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    monkeypatch.setattr(core, "browser_cookie_sources", lambda cfg: ["edge", "chrome"])
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda url: "")
    monkeypatch.setattr(sx, "extract_fallback", lambda *a, **k: sx._fail("vimeo", "原生兜底未命中"))
    calls = []
    lines = []

    def spawn(args, **kw):
        calls.append(list(args))
        if "--cookies-from-browser" in args:
            return _FakeProc(["ERROR: Failed to decrypt with DPAPI. See https://github.com/yt-dlp/yt-dlp/issues/10927"], 1)
        return _FakeProc(["ERROR: HTTP Error 403: Forbidden"], 1)

    monkeypatch.setattr(core, "_spawn_process", spawn)
    ok, msg, path = core.run_link_download("https://vimeo.com/123456", _cfg(tmp_path),
                                            on_line=lines.append)
    assert ok is False and path == ""
    assert "HTTP Error 403" in msg
    assert "DPAPI" not in msg
    cookie_attempts = [c[c.index("--cookies-from-browser") + 1]
                       for c in calls if "--cookies-from-browser" in c]
    assert cookie_attempts == ["edge"]
    assert any("系统加密数据无法解密" in x for x in lines)


def test_streams_from_html_rejects_jsonld_page_url():
    """JSON-LD 的 embedUrl/contentUrl 指向视频详情页时，不能当成直链媒体。"""
    import extra_extractors as ex
    html = (
        '<script type="application/ld+json">'
        '{"@type":"VideoObject","name":"演示","embedUrl":"https://m.ixigua.com/video/6996881461559165471",'
        '"contentUrl":"https://m.ixigua.com/video/6996881461559165471"}</script>'
        '<video src="https://cdn.example.com/real.mp4"></video>'
    )
    streams = ex._streams_from_html(html, "https://www.ixigua.com/6996881461559165471",
                                    referer="https://www.ixigua.com/6996881461559165471")
    urls = [s["url"] for s in streams]
    assert urls == ["https://cdn.example.com/real.mp4"]
    assert ex._is_direct_media_candidate("https://www.ixigua.com/6996881461559165471",
                                         "https://www.ixigua.com/6996881461559165471") is False
    assert ex._is_direct_media_candidate("https://cdn.example.com/play?id=123&sign=abc",
                                         "https://www.ixigua.com/6996881461559165471") is True


def test_non_media_json_payload_is_not_reported_as_download_success(monkeypatch, tmp_path):
    """接口 JSON/HTML 被 yt-dlp 保存成文件时，不能误报下载完成。"""
    out = tmp_path / "out"
    out.mkdir()
    fake = out / "fake.mp4"
    fake.write_text('{"code": 0, "data": "not a video"}', encoding="utf-8")
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cookies"))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "browser_cookie_sources", lambda cfg: [])
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda url: "")
    monkeypatch.setattr(sx, "extract_fallback", lambda *a, **k: sx._fail("iqiyi", "未命中"))
    monkeypatch.setattr(core, "_spawn_process",
                        lambda args, **kw: _FakeProc(["FILE:" + str(fake)], 0))
    lines = []
    ok, msg, path = core.run_link_download("https://www.iqiyi.com/v_test_invalid.html",
                                            _cfg(tmp_path), on_line=lines.append)
    assert ok is False and path == ""
    assert not fake.exists()
    assert any("接口/网页响应" in x for x in lines)
    img = tmp_path / "cover.jpg"
    img.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 64)
    assert core._is_non_media_payload(str(img)) is True
    vid = tmp_path / "real.mp4"
    vid.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 64)
    assert core._is_non_media_payload(str(vid)) is False


def test_non_ascii_cookie_value_is_sanitized_for_http_header(monkeypatch, tmp_path):
    """浏览器把中文写进 Cookie 值（如新浪 NowDate）时，不能触发 requests latin-1 崩溃。"""
    cap = tmp_path / "cookies"
    cap.mkdir()
    (cap / "browser_cookies.json").write_text(json.dumps({
        "video.sina.com.cn": {
            "ts": 1, "jar": [{
                "name": "NowDate", "value": "Tue Dec 22 2026 (中国标准时间)",
                "domain": "video.sina.com.cn", "path": "/", "secure": False,
                "expires": 0, "host_only": True, "ts": 1,
            }],
        },
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(cap))
    url = "https://video.sina.com.cn/p/news/2026-12-22/detail-inkeypit7230556.d.html"
    hdr = core._link_cookie_header(url)
    assert "NowDate=" in hdr
    hdr.encode("latin-1")  # 不抛 UnicodeEncodeError
    jar = core._link_cookie_jar_for(url)
    assert jar and os.path.isfile(jar)
    try:
        txt = open(jar, "r", encoding="utf-8").read()
        assert "中国" not in txt
        txt.encode("latin-1")
    finally:
        os.remove(jar)


def test_douyu_error_payload_does_not_crash_native_fallback():
    """斗鱼接口返回 data 为字符串（视频已删除）时，原生适配应优雅失败而不是抛 AttributeError。"""
    import extra_extractors as ex

    class _Http:
        def get_text(self, url, headers=None, timeout=None, max_bytes=None):
            return 200, url, "<html><title>斗鱼视频</title></html>"

        def get_json(self, url, headers=None, timeout=None, max_bytes=None):
            return 200, url, {"error": 20007, "data": "视频已删除"}

    class _Ctx:
        cookie = ""
        def http(self, **kw):
            return _Http()

    r = ex._ex_douyu_video("https://v.douyu.com/show/2V0JMV1xOOE7RY5k", _Ctx())
    assert r["ok"] is False
    assert "视频已删除" in (r.get("error") or "")


def test_ytdlp_args_trim_long_filenames_for_windows(tmp_path):
    """直链媒体 URL 作为 id 时文件名可能超过 Windows 路径上限，必须限制最终文件名长度。"""
    args = core.build_ytdlp_args("https://cdn.example.com/a.mp4?token=" + "x" * 300,
                                 _cfg(tmp_path), "C:/tmp/out")
    assert "--trim-filenames" in args
    assert args[args.index("--trim-filenames") + 1] == "100"


def test_sina_native_extractor_reads_video_id_and_play_api():
    """新浪 2026 JS 页面：从 $SCOPE['video'].video_id 调公开播放接口解析多清晰度 mp4。"""
    import extra_extractors as ex

    class _Http:
        def get_text(self, url, headers=None, timeout=None, max_bytes=None):
            return 200, url, "<html><title>演示新闻</title><script>$SCOPE['video'] = { title:'演示', video_id:605549470 };</script></html>"

        def get_json(self, url, headers=None, timeout=None, max_bytes=None):
            assert "video_id=605549470" in url
            return 200, url, {"code": 1, "data": {"title": "演示新闻标题", "videos": [
                {"definition": "hd", "type": "mp4", "size": "3060030", "height": "720",
                 "dispatch_result": {"url": "https://cdn.example.com/sina_720.mp4"}}]}}

    class _Ctx:
        cookie = ""
        def http(self, **kw):
            return _Http()

    r = ex._ex_sina("https://video.sina.com.cn/p/news/2026-12-22/detail-inkeypit7230556.d.html", _Ctx())
    assert r["ok"] is True
    assert r["title"] == "演示新闻标题"
    assert r["entries"][0]["streams"][0]["url"] == "https://cdn.example.com/sina_720.mp4"


def test_live_link_ytdlp_selector_prefers_flv_over_fmp4(monkeypatch, tmp_path):
    """B站直播默认会选 fmp4 扩展名，被 yt-dlp 判定为异常扩展而整条跳过；直播必须优先 FLV/MP4。"""
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    args = core.build_ytdlp_args("https://live.bilibili.com/34348", _cfg(tmp_path), str(tmp_path))
    sel = args[args.index("-f") + 1]
    assert sel.startswith("b[ext=flv]/")
    assert "[ext!=fmp4]" in sel


def test_live_link_native_recording_bypasses_broken_ytdlp_extractors(monkeypatch, tmp_path):
    """斗鱼/B站直播 yt-dlp 提取失败时，链接下载应走原生直播提取 + ffmpeg 录制并返回成功文件。"""
    fp = tmp_path / "douyu_live.mp4"
    fp.write_bytes(b"\x00" * 2048)
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cookies"))
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "has_ytdlp", lambda: False)
    monkeypatch.setattr(core, "_link_cookie_header", lambda u: "")
    monkeypatch.setattr(sx, "detect_site", lambda u: "douyu")
    monkeypatch.setattr(sx, "is_live_url", lambda u, sid="": True)
    monkeypatch.setattr(sx, "has_live_extractor", lambda sid="": True)
    monkeypatch.setattr(sx, "extract_live", lambda *a, **k: {
        "ok": True, "title": "测试直播", "hls": [], "flv": ["https://cdn.example/live.flv"],
        "headers": {"referer": "https://www.douyu.com/100"}})
    seen = {}

    def fake_rec(stream, headers, out_dir, title, sec, proxy, on_line, cancel_event, proc_holder, lg="zh"):
        seen.update(stream=stream, title=title, sec=sec, headers=headers)
        return True, "下载完成", str(fp)

    monkeypatch.setattr(core, "_record_native_live_link", fake_rec)
    cfg = _cfg(tmp_path)
    cfg["live_record_minutes"] = 1
    ok, msg, path = core.run_link_download("https://www.douyu.com/100", cfg)
    assert ok is True and path == str(fp)
    assert seen["stream"] == "https://cdn.example/live.flv"
    assert seen["sec"] == 60
