# -*- coding: utf-8 -*-
"""v5.2.1 审计修复回归：后处理选项别名、账号档案接入链接下载、API/MCP/CLI 严格校验、
资源过滤白名单绕过修复、自动化边界、worker 后处理异常恢复。"""
import json
import os
import subprocess
import types

import pytest

import app_core as core
import auth_profiles as ap
import automation as auto
import browser_worker as bw
import postprocess as pp
import resource_filter as rf
import vc_api
import vc_cli
import vc_mcp


# ---------------- 后处理选项别名 / 时间 / 视频轨 ----------------
def test_v521_option_key_alias_and_remove_source_precedence():
    assert pp.option_key_for("post_remove_source") == "remove_source"
    assert pp.option_key_for("remove_source") == "remove_source"
    assert pp.option_key_for("post_resolution") == "resolution"
    assert pp.option_key_for("resolution") == "resolution"
    assert pp.option_key_for("burn_subtitles") == "burn_subtitles"
    assert pp.option_key_for("post_burn_subtitles") == "burn_subtitles"
    assert pp.option_key_for("post_nonexistent_key") == ""
    # 旧键 post_remove_source 必须压过规范键 remove_source（load_config 中两者常同时存在）
    o1 = pp.options_from_config({"remove_source": False, "post_remove_source": True})
    assert o1["remove_source"] is True
    o2 = pp.options_from_config({"remove_source": True, "post_remove_source": False})
    assert o2["remove_source"] is False
    o3 = pp.options_from_config({"remove_source": True})
    assert o3["remove_source"] is True


def test_v521_postprocess_time_strict_and_verify_not_trigger():
    o = pp.normalize_options({"verify": False}, env={})
    assert o["verify"] is False
    assert pp.needs_processing(o) is False
    assert pp._time_to_seconds("1:02:03.5") == pytest.approx(3723.5)
    assert pp._time_to_seconds("1:99") == 0.0
    assert pp._time_to_seconds("10:99:00") == 0.0
    errs = pp.validate_options({"start_time": "1:99"})
    assert any("时间" in e or "start" in e.lower() for e in errs)


def test_v521_select_video_stream_and_needs_main_rewrite_consistency():
    probe = {"video_streams": [{"track": 0, "codec": "hevc"}, {"track": 1, "codec": "h264"}]}
    o = pp.normalize_options({"video_track": "1", "embed_subtitles": True, "subtitle_tracks": "none"}, env={})
    sel = pp._select_video_stream(o, probe)
    assert sel.get("track") == 1 and sel.get("codec") == "h264"
    # subtitle_tracks 显式指定但无可用字幕时：needs_processing 与 main_change 应一致（不应触发主重写）
    o2 = pp.normalize_options({"embed_subtitles": True, "subtitle_tracks": "3"}, env={})
    assert pp.needs_processing(o2) is True
    assert pp._needs_main_rewrite(o2, [], [], False, {}, "") is True


# ---------------- 账号档案：请求头/Cookie/临时文件/链接下载接入 ----------------
def test_v521_auth_profiles_header_case_and_cookie_domain(tmp_path):
    h = ap.parse_headers("X-Test: 1\nx-test: 2\nUser-Agent: UA1\nHost: evil")
    assert h == {"x-test": "2", "User-Agent": "UA1"}
    prof = ap.sanitize_profile({"name": "a", "domains": "example.com",
                                "headers": {"User-Agent": "HeaderUA", "X-A": "1"},
                                "user_agent": "ProfileUA",
                                "enabled": "false", "updated": "nan"})
    assert prof["enabled"] is False
    assert prof["updated"] > 0
    assert prof["user_agent"] == "ProfileUA"
    assert "User-Agent" not in prof["headers"]
    assert ap._as_bool("off") is False and ap._as_bool("bogus", True) is True
    assert ap._safe_float("inf") == 0.0
    fp = ap.cookie_file_for({"domains": ["example.com"], "cookie_header": "a=1; b=2"}, url="https://example.com/")
    try:
        lines = [x for x in open(fp, encoding="utf-8").read().splitlines() if x and not x.startswith("#")]
        assert all(x.startswith(".example.com\tTRUE\t/") for x in lines), lines
        assert any("\ta\t1" in x for x in lines) and any("\tb\t2" in x for x in lines)
    finally:
        os.remove(fp)
    fp2 = ap.cookie_file_for({"domains": [], "cookie_header": "c=3"}, url="https://www.example.org/x")
    try:
        assert "\t.www.example.org\tTRUE\t/" in "\t".join(open(fp2, encoding="utf-8").read().splitlines())
    finally:
        os.remove(fp2)
    assert ap.cookie_file_for({"domains": ["example.com"], "cookie_header": ""}) == ""


