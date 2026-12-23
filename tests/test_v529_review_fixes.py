"""v5.2.9 审查修复回归：N1–N9 + 视频/音频/背景音乐三列表。"""
import json
import os
import sys
import threading
import time
import types

import pytest

import app_core as core
import media_parser_bridge as mpb
import nmre_engine as nmre

from media_fixtures import build_valid_mp4, VALID_MP3, VALID_M4A
MP4_BYTES = build_valid_mp4(40000)


# ---------------- N1 / 三列表：BGM 与完整音频分离 ----------------

def test_audio_role_three_lists_and_prefer_audio_never_uses_bgm():
    parsed = {
        "ok": True, "platform": "抖音", "title": "视频",
        "video_url": "https://v.douyin.com/v.mp4",
        "video_list": ["https://v.douyin.com/v.mp4"],
        "audio_url": "https://sf3.douyin.com/bgm.mp3",
        "image_list": [],
        "audio_role": "bgm",
    }
    lists = mpb.media_lists(parsed)
    assert [x["url"] for x in lists["video"]] == ["https://v.douyin.com/v.mp4"]
    assert lists["audio"] and lists["audio"][0]["extract_audio"] is True
    assert lists["audio"][0]["url"] == "https://v.douyin.com/v.mp4"
    assert [x["url"] for x in lists["bgm"]] == ["https://sf3.douyin.com/bgm.mp3"]
    assert lists["bgm"][0]["role"] == "bgm"

    # 仅音频：绝不下 BGM，而是标 extract_audio 下视频后强制抽完整原声
    picked = mpb.plan_items(parsed, prefer_audio=True)
    assert picked == [{"url": "https://v.douyin.com/v.mp4", "kind": "video", "extract_audio": True}]
    # 正常模式仍只下视频
    assert mpb.plan_items(parsed) == [{"url": "https://v.douyin.com/v.mp4", "kind": "video"}]

    # 音乐平台独立音轨仍在音频列表，BGM 列表为空
    music = {"ok": True, "platform": "网易云音乐", "audio_url": "https://m.example/song.mp3",
             "video_url": "", "video_list": [], "image_list": []}
    ml = mpb.media_lists(music)
    assert [x["url"] for x in ml["audio"]] == ["https://m.example/song.mp3"]
    assert ml["video"] == [] and ml["bgm"] == []
    assert mpb.plan_items(music, prefer_audio=True) == [{"url": "https://m.example/song.mp3", "kind": "audio"}]


def test_core_audio_only_bgm_platform_downloads_video_then_extracts_audio(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    cap = tmp_path / "cap"
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(cap))
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    monkeypatch.setattr(core, "_link_auth_headers", lambda url, cfg=None: {})
    monkeypatch.setattr(core, "_link_cookie_header_cfg", lambda url, cfg=None: "sid=1")
    monkeypatch.setattr(core, "_run_link_download_impl", lambda url, cfg, **kw: (False, "常规失败", ""))
    monkeypatch.setattr(core, "_nmre_link_fallback", lambda url, cfg, **kw: ("", ""))
    monkeypatch.setattr(core._alt_media, "classify_url", lambda u: "")
    monkeypatch.setattr(core._media_parser_bridge, "parse_url", lambda url, **kw: {
        "ok": True, "platform": "抖音", "title": "测试视频", "desc": "",
        "video_url": "https://v.douyin.com/v.mp4", "video_list": ["https://v.douyin.com/v.mp4"],
        "audio_url": "https://sf3.douyin.com/bgm.mp3", "audio_role": "bgm", "image_list": [],
    })
    seen = {}
    def fake_download(url, save_dir, save_name, **kw):
        seen["url"] = url
        os.makedirs(save_dir, exist_ok=True)
        fp = os.path.join(save_dir, save_name + (".mp4" if kw.get("kind") == "video" else ".mp3"))
        with open(fp, "wb") as f:
            f.write(MP4_BYTES)
        return True, fp, ""
    monkeypatch.setattr(core._media_parser_bridge, "download_media_item", fake_download)
    pp_seen = {}
    def fake_pp(fp, url, cfg, on_line=None, cancel_event=None):
        pp_seen.update(cfg)
        new = os.path.join(out, "测试视频.m4a")
        with open(new, "wb") as f:
            f.write(b"audio")
        os.remove(fp)
        return new, "后处理完成"
    monkeypatch.setattr(core, "_apply_link_postprocess", fake_pp)
    cfg = {"language": "zh", "link_dir": str(out), "video_quality": "audio",
           "feature_flags": {"alt_media_adapters": False}}
    ok, msg, fp = core.run_link_download("https://v.douyin.com/abc", cfg)
    assert ok is True, msg
    assert seen["url"] == "https://v.douyin.com/v.mp4"  # 不是 bgm.mp3
    assert pp_seen.get("post_audio_only") is True and pp_seen.get("post_remove_source") is True
    assert fp.endswith(".m4a") and os.path.isfile(fp)
    hist = [json.loads(x) for x in open(core.HISTORY_FILE, encoding="utf-8") if x.strip()]
    assert len(hist) == 1 and hist[0]["file"] == fp  # 只有最终成品，无幽灵旧路径行


