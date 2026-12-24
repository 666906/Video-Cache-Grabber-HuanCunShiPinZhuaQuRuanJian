# -*- coding: utf-8 -*-
"""v5.3.0 P1：N_m3u8DL-RE 第二引擎封装 + 直链/直播/链接下载三处兜底接入测试。"""

import os
import sys
import time

import pytest

import nmre_engine as ne


def _touch(path, data=b"x"):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(str(path), "wb") as f:
        f.write(data)


from media_fixtures import build_valid_mp4
MP4_BYTES = build_valid_mp4(40000)


@pytest.fixture(autouse=True)
def _clean_nmre_env(monkeypatch):
    monkeypatch.delenv("DY_NM3U8DL_RE", raising=False)
    monkeypatch.delenv("DY_RUNTIME_DIR", raising=False)


# ----------------------------------------------------------------------
# 1. 引擎定位 / URL 判定 / 参数构造
# ----------------------------------------------------------------------
def test_find_nmre_env_file_dir_and_runtime(tmp_path, monkeypatch):
    assert ne.find_nmre(runtime_dir=str(tmp_path)) == ""
    rt = tmp_path / "runtime"
    exe = rt / "N_m3u8DL-RE.exe"
    _touch(exe)
    assert ne.find_nmre(runtime_dir=str(rt)) == os.path.abspath(str(exe))
    # engine 目录布局
    engine = rt / "engine"
    _touch(rt / "python.exe")
    os.makedirs(str(engine), exist_ok=True)
    assert ne.find_nmre(engine_dir=str(engine)) == os.path.abspath(str(exe))
    # 环境变量直接指定文件 / 目录
    alt = tmp_path / "other" / "N_m3u8DL-RE"
    _touch(alt)
    monkeypatch.setenv("DY_NM3U8DL_RE", str(alt))
    assert ne.find_nmre(runtime_dir=str(tmp_path / "none")) == os.path.abspath(str(alt))
    monkeypatch.setenv("DY_NM3U8DL_RE", '"%s"' % str(alt.parent))
    assert ne.find_nmre(runtime_dir=str(tmp_path / "none")) == os.path.abspath(str(alt))


def test_media_kind_and_hms():
    assert ne.media_kind("https://cdn.example/a/master.m3u8?token=1") == "hls"
    assert ne.media_kind("https://cdn.example/a/live.M3U") == "hls"
    assert ne.media_kind("https://cdn.example/a/manifest.mpd") == "dash"
    assert ne.media_kind("https://cdn.example/a/v.mp4") == ""
    assert ne.media_kind("https://x/play", "application/vnd.apple.mpegurl") == "hls"
    assert ne.media_kind("https://x/play", "application/dash+xml") == "dash"
    assert ne.is_hls_or_dash_url("https://x/a.m3u8") is True
    assert ne.format_hms(3661) == "01:01:01"
    assert ne.format_hms(0) == "00:00:00"
    assert ne.format_hms(-5) == "00:00:00"


