# -*- coding: utf-8 -*-
import json
import os

import app_core as core


def test_norm_helpers():
    assert core._norm_capture_mode("safe") == "safe"
    assert core._norm_capture_mode("安全模式") == "safe"
    assert core._norm_capture_mode("whatever") == "normal"
    assert core._norm_link_format("best") == "best"
    assert core._norm_link_format("h264") == "h264"
    assert core._norm_language("English") == "en"
    assert core._norm_language("中文") == "zh"


def test_load_save_config_roundtrip_and_corrupt_backup(tmp_path):
    cfg_path = str(tmp_path / "config.json")
    cfg = core.load_config(cfg_path)
    assert cfg["port"] == 8080
    cfg["port"] = 18080
    cfg["capture_mode"] = "safe"
    cfg["link_format"] = "best"
    cfg["language"] = "en"
    cfg["browser_chrome"] = False
    cfg["live_record_minutes"] = 30
    cfg["save_dir"] = str(tmp_path / "save")
    cfg["link_dir"] = str(tmp_path / "links")
    core.save_config(cfg, cfg_path)
    loaded = core.load_config(cfg_path)
    assert loaded["port"] == 18080
    assert loaded["capture_mode"] == "safe" and loaded["link_format"] == "best"
    assert loaded["language"] == "en" and loaded["browser_chrome"] is False
    assert loaded["live_record_minutes"] == 30
    # Unknown fields are not persisted
    with open(cfg_path, encoding="utf-8") as f:
        raw = json.load(f)
    assert "unknown_field" not in raw
    assert set(raw) == set(core.DEFAULT_CONFIG)
    # Corrupt JSON gets renamed and defaults returned
    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write("{bad json")
    fallback = core.load_config(cfg_path)
    assert fallback == core.DEFAULT_CONFIG
    assert os.path.isfile(cfg_path + ".corrupt")


def test_validate_config_errors_and_ok(tmp_path):
    d1 = tmp_path / "save"
    d2 = tmp_path / "links"
    cfg = dict(core.DEFAULT_CONFIG)
    cfg.update({"save_dir": str(d1), "link_dir": str(d2), "douyin_exe": "",
                "language": "zh", "live_record_minutes": -1})
    assert core.validate_config(cfg) == []
    # English messages when language=en
    cfg["language"] = "en"
    cfg["port"] = 80
    cfg["save_dir"] = ""
    cfg["link_dir"] = str(tmp_path / "afile")
    (tmp_path / "afile").write_text("x")
    cfg["live_record_minutes"] = 181
    cfg["link_format"] = "weird"
    cfg["capture_mode"] = "weird"
    errs = core.validate_config(cfg)
    assert any("Port must be between" in e for e in errs)
    assert any("Save folder cannot be empty" in e for e in errs)
    assert any("points to a file" in e for e in errs)
    assert any("Live recording duration" in e for e in errs)
    assert any("Invalid download format" in e for e in errs)
    assert any("Invalid capture mode" in e for e in errs)
    # non-numeric live minutes / port
    cfg2 = dict(core.DEFAULT_CONFIG, save_dir=str(d1), link_dir=str(d2),
                language="en", port="abc", live_record_minutes="abc")
    errs2 = core.validate_config(cfg2)
    assert any("Port must be a number" in e for e in errs2)
    assert any("Live recording duration must be a number" in e for e in errs2)


def test_save_runtime_settings(tmp_path):
    cfg = {"link_format": "best"}
    assert core.save_runtime_settings(cfg) is True
    with open(core.RUNTIME_SETTINGS, encoding="utf-8") as f:
        data = json.load(f)
    assert data == {"link_format": "best"}
    assert core.save_runtime_settings({"link_format": "weird"}) is True
    with open(core.RUNTIME_SETTINGS, encoding="utf-8") as f:
        assert json.load(f) == {"link_format": "h264"}


def test_extract_url_and_douyin_filter():
    text = "复制这条链接👉 https://v.douyin.com/AbC123/ 打开抖音"
    assert core.extract_url(text) == "https://v.douyin.com/AbC123/"
    assert core.extract_douyin_url(text) == "https://v.douyin.com/AbC123/"
    assert core.extract_douyin_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ") is None
    assert core.extract_url("no link here") is None
    assert core.extract_url("") is None
    assert core.extract_douyin_url("https://www.douyin.com/video/7123456789012345678") == \
        "https://www.douyin.com/video/7123456789012345678"


