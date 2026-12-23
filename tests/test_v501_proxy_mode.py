# -*- coding: utf-8 -*-
"""v5.0.1 显式代理模式（smart / upstream / direct）回归测试。"""
import base64
import json
import os
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

import app_core as core
import browser_worker as bw
import proxy_policy as pp
import proxy_router as pr
import vc_cli
import worker_mitm


# ======================================================================
# 1. 分流策略
# ======================================================================
def test_proxy_policy_normalize_and_validate():
    assert pp.DEFAULT_PROXY_MODE == "smart"
    for raw, want in (("smart", "smart"), ("智能分流", "smart"), ("auto", "smart"),
                      ("upstream", "upstream"), ("全局", "upstream"), ("all", "upstream"),
                      ("direct", "direct"), ("仅直连", "direct"), ("off", "direct")):
        assert pp.norm_proxy_mode(raw) == want
        assert pp.is_valid_proxy_mode(raw) is True
    assert pp.norm_proxy_mode("nonsense") == "smart"
    assert pp.is_valid_proxy_mode("nonsense") is False


def test_proxy_policy_three_modes_and_local_always_direct():
    domestic = ["https://www.bilibili.com/video/BV1xx", "https://www.douyin.com/video/1",
                "https://v.douyin.com/abc", "https://upos-sz-mirrorcos.bilivideo.com/a.m4s",
                "https://www.baidu.com/", "https://example.gov.cn/a"]
    overseas = ["https://www.youtube.com/watch?v=x", "https://x.com/a/status/1",
                "https://vimeo.com/123", "https://unknown-site.example/v"]
    local = ["http://127.0.0.1:8080/a", "http://localhost/a", "http://192.168.1.2/a",
             "http://nas.local/a", "http://router/a"]
    for u in domestic:
        assert pp.should_use_upstream(url=u, mode="smart") is False, u
        assert pp.should_use_upstream(url=u, mode="upstream") is True, u
        assert pp.should_use_upstream(url=u, mode="direct") is False, u
    for u in overseas:
        assert pp.should_use_upstream(url=u, mode="smart") is True, u
        assert pp.should_use_upstream(url=u, mode="upstream") is True, u
        assert pp.should_use_upstream(url=u, mode="direct") is False, u
    for u in local:
        for mode in pp.PROXY_MODES:
            assert pp.should_use_upstream(url=u, mode=mode) is False, (u, mode)
    assert pp.should_use_upstream(host="www.youtube.com:443", mode="smart") is True
    assert pp.should_use_upstream(host="[::1]:8080", mode="upstream") is False


# ======================================================================
# 辅助服务器：直连目标、回显 TCP、假上游代理
# ======================================================================
class _TargetHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self):
        body = ("DIRECT path=%s host=%s cookie=%s" % (
            self.path, self.headers.get("Host", ""), self.headers.get("Cookie", ""))).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def _start_target():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _TargetHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


class _EchoServer:
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self._stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._echo, args=(c,), daemon=True).start()

    @staticmethod
    def _echo(c):
        try:
            while True:
                d = c.recv(4096)
                if not d:
                    break
                c.sendall(b"ECHO:" + d)
        except OSError:
            pass
        finally:
            try:
                c.close()
            except OSError:
                pass

    def close(self):
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass


class _FakeUpstream:
    """最小 HTTP 代理：记录请求；HTTP 请求返回 VIA-UP，CONNECT 返回 200 后回显。"""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.requests = []
        self._stop = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self._stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(c,), daemon=True).start()

    def _handle(self, c):
        try:
            c.settimeout(5)
            buf = b""
            while b"\r\n\r\n" not in buf:
                d = c.recv(4096)
                if not d:
                    return
                buf += d
            head, rest = buf.split(b"\r\n\r\n", 1)
            text = head.decode("latin-1", "replace")
            self.requests.append(text)
            first = text.split("\r\n", 1)[0]
            if first.startswith("CONNECT "):
                c.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if rest:
                    c.sendall(b"UPCONNECT:" + rest)
                while True:
                    d = c.recv(4096)
                    if not d:
                        break
                    c.sendall(b"UPCONNECT:" + d)
            else:
                body = b"VIA-UP"
                resp = (b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body)) + body
                c.sendall(resp)
        except OSError:
            pass
        finally:
            try:
                c.close()
            except OSError:
                pass

    def close(self):
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass


def _recv_all(sock, timeout=5.0):
    sock.settimeout(timeout)
    out = b""
    while True:
        try:
            d = sock.recv(65536)
        except socket.timeout:
            break
        if not d:
            break
        out += d
    return out


# ======================================================================
# 2. 本地分流代理
# ======================================================================
def test_proxy_router_http_direct_and_upstream_with_auth():
    target, tport = _start_target()
    up = _FakeUpstream()
    router = pr.start_proxy_router(
        f"http://alice:s%40cret@127.0.0.1:{up.port}",
        lambda host: host == "overseas.test")
    try:
        # 国内/本机目标：直连（即使配置了上游、带认证）
        s = socket.create_connection(("127.0.0.1", router.port), timeout=5)
        s.sendall(("GET http://127.0.0.1:%d/direct?x=1 HTTP/1.1\r\n"
                   "Host: 127.0.0.1:%d\r\nCookie: a=b\r\nConnection: keep-alive\r\n\r\n"
                   % (tport, tport)).encode("ascii"))
        raw = _recv_all(s)
        s.close()
        assert b"DIRECT path=/direct?x=1" in raw and b"cookie=a=b" in raw, raw
        assert up.requests == []

        # 海外目标：走上游，带 absolute-form 与 Basic 认证
        s = socket.create_connection(("127.0.0.1", router.port), timeout=5)
        s.sendall(b"GET http://overseas.test:80/v?q=1 HTTP/1.1\r\nHost: overseas.test\r\n"
                  b"Proxy-Connection: keep-alive\r\n\r\n")
        raw = _recv_all(s)
        s.close()
        assert raw.endswith(b"VIA-UP"), raw
        assert len(up.requests) == 1
        expect_auth = "Basic " + base64.b64encode(b"alice:s@cret").decode("ascii")
        assert "GET http://overseas.test:80/v?q=1 HTTP/1.1" in up.requests[0]
        assert "Proxy-Authorization: " + expect_auth in up.requests[0]
    finally:
        router.close()
        up.close()
        target.shutdown()


def test_proxy_router_connect_direct_and_upstream():
    echo = _EchoServer()
    up = _FakeUpstream()
    router = pr.start_proxy_router(
        "http://127.0.0.1:%d" % up.port,
        lambda host: host == "overseas.test")
    try:
        # CONNECT 本机目标 -> 直连
        s = socket.create_connection(("127.0.0.1", router.port), timeout=5)
        s.sendall(("CONNECT 127.0.0.1:%d HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n"
                   % (echo.port, echo.port)).encode("ascii"))
        s.settimeout(5)
        head = b""
        while b"\r\n\r\n" not in head:
            head += s.recv(4096)
        assert b"200 Connection Established" in head
        s.sendall(b"PING")
        assert s.recv(64) == b"ECHO:PING"
        s.close()
        assert up.requests == []

        # CONNECT 海外目标 -> 交给假上游，由上游隧道回显
        s = socket.create_connection(("127.0.0.1", router.port), timeout=5)
        s.sendall(b"CONNECT overseas.test:443 HTTP/1.1\r\nHost: overseas.test:443\r\n\r\n")
        s.settimeout(5)
        head = b""
        while b"\r\n\r\n" not in head:
            head += s.recv(4096)
        assert b"200 Connection Established" in head
        s.sendall(b"HI")
        got = b""
        while len(got) < len(b"UPCONNECT:HI"):
            got += s.recv(64)
        assert got == b"UPCONNECT:HI"
        s.close()
        assert up.requests and up.requests[0].startswith("CONNECT overseas.test:443 HTTP/1.1")
    finally:
        router.close()
        up.close()
        echo.close()


def test_proxy_router_without_upstream_is_always_direct_and_bad_upstream_rejected():
    target, tport = _start_target()
    router = pr.start_proxy_router("", lambda host: True)
    try:
        s = socket.create_connection(("127.0.0.1", router.port), timeout=5)
        s.sendall(("GET http://127.0.0.1:%d/noup HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n"
                   % (tport, tport)).encode("ascii"))
        raw = _recv_all(s)
        s.close()
        assert b"DIRECT path=/noup" in raw
    finally:
        router.close()
        target.shutdown()
    with pytest.raises(ValueError):
        pr.ProxyRouter("ftp://127.0.0.1:21", lambda h: True)
    # v5.0.3：socks5 上游已支持（不再拒绝）
    socks_router = pr.ProxyRouter("socks5://127.0.0.1:1080", lambda h: True)
    assert socks_router.upstream["scheme"] == "socks5"
    socks_router.close()


