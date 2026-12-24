# -*- coding: utf-8 -*-
"""v5.1.0 专项回归：活跃任务暂停/限速、多账号、后处理、自动化、直播增强、深层嗅探、CLI/API/MCP。"""
import json
import os
import subprocess
import threading
import time
import urllib.parse
from types import SimpleNamespace

import pytest

import automation as auto
import auth_profiles as ap
import download_limits as dl
import live_extras as le
import postprocess as pp


def _ffmpeg():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for p in (os.path.join(here, "runtime", "ffmpeg", "ffmpeg.exe"),
              r"C:\Users\19095\Desktop\缓存视频抓取软件_便携版\runtime\ffmpeg\ffmpeg.exe",
              os.path.join(here, "runtime", "ffmpeg", "ffmpeg")):
        if os.path.isfile(p):
            return p
    return ""


FF = _ffmpeg()


# ======================================================================
# 1. 全局限速
# ======================================================================
def test_v510_global_rate_limiter_and_effective_rate():
    now = [0.0]
    slept = []

    def sleeper(s):
        slept.append(s)
        now[0] += s

    lim = dl.GlobalRateLimiter(100, burst_seconds=0.25, clock=lambda: now[0], sleeper=sleeper)
    assert lim.enabled and abs(lim.rate_kb - 100) < 1e-6
    lim.acquire(100 * 1024)
    assert sum(slept) >= 0.7
    lim.configure(0)
    assert not lim.enabled
    slept.clear()
    lim.acquire(1024 * 1024)
    assert not slept
    assert dl.effective_rate_kb({"global_rate_limit_kb": 2048, "capture_mode": "safe",
                                 "feature_flags": {"safe_limit_rate": True}}) == 1024
    assert dl.effective_rate_kb({"global_rate_limit_kb": 512, "capture_mode": "safe",
                                 "feature_flags": {"safe_limit_rate": True}}) == 512
    assert dl.effective_rate_kb({"global_rate_limit_kb": 0, "capture_mode": "normal"}) == 0
    assert dl.ytdlp_rate_args(1024) == ["--limit-rate", "1M"]
    assert dl.ytdlp_rate_args(1500) == ["--limit-rate", "1500K"]
    assert dl.ytdlp_rate_args(0) == []


def test_v510_read_chunk_and_iter_throttled():
    class Resp:
        def __init__(self):
            self.n = 0

        def read(self, size):
            self.n += 1
            return b"x" * 1024 if self.n <= 2 else b""

    class Lim:
        def __init__(self):
            self.got = []

        def acquire(self, n):
            self.got.append(n)

    lim = Lim()
    r = Resp()
    got = []
    while True:
        c = dl.read_chunk(r, 1024, limiter=lim)
        if not c:
            break
        got.append(len(c))
    assert got == [1024, 1024] and lim.got == [1024, 1024]
    lim2 = Lim()
    assert list(dl.iter_throttled([b"ab", b"", b"cde"], limiter=lim2)) == [b"ab", b"cde"]
    assert lim2.got == [2, 3]


# ======================================================================
# 2. 多账号 / Cookie / 请求头
# ======================================================================
def test_v510_auth_profiles_crud_and_redact(tmp_path, monkeypatch):
    monkeypatch.setenv("DY_ACCOUNT_PROFILES_FILE", str(tmp_path / "accounts.json"))
    p = ap.add_profile({"name": "B站主号", "domains": "bilibili.com; www.bilibili.com",
                        "cookie": "SESSDATA=secret1; bili_jct=abc123",
                        "headers": "Referer: https://www.bilibili.com\nHost: evil.com\r\nX-Test: ok",
                        "user_agent": "UA-X", "note": "主力"})
    assert p["id"].startswith("acc-")
    assert p["domains"] == ["bilibili.com", "www.bilibili.com"]
    assert "Host" not in p["headers"] and p["headers"]["X-Test"] == "ok"
    red = ap.redact_profile(p)
    assert red["has_cookie"] and red["cookie_preview"] == "***"
    assert "secret1" not in json.dumps(red)
    assert ap.find_profile("https://www.bilibili.com/video/BV1")["id"] == p["id"]
    assert ap.find_profile("https://www.douyin.com/video/1") is None
    h = ap.headers_for(p, "https://www.bilibili.com/video/BV1")
    assert h["Cookie"] == "SESSDATA=secret1; bili_jct=abc123"
    assert h["User-Agent"] == "UA-X" and h["Referer"] == "https://www.bilibili.com"
    up = ap.update_profile(p["id"], {"note": "改过"})
    assert up and up["note"] == "改过"
    # 导出 Netscape → 再导入生成新账号
    text = ap.export_netscape(profiles=[up])
    assert "SESSDATA\tsecret1" in text and "Netscape" in text
    got = ap.import_netscape(text, name_prefix="导入")
    assert got and any(g["domains"] == ["bilibili.com"] for g in got)
    assert len(ap.load_profiles()) == 3
    # 重新加载后域名不丢失，且按域名精确匹配
    assert ap.find_profile("https://www.bilibili.com/video/BV1")["id"] == p["id"]
    assert ap.find_profile("https://www.douyin.com/video/1") is None
    assert ap.delete_profile(p["id"]) is True
    assert len(ap.load_profiles()) == 2


