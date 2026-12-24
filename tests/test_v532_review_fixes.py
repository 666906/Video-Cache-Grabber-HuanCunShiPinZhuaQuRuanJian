# -*- coding: utf-8 -*-
"""v5.2.9 增强版修订 6 回归：逐项覆盖两份审查报告（full_review / proxy_review）。

覆盖范围：
- 代理与出站：凭据不进 argv（A1）、SOCKS/本地桥（A2/D1/M4）、B 站媒体直连策略（A3）、
  ProxyRouter 90 秒临时直连与切换清理（C2）、系统/环境代理保留协议与 PAC 提示（C7）
- 网关：并发请求不串行（A4）、HTTP/1.1 keep-alive（A4）、EXT-X-DEFINE 变量不被转义（C1）
- API/MCP/CLI：非回环无令牌拒启与 SSRF/out_dir 限制（B1）、非 ASCII 令牌 401（B2）、
  后台任务查询/取消（B3）、MCP 协议版本协商（C5）、任务默认脱敏（C6）、CLI 代理别名（C3）
- 自动化与配置：并发 RMW 不丢更新（C4）
- 媒体：302 最终 URL+Cookie（M1）、真实 ADTS/ID3 分片修复（M2）、探测缓存指纹与原子取走（M3）、
  ffprobe 配对路径（M5）、损坏 mdat 拒绝（H2）、探流三态（H3）、64 位 MP4 盒（L1）
"""
import concurrent.futures
import http.client
import json
import os
import shutil
import socket
import struct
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
import browser_worker as bw
import hls_repair as hr
import media_validation as mv
import nmre_engine as nmre
import proxy_transport as pt
import proxy_policy
import proxy_router
import safe_stream_gateway as gw
import task_store
import vc_api
import vc_cli
import vc_mcp
import worker_mitm


# ======================================================================
# 通用小工具
# ======================================================================
class _Server:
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


def _http_json(url, method="GET", payload=None, headers=None, timeout=5):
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


# ======================================================================
# A1/A2/D1/M4：代理出站工厂
# ======================================================================
def test_v532_proxy_transport_credentials_never_in_subprocess_argv(monkeypatch):
    try:
        url = pt.subprocess_proxy_url("http://alice:secret@127.0.0.1:7890")
        u = urllib.parse.urlsplit(url)
        assert u.hostname in ("127.0.0.1", "::1")
        assert u.port and u.port > 0
        assert "alice" not in url and "secret" not in url
        child = pt.child_proxy_url("socks5h://bob:pw@127.0.0.1:1080")
        cu = urllib.parse.urlsplit(child)
        assert cu.scheme == "http" and cu.hostname == "127.0.0.1"
        assert "bob" not in child and "pw" not in child
        plain = pt.subprocess_proxy_url("http://127.0.0.1:7891")
        assert plain == "http://127.0.0.1:7891"
        with pytest.raises(ValueError):
            pt.validated_proxy_url("socks4://127.0.0.1:1080")
        with pytest.raises(ValueError):
            pt.subprocess_proxy_url("ftp://127.0.0.1:21")
    finally:
        pt.close_all_bridges()


def test_v532_proxy_transport_strict_ignores_env_and_build_ytdlp_args(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "*")
    opener = pt.build_opener("")
    base_h = pt.make_proxy_handler("")
    assert isinstance(base_h, pt.StrictProxyHandler) and base_h.proxies == {}
    # 空代理时跳过 urllib 默认 ProxyHandler（否则会读取 HTTP_PROXY 环境变量）
    assert not any(isinstance(h, urllib.request.ProxyHandler) and
                   getattr(h, "proxies", None) for h in opener.handlers)
    try:
        args = core.build_ytdlp_args("https://example.com/v", dict(core.DEFAULT_CONFIG),
                                     "/tmp/out", proxy="http://user:pass@127.0.0.1:7890")
        idx = args.index("--proxy")
        proxy_arg = args[idx + 1]
        assert "user" not in proxy_arg and "pass" not in proxy_arg
        assert urllib.parse.urlsplit(proxy_arg).hostname == "127.0.0.1"
        with pytest.raises(ValueError):
            core.build_ytdlp_args("https://example.com/v", dict(core.DEFAULT_CONFIG),
                                  "/tmp/out", proxy="socks4://127.0.0.1:1080")
    finally:
        pt.close_all_bridges()