# ======================================================================
# 3. worker_mitm 参数与路由文件
# ======================================================================
class _FakeRouter:
    url = "http://127.0.0.1:45678"
    port = 45678

    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def test_prepare_mitm_args_three_modes():
    base = ["--listen-host", "127.0.0.1", "--listen-port", "18080",
            "--mode", "upstream:http://stale:1"]
    # direct：剥离旧 upstream，不加 --mode
    args, eff, router = worker_mitm.prepare_mitm_args(base, "direct", "http://up:7890")
    assert args == ["--listen-host", "127.0.0.1", "--listen-port", "18080"]
    assert eff == "" and router is None

    # upstream：直接指向上游；带认证时把 user:pass@ 拆到 --upstream-auth（mitmproxy 不接受地址内凭据）
    args, eff, router = worker_mitm.prepare_mitm_args(base, "upstream", "http://up:7890")
    assert args[-2:] == ["--mode", "upstream:http://up:7890"]
    assert eff == "http://up:7890" and router is None
    args2, eff2, router2 = worker_mitm.prepare_mitm_args(base, "upstream", "http://alice:s%40cret@127.0.0.1:7890")
    assert args2[-4:] == ["--mode", "upstream:http://127.0.0.1:7890", "--upstream-auth", "alice:s@cret"]
    assert eff2 == "http://alice:s%40cret@127.0.0.1:7890" and router2 is None

    # smart：mitmproxy 指向内置分流器，而不是直达上游
    holder = {}

    def fake_start(up):
        holder["up"] = up
        return _FakeRouter()

    args, eff, router = worker_mitm.prepare_mitm_args(base, "smart", "http://up:7890",
                                                      start_router=fake_start)
    assert args[-2:] == ["--mode", "upstream:http://127.0.0.1:45678"]
    assert eff == "http://up:7890"
    assert router is not None and holder["up"] == "http://up:7890"
    assert "upstream:http://stale:1" not in args

    # 没有上游时 smart/direct 一样直连；upstream 必须明确拒绝（v5.0.3：不再静默直连）
    for m in ("smart", "direct"):
        args, eff, router = worker_mitm.prepare_mitm_args(base, m, "")
        assert "--mode" not in args and eff == "" and router is None
    with pytest.raises(ValueError):
        worker_mitm.prepare_mitm_args(base, "upstream", "")


# ======================================================================
# 4. app_core 配置 / 环境 / 状态识别
# ======================================================================
def test_v501_defaults_validation_and_env(tmp_path, monkeypatch):
    assert core.APP_VERSION == "5.2.7"
    d = core.DEFAULT_CONFIG
    assert d["proxy_mode"] == "smart"
    assert core.validate_config(dict(d)) == []
    bad = dict(d)
    bad["proxy_mode"] = "nonsense"
    assert any("代理模式" in e for e in core.validate_config(bad))

    cfg_dir = tmp_path / "direct"
    cfg_dir.mkdir()
    cfg = dict(d)
    cfg["proxy_mode"] = "direct"
    env = core._worker_env("", "http://up:7890", cfg)
    assert env["DY_PROXY_MODE"] == "direct" and env["DY_UPSTREAM_PROXY"] == ""

    cfg["proxy_mode"] = "smart"
    env = core._worker_env("", "http://up:7890", cfg)
    assert env["DY_PROXY_MODE"] == "smart" and env["DY_UPSTREAM_PROXY"] == "http://up:7890"

    p = tmp_path / "cfg.json"
    core.save_config(cfg, str(p))
    loaded = core.load_config(str(p))
    assert loaded["proxy_mode"] == "smart"
    raw = json.loads(open(p, encoding="utf-8").read())
    assert raw["proxy_mode"] == "smart"
    raw["proxy_mode"] = "全局"
    open(p, "w", encoding="utf-8").write(json.dumps(raw, ensure_ascii=False))
    assert core.load_config(str(p))["proxy_mode"] == "upstream"


