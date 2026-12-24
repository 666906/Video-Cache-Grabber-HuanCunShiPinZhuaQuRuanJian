# -*- coding: utf-8 -*-
"""enhanced7 审查报告回归：P1-01 / P1-02 / P3-01 / P1-03 / P2-01 / P2-02。"""
from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import ssl
import threading
import time
import types
import urllib.parse

import app_core as core
import automation as auto
import douyin_helper as dh
import proxy_router
import proxy_transport as pt
import safe_stream_gateway as gw
import ssrf_guard
import uninstall_core as uc
import vc_cli


# ----------------------------------------------------------------------
# P1-01：卸载器保存目录 / 嵌套数据目录保护
# ----------------------------------------------------------------------
def _uninstall_app(tmp_path, name="app"):
    app = tmp_path / name
    app.mkdir(parents=True)
    (app / "缓存视频抓取软件.exe").write_bytes(b"MZ-fake")
    return app


def _uninstall_data(path, raw=b"test-cert"):
    path.mkdir(parents=True)
    (path / "mitmproxy").mkdir()
    (path / "mitmproxy" / "mitmproxy-ca-cert.cer").write_bytes(raw)
    (path / "config.json").write_text('{"language":"zh"}', encoding="utf-8")
    return path


def _patch_uninstall_noop(monkeypatch):
    calls = {"delete_cert": 0, "term": 0}
    monkeypatch.setattr(uc, "_cert_reg_installed", lambda store, thumb: False)
    monkeypatch.setattr(uc, "_delete_cert_in_store",
                        lambda store, thumb: (calls.__setitem__("delete_cert", calls["delete_cert"] + 1)
                                              or (False, "absent")))
    monkeypatch.setattr(uc, "is_cert_installed_anywhere", lambda thumb: False)
    monkeypatch.setattr(uc, "find_processes_under", lambda root: [])
    monkeypatch.setattr(uc, "terminate_app_processes",
                        lambda root, **k: (calls.__setitem__("term", calls["term"] + 1) or ([], [])))
    monkeypatch.setattr(uc, "restore_network_via_engine",
                        lambda *a, **k: {"ok": True, "skipped": True, "message": ""})
    return calls


def test_p1_01_saved_videos_inside_app_dir_aborts_before_any_delete(tmp_path, monkeypatch):
    app = _uninstall_app(tmp_path)
    data = _uninstall_data(tmp_path / "DouyinVideoHelper")
    videos = app / "videos"
    videos.mkdir()
    keep = videos / "precious.mp4"
    keep.write_bytes(b"precious")
    (data / "config.json").write_text(
        json.dumps({"language": "zh", "save_dir": str(videos)}, ensure_ascii=False), encoding="utf-8")
    calls = _patch_uninstall_noop(monkeypatch)
    result = uc.perform_uninstall(str(app), str(data), delete_data=False)
    assert result["ok"] is False
    assert any("包含关系" in e for e in result["errors"])
    assert app.exists() and keep.read_bytes() == b"precious"
    assert data.exists() and (data / "mitmproxy" / "mitmproxy-ca-cert.cer").exists()
    assert result["app_dir_removed"] is False and result["data_dir_removed"] is False
    assert calls["delete_cert"] == 0


def test_p1_01_data_dir_inside_app_dir_aborts_even_without_delete_data(tmp_path, monkeypatch):
    # 审查报告 P3-01 修复建议明确保留：数据目录位于软件目录内时删除软件目录会连带删除
    # 数据目录，即使 delete_data=False 也必须中止。
    app = _uninstall_app(tmp_path)
    data = _uninstall_data(app / "runtime_data")
    keep = data / "videos" / "keep.mp4"
    keep.parent.mkdir()
    keep.write_bytes(b"precious")
    calls = _patch_uninstall_noop(monkeypatch)
    result = uc.perform_uninstall(str(app), str(data), delete_data=False)
    assert result["ok"] is False
    assert any("包含关系" in e for e in result["errors"])
    assert app.exists() and data.exists() and keep.read_bytes() == b"precious"
    assert result["app_dir_removed"] is False
    assert calls["term"] == 0 and calls["delete_cert"] == 0