def test_v532_mitm_upstream_args_no_credentials(monkeypatch):
    class _R:
        url = "http://127.0.0.1:45678"
        port = 45678

        def close(self):
            pass

    for up in ("http://user:secret@127.0.0.1:7890", "socks5://user:secret@127.0.0.1:1080"):
        args, eff, router = worker_mitm.prepare_mitm_args(
            ["--listen-port", "18080"], mode="upstream", upstream=up,
            start_router=lambda _u: _R())
        joined = " ".join(args)
        assert "--upstream-auth" not in args
        assert "secret" not in joined and "user" not in joined
        assert args[-2:] == ["--mode", "upstream:http://127.0.0.1:45678"]
        assert eff == up and router is not None
        router.close()
    with pytest.raises(ValueError):
        worker_mitm.prepare_mitm_args([], mode="upstream", upstream="socks4://127.0.0.1:1080",
                                      start_router=lambda _u: _R())
    with pytest.raises(ValueError):
        worker_mitm.prepare_mitm_args([], mode="upstream", upstream="",
                                      start_router=lambda _u: _R())


def test_v532_bili_policy_media_direct_and_normal_upstream(monkeypatch):
    assert proxy_policy.is_bilibili_host("cdn.bilivideo.com")
    assert proxy_policy.should_use_upstream("https://cdn.bilivideo.com/a.m3u8",
                                            mode="upstream", media=True) is False
    assert proxy_policy.should_use_upstream("https://cdn.bilivideo.com/a.m3u8",
                                            mode="upstream", media=False) is True
    assert proxy_policy.should_use_upstream("https://example.com/a.m3u8",
                                            mode="upstream", media=True) is True
    assert proxy_policy.should_use_upstream("https://cdn.bilivideo.com/a.m3u8",
                                            mode="direct", media=False) is False


def test_v532_proxy_router_ttl_and_switch_clear():
    router = proxy_router.ProxyRouter("", lambda host: True, fallback_direct=True)
    try:
        router.remember_direct("fallback.example")
        st = router.stats()
        assert st["fallback_hosts"] == 1
        assert st["fallback_host_list"] == ["fallback.example"]
        assert st["fallback_ttl"] >= 80
        assert set(("direct", "upstream", "fallback_direct", "upstream_error")) <= set(st)
        router.set_upstream("http://127.0.0.1:7890")
        st2 = router.stats()
        assert st2["fallback_hosts"] == 0 and st2["fallback_direct"] == 0
        assert router.upstream and router.upstream.get("port") == 7890
        router.update_upstream("socks5://127.0.0.1:1080")
        assert router.upstream and router.upstream.get("scheme") == "socks5"
    finally:
        router.close()


def test_v532_system_proxy_socks_and_pac_note(monkeypatch):
    for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(core, "read_system_pac", lambda: "")
    monkeypatch.setattr(core, "read_system_proxy", lambda: (1, "ftp=127.0.0.1:21;socks=127.0.0.1:1080"))
    monkeypatch.setattr(core, "port_listening", lambda port, host=None: int(port) == 1080)
    monkeypatch.setattr(core, "_port_owned_by_our_mitm", lambda port: False)
    monkeypatch.setattr(core, "port_owner", lambda port: "Hiddify")
    info = core._classify_system_proxy(8080)
    assert info["external"] is True
    assert info["scheme"] == "socks5"
    assert info["upstream_url"].startswith("socks5://127.0.0.1:1080")

    monkeypatch.setattr(core, "_classify_system_proxy", lambda port=None: {
        "enabled": False, "server": "", "local": None, "live": False, "ours": False,
        "external": False, "owner": "", "upstream_url": "", "risky": False,
        "stale": False, "scheme": "http", "pac_url": "http://pac.example/proxy.pac",
    })
    det = core.detect_upstream_proxy(8080)
    assert det["pac_url"] == "http://pac.example/proxy.pac"
    assert "PAC" in det["desc"]

    # 环境代理回退保留 socks 协议与账号密码，且本地回环代理需在监听
    monkeypatch.setattr(core, "port_listening", lambda port, host=None: int(port) == 1080)
    monkeypatch.setenv("HTTPS_PROXY", "socks5://user:p%40ss@127.0.0.1:1080")
    det2 = core.detect_upstream_proxy(8080)
    assert det2["url"].startswith("socks5://")
    assert "user:p%40ss@" in det2["url"]
    monkeypatch.setattr(core, "port_listening", lambda port, host=None: False)
    det3 = core.detect_upstream_proxy(8080)
    assert det3["url"] == ""
    monkeypatch.setenv("HTTPS_PROXY", "http://u:p@10.1.2.3:8080")
    det4 = core.detect_upstream_proxy(8080)
    assert det4["url"] == "http://u:p@10.1.2.3:8080"


