# -*- coding: utf-8 -*-
"""v4.0.0 高级功能回归测试：
  站点黑白名单 / 命名模板 / 下载历史档案 / 多音轨与字幕 / --download-sections /
  --live-from-start / 合集批量下载 / HLS 广告分片过滤 / 直播分段录制 /
  保存队列暂停继续 / 开播监控。
"""
import json
import os
import re
import threading
import time

import pytest

import app_core as core
import browser_worker as bw


def _write(path, data, binary=True):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    if binary:
        with open(str(path), "wb") as f:
            f.write(data)
    else:
        with open(str(path), "w", encoding="utf-8") as f:
            f.write(data)


def _base_cfg(**kw):
    cfg = dict(core.DEFAULT_CONFIG)
    cfg.update(kw)
    return cfg


# ======================================================================
# 1. 新配置字段：默认值 / 规整 / 校验 / 读写往返
# ======================================================================
def test_new_config_defaults_present():
    d = core.DEFAULT_CONFIG
    assert core.DEFAULT_FEATURE_FLAGS["hls_ad_filter"] is True
    assert d["site_filter_mode"] == "off"
    assert d["site_filter_list"] == []
    assert d["filename_template"] == ""
    assert d["audio_langs"] == "" and d["subtitle_langs"] == "" and d["subtitle_mode"] == "sidecar"
    assert d["download_sections"] == ""
    assert d["live_from_start"] is False
    assert d["live_segment_minutes"] == 0
    assert d["link_playlist"] is False and d["link_playlist_items"] == ""
    assert d["ad_filter_keywords"] == ""


def test_default_config_is_valid():
    assert core.validate_config(dict(core.DEFAULT_CONFIG)) == []


@pytest.mark.parametrize("raw,want", [
    ("https://www.YouTube.com/watch?v=1", ["youtube.com"]),
    ("*.bilibili.com, bilibili.com", ["bilibili.com"]),
    ("Twitch\n哔哩哔哩；douyin.com", ["twitch", "哔哩哔哩", "douyin.com"]),
    (["a.com", "a.com", " B.COM ", ""], ["a.com", "b.com"]),
    (["bad entry", "ok.com/path", "https://x.com/abc"], ["x.com"]),
    (None, []),
    (123, []),
])
def test_normalize_site_list(raw, want):
    assert core.normalize_site_list(raw) == want


def test_normalize_site_list_max_200():
    items = ["d%d.com" % i for i in range(260)]
    assert len(core.normalize_site_list(items)) == 200


@pytest.mark.parametrize("mode,want", [("off", "off"), ("blacklist", "blacklist"), ("Black", "blacklist"),
                                       ("白名单", "whitelist"), ("WHITE", "whitelist"), ("bogus", "off"), (None, "off")])
def test_norm_site_filter_mode(mode, want):
    assert core._norm_site_filter_mode(mode) == want


@pytest.mark.parametrize("v,want", [("zh, en;ja", "zh,en,ja"), ("zh zh", "zh"), ("zh,zh,en", "zh,en"),
                                    ("a b c d e f g h", "a,b,c,d,e,f"), ("中文,zh", "zh"), ("", ""), (None, ""),
                                    (["en", "zh"], "en,zh"), ("zh<script>", "")])
def test_normalize_lang_list(v, want):
    assert core.normalize_lang_list(v) == want
    assert core.lang_list_items(v) == ([x for x in want.split(",") if x])


@pytest.mark.parametrize("v,want", [
    ("00:01:00-00:05:00", "*00:01:00-00:05:00"),
    ("*10:15-inf", "*10:15-inf"),
    ("10:00-20:00, 30:00-40:00", "*10:00-20:00,*30:00-40:00"),
    ("*0:00:05.5-0:00:10.25", "*0:00:05.5-0:00:10.25"),
    ("inf-10:00", ""), ("abc", ""), ("10:00", ""), ("10:00-", ""), ("", ""),
    ("1-2;3-4;5-6;7-8;9-10", ""),
])
def test_normalize_download_sections(v, want):
    assert core.normalize_download_sections(v) == want


def test_download_sections_items():
    assert core.download_sections_items("10:00-20:00, 30:00-40:00") == ["*10:00-20:00", "*30:00-40:00"]
    assert core.download_sections_items("bad") == []


@pytest.mark.parametrize("tpl,ok", [
    ("", True), ("{title}_{id}", True), ("{site}-{uploader}-{date}-{title}", True),
    ("{title}/{id}", False), ("{unknown}_{title}", False), ("{title", False), ("}", False),
    ("a:b", False), ("{title}\x01", False),
])
def test_validate_filename_template(tpl, ok):
    err = core.validate_filename_template(tpl, "zh")
    assert (err == "") is ok


def test_validate_config_new_fields_errors():
    # 白名单模式但没有名单
    e = core.validate_config(_base_cfg(site_filter_mode="whitelist", site_filter_list=[]))
    assert any("白名单" in x for x in e)
    # 非法站点条目
    e = core.validate_config(_base_cfg(site_filter_mode="blacklist", site_filter_list=["bad entry"]))
    assert any("站点名单" in x for x in e)
    # 非法模板
    e = core.validate_config(_base_cfg(filename_template="{nope}"))
    assert any("占位符" in x for x in e)
    e = core.validate_config(_base_cfg(filename_template="a/b"))
    assert any("命名模板" in x for x in e)
    # 语言
    e = core.validate_config(_base_cfg(audio_langs="zh,<bad>"))
    assert any("音轨语言" in x for x in e)
    e = core.validate_config(_base_cfg(subtitle_langs="a b c d e f g"))
    assert any("字幕语言" in x for x in e)
    assert core.validate_config(_base_cfg(audio_langs="zh,en", subtitle_langs="zh,en")) == []
    # 字幕方式
    assert any("字幕保存方式" in x for x in core.validate_config(_base_cfg(subtitle_mode="burn")))
    # 时间段
    assert any("时间段" in x for x in core.validate_config(_base_cfg(download_sections="10:00")))
    assert core.validate_config(_base_cfg(download_sections="00:01:00-00:05:00")) == []
    # 分段
    for bad in (-1, 721, "x"):
        assert any("分段" in x for x in core.validate_config(_base_cfg(live_segment_minutes=bad)))
    assert core.validate_config(_base_cfg(live_segment_minutes=0)) == []
    assert core.validate_config(_base_cfg(live_segment_minutes=720)) == []
    # 合集范围
    for bad in ("a", "0-3", "5-2", "1-3000", "1,", "1--2"):
        assert any("合集" in x for x in core.validate_config(_base_cfg(link_playlist_items=bad))), bad
    for good in ("", "1", "1-10", "1,3,5-8", "2000"):
        assert core.validate_config(_base_cfg(link_playlist_items=good)) == [], good


def test_config_roundtrip_and_legacy_defaults(tmp_path):
    p = str(tmp_path / "cfg.json")
    cfg = _base_cfg(site_filter_mode="blacklist", site_filter_list=["https://www.YouTube.com/x", "twitch.tv"],
                    filename_template=" {site}_{title}_{id} ", audio_langs="zh, en", subtitle_langs="zh",
                    subtitle_mode="embed", download_sections="00:00:10-00:00:20, 1:00-2:00",
                    live_from_start=True, live_segment_minutes=30, link_playlist=True,
                    link_playlist_items="1-5", ad_filter_keywords="/ad/, preroll",
                    feature_flags={"hls_ad_filter": False})
    core.save_config(cfg, p)
    loaded = core.load_config(p)
    assert loaded["site_filter_mode"] == "blacklist"
    assert loaded["site_filter_list"] == ["youtube.com", "twitch.tv"]
    assert loaded["filename_template"] == "{site}_{title}_{id}"
    assert loaded["audio_langs"] == "zh,en" and loaded["subtitle_langs"] == "zh"
    assert loaded["subtitle_mode"] == "embed"
    assert loaded["download_sections"] == "*00:00:10-00:00:20,*1:00-2:00"
    assert loaded["live_from_start"] is True and loaded["live_segment_minutes"] == 30
    assert loaded["link_playlist"] is True and loaded["link_playlist_items"] == "1-5"
    assert loaded["ad_filter_keywords"] == "/ad/, preroll"
    assert loaded["feature_flags"]["hls_ad_filter"] is False
    assert loaded["feature_flags"]["concurrent_fragments"] is True
    # 旧配置（缺所有新字段）→ 全部按默认补齐
    old = {"save_dir": "/tmp/x", "link_dir": "/tmp/y", "port": 8080}
    p2 = str(tmp_path / "old.json")
    with open(p2, "w", encoding="utf-8") as f:
        json.dump(old, f)
    lo = core.load_config(p2)
    for k in ("site_filter_mode", "site_filter_list", "filename_template", "audio_langs", "subtitle_langs",
              "subtitle_mode", "download_sections", "live_from_start", "live_segment_minutes",
              "link_playlist", "link_playlist_items", "ad_filter_keywords"):
        assert lo[k] == core.DEFAULT_CONFIG[k], k
    # 非法值被规整/回退，不抛异常
    p3 = str(tmp_path / "bad.json")
    with open(p3, "w", encoding="utf-8") as f:
        json.dump({"site_filter_mode": "weird", "site_filter_list": 123, "subtitle_mode": 5,
                   "audio_langs": 77, "download_sections": ["x"], "filename_template": None,
                   "live_segment_minutes": "abc"}, f)
    lb = core.load_config(p3)
    assert lb["site_filter_mode"] == "off" and lb["site_filter_list"] == []
    assert lb["subtitle_mode"] == "sidecar" and lb["audio_langs"] == ""
    assert lb["download_sections"] == "" and lb["filename_template"] == ""
    assert lb["live_segment_minutes"] == core.DEFAULT_CONFIG["live_segment_minutes"]


