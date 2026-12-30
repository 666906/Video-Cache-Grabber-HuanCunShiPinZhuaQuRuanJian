# -*- coding: utf-8 -*-
"""v5.2.6 离屏 GUI 检查：客户端自动保存与网页视频彻底拆分为两栏、独立开关落盘、状态与联动、帮助与语言重建。

不接管真实桌面、不读写用户配置（全部重定向临时目录）、不发起网络请求、不启动真实服务。
用法：python tests/v525_gui_offscreen_check.py
"""
import os
import sys
import tempfile

ROOT = tempfile.mkdtemp(prefix="vcg_v525_gui_")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["DY_DATA_DIR"] = ROOT
os.environ["DY_CAPTURE_ROOT"] = os.path.join(ROOT, "capture")
os.environ["DY_ACCOUNT_PROFILES_FILE"] = os.path.join(ROOT, "capture", "accounts.json")
os.environ["DY_SMOKE"] = "1"

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PySide6.QtWidgets import QApplication, QFrame, QScrollArea, QMessageBox  # noqa: E402

import douyin_helper as ui  # noqa: E402
import app_core as core  # noqa: E402

errors = []
ui.QMessageBox.warning = staticmethod(
    lambda *a, **k: errors.append(("warning", str(a[1:3]) if len(a) > 1 else "")) or QMessageBox.Ok)
ui.QMessageBox.information = staticmethod(
    lambda *a, **k: errors.append(("information", str(a[1:3]) if len(a) > 1 else "")) or QMessageBox.Ok)
ui.QMessageBox.critical = staticmethod(
    lambda *a, **k: errors.append(("critical", str(a[1:3]) if len(a) > 1 else "")) or QMessageBox.Ok)

app = QApplication(sys.argv[:1])
win = ui.MainWindow(smoke=True)
win.resize(1240, 860)
win.show()
app.processEvents()


def card_of(w):
    p = w
    while p is not None:
        if isinstance(p, QFrame) and p.objectName() == "card":
            return p
        p = p.parentWidget()
    return None


# 1. 页签结构（v5.2.8：任务/记录/已保存/日志统一到「下载记录」）
labels = [win.tabs.tabText(i) for i in range(win.tabs.count())]
assert labels == ["自动保存", "链接下载", "下载记录", "定时任务", "帮助", "设置"], labels
assert win.tabs.widget(0) is win.page_home

# 2. 两栏彻底分离：客户端控件在同一张卡，网页控件在另一张卡，不能串栏
client_attrs = ("chk_douyin_capture", "chk_bili_capture", "btn_save_client_options",
                "cmb_client_reopen", "btn_restart_clients", "lbl_client_runtime")
web_attrs = ("chk_browser_capture", "chk_browser_edge", "chk_browser_chrome",
             "cmb_browser_reopen", "btn_save_browser_options", "btn_restart_browsers",
             "lbl_browser_runtime", "site_scroll", "edt_deep_url", "lbl_browser_installed")
client_card = card_of(win.chk_douyin_capture)
web_card = card_of(win.chk_browser_capture)
assert client_card is not None and web_card is not None
assert client_card is not web_card
for attr in client_attrs:
    w = getattr(win, attr)
    assert win.page_home.isAncestorOf(w), attr
    assert card_of(w) is client_card, attr
for attr in web_attrs:
    w = getattr(win, attr)
    assert win.page_home.isAncestorOf(w), attr
    assert card_of(w) is web_card, attr
assert win.page_downloads.isAncestorOf(win.tree_hub)

# 3. 滚动容器不横向溢出
home_scroll = win.page_home.findChild(QScrollArea)
assert home_scroll is not None
inner = home_scroll.widget()
app.processEvents()
assert inner.minimumSizeHint().width() <= home_scroll.viewport().width() + 2, (
    inner.minimumSizeHint().width(), home_scroll.viewport().width())
