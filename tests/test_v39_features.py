# -*- coding: utf-8 -*-
"""v3.9.0 功能开关 + 安全模式/普通模式借鉴功能 回归测试。

覆盖：
  1. 功能开关基础设施：DEFAULT_FEATURE_FLAGS 全开 / normalize / load+save 往返 / DY_FEATURE_FLAGS 下发
  2. yt-dlp 参数：普通模式分片并发 8 路 + 元数据边车；安全模式 1 路 + 限速 1M；开关关闭后的行为
  3. worker 热加载 feature_flags.json（mtime 变化即重读）、任务开始时快照（任务中途改开关不影响本任务）
  4. 安全模式请求头消毒（_sanitize_headers / _direct_base_headers）+ 被拒后回退原始头一次
  5. 普通模式多连接 Range 分片下载（_parallel_parts_for / _download_direct 集成 / 服务端忽略 Range 回退单连接）
  6. 直播备选流降档重试（普通最多 3 个、安全模式最多 1 个；开关关闭不重试）
  7. 安全模式任务间延迟 / 任务结束删临时 cookies.txt / 日志脱敏（_redact_url / _redact_text / _log）
  8. 插件侧 safe_no_upgrade：安全模式下切更高清晰度不重复入队
"""
import json
import os
import tempfile
import time
import urllib.error

import pytest

import app_core as core
import browser_addon as ba
import browser_worker as bw


# ----------------------------------------------------------------------
# 公共辅助
# ----------------------------------------------------------------------
def _valid_mp4(size=40000):
    ftyp = (24).to_bytes(4, "big") + b"ftypisom" + b"\x00\x00\x02\x00" + b"isommp41"
    moov = (16).to_bytes(4, "big") + b"moov" + b"\x00" * 8
    mdat_size = int(size) - len(ftyp) - len(moov)
    mdat = mdat_size.to_bytes(4, "big") + b"mdat" + b"\x00" * (mdat_size - 8)
    return ftyp + moov + mdat


def _write_flag_file(data):
    """把功能开关注入 capture root（worker/addon ROOT），模拟保存设置后的热加载文件。"""
    os.makedirs(os.path.dirname(bw.FEATURE_FLAGS_FILE), exist_ok=True)
    with open(bw.FEATURE_FLAGS_FILE, "w", encoding="utf-8") as f:
        json.dump({"feature_flags": data}, f, ensure_ascii=False)
    # 让 mtime 一定变化（避免同一时间片写入导致 mtime 相同）
    try:
        st = os.stat(bw.FEATURE_FLAGS_FILE)
        os.utime(bw.FEATURE_FLAGS_FILE, (st.st_atime + 2, st.st_mtime + 2))
    except Exception:
        pass
    bw._FF_MTIME["v"] = "stale"
    ba._FF_CACHE["mtime"] = "stale"


def _clear_flag_file():
    try:
        os.remove(bw.FEATURE_FLAGS_FILE)
    except FileNotFoundError:
        pass
    bw._FF_MTIME["v"] = "stale"
    ba._FF_CACHE["mtime"] = "stale"


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    bw._end_task_flags()
    monkeypatch.setattr(bw, "_SAFE_MODE", False)
    monkeypatch.setattr(ba, "_SAFE_MODE", False)
    _clear_flag_file()
    yield
    bw._end_task_flags()
    _clear_flag_file()


# ======================================================================
# 1. 功能开关基础设施
# ======================================================================
def test_default_feature_flags_all_on_and_complete():
    assert core.DEFAULT_FEATURE_FLAGS
    assert all(v is True for v in core.DEFAULT_FEATURE_FLAGS.values())
    for k in ("concurrent_fragments", "parallel_range", "live_alternates", "metadata_sidecar",
              "safe_limit_rate", "safe_task_delay", "safe_header_sanitize", "safe_log_redaction",
              "safe_cookie_ephemeral", "safe_live_conservative", "safe_no_upgrade"):
        assert k in core.DEFAULT_FEATURE_FLAGS
    assert core.DEFAULT_CONFIG["feature_flags"] == core.DEFAULT_FEATURE_FLAGS
    assert core.FEATURE_FLAG_ORDER == list(core.DEFAULT_FEATURE_FLAGS.keys())


def test_normalize_feature_flags_drops_unknown_and_defaults_true():
    out = core.normalize_feature_flags({"parallel_range": False, "not_a_flag": False,
                                        "safe_limit_rate": "0", "safe_task_delay": "garbage"})
    assert out["parallel_range"] is False
    assert out["safe_limit_rate"] is False
    assert out["safe_task_delay"] is True          # 非法值 → 按默认开
    assert "not_a_flag" not in out                  # 未知键丢弃
    assert set(out.keys()) == set(core.DEFAULT_FEATURE_FLAGS.keys())
    # 非 dict / None → 全部默认开
    assert core.normalize_feature_flags(None) == core.DEFAULT_FEATURE_FLAGS
    assert core.normalize_feature_flags("xxx") == core.DEFAULT_FEATURE_FLAGS
    assert core.feature_on({}, "parallel_range") is True
    assert core.feature_on({"feature_flags": {"parallel_range": False}}, "parallel_range") is False
    assert core.feature_on({"feature_flags": {"parallel_range": False}}, "safe_limit_rate") is True


def test_load_config_old_file_without_flags_defaults_all_on(tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"capture_mode": "safe", "port": 9001}, ensure_ascii=False), encoding="utf-8")
    cfg = core.load_config(str(p))
    assert cfg["feature_flags"] == core.DEFAULT_FEATURE_FLAGS
    assert cfg["capture_mode"] == "safe"


def test_load_save_config_roundtrip_and_sync_flags_file(tmp_path, monkeypatch):
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["feature_flags"] = {"parallel_range": False, "safe_limit_rate": False, "unknown_xxx": False}
    p = tmp_path / "config.json"
    core.save_config(cfg, str(p))
    saved = json.loads(p.read_text(encoding="utf-8"))
    assert saved["feature_flags"]["parallel_range"] is False
    assert saved["feature_flags"]["safe_limit_rate"] is False
    assert "unknown_xxx" not in saved["feature_flags"]
    assert saved["feature_flags"]["concurrent_fragments"] is True
    # save_config 同步写 feature_flags.json（worker / 插件热加载用）
    ff = json.loads(open(core.FEATURE_FLAGS_FILE, encoding="utf-8").read())
    assert ff["feature_flags"]["parallel_range"] is False
    assert ff["feature_flags"]["concurrent_fragments"] is True
    # worker 侧能读到同样的值（生产环境 worker 的 ROOT == app_core.CAPTURE_ROOT）
    monkeypatch.setattr(bw, "FEATURE_FLAGS_FILE", core.FEATURE_FLAGS_FILE)
    flags = bw._load_feature_flags(force=True)
    assert flags.get("parallel_range") is False
    assert flags.get("concurrent_fragments") is True
    # 再读回配置一致
    cfg2 = core.load_config(str(p))
    assert cfg2["feature_flags"]["parallel_range"] is False
    assert cfg2["feature_flags"]["safe_limit_rate"] is False


