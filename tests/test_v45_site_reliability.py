# -*- coding: utf-8 -*-
"""v4.5.0 站点可靠性增强回归测试。

覆盖：
  · 已停服站点标注（半次元 / 连接直播）与可用站点计数；
  · 链接下载失败后使用 Edge/Chrome 登录 Cookie 重试；
  · 已有 Cookie jar 时不重复读取浏览器登录态；
  · 通用页面兜底从内嵌 JSON 状态 / data-src / MPD 中识别媒体地址并过滤图片。
"""
import json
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
