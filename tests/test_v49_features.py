# -*- coding: utf-8 -*-
"""v4.9.0 回归测试：高级功能总开关 + 下载器推荐参数（参考猫抓 / res-downloader / N_m3u8DL-RE 的参数与功能启发）。"""
import json
import os

import pytest

import app_core as core
import browser_addon as ba
import browser_worker as bw
import resource_filter as rf


def _flag_file_with(ba_mod, path, adv):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"feature_flags": {"advanced_features": bool(adv)}}, f)
    ba_mod._FF_CACHE["mtime"] = "init"
    ba_mod._FF_CACHE["flags"] = {}


def _worker_snap(flags):
    bw._FLAGS_TLS.snap = dict(flags)


@pytest.fixture(autouse=True)
def _clear_worker_flags():
    bw._FLAGS_TLS.snap = None
    yield
    bw._FLAGS_TLS.snap = None


# ----------------------------------------------------------------------
# 默认值 / 版本 / 校验
# ----------------------------------------------------------------------
def test_v49_version_flags_and_recommended_defaults():
    assert core.APP_VERSION == "5.2.7"
    flags = core.DEFAULT_FEATURE_FLAGS
    assert len(flags) == 29
    assert list(flags.keys())[0] == "advanced_features"
    assert flags["advanced_features"] is True
    assert core.DEFAULT_CONFIG["feature_flags"]["advanced_features"] is True
    assert core.DEFAULT_DOWNLOAD_PARAMS == {
        "dl_fragment_concurrency": 6,
        "dl_retry_count": 7,
        "dl_socket_timeout": 30,
        "dl_retry_backoff_ms": 500,
        "dl_parallel_connections": 3,
        "dl_min_part_mb": 1,
    }
    for k, v in core.DEFAULT_DOWNLOAD_PARAMS.items():
        assert core.DEFAULT_CONFIG[k] == v
    assert core.DEFAULT_CONFIG["capture_ext_block"] == "ts,m4s,srt,vtt,ass"
    assert core.YTDLP_FRAGMENT_CONCURRENCY_NORMAL == "6"


def test_v49_dl_param_normalization_and_validation():
    assert core._norm_dl_param("dl_fragment_concurrency", 999) == 16
    assert core._norm_dl_param("dl_fragment_concurrency", 0) == 1
    assert core._norm_dl_param("dl_retry_count", "oops") == 7
    assert core._norm_dl_param("dl_retry_backoff_ms", 250) == 250
    assert core._norm_dl_params({"dl_retry_count": 12})["dl_retry_count"] == 12
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["language"] = "zh"
    cfg["dl_fragment_concurrency"] = 99
    cfg["dl_retry_count"] = "x"
    errs = core.validate_config(cfg, require_douyin=False)
    assert any("分片并发" in e for e in errs)
    assert any("重试次数" in e for e in errs)
    # 高级功能关闭时跳过高级校验（含下载参数校验）
    cfg["feature_flags"] = dict(cfg["feature_flags"], advanced_features=False)
    assert core.validate_config(cfg, require_douyin=False) == []