assert home_scroll.horizontalScrollBar().maximum() == 0

# 4. 独立开关默认全开并正确回显
for attr in ("chk_douyin_capture", "chk_bili_capture", "chk_browser_capture",
             "chk_browser_edge", "chk_browser_chrome"):
    assert getattr(win, attr).isChecked() is True, attr

# 5. 只关抖音客户端，B站与网页视频必须完全不受影响
win.chk_douyin_capture.setChecked(False)
win.chk_bili_capture.setChecked(True)
win.save_client_options()
app.processEvents()
disk = core.load_config()
assert disk["douyin_capture"] is False and disk["bili_capture"] is True, (disk["douyin_capture"], disk["bili_capture"])
assert disk["browser_capture"] is True and disk["browser_edge"] is True and disk["browser_chrome"] is True
assert win.cfg["douyin_capture"] is False and win.cfg["bili_capture"] is True
assert win.lbl_client_runtime.text()
dy_html, bili_html = win._client_status_html(core.snapshot(win.cfg))
assert "已关闭" in dy_html and "已关闭" not in bili_html, (dy_html, bili_html)
assert "已关闭" in win.lbl_client_runtime.text()
assert win.btn_restart_clients.isEnabled() is True  # 还有 B站 客户端开着

# 6. 只关 B站客户端，抖音重新开启；切回独立状态
win.chk_douyin_capture.setChecked(True)
win.chk_bili_capture.setChecked(False)
win.save_client_options()
app.processEvents()
disk = core.load_config()
assert disk["douyin_capture"] is True and disk["bili_capture"] is False
assert disk["browser_capture"] is True

# 7. 两个客户端都关闭：重启客户端按钮与下拉框禁用；保存网页选项绝不能把客户端开关写回去
win.chk_douyin_capture.setChecked(False)
win.chk_bili_capture.setChecked(False)
app.processEvents()
assert win.btn_restart_clients.isEnabled() is False
assert win.cmb_client_reopen.isEnabled() is False
win.save_client_options()
app.processEvents()
disk = core.load_config()
assert disk["douyin_capture"] is False and disk["bili_capture"] is False
win.chk_browser_chrome.setChecked(False)
win.save_browser_options()
app.processEvents()
disk = core.load_config()
assert disk["browser_chrome"] is False and disk["browser_capture"] is True
assert disk["douyin_capture"] is False and disk["bili_capture"] is False, (disk["douyin_capture"], disk["bili_capture"])
assert win.cfg["douyin_capture"] is False and win.cfg["bili_capture"] is False
win.chk_browser_chrome.setChecked(True)
win.save_browser_options()
app.processEvents()

# 8. 网页视频总开关关闭：Edge/Chrome 与浏览器重开控件禁用，客户端开关不受影响
win.chk_browser_capture.setChecked(False)
app.processEvents()
assert win.chk_browser_edge.isEnabled() is False and win.chk_browser_chrome.isEnabled() is False
assert win.btn_restart_browsers.isEnabled() is False
assert win.cmb_browser_reopen.isEnabled() is False
win.save_browser_options()
app.processEvents()
disk = core.load_config()
assert disk["browser_capture"] is False
assert disk["douyin_capture"] is False and disk["bili_capture"] is False
win.chk_browser_capture.setChecked(True)
app.processEvents()
assert win.chk_browser_edge.isEnabled() is True and win.chk_browser_chrome.isEnabled() is True
assert win.btn_restart_browsers.isEnabled() is True
win.save_browser_options()
app.processEvents()

# 9. 运行中保存新选项：走 restart_capture_for_settings；全部目标关闭时改为直接停止，不能回滚成旧服务
orig_snapshot = core.snapshot
orig_has_target = core.has_capture_target
orig_restart = core.restart_capture_for_settings
orig_stop = core.stop_capture
orig_run_busy = win._run_busy
busy_calls = []


