# -*- coding: utf-8 -*-
"""v5.2.9 三次审查修复回归：M1 无扩展名清单、R3 自定义认证头、L1b 录制成品边界。"""
import base64
import os
import sys
import threading
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


import alt_media
import app_core as core
import browser_worker
import hls_repair
import media_parser_bridge as mpb
import nmre_engine as nmre
import safe_headers


def _mp4_box(tag, payload=b""):
    return (8 + len(payload)).to_bytes(4, "big") + tag + payload


from media_fixtures import build_valid_mp4
MP4_BYTES = build_valid_mp4(40000)  # 真实 ffmpeg MP4（完整 moov + 真实码流 mdat）

HLS_BODY = b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-ENDLIST\n#EXTINF:1.0,\nseg.ts\n"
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


@contextmanager
def _serve(handler_cls):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------- M1：无扩展名签名 HLS/DASH 地址识别与兜底 ----------------

def test_m1_url_looks_manifest_path_expanded_but_not_direct_links():
    for u in (
        "https://cdn.example/hls/abc123?token=SECRET",
        "https://cdn.example/vod/abc123",
        "https://cdn.example/v/abc123?format=m3u8",
        "https://cdn.example/dash/abc123",
        "https://cdn.example/live/room9?format=hls",
        "https://cdn.example/api/manifest?token=x",
        "https://cdn.example/v/abc?type=dash",
        "https://cdn.example/abc?output=mpd",
    ):
        assert nmre._url_looks_manifest_path(u) is True, u
    for u in (
        "https://cdn.example/download?id=1&token=abc",
        "https://cdn.example/media/xyz123.mp4",
        "https://cdn.example/api/v1/items?token=xyz",
        "https://cdn.example/user/123/avatar.png",
        # 增强版4：通用路径词/矩阵参数/尾斜杠不再误判清单，避免消耗一次性签名 token
        "https://cdn.example/play/9f8e7d",
        "https://cdn.example/stream?token=1",
        "https://cdn.example/live/stream",
        "https://cdn.example/live/clip.mp4;jsessionid=ABC",
        "https://cdn.example/live/clip.mp4/",
    ):
        assert nmre._url_looks_manifest_path(u) is False, u


def test_m1_probe_detect_and_manifest_live_for_extensionless_hls():
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            hits.append((self.path, dict(self.headers.items())))
            self.send_response(200)
            if "format=mpd" in self.path:
                self.send_header("Content-Type", "application/dash+xml")
                body = b'<?xml version="1.0"?><MPD type="static"></MPD>'
            else:
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                body = HLS_BODY
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with _serve(Handler) as srv:
        base = "http://127.0.0.1:%d" % srv.server_address[1]
        for path, expect in (
            ("/hls/abc123?token=SECRET", "hls"),
            ("/vod/abc123", "hls"),
            ("/v/abc123?format=m3u8", "hls"),
            ("/dash/abc?format=mpd", "dash"),
        ):
            url = base + path
            assert nmre.probe_media_kind(url) == expect, url
            assert nmre.detect_media_kind(url) == expect, url
        assert nmre.manifest_is_live(base + "/hls/abc123?token=SECRET") is False
        assert hits and all("SECRET" not in h["Referer"] if "Referer" in h else True for _p, h in hits)


