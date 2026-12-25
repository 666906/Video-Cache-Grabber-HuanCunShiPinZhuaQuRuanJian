# -*- coding: utf-8 -*-
"""v5.2.8 审查修复离屏 GUI 回归：
F1/F2 同文件去重与失败不覆盖已保存、多历史一次移除、F3 滚动保持、F4 重试不重复入队、
F5 未开自动保存不误导弹窗、F6 下载记录页导出 CSV、F7 清空/移除后本地方式、F8 大库增量刷新性能、
启动僵尸任务/链接队列对账。
"""
import csv
import json
import os
import sys
import tempfile
import threading
import time

ROOT = tempfile.mkdtemp(prefix="vcg_v528_review_gui_")
CAP = os.path.join(ROOT, "capture")
SAVE = os.path.join(ROOT, "save")
LINK = os.path.join(ROOT, "link")
for d in (CAP, SAVE, LINK, os.path.join(ROOT, "out"), os.path.join(ROOT, "data")):
    os.makedirs(d, exist_ok=True)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["DY_DATA_DIR"] = os.path.join(ROOT, "data")
os.environ["DY_CAPTURE_ROOT"] = CAP
os.environ["DY_OUT_DIR"] = os.path.join(ROOT, "out")
os.environ["DY_ACCOUNT_PROFILES_FILE"] = os.path.join(CAP, "accounts.json")
os.environ["DY_LINK_FORMAT"] = "h264"
os.environ["DY_CAPTURE_MODE"] = "normal"
os.environ["DY_LIVE_MAX_SECONDS"] = "-1"
os.environ["DY_BILI_CAPTURE"] = "0"
os.environ["DY_DOUYIN_CAPTURE"] = "0"
os.environ["DY_SMOKE"] = "1"

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PySide6.QtCore import QItemSelectionModel  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton  # noqa: E402

import app_core as core  # noqa: E402
import automation as auto  # noqa: E402
import task_store  # noqa: E402
import download_center as dc  # noqa: E402
import douyin_helper as ui  # noqa: E402

now = time.time()