def test_launch_mitm_worker_lets_worker_decide_mode_and_passes_env(tmp_path, monkeypatch):
    logs = tmp_path / "logs"; logs.mkdir()
    out = tmp_path / "mitm.out"; out.write_bytes(b"")
    err = tmp_path / "mitm.err"; err.write_bytes(b"")
    captured = {}

    class FakeProc:
        pid = 4242

        def poll(self):
            return None

    def fake_spawn(cmd, **kw):
        captured["cmd"] = list(cmd)
        captured["env"] = dict(kw.get("env") or {})
        return FakeProc()

    monkeypatch.setattr(core, "PYTHON", "python-stub")
    monkeypatch.setattr(core, "WORKER_MITM", str(tmp_path / "worker_mitm.py"))
    monkeypatch.setattr(core, "ADDON", str(tmp_path / "capture_addon.py"))
    monkeypatch.setattr(core, "MITM_CONF", str(tmp_path / "mitmproxy"))
    monkeypatch.setattr(core, "LOGS_DIR", str(logs))
    monkeypatch.setattr(core, "MITM_OUT", str(out))
    monkeypatch.setattr(core, "MITM_ERR", str(err))
    monkeypatch.setattr(core, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(core, "_spawn_process", fake_spawn)
    monkeypatch.setattr(core, "port_listening", lambda p: True)
    monkeypatch.setattr(core, "_pid_listening_on", lambda p: 4242)

    cfg = dict(core.DEFAULT_CONFIG)
    cfg["port"] = 18080
    cfg["save_dir"] = str(tmp_path)
    cfg["proxy_mode"] = "smart"
    ok, msg, proc = core._launch_mitm_worker(cfg, "http://up:7890", lambda s: None)
    assert ok and msg == "" and proc is not None
    assert "--mode" not in captured["cmd"]
    assert captured["env"]["DY_PROXY_MODE"] == "smart"
    assert captured["env"]["DY_UPSTREAM_PROXY"] == "http://up:7890"

    captured.clear()
    cfg["proxy_mode"] = "direct"
    ok, msg, proc = core._launch_mitm_worker(cfg, "http://up:7890", lambda s: None)
    assert ok
    assert "--mode" not in captured["cmd"]
    assert captured["env"]["DY_PROXY_MODE"] == "direct"
    assert captured["env"]["DY_UPSTREAM_PROXY"] == ""


def _fake_psutil(pid, port, cmd):
    class Conn:
        status = "LISTEN"
        laddr = SimpleNamespace(port=port)
        pid = 123

    class Proc:
        def __init__(self, p):
            pass

        def cmdline(self):
            return list(cmd)

    return SimpleNamespace(CONN_LISTEN="LISTEN", net_connections=lambda kind="tcp": [Conn()], Process=Proc)


def test_active_mitm_state_route_file_and_refresh_decisions(tmp_path, monkeypatch):
    route = tmp_path / "mitm_route.json"
    fb = tmp_path / "fallback.json"
    monkeypatch.setattr(core, "MITM_ROUTE", str(route))
    monkeypatch.setattr(core, "UPSTREAM_FALLBACK", str(fb))
    monkeypatch.setattr(core, "psutil", _fake_psutil(123, 18080, ["python", "worker_mitm.py", "--listen-port", "18080"]))
    monkeypatch.setattr(core, "snapshot", lambda cfg: {"running": True})
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": "http://up:7890"})

    # 无路由文件、旧式命令行无 upstream：无法判断模式，但上游为空
    st = core.active_mitm_state(18080)
    assert st == {"upstream": "", "mode": "", "router_port": 0}

    route.write_text(json.dumps({"pid": 123, "mode": "smart", "upstream": "http://up:7890",
                                 "router_port": 5555, "port": 18080}), encoding="utf-8")
    st = core.active_mitm_state(18080)
    assert st["mode"] == "smart" and st["upstream"] == "http://up:7890" and st["router_port"] == 5555

    cfg = {"port": 18080, "proxy_mode": "smart"}
    assert core.upstream_needs_refresh(cfg) is False
    assert core.upstream_needs_refresh({"port": 18080, "proxy_mode": "direct"}) is True
    assert core.upstream_needs_refresh({"port": 18080, "proxy_mode": "upstream"}) is True

    # PID 不匹配的残留路由文件必须忽略
    route.write_text(json.dumps({"pid": 999, "mode": "smart", "upstream": "http://up:7890",
                                 "router_port": 5555, "port": 18080}), encoding="utf-8")
    assert core.active_mitm_state(18080)["mode"] == ""

    # 智能分流回退直连时不应反复报刷新（模式仍相同）
    route.write_text(json.dumps({"pid": 123, "mode": "smart", "upstream": "",
                                 "router_port": 0, "port": 18080}), encoding="utf-8")
    fb.write_text(json.dumps({"desired": "http://up:7890", "chosen": ""}), encoding="utf-8")
    assert core.upstream_needs_refresh({"port": 18080, "proxy_mode": "smart"}) is False
    # v5.0.2：全部走上游模式绝不允许“回退直连”状态存在，必须触发刷新（停掉直连服务并提示）
    route.write_text(json.dumps({"pid": 123, "mode": "upstream", "upstream": "",
                                 "router_port": 0, "port": 18080}), encoding="utf-8")
    assert core.upstream_needs_refresh({"port": 18080, "proxy_mode": "upstream"}) is True
    # 即使当前完全检测不到外部代理，全局模式下的直连服务也必须被刷新停掉，不能当作正常
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": ""})
    assert core.upstream_needs_refresh({"port": 18080, "proxy_mode": "upstream"}) is True
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": "http://up:7890"})
    # direct 模式下即使系统有上游也期望直连
    route.write_text(json.dumps({"pid": 123, "mode": "direct", "upstream": "",
                                 "router_port": 0, "port": 18080}), encoding="utf-8")
    assert core.upstream_needs_refresh({"port": 18080, "proxy_mode": "direct"}) is False


def test_refresh_capture_upstream_hot_switches_mode_without_new_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "UPSTREAM_FALLBACK", str(tmp_path / "fb.json"))
    monkeypatch.setattr(core, "MITM_ROUTE", str(tmp_path / "route.json"))
    up_url = "http://up:7890"
    state = {"mode": "upstream", "upstream": up_url, "router_port": 0}
    launches = []
    workers = []
    killed = []
    logs = []

    monkeypatch.setattr(core, "snapshot", lambda cfg: {
        "running": True, "mitm_pids": [111], "browser_worker_pids": [222],
        "watchdog_pids": [], "douyin_watcher_pids": [],
    })
    monkeypatch.setattr(core, "active_mitm_state", lambda port: dict(state))
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": up_url})
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "_kill_pids", lambda pids, timeout=3.0: killed.extend(pids))
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)
    monkeypatch.setattr(core, "ensure_ca_trusted", lambda log=None: (True, ""))
    monkeypatch.setattr(core, "_cleanup_proxy", lambda *a, **k: None)

    def fake_launch(cfg, up, log):
        launches.append((cfg.get("proxy_mode"), up))
        return True, "", None

    monkeypatch.setattr(core, "_launch_mitm_worker", fake_launch)
    monkeypatch.setattr(core, "test_proxy_https", lambda port, *a, **k: (True, "ok"))
    monkeypatch.setattr(core, "test_overseas_through_proxy", lambda port, *a, **k: (True, "overseas ok"))
    monkeypatch.setattr(core, "start_browser_worker", lambda cfg, upstream, log=None: (workers.append(upstream) or (True, "")))
    monkeypatch.setattr(core, "ensure_bili_watcher", lambda *a, **k: (True, ""))

    base = dict(core.DEFAULT_CONFIG)
    base.update({"port": 18080, "save_dir": str(tmp_path), "browser_capture": False,
                 "bili_capture": False, "use_watchdog": False})
    # 上游模式 -> 仅直连：只启动一个 direct 实例，且不再传入旧上游
    cfg_direct = dict(base, proxy_mode="direct")
    ok, msg = core.refresh_capture_upstream(cfg_direct, logs.append)
    assert ok is True and launches == [("direct", "")]
    assert workers and workers[-1]["url"] == ""
    assert 111 in killed and 222 in killed
    assert any("切换" in s for s in logs)

    # 仅直连 -> 智能分流：重新启用分流器并恢复上游
    launches.clear(); workers.clear(); killed.clear()
    state.update({"mode": "direct", "upstream": ""})
    cfg_smart = dict(base, proxy_mode="smart")
    ok, msg = core.refresh_capture_upstream(cfg_smart, logs.append)
    assert ok is True and launches == [("smart", up_url)]
    assert workers and workers[-1]["url"] == up_url