def test_v521_link_auth_profile_cookie_merge_and_ytdlp_args(tmp_path, monkeypatch):
    pfile = tmp_path / "accounts.json"
    monkeypatch.setenv("DY_ACCOUNT_PROFILES_FILE", str(pfile))
    prof = ap.add_profile({"name": "acc", "domains": "example.com,sub.example.com",
                           "cookie": "SESS=profile; extra=1",
                           "headers": {"X-Test": "v", "Referer": "https://ref.example/"},
                           "user_agent": "MyUA"})
    pid = prof["id"]
    url = "https://www.example.com/video/1"
    monkeypatch.setattr(core, "_link_cookie_records", lambda u: [
        (".example.com", "TRUE", "/", "FALSE", 0, "SESS", "browser", 1),
        (".example.com", "TRUE", "/", "FALSE", 0, "B", "2", 1),
    ])
    cfg = {"active_account_profile": pid}
    assert core._link_auth_profile(url, cfg)["id"] == pid
    # 不指定 id 时按域名自动匹配
    assert core._link_auth_profile(url, {})["id"] == pid
    assert core._link_auth_profile("https://other.invalid/x", {}) is None

    hdr = core._link_cookie_header(url, cfg)
    assert "SESS=profile" in hdr and "B=2" in hdr and "extra=1" in hdr
    assert "SESS=browser" not in hdr
    hdr2 = core._link_cookie_header_cfg(url, cfg)
    assert hdr2 == hdr

    jar = core._link_cookie_jar_for(url, cfg)
    try:
        assert jar and os.path.isfile(jar)
        lines = [x for x in open(jar, encoding="utf-8").read().splitlines() if x and not x.startswith("#")]
        assert any("SESS\tprofile" in x for x in lines)
        assert not any("SESS\tbrowser" in x for x in lines)
        assert any("B\t2" in x for x in lines) and any("extra\t1" in x for x in lines)
        assert all(x.startswith(".example.com\tTRUE\t") for x in lines)
    finally:
        if jar and os.path.exists(jar):
            os.remove(jar)

    args = core._link_auth_ytdlp_args(url, cfg)
    assert "--user-agent" in args and "MyUA" in args
    assert "--add-header" in args and "X-Test:v" in args
    assert any(x.lower().startswith("referer:") for x in args)
    assert not any("cookie" in x.lower() for x in args)
    headers = core._link_auth_headers(url, cfg)
    assert headers.get("User-Agent") == "MyUA" and headers.get("X-Test") == "v"


def test_v521_link_cookie_header_cfg_keeps_single_arg_monkeypatch(monkeypatch):
    monkeypatch.setattr(core, "_link_cookie_header", lambda u: "a=1")
    assert core._link_cookie_header_cfg("https://x.example/", {"active_account_profile": "x"}) == "a=1"


def test_v521_insert_before_urls_multiple_and_auth(monkeypatch, tmp_path):
    args = ["python", "-m", "yt_dlp", "--proxy", "", "https://a.example/1.mp4", "https://b.example/2.mp4"]
    out = core._insert_before_urls(args, ["--add-header", "X:1"])
    assert out[-3:] == ["https://a.example/1.mp4", "https://b.example/2.mp4"] or out[-2:] == [
        "https://a.example/1.mp4", "https://b.example/2.mp4"]
    assert out.index("--add-header") < out.index("https://a.example/1.mp4")
    assert out.count("https://a.example/1.mp4") == 1 and out.count("https://b.example/2.mp4") == 1


