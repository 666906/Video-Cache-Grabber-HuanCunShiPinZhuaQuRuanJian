# -*- coding: utf-8 -*-
"""v5.2.8 离屏 GUI 检查：统一下载记录页（任务/记录/已保存/日志）全链路交互。"""
import json
import os
import shutil
import sys
import tempfile
import time
import threading

ROOT = tempfile.mkdtemp(prefix="vcg_v527_gui_")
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
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import app_core as core  # noqa: E402
import task_store  # noqa: E402
import download_center as dc  # noqa: E402
import douyin_helper as ui  # noqa: E402

now = time.time()


def touch(path, data=b"fake-video" * 8):
    with open(path, "wb") as f:
        f.write(data)
    return path


f_client = touch(os.path.join(SAVE, "德爷挑战极寒荒野_81504019.mp4"))
f_live = touch(os.path.join(SAVE, "直播回放_123456.mp4"))
f_orphan = touch(os.path.join(SAVE, "孤儿本地视频_999999.mp4"))
f_browser = touch(os.path.join(LINK, "某网页视频_abcdef123456.mp4"))
f_link = touch(os.path.join(LINK, "【官方 MV】Never Gonna Give You Up - Rick Astley_BV1GJ411x7h7.mp4"))

with open(os.path.join(CAP, "auto_log.jsonl"), "w", encoding="utf-8") as f:
    for ev in [
        {"t": "10:00:00", "event": "saved", "aweme_id": "815", "title": "德爷挑战极寒荒野", "file": f_client, "bytes": 64, "ts": now - 50},
        {"t": "10:01:00", "event": "browser-saved", "key": "bk", "kind": "direct", "site": "B站", "title": "某网页视频", "file": f_browser, "bytes": 64, "secs": 3, "size_text": "0.1 MB"},
        {"t": "10:02:00", "event": "browser-saved", "key": "lk", "kind": "live", "site": "抖音", "title": "直播回放", "file": f_live, "bytes": 64, "secs": 5, "size_text": "0.1 MB"},
        {"t": "10:03:00", "event": "browser-progress", "key": "x", "pct": 0.5},
    ]:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")
with open(os.path.join(CAP, "saved_aweme.json"), "w", encoding="utf-8") as f:
    json.dump({"815": os.path.basename(f_client)}, f, ensure_ascii=False)

# 任务：直播（与 f_live 合并）、深度失败、链接失败/等待/暂挂、网页等待、可清理取消
task_store.update_task("t-live", source="auto", kind="live", site="抖音", title="直播回放", status="downloading",
                       progress=40, bytes=4096, file=f_live, updated=now)
task_store.update_task("t-deep", source="deep", site="微博", title="深度视频", status="failed",
                       err="网络超时", url="https://weibo.com/tv/show/1", updated=now)
task_store.update_task("t-link-fail", source="link", site="抖音", title="失败链接视频", status="failed",
                       url="https://www.douyin.com/video/999", err="403", updated=now)
task_store.update_task("t-link-wait", source="link", site="哔哩哔哩", title="等待链接视频", status="waiting",
                       url="https://www.bilibili.com/video/BV1xx", updated=now)
task_store.update_task("t-link-paused", source="link", site="抖音", title="暂挂链接视频", status="paused",
                       url="https://www.douyin.com/video/777", updated=now)
task_store.update_task("t-auto-wait", source="auto", site="B站", title="手动等待", status="waiting", updated=now)
task_store.update_task("t-cancel", source="auto", site="抖音", title="可清理取消任务", status="cancelled", updated=now)

# 历史记录：链接成功（与 f_link 合并）、仅历史失败（可移除）、旧时间记录
rec_link = {"ts": now - 20, "site": "抖音", "title": os.path.basename(f_link), "kind": "link", "status": "saved",
            "file": f_link, "url": "https://www.douyin.com/video/1", "source": "link"}