# ======================================================================
# A4/C1：安全网关并发、keep-alive 与 EXT-X-DEFINE
# ======================================================================
def test_v532_gateway_concurrent_open_and_keepalive():
    barrier = threading.Barrier(4, timeout=4.0)
    seen = []

    class _Up(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):
            seen.append(self.path)
            if self.path.startswith("/seg"):
                if self.path in ("/seg0.ts", "/seg1.ts", "/seg2.ts", "/seg3.ts"):
                    try:
                        barrier.wait()
                    except Exception:
                        self.send_response(504)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                body = ("OK:" + self.path).encode("ascii")
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = b"#EXTM3U\n"
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = _Server(_Up)
    gateway = gw.SafeStreamGateway(srv.base + "/index.m3u8")
    try:
        gateway.start()
        local_urls = [gateway.local_url_for(srv.base + "/seg%d.ts" % i) for i in range(6)]

        def _fetch(u):
            with urllib.request.urlopen(u, timeout=6) as r:
                return r.status, r.read()

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            results = list(ex.map(_fetch, local_urls[:4]))
        assert all(st == 200 for st, _ in results), results
        assert sorted(b.decode() for _, b in results) == sorted("OK:/seg%d.ts" % i for i in range(4))

        # HTTP/1.1 本地 keep-alive：同一连接连续取两个分片
        u0 = urllib.parse.urlsplit(local_urls[4])
        conn = http.client.HTTPConnection(u0.hostname, u0.port, timeout=5)
        try:
            conn.request("GET", u0.path + ("?" + u0.query if u0.query else ""))
            r1 = conn.getresponse()
            d1 = r1.read()
            assert r1.status == 200 and d1 == b"OK:/seg4.ts" and not r1.will_close
            u1 = urllib.parse.urlsplit(local_urls[5])
            conn.request("GET", u1.path + ("?" + u1.query if u1.query else ""))
            r2 = conn.getresponse()
            d2 = r2.read()
            assert r2.status == 200 and d2 == b"OK:/seg5.ts"
        finally:
            conn.close()
    finally:
        gateway.stop()
        srv.close()


def test_v532_gateway_define_variables_not_escaped():
    state = gw._GatewayState("https://cdn.example.com/index.m3u8")
    local = state.local_url("https://cdn.example.com/seg.ts?t={$tk}&x=1")
    assert "{$tk}" in local and "%7B" not in local
    manifest = ('#EXTM3U\n#EXT-X-DEFINE:NAME="tk",VALUE="sign"\n'
                '#EXTINF:2.0,\nseg.ts?t={$tk}\n#EXT-X-ENDLIST\n')
    out = state.rewrite_hls(manifest, "https://cdn.example.com/index.m3u8")
    assert "{$tk}" in out and "%7B" not in out
    assert "/https/cdn.example.com/seg.ts?t={$tk}" in out


# ======================================================================
# API B1/B2/B3/C6
# ======================================================================
def _start_api(tmp_path, monkeypatch, token="", allow_private=False, allow_any_out_dir=False):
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
    srv.vcg_allow_writes = True  # F-07：本组用例覆盖写接口；无 token 默认关闭另有回归
    srv.vcg_allow_private = allow_private
    srv.vcg_allow_any_out_dir = allow_any_out_dir
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    th.start()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    return srv, th, base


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


def test_v532_api_refuses_public_bind_without_token(monkeypatch):
    with pytest.raises(ValueError):
        vc_api.serve(host="0.0.0.0", port=0, token="")
    with pytest.raises(ValueError):
        vc_api.serve(host="::", port=0, token="   ")
    assert vc_api._is_loopback_host("127.0.0.1") is True
    assert vc_api._is_loopback_host("0.0.0.0") is False