def test_is_douyin_exe_and_sanitize_filename(tmp_path):
    assert core._is_douyin_exe("") is False
    exe = tmp_path / "douyin.exe"
    exe.write_bytes(b"")
    assert core._is_douyin_exe(str(exe)) is True
    other = tmp_path / "other.exe"
    other.write_bytes(b"")
    assert core._is_douyin_exe(str(other)) is False
    assert core.sanitize_filename('a/b:c*?"<>|\n v') == "abc v"
    assert core.sanitize_filename("") == "视频"
    assert len(core.sanitize_filename("a" * 100, 10)) == 10


def test_worker_env_relays_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:9999")
    cfg = dict(core.DEFAULT_CONFIG)
    cfg.update({"link_format": "best", "capture_mode": "safe",
                "replace_old_on_upgrade": False, "live_record_minutes": 250,
                "bili_capture": False, "douyin_exe": ""})
    env = core._worker_env(str(tmp_path), "http://127.0.0.1:12334", cfg)
    assert "HTTP_PROXY" not in env and "https_proxy" not in env
    assert env["DY_UPSTREAM_PROXY"] == "http://127.0.0.1:12334"
    assert env["DY_OUT_DIR"] == str(tmp_path)
    assert env["DY_LINK_FORMAT"] == "best"
    assert env["DY_CAPTURE_MODE"] == "safe"
    assert env["DY_REPLACE_OLD_ON_UPGRADE"] == "0"
    assert env["DY_LIVE_MAX_SECONDS"] == str(180 * 60)  # clamped
    assert env["DY_BILI_CAPTURE"] == "0"
    assert env["DY_DOUYIN_CAPTURE"] == "0"
    assert env["DY_DATA_DIR"] == core.DATA_DIR
    cfg["live_record_minutes"] = 0
    assert core._worker_env("", "", cfg)["DY_LIVE_MAX_SECONDS"] == "0"
    cfg["live_record_minutes"] = -5
    assert core._worker_env("", "", cfg)["DY_LIVE_MAX_SECONDS"] == "-1"
    cfg["live_record_minutes"] = "bad"
    assert core._worker_env("", "", cfg)["DY_LIVE_MAX_SECONDS"] == "-1"
    # cfg None defaults to enabled capture flags
    env0 = core._worker_env("", "", None)
    assert env0["DY_BILI_CAPTURE"] == "1" and env0["DY_DOUYIN_CAPTURE"] == "1"


def test_build_ytdlp_args_contains_selector_and_proxy(monkeypatch, tmp_path):
    monkeypatch.setattr(core.os.path, "isfile", lambda p: str(p) == core.FFMPEG)
    cfg = {"link_format": "h264", "capture_mode": "normal"}
    args = core.build_ytdlp_args("https://example.com/v", cfg, str(tmp_path), "http://p:1")
    assert args[-1] == "https://example.com/v"
    joined = " ".join(args)
    assert "avc1" in joined and "--merge-output-format mp4" in joined
    assert "--proxy http://p:1" in joined
    cfg["capture_mode"] = "safe"
    args_safe = core.build_ytdlp_args("https://example.com/v", cfg, str(tmp_path))
    assert "--sleep-requests 0.5" in " ".join(args_safe)
    assert "--retries 2" in " ".join(args_safe)
    cfg["link_format"] = "best"
    args_best = core.build_ytdlp_args("https://example.com/v", cfg, str(tmp_path))
    assert "bv*[ext=mp4]+ba[ext=m4a]" in " ".join(args_best)


def test_url_should_use_upstream():
    assert core._url_should_use_upstream("https://www.youtube.com/watch?v=x") is True
    assert core._url_should_use_upstream("https://vimeo.com/123") is True
    assert core._url_should_use_upstream("https://www.bilibili.com/video/BV1xx411c7mD") is False
    assert core._url_should_use_upstream("http://127.0.0.1:8000/v.mp4") is False
    assert core._url_should_use_upstream("http://192.168.1.2/v.mp4") is False
    assert core._url_should_use_upstream("http://nas.local/v.mp4") is False
    assert core._url_should_use_upstream("http://localhost/v.mp4") is False
    assert core._url_should_use_upstream("not a url") is False