rec_old_fail = {"ts": now - 10 * 86400, "site": "微博", "title": "待移除历史", "kind": "web", "status": "failed",
                "file": os.path.join(SAVE, "missing.mp4"), "url": "https://weibo.com/tv/show/2",
                "via": "deep-sniff-recorder", "err": "页面失效"}
with open(os.path.join(CAP, "download_history.jsonl"), "w", encoding="utf-8") as f:
    for rec in (rec_link, rec_old_fail):
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")

# 隔离配置：全部写入临时目录，不碰用户真实数据
cfg = core.load_config()
cfg["save_dir"] = SAVE
cfg["link_dir"] = LINK
cfg["language"] = "zh"
cfg["capture_history"] = True
cfg["task_center"] = True
cfg["record_management"] = True
core.save_config(cfg)

# 避免对假视频文件调用 ffmpeg 生成缩略图
core.make_video_thumbnail = lambda path: ""

app = QApplication(sys.argv[:1])
ui.set_language("zh")
# 本脚本预置的“进行中/等待中”任务用于检查列表聚合；启动僵尸恢复由 v528 专项回归单独验证，这里不提前改写夹具
_orig_recover_stale = ui.MainWindow._recover_stale_worker_tasks
ui.MainWindow._recover_stale_worker_tasks = lambda self, worker_alive=False: 0
win = ui.MainWindow(smoke=True)
ui.MainWindow._recover_stale_worker_tasks = _orig_recover_stale
win.resize(1280, 860)
win.show()
win.tabs.setCurrentWidget(win.page_downloads)
app.processEvents()

_dialog_answers = {"question": QMessageBox.Yes}
QMessageBox.question = staticmethod(lambda *a, **k: _dialog_answers["question"])
QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.Ok)
QMessageBox.critical = staticmethod(lambda *a, **k: QMessageBox.Ok)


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
    win.cmb_hub_status.blockSignals(True); win.cmb_hub_status.setCurrentIndex(0); win.cmb_hub_status.blockSignals(False)
    win.cmb_hub_method.blockSignals(True); win.cmb_hub_method.setCurrentIndex(0); win.cmb_hub_method.blockSignals(False)
    win.cmb_hub_site.blockSignals(True); win.cmb_hub_site.setCurrentIndex(0); win.cmb_hub_site.blockSignals(False)
    win.cmb_hub_days.blockSignals(True); win.cmb_hub_days.setCurrentIndex(0); win.cmb_hub_days.blockSignals(False)
    win.edt_hub_query.blockSignals(True); win.edt_hub_query.setText(""); win.edt_hub_query.blockSignals(False)
    win._on_hub_filter_changed()
    app.processEvents()


# ---- 1. 初始聚合：4 类来源合并、去重、动态站点、统计 ----
assert win.tabs.currentWidget() is win.page_downloads
assert win.tabs.tabText(2) == "下载记录"
assert len(win._hub_all_rows) == 12, len(win._hub_all_rows)
assert win.tree_hub.topLevelItemCount() == 12
texts = [win.lbl_hub_stats.text()]
assert "显示 12/12" in texts[0], texts[0]
assert "进行中 1" in texts[0] and "等待/暂挂 3" in texts[0] and "已保存 4" in texts[0] and "失败 3" in texts[0], texts[0]
by_title = {r["title"]: r for r in win._hub_all_rows}
assert by_title["德爷挑战极寒荒野"]["method"] == dc.METHOD_CLIENT and by_title["德爷挑战极寒荒野"]["site"] == "抖音"
assert by_title["直播回放"]["method"] == dc.METHOD_LIVE and by_title["直播回放"]["status"] == "downloading"
assert by_title["直播回放"]["progress"] == 40 and by_title["直播回放"]["has_task"]
assert by_title["某网页视频"]["method"] == dc.METHOD_AUTO and by_title["某网页视频"]["site"] == "哔哩哔哩"
assert by_title["【官方 MV】Never Gonna Give You Up - Rick Astley"]["method"] == dc.METHOD_LINK
assert by_title["孤儿本地视频"]["method"] == dc.METHOD_LOCAL and by_title["孤儿本地视频"]["site"] == ""
assert by_title["深度视频"]["method"] == dc.METHOD_DEEP and by_title["深度视频"]["status"] == "failed"
assert by_title["待移除历史"]["method"] == dc.METHOD_DEEP and by_title["待移除历史"]["status"] == "failed"
assert by_title["手动等待"]["site"] == "哔哩哔哩"
# 动态站点下拉：微博可筛，哔哩哔哩合并 B站
assert win.cmb_hub_site.findData("微博") >= 0
assert win.cmb_hub_site.findData("哔哩哔哩") >= 0 and win.cmb_hub_site.findData("B站") < 0
# 首页无残留：旧列表/日志控件都在下载记录页
assert not hasattr(win, "tree") and not win.page_home.isAncestorOf(win.txt_browser_log)
assert win.page_downloads.isAncestorOf(win.txt_browser_log)