def test_p1_01_rechecks_containment_before_removing_app_dir(tmp_path, monkeypatch):
    app = _uninstall_app(tmp_path)
    data = _uninstall_data(tmp_path / "DouyinVideoHelper")
    _patch_uninstall_noop(monkeypatch)
    orig = uc._collect_configured_save_dirs
    n = {"i": 0}

    def _flaky(*args):
        n["i"] += 1
        if n["i"] == 1:
            return orig(*args)
        return [("save_dir", str(app / "late_videos"))]

    monkeypatch.setattr(uc, "_collect_configured_save_dirs", _flaky)
    result = uc.perform_uninstall(str(app), str(data), delete_data=False)
    assert result["ok"] is False
    assert any("复核" in e for e in result["errors"])
    assert app.exists() and data.exists()


# ----------------------------------------------------------------------
# P1-02：代理中继背压按“目标缓冲”判断，且单次 recv 不超过剩余容量
# ----------------------------------------------------------------------
class _CountingSock:
    def __init__(self, sock):
        self._sock = sock
        self.read_bytes = 0

    def recv(self, n):
        d = self._sock.recv(n)
        self.read_bytes += len(d)
        return d

    def __getattr__(self, name):
        return getattr(self._sock, name)


def test_p1_02_relay_backpressure_limits_source_reads():
    a_sender, a_relay_raw = socket.socketpair()
    b_relay, b_sink = socket.socketpair()
    for s, opt, val in ((a_sender, socket.SO_SNDBUF, 4096), (a_relay_raw, socket.SO_RCVBUF, 4096),
                        (b_relay, socket.SO_SNDBUF, 4096), (b_sink, socket.SO_RCVBUF, 4096)):
        try:
            s.setsockopt(socket.SOL_SOCKET, opt, val)
        except OSError:
            pass
    a_relay = _CountingSock(a_relay_raw)
    done = threading.Event()
    rt = threading.Thread(target=lambda: (proxy_router._relay(a_relay, b_relay, idle_timeout=1.0),
                                          done.set()), daemon=True)
    rt.start()
    stop = threading.Event()

    def _sender():
        chunk = b"x" * 65536
        try:
            a_sender.settimeout(0.3)
            for _ in range(300):  # ~19MB，远超 4MB 上限
                if stop.is_set():
                    return
                a_sender.sendall(chunk)
        except Exception:
            pass

    st = threading.Thread(target=_sender, daemon=True)
    st.start()
    try:
        time.sleep(0.8)
        # 旧实现会在慢客户端（b_sink 不读取）时仍从源端持续读取数 MB~数十 MB；
        # 新实现源端读取量不得超过 4MB 待写缓冲 + 很小的内核发送缓冲。
        assert a_relay.read_bytes <= 4 * 1024 * 1024 + 512 * 1024, a_relay.read_bytes
        assert a_relay.read_bytes > 0
    finally:
        stop.set()
        for s in (a_sender, a_relay_raw, b_relay, b_sink):
            try:
                s.close()
            except Exception:
                pass
        rt.join(timeout=3)
        st.join(timeout=1)


# ----------------------------------------------------------------------
# P3-01：TLS 写路径 SSLWantReadError 登记 want_read，避免可写空转
# ----------------------------------------------------------------------
class _FakeSock:
    def __init__(self, name, recv_items, send_actions=None):
        self.name = name
        self._recv = list(recv_items or [])
        self._send = list(send_actions or [])
        self.sent = []
        self.closed = False

    def setblocking(self, flag):
        pass

    def fileno(self):
        return 100 if self.name == "a" else 101

    def recv(self, n):
        if not self._recv:
            raise BlockingIOError()
        item = self._recv.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def send(self, data):
        if not self._send:
            self.sent.append(bytes(data))
            return len(data)
        act = self._send.pop(0)
        if act == "wantread":
            raise ssl.SSLWantReadError()
        if act == "zero":
            return 0
        self.sent.append(bytes(data))
        return len(data)

    def sendall(self, data):
        return self.send(data)

    def shutdown(self, how):
        pass

    def close(self):
        self.closed = True