def test_build_command_vod_defaults_and_headers():
    cmd = ne.build_command(
        "C:/rt/N_m3u8DL-RE.exe", "https://cdn.example/v.m3u8", "C:/out",
        save_name="nmre_out", tmp_dir="C:/tmp",
        headers={"Referer": "https://page.example/p", "Cookie": "a=1; b=2",
                 "Host": "evil.example", "Content-Length": "10", "Accept-Encoding": "gzip",
                 "User-Agent": "UA", "X-Empty": "", "X-Bad": "ok\r\nInjected: 1"},
        ffmpeg_path="C:/rt/ffmpeg/ffmpeg.exe", thread_count=6, timeout=25, retry_count=4)
    assert cmd[0] == "C:/rt/N_m3u8DL-RE.exe"
    assert cmd[1] == "https://cdn.example/v.m3u8"
    for tok in ("--no-log", "--no-ansi-color", "--auto-select", "-M"):
        assert tok in cmd
    # v0.6.0-beta release 20260628 不支持 --no-config / --live-idle-timeout，绝不能发出去
    assert "--no-config" not in cmd and "--live-idle-timeout" not in cmd
    def val(flag):
        return cmd[cmd.index(flag) + 1]
    assert val("--use-system-proxy") == "false"
    assert val("--ui-language") == "en-US"
    assert val("--save-dir") == "C:/out"
    assert val("--save-name") == "nmre_out"
    assert val("--tmp-dir") == "C:/tmp"
    assert val("--ffmpeg-binary-path") == "C:/rt/ffmpeg/ffmpeg.exe"
    assert val("--http-request-timeout") == "25"
    assert val("--download-retry-count") == "4"
    assert val("--thread-count") == "6"
    assert val("-M") == "format=mp4"
    assert "--custom-proxy" not in cmd
    assert "--live-real-time-merge" not in cmd and "--live-record-limit" not in cmd
    hs = [cmd[i + 1] for i, x in enumerate(cmd) if x == "-H"]
    joined = " || ".join(hs)
    assert "Referer: https://page.example/p" in joined and "Cookie: a=1; b=2" in joined
    assert "Host:" not in joined and "Content-Length:" not in joined and "Accept-Encoding:" not in joined
    assert "X-Empty" not in joined
    assert all("\n" not in h and "\r" not in h for h in hs)
    assert "Injected: 1" not in hs  # CR/LF 被清洗，不能形成新头


def test_build_command_proxy_live_and_pre_args():
    cmd = ne.build_command("nmre", "https://x/live.m3u8", "/out", proxy="http://127.0.0.1:7890",
                           live=True, max_sec=605,
                           pre_args=["-c", "print(1)"])
    assert cmd[0] == "nmre" and cmd[1:3] == ["-c", "print(1)"] and cmd[3] == "https://x/live.m3u8"
    assert cmd[cmd.index("--custom-proxy") + 1] == "http://127.0.0.1:7890"
    assert "--live-real-time-merge" in cmd
    assert cmd[cmd.index("--live-record-limit") + 1] == "00:10:05"
    assert "--live-idle-timeout" not in cmd
    # socks5 经统一本地桥转成无凭据 HTTP 代理再传给 --custom-proxy；非法协议才拒绝
    cmd2 = ne.build_command("nmre", "https://x/a.m3u8", "/out", proxy="socks5://127.0.0.1:1")
    assert cmd2[cmd2.index("--custom-proxy") + 1].startswith("http://127.0.0.1:")
    with pytest.raises(ValueError):
        ne.build_command("nmre", "https://x/a.m3u8", "/out", proxy="socks4://127.0.0.1:1")


def test_find_output_file_prefers_exact_mp4(tmp_path):
    _touch(tmp_path / "nmre_out.mkv", b"a" * 100)
    _touch(tmp_path / "nmre_out.mp4", b"b" * 100)
    _touch(tmp_path / "nmre_out.json", b"{}")
    _touch(tmp_path / "other.mp4", b"c" * 999)
    assert ne.find_output_file(str(tmp_path), "nmre_out") == str(tmp_path / "nmre_out.mp4")
    os.remove(str(tmp_path / "nmre_out.mp4"))
    assert ne.find_output_file(str(tmp_path), "nmre_out") == str(tmp_path / "nmre_out.mkv")
    assert ne.find_output_file(str(tmp_path), "nmre_out", min_bytes=1000) == ""
    assert ne.find_output_file(str(tmp_path), "missing") == ""