def test_v532_api_non_ascii_token_returns_401(tmp_path, monkeypatch):
    srv, th, base = _start_api(tmp_path, monkeypatch, token="令牌ABC")
    try:
        port = srv.server_address[1]
        s = socket.create_connection(("127.0.0.1", port), timeout=4)
        try:
            s.sendall(b"GET /v1/config HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                      b"X-VCG-Token: \xe7\x89\x8c\xe7\x89\x8c\r\nConnection: close\r\n\r\n")
            raw = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                raw += chunk
        finally:
            s.close()
        assert raw.startswith(b"HTTP/1.0 401") or raw.startswith(b"HTTP/1.1 401"), raw[:80]
        st, body = _http_json(base + "/v1/config", headers={"X-VCG-Token": "wrong"})
        assert st == 401 and body.get("ok") is False
    finally:
        _stop_api(srv, th)


def test_v532_api_ssrf_out_dir_and_async_task(tmp_path, monkeypatch):
    async_tasks.reset_tasks()
    srv, th, base = _start_api(tmp_path, monkeypatch)
    try:
        # SSRF：回环/链路本地/私网地址默认拒绝
        for bad in ("http://127.0.0.1:9/a.mp4", "http://169.254.169.254/latest",
                    "http://10.0.0.1/a.mp4", "http://localhost/a.mp4", "http://[::1]/a.mp4"):
            st, body = _http_json(base + "/v1/download", "POST", {"url": bad})
            assert st == 403 and body.get("ok") is False, (bad, st, body)

        # out_dir 默认必须在 link_dir 内
        outside = str(tmp_path / "outside")
        os.makedirs(outside, exist_ok=True)
        st, body = _http_json(base + "/v1/download", "POST",
                              {"url": "https://example.com/v.mp4", "out_dir": outside})
        assert st == 400 and "out_dir" in body.get("error", "")

        # 回环目标显式 opt-in 后可查询到（这里仅验证校验放行到下载层）
        srv.vcg_allow_private = True
        called = {}

        def _fake_sync(url, cfg):
            called["url"] = url
            return True, "ok", str(tmp_path / "links" / "v.mp4")

        monkeypatch.setattr(core, "run_link_download", _fake_sync)
        st, body = _http_json(base + "/v1/download", "POST",
                              {"url": "http://127.0.0.1:9/a.mp4",
                               "out_dir": str(tmp_path / "links" / "sub")})
        assert st == 200 and body.get("ok") is True and called["url"].endswith("/a.mp4")
        srv.vcg_allow_private = False

        # B3 后台任务：立即 202 返回 task_id，可查询、可取消
        started = threading.Event()

        def _fake_slow(url, cfg, cancel_event=None, proc_holder=None):
            started.set()
            deadline = time.time() + 10
            while time.time() < deadline:
                if cancel_event is not None and cancel_event.is_set():
                    return False, "cancelled", ""
                time.sleep(0.03)
            return False, "timeout", ""

        monkeypatch.setattr(core, "run_link_download", _fake_slow)
        t0 = time.time()
        st, body = _http_json(base + "/v1/download", "POST",
                              {"url": "https://example.com/v.mp4?token=SECRET", "async": True})
        took = time.time() - t0
        assert st == 202 and body.get("async") is True and body.get("task_id")
        assert took < 2.0
        tid = body["task_id"]
        assert started.wait(3.0)
        st, rec = _http_json(base + "/v1/tasks/" + tid)
        assert st == 200 and rec.get("ok") is True
        task = rec.get("task") or {}
        assert task.get("task_id") == tid
        assert "SECRET" not in json.dumps(task, ensure_ascii=False)
        assert "?<redacted>" in task.get("source_url", "")
        st, rec_full = _http_json(base + "/v1/tasks/" + tid + "?reveal=1")
        assert st == 200 and "SECRET" in json.dumps(rec_full, ensure_ascii=False)
        st, can = _http_json(base + "/v1/tasks/" + tid + "/cancel", "POST", {})
        assert st == 200 and can.get("ok") is True
        deadline = time.time() + 4
        final = None
        while time.time() < deadline:
            _, cur = _http_json(base + "/v1/tasks/" + tid)
            final = (cur.get("task") or {}).get("status")
            if final == "cancelled":
                break
            time.sleep(0.05)
        assert final == "cancelled"
    finally:
        async_tasks.reset_tasks()
        _stop_api(srv, th)


def test_v532_async_tasks_redaction_and_busy_limit(monkeypatch):
    async_tasks.reset_tasks()
    gate = threading.Event()

    def _fake(url, cfg, cancel_event=None, proc_holder=None):
        gate.wait(2.0)
        return True, "ok", "/home/alice/secret/video.mp4"

    monkeypatch.setattr(core, "run_link_download", _fake)
    try:
        t1 = async_tasks.start_download_task("https://h/a.mp4?token=TOPSECRET", {})
        t2 = async_tasks.start_download_task("https://h/b.mp4?token=XYZ", {})
        with pytest.raises(RuntimeError):
            async_tasks.start_download_task("https://h/c.mp4", {})
        gate.set()
        for t in (t1, t2):
            deadline = time.time() + 3
            while time.time() < deadline:
                cur = async_tasks.get_task(t["task_id"])
                if cur["status"] in ("done", "failed", "cancelled"):
                    break
                time.sleep(0.02)
        rec = async_tasks.get_task(t1["task_id"])
        assert rec["status"] == "done"
        assert "TOPSECRET" not in json.dumps(rec, ensure_ascii=False)
        assert "alice" not in rec["file"]
        full = async_tasks.get_task(t1["task_id"], reveal=True)
        assert "TOPSECRET" in full["source_url"] and full["file"].endswith("video.mp4")
    finally:
        gate.set()
        async_tasks.reset_tasks()


# ======================================================================
# MCP C5/B3/C6 与 CLI C3
# ======================================================================
def _mcp_json(res):
    assert not res.get("isError"), res
    return json.loads(res["content"][0]["text"])


def test_v532_mcp_protocol_version_negotiation():
    m1 = vc_mcp.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                "params": {"protocolVersion": "2025-03-26"}})
    assert m1["result"]["protocolVersion"] == "2025-03-26"
    m2 = vc_mcp.handle_message({"jsonrpc": "2.0", "id": 2, "method": "initialize",
                                "params": {"protocolVersion": "1999-01-01"}})
    assert m2["result"]["protocolVersion"] == vc_mcp.PROTOCOL_VERSION
    assert vc_mcp.PROTOCOL_VERSION in vc_mcp.SUPPORTED_PROTOCOL_VERSIONS