def test_worker_env_carries_feature_flags_json(tmp_path):
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["feature_flags"] = {"parallel_range": False}
    env = core._worker_env(str(tmp_path), upstream="", cfg=cfg)
    ff = json.loads(env["DY_FEATURE_FLAGS"])
    assert ff["parallel_range"] is False
    assert ff["concurrent_fragments"] is True
    # 非法值/缺省 → 全开
    cfg["feature_flags"] = {"parallel_range": "bogus"}
    env2 = core._worker_env(str(tmp_path), upstream="", cfg=cfg)
    assert json.loads(env2["DY_FEATURE_FLAGS"])["parallel_range"] is True


# ======================================================================
# 2. yt-dlp 参数
# ======================================================================
def test_build_ytdlp_args_normal_parallel_and_metadata(tmp_path):
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["capture_mode"] = "normal"
    args = core.build_ytdlp_args("https://example.com/v", cfg, str(tmp_path))
    assert args[args.index("--concurrent-fragments") + 1] == "6"
    assert "--write-info-json" in args and "--write-thumbnail" in args
    assert "--limit-rate" not in args


def test_build_ytdlp_args_safe_is_single_and_rate_limited(tmp_path):
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["capture_mode"] = "safe"
    args = core.build_ytdlp_args("https://example.com/v", cfg, str(tmp_path))
    assert args[args.index("--concurrent-fragments") + 1] == "1"
    assert args[args.index("--limit-rate") + 1] == "1M"
    assert "--sleep-requests" in args and "--write-info-json" not in args
    assert "--write-thumbnail" not in args


def test_build_ytdlp_args_switches_off(tmp_path):
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["capture_mode"] = "normal"
    cfg["feature_flags"] = {"concurrent_fragments": False, "metadata_sidecar": False}
    args = core.build_ytdlp_args("https://example.com/v", cfg, str(tmp_path))
    assert args[args.index("--concurrent-fragments") + 1] == "1"
    assert "--write-info-json" not in args and "--write-thumbnail" not in args
    # 安全模式关闭限速
    cfg["capture_mode"] = "safe"
    cfg["feature_flags"] = {"safe_limit_rate": False}
    args = core.build_ytdlp_args("https://example.com/v", cfg, str(tmp_path))
    assert "--limit-rate" not in args
    assert args[args.index("--concurrent-fragments") + 1] == "1"


# ======================================================================
# 3. worker 热加载与任务快照
# ======================================================================
def test_worker_flag_default_true_without_file(monkeypatch):
    monkeypatch.delenv("DY_FEATURE_FLAGS", raising=False)
    assert bw._flag("parallel_range") is True
    assert bw._flag("never_defined_key") is True


def test_worker_flag_hot_reload_from_file():
    _write_flag_file({"parallel_range": False, "safe_limit_rate": False})
    assert bw._flag("parallel_range") is False
    assert bw._flag("safe_limit_rate") is False
    assert bw._flag("concurrent_fragments") is True      # 文件里没写 → 默认开
    # 再改回开 → mtime 变化后应热重读
    _write_flag_file({"parallel_range": True})
    assert bw._flag("parallel_range") is True


def test_task_snapshot_isolates_mid_task_switch():
    _write_flag_file({"parallel_range": True})
    bw._begin_task_flags()
    assert bw._flag("parallel_range") is True
    # 任务进行中把开关关掉
    _write_flag_file({"parallel_range": False})
    assert bw._flag("parallel_range") is True            # 本任务仍用开始时快照
    bw._end_task_flags()
    assert bw._flag("parallel_range") is False           # 下一个任务才生效
    # 反向：任务开始为关，中途打开，不影响本任务
    bw._begin_task_flags()
    _write_flag_file({"parallel_range": True})
    assert bw._flag("parallel_range") is False
    bw._end_task_flags()
    assert bw._flag("parallel_range") is True


def test_worker_flag_env_fallback(monkeypatch):
    monkeypatch.setenv("DY_FEATURE_FLAGS", json.dumps({"parallel_range": False}))
    bw._FF_MTIME["v"] = "stale"
    assert bw._flag("parallel_range") is False
    assert bw._flag("safe_limit_rate") is True


# ======================================================================
# 4. 请求头消毒 + 回退
# ======================================================================
def test_sanitize_headers_keeps_minimal_and_strips_control_chars():
    raw = {
        "User-Agent": "UA/1.0\r\nX-Injected: 1",
        "referer": "https://site.example/watch/1",
        "cookie": "SESSDATA=abc; bili_jct=def",
        "origin": "https://evil.example",
        "sec-fetch-site": "same-site",
        "sec-ch-ua": '"Chromium";v="158"',
        "x-b3-traceid": "123",
        "priority": "u=1, i",
        "if-none-match": "W/123",
        "x-Client-Data": "abc",
        "x-custom": "v\r\nX-Bad: 2",
        "accept": "*/*",
    }
    out = bw._sanitize_headers(raw)
    assert out["user_agent"].find("\r") < 0 and out["user_agent"].find("\n") < 0
    assert out["user_agent"].startswith("UA/1.0")
    assert out["referer"] == "https://site.example/watch/1"
    assert out["cookie"] == "SESSDATA=abc; bili_jct=def"
    assert "origin" not in out
    assert "sec-fetch-site" not in out and "sec-ch-ua" not in out
    assert "x-b3-traceid" not in out and "priority" not in out and "if-none-match" not in out
    assert out["x-custom"] == "vX-Bad: 2"     # 控制字符去掉，头部注入无效
    # 非 dict / 空值不报错
    assert bw._sanitize_headers(None) == {}
    assert bw._sanitize_headers({"a": None, "": "x"}) == {}


def test_sanitize_only_active_in_safe_mode_and_when_flag_on(monkeypatch):
    assert bw._sanitize_active() is False
    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    assert bw._sanitize_active() is True
    _write_flag_file({"safe_header_sanitize": False})
    assert bw._sanitize_active() is False
    _write_flag_file({"safe_header_sanitize": True})
    assert bw._sanitize_active() is True


class _FakeResp:
    def __init__(self, status, headers, data):
        self.status = status
        self.headers = dict(headers or {})
        self._data = data
        self._pos = 0

    def read(self, n=-1):
        if self._pos >= len(self._data):
            return b""
        if n is None or n < 0:
            n = len(self._data) - self._pos
        chunk = self._data[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeOpener:
    def __init__(self, responder):
        self.responder = responder
        self.requests = []

    def open(self, req, timeout=None):
        hdrs = {str(k).lower(): str(v) for k, v in (req.header_items() or [])}
        self.requests.append(hdrs)
        return self.responder(req, hdrs)


def test_download_direct_safe_mode_sanitizes_and_falls_back_to_raw_headers(monkeypatch, tmp_path):
    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    data = _valid_mp4(40000)
    calls = {"n": 0}

    def responder(req, hdrs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)
        return _FakeResp(200, {"Content-Length": str(len(data))}, data)

    opener = _FakeOpener(responder)
    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: opener)
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    dest = str(tmp_path / "a.mp4")
    size = bw._download_direct(
        "https://cdn.example/v.mp4", dest,
        headers={"referer": "https://site.example/p/1", "origin": "https://other.example",
                 "x-requested-with": "XMLHttpRequest"},
        page_url="https://site.example/p/1")
    assert size == len(data)
    assert os.path.isfile(dest)
    assert len(opener.requests) == 2
    first, second = opener.requests[0], opener.requests[1]
    # 第一次：消毒后的请求头（伪造的 other.example Origin 被丢弃，只剩按 referer 推导的 Origin；没有 x-requested-with）
    assert first.get("origin") == "https://site.example"
    assert "x-requested-with" not in first
    assert first.get("referer") == "https://site.example/p/1"
    # 403 后自动换回未消毒原始头重试（原始头里的 Origin 原样带回）
    assert second.get("origin") == "https://other.example"
    assert second.get("referer") == "https://site.example/p/1"


