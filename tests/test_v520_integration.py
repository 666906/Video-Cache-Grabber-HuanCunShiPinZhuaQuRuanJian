# -*- coding: utf-8 -*-
"""v5.2.0 集成回归：配置/校验/CLI/API/MCP/worker 对专业后处理的接入。"""
import json
import os
import threading
import urllib.error
import urllib.request

import pytest

import app_core as core
import postprocess as pp
import vc_cli
import vc_api
import vc_mcp


# ======================================================================
# 1. 配置 / 校验 / 环境变量
# ======================================================================
def test_v520_config_defaults_normalize_and_validate():
    cfg = dict(core.DEFAULT_CONFIG)
    assert "post_resolution" in cfg and "post_verify" in cfg and "post_preset" in cfg
    assert cfg["post_verify"] is True and cfg["post_container"] == "auto"
    # 合法高级配置
    cfg["post_resolution"] = "1280x720"
    cfg["post_video_crf"] = "23"
    cfg["post_metadata_override"] = {"title": "测试", "artist": "x"}
    cfg["post_preset"] = "mobile-720p"
    errs = core.validate_config(cfg, require_douyin=False)
    assert not [e for e in errs if "后处理" in e or "Post-processing" in e], errs
    # 非法配置被拦截
    bad = dict(cfg)
    bad["post_resolution"] = "9999wide"
    bad["post_subtitle_convert"] = "docx"
    bad["post_screenshots"] = 99
    bad["post_start_time"] = "00:00:30"
    bad["post_end_time"] = "00:00:10"
    errs2 = core.validate_config(bad, require_douyin=False)
    joined = "\n".join(str(e) for e in errs2)
    assert "分辨率" in joined or "resolution" in joined
    assert "字幕转换" in joined
    assert "截图" in joined
    assert "结束时间" in joined