def test_v532_mcp_background_task_query_cancel_and_redact(tmp_path, monkeypatch):
    async_tasks.reset_tasks()
    started = threading.Event()

    def _fake(url, cfg, cancel_event=None, proc_holder=None):
        started.set()
        deadline = time.time() + 8
        while time.time() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                return False, "cancelled", ""
            time.sleep(0.03)
        return False, "timeout", ""

    monkeypatch.setattr(core, "run_link_download", _fake)
    try:
        out = str(tmp_path / "links")
        os.makedirs(out, exist_ok=True)
        res = _mcp_json(vc_mcp.call_tool("vcg_download", {
            "url": "https://example.com/v.mp4?token=SECRET", "out_dir": out, "background": True}))
        assert res["ok"] and res["async"] and res["task_id"]
        tid = res["task_id"]
        assert started.wait(3.0)
        q = _mcp_json(vc_mcp.call_tool("vcg_task", {"task_id": tid}))
        assert q["ok"] and q["task"]["task_id"] == tid
        assert "SECRET" not in json.dumps(q, ensure_ascii=False)
        qfull = _mcp_json(vc_mcp.call_tool("vcg_task", {"task_id": tid, "reveal": True}))
        assert "SECRET" in qfull["task"]["source_url"]
        c = _mcp_json(vc_mcp.call_tool("vcg_task", {"task_id": tid, "cancel": True}))
        assert c["ok"]
        deadline = time.time() + 4
        status = ""
        while time.time() < deadline:
            status = (_mcp_json(vc_mcp.call_tool("vcg_task", {"task_id": tid}))["task"] or {}).get("status", "")
            if status == "cancelled":
                break
            time.sleep(0.05)
        assert status == "cancelled"

        fake_tasks = [{"id": "t1", "url": "https://cdn.example.com/v.m3u8?token=HIDE",
                       "file": r"C:\Users\alice\Videos\v.mp4", "status": "done"}]
        monkeypatch.setattr(task_store, "load_tasks", lambda **kw: list(fake_tasks))
        lst = _mcp_json(vc_mcp.call_tool("vcg_tasks", {"limit": 5}))
        blob = json.dumps(lst, ensure_ascii=False)
        assert "HIDE" not in blob and "alice" not in blob
        lst_full = _mcp_json(vc_mcp.call_tool("vcg_tasks", {"limit": 5, "reveal": True}))
        assert "HIDE" in json.dumps(lst_full, ensure_ascii=False)
    finally:
        async_tasks.reset_tasks()


def test_v532_cli_proxy_mode_aliases_and_invalid_value(monkeypatch, capsys):
    seen = {}

    def _fake_probe(url, cfg, timeout=90):
        seen["cfg"] = dict(cfg)
        return {"title": "t", "formats": []}, ""

    monkeypatch.setattr(vc_cli, "_probe_url", _fake_probe)
    rc = vc_cli.main(["formats", "https://example.com/v", "--proxy-mode", "智能"])
    assert rc == 0
    assert seen["cfg"]["proxy_mode"] == "smart"
    rc2 = vc_cli.main(["formats", "https://example.com/v", "--proxy-mode", "global"])
    assert rc2 == 0 and seen["cfg"]["proxy_mode"] == "upstream"
    rc3 = vc_cli.main(["formats", "https://example.com/v", "--proxy-mode", "direct"])
    assert rc3 == 0 and seen["cfg"]["proxy_mode"] == "direct"
    out = capsys.readouterr()
    rc4 = vc_cli.main(["formats", "https://example.com/v", "--proxy-mode", "bogus"])
    assert rc4 == 2
    assert "代理模式非法" in capsys.readouterr().out or "代理模式非法" in out.out


