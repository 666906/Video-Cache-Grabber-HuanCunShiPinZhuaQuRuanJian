# -*- coding: utf-8 -*-
"""v5.0.3 修复回归：
  · 抖音桌面端/浏览器链路重复下载与可见 .part 残留
  · 代理模式健康检查、账号凭据脱敏、旧 fallback 文件迁移
  · 设置应用失败回滚、内置 router 识别、socks5 上游支持
"""
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

import app_core as core
import browser_worker as bw
import proxy_policy as pp
import proxy_router as pr
import vc_cli
import worker_mitm


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else str(data).encode("utf-8"))


# ----------------------------------------------------------------------
# 1. 抖音重复下载 / .part 清理
# ----------------------------------------------------------------------
def test_v503_douyin_wait_extends_while_desktop_active_and_cleans_partial(tmp_path, monkeypatch):
    out = tmp_path / "out"; out.mkdir()
    root = tmp_path / "root"; root.mkdir()
    autolog = root / "auto_log.jsonl"
    monkeypatch.setattr(bw, "OUT", str(out))
    monkeypatch.setattr(bw, "ROOT", str(root))
    monkeypatch.setattr(bw, "AUTOLOG", str(autolog))
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_DOUYIN_WAIT_SEC", 1.0)
    monkeypatch.setattr(bw, "_DOUYIN_WAIT_MAX_SEC", 60.0)

    aid = "7718106415562296585"
    hidden = out / (".%s.part" % aid)
    _write(hidden, b"x" * 1024)
    visible = out / ("归墟_%s.mp4.part" % aid[-8:])
    _write(visible, b"x" * 1024)
    visible2 = out / ("归墟_%s.f137.mp4.part" % aid[-8:])
    _write(visible2, b"x" * 1024)
    assert bw._douyin_desktop_activity(aid) == "active"

    def finish_desktop_save():
        time.sleep(2.2)
        try:
            hidden.unlink()
        except OSError:
            pass
        _write(out / ("归墟_%s.mp4" % aid[-8:]), b"v" * (60 * 1024))

    t = threading.Thread(target=finish_desktop_save)
    t.start()
    t0 = time.time()
    fp = bw._wait_douyin_desktop_save({"key": "dy:" + aid, "title": "归墟"}, timeout=1.0)
    elapsed = time.time() - t0
    t.join(timeout=5)
    assert fp and os.path.isfile(fp)
    assert elapsed >= 2.0, "桌面端仍在下载时应自动延长等待，而不是固定 1 秒后提前开下"
    assert not visible.exists() and not visible2.exists()
    assert hidden.exists() is False


def test_v503_douyin_desktop_activity_states(tmp_path, monkeypatch):
    out = tmp_path / "out"; out.mkdir()
    root = tmp_path / "root"; root.mkdir()
    autolog = root / "auto_log.jsonl"
    monkeypatch.setattr(bw, "OUT", str(out))
    monkeypatch.setattr(bw, "ROOT", str(root))
    monkeypatch.setattr(bw, "AUTOLOG", str(autolog))
    aid = "7718106415562296585"
    hidden = out / (".%s.part" % aid)
    _write(hidden, b"x")
    assert bw._douyin_desktop_activity(aid) == "active"
    hidden.unlink()
    _write(autolog, json.dumps({"event": "saved", "aweme_id": aid, "ts": time.time()}) + "\n")
    assert bw._douyin_desktop_activity(aid) == "inactive"
    _write(autolog, json.dumps({"event": "fresh-h264", "aweme_id": aid, "ts": time.time()}) + "\n")
    assert bw._douyin_desktop_activity(aid) == "active"
    _write(autolog, json.dumps({"event": "fresh-h264", "aweme_id": aid, "ts": time.time() - 1000}) + "\n")
    assert bw._douyin_desktop_activity(aid) == "inactive"
    # 其它视频的活跃记录不影响当前视频
    _write(autolog, json.dumps({"event": "fresh-h264", "aweme_id": "999999999999999999", "ts": time.time()}) + "\n")
    assert bw._douyin_desktop_activity(aid) == "inactive"


def test_v503_stale_output_partials_cleanup_keeps_hidden_and_other_files(tmp_path, monkeypatch):
    out = tmp_path / "out"; out.mkdir()
    root = tmp_path / "root"; root.mkdir()
    monkeypatch.setattr(bw, "OUT", str(out))
    monkeypatch.setattr(bw, "ROOT", str(root))
    monkeypatch.setattr(bw, "_now_t", lambda: "00:00:00")
    logs = []
    monkeypatch.setattr(bw, "_log", lambda d: logs.append(d))
    # 保存目录里所有可见 .part/.ytdl 都可能是用户上次未完成、可续传的任务，启动清理绝不能删除。
    keep = [out / "done.mp4", out / ".7718106415562296585.part", out / "notes.txt",
            out / "a_12345678.mp4.part", out / "b.ytdl", out / "c.tmp",
            out / "d.mp4.part-frag2", out / "e.temp.123"]
    for p in keep:
        _write(p, b"keep")
    # 只有本模块内部临时目录里的 ytstream_*.part 才能被启动清理。
    yt = root / "ytstream_abc_1_v.part"
    _write(yt, b"bad")
    removed = bw._cleanup_stale_output_partials()
    assert removed == [yt.name]
    for p in keep:
        assert p.exists(), str(p)
    assert not yt.exists()
    assert logs and logs[-1]["event"] == "stale-parts-cleaned"