def test_link_proxy_policy_respects_mode_and_monkeypatch_compat(monkeypatch):
    url_yt = "https://www.youtube.com/watch?v=x"
    url_bili = "https://www.bilibili.com/video/BV1xx"
    assert core._link_should_use_upstream(url_yt, {"proxy_mode": "smart"}) is True
    assert core._link_should_use_upstream(url_bili, {"proxy_mode": "smart"}) is False
    assert core._link_should_use_upstream(url_bili, {"proxy_mode": "upstream"}) is True
    assert core._link_should_use_upstream(url_yt, {"proxy_mode": "direct"}) is False
    # 旧测试把函数替换为单参数 lambda 时不能抛 TypeError
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    assert core._link_should_use_upstream(url_yt, {"proxy_mode": "smart"}) is False


# ======================================================================
# 5. browser_worker 三档选择
# ======================================================================
def test_browser_worker_proxy_helpers_follow_mode(monkeypatch):
    monkeypatch.setattr(bw, "UPSTREAM", "http://up:7890")
    monkeypatch.setattr(bw, "_SAFE_MODE", False)

    monkeypatch.setattr(bw, "PROXY_MODE", "smart")
    assert bw._proxy_for_request("https://www.youtube.com/watch?v=1") == "http://up:7890"
    assert bw._proxy_for_request("https://www.bilibili.com/video/BV1xx") == ""
    assert bw._proxy_for_request("https://www.douyin.com/video/1") == ""
    assert bw._proxy_for_request("http://127.0.0.1:18080/x.mp4") == ""
    assert bw._proxy_for_media_url("https://upos-sz-mirrorcos.bilivideo.com/x.m4s") == ""
    assert bw._proxy_for_media_url("https://rr1---sn.googlevideo.com/videoplayback") == "http://up:7890"

    monkeypatch.setattr(bw, "PROXY_MODE", "upstream")
    assert bw._proxy_for_request("https://www.youtube.com/watch?v=1") == "http://up:7890"
    assert bw._proxy_for_request("https://www.bilibili.com/video/BV1xx") == "http://up:7890"
    assert bw._proxy_for_request("https://www.baidu.com/") == "http://up:7890"
    assert bw._proxy_for_request("http://127.0.0.1:18080/x") == ""
    assert bw._proxy_for_request("http://192.168.1.2/x") == ""
    assert bw._proxy_for_media_url("https://upos-sz-mirrorcos.bilivideo.com/x.m4s") == ""
    # 安全模式 B站页面仍直连
    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    assert bw._proxy_for_request("https://www.bilibili.com/video/BV1xx") == ""
    assert bw._proxy_for_request("https://www.youtube.com/watch?v=1") == "http://up:7890"
    monkeypatch.setattr(bw, "_SAFE_MODE", False)

    monkeypatch.setattr(bw, "PROXY_MODE", "direct")
    assert bw._proxy_for_request("https://www.youtube.com/watch?v=1") == ""
    assert bw._proxy_for_media_url("https://rr1---sn.googlevideo.com/videoplayback") == ""