def test_v510_auth_temp_cookie_file_and_ytdlp_args(tmp_path):
    prof = ap.sanitize_profile({"name": "a", "domains": "example.com", "cookie_header": "a=1; b=2",
                                "headers": {"X-Extra": "1"}})
    fp = ap.cookie_file_for(prof)
    try:
        assert os.path.isfile(fp)
        txt = open(fp, "r", encoding="utf-8").read()
        assert "example.com" in txt and "a\t1" in txt
        args, cfp = ap.ytdlp_auth_args(prof)
        assert cfp and os.path.isfile(cfp) and cfp != fp
        assert "--cookies" in args and cfp in args and "--add-header" in args
        ap.cleanup_cookie_file(cfp)
    finally:
        ap.cleanup_cookie_file(fp)
    assert not os.path.exists(fp)
    # 无域名不写临时文件
    assert ap.cookie_file_for({"cookie_header": "x=1", "domains": []}) == ""


def test_v510_parse_headers_and_cookies():
    assert ap.parse_cookie_header('Cookie: a=1; b="x=y"; a=2') == [("a", "2"), ("b", "x=y")]
    hh = ap.parse_headers("A: 1\nB=2\nHost: x\nC: bad\r\nvalue\nBad Name: 1")
    # 换行注入被拆分中和：C 的值只有 "bad"，不会夹带 CR/LF；非法头名与 Host 被过滤
    assert hh == {"A": "1", "B": "2", "C": "bad"}
    assert all("\r" not in v and "\n" not in v for v in hh.values())


# ======================================================================
# 3. 自动化：定时 / 目录监控 / 导入导出 / 持久化队列
# ======================================================================
def test_v510_schedules_due_once_daily_weekly(tmp_path):
    root = str(tmp_path)
    now = time.mktime(time.strptime("2026-12-23 10:00:00", "%Y-%m-%d %H:%M:%S"))
    once = auto.add_schedule({"url": "https://example.com/1", "at": "2026-12-23 09:00", "repeat": "once"}, root=root)
    assert auto.schedule_due(once, now=now) is True
    due = auto.collect_due_schedules(now=now, root=root)
    assert len(due) == 1 and due[0]["enabled"] is False
    assert auto.collect_due_schedules(now=now + 10, root=root) == []

    # 每天 HH:MM：到点后只执行一次
    daily = auto.add_schedule({"url": "https://example.com/2", "at": "09:30", "repeat": "daily",
                                "created": time.mktime(time.strptime("2026-12-23 08:00:00", "%Y-%m-%d %H:%M:%S"))}, root=root)
    t_due = time.mktime(time.strptime("2026-12-24 09:31:00", "%Y-%m-%d %H:%M:%S"))
    assert auto.schedule_due(daily, now=t_due) is True
    auto.collect_due_schedules(now=t_due, root=root)
    assert auto.schedule_due({**daily, "last_run": t_due}, now=t_due + 3600) is False
    assert auto.schedule_due({**daily, "last_run": t_due}, now=t_due + 86400 + 10) is True

    # 每周：周一 09:00；周二不应触发（明确给定创建时间，避免测试用过去日期受“创建前不触发”保护影响）
    wk = auto.add_schedule({"url": "https://example.com/3", "at": "09:00", "repeat": "weekly",
                            "weekday": 0,
                            "created": time.mktime(time.strptime("2026-12-20 08:00:00", "%Y-%m-%d %H:%M:%S"))}, root=root)
    tue = time.mktime(time.strptime("2026-12-22 10:00:00", "%Y-%m-%d %H:%M:%S"))  # 2026-12-22 周二
    mon = time.mktime(time.strptime("2026-12-21 09:05:00", "%Y-%m-%d %H:%M:%S"))  # 周一
    assert auto.schedule_due(wk, now=tue) is False
    assert auto.schedule_due(wk, now=mon) is True
    # 带具体日期的每周重复：执行后 7 天内不重复，超过 7 天再次到期
    wk2 = auto.add_schedule({"url": "https://example.com/4", "at": "2026-12-20 09:00", "repeat": "weekly"}, root=root)
    t0 = time.mktime(time.strptime("2026-12-20 09:05:00", "%Y-%m-%d %H:%M:%S"))
    assert auto.schedule_due(wk2, now=t0) is True
    auto.collect_due_schedules(now=t0, root=root)
    wk2b = [x for x in auto.load_schedules(root=root) if x["url"].endswith("/4")][0]
    assert auto.schedule_due(wk2b, now=t0 + 3 * 86400) is False
    assert auto.schedule_due(wk2b, now=t0 + 7 * 86400 + 30) is True
    assert auto.delete_schedule(wk["id"], root=root) is True