# ----------------------------------------------------------------------
# 2. 按模式的健康检查 / 回滚 / 状态 fail-safe
# ----------------------------------------------------------------------
def test_v503_health_check_uses_mode_specific_probe(monkeypatch):
    calls = {"dom": 0, "foreign": 0}
    monkeypatch.setattr(core, "test_proxy_https", lambda port, *a, **k: (calls.__setitem__("dom", calls["dom"] + 1) or (True, "dom ok")))
    foreign_ok = {"v": True}
    monkeypatch.setattr(core, "test_overseas_through_proxy",
                        lambda port, *a, **k: (calls.__setitem__("foreign", calls["foreign"] + 1) or (foreign_ok["v"], "foreign ok" if foreign_ok["v"] else "foreign fail")))

    ok, msg = core._check_capture_proxy_health(18080, "upstream", "http://up:7890")
    assert ok and calls == {"dom": 0, "foreign": 1}, "全部走上游模式不能再用百度做门槛"

    calls.update(dom=0, foreign=0)
    assert core._check_capture_proxy_health(18080, "upstream", "")[0] is False
    assert calls == {"dom": 0, "foreign": 0}

    calls.update(dom=0, foreign=0)
    ok, msg = core._check_capture_proxy_health(18080, "smart", "http://up:7890")
    assert ok and calls == {"dom": 1, "foreign": 1}

    calls.update(dom=0, foreign=0)
    foreign_ok["v"] = False
    ok, msg = core._check_capture_proxy_health(18080, "smart", "http://up:7890")
    assert ok is False and "上游不可用" in msg and calls == {"dom": 1, "foreign": 1}

    calls.update(dom=0, foreign=0)
    ok, msg = core._check_capture_proxy_health(18080, "direct", "http://up:7890")
    assert ok and calls == {"dom": 1, "foreign": 0}


def test_v503_restart_capture_rolls_back_or_restores_plain(monkeypatch):
    monkeypatch.setattr(core, "shutdown_requested", lambda: False)
    monkeypatch.setattr(core, "stop_capture", lambda *a, **k: None)
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda k, p: False)
    monkeypatch.setattr(core, "selected_browsers", lambda cfg: [])
    old_cfg = dict(core.DEFAULT_CONFIG, proxy_mode="smart")
    new_cfg = dict(core.DEFAULT_CONFIG, proxy_mode="upstream")

    starts = []
    cleanup = []

    def fake_start(cfg, log):
        starts.append(cfg.get("proxy_mode"))
        return (False, "new failed") if cfg.get("proxy_mode") == "upstream" else (True, "restored")

    monkeypatch.setattr(core, "start_capture", fake_start)
    monkeypatch.setattr(core, "_cleanup_proxy", lambda *a, **k: cleanup.append(1))
    ok, msg = core.restart_capture_for_settings(old_cfg, new_cfg, lambda s: None)
    assert ok is False and "已自动恢复原设置" in msg
    assert starts == ["upstream", "smart"] and cleanup == []

    starts.clear(); cleanup.clear()
    monkeypatch.setattr(core, "start_capture", lambda cfg, log: (starts.append(cfg.get("proxy_mode")) or (False, "all failed")))
    ok, msg = core.restart_capture_for_settings(old_cfg, new_cfg, lambda s: None)
    assert ok is False and "已恢复普通联网" in msg
    assert starts == ["upstream", "smart"] and cleanup == [1]