# ---- 2. 筛选组合：方式 + 状态 + 站点 + 时间 + 关键词 ----
win.cmb_hub_method.setCurrentIndex(win.cmb_hub_method.findData(dc.METHOD_LINK)); app.processEvents()
assert win.tree_hub.topLevelItemCount() == 4, win.tree_hub.topLevelItemCount()
win.cmb_hub_status.setCurrentIndex(win.cmb_hub_status.findData("saved")); app.processEvents()
assert win.tree_hub.topLevelItemCount() == 1 and "【官方 MV】" in items()[0].text(5)
reset_filters()
win.cmb_hub_site.setCurrentIndex(win.cmb_hub_site.findData("微博")); app.processEvents()
assert {it.text(5) for it in items()} == {"深度视频", "待移除历史"}, [it.text(5) for it in items()]
reset_filters()
win.cmb_hub_days.setCurrentIndex(win.cmb_hub_days.findData(1)); app.processEvents()
assert win.tree_hub.topLevelItemCount() == 11, win.tree_hub.topLevelItemCount()  # 10 天前的历史被过滤
reset_filters()
win.edt_hub_query.setText("极寒"); app.processEvents()
assert win.tree_hub.topLevelItemCount() == 1 and "极寒" in items()[0].text(5)
reset_filters()
win.cmb_hub_status.setCurrentIndex(win.cmb_hub_status.findData("failed")); app.processEvents()
assert win.tree_hub.topLevelItemCount() == 3
reset_filters()
assert win.tree_hub.topLevelItemCount() == 12

# ---- 3. 单选/多选预览与按钮联动 ----
it_client = item_by_title("德爷挑战极寒荒野")
assert it_client is not None
assert it_client.text(1) == "客户端自动保存"
select_only(it_client)
detail_txt = win.txt_hub_detail.toPlainText()
assert "德爷挑战极寒荒野" in detail_txt
assert "下载方法" in detail_txt and "客户端" in detail_txt and "自动保存" in detail_txt
assert f_client in detail_txt and win.lbl_hub_thumb.text() != ""
assert win.btn_hub_play.isEnabled() and win.btn_hub_folder.isEnabled()
assert not win.btn_hub_remove.isEnabled() and not win.btn_hub_retry.isEnabled()
assert win.txt_hub_detail.geometry().top() > win.lbl_hub_thumb.geometry().bottom(), "preview detail must sit below thumbnail"

it_link_fail = item_by_title("失败链接视频")
assert it_link_fail is not None and it_link_fail.text(1) == "链接下载" and it_link_fail.text(2) == "失败"
select_only(it_link_fail)
detail_txt2 = win.txt_hub_detail.toPlainText()
assert "说明" in detail_txt2 and "403" in detail_txt2
assert "链接下载" in detail_txt2
assert not win.btn_hub_play.isEnabled() and win.btn_hub_retry.isEnabled() and win.btn_hub_remove.isEnabled()

