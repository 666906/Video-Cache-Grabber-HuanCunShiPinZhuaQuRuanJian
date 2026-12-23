# -*- coding: utf-8 -*-
"""v5.2.7 统一下载记录页：数据聚合、去重、筛选与状态/方式推断回归。"""
import json
import os
import time

import download_center as dc


def _write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _touch(path, data=b"x" * 32):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def test_status_alias_and_groups():
    assert dc.normalize_status("saved") == "saved"
    assert dc.normalize_status("done") == "saved"
    assert dc.normalize_status("completed") == "saved"
    assert dc.normalize_status("recording") == "recording" and dc.status_group("recording") == "active"
    assert dc.normalize_status("weird") == "weird" and dc.status_group("weird") == "other"
    assert dc.status_group("saved") == "saved"
    assert dc.status_group("paused") == "pending"
    assert dc.status_group("failed") == "failed"
    assert dc.status_group("skipped") == "cancelled"
    assert dc.status_label("saved", "zh") == "已保存"
    assert dc.status_label("saved", "en") == "Saved"
    assert dc.method_label(dc.METHOD_CLIENT, "zh") == "客户端自动保存"
    assert dc.method_label(dc.METHOD_AUTO, "en") == "Web auto-save"


def test_read_autolog_index_client_and_browser(tmp_path):
    fa = str(tmp_path / "a.mp4")
    fb = str(tmp_path / "b.mp4")
    fa2 = str(tmp_path / "a2.mp4")
    log = tmp_path / "auto_log.jsonl"
    _write_jsonl(log, [
        {"t": "10:00:00", "event": "saved", "aweme_id": "111", "title": "A", "file": fa, "bytes": 100, "ts": 1000},
        {"t": "10:00:01", "event": "browser-saved", "key": "k1", "kind": "direct", "site": "B站", "title": "B", "file": fb, "bytes": 200},
        {"t": "10:00:02", "event": "browser-progress", "key": "k1", "pct": 0.5},
        {"t": "10:00:03", "event": "saved", "aweme_id": "111", "title": "A2", "file": fa2, "bytes": 120, "ts": 1003},
    ])
    idx = dc.read_autolog_index(str(log))
    na, nb, na2 = dc._norm_path(fa), dc._norm_path(fb), dc._norm_path(fa2)
    assert idx["client_files"][na]["aweme_id"] == "111"
    # 同一 aweme 多次保存：两条保存记录都保留，后写覆盖同名路径
    assert na2 in idx["client_files"] and idx["client_files"][na2]["title"] == "A2"
    assert idx["client_files"][na]["title"] == "A"
    assert idx["browser_files"][nb]["site"] == "B站"
    assert nb not in idx["client_files"]
    # 坏行/空文件/不存在不能抛异常
    bad = tmp_path / "bad.jsonl"
    fc = str(tmp_path / "c.mp4")
    bad.write_text("not-json\n" + json.dumps({"event": "saved", "file": fc, "ts": 5}) + "\n", encoding="utf-8")
    idx2 = dc.read_autolog_index(str(bad))
    assert dc._norm_path(fc) in idx2["client_files"]
    assert dc.read_autolog_index(str(tmp_path / "nope.jsonl"))["client_files"] == {}


def test_saved_aweme_map_tolerates_bad_json(tmp_path):
    p = tmp_path / "saved.json"
    p.write_text(json.dumps({"111": "a.mp4", "222": 123, "": "x.mp4"}), encoding="utf-8")
    assert dc.read_saved_aweme_map(str(p)) == {"a.mp4": "111"}
    p.write_text("{bad", encoding="utf-8")
    assert dc.read_saved_aweme_map(str(p)) == {}
    assert dc.read_saved_aweme_map(str(tmp_path / "missing.json")) == {}