def test_preview_lists_and_single_item_download_core(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    monkeypatch.setattr(core, "_link_cookie_header_cfg", lambda url, cfg=None: "sid=1")
    monkeypatch.setattr(core._media_parser_bridge, "detect_platform", lambda u: "抖音")
    res = {"ok": True, "platform": "抖音", "title": "三列表",
           "video_url": "https://v.example/v.mp4", "video_list": ["https://v.example/v.mp4"],
           "audio_url": "https://v.example/bgm.mp3", "audio_role": "bgm", "image_list": []}
    monkeypatch.setattr(core._media_parser_bridge, "parse_url", lambda url, **kw: dict(res))
    data = core.preview_link_media_lists("https://v.douyin.com/x", {"language": "zh"})
    assert data["ok"] is True
    assert len(data["video"]) == 1 and len(data["audio"]) == 1 and len(data["bgm"]) == 1
    assert data["audio"][0]["extract_audio"] is True
    assert data["bgm"][0]["role"] == "bgm"

    # 通过 selection 只下背景音乐一项，不触发完整视频下载
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cap"))
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "_apply_link_postprocess", lambda fp, url, cfg, **kw: (fp, ""))
    called = {}
    def fake_dl(url, save_dir, save_name, **kw):
        called.update({"url": url, "kind": kw.get("kind"), "save_name": save_name})
        fp = os.path.join(out, "bgm.mp3")
        with open(fp, "wb") as f:
            f.write(VALID_MP3)
        return True, fp, ""
    monkeypatch.setattr(core._media_parser_bridge, "download_media_item", fake_dl)
    # 目录碰撞检查用独立新目录，避免 seen
    cfg = {"language": "zh", "link_dir": str(out), "feature_flags": {"alt_media_adapters": False}}
    ok, msg, fp = core.run_media_list_item(
        "https://v.douyin.com/x", data["bgm"][0], cfg)
    assert ok is True, msg
    assert called["url"] == "https://v.example/bgm.mp3" and called["kind"] == "audio"
    assert fp.endswith(".mp3")


# ---------------- N2：后处理改名/删源后历史不分裂 ----------------

def test_history_written_after_postprocess_for_main_path(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    src = out / "raw.mp4"
    src.write_bytes(MP4_BYTES)
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cap"))
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda url, cfg=None: "")
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    monkeypatch.setattr(core, "_run_link_download_impl",
                        lambda url, cfg, **kw: (True, "下载完成", str(src)))
    def post(fp, url, cfg, **kw):
        dst = str(out / "final.m4a")
        with open(dst, "wb") as f:
            f.write(b"audio")
        if os.path.exists(fp):
            os.remove(fp)
        return dst, "后处理完成"
    monkeypatch.setattr(core, "_apply_link_postprocess", post)
    hist_calls = []
    monkeypatch.setattr(core, "append_download_history", lambda rec: hist_calls.append(rec))
    ok, msg, fp = core.run_link_download("https://example.com/v", {"language": "zh", "link_dir": str(out)})
    assert ok is True and fp.endswith("final.m4a")
    assert len(hist_calls) == 1 and hist_calls[0]["file"].endswith("final.m4a")
    assert not any("raw.mp4" in str(x.get("file")) for x in hist_calls)