it_live = item_by_title("直播回放")
select_only(it_live)
assert win.btn_hub_open_file.text() == "回看直播片段" and win.btn_hub_open_file.isEnabled()

# 纯本地文件不可移除
select_only(item_by_title("孤儿本地视频"))
assert not win.btn_hub_remove.isEnabled() and win.btn_hub_play.isEnabled()

# 多选：客户端已保存 + 链接失败
sm = win.tree_hub.selectionModel()
sm.clearSelection()
sm.select(win.tree_hub.indexFromItem(it_client), QItemSelectionModel.Select)
sm.select(win.tree_hub.indexFromItem(it_link_fail), QItemSelectionModel.Select)
app.processEvents()
assert "已选择 2 条" in win.txt_hub_detail.toPlainText()
assert win.btn_hub_play.isEnabled() and win.btn_hub_remove.isEnabled() and win.btn_hub_retry.isEnabled()
assert win.btn_hub_copy_url.isEnabled()

# ---- 4. 保存日志折叠：包含客户端 + 网页两种保存事件 ----
assert win.hub_log_panel.isHidden(), "log panel should be hidden by default"
win.chk_hub_show_log.setChecked(True)
app.processEvents()
assert not win.hub_log_panel.isHidden()
log_text = win.txt_browser_log.toPlainText()
assert "德爷挑战极寒荒野" in log_text and "某网页视频" in log_text, log_text
win.chk_hub_show_log.setChecked(False)
app.processEvents()
assert win.hub_log_panel.isHidden()

# ---- 5. 操作：重试（网页/深度任务）、重试（链接任务复用 task_id）、恢复暂挂链接、移除历史、清空 ----
win._hub_worker_snapshot = lambda: (True, True)
_cmds = []
_watched_cmds = []
_orig_send = task_store.send_command
_orig_watch_cmd = win._hub_watch_worker_command
def _fake_send_command(action, task_id="", **kw):
    _cmds.append((action, task_id, kw))
    return "test-cmd-%d" % len(_cmds)
def _fake_watch_cmd(tid, row, label, action="", timeout=6.0):
    _watched_cmds.append((tid, action, label))
    win._hub_set_action_feedback("…%s中" % label, "pending", task={"id": tid}, row=row,
                                 detail="已发送给后台自动保存任务，等待响应")
task_store.send_command = _fake_send_command
win._hub_watch_worker_command = _fake_watch_cmd
try:
    select_only(item_by_title("深度视频"))
    win.retry_selected_hub_rows()
    app.processEvents()
    assert any(c[0] == "retry" and c[1] == "t-deep" for c in _cmds), _cmds
    assert ("t-deep", "retry", "重试") in _watched_cmds, _watched_cmds
    # 自动保存任务必须回到 browser_worker，不进入 GUI 链接队列
    assert all(it.get("task_id") != "t-deep" for it in list(win._link_queue) + list(win._link_paused.values()))
    deep = {t["id"]: t for t in task_store.load_tasks(limit=0)}["t-deep"]
    # GUI 不抢写 worker 状态（单写者）：点击重试只发命令并显示行反馈/顶部常驻提示，
    # 真正 failed -> queued 的状态迁移由 worker 处理命令后完成。
    assert deep["status"] == "failed", deep
    _fb = win._hub_action_feedback.get(("task", "t-deep")) or {}
    assert "重试中" in (_fb.get("text") or ""), _fb
    assert win.lbl_hub_action_msg.isVisible() and "重试中" in win.lbl_hub_action_msg.text()
finally:
    task_store.send_command = _orig_send
    win._hub_watch_worker_command = _orig_watch_cmd

# 重试链接失败任务：复用原 task_id 重新入队（测试用假入队，不联网）
_enq = []
_req = []
_orig_enq_jobs = win._enqueue_link_jobs
def _fake_enqueue_jobs(jobs, **kw):
    for job in jobs or []:
        _pair = (job.get("url"), (job.get("task_hint") or {}).get("id"))
        _enq.append(_pair)
        _req.append(_pair)
    return len(jobs or [])