# ======================================================================
# 5. 多连接 Range 分片下载
# ======================================================================
def test_parallel_parts_for_bounds():
    assert bw._parallel_parts_for(0) == []
    # v4.9.0 推荐参数：目标 1MB/段、默认最多 3 连接 → 4MB 文件切成 3 段
    assert len(bw._parallel_parts_for(4 * 1024 * 1024)) == 3
    parts = bw._parallel_parts_for(9 * 1024 * 1024)
    assert 2 <= len(parts) <= 4
    assert parts[0][0] == 0 and parts[-1][1] == 9 * 1024 * 1024 - 1
    for a, b in parts:
        assert a <= b
    # 相邻分片首尾相接、无重叠无空洞
    for i in range(1, len(parts)):
        assert parts[i][0] == parts[i - 1][1] + 1


def test_download_direct_parallel_integration(monkeypatch, tmp_path):
    total = 9 * 1024 * 1024
    data = _valid_mp4(total)
    ranges = []

    def responder(req, hdrs):
        rng = hdrs.get("range")
        if not rng:
            return _FakeResp(200, {"Content-Length": str(total), "Accept-Ranges": "bytes"}, data)
        # 并行分片请求：按 Range 返回 206
        a, b = rng.replace("bytes=", "").split("-")
        a, b = int(a), int(b)
        ranges.append((a, b))
        return _FakeResp(206, {"Content-Range": "bytes %d-%d/%d" % (a, b, total),
                               "Content-Length": str(b - a + 1)}, data[a:b + 1])

    opener = _FakeOpener(responder)
    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: opener)
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    dest = str(tmp_path / "big.mp4")
    size = bw._download_direct("https://cdn.example/big.mp4", dest, headers={"referer": "https://s.example/p"})
    assert size == total
    assert os.path.getsize(dest) == total
    assert open(dest, "rb").read() == data
    assert len(ranges) >= 2 and len(ranges) <= 4        # 走了多连接 Range 分片
    # 普通模式大文件：只有 1 次整包探测 + N 次 Range 分片，没有重复整包下载
    assert len([r for r in opener.requests if "range" not in r]) == 1


def test_download_direct_parallel_falls_back_when_server_ignores_range(monkeypatch, tmp_path):
    total = 9 * 1024 * 1024
    data = _valid_mp4(total)
    range_attempts = {"n": 0}

    def responder(req, hdrs):
        if hdrs.get("range"):
            range_attempts["n"] += 1
            return _FakeResp(200, {"Content-Length": str(total)}, data)   # 忽略 Range，回 200 整包
        return _FakeResp(200, {"Content-Length": str(total), "Accept-Ranges": "bytes"}, data)

    opener = _FakeOpener(responder)
    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: opener)
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    dest = str(tmp_path / "big2.mp4")
    size = bw._download_direct("https://cdn.example/big2.mp4", dest, headers={"referer": "https://s.example/p"})
    assert size == total
    assert open(dest, "rb").read() == data
    assert range_attempts["n"] >= 1                     # 尝试过分片，被拒后回退单连接


def test_download_direct_safe_mode_never_uses_parallel(monkeypatch, tmp_path):
    total = 9 * 1024 * 1024
    data = _valid_mp4(total)
    range_headers = []

    def responder(req, hdrs):
        if hdrs.get("range"):
            range_headers.append(hdrs["range"])
        return _FakeResp(200, {"Content-Length": str(total), "Accept-Ranges": "bytes"}, data)

    opener = _FakeOpener(responder)
    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: opener)
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "SAFE_DOWNLOAD_RATE_BPS", 64 * 1024 * 1024)   # 放宽节流，避免测试变慢
    dest = str(tmp_path / "safe.mp4")
    size = bw._download_direct("https://cdn.example/safe.mp4", dest, headers={"referer": "https://s.example/p"})
    assert size == total
    assert range_headers == []                          # 安全模式不发 Range 分片
    # parallel_range 关闭时普通模式同样不走分片
    monkeypatch.setattr(bw, "_SAFE_MODE", False)
    _write_flag_file({"parallel_range": False})
    dest2 = str(tmp_path / "nopar.mp4")
    size2 = bw._download_direct("https://cdn.example/nopar.mp4", dest2, headers={"referer": "https://s.example/p"})
    assert size2 == total
    assert range_headers == []


# ======================================================================
# 6. 直播备选流降档重试
# ======================================================================
def _live_setup(monkeypatch, tmp_path):
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", -1)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_site_adapter_for", lambda **k: None)
    calls = []

    def fake_record(urls, temp_ts, hdr, max_sec, proxy=""):
        calls.append(list(urls))
        if len(calls) == 1:
            return False, "ffmpeg exited with code 1", False
        with open(temp_ts, "wb") as f:
            f.write(b"\x00" * (40 * 1024))
        return True, "", False

    def fake_finalize(temp_ts, safe, tag):
        fp = str(tmp_path / (safe + ".mp4"))
        with open(fp, "wb") as f:
            f.write(b"\x00" * (40 * 1024))
        return fp

    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    monkeypatch.setattr(bw, "_finalize_live_ts", fake_finalize)
    return calls


def test_live_alternate_streams_retry_on_failure(monkeypatch, tmp_path):
    calls = _live_setup(monkeypatch, tmp_path)
    job = {"key": "k1", "kind": "hls", "url": "https://cdn.example/main.m3u8", "site": "网页视频",
           "title": "直播测试", "headers": {"referer": "https://live.example/x"}}
    info = {"urls": ["https://cdn.example/main.m3u8"], "headers": {},
            "alternates": ["https://cdn.example/low1.m3u8", "https://cdn.example/low2.m3u8"]}
    res = bw._process_live_job(job, info)
    assert res["status"] == "saved"
    assert calls[0] == ["https://cdn.example/main.m3u8"]
    assert calls[1] == ["https://cdn.example/low1.m3u8"]
    assert len(calls) == 2


def test_live_alternate_streams_disabled_by_flag(monkeypatch, tmp_path):
    calls = _live_setup(monkeypatch, tmp_path)
    _write_flag_file({"live_alternates": False})
    job = {"key": "k2", "kind": "hls", "url": "https://cdn.example/main.m3u8", "site": "网页视频",
           "title": "直播测试", "headers": {"referer": "https://live.example/x"}}
    info = {"urls": ["https://cdn.example/main.m3u8"], "headers": {},
            "alternates": ["https://cdn.example/low1.m3u8"]}
    res = bw._process_live_job(job, info)
    assert res["status"] == "failed"
    assert len(calls) == 1


