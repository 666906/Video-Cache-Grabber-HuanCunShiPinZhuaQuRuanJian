# -*- coding: utf-8 -*-
"""v5.1.1 真实联网测试修复回归：
- B 站弹幕接口 Content-Encoding: deflate（raw deflate）未解压导致弹幕永远为空
- 链接下载（GUI/CLI/API/MCP）成功后缺少后处理与弹幕保存
- 关闭浏览器使用 WM_CLOSE 优雅退出以保留标签页会话
- 便携 runtime/engine 直接运行 CLI 时 runtime 目录识别
"""
import os
import zlib

import pytest

import app_core
import postprocess as pp


def test_v511_decode_http_body_deflate_raw_and_zlib():
    xml = ("<?xml version='1.0'?><i><d p='1,1,25,16777215,1,0,abc,1'>hi</d></i>").encode("utf-8")
    assert pp._decode_http_body(zlib.compress(xml), "deflate") == xml
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    raw = co.compress(xml) + co.flush()
    assert pp._decode_http_body(raw, "deflate") == xml
    assert pp._decode_http_body(raw, "DEFLATE") == xml
    assert pp._decode_http_body(xml, "") == xml
    assert pp._decode_http_body(b"", "deflate") == b""


def test_v511_save_danmaku_accepts_compressed_xml(monkeypatch, tmp_path):
    xml = ("<?xml version='1.0' encoding='UTF-8'?><i><d p='0.5,1,25,16777215,0,0,0,0'>弹幕A</d>"
           "</i>").encode("utf-8")
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    raw = co.compress(xml) + co.flush()

    class Resp:
        headers = {"Content-Encoding": "deflate"}

        def read(self):
            return raw

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class JsonResp(Resp):
        headers = {}

        def read(self):
            return b'{"code":0,"data":{"cid":12345}}'

    def fake_urlopen(req, *a, **k):
        u = getattr(req, "full_url", str(req))
        return JsonResp() if "web-interface/view" in u else Resp()

    monkeypatch.setattr(pp.urllib.request, "urlopen", fake_urlopen)
    files = pp.save_bilibili_danmaku(str(tmp_path / "v"), url="https://www.bilibili.com/video/BV1haUrzGE97")
    assert len(files) == 2
    assert os.path.isfile(files[0]) and os.path.isfile(files[1])
    assert "弹幕A" in open(files[1], "r", encoding="utf-8-sig").read()


def test_v511_apply_link_postprocess_calls_danmaku_and_ffmpeg(monkeypatch, tmp_path):
    src = tmp_path / "a.mp4"
    src.write_bytes(b"x")
    calls = []

    def fake_pp(path, opts=None, info=None, ffmpeg="", out_dir="", cancel=None, log=None):
        calls.append(("pp", path, dict(opts or {})))
        out = str(tmp_path / "a_post.mp3")
        with open(out, "wb") as f:
            f.write(b"y")
        return {"ok": True, "output": out, "changed": True, "files": [out]}

    def fake_dm(base, url="", bvid="", cid="", timeout=15, log=None):
        calls.append(("dm", base, url))
        return [base + ".danmaku.xml", base + ".danmaku.ass"]

    monkeypatch.setattr(pp, "postprocess_file", fake_pp)
    monkeypatch.setattr(pp, "save_bilibili_danmaku", fake_dm)
    cfg = {"bili_danmaku": True, "post_audio_only": True, "post_container": "mp3",
           "post_audio_codec": "mp3", "post_remove_source": False}
    out, note = app_core._apply_link_postprocess(str(src), "https://www.bilibili.com/video/BV1haUrzGE97", cfg)
    assert out == str(tmp_path / "a_post.mp3")
    assert "后处理完成" in note and "弹幕" in note
    kinds = [c[0] for c in calls]
    assert kinds == ["dm", "pp"]
    pp_opts = calls[1][2]
    assert pp_opts["audio_only"] is True and pp_opts["container"] == "mp3"
    assert pp_opts["bili_danmaku"] is True


def test_v511_apply_link_postprocess_keeps_source_on_failure(monkeypatch, tmp_path):
    src = tmp_path / "b.mp4"
    src.write_bytes(b"x")
    monkeypatch.setattr(pp, "postprocess_file",
                        lambda *a, **k: {"ok": False, "error": "boom", "changed": False})
    out, note = app_core._apply_link_postprocess(str(src), "https://x.example/v", {})
    assert out == str(src) and os.path.isfile(out)
    assert "保留原文件" in note


