# -*- coding: utf-8 -*-
"""客户端（抖音 / 哔哩哔哩）自动重启与手动重启模式回归测试。"""
import app_core as core


def _cfg(tmp_path, **kw):
    save = tmp_path / "save"
    link = tmp_path / "link"
    save.mkdir(exist_ok=True)
    link.mkdir(exist_ok=True)
    cfg = dict(core.DEFAULT_CONFIG, douyin_exe="", bili_capture=False, browser_capture=False,
               browser_edge=False, browser_chrome=False, use_watchdog=False, port=18080,
               save_dir=str(save), link_dir=str(link), language="zh")
    cfg.update(kw)
    return cfg


def _snapshot_stub(monkeypatch, cfg, bili_running=False):
    def fake_snapshot(c):
        has_bili = bool(c.get("bili_capture")) and core._is_bili_exe(c.get("bili_exe") or "")
        return {
            "running": False, "listening": False, "mitm_pids": [], "mitm_worker_ports": [],
            "watchdog_pids": [], "douyin_watcher_pids": [], "browser_worker_pids": [],
            "douyin_all": 0, "douyin_main": 0, "douyin_proxied": 0, "douyin_proxy_ports": [],
            "browser_proxied": 0, "browser_worker": False, "proxy_risky": False,
            "bili": {"installed": has_bili, "exe": c.get("bili_exe", ""),
                     "watching": bool(has_bili and bili_running), "running": bool(bili_running)},
        }

    monkeypatch.setattr(core, "snapshot", fake_snapshot)
    monkeypatch.setattr(core, "ensure_douyin_exe", lambda c: c.get("douyin_exe") or "")
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": "", "chrome": ""})
    monkeypatch.setattr(core, "_runtime_missing", lambda cfg=None: [])
    monkeypatch.setattr(core, "ensure_dirs", lambda c: None)
    monkeypatch.setattr(core, "save_runtime_settings", lambda c: None)
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "_port_free", lambda p: True)
    monkeypatch.setattr(core, "kill_aux", lambda *a, **k: None)
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)
    monkeypatch.setattr(core, "clean_system_proxy", lambda p, log=None: (False, []))
    monkeypatch.setattr(core, "detect_upstream_proxy",
                        lambda p=None: {"url": "", "stale": False, "source": "", "desc": "直连"})
    monkeypatch.setattr(core, "_launch_mitm_worker",
                        lambda c, up, log=None: (True, "", type("P", (), {"pid": 555})()))
    monkeypatch.setattr(core, "ensure_ca_trusted", lambda log=None: (True, "证书测试"))
    monkeypatch.setattr(core, "test_proxy_https", lambda p, *a, **k: (True, "HTTPS 自检通过 (200)"))
    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "douyin_proxied_on_port", lambda c: False)
    monkeypatch.setattr(core, "count_estab", lambda p: 0)
    monkeypatch.setattr(core, "_ensure_aux", lambda c, log=None, start_ts=None: True)
    monkeypatch.setattr(core.time, "sleep", lambda s: None)


def test_client_auto_reopen_defaults_true_and_loads_false(tmp_path):
    assert core.DEFAULT_CONFIG["client_auto_reopen"] is True
    p = tmp_path / "config.json"
    p.write_text('{"port": 8082}', encoding="utf-8")
    assert core.load_config(str(p))["client_auto_reopen"] is True
    p.write_text('{"client_auto_reopen": false}', encoding="utf-8")
    assert core.load_config(str(p))["client_auto_reopen"] is False


def test_ensure_aux_watch_douyin_only_in_auto_mode(tmp_path, monkeypatch):
    d = tmp_path / "douyin.exe"
    d.write_bytes(b"")
    calls = []
    monkeypatch.setattr(core, "kill_aux", lambda *a, **k: None)
    monkeypatch.setattr(core.time, "sleep", lambda s: None)
    monkeypatch.setattr(core, "start_watchdog",
                        lambda c, log=None, watch_douyin=False, recover_service=True, start_ts=None:
                        calls.append((watch_douyin, recover_service)) or True)

    # 自动重启模式：即使关闭自动恢复，也启动守卫等待用户手动打开抖音后自动接管
    cfg_auto = _cfg(tmp_path, douyin_exe=str(d), client_auto_reopen=True, use_watchdog=False)
    assert core._ensure_aux(cfg_auto, lambda s: None, start_ts=1.0) is True
    assert calls == [(True, False)]

    # 手动重启模式 + 开启自动恢复：只做服务崩溃恢复，不自动接管抖音
    calls.clear()
    cfg_manual = _cfg(tmp_path, douyin_exe=str(d), client_auto_reopen=False, use_watchdog=True)
    assert core._ensure_aux(cfg_manual, lambda s: None, start_ts=1.0) is True
    assert calls == [(False, True)]

    # 手动重启模式 + 关闭自动恢复：根本不需要守卫
    calls.clear()
    cfg_manual2 = _cfg(tmp_path, douyin_exe=str(d), client_auto_reopen=False, use_watchdog=False)
    assert core._ensure_aux(cfg_manual2, lambda s: None, start_ts=1.0) is True
    assert calls == []