# ----------------------------------------------------------------------
# 下发 / 保存 / 运行时设置 净空
# ----------------------------------------------------------------------
def test_v49_worker_env_advanced_on_and_off(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "FFMPEG", str(tmp_path / "missing.exe"))
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["filename_template"] = "{title}_{id}"
    cfg["audio_langs"] = "zh,en"
    cfg["subtitle_langs"] = "zh"
    cfg["subtitle_mode"] = "embed"
    cfg["download_sections"] = "00:01-00:05"
    cfg["live_from_start"] = True
    cfg["live_segment_minutes"] = 10
    cfg["site_filter_mode"] = "blacklist"
    cfg["site_filter_list"] = ["youtube.com"]
    cfg["ad_filter_keywords"] = "customad"
    cfg["tls_passthrough"] = "bank.example.com"
    cfg["deep_sniff_hosts"] = "example.com"
    cfg["hls_custom_key"] = "00" * 16
    cfg["hls_custom_iv"] = "11" * 16
    cfg["sniff_queue_mode"] = "manual"
    cfg["capture_ext_block"] = "ts,jpg"
    cfg["dl_fragment_concurrency"] = 12
    cfg["dl_retry_count"] = 9
    cfg["dl_socket_timeout"] = 45
    cfg["dl_retry_backoff_ms"] = 800
    cfg["dl_parallel_connections"] = 5
    cfg["dl_min_part_mb"] = 2
    env = core._worker_env(str(tmp_path), "", cfg)
    assert env["DY_ADVANCED_FEATURES"] == "1"
    assert env["DY_FILENAME_TEMPLATE"] == "{title}_{id}"
    assert env["DY_LIVE_SEGMENT_SECONDS"] == "600"
    assert env["DY_SNIFF_QUEUE_MODE"] == "manual"
    assert env["DY_HLS_CUSTOM_KEY"] == "00" * 16
    assert env["DY_DL_FRAGMENT_CONCURRENCY"] == "12"
    assert env["DY_DL_RETRY_COUNT"] == "9"
    assert env["DY_DL_SOCKET_TIMEOUT"] == "45"
    assert env["DY_DL_RETRY_BACKOFF_MS"] == "800"
    assert env["DY_DL_PARALLEL_CONNECTIONS"] == "5"
    assert env["DY_DL_MIN_PART_MB"] == "2"
    # 高级功能总开关关闭：所有高级 env 净空、下载参数回退推荐默认
    cfg["feature_flags"] = dict(cfg["feature_flags"], advanced_features=False)
    env2 = core._worker_env(str(tmp_path), "", cfg)
    assert env2["DY_ADVANCED_FEATURES"] == "0"
    assert env2["DY_FILENAME_TEMPLATE"] == ""
    assert env2["DY_AUDIO_LANGS"] == "" and env2["DY_SUBTITLE_LANGS"] == ""
    assert env2["DY_DOWNLOAD_SECTIONS"] == ""
    assert env2["DY_LIVE_FROM_START"] == "0" and env2["DY_LIVE_SEGMENT_SECONDS"] == "0"
    assert json.loads(env2["DY_SITE_FILTER"]) == {"mode": "off", "items": []}
    assert env2["DY_AD_FILTER_KEYWORDS"] == ""
    assert env2["DY_TLS_PASSTHROUGH"] == "" and env2["DY_DEEP_SNIFF_HOSTS"] == ""
    assert env2["DY_HLS_CUSTOM_KEY"] == "" and env2["DY_HLS_CUSTOM_IV"] == ""
    assert env2["DY_SNIFF_QUEUE_MODE"] == "auto"
    assert json.loads(env2["DY_RESOURCE_FILTER"]) == rf.normalize_rules({})
    for k, v in core.DEFAULT_DOWNLOAD_PARAMS.items():
        ek = "DY_" + k.upper()
        assert env2[ek] == str(v)