# ======================================================================
# 6. CLI 与 GUI 接入
# ======================================================================
def test_cli_proxy_mode_flag_and_explicit_empty_proxy(monkeypatch, tmp_path, capsys):
    def _ns(**kw):
        base = dict(out=str(tmp_path), quality="", codec="", custom_format="", format="",
                    playlist=False, live_minutes=None, proxy_mode="")
        base.update(kw)
        return SimpleNamespace(**base)

    assert vc_cli._build_cfg(_ns(proxy_mode="direct"))["proxy_mode"] == "direct"
    assert vc_cli._build_cfg(_ns(proxy_mode="global"))["proxy_mode"] == "upstream"
    with pytest.raises(ValueError):
        vc_cli._build_cfg(_ns(proxy_mode="bogus"))

    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = list(cmd)
        seen["env"] = dict(kw.get("env") or {})
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("HTTPS_PROXY", "http://env-proxy:9")
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": "http://up:7890"})

    cfg = dict(core.DEFAULT_CONFIG); cfg["proxy_mode"] = "direct"
    data, err = vc_cli._probe_url("https://www.youtube.com/watch?v=1", cfg)
    assert err == "" and data == {}
    assert seen["cmd"][seen["cmd"].index("--proxy") + 1] == ""
    assert "HTTPS_PROXY" not in seen["env"]

    cfg["proxy_mode"] = "smart"
    vc_cli._probe_url("https://www.youtube.com/watch?v=1", cfg)
    assert seen["cmd"][seen["cmd"].index("--proxy") + 1] == "http://up:7890"
    cfg["proxy_mode"] = "direct"
    vc_cli._probe_url("https://www.bilibili.com/video/BV1xx", cfg)
    assert seen["cmd"][seen["cmd"].index("--proxy") + 1] == ""