def test_restart_bili_client_closes_and_relaunches_normal(tmp_path, monkeypatch):
    exe = tmp_path / "bilibili.exe"
    exe.write_bytes(b"")
    cfg = {"bili_exe": str(exe)}
    logs, killed, popens = [], [], []

    class P:
        pid = 4321

    monkeypatch.setattr(core, "get_bili_procs", lambda c=None: [P()])
    monkeypatch.setattr(core, "_kill_pids", lambda pids, timeout=3.0: killed.extend(pids))
    monkeypatch.setattr(core, "_wait_no_bili", lambda timeout=8.0: True)
    monkeypatch.setattr(core.time, "sleep", lambda s: None)
    monkeypatch.setattr(core.subprocess, "Popen",
                        lambda args, **kw: popens.append((list(args), kw)) or object())
    monkeypatch.setattr(core, "snapshot", lambda c: {"bili_main": 1, "bili_all": 3})

    ok, msg = core.restart_bili_client(cfg, logs.append)
    assert ok is True and "普通模式" in msg
    assert killed == [4321]
    assert len(popens) == 1
    args, kw = popens[0]
    assert args == [str(exe)]
    assert kw.get("cwd") == str(tmp_path)
    assert all("--proxy-server" not in str(a) for a in args)
    assert any("保持普通联网" in x for x in logs)