def test_v49_save_config_and_runtime_clear_rules_when_advanced_off(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setattr(core, "FEATURE_FLAGS_FILE", str(tmp_path / "feature_flags.json"))
    monkeypatch.setattr(core, "TLS_RULES_FILE", str(tmp_path / "tls_passthrough.txt"))
    monkeypatch.setattr(core, "DEEP_SNIFF_RULES_FILE", str(tmp_path / "deep_sniff_hosts.txt"))
    monkeypatch.setattr(core, "RESOURCE_FILTER_FILE", str(tmp_path / "resource_filter.json"))
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "capture"))
    monkeypatch.setattr(core, "RUNTIME_SETTINGS", str(tmp_path / "capture" / "runtime_settings.json"))
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["save_dir"] = str(tmp_path / "save")
    cfg["link_dir"] = str(tmp_path / "link")
    cfg["tls_passthrough"] = "bank.example.com, *.paypal.com"
    cfg["deep_sniff_hosts"] = "ixigua.com"
    cfg["sniff_queue_mode"] = "manual"
    cfg["capture_ext_block"] = "ts,jpg"
    cfg["dl_retry_count"] = 9
    # 先以高级开启保存：规则文件应有内容，配置应规整
    core.save_config(cfg)
    saved = json.load(open(core.CONFIG, "r", encoding="utf-8"))
    assert saved["dl_retry_count"] == 9
    assert "bank.example.com" in open(core.TLS_RULES_FILE, "r", encoding="utf-8").read()
    assert "ixigua.com" in open(core.DEEP_SNIFF_RULES_FILE, "r", encoding="utf-8").read()
    rf_data = json.load(open(core.RESOURCE_FILTER_FILE, "r", encoding="utf-8"))
    assert "ts" in rf_data.get("ext_block", [])
    assert core.save_runtime_settings(cfg) is True
    rt = json.load(open(core.RUNTIME_SETTINGS, "r", encoding="utf-8"))
    assert rt["sniff_queue_mode"] == "manual" and "ts" in rt["resource_filter"]["ext_block"]
    # 关闭高级功能：规则文件净空，但配置值保留不删除
    cfg["feature_flags"] = dict(cfg["feature_flags"], advanced_features=False)
    core.save_config(cfg)
    saved2 = json.load(open(core.CONFIG, "r", encoding="utf-8"))
    assert saved2["feature_flags"]["advanced_features"] is False
    assert saved2["tls_passthrough"] == core.normalize_tls_passthrough("bank.example.com, *.paypal.com")
    assert "bank.example.com" in saved2["tls_passthrough"] and "*.paypal.com" in saved2["tls_passthrough"]
    assert saved2["deep_sniff_hosts"] == "ixigua.com"
    assert saved2["sniff_queue_mode"] == "manual"
    assert saved2["dl_retry_count"] == 9
    assert open(core.TLS_RULES_FILE, "r", encoding="utf-8").read().strip() == ""
    assert open(core.DEEP_SNIFF_RULES_FILE, "r", encoding="utf-8").read().strip() == ""
    rf_off = json.load(open(core.RESOURCE_FILTER_FILE, "r", encoding="utf-8"))
    assert rf_off == rf.normalize_rules({})
    ff = json.load(open(core.FEATURE_FLAGS_FILE, "r", encoding="utf-8"))
    assert ff["feature_flags"]["advanced_features"] is False
    assert core.save_runtime_settings(cfg) is True
    rt2 = json.load(open(core.RUNTIME_SETTINGS, "r", encoding="utf-8"))
    assert rt2["sniff_queue_mode"] == "auto"
    assert rt2["resource_filter"] == rf.normalize_rules({})


# ----------------------------------------------------------------------
# yt-dlp 参数 / worker
# ----------------------------------------------------------------------
def test_v49_build_ytdlp_args_recommended_custom_and_switch_off(tmp_path):
    cfg = dict(core.DEFAULT_CONFIG)
    args = core.build_ytdlp_args("https://x/v", cfg, str(tmp_path))
    assert args[args.index("--concurrent-fragments") + 1] == "6"
    assert args[args.index("--retries") + 1] == "7"
    assert args[args.index("--fragment-retries") + 1] == "7"
    assert args[args.index("--socket-timeout") + 1] == "30"
    # 自定义推荐参数生效
    cfg2 = dict(cfg, dl_fragment_concurrency=12, dl_retry_count=4, dl_socket_timeout=75)
    args2 = core.build_ytdlp_args("https://x/v", cfg2, str(tmp_path))
    assert args2[args2.index("--concurrent-fragments") + 1] == "12"
    assert args2[args2.index("--retries") + 1] == "4"
    assert args2[args2.index("--fragment-retries") + 1] == "4"
    assert args2[args2.index("--socket-timeout") + 1] == "75"
    # 安全模式：重试 2 / 分片 4 / 并发 1
    cfg_safe = dict(cfg2, capture_mode="safe")
    args_s = core.build_ytdlp_args("https://x/v", cfg_safe, str(tmp_path))
    assert args_s[args_s.index("--retries") + 1] == "2"
    assert args_s[args_s.index("--fragment-retries") + 1] == "4"
    assert args_s[args_s.index("--concurrent-fragments") + 1] == "1"
    # 高级功能关闭：高级参数全部忽略并回退推荐默认；合集/命名模板/字幕/时间段不生效
    cfg_off = dict(cfg, filename_template="{title}_{id}", audio_langs="zh", subtitle_langs="zh",
                   download_sections="00:01-00:05", link_playlist=True,
                   live_from_start=True, dl_fragment_concurrency=12, dl_retry_count=4,
                   dl_socket_timeout=75)
    cfg_off["feature_flags"] = dict(cfg_off["feature_flags"], advanced_features=False)
    args_off = core.build_ytdlp_args("https://x/v", cfg_off, str(tmp_path))
    assert args_off[args_off.index("--concurrent-fragments") + 1] == "6"
    assert args_off[args_off.index("--retries") + 1] == "7"
    assert args_off[args_off.index("--fragment-retries") + 1] == "7"
    assert args_off[args_off.index("--socket-timeout") + 1] == "30"
    assert "--yes-playlist" not in args_off and "--no-playlist" in args_off
    assert "-S" not in args_off and "--write-subs" not in args_off
    assert "--download-sections" not in args_off and "--live-from-start" not in args_off
    assert args_off[args_off.index("-o") + 1] == "%(title).80B_%(id)s.%(ext)s"