def test_v532_cli_probe_url_socks_proxy_uses_local_bridge(monkeypatch):
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "resolve_link_proxy",
                        lambda url, cfg: ("socks5://user:pw@127.0.0.1:1080", ""))
    captured = {}

    class _P:
        returncode = 0
        stdout = json.dumps({"title": "x", "formats": []})
        stderr = ""

    def _fake_run(cmd, **kw):
        captured["cmd"] = list(cmd)
        return _P()

    monkeypatch.setattr(subprocess, "run", _fake_run)
    try:
        cfg = dict(core.DEFAULT_CONFIG)
        data, err = vc_cli._probe_url("https://example.com/v", cfg)
        assert err == "" and data
        joined = " ".join(captured["cmd"])
        assert "socks5://" not in joined and "pw" not in joined
        idx = captured["cmd"].index("--proxy")
        assert captured["cmd"][idx + 1].startswith("http://127.0.0.1:")
    finally:
        pt.close_all_bridges()


# ======================================================================
# C4：自动化/配置并发 RMW
# ======================================================================
def test_v532_automation_and_config_concurrent_updates(tmp_path):
    root = str(tmp_path / "auto")
    n = 12

    def _add_sched(i):
        return auto.add_schedule({"url": "https://example.com/%d.mp4" % i,
                                  "at": "2030-01-01 12:00", "repeat": "once"}, root=root)

    with concurrent.futures.ThreadPoolExecutor(max_workers=n) as ex:
        list(ex.map(_add_sched, range(n)))
    assert len(auto.load_schedules(root)) == n

    def _add_q(i):
        return auto.queue_add_item({"url": "https://example.com/q%d.mp4" % i}, root=root)

    with concurrent.futures.ThreadPoolExecutor(max_workers=n) as ex:
        res = list(ex.map(_add_q, range(n)))
    assert all(item for _, item in res)
    assert len(auto.load_queue(root)) == n

    cfg_path = str(tmp_path / "cfg.json")
    core.save_config(dict(core.DEFAULT_CONFIG), path=cfg_path)

    def _bump(_i):
        def _mut(cfg):
            cfg["global_rate_limit_kb"] = int(cfg.get("global_rate_limit_kb") or 0) + 1
        return core.update_config(_mut, path=cfg_path)

    with concurrent.futures.ThreadPoolExecutor(max_workers=n) as ex:
        list(ex.map(_bump, range(n)))
    assert int(core.load_config(cfg_path).get("global_rate_limit_kb") or 0) == n


# ======================================================================
# 媒体：M1/M2/M3/M5/H2/H3/L1
# ======================================================================
def test_v532_fetch_manifest_302_preserves_final_url_and_cookie():
    class _H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.startswith("/start.m3u8"):
                self.send_response(302)
                self.send_header("Location", "/sub/final.m3u8")
                self.send_header("Set-Cookie", "sid=abc123; Path=/sub")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b"#EXTM3U\n#EXTINF:1,\nseg.ts\n#EXT-X-ENDLIST\n"
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = _Server(_H)
    try:
        text, final_url, cookies = nmre.fetch_manifest_with_meta(srv.base + "/start.m3u8")
        assert "#EXTM3U" in text
        assert final_url.endswith("/sub/final.m3u8")
        assert any(c.get("name") == "sid" and c.get("value") == "abc123" for c in cookies)
    finally:
        srv.close()


def test_v532_probe_cache_fingerprint_and_atomic_pop():
    url = "https://cache-test.example.com/%s.m3u8" % time.time_ns()
    hdr_a = {"Cookie": "a=1", "User-Agent": "UA-A"}
    hdr_b = {"Cookie": "b=2", "User-Agent": "UA-A"}
    nmre._probe_cache_put(url, "hls", "#EXTM3U\n", url, cookies=[{"name": "sid", "value": "1"}],
                          headers=hdr_a)
    assert nmre._probe_cache_get(url, headers=hdr_b) is None
    hit = nmre._probe_cache_get(url, headers=hdr_a)
    assert hit and hit["text"].startswith("#EXTM3U")
    got = nmre._probe_cache_get(url, headers=hdr_a, pop=True)
    assert got and got.get("captured_cookies") and got["captured_cookies"][0]["name"] == "sid"
    assert nmre._probe_cache_get(url, headers=hdr_a, pop=True) is None