def test_m1_download_media_item_response_driven_nmre_fallback(monkeypatch, tmp_path):
    calls = []
    hit_paths = []

    def fake_nmre_download(url, save_dir, save_name="", **kw):
        calls.append(url)
        fp = os.path.join(save_dir, (save_name or "out") + ".mp4")
        with open(fp, "wb") as f:
            f.write(MP4_BYTES)
        return True, fp, ""

    monkeypatch.setattr(nmre, "download", fake_nmre_download)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            hit_paths.append(self.path)
            if self.path.startswith("/hls/"):
                body = HLS_BODY
                ct = "application/vnd.apple.mpegurl"
            elif self.path.startswith("/opaque/ct"):
                body = HLS_BODY
                ct = "application/x-mpegURL"
            elif self.path.startswith("/opaque/body"):
                body = HLS_BODY
                ct = "application/octet-stream"
            else:
                body = b"not found"
                ct = "text/plain"
            self.send_response(200)
            self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with _serve(Handler) as srv:
        base = "http://127.0.0.1:%d" % srv.server_address[1]
        for path, name in (
            ("/hls/abc123?token=SECRET", "known"),
            ("/opaque/ct?id=1", "ct"),
            ("/opaque/body?id=2", "body"),
        ):
            url = base + path
            out = tmp_path / name
            out.mkdir()
            ok, fp, err = mpb.download_media_item(
                url, str(out), name, headers={"Referer": "https://page.example/p"},
                proxy="", ffmpeg_path=sys.executable, nmre_path="fake-nmre")
            assert ok is True, (path, err)
            assert calls[-1] == url
            assert os.path.isfile(fp)
    assert len(calls) == 3
    # 已识别清单路径由探测识别，未知路径由直连响应头/正文识别后转交 NMRE
    assert sum(1 for p in hit_paths if p.startswith("/hls/")) >= 1
    assert hit_paths.count("/opaque/ct?id=1") == 1
    assert hit_paths.count("/opaque/body?id=2") == 1


# ---------------- R3：跨源重定向严格白名单，剥离任意自定义认证头 ----------------

def test_r3_safe_headers_policy_and_app_core_custom_headers():
    headers = {
        "Cookie": "sid=1", "Authorization": "Bearer t", "Proxy-Authorization": "Basic x",
        "X-API-Key": "k", "X-Weibo-Token": "w", "X-Custom-Auth": "c",
        "User-Agent": "UA", "Referer": "https://a.example/p",
        "Accept-Language": "zh-CN", "Range": "bytes=0-9",
    }
    assert safe_headers.redirect_requires_header_strip(
        "https://a.example/x", "https://a.example:443/y") is False
    assert safe_headers.redirect_requires_header_strip(
        "https://a.example/x", "https://a.example:8443/y") is True
    assert safe_headers.redirect_requires_header_strip(
        "https://a.example/x", "http://a.example/y") is True
    assert safe_headers.redirect_requires_header_strip(
        "https://a.example/x", "https://b.example/y") is True
    kept = safe_headers.filter_cross_origin_headers(headers)
    low = {k.lower(): v for k, v in kept.items()}
    assert set(low) == {"user-agent", "referer", "accept-language", "range"}
    # app_core 跨站媒体头同样使用白名单，不再只靠固定黑名单
    cross = core._headers_for_media_target(
        "https://cdn.other.example/v.mp4", "https://page.example/p", headers, {})
    low2 = {k.lower() for k in cross}
    assert "x-weibo-token" not in low2 and "x-custom-auth" not in low2
    assert "x-api-key" not in low2 and "cookie" not in low2 and "authorization" not in low2
    assert cross.get("Referer") == "https://a.example/p" and cross.get("User-Agent") == "UA"