def test_translate_event_zh_en_and_fallback():
    ev = {"event": "browser-saved", "title": "My Video", "file": "C:\\x\\a.mp4"}
    zh = core.translate_event(ev, "zh")
    assert "My Video" in zh and "已保存" in zh
    en = core.translate_event(ev, "en")
    assert "My Video" in en and "Saved" in en
    assert core.translate_event({"event": "browser-failed", "title": "X", "err": "timeout"}, "en")
    # Unknown events intentionally return None so the UI can ignore raw/debug rows.
    assert core.translate_event({"event": "some-future-event", "foo": "bar"}, "en") is None
    assert core.translate_event({"event": "skip-saved"}, "en") is None
    # None error should not crash or print literal "None" in normal cases
    out = core.translate_event({"event": "browser-failed", "title": "X", "err": None}, "en")
    assert isinstance(out, str)


def test_translate_event_missing_err_uses_empty():
    en = core.translate_event({"event": "browser-failed", "title": "X"}, "en")
    assert "None" not in en


def test_snapshot_ignores_mitm_from_other_data_dir(monkeypatch):

    class FakeProc:
        def __init__(self, pid, name, cmd):
            self.pid = pid
            self.info = {"pid": pid, "name": name, "cmdline": cmd}

    procs = [
        FakeProc(101, "python.exe", ["python", "worker_mitm.py", "--set",
                                     "confdir=%s\\mitmproxy" % core.DATA_DIR]),
        FakeProc(102, "python.exe", ["python", "C:\\other\\worker_mitm.py",
                                     "--set", "confdir=C:\\other\\data\\mitmproxy"]),
        FakeProc(103, "python.exe", ["python", "worker_guard.py", "--data-dir", core.DATA_DIR]),
        FakeProc(104, "python.exe", ["python", "C:\\other\\worker_guard.py", "--data-dir", "C:\\other"]),
        FakeProc(105, "python.exe", ["python", "browser_worker.py", "--data-dir", core.DATA_DIR]),
        FakeProc(106, "python.exe", ["python", "C:\\other\\browser_worker.py", "--data-dir", "C:\\other"]),
        FakeProc(107, "chrome.exe", ["chrome.exe", "--proxy-server=http://127.0.0.1:8080"]),
    ]
    monkeypatch.setattr(core.psutil, "process_iter", lambda *a, **k: iter(procs))
    monkeypatch.setattr(core, "port_listening", lambda port: False)
    monkeypatch.setattr(core, "_classify_system_proxy",
                        lambda port=None: {"enabled": False, "external": False, "risky": False,
                                           "local": None, "owner": "", "server": "", "upstream_url": ""})
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": "", "chrome": "C:\\chrome.exe"})
    monkeypatch.setattr(core, "browser_proxied_on_port", lambda key, port: False)
    monkeypatch.setattr(core, "get_bili_runtime", lambda cfg: {"installed": False, "exe": "",
                                                               "watching": False})
    cfg = dict(core.DEFAULT_CONFIG)
    snap = core.snapshot(cfg)
    assert snap["mitm_pids"] == [101]
    assert snap["watchdog_pids"] == [103]
    assert snap["browser_worker_pids"] == [105]
    assert snap["browser_proxied_counts"]["chrome"] == 1
    assert snap["browser_ports"]["chrome"] == [8080]
    assert snap["state"] == "abnormal"  # mitm not listening, browser still proxied

