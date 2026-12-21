# -*- coding: utf-8 -*-
"""v3.7.9 修复回归：退出关抖音、浏览器死代理恢复、系统代理只清自己的端口。"""
import app_core as core


def _cfg(tmp_path, port=18082, **kw):
    cfg = {
        "port": port, "save_dir": str(tmp_path / "out"), "link_dir": str(tmp_path / "links"),
        "douyin_exe": str(tmp_path / "douyin.exe"), "restore_on_exit": True,
        "use_watchdog": True, "client_auto_reopen": True, "browser_auto_reopen": True,
    }
    cfg.update(kw)
    return cfg


class _Proc:
    def __init__(self, cmd):
        self._cmd = cmd

    def cmdline(self):
        return self._cmd


# ---- close_douyin_on_exit ----
def test_close_douyin_on_exit_defaults_true(tmp_path):
    assert core.DEFAULT_CONFIG["close_douyin_on_exit"] is True
    p = tmp_path / "config.json"
    p.write_text('{"port": 8082}', encoding="utf-8")
    assert core.load_config(str(p))["close_douyin_on_exit"] is True
    p.write_text('{"close_douyin_on_exit": false}', encoding="utf-8")
    assert core.load_config(str(p))["close_douyin_on_exit"] is False


def test_stop_capture_close_douyin_kills_without_restart(tmp_path, monkeypatch):
    (tmp_path / "douyin.exe").write_bytes(b"")
    cfg = _cfg(tmp_path)
    calls = []
    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "kill_aux", lambda *a, **k: None)
    monkeypatch.setattr(core, "snapshot", lambda c: {"mitm_pids": [], "browser_worker_pids": []})
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "clean_system_proxy", lambda p, log=None: (False, []))
    monkeypatch.setattr(core, "get_douyin_proxied_procs", lambda c: [object()])
    monkeypatch.setattr(core, "restore_browsers_plain", lambda *a, **k: ([], []))
    monkeypatch.setattr(core, "cleanup_background_processes", lambda c, log=None: ([], []))
    monkeypatch.setattr(core, "close_douyin", lambda c, log=None: calls.append("close") or (True, "抖音已关闭"))
    monkeypatch.setattr(core, "restart_douyin", lambda *a, **k: calls.append("restart") or (True, "ok"))

    ok, msg = core.stop_capture(cfg, close_douyin_on_exit=True)
    assert ok is True
    assert calls == ["close"]  # 只关闭，不重启


def test_stop_capture_default_still_restores_douyin(tmp_path, monkeypatch):
    (tmp_path / "douyin.exe").write_bytes(b"")
    cfg = _cfg(tmp_path)
    calls = []
    monkeypatch.setattr(core, "clear_upstream_fallback", lambda: None)
    monkeypatch.setattr(core, "kill_aux", lambda *a, **k: None)
    monkeypatch.setattr(core, "snapshot", lambda c: {"mitm_pids": [], "browser_worker_pids": []})
    monkeypatch.setattr(core, "_clear_bili_hb", lambda: None)
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "clean_system_proxy", lambda p, log=None: (False, []))
    monkeypatch.setattr(core, "get_douyin_proxied_procs", lambda c: [object()])
    monkeypatch.setattr(core, "restore_browsers_plain", lambda *a, **k: ([], []))
    monkeypatch.setattr(core, "cleanup_background_processes", lambda c, log=None: ([], []))
    monkeypatch.setattr(core, "close_douyin", lambda c, log=None: calls.append("close") or (True, "ok"))
    monkeypatch.setattr(core, "ensure_douyin_exe", lambda c: cfg["douyin_exe"])
    monkeypatch.setattr(core, "restart_douyin", lambda *a, **k: calls.append("restart") or (True, "ok"))

    ok, _ = core.stop_capture(cfg)
    assert ok is True
    assert calls == ["restart"]  # 默认：以普通模式重启（旧行为不变）


# ---- 浏览器死代理 / 端口变化恢复 ----
def test_browser_proxied_ours_dead_port(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "get_browser_main_procs",
                        lambda key: [_Proc(["--proxy-server=http://127.0.0.1:19999"])])
    monkeypatch.setattr(core, "port_listening", lambda p, host=None: False)
    # 端口没人监听 → 残留死代理，判定为“我们的”，需要恢复
    assert core.browser_proxied_ours("edge", 18082) is True


def test_browser_proxied_ours_external_live_port_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "get_browser_main_procs",
                        lambda key: [_Proc(["--proxy-server=http://127.0.0.1:18020"])])
    monkeypatch.setattr(core, "port_listening", lambda p, host=None: True)
    monkeypatch.setattr(core, "_our_mitm_pid_on_port", lambda p: 0)  # 监听者是外部程序
    assert core.browser_proxied_ours("edge", 18082) is False


def test_browser_proxied_ours_current_port(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "get_browser_main_procs",
                        lambda key: [_Proc(["--proxy-server=http://127.0.0.1:18082"])])
    assert core.browser_proxied_ours("edge", 18082) is True


# ---- 系统代理只清自己的端口 ----
def _sys_proxy_stub(monkeypatch, en, srv, listening_ports, our_ports):
    monkeypatch.setattr(core, "read_system_proxy", lambda: (en, srv))
    monkeypatch.setattr(core, "port_listening",
                        lambda p, host=None: int(p) in listening_ports)
    monkeypatch.setattr(core, "_port_owned_by_our_mitm",
                        lambda p: int(p) in our_ports)
    monkeypatch.setattr(core, "original_proxy_server", lambda: "")


def test_clean_system_proxy_preserves_external_dead_port(tmp_path, monkeypatch):
    writes = []
    monkeypatch.setattr(core, "_reg_set", lambda n, v, t: writes.append((n, v)))
    _sys_proxy_stub(monkeypatch, en=1, srv="http=127.0.0.1:18020", listening_ports=set(), our_ports=set())
    changed, notes = core.clean_system_proxy(18082)
    # 18020 是外部代理（Hiddify）短暂没监听的端口，绝不能关掉或清空
    assert changed is False
    assert writes == []


def test_clean_system_proxy_clears_own_dead_port(tmp_path, monkeypatch):
    writes = []
    monkeypatch.setattr(core, "_reg_set", lambda n, v, t: writes.append((n, v)))
    _sys_proxy_stub(monkeypatch, en=1, srv="http=127.0.0.1:18082", listening_ports=set(), our_ports=set())
    changed, notes = core.clean_system_proxy(18082)
    assert changed is True
    assert any(n == "ProxyEnable" and v == 0 for n, v in writes)


def test_clean_system_proxy_clears_own_live_port(tmp_path, monkeypatch):
    writes = []
    monkeypatch.setattr(core, "_reg_set", lambda n, v, t: writes.append((n, v)))
    _sys_proxy_stub(monkeypatch, en=1, srv="http=127.0.0.1:18082",
                    listening_ports={18082}, our_ports={18082})
    changed, notes = core.clean_system_proxy(18082)
    assert changed is True
    assert any(n == "ProxyEnable" and v == 0 for n, v in writes)