def test_build_rows_merges_task_history_and_local(tmp_path, monkeypatch):
    save_dir = tmp_path / "save"
    link_dir = tmp_path / "link"
    save_dir.mkdir()
    link_dir.mkdir()
    extra = tmp_path / "root" / "sub"
    f_saved = _touch(str(save_dir / "德爷挑战极寒荒野_81504019.mp4"), b"1" * 64)
    f_link = _touch(str(link_dir / "【官方 MV】Never Gonna Give You Up - Rick Astley_BV1GJ411x7h7.mp4"), b"2" * 64)
    f_browser = _touch(str(extra / "某网页视频_abcdef123456.mp4"), b"3" * 64)
    f_live = _touch(str(save_dir / "直播回放_123456.mp4"), b"4" * 64)
    f_orphan = _touch(str(save_dir / "孤儿视频_999999.mp4"), b"5" * 64)
    log = tmp_path / "auto_log.jsonl"
    _write_jsonl(log, [
        {"t": "10:00:00", "event": "saved", "aweme_id": "815", "title": "德爷挑战极寒荒野", "file": f_saved, "bytes": 64, "ts": time.time() - 60},
        {"t": "10:01:00", "event": "browser-saved", "key": "bk", "kind": "direct", "site": "B站", "title": "某网页视频", "file": f_browser, "bytes": 64},
        {"t": "10:02:00", "event": "browser-saved", "key": "lk", "kind": "live", "site": "抖音", "title": "直播回放", "file": f_live, "bytes": 64},
    ])
    saved_json = tmp_path / "saved_aweme.json"
    saved_json.write_text(json.dumps({"815": os.path.basename(f_saved)}, ensure_ascii=False), encoding="utf-8")
    now = time.time()
    tasks = [
        {"id": "t-live", "source": "auto", "site": "抖音", "title": "直播回放", "status": "downloading",
         "progress": 40, "bytes": 4096, "file": f_live, "updated": now},
        {"id": "t-deep", "source": "deep", "site": "微博", "title": "深度视频", "status": "failed",
         "err": "网络超时", "url": "https://weibo.com/tv/show/1", "updated": now},
        {"id": "t-link-fail", "source": "link", "site": "抖音", "title": "失败链接视频", "status": "failed",
         "url": "https://www.douyin.com/video/999", "err": "403", "updated": now},
        {"id": "t-link-wait", "source": "link", "site": "哔哩哔哩", "title": "等待链接视频", "status": "waiting",
         "url": "https://www.bilibili.com/video/BV1xx", "updated": now},
        {"id": "t-bili-wait", "source": "auto", "site": "B站", "title": "手动等待", "status": "waiting", "updated": now},
    ]
    records = [
        {"ts": now - 30, "site": "微博", "title": "过期记录", "kind": "web", "status": "saved",
         "file": str(tmp_path / "missing.mp4"), "url": "https://weibo.com/tv/show/2", "via": "deep-sniff-recorder"},
        {"ts": now - 10, "site": "抖音", "title": os.path.basename(f_link), "kind": "link", "status": "saved",
         "file": f_link, "url": "https://www.douyin.com/video/1", "source": "link"},
    ]
    saved_files = [
        {"path": f_saved, "name": os.path.basename(f_saved), "size": 64, "mtime": now, "title": "德爷挑战极寒荒野", "dir_role": "save"},
        {"path": f_link, "name": os.path.basename(f_link), "size": 64, "mtime": now, "title": "", "dir_role": "link"},
        {"path": f_browser, "name": os.path.basename(f_browser), "size": 64, "mtime": now, "title": "", "dir_role": "link"},
        {"path": f_live, "name": os.path.basename(f_live), "size": 64, "mtime": now, "title": "直播回放", "dir_role": "save"},
        {"path": f_orphan, "name": os.path.basename(f_orphan), "size": 64, "mtime": now, "title": "", "dir_role": "save"},
        # 同一文件重复出现（save_dir 与 link_dir 相同时）只能保留一行
        {"path": f_saved, "name": os.path.basename(f_saved), "size": 64, "mtime": now, "title": "", "dir_role": "link"},
    ]
    rows = dc.build_hub_rows(tasks=tasks, records=records, saved_files=saved_files,
                             autolog_path=str(log), saved_json_path=str(saved_json))
    keys = [r["key"] for r in rows]
    assert len(keys) == len(set(keys)), "key duplicated"
    paths = [r["file"].lower() for r in rows if r.get("file")]
    assert len(paths) == len(set(paths)), "same file appears twice"

    by_file = {os.path.basename(r["file"]): r for r in rows if r.get("file")}
    saved_row = by_file[os.path.basename(f_saved)]
    assert saved_row["method"] == dc.METHOD_CLIENT and saved_row["status"] == "saved"
    assert saved_row["title"] == "德爷挑战极寒荒野" and saved_row["site"] == "抖音"
    live_row = by_file[os.path.basename(f_live)]
    assert live_row["method"] == dc.METHOD_LIVE and live_row["status"] == "downloading"
    assert live_row["has_task"] is True and live_row["progress"] == 40
    link_row = by_file[os.path.basename(f_link)]
    assert link_row["method"] == dc.METHOD_LINK and link_row["title"].startswith("【官方 MV】")
    assert link_row["has_record"] is True and link_row["history_key"]
    browser_row = by_file[os.path.basename(f_browser)]
    assert browser_row["method"] == dc.METHOD_AUTO and browser_row["site"] == "哔哩哔哩"
    orphan = by_file[os.path.basename(f_orphan)]
    assert orphan["method"] == dc.METHOD_LOCAL and orphan["status"] == "saved"
    assert orphan["history_key"] == "" and orphan["task_id"] == ""

    by_title = {r["title"]: r for r in rows}
    deep = by_title["深度视频"]
    assert deep["method"] == dc.METHOD_DEEP and deep["status"] == "failed" and deep["err"] == "网络超时"
    link_fail = by_title["失败链接视频"]
    assert link_fail["method"] == dc.METHOD_LINK and link_fail["status"] == "failed"
    bili_wait = by_title["手动等待"]
    assert bili_wait["site"] == "哔哩哔哩", "site alias should be canonical"
    missing_rec = by_title["过期记录"]
    assert missing_rec["method"] == dc.METHOD_DEEP and missing_rec["exists"] is False

    summary = dc.summarize(rows)
    assert summary["total"] == len(rows)
    assert summary["saved"] + summary["active"] + summary["pending"] + summary["failed"] + summary["cancelled"] == len(rows)
    assert summary["failed"] >= 2 and summary["pending"] >= 2