def test_p3_01_relay_tls_write_want_read_retries_on_readable(monkeypatch):
    a = _FakeSock("a", [b"hello", BlockingIOError()])
    b = _FakeSock("b", [BlockingIOError()], send_actions=["wantread", "ok"])
    calls = []

    def fake_select(r, w, x, timeout):
        calls.append((list(r), list(w)))
        if len(calls) == 1:
            assert a in r
            return [a], [], []
        if len(calls) == 2:
            assert b in w
            return [], [b], []
        if len(calls) == 3:
            # 写遇到 SSLWantReadError 后：必须等可读事件重试写，不能继续监听可写造成空转
            assert b in r and b not in w, (r, w)
            return [b], [], []
        return [], [], []

    monkeypatch.setattr(proxy_router.select, "select", fake_select)
    proxy_router._relay(a, b, idle_timeout=1.0)
    assert len(calls) >= 3
    assert b.sent == [b"hello"]


# ----------------------------------------------------------------------
# P1-03 / P2-01：持久化计划消费前校验 + 严格执行作用域 + 子进程严格出口
# ----------------------------------------------------------------------
def test_p2_01_collect_due_schedules_validator_rejects_without_consuming(tmp_path):
    root = str(tmp_path / "auto")
    s = auto.add_schedule({"url": "http://127.0.0.1:18080/live.m3u8",
                           "at": "2020-01-01 00:00", "repeat": "once"}, root=root)
    rejected = []
    due = auto.collect_due_schedules(now=time.time() + 100, root=root,
                                     validator=lambda _s: "blocked by policy",
                                     rejected=rejected)
    assert due == []
    assert len(rejected) == 1 and rejected[0]["schedule"]["id"] == s["id"]
    alive = auto.load_schedules(root)
    assert alive[0]["enabled"] is True and float(alive[0].get("last_run") or 0) == 0
    due = auto.collect_due_schedules(now=time.time() + 100, root=root,
                                     validator=lambda _s: "")
    assert [x["id"] for x in due] == [s["id"]]
    consumed = auto.load_schedules(root)
    assert consumed[0]["enabled"] is False and float(consumed[0]["last_run"]) > 0


def test_p2_01_cli_run_due_respects_plan_strict_flag_and_order(tmp_path, monkeypatch, capsys):
    root = str(tmp_path / "auto")
    monkeypatch.setattr(auto, "default_root", lambda: root)
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["link_dir"] = str(tmp_path / "dl")
    monkeypatch.setattr(vc_cli, "_build_cfg", lambda _args: dict(cfg))
    seen = []

    def fake_dl(url, cfg, index=0, total=0, quiet=False):
        seen.append((url, bool(ssrf_guard.is_active()), bool(ssrf_guard.allow_private())))
        return {"ok": True, "url": url}

    monkeypatch.setattr(vc_cli, "_download_one", fake_dl)
    # 桌面手工计划：localhost 本地流媒体，不因 CLI 无条件严格校验被误拦
    s_local = auto.add_schedule({"url": "http://127.0.0.1:18080/live.m3u8",
                                 "at": "2020-01-01 00:00", "repeat": "once"}, root=root)
    rc = vc_cli.cmd_schedules(types.SimpleNamespace(action="run-due"))
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] is True
    assert seen[-1][0] == s_local["url"] and seen[-1][1] is False
    row = [x for x in auto.load_schedules(root) if x["id"] == s_local["id"]][0]
    assert row["enabled"] is False and float(row["last_run"]) > 0

    # API/MCP 严格计划：本地 URL 被拒，但计划不被消费（last_run 未写入、仍启用）
    s_strict = auto.add_schedule({"url": "http://127.0.0.1:18080/blocked.m3u8",
                                  "at": "2020-01-01 00:00", "repeat": "once",
                                  "ssrf_strict": True}, root=root)
    rc = vc_cli.cmd_schedules(types.SimpleNamespace(action="run-due"))
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["ok"] is False
    assert out["results"][0]["error"].startswith("url blocked:")
    row2 = [x for x in auto.load_schedules(root) if x["id"] == s_strict["id"]][0]
    assert row2["enabled"] is True and float(row2.get("last_run") or 0) == 0
    assert len(seen) == 1
    assert auto.delete_schedule(s_strict["id"], root=root)

    # 严格公网计划实际执行阶段进入 allow_private=False 严格作用域
    monkeypatch.setattr(ssrf_guard, "_resolve_host",
                        lambda host, port: [ipaddress.ip_address("93.184.216.34")])
    s_pub = auto.add_schedule({"url": "https://example.com/v.mp4",
                               "at": "2020-01-01 00:00", "repeat": "once",
                               "ssrf_strict": True}, root=root)
    rc = vc_cli.cmd_schedules(types.SimpleNamespace(action="run-due"))
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] is True
    assert seen[-1][0] == s_pub["url"] and seen[-1][1] is True and seen[-1][2] is False
    row3 = [x for x in auto.load_schedules(root) if x["id"] == s_pub["id"]][0]
    assert row3["enabled"] is False and float(row3["last_run"]) > 0