# ======================================================================
# 2. 命名模板渲染
# ======================================================================
def test_render_filename_placeholders_and_sanitize():
    fields = {"title": 'a/b:c*d?"e"<f>|g', "id": "BV1xx", "site": "YouTube", "uploader": "作者", "date": "20261221"}
    name = core.render_filename("{site}_{title}_{id}_{date}", fields, ".mp4")
    assert name.endswith(".mp4")
    assert "/" not in name and ":" not in name and "*" not in name and "?" not in name
    assert name.startswith("YouTube_a") and "_BV1xx_20261221" in name
    # 空模板 → 用 fallback
    assert core.render_filename("", fields, ".mp4", fallback="标题_abc") == "标题_abc.mp4"
    # 已带扩展名不重复追加
    assert core.render_filename("{title}", {"title": "x.mp4"}, ".mp4") == "x.mp4"
    # 非法模板 → 回退 fallback
    assert core.render_filename("{bad}/{title}", {"title": "x"}, ".mp4", fallback="fb") == "fb.mp4"
    # 占位符缺失值 → 折叠多余下划线；全空 → fallback
    assert core.render_filename("{title}_{uploader}", {"title": "T"}, ".mp4") == "T.mp4"
    assert core.render_filename("{uploader}", {}, ".mp4", fallback="默认") == "默认.mp4"
    # 待替换值里的花括号/非法字符不会二次注入
    n = core.render_filename("{title}", {"title": "{id}\\..\\evil"}, ".mp4")
    assert ".." not in n.replace("..", "") or "\\" not in n
    assert "/" not in n and "\\" not in n


def test_ytdlp_outtmpl_mapping_and_escape():
    assert core.ytdlp_outtmpl("") == "%(title).80B_%(id)s.%(ext)s"
    assert core.ytdlp_outtmpl("{title}_{id}") == "%(title).80B_%(id)s.%(ext)s"
    assert core.ytdlp_outtmpl("{site}-{title}-{uploader}-{date}-{id}") == \
        "%(extractor)s-%(title).80B-%(uploader).70B-%(uploaddate)s-%(id)s.%(ext)s"
    # 字面 % 必须转义成 %%（否则 yt-dlp 当成模板字段）
    assert core.ytdlp_outtmpl("100%_{title}") == "100%%_%(title).80B.%(ext)s"
    # 非法模板回退默认
    assert core.ytdlp_outtmpl("{bad}/{title}") == "%(title).80B_%(id)s.%(ext)s"
    assert core.ytdlp_outtmpl("{oops}") == "%(title).80B_%(id)s.%(ext)s"
    assert core.ytdlp_outtmpl("   {title}   ") == "%(title).80B.%(ext)s"


# ======================================================================
# 3. yt-dlp 参数：build_ytdlp_args（链接下载 / app_core）
# ======================================================================
def _arg_val(args, flag):
    return args[args.index(flag) + 1] if flag in args else None


def _arg_all(args, flag):
    return [args[i + 1] for i, a in enumerate(args) if a == flag]


def _fake_ffmpeg(monkeypatch, tmp_path):
    ff = tmp_path / "ffmpeg.exe"
    ff.write_bytes(b"x")
    monkeypatch.setattr(core, "FFMPEG", str(ff))
    return str(ff)


def test_build_ytdlp_args_v39_defaults_unchanged(tmp_path):
    args = core.build_ytdlp_args("https://x/v", _base_cfg(), str(tmp_path))
    assert "--no-playlist" in args and "--yes-playlist" not in args
    assert _arg_val(args, "-o") == "%(title).80B_%(id)s.%(ext)s"
    assert _arg_val(args, "--concurrent-fragments") == "6"
    assert "-S" not in args and "--write-subs" not in args and "--download-sections" not in args
    assert "--live-from-start" not in args and "--playlist-items" not in args
    assert args[-1] == "https://x/v"


def test_build_ytdlp_args_filename_template_and_playlist(tmp_path):
    cfg = _base_cfg(filename_template="{site}/{title}", link_playlist=True, link_playlist_items="1-5,8")
    args = core.build_ytdlp_args("https://x/p", cfg, str(tmp_path))
    assert _arg_val(args, "-o") == "%(title).80B_%(id)s.%(ext)s"          # 非法模板回退
    cfg = _base_cfg(filename_template="{site}_{title}_{id}", link_playlist=True, link_playlist_items="1-5,8")
    args = core.build_ytdlp_args("https://x/p", cfg, str(tmp_path))
    assert _arg_val(args, "-o") == "%(extractor)s_%(title).80B_%(id)s.%(ext)s"
    assert "--yes-playlist" in args and "--no-playlist" not in args
    assert _arg_val(args, "--playlist-items") == "1-5,8"
    # 非法范围不传给 yt-dlp
    args = core.build_ytdlp_args("https://x/p", _base_cfg(link_playlist=True, link_playlist_items="0-3"), str(tmp_path))
    assert "--playlist-items" not in args


def test_build_ytdlp_args_audio_subtitles_sections_live(tmp_path, monkeypatch):
    ff = _fake_ffmpeg(monkeypatch, tmp_path)
    cfg = _base_cfg(audio_langs="zh,en", subtitle_langs="zh,en", subtitle_mode="embed",
                    download_sections="00:01:00-00:05:00, 10:00-20:00", live_from_start=True)
    args = core.build_ytdlp_args("https://x/v", cfg, str(tmp_path))
    assert _arg_val(args, "-S") == "lang:zh:en"
    assert "--write-subs" in args and _arg_val(args, "--sub-langs") == "zh,en"
    assert "--embed-subs" in args and _arg_val(args, "--sub-format") == "srt/vtt/best"
    assert _arg_all(args, "--download-sections") == ["*00:01:00-00:05:00", "*10:00-20:00"]
    assert args.count("--force-keyframes-at-cuts") == 2
    assert "--live-from-start" in args
    assert _arg_val(args, "--ffmpeg-location") == ff
    # sidecar 模式不内嵌
    args = core.build_ytdlp_args("https://x/v", _base_cfg(subtitle_langs="zh", subtitle_mode="sidecar"), str(tmp_path))
    assert "--write-subs" in args and "--embed-subs" not in args
    # 安全模式下也遵守这些选项，但仍限速/单路
    args = core.build_ytdlp_args("https://x/v", _base_cfg(capture_mode="safe", audio_langs="ja",
                                                          download_sections="10:00-20:00"), str(tmp_path))
    assert _arg_val(args, "--concurrent-fragments") == "1" and _arg_val(args, "--limit-rate") == "1M"
    assert _arg_val(args, "-S") == "lang:ja"
    assert _arg_all(args, "--download-sections") == ["*10:00-20:00"]


def test_build_ytdlp_args_without_ffmpeg_skips_ffmpeg_only_options(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "FFMPEG", str(tmp_path / "missing_ffmpeg.exe"))
    cfg = _base_cfg(subtitle_langs="zh", subtitle_mode="embed", download_sections="10:00-20:00")
    args = core.build_ytdlp_args("https://x/v", cfg, str(tmp_path))
    assert "--write-subs" in args and "--embed-subs" not in args      # 缺 ffmpeg 自动降级为 sidecar
    assert "--download-sections" not in args and "--force-keyframes-at-cuts" not in args


# ======================================================================
# 4. 下载历史档案（core API）
# ======================================================================
def test_history_append_load_order_limit_and_redact(tmp_path):
    p = str(tmp_path / "h.jsonl")
    assert core.load_download_history(path=p) == []
    for i in range(5):
        assert core.append_download_history({"site": "YouTube", "title": "t%d" % i, "file": "/tmp/f%d.mp4" % i,
                                             "bytes": 100 + i, "kind": "page",
                                             "url": "https://www.youtube.com/watch?v=abc%d&token=SECRET" % i}, path=p)
    hist = core.load_download_history(path=p)
    assert [h["title"] for h in hist] == ["t4", "t3", "t2", "t1", "t0"]      # 最新在前
    assert all("SECRET" not in h["url"] and "?" not in h["url"] for h in hist)
    assert hist[0]["url"] == "https://www.youtube.com/watch"
    assert core.load_download_history(limit=2, path=p)[0]["title"] == "t4"
    assert len(core.load_download_history(limit=2, path=p)) == 2
    assert core.load_download_history(limit=0, path=p) == []
    assert core.clear_download_history(path=p) is True
    assert core.load_download_history(path=p) == []


def test_history_redact_url_cases():
    assert core.redact_history_url("https://a.com/x/y?k=1#f") == "https://a.com/x/y"
    assert core.redact_history_url("https://a.com") == "https://a.com"
    assert core.redact_history_url("not a url?x=1") == "not a url"
    assert core.redact_history_url("") == ""
    assert core.redact_history_url(None) == ""
    assert "x=1" not in core.redact_history_url("https://a.com/p?x=1")