def test_v520_save_load_roundtrip_and_runtime_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "capture"))
    monkeypatch.setattr(core, "CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setattr(core, "RUNTIME_SETTINGS", str(tmp_path / "capture" / "runtime_settings.json"))
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["save_dir"] = str(tmp_path / "save")
    cfg["link_dir"] = str(tmp_path / "links")
    cfg["post_container"] = "mp4"
    cfg["post_video_codec"] = "h265"
    cfg["post_resolution"] = "720"
    cfg["post_loudnorm"] = True
    cfg["post_screenshots"] = 3
    cfg["post_metadata_override"] = {"title": "T"}
    cfg["post_output_template"] = "{title}_{height}p"
    cfg["post_subtitle_extract"] = "all"
    cfg["post_hardware_fallback"] = False
    core.save_config(cfg)
    loaded = core.load_config()
    assert loaded["post_resolution"] == "720"
    assert loaded["post_video_codec"] == "h265"
    assert loaded["post_loudnorm"] is True and loaded["post_screenshots"] == 3
    assert loaded["post_metadata_override"].get("title") == "T"
    assert loaded["post_output_template"] == "{title}_{height}p"
    assert loaded["post_hardware_fallback"] is False
    assert core.save_runtime_settings(loaded) is True
    with open(core.RUNTIME_SETTINGS, "r", encoding="utf-8") as f:
        rt = json.load(f)
    rtpp = rt["postprocess"]
    for k in ("post_resolution", "post_video_codec", "post_loudnorm", "post_screenshots",
              "post_metadata_override", "post_output_template", "post_hardware_fallback"):
        assert k in rtpp, k
    assert rtpp["post_resolution"] == "720"


def test_v520_worker_env_exports_all_postprocess_options(monkeypatch, tmp_path):
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["post_resolution"] = "720"
    cfg["post_metadata_override"] = {"title": "T"}
    cfg["post_screenshots"] = 2
    cfg["post_verify"] = False
    cfg["post_output_template"] = "{title}_{vcodec}"
    env = core._worker_env(str(tmp_path / "out"), "", cfg)
    assert isinstance(env, dict) and "DY_PP_RESOLUTION" in env
    assert env["DY_PP_RESOLUTION"] == "720"
    assert env["DY_PP_SCREENSHOTS"] == "2"
    assert env["DY_PP_VERIFY"] == "0"
    assert env["DY_PP_OUTPUT_TEMPLATE"] == "{title}_{vcodec}"
    assert json.loads(env["DY_PP_METADATA_OVERRIDE"]) == {"title": "T"}


# ======================================================================
# 2. CLI
# ======================================================================
def test_v520_cli_build_cfg_post_flags_and_preset():
    args = vc_cli.build_parser().parse_args([
        "download", "https://example.com/v", "--post-preset", "mobile-720p",
        "--post-video-crf", "23", "--post-loudnorm", "--post-loudnorm-i", "-18",
        "--post-resolution", "1080", "--no-post-verify", "--post-embed-subtitles",
    ])
    cfg = vc_cli._build_cfg(args)
    assert cfg["post_container"] == "mp4" and cfg["post_video_codec"] == "h264"
    assert cfg["post_video_crf"] == "23"
    assert cfg["post_loudnorm"] is True and float(cfg["post_loudnorm_i"]) == -18.0
    assert cfg["post_resolution"] == "1080"
    assert cfg["post_verify"] is False
    assert cfg["embed_subtitles"] is True
    # 非法值在构建阶段拦截
    bad = vc_cli.build_parser().parse_args(["download", "https://example.com/v", "--post-resolution", "9999wide"])
    with pytest.raises(ValueError):
        vc_cli._build_cfg(bad)
    bad2 = vc_cli.build_parser().parse_args(["download", "https://example.com/v", "--post-preset", "no-such-preset"])
    with pytest.raises(ValueError):
        vc_cli._build_cfg(bad2)


def test_v520_cli_download_passes_postprocess_to_core(monkeypatch, tmp_path, capsys):
    seen = {}

    def fake_dl(url, cfg, on_line=None, on_progress=None):
        seen["url"] = url
        seen["cfg"] = dict(cfg)
        return True, "ok", str(tmp_path / "out.mp4")

    monkeypatch.setattr(vc_cli.core, "run_link_download", fake_dl)
    rc = vc_cli.main(["download", "https://example.com/v", "-o", str(tmp_path), "--json",
                      "--post-container", "mkv", "--post-video-codec", "h265",
                      "--post-video-crf", "26", "--post-screenshots", "2"])
    assert rc == 0, capsys.readouterr()
    cfg = seen["cfg"]
    assert cfg["post_container"] == "mkv" and cfg["post_video_codec"] == "h265"
    assert cfg["post_video_crf"] == "26" and int(cfg["post_screenshots"]) == 2


def test_v520_cli_post_presets_crud(capsys):
    assert vc_cli.main(["post-presets", "list"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] and "mobile-720p" in data["presets"] and data["presets"]["mobile-720p"]["builtin"]
    # 保存自定义预设
    rc = vc_cli.main(["post-presets", "save", "--name", "cli-custom", "--post-resolution", "540",
                      "--post-video-crf", "27", "--post-embed-metadata"])
    assert rc == 0
    capsys.readouterr()
    preset = pp.get_preset("cli-custom")
    assert preset and preset["resolution"] == "540" and preset["video_crf"] == "27"
    assert preset["embed_metadata"] is True
    assert vc_cli.main(["post-presets", "show", "--name", "cli-custom"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["ok"] and shown["name"] == "cli-custom"
    # 不能覆盖/删除内置
    assert vc_cli.main(["post-presets", "save", "--name", "lossless", "--post-resolution", "720"]) != 0
    capsys.readouterr()
    assert vc_cli.main(["post-presets", "delete", "--name", "lossless"]) != 0
    capsys.readouterr()
    assert vc_cli.main(["post-presets", "delete", "--name", "cli-custom"]) == 0
    assert pp.get_preset("cli-custom") is None
    capsys.readouterr()
    assert vc_cli.main(["post-presets", "save", "--name", "bad", "--post-resolution", "nonsense"]) != 0
    capsys.readouterr()


# ======================================================================
# 3. HTTP API
# ======================================================================
def _http(method, url, payload=None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


@pytest.fixture
def api_server():
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), vc_api._Handler)
    srv.vcg_token = ""
    srv.vcg_allow_writes = True  # F-07：测试显式开启无 token 写接口
    srv.vcg_allow_any_out_dir = True  # 测试显式使用 pytest tmp_path 作为下载目录
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    try:
        yield base
    finally:
        srv.shutdown()
        srv.server_close()


def test_v520_api_config_and_presets(api_server):
    code, data = _http("GET", api_server + "/v1/config")
    assert code == 200 and data["ok"]
    post = data["data"]["postprocess"]
    assert "post_resolution" in post and "post_verify" in post and "post_container" in post
    # 保存合法高级设置 + 预设应用
    code, res = _http("POST", api_server + "/v1/config", {
        "post_resolution": "720", "post_video_crf": "25", "post_loudnorm": True,
        "post_preset": "mobile-720p",
    })
    assert code == 200 and res["ok"], res
    cfg = core.load_config()
    assert cfg["post_container"] == "mp4" and cfg["post_video_codec"] == "h264"  # 来自预设
    assert cfg["post_resolution"] == "720" and cfg["post_video_crf"] == "25"  # 显式字段覆盖预设
    assert cfg["post_loudnorm"] is True
    # 非法字段拒绝且不落盘
    before = json.dumps(core.load_config(), sort_keys=True, ensure_ascii=False)
    code, res = _http("POST", api_server + "/v1/config", {"post_resolution": "bad-wide"})
    assert code == 400 and not res["ok"]
    assert json.dumps(core.load_config(), sort_keys=True, ensure_ascii=False) == before
    # 预设管理
    code, res = _http("POST", api_server + "/v1/post-presets", {
        "action": "save", "name": "api-preset",
        "options": {"post_resolution": "480", "post_video_crf": "28"}})
    assert code == 200 and res["ok"], res
    assert pp.get_preset("api-preset")["resolution"] == "480"
    code, res = _http("GET", api_server + "/v1/post-presets?verbose=1")
    assert code == 200 and res["ok"]
    names = {x["name"]: x for x in res["data"]["presets"]}
    assert "api-preset" in names and names["api-preset"]["builtin"] is False
    assert names["mobile-720p"]["builtin"] is True
    assert names["api-preset"].get("options", {}).get("resolution") == "480"
    code, res = _http("POST", api_server + "/v1/post-presets", {"action": "delete", "name": "api-preset"})
    assert code == 200 and res["ok"]
    assert pp.get_preset("api-preset") is None
    code, res = _http("POST", api_server + "/v1/post-presets", {"action": "delete", "name": "lossless"})
    assert code == 400 and not res["ok"]


def test_v520_api_download_post_options(api_server, monkeypatch, tmp_path):
    seen = {}

    def fake_dl(url, cfg):
        seen["cfg"] = dict(cfg)
        return True, "ok", str(tmp_path / "v.mp4")

    monkeypatch.setattr(core, "run_link_download", fake_dl)
    code, res = _http("POST", api_server + "/v1/download", {
        "url": "https://example.com/v", "out_dir": str(tmp_path),
        "post_preset": "mobile-720p",
        "postprocess": {"video_crf": "22", "loudnorm": True},
    })
    assert code == 200 and res["ok"], res
    cfg = seen["cfg"]
    assert cfg["post_video_codec"] == "h264" and cfg["post_video_crf"] == "22"
    assert cfg["post_loudnorm"] is True
    code, res = _http("POST", api_server + "/v1/download", {
        "url": "https://example.com/v", "post_preset": "nope"})
    assert code == 400 and not res["ok"]


# ======================================================================
# 4. MCP
# ======================================================================
def test_v520_mcp_download_presets_and_config(monkeypatch, tmp_path):
    names = {t["name"] for t in vc_mcp._TOOLS}
    assert "vcg_post_presets" in names
    dl_schema = [t for t in vc_mcp._TOOLS if t["name"] == "vcg_download"][0]["inputSchema"]["properties"]
    assert "post_preset" in dl_schema and "postprocess" in dl_schema

    r = vc_mcp.call_tool("vcg_post_presets", {"action": "list"})
    data = json.loads(r["content"][0]["text"])
    assert data["ok"] and any(x["name"] == "mobile-720p" and x["builtin"] for x in data["presets"])
    r = vc_mcp.call_tool("vcg_post_presets", {"action": "save", "name": "mcp-custom",
                                              "options": {"resolution": "480", "video_crf": "30"}})
    assert not r["isError"], r
    assert pp.get_preset("mcp-custom")["resolution"] == "480"
    r = vc_mcp.call_tool("vcg_post_presets", {"action": "show", "name": "mcp-custom"})
    assert json.loads(r["content"][0]["text"])["options"]["video_crf"] == "30"
    r = vc_mcp.call_tool("vcg_post_presets", {"action": "delete", "name": "mcp-custom"})
    assert not r["isError"] and pp.get_preset("mcp-custom") is None
    r = vc_mcp.call_tool("vcg_post_presets", {"action": "delete", "name": "lossless"})
    assert r["isError"]

    # download 参数解析：预设 + 覆盖
    cfg = vc_mcp._cfg_from_args({"url": "https://example.com/v", "post_preset": "mobile-720p",
                                 "postprocess": {"video_crf": "21", "loudnorm": True}})
    assert cfg["post_container"] == "mp4" and cfg["post_video_crf"] == "21" and cfg["post_loudnorm"] is True
    with pytest.raises(ValueError):
        vc_mcp._cfg_from_args({"post_preset": "nope"})

    seen = {}

    def fake_dl(url, cfg):
        seen["cfg"] = dict(cfg)
        return True, "ok", str(tmp_path / "m.mp4")

    monkeypatch.setattr(core, "run_link_download", fake_dl)
    r = vc_mcp.call_tool("vcg_download", {"url": "https://example.com/v", "out_dir": str(tmp_path),
                                          "post_preset": "audio-mp3", "postprocess": {"audio_bitrate": "128k"}})
    assert not r["isError"], r
    assert seen["cfg"]["post_container"] == "mp3" and seen["cfg"]["post_audio_only"] is True
    assert seen["cfg"]["post_audio_bitrate"] == "128k"

    # config get/set
    r = vc_mcp.call_tool("vcg_config", {"action": "get"})
    cfg_now = json.loads(r["content"][0]["text"])["config"]
    assert "post_resolution" in cfg_now and "post_verify" in cfg_now
    r = vc_mcp.call_tool("vcg_config", {"action": "set", "values": {
        "post_resolution": "720", "post_video_crf": "24", "post_preset": "mp4-compatible"}})
    assert not r["isError"], r
    saved = core.load_config()
    assert saved["post_container"] == "mp4" and saved["post_video_crf"] == "24"
    r = vc_mcp.call_tool("vcg_config", {"action": "set", "values": {"post_resolution": "bad-wide"}})
    assert r["isError"]


# ======================================================================
# 5. worker 后处理入口
# ======================================================================
def test_v520_worker_post_opts_and_extras(monkeypatch, tmp_path):
    import browser_worker as bw
    # 兼容 post_* 配置键与旧选项名
    monkeypatch.setattr(bw, "_runtime_setting", lambda key, default=None: {
        "post_container": "mkv", "post_resolution": "720", "post_video_crf": "24",
        "embed_subtitles": True,
    } if key == "postprocess" else default)
    opts = bw._post_opts_now()
    assert opts["container"] == "mkv" and opts["resolution"] == "720"
    assert opts["video_crf"] == "24" and opts["embed_subtitles"] is True

    monkeypatch.setattr(bw, "_runtime_setting", lambda key, default=None: {"container": "mp3", "audio_only": True}
                        if key == "postprocess" else default)
    opts2 = bw._post_opts_now()
    assert opts2["container"] == "mp3" and opts2["audio_only"] is True

    src = tmp_path / "src.mp4"
    src.write_bytes(b"0" * 100)
    extra = tmp_path / "src_cover.jpg"
    extra.write_bytes(b"jpg")

    # 附加产物（主文件未变）
    monkeypatch.setattr(bw, "_runtime_setting", lambda key, default=None: {"post_screenshots": 1}
                        if key == "postprocess" else default)
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)

    def fake_pp_extras(path, opts=None, info=None, ffmpeg="", cancel=None, log=None):
        return {"ok": True, "output": path, "changed": False, "files": [path, str(extra)],
                "extras": [str(extra)], "warnings": [], "error": ""}

    monkeypatch.setattr(bw._postprocess, "postprocess_file", fake_pp_extras)
    bw._POSTPROCESS_DONE.clear()
    files = bw._apply_postprocess(str(src), info={"title": "t"})
    assert str(extra) in files and str(src) in files, files

    # 主文件变化 + 附加产物
    out = tmp_path / "src_post.mkv"
    out.write_bytes(b"m" * 100)

    def fake_pp_changed(path, opts=None, info=None, ffmpeg="", cancel=None, log=None):
        return {"ok": True, "output": str(out), "changed": True, "files": [str(out), str(extra)],
                "extras": [str(extra)], "warnings": [], "error": ""}

    monkeypatch.setattr(bw._postprocess, "postprocess_file", fake_pp_changed)
    bw._POSTPROCESS_DONE.clear()
    files2 = bw._apply_postprocess(str(src), info={"title": "t"})
    assert files2[0] == str(out) and str(extra) in files2, files2
    assert os.path.normcase(os.path.abspath(str(out))) in bw._POSTPROCESS_DONE


def test_v520_audit_cli_negative_flags_api_mcp_strict(api_server):
    # CLI：预设带入的布尔项可用 --no-post-xxx 关闭
    parser = vc_cli.build_parser()
    ns = parser.parse_args(["post-presets", "list"])
    assert ns.cmd == "post-presets" and ns.action == "list"
    ns2 = parser.parse_args(["download", "https://example.com/v", "--post-preset", "archive-mkv",
                             "--no-post-embed-subtitles", "--post-resolution", "720"])
    assert ns2.post_embed_subtitles is False and ns2.post_resolution == "720"
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["embed_subtitles"] = True
    vc_cli._apply_post_args(ns2, cfg)
    assert cfg["embed_subtitles"] is False and cfg["post_resolution"] == "720"
    assert cfg["post_preset"] == "archive-mkv"

    # API：单次下载/配置接口对非法后处理值必须显式拒绝，而不是悄悄回退默认
    st, body = _http("POST", api_server + "/v1/config", {"post_resolution": "not-a-res"})
    assert st == 400 and "分辨率" in json.dumps(body, ensure_ascii=False), body
    st, body = _http("POST", api_server + "/v1/download", {"url": "https://example.com/v", "postprocess": {"fps": "999"}})
    assert st == 400 and "帧率" in json.dumps(body, ensure_ascii=False), body
    st, body = _http("POST", api_server + "/v1/download", {"url": "https://example.com/v", "post_options": {"subtitle_convert": "docx"}})
    assert st == 400 and "字幕转换" in json.dumps(body, ensure_ascii=False), body

    # MCP：非法后处理参数同样必须拒绝
    with pytest.raises(ValueError) as ei:
        vc_mcp._cfg_from_args({"postprocess": {"resolution": "abc"}, "url": "https://example.com/v"})
    assert "分辨率" in str(ei.value) or "分辨率" in repr(ei.value)
    with pytest.raises(ValueError) as ei2:
        vc_mcp._cfg_from_args({"postprocess": {"fps": "999"}, "url": "https://example.com/v"})
    assert "帧率" in str(ei2.value) or "帧率" in repr(ei2.value)