def test_p1_03_safe_stream_gateway_captures_strict_scope():
    with ssrf_guard.scope(allow_private=False):
        st = gw._GatewayState("https://example.com/x.m3u8")
        assert st._ssrf_strict is True and st._ssrf_allow_private is False
    st2 = gw._GatewayState("https://example.com/x.m3u8")
    assert st2._ssrf_strict is False


class _CaptureProc:
    returncode = 0
    stdout = iter([])

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


def test_p1_03_run_link_download_strict_mode_routes_ytdlp_through_strict_proxy(tmp_path, monkeypatch):
    cfg = dict(core.DEFAULT_CONFIG)
    cfg.update({"link_dir": str(tmp_path / "dl"), "language": "zh", "proxy_mode": "direct"})
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    captured = {}

    def fake_spawn(args, **kw):
        captured["args"] = list(args)
        pxy = args[args.index("--proxy") + 1]
        captured["proxy"] = pxy
        if pxy.startswith("http://127.0.0.1:"):
            parsed = urllib.parse.urlparse(pxy)
            # 在子进程存续期间（严格出口代理仍打开）验证私网目标被 403 拦截
            conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
            try:
                conn.request("GET", "http://127.0.0.1:18080/live.m3u8",
                             headers={"Host": "127.0.0.1:18080"})
                resp = conn.getresponse()
                captured["status"] = resp.status
                resp.read()
            finally:
                conn.close()
        return _CaptureProc()

    monkeypatch.setattr(core, "_spawn_process", fake_spawn)
    try:
        with ssrf_guard.scope(allow_private=False):
            ok, msg, fp = core.run_link_download("https://example.com/v.mp4", cfg)
        assert "args" in captured, (ok, msg)
        assert captured["proxy"].startswith("http://127.0.0.1:"), captured["proxy"]
        # 严格出口代理对私网/本机目标的跳转/直链请求必须返回 403（yt-dlp 也会走同一出口）
        assert captured.get("status") == 403, captured.get("status")
        assert pt.current_strict_egress_url() == ""
    finally:
        pt.close_all_bridges()


def test_p1_03_insert_before_urls_keeps_proxy_value_intact():
    args = ["python", "-m", "yt_dlp", "--proxy", "http://127.0.0.1:58671",
            "https://example.com/v.mp4"]
    out = core._insert_before_urls(args, ["--cookies-from-browser", "edge"])
    assert out[out.index("--proxy") + 1] == "http://127.0.0.1:58671"
    assert out.index("--cookies-from-browser") > out.index("--proxy") + 1
    assert out[-1] == "https://example.com/v.mp4"
    # 多 URL 合集且带显式 targets 时同样只插在目标 URL 之前
    out2 = core._insert_before_urls(args, ["--cookies-from-browser", "edge"],
                                    targets=["https://example.com/v.mp4"])
    assert out2[out2.index("--proxy") + 1] == "http://127.0.0.1:58671"
    assert out2.index("--cookies-from-browser") == len(out2) - 3