def test_live_alternate_streams_safe_mode_tries_at_most_one(monkeypatch, tmp_path):
    calls = _live_setup(monkeypatch, tmp_path)
    monkeypatch.setattr(bw, "_SAFE_MODE", True)

    def always_fail(urls, temp_ts, hdr, max_sec, proxy=""):
        calls.append(list(urls))
        return False, "ffmpeg exited with code 1", False

    monkeypatch.setattr(bw, "_record_live_ts", always_fail)
    _write_flag_file({"safe_header_sanitize": False})   # 排除消毒回退的额外调用
    job = {"key": "k3", "kind": "hls", "url": "https://cdn.example/main.m3u8", "site": "网页视频",
           "title": "直播测试", "headers": {"referer": "https://live.example/x"}}
    info = {"urls": ["https://cdn.example/main.m3u8"], "headers": {},
            "alternates": ["https://cdn.example/low1.m3u8", "https://cdn.example/low2.m3u8"]}
    res = bw._process_live_job(job, info)
    assert res["status"] == "failed"
    assert len(calls) == 2                             # 主用 1 次 + 备选 1 次（安全模式最多 1 个）


def test_live_alternate_urls_excludes_primary_and_sorts_by_height():
    info = {"formats": [
        {"url": "https://cdn.example/main.m3u8", "height": 1080, "vcodec": "avc1"},
        {"url": "https://cdn.example/f360.m3u8", "height": 360, "vcodec": "avc1"},
        {"url": "https://cdn.example/f720.m3u8", "height": 720, "vcodec": "avc1"},
        {"url": "https://cdn.example/audio.m4a", "acodec": "mp4a", "vcodec": "none"},
    ]}
    alts = bw._live_alternate_urls(info, ["https://cdn.example/main.m3u8"])
    assert alts.index("https://cdn.example/f720.m3u8") < alts.index("https://cdn.example/f360.m3u8")
    assert "https://cdn.example/main.m3u8" not in alts


# ======================================================================
# 7. 安全模式延迟 / 临时 Cookie / 日志脱敏
# ======================================================================
def test_safe_task_delay(monkeypatch):
    slept = []
    monkeypatch.setattr(bw.time, "sleep", lambda s: slept.append(s))
    bw._safe_after_task_sleep()                        # 普通模式：不延迟
    assert slept == []
    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    bw._safe_after_task_sleep()
    assert slept == [bw.SAFE_TASK_DELAY_SEC]
    _write_flag_file({"safe_task_delay": False})
    bw._safe_after_task_sleep()
    assert slept == [bw.SAFE_TASK_DELAY_SEC]


def test_safe_cleanup_cookie_jar(monkeypatch, tmp_path):
    jar = str(tmp_path / "cookies.txt")
    monkeypatch.setattr(bw, "COOKIE_JAR", jar)
    with open(jar, "w", encoding="utf-8") as f:
        f.write("# Netscape")
    bw._safe_cleanup_cookie_jar()                      # 普通模式：保留
    assert os.path.isfile(jar)
    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    _write_flag_file({"safe_cookie_ephemeral": False})
    bw._safe_cleanup_cookie_jar()                      # 开关关：保留
    assert os.path.isfile(jar)
    _write_flag_file({"safe_cookie_ephemeral": True})
    bw._safe_cleanup_cookie_jar()                      # 安全模式 + 开：删除
    assert not os.path.exists(jar)
    bw._safe_cleanup_cookie_jar()                      # 幂等：文件不存在也不报错


def test_redact_url_and_text():
    assert bw._redact_url("https://cdn.example/v.mp4?auth_key=SECRET&expires=123") == "https://cdn.example/v.mp4?***"
    assert bw._redact_url("https://cdn.example/plain.mp4") == "https://cdn.example/plain.mp4"
    t = bw._redact_text("GET https://x.example/a?token=ABCDEF cookie: SESSDATA=abcdef123; bili_jct=zzz999; other=keep")
    assert "ABCDEF" not in t and "abcdef123" not in t and "zzz999" not in t
    assert "token=***" in t
    assert bw._redact_text("auth_key=XYZ123&foo=bar").find("XYZ123") < 0


def test_log_redacts_only_in_safe_mode(monkeypatch):
    seen = []
    real_open = open

    class _DummyFile:
        def __init__(self):
            self.buf = []

        def write(self, s):
            self.buf.append(s)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            seen.append("".join(self.buf))
            return False

        def close(self):
            pass

    def fake_open(path, mode="r", *a, **k):
        if str(path) == str(bw.AUTOLOG):
            return _DummyFile()
        return real_open(path, mode, *a, **k)

    monkeypatch.setattr("builtins.open", fake_open)
    ev = {"event": "x", "url": "https://cdn.example/v?auth_key=SECRET", "cookie": "SESSDATA=abc", "note": "token=XYZ"}
    bw._log(dict(ev))                                  # 普通模式：原样写入
    assert "SECRET" in seen[-1] and "SESSDATA=abc" in seen[-1]
    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    _write_flag_file({"safe_log_redaction": True})
    bw._log(dict(ev))
    line = seen[-1]
    assert "SECRET" not in line and "SESSDATA=abc" not in line and "XYZ" not in line
    assert "https://cdn.example/v?***" in line
    _write_flag_file({"safe_log_redaction": False})
    bw._log(dict(ev))
    assert "SECRET" in seen[-1]                        # 关掉开关 → 不脱敏


def test_humanize_error_redacts_in_safe_mode(monkeypatch):
    raw = "ERROR: https://cdn.example/v.mp4?auth_key=SECRETKEY123 连接被重置"
    normal = bw._humanize_error(raw)
    assert "SECRETKEY123" in normal
    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    safe = bw._humanize_error(raw)
    assert "SECRETKEY123" not in safe
    assert "auth_key=***" in safe
    assert "403" in bw._humanize_error("ERROR: HTTP Error 403: Forbidden")


# ======================================================================
# 8. 插件侧 safe_no_upgrade
# ======================================================================
def _flush_with_rank(monkeypatch, rank, quality="1080p"):
    enq = []

    def fake_enqueue(key, kind, url, site, title, headers=None, extra=None):
        enq.append((key, kind, extra))
        return True

    monkeypatch.setattr(ba, "_pick_ytstreams", lambda vid: ({"itag": "137", "url": "https://x/v"}, quality, "T"))
    monkeypatch.setattr(ba, "_yt_streams_snapshot", lambda vid: {"headers": {"referer": "https://youtube.com/"}})
    monkeypatch.setattr(ba, "_enqueue_job", fake_enqueue)
    monkeypatch.setattr(ba, "_yt_pick_rank", lambda pick: rank)
    vid = "VIDUP001"
    with ba._LOCK:
        ba._YT_LAST_QUEUED[vid] = {"rank": 10, "key": "ytstream:" + vid, "quality": "720p", "ts": time.time()}
    ba._flush_ytstreams(vid)
    return enq


def test_addon_normal_mode_enqueues_upgrade(monkeypatch):
    enq = _flush_with_rank(monkeypatch, 100)
    assert len(enq) == 1 and enq[0][2].get("upgrade") is True