def test_r3_requests_direct_download_strips_custom_headers_cross_origin_and_keeps_same_origin(tmp_path):
    seen = {}
    media = MP4_BYTES

    class Target(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen[self.path] = dict(self.headers.items())
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(media)))
            self.end_headers()
            self.wfile.write(media)

    class Start(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen[self.path] = dict(self.headers.items())
            if self.path.startswith("/same-final.mp4"):
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(media)))
                self.end_headers()
                self.wfile.write(media)
                return
            if self.path.startswith("/cross"):
                loc = "http://127.0.0.1:%d/target.mp4" % target.server_address[1]
            else:
                loc = "http://127.0.0.1:%d/same-final.mp4" % start.server_address[1]
            self.send_response(302)
            self.send_header("Location", loc)
            self.end_headers()

    headers = {
        "Cookie": "sid=SECRET", "Authorization": "Bearer TOK", "X-API-Key": "KEY",
        "X-Weibo-Token": "WB", "X-Custom-Auth": "CUSTOM",
        "Referer": "https://weibo.com/p", "User-Agent": "UA-TEST",
    }
    with _serve(Target) as target, _serve(Start) as start:
        base = "http://127.0.0.1:%d" % start.server_address[1]
        out1 = tmp_path / "a"
        out2 = tmp_path / "b"
        out1.mkdir()
        out2.mkdir()
        ok, fp, err = mpb._download_direct(base + "/cross", str(out1), "cross", headers=headers)
        assert ok is True, err
        low = {k.lower(): v for k, v in seen["/target.mp4"].items()}
        for name in ("cookie", "authorization", "x-api-key", "x-weibo-token", "x-custom-auth"):
            assert name not in low, name
        assert low.get("referer") == "https://weibo.com/p" and low.get("user-agent") == "UA-TEST"
        # 同源跳转保留全部头（包括自定义认证头）
        ok2, fp2, err2 = mpb._download_direct(base + "/same", str(out2), "same", headers=headers)
        assert ok2 is True, err2
        low_same = {k.lower(): v for k, v in seen["/same-final.mp4"].items()}
        # requests 自身重定向会重建 Cookie，这里确认同源不误伤自定义认证头
        assert low_same.get("authorization") == "Bearer TOK"
        assert low_same.get("x-weibo-token") == "WB"
        assert low_same.get("x-custom-auth") == "CUSTOM"


def test_r3_alt_media_and_urllib_handlers_strip_custom_auth():
    req = urllib.request.Request(
        "https://a.example/start", headers={
            "Cookie": "sid=1", "Authorization": "Bearer t", "X-API-Key": "k",
            "X-Weibo-Token": "w", "X-Custom-Auth": "c",
            "Referer": "https://a.example/p", "User-Agent": "UA", "Range": "bytes=0-9",
        })
    for handler in (nmre._SafeRedirectHandler(), alt_media._SafeAltRedirectHandler(),
                    hls_repair._SafeRepairRedirectHandler()):
        new = handler.redirect_request(req, None, 302, "Found", {}, "https://b.example/v.mp4")
        low = {k.lower(): v for k, v in new.header_items()}
        for name in ("cookie", "authorization", "x-api-key", "x-weibo-token", "x-custom-auth"):
            assert name not in low, (type(handler).__name__, name)
        assert low.get("referer") == "https://a.example/p"
        assert low.get("user-agent") == "UA"
        # 同源仍保留全部头
        same = handler.redirect_request(req, None, 302, "Found", {},
                                        "https://a.example/v.mp4")
        low_same = {k.lower(): v for k, v in same.header_items()}
        assert low_same.get("cookie") == "sid=1"
        assert low_same.get("x-weibo-token") == "w"
        assert low_same.get("x-custom-auth") == "c"

    # browser_worker：跨主机时剥离所有旧敏感头，但允许按目标主机重算 Cookie
    bw = browser_worker._SafeRedirectHandler(
        cookie_provider=lambda u: "fresh=1" if "b.example" in u else "")
    new = bw.redirect_request(req, None, 302, "Found", {}, "https://b.example/v.mp4")
    low = {k.lower(): v for k, v in new.header_items()}
    assert low.get("cookie") == "fresh=1"
    for name in ("authorization", "x-api-key", "x-weibo-token", "x-custom-auth"):
        assert name not in low, name
    assert low.get("user-agent") == "UA" and low.get("referer") == "https://a.example/p"
    # 跨端口同样剥离
    new_port = nmre._SafeRedirectHandler().redirect_request(
        urllib.request.Request("http://127.0.0.1:8001/a",
                               headers={"Cookie": "a=1", "X-Custom-Auth": "c"}),
        None, 302, "Found", {}, "http://127.0.0.1:8002/b")
    low_port = {k.lower() for k in new_port.header_items()}
    assert "cookie" not in low_port and "x-custom-auth" not in low_port