def test_v49_worker_dl_params_read_clamped_and_switch_off(monkeypatch):
    for k, v in (("DY_DL_FRAGMENT_CONCURRENCY", "5"), ("DY_DL_RETRY_COUNT", "11"),
                 ("DY_DL_SOCKET_TIMEOUT", "45"), ("DY_DL_RETRY_BACKOFF_MS", "700"),
                 ("DY_DL_PARALLEL_CONNECTIONS", "5"), ("DY_DL_MIN_PART_MB", "2")):
        monkeypatch.setenv(k, v)
    _worker_snap({"advanced_features": True, "concurrent_fragments": True})
    p = bw._dl_params()
    assert p == {"dl_fragment_concurrency": 5, "dl_retry_count": 11, "dl_socket_timeout": 45,
                 "dl_retry_backoff_ms": 700, "dl_parallel_connections": 5, "dl_min_part_mb": 2}
    monkeypatch.setenv("DY_DL_RETRY_COUNT", "999")
    assert bw._dl_params()["dl_retry_count"] == 12
    monkeypatch.setenv("DY_DL_RETRY_COUNT", "oops")
    assert bw._dl_params()["dl_retry_count"] == 7
    monkeypatch.setenv("DY_DL_RETRY_COUNT", "11")
    # 高级功能关闭：一律回退推荐默认
    _worker_snap({"advanced_features": False, "concurrent_fragments": True})
    assert bw._dl_params() == dict(bw._DEFAULT_DL_PARAMS)
    assert bw._frag_concurrency_arg() == "6"
    # 分片并发开关关闭 / 安全模式固定 1 路
    _worker_snap({"advanced_features": True, "concurrent_fragments": False})
    assert bw._frag_concurrency_arg() == "1"
    _worker_snap({"advanced_features": True, "concurrent_fragments": True})
    assert bw._frag_concurrency_arg() == "5"
    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    assert bw._frag_concurrency_arg() == "1"


def test_v49_worker_parallel_parts_use_recommended_params(monkeypatch):
    monkeypatch.setenv("DY_DL_PARALLEL_CONNECTIONS", "5")
    monkeypatch.setenv("DY_DL_MIN_PART_MB", "2")
    _worker_snap({"advanced_features": True})
    parts = bw._parallel_parts_for(20 * 1024 * 1024)
    assert len(parts) == 5
    assert parts[0][0] == 0 and parts[-1][1] == 20 * 1024 * 1024 - 1
    for i in range(1, len(parts)):
        assert parts[i][0] == parts[i - 1][1] + 1
    # 高级关闭回退默认：9MB -> 3 段、1MB 目标
    _worker_snap({"advanced_features": False})
    assert len(bw._parallel_parts_for(9 * 1024 * 1024)) == 3
    assert len(bw._parallel_parts_for(4 * 1024 * 1024)) == 3