def test_addon_safe_mode_no_upgrade_skips_redownload(monkeypatch):
    monkeypatch.setattr(ba, "_SAFE_MODE", True)
    assert _flush_with_rank(monkeypatch, 100) == []


def test_addon_safe_mode_upgrade_allowed_when_flag_off(monkeypatch):
    monkeypatch.setattr(ba, "_SAFE_MODE", True)
    _write_flag_file({"safe_no_upgrade": False})
    enq = _flush_with_rank(monkeypatch, 100)
    assert len(enq) == 1 and enq[0][2].get("upgrade") is True

# ======================================================================
# 9. 反复开关稳定性（正在跑任务 + 空闲两种场景切换 10 次）
# ======================================================================
def test_repeated_toggling_is_stable_and_never_leaves_residue(tmp_path, monkeypatch):
    # 生产环境里 worker / 插件的 ROOT 就是 app_core.CAPTURE_ROOT，三者共用同一份 feature_flags.json
    monkeypatch.setattr(bw, "FEATURE_FLAGS_FILE", core.FEATURE_FLAGS_FILE)
    monkeypatch.setattr(ba, "FEATURE_FLAGS_FILE", core.FEATURE_FLAGS_FILE)
    cfg = dict(core.DEFAULT_CONFIG)
    cfg_path = str(tmp_path / "config.json")

    # 场景一：有任务在跑（已拍快照）时反复切换
    _write_flag_file({"parallel_range": True, "safe_limit_rate": True})
    bw._begin_task_flags()
    assert bw._flag("parallel_range") is True
    for i in range(10):
        on = (i % 2 == 0)
        flags = {k: on for k in core.DEFAULT_FEATURE_FLAGS}
        cfg["feature_flags"] = dict(flags)
        core.save_config(cfg, cfg_path)
        # 配置文件合法可读、键集合与默认一致
        loaded = core.load_config(cfg_path)
        assert set(loaded["feature_flags"].keys()) == set(core.DEFAULT_FEATURE_FLAGS.keys())
        assert all(v is on for v in loaded["feature_flags"].values())
        # 正在跑的任务不吃新开关
        assert bw._flag("parallel_range") is True
        # 插件侧（无任务快照）读到的是最新值
        assert ba._flag("parallel_range") is on
    bw._end_task_flags()

    # 场景二：空闲时反复切换，每次新任务拿到对应快照
    for i in range(10):
        on = (i % 2 == 1)
        cfg["feature_flags"] = {k: on for k in core.DEFAULT_FEATURE_FLAGS}
        core.save_config(cfg, cfg_path)
        bw._begin_task_flags()
        assert bw._flag("parallel_range") is on
        bw._end_task_flags()
        assert bw._flag("parallel_range") is on

    # 无残留临时文件、开关文件始终是合法 JSON
    leftovers = [n for n in os.listdir(os.path.dirname(core.FEATURE_FLAGS_FILE)) if n.endswith(".tmp")]
    assert leftovers == []
    assert isinstance(json.loads(open(core.FEATURE_FLAGS_FILE, encoding="utf-8").read())["feature_flags"], dict)
    # 配置缺失/损坏的开关文件 → 按默认全开
    with open(bw.FEATURE_FLAGS_FILE, "w", encoding="utf-8") as f:
        f.write("{broken json")
    bw._FF_MTIME["v"] = "stale"
    assert bw._flag("parallel_range") is True


# ======================================================================
# 10. 多轮压测修复回归
# ======================================================================
def test_save_config_concurrent_threads_no_collision(tmp_path):
    import threading as _th
    cfg_path = str(tmp_path / "config.json")
    errs = []

    def worker(i):
        for j in range(20):
            cfg = dict(core.DEFAULT_CONFIG)
            cfg["feature_flags"] = {k: ((i + j) % 2 == 0) for k in core.DEFAULT_FEATURE_FLAGS}
            try:
                core.save_config(cfg, cfg_path)
            except Exception as e:  # pragma: no cover - 回归失败时会走到这里
                errs.append(repr(e))
                return

    ts = [_th.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert errs == []
    # 配置与开关文件都必须是完整合法 JSON，且不留临时文件
    json.loads(open(cfg_path, encoding="utf-8").read())
    json.loads(open(core.FEATURE_FLAGS_FILE, encoding="utf-8").read())
    assert [n for n in os.listdir(str(tmp_path)) if n.endswith(".tmp")] == []
    assert [n for n in os.listdir(os.path.dirname(core.FEATURE_FLAGS_FILE)) if n.endswith(".tmp")] == []


def test_replace_retry_recovers_from_windows_permission_error(monkeypatch, tmp_path):
    src = tmp_path / "a.tmp"
    dst = tmp_path / "b.json"
    src.write_text("payload", encoding="utf-8")
    real_replace = os.replace
    calls = []

    def flaky_replace(a, b):
        calls.append((a, b))
        if len(calls) <= 3:
            raise PermissionError(13, "sharing violation")
        return real_replace(a, b)

    monkeypatch.setattr(core.os, "replace", flaky_replace)
    monkeypatch.setattr(core.time, "sleep", lambda _s: None)
    core._replace_retry(str(src), str(dst))
    assert dst.read_text(encoding="utf-8") == "payload"
    assert len(calls) == 4

    def always_denied(a, b):
        calls.append((a, b))
        raise PermissionError(13, "denied")

    monkeypatch.setattr(core.os, "replace", always_denied)
    try:
        core._replace_retry(str(dst), str(src), attempts=3)
        assert False, "expected PermissionError"
    except PermissionError:
        pass
    assert len(calls) == 7


def test_save_config_tmp_name_is_unique():
    names = {core._atomic_tmp_name("x.json") for _ in range(50)}
    assert len(names) == 50


@pytest.mark.parametrize("bad_alternates", ["https://cdn.example/alt.m3u8", 12345, {"a": "b"}, None,
                                            [None, 123, "https://cdn.example/ok.m3u8"]])
def test_live_alternates_non_list_or_mixed_entries_are_safe(monkeypatch, tmp_path, bad_alternates):
    calls = []

    def fake_record(urls, temp_ts, hdr, max_sec, proxy=""):
        calls.append(list(urls))
        return False, "ffmpeg exited", False

    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", -1)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_site_adapter_for", lambda **k: None)
    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    job = {"key": "kbad", "kind": "hls", "url": "https://cdn.example/main.m3u8", "site": "s",
           "title": "t", "headers": {"referer": "https://live.example/x"}}
    info = {"urls": ["https://cdn.example/main.m3u8"], "headers": {}, "alternates": bad_alternates}
    res = bw._process_live_job(job, info)
    assert res["status"] == "failed"
    # 主用流 1 次 + 若列表里有合法备选则再试 1 次；绝不能被拆成单个字符重试
    flat = [u for call in calls for u in call]
    assert all(u in ("https://cdn.example/main.m3u8", "https://cdn.example/ok.m3u8") for u in flat)
    assert len(calls) <= 2