win._enqueue_link_jobs = _fake_enqueue_jobs
try:
    select_only(item_by_title("失败链接视频"))
    win.retry_selected_hub_rows()
    app.processEvents()
    assert _enq == [("https://www.douyin.com/video/999", "t-link-fail")], _enq
finally:
    win._enqueue_link_jobs = _orig_enq_jobs

# 重启后遗留的暂挂/等待链接任务恢复：不在内存时按原 task_id 重新入队
_enq.clear()
_req.clear()
_orig_resume = win._resume_link_task
_orig_known = win._link_known_urls
win._resume_link_task = lambda tid: False
win._link_known_urls = lambda: []
win._enqueue_link_jobs = _fake_enqueue_jobs
try:
    t_paused = {t["id"]: t for t in task_store.load_tasks(limit=0)}["t-link-paused"]
    assert win._hub_requeue_link_task(t_paused) is True
    assert _req == [("https://www.douyin.com/video/777", "t-link-paused")], _req
finally:
    win._resume_link_task = _orig_resume
    win._link_known_urls = _orig_known
    win._enqueue_link_jobs = _orig_enq_jobs

# 移除“仅历史失败”的记录：只删历史，不碰文件
select_only(item_by_title("待移除历史"))
assert win.btn_hub_remove.isEnabled()
win.remove_selected_hub_rows()
app.processEvents()
assert item_by_title("待移除历史") is None
hist_left = [json.loads(x) for x in open(os.path.join(CAP, "download_history.jsonl"), encoding="utf-8") if x.strip()]
assert all(r.get("title") != "待移除历史" for r in hist_left), hist_left
assert all(os.path.isfile(p) for p in (f_client, f_live, f_orphan, f_browser, f_link))

# 清空：清终态任务 + 历史；保存的视频文件与本地行保留，进行中/等待任务保留
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
win.clear_hub_records()
app.processEvents()
assert all(os.path.isfile(p) for p in (f_client, f_live, f_orphan, f_browser, f_link)), "clear must not delete videos"
titles_after = {r["title"] for r in win._hub_all_rows}
assert "德爷挑战极寒荒野" in titles_after and "【官方 MV】Never Gonna Give You Up - Rick Astley" in titles_after
assert "直播回放" in titles_after and "某网页视频" in titles_after and "孤儿本地视频" in titles_after
assert "可清理取消任务" not in titles_after
_hp = os.path.join(CAP, "download_history.jsonl")
assert (not os.path.isfile(_hp)) or not [x for x in open(_hp, encoding="utf-8").read().splitlines() if x.strip()]
# f_link 失去历史记录后仍保留为本地文件，按清空文案显示「本地已保存」（不再被旧 auto_log/历史索引误标）
link_row = [r for r in win._hub_all_rows if "Never Gonna Give You Up" in r["title"]][0]
assert link_row["method"] == dc.METHOD_LOCAL and link_row["has_file"]
_client_after = [r for r in win._hub_all_rows if "德爷挑战极寒荒野" in r["title"]][0]
assert _client_after["method"] == dc.METHOD_LOCAL, _client_after

# ---- 6. 切换英文重建：所有页签/统计/筛选/日志仍正常，不残留旧页 ----
ui.set_language("en")
win._rebuild_ui_for_language()
app.processEvents()
assert [win.tabs.tabText(i) for i in range(win.tabs.count())] == [
    "Auto-save", "Link download", "Downloads", "Schedules", "Help", "Settings"]