def test_manifest_is_live(monkeypatch):
    pages = {
        "https://x/live.m3u8": "#EXTM3U\n#EXTINF:2,\nseg1.ts\n",
        "https://x/vod.m3u8": "#EXTM3U\n#EXTINF:2,\nseg1.ts\n#EXT-X-ENDLIST\n",
        "https://x/master.m3u8": "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\nlow/live.m3u8\n",
        "https://x/low/live.m3u8": "#EXTM3U\n#EXTINF:2,\nseg1.ts\n",
        "https://x/master_vod.m3u8": "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\nlow/vod.m3u8\n",
        "https://x/low/vod.m3u8": "#EXTM3U\n#EXTINF:2,\nseg1.ts\n#EXT-X-ENDLIST\n",
        "https://x/live.mpd": '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="dynamic"></MPD>',
        "https://x/vod.mpd": '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static"></MPD>',
        "https://x/bad.m3u8": "<html>nope</html>",
        "https://x/bad.mpd": "<html>nope</html>",
    }
    monkeypatch.setattr(ne, "fetch_manifest_text",
                        lambda url, headers=None, proxy="", timeout=10.0, max_bytes=0: pages.get(url, ""))
    assert ne.manifest_is_live("https://x/live.m3u8") is True
    assert ne.manifest_is_live("https://x/vod.m3u8") is False
    assert ne.manifest_is_live("https://x/master.m3u8") is True
    assert ne.manifest_is_live("https://x/master_vod.m3u8") is False
    assert ne.manifest_is_live("https://x/live.mpd") is True
    assert ne.manifest_is_live("https://x/vod.mpd") is False
    assert ne.manifest_is_live("https://x/bad.m3u8") is None
    assert ne.manifest_is_live("https://x/bad.mpd") is None
    assert ne.manifest_is_live("https://x/v.mp4") is None


# ----------------------------------------------------------------------
# 2. 子进程执行：成功 / 失败 / 取消 / 超时 / 大文件确认
# ----------------------------------------------------------------------
FAKE_OK = r'''
import os, sys
url = sys.argv[1]
args = sys.argv[2:]
def val(flag):
    return args[args.index(flag)+1] if flag in args else ""
save_dir = val("--save-dir")
os.makedirs(save_dir, exist_ok=True)
with open(os.path.join(save_dir, (val("--save-name") or "out") + ".mp4"), "wb") as f:
    f.write(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 40000)
print("downloaded OK")
'''

FAKE_FAIL = r'''
import sys
print("ERROR: manifest 403 forbidden")
sys.exit(2)
'''

FAKE_SLEEP = r'''
import time
time.sleep(30)
'''

FAKE_GROW = r'''
import os, sys, time
args = sys.argv[2:]
def val(flag):
    return args[args.index(flag)+1] if flag in args else ""
save_dir = val("--save-dir")
os.makedirs(save_dir, exist_ok=True)
with open(os.path.join(save_dir, "partial.tmp"), "wb") as f:
    f.write(b"x" * 90000)
time.sleep(1.2)
with open(os.path.join(save_dir, (val("--save-name") or "out") + ".mp4"), "wb") as f:
    f.write(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 40000)
'''


def _fake_download(tmp_path, code, **kw):
    save_dir = tmp_path / "out"
    tmp = tmp_path / "tmp"
    kw.setdefault("nmre_path", sys.executable)
    kw.setdefault("pre_args", ["-c", code])
    kw.setdefault("timeout", 10)
    return ne.download("https://cdn.example/v.m3u8", str(save_dir), save_name="nmre_out",
                       tmp_dir=str(tmp), **kw)


def test_download_success_and_failure(tmp_path):
    ok, fp, err = _fake_download(tmp_path / "ok", FAKE_OK)
    assert ok and err == "" and os.path.isfile(fp)
    assert os.path.basename(fp) == "nmre_out.mp4"
    ok, fp, err = _fake_download(tmp_path / "bad", FAKE_FAIL)
    assert not ok and fp == "" and "403 forbidden" in err


def test_download_cancel(tmp_path):
    t0 = time.monotonic()
    ok, fp, err = _fake_download(tmp_path, FAKE_SLEEP,
                                 cancel_check=lambda: time.monotonic() - t0 > 0.4)
    assert not ok and fp == "" and err == "已取消下载"
    assert time.monotonic() - t0 < 12


def test_download_timeout_limit(tmp_path):
    t0 = time.monotonic()
    ok, fp, err = _fake_download(tmp_path, FAKE_SLEEP, timeout_limit=0.4)
    assert not ok and "超时" in err
    assert time.monotonic() - t0 < 12


def test_download_idle_timeout(tmp_path):
    # 下载体长期不增长（模拟直播卡死/断流挂起）→ 看门狗结束进程，不无限等待
    t0 = time.monotonic()
    ok, fp, err = _fake_download(tmp_path, FAKE_SLEEP, idle_timeout=0.6)
    assert not ok and "空闲超时" in err
    assert time.monotonic() - t0 < 12


