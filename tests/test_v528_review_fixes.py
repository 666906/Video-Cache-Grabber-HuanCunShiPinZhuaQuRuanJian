# -*- coding: utf-8 -*-
"""v5.2.8 外部审查修复回归：统一下载记录页（F1/F2/F3/F4/F5/F6/F7/F8、b23.tv、多历史、僵尸任务）。"""
import csv
import json
import os
import time

import app_core as core
import download_center as dc


def _write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _append_jsonl(path, row):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _touch(path, data=b"x" * 64):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def test_b23_tv_and_site_aliases_merge_into_bilibili():
    assert dc._canon_site("b23.tv") == "哔哩哔哩"
    assert dc._canon_site("B23.TV") == "哔哩哔哩"
    assert dc._canon_site("bili2233.cn") == "哔哩哔哩"
    assert dc._canon_site("B站") == "哔哩哔哩"
    assert dc._canon_site("bilibili") == "哔哩哔哩"
    assert dc._infer_site("https://b23.tv/abc") == "哔哩哔哩"
    rows = dc.build_hub_rows(tasks=[
        {"id": "t1", "source": "link", "status": "failed", "url": "https://b23.tv/xyz", "site": "b23.tv", "title": "短链"},
    ])
    assert rows[0]["site"] == "哔哩哔哩", rows[0]["site"]


def test_f1_same_file_multiple_tasks_collapse_to_one_row(tmp_path):
    f = _touch(str(tmp_path / "same.mp4"))
    now = time.time()
    tasks = [
        {"id": "t-saved", "source": "link", "status": "saved", "file": f, "title": "同文件已保存",
         "site": "抖音", "bytes": 64, "ts": now - 100, "finished": now - 50, "updated": now},
        {"id": "t-failed", "source": "deep", "status": "failed", "file": f, "title": "同文件失败任务",
         "site": "微博", "err": "超时", "ts": now - 200, "updated": now - 10},
        {"id": "t-cancelled", "source": "auto", "status": "cancelled", "file": f, "err": "已取消",
         "ts": now - 300, "updated": now - 5},
    ]
    rows = dc.build_hub_rows(tasks=tasks, saved_files=[
        {"path": f, "size": 64, "mtime": now, "title": "", "dir_role": "save"},
    ])
    fr = [r for r in rows if r.get("file") == f]
    assert len(fr) == 1, rows
    row = fr[0]
    assert row["status"] == "saved" and row["method"] == dc.METHOD_LINK
    assert row["has_task"] and row["has_file"] and row["exists"]
    assert set(row["task_ids"]) == {"t-saved", "t-failed", "t-cancelled"}
    assert row["task_id"] == "t-saved"
    assert "超时" not in (row.get("detail") or "") and row["err"] == ""
    # 同文件任务即使没有本地文件（尚未落盘）也只能一行
    rows2 = dc.build_hub_rows(tasks=[
        {"id": "a", "source": "auto", "status": "failed", "file": str(tmp_path / "nofile.mp4"), "err": "x1", "updated": now},
        {"id": "b", "source": "auto", "status": "downloading", "file": str(tmp_path / "nofile.mp4"),
         "progress": 10, "updated": now},
    ])
    assert len(rows2) == 1 and rows2[0]["status"] == "downloading"
    assert set(rows2[0]["task_ids"]) == {"a", "b"}