# ---------------- L1b：拒绝全零伪 MP4、截断 mdat 与预置旧文件 ----------------

def test_l1b_mp4_validation_rejects_zero_padding_and_truncated_mdat(tmp_path):
    valid = tmp_path / "valid.mp4"
    valid.write_bytes(MP4_BYTES)
    assert nmre.recorded_output_usable(str(valid)) is True
    assert nmre._mp4_top_level_types(str(valid)) == ["ftyp", "moov", "free", "mdat"]

    zero = tmp_path / "zero.mp4"
    zero.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 40000)
    assert nmre.recorded_output_usable(str(zero)) is False
    # 合法 moov + 全零 mdat 的真实样本也必须拒绝
    from media_fixtures import ZERO_MDAT_MP4
    zero2 = tmp_path / "zero_mdat.mp4"
    zero2.write_bytes(ZERO_MDAT_MP4)
    assert nmre.recorded_output_usable(str(zero2)) is False

    trunc = tmp_path / "trunc.mp4"
    trunc.write_bytes(
        _mp4_box(b"ftyp", b"mp42\x00\x00\x00\x00mp42isom")
        + _mp4_box(b"moov", b"\x00" * 16)
        + (100000).to_bytes(4, "big") + b"mdat" + b"\x00" * 40000)
    assert nmre._mp4_top_level_types(str(trunc)) == ["ftyp", "moov"]
    assert nmre.recorded_output_usable(str(trunc)) is False

    trunc_moov = tmp_path / "trunc_moov.mp4"
    trunc_moov.write_bytes(
        _mp4_box(b"ftyp", b"mp42\x00\x00\x00\x00mp42isom")
        + (99999).to_bytes(4, "big") + b"moov" + b"\x00" * 16
        + _mp4_box(b"mdat", b"\x00" * 40000))
    assert nmre._mp4_top_level_types(str(trunc_moov)) == ["ftyp"]
    assert nmre.recorded_output_usable(str(trunc_moov)) is False


def test_l1b_download_rejects_stale_files_but_accepts_new_or_grown(tmp_path, monkeypatch):
    save = tmp_path / "stale"
    save.mkdir()
    stale = save / "livesave.mp4"
    stale.write_bytes(MP4_BYTES)
    # 1) 预置同名完整旧文件 + 本次进程无输出：直播空闲超时不能误报成功
    ok, out, err = nmre.download(
        "https://cdn.example/live.m3u8", str(save), save_name="livesave", live=True,
        pre_args=["-c", "import time; time.sleep(30)"], idle_timeout=0.4, timeout_limit=10,
        nmre_path=sys.executable)
    assert ok is False and not out and "空闲超时" in err
    # 2) 点播正常退出但未写新文件：也不能返回旧文件
    ok_no, out_no, err_no = nmre.download(
        "https://cdn.example/vod.mp4", str(save), save_name="livesave", live=False,
        pre_args=["-c", "pass"], timeout_limit=10, nmre_path=sys.executable)
    assert ok_no is False and not out_no and "未找到输出文件" in err_no
    # 3) 同名旧文件被本次录制作大：接受新文件
    # E9：改用临时文件传递大 payload，避免 Windows 环境变量 32,767 字符上限。
    _pf = tmp_path / "payload.mp4"
    _pf.write_bytes(MP4_BYTES)
    monkeypatch.setenv("FAKE_PAYLOAD_FILE", str(_pf))
    stale.write_bytes(b"x" * 16)
    ok2, out2, err2 = nmre.download(
        "https://cdn.example/live.m3u8", str(save), save_name="livesave", live=True,
        pre_args=["-c", LIVE_SCRIPT], idle_timeout=0.5, timeout_limit=15,
        nmre_path=sys.executable)
    assert ok2 is True and out2 and os.path.isfile(out2), err2
    assert stale.read_bytes() == MP4_BYTES