# ---------------- N3：Cookie / Authorization 不泄露到异域 CDN ----------------

def test_media_headers_strip_credentials_cross_site_keep_same_site():
    hdr = {"Cookie": "sessionid=secret", "Authorization": "Bearer x",
           "X-API-Key": "k", "User-Agent": "UA", "Referer": "https://www.douyin.com/video/1"}
    cross = core._headers_for_media_target(
        "https://v26-web.douyinvod.com/media.mp4", "https://www.douyin.com/video/1", hdr, {})
    assert "Cookie" not in cross and "Authorization" not in cross and "X-API-Key" not in cross
    assert cross["User-Agent"] == "UA" and "Referer" in cross
    same = core._headers_for_media_target(
        "https://cdn.douyin.com/media.mp4", "https://www.douyin.com/video/1", hdr, {})
    assert same["Cookie"] == "sessionid=secret" and same["Authorization"] == "Bearer x"
    # 127.0.0.1 与 IP 不同站；子域名同站
    assert core._hosts_share_site("a.example.com", "b.example.com")
    assert not core._hosts_share_site("a.foo.co.uk", "b.bar.co.uk")


# ---------------- N4/N5：诊断页与解析器单模块容错 ----------------

def test_parser_discovery_survives_single_module_failure(monkeypatch):
    from media_parsers.parser_factory import ParserFactory
    fake_pkg = types.SimpleNamespace(__path__=[str(os.path.dirname(ParserFactory.__module__))])
    monkeypatch.setattr("media_parsers.parser_factory._parsers_pkg", fake_pkg)
    real_import = __import__("importlib").import_module
    mods = iter([("ok_mod", object()), ("bad_mod", ImportError("No module named 'bs4'")),
                 ("ok2_mod", object())])
    def fake_iter_modules(path):
        for name in ("bad_mod", "ok_mod", "ok2_mod"):
            yield None, name, None
    def fake_import(name, *a, **kw):
        if name.endswith("bad_mod"):
            raise ImportError("No module named 'bs4'")
        return object()
    monkeypatch.setattr("media_parsers.parser_factory.pkgutil.iter_modules", fake_iter_modules)
    monkeypatch.setattr("media_parsers.parser_factory.importlib.import_module", fake_import)
    old_map = dict(ParserFactory.platform_to_parser)
    ParserFactory.platform_to_parser = {}
    ParserFactory._discovered = False
    ParserFactory._discover_errors = []
    try:
        ParserFactory._discover()
        errs = ParserFactory.discovery_errors()
        assert len(errs) == 1 and "bad_mod" in errs[0] and "bs4" in errs[0]
        assert ParserFactory._discovered is True
    finally:
        ParserFactory.platform_to_parser = old_map


def test_nmre_and_parser_diagnostics_reflect_missing_and_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "_nmre_engine", types.SimpleNamespace(
        find_nmre=lambda **kw: ""))
    monkeypatch.setattr(core, "_media_parser_bridge", types.SimpleNamespace(
        available=lambda: True, platform_count=lambda: 6,
        last_import_error=lambda: "", last_platform_error=lambda: "",
        platform_errors=lambda: ["bad_mod: ImportError: No module named 'bs4'"]))
    # 避免依赖真实 runtime 的其它检查报错，只找目标两行
    monkeypatch.setattr(core, "_check_runtime_imports", lambda lg=None: (True, "ok"))
    monkeypatch.setattr(core, "_ytdlp_runtime", None)
    monkeypatch.setattr(core, "snapshot", lambda cfg: {
        "running": False, "bili": {}, "browsers": {}, "state": "off"})
    monkeypatch.setattr(core, "detect_browsers", lambda: {"edge": "", "chrome": ""})
    monkeypatch.setattr(core, "port_listening", lambda p: False)
    monkeypatch.setattr(core, "_classify_system_proxy", lambda p: {"enabled": False})
    monkeypatch.setattr(core, "detect_upstream_proxy", lambda p: {})
    monkeypatch.setattr(core, "cert_status", lambda lg: ("trusted", "", "ok"))
    res = {name: (ok, detail) for name, ok, detail in core.run_diagnostics(
        {"save_dir": str(tmp_path), "link_dir": str(tmp_path), "language": "zh"}, "zh")}
    nm_ok, nm_detail = next(v for k, v in res.items() if "N_m3u8DL-RE" in k)
    mp_ok, mp_detail = next(v for k, v in res.items() if "media-parser" in k)
    assert nm_ok is False and "未找到" in nm_detail
    assert mp_ok is False and "bad_mod" in mp_detail and "bs4" in mp_detail


