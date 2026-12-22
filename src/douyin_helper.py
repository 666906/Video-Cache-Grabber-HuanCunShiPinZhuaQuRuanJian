# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""缓存视频抓取软件 v3 · 图形界面（Qt / PySide6，便携精简版）

五个页签：
  · 自动保存：一键开启 / 停止（抖音 + 所选 Edge/Chrome）；已保存列表；打开保存文件夹
  · 网页视频：Edge / Chrome 勾选、安装状态、运行状态、记录；支持 B站/抖音网页/百度好看/YouTube/X 等
  · 链接下载：粘贴链接 / 自动识别剪贴板抖音链接，无水印原片/单文件 MP4 直下
  · 功能介绍：用日常说法说明每个功能做什么、怎么用
  · 设置：视频保存位置、链接下载位置、抖音/哔哩哔哩客户端程序、服务端口、自动恢复、剪贴板识别、退出行为
检查与日志收进「检查与日志」弹窗。

设计约束：
  · 绝不修改系统代理（只给抖音/浏览器进程加独立网络参数；Hiddify 等外部代理保留不动）
  · 不写任何开机自启
  · 退出软件默认停止保存服务并把抖音与浏览器恢复为普通联网
"""
import ctypes
import json
import os
import re
import sys
import threading
import time
import traceback
import urllib.parse

from PySide6.QtCore import Qt, QTimer, QObject, Signal, QUrl, QRect, QPoint, QSize
from PySide6.QtGui import QFont, QIcon, QDesktopServices, QPalette, QColor, QPixmap
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QLayout, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QPushButton, QFrame, QTabWidget, QTreeWidget, QTreeWidgetItem, QHeaderView, QTextEdit,
    QLineEdit, QProgressBar, QCheckBox, QComboBox, QSpinBox, QFileDialog, QMessageBox,
    QAbstractItemView, QScrollArea, QSizePolicy, QDialog, QListWidget, QListWidgetItem,
    QSystemTrayIcon, QMenu, QPlainTextEdit, QDoubleSpinBox, QStyle,
)

import app_core as core
import download_confirm as _download_confirm
import i18n as _i18n
import site_registry as _sites
try:
    import task_store as _task_store
except Exception:
    _task_store = None
try:
    import resource_filter as _resource_filter
except Exception:
    _resource_filter = None
from i18n import T, TF, get_language, set_language

APP_TITLE_CN = core.APP_NAME
APP_TITLE_EN = "Cache Video Capture"
VERSION = core.APP_VERSION


def app_title():
    return T(APP_TITLE_CN, APP_TITLE_EN)


class FlowLayout(QLayout):
    """自动换行标签布局：按可用宽度排满后换行，中英文长短站名都不会横向溢出。"""

    def __init__(self, parent=None, hspacing=6, vspacing=5):
        super().__init__(parent)
        self._items = []
        self._hspace = hspacing
        self._vspace = vspacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize(0, 0)
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect, test_only):
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = eff.x(), eff.y(), 0
        for item in self._items:
            w = item.widget()
            if w is not None and w.isHidden():
                continue
            hint = item.sizeHint()
            next_x = x + hint.width() + self._hspace
            if next_x - self._hspace > eff.right() + 1 and line_h > 0:
                x = eff.x()
                y += line_h + self._vspace
                next_x = x + hint.width() + self._hspace
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y() + m.bottom()


class FlowScrollArea(QScrollArea):
    """内容高度随自动换行布局变化：宽度改变时同步最小高度，保证纵向滚动能滚到最后一个网站。"""

    def sync_height(self):
        w = self.widget()
        if w is None or w.layout() is None:
            return
        width = self.viewport().width()
        if width <= 1:
            width = 960
        try:
            h = w.heightForWidth(width) if w.hasHeightForWidth() else -1
            if not h or h <= 0:
                lay = w.layout()
                h = lay.totalHeightForWidth(width) if lay.hasHeightForWidth() else lay.sizeHint().height()
            if h and h > 0 and abs(w.minimumHeight() - h) > 1:
                w.setMinimumHeight(int(h))
        except Exception:
            pass

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.sync_height()

QSS = """
QWidget#root { background: #f4f5f7; }
QWidget { font-family: "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif; font-size: 13px; color: #161823; }
QFrame#header { background: #ffffff; border-bottom: 1px solid #e4e7ec; }
QLabel#appTitle { color: #111827; font-size: 21px; font-weight: 800; }
QLabel#appSub { color: #6b7280; font-size: 12px; }
QLabel#pill { border-radius: 14px; padding: 6px 16px; font-size: 12px; font-weight: 700; background: #f1f3f5; color: #6b7280; }
QLabel#footer { color: #9aa3af; font-size: 11px; }
QTabWidget::pane { border: 1px solid #e2e5ea; background: #ffffff; border-radius: 12px; top: -1px; }
QTabBar::tab { background: transparent; color: #6b7280; padding: 10px 22px; font-size: 14px; font-weight: 700; border: none; border-bottom: 2px solid transparent; margin-right: 2px; }
QTabBar::tab:selected { color: #111827; border-bottom: 2px solid #fe2c55; background: #ffffff; }
QTabBar::tab:hover:!selected { color: #374151; }
QFrame#card { background: #ffffff; border: 1px solid #e5e7eb; border-radius: 12px; }
QFrame#infoBox { background: #f8f9fb; border: 1px solid #edf0f3; border-radius: 8px; }
QLabel#bigStatus { font-size: 26px; font-weight: 800; }
QLabel#msg { color: #6b7280; font-size: 13px; }
QLabel#stats { font-size: 13px; font-weight: 700; color: #374151; }
QLabel#hint { color: #8b93a1; font-size: 12px; }
QLabel#infoText { color: #4b5563; font-size: 12px; }
QLabel#sitePanelTitle { color: #111827; font-size: 13px; font-weight: 700; }
QLabel#siteCatTitle { color: #374151; font-size: 12px; font-weight: 700; }
QLabel#siteChip { background: #eef2ff; color: #3730a3; border: 1px solid #dbe3ff; border-radius: 9px; padding: 2px 7px; font-size: 12px; }
QLabel#siteChipSniff { background: #f3f4f6; color: #4b5563; border: 1px solid #e5e7eb; border-radius: 9px; padding: 2px 7px; font-size: 12px; }
QLabel#siteChipOffline { background: #f8f9fa; color: #9ca3af; border: 1px dashed #d1d5db; border-radius: 9px; padding: 2px 7px; font-size: 12px; }
QScrollArea#siteScroll { border: 1px solid #e5e7eb; border-radius: 8px; background: #fbfcfe; }
QLabel#statusText { color: #4b5563; font-size: 15px; }
QLabel#secTitle { font-size: 15px; font-weight: 700; color: #1f2937; }
QLabel#featureTitle { font-size: 14px; font-weight: 700; color: #111827; }
QLabel#featureDesc { font-size: 13px; color: #5b6472; }
QPushButton { background: #f1f3f5; color: #161823; border: none; border-radius: 7px; padding: 8px 15px; font-size: 13px; }
QPushButton:hover { background: #e4e7eb; }
QPushButton:pressed { background: #d5d9df; }
QPushButton:disabled { background: #e5e7eb; color: #9ca3af; }
QPushButton#outline { background: #ffffff; border: 1px solid #d7dce3; }
QPushButton#outline:hover { background: #f8f9fb; }
QPushButton#toggleBtn { border-radius: 10px; color: white; font-size: 17px; font-weight: 800; padding: 15px 26px; min-width: 220px; }
QPushButton#toggleBtn[state="off"] { background: #00a870; }
QPushButton#toggleBtn[state="off"]:hover { background: #008c5d; }
QPushButton#toggleBtn[state="on"] { background: #e5484d; }
QPushButton#toggleBtn[state="on"]:hover { background: #c93a3f; }
QPushButton#toggleBtn[state="abnormal"] { background: #d97706; }
QPushButton#toggleBtn[state="abnormal"]:hover { background: #b45309; }
QPushButton#toggleBtn[state="busy"] { background: #9ca3af; }
QPushButton#primary { background: #fe2c55; color: white; font-weight: 700; }
QPushButton#primary:hover { background: #e02048; }
QPushButton#green { background: #00a870; color: white; font-weight: 700; }
QPushButton#green:hover { background: #008c5d; }
QLineEdit { border: 1px solid #d5d9e0; border-radius: 7px; padding: 7px 10px; background: #ffffff; font-size: 13px; selection-background-color: #b9e3d2; }
QLineEdit:focus { border: 1px solid #00a870; }
QComboBox { border: 1px solid #d5d9e0; border-radius: 7px; padding: 6px 10px; background: #ffffff; }
QComboBox::drop-down { border: none; width: 22px; }
QSpinBox { border: 1px solid #d5d9e0; border-radius: 7px; padding: 6px 9px; background: #ffffff; }
QSpinBox::up-button, QSpinBox::down-button { width: 0px; height: 0px; border: none; }
QSpinBox::up-arrow, QSpinBox::down-arrow { width: 0px; height: 0px; }
QCheckBox { font-size: 13px; spacing: 8px; }
QTreeWidget { border: none; font-size: 13px; alternate-background-color: #fafbfc; outline: none; }
QTreeWidget::item { height: 34px; }
QTreeWidget::item:selected { background: #d6e9ff; color: #161823; }
QHeaderView::section { background: #f1f3f5; border: none; padding: 8px 8px; font-weight: 700; color: #4b5563; }
QTextEdit#console { background: #0f1117; color: #d7dce5; border: none; border-radius: 8px; font-family: "Consolas", "Cascadia Mono", monospace; font-size: 12px; selection-background-color: #334155; }
QTextEdit#diag { background: #ffffff; color: #1f2937; border: 1px solid #e2e5ea; border-radius: 8px; font-family: "Consolas", "Cascadia Mono", monospace; font-size: 12px; }
QProgressBar { background: #e5e7eb; border: none; border-radius: 5px; height: 10px; text-align: center; color: transparent; }
QProgressBar::chunk { background: #fe2c55; border-radius: 5px; }
QScrollArea { border: none; background: #ffffff; }
QWidget#settingsHolder { background: #ffffff; }
QDialog { background: #f4f5f7; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #c7cdd6; border-radius: 4px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #a8b0bc; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
"""


def _ok_span(text):
    return f'<span style="color:#00a870; font-weight:700;">{text}</span>'


def _off_span(text):
    return f'<span style="color:#6b7280;">{text}</span>'


def _warn_span(text):
    return f'<span style="color:#d97706; font-weight:700;">{text}</span>'


def _bad_span(text):
    return f'<span style="color:#e5484d; font-weight:700;">{text}</span>'


def _status_html(lines):
    return "".join(f'<p style="margin:0 0 4px 0;">{ln}</p>' for ln in lines)


def fmt_size(n):
    try:
        n = float(n)
    except Exception:
        return "-"
    if n >= 1048576:
        return f"{n / 1048576:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{int(n)} B"


def fmt_mtime(ts):
    try:
        t = time.localtime(ts)
        today = time.localtime()
        if (t.tm_year, t.tm_mon, t.tm_mday) == (today.tm_year, today.tm_mon, today.tm_mday):
            return f"{T('今天', 'Today')} {time.strftime('%H:%M', t)}"
        return time.strftime("%m-%d %H:%M", t)
    except Exception:
        return "-"


def resource_path(name):
    cands = []
    base = getattr(sys, "_MEIPASS", None)
    if base:
        cands.append(os.path.join(base, name))
    cands.append(os.path.join(core.APP_DIR, name))
    try:
        cands.append(os.path.join(os.path.dirname(os.path.abspath(sys.executable)), name))
    except Exception:
        pass
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def repolish(w):
    try:
        w.style().unpolish(w)
        w.style().polish(w)
    except Exception:
        pass


class Bridge(QObject):
    sig = Signal(str, object)


# ======================================================================
# 检查与日志弹窗
# ======================================================================
class DiagDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.bridge = Bridge()
        self.bridge.sig.connect(self._on_event)
        self.setWindowTitle(T("检查与日志", "Checks & Log"))
        self.resize(880, 700)
        self.setMinimumSize(720, 560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(9)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(win._btn(T("开始检查", "Run checks"), self.run_selfcheck, kind="green", bold=True))
        self.btn_repair = win._btn(T("恢复正常网络", "Recover network"), self._repair, kind="outline")
        bar.addWidget(self.btn_repair)
        bar.addWidget(win._btn(T("复制检查结果", "Copy results"), self.copy_diag))
        bar.addWidget(win._btn(T("打开数据目录", "Open data folder"), self.open_data_dir))
        bar.addWidget(win._btn(T("刷新日志", "Refresh log"), lambda: self.win.refresh_log(force=True)))
        bar.addStretch(1)
        lay.addLayout(bar)

        t1 = QLabel(T("检查结果", "Check results"))
        t1.setObjectName("secTitle")
        lay.addWidget(t1)
        self.txt_diag = QTextEdit()
        self.txt_diag.setObjectName("diag")
        self.txt_diag.setReadOnly(True)
        self.txt_diag.setFixedHeight(210)
        lay.addWidget(self.txt_diag)
        self.txt_diag.setPlainText(T("点「开始检查」检查程序组件、安全证书、服务端口、网络和保存位置。",
                                     "Click \"Run checks\" to verify components, security certificate, service port, network and save folder."))

        t2 = QLabel(T("运行日志（实时）", "Live log"))
        t2.setObjectName("secTitle")
        lay.addWidget(t2)
        self.txt_log = QTextEdit()
        self.txt_log.setObjectName("console")
        self.txt_log.setReadOnly(True)
        win._style_console_placeholder(self.txt_log)
        lay.addWidget(self.txt_log, 1)

        foot = QHBoxLayout()
        hint = QLabel(TF("数据目录：{data}\n配置：{cfg}", "Data folder: {data}\nConfig: {cfg}",
                         data=core.DATA_DIR, cfg=core.CONFIG))
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        hint.setTextInteractionFlags(Qt.TextSelectableByMouse)
        foot.addWidget(hint, 1)
        lay.addLayout(foot)
        self.set_log_text(win._last_log_text or T("（暂无保存记录）", "(No capture records yet)"))

    def set_log_text(self, text):
        if self.txt_log.toPlainText() != text:
            sb = self.txt_log.verticalScrollBar()
            self.txt_log.setPlainText(text)
            sb.setValue(sb.maximum())

    def _on_event(self, kind, data):
        if kind == "diag_done":
            self.txt_diag.setPlainText(str(data))

    def run_selfcheck(self):
        self.txt_diag.setPlainText(T("正在自检…", "Running checks…"))
        cfg = dict(self.win.cfg)
        lg = get_language()

        # [Author Watermark] Glum Ghost (666906) · GitHub: https://github.com/666906 · 欢迎关注 / Follow on GitHub
        def worker():
            try:
                text = core.format_diagnostics(core.run_diagnostics(cfg, lang=lg), lang=lg)
            except Exception:
                text = T("自检出错：\n", "Check failed:\n") + traceback.format_exc()
            self.bridge.sig.emit("diag_done", text)

        threading.Thread(target=worker, daemon=True).start()

    def _repair(self):
        self.win.on_repair()

    def copy_diag(self):
        diag = self.txt_diag.toPlainText().strip()
        extra = TF("\n\n[{name} v{ver}] 状态快照：\n{snap}\n配置：{cfg}\n程序目录：{app}\n数据目录：{data}",
                   "\n\n[{name} v{ver}] State snapshot:\n{snap}\nConfig: {cfg}\nApp folder: {app}\nData folder: {data}",
                   name=app_title(), ver=VERSION, snap=self.win.snap, cfg=self.win.cfg,
                   app=core.APP_DIR, data=core.DATA_DIR)
        try:
            QApplication.clipboard().setText(diag + extra)
            QMessageBox.information(self, T("已复制", "Copied"), T("诊断信息已复制到剪贴板。", "Diagnostic information copied to clipboard."))
        except Exception as e:
            QMessageBox.warning(self, T("复制失败", "Copy failed"), str(e))

    def open_data_dir(self):
        try:
            os.makedirs(core.DATA_DIR, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(core.DATA_DIR))
        except Exception as e:
            QMessageBox.warning(self, T("打不开目录", "Could not open folder"), str(e))


# ======================================================================
# 主窗口
# ======================================================================
class MainWindow(QMainWindow):
    def __init__(self, smoke=False):
        super().__init__()
        self.smoke = smoke
        self.cfg = core.load_config()
        set_language(self.cfg.get("language", "zh"))
        self.snap = {"state": "off", "port": self.cfg.get("port", 8080)}
        self.busy = False
        self.busy_text = ""
        self.prev_state = None
        self.last_log_size = -1
        self._last_log_text = ""
        self._last_browser_log_text = ""
        self.saved_items = []
        self._saved_sig = None
        self.dl_running = False
        self.dl_job = 0
        self.dl_cancel = None
        self.dl_proc_holder = {}
        # v4.8.0 链接下载队列（多链接顺序排队，逐个任务取消/重试）
        self._link_queue = []
        self._link_paused = {}
        self._link_active = None
        self._link_seq = 0
        self._closing = False
        # v4.8.0 任务中心状态
        self._task_rows = {}
        self._task_selected_ids = []
        self._task_file_sig = None
        self.clip_handled = set()
        self.clip_initialized = False
        self.last_clip = ""
        self._reset_browser_defaults_pending = False
        self.diag_dialog = None
        # v4.7.0 识别记录 / 预览 / 通知状态
        self._rec_records = []
        self._rec_filtered = []
        self._rec_by_key = {}
        self._selected_record_key = ""
        self._thumb_token = 0
        self._thumb_request_path = ""
        self._notify_pos = core.autolog_size()
        self._notify_recent = {}
        self._rec_file_sig = None
        self._tray = None
        self._tray_menu = None
        self.msg_default = T(
            "点击「开启自动保存」，在抖音、哔哩哔哩电脑客户端或浏览器里播放视频，完整视频会自动保存到电脑。停止后会恢复普通联网，不会改动系统代理。",
            "Click \"Start auto-save\" and play videos in Douyin, the Bilibili desktop app, or a browser — complete videos are saved to your PC automatically. Stopping restores normal networking and never changes the system proxy.")
        self.msg_text = self.msg_default
        self.msg_ok = True

        # 启动时自动识别抖音与哔哩哔哩客户端（找不到也没关系，设置里可重新识别/手动选择）
        if not core._is_douyin_exe(self.cfg.get("douyin_exe") or ""):
            try:
                core.ensure_douyin_exe(self.cfg)
            except Exception:
                pass
        if self.cfg.get("bili_capture", True) and not core._is_bili_exe(self.cfg.get("bili_exe") or ""):
            try:
                core.ensure_bili_exe(self.cfg)
            except Exception:
                pass

        self.setWindowTitle(TF("{name}  v{ver}", "{name}  v{ver}", name=app_title(), ver=VERSION))
        self.setMinimumSize(960, 660)
        self.resize(1120, 780)
        ic = resource_path("app_icon.ico")
        if ic:
            self.setWindowIcon(QIcon(ic))

        self.bridge = Bridge()
        self.bridge.sig.connect(self.on_ui_event)

        self._build_ui()
        self.edt_douyin_exe.setText(self.cfg.get("douyin_exe") or "")
        self.edt_bili_exe.setText(self.cfg.get("bili_exe") or "")
        self._update_auto_label()
        self._update_bili_label()
        if (not core._is_douyin_exe(self.cfg.get("douyin_exe") or "")
                and not core._is_bili_exe(self.cfg.get("bili_exe") or "")
                and not core.selected_browsers(self.cfg)):
            self.set_msg(T("还没有识别到抖音或哔哩哔哩客户端，也没有可用的 Edge/Chrome 浏览器：请到「设置」识别程序，或在「网页视频」勾选浏览器。",
                       "Neither Douyin nor the Bilibili desktop app was detected, and no Edge/Chrome browser is available. Detect apps in Settings or select a browser under Web Video."), ok=False)
        self._apply_snapshot(core.snapshot(self.cfg), initial=True)
        self.refresh_saved()
        try:
            self.refresh_records()
        except Exception:
            pass
        try:
            self.refresh_tasks()
        except Exception:
            pass
        self.refresh_log(force=True)
        if getattr(core, "psutil", None) is None:
            self.set_msg(T("程序组件加载异常（缺少 psutil），无法可靠识别进程和端口，请重新下载完整便携版。",
                           "Program component error (psutil missing): processes and ports cannot be detected reliably. Download the complete portable build again."),
                         ok=False)

        self.timer_status = QTimer(self)
        self.timer_status.timeout.connect(self.poll_status)
        self.timer_status.start(900)
        self.timer_clip = QTimer(self)
        self.timer_clip.timeout.connect(self.clip_tick)
        self.timer_clip.start(1000)
        # v5.1.0：定时计划 / 目录监控 / 持久化队列恢复 / 托盘后台监控
        self.timer_auto = QTimer(self)
        self.timer_auto.timeout.connect(self._auto_tick)
        self.timer_auto.start(15000)
        try:
            self._restore_link_queue()
        except Exception:
            pass
        try:
            self._auto_resume_failed_once()
        except Exception:
            pass
        try:
            if self.cfg.get("keep_monitor_in_tray"):
                self._setup_tray()
        except Exception:
            pass

    # ================================================================== 界面搭建
    def _build_ui(self):
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        head = QFrame()
        head.setObjectName("header")
        head.setFixedHeight(70)
        hl = QHBoxLayout(head)
        hl.setContentsMargins(24, 8, 24, 8)
        tl = QVBoxLayout()
        tl.setSpacing(2)
        t1 = QLabel(app_title())
        t1.setObjectName("appTitle")
        t2 = QLabel(T("抖音 / 哔哩哔哩客户端 / 网页视频 / 链接下载 · 自动保存",
                      "Douyin / Bilibili app / Web video / Link download · Auto-save"))
        t2.setObjectName("appSub")
        tl.addWidget(t1)
        tl.addWidget(t2)
        hl.addLayout(tl)
        hl.addStretch(1)
        self.lbl_pill = QLabel(T("● 已停止", "● Stopped"))
        self.lbl_pill.setObjectName("pill")
        hl.addWidget(self.lbl_pill)
        outer.addWidget(head)

        wrap = QVBoxLayout()
        wrap.setContentsMargins(16, 10, 16, 4)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        wrap.addWidget(self.tabs)
        outer.addLayout(wrap, 1)

        self.page_home = QWidget()
        self.page_browser = QWidget()
        self.page_link = QWidget()
        self.page_tasks = QWidget()
        self.page_records = QWidget()
        self.page_info = QWidget()
        self.page_set = QWidget()
        self._build_home(self.page_home)
        self._build_browser(self.page_browser)
        self._build_link(self.page_link)
        self._build_tasks(self.page_tasks)
        self._build_records(self.page_records)
        self._build_info(self.page_info)
        self._build_settings(self.page_set)
        self.tabs.addTab(self.page_home, T("自动保存", "Auto-save"))
        self.tabs.addTab(self.page_browser, T("网页视频", "Web video"))
        self.tabs.addTab(self.page_link, T("链接下载", "Link download"))
        self.tabs.addTab(self.page_tasks, T("任务中心", "Tasks"))
        self.tabs.addTab(self.page_records, T("识别记录", "Records"))
        self.tabs.addTab(self.page_info, T("功能介绍", "Features"))
        self.tabs.addTab(self.page_set, T("设置", "Settings"))
        self.tabs.currentChanged.connect(self._on_tab_changed)

        foot = QHBoxLayout()
        foot.setContentsMargins(20, 2, 20, 8)
        self.lbl_foot = QLabel(TF(
            "v{ver}  ·  便携版  ·  不修改系统代理  ·  不设置开机自启  ·  作者：Glum Ghost (666906)  ·  GitHub：github.com/666906（欢迎关注）",
            "v{ver}  ·  Portable  ·  Never changes the system proxy  ·  No startup entry  ·  By Glum Ghost (666906)  ·  GitHub: github.com/666906 (follow!)",
            ver=VERSION))
        self.lbl_foot.setObjectName("footer")
        foot.addWidget(self.lbl_foot)
        foot.addStretch(1)
        outer.addLayout(foot)

    def _btn(self, text, slot, kind=None, bold=False):
        b = QPushButton(text)
        if kind:
            b.setObjectName(kind)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(slot)
        if bold:
            f = b.font()
            f.setBold(True)
            b.setFont(f)
        return b

    def _style_console_placeholder(self, w):
        try:
            pal = w.palette()
            pal.setColor(QPalette.PlaceholderText, QColor("#8b93a1"))
            w.setPalette(pal)
        except Exception:
            pass

    # ================================================================== 自动保存页
    def _build_home(self, page):
        lay = QVBoxLayout(page)
        lay.setContentsMargins(20, 16, 20, 14)
        lay.setSpacing(10)

        card = QFrame()
        card.setObjectName("card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(24, 18, 24, 16)
        cl.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(6)
        self.lbl_big = QLabel(T("● 已停止", "● Stopped"))
        self.lbl_big.setObjectName("bigStatus")
        self.lbl_big.setStyleSheet("color: #6b7280;")
        self.lbl_msg = QLabel(self.msg_text)
        self.lbl_msg.setObjectName("msg")
        self.lbl_msg.setWordWrap(True)
        self.lbl_msg.setMinimumHeight(36)
        self.lbl_msg.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        left.addWidget(self.lbl_big)
        left.addWidget(self.lbl_msg)
        top.addLayout(left, 1)
        self.btn_toggle = QPushButton(T("▶  开启自动保存", "▶  Start auto-save"))
        self.btn_toggle.setObjectName("toggleBtn")
        self.btn_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_toggle.setProperty("state", "off")
        self.btn_toggle.clicked.connect(self.on_toggle)
        top.addWidget(self.btn_toggle, 0, Qt.AlignVCenter)
        # 保存队列暂停/继续（v4.0.0）：暂停后不再处理新任务，正在下载的任务先完成
        self.btn_queue_pause = QPushButton(T("⏸ 暂停保存队列", "⏸ Pause queue"))
        self.btn_queue_pause.setCursor(Qt.PointingHandCursor)
        self.btn_queue_pause.clicked.connect(self.on_toggle_queue_pause)
        self.btn_queue_pause.setToolTip(T(
            "暂停后不再处理新的保存任务（正在下载的任务会先完成），新任务留在队列里不丢失；点「继续保存队列」后按原顺序继续。",
            "When paused, new save tasks are not processed (the task in progress finishes first) and stay queued; click Resume to continue in order."))
        top.addWidget(self.btn_queue_pause, 0, Qt.AlignVCenter)
        cl.addLayout(top)

        infobox = QFrame()
        infobox.setObjectName("infoBox")
        il = QVBoxLayout(infobox)
        il.setContentsMargins(16, 10, 16, 10)
        il.setSpacing(4)
        self.lbl_info = QLabel("")
        self.lbl_info.setObjectName("statusText")
        self.lbl_info.setTextFormat(Qt.RichText)
        self.lbl_info.setWordWrap(True)
        il.addWidget(self.lbl_info)
        cl.addWidget(infobox)

        client_row = QHBoxLayout()
        client_row.setSpacing(10)
        client_row.addWidget(QLabel(T("客户端重启方式：", "Client reopen mode:")))
        self.cmb_client_reopen = QComboBox()
        self.cmb_client_reopen.addItem(
            T("自动重启（默认，仅重开已打开的）",
              "Auto (default, running only)"), True)
        self.cmb_client_reopen.addItem(
            T("手动重启（点按钮才重开）",
              "Manual (reopen button only)"), False)
        self.cmb_client_reopen.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_client_reopen.setMinimumContentsLength(24)
        self.cmb_client_reopen.currentIndexChanged.connect(self.on_client_reopen_changed)
        client_row.addWidget(self.cmb_client_reopen)
        self.btn_restart_clients = self._btn(
            T("重新打开所选客户端", "Reopen selected clients"), self.restart_clients_now, kind="outline")
        client_row.addWidget(self.btn_restart_clients)
        client_row.addStretch(1)
        cl.addLayout(client_row)
        client_hint = QLabel(T(
            "只重开开启时已打开的客户端，未打开的不会主动弹出；哔哩哔哩客户端保持普通联网。",
            "Only clients already running are reopened; closed apps are never launched. The Bilibili app keeps normal networking."))
        client_hint.setObjectName("hint")
        client_hint.setWordWrap(True)
        cl.addWidget(client_hint)
        lay.addWidget(card)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(self._btn(T("打开保存文件夹", "Open save folder"), self.open_save_folder))
        bar.addWidget(self._btn(T("播放所选", "Play selected"), self.play_selected))
        bar.addWidget(self._btn(T("刷新列表", "Refresh list"), lambda: self.refresh_saved()))
        bar.addWidget(self._btn(T("检查与日志", "Checks & Log"), self.open_diag, kind="outline"))
        hint = QLabel(T("双击列表中的视频可直接播放", "Double-click a video in the list to play it"))
        hint.setObjectName("hint")
        bar.addSpacing(4)
        bar.addWidget(hint)
        bar.addStretch(1)
        lay.addLayout(bar)

        self.lbl_stats = QLabel("")
        self.lbl_stats.setObjectName("stats")
        self.lbl_stats.setWordWrap(True)
        lay.addWidget(self.lbl_stats)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels([T("保存时间", "Saved"), T("标题", "Title"), T("大小", "Size")])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hdr = self.tree.header()
        hdr.setSectionResizeMode(QHeaderView.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        self.tree.setColumnWidth(0, 120)
        self.tree.setColumnWidth(2, 100)
        self.tree.itemDoubleClicked.connect(lambda *a: self.play_selected())
        lay.addWidget(self.tree, 1)
        self._load_client_reopen_to_ui()

    # ================================================================== 网页视频页
    def _build_browser(self, page):
        # 网页视频页内容较多：放入纵向滚动区，窗口较矮时也不会挤压/重叠控件
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("settingsHolder")
        scroll.setWidget(inner)
        outer.addWidget(scroll)
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(20, 16, 20, 14)
        lay.setSpacing(10)

        card = QFrame()
        card.setObjectName("card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(22, 16, 22, 16)
        cl.setSpacing(9)
        title = QLabel(T("网页视频与哔哩哔哩客户端自动保存", "Web video & Bilibili desktop auto-save"))
        title.setObjectName("secTitle")
        cl.addWidget(title)

        desc = QLabel(T(
            "播放 Edge/Chrome 网页视频或哔哩哔哩客户端视频时自动保存，不修改系统代理。\n"
            "自动重启（默认）只重开当前已打开的所选浏览器，未打开的绝不拉起；手动模式点「重新打开所选浏览器」也只重启已打开的浏览器（保留登录和标签页）。\n"
            "播放中切换清晰度自动保留更高清版本，切换视频分别保存、不混流；部分内容需要先登录对应账号（付费 DRM 除外）。",
            "Saves web videos played in Edge/Chrome and Bilibili desktop videos automatically; never changes the system proxy.\n"
            "Auto (default) reopens only selected browsers that currently have an open window; closed browsers are never launched. Manual mode's \"Reopen selected browsers\" also restarts open browsers only (sign-ins and tabs kept).\n"
            "Quality changes keep the higher-quality copy; switching videos saves each separately without mixing streams. Some content needs sign-in (paid DRM excluded)."))
        desc.setObjectName("infoText")
        desc.setTextFormat(Qt.PlainText)
        desc.setWordWrap(True)
        cl.addWidget(desc)

        # ---- 支持网站分类（每个网站名单独展示）----
        site_panel = QFrame()
        site_panel.setObjectName("infoBox")
        spl = QVBoxLayout(site_panel)
        spl.setContentsMargins(12, 8, 12, 8)
        spl.setSpacing(5)
        n_sites = _sites.count_active_sites()
        _n_off = len(_sites.offline_sites())
        spt = QLabel(TF("支持网站分类（{n} 个可用站点，每个网站单独列出；另有 {off} 个已停运站点灰显标注）",
                        "Supported sites by category ({n} available sites, each listed separately; {off} shut-down sites shown greyed out)",
                        n=n_sites, off=_n_off))
        spt.setObjectName("sitePanelTitle")
        spl.addWidget(spt)
        legend = QLabel(T("蓝色 = 专用适配/页面解析；灰色 = 通用媒体嗅探。未列出的普通网站播放标准 MP4/FLV/HLS/DASH 时也会抓取；直播默认录到结束。",
                          "Blue = dedicated adapter/parser; grey = generic sniffing. Unlisted sites are also captured for standard MP4/FLV/HLS/DASH; live streams record until they end."))
        legend.setObjectName("hint")
        legend.setWordWrap(True)
        spl.addWidget(legend)
        site_scroll = FlowScrollArea()
        site_scroll.setObjectName("siteScroll")
        site_scroll.setWidgetResizable(True)
        site_scroll.setMinimumHeight(112)
        site_scroll.setMaximumHeight(150)
        site_holder = QWidget()
        site_holder.setObjectName("settingsHolder")
        svl = QVBoxLayout(site_holder)
        svl.setContentsMargins(10, 8, 10, 8)
        svl.setSpacing(6)
        for cat in _sites.CATEGORIES:
            cat_row = QHBoxLayout()
            cat_row.setSpacing(6)
            ct = QLabel(T(cat["zh"], cat["en"]))
            ct.setObjectName("siteCatTitle")
            cat_row.addWidget(ct)
            cc = QLabel("(%d)" % len(cat["sites"]))
            cc.setObjectName("hint")
            cat_row.addWidget(cc)
            cat_row.addStretch(1)
            svl.addLayout(cat_row)
            flow_host = QWidget()
            flow_host.setObjectName("siteFlowHost")
            grid = FlowLayout(flow_host, hspacing=6, vspacing=5)
            sp = flow_host.sizePolicy()
            sp.setHeightForWidth(True)
            flow_host.setSizePolicy(sp)
            for idx, site in enumerate(cat["sites"]):
                chip = QLabel(T(site["zh"], site["en"]) + (T("（已停运）", " (offline)") if site.get("offline") else ""))
                if site.get("offline"):
                    chip.setObjectName("siteChipOffline")
                else:
                    chip.setObjectName("siteChipSniff" if site.get("mode") == "sniff" else "siteChip")
                chip.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
                if site.get("offline"):
                    chip.setToolTip(T("该站点已停服/域名失效，不再计入可用适配：" + str(site.get("offline_zh") or ""),
                                      "This site is offline and no longer counted as supported: " + str(site.get("offline_en") or "")))
                elif site.get("mode") == "sniff":
                    chip.setToolTip(T("通用媒体嗅探：播放时抓取 MP4/WebM/FLV/HLS/DASH",
                                      "Generic media sniffing: captures MP4/WebM/FLV/HLS/DASH during playback"))
                elif site.get("mode") == "special":
                    chip.setToolTip(T("专用适配：页面识别/API 识别，失败时由媒体嗅探兜底",
                                      "Dedicated adapter: page/API detection with media-sniffing fallback"))
                else:
                    chip.setToolTip(T("页面解析型：自动识别页面并交给 yt-dlp 解析下载",
                                      "Page parser: detects the page and downloads via yt-dlp"))
                grid.addWidget(chip)
            svl.addWidget(flow_host)
        svl.addStretch(1)
        site_scroll.setWidget(site_holder)
        site_scroll.sync_height()
        QTimer.singleShot(0, site_scroll.sync_height)
        spl.addWidget(site_scroll)
        cl.addWidget(site_panel)
        self.site_scroll = site_scroll

        self.chk_browser_capture = QCheckBox(T("启用网页视频自动保存（与抖音共用首页的「开启自动保存」）",
                                                "Enable web video auto-save (shares the Auto-save switch on the home page)"))
        self.chk_browser_capture.toggled.connect(self._sync_browser_checks)
        cl.addWidget(self.chk_browser_capture)

        browser_row = QHBoxLayout()
        browser_row.setSpacing(24)
        self.chk_browser_edge = QCheckBox("Edge")
        self.chk_browser_chrome = QCheckBox("Chrome")
        browser_row.addWidget(self.chk_browser_edge)
        browser_row.addWidget(self.chk_browser_chrome)
        browser_row.addStretch(1)
        cl.addLayout(browser_row)

        reopen_row = QHBoxLayout()
        reopen_row.setSpacing(10)
        reopen_row.addWidget(QLabel(T("浏览器重启方式：", "Browser reopen mode:")))
        self.cmb_browser_reopen = QComboBox()
        self.cmb_browser_reopen.addItem(T("自动重启（默认，仅重开已打开的）",
                                          "Auto (default, running only)"), True)
        self.cmb_browser_reopen.addItem(T("手动重启（点按钮才重开）",
                                          "Manual (reopen button)"), False)
        self.cmb_browser_reopen.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_browser_reopen.setMinimumContentsLength(24)
        reopen_row.addWidget(self.cmb_browser_reopen)
        reopen_row.addStretch(1)
        cl.addLayout(reopen_row)

        bili_row = QHBoxLayout()
        bili_row.setSpacing(10)
        self.chk_bili_capture = QCheckBox(T("哔哩哔哩电脑客户端（在客户端里看视频也自动保存，默认开启）",
                                           "Bilibili desktop app (also save videos watched in the app; on by default)"))
        bili_row.addWidget(self.chk_bili_capture)
        bili_row.addStretch(1)
        cl.addLayout(bili_row)

        ds_box = QFrame()
        ds_box.setObjectName("infoBox")
        dsl = QVBoxLayout(ds_box)
        dsl.setContentsMargins(12, 8, 12, 8)
        dsl.setSpacing(5)
        dsl.addWidget(QLabel(T("任意页面深度嗅探（可选，一次授权 30 分钟）",
                               "Deep sniff any page (optional, 30-minute one-off authorization)")))
        ds_row = QHBoxLayout()
        ds_row.setSpacing(8)
        self.edt_deep_url = QLineEdit()
        self.edt_deep_url.setPlaceholderText(T("粘贴任意视频网页链接，用已走抓流服务的 Edge/Chrome 新窗口打开并深度嗅探",
                                               "Paste any video page URL; opens in a new Edge/Chrome window through the capture proxy"))
        self.edt_deep_url.returnPressed.connect(self.open_deep_sniff_url_now)
        ds_row.addWidget(self.edt_deep_url, 1)
        ds_row.addWidget(self._btn(T("深度嗅探打开", "Deep-sniff open"), self.open_deep_sniff_url_now, kind="outline"))
        dsl.addLayout(ds_row)
        _dsh = QLabel(T("需要先在首页开启自动保存；仅对本次输入的域名临时放行只读页面脚本（不自动关闭现有窗口，不改写站点请求）。",
                        "Start auto-save on the home page first. Only the entered page host is temporarily allowlisted for the read-only page script (existing windows are never closed and site requests are not rewritten)."))
        _dsh.setObjectName("hint")
        _dsh.setWordWrap(True)
        dsl.addWidget(_dsh)
        cl.addWidget(ds_box)

        self.lbl_browser_installed = QLabel("")
        self.lbl_browser_installed.setObjectName("hint")
        self.lbl_browser_installed.setWordWrap(True)
        self.lbl_browser_installed.setTextInteractionFlags(Qt.TextSelectableByMouse)
        cl.addWidget(self.lbl_browser_installed)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self._btn(T("保存选项", "Save options"), self.save_browser_options, kind="green", bold=True))
        self.btn_restart_browsers = self._btn(T("重新打开所选浏览器", "Reopen selected browsers"), self.restart_browsers_now, kind="outline")
        row.addWidget(self.btn_restart_browsers)
        hint = QLabel(T("仅重启当前已打开的浏览器，不会拉起未打开的浏览器；重开时保留登录状态和标签页；有未保存的网页请先保存。",
                        "Only browsers with an open window are restarted; closed browsers are never launched. Sign-ins and tabs are kept; save unsaved pages first."))
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        row.addWidget(hint, 1)
        cl.addLayout(row)

        self.lbl_browser_runtime = QLabel("")
        self.lbl_browser_runtime.setObjectName("statusText")
        self.lbl_browser_runtime.setTextFormat(Qt.RichText)
        self.lbl_browser_runtime.setWordWrap(True)
        cl.addWidget(self.lbl_browser_runtime)
        lay.addWidget(card)

        lt = QLabel(T("保存记录", "Capture log"))
        lt.setObjectName("secTitle")
        lay.addWidget(lt)
        self.txt_browser_log = QTextEdit()
        self.txt_browser_log.setObjectName("console")
        self.txt_browser_log.setReadOnly(True)
        self.txt_browser_log.setPlaceholderText(T(
            "开启自动保存后（手动重启模式，或自动模式下浏览器当时未打开时，再点「重新打开所选浏览器」），在 Edge/Chrome 里播放网页视频，或在哔哩哔哩电脑客户端里看视频，这里会显示识别、保存进度和结果…",
            "After auto-save starts (click \"Reopen selected browsers\" first in Manual mode, or in Auto mode when the browser was not open at start), play web videos in Edge/Chrome or videos in the Bilibili desktop app — detection, progress and results appear here…"))
        self._style_console_placeholder(self.txt_browser_log)
        lay.addWidget(self.txt_browser_log, 1)

        foot = QHBoxLayout()
        bh = QLabel(T("更详细的检查信息在首页「检查与日志」；网页视频和哔哩哔哩客户端视频都会保存到设置中的「视频保存位置」。",
                      "Detailed checks are under \"Checks & Log\" on the home page; web and Bilibili desktop videos are saved to the \"Video save folder\" set in Settings."))
        bh.setObjectName("hint")
        foot.addWidget(bh)
        foot.addStretch(1)
        lay.addLayout(foot)

        self._load_browser_options_to_ui()
        self._update_browser_labels()

    def open_deep_sniff_url_now(self):
        u = ""
        try:
            u = self.edt_deep_url.text().strip() or core.extract_url(QApplication.clipboard().text())
        except Exception:
            u = ""
        if not u:
            QMessageBox.warning(self, T("没有链接", "No link"), T("请先粘贴一个网页链接。", "Paste a page URL first."))
            return
        if not core.feature_on(self.cfg, "deep_sniff_cache") or not core.feature_on(self.cfg, "page_deep_sniff"):
            QMessageBox.information(self, T("深度嗅探已关闭", "Deep sniff is off"),
                                    T("请到「设置 → 功能开关」开启「页面级深度嗅探」和「深度嗅探内容缓存」。",
                                      "Enable \"Page-level deep sniff\" and \"Deep sniff content cache\" in Settings → Feature switches first."))
            return
        ok, msg = core.open_url_for_deep_sniff(self.cfg, u)
        if ok:
            try:
                self.edt_deep_url.clear()
            except Exception:
                pass
            self.set_msg("✔ " + msg, ok=True)
            self._show_notification(T("深度嗅探已开启", "Deep sniff opened"), msg, "info")
        else:
            QMessageBox.warning(self, T("无法打开深度嗅探", "Could not open deep sniff"), msg)

    def _load_browser_options_to_ui(self):
        self.chk_browser_capture.setChecked(bool(self.cfg.get("browser_capture", True)))
        self.chk_browser_edge.setChecked(bool(self.cfg.get("browser_edge", True)))
        self.chk_browser_chrome.setChecked(bool(self.cfg.get("browser_chrome", True)))
        self.chk_bili_capture.setChecked(bool(self.cfg.get("bili_capture", True)))
        if hasattr(self, "cmb_browser_reopen"):
            idx = self.cmb_browser_reopen.findData(bool(self.cfg.get("browser_auto_reopen", True)))
            self.cmb_browser_reopen.setCurrentIndex(max(0, idx))
        self._sync_browser_checks()

    def _sync_browser_checks(self, *_a):
        try:
            on = self.chk_browser_capture.isChecked()
            self.chk_browser_edge.setEnabled(on)
            self.chk_browser_chrome.setEnabled(on)
        except Exception:
            pass

    def _update_browser_labels(self):
        try:
            inst = core.detect_browsers()
            e = inst.get("edge") or ""
            c = inst.get("chrome") or ""
            bexe = (self.cfg.get("bili_exe") if core._is_bili_exe(self.cfg.get("bili_exe") or "")
                    else core.detect_bili_exe(""))
            parts = []
            if e:
                parts.append(TF("Edge：{p}", "Edge: {p}", p=e))
            if c:
                parts.append(TF("Chrome：{p}", "Chrome: {p}", p=c))
            if bexe:
                parts.append(TF("哔哩哔哩客户端：{p}", "Bilibili app: {p}", p=bexe))
            self.lbl_browser_installed.setText("    ".join(parts))
            self.lbl_browser_installed.setVisible(bool(parts))
        except Exception:
            pass

    def _update_browser_runtime(self, snap):
        if not hasattr(self, "lbl_browser_runtime"):
            return
        up = snap.get("upstream") or {}
        if up.get("direct"):
            up_html = _off_span(T("○ 仅直连", "○ Direct only"))
        elif up.get("url"):
            up_html = _ok_span(T("● 已连接", "● Connected"))
        elif up.get("stale"):
            up_html = _warn_span(T("⚠ 代理异常", "⚠ Proxy abnormal"))
        else:
            up_html = _off_span(T("○ 未连接", "○ Not connected"))
        b = snap.get("browsers") or {}
        parts = []
        for key, name in (("edge", "Edge"), ("chrome", "Chrome")):
            bi = b.get(key) or {}
            if not bi.get("installed"):
                state = _off_span(T("未安装", "Not installed"))
            elif not self.cfg.get("browser_capture", True):
                state = _off_span(T("未启用", "Disabled"))
            elif not self.cfg.get(f"browser_{key}", True):
                state = _off_span(T("未勾选", "Not selected"))
            elif bi.get("proxied_on_port"):
                state = _ok_span(T("● 自动保存中", "● Capturing"))
            elif bi.get("proxied"):
                state = _warn_span(T("⚠ 端口不符", "⚠ Port mismatch"))
            elif snap.get("running") and bi.get("running"):
                if self.cfg.get("browser_auto_reopen", True):
                    state = _off_span(T("○ 待连接（自动重启未完成，点「重新打开所选浏览器」）",
                                        "○ Not connected (auto-reopen pending; click Reopen)"))
                else:
                    state = _off_span(T("○ 待连接（手动重启模式，点「重新打开所选浏览器」）",
                                        "○ Not connected (manual mode; click Reopen)"))
            elif snap.get("running"):
                if self.cfg.get("browser_auto_reopen", True):
                    state = _off_span(T("○ 未运行（不会主动打开；打开后点「重新打开所选浏览器」接入）",
                                        "○ Not running (never launched automatically; open it, then click Reopen)"))
                else:
                    state = _off_span(T("○ 未运行（手动重启模式；需要时点「重新打开所选浏览器」）",
                                        "○ Not running (manual mode; click Reopen when needed)"))
            elif bi.get("running"):
                state = _off_span(T("○ 普通模式", "○ Normal mode"))
            else:
                state = _off_span(T("○ 未运行", "○ Not running"))
            parts.append(f"{name}{T('：', ': ')}{state}")
        bili = snap.get("bili") or {}
        if not bili.get("installed"):
            bstate = _off_span(T("未检测到", "Not detected"))
        elif not self.cfg.get("bili_capture", True):
            bstate = _off_span(T("未启用", "Disabled"))
        elif bili.get("watching"):
            bstate = _ok_span(T("● 自动保存中", "● Capturing"))
        elif bili.get("running"):
            bstate = _off_span(T("○ 普通模式（等待开启）", "○ Normal mode (waiting for start)"))
        else:
            bstate = _off_span(T("○ 未运行", "○ Not running"))
        parts.append(f"{T('哔哩哔哩客户端', 'Bilibili app')}{T('：', ': ')}{bstate}")
        state = snap.get("state", "off")
        if snap.get("running") or state == "on":
            auto_html = _ok_span(T("● 已开启", "● On"))
        elif state == "abnormal":
            auto_html = _warn_span(T("● 异常", "● Abnormal"))
        else:
            auto_html = _off_span(T("○ 未开启", "○ Off"))
        worker_html = _ok_span(T("● 运行中", "● Running")) if snap.get("browser_worker") else _off_span(T("○ 空闲", "○ Idle"))
        self.lbl_browser_runtime.setText(_status_html([
            f"{T('自动保存', 'Auto-save')}{T('：', ': ')}{auto_html}&nbsp;&nbsp;&nbsp;&nbsp;{T('保存任务', 'Save worker')}{T('：', ': ')}{worker_html}",
            T("浏览器与客户端：", "Browsers & apps: ") + "&nbsp;&nbsp;&nbsp;&nbsp;".join(parts),
            f"{T('海外网站网络', 'Overseas network')}{T('：', ': ')}{up_html}",
        ]))

    def save_browser_options(self):
        if self.busy:
            return
        old = dict(self.cfg)
        new = dict(old)
        new["browser_capture"] = bool(self.chk_browser_capture.isChecked())
        new["browser_edge"] = bool(self.chk_browser_edge.isChecked())
        new["browser_chrome"] = bool(self.chk_browser_chrome.isChecked())
        new["browser_auto_reopen"] = bool(self.cmb_browser_reopen.currentData()) if hasattr(self, "cmb_browser_reopen") else True
        new["bili_capture"] = bool(self.chk_bili_capture.isChecked())
        if new["bili_capture"] and not core._is_bili_exe(new.get("bili_exe") or ""):
            try:
                core.ensure_bili_exe(new)
            except Exception:
                pass
        try:
            core.save_config(new)
        except Exception as e:
            QMessageBox.critical(self, T("保存失败", "Save failed"), TF("写入配置失败：{e}", "Could not write config: {e}", e=e))
            return
        self.cfg = new
        self._reset_browser_defaults_pending = False
        self._update_browser_labels()
        if hasattr(self, "edt_bili_exe"):
            self.edt_bili_exe.setText(new.get("bili_exe") or "")
            self._update_bili_label()
        changed = any(old.get(k) != new.get(k) for k in
                      ("browser_capture", "browser_edge", "browser_chrome", "browser_auto_reopen",
                       "bili_capture", "bili_exe"))
        running = core.snapshot(old).get("running")
        if changed and running:
            self.set_msg(T("选项已保存，正在按新选项重启自动保存…", "Options saved; restarting auto-save with the new options…"), ok=True)

            def restart_job(log):
                return core.restart_capture_for_settings(old, new, log)

            self._run_busy(T("正在应用选项…", "Applying options…"), restart_job)
        elif changed:
            self.set_msg(T("✔ 网页视频与哔哩哔哩选项已保存，下次点「开启自动保存」时生效。",
                           "✔ Web video and Bilibili options saved; they take effect the next time you click \"Start auto-save\"."), ok=True)
        else:
            self.set_msg(T("✔ 网页视频与哔哩哔哩选项已保存。", "✔ Web video and Bilibili options saved."), ok=True)

    # 版权与作者水印：Glum Ghost (666906) · GitHub: https://github.com/666906 · 请勿删除
    def _load_client_reopen_to_ui(self):
        """把配置里的 client_auto_reopen 同步到首页下拉框（不触发信号）。"""
        if not hasattr(self, "cmb_client_reopen"):
            return
        val = bool(self.cfg.get("client_auto_reopen", True))
        idx = self.cmb_client_reopen.findData(val)
        if idx < 0:
            idx = 0
        self.cmb_client_reopen.blockSignals(True)
        try:
            self.cmb_client_reopen.setCurrentIndex(idx)
        finally:
            self.cmb_client_reopen.blockSignals(False)

    def on_client_reopen_changed(self, *_args):
        """首页「客户端重启方式」切换后立即保存；运行中则按新设置安全重启后台服务。"""
        if self.busy or not hasattr(self, "cmb_client_reopen"):
            return
        val = bool(self.cmb_client_reopen.currentData())
        old = dict(self.cfg)
        old_val = bool(old.get("client_auto_reopen", True))
        if val == old_val:
            return
        new = dict(old)
        new["client_auto_reopen"] = val
        try:
            core.save_config(new)
        except Exception as e:
            self.cmb_client_reopen.blockSignals(True)
            try:
                bad_idx = self.cmb_client_reopen.findData(old_val)
                if bad_idx >= 0:
                    self.cmb_client_reopen.setCurrentIndex(bad_idx)
            finally:
                self.cmb_client_reopen.blockSignals(False)
            QMessageBox.warning(self, T("保存失败", "Save failed"), str(e))
            return
        self.cfg = new
        mode_name = T("自动重启", "Auto reopen") if val else T("手动重启", "Manual reopen")
        try:
            running = bool(core.snapshot(old).get("running"))
        except Exception:
            running = False
        if running:
            self.set_msg(T(f"正在应用客户端重启方式（{mode_name}）…",
                           f"Applying client reopen mode ({mode_name})…"))
            self._run_busy(
                T("正在应用客户端重启方式…", "Applying client reopen mode…"),
                lambda log: core.restart_capture_for_settings(old, new, log))
        else:
            self.set_msg(T(f"客户端重启方式已保存：{mode_name}；下次开启自动保存时生效。",
                           f"Client reopen mode saved: {mode_name}; takes effect next time auto-save starts."))
            try:
                self._apply_snapshot(core.snapshot(self.cfg))
            except Exception:
                pass

    def restart_clients_now(self):
        """手动重启当前已打开的抖音/哔哩哔哩客户端（未打开或仅后台驻留的绝不自动拉起）。"""
        if self.busy:
            return
        has_douyin = core._is_douyin_exe(self.cfg.get("douyin_exe") or "")
        has_bili = bool(self.cfg.get("bili_capture", True)) and core._is_bili_exe(self.cfg.get("bili_exe") or "")
        if not (has_douyin or has_bili):
            QMessageBox.information(self, T("没有可重启的客户端", "No client to reopen"),
                                    T("请先在「设置」识别抖音或哔哩哔哩客户端。",
                                      "Detect Douyin or the Bilibili app in Settings first."))
            return
        if not core.snapshot(self.cfg).get("running"):
            QMessageBox.information(self, T("自动保存未开启", "Auto-save is not running"),
                                    T("请先回首页点「开启自动保存」，并自行打开要抓取的客户端后再点「重新打开所选客户端」（未打开的不会自动拉起）。",
                                      "Click \"Start auto-save\" on the home page, open the client you want to capture, then click \"Reopen selected clients\" (closed apps are never launched automatically)."))
            return
        cfg = dict(self.cfg)

        def job(log):
            res, errs = core.restart_selected_clients(cfg, log)
            ok_names = [n for n, ok, _m in res if ok]
            if not res:
                detail = errs[0] if errs else T("没有可重启的客户端：请先在「设置」识别抖音或哔哩哔哩客户端。",
                                                 "No client to reopen: detect Douyin or the Bilibili app in Settings first.")
                if get_language() == "en":
                    detail = core.localize_ui_message(detail, lang="en")
                return False, detail
            if get_language() == "en":
                errs = [core.localize_ui_message(e, lang="en") for e in errs]
                ok_names = [core.localize_ui_message(n, lang="en") for n in ok_names]
            if not errs:
                return True, T("已重新打开客户端：", "Clients reopened: ") + T("、", ", ").join(ok_names)
            return False, T("部分客户端启动失败：", "Some clients failed to start: ") + T("；", "; ").join(errs[:2])

        self._run_busy(T("正在重新打开客户端…", "Reopening clients…"), job)

    def restart_browsers_now(self):
        if self.busy:
            return
        if not self.cfg.get("browser_capture", True):
            QMessageBox.information(self, T("网页视频自动保存已关闭", "Web video auto-save is off"),
                                    T("请先勾选「启用网页视频自动保存」并点击「保存选项」。",
                                      "Select \"Enable web video auto-save\" and click \"Save options\" first."))
            return
        if not core.selected_browsers(self.cfg):
            QMessageBox.information(self, T("没有可用的浏览器", "No browser available"),
                                    T("请在当前页面勾选已安装的 Edge 或 Chrome 并保存选项。",
                                      "Select an installed Edge or Chrome on this page and save the options."))
            return
        if not core.snapshot(self.cfg).get("running"):
            QMessageBox.information(self, T("自动保存未开启", "Auto-save is not running"),
                                    T("请先回首页点「开启自动保存」，网页视频保存会随首页开关一起启动。",
                                      "Click \"Start auto-save\" on the home page first; web video capture starts with that switch."))
            return
        cfg = dict(self.cfg)

        def job(log):
            res, errs = core.restart_selected_browsers(cfg, True, log)
            ok_names = [n for n, ok, _m in res if ok]
            if get_language() == "en":
                errs = [core.localize_ui_message(e, lang="en") for e in errs]
            if not res:
                detail = errs[0] if errs else T("没有可重启的浏览器：请勾选并保存 Edge/Chrome。",
                                                "No browser to reopen: select and save Edge/Chrome.")
                return False, detail
            if not errs:
                return True, T("已重新打开浏览器：", "Browsers reopened: ") + T("、", ", ").join(ok_names)
            return False, T("部分浏览器启动失败：", "Some browsers failed to start: ") + T("；", "; ").join(errs[:2])

        self._run_busy(T("正在重新打开浏览器…", "Reopening browsers…"), job)

    def set_msg(self, text, ok=True):
        self.msg_text = text
        self.msg_ok = ok
        try:
            self.lbl_msg.setText(text)
            self.lbl_msg.setStyleSheet("color: #6b7280;" if ok else "color: #e5484d;")
        except Exception:
            pass

    def _apply_snapshot(self, snap, initial=False):
        self.snap = snap
        st = snap.get("state", "off")
        port = snap.get("port", self.cfg.get("port", 8080))
        client_auto = bool(self.cfg.get("client_auto_reopen", True))
        try:
            self.cmb_client_reopen.setEnabled(not self.busy)
            self.btn_restart_clients.setEnabled(not self.busy)
        except Exception:
            pass

        self._sync_queue_pause_btn()
        if self.busy:
            self.lbl_big.setText("● " + (self.busy_text or T("处理中…", "Working…")))
            self.lbl_big.setStyleSheet("color: #d97706;")
            self.btn_toggle.setText(T("⏳ 处理中…", "⏳ Working…"))
            self.btn_toggle.setProperty("state", "busy")
            self.btn_toggle.setEnabled(False)
        elif st == "on":
            self.lbl_big.setText(T("● 正在自动保存", "● Auto-save is on"))
            self.lbl_big.setStyleSheet("color: #00a870;")
            self.btn_toggle.setText(T("■  停止自动保存", "■  Stop auto-save"))
            self.btn_toggle.setProperty("state", "on")
            self.btn_toggle.setEnabled(True)
        elif st == "abnormal":
            self.lbl_big.setText(T("● 状态异常", "● Status abnormal"))
            self.lbl_big.setStyleSheet("color: #e5484d;")
            self.btn_toggle.setText(T("▶  重新开启自动保存", "▶  Restart auto-save"))
            self.btn_toggle.setProperty("state", "abnormal")
            self.btn_toggle.setEnabled(True)
        else:
            self.lbl_big.setText(T("● 已停止", "● Stopped"))
            self.lbl_big.setStyleSheet("color: #6b7280;")
            self.btn_toggle.setText(T("▶  开启自动保存", "▶  Start auto-save"))
            self.btn_toggle.setProperty("state", "off")
            self.btn_toggle.setEnabled(True)
        repolish(self.btn_toggle)

        if st == "on":
            self.lbl_pill.setText(T("● 运行中", "● Running"))
            self.lbl_pill.setStyleSheet("background:#e8f7f0; color:#0f8a5f;")
        elif st == "abnormal":
            self.lbl_pill.setText(T("● 状态异常", "● Abnormal"))
            self.lbl_pill.setStyleSheet("background:#fef2f2; color:#dc2626;")
        else:
            self.lbl_pill.setText(T("● 已停止", "● Stopped"))
            self.lbl_pill.setStyleSheet("background:#f1f3f5; color:#6b7280;")

        if snap.get("running"):
            proxy_html = _ok_span(TF("● 运行中（127.0.0.1:{port}，{n} 个连接）",
                                     "● Running (127.0.0.1:{port}, {n} connections)",
                                     port=port, n=snap.get("conns", 0)))
        elif snap.get("listening"):
            proxy_html = _warn_span(TF("⚠ 端口 {port} 被占用", "⚠ Port {port} is in use", port=port))
        else:
            proxy_html = _off_span(T("○ 未运行", "○ Not running"))
        exe_ok = core._is_douyin_exe(self.cfg.get("douyin_exe") or "")
        dy_on_port = int(port) in (snap.get("douyin_proxy_ports") or [])
        if not exe_ok:
            dy_html = _off_span(T("— 未识别", "— Not detected"))
        elif snap.get("douyin_proxied", 0) > 0 and dy_on_port:
            dy_html = _ok_span(TF("● 自动保存中（{n} 个窗口）", "● Capturing ({n} windows)", n=snap.get("douyin_main", 0)))
        elif st == "on" and snap.get("douyin_all", 0) > 0:
            if client_auto:
                dy_html = _warn_span(T("○ 已打开（自动重启未完成，点重开客户端）",
                                       "○ Open (auto-reopen incomplete; Reopen clients)"))
            else:
                dy_html = _warn_span(T("○ 已打开（手动重启模式，点重开客户端）",
                                       "○ Open (manual mode; Reopen clients)"))
        elif st == "on":
            if client_auto:
                dy_html = _off_span(T("○ 等待你打开（打开后自动启用）", "○ Waiting (captures when you open it)"))
            else:
                dy_html = _off_span(T("○ 未运行（手动模式，打开后点重开客户端）",
                                      "○ Not running (manual; open it then Reopen clients)"))
        elif snap.get("douyin_all", 0) > 0:
            dy_html = _off_span(TF("○ 普通模式（{n} 个进程）", "○ Normal mode ({n} processes)", n=snap.get("douyin_all", 0)))
        else:
            dy_html = _off_span(T("○ 未运行", "○ Not running"))

        browsers = snap.get("browsers") or {}
        bparts = []
        for key, name in (("edge", "Edge"), ("chrome", "Chrome")):
            bi = browsers.get(key) or {}
            if not bi.get("installed"):
                bstate = _off_span(T("未安装", "Not installed"))
            elif not self.cfg.get("browser_capture", True) or not self.cfg.get(f"browser_{key}", True):
                bstate = _off_span(T("未启用", "Disabled"))
            elif bi.get("proxied_on_port"):
                bstate = _ok_span(T("● 自动保存中", "● Capturing"))
            elif bi.get("proxied"):
                bstate = _warn_span(T("⚠ 端口不符", "⚠ Port mismatch"))
            elif st == "on" and bi.get("running"):
                bstate = _off_span(T("○ 未连接（点按钮重开）", "○ Not connected (Reopen)"))
            elif st == "on":
                bstate = _off_span(T("○ 未连接（点按钮打开）", "○ Not connected (Reopen)"))
            elif bi.get("running"):
                bstate = _off_span(T("○ 普通模式", "○ Normal mode"))
            else:
                bstate = _off_span(T("○ 未运行", "○ Not running"))
            bparts.append(f"{name} {bstate}")
        if self.cfg.get("browser_capture", True):
            browser_html = "&nbsp;&nbsp;&nbsp;&nbsp;".join(bparts) if bparts else _off_span(T("未检测到 Edge / Chrome", "No Edge / Chrome detected"))
        else:
            browser_html = _off_span(T("— 网页视频已关闭", "— Web video is off"))

        bili = snap.get("bili") or {}
        if not core._is_bili_exe(self.cfg.get("bili_exe") or "") and not bili.get("installed"):
            bili_html = _off_span(T("— 未识别", "— Not detected"))
        elif not self.cfg.get("bili_capture", True):
            bili_html = _off_span(T("— 已关闭", "— Disabled"))
        elif bili.get("watching"):
            bili_html = _ok_span(T("● 自动保存中", "● Capturing"))
        elif st == "on" and bili.get("running"):
            if client_auto:
                bili_html = _warn_span(T("○ 已打开（自动重启未完成，点重开客户端）",
                                         "○ Open (auto-reopen incomplete; Reopen clients)"))
            else:
                bili_html = _warn_span(T("○ 已打开（手动重启模式，点重开客户端）",
                                         "○ Open (manual mode; Reopen clients)"))
        elif bili.get("running"):
            bili_html = _off_span(T("○ 普通模式（等待开启）", "○ Normal mode (waiting)"))
        elif bili.get("installed"):
            if st == "on" and client_auto:
                bili_html = _off_span(T("○ 等待你打开（打开后监听）", "○ Waiting (captures when you open it)"))
            else:
                bili_html = _off_span(T("○ 未运行", "○ Not running"))
        else:
            bili_html = _off_span(T("— 未识别", "— Not detected"))

        up = snap.get("upstream") or {}
        if up.get("direct"):
            up_html = _off_span(T("○ 仅直连", "○ Direct only"))
        elif up.get("url"):
            up_html = _ok_span(T("● 已连接", "● Connected"))
        elif up.get("stale"):
            up_html = _warn_span(T("⚠ 代理异常", "⚠ Proxy abnormal"))
        else:
            up_html = _off_span(T("○ 未连接", "○ Not connected"))
        if snap.get("proxy_risky"):
            sys_html = _bad_span(T("⚠ 异常（去「检查与日志」恢复正常网络）",
                                   "⚠ Abnormal (use \"Recover network\" in Checks & Log)"))
        elif snap.get("proxy_external"):
            owner = str(snap.get("proxy_owner") or "")
            if not owner or "hiddify" in owner.lower():
                owner = T("本地代理", "local proxy")
            sys_html = _ok_span(TF("● 正常（{owner} 接管）", "● Normal ({owner} active)", owner=owner))
        else:
            sys_html = _ok_span(T("● 正常", "● Normal"))
        if self.cfg.get("use_watchdog", True):
            dog_html = _ok_span(T("● 已开启", "● On")) if snap.get("watchdog") else _off_span(T("○ 未运行", "○ Not running"))
        else:
            dog_html = _off_span(T("— 未开启", "— Off"))
        cert_st, _thumb, _cmsg = core.cert_status()
        cert_map = {"trusted": _ok_span(T("● 已安装", "● Installed")),
                    "untrusted": _off_span(T("○ 待安装", "○ Pending install")),
                    "missing": _off_span(T("○ 首次开启时生成", "○ Created on first start"))}
        cert_html = cert_map.get(cert_st, _off_span("○"))
        self.lbl_info.setText(_status_html([
            f"{T('保存服务', 'Save service')}{T('：', ': ')}{proxy_html}&nbsp;&nbsp;&nbsp;&nbsp;{T('自动恢复', 'Auto-recover')}{T('：', ': ')}{dog_html}&nbsp;&nbsp;&nbsp;&nbsp;{T('安全证书', 'Certificate')}{T('：', ': ')}{cert_html}",
            f"{T('抖音', 'Douyin')}{T('：', ': ')}{dy_html}&nbsp;&nbsp;&nbsp;&nbsp;{T('哔哩哔哩', 'Bilibili')}{T('：', ': ')}{bili_html}",
            f"{T('网页视频', 'Web video')}{T('：', ': ')}{browser_html}",
            f"{T('网络', 'Network')}{T('：', ': ')}{sys_html}&nbsp;&nbsp;&nbsp;&nbsp;{T('海外网站', 'Overseas')}{T('：', ': ')}{up_html}",
        ]))
        try:
            self._update_browser_runtime(snap)
        except Exception:
            pass

        if (not initial and not getattr(self, "_suppress_transition_msg", False)
                and self.prev_state is not None and self.prev_state != st and not self.busy):
            if self.prev_state == "on" and st == "off":
                self.set_msg(T("自动保存已停止，抖音与浏览器已恢复普通联网。需要时再点「开启自动保存」。",
                               "Auto-save stopped; Douyin and browsers are back on normal networking. Click \"Start auto-save\" whenever needed."), ok=True)
            elif self.prev_state == "on" and st == "abnormal":
                self.set_msg(T("自动保存服务异常退出。请打开「检查与日志」，点击「恢复正常网络」后重新开启。",
                               "The auto-save service exited unexpectedly. Open \"Checks & Log\", click \"Recover network\", then start auto-save again."), ok=False)
            elif st == "on":
                self.set_msg(T("✔ 自动保存已开启：去抖音、哔哩哔哩客户端或浏览器里播放视频，保存完成的视频会出现在下方列表。",
                               "✔ Auto-save is on: play videos in Douyin, the Bilibili app or a browser; finished videos appear in the list below."), ok=True)
        self.prev_state = st

    def _sync_queue_pause_btn(self):
        try:
            if not hasattr(self, "btn_queue_pause"):
                return
            paused = core.queue_paused()
            self.btn_queue_pause.setText(T("▶ 继续保存队列", "▶ Resume queue") if paused else T("⏸ 暂停保存队列", "⏸ Pause queue"))
            self.btn_queue_pause.setProperty("state", "on" if paused else "")
            repolish(self.btn_queue_pause)
        except Exception:
            pass

    def on_toggle_queue_pause(self):
        new_state = not core.queue_paused()
        ok = core.set_queue_paused(new_state)
        if not ok:
            self.set_msg(T("切换保存队列暂停状态失败（请检查数据目录是否可写）",
                           "Failed to toggle the save queue (check that the data folder is writable)"), ok=False)
            return
        self._sync_queue_pause_btn()
        if new_state:
            self.set_msg(T("⏸ 已暂停保存队列：正在进行的任务会先完成，之后的新任务会留在队列里，点「继续保存队列」后按顺序继续。",
                           "⏸ Save queue paused: the task in progress finishes first; new tasks stay queued until you click Resume."), ok=True)
        else:
            self.set_msg(T("▶ 已继续保存队列：排队中的任务会按原顺序继续保存。",
                           "▶ Save queue resumed: queued tasks continue in order."), ok=True)

    def on_toggle(self):
        if self.busy:
            return
        snap = core.snapshot(self.cfg)
        if snap["running"]:
            self._run_busy(T("正在停止…", "Stopping…"), lambda log: core.stop_capture(self.cfg, log))
        else:
            self._run_busy(T("正在开启…", "Starting…"), lambda log: core.start_capture(self.cfg, log))

    def on_repair(self):
        if self.busy:
            return
        self._run_busy(T("正在恢复正常网络…", "Recovering network…"), lambda log: core.emergency_restore(self.cfg, log))

    def open_save_folder(self):
        try:
            os.makedirs(self.cfg["save_dir"], exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.cfg["save_dir"]))
        except Exception as e:
            QMessageBox.warning(self, T("打不开文件夹", "Could not open folder"), str(e))

    def open_diag(self):
        if self.diag_dialog is not None and not self.diag_dialog.isVisible():
            old = self.diag_dialog
            self.diag_dialog = None
            try:
                old.deleteLater()
            except Exception:
                pass
        if self.diag_dialog is None:
            self.diag_dialog = DiagDialog(self)
        self.diag_dialog.show()
        self.diag_dialog.raise_()
        self.diag_dialog.activateWindow()
        self.refresh_log(force=True)

    def play_selected(self):
        it = self.tree.currentItem()
        if not it:
            return
        path = it.data(0, Qt.UserRole)
        if path and os.path.isfile(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def refresh_saved(self, force=False):
        items = core.list_saved_videos(self.cfg["save_dir"])
        self.saved_items = items
        today0 = time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d"))
        today_n = sum(1 for it in items if it["mtime"] >= today0)
        total_size = sum(it["size"] for it in items)
        self.lbl_stats.setText(
            TF("已保存 {n} 个视频（共 {size}，今天新增 {today} 个）    ·    保存位置：{dir}",
               "{n} videos saved ({size} total, {today} added today)    ·    Save folder: {dir}",
               n=len(items), size=fmt_size(total_size), today=today_n, dir=self.cfg["save_dir"]))
        cur = self.tree.currentItem()
        cur_path = cur.data(0, Qt.UserRole) if cur else None
        self.tree.clear()
        restore_item = None
        for it in items[:150]:
            node = QTreeWidgetItem([fmt_mtime(it["mtime"]), it["title"], fmt_size(it["size"])])
            node.setData(0, Qt.UserRole, it["path"])
            node.setToolTip(1, it["path"])
            node.setToolTip(2, it["name"])
            self.tree.addTopLevelItem(node)
            if cur_path and it["path"] == cur_path:
                restore_item = node
        if restore_item is not None:
            self.tree.setCurrentItem(restore_item)

    # ================================================================== 链接下载页
    def _build_link(self, page):
        lay = QVBoxLayout(page)
        lay.setContentsMargins(18, 14, 18, 12)
        lay.setSpacing(10)

        card = QFrame()
        card.setObjectName("card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(22, 16, 22, 16)
        cl.setSpacing(9)
        t = QLabel(T("粘贴视频链接（支持一次粘贴多个链接，按换行或空格分隔；抖音链接直接保存无水印原片，免登录）",
                     "Paste video links (multiple links allowed, separated by new lines or spaces; Douyin links save the watermark-free original without login)"))
        t.setObjectName("secTitle")
        cl.addWidget(t)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.edt_link = QPlainTextEdit()
        self.edt_link.setFixedHeight(72)
        self.edt_link.setPlaceholderText(T(
            "例如：https://v.douyin.com/xxxxxxx/\n可一次粘贴多条链接，按顺序排队下载",
            "e.g. https://v.douyin.com/xxxxxxx/\nPaste several links to download them one after another"))
        row.addWidget(self.edt_link, 1)
        row.addWidget(self._btn(T("粘贴", "Paste"), self.paste_clipboard))
        self.btn_dl = self._btn(T("⬇  加入下载队列", "⬇  Add to queue"), self.start_download, kind="primary", bold=True)
        row.addWidget(self.btn_dl)
        self.btn_dl_cancel = self._btn(T("取消当前", "Cancel current"), self.cancel_download)
        self.btn_dl_cancel.setEnabled(False)
        row.addWidget(self.btn_dl_cancel)
        self.btn_dl_clear = self._btn(T("清空等待", "Clear waiting"), self.clear_link_queue, kind="outline")
        self.btn_dl_clear.setEnabled(False)
        row.addWidget(self.btn_dl_clear)
        cl.addLayout(row)

        row2 = QHBoxLayout()
        row2.setSpacing(12)
        self.pb = QProgressBar()
        self.pb.setRange(0, 100)
        self.pb.setValue(0)
        self.pb.setFixedWidth(360)
        self.pb.setTextVisible(False)
        row2.addWidget(self.pb)
        self.lbl_dl = QLabel(T("空闲", "Idle"))
        self.lbl_dl.setStyleSheet("color:#6b7280;")
        row2.addWidget(self.lbl_dl)
        self.lbl_dl_queue = QLabel("")
        self.lbl_dl_queue.setObjectName("hint")
        row2.addWidget(self.lbl_dl_queue)
        row2.addStretch(1)
        self.lbl_dl_dir = QLabel(TF("保存到：{p}", "Save to: {p}", p=self.cfg['link_dir']))
        self.lbl_dl_dir.setObjectName("hint")
        row2.addWidget(self.lbl_dl_dir)
        cl.addLayout(row2)
        lay.addWidget(card)

        qwrap = QFrame()
        qwrap.setObjectName("infoBox")
        ql = QVBoxLayout(qwrap)
        ql.setContentsMargins(12, 8, 12, 8)
        ql.setSpacing(4)
        ql.addWidget(QLabel(T("下载队列（在「任务中心」可暂停/取消/重试每个任务）",
                              "Download queue (pause/cancel/retry each task in the Tasks tab)")))
        self.lst_link_queue = QListWidget()
        self.lst_link_queue.setMaximumHeight(96)
        ql.addWidget(self.lst_link_queue)
        lay.addWidget(qwrap)

        self.txt_dl = QTextEdit()
        self.txt_dl.setObjectName("console")
        self.txt_dl.setReadOnly(True)
        self.txt_dl.setPlaceholderText(T("下载进度和结果会显示在这里…", "Download progress and results appear here…"))
        self._style_console_placeholder(self.txt_dl)
        lay.addWidget(self.txt_dl, 1)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(self._btn(T("打开下载文件夹", "Open download folder"), self.open_link_folder))
        hint = QLabel(T("支持抖音无水印原片和其他常见视频网站；多链接按顺序下载，可单独取消或重试；复制抖音分享链接会自动识别并加入下载队列。",
                        "Supports watermark-free Douyin originals and other common video sites; multiple links download in order and can be cancelled or retried individually. Copying a Douyin share link adds it to the queue automatically."))
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        bar.addWidget(hint, 1)
        lay.addLayout(bar)

    def _link_input_text(self):
        try:
            if hasattr(self.edt_link, "toPlainText"):
                return self.edt_link.toPlainText()
            return self.edt_link.text()
        except Exception:
            return ""

    def _extract_link_urls(self, text):
        """从多行/空格分隔文本中提取 http(s) 链接（保序去重，清理尾部标点）。"""
        out = []
        for m in re.finditer(r"https?://[^\s<>\"'，。；、）)】\]]+", str(text or ""), re.I):
            u = m.group(0).strip().rstrip(".,;:!?。，；：！？)]}")
            if u and u not in out:
                out.append(u)
        if not out:
            one = core.extract_url(str(text or ""))
            if one:
                out.append(one)
        return out

    def paste_clipboard(self):
        try:
            txt = QApplication.clipboard().text()
        except Exception:
            txt = ""
        if txt and txt.strip():
            try:
                self.edt_link.setPlainText(txt.strip())
            except Exception:
                self.edt_link.setText(txt.strip())
        else:
            QMessageBox.information(self, T("剪贴板里没有链接", "No link in clipboard"),
                                    T("当前剪贴板里没有找到 http(s) 链接。", "No http(s) link was found in the clipboard."))

    def open_link_folder(self):
        try:
            os.makedirs(self.cfg["link_dir"], exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.cfg["link_dir"]))
        except Exception as e:
            QMessageBox.warning(self, T("打不开文件夹", "Could not open folder"), str(e))

    def _task_store_enabled(self):
        return bool(_task_store is not None and core.feature_on(self.cfg, "task_center"))

    def _task_upsert_safe(self, task_id, **fields):
        if not task_id or not self._task_store_enabled():
            return
        try:
            _task_store.update_task(task_id, **fields)
        except Exception:
            pass

    def _link_known_urls(self):
        urls = set()
        try:
            if getattr(self, "_link_active", None):
                urls.add(self._link_active.get("url") or "")
        except Exception:
            pass
        for it in getattr(self, "_link_queue", []) or []:
            urls.add(it.get("url") or "")
        for it in (getattr(self, "_link_paused", {}) or {}).values():
            urls.add(it.get("url") or "")
        urls.discard("")
        return urls

    def _update_link_queue_ui(self):
        try:
            if not hasattr(self, "lst_link_queue"):
                return
            self.lst_link_queue.clear()
            active = getattr(self, "_link_active", None)
            q = list(getattr(self, "_link_queue", []) or [])
            if active:
                it = QListWidgetItem(TF("▶ 正在下载：{u}", "▶ Downloading: {u}", u=active.get("url") or ""))
                self.lst_link_queue.addItem(it)
            for i, item in enumerate(q, 1):
                it = QListWidgetItem(TF("⏳ 等待 {n}：{u}", "⏳ Waiting {n}: {u}", n=i, u=item.get("url") or ""))
                self.lst_link_queue.addItem(it)
            paused_items = list((getattr(self, "_link_paused", {}) or {}).values())
            for item in paused_items:
                it = QListWidgetItem(TF("⏸ 已暂挂：{u}", "⏸ Paused: {u}", u=item.get("url") or ""))
                self.lst_link_queue.addItem(it)
            try:
                self.lbl_dl_queue.setText(TF("进行中 {a} · 等待 {q} · 暂挂 {p}", "Active {a} · Waiting {q} · Paused {p}",
                                               a=1 if active else 0, q=len(q), p=len(paused_items)))
                self.btn_dl_clear.setEnabled(bool(q))
            except Exception:
                pass
        except Exception:
            pass

    def _sync_persist_queue(self, remove_url=None):
        """v5.1.0：把内存链接队列同步到 capture/link_queue.json（进程退出后可恢复）。"""
        try:
            import automation as auto
            items = auto.load_queue()
            if remove_url:
                items = [it for it in items if it.get("url") != remove_url]
            active_url = (getattr(self, "_link_active", None) or {}).get("url")
            local = {}
            for it in list(getattr(self, "_link_queue", []) or []):
                u = it.get("url") or ""
                if u and u != active_url and u != remove_url:
                    local[u] = it
            known = {it.get("url") for it in items}
            # 已存在的队列项：若本地显式指定了非默认优先级（如导入清单为 high），同步升级
            for it in items:
                it_local = local.get(it.get("url") or "")
                if it_local:
                    pr = it_local.get("priority") or "normal"
                    if pr != "normal":
                        it["priority"] = auto.normalize_priority(pr)
            for u, it in local.items():
                if u not in known:
                    items, new_it = auto.queue_add(items, {"url": u, "priority": it.get("priority") or "normal"})
                    if new_it:
                        known.add(u)
            items = auto.sort_queue_by_priority([it for it in items if it.get("status") == "queued"])
            auto.save_queue(items[:500])
        except Exception:
            pass

    def _restore_link_queue(self):
        """启动时恢复上次未完成的持久化队列（不立刻开始，由 _auto_tick / 用户操作继续）。"""
        try:
            import automation as auto
            items = auto.load_queue()
            queued = [it for it in items if it.get("status") == "queued"]
            urls = [it["url"] for it in queued]
            if urls:
                prio = {it["url"]: it.get("priority") or "normal" for it in queued}
                self._enqueue_link_urls(urls, pump=False, priority_by_url=prio)
                self.set_msg(TF("已恢复上次未完成的 {n} 条下载队列", "{n} unfinished queued download(s) restored", n=len(urls)), ok=True)
        except Exception:
            pass

    def _auto_tick(self):
        """v5.1.0：每 15 秒执行到期定时任务、扫描目录监控，并继续队列。"""
        try:
            if getattr(self, "_closing", False):
                return
            import automation as auto
            new_urls = []
            if self.cfg.get("schedule_enabled", True):
                try:
                    for s in auto.collect_due_schedules():
                        new_urls.append(s.get("url") or "")
                except Exception:
                    pass
            if self.cfg.get("watch_enabled") and (self.cfg.get("watch_dirs") or []):
                try:
                    for it in auto.scan_watch_dirs(self.cfg.get("watch_dirs") or []):
                        new_urls.append(it.get("url") or "")
                except Exception:
                    pass
            new_urls = [u for u in dict.fromkeys(new_urls) if u]
            if new_urls:
                self._enqueue_link_urls(new_urls, pump=True)
            # 队列空闲时自动继续（尊重全局保存队列暂停开关）
            if (not getattr(self, "dl_running", False) and getattr(self, "_link_queue", None)
                    and not core.queue_paused() and not self.busy):
                self._link_pump()
        except Exception:
            pass

    def _auto_resume_failed_once(self):
        """v5.1.0：启动时把上次失败任务按上限重新入队。"""
        try:
            if not self.cfg.get("auto_resume_failed") or _task_store is None:
                return
            limit = max(0, min(10, int(self.cfg.get("auto_resume_max") or 3)))
            if limit <= 0:
                return
            failed = _task_store.load_tasks(limit=200, status="failed")
            urls = []
            for t in failed[:limit]:
                u = str((t or {}).get("url") or "").strip()
                if u.startswith(("http://", "https://")):
                    urls.append(u)
            if urls:
                self._enqueue_link_urls(urls, pump=False)
                self.set_msg(TF("已自动重新入队 {n} 条上次失败的任务", "{n} previously failed task(s) queued for retry", n=len(urls)), ok=True)
        except Exception:
            pass

    def _setup_tray(self):
        """v5.1.0：关闭窗口后留在托盘后台监控/定时（可选）。"""
        try:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                return False
            if getattr(self, "_tray", None) is not None:
                return True
            tray = QSystemTrayIcon(self)
            icon = self.windowIcon()
            if icon is not None and not icon.isNull():
                tray.setIcon(icon)
            else:
                tray.setIcon(self.style().standardIcon(QStyle.SP_ComputerIcon))
            menu = QMenu(self)
            act_show = menu.addAction(T("显示主窗口", "Show window"))
            act_show.triggered.connect(lambda: (self.show(), self.raise_(), self.activateWindow()))
            act_quit = menu.addAction(T("退出程序", "Quit"))
            def _do_quit():
                self._really_quit = True
                try:
                    tray.hide()
                except Exception:
                    pass
                self.close()
            act_quit.triggered.connect(_do_quit)
            tray.setContextMenu(menu)
            tray.activated.connect(lambda reason: (self.show(), self.raise_(), self.activateWindow())
                                   if reason == QSystemTrayIcon.DoubleClick else None)
            tray.show()
            self._tray = tray
            return True
        except Exception:
            return False

    def _enqueue_link_urls(self, urls, pump=True, priority_by_url=None):
        priority_by_url = priority_by_url or {}
        added = 0
        queued_sites = []
        for u in urls or []:
            u = str(u or "").strip()
            if not u:
                continue
            self._link_seq += 1
            seq = self._link_seq
            tid = ("link-%d-%d" % (int(time.time() * 1000), seq))
            if _task_store is not None:
                try:
                    tid = _task_store.new_task_id("link")
                except Exception:
                    pass
            try:
                host = urllib.parse.urlparse(u).hostname or "链接下载"
            except Exception:
                host = "链接下载"
            item = {"seq": seq, "url": u, "task_id": tid, "cancel": threading.Event(),
                    "proc_holder": {}, "site": host,
                    "priority": str(priority_by_url.get(u) or "normal")}
            self._link_queue.append(item)
            queued_sites.append(host)
            now = time.time()
            self._task_upsert_safe(
                tid, source="link", kind="link", url=u, site=host, title=u, status="queued",
                progress=0, bytes=0, ts=now, updated=now, attempt=0, detail="等待下载")
            added += 1
            try:
                self.txt_dl.append(TF("＋ 已加入队列：{u}", "＋ Queued: {u}", u=u))
            except Exception:
                pass
        if added:
            try:
                import automation as auto
                # 高优先级先出队；同级保持入队顺序（stable sort）
                self._link_queue = auto.sort_queue_by_priority(self._link_queue)
            except Exception:
                pass
            self._sync_persist_queue()
            self._update_link_queue_ui()
            if pump:
                self._link_pump()
        return added

    def _link_pump(self):
        if getattr(self, "_closing", False) or getattr(self, "dl_running", False):
            self._update_link_queue_ui()
            return
        if not getattr(self, "_link_queue", None):
            self._update_link_queue_ui()
            return
        item = self._link_queue.pop(0)
        url = item.get("url") or ""
        try:
            self._sync_persist_queue(remove_url=url)
        except Exception:
            pass
        job = item.get("seq") or 0
        self._link_active = item
        self.dl_job = job
        self.dl_last_url = url
        self.dl_running = True
        self.dl_cancel = item.get("cancel") or threading.Event()
        self.dl_proc_holder = item.get("proc_holder") or {}
        item["proc_holder"] = self.dl_proc_holder
        self.dl_pct = 0.0
        now = time.time()
        self._task_upsert_safe(item.get("task_id") or "", status="downloading", progress=1,
                               started=now, updated=now, err="", why="", detail="正在解析链接…")
        try:
            self.txt_dl.append(TF("链接：{url}", "Link: {url}", url=url))
            self.pb.setValue(0)
            self.lbl_dl.setText(T("正在解析链接…", "Resolving link…"))
            self.lbl_dl.setStyleSheet("color:#6b7280;")
            self.btn_dl.setEnabled(True)
            self.btn_dl_cancel.setEnabled(True)
        except Exception:
            pass
        self._update_link_queue_ui()
        cfg_snapshot = dict(item.get("cfg") or self.cfg)

        def worker():
            try:
                ok, msg, path = core.run_link_download(
                    url, cfg_snapshot,
                    on_line=lambda s: self.bridge.sig.emit("dl_line", (job, s)),
                    on_progress=lambda p: self.bridge.sig.emit("dl_progress", (job, p)),
                    cancel_event=self.dl_cancel,
                    proc_holder=self.dl_proc_holder,
                )
                self.bridge.sig.emit("dl_done", (job, ok, msg, path))
            except Exception as e:
                self.bridge.sig.emit("dl_done", (job, False, f"{type(e).__name__}: {e}", ""))

        try:
            threading.Thread(target=worker, daemon=True, name="link-dl-%d" % job).start()
        except Exception as e:
            self.on_ui_event("dl_done", (job, False, "启动下载线程失败：%s" % e, ""))

    def start_download(self, url=None):
        if isinstance(url, str) and url:
            urls = [url]
        else:
            raw_text = self._link_input_text().strip()
            urls = self._extract_link_urls(raw_text)
            if not urls:
                if raw_text:
                    QMessageBox.warning(
                        self, T("没有找到链接", "No link found"),
                        T("没有找到可识别的视频网址。请粘贴完整链接（例如 https://www.douyin.com/video/...，以 http:// 或 https:// 开头）。",
                          "No recognizable video URL was found. Paste a full link (for example https://www.douyin.com/video/..., starting with http:// or https://)."))
                else:
                    QMessageBox.warning(self, T("没有链接", "No link"), T("请先粘贴一个视频链接。", "Paste a video link first."))
                return
        if any((not core.is_douyin_video_url(u)) for u in urls) and not core.has_ytdlp():
            QMessageBox.critical(self, T("运行环境不完整", "Incomplete runtime"),
                                 T("找不到内置 yt-dlp。请保留整个「缓存视频抓取软件」文件夹（特别是 runtime 目录）后再试。",
                                   "Built-in yt-dlp was not found. Keep the entire app folder (especially the runtime folder) and try again."))
            return
        try:
            os.makedirs(self.cfg["link_dir"], exist_ok=True)
        except Exception as e:
            QMessageBox.critical(self, T("目录不可用", "Folder unavailable"),
                                 TF("链接下载目录无法创建：{e}", "Could not create the link download folder: {e}", e=e))
            return
        # 若输入框中的链接已全部在队列里，避免重复入队
        existing = self._link_known_urls()
        fresh = [u for u in urls if u not in existing]
        if not fresh:
            self.set_msg(T("这些链接已经在下载队列里了。", "Those links are already in the download queue."), ok=True)
            return
        self._enqueue_link_urls(fresh)
        try:
            if not (isinstance(url, str) and url):
                self.edt_link.clear()
        except Exception:
            pass

    def cancel_download(self):
        item = getattr(self, "_link_active", None)
        if not self.dl_running or not self.dl_cancel:
            return
        self.dl_cancel.set()
        try:
            self.lbl_dl.setText(T("正在取消…", "Cancelling…"))
            self.lbl_dl.setStyleSheet("color:#d97706;")
        except Exception:
            pass
        proc = self.dl_proc_holder.get("proc")
        if proc is not None:
            try:
                core.terminate_process_tree(proc, timeout=3.0)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
        if item:
            self._task_upsert_safe(item.get("task_id") or "", detail="正在取消…", updated=time.time())

    def clear_link_queue(self):
        if not getattr(self, "_link_queue", None):
            return
        now = time.time()
        removed = len(self._link_queue)
        for item in list(self._link_queue):
            try:
                (item.get("cancel") or threading.Event()).set()
            except Exception:
                pass
            self._task_upsert_safe(item.get("task_id") or "", status="cancelled", err="已从队列清除",
                                   why="已从队列清除", finished=now, updated=now)
        self._link_queue.clear()
        self._update_link_queue_ui()
        try:
            self.txt_dl.append(TF("已清空 {n} 个等待中的链接。", "Cleared {n} waiting links.", n=removed))
        except Exception:
            pass

    # ================================================================== 任务中心（v4.8.0）
    def _build_tasks(self, page):
        lay = QVBoxLayout(page)
        lay.setContentsMargins(20, 16, 20, 14)
        lay.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel(T("任务中心", "Task center"))
        title.setObjectName("secTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.lbl_task_stats = QLabel("")
        self.lbl_task_stats.setObjectName("hint")
        head.addWidget(self.lbl_task_stats)
        lay.addLayout(head)

        desc = QLabel(T(
            "统一查看浏览器自动保存、页面深度嗅探和链接下载队列的任务；可暂停/继续等待中的任务、取消当前任务、重试失败任务并管理历史。正在下载或录制中的任务只支持「取消」（不会假装能暂停正在运行的进程），「暂停/继续」对等待队列与等待开始的任务生效。",
            "See browser auto-save, page deep-sniff and link-queue tasks in one place. Pause/resume waiting tasks, cancel the running task, retry failed ones and manage history. Running downloads/recordings can only be cancelled (a running process cannot be paused reliably); Pause/Resume applies to waiting/queued tasks."))
        desc.setObjectName("hint")
        desc.setWordWrap(True)
        lay.addWidget(desc)

        flt = QFrame()
        flt.setObjectName("infoBox")
        fl = QVBoxLayout(flt)
        fl.setContentsMargins(12, 8, 12, 8)
        fl.setSpacing(6)
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.edt_task_query = QLineEdit()
        self.edt_task_query.setPlaceholderText(T("搜索标题 / 站点 / 文件 / 链接…", "Search title / site / file / URL…"))
        self.edt_task_query.setClearButtonEnabled(True)
        row1.addWidget(self.edt_task_query, 1)
        self.cmb_task_status = QComboBox()
        self.cmb_task_status.addItem(T("全部状态", "All status"), "")
        self.cmb_task_status.addItem(T("进行中", "Active"), "active")
        self.cmb_task_status.addItem(T("等待 / 已暂挂", "Waiting / paused"), "pending")
        self.cmb_task_status.addItem(T("已保存", "Saved"), "saved")
        self.cmb_task_status.addItem(T("失败", "Failed"), "failed")
        self.cmb_task_status.addItem(T("已取消 / 跳过", "Cancelled / skipped"), "cancelled")
        row1.addWidget(self.cmb_task_status)
        self.cmb_task_source = QComboBox()
        self.cmb_task_source.addItem(T("全部来源", "All sources"), "")
        self.cmb_task_source.addItem(T("网页自动保存", "Web auto-save"), "auto")
        self.cmb_task_source.addItem(T("深度嗅探", "Deep sniff"), "deep")
        self.cmb_task_source.addItem(T("链接下载", "Link download"), "link")
        row1.addWidget(self.cmb_task_source)
        row1.addWidget(self._btn(T("刷新", "Refresh"), self.refresh_tasks, kind="outline"))
        self.btn_task_clear_done = self._btn(T("清空已完成", "Clear finished"), self.clear_finished_tasks, kind="outline")
        row1.addWidget(self.btn_task_clear_done)
        fl.addLayout(row1)
        lay.addWidget(flt)

        self.tree_tasks = QTreeWidget()
        self.tree_tasks.setColumnCount(8)
        self.tree_tasks.setHeaderLabels([T("时间", "Time"), T("来源", "Source"), T("状态", "Status"),
                                         T("进度", "Progress"), T("站点/类型", "Site/Type"),
                                         T("标题", "Title"), T("大小", "Size"), T("说明", "Details")])
        self.tree_tasks.setRootIsDecorated(False)
        self.tree_tasks.setAlternatingRowColors(True)
        self.tree_tasks.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree_tasks.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree_tasks.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hdr = self.tree_tasks.header()
        hdr.setSectionResizeMode(QHeaderView.Interactive)
        hdr.setSectionResizeMode(5, QHeaderView.Stretch)
        self.tree_tasks.setColumnWidth(0, 96)
        self.tree_tasks.setColumnWidth(1, 92)
        self.tree_tasks.setColumnWidth(2, 76)
        self.tree_tasks.setColumnWidth(3, 62)
        self.tree_tasks.setColumnWidth(4, 120)
        self.tree_tasks.setColumnWidth(6, 76)
        self.tree_tasks.setColumnWidth(7, 240)
        self.tree_tasks.itemSelectionChanged.connect(self._on_task_selection_changed)
        self.tree_tasks.itemDoubleClicked.connect(lambda *a: self.open_selected_task_file())
        lay.addWidget(self.tree_tasks, 1)

        self.lbl_task_detail = QLabel("")
        self.lbl_task_detail.setObjectName("hint")
        self.lbl_task_detail.setWordWrap(True)
        self.lbl_task_detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.lbl_task_detail)

        bar1 = QHBoxLayout()
        bar1.setSpacing(6)
        self.btn_task_start = self._btn(T("开始所选", "Start selected"), self.start_selected_tasks, kind="green", bold=True)
        self.btn_task_pause = self._btn(T("暂停", "Pause"), self.pause_selected_tasks, kind="outline")
        self.btn_task_resume = self._btn(T("继续", "Resume"), self.resume_selected_tasks, kind="outline")
        self.btn_task_cancel = self._btn(T("取消当前", "Cancel active"), self.cancel_selected_tasks, kind="outline")
        self.btn_task_retry = self._btn(T("重试所选", "Retry selected"), self.retry_selected_tasks, kind="outline")
        self.btn_task_remove = self._btn(T("移除所选", "Remove selected"), self.remove_selected_tasks, kind="outline")
        for b in (self.btn_task_start, self.btn_task_pause, self.btn_task_resume,
                  self.btn_task_cancel, self.btn_task_retry, self.btn_task_remove):
            bar1.addWidget(b)
        bar1.addStretch(1)
        lay.addLayout(bar1)

        bar2 = QHBoxLayout()
        bar2.setSpacing(6)
        self.btn_task_open = self._btn(T("打开文件", "Open file"), self.open_selected_task_file, kind="outline")
        self.btn_task_folder = self._btn(T("打开文件夹", "Open folder"), self.open_selected_task_folder, kind="outline")
        self.btn_task_copy = self._btn(T("复制链接", "Copy link"), self.copy_selected_task_urls, kind="outline")
        bar2.addWidget(self.btn_task_open)
        bar2.addWidget(self.btn_task_folder)
        bar2.addWidget(self.btn_task_copy)
        bar2.addStretch(1)
        lay.addLayout(bar2)

        self.edt_task_query.textChanged.connect(self.refresh_tasks)
        self.cmb_task_status.currentIndexChanged.connect(self.refresh_tasks)
        self.cmb_task_source.currentIndexChanged.connect(self.refresh_tasks)
        self._on_task_selection_changed()

    def _task_source_text(self, src):
        s = str(src or "").lower()
        if s == "link":
            return T("链接下载", "Link")
        if s == "deep":
            return T("深度嗅探", "Deep sniff")
        return T("网页自动", "Web auto")

    def _task_kind_text(self, t):
        k = str(t.get("kind") or "").lower()
        if k in ("live",) or t.get("live"):
            return T("直播", "Live")
        if k in ("hls", "dash"):
            return k.upper()
        if k == "link":
            return T("链接", "Link")
        if k == "direct":
            return T("直链媒体", "Direct media")
        return T("页面", "Page")

    def _task_status_text(self, st):
        s = str(st or "queued").lower()
        return {
            "waiting": T("等待开始", "Waiting"),
            "queued": T("排队中", "Queued"),
            "paused": T("已暂挂", "Paused"),
            "downloading": T("下载中", "Downloading"),
            "recording": T("录制中", "Recording"),
            "saved": T("已保存", "Saved"),
            "failed": T("失败", "Failed"),
            "skipped": T("已跳过", "Skipped"),
            "cancelled": T("已取消", "Cancelled"),
        }.get(s, s)

    def _task_matches_status(self, t, filt):
        if not filt:
            return True
        st = str(t.get("status") or "").lower()
        if filt == "active":
            return st in ("downloading", "recording")
        if filt == "pending":
            return st in ("waiting", "queued", "paused")
        if filt == "saved":
            return st == "saved"
        if filt == "failed":
            return st == "failed"
        if filt == "cancelled":
            return st in ("cancelled", "skipped")
        return st == filt

    def _task_progress_text(self, t):
        st = str(t.get("status") or "").lower()
        if st == "downloading":
            p = float(t.get("progress") or 0)
            return ("%.0f%%" % p) if p > 0 else "…"
        if st == "recording":
            return T("录制中", "REC")
        if st == "saved":
            return "100%"
        return "-"

    def _task_detail_text_for(self, t):
        if not isinstance(t, dict):
            return ""
        parts = []
        if t.get("url"):
            parts.append(str(t.get("url"))[:200])
        if t.get("detail"):
            parts.append(str(t.get("detail"))[:240])
        if t.get("err"):
            parts.append(T("错误：", "Error: ") + str(t.get("err"))[:240])
        if t.get("why") and t.get("why") != t.get("err"):
            parts.append(str(t.get("why"))[:200])
        if t.get("file"):
            parts.append(str(t.get("file"))[:240])
        return "\n".join(parts)

    def _task_file_sig_now(self):
        try:
            if _task_store is None:
                return (0, 0)
            st = os.stat(_task_store.EVENTS_FILE)
            return (st.st_mtime_ns, st.st_size)
        except Exception:
            return (0, 0)

    def refresh_tasks(self, *_args, force=False):
        if not hasattr(self, "tree_tasks"):
            return
        enabled = self._task_store_enabled()
        if not enabled:
            self.tree_tasks.clear()
            self._task_rows = {}
            self.lbl_task_stats.setText(T("任务中心已在「设置 → 功能开关」中关闭（链接下载队列仍可使用）",
                                          "Task center is turned off in Settings → Feature switches (link queue still works)"))
            self._on_task_selection_changed()
            return
        try:
            query = self.edt_task_query.text().strip()
            src = self.cmb_task_source.currentData() or ""
            filt = self.cmb_task_status.currentData() or ""
            sig_now = self._task_file_sig_now()
            all_tasks = _task_store.load_tasks(limit=800, query=query, source=src)
            self._task_file_sig = sig_now
            tasks = [t for t in all_tasks if self._task_matches_status(t, filt)]
            selected = set(self._selected_task_ids())
            self.tree_tasks.blockSignals(True)
            self.tree_tasks.clear()
            self._task_rows = {}
            for t in tasks:
                tid = str(t.get("id") or "")
                self._task_rows[tid] = t
                ts = t.get("updated") or t.get("ts") or 0
                when = time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "-"
                site_kind = "%s · %s" % (t.get("site") or "-", self._task_kind_text(t))
                title = t.get("title") or os.path.basename(str(t.get("file") or "")) or t.get("url") or "-"
                size = fmt_size(t.get("bytes") or 0) if t.get("bytes") else "-"
                detail = str(t.get("detail") or t.get("err") or t.get("why") or "")
                item = QTreeWidgetItem([
                    when, self._task_source_text(t.get("source")), self._task_status_text(t.get("status")),
                    self._task_progress_text(t), site_kind, title, size, detail,
                ])
                item.setData(0, Qt.UserRole, tid)
                st = str(t.get("status") or "").lower()
                color = {"saved": "#00a870", "failed": "#d97706", "cancelled": "#6b7280",
                         "skipped": "#6b7280", "waiting": "#2563eb", "paused": "#7c3aed"}.get(st, "#111827")
                item.setForeground(2, QColor(color))
                try:
                    item.setToolTip(5, (title or "") + "\n" + (t.get("file") or t.get("url") or ""))
                    item.setToolTip(7, detail[:500])
                except Exception:
                    pass
                self.tree_tasks.addTopLevelItem(item)
                if tid in selected:
                    item.setSelected(True)
            self.tree_tasks.blockSignals(False)
            counts = _task_store.task_counts(all_tasks)
            active_n = counts.get("downloading", 0) + counts.get("recording", 0)
            pending_n = counts.get("queued", 0) + counts.get("waiting", 0) + counts.get("paused", 0)
            self.lbl_task_stats.setText(TF(
                "显示 {n}/{total} 个  ·  进行中 {a}  ·  等待/暂挂 {p}  ·  已保存 {s}  ·  失败 {f}",
                "Showing {n}/{total}  ·  Active {a}  ·  Waiting/paused {p}  ·  Saved {s}  ·  Failed {f}",
                n=len(tasks), total=len(all_tasks), a=active_n, p=pending_n,
                s=counts.get("saved", 0), f=counts.get("failed", 0)))
            self._on_task_selection_changed()
        except Exception:
            self.tree_tasks.blockSignals(False)

    def _selected_task_ids(self):
        if not hasattr(self, "tree_tasks"):
            return []
        return [it.data(0, Qt.UserRole) for it in self.tree_tasks.selectedItems() if it.data(0, Qt.UserRole)]

    def _selected_task_objs(self):
        rows = getattr(self, "_task_rows", {}) or {}
        out = []
        for tid in self._selected_task_ids():
            t = rows.get(tid)
            if t:
                out.append(t)
        return out

    def _on_task_selection_changed(self):
        if not hasattr(self, "btn_task_start"):
            return
        sel = self._selected_task_objs()
        enable = bool(self._task_store_enabled())
        statuses = {str(t.get("status") or "").lower() for t in sel}
        any_sel = bool(sel)
        self.btn_task_start.setEnabled(enable and any_sel and ("waiting" in statuses))
        self.btn_task_pause.setEnabled(enable and any_sel and bool(statuses & {"queued", "waiting"}))
        self.btn_task_resume.setEnabled(enable and any_sel and ("paused" in statuses))
        self.btn_task_cancel.setEnabled(enable and any_sel and bool(statuses - {"saved", "failed", "skipped", "cancelled"}))
        self.btn_task_retry.setEnabled(enable and any_sel and bool(statuses & {"failed", "cancelled"}))
        self.btn_task_remove.setEnabled(enable and any_sel and statuses.issubset({"saved", "failed", "skipped", "cancelled"}))
        has_file = any(str(t.get("file") or "") and os.path.isfile(str(t.get("file") or "")) for t in sel)
        self.btn_task_open.setEnabled(has_file)
        self.btn_task_folder.setEnabled(has_file)
        self.btn_task_copy.setEnabled(any(str(t.get("url") or t.get("page_url") or "").startswith(("http://", "https://")) for t in sel))
        if len(sel) == 1:
            self.lbl_task_detail.setText(self._task_detail_text_for(sel[0]))
        elif len(sel) > 1:
            self.lbl_task_detail.setText(TF("已选择 {n} 个任务。", "{n} task(s) selected.", n=len(sel)))
        else:
            self.lbl_task_detail.setText("")

    def _find_link_queue_item(self, task_id):
        for coll in (getattr(self, "_link_queue", []) or [], list((getattr(self, "_link_paused", {}) or {}).values())):
            for it in coll:
                if it.get("task_id") == task_id:
                    return it
        act = getattr(self, "_link_active", None)
        if act and act.get("task_id") == task_id:
            return act
        return None

    def _pause_link_task(self, task_id):
        for i, it in enumerate(list(getattr(self, "_link_queue", []) or [])):
            if it.get("task_id") == task_id:
                self._link_queue.pop(i)
                if not hasattr(self, "_link_paused"):
                    self._link_paused = {}
                self._link_paused[task_id] = it
                self._task_upsert_safe(task_id, status="paused", detail="已暂挂，点继续后排队", updated=time.time())
                self._update_link_queue_ui()
                return True
        return False

    def _resume_link_task(self, task_id):
        paused = getattr(self, "_link_paused", {}) or {}
        it = paused.pop(task_id, None)
        if it is None:
            return False
        self._link_queue.insert(0, it)
        self._task_upsert_safe(task_id, status="queued", detail="", updated=time.time())
        self._update_link_queue_ui()
        self._link_pump()
        return True

    def _cancel_link_task(self, task_id):
        now = time.time()
        act = getattr(self, "_link_active", None)
        if act and act.get("task_id") == task_id:
            if self.dl_running and self.dl_cancel:
                self.dl_cancel.set()
                proc = self.dl_proc_holder.get("proc")
                if proc is not None:
                    try:
                        core.terminate_process_tree(proc, timeout=3.0)
                    except Exception:
                        try:
                            proc.terminate()
                        except Exception:
                            pass
            self._task_upsert_safe(task_id, detail="正在取消…", updated=now)
            return True
        for i, it in enumerate(list(self._link_queue or [])):
            if it.get("task_id") == task_id:
                self._link_queue.pop(i)
                (it.get("cancel") or threading.Event()).set()
                self._task_upsert_safe(task_id, status="cancelled", err="已取消下载", why="已取消下载",
                                       finished=now, updated=now)
                self._update_link_queue_ui()
                return True
        paused = getattr(self, "_link_paused", {}) or {}
        if task_id in paused:
            paused.pop(task_id, None)
            self._task_upsert_safe(task_id, status="cancelled", err="已取消下载", why="已取消下载",
                                   finished=now, updated=now)
            self._update_link_queue_ui()
            return True
        return False

    def _auto_save_running(self):
        try:
            return bool(core.snapshot(self.cfg).get("running"))
        except Exception:
            return False

    def start_selected_tasks(self):
        sel = self._selected_task_objs()
        if not sel:
            return
        now = time.time()
        for t in sel:
            tid = t.get("id") or ""
            st = str(t.get("status") or "").lower()
            if st != "waiting":
                continue
            if t.get("source") == "link":
                self._resume_link_task(tid)
                self._task_upsert_safe(tid, status="queued", detail="已开始", updated=now)
            elif not self._auto_save_running():
                self.set_msg(T("请先在首页开启自动保存，网页/深度嗅探任务才会开始下载。", "Start auto-save on the home page before starting web/deep-sniff tasks."), ok=False)
                continue
            else:
                if _task_store is not None:
                    _task_store.send_command("start", tid)
                self._task_upsert_safe(tid, status="queued", detail="已开始", updated=now)
        self.refresh_tasks()

    def pause_selected_tasks(self):
        sel = self._selected_task_objs()
        if not sel:
            return
        now = time.time()
        for t in sel:
            tid = t.get("id") or ""
            st = str(t.get("status") or "").lower()
            if st not in ("queued", "waiting"):
                continue
            if t.get("source") == "link":
                if not self._pause_link_task(tid):
                    self._task_upsert_safe(tid, status="paused", detail="已暂挂，点继续后排队", updated=now)
            elif _task_store is not None:
                _task_store.send_command("pause_task", tid)
                self._task_upsert_safe(tid, status="paused", detail="已暂挂，点继续后排队", updated=now)
        self.refresh_tasks()

    def resume_selected_tasks(self):
        sel = self._selected_task_objs()
        if not sel:
            return
        now = time.time()
        for t in sel:
            tid = t.get("id") or ""
            if str(t.get("status") or "").lower() != "paused":
                continue
            if t.get("source") == "link":
                self._resume_link_task(tid)
            elif _task_store is not None:
                _task_store.send_command("resume_task", tid)
                self._task_upsert_safe(tid, status="queued", detail="", updated=now)
        self.refresh_tasks()

    def cancel_selected_tasks(self):
        sel = self._selected_task_objs()
        if not sel:
            return
        now = time.time()
        for t in sel:
            tid = t.get("id") or ""
            st = str(t.get("status") or "").lower()
            if st in ("saved", "failed", "skipped", "cancelled"):
                continue
            if t.get("source") == "link":
                if not self._cancel_link_task(tid):
                    self._task_upsert_safe(tid, status="cancelled", err="已取消下载", why="已取消下载",
                                           finished=now, updated=now)
            elif _task_store is not None:
                _task_store.send_command("cancel", tid)
                if not self._auto_save_running():
                    # 自动保存未运行则没有 worker 消费命令，直接收起等待/排队中的任务
                    self._task_upsert_safe(tid, status="cancelled", err="已取消下载", why="已取消下载",
                                           finished=now, updated=now)
        self.refresh_tasks()

    def retry_selected_tasks(self):
        sel = self._selected_task_objs()
        if not sel:
            return
        now = time.time()
        link_urls = []
        for t in sel:
            tid = t.get("id") or ""
            st = str(t.get("status") or "").lower()
            if st not in ("failed", "cancelled", "skipped"):
                continue
            if t.get("source") == "link":
                u = str(t.get("url") or "").strip()
                if u.startswith(("http://", "https://")):
                    link_urls.append(u)
            else:
                if not self._auto_save_running():
                    self.set_msg(T("请先在首页开启自动保存，再重试网页/深度嗅探任务。", "Start auto-save on the home page before retrying web/deep-sniff tasks."), ok=False)
                    continue
                if _task_store is not None:
                    _task_store.send_command("retry", tid)
                self._task_upsert_safe(tid, status="queued", progress=0, err="", why="",
                                       file="", bytes=0, detail="已重新加入队列", updated=now)
        if link_urls:
            self._enqueue_link_urls(link_urls)
        self.refresh_tasks()

    def remove_selected_tasks(self):
        sel = self._selected_task_objs()
        if not sel:
            return
        terminal = {"saved", "failed", "skipped", "cancelled"}
        if any(str(t.get("status") or "").lower() not in terminal for t in sel):
            QMessageBox.information(self, T("仍有进行中的任务", "Active tasks selected"),
                                    T("进行中、等待中或已暂挂的任务请先取消，再移除记录。", "Cancel active, queued or paused tasks before removing them."))
            return
        ids = [t.get("id") for t in sel if t.get("id")]
        if _task_store is not None:
            _task_store.delete_tasks(ids)
        self.refresh_tasks()

    def clear_finished_tasks(self):
        if not self._task_store_enabled():
            return
        if _task_store is not None:
            _task_store.clear_tasks(statuses=list(_task_store.TERMINAL_STATUSES))
        self.refresh_tasks()

    def open_selected_task_file(self):
        sel = self._selected_task_objs()
        for t in sel:
            fp = str(t.get("file") or "")
            if fp and os.path.isfile(fp):
                try:
                    QDesktopServices.openUrl(QUrl.fromLocalFile(fp))
                except Exception:
                    pass
                return

    def open_selected_task_folder(self):
        sel = self._selected_task_objs()
        for t in sel:
            fp = str(t.get("file") or "")
            if fp and os.path.isfile(fp):
                try:
                    QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(fp)))
                except Exception:
                    pass
                return

    def copy_selected_task_urls(self):
        urls = []
        for t in self._selected_task_objs():
            u = str(t.get("url") or t.get("page_url") or "").strip()
            if u and u not in urls:
                urls.append(u)
        if not urls:
            return
        try:
            QApplication.clipboard().setText("\n".join(urls))
            self.set_msg(TF("已复制 {n} 条链接。", "Copied {n} link(s).", n=len(urls)), ok=True)
        except Exception:
            pass

    # ================================================================== 识别记录页（v4.7.0）
    def _build_records(self, page):
        lay = QVBoxLayout(page)
        lay.setContentsMargins(20, 16, 20, 14)
        lay.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel(T("识别记录与直播回看", "Capture records & live replay"))
        title.setObjectName("secTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.lbl_rec_stats = QLabel("")
        self.lbl_rec_stats.setObjectName("hint")
        head.addWidget(self.lbl_rec_stats)
        lay.addLayout(head)

        desc = QLabel(T(
            "查看已保存、失败或跳过的视频记录；支持按关键词、站点、类型、状态和最近时间过滤。选中视频可查看缩略图和详情；直播录制按分段列出，可直接回看。清空记录只删除列表档案，不会删除已保存的视频文件。",
            "Review saved, failed or skipped captures; filter by keyword, site, kind, status and recent time. Select a record to preview its thumbnail and details; live recordings are listed by segment for replay. Clearing records removes the history list only — saved video files are not deleted."))
        desc.setObjectName("hint")
        desc.setWordWrap(True)
        lay.addWidget(desc)

        flt = QFrame()
        flt.setObjectName("infoBox")
        fl = QVBoxLayout(flt)
        fl.setContentsMargins(12, 9, 12, 9)
        fl.setSpacing(6)
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.edt_rec_query = QLineEdit()
        self.edt_rec_query.setPlaceholderText(T("搜索标题 / 站点 / 文件名 / 链接…", "Search title / site / file / URL…"))
        self.edt_rec_query.setClearButtonEnabled(True)
        row1.addWidget(self.edt_rec_query, 1)
        self.cmb_rec_site = QComboBox()
        self.cmb_rec_site.setMinimumWidth(120)
        row1.addWidget(self.cmb_rec_site)
        self.cmb_rec_kind = QComboBox()
        self.cmb_rec_kind.addItem(T("全部类型", "All types"), "")
        self.cmb_rec_kind.addItem(T("直播回看", "Live replay"), "live")
        self.cmb_rec_kind.addItem(T("链接下载", "Link download"), "link")
        self.cmb_rec_kind.addItem(T("网页 / 客户端", "Web / app"), "web")
        row1.addWidget(self.cmb_rec_kind)
        self.cmb_rec_status = QComboBox()
        self.cmb_rec_status.addItem(T("全部状态", "All status"), "")
        self.cmb_rec_status.addItem(T("已保存", "Saved"), "saved")
        self.cmb_rec_status.addItem(T("失败", "Failed"), "failed")
        self.cmb_rec_status.addItem(T("已跳过", "Skipped"), "skipped")
        row1.addWidget(self.cmb_rec_status)
        self.cmb_rec_days = QComboBox()
        self.cmb_rec_days.addItem(T("全部时间", "All time"), 0)
        self.cmb_rec_days.addItem(T("最近 1 天", "Last 24h"), 1)
        self.cmb_rec_days.addItem(T("最近 7 天", "Last 7 days"), 7)
        self.cmb_rec_days.addItem(T("最近 30 天", "Last 30 days"), 30)
        row1.addWidget(self.cmb_rec_days)
        row1.addWidget(self._btn(T("刷新", "Refresh"), self.refresh_records, kind="outline"))
        self.btn_rec_clear = self._btn(T("清空记录", "Clear records"), self.clear_record_history, kind="outline")
        row1.addWidget(self.btn_rec_clear)
        fl.addLayout(row1)
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        _rec_tip = QLabel(T("可按住 Ctrl / Shift 多选记录：对失败记录一键重试、批量移除记录或复制链接（移除记录不会删除视频文件）。",
                            "Use Ctrl / Shift to select multiple records: retry failed records, remove records or copy links (removing records never deletes video files)."))
        _rec_tip.setObjectName("hint")
        _rec_tip.setWordWrap(True)
        row2.addWidget(_rec_tip, 1)
        self.btn_rec_retry = self._btn(T("重试失败所选", "Retry selected failed"), self.retry_selected_records, kind="outline")
        self.btn_rec_remove = self._btn(T("移除所选记录", "Remove selected"), self.remove_selected_records, kind="outline")
        self.btn_rec_copy_url = self._btn(T("复制所选链接", "Copy selected links"), self.copy_selected_record_urls, kind="outline")
        row2.addWidget(self.btn_rec_retry)
        row2.addWidget(self.btn_rec_remove)
        row2.addWidget(self.btn_rec_copy_url)
        fl.addLayout(row2)
        lay.addWidget(flt)

        self._rec_controls = [self.edt_rec_query, self.cmb_rec_site, self.cmb_rec_kind,
                              self.cmb_rec_status, self.cmb_rec_days, self.btn_rec_clear,
                              self.btn_rec_retry, self.btn_rec_remove, self.btn_rec_copy_url]

        split = QHBoxLayout()
        split.setSpacing(10)
        self.tree_rec = QTreeWidget()
        self.tree_rec.setColumnCount(6)
        self.tree_rec.setHeaderLabels([T("时间", "Time"), T("类型", "Type"), T("站点", "Site"),
                                       T("标题", "Title"), T("大小", "Size"), T("状态", "Status")])
        self.tree_rec.setRootIsDecorated(False)
        self.tree_rec.setAlternatingRowColors(True)
        self.tree_rec.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree_rec.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree_rec.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hdr = self.tree_rec.header()
        hdr.setSectionResizeMode(QHeaderView.Interactive)
        hdr.setSectionResizeMode(3, QHeaderView.Stretch)
        self.tree_rec.setColumnWidth(0, 105)
        self.tree_rec.setColumnWidth(1, 82)
        self.tree_rec.setColumnWidth(2, 82)
        self.tree_rec.setColumnWidth(4, 72)
        self.tree_rec.setColumnWidth(5, 58)
        self.tree_rec.currentItemChanged.connect(lambda *a: self._on_record_selected())
        self.tree_rec.itemDoubleClicked.connect(lambda *a: self.play_record_selected())
        split.addWidget(self.tree_rec, 1)

        pv = QFrame()
        pv.setObjectName("infoBox")
        pv.setMinimumWidth(300)
        pv.setMaximumWidth(340)
        pl = QVBoxLayout(pv)
        pl.setContentsMargins(12, 10, 12, 10)
        pl.setSpacing(6)
        pt = QLabel(T("预览", "Preview"))
        pt.setObjectName("secTitle")
        pl.addWidget(pt)
        self.lbl_rec_thumb = QLabel(T("选择一条记录查看预览", "Select a record to preview"))
        self.lbl_rec_thumb.setAlignment(Qt.AlignCenter)
        self.lbl_rec_thumb.setFixedHeight(158)
        self.lbl_rec_thumb.setStyleSheet(
            "background:#eef1f5; border-radius:8px; color:#8b93a1; font-size:12px;")
        self.lbl_rec_thumb.setWordWrap(True)
        pl.addWidget(self.lbl_rec_thumb)
        self.lbl_rec_title = QLabel("")
        self.lbl_rec_title.setWordWrap(True)
        self.lbl_rec_title.setStyleSheet("font-weight:700; color:#111827;")
        pl.addWidget(self.lbl_rec_title)
        self.lbl_rec_meta = QLabel("")
        self.lbl_rec_meta.setObjectName("infoText")
        self.lbl_rec_meta.setWordWrap(True)
        self.lbl_rec_meta.setTextInteractionFlags(Qt.TextSelectableByMouse)
        pl.addWidget(self.lbl_rec_meta)
        self.lbl_rec_path = QLabel("")
        self.lbl_rec_path.setObjectName("hint")
        self.lbl_rec_path.setWordWrap(True)
        self.lbl_rec_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        pl.addWidget(self.lbl_rec_path)
        self.lbl_rec_err = QLabel("")
        self.lbl_rec_err.setWordWrap(True)
        self.lbl_rec_err.setStyleSheet("color:#d97706; font-size:12px;")
        self.lbl_rec_err.setVisible(False)
        pl.addWidget(self.lbl_rec_err)
        self.lbl_live_parts = QLabel(T("直播回看片段（双击播放）：", "Live replay parts (double-click to play):"))
        self.lbl_live_parts.setObjectName("hint")
        self.lbl_live_parts.setVisible(False)
        pl.addWidget(self.lbl_live_parts)
        self.lst_live_parts = QListWidget()
        self.lst_live_parts.setMaximumHeight(112)
        self.lst_live_parts.setVisible(False)
        self.lst_live_parts.itemDoubleClicked.connect(self._play_live_part_item)
        pl.addWidget(self.lst_live_parts)
        self.btn_rec_play = self._btn(T("播放视频", "Play video"), self.play_record_selected, kind="green", bold=True)
        self.btn_rec_folder = self._btn(T("打开文件夹", "Open folder"), self.open_record_folder, kind="outline")
        self.btn_rec_source = self._btn(T("打开来源页", "Open source"), self.open_record_source, kind="outline")
        self.btn_rec_copy = self._btn(T("复制路径", "Copy path"), self.copy_record_path, kind="outline")
        pl.addWidget(self.btn_rec_play)
        br1 = QHBoxLayout()
        br1.setSpacing(6)
        br1.addWidget(self.btn_rec_folder)
        br1.addWidget(self.btn_rec_source)
        pl.addLayout(br1)
        pl.addWidget(self.btn_rec_copy)
        pl.addStretch(1)
        split.addWidget(pv)
        lay.addLayout(split, 1)

        self.edt_rec_query.textChanged.connect(self._on_records_filter_changed)
        self.cmb_rec_site.currentIndexChanged.connect(self._on_records_filter_changed)
        self.cmb_rec_kind.currentIndexChanged.connect(self._on_records_filter_changed)
        self.cmb_rec_status.currentIndexChanged.connect(self._on_records_filter_changed)
        self.cmb_rec_days.currentIndexChanged.connect(self._on_records_filter_changed)
        self._reset_record_preview()

    def _on_tab_changed(self, idx):
        try:
            if self.tabs.currentWidget() is getattr(self, "page_records", None):
                self.refresh_records()
            elif self.tabs.currentWidget() is getattr(self, "page_tasks", None):
                self.refresh_tasks()
        except Exception:
            pass

    def _record_key(self, rec):
        if not isinstance(rec, dict):
            return ""
        return "%s|%s|%s" % (rec.get("file") or "", rec.get("ts") or "", rec.get("title") or "")

    def _record_kind_text(self, rec):
        grp = core.capture_kind_group(rec)
        if grp == "live":
            return T("直播回看", "Live")
        if grp == "link":
            return T("链接下载", "Link")
        return T("网页/客户端", "Web/App")

    def _record_status_text(self, rec):
        st = str(rec.get("status") or "saved").lower()
        if st in ("saved", "ok", "done", "success"):
            return T("已保存", "Saved")
        if st == "skipped":
            return T("已跳过", "Skipped")
        if st == "failed":
            return T("失败", "Failed")
        return st or T("已保存", "Saved")

    def _on_records_filter_changed(self, *_a):
        if getattr(self, "_rec_loading", False):
            return
        self.refresh_records()

    def refresh_records(self):
        if not hasattr(self, "tree_rec"):
            return
        enabled = core.feature_on(self.cfg, "capture_history")
        self._rec_loading = True
        try:
            for w in getattr(self, "_rec_controls", []):
                try:
                    w.setEnabled(enabled)
                except Exception:
                    pass
            if not enabled:
                self._rec_records = []
                self._rec_filtered = []
                self._rec_all_by_key = {}
                self.tree_rec.clear()
                self.lbl_rec_stats.setText(T("识别记录已在「设置 → 功能开关」中关闭",
                                             "Capture records are turned off in Settings → Feature switches"))
                self._reset_record_preview()
                return
            sig_before = self._history_file_sig_now()
            records = core.load_capture_records(limit=800)
            self._rec_records = records
            self._rec_all_by_key = {self._record_key(r): r for r in records}
            # 站点下拉：保留当前选择，加入新出现的站点
            cur_site = self.cmb_rec_site.currentData() or ""
            sites = core.capture_record_sites(records)
            self.cmb_rec_site.blockSignals(True)
            try:
                self.cmb_rec_site.clear()
                self.cmb_rec_site.addItem(T("全部站点", "All sites"), "")
                for s in sites:
                    self.cmb_rec_site.addItem(s, s)
                idx = self.cmb_rec_site.findData(cur_site)
                self.cmb_rec_site.setCurrentIndex(idx if idx >= 0 else 0)
            finally:
                self.cmb_rec_site.blockSignals(False)
            filtered = core.filter_capture_records(
                records,
                query=self.edt_rec_query.text(),
                site=self.cmb_rec_site.currentData() or "",
                kind=self.cmb_rec_kind.currentData() or "",
                status=self.cmb_rec_status.currentData() or "",
                days=int(self.cmb_rec_days.currentData() or 0),
            )
            self._rec_filtered = filtered
            self.tree_rec.blockSignals(True)
            self.tree_rec.clear()
            restore_item = None
            for rec in filtered:
                key = self._record_key(rec)
                item = QTreeWidgetItem([
                    time.strftime("%m-%d %H:%M", time.localtime(rec.get("ts") or 0)) if rec.get("ts") else "-",
                    self._record_kind_text(rec),
                    rec.get("site") or "-",
                    rec.get("title") or os.path.basename(rec.get("file") or "") or "-",
                    fmt_size(rec.get("bytes") or 0) if rec.get("bytes") else "-",
                    self._record_status_text(rec),
                ])
                item.setData(0, Qt.UserRole, key)
                st = str(rec.get("status") or "saved").lower()
                if st == "failed":
                    item.setForeground(5, QColor("#d97706"))
                elif st == "skipped":
                    item.setForeground(5, QColor("#6b7280"))
                else:
                    item.setForeground(5, QColor("#00a870"))
                try:
                    item.setToolTip(3, (rec.get("title") or "") + "\n" + (rec.get("file") or rec.get("url") or ""))
                except Exception:
                    pass
                self.tree_rec.addTopLevelItem(item)
                if key == self._selected_record_key:
                    restore_item = item
            self.tree_rec.blockSignals(False)
            n_all = len(filtered)
            n_saved = sum(1 for r in filtered if str(r.get("status") or "saved") in ("saved", "ok", "done", "success"))
            n_failed = sum(1 for r in filtered if str(r.get("status") or "") == "failed")
            n_skip = sum(1 for r in filtered if str(r.get("status") or "") == "skipped")
            self.lbl_rec_stats.setText(TF(
                "显示 {n}/{total} 条  ·  已保存 {s}  ·  失败 {f}  ·  跳过 {k}",
                "Showing {n}/{total}  ·  Saved {s}  ·  Failed {f}  ·  Skipped {k}",
                n=n_all, total=len(records), s=n_saved, f=n_failed, k=n_skip))
            self._rec_loading = False
            if restore_item is not None or filtered:
                pick = restore_item if restore_item is not None else self.tree_rec.topLevelItem(0)
                self.tree_rec.blockSignals(True)
                try:
                    self.tree_rec.setCurrentItem(pick)
                finally:
                    self.tree_rec.blockSignals(False)
                if restore_item is not None:
                    self.tree_rec.scrollToItem(restore_item)
                self._on_record_selected()
            else:
                self._selected_record_key = ""
                self._reset_record_preview()
            # 记录读取前快照；读取期间若有新写入，下一次轮询仍能发现并自动刷新
            self._rec_file_sig = sig_before
        finally:
            self._rec_loading = False

    def _reset_record_preview(self):
        self._thumb_token = getattr(self, "_thumb_token", 0) + 1
        self._thumb_request_path = ""
        if not hasattr(self, "lbl_rec_thumb"):
            return
        self.lbl_rec_thumb.setPixmap(QPixmap())
        self.lbl_rec_thumb.setText(T("选择一条记录查看预览", "Select a record to preview"))
        self.lbl_rec_title.setText("")
        self.lbl_rec_meta.setText("")
        self.lbl_rec_path.setText("")
        self.lbl_rec_err.setVisible(False)
        self.lbl_rec_err.setText("")
        self.lst_live_parts.clear()
        self.lst_live_parts.setVisible(False)
        self.lbl_live_parts.setVisible(False)
        for b in (self.btn_rec_play, self.btn_rec_folder, self.btn_rec_source, self.btn_rec_copy):
            try:
                b.setEnabled(False)
            except Exception:
                pass

    def _current_record(self):
        try:
            item = self.tree_rec.currentItem()
        except Exception:
            item = None
        if item is None:
            return None
        key = item.data(0, Qt.UserRole)
        return (getattr(self, "_rec_all_by_key", {}) or {}).get(key) or (getattr(self, "_rec_by_key", {}) or {}).get(key)

    def _on_record_selected(self):
        if getattr(self, "_rec_loading", False):
            return
        rec = self._current_record()
        if rec is None:
            self._selected_record_key = ""
            self._reset_record_preview()
            return
        self._selected_record_key = self._record_key(rec)
        self._show_record_preview(rec)

    def _show_record_preview(self, rec):
        if not rec:
            self._reset_record_preview()
            return
        self._thumb_token += 1
        token = self._thumb_token
        fp = rec.get("file") or ""
        exists = bool(fp and os.path.isfile(fp))
        ts = rec.get("ts") or 0
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else "-"
        st = self._record_status_text(rec)
        meta_lines = [
            TF("时间：{t}", "Time: {t}", t=when),
            TF("类型：{k}   站点：{s}", "Type: {k}   Site: {s}",
               k=self._record_kind_text(rec), s=rec.get("site") or "-"),
            TF("大小：{z}   状态：{st}", "Size: {z}   Status: {st}",
               z=fmt_size(rec.get("bytes") or 0) if rec.get("bytes") else "-", st=st),
        ]
        if rec.get("url"):
            meta_lines.append(TF("来源：{u}", "Source: {u}", u=str(rec.get("url"))[:160]))
        self.lbl_rec_title.setText(rec.get("title") or os.path.basename(fp) or rec.get("url") or T("（无标题）", "(Untitled)"))
        self.lbl_rec_meta.setText("\n".join(meta_lines))
        self.lbl_rec_path.setText(fp if fp else T("（无本地文件）", "(No local file)"))
        err_text = str(rec.get("err") or rec.get("why") or "").strip()
        if err_text:
            self.lbl_rec_err.setText(TF("说明：{m}", "Details: {m}", m=err_text[:300]))
            self.lbl_rec_err.setVisible(True)
        else:
            self.lbl_rec_err.setVisible(False)
            self.lbl_rec_err.setText("")
        # 直播回看：列出同场直播的所有分段
        parts = core.live_replay_parts(rec, self._rec_records) if core.capture_kind_group(rec) == "live" else []
        self.lst_live_parts.clear()
        if parts:
            for i, part in enumerate(parts, 1):
                pfp = part.get("file") or ""
                p_ok = bool(pfp and os.path.isfile(pfp))
                txt = TF("第 {n} 段 · {z} · {name}", "Part {n} · {z} · {name}",
                         n=i, z=fmt_size(part.get("bytes") or 0) if part.get("bytes") else "-",
                         name=os.path.basename(pfp) or part.get("title") or "-")
                if not p_ok:
                    txt += T("（文件不存在）", " (missing)")
                it = QListWidgetItem(txt)
                it.setData(Qt.UserRole, part)
                self.lst_live_parts.addItem(it)
                if self._record_key(part) == self._record_key(rec):
                    self.lst_live_parts.setCurrentItem(it)
            self.lbl_live_parts.setVisible(True)
            self.lst_live_parts.setVisible(True)
        else:
            self.lbl_live_parts.setVisible(False)
            self.lst_live_parts.setVisible(False)
        # 按钮状态
        is_live = core.capture_kind_group(rec) == "live"
        self.btn_rec_play.setText(T("回看直播片段", "Replay live part") if is_live else T("播放视频", "Play video"))
        self.btn_rec_play.setEnabled(exists)
        self.btn_rec_folder.setEnabled(exists)
        self.btn_rec_copy.setEnabled(bool(fp or rec.get("url")))
        self.btn_rec_source.setEnabled(str(rec.get("url") or "").lower().startswith(("http://", "https://")))
        # 缩略图（后台抽取，避免卡界面）
        self.lbl_rec_thumb.setPixmap(QPixmap())
        if exists and fp.lower().endswith((".mp4", ".mov", ".mkv", ".flv", ".ts", ".webm", ".m4v", ".avi")):
            self.lbl_rec_thumb.setText(T("正在生成预览图…", "Generating thumbnail…"))
            self._thumb_request_path = fp

            def worker(path=fp, tok=token):
                out = ""
                try:
                    out = core.make_video_thumbnail(path)
                except Exception:
                    out = ""
                try:
                    self.bridge.sig.emit("record_thumb", {"token": tok, "path": out})
                except Exception:
                    pass

            threading.Thread(target=worker, daemon=True, name="record-thumb").start()
        else:
            self.lbl_rec_thumb.setText(T("该记录没有可预览的本地视频文件", "No local video file to preview"))

    def _on_record_thumb(self, data):
        try:
            if not isinstance(data, dict):
                return
            if int(data.get("token") or -1) != int(self._thumb_token):
                return
            path = str(data.get("path") or "")
            if not path or not os.path.isfile(path):
                self.lbl_rec_thumb.setPixmap(QPixmap())
                self.lbl_rec_thumb.setText(T("暂无缩略图（缺少 ffmpeg 或视频无法解码）",
                                             "No thumbnail (ffmpeg missing or video cannot be decoded)"))
                return
            pm = QPixmap(path)
            if pm.isNull():
                self.lbl_rec_thumb.setText(T("缩略图读取失败", "Could not read thumbnail"))
                return
            self.lbl_rec_thumb.setPixmap(pm.scaled(self.lbl_rec_thumb.width() - 8, self.lbl_rec_thumb.height() - 8,
                                                   Qt.KeepAspectRatio, Qt.SmoothTransformation))
        except Exception:
            pass

    def play_record_selected(self, rec=None):
        if rec is None:
            rec = self._current_record()
        if not rec:
            return
        fp = rec.get("file") or ""
        if not fp or not os.path.isfile(fp):
            QMessageBox.information(self, T("文件不存在", "File not found"),
                                    T("这条记录没有可播放的本地视频文件（可能已被移动或删除）。",
                                      "This record has no local video file to play (it may have been moved or deleted)."))
            return
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(fp))
        except Exception as e:
            QMessageBox.warning(self, T("无法播放", "Could not play"), str(e))

    def _play_live_part_item(self, item):
        try:
            if item is not None:
                rec = item.data(Qt.UserRole)
                if isinstance(rec, dict):
                    self.play_record_selected(rec)
        except Exception:
            pass

    def open_record_folder(self):
        rec = self._current_record()
        if not rec:
            return
        fp = rec.get("file") or ""
        if not fp:
            QMessageBox.information(self, T("没有文件", "No file"), T("这条记录没有本地文件路径。", "This record has no local file path."))
            return
        folder = fp if os.path.isdir(fp) else os.path.dirname(fp)
        if not folder or not os.path.isdir(folder):
            QMessageBox.information(self, T("文件夹不存在", "Folder not found"), T("保存该视频的文件夹不存在。", "The folder for this video does not exist."))
            return
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
        except Exception as e:
            QMessageBox.warning(self, T("打不开文件夹", "Could not open folder"), str(e))

    def copy_record_path(self):
        rec = self._current_record()
        if not rec:
            return
        text = rec.get("file") or rec.get("url") or ""
        try:
            QApplication.clipboard().setText(text)
        except Exception:
            pass

    def open_record_source(self):
        rec = self._current_record()
        if not rec:
            return
        u = str(rec.get("url") or "").strip()
        if not u.lower().startswith(("http://", "https://")):
            return
        try:
            QDesktopServices.openUrl(QUrl(u))
        except Exception as e:
            QMessageBox.warning(self, T("打不开链接", "Could not open link"), str(e))

    def clear_record_history(self):
        if not core.feature_on(self.cfg, "capture_history"):
            return
        ans = QMessageBox.question(
            self, T("清空识别记录", "Clear records"),
            T("确定清空识别记录列表吗？只会删除记录列表，不会删除已保存的视频文件。",
              "Clear the capture record list? Saved video files will not be deleted."),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return
        core.clear_download_history()
        self._selected_record_key = ""
        self.refresh_records()

    def _selected_records(self):
        out = []
        try:
            items = list(self.tree_rec.selectedItems())
        except Exception:
            items = []
        seen = set()
        for it in items:
            key = it.data(0, Qt.UserRole)
            if not key or key in seen:
                continue
            seen.add(key)
            rec = (getattr(self, "_rec_all_by_key", {}) or {}).get(key)
            if rec:
                out.append(rec)
        if not out:
            cur = self._current_record()
            if cur:
                out.append(cur)
        return out

    def retry_selected_records(self):
        recs = [r for r in self._selected_records() if str(r.get("status") or "").lower() == "failed"]
        urls = []
        for r in recs:
            u = str(r.get("url") or "").strip()
            if u.lower().startswith(("http://", "https://")) and u not in urls:
                urls.append(u)
        if not urls:
            QMessageBox.information(self, T("没有可重试的记录", "Nothing to retry"),
                                    T("请先选择状态为「失败」且带来源链接的记录。", "Select failed records that include a source URL first."))
            return
        added = self._enqueue_link_urls(urls)
        if added:
            self.tabs.setCurrentWidget(self.page_tasks)
            self.set_msg(TF("已把 {n} 条失败记录重新加入下载队列。", "Re-queued {n} failed record(s).", n=added), ok=True)

    def remove_selected_records(self):
        recs = self._selected_records()
        keys = [self._record_key(r) for r in recs if self._record_key(r)]
        if not keys:
            return
        ans = QMessageBox.question(
            self, T("移除所选记录", "Remove selected records"),
            TF("确定从识别记录中移除所选的 {n} 条记录吗？只删除记录列表，不会删除已保存的视频文件。",
               "Remove the {n} selected record(s) from the capture list? Saved video files will not be deleted.", n=len(keys)),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return
        removed = core.delete_capture_records(keys)
        if removed < 0:
            QMessageBox.warning(self, T("移除失败", "Remove failed"),
                                T("记录文件正被占用或无权限写入，请稍后再试。", "The record file is busy or not writable; try again later."))
            return
        self._selected_record_key = ""
        self.refresh_records()

    def copy_selected_record_urls(self):
        recs = self._selected_records()
        urls = []
        for r in recs:
            u = str(r.get("url") or "").strip()
            if u and u not in urls:
                urls.append(u)
        if not urls:
            self.set_msg(T("所选记录没有可复制的链接。", "The selected record(s) have no URL to copy."), ok=False)
            return
        try:
            QApplication.clipboard().setText("\n".join(urls))
            self.set_msg(TF("已复制 {n} 条链接到剪贴板。", "Copied {n} link(s) to the clipboard.", n=len(urls)), ok=True)
        except Exception:
            pass

    # ================================================================== 功能介绍页
    def _build_info(self, page):
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        holder = QWidget()
        holder.setObjectName("settingsHolder")
        vl = QVBoxLayout(holder)
        vl.setContentsMargins(18, 14, 18, 16)
        vl.setSpacing(10)
        scroll.setWidget(holder)
        outer.addWidget(scroll)

        head = QVBoxLayout()
        head.setSpacing(3)
        title = QLabel(T("功能介绍", "Features"))
        title.setObjectName("secTitle")
        sub = QLabel(T("下面用日常说法说明每个功能是做什么的、应该怎么用。",
                       "A plain-language guide to what each feature does and how to use it."))
        sub.setObjectName("hint")
        head.addWidget(title)
        head.addWidget(sub)
        vl.addLayout(head)

        quick = QFrame()
        quick.setObjectName("infoBox")
        ql = QHBoxLayout(quick)
        ql.setContentsMargins(16, 10, 16, 10)
        ql.setSpacing(18)
        steps = [
            ("1", T("到「设置」确认视频保存位置", "Confirm the video save folder in Settings")),
            ("2", T("回「自动保存」点开启", "Go back to Auto-save and click Start")),
            ("3", T("正常播放视频，完成后在列表查看", "Play videos normally, then find them in the list")),
        ]
        for num, text in steps:
            step_box = QHBoxLayout()
            step_box.setSpacing(7)
            no = QLabel(num)
            no.setFixedSize(22, 22)
            no.setAlignment(Qt.AlignCenter)
            no.setStyleSheet("background:#00a870; color:#ffffff; border-radius:11px; font-weight:700;")
            lab = QLabel(text)
            lab.setObjectName("infoText")
            step_box.addWidget(no)
            step_box.addWidget(lab)
            ql.addLayout(step_box)
        ql.addStretch(1)
        vl.addWidget(quick)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)

        def feature(title_text, desc_text):
            card = QFrame()
            card.setObjectName("card")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(18, 13, 18, 13)
            cl.setSpacing(5)
            t = QLabel(title_text)
            t.setObjectName("featureTitle")
            d = QLabel(desc_text)
            d.setObjectName("featureDesc")
            d.setWordWrap(True)
            d.setAlignment(Qt.AlignLeft | Qt.AlignTop)
            d.setMinimumHeight(54)
            cl.addWidget(t)
            cl.addWidget(d)
            return card

        cards = [
            (T("自动保存", "Auto-save"),
             T("点击首页「开启自动保存」，在抖音、哔哩哔哩客户端或浏览器里正常播放视频，完整视频会自动保存到电脑。再点一次即可停止，并自动恢复普通联网。",
               "Click \"Start auto-save\" on the home page and play videos normally in Douyin, the Bilibili desktop app or a browser — complete videos are saved to your PC automatically. Click again to stop and restore normal networking.")),
            (T("网页视频", "Web video"),
             TF("自动保存 Edge 和 Chrome 里播放的网页视频，支持 B站、抖音网页版、百度好看、微博、小红书、快手、YouTube、X 等；「网页视频」页按类别单独列出全部支持网站（{n} 个可用站点，另灰显标注 {off} 个已停运站点；含国外视频、短视频、新闻媒体、电视课程等）；播放中切换清晰度会保留更高清的一份，默认替换低清旧文件，可在「设置」关闭替换以保留旧视频；切换视频会分别保存且不混流；部分视频需要先登录对应账号。",
               "Automatically saves web videos played in Edge and Chrome, including Bilibili, Douyin web, Baidu Haokan, Weibo, Xiaohongshu, Kuaishou, YouTube, X and more. The Web video page lists every supported site by category ({n} available sites, plus {off} shut-down sites greyed out, including global video, short-video, news, TV and courses). Changing quality while playing keeps the higher-quality copy and replaces the old file by default (turn replacement off in Settings to keep the old video). Switching videos saves each one separately without mixing streams. Some videos require signing in first.", n=_sites.count_active_sites(), off=len(_sites.offline_sites()))),
            (T("哔哩哔哩电脑客户端", "Bilibili desktop app"),
             T("在哔哩哔哩电脑客户端里看视频时自动保存原画视频，支持分 P、合集、番剧切集以及播放中切换清晰度；客户端保持普通联网，不需要代理。开关在「网页视频」页，默认开启；是否随自动保存自动重开由首页「客户端重启方式」控制。",
               "Saves original-quality videos watched in the Bilibili desktop app, including parts, collections, episode switches and quality changes while playing. The app keeps normal networking and needs no proxy. The switch is on the Web video page and is on by default; automatic reopening follows the Auto-save tab's client reopen mode.")),
            (T("链接下载", "Link download"),
             T("粘贴视频链接即可下载：抖音链接会直接保存无水印原片，其他网站自动解析。复制抖音分享链接时也会自动识别并下载，可在设置中关闭。",
               "Paste a video link to download it: Douyin links save the watermark-free original directly, while other sites are parsed automatically. Copying a Douyin share link also starts a download automatically and can be turned off in Settings.")),
            (T("设置", "Settings"),
             T("可以更改视频保存位置、链接下载位置、抖音和哔哩哔哩客户端程序位置、界面语言、服务端口、视频画质、抓取模式、清晰度升级时是否自动替换旧视频，以及自动恢复、剪贴板识别和退出时恢复联网等选项。",
               "Change the video save folder, link download folder, Douyin and Bilibili app paths, interface language, service port, video quality, capture mode, whether to replace old videos when quality is upgraded, auto-recovery, clipboard detection, restore networking on exit and more.")),
            (T("抓取模式", "Capture mode"),
             T("普通模式（默认）方便抓取：等待更短、重试更多，B站解析失败时可用电脑上的上游代理兜底；安全模式更保守：等更久收齐清晰度、请求更少、退避更慢、B站始终直连。可在「设置」随时切换。",
               "Normal mode (default) favors convenience: shorter waits, more retries, and proxy fallback for Bilibili parsing failures. Safe mode is more conservative: longer waits to collect quality streams, fewer requests, slower backoff, and Bilibili always connects directly. Switch anytime in Settings.")),
            (T("高级抓取选项（v4.0.0）", "Advanced grab options (v4.0.0)"),
             T("设置页底部可选：站点黑白名单（拦截不想要的站点）、命名模板（{title} {id} {site} {uploader} {date}）、下载历史档案、多音轨/字幕选择（另存或内嵌）、只下载指定时间段、直播从头下载、合集/播放列表批量下载、HLS 广告分片过滤、直播分段录制、首页「暂停/继续保存队列」以及开播监控（直播间开播后自动录制）。全部可选，默认保持原有行为。",
               "At the bottom of Settings: site allow/deny list, filename template ({title} {id} {site} {uploader} {date}), download history archive, audio/subtitle selection (sidecar or embedded), section download, live-from-start, playlist batch download, HLS ad-segment filtering, segmented live recording, the home-page Pause/Resume save queue button, and a streamer live monitor that records automatically when a watched room goes live. Everything is optional; default behavior is unchanged.")),
            (T("检查与日志", "Checks & Log"),
             T("查看程序组件、安全证书、服务端口、网络和保存位置是否正常；遇到网络异常时，点击「恢复正常网络」即可恢复。",
               "Check whether components, the security certificate, service port, network and save folder are healthy; if networking looks abnormal, click \"Recover network\".")),
            (T("使用提示", "Tips"),
             T("本软件不设置开机自启，也不修改系统代理；只有点击「开启自动保存」后才会运行。关闭软件时默认停止自动保存并恢复普通联网。",
               "This app never adds a startup entry and never changes the system proxy; it only runs after you click \"Start auto-save\". Closing the app stops auto-save and restores normal networking by default.")),
        ]
        for i, (ft, fd) in enumerate(cards):
            grid.addWidget(feature(ft, fd), i // 2, i % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        vl.addLayout(grid)

        tip = QLabel(T("遇到问题可先到「检查与日志」点「开始检查」，检查结果可直接复制；需要更完整的说明可查看便携文件夹里的「使用说明.txt」。",
                       "If something goes wrong, open \"Checks & Log\" and click \"Run checks\"; results can be copied directly. For a fuller guide, see 使用说明.txt (Chinese) or User Guide (EN).txt in the portable folder."))
        tip.setObjectName("hint")
        tip.setWordWrap(True)
        vl.addWidget(tip)

        # ---- 作者水印与 GitHub 关注卡片 ----
        author = QFrame()
        author.setObjectName("infoBox")
        al = QHBoxLayout(author)
        al.setContentsMargins(16, 10, 16, 10)
        al.setSpacing(12)
        av = QLabel()
        av.setFixedSize(56, 56)
        av.setAlignment(Qt.AlignCenter)
        try:
            pm = QIcon(resource_path("app_icon.ico")).pixmap(56, 56)
            if not pm.isNull():
                av.setPixmap(pm)
        except Exception:
            pass
        al.addWidget(av)
        avcol = QVBoxLayout()
        avcol.setSpacing(2)
        lbl_a1 = QLabel(TF("作者：{name}  ·  欢迎关注 GitHub 支持更新",
                           "Author: {name}  ·  Follow on GitHub for updates", name=core.APP_AUTHOR))
        lbl_a1.setObjectName("featureTitle")
        lbl_a2 = QLabel("GitHub: " + core.APP_GITHUB + "  ·  Email: " + core.APP_AUTHOR_EMAIL)
        lbl_a2.setObjectName("hint")
        lbl_a2.setTextInteractionFlags(Qt.TextSelectableByMouse)
        avcol.addWidget(lbl_a1)
        avcol.addWidget(lbl_a2)
        al.addLayout(avcol, 1)
        gh_url = core.APP_GITHUB
        al.addWidget(self._btn(T("关注 GitHub（@666906）", "Follow @666906 on GitHub"),
                               lambda: QDesktopServices.openUrl(QUrl(gh_url)), kind="green", bold=True))
        vl.addWidget(author)
        vl.addStretch(1)

    # ================================================================== 设置页
    def _build_settings(self, page):
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        holder = QWidget()
        holder.setObjectName("settingsHolder")
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(16, 12, 16, 10)
        hl.setSpacing(10)
        scroll.setWidget(holder)
        outer.addWidget(scroll, 1)

        # ---- 卡片零：界面语言
        card0 = QFrame()
        card0.setObjectName("card")
        g0 = QGridLayout(card0)
        g0.setContentsMargins(22, 12, 22, 12)
        g0.setHorizontalSpacing(10)
        g0.setVerticalSpacing(5)
        g0.setColumnStretch(0, 0)
        g0.setColumnStretch(1, 1)
        t0 = QLabel(T("界面语言", "Language"))
        t0.setObjectName("secTitle")
        g0.addWidget(t0, 0, 0, 1, 2)
        g0.addWidget(QLabel(T("显示语言", "Interface language")), 1, 0)
        self.cmb_language = QComboBox()
        self.cmb_language.addItem("简体中文", "zh")
        self.cmb_language.addItem("English", "en")
        self.cmb_language.setCurrentIndex(1 if core._norm_language(self.cfg.get("language", "zh")) == "en" else 0)
        self.cmb_language.setFixedWidth(220)
        g0.addWidget(self.cmb_language, 1, 1, Qt.AlignLeft)
        hint_lang = QLabel(T("选择后点击下方「保存设置」立即切换界面语言，无需重启软件；切换时正在进行的链接下载需先完成或取消。",
                             "Choose a language and click \"Save settings\" below to switch immediately — no restart needed. If a link download is running, finish or cancel it before switching."))
        hint_lang.setObjectName("hint")
        hint_lang.setWordWrap(True)
        g0.addWidget(hint_lang, 2, 1)
        hl.addWidget(card0)

        # ---- 卡片一：保存位置
        card1 = QFrame()
        card1.setObjectName("card")
        g1 = QGridLayout(card1)
        g1.setContentsMargins(22, 12, 22, 12)
        g1.setHorizontalSpacing(10)
        g1.setVerticalSpacing(5)
        g1.setColumnStretch(0, 0)
        g1.setColumnStretch(1, 1)
        t1 = QLabel(T("保存位置", "Save locations"))
        t1.setObjectName("secTitle")
        g1.addWidget(t1, 0, 0, 1, 2)

        g1.addWidget(QLabel(T("视频保存位置", "Video save folder")), 1, 0)
        row_s = QHBoxLayout()
        row_s.setSpacing(8)
        self.edt_save_dir = QLineEdit(self.cfg["save_dir"])
        row_s.addWidget(self.edt_save_dir, 1)
        row_s.addWidget(self._btn(T("更改位置…", "Change…"), lambda: self._browse_dir_into(self.edt_save_dir), kind="outline"))
        row_s.addWidget(self._btn(T("打开", "Open"), lambda: self._open_dir_from_field(self.edt_save_dir), kind="outline"))
        g1.addLayout(row_s, 1, 1)
        hint_s = QLabel(T("抖音、哔哩哔哩客户端和网页视频会自动保存到这个文件夹；更改后点击下方「保存设置」生效，只影响之后保存的视频。",
                          "Douyin, Bilibili desktop app and web videos are saved to this folder; click \"Save settings\" below to apply, affecting only videos saved afterwards."))
        hint_s.setObjectName("hint")
        hint_s.setWordWrap(True)
        g1.addWidget(hint_s, 2, 1)

        g1.addWidget(QLabel(T("链接下载位置", "Link download folder")), 3, 0)
        row_l = QHBoxLayout()
        row_l.setSpacing(8)
        self.edt_link_dir = QLineEdit(self.cfg["link_dir"])
        row_l.addWidget(self.edt_link_dir, 1)
        row_l.addWidget(self._btn(T("更改位置…", "Change…"), lambda: self._browse_dir_into(self.edt_link_dir), kind="outline"))
        row_l.addWidget(self._btn(T("打开", "Open"), lambda: self._open_dir_from_field(self.edt_link_dir), kind="outline"))
        g1.addLayout(row_l, 3, 1)
        hl.addWidget(card1)

        # ---- 卡片二：抖音程序
        card2 = QFrame()
        card2.setObjectName("card")
        g2 = QGridLayout(card2)
        g2.setContentsMargins(22, 12, 22, 12)
        g2.setHorizontalSpacing(10)
        g2.setVerticalSpacing(5)
        g2.setColumnStretch(0, 0)
        g2.setColumnStretch(1, 1)
        t2 = QLabel(T("抖音程序", "Douyin app"))
        t2.setObjectName("secTitle")
        g2.addWidget(t2, 0, 0, 1, 2)
        g2.addWidget(QLabel(T("抖音程序位置", "Douyin app path")), 1, 0)
        row_dy = QHBoxLayout()
        row_dy.setSpacing(8)
        self.edt_douyin_exe = QLineEdit()
        self.edt_douyin_exe.setPlaceholderText(T("例如：D:\\douyin\\douyin.exe", "e.g. D:\\douyin\\douyin.exe"))
        row_dy.addWidget(self.edt_douyin_exe, 1)
        row_dy.addWidget(self._btn(T("自动识别", "Auto-detect"), self.auto_detect_now, kind="green", bold=True))
        row_dy.addWidget(self._btn(T("更改程序…", "Change app…"), lambda: self._browse_exe_into(self.edt_douyin_exe), kind="outline"))
        g2.addLayout(row_dy, 1, 1)
        self.lbl_auto_status = QLabel("")
        self.lbl_auto_status.setWordWrap(True)
        g2.addWidget(self.lbl_auto_status, 2, 1)
        hl.addWidget(card2)

        # ---- 卡片二B：哔哩哔哩客户端程序
        card2b = QFrame()
        card2b.setObjectName("card")
        g2b = QGridLayout(card2b)
        g2b.setContentsMargins(22, 12, 22, 12)
        g2b.setHorizontalSpacing(10)
        g2b.setVerticalSpacing(5)
        g2b.setColumnStretch(0, 0)
        g2b.setColumnStretch(1, 1)
        t2b = QLabel(T("哔哩哔哩客户端", "Bilibili desktop app"))
        t2b.setObjectName("secTitle")
        g2b.addWidget(t2b, 0, 0, 1, 2)
        g2b.addWidget(QLabel(T("客户端程序位置", "App path")), 1, 0)
        row_bl = QHBoxLayout()
        row_bl.setSpacing(8)
        self.edt_bili_exe = QLineEdit()
        self.edt_bili_exe.setPlaceholderText(T("例如：D:\\Program Files\\bilibili\\哔哩哔哩.exe",
                                               "e.g. D:\\Program Files\\bilibili\\bilibili.exe"))
        row_bl.addWidget(self.edt_bili_exe, 1)
        row_bl.addWidget(self._btn(T("自动识别", "Auto-detect"), self.auto_detect_bili_now, kind="green", bold=True))
        row_bl.addWidget(self._btn(T("更改程序…", "Change app…"), lambda: self._browse_bili_exe_into(), kind="outline"))
        g2b.addLayout(row_bl, 1, 1)
        self.lbl_bili_auto_status = QLabel("")
        self.lbl_bili_auto_status.setWordWrap(True)
        g2b.addWidget(self.lbl_bili_auto_status, 2, 1)
        hint_bili = QLabel(T("在哔哩哔哩电脑客户端里看视频时自动保存（无需代理，客户端照常联网）；开关在「网页视频」页，默认开启。",
                             "Saves videos watched in the Bilibili desktop app (no proxy needed; the app keeps normal networking). The switch is on the Web video page and is on by default."))
        hint_bili.setObjectName("hint")
        hint_bili.setWordWrap(True)
        g2b.addWidget(hint_bili, 3, 1)
        hl.addWidget(card2b)

        # ---- 卡片三：运行选项
        card3 = QFrame()
        card3.setObjectName("card")
        g3 = QGridLayout(card3)
        g3.setContentsMargins(22, 12, 22, 12)
        g3.setHorizontalSpacing(10)
        g3.setVerticalSpacing(6)
        g3.setColumnStretch(0, 0)
        g3.setColumnStretch(1, 1)
        t3 = QLabel(T("运行选项", "Runtime options"))
        t3.setObjectName("secTitle")
        g3.addWidget(t3, 0, 0, 1, 2)

        g3.addWidget(QLabel(T("服务端口", "Service port")), 1, 0)
        pf = QHBoxLayout()
        pf.setSpacing(10)
        self.spn_port = QSpinBox()
        self.spn_port.setRange(1024, 65535)
        try:
            self.spn_port.setValue(int(self.cfg.get("port", 8080)))
        except Exception:
            self.spn_port.setValue(8080)
        self.spn_port.setFixedWidth(110)
        pf.addWidget(self.spn_port)
        hintp = QLabel(T("仅本机使用；被占用时，开启会自动换一个空闲端口",
                         "Local use only; if occupied, a free port is chosen automatically when starting"))
        hintp.setObjectName("hint")
        pf.addWidget(hintp)
        pf.addStretch(1)
        g3.addLayout(pf, 1, 1)

        g3.addWidget(QLabel(T("视频画质", "Video quality")), 2, 0)
        _quality_box = QWidget()
        _qb = QVBoxLayout(_quality_box)
        _qb.setContentsMargins(0, 0, 0, 0)
        _qb.setSpacing(4)
        self.cmb_fmt = QComboBox()
        self.cmb_fmt.addItems([T("优先原画（H.264+AAC，兼容性最好）", "Prefer original (H.264+AAC, best compatibility)"),
                               T("最佳画质（自动选择）", "Best quality (auto select)")])
        self.cmb_fmt.setCurrentIndex(0 if self.cfg.get("link_format", "h264") == "h264" else 1)
        self.cmb_fmt.setFixedWidth(340)
        _qb.addWidget(self.cmb_fmt, 0, Qt.AlignLeft)
        _ql_row = QHBoxLayout()
        _ql_row.setContentsMargins(0, 0, 0, 0)
        _ql_row.setSpacing(8)
        _ql_row.addWidget(QLabel(T("清晰度上限", "Max resolution")))
        self.cmb_quality = QComboBox()
        for _val, _zh, _en in (
            ("best", "自动（最高可用）", "Auto (highest available)"),
            ("2160", "2160p (4K)", "2160p (4K)"),
            ("1440", "1440p (2K)", "1440p (2K)"),
            ("1080", "1080p (Full HD)", "1080p (Full HD)"),
            ("720", "720p (HD)", "720p (HD)"),
            ("480", "480p", "480p"),
            ("360", "360p", "360p"),
            ("audio", "仅音频", "Audio only"),
        ):
            self.cmb_quality.addItem(T(_zh, _en), _val)
        try:
            _qi = max(0, self.cmb_quality.findData(core._fmt_policy.norm_quality(self.cfg.get("video_quality", "best"))))
        except Exception:
            _qi = 0
        self.cmb_quality.setCurrentIndex(_qi)
        self.cmb_quality.setFixedWidth(190)
        _ql_row.addWidget(self.cmb_quality)
        _ql_row.addWidget(QLabel(T("编码", "Codec")))
        self.cmb_codec = QComboBox()
        for _val, _zh, _en in (
            ("auto", "自动", "Auto"),
            ("h264", "H.264 / AVC（兼容最好）", "H.264 / AVC (most compatible)"),
            ("h265", "H.265 / HEVC（更小）", "H.265 / HEVC (smaller)"),
            ("vp9", "VP9", "VP9"),
            ("av1", "AV1", "AV1"),
        ):
            self.cmb_codec.addItem(T(_zh, _en), _val)
        try:
            _ci = max(0, self.cmb_codec.findData(core._fmt_policy.norm_codec(self.cfg.get("video_codec", "auto"))))
        except Exception:
            _ci = 0
        self.cmb_codec.setCurrentIndex(_ci)
        self.cmb_codec.setFixedWidth(280)
        _ql_row.addWidget(self.cmb_codec)
        _ql_row.addStretch(1)
        _qb.addLayout(_ql_row)
        self.edt_custom_format = QLineEdit(str(self.cfg.get("custom_format", "") or ""))
        self.edt_custom_format.setPlaceholderText(T("自定义格式表达式（可选，留空按上面选择；例如 bv*[height<=1080]+ba/b）",
                                                    "Custom format expression (optional; empty uses above; e.g. bv*[height<=1080]+ba/b)"))
        self.edt_custom_format.setMaximumWidth(520)
        self.edt_custom_format.setToolTip(T("高级：直接作为 yt-dlp 的 -f 参数，填写后优先于清晰度/编码选项",
                                             "Advanced: passed directly as yt-dlp -f; overrides resolution/codec when filled"))
        _qb.addWidget(self.edt_custom_format, 0, Qt.AlignLeft)
        _qhint = QLabel(T("清晰度上限只在站点提供多档时生效；“仅音频”适合音乐/播客；没有 ffmpeg 时会退化为单文件直出。",
                          "Max resolution applies when multiple renditions exist; Audio only suits music/podcasts; without ffmpeg it falls back to a single progressive file."))
        _qhint.setObjectName("hint")
        _qhint.setWordWrap(True)
        _qb.addWidget(_qhint)
        g3.addWidget(_quality_box, 2, 1)

        g3.addWidget(QLabel(T("抓取模式", "Capture mode")), 3, 0)
        mode_box = QWidget()
        mb = QVBoxLayout(mode_box)
        mb.setContentsMargins(0, 0, 0, 0)
        mb.setSpacing(2)
        self.cmb_mode = QComboBox()
        self.cmb_mode.addItems([T("普通模式（方便抓取，默认）", "Normal mode (convenient, default)"),
                                T("安全模式（保守少请求，更稳）", "Safe mode (conservative, fewer requests)")])
        self.cmb_mode.setCurrentIndex(1 if core._norm_capture_mode(self.cfg.get("capture_mode", "normal")) == "safe" else 0)
        self.cmb_mode.setFixedWidth(340)
        mb.addWidget(self.cmb_mode, 0, Qt.AlignLeft)
        hint_m = QLabel(T("普通模式：等待更短、重试更多，B站解析失败时可用上游代理兜底；"
                          "安全模式：等更久收齐清晰度、请求更少、退避更慢、B站始终直连。切换后保存设置生效。",
                          "Normal mode: shorter waits, more retries, and upstream proxy fallback for Bilibili parsing failures. "
                          "Safe mode: longer waits to collect quality streams, fewer requests, slower backoff, and Bilibili always connects directly. Save settings to apply."))
        hint_m.setObjectName("hint")
        hint_m.setWordWrap(True)
        mb.addWidget(hint_m)
        g3.addWidget(mode_box, 3, 1)

        g3.addWidget(QLabel(T("网络代理", "Proxy mode")), 4, 0)
        proxy_box = QWidget()
        pxb = QVBoxLayout(proxy_box)
        pxb.setContentsMargins(0, 0, 0, 0)
        pxb.setSpacing(2)
        self.cmb_proxy_mode = QComboBox()
        for _val, _zh, _en in (
            ("smart", "智能分流（默认推荐）：国内直连，海外走上游代理",
             "Smart split (default): domestic direct, overseas via upstream proxy"),
            ("upstream", "全部走上游（全局）：除本机外全部经上游代理",
             "All via upstream (global): every non-local request uses the upstream proxy"),
            ("direct", "仅直连：完全不用上游代理",
             "Direct only: never use an upstream proxy"),
        ):
            self.cmb_proxy_mode.addItem(T(_zh, _en), _val)
        try:
            _pmi = max(0, self.cmb_proxy_mode.findData(core._norm_proxy_mode(self.cfg.get("proxy_mode", "smart"))))
        except Exception:
            _pmi = 0
        self.cmb_proxy_mode.setCurrentIndex(_pmi)
        self.cmb_proxy_mode.setFixedWidth(520)
        pxb.addWidget(self.cmb_proxy_mode, 0, Qt.AlignLeft)
        hint_px = QLabel(T("网页视频与抖音仍先连本软件本机端口，由软件完成嗅探后再按这里选择的模式出站；"
                           "保存设置后若自动保存正在运行，会自动重启服务并立即切换（不会弹出新窗口）。"
                           "「全部走上游」下 B站 CDN 仍保持直连以避免节点风控；本机/局域网地址任何模式都直连。",
                           "Web video and Douyin still connect to this app's local port first; after sniffing, outbound traffic follows the mode selected here. "
                           "Saving while auto-save is running restarts the service and switches immediately without opening new windows. "
                           "In global mode, Bilibili CDNs stay direct to avoid proxy-node risk control; local/LAN addresses are always direct."))
        hint_px.setObjectName("hint")
        hint_px.setWordWrap(True)
        pxb.addWidget(hint_px)
        g3.addWidget(proxy_box, 4, 1)

        g3.addWidget(QLabel(T("直播流录制", "Live recording")), 5, 0)
        live_box = QWidget()
        lb = QVBoxLayout(live_box)
        lb.setContentsMargins(0, 0, 0, 0)
        lb.setSpacing(2)
        self.cmb_live = QComboBox()
        live_choices = [(-1, T("不限时（录到直播结束）", "Unlimited (record until live ends)")),
                        (-2, T("限时录制（可自定义 1–180 分钟）", "Timed recording (custom 1–180 minutes)")),
                        (0, T("不录制直播", "Do not record live streams"))]
        for mins, label in live_choices:
            self.cmb_live.addItem(label, mins)
        try:
            cur_live = int(self.cfg.get("live_record_minutes", -1))
        except Exception:
            cur_live = -1
        live_spin_value = 10
        if cur_live < 0:
            live_sel = -1
        elif cur_live == 0:
            live_sel = 0
        else:
            live_sel = -2
            live_spin_value = max(1, min(180, cur_live))
        self.cmb_live.setCurrentIndex(max(0, self.cmb_live.findData(live_sel)))
        self.cmb_live.setFixedWidth(560)
        lb.addWidget(self.cmb_live, 0, Qt.AlignLeft)

        self.live_limit_row = QWidget()
        lr = QHBoxLayout(self.live_limit_row)
        lr.setContentsMargins(0, 0, 0, 0)
        lr.setSpacing(8)
        self.lbl_live_minutes = QLabel(T("录制时长（1–180 分钟）：", "Duration (1–180 min):"))
        self.spn_live = QSpinBox()
        self.spn_live.setRange(1, 180)
        self.spn_live.setValue(live_spin_value)
        self.spn_live.setSuffix(T(" 分钟", " min"))
        self.spn_live.setFixedWidth(150)
        lr.addWidget(self.lbl_live_minutes)
        lr.addWidget(self.spn_live)
        lr.addStretch(1)
        lb.addWidget(self.live_limit_row, 0, Qt.AlignLeft)
        self.cmb_live.currentIndexChanged.connect(self._sync_live_limit_ui)
        self._sync_live_limit_ui()

        hint_live = QLabel(T("检测到直播流（HLS/DASH/FLV/支持解析的直播页）时，后台线程用 ffmpeg 录制；"
                             "可选择「不限时」一直录到直播结束（断流或约 2 分钟无新数据时自动封装保存），"
                             "也可选择「限时录制」自定义 1–180 分钟上限；"
                             "设为「不录制直播」则跳过直播流。录制不影响其他视频保存，保存设置后生效。",
                             "When a live stream is detected (HLS/DASH/FLV or a supported live page), a background thread records it with ffmpeg. "
                             "Choose \"Unlimited\" to record until the live stream ends (saved automatically after a drop or about 2 minutes without new data), "
                             "or choose \"Timed recording\" and set any limit from 1 to 180 minutes. "
                             "Choose \"Do not record live streams\" to skip them. Other saves continue normally; save settings to apply."))
        hint_live.setObjectName("hint")
        hint_live.setWordWrap(True)
        lb.addWidget(hint_live)
        g3.addWidget(live_box, 5, 1)

        self.chk_replace_old = QCheckBox(T("清晰度升级时自动替换旧视频", "Replace old video automatically when quality is upgraded"))
        self.chk_watchdog = QCheckBox(T("启用自动恢复（推荐）", "Enable auto-recovery (recommended)"))
        self.chk_clip = QCheckBox(T("识别剪贴板中的抖音链接并自动下载", "Detect Douyin links in the clipboard and download automatically"))
        self.chk_restore = QCheckBox(T("退出软件时停止自动保存并恢复普通联网", "Stop auto-save and restore normal networking when exiting"))
        self.chk_close_douyin = QCheckBox(T("关闭软件时自动关闭抖音", "Close Douyin automatically when the app exits"))
        self.chk_replace_old.setChecked(bool(self.cfg.get("replace_old_on_upgrade", True)))
        self.chk_watchdog.setChecked(bool(self.cfg.get("use_watchdog", True)))
        self.chk_clip.setChecked(bool(self.cfg.get("clipboard_watch", True)))
        self.chk_restore.setChecked(bool(self.cfg.get("restore_on_exit", True)))
        self.chk_close_douyin.setChecked(bool(self.cfg.get("close_douyin_on_exit", True)))
        opts = [
            (self.chk_replace_old, T("开启（推荐）：同一网页视频切到更高清晰度后，用高清新版替换旧低清文件，目录只留一份；"
                                     "关闭：保留旧视频（文件名带「_旧版」），高清新版另存一份。切换后保存设置生效，只影响之后的升级。",
                                     "On (recommended): when the same web video switches to a higher quality, replace the old lower-quality file so only one copy remains. "
                                     "Off: keep the old video (the old copy is kept separately under a backup name) and save the HD copy separately. Save settings to apply; affects later upgrades only.")),
            (self.chk_watchdog, T("保存服务万一意外退出时，自动把抖音和浏览器恢复为普通联网，避免打不开网。",
                                  "If the save service exits unexpectedly, automatically restore Douyin and browsers to normal networking so the internet keeps working.")),
            (self.chk_clip, T("复制一条抖音分享链接后，自动切到「链接下载」并开始下载；不想自动下载可关闭。",
                              "After copying a Douyin share link, switch to Link download and start downloading; turn this off if you prefer manual downloads.")),
            (self.chk_restore, T("推荐开启：关掉本软件即干净停止；不勾选则关闭界面后，自动保存仍在后台继续。",
                                 "Recommended: stopping cleanly when the app closes. If unchecked, auto-save continues in the background after the window closes.")),
            (self.chk_close_douyin, T("推荐开启：退出本软件时直接把抖音关掉，而不是以普通模式重新打开；不勾选则退出时把已接管的抖音恢复为普通联网。",
                                     "Recommended: close Douyin entirely when the app exits instead of reopening it in normal mode. If off, a captured Douyin is restored to normal networking instead.")),
        ]
        r = 6
        for chk, desc in opts:
            box = QWidget()
            vb = QVBoxLayout(box)
            vb.setContentsMargins(0, 1, 0, 1)
            vb.setSpacing(0)
            vb.addWidget(chk, 0, Qt.AlignLeft)
            dl = QLabel(desc)
            dl.setObjectName("hint")
            dl.setWordWrap(True)
            dl.setMinimumHeight(16)
            dl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
            vb.addWidget(dl)
            g3.addWidget(box, r, 0, 1, 2)
            r += 1
        hl.addWidget(card3)

        # ---- 卡片四：功能开关（默认全部开启，可逐项关闭；保存后热生效，不动正在进行的任务）
        card4 = QFrame()
        card4.setObjectName("card")
        g4 = QGridLayout(card4)
        g4.setContentsMargins(22, 12, 22, 12)
        g4.setHorizontalSpacing(10)
        g4.setVerticalSpacing(6)
        g4.setColumnStretch(0, 0)
        g4.setColumnStretch(1, 1)
        t4 = QLabel(T("功能开关（默认全部开启，可按需逐项关闭）", "Feature switches (all on by default; turn off any you don't need)"))
        t4.setObjectName("secTitle")
        g4.addWidget(t4, 0, 0, 1, 2)
        hint4 = QLabel(T("保存设置后立即写入开关文件：正在下载/录制的任务保持原设置不变，之后新建的任务按新开关执行，无需重启软件。",
                         "Saving writes the switch file right away: tasks already downloading or recording keep their settings, and new tasks use the new switches. No restart needed."))
        hint4.setObjectName("hint")
        hint4.setWordWrap(True)
        g4.addWidget(hint4, 1, 0, 1, 2)
        self._flag_checks = {}
        _cur_flags = core.feature_flags_from_cfg(self.cfg)
        _flag_rows = [
            ("advanced_features",
             T("高级功能总开关（v5.1.0）", "Advanced features master switch (v5.1.0)"),
             T("总控下方「高级抓取选项」和推荐下载参数：关闭后界面停用并统一按推荐默认值执行（站点名单、命名模板、音轨/字幕、时间段、直播分段/开播监控、合集、广告关键词、TLS 透传、HLS 手动密钥、深度嗅探白名单、手动入队模式、资源过滤规则均不生效），已保存的配置会保留，重新开启立即恢复。",
               "Master switch for Advanced capture options and the recommended download parameters below. When off, those controls are disabled and the app runs with the recommended defaults (site filter, filename template, audio/subtitles, sections, live segment/monitor, playlist, ad keywords, TLS passthrough, HLS custom key, deep-sniff hosts, manual queue mode and resource-filter rules are inactive); saved values are kept and restore when switched back on.")),
            ("concurrent_fragments",
             T("分片并发下载（普通模式 6 路）", "Parallel fragment download (6 streams in Normal mode)"),
             T("HLS/DASH 分片默认最多 6 路并行（推荐值，可在高级抓取选项调整，参考猫抓 6 路），速度更快；关闭后统一单路顺序下载。安全模式始终单路。",
               "Download up to 6 HLS/DASH fragments in parallel by default (recommended; tunable in Advanced options, inspired by cat-catch's 6 streams) for speed; turn off for a single sequential stream. Safe mode is always single-stream.")),
            ("parallel_range",
             T("直链大文件多连接分片下载（普通模式）", "Multi-connection range download for large direct files (Normal mode)"),
             T("≥8MB 且服务器支持 Range 的直链视频按推荐参数默认分 3 段并行下载（可在高级抓取选项调整 2–8 连接）；仅普通模式生效，安全模式不启用。",
               "Direct videos ≥8MB on Range-capable servers download in 3 parallel parts by default (2–8 connections tunable in Advanced options). Normal mode only; never used in Safe mode.")),
            ("live_alternates",
             T("直播首选流失败时自动降档重试", "Retry lower-quality stream when the live stream fails"),
             T("直播首选清晰度/协议录制失败时，依次尝试解析器给出的其它清晰度（最多 3 个备选；安全模式最多 1 个）。",
               "When the preferred live stream fails to record, try the other qualities reported by the extractor (up to 3 backups; 1 in Safe mode).")),
            ("metadata_sidecar",
             T("同时保存视频元数据与封面（普通模式）", "Also save video metadata and thumbnail (Normal mode)"),
             T("yt-dlp 下载时额外保存 .info.json 元数据与封面图；安全模式不保存。",
               "yt-dlp also writes the .info.json metadata and thumbnail file; not in Safe mode.")),
            ("safe_limit_rate",
             T("安全模式下载限速 1MB/s", "Safe mode speed limit: 1MB/s"),
             T("安全模式下 yt-dlp 加 --limit-rate 1M、直链按 1MB/s 节流，流量更平滑，降低被站点风控的概率。",
               "In Safe mode yt-dlp uses --limit-rate 1M and direct downloads are throttled to 1MB/s for smoother traffic and lower risk of site anti-bot triggers.")),
            ("safe_task_delay",
             T("安全模式任务间隔延迟 1.5 秒", "Safe mode delay between tasks: 1.5s"),
             T("安全模式每个任务完成后稍等再处理下一个，降低短时间连续请求的密度。",
               "In Safe mode wait briefly after each task before the next one to reduce the request burst rate.")),
            ("safe_header_sanitize",
             T("安全模式请求头消毒", "Safe mode request-header sanitizing"),
             T("只保留必要请求头并清除控制字符；若站点因此拒绝（400/403/416），自动换回原始请求头重试一次。",
               "Keep only the required headers and strip control characters; if the site rejects them (400/403/416), fall back to the original headers once.")),
            ("safe_log_redaction",
             T("安全模式日志脱敏", "Safe mode log redaction"),
             T("诊断日志里的链接只保留域名与路径（省略查询参数），并抹掉 Cookie / auth_key / signature 等敏感值。",
               "Links in diagnostics keep only scheme/host/path (query dropped) and cookie / auth_key / signature values are masked.")),
            ("safe_cookie_ephemeral",
             T("安全模式任务结束即删临时 Cookie", "Safe mode: delete temporary cookies after each task"),
             T("每个任务结束后立即删除导出的临时 cookies.txt，不把登录凭据留在磁盘上。",
               "Delete the exported temporary cookies.txt right after each task so credentials are not left on disk.")),
            ("safe_live_conservative",
             T("安全模式直播降档更保守", "Safe mode: stricter live-stream fallback"),
             T("安全模式直播录制失败时最多只降档尝试 1 个备选流。",
               "In Safe mode try at most 1 backup stream when live recording fails.")),
            ("safe_no_upgrade",
             T("安全模式不因切清晰度重复下载", "Safe mode: no re-download when switching quality"),
             T("安全模式下在浏览器把同一视频切到更高清晰度时，不再额外下载/替换已保存版本（减少重复请求）。",
               "In Safe mode switching the same video to a higher quality in the browser no longer re-downloads/replaces the saved copy.")),
            ("hls_ad_filter",
             T("HLS 广告分片过滤", "HLS ad-segment filter"),
             T("下载 HLS(m3u8) 视频前先剔除广告分片（#EXT-X-CUE-OUT…IN 广告段与广告 URL 关键词），过滤后下载失败会自动回退原始地址。",
               "Strip ad segments from HLS (m3u8) playlists before downloading (CUE-OUT…IN ad breaks and ad-URL keywords); falls back to the original URL if the filtered playlist fails.")),
            ("hls_strict_fragments",
             T("HLS 缺片严格报错", "Fail on missing HLS fragments"),
             T("VOD HLS 下载缺片时直接报错并回退/修复，不再静默跳过缺失分片生成残缺视频（直播流不受影响）。",
               "Fail instead of silently skipping missing fragments when downloading VOD HLS, so partial videos are not reported as success (live streams unaffected).")),
            ("hls_manual_repair",
             T("HLS 手动密钥修复与重封装", "HLS manual key repair and remux"),
             T("直链 HLS 主通道失败时启用内置修复器：支持手动密钥/IV、EXT-X-MAP、分片重连、AES-128 解密与 ffmpeg 重封装（不处理 DRM）。",
               "When the main path fails on direct HLS, use the built-in repairer: manual key/IV, EXT-X-MAP, segment retries, AES-128 decryption and ffmpeg remux (no DRM).")),
            ("dash_manual_repair",
             T("DASH(MPD) 修复与清晰度选择（v5.0.0）", "DASH (MPD) repair and quality selection (v5.0.0)"),
             T("直链 DASH(MPD) 主通道失败时启用内置修复器：解析 BaseURL/SegmentTemplate/SegmentTimeline/SegmentList，按清晰度上限与编码偏好选择音视频流并调用 ffmpeg 封装；识别到 ContentProtection(DRM) 或直播清单时明确拒绝/提示。",
               "When the main path fails on direct DASH (MPD), use the built-in repairer: parse BaseURL/SegmentTemplate/SegmentTimeline/SegmentList, pick video/audio by resolution cap and codec preference, then remux with ffmpeg; ContentProtection (DRM) and dynamic live manifests are explicitly rejected/hinted.")),
            ("alt_media_adapters",
             T("公众号/音乐页/图片图集适配（v5.0.0）", "WeChat article / music page / image gallery adapters (v5.0.0)"),
             T("常规下载失败后兜底解析微信公众号文章、普通音乐页和图片图集（公开 HTML/JSON-LD 里的真实媒体地址）；视频号页面接口加密需登录，仅做明确提示并依赖浏览器播放时的网络层/深度嗅探捕获。",
               "Fallback after a regular download fails: parse public media URLs in WeChat Official Account articles, music pages and image galleries. WeChat Channels pages are encrypted/login-gated, so they show a clear hint and rely on network/deep sniff while playing in the browser.")),
            ("selective_mitm",
             T("选择性 TLS 解密（敏感域名走直连隧道）", "Selective TLS decryption (sensitive hosts bypass MITM)"),
             T("内置透传证书固定/系统更新类域名，避免个别站点或软件因证书校验失败断网；可在高级选项追加透传域名，!host 可强制解密。",
               "Built-in passthrough for certificate-pinned/system-update hosts prevents breakage from certificate checks; add more hosts in Advanced options, !host forces decryption.")),
            ("media_body_sniff",
             T("无后缀/文本/JSON 媒体正文嗅探", "Sniff media in extensionless/text/JSON responses"),
             T("对无后缀、text/plain、application/json、octet-stream 响应做有限正文嗅探：识别 #EXTM3U、<MPD、MP4/WebM/FLV 魔数以及 JSON 里的媒体直链，不再只看后缀和 Content-Type（TS 分片不按视频嗅探，避免误抓）。",
               "Limited body sniffing for extensionless, text/plain, JSON and octet-stream responses: detects #EXTM3U, <MPD, MP4/WebM/FLV magic and media URLs inside JSON instead of trusting URL suffix/Content-Type only (TS segments are not treated as videos).")),
            ("live_segment_recover",
             T("直播分段失败自动刷新与退避重试", "Refresh live source and retry after segment failures"),
             T("直播录制中遇到签名过期、偶发 403/404/超时或断流时，自动刷新直播源并退避重试（保留已录分段）；限时录制也启用空闲看门狗，避免卡死。",
               "On expired signatures, transient 403/404/timeouts or stream drops, refresh the live source and retry with backoff while keeping recorded parts; idle watchdog also applies to timed recordings.")),
            ("native_site_adapters",
             T("站点专用提取器（v4.4.1）", "Per-site extractors (v4.4.1)"),
             T("共 160 个注册站点（海外 91 个）：B站/腾讯视频/AcFun/微博/小红书/西瓜/YouTube/TikTok 等综合视频站由 yt-dlp 上游完整提取器优先（多清晰度 DASH、字幕、分P/合集、站点签名），失败后自动走移植自 lux / Douyin_TikTok_Download_API / DouyinLiveRecorder 的原生兜底（全部剩余视频提取器与直播平台、JS 签名纯 Python 重写）；Threads/OK.ru/Kwai/Triller、抖音/快手/好看及纯直播站由原生方案直接接管；未命中或下载失败自动回退通用解析。",
               "158 available sites (plus 2 shut-down sites greyed out; 91 overseas): Bilibili/Tencent/AcFun/Weibo/Xiaohongshu/Xigua/YouTube/TikTok and more keep yt-dlp's full upstream extractors first (multi-quality DASH, subtitles, parts/playlists, site signatures), then automatically fall back to native parsers ported from lux / Douyin_TikTok_Download_API / DouyinLiveRecorder (all remaining video extractors and live platforms, JS signatures rewritten in pure Python). Threads/OK.ru/Kwai/Triller, Douyin/Kuaishou/Haokan and live-only sites are native-first; misses and failures fall back to generic extraction.")),
            ("capture_history",
             T("识别记录与直播回看（v4.7.0）", "Capture records and live replay (v4.7.0)"),
             T("把每次成功、失败或跳过的识别保存为本地记录（仅列表档案，不含视频内容）；在「识别记录」页可按站点/类型/状态/时间过滤，预览缩略图，直播按分段回看。关闭后不再写入新记录，已有视频文件不受影响。",
               "Keep a local list of every saved, failed or skipped capture (history only, no video content). The Records tab filters by site/kind/status/time, previews thumbnails and replays live streams by segment. When off, no new records are written; existing video files are untouched.")),
            ("desktop_notifications",
             T("系统桌面通知（v4.7.0）", "Desktop notifications (v4.7.0)"),
             T("保存完成、直播开播/录制结束、下载失败、大文件跳过等事件通过系统托盘弹出桌面通知；关闭后只在软件内显示记录与日志。",
               "Show system-tray notifications for saved videos, live start/finish, failures and large-file skips; when off, events appear only in the app's records and log.")),
            ("page_deep_sniff",
             T("页面级深度嗅探（MSE/MediaRecorder/JS 线索，v4.7.0）", "Page-level deep sniff (MSE/MediaRecorder/JS hints, v4.7.0)"),
             T("对白名单视频站点的 HTML 页面注入轻量只读脚本：采集 video/src、资源时序、fetch/XHR 媒体链接，诊断 MSE / MediaRecorder / WebRTC 线索并通过已有抓取通道保存；仅对高级选项中列出的域名生效，不改写站点请求，不录制 WebRTC 画面。",
               "Inject a lightweight read-only script into allowlisted video-site HTML pages to collect video/src, resource timing and fetch/XHR media links, diagnose MSE / MediaRecorder / WebRTC hints and save via the existing capture pipeline. Applies only to hosts listed in Advanced options, never rewrites site requests and does not record WebRTC video.")),
            ("deep_sniff_auto",
             T("自动深度嗅探（未在白名单但含视频线索的页面，v5.0.0）", "Auto deep sniff (pages with video hints outside allowlist, v5.0.0)"),
             T("未列入白名单的 HTML 页面若明显包含 <video>/<source>/.m3u8/.mpd/MediaSource 等线索，也自动注入同一份只读深度嗅探脚本；仍受「页面级深度嗅探」与「高级功能总开关」控制，不修改页面请求、不记录键盘/密码。",
               "HTML pages outside the allowlist that clearly contain <video>/<source>/.m3u8/.mpd/MediaSource hints also get the same read-only deep-sniff script. Still gated by Page-level deep sniff and the Advanced master switch; never alters page requests or records keystrokes/passwords.")),
            ("task_center",
             T("任务中心与逐任务控制（v4.8.0）", "Task center and per-task control (v4.8.0)"),
             T("统一记录浏览器自动保存、深度嗅探和链接下载任务，提供进度、取消、重试、等待中任务暂挂/继续与历史清理。关闭后不再写入新任务记录，已保存的视频文件不受影响。",
               "Track browser auto-save, deep-sniff and link-download tasks in one place with progress, cancel, retry, pause/resume for waiting tasks and history cleanup. When off, no new task records are written; saved files are unaffected.")),
            ("resource_filter",
             T("资源过滤规则（v4.8.0）", "Resource filter rules (v4.8.0)"),
             T("对新嗅探到的候选资源按后缀、MIME、大小和 URL 正则进行筛选（高级抓取选项里配置）；只影响之后的新候选，不追溯已在队列/下载中的任务，也不影响手动粘贴的链接下载。",
               "Filter newly sniffed media candidates by extension, MIME, size and URL regex (configured in Advanced options). Applies only to new candidates, never to queued/running tasks or manually pasted link downloads.")),
            ("deep_sniff_cache",
             T("深度嗅探内容缓存与临时授权（v4.8.0）", "Deep-sniff content cache and one-off authorization (v4.8.0)"),
             T("缓存页面深度嗅探发现的 m3u8 正文（供 HLS 修复器直接使用并收集疑似 key 线索），并允许在「网页视频」页对任意输入页面做 30 分钟一次性只读深度嗅探；不处理 DRM。",
               "Cache m3u8 playlist bodies found by page deep sniff (used by the HLS repairer and to collect key hints) and allow a 30-minute one-off read-only deep sniff for any page URL entered under Web video; no DRM handling.")),
            ("record_management",
             T("识别记录批量管理与失败重试（v4.8.0）", "Record multi-select management and retry (v4.8.0)"),
             T("在「识别记录」页支持多选记录、一键重试失败记录、批量复制链接与移除所选记录（只改记录列表，不删除视频文件）。",
               "In Records, multi-select entries to retry failed captures, copy links and remove selected records (history list only; video files are never deleted).")),
        ]
        _rr = 2
        for _fk, _flabel, _fdesc in _flag_rows:
            _chk = QCheckBox(_flabel)
            _chk.setChecked(bool(_cur_flags.get(_fk, True)))
            _box = QWidget()
            _vb = QVBoxLayout(_box)
            _vb.setContentsMargins(0, 1, 0, 1)
            _vb.setSpacing(0)
            _vb.addWidget(_chk, 0, Qt.AlignLeft)
            _dl = QLabel(_fdesc)
            _dl.setObjectName("hint")
            _dl.setWordWrap(True)
            _dl.setMinimumHeight(16)
            _dl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
            _vb.addWidget(_dl)
            g4.addWidget(_box, _rr, 0, 1, 2)
            self._flag_checks[_fk] = _chk
            _rr += 1
        if "advanced_features" in self._flag_checks:
            self._flag_checks["advanced_features"].stateChanged.connect(lambda *_: self._sync_advanced_panel())
        hl.addWidget(card4)

        # ---- 卡片五：高级抓取选项（v4.0.0）
        card5 = QFrame()
        self.card5 = card5
        card5.setObjectName("card")
        g5 = QGridLayout(card5)
        g5.setContentsMargins(22, 12, 22, 12)
        g5.setHorizontalSpacing(10)
        g5.setVerticalSpacing(6)
        g5.setColumnStretch(0, 0)
        g5.setColumnStretch(1, 1)
        t5 = QLabel(T("高级抓取选项（保存设置后生效，默认值即可正常使用）", "Advanced capture options (apply after saving; defaults work out of the box)"))
        t5.setObjectName("secTitle")
        self.lbl_adv_title = t5
        g5.addWidget(t5, 0, 0, 1, 2)

        def _adv_hint(text):
            _h = QLabel(text)
            _h.setObjectName("hint")
            _h.setWordWrap(True)
            return _h

        # 站点黑白名单
        g5.addWidget(QLabel(T("站点黑白名单", "Site allow/deny list")), 1, 0, Qt.AlignTop)
        row_sf = QVBoxLayout()
        row_sf.setSpacing(4)
        _sf_row = QHBoxLayout()
        _sf_row.setSpacing(8)
        self.cmb_site_filter = QComboBox()
        self.cmb_site_filter.addItem(T("不限制（保存所有站点）", "No filter (capture all sites)"), "off")
        self.cmb_site_filter.addItem(T("黑名单：跳过名单里的站点", "Blacklist: skip these sites"), "blacklist")
        self.cmb_site_filter.addItem(T("白名单：只保存名单里的站点", "Whitelist: only these sites"), "whitelist")
        self.cmb_site_filter.setFixedWidth(300)
        _cur_sfm = core._norm_site_filter_mode(self.cfg.get("site_filter_mode", "off"))
        self.cmb_site_filter.setCurrentIndex(max(0, self.cmb_site_filter.findData(_cur_sfm)))
        _sf_row.addWidget(self.cmb_site_filter)
        self.edt_site_list = QLineEdit(", ".join(core.normalize_site_list(self.cfg.get("site_filter_list"))))
        self.edt_site_list.setPlaceholderText(T("例如：youtube.com, bilibili.com", "e.g. youtube.com, bilibili.com"))
        _sf_row.addWidget(self.edt_site_list, 1)
        row_sf.addLayout(_sf_row)
        row_sf.addWidget(_adv_hint(T("填域名（含子域名，如 youtube.com）或站点名（如 哔哩哔哩 / Twitch），多个用逗号分隔。自动保存和链接下载都遵守此名单。",
                                     "Use domains (subdomains included, e.g. youtube.com) or site names (e.g. Twitch), separated by commas. Applies to auto-save and link downloads.")))
        g5.addLayout(row_sf, 1, 1)

        # 命名模板
        g5.addWidget(QLabel(T("文件命名模板", "Filename template")), 2, 0, Qt.AlignTop)
        _nt_row = QVBoxLayout()
        _nt_row.setSpacing(4)
        self.edt_filename_template = QLineEdit(str(self.cfg.get("filename_template", "") or ""))
        self.edt_filename_template.setPlaceholderText(T("留空 = 默认：标题_ID（例如：{title}_{id}）", "Empty = default: title_ID (e.g. {title}_{id})"))
        _nt_row.addWidget(self.edt_filename_template)
        _nt_row.addWidget(_adv_hint(T("可用占位符：{title} 标题、{id} 视频/任务 ID、{site} 站点、{uploader} 作者、{date} 日期（直播与直链用当天日期）。",
                                      "Placeholders: {title}, {id} (video/task ID), {site}, {uploader}, {date} (today's date for live/direct downloads).")))
        g5.addLayout(_nt_row, 2, 1)

        # 音轨语言
        g5.addWidget(QLabel(T("首选音轨语言", "Preferred audio language")), 3, 0, Qt.AlignTop)
        self.edt_audio_langs = QLineEdit(str(self.cfg.get("audio_langs", "") or ""))
        self.edt_audio_langs.setPlaceholderText(T("留空 = 站点默认；例如：zh,en", "Empty = site default; e.g. zh,en"))
        self.edt_audio_langs.setMaximumWidth(320)
        g5.addWidget(self.edt_audio_langs, 3, 1, Qt.AlignLeft)

        # 字幕
        g5.addWidget(QLabel(T("字幕语言 / 方式", "Subtitles")), 4, 0, Qt.AlignTop)
        _sub_row = QHBoxLayout()
        _sub_row.setSpacing(8)
        self.edt_subtitle_langs = QLineEdit(str(self.cfg.get("subtitle_langs", "") or ""))
        self.edt_subtitle_langs.setPlaceholderText(T("留空 = 不下载字幕；例如：zh,en", "Empty = no subtitles; e.g. zh,en"))
        self.edt_subtitle_langs.setMaximumWidth(320)
        _sub_row.addWidget(self.edt_subtitle_langs)
        self.cmb_subtitle_mode = QComboBox()
        self.cmb_subtitle_mode.addItem(T("字幕另存为文件（.srt/.vtt）", "Save subtitles as files (.srt/.vtt)"), "sidecar")
        self.cmb_subtitle_mode.addItem(T("内嵌进视频（需要 ffmpeg）", "Embed into video (needs ffmpeg)"), "embed")
        self.cmb_subtitle_mode.setCurrentIndex(0 if core._norm_subtitle_mode(self.cfg.get("subtitle_mode", "sidecar")) == "sidecar" else 1)
        _sub_row.addWidget(self.cmb_subtitle_mode)
        _sub_row.addStretch(1)
        g5.addLayout(_sub_row, 4, 1)

        # 时间段下载
        g5.addWidget(QLabel(T("只下载指定时间段", "Download time ranges only")), 5, 0, Qt.AlignTop)
        _sec_col = QVBoxLayout()
        _sec_col.setSpacing(4)
        self.edt_download_sections = QLineEdit(str(self.cfg.get("download_sections", "") or ""))
        self.edt_download_sections.setPlaceholderText(T("留空 = 下载完整视频；例如：00:01:00-00:05:00 或 10:15-inf", "Empty = full video; e.g. 00:01:00-00:05:00 or 10:15-inf"))
        self.edt_download_sections.setMaximumWidth(420)
        _sec_col.addWidget(self.edt_download_sections)
        _sec_col.addWidget(_adv_hint(T("只对 yt-dlp 下载的视频生效（链接下载需填 YouTube/B站等页面地址；自动保存的页面任务同样生效），需要 ffmpeg；多段用逗号分隔。",
                                       "Applies to videos downloaded via yt-dlp (needs ffmpeg); separate multiple ranges with commas.")))
        g5.addLayout(_sec_col, 5, 1)

        # 直播选项
        g5.addWidget(QLabel(T("直播选项", "Live options")), 6, 0, Qt.AlignTop)
        _live_col = QVBoxLayout()
        _live_col.setSpacing(4)
        self.chk_live_from_start = QCheckBox(T("直播从头下载（--live-from-start，仅 yt-dlp 支持的站点/链接下载）",
                                               "Download live streams from the start (--live-from-start, yt-dlp supported sites / link download)"))
        self.chk_live_from_start.setChecked(bool(self.cfg.get("live_from_start", False)))
        _live_col.addWidget(self.chk_live_from_start)
        _seg_row = QHBoxLayout()
        _seg_row.setSpacing(8)
        _seg_row.addWidget(QLabel(T("直播分段录制：每", "Live segment recording: every")))
        self.spn_live_segment = QSpinBox()
        self.spn_live_segment.setRange(0, 720)
        self.spn_live_segment.setSpecialValueText(T("不分段", "Off"))
        try:
            self.spn_live_segment.setValue(max(0, min(720, int(self.cfg.get("live_segment_minutes", 0)))))
        except Exception:
            self.spn_live_segment.setValue(0)
        self.spn_live_segment.setSuffix(T(" 分钟", " min"))
        self.spn_live_segment.setFixedWidth(160)
        _seg_row.addWidget(self.spn_live_segment)
        _seg_row.addWidget(QLabel(T("保存成一段（0 = 不分段，整场一个文件）", "save as one part (0 = single file)")))
        _seg_row.addStretch(1)
        _live_col.addLayout(_seg_row)
        _live_col.addWidget(_adv_hint(T("分段录制：每录满设定的分钟数就自动封装保存一段（文件名带 _part01、_part02…），接着录下一段，直到直播结束或达到上面的录制时长上限。",
                                         "Segmented recording saves a part every N minutes (_part01, _part02, …) and keeps recording until the stream ends or the duration limit above is reached.")))
        g5.addLayout(_live_col, 6, 1)

        # 开播监控
        g5.addWidget(QLabel(T("开播监控", "Live monitor")), 7, 0, Qt.AlignTop)
        _mw_col = QVBoxLayout()
        _mw_col.setSpacing(4)
        _mw_row = QHBoxLayout()
        _mw_row.setSpacing(8)
        self.edt_live_watch_url = QLineEdit()
        self.edt_live_watch_url.setPlaceholderText(T("粘贴直播间/直播页地址，例如 https://live.bilibili.com/12345",
                                                      "Paste a live room / live page URL, e.g. https://live.bilibili.com/12345"))
        _mw_row.addWidget(self.edt_live_watch_url, 1)
        _mw_row.addWidget(self._btn(T("加入监控", "Add"), self.add_live_watch_now, kind="outline"))
        _mw_row.addWidget(self._btn(T("移除所选", "Remove selected"), self.remove_live_watch_selected, kind="outline"))
        _mw_col.addLayout(_mw_row)
        self.lst_live_watch = QListWidget()
        self.lst_live_watch.setMaximumHeight(90)
        _mw_col.addWidget(self.lst_live_watch)
        _mw_col.addWidget(_adv_hint(T("开启自动保存后，每隔约 1 分钟检查一次名单里的直播间；检测到正在直播就自动录制（与播放器检测到的直播共用「录制时长」与分段设置），直播结束后自动冷却，再次开播会重新录制。",
                                       "While auto-save is on, checks the listed rooms about once a minute and records automatically when a stream is live (uses the live duration & segment settings above); re-arms after the stream ends.")))
        g5.addLayout(_mw_col, 7, 1)

        # 合集批量下载
        g5.addWidget(QLabel(T("合集批量下载（链接下载）", "Playlist download (link download)")), 8, 0, Qt.AlignTop)
        _pl_col = QVBoxLayout()
        _pl_col.setSpacing(4)
        self.chk_link_playlist = QCheckBox(T("链接指向合集/播放列表时，整页批量下载", "Download the whole playlist when the link points to one"))
        self.chk_link_playlist.setChecked(bool(self.cfg.get("link_playlist", False)))
        _pl_col.addWidget(self.chk_link_playlist)
        _pl_row = QHBoxLayout()
        _pl_row.setSpacing(8)
        _pl_row.addWidget(QLabel(T("只下第几项（留空 = 全部）：", "Items to download (empty = all):")))
        self.edt_link_playlist_items = QLineEdit(str(self.cfg.get("link_playlist_items", "") or ""))
        self.edt_link_playlist_items.setPlaceholderText("1-10 / 1,3,5-8")
        self.edt_link_playlist_items.setMaximumWidth(220)
        _pl_row.addWidget(self.edt_link_playlist_items)
        _pl_row.addStretch(1)
        _pl_col.addLayout(_pl_row)
        g5.addLayout(_pl_col, 8, 1)

        # 广告分片关键词
        g5.addWidget(QLabel(T("HLS 广告分片追加关键词", "Extra HLS ad keywords")), 9, 0, Qt.AlignTop)
        _ad_col = QVBoxLayout()
        _ad_col.setSpacing(4)
        self.edt_ad_keywords = QLineEdit(str(self.cfg.get("ad_filter_keywords", "") or ""))
        self.edt_ad_keywords.setPlaceholderText(T("留空 = 仅用内置关键词（/ad/、/ads/、preroll、doubleclick 等）；多个用逗号分隔",
                                                   "Empty = built-in keywords only (/ad/, /ads/, preroll, doubleclick …); comma separated"))
        _ad_col.addWidget(self.edt_ad_keywords)
        _ad_col.addWidget(_adv_hint(T("URL 命中关键词的 HLS 分片会被当作广告剔除（受「功能开关 → HLS 广告分片过滤」总开关控制）。",
                                       "HLS segments whose URL matches these keywords are treated as ads and removed (controlled by the HLS ad-segment filter switch).")))
        g5.addLayout(_ad_col, 9, 1)

        # 选择性 TLS 透传规则（v4.6.0）
        g5.addWidget(QLabel(T("TLS 透传域名（不抓流）", "TLS passthrough hosts (not captured)")), 10, 0, Qt.AlignTop)
        _tls_col = QVBoxLayout()
        _tls_col.setSpacing(4)
        self.edt_tls_passthrough = QLineEdit(str(self.cfg.get("tls_passthrough", "") or ""))
        self.edt_tls_passthrough.setPlaceholderText(T("例如：bank.example.com, *.paypal.com；!youtube.com 表示强制解密",
                                                      "e.g. bank.example.com, *.paypal.com; !youtube.com forces decryption"))
        _tls_col.addWidget(self.edt_tls_passthrough)
        _tls_col.addWidget(_adv_hint(T("内置默认已透传相关域名（如 accounts.google.com、*.apple.com、*.microsoft.com 等）。这里填写的规则在内置规则之后追加；*.domain 含子域名，!host 强制解密；保存后下一次 TLS 握手即生效（无需重启自动保存）。",
                                       "Built-in defaults already bypass hosts such as accounts.google.com, *.apple.com and *.microsoft.com. Rules here are appended after defaults; *.domain includes subdomains, !host forces decryption; takes effect on the next TLS handshake after saving (no auto-save restart needed).")))
        g5.addLayout(_tls_col, 10, 1)

        # HLS 手动修复密钥与 IV（v4.6.0）
        g5.addWidget(QLabel(T("HLS 手动修复密钥 / IV", "HLS repair key / IV")), 11, 0, Qt.AlignTop)
        _hls_col = QVBoxLayout()
        _hls_col.setSpacing(4)
        _hls_row = QHBoxLayout()
        _hls_row.setSpacing(8)
        self.edt_hls_key = QLineEdit(str(self.cfg.get("hls_custom_key", "") or ""))
        self.edt_hls_key.setPlaceholderText(T("密钥：32 位 Hex / Base64 / 16 字节文本（留空=用清单里的密钥地址）",
                                              "Key: 32-char hex / Base64 / 16-byte text (empty = use key URI in playlist)"))
        self.edt_hls_key.setEchoMode(QLineEdit.Password)
        _hls_row.addWidget(self.edt_hls_key, 3)
        self.edt_hls_iv = QLineEdit(str(self.cfg.get("hls_custom_iv", "") or ""))
        self.edt_hls_iv.setPlaceholderText(T("IV（可选）：32 位 Hex / Base64 / 16 字节文本", "IV (optional): 32-char hex / Base64 / 16-byte text"))
        _hls_row.addWidget(self.edt_hls_iv, 2)
        _hls_col.addLayout(_hls_row)
        _hls_col.addWidget(_adv_hint(T("当直链 m3u8 主通道下载失败且启用「HLS 手动密钥修复」时，内置修复器会用这里的密钥/IV 解密 AES-128 分片并重封装（不处理 DRM/SAMPLE-AES）。留空时自动读取清单内密钥地址。",
                                       "When direct m3u8 download fails and the HLS manual repair switch is on, the built-in repairer decrypts AES-128 segments with this key/IV and remuxes (no DRM/SAMPLE-AES). Empty = use the key URI inside the playlist.")))
        g5.addLayout(_hls_col, 11, 1)

        # 页面级深度嗅探白名单（v4.7.0）
        g5.addWidget(QLabel(T("页面深度嗅探域名（仅这些站点注入只读脚本）", "Page deep-sniff hosts (read-only script injected only here)")), 12, 0, Qt.AlignTop)
        _ds_col = QVBoxLayout()
        _ds_col.setSpacing(4)
        self.edt_deep_sniff = QLineEdit(str(self.cfg.get("deep_sniff_hosts", "") or ""))
        self.edt_deep_sniff.setPlaceholderText(T("留空 = 内置 POC 站点（如 ixigua.com, iqiyi.com, v.qq.com…）；!host 可临时排除",
                                                 "Empty = built-in POC sites (e.g. ixigua.com, iqiyi.com, v.qq.com…); !host excludes one"))
        _ds_col.addWidget(self.edt_deep_sniff)
        _ds_col.addWidget(_adv_hint(T("内置 POC 站点包括西瓜、爱奇艺、腾讯视频、优酷、芒果TV、央视频、France24、腾讯新闻、小红书、微博。这里追加的域名使用 *.domain 匹配子域名，!host 排除内置站点；保存后下一次页面加载即生效（受「页面级深度嗅探」总开关控制）。",
                                       "Built-in POC hosts include ixigua, iQiyi, Tencent Video, Youku, Mango TV, Yangshipin, France24, Tencent News, Xiaohongshu and Weibo. Added hosts use *.domain subdomain matching and !host excludes a built-in site; applies on the next page load after saving (controlled by the Page-level deep sniff switch).")))
        g5.addLayout(_ds_col, 12, 1)

        # 嗅探入队模式（v4.8.0）
        g5.addWidget(QLabel(T("识别后的处理方式", "After detection")), 13, 0, Qt.AlignTop)
        _sq_col = QVBoxLayout()
        _sq_col.setSpacing(4)
        self.cmb_sniff_queue = QComboBox()
        self.cmb_sniff_queue.addItem(T("自动入队下载（默认，保持原有自动保存习惯）", "Queue downloads automatically (default)"), "auto")
        self.cmb_sniff_queue.addItem(T("手动模式：先等待，在任务中心点「开始所选」才下载", "Manual: wait until \"Start selected\" is clicked in Tasks"), "manual")
        _sq_mode = core._norm_sniff_queue_mode(self.cfg.get("sniff_queue_mode", "auto"))
        self.cmb_sniff_queue.setCurrentIndex(max(0, self.cmb_sniff_queue.findData(_sq_mode)))
        self.cmb_sniff_queue.setFixedWidth(520)
        _sq_col.addWidget(self.cmb_sniff_queue)
        _sq_col.addWidget(_adv_hint(T("手动模式下，新识别到的浏览器/深度嗅探资源会先停在任务中心「等待开始」，不会自动占用带宽；链接下载队列不受此模式影响。保存设置后立即对新识别生效。",
                                       "In manual mode, newly detected browser/deep-sniff resources wait in Tasks as \"Waiting\" instead of downloading automatically; the link-download queue is unaffected. Applies to new detections right after saving.")))
        g5.addLayout(_sq_col, 13, 1)

        # 资源过滤规则（v4.8.0）
        g5.addWidget(QLabel(T("资源过滤规则（仅新候选）", "Resource filter (new candidates only)")), 14, 0, Qt.AlignTop)
        _rf_col = QVBoxLayout()
        _rf_col.setSpacing(4)
        _rf_row1 = QHBoxLayout()
        _rf_row1.setSpacing(8)
        self.edt_cap_ext_allow = QLineEdit(str(self.cfg.get("capture_ext_allow", "") or ""))
        self.edt_cap_ext_allow.setPlaceholderText(T("仅允许后缀（留空不限），如 mp4,m3u8,flv", "Allowed extensions (empty = any), e.g. mp4,m3u8,flv"))
        self.edt_cap_ext_block = QLineEdit(str(self.cfg.get("capture_ext_block", "") or ""))
        self.edt_cap_ext_block.setPlaceholderText(T("屏蔽后缀（默认 ts,m4s,srt,vtt,ass）", "Blocked extensions (default ts,m4s,srt,vtt,ass)"))
        _rf_row1.addWidget(self.edt_cap_ext_allow, 1)
        _rf_row1.addWidget(self.edt_cap_ext_block, 1)
        _rf_col.addLayout(_rf_row1)
        _rf_row2 = QHBoxLayout()
        _rf_row2.setSpacing(8)
        self.edt_cap_mime_allow = QLineEdit(str(self.cfg.get("capture_mime_allow", "") or ""))
        self.edt_cap_mime_allow.setPlaceholderText(T("MIME 白名单片段（留空不限），如 video/,mpegurl", "MIME allow fragments (empty = any), e.g. video/,mpegurl"))
        _rf_row2.addWidget(self.edt_cap_mime_allow, 1)
        _rf_row2.addWidget(QLabel(T("最小 MB：", "Min MB:")))
        self.spn_cap_size_min = QDoubleSpinBox()
        self.spn_cap_size_min.setRange(0, 1024 * 1024)
        self.spn_cap_size_min.setDecimals(1)
        self.spn_cap_size_min.setSpecialValueText(T("不限", "No limit"))
        try:
            self.spn_cap_size_min.setValue(float(self.cfg.get("capture_size_min_mb", 0) or 0))
        except Exception:
            self.spn_cap_size_min.setValue(0)
        _rf_row2.addWidget(self.spn_cap_size_min)
        _rf_row2.addWidget(QLabel(T("最大 MB：", "Max MB:")))
        self.spn_cap_size_max = QDoubleSpinBox()
        self.spn_cap_size_max.setRange(0, 1024 * 1024)
        self.spn_cap_size_max.setDecimals(1)
        self.spn_cap_size_max.setSpecialValueText(T("不限", "No limit"))
        try:
            self.spn_cap_size_max.setValue(float(self.cfg.get("capture_size_max_mb", 0) or 0))
        except Exception:
            self.spn_cap_size_max.setValue(0)
        _rf_row2.addWidget(self.spn_cap_size_max)
        _rf_col.addLayout(_rf_row2)
        _rf_row3 = QHBoxLayout()
        _rf_row3.setSpacing(8)
        self.edt_cap_url_include = QLineEdit(str(self.cfg.get("capture_url_include", "") or ""))
        self.edt_cap_url_include.setPlaceholderText(T("URL 必须匹配的正则（留空不限）", "URL must match this regex (empty = any)"))
        self.edt_cap_url_exclude = QLineEdit(str(self.cfg.get("capture_url_exclude", "") or ""))
        self.edt_cap_url_exclude.setPlaceholderText(T("URL 命中则排除的正则（优先于包含）", "Exclude URLs matching this regex (takes precedence)"))
        _rf_row3.addWidget(self.edt_cap_url_include, 1)
        _rf_row3.addWidget(self.edt_cap_url_exclude, 1)
        _rf_col.addLayout(_rf_row3)
        _rf_col.addWidget(_adv_hint(T("只过滤浏览器自动保存/深度嗅探之后新发现的候选资源（受「资源过滤规则」总开关控制）；大小未知时不按大小拦截，已在队列或正在下载的任务不受影响。",
                                       "Only affects new candidates after browser auto-save/deep sniff (controlled by the Resource filter switch); unknown sizes are not blocked, and queued/running tasks are never affected.")))
        g5.addLayout(_rf_col, 14, 1)

        # 下载器推荐参数（v4.9.0，参数取值启发自猫抓 / res-downloader / N_m3u8DL-RE）
        g5.addWidget(QLabel(T("下载器推荐参数（高级功能开启时生效）", "Recommended downloader parameters (active when Advanced features is on)")), 15, 0, Qt.AlignTop)
        _dp_col = QVBoxLayout()
        _dp_col.setSpacing(4)
        _dp_row = QHBoxLayout()
        _dp_row.setSpacing(8)
        _dl_defaults = core.DEFAULT_DOWNLOAD_PARAMS
        _dl_limits = core.DL_PARAM_LIMITS
        _dl_specs = [
            ("spn_dl_frag_conc", "dl_fragment_concurrency", T("分片并发", "Frag. concurrency"), ""),
            ("spn_dl_retries", "dl_retry_count", T("重试次数", "Retries"), ""),
            ("spn_dl_timeout", "dl_socket_timeout", T("超时", "Timeout"), T(" 秒", " s")),
            ("spn_dl_backoff", "dl_retry_backoff_ms", T("退避基数", "Backoff"), T(" ms", " ms")),
            ("spn_dl_conns", "dl_parallel_connections", T("分片连接", "Parts"), ""),
            ("spn_dl_minpart", "dl_min_part_mb", T("最小分片", "Min part"), T(" MB", " MB")),
        ]
        for _attr, _key, _lab, _suf in _dl_specs:
            _spn = QSpinBox()
            _lo, _hi = _dl_limits.get(_key, (1, 100))
            _spn.setRange(int(_lo), int(_hi))
            if _suf:
                _spn.setSuffix(_suf)
            try:
                _val = int(self.cfg.get(_key, _dl_defaults.get(_key, _lo)))
            except Exception:
                _val = int(_dl_defaults.get(_key, _lo))
            _spn.setValue(max(int(_lo), min(int(_hi), _val)))
            _spn.setFixedWidth(110)
            setattr(self, _attr, _spn)
            _lab_w = QLabel(_lab)
            _dp_row.addWidget(_lab_w)
            _dp_row.addWidget(_spn)
        _btn_dp_reset = self._btn(T("恢复推荐参数", "Reset to recommended"), self.reset_recommended_params, kind="outline")
        _dp_row.addWidget(_btn_dp_reset)
        _dp_row.addStretch(1)
        _dp_col.addLayout(_dp_row)
        _dp_col.addWidget(_adv_hint(T(
            "默认参考猫抓（6 路分片并发、500ms 线性退避）、res-downloader（3 连接并行、1MB 起分片）与 N_m3u8DL-RE（7 次重试、更宽超时）综合挑选：6 路并发 / 重试 7 次 / 超时 30 秒 / 退避 500ms / 3 连接 / 1MB 分片。仅作参数与功能启发，代码独立实现；「高级功能总开关」关闭时以下数值界面停用，后台统一按推荐默认值执行。",
            "Defaults picked from cat-catch (6-way fragment concurrency, 500ms retry base), res-downloader (3 parallel connections, 1MB part threshold) and N_m3u8DL-RE (7 retries, wider timeouts): 6 streams / 7 retries / 30s timeout / 500ms backoff / 3 connections / 1MB parts. Feature/parameter inspiration only; code is independently written. When the Advanced features master switch is off these controls are disabled and the recommended defaults apply.")))
        g5.addLayout(_dp_col, 15, 1)

        hl.addWidget(card5)
        # ---- 卡片六：v5.1.0 后处理 / 限速调度 / 账号 / 定时与目录监控
        card6 = QFrame()
        card6.setObjectName("card")
        g6 = QGridLayout(card6)
        g6.setContentsMargins(22, 12, 22, 12)
        g6.setHorizontalSpacing(10)
        g6.setVerticalSpacing(6)
        g6.setColumnStretch(0, 0)
        g6.setColumnStretch(1, 1)
        t6 = QLabel(T("后处理、带宽调度与无人值守（v5.1.0，保存设置后生效）",
                      "Post-processing, bandwidth scheduling & unattended mode (v5.1.0, applies after saving)"))
        t6.setObjectName("secTitle")
        g6.addWidget(t6, 0, 0, 1, 2)

        g6.addWidget(QLabel(T("全局限速 / 并发", "Global rate limit / concurrency")), 1, 0)
        _row_rate = QHBoxLayout()
        _row_rate.setSpacing(8)
        self.spn_global_rate = QSpinBox()
        self.spn_global_rate.setRange(0, 1024000)
        self.spn_global_rate.setSingleStep(256)
        self.spn_global_rate.setSuffix(" KB/s")
        self.spn_global_rate.setSpecialValueText(T("不限速", "Unlimited"))
        try:
            self.spn_global_rate.setValue(int(float(self.cfg.get("global_rate_limit_kb") or 0)))
        except Exception:
            self.spn_global_rate.setValue(0)
        self.spn_global_rate.setFixedWidth(140)
        _row_rate.addWidget(self.spn_global_rate)
        _row_rate.addWidget(QLabel(T("并发任务", "Concurrent tasks")))
        self.spn_max_conc = QSpinBox()
        self.spn_max_conc.setRange(1, 4)
        try:
            self.spn_max_conc.setValue(max(1, min(4, int(self.cfg.get("max_concurrent_tasks") or 1))))
        except Exception:
            self.spn_max_conc.setValue(1)
        self.spn_max_conc.setFixedWidth(70)
        _row_rate.addWidget(self.spn_max_conc)
        self.chk_auto_resume_failed = QCheckBox(T("启动时自动续跑上次失败任务", "Auto-resume failed tasks on startup"))
        self.chk_auto_resume_failed.setChecked(bool(self.cfg.get("auto_resume_failed")))
        _row_rate.addWidget(self.chk_auto_resume_failed)
        self.spn_auto_resume_max = QSpinBox()
        self.spn_auto_resume_max.setRange(0, 10)
        try:
            self.spn_auto_resume_max.setValue(max(0, min(10, int(self.cfg.get("auto_resume_max") or 3))))
        except Exception:
            self.spn_auto_resume_max.setValue(3)
        self.spn_auto_resume_max.setFixedWidth(60)
        _row_rate.addWidget(self.spn_auto_resume_max)
        _row_rate.addStretch(1)
        g6.addLayout(_row_rate, 1, 1)

        g6.addWidget(QLabel(T("下载后处理", "Post-processing")), 2, 0)
        _row_pp = QHBoxLayout()
        _row_pp.setSpacing(8)
        self.cmb_post_container = QComboBox()
        self.cmb_post_container.addItem(T("保持原容器", "Keep container"), "keep")
        self.cmb_post_container.addItem("MP4", "mp4")
        self.cmb_post_container.addItem("MKV", "mkv")
        try:
            self.cmb_post_container.setCurrentIndex(max(0, self.cmb_post_container.findData(str(self.cfg.get("post_container") or "keep"))))
        except Exception:
            pass
        _row_pp.addWidget(QLabel(T("容器", "Container")))
        _row_pp.addWidget(self.cmb_post_container)
        self.chk_post_audio_only = QCheckBox(T("仅提取音频", "Audio only"))
        self.chk_post_audio_only.setChecked(bool(self.cfg.get("post_audio_only")))
        _row_pp.addWidget(self.chk_post_audio_only)
        self.cmb_post_vcodec = QComboBox()
        self.cmb_post_vcodec.addItem(T("视频编码保持", "Keep video codec"), "keep")
        self.cmb_post_vcodec.addItem("H.264", "h264")
        self.cmb_post_vcodec.addItem("H.265", "h265")
        self.cmb_post_vcodec.addItem("VP9", "vp9")
        self.cmb_post_vcodec.addItem("AV1", "av1")
        try:
            self.cmb_post_vcodec.setCurrentIndex(max(0, self.cmb_post_vcodec.findData(str(self.cfg.get("post_video_codec") or "keep"))))
        except Exception:
            pass
        _row_pp.addWidget(self.cmb_post_vcodec)
        self.cmb_post_acodec = QComboBox()
        self.cmb_post_acodec.addItem(T("音频编码保持", "Keep audio codec"), "keep")
        self.cmb_post_acodec.addItem("AAC", "aac")
        self.cmb_post_acodec.addItem("MP3", "mp3")
        self.cmb_post_acodec.addItem("Opus", "opus")
        try:
            self.cmb_post_acodec.setCurrentIndex(max(0, self.cmb_post_acodec.findData(str(self.cfg.get("post_audio_codec") or "keep"))))
        except Exception:
            pass
        _row_pp.addWidget(self.cmb_post_acodec)
        self.edt_post_abitrate = QLineEdit(str(self.cfg.get("post_audio_bitrate") or ""))
        self.edt_post_abitrate.setPlaceholderText(T("码率如 192k（留空默认）", "Bitrate e.g. 192k (blank=auto)"))
        self.edt_post_abitrate.setFixedWidth(130)
        _row_pp.addWidget(self.edt_post_abitrate)
        _row_pp.addStretch(1)
        g6.addLayout(_row_pp, 2, 1)

        g6.addWidget(QLabel(T("字幕 / 封面 / 弹幕", "Subtitles / cover / danmaku")), 3, 0)
        _row_pp2 = QHBoxLayout()
        _row_pp2.setSpacing(10)
        self.chk_burn_subtitles = QCheckBox(T("硬字幕烧录", "Burn subtitles"))
        self.chk_burn_subtitles.setChecked(bool(self.cfg.get("burn_subtitles")))
        self.chk_embed_subtitles = QCheckBox(T("软字幕混流", "Embed subtitles"))
        self.chk_embed_subtitles.setChecked(bool(self.cfg.get("embed_subtitles")))
        self.chk_embed_cover = QCheckBox(T("内嵌封面", "Embed cover"))
        self.chk_embed_cover.setChecked(bool(self.cfg.get("embed_cover")))
        self.chk_embed_metadata = QCheckBox(T("内嵌元数据", "Embed metadata"))
        self.chk_embed_metadata.setChecked(bool(self.cfg.get("embed_metadata")))
        self.chk_bili_danmaku = QCheckBox(T("B站弹幕", "Bilibili danmaku"))
        self.chk_bili_danmaku.setChecked(bool(self.cfg.get("bili_danmaku")))
        self.chk_remove_source = QCheckBox(T("成功后删除源文件", "Remove source after success"))
        self.chk_remove_source.setChecked(bool(self.cfg.get("remove_source")))
        for _w in (self.chk_burn_subtitles, self.chk_embed_subtitles, self.chk_embed_cover,
                   self.chk_embed_metadata, self.chk_bili_danmaku, self.chk_remove_source):
            _row_pp2.addWidget(_w)
        _row_pp2.addStretch(1)
        g6.addLayout(_row_pp2, 3, 1)

        g6.addWidget(QLabel(T("直播增强", "Live enhancements")), 4, 0)
        _row_lv = QHBoxLayout()
        _row_lv.setSpacing(10)
        self.chk_live_merge_segments = QCheckBox(T("分段自动合并", "Auto-merge segments"))
        self.chk_live_merge_segments.setChecked(bool(self.cfg.get("live_merge_segments", True)))
        self.chk_live_record_chat = QCheckBox(T("记录弹幕/聊天", "Record live chat"))
        self.chk_live_record_chat.setChecked(bool(self.cfg.get("live_record_chat", True)))
        self.chk_live_replay_fallback = QCheckBox(T("下播后回看/普通下载兜底", "Replay/fallback after stream ends"))
        self.chk_live_replay_fallback.setChecked(bool(self.cfg.get("live_replay_fallback", True)))
        for _w in (self.chk_live_merge_segments, self.chk_live_record_chat, self.chk_live_replay_fallback):
            _row_lv.addWidget(_w)
        _row_lv.addStretch(1)
        g6.addLayout(_row_lv, 4, 1)

        g6.addWidget(QLabel(T("目录监控", "Watch folders")), 5, 0)
        _row_w = QHBoxLayout()
        _row_w.setSpacing(8)
        self.chk_watch_enabled = QCheckBox(T("启用监控", "Enable watchdog"))
        self.chk_watch_enabled.setChecked(bool(self.cfg.get("watch_enabled")))
        _row_w.addWidget(self.chk_watch_enabled)
        self.edt_watch_dirs = QLineEdit("; ".join(core._norm_watch_dirs(self.cfg.get("watch_dirs") or "")))
        self.edt_watch_dirs.setPlaceholderText(T("多个目录用 ; 分隔，放入 .txt/.csv/.url 自动导入队列",
                                                  "Separate folders with ; — drop .txt/.csv/.url to enqueue"))
        _row_w.addWidget(self.edt_watch_dirs, 1)
        g6.addLayout(_row_w, 5, 1)

        g6.addWidget(QLabel(T("账号与定时", "Accounts & schedules")), 6, 0)
        _row_auto = QHBoxLayout()
        _row_auto.setSpacing(8)
        self.chk_schedule_enabled = QCheckBox(T("启用定时任务", "Enable schedules"))
        self.chk_schedule_enabled.setChecked(bool(self.cfg.get("schedule_enabled", True)))
        _row_auto.addWidget(self.chk_schedule_enabled)
        _row_auto.addWidget(self._btn(T("账号/Cookie 管理…", "Accounts / cookies…"), self.open_accounts_dialog, kind="outline"))
        _row_auto.addWidget(self._btn(T("定时任务…", "Schedules…"), self.open_schedules_dialog, kind="outline"))
        _row_auto.addWidget(self._btn(T("导入链接清单…", "Import link list…"), self.import_link_list_dialog, kind="outline"))
        _row_auto.addWidget(self._btn(T("导出任务记录 CSV…", "Export records CSV…"), self.export_records_dialog, kind="outline"))
        _row_auto.addStretch(1)
        g6.addLayout(_row_auto, 6, 1)
        hl.addWidget(card6)
        if hasattr(self, "_sync_advanced_panel"):
            self._sync_advanced_panel()
        self._refresh_live_watch_list()
        hl.addStretch(1)

        # ---- 底部保存栏
        footer = QFrame()
        footer.setObjectName("card")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(18, 8, 18, 8)
        fl.setSpacing(10)
        fl.addWidget(self._btn(T("保存设置", "Save settings"), self.save_settings, kind="green", bold=True))
        fl.addWidget(self._btn(T("恢复默认设置", "Reset defaults"), self.reset_defaults, kind="outline"))
        self.lbl_set_msg = QLabel(TF("设置保存在：{p}", "Settings saved to: {p}", p=core.CONFIG))
        self.lbl_set_msg.setObjectName("hint")
        self.lbl_set_msg.setWordWrap(True)
        fl.addWidget(self.lbl_set_msg, 1)
        outer.addWidget(footer)

    def _update_auto_label(self):
        exe = self.edt_douyin_exe.text().strip()
        if core._is_douyin_exe(exe):
            self.lbl_auto_status.setText(TF("✓ 已识别抖音：{p}", "✓ Douyin detected: {p}", p=exe))
            self.lbl_auto_status.setStyleSheet("color: #00a870; font-size: 12px;")
        else:
            self.lbl_auto_status.setText(T("○ 尚未识别抖音程序：点「自动识别」，或点「更改程序…」手动选择 douyin.exe",
                                           "○ Douyin app not detected: click \"Auto-detect\" or \"Change app…\" to select douyin.exe manually"))
            self.lbl_auto_status.setStyleSheet("color: #d97706; font-size: 12px;")

    def auto_detect_now(self):
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            found = core.detect_douyin_exe(self.edt_douyin_exe.text().strip() or self.cfg.get("douyin_exe") or "")
        except Exception:
            found = ""
        finally:
            try:
                QApplication.restoreOverrideCursor()
            except Exception:
                pass
        if found:
            self.edt_douyin_exe.setText(found)
            self._update_auto_label()
            self.lbl_auto_status.setText(TF("✓ 已识别：{p}（点「保存设置」后生效）",
                                            "✓ Detected: {p} (click \"Save settings\" to apply)", p=found))
            self.lbl_auto_status.setStyleSheet("color: #00a870; font-size: 12px;")
            self.lbl_set_msg.setStyleSheet("color: #00a870;")
            self.lbl_set_msg.setText(T("已识别到抖音程序，点「保存设置」保存", "Douyin app detected; click \"Save settings\" to keep it"))
        else:
            self._update_auto_label()
            self.lbl_set_msg.setStyleSheet("color: #d97706;")
            self.lbl_set_msg.setText(T("没有找到抖音程序，请点「更改程序…」手动选择 douyin.exe",
                                       "Douyin app not found; click \"Change app…\" to select douyin.exe manually"))

    def _update_bili_label(self):
        exe = self.edt_bili_exe.text().strip()
        if core._is_bili_exe(exe):
            self.lbl_bili_auto_status.setText(TF("✓ 已识别哔哩哔哩客户端：{p}", "✓ Bilibili app detected: {p}", p=exe))
            self.lbl_bili_auto_status.setStyleSheet("color: #00a870; font-size: 12px;")
        else:
            self.lbl_bili_auto_status.setText(T("○ 尚未识别哔哩哔哩客户端：点「自动识别」，或点「更改程序…」手动选择 哔哩哔哩.exe",
                                                "○ Bilibili app not detected: click \"Auto-detect\" or \"Change app…\" to select bilibili.exe manually"))
            self.lbl_bili_auto_status.setStyleSheet("color: #d97706; font-size: 12px;")

    def auto_detect_bili_now(self):
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            found = core.detect_bili_exe(self.edt_bili_exe.text().strip() or self.cfg.get("bili_exe") or "",
                                         use_cache=False)
        except Exception:
            found = ""
        finally:
            try:
                QApplication.restoreOverrideCursor()
            except Exception:
                pass
        if found:
            self.edt_bili_exe.setText(found)
            self._update_bili_label()
            self.lbl_bili_auto_status.setText(TF("✓ 已识别：{p}（点「保存设置」后生效）",
                                                 "✓ Detected: {p} (click \"Save settings\" to apply)", p=found))
            self.lbl_bili_auto_status.setStyleSheet("color: #00a870; font-size: 12px;")
            self.lbl_set_msg.setStyleSheet("color: #00a870;")
            self.lbl_set_msg.setText(T("已识别到哔哩哔哩客户端，点「保存设置」保存",
                                       "Bilibili app detected; click \"Save settings\" to keep it"))
        else:
            self._update_bili_label()
            self.lbl_set_msg.setStyleSheet("color: #d97706;")
            self.lbl_set_msg.setText(T("没有找到哔哩哔哩客户端，请点「更改程序…」手动选择 哔哩哔哩.exe",
                                       "Bilibili app not found; click \"Change app…\" to select bilibili.exe manually"))

    def _browse_bili_exe_into(self):
        start = os.path.dirname(self.edt_bili_exe.text()) if os.path.isdir(os.path.dirname(self.edt_bili_exe.text())) else "C:\\"
        f, _ = QFileDialog.getOpenFileName(self, T("选择哔哩哔哩客户端程序（哔哩哔哩.exe）", "Select Bilibili app (bilibili.exe)"), start,
                                           T("可执行程序 (*.exe);;所有文件 (*.*)", "Executable (*.exe);;All files (*.*)"))
        if f:
            self.edt_bili_exe.setText(os.path.normpath(f))
            self._update_bili_label()

    def _open_dir_from_field(self, ed):
        p = ed.text().strip().strip('"')
        if not p:
            QMessageBox.information(self, T("没有设置位置", "No folder set"),
                                    T("请先填写或选择一个文件夹。", "Enter or select a folder first."))
            return
        try:
            os.makedirs(p, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(p))
        except Exception as e:
            QMessageBox.warning(self, T("打不开文件夹", "Could not open folder"), str(e))

    def _browse_dir_into(self, ed):
        start = ed.text() if os.path.isdir(ed.text()) else os.path.expanduser("~")
        d = QFileDialog.getExistingDirectory(self, T("选择文件夹", "Select folder"), start)
        if d:
            ed.setText(os.path.normpath(d))

    def _browse_exe_into(self, ed):
        start = os.path.dirname(ed.text()) if os.path.isdir(os.path.dirname(ed.text())) else "C:\\"
        f, _ = QFileDialog.getOpenFileName(self, T("选择抖音程序（douyin.exe）", "Select Douyin app (douyin.exe)"), start,
                                           T("可执行程序 (*.exe);;所有文件 (*.*)", "Executable (*.exe);;All files (*.*)"))
        if f:
            ed.setText(os.path.normpath(f))
            self._update_auto_label()

    def _sync_live_limit_ui(self, *_):
        """仅在选择「限时录制」时显示分钟数输入框。"""
        row = getattr(self, "live_limit_row", None)
        if row is not None:
            try:
                row.setVisible(self.cmb_live.currentData() == -2)
            except Exception:
                pass

    def _refresh_live_watch_list(self):
        try:
            if not hasattr(self, "lst_live_watch"):
                return
            self.lst_live_watch.clear()
            for it in core.load_live_watch():
                label = ((it.get("title") or "") + "  " + it["url"]).strip() if it.get("title") else it["url"]
                item = QListWidgetItem(label)
                item.setData(Qt.UserRole, it["key"])
                self.lst_live_watch.addItem(item)
        except Exception:
            pass

    def add_live_watch_now(self):
        try:
            url = self.edt_live_watch_url.text().strip()
        except Exception:
            url = ""
        if not url.lower().startswith(("http://", "https://")):
            self.set_msg(T("请粘贴完整的直播页/直播间地址（以 http:// 或 https:// 开头）",
                           "Paste a full live page / room URL starting with http:// or https://"), ok=False)
            return
        ok, _ent = core.add_live_watch(url, title="")
        if not ok:
            self.set_msg(T("添加开播监控失败（最多 50 个，地址需以 http(s):// 开头）",
                           "Could not add to the live monitor (up to 50 entries, URL must start with http(s)://)"), ok=False)
            return
        try:
            self.edt_live_watch_url.clear()
        except Exception:
            pass
        self._refresh_live_watch_list()
        self.set_msg(T("已加入开播监控：开启自动保存后每隔约 1 分钟检查一次，开播即自动录制。",
                       "Added to the live monitor: while auto-save is on it checks about once a minute and records when the stream starts."), ok=True)

    def remove_live_watch_selected(self):
        try:
            item = self.lst_live_watch.currentItem()
        except Exception:
            item = None
        if item is None:
            self.set_msg(T("请先在列表里选中要移除的开播监控项", "Select a live monitor entry to remove first"), ok=False)
            return
        core.remove_live_watch(item.data(Qt.UserRole))
        self._refresh_live_watch_list()
        self.set_msg(T("已从开播监控移除", "Removed from the live monitor"), ok=True)

    def _rebuild_ui_for_language(self):
        """保存语言设置后原地重建界面（不重启进程、不影响正在运行的保存任务）。"""
        try:
            idx = self.tabs.currentIndex()
        except Exception:
            idx = 0
        if self.diag_dialog is not None:
            try:
                self.diag_dialog.close()
                self.diag_dialog.deleteLater()
            except Exception:
                pass
            self.diag_dialog = None
        self.msg_default = T(
            "点击「开启自动保存」，在抖音、哔哩哔哩电脑客户端或浏览器里播放视频，完整视频会自动保存到电脑。停止后会恢复普通联网，不会改动系统代理。",
            "Click \"Start auto-save\" and play videos in Douyin, the Bilibili desktop app, or a browser — complete videos are saved to your PC automatically. Stopping restores normal networking and never changes the system proxy.")
        old_link_text = ""
        old_dl_log = ""
        try:
            old_link_text = self._link_input_text()
        except Exception:
            pass
        try:
            old_dl_log = self.txt_dl.toPlainText()
        except Exception:
            pass
        self.msg_text = self.msg_default
        self.msg_ok = True
        self.setWindowTitle(TF("{name}  v{ver}", "{name}  v{ver}", name=app_title(), ver=VERSION))
        try:
            app = QApplication.instance()
            if app is not None:
                app.setFont(QFont(T("Microsoft YaHei UI", "Segoe UI"), 10))
        except Exception:
            pass
        try:
            old_root = self.takeCentralWidget()
            if old_root is not None:
                old_root.setParent(None)
                old_root.deleteLater()
        except Exception:
            pass
        self._build_ui()
        # 切换语言重建界面时保留链接下载页里尚未提交的链接和已有下载日志，避免用户输入/记录凭空消失
        try:
            if old_link_text:
                if hasattr(self.edt_link, "setPlainText"):
                    self.edt_link.setPlainText(old_link_text)
                else:
                    self.edt_link.setText(old_link_text)
            if old_dl_log:
                self.txt_dl.setPlainText(old_dl_log)
        except Exception:
            pass
        self.edt_douyin_exe.setText(self.cfg.get("douyin_exe") or "")
        self.edt_bili_exe.setText(self.cfg.get("bili_exe") or "")
        self._update_auto_label()
        self._update_bili_label()
        self._apply_snapshot(core.snapshot(self.cfg), initial=True)
        self.refresh_saved()
        self._last_log_size = -1
        self.refresh_log(force=True)
        try:
            self.tabs.setCurrentIndex(max(0, min(idx, self.tabs.count() - 1)))
        except Exception:
            pass

    def _sync_advanced_panel(self):
        """v4.9.0：高级功能总开关切换时启用/停用高级抓取选项卡片并更新标题提示。"""
        card = getattr(self, "card5", None)
        if card is None:
            return
        chk = (getattr(self, "_flag_checks", None) or {}).get("advanced_features")
        on = bool(chk.isChecked()) if chk is not None else True
        try:
            card.setEnabled(on)
        except Exception:
            pass
        t = getattr(self, "lbl_adv_title", None)
        if t is not None:
            try:
                if on:
                    t.setText(T("高级抓取选项（保存设置后生效，默认值即可正常使用）",
                                "Advanced capture options (apply after saving; defaults work out of the box)"))
                    t.setStyleSheet("")
                else:
                    t.setText(T("高级抓取选项（已停用：开启上方「高级功能总开关」后生效，当前按推荐默认值执行）",
                                "Advanced capture options (disabled: turn on the Advanced features master switch above; recommended defaults apply now)"))
                    t.setStyleSheet("color: #d97706;")
            except Exception:
                pass

    def reset_recommended_params(self):
        """v4.9.0：把下载器推荐参数恢复为综合开源方案挑选的默认值（还没有保存，需点保存设置生效）。"""
        d = core.DEFAULT_DOWNLOAD_PARAMS
        for attr, key in (("spn_dl_frag_conc", "dl_fragment_concurrency"),
                          ("spn_dl_retries", "dl_retry_count"),
                          ("spn_dl_timeout", "dl_socket_timeout"),
                          ("spn_dl_backoff", "dl_retry_backoff_ms"),
                          ("spn_dl_conns", "dl_parallel_connections"),
                          ("spn_dl_minpart", "dl_min_part_mb")):
            spn = getattr(self, attr, None)
            if spn is None:
                continue
            try:
                spn.setValue(int(core._norm_dl_param(key, d.get(key))))
            except Exception:
                pass
        try:
            self.lbl_set_msg.setStyleSheet("color: #d97706;")
            self.lbl_set_msg.setText(T("已填入推荐下载参数（还没有保存，点「保存设置」后生效）",
                                       "Recommended download parameters filled in (not saved yet; click \"Save settings\" to apply)"))
        except Exception:
            pass

    def open_accounts_dialog(self):
        """v5.1.0：多账号 / Cookie / 手动请求头管理（列表脱敏显示）。"""
        import auth_profiles as ap
        dlg = QDialog(self)
        dlg.setWindowTitle(T("多账号 / Cookie / 请求头管理", "Accounts / Cookies / Headers"))
        dlg.resize(720, 480)
        lay = QVBoxLayout(dlg)
        lst = QListWidget()
        lay.addWidget(lst, 1)

        def refresh():
            lst.clear()
            for p in ap.load_profiles():
                r = ap.redact_profile(p)
                label = "%s  [%s]  %s%s" % (
                    r.get("name", ""), ", ".join(r.get("domains") or []) or T("全部站点", "all sites"),
                    T("有Cookie", "cookie") if r.get("has_cookie") else T("无Cookie", "no cookie"),
                    ("  " + r.get("note", "")) if r.get("note") else "")
                it = QListWidgetItem(label)
                it.setData(Qt.UserRole, r.get("id", ""))
                lst.addItem(it)

        def add_one():
            form = QDialog(dlg)
            form.setWindowTitle(T("添加账号", "Add account"))
            form.resize(560, 460)
            gl = QGridLayout(form)
            ed_name = QLineEdit(); ed_dom = QLineEdit()
            ed_dom.setPlaceholderText("bilibili.com, douyin.com")
            ed_ua = QLineEdit()
            ed_ck = QPlainTextEdit(); ed_ck.setPlaceholderText("SESSDATA=...; bili_jct=...（Cookie 字符串或整行 Cookie: ...）")
            ed_hd = QPlainTextEdit(); ed_hd.setPlaceholderText("Referer: https://www.bilibili.com\nX-Custom: value")
            ed_note = QLineEdit()
            rows = [(T("名称", "Name"), ed_name), (T("适用域名", "Domains"), ed_dom),
                    (T("User-Agent", "User-Agent"), ed_ua), (T("Cookie", "Cookie"), ed_ck),
                    (T("手动请求头", "Extra headers"), ed_hd), (T("备注", "Note"), ed_note)]
            for i, (lab, w) in enumerate(rows):
                gl.addWidget(QLabel(lab), i, 0)
                gl.addWidget(w, i, 1)
            hb = QHBoxLayout()
            b_ok = QPushButton(T("保存", "Save")); b_cancel = QPushButton(T("取消", "Cancel"))
            hb.addStretch(1); hb.addWidget(b_ok); hb.addWidget(b_cancel)
            gl.addLayout(hb, len(rows), 0, 1, 2)
            b_cancel.clicked.connect(form.reject)

            def do_save():
                try:
                    ap.add_profile({"name": ed_name.text().strip(), "domains": ed_dom.text().strip(),
                                    "cookie": ed_ck.toPlainText().strip(),
                                    "headers": ap.parse_headers(ed_hd.toPlainText()),
                                    "user_agent": ed_ua.text().strip(), "note": ed_note.text().strip()})
                except Exception as e:
                    QMessageBox.warning(form, T("保存失败", "Save failed"), str(e))
                    return
                form.accept()

            b_ok.clicked.connect(do_save)
            if form.exec() == QDialog.Accepted:
                refresh()

        def del_one():
            it = lst.currentItem()
            if it is None:
                return
            if QMessageBox.question(dlg, T("删除账号", "Delete account"),
                                    T("确定删除选中的账号配置吗？", "Delete the selected account profile?")) == QMessageBox.Yes:
                ap.delete_profile(it.data(Qt.UserRole))
                refresh()

        def import_netscape():
            f, _ = QFileDialog.getOpenFileName(dlg, T("导入 Netscape cookies.txt", "Import Netscape cookies.txt"),
                                               os.path.expanduser("~"), "cookies.txt (*.txt);;All files (*.*)")
            if not f:
                return
            try:
                with open(f, "r", encoding="utf-8-sig", errors="replace") as fh:
                    text = fh.read(2 * 1024 * 1024)
            except Exception as e:
                QMessageBox.warning(dlg, T("导入失败", "Import failed"), str(e))
                return
            try:
                saved = ap.import_netscape(text)
                refresh()
                QMessageBox.information(dlg, T("导入完成", "Imported"),
                                        TF("已导入 {n} 个账号配置", "{n} account profile(s) imported", n=len(saved)))
            except Exception as e:
                QMessageBox.warning(dlg, T("导入失败", "Import failed"), str(e))

        def export_netscape():
            f, _ = QFileDialog.getSaveFileName(dlg, T("导出为 Netscape cookies.txt", "Export Netscape cookies.txt"),
                                               os.path.join(os.path.expanduser("~"), "vcg_cookies.txt"), "cookies.txt (*.txt)")
            if not f:
                return
            try:
                with open(f, "w", encoding="utf-8") as fh:
                    fh.write(ap.export_netscape())
                QMessageBox.information(dlg, T("导出完成", "Exported"), f)
            except Exception as e:
                QMessageBox.warning(dlg, T("导出失败", "Export failed"), str(e))

        row = QHBoxLayout()
        row.addWidget(QPushButton(T("添加…", "Add…"), clicked=add_one))
        row.addWidget(QPushButton(T("删除选中", "Delete selected"), clicked=del_one))
        row.addWidget(QPushButton(T("导入 cookies.txt…", "Import cookies.txt…"), clicked=import_netscape))
        row.addWidget(QPushButton(T("导出 cookies.txt…", "Export cookies.txt…"), clicked=export_netscape))
        row.addStretch(1)
        row.addWidget(QPushButton(T("关闭", "Close"), clicked=dlg.accept))
        lay.addLayout(row)
        refresh()
        dlg.exec()

    def open_schedules_dialog(self):
        """v5.1.0：定时下载计划管理（一次/每天/每周）。"""
        import automation as auto
        dlg = QDialog(self)
        dlg.setWindowTitle(T("定时下载计划", "Scheduled downloads"))
        dlg.resize(720, 440)
        lay = QVBoxLayout(dlg)
        lst = QListWidget()
        lay.addWidget(lst, 1)

        def refresh():
            lst.clear()
            for s in auto.load_schedules():
                label = "[%s] %s  %s  (%s)" % (
                    s.get("id", ""), s.get("at", ""), s.get("url", "")[:90], s.get("repeat", "once"))
                it = QListWidgetItem(label)
                it.setData(Qt.UserRole, s.get("id", ""))
                lst.addItem(it)

        def add_one():
            form = QDialog(dlg)
            form.setWindowTitle(T("添加定时任务", "Add schedule"))
            form.resize(520, 260)
            gl = QGridLayout(form)
            ed_url = QLineEdit(); ed_url.setPlaceholderText("https://...")
            ed_at = QLineEdit(); ed_at.setPlaceholderText("HH:MM 或 YYYY-MM-DD HH:MM 或 2026-12-31 20:00")
            cmb_rep = QComboBox()
            cmb_rep.addItem(T("一次", "Once"), "once")
            cmb_rep.addItem(T("每天", "Daily"), "daily")
            cmb_rep.addItem(T("每周", "Weekly"), "weekly")
            spn_wd = QSpinBox(); spn_wd.setRange(0, 6); spn_wd.setValue(0)
            spn_wd.setPrefix(T("周几(0=一) ", "weekday(0=Mon) "))
            ed_title = QLineEdit()
            for i, (lab, w) in enumerate(((T("链接", "URL"), ed_url), (T("时间", "At"), ed_at),
                                          (T("重复", "Repeat"), cmb_rep), (T("星期", "Weekday"), spn_wd),
                                          (T("标题", "Title"), ed_title))):
                gl.addWidget(QLabel(lab), i, 0)
                gl.addWidget(w, i, 1)
            hb = QHBoxLayout(); hb.addStretch(1)
            b_ok = QPushButton(T("保存", "Save")); b_cancel = QPushButton(T("取消", "Cancel"))
            hb.addWidget(b_ok); hb.addWidget(b_cancel); gl.addLayout(hb, 5, 0, 1, 2)
            b_cancel.clicked.connect(form.reject)

            def do_save():
                raw = {"url": ed_url.text().strip(), "at": ed_at.text().strip(),
                       "repeat": cmb_rep.currentData(), "title": ed_title.text().strip()}
                if cmb_rep.currentData() == "weekly":
                    raw["weekday"] = int(spn_wd.value())
                try:
                    auto.add_schedule(raw)
                except Exception as e:
                    QMessageBox.warning(form, T("保存失败", "Save failed"), str(e))
                    return
                form.accept()

            b_ok.clicked.connect(do_save)
            if form.exec() == QDialog.Accepted:
                refresh()

        def del_one():
            it = lst.currentItem()
            if it is None:
                return
            auto.delete_schedule(it.data(Qt.UserRole))
            refresh()

        row = QHBoxLayout()
        row.addWidget(QPushButton(T("添加…", "Add…"), clicked=add_one))
        row.addWidget(QPushButton(T("删除选中", "Delete selected"), clicked=del_one))
        row.addStretch(1)
        row.addWidget(QPushButton(T("关闭", "Close"), clicked=dlg.accept))
        lay.addLayout(row)
        refresh()
        dlg.exec()

    def import_link_list_dialog(self):
        """v5.1.0：读取 .csv/.txt/.url 链接清单并入队（按优先级排序）。"""
        import automation as auto
        f, _ = QFileDialog.getOpenFileName(self, T("选择链接清单（.csv/.txt/.url）", "Select link list (.csv/.txt/.url)"),
                                           os.path.expanduser("~"), "Link lists (*.csv *.txt *.url);;All files (*.*)")
        if not f:
            return
        try:
            items = auto.import_links_file(f)
        except Exception as e:
            QMessageBox.warning(self, T("读取失败", "Read failed"), str(e))
            return
        if not items:
            QMessageBox.information(self, T("没有链接", "No links"), T("文件里没有找到有效的 http(s) 链接。", "No valid http(s) links were found."))
            return
        items = auto.sort_queue_by_priority(items)
        urls = [it["url"] for it in items]
        prio = {it["url"]: it.get("priority") or "normal" for it in items}
        try:
            # 统一由 _enqueue_link_urls 入内存队列并同步持久化队列（带优先级），避免重复写入两条
            self._enqueue_link_urls(urls, priority_by_url=prio)
        except Exception:
            pass
        self.set_msg(TF("已从清单导入 {n} 条链接并加入队列", "{n} link(s) imported and queued", n=len(urls)), ok=True)

    def export_records_dialog(self):
        """v5.1.0：导出任务中心历史记录为 CSV。"""
        import automation as auto
        import task_store
        f, _ = QFileDialog.getSaveFileName(self, T("导出任务记录 CSV", "Export task records CSV"),
                                           os.path.join(os.path.expanduser("~"), "vcg_records.csv"), "CSV (*.csv)")
        if not f:
            return
        try:
            recs = task_store.load_tasks(limit=5000)
            n = auto.export_records_csv(f, recs)
            self.set_msg(TF("已导出 {n} 条记录：{f}", "Exported {n} record(s): {f}", n=n, f=f), ok=True)
        except Exception as e:
            QMessageBox.warning(self, T("导出失败", "Export failed"), str(e))

    def save_settings(self):
        if self.busy:
            return

        def norm(field):
            p = field.strip().strip('"')
            return os.path.normpath(p) if p else ""

        sel_lang = core._norm_language(self.cmb_language.currentData() if hasattr(self, "cmb_language") else self.cfg.get("language", "zh"))
        live_sel = self.cmb_live.currentData() if hasattr(self, "cmb_live") else self.cfg.get("live_record_minutes", -1)
        if live_sel == -2:
            live_minutes = int(self.spn_live.value()) if hasattr(self, "spn_live") else 10
        else:
            live_minutes = int(live_sel if live_sel is not None else 0)
        raw = {
            "save_dir": norm(self.edt_save_dir.text()),
            "link_dir": norm(self.edt_link_dir.text()),
            "douyin_exe": norm(self.edt_douyin_exe.text()),
            "bili_exe": norm(self.edt_bili_exe.text()),
            "port": int(self.spn_port.value()),
            "use_watchdog": bool(self.chk_watchdog.isChecked()),
            "clipboard_watch": bool(self.chk_clip.isChecked()),
            "restore_on_exit": bool(self.chk_restore.isChecked()),
            "close_douyin_on_exit": bool(self.chk_close_douyin.isChecked()),
            "link_format": "h264" if self.cmb_fmt.currentIndex() == 0 else "best",
            "video_quality": (self.cmb_quality.currentData() if hasattr(self, "cmb_quality") else self.cfg.get("video_quality", "best")),
            "video_codec": (self.cmb_codec.currentData() if hasattr(self, "cmb_codec") else self.cfg.get("video_codec", "auto")),
            "custom_format": (self.edt_custom_format.text().strip()
                              if hasattr(self, "edt_custom_format") else self.cfg.get("custom_format", "")),
            "capture_mode": "safe" if self.cmb_mode.currentIndex() == 1 else "normal",
            "proxy_mode": (self.cmb_proxy_mode.currentData()
                           if hasattr(self, "cmb_proxy_mode") else core._norm_proxy_mode(self.cfg.get("proxy_mode", "smart"))),
            "replace_old_on_upgrade": bool(self.chk_replace_old.isChecked()),
            "live_record_minutes": live_minutes,
            "language": sel_lang,
            "client_auto_reopen": (bool(self.cmb_client_reopen.currentData())
                                   if hasattr(self, "cmb_client_reopen")
                                   else bool(self.cfg.get("client_auto_reopen", True))),
            "feature_flags": ({k: bool(c.isChecked()) for k, c in self._flag_checks.items()}
                              if getattr(self, "_flag_checks", None)
                              else core.feature_flags_from_cfg(self.cfg)),
            # ---- v4.0.0 高级抓取选项 ----
            "site_filter_mode": (self.cmb_site_filter.currentData()
                                 if hasattr(self, "cmb_site_filter") else self.cfg.get("site_filter_mode", "off")),
            "site_filter_list": ([x.strip() for x in re.split(r"[,;，；\n]+", self.edt_site_list.text()) if x.strip()]
                                 if hasattr(self, "edt_site_list") else self.cfg.get("site_filter_list", [])),
            "filename_template": (self.edt_filename_template.text().strip()
                                  if hasattr(self, "edt_filename_template") else self.cfg.get("filename_template", "")),
            "audio_langs": (self.edt_audio_langs.text().strip()
                            if hasattr(self, "edt_audio_langs") else self.cfg.get("audio_langs", "")),
            "subtitle_langs": (self.edt_subtitle_langs.text().strip()
                               if hasattr(self, "edt_subtitle_langs") else self.cfg.get("subtitle_langs", "")),
            "subtitle_mode": (self.cmb_subtitle_mode.currentData()
                              if hasattr(self, "cmb_subtitle_mode") else self.cfg.get("subtitle_mode", "sidecar")),
            "download_sections": (self.edt_download_sections.text().strip()
                                  if hasattr(self, "edt_download_sections") else self.cfg.get("download_sections", "")),
            "live_from_start": (bool(self.chk_live_from_start.isChecked())
                                if hasattr(self, "chk_live_from_start") else bool(self.cfg.get("live_from_start", False))),
            "live_segment_minutes": (int(self.spn_live_segment.value())
                                     if hasattr(self, "spn_live_segment") else int(self.cfg.get("live_segment_minutes", 0) or 0)),
            "link_playlist": (bool(self.chk_link_playlist.isChecked())
                              if hasattr(self, "chk_link_playlist") else bool(self.cfg.get("link_playlist", False))),
            "link_playlist_items": (self.edt_link_playlist_items.text().strip()
                                    if hasattr(self, "edt_link_playlist_items") else self.cfg.get("link_playlist_items", "")),
            "ad_filter_keywords": (self.edt_ad_keywords.text().strip()
                                   if hasattr(self, "edt_ad_keywords") else self.cfg.get("ad_filter_keywords", "")),
            "tls_passthrough": (self.edt_tls_passthrough.text().strip()
                                if hasattr(self, "edt_tls_passthrough") else self.cfg.get("tls_passthrough", "")),
            "hls_custom_key": (self.edt_hls_key.text().strip()
                               if hasattr(self, "edt_hls_key") else self.cfg.get("hls_custom_key", "")),
            "hls_custom_iv": (self.edt_hls_iv.text().strip()
                              if hasattr(self, "edt_hls_iv") else self.cfg.get("hls_custom_iv", "")),
            "deep_sniff_hosts": (self.edt_deep_sniff.text().strip()
                                 if hasattr(self, "edt_deep_sniff") else self.cfg.get("deep_sniff_hosts", "")),
            "sniff_queue_mode": (self.cmb_sniff_queue.currentData()
                                 if hasattr(self, "cmb_sniff_queue") else self.cfg.get("sniff_queue_mode", "auto")),
            "capture_ext_allow": (self.edt_cap_ext_allow.text().strip()
                                  if hasattr(self, "edt_cap_ext_allow") else self.cfg.get("capture_ext_allow", "")),
            "capture_ext_block": (self.edt_cap_ext_block.text().strip()
                                  if hasattr(self, "edt_cap_ext_block") else self.cfg.get("capture_ext_block", "")),
            "capture_mime_allow": (self.edt_cap_mime_allow.text().strip()
                                   if hasattr(self, "edt_cap_mime_allow") else self.cfg.get("capture_mime_allow", "")),
            "capture_size_min_mb": (float(self.spn_cap_size_min.value())
                                    if hasattr(self, "spn_cap_size_min") else float(self.cfg.get("capture_size_min_mb", 0) or 0)),
            "capture_size_max_mb": (float(self.spn_cap_size_max.value())
                                    if hasattr(self, "spn_cap_size_max") else float(self.cfg.get("capture_size_max_mb", 0) or 0)),
            "capture_url_include": (self.edt_cap_url_include.text().strip()
                                    if hasattr(self, "edt_cap_url_include") else self.cfg.get("capture_url_include", "")),
            "capture_url_exclude": (self.edt_cap_url_exclude.text().strip()
                                    if hasattr(self, "edt_cap_url_exclude") else self.cfg.get("capture_url_exclude", "")),
            # ---- v4.9.0 下载器推荐参数 ----
            "dl_fragment_concurrency": (int(self.spn_dl_frag_conc.value())
                                        if hasattr(self, "spn_dl_frag_conc") else int(self.cfg.get("dl_fragment_concurrency", core.DEFAULT_DOWNLOAD_PARAMS["dl_fragment_concurrency"]))),
            "dl_retry_count": (int(self.spn_dl_retries.value())
                               if hasattr(self, "spn_dl_retries") else int(self.cfg.get("dl_retry_count", core.DEFAULT_DOWNLOAD_PARAMS["dl_retry_count"]))),
            "dl_socket_timeout": (int(self.spn_dl_timeout.value())
                                  if hasattr(self, "spn_dl_timeout") else int(self.cfg.get("dl_socket_timeout", core.DEFAULT_DOWNLOAD_PARAMS["dl_socket_timeout"]))),
            "dl_retry_backoff_ms": (int(self.spn_dl_backoff.value())
                                    if hasattr(self, "spn_dl_backoff") else int(self.cfg.get("dl_retry_backoff_ms", core.DEFAULT_DOWNLOAD_PARAMS["dl_retry_backoff_ms"]))),
            "dl_parallel_connections": (int(self.spn_dl_conns.value())
                                        if hasattr(self, "spn_dl_conns") else int(self.cfg.get("dl_parallel_connections", core.DEFAULT_DOWNLOAD_PARAMS["dl_parallel_connections"]))),
            "dl_min_part_mb": (int(self.spn_dl_minpart.value())
                               if hasattr(self, "spn_dl_minpart") else int(self.cfg.get("dl_min_part_mb", core.DEFAULT_DOWNLOAD_PARAMS["dl_min_part_mb"]))),
            # ---- v5.1.0 后处理 / 限速调度 / 直播增强 / 无人值守 ----
            "global_rate_limit_kb": (int(self.spn_global_rate.value()) if hasattr(self, "spn_global_rate") else int(self.cfg.get("global_rate_limit_kb", 0) or 0)),
            "max_concurrent_tasks": (int(self.spn_max_conc.value()) if hasattr(self, "spn_max_conc") else int(self.cfg.get("max_concurrent_tasks", 1) or 1)),
            "auto_resume_failed": (bool(self.chk_auto_resume_failed.isChecked()) if hasattr(self, "chk_auto_resume_failed") else bool(self.cfg.get("auto_resume_failed", False))),
            "auto_resume_max": (int(self.spn_auto_resume_max.value()) if hasattr(self, "spn_auto_resume_max") else int(self.cfg.get("auto_resume_max", 3) or 3)),
            "post_container": (self.cmb_post_container.currentData() if hasattr(self, "cmb_post_container") else self.cfg.get("post_container", "keep")),
            "post_audio_only": (bool(self.chk_post_audio_only.isChecked()) if hasattr(self, "chk_post_audio_only") else bool(self.cfg.get("post_audio_only", False))),
            "post_video_codec": (self.cmb_post_vcodec.currentData() if hasattr(self, "cmb_post_vcodec") else self.cfg.get("post_video_codec", "keep")),
            "post_audio_codec": (self.cmb_post_acodec.currentData() if hasattr(self, "cmb_post_acodec") else self.cfg.get("post_audio_codec", "keep")),
            "post_audio_bitrate": (self.edt_post_abitrate.text().strip() if hasattr(self, "edt_post_abitrate") else self.cfg.get("post_audio_bitrate", "")),
            "burn_subtitles": (bool(self.chk_burn_subtitles.isChecked()) if hasattr(self, "chk_burn_subtitles") else bool(self.cfg.get("burn_subtitles", False))),
            "embed_subtitles": (bool(self.chk_embed_subtitles.isChecked()) if hasattr(self, "chk_embed_subtitles") else bool(self.cfg.get("embed_subtitles", False))),
            "embed_cover": (bool(self.chk_embed_cover.isChecked()) if hasattr(self, "chk_embed_cover") else bool(self.cfg.get("embed_cover", False))),
            "embed_metadata": (bool(self.chk_embed_metadata.isChecked()) if hasattr(self, "chk_embed_metadata") else bool(self.cfg.get("embed_metadata", False))),
            "bili_danmaku": (bool(self.chk_bili_danmaku.isChecked()) if hasattr(self, "chk_bili_danmaku") else bool(self.cfg.get("bili_danmaku", False))),
            "remove_source": (bool(self.chk_remove_source.isChecked()) if hasattr(self, "chk_remove_source") else bool(self.cfg.get("remove_source", False))),
            "live_merge_segments": (bool(self.chk_live_merge_segments.isChecked()) if hasattr(self, "chk_live_merge_segments") else bool(self.cfg.get("live_merge_segments", True))),
            "live_record_chat": (bool(self.chk_live_record_chat.isChecked()) if hasattr(self, "chk_live_record_chat") else bool(self.cfg.get("live_record_chat", True))),
            "live_replay_fallback": (bool(self.chk_live_replay_fallback.isChecked()) if hasattr(self, "chk_live_replay_fallback") else bool(self.cfg.get("live_replay_fallback", True))),
            "watch_enabled": (bool(self.chk_watch_enabled.isChecked()) if hasattr(self, "chk_watch_enabled") else bool(self.cfg.get("watch_enabled", False))),
            "watch_dirs": ([x.strip() for x in re.split(r"[;\n]+", self.edt_watch_dirs.text()) if x.strip()] if hasattr(self, "edt_watch_dirs") else list(self.cfg.get("watch_dirs") or [])),
            "schedule_enabled": (bool(self.chk_schedule_enabled.isChecked()) if hasattr(self, "chk_schedule_enabled") else bool(self.cfg.get("schedule_enabled", True))),
        }
        # 「恢复默认设置」也重置了网页视频/哔哩哔哩开关；若用户随后点「保存设置」，
        # 需要把这些跨页签的默认值一并写入，否则界面勾选状态与配置会不一致。
        if getattr(self, "_reset_browser_defaults_pending", False):
            try:
                raw["browser_capture"] = bool(self.chk_browser_capture.isChecked())
                raw["browser_edge"] = bool(self.chk_browser_edge.isChecked())
                raw["browser_chrome"] = bool(self.chk_browser_chrome.isChecked())
                raw["bili_capture"] = bool(self.chk_bili_capture.isChecked())
                if hasattr(self, "cmb_browser_reopen"):
                    raw["browser_auto_reopen"] = bool(self.cmb_browser_reopen.currentData())
            except Exception:
                pass
        if sel_lang != get_language() and (self.dl_running or getattr(self, "_link_queue", None)
                                           or getattr(self, "_link_paused", None)):
            QMessageBox.information(
                self, _i18n.pick(sel_lang, "正在下载", "Download in progress"),
                _i18n.pick(sel_lang, "请等待当前链接下载队列全部完成或取消后，再切换界面语言。",
                           "Wait for the link download queue to finish or be cleared before switching languages."))
            return
        errs = core.validate_config(raw, require_douyin=False)
        if errs:
            QMessageBox.critical(self, _i18n.pick(sel_lang, "设置有误", "Invalid settings"),
                                 "\n".join("· " + e for e in errs))
            return
        if raw["douyin_exe"] and not core._is_douyin_exe(raw["douyin_exe"]):
            QMessageBox.critical(self, _i18n.pick(sel_lang, "设置有误", "Invalid settings"),
                                 _i18n.pick(sel_lang, "抖音程序路径无效，应选择名为 douyin.exe 的文件。",
                                            "Invalid Douyin app path; select a file named douyin.exe."))
            return
        if raw["bili_exe"] and not core._is_bili_exe(raw["bili_exe"]):
            QMessageBox.critical(self, _i18n.pick(sel_lang, "设置有误", "Invalid settings"),
                                 _i18n.pick(sel_lang, "哔哩哔哩客户端路径无效，应选择名为 哔哩哔哩.exe 或 bilibili.exe 的文件。",
                                            "Invalid Bilibili app path; select a file named 哔哩哔哩.exe or bilibili.exe."))
            return
        old_cfg = dict(self.cfg)
        new_cfg = dict(old_cfg)
        new_cfg.update(raw)
        core.ensure_dirs(new_cfg)
        for key_dir, label_dir, label_en in (
                ("save_dir", "视频保存位置", "Video save folder"),
                ("link_dir", "链接下载位置", "Link download folder")):
            ok_d, detail_d = core._dir_writable(new_cfg[key_dir])
            if not ok_d:
                QMessageBox.critical(self, _i18n.pick(sel_lang, "目录不可写", "Folder not writable"),
                                     _i18n.pickf(sel_lang, "{label}无法写入：{detail}", "{label} is not writable: {detail}",
                                                 label=_i18n.pick(sel_lang, label_dir, label_en), detail=detail_d))
                return
        try:
            core.save_config(new_cfg)
        except Exception as e:
            QMessageBox.critical(self, _i18n.pick(sel_lang, "保存失败", "Save failed"),
                                 _i18n.pickf(sel_lang, "写入配置失败：{e}", "Could not write config: {e}", e=e))
            return
        self.cfg = new_cfg
        self._reset_browser_defaults_pending = False
        try:
            core.save_runtime_settings(new_cfg)
        except Exception:
            pass
        # 剪贴板识别开关被改动时，立即把当前剪贴板内容记为基线，避免把之前复制的旧链接当成新复制
        if (bool(old_cfg.get("clipboard_watch", True)) != bool(new_cfg.get("clipboard_watch", True))):
            try:
                self.last_clip = QApplication.clipboard().text() or ""
                self.clip_initialized = True
            except Exception:
                pass
        lang_changed = (sel_lang != get_language())
        if lang_changed:
            set_language(sel_lang)
            self._rebuild_ui_for_language()
        self._update_auto_label()
        self._update_bili_label()
        self.lbl_set_msg.setStyleSheet("color: #00a870;")
        has_bili_client = bool(new_cfg.get("bili_capture", True)) and core._is_bili_exe(new_cfg.get("bili_exe") or "")
        if not raw["douyin_exe"]:
            if core.selected_browsers(new_cfg) or has_bili_client:
                self.lbl_set_msg.setStyleSheet("color: #00a870;")
                self.lbl_set_msg.setText(T("✔ 设置已保存（未识别抖音程序，仍可使用哔哩哔哩客户端/网页视频保存）",
                                           "✔ Settings saved (Douyin not detected; Bilibili desktop / web video capture still works)"))
                self.set_msg(T("✔ 设置已保存：未识别抖音程序，仍可使用哔哩哔哩客户端或 Edge/Chrome 网页视频保存。",
                               "✔ Settings saved: Douyin was not detected, but Bilibili desktop or Edge/Chrome web video capture is still available."), ok=True)
            else:
                self.lbl_set_msg.setStyleSheet("color: #d97706;")
                self.lbl_set_msg.setText(T("设置已保存，但尚未识别到抖音或哔哩哔哩客户端，也没有可用浏览器；开启前请先识别程序或勾选浏览器。",
                                           "Settings saved, but neither Douyin nor the Bilibili app was detected and no browser is available; detect an app or select a browser before starting."))
                self.set_msg(T("设置已保存，但尚未识别到抖音或哔哩哔哩客户端：请到「设置」点「自动识别」，或在「网页视频」勾选浏览器。",
                               "Settings saved, but neither Douyin nor the Bilibili app was detected: click \"Auto-detect\" in Settings or select a browser under Web Video."), ok=False)
        else:
            self.lbl_set_msg.setStyleSheet("color: #00a870;")
            self.lbl_set_msg.setText(TF("✔ 设置已保存（{t}）", "✔ Settings saved ({t})", t=time.strftime("%H:%M:%S")))
        self._update_browser_labels()
        self.lbl_dl_dir.setText(TF("保存到：{p}", "Save to: {p}", p=self.cfg['link_dir']))
        self.refresh_saved()
        try:
            self.refresh_records()
        except Exception:
            pass

        running = core.snapshot(old_cfg)["running"]
        hard_keys = ("save_dir", "port", "use_watchdog", "douyin_exe", "bili_exe",
                     "browser_capture", "browser_edge", "browser_chrome", "browser_auto_reopen",
                     "client_auto_reopen", "bili_capture", "capture_mode", "proxy_mode")
        need_restart = any(old_cfg.get(k) != new_cfg.get(k) for k in hard_keys)
        need_worker_reload = any(old_cfg.get(k) != new_cfg.get(k)
                                 for k in ("link_format", "video_quality", "video_codec", "custom_format",
                                           "replace_old_on_upgrade", "live_record_minutes",
                                           "filename_template", "audio_langs", "subtitle_langs", "subtitle_mode",
                                           "download_sections", "live_from_start", "live_segment_minutes",
                                           "ad_filter_keywords", "site_filter_mode", "site_filter_list",
                                           "hls_custom_key", "hls_custom_iv",
                                           "dl_fragment_concurrency", "dl_retry_count", "dl_socket_timeout",
                                           "dl_retry_backoff_ms", "dl_parallel_connections", "dl_min_part_mb"))
        if running and need_restart:
            self.set_msg(T("设置已保存，正在按新设置重新启动自动保存…", "Settings saved; restarting auto-save with the new settings…"), ok=True)

            def restart_job(log):
                # 只重启后台保存服务与自动恢复组件；浏览器/客户端按各自的自动或手动重启设置处理
                return core.restart_capture_for_settings(old_cfg, new_cfg, log)

            self._run_busy(T("正在应用新设置…", "Applying new settings…"), restart_job)
        elif running and need_worker_reload:
            self.set_msg(T("设置已保存，正在应用新的保存任务选项…", "Settings saved; applying new save-worker options…"), ok=True)

            def reload_worker_job(log):
                snap_w = core.snapshot(new_cfg)
                had_worker = bool(snap_w.get("browser_worker_pids"))
                need_worker = (bool(new_cfg.get("browser_capture", True)) and bool(core.selected_browsers(new_cfg))) or \
                              (bool(new_cfg.get("bili_capture", True)) and core._is_bili_exe(new_cfg.get("bili_exe") or ""))
                if not had_worker and not need_worker:
                    return True, T("设置已保存，新的保存任务选项将在下次点「开启自动保存」时生效",
                                   "Settings saved; the new save-worker options will apply the next time \"Start auto-save\" is clicked")
                if had_worker:
                    core._kill_pids(snap_w["browser_worker_pids"], timeout=3.0)
                core._clear_bili_hb()
                time.sleep(0.3)
                up = core.worker_upstream_now(int(new_cfg.get("port", 8080)))
                ok_w, msg_w = core.start_browser_worker(new_cfg, up, log)
                if not ok_w:
                    return False, msg_w
                if new_cfg.get("bili_capture", True) and core._is_bili_exe(new_cfg.get("bili_exe") or ""):
                    ok_b, msg_b = core.ensure_bili_watcher(new_cfg, up, log)
                    if not ok_b:
                        return False, msg_b
                return True, T("设置已保存，新的保存任务选项已立即生效",
                               "Settings saved; the new save-worker options are now active")

            self._run_busy(T("正在应用新设置…", "Applying new settings…"), reload_worker_job)
        elif running:
            self.set_msg(T("✔ 设置已保存。剪贴板识别、退出行为等选项已即时生效。",
                           "✔ Settings saved. Clipboard detection, exit behavior and similar options are active now."), ok=True)
        else:
            if raw["douyin_exe"] or has_bili_client or core.selected_browsers(new_cfg):
                self.set_msg(T("✔ 设置已保存，下次点「开启自动保存」时生效。",
                               "✔ Settings saved; they take effect the next time you click \"Start auto-save\"."), ok=True)

    def reset_defaults(self):
        d = core.DEFAULT_CONFIG
        self.edt_save_dir.setText(d["save_dir"])
        self.edt_link_dir.setText(d["link_dir"])
        self.edt_douyin_exe.setText(d["douyin_exe"])
        self.edt_bili_exe.setText(d.get("bili_exe", ""))
        self.spn_port.setValue(int(d["port"]))
        self.chk_watchdog.setChecked(d["use_watchdog"])
        self.chk_clip.setChecked(d["clipboard_watch"])
        self.chk_restore.setChecked(d["restore_on_exit"])
        if hasattr(self, "chk_close_douyin"):
            self.chk_close_douyin.setChecked(bool(d.get("close_douyin_on_exit", True)))
        if hasattr(self, "chk_replace_old"):
            self.chk_replace_old.setChecked(bool(d.get("replace_old_on_upgrade", True)))
        # v4.0.0 高级抓取选项恢复默认
        try:
            if hasattr(self, "cmb_site_filter"):
                self.cmb_site_filter.setCurrentIndex(max(0, self.cmb_site_filter.findData(core._norm_site_filter_mode(d.get("site_filter_mode", "off")))))
            if hasattr(self, "edt_site_list"):
                self.edt_site_list.setText(", ".join(core.normalize_site_list(d.get("site_filter_list"))))
            if hasattr(self, "edt_filename_template"):
                self.edt_filename_template.setText(str(d.get("filename_template", "") or ""))
            if hasattr(self, "edt_audio_langs"):
                self.edt_audio_langs.setText(str(d.get("audio_langs", "") or ""))
            if hasattr(self, "edt_subtitle_langs"):
                self.edt_subtitle_langs.setText(str(d.get("subtitle_langs", "") or ""))
            if hasattr(self, "cmb_subtitle_mode"):
                self.cmb_subtitle_mode.setCurrentIndex(0 if core._norm_subtitle_mode(d.get("subtitle_mode", "sidecar")) == "sidecar" else 1)
            if hasattr(self, "edt_download_sections"):
                self.edt_download_sections.setText(str(d.get("download_sections", "") or ""))
            if hasattr(self, "chk_live_from_start"):
                self.chk_live_from_start.setChecked(bool(d.get("live_from_start", False)))
            if hasattr(self, "spn_live_segment"):
                self.spn_live_segment.setValue(int(d.get("live_segment_minutes", 0) or 0))
            if hasattr(self, "chk_link_playlist"):
                self.chk_link_playlist.setChecked(bool(d.get("link_playlist", False)))
            if hasattr(self, "edt_link_playlist_items"):
                self.edt_link_playlist_items.setText(str(d.get("link_playlist_items", "") or ""))
            if hasattr(self, "edt_ad_keywords"):
                self.edt_ad_keywords.setText(str(d.get("ad_filter_keywords", "") or ""))
            if hasattr(self, "edt_tls_passthrough"):
                self.edt_tls_passthrough.setText(str(d.get("tls_passthrough", "") or ""))
            if hasattr(self, "edt_hls_key"):
                self.edt_hls_key.setText(str(d.get("hls_custom_key", "") or ""))
            if hasattr(self, "edt_hls_iv"):
                self.edt_hls_iv.setText(str(d.get("hls_custom_iv", "") or ""))
            if hasattr(self, "edt_deep_sniff"):
                self.edt_deep_sniff.setText(str(d.get("deep_sniff_hosts", "") or ""))
            if hasattr(self, "cmb_sniff_queue"):
                self.cmb_sniff_queue.setCurrentIndex(max(0, self.cmb_sniff_queue.findData(
                    core._norm_sniff_queue_mode(d.get("sniff_queue_mode", "auto")))))
            if hasattr(self, "edt_cap_ext_allow"):
                self.edt_cap_ext_allow.setText(str(d.get("capture_ext_allow", "") or ""))
            if hasattr(self, "edt_cap_ext_block"):
                self.edt_cap_ext_block.setText(str(d.get("capture_ext_block", "") or ""))
            if hasattr(self, "edt_cap_mime_allow"):
                self.edt_cap_mime_allow.setText(str(d.get("capture_mime_allow", "") or ""))
            if hasattr(self, "spn_cap_size_min"):
                self.spn_cap_size_min.setValue(float(d.get("capture_size_min_mb", 0) or 0))
            if hasattr(self, "spn_cap_size_max"):
                self.spn_cap_size_max.setValue(float(d.get("capture_size_max_mb", 0) or 0))
            if hasattr(self, "edt_cap_url_include"):
                self.edt_cap_url_include.setText(str(d.get("capture_url_include", "") or ""))
            if hasattr(self, "edt_cap_url_exclude"):
                self.edt_cap_url_exclude.setText(str(d.get("capture_url_exclude", "") or ""))
            for _attr, _key, _lo, _hi in (("spn_dl_frag_conc", "dl_fragment_concurrency", 1, 16),
                                          ("spn_dl_retries", "dl_retry_count", 1, 12),
                                          ("spn_dl_timeout", "dl_socket_timeout", 5, 120),
                                          ("spn_dl_backoff", "dl_retry_backoff_ms", 200, 5000),
                                          ("spn_dl_conns", "dl_parallel_connections", 2, 8),
                                          ("spn_dl_minpart", "dl_min_part_mb", 1, 32)):
                _spn = getattr(self, _attr, None)
                if _spn is not None:
                    _spn.setValue(max(_lo, min(_hi, int(d.get(_key, core.DEFAULT_DOWNLOAD_PARAMS.get(_key, _lo))))))
        except Exception:
            pass
        if getattr(self, "_flag_checks", None):
            for _c in self._flag_checks.values():
                _c.setChecked(True)  # 功能开关默认全开
        if hasattr(self, "_sync_advanced_panel"):
            self._sync_advanced_panel()
        if hasattr(self, "cmb_language"):
            self.cmb_language.setCurrentIndex(0)
        self.cmb_fmt.setCurrentIndex(0)
        if hasattr(self, "cmb_quality"):
            self.cmb_quality.setCurrentIndex(max(0, self.cmb_quality.findData(
                core._fmt_policy.norm_quality(d.get("video_quality", "best")))))
        if hasattr(self, "cmb_codec"):
            self.cmb_codec.setCurrentIndex(max(0, self.cmb_codec.findData(
                core._fmt_policy.norm_codec(d.get("video_codec", "auto")))))
        if hasattr(self, "edt_custom_format"):
            self.edt_custom_format.setText(str(d.get("custom_format", "") or ""))
        if hasattr(self, "cmb_mode"):
            self.cmb_mode.setCurrentIndex(0)
        if hasattr(self, "cmb_proxy_mode"):
            self.cmb_proxy_mode.setCurrentIndex(max(0, self.cmb_proxy_mode.findData(
                core._norm_proxy_mode(d.get("proxy_mode", "smart")))))
        d_live = int(d.get("live_record_minutes", -1))
        if hasattr(self, "cmb_live"):
            if d_live < 0:
                live_sel = -1
            elif d_live == 0:
                live_sel = 0
            else:
                live_sel = -2
            self.cmb_live.setCurrentIndex(max(0, self.cmb_live.findData(live_sel)))
        if hasattr(self, "spn_live"):
            self.spn_live.setValue(max(1, min(180, d_live)) if d_live > 0 else 10)
        if hasattr(self, "_sync_live_limit_ui"):
            self._sync_live_limit_ui()
        if hasattr(self, "cmb_client_reopen"):
            idx_cli = self.cmb_client_reopen.findData(bool(d.get("client_auto_reopen", True)))
            self.cmb_client_reopen.blockSignals(True)
            try:
                self.cmb_client_reopen.setCurrentIndex(max(0, idx_cli))
            finally:
                self.cmb_client_reopen.blockSignals(False)
        try:
            if hasattr(self, "chk_browser_capture"):
                self.chk_browser_capture.setChecked(bool(d.get("browser_capture", True)))
                self.chk_browser_edge.setChecked(bool(d.get("browser_edge", True)))
                self.chk_browser_chrome.setChecked(bool(d.get("browser_chrome", True)))
                if hasattr(self, "chk_bili_capture"):
                    self.chk_bili_capture.setChecked(bool(d.get("bili_capture", True)))
                if hasattr(self, "cmb_browser_reopen"):
                    idx = self.cmb_browser_reopen.findData(bool(d.get("browser_auto_reopen", True)))
                    self.cmb_browser_reopen.setCurrentIndex(max(0, idx))
                self._sync_browser_checks()
                self._reset_browser_defaults_pending = True
        except Exception:
            pass
        self._update_auto_label()
        self._update_bili_label()
        self.lbl_set_msg.setStyleSheet("color: #d97706;")
        self.lbl_set_msg.setText(T("已填入默认值（还没有保存，点「保存设置」后生效；程序路径可点「自动识别」）",
                                   "Defaults filled in (not saved yet; click \"Save settings\" to apply; use \"Auto-detect\" for app paths)"))

    # ================================================================== 日志 / 后台事件
    def refresh_log(self, force=False):
        try:
            size = core.autolog_size()
        except Exception:
            size = 0
        if not force and size == self.last_log_size:
            if self.diag_dialog is not None and self.diag_dialog.isVisible() and self._last_log_text:
                self.diag_dialog.set_log_text(self._last_log_text)
            return
        self.last_log_size = size
        evs = core.read_autolog_tail(160)
        lines = [s for s in (core.translate_event(ev) for ev in evs) if s]
        if not lines:
            lines = [T("（暂无保存记录：开启自动保存并在抖音、哔哩哔哩客户端或浏览器里播放视频后，这里会实时显示）",
                       "(No capture records yet: start auto-save and play videos in Douyin, the Bilibili app or a browser — events appear here live)")]
        text = "\n".join(lines[-120:])
        self._last_log_text = text
        b_lines = []
        for ev in evs:
            if str(ev.get("event") or "").startswith("browser-"):
                s = core.translate_event(ev)
                if s:
                    b_lines.append(s)
        b_text = ("\n".join(b_lines[-100:]) if b_lines else
                  T("（暂无网页视频/哔哩哔哩保存记录：开启自动保存后，在 Edge/Chrome 里播放网页视频，或在哔哩哔哩电脑客户端里看视频，这里会显示识别与保存进度）",
                    "(No web video / Bilibili capture records yet: start auto-save and play web videos in Edge/Chrome or videos in the Bilibili desktop app — detection and progress appear here)"))
        self._last_browser_log_text = b_text
        if hasattr(self, "txt_browser_log") and self.txt_browser_log.toPlainText() != b_text:
            sb = self.txt_browser_log.verticalScrollBar()
            self.txt_browser_log.setPlainText(b_text)
            sb.setValue(sb.maximum())
        if self.diag_dialog is not None and self.diag_dialog.isVisible():
            self.diag_dialog.set_log_text(text)

    def _run_busy(self, label, fn, quiet=False):
        if self.busy:
            return False
        self.busy = True
        self._busy_quiet = bool(quiet)
        self.busy_text = label
        self._apply_snapshot(self.snap)

        def log(s):
            self.bridge.sig.emit("busy_log", str(s))

        def worker():
            try:
                ok, msg = fn(log)
            except Exception as e:
                ok, msg = False, f"{type(e).__name__}: {e}"
            self.bridge.sig.emit("busy_done", (bool(ok), str(msg)))

        threading.Thread(target=worker, daemon=True).start()
        return True

    def on_ui_event(self, kind, data):
        try:
            if kind == "record_thumb":
                self._on_record_thumb(data)
                return
            if kind == "busy_log":
                if get_language() == "zh":
                    self.set_msg(f"⏳ {self.busy_text}  {data}", ok=True)
                else:
                    self.set_msg(f"⏳ {self.busy_text}", ok=True)
            elif kind == "busy_done":
                ok, msg = data
                quiet = bool(getattr(self, "_busy_quiet", False))
                self._busy_quiet = False
                if get_language() == "en":
                    msg = core.localize_ui_message(str(msg), lang="en")
                self.busy = False
                self.busy_text = ""
                if ok:
                    self.set_msg("✔ " + msg, ok=True)
                else:
                    self.set_msg("✖ " + msg.split("\n")[0], ok=False)
                self.refresh_log(force=True)
                self._suppress_transition_msg = True
                try:
                    self._apply_snapshot(core.snapshot(self.cfg))
                finally:
                    self._suppress_transition_msg = False
                try:
                    # 端口被占用时 start_capture 会自动换端口并写回配置，设置页端口框要同步显示新端口
                    if hasattr(self, "spn_port"):
                        self.spn_port.setValue(int(self.cfg.get("port", 8080)))
                except Exception:
                    pass
                self.refresh_saved()
                try:
                    self.refresh_records()
                except Exception:
                    pass
                if not ok and not quiet:
                    QMessageBox.critical(self, T("操作失败", "Operation failed"), msg)
            elif kind == "dl_line":
                job, line = data
                if job == self.dl_job and not line.startswith("FILE:"):
                    self.txt_dl.append(line)
            elif kind == "dl_progress":
                job, pct = data
                if job == self.dl_job and self.dl_running:
                    try:
                        pct = max(0.0, min(100.0, float(pct)))
                    except Exception:
                        return
                    # B站等站点会分别下载视频流和音频流，第二条流从 0% 重新开始；进度条只增不减。
                    # 单条流到 100% 时另一条流可能还没下完，所以下载期间最高显示 99%，完成后再显示 100%。
                    if pct >= 100.0:
                        pct = 99.0
                    if pct <= getattr(self, "dl_pct", 0.0):
                        return
                    self.dl_pct = pct
                    self.pb.setValue(int(pct))
                    self.lbl_dl.setText(TF("正在下载… {pct:.1f}%", "Downloading… {pct:.1f}%", pct=pct))
                    self.lbl_dl.setStyleSheet("color:#6b7280;")
                    act = getattr(self, "_link_active", None) or {}
                    self._task_upsert_safe(act.get("task_id") or "", status="downloading",
                                           progress=max(1.0, min(99.0, pct)), updated=time.time())
            elif kind == "dl_done":
                job, ok, msg, path = data
                if job != self.dl_job:
                    return
                self.dl_running = False
                act = getattr(self, "_link_active", None) or {}
                tid = act.get("task_id") or ""
                now = time.time()
                if ok:
                    self._task_upsert_safe(tid, status="saved", progress=100, file=str(path or ""),
                                           title=os.path.basename(str(path or "")) or (act.get("url") or ""),
                                           bytes=(os.path.getsize(path) if path and os.path.isfile(path) else 0),
                                           finished=now, updated=now, err="", why="", detail="下载完成")
                elif msg in ("已取消", "Cancelled"):
                    self._task_upsert_safe(tid, status="cancelled", err="已取消下载", why="已取消下载",
                                           finished=now, updated=now)
                else:
                    self._task_upsert_safe(tid, status="failed", err=str(msg or "下载失败")[:500],
                                           finished=now, updated=now)
                self.btn_dl.setEnabled(True)
                self.btn_dl_cancel.setEnabled(False)
                try:
                    self._link_active = None
                    self._update_link_queue_ui()
                except Exception:
                    pass
                try:
                    # 当前完成/失败后，自动开始队列里的下一条
                    self._link_pump()
                except Exception:
                    pass
                if ok:
                    self.pb.setValue(100)
                    self.lbl_dl.setText(T("✔ 下载完成", "✔ Download complete"))
                    self.lbl_dl.setStyleSheet("color:#00a870;")
                    self.txt_dl.append(TF("✔ 下载完成：{p}", "✔ Download complete: {p}", p=path))
                    self._show_notification(
                        T("链接下载完成", "Link download complete"),
                        TF("{name} 已保存\n{p}", "{name} saved\n{p}",
                           name=os.path.basename(str(path or "")) or str(path or ""), p=path),
                        "info")
                elif msg in ("已取消", "Cancelled"):
                    self.lbl_dl.setText(T("已取消", "Cancelled"))
                    self.lbl_dl.setStyleSheet("color:#d97706;")
                    self.txt_dl.append(T("已取消下载", "Download cancelled"))
                else:
                    self.lbl_dl.setText(T("✖ 下载失败", "✖ Download failed"))
                    self.lbl_dl.setStyleSheet("color:#e5484d;")
                    self.txt_dl.append(T("✖ 下载失败：", "✖ Download failed: ") + str(msg))
                    self._show_notification(
                        T("链接下载失败", "Link download failed"),
                        TF("{name}：{msg}", "{name}: {msg}",
                           name=os.path.basename(str(getattr(self, "dl_last_url", "") or "")) or T("任务", "Task"),
                           msg=str(msg)[:200]),
                        "warn")
                    # 失败后允许复制同一个抖音链接再次自动重试（之前 handled 集合会永久拦住）
                    try:
                        if getattr(self, "dl_last_url", "") in self.clip_handled:
                            self.clip_handled.discard(self.dl_last_url)
                    except Exception:
                        pass
        except Exception:
            pass

    def _maybe_refresh_upstream(self, snap):
        """运行中检测到系统代理状态变化（开启/关闭/切端口）时，后台静默切换保存服务上游。"""
        try:
            if self.busy or self.smoke or not snap.get("running"):
                return
            if not core.upstream_needs_refresh(self.cfg, snap):
                return
            port = int(self.cfg.get("port", 8080))
            sig = ((snap.get("upstream") or {}).get("url") or "",
                   core.active_mitm_upstream(port) or "")
            skip = getattr(self, "_upstream_refresh_skip", None) or {}
            if skip.get("sig") == sig and time.time() - float(skip.get("ts") or 0) < 30.0:
                return
            self._upstream_refresh_skip = {"sig": sig, "ts": time.time()}
            self._run_busy(
                T("检测到网络代理变化，正在自动切换…", "Network proxy changed; switching…"),
                lambda log: core.refresh_capture_upstream(self.cfg, log),
                quiet=True,
            )
        except Exception:
            pass

    def _service_large_confirm_requests(self):
        """处理下载 worker 发来的大文件确认请求（>1GB 时弹窗询问是否继续下载）。"""
        if getattr(self, "_large_confirm_busy", False):
            return
        try:
            root = _download_confirm.confirm_dir()
            _download_confirm.cleanup_stale_answers(root)
            pending = _download_confirm.pending_requests(root)
        except Exception:
            return
        if not pending:
            return
        self._large_confirm_busy = True
        try:
            seen = getattr(self, "_large_confirm_seen", None)
            if seen is None:
                seen = set()
                self._large_confirm_seen = seen
            for path, req in pending:
                rid = str(req.get("id") or path)
                if rid in seen:
                    continue
                seen.add(rid)
                if len(seen) > 300:
                    self._large_confirm_seen = set(list(seen)[-150:])
                try:
                    size = int(req.get("bytes") or 0)
                except Exception:
                    size = 0
                size_text = str(req.get("size_text") or "") or _download_confirm.format_size(size)
                title = str(req.get("title") or "").strip()
                site = str(req.get("site") or "").strip()
                body = TF("检测到下载文件约 {s}，超过 1 GB。\n\n是否继续下载？",
                          "The download is about {s}, larger than 1 GB.\n\nContinue downloading?",
                          s=size_text)
                details = []
                if title:
                    details.append(TF("标题：{v}", "Title: {v}", v=title[:120]))
                if site:
                    details.append(TF("站点：{v}", "Site: {v}", v=site[:60]))
                if details:
                    body += "\n\n" + "\n".join(details)
                msg = QMessageBox(self)
                try:
                    msg.setWindowFlag(Qt.WindowStaysOnTopHint, True)
                except Exception:
                    pass
                msg.setIcon(QMessageBox.Question)
                msg.setWindowTitle(T("大文件下载确认", "Large Download Confirmation"))
                msg.setText(body)
                msg.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
                msg.setDefaultButton(QMessageBox.No)
                try:
                    msg.button(QMessageBox.Yes).setText(T("继续下载", "Download"))
                    msg.button(QMessageBox.No).setText(T("取消下载", "Cancel"))
                except Exception:
                    pass
                gone = {"v": False}
                watch = QTimer(msg)
                watch.setInterval(700)

                def _close_if_request_gone(_msg=msg, _path=path, _gone=gone):
                    try:
                        if not os.path.exists(_path):
                            _gone["v"] = True
                            _msg.reject()
                    except Exception:
                        pass

                watch.timeout.connect(_close_if_request_gone)
                watch.start()
                try:
                    ret = msg.exec()
                finally:
                    watch.stop()
                    try:
                        watch.deleteLater()
                    except Exception:
                        pass
                if gone["v"]:
                    # worker 已超时/取消并收回请求：不要再写无效应答，避免留下无主 ans 文件
                    break
                _download_confirm.write_answer(root, path, ret == QMessageBox.Yes)
                break  # 每次轮询处理一个请求；其余请求下一轮再问，避免连续弹窗卡住界面
        finally:
            self._large_confirm_busy = False

    def _history_file_sig_now(self):
        try:
            st = os.stat(core.HISTORY_FILE)
            return (st.st_mtime_ns, st.st_size)
        except Exception:
            return (0, 0)

    # ================================================================== 桌面通知（v4.7.0）
    def _ensure_tray(self):
        if self._tray is not None:
            return self._tray
        try:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                return None
            icon = self.windowIcon()
            if icon.isNull():
                icon = QApplication.windowIcon()
            tray = QSystemTrayIcon(icon, self)
            tray.setToolTip(T("缓存视频抓取软件", "Video Cache Grabber"))
            menu = QMenu(self)
            act_show = menu.addAction(T("显示主窗口", "Show main window"))
            act_show.triggered.connect(self._show_from_tray)
            menu.addSeparator()
            act_quit = menu.addAction(T("退出", "Quit"))
            act_quit.triggered.connect(self.close)
            tray.setContextMenu(menu)
            tray.activated.connect(self._on_tray_activated)
            tray.show()
            self._tray = tray
            self._tray_menu = menu
            return tray
        except Exception:
            return None

    def _show_from_tray(self):
        try:
            self.showNormal()
            self.raise_()
            self.activateWindow()
        except Exception:
            pass

    def _on_tray_activated(self, reason):
        try:
            if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
                self._show_from_tray()
        except Exception:
            pass

    def _show_notification(self, title, body, level="info"):
        if self.smoke:
            return
        try:
            if not core.feature_on(self.cfg, "desktop_notifications"):
                return
            title = str(title or "").strip()
            body = str(body or "").strip()
            if not title and not body:
                return
            sig = (title, body)
            now = time.time()
            recent = getattr(self, "_notify_recent", None)
            if recent is None:
                recent = {}
                self._notify_recent = recent
            if now - float(recent.get(sig, 0) or 0) < 2.5:
                return
            recent[sig] = now
            if len(recent) > 60:
                for k, t in list(recent.items()):
                    if now - float(t or 0) > 60.0:
                        recent.pop(k, None)
            tray = self._ensure_tray()
            if tray is None:
                return
            lv = str(level or "info").lower()
            if lv in ("warn", "warning"):
                icon = QSystemTrayIcon.Warning
            else:
                icon = QSystemTrayIcon.Information
            tray.showMessage(title[:90], body[:300], icon, 6000)
        except Exception:
            pass

    def _poll_notifications(self):
        if self.smoke:
            return
        try:
            if not core.feature_on(self.cfg, "desktop_notifications"):
                self._notify_pos = core.autolog_size()
                return
            size = core.autolog_size()
            if size < int(self._notify_pos or 0):
                self._notify_pos = 0
            if size == int(self._notify_pos or 0):
                return
            new_pos, events = core.read_autolog_since(self._notify_pos)
            self._notify_pos = int(new_pos or 0)
            lang = get_language() or "zh"
            shown = 0
            # 一轮最多弹 4 条，避免首次开启或批量完成时通知风暴
            for ev in events or []:
                if shown >= 4:
                    break
                n = core.notification_for_event(ev, lang)
                if not n:
                    continue
                self._show_notification(n.get("title") or "", n.get("body") or "", n.get("level") or "info")
                shown += 1
        except Exception:
            pass

    def poll_status(self):
        if self.smoke:
            return
        try:
            self._service_large_confirm_requests()
        except Exception:
            pass
        if not self.busy:
            try:
                snap = core.snapshot(self.cfg)
                self._apply_snapshot(snap)
                self._maybe_refresh_upstream(snap)
            except Exception:
                pass
        try:
            self.refresh_log(force=False)
        except Exception:
            pass
        try:
            self._poll_notifications()
        except Exception:
            pass
        try:
            items = core.list_saved_videos(self.cfg["save_dir"], 1)
            sig = (len(items), items[0]["mtime"] if items else 0, items[0]["name"] if items else "")
            if sig != self._saved_sig:
                self._saved_sig = sig
                self.refresh_saved()
        except Exception:
            pass
        try:
            # 停留在「识别记录」页时，后台有新记录写入就自动刷新（不打断当前筛选）
            if (hasattr(self, "tabs") and self.tabs.currentWidget() is getattr(self, "page_records", None)
                    and core.feature_on(self.cfg, "capture_history")):
                cur_sig = self._history_file_sig_now()
                if cur_sig != getattr(self, "_rec_file_sig", None):
                    self.refresh_records()
            if (hasattr(self, "tabs") and self.tabs.currentWidget() is getattr(self, "page_tasks", None)
                    and self._task_store_enabled()):
                if self._task_file_sig_now() != getattr(self, "_task_file_sig", None):
                    self.refresh_tasks()
        except Exception:
            pass

    def clip_tick(self):
        try:
            if not self.clip_initialized:
                self.clip_initialized = True
                try:
                    self.last_clip = QApplication.clipboard().text() or ""
                except Exception:
                    self.last_clip = ""
            elif core.clipboard_suppressed():
                # 内部采集/恢复标签页 URL 期间不响应剪贴板，避免把内部 Ctrl+C 当成用户复制链接
                pass
            elif not self.cfg.get("clipboard_watch", True):
                # 关闭剪贴板识别期间仍同步当前剪贴板，避免重新开启时把之前复制的旧链接当成新复制的自动下载
                try:
                    self.last_clip = QApplication.clipboard().text() or ""
                except Exception:
                    pass
            elif not self.busy:
                try:
                    txt = QApplication.clipboard().text() or ""
                except Exception:
                    txt = ""
                if txt and txt != self.last_clip:
                    self.last_clip = txt
                    u = core.extract_douyin_url(txt)
                    if u and u not in self.clip_handled and u not in self._link_known_urls():
                        self.clip_handled.add(u)
                        if len(self.clip_handled) > 80:
                            self.clip_handled.clear()
                        self.tabs.setCurrentWidget(self.page_link)
                        self.start_download(url=u)
        except Exception:
            pass

    # ================================================================== 关闭
    def closeEvent(self, event):
        # v5.1.0：可选关闭后驻留托盘，继续定时任务/目录监控/开播监控（托盘菜单「退出程序」才真正退出）
        try:
            if (not getattr(self, "_closing", False) and not getattr(self, "_really_quit", False)
                    and self.cfg.get("keep_monitor_in_tray") and not self.smoke
                    and QSystemTrayIcon.isSystemTrayAvailable()):
                if self._setup_tray():
                    self.hide()
                    event.ignore()
                    return
        except Exception:
            pass
        if self.busy:
            r = QMessageBox.question(self, T("正在处理中", "Working"),
                                     T("后台任务还在进行中，确定要退出吗？", "A background task is still running. Exit anyway?"),
                                     QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if r != QMessageBox.Yes:
                event.ignore()
                return
        # 退出后禁止后台线程再拉起新的 worker/下载/客户端进程，避免关闭瞬间又留下残留进程
        try:
            self._closing = True
        except Exception:
            pass
        try:
            core.begin_shutdown()
        except Exception:
            pass
        # 先清空等待中的链接队列，避免当前任务取消后又自动开始下一条；并把这些任务在任务中心标记为已取消
        try:
            _now_close = time.time()
            for it in list(getattr(self, "_link_queue", []) or []):
                (it.get("cancel") or threading.Event()).set()
                self._task_upsert_safe(it.get("task_id") or "", status="cancelled", err="应用已退出",
                                       why="应用已退出", finished=_now_close, updated=_now_close)
            for it in list((getattr(self, "_link_paused", {}) or {}).values()):
                (it.get("cancel") or threading.Event()).set()
                self._task_upsert_safe(it.get("task_id") or "", status="cancelled", err="应用已退出",
                                       why="应用已退出", finished=_now_close, updated=_now_close)
            _act_close = getattr(self, "_link_active", None)
            if _act_close:
                self._task_upsert_safe(_act_close.get("task_id") or "", status="cancelled", err="应用已退出",
                                       why="应用已退出", finished=_now_close, updated=_now_close)
            self._link_queue = []
            self._link_paused = {}
        except Exception:
            pass
        if self.dl_running and self.dl_cancel:
            self.dl_cancel.set()
            proc = self.dl_proc_holder.get("proc")
            if proc is not None:
                try:
                    core.terminate_process_tree(proc, timeout=3.0)
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
        exit_errors = []
        # 无论是否保留后台自动保存，都不应留下下载器/证书/curl/自检等短生命周期子进程
        try:
            core.cleanup_tracked_processes(kinds=("transient", "download"))
        except Exception as e:
            exit_errors.append(f"清理短生命周期子进程失败：{e}")
        if self.diag_dialog is not None:
            try:
                self.diag_dialog.close()
            except Exception:
                pass
        if self.cfg.get("restore_on_exit", True):
            need = True
            try:
                snap = core.snapshot(self.cfg)
                need = core.background_shutdown_needed(snap)
            except Exception as e:
                exit_errors.append(f"退出快照失败：{e}")
            if need:
                try:
                    self.hide()
                    QApplication.processEvents()
                    ok, msg = core.stop_capture(self.cfg, close_douyin_on_exit=bool(self.cfg.get("close_douyin_on_exit", True)))
                    if not ok and msg:
                        exit_errors.append(str(msg))
                except Exception as e:
                    exit_errors.append(f"停止自动保存失败：{e}")
            # 无论 stop_capture 是否抛错/部分失败，退出前再做一次强制兜底，
            # 确保本软件的后台守卫、worker（含其 yt-dlp/ffmpeg 子进程）和监听端口不残留。
            try:
                remaining, busy_ports = core.cleanup_background_processes(self.cfg)
                if remaining or busy_ports:
                    exit_errors.append(f"退出清理后仍有残留：进程 {remaining}，端口 {busy_ports}")
            except Exception as e:
                exit_errors.append(f"退出强制清理失败：{e}")
        if getattr(self, "_tray", None) is not None:
            try:
                self._tray.hide()
            except Exception:
                pass
        if exit_errors:
            self._last_exit_errors = list(exit_errors)
            try:
                os.makedirs(core.LOGS_DIR, exist_ok=True)
                with open(os.path.join(core.LOGS_DIR, "shutdown.log"), "a", encoding="utf-8") as f:
                    f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] " + "；".join(exit_errors) + "\n")
            except Exception:
                pass
        event.accept()


def run_smoke(win):
    out = os.environ.get("DY_SMOKE_OUT") or os.path.join(core.DATA_DIR, "smoke_result.txt")
    try:
        for i in range(win.tabs.count()):
            win.tabs.setCurrentIndex(i)
            QApplication.processEvents()
        win.tabs.setCurrentIndex(0)
        win.refresh_saved()
        win.refresh_log(force=True)
        win.open_diag()
        QApplication.processEvents()
        win.diag_dialog.run_selfcheck()
        QApplication.processEvents()
    except Exception:
        try:
            with open(out, "w", encoding="utf-8") as f:
                f.write("SMOKE_FAIL\n" + traceback.format_exc())
        except Exception:
            pass
        QApplication.quit()
        return

    def finish():
        try:
            diag = win.diag_dialog.txt_diag.toPlainText().strip()
            result = (f"SMOKE_OK tabs={win.tabs.count()} state={win.snap.get('state')} "
                      f"diag_lines={len(diag.splitlines())} exe={win.cfg.get('douyin_exe')}")
            with open(out, "w", encoding="utf-8") as f:
                f.write(result)
        except Exception:
            try:
                with open(out, "w", encoding="utf-8") as f:
                    f.write("SMOKE_FAIL\n" + traceback.format_exc())
            except Exception:
                pass
        QApplication.quit()

    if os.environ.get("DY_SMOKE_DOWNLOAD"):
        url = os.environ.get("DY_SMOKE_DOWNLOAD")
        state = {"done": False, "res": (False, "timeout", ""), "t0": time.time()}

        log_path = out + ".log"

        def dlog(s):
            try:
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(f"[{time.strftime('%H:%M:%S')}] {s}\n")
            except Exception:
                pass

        def dl_worker():
            try:
                dlog(f"worker start url={url} cfg_link_dir={win.cfg.get('link_dir')}")
                state["res"] = core.run_link_download(url, dict(win.cfg), on_line=dlog,
                                                      on_progress=lambda p: None)
                dlog("worker done " + repr(state["res"]))
            except Exception as e:
                state["res"] = (False, f"{type(e).__name__}: {e}", "")
                dlog("worker exception " + traceback.format_exc())
            state["done"] = True

        threading.Thread(target=dl_worker, daemon=True).start()
        timer = QTimer(win)
        timer.setInterval(300)

        def tick_dl():
            if state["done"] or time.time() - state["t0"] > 90:
                timer.stop()
                ok, msg, path = state["res"]
                sz = os.path.getsize(path) if path and os.path.isfile(path) else 0
                with open(out, "w", encoding="utf-8") as f:
                    f.write(("SMOKE_DOWNLOAD_OK " if (ok and sz > 100000) else "SMOKE_DOWNLOAD_FAIL ")
                            + json.dumps({"ok": ok, "msg": msg, "size": sz}, ensure_ascii=False))
                QApplication.quit()

        timer.timeout.connect(tick_dl)
        timer.start()
        return

    if os.environ.get("DY_SMOKE_CAPTURE") == "1":
        try:
            win.diag_dialog.close()
        except Exception:
            pass
        win.tabs.setCurrentIndex(0)
        st = {"stage": "starting", "t0": time.time(), "started": False, "stopped": False,
              "snap1": {}, "snap2": {}, "err": ""}
        try:
            win.on_toggle()
        except Exception:
            st["err"] = traceback.format_exc()
            st["stage"] = "done"
        timer = QTimer(win)
        timer.setInterval(250)

        def tick():
            try:
                if st["stage"] == "starting":
                    if time.time() - st["t0"] > 95:
                        st["err"] = "start timeout: " + win.msg_text
                        st["stage"] = "done"
                    elif not win.busy:
                        s1 = core.snapshot(win.cfg)
                        st["snap1"] = {k: s1.get(k) for k in ("state", "running", "port", "watchdog",
                                                              "douyin_proxied", "browser_worker",
                                                              "browser_proxied", "browsers", "upstream",
                                                              "proxy_risky", "proxy_external")}
                        st["started"] = bool(s1.get("state") == "on" and s1.get("running"))
                        st["stage"] = "stopping"
                        st["t0"] = time.time()
                        win.on_toggle()
                elif st["stage"] == "stopping":
                    if time.time() - st["t0"] > 85:
                        st["err"] = "stop timeout: " + win.msg_text
                        st["stage"] = "done"
                    elif not win.busy:
                        s2 = core.snapshot(win.cfg)
                        st["snap2"] = {k: s2.get(k) for k in ("state", "running", "watchdog",
                                                              "douyin_proxied", "browser_proxied",
                                                              "browser_worker", "proxy_risky",
                                                              "proxy_external")}
                        st["stopped"] = bool(s2.get("state") == "off" and s2.get("douyin_proxied") == 0
                                             and s2.get("browser_proxied") == 0
                                             and not s2.get("browser_worker")
                                             and not s2.get("proxy_risky"))
                        st["stage"] = "done"
                if st["stage"] == "done":
                    timer.stop()
                    ok = st["started"] and st["stopped"] and not st["err"]
                    result = (("SMOKE_CAPTURE_OK " if ok else "SMOKE_CAPTURE_FAIL ")
                              + json.dumps(st, ensure_ascii=False))
                    try:
                        with open(out, "w", encoding="utf-8") as f:
                            f.write(result)
                    except Exception:
                        pass
                    QApplication.quit()
            except Exception:
                st["err"] = traceback.format_exc()
                st["stage"] = "done"

        timer.timeout.connect(tick)
        timer.start()
        return

    # 等待「检查与日志」自检真正跑完再写结果（原来固定 1.8 秒，只拿到“正在自检”一行）
    wait_t0 = time.time()
    wait_timer = QTimer(win)
    wait_timer.setInterval(200)

    def tick_smoke():
        try:
            txt = win.diag_dialog.txt_diag.toPlainText() if win.diag_dialog is not None else ""
            done_tags = ("[正常]", "[异常]", "[警告]", "[OK]", "[ERROR]", "[WARN]")
            done = any(tag in txt for tag in done_tags) and "正在自检" not in txt and "Running checks…" not in txt
            if done or time.time() - wait_t0 > 25.0:
                wait_timer.stop()
                finish()
        except Exception:
            wait_timer.stop()
            finish()

    wait_timer.timeout.connect(tick_smoke)
    wait_timer.start()
    return


def main():
    smoke = "--smoke" in sys.argv
    try:
        core.reset_shutdown()
    except Exception:
        pass
    app = QApplication(sys.argv)
    try:
        set_language(core.load_config().get("language", "zh"))
    except Exception:
        set_language("zh")
    app.setFont(QFont(T("Microsoft YaHei UI", "Segoe UI"), 10))
    app.setStyleSheet(QSS)

    mutex_handle = None
    if not smoke and "--allow-multi" not in sys.argv:
        try:
            mutex_handle = ctypes.windll.kernel32.CreateMutexW(None, False, "DouyinVideoHelper_SingleInstance_v2")
            app._single_instance_mutex = mutex_handle  # 持有句柄直到进程退出，防止单实例互斥体被回收
            if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
                QMessageBox.information(None, app_title(), T("缓存视频抓取软件已经在运行了，请在任务栏中切换过去。",
                                                            "Cache Video Capture is already running. Switch to it from the taskbar."))
                return 0
        except Exception:
            pass

    win = MainWindow(smoke=smoke)
    screen = app.primaryScreen()
    if screen is not None:
        geo = screen.availableGeometry()
        win.move(geo.center().x() - win.width() // 2, max(geo.top(), geo.center().y() - win.height() // 2 - 10))
    win.show()
    if smoke:
        QTimer.singleShot(300, lambda: run_smoke(win))
    rc = app.exec()
    try:
        if smoke and win.diag_dialog is not None:
            win.diag_dialog.close()
    except Exception:
        pass
    return rc


if __name__ == "__main__":
    sys.exit(main())