def test_f2_failed_task_does_not_override_saved_record_or_existing_file(tmp_path):
    f = _touch(str(tmp_path / "exists.mp4"), b"y" * 80)
    now = time.time()
    rec = {"ts": now - 20, "site": "哔哩哔哩", "title": "真正的已保存记录", "kind": "link",
           "status": "saved", "file": f, "url": "https://www.bilibili.com/video/BV1ok", "source": "link",
           "bytes": 80}
    task = {"id": "t-old-fail", "source": "link", "status": "failed", "file": f,
            "title": "后来失败的任务", "err": "403 超时", "url": "https://www.bilibili.com/video/BV1ok",
            "updated": now + 100}
    rows = dc.build_hub_rows(
        tasks=[task], records=[rec],
        saved_files=[{"path": f, "size": 80, "mtime": now, "title": "", "dir_role": "save"}],
    )
    fr = [r for r in rows if r.get("file") == f]
    assert len(fr) == 1, rows
    row = fr[0]
    assert row["status"] == "saved", row
    assert row["exists"] is True and row["has_file"] is True
    assert row["err"] == "" and "403" not in (row.get("detail") or "")
    assert row["has_task"] is True and row["has_record"] is True
    assert "t-old-fail" in row["task_ids"] and row["history_key"]
    assert row["method"] == dc.METHOD_LINK
    assert row["title"] == "真正的已保存记录"
    # 只有失败任务 + 文件真实存在（无历史记录）：仍显示已保存，可播放，不显示失败
    rows2 = dc.build_hub_rows(tasks=[dict(task, id="t-only-fail", title="失败任务")], saved_files=[
        {"path": f, "size": 80, "mtime": now, "title": "", "dir_role": "save"},
    ])
    assert len(rows2) == 1
    r2 = rows2[0]
    assert r2["status"] == "saved" and r2["exists"] and r2["err"] == "" and r2["method"] == dc.METHOD_LINK
    assert r2["has_task"] and r2["has_file"] and r2["task_id"] == "t-only-fail"


def test_multiple_history_records_same_file_all_tracked_and_removable(tmp_path):
    f = _touch(str(tmp_path / "multi_hist.mp4"), b"z" * 50)
    now = time.time()
    recs = [
        {"ts": now - 30, "site": "抖音", "title": "第一条保存", "kind": "link", "status": "saved",
         "file": f, "url": "https://www.douyin.com/video/1", "source": "link", "bytes": 50},
        {"ts": now - 20, "site": "抖音", "title": "第二条保存", "kind": "link", "status": "saved",
         "file": f, "url": "https://www.douyin.com/video/2", "source": "link", "bytes": 50},
    ]
    # 用同一个 app_core 历史文件验证批量删除键
    hist = tmp_path / "download_history.jsonl"
    _write_jsonl(hist, recs)
    # 模拟 core 的 history key（app_core 用默认 HISTORY_FILE；这里直接用等价键格式）
    keys = [core.capture_record_key(r) for r in recs]
    rows = dc.build_hub_rows(records=recs, saved_files=[
        {"path": f, "size": 50, "mtime": now, "title": "", "dir_role": "save"},
    ])
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "saved" and row["has_record"]
    assert len(row["history_keys"]) == 2 and set(row["history_keys"]) == set(keys)
    assert row["history_key"] in row["history_keys"]
    # 删除其中一个键后仍剩另一条；全部删除后才干净（回归：过去每行只记一个 history_key）
    core.HISTORY_FILE = str(hist)
    try:
        assert core.delete_capture_records([row["history_key"]]) == 1
        recs_left = core.load_capture_records(path=str(hist))
        assert len(recs_left) == 1
        rows_left = dc.build_hub_rows(records=recs_left, saved_files=[
            {"path": f, "size": 50, "mtime": now, "title": "", "dir_role": "save"},
        ])
        assert len(rows_left) == 1 and len(rows_left[0]["history_keys"]) == 1
        assert core.delete_capture_records(row["history_keys"]) == 1
        assert core.load_capture_records(path=str(hist)) == []
    finally:
        core.HISTORY_FILE = core.history_path()