def fake_running_snapshot(c):
    snap = dict(orig_snapshot(c))
    snap["running"] = True
    snap["state"] = "on"
    return snap


def fake_run_busy(title, job, quiet=False, after_ok=None):
    busy_calls.append((title, job(lambda s: None)))


try:
    core.snapshot = fake_running_snapshot
    win._run_busy = fake_run_busy

    # 9a. 仍有可用目标：浏览器选项变更触发安全重启
    restart_calls = []
    core.has_capture_target = lambda cfg: True

    def fake_restart(old, new, log=None, with_outcome=False):
        restart_calls.append((old, new))
        return (True, "restarted", "applied") if with_outcome else (True, "restarted")

    core.restart_capture_for_settings = fake_restart
    busy_calls.clear()
    win.chk_browser_chrome.setChecked(False)
    win.save_browser_options()
    app.processEvents()
    assert len(restart_calls) == 1, restart_calls
    assert busy_calls and busy_calls[-1][0] == "正在应用新选项…", busy_calls
    win.chk_browser_chrome.setChecked(True)
    win.save_browser_options()
    app.processEvents()

    # 9b. 客户端选项变更同样走安全重启
    restart_calls.clear()
    busy_calls.clear()
    win.chk_bili_capture.setChecked(True)
    win.save_client_options()
    app.processEvents()
    assert len(restart_calls) == 1, restart_calls
    win.chk_bili_capture.setChecked(False)
    win.save_client_options()
    app.processEvents()

    # 9c. 全部目标关闭：直接停止自动保存（恢复普通联网），不能回滚旧设置继续跑
    stop_calls = []
    restart_calls.clear()
    busy_calls.clear()
    core.has_capture_target = lambda cfg: False
    core.stop_capture = lambda old, log=None, close_douyin_on_exit=False: (
        stop_calls.append((old, bool(close_douyin_on_exit))) or (True, "stopped"))
    win.chk_douyin_capture.setChecked(True)
    win.save_client_options()
    app.processEvents()
    assert len(stop_calls) == 1 and len(restart_calls) == 0, (stop_calls, restart_calls)
    assert stop_calls[0][1] is False  # 手动关闭自动保存不能顺手关掉用户抖音
    assert "正在停止自动保存…" in [x[0] for x in busy_calls], busy_calls

    # 9d. 设置页保存同样必须走“无目标直接停止”分支，不能调用重启/旧配置回滚
    stop_calls.clear()
    restart_calls.clear()
    busy_calls.clear()
    win.save_settings()
    app.processEvents()
    assert len(stop_calls) == 1 and len(restart_calls) == 0, (stop_calls, restart_calls)
    assert stop_calls[0][1] is False
    assert "正在停止自动保存…" in [x[0] for x in busy_calls], busy_calls
finally:
    core.snapshot = orig_snapshot
    core.has_capture_target = orig_has_target
    core.restart_capture_for_settings = orig_restart
    core.stop_capture = orig_stop
    win._run_busy = orig_run_busy

# 恢复默认全开并落盘，供语言重建与截图使用
for attr in ("chk_douyin_capture", "chk_bili_capture", "chk_browser_capture",
             "chk_browser_edge", "chk_browser_chrome"):
    getattr(win, attr).setChecked(True)
win.cmb_browser_reopen.setCurrentIndex(win.cmb_browser_reopen.findData(True))
win.save_client_options()
win.save_browser_options()
app.processEvents()

# 10. 截图（如设置了输出目录）便于人工核对排版
shot_dir = os.environ.get("V525_SHOT_DIR") or ""
if shot_dir:
    try:
        os.makedirs(shot_dir, exist_ok=True)
        win.tabs.setCurrentWidget(win.page_home)
        app.processEvents()
        win.grab().save(os.path.join(shot_dir, "off_v525_home_top.png"))
        sb = home_scroll.verticalScrollBar()
        sb.setValue(sb.maximum())
        app.processEvents()
        win.grab().save(os.path.join(shot_dir, "off_v525_home_bottom.png"))
        sb.setValue(0)
        app.processEvents()
    except Exception as e:
        errors.append(("shot", str(e)))

