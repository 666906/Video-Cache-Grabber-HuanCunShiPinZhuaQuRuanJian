# -*- coding: utf-8 -*-
"""v5.2.6 离屏 GUI 全面检查：自动保存+网页视频合并页、独立定时任务页、设置页清理、语言重建。

不接管真实桌面、不读写用户配置（全部重定向临时目录）、不发起网络请求。
用法：python tests/v524_gui_offscreen_check.py
"""
import os
import sys
import tempfile
import time

ROOT = tempfile.mkdtemp(prefix="vcg_v524_gui_")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["DY_DATA_DIR"] = ROOT
os.environ["DY_CAPTURE_ROOT"] = os.path.join(ROOT, "capture")
os.environ["DY_ACCOUNT_PROFILES_FILE"] = os.path.join(ROOT, "capture", "accounts.json")
os.environ["DY_SMOKE"] = "1"

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea, QMessageBox  # noqa: E402

import douyin_helper as ui  # noqa: E402
import app_core as core  # noqa: E402
import automation as auto  # noqa: E402

errors = []
ui.QMessageBox.warning = staticmethod(
    lambda *a, **k: errors.append(("warning", str(a[1:3]) if len(a) > 1 else "")) or QMessageBox.Ok)
ui.QMessageBox.information = staticmethod(
    lambda *a, **k: errors.append(("information", str(a[1:3]) if len(a) > 1 else "")) or QMessageBox.Ok)
ui.QMessageBox.critical = staticmethod(
    lambda *a, **k: errors.append(("critical", str(a[1:3]) if len(a) > 1 else "")) or QMessageBox.Ok)

app = QApplication(sys.argv[:1])
win = ui.MainWindow(smoke=True)
win.resize(1240, 820)
win.show()
app.processEvents()

# 1. 页签结构与顺序：6 个页签，网页视频已合并，定时任务为一级页签，任务/记录融合为「下载记录」
labels = [win.tabs.tabText(i) for i in range(win.tabs.count())]
assert labels == ["自动保存", "链接下载", "下载记录", "定时任务", "帮助", "设置"], labels
assert win.tabs.widget(0) is win.page_home
assert win.tabs.widget(2) is win.page_downloads
assert win.tabs.widget(3) is win.page_schedules
assert not hasattr(win, "page_browser")
assert not hasattr(win, "open_schedules_dialog")
assert not hasattr(win, "page_tasks") and not hasattr(win, "page_records")
assert not hasattr(win, "tree") and not hasattr(win, "tree_tasks") and not hasattr(win, "tree_rec")

# 2. 合并页：两页原有控件全部存在且都属于 page_home（无游离/孤立控件）
merged_attrs = ("btn_toggle", "lbl_big", "lbl_msg", "lbl_info",
                "chk_douyin_capture", "chk_bili_capture", "btn_save_client_options",
                "cmb_client_reopen", "btn_restart_clients", "lbl_client_runtime",
                "site_scroll", "chk_browser_capture", "chk_browser_edge", "chk_browser_chrome",
                "cmb_browser_reopen", "btn_save_browser_options", "edt_deep_url",
                "lbl_browser_installed", "btn_restart_browsers", "lbl_browser_runtime")
for attr in merged_attrs:
    w = getattr(win, attr)
    assert win.page_home.isAncestorOf(w), attr
# 首页不再残留旧的已保存列表/日志控件；统一页控件全部归属 page_downloads
hub_attrs = ("tree_hub", "lbl_hub_stats", "edt_hub_query", "cmb_hub_status", "cmb_hub_method",
             "cmb_hub_site", "cmb_hub_days", "chk_hub_show_log", "hub_log_panel", "txt_browser_log",
             "lbl_hub_thumb", "txt_hub_detail", "btn_queue_pause",
             "btn_hub_play", "btn_hub_folder", "btn_hub_copy_url", "btn_hub_retry", "btn_hub_cancel",
             "btn_hub_pause", "btn_hub_resume", "btn_hub_start", "btn_hub_remove", "btn_hub_clear")
for attr in hub_attrs:
    w = getattr(win, attr)
    assert win.page_downloads.isAncestorOf(w), attr
    assert not win.page_home.isAncestorOf(w), attr
assert "task" not in win.page_home.children() and "record" not in win.page_home.children()