def test_v510_import_export_and_watch_dirs(tmp_path):
    root = str(tmp_path / "root")
    csvp = tmp_path / "links.csv"
    csvp.write_text("url,title,priority\nhttps://example.com/a,标题A,high\nnot-a-url,x,low\nhttps://example.com/b,标题B,low\n", encoding="utf-8")
    items = auto.import_links_file(str(csvp))
    assert [it["url"] for it in items] == ["https://example.com/a", "https://example.com/b"]
    assert items[0]["title"] == "标题A" and items[0]["priority"] == "high"
    txp = tmp_path / "links.txt"
    txp.write_text("# comment\n1. https://example.com/c\nhttps://example.com/c\nhttps://example.com/d\n", encoding="utf-8")
    assert [it["url"] for it in auto.import_links_file(str(txp))] == ["https://example.com/c", "https://example.com/d"]
    outp = tmp_path / "out.csv"
    assert auto.export_links_csv(str(outp), items) == 2
    assert "标题A" in outp.read_text(encoding="utf-8-sig")
    recp = tmp_path / "rec.csv"
    n = auto.export_records_csv(str(recp), [{"ts": 1700000000, "site": "bili", "title": "t", "status": "saved",
                                              "url": "https://x/", "file": "f.mp4", "bytes": 10}])
    assert n == 1 and "2023-" in recp.read_text(encoding="utf-8-sig")

    # 目录监控：.url 文件被导入并移入 processed
    wdir = tmp_path / "watch"
    wdir.mkdir()
    f = wdir / "one.url"
    f.write_text("[InternetShortcut]\nURL=https://example.com/watch1\n", encoding="utf-8")
    os.utime(f, (time.time() - 5, time.time() - 5))
    got = auto.scan_watch_dirs([str(wdir)], root=root)
    assert [it["url"] for it in got] == ["https://example.com/watch1"]
    assert not f.exists() and (wdir / "processed").is_dir()
    assert auto.scan_watch_dirs([str(wdir)], root=root) == []


def test_v510_persistent_queue_priority(tmp_path):
    root = str(tmp_path)
    items = auto.load_queue(root=root)
    items, a = auto.queue_add(items, {"url": "https://example.com/low", "priority": "low"})
    items, b = auto.queue_add(items, {"url": "https://example.com/high", "priority": "high"})
    items, c = auto.queue_add(items, {"url": "https://example.com/normal", "priority": "normal"})
    items, d = auto.queue_add(items, {"url": "https://example.com/high2", "priority": "high"})
    assert [x["url"] for x in items] == ["https://example.com/high", "https://example.com/high2",
                                         "https://example.com/normal", "https://example.com/low"]
    auto.save_queue(items, root=root)
    loaded = auto.load_queue(root=root)
    assert len(loaded) == 4
    loaded, first = auto.queue_pop_next(loaded)
    assert first["url"] == "https://example.com/high" and len(loaded) == 3
    loaded, second = auto.queue_pop_next(loaded)
    assert second["url"] == "https://example.com/high2"
    assert auto.queue_add([], {"url": "bad"})[1] is None