def test_download_large_confirm_denied_and_allowed(tmp_path):
    seen = []

    def deny(proc, size):
        seen.append(int(size))
        return False, "用户取消下载（测试拒绝）"

    t0 = time.monotonic()
    ok, fp, err = _fake_download(tmp_path / "deny", FAKE_GROW, confirm_threshold=50000,
                                 large_confirm=deny)
    assert not ok and fp == "" and "用户取消下载" in err
    assert seen and seen[0] >= 50000
    assert time.monotonic() - t0 < 12
    seen2 = []

    def allow(proc, size):
        seen2.append(int(size))
        return True, ""

    ok, fp, err = _fake_download(tmp_path / "allow", FAKE_GROW, confirm_threshold=50000,
                                 large_confirm=allow)
    assert ok and os.path.isfile(fp) and err == ""
    assert len(seen2) == 1  # 允许后不重复弹窗


def test_download_missing_exe_and_url(tmp_path):
    # 显式给空 runtime/engine 目录，避免便携版 runtime\python.exe 旁的随包 NMRE 污染测试。
    empty = str(tmp_path / "no_runtime")
    ok, fp, err = ne.download("https://x/a.m3u8", str(tmp_path), nmre_path="",
                              runtime_dir=empty, engine_dir=empty)
    assert not ok and "未找到" in err
    ok, fp, err = ne.download("", str(tmp_path), nmre_path=sys.executable)
    assert not ok and "缺少" in err


def test_kill_process_does_not_reap_main_proc_and_fake_zero_exit():
    """psutil 回收子进程会让 Popen.poll() 因 ECHILD 误报 0；kill_process 必须保留主进程给 Popen 回收。"""
    import subprocess
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    time.sleep(0.25)
    ne.kill_process(p)
    rc = p.wait(timeout=6)
    assert rc != 0


# ----------------------------------------------------------------------
# 3. browser_worker 直链兜底接入
# ----------------------------------------------------------------------
def _work_dirs(monkeypatch, bw, tmp_path):
    out = tmp_path / "out"
    root = tmp_path / "root"
    os.makedirs(str(out), exist_ok=True)
    os.makedirs(str(root), exist_ok=True)
    monkeypatch.setattr(bw, "OUT", str(out))
    monkeypatch.setattr(bw, "ROOT", str(root))
    return out, root


def test_save_direct_job_nmre_fallback_success(monkeypatch, tmp_path):
    import browser_worker as bw
    out, root = _work_dirs(monkeypatch, bw, tmp_path)
    monkeypatch.setattr(bw, "_flag", lambda n: False if n == "hls_manual_repair" else True)
    monkeypatch.setattr(bw, "_run_ytdlp", lambda *a, **k: (None, "ERROR: 403 Forbidden"))
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(bw, "_nmre_path", lambda: "/fake/N_m3u8DL-RE.exe")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    calls = {}

    def fake_nmre_download(url, save_dir, **kw):
        calls["url"] = url
        calls["kw"] = kw
        os.makedirs(save_dir, exist_ok=True)
        fp = os.path.join(save_dir, "nmre_out.mp4")
        with open(fp, "wb") as f:
            f.write(MP4_BYTES)
        return True, fp, ""

    monkeypatch.setattr(bw._nmre_engine, "download", fake_nmre_download)
    job = {"url": "https://cdn.example/v.m3u8", "title": "我的视频", "site": "示例站",
           "ext": ".m3u8", "key": "k1", "kind": "direct"}
    fp, err = bw._save_direct_job(job)
    assert err == "" and fp and os.path.isfile(fp)
    assert os.path.basename(fp).startswith("我的视频_") and fp.endswith(".mp4")
    assert calls["url"] == "https://cdn.example/v.m3u8"
    assert calls["kw"]["live"] is False
    assert calls["kw"]["save_name"] == "nmre_out"
    assert calls["kw"]["ffmpeg_path"] == "/fake/ffmpeg"
    # 临时目录清理干净
    assert [n for n in os.listdir(str(root)) if n.startswith("nmre_")] == []