def test_restart_bili_client_missing_exe_returns_error(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(core, "ensure_bili_exe", lambda c: "")
    monkeypatch.setattr(core.subprocess, "Popen", lambda *a, **k: called.append(1))
    ok, msg = core.restart_bili_client({"bili_exe": str(tmp_path / "none.exe")}, lambda s: None)
    assert ok is False and "找不到哔哩哔哩客户端" in msg
    assert called == []


def test_restart_selected_clients_both_and_respects_bili_capture(tmp_path, monkeypatch):
    d = tmp_path / "douyin.exe"
    b = tmp_path / "bilibili.exe"
    d.write_bytes(b"")
    b.write_bytes(b"")
    calls = []
    open_state = {"douyin": True, "bili": True}

    monkeypatch.setattr(core, "douyin_is_open", lambda c: open_state["douyin"])
    monkeypatch.setattr(core, "bili_is_open", lambda c=None: open_state["bili"])
    monkeypatch.setattr(core, "get_douyin_procs", lambda c: [])
    monkeypatch.setattr(core, "restart_douyin",
                        lambda cfg, with_proxy, log=None, launch_if_missing=True:
                        calls.append(("douyin", bool(with_proxy), bool(launch_if_missing))) or (True, "ok"))
    monkeypatch.setattr(core, "restart_bili_client",
                        lambda cfg, log=None, exe=None, launch_if_missing=True:
                        calls.append(("bili", exe, bool(launch_if_missing))) or (True, "ok"))
    cfg = _cfg(tmp_path, douyin_exe=str(d), bili_exe=str(b), bili_capture=True)
    res, errs = core.restart_selected_clients(cfg, lambda s: None)
    assert [r[0] for r in res] == ["抖音", "哔哩哔哩客户端"]
    assert errs == []
    assert calls[0] == ("douyin", True, False)  # 只重启已打开客户端，未打开的不拉起
    assert calls[1] == ("bili", str(b), False)

    calls.clear()
    cfg2 = dict(cfg, bili_capture=False)
    res2, errs2 = core.restart_selected_clients(cfg2, lambda s: None)
    assert [r[0] for r in res2] == ["抖音"] and errs2 == []
    assert calls == [("douyin", True, False)]

    # 只打开的客户端才会被重启；另一个不会因为配置里启用就被同时拉起
    calls.clear()
    open_state.update(douyin=True, bili=False)
    res3, errs3 = core.restart_selected_clients(cfg, lambda s: None)
    assert [r[0] for r in res3] == ["抖音"] and errs3 == []
    assert calls == [("douyin", True, False)]

    # 两个都未打开：不启动任何应用，并给出明确提示
    calls.clear()
    open_state.update(douyin=False, bili=False)
    res4, errs4 = core.restart_selected_clients(cfg, lambda s: None)
    assert res4 == [] and calls == []
    assert errs4 and "不会自动拉起未打开的客户端" in errs4[0]


def test_start_capture_auto_mode_does_not_restart_open_bili(tmp_path, monkeypatch):
    b = tmp_path / "bilibili.exe"
    b.write_bytes(b"")
    cfg = _cfg(tmp_path, bili_exe=str(b), bili_capture=True, client_auto_reopen=True)
    _snapshot_stub(monkeypatch, cfg, bili_running=True)
    events = []
    monkeypatch.setattr(core, "get_bili_procs", lambda c=None: [object()])
    monkeypatch.setattr(core, "restart_bili_client",
                        lambda c, log=None, exe=None: events.append("restart_bili") or (True, "ok"))
    monkeypatch.setattr(core, "start_browser_worker",
                        lambda c, up, log=None: events.append("start_worker") or (True, ""))
    monkeypatch.setattr(core, "ensure_bili_watcher",
                        lambda c, up, log=None: events.append("ensure_bili") or (True, ""))

    logs = []
    ok, msg = core.start_capture(cfg, logs.append)
    assert ok is True
    assert "restart_bili" not in events
    assert "start_worker" in events and "ensure_bili" in events
    assert "哔哩哔哩客户端" in msg
    assert any("日志监听会直接接管" in x for x in logs)


def test_start_capture_auto_mode_does_not_launch_closed_bili(tmp_path, monkeypatch):
    b = tmp_path / "bilibili.exe"
    b.write_bytes(b"")
    cfg = _cfg(tmp_path, bili_exe=str(b), bili_capture=True, client_auto_reopen=True)
    _snapshot_stub(monkeypatch, cfg, bili_running=False)
    called = []
    logs = []
    monkeypatch.setattr(core, "get_bili_procs", lambda c=None: [])
    monkeypatch.setattr(core, "restart_bili_client",
                        lambda *a, **k: called.append("bili") or (True, "should not be called"))
    monkeypatch.setattr(core, "start_browser_worker", lambda c, up, log=None: (True, ""))
    monkeypatch.setattr(core, "ensure_bili_watcher", lambda c, up, log=None: (True, ""))

    ok, _msg = core.start_capture(cfg, logs.append)
    assert ok is True
    assert called == []
    assert any("当前未打开；不会主动弹出" in x for x in logs)


def test_start_capture_manual_mode_does_not_restart_open_bili(tmp_path, monkeypatch):
    b = tmp_path / "bilibili.exe"
    b.write_bytes(b"")
    cfg = _cfg(tmp_path, bili_exe=str(b), bili_capture=True, client_auto_reopen=False)
    _snapshot_stub(monkeypatch, cfg, bili_running=True)
    called = []
    logs = []
    monkeypatch.setattr(core, "get_bili_procs", lambda c=None: [object()])
    monkeypatch.setattr(core, "restart_bili_client",
                        lambda *a, **k: called.append("bili") or (True, "should not be called"))
    monkeypatch.setattr(core, "start_browser_worker", lambda c, up, log=None: (True, ""))
    monkeypatch.setattr(core, "ensure_bili_watcher", lambda c, up, log=None: (True, ""))

    ok, _msg = core.start_capture(cfg, logs.append)
    assert ok is True
    assert called == []
    assert any("日志监听会直接接管" in x for x in logs)


def test_start_capture_bili_watcher_failure_not_reported_as_restart(tmp_path, monkeypatch):
    b = tmp_path / "bilibili.exe"
    b.write_bytes(b"")
    cfg = _cfg(tmp_path, bili_exe=str(b), bili_capture=True, client_auto_reopen=True)
    _snapshot_stub(monkeypatch, cfg, bili_running=True)
    logs = []
    restarted = []
    monkeypatch.setattr(core, "get_bili_procs", lambda c=None: [object()])
    monkeypatch.setattr(core, "restart_bili_client",
                        lambda c, log=None, exe=None: restarted.append(1) or (True, "ok"))
    monkeypatch.setattr(core, "start_browser_worker", lambda c, up, log=None: (True, ""))
    monkeypatch.setattr(core, "ensure_bili_watcher",
                        lambda c, up, log=None: (False, "哔哩哔哩日志监听没有启动"))

    ok, msg = core.start_capture(cfg, logs.append)
    # 已打开的哔哩哔哩客户端不再被关闭/重开；日志监听失败时也不把它当成“自动重启失败”
    assert restarted == []
    assert any("日志监听会直接接管" in x for x in logs)