# ======================================================================
# 4. 后处理与弹幕
# ======================================================================
def test_v510_postprocess_options_and_command():
    o = pp.normalize_options({"container": "webm", "video_codec": "copy", "audio_codec": "copy"})
    assert o["video_codec"] == "vp9" and o["audio_codec"] == "opus" and o["container"] == "webm"
    o2 = pp.normalize_options({"container": "mp3", "audio_codec": "copy"})
    assert o2["audio_only"] is True and o2["audio_codec"] == "mp3"
    assert pp.needs_processing(o) and not pp.needs_processing(pp.normalize_options({}))
    cmd = pp.build_ffmpeg_command("ffmpeg", "a.mp4", "b.mkv", pp.normalize_options(
        {"container": "mkv", "embed_subtitles": True, "embed_cover": True, "embed_metadata": True,
         "video_codec": "h264", "audio_codec": "aac", "audio_bitrate": "128k"}),
        sub_files=["s.srt"], cover_file="c.jpg", meta={"title": "T"})
    joined = " ".join(cmd)
    assert "s.srt" in joined and "c.jpg" in joined and "title=T" in joined
    assert "-c:v libx264" in joined and "-c:a aac" in joined and "-b:a 128k" in joined
    assert "attached_pic" in joined and "-c:s copy" in joined
    cmd2 = pp.build_ffmpeg_command("ffmpeg", "a.mp4", "b.mp4", pp.normalize_options(
        {"container": "mp4", "burn_subtitles": True, "embed_subtitles": True}), sub_files=["s.srt"])
    j2 = " ".join(cmd2)
    assert "-vf subtitles=" in j2 and "libx264" in j2 and "mov_text" in j2
    cmd3 = pp.build_ffmpeg_command("ffmpeg", "a.mp4", "b.m4a", pp.normalize_options(
        {"container": "m4a", "audio_only": True, "embed_cover": True}), cover_file="c.jpg")
    j3 = " ".join(cmd3)
    assert "-map 0:a:0" in j3 and "-map 1:v:0" in j3 and "attached_pic" in j3 and "-vn -sn" not in j3


def test_v510_danmaku_xml_to_ass_and_extract():
    assert pp.extract_bvid_cid("https://www.bilibili.com/video/BV1xx411c7mD?p=2&cid=123") == ("BV1xx411c7mD", "123")
    xml = ('<?xml version="1.0" encoding="UTF-8"?><i>'
           '<d p="1.5,1,25,16777215,1700000000,0,abc,1">滚动{弹幕}</d>'
           '<d p="2.0,5,25,16711680,1700000000,0,def,2">顶部弹幕</d>'
           '<d p="3.0,4,25,255,1700000000,0,ghi,3">底部弹幕</d></i>')
    ass = pp.danmaku_xml_to_ass(xml.encode("utf-8"))
    assert "[Script Info]" in ass and "滚动｛弹幕｝" in ass and "顶部弹幕" in ass and "底部弹幕" in ass
    assert ass.count("Dialogue:") == 3 and "0:00:03.00" in ass
    assert "\\an8" in ass and "\\an2" in ass


