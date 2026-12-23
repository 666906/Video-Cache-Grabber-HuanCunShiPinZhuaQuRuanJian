# -*- coding: utf-8 -*-
"""v5.2.9-enhanced4 回归：E8 真实成品校验 / E1 CookieJar + 网关边界 / E5 慢速嗅探 / E4 单请求复用。

所有有效媒体均来自 tests/fixtures/media（真实 ffmpeg 生成），负样本包括：
- 合法 moov + 全零 mdat；
- 合法 moov + 中段损坏 mdat；
- 32 字节/24 字节伪 fMP4、376 字节伪 TS；
- 含空壳盒子的伪 MP4。
"""
from __future__ import annotations

import hashlib
import json
import os
import select
import shutil
import socket
import struct
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import media_fixtures as mf
from media_fixtures import VALID_MP4, VALID_TS, CORRUPT_MDAT_MP4, ZERO_MDAT_MP4, build_valid_mp4


def ffmpeg_or_empty():
    return shutil.which("ffmpeg") or ""

import media_validation as mv
import nmre_engine as nmre
import media_parser_bridge as mpb
import hls_repair
import dash_repair
import safe_stream_gateway as sgw
from media_parsers import js_runtime


# ---------------------------------------------------------------- HTTP helpers

def _send(h, body=b"", content_type="application/octet-stream", status=200, headers=None):
    if isinstance(body, str):
        body = body.encode("utf-8")
    h.send_response(status)
    h.send_header("Content-Type", content_type)
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Connection", "close")
    for k, v in (headers or []):
        h.send_header(k, v)
    h.end_headers()
    if h.command != "HEAD" and body:
        h.wfile.write(body)


def _send_chunked_slow(h, chunks, content_type, delay=0.06):
    h.send_response(200)
    h.send_header("Content-Type", content_type)
    h.send_header("Transfer-Encoding", "chunked")
    h.send_header("Connection", "close")
    h.end_headers()
    for ch in chunks:
        h.wfile.write(("%x\r\n" % len(ch)).encode("ascii") + ch + b"\r\n")
        h.wfile.flush()
        time.sleep(delay)
    h.wfile.write(b"0\r\n\r\n")
    h.wfile.flush()


