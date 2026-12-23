# -*- coding: utf-8 -*-
"""v5.2.9 增强版修订3（enhanced3）E1-E9 全面回归测试。

覆盖本地审查报告全部九项：
  E1 NMRE 本地安全网关（跨主机变体/分片/密钥/MAP、302、多级跳转、DASH 改写）
  E2 hls_repair / dash_repair 跨主机目标逐 URI 裁剪请求头
  E3 dash_repair / site_extractors 旧 HTTP 客户端安全重定向
  E4 已知直链媒体扩展名跳过 M1 预探测，一次性签名 URL 只命中一次
  E5 text/plain 清单、UTF-8 BOM 清单、image/svg+xml 边界
  E6 HTTPS→HTTP 降级与跨端口凭据判断
  E7 py_mini_racer 非 ASCII 路径只从 ASCII 缓存导入
  E8 短小有效 MP4/TS/FLV、hls_repair/dash_repair 小成品、同名覆盖更小合法文件、伪结构探流
  E9 跨平台测试桩 / 大 payload 临时文件（由原 v529/v530/v531 用例覆盖）
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import app_core as core
import dash_repair
import hls_repair
import media_parser_bridge as mpb
import nmre_engine as nmre
import site_extractors
from safe_stream_gateway import SafeStreamGateway

HDRS = {
    "Cookie": "sid=SECRET",
    "Authorization": "Bearer TOK",
    "X-API-Key": "KEY",
    "X-Weibo-Token": "WB",
    "X-Custom-Auth": "CUSTOM",
    "Referer": "https://page.example/watch",
    "User-Agent": "VCGTestUA/1.0",
}
SENSITIVE = ("cookie", "authorization", "x-api-key", "x-weibo-token", "x-custom-auth")
SECRET_VALUES = ("SECRET", "Bearer TOK", "KEY", "WB", "CUSTOM")


# ---------------------------------------------------------------------------
# 通用辅助
# ---------------------------------------------------------------------------
def _box(tag, payload=b""):
    return (8 + len(payload)).to_bytes(4, "big") + tag + payload


def _mp4_bytes(total=40000):
    """真实 ffmpeg 生成的 MP4 固定资产构造（完整 moov 轨道表 + 真实码流 mdat）。"""
    from media_fixtures import build_valid_mp4
    return build_valid_mp4(total)


MP4_BYTES = _mp4_bytes(40000)
SMALL_MP4_BYTES = __import__("media_fixtures").VALID_MP4  # 10,467 字节真实短 MP4（<30KB）


def _ts_bytes(packets=64):
    """真实 ffmpeg 生成的 MPEG-TS 固定资产（不再构造零负载伪 TS）。"""
    from media_fixtures import VALID_TS, VALID_TS_LONG
    src = VALID_TS_LONG if int(packets) >= 136 else VALID_TS
    if int(packets) == 1:
        return src[:188]
    if int(packets) <= 4:
        return src[:4 * 188]
    return src


def _flv_bytes(total=7000):
    from media_fixtures import VALID_FLV
    return VALID_FLV


def _lower_headers(handler):
    return {str(k).lower(): str(v) for k, v in handler.headers.items()}


def _assert_safe_only(headers, where=""):
    for k in SENSITIVE:
        assert k not in headers, "%s 不应收到 %s: %r" % (where, k, headers)
    for val in SECRET_VALUES:
        assert all(val not in str(v) for v in headers.values()), "%s 泄露认证值 %r: %r" % (where, val, headers)


def _assert_full_headers(headers, where=""):
    assert headers.get("cookie") == "sid=SECRET", (where, headers)
    assert headers.get("authorization") == "Bearer TOK", (where, headers)
    assert headers.get("x-api-key") == "KEY", (where, headers)
    assert headers.get("x-weibo-token") == "WB", (where, headers)
    assert headers.get("x-custom-auth") == "CUSTOM", (where, headers)


def _assert_cookie_auth(headers, where=""):
    """hls_repair/dash_repair 的旧客户端只支持 Cookie/Authorization/Referer 等标准头，
    同源正例只断言这些敏感凭据保留（自定义 X-* 头本就不会传给它们）。"""
    assert headers.get("cookie") == "sid=SECRET", (where, headers)
    assert headers.get("authorization") == "Bearer TOK", (where, headers)


def _send(handler, code, body=b"", ctype="application/octet-stream", extra=None):
    if isinstance(body, str):
        body = body.encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(body)))
    for k, v in (extra or {}).items():
        handler.send_header(str(k), str(v))
    handler.end_headers()
    if body:
        handler.wfile.write(body)


def _redirect(handler, location, code=302):
    handler.send_response(code)
    handler.send_header("Location", location)
    handler.send_header("Content-Length", "0")
    handler.end_headers()


def _start_server(routes, events):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *a):
            pass

        def do_GET(self):
            path_only = urllib.parse.urlsplit(self.path).path
            hdrs = _lower_headers(self)
            rec = {"path": self.path, "path_only": path_only, "headers": hdrs}
            events.append(rec)
            fn = routes.get(path_only)
            if fn is None:
                fn = routes.get(self.path)
            if fn is None:
                _send(self, 404, b"not found", "text/plain")
                return
            try:
                fn(self, rec)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, t, "http://127.0.0.1:%d" % srv.server_address[1]


@contextmanager
def _servers(*route_lists):
    """启动多个本地 HTTP 服务，yield (events_list, base_urls)。"""
    events = [[] for _ in route_lists]
    started = []
    bases = []
    try:
        for routes, ev in zip(route_lists, events):
            srv, th, base = _start_server(routes, ev)
            started.append((srv, th))
            bases.append(base)
        yield events, bases
    finally:
        for srv, th in started:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
            try:
                th.join(timeout=2)
            except Exception:
                pass


_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _local_get(url):
    with _LOCAL_OPENER.open(url, timeout=10) as r:
        return r.read(), dict(r.headers.items())


def _events_for(events, path_only):
    return [e for e in events if e["path_only"] == path_only]


def _aes_encrypt(data, key, iv):
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except Exception:
        return None
    pad = 16 - (len(data) % 16)
    pt = data + bytes([pad]) * pad
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return enc.update(pt) + enc.finalize()


# ---------------------------------------------------------------------------
# E1：NMRE 本地安全网关
# ---------------------------------------------------------------------------
def test_e1_gateway_hls_redirect_dash_headers():
    key_b = b"0123456789abcdef"
    iv_b = b"abcdef0123456789"
    init_b = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    seg_b = b"\x00\x00\x00\x10moof" + b"\x00" * 8
    routes_a, routes_b, routes_c = {}, {}, {}
    a_cfg = {"base_b": "", "base_c": ""}

    routes_b["/variant.m3u8"] = lambda h, r: _send(
        h, 200,
        ('#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:2\n'
         '#EXT-X-KEY:METHOD=AES-128,URI="%s/key.bin",IV=0x%s\n'
         '#EXT-X-MAP:URI="init.mp4"\n#EXTINF:2.0,\nseg0.ts\n#EXT-X-ENDLIST\n'
         % (a_cfg["base_b"], iv_b.hex())).encode(),
        "application/vnd.apple.mpegurl")
    routes_b["/key.bin"] = lambda h, r: _send(h, 200, key_b, "application/octet-stream")
    routes_b["/init.mp4"] = lambda h, r: _send(h, 200, init_b, "video/mp4")
    routes_b["/seg0.ts"] = lambda h, r: _send(h, 200, b"\x47" + b"\x00" * 375, "video/mp2t")
    routes_b["/cdn/manifest.mpd"] = lambda h, r: _send(
        h, 200,
        ('<MPD type="static"><Period><AdaptationSet mimeType="video/mp4">'
         '<Representation id="v" bandwidth="1000"><BaseURL>video/</BaseURL>'
         '<SegmentTemplate initialization="init.mp4" media="seg-$Number$.m4s" '
         'startNumber="1" duration="1000" timescale="1000"/>'
         '</Representation></AdaptationSet></Period></MPD>'),
        "application/dash+xml")
    routes_b["/cdn/video/init.mp4"] = lambda h, r: _send(h, 200, init_b, "video/mp4")
    routes_b["/cdn/video/seg-1.m4s"] = lambda h, r: _send(h, 200, seg_b, "video/iso.segment")

    routes_c["/multi2"] = lambda h, r: _redirect(h, a_cfg["base_b"] + "/variant.m3u8")

    routes_a["/master.m3u8"] = lambda h, r: _send(
        h, 200,
        ('#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1280000\n%s/variant.m3u8\n'
         % a_cfg["base_b"]).encode(),
        "application/vnd.apple.mpegurl")
    routes_a["/redir.m3u8"] = lambda h, r: _redirect(h, a_cfg["base_b"] + "/variant.m3u8")
    routes_a["/multi1"] = lambda h, r: _redirect(h, a_cfg["base_c"] + "/multi2")
    routes_a["/start_dash"] = lambda h, r: _redirect(h, a_cfg["base_b"] + "/cdn/manifest.mpd")

    with _servers(routes_a, routes_b, routes_c) as (evs, bases):
        base_a, base_b, base_c = bases
        a_cfg["base_b"], a_cfg["base_c"] = base_b, base_c
        ev_a, ev_b, ev_c = evs

        # 1) 主清单写死跨主机变体；变体内密钥/MAP/分片全部经网关
        gw = SafeStreamGateway(base_a + "/master.m3u8", headers=HDRS)
        local = gw.start()
        try:
            raw_master, _ = _local_get(local)
            master = raw_master.decode("utf-8")
            var_url = [ln.strip() for ln in master.splitlines() if ln.strip() and not ln.startswith("#")][0]
            assert var_url.startswith("http://127.0.0.1:"), var_url
            raw_var, _ = _local_get(var_url)
            variant = raw_var.decode("utf-8")
            key_url = [ln for ln in variant.splitlines() if "URI=" in ln][0].split('URI="', 1)[1].split('"', 1)[0]
            map_url = [ln for ln in variant.splitlines() if "EXT-X-MAP" in ln][0].split('URI="', 1)[1].split('"', 1)[0]
            seg_url = [ln.strip() for ln in variant.splitlines() if ln.strip() and not ln.startswith("#")][0]
            for u in (key_url, map_url, seg_url):
                assert u.startswith("http://127.0.0.1:"), u
                _local_get(u)
        finally:
            gw.stop()
        assert _events_for(ev_a, "/master.m3u8"), "主清单未被请求"
        _assert_full_headers(_events_for(ev_a, "/master.m3u8")[0]["headers"], "A /master.m3u8")
        for p in ("/variant.m3u8", "/key.bin", "/init.mp4", "/seg0.ts"):
            es = _events_for(ev_b, p)
            assert es, "B 未收到 %s" % p
            for e in es:
                _assert_safe_only(e["headers"], "B " + p)

        # 2) 302 跨主机跳转：A 收到完整头，B 及 B 的分片/密钥仅安全头
        ev_a.clear(); ev_b.clear()
        gw2 = SafeStreamGateway(base_a + "/redir.m3u8", headers=HDRS)
        local2 = gw2.start()
        try:
            raw_var, _ = _local_get(local2)
            assert "#EXTM3U" in raw_var.decode("utf-8")
        finally:
            gw2.stop()
        _assert_full_headers(_events_for(ev_a, "/redir.m3u8")[0]["headers"], "A /redir.m3u8")
        for p in ("/variant.m3u8",):
            _assert_safe_only(_events_for(ev_b, p)[0]["headers"], "B redirect " + p)

        # 3) 多级跳转 A -> C -> B：中间跳转目标 C 与最终 B 都只拿安全头
        ev_a.clear(); ev_b.clear(); ev_c.clear()
        gw3 = SafeStreamGateway(base_a + "/multi1", headers=HDRS)
        local3 = gw3.start()
        try:
            raw_var, _ = _local_get(local3)
            assert "#EXTM3U" in raw_var.decode("utf-8")
        finally:
            gw3.stop()
        _assert_full_headers(_events_for(ev_a, "/multi1")[0]["headers"], "A /multi1")
        assert _events_for(ev_c, "/multi2"), "C 未被请求"
        _assert_safe_only(_events_for(ev_c, "/multi2")[0]["headers"], "C /multi2")
        _assert_safe_only(_events_for(ev_b, "/variant.m3u8")[0]["headers"], "B multilevel")

        # 4) DASH：入口 302 后 BaseURL/SegmentTemplate 的相对地址必须落到最终清单所在路径
        ev_a.clear(); ev_b.clear()
        gw4 = SafeStreamGateway(base_a + "/start_dash", headers=HDRS)
        local4 = gw4.start()
        try:
            raw_mpd, _ = _local_get(local4)
            mpd_text = raw_mpd.decode("utf-8")
            root = ET.fromstring(mpd_text)
            tops = [e.text for e in root if e.tag.endswith("BaseURL")]
            assert tops, "网关未注入顶层 BaseURL: " + mpd_text
            rep = next(e for e in root.iter() if e.tag.endswith("Representation"))
            rep_base = next(e.text for e in rep if e.tag.endswith("BaseURL"))
            segt = next(e for e in rep.iter() if e.tag.endswith("SegmentTemplate"))
            base1 = urllib.parse.urljoin(local4, tops[0])
            base2 = urllib.parse.urljoin(base1, rep_base)
            init_url = urllib.parse.urljoin(base2, segt.attrib["initialization"])
            seg_url = urllib.parse.urljoin(base2, segt.attrib["media"].replace("$Number$", "1"))
            assert _local_get(init_url)[0] == init_b
            assert _local_get(seg_url)[0] == seg_b
        finally:
            gw4.stop()
        _assert_full_headers(_events_for(ev_a, "/start_dash")[0]["headers"], "A /start_dash")
        _assert_safe_only(_events_for(ev_b, "/cdn/manifest.mpd")[0]["headers"], "B /cdn/manifest.mpd")
        _assert_safe_only(_events_for(ev_b, "/cdn/video/init.mp4")[0]["headers"], "B dash init")
        _assert_safe_only(_events_for(ev_b, "/cdn/video/seg-1.m4s")[0]["headers"], "B dash segment")


_FAKE_NMRE_GATEWAY = r'''
import json, os, sys, urllib.request
args = sys.argv[1:]
url = args[0]
def _val(flag, default=""):
    return args[args.index(flag) + 1] if flag in args else default
save_dir = _val("--save-dir")
name = _val("--save-name", "out")
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
def _get(u):
    req = urllib.request.Request(u, headers={"User-Agent": "FakeNMRE/1.0"})
    with opener.open(req, timeout=10) as r:
        return r.read()
raw = _get(url).decode("utf-8", "replace")
lines = [ln.strip() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")]
second = ""
if lines and lines[0].lower().startswith("http"):
    second = _get(lines[0]).decode("utf-8", "replace")
os.makedirs(save_dir, exist_ok=True)
payload = (b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 128)
with open(os.path.join(save_dir, name + ".mp4"), "wb") as f:
    f.write(payload)
outp = os.environ.get("FAKE_NMRE_OUT", "")
if outp:
    with open(outp, "w", encoding="utf-8") as f:
        json.dump({"args": args, "second": second}, f)
'''


def test_e1_nmre_download_uses_gateway_without_sensitive_args(tmp_path, monkeypatch):
    routes_a, routes_b = {}, {}
    cfg = {"base_b": ""}
    routes_b["/variant.m3u8"] = lambda h, r: _send(
        h, 200,
        ('#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n'
         '#EXTINF:2.0,\n%s/seg0.ts\n#EXT-X-ENDLIST\n' % cfg["base_b"]).encode(),
        "application/vnd.apple.mpegurl")
    routes_b["/seg0.ts"] = lambda h, r: _send(h, 200, b"\x47" + b"\x00" * 375, "video/mp2t")
    routes_a["/master.m3u8"] = lambda h, r: _send(
        h, 200,
        ('#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=900000\n%s/variant.m3u8\n'
         % cfg["base_b"]).encode(),
        "application/vnd.apple.mpegurl")
    with _servers(routes_a, routes_b) as (evs, bases):
        base_a, base_b = bases
        cfg["base_b"] = base_b
        ev_a, ev_b = evs
        outp = tmp_path / "fake_nmre.json"
        monkeypatch.setenv("FAKE_NMRE_OUT", str(outp))
        save = tmp_path / "save"
        ok, fp, err = nmre.download(
            base_a + "/master.m3u8", str(save), save_name="gwtest", headers=HDRS,
            live=False, nmre_path=sys.executable, pre_args=["-c", _FAKE_NMRE_GATEWAY],
            timeout_limit=20, ffmpeg_path="")
        assert ok is True and fp and os.path.isfile(fp), err
        data = json.loads(outp.read_text(encoding="utf-8"))
        joined = " ".join(data["args"])
        for secret in ("SECRET", "Bearer TOK", "X-API-Key", "X-Weibo-Token", "X-Custom-Auth", "Cookie"):
            assert secret not in joined, "敏感头被传给外部 NMRE: %s / %s" % (secret, data["args"])
        # 传给 NMRE 的入口必须是本地网关地址，不能是上游真实地址
        assert data["args"][0].startswith("http://127.0.0.1:"), data["args"][0]
        assert base_a not in data["args"][0] and base_b not in data["args"][0]
        _assert_full_headers(_events_for(ev_a, "/master.m3u8")[0]["headers"], "A master")
        _assert_safe_only(_events_for(ev_b, "/variant.m3u8")[0]["headers"], "B variant via NMRE")


# ---------------------------------------------------------------------------
# E2：hls_repair / dash_repair 跨主机逐 URI 裁剪
# ---------------------------------------------------------------------------
def test_e2_hls_repair_strips_cross_host_variant_key_map_and_segment(tmp_path):
    key = b"0123456789abcdef"
    iv = b"abcdef0123456789"
    plain = _ts_bytes(4)
    enc = _aes_encrypt(plain, key, iv)
    if enc is None:
        pytest.skip("cryptography 不可用")
    from media_fixtures import FMP4_INIT, FMP4_SEG
    init_mp4 = FMP4_INIT
    frag = FMP4_SEG
    routes_a, routes_b = {}, {}
    cfg = {"base_b": ""}
    routes_b["/variant.m3u8"] = lambda h, r: _send(
        h, 200,
        ('#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:2\n'
         '#EXT-X-KEY:METHOD=AES-128,URI="%s/key.bin",IV=0x%s\n'
         '#EXTINF:2.0,\n%s/seg0.ts\n#EXT-X-ENDLIST\n'
         % (cfg["base_b"], iv.hex(), cfg["base_b"])).encode(),
        "application/vnd.apple.mpegurl")
    routes_b["/key.bin"] = lambda h, r: _send(h, 200, key, "application/octet-stream")
    routes_b["/seg0.ts"] = lambda h, r: _send(h, 200, enc, "video/mp2t")
    routes_b["/variant_map.m3u8"] = lambda h, r: _send(
        h, 200,
        ('#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:2\n'
         '#EXT-X-MAP:URI="%s/init.mp4"\n#EXTINF:1.0,\n%s/frag.m4s\n#EXT-X-ENDLIST\n'
         % (cfg["base_b"], cfg["base_b"])).encode(),
        "application/vnd.apple.mpegurl")
    routes_b["/init.mp4"] = lambda h, r: _send(h, 200, init_mp4, "video/mp4")
    routes_b["/frag.m4s"] = lambda h, r: _send(h, 200, frag, "video/iso.segment")
    routes_a["/master.m3u8"] = lambda h, r: _send(
        h, 200,
        ('#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000000\n%s/variant.m3u8\n'
         % cfg["base_b"]).encode(),
        "application/vnd.apple.mpegurl")
    routes_a["/master_map.m3u8"] = lambda h, r: _send(
        h, 200,
        ('#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000000\n%s/variant_map.m3u8\n'
         % cfg["base_b"]).encode(),
        "application/vnd.apple.mpegurl")
    # 同源正例：同源 key/分片应继续收到完整凭据
    routes_a["/same.m3u8"] = lambda h, r: _send(
        h, 200,
        ('#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:2\n'
         '#EXT-X-KEY:METHOD=AES-128,URI="%s/same_key.bin",IV=0x%s\n'
         '#EXTINF:2.0,\n%s/same_seg.ts\n#EXT-X-ENDLIST\n'
         % (cfg["base_a"], iv.hex(), cfg["base_a"])).encode(),
        "application/vnd.apple.mpegurl")
    routes_a["/same_key.bin"] = lambda h, r: _send(h, 200, key, "application/octet-stream")
    routes_a["/same_seg.ts"] = lambda h, r: _send(h, 200, enc, "video/mp2t")

    with _servers(routes_a, routes_b) as (evs, bases):
        base_a, base_b = bases
        cfg["base_b"], cfg["base_a"] = base_b, base_a
        ev_a, ev_b = evs

        out_ts = tmp_path / "cross.ts"
        out, err = hls_repair.repair_hls_to_file(
            base_a + "/master.m3u8", str(tmp_path / "cross.mp4"), dest_ts=str(out_ts),
            headers=HDRS, ffmpeg_path="", work_dir=str(tmp_path))
        assert err == "" and out == str(out_ts) and os.path.isfile(str(out_ts)), err
        _assert_cookie_auth(_events_for(ev_a, "/master.m3u8")[0]["headers"], "hls A master")
        for p in ("/variant.m3u8", "/key.bin", "/seg0.ts"):
            es = _events_for(ev_b, p)
            assert es, "B 未收到 %s" % p
            _assert_safe_only(es[0]["headers"], "hls B " + p)

        # EXT-X-MAP 跨主机
        ev_b.clear()
        out2, err2 = hls_repair.repair_hls_to_file(
            base_a + "/master_map.m3u8", str(tmp_path / "map.mp4"),
            headers=HDRS, ffmpeg_path="", work_dir=str(tmp_path))
        assert err2 == "" and out2 and os.path.isfile(out2), err2
        _assert_safe_only(_events_for(ev_b, "/init.mp4")[0]["headers"], "hls B map init")
        _assert_safe_only(_events_for(ev_b, "/frag.m4s")[0]["headers"], "hls B map fragment")

        # 同源正例
        ev_a.clear()
        out3, err3 = hls_repair.repair_hls_to_file(
            base_a + "/same.m3u8", str(tmp_path / "same.mp4"),
            dest_ts=str(tmp_path / "same.ts"), headers=HDRS, ffmpeg_path="", work_dir=str(tmp_path))
        assert err3 == "" and out3, err3
        _assert_cookie_auth(_events_for(ev_a, "/same.m3u8")[0]["headers"], "hls same master")
        _assert_cookie_auth(_events_for(ev_a, "/same_key.bin")[0]["headers"], "hls same key")
        _assert_cookie_auth(_events_for(ev_a, "/same_seg.ts")[0]["headers"], "hls same segment")


def test_e2_e3_dash_repair_strips_headers_on_cross_host_segments_and_redirects(tmp_path):
    routes_a, routes_b = {}, {}
    cfg = {"base_b": ""}
    routes_a["/m.mpd"] = lambda h, r: _send(
        h, 200,
        ('<MPD type="static"><Period><AdaptationSet mimeType="video/mp4">'
         '<Representation id="v" bandwidth="1000"><BaseURL>%s/video.mp4</BaseURL>'
         '</Representation></AdaptationSet></Period></MPD>' % cfg["base_b"]),
        "application/dash+xml")
    routes_a["/start"] = lambda h, r: _redirect(h, cfg["base_b"] + "/final")
    routes_b["/final"] = lambda h, r: _send(h, 200, b"ok", "text/plain")
    routes_b["/video.mp4"] = lambda h, r: _send(h, 200, MP4_BYTES, "video/mp4")

    with _servers(routes_a, routes_b) as (evs, bases):
        base_a, base_b = bases
        cfg["base_b"] = base_b
        ev_a, ev_b = evs

        # dash_repair._http_get 跨端口 302
        data = dash_repair._http_get(base_a + "/start", HDRS, "", 5.0)
        assert data == b"ok"
        _assert_cookie_auth(_events_for(ev_a, "/start")[0]["headers"], "dash_repair redirect src")
        _assert_safe_only(_events_for(ev_b, "/final")[0]["headers"], "dash_repair redirect dst")

        # dash_repair 跨主机分片（MPD 写死 B 的绝对 BaseURL）
        out = tmp_path / "dash.mp4"
        outp, err = dash_repair.repair_dash_to_file(
            base_a + "/m.mpd", str(out), headers=HDRS, ffmpeg_path="", work_dir=str(tmp_path))
        assert err == "" and outp == str(out) and os.path.isfile(str(out)), err
        _assert_cookie_auth(_events_for(ev_a, "/m.mpd")[0]["headers"], "dash A manifest")
        _assert_safe_only(_events_for(ev_b, "/video.mp4")[0]["headers"], "dash B segment")

        # site_extractors._Http 跨端口 302
        ev_a.clear(); ev_b.clear()
        http = site_extractors._Http(headers=HDRS, cookie="sid=EXTRA")
        st, _fu, _hd, body = http.get_bytes(base_a + "/start")
        assert st == 200 and body == b"ok"
        src_hdrs = _events_for(ev_a, "/start")[0]["headers"]
        assert src_hdrs.get("cookie") in ("sid=SECRET", "sid=EXTRA"), src_hdrs
        assert src_hdrs.get("authorization") == "Bearer TOK", src_hdrs
        _assert_safe_only(_events_for(ev_b, "/final")[0]["headers"], "site _Http redirect dst")


# ---------------------------------------------------------------------------
# E4：M1 扩展名门控与一次性签名 URL
# ---------------------------------------------------------------------------
def test_e4_direct_media_paths_skip_probe_and_onetime_token_used_once(tmp_path):
    for u in ("https://cdn.example/live/clip.mp4", "https://cdn.example/v/clip.mp4",
              "https://cdn.example/play/clip.mp4", "https://cdn.example/stream/clip.mp4"):
        assert nmre._url_looks_manifest_path(u) is False, u
    assert nmre._url_looks_manifest_path("https://cdn.example/live/clip.mp4?format=m3u8") is True
    assert nmre._url_looks_manifest_path("https://cdn.example/hls/abc") is True

    hits = {"n": 0}
    routes = {}

    def one(h, rec):
        hits["n"] += 1
        if hits["n"] > 1:
            _send(h, 403, b"token used", "text/plain")
            return
        _send(h, 200, MP4_BYTES, "video/mp4")

    routes["/live/clip.mp4"] = one
    with _servers(routes) as (evs, bases):
        base = bases[0]
        url = base + "/live/clip.mp4?token=once"
        # 直接调用 probe_media_kind 也不应发出 Range 探测
        assert nmre.probe_media_kind(url, timeout=0.2) == ""
        assert hits["n"] == 0
        ok, fp, err = mpb.download_media_item(
            url, str(tmp_path), "once", kind="video", is_stream=False, nmre_path="", ffmpeg_path="")
        assert ok is True and fp and os.path.isfile(fp), err
        assert hits["n"] == 1, "一次性签名 URL 被探测/重试消耗了 %d 次" % hits["n"]
        assert os.path.getsize(fp) == len(MP4_BYTES)


# ---------------------------------------------------------------------------
# E5：text/plain、UTF-8 BOM、image/svg+xml 边界
# ---------------------------------------------------------------------------
def test_e5_text_plain_bom_playlist_and_svg_image_boundaries(tmp_path, monkeypatch):
    routes = {
        "/plain": lambda h, r: _send(
            h, 200, "#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:1.0,\nseg.ts\n#EXT-X-ENDLIST\n", "text/plain"),
        "/bom": lambda h, r: _send(
            h, 200, b"\xef\xbb\xbf#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:1.0,\nseg.ts\n#EXT-X-ENDLIST\n",
            "application/octet-stream"),
        "/textonly": lambda h, r: _send(h, 200, b"plain text error", "text/plain"),
        "/svg": lambda h, r: _send(
            h, 200, b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"></svg>', "image/svg+xml"),
        "/img_playlist": lambda h, r: _send(
            h, 200, b"#EXTM3U\n#EXT-X-VERSION:3\n", "application/octet-stream"),
    }
    calls = []

    def fake_download(url, save_dir, save_name="", **kw):
        calls.append((url, save_name, kw))
        os.makedirs(save_dir, exist_ok=True)
        fp = os.path.join(save_dir, save_name + ".nmre.mp4")
        with open(fp, "wb") as f:
            f.write(MP4_BYTES)
        return True, fp, ""

    monkeypatch.setattr(nmre, "download", fake_download)
    with _servers(routes) as (evs, bases):
        base = bases[0]
        for path in ("/plain", "/bom"):
            calls.clear()
            out_dir = tmp_path / ("out_" + path.strip("/"))
            ok, fp, err = mpb.download_media_item(
                base + path, str(out_dir), "x", kind="video", is_stream=False,
                nmre_path="dummy-nmre", ffmpeg_path="dummy-ffmpeg")
            assert ok is True and fp.endswith(".nmre.mp4"), (path, err)
            assert len(calls) == 1
            # 不应把 BOM/#EXTM3U 当成视频落盘
            assert not os.path.exists(os.path.join(str(out_dir), "x.mp4"))
        # text/plain 非清单仍按文本拒绝
        ok, fp, err = mpb.download_media_item(
            base + "/textonly", str(tmp_path / "text"), "t", kind="video", is_stream=False)
        assert ok is False and fp == "" and "网页/JSON/文本" in err
        # image/svg+xml 与伪装成清单的图片都不得转交 NMRE
        calls.clear()
        for path in ("/svg", "/img_playlist"):
            out_dir = tmp_path / ("img_" + path.strip("/"))
            ok, fp, err = mpb.download_media_item(
                base + path, str(out_dir), "pic", kind="image", is_stream=True,
                nmre_path="dummy-nmre", ffmpeg_path="dummy-ffmpeg")
            assert ok is False and fp == "", (path, ok, err)
            assert calls == [], "图片条目不应触发 NMRE 兜底: %r" % (calls,)
            assert not os.path.exists(os.path.join(str(out_dir), "pic.jpg"))
            assert not os.path.exists(os.path.join(str(out_dir), "pic.svg"))


# ---------------------------------------------------------------------------
# E6：同站可信凭据判断（scheme/port）
# ---------------------------------------------------------------------------
def test_e6_media_credentials_require_same_scheme_and_port():
    page = "https://www.example.com/watch"
    headers = dict(HDRS)
    same = core._headers_for_media_target("https://www.example.com/v.mp4", page, headers)
    assert same.get("Cookie") == "sid=SECRET" and same.get("X-Custom-Auth") == "CUSTOM"
    for media in (
        "http://video.example.com/v.mp4",       # HTTPS 页面 -> HTTP 降级
        "http://www.example.com/v.mp4",         # 同主机 HTTP 降级
        "https://www.example.com:8443/v.mp4",   # 同主机不同端口
        "https://cdn.other-example.net/v.mp4",  # 跨站 CDN
    ):
        out = core._headers_for_media_target(media, page, headers)
        for k in ("Cookie", "Authorization", "X-API-Key", "X-Weibo-Token", "X-Custom-Auth"):
            assert k not in out, (media, k, out)
        assert core._media_url_trusted_for_credentials(media, page) is False, media
    assert core._media_url_trusted_for_credentials(
        "https://www.example.com/v.mp4", page) is True


# ---------------------------------------------------------------------------
# E7：py_mini_racer 非 ASCII 路径 staging
# ---------------------------------------------------------------------------
def test_e7_js_runtime_stages_non_ascii_package_to_ascii_cache(tmp_path, monkeypatch):
    import media_parsers.js_runtime as jr

    site = tmp_path / "中文目录" / "site-packages"
    pkg = site / "py_mini_racer"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("from ._mini_racer import MiniRacer\n", encoding="utf-8")
    (pkg / "_mini_racer.py").write_text(
        "class MiniRacer:\n    def __init__(self):\n        self.loaded = True\n", encoding="utf-8")
    ascii_cache = tmp_path / "ascii_cache"
    ascii_cache.mkdir()
    if not str(ascii_cache).isascii():
        pytest.skip("测试临时目录本身不是 ASCII 路径，无法验证 ASCII 缓存")

    saved_modules = {k: sys.modules.get(k) for k in list(sys.modules) if k == "py_mini_racer" or k.startswith("py_mini_racer.")}
    for k in list(saved_modules):
        sys.modules.pop(k, None)
    try:
        monkeypatch.setattr(jr, "_MINI_RACER_CLS", None)
        monkeypatch.setattr(jr, "_LOAD_ATTEMPTED", False)
        monkeypatch.setattr(jr, "_find_mini_racer_package_dir", lambda: str(pkg))
        monkeypatch.setattr(jr, "_ascii_cache_root", lambda: str(ascii_cache))
        cls = jr.load_mini_racer()
        assert cls is not None
        inst = cls()
        assert getattr(inst, "loaded", False) is True
        mod_file = str(getattr(sys.modules.get("py_mini_racer"), "__file__", ""))
        assert mod_file and str(mod_file).isascii(), mod_file
        assert os.path.abspath(mod_file).startswith(os.path.abspath(str(ascii_cache))), mod_file
        # 缓存目录存在且含快照/DLL 拷贝能力（同一目录下次复用）
        entries = [d for d in os.listdir(str(ascii_cache)) if d.startswith("vcg_mini_racer_")]
        assert entries
    finally:
        for k in [k for k in list(sys.modules) if k == "py_mini_racer" or k.startswith("py_mini_racer.")]:
            sys.modules.pop(k, None)
        for k, v in saved_modules.items():
            if v is not None:
                sys.modules[k] = v


def test_e7_js_runtime_never_direct_imports_when_staging_fails(tmp_path, monkeypatch):
    import media_parsers.js_runtime as jr

    site = tmp_path / "中文目录2" / "site-packages"
    pkg = site / "py_mini_racer"
    pkg.mkdir(parents=True)
    marker = tmp_path / "direct_imported.txt"
    (pkg / "__init__.py").write_text(
        "open(%r, 'w').write('direct')\nfrom ._mini_racer import MiniRacer\n" % str(marker), encoding="utf-8")
    (pkg / "_mini_racer.py").write_text("class MiniRacer:\n    pass\n", encoding="utf-8")
    saved_modules = {k: sys.modules.get(k) for k in list(sys.modules) if k == "py_mini_racer" or k.startswith("py_mini_racer.")}
    saved_path = list(sys.path)
    for k in list(saved_modules):
        sys.modules.pop(k, None)
    try:
        monkeypatch.syspath_prepend(str(site))
        monkeypatch.setattr(jr, "_MINI_RACER_CLS", None)
        monkeypatch.setattr(jr, "_LOAD_ATTEMPTED", False)
        monkeypatch.setattr(jr, "_find_mini_racer_package_dir", lambda: str(pkg))
        def _boom(*a, **k):
            raise RuntimeError("no ascii temp")
        monkeypatch.setattr(jr, "_stage_mini_racer_package", _boom)
        assert jr.load_mini_racer() is None
        assert not marker.exists(), "staging 失败后不应回退直接导入非 ASCII 路径的 py_mini_racer"
    finally:
        sys.path[:] = saved_path
        for k in [k for k in list(sys.modules) if k == "py_mini_racer" or k.startswith("py_mini_racer.")]:
            sys.modules.pop(k, None)
        for k, v in saved_modules.items():
            if v is not None:
                sys.modules[k] = v


# ---------------------------------------------------------------------------
# E8：短小成品、伪结构、hls_repair/dash_repair、同名覆盖
# ---------------------------------------------------------------------------
def test_e8_recorded_output_usable_short_valid_and_truncated(tmp_path):
    from media_fixtures import VALID_MP4, VALID_TS, VALID_FLV, ZERO_MDAT_MP4, CORRUPT_MDAT_MP4
    ff = shutil.which("ffmpeg") or ""
    small_mp4 = tmp_path / "small.mp4"
    small_mp4.write_bytes(VALID_MP4)
    assert os.path.getsize(small_mp4) == len(VALID_MP4) < 30 * 1024
    assert nmre.recorded_output_usable(str(small_mp4)) is True
    if ff:
        assert nmre.recorded_output_usable(str(small_mp4), ffmpeg_path=ff) is True

    ts12 = tmp_path / "small.ts"
    ts12.write_bytes(VALID_TS)
    assert os.path.getsize(ts12) == len(VALID_TS)
    assert nmre.recorded_output_usable(str(ts12)) is True
    ts1 = tmp_path / "tiny.ts"
    ts1.write_bytes(_ts_bytes(1))
    assert nmre.recorded_output_usable(str(ts1)) is False

    flv7 = tmp_path / "small.flv"
    flv7.write_bytes(VALID_FLV)
    assert os.path.getsize(flv7) == len(VALID_FLV)
    assert nmre.recorded_output_usable(str(flv7)) is True
    flv_bad = tmp_path / "bad.flv"
    flv_bad.write_bytes(b"FLV\x01" + b"\x00" * 7000)
    assert nmre.recorded_output_usable(str(flv_bad)) is False

    trunc = tmp_path / "trunc.mp4"
    trunc.write_bytes(VALID_MP4[:len(VALID_MP4) // 2])
    assert nmre.recorded_output_usable(str(trunc)) is False

    # 合法 moov + 全零 mdat：即使没有 ffmpeg 也必须由结构校验拒绝
    zero = tmp_path / "zero_mdat.mp4"
    zero.write_bytes(ZERO_MDAT_MP4)
    assert nmre.recorded_output_usable(str(zero)) is False
    if ff:
        assert nmre.recorded_output_usable(str(zero), ffmpeg_path=ff) is False

    # 合法 moov + mdat 中段损坏：有 ffmpeg 时必须通过真实解码/stderr 检查拒绝
    corrupt = tmp_path / "corrupt_mdat.mp4"
    corrupt.write_bytes(CORRUPT_MDAT_MP4)
    if ff:
        assert nmre.recorded_output_usable(str(corrupt), ffmpeg_path=ff) is False

    # 仅容器头无有效载荷的伪结构（32B 伪 fMP4 / 376B 伪 TS）必须拒绝
    fake_fmp4 = tmp_path / "fake32.mp4"
    fake_fmp4.write_bytes(b"\x00\x00\x00\x10ftypisom" + b"\x00" * 8)
    assert nmre.recorded_output_usable(str(fake_fmp4)) is False
    fake_ts = tmp_path / "fake376.ts"
    fb = bytearray(376)
    fb[0] = 0x47
    fb[188] = 0x47
    fake_ts.write_bytes(bytes(fb))
    assert nmre.recorded_output_usable(str(fake_ts)) is False


def test_e8_real_short_mp4_with_ffmpeg_probe(tmp_path):
    ff = shutil.which("ffmpeg") or ""
    if not ff:
        pytest.skip("环境无 ffmpeg，跳过真实短小 MP4 探流验证")
    out = tmp_path / "short_real.mp4"
    r = subprocess.run(
        [ff, "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.4",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
    if r.returncode != 0 or not out.is_file():
        pytest.skip("ffmpeg 无法生成测试样本: " + (r.stderr or b"").decode("utf-8", "replace")[:120])
    assert out.stat().st_size < 30 * 1024
    assert nmre.recorded_output_usable(str(out), ffmpeg_path=ff) is True
    assert nmre.recorded_output_usable(str(out)) is True


def test_e8_hls_repair_accepts_25600_byte_valid_ts_and_dash_small_mp4(tmp_path):
    from media_fixtures import VALID_TS
    ts_body = VALID_TS  # 真实 ffmpeg TS，21,244 字节（<30KB，旧固定门槛会误拒）
    assert len(ts_body) < 30 * 1024
    routes = {
        "/short.m3u8": lambda h, r: _send(
            h, 200,
            b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\nshort.ts\n#EXT-X-ENDLIST\n",
            "application/vnd.apple.mpegurl"),
        "/short.ts": lambda h, r: _send(h, 200, ts_body, "video/mp2t"),
        "/m.mpd": lambda h, r: _send(
            h, 200,
            ('<MPD type="static"><Period><AdaptationSet mimeType="video/mp4">'
             '<Representation id="v" bandwidth="1000"><BaseURL>video.mp4</BaseURL>'
             '</Representation></AdaptationSet></Period></MPD>'),
            "application/dash+xml"),
        "/video.mp4": lambda h, r: _send(h, 200, SMALL_MP4_BYTES, "video/mp4"),
    }
    with _servers(routes) as (evs, bases):
        base = bases[0]
        out_ts = tmp_path / "out.ts"
        out, err = hls_repair.repair_hls_to_file(
            base + "/short.m3u8", str(tmp_path / "out.mp4"), dest_ts=str(out_ts),
            ffmpeg_path="", work_dir=str(tmp_path))
        assert err == "" and out == str(out_ts) and os.path.getsize(str(out_ts)) == len(ts_body), err

        out_dash = tmp_path / "small_dash.mp4"
        outp, derr = dash_repair.repair_dash_to_file(
            base + "/m.mpd", str(out_dash), ffmpeg_path="", work_dir=str(tmp_path))
        assert derr == "" and outp == str(out_dash) and os.path.getsize(str(out_dash)) == len(SMALL_MP4_BYTES), derr


def test_e8_nmre_same_name_overwrite_with_smaller_valid_mp4_is_accepted(tmp_path):
    save = tmp_path / "save"
    save.mkdir()
    old = save / "livesave.mp4"
    old.write_bytes(b"0" * 100000)
    payload = tmp_path / "new_payload.bin"
    new_bytes = _mp4_bytes(40000)
    payload.write_bytes(new_bytes)
    code = (
        "import os, sys\n"
        "a = sys.argv\n"
        "sd = a[a.index('--save-dir') + 1]\n"
        "nm = a[a.index('--save-name') + 1]\n"
        "data = open(%r, 'rb').read()\n"
        "with open(os.path.join(sd, nm + '.mp4'), 'wb') as f:\n"
        "    f.write(data)\n"
    ) % str(payload)
    ok, fp, err = nmre.download(
        "https://cdn.example/vod.m3u8", str(save), save_name="livesave", live=False,
        pre_args=["-c", code], timeout_limit=15, nmre_path=sys.executable, ffmpeg_path="")
    assert ok is True and fp and os.path.isfile(fp), err
    assert os.path.getsize(fp) == len(new_bytes) == 40000
    assert os.path.getsize(fp) < 100000