@pytest.mark.skipif(not FF, reason="需要便携版 ffmpeg")
def test_v510_postprocess_real_ffmpeg(tmp_path):
    src = str(tmp_path / "src.mp4")
    r = subprocess.run([FF, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                        "-i", "color=c=blue:s=160x120:d=1", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", src],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0 or not os.path.isfile(src):
        pytest.skip("ffmpeg 缺少 lavfi 编码器")
    # 仅提取音频为 mp3
    res = pp.postprocess_file(src, {"container": "mp3"}, ffmpeg=FF)
    assert res["ok"] and res["changed"] and res["output"].endswith("_post.mp3")
    assert os.path.getsize(res["output"]) > 1000
    # 转 MKV 并删除源
    res2 = pp.postprocess_file(src, {"container": "mkv", "remove_source": True}, ffmpeg=FF)
    assert res2["ok"] and res2["output"].endswith("_post.mkv")
    assert not os.path.exists(src) and os.path.isfile(res2["output"])
    # 没有字幕/封面文件时，“仅嵌字幕”不应生成重复文件
    src2 = str(tmp_path / "src2.mp4")
    subprocess.run([FF, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "color=c=red:s=160x120:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", src2],
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    res3 = pp.postprocess_file(src2, {"embed_subtitles": True, "embed_cover": True}, ffmpeg=FF)
    assert res3["ok"] and res3["changed"] is False and res3["output"] == src2
    # 外挂字幕混流进 MKV
    srt = str(tmp_path / "src2.srt")
    with open(srt, "w", encoding="utf-8") as f:
        f.write("1\n00:00:00,000 --> 00:00:00,800\nHello subtitle\n")
    res4 = pp.postprocess_file(src2, {"container": "mkv", "embed_subtitles": True}, ffmpeg=FF)
    assert res4["ok"] and res4["output"].endswith("_post.mkv")
    # 取消立即返回失败
    class C:
        def is_set(self):
            return True
    res5 = pp.postprocess_file(src2, {"container": "mp4", "video_codec": "h264"}, ffmpeg=FF, cancel=C())
    assert res5["ok"] is False


# ======================================================================
# 5. 直播增强：聊天轮询与分段合并
# ======================================================================
def test_v510_live_chat_recorder_dedupe(tmp_path):
    assert le.bili_live_room_id("https://live.bilibili.com/12345?x=1") == "12345"
    assert le.bili_live_room_id("https://live.bilibili.com/blanc/88") == "88"
    assert le.bili_live_room_id("https://example.com/watch?room_id=77") == "77"
    calls = []

    def fetcher(rid):
        calls.append(rid)
        return [{"timeline": "2026-12-23 10:00:00", "uid": "1", "user": "甲", "text": "你好"},
                {"timeline": "2026-12-23 10:00:05", "uid": "2", "user": "乙", "text": "666"}]

    rec = le.LiveChatRecorder(str(tmp_path / "live_room"), room_id="12345", interval=0.05, fetcher=fetcher)
    assert rec.start() is True
    time.sleep(0.35)
    n = rec.stop(timeout=2)
    assert n >= 2 and rec.jsonl_path.endswith(".chat.jsonl") and rec.txt_path.endswith(".chat.txt")
    lines = open(rec.jsonl_path, "r", encoding="utf-8").read().strip().splitlines()
    assert len(lines) == 2
    rec2 = le.LiveChatRecorder(str(tmp_path / "live_room"), room_id="12345", interval=0.05, fetcher=fetcher)
    rec2.poll_once()
    # 新建实例重新轮询会再写，但同一实例内会去重
    assert rec2.poll_once() == 0
    txt = open(rec.txt_path, "r", encoding="utf-8").read()
    assert "甲: 你好" in txt and "乙: 666" in txt


@pytest.mark.skipif(not FF, reason="需要便携版 ffmpeg")
def test_v510_merge_segments_and_find_parts(tmp_path):
    parts = []
    for i, col in enumerate(("red", "green")):
        p = str(tmp_path / ("live_part%02d.ts" % (i + 1)))
        subprocess.run([FF, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                        "-i", "color=c=%s:s=160x120:d=1" % col, "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-f", "mpegts", p],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            parts.append(p)
    if len(parts) < 2:
        pytest.skip("ffmpeg 无法生成测试分片")
    found = le.find_segment_parts(parts[0])
    assert found == sorted(parts)
    out = str(tmp_path / "live_merged.mp4")
    merged = le.merge_segments(parts, out, ffmpeg=FF, remove_parts=False)
    assert merged and os.path.getsize(merged) > 1000
    assert all(os.path.isfile(p) for p in parts)


# ======================================================================
# 6. Worker：活跃暂停、账号头、限速、后处理接入
# ======================================================================
def test_v510_worker_pause_helpers_and_auth_headers(tmp_path, monkeypatch):
    import browser_worker as bw
    monkeypatch.setenv("DY_ACCOUNT_PROFILES_FILE", str(tmp_path / "acc.json"))
    ap.add_profile({"name": "t", "domains": "example.com", "cookie": "sid=xyz",
                    "headers": {"X-Test": "1"}})
    h = bw._auth_headers_for("https://example.com/v.mp4", base_headers={"referer": "https://example.com/"})
    low = {k.lower(): v for k, v in h.items()}
    assert "sid=xyz" in low.get("cookie", "") and low.get("x-test") == "1"
    assert low.get("referer") == "https://example.com/"
    # 幂等：已有 cookie 不重复追加
    h2 = bw._auth_headers_for("https://example.com/v.mp4", base_headers=h)
    low2 = {k.lower(): v for k, v in h2.items()}
    assert low2["cookie"].count("sid=xyz") == 1

    key = "job-pause-test"
    ev = threading.Event()
    bw._PAUSE_EVENTS[key] = ev
    bw._set_pause_key(key, True)
    assert bw._is_paused_key(key)
    res = []

    def waiter():
        res.append(bw._wait_if_paused(key, None, poll=0.05))

    th = threading.Thread(target=waiter)
    t0 = time.time()
    th.start()
    time.sleep(0.2)
    assert th.is_alive()  # 暂停中阻塞
    bw._set_pause_key(key, False)
    th.join(2)
    assert res == [True] and time.time() - t0 >= 0.15
    bw._set_pause_key(key, False)


def test_v510_worker_direct_download_uses_auth_and_postprocess(tmp_path, monkeypatch):
    import browser_worker as bw
    monkeypatch.setenv("DY_ACCOUNT_PROFILES_FILE", str(tmp_path / "acc.json"))
    ap.add_profile({"name": "t", "domains": "cdn.example", "cookie": "tok=abc", "headers": {"X-Acc": "9"}})
    data = b"0" * 65536
    seen = {}

    class Resp:
        def __init__(self):
            self.headers = {"Content-Length": str(len(data))}
            self.status = 200
            self._b = data
            self._p = 0

        def read(self, n=-1):
            if self._p >= len(self._b):
                return b""
            c = self._b[self._p:self._p + (n if n and n > 0 else len(self._b))]
            self._p += len(c)
            return c

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.close()
            return False

    class Opener:
        def open(self, req, timeout=30):
            seen["headers"] = {k.lower(): v for k, v in req.header_items()}
            return Resp()

    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: Opener())
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_mp4_structure_ok", lambda p: True)
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_SAFE_MODE", False)
    monkeypatch.setattr(bw, "_check_cancel", lambda: None)
    monkeypatch.setattr(bw, "_job_cancel_event", lambda key: None)
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    # 关闭并行分支，确保走单连接逻辑
    monkeypatch.delenv("DY_PARALLEL_DIRECT", raising=False)
    monkeypatch.setattr(bw, "_flag", lambda k: False if k in ("parallel_direct",) else True)
    dest = str(tmp_path / "out.mp4")
    monkeypatch.setenv("DY_ACCOUNT_PROFILES_FILE", str(tmp_path / "acc.json"))
    # _download_direct 通过 _auth_profile_for 读取；确保无缓存残留
    bw._PROFILE_CACHE = None if hasattr(bw, "_PROFILE_CACHE") else None
    try:
        bw._AUTH_PROFILE_CACHE.clear()
    except Exception:
        pass
    sz = bw._download_direct("https://cdn.example/v.mp4", dest, headers={"referer": "https://cdn.example/"})
    assert sz == len(data) and os.path.isfile(dest)
    h = seen.get("headers") or {}
    assert "tok=abc" in h.get("cookie", "") and h.get("x-acc") == "9"
    # 后处理入口：模拟 postprocess_file 返回新文件
    calls = []

    def fake_pp(src, opts=None, info=None, ffmpeg="", cancel=None, log=None):
        calls.append((src, opts))
        out = os.path.splitext(src)[0] + "_post.mp3"
        open(out, "wb").write(b"x" * 100)
        return {"ok": True, "output": out, "changed": True, "files": [out], "error": ""}

    monkeypatch.setattr(bw._postprocess, "postprocess_file", fake_pp)
    monkeypatch.setattr(bw, "_runtime_setting", lambda key, default=None: (
        {"container": "mp3"} if key == "postprocess" else default))
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    bw._POSTPROCESS_DONE.clear()
    res_files = bw._apply_postprocess(dest, info={"title": "t"})
    assert len(calls) == 1 and calls[0][1]["container"] == "mp3"
    assert res_files and res_files[0].endswith("_post.mp3")
    # 同一路径不会重复后处理
    res_again = bw._apply_postprocess(dest, info={"title": "t"})
    assert len(calls) == 1 and res_again == [dest]
    # 外层收尾再对后处理产物调用一次时也不会二次转码（防止 _post_post）
    res_out_again = bw._apply_postprocess(res_files[0], info={"title": "t"})
    assert len(calls) == 1 and res_out_again == [res_files[0]]


# ======================================================================
# 7. 深层嗅探：JS 增强与流式上传协议
# ======================================================================
def test_v510_deep_sniff_js_and_stream_upload(tmp_path, monkeypatch):
    import browser_addon as ba
    js = ba._DEEP_SNIFF_JS
    assert "stream=1" in js and "chunk_index" in js and "scanText" in js
    assert "fetch-body" in js and "xhr-body" in js and "makeMseUploader" in js
    assert "MAX_UPLOAD = 1024 * 1024 * 1024" in js
    assert "endOfStream" in js and "pagehide" in js
    assert ba._DEEP_SNIFF_MAX_TOTAL_UPLOAD >= 1024 * 1024 * 1024

    class H(dict):
        def get(self, k, d=None):
            for kk, vv in self.items():
                if kk.lower() == k.lower():
                    return vv
            return d

    def flow(url, body):
        u = urllib.parse.urlparse(url)
        req = SimpleNamespace(host=u.hostname or "", path=(u.path or "/") + (("?" + u.query) if u.query else ""),
                              pretty_url=url, url=url, headers=H({"Content-Type": "video/mp4"}),
                              content=body, method="POST")
        resp = SimpleNamespace(status_code=None, headers=H({}), content=b"")
        return SimpleNamespace(request=req, response=resp, metadata={})

    monkeypatch.setattr(ba, "OUT", str(tmp_path / "out"))
    monkeypatch.setattr(ba, "_DEEP_UPLOAD_DIR", str(tmp_path / "uploads"))
    base = ("https://www.ixigua.com/__dy_deep_upload?ext=mp4&title=mse&upload_id=abcdef0123456789"
            "&stream=1&page=https%3A%2F%2Fwww.ixigua.com%2F1&chunk_index=")
    f0 = flow(base + "0", b"A" * 2048)
    ba._deep_sniff_handle_upload(f0)
    assert f0.response.status_code == 200, f0.response.content
    f1 = flow(base + "1", b"B" * 1024)
    ba._deep_sniff_handle_upload(f1)
    assert f1.response.status_code == 200, f1.response.content
    # 空包 finish=1 收尾
    f2 = flow(base + "2&finish=1", b"")
    ba._deep_sniff_handle_upload(f2)
    assert f2.response.status_code == 200, f2.response.content
    found = []
    for root, _d, fs in os.walk(str(tmp_path / "out")):
        for fn in fs:
            if fn.endswith(".mp4"):
                found.append(os.path.join(root, fn))
    assert len(found) == 1
    assert open(found[0], "rb").read() == b"A" * 2048 + b"B" * 1024
    # finish 后再次 finish 返回 409（无残留）不崩溃
    f3 = flow(base + "3&finish=1", b"")
    ba._deep_sniff_handle_upload(f3)
    assert f3.response.status_code == 409


# ======================================================================
# 8. CLI / API / MCP 新接口
# ======================================================================
def test_v510_cli_accounts_schedules_queue(tmp_path, monkeypatch, capsys):
    import vc_cli
    monkeypatch.setenv("DY_ACCOUNT_PROFILES_FILE", str(tmp_path / "acc.json"))
    root = str(tmp_path / "taskroot")
    monkeypatch.setenv("DY_TASK_ROOT", root)
    assert vc_cli.main(["accounts", "add", "--name", "A", "--domains", "example.com", "--cookie", "x=1"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["profile"]["name"] == "A" and "cookie_header" not in out["profile"]
    assert vc_cli.main(["accounts", "list"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["total"] == 1 and out["profiles"][0]["has_cookie"]
    assert vc_cli.main(["schedules", "add", "--url", "https://example.com/a", "--at", "09:00", "--repeat", "daily"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["schedule"]["id"].startswith("sch-")
    assert vc_cli.main(["schedules", "list"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["total"] == 1
    assert vc_cli.main(["queue", "add", "--url", "https://example.com/low", "--priority", "low"]) == 0
    capsys.readouterr()
    assert vc_cli.main(["queue", "add", "--url", "https://example.com/high", "--priority", "high"]) == 0
    capsys.readouterr()
    assert vc_cli.main(["queue", "pop"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["item"]["url"] == "https://example.com/high"


def test_v510_api_endpoints(tmp_path, monkeypatch):
    import vc_api
    monkeypatch.setenv("DY_ACCOUNT_PROFILES_FILE", str(tmp_path / "acc.json"))
    monkeypatch.setenv("DY_TASK_ROOT", str(tmp_path / "root"))
    from http.server import ThreadingHTTPServer
    import urllib.request
    srv = ThreadingHTTPServer(("127.0.0.1", 0), vc_api._Handler)
    srv.vcg_token = ""
    srv.vcg_allow_writes = True  # F-07：无 token 默认关闭写接口；本用例显式开启以覆盖全部端点
    srv.daemon_threads = True
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    def call(method, path, payload=None):
        url = "http://127.0.0.1:%d%s" % (port, path)
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode() or "{}")

    try:
        st, body = call("POST", "/v1/accounts", {"name": "acc", "domains": "example.com", "cookie": "a=1"})
        assert st == 200 and body["data"]["has_cookie"] and "a=1" not in json.dumps(body)
        aid = body["data"]["id"]
        st, body = call("GET", "/v1/accounts")
        assert st == 200 and body["data"]["total"] == 1
        st, body = call("POST", "/v1/schedules", {"url": "https://example.com/v", "at": "2030-01-01 10:00",
                                                  "repeat": "once"})
        assert st == 200 and body["data"]["id"]
        sid = body["data"]["id"]
        st, body = call("GET", "/v1/schedules")
        assert st == 200 and body["data"]["total"] == 1
        st, body = call("POST", "/v1/queue", {"url": "https://example.com/q", "priority": "high"})
        assert st == 200 and body["data"]["total"] == 1
        st, body = call("POST", "/v1/queue/pop", {})
        assert st == 200 and body["data"]["item"]["url"] == "https://example.com/q"
        st, body = call("GET", "/v1/config")
        assert st == 200 and "postprocess" in body["data"] and body["data"]["global_rate_limit_kb"] == 0
        st, body = call("DELETE", "/v1/accounts?id=" + aid)
        assert st == 200 and body["ok"] is True
        st, body = call("DELETE", "/v1/schedules?id=" + sid)
        assert st == 200 and body["ok"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_v510_mcp_new_tools(tmp_path, monkeypatch):
    import vc_mcp
    monkeypatch.setenv("DY_ACCOUNT_PROFILES_FILE", str(tmp_path / "acc.json"))
    monkeypatch.setenv("DY_TASK_ROOT", str(tmp_path / "root"))
    by_name = {t["name"]: t for t in vc_mcp._TOOLS}
    for n in ("vcg_accounts", "vcg_schedules", "vcg_queue", "vcg_config"):
        assert n in by_name
    r = vc_mcp.call_tool("vcg_accounts", {"action": "list"})
    assert json.loads(r["content"][0]["text"])["ok"] is True
    r = vc_mcp.call_tool("vcg_queue", {"action": "add", "url": "https://example.com/q", "priority": "high"})
    assert json.loads(r["content"][0]["text"])["ok"] is True
    r = vc_mcp.call_tool("vcg_queue", {"action": "pop"})
    assert json.loads(r["content"][0]["text"])["item"]["url"] == "https://example.com/q"
    r = vc_mcp.call_tool("vcg_schedules", {"action": "add", "url": "https://example.com/s",
                                           "at": "2030-01-01 10:00", "repeat": "once"})
    assert json.loads(r["content"][0]["text"])["ok"] is True
    r = vc_mcp.call_tool("vcg_config", {"action": "get"})
    assert "global_rate_limit_kb" in json.loads(r["content"][0]["text"])["config"]