def test_v503_active_state_none_and_internal_router_fail_safe(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "snapshot", lambda cfg: {"running": True})
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": "http://up:7890"})
    monkeypatch.setattr(core, "active_mitm_state", lambda port: None)
    assert core.upstream_needs_refresh({"port": 18080, "proxy_mode": "smart"}) is True

    rport = 45678

    class Conn:
        status = "LISTEN"
        pid = 123

        def __init__(self, p):
            self.laddr = SimpleNamespace(port=p)

    class Proc:
        def __init__(self, p):
            pass

        def cmdline(self):
            return ["python", "worker_mitm.py", "--listen-port", "18080",
                    "--mode", "upstream:http://127.0.0.1:%d" % rport]

    fake_ps = SimpleNamespace(CONN_LISTEN="LISTEN",
                              net_connections=lambda kind="tcp": [Conn(18080), Conn(rport)],
                              Process=Proc)
    monkeypatch.setattr(core, "psutil", fake_ps)
    monkeypatch.setattr(core, "MITM_ROUTE", str(tmp_path / "no_route.json"))
    core.upstream_needs_refresh  # keep reference (monkeypatched above only in this test)
    # 恢复真实 upstream_needs_refresh 内调用的 active_mitm_state 绑定
    monkeypatch.undo()
    # 重新设置必要桩后直接验证内部 router 识别
    monkeypatch.setattr(core, "psutil", fake_ps)
    monkeypatch.setattr(core, "MITM_ROUTE", str(tmp_path / "no_route.json"))
    st = core.active_mitm_state(18080)
    assert st["mode"] == "smart" and st["router_port"] == rport and st["upstream"] == ""
    assert st["upstream_unknown"] is True


def test_v503_refresh_does_not_early_return_for_unknown_internal_router(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "snapshot", lambda cfg: {"running": True, "mitm_pids": [], "browser_worker_pids": [],
                                                       "watchdog_pids": [], "douyin_watcher_pids": []})
    monkeypatch.setattr(core, "active_mitm_state", lambda port: {
        "upstream": "", "mode": "smart", "router_port": 45678, "upstream_unknown": True})
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": ""})
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)
    monkeypatch.setattr(core, "_cleanup_proxy", lambda *a, **k: None)
    launches = []
    monkeypatch.setattr(core, "_launch_mitm_worker", lambda cfg, up, log: (launches.append(up) or (False, "probe fail", None)))
    cfg = dict(core.DEFAULT_CONFIG, port=18080, proxy_mode="smart")
    ok, msg = core.refresh_capture_upstream(cfg, lambda s: None)
    assert ok is False and launches == [""], "状态里的内置 router 未知时不能因脱敏后 upstream 为空而提前判定无需刷新"


# ----------------------------------------------------------------------
# 3. 凭据脱敏 / fallback 迁移 / vc_cli
# ----------------------------------------------------------------------
def test_v503_route_state_redacts_credentials_and_fallback_migrates(tmp_path, monkeypatch):
    monkeypatch.setenv("DY_CAPTURE_ROOT", str(tmp_path))
    full = "http://alice:secret@127.0.0.1:7890"
    worker_mitm._write_route_state("smart", full, router_port=5555, port=18080)
    raw_text = (tmp_path / "mitm_route.json").read_text(encoding="utf-8")
    assert "secret" not in raw_text and "alice" not in raw_text
    data = json.loads(raw_text)
    assert data["upstream"] == "http://127.0.0.1:7890"
    assert data["upstream_hash"] == pp.proxy_url_hash(full)

    fb = tmp_path / "upstream_fallback.json"
    monkeypatch.setattr(core, "UPSTREAM_FALLBACK", str(fb))
    _write(fb, json.dumps({"desired": full, "chosen": ""}))
    d = core._read_upstream_fallback()
    assert d["desired"] == "http://127.0.0.1:7890"
    assert d["desired_hash"] == pp.proxy_url_hash(full)
    migrated = fb.read_text(encoding="utf-8")
    assert "secret" not in migrated and "alice" not in migrated
    assert json.loads(migrated)["desired_hash"] == pp.proxy_url_hash(full)

    # 旧版明文路由文件也会被就地脱敏迁移
    route = tmp_path / "legacy_route.json"
    route.write_text(json.dumps({"pid": 123, "mode": "upstream", "upstream": full,
                                 "router_port": 0, "port": 18080}), encoding="utf-8")
    monkeypatch.setattr(core, "MITM_ROUTE", str(route))
    rd = core._read_mitm_route(123)
    assert rd["upstream"] == "http://127.0.0.1:7890"
    assert rd["upstream_hash"] == pp.proxy_url_hash(full)
    txt = route.read_text(encoding="utf-8")
    assert "secret" not in txt and "alice" not in txt


def test_v503_vc_cli_probe_proxy_resolve_error_is_not_direct(monkeypatch):
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)

    def boom(url, cfg):
        raise RuntimeError("bad cfg")

    monkeypatch.setattr(core, "resolve_link_proxy", boom)
    data, err = vc_cli._probe_url("https://www.youtube.com/watch?v=x", {"proxy_mode": "upstream"})
    assert data is None and "解析代理配置失败" in err


# ----------------------------------------------------------------------
# 4. SOCKS5 上游支持
# ----------------------------------------------------------------------
def _recv_exact(s, n):
    buf = b""
    while len(buf) < n:
        d = s.recv(n - len(buf))
        if not d:
            break
        buf += d
    return buf


