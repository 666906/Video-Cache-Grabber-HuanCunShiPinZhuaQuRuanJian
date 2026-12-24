# -*- coding: utf-8 -*-
"""v5.3.0 P2：media-parser（MIT 移植）桥接层、直链下载器与链接下载兜底测试。"""

import json
import os
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import media_parser_bridge as mpb


from media_fixtures import build_valid_mp4, VALID_M4A
MP4_BYTES = build_valid_mp4(40000)
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 2000


# ----------------------------------------------------------------------
# 本地 HTTP 测试服务器
# ----------------------------------------------------------------------
class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body, ct="application/octet-stream", status=200, length=True):
        self.send_response(status)
        self.send_header("Content-Type", ct)
        if length:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path.split("?", 1)[0]
        if p == "/v.mp4":
            self._send(MP4_BYTES, "video/mp4")
        elif p == "/big.mp4":
            self._send(MP4_BYTES + b"B" * (1500 * 1024), "video/mp4")
        elif p == "/media":
            self._send(MP4_BYTES, "video/mp4")
        elif p == "/page.html":
            self._send(b"<!DOCTYPE html><html>no</html>", "text/html")
        elif p == "/api.json":
            self._send(b'{"code":0}', "application/json")
        elif p == "/text.txt":
            self._send(b"plain text error", "text/plain")
        elif p == "/playlist":
            self._send(b"#EXTM3U\n#EXT-X-VERSION:3\n", "application/vnd.apple.mpegurl")
        elif p == "/img.jpg":
            self._send(JPEG_BYTES, "image/jpeg")
        elif p == "/fake.jpg":
            self._send(b"not an image at all", "image/jpeg")
        elif p == "/audio.m4a":
            self._send(VALID_M4A, "audio/mp4")
        elif p == "/404":
            self._send(b"nope", "text/plain", status=404)
        elif p == "/chunked.mp4":
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for off in range(0, len(MP4_BYTES), 4096):
                chunk = MP4_BYTES[off:off + 4096]
                self.wfile.write(("%x\r\n" % len(chunk)).encode() + chunk + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
        else:
            self._send(b"?", "text/plain", status=404)


@pytest.fixture(scope="module")
def http_srv():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    yield base
    srv.shutdown()
    srv.server_close()


# ----------------------------------------------------------------------
# 1. 基础 API / 解析桥接
# ----------------------------------------------------------------------
def test_bridge_available_and_platform_detection():
    assert mpb.available() is True, mpb.last_import_error()
    assert mpb.detect_platform("https://v.douyin.com/abc/") == "抖音"
    assert mpb.detect_platform("https://www.xiaohongshu.com/explore/123") == "小红书"
    assert mpb.detect_platform("https://example.com/v.mp4") == ""
    assert mpb.detect_platform("not a url") == ""
    r = mpb.parse_url("https://example.com/v.mp4")
    assert r["ok"] is False and r["skipped"] is True


def test_parse_url_with_fake_parser_cookie_proxy_and_fields(monkeypatch):
    from media_parsers.parser_factory import ParserFactory
    from media_parsers.web_fetcher import WebFetcher
    from media_parsers.cookie_manager import get_platform_cookie
    from media_parsers.transport import current_attempt

    monkeypatch.delenv("XIAOHONGSHU_COOKIE", raising=False)
    monkeypatch.delenv("XHS_COOKIE", raising=False)
    seen = {}

    class FakeParser:
        def __init__(self, url):
            self.url = url
            self.terminal_error = None

        def get_title_content(self):
            seen["cookie"] = get_platform_cookie("xiaohongshu")
            a = current_attempt()
            seen["proxy"] = a.proxy.url if (a and a.proxy) else ""
            return "测试标题"

        def get_description(self):
            return "描述"

        def get_real_video_url(self):
            return "https://cdn.example/v.mp4"

        def get_video_list(self):
            return ["https://cdn.example/v.mp4", "https://cdn.example/v2.mp4"]

        def get_cover_photo_url(self):
            return "https://cdn.example/cover.jpg"

        def get_author_info(self):
            return {"nickname": "作者A", "author_id": "1"}

        def get_image_list(self):
            return [{"url": "https://cdn.example/i1.jpg"}, "https://cdn.example/i2.jpg"]

        def get_audio_url(self):
            return None

        def get_subtitles(self):
            return None

    monkeypatch.setattr(WebFetcher, "fetch_redirect_url", staticmethod(
        lambda u, **k: "https://www.xiaohongshu.com/explore/abc"))
    monkeypatch.setattr(ParserFactory, "create_parser", classmethod(
        lambda cls, platform, url: FakeParser(url)))

    res = mpb.parse_url("https://xhslink.com/abc", proxy="http://127.0.0.1:9999", cookie="web_session=1")
    assert res["ok"] is True
    assert res["platform"] == "小红书" and res["resolved_url"].endswith("/explore/abc")
    assert res["title"] == "测试标题" and res["desc"] == "描述"
    assert res["video_url"] == "https://cdn.example/v.mp4"
    assert res["video_list"] == ["https://cdn.example/v.mp4", "https://cdn.example/v2.mp4"]
    assert res["image_list"] == ["https://cdn.example/i1.jpg", "https://cdn.example/i2.jpg"]
    assert res["author_name"] == "作者A"
    assert seen["cookie"] == "web_session=1" and seen["proxy"] == "http://127.0.0.1:9999"
    # 上下文 Cookie / 代理在退出后清理干净
    assert get_platform_cookie("xiaohongshu") == ""
    items = mpb.plan_items(res)
    assert [it["url"] for it in items] == ["https://cdn.example/v.mp4", "https://cdn.example/v2.mp4"]
    assert all(it["kind"] == "video" for it in items)

    # 无代理时显式直连（attempt.proxy=None），不是读取环境代理
    res2 = mpb.parse_url("https://xhslink.com/abc", proxy="", cookie="")
    assert res2["ok"] is True and seen["proxy"] == "" and seen["cookie"] == ""


def test_parse_url_audio_and_image_priority(monkeypatch):
    from media_parsers.parser_factory import ParserFactory
    from media_parsers.web_fetcher import WebFetcher

    monkeypatch.setattr(WebFetcher, "fetch_redirect_url", staticmethod(
        lambda u, **k: "https://music.163.com/song?id=1"))

    class AudioParser:
        terminal_error = None

        def __init__(self, url):
            pass

        def get_title_content(self):
            return "歌曲"

        def get_real_video_url(self):
            return None

        def get_video_list(self):
            return []

        def get_audio_url(self):
            return "https://cdn.example/song.mp3"

        def get_image_list(self):
            return []

        def get_cover_photo_url(self):
            return ""

        def get_author_info(self):
            return ""

    monkeypatch.setattr(ParserFactory, "create_parser", classmethod(lambda cls, p, u: AudioParser(u)))
    res = mpb.parse_url("https://music.163.com/song?id=1")
    assert res["ok"] is True
    items = mpb.plan_items(res)
    assert items == [{"url": "https://cdn.example/song.mp3", "kind": "audio"}]

    class ImgParser(AudioParser):
        def get_audio_url(self):
            return None

        def get_image_list(self):
            return ["https://cdn.example/a.webp", {"url": "https://cdn.example/b.png"},
                    "https://cdn.example/a.webp"]

    monkeypatch.setattr(ParserFactory, "create_parser", classmethod(lambda cls, p, u: ImgParser(u)))
    res2 = mpb.parse_url("https://music.163.com/song?id=1")
    assert res2["ok"] is True
    assert [it["url"] for it in mpb.plan_items(res2)] == [
        "https://cdn.example/a.webp", "https://cdn.example/b.png"]


def test_parse_url_error_handling_and_no_media(monkeypatch):
    from media_parsers.parser_factory import ParserFactory
    from media_parsers.web_fetcher import WebFetcher

    monkeypatch.setattr(WebFetcher, "fetch_redirect_url", staticmethod(lambda u, **k: None))
    res = mpb.parse_url("https://v.douyin.com/abc/")
    assert res["ok"] is False and res["error"]

    monkeypatch.setattr(WebFetcher, "fetch_redirect_url", staticmethod(
        lambda u, **k: "https://www.douyin.com/video/1"))

    class BoomParser:
        terminal_error = None

        def __init__(self, url):
            raise RuntimeError("boom")

    monkeypatch.setattr(ParserFactory, "create_parser", classmethod(lambda cls, p, u: BoomParser(u)))
    res2 = mpb.parse_url("https://www.douyin.com/video/1")
    assert res2["ok"] is False and "boom" in res2["error"]
    assert "skipped" in res2 and res2["skipped"] is False

    class NoMediaParser:
        terminal_error = {"detail_msg": "作品已删除"}

        def __init__(self, url):
            pass

        def get_title_content(self):
            return ""

        def get_real_video_url(self):
            return ""

        def get_video_list(self):
            return []

        def get_audio_url(self):
            return None

        def get_image_list(self):
            return []

        def get_cover_photo_url(self):
            return ""

        def get_author_info(self):
            return ""

    monkeypatch.setattr(ParserFactory, "create_parser", classmethod(lambda cls, p, u: NoMediaParser(u)))
    res3 = mpb.parse_url("https://www.douyin.com/video/1")
    assert res3["ok"] is False and res3["error"] == "作品已删除"


def test_author_name_helper():
    assert mpb.author_name({"nickname": "A"}) == "A"
    assert mpb.author_name({"name": " B "}) == "B"
    assert mpb.author_name("C") == "C"
    assert mpb.author_name(None) == ""


# ----------------------------------------------------------------------
# 2. 直连流式下载器
# ----------------------------------------------------------------------
def test_direct_download_success_and_no_env_proxy_leak(http_srv, tmp_path, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    prog = []
    ok, fp, err = mpb.download_media_item(
        http_srv + "/v.mp4", str(tmp_path), "我的视频", kind="video",
        headers={"Referer": "https://example.com/page"}, on_progress=prog.append)
    assert ok is True and err == ""
    assert fp.endswith("我的视频.mp4") and os.path.isfile(fp)
    assert open(fp, "rb").read() == MP4_BYTES
    assert prog and prog[-1] == 1.0
    assert not any(n.endswith(".part") for n in os.listdir(str(tmp_path)))


def test_direct_download_unknown_ext_ct_and_bad_payloads(http_srv, tmp_path):
    ok, fp, err = mpb.download_media_item(http_srv + "/media", str(tmp_path), "m", kind="video")
    assert ok is True and fp.endswith(".mp4")
    for path, kind, token in (
        ("/page.html", "video", "网页/JSON"),
        ("/api.json", "video", "网页/JSON"),
        ("/playlist", "video", "播放列表"),
        ("/text.txt", "video", "网页/JSON/文本"),
        ("/404", "video", "HTTP 404"),
    ):
        ok, fp, err = mpb.download_media_item(http_srv + path, str(tmp_path), "x", kind=kind)
        assert ok is False and fp == "" and token in err, (path, err)
    # 图片 / 音频
    ok, fp, err = mpb.download_media_item(http_srv + "/img.jpg", str(tmp_path), "pic", kind="image")
    assert ok is True and fp.endswith(".jpg")
    ok, fp, err = mpb.download_media_item(http_srv + "/fake.jpg", str(tmp_path), "fake", kind="image")
    assert ok is False and "图片文件校验未通过" in err
    ok, fp, err = mpb.download_media_item(http_srv + "/audio.m4a", str(tmp_path), "aud", kind="audio")
    assert ok is True and fp.endswith(".m4a")


def test_direct_download_cancel_and_progress_abort(http_srv, tmp_path):
    ev = threading.Event()
    ev.set()
    ok, fp, err = mpb.download_media_item(
        http_srv + "/v.mp4", str(tmp_path), "c", cancel_check=ev.is_set)
    assert ok is False and "已取消" in err
    ev2 = threading.Event()

    def prog(frac):
        if frac > 0:
            ev2.set()

    ok, fp, err = mpb.download_media_item(
        http_srv + "/big.mp4", str(tmp_path), "c2", cancel_check=ev2.is_set, on_progress=prog)
    assert ok is False and "已取消" in err
    assert not any(n.startswith("c2") for n in os.listdir(str(tmp_path)))


def test_direct_download_large_confirm_denied_allowed_and_chunked(http_srv, tmp_path):
    calls = []

    def deny(proc, size):
        calls.append(size)
        return False, "用户取消下载（文件过大）"

    ok, fp, err = mpb.download_media_item(
        http_srv + "/v.mp4", str(tmp_path), "d", large_confirm=deny, confirm_threshold=1000)
    assert ok is False and "用户取消下载" in err
    # 未知 Content-Length（chunked）跨阈值也要确认
    calls2 = []

    def allow(proc, size):
        calls2.append(size)
        return True, ""

    ok, fp, err = mpb.download_media_item(
        http_srv + "/chunked.mp4", str(tmp_path), "ch", large_confirm=allow,
        confirm_threshold=5000)
    assert ok is True and calls2 and calls2[0] > 5000
    assert open(fp, "rb").read() == MP4_BYTES


def test_direct_download_disk_space_and_proxy_guard(http_srv, tmp_path, monkeypatch):
    fake = types.SimpleNamespace(total=100, used=99, free=1024)
    monkeypatch.setattr(mpb.shutil, "disk_usage", lambda p: fake)
    ok, fp, err = mpb.download_media_item(http_srv + "/v.mp4", str(tmp_path), "d")
    assert ok is False and "磁盘空间不足" in err
    monkeypatch.undo()
    ok, fp, err = mpb.download_media_item(
        http_srv + "/v.mp4", str(tmp_path), "p", proxy="socks4://127.0.0.1:1080")
    assert ok is False and "不支持该代理类型" in err
    # socks5 不再被误拒：经本地桥尝试连接（此端口无 SOCKS 服务，返回 HTTP 502 而非“不支持”）
    ok2, fp2, err2 = mpb.download_media_item(
        http_srv + "/v.mp4", str(tmp_path), "p2", proxy="socks5://127.0.0.1:1080")
    assert ok2 is False and "不支持该代理类型" not in err2


def test_download_media_item_hls_uses_nmre(monkeypatch, tmp_path):
    calls = {}

    class FakeNmre:
        @staticmethod
        def is_hls_or_dash_url(u):
            return ".m3u8" in u

        @staticmethod
        def download(url, save_dir, **kw):
            calls.update({"url": url, "save_dir": save_dir, **kw})
            os.makedirs(save_dir, exist_ok=True)
            fp = os.path.join(save_dir, kw["save_name"] + ".mp4")
            with open(fp, "wb") as f:
                f.write(MP4_BYTES)
            return True, fp, ""

    monkeypatch.setattr(mpb, "_nmre_engine", FakeNmre)
    # 缺 nmre / ffmpeg
    ok, fp, err = mpb.download_media_item("https://cdn.example/a.m3u8", str(tmp_path), "x")
    assert ok is False and "N_m3u8DL-RE" in err
    ev = threading.Event()
    ok, fp, err = mpb.download_media_item(
        "https://cdn.example/live.m3u8", str(tmp_path), "直播", headers={"Referer": "https://p"},
        proxy="http://127.0.0.1:8888", ffmpeg_path="/ffmpeg", nmre_path="/nmre",
        tmp_dir=str(tmp_path / "tmp"), cancel_check=ev.is_set, live=True, max_sec=60)
    assert ok is True and fp.endswith("直播.mp4") and calls["live"] is True
    assert calls["max_sec"] == 60 and calls["proxy"] == "http://127.0.0.1:8888"
    assert calls["headers"] == {"Referer": "https://p"} and calls["thread_count"] == 1
    assert calls["timeout_limit"] == 240.0 and calls["idle_timeout"] == 120


# ----------------------------------------------------------------------
# 3. app_core 链接下载兜底集成
# ----------------------------------------------------------------------
class _FakeBridge:
    def __init__(self, res):
        self.res = res
        self.calls = {"parse": [], "download": []}
        self.looks_calls = []

    def available(self):
        return True

    def detect_platform(self, url):
        return self.res.get("_detect", "小红书")

    def parse_url(self, url, **kw):
        self.calls["parse"].append((url, kw))
        return {k: v for k, v in self.res.items() if not k.startswith("_")}

    def plan_items(self, res, **kw):
        return list(self.res.get("_items", []))

    def download_media_item(self, url, save_dir, save_name, **kw):
        self.calls["download"].append((url, save_name, kw))
        return self._dl(url, save_dir, save_name, **kw)

    def _dl(self, url, save_dir, save_name, **kw):
        os.makedirs(save_dir, exist_ok=True)
        fp = os.path.join(save_dir, save_name + ".mp4")
        with open(fp, "wb") as f:
            f.write(MP4_BYTES)
        return True, fp, ""

    def looks_like_image(self, path):
        self.looks_calls.append(path)
        try:
            with open(path, "rb") as f:
                return f.read(4).startswith(b"\xff\xd8\xff")
        except Exception:
            return False


def _patch_core_for_mp(core, monkeypatch, tmp_path):
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cap"))
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    monkeypatch.setattr(core, "_link_auth_headers", lambda url, cfg=None: {})
    monkeypatch.setattr(core, "_link_cookie_header_cfg", lambda url, cfg=None: "sid=1")
    monkeypatch.setattr(core, "_run_link_download_impl",
                        lambda url, cfg, **kw: (False, "常规下载失败", ""))
    monkeypatch.setattr(core, "_nmre_link_fallback", lambda url, cfg, **kw: ("", ""))
    monkeypatch.setattr(core._alt_media, "classify_url", lambda u: "")


def test_core_link_fallback_success_history_collision_and_postprocess(monkeypatch, tmp_path):
    import app_core as core
    out = tmp_path / "out"
    out.mkdir()
    _patch_core_for_mp(core, monkeypatch, tmp_path)
    (out / "我的视频.mp4").write_bytes(b"old")
    res = {
        "ok": True, "platform": "小红书", "title": "我的视频", "desc": "",
        "video_url": "https://cdn.example/v.mp4", "video_list": ["https://cdn.example/v.mp4"],
        "_items": [{"url": "https://cdn.example/v.mp4", "kind": "video"}],
    }
    fb = _FakeBridge(res)
    monkeypatch.setattr(core, "_media_parser_bridge", fb)
    lines, prog = [], []
    cfg = {"language": "zh", "link_dir": str(out),
           "feature_flags": {"alt_media_adapters": False}}
    ok, msg, fp = core.run_link_download(
        "https://www.xiaohongshu.com/explore/abc", cfg,
        on_line=lines.append, on_progress=prog.append)
    assert ok is True and "media-parser" in msg and os.path.isfile(fp)
    assert os.path.basename(fp) == "我的视频_1.mp4"
    assert any(x.startswith("FILE:" + fp) for x in lines)
    assert prog and prog[-1] == 100.0
    assert fb.calls["parse"][0][1]["cookie"] == "sid=1"
    # 跨域 CDN：保留 Referer，但平台 Cookie 绝不能转发到异域媒体地址
    _, _, kw = fb.calls["download"][0]
    assert "Cookie" not in kw["headers"]
    assert "Authorization" not in kw["headers"]
    assert kw["headers"]["Referer"].startswith("https://www.xiaohongshu.com/")
    hist = [json.loads(l) for l in open(core.HISTORY_FILE, encoding="utf-8") if l.strip()]
    assert hist and hist[-1]["file"] == fp and hist[-1]["site"] == "小红书"
    assert hist[-1]["kind"] == "link"


def test_core_link_fallback_skipped_and_parse_error(monkeypatch, tmp_path):
    import app_core as core
    out = tmp_path / "out"
    out.mkdir()
    _patch_core_for_mp(core, monkeypatch, tmp_path)
    # 跳过：平台未识别 → 保留原错误且不输出 media-parser 提示
    fb = _FakeBridge({"ok": False, "skipped": True})
    fb.detect_platform = lambda u: ""
    monkeypatch.setattr(core, "_media_parser_bridge", fb)
    cfg = {"language": "zh", "link_dir": str(out), "feature_flags": {"alt_media_adapters": False}}
    lines = []
    ok, msg, fp = core.run_link_download("https://example.com/x", cfg, on_line=lines.append)
    assert ok is False and "media-parser" not in msg and fb.calls["parse"] == []
    # 解析失败 → 把错误附到 msg
    fb2 = _FakeBridge({"ok": False, "skipped": False, "error": "未解析到可下载的视频/音频/图片"})
    monkeypatch.setattr(core, "_media_parser_bridge", fb2)
    ok, msg, fp = core.run_link_download("https://www.douyin.com/video/1", cfg)
    assert ok is False and "media-parser 兜底：" in msg and "未解析到" in msg


def test_core_link_fallback_cancel_and_blocked_tokens(monkeypatch, tmp_path):
    import app_core as core
    out = tmp_path / "out"
    out.mkdir()
    _patch_core_for_mp(core, monkeypatch, tmp_path)
    fb = _FakeBridge({"ok": True, "title": "t", "_items": [{"url": "https://cdn.example/v.mp4", "kind": "video"}]})
    monkeypatch.setattr(core, "_media_parser_bridge", fb)
    cfg = {"language": "zh", "link_dir": str(out), "feature_flags": {"alt_media_adapters": False}}
    ev = threading.Event()
    ev.set()
    ok, msg, fp = core.run_link_download("https://www.xiaohongshu.com/explore/a", cfg, cancel_event=ev)
    assert ok is False and fb.calls["parse"] == []


def test_core_link_fallback_partial_failure_validation_and_large_confirm(monkeypatch, tmp_path):
    import app_core as core
    out = tmp_path / "out"
    out.mkdir()
    _patch_core_for_mp(core, monkeypatch, tmp_path)

    class FB(_FakeBridge):
        def _dl(self, url, save_dir, save_name, **kw):
            os.makedirs(save_dir, exist_ok=True)
            fp = os.path.join(save_dir, save_name + ".mp4")
            if "bad" in url:
                with open(fp, "wb") as f:
                    f.write(b"<html>oops</html>" + b"x" * 40000)
            else:
                with open(fp, "wb") as f:
                    f.write(MP4_BYTES)
            return True, fp, ""

    res = {"ok": True, "title": "多P", "_items": [
        {"url": "https://cdn.example/bad.mp4", "kind": "video"},
        {"url": "https://cdn.example/good.mp4", "kind": "video"},
    ]}
    fb = FB(res)
    monkeypatch.setattr(core, "_media_parser_bridge", fb)
    cfg = {"language": "zh", "link_dir": str(out), "feature_flags": {"alt_media_adapters": False}}
    ok, msg, fp = core.run_link_download("https://www.xiaohongshu.com/explore/a", cfg)
    assert ok is True and os.path.isfile(fp) and "部分条目失败" in msg
    assert os.path.basename(fp) == "多P_2.mp4"

    # 全部失败：假媒体被校验拦截
    fb2 = FB({"ok": True, "title": "坏", "_items": [{"url": "https://cdn.example/bad.mp4", "kind": "video"}]})
    monkeypatch.setattr(core, "_media_parser_bridge", fb2)
    ok, msg, fp = core.run_link_download("https://www.xiaohongshu.com/explore/a", cfg)
    assert ok is False and "解析产物校验失败" in msg

    # 大文件确认拒绝 → 不落盘且错误中带拒绝原因
    class ConfirmDeny:
        @staticmethod
        def threshold_bytes():
            return 1000

        @staticmethod
        def needs_confirm(n):
            return n > 1000

        @staticmethod
        def format_size(n):
            return "2.0 GB"

        @staticmethod
        def threshold_text():
            return "1 KB"

        @staticmethod
        def maybe_pause_and_confirm(proc, size, **kw):
            return False, "denied"

        @staticmethod
        def declined_message(size, why):
            return "用户取消下载（拒绝测试）"

    class FBConfirm(FB):
        def _dl(self, url, save_dir, save_name, **kw):
            allow, why = kw["large_confirm"](None, 5000)
            assert allow is False and "用户取消下载" in why
            return False, "", why

    monkeypatch.setattr(core, "_download_confirm", ConfirmDeny)
    fb3 = FBConfirm({"ok": True, "title": "大文件", "_items": [{"url": "https://cdn.example/v.mp4", "kind": "video"}]})
    monkeypatch.setattr(core, "_media_parser_bridge", fb3)
    ok, msg, fp = core.run_link_download("https://www.xiaohongshu.com/explore/a", cfg)
    assert ok is False and "用户取消下载" in msg
    assert not any(n.startswith("大文件") for n in os.listdir(str(out)))


def test_core_link_fallback_image_gallery(monkeypatch, tmp_path):
    import app_core as core
    out = tmp_path / "out"
    out.mkdir()
    _patch_core_for_mp(core, monkeypatch, tmp_path)

    class FB(_FakeBridge):
        def _dl(self, url, save_dir, save_name, **kw):
            os.makedirs(save_dir, exist_ok=True)
            fp = os.path.join(save_dir, save_name + ".jpg")
            with open(fp, "wb") as f:
                f.write(JPEG_BYTES)
            return True, fp, ""

    res = {"ok": True, "title": "图集", "_items": [
        {"url": "https://cdn.example/1.jpg", "kind": "image"},
        {"url": "https://cdn.example/2.jpg", "kind": "image"},
    ]}
    fb = FB(res)
    monkeypatch.setattr(core, "_media_parser_bridge", fb)
    cfg = {"language": "zh", "link_dir": str(out), "feature_flags": {"alt_media_adapters": False}}
    ok, msg, fp = core.run_link_download("https://www.xiaohongshu.com/explore/a", cfg)
    assert ok is True and os.path.basename(fp) == "图集_1.jpg"
    files = sorted(n for n in os.listdir(str(out)) if n.startswith("图集"))
    assert files == ["图集_1.jpg", "图集_2.jpg"]
    assert len(fb.looks_calls) == 2
    hist = [json.loads(l) for l in open(core.HISTORY_FILE, encoding="utf-8") if l.strip()]
    assert len(hist) == 2


def test_core_link_fallback_live_stream_respects_live_minutes(monkeypatch, tmp_path):
    import app_core as core
    out = tmp_path / "out"
    out.mkdir()
    _patch_core_for_mp(core, monkeypatch, tmp_path)

    class FakeEngine:
        @staticmethod
        def find_nmre(**kw):
            return "/nmre"

        @staticmethod
        def is_hls_or_dash_url(u):
            return ".m3u8" in u

        @staticmethod
        def manifest_is_live(url, **kw):
            return True

        @staticmethod
        def remove_tree(p):
            import shutil
            shutil.rmtree(p, ignore_errors=True)

    monkeypatch.setattr(core, "_nmre_engine", FakeEngine)
    monkeypatch.setattr(core, "FFMPEG", sys.executable)
    fb = _FakeBridge({"ok": True, "title": "直播",
                      "_items": [{"url": "https://cdn.example/live.m3u8", "kind": "video"}]})
    monkeypatch.setattr(core, "_media_parser_bridge", fb)
    cfg = {"language": "zh", "link_dir": str(out), "live_record_minutes": 0,
           "feature_flags": {"alt_media_adapters": False}}
    ok, msg, fp = core.run_link_download("https://www.xiaohongshu.com/explore/a", cfg)
    assert ok is False and "直播录制已关闭" in msg
    cfg["live_record_minutes"] = 2
    ok, msg, fp = core.run_link_download("https://www.xiaohongshu.com/explore/a", cfg)
    assert ok is True and fb.calls["download"][-1][2]["live"] is True
    assert fb.calls["download"][-1][2]["max_sec"] == 120
    # 不限时（-1）也必须以直播模式传给 N_m3u8DL-RE（max_sec=0）
    cfg["live_record_minutes"] = -1
    ok, msg, fp = core.run_link_download("https://www.xiaohongshu.com/explore/a", cfg)
    assert ok is True and fb.calls["download"][-1][2]["live"] is True
    assert fb.calls["download"][-1][2]["max_sec"] == 0
    assert not any(n.startswith(".mp_tmp_") for n in os.listdir(str(out)))

def test_plan_items_prefer_audio_for_audio_only_quality():
    """v5.3.0：「清晰度上限=仅音频」时优先只下独立音轨，没有音轨才退回视频+后处理抽音频。"""
    parsed = {"ok": True, "video_url": "https://v.example/a.mp4",
              "video_list": ["https://v.example/a.mp4"],
              "audio_url": "https://v.example/a.m4a", "image_list": []}
    assert [it["kind"] for it in mpb.plan_items(parsed)] == ["video"]
    audio_items = mpb.plan_items(parsed, prefer_audio=True)
    assert audio_items == [{"url": "https://v.example/a.m4a", "kind": "audio"}]
    # 没有独立音轨时不能把整条任务判成空
    parsed2 = {"ok": True, "video_url": "https://v.example/b.mp4",
               "video_list": [], "audio_url": "", "image_list": []}
    assert [it["kind"] for it in mpb.plan_items(parsed2, prefer_audio=True)] == ["video"]
    # 解析失败/图片贴同样保持原行为
    assert mpb.plan_items({"ok": False}, prefer_audio=True) == []


def test_core_link_fallback_audio_only_and_resolution_notice(monkeypatch, tmp_path):
    """v5.3.0：兜底尊重「仅音频」；设置清晰度上限时明确提示该路径不裁剪清晰度。"""
    import app_core as core
    out = tmp_path / "out"
    out.mkdir()
    _patch_core_for_mp(core, monkeypatch, tmp_path)
    seen = {}

    class _B(_FakeBridge):
        def plan_items(self, res, **kw):
            seen["prefer_audio"] = kw.get("prefer_audio")
            items = list(self.res.get("_items", []))
            if kw.get("prefer_audio"):
                return [{"url": "https://cdn.example/a.m4a", "kind": "audio"}]
            return items

    res = {"ok": True, "platform": "小红书", "title": "曲子", "desc": "",
           "video_url": "https://cdn.example/v.mp4", "video_list": ["https://cdn.example/v.mp4"],
           "_items": [{"url": "https://cdn.example/v.mp4", "kind": "video"}]}
    bridge = _B(res)
    monkeypatch.setattr(core, "_media_parser_bridge", bridge)
    lines = []
    cfg = {"language": "zh", "link_dir": str(out), "video_quality": "audio",
           "feature_flags": {"alt_media_adapters": False}}
    ok, msg, fp = core.run_link_download(
        "https://www.xiaohongshu.com/explore/abc", cfg, on_line=lines.append)
    assert ok is True and seen["prefer_audio"] is True
    assert bridge.calls["download"][-1][0] == "https://cdn.example/a.m4a"
    # 设了清晰度上限（非最佳/非仅音频）时给出一行提示，避免用户以为上限失效
    lines2 = []
    cfg2 = dict(cfg, video_quality="720")
    ok2, _m2, _f2 = core.run_link_download(
        "https://www.xiaohongshu.com/explore/abc", cfg2, on_line=lines2.append)
    assert ok2 is True
    assert any("清晰度上限" in s and "720" in s for s in lines2), lines2