def test_proxy_parsing_helpers():
    srv = "http=127.0.0.1:12334;https=127.0.0.1:12334;ftp=10.0.0.2:2121"
    ents = core._proxy_entries_full(srv)
    assert len(ents) == 3
    assert ents[0]["raw"] == "http=127.0.0.1:12334"
    assert ents[0]["local"] is True and ents[0]["port"] == 12334
    assert ents[2]["local"] is False and ents[2]["port"] == 2121
    assert core._first_local_proxy(srv) == ("127.0.0.1", 12334)
    assert core._is_local_proxy_server("http://localhost:7890") is True
    assert core._is_local_proxy_server("http://10.0.0.1:7890") is False
    assert core._proxy_url("::1", 8080) == "http://[::1]:8080"
    assert core._proxy_url("127.0.0.1", 8080, auth="u:p") == "http://u:p@127.0.0.1:8080"
    assert core._host_port_text("::1", 8080) == "[::1]:8080"
    ents_ipv6 = core._proxy_entries_full("http://[::1]:7890")
    assert ents_ipv6 and ents_ipv6[0]["local"] is True and ents_ipv6[0]["host"] == "::1"
    # invalid entries are ignored without raising
    assert core._proxy_entries_full("bad;http=;not a proxy") == []


def test_clean_system_proxy_keeps_running_external_proxy(monkeypatch):
    writes = []
    monkeypatch.setattr(core, "read_system_proxy", lambda: (1, "http=127.0.0.1:12334;https=127.0.0.1:12334"))
    monkeypatch.setattr(core, "port_listening", lambda port, host="127.0.0.1": True)
    monkeypatch.setattr(core, "_port_owned_by_our_mitm", lambda port: False)
    monkeypatch.setattr(core, "_reg_set", lambda *a, **k: writes.append(a))
    changed, notes = core.clean_system_proxy(8080)
    assert changed is False and notes == [] and writes == []


def test_clean_system_proxy_disables_our_leftover(monkeypatch):
    writes = []
    monkeypatch.setattr(core, "read_system_proxy", lambda: (1, "http=127.0.0.1:8080;https=127.0.0.1:8080"))
    monkeypatch.setattr(core, "port_listening", lambda port, host="127.0.0.1": True)
    monkeypatch.setattr(core, "_port_owned_by_our_mitm", lambda port: True)
    monkeypatch.setattr(core, "original_proxy_server", lambda: "")
    monkeypatch.setattr(core, "_reg_set", lambda name, value, typ: writes.append((name, value)))
    changed, notes = core.clean_system_proxy(8080)
    assert changed is True
    assert ("ProxyEnable", 0) in writes
    assert ("ProxyServer", "") in writes


def test_clean_system_proxy_preserves_other_protocol_entries(monkeypatch):
    writes = []
    monkeypatch.setattr(core, "read_system_proxy", lambda: (1, "http=127.0.0.1:8080;ftp=10.0.0.2:2121"))
    monkeypatch.setattr(core, "port_listening", lambda port, host="127.0.0.1": False)
    monkeypatch.setattr(core, "_port_owned_by_our_mitm", lambda port: False)
    monkeypatch.setattr(core, "_reg_set", lambda name, value, typ: writes.append((name, value)))
    changed, notes = core.clean_system_proxy(8080)
    assert changed is True
    assert writes == [("ProxyServer", "ftp=10.0.0.2:2121")]
    assert any("保留" in n for n in notes)


def test_list_saved_videos_and_autolog(tmp_path, monkeypatch):
    for name, data in (("Clip_A_BV1xx411c7mD.mp4", b"a" * 140000),
                       ("另一个_7123456789012345678.mp4", b"b" * 130000),
                       ("ignore.part", b"c" * 100),
                       (".hidden.mp4", b"d" * 100)):
        (tmp_path / name).write_bytes(data)
    import os as _os
    _os.utime(tmp_path / "Clip_A_BV1xx411c7mD.mp4", (1000, 1000))
    _os.utime(tmp_path / "另一个_7123456789012345678.mp4", (2000, 2000))
    items = core.list_saved_videos(str(tmp_path))
    assert [it["name"] for it in items] == ["另一个_7123456789012345678.mp4", "Clip_A_BV1xx411c7mD.mp4"]
    assert items[0]["title"] == "另一个"
    assert items[1]["title"] == "Clip_A"
    items_limited = core.list_saved_videos(str(tmp_path), limit=1)
    assert len(items_limited) == 1

    log = tmp_path / "auto_log.jsonl"
    monkeypatch.setattr(core, "AUTOLOG", str(log))
    with open(log, "w", encoding="utf-8") as f:
        f.write('{"event":"a","n":1}\nnot json\n{"event":"b"}\n')
    rows = core.read_autolog_tail(10)
    assert [r["event"] for r in rows] == ["a", "b"]
    assert core.autolog_size() > 0