def test_v532_find_probe_binary_pairs_ffprobe_and_three_state(tmp_path, monkeypatch):
    ff = tmp_path / "ffmpeg.exe"
    fp = tmp_path / "ffprobe.exe"
    ff.write_bytes(b"x")
    fp.write_bytes(b"x")
    # F-10/L3：find_probe_binary 必须先执行 -version 确认真实身份（假文件不再被误认）
    assert mv._probe_binary_identity(str(fp)) == ""
    assert mv.find_probe_binary(str(fp)) == ("", "")

    # 用身份桩覆盖配对逻辑（避免在 Windows 上执行文本伪 exe）；真实身份解析另测
    def fake_ident(p):
        b = os.path.basename(str(p))
        if b == "ffmpeg.exe":
            return "ffmpeg"
        if b == "ffprobe.exe":
            return "ffprobe"
        return ""

    monkeypatch.setattr(mv, "_probe_binary_identity", fake_ident)
    got_ff, got_fp = mv.find_probe_binary(str(fp))
    assert got_ff == str(ff) and got_fp == str(fp)
    only_fp = tmp_path / "only" / "ffprobe"
    only_fp.parent.mkdir()
    only_fp.write_bytes(b"x")
    got_ff2, got_fp2 = mv.find_probe_binary(str(only_fp))
    assert got_ff2 == "" and got_fp2 == ""  # 非标准文件名且无身份识别，不猜测
    assert mv.find_probe_binary(str(tmp_path / "missing-ffmpeg")) == ("", "")
    assert mv.probe_media_with_ffmpeg(str(ff), "") is None

    def _timeout(*a, **k):
        raise subprocess.TimeoutExpired("ffmpeg", 1)

    monkeypatch.setattr(mv.subprocess, "run", _timeout)
    assert mv.probe_media_with_ffmpeg(str(ff), str(fp)) is False


def test_v532_probe_binary_identity_uses_version_output(tmp_path, monkeypatch):
    tool = tmp_path / "avtool"
    probe = tmp_path / "avprobe"
    tool.write_bytes(b"renamed-ffmpeg")
    probe.write_bytes(b"renamed-ffprobe")

    class R:
        def __init__(self, out):
            self.stdout = out
            self.returncode = 0

    def fake_run(cmd, **kw):
        name = os.path.basename(str(cmd[0]))
        if name == "avtool":
            return R("ffmpeg version 7.0 Copyright (c) 2000-2025\n")
        if name == "avprobe":
            return R("ffprobe version 7.0 Copyright (c) 2007-2025\n")
        return R("not a media tool\n")

    monkeypatch.setattr(mv.subprocess, "run", fake_run)
    assert mv._probe_binary_identity(str(tool)) == "ffmpeg"
    assert mv._probe_binary_identity(str(probe)) == "ffprobe"
    assert mv.find_probe_binary(str(tool)) == (str(tool), str(probe))
    assert mv.find_probe_binary(str(probe)) == (str(tool), str(probe))
    assert mv._probe_binary_identity(str(tmp_path / "missing")) == ""


def test_v532_browser_quick_file_rejects_corrupt_mdat():
    ff = shutil.which("ffmpeg") or shutil.which("ffprobe")
    if not ff:
        pytest.skip("no ffmpeg/ffprobe")
    fixtures = os.path.join(os.path.dirname(__file__), "fixtures", "media")
    assert bw._quick_file_ok(os.path.join(fixtures, "corrupt_mdat.mp4"), ".mp4") is False
    valid = os.path.join(fixtures, "valid.mp4")
    if os.path.exists(valid):
        assert bw._quick_file_ok(valid, ".mp4") is True


def test_v532_mp4_64bit_box_accepted():
    fixtures = os.path.join(os.path.dirname(__file__), "fixtures", "media")
    valid = os.path.join(fixtures, "valid.mp4")
    if not os.path.exists(valid):
        pytest.skip("valid.mp4 fixture missing")
    data = open(valid, "rb").read()
    # 找到 mdat 顶层盒并改写成 64 位 largesize 形式
    off = 0
    out = bytearray()
    changed = False
    while off + 8 <= len(data):
        size, typ = struct.unpack(">I4s", data[off:off + 8])
        if size == 1:
            if off + 16 > len(data):
                break
            size = struct.unpack(">Q", data[off + 8:off + 16])[0]
            hdr = 16
        elif size == 0:
            size = len(data) - off
            hdr = 8
        else:
            hdr = 8
        if size < hdr or off + size > len(data):
            break
        if typ == b"mdat" and not changed:
            payload = data[off + hdr:off + size]
            out += struct.pack(">I4sQ", 1, b"mdat", 16 + len(payload)) + payload
            changed = True
        else:
            out += data[off:off + size]
        off += size
    assert changed, "fixture should contain mdat"
    assert mv.validate_mp4_bytes(bytes(out)) is True


_ADTS_CACHE = {}


def _make_adts(path):
    if _ADTS_CACHE.get(str(path)):
        return _ADTS_CACHE[str(path)]
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    r = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                        "-i", "sine=frequency=440:duration=1.5", "-c:a", "aac",
                        "-b:a", "64k", "-f", "adts", str(path)],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    if r.returncode != 0 or not os.path.exists(path):
        return None
    data = open(path, "rb").read()
    frames = []
    i = 0
    while i + 7 <= len(data):
        if data[i] != 0xFF or (data[i + 1] & 0xF6) != 0xF0:
            return None
        fl = ((data[i + 3] & 0x03) << 11) | (data[i + 4] << 3) | (data[i + 5] >> 5)
        if fl < 7 or i + fl > len(data):
            return None
        frames.append(data[i:i + fl])
        i += fl
    if i != len(data) or len(frames) < 4:
        return None
    half = len(frames) // 2
    _ADTS_CACHE[str(path)] = (b"".join(frames[:half]), b"".join(frames[half:]), ffmpeg)
    return _ADTS_CACHE[str(path)]