def test_v521_link_download_passes_profile_headers_and_cookie_jar(monkeypatch, tmp_path):
    pfile = tmp_path / "accounts.json"
    monkeypatch.setenv("DY_ACCOUNT_PROFILES_FILE", str(pfile))
    ap.add_profile({"name": "acc", "domains": "example.com", "cookie": "SESS=profile",
                    "headers": {"X-Test": "v"}, "user_agent": "MyUA"})
    fp = tmp_path / "out.mp4"
    fp.write_bytes(b"x" * 32)
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "browser_cookie_sources", lambda cfg: [])
    monkeypatch.setattr(core, "_link_cookie_records", lambda u: [])
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    calls = []

    class _Proc:
        def __init__(self, lines, rc):
            self.stdout = iter(lines)
            self._rc = rc

        def wait(self, timeout=None):
            return self._rc

        def poll(self):
            return self._rc

    def spawn(args, **kw):
        calls.append(list(args))
        return _Proc(["FILE:%s\n" % fp, "[download] 100.0%\n"], 0)

    monkeypatch.setattr(core, "_spawn_process", spawn)
    cfg = {"link_dir": str(tmp_path), "proxy_mode": "direct", "language": "zh",
           "feature_flags": {"native_site_adapters": False, "advanced_features": False}}
    ok, msg, path = core.run_link_download("https://example.com/video/1", cfg)
    assert ok and path == str(fp)
    assert len(calls) >= 1
    a = calls[0]
    assert "--user-agent" in a and a[a.index("--user-agent") + 1] == "MyUA"
    assert "--add-header" in a and "X-Test:v" in a
    assert "--cookies" in a
    jar = a[a.index("--cookies") + 1]
    assert jar.endswith(".txt") and not os.path.exists(jar)  # 临时 jar 任务结束即删


def test_v521_legacy_config_remove_source_migration_and_cli_flag(tmp_path):
    # v5.1 旧配置只有 remove_source=True（无 post_remove_source 别名），升级后不能被默认 False 覆盖
    legacy = tmp_path / "cfg.json"
    legacy.write_text(json.dumps({"remove_source": True, "post_container": "mp4"}), encoding="utf-8")
    cfg = core.load_config(str(legacy))
    assert cfg["remove_source"] is True and cfg["post_remove_source"] is True
    # CLI --post-remove-source 必须真正落到 remove_source（而非被旧别名默认值压掉）
    monkeypatch_cfg = dict(core.DEFAULT_CONFIG)
    monkeypatch_cfg.update({"remove_source": False, "post_remove_source": False})
    orig_load = core.load_config
    try:
        core.load_config = lambda path=None: dict(monkeypatch_cfg)
        args = types.SimpleNamespace(post_preset="", **{d: None for d, _ in vc_cli._CLI_POST_OPTS})
        args.post_remove_source = True
        built = vc_cli._build_cfg(args)
        assert built["remove_source"] is True and built["post_remove_source"] is True
        args.post_remove_source = False
        built2 = vc_cli._build_cfg(args)
        assert built2["remove_source"] is False and built2["post_remove_source"] is False
    finally:
        core.load_config = orig_load


# ---------------- CLI / API / MCP 严格校验 ----------------
def test_v521_probe_url_rejects_non_dict_json(monkeypatch):
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "resolve_link_proxy", lambda u, c: ("", ""))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(
        returncode=0, stdout="[1, 2, 3]\n", stderr=""))
    data, err = vc_cli._probe_url("https://example.com/v", {"proxy_mode": "direct"})
    assert data is None and "JSON 对象" in err


def test_v521_cli_presets_from_json_aliases_and_explicit_priority(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DY_PP_PRESETS_FILE", str(tmp_path / "presets.json"))
    jf = tmp_path / "p.json"
    jf.write_text(json.dumps({"name": "ignored-name", "options": {
        "post_resolution": "480", "post_video_crf": "26", "post_remove_source": True}}), encoding="utf-8")
    assert vc_cli.main(["post-presets", "save", "--name", "aliaspreset", "--from-json", str(jf)]) == 0
    got = pp.get_preset("aliaspreset")
    assert got["resolution"] == "480" and got["video_crf"] == "26" and got["remove_source"] is True
    # 命令行显式参数覆盖 JSON 里的同义别名
    assert vc_cli.main(["post-presets", "save", "--name", "aliaspreset", "--from-json", str(jf),
                        "--post-resolution", "720"]) == 0
    assert pp.get_preset("aliaspreset")["resolution"] == "720"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"post_does_not_exist": 1}), encoding="utf-8")
    assert vc_cli.main(["post-presets", "save", "--name", "badpreset", "--from-json", str(bad)]) != 0
    assert pp.get_preset("badpreset") is None
    capsys.readouterr()


