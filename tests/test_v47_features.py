# -*- coding: utf-8 -*-
"""v4.7.0 功能回归测试：
  识别记录（规整/过滤/站点列表/直播回看分组）/ 缩略图缓存 / 增量日志与桌面通知 /
  功能开关持久化 / browser_worker 历史写入 / 页面级深度嗅探 POC（注入、脚本、
  报告入队、MediaRecorder 上传、白名单与开关）。
"""
import json
import os
import urllib.parse
from types import SimpleNamespace

import pytest

import app_core as core
import browser_addon as ba
import browser_worker as bw


# ======================================================================
# 辅助
# ======================================================================
def _write(path, data, binary=False):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    if binary:
        with open(str(path), "wb") as f:
            f.write(data if isinstance(data, (bytes, bytearray)) else str(data).encode("utf-8"))
    else:
        # newline="" 保持与真实写入一致（Windows 下不把 \n 额外转成 \r\n）
        with open(str(path), "w", encoding="utf-8", newline="") as f:
            f.write(data)


class FakeHeaders(dict):
    def get(self, key, default=None):
        if key in self:
            return self[key]
        low = str(key).lower()
        for k, v in self.items():
            if str(k).lower() == low:
                return v
        return default


def _ci_get(headers, key, default=None):
    return FakeHeaders(headers or {}).get(key, default)


def _flow(url, *, method="GET", status=200, headers=None, body=b"", req_headers=None, req_body=b""):
    u = urllib.parse.urlparse(url)
    req = SimpleNamespace(
        host=u.hostname or "", path=(u.path or "/") + (("?" + u.query) if u.query else ""),
        pretty_url=url, url=url, headers=FakeHeaders(req_headers or {}),
        content=req_body if isinstance(req_body, (bytes, bytearray)) else str(req_body).encode("utf-8"),
        method=method,
    )
    resp = None
    if status is not None:
        resp = SimpleNamespace(status_code=status, headers=FakeHeaders(headers or {}), content=body)
    return SimpleNamespace(request=req, response=resp, metadata={})


@pytest.fixture(autouse=True)
def _reset_state():
    with ba._LOCK:
        ba._QUEUED.clear()
        ba._QUEUED_AT.clear()
        ba._PAGE_SEEN.clear()
        ba._FAILED_KEYS.clear()
        if hasattr(ba, "_LAST_SITE_PAGE"):
            ba._LAST_SITE_PAGE.clear()
    ba._TLS_RULES_CACHE["key"] = "init"
    ba._TLS_RULES_CACHE["rules"] = None
    ba._TLS_RULES_CACHE["logged"] = {}
    ba._DEEP_SNIFF_CACHE["key"] = "init"
    ba._DEEP_SNIFF_CACHE["rules"] = None
    ba._DEEP_SNIFF_CACHE["logged"] = {}
    ba._DEEP_SNIFF_CACHE["diag"] = {}
    ba._FF_CACHE["mtime"] = "init"
    ba._FF_CACHE["flags"] = {}
    core._RUNTIME_FF_CACHE["key"] = None
    core._RUNTIME_FF_CACHE["flags"] = {}
    for p in (ba.JOBS, ba.AUTOLOG, ba.FEATURE_FLAGS_FILE, ba.DEEP_SNIFF_RULES_FILE,
              os.path.join(ba.ROOT, "download_history.jsonl"), core.FEATURE_FLAGS_FILE,
              os.path.join(ba.OUT, "dummy")):
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:
            pass
    yield