def test_save_direct_job_nmre_skipped_when_declined_or_cancelled(monkeypatch, tmp_path):
    import browser_worker as bw
    out, root = _work_dirs(monkeypatch, bw, tmp_path)
    monkeypatch.setattr(bw, "_flag", lambda n: False if n == "hls_manual_repair" else True)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(bw, "_nmre_path", lambda: "/fake/N_m3u8DL-RE.exe")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    called = []
    monkeypatch.setattr(bw._nmre_engine, "download",
                        lambda *a, **k: (called.append(1) or (False, "", "should not run")))
    declined = "用户取消下载（文件约 2.00 GB，超过 1.00 GB）"
    monkeypatch.setattr(bw, "_run_ytdlp", lambda *a, **k: (None, declined))
    job = {"url": "https://cdn.example/v.m3u8", "title": "大文件", "site": "示例站",
           "ext": ".m3u8", "key": "k2", "kind": "direct"}
    fp, err = bw._save_direct_job(job)
    assert fp is None and declined in err
    assert not called
    # 超时同样跳过
    monkeypatch.setattr(bw, "_run_ytdlp", lambda *a, **k: (None, "下载超时"))
    fp, err = bw._save_direct_job(job)
    assert fp is None and "下载超时" in err and not called


def test_save_direct_job_nmre_failure_keeps_original_error(monkeypatch, tmp_path):
    import browser_worker as bw
    out, root = _work_dirs(monkeypatch, bw, tmp_path)
    monkeypatch.setattr(bw, "_flag", lambda n: False if n == "hls_manual_repair" else True)
    monkeypatch.setattr(bw, "_run_ytdlp", lambda *a, **k: (None, "original 403"))
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(bw, "_nmre_path", lambda: "/fake/N_m3u8DL-RE.exe")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw._nmre_engine, "download",
                        lambda *a, **k: (False, "", "nmre boom"))
    job = {"url": "https://cdn.example/v.m3u8", "title": "t", "site": "s",
           "ext": ".m3u8", "key": "k3", "kind": "direct"}
    fp, err = bw._save_direct_job(job)
    assert fp is None
    assert "original 403" in err and "N_m3u8DL-RE 兜底：nmre boom" in err


# ----------------------------------------------------------------------
# 4. browser_worker 直播兜底接入
# ----------------------------------------------------------------------
def test_process_live_job_nmre_fallback(monkeypatch, tmp_path):
    import browser_worker as bw
    out, root = _work_dirs(monkeypatch, bw, tmp_path)
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", 60)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(bw, "_nmre_path", lambda: "/fake/N_m3u8DL-RE.exe")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_site_adapter_for", lambda **k: None)
    monkeypatch.setattr(bw, "_record_live_ts",
                        lambda urls, ts, hdr, max_sec, proxy="": (False, "403 Forbidden", False))
    monkeypatch.setattr(bw, "_history_append", lambda *a, **k: None)
    called = {}

    def fake_live(urls, hdr, max_sec, proxy, safe, tag, site, key, title, kind):
        called["args"] = (list(urls), max_sec, site, key)
        fp = os.path.join(str(out), "live_nmre.mp4")
        with open(fp, "wb") as f:
            f.write(MP4_BYTES)
        return fp, ""

    monkeypatch.setattr(bw, "_nmre_download_live", fake_live)
    job = {"key": "lk1", "kind": "direct", "url": "https://cdn.example/live/main.m3u8",
           "site": "示例站", "title": "直播标题", "headers": {"referer": "https://live.example/p"}, "ts": 1}
    res = bw._process_live_job(job, {"urls": ["https://cdn.example/live/main.m3u8"], "headers": {}})
    assert res["status"] == "saved" and os.path.isfile(res["file"])
    assert called["args"][0] == ["https://cdn.example/live/main.m3u8"]
    assert called["args"][1] == 60