def test_link_text_en_prefixes():
    assert core._link_text_en("下载完成") == "Download complete"
    assert core._link_text_en("已保存原片：abc.mp4") == "Original saved: abc.mp4"
    assert core._link_text_en("尝试地址 2/3：cdn.example") == "Trying URL 2/3: cdn.example"
    assert core._link_text_en("找不到的程序") == "找不到的程序"


def test_validate_live_record_minutes():
    base = dict(core.DEFAULT_CONFIG)
    for v, ok in ((-1, True), (0, True), (1, True), (180, True), (181, False), (-2, False)):
        cfg = dict(base, live_record_minutes=v)
        errs = core.validate_config(cfg)
        live_err = [e for e in errs if "直播" in e]
        assert bool(live_err) is (not ok), v


class _FakeProc:
    def __init__(self, lines, rc, on_start=None):
        self.stdout = iter(lines)
        self._rc = rc
        if on_start:
            on_start()

    def wait(self, timeout=None):
        return self._rc

    def poll(self):
        return self._rc

    def kill(self):
        pass


def test_run_link_download_youtube_bot_error_retries_and_succeeds(tmp_path, monkeypatch):
    out = tmp_path / "links"
    cfg = dict(core.DEFAULT_CONFIG, link_dir=str(out), link_format="h264",
               capture_mode="normal", language="zh", port=8080)
    calls = []
    produced = out / "Video_dQw4w9WgXcQ.mp4"

    def fake_popen(args, **kwargs):
        calls.append(list(args))
        if len(calls) == 1:
            return _FakeProc(["ERROR: Sign in to confirm you're not a bot"], 1)
        def make():
            out.mkdir(parents=True, exist_ok=True)
            produced.write_bytes(b"x" * 40000)
        return _FakeProc(["[download] 100%", "FILE:" + str(produced)], 0, on_start=make)

    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": ""})
    monkeypatch.setattr(core, "browser_cookie_sources", lambda cfg: [])
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda url: "")
    monkeypatch.setattr(core.subprocess, "Popen", fake_popen)
    lines = []
    ok, msg, path = core.run_link_download("https://www.youtube.com/watch?v=dQw4w9WgXcQ", cfg,
                                           on_line=lines.append)
    assert ok is True and path == str(produced)
    assert len(calls) == 2
    assert "--extractor-args" not in calls[0]
    assert "youtube:player_client=tv,web_safari,android_vr,ios" in calls[1]
    assert calls[1][-1] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert any("人机验证" in x and "重试" in x for x in lines)


def test_run_link_download_non_youtube_error_does_not_retry(tmp_path, monkeypatch):
    out = tmp_path / "links2"
    cfg = dict(core.DEFAULT_CONFIG, link_dir=str(out), link_format="h264",
               capture_mode="normal", language="zh", port=8080)
    calls = []

    def fake_popen(args, **kwargs):
        calls.append(list(args))
        return _FakeProc(["ERROR: Sign in to confirm you're not a bot"], 1)

    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda port=None: {"url": ""})
    monkeypatch.setattr(core, "browser_cookie_sources", lambda cfg: [])
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda url: "")
    monkeypatch.setattr(core.subprocess, "Popen", fake_popen)
    ok, msg, path = core.run_link_download("https://example.com/video/1", cfg)
    assert ok is False and path == "" and len(calls) == 1
    assert "Sign in" in msg


def test_youtube_link_helpers():
    assert core._is_youtube_link("https://youtu.be/abc")
    assert core._is_youtube_link("https://www.youtube.com/watch?v=abc")
    assert not core._is_youtube_link("https://notyoutube.com/watch?v=abc")
    assert len(core._youtube_link_fallback_arg_sets("https://youtu.be/abc")) == 2
    assert core._youtube_link_fallback_arg_sets("https://example.com/x") == []
    assert core._is_youtube_bot_error("Sign in to confirm you're not a bot")
    assert core._is_youtube_bot_error("confirm you are not a bot")
    assert not core._is_youtube_bot_error("HTTP 403")