def test_safe_cleanup_cookie_jar_skips_while_live_job_active(monkeypatch, tmp_path):
    jar = str(tmp_path / "cookies.txt")
    monkeypatch.setattr(bw, "COOKIE_JAR", jar)
    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    with open(jar, "w", encoding="utf-8") as f:
        f.write("# Netscape")
    with bw._LIVE_LOCK:
        bw._LIVE_ACTIVE.add("live-key")
    try:
        bw._safe_cleanup_cookie_jar()                 # 直播在跑：先不删
        assert os.path.isfile(jar)
    finally:
        with bw._LIVE_LOCK:
            bw._LIVE_ACTIVE.discard("live-key")
    bw._safe_cleanup_cookie_jar()                     # 直播结束：下一个任务结束时清理
    assert not os.path.exists(jar)


def test_safe_cleanup_cookie_jar_skips_while_live_classify_pending(monkeypatch, tmp_path):
    jar = str(tmp_path / "cookies2.txt")
    monkeypatch.setattr(bw, "COOKIE_JAR", jar)
    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    with open(jar, "w", encoding="utf-8") as f:
        f.write("# Netscape")
    with bw._LIVE_LOCK:
        bw._LIVE_CLASSIFY_PENDING.add("pending-key")
    try:
        bw._safe_cleanup_cookie_jar()
        assert os.path.isfile(jar)
    finally:
        with bw._LIVE_LOCK:
            bw._LIVE_CLASSIFY_PENDING.discard("pending-key")
    bw._safe_cleanup_cookie_jar()
    assert not os.path.exists(jar)


# ======================================================================
# 11. yt-dlp 参数链路（worker 侧 _run_ytdlp / _run_bili_ytdlp）与直播消毒回退
# ======================================================================
def _capture_ytdlp_args(monkeypatch, tmp_path, safe):
    captured = {}
    outfile = tmp_path / "v.mp4"
    outfile.write_bytes(_valid_mp4(40000))
    monkeypatch.setattr(bw, "_SAFE_MODE", safe)
    monkeypatch.setattr(bw, "_is_bili_page_url", lambda u: False)
    monkeypatch.setattr(bw, "_ytdlp_path", lambda: "/fake/yt-dlp")
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    monkeypatch.setattr(bw, "_write_cookie_jar", lambda: "")
    monkeypatch.setattr(bw, "_youtube_fallback_arg_sets", lambda u: [])
    monkeypatch.setattr(bw, "_proxy_for_request", lambda u: "")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_site_adapter_for", lambda **k: None)

    def fake_once(args, out_dir, site="", title_hint="", progress_key=""):
        captured["args"] = list(args)
        return 0, str(outfile), False, []

    monkeypatch.setattr(bw, "_run_ytdlp_once", fake_once)
    fp, err = bw._run_ytdlp("https://example.com/v", title_hint="t", site="s", referer="https://example.com/",
                            user_agent="UA/1", extra_kind="page")
    assert err == "" and fp == str(outfile)
    return captured["args"]


def _arg_val(args, flag):
    return args[args.index(flag) + 1] if flag in args else None


def test_run_ytdlp_normal_parallel_and_metadata(monkeypatch, tmp_path):
    args = _capture_ytdlp_args(monkeypatch, tmp_path, safe=False)
    assert _arg_val(args, "--concurrent-fragments") == "6"
    assert "--write-info-json" in args and "--write-thumbnail" in args
    assert "--limit-rate" not in args


def test_run_ytdlp_safe_single_rate_limited_no_metadata(monkeypatch, tmp_path):
    args = _capture_ytdlp_args(monkeypatch, tmp_path, safe=True)
    assert _arg_val(args, "--concurrent-fragments") == "1"
    assert _arg_val(args, "--limit-rate") == "1M"
    assert _arg_val(args, "--sleep-requests") == "0.5"
    assert "--write-info-json" not in args and "--write-thumbnail" not in args


def test_run_ytdlp_flags_off(monkeypatch, tmp_path):
    monkeypatch.setattr(bw, "_SAFE_MODE", False)
    _write_flag_file({"concurrent_fragments": False, "metadata_sidecar": False})
    args = _capture_ytdlp_args(monkeypatch, tmp_path, safe=False)
    assert _arg_val(args, "--concurrent-fragments") == "1"
    assert "--write-info-json" not in args and "--write-thumbnail" not in args
    # 安全模式关闭 safe_limit_rate
    _write_flag_file({"safe_limit_rate": False})
    args2 = _capture_ytdlp_args(monkeypatch, tmp_path, safe=True)
    assert "--limit-rate" not in args2
    assert _arg_val(args2, "--concurrent-fragments") == "1"


class _FakePopen:
    def __init__(self, args, lines):
        self.args = list(args)
        self.stdout = iter(lines)
        self.pid = 999999
        self.returncode = 0

    def wait(self):
        return 0

    def poll(self):
        return 0


def _capture_bili_args(monkeypatch, tmp_path, safe):
    import types
    import sys as _sys
    outdir = tmp_path / "out"
    outdir.mkdir()
    target = outdir / "t.mp4"
    target.write_bytes(_valid_mp4(40000))
    captured = {}

    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=False):
            return {"requested_formats": [{"format_id": "30280"}, {"format_id": "30080"}],
                    "title": "t", "id": "BV1xx"}

    monkeypatch.setattr(bw, "_SAFE_MODE", safe)
    monkeypatch.setattr(bw, "OUT", str(outdir))
    monkeypatch.setattr(bw, "_ytdlp_path", lambda: "/fake/yt-dlp")
    monkeypatch.setattr(bw, "_install_bili_backup_patch", lambda: True)
    monkeypatch.setitem(_sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=FakeYDL))
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    monkeypatch.setattr(bw, "_write_cookie_jar", lambda: "")

    def fake_popen(args, **kw):
        captured["args"] = list(args)
        return _FakePopen(args, ["FILE:" + str(target)])

    monkeypatch.setattr(bw.subprocess, "Popen", fake_popen)
    fp, err = bw._run_bili_ytdlp("https://www.bilibili.com/video/BV1xx411c7mD", title_hint="t", site="B站",
                                 referer="https://www.bilibili.com/", user_agent="UA")
    assert err == "" and fp == str(target)
    return captured["args"]


def test_run_bili_ytdlp_normal_args(monkeypatch, tmp_path):
    args = _capture_bili_args(monkeypatch, tmp_path, safe=False)
    assert _arg_val(args, "--concurrent-fragments") == "6"
    assert "--write-info-json" in args and "--write-thumbnail" in args
    assert "--limit-rate" not in args
    assert "--load-info-json" in args


def test_run_bili_ytdlp_safe_args(monkeypatch, tmp_path):
    args = _capture_bili_args(monkeypatch, tmp_path, safe=True)
    assert _arg_val(args, "--concurrent-fragments") == "1"
    assert _arg_val(args, "--limit-rate") == "1M"
    assert _arg_val(args, "--sleep-requests") == "0.5"
    assert "--write-info-json" not in args and "--write-thumbnail" not in args