def test_capture_addon_probe_follows_proxy_mode(monkeypatch):
    import capture_addon as ca
    monkeypatch.setenv("DY_UPSTREAM_PROXY", "http://up:7890")
    monkeypatch.setenv("DY_PROXY_MODE", "smart")
    assert ca._probe_proxy_for("https://www.douyin.com/aweme/v1/play/?video_id=1") == ""
    assert ca._probe_proxy_for("https://v26-web.douyinvod.com/abc/video.mp4") == ""
    assert ca._probe_proxy_for("https://rr1---sn.googlevideo.com/videoplayback") == "http://up:7890"
    assert ca._opener_for("https://www.douyin.com/x") is ca._DIRECT_OPENER
    assert ca._opener_for("https://rr1---sn.googlevideo.com/x") is not ca._DIRECT_OPENER
    monkeypatch.setenv("DY_PROXY_MODE", "upstream")
    assert ca._probe_proxy_for("https://www.douyin.com/x") == "http://up:7890"
    # B站官方 CDN 在全部走上游模式下也保持直连保护
    assert ca._probe_proxy_for("https://upos-sz-mirrorcos.bilivideo.com/x.m4s") == ""
    assert ca._opener_for("https://upos-sz-mirrorcos.bilivideo.com/x.m4s") is ca._DIRECT_OPENER
    monkeypatch.setenv("DY_PROXY_MODE", "direct")
    assert ca._probe_proxy_for("https://www.youtube.com/watch?v=1") == ""
    monkeypatch.setenv("DY_UPSTREAM_PROXY", "")
    assert ca._opener_for("https://www.youtube.com/watch?v=1") is ca._DIRECT_OPENER


def test_snapshot_direct_mode_ignores_system_proxy(monkeypatch):
    fake = SimpleNamespace(
        CONN_LISTEN="LISTEN",
        process_iter=lambda attrs=None: [],
        net_connections=lambda kind="tcp": [],
    )
    monkeypatch.setattr(core, "psutil", fake)
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "detect_browsers", lambda: {})
    monkeypatch.setattr(core, "get_bili_runtime", lambda cfg: {})
    monkeypatch.setattr(core, "_classify_system_proxy", lambda port: {
        "enabled": True, "server": "127.0.0.1:12334", "external": True, "owner": "Hiddify",
        "local": ("127.0.0.1", 12334), "upstream_url": "http://127.0.0.1:12334", "risky": False,
    })
    cfg = dict(core.DEFAULT_CONFIG); cfg["port"] = 18080
    cfg["proxy_mode"] = "direct"
    snap = core.snapshot(cfg)
    assert snap["proxy_mode"] == "direct"
    assert snap["upstream"]["url"] == "" and snap["upstream"].get("direct") is True
    cfg["proxy_mode"] = "smart"
    snap2 = core.snapshot(cfg)
    assert snap2["upstream"]["url"] == "http://127.0.0.1:12334"


def test_gui_settings_proxy_mode_wiring():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "douyin_helper.py")
    src = open(path, encoding="utf-8").read()
    assert "self.cmb_proxy_mode = QComboBox()" in src
    assert '"smart", "智能分流"' in src
    assert '"proxy_mode": (self.cmb_proxy_mode.currentData()' in src
    assert '"capture_mode", "proxy_mode")' in src
    assert 'norm_proxy_mode(d.get("proxy_mode"' in src
    assert '"advanced_features"' in src and 'core.FEATURE_FLAG_HELP' in src and 'FEATURE_FLAG_HELP' in open(path.replace("douyin_helper.py", "app_core.py"), encoding="utf-8").read()