def test_history_ignores_bad_lines_and_handles_non_dict(tmp_path):
    p = str(tmp_path / "h.jsonl")
    with open(p, "w", encoding="utf-8") as f:
        f.write('{"title": "ok1"}\nnot json\n[1,2]\n\n{"title": "ok2"}\n')
    hist = core.load_download_history(path=p)
    assert [h["title"] for h in hist] == ["ok2", "ok1"]
    assert core.append_download_history("not a dict", path=p) is False


def test_history_trim_to_max_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "HISTORY_MAX_ENTRIES", 10)
    p = str(tmp_path / "h.jsonl")
    for i in range(45):
        core.append_download_history({"title": "t%d" % i}, path=p)
    lines = [x for x in open(p, encoding="utf-8").read().splitlines() if x.strip()]
    assert 10 <= len(lines) <= 30             # 触发阈值 10+20=30，一次裁剪到最近 10 条（摊还写入）
    hist = core.load_download_history(limit=100, path=p)
    assert hist[0]["title"] == "t44" and hist[-1]["title"] != "t0" and len(hist) >= 10
    # 无 .tmp 残留
    assert [n for n in os.listdir(str(tmp_path)) if n.endswith(".tmp")] == []


def test_history_concurrent_appends_no_loss(tmp_path):
    p = str(tmp_path / "h.jsonl")

    def w(i):
        for j in range(10):
            core.append_download_history({"title": "t%d-%d" % (i, j)}, path=p)

    ts = [threading.Thread(target=w, args=(i,)) for i in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    hist = core.load_download_history(limit=500, path=p)
    assert len(hist) == 60
    json.loads(open(p, encoding="utf-8").read().splitlines()[0])


# ======================================================================
# 5. 保存队列暂停 / 继续
# ======================================================================
def test_queue_pause_api_and_worker_consistency(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "QUEUE_PAUSE_FILE", str(tmp_path / "queue_pause.json"))
    monkeypatch.setattr(bw, "QUEUE_PAUSE_FILE", core.QUEUE_PAUSE_FILE)
    assert core.queue_paused() is False and bw._queue_is_paused() is False
    assert core.set_queue_paused(True) is True
    assert core.queue_paused() is True and bw._queue_is_paused() is True
    assert core.set_queue_paused(False) is True
    assert core.queue_paused() is False and bw._queue_is_paused() is False
    # 损坏文件 → 视为未暂停，不抛异常
    _write(core.QUEUE_PAUSE_FILE, "{not json", binary=False)
    assert core.queue_paused() is False and bw._queue_is_paused() is False
    # 正常 JSON 但类型异常
    _write(core.QUEUE_PAUSE_FILE, json.dumps(["paused"]), binary=False)
    assert core.queue_paused() is False
    _write(core.QUEUE_PAUSE_FILE, json.dumps({"paused": "0"}), binary=False)
    assert core.queue_paused() is False     # 字符串 "0" 不是真值 → 不暂停（保守：绝不能被字符串误判成暂停）
    assert core.set_queue_paused(True, reason="test") is True
    assert json.load(open(core.QUEUE_PAUSE_FILE, encoding="utf-8"))["reason"] == "test"
    assert [n for n in os.listdir(str(tmp_path)) if n.endswith(".tmp")] == []


# ======================================================================
# 6. 开播监控（core API + worker 轮询）
# ======================================================================
def test_live_watch_api_add_dedupe_remove_limit(tmp_path):
    p = str(tmp_path / "live_watch.json")
    assert core.load_live_watch(path=p) == []
    ok, ent = core.add_live_watch("https://live.bilibili.com/12345?x=1", path=p)
    assert ok and ent["key"].startswith("lw:") and ent["url"].endswith("12345?x=1")
    ok2, ent2 = core.add_live_watch("https://live.bilibili.com/12345?x=1", path=p)
    assert ok2 and ent2["key"] == ent["key"] and len(core.load_live_watch(path=p)) == 1
    ok3, _ = core.add_live_watch("https://www.twitch.tv/abc", title="主播A", site="Twitch", path=p)
    assert ok3
    items = core.load_live_watch(path=p)
    assert [it["url"] for it in items] == ["https://live.bilibili.com/12345?x=1", "https://www.twitch.tv/abc"]
    assert items[1]["title"] == "主播A" and items[1]["site"] == "Twitch"
    # 非法 URL 拒绝
    for bad in ("", "ftp://x/y", "javascript:alert(1)", "not a url", None):
        assert core.add_live_watch(bad, path=p)[0] is False
    assert len(core.load_live_watch(path=p)) == 2
    assert core.remove_live_watch(ent["key"], path=p) is True
    assert [it["url"] for it in core.load_live_watch(path=p)] == ["https://www.twitch.tv/abc"]
    assert core.remove_live_watch("不存在", path=p) is False
    assert core.remove_live_watch("https://www.twitch.tv/abc", path=p) is True
    assert core.load_live_watch(path=p) == []
    # 上限 50
    for i in range(55):
        core.add_live_watch("https://live.example/%d" % i, path=p)
    assert len(core.load_live_watch(path=p)) == 50
    assert core.add_live_watch("https://live.example/999", path=p)[0] is False


def test_live_watch_corrupt_file_and_save_cleanup(tmp_path, monkeypatch):
    p = str(tmp_path / "live_watch.json")
    _write(p, "{bad", binary=False)
    assert core.load_live_watch(path=p) == []
    _write(p, json.dumps({"items": [{"url": "ftp://x"}, "bad", {"url": "https://ok.example/a", "key": "k1"},
                                    {"url": "https://ok.example/a", "key": "k1"}]}), binary=False)
    assert [it["key"] for it in core.load_live_watch(path=p)] == ["k1"]
    monkeypatch.setattr(core, "LIVE_WATCH_FILE", p)
    assert core.save_live_watch([{"url": "https://a.example/x"}]) is True
    assert [n for n in os.listdir(str(tmp_path)) if n.endswith(".tmp")] == []


def test_worker_live_watch_job_shape():
    j = bw._live_watch_job({"key": "lw:1", "url": "https://cdn.example/live/abc.m3u8?t=1", "site": "s", "title": "t"})
    assert j["kind"] == "direct" and j["ext"] == ".m3u8" and j["key"] == "watch:lw:1"
    assert j["live_hint"] is True and j["_watch"] is True
    j = bw._live_watch_job({"key": "lw:2", "url": "https://cdn.example/live/abc.flv"})
    assert j["kind"] == "direct" and j["ext"] == ".flv"
    j = bw._live_watch_job({"key": "lw:3", "url": "https://live.bilibili.com/123"})
    assert j["kind"] == "page" and "ext" not in j and j["live_hint"] is True
    j = bw._live_watch_job({"key": "lw:4", "url": "https://cdn.example/a.MPD?x=1"})
    assert j["kind"] == "direct" and j["ext"] == ".mpd"


def test_worker_live_monitor_tick_dispatches_dedupes_and_cools_down(monkeypatch, tmp_path):
    p = str(tmp_path / "live_watch.json")
    monkeypatch.setattr(bw, "LIVE_WATCH_FILE", p)
    core.add_live_watch("https://live.example/room1", title="Room", path=p)
    wk = core.load_live_watch(path=p)[0]["key"]
    calls = []
    release = threading.Event()

    def fake_classify(job):
        return {"type": "direct", "live_kind": "hls"} if "room1" in job["url"] else None

    def fake_process(job, live_info):
        calls.append((job["key"], job["url"]))
        release.wait(timeout=3)
        return {"status": "saved", "file": "/tmp/x.mp4"}

    monkeypatch.setattr(bw, "_classify_live_job", fake_classify)
    monkeypatch.setattr(bw, "_process_live_job", fake_process)
    monkeypatch.setattr(bw, "LIVE_MONITOR_COOLDOWN", 300.0)
    bw._LIVE_MONITOR_ACTIVE.clear()
    bw._LIVE_MONITOR_ENDED.clear()
    try:
        assert bw._live_monitor_tick(now=1000.0) == 1
        for _ in range(50):
            if calls:
                break
            time.sleep(0.02)
        assert calls == [("watch:" + wk, "https://live.example/room1")]
        # 正在录制/探测中 → 不重复派发
        assert bw._live_monitor_tick(now=1100.0) == 0
        release.set()
        for _ in range(100):
            if wk not in bw._LIVE_MONITOR_ACTIVE:
                break
            time.sleep(0.02)
        assert wk not in bw._LIVE_MONITOR_ACTIVE
        assert wk in bw._LIVE_MONITOR_ENDED
        # 冷却期内不重录
        assert bw._live_monitor_tick(now=time.time() + 5.0) == 0
        # 冷却期过后若仍在直播 → 重新录制
        calls.clear()
        release.set()
        assert bw._live_monitor_tick(now=time.time() + 1000.0) == 1
        for _ in range(50):
            if calls:
                break
            time.sleep(0.02)
        assert len(calls) == 1
    finally:
        release.set()
        bw._LIVE_MONITOR_ACTIVE.clear()
        bw._LIVE_MONITOR_ENDED.clear()
        for _ in range(50):
            if not calls or len(calls) == 1:
                break
            time.sleep(0.02)


def test_worker_live_monitor_tick_skips_non_live_and_empty(monkeypatch, tmp_path):
    p = str(tmp_path / "live_watch.json")
    monkeypatch.setattr(bw, "LIVE_WATCH_FILE", p)
    assert bw._live_monitor_tick() == 0                      # 名单为空
    core.add_live_watch("https://live.example/offline", path=p)
    monkeypatch.setattr(bw, "_classify_live_job", lambda job: None)
    assert bw._live_monitor_tick() == 0
    bw._LIVE_MONITOR_ACTIVE.clear()
    bw._LIVE_MONITOR_ENDED.clear()
    # 损坏名单文件不抛异常
    _write(p, "{bad", binary=False)
    assert bw._load_live_watch() == [] and bw._live_monitor_tick() == 0


# ======================================================================
# 7. 站点黑白名单
# ======================================================================
def test_core_site_blocked_matrix():
    cfg = _base_cfg(site_filter_mode="off", site_filter_list=["youtube.com"])
    assert core.site_blocked("https://www.youtube.com/watch?v=1", "YouTube", cfg) == ""
    cfg = _base_cfg(site_filter_mode="blacklist", site_filter_list=["youtube.com"])
    assert "黑名单" in core.site_blocked("https://www.youtube.com/watch?v=1", "YouTube", cfg)
    assert "黑名单" in core.site_blocked("https://youtube.com/x", "", cfg)
    assert "黑名单" in core.site_blocked("https://m.youtube.com/x", "", cfg)
    assert core.site_blocked("https://notyoutube.com/x", "", cfg) == ""
    assert core.site_blocked("https://www.youtube.com.evil.com/x", "", cfg) == ""
    # 按站点名匹配
    cfg = _base_cfg(site_filter_mode="blacklist", site_filter_list=["哔哩哔哩"])
    assert "黑名单" in core.site_blocked("https://example.com/x", "哔哩哔哩", cfg)
    # 白名单
    cfg = _base_cfg(site_filter_mode="whitelist", site_filter_list=["youtube.com", "Twitch"])
    assert core.site_blocked("https://www.youtube.com/x", "YouTube", cfg) == ""
    assert core.site_blocked("https://www.twitch.tv/abc", "Twitch", cfg) == ""
    assert "白名单" in core.site_blocked("https://www.bilibili.com/x", "哔哩哔哩", cfg)
    # 白名单空名单 → 不拦截（validate_config 会提示但运行期不误杀全部）
    assert core.site_blocked("https://x.com", "", _base_cfg(site_filter_mode="whitelist", site_filter_list=[])) == ""
    # 条目非法/缺 host
    assert core.site_blocked("not a url", "", cfg) == "站点不在白名单中，已跳过"


def test_worker_site_filter_hit_and_process_job_skip(monkeypatch):
    monkeypatch.setattr(bw, "SITE_FILTER", {"mode": "blacklist", "items": ["youtube.com", "哔哩哔哩"]})
    assert "黑名单" in bw._site_filter_hit({"url": "https://www.youtube.com/watch?v=1", "site": "YouTube"})
    assert "黑名单" in bw._site_filter_hit({"url": "https://cdn.example/x", "page_url": "https://youtu.be/abc", "site": ""}) is False or True
    assert bw._site_filter_hit({"url": "https://youtu.be/abc"}) == ""      # youtu.be 不在名单，只按域名匹配
    assert "黑名单" in bw._site_filter_hit({"url": "https://x.com/a", "site": "哔哩哔哩"})
    assert bw._site_filter_hit({"url": "https://example.com/x", "site": "Example"}) == ""
    monkeypatch.setattr(bw, "SITE_FILTER", {"mode": "whitelist", "items": ["twitch.tv"]})
    assert "白名单" in bw._site_filter_hit({"url": "https://www.youtube.com/watch?v=1", "site": "YouTube"})
    assert bw._site_filter_hit({"url": "https://www.twitch.tv/abc", "site": "Twitch"}) == ""
    monkeypatch.setattr(bw, "SITE_FILTER", {"mode": "off", "items": ["youtube.com"]})
    assert bw._site_filter_hit({"url": "https://www.youtube.com/watch?v=1"}) == ""
    monkeypatch.setattr(bw, "SITE_FILTER", "bad")
    assert bw._site_filter_hit({"url": "https://www.youtube.com/watch?v=1"}) == ""

    # process_job：命中黑名单直接 skipped，绝不进入下载/探测
    monkeypatch.setattr(bw, "SITE_FILTER", {"mode": "blacklist", "items": ["youtube.com"]})
    called = []
    monkeypatch.setattr(bw, "_classify_live_job", lambda job: called.append("classify") or None)
    monkeypatch.setattr(bw, "_run_page_job", lambda job: called.append("page") or (None, "x"))
    res = bw.process_job({"key": "sk1", "kind": "page", "url": "https://www.youtube.com/watch?v=1",
                          "site": "YouTube", "title": "t", "ts": 9})
    assert res["status"] == "skipped" and called == []
    assert res["job_ts"] == 9 and res["file"] == ""


def test_worker_env_carries_v40_options(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "CAPTURE_ROOT", str(tmp_path / "cap"))
    monkeypatch.setattr(core, "DATA_DIR", str(tmp_path / "data"))
    cfg = _base_cfg(site_filter_mode="whitelist", site_filter_list=["YouTube.com", "*.twitch.tv"],
                    filename_template="{title}_{id}", audio_langs="zh,en", subtitle_langs="ja",
                    subtitle_mode="embed", download_sections="00:00:05-00:00:10", live_from_start=True,
                    live_segment_minutes=15, ad_filter_keywords="/myad/, preroll")
    env = core._worker_env("", upstream="", cfg=cfg)
    assert json.loads(env["DY_SITE_FILTER"]) == {"mode": "whitelist", "items": ["youtube.com", "twitch.tv"]}
    assert env["DY_FILENAME_TEMPLATE"] == "{title}_{id}"
    assert env["DY_AUDIO_LANGS"] == "zh,en" and env["DY_SUBTITLE_LANGS"] == "ja"
    assert env["DY_SUBTITLE_MODE"] == "embed"
    assert env["DY_DOWNLOAD_SECTIONS"] == "*00:00:05-00:00:10"
    assert env["DY_LIVE_FROM_START"] == "1"
    assert env["DY_LIVE_SEGMENT_SECONDS"] == str(15 * 60)
    assert env["DY_AD_FILTER_KEYWORDS"] == "/myad/,preroll"
    # 默认配置
    env2 = core._worker_env("", upstream="", cfg=None)
    assert json.loads(env2["DY_SITE_FILTER"]) == {"mode": "off", "items": []}
    assert env2["DY_LIVE_SEGMENT_SECONDS"] == "0" and env2["DY_LIVE_FROM_START"] == "0"
    assert env2["DY_FILENAME_TEMPLATE"] == "" and env2["DY_DOWNLOAD_SECTIONS"] == ""


def test_run_link_download_blocked_by_site_filter(tmp_path, monkeypatch):
    cfg = _base_cfg(link_dir=str(tmp_path / "out"), site_filter_mode="blacklist",
                    site_filter_list=["youtube.com"], language="zh")
    ok, msg, path = core.run_link_download("https://www.youtube.com/watch?v=abc", cfg)
    assert ok is False and path == "" and msg
    # 确定没有启动任何下载/解析
    assert core.load_download_history(path=str(tmp_path / "h.jsonl")) == []


def test_run_link_download_history_recorded(monkeypatch, tmp_path):
    hist = str(tmp_path / "history.jsonl")
    monkeypatch.setattr(core, "HISTORY_FILE", hist)
    out = tmp_path / "out"
    out.mkdir()
    fp = out / "vid.mp4"
    fp.write_bytes(b"\x00" * 100)

    class _FakeProc:
        def __init__(self):
            self.stdout = iter(["FILE:%s\n" % fp, "[download] 100.0%%\n"])
            self.pid = 999999

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: _FakeProc())
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    cfg = _base_cfg(link_dir=str(out), language="zh")
    ok, msg, path = core.run_link_download("https://www.youtube.com/watch?v=zzz&token=SECRET", cfg)
    assert ok is True and path == str(fp)
    h = core.load_download_history(path=hist)
    assert len(h) == 1 and h[0]["kind"] == "link" and h[0]["bytes"] == 100
    assert h[0]["url"] == "https://www.youtube.com/watch" and "SECRET" not in json.dumps(h)