def test_run_bili_ytdlp_safe_sanitizes_headers(monkeypatch, tmp_path):
    import types
    import sys as _sys
    outdir = tmp_path / "out2"
    outdir.mkdir()
    target = outdir / "t.mp4"
    target.write_bytes(_valid_mp4(40000))
    seen = {}

    class FakeYDL:
        def __init__(self, opts):
            seen["opts"] = opts

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=False):
            return {"requested_formats": [{"format_id": "30280"}], "title": "t", "id": "BV1xx"}

    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    monkeypatch.setattr(bw, "OUT", str(outdir))
    monkeypatch.setattr(bw, "_ytdlp_path", lambda: "/fake/yt-dlp")
    monkeypatch.setattr(bw, "_install_bili_backup_patch", lambda: True)
    monkeypatch.setitem(_sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=FakeYDL))
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    monkeypatch.setattr(bw, "_write_cookie_jar", lambda: "")
    cap = {}

    def fake_popen(args, **kw):
        cap["args"] = list(args)
        return _FakePopen(args, ["FILE:" + str(target)])

    monkeypatch.setattr(bw.subprocess, "Popen", fake_popen)
    fp, err = bw._run_bili_ytdlp("https://www.bilibili.com/video/BV1xx411c7mD", title_hint="t", site="B站",
                                 referer="https://www.bilibili.com/x\r\nX-Bad: 1", user_agent="UA\r\nEvil: 1")
    assert fp == str(target) and err == ""
    assert "\r" not in seen["opts"]["referer"] and "\n" not in seen["opts"]["referer"]
    assert seen["opts"]["http_headers"]["Referer"] == seen["opts"]["referer"]
    assert "\n" not in seen["opts"]["http_headers"]["User-Agent"]


def test_live_safe_mode_sanitizes_then_falls_back_to_raw_headers(monkeypatch, tmp_path):
    seen = []

    def fake_record(urls, temp_ts, hdr, max_sec, proxy=""):
        seen.append({str(k).lower(): v for k, v in (hdr or {}).items()})
        return False, "ffmpeg exited with code 1", False

    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", -1)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_site_adapter_for", lambda **k: None)
    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    job = {"key": "ks", "kind": "hls", "url": "https://cdn.example/main.m3u8", "site": "s", "title": "t",
           "headers": {"referer": "https://live.example/p", "origin": "https://raw.example",
                       "x-requested-with": "XMLHttpRequest"}}
    info = {"urls": ["https://cdn.example/main.m3u8"], "headers": {}}
    res = bw._process_live_job(job, info)
    assert res["status"] == "failed"
    assert len(seen) == 2
    assert "origin" not in seen[0] and "x-requested-with" not in seen[0]   # 第一次：消毒后的头
    assert seen[0].get("referer") == "https://live.example/p"
    assert seen[1].get("origin") == "https://raw.example"                   # 失败后：原始头回退一次


def test_live_safe_mode_no_raw_fallback_when_stream_ended(monkeypatch, tmp_path):
    seen = []

    def fake_record(urls, temp_ts, hdr, max_sec, proxy=""):
        seen.append(dict(hdr or {}))
        return False, "直播已结束：没有新数据", False

    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", -1)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_site_adapter_for", lambda **k: None)
    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    job = {"key": "ke", "kind": "hls", "url": "https://cdn.example/main.m3u8", "site": "s", "title": "t",
           "headers": {"referer": "https://live.example/p", "origin": "https://raw.example"}}
    res = bw._process_live_job(job, {"urls": ["https://cdn.example/main.m3u8"], "headers": {}})
    assert res["status"] == "failed"
    assert len(seen) == 1                    # 直播正常结束不触发原始头重试，不做多余请求


# ======================================================================
# 12. 第 5 轮压测修复回归
# ======================================================================
def test_normalize_feature_flags_blank_values_default_on_like_worker():
    out = core.normalize_feature_flags({"parallel_range": "", "safe_limit_rate": "   ",
                                        "safe_task_delay": None, "metadata_sidecar": "否",
                                        "live_alternates": "开启"})
    assert out["parallel_range"] is True
    assert out["safe_limit_rate"] is True
    assert out["safe_task_delay"] is True
    assert out["metadata_sidecar"] is False
    assert out["live_alternates"] is True
    # 与 worker / 插件侧规整结果一致
    assert bw._flags_bool("") is True and bw._flags_bool("  ") is True and bw._flags_bool(None) is True
    assert ba._flags_bool("") is True and ba._flags_bool(None) is True


def test_download_direct_parallel_failure_leaves_no_part_file(monkeypatch, tmp_path):
    total = 9 * 1024 * 1024
    data = _valid_mp4(total)

    def responder(req, hdrs):
        if "range" in hdrs:
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)
        return _FakeResp(200, {"Content-Length": str(total), "Accept-Ranges": "bytes"}, data)

    opener = _FakeOpener(responder)
    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: opener)
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    dest = str(tmp_path / "pfail.mp4")
    with pytest.raises(bw._ParallelUnavailable):
        bw._download_direct_parallel("https://cdn.example/pfail.mp4", dest, {"Referer": "https://s/"}, total)
    assert not os.path.exists(dest + ".part")
    assert not os.path.exists(dest)
    # 经由 _download_direct 时：分片失败 → 清理 .part → 回退单连接仍能完整下载
    monkeypatch.setattr(bw, "_SAFE_MODE", False)
    size = bw._download_direct("https://cdn.example/pfail.mp4", dest, headers={"referer": "https://s/"})
    assert size == total and open(dest, "rb").read() == data
    assert not os.path.exists(dest + ".part")


# ======================================================================
# 13. 第 7 轮探针固化的守卫测试（GUI 清单一致性 / 限速真实节流 / 直播元数据消毒）
# ======================================================================
def test_gui_flag_rows_match_default_feature_flags():
    """静态检查：设置页 _flag_rows 的键必须与 DEFAULT_FEATURE_FLAGS 完全一致（不依赖 PyQt，可在无界面环境跑）。"""
    import re as _re
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "douyin_helper.py")
    src = open(path, encoding="utf-8").read()
    m = _re.search(r"_flag_rows = \[\(fk, T\(fzh, fen\)\) for fk, fzh, fen, _dzh, _den in core\.FEATURE_FLAG_HELP\]", src)
    assert m, "_flag_rows must be generated from core.FEATURE_FLAG_HELP"
    keys = [row[0] for row in core.FEATURE_FLAG_HELP]
    assert keys == list(core.DEFAULT_FEATURE_FLAGS.keys())
    assert '"feature_flags": ({k: bool(c.isChecked())' in src
    assert "for _c in self._flag_checks.values():" in src


def test_safe_mode_direct_download_throttle_sleeps(monkeypatch, tmp_path):
    size = 200 * 1024
    data = _valid_mp4(size)
    slept = []

    def responder(req, hdrs):
        return _FakeResp(200, {"Content-Length": str(size)}, data)

    opener = _FakeOpener(responder)
    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    monkeypatch.setattr(bw, "SAFE_DOWNLOAD_RATE_BPS", 100 * 1024)   # 200KB → 约 2 秒
    monkeypatch.setattr(bw.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: opener)
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    dest = str(tmp_path / "thr.mp4")
    sz = bw._download_direct("https://cdn.example/t.mp4", dest, headers={"referer": "https://s/"})
    assert sz == size
    assert len(slept) >= 1 and 0.5 < sum(slept) <= 4.0
    # 关闭 safe_limit_rate → 不再节流
    slept.clear()
    _write_flag_file({"safe_limit_rate": False})
    bw._begin_task_flags()
    sz2 = bw._download_direct("https://cdn.example/t.mp4", str(tmp_path / "thr2.mp4"), headers={"referer": "https://s/"})
    bw._end_task_flags()
    assert sz2 == size and slept == []