class _Server:
    def __init__(self, route, host="127.0.0.1", public_host=None):
        self.events = []
        self._route = route
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _handle(self):
                outer.events.append({
                    "method": self.command,
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                })
                try:
                    outer._route(self, self.command)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_GET(self):
                self._handle()

            def do_HEAD(self):
                self._handle()

        self.httpd = ThreadingHTTPServer((host, 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.host = public_host or host
        self.base = "http://%s:%d" % (self.host, self.port)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        try:
            self.httpd.shutdown()
        finally:
            self.httpd.server_close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
        return False


_MANIFEST_BODY = (
    "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n"
    "#EXTINF:2.0,\nseg.ts\n#EXT-X-ENDLIST\n"
)

# 假 NMRE：先抓入口（通常是本地网关虚拟清单），再抓清单里的分片；覆盖多个场景。
_FAKE_NMRE = r'''
import json, os, sys, time, urllib.request
args = list(sys.argv)
def val(flag, default=""):
    try:
        return args[args.index(flag) + 1]
    except Exception:
        return default
entry = next((a for a in args[1:] if a.startswith(("http://", "https://"))), "")
save_dir = val("--save-dir")
name = val("--save-name", "out") or "out"
os.makedirs(save_dir, exist_ok=True)
def fetch(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "FakeNMRE/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = r.read(1 << 20)
            return r.status, data, {k.lower(): v for k, v in r.headers.items()}, r.geturl()
    except Exception as e:
        return 0, ("ERR:%r" % (e,)).encode("utf-8", "replace"), {}, url
records = []
queue = [entry]
seen = set()
while queue and len(records) < 16:
    u = queue.pop(0)
    if not u or u in seen:
        continue
    seen.add(u)
    st, data, hdr, final = fetch(u)
    records.append({"url": u, "status": st, "headers": hdr, "len": len(data),
                    "body": data[:300].decode("utf-8", "replace")})
    if st == 200 and data.startswith(b"#EXTM3U"):
        base = final.split("?", 1)[0].rsplit("/", 1)[0]
        for line in data.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            queue.append(line if line.startswith(("http://", "https://")) else base + "/" + line)
rec_path = os.environ.get("FAKE_RECORDS_FILE", "")
if rec_path:
    with open(rec_path, "w", encoding="utf-8") as f:
        json.dump({"entry": entry, "records": records}, f, ensure_ascii=False)
if os.environ.get("FAKE_NMRE_FAIL"):
    sys.stderr.write("fake nmre failure\n")
    sys.exit(2)
payload_file = os.environ.get("FAKE_PAYLOAD_FILE", "")
if not payload_file:
    sys.exit(3)
with open(payload_file, "rb") as f:
    payload = f.read()
out = os.path.join(save_dir, name + ".mp4")
with open(out, "wb") as f:
    f.write(payload)
print("fake nmre wrote", out, len(payload))
'''


def _install_fake_nmre(monkeypatch, tmp_path, payload=VALID_MP4):
    pf = tmp_path / "fake_payload.mp4"
    pf.write_bytes(payload)
    monkeypatch.setenv("FAKE_PAYLOAD_FILE", str(pf))
    monkeypatch.delenv("FAKE_NMRE_FAIL", raising=False)
    real_download = nmre.download
    calls = []

    def wrapped(url, save_dir, **kw):
        rec = tmp_path / ("nmre_record_%d.json" % len(calls))
        monkeypatch.setenv("FAKE_RECORDS_FILE", str(rec))
        kw2 = dict(kw)
        kw2["nmre_path"] = sys.executable
        kw2["pre_args"] = ["-c", _FAKE_NMRE]
        kw2["ffmpeg_path"] = kw.get("ffmpeg_path", "fake-ffmpeg") if False else ""
        calls.append({"url": url, "kw": kw, "record_path": rec})
        res = real_download(url, save_dir, **kw2)
        return res

    monkeypatch.setattr(nmre, "download", wrapped)
    return calls




def _make_ftyp_less_mov(valid_mp4: bytes) -> bytes:
    """去掉 ftyp 换成 8 字节 wide，并修正 moov 中 stco 的绝对文件偏移。"""
    ftyp_len = struct.unpack(">I", valid_mp4[:4])[0]
    assert valid_mp4[4:8] == b"ftyp"
    rest = bytearray(valid_mp4[ftyp_len:])
    delta = 8 - ftyp_len
    # moov 在 rest 中；扫描 stco 盒并修正条目（4 size + 4 'stco' + version/flags + count + entries）
    moov_rel = rest.find(b"moov") - 4
    assert moov_rel >= 0
    pos = moov_rel
    while True:
        idx = rest.find(b"stco", pos)
        if idx < 0:
            break
        box_start = idx - 4
        size = struct.unpack(">I", rest[box_start:box_start + 4])[0]
        if size >= 16 and size <= len(rest) - box_start:
            n = struct.unpack(">I", rest[idx + 8:idx + 12])[0]
            if 8 + n * 4 <= size:
                for k in range(n):
                    off = box_start + 16 + k * 4
                    old = struct.unpack(">I", rest[off:off + 4])[0]
                    rest[off:off + 4] = struct.pack(">I", old + delta)
        pos = idx + 4
    return b"\x00\x00\x00\x08wide" + bytes(rest)


# ---------------------------------------------------------------- E8：真实成品

def test_e8_media_validation_negative_and_positive_real_samples(tmp_path):
    assert mv.validate_mp4_file(os.path.join(mf.FIXTURE_DIR, "valid.mp4")) is True
    assert mv.validate_mp4_bytes(VALID_MP4) is True
    assert mv.validate_ts_bytes(VALID_TS, require_tables=True) is True
    assert mv.validate_flv_file(os.path.join(mf.FIXTURE_DIR, "valid.flv")) is True
    assert mv.validate_other_file(os.path.join(mf.FIXTURE_DIR, "valid.wav"), "wav") is True
    assert mv.validate_other_file(os.path.join(mf.FIXTURE_DIR, "valid.mp3"), "mp3") is True
    # 伪容器
    fake32 = b"\x00\x00\x00\x10ftypisom" + b"\x00" * 8
    fake_moof = b"\x00\x00\x00\x10moof" + b"\x00" * 8
    assert mv.validate_mp4_bytes(fake32) is False
    assert mv.validate_mp4_bytes(fake_moof) is False
    assert mv.validate_mp4_bytes(fake32 + fake_moof) is False
    fake_ts = bytearray(376)
    fake_ts[0] = 0x47
    fake_ts[188] = 0x47
    assert mv.validate_ts_bytes(bytes(fake_ts), require_tables=False) is False
    # 合法 moov + 损坏/全零 mdat
    p_zero = tmp_path / "zero_mdat.mp4"
    p_zero.write_bytes(ZERO_MDAT_MP4)
    p_bad = tmp_path / "corrupt_mdat.mp4"
    p_bad.write_bytes(CORRUPT_MDAT_MP4)
    assert nmre.recorded_output_usable(p_zero, ffmpeg_path="") is False
    p_fake = tmp_path / "fake32.mp4"
    p_fake.write_bytes(fake32)
    assert nmre.recorded_output_usable(p_fake, ffmpeg_path="") is False
    p_ft = tmp_path / "fake376.ts"
    p_ft.write_bytes(bytes(fake_ts))
    assert nmre.recorded_output_usable(p_ft, ffmpeg_path="") is False
    p_trunc = tmp_path / "trunc.mp4"
    p_trunc.write_bytes(VALID_MP4[:-1000])
    assert nmre.recorded_output_usable(p_trunc, ffmpeg_path="") is False
    ff = ffmpeg_or_empty()
    if ff:
        assert nmre.recorded_output_usable(p_zero, ffmpeg_path=ff) is False
        assert nmre.recorded_output_usable(p_bad, ffmpeg_path=ff) is False
        assert nmre.recorded_output_usable(p_fake, ffmpeg_path=ff) is False
        assert nmre.recorded_output_usable(p_ft, ffmpeg_path=ff) is False
        assert nmre.recorded_output_usable(p_trunc, ffmpeg_path=ff) is False
        pv = tmp_path / "valid.mp4"
        pv.write_bytes(VALID_MP4)
        assert nmre.recorded_output_usable(pv, ffmpeg_path=ff) is True
        import app_core
        import browser_worker
        assert app_core._media_artifact_ok(str(pv), "video", ff) is True
        assert app_core._media_artifact_ok(str(p_fake), "video", ff) is False
        assert app_core._media_artifact_ok(str(p_zero), "video", ff) is False
        assert app_core._media_artifact_ok(str(p_bad), "video", ff) is False
        assert browser_worker._quick_file_ok(str(p_fake), ".mp4") is False
        assert browser_worker._quick_file_ok(str(p_zero), ".mp4") is False
        assert browser_worker._quick_file_ok(str(pv), ".mp4") is True
        assert browser_worker._quick_file_ok(os.path.join(mf.FIXTURE_DIR, "valid.ts"), ".ts") is True
        assert browser_worker._quick_file_ok(str(p_ft), ".ts") is False
        p_fakemp3 = tmp_path / "fakemp3.mp3"
        p_fakemp3.write_bytes(b"\xff\xfb" + b"\x00" * 2000)
        assert browser_worker._quick_file_ok(str(p_fakemp3), ".mp3") is False
        assert browser_worker._quick_file_ok(os.path.join(mf.FIXTURE_DIR, "valid.mp3"), ".mp3") is True
        assert browser_worker._quick_file_ok(os.path.join(mf.FIXTURE_DIR, "valid.mkv"), ".mkv") is True
        assert browser_worker._quick_file_ok(os.path.join(mf.FIXTURE_DIR, "valid.flv"), ".flv") is True
        # 无 ftyp 的旧 QuickTime MOV 不应被成品校验误拒（wide + moov + mdat，修正 stco 偏移）
        mov = _make_ftyp_less_mov(VALID_MP4)
        p_move = tmp_path / "legacy.mov"
        p_move.write_bytes(mov)
        assert mv.validate_mp4_file(str(p_move)) is True
        assert nmre.recorded_output_usable(p_move, ffmpeg_path="") is True
        assert nmre.recorded_output_usable(p_move, ffmpeg_path=ff) is True


def test_e8_hls_and_dash_repair_reject_fake_containers(tmp_path):
    fake_init = b"\x00\x00\x00\x10ftypisom" + b"\x00" * 8
    fake_seg = b"\x00\x00\x00\x10moof" + b"\x00" * 8
    fake_ts = bytearray(376)
    fake_ts[0] = 0x47
    fake_ts[188] = 0x47
    fake_ts = bytes(fake_ts)
    routes = {
        "/fake_fmp4.m3u8": (200, "#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:2\n"
                            "#EXT-X-MAP:URI=\"init.mp4\"\n#EXTINF:2.0,\nfake.m4s\n#EXT-X-ENDLIST\n",
                            "application/vnd.apple.mpegurl", []),
        "/init.mp4": (200, fake_init, "video/mp4", []),
        "/fake.m4s": (200, fake_seg, "video/mp4", []),
        "/fake_ts.m3u8": (200, "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\nseg.ts\n#EXT-X-ENDLIST\n",
                          "application/vnd.apple.mpegurl", []),
        "/seg.ts": (200, fake_ts, "video/mp2t", []),
        "/fake_dash.mpd": (200, "<?xml version=\"1.0\"?><MPD type=\"static\" mediaPresentationDuration=\"PT2S\">"
                                "<Period><AdaptationSet mimeType=\"video/mp4\"><Representation id=\"1\" bandwidth=\"1000\">"
                                "<BaseURL>video.mp4</BaseURL></Representation></AdaptationSet></Period></MPD>",
                           "application/dash+xml", []),
        "/video.mp4": (200, b"\x00\x00\x00\x10ftypisom" + b"\x00" * 8, "video/mp4", []),
    }

    def route(h, method):
        st, body, ct, hd = routes.get(h.path.split("?", 1)[0], (404, b"no", "text/plain", []))
        _send(h, body, ct, st, hd)

    with _Server(route) as srv:
        ff = ffmpeg_or_empty()
        for ffp in ([""] + ([ff] if ff else [])):
            dest = tmp_path / ("fake_fmp4_%s.mp4" % ("ff" if ffp else "noff"))
            out, err = hls_repair.repair_hls_to_file(srv.base + "/fake_fmp4.m3u8", str(dest),
                                                     ffmpeg_path=ffp, timeout=10)
            assert out == "" and err, (ffp, out, err)
            assert not dest.exists() or dest.stat().st_size < 512
            dest_ts = tmp_path / ("fake_ts_%s" % ("ff" if ffp else "noff"))
            out, err = hls_repair.repair_hls_to_file(srv.base + "/fake_ts.m3u8", str(dest_ts) + ".mp4",
                                                     dest_ts=str(dest_ts) + ".ts", ffmpeg_path=ffp, timeout=10)
            assert out == "" and err, (ffp, out, err)
            dest_d = tmp_path / ("fake_dash_%s.mp4" % ("ff" if ffp else "noff"))
            out, err = dash_repair.repair_dash_to_file(srv.base + "/fake_dash.mpd", str(dest_d),
                                                       ffmpeg_path=ffp, timeout=10)
            assert out == "" and err, (ffp, out, err)
            assert not dest_d.exists() or dest_d.stat().st_size < 512


def test_e8_hls_and_dash_repair_accept_real_fixture_media(tmp_path):
    routes = {
        "/real.m3u8": (200, "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\nseg.ts\n#EXT-X-ENDLIST\n",
                       "application/vnd.apple.mpegurl", []),
        "/seg.ts": (200, VALID_TS, "video/mp2t", []),
        "/real.mpd": (200, "<?xml version=\"1.0\"?><MPD type=\"static\" mediaPresentationDuration=\"PT2S\">"
                           "<Period><AdaptationSet mimeType=\"video/mp4\"><Representation id=\"1\" bandwidth=\"1000\">"
                           "<BaseURL>video.mp4</BaseURL></Representation></AdaptationSet></Period></MPD>",
                      "application/dash+xml", []),
        "/dash_video.mp4": (200, VALID_MP4, "video/mp4", []),
    }
    routes["/dash_real.mpd"] = (200, routes["/real.mpd"][1].replace("video.mp4", "dash_video.mp4"),
                                "application/dash+xml", [])

    def route(h, method):
        st, body, ct, hd = routes.get(h.path.split("?", 1)[0], (404, b"no", "text/plain", []))
        _send(h, body, ct, st, hd)

    ff = ffmpeg_or_empty()
    with _Server(route) as srv:
        # 无 ffmpeg 时至少要求结构校验通过：真实 TS 保留 .ts，真实 MP4 复制
        dest_ts = tmp_path / "real_nofree.ts"
        out, err = hls_repair.repair_hls_to_file(srv.base + "/real.m3u8", str(tmp_path / "real_nofree.mp4"),
                                                 dest_ts=str(dest_ts), ffmpeg_path="", timeout=10)
        assert out and not err, err
        assert Path(out).exists() and Path(out).stat().st_size > 1000
        assert nmre.recorded_output_usable(out, ffmpeg_path="") is True
        dest_d = tmp_path / "real_dash_nofree.mp4"
        out, err = dash_repair.repair_dash_to_file(srv.base + "/dash_real.mpd", str(dest_d),
                                                   ffmpeg_path="", timeout=10)
        assert out and not err, err
        assert nmre.recorded_output_usable(out, ffmpeg_path="") is True
        if ff:
            dest_mp4 = tmp_path / "real_hls.mp4"
            out, err = hls_repair.repair_hls_to_file(srv.base + "/real.m3u8", str(dest_mp4),
                                                     dest_ts=str(tmp_path / "real_hls.ts"), ffmpeg_path=ff, timeout=20)
            assert out and not err, err
            assert Path(out).stat().st_size >= 512
            assert nmre.recorded_output_usable(out, ffmpeg_path=ff) is True
            dest_d2 = tmp_path / "real_dash_ff.mp4"
            out, err = dash_repair.repair_dash_to_file(srv.base + "/dash_real.mpd", str(dest_d2),
                                                       ffmpeg_path=ff, timeout=20)
            assert out and not err, err
            assert Path(out).stat().st_size >= 512
            assert nmre.recorded_output_usable(out, ffmpeg_path=ff) is True


def test_e8_before_outputs_snapshot_detects_middle_change_and_ignores_mtime(tmp_path):
    p = tmp_path / "movie.mp4"
    data = bytearray(300 * 1024)
    for i in range(0, len(data), 16):
        data[i:i + 16] = hashlib.md5(str(i).encode()).digest()
    p.write_bytes(bytes(data))
    snap = nmre._snapshot_output_files(str(tmp_path), "movie")
    st = os.stat(p)
    # 只改 mtime：不算新产物
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert nmre.find_output_file(str(tmp_path), "movie", before_snapshot=snap) == ""
    # 同尺寸、恢复原 mtime，改动中段（落在五段采样内）
    raw = bytearray(p.read_bytes())
    mid = len(raw) // 2 + 100
    raw[mid:mid + 64] = bytes((b ^ 0xFF) for b in raw[mid:mid + 64])
    p.write_bytes(bytes(raw))
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    found = nmre.find_output_file(str(tmp_path), "movie", before_snapshot=snap)
    assert found == str(p)


# ---------------------------------------------------------------- E1：CookieJar / 网关

def test_e1_gateway_cookie_jar_and_header_isolation_end_to_end(tmp_path, monkeypatch):
    calls_a = []
    calls_b = []
    state = {"sess": 0}

    def route_a(h, method):
        path = h.path.split("?", 1)[0]
        hdr = {k.lower(): v for k, v in h.headers.items()}
        calls_a.append({"path": path, "headers": hdr})
        cookie = hdr.get("cookie", "")
        if path == "/master.m3u8":
            _send(h, "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\n/media.m3u8\n",
                  "application/vnd.apple.mpegurl", 200,
                  [("Set-Cookie", "sess=xyz; Path=/"), ("Set-Cookie", "scoped=only; Path=/private")])
        elif path == "/media.m3u8":
            if "sess=xyz" not in cookie:
                _send(h, b"denied", "text/plain", 403)
                return
            _send(h, "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n"
                     "#EXTINF:2.0,\n/private/seg.ts\n#EXTINF:2.0,\n/public/seg.ts\n"
                     "#EXTINF:2.0,\n%s/cross.ts\n#EXT-X-ENDLIST\n" % state["base_b"],
                  "application/vnd.apple.mpegurl")
        elif path == "/private/seg.ts":
            if "sess=xyz" not in cookie:
                _send(h, b"denied", "text/plain", 403)
            else:
                _send(h, VALID_TS[:188 * 4], "video/mp2t")
        elif path == "/public/seg.ts":
            if "sess=xyz" not in cookie:
                _send(h, b"denied", "text/plain", 403)
            else:
                _send(h, VALID_TS[:188 * 4], "video/mp2t")
        else:
            _send(h, b"nf", "text/plain", 404)

    def route_b(h, method):
        calls_b.append({"path": h.path, "headers": {k.lower(): v for k, v in h.headers.items()}})
        _send(h, VALID_TS[:188 * 4], "video/mp2t")

    with _Server(route_b, host="127.0.0.1", public_host="localhost") as srv_b:
        state["base_b"] = srv_b.base
        with _Server(route_a) as srv_a:
            rec_file = tmp_path / "e1_records.json"
            monkeypatch.setenv("FAKE_RECORDS_FILE", str(rec_file))
            payload_file = tmp_path / "e1_payload.mp4"
            payload_file.write_bytes(VALID_MP4)
            monkeypatch.setenv("FAKE_PAYLOAD_FILE", str(payload_file))
            nmre._PROBE_CACHE.clear()
            outdir = tmp_path / "e1_out"
            outdir.mkdir()
            hdrs = {"Cookie": "sid=SECRET", "Authorization": "Bearer TOK",
                    "X-API-Key": "KEY", "Referer": "https://page.example/watch",
                    "User-Agent": "VCGTestUA/1.0"}
            ok, fp, err = nmre.download(srv_a.base + "/master.m3u8", str(outdir), save_name="e1",
                                        headers=hdrs, nmre_path=sys.executable, pre_args=["-c", _FAKE_NMRE],
                                        ffmpeg_path="", timeout=20)
            assert ok is True and err == "", (ok, fp, err)
            assert Path(fp).read_bytes() == VALID_MP4
    # 假 NMRE 从本地网关看到完整序列，且本地响应绝不暴露 Set-Cookie
    rec = json.loads(rec_file.read_text(encoding="utf-8"))
    entry = rec["entry"]
    import urllib.parse
    eu = urllib.parse.urlsplit(entry)
    assert eu.hostname == "127.0.0.1" and eu.port != srv_a.port, entry
    locs = [r["url"] for r in rec["records"]]
    assert any("/media.m3u8" in u for u in locs)
    assert any("/private/seg.ts" in u for u in locs) and any("/public/seg.ts" in u for u in locs)
    assert any(u.endswith("/cross.ts") for u in locs)
    for r in rec["records"]:
        assert r["status"] == 200, r
        assert "set-cookie" not in r["headers"], r
    byp = {e["path"]: e["headers"] for e in calls_a}
    # 原始请求头保留；master 首次请求尚未收到 Set-Cookie，后续播放清单/分片自动注入
    assert "sess=xyz" not in byp["/master.m3u8"].get("cookie", "")
    assert "sid=SECRET" in byp["/master.m3u8"].get("cookie", "")
    assert byp["/master.m3u8"].get("authorization") == "Bearer TOK"
    assert "sess=xyz" in byp["/media.m3u8"].get("cookie", "")
    assert "scoped=only" not in byp["/media.m3u8"].get("cookie", "")
    assert "sess=xyz" in byp["/private/seg.ts"].get("cookie", "")
    assert "scoped=only" in byp["/private/seg.ts"].get("cookie", "")
    assert "sess=xyz" in byp["/public/seg.ts"].get("cookie", "")
    assert "scoped=only" not in byp["/public/seg.ts"].get("cookie", "")
    # 跨主机：不泄露敏感认证头/Cookie（本地 CookieJar 按域隔离）
    assert calls_b, "cross segment never fetched"
    bh = calls_b[0]["headers"]
    assert "authorization" not in bh and "x-api-key" not in bh
    assert "cookie" not in bh
    assert "secret" not in json.dumps(bh).lower()


def test_e1_gateway_cookie_jar_isolated_across_ports_same_host():
    """同主机不同端口也属于跨源：A 端口 Set-Cookie 及预置 Cookie 不得带给 B 端口。"""
    b_seen = []

    def route_b(h, method):
        b_seen.append((h.path, {k.lower(): v for k, v in h.headers.items()}))
        _send(h, VALID_TS[:188 * 4], "video/mp2t")

    with _Server(route_b, host="127.0.0.1", public_host="127.0.0.1") as srv_b:
        def route_a(h, method):
            hdr = {k.lower(): v for k, v in h.headers.items()}
            if h.path == "/master.m3u8":
                if "cap=1" not in hdr.get("cookie", ""):
                    _send(h, b"missing seeded cookie", "text/plain", 403)
                    return
                _send(h, "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\n%s/seg.ts\n#EXT-X-ENDLIST\n" % srv_b.base,
                      "application/vnd.apple.mpegurl", 200,
                      [("Set-Cookie", "froma=leak; Path=/")])
            else:
                _send(h, b"nf", "text/plain", 404)

        with _Server(route_a, host="127.0.0.1", public_host="127.0.0.1") as srv_a:
            gw = sgw.SafeStreamGateway(
                srv_a.base + "/master.m3u8",
                headers={"Authorization": "Bearer SECRET"},
                cookies=[{"name": "cap", "value": "1", "domain": "127.0.0.1", "path": "/"}])
            gw.start()
            try:
                with urllib.request.urlopen(gw.local_url, timeout=10) as r:
                    body = r.read().decode("utf-8")
                seg_lines = [ln.strip() for ln in body.splitlines() if ln.strip() and not ln.startswith("#")]
                assert seg_lines, body
                seg_url = urllib.parse.urljoin(gw.local_url, seg_lines[0])
                with urllib.request.urlopen(seg_url, timeout=10) as r:
                    assert r.status == 200
            finally:
                gw.stop()
    assert b_seen, "cross-port segment never fetched"
    bh = b_seen[0][1]
    assert "cookie" not in bh, bh
    assert "froma" not in json.dumps(bh) and "cap=1" not in json.dumps(bh)
    assert "authorization" not in bh


def test_e1_gateway_response_never_exposes_set_cookie_and_head_is_passed_through():
    def route(h, method):
        if method == "HEAD":
            _send(h, b"", "video/mp4", 200,
                  [("X-Origin-Head", "1"), ("Set-Cookie", "leak=1; Path=/"), ("Content-Length", "999999")])
        else:
            _send(h, VALID_MP4, "video/mp4", 200,
                  [("Set-Cookie", "leak=2; Path=/"), ("X-Origin", "yes")])

    with _Server(route) as srv:
        gw = sgw.SafeStreamGateway(srv.base + "/head.mp4", headers={"Authorization": "Bearer SECRET"})
        gw.start()
        try:
            req = urllib.request.Request(gw.local_url, method="HEAD")
            with urllib.request.urlopen(req, timeout=10) as r:
                assert r.status == 200
                assert r.read() == b""
                assert "set-cookie" not in {k.lower() for k in r.headers.keys()}
                assert "leak" not in str(r.headers)
            # 真 HEAD 原样转发：不能偷偷变成 GET 预读
            assert srv.events and srv.events[-1]["method"] == "HEAD", srv.events
            assert all(e["method"] == "HEAD" for e in srv.events)
        finally:
            gw.stop()


def test_e1_gateway_utf16_manifest_is_decoded_and_rewritten():
    body_text = "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\n/seg.ts\n#EXT-X-ENDLIST\n"
    body16 = b"\xff\xfe" + body_text.encode("utf-16-le")

    def route(h, method):
        if h.path.startswith("/u16.m3u8"):
            _send(h, body16, "application/octet-stream")
        else:
            _send(h, VALID_TS[:188 * 4], "video/mp2t")

    with _Server(route) as srv:
        gw = sgw.SafeStreamGateway(srv.base + "/u16.m3u8")
        gw.start()
        try:
            with urllib.request.urlopen(gw.local_url, timeout=10) as r:
                data = r.read()
            text = data.decode("utf-8-sig")
            assert "#EXTM3U" in text and "\n/seg.ts\n" not in text, text
            assert "127.0.0.1:" in text and gw.local_url.split("/")[2] in text
            assert "\ufffd" not in text
        finally:
            gw.stop()


class _MinimalSocks5:
    """测试用最小 SOCKS5 服务端（无认证，仅 CONNECT）。"""
    def __init__(self):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.count = 0
        self._stop = False
        threading.Thread(target=self._accept, daemon=True).start()

    def _recvn(self, c, n):
        buf = b""
        while len(buf) < n:
            ch = c.recv(n - len(buf))
            if not ch:
                raise OSError("closed")
            buf += ch
        return buf

    def _accept(self):
        while not self._stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(c,), daemon=True).start()

    def _handle(self, c):
        out = None
        try:
            head = self._recvn(c, 2)
            self._recvn(c, head[1])
            c.sendall(b"\x05\x00")
            req = self._recvn(c, 4)
            atyp = req[3]
            if atyp == 1:
                host = socket.inet_ntoa(self._recvn(c, 4))
            elif atyp == 3:
                ln = self._recvn(c, 1)[0]
                host = self._recvn(c, ln).decode()
            elif atyp == 4:
                host = socket.inet_ntop(socket.AF_INET6, self._recvn(c, 16))
            else:
                return
            port = struct.unpack("!H", self._recvn(c, 2))[0]
            out = socket.create_connection((host, port), timeout=10)
            self.count += 1
            c.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01" + struct.pack("!H", self.port))
            while True:
                r, _, _ = select.select([c, out], [], [], 10)
                if not r:
                    break
                for s in r:
                    data = s.recv(65536)
                    if not data:
                        return
                    (out if s is c else c).sendall(data)
        except Exception:
            pass
        finally:
            try:
                if out:
                    out.close()
            except Exception:
                pass
            try:
                c.close()
            except Exception:
                pass

    def close(self):
        self._stop = True
        try:
            self.sock.close()
        except Exception:
            pass


def test_e1_gateway_socks5_proxy_supported_without_fatal_error():
    def route(h, method):
        _send(h, VALID_MP4, "video/mp4")

    socks = _MinimalSocks5()
    try:
        with _Server(route) as srv:
            gw = sgw.SafeStreamGateway(srv.base + "/via_socks.mp4",
                                       headers={"Authorization": "Bearer SECRET"},
                                       proxy="socks5://127.0.0.1:%d" % socks.port)
            gw.start()
            try:
                with urllib.request.urlopen(gw.local_url, timeout=10) as r:
                    assert r.read() == VALID_MP4
                assert socks.count >= 1
            finally:
                gw.stop()
    finally:
        socks.close()


# ---------------------------------------------------------------- E4：单请求复用

def test_e4_one_time_signed_manifest_known_url_single_probe(tmp_path, monkeypatch):
    hits = {"index": 0, "seg": 0}
    manifest = _MANIFEST_BODY

    def route(h, method):
        path = h.path
        if path.startswith("/hls/index"):
            hits["index"] += 1
            if h.path == "/hls/index?token=once" and hits["index"] == 1:
                _send(h, manifest, "application/vnd.apple.mpegurl", 200,
                      [("Set-Cookie", "tok=known; Path=/")])
            else:
                _send(h, b"expired", "text/plain", 403)
        elif path.startswith("/hls/seg.ts"):
            hdr = {k.lower(): v for k, v in h.headers.items()}
            hits["seg"] += 1
            if "tok=known" in hdr.get("cookie", ""):
                _send(h, VALID_TS[:188 * 4], "video/mp2t")
            else:
                _send(h, b"forbidden", "text/plain", 403)
        else:
            _send(h, b"no", "text/plain", 404)

    calls = _install_fake_nmre(monkeypatch, tmp_path)
    with _Server(route) as srv:
        url = srv.base + "/hls/index?token=once"
        nmre._PROBE_CACHE.clear()
        assert nmre._url_looks_manifest_path(url) is True
        assert nmre.detect_media_kind(url) == "hls"
        assert hits["index"] == 1
        live = nmre.manifest_is_live(url)
        assert live is False
        assert hits["index"] == 1, "manifest_is_live 应复用探测缓存，不能再次请求一次性 URL"
        outdir = tmp_path / "out_known"
        outdir.mkdir()
        ok, fp, err = mpb.download_media_item(url, str(outdir), "known", is_stream=True,
                                              nmre_path="fake-nmre", ffmpeg_path="fake-ffmpeg", timeout=15)
        assert ok is True and err == "", err
        assert Path(fp).exists()
        assert hits["index"] == 1, "NMRE 必须使用捕获清单的本地虚拟副本，不得再次请求上游"
        assert hits["seg"] == 1
    assert len(calls) == 1
    rec = json.loads(calls[0]["record_path"].read_text(encoding="utf-8"))
    assert rec["entry"].startswith("http://127.0.0.1:")
    assert rec["records"][0]["status"] == 200
    assert rec["records"][0]["body"].startswith("#EXTM3U")
    assert any(r["url"].endswith("/hls/seg.ts") and r["status"] == 200 for r in rec["records"])


def test_e4_one_time_signed_manifest_unknown_url_single_get_response_reuse(tmp_path, monkeypatch):
    hits = {"entry": 0, "seg": 0}
    manifest = _MANIFEST_BODY

    def route(h, method):
        path = h.path
        if path.startswith("/play/index"):
            hits["entry"] += 1
            if h.path == "/play/index?token=once" and hits["entry"] == 1:
                _send(h, manifest, "application/octet-stream", 200,
                      [("Set-Cookie", "tok=unknown; Path=/")])
            else:
                _send(h, b"expired", "text/plain", 403)
        elif path.startswith("/play/seg.ts"):
            hdr = {k.lower(): v for k, v in h.headers.items()}
            hits["seg"] += 1
            if "tok=unknown" in hdr.get("cookie", ""):
                _send(h, VALID_TS[:188 * 4], "video/mp2t")
            else:
                _send(h, b"forbidden", "text/plain", 403)
        else:
            _send(h, b"no", "text/plain", 404)

    calls = _install_fake_nmre(monkeypatch, tmp_path)
    with _Server(route) as srv:
        url = srv.base + "/play/index?token=once"
        nmre._PROBE_CACHE.clear()
        assert nmre._url_looks_manifest_path(url) is False
        outdir = tmp_path / "out_unknown"
        outdir.mkdir()
        ok, fp, err = mpb.download_media_item(url, str(outdir), "unknown", is_stream=None,
                                              nmre_path="fake-nmre", ffmpeg_path="fake-ffmpeg", timeout=15)
        assert ok is True and err == "", err
        assert Path(fp).exists()
        assert hits["entry"] == 1, "未知 URL 应单次 GET，响应正文直接复用给 NMRE，不能再请求上游"
        assert hits["seg"] == 1
    assert len(calls) == 1
    rec = json.loads(calls[0]["record_path"].read_text(encoding="utf-8"))
    assert rec["entry"].startswith("http://127.0.0.1:")
    assert rec["records"][0]["body"].startswith("#EXTM3U")
    assert any(r["url"].endswith("/play/seg.ts") and r["status"] == 200 for r in rec["records"])


def test_e4_direct_mp4_matrix_and_tail_slash_tail_and_stream_no_probe(tmp_path):
    variants = [
        "/live/clip.mp4;jsessionid=ABC",
        "/live/clip.mp4/",
        "/stream?token=direct",
        "/api/get?token=direct",
    ]
    for idx, path in enumerate(variants):
        hits = {"n": 0}
        expected = build_valid_mp4(20000 + idx * 1024)

        def route(h, method, _path=path, _hits=hits, _exp=expected):
            if h.path == _path:
                _hits["n"] += 1
                if _hits["n"] == 1:
                    _send(h, _exp, "video/mp4")
                else:
                    _send(h, b"expired", "text/plain", 403)
            else:
                _send(h, b"no", "text/plain", 404)

        with _Server(route) as srv:
            url = srv.base + path
            nmre._PROBE_CACHE.clear()
            assert nmre._url_looks_manifest_path(url) is False
            # 模拟界面预检：不能发请求，也不能判成 HLS/DASH 触发二次下载
            assert nmre.detect_media_kind(url) not in ("hls", "dash")
            assert hits["n"] == 0, (path, "detect_media_kind 不应为直链发送探测请求")
            outdir = tmp_path / ("direct_%d" % idx)
            outdir.mkdir()
            ok, fp, err = mpb.download_media_item(url, str(outdir), "clip%d" % idx, is_stream=None,
                                                  nmre_path="", ffmpeg_path="", timeout=15)
            assert ok is True and err == "", (path, err)
            assert hits["n"] == 1, (path, hits)
            assert Path(fp).stat().st_size == len(expected)


# ---------------------------------------------------------------- E5：慢速 chunked

def test_e5_slow_chunked_manifest_accumulates_sniff_and_reuses_body(tmp_path, monkeypatch):
    payload = _MANIFEST_BODY.encode("utf-8")
    hits = {"n": 0}
    chunks = [payload[i:i + 4] for i in range(0, len(payload), 4)]

    def route(h, method):
        hits["n"] += 1
        if h.path == "/slow":
            _send_chunked_slow(h, chunks, "application/octet-stream", delay=0.06)
        elif h.path == "/slow/seg.ts":
            _send(h, VALID_TS[:188 * 4], "video/mp2t")
        else:
            _send(h, b"no", "text/plain", 404)

    calls = _install_fake_nmre(monkeypatch, tmp_path)
    with _Server(route) as srv:
        nmre._PROBE_CACHE.clear()
        outdir = tmp_path / "slow_out"
        outdir.mkdir()
        ok, fp, err = mpb.download_media_item(srv.base + "/slow", str(outdir), "slow",
                                              is_stream=False, nmre_path="fake-nmre",
                                              ffmpeg_path="fake-ffmpeg", timeout=20)
        assert ok is True and err == "", err
        assert len(calls) == 1
        kw = calls[0]["kw"]
        assert kw.get("manifest_kind") == "hls"
        assert str(kw.get("manifest_text") or "").startswith("#EXTM3U")
        assert str(kw.get("manifest_base_url") or "").startswith("http://127.0.0.1:")
        # 慢速入口只被直连下载请求一次，后续 NMRE 走本地虚拟清单
        assert hits["n"] == 2  # /slow + /slow/seg.ts（由假 NMRE 经网关抓分片）
        assert Path(fp).read_bytes() == VALID_MP4
        rec = json.loads(calls[0]["record_path"].read_text(encoding="utf-8"))
        assert rec["entry"].startswith("http://127.0.0.1:")
        assert rec["records"][0]["body"].startswith("#EXTM3U")


def test_e5_slow_plain_text_rejected_and_slow_manifest_without_nmre_not_saved(tmp_path, monkeypatch):
    plain = b"plain error message here\n"
    chunks = [plain[i:i + 4] for i in range(0, len(plain), 4)]
    manifest = _MANIFEST_BODY.encode("utf-8")
    mchunks = [manifest[i:i + 4] for i in range(0, len(manifest), 4)]

    def route(h, method):
        if h.path == "/slow_plain":
            _send_chunked_slow(h, chunks, "text/plain", delay=0.06)
        elif h.path == "/slow_nomre":
            _send_chunked_slow(h, mchunks, "application/octet-stream", delay=0.06)
        else:
            _send(h, b"no", "text/plain", 404)

    calls = _install_fake_nmre(monkeypatch, tmp_path)
    with _Server(route) as srv:
        out1 = tmp_path / "slow_plain"
        out1.mkdir()
        ok, fp, err = mpb.download_media_item(srv.base + "/slow_plain", str(out1), "p", is_stream=False)
        assert ok is False and "网页" in err + "文本" + err or "JSON" in err
        assert not fp
        assert len(calls) == 0
        out2 = tmp_path / "slow_nomre"
        out2.mkdir()
        ok, fp, err = mpb.download_media_item(srv.base + "/slow_nomre", str(out2), "m", is_stream=False,
                                              nmre_path="", ffmpeg_path="")
        assert ok is False and "播放列表" in err
        assert len(calls) == 0
        assert not any(p.suffix == ".mp4" and b"#EXTM3U" in p.read_bytes() for p in out2.iterdir())


def test_e5_large_padding_manifest_caught_by_post_download_recheck(tmp_path, monkeypatch):
    body = (b" " * 5000) + _MANIFEST_BODY.encode("utf-8")
    hits = {"n": 0}

    def route(h, method):
        hits["n"] += 1
        if h.path == "/padded":
            _send(h, body, "application/octet-stream")
        elif h.path == "/padded/seg.ts":
            _send(h, VALID_TS[:188 * 4], "video/mp2t")
        else:
            _send(h, b"no", "text/plain", 404)

    calls = _install_fake_nmre(monkeypatch, tmp_path)
    with _Server(route) as srv:
        outdir = tmp_path / "padded"
        outdir.mkdir()
        ok, fp, err = mpb.download_media_item(srv.base + "/padded", str(outdir), "pad",
                                              is_stream=False, nmre_path="fake-nmre",
                                              ffmpeg_path="fake-ffmpeg", timeout=20)
        assert ok is True and err == "", err
        assert len(calls) == 1
        kw = calls[0]["kw"]
        assert "#EXTM3U" in str(kw.get("manifest_text") or "")
        assert hits["n"] == 2
        assert Path(fp).read_bytes() == VALID_MP4


# ---------------------------------------------------------------- 低优先级观察

def test_js_runtime_short_circuit_and_cache_repair_cleanup(tmp_path, monkeypatch):
    # 1) 尝试失败后短路，不再反复查找/staging
    probes = {"n": 0}

    def fake_find():
        probes["n"] += 1
        raise RuntimeError("should not be called")

    monkeypatch.setattr(js_runtime, "_LOAD_ATTEMPTED", True)
    monkeypatch.setattr(js_runtime, "_MINI_RACER_CLS", None)
    monkeypatch.setattr(js_runtime, "_find_mini_racer_package_dir", fake_find)
    assert js_runtime.load_mini_racer() is None
    assert probes["n"] == 0

    # 2) 缓存损坏重建 + 旧缓存/陈旧 tmp 清理
    src_parent = tmp_path / "中文路径"
    src = src_parent / "py_mini_racer"
    src.mkdir(parents=True)
    (src / "__init__.py").write_text("class MiniRacer:\n    pass\n", encoding="utf-8")
    (src / "snapshot_blob.bin").write_bytes(b"SNAPSHOT" * 100)
    (src / "mini_racer.dll").write_bytes(b"DLLDATA" * 50)
    cache_root = tmp_path / "ascii_cache"
    cache_root.mkdir()
    entry = js_runtime._stage_mini_racer_package(str(src), cache_root=str(cache_root))
    assert (Path(entry) / "py_mini_racer" / "snapshot_blob.bin").read_bytes() == b"SNAPSHOT" * 100
    # 破坏缓存副本（截断关键 .bin）：下次应重建而不是复用坏副本
    badp = Path(entry) / "py_mini_racer" / "snapshot_blob.bin"
    badp.write_bytes(b"BROKEN")
    assert js_runtime._cache_entry_ok(entry, str(src)) is False
    entry2 = js_runtime._stage_mini_racer_package(str(src), cache_root=str(cache_root))
    assert entry2 == entry
    assert badp.read_bytes() == b"SNAPSHOT" * 100
    # 旧版本缓存与陈旧 tmp 清理
    old = cache_root / "vcg_mini_racer_00000000000000000000"
    old.mkdir()
    (old / "old.bin").write_bytes(b"x")
    old_time = time.time() - 3 * 86400
    os.utime(old, (old_time, old_time))
    stale_tmp = cache_root / ".vcg_mini_racer_stale.tmp_1_abc"
    stale_tmp.mkdir()
    os.utime(stale_tmp, (old_time, old_time))
    js_runtime._stage_mini_racer_package(str(src), cache_root=str(cache_root))
    assert not old.exists(), "旧版本缓存副本应被清理"
    assert not stale_tmp.exists(), "陈旧临时目录应被清理"
    assert Path(entry).is_dir()