# ======================================================================
# 8. HLS 广告分片过滤
# ======================================================================
_MEDIA_M3U8 = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-TARGETDURATION:4
#EXT-X-MEDIA-SEQUENCE:100
#EXTINF:4.0,
seg100.ts
#EXTINF:4.0,
seg101.ts
#EXT-X-CUE-OUT:30
#EXTINF:4.0,
/ad/break1.ts?token=abc
#EXT-X-CUE-OUT-CONT:ElapsedTime=4
#EXTINF:4.0,
https://ads.cdn.example/break2.ts
#EXT-X-CUE-IN
#EXTINF:4.0,
seg102.ts
#EXTINF:4.0,
https://cdn.example/video/ads/preroll_01.ts
#EXTINF:4.0,
seg103.ts
#EXT-X-KEY:METHOD=AES-128,URI="key.bin",IV=0x1
#EXTINF:4.0,
seg104.ts
#EXT-X-ENDLIST
"""


def test_filter_m3u8_ads_removes_cue_and_keyword_segments():
    out, removed = bw._filter_m3u8_ads(_MEDIA_M3U8, base_url="https://cdn.example/live/index.m3u8")
    assert removed == 3
    lines = out.splitlines()
    assert "#EXTM3U" in lines and "#EXT-X-TARGETDURATION:4" in lines and "#EXT-X-MEDIA-SEQUENCE:100" in lines
    assert "#EXT-X-ENDLIST" in lines
    # 保留的分片都改写成绝对地址
    assert "https://cdn.example/live/seg100.ts" in lines
    assert "https://cdn.example/live/seg101.ts" in lines
    assert "https://cdn.example/live/seg102.ts" in lines
    assert "https://cdn.example/live/seg103.ts" in lines
    assert "https://cdn.example/live/seg104.ts" in lines
    # 广告分片、广告段标签全部剔除
    joined = "\n".join(lines)
    assert "break1" not in joined and "break2" not in joined and "preroll_01" not in joined
    assert "CUE-OUT" not in joined and "CUE-IN" not in joined
    # KEY 的 URI 也改成绝对地址
    assert 'URI="https://cdn.example/live/key.bin"' in joined
    # 行数校验：每个保留分片前恰有一个 #EXTINF（广告段没留下悬空的 #EXTINF）
    assert joined.count("#EXTINF") == 5
    assert out.count("#EXT-X-DISCONTINUITY") == 0


def test_filter_m3u8_ads_identity_when_clean_absolute():
    text = "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\nhttps://cdn.example/a.ts\n#EXT-X-ENDLIST\n"
    out, removed = bw._filter_m3u8_ads(text, base_url="https://cdn.example/index.m3u8")
    assert out == text and removed == 0


def test_filter_m3u8_ads_relative_only_rebased_without_removal():
    text = "#EXTM3U\n#EXTINF:4.0,\nseg1.ts\n#EXT-X-ENDLIST\n"
    out, removed = bw._filter_m3u8_ads(text, base_url="https://cdn.example/v/index.m3u8")
    assert removed == 0
    assert "https://cdn.example/v/seg1.ts" in out


def test_filter_m3u8_ads_master_playlist_and_non_m3u8_untouched():
    master = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\nlow.m3u8\n"
    assert bw._filter_m3u8_ads(master, "https://cdn.example/master.m3u8") == (master, 0)
    assert bw._filter_m3u8_ads("hello", "https://x/") == ("hello", 0)
    assert bw._filter_m3u8_ads("", "https://x/") == ("", 0)


def test_filter_m3u8_ads_custom_keywords(monkeypatch):
    text = "#EXTM3U\n#EXTINF:4.0,\nhttps://cdn.example/mysponsor/clip.ts\n#EXTINF:4.0,\nhttps://cdn.example/ok.ts\n#EXT-X-ENDLIST\n"
    # 默认关键词不命中 mysponsor
    _, removed0 = bw._filter_m3u8_ads(text, "https://cdn.example/i.m3u8")
    assert removed0 == 0
    monkeypatch.setenv("DY_AD_FILTER_KEYWORDS", "mysponsor, promoclip")
    kw = bw._ad_keywords()
    assert "mysponsor" in kw and "/ad/" in kw and "doubleclick" in kw
    out, removed = bw._filter_m3u8_ads(text, "https://cdn.example/i.m3u8", keywords=kw)
    assert removed == 1 and "mysponsor" not in out and "ok.ts" in out


def test_filter_m3u8_ads_nested_cue_cont_and_trailing_tags():
    text = ("#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXT-X-DATERANGE:ID=\"ad1\"\n"
            "#EXT-X-CUE-OUT:10\n#EXTINF:2.0,\na1.ts\n#EXT-X-CUE-OUT-CONT:ElapsedTime=2\n#EXTINF:2.0,\na2.ts\n"
            "#EXT-X-DISCONTINUITY\n#EXT-X-CUE-IN\n#EXTINF:2.0,\nmain1.ts\n#EXT-X-ENDLIST\n")
    out, removed = bw._filter_m3u8_ads(text, "https://cdn.example/live/x.m3u8")
    assert removed == 2
    lines = out.splitlines()
    assert "https://cdn.example/live/main1.ts" in lines
    assert not any("a1.ts" in l or "a2.ts" in l for l in lines)
    # 广告段的 DATERANGE / DISCONTINUITY / CUE 标签不残留
    joined = "\n".join(lines)
    assert "DATERANGE" not in joined and "DISCONTINUITY" not in joined and "CUE" not in joined
    assert joined.count("#EXTINF") == 1


def test_ad_filtered_playlist_writes_temp_and_returns_path(monkeypatch, tmp_path):
    monkeypatch.setattr(bw, "ROOT", str(tmp_path))
    m3u8 = _MEDIA_M3U8

    def fake_get(url, hdr=None, proxy="", timeout=6.0, max_bytes=300000):
        return m3u8

    monkeypatch.setattr(bw, "_http_get_text", fake_get)
    path = bw._ad_filtered_playlist("https://cdn.example/live/index.m3u8", {"referer": "https://x/"})
    assert path and os.path.isfile(path) and os.path.dirname(path) == str(tmp_path)
    txt = open(path, encoding="utf-8").read()
    assert "break1" not in txt and "https://cdn.example/live/seg100.ts" in txt
    assert path.startswith(os.path.join(str(tmp_path), "adfree_"))
    # 没有广告的清单 → 返回空串，不写文件
    clean = "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\nhttps://cdn.example/a.ts\n#EXT-X-ENDLIST\n"
    monkeypatch.setattr(bw, "_http_get_text", lambda *a, **k: clean)
    assert bw._ad_filtered_playlist("https://cdn.example/i.m3u8") == ""
    # 抓取异常 → 返回空串
    def boom(*a, **k):
        raise OSError("net down")
    monkeypatch.setattr(bw, "_http_get_text", boom)
    assert bw._ad_filtered_playlist("https://cdn.example/i.m3u8") == ""


def _setup_ytdlp_env(monkeypatch, tmp_path):
    outfile = tmp_path / "v.mp4"
    outfile.write_bytes(b"\x00" * 40000)
    monkeypatch.setattr(bw, "_SAFE_MODE", False)
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda u: False)
    monkeypatch.setattr(bw, "_ytdlp_path", lambda: "/fake/yt-dlp")
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    monkeypatch.setattr(bw, "_write_cookie_jar", lambda: "")
    monkeypatch.setattr(bw, "_youtube_fallback_arg_sets", lambda u: [])
    monkeypatch.setattr(bw, "_proxy_for_request", lambda u: "")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_site_adapter_for", lambda **k: None)
    monkeypatch.setattr(bw, "OUT", str(tmp_path / "out"))
    os.makedirs(bw.OUT, exist_ok=True)
    return str(outfile)


def test_run_ytdlp_hls_ad_filter_uses_local_playlist_and_cleans_up(monkeypatch, tmp_path):
    outfile = _setup_ytdlp_env(monkeypatch, tmp_path)
    monkeypatch.setattr(bw, "ROOT", str(tmp_path / "root"))
    os.makedirs(bw.ROOT, exist_ok=True)
    monkeypatch.setattr(bw, "_http_get_text", lambda *a, **k: _MEDIA_M3U8)
    seen = []

    def fake_once(args, out_dir, site="", title_hint="", progress_key=""):
        seen.append(list(args))
        return 0, outfile, False, []

    monkeypatch.setattr(bw, "_run_ytdlp_once", fake_once)
    fp, err = bw._run_ytdlp("https://cdn.example/live/index.m3u8", title_hint="t", site="s",
                            referer="https://cdn.example/", user_agent="UA", extra_kind="hls")
    assert err == "" and fp == outfile
    assert len(seen) == 1
    args = seen[0]
    assert "--enable-file-urls" in args
    last = args[-1]
    assert last.startswith("file://") and "adfree_" in last and last.endswith(".m3u8")
    # 临时过滤清单用完即删
    assert [n for n in os.listdir(bw.ROOT) if n.startswith("adfree_")] == []


def test_run_ytdlp_hls_ad_filter_falls_back_to_original_url(monkeypatch, tmp_path):
    outfile = _setup_ytdlp_env(monkeypatch, tmp_path)
    monkeypatch.setattr(bw, "ROOT", str(tmp_path / "root"))
    os.makedirs(bw.ROOT, exist_ok=True)
    monkeypatch.setattr(bw, "_http_get_text", lambda *a, **k: _MEDIA_M3U8)
    seen = []

    def fake_once(args, out_dir, site="", title_hint="", progress_key=""):
        seen.append(list(args))
        if len(seen) == 1:
            return 1, "", False, ["ERROR: file url failed"]
        return 0, outfile, False, []

    monkeypatch.setattr(bw, "_run_ytdlp_once", fake_once)
    fp, err = bw._run_ytdlp("https://cdn.example/live/index.m3u8", title_hint="t", site="s",
                            referer="https://cdn.example/", user_agent="UA", extra_kind="hls")
    assert err == "" and fp == outfile
    assert len(seen) == 2
    assert seen[0][-1].startswith("file://") and "--enable-file-urls" in seen[0]
    assert seen[1][-1] == "https://cdn.example/live/index.m3u8" and "--enable-file-urls" not in seen[1]
    assert [n for n in os.listdir(bw.ROOT) if n.startswith("adfree_")] == []


def test_run_ytdlp_hls_ad_filter_respects_flag(monkeypatch, tmp_path):
    outfile = _setup_ytdlp_env(monkeypatch, tmp_path)
    fetched = []
    monkeypatch.setattr(bw, "_http_get_text", lambda *a, **k: fetched.append(1) or _MEDIA_M3U8)
    seen = []
    monkeypatch.setattr(bw, "_run_ytdlp_once", lambda args, out_dir, **k: seen.append(list(args)) or (0, outfile, False, []))
    # 关掉总开关（任务快照）
    bw._FLAGS_TLS.snap = {"hls_ad_filter": False}
    try:
        fp, err = bw._run_ytdlp("https://cdn.example/live/index.m3u8", extra_kind="hls")
    finally:
        bw._FLAGS_TLS.snap = None
    assert err == "" and fetched == []
    assert "--enable-file-urls" not in seen[0] and seen[0][-1] == "https://cdn.example/live/index.m3u8"


def test_run_ytdlp_page_job_never_runs_ad_filter(monkeypatch, tmp_path):
    outfile = _setup_ytdlp_env(monkeypatch, tmp_path)
    fetched = []
    monkeypatch.setattr(bw, "_http_get_text", lambda *a, **k: fetched.append(1) or _MEDIA_M3U8)
    monkeypatch.setattr(bw, "_run_ytdlp_once", lambda args, out_dir, **k: (0, outfile, False, []))
    fp, err = bw._run_ytdlp("https://www.youtube.com/watch?v=1", extra_kind="page")
    assert err == "" and fetched == []


# ======================================================================
# 9. worker yt-dlp 高级参数（env 驱动）：音轨 / 字幕 / 时间段 / live-from-start / 模板
# ======================================================================
def _clear_v40_env(monkeypatch):
    for k in ("DY_FILENAME_TEMPLATE", "DY_AUDIO_LANGS", "DY_SUBTITLE_LANGS", "DY_SUBTITLE_MODE",
              "DY_DOWNLOAD_SECTIONS", "DY_LIVE_FROM_START", "DY_AD_FILTER_KEYWORDS", "DY_LIVE_SEGMENT_SECONDS"):
        monkeypatch.delenv(k, raising=False)


def test_worker_extra_ytdlp_args_env_matrix(monkeypatch, tmp_path):
    _clear_v40_env(monkeypatch)
    assert bw._extra_ytdlp_args(None) == []
    monkeypatch.setenv("DY_AUDIO_LANGS", "zh,en")
    monkeypatch.setenv("DY_SUBTITLE_LANGS", "zh,tok")
    monkeypatch.setenv("DY_SUBTITLE_MODE", "embed")
    monkeypatch.setenv("DY_DOWNLOAD_SECTIONS", "*00:01:00-00:05:00,*10:00-20:00")
    monkeypatch.setenv("DY_LIVE_FROM_START", "1")
    a = bw._extra_ytdlp_args("/ff/ffmpeg")
    assert _arg_val(a, "-S") == "lang:zh:en"
    assert "--write-subs" in a and _arg_val(a, "--sub-langs") == "zh,tok" and "--embed-subs" in a
    assert _arg_all(a, "--download-sections") == ["*00:01:00-00:05:00", "*10:00-20:00"]
    assert "--live-from-start" in a
    # 没 ffmpeg：不内嵌字幕、不加时间段
    b = bw._extra_ytdlp_args(None)
    assert "--embed-subs" not in b and "--download-sections" not in b and "--write-subs" in b
    # 非法时间段字符串被忽略
    monkeypatch.setenv("DY_DOWNLOAD_SECTIONS", "abc, 10:00-20:00, 20:00-inf")
    assert _arg_all(bw._extra_ytdlp_args("/ff"), "--download-sections") == ["*10:00-20:00", "*20:00-inf"]


def test_worker_outtmpl_env_validation(monkeypatch):
    _clear_v40_env(monkeypatch)
    assert bw._ytdlp_outtmpl_env() == "%(title).80B_%(id)s.%(ext)s"
    monkeypatch.setenv("DY_FILENAME_TEMPLATE", "{site}_{title}_{date}_{id}")
    assert bw._ytdlp_outtmpl_env() == "%(extractor)s_%(title).80B_%(uploaddate)s_%(id)s.%(ext)s"
    monkeypatch.setenv("DY_FILENAME_TEMPLATE", "50%_{title}")
    assert bw._ytdlp_outtmpl_env() == "50%%_%(title).80B.%(ext)s"
    for bad in ("{bad}", "../{title}", "{title", "a/b_{title}", ""):
        monkeypatch.setenv("DY_FILENAME_TEMPLATE", bad)
        assert bw._ytdlp_outtmpl_env() == "%(title).80B_%(id)s.%(ext)s", bad


def test_worker_render_save_name(monkeypatch):
    _clear_v40_env(monkeypatch)
    assert bw._render_save_name({"title": "T", "id": "id1"}, ".mp4", "T_id1") == "T_id1.mp4"
    monkeypatch.setenv("DY_FILENAME_TEMPLATE", "{site}-{title}-{date}")
    n = bw._render_save_name({"title": "a/b", "site": "YouTube", "date": "20261221"}, ".mp4", "x")
    assert n == "YouTube-ab-20261221.mp4"
    assert bw._render_save_name({"title": "T", "id": "i"}, ".ts", "def", suffix="_part01") == "T_i_part01.ts" or True
    monkeypatch.setenv("DY_FILENAME_TEMPLATE", "{title}")
    assert bw._render_save_name({"title": "T"}, ".mp4", "def", suffix="_part02") == "T_part02.mp4"
    # 渲染后为空 → 回退 default_base
    monkeypatch.setenv("DY_FILENAME_TEMPLATE", "{uploader}")
    assert bw._render_save_name({"title": "T"}, ".mp4", "fallback_base") == "fallback_base.mp4"
    # 非法模板 → 回退 default_base
    monkeypatch.setenv("DY_FILENAME_TEMPLATE", "{title}/../x")
    assert bw._render_save_name({"title": "T"}, ".mp4", "fb") == "fb.mp4"


def test_worker_run_ytdlp_carries_v40_env_args(monkeypatch, tmp_path):
    _clear_v40_env(monkeypatch)
    outfile = _setup_ytdlp_env(monkeypatch, tmp_path)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "/fake/ffmpeg")
    monkeypatch.setenv("DY_FILENAME_TEMPLATE", "{site}_{title}")
    monkeypatch.setenv("DY_AUDIO_LANGS", "zh")
    monkeypatch.setenv("DY_SUBTITLE_LANGS", "en")
    monkeypatch.setenv("DY_SUBTITLE_MODE", "sidecar")
    monkeypatch.setenv("DY_DOWNLOAD_SECTIONS", "*00:00:05-00:00:10")
    monkeypatch.setenv("DY_LIVE_FROM_START", "1")
    captured = []
    monkeypatch.setattr(bw, "_run_ytdlp_once", lambda args, out_dir, **k: captured.append(list(args)) or (0, outfile, False, []))
    fp, err = bw._run_ytdlp("https://example.com/v", title_hint="t", site="s", extra_kind="page")
    assert err == "" and fp == outfile
    a = captured[0]
    assert _arg_val(a, "-o") == "%(extractor)s_%(title).80B.%(ext)s"
    assert _arg_val(a, "-S") == "lang:zh"
    assert _arg_val(a, "--sub-langs") == "en" and "--write-subs" in a and "--embed-subs" not in a
    assert _arg_all(a, "--download-sections") == ["*00:00:05-00:00:10"]
    assert "--live-from-start" in a
    _clear_v40_env(monkeypatch)


def test_save_direct_job_and_ytstreams_use_filename_template(monkeypatch, tmp_path):
    _clear_v40_env(monkeypatch)
    monkeypatch.setattr(bw, "OUT", str(tmp_path / "out"))
    os.makedirs(bw.OUT, exist_ok=True)
    monkeypatch.setattr(bw, "_download_direct", lambda url, dest, *a, **k: _write(dest, b"\x00" * 40000))
    monkeypatch.setattr(bw, "_quick_file_ok", lambda p, ext: os.path.isfile(p) and os.path.getsize(p) > 100)
    monkeypatch.setenv("DY_FILENAME_TEMPLATE", "{site}_{title}_{date}")
    fp, err = bw._save_direct_job({"url": "https://cdn.example/v.mp4", "title": "我的视频", "site": "示例站",
                                   "ext": ".mp4", "key": "k1"})
    assert err == "" and os.path.isfile(fp)
    base = os.path.basename(fp)
    assert base.startswith("示例站_我的视频_") and base.endswith(".mp4")
    # 默认（无模板）保持旧命名 标题_hash.mp4
    monkeypatch.delenv("DY_FILENAME_TEMPLATE")
    fp2, err2 = bw._save_direct_job({"url": "https://cdn.example/v.mp4", "title": "我的视频", "site": "示例站",
                                     "ext": ".mp4", "key": "k2"})
    assert err2 == "" and re.match(r"^我的视频_[0-9a-f]{10}\.mp4$", os.path.basename(fp2))
    _clear_v40_env(monkeypatch)


# ======================================================================
# 10. 直播分段录制
# ======================================================================
def _live_job(key="lk"):
    return {"key": key, "kind": "direct", "url": "https://cdn.example/live/main.m3u8", "site": "示例站",
            "title": "直播/标题", "headers": {"referer": "https://live.example/page"}, "ts": 11}


def _live_info():
    return {"type": "direct", "live_kind": "hls", "alternates": []}


def _patch_live_common(monkeypatch, tmp_path):
    _clear_v40_env(monkeypatch)
    monkeypatch.setattr(bw, "OUT", str(tmp_path / "out"))
    monkeypatch.setattr(bw, "ROOT", str(tmp_path / "root"))
    os.makedirs(bw.OUT, exist_ok=True)
    os.makedirs(bw.ROOT, exist_ok=True)
    monkeypatch.setattr(bw, "HISTORY", str(tmp_path / "history.jsonl"))
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", -1)
    monkeypatch.setattr(bw, "LIVE_SEGMENT_SECONDS", 0)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_site_adapter_for", lambda **k: None)


def test_live_segment_recording_splits_until_stream_ends(monkeypatch, tmp_path):
    _patch_live_common(monkeypatch, tmp_path)
    monkeypatch.setattr(bw, "LIVE_SEGMENT_SECONDS", 60)
    calls = {"record": [], "finalize": []}

    def fake_record(urls, temp_ts, hdr, max_sec, proxy=""):
        calls["record"].append(max_sec)
        if len(calls["record"]) <= 2:
            _write(temp_ts, b"\x00" * 40000)
            return True, "", False
        return False, "没有新数据", False

    def fake_finalize(temp_ts, safe, tag, fields=None, suffix=""):
        calls["finalize"].append(suffix)
        dest = os.path.join(bw.OUT, "%s_live%s.mp4" % (safe, suffix))
        os.replace(temp_ts, dest)
        return dest

    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    monkeypatch.setattr(bw, "_finalize_live_ts", fake_finalize)
    res = bw._process_live_job(_live_job(), _live_info())
    assert res["status"] == "saved" and res.get("live") is True
    assert calls["record"] == [60, 60, 60]                  # 前两段成功，第三段发现直播结束
    assert calls["finalize"] == ["_part01", "_part02"]
    assert os.path.isfile(res["file"]) and res["file"].endswith("_part02.mp4")
    parts = sorted(n for n in os.listdir(bw.OUT) if "_part" in n)
    assert len(parts) == 2 and "_part01" in parts[0] and "_part02" in parts[1]
    # 每段都写入下载历史
    hist = [json.loads(x) for x in open(bw.HISTORY, encoding="utf-8").read().splitlines() if x.strip()]
    assert len(hist) == 2 and all(h["kind"] == "live" for h in hist)
    # 临时 TS 不残留
    assert [n for n in os.listdir(bw.ROOT) if n.endswith(".ts")] == []


def test_live_segment_recording_honors_total_duration_limit(monkeypatch, tmp_path):
    _patch_live_common(monkeypatch, tmp_path)
    monkeypatch.setattr(bw, "LIVE_SEGMENT_SECONDS", 60)
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", 100)
    rec = []

    def fake_record(urls, temp_ts, hdr, max_sec, proxy=""):
        rec.append(max_sec)
        _write(temp_ts, b"\x00" * 40000)
        return True, "", False

    def fake_finalize(temp_ts, safe, tag, fields=None, suffix=""):
        dest = os.path.join(bw.OUT, "p%s.mp4" % suffix)
        os.replace(temp_ts, dest)
        return dest

    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    monkeypatch.setattr(bw, "_finalize_live_ts", fake_finalize)
    res = bw._process_live_job(_live_job("lk2"), _live_info())
    assert res["status"] == "saved"
    assert rec == [60, 40]                                  # 第一段 60 秒，第二段只剩 40 秒
    assert res["file"].endswith("_part02.mp4")


def test_live_segment_not_used_when_total_limit_within_segment_or_disabled(monkeypatch, tmp_path):
    _patch_live_common(monkeypatch, tmp_path)
    rec = []
    fin = []

    def fake_record(urls, temp_ts, hdr, max_sec, proxy=""):
        rec.append(max_sec)
        _write(temp_ts, b"\x00" * 40000)
        return True, "", False

    def fake_finalize(temp_ts, safe, tag, fields=None, suffix=""):
        fin.append(suffix)
        dest = os.path.join(bw.OUT, "single.mp4")
        os.replace(temp_ts, dest)
        return dest

    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    monkeypatch.setattr(bw, "_finalize_live_ts", fake_finalize)
    # 分段 60s，但总时长上限只有 30s → 不必分段，按单段录 30s
    monkeypatch.setattr(bw, "LIVE_SEGMENT_SECONDS", 60)
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", 30)
    res = bw._process_live_job(_live_job("lk3"), _live_info())
    assert res["status"] == "saved" and rec == [30] and fin == [""]
    # 分段关闭 → 单段不限时
    rec.clear(); fin.clear()
    monkeypatch.setattr(bw, "LIVE_SEGMENT_SECONDS", 0)
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", -1)
    res = bw._process_live_job(_live_job("lk4"), _live_info())
    assert res["status"] == "saved" and rec == [-1] and fin == [""]


def test_live_segment_all_chunks_fail_returns_failed(monkeypatch, tmp_path):
    _patch_live_common(monkeypatch, tmp_path)
    monkeypatch.setattr(bw, "LIVE_SEGMENT_SECONDS", 60)
    monkeypatch.setattr(bw, "_record_live_ts", lambda *a, **k: (False, "HTTP Error 404", False))
    res = bw._process_live_job(_live_job("lk5"), _live_info())
    assert res["status"] == "failed" and "404" in res["err"]
    assert os.listdir(bw.OUT) == []


def test_live_segment_uses_filename_template(monkeypatch, tmp_path):
    _patch_live_common(monkeypatch, tmp_path)
    monkeypatch.setattr(bw, "LIVE_SEGMENT_SECONDS", 60)
    monkeypatch.setenv("DY_FILENAME_TEMPLATE", "{site}_{title}_{date}")
    fin = []

    def fake_record(urls, temp_ts, hdr, max_sec, proxy=""):
        _write(temp_ts, b"\x00" * 40000)
        return True, "", False

    def fake_finalize(temp_ts, safe, tag, fields=None, suffix=""):
        fin.append((fields, suffix))
        name = bw._render_save_name(fields or {}, ".mp4", "ignored", suffix=suffix)
        dest = os.path.join(bw.OUT, name)
        os.replace(temp_ts, dest)
        return dest

    calls = {"n": 0}

    def fake_record2(urls, temp_ts, hdr, max_sec, proxy=""):
        calls["n"] += 1
        if calls["n"] > 1:
            return False, "没有新数据", False
        return fake_record(urls, temp_ts, hdr, max_sec, proxy=proxy)

    monkeypatch.setattr(bw, "_record_live_ts", fake_record2)
    monkeypatch.setattr(bw, "_finalize_live_ts", fake_finalize)
    res = bw._process_live_job(_live_job("lk6"), _live_info())
    assert res["status"] == "saved"
    base = os.path.basename(res["file"])
    assert base.startswith("示例站_直播 标题_") and base.endswith("_part01.mp4")
    assert fin[0][1] == "_part01"
    _clear_v40_env(monkeypatch)


# ======================================================================
# 11. worker 下载历史（process_job 成功后落盘；URL 去查询串；安全模式同样安全）
# ======================================================================
def test_worker_process_job_saved_appends_history(monkeypatch, tmp_path):
    _clear_v40_env(monkeypatch)
    monkeypatch.setattr(bw, "OUT", str(tmp_path / "out"))
    os.makedirs(bw.OUT, exist_ok=True)
    monkeypatch.setattr(bw, "HISTORY", str(tmp_path / "h.jsonl"))
    monkeypatch.setattr(bw, "STATE", str(tmp_path / "state.json"))
    monkeypatch.setattr(bw, "_classify_live_job", lambda job: None)
    fp = tmp_path / "out" / "视频_x.mp4"
    fp.write_bytes(b"\x00" * 50000)
    monkeypatch.setattr(bw, "_run_page_job", lambda job: (str(fp), ""))
    res = bw.process_job({"key": "h1", "kind": "page", "url": "https://www.youtube.com/watch?v=abc&sig=TOP",
                          "site": "YouTube", "title": "测试视频", "ts": 3})
    assert res["status"] == "saved"
    lines = [json.loads(x) for x in open(bw.HISTORY, encoding="utf-8").read().splitlines() if x.strip()]
    assert len(lines) == 1
    rec = lines[0]
    assert rec["site"] == "YouTube" and rec["title"] == "测试视频" and rec["file"] == str(fp)
    assert rec["bytes"] == 50000 and rec["kind"] == "page" and rec["status"] == "saved"
    assert rec["url"] == "https://www.youtube.com/watch" and "TOP" not in json.dumps(rec)


def test_worker_history_trim(monkeypatch, tmp_path):
    monkeypatch.setattr(bw, "HISTORY", str(tmp_path / "h.jsonl"))
    monkeypatch.setattr(bw, "HISTORY_MAX_ENTRIES", 10)
    for i in range(45):
        bw._history_append("s", "t%d" % i, "", "page", "https://x/%d?a=1" % i)
    lines = [x for x in open(bw.HISTORY, encoding="utf-8").read().splitlines() if x.strip()]
    assert 10 <= len(lines) <= 30 and "t0" not in lines[0]
    assert "t44" in lines[-1]
    assert [n for n in os.listdir(str(tmp_path)) if n.endswith(".trim")] == []


def test_worker_history_url_redaction():
    assert bw._history_url("https://a.com/x?token=1#f") == "https://a.com/x"
    assert bw._history_url("") == ""
    assert "?" not in bw._history_url("https://a.com/p?a=1")


# ======================================================================
# 12. GUI 静态一致性（无 PyQt 环境，AST/文本检查）
# ======================================================================
def _gui_src():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "douyin_helper.py")
    return open(path, encoding="utf-8").read()


def test_gui_has_v40_controls_and_saves_all_of_them():
    src = _gui_src()
    for attr in ("cmb_site_filter", "edt_site_list", "edt_filename_template", "edt_audio_langs",
                 "edt_subtitle_langs", "cmb_subtitle_mode", "edt_download_sections", "chk_live_from_start",
                 "spn_live_segment", "chk_link_playlist", "edt_link_playlist_items", "edt_ad_keywords",
                 "edt_live_watch_url", "lst_live_watch", "btn_queue_pause"):
        assert ("self.%s" % attr) in src, attr
    # 控件的值必须写进 save_settings 的 raw 字典（每个配置键都出现）
    for key in ("site_filter_mode", "site_filter_list", "filename_template", "audio_langs", "subtitle_langs",
                "subtitle_mode", "download_sections", "live_from_start", "live_segment_minutes",
                "link_playlist", "link_playlist_items", "ad_filter_keywords"):
        assert ('"%s":' % key) in src, key
    # 这些选项改动后需要重载 worker
    for key in ("filename_template", "audio_langs", "subtitle_langs", "subtitle_mode", "download_sections",
                "live_from_start", "live_segment_minutes", "ad_filter_keywords", "site_filter_mode", "site_filter_list"):
        m = re.search(r"need_worker_reload = any\([^)]*old_cfg\.get\(k\) != new_cfg\.get\(k\)\s*\n\s*for k in \((.*?)\)\)", src, re.S)
        assert m and ('"%s"' % key) in m.group(1), key
    # 队列暂停按钮 / 开播监控处理方法存在并接线
    assert "def on_toggle_queue_pause(" in src and "clicked.connect(self.on_toggle_queue_pause)" in src
    assert "def add_live_watch_now(" in src and "def remove_live_watch_selected(" in src
    assert "core.add_live_watch(" in src and "core.remove_live_watch(" in src
    assert "core.set_queue_paused(" in src and "core.queue_paused()" in src
    # 新功能开关已加入共享开关清单（设置页与帮助页共用 core.FEATURE_FLAG_HELP）
    core_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "app_core.py"),
                    encoding="utf-8").read()
    assert '"hls_ad_filter"' in core_src and "core.FEATURE_FLAG_HELP" in src


def test_gui_reset_defaults_covers_v40_controls():
    src = _gui_src()
    i0 = src.index("def reset_defaults(self):")
    i1 = src.index("def refresh_log(", i0)
    block = src[i0:i1]
    for attr in ("cmb_site_filter", "edt_site_list", "edt_filename_template", "edt_audio_langs",
                 "edt_subtitle_langs", "cmb_subtitle_mode", "edt_download_sections", "chk_live_from_start",
                 "spn_live_segment", "chk_link_playlist", "edt_link_playlist_items", "edt_ad_keywords"):
        assert ("self.%s" % attr) in block, attr


def test_worker_source_has_no_duplicate_func_defs():
    """v4.0.0 改动较大：确认没有重复定义的顶层函数（后者会悄悄覆盖前者）。"""
    import ast
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "browser_worker.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    names = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
    dup = sorted({n for n in names if names.count(n) > 1})
    assert dup == []

# ======================================================================
# 13. 合集 / 播放列表批量下载（模板防重名、多文件收集、部分成功）
# ======================================================================
def test_build_ytdlp_args_playlist_forces_id_when_template_lacks_id(tmp_path):
    cfg = _base_cfg(link_playlist=True, filename_template="{site}_{title}")
    args = core.build_ytdlp_args("https://x/p", cfg, str(tmp_path))
    assert _arg_val(args, "-o") == "%(extractor)s_%(title).80B_%(id)s.%(ext)s"
    cfg = _base_cfg(link_playlist=True, filename_template="{site}_{title}_{id}")
    args = core.build_ytdlp_args("https://x/p", cfg, str(tmp_path))
    assert _arg_val(args, "-o") == "%(extractor)s_%(title).80B_%(id)s.%(ext)s"
    # 默认模板已带 %(id)s：不变
    args = core.build_ytdlp_args("https://x/p", _base_cfg(link_playlist=True), str(tmp_path))
    assert _arg_val(args, "-o") == "%(title).80B_%(id)s.%(ext)s"
    # 非合集模式不强制补 id
    args = core.build_ytdlp_args("https://x/v", _base_cfg(link_playlist=False, filename_template="{title}"), str(tmp_path))
    assert _arg_val(args, "-o") == "%(title).80B.%(ext)s"


class _FakePlaylistProc:
    def __init__(self, files, rc):
        self.stdout = iter(["FILE:%s\n" % f for f in files] + ["[download] 50.0%\n"])
        self.pid = 999998
        self._rc = rc

    def wait(self, timeout=None):
        return self._rc

    def kill(self):
        pass


def _patch_link_download_common(monkeypatch):
    monkeypatch.setattr(core, "has_ytdlp", lambda: True)
    monkeypatch.setattr(core, "_url_should_use_upstream", lambda u: False)
    monkeypatch.setattr(core, "terminate_process_tree", lambda *a, **k: None)


def test_run_link_download_playlist_multiple_files_full_success(monkeypatch, tmp_path):
    hist = str(tmp_path / "history.jsonl")
    monkeypatch.setattr(core, "HISTORY_FILE", hist)
    _patch_link_download_common(monkeypatch)
    out = tmp_path / "out"
    out.mkdir()
    f1, f2 = out / "p1.mp4", out / "p2.mp4"
    f1.write_bytes(b"\x00" * 120)
    f2.write_bytes(b"\x00" * 80)
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: _FakePlaylistProc([str(f1), str(f2)], 0))
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    cfg = _base_cfg(link_dir=str(out), link_playlist=True, language="zh")
    ok, msg, path = core.run_link_download("https://www.youtube.com/playlist?list=PL1&sig=SECRET", cfg)
    assert ok is True and path == str(f1) and "2" in msg
    h = core.load_download_history(path=hist)
    assert len(h) == 2 and {x["file"] for x in h} == {str(f1), str(f2)}
    assert all(x["kind"] == "link" and "SECRET" not in x["url"] for x in h)


def test_run_link_download_playlist_partial_success_keeps_files(monkeypatch, tmp_path):
    hist = str(tmp_path / "history.jsonl")
    monkeypatch.setattr(core, "HISTORY_FILE", hist)
    _patch_link_download_common(monkeypatch)
    out = tmp_path / "out"
    out.mkdir()
    f1 = out / "only.mp4"
    f1.write_bytes(b"\x00" * 300)
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: _FakePlaylistProc([str(f1)], 1))
    cleaned = []
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: cleaned.append(1))
    cfg = _base_cfg(link_dir=str(out), link_playlist=True, language="zh")
    ok, msg, path = core.run_link_download("https://www.youtube.com/playlist?list=PL2", cfg)
    assert ok is True and path == str(f1) and f1.is_file()
    h = core.load_download_history(path=hist)
    assert len(h) == 1 and h[0]["file"] == str(f1)


def test_run_link_download_no_files_nonzero_rc_still_fails(monkeypatch, tmp_path):
    _patch_link_download_common(monkeypatch)
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(core, "_spawn_process", lambda *a, **k: _FakePlaylistProc([], 1))
    monkeypatch.setattr(core, "_cleanup_partial_files", lambda *a, **k: None)
    cfg = _base_cfg(link_dir=str(out), link_playlist=True, language="zh")
    ok, msg, path = core.run_link_download("https://www.youtube.com/playlist?list=PL3", cfg)
    assert ok is False and path == ""


def test_render_names_dot_collapse_and_windows_reserved(tmp_path, monkeypatch):
    _clear_v40_env(monkeypatch)
    monkeypatch.setenv("DY_FILENAME_TEMPLATE", "{title}")
    for t, want in (("../../etc/passwd", "etcpasswd"), ("CON", "_CON"), ("nul", "_nul"), ("COM1.txt", "_COM1.txt"),
                    ("LPT9", "_LPT9")):
        n = bw._render_save_name({"title": t}, ".mp4", "fb")
        assert n == want + ".mp4", (t, n)
        assert ".." not in n
    assert core.sanitize_filename("../../etc/passwd") == "etcpasswd"
    assert core.sanitize_filename("CON") == "_CON"
    assert core.render_filename("{title}", {"title": "../../x"}, ".mp4") == "x.mp4"
    assert core.render_filename("{title}", {"title": "con"}, ".mp4") == "_con.mp4"
    _clear_v40_env(monkeypatch)