assert win.tabs.currentWidget() is win.page_downloads
app.processEvents()
assert "Showing" in win.lbl_hub_stats.text() and "Active" in win.lbl_hub_stats.text(), win.lbl_hub_stats.text()
assert win.cmb_hub_site.itemText(0) == "All sites"
assert win.cmb_hub_status.count() >= 6 and win.cmb_hub_method.count() >= 7
assert win.tree_hub.topLevelItemCount() == len(win._hub_all_rows) >= 5
# 英文界面下预览/日志仍可用
it_en = items()[0]
select_only(it_en)
assert win.txt_hub_detail.toPlainText().strip()
win.chk_hub_show_log.setChecked(True)
app.processEvents()
assert win.txt_browser_log.toPlainText().strip()
win.chk_hub_show_log.setChecked(False)
ui.set_language("zh")
win._rebuild_ui_for_language()
app.processEvents()
assert win.tabs.tabText(2) == "下载记录"

# ---- 7. 重启恢复链接队列：复用原任务 ID/run_id，不产生重复 queued 行；僵尸 downloading 标失败 ----
import automation as auto
win._link_queue.clear()
win._link_paused.clear()
win._link_active = None
win.dl_running = False
auto.save_queue([{"url": "https://example.com/restore-a", "status": "queued", "priority": "high"}])
rid_a = task_store.new_run_id()
rid_b = task_store.new_run_id()
_now_r = time.time()
task_store.update_task("t-restore-a", source="link", kind="link", status="queued",
                       url="https://example.com/restore-a", title="restore-a", run_id=rid_a,
                       ts=_now_r, updated=_now_r)
task_store.update_task("t-restore-b", source="link", kind="link", status="downloading",
                       url="https://example.com/restore-b", title="restore-b", run_id=rid_b,
                       ts=_now_r, updated=_now_r)
win._restore_link_queue()
_rest = [it for it in win._link_queue if it.get("url") == "https://example.com/restore-a"]
assert len(_rest) == 1, _rest
assert _rest[0]["task_id"] == "t-restore-a" and _rest[0]["run_id"] == rid_a, _rest[0]
_row_a = task_store.get_task("t-restore-a")
assert _row_a["status"] == "queued" and _row_a["run_id"] == rid_a, _row_a
_row_b = task_store.get_task("t-restore-b")
assert _row_b["status"] == "failed" and "中断" in (_row_b.get("err") or ""), _row_b
_all_rest = [t for t in task_store.load_tasks(limit=0) if t.get("url") == "https://example.com/restore-a"]
assert len(_all_rest) == 1, _all_rest

# ---- 8. 链接队列暂停/恢复/取消/清空持久化，以及正常退出保留等待与暂挂 ----
auto.save_queue([])
win._link_queue.clear()
win._link_paused.clear()
win._link_active = None
win.dl_running = False
win._link_pump = lambda: None
_now8 = time.time()

def _mk_item(url, tid, rid, seqo):
    return {"seq": seqo, "url": url, "task_id": tid, "run_id": rid,
            "cancel": threading.Event(), "proc_holder": {}, "site": "example.com", "priority": "normal"}

u_pause = "https://example.com/queue-pause-a"
tid_pause = task_store.new_task_id("link")
rid_pause = task_store.new_run_id()
task_store.update_task(tid_pause, source="link", kind="link", url=u_pause, title="pause-a",
                       site="example.com", status="queued", run_id=rid_pause, ts=_now8, updated=_now8)
