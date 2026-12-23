# -*- coding: utf-8 -*-
"""v5.2.7 离屏 GUI 检查：统一下载记录页（任务/记录/已保存/日志）全链路交互。"""
import json
import os
import shutil
import sys
import tempfile
import time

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

from PySide6.QtCore import Qt, QItemSelectionModel  # noqa: E402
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
win = ui.MainWindow(smoke=True)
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

# ---- 5. 操作：重试（网页/深度任务）、重试（链接任务不留重复行）、恢复暂挂链接、移除历史、清空 ----
win._auto_save_running = lambda: True
_cmds = []
_orig_send = task_store.send_command
task_store.send_command = lambda action, task_id="", **kw: _cmds.append((action, task_id, kw))
try:
    select_only(item_by_title("深度视频"))
    win.retry_selected_hub_rows()
    app.processEvents()
    assert any(c[0] == "retry" and c[1] == "t-deep" for c in _cmds), _cmds
    deep_st = {t["id"]: t for t in task_store.load_tasks(limit=0)}["t-deep"]["status"]
    assert deep_st == "queued", deep_st
finally:
    task_store.send_command = _orig_send

# 重试链接失败任务：旧失败任务被新排队任务接替（测试用假入队，不联网）
_enq = []
_orig_enq = win._enqueue_link_urls
win._enqueue_link_urls = lambda urls: (_enq.extend(urls), len(urls))[1]
try:
    select_only(item_by_title("失败链接视频"))
    win.retry_selected_hub_rows()
    app.processEvents()
    assert _enq == ["https://www.douyin.com/video/999"], _enq
    assert item_by_title("失败链接视频") is None, "old failed link task should be replaced"
    assert {t["id"] for t in task_store.load_tasks(limit=0)}.isdisjoint({"t-link-fail"})
finally:
    win._enqueue_link_urls = _orig_enq

# 重启后遗留的暂挂/等待链接任务恢复：不在内存时可重新入队并删除旧占位任务
_req = []
_orig_resume = win._resume_link_task
_orig_known = win._link_known_urls
win._resume_link_task = lambda tid: False
win._link_known_urls = lambda: []
win._enqueue_link_urls = lambda urls: (_req.extend(urls), len(urls))[1]
try:
    t_paused = {t["id"]: t for t in task_store.load_tasks(limit=0)}["t-link-paused"]
    assert win._hub_requeue_link_task(t_paused) is True
    assert _req == ["https://www.douyin.com/video/777"], _req
    assert "t-link-paused" not in {t["id"] for t in task_store.load_tasks(limit=0)}
finally:
    win._resume_link_task = _orig_resume
    win._link_known_urls = _orig_known
    win._enqueue_link_urls = _orig_enq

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
# f_link 失去历史记录后仍以本地链接目录文件保留
link_row = [r for r in win._hub_all_rows if "Never Gonna Give You Up" in r["title"]][0]
assert link_row["method"] == dc.METHOD_LINK and link_row["has_file"]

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
shutil.rmtree(ROOT, ignore_errors=True)
print("GUI_V527_DOWNLOAD_HUB_OK rows=12 filters=ok preview=ok multiselect=ok log=ok actions=ok clear_keeps_files=ok lang_rebuild=ok")