def test_f7_clear_and_remove_suppression_state_and_new_events(tmp_path):
    save = tmp_path / "save"
    save.mkdir()
    f_client = _touch(str(save / "client_old.mp4"), b"a" * 40)
    f_browser = _touch(str(save / "browser_old.mp4"), b"b" * 40)
    log = tmp_path / "auto_log.jsonl"
    now = time.time()
    _write_jsonl(log, [
        {"event": "saved", "site": "抖音", "title": "客户端旧文件", "file": f_client, "bytes": 40, "ts": now - 100},
        {"event": "browser-saved", "site": "B站", "title": "网页旧文件", "file": f_browser, "bytes": 40},
    ])
    saved_json = tmp_path / "saved_aweme.json"
    saved_json.write_text(json.dumps({"111": os.path.basename(f_client)}, ensure_ascii=False), encoding="utf-8")
    state_file = tmp_path / "hub_state.json"
    saved = [
        {"path": f_client, "size": 40, "mtime": now - 90, "title": "", "dir_role": "save"},
        {"path": f_browser, "size": 40, "mtime": now - 80, "title": "", "dir_role": "save"},
    ]
    before = dc.build_hub_rows(saved_files=saved, autolog_path=str(log), saved_json_path=str(saved_json),
                               hub_state_path=str(state_file))
    by = {os.path.basename(r["file"]): r for r in before}
    assert by["client_old.mp4"]["method"] == dc.METHOD_CLIENT
    assert by["browser_old.mp4"]["method"] == dc.METHOD_AUTO
    # 清空记录：已存在的视频全部降为「本地已保存」
    dc.hub_mark_cleared(str(state_file), now=now, files=[f_client, f_browser])
    assert os.path.isfile(state_file)
    after = dc.build_hub_rows(saved_files=saved, autolog_path=str(log), saved_json_path=str(saved_json),
                              hub_state_path=str(state_file))
    by2 = {os.path.basename(r["file"]): r for r in after}
    assert by2["client_old.mp4"]["method"] == dc.METHOD_LOCAL, by2["client_old.mp4"]
    assert by2["browser_old.mp4"]["method"] == dc.METHOD_LOCAL, by2["browser_old.mp4"]
    assert all(r["status"] == "saved" and r["exists"] for r in after)
    # 清空后新保存的文件（事件时间更新 / 文件 mtime 更新）仍应正常标回客户端/网页自动保存
    f_new = _touch(str(save / "client_new.mp4"), b"c" * 40)
    f_new_browser = _touch(str(save / "browser_new.mp4"), b"d" * 40)
    _append_jsonl(log, {"event": "saved", "site": "抖音", "title": "客户端新文件", "file": f_new, "bytes": 40, "ts": now + 5})
    _append_jsonl(log, {"event": "browser-saved", "site": "B站", "title": "网页新文件", "file": f_new_browser, "bytes": 40})
    saved2 = saved + [
        {"path": f_new, "size": 40, "mtime": now + 5, "title": "", "dir_role": "save"},
        {"path": f_new_browser, "size": 40, "mtime": now + 5, "title": "", "dir_role": "save"},
    ]
    after2 = dc.build_hub_rows(saved_files=saved2, autolog_path=str(log), saved_json_path=str(saved_json),
                               hub_state_path=str(state_file))
    by3 = {os.path.basename(r["file"]): r for r in after2}
    assert by3["client_new.mp4"]["method"] == dc.METHOD_CLIENT
    assert by3["browser_new.mp4"]["method"] == dc.METHOD_AUTO
    assert by3["client_old.mp4"]["method"] == dc.METHOD_LOCAL
    # 状态文件损坏时不能抛异常，退化为无抑制
    bad_state = tmp_path / "bad_state.json"
    bad_state.write_text("{not json", encoding="utf-8")
    after_bad = dc.build_hub_rows(saved_files=saved, autolog_path=str(log), saved_json_path=str(saved_json),
                                  hub_state_path=str(bad_state))
    assert {os.path.basename(r["file"]): r["method"] for r in after_bad}["client_old.mp4"] == dc.METHOD_CLIENT
    # 单条移除：按文件签名抑制；文件被改动（mtime/size 变化）后视作新文件恢复分类
    f_rem = _touch(str(save / "removed_one.mp4"), b"e" * 30)
    _append_jsonl(log, {"event": "saved", "site": "抖音", "title": "待移除", "file": f_rem, "bytes": 30, "ts": now + 10})
    sf2 = tmp_path / "hub_state2.json"
    saved_rem = [{"path": f_rem, "size": 30, "mtime": now + 10, "title": "", "dir_role": "save"}]
    r1 = dc.build_hub_rows(saved_files=saved_rem, autolog_path=str(log), hub_state_path=str(sf2))
    assert r1[0]["method"] == dc.METHOD_CLIENT
    dc.hub_mark_files_suppressed(str(sf2), [f_rem])
    r2 = dc.build_hub_rows(saved_files=saved_rem, autolog_path=str(log), hub_state_path=str(sf2))
    assert r2[0]["method"] == dc.METHOD_LOCAL
    time.sleep(0.01)
    _touch(f_rem, b"f" * 99)  # 文件变化
    saved_rem2 = [{"path": f_rem, "size": 99, "mtime": time.time(), "title": "", "dir_role": "save"}]
    r3 = dc.build_hub_rows(saved_files=saved_rem2, autolog_path=str(log), hub_state_path=str(sf2))
    assert r3[0]["method"] == dc.METHOD_CLIENT