# 11. 语言重建：两栏控件、独立开关状态和文案都保留，不串栏、不丢失
win.chk_douyin_capture.setChecked(False)
win.save_client_options()
app.processEvents()
ui.set_language("en")
win._rebuild_ui_for_language()
app.processEvents()
assert [win.tabs.tabText(i) for i in range(win.tabs.count())] == [
    "Auto-save", "Link download", "Downloads", "Schedules", "Help", "Settings"]
for attr in client_attrs + web_attrs:
    assert win.page_home.isAncestorOf(getattr(win, attr)), attr
assert card_of(win.chk_douyin_capture) is not card_of(win.chk_browser_capture)
assert win.chk_douyin_capture.text() == "Douyin app auto-save"
assert win.chk_bili_capture.text() == "Bilibili app auto-save"
assert win.btn_save_client_options.text() == "Save app options"
assert win.btn_save_browser_options.text() == "Save web options"
assert win.chk_douyin_capture.isChecked() is False and win.chk_bili_capture.isChecked() is True
inner = home_scroll.widget()
app.processEvents()
assert inner.minimumSizeHint().width() <= home_scroll.viewport().width() + 2
win.tabs.setCurrentIndex(5)
app.processEvents()
_en_sc = win.tabs.widget(5).findChild(QScrollArea)
assert _en_sc.widget().minimumSizeHint().width() <= _en_sc.viewport().width() + 2
assert _en_sc.horizontalScrollBar().maximum() == 0
win.tabs.setCurrentIndex(0)
app.processEvents()
ui.set_language("zh")
win._rebuild_ui_for_language()
app.processEvents()
assert win.chk_douyin_capture.text() == "抖音客户端自动保存"
assert win.chk_bili_capture.text() == "B站客户端自动保存"
assert win.btn_save_client_options.text() == "保存客户端选项"
assert win.btn_save_browser_options.text() == "保存网页选项"
assert card_of(win.chk_douyin_capture) is not card_of(win.chk_browser_capture)
assert win.chk_douyin_capture.isChecked() is False

# 12. 帮助页包含新增的两条独立开关说明，搜索可命中
win.tabs.setCurrentWidget(win.page_info)
app.processEvents()
keys = [k for _row, k in win._help_rows]
assert any("客户端自动保存开关" in k for k in keys)
assert any("抖音客户端自动保存" in k for k in keys)
assert "v6.0.11" in win.lbl_help_foot.text()
win.edt_help_search.setText("抖音客户端自动保存")
app.processEvents()
assert any(row.isVisible() for row, key in win._help_rows if "抖音客户端自动保存" in key)
win.edt_help_search.setText("")

# 13. 帮助页与设置页都不横向溢出（设置页「下载参数」曾因单行过宽把右侧按钮挤出窗口）
for _idx in (4, 5):
    win.tabs.setCurrentIndex(_idx)
    app.processEvents()
    _sc = win.tabs.widget(_idx).findChild(QScrollArea)
    assert _sc is not None, _idx
    assert _sc.widget().minimumSizeHint().width() <= _sc.viewport().width() + 2, (
        _idx, _sc.widget().minimumSizeHint().width(), _sc.viewport().width())
    assert _sc.horizontalScrollBar().maximum() == 0, (_idx, _sc.horizontalScrollBar().maximum())

for t in ("timer_status", "timer_clip", "timer_auto"):
    try:
        getattr(win, t).stop()
    except Exception:
        pass
win.hide()
win.deleteLater()
app.processEvents()
print("GUI_V525_OFFSCREEN_OK tabs=6 split_cards=ok independent_flags=ok runtime_branch=ok lang_rebuild=ok help_rows=%d" % len(win._help_rows))