def test_v521_api_safe_cfg_validation_and_path_redaction(monkeypatch):
    monkeypatch.setattr(core, "load_config", lambda path=None: {
        "link_dir": "/tmp/out", "proxy_mode": "smart", "post_resolution": "720",
        "post_remove_source": False, "link_format": "h264", "video_quality": "best",
        "video_codec": "auto", "link_playlist": False, "live_record_minutes": -1,
    })
    with pytest.raises(ValueError):
        vc_api._safe_cfg({"live_minutes": "abc"})
    with pytest.raises(ValueError):
        vc_api._safe_cfg({"live_minutes": 999})
    with pytest.raises(ValueError):
        vc_api._safe_cfg({"proxy_mode": "bogus"})
    with pytest.raises(ValueError):
        vc_api._safe_cfg({"postprocess": {"no_such_option": 1}})
    with pytest.raises(ValueError):
        vc_api._safe_cfg({"post_preset": "no-such-preset"})
    with pytest.raises(ValueError):
        vc_api._safe_cfg({"postprocess": {"resolution": "not-a-res"}})

    cfg = vc_api._safe_cfg({"live_minutes": 15, "proxy_mode": "direct", "account_profile": "acc-1"})
    assert cfg["live_record_minutes"] == 15 and cfg["proxy_mode"] == "direct"
    assert cfg["active_account_profile"] == "acc-1"
    cfg = vc_api._safe_cfg({"postprocess": {"post_remove_source": True, "post_resolution": "480"}})
    assert cfg["remove_source"] is True and cfg["post_remove_source"] is True
    assert cfg["post_resolution"] == "480"
    clean = vc_api._sanitize_pp_cfg({"burn_subtitles": r"D:\subs\s.srt", "chapters_file": "/a/b/ch.txt",
                                     "post_resolution": "720", "embed_subtitles": True})
    assert clean["burn_subtitles"] == "s.srt" and clean["chapters_file"] == "ch.txt"
    assert clean["post_resolution"] == "720" and clean["embed_subtitles"] is True


def test_v521_mcp_config_unknown_action_and_alias(tmp_path, monkeypatch):
    r = vc_mcp.call_tool("vcg_config", {"action": "bogus"})
    assert r["isError"]
    with pytest.raises(ValueError):
        vc_mcp._cfg_from_args({"live_minutes": 999})
    with pytest.raises(ValueError):
        vc_mcp._cfg_from_args({"proxy_mode": "bogus"})
    with pytest.raises(ValueError):
        vc_mcp._cfg_from_args({"postprocess": {"no_such_option": 1}})

    state = {"cfg": dict(core.DEFAULT_CONFIG)}
    state["cfg"].update({"remove_source": False, "post_remove_source": False,
                         "post_resolution": "720", "post_verify": True})
    monkeypatch.setattr(core, "load_config", lambda path=None: dict(state["cfg"]))
    monkeypatch.setattr(core, "validate_config", lambda cfg, **kw: [])
    monkeypatch.setattr(core, "save_config", lambda cfg, path=None: state.update(cfg=dict(cfg)))
    monkeypatch.setattr(core, "save_runtime_settings", lambda cfg: None)
    r = vc_mcp.call_tool("vcg_config", {"action": "set", "values": {"post_remove_source": True}})
    assert not r["isError"], r
    assert state["cfg"]["remove_source"] is True and state["cfg"]["post_remove_source"] is True

    monkeypatch.setenv("DY_PP_PRESETS_FILE", str(tmp_path / "mcp_presets.json"))
    r = vc_mcp.call_tool("vcg_post_presets", {"action": "save", "name": "mcp-alias",
                                              "options": {"post_resolution": "540", "post_remove_source": True}})
    assert not r["isError"], r
    got = pp.get_preset("mcp-alias")
    assert got["resolution"] == "540" and got["remove_source"] is True
    r = vc_mcp.call_tool("vcg_post_presets", {"action": "save", "name": "mcp-bad",
                                              "options": {"no_such_option": 1}})
    assert r["isError"]
    r = vc_mcp.call_tool("vcg_accounts", {"action": "nope"})
    assert r["isError"]