class _Socks5Server:
    def __init__(self, user="alice", pwd="s@cret"):
        self.user, self.pwd = user, pwd
        self.auths = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.stop = False
        self.t = threading.Thread(target=self._loop, daemon=True)
        self.t.start()

    def _loop(self):
        while not self.stop:
            try:
                c, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(c,), daemon=True).start()

    def close(self):
        self.stop = True
        try:
            self.sock.close()
        except OSError:
            pass

    def _handle(self, c):
        up = None
        try:
            head = _recv_exact(c, 2)
            if len(head) != 2 or head[0] != 5:
                return
            methods = _recv_exact(c, head[1])
            if 2 in methods:
                c.sendall(b"\x05\x02")
                ver = _recv_exact(c, 1)
                ul = _recv_exact(c, 1)[0]
                u = _recv_exact(c, ul).decode("utf-8")
                pl = _recv_exact(c, 1)[0]
                p = _recv_exact(c, pl).decode("utf-8")
                self.auths.append((u, p))
                if (u, p) != (self.user, self.pwd):
                    c.sendall(b"\x01\x01")
                    return
                c.sendall(b"\x01\x00")
            elif 0 in methods:
                c.sendall(b"\x05\x00")
            else:
                c.sendall(b"\x05\xff")
                return
            req = _recv_exact(c, 4)
            if len(req) != 4 or req[0] != 5 or req[1] != 1:
                return
            atyp = req[3]
            if atyp == 1:
                host = socket.inet_ntoa(_recv_exact(c, 4))
            elif atyp == 3:
                ln = _recv_exact(c, 1)[0]
                host = _recv_exact(c, ln).decode("idna")
            else:
                c.sendall(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            port = int.from_bytes(_recv_exact(c, 2), "big")
            up = socket.create_connection((host, port), timeout=5)
            c.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01" + (0).to_bytes(2, "big"))
            up.settimeout(5)
            c.settimeout(5)
            import select
            peers = [c, up]
            while True:
                r, _, _ = select.select(peers, [], [], 5)
                if not r:
                    break
                for s in r:
                    try:
                        d = s.recv(65536)
                    except OSError:
                        return
                    if not d:
                        return
                    (up if s is c else c).sendall(d)
        except Exception:
            pass
        finally:
            for s in (c, up):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass


class _Target(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self):
        body = ("SOCKS-OK path=%s host=%s" % (self.path, self.headers.get("Host", ""))).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def _recv_all(s, timeout=5.0):
    s.settimeout(timeout)
    out = b""
    while True:
        try:
            d = s.recv(65536)
        except socket.timeout:
            break
        if not d:
            break
        out += d
    return out


def test_v503_proxy_router_supports_socks5_auth_http_and_connect():
    target = ThreadingHTTPServer(("127.0.0.1", 0), _Target)
    tport = target.server_address[1]
    threading.Thread(target=target.serve_forever, daemon=True).start()
    socks = _Socks5Server("alice", "s@cret")
    router = pr.start_proxy_router("socks5://alice:s%%40cret@127.0.0.1:%d" % socks.port,
                                   lambda host: True, fallback_direct=False)
    try:
        # 普通 HTTP 经 socks5 上游隧道
        s = socket.create_connection(("127.0.0.1", router.port), timeout=5)
        s.sendall(("GET http://127.0.0.1:%d/via?q=1 HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n"
                   % (tport, tport)).encode("ascii"))
        raw = _recv_all(s)
        s.close()
        assert b"SOCKS-OK path=/via?q=1" in raw, raw
        assert ("alice", "s@cret") in socks.auths
        # CONNECT 经 socks5 上游
        s = socket.create_connection(("127.0.0.1", router.port), timeout=5)
        s.sendall(("CONNECT 127.0.0.1:%d HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n"
                   % (tport, tport)).encode("ascii"))
        head = b""
        while b"\r\n\r\n" not in head:
            head += s.recv(4096)
        assert b"200 Connection Established" in head, head
        s.sendall(b"GET /tunnel HTTP/1.1\r\nHost: x\r\n\r\n")
        raw = _recv_all(s)
        s.close()
        assert b"SOCKS-OK path=/tunnel" in raw, raw
    finally:
        router.close()
        socks.close()
        target.shutdown()


def test_v503_worker_mitm_upstream_socks_uses_internal_router():
    holder = {}

    class _R:
        url = "http://127.0.0.1:45678"
        port = 45678

    def fake_start(up):
        holder["up"] = up
        return _R()

    base = ["--listen-host", "127.0.0.1", "--listen-port", "18080"]
    args, eff, router = worker_mitm.prepare_mitm_args(
        base, "upstream", "socks5://alice:secret@127.0.0.1:1080", start_router=fake_start)
    assert args[-2:] == ["--mode", "upstream:http://127.0.0.1:45678"]
    assert eff == "socks5://alice:secret@127.0.0.1:1080"
    assert router is not None and holder["up"] == eff