class _HlsServer(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    files = {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        body = self.files.get(urllib.parse.urlsplit(self.path).path)
        if body is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _serve_hls(files):
    handler = type("_Hls", (_HlsServer,), {"files": dict(files)})
    return _Server(handler)


def test_v532_hls_repair_real_adts_and_id3(tmp_path):
    sample = _make_adts(tmp_path / "aac_source.aac")
    if not sample:
        pytest.skip("ffmpeg/lavfi ADTS not available")
    seg1, seg2, ffmpeg = sample
    manifest = ('#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n'
                '#EXTINF:0.75,\nseg0.ts\n#EXTINF:0.75,\nseg1.ts\n#EXT-X-ENDLIST\n')
    id3 = b"ID3\x04\x00\x00\x00\x00\x00\x04" + b"\x00\x00\x00\x00"

    # 1) 纯 ADTS AAC：无 ffmpeg 应回退原样 .aac；有 ffmpeg 应封装 .m4a
    srv = _serve_hls({"/index.m3u8": manifest.encode(),
                      "/seg0.ts": seg1, "/seg1.ts": seg2})
    try:
        out, err = hr.repair_hls_to_file(srv.base + "/index.m3u8", str(tmp_path / "plain.mp4"),
                                         ffmpeg_path=ffmpeg, work_dir=str(tmp_path / "w1"))
        assert err == "" and out.endswith(".m4a") and os.path.exists(out), (out, err)
        assert mv.validate_mp4_file(out) is True
        if shutil.which("ffprobe"):
            assert mv.probe_media_with_ffmpeg(out, ffmpeg) is True
        out2, err2 = hr.repair_hls_to_file(srv.base + "/index.m3u8", str(tmp_path / "plain2.mp4"),
                                           ffmpeg_path="", work_dir=str(tmp_path / "w2"))
        assert err2 == "" and out2.endswith(".aac") and os.path.exists(out2)
        assert mv.validate_adts_bytes(open(out2, "rb").read()) is True
    finally:
        srv.close()

    # 2) ID3 包装 ADTS：识别为 id3-aac 并剥离标签后封装
    assert hr._segment_media_kind(id3 + seg1) == "id3-aac"
    srv2 = _serve_hls({"/index.m3u8": manifest.encode(),
                       "/seg0.ts": id3 + seg1, "/seg1.ts": id3 + seg2})
    try:
        out3, err3 = hr.repair_hls_to_file(srv2.base + "/index.m3u8", str(tmp_path / "id3.mp4"),
                                           ffmpeg_path=ffmpeg, work_dir=str(tmp_path / "w3"))
        assert err3 == "" and out3.endswith(".m4a") and os.path.exists(out3), (out3, err3)
        assert mv.validate_mp4_file(out3) is True
    finally:
        srv2.close()

    # 3) 混合类型（TS + AAC）必须拒绝
    ts_path = os.path.join(os.path.dirname(__file__), "fixtures", "media", "valid.ts")
    if os.path.exists(ts_path):
        ts_data = open(ts_path, "rb").read()
        n_pk = len(ts_data) // 188
        if n_pk >= 4:
            ts_a = ts_data[:(n_pk // 2) * 188]
            assert hr._segment_media_kind(id3 + ts_a) == "id3-ts"
            srv3 = _serve_hls({"/index.m3u8": manifest.encode(),
                               "/seg0.ts": ts_a, "/seg1.ts": seg2})
            try:
                out4, err4 = hr.repair_hls_to_file(srv3.base + "/index.m3u8",
                                                   str(tmp_path / "mixed.mp4"),
                                                   ffmpeg_path=ffmpeg, work_dir=str(tmp_path / "w4"))
                assert out4 == "" and err4, (out4, err4)
            finally:
                srv3.close()


def test_v532_media_validation_id3_adts_helpers():
    id3 = b"ID3\x03\x00\x00\x00\x00\x00\x02" + b"\x00\x00"
    assert mv.strip_id3v2_bytes(id3 + b"PAYLOAD") == b"PAYLOAD"
    assert mv.strip_id3v2_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x09xx") == b""
    assert mv.validate_adts_bytes(b"\xff\xf1\x50\x80\x00\x1f\xfc") is False
    assert mv.validate_mpeg_audio_bytes(b"\xff\xfb\x90\x64" + b"\x00" * 413) is True