# 2.1 保存队列暂停/继续按钮：归属下载记录页、无需选中任务、跨页保持、点击效果正确
assert not win.page_home.isAncestorOf(win.btn_queue_pause)
assert win.page_downloads.isAncestorOf(win.btn_queue_pause)
win.tree_hub.clearSelection()
if core.queue_paused():
    assert core.set_queue_paused(False) is True
win._sync_queue_pause_btn()
app.processEvents()
assert win.btn_queue_pause.text() == "⏸ 暂停保存队列", win.btn_queue_pause.text()
assert win.btn_queue_pause.toolTip() == "暂停新任务；当前任务会先完成", win.btn_queue_pause.toolTip()
win.btn_queue_pause.click()
app.processEvents()
assert core.queue_paused() is True
assert win.btn_queue_pause.text() == "▶ 继续保存队列", win.btn_queue_pause.text()
assert win.btn_queue_pause.property("state") == "on"
win.tabs.setCurrentWidget(win.page_home)
app.processEvents()
assert not win.page_home.isAncestorOf(win.btn_queue_pause)
win.tabs.setCurrentWidget(win.page_downloads)
app.processEvents()
assert win.btn_queue_pause.text() == "▶ 继续保存队列", win.btn_queue_pause.text()
win.btn_queue_pause.click()
app.processEvents()
assert core.queue_paused() is False
assert win.btn_queue_pause.text() == "⏸ 暂停保存队列", win.btn_queue_pause.text()
assert win.btn_queue_pause.property("state") == ""
win.tabs.setCurrentWidget(win.page_home)
app.processEvents()

# 设置页不再残留定时任务控件/按钮
assert not win.page_set.isAncestorOf(win.chk_schedule_enabled)
assert win.page_schedules.isAncestorOf(win.chk_schedule_enabled)
set_btn_texts = [b.text() for b in win.page_set.findChildren(QPushButton)]
assert not any("定时任务" in t for t in set_btn_texts), set_btn_texts

# 合并页滚动容器：不允许横向溢出/截断
home_scroll = win.page_home.findChild(QScrollArea)
assert home_scroll is not None
inner = home_scroll.widget()
app.processEvents()
assert inner.minimumSizeHint().width() <= home_scroll.viewport().width() + 2, (
    inner.minimumSizeHint().width(), home_scroll.viewport().width())
assert home_scroll.horizontalScrollBar().maximum() == 0
assert win.tree_hub.minimumHeight() >= 200
assert win.txt_browser_log.height() >= 120

# 浏览器选项联动/保存仍正常（合并后信号与配置读写不能断）
assert win.chk_browser_edge.isEnabled() == win.chk_browser_capture.isChecked()
win.chk_browser_capture.setChecked(False)
app.processEvents()
assert not win.chk_browser_edge.isEnabled()
win.chk_browser_capture.setChecked(True)
app.processEvents()
assert win.chk_browser_edge.isEnabled()
win.chk_browser_edge.setChecked(True)
win.chk_browser_chrome.setChecked(False)
win.cmb_browser_reopen.setCurrentIndex(win.cmb_browser_reopen.findData(False))
win.save_browser_options()
app.processEvents()
cfg_now = core.load_config()
assert cfg_now["browser_capture"] is True and cfg_now["browser_chrome"] is False
assert win.cfg["browser_chrome"] is False
# 恢复默认配置，避免后续影响
win.chk_browser_chrome.setChecked(True)
win.cmb_browser_reopen.setCurrentIndex(win.cmb_browser_reopen.findData(True))
win.save_browser_options()

# 3. 定时任务独立页：增删、启停、校验、总开关
win.tabs.setCurrentWidget(win.page_schedules)
app.processEvents()
assert win.tree_schedules.topLevelItemCount() == 0
assert win.cmb_sched_weekday.isEnabled() is False
win.cmb_sched_repeat.setCurrentIndex(win.cmb_sched_repeat.findData("weekly"))
app.processEvents()
assert win.cmb_sched_weekday.isEnabled() is True
win.cmb_sched_repeat.setCurrentIndex(win.cmb_sched_repeat.findData("once"))
app.processEvents()
assert win.cmb_sched_weekday.isEnabled() is False