# ---------------- 资源过滤 / 自动化 / worker ----------------
def test_v521_resource_filter_suffixless_not_bypassed():
    rules = rf.normalize_rules({"ext_allow": "mp4", "mime_allow": "video/"})
    ok, why = rf.check_url("https://cdn.example/stream?id=1", mime="", rules=rules)
    assert not ok and why == "ext_not_allowed"
    ok, why = rf.check_url("https://cdn.example/stream?id=1", mime="video/mp4", rules=rules)
    assert ok, why
    ok, why = rf.check_url("https://cdn.example/v.mp4", mime="", rules=rules)
    assert ok, why
    ok, why = rf.check_url("https://cdn.example/p.jpg", mime="video/mp4", rules=rules)
    assert not ok and why == "ext_not_allowed"


def test_v521_automation_import_weekly_guard_and_atomic_cleanup(tmp_path, monkeypatch):
    f1 = tmp_path / "urls.csv"
    f1.write_text("https://a.example/1\nhttps://b.example/2\n", encoding="utf-8")
    items = auto.import_links_file(str(f1))
    assert [x["url"] for x in items] == ["https://a.example/1", "https://b.example/2"]
    f2 = tmp_path / "with_header.csv"
    f2.write_text("url,title,priority\nhttps://c.example/3,标题,high\n", encoding="utf-8-sig")
    items = auto.import_links_file(str(f2))
    assert len(items) == 1 and items[0]["title"] == "标题" and items[0]["priority"] == "high"
    f3 = tmp_path / "cn.txt"
    f3.write_text("\ufeffhttps://d.example/4\n", encoding="utf-8")
    assert auto.read_text_lines(str(f3)) == ["https://d.example/4"]

    root = str(tmp_path / "auto")
    wk = auto.add_schedule({"url": "https://e.example/5", "at": "2026-12-25 10:00", "repeat": "weekly"}, root=root)
    assert wk["weekday"] == 4  # 2026-12-25 周五
    # 损坏但结构错误的 schedules/queue 文件不能炸
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "schedules.json"), "w", encoding="utf-8") as f:
        json.dump({"schedules": {"bad": 1}}, f)
    assert auto.load_schedules(root) == []
    with open(os.path.join(root, "link_queue.json"), "w", encoding="utf-8") as f:
        json.dump({"items": {"bad": 1}}, f)
    assert auto.load_queue(root) == []

    target = tmp_path / "x.json"
    with monkeypatch.context() as m:
        m.setattr(auto.os, "replace", lambda a, b: (_ for _ in ()).throw(OSError("replace boom")))
        with pytest.raises(OSError):
            auto._write_json_atomic(str(target), {"a": 1})
    assert not target.exists()
    assert list(tmp_path.glob("x.json.tmp-*")) == []


def test_v521_playlist_postprocess_extras_processes_second_to_last(tmp_path, monkeypatch):
    files = [str(tmp_path / n) for n in ("a.mp4", "b.mp4", "c.mp4")]
    for p in files:
        open(p, "wb").write(b"x")
    calls = []

    def fake_pp(fp, url, cfg, on_line=None, cancel_event=None):
        calls.append(fp)
        return fp, "后处理完成：" + os.path.basename(fp)

    monkeypatch.setattr(core, "_apply_link_postprocess", fake_pp)
    out_files, notes = core._postprocess_playlist_extras(files, "https://x.example/pl", {})
    assert out_files == files
    assert calls == files[1:]
    assert "b.mp4" in notes and "c.mp4" in notes


def test_v521_worker_postprocess_exception_rolls_back_done_marker(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"fake")
    monkeypatch.setattr(bw, "_post_opts_now", lambda: {"container": "mkv"})
    bp = types.SimpleNamespace(
        postprocess_file=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    monkeypatch.setattr(bw, "_postprocess", bp)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    events = []
    monkeypatch.setattr(bw, "_event", lambda *a, **k: events.append((a, k)))
    bw._POSTPROCESS_DONE.discard(os.path.normcase(os.path.abspath(str(video))))
    res = bw._apply_postprocess(str(video), info={"webpage_url": "https://x.example/v"})
    assert res == [str(video)]
    assert os.path.normcase(os.path.abspath(str(video))) not in bw._POSTPROCESS_DONE
    assert any("后处理异常" in str(e) for e in events)