def test_p1_03_gui_link_pump_validation_exception_fails_closed(monkeypatch):
    task_calls = []
    lbl_calls = []
    item_template = {"seq": 1, "url": "https://example.com/a.mp4", "task_id": "t1",
                     "run_id": "r1", "ssrf_strict": True,
                     "cancel": threading.Event(), "proc_holder": {}}

    class _Win:
        _closing = False
        dl_running = False
        cfg = {"language": "zh"}

        def __init__(self):
            self._link_queue = [dict(item_template)]

        def _update_link_queue_ui(self):
            pass

        def _link_item_media(self, _item):
            return None

        def _sync_persist_queue(self, **kw):
            pass

        def _link_queue_key(self, _item):
            return "k1"

        def _task_upsert_safe(self, tid, **fields):
            task_calls.append((tid, fields))

        def _link_pump(self):
            raise AssertionError("empty queue recursion should not run")

        lbl_dl = types.SimpleNamespace(setText=lambda *a: lbl_calls.append(a))
        txt_dl = types.SimpleNamespace(append=lambda *a: None)

    win = _Win()

    def boom(*a, **k):
        raise RuntimeError("validator unavailable")

    monkeypatch.setattr(ssrf_guard, "url_error", boom)
    emitted = []
    win.bridge = types.SimpleNamespace(sig=types.SimpleNamespace(
        emit=lambda kind, payload: emitted.append((kind, payload))))
    item = win._link_queue[0]
    # P3-03：严格项校验在工作线程执行；异常必须转成 fail-closed 错误并经 UI 事件回收。
    dh.MainWindow._link_precheck_worker(win, item)
    assert emitted and emitted[-1][0] == "link_precheck_done"
    _it, err = emitted[-1][1]
    assert _it is item and "validation error" in err
    dh.MainWindow._apply_link_precheck_result(win, item, err)
    assert win.dl_running is False
    assert win._link_queue == []
    assert task_calls and task_calls[-1][1]["status"] == "failed"
    assert "security" not in task_calls[-1][1]["err"].lower() or "拒绝" in task_calls[-1][1]["err"]
    assert "validation error" in task_calls[-1][1]["err"]
    assert lbl_calls

    # 预检线程启动失败同样 fail-closed，不能把未验证的严格链接放进下载流程。
    win2 = _Win()
    task_calls.clear()

    class _BoomThread:
        def __init__(self, *a, **k):
            raise RuntimeError("no thread")

    monkeypatch.setattr(dh.threading, "Thread", _BoomThread)
    dh.MainWindow._link_pump(win2)
    assert win2._link_queue == []
    assert task_calls and "validation error" in task_calls[-1][1]["err"]


def test_p1_03_gui_link_pump_worker_enters_strict_scope(monkeypatch):
    seen = []

    class _SyncThread:
        def __init__(self, target=None, daemon=None, name=None):
            self._target = target

        def start(self):
            self._target()

    class _Sig:
        def emit(self, *_a):
            pass

    class _Win:
        _closing = False
        dl_running = False
        cfg = {"language": "zh", "link_dir": "/tmp/unused"}
        _link_queue = [{"seq": 1, "url": "https://example.com/a.mp4", "task_id": "t1",
                        "run_id": "r1", "ssrf_strict": True, "_ssrf_prevalidated": True,
                        "cancel": threading.Event(), "proc_holder": {}}]

        def __init__(self):
            self.bridge = types.SimpleNamespace(sig=_Sig())
            self.lbl_dl = types.SimpleNamespace(setText=lambda *a: None,
                                              setStyleSheet=lambda *a: None)
            self.txt_dl = types.SimpleNamespace(append=lambda *a: None)
            self.pb = types.SimpleNamespace(setValue=lambda *a: None)
            self.btn_dl = types.SimpleNamespace(setEnabled=lambda *a: None)
            self.btn_dl_cancel = types.SimpleNamespace(setEnabled=lambda *a: None)

        def _update_link_queue_ui(self):
            pass

        def _link_item_media(self, _item):
            return None

        def _sync_persist_queue(self, **kw):
            pass

        def _link_queue_key(self, _item):
            return "k1"

        def _task_upsert_safe(self, tid, **fields):
            pass

    win = _Win()

    def fake_dl(url, cfg, **kw):
        seen.append((url, bool(ssrf_guard.is_active()), bool(ssrf_guard.allow_private())))
        return True, "ok", ""

    monkeypatch.setattr(core, "run_link_download", fake_dl)
    monkeypatch.setattr(dh.threading, "Thread", _SyncThread)
    dh.MainWindow._link_pump(win)
    assert seen == [("https://example.com/a.mp4", True, False)]