def test_v511_run_link_download_applies_postprocess(monkeypatch, tmp_path):
    src = tmp_path / "c.mp4"
    src.write_bytes(b"x")
    seen = {}

    def fake_impl(url, cfg, **kw):
        return True, "下载完成", str(src)

    def fake_post(fp, url, cfg, on_line=None, cancel_event=None):
        seen["fp"] = fp
        seen["url"] = url
        seen["cfg"] = cfg
        return str(tmp_path / "c_post.mp3"), "后处理完成：c_post.mp3"

    monkeypatch.setattr(app_core, "_link_cookie_jar_for", lambda u: "")
    monkeypatch.setattr(app_core, "resolve_link_proxy", lambda u, c: ("", ""))
    monkeypatch.setattr(app_core, "_run_link_download_impl", fake_impl)
    monkeypatch.setattr(app_core, "_apply_link_postprocess", fake_post)
    ok, msg, fp = app_core.run_link_download("https://x.example/v", {"post_audio_only": True})
    assert ok and fp.endswith("c_post.mp3")
    assert "后处理完成" in msg
    assert seen["url"] == "https://x.example/v"


def test_v511_close_browser_prefers_wm_close():
    import inspect
    src = inspect.getsource(app_core._close_browser)
    assert "WM_CLOSE" in src and "PostMessageW" in src
    assert "_visible_hwnds_for_pids" in src
    assert hasattr(app_core, "_visible_hwnds_for_pids")


def test_v511_runtime_dir_prefers_parent_of_engine(monkeypatch, tmp_path):
    runtime = tmp_path / "rt"
    engine = runtime / "engine"
    engine.mkdir(parents=True)
    (runtime / "python.exe").write_bytes(b"")
    monkeypatch.delenv("DY_RUNTIME_DIR", raising=False)
    monkeypatch.delenv("DY_TOOL_DIR", raising=False)
    monkeypatch.setattr(app_core, "APP_DIR", str(engine))
    got = app_core._runtime_dir()
    assert os.path.normcase(os.path.abspath(got)) == os.path.normcase(os.path.abspath(str(runtime)))


def test_v511_restart_browser_reopens_harvested_tab_urls_without_stale_restore(monkeypatch, tmp_path):
    import time
    exe = tmp_path / "msedge.exe"
    exe.write_bytes(b"")
    spawned = []

    class P:
        pid = 4321

    monkeypatch.setattr(app_core, "browser_is_open", lambda k: True)
    monkeypatch.setattr(app_core, "get_browser_procs", lambda k: [P()])
    monkeypatch.setattr(app_core, "_collect_browser_tab_urls", lambda k, log=None: ["https://a.example/1", "https://b.example/2"])
    monkeypatch.setattr(app_core, "_close_browser", lambda k, log=None: None)
    monkeypatch.setattr(app_core.time, "sleep", lambda s: None)
    monkeypatch.setattr(app_core, "get_browser_main_procs", lambda k: [P()])
    monkeypatch.setattr(app_core, "browser_proxied_on_port", lambda k, p: True)
    monkeypatch.setattr(app_core, "_spawn_process", lambda args, **kw: spawned.append(list(args)) or {})
    monkeypatch.setattr(app_core, "shutdown_requested", lambda: False)
    ok, msg = app_core.restart_browser({"port": 18083}, "edge", True, exe=str(exe))
    assert ok, msg
    assert spawned and "--proxy-server=http://127.0.0.1:18083" in spawned[0]
    assert "https://a.example/1" in spawned[0] and "https://b.example/2" in spawned[0]
    assert "--restore-last-session" not in spawned[0]


def test_v511_restart_browser_falls_back_to_restore_when_no_tabs(monkeypatch, tmp_path):
    exe = tmp_path / "msedge.exe"
    exe.write_bytes(b"")
    spawned = []

    class P:
        pid = 4321

    monkeypatch.setattr(app_core, "browser_is_open", lambda k: True)
    monkeypatch.setattr(app_core, "get_browser_procs", lambda k: [P()])
    monkeypatch.setattr(app_core, "_collect_browser_tab_urls", lambda k, log=None: [])
    monkeypatch.setattr(app_core, "_close_browser", lambda k, log=None: None)
    monkeypatch.setattr(app_core.time, "sleep", lambda s: None)
    monkeypatch.setattr(app_core, "get_browser_main_procs", lambda k: [P()])
    monkeypatch.setattr(app_core, "browser_proxied_on_port", lambda k, p: False)
    monkeypatch.setattr(app_core, "_spawn_process", lambda args, **kw: spawned.append(list(args)) or {})
    monkeypatch.setattr(app_core, "shutdown_requested", lambda: False)
    ok, _ = app_core.restart_browser({"port": 18083}, "edge", False, exe=str(exe))
    assert ok
    assert "--restore-last-session" in spawned[0]


def test_v511_tab_harvest_clipboard_suppressed_in_clip_tick():
    import inspect
    import douyin_helper as dh
    assert "import ctypes" in inspect.getsource(app_core._collect_browser_tab_urls)
    tick = inspect.getsource(dh.MainWindow.clip_tick)
    assert "clipboard_suppressed" in tick
    assert app_core.clipboard_suppressed() in (True, False)