def test_process_live_job_nmre_skipped_when_stream_ended(monkeypatch, tmp_path):
    import browser_worker as bw
    out, root = _work_dirs(monkeypatch, bw, tmp_path)
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", 60)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(bw, "_nmre_path", lambda: "/fake/N_m3u8DL-RE.exe")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_site_adapter_for", lambda **k: None)
    monkeypatch.setattr(bw, "_record_live_ts",
                        lambda urls, ts, hdr, max_sec, proxy="": (False, "没有新数据", False))
    monkeypatch.setattr(bw, "_history_append", lambda *a, **k: None)
    called = []
    monkeypatch.setattr(bw, "_nmre_download_live", lambda *a, **k: called.append(1) or ("", ""))
    job = {"key": "lk2", "kind": "direct", "url": "https://cdn.example/live/main.m3u8",
           "site": "示例站", "title": "直播标题", "headers": {}, "ts": 1}
    res = bw._process_live_job(job, {"urls": ["https://cdn.example/live/main.m3u8"], "headers": {}})
    assert res["status"] == "failed" and not called


# ----------------------------------------------------------------------
# 5. app_core 链接下载兜底接入
# ----------------------------------------------------------------------
def test_link_download_nmre_fallback_wrapper(monkeypatch, tmp_path):
    import app_core as core
    out_dir = tmp_path / "links"
    os.makedirs(str(out_dir), exist_ok=True)
    fp = str(out_dir / "video.mp4")
    with open(fp, "wb") as f:
        f.write(MP4_BYTES)
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda *a, **k: "")
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    monkeypatch.setattr(core, "_run_link_download_impl",
                        lambda *a, **k: (False, "ERROR: yt-dlp 403", ""))
    monkeypatch.setattr(core, "_apply_link_postprocess",
                        lambda fp_, url, cfg, **k: (fp_, ""))
    called = {}
    monkeypatch.setattr(core, "_nmre_link_fallback",
                        lambda url, cfg, **k: (called.setdefault("url", url), (fp, ""))[1])
    lines = []
    ok, msg, got = core.run_link_download("https://cdn.example/v.m3u8", {"link_dir": str(out_dir)},
                                          on_line=lines.append)
    assert ok is True and got == fp and "N_m3u8DL-RE" in msg
    assert called.get("url") == "https://cdn.example/v.m3u8"


def test_link_download_nmre_skipped_on_blocked_or_cancelled(monkeypatch, tmp_path):
    import app_core as core
    import threading
    monkeypatch.setattr(core, "_link_cookie_jar_for", lambda *a, **k: "")
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    called = []
    monkeypatch.setattr(core, "_nmre_link_fallback", lambda *a, **k: called.append(1) or ("", ""))
    monkeypatch.setattr(core, "_run_link_download_impl",
                        lambda *a, **k: (False, "该站点被站点过滤规则拦截（设置 → 站点黑白名单）", ""))
    ok, msg, got = core.run_link_download("https://cdn.example/v.m3u8", {"link_dir": str(tmp_path)})
    assert ok is False and "拦截" in msg and not called
    monkeypatch.setattr(core, "_run_link_download_impl",
                        lambda *a, **k: (False, "已取消", ""))
    ev = threading.Event()
    ev.set()
    ok, msg, got = core.run_link_download("https://cdn.example/v.m3u8", {"link_dir": str(tmp_path)},
                                          cancel_event=ev)
    assert ok is False and not called