def touch(path, data=b"fake-video" * 8):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def append_history(rec):
    with open(core.HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def append_log(ev):
    with open(core.AUTOLOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")


cfg = core.load_config()
cfg["save_dir"] = SAVE
cfg["link_dir"] = LINK
cfg["language"] = "zh"
cfg["capture_history"] = True
cfg["task_center"] = True
cfg["record_management"] = True
cfg["auto_resume_failed"] = False
core.save_config(cfg)
core.make_video_thumbnail = lambda path: ""

app = QApplication(sys.argv[:1])
ui.set_language("zh")
win = ui.MainWindow(smoke=True)
win.resize(1280, 860)
win.show()
win.tabs.setCurrentWidget(win.page_downloads)
app.processEvents()

_dialog_answers = {"question": QMessageBox.Yes}
_info_calls = []
_warn_calls = []
_QMessage_box_info = QMessageBox.information


def _fake_info(parent, title, text, *a, **k):
    _info_calls.append((str(title), str(text)))
    return QMessageBox.Ok


def _fake_warn(parent, title, text, *a, **k):
    _warn_calls.append((str(title), str(text)))
    return QMessageBox.Ok


QMessageBox.question = staticmethod(lambda *a, **k: _dialog_answers["question"])
QMessageBox.information = staticmethod(_fake_info)
QMessageBox.warning = staticmethod(_fake_warn)
QMessageBox.critical = staticmethod(_fake_warn)

_set_msg_calls = []
_orig_set_msg = win.set_msg


def _capture_set_msg(text, ok=True):
    _set_msg_calls.append((str(text), bool(ok)))
    return _orig_set_msg(text, ok=ok)


win.set_msg = _capture_set_msg
win._auto_save_running = lambda: True


def items():
    return [win.tree_hub.topLevelItem(i) for i in range(win.tree_hub.topLevelItemCount())]


def item_by_title(part):
    for it in items():
        if part in it.text(5):
            return it
    return None


def select_only(it):
    sm = win.tree_hub.selectionModel()
    sm.select(win.tree_hub.indexFromItem(it), QItemSelectionModel.ClearAndSelect)
    app.processEvents()


def reset_filters():
    for w in (win.cmb_hub_status, win.cmb_hub_method, win.cmb_hub_site, win.cmb_hub_days):
        w.blockSignals(True)
        w.setCurrentIndex(0)
        w.blockSignals(False)
    win.edt_hub_query.blockSignals(True)
    win.edt_hub_query.setText("")
    win.edt_hub_query.blockSignals(False)
    win._on_hub_filter_changed()
    app.processEvents()


def refresh():
    win.refresh_downloads(force=True)
    app.processEvents()


# ---------------- A. F1 / F2：同文件多任务合成一行；失败任务不覆盖已保存记录 ----------------
f_same = touch(os.path.join(SAVE, "同一文件_111111.mp4"), b"s" * 100)
task_store.update_task("t-same-1", source="link", kind="link", status="saved", file=f_same, bytes=100,
                       site="抖音", title="同文件任务一", url="https://www.douyin.com/video/111",
                       ts=now - 50, finished=now - 20, updated=now)
task_store.update_task("t-same-2", source="deep", kind="direct", status="failed", file=f_same,
                       title="同文件失败任务", err="超时", ts=now - 60, updated=now + 5)
f_over = touch(os.path.join(SAVE, "失败也存在的文件_222222.mp4"), b"o" * 100)
task_store.update_task("t-fail-over", source="link", kind="link", status="failed", file=f_over,
                       title="后来失败的任务", err="403 超时", url="https://www.bilibili.com/video/BV1ok",
                       ts=now - 40, updated=now + 10)
append_history({"ts": now - 30, "site": "哔哩哔哩", "title": "已保存的历史记录", "kind": "link",
                "status": "saved", "file": f_over, "url": "https://www.bilibili.com/video/BV1ok",
                "source": "link", "bytes": 100})
f_multi = touch(os.path.join(SAVE, "多历史文件_333333.mp4"), b"m" * 60)
append_history({"ts": now - 25, "site": "抖音", "title": "多历史 A", "kind": "link", "status": "saved",
                "file": f_multi, "url": "https://www.douyin.com/video/222", "source": "link", "bytes": 60})
append_history({"ts": now - 15, "site": "抖音", "title": "多历史 B", "kind": "link", "status": "saved",
                "file": f_multi, "url": "https://www.douyin.com/video/223", "source": "link", "bytes": 60})

refresh()
rows_same = [r for r in win._hub_all_rows if r.get("file") == f_same]
assert len(rows_same) == 1, rows_same
rs = rows_same[0]
assert rs["status"] == "saved" and rs["exists"] and rs["has_task"] and rs["has_file"], rs
assert set(rs["task_ids"]) == {"t-same-1", "t-same-2"}, rs["task_ids"]
assert rs["err"] == "" and "超时" not in (rs.get("detail") or ""), rs
assert sum(1 for r in win._hub_all_rows if r.get("file") == f_same) == 1
it_same = item_by_title("同文件任务一")
assert it_same is not None and it_same.text(2) == "已保存"
select_only(it_same)
assert win.btn_hub_remove.isEnabled(), "saved task with existing file should be removable"
assert not win.btn_hub_retry.isEnabled()

rows_over = [r for r in win._hub_all_rows if r.get("file") == f_over]
assert len(rows_over) == 1, rows_over
ro = rows_over[0]
assert ro["status"] == "saved" and ro["exists"] and ro["title"] == "已保存的历史记录", ro
assert ro["has_task"] and ro["has_record"] and ro["task_id"] == "t-fail-over", ro
assert ro["err"] == "" and "403" not in (ro.get("detail") or ""), ro
it_over = item_by_title("已保存的历史记录")
assert it_over is not None and it_over.text(2) == "已保存"
select_only(it_over)
assert win.btn_hub_remove.isEnabled() and not win.btn_hub_retry.isEnabled()
win.remove_selected_hub_rows()
app.processEvents()
assert task_store.get_task("t-fail-over") is None
assert all(r.get("file") != f_over for r in core.load_capture_records(limit=3000))
assert os.path.isfile(f_over), "remove must not delete video file"
row_over_after = [r for r in win._hub_all_rows if r.get("file") == f_over]
assert len(row_over_after) == 1, row_over_after
assert row_over_after[0]["status"] == "saved" and row_over_after[0]["method"] == dc.METHOD_LOCAL, row_over_after[0]
assert not row_over_after[0]["has_task"] and not row_over_after[0]["has_record"]
it_over_after = item_by_title("失败也存在的文件")
assert it_over_after is not None
select_only(it_over_after)
assert not win.btn_hub_remove.isEnabled(), "pure local file must not be removable"
assert win.btn_hub_play.isEnabled()

# ---------------- B. 同一文件多条历史记录：只一行；一次移除全部清理 ----------------
rows_multi = [r for r in win._hub_all_rows if r.get("file") == f_multi]
assert len(rows_multi) == 1, rows_multi
rm = rows_multi[0]
assert rm["status"] == "saved" and rm["has_record"] and len(rm["history_keys"]) == 2, rm
it_multi = item_by_title("多历史")
assert it_multi is not None
select_only(it_multi)
assert win.btn_hub_remove.isEnabled()
win.remove_selected_hub_rows()
app.processEvents()
assert all(r.get("file") != f_multi for r in core.load_capture_records(limit=3000)), "all history rows must be deleted"
assert os.path.isfile(f_multi)
row_multi_after = [r for r in win._hub_all_rows if r.get("file") == f_multi]
assert len(row_multi_after) == 1 and row_multi_after[0]["method"] == dc.METHOD_LOCAL
assert row_multi_after[0]["history_keys"] == [] and not row_multi_after[0]["has_record"]

# ---------------- C. F7：清空记录后旧客户端/网页自动保存显示“本地已保存”；清空后的新保存仍正常分类 ----------------
f_client = touch(os.path.join(SAVE, "客户端保存_444444.mp4"), b"c" * 70)
f_browser = touch(os.path.join(LINK, "网页保存_555555.mp4"), b"b" * 70)
append_log({"t": "10:00:00", "event": "saved", "aweme_id": "815", "title": "客户端保存视频",
            "file": f_client, "bytes": 70, "ts": now - 5})
append_log({"t": "10:00:01", "event": "browser-saved", "key": "bk-old", "kind": "direct", "site": "B站",
            "title": "网页保存视频", "file": f_browser, "bytes": 70})
with open(core.SAVED, "w", encoding="utf-8") as fh:
    json.dump({"815": os.path.basename(f_client)}, fh, ensure_ascii=False)
task_store.update_task("t-cancel-clear", source="auto", status="cancelled", title="可清理取消任务",
                       ts=now - 1, updated=now)
# 缩略图不重复生成：选中有本地视频的行，刷新一次后再次刷新不应重新起线程
f_thumb = touch(os.path.join(SAVE, "缩略图测试_666666.mp4"), b"t" * 80)
task_store.update_task("t-thumb", source="auto", status="saved", file=f_thumb, title="缩略图测试",
                       site="抖音", ts=now - 2, finished=now - 1, updated=now)
refresh()
by_file = {r.get("file"): r for r in win._hub_all_rows}
assert by_file[f_client]["method"] == dc.METHOD_CLIENT, by_file[f_client]
assert by_file[f_browser]["method"] == dc.METHOD_AUTO, by_file[f_browser]
it_client = item_by_title("客户端保存视频")
select_only(it_client)
assert not win.btn_hub_remove.isEnabled(), "auto-save file without task/history is local-only"
_thumb_calls = {"n": 0}


def _count_thumb(path):
    _thumb_calls["n"] += 1
    return ""


core.make_video_thumbnail = _count_thumb
it_thumb = item_by_title("缩略图测试")
select_only(it_thumb)
app.processEvents()
time.sleep(0.08)
app.processEvents()
c1 = _thumb_calls["n"]
assert c1 >= 1, _thumb_calls
refresh()
select_only(item_by_title("缩略图测试")) if win._hub_current_row() is None else None
app.processEvents()
time.sleep(0.05)
app.processEvents()
assert _thumb_calls["n"] == c1, "refresh must not spawn thumbnail worker again for same file"
core.make_video_thumbnail = lambda path: ""

win.clear_hub_records()
app.processEvents()
assert os.path.isfile(f_client) and os.path.isfile(f_browser) and os.path.isfile(f_thumb), "clear must not delete files"
assert "可清理取消任务" not in {r["title"] for r in win._hub_all_rows}
by_file2 = {r.get("file"): r for r in win._hub_all_rows}
assert by_file2[f_client]["method"] == dc.METHOD_LOCAL, by_file2[f_client]
assert by_file2[f_browser]["method"] == dc.METHOD_LOCAL, by_file2[f_browser]
assert by_file2[f_thumb]["method"] == dc.METHOD_LOCAL
assert all(r["status"] == "saved" for r in win._hub_all_rows if r["method"] == dc.METHOD_LOCAL)
assert os.path.isfile(core.HUB_STATE_FILE)
# 清空后新保存的客户端/网页文件仍正常识别
f_client_new = touch(os.path.join(SAVE, "客户端新文件_777777.mp4"), b"n" * 70)
f_browser_new = touch(os.path.join(LINK, "网页新文件_888888.mp4"), b"w" * 70)
append_log({"t": "10:05:00", "event": "saved", "aweme_id": "816", "title": "客户端新文件",
            "file": f_client_new, "bytes": 70, "ts": time.time() + 2})
append_log({"t": "10:05:01", "event": "browser-saved", "key": "bk-new", "kind": "direct", "site": "B站",
            "title": "网页新文件", "file": f_browser_new, "bytes": 70})
refresh()
by_file3 = {r.get("file"): r for r in win._hub_all_rows}
assert by_file3[f_client_new]["method"] == dc.METHOD_CLIENT, by_file3[f_client_new]
assert by_file3[f_browser_new]["method"] == dc.METHOD_AUTO, by_file3[f_browser_new]
assert by_file3[f_client]["method"] == dc.METHOD_LOCAL, by_file3[f_client]

# ---------------- D. b23.tv 站点归并 ----------------
task_store.update_task("t-b23", source="link", kind="link", status="failed", site="b23.tv",
                       url="https://b23.tv/abc123", title="短链视频", ts=now - 3, updated=now)
refresh()
r_b23 = [r for r in win._hub_all_rows if r["task_id"] == "t-b23"][0]
assert r_b23["site"] == "哔哩哔哩", r_b23["site"]

# ---------------- E. F4：重试已在队列中的链接不重复入队；清理旧失败占位 ----------------
rid_dup = task_store.new_run_id()
task_store.update_task("t-live-dup", source="link", kind="link", status="queued",
                       url="https://example.com/dup", title="已在队列链接", run_id=rid_dup,
                       ts=now, updated=now)
task_store.update_task("t-fail-dup", source="link", kind="link", status="failed",
                       url="https://example.com/dup", title="重复链接失败", err="旧失败",
                       ts=now - 1, updated=now)
win._link_queue.clear()
win._link_paused.clear()
win._link_active = None
win.dl_running = False
win._link_queue.append({"seq": 1, "url": "https://example.com/dup", "task_id": "t-live-dup",
                        "run_id": rid_dup, "cancel": threading.Event(), "proc_holder": {},
                        "site": "example.com", "priority": "normal"})
_enq_calls = []
_orig_enq = win._enqueue_link_urls
_orig_enq_jobs = win._enqueue_link_jobs
_orig_pump = win._link_pump
win._enqueue_link_jobs = lambda jobs, **kw: (_enq_calls.extend(
    (j.get("url") for j in (jobs or []))), len(jobs or []))[1]
win._link_pump = lambda: None
try:
    refresh()
    it_dup = item_by_title("重复链接失败")
    assert it_dup is not None
    _info_calls.clear()
    _set_msg_calls.clear()
    select_only(it_dup)
    win.retry_selected_hub_rows()
    app.processEvents()
    assert _enq_calls == [], _enq_calls
    assert len([it for it in win._link_queue if it.get("url") == "https://example.com/dup"]) == 1
    it_fail_dup = task_store.get_task("t-fail-dup")
    assert it_fail_dup is not None, "clicked row must stay (no silent delete)"
    assert it_fail_dup["status"] == "cancelled" and "已在下载队列" in (it_fail_dup.get("detail") or "")
    assert item_by_title("重复链接失败") is not None
    assert task_store.get_task("t-live-dup")["status"] == "queued"
    assert not any("没有可重试" in t for _title, t in _info_calls), _info_calls
finally:
    win._enqueue_link_urls = _orig_enq
    win._enqueue_link_jobs = _orig_enq_jobs
    win._link_pump = _orig_pump

# 直接再测 _enqueue_link_urls 的兜底去重（模拟外部调用）也不应产生第二条同 URL
_n = win._enqueue_link_urls(["https://example.com/dup"], pump=False)
assert _n == 0 and len([it for it in win._link_queue if it.get("url") == "https://example.com/dup"]) == 1

# ---------------- F. F5：未开自动保存点重试失败网页任务，明确提示先开启自动保存，不再弹“没有可重试的记录” ----------------
task_store.update_task("t-deep-off", source="deep", status="failed", title="自动保存关闭重试",
                       url="https://weibo.com/tv/show/off", err="超时", ts=now - 4, updated=now)
refresh()
_sent_cmds = []
_orig_send = task_store.send_command
task_store.send_command = lambda action, task_id="", **kw: (_sent_cmds.append((action, task_id)), "cmd-1")[1]
try:
    win._auto_save_running = lambda: False
    win._hub_worker_snapshot = lambda: (False, False)
    _before_q = [it.get("url") for it in (win._link_queue or [])]
    select_only(item_by_title("自动保存关闭重试"))
    _info_calls.clear()
    _set_msg_calls.clear()
    win.retry_selected_hub_rows()
    app.processEvents()
    assert _sent_cmds == [], _sent_cmds
    _fb_off = win._hub_action_feedback.get(("task", "t-deep-off")) or {}
    assert "开启自动保存" in (_fb_off.get("detail") or ""), _fb_off
    assert "开启自动保存" in (win.lbl_hub_action_msg.text() or ""), win.lbl_hub_action_msg.text()
    assert _before_q == [it.get("url") for it in (win._link_queue or [])], "自动保存任务不应被送入链接队列"
    assert not any("没有可重试" in t for _title, t in _info_calls), _info_calls
finally:
    task_store.send_command = _orig_send
    win._auto_save_running = lambda: True
    win._hub_worker_snapshot = lambda: (True, True)

# ---------------- G. F6：下载记录页有导出按钮，按当前筛选导出 CSV ----------------
assert isinstance(win.btn_hub_export, QPushButton) and win.btn_hub_export.isEnabled()
assert "导出 CSV" in win.btn_hub_export.text()
reset_filters()
win.cmb_hub_method.setCurrentIndex(win.cmb_hub_method.findData(dc.METHOD_LOCAL))
app.processEvents()
_filtered_n = win.tree_hub.topLevelItemCount()
assert _filtered_n >= 3, _filtered_n
assert _filtered_n == len(win._hub_rows)
csv_path = os.path.join(ROOT, "hub_filtered.csv")
n_exp = win.export_hub_csv(path=csv_path)
assert n_exp == _filtered_n, (n_exp, _filtered_n)
with open(csv_path, "rb") as fh:
    raw_csv = fh.read()
assert raw_csv.startswith(b"\xef\xbb\xbf")
with open(csv_path, "r", encoding="utf-8-sig", newline="") as fh:
    rd = list(csv.reader(fh))
assert rd[0] == dc.HUB_CSV_HEADERS_ZH and len(rd) == _filtered_n + 1
assert all(r[1] == "本地已保存" for r in rd[1:]), [r[1] for r in rd[1:]]
assert any(os.path.basename(f_client) in r[7] for r in rd[1:])
# 全量筛选导出（含任务/历史/本地）
reset_filters()
csv_all = os.path.join(ROOT, "hub_all.csv")
n_all = win.export_hub_csv(path=csv_all)
assert n_all == len(win._hub_rows) == win.tree_hub.topLevelItemCount()
# 通过文件对话框路径调用（不传 path）
from PySide6.QtWidgets import QFileDialog  # noqa: E402
csv_dlg = os.path.join(ROOT, "hub_dialog.csv")
_orig_get_save = QFileDialog.getSaveFileName
QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (csv_dlg, "CSV (*.csv)"))
try:
    reset_filters()
    assert win.export_hub_csv() == len(win._hub_rows)
    assert os.path.isfile(csv_dlg)
finally:
    QFileDialog.getSaveFileName = _orig_get_save
# 设置里的旧导出入口也委托到统一导出（不会只导出 6 条任务）
_export_texts = []
_orig_export = win.export_hub_csv
win.export_hub_csv = lambda *a, **k: (_export_texts.append(1), _orig_export(path=csv_all))[1]
try:
    win.export_records_dialog()
    assert len(_export_texts) == 1 and os.path.isfile(csv_all)
finally:
    win.export_hub_csv = _orig_export
reset_filters()

# ---------------- H. F3/F8：大库自动刷新保持列表/详情滚动，不重复重建 ----------------
# 清掉前面场景的数据，构造 1263 条任务的大列表
task_store.clear_tasks()
win._link_queue.clear()
win._link_paused.clear()
win._link_active = None
auto.save_queue([])
reset_filters()
LONG_ERR = "详细错误信息用于测试滚动条保持。" * 220
_ts_base = time.time()
BIG_N = 1263
for i in range(BIG_N):
    if i == 40:
        task_store.update_task("perf-%04d" % i, source="link", kind="link", status="failed",
                               title="性能任务 %04d" % i, url="https://example.com/v/%d" % i,
                               err=LONG_ERR, ts=_ts_base - i * 10, updated=_ts_base - i * 10)
    else:
        task_store.update_task("perf-%04d" % i, source="link", kind="link", status="failed",
                               title="性能任务 %04d" % i, url="https://example.com/v/%d" % i,
                               err="旧失败", ts=_ts_base - i * 10, updated=_ts_base - i * 10)
task_store.update_task("perf-active", source="link", kind="link", status="downloading",
                       title="性能活跃任务", url="https://example.com/active", progress=5,
                       ts=_ts_base + 1000, updated=_ts_base)
t0 = time.perf_counter()
win.refresh_downloads(force=True)
app.processEvents()
first_wall_ms = (time.perf_counter() - t0) * 1000.0
first_internal_ms = float(getattr(win, "_hub_last_refresh_ms", 0.0))
assert win.tree_hub.topLevelItemCount() >= BIG_N, win.tree_hub.topLevelItemCount()

it_scroll = item_by_title("性能任务 0040")
assert it_scroll is not None
select_only(it_scroll)
app.processEvents()
vbar = win.tree_hub.verticalScrollBar()
dbar = win.txt_hub_detail.verticalScrollBar()
vbar.setValue(35)
d_target = max(1, min(85, int(dbar.maximum()) - 5))
assert dbar.maximum() >= 10, dbar.maximum()
dbar.setValue(d_target)
app.processEvents()
assert vbar.value() == 35 and dbar.value() == d_target, (vbar.value(), dbar.value(), vbar.maximum(), dbar.maximum())
v_selected_before = win._hub_current_row().get("task_id")
# 另一条任务进度变化：触发自动刷新，但当前选中行内容不变
task_store.update_task("perf-active", progress=30, bytes=33333, updated=time.time())
t0 = time.perf_counter()
win.refresh_downloads()
app.processEvents()
inc_wall_ms = (time.perf_counter() - t0) * 1000.0
inc_internal_ms = float(getattr(win, "_hub_last_refresh_ms", 0.0))
assert win._hub_current_row() and win._hub_current_row().get("task_id") == v_selected_before
assert vbar.value() == 35, ("list scroll bounced to top", vbar.value())
assert dbar.value() == d_target, ("detail scroll bounced to top", dbar.value())
# 新任务插入顶部（排序变化）：仍需恢复选中与滚动位置，不弹回顶部
task_store.update_task("perf-new-top", source="link", kind="link", status="failed",
                       title="新插入顶部任务", url="https://example.com/new", err="新",
                       ts=time.time() + 9999, updated=time.time())
t0 = time.perf_counter()
win.refresh_downloads()
app.processEvents()
insert_wall_ms = (time.perf_counter() - t0) * 1000.0
assert win._hub_current_row() and win._hub_current_row().get("task_id") == v_selected_before
assert vbar.value() >= 30, ("list scroll lost after reorder", vbar.value())
assert dbar.value() == d_target, ("detail scroll lost after reorder", dbar.value())
# 连续几轮自动刷新耗时（大库不能卡过 900ms 轮询间隔）
_round_times = []
for k in range(3):
    task_store.update_task("perf-active", progress=40 + k * 5, bytes=50000 + k, updated=time.time())
    t0 = time.perf_counter()
    win.refresh_downloads()
    app.processEvents()
    _round_times.append((time.perf_counter() - t0) * 1000.0)
_max_round_ms = max(_round_times)
print("PERF_ROWS=%d first_wall_ms=%.1f first_internal_ms=%.1f inc_wall_ms=%.1f inc_internal_ms=%.1f insert_wall_ms=%.1f rounds=%s" % (
    win.tree_hub.topLevelItemCount(), first_wall_ms, first_internal_ms, inc_wall_ms,
    inc_internal_ms, insert_wall_ms, ["%.1f" % x for x in _round_times]))
assert _max_round_ms < 500.0, ("large hub auto refresh too slow", _round_times)

# 多选跨重排保持：选中两行后顶部插入新任务，两行仍选中且 current 在选中集合内
it_a = item_by_title("性能任务 0040")
it_b = item_by_title("性能任务 0041")
assert it_a is not None and it_b is not None
win.tree_hub.clearSelection()
sm_h = win.tree_hub.selectionModel()
_tree_model = win.tree_hub.model()
sm_h.select(_tree_model.index(win.tree_hub.indexOfTopLevelItem(it_a), 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
sm_h.select(_tree_model.index(win.tree_hub.indexOfTopLevelItem(it_b), 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
win.tree_hub.setCurrentItem(it_a, 0, QItemSelectionModel.NoUpdate)
app.processEvents()
assert len(win._hub_selected_rows()) == 2, len(win._hub_selected_rows())
task_store.update_task("perf-new-top2", source="link", kind="link", status="failed",
                       title="多选顶部任务", url="https://example.com/new2", err="新",
                       ts=time.time() + 99999, updated=time.time())
win.refresh_downloads()
app.processEvents()
_sel_ids = {r.get("task_id") for r in win._hub_selected_rows()}
assert _sel_ids == {"perf-0040", "perf-0041"}, _sel_ids
assert win.tree_hub.currentItem() in win.tree_hub.selectedItems()
assert win._hub_current_row().get("task_id") in {"perf-0040", "perf-0041"}
# 只保留单行选中再进入恢复场景，避免多选详情干扰后续
reset_filters()

# ---------------- I. 启动恢复：非链接僵尸任务纠正；链接队列复用原 task_id、无重复 queued ----------------
task_store.clear_tasks()
win._link_queue.clear()
win._link_paused.clear()
win._link_active = None
auto.save_queue([])
ts_z = time.time()
task_store.update_task("z-auto", source="auto", status="downloading", title="僵尸自动任务", updated=ts_z, ts=ts_z)
task_store.update_task("z-deep-q", source="deep", status="queued", title="僵尸深度排队", updated=ts_z, ts=ts_z)
task_store.update_task("z-pause", source="auto", status="paused", title="保留暂停任务", updated=ts_z, ts=ts_z)
assert win._recover_stale_worker_tasks(True) == 0
assert task_store.get_task("z-auto")["status"] == "downloading"
fixed = win._recover_stale_worker_tasks(False)
assert fixed == 2, fixed
for tid in ("z-auto", "z-deep-q"):
    tt = task_store.get_task(tid)
    assert tt["status"] == "failed" and "中断" in (tt.get("err") or ""), tt
assert task_store.get_task("z-pause")["status"] == "paused"

# 链接队列：r1 在持久化文件且有 queued 任务 -> 复用；r3 只有 DB queued -> 也复用恢复；r2 downloading -> 失败；
# r4 paused -> 暂挂且不进 link_queue.json；r4q queued 与暂挂同 URL -> 重复占位清理；r1dup 重复 queued -> 清理
auto.save_queue([{"url": "https://example.com/r1", "status": "queued", "priority": "normal"}])
rid_r1 = task_store.new_run_id()
rid_r2 = task_store.new_run_id()
rid_r3 = task_store.new_run_id()
rid_r4 = task_store.new_run_id()
rid_r4q = task_store.new_run_id()
rid_r1dup = task_store.new_run_id()
task_store.update_task("z-r1", source="link", kind="link", status="queued", url="https://example.com/r1",
                       title="恢复链接一", run_id=rid_r1, ts=ts_z, updated=ts_z)
task_store.update_task("z-r1dup", source="link", kind="link", status="queued", url="https://example.com/r1",
                       title="重复队列占位", run_id=rid_r1dup, ts=ts_z, updated=ts_z)
task_store.update_task("z-r2", source="link", kind="link", status="downloading", url="https://example.com/r2",
                       title="下载中断链接", run_id=rid_r2, ts=ts_z, updated=ts_z)
task_store.update_task("z-r3", source="link", kind="link", status="queued", url="https://example.com/r3",
                       title="仅任务库排队链接", run_id=rid_r3, ts=ts_z, updated=ts_z)
task_store.update_task("z-r4", source="link", kind="link", status="paused", url="https://example.com/r4",
                       title="暂挂链接四", run_id=rid_r4, ts=ts_z, updated=ts_z)
task_store.update_task("z-r4q", source="link", kind="link", status="queued", url="https://example.com/r4",
                       title="与暂挂同URL的重复排队", run_id=rid_r4q, ts=ts_z, updated=ts_z)
win._restore_link_queue()
app.processEvents()
q_ids = [str(it.get("task_id") or "") for it in win._link_queue]
q_urls = [str(it.get("url") or "") for it in win._link_queue]
assert sorted(q_ids) == ["z-r1", "z-r3"], q_ids
assert len(q_urls) == len(set(q_urls)), q_urls
assert win._link_queue[[i for i, x in enumerate(q_urls) if x == "https://example.com/r1"][0]]["run_id"] == rid_r1
assert task_store.get_task("z-r1")["status"] == "queued"
assert task_store.get_task("z-r3")["status"] == "queued"
assert task_store.get_task("z-r2")["status"] == "failed" and "中断" in (task_store.get_task("z-r2").get("err") or "")
assert task_store.get_task("z-r1dup")["status"] == "cancelled", task_store.get_task("z-r1dup")
assert task_store.get_task("z-r4q")["status"] == "cancelled", task_store.get_task("z-r4q")
assert "z-r4" in win._link_paused and "https://example.com/r4" not in [x.get("url") for x in win._link_queue]
saved_q = auto.load_queue()
assert "https://example.com/r4" not in [x.get("url") for x in saved_q], "paused link must not be persisted as queued"
assert sorted(x.get("url") for x in saved_q) == ["https://example.com/r1", "https://example.com/r3"]
# 任务库里不能再有无法执行的僵尸 queued/downloading/recording 链接行
live_ids = set(q_ids) | {"z-r4"}
for t in task_store.load_tasks(limit=0, source="link"):
    if str(t.get("status") or "").lower() in ("queued", "downloading", "recording"):
        assert t["id"] in live_ids, ("zombie link task", t)
assert task_store.get_task("z-r4")["status"] == "paused"

print("GUI_V528_REVIEW_FIXES_OK f2=ok multi_history=ok clear_local=ok b23=ok retry_dedupe=ok retry_msg=ok export_csv=ok scroll=ok perf=ok recovery=ok")