# 非法链接/时间：明确弹警告且不写入
errors.clear()
win.edt_sched_url.setText("not-a-url")
win.edt_sched_at.setText("09:00")
win._add_schedule_from_page()
assert errors and errors[-1][0] == "warning", errors
assert win.tree_schedules.topLevelItemCount() == 0
errors.clear()
win.edt_sched_url.setText("https://example.com/v524/a")
win.edt_sched_at.setText("25:99")
win._add_schedule_from_page()
assert errors and errors[-1][0] == "warning", errors
assert win.tree_schedules.topLevelItemCount() == 0

# 添加一次性任务
errors.clear()
win.edt_sched_url.setText("https://example.com/v524/a")
win.edt_sched_at.setText("2030-01-02 03:04")
win.edt_sched_title.setText("合并页回归任务")
win._add_schedule_from_page()
assert not errors, errors
assert win.tree_schedules.topLevelItemCount() == 1
assert win.edt_sched_url.text() == "" and win.edt_sched_title.text() == ""
it = win.tree_schedules.topLevelItem(0)
assert "启用" in it.text(0)
assert it.text(1) == "2030-01-02 03:04"
assert it.text(2) == "一次"
assert it.text(3) == "合并页回归任务"
assert it.text(4) == "https://example.com/v524/a"
assert it.text(5) == "—"

# 启用/停用切换
win.tree_schedules.setCurrentItem(it)
win._toggle_selected_schedule()
assert auto.load_schedules()[0]["enabled"] is False
assert "停用" in win.tree_schedules.topLevelItem(0).text(0)
win.tree_schedules.setCurrentItem(win.tree_schedules.topLevelItem(0))
win._toggle_selected_schedule()
assert auto.load_schedules()[0]["enabled"] is True
assert "启用" in win.tree_schedules.topLevelItem(0).text(0)

# 一次性任务跑完后重新启用：必须清空 last_run，否则永远不会再次到期
items = auto.load_schedules()
items[0]["enabled"] = False
items[0]["last_run"] = time.time()
auto.save_schedules(items)
win._refresh_schedules_ui()
win.tree_schedules.setCurrentItem(win.tree_schedules.topLevelItem(0))
win._toggle_selected_schedule()
re_enabled = auto.load_schedules()[0]
assert re_enabled["enabled"] is True and float(re_enabled["last_run"] or 0) == 0.0, re_enabled

# 添加每周任务并验证星期显示
errors.clear()
win.cmb_sched_repeat.setCurrentIndex(win.cmb_sched_repeat.findData("weekly"))
win.cmb_sched_weekday.setCurrentIndex(win.cmb_sched_weekday.findData(2))  # 周三
win.edt_sched_url.setText("https://example.com/v524/weekly")
win.edt_sched_at.setText("09:00")
win.edt_sched_title.setText("每周任务")
win._add_schedule_from_page()
assert not errors, errors
assert win.tree_schedules.topLevelItemCount() == 2
weekly_it = win.tree_schedules.topLevelItem(1)
assert "周三" in weekly_it.text(2), weekly_it.text(2)

# 每周 + 具体日期：星期必须以日期为准（不能沿用「星期」下拉框里选错的周一）
errors.clear()
win.cmb_sched_weekday.setCurrentIndex(win.cmb_sched_weekday.findData(0))  # 故意选周一
win.edt_sched_url.setText("https://example.com/v524/weekly-date")
win.edt_sched_at.setText("2030-01-02 09:00")
win.edt_sched_title.setText("每周日期任务")
win._add_schedule_from_page()
assert not errors, errors
assert win.tree_schedules.topLevelItemCount() == 3
wd_names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
real_wd = wd_names[time.localtime(time.mktime(time.strptime("2030-01-02 09:00", "%Y-%m-%d %H:%M"))).tm_wday]
date_it = win.tree_schedules.topLevelItem(2)
assert real_wd in date_it.text(2), (real_wd, date_it.text(2))
stored_date = [x for x in auto.load_schedules() if x["url"].endswith("/weekly-date")][0]
assert stored_date["weekday"] == wd_names.index(real_wd), stored_date
win.tree_schedules.setCurrentItem(date_it)
win._delete_selected_schedule()
assert win.tree_schedules.topLevelItemCount() == 2

# 删除选中（每周 HH:MM 任务）
win.tree_schedules.setCurrentItem(win.tree_schedules.topLevelItem(1))
win._delete_selected_schedule()
assert win.tree_schedules.topLevelItemCount() == 1
assert len(auto.load_schedules()) == 1

