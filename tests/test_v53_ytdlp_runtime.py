# -*- coding: utf-8 -*-
"""v5.3.0 P0：yt-dlp 运行时增强（QuickJS/Deno 探测 + --js-runtimes 参数 + 组件自检）测试。"""

import json
import os

import pytest

import ytdlp_runtime as rt


def _touch(path):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(str(path), "wb") as f:
        f.write(b"\x00")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("DY_JS_RUNTIME", raising=False)
    monkeypatch.delenv("DY_RUNTIME_DIR", raising=False)


def test_find_js_runtime_none_when_runtime_empty(tmp_path):
    assert rt.find_js_runtime(runtime_dir=str(tmp_path)) == ("", "")
    assert rt.js_runtime_args(runtime_dir=str(tmp_path)) == []


def test_find_js_runtime_quickjs_preferred_and_full_exe_path(tmp_path):
    qjs = tmp_path / "qjs.exe"
    deno = tmp_path / "deno.exe"
    _touch(qjs)
    _touch(deno)
    kind, path = rt.find_js_runtime(runtime_dir=str(tmp_path))
    assert kind == "quickjs"
    assert path == os.path.abspath(str(qjs))  # 必须传完整 exe 路径（yt-dlp 传目录不会补 .exe）
    assert rt.js_runtime_args(runtime_dir=str(tmp_path)) == [
        "--js-runtimes", "quickjs:%s" % os.path.abspath(str(qjs))]


def test_find_js_runtime_deno_fallback_and_subdir(tmp_path):
    deno = tmp_path / "bin" / "deno.exe"
    _touch(deno)
    assert rt.find_js_runtime(runtime_dir=str(tmp_path)) == ("deno", os.path.abspath(str(deno)))


def test_find_js_runtime_node_when_no_qjs_deno(tmp_path):
    node = tmp_path / "node.exe"
    _touch(node)
    assert rt.find_js_runtime(runtime_dir=str(tmp_path)) == ("node", os.path.abspath(str(node)))
    assert rt.js_runtime_args(runtime_dir=str(tmp_path)) == [
        "--js-runtimes", "node:%s" % os.path.abspath(str(node))]


def test_js_runtime_env_file_and_dir(monkeypatch, tmp_path):
    env_dir = tmp_path / "custom_js"
    qjs = env_dir / "qjs.exe"
    _touch(qjs)
    monkeypatch.setenv("DY_JS_RUNTIME", str(env_dir))
    assert rt.find_js_runtime(runtime_dir=str(tmp_path / "none")) == (
        "quickjs", os.path.abspath(str(qjs)))
    # 直接指定文件
    alt = tmp_path / "deno-custom.exe"
    _touch(alt)
    monkeypatch.setenv("DY_JS_RUNTIME", ' "%s" ' % alt)
    assert rt.find_js_runtime(runtime_dir=str(tmp_path / "none")) == (
        "deno", os.path.abspath(str(alt)))
    # 无效环境变量回退到 runtime 探测
    monkeypatch.setenv("DY_JS_RUNTIME", str(tmp_path / "does-not-exist"))
    rdir = tmp_path / "rt"
    _touch(rdir / "qjs.exe")
    assert rt.find_js_runtime(runtime_dir=str(rdir))[0] == "quickjs"


def test_engine_dir_layout_detection(monkeypatch, tmp_path):
    """便携版布局 <root>/runtime/engine + <root>/runtime/python.exe + qjs.exe。"""
    rdir = tmp_path / "runtime"
    engine = rdir / "engine"
    _touch(rdir / "python.exe")
    _touch(rdir / "qjs.exe")
    os.makedirs(str(engine), exist_ok=True)
    assert rt.find_js_runtime(engine_dir=str(engine)) == (
        "quickjs", os.path.abspath(str(rdir / "qjs.exe")))