def test_ytdlp_live_info_sanitizes_headers_in_safe_mode(monkeypatch):
    captured = {}

    class R:
        returncode = 0
        stdout = json.dumps({"is_live": False}).encode()
        stderr = b""

    def fake_run(args, **kw):
        captured["args"] = list(args)
        return R()

    monkeypatch.setattr(bw, "_SAFE_MODE", True)
    monkeypatch.setattr(bw, "_ytdlp_path", lambda: "/fake/yt-dlp")
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    monkeypatch.setattr(bw, "_write_cookie_jar", lambda: "")
    monkeypatch.setattr(bw, "_proxy_for_request", lambda u: "")
    monkeypatch.setattr(bw, "_youtube_fallback_arg_sets", lambda u: [])
    monkeypatch.setattr(bw.subprocess, "run", fake_run)
    job = {"url": "https://www.youtube.com/watch?v=abcdefghijk", "title": "x", "key": "k",
           "headers": {"user_agent": "UA\r\nEvil: 1", "origin": "https://bad.example",
                       "referer": "https://www.youtube.com/watch?v=abcdefghijk\r\nX-Requested-With: 1"}}
    bw._ytdlp_live_info(job)
    args = captured["args"]
    ua = args[args.index("--user-agent") + 1]
    ref = args[args.index("--referer") + 1]
    assert "\r" not in ua and "\n" not in ua and "\r" not in ref and "\n" not in ref
    assert ua.startswith("UA") and ref.startswith("https://www.youtube.com/watch?v=abcdefghijk")


# ======================================================================
# 14. 第 9/10 轮加固回归
# ======================================================================
def test_bool_coercion_consistent_across_modules():
    vals = [True, False, 1, 0, 2, 0.0, 1.5, "", " ", " 0 ", "0", "1", "true", "false", "TRUE", "OFF", "on",
            "是", "否", "开启", "关闭", " weird ", "０", None, [], [1], {}, {"a": 1}, b"0"]
    for v in vals:
        c = core.normalize_feature_flags({"parallel_range": v})["parallel_range"]
        w = bw._flags_bool(v)
        a = ba._flags_bool(v)
        assert c is w is a, (v, c, w, a)


def test_hot_reload_200_saves_no_leak_and_no_residue(tmp_path, monkeypatch):
    monkeypatch.setattr(bw, "FEATURE_FLAGS_FILE", core.FEATURE_FLAGS_FILE)
    monkeypatch.setattr(ba, "FEATURE_FLAGS_FILE", core.FEATURE_FLAGS_FILE)
    p = str(tmp_path / "cfg.json")
    for i in range(200):
        cfg = dict(core.DEFAULT_CONFIG)
        cfg["feature_flags"] = {"parallel_range": (i % 2 == 0)}
        core.save_config(cfg, p)
        assert bw._flag("parallel_range") is (i % 2 == 0)
        assert ba._flag("parallel_range") is (i % 2 == 0)
    assert [n for n in os.listdir(str(tmp_path)) if n.endswith(".tmp")] == []
    assert [n for n in os.listdir(os.path.dirname(core.FEATURE_FLAGS_FILE)) if n.endswith(".tmp")] == []


def test_live_ended_does_not_retry_alternates(monkeypatch, tmp_path):
    calls = []

    def fake_record(urls, temp_ts, hdr, max_sec, proxy=""):
        calls.append(list(urls))
        return False, "直播已结束：没有新数据", False

    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", -1)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_site_adapter_for", lambda **k: None)
    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    job = {"key": "kend", "kind": "hls", "url": "https://cdn.example/main.m3u8", "site": "s",
           "title": "t", "headers": {"referer": "https://live.example/x"}}
    info = {"urls": ["https://cdn.example/main.m3u8"], "headers": {},
            "alternates": ["https://cdn.example/low1.m3u8", "https://cdn.example/low2.m3u8"]}
    res = bw._process_live_job(job, info)
    assert res["status"] == "failed"
    assert len(calls) == 1                      # 直播已结束 → 不重试备选流，不做多余请求


def test_live_alternates_clean_partial_temp_before_switch(monkeypatch, tmp_path):
    seen = {"temp_exists_at_alt_start": None}

    def fake_record(urls, temp_ts, hdr, max_sec, proxy=""):
        if len(seen_calls) == 0:
            with open(temp_ts, "wb") as f:       # 主用流失败但留下半截临时文件
                f.write(b"junk")
            seen_calls.append(urls)
            return False, "ffmpeg exited with code 1", False
        seen["temp_exists_at_alt_start"] = os.path.exists(temp_ts)
        seen_calls.append(urls)
        with open(temp_ts, "wb") as f:
            f.write(b"\x00" * (40 * 1024))
        return True, "", False

    seen_calls = []

    def fake_finalize(temp_ts, safe, tag):
        fp = str(tmp_path / "live.mp4")
        with open(fp, "wb") as f:
            f.write(b"\x00" * (40 * 1024))
        return fp

    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", -1)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(bw, "_proxy_for_media_url", lambda u: "")
    monkeypatch.setattr(bw, "_cookie_header_for_url", lambda *a, **k: "")
    monkeypatch.setattr(bw, "_site_adapter_for", lambda **k: None)
    monkeypatch.setattr(bw, "_record_live_ts", fake_record)
    monkeypatch.setattr(bw, "_finalize_live_ts", fake_finalize)
    job = {"key": "kcln", "kind": "hls", "url": "https://cdn.example/main.m3u8", "site": "s",
           "title": "t", "headers": {"referer": "https://live.example/x"}}
    info = {"urls": ["https://cdn.example/main.m3u8"], "headers": {},
            "alternates": ["https://cdn.example/low1.m3u8"]}
    res = bw._process_live_job(job, info)
    assert res["status"] == "saved"
    assert len(seen_calls) == 2
    assert seen["temp_exists_at_alt_start"] is False   # 切换备选流前旧的半截 TS 已清掉


def test_feature_flags_file_paths_are_consistent():
    assert core.FEATURE_FLAGS_FILE == os.path.join(core.CAPTURE_ROOT, "feature_flags.json")
    assert bw.FEATURE_FLAGS_FILE == os.path.join(bw.ROOT, "feature_flags.json")
    assert ba.FEATURE_FLAGS_FILE == os.path.join(ba.ROOT, "feature_flags.json")
    env = core._worker_env(tempfile.gettempdir(), upstream="", cfg=dict(core.DEFAULT_CONFIG))
    assert os.path.abspath(env["DY_CAPTURE_ROOT"]) == os.path.abspath(core.CAPTURE_ROOT)
    assert set(json.loads(env["DY_FEATURE_FLAGS"])) == set(core.DEFAULT_FEATURE_FLAGS)