def _jobs():
    if not os.path.isfile(ba.JOBS):
        return []
    with open(ba.JOBS, "r", encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def _events():
    if not os.path.isfile(ba.AUTOLOG):
        return []
    with open(ba.AUTOLOG, "r", encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


# ======================================================================
# 1. 默认开关 / 配置 / 持久化
# ======================================================================
def test_v47_defaults_flags_config_and_validation():
    assert core.APP_VERSION == "5.1.1"
    flags = core.DEFAULT_FEATURE_FLAGS
    for name in ("capture_history", "desktop_notifications", "page_deep_sniff"):
        assert flags.get(name) is True
    d = core.DEFAULT_CONFIG
    assert d["deep_sniff_hosts"] == ""
    assert core.validate_config(dict(d)) == []
    assert core.normalize_deep_sniff_hosts("Example.COM, !v.qq.com, https://x.test/a") == \
        "example.com,!v.qq.com,x.test"
    cfg = dict(d)
    cfg["deep_sniff_hosts"] = "bad host/xx"
    errs = core.validate_config(cfg)
    assert any("嗅探" in e or "sniff" in e.lower() for e in errs)


def test_v47_save_config_writes_deep_sniff_file_and_runtime_flags():
    cfg = dict(core.DEFAULT_CONFIG)
    cfg["deep_sniff_hosts"] = "!v.qq.com, example.org"
    flags = dict(core.DEFAULT_FEATURE_FLAGS)
    flags["capture_history"] = False
    flags["page_deep_sniff"] = False
    cfg["feature_flags"] = flags
    core.save_config(cfg)
    try:
        assert os.path.isfile(core.DEEP_SNIFF_RULES_FILE)
        with open(core.DEEP_SNIFF_RULES_FILE, "r", encoding="utf-8") as f:
            assert f.read().strip() == "!v.qq.com,example.org"
        assert core.runtime_feature_on("capture_history", True) is False
        assert core.runtime_feature_on("page_deep_sniff", True) is False
        # capture_history 关闭时 append_download_history 不写盘
        assert core.append_download_history({"title": "x", "file": ""}) is False
        # 开关热加载：改回开启后能写
        flags["capture_history"] = True
        flags["page_deep_sniff"] = True
        core.save_config(cfg)
        assert core.runtime_feature_on("capture_history", True) is True
        assert ba._deep_sniff_allowed("www.ixigua.com") is True
        assert ba._deep_sniff_allowed("v.qq.com") is False  # !v.qq.com 排除
        assert ba._deep_sniff_allowed("example.org") is True
        assert ba._deep_sniff_allowed("sub.example.org") is True
        assert ba._deep_sniff_allowed("other.example") is False
    finally:
        core.save_config(dict(core.DEFAULT_CONFIG))


# ======================================================================
# 2. 识别记录：规整 / 过滤 / 站点 / 直播回看
# ======================================================================
def test_v47_capture_records_filter_and_sites():
    now = 1_800_000_000.0
    records = [
        {"ts": now - 60, "site": "B站", "title": "老记录没有status", "file": "/v/a.mp4", "bytes": 10, "kind": "web"},
        {"ts": now - 3600, "site": "B站", "title": "直播回看 第一段", "file": "/v/live_part01.mp4", "bytes": 20, "kind": "live", "status": "saved", "url": "https://live.bilibili.com/1?token=x"},
        {"ts": now - 7200, "site": "抖音", "title": "下载失败视频", "file": "", "bytes": 0, "kind": "link", "status": "failed", "err": "403 forbidden"},
        {"ts": now - 9 * 86400, "site": "YouTube", "title": "大文件跳过", "file": "", "bytes": 0, "kind": "link", "status": "skipped"},
        {"ts": now - 50, "site": "B站", "title": "直播回看 第二段", "file": "/v/live_part02.mp4", "bytes": 30, "kind": "live", "status": "saved"},
        "bad-row",
    ]
    rows = core.load_capture_records(limit=50)
    # 直接写入 HISTORY_FILE 验证读取/规整
    _write(core.HISTORY_FILE, "\n".join(json.dumps(r, ensure_ascii=False) for r in records if isinstance(r, dict)) + "\n")
    rows = core.load_capture_records(limit=50)
    assert len(rows) == 5
    assert rows[-1]["status"] == "saved"  # 旧记录缺 status 视为 saved
    assert set(core.capture_record_sites(rows)) == {"B站", "YouTube", "抖音"}
    assert len(core.filter_capture_records(rows, query="失败", now=now)) == 1
    assert len(core.filter_capture_records(rows, kind="live", now=now)) == 2
    assert len(core.filter_capture_records(rows, kind="link", now=now)) == 2
    assert len(core.filter_capture_records(rows, kind="web", now=now)) == 1
    assert len(core.filter_capture_records(rows, status="failed", now=now)) == 1
    assert len(core.filter_capture_records(rows, status="saved", now=now)) == 3
    assert len(core.filter_capture_records(rows, status="skipped", now=now)) == 1
    assert len(core.filter_capture_records(rows, site="b站", now=now)) == 3
    assert len(core.filter_capture_records(rows, days=1, now=now)) == 4
    assert len(core.filter_capture_records(rows, days=7, now=now)) == 4
    assert core.capture_kind_group({"kind": "live"}) == "live"
    assert core.capture_kind_group({"kind": "link"}) == "link"
    assert core.capture_kind_group({}) == "web"


def test_v47_live_replay_parts_group_and_sort():
    now = 1_800_000_000.0
    recs = [
        {"ts": now, "site": "B站", "title": "演出 [part03]", "file": "/out/演出_part03.mp4", "kind": "live", "status": "saved"},
        {"ts": now - 300, "site": "B站", "title": "演出_part01", "file": "/out/演出_part01.mp4", "kind": "live", "status": "saved"},
        {"ts": now - 200, "site": "B站", "title": "演出_part02", "file": "/out/演出_part02.mp4", "kind": "live", "status": "saved"},
        {"ts": now - 100, "site": "抖音", "title": "演出_part04", "file": "/out/其他_part04.mp4", "kind": "live", "status": "saved"},
        {"ts": now - 30, "site": "B站", "title": "另一场", "file": "/out/另一场_part01.mp4", "kind": "live", "status": "saved"},
        {"ts": now - 20, "site": "B站", "title": "演出", "file": "/out/普通视频.mp4", "kind": "web", "status": "saved"},
        {"ts": now - 2 * 86400, "site": "B站", "title": "演出_part09", "file": "/out/演出_part09.mp4", "kind": "live", "status": "saved"},
    ]
    parts = core.live_replay_parts(recs[0], recs)
    assert [os.path.basename(p["file"]) for p in parts] == [
        "演出_part01.mp4", "演出_part02.mp4", "演出_part03.mp4"]
    assert core.live_replay_parts(recs[5], recs) == []
    # 无分段号时按时间排序
    recs2 = [
        {"ts": now, "site": "B站", "title": "直播A", "file": "/out/a.mp4", "kind": "live"},
        {"ts": now - 10, "site": "B站", "title": "直播A", "file": "/out/b.mp4", "kind": "live"},
    ]
    assert [p["file"] for p in core.live_replay_parts(recs2[0], recs2)] == ["/out/b.mp4", "/out/a.mp4"]


# ======================================================================
# 3. 缩略图缓存
# ======================================================================
def test_v47_thumbnail_cache_and_ffmpeg_fallback(tmp_path, monkeypatch):
    vid = tmp_path / "video.mp4"
    vid.write_bytes(b"not-a-real-video")
    cache = str(tmp_path / "thumbs")
    p1 = core.video_thumbnail_path(str(vid), cache_dir=cache)
    p2 = core.video_thumbnail_path(str(vid), cache_dir=cache)
    assert p1 == p2 and p1.endswith(".jpg")
    # 内容/大小变化 → 缓存 key 变化
    vid.write_bytes(b"not-a-real-video-2")
    p3 = core.video_thumbnail_path(str(vid), cache_dir=cache)
    assert p3 != p1
    # 缺少 ffmpeg：返回空串且不抛异常
    monkeypatch.setattr(core, "FFMPEG", str(tmp_path / "missing_ffmpeg.exe"))
    monkeypatch.setattr(core.shutil, "which", lambda *_a, **_k: "")
    assert core.make_video_thumbnail(str(vid), cache_dir=cache) == ""
    # 缓存已有有效 jpg：直接返回缓存，不再调用 ffmpeg
    target = core.video_thumbnail_path(str(vid), cache_dir=cache)
    with open(target, "wb") as f:
        f.write(b"\xff\xd8\xff" + b"0" * 600)
    assert core.make_video_thumbnail(str(vid), cache_dir=cache) == target
    assert core.video_thumbnail_path("", cache_dir=cache)  # 空路径也不崩
    assert core.make_video_thumbnail(str(tmp_path / "nope.mp4"), cache_dir=cache) == ""
    # 自定义 ffmpeg 路径：模拟成功产出 jpg（不依赖真实 ffmpeg 二进制）
    vid.write_bytes(b"another-change")
    calls = {"n": 0}

    def fake_run(cmd, timeout=None, **_kw):
        calls["n"] += 1
        out = cmd[-1]
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        with open(out, "wb") as wf:
            wf.write(b"\xff\xd8\xff" + b"x" * 700)
        return 0, b"", b""

    monkeypatch.setattr(core, "_run_capture", fake_run)
    fake_ff = tmp_path / "ffmpeg.exe"
    fake_ff.write_bytes(b"fake")
    monkeypatch.setattr(core, "FFMPEG", str(fake_ff))
    out_ok = core.make_video_thumbnail(str(vid), ffmpeg_path=str(fake_ff), cache_dir=cache)
    assert out_ok and os.path.isfile(out_ok) and calls["n"] == 1


# ======================================================================
# 4. 增量日志与通知
# ======================================================================
def test_v47_read_autolog_incremental():
    path = os.path.join(ba.ROOT, "auto_log_tmp.jsonl")
    e1 = json.dumps({"event": "saved", "title": "a"}, ensure_ascii=False) + "\n"
    e2 = json.dumps({"event": "browser-saved", "title": "b", "site": "B站"}, ensure_ascii=False) + "\n"
    _write(path, e1)
    off = core.autolog_size(path)
    assert off == len(e1.encode("utf-8"))
    off2, evs = core.read_autolog_since(0, path=path)
    assert off2 == off and [e["title"] for e in evs] == ["a"]
    assert core.read_autolog_since(off2, path=path) == (off2, [])
    # 追加半行：不消费；补全后正常读到
    _write(path, e2[:10], binary=True) if False else None
    with open(path, "ab") as f:
        f.write(e2.encode("utf-8")[:12])
    off3, evs3 = core.read_autolog_since(off2, path=path)
    assert off3 == off2 and evs3 == []
    with open(path, "ab") as f:
        f.write(e2.encode("utf-8")[12:])
    off4, evs4 = core.read_autolog_since(off2, path=path)
    assert [e["title"] for e in evs4] == ["b"] and off4 == os.path.getsize(path)
    # 文件被截断/轮转：从头读
    _write(path, e1)
    off5, evs5 = core.read_autolog_since(off4, path=path)
    assert [e["title"] for e in evs5] == ["a"] and off5 == len(e1.encode("utf-8"))
    # max_bytes 分块：只读到最后一个完整换行
    _write(path, e1 + e2)
    off6, evs6 = core.read_autolog_since(0, path=path, max_bytes=len(e1.encode("utf-8")))
    assert [e["title"] for e in evs6] == ["a"]
    off7, evs7 = core.read_autolog_since(off6, path=path)
    assert [e["title"] for e in evs7] == ["b"]
    # 损坏行跳过，不崩溃
    _write(path, "{bad json\n" + e1)
    off8, evs8 = core.read_autolog_since(0, path=path)
    assert [e["title"] for e in evs8] == ["a"]


def test_v47_notification_for_event_zh_en():
    n = core.notification_for_event({"event": "browser-saved", "title": "视频A", "site": "B站", "bytes": 5 * 1048576})
    assert n["title"] == "视频已保存" and "视频A" in n["body"] and "5.0 MB" in n["body"]
    n = core.notification_for_event({"event": "browser-saved", "title": "直播A", "kind": "live"}, "en")
    assert n["title"] == "Live recording saved"
    n = core.notification_for_event({"event": "browser-live", "title": "直播A", "site": "抖音", "unlimited": True})
    assert "不限时" in n["body"] and n["title"] == "直播开始录制"
    n = core.notification_for_event({"event": "browser-live", "title": "L", "minutes": 30}, "en")
    assert "30 min" in n["body"]
    n = core.notification_for_event({"event": "browser-failed", "title": "X", "err": "403"})
    assert n["title"] == "保存失败" and "403" in n["body"]
    n = core.notification_for_event({"event": "skip-large", "title": "大视频", "err": "超过 1GB"})
    assert n["title"] == "大文件已跳过" and "大视频" in n["body"]
    n = core.notification_for_event({"event": "browser-skip", "title": "大视频", "why": "文件超过 1GB 已跳过"})
    assert n and n["title"] == "大文件已跳过"
    assert core.notification_for_event({"event": "browser-skip", "title": "重复", "why": "重复视频跳过"}) is None
    assert core.notification_for_event({"event": "browser-queued", "title": "x"}) is None
    assert core.notification_for_event(None) is None
    # 日志翻译包含深度嗅探事件
    for ev in ({"event": "deep-sniff-hit", "host": "www.ixigua.com", "kind": "hls", "title": "t"},
               {"event": "deep-sniff-diag", "host": "v.qq.com", "mse": True, "recorder": True, "rtc": True},
               {"event": "deep-sniff-saved", "site": "西瓜", "title": "录屏", "file": "/x.webm"}):
        assert core.translate_event(ev)


# ======================================================================
# 5. browser_worker 历史写入
# ======================================================================
def test_v47_worker_history_append_respects_flag(tmp_path, monkeypatch):
    hp = str(tmp_path / "history.jsonl")
    monkeypatch.setattr(bw, "HISTORY", hp)
    monkeypatch.setattr(bw, "_flag", lambda name: True if name == "capture_history" else False)
    f = tmp_path / "v.mp4"
    f.write_bytes(b"12345")
    bw._history_append("B站", "标题", str(f), "web", "https://x.com/v?token=secret")
    bw._history_append("抖音", "失败任务", "", "link", "https://y.com/v?token=2", "failed", err="403")
    with open(hp, "r", encoding="utf-8") as rf:
        rows = [json.loads(x) for x in rf if x.strip()]
    assert len(rows) == 2
    assert rows[0]["status"] == "saved" and rows[0]["bytes"] == 5 and rows[0]["url"] == "https://x.com/v"
    assert rows[1]["status"] == "failed" and rows[1]["err"] == "403" and rows[1]["file"] == ""
    # 开关关闭：不写入
    monkeypatch.setattr(bw, "_flag", lambda name: False if name == "capture_history" else True)
    bw._history_append("B站", "不会写入", "", "web", "https://x.com/v")
    with open(hp, "r", encoding="utf-8") as rf:
        assert len([x for x in rf if x.strip()]) == 2


# ======================================================================
# 6. 页面级深度嗅探 POC
# ======================================================================
def test_v47_deep_sniff_js_asset_sanity():
    js = ba._DEEP_SNIFF_JS
    assert "__dyDeepSniffLoaded" in js
    assert "</script" not in js.lower()
    assert "MediaSource" in js and "MediaRecorder" in js and "RTCPeerConnection" in js
    assert "XMLHttpRequest" in js and "querySelectorAll" in js
    # 不包含可能破坏页面/泄露的写入操作
    assert "document.write" not in js and "eval(" not in js
    assert "localStorage" not in js and "document.cookie" not in js


def test_v47_deep_sniff_rules_and_flags():
    assert ba._deep_sniff_allowed("www.ixigua.com") is True
    assert ba._deep_sniff_allowed("v.qq.com") is True
    assert ba._deep_sniff_allowed("unknown-site.example") is False
    assert ba._deep_sniff_allowed("localhost") is False
    assert ba._deep_sniff_allowed("127.0.0.1") is False
    _write(ba.DEEP_SNIFF_RULES_FILE, "!v.qq.com\nexample.org\n*.custom.test")
    ba._DEEP_SNIFF_CACHE["key"] = "init"
    assert ba._deep_sniff_allowed("v.qq.com") is False
    assert ba._deep_sniff_allowed("www.iqiyi.com") is True
    assert ba._deep_sniff_allowed("example.org") is True
    assert ba._deep_sniff_allowed("a.custom.test") is True
    # 关闭总开关 → 全部不允许
    _write(ba.FEATURE_FLAGS_FILE, json.dumps({"feature_flags": {"page_deep_sniff": False}}))
    ba._FF_CACHE["mtime"] = "init"
    assert ba._deep_sniff_allowed("www.ixigua.com") is False
    assert ba._deep_sniff_allowed("example.org") is False
    _write(ba.FEATURE_FLAGS_FILE, json.dumps({"feature_flags": {"page_deep_sniff": True}}))
    ba._FF_CACHE["mtime"] = "init"
    assert ba._deep_sniff_allowed("www.ixigua.com") is True


def test_v47_deep_sniff_inject_variants():
    url = "https://www.ixigua.com/123456"
    html = b"<html><head><title>t</title></head><body><h1>hi</h1></body></html>"
    flow = _flow(url, headers={"content-type": "text/html; charset=utf-8"}, body=html,
                 req_headers={"sec-fetch-dest": "document"})
    assert ba._deep_sniff_inject(flow, url) is True
    new_body = flow.response.content
    assert new_body.count(b"/__dy_deep_sniff.js") == 1
    idx_tag = new_body.index(b"/__dy_deep_sniff.js")
    idx_body = new_body.rindex(b"</body>")
    assert idx_tag < idx_body and new_body.startswith(html[:html.index(b"<h1>")])
    assert flow.metadata.get("dy_deep_sniff_injected") is True
    # 二次注入幂等
    assert ba._deep_sniff_inject(flow, url) is False
    # 非白名单站点不注入
    url2 = "https://example.com/v"
    flow2 = _flow(url2, headers={"content-type": "text/html"}, body=html,
                  req_headers={"sec-fetch-dest": "document"})
    assert ba._deep_sniff_inject(flow2, url2) is False
    assert flow2.response.content == html
    # GBK 页面：字节级插入不破坏中文编码
    gbk = "<html><body>中文内容</body></html>".encode("gbk")
    flow3 = _flow("https://www.iqiyi.com/v_1.html", headers={"content-type": "text/html"}, body=gbk,
                  req_headers={"sec-fetch-dest": "document"})
    assert ba._deep_sniff_inject(flow3, "https://www.iqiyi.com/v_1.html") is True
    assert "中文内容".encode("gbk") in flow3.response.content
    # CSP nonce 复用
    flow4 = _flow("https://www.youku.com/v", headers={"content-type": "text/html",
                 "content-security-policy": "script-src 'nonce-abc123' 'self'"}, body=html,
                  req_headers={"sec-fetch-dest": "document"})
    assert ba._deep_sniff_inject(flow4, "https://www.youku.com/v") is True
    assert b'nonce="abc123"' in flow4.response.content
    # strict-dynamic 且无 nonce：放弃注入，避免被浏览器拦截/破坏 CSP
    flow5 = _flow("https://www.youku.com/v", headers={"content-type": "text/html",
                 "content-security-policy": "script-src 'strict-dynamic' 'self'"}, body=html,
                  req_headers={"sec-fetch-dest": "document"})
    assert ba._deep_sniff_inject(flow5, "https://www.youku.com/v") is False
    assert flow5.response.content == html
    # 压缩响应（Content-Encoding 非 identity）不注入
    flow6 = _flow("https://www.youku.com/v", headers={"content-type": "text/html", "content-encoding": "gzip"},
                  body=html, req_headers={"sec-fetch-dest": "document"})
    assert ba._deep_sniff_inject(flow6, "https://www.youku.com/v") is False
    # 非 document 的 HTML（如 XHR 片段）不注入
    flow7 = _flow("https://www.youku.com/v", headers={"content-type": "text/html"}, body=html,
                  req_headers={"sec-fetch-dest": "empty"})
    assert ba._deep_sniff_inject(flow7, "https://www.youku.com/v") is False
    # 无 </body> 时追加到末尾
    flow8 = _flow("https://www.mgtv.com/v", headers={"content-type": "text/html"}, body=b"<p>x</p>",
                  req_headers={"sec-fetch-dest": "document"})
    assert ba._deep_sniff_inject(flow8, "https://www.mgtv.com/v") is True
    assert flow8.response.content.endswith(b"</script>")


def test_v47_deep_sniff_route_js_and_report():
    addon = ba.BrowserCapture()
    # 1) JS 资源路由：命中白名单 → 合成 200 JS，不打到站点
    url = "https://www.ixigua.com/__dy_deep_sniff.js?v=1"
    flow = _flow(url, status=None, req_headers={"sec-fetch-dest": "script", "sec-fetch-mode": "no-cors"})
    addon.request(flow)
    assert flow.response is not None and flow.response.status_code == 200
    assert b"__dyDeepSniffLoaded" in flow.response.content
    assert flow.metadata.get("dy_synth") is True
    assert _ci_get(flow.response.headers, "content-type").startswith("application/javascript")
    # 合成响应绝不进入正常媒体处理（response 钩子直接 return）
    called = {"n": 0}
    orig_direct = ba._handle_direct_media
    ba._handle_direct_media = lambda *a, **k: called.__setitem__("n", called["n"] + 1)
    try:
        addon.response(flow)
    finally:
        ba._handle_direct_media = orig_direct
    assert called["n"] == 0
    # 2) 非白名单站点：不接管，响应为空
    flow2 = _flow("https://example.com/__dy_deep_sniff.js", status=None, req_headers={"sec-fetch-dest": "script"})
    addon.request(flow2)
    assert flow2.response is None
    # 3) 上报路由：合法媒体 URL 入队 + 诊断日志
    payload = {
        "page": "https://www.ixigua.com/deep-test-page",
        "title": "测试视频",
        "signals": {"mse": True, "mseMime": "video/mp4; codecs=avc1", "mediaRecorder": True, "rtc": True, "rtcInfo": "createOffer"},
        "urls": [
            {"url": "https://v3.example-cdn.com/live/master.m3u8?id=1&quality=hd", "via": "fetch"},
            {"url": "https://v3.example-cdn.com/video.mp4", "via": "video"},
            "not-a-url",
            "https://v3.example-cdn.com/poster.jpg",
            "https://doubleclick.net/ad/x.mp4",  # 广告跳过
        ],
    }
    rep_url = "https://www.ixigua.com/__dy_deep_report"
    flow3 = _flow(rep_url, status=None, method="POST", req_body=json.dumps(payload).encode("utf-8"),
                  req_headers={"sec-fetch-dest": "empty", "sec-fetch-mode": "cors",
                               "content-type": "application/json", "cookie": "sid=1",
                               "user-agent": "Mozilla/5.0 Chrome/120"})
    addon.request(flow3)
    assert flow3.response is not None and flow3.response.status_code == 200
    assert json.loads(flow3.response.content.decode("utf-8"))["accepted"] == 2
    jobs = _jobs()
    assert len(jobs) == 2
    by_url = {j["url"]: j for j in jobs}
    hls_job = by_url["https://v3.example-cdn.com/live/master.m3u8?id=1&quality=hd"]
    assert hls_job["key"].startswith("deep:") and hls_job["kind"] == "direct"
    assert hls_job["ext"] == ".m3u8" and hls_job["media_type"] == "hls"
    assert hls_job["headers"]["referer"] == "https://www.ixigua.com/deep-test-page"
    assert hls_job["headers"]["cookie"] == "sid=1"
    assert hls_job["via"] == "deep-sniff"
    assert by_url["https://v3.example-cdn.com/video.mp4"]["media_type"] == "progressive"
    evs = _events()
    names = [e.get("event") for e in evs]
    assert "deep-sniff-hit" in names and "deep-sniff-diag" in names
    # 4) 伪造 page 归属：page 指向其他站点时被忽略，Referer 回落到当前 host
    ba._QUEUED.clear()  # 清去重，允许再次入队同 URL
    payload2 = {"page": "https://evil.example/steal", "title": "x",
                "urls": [{"url": "https://v3.example-cdn.com/other.m3u8", "via": "fetch"}]}
    flow4 = _flow(rep_url, status=None, method="POST", req_body=json.dumps(payload2).encode("utf-8"),
                  req_headers={"sec-fetch-dest": "empty", "content-type": "application/json"})
    addon.request(flow4)
    assert flow4.response.status_code == 200
    newjobs = [j for j in _jobs() if j["url"].endswith("other.m3u8")]
    assert len(newjobs) == 1
    assert newjobs[0]["headers"]["referer"].startswith("https://www.ixigua.com/")
    # 5) 方法错误 → 405；JSON 损坏 → 400；非白名单上报不接管
    flow5 = _flow(rep_url, status=None, method="GET", req_headers={"sec-fetch-dest": "empty"})
    addon.request(flow5)
    assert flow5.response.status_code == 405
    flow6 = _flow(rep_url, status=None, method="POST", req_body=b"{broken", req_headers={"content-type": "application/json"})
    addon.request(flow6)
    assert flow6.response.status_code == 400
    flow7 = _flow("https://example.com/__dy_deep_report", status=None, method="POST", req_body=b"{}",
                  req_headers={"content-type": "application/json"})
    addon.request(flow7)
    assert flow7.response is None


def test_v47_deep_sniff_report_respects_feature_flag():
    addon = ba.BrowserCapture()
    _write(ba.FEATURE_FLAGS_FILE, json.dumps({"feature_flags": {"page_deep_sniff": False}}))
    ba._FF_CACHE["mtime"] = "init"
    flow = _flow("https://www.ixigua.com/__dy_deep_report", status=None, method="POST",
                 req_body=json.dumps({"page": "https://www.ixigua.com/x",
                                      "urls": [{"url": "https://x.com/a.m3u8"}]}).encode("utf-8"),
                 req_headers={"content-type": "application/json"})
    addon.request(flow)
    assert flow.response is None and _jobs() == []


def test_v47_deep_sniff_upload_saves_file_and_history():
    addon = ba.BrowserCapture()
    payload = b"\x1a\x45\xdf\xa3" + b"R" * 4096
    page = "https://www.ixigua.com/video/9988"
    q = urllib.parse.urlencode({"ext": "webm", "page": page, "title": "录屏测试"})
    url = "https://www.ixigua.com/__dy_deep_upload?" + q
    flow = _flow(url, status=None, method="POST", req_body=payload,
                 req_headers={"content-type": "video/webm; codecs=vp9", "cookie": "sid=1",
                              "sec-fetch-dest": "empty"})
    addon.request(flow)
    assert flow.response is not None and flow.response.status_code == 200
    files = [n for n in os.listdir(ba.OUT) if n.startswith("deep_") and n.endswith(".webm")]
    assert len(files) == 1
    fp = os.path.join(ba.OUT, files[0])
    with open(fp, "rb") as rf:
        assert rf.read() == payload
    assert not any(n.endswith(".part") for n in os.listdir(ba.OUT))
    hpath = os.path.join(ba.ROOT, "download_history.jsonl")
    assert os.path.isfile(hpath)
    with open(hpath, "r", encoding="utf-8") as rf:
        rows = [json.loads(x) for x in rf if x.strip()]
    assert len(rows) == 1
    assert rows[0]["status"] == "saved" and rows[0]["bytes"] == len(payload)
    assert rows[0]["title"] == "录屏测试" and rows[0]["file"] == fp
    assert rows[0]["via"] == "deep-sniff-recorder" and rows[0]["url"] == page
    evs = _events()
    assert any(e.get("event") == "deep-sniff-saved" and e.get("file") == fp for e in evs)
    # 类型不合法 → 415，不落盘
    flow2 = _flow("https://www.ixigua.com/__dy_deep_upload?ext=webm", status=None, method="POST", req_body=payload,
                  req_headers={"content-type": "text/plain"})
    addon.request(flow2)
    assert flow2.response.status_code == 415
    # 体积过小 → 400
    flow3 = _flow("https://www.ixigua.com/__dy_deep_upload?ext=webm", status=None, method="POST", req_body=b"tiny",
                  req_headers={"content-type": "video/webm"})
    addon.request(flow3)
    assert flow3.response.status_code == 400
    # 非白名单站点上传不接管
    flow4 = _flow("https://example.com/__dy_deep_upload?ext=webm", status=None, method="POST", req_body=payload,
                  req_headers={"content-type": "video/webm"})
    addon.request(flow4)
    assert flow4.response is None


def test_v47_deep_sniff_upload_respects_capture_history_flag():
    addon = ba.BrowserCapture()
    _write(ba.FEATURE_FLAGS_FILE, json.dumps({"feature_flags": {"capture_history": False}}))
    ba._FF_CACHE["mtime"] = "init"
    payload = b"R" * 2048
    flow = _flow("https://www.ixigua.com/__dy_deep_upload?ext=webm&title=不写记录", status=None, method="POST",
                 req_body=payload, req_headers={"content-type": "video/webm"})
    addon.request(flow)
    assert flow.response.status_code == 200
    assert not os.path.exists(os.path.join(ba.ROOT, "download_history.jsonl"))
    assert len([n for n in os.listdir(ba.OUT) if n.startswith("deep_")]) == 1


# ======================================================================
# 7. GUI 通知轮询解包回归（read_autolog_since 返回 (新 offset, 事件列表)）
# ======================================================================
def test_v47_poll_notifications_offset_first(tmp_path, monkeypatch):
    import douyin_helper as ui
    log = tmp_path / "auto_log.jsonl"
    monkeypatch.setattr(core, "AUTOLOG", str(log))
    line = json.dumps({"event": "browser-saved", "title": "通知解包", "site": "B站",
                       "bytes": 2 * 1048576}, ensure_ascii=False) + "\n"
    log.write_bytes(line.encode("utf-8"))
    calls = []
    fake = SimpleNamespace(
        smoke=False,
        cfg={"feature_flags": {"desktop_notifications": True}},
        _notify_pos=0,
        _show_notification=lambda *a: calls.append(a),
    )
    ui.MainWindow._poll_notifications(fake)
    assert fake._notify_pos == len(line.encode("utf-8"))
    assert len(calls) == 1 and calls[0][0] == "视频已保存" and "通知解包" in calls[0][1]
    # 再次轮询不重复通知
    ui.MainWindow._poll_notifications(fake)
    assert len(calls) == 1


def test_v47_live_skip_and_fail_history_marked_live(tmp_path, monkeypatch):
    hp = str(tmp_path / "history.jsonl")
    monkeypatch.setattr(bw, "HISTORY", hp)
    monkeypatch.setattr(bw, "_flag", lambda name: True)
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    job = {"key": "live:k1", "kind": "page", "url": "https://live.bilibili.com/1",
           "site": "B站", "title": "测试直播"}
    # 直播录制关闭 → skipped 也写历史且归类为 live
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", 0)
    res = bw._process_live_job(job, {})
    assert res["status"] == "skipped"
    # 缺少 ffmpeg → failed 归类为 live
    monkeypatch.setattr(bw, "LIVE_MAX_SECONDS", -1)
    monkeypatch.setattr(bw, "_ffmpeg_path", lambda: "")
    res2 = bw._process_live_job(job, {})
    assert res2["status"] == "failed"
    with open(hp, "r", encoding="utf-8") as rf:
        rows = [json.loads(x) for x in rf if x.strip()]
    assert len(rows) == 2
    assert [r["kind"] for r in rows] == ["live", "live"]
    assert [r["status"] for r in rows] == ["skipped", "failed"]
    assert "关闭" in rows[0]["err"] and "ffmpeg" in rows[1]["err"]


def test_v47_deep_upload_ignores_foreign_page_host(tmp_path, monkeypatch):
    addon = ba.BrowserCapture()
    payload = b"R" * 2048
    q = urllib.parse.urlencode({"ext": "webm", "page": "https://evil.example/steal",
                                "title": "来源校验"})
    flow = _flow("https://www.ixigua.com/__dy_deep_upload?" + q, status=None, method="POST",
                 req_body=payload, req_headers={"content-type": "video/webm"})
    addon.request(flow)
    assert flow.response is not None and flow.response.status_code == 200
    hpath = os.path.join(ba.ROOT, "download_history.jsonl")
    with open(hpath, "r", encoding="utf-8") as rf:
        rows = [json.loads(x) for x in rf if x.strip()]
    assert rows and rows[-1]["status"] == "saved" and rows[-1]["url"] == ""


def test_v47_live_replay_parts_site_isolated_and_empty_base():
    now = 1_800_000_000.0
    recs = [
        {"ts": now, "site": "", "title": "同一场", "file": "/out/a.mp4", "kind": "live"},
        {"ts": now - 5, "site": "B站", "title": "同一场", "file": "/out/b.mp4", "kind": "live"},
        {"ts": now - 10, "site": "", "title": "", "file": "", "kind": "live"},
    ]
    parts = core.live_replay_parts(recs[0], recs)
    assert [p["file"] for p in parts] == ["/out/a.mp4"]
    assert core.live_replay_parts(recs[2], recs) == []