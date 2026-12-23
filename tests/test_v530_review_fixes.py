# -*- coding: utf-8 -*-
"""v5.2.9 二次审查修复回归：L1–L8 + R1/R2 全部缺陷。"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import app_core as core
import alt_media
import media_parser_bridge as mpb
import nmre_engine as nmre

def _mp4_box(tag, payload=b""):
    return (8 + len(payload)).to_bytes(4, "big") + tag + payload


from media_fixtures import build_valid_mp4
MP4_BYTES = build_valid_mp4(40000)  # 真实 ffmpeg MP4 固定资产（完整 moov + 真实码流 mdat）
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 2000
LIVE_SCRIPT = r'''
import base64, os, sys, time
args = list(sys.argv)
def _val(flag, default=""):
    try:
        return args[args.index(flag) + 1]
    except Exception:
        return default
save_dir = _val("--save-dir")
name = _val("--save-name", "out")
os.makedirs(save_dir, exist_ok=True)
payload_file = os.environ.get("FAKE_PAYLOAD_FILE", "")
if payload_file:
    with open(payload_file, "rb") as pf:
        payload = pf.read()
else:
    payload = base64.b64decode(os.environ.get("FAKE_PAYLOAD_B64", ""))
with open(os.path.join(save_dir, name + ".mp4"), "wb") as f:
    f.write(payload)
time.sleep(30)
'''


# ---------------- L1：直播空闲超时保留可用录制，残片/截断仍失败 ----------------

def test_live_idle_timeout_keeps_valid_recording_and_rejects_truncated(tmp_path, monkeypatch):
    import base64
    save = tmp_path / "out"
    save.mkdir(exist_ok=True)
    # E9：40KB MP4 的 base64 约 53KB，超过 Windows 32,767 字符环境变量上限；改用临时文件传递。
    _pf = tmp_path / "payload.mp4"
    _pf.write_bytes(MP4_BYTES)
    monkeypatch.setenv("FAKE_PAYLOAD_FILE", str(_pf))
    # 直播入口走同一判定：合法录制应成功返回文件
    ok, out, err = nmre.download(
        "https://cdn.example/live.m3u8", str(save), save_name="livesave", live=True,
        pre_args=["-c", LIVE_SCRIPT], idle_timeout=0.5, timeout_limit=15,
        nmre_path=sys.executable)
    assert ok is True and out and os.path.isfile(out), err
    fp = save / "livesave.mp4"
    assert fp.stat().st_size == len(MP4_BYTES)
    assert nmre.recorded_output_usable(str(fp)) is True
    # 16 字节残片仍然是失败
    tiny = save / "tiny.mp4"
    tiny.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    assert nmre.recorded_output_usable(str(tiny)) is False
    # ftyp + mdat 但缺 moov 的截断 MP4 拒绝
    trunc = save / "trunc.mp4"
    box = b"\x00\x00\x00\x08mdat"
    trunc.write_bytes(b"\x00\x00\x00\x18ftypmp42" + box + b"x" * 50000)
    assert nmre.recorded_output_usable(str(trunc)) is False
    # 直播只落 16 字节残片：不能误报成功
    save2 = tmp_path / "out_tiny"
    save2.mkdir(exist_ok=True)
    _pf2 = tmp_path / "payload_tiny.bin"
    _pf2.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    monkeypatch.setenv("FAKE_PAYLOAD_FILE", str(_pf2))
    ok2, out2, err2 = nmre.download(
        "https://cdn.example/live.m3u8", str(save2), save_name="livesave", live=True,
        pre_args=["-c", LIVE_SCRIPT], idle_timeout=0.5, timeout_limit=15,
        nmre_path=sys.executable)
    assert ok2 is False and not out2 and "空闲超时" in err2
    # 点播空闲超时仍失败（即使目录里有合法文件）
    res_vod = nmre.download(
        "https://cdn.example/vod.mp4", str(save), save_name="livesave", live=False,
        pre_args=["-c", "import time; time.sleep(10)"], idle_timeout=0.4, timeout_limit=10,
        nmre_path=sys.executable)
    assert res_vod[0] is False and "空闲超时" in res_vod[2]


# ---------------- R1：alt_media 重定向不泄漏 Cookie/Authorization ----------------

def test_alt_media_redirect_strips_credentials_and_manifests():
    seen = {}

    class Target(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen["headers"] = dict(self.headers.items())
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><title>ok</title></html>")

    class Start(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:%d/final" % target.server_address[1])
            self.end_headers()

    target = ThreadingHTTPServer(("127.0.0.1", 0), Target)
    start = ThreadingHTTPServer(("127.0.0.1", 0), Start)
    for s in (target, start):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        url = "http://127.0.0.1:%d/start" % start.server_address[1]
        data, _h, status = alt_media._http_get(
            url, headers={"Cookie": "sid=SECRET", "Authorization": "Bearer TOK",
                          "X-API-Key": "KEY", "Referer": "https://page.example/p"})
        assert status == 200 and b"ok" in data
        low = {k.lower(): v for k, v in seen["headers"].items()}
        assert "cookie" not in low and "authorization" not in low and "x-api-key" not in low
        assert low.get("referer", "") == "https://page.example/p"
        # 同一主机同端口不降级时不剥离（保持站内跳转携带凭据的能力）
        same = alt_media._SafeAltRedirectHandler().redirect_request(
            __import__("urllib.request").request.Request(
                "https://site.example/a", headers={"Cookie": "a=1", "Authorization": "Bearer x"}),
            None, 302, "Found", {}, "https://site.example/b")
        assert same.headers.get("Cookie") == "a=1"
        # 同主机不同端口也要剥离
        diff_port = alt_media._SafeAltRedirectHandler().redirect_request(
            __import__("urllib.request").request.Request(
                "http://127.0.0.1:8001/a", headers={"Cookie": "a=1", "Authorization": "Bearer x"}),
            None, 302, "Found", {}, "http://127.0.0.1:8002/b")
        assert not diff_port.headers.get("Cookie")
        assert not diff_port.headers.get("Authorization")
    finally:
        for s in (start, target):
            s.shutdown()
            s.server_close()


# ---------------- R2：主清单→跨主机变体流不带凭据 ----------------

def test_manifest_variant_cross_host_strips_credentials(monkeypatch):
    calls = []

    def fake_fetch(url, headers=None, proxy="", timeout=10.0, max_bytes=0):
        calls.append((url, dict(headers or {})))
        if url == "https://page.example/master.m3u8":
            return ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\n"
                    "https://cdn.other.example/low/live.m3u8\n")
        if url == "https://cdn.other.example/low/live.m3u8":
            return "#EXTM3U\n#EXTINF:2,\nseg.ts\n"
        return ""

    monkeypatch.setattr(nmre, "fetch_manifest_text", fake_fetch)
    hdr = {"Cookie": "sessionid=SECRET", "Authorization": "Bearer TOK",
           "Referer": "https://page.example/w", "User-Agent": "UA"}
    assert nmre.manifest_is_live("https://page.example/master.m3u8", headers=hdr) is True
    assert len(calls) == 2
    vh = {k.lower(): v for k, v in calls[1][1].items()}
    assert "cookie" not in vh and "authorization" not in vh
    assert vh.get("referer") == "https://page.example/w"
    # 同源变体保留凭据
    calls.clear()
    def fake_same(url, headers=None, proxy="", timeout=10.0, max_bytes=0):
        calls.append((url, dict(headers or {})))
        if url.endswith("master.m3u8"):
            return "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nlow/live.m3u8\n"
        return "#EXTM3U\n#EXTINF:2,\nseg.ts\n"
    monkeypatch.setattr(nmre, "fetch_manifest_text", fake_same)
    assert nmre.manifest_is_live("https://page.example/master.m3u8", headers=hdr) is True
    assert calls[1][0] == "https://page.example/low/live.m3u8"
    assert calls[1][1].get("Cookie") == "sessionid=SECRET"


# ---------------- L2 / L5：四列表（图片桶、图文默认链路、英文标签） ----------------

def test_four_lists_image_bucket_and_gallery_plan():
    parsed = {
        "ok": True, "platform": "抖音", "title": "图集",
        "video_url": "", "video_list": [],
        "audio_url": "https://sf3.douyin.com/bgm.mp3", "audio_role": "bgm",
        "image_list": ["https://p.example/1.jpg", "https://p.example/2.jpg"],
    }
    lists = mpb.media_lists(parsed)
    assert set(lists.keys()) == {"video", "audio", "bgm", "image"}
    assert [x["url"] for x in lists["image"]] == ["https://p.example/1.jpg", "https://p.example/2.jpg"]
    assert lists["image"][0]["kind"] == "image" and lists["image"][0]["list_key"] == "image"
    assert lists["bgm"][0]["role"] == "bgm"
    # 默认链路必须下全部图片，不再只下 BGM
    assert mpb.plan_items(parsed) == [
        {"url": "https://p.example/1.jpg", "kind": "image"},
        {"url": "https://p.example/2.jpg", "kind": "image"},
    ]
    # 纯图文无音轨：不再 0/0/0
    pure = dict(parsed, audio_url="", image_list=["https://p.example/a.webp"])
    pl = mpb.media_lists(pure)
    assert len(pl["image"]) == 1 and len(pl["audio"]) == 0 and len(pl["bgm"]) == 0
    assert [x["url"] for x in mpb.plan_items(pure)] == ["https://p.example/a.webp"]
    # 英文标签
    mixed = {
        "ok": True, "platform": "抖音", "title": "mix",
        "video_url": "https://v.example/v.mp4", "video_list": ["https://v.example/v.mp4"],
        "audio_url": "https://v.example/bgm.mp3", "audio_role": "bgm",
        "image_list": ["https://v.example/i.jpg"],
    }
    en = mpb.media_lists(mixed, lang="en")
    assert en["video"][0]["label"] == "Video 1"
    assert en["audio"][0]["label"] == "Original audio (extracted)"
    assert en["bgm"][0]["label"] == "Background music"
    assert en["image"][0]["label"] == "Image 1"
    zh = mpb.media_lists(mixed, lang="zh")
    assert zh["audio"][0]["label"] == "视频原声（提取音频）" and zh["image"][0]["label"] == "图片 1"


def test_preview_and_single_image_download(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cap"))
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    monkeypatch.setattr(core, "_link_cookie_header_cfg", lambda url, cfg=None: "")
    monkeypatch.setattr(core._media_parser_bridge, "available", lambda: True)
    monkeypatch.setattr(core._media_parser_bridge, "detect_platform", lambda u: "抖音")
    res = {"ok": True, "platform": "抖音", "title": "图集",
           "video_url": "", "video_list": [],
           "audio_url": "https://p.example/bgm.mp3", "audio_role": "bgm",
           "image_list": ["https://p.example/1.jpg"]}
    monkeypatch.setattr(core._media_parser_bridge, "parse_url", lambda url, **kw: dict(res))
    preview = core.preview_link_media_lists("https://v.douyin.com/x", {"language": "en"})
    assert preview["ok"] is True and len(preview["image"]) == 1
    assert preview["image"][0]["label"] == "Image 1"
    called = {}

    def fake_dl(url, save_dir, save_name, **kw):
        called.update(url=url, kind=kw.get("kind"))
        fp = os.path.join(save_dir, save_name + ".jpg")
        with open(fp, "wb") as f:
            f.write(JPEG_BYTES)
        return True, fp, ""

    monkeypatch.setattr(core._media_parser_bridge, "download_media_item", fake_dl)
    mono = []

    def fake_pp(fp, url, cfg, **kw):
        mono.append(fp)
        return fp, ""

    monkeypatch.setattr(core, "_apply_link_postprocess", fake_pp)
    ok, msg, fp = core.run_media_list_item(
        "https://v.douyin.com/x", preview["image"][0],
        {"language": "zh", "link_dir": str(out), "feature_flags": {"alt_media_adapters": False}})
    assert ok is True, msg
    assert called == {"url": "https://p.example/1.jpg", "kind": "image"}
    assert fp.endswith(".jpg") and os.path.isfile(fp) and mono == []


# ---------------- L3：重解析后按稳定身份选条目，不按 index 猜 ----------------

def _fake_mp_bridge(parsed_factory, download_spy):
    class FB:
        @staticmethod
        def available():
            return True

        @staticmethod
        def detect_platform(url):
            return "抖音"

        @staticmethod
        def parse_url(url, **kw):
            return parsed_factory()

        @staticmethod
        def media_lists(res, lang="zh"):
            return mpb.media_lists(res, lang=lang)

        @staticmethod
        def download_media_item(url, save_dir, save_name, **kw):
            download_spy.append(url)
            os.makedirs(save_dir, exist_ok=True)
            fp = os.path.join(save_dir, save_name + ".mp4")
            with open(fp, "wb") as f:
                f.write(MP4_BYTES)
            return True, fp, ""

    return FB


def test_reselection_uses_stable_identity_when_order_and_signature_change(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cap"))
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    monkeypatch.setattr(core, "_link_cookie_header_cfg", lambda url, cfg=None: "")
    monkeypatch.setattr(core, "_apply_link_postprocess", lambda fp, url, cfg, **kw: (fp, ""))
    calls = []
    state = {"parse": 0}
    A = "https://cdn.example/video/A.mp4?sign=old"
    B = "https://cdn.example/video/B.mp4?sign=old"

    def parsed():
        state["parse"] += 1
        if state["parse"] == 1:
            # 重解析后顺序反转 + 签名刷新
            urls = ["https://cdn.example/video/B.mp4?sign=new",
                    "https://cdn.example/video/A.mp4?sign=new"]
        else:
            # 数量减少 + 签名再次刷新
            urls = ["https://cdn.example/video/B.mp4?sign=new2"]
        return {"ok": True, "platform": "抖音", "title": "多P",
                "video_url": urls[0], "video_list": urls, "image_list": []}

    fb = _fake_mp_bridge(parsed, calls)
    monkeypatch.setattr(core, "_media_parser_bridge", fb)
    cfg = {"language": "zh", "link_dir": str(out), "feature_flags": {"alt_media_adapters": False}}
    # 第一次解析 [A,B]，选中 B
    sel_B = {"list_key": "video", "index": 1, "url": B, "kind": "video",
             "role": "video", "extract_audio": False}
    ok, msg, fp = core.run_media_list_item("https://v.douyin.com/x", sel_B, cfg)
    assert ok is True, msg
    assert calls[-1] == "https://cdn.example/video/B.mp4?sign=new"
    # 第三次解析只剩 B：按稳定身份仍选中 B
    sel_B_old = {"list_key": "video", "index": 0, "url": A, "kind": "video",
                 "role": "video", "extract_audio": False}
    # 选择 A 但只剩 B → 明确报条目已不存在，绝不按 index 错下 B
    ok2, msg2, fp2 = core.run_media_list_item("https://v.douyin.com/x", sel_B_old, cfg)
    assert ok2 is False and "已不存在" in msg2 and fp2 == ""


def test_select_media_entry_direct():
    lists = {
        "video": [
            {"url": "https://cdn2.example/2.mp4?sig=bb", "kind": "video", "role": "video", "index": 0},
            {"url": "https://cdn1.example/1.mp4?sig=aa", "kind": "video", "role": "video", "index": 1},
        ],
        "audio": [], "bgm": [], "image": [],
    }
    sel = {"list_key": "video", "url": "https://cdn1.example/1.mp4?sig=old", "kind": "video",
           "role": "video", "extra": None}
    got = core._select_media_list_entry(lists, sel)
    assert got and got["url"] == "https://cdn1.example/1.mp4?sig=aa"
    assert core._select_media_list_entry(lists, {"list_key": "video",
            "url": "https://cdn1.example/missing.mp4", "kind": "video", "role": "video"}) is None


# ---------------- L4：历史保留站点名与直播徽标 ----------------

def test_history_site_and_live_kind(monkeypatch, tmp_path):
    assert core._link_history_site_kind("https://www.douyin.com/video/123") == ("抖音", "link")
    assert core._link_history_site_kind("https://live.douyin.com/123") == ("抖音", "live")
    hfile = tmp_path / "h.jsonl"
    monkeypatch.setattr(core, "HISTORY_FILE", str(hfile))
    fp = tmp_path / "x.mp4"
    fp.write_bytes(MP4_BYTES)
    core._record_link_download_history([str(fp)], "https://live.douyin.com/123")
    hist = [json.loads(x) for x in hfile.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert hist[-1]["site"] == "抖音" and hist[-1]["kind"] == "live"
    # 主流程自动补齐（即使 impl 没传 site/kind）
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cap"))
    monkeypatch.setattr(core, "HISTORY_FILE", str(hfile))
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda url, cfg=None: "")
    src = tmp_path / "download.mp4"
    src.write_bytes(MP4_BYTES)
    monkeypatch.setattr(core, "_run_link_download_impl",
                        lambda url, cfg, **kw: (True, "ok", str(src)))
    monkeypatch.setattr(core, "_apply_link_postprocess", lambda f, u, c, **kw: (f, ""))
    ok, msg, out = core.run_link_download(
        "https://www.douyin.com/video/1", {"language": "zh", "link_dir": str(tmp_path)})
    assert ok is True
    hist = [json.loads(x) for x in hfile.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert hist[-1]["site"] == "抖音" and hist[-1]["kind"] == "link"


# ---------------- L6：共享托管裸域/租户边界 ----------------

def test_hosts_share_site_shared_hosting_tenants():
    assert core._hosts_share_site("github.io", "alice.github.io") is False
    assert core._hosts_share_site("alice.github.io", "bob.github.io") is False
    assert core._hosts_share_site("alice.github.io", "sub.alice.github.io") is True
    assert core._hosts_share_site("a.foo.co.uk", "b.bar.co.uk") is False
    assert core._hosts_share_site("sub.example.co.uk", "example.co.uk") is True
    hdr = {"Cookie": "sid=1", "Authorization": "Bearer t", "Referer": "https://bob.github.io/p"}
    cross = core._headers_for_media_target(
        "https://alice.github.io/v.mp4", "https://bob.github.io/p", hdr, {})
    assert "Cookie" not in cross and "Authorization" not in cross
    same = core._headers_for_media_target(
        "https://sub.alice.github.io/v.mp4", "https://alice.github.io/p", hdr, {})
    assert same.get("Cookie") == "sid=1"


# ---------------- L7：无扩展名直链不多发探测 GET ----------------

def test_extensionless_direct_link_only_one_get(monkeypatch, tmp_path):
    counts = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            counts["n"] += 1
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(MP4_BYTES)))
            self.end_headers()
            self.wfile.write(MP4_BYTES)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = "http://127.0.0.1:%d" % srv.server_address[1]
        target = base + "/download?id=1&token=abc"
        out = tmp_path / "out"
        out.mkdir()
        monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cap"))
        monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "h.jsonl"))
        monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
        monkeypatch.setattr(core, "_link_auth_headers", lambda url, cfg=None: {})
        monkeypatch.setattr(core, "_link_cookie_header_cfg", lambda url, cfg=None: "")
        monkeypatch.setattr(core._alt_media, "classify_url", lambda u: "")
        monkeypatch.setattr(core, "_run_link_download_impl",
                            lambda url, cfg, **kw: (False, "常规失败", ""))
        monkeypatch.setattr(core, "_nmre_link_fallback", lambda url, cfg, **kw: ("", ""))
        monkeypatch.setattr(core, "_apply_link_postprocess", lambda f, u, c, **kw: (f, ""))
        parsed = {"ok": True, "platform": "抖音", "title": "无扩展名直链",
                  "video_url": target, "video_list": [target], "image_list": []}
        monkeypatch.setattr(core._media_parser_bridge, "available", lambda: True)
        monkeypatch.setattr(core._media_parser_bridge, "detect_platform", lambda u: "抖音")
        monkeypatch.setattr(core._media_parser_bridge, "parse_url",
                            lambda url, **kw: dict(parsed))
        cfg = {"language": "zh", "link_dir": str(out), "feature_flags": {"alt_media_adapters": False}}
        ok, msg, fp = core.run_link_download("https://v.douyin.com/x", cfg)
        assert ok is True, msg
        assert counts["n"] == 1, "无扩展名直链应只发 1 次 GET（实测 %d）" % counts["n"]
        # probe_media_kind 对真正像清单的无扩展名地址仍能识别（N8 不回归）
        assert nmre._url_looks_manifest_path("https://cdn.example/hls/index?token=1") is True
        # 增强版4：泛化路径词 /stream、/live/stream 不再触发预探测，避免消耗一次性 token
        assert nmre._url_looks_manifest_path("https://cdn.example/stream?token=1") is False
        assert nmre._url_looks_manifest_path("https://cdn.example/live/stream") is False
        assert nmre._url_looks_manifest_path(target) is False
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------- L8：抽原声失败绝不把源 mp4 当音频落盘 ----------------

def test_extract_audio_failure_does_not_keep_source_mp4(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cap"))
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "h.jsonl"))
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    monkeypatch.setattr(core, "_link_cookie_header_cfg", lambda url, cfg=None: "")
    calls = []
    parsed = {"ok": True, "platform": "抖音", "title": "视频",
              "video_url": "https://v.example/v.mp4", "video_list": ["https://v.example/v.mp4"],
              "audio_url": "https://v.example/bgm.mp3", "audio_role": "bgm", "image_list": []}
    fb = _fake_mp_bridge(lambda: parsed, calls)
    monkeypatch.setattr(core, "_media_parser_bridge", fb)
    # 后处理声称成功但未生成音频，仅返回源视频路径
    monkeypatch.setattr(core, "_apply_link_postprocess", lambda fp, url, cfg, **kw: (fp, "未抽到音频"))
    cfg = {"language": "zh", "link_dir": str(out), "feature_flags": {"alt_media_adapters": False}}
    sel_audio = {"list_key": "audio", "index": 0, "url": "https://v.example/v.mp4",
                 "kind": "video", "role": "audio", "extract_audio": True}
    ok, msg, fp = core.run_media_list_item("https://v.douyin.com/x", sel_audio, cfg)
    assert ok is False and "提取原声失败" in msg and fp == ""
    assert not [n for n in os.listdir(str(out)) if n.endswith(".mp4")]
    assert not [n for n in os.listdir(str(out)) if n.startswith("视频")]