def test_filters_and_sorting():
    now = time.time()
    rows = [
        {"key": "1", "ts": now - 10, "status": "saved", "method": dc.METHOD_CLIENT, "site": "抖音", "title": "A 视频", "file": "a.mp4", "size": 10},
        {"key": "2", "ts": now - 400000, "status": "failed", "method": dc.METHOD_LINK, "site": "哔哩哔哩", "title": "B 视频", "file": "b.mp4", "size": 20, "err": "403 超时"},
        {"key": "3", "ts": 0, "status": "saved", "method": dc.METHOD_LOCAL, "site": "抖音", "title": "本地老文件", "file": "c.mp4", "size": 30},
    ]
    assert [r["key"] for r in dc.filter_rows(rows, query="抖音")] == ["1", "3"]
    assert [r["key"] for r in dc.filter_rows(rows, query="403")] == ["2"]
    assert [r["key"] for r in dc.filter_rows(rows, status="failed")] == ["2"]
    assert [r["key"] for r in dc.filter_rows(rows, status="cancelled")] == []
    assert {r["key"] for r in dc.filter_rows(rows, status="saved")} == {"1", "3"}
    assert [r["key"] for r in dc.filter_rows(rows, method=dc.METHOD_LINK)] == ["2"]
    assert [r["key"] for r in dc.filter_rows(rows, site="哔哩哔哩")] == ["2"]
    # 有明确时间戳的旧记录（约 4.6 天前）在 days=1 被排除、days=30 保留；
    # 无时间戳（ts=0）的本地老文件不因“最近 N 天”凭空消失
    assert {r["key"] for r in dc.filter_rows(rows, days=1)} == {"1", "3"}
    assert sorted(r["key"] for r in dc.filter_rows(rows, days=0)) == ["1", "2", "3"]
    assert {x["key"] for x in dc.filter_rows(rows, days=30)} == {"1", "2", "3"}
    # 默认按时间倒序，且不会修改原列表
    ordered = dc.filter_rows(rows)
    assert [x["key"] for x in ordered] == ["1", "2", "3"]
    assert [x["key"] for x in rows] == ["1", "2", "3"]


def test_build_rows_survives_missing_inputs():
    rows = dc.build_hub_rows(tasks=None, records=None, saved_files=None,
                             autolog_path="Z:/no/such/log.jsonl", saved_json_path="Z:/no/such/saved.json")
    assert rows == []
    assert dc.summarize(rows)["total"] == 0
def test_autolog_cache_invalidates_on_append(tmp_path):
    log = tmp_path / "auto_log.jsonl"
    f1 = tmp_path / "a.mp4"
    f2 = tmp_path / "b.mp4"
    f1.write_bytes(b"x")
    f2.write_bytes(b"y")
    log.write_text('{"event":"saved","file":"%s","site":"抖音","ts":1}\n' % str(f1).replace("\\", "\\\\"), encoding="utf-8")
    first = dc.read_autolog_index(str(log), use_cache=True)
    assert len(first["client_files"]) == 1
    with log.open("a", encoding="utf-8") as fh:
        fh.write('{"event":"saved","file":"%s","site":"抖音","ts":2}\n' % str(f2).replace("\\", "\\\\"))
    second = dc.read_autolog_index(str(log), use_cache=True)
    assert len(second["client_files"]) == 2
    assert second is not first