win._link_queue.append(_mk_item(u_pause, tid_pause, rid_pause, 9101))
win._sync_persist_queue()
assert u_pause in [it.get("url") for it in auto.load_queue()]
assert win._pause_link_task(tid_pause) is True
assert task_store.get_task(tid_pause)["status"] == "paused"
assert u_pause not in [it.get("url") for it in auto.load_queue()], "暂停的链接不应留在持久化等待队列"
# 模拟重启： paused 从任务库恢复到 _link_paused，不会被旧 link_queue.json 复活成 queued
win._link_paused.clear()
win._restore_link_queue()
assert tid_pause in win._link_paused
assert u_pause not in [it.get("url") for it in win._link_queue]
assert u_pause not in [it.get("url") for it in auto.load_queue()]
assert task_store.get_task(tid_pause)["status"] == "paused"
assert win._resume_link_task(tid_pause) is True
assert task_store.get_task(tid_pause)["status"] == "queued"
assert u_pause in [it.get("url") for it in win._link_queue]
assert u_pause in [it.get("url") for it in auto.load_queue()]
assert win._cancel_link_task(tid_pause) is True
assert task_store.get_task(tid_pause)["status"] == "cancelled"
assert u_pause not in [it.get("url") for it in auto.load_queue()], "取消的链接不应留在持久化队列"
# 取消暂停中的链接
u_cp = "https://example.com/queue-cancel-paused"
tid_cp = task_store.new_task_id("link")
rid_cp = task_store.new_run_id()
task_store.update_task(tid_cp, source="link", kind="link", url=u_cp, title="cancel-paused",
                       site="example.com", status="paused", run_id=rid_cp, ts=_now8, updated=_now8)
win._link_paused[tid_cp] = _mk_item(u_cp, tid_cp, rid_cp, 9102)
assert win._cancel_link_task(tid_cp) is True
assert task_store.get_task(tid_cp)["status"] == "cancelled" and tid_cp not in win._link_paused
# 清空等待队列也要清掉持久化队列
u_clear = "https://example.com/queue-clear-a"
tid_clear = task_store.new_task_id("link")
rid_clear = task_store.new_run_id()
task_store.update_task(tid_clear, source="link", kind="link", url=u_clear, title="clear-a",
                       site="example.com", status="queued", run_id=rid_clear, ts=_now8, updated=_now8)
win._link_queue.append(_mk_item(u_clear, tid_clear, rid_clear, 9103))
win._sync_persist_queue()
assert u_clear in [it.get("url") for it in auto.load_queue()]
win.clear_link_queue()
assert auto.load_queue() == [], auto.load_queue()
assert task_store.get_task(tid_clear)["status"] == "cancelled"
# 正常退出：等待中与已暂挂都保留，下次启动恢复；只有下载中的任务被取消
u_keep = "https://example.com/queue-keep-exit"
tid_keep = task_store.new_task_id("link")
rid_keep = task_store.new_run_id()
task_store.update_task(tid_keep, source="link", kind="link", url=u_keep, title="keep-exit",
                       site="example.com", status="queued", run_id=rid_keep, ts=_now8, updated=_now8)
win._link_queue.append(_mk_item(u_keep, tid_keep, rid_keep, 9104))
u_keep_p = "https://example.com/queue-keep-paused-exit"
tid_keep_p = task_store.new_task_id("link")
rid_keep_p = task_store.new_run_id()
task_store.update_task(tid_keep_p, source="link", kind="link", url=u_keep_p, title="keep-paused-exit",
                       site="example.com", status="paused", run_id=rid_keep_p, ts=_now8, updated=_now8)
win._link_paused[tid_keep_p] = _mk_item(u_keep_p, tid_keep_p, rid_keep_p, 9105)

for t in ("timer_status", "timer_clip", "timer_auto"):
    try:
        getattr(win, t).stop()
    except Exception:
        pass
win.hide()
try:
    win.close()
except Exception:
    pass
app.processEvents()
_persisted_after_close = [it.get("url") for it in auto.load_queue()]
assert u_keep in _persisted_after_close, _persisted_after_close
assert u_keep_p not in _persisted_after_close, _persisted_after_close
assert task_store.get_task(tid_keep)["status"] == "queued"
assert task_store.get_task(tid_keep_p)["status"] == "paused"
shutil.rmtree(ROOT, ignore_errors=True)
print("GUI_V527_DOWNLOAD_HUB_OK rows=12 filters=ok preview=ok multiselect=ok log=ok actions=ok clear_keeps_files=ok lang_rebuild=ok restore_reuse=ok queue_persist=ok")