def test_csv_export_includes_all_fields_bom_and_localized_headers(tmp_path):
    f = _touch(str(tmp_path / "导出视频.mp4"), b"q" * 12)
    now = time.time()
    rows = dc.build_hub_rows(
        tasks=[{"id": "t1", "source": "link", "status": "failed", "url": "https://example.com/v/1",
                "title": "失败视频", "site": "哔哩哔哩", "err": "超时\n换行", "task_ids": ["t1", "t1b"], "updated": now}],
        records=[{"ts": now - 5, "site": "抖音", "title": "本地文件", "kind": "page", "status": "saved",
                  "file": f, "bytes": 12, "source": "auto"}],
        saved_files=[{"path": f, "size": 12, "mtime": now, "title": "", "dir_role": "save"}],
    )
    out_zh = tmp_path / "hub_zh.csv"
    n = dc.hub_rows_to_csv(str(out_zh), rows, lang="zh")
    assert n == len(rows) == 2
    raw = out_zh.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "must be UTF-8 BOM"
    with open(out_zh, "r", encoding="utf-8-sig", newline="") as fh:
        rd = list(csv.reader(fh))
    assert rd[0] == dc.HUB_CSV_HEADERS_ZH
    assert any("失败视频" in r[5] and "超时" in r[12] and r[10] == "t1" for r in rd[1:])
    assert any(r[5] == "本地文件" and os.path.abspath(f) == r[7] for r in rd[1:])
    out_en = tmp_path / "hub_en.csv"
    assert dc.hub_rows_to_csv(str(out_en), rows, lang="en") == 2
    with open(out_en, "r", encoding="utf-8-sig", newline="") as fh:
        rd2 = list(csv.reader(fh))
    assert rd2[0] == dc.HUB_CSV_HEADERS_EN
    assert any(r[2] in ("Failed", "Saved") for r in rd2[1:])


def test_active_task_sort_ts_stable_when_progress_updates(tmp_path):
    now = time.time()
    t1 = {"id": "t1", "source": "auto", "status": "downloading", "title": "活跃任务",
          "ts": now - 500, "started": now - 500, "updated": now + 999, "progress": 5}
    t2 = {"id": "t2", "source": "link", "status": "failed", "title": "旧失败任务",
          "ts": now - 100, "updated": now - 100, "err": "x"}
    rows1 = dc.build_hub_rows(tasks=[t1, t2])
    r_active = [r for r in rows1 if r["task_id"] == "t1"][0]
    assert abs(r_active["ts"] - (now - 500)) < 1e-6, "progress-updated must not change sort ts"
    t1b = dict(t1, updated=now + 123456, progress=60, bytes=12345)
    rows2 = dc.build_hub_rows(tasks=[t1b, t2])
    assert [r["task_id"] for r in rows1] == [r["task_id"] for r in rows2], "order must stay stable on progress updates"
    # 已完成任务以完成时间为准
    tsaved = {"id": "ts", "source": "link", "status": "saved", "title": "完成", "ts": now - 1000,
              "finished": now - 10, "updated": now}
    rs = dc.build_hub_rows(tasks=[tsaved])[0]
    assert abs(rs["ts"] - (now - 10)) < 1e-6