def test_nmre_link_fallback_helper_success_and_cleanup(monkeypatch, tmp_path):
    import app_core as core
    out_dir = tmp_path / "links2"
    os.makedirs(str(out_dir), exist_ok=True)
    monkeypatch.setattr(core._nmre_engine, "find_nmre", lambda **k: "/fake/N_m3u8DL-RE.exe")
    monkeypatch.setattr(core._nmre_engine, "media_kind", lambda url, ct="": "hls")
    monkeypatch.setattr(core._nmre_engine, "manifest_is_live", lambda *a, **k: False)
    monkeypatch.setattr(core, "FFMPEG", sys.executable)  # isfile 为真即可
    monkeypatch.setattr(core, "_link_auth_headers", lambda url, cfg=None: {"User-Agent": "UA"})
    monkeypatch.setattr(core, "_link_cookie_header_cfg", lambda url, cfg=None: "sid=1")
    monkeypatch.setattr(core, "resolve_link_proxy", lambda url, cfg: ("", ""))
    monkeypatch.setattr(core, "append_download_history", lambda d: None)
    seen = {}

    def fake_download(url, save_dir, **kw):
        seen.update(kw)
        os.makedirs(save_dir, exist_ok=True)
        fp = os.path.join(save_dir, "nmre_out.mp4")
        with open(fp, "wb") as f:
            f.write(MP4_BYTES)
        return True, fp, ""

    monkeypatch.setattr(core._nmre_engine, "download", fake_download)
    lines = []
    fp, err = core._nmre_link_fallback("https://cdn.example/%E6%B5%8B%E8%AF%95%20video.m3u8?t=1",
                                       {"link_dir": str(out_dir)}, on_line=lines.append)
    assert err == "" and os.path.isfile(fp)
    assert os.path.basename(fp) == "测试 video.mp4"
    assert seen["headers"].get("Cookie") == "sid=1" and seen["headers"].get("User-Agent") == "UA"
    assert [n for n in os.listdir(str(out_dir)) if n.startswith(".nmre_tmp")] == []
    assert any("FILE:" in x for x in lines)
    # 同名冲突时自动加序号，不覆盖已有文件
    fp2, err2 = core._nmre_link_fallback("https://cdn.example/%E6%B5%8B%E8%AF%95%20video.m3u8",
                                         {"link_dir": str(out_dir)})
    assert err2 == "" and os.path.basename(fp2) == "测试 video_1.mp4"


def test_nmre_record_live_stream_helper(monkeypatch, tmp_path):
    import app_core as core
    out_dir = tmp_path / "live_out"
    os.makedirs(str(out_dir), exist_ok=True)
    monkeypatch.setattr(core._nmre_engine, "find_nmre", lambda **k: "/fake/N_m3u8DL-RE.exe")
    monkeypatch.setattr(core._nmre_engine, "is_hls_or_dash_url", lambda u: u.endswith(".m3u8"))
    monkeypatch.setattr(core, "FFMPEG", sys.executable)
    called = {}

    def fake_download(url, save_dir, **kw):
        called.update(kw)
        os.makedirs(save_dir, exist_ok=True)
        fp = os.path.join(save_dir, "nmre_live.mp4")
        with open(fp, "wb") as f:
            f.write(MP4_BYTES)
        return True, fp, ""

    monkeypatch.setattr(core._nmre_engine, "download", fake_download)
    lines = []
    fp, err = core._nmre_record_live_stream(
        "https://cdn.example/live/main.m3u8", {"referer": "https://live.example/p"},
        str(out_dir), "直播/标题", 120, "", on_line=lines.append)
    assert err == "" and fp and os.path.isfile(fp)
    assert fp.endswith(".mp4") and called["live"] is True and called["max_sec"] == 120
    assert [n for n in os.listdir(str(out_dir)) if n.startswith(".nmre_live")] == []
    # 非 HLS/DASH 不触发
    fp2, err2 = core._nmre_record_live_stream("https://cdn.example/a.flv", {}, str(out_dir), "t", 10, "")
    assert fp2 == "" and err2 == ""


def test_record_native_live_link_uses_nmre_fallback_when_ffmpeg_fails(monkeypatch, tmp_path):
    import app_core as core
    import threading
    out_dir = tmp_path / "native_live"
    os.makedirs(str(out_dir), exist_ok=True)
    monkeypatch.setattr(core, "FFMPEG", sys.executable)  # 用 py 解释器当 ffmpeg → 立即参数报错退出
    fake_fp = str(out_dir / "fallback.mp4")
    with open(fake_fp, "wb") as f:
        f.write(MP4_BYTES)
    called = {}
    def fake_live(stream_url, hdr, out_dir_, title, max_sec, proxy, **kw):
        called["stream_url"] = stream_url
        return fake_fp, ""
    monkeypatch.setattr(core, "_nmre_record_live_stream", fake_live)
    ok, msg, path = core._record_native_live_link(
        "https://cdn.example/live/main.m3u8", {"referer": "https://p"}, str(out_dir),
        "测试直播", 30, "", None, threading.Event(), {})
    assert ok is True and path == fake_fp and "N_m3u8DL-RE" in msg
    assert called["stream_url"] == "https://cdn.example/live/main.m3u8"