# ---------------- N6/N7：NMRE 空洞成功与目录扫描节流 ----------------

def test_nmre_idle_timeout_with_tiny_partial_file_is_failure(tmp_path, monkeypatch):
    # E9：不再依赖 #!/bin/sh 假可执行文件（Windows 会报 WinError 193），
    # 改为把真实 Python 解释器 + 测试桩脚本注入到命令首部，跨平台一致。
    exe = tmp_path / "N_m3u8DL-RE.exe"
    exe.write_bytes(b"stub")
    helper = tmp_path / "helper.py"
    helper.write_text(
        "import sys, time, pathlib\n"
        "args = sys.argv[1:]\n"
        "sd = args[args.index('--save-dir') + 1]\n"
        "pathlib.Path(sd, 'out.mp4').write_bytes(b'0' * 16)\n"
        "time.sleep(30)\n", encoding="utf-8")
    real_build = nmre.build_command

    def _fake_build(*a, **k):
        cmd = list(real_build(*a, **k))
        return [sys.executable, str(helper)] + cmd[1:]

    monkeypatch.setattr(nmre, "build_command", _fake_build)
    ok, fp, err = nmre.download(
        "https://cdn.example/x.m3u8", str(tmp_path / "out"), save_name="out",
        nmre_path=str(exe), live=True, idle_timeout=0.4, timeout_limit=4.0,
        large_confirm=lambda proc, sz: (True, ""), confirm_threshold=0)
    assert ok is False and fp == "" and "空闲超时" in err


def test_nmre_dir_size_scan_is_throttled(tmp_path, monkeypatch):
    calls = []
    orig = nmre._dir_size
    def counting(paths):
        calls.append(time.monotonic())
        return orig(paths)
    monkeypatch.setattr(nmre, "_dir_size", counting)
    # 伪造一个运行约 0.65 秒的进程，大文件阈值与空闲监测都开启；旧实现每 0.15s 至少扫 4~5 次
    code = "import time; time.sleep(0.65)"
    res = nmre.run_command([sys.executable, "-c", code], work_dirs=[str(tmp_path)],
                           poll_interval=0.02, confirm_threshold=10**9,
                           large_confirm=lambda p, s: (True, ""),
                           idle_timeout=10.0)
    assert res["ok"] is True
    # 0.5s 统一节流：0.65s 内最多 2 次扫描（旧实现每 0.15s 扫两次目录）
    assert len(calls) <= 2, calls


# ---------------- N8：无扩展名 HLS 嗅探 + unknown/audio 流保护 ----------------

def test_probe_media_kind_for_extensionless_hls(monkeypatch):
    class FakeResp:
        headers = {"Content-Type": "application/vnd.apple.mpegurl"}
        def read(self, n): return b"#EXTM3U\n#EXT-X-VERSION:3\n"
        def __enter__(self): return self
        def __exit__(self, *a): return False
    class FakeOpener:
        def open(self, req, timeout=0): return FakeResp()
    import urllib.request
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a, **k: FakeOpener())
    assert nmre.detect_media_kind("https://cdn.example/hls/abc?token=abc") == "hls"
    assert nmre.media_kind("https://cdn.example/hls/abc?token=abc") == ""