# ----------------------------------------------------------------------
# P2-02：桥 LRU 不淘汰活跃连接；引用计数与退休桥按实例管理
# ----------------------------------------------------------------------
class _FakeRouter:
    created = []

    def __init__(self, canon, *a, **k):
        self.canon = canon
        self.url = "http://127.0.0.1:%d" % (19000 + len(_FakeRouter.created))
        self.active = 0
        self.closed = False
        self.close_calls = 0
        _FakeRouter.created.append(self)

    def active_connections(self):
        return self.active

    def close(self):
        self.closed = True
        self.close_calls += 1


def _setup_fake_bridges(monkeypatch):
    _FakeRouter.created = []
    monkeypatch.setattr(proxy_router, "start_proxy_router",
                        lambda canon, *a, **k: _FakeRouter(canon))
    monkeypatch.setattr(pt, "_BRIDGES_MAX", 8)
    pt.close_all_bridges()
    return _FakeRouter


def test_p2_02_lru_skips_bridge_with_active_connections(monkeypatch):
    _setup_fake_bridges(monkeypatch)
    try:
        for i in range(8):
            pt.child_proxy_url("http://127.0.0.1:%d" % (20000 + i))
        assert len(pt._BRIDGES) == 8
        first = pt._BRIDGES[next(iter(pt._BRIDGES))][0]
        second_key = list(pt._BRIDGES.keys())[1]
        second = pt._BRIDGES[second_key][0]
        first.active = 1
        pt.child_proxy_url("http://127.0.0.1:20999")
        assert first.closed is False, "活跃连接桥不能被 LRU 淘汰"
        assert second.closed is True, "应跳过活跃桥，淘汰最早的空闲桥"
        assert len(pt._BRIDGES) == 8
    finally:
        pt.close_all_bridges()


def test_p2_02_bridge_ref_lifecycle_and_retired_same_key(monkeypatch):
    fake = _setup_fake_bridges(monkeypatch)
    monkeypatch.setattr(pt, "_BRIDGES_MAX", 1)
    try:
        url1, rel1 = pt.acquire_bridge("socks5://user:pw@127.0.0.1:1080")
        assert url1.startswith("http://127.0.0.1:")
        a = fake.created[0]
        # 另一个 key 挤入，A 仍被引用：应移入退休表而不是关闭
        pt.child_proxy_url("http://127.0.0.1:20999")
        assert a.closed is False
        assert id(a) in pt._RETIRED_BRIDGES
        assert len(pt._BRIDGES) == 1
        pt.close_idle_bridges()
        assert a.closed is False, "仍持有引用的退休桥不能被 close_idle 关闭"
        rel1()
        assert a.closed is True
        assert id(a) not in pt._RETIRED_BRIDGES
        # 同一 key 重新获取会创建新实例，不能被旧退休桥释放逻辑误关
        url2, rel2 = pt.acquire_bridge("socks5://user:pw@127.0.0.1:1080")
        b = fake.created[-1]
        assert b is not a and not b.closed
        pt.close_idle_bridges()
        assert b.closed is False
        rel2()
        pt.close_idle_bridges()
        assert b.closed is True
    finally:
        pt.close_all_bridges()


def test_p2_02_acquire_subprocess_proxy_url_holds_reference(monkeypatch):
    fake = _setup_fake_bridges(monkeypatch)
    try:
        url, release = pt.acquire_subprocess_proxy_url("socks5://u:p@127.0.0.1:1080")
        assert url.startswith("http://127.0.0.1:")
        r = fake.created[-1]
        pt.close_idle_bridges()
        assert r.closed is False
        release()
        pt.close_idle_bridges()
        assert r.closed is True
    finally:
        pt.close_all_bridges()
