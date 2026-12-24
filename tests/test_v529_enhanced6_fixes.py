# -*- coding: utf-8 -*-
"""v5.2.9 修订 6 二轮审查修复回归（H1/H2/M1/M2/M3/M4/M5 + F-01~F-10）。

用真实 ffmpeg 生成样本覆盖媒体结构/探流边界；用本地 HTTP/TLS 服务覆盖网关、
DNS pin、清单变体 Cookie、API CSRF/SSRF/脱敏与并发取消竞态。
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import os
import shutil
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import app_core as core
import async_tasks
import automation as auto
import child_env
import media_validation as mv
import nmre_engine as nmre
import proxy_router
import proxy_transport as pt
import ssrf_guard
import uninstall_core as uc
import vc_api


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------
class _LocalServer:
    def __init__(self, handler_cls):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.httpd.daemon_threads = True
        self.port = int(self.httpd.server_address[1])
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    @property
    def base(self):
        return "http://127.0.0.1:%d" % self.port

    def close(self):
        try:
            self.httpd.shutdown()
        except Exception:
            pass
        try:
            self.httpd.server_close()
        except Exception:
            pass
        try:
            self.thread.join(timeout=2.0)
        except Exception:
            pass


def _start_api(tmp_path, monkeypatch, allow_writes=True, token=""):
    cfg_path = str(tmp_path / "config.json")
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "capture"))
    monkeypatch.setattr(core, "CONFIG", cfg_path)
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["link_dir"] = str(tmp_path / "links")
    cfg["save_dir"] = str(tmp_path / "save")
    os.makedirs(cfg["link_dir"], exist_ok=True)
    os.makedirs(cfg["save_dir"], exist_ok=True)
    core.save_config(cfg, path=cfg_path)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), vc_api._Handler)
    srv.daemon_threads = True
    srv.vcg_token = token
    srv.vcg_bind_host = "127.0.0.1"
    srv.vcg_allow_writes = allow_writes
    srv.vcg_allow_private = False
    srv.vcg_allow_any_out_dir = False
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    th.start()
    return srv, th, "http://127.0.0.1:%d" % srv.server_address[1]


def _stop_api(srv, th):
    try:
        srv.shutdown()
    except Exception:
        pass
    try:
        srv.server_close()
    except Exception:
        pass
    try:
        th.join(timeout=2.0)
    except Exception:
        pass


def _http_json(url, method="GET", payload=None, headers=None, timeout=8):
    data = None
    hdrs = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(body)
        except Exception:
            return e.code, {"raw": body}


# ----------------------------------------------------------------------
# H1/H2：卸载器路径安全与证书失败中止
# ----------------------------------------------------------------------
def test_h1_uninstaller_rejects_symlink_and_cwd_data_dir(tmp_path):
    data = tmp_path / "custom"
    data.mkdir()
    (data / "config.json").write_text('{"language":"zh","save_dir":"/tmp/v"}', encoding="utf-8")
    link_parent = tmp_path / "link_parent"
    link_parent.mkdir()
    os.rmdir(link_parent)
    try:
        os.symlink(str(tmp_path), str(link_parent), target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink not supported")
    try:
        assert uc.is_safe_data_dir(str(link_parent / "custom")) is False
        res = uc.perform_uninstall(str(tmp_path / "noapp"), str(link_parent / "custom"), delete_data=True)
        assert res["ok"] is False and data.exists()
    finally:
        if link_parent.is_symlink():
            link_parent.unlink()
    # cwd 位于数据目录内：动手前整体中止，不删证书/软件/数据
    app = tmp_path / "app"
    (app / "runtime" / "engine").mkdir(parents=True)
    (app / "runtime" / "engine" / "app_core.py").write_text("# app", encoding="utf-8")
    cfg = tmp_path / "cfgdata"
    cfg.mkdir()
    (cfg / "config.json").write_text('{"language":"zh","port":8080}', encoding="utf-8")
    res = uc.perform_uninstall(str(app), str(cfg), delete_data=True, start_cwd=str(cfg))
    assert res["ok"] is False and app.exists() and cfg.exists()


def test_h2_uninstaller_cert_failure_preserves_all(tmp_path, monkeypatch):
    app = tmp_path / "app"
    (app / "runtime" / "engine").mkdir(parents=True)
    (app / "runtime" / "engine" / "app_core.py").write_text("# app", encoding="utf-8")
    data = tmp_path / "data"
    (data / "mitmproxy").mkdir(parents=True)
    (data / "mitmproxy" / "mitmproxy-ca-cert.cer").write_bytes(b"cert")
    (data / "config.json").write_text('{"language":"zh","port":8080}', encoding="utf-8")
    thumb = "A" * 40
    monkeypatch.setenv("DY_DATA_DIR", str(data))
    monkeypatch.setattr(uc, "find_ca_cert", lambda d: str(data / "mitmproxy" / "mitmproxy-ca-cert.cer"))
    monkeypatch.setattr(uc, "read_current_thumbprint", lambda d: thumb)
    monkeypatch.setattr(uc, "remove_certificates", lambda thumbs: {
        "removed": [], "absent": [],
        "failed": [{"thumbprint": thumb, "store": "machine", "error": "Access is denied"}],
    })
    monkeypatch.setattr(uc, "is_cert_installed_anywhere", lambda t: True)
    monkeypatch.setattr(uc, "find_processes_under", lambda t: [])
    monkeypatch.setattr(uc, "restore_network_via_engine", lambda *a, **k: {"ok": True, "skipped": True})
    monkeypatch.setattr(uc, "terminate_app_processes", lambda t: ([], []))
    res = uc.perform_uninstall(str(app), str(data), delete_data=True)
    assert res["ok"] is False and res["aborted_for_cert"] is True
    assert res["cert_failures"] and app.exists() and data.exists()
    assert (data / "mitmproxy" / "mitmproxy-ca-cert.cer").exists()


# ----------------------------------------------------------------------
# F-01/F-02/F-10：真实 ffmpeg 样本：AVI/WMV/FLAC/AIFF/MPG/静音/前导静音/ID3/AAC 尾垃圾
# ----------------------------------------------------------------------
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_real_ffmpeg_samples_and_garbage_tail(tmp_path):
    ff = shutil.which("ffmpeg")

    def run(*args):
        r = subprocess.run([ff, "-y", "-hide_banner", "-loglevel", "error", *args],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-400:]

    av = tmp_path / "out.avi"
    run("-f", "lavfi", "-i", "color=c=black:s=64x64:r=10:d=1",
        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=1",
        "-c:v", "mpeg4", "-c:a", "mp3", "-shortest", str(av))
    wmv = tmp_path / "out.wmv"
    run("-f", "lavfi", "-i", "color=c=black:s=64x64:r=10:d=1",
        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=1",
        "-c:v", "wmv2", "-c:a", "wmav2", "-shortest", str(wmv))
    mpg = tmp_path / "out.mpg"
    run("-f", "lavfi", "-i", "color=c=black:s=64x64:r=10:d=1",
        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=1",
        "-c:v", "mpeg2video", "-c:a", "mp2", "-f", "mpeg", "-shortest", str(mpg))
    flac = tmp_path / "silent.flac"
    run("-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=1", "-c:a", "flac", str(flac))
    aiff = tmp_path / "silent.aiff"
    run("-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=1", "-c:a", "pcm_s16be", str(aiff))
    wav = tmp_path / "silent.wav"
    run("-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=1", "-c:a", "pcm_s16le", str(wav))
    lead = tmp_path / "lead.wav"
    run("-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-af", "adelay=1000:all=1", "-c:a", "pcm_s16le", str(lead))
    aac = tmp_path / "out.aac"
    run("-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-c:a", "aac", "-f", "adts", str(aac))
    mp3 = tmp_path / "out.mp3"
    run("-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-c:a", "libmp3lame", "-f", "mp3", str(mp3))
    id3_flac = tmp_path / "id3.flac"
    id3_flac.write_bytes(b"ID3\x04\x00\x00\x00\x00\x00\x00" + flac.read_bytes())
    bad_tail = tmp_path / "bad_tail.aac"
    bad_tail.write_bytes(aac.read_bytes() + b"GARBAGE_GARBAGE")

    for p in (av, wmv, mpg, flac, aiff, wav, lead, aac, mp3, id3_flac):
        assert mv.validate_structural(str(p)) is True, p.name
        assert mv.validate_media_file(str(p), p.suffix, ff) is True, p.name
        assert core._media_artifact_ok(str(p), ffmpeg_path=ff) is True, p.name
        assert core._media_artifact_ok(str(p), ffmpeg_path="") is True, p.name
    assert mv.validate_structural(str(bad_tail)) is False
    assert mv.validate_media_file(str(bad_tail), ".aac", ff) is False
    assert core._media_artifact_ok(str(bad_tail), ffmpeg_path="") is False
    assert core._media_artifact_ok(str(bad_tail), ffmpeg_path=ff) is False


# ----------------------------------------------------------------------
# F-03/M2：API 同步/后台/取消默认脱敏，显式 reveal 才返回原文
# ----------------------------------------------------------------------
def test_api_default_write_disabled_and_redaction_reveal(tmp_path, monkeypatch):
    async_tasks.reset_tasks()
    secret = "MSG_SECRET_TOKEN_123"
    fake_file = "/home/alice/out/v.mp4"

    def _fake_dl(url, cfg):
        return True, "ok https://h/v.mp4?token=%s %s" % (secret, fake_file), fake_file

    monkeypatch.setattr(core, "run_link_download", _fake_dl)
    srv, th, base = _start_api(tmp_path, monkeypatch, allow_writes=False)
    try:
        st, body = _http_json(base + "/v1/download", "POST", {"url": "https://example.com/v.mp4"})
        assert st == 403 and "write API disabled" in body.get("error", "")
        st, body = _http_json(base + "/health")
        assert st == 200 and body.get("ok") is True
    finally:
        _stop_api(srv, th)

    srv, th, base = _start_api(tmp_path, monkeypatch, allow_writes=True)
    try:
        st, body = _http_json(base + "/v1/download", "POST", {"url": "https://example.com/v.mp4"})
        assert st == 200 and body.get("ok") is True
        assert secret not in body.get("message", "") and "…/v.mp4" in body.get("file", "")
        st, body = _http_json(base + "/v1/download?reveal=1", "POST",
                              {"url": "https://example.com/v.mp4"})
        assert st == 200 and secret in body.get("message", "")
        assert body.get("file") == fake_file

        # 后台任务 202 默认脱敏；完成后轮询仍默认脱敏；?reveal=1 才还原
        st, body = _http_json(base + "/v1/download", "POST",
                              {"url": "https://example.com/v.mp4?token=SRC_SECRET", "async": True})
        assert st == 202
        tid = body["task_id"]
        assert "SRC_SECRET" not in body["task"]["source_url"]
        for _ in range(100):
            st, tb = _http_json(base + "/v1/tasks/" + tid)
            if tb.get("task", {}).get("status") in ("done", "failed", "cancelled"):
                break
            time.sleep(0.02)
        task = tb["task"]
        assert task["status"] == "done" and secret not in json.dumps(task, ensure_ascii=False)
        assert fake_file not in json.dumps(task, ensure_ascii=False)
        st, rb = _http_json(base + "/v1/tasks/" + tid + "?reveal=1")
        assert secret in rb["task"]["message"] and rb["task"]["file"] == fake_file
        # 取消接口返回的任务对象同样默认脱敏
        async_tasks.reset_tasks()
        def _slow_dl(url, cfg, cancel_event=None, proc_holder=None):
            if cancel_event is not None:
                cancel_event.wait(3.0)
            return True, "ok https://h/v.mp4?token=%s %s" % (secret, fake_file), fake_file

        monkeypatch.setattr(core, "run_link_download", _slow_dl)
        st, body = _http_json(base + "/v1/download", "POST",
                              {"url": "https://example.com/v.mp4?token=SRC_SECRET", "async": True})
        tid2 = body["task_id"]
        for _ in range(50):
            st, tb = _http_json(base + "/v1/tasks/" + tid2)
            if tb["task"]["status"] == "running":
                break
            time.sleep(0.02)
        st, cb = _http_json(base + "/v1/tasks/" + tid2 + "/cancel", "POST", {})
        assert st == 200
        assert secret not in json.dumps(cb.get("task") or {}, ensure_ascii=False)
    finally:
        _stop_api(srv, th)
        async_tasks.reset_tasks()


def test_async_task_redact_and_cancel_race(tmp_path, monkeypatch):
    # L2 边界：Windows/UNC/query 脱敏
    assert async_tasks.redact_url(r"C:\Users\alice\Videos\v.mp4") == "…/v.mp4"
    assert async_tasks.redact_url(r"\\server\share\alice\v.mp4") == "…/v.mp4"
    assert async_tasks.redact_url("C:\\Users\\alice\\v.mp4?token=SECRET") == "…/v.mp4"
    assert async_tasks.redact_path("https://h/a.mp4?token=SECRET") == "…/a.mp4"
    assert "alice" not in async_tasks.redact_text("save C:\\Users\\alice\\v.mp4 token=SECRET")
    assert "SECRET" not in async_tasks.redact_text("save C:\\Users\\alice\\v.mp4 token=SECRET")

    # F-04：set() 后延迟 0.15s 放大竞态窗口；最终必须稳定为 cancelled，不能翻成 done
    class _SlowSetEvent(threading.Event):
        def set(self):
            r = super().set()
            time.sleep(0.15)
            return r

    async_tasks.reset_tasks()
    monkeypatch.setattr(async_tasks.threading, "Event", _SlowSetEvent)
    entered = threading.Event()

    def _fake(url, cfg, cancel_event=None, proc_holder=None):
        entered.set()
        for _ in range(600):
            if cancel_event is not None and cancel_event.is_set():
                break
            time.sleep(0.005)
        return True, "ok", "/tmp/x.mp4"

    monkeypatch.setattr(async_tasks, "_call_download", _fake)
    task = async_tasks.start_download_task("https://example.com/v.mp4?token=TOP", {}, reveal=False)
    tid = task["task_id"]
    assert entered.wait(2.0)
    got = async_tasks.cancel_task(tid)
    assert got and got["status"] in ("cancelling", "cancelled")
    for _ in range(100):
        final = async_tasks.get_task(tid)
        if final and final["status"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.02)
    assert final["status"] == "cancelled"
    task_obj = async_tasks._TASKS[tid]
    task_obj.thread.join(timeout=2.0)
    assert task_obj.status == "cancelled" and task_obj._slot_held is False
    async_tasks.reset_tasks()


# ----------------------------------------------------------------------
# F-05/M3：主清单 302 + Set-Cookie -> 变体带 Cookie；下载阶段虚拟清单不再回源
# ----------------------------------------------------------------------
def test_m3_f05_live_manifest_cookie_variant_single_fetch(tmp_path, monkeypatch):
    log = {"start": 0, "master": 0, "variant": 0, "variant_cookies": []}

    class _H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, body=b"", headers=None):
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self):
            if self.path.startswith("/live.m3u8"):
                log["start"] += 1
                self._send(302, headers={"Location": "/cdn/master.m3u8",
                                         "Set-Cookie": "sid=1; Path=/cdn"})
                return
            if self.path.startswith("/cdn/master.m3u8"):
                log["master"] += 1
                cookie = str(self.headers.get("Cookie") or "")
                if "sid=1" not in cookie:
                    self._send(403, b"forbidden no sid")
                    return
                body = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=128000\n"
                        "variant.m3u8\n").encode()
                self._send(200, body, {"Content-Type": "application/vnd.apple.mpegurl"})
                return
            if self.path.startswith("/cdn/variant.m3u8"):
                log["variant"] += 1
                cookie = str(self.headers.get("Cookie") or "")
                log["variant_cookies"].append(cookie)
                if "sid=1" not in cookie:
                    self._send(403, b"forbidden no sid")
                    return
                body = (b"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\n"
                        b"seg1.ts\n#EXT-X-MEDIA-SEQUENCE:1\n")
                self._send(200, body, {"Content-Type": "application/vnd.apple.mpegurl"})
                return
            self._send(404, b"not found")

    srv = _LocalServer(_H)
    try:
        url = srv.base + "/live.m3u8"
        assert nmre.manifest_is_live(url) is True
        assert log == {"start": 1, "master": 1, "variant": 1,
                       "variant_cookies": log["variant_cookies"]}
        assert log["variant"] == 1 and "sid=1" in log["variant_cookies"][0]

        fake_exe = tmp_path / "N_m3u8DL-RE.exe"
        fake_exe.write_bytes(b"fake")
        save_dir = tmp_path / "dl"
        save_dir.mkdir(parents=True)
        captured = {}

        def _fake_run(cmd, **kwargs):
            gate = next(a for a in cmd if isinstance(a, str) and a.startswith("http://127.0.0.1"))
            captured["cmd"] = list(cmd)
            with urllib.request.urlopen(gate, timeout=5) as r:
                master_local = r.read().decode("utf-8")
            captured["master_local"] = master_local
            vurl = ""
            for line in master_local.splitlines():
                if line.startswith("http://127.0.0.1"):
                    vurl = line.strip()
                    break
            assert vurl, master_local
            with urllib.request.urlopen(vurl, timeout=5) as r:
                captured["variant_local"] = r.read().decode("utf-8")
            (save_dir / "out.mp4").write_bytes(b"X" * 128)
            return {"ok": True, "returncode": 0}

        monkeypatch.setattr(nmre, "run_command", _fake_run)
        ok, fp, err = nmre.download(url, str(save_dir), save_name="out", live=True,
                                    nmre_path=str(fake_exe), timeout=5)
        assert ok is True, err
        assert fp.endswith("out.mp4")
        assert "#EXT-X-TARGETDURATION" in captured["variant_local"]
        assert "/m/" in captured["master_local"]  # 主清单内变体被改写为虚拟清单入口
        # 下载阶段没有再消耗一次性原始/主/变体地址
        assert log["start"] == 1 and log["master"] == 1 and log["variant"] == 1
        assert "127.0.0.1" in captured["cmd"][1]
    finally:
        srv.close()


# ----------------------------------------------------------------------
# F-06：DNS pin + 逐跳重定向校验
# ----------------------------------------------------------------------
def test_f06_dns_pin_and_redirect_guard(monkeypatch):
    real_gai = socket.getaddrinfo

    def fake_gai(host, port, *a, **kw):
        if str(host) == "rebind.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", int(port)))]
        return real_gai(host, port, *a, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", fake_gai)
    with ssrf_guard.scope(allow_private=False):
        assert ssrf_guard.url_error("http://rebind.test:8080/v.mp4") == ""
        assert ssrf_guard.pinned_ips("rebind.test", 8080) == ["93.184.216.34"]
        seen = []

        def fake_create(address, timeout=None, source_address=None, **kwargs):
            seen.append(address)
            raise OSError("connect probe stop")

        monkeypatch.setattr(socket, "create_connection", fake_create)
        with pytest.raises(OSError):
            ssrf_guard.pin_create_connection(("rebind.test", 8080), timeout=1)
        assert seen and seen[0][0] == "93.184.216.34"
        # 重绑定到回环的第二次解析不会被用于建连；逐跳校验也直接拒绝内网重定向
        with pytest.raises(ValueError):
            ssrf_guard.assert_redirect_allowed("https://93.184.216.34/a", "http://127.0.0.1/secret")
        with pytest.raises(ValueError):
            ssrf_guard.assert_redirect_allowed("https://93.184.216.34/a", "http://169.254.169.254/latest")
        assert ssrf_guard.url_error("http://127.0.0.1/x") != ""
        assert ssrf_guard.url_error("http://nonexistent.invalid/x", strict_dns=True) != ""


# ----------------------------------------------------------------------
# F-07/H3：Host / Origin / Content-Type / 写门禁
# ----------------------------------------------------------------------
def test_f07_host_origin_content_type_and_local_interface():
    assert ssrf_guard.host_header_ok("127.0.0.1:8765", "127.0.0.1") is True
    assert ssrf_guard.host_header_ok("localhost:8765", "127.0.0.1") is True
    assert ssrf_guard.host_header_ok("evil.example.com", "127.0.0.1") is False
    assert ssrf_guard.host_header_ok("192.0.2.99:8765", "0.0.0.0") is False
    assert ssrf_guard.host_header_ok("localhost:8765", "0.0.0.0") is True


def test_api_csrf_and_host_guards(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(core, "run_link_download",
                        lambda u, c: (called.append(u) or (True, "ok", "/tmp/v.mp4")))
    srv, th, base = _start_api(tmp_path, monkeypatch, allow_writes=True)
    port = srv.server_address[1]
    try:
        # Host 非本机（DNS rebinding）必须 403，且绝不触发下载
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        raw = json.dumps({"url": "https://example.com/v.mp4"})
        conn.request("POST", "/v1/download", body=raw,
                     headers={"Host": "attacker-rebind.example", "Origin": "http://evil.example",
                              "Content-Type": "text/plain"})
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        conn.close()
        assert resp.status == 403 and not called, body
        # 同 Host、恶意 Origin -> 403
        st, body = _http_json(base + "/v1/download", "POST", {"url": "https://example.com/v.mp4"},
                              headers={"Origin": "http://evil.example"})
        assert st == 403 and not called
        # 同源但 text/plain -> 415
        data = json.dumps({"url": "https://example.com/v.mp4"}).encode()
        req = urllib.request.Request(base + "/v1/download", data=data, method="POST",
                                     headers={"Content-Type": "text/plain",
                                              "Origin": base})
        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen(req, timeout=5)
        assert ei.value.code == 415 and not called
        # JSON + 同源 Origin -> 200
        st, body = _http_json(base + "/v1/download", "POST",
                              {"url": "https://example.com/v.mp4"},
                              headers={"Origin": base, "Sec-Fetch-Site": "same-origin"})
        assert st == 200 and body.get("ok") is True and len(called) == 1
    finally:
        _stop_api(srv, th)


# ----------------------------------------------------------------------
# M1：schedules/queue 校验、持久化严格标记、默认脱敏
# ----------------------------------------------------------------------
def test_m1_m2_schedules_queue_ssrf_strict_and_redaction(tmp_path, monkeypatch):
    monkeypatch.setattr(ssrf_guard, "_resolve_host",
                        lambda host, port: [ipaddress.ip_address("93.184.216.34")])
    monkeypatch.setattr(auto, "default_root", lambda: str(tmp_path / "capture"))
    srv, th, base = _start_api(tmp_path, monkeypatch, allow_writes=True)
    try:
        for path in ("/v1/schedules", "/v1/queue"):
            payload = {"url": "http://127.0.0.1:9/a.mp4"}
            if path == "/v1/schedules":
                payload["at"] = "2099-01-01 00:00"
            st, body = _http_json(base + path, "POST", payload)
            assert st == 403 and body.get("ok") is False, (path, st, body)

        payload = {"url": "https://example.com/v.mp4?token=SIGN_SECRET", "at": "2099-01-01 00:00",
                   "ssrf_strict": False, "title": "secret title"}
        st, body = _http_json(base + "/v1/schedules", "POST", payload)
        assert st == 200, body
        s = body["data"]
        assert s["ssrf_strict"] is True  # 服务端强制，不能由请求体关闭
        assert "SIGN_SECRET" not in s["url"]
        st, body = _http_json(base + "/v1/queue", "POST",
                              {"url": "https://example.com/q.mp4?token=Q_SECRET",
                               "ssrf_strict": False})
        assert st == 200 and body["data"]["item"]["ssrf_strict"] is True
        assert "Q_SECRET" not in body["data"]["item"]["url"]

        st, body = _http_json(base + "/v1/schedules")
        assert st == 200 and "SIGN_SECRET" not in json.dumps(body, ensure_ascii=False)
        assert body["data"]["schedules"][0]["ssrf_strict"] is True
        st, body = _http_json(base + "/v1/queue")
        assert st == 200 and "Q_SECRET" not in json.dumps(body, ensure_ascii=False)
        st, body = _http_json(base + "/v1/schedules?reveal=1")
        assert "SIGN_SECRET" in json.dumps(body, ensure_ascii=False)
        # 严格标记持久化：重新加载仍保留
        assert auto.load_schedules(str(tmp_path / "capture"))[0]["ssrf_strict"] is True
        assert auto.load_queue(str(tmp_path / "capture"))[0]["ssrf_strict"] is True
    finally:
        _stop_api(srv, th)


# ----------------------------------------------------------------------
# M4：网关错误状态码与自定义响应头原样透传
# ----------------------------------------------------------------------
def test_m4_gateway_passthrough_error_status_and_headers(monkeypatch):
    import safe_stream_gateway as gw

    class _Up(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.endswith("/403"):
                body, code, extra = b"forbidden-body", 403, {"WWW-Authenticate": 'Basic realm="x"'}
            elif self.path.endswith("/404"):
                body, code, extra = b"not-found-html", 404, {"X-Reason": "missing"}
            elif self.path.endswith("/500"):
                body, code, extra = b"<html>error</html>", 500, {"X-Reason": "boom"}
            else:
                body, code, extra = b"ok", 200, {}
            self.send_response(code)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

    srv = _LocalServer(_Up)
    try:
        # 网关 https 校验默认阻止私网；测试本地网关回源使用 allow_private 的 opener？
        # SafeStreamGateway 用自己的 ssrf 校验，最简方式在 scope allow_private 下运行（API 同路径）。
        with ssrf_guard.scope(allow_private=True):
            gate = gw.SafeStreamGateway(srv.base + "/a.m3u8", timeout=5)
            gate.start()
            try:
                for path, code, text, hdr in (
                    ("403", 403, b"forbidden-body", "WWW-Authenticate"),
                    ("404", 404, b"not-found-html", "X-Reason"),
                    ("500", 500, b"<html>error</html>", "X-Reason"),
                ):
                    u = gate.local_url_for(srv.base + "/" + path)
                    try:
                        urllib.request.urlopen(u, timeout=5)
                        raise AssertionError("expected HTTPError")
                    except urllib.error.HTTPError as e:
                        body = e.read()
                        assert e.code == code and body == text, (path, e.code, body)
                        assert e.headers.get(hdr), (path, dict(e.headers))
            finally:
                gate.stop()
    finally:
        srv.close()


# ----------------------------------------------------------------------
# F-08：TLS relay 的 WantRead/WantWrite 与 half-close（真实 TLS，有 openssl 才跑）
# ----------------------------------------------------------------------
@pytest.mark.skipif(not shutil.which("openssl"), reason="openssl not installed for test cert")
def test_f08_tls_relay_half_close_preserves_tail(tmp_path):
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    r = subprocess.run([shutil.which("openssl"), "req", "-x509", "-newkey", "rsa:2048",
                        "-keyout", str(key), "-out", str(cert), "-days", "1", "-nodes",
                        "-subj", "/CN=127.0.0.1"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-300:]
    payload = os.urandom(256 * 1024)

    # TLS 上游：按 Content-Length 读满请求后回发大响应（不依赖 close_notify/EOF）
    lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(5)
    port = lsock.getsockname()[1]
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert), str(key))
    err_box = []

    def _server():
        try:
            conn, _ = lsock.accept()
            with ctx.wrap_socket(conn, server_side=True) as ss:
                head = b""
                while b"\r\n\r\n" not in head:
                    d = ss.recv(4096)
                    if not d:
                        return
                    head += d
                hpart, rest = head.split(b"\r\n\r\n", 1)
                n = 0
                for line in hpart.split(b"\r\n"):
                    if line.lower().startswith(b"content-length:"):
                        n = int(line.split(b":", 1)[1].strip())
                body = rest
                while len(body) < n:
                    d = ss.recv(n - len(body))
                    if not d:
                        return
                    body += d
                ss.sendall(payload)
                time.sleep(0.1)
        except Exception as e:
            err_box.append(e)
        finally:
            try:
                lsock.close()
            except Exception:
                pass

    sth = threading.Thread(target=_server, daemon=True)
    sth.start()
    # 客户端 <-> 明文 socketpair；router <-> TLS 上游 SSLSocket
    c1, c2 = socket.socketpair()
    up = socket.create_connection(("127.0.0.1", port), timeout=5)
    cctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    cctx.check_hostname = False
    cctx.verify_mode = ssl.CERT_NONE
    tls = cctx.wrap_socket(up, server_hostname="127.0.0.1")
    rt = threading.Thread(target=proxy_router._relay, args=(c2, tls),
                          kwargs={"idle_timeout": 5.0}, daemon=True)
    rt.start()
    try:
        req = b"GET / HTTP/1.1\r\nHost: x\r\nContent-Length: 4\r\n\r\nPING"
        c1.sendall(req)
        c1.shutdown(socket.SHUT_WR)  # half-close：旧实现会截断 TLS 尾包
        got = b""
        while True:
            d = c1.recv(65536)
            if not d:
                break
            got += d
        rt.join(timeout=5.0)
        assert not rt.is_alive(), "relay 未在 half-close 后退出"
        assert got == payload, (len(got), len(payload))
        assert not err_box, err_box
    finally:
        for s in (c1, c2, tls):
            try:
                s.close()
            except Exception:
                pass


# ----------------------------------------------------------------------
# F-09：子进程环境剥离 + 空闲桥回收
# ----------------------------------------------------------------------
def test_f09_child_env_strips_proxy_and_idle_bridges_close(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://user:pw@127.0.0.1:7890")
    monkeypatch.setenv("https_proxy", "http://user:pw@127.0.0.1:7890")
    monkeypatch.setenv("ALL_PROXY", "socks5h://user:pw@127.0.0.1:1080")
    monkeypatch.setenv("NO_PROXY", "localhost")
    monkeypatch.setenv("DY_UPSTREAM_PROXY", "http://user:pw@127.0.0.1:7890")
    monkeypatch.setenv("DY_PROXY_MODE", "upstream")
    env = child_env.clean_child_env(extra={"KEEP": "1"})
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY",
              "all_proxy", "NO_PROXY", "no_proxy", "DY_UPSTREAM_PROXY", "DY_PROXY_MODE"):
        assert k not in env, k
    assert env["KEEP"] == "1"
    import hls_repair
    aux = hls_repair._aux_env()
    assert "HTTP_PROXY" not in aux and "DY_UPSTREAM_PROXY" not in aux

    # 空闲桥应可回收；close_idle_bridges 不影响新桥/活跃引用
    pt.close_all_bridges()
    try:
        u = pt.subprocess_proxy_url("socks5h://bob:pw@127.0.0.1:1")
        assert u.startswith("http://127.0.0.1:")
        pt.close_idle_bridges()
        # 回收后缓存清空
        assert not pt._BRIDGES
    finally:
        pt.close_all_bridges()