def test_media_parser_unknown_live_and_audio_stream_have_guard(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cap"))
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    monkeypatch.setattr(core, "_link_auth_headers", lambda url, cfg=None: {})
    monkeypatch.setattr(core, "_link_cookie_header_cfg", lambda url, cfg=None: "")
    monkeypatch.setattr(core, "_run_link_download_impl", lambda url, cfg, **kw: (False, "常规失败", ""))
    monkeypatch.setattr(core, "_nmre_link_fallback", lambda url, cfg, **kw: ("", ""))
    monkeypatch.setattr(core._alt_media, "classify_url", lambda u: "")
    monkeypatch.setattr(core, "FFMPEG", sys.executable)
    class FakeEngine:
        @staticmethod
        def find_nmre(**kw): return "/nmre"
        @staticmethod
        def detect_media_kind(url, **kw): return "hls"
        @staticmethod
        def is_hls_or_dash_url(url): return True
        @staticmethod
        def manifest_is_live(url, **kw): return None
        @staticmethod
        def remove_tree(p):
            import shutil; shutil.rmtree(p, ignore_errors=True)
    monkeypatch.setattr(core, "_nmre_engine", FakeEngine)
    res = {"ok": True, "platform": "小红书", "title": "音频流",
           "video_url": "", "video_list": [],
           "audio_url": "https://cdn.xiaohongshu.com/audio.m3u8", "audio_role": "audio",
           "image_list": []}
    monkeypatch.setattr(core._media_parser_bridge, "parse_url", lambda url, **kw: dict(res))
    seen = {}
    def fake_dl(url, save_dir, save_name, **kw):
        seen.update(kw)
        fp = os.path.join(save_dir, save_name + ".m4a")
        with open(fp, "wb") as f:
            f.write(VALID_M4A)
        return True, fp, ""
    monkeypatch.setattr(core._media_parser_bridge, "download_media_item", fake_dl)
    monkeypatch.setattr(core, "_apply_link_postprocess", lambda fp, url, cfg, **kw: (fp, ""))
    cfg = {"language": "zh", "link_dir": str(out), "live_record_minutes": -1,
           "feature_flags": {"alt_media_adapters": False}}
    ok, msg, fp = core.run_link_download("https://www.xiaohongshu.com/explore/a", cfg)
    assert ok is True, msg
    assert seen.get("live") is True and seen.get("max_sec") == 7200
    assert any("安全保护" in s for s in [msg])


# ---------------- N9：命名模板与图集不逐张后处理 ----------------

def test_nmre_and_parser_fallback_honor_naming_template(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cap"))
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    monkeypatch.setattr(core, "_link_auth_headers", lambda url, cfg=None: {})
    monkeypatch.setattr(core, "_link_cookie_header_cfg", lambda url, cfg=None: "")
    # NMRE 直链兜底
    class FakeEngine:
        @staticmethod
        def find_nmre(**kw): return "/nmre"
        @staticmethod
        def detect_media_kind(url, **kw): return "hls" if ".m3u8" in url else ""
        @staticmethod
        def media_kind(url, *a): return "hls" if ".m3u8" in url else ""
        @staticmethod
        def manifest_is_live(url, **kw): return False
        @staticmethod
        def download(url, save_dir, **kw):
            os.makedirs(save_dir, exist_ok=True)
            fp = os.path.join(save_dir, kw["save_name"] + ".mp4")
            with open(fp, "wb") as f: f.write(MP4_BYTES)
            return True, fp, ""
        @staticmethod
        def remove_tree(p):
            import shutil; shutil.rmtree(p, ignore_errors=True)
    monkeypatch.setattr(core, "_nmre_engine", FakeEngine)
    monkeypatch.setattr(core, "FFMPEG", sys.executable)
    cfg = {"language": "zh", "link_dir": str(out), "filename_template": "{site}_{title}",
           "feature_flags": {"alt_media_adapters": False}}
    fp, err = core._nmre_link_fallback("https://cdn.example.com/master.m3u8", cfg)
    assert fp and not err and os.path.basename(fp) == "cdn.example.com_master.mp4", fp
    # media-parser 兜底
    monkeypatch.setattr(core, "_run_link_download_impl", lambda url, cfg, **kw: (False, "失败", ""))
    monkeypatch.setattr(core._media_parser_bridge, "detect_platform", lambda u: "小红书")
    monkeypatch.setattr(core._media_parser_bridge, "parse_url", lambda url, **kw: {
        "ok": True, "platform": "小红书", "title": "标题视频", "author_name": "作者",
        "video_url": "https://cdn.example/v.mp4", "video_list": ["https://cdn.example/v.mp4"],
        "audio_url": "", "image_list": []})
    def fake_dl(url, save_dir, save_name, **kw):
        fp = os.path.join(save_dir, save_name + ".mp4")
        with open(fp, "wb") as f: f.write(MP4_BYTES)
        return True, fp, ""
    monkeypatch.setattr(core._media_parser_bridge, "download_media_item", fake_dl)
    monkeypatch.setattr(core, "_apply_link_postprocess", lambda fp, url, cfg, **kw: (fp, ""))
    ok, msg, fp2 = core.run_link_download("https://www.xiaohongshu.com/explore/a", cfg)
    assert ok is True, msg
    assert os.path.basename(fp2) == "小红书_标题视频.mp4", fp2


def test_media_parser_gallery_skips_postprocess_for_images(monkeypatch, tmp_path):
    out = tmp_path / "out"; out.mkdir()
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cap"))
    monkeypatch.setattr(core, "HISTORY_FILE", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    monkeypatch.setattr(core, "_link_auth_headers", lambda url, cfg=None: {})
    monkeypatch.setattr(core, "_link_cookie_header_cfg", lambda url, cfg=None: "")
    monkeypatch.setattr(core, "_run_link_download_impl", lambda url, cfg, **kw: (False, "失败", ""))
    monkeypatch.setattr(core, "_nmre_link_fallback", lambda url, cfg, **kw: ("", ""))
    monkeypatch.setattr(core._alt_media, "classify_url", lambda u: "")
    monkeypatch.setattr(core._media_parser_bridge, "detect_platform", lambda u: "小红书")
    monkeypatch.setattr(core._media_parser_bridge, "parse_url", lambda url, **kw: {
        "ok": True, "platform": "小红书", "title": "图集",
        "video_url": "", "video_list": [], "audio_url": "", "audio_role": "audio",
        "image_list": ["https://img.example/1.jpg", "https://img.example/2.jpg"]})
    def fake_dl(url, save_dir, save_name, **kw):
        fp = os.path.join(save_dir, save_name + ".jpg")
        with open(fp, "wb") as f: f.write(b"\xff\xd8\xff\xe0" + b"x" * 100)
        return True, fp, ""
    monkeypatch.setattr(core._media_parser_bridge, "download_media_item", fake_dl)
    pp_calls = []
    monkeypatch.setattr(core, "_apply_link_postprocess",
                        lambda fp, url, cfg, **kw: pp_calls.append(fp) or (fp, "skip"))
    cfg = {"language": "zh", "link_dir": str(out), "post_audio_only": True,
           "feature_flags": {"alt_media_adapters": False}}
    ok, msg, fp = core.run_link_download("https://www.xiaohongshu.com/explore/g", cfg)
    assert ok is True, msg
    assert pp_calls == []
    assert "后处理跳过" not in msg


# ---------------- 二轮安全/隐患加固回归 ----------------

def test_credentials_never_shared_across_shared_hosting_or_redirect():
    import urllib.request
    # 正常同站子域保留凭据
    assert core._hosts_share_site("www.xiaohongshu.com", "cdn.xiaohongshu.com") is True
    assert core._hosts_share_site("www.xiaohongshu.com", "evilsite.com") is False
    # 共享托管域的不同用户子域绝不能视为同站（github.io / vercel.app / pages.dev 等）
    assert core._hosts_share_site("alice.github.io", "bob.github.io") is False
    assert core._hosts_share_site("a.vercel.app", "b.vercel.app") is False
    assert core._hosts_share_site("x.pages.dev", "y.pages.dev") is False
    assert core._hosts_share_site("a.co.uk", "b.co.uk") is False
    hdr = {"Cookie": "sessionid=secret", "Authorization": "Bearer t", "Referer": "https://www.doubao.com/"}
    out = core._headers_for_media_target("https://alice.github.io/v.mp4", "https://bob.github.io/page", hdr)
    assert "Cookie" not in out and "Authorization" not in out and out.get("Referer")
    # 重定向处理器：跨站或 https→http 降级剥离凭据，同站保留
    rh = nmre._SafeRedirectHandler()
    req = urllib.request.Request("https://page.example.com/a", headers=hdr)
    new = rh.redirect_request(req, None, 302, "Found", {}, "https://cdn.other.com/v.mp4")
    assert new is not None
    assert not any(k.lower() in ("cookie", "authorization") for k in new.headers)
    assert any(k.lower() == "referer" for k in new.headers)
    new_same = rh.redirect_request(req, None, 302, "Found", {}, "https://page.example.com/b")
    assert any(k.lower() == "cookie" for k in new_same.headers)
    new_down = rh.redirect_request(req, None, 302, "Found", {}, "http://page.example.com/b")
    assert not any(k.lower() in ("cookie", "authorization") for k in new_down.headers)


def test_alt_media_per_item_headers_strip_cross_site_cookie(monkeypatch, tmp_path):
    import alt_media
    seen = []
    def fake_get(u, hdr, proxy, timeout, max_bytes=0):
        seen.append((u, dict(hdr)))
        return b"\xff\xd8\xff\xe0" + b"x" * 800, {"Content-Type": "image/jpeg"}, 200
    monkeypatch.setattr(alt_media, "_http_get", fake_get)
    result = {"title": "图集", "page_url": "https://www.doubao.com/page",
              "items": [{"url": "https://cdn.other.com/a.jpg", "type": "image", "ext": "jpg"},
                        {"url": "https://img.doubao.com/b.jpg", "type": "image", "ext": "jpg"}]}
    hdr = {"Cookie": "sessionid=secret", "Authorization": "Bearer t", "Referer": "https://www.doubao.com/page"}
    saved, err = alt_media.download_media(
        result, str(tmp_path), headers=hdr,
        header_for_url=lambda u: core._headers_for_media_target(
            u, "https://www.doubao.com/page", hdr, None))
    assert not err and len(saved) == 2
    cross = dict((u, h) for u, h in seen)
    assert "Cookie" not in cross["https://cdn.other.com/a.jpg"]
    assert "Authorization" not in cross["https://cdn.other.com/a.jpg"]
    # 同站子域仍保留登录态（部分平台 CDN 需要）
    assert cross["https://img.doubao.com/b.jpg"].get("Cookie") == "sessionid=secret"


def test_apply_link_postprocess_skips_gallery_images(monkeypatch, tmp_path):
    import postprocess as pp
    fp = tmp_path / "pic.jpg"
    fp.write_bytes(b"\xff\xd8\xff\xe0" + b"x" * 100)
    called = []
    monkeypatch.setattr(pp, "postprocess_file", lambda *a, **k: called.append(1))
    nf, note = core._apply_link_postprocess(str(fp), "https://www.doubao.com/note/1", {"post_audio_only": True})
    assert nf == str(fp) and note == "" and called == []


def test_long_media_sel_json_is_not_truncated():
    import task_store
    mi = {"list_key": "bgm", "index": 0, "url": "https://cdn.example.com/a.mp3?sign=" + "x" * 2500,
          "kind": "audio", "role": "bgm", "extract_audio": False, "label": "背景音乐"}
    raw = json.dumps(mi, ensure_ascii=False, separators=(",", ":"))
    cleaned = task_store.clean_task_fields({"id": "t1", "media_sel": raw})
    assert json.loads(cleaned["media_sel"]) == mi