def test_v49_worker_advanced_off_ignores_saved_advanced_env(monkeypatch):
    monkeypatch.setenv("DY_FILENAME_TEMPLATE", "{site}_{id}")
    monkeypatch.setenv("DY_SITE_FILTER", json.dumps({"mode": "blacklist", "items": ["youtube.com"]}))
    monkeypatch.setattr(bw, "SITE_FILTER", {"mode": "blacklist", "items": ["youtube.com"]})
    monkeypatch.setenv("DY_AD_FILTER_KEYWORDS", "customtag")
    monkeypatch.setenv("DY_HLS_CUSTOM_KEY", "00" * 16)
    _worker_snap({"advanced_features": False})
    assert bw._ytdlp_outtmpl_env() == "%(title).80B_%(id)s.%(ext)s"
    assert bw._extra_ytdlp_args(ffmpeg="ffmpeg") == []
    assert bw._site_filter_hit({"site": "YouTube", "url": "https://youtube.com/watch?v=1"}) == ""
    assert "customtag" not in bw._ad_keywords()
    assert bw._render_save_name({"title": "T", "id": "1", "site": "s"}, ".mp4", "T_1") == "T_1.mp4"
    assert bw._live_monitor_tick() == 0
    # 开启后同一批环境变量恢复生效
    _worker_snap({"advanced_features": True})
    assert bw._ytdlp_outtmpl_env() == "%(extractor)s_%(id)s.%(ext)s"
    assert "customtag" in bw._ad_keywords()
    assert bw._site_filter_hit({"site": "YouTube", "url": "https://youtube.com/watch?v=1"}) != ""


# ----------------------------------------------------------------------
# 插件 addon 侧门控
# ----------------------------------------------------------------------
def test_v49_addon_gates_for_advanced_features(monkeypatch, tmp_path):
    ff = tmp_path / "feature_flags.json"
    monkeypatch.setattr(ba, "FEATURE_FLAGS_FILE", ff)
    monkeypatch.setattr(ba, "ROOT", str(tmp_path))
    monkeypatch.setattr(ba, "TLS_RULES_FILE", str(tmp_path / "tls_passthrough.txt"))
    ba._TLS_RULES_CACHE["key"] = "init"
    ba._TLS_RULES_CACHE["rules"] = None
    with open(ba.TLS_RULES_FILE, "w", encoding="utf-8") as f:
        f.write("bank.example.com\n")
    with open(tmp_path / "runtime_settings.json", "w", encoding="utf-8") as f:
        json.dump({"sniff_queue_mode": "manual"}, f)
    # 开启：用户规则/手动入队/深度嗅探均生效
    _flag_file_with(ba, str(ff), True)
    assert ba._flag("advanced_features") is True
    assert (False, "bank.example.com") in ba._load_tls_rules()
    assert ba._runtime_sniff_queue_mode() == "manual"
    assert ba._deep_sniff_allowed("ixigua.com") is True
    # 关闭：忽略用户 TLS 规则（保留内置）、强制 auto、深度嗅探禁用
    _flag_file_with(ba, str(ff), False)
    assert ba._flag("advanced_features") is False
    rules = ba._load_tls_rules()
    assert (False, "bank.example.com") not in rules
    assert (False, "accounts.google.com") in rules
    assert ba._runtime_sniff_queue_mode() == "auto"
    assert ba._deep_sniff_allowed("ixigua.com") is False


# ----------------------------------------------------------------------
# GUI 静态检查（不启动 Qt 窗口）
# ----------------------------------------------------------------------
def test_v49_gui_has_master_switch_and_download_param_controls():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "src", "douyin_helper.py"), "r", encoding="utf-8").read()
    keys = [row[0] for row in core.FEATURE_FLAG_HELP]
    assert keys.index("advanced_features") < keys.index("concurrent_fragments")
    assert "core.FEATURE_FLAG_HELP" in src
    assert "6 路" in src and "8 streams" not in src
    for name in ("spn_dl_frag_conc", "spn_dl_retries", "spn_dl_timeout", "spn_dl_backoff",
                 "spn_dl_conns", "spn_dl_minpart", "reset_recommended_params",
                 "_sync_advanced_panel", "lbl_adv_title", "self.card5"):
        assert name in src
    assert '"dl_retry_count": (int(self.spn_dl_retries.value())' in src
    assert '"dl_parallel_connections", "dl_min_part_mb"' in src