# 总开关即时落盘，不依赖「保存设置」
init_sw = bool(core.load_config().get("schedule_enabled", False))
assert win.chk_schedule_enabled.isChecked() is init_sw
win.chk_schedule_enabled.setChecked(not init_sw)
app.processEvents()
assert core.load_config()["schedule_enabled"] is (not init_sw)
assert win.cfg["schedule_enabled"] is (not init_sw)
win.chk_schedule_enabled.setChecked(init_sw)
app.processEvents()
assert core.load_config()["schedule_enabled"] is init_sw
assert win.cfg["schedule_enabled"] is init_sw
# 到期任务自动入队要求总开关开启
if not win.chk_schedule_enabled.isChecked():
    win.chk_schedule_enabled.setChecked(True)
    app.processEvents()
assert win.cfg["schedule_enabled"] is True

# 到期任务自动入队并刷新独立页状态
captured = []
orig_enqueue = win._enqueue_link_urls
win._enqueue_link_urls = lambda urls, **kw: captured.extend(urls)
try:
    errors.clear()
    win.cmb_sched_repeat.setCurrentIndex(win.cmb_sched_repeat.findData("once"))
    win.edt_sched_url.setText("https://example.com/v524/tick")
    win.edt_sched_at.setText("2020-01-01 00:00")
    win.edt_sched_title.setText("到期任务")
    win._add_schedule_from_page()
    assert not errors, errors
    win._auto_tick()
    app.processEvents()
    assert "https://example.com/v524/tick" in captured, captured
    assert any("停用" in win.tree_schedules.topLevelItem(i).text(0)
               for i in range(win.tree_schedules.topLevelItemCount()))
    assert "已触发" in win.lbl_sched_msg.text(), win.lbl_sched_msg.text()
finally:
    win._enqueue_link_urls = orig_enqueue

# 4. 切换语言重建界面：页签顺序、当前页、合并页控件和定时任务页全部保留
win.tabs.setCurrentWidget(win.page_schedules)
app.processEvents()
assert core.set_queue_paused(True) is True
win._sync_queue_pause_btn()
ui.set_language("en")
win._rebuild_ui_for_language()
app.processEvents()
assert [win.tabs.tabText(i) for i in range(win.tabs.count())] == [
    "Auto-save", "Link download", "Downloads", "Schedules", "Help", "Settings"]
assert win.tabs.currentWidget() is win.page_schedules
for attr in merged_attrs:
    w = getattr(win, attr)
    assert win.page_home.isAncestorOf(w), attr
assert win.page_downloads.isAncestorOf(win.btn_queue_pause)
assert not win.page_home.isAncestorOf(win.btn_queue_pause)
assert win.btn_queue_pause.text() == "▶ Resume queue", win.btn_queue_pause.text()
win.btn_queue_pause.click()
app.processEvents()
assert core.queue_paused() is False
assert win.btn_queue_pause.text() == "⏸ Pause queue", win.btn_queue_pause.text()
assert win.page_schedules.isAncestorOf(win.chk_schedule_enabled)
assert win.tree_schedules.topLevelItemCount() >= 1
ui.set_language("zh")
win._rebuild_ui_for_language()
app.processEvents()
assert [win.tabs.tabText(i) for i in range(win.tabs.count())] == [
    "自动保存", "链接下载", "下载记录", "定时任务", "帮助", "设置"]
assert win.tabs.currentWidget() is win.page_schedules
assert win.page_downloads.isAncestorOf(win.btn_queue_pause)
assert not win.page_home.isAncestorOf(win.btn_queue_pause)
assert win.btn_queue_pause.text() == "⏸ 暂停保存队列", win.btn_queue_pause.text()

# 5. 帮助页仍完整且可搜索（合并/重排后不破坏帮助页）
win.tabs.setCurrentWidget(win.page_info)
app.processEvents()
assert len(getattr(win, "_help_rows", [])) >= 100
assert "v6.0.11" in win.lbl_help_foot.text()

for t in ("timer_status", "timer_clip", "timer_auto"):
    try:
        getattr(win, t).stop()
    except Exception:
        pass
win.hide()
win.deleteLater()
app.processEvents()
print("GUI_V524_OFFSCREEN_OK tabs=6 merged=%d schedules_page=ok lang_rebuild=ok help=ok" % len(merged_attrs))