def test_runtime_component_status_ok_and_missing(tmp_path):
    rdir = tmp_path / "runtime"
    sp = rdir / "Lib" / "site-packages"
    os.makedirs(str(sp), exist_ok=True)
    st = rt.runtime_component_status(runtime_dir=str(rdir))
    assert st["ok"] is False
    assert st["components"]["yt_dlp_ejs"] is False
    # 补齐核心三件套 + 其余可选
    for name in ("yt_dlp_ejs", "curl_cffi", "requests", "urllib3", "websockets"):
        os.makedirs(str(sp / name), exist_ok=True)
    _touch(rdir / "qjs.exe")
    st = rt.runtime_component_status(runtime_dir=str(rdir))
    assert st["ok"] is True
    assert all(st["components"].values())
    assert st["js_runtime"][0] == "quickjs"
    ok_zh, detail_zh = rt.describe_runtime_status("zh", runtime_dir=str(rdir))
    ok_en, detail_en = rt.describe_runtime_status("en", runtime_dir=str(rdir))
    assert ok_zh and ok_en
    assert "quickjs" in detail_zh and "quickjs" in detail_en
    # 缺 JS 运行时 → 不 ok，提示缺运行时
    os.remove(str(rdir / "qjs.exe"))
    for name in ("yt_dlp_ejs", "curl_cffi"):
        ok, detail = rt.describe_runtime_status("zh", runtime_dir=str(rdir))
        assert not ok and "JS 运行时" in detail
        ok, detail = rt.describe_runtime_status("en", runtime_dir=str(rdir))
        assert not ok and "JS runtime" in detail


def test_build_ytdlp_args_injects_js_runtime(tmp_path, monkeypatch):
    import app_core as core
    rdir = tmp_path / "runtime"
    qjs = rdir / "qjs.exe"
    _touch(qjs)
    monkeypatch.setattr(core, "RUNTIME", str(rdir))
    cfg = {"link_format": "best", "capture_mode": "normal"}
    args = core.build_ytdlp_args("https://example.com/v", cfg, str(tmp_path))
    assert args[-1] == "https://example.com/v"
    i = args.index("--js-runtimes")
    assert args[i + 1] == "quickjs:%s" % os.path.abspath(str(qjs))
    # 没运行时目录 → 不追加参数
    monkeypatch.setattr(core, "RUNTIME", str(tmp_path / "missing"))
    args = core.build_ytdlp_args("https://example.com/v", cfg, str(tmp_path))
    assert "--js-runtimes" not in args


def test_worker_js_runtime_args_and_live_info(tmp_path, monkeypatch):
    import browser_worker as bw
    monkeypatch.setattr(bw, "HERE", str(tmp_path / "no_rt"))
    assert bw._js_runtime_args() == []
    rdir = tmp_path / "runtime"
    engine = rdir / "engine"
    _touch(rdir / "python.exe")
    qjs = rdir / "qjs.exe"
    _touch(qjs)
    os.makedirs(str(engine), exist_ok=True)
    monkeypatch.setattr(bw, "HERE", str(engine))
    assert bw._js_runtime_args() == ["--js-runtimes", "quickjs:%s" % os.path.abspath(str(qjs))]

    # 直播探测（dump-single-json）同样带上 --js-runtimes
    seen = {}

    class _R:
        stdout = json.dumps({"is_live": False}).encode("utf-8")
        stderr = b""

    def _fake_run(cmd, **kw):
        seen["cmd"] = list(cmd)
        return _R()

    monkeypatch.setattr(bw, "_ytdlp_path", lambda: "python.exe")
    monkeypatch.setattr(bw, "_write_cookie_jar", lambda: "")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda url: "")
    monkeypatch.setattr(bw, "_youtube_fallback_arg_sets", lambda url: [])
    monkeypatch.setattr(bw.subprocess, "run", _fake_run)
    assert bw._ytdlp_live_info({"url": "https://example.com/live"}) is None
    cmd = seen["cmd"]
    assert "--js-runtimes" in cmd
    assert cmd[cmd.index("--js-runtimes") + 1] == "quickjs:%s" % os.path.abspath(str(qjs))


def test_vc_cli_probe_url_includes_js_runtime(monkeypatch, tmp_path):
    import vc_cli
    import app_core as core
    rdir = tmp_path / "runtime"
    qjs = rdir / "qjs.exe"
    _touch(qjs)
    monkeypatch.setattr(core, "RUNTIME", str(rdir))
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    seen = {}

    class _R:
        returncode = 0
        stdout = json.dumps({"title": "t", "formats": []})
        stderr = ""

    def _fake_run(cmd, **kw):
        seen["cmd"] = list(cmd)
        return _R()

    import subprocess as _sp
    monkeypatch.setattr(_sp, "run", _fake_run)
    data, err = vc_cli._probe_url("https://example.com/v", {})
    assert err == "" and data and data.get("title") == "t"
    cmd = seen["cmd"]
    assert cmd[cmd.index("--js-runtimes") + 1] == "quickjs:%s" % os.path.abspath(str(qjs))


def test_requirements_lists_ytdlp_extras():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    req = open(os.path.join(root, "requirements.txt"), encoding="utf-8").read()
    for pkg in ("yt-dlp-ejs", "curl-cffi", "requests", "urllib3", "websockets"):
        assert pkg in req, pkg