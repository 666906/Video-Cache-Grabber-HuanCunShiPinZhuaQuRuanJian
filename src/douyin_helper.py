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

六个页签：
  · 自动保存：一键开启 / 停止、「客户端自动保存」与「网页视频」两栏独立开关、深度嗅探
  · 链接下载：粘贴链接 / 自动识别剪贴板抖音链接，无水印原片/单文件 MP4 直下；支持把链接解析成「视频 / 音频 / 背景音乐 / 图片」四列表分别下载
  · 下载记录：统一展示任务、下载记录、已保存视频与保存日志，并标明下载方式
  · 定时任务：总开关、新建 / 停用 / 删除定时下载计划
  · 帮助：全功能说明与 FAQ
  · 设置：视频保存位置、链接下载位置、客户端程序、服务端口、自动恢复、功能开关等
检查与日志收进「检查与日志」弹窗。

设计约束：
  · 绝不修改系统代理（只给抖音/浏览器进程加独立网络参数；Hiddify 等外部代理保留不动）
  · 不写任何开机自启
  · 退出软件默认停止保存服务并把抖音与浏览器恢复为普通联网
"""
import ctypes
import html
import json
import os
import re
import sys
import threading
import time
import traceback
import urllib.parse

from PySide6.QtCore import Qt, QTimer, QObject, Signal, QUrl, QRect, QPoint, QSize, QItemSelectionModel
from PySide6.QtGui import QFont, QIcon, QDesktopServices, QPalette, QColor, QPixmap
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QLayout, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QPushButton, QFrame, QTabWidget, QTreeWidget, QTreeWidgetItem, QHeaderView, QTextEdit, QTextBrowser,
    QLineEdit, QProgressBar, QCheckBox, QComboBox, QSpinBox, QFileDialog, QMessageBox,
    QAbstractItemView, QScrollArea, QSizePolicy, QDialog, QListWidget, QListWidgetItem,
    QSystemTrayIcon, QMenu, QPlainTextEdit, QDoubleSpinBox, QStyle, QSplitter,
    QStyledItemDelegate, QStyleOptionViewItem,
)

import app_core as core
import download_center as _hub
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


# 链接媒体列表（v6.0.10）：参照 AriaNg / qBittorrent 等开源下载管理器的列模型，
# 在保留“勾选 + 标题”列表交互的同时，追加可见的「状态」「进度」两列（由委托绘制，
# item.text() 仍保持原标题，兼容既有选择/预览/测试逻辑）。
_LINK_ROW_STATUS_ROLE = Qt.UserRole + 31
_LINK_ROW_STATUS_KEY_ROLE = Qt.UserRole + 32
_LINK_ROW_COLOR_ROLE = Qt.UserRole + 33
_LINK_ROW_PROGRESS_ROLE = Qt.UserRole + 34

# v6.0.11：统一下载记录、链接媒体列表、链接队列与链接下载状态栏的状态显示风格。
# 所有状态一律使用纯文字 + 同一套语义色，不再在状态前加 ✔/✖/⏳/⏸/▶ 等符号。
_STATUS_COLORS = {
    "active": "#2563eb",
    "downloading": "#2563eb",
    "recording": "#2563eb",
    "pending": "#d97706",
    "queued": "#d97706",
    "waiting": "#d97706",
    "paused": "#d97706",
    "saved": "#00a870",
    "success": "#00a870",
    "failed": "#dc2626",
    "cancelled": "#6b7280",
    "skipped": "#6b7280",
    "not_started": "#6b7280",
}
_STATUS_DECOR_RE = re.compile(r"^\s*[\u2714\u2713\u2716\u2718\u2717\u2715\u274c\u2705\u23f3\u23f8\u25b6\u25ba\U0001f50d]+\s*")


def _strip_status_decor(text):
    """去掉状态/反馈文案开头的勾、叉、沙漏、暂停等装饰符号，保持列表风格统一。"""
    s = str(text or "").strip()
    return _STATUS_DECOR_RE.sub("", s).strip()


def _status_color(key, default="#6b7280"):
    return _STATUS_COLORS.get(str(key or ""), default)


class _LinkMediaDelegate(QStyledItemDelegate):
    STATUS_W = 78
    PROGRESS_W = 46

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        full = QRect(option.rect)
        reserve = self.STATUS_W + self.PROGRESS_W + 8
        txt_opt = QStyleOptionViewItem(opt)
        txt_opt.rect = QRect(full.left(), full.top(), max(24, full.width() - reserve), full.height())
        super().paint(painter, txt_opt, index)
        try:
            st = str(index.data(_LINK_ROW_STATUS_ROLE) or "")
            if not st:
                return
            col = str(index.data(_LINK_ROW_COLOR_ROLE) or "#6b7280")
            pg = str(index.data(_LINK_ROW_PROGRESS_ROLE) or "-")
            painter.save()
            painter.setFont(painter.font())
            sg = QRect(full.right() - reserve + 4, full.top(), self.STATUS_W, full.height())
            pr = QRect(full.right() - self.PROGRESS_W, full.top(), self.PROGRESS_W - 2, full.height())
            painter.setPen(QColor(col))
            painter.drawText(sg, Qt.AlignVCenter | Qt.AlignRight, st)
            painter.setPen(QColor("#6b7280"))
            painter.drawText(pr, Qt.AlignVCenter | Qt.AlignRight, pg)
            painter.restore()
        except Exception:
            pass

    def sizeHint(self, option, index):
        sz = super().sizeHint(option, index)
        try:
            if sz.height() < 26:
                sz.setHeight(26)
        except Exception:
            pass
        return sz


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
QLabel#helpSectionDesc { font-size: 12px; color: #6b7280; }
QLabel#helpName { font-size: 13px; font-weight: 600; color: #1f2937; }
QLabel#helpText { font-size: 12px; color: #5b6472; }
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
def queue_resume_pending_hint(ps):
    """把待办统计转成「继续保存队列」提示后缀，区分可立即补存与需先开客户端自动保存的待办。"""
    try:
        ps = ps if isinstance(ps, dict) else {}
        total = int(ps.get("total") or 0)
        eligible = int(ps.get("eligible", total) or 0)
        blocked = int(ps.get("blocked_client", max(0, total - eligible)) or 0)
        er = int(ps.get("eligible_needs_refresh", ps.get("needs_refresh", 0)) or 0)
    except Exception:
        return "", ""
    if total <= 0:
        return "", ""
    cn_parts, en_parts = [], []
    if eligible > 0:
        cn = "另有 %d 条暂停期间识别的视频待补存" % eligible
        en = "%d capture(s) deferred while paused will be saved" % eligible
        if er > 0:
            cn += "（其中 %d 条链接已失效，重新播放对应视频即可补存）" % er
            en += " (%d need playback again to refresh expired links)" % er
        cn_parts.append(cn)
        en_parts.append(en)
    if blocked > 0:
        cn_parts.append("另有 %d 条抖音客户端待办已保留，需开启抖音客户端自动保存后再补存" % blocked)
        en_parts.append("%d Douyin app capture(s) are kept until Douyin app auto-save is enabled" % blocked)
    if not cn_parts:
        return "", ""
    return "；" + "；".join(cn_parts), "; " + "; ".join(en_parts)


def _kick_link_pump(win):
    """安全推动队列：完整窗口走带暂停/忙碌检查的入口，测试桩只提供 _link_pump 时回退。"""
    try:
        fn = getattr(win, "_link_pump_if_ready", None)
        if callable(fn):
            return bool(fn())
        fn = getattr(win, "_link_pump", None)
        if callable(fn):
            fn()
            return True
    except Exception:
        pass
    return False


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
        # v5.2.7 下载记录统一页（任务 + 历史 + 已保存视频 + 保存日志）
        self._hub_all_rows = []
        self._hub_rows = {}
        self._hub_task_rows = {}
        self._hub_records = []
        self._hub_sig = None
        self._hub_initialized = False
        self._hub_loading = False
        self._hub_item_cache = {}
        self._hub_preview_key = None
        self._hub_preview_sig = None
        self._hub_thumb_key = None
        self._hub_thumb_pixmap = None
        self._hub_thumb_pending = None
        self._hub_thumb_failed_key = None
        self._hub_cover_token = 0
        self._hub_cover_url = ""
        self._hub_cover_fallback_fp = ""
        self._hub_cover_failed_url = ""
        self._hub_files_cache = None
        self._hub_records_cache = None
        self._hub_last_refresh_ms = 0.0
        self.dl_running = False
        self.dl_job = 0
        self.dl_cancel = None
        self.dl_proc_holder = {}
        # v4.8.0 链接下载队列（多链接顺序排队，逐个任务取消/重试）
        self._link_queue = []
        self._link_paused = {}
        self._link_active = None
        self._link_seq = 0
        # v5.2.9 链接页媒体列表：视频 / 音频 / 背景音乐 / 图片分别下载
        self._link_lists = {"video": [], "audio": [], "bgm": [], "image": []}
        self._link_lists_page_url = ""
        self._link_lists_title = ""
        self._link_lists_platform = ""
        self._link_lists_msg = ""
        self._link_lists_error = ""
        self._link_lists_multi = False
        self._link_lists_busy = False
        self._link_lists_token = 0
        self._link_checked = {}
        self._link_lists_cover_url = ""
        self._link_cover_token = 0
        self._link_cover_url = ""
        self._link_cover_pending_url = ""
        self._closing = False
        self.clip_handled = set()
        self.clip_initialized = False
        self.last_clip = ""
        self._pending_cfg_rollback = None
        self.diag_dialog = None
        # 预览缩略图 / 通知状态
        self._thumb_token = 0
        self._thumb_request_path = ""
        self._notify_pos = core.autolog_size()
        self._notify_recent = {}
        # 下载记录页任务控制状态：worker 命令等待/自动恢复与健康对账（防重复重启）
        self._hub_worker_pending = {}
        self._hub_worker_actions_after_recover = []
        self._worker_missing_since = 0.0
        self._worker_recover_last = 0.0
        self._worker_recover_inflight = False
        self._worker_recover_notice = False
        # 用户停止/切换设置/开启自动保存的“代际”：让在途自动恢复线程能判断自己是否已过期
        self._capture_epoch = 0
        self._busy_after_ok = None
        self._tray = None
        self._tray_menu = None
        self.msg_default = T(
            "点击「开启自动保存」，在客户端或浏览器里播放视频即可自动保存。",
            "Click \"Start auto-save\" and play a video in an app or browser to save it automatically.")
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
            self.set_msg(T("还没有识别到抖音或哔哩哔哩客户端，也没有可用的 Edge/Chrome 浏览器：请到「设置」识别程序，或在「自动保存」页勾选浏览器。",
                       "Neither Douyin nor the Bilibili desktop app was detected, and no Edge/Chrome browser is available. Detect apps in Settings or select a browser on the Auto-save tab."), ok=False)
        snap0 = core.snapshot(self.cfg)
        self._apply_snapshot(snap0, initial=True)
        # v5.2.8：上次崩溃/强杀留下的“下载中/排队中/录制中”任务（非链接任务）在没有 worker 运行时纠正为可重试的失败态
        try:
            self._recover_stale_worker_tasks(bool(snap0.get("browser_worker_pids")))
        except Exception:
            pass
        try:
            self.refresh_downloads(force=True)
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
            if hasattr(self, "tree_hub"):
                self.refresh_downloads(force=True)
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
        t2 = QLabel(T("抖音 / B站 / 网页 / 链接", "Douyin / Bilibili / Web / Links"))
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
        self.page_link = QWidget()
        self.page_downloads = QWidget()
        self.page_schedules = QWidget()
        self.page_info = QWidget()
        self.page_set = QWidget()
        self._build_home(self.page_home)
        self._build_link(self.page_link)
        self._build_downloads(self.page_downloads)
        self._build_schedules(self.page_schedules)
        self._build_info(self.page_info)
        self._build_settings(self.page_set)
        self.tabs.addTab(self.page_home, T("自动保存", "Auto-save"))
        self.tabs.addTab(self.page_link, T("链接下载", "Link download"))
        self.tabs.addTab(self.page_downloads, T("下载记录", "Downloads"))
        self.tabs.addTab(self.page_schedules, T("定时任务", "Schedules"))
        self.tabs.addTab(self.page_info, T("帮助", "Help"))
        self.tabs.addTab(self.page_set, T("设置", "Settings"))
        self.tabs.currentChanged.connect(self._on_tab_changed)

        foot = QHBoxLayout()
        foot.setContentsMargins(20, 2, 20, 8)
        self.lbl_foot = QLabel(TF(
            "v{ver}  ·  Glum Ghost (666906)  ·  github.com/666906",
            "v{ver}  ·  Glum Ghost (666906)  ·  github.com/666906",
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

# ================================================================== 自动保存页（客户端自动保存 + 网页视频两栏独立）
    def _build_home(self, page):
        # 合并页内容较多：整页放入纵向滚动区，窗口较矮时也不会挤压/重叠控件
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

        # ---- 总状态卡：开启/停止 + 客户端重启 ----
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
        lay.addWidget(card)

        # ---- 客户端自动保存设置卡（v5.2.5：独立开关，可单独选择抖音 / B站客户端） ----
        ccard = QFrame()
        ccard.setObjectName("card")
        ccl = QVBoxLayout(ccard)
        ccl.setContentsMargins(22, 16, 22, 14)
        ccl.setSpacing(9)
        ctitle = QLabel(T("客户端自动保存", "Desktop app auto-save"))
        ctitle.setObjectName("secTitle")
        ccl.addWidget(ctitle)
        chint = QLabel(T("单独选择要保存的桌面客户端；关闭的客户端保持普通联网，不会被接管或重启。",
                         "Choose which desktop apps to capture. Disabled apps stay on normal networking and are never taken over or reopened."))
        chint.setObjectName("hint")
        chint.setWordWrap(True)
        ccl.addWidget(chint)

        ctoggle_row = QHBoxLayout()
        ctoggle_row.setSpacing(18)
        self.chk_douyin_capture = QCheckBox(T("抖音客户端自动保存", "Douyin app auto-save"))
        self.chk_douyin_capture.setToolTip(T(
            "关闭后不接管、不重启抖音，抖音保持普通联网；网页视频里的抖音站点不受影响。",
            "When off, Douyin is never taken over or reopened and stays on normal networking; Douyin web pages are unaffected."))
        self.chk_douyin_capture.toggled.connect(self._sync_client_checks)
        ctoggle_row.addWidget(self.chk_douyin_capture)
        self.chk_bili_capture = QCheckBox(T("B站客户端自动保存", "Bilibili app auto-save"))
        self.chk_bili_capture.toggled.connect(self._sync_client_checks)
        ctoggle_row.addWidget(self.chk_bili_capture)
        ctoggle_row.addStretch(1)
        self.btn_save_client_options = self._btn(
            T("保存客户端选项", "Save app options"), self.save_client_options, kind="green", bold=True)
        ctoggle_row.addWidget(self.btn_save_client_options)
        ccl.addLayout(ctoggle_row)

        client_row = QHBoxLayout()
        client_row.setSpacing(10)
        client_row.addWidget(QLabel(T("客户端重启方式：", "Client reopen mode:")))
        self.cmb_client_reopen = QComboBox()
        self.cmb_client_reopen.addItem(
            T("自动重启（仅已打开）", "Auto (running only)"), True)
        self.cmb_client_reopen.addItem(
            T("手动重启", "Manual"), False)
        self.cmb_client_reopen.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_client_reopen.setMinimumContentsLength(24)
        self.cmb_client_reopen.currentIndexChanged.connect(self.on_client_reopen_changed)
        client_row.addWidget(self.cmb_client_reopen)
        self.btn_restart_clients = self._btn(
            T("重新打开所选客户端", "Reopen selected clients"), self.restart_clients_now, kind="outline")
        client_row.addWidget(self.btn_restart_clients)
        client_row.addStretch(1)
        ccl.addLayout(client_row)

        self.lbl_client_runtime = QLabel("")
        self.lbl_client_runtime.setObjectName("statusText")
        self.lbl_client_runtime.setTextFormat(Qt.RichText)
        self.lbl_client_runtime.setWordWrap(True)
        ccl.addWidget(self.lbl_client_runtime)
        lay.addWidget(ccard)

        # ---- 网页视频设置卡（v5.2.5：与客户端拆分为独立一栏） ----
        bcard = QFrame()
        bcard.setObjectName("card")
        bcl = QVBoxLayout(bcard)
        bcl.setContentsMargins(22, 16, 22, 16)
        bcl.setSpacing(9)
        title = QLabel(T("网页视频", "Web video"))
        title.setObjectName("secTitle")
        bcl.addWidget(title)
        bhint = QLabel(T("单独选择要保存的浏览器；未勾选的浏览器保持普通联网，不会被接管或重启。",
                         "Choose which browsers to capture. Unselected browsers stay on normal networking and are never taken over or reopened."))
        bhint.setObjectName("hint")
        bhint.setWordWrap(True)
        bcl.addWidget(bhint)

        brow = QHBoxLayout()
        brow.setSpacing(12)
        self.chk_browser_capture = QCheckBox(T("网页视频自动保存", "Web video auto-save"))
        self.chk_browser_capture.toggled.connect(self._sync_browser_checks)
        brow.addWidget(self.chk_browser_capture)
        self.chk_browser_edge = QCheckBox("Edge")
        self.chk_browser_chrome = QCheckBox("Chrome")
        brow.addWidget(self.chk_browser_edge)
        brow.addWidget(self.chk_browser_chrome)
        brow.addSpacing(10)
        brow.addWidget(QLabel(T("浏览器重启方式：", "Browser reopen mode:")))
        self.cmb_browser_reopen = QComboBox()
        self.cmb_browser_reopen.addItem(T("自动重启（仅已打开）", "Auto (running only)"), True)
        self.cmb_browser_reopen.addItem(T("手动重启", "Manual"), False)
        self.cmb_browser_reopen.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_browser_reopen.setMinimumContentsLength(20)
        brow.addWidget(self.cmb_browser_reopen)
        brow.addStretch(1)
        bcl.addLayout(brow)

        # 支持网站分类（每个网站名单独展示）
        site_panel = QFrame()
        site_panel.setObjectName("infoBox")
        spl = QVBoxLayout(site_panel)
        spl.setContentsMargins(12, 8, 12, 8)
        spl.setSpacing(5)
        n_sites = _sites.count_active_sites()
        _n_off = len(_sites.offline_sites())
        spt = QLabel(TF("支持站点（{n}）", "Supported sites ({n})", n=n_sites, off=_n_off))
        spt.setObjectName("sitePanelTitle")
        spl.addWidget(spt)
        legend = QLabel(T("蓝色：专用解析 · 灰色：通用嗅探", "Blue: adapter · Grey: generic sniff"))
        legend.setObjectName("hint")
        spl.addWidget(legend)
        site_scroll = FlowScrollArea()
        site_scroll.setObjectName("siteScroll")
        site_scroll.setWidgetResizable(True)
        site_scroll.setMinimumHeight(128)
        site_scroll.setMaximumHeight(196)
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
                    chip.setToolTip(T("已停运", "Offline"))
                elif site.get("mode") == "sniff":
                    chip.setToolTip(T("通用嗅探", "Generic sniffing"))
                elif site.get("mode") == "special":
                    chip.setToolTip(T("专用适配", "Dedicated adapter"))
                else:
                    chip.setToolTip(T("页面解析", "Page parser"))
                grid.addWidget(chip)
            svl.addWidget(flow_host)
        svl.addStretch(1)
        site_scroll.setWidget(site_holder)
        site_scroll.sync_height()
        QTimer.singleShot(0, site_scroll.sync_height)
        spl.addWidget(site_scroll)
        bcl.addWidget(site_panel)
        self.site_scroll = site_scroll

        ds_row = QHBoxLayout()
        ds_row.setSpacing(8)
        ds_row.addWidget(QLabel(T("页面深度嗅探（30 分钟）：", "Page deep sniff (30 min):")))
        self.edt_deep_url = QLineEdit()
        self.edt_deep_url.setPlaceholderText(T("粘贴网页链接", "Paste page URL"))
        self.edt_deep_url.returnPressed.connect(self.open_deep_sniff_url_now)
        ds_row.addWidget(self.edt_deep_url, 1)
        ds_row.addWidget(self._btn(T("打开并嗅探", "Open && sniff"), self.open_deep_sniff_url_now, kind="outline"))
        bcl.addLayout(ds_row)

        self.lbl_browser_installed = QLabel("")
        self.lbl_browser_installed.setObjectName("hint")
        self.lbl_browser_installed.setWordWrap(True)
        self.lbl_browser_installed.setTextInteractionFlags(Qt.TextSelectableByMouse)
        bcl.addWidget(self.lbl_browser_installed)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_save_browser_options = self._btn(
            T("保存网页选项", "Save web options"), self.save_browser_options, kind="green", bold=True)
        row.addWidget(self.btn_save_browser_options)
        self.btn_restart_browsers = self._btn(
            T("重新打开所选浏览器", "Reopen selected browsers"), self.restart_browsers_now, kind="outline")
        row.addWidget(self.btn_restart_browsers)
        row.addStretch(1)
        bcl.addLayout(row)

        self.lbl_browser_runtime = QLabel("")
        self.lbl_browser_runtime.setObjectName("statusText")
        self.lbl_browser_runtime.setTextFormat(Qt.RichText)
        self.lbl_browser_runtime.setWordWrap(True)
        bcl.addWidget(self.lbl_browser_runtime)
        lay.addWidget(bcard)

        self._load_browser_options_to_ui()
        self._update_browser_labels()
        self._load_client_reopen_to_ui()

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
        self.chk_douyin_capture.setChecked(bool(self.cfg.get("douyin_capture", True)))
        self.chk_bili_capture.setChecked(bool(self.cfg.get("bili_capture", True)))
        self.chk_browser_capture.setChecked(bool(self.cfg.get("browser_capture", True)))
        self.chk_browser_edge.setChecked(bool(self.cfg.get("browser_edge", True)))
        self.chk_browser_chrome.setChecked(bool(self.cfg.get("browser_chrome", True)))
        if hasattr(self, "cmb_browser_reopen"):
            idx = self.cmb_browser_reopen.findData(bool(self.cfg.get("browser_auto_reopen", True)))
            self.cmb_browser_reopen.setCurrentIndex(max(0, idx))
        self._sync_client_checks()
        self._sync_browser_checks()

    def _sync_browser_checks(self, *_a):
        try:
            on = self.chk_browser_capture.isChecked()
            self.chk_browser_edge.setEnabled(on)
            self.chk_browser_chrome.setEnabled(on)
            if hasattr(self, "btn_restart_browsers"):
                self.btn_restart_browsers.setEnabled(bool(on and not self.busy))
            if hasattr(self, "cmb_browser_reopen"):
                self.cmb_browser_reopen.setEnabled(bool(on and not self.busy))
        except Exception:
            pass

    def _sync_client_checks(self, *_a):
        try:
            on = bool(self.chk_douyin_capture.isChecked() or self.chk_bili_capture.isChecked())
            if hasattr(self, "btn_restart_clients"):
                self.btn_restart_clients.setEnabled(bool(on and not self.busy))
            if hasattr(self, "cmb_client_reopen"):
                self.cmb_client_reopen.setEnabled(bool(on and not self.busy))
        except Exception:
            pass

    def _update_browser_labels(self):
        try:
            inst = core.detect_browsers()
            e = inst.get("edge") or ""
            c = inst.get("chrome") or ""
            parts = []
            if e:
                parts.append(TF("Edge：{p}", "Edge: {p}", p=e))
            if c:
                parts.append(TF("Chrome：{p}", "Chrome: {p}", p=c))
            self.lbl_browser_installed.setText("    ".join(parts))
            self.lbl_browser_installed.setToolTip("    ".join(parts))
            self.lbl_browser_installed.setVisible(False)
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
                    state = _off_span(T("○ 待连接", "○ Pending"))
                else:
                    state = _off_span(T("○ 待连接", "○ Pending"))
            elif snap.get("running"):
                if self.cfg.get("browser_auto_reopen", True):
                    state = _off_span(T("○ 未运行", "○ Not running"))
                else:
                    state = _off_span(T("○ 未运行", "○ Not running"))
            elif bi.get("running"):
                state = _off_span(T("○ 普通模式", "○ Normal mode"))
            else:
                state = _off_span(T("○ 未运行", "○ Not running"))
            parts.append(f"{name}{T('：', ': ')}{state}")
        if not parts:
            parts.append(T("未检测到 Edge / Chrome", "No Edge / Chrome detected"))
        state = snap.get("state", "off")
        if snap.get("running") or state == "on":
            auto_html = _ok_span(T("● 已开启", "● On"))
        elif state == "abnormal":
            auto_html = _warn_span(T("● 异常", "● Abnormal"))
        else:
            auto_html = _off_span(T("○ 未开启", "○ Off"))
        worker_html = _ok_span(T("● 运行中", "● Running")) if snap.get("browser_worker") else _off_span(T("○ 空闲", "○ Idle"))
        self.lbl_browser_runtime.setText(_status_html([
            f"{T('自动保存', 'Auto-save')}{T('：', ': ')}{auto_html}&nbsp;&nbsp;&nbsp;&nbsp;{T('任务', 'Worker')}{T('：', ': ')}{worker_html}&nbsp;&nbsp;&nbsp;&nbsp;{T('海外网络', 'Overseas')}{T('：', ': ')}{up_html}",
            "&nbsp;&nbsp;&nbsp;&nbsp;".join(parts),
        ]))

    def _update_client_runtime(self, snap):
        if not hasattr(self, "lbl_client_runtime"):
            return
        dy_html, bili_html = self._client_status_html(snap)
        self.lbl_client_runtime.setText(_status_html([
            f"{T('抖音客户端', 'Douyin app')}{T('：', ': ')}{dy_html}&nbsp;&nbsp;&nbsp;&nbsp;{T('哔哩哔哩客户端', 'Bilibili app')}{T('：', ': ')}{bili_html}",
        ]))

    def _restart_capture_job(self, old, new, log):
        """后台线程执行：应用设置；若新设置失败并回滚到旧服务，同步回滚磁盘配置并在主线程恢复界面。"""
        ok, msg, outcome = core.restart_capture_for_settings(old, new, log, with_outcome=True)
        if not ok and outcome == "rolled_back":
            try:
                core.save_config(dict(old))
                core.save_runtime_settings(dict(old))
            except Exception as e:
                log(f"⚠ 回滚旧配置写盘失败：{e}")
                msg = f"{msg}；旧配置写盘失败：{e}"
            self._pending_cfg_rollback = dict(old)
        return ok, msg

    def _finish_home_option_save(self, old, new, changed, kind_zh, kind_en):
        """首页选项保存后的统一处理：运行中按新选项重启；若所有目标都已关闭则直接停止自动保存。"""
        kind = T(kind_zh, kind_en)
        running = False
        try:
            running = bool(core.snapshot(old).get("running"))
        except Exception:
            running = False
        if changed and running:
            if not core.has_capture_target(new):
                self.set_msg(T("当前设置下已没有可用的自动保存目标，正在停止自动保存…",
                               "No usable auto-save target remains in the current settings; stopping auto-save…"),
                             ok=True)

                def stop_job(log):
                    return core.stop_capture(old, log, close_douyin_on_exit=False)

                self._run_busy(T("正在停止自动保存…", "Stopping auto-save…"), stop_job,
                               after_ok=self._reconcile_worker_tasks_after_stop)
                return
            self.set_msg(TF("{k}已保存，正在按新选项重启自动保存…",
                            "{k} saved; restarting auto-save with the new options…", k=kind), ok=True)

            def restart_job(log):
                return self._restart_capture_job(old, new, log)

            self._run_busy(T("正在应用新选项…", "Applying new options…"), restart_job)
            return
        if changed:
            self.set_msg(TF("✔ {k}已保存，下次点「开启自动保存」时生效。",
                            "✔ {k} saved; they take effect the next time you click \"Start auto-save\".",
                            k=kind), ok=True)
        else:
            self.set_msg(TF("✔ {k}已保存。", "✔ {k} saved.", k=kind), ok=True)
        try:
            self._apply_snapshot(core.snapshot(self.cfg))
        except Exception:
            pass

    def save_client_options(self):
        """保存「客户端自动保存」栏的独立开关（抖音 / B站互不影响）。"""
        if self.busy:
            return
        old = dict(self.cfg)
        new = dict(old)
        new["douyin_capture"] = bool(self.chk_douyin_capture.isChecked())
        new["bili_capture"] = bool(self.chk_bili_capture.isChecked())
        if new["douyin_capture"] and not core._is_douyin_exe(new.get("douyin_exe") or ""):
            try:
                core.ensure_douyin_exe(new, save=False)
            except Exception:
                pass
        if new["bili_capture"] and not core._is_bili_exe(new.get("bili_exe") or ""):
            try:
                core.ensure_bili_exe(new, save=False)
            except Exception:
                pass
        try:
            core.save_config(new)
        except Exception as e:
            QMessageBox.critical(self, T("保存失败", "Save failed"), TF("写入配置失败：{e}", "Could not write config: {e}", e=e))
            return
        self.cfg = new
        if hasattr(self, "edt_douyin_exe"):
            self.edt_douyin_exe.setText(new.get("douyin_exe") or "")
            self._update_auto_label()
        if hasattr(self, "edt_bili_exe"):
            self.edt_bili_exe.setText(new.get("bili_exe") or "")
            self._update_bili_label()
        changed = any(old.get(k) != new.get(k) for k in
                      ("douyin_capture", "bili_capture", "douyin_exe", "bili_exe"))
        self._finish_home_option_save(old, new, changed, "客户端自动保存选项", "Desktop app auto-save options")

    def save_browser_options(self):
        """保存「网页视频」栏的浏览器开关与重启方式。"""
        if self.busy:
            return
        old = dict(self.cfg)
        new = dict(old)
        new["browser_capture"] = bool(self.chk_browser_capture.isChecked())
        new["browser_edge"] = bool(self.chk_browser_edge.isChecked())
        new["browser_chrome"] = bool(self.chk_browser_chrome.isChecked())
        new["browser_auto_reopen"] = bool(self.cmb_browser_reopen.currentData()) if hasattr(self, "cmb_browser_reopen") else True
        try:
            core.save_config(new)
        except Exception as e:
            QMessageBox.critical(self, T("保存失败", "Save failed"), TF("写入配置失败：{e}", "Could not write config: {e}", e=e))
            return
        self.cfg = new
        self._update_browser_labels()
        changed = any(old.get(k) != new.get(k) for k in
                      ("browser_capture", "browser_edge", "browser_chrome", "browser_auto_reopen"))
        self._finish_home_option_save(old, new, changed, "网页视频选项", "Web video options")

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
                lambda log: self._restart_capture_job(old, new, log))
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
        has_douyin = bool(self.cfg.get("douyin_capture", True)) and core._is_douyin_exe(self.cfg.get("douyin_exe") or "")
        has_bili = bool(self.cfg.get("bili_capture", True)) and core._is_bili_exe(self.cfg.get("bili_exe") or "")
        if not (has_douyin or has_bili):
            QMessageBox.information(self, T("没有可重启的客户端", "No client to reopen"),
                                    T("请先在「客户端自动保存」栏开启客户端并点击「保存客户端选项」，或到「设置」识别抖音/哔哩哔哩客户端。",
                                      "Enable a client in Desktop app auto-save and click \"Save app options\", or detect Douyin/Bilibili in Settings first."))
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
                                    T("请先勾选「网页视频自动保存」并点击「保存网页选项」。",
                                      "Select \"Web video auto-save\" and click \"Save web options\" first."))
            return
        if not core.selected_browsers(self.cfg):
            QMessageBox.information(self, T("没有可用的浏览器", "No browser available"),
                                    T("请在当前页面勾选已安装的 Edge 或 Chrome，并点击「保存网页选项」。",
                                      "Select an installed Edge or Chrome on this page and click \"Save web options\"."))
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

    def _client_status_html(self, snap):
        """返回 (抖音状态HTML, B站客户端状态HTML)，供顶部总状态与客户端栏共用，保证两处一致。"""
        st = snap.get("state", "off")
        client_auto = bool(self.cfg.get("client_auto_reopen", True))
        exe_ok = core._is_douyin_exe(self.cfg.get("douyin_exe") or "")
        dy_on_port = int(snap.get("port", self.cfg.get("port", 8080))) in (snap.get("douyin_proxy_ports") or [])
        if not self.cfg.get("douyin_capture", True):
            dy_html = _off_span(T("— 已关闭", "— Disabled"))
        elif not exe_ok:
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

        bili = snap.get("bili") or {}
        if not self.cfg.get("bili_capture", True):
            bili_html = _off_span(T("— 已关闭", "— Disabled"))
        elif not core._is_bili_exe(self.cfg.get("bili_exe") or "") and not bili.get("installed"):
            bili_html = _off_span(T("— 未识别", "— Not detected"))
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
        return dy_html, bili_html

    def _apply_snapshot(self, snap, initial=False):
        self.snap = snap
        st = snap.get("state", "off")
        port = snap.get("port", self.cfg.get("port", 8080))
        try:
            self._sync_client_checks()
            self._sync_browser_checks()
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
        dy_html, bili_html = self._client_status_html(snap)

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
            self._update_client_runtime(snap)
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

    def _hub_mark_queue_toggle_feedback(self, paused):
        """在左侧下载记录状态列短暂标出全局队列的暂停/继续反馈。"""
        try:
            seen = set()

            def _add(tid, url):
                tid = str(tid or "").strip()
                if not tid or tid in seen:
                    return
                seen.add(tid)
                self._hub_set_action_feedback(
                    T("⏸ 队列已暂停", "⏸ Queue paused") if paused else T("✔ 队列已继续", "✔ Queue resumed"),
                    "pending" if paused else "success",
                    task={"id": tid, "url": str(url or "")},
                    detail=(T("正在进行的任务会先完成", "The current task finishes first") if paused
                            else T("已按顺序立即继续保存", "Resuming queued tasks in order now")),
                )

            act = getattr(self, "_link_active", None) or {}
            if isinstance(act, dict):
                _add(act.get("task_id"), act.get("url"))
            for it in list(getattr(self, "_link_queue", []) or []):
                if isinstance(it, dict):
                    _add(it.get("task_id"), it.get("url"))
            for tid, t in (getattr(self, "_hub_task_rows", {}) or {}).items():
                if not isinstance(t, dict):
                    continue
                st = _hub.normalize_status(t.get("status"))
                if st in ("waiting", "queued"):
                    _add(tid, t.get("url") or t.get("page_url"))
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
        self._hub_mark_queue_toggle_feedback(new_state)
        if new_state:
            self.set_msg(T("⏸ 已暂停保存队列：正在进行的任务会先完成；新的自动保存、链接下载与重试任务不会开始，点「继续保存队列」后按顺序继续。",
                           "⏸ Save queue paused: the task in progress finishes first; new auto-save, link and retry tasks will not start until you click Resume."), ok=True)
        else:
            _pend_txt_cn = ""
            _pend_txt_en = ""
            try:
                _ps = core.capture_pending_summary(cfg=self.cfg)
                _pend_txt_cn, _pend_txt_en = queue_resume_pending_hint(_ps)
            except Exception:
                pass
            self.set_msg(T("▶ 已继续保存队列：排队中的任务会按原顺序继续保存" + _pend_txt_cn + "。",
                           "▶ Save queue resumed: queued tasks continue in order" + _pend_txt_en + "."), ok=True)
            # 点击“继续保存队列”后立即启动下一个排队任务，不再等 15 秒定时器
            _kick_link_pump(self)
        try:
            if hasattr(self, "tree_hub"):
                self.refresh_downloads(force=True)
        except Exception:
            pass

    def on_toggle(self):
        if self.busy:
            return
        snap = core.snapshot(self.cfg)
        if snap["running"]:
            self._run_busy(T("正在停止…", "Stopping…"), lambda log: core.stop_capture(self.cfg, log),
                           after_ok=self._reconcile_worker_tasks_after_stop)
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
        t = QLabel(T("视频链接", "Video links"))
        t.setObjectName("secTitle")
        cl.addWidget(t)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.edt_link = QPlainTextEdit()
        self.edt_link.setFixedHeight(72)
        self.edt_link.setPlaceholderText(T("粘贴视频链接，多个用换行或空格分隔", "Paste video links, separated by new lines or spaces"))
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

        # v5.2.9：解析链接后把「视频 / 音频 / 背景音乐 / 图片」拆成独立列表，可分别下载
        lwrap = QFrame()
        lwrap.setObjectName("infoBox")
        ll = QVBoxLayout(lwrap)
        ll.setContentsMargins(12, 8, 12, 8)
        ll.setSpacing(6)
        ltop = QHBoxLayout()
        ltop.setSpacing(8)
        lm = QLabel(T("视频 / 音频 / 背景音乐 / 图片（媒体列表）", "Video / Audio / Background music / Images"))
        lm.setStyleSheet("font-weight:600;")
        ltop.addWidget(lm)
        self.lbl_link_lists_hint = QLabel("")
        self.lbl_link_lists_hint.setObjectName("hint")
        self.lbl_link_lists_hint.setWordWrap(True)
        ltop.addWidget(self.lbl_link_lists_hint, 1)
        self.btn_link_parse = self._btn(T("🔍 解析媒体列表", "🔍 Parse media lists"),
                                        self.parse_link_lists, kind="outline", bold=True)
        ltop.addWidget(self.btn_link_parse)
        ll.addLayout(ltop)

        # v6.0.7 封面预览：解析后优先下载并缓存平台封面，未下载也能直接预览
        _cbar = QHBoxLayout()
        _cbar.setSpacing(10)
        self.lbl_link_cover = QLabel(T("解析后显示视频封面预览", "Video cover preview appears after parsing"))
        self.lbl_link_cover.setAlignment(Qt.AlignCenter)
        self.lbl_link_cover.setFixedSize(192, 108)
        self.lbl_link_cover.setWordWrap(True)
        self.lbl_link_cover.setStyleSheet(
            "border:1px solid #e5e7eb; border-radius:8px; background:#f8fafc; color:#9ca3af; font-size:12px;")
        _cbar.addWidget(self.lbl_link_cover)
        self.lbl_link_cover_info = QLabel(T(
            "视频封面会优先缓存到本地（数据目录 covers/），不用先下载视频即可预览；勾选条目后点「下载所选」。",
            "Video covers are cached locally first (data folder covers/), so you can preview without downloading the video; check items, then click Download selected."))
        self.lbl_link_cover_info.setObjectName("hint")
        self.lbl_link_cover_info.setWordWrap(True)
        _cbar.addWidget(self.lbl_link_cover_info, 1)
        ll.addLayout(_cbar)

        lcols = QHBoxLayout()
        lcols.setSpacing(8)
        self.lst_link_media = {}
        self.lbl_link_media_head = {}
        self.btn_link_media_sel = {}
        self.btn_link_media_all = {}
        for _lk, _zh, _en in (("video", "视频", "Video"),
                              ("audio", "音频", "Audio"),
                              ("bgm", "背景音乐", "Background music"),
                              ("image", "图片", "Images")):
            _box = QFrame()
            _box.setStyleSheet("QFrame { border:1px solid #e5e7eb; border-radius:6px; }")
            _bl = QVBoxLayout(_box)
            _bl.setContentsMargins(8, 6, 8, 6)
            _bl.setSpacing(4)
            _head = QLabel(T(_zh, _en))
            _head.setStyleSheet("font-weight:600; border:none;")
            _bl.addWidget(_head)
            _hdr = QHBoxLayout()
            _hdr.setContentsMargins(4, 0, 4, 0)
            _hdr.setSpacing(4)
            _hc1 = QLabel(T("条目", "Item"))
            _hc1.setStyleSheet("color:#6b7280; font-size:11px; border:none;")
            _hdr.addWidget(_hc1, 1)
            _hc2 = QLabel(T("状态", "Status"))
            _hc2.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            _hc2.setFixedWidth(_LinkMediaDelegate.STATUS_W)
            _hc2.setStyleSheet("color:#6b7280; font-size:11px; border:none;")
            _hdr.addWidget(_hc2)
            _hc3 = QLabel(T("进度", "Progress"))
            _hc3.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            _hc3.setFixedWidth(_LinkMediaDelegate.PROGRESS_W)
            _hc3.setStyleSheet("color:#6b7280; font-size:11px; border:none;")
            _hdr.addWidget(_hc3)
            _bl.addLayout(_hdr)
            _lst = QListWidget()
            _lst.setItemDelegate(_LinkMediaDelegate(_lst))
            # v6.0.7：每行用独立复选框勾选（默认不勾选），不再靠拖选/Ctrl 多选，方便隔一个点一个
            _lst.setSelectionMode(QAbstractItemView.NoSelection)
            _lst.setMinimumHeight(88)
            _lst.setMaximumHeight(112)
            _lst.itemChanged.connect(
                lambda _it, _k=_lk: self._on_link_media_check_changed(_k, _it))
            _lst.itemClicked.connect(
                lambda _it, _k=_lk: self._on_link_media_item_clicked(_k, _it))
            # 双击不再直接触发下载，避免勾选/取消时误下载；统一由手动点击「下载所选」执行
            _bl.addWidget(_lst)
            _brow = QHBoxLayout()
            _brow.setSpacing(4)
            _bs = self._btn(T("下载所选", "Download selected"),
                            lambda _ok=False, _k=_lk: self._download_link_list(_k, False))
            # v6.0.9：默认不下载；整列按钮只负责全选/取消全选勾选框，
            # 真正开始下载必须由用户手动点「下载所选」，勾选动作本身绝不自动入队。
            _ba = self._btn(T("全选", "Select all"),
                            lambda _ok=False, _k=_lk: self._toggle_link_list_checks(_k), kind="outline")
            _brow.addWidget(_bs)
            _brow.addWidget(_ba)
            _bl.addLayout(_brow)
            lcols.addWidget(_box, 1)
            self._link_lists[_lk] = self._link_lists.get(_lk, [])
            self.lst_link_media[_lk] = _lst
            self.lbl_link_media_head[_lk] = _head
            self.btn_link_media_sel[_lk] = _bs
            self.btn_link_media_all[_lk] = _ba
        ll.addLayout(lcols)
        lay.addWidget(lwrap)

        qwrap = QFrame()
        qwrap.setObjectName("infoBox")
        ql = QVBoxLayout(qwrap)
        ql.setContentsMargins(12, 8, 12, 8)
        ql.setSpacing(4)
        ql.addWidget(QLabel(T("下载队列", "Download queue")))
        self.lst_link_queue = QListWidget()
        self.lst_link_queue.setMaximumHeight(96)
        ql.addWidget(self.lst_link_queue)
        lay.addWidget(qwrap)

        self.txt_dl = QTextEdit()
        self.txt_dl.setObjectName("console")
        self.txt_dl.setReadOnly(True)
        self.txt_dl.setPlaceholderText(T("下载日志", "Download log"))
        self._style_console_placeholder(self.txt_dl)
        lay.addWidget(self.txt_dl, 1)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(self._btn(T("打开下载文件夹", "Open download folder"), self.open_link_folder))
        lay.addLayout(bar)
        try:
            self._update_link_lists_ui()
            _cu_b = str(getattr(self, "_link_lists_cover_url", "") or "")
            if not _cu_b:
                for _vi in (getattr(self, "_link_lists", {}).get("video") or []):
                    if str(_vi.get("cover_url") or "").strip():
                        _cu_b = str(_vi.get("cover_url") or "").strip()
                        break
            if _cu_b:
                self._link_cover_url = ""
                self._show_link_cover(_cu_b, str(getattr(self, "_link_lists_page_url", "") or ""), force=True)
        except Exception:
            pass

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
        if not task_id:
            return False
        if not self._task_store_enabled():
            # 任务中心关闭时不落盘，对入队而言不算失败。
            return True
        try:
            # GUI 侧所有写库默认禁止“复活已删除任务”：新入队使用全新 task_id 不受影响；
            # 已移除/清空的任务即使有迟到的 progress/dl_done 事件也不能重新变回幽灵行。
            fields.setdefault("allow_resurrect", False)
            return bool(_task_store.update_task(task_id, **fields))
        except Exception:
            return False

    def _link_item_media(self, it):
        """取队列项里的媒体条目选择（视频/音频/背景音乐单条）；普通链接返回 None。"""
        if not isinstance(it, dict):
            return None
        mi = it.get("media_item")
        if isinstance(mi, dict):
            lk = str(mi.get("list_key") or "").strip()
            mu = str(mi.get("url") or "").strip()
            if lk in ("video", "audio", "bgm", "image") and mu.startswith(("http://", "https://")):
                try:
                    idx = max(0, int(mi.get("index", 0)))
                except Exception:
                    idx = 0
                return {
                    "list_key": lk, "index": idx, "url": mu,
                    "kind": str(mi.get("kind") or (
                        "video" if lk == "video" else "image" if lk == "image" else "audio"))[:16],
                    "role": str(mi.get("role") or lk)[:16],
                    "extract_audio": bool(mi.get("extract_audio")),
                    "label": str(mi.get("label") or "")[:120],
                    "title": str(mi.get("title") or "")[:240],
                    "cover_url": str(mi.get("cover_url") or "")[:1024],
                }
        return None

    def _link_queue_display(self, it):
        u = str((it or {}).get("url") or "")
        mi = self._link_item_media(it)
        if mi:
            lb = str(mi.get("label") or mi.get("list_key") or "").strip()
            if lb:
                return "%s [%s]" % (u, lb)
        return u

    def _link_queue_key(self, it, media_item=None):
        """队列去重/持久化键：普通链接=URL；媒体列表条目=页面URL + 列表类型/序号/媒体URL。"""
        if isinstance(it, dict):
            u = str(it.get("url") or "").strip()
            mi = self._link_item_media(it) if media_item is None else media_item
        else:
            u = str(it or "").strip()
            mi = media_item
        if not u:
            return ""
        if isinstance(mi, dict) and mi.get("list_key") in ("video", "audio", "bgm", "image"):
            try:
                idx = max(0, int(mi.get("index", 0)))
            except Exception:
                idx = 0
            return "%s#media:%s:%d:%s" % (u, mi.get("list_key"), idx, str(mi.get("url") or "").strip())
        return u

    def _link_task_media_item(self, task):
        raw = str((task or {}).get("media_sel") or "").strip()
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except Exception:
            return None
        return self._link_item_media({"media_item": data})

    def _link_known_urls(self):
        """普通（整条链接）任务占用的 URL 集合；媒体列表单条任务不阻塞同页其它条目。"""
        urls = set()
        try:
            if getattr(self, "_link_active", None):
                it = self._link_active
                if self._link_item_media(it) is None:
                    urls.add(it.get("url") or "")
        except Exception:
            pass
        for it in getattr(self, "_link_queue", []) or []:
            if self._link_item_media(it) is None:
                urls.add(it.get("url") or "")
        for it in (getattr(self, "_link_paused", {}) or {}).values():
            if self._link_item_media(it) is None:
                urls.add(it.get("url") or "")
        urls.discard("")
        return urls

    def _link_known_keys(self):
        keys = set()
        try:
            if getattr(self, "_link_active", None):
                keys.add(self._link_queue_key(self._link_active))
        except Exception:
            pass
        for it in getattr(self, "_link_queue", []) or []:
            keys.add(self._link_queue_key(it))
        for it in (getattr(self, "_link_paused", {}) or {}).values():
            keys.add(self._link_queue_key(it))
        keys.discard("")
        return keys

    def _link_find_duplicate(self, key):
        """按队列键查找正在占用该链接/媒体条目的项，返回 (state, item)。"""
        key = str(key or "").strip()
        if not key:
            return "", None
        try:
            act = getattr(self, "_link_active", None) or {}
            if act and self._link_queue_key(act) == key:
                return "active", act
            for it in getattr(self, "_link_queue", []) or []:
                if self._link_queue_key(it) == key:
                    return "queued", it
            for it in (getattr(self, "_link_paused", {}) or {}).values():
                if self._link_queue_key(it) == key:
                    return "paused", it
        except Exception:
            pass
        return "", None

    def _sync_link_list_check_buttons(self, list_key):
        """只更新勾选相关按钮的可用状态与全选按钮文案，不触发任何下载。"""
        items = list((getattr(self, "_link_lists", {}) or {}).get(list_key) or [])
        checked = (getattr(self, "_link_checked", {}) or {}).get(list_key) or set()
        bs = (getattr(self, "btn_link_media_sel", {}) or {}).get(list_key)
        if bs is not None:
            bs.setEnabled(any(i in checked for i in range(len(items))))
        ba = (getattr(self, "btn_link_media_all", {}) or {}).get(list_key)
        if ba is not None:
            all_checked = bool(items) and all(i in checked for i in range(len(items)))
            ba.setEnabled(bool(items))
            ba.setText(T("取消全选", "Clear all") if all_checked else T("全选", "Select all"))

    def _on_link_media_check_changed(self, list_key, item):
        """媒体列表复选框变化：记录勾选集合并刷新按钮状态；勾选不会自动开始下载。"""
        try:
            idx = int(item.data(Qt.UserRole))
        except Exception:
            return
        items = list((getattr(self, "_link_lists", {}) or {}).get(list_key) or [])
        if idx < 0 or idx >= len(items):
            return
        st = self._link_checked.setdefault(list_key, set())
        if item.checkState() == Qt.Checked:
            st.add(idx)
        else:
            st.discard(idx)
        self._sync_link_list_check_buttons(list_key)

    def _toggle_link_list_checks(self, list_key):
        """全选/取消全选当前列表的复选框（只改勾选状态，不下载）。"""
        items = list((getattr(self, "_link_lists", {}) or {}).get(list_key) or [])
        lst = (getattr(self, "lst_link_media", {}) or {}).get(list_key)
        if lst is None or not items:
            return
        checked = self._link_checked.setdefault(list_key, set())
        all_checked = all(i in checked for i in range(len(items)))
        new_state = Qt.Unchecked if all_checked else Qt.Checked
        lst.blockSignals(True)
        try:
            for idx in range(len(items)):
                it = lst.item(idx)
                if it is not None:
                    it.setCheckState(new_state)
        finally:
            lst.blockSignals(False)
        if all_checked:
            checked.clear()
        else:
            checked.update(range(len(items)))
        self._sync_link_list_check_buttons(list_key)

    def _on_link_media_item_clicked(self, list_key, item):
        """点击视频条目时复用/刷新该条目的封面预览（封面已按链接缓存，不阻塞界面）。"""
        if list_key != "video" or item is None:
            return
        try:
            idx = int(item.data(Qt.UserRole))
        except Exception:
            return
        items = list((getattr(self, "_link_lists", {}) or {}).get("video") or [])
        if not (0 <= idx < len(items)):
            return
        cu = str(items[idx].get("cover_url") or getattr(self, "_link_lists_cover_url", "") or "").strip()
        if cu:
            self._show_link_cover(cu, str(getattr(self, "_link_lists_page_url", "") or ""))
        else:
            # 用 _reset_link_cover 递增 token 并清空当前封面地址，避免上一条视频的在途封面
            # 回来覆盖“该视频没有返回封面”的提示。
            self._reset_link_cover(T("该视频没有返回封面", "No cover returned for this video"))

    def _set_link_cover_placeholder(self, text=None):
        if not hasattr(self, "lbl_link_cover"):
            return
        self.lbl_link_cover.setPixmap(QPixmap())
        self.lbl_link_cover.setText(text or T("解析后显示视频封面预览", "Video cover preview appears after parsing"))

    def _display_link_cover_pixmap(self, path, caption=""):
        if not hasattr(self, "lbl_link_cover"):
            return False
        pm = QPixmap(str(path or ""))
        if pm.isNull():
            return False
        w = max(16, self.lbl_link_cover.width() - 8)
        h = max(16, self.lbl_link_cover.height() - 8)
        self.lbl_link_cover.setText("")
        self.lbl_link_cover.setPixmap(pm.scaled(w, h, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        if caption and hasattr(self, "lbl_link_cover_info"):
            self.lbl_link_cover_info.setText(caption)
        return True

    def _reset_link_cover(self, text=None):
        self._link_cover_url = ""
        self._link_cover_pending_url = ""
        try:
            self._link_cover_token = int(getattr(self, "_link_cover_token", 0) or 0) + 1
        except Exception:
            self._link_cover_token = 1
        self._set_link_cover_placeholder(text)
        if hasattr(self, "lbl_link_cover_info"):
            self.lbl_link_cover_info.setText(T(
                "视频封面会优先缓存到本地（数据目录 covers/），不用先下载视频即可预览；勾选条目后点「下载所选」。",
                "Video covers are cached locally first (data folder covers/), so you can preview without downloading the video; check items, then click Download selected."))

    def _show_link_cover(self, cover_url, page_url="", force=False):
        """优先展示已缓存封面；未缓存则后台下载并缓存，完成后通过 link_cover 事件刷新。"""
        cu = str(cover_url or "").strip()
        pu = str(page_url or "").strip()
        if not hasattr(self, "lbl_link_cover"):
            return
        if not cu:
            self._reset_link_cover(T("该视频没有返回封面", "No cover returned for this video"))
            return
        if (not force and cu == getattr(self, "_link_cover_url", "")
                and (getattr(self, "_link_cover_pending_url", "") == cu
                     or (self.lbl_link_cover.pixmap() is not None and not self.lbl_link_cover.pixmap().isNull()))):
            return
        self._link_cover_url = cu
        try:
            self._link_cover_token = int(getattr(self, "_link_cover_token", 0) or 0) + 1
        except Exception:
            self._link_cover_token = 1
        token = self._link_cover_token
        cached = core.cached_link_cover_path(cu)
        if not cached and pu:
            cached = core.cached_link_cover_path(pu)
        if cached and self._display_link_cover_pixmap(cached, T("视频封面（已缓存）", "Video cover (cached)")):
            self._link_cover_pending_url = ""
            return
        self._link_cover_pending_url = cu
        self._set_link_cover_placeholder(T("正在缓存视频封面…", "Caching video cover…"))
        if hasattr(self, "lbl_link_cover_info"):
            self.lbl_link_cover_info.setText(T(
                "正在后台下载并缓存视频封面；无需等待，可先勾选要下载的条目。",
                "Downloading and caching the video cover in the background; you can check items meanwhile."))
        cfg_snapshot = dict(getattr(self, "cfg", {}) or {})

        def worker(url=cu, page=pu, tok=token):
            try:
                path = core.fetch_link_cover(url, cfg_snapshot, referer=page, page_url=page)
            except Exception:
                path = ""
            try:
                self.bridge.sig.emit("link_cover", {"token": tok, "url": url, "path": path})
            except Exception:
                pass

        try:
            threading.Thread(target=worker, daemon=True, name="link-cover").start()
        except Exception:
            self._on_link_cover({"token": token, "url": cu, "path": ""})

    def _on_link_cover(self, data):
        try:
            if not isinstance(data, dict):
                return
            if int(data.get("token") or -1) != int(getattr(self, "_link_cover_token", -1)):
                return
            url = str(data.get("url") or "")
            if url and url != getattr(self, "_link_cover_url", ""):
                return
            self._link_cover_pending_url = ""
            path = str(data.get("path") or "")
            if path and os.path.isfile(path) and self._display_link_cover_pixmap(
                    path, T("视频封面（已缓存）", "Video cover (cached)")):
                return
            self._set_link_cover_placeholder(T("封面缓存失败（可点击视频条目重试）",
                                               "Cover caching failed (click the video item to retry)"))
            if hasattr(self, "lbl_link_cover_info"):
                self.lbl_link_cover_info.setText(T(
                    "封面地址可能已过期或网络不可用；不影响勾选和下载视频。",
                    "The cover URL may have expired or the network is unavailable; checking and downloading videos are unaffected."))
        except Exception:
            pass

    def _update_link_lists_ui(self):
        if not hasattr(self, "lst_link_media"):
            return
        data = getattr(self, "_link_lists", None) or {}
        checked_map = getattr(self, "_link_checked", None)
        if not isinstance(checked_map, dict):
            checked_map = {}
            self._link_checked = checked_map
        for lk, zh, en in (("video", "视频", "Video"), ("audio", "音频", "Audio"),
                           ("bgm", "背景音乐", "Background music"), ("image", "图片", "Images")):
            items = list(data.get(lk) or [])
            checked = checked_map.setdefault(lk, set())
            checked.intersection_update(set(range(len(items))))
            head = (getattr(self, "lbl_link_media_head", {}) or {}).get(lk)
            if head is not None:
                head.setText("%s (%d)" % (T(zh, en), len(items)))
            lst = (getattr(self, "lst_link_media", {}) or {}).get(lk)
            if lst is not None:
                lst.blockSignals(True)
                try:
                    lst.clear()
                    for idx, it in enumerate(items):
                        # 标签按当前界面语言实时生成，切换英文后不再残留中文（L5）
                        if lk == "video":
                            # 视频优先显示平台原标题；旧任务/无标题时才回退“视频 N”。
                            # 通用回退标签不直接信任，避免切换英文后残留旧语言。
                            _vt = str(it.get("title") or "").strip()
                            _raw = str(it.get("label") or "").strip()
                            _is_generic = bool(re.match(r"^(?:视频|Video)\s*\d+$", _raw))
                            if _vt:
                                label = _vt if idx == 0 else "%s (%d)" % (_vt, idx + 1)
                            elif _raw and not _is_generic:
                                label = _raw
                            else:
                                label = TF("视频 {n}", "Video {n}", n=idx + 1)
                        elif lk == "image":
                            label = TF("图片 {n}", "Image {n}", n=idx + 1)
                        elif lk == "bgm":
                            label = T("背景音乐", "Background music")
                        elif lk == "audio":
                            if it.get("extract_audio"):
                                label = T("视频原声（提取音频）", "Original audio (extracted)")
                            else:
                                label = T("音频", "Audio")
                        else:
                            label = str(it.get("label") or "")
                        row = QListWidgetItem(label)
                        row.setData(Qt.UserRole, idx)
                        # 勾选模式：默认不勾选，用户点方框选择；NoSelection 禁用拖选/行选中，
                        # 保留 ItemIsSelectable 标志以确保 Qt 委托正常把鼠标事件送达复选框。
                        row.setFlags(row.flags() | Qt.ItemIsUserCheckable)
                        row.setCheckState(Qt.Checked if idx in checked else Qt.Unchecked)
                        if lk == "video":
                            cu = str(it.get("cover_url") or "")
                            row.setToolTip((cu + "\n" if cu else "") + str(it.get("url") or ""))
                        elif it.get("extract_audio"):
                            row.setToolTip(T("下载视频后自动提取完整原声（人声/解说），不会用背景音乐冒充",
                                             "Downloads the video then extracts the complete original audio (voice/narration); never substitutes background music"))
                        elif lk == "bgm":
                            row.setToolTip(T("平台单独提供的背景音乐/配乐，可与视频分开下载",
                                             "Background music supplied separately by the platform; downloadable independently from the video"))
                        elif lk == "audio":
                            row.setToolTip(T("独立音频文件，可直接下载", "Standalone audio file; download directly"))
                        elif lk == "image":
                            row.setToolTip(T("图集/图文帖中的图片，可单独或整组下载",
                                             "Image from an image post/gallery; downloadable individually or as a batch"))
                        lst.addItem(row)
                finally:
                    lst.blockSignals(False)
            self._sync_link_list_check_buttons(lk)
        try:
            self._refresh_link_media_statuses()
        except Exception:
            pass
        hint = getattr(self, "lbl_link_lists_hint", None)
        if hint is not None:
            if getattr(self, "_link_lists_busy", False):
                hint.setText(T("正在解析链接，请稍候…", "Parsing link…"))
            elif getattr(self, "_link_lists_error", ""):
                hint.setText(T("解析失败：", "Parse failed: ") + str(self._link_lists_error)[:240])
            elif getattr(self, "_link_lists_page_url", ""):
                _data = getattr(self, "_link_lists", None) or {}
                _msg = TF(
                    "{p} · {t} — 视频 {v} / 音频 {a} / 背景音乐 {b} / 图片 {i}（条目默认不下载；勾选想下载的条目后手动点「下载所选」，或点「全选」勾选整列后再点「下载所选」）",
                    "{p} · {t} — Video {v} / Audio {a} / Background music {b} / Images {i} (nothing downloads by default; check the items you want, then click \"Download selected\", or click \"Select all\" to check the whole column and then click \"Download selected\")",
                    p=getattr(self, "_link_lists_platform", "") or "-",
                    t=getattr(self, "_link_lists_title", "") or "-",
                    v=len(_data.get("video") or []), a=len(_data.get("audio") or []),
                    b=len(_data.get("bgm") or []), i=len(_data.get("image") or []))
                if getattr(self, "_link_lists_multi", False):
                    _msg += T("；一次解析一条，已解析第一条链接。", "; one link per parse; parsed the first link.")
                hint.setText(_msg)
            else:
                hint.setText(T("粘贴链接后点「解析媒体列表」，视频、音频、背景音乐、图片分开显示，可勾选后分别下载；视频优先显示原标题并缓存封面预览。",
                               "Paste a link and click \"Parse media lists\" to split video, audio, background music and images into separately downloadable lists; check items to download, and video items prefer the original title with a cached cover preview."))
        btn = getattr(self, "btn_link_parse", None)
        if btn is not None:
            busy = bool(getattr(self, "_link_lists_busy", False))
            btn.setEnabled(not busy)
            btn.setText(T("解析中…", "Parsing…") if busy else T("🔍 解析媒体列表", "🔍 Parse media lists"))

    def _link_media_status_display(self, status_key, progress=0):
        """返回 (可见状态文案, 颜色, 进度文案)。初始/未入队固定显示「未开始」。"""
        try:
            prog = max(0, min(100, int(round(float(progress or 0)))))
        except Exception:
            prog = 0
        table = {
            "not_started": (T("未开始", "Not started"), _status_color("not_started"), "-"),
            "queued": (T("排队中", "Queued"), _status_color("queued"), "-"),
            "downloading": (T("下载中", "Downloading"), _status_color("downloading"), ("%d%%" % prog) if prog > 0 else "0%"),
            "paused": (T("已暂挂", "Paused"), _status_color("paused"), ("%d%%" % prog) if prog > 0 else "-"),
            "saved": (T("已完成", "Completed"), _status_color("saved"), "100%"),
            "failed": (T("失败", "Failed"), _status_color("failed"), "-"),
            "cancelled": (T("已取消", "Cancelled"), _status_color("cancelled"), "-"),
            "skipped": (T("已跳过", "Skipped"), _status_color("skipped"), "-"),
        }
        return table.get(status_key, table["not_started"])

    def _link_media_status_snapshot(self):
        """汇总媒体列表每一行对应的当前状态：运行时队列优先，其次任务库的最新任务。"""
        out = {}
        page_url = str(getattr(self, "_link_lists_page_url", "") or "").strip()
        if not page_url:
            return out
        data = getattr(self, "_link_lists", None) or {}
        valid = {}
        for lk, items in data.items():
            for idx, it in enumerate(items or []):
                if isinstance(it, dict):
                    valid[(lk, int(idx))] = it
        if not valid:
            return out

        def _match_queue_item(it):
            if not isinstance(it, dict):
                return None
            if str(it.get("url") or "").strip() != page_url:
                return None
            try:
                mi = self._link_item_media(it)
            except Exception:
                mi = None
            if not isinstance(mi, dict):
                return None
            key = (str(mi.get("list_key") or ""), int(mi.get("index", 0) or 0))
            src = valid.get(key)
            if src is None or str(src.get("url") or "").strip() != str(mi.get("url") or "").strip():
                return None
            return key

        act = getattr(self, "_link_active", None)
        if isinstance(act, dict) and not act.get("_remove_intent"):
            k = _match_queue_item(act)
            if k is not None:
                try:
                    prog = int(round(float(getattr(self, "dl_pct", 0.0) or 0.0)))
                except Exception:
                    prog = 0
                out[k] = ("downloading", prog)
        for it in list(getattr(self, "_link_queue", []) or []):
            k = _match_queue_item(it)
            if k is not None and k not in out:
                out[k] = ("queued", 0)
        for it in list((getattr(self, "_link_paused", {}) or {}).values()):
            k = _match_queue_item(it)
            if k is not None and k not in out:
                prog = 0
                try:
                    prog = int(round(float(it.get("progress") or it.get("pct") or 0)))
                except Exception:
                    prog = 0
                out[k] = ("paused", prog)
        if _task_store is not None:
            try:
                enabled = bool(getattr(self, "_task_store_enabled", lambda: True)())
            except Exception:
                enabled = True
            if enabled:
                try:
                    tasks = _task_store.load_tasks(limit=0)
                except Exception:
                    tasks = []
                best = {}
                for t in tasks:
                    if not isinstance(t, dict):
                        continue
                    if str(t.get("url") or "").strip() != page_url:
                        continue
                    try:
                        mi = self._link_task_media_item(t)
                    except Exception:
                        mi = None
                    if not isinstance(mi, dict):
                        continue
                    key = (str(mi.get("list_key") or ""), int(mi.get("index", 0) or 0))
                    src = valid.get(key)
                    if src is None or str(src.get("url") or "").strip() != str(mi.get("url") or "").strip():
                        continue
                    if key in out:
                        continue
                    st = _hub.normalize_status(t.get("status"))
                    if st == "waiting":
                        sk = "not_started"
                    elif st == "queued":
                        sk = "queued"
                    elif st in ("downloading", "recording"):
                        sk = "downloading"
                    elif st == "paused":
                        sk = "paused"
                    elif st == "saved":
                        sk = "saved"
                    elif st == "failed":
                        sk = "failed"
                    elif st == "cancelled":
                        sk = "cancelled"
                    elif st == "skipped":
                        sk = "skipped"
                    else:
                        sk = "not_started"
                    try:
                        prog = int(round(float(t.get("progress") or 0)))
                    except Exception:
                        prog = 0
                    try:
                        ts = float(t.get("updated") or t.get("ts") or 0)
                    except Exception:
                        ts = 0.0
                    prev = best.get(key)
                    if prev is None or ts >= prev[2]:
                        best[key] = (sk, prog, ts)
                for key, (sk, prog, _ts) in best.items():
                    out[key] = (sk, prog)
        return out

    def _refresh_link_media_statuses(self):
        """就地刷新已解析媒体列表的「状态 / 进度」列，不清空行、不动勾选与封面。"""
        lists = getattr(self, "lst_link_media", None)
        if not isinstance(lists, dict) or not lists:
            return
        try:
            snap = self._link_media_status_snapshot()
        except Exception:
            snap = {}
        for lk, lst in lists.items():
            if lst is None:
                continue
            try:
                count = int(lst.count())
            except Exception:
                continue
            try:
                lst.blockSignals(True)
            except Exception:
                pass
            try:
                for i in range(count):
                    row = lst.item(i)
                    if row is None:
                        continue
                    try:
                        idx = int(row.data(Qt.UserRole))
                    except Exception:
                        idx = i
                    sk, prog = snap.get((lk, idx), ("not_started", 0))
                    label, color, prog_txt = self._link_media_status_display(sk, prog)
                    try:
                        if (row.data(_LINK_ROW_STATUS_KEY_ROLE) == sk
                                and row.data(_LINK_ROW_STATUS_ROLE) == label
                                and row.data(_LINK_ROW_COLOR_ROLE) == color
                                and row.data(_LINK_ROW_PROGRESS_ROLE) == prog_txt):
                            continue
                        row.setData(_LINK_ROW_STATUS_KEY_ROLE, sk)
                        row.setData(_LINK_ROW_STATUS_ROLE, label)
                        row.setData(_LINK_ROW_COLOR_ROLE, color)
                        row.setData(_LINK_ROW_PROGRESS_ROLE, prog_txt)
                    except Exception:
                        pass
                try:
                    lst.viewport().update()
                except Exception:
                    pass
            finally:
                try:
                    lst.blockSignals(False)
                except Exception:
                    pass

    def parse_link_lists(self):
        """后台解析当前输入框第一条链接，填充 视频 / 音频 / 背景音乐 / 图片 四个列表。"""
        if getattr(self, "_link_lists_busy", False):
            self.set_msg(T("正在解析上一条链接，请稍候。", "Still parsing the previous link; please wait."), ok=True)
            return
        urls = self._extract_link_urls(self._link_input_text().strip())
        if not urls:
            QMessageBox.information(self, T("没有链接", "No link"),
                                    T("请先在输入框粘贴一条视频链接，再点「解析媒体列表」。",
                                      "Paste a video link first, then click \"Parse media lists\"."))
            return
        page_url = urls[0]
        try:
            self._link_lists_token = int(getattr(self, "_link_lists_token", 0) or 0) + 1
        except Exception:
            self._link_lists_token = 1
        token = self._link_lists_token
        self._link_lists_busy = True
        self._link_lists = {"video": [], "audio": [], "bgm": [], "image": []}
        self._link_checked = {}
        self._link_lists_page_url = page_url
        self._link_lists_title = ""
        self._link_lists_platform = ""
        self._link_lists_msg = ""
        self._link_lists_error = ""
        self._link_lists_cover_url = ""
        self._link_lists_multi = len(urls) > 1
        self._reset_link_cover(T("正在解析链接并缓存封面…", "Parsing link and caching cover…"))
        self._update_link_lists_ui()
        cfg_snapshot = dict(self.cfg)
        try:
            self.txt_dl.append(TF("正在解析媒体列表：{u}", "Parsing media lists: {u}", u=page_url))
        except Exception:
            pass

        def worker():
            try:
                res = core.preview_link_media_lists(page_url, cfg_snapshot)
            except Exception as e:
                res = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
            if not isinstance(res, dict):
                res = {"ok": False, "error": "解析组件返回了无效结果"}
            self.bridge.sig.emit("link_lists_done", (token, page_url, res))

        try:
            threading.Thread(target=worker, daemon=True, name="link-lists-parse").start()
        except Exception as e:
            self._link_lists_busy = False
            self._link_lists_msg = T("启动解析线程失败：", "Failed to start parser thread: ") + str(e)
            self._update_link_lists_ui()

    def _on_link_lists_done(self, data):
        try:
            token, page_url, res = data
        except Exception:
            return
        if token != getattr(self, "_link_lists_token", -1):
            return
        self._link_lists_busy = False
        if not isinstance(res, dict) or not res.get("ok"):
            err = str((res or {}).get("error") or T("未知错误", "Unknown error"))
            self._link_lists = {"video": [], "audio": [], "bgm": [], "image": []}
            self._link_lists_page_url = str(page_url or "")
            self._link_lists_title = ""
            self._link_lists_platform = ""
            self._link_lists_error = err[:400]
            self._link_lists_msg = ""
            self._link_lists_cover_url = ""
            self._link_checked = {}
            self._reset_link_cover(T("解析失败，暂无封面预览", "Parse failed; no cover preview"))
            self._update_link_lists_ui()
            try:
                self.txt_dl.append(T("✖ 媒体列表解析失败：", "✖ Media list parse failed: ") + err[:300])
            except Exception:
                pass
            return
        def _clean(key):
            out = []
            for it in (res.get(key) or []):
                if not isinstance(it, dict) or not str(it.get("url") or "").startswith(("http://", "https://")):
                    continue
                _def_label = {
                    "video": TF("视频 {n}", "Video {n}", n=len(out) + 1),
                    "audio": T("音频", "Audio"),
                    "bgm": T("背景音乐", "Background music"),
                    "image": TF("图片 {n}", "Image {n}", n=len(out) + 1),
                }.get(key, key)
                d = {
                    "url": str(it.get("url") or ""),
                    "kind": str(it.get("kind") or (
                        "video" if key == "video" else "image" if key == "image" else "audio")),
                    "role": str(it.get("role") or key),
                    "extract_audio": bool(it.get("extract_audio")),
                    "list_key": key,
                    "index": len(out),
                    "label": str(it.get("label") or "")[:120] or _def_label,
                    "title": str(it.get("title") or "")[:240],
                    "cover_url": str(it.get("cover_url") or res.get("cover_url") or "")[:1024],
                }
                out.append(d)
            return out
        self._link_lists = {"video": _clean("video"), "audio": _clean("audio"),
                            "bgm": _clean("bgm"), "image": _clean("image")}
        self._link_checked = {}
        self._link_lists_page_url = str(page_url or "")
        self._link_lists_platform = str(res.get("platform") or "")
        self._link_lists_title = str(res.get("title") or "")
        self._link_lists_cover_url = str(res.get("cover_url") or "")
        self._link_lists_error = ""
        _v, _a, _b, _i = (len(self._link_lists["video"]), len(self._link_lists["audio"]),
                          len(self._link_lists["bgm"]), len(self._link_lists["image"]))
        _msg = TF("{p} · {t} — 视频 {v} / 音频 {a} / 背景音乐 {b} / 图片 {i}（条目默认不下载；勾选想下载的条目后手动点「下载所选」，或点「全选」勾选整列后再点「下载所选」）",
                  "{p} · {t} — Video {v} / Audio {a} / Background music {b} / Images {i} (nothing downloads by default; check the items you want, then click \"Download selected\", or click \"Select all\" to check the whole column and then click \"Download selected\")",
                  p=self._link_lists_platform or "-", t=self._link_lists_title or "-",
                  v=_v, a=_a, b=_b, i=_i)
        if getattr(self, "_link_lists_multi", False):
            _msg += T("；一次解析一条，已解析第一条链接。", "; one link per parse; parsed the first link.")
        self._link_lists_msg = _msg
        self._update_link_lists_ui()
        _cover0 = str(getattr(self, "_link_lists_cover_url", "") or "")
        if not _cover0:
            for _vit in (self._link_lists.get("video") or []):
                if str(_vit.get("cover_url") or "").strip():
                    _cover0 = str(_vit.get("cover_url") or "").strip()
                    break
        self._show_link_cover(_cover0, str(page_url or ""))
        try:
            self.txt_dl.append(T("✔ 媒体列表解析完成：", "✔ Media lists parsed: ") + _msg)
        except Exception:
            pass

    def _selected_link_list_items(self, list_key):
        """返回该列表里所有已勾选（复选框 Checked）的条目，按列表顺序排列。"""
        items = list((getattr(self, "_link_lists", {}) or {}).get(list_key) or [])
        checked = (getattr(self, "_link_checked", {}) or {}).get(list_key) or set()
        out = []
        for idx in sorted(i for i in checked if isinstance(i, int) and 0 <= i < len(items)):
            out.append(items[idx])
        return out

    def _download_link_list(self, list_key, download_all=False, from_double_click=False,
                            clicked_item=None):
        # download_all 仅为兼容旧调用保留；v6.0.9 起任何下载都只下载已勾选条目，
        # 不再存在“未勾选也整列直接下载”的绕过路径（全选按钮只负责勾选）。
        page_url = str(getattr(self, "_link_lists_page_url", "") or "").strip()
        items = list((getattr(self, "_link_lists", {}) or {}).get(list_key) or [])
        if not page_url or not items:
            QMessageBox.information(
                self, T("还没有可下载条目", "No downloadable items"),
                T("请先在输入框粘贴链接并点「解析媒体列表」，等下方列表出现条目后再下载。",
                  "Paste a link and click \"Parse media lists\"; download after items appear in the lists."))
            return
        if from_double_click and clicked_item is not None:
            chosen = []
            try:
                idx = int(clicked_item.data(Qt.UserRole))
                if 0 <= idx < len(items) and idx in ((getattr(self, "_link_checked", {}) or {}).get(list_key) or set()):
                    chosen = [items[idx]]
            except Exception:
                chosen = []
            if not chosen:
                chosen = self._selected_link_list_items(list_key)
        else:
            chosen = self._selected_link_list_items(list_key)
        if not chosen:
            QMessageBox.information(
                self, T("请先勾选条目", "Check an item first"),
                T("请先在对应列表里勾选要下载的条目（点条目前的方框，可隔一个点一个；也可点「全选」勾选整列），勾选后再点「下载所选」。",
                  "Check the item(s) to download in the list (tick the boxes—any pattern is fine—or click \"Select all\"), then click \"Download selected\"."))
            return
        try:
            os.makedirs(self.cfg["link_dir"], exist_ok=True)
        except Exception as e:
            QMessageBox.critical(self, T("目录不可用", "Folder unavailable"),
                                 TF("链接下载目录无法创建：{e}", "Could not create the link download folder: {e}", e=e))
            return
        jobs = []
        for it in chosen:
            mi = dict(it)
            mi["list_key"] = list_key
            _cu = str(mi.get("cover_url") or getattr(self, "_link_lists_cover_url", "") or "")
            if _cu:
                mi["cover_url"] = _cu
            jobs.append({"url": page_url, "media_item": mi,
                         "title": str(getattr(self, "_link_lists_title", "") or ""),
                         "cover_url": _cu})
        if core.queue_paused():
            added = self._enqueue_link_jobs(jobs, pump=False)
            if added:
                self.set_msg(TF("保存队列已暂停：已加入 {n} 个列表条目，点「继续保存队列」后开始下载。",
                                "Save queue is paused: added {n} list item(s). Click \"Resume queue\" to start.",
                                n=added), ok=True)
            else:
                self.set_msg(T("所选条目已经在下载队列里了。", "The selected item(s) are already in the download queue."), ok=True)
        else:
            added = self._enqueue_link_jobs(jobs, pump=True)
            if added:
                self.set_msg(TF("已加入 {n} 个列表条目到下载队列。",
                                "{n} list item(s) added to the download queue.", n=added), ok=True)
            else:
                self.set_msg(T("所选条目已经在下载队列里了。", "The selected item(s) are already in the download queue."), ok=True)

    def _update_link_queue_ui(self):
        try:
            if not hasattr(self, "lst_link_queue"):
                return
            self.lst_link_queue.clear()
            active = getattr(self, "_link_active", None)
            q = list(getattr(self, "_link_queue", []) or [])
            if active:
                it = QListWidgetItem(TF("正在下载：{u}", "Downloading: {u}", u=self._link_queue_display(active)))
                it.setForeground(QColor(_status_color("active")))
                self.lst_link_queue.addItem(it)
            for i, item in enumerate(q, 1):
                it = QListWidgetItem(TF("等待 {n}：{u}", "Waiting {n}: {u}", n=i, u=self._link_queue_display(item)))
                it.setForeground(QColor(_status_color("pending")))
                self.lst_link_queue.addItem(it)
            paused_items = list((getattr(self, "_link_paused", {}) or {}).values())
            for item in paused_items:
                it = QListWidgetItem(TF("已暂挂：{u}", "Paused: {u}", u=self._link_queue_display(item)))
                it.setForeground(QColor(_status_color("paused")))
                self.lst_link_queue.addItem(it)
            try:
                self.lbl_dl_queue.setText(TF("进行中 {a} · 等待 {q} · 暂挂 {p}", "Active {a} · Waiting {q} · Paused {p}",
                                               a=1 if active else 0, q=len(q), p=len(paused_items)))
                self.btn_dl_clear.setEnabled(bool(q))
            except Exception:
                pass
        except Exception:
            pass
        try:
            self._refresh_link_media_statuses()
        except Exception:
            pass

    def _sync_persist_queue(self, remove_url=None, remove_key=None):
        """把内存链接队列同步到 capture/link_queue.json（媒体列表条目按“页面URL+列表类型/序号/媒体URL”区分）。"""
        try:
            import automation as auto

            def _mut(items):
                items = list(items or [])
                if remove_key:
                    items = [it for it in items if self._link_queue_key(it) != remove_key]
                elif remove_url:
                    # 兼容旧调用：只移除普通（无媒体选择）的同 URL 项，避免误删同页其它列表条目
                    items = [it for it in items
                             if not (it.get("url") == remove_url and self._link_item_media(it) is None)]
                active = getattr(self, "_link_active", None)
                active_key = self._link_queue_key(active) if active else ""
                paused_items = list((getattr(self, "_link_paused", {}) or {}).values())
                paused_keys = {self._link_queue_key(p) for p in paused_items if p}
                paused_keys.discard("")
                local = {}
                for it in list(getattr(self, "_link_queue", []) or []):
                    k = self._link_queue_key(it)
                    if k and k != active_key and k != remove_key and k not in paused_keys:
                        local[k] = it
                if paused_keys:
                    items = [it for it in items if self._link_queue_key(it) not in paused_keys]
                known = {self._link_queue_key(it) for it in items}
                # 已存在的队列项：若本地显式指定了非默认优先级（如导入清单为 high），同步升级
                for it in items:
                    it_local = local.get(self._link_queue_key(it))
                    if it_local:
                        pr = it_local.get("priority") or "normal"
                        if pr != "normal":
                            it["priority"] = auto.normalize_priority(pr)
                        if it_local.get("ssrf_strict"):
                            it["ssrf_strict"] = True
                for k, it in local.items():
                    if k not in known:
                        raw = {"url": it.get("url") or "", "priority": it.get("priority") or "normal"}
                        if it.get("ssrf_strict"):
                            raw["ssrf_strict"] = True
                        mi = self._link_item_media(it)
                        if mi:
                            raw["media_item"] = mi
                        items, new_it = auto.queue_add(items, raw)
                        if new_it:
                            known.add(k)
                items = auto.sort_queue_by_priority([it for it in items if it.get("status") == "queued"])
                return items[:500]
            auto.update_queue(_mut)
        except Exception:
            pass

    def _restore_link_queue(self):
        """启动时恢复上次未完成的持久化队列（不立刻开始，由 _auto_tick / 用户操作继续）。
        复用任务库里的原 task_id/run_id，避免重启后出现新旧两套 queued 占位行；
        上次下载到一半被强退的链接任务没有活动进程，标记为失败并提示可重试，避免永远卡在 downloading。"""
        try:
            import automation as auto
            items = auto.load_queue()
            queued = [it for it in items if it.get("status") == "queued"]
            pending = []
            prio = {}
            seen_keys = set()
            for it in queued:
                u = str(it.get("url") or "").strip()
                if not u:
                    continue
                mi = self._link_item_media(it)
                key = self._link_queue_key(u, mi)
                if not key or key in seen_keys:
                    continue
                seen_keys.add(key)
                job = {"url": u, "priority": it.get("priority") or "normal"}
                if it.get("ssrf_strict"):
                    job["ssrf_strict"] = True
                if mi:
                    job["media_item"] = mi
                pending.append(job)
                prio[key] = it.get("priority") or "normal"
            hints = {}
            paused_keys = set()
            now = time.time()
            if _task_store is not None and self._task_store_enabled():
                try:
                    old = _task_store.load_tasks(limit=0, source="link")
                except Exception:
                    old = []
                for t in old:
                    u = str((t or {}).get("url") or "").strip()
                    st = str((t or {}).get("status") or "").lower()
                    if not u:
                        continue
                    tid_old = str(t.get("id") or "")
                    mi = self._link_task_media_item(t)
                    key = self._link_queue_key(u, mi)
                    if st in ("downloading", "recording"):
                        # 上一次进程已退出，GUI 链接任务不可能仍在运行
                        self._task_upsert_safe(tid_old, status="failed",
                                               err="上次下载被中断，可点重试重新下载",
                                               detail="上次下载被中断", finished=now, updated=now,
                                               run_id=t.get("run_id") or "")
                        continue
                    if st == "paused":
                        if key in paused_keys:
                            self._task_upsert_safe(tid_old, status="cancelled",
                                                   err="重复暂挂占位已清理", why="重复暂挂占位已清理",
                                                   finished=now, updated=now, bump_run=True)
                            continue
                        paused_keys.add(key)
                        if not hasattr(self, "_link_paused") or self._link_paused is None:
                            self._link_paused = {}
                        try:
                            host = urllib.parse.urlparse(u).hostname or "链接下载"
                        except Exception:
                            host = "链接下载"
                        _pi = {
                            "seq": 0, "url": u, "task_id": tid_old,
                            "run_id": str(t.get("run_id") or ""),
                            "cancel": threading.Event(), "proc_holder": {},
                            "site": host, "priority": "normal",
                        }
                        if t.get("ssrf_strict"):
                            _pi["ssrf_strict"] = True
                        if mi:
                            _pi["media_item"] = mi
                        self._link_paused[tid_old] = _pi
                        continue
                    if st == "queued":
                        if key in hints:
                            # 同一 URL/同一条目的历史重复排队占位：清理多余行
                            self._task_upsert_safe(tid_old, status="cancelled",
                                                   err="重复队列占位已清理", why="重复队列占位已清理",
                                                   finished=now, updated=now, bump_run=True)
                            continue
                        hints[key] = t
                        if t.get("ssrf_strict"):
                            for _pj in pending:
                                if self._link_queue_key(_pj) == key:
                                    _pj["ssrf_strict"] = True
                                    break
                        if key not in seen_keys:
                            seen_keys.add(key)
                            job = {"url": u, "priority": "normal", "task_hint": t}
                            if t.get("ssrf_strict"):
                                job["ssrf_strict"] = True
                            if mi:
                                job["media_item"] = mi
                            pending.append(job)
                            prio[key] = "normal"
            # v6.0.0 曾把自动保存/深度嗅探重试误塞进持久化链接队列（只记录 URL，没有 headers/save_dir）。
            # 升级恢复时若同一 URL 没有真实链接任务、却有没跑完的 worker 任务，则不要按链接目录
            # 重新下载；把该 worker 任务落为失败并提示重试，重试会回到 worker 保留完整上下文。
            legacy_skip_keys = set()
            legacy_stale_keys = set()
            if pending and _task_store is not None and self._task_store_enabled():
                try:
                    _all_ts = _task_store.load_tasks(limit=0)
                except Exception:
                    _all_ts = []
                link_keys_any = set()
                worker_by_key = {}
                worker_terminal_by_key = {}
                for _t in _all_ts or []:
                    _u = str((_t or {}).get("url") or "").strip()
                    if not _u:
                        continue
                    _k = self._link_queue_key(_u, self._link_task_media_item(_t))
                    if not _k:
                        continue
                    _src = str((_t or {}).get("source") or "").strip().lower()
                    if _src == "link":
                        link_keys_any.add(_k)
                    elif MainWindow._task_queue_backend(self, _t) == "worker":
                        _st_t = str((_t or {}).get("status") or "").strip().lower()
                        if _st_t in ("waiting", "queued", "paused", "downloading", "recording"):
                            worker_by_key.setdefault(_k, _t)
                        elif _st_t in ("saved", "failed", "cancelled", "skipped"):
                            # v6.0.0 把自动保存任务误加入链接队列后：取消/失败/跳过/已完成只会留任务库结果，
                            # 旧 link_queue.json 却可能还留着排队项；升级后绝不能把已结束任务重新下载。
                            worker_terminal_by_key.setdefault(_k, _t)
                for _pj in list(pending):
                    _pk = self._link_queue_key(_pj)
                    if not _pk or _pk in link_keys_any:
                        continue
                    if _pk in worker_by_key:
                        legacy_skip_keys.add(_pk)
                    elif _pk in worker_terminal_by_key:
                        legacy_stale_keys.add(_pk)
                legacy_all_keys = legacy_skip_keys | legacy_stale_keys
                if legacy_all_keys:
                    pending = [j for j in pending if self._link_queue_key(j) not in legacy_all_keys]
                    prio = {k: pr for k, pr in prio.items() if k not in legacy_all_keys}
                    hints = {k: v for k, v in hints.items() if k not in legacy_all_keys}
                    for _k in legacy_skip_keys:
                        _wt = worker_by_key.get(_k) or {}
                        _wtid = str(_wt.get("id") or "")
                        if not _wtid or _wtid in paused_keys:
                            continue
                        _wst = str(_wt.get("status") or "").strip().lower()
                        if _wst in ("saved", "cancelled", "failed", "skipped"):
                            continue
                        self._task_upsert_safe(
                            _wtid, status="failed",
                            err="旧版本把自动保存重试误加入链接队列；未按错误目录下载，请重新重试（会保留原保存目录与请求上下文）",
                            why="旧版本跨队列任务已迁移",
                            detail="旧版本跨队列任务已跳过，请重新重试",
                            finished=now, updated=now, run_id=_wt.get("run_id") or "")
                    try:
                        auto.update_queue(lambda items: [it for it in items
                                                         if self._link_queue_key(it) not in legacy_all_keys])
                    except Exception:
                        pass
            # DB 明确为 paused 的链接不再从旧持久化队列复活成 queued（老版本暂停时没清 link_queue.json）
            if paused_keys:
                pending = [j for j in pending if self._link_queue_key(j) not in paused_keys]
                prio = {k: pr for k, pr in prio.items() if k not in paused_keys}
            if pending:
                self._enqueue_mixed_jobs(pending, pump=False, priority_by_key=prio,
                                         hints_by_key=hints)
                self.set_msg(TF("已恢复上次未完成的 {n} 条下载队列", "{n} unfinished queued download(s) restored", n=len(pending)), ok=True)
            # 任务库里没被真正恢复到内存队列的残留 queued/downloading/recording 行：纠正掉，避免永远卡在进行中
            self._reconcile_link_tasks_after_restore(now=now)
            if paused_keys:
                try:
                    self._sync_persist_queue()
                except Exception:
                    pass
                self._update_link_queue_ui()
            try:
                if hasattr(self, "tree_hub"):
                    self.refresh_downloads(force=True)
            except Exception:
                pass
        except Exception:
            pass

    def _reconcile_link_tasks_after_restore(self, now=None):
        """启动恢复后对任务库做一次对账：内存队列/暂挂/下载中之外，不允许残留链接任务占位。"""
        if _task_store is None or not self._task_store_enabled():
            return 0
        now = time.time() if now is None else float(now)
        live_ids = set()
        try:
            if getattr(self, "_link_active", None):
                live_ids.add(str((self._link_active or {}).get("task_id") or ""))
            for it in list(getattr(self, "_link_queue", []) or []):
                live_ids.add(str((it or {}).get("task_id") or ""))
            for it in (getattr(self, "_link_paused", {}) or {}).values():
                live_ids.add(str((it or {}).get("task_id") or ""))
        except Exception:
            pass
        live_ids.discard("")
        try:
            tasks = _task_store.load_tasks(limit=0, source="link")
        except Exception:
            return 0
        fixed = 0
        try:
            known_keys = self._link_known_keys()
        except Exception:
            known_keys = set()
        for t in tasks or []:
            tid = str((t or {}).get("id") or "")
            if not tid or tid in live_ids:
                continue
            st = str((t or {}).get("status") or "").lower()
            url = str((t or {}).get("url") or "").strip()
            if st in ("downloading", "recording"):
                self._task_upsert_safe(tid, status="failed", err="上次下载被中断，可点重试重新下载",
                                       why="上次下载被中断", detail="上次下载被中断", finished=now, updated=now,
                                       run_id=t.get("run_id") or "")
                fixed += 1
            elif st == "queued":
                _key = self._link_queue_key(url, self._link_task_media_item(t))
                if _key and _key in known_keys:
                    self._task_upsert_safe(tid, status="cancelled", err="重复排队占位已清理",
                                           why="重复排队占位已清理", finished=now, updated=now,
                                           run_id=t.get("run_id") or "", bump_run=True)
                else:
                    self._task_upsert_safe(tid, status="failed", err="上次排队已中断，可点重试重新下载",
                                           why="上次排队已中断", detail="上次排队已中断", finished=now, updated=now,
                                           run_id=t.get("run_id") or "")
                fixed += 1
        return fixed

    def _recover_stale_worker_tasks(self, worker_alive=False):
        """启动时纠正上次崩溃/强杀遗留的非链接任务（worker 没在运行才处理，避免误伤后台真在跑的任务）。"""
        if worker_alive or _task_store is None or not self._task_store_enabled():
            return 0
        now = time.time()
        try:
            tasks = _task_store.load_tasks(limit=0)
        except Exception:
            return 0
        fixed = 0
        for t in tasks or []:
            tid = str((t or {}).get("id") or "")
            if not tid:
                continue
            src = str((t or {}).get("source") or "").strip().lower()
            if src == "link":
                continue  # 链接任务由 _restore_link_queue 精确复用/对账
            st = str((t or {}).get("status") or "").lower()
            if st not in ("downloading", "recording", "queued", "waiting"):
                continue
            self._task_upsert_safe(tid, status="failed", err="上次任务被中断，可点重试重新下载",
                                   why="上次任务被中断", detail="上次任务被中断", finished=now, updated=now,
                                   run_id=t.get("run_id") or "")
            fixed += 1
        return fixed

    def _sched_status_text(self, due_count, rejected):
        """生成定时任务页的状态文本：含拒绝原因，便于用户看到被跳过的计划。"""
        parts = []
        if due_count:
            parts.append(TF("已触发 {n} 个到期任务并加入链接下载队列。",
                            "Fired {n} due task(s) and added them to the link download queue.",
                            n=due_count))
        if rejected:
            details = []
            for r in rejected[:3]:
                sch = (r or {}).get("schedule") or {}
                title = str(sch.get("title") or sch.get("url") or sch.get("id") or "").strip()
                err = str((r or {}).get("error") or "validation failed").strip()
                details.append(("%s：%s" % (title, err)) if title else err)
            more = "…" if len(rejected) > 3 else ""
            parts.append(TF("已跳过 {n} 个未通过校验的到期计划：{d}{more}",
                            "Skipped {n} due schedule(s) failing validation: {d}{more}",
                            n=len(rejected), d="；".join(details), more=more))
        return " ".join(parts)

    def _auto_sched_show_error(self, message):
        """把定时任务后台校验/入队异常显示到界面与日志，不弹阻塞对话框。"""
        msg = str(message or "定时任务处理失败")
        try:
            if hasattr(self, "lbl_sched_msg"):
                self.lbl_sched_msg.setText(msg)
        except Exception:
            pass
        try:
            if hasattr(self, "txt_dl"):
                self.txt_dl.append(msg)
        except Exception:
            pass
        try:
            self.set_msg(msg, ok=False)
        except Exception:
            pass

    def _complete_due_schedules(self, payload):
        """在 GUI 线程完成计划确认、入队与消费事务。

        P3-02（enhanced10）：后台线程只校验候选，不再提前消费计划；这里先在锁内
        乐观复核候选仍存在、未被修改且仍到期，入队成功后才写 last_run/禁用一次性
        计划。信号失联/窗口关闭/入队失败/入队返回 0 时计划保持可触发；兼容旧式
        已预消费 payload（history 非空时失败仍按 history 精确回滚）。
        """
        payload = payload if isinstance(payload, dict) else {}
        if not payload.get("ok"):
            MainWindow._auto_sched_show_error(self, TF("定时任务校验失败：{e}", "Schedule validation failed: {e}",
                                                       e=payload.get("error") or "unknown error"))
            return
        legacy_preconsumed = "candidates" not in payload
        rejected = list(payload.get("rejected") or [])
        legacy_history = list(payload.get("history") or [])
        if getattr(self, "_closing", False):
            # 窗口正在关闭：绝不消费新候选；旧式已预消费 payload 立即回滚。
            if legacy_preconsumed and legacy_history:
                try:
                    import automation as auto
                    auto.restore_consumed_schedules(legacy_history)
                except Exception:
                    pass
            return
        try:
            now_val = float(payload.get("now")) if payload.get("now") is not None else time.time()
        except Exception:
            now_val = time.time()
        history = []
        if legacy_preconsumed:
            due = [dict(x) for x in (payload.get("due") or []) if isinstance(x, dict)]
            history = legacy_history
        else:
            cands = [dict(x) for x in (payload.get("candidates") or []) if isinstance(x, dict)]
            due = []
            if cands:
                try:
                    import automation as auto
                    due = auto.confirm_due_schedules(cands, now=now_val) or []
                except Exception as e:
                    MainWindow._auto_sched_show_error(
                        self, TF("定时任务状态复核失败：{e}", "Schedule state check failed: {e}",
                                 e="%s: %s" % (type(e).__name__, e)))
                    try:
                        if hasattr(self, "tree_schedules"):
                            self._refresh_schedules_ui()
                    except Exception:
                        pass
                    return
        new_urls = []
        strict_by_url = {}
        for s in due:
            if not isinstance(s, dict):
                continue
            u = str(s.get("url") or "").strip()
            if not u:
                continue
            if u not in strict_by_url:
                new_urls.append(u)
            if s.get("ssrf_strict"):
                strict_by_url[u] = True
            elif u not in strict_by_url:
                strict_by_url[u] = False
        # 已经在本机队列/暂存/下载中的 URL 视为计划已满足，不重复入队；
        # 其余 URL 必须真正被队列接受，才允许消费计划。
        try:
            known_keys = self._link_known_keys() if hasattr(self, "_link_known_keys") else set()
        except Exception:
            known_keys = set()
        pending_urls = []
        for u in new_urls:
            try:
                key = self._link_queue_key(u, None) if hasattr(self, "_link_queue_key") else u
            except Exception:
                key = u
            if key and key in known_keys:
                continue
            pending_urls.append(u)
        enqueue_error = ""
        added = None
        if pending_urls:
            try:
                # 这里的 URL 已在后台校验通过；pump=False 等计划消费提交后再启动队列。
                added = self._enqueue_link_urls(pending_urls, pump=False, strict_by_url=strict_by_url,
                                                prevalidated=True)
                if isinstance(added, int) and added < len(pending_urls):
                    enqueue_error = TF("队列未接受全部计划任务（{a}/{n}）",
                                       "Queue accepted only {a}/{n} scheduled task(s)",
                                       a=added, n=len(pending_urls))
            except Exception as e:
                enqueue_error = "%s: %s" % (type(e).__name__, e)
        if enqueue_error:
            restored = 0
            rollback_err = ""
            if history:
                try:
                    import automation as auto
                    restored = auto.restore_consumed_schedules(history)
                except Exception as e:
                    rollback_err = "%s: %s" % (type(e).__name__, e)
            msg = TF("定时任务入队失败，已回滚 {r} 个计划状态：{e}",
                     "Failed to queue scheduled task(s); rolled back {r} schedule(s): {e}",
                     r=restored, e=enqueue_error)
            if rollback_err:
                msg += TF("（回滚失败：{e}）", " (rollback failed: {e})", e=rollback_err)
            MainWindow._auto_sched_show_error(self, msg)
            try:
                if hasattr(self, "tree_schedules"):
                    self._refresh_schedules_ui()
            except Exception:
                pass
            return
        # 入队已被接受（或目标本来就在队列中）：此时才消费计划。
        if not legacy_preconsumed and due:
            try:
                import automation as auto
                auto.consume_due_schedules(due, now=now_val, history=history)
            except Exception as e:
                # 队列已持久接受任务；计划未写入消费标记时下一轮会识别已在队列并补记，
                # 不会重复入队，也不会静默丢计划。
                MainWindow._auto_sched_show_error(
                    self, TF("计划已入队但状态写入失败，将在下一轮自动补记：{e}",
                             "Task queued but schedule state could not be saved; it will be reconciled next tick: {e}",
                             e="%s: %s" % (type(e).__name__, e)))
        if pending_urls:
            try:
                # 全局保存队列暂停时不绕过暂停开关，等用户点“继续保存队列”再启动
                _kick_link_pump(self)
            except Exception:
                pass
        msg = MainWindow._sched_status_text(self, len(due), rejected)
        if msg:
            try:
                if hasattr(self, "lbl_sched_msg"):
                    self.lbl_sched_msg.setText(msg)
            except Exception:
                pass
            if due or rejected:
                try:
                    if hasattr(self, "txt_dl"):
                        self.txt_dl.append(msg)
                except Exception:
                    pass
            if rejected:
                try:
                    self.set_msg(msg, ok=False)
                except Exception:
                    pass
        try:
            if hasattr(self, "tree_schedules"):
                self._refresh_schedules_ui()
        except Exception:
            pass

    def _auto_sched_worker(self, now, history=None, rejected=None):
        """后台线程：只做到期候选的 SSRF/DNS 校验，绝不提前消费或改写计划状态。

        返回的 payload 同时保留 ``candidates`` 与兼容字段 ``due``（均仅表示已校验
        通过的候选）；消费与入队事务全部由 GUI 线程在 ``_complete_due_schedules``
        内完成，信号失联或窗口关闭时计划仍保持到期可触发。
        """
        import automation as auto
        import ssrf_guard as _ssrf
        if rejected is None:
            rejected = []
        if history is None:
            history = []

        def _schedule_validator(s):
            _u = str((s or {}).get("url") or "")
            _strict = bool((s or {}).get("ssrf_strict"))
            return _ssrf.url_error(_u, allow_private=not _strict, strict_dns=_strict,
                                   dns_timeout=_ssrf.DNS_TIMEOUT) or ""
        try:
            snapshots = auto.preview_due_schedules(now=now) or []
            validated = []
            for s in snapshots:
                verdict = _schedule_validator(s)
                if verdict:
                    rejected.append({"schedule": dict(s), "error": verdict})
                else:
                    validated.append(dict(s))
            payload = {"ok": True, "candidates": validated, "due": validated,
                       "rejected": rejected, "history": [], "now": now}
        except Exception as e:
            payload = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
        try:
            self.bridge.sig.emit("auto_schedules_done", payload)
        except Exception:
            # 信号不可用（窗口关闭/已销毁）：候选未被消费，下次启动仍会触发。
            try:
                self._auto_sched_busy = False
            except Exception:
                pass

    def _launch_auto_sched_worker(self, now):
        if getattr(self, "_auto_sched_busy", False):
            return False
        self._auto_sched_busy = True
        history = []
        rejected = []
        try:
            t = threading.Thread(target=MainWindow._auto_sched_worker,
                                 args=(self, now, history, rejected),
                                 daemon=True, name="vcg-schedule-validate")
            t.start()
            return True
        except Exception as e:
            self._auto_sched_busy = False
            MainWindow._auto_sched_show_error(self, TF("定时任务校验线程启动失败：{e}",
                                                       "Failed to start schedule validation thread: {e}",
                                                       e="%s: %s" % (type(e).__name__, e)))
            return False

    def _auto_schedules_done(self, payload):
        self._auto_sched_busy = False
        if getattr(self, "_closing", False):
            # 正在关闭：不消费任何候选，计划留待下次启动处理。
            return
        if not isinstance(payload, dict):
            MainWindow._auto_sched_show_error(self, TF("定时任务校验失败：无效结果", "Schedule validation failed: invalid result"))
            return
        MainWindow._complete_due_schedules(self, payload)

    def _auto_tick(self):
        """v5.1.0：每 15 秒执行到期定时任务、扫描目录监控，并继续队列。

        P3-01/P3-02（enhanced10）：计划快照读取后立即释放文件锁，DNS/媒体校验在锁外
        完成；含严格计划时整批交给后台线程校验，GUI 线程只做锁内乐观复核、入队与消费。
        """
        try:
            if getattr(self, "_closing", False):
                return
            import automation as auto
            if self.cfg.get("schedule_enabled", True):
                try:
                    import ssrf_guard as _ssrf
                    now = time.time()
                    scheds = auto.load_schedules() or []
                    strict_due = [s for s in scheds
                                  if bool((s or {}).get("ssrf_strict")) and auto.schedule_due(s, now)]
                    if strict_due:
                        MainWindow._launch_auto_sched_worker(self, now)
                    else:
                        candidates = auto.preview_due_schedules(now=now) or []
                        if any(bool((s or {}).get("ssrf_strict")) for s in candidates):
                            # 预览后并发新增了严格计划：转后台统一校验，GUI 不做 DNS。
                            MainWindow._launch_auto_sched_worker(self, now)
                        else:
                            validated = []
                            rejected = []
                            for s in candidates:
                                _u = str((s or {}).get("url") or "")
                                err = _ssrf.url_error(_u, allow_private=True, strict_dns=False) or ""
                                if err:
                                    rejected.append({"schedule": dict(s), "error": err})
                                else:
                                    validated.append(dict(s))
                            if validated or rejected:
                                MainWindow._complete_due_schedules(
                                    self, {"ok": True, "candidates": validated,
                                           "rejected": rejected, "now": now})
                except Exception as e:
                    MainWindow._auto_sched_show_error(self, TF("定时任务处理失败：{e}", "Schedule processing failed: {e}",
                                                               e="%s: %s" % (type(e).__name__, e)))
            watch_urls = []
            if self.cfg.get("watch_enabled") and (self.cfg.get("watch_dirs") or []):
                try:
                    for it in auto.scan_watch_dirs(self.cfg.get("watch_dirs") or []):
                        u = str((it or {}).get("url") or "").strip()
                        if u:
                            watch_urls.append(u)
                except Exception:
                    pass
            watch_urls = [u for u in dict.fromkeys(watch_urls) if u]
            if watch_urls:
                # 先只入队；本 tick 末尾统一按全局暂停/忙碌状态决定是否立即启动
                self._enqueue_link_urls(watch_urls, pump=False, strict_by_url={})
            # 队列空闲时自动继续（尊重全局保存队列暂停开关）
            if (not getattr(self, "dl_running", False) and getattr(self, "_link_queue", None)
                    and not core.queue_paused() and not self.busy):
                self._link_pump()
        except Exception:
            pass

    def _auto_resume_failed_once(self):
        """v5.1.0：启动时把上次失败的链接任务按上限重新入队（复用原 task_id，避免旧失败行+新排队行重复）。"""
        try:
            if not self.cfg.get("auto_resume_failed") or _task_store is None:
                return
            limit = max(0, min(10, int(self.cfg.get("auto_resume_max") or 3)))
            if limit <= 0:
                return
            failed = _task_store.load_tasks(limit=200, status="failed")
            jobs = []
            seen = set()
            for t in failed:
                if len(jobs) >= limit:
                    break
                if str((t or {}).get("source") or "").strip().lower() != "link":
                    continue
                u = str((t or {}).get("url") or "").strip()
                if not u.startswith(("http://", "https://")):
                    continue
                mi = self._link_task_media_item(t)
                key = self._link_queue_key(u, mi)
                if not key or key in seen:
                    continue
                seen.add(key)
                job = {"url": u, "task_hint": t}
                if mi:
                    job["media_item"] = mi
                if t.get("ssrf_strict"):
                    job["ssrf_strict"] = True
                jobs.append(job)
            if jobs:
                try:
                    known = self._link_known_keys()
                except Exception:
                    known = set()
                fresh = [j for j in jobs if self._link_queue_key(j) not in known]
                if fresh:
                    added = self._enqueue_mixed_jobs(fresh, pump=False)
                    if added:
                        self.set_msg(TF("已自动重新入队 {n} 条上次失败的任务", "{n} previously failed task(s) queued for retry", n=added), ok=True)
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

    def _enqueue_link_urls(self, urls, pump=True, priority_by_url=None, task_hints=None,
                           strict_by_url=None, prevalidated=False):
        priority_by_url = priority_by_url or {}
        task_hints = task_hints or {}
        strict_by_url = strict_by_url or {}
        jobs = []
        for u in urls or []:
            u = str(u or "").strip()
            if not u:
                continue
            job = {"url": u, "priority": priority_by_url.get(u) or "normal"}
            if strict_by_url.get(u):
                job["ssrf_strict"] = True
            if task_hints.get(u):
                job["task_hint"] = task_hints.get(u)
            jobs.append(job)
        return self._enqueue_link_jobs(jobs, pump=pump, prevalidated=prevalidated)

    def _enqueue_mixed_jobs(self, jobs, pump=True, priority_by_key=None, hints_by_key=None,
                            prevalidated=False):
        """普通链接走旧入口（保持既有调用/测试桩兼容），含四列表条目时走统一任务入队。"""
        priority_by_key = priority_by_key or {}
        hints_by_key = hints_by_key or {}
        jobs = [j for j in (jobs or []) if isinstance(j, dict)]
        if not jobs:
            return 0
        if all(self._link_item_media(j) is None for j in jobs):
            urls = []
            prio = {}
            hints = {}
            strict_by_url = {}
            for j in jobs:
                u = str(j.get("url") or "").strip()
                if not u:
                    continue
                urls.append(u)
                k = self._link_queue_key(u, None)
                if priority_by_key.get(k):
                    prio[u] = priority_by_key.get(k)
                elif j.get("priority"):
                    prio[u] = j.get("priority")
                if j.get("task_hint"):
                    hints[u] = j.get("task_hint")
                elif hints_by_key.get(k):
                    hints[u] = hints_by_key.get(k)
                if j.get("ssrf_strict"):
                    strict_by_url[u] = True
            if pump and not prio and not hints and not strict_by_url and not prevalidated:
                # 与旧调用保持一致（仅传 URL），兼容既有的轻量测试桩/包装
                return self._enqueue_link_urls(urls)
            if not prevalidated:
                return self._enqueue_link_urls(urls, pump=pump, priority_by_url=prio,
                                               task_hints=hints, strict_by_url=strict_by_url)
            return self._enqueue_link_urls(urls, pump=pump, priority_by_url=prio,
                                           task_hints=hints, strict_by_url=strict_by_url,
                                           prevalidated=True)
        return self._enqueue_link_jobs(jobs, pump=pump, priority_by_key=priority_by_key,
                                       hints_by_key=hints_by_key, prevalidated=prevalidated)

    def _enqueue_link_jobs(self, jobs, pump=True, priority_by_key=None, hints_by_key=None,
                           prevalidated=False):
        """统一入队入口：普通链接与媒体列表（视频/音频/背景音乐/图片）单条任务，按队列键去重。"""
        priority_by_key = priority_by_key or {}
        hints_by_key = hints_by_key or {}
        added = 0
        seen_in_call = set()
        try:
            known_keys = self._link_known_keys()
        except Exception:
            known_keys = set()
        for raw in jobs or []:
            if not isinstance(raw, dict):
                continue
            u = str(raw.get("url") or "").strip()
            if not u.lower().startswith(("http://", "https://")):
                continue
            mi = self._link_item_media(raw)
            try:
                key = self._link_queue_key(u, mi)
            except Exception:
                key = u
            if not key or key in seen_in_call:
                continue
            hint = raw.get("task_hint") or hints_by_key.get(key) or {}
            if not isinstance(hint, dict):
                hint = {}
            _strict = bool(raw.get("ssrf_strict"))
            _tid_from_hint = str(hint.get("id") or "").strip() if hint else ""
            _current_task = None
            _retry_restart = False
            if _tid_from_hint and _task_store is not None:
                try:
                    _current_task = _task_store.get_task(_tid_from_hint)
                except Exception:
                    _current_task = None
                if isinstance(_current_task, dict):
                    _cur_st = str(_current_task.get("status") or "").strip().lower()
                    if _cur_st == "saved":
                        # 已保存任务绝不能被过期 hint 复活重复下载
                        continue
                    if _current_task.get("ssrf_strict"):
                        _strict = True
                    if _cur_st in ("failed", "cancelled", "skipped"):
                        _retry_restart = True
            _skip_strict_dns = bool(prevalidated and _strict and not mi)
            try:
                import ssrf_guard as _ssrf
                if _strict:
                    # P3-03：GUI 线程绝不调用 getaddrinfo；严格项统一由 _link_pump 的
                    # 后台预检线程做 DNS+媒体子地址校验，这里仅做无 DNS 的结构检查。
                    _pu = urllib.parse.urlsplit(u)
                    if (_pu.scheme or "").lower() not in ("http", "https") or not _pu.hostname:
                        continue
                    if isinstance(mi, dict) and mi.get("url"):
                        _pm = urllib.parse.urlsplit(str(mi.get("url")))
                        if (_pm.scheme or "").lower() not in ("http", "https") or not _pm.hostname:
                            continue
                else:
                    if _ssrf.url_error(u, allow_private=True, strict_dns=False):
                        continue
                    _mi0 = mi or {}
                    if isinstance(_mi0, dict) and _mi0.get("url"):
                        if _ssrf.url_error(_mi0.get("url"), allow_private=True, strict_dns=False):
                            continue
            except Exception:
                # P1-03：校验异常一律按失败关闭，绝不继续排队未验证链接。
                continue
            if key in seen_in_call:
                continue
            seen_in_call.add(key)
            if key in known_keys:
                # 定时任务/目录监控/批量入口重复触发同一链接/条目时不重复排队
                continue
            self._link_seq += 1
            seq = self._link_seq
            tid = ("link-%d-%d" % (int(time.time() * 1000), seq))
            if _tid_from_hint:
                tid = _tid_from_hint
            elif _task_store is not None:
                try:
                    tid = _task_store.new_task_id("link")
                except Exception:
                    pass
            try:
                host = urllib.parse.urlparse(u).hostname or "链接下载"
            except Exception:
                host = "链接下载"
            now = time.time()
            rid = str(hint.get("run_id") or "") if hint else ""
            if _retry_restart:
                # P2-01：终态任务不能直接写 status=queued，必须走 task_store 的
                # restart=True 状态机重开，并换发新 run_id 与队列项保持一致；
                # 否则后续 downloading/saved 更新全被拒绝，任务永久停在 failed。
                if _task_store is not None:
                    try:
                        rid = _task_store.new_run_id()
                    except Exception:
                        rid = ""
                else:
                    rid = ""
            elif not rid and _task_store is not None:
                try:
                    rid = _task_store.new_run_id()
                except Exception:
                    rid = ""
            priority = str(raw.get("priority") or priority_by_key.get(key) or "normal")
            item = {"seq": seq, "url": u, "task_id": tid, "run_id": rid,
                    "cancel": threading.Event(), "proc_holder": {}, "site": host,
                    "priority": priority}
            if _strict:
                item["ssrf_strict"] = True
                if _skip_strict_dns:
                    # 临时标记，仅内存有效；_sync_persist_queue 不持久化该键。
                    item["_ssrf_prevalidated"] = True
            if mi:
                item["media_item"] = dict(mi)
            _lb = str(mi.get("label") or mi.get("list_key") or "").strip() if mi else ""
            _detail = ("等待下载（%s）" % _lb) if _lb else "等待下载"
            if hint:
                fields = dict(status="queued", progress=0, bytes=0, updated=now, detail=_detail)
                if raw.get("force_link"):
                    # 原 worker 任务定义丢失后用户确认改用链接下载：任务归属切回链接队列，
                    # 后续重试仍走链接队列，不再回到已丢失定义的 worker 路径。
                    fields.update(source="link", kind="link", url=u, site=host,
                                  title=(str(hint.get("title") or "").strip() or u)[:240])
                if _retry_restart:
                    fields.update(err="", why="", restart=True)
            else:
                _base_t = str(raw.get("title") or "").strip()
                if mi:
                    _title = (("%s · %s" % (_base_t, _lb)).strip(" ·")
                              if _base_t else ("%s · %s" % (_lb, u)))
                else:
                    _title = u
                fields = dict(source="link", kind="link", url=u, site=host, title=_title[:240],
                              status="queued", progress=0, bytes=0, ts=now, updated=now,
                              attempt=0, detail=_detail)
            if mi and (not hint or not hint.get("media_sel")):
                fields["media_sel"] = json.dumps(mi, ensure_ascii=False, separators=(",", ":"))
            _cover_field = str(raw.get("cover_url") or (mi.get("cover_url") if mi else "") or "").strip()
            if _cover_field and (not hint or mi):
                fields["cover_url"] = _cover_field[:1024]
            if rid:
                fields["run_id"] = rid
            if _strict:
                fields["ssrf_strict"] = True
            _upsert_ok = self._task_upsert_safe(tid, **fields)
            if _upsert_ok is False:
                try:
                    _rej = _task_store.get_last_reject() if _task_store is not None else None
                    _reason = ((_rej or {}).get("reason") if isinstance(_rej, dict) else "") or "task_store rejected"
                except Exception:
                    _reason = "task_store rejected"
                try:
                    self.txt_dl.append(TF("入队失败：任务状态无法写入（{e}）",
                                          "Queue failed: task state could not be saved ({e})",
                                          e=_reason))
                except Exception:
                    pass
                continue
            if _retry_restart and not rid and _task_store is not None:
                try:
                    _fresh = _task_store.get_task(tid) or {}
                    if _fresh.get("run_id"):
                        rid = str(_fresh.get("run_id"))
                        item["run_id"] = rid
                except Exception:
                    pass
            if _task_store is not None and (_retry_restart or not rid):
                try:
                    _fresh = _task_store.get_task(tid) or {}
                    if _fresh.get("run_id"):
                        rid = str(_fresh.get("run_id"))
                        item["run_id"] = rid
                except Exception:
                    pass
            self._link_queue.append(item)
            added += 1
            try:
                self.txt_dl.append(TF("＋ 已加入队列：{u}", "＋ Queued: {u}",
                                      u=self._link_queue_display(item)))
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
                _kick_link_pump(self)
        return added

    def _link_precheck_worker(self, item):
        """P3-03：严格队列项的后台 SSRF 预检（含 DNS 超时），避免阻塞 GUI 线程。"""
        url = str((item or {}).get("url") or "")
        _reject = ""
        try:
            import ssrf_guard as _ssrf
            _reject = _ssrf.url_error(url, allow_private=False, strict_dns=True,
                                      dns_timeout=_ssrf.DNS_TIMEOUT) or ""
            if not _reject:
                _mi_chk = self._link_item_media(item) or {}
                if isinstance(_mi_chk, dict) and _mi_chk.get("url"):
                    _reject = _ssrf.url_error(_mi_chk.get("url"), allow_private=False,
                                              strict_dns=True,
                                              dns_timeout=_ssrf.DNS_TIMEOUT) or ""
        except Exception as e:
            # P1-03：校验过程异常必须按失败关闭，禁止继续执行未验证链接。
            _reject = "url validation error: " + type(e).__name__
        try:
            self.bridge.sig.emit("link_precheck_done", (item, _reject))
        except Exception:
            # 信号不可用（窗口已销毁/测试桩缺失）时清除 validating 标记，避免队列项永久卡住。
            try:
                if isinstance(item, dict):
                    item.pop("_ssrf_validating", None)
            except Exception:
                pass

    def _apply_link_precheck_result(self, item, err):
        """GUI 线程处理严格队列项预检结果：失败则移除并标失败，通过则进入原下载流程。"""
        if getattr(self, "_closing", False):
            return
        try:
            if isinstance(item, dict):
                item.pop("_ssrf_validating", None)
        except Exception:
            pass
        q = getattr(self, "_link_queue", None) or []
        if not q or q[0] is not item:
            return
        if err:
            q.pop(0)
            try:
                self._sync_persist_queue(remove_key=self._link_queue_key(item))
            except Exception:
                pass
            try:
                self._task_upsert_safe(item.get("task_id") or "", status="failed", progress=100,
                                       finished=time.time(), updated=time.time(),
                                       err="链接被安全策略拒绝（%s）" % err,
                                       detail="链接被安全策略拒绝", run_id=item.get("run_id") or "")
            except Exception:
                pass
            try:
                self.lbl_dl.setText(T("链接被安全策略拒绝：%s", "Link blocked by security policy: %s") % err)
            except Exception:
                pass
            try:
                if hasattr(self, "txt_dl"):
                    self.txt_dl.append(TF("链接被安全策略拒绝：{u}（{e}）",
                                          "Link blocked by security policy: {u} ({e})",
                                          u=item.get("url") or "", e=err))
            except Exception:
                pass
            self._update_link_queue_ui()
            if (q and not getattr(self, "dl_running", False)
                    and not core.queue_paused() and not getattr(self, "busy", False)):
                MainWindow._link_pump(self)
            return
        item["_ssrf_prevalidated"] = True
        if not core.queue_paused() and not getattr(self, "busy", False):
            MainWindow._link_pump(self)

    def _link_pump_if_ready(self):
        """队列变化后立即推动下载；关闭、忙碌、已有下载或全局暂停时保持原状。"""
        try:
            if getattr(self, "_closing", False) or getattr(self, "dl_running", False):
                return False
            if getattr(self, "busy", False):
                return False
            if core.queue_paused():
                return False
            if not (getattr(self, "_link_queue", None) or []):
                return False
            self._link_pump()
            return True
        except Exception:
            return False

    def _link_pump(self):
        if getattr(self, "_closing", False) or getattr(self, "dl_running", False):
            self._update_link_queue_ui()
            return
        if core.queue_paused():
            # 全局“暂停保存队列”统一闸门：任何调用路径（重试/暂挂/继续/预检/入队）都不能绕过
            self._update_link_queue_ui()
            return
        q = getattr(self, "_link_queue", None)
        if not q:
            self._update_link_queue_ui()
            return
        head = q[0]
        _strict_head = bool(head.get("ssrf_strict"))
        if _strict_head and not head.get("_ssrf_prevalidated"):
            if head.get("_ssrf_validating"):
                self._update_link_queue_ui()
                return
            head["_ssrf_validating"] = True
            try:
                threading.Thread(target=MainWindow._link_precheck_worker, args=(self, head),
                                 daemon=True, name="link-ssrf-check").start()
            except Exception as e:
                MainWindow._apply_link_precheck_result(self, head,
                                                       "url validation error: " + type(e).__name__)
            return
        item = q.pop(0)
        url = item.get("url") or ""
        _strict = bool(item.get("ssrf_strict"))
        if _strict:
            # 严格项已由后台预检线程完成 DNS+媒体子地址校验；这里不再同步解析。
            _reject = ""
        else:
            try:
                import ssrf_guard as _ssrf
                _mi_chk = self._link_item_media(item) or {}
                _reject = _ssrf.url_error(url, allow_private=True, strict_dns=False)
                if not _reject and isinstance(_mi_chk, dict) and _mi_chk.get("url"):
                    _reject = _ssrf.url_error(_mi_chk.get("url"), allow_private=True,
                                              strict_dns=False)
            except Exception as e:
                # P1-03：校验过程异常必须按失败关闭，禁止继续执行未验证链接。
                _reject = "url validation error: " + type(e).__name__
        try:
            self._sync_persist_queue(remove_key=self._link_queue_key(item))
        except Exception:
            pass
        if _reject:
            try:
                self._task_upsert_safe(item.get("task_id") or "", status="failed", progress=100,
                                       finished=time.time(), updated=time.time(),
                                       err="链接被安全策略拒绝（%s）" % _reject,
                                       detail="链接被安全策略拒绝", run_id=item.get("run_id") or "")
            except Exception:
                pass
            try:
                self.lbl_dl.setText(T("链接被安全策略拒绝", "Link blocked by security policy"))
            except Exception:
                pass
            try:
                if hasattr(self, "txt_dl"):
                    self.txt_dl.append(TF("链接被安全策略拒绝：{u}（{e}）",
                                          "Link blocked by security policy: {u} ({e})",
                                          u=url, e=_reject))
            except Exception:
                pass
            self._update_link_queue_ui()
            if getattr(self, "_link_queue", None) and not getattr(self, "dl_running", False):
                self._link_pump()
            return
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
        _mi = self._link_item_media(item)
        _detail = ("正在解析链接（%s）…" % (_mi.get("label") or _mi.get("list_key"))) if _mi else "正在解析链接…"
        self._task_upsert_safe(item.get("task_id") or "", status="downloading", progress=1,
                               started=now, updated=now, err="", why="", detail=_detail,
                               run_id=item.get("run_id") or "")
        try:
            self.txt_dl.append(TF("链接：{url}", "Link: {url}", url=url))
            if _mi:
                self.txt_dl.append(TF("条目：{lb}", "Item: {lb}",
                                      lb=_mi.get("label") or _mi.get("list_key")))
            self.pb.setValue(0)
            self.lbl_dl.setText(T("正在解析链接…", "Resolving link…"))
            self.lbl_dl.setStyleSheet("color:%s;" % _status_color("active"))
            self.btn_dl.setEnabled(True)
            self.btn_dl_cancel.setEnabled(True)
        except Exception:
            pass
        self._update_link_queue_ui()
        cfg_snapshot = dict(item.get("cfg") or self.cfg)
        _selection = dict(_mi) if _mi else None

        def worker():
            def _run_download():
                if _selection:
                    return core.run_media_list_item(
                        url, _selection, cfg_snapshot,
                        on_line=lambda s: self.bridge.sig.emit("dl_line", (job, s)),
                        on_progress=lambda p: self.bridge.sig.emit("dl_progress", (job, p)),
                        cancel_event=self.dl_cancel,
                        proc_holder=self.dl_proc_holder,
                    )
                return core.run_link_download(
                    url, cfg_snapshot,
                    on_line=lambda s: self.bridge.sig.emit("dl_line", (job, s)),
                    on_progress=lambda p: self.bridge.sig.emit("dl_progress", (job, p)),
                    cancel_event=self.dl_cancel,
                    proc_holder=self.dl_proc_holder,
                )

            try:
                # P1-03：持久化严格计划/队列进入执行线程后重新建立严格 SSRF 作用域，
                # 让 SafeStreamGateway 记录 strict 策略并启用 DNS pin；子进程代理也据此启用。
                if _strict:
                    import ssrf_guard as _ssrf
                    with _ssrf.scope(allow_private=False):
                        ok, msg, path = _run_download()
                else:
                    ok, msg, path = _run_download()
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
        if core.queue_paused():
            added = self._enqueue_link_urls(fresh, pump=False)
            if added:
                self.set_msg(T("保存队列已暂停：已加入等待队列，点「继续保存队列」后开始下载。",
                               "Save queue is paused: added to the waiting queue. Click \"Resume queue\" to start."), ok=True)
        else:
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
            self.lbl_dl.setStyleSheet("color:%s;" % _status_color("pending"))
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
            self._task_upsert_safe(item.get("task_id") or "", detail="正在取消…", updated=time.time(),
                                   run_id=item.get("run_id") or "")

    def _clip_forget_url(self, url):
        """取消/清除/失败后解除剪贴板链接的已处理抑制，允许用户再次复制同链接重试。"""
        u = str(url or "").strip()
        ch = getattr(self, "clip_handled", None)
        if not u or not isinstance(ch, set):
            return
        if u in ch:
            ch.discard(u)
            return
        norm = u.rstrip("/")
        for x in list(ch):
            if str(x).rstrip("/") == norm:
                ch.discard(x)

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
            MainWindow._clip_forget_url(self, item.get("url"))
            self._task_upsert_safe(item.get("task_id") or "", status="cancelled", err="已从队列清除",
                                   why="已从队列清除", finished=now, updated=now,
                                   run_id=item.get("run_id") or "", bump_run=True)
        self._link_queue.clear()
        try:
            import automation as auto
            auto.save_queue([])
        except Exception:
            pass
        self._update_link_queue_ui()
        try:
            self.txt_dl.append(TF("已清空 {n} 个等待中的链接。", "Cleared {n} waiting links.", n=removed))
        except Exception:
            pass

# ================================================================== 下载记录统一页（任务 + 记录 + 已保存视频 + 保存日志）
    def _build_downloads(self, page):
        # 语言切换/重建界面会销毁旧树控件：行项缓存与预览缓存必须一起重置，不能拿旧 C++ 对象复用
        self._hub_item_cache = {}
        self._hub_action_feedback = {}
        self._hub_checked_keys = set()
        self._hub_preview_key = None
        self._hub_preview_sig = None
        self._hub_thumb_key = None
        self._hub_thumb_pixmap = None
        self._hub_thumb_pending = None
        self._hub_thumb_failed_key = None
        self._hub_cover_token = int(getattr(self, "_hub_cover_token", 0) or 0) + 1
        self._hub_cover_url = ""
        self._hub_cover_fallback_fp = ""
        self._hub_cover_failed_url = ""
        lay = QVBoxLayout(page)
        lay.setContentsMargins(20, 16, 20, 14)
        lay.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel(T("下载记录", "Downloads"))
        title.setObjectName("secTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.lbl_hub_stats = QLabel("")
        self.lbl_hub_stats.setObjectName("hint")
        head.addWidget(self.lbl_hub_stats)
        lay.addLayout(head)

        # ---- 筛选 + 下载方式说明 ----
        flt = QFrame()
        flt.setObjectName("infoBox")
        fl = QVBoxLayout(flt)
        fl.setContentsMargins(12, 8, 12, 8)
        fl.setSpacing(6)

        note = QLabel(T(
            "任务、下载记录、已保存视频和保存日志都汇总在这里，同一视频只显示一行；选中一条可在右侧查看它的下载方法。",
            "Tasks, history, saved videos and logs in one list, one row per file; select a row to see how it was downloaded."))
        note.setObjectName("hint")
        note.setWordWrap(True)
        fl.addWidget(note)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.edt_hub_query = QLineEdit()
        self.edt_hub_query.setPlaceholderText(T("搜索标题、站点、文件路径或状态…", "Search title, site, path or status…"))
        self.edt_hub_query.setClearButtonEnabled(True)
        row1.addWidget(self.edt_hub_query, 1)
        self.cmb_hub_status = QComboBox()
        self.cmb_hub_status.addItem(T("全部状态", "All status"), "")
        self.cmb_hub_status.addItem(T("进行中", "Active"), "active")
        self.cmb_hub_status.addItem(T("等待 / 已暂挂", "Waiting / paused"), "pending")
        self.cmb_hub_status.addItem(T("已保存", "Saved"), "saved")
        self.cmb_hub_status.addItem(T("失败", "Failed"), "failed")
        self.cmb_hub_status.addItem(T("已取消 / 跳过", "Cancelled / skipped"), "cancelled")
        row1.addWidget(self.cmb_hub_status)
        self.cmb_hub_method = QComboBox()
        for code, zh, en in _hub.METHOD_CHOICES:
            self.cmb_hub_method.addItem(T(zh, en), code)
        row1.addWidget(self.cmb_hub_method)
        fl.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.cmb_hub_site = QComboBox()
        self.cmb_hub_site.addItem(T("全部站点", "All sites"), "")
        self.cmb_hub_site.addItem(T("抖音", "Douyin"), "抖音")
        self.cmb_hub_site.addItem(T("哔哩哔哩", "Bilibili"), "哔哩哔哩")
        row2.addWidget(self.cmb_hub_site)
        self.cmb_hub_days = QComboBox()
        self.cmb_hub_days.addItem(T("全部时间", "All time"), 0)
        self.cmb_hub_days.addItem(T("最近 1 天", "Last 24h"), 1)
        self.cmb_hub_days.addItem(T("最近 7 天", "Last 7 days"), 7)
        self.cmb_hub_days.addItem(T("最近 30 天", "Last 30 days"), 30)
        row2.addWidget(self.cmb_hub_days)
        row2.addStretch(1)
        self.chk_hub_show_log = QCheckBox(T("显示保存日志", "Show capture log"))
        row2.addWidget(self.chk_hub_show_log)
        row2.addWidget(self._btn(T("打开保存文件夹", "Open save folder"), self.open_save_folder, kind="outline"))
        row2.addWidget(self._btn(T("检查与日志", "Checks & Log"), self.open_diag, kind="outline"))
        self.btn_hub_export = self._btn(T("导出 CSV", "Export CSV"), lambda: self.export_hub_csv(), kind="outline")
        row2.addWidget(self.btn_hub_export)
        row2.addWidget(self._btn(T("刷新", "Refresh"), lambda: self.refresh_downloads(force=True), kind="outline"))
        fl.addLayout(row2)
        lay.addWidget(flt)

        # ---- 所选条目操作 ----
        act = QHBoxLayout()
        act.setSpacing(8)
        self.btn_hub_play = self._btn(T("播放视频", "Play video"), self.open_selected_hub_file, kind="primary")
        self.btn_hub_folder = self._btn(T("打开目录", "Open folder"), self.open_selected_hub_folder)
        self.btn_hub_copy_url = self._btn(T("复制链接", "Copy link"), self.copy_selected_hub_urls, kind="outline")
        act.addWidget(self.btn_hub_play)
        act.addWidget(self.btn_hub_folder)
        act.addWidget(self.btn_hub_copy_url)
        act.addSpacing(6)
        self.btn_hub_retry = self._btn(T("重试", "Retry"), self.retry_selected_hub_rows, kind="outline")
        self.btn_hub_cancel = self._btn(T("取消", "Cancel"), self.cancel_selected_tasks, kind="outline")
        self.btn_hub_pause = self._btn(T("暂挂", "Pause"), self.pause_selected_tasks, kind="outline")
        self.btn_hub_resume = self._btn(T("继续", "Resume"), self.resume_selected_tasks, kind="outline")
        self.btn_hub_start = self._btn(T("开始所选", "Start selected"), self.start_selected_tasks, kind="outline")
        self.btn_hub_start.setToolTip(T("开始/继续等待中、排队中、暂挂中、已取消、失败或跳过的任务；排队中会置顶",
                                        "Start/resume waiting, queued, paused, cancelled, failed or skipped tasks; queued tasks are prioritized"))
        self.btn_hub_remove = self._btn(T("移除", "Remove"), self.remove_selected_hub_rows, kind="outline")
        self.btn_hub_remove.setToolTip(T("移除所选任务或历史记录（只删记录，不删除视频文件）",
                                         "Remove selected task/history records (records only; video files are kept)"))
        for b in (self.btn_hub_retry, self.btn_hub_cancel, self.btn_hub_pause,
                  self.btn_hub_resume, self.btn_hub_start, self.btn_hub_remove):
            act.addWidget(b)
        # 保存队列暂停/继续：与重试/开始/移除等任务操作放在同一行，便于操作后立刻看到队列反馈
        self.btn_queue_pause = QPushButton(T("⏸ 暂停保存队列", "⏸ Pause queue"))
        self.btn_queue_pause.setCursor(Qt.PointingHandCursor)
        self.btn_queue_pause.clicked.connect(self.on_toggle_queue_pause)
        self.btn_queue_pause.setToolTip(T("暂停新任务；当前任务会先完成", "Pause new tasks; the current task finishes first"))
        act.addWidget(self.btn_queue_pause)
        self.lbl_hub_checked = QLabel(T("已勾选 0 条", "0 checked"))
        self.lbl_hub_checked.setObjectName("hint")
        self.lbl_hub_checked.setToolTip(T("勾选多行后，重试/暂挂/继续/取消/移除/开始所选会作用于所有勾选行（包括合并行内的全部任务）；点击表头「勾选」可全选/取消全选当前列表",
                                          "Checked rows receive Retry/Pause/Resume/Cancel/Remove/Start actions (including every task in merged rows); click the Select header to toggle all visible rows"))
        act.addWidget(self.lbl_hub_checked)
        act.addStretch(1)
        self.btn_hub_clear = self._btn(T("清空记录", "Clear records"), self.clear_hub_records, kind="outline")
        act.addWidget(self.btn_hub_clear)
        lay.addLayout(act)

        # 常驻操作反馈条：行内 5 秒反馈消失后，上次任务操作结果/失败原因仍可见
        self.lbl_hub_action_msg = QLabel("")
        self.lbl_hub_action_msg.setObjectName("hint")
        self.lbl_hub_action_msg.setWordWrap(True)
        self.lbl_hub_action_msg.setVisible(False)
        lay.addWidget(self.lbl_hub_action_msg)

        # ---- 统一列表 + 详情预览 ----
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)

        self.tree_hub = QTreeWidget()
        self.tree_hub.setColumnCount(8)
        self.tree_hub.setHeaderLabels([T("勾选", "Select"), T("时间", "Time"), T("下载方式", "Method"),
                                       T("状态", "Status"), T("进度", "Progress"), T("站点", "Site"),
                                       T("标题", "Title"), T("大小", "Size")])
        self.tree_hub.setRootIsDecorated(False)
        self.tree_hub.setAlternatingRowColors(True)
        self.tree_hub.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree_hub.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree_hub.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hdr = self.tree_hub.header()
        hdr.setSectionResizeMode(QHeaderView.Interactive)
        hdr.setSectionResizeMode(6, QHeaderView.Stretch)
        hdr.setSectionsClickable(True)
        try:
            self.tree_hub.headerItem().setToolTip(
                0, T("勾选后批量操作；点击表头全选/取消全选当前列表",
                     "Check for bulk actions; click header to select/clear all visible rows"))
        except Exception:
            pass
        self.tree_hub.setColumnWidth(0, 42)
        self.tree_hub.setColumnWidth(1, 104)
        self.tree_hub.setColumnWidth(2, 118)
        self.tree_hub.setColumnWidth(3, 118)
        self.tree_hub.setColumnWidth(4, 58)
        self.tree_hub.setColumnWidth(5, 86)
        self.tree_hub.setColumnWidth(7, 80)
        self.tree_hub.setMinimumHeight(240)
        self.tree_hub.itemSelectionChanged.connect(self._on_hub_selection_changed)
        self.tree_hub.itemChanged.connect(self._on_hub_item_changed)
        self.tree_hub.itemDoubleClicked.connect(self._on_hub_item_double_clicked)
        hdr.sectionClicked.connect(self._on_hub_header_clicked)
        split.addWidget(self.tree_hub)

        panel = QFrame()
        panel.setObjectName("card")
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(14, 12, 14, 12)
        pl.setSpacing(7)

        self.lbl_hub_thumb = QLabel(T("选择一条记录预览", "Select an item to preview"))
        self.lbl_hub_thumb.setAlignment(Qt.AlignCenter)
        self.lbl_hub_thumb.setFixedHeight(150)
        self.lbl_hub_thumb.setStyleSheet(
            "border:1px solid #e5e7eb; border-radius:8px; background:#f8fafc; color:#9ca3af; font-size:12px;")
        self.lbl_hub_thumb.setWordWrap(True)
        pl.addWidget(self.lbl_hub_thumb)

        # 详情用只读富文本框：自动换行、自动滚动，任何 DPI/窄面板都不会挤压重叠
        self.txt_hub_detail = QTextBrowser()
        self.txt_hub_detail.setReadOnly(True)
        self.txt_hub_detail.setOpenExternalLinks(False)
        self.txt_hub_detail.setFrameShape(QFrame.NoFrame)
        self.txt_hub_detail.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.txt_hub_detail.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.txt_hub_detail.setMinimumHeight(90)
        self.txt_hub_detail.setStyleSheet(
            "QTextBrowser{border:none; background:transparent; padding:0; color:#374151; font-size:12px;}")
        self.txt_hub_detail.document().setDocumentMargin(0)
        pl.addWidget(self.txt_hub_detail, 1)

        self.lbl_hub_parts = QLabel(T("直播回看分段（双击播放）", "Live replay parts (double-click to play)"))
        self.lbl_hub_parts.setObjectName("hint")
        self.lbl_hub_parts.setVisible(False)
        pl.addWidget(self.lbl_hub_parts)
        self.lst_hub_parts = QListWidget()
        self.lst_hub_parts.setMaximumHeight(92)
        self.lst_hub_parts.setVisible(False)
        self.lst_hub_parts.itemDoubleClicked.connect(self._play_hub_live_part)
        pl.addWidget(self.lst_hub_parts)

        dbtns = QGridLayout()
        dbtns.setHorizontalSpacing(6)
        dbtns.setVerticalSpacing(6)
        self.btn_hub_open_file = self._btn(T("播放 / 打开文件", "Play / Open file"), self.open_selected_hub_file)
        self.btn_hub_open_dir = self._btn(T("打开所在目录", "Open folder"), self.open_selected_hub_folder)
        self.btn_hub_open_src = self._btn(T("打开来源页", "Open source"), self.open_selected_hub_source, kind="outline")
        self.btn_hub_copy_path = self._btn(T("复制路径", "Copy path"), self.copy_hub_path, kind="outline")
        dbtns.addWidget(self.btn_hub_open_file, 0, 0)
        dbtns.addWidget(self.btn_hub_open_dir, 0, 1)
        dbtns.addWidget(self.btn_hub_open_src, 1, 0)
        dbtns.addWidget(self.btn_hub_copy_path, 1, 1)
        pl.addLayout(dbtns)
        split.addWidget(panel)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        split.setSizes([840, 300])
        lay.addWidget(split, 1)

        # ---- 保存日志（默认折叠，开关在筛选栏；内容与「检查与日志」共用 auto_log）----
        self.hub_log_panel = QFrame()
        self.hub_log_panel.setObjectName("card")
        hll = QVBoxLayout(self.hub_log_panel)
        hll.setContentsMargins(14, 8, 14, 10)
        hll.setSpacing(6)
        self.txt_browser_log = QTextEdit()
        self.txt_browser_log.setObjectName("console")
        self.txt_browser_log.setReadOnly(True)
        self.txt_browser_log.setPlaceholderText(T("保存日志会显示在这里", "Capture log appears here"))
        self.txt_browser_log.setFixedHeight(132)
        self._style_console_placeholder(self.txt_browser_log)
        hll.addWidget(self.txt_browser_log)
        self.hub_log_panel.setVisible(False)
        lay.addWidget(self.hub_log_panel)

        self.edt_hub_query.textChanged.connect(self._on_hub_filter_changed)
        self.cmb_hub_status.currentIndexChanged.connect(self._on_hub_filter_changed)
        self.cmb_hub_method.currentIndexChanged.connect(self._on_hub_filter_changed)
        self.cmb_hub_site.currentIndexChanged.connect(self._on_hub_filter_changed)
        self.cmb_hub_days.currentIndexChanged.connect(self._on_hub_filter_changed)
        self.chk_hub_show_log.toggled.connect(self._on_hub_log_toggled)
        self._reset_hub_preview()
        self._sync_queue_pause_btn()

    def _hub_method_text(self, method):
        return _hub.method_label(method, get_language())

    def _hub_status_text(self, status):
        return _hub.status_label(status, get_language())

    def _hub_filter_values(self):
        def _txt(name):
            w = getattr(self, name, None)
            try:
                return w.text().strip() if w is not None else ""
            except Exception:
                return ""

        def _data(name, default=""):
            w = getattr(self, name, None)
            try:
                v = w.currentData() if w is not None else default
                return default if v is None else v
            except Exception:
                return default

        try:
            days = int(_data("cmb_hub_days", 0) or 0)
        except Exception:
            days = 0
        return (_txt("edt_hub_query"), str(_data("cmb_hub_status", "") or ""),
                str(_data("cmb_hub_method", "") or ""), str(_data("cmb_hub_site", "") or ""), days)

    def _on_hub_filter_changed(self, *_args):
        if getattr(self, "_hub_loading", False):
            return
        self._render_hub_rows()

    def _on_hub_log_toggled(self, checked):
        try:
            self.hub_log_panel.setVisible(bool(checked))
            if checked:
                self.refresh_log(force=True)
        except Exception:
            pass

    def _refresh_hub_site_choices(self, rows):
        """站点下拉跟着当前数据动态补齐（微博/小红书/YouTube 等都能筛），不打断已选站点。"""
        try:
            cur = str(self.cmb_hub_site.currentData() or "")
            sites = {"抖音", "哔哩哔哩"}
            for r in rows or []:
                s = str((r or {}).get("site") or "").strip()
                if s:
                    sites.add(s)
            if cur:
                sites.add(cur)
            first = [s for s in ("抖音", "哔哩哔哩") if s in sites]
            rest = sorted((s for s in sites if s not in first), key=lambda x: x.casefold())
            desired = [("", T("全部站点", "All sites"))]
            for s in first + rest:
                if s == "抖音":
                    label = T("抖音", "Douyin")
                elif s == "哔哩哔哩":
                    label = T("哔哩哔哩", "Bilibili")
                else:
                    label = s
                desired.append((s, label))
            current = [(str(self.cmb_hub_site.itemData(i) or ""), self.cmb_hub_site.itemText(i))
                       for i in range(self.cmb_hub_site.count())]
            if current == desired:
                return
            self.cmb_hub_site.blockSignals(True)
            self.cmb_hub_site.clear()
            for code, label in desired:
                self.cmb_hub_site.addItem(label, code)
            idx = self.cmb_hub_site.findData(cur)
            self.cmb_hub_site.setCurrentIndex(idx if idx >= 0 else 0)
            self.cmb_hub_site.blockSignals(False)
        except Exception:
            try:
                self.cmb_hub_site.blockSignals(False)
            except Exception:
                pass

    @staticmethod
    def _hub_path_sig(path):
        try:
            st = os.stat(str(path or ""))
            return (str(path or ""), st.st_mtime_ns, st.st_size)
        except Exception:
            return (str(path or ""), 0, 0)

    def _hub_sig_now(self):
        if _task_store is not None:
            try:
                tsig = _task_store.store_signature()
            except Exception:
                tsig = self._hub_path_sig(getattr(_task_store, "EVENTS_FILE", ""))
        else:
            tsig = ("", 0, 0)
        parts = [tsig,
                 self._hub_path_sig(getattr(core, "HISTORY_FILE", "")),
                 self._hub_path_sig(getattr(core, "AUTOLOG", "")),
                 self._hub_path_sig(getattr(core, "SAVED", "")),
                 self._hub_path_sig(getattr(core, "HUB_STATE_FILE", ""))]
        for key in ("save_dir", "link_dir"):
            parts.append(self._hub_path_sig(self.cfg.get(key) or ""))
        return tuple(parts)

    def refresh_downloads(self, *_args, force=False):
        if not hasattr(self, "tree_hub"):
            return
        try:
            self._hub_feedback_cleanup()
        except Exception:
            pass
        sig = self._hub_sig_now()
        if (not force and getattr(self, "_hub_initialized", False)
                and sig == getattr(self, "_hub_sig", None)):
            return
        was_initialized = bool(getattr(self, "_hub_initialized", False))
        t_start = time.perf_counter()
        self._hub_loading = True
        tasks = []
        records = []
        rows = []
        try:
            if _task_store is not None and self._task_store_enabled():
                try:
                    tasks = _task_store.load_tasks(limit=0)
                except Exception:
                    tasks = []
            if core.feature_on(self.cfg, "capture_history"):
                try:
                    hsig = self._hub_path_sig(getattr(core, "HISTORY_FILE", ""))
                    cached_rec = getattr(self, "_hub_records_cache", None)
                    if (not force and isinstance(cached_rec, tuple)
                            and cached_rec[0] == hsig):
                        records = cached_rec[1]
                    else:
                        records = core.load_capture_records(limit=3000)
                        self._hub_records_cache = (hsig, records)
                except Exception:
                    records = []
            fsig = tuple(self._hub_path_sig(self.cfg.get(key) or "")
                         for key in ("save_dir", "link_dir"))
            cached_files = getattr(self, "_hub_files_cache", None)
            if (not force and isinstance(cached_files, tuple)
                    and cached_files[0] == fsig):
                saved_files = cached_files[1]
            else:
                saved_files = []
                scan_ok = True
                for role, key in (("save", "save_dir"), ("link", "link_dir")):
                    d = str(self.cfg.get(key) or "").strip()
                    if not d:
                        continue
                    try:
                        for it in core.list_saved_videos(d):
                            x = dict(it)
                            x["dir_role"] = role
                            saved_files.append(x)
                    except Exception:
                        scan_ok = False
                if scan_ok:
                    self._hub_files_cache = (fsig, saved_files)
            rows = _hub.build_hub_rows(
                tasks=tasks, records=records, saved_files=saved_files,
                autolog_path=getattr(core, "AUTOLOG", ""),
                saved_json_path=getattr(core, "SAVED", ""), use_cache=True,
                hub_state_path=getattr(core, "HUB_STATE_FILE", ""))
            self._hub_all_rows = rows
            self._hub_task_rows = {str(t.get("id")): t for t in tasks if t.get("id")}
            self._hub_records = records
            self._hub_sig = sig
            self._hub_initialized = True
        except Exception:
            rows = getattr(self, "_hub_all_rows", []) or []
        finally:
            self._hub_loading = False
        self._refresh_hub_site_choices(rows)
        self._render_hub_rows(preserve_scroll=was_initialized)
        self._hub_last_refresh_ms = (time.perf_counter() - t_start) * 1000.0

    def _hub_restore_key(self):
        cur = self._hub_current_row()
        return str(cur.get("key") or "") if cur else ""

    _HUB_FEEDBACK_TTL = 5.0

    def _hub_feedback_cleanup(self):
        fb = getattr(self, "_hub_action_feedback", None)
        if not isinstance(fb, dict):
            self._hub_action_feedback = {}
            return False
        now = time.time()
        dead = [k for k, v in fb.items()
                if not isinstance(v, dict) or float(v.get("until") or 0) <= now]
        for k in dead:
            fb.pop(k, None)
        return bool(dead)

    def _hub_feedback_keys(self, task=None, row=None, url=""):
        task = task if isinstance(task, dict) else {}
        row = row if isinstance(row, dict) else {}
        keys = []
        tid = str(task.get("id") or row.get("task_id") or "").strip()
        if tid:
            keys.append(("task", tid))
        for x in (row.get("task_ids") or []):
            xs = str(x or "").strip()
            if xs:
                keys.append(("task", xs))
        rk = str(row.get("key") or "").strip()
        if rk:
            keys.append(("row", rk))
        u = str(url or row.get("url") or row.get("page_url")
                or task.get("url") or task.get("page_url") or "").strip()
        if u:
            keys.append(("url", u))
        out = []
        for k in keys:
            if k not in out:
                out.append(k)
        return out

    def _hub_set_action_banner(self, text, group="pending"):
        """下载记录页常驻操作结果/错误提示（不随 5 秒行反馈一起消失）。"""
        lbl = getattr(self, "lbl_hub_action_msg", None)
        if lbl is None:
            return
        txt = _strip_status_decor(text)
        color = _status_color(group, "#6b7280")
        try:
            lbl.setText(txt)
            lbl.setStyleSheet("color:%s; font-weight:600;" % color)
            lbl.setVisible(bool(txt))
        except Exception:
            pass

    def _hub_set_action_feedback(self, text, group, task=None, row=None, url="",
                                 detail="", ttl=None):
        """在左侧列表行显示短暂的操作反馈（成功绿/失败红/处理中橙），而不是只改右侧详情。"""
        try:
            if not isinstance(getattr(self, "_hub_action_feedback", None), dict):
                self._hub_action_feedback = {}
            ttl = float(self._HUB_FEEDBACK_TTL if ttl is None else ttl)
            ttl = max(0.5, ttl)
            now = time.time()
            entry = {
                "text": str(text or "").strip(),
                "group": str(group or "pending"),
                "detail": str(detail or "").strip(),
                "until": now + ttl,
                "ts": now,
            }
            keys = self._hub_feedback_keys(task=task, row=row, url=url)
            if not keys or not entry["text"]:
                return False
            for k in keys:
                self._hub_action_feedback[k] = entry
            _banner = entry["text"]
            if entry["detail"]:
                _banner = "%s · %s" % (_banner, entry["detail"])
            self._hub_set_action_banner(_banner[:600], entry["group"])
            QTimer.singleShot(int(ttl * 1000) + 120, self._hub_feedback_expire)
            return True
        except Exception:
            return False

    def _hub_feedback_expire(self):
        try:
            if getattr(self, "_closing", False):
                return
            if self._hub_feedback_cleanup():
                self.refresh_downloads(force=True)
        except Exception:
            pass

    def _hub_feedback_lookup(self, row):
        fb = getattr(self, "_hub_action_feedback", None)
        if not isinstance(fb, dict) or not fb:
            return None
        now = time.time()
        for k in self._hub_feedback_keys(row=row):
            ent = fb.get(k)
            if isinstance(ent, dict) and float(ent.get("until") or 0) > now:
                return ent
        return None

    def _hub_row_view(self, r):
        """返回某一行的渲染描述（只含真正影响 UI 的字段，用于增量更新/避免无变化重建）。"""
        ts = float(r.get("ts") or 0.0)
        try:
            when = time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "-"
        except Exception:
            when = "-"
        st = _hub.normalize_status(r.get("status"))
        base_group = _hub.status_group(st)
        status_text = self._hub_status_text(st)
        detail_txt = str(r.get("detail") or "")
        if base_group in ("active", "pending") and detail_txt.startswith("正在取消"):
            status_text = T("取消中…", "Cancelling…")
            base_group = "pending"
        elif base_group in ("active", "pending") and detail_txt.startswith(("正在暂停", "正在暂挂", "正在挂起")):
            status_text = T("暂停中…", "Pausing…")
            base_group = "pending"
        pg = int(r.get("progress") or 0)
        pct = ("%d%%" % max(0, min(100, pg))) if (pg or st in ("saved", "downloading", "recording")) else "-"
        sz = fmt_size(r.get("bytes") or 0) if r.get("bytes") else "-"
        title = str(r.get("title") or "-")
        tip = title
        if r.get("detail"):
            tip += ("\n" + str(r.get("detail")))
        if r.get("file"):
            tip += ("\n" + str(r.get("file")))
        group = base_group
        fb = self._hub_feedback_lookup(r)
        if fb:
            fb_text = str(fb.get("text") or "").strip()
            fb_group = str(fb.get("group") or "")
            fb_detail = str(fb.get("detail") or "").strip()
            if fb_text:
                fb_text = _strip_status_decor(fb_text)
                if fb_group == "failed":
                    status_text = fb_text
                    group = "failed"
                elif fb_group == "success" and base_group in ("active", "pending"):
                    status_text = fb_text
                    group = "success"
                elif fb_group == "cancelled" and base_group in ("active", "pending", "cancelled"):
                    status_text = fb_text
                    group = "cancelled"
                elif fb_group == "pending" and base_group != "saved":
                    status_text = fb_text
                    group = "pending"
            if fb_detail:
                tip += ("\n" + fb_detail)
        return (when, self._hub_method_text(r.get("method")), status_text,
                pct, str(r.get("site") or "-"), title, sz, group, tip.strip())

    def _apply_hub_item_view(self, item, key, view):
        texts = view[:7]
        for i, txt in enumerate(texts):
            col = i + 1
            if item.text(col) != txt:
                item.setText(col, txt)
        item.setData(0, Qt.UserRole, key)
        checked_keys = getattr(self, "_hub_checked_keys", None)
        want_checked = bool(isinstance(checked_keys, set) and key in checked_keys)
        try:
            flags = item.flags()
            if not (flags & Qt.ItemIsUserCheckable):
                item.setFlags(flags | Qt.ItemIsUserCheckable)
            want_state = Qt.Checked if want_checked else Qt.Unchecked
            # 关键修复：QTreeWidgetItem 默认 flags 已带 ItemIsUserCheckable，但 CheckStateRole 为空，
            # 若只判断 checkState()!=Unchecked，未勾选的新行永远不会调用 setCheckState，
            # Qt 就不会绘制复选框（启动后首次进入列表看不到勾选框，点表头全选后才出现）。
            # 因此 role 为空或状态不一致时都必须显式写入 CheckStateRole。
            if item.data(0, Qt.CheckStateRole) is None or item.checkState(0) != want_state:
                item.setCheckState(0, want_state)
            if want_checked:
                item.setData(0, Qt.CheckStateRole, Qt.Checked)
        except Exception:
            pass
        tip = view[8] if len(view) > 8 else ""
        if item.toolTip(6) != tip:
            item.setToolTip(6, tip)
        color = _status_color(view[7], "#6b7280")
        item.setForeground(3, QColor(color))
        try:
            f = item.font(3)
            if bool(f.bold()):
                f.setBold(False)
                item.setFont(3, f)
        except Exception:
            pass

    def _hub_update_checked_label(self):
        lbl = getattr(self, "lbl_hub_checked", None)
        if lbl is None:
            return
        try:
            n = len(getattr(self, "_hub_checked_keys", None) or ())
            lbl.setText(TF("已勾选 {n} 条", "{n} checked", n=n))
        except Exception:
            pass

    def _hub_action_rows(self):
        """批量操作目标：优先所有已勾选行（跨合并行），未勾选时退回当前选中行。"""
        checked = getattr(self, "_hub_checked_keys", None)
        rows_pool = getattr(self, "_hub_all_rows", None)
        if not isinstance(rows_pool, (list, tuple)):
            rows_pool = list((getattr(self, "_hub_rows", {}) or {}).values())
        if checked:
            picked = [r for r in rows_pool
                      if isinstance(r, dict) and str(r.get("key") or "") in checked]
            if picked:
                return picked
        return self._hub_selected_rows()

    def _hub_action_targets(self):
        """兼容轻量测试桩：未绑定 _hub_action_rows 时退回选中行。"""
        fn = getattr(self, "_hub_action_rows", None)
        if callable(fn):
            return fn()
        return self._hub_selected_rows()

    def _on_hub_item_changed(self, item, column):
        if column != 0 or item is None:
            return
        key = str(item.data(0, Qt.UserRole) or "")
        if not key:
            return
        checked = getattr(self, "_hub_checked_keys", None)
        if not isinstance(checked, set):
            checked = self._hub_checked_keys = set()
        try:
            is_checked = item.checkState(0) == Qt.Checked
        except Exception:
            is_checked = False
        if is_checked:
            checked.add(key)
        else:
            checked.discard(key)
        self._hub_update_checked_label()
        try:
            self._on_hub_selection_changed(preserve_scroll=True)
        except Exception:
            pass

    def _on_hub_item_double_clicked(self, item, column):
        if column == 0:
            return
        try:
            self.open_selected_hub_file()
        except Exception:
            pass

    def _on_hub_header_clicked(self, idx):
        if idx != 0:
            return
        rows = {}
        try:
            rows = getattr(self, "_hub_rows", {}) or {}
        except Exception:
            rows = {}
        keys = [str(k) for k in rows.keys() if k]
        if not keys:
            return
        checked = getattr(self, "_hub_checked_keys", None)
        if not isinstance(checked, set):
            checked = self._hub_checked_keys = set()
        all_checked = all(k in checked for k in keys)
        if all_checked:
            for k in keys:
                checked.discard(k)
        else:
            checked.update(keys)
        tree = getattr(self, "tree_hub", None)
        if tree is not None:
            tree.blockSignals(True)
            try:
                cache = getattr(self, "_hub_item_cache", {}) or {}
                for k in keys:
                    ent = cache.get(k)
                    item = ent[1] if isinstance(ent, (tuple, list)) and len(ent) > 1 else None
                    if item is None:
                        continue
                    try:
                        item.setCheckState(0, Qt.Checked if k in checked else Qt.Unchecked)
                    except Exception:
                        pass
            finally:
                tree.blockSignals(False)
        self._hub_update_checked_label()
        try:
            self._on_hub_selection_changed(preserve_scroll=True)
        except Exception:
            pass

    def _render_hub_rows(self, preserve_scroll=False):
        """增量渲染统一下载记录列表（v5.2.8）。

        - 行项按 key 缓存，内容没变不重建、不重新触发缩略图线程；
        - 自动刷新时保留列表/详情的滚动条位置与多选状态，不再弹回顶部；
        - 只有筛选/排序真正变化时才调整树项顺序。
        """
        if not hasattr(self, "tree_hub"):
            return
        cur_key = self._hub_restore_key()
        try:
            selected_keys = {str(r.get("key") or "") for r in self._hub_selected_rows()}
        except Exception:
            selected_keys = set()
        try:
            scroll_v = self.tree_hub.verticalScrollBar().value() if preserve_scroll else 0
            scroll_h = self.tree_hub.horizontalScrollBar().value() if preserve_scroll else 0
        except Exception:
            scroll_v = scroll_h = 0
        query, status, method, site, days = self._hub_filter_values()
        all_rows = list(getattr(self, "_hub_all_rows", []) or [])
        try:
            filtered = _hub.filter_rows(all_rows, query=query, status=status, method=method,
                                        site=site, days=days, now=time.time())
        except Exception:
            filtered = all_rows
        self._hub_rows = {str(r.get("key") or ""): r for r in filtered}
        checked = getattr(self, "_hub_checked_keys", None)
        if not isinstance(checked, set):
            checked = self._hub_checked_keys = set()
        # 只保留当前筛选可见的勾选项，避免筛选后批量操作误伤隐藏行
        checked.intersection_update(self._hub_rows.keys())
        self._hub_update_checked_label()

        stats_all = _hub.summarize(all_rows)
        self.lbl_hub_stats.setText(TF(
            "显示 {n}/{total} 条  ·  进行中 {a}  ·  等待/暂挂 {p}  ·  已保存 {s}  ·  失败 {f}",
            "Showing {n}/{total}  ·  Active {a}  ·  Waiting/paused {p}  ·  Saved {s}  ·  Failed {f}",
            n=len(filtered), total=stats_all["total"], a=stats_all["active"], p=stats_all["pending"],
            s=stats_all["saved"], f=stats_all["failed"]))

        cache = getattr(self, "_hub_item_cache", None)
        if not isinstance(cache, dict):
            cache = self._hub_item_cache = {}
        tree = self.tree_hub
        tree.blockSignals(True)
        try:
            current_keys = []
            for i in range(tree.topLevelItemCount()):
                it = tree.topLevelItem(i)
                current_keys.append(str(it.data(0, Qt.UserRole) or ""))
            desired = []
            new_items = {}
            for r in filtered:
                key = str(r.get("key") or "")
                if not key:
                    continue
                view = self._hub_row_view(r)
                cached = cache.get(key)
                if cached is not None and cached[1] is not None:
                    item = cached[1]
                    if cached[0] != view:
                        self._apply_hub_item_view(item, key, view)
                        cache[key] = (view, item)
                else:
                    item = QTreeWidgetItem(["", "", "", "", "", "", "", ""])
                    self._apply_hub_item_view(item, key, view)
                    cache[key] = (view, item)
                desired.append(key)
                new_items[key] = item

            same_layout = (current_keys == desired)
            if not same_layout:
                # 增量同步树项顺序：只删除消失的行、插入新行、移动位置变化的行，
                # 不再 clear/take-all 后重建 1000+ 行（大库新任务插入从 ~700ms 降到毫秒级）。
                for i in range(len(current_keys) - 1, -1, -1):
                    k = current_keys[i]
                    if k not in new_items:
                        tree.takeTopLevelItem(i)
                        current_keys.pop(i)
                for pos, key in enumerate(desired):
                    if pos < len(current_keys) and current_keys[pos] == key:
                        continue
                    try:
                        j = current_keys.index(key)
                    except ValueError:
                        j = -1
                    if j >= 0:
                        item = tree.takeTopLevelItem(j)
                        current_keys.pop(j)
                        tree.insertTopLevelItem(pos, item)
                        current_keys.insert(pos, key)
                    else:
                        tree.insertTopLevelItem(pos, new_items[key])
                        current_keys.insert(pos, key)
            # 丢弃已不在当前视图里的缓存项（筛选变化时不占用内存）
            for k in list(cache):
                if k not in new_items:
                    cache.pop(k, None)

            # 当前选中项：当前行必须在选中集合内才算有效（避免程序化选择后 currentItem 与 selectedItems 不同步）
            restore_item = None
            if cur_key and (not selected_keys or cur_key in selected_keys):
                restore_item = new_items.get(cur_key)
            if restore_item is None:
                for k in desired:
                    if k in selected_keys:
                        restore_item = new_items[k]
                        break
            if restore_item is None and cur_key:
                restore_item = new_items.get(cur_key)
            if restore_item is None and desired:
                restore_item = new_items[desired[0]]

            if restore_item is not None:
                restore_key = str(restore_item.data(0, Qt.UserRole) or "")
                cur_item = tree.currentItem()
                if cur_item is not restore_item:
                    tree.setCurrentItem(restore_item, 0, QItemSelectionModel.NoUpdate)
                want_sel = {k for k in desired if k in selected_keys}
                was_rendered = bool(getattr(self, "_hub_tree_rendered_once", False))
                has_selected_in_view = any(k in selected_keys for k in desired)
                if not want_sel and (not was_rendered or (selected_keys and not has_selected_in_view)):
                    # 初次加载或原选中行已消失：默认选中当前恢复行，按钮/详情才有可操作对象；
                    # 用户主动清空选择后自动刷新不得偷偷重新选中旧行（避免误操作）。
                    want_sel = {restore_key}
                self._hub_tree_rendered_once = True
                cur_sel = set()
                for it in tree.selectedItems():
                    kk = str(it.data(0, Qt.UserRole) or "")
                    if kk:
                        cur_sel.add(kk)
                if cur_sel != want_sel:
                    tree.clearSelection()
                    for k in desired:
                        if k in want_sel:
                            new_items[k].setSelected(True)
            elif not desired:
                tree.clearSelection()
        finally:
            tree.blockSignals(False)

        # 触发按钮状态与详情预览；自动刷新时保留详情滚动位置
        self._on_hub_selection_changed(preserve_scroll=bool(preserve_scroll))
        try:
            vbar = self.tree_hub.verticalScrollBar()
            hbar = self.tree_hub.horizontalScrollBar()
            if preserve_scroll:
                vbar.setValue(min(scroll_v, vbar.maximum()))
                hbar.setValue(min(scroll_h, hbar.maximum()))
            else:
                vbar.setValue(0)
                hbar.setValue(0)
        except Exception:
            pass

    def _hub_selected_rows(self, include_current=False):
        """返回树中真正选中的行；默认不回退 currentItem，避免清空选择后误操作旧当前行。"""
        out = []
        try:
            items = list(self.tree_hub.selectedItems())
        except Exception:
            items = []
        rows = getattr(self, "_hub_rows", {}) or {}
        seen = set()
        for it in items:
            key = str(it.data(0, Qt.UserRole) or "")
            if key and key not in seen and key in rows:
                seen.add(key)
                out.append(rows[key])
        if not out and include_current:
            cur = self._hub_current_row()
            if cur:
                out.append(cur)
        return out

    def _hub_current_row(self):
        it = None
        try:
            selected = list(self.tree_hub.selectedItems())
        except Exception:
            selected = []
        try:
            cur = self.tree_hub.currentItem()
        except Exception:
            cur = None
        # 有选中行时以选中为准；currentItem 可能停留在已取消选中的旧行（例如程序化选择/重排后）
        if cur is not None and (not selected or cur in selected):
            it = cur
        elif selected:
            it = selected[0]
        elif cur is not None:
            it = cur
        if it is None:
            return None
        key = str(it.data(0, Qt.UserRole) or "")
        return (getattr(self, "_hub_rows", {}) or {}).get(key)

    def _selected_task_objs(self):
        rows = getattr(self, "_hub_task_rows", {}) or {}
        out = []
        seen = set()
        action_rows = self._hub_action_targets() if hasattr(self, "_hub_action_targets") else self._hub_selected_rows()
        for r in action_rows:
            tids = []
            for x in (r.get("task_ids") or []):
                xs = str(x or "").strip()
                if xs:
                    tids.append(xs)
            tid = str(r.get("task_id") or "").strip()
            if tid:
                tids.append(tid)
            for tid in tids:
                if tid in seen or tid not in rows:
                    continue
                seen.add(tid)
                out.append(rows[tid])
        return out

    @staticmethod
    def _hub_has_http_url(row):
        for k in ("page_url", "url"):
            if str((row or {}).get(k) or "").strip().lower().startswith(("http://", "https://")):
                return True
        return False

    @staticmethod
    def _hub_row_removable(row):
        """行本身是否可移除：只要有任务或历史记录即可（含正在下载/排队/暂挂，由移除流程先停止再删除）；纯本地文件不可移除。"""
        if not isinstance(row, dict):
            return False
        return bool(row.get("has_task") or row.get("has_record"))

    def _hub_row_removable_full(self, row):
        """合并行移除判断：有任务/历史记录即可移除；活动任务会在移除时真正停止/取消并彻底删除，不能变成幽灵任务。"""
        return self._hub_row_removable(row)

    def _link_task_state(self, tid):
        """按任务 ID 定位链接队列归属（活动/排队/暂挂）；比 source 字段更可靠。"""
        tid = str(tid or "").strip()
        if not tid:
            return "", None
        act = getattr(self, "_link_active", None) or {}
        if str(act.get("task_id") or "") == tid:
            return "active", act
        for it in list(getattr(self, "_link_queue", []) or []):
            if str((it or {}).get("task_id") or "") == tid:
                return "queued", it
        pit = (getattr(self, "_link_paused", {}) or {}).get(tid)
        if pit is not None:
            return "paused", pit
        return "", None

    def _task_queue_backend(self, task):
        """统一判定任务由哪条队列负责：优先看实际所在队列，再看 source/kind。

        兼容只绑定少量方法的轻量测试桩：没有 _link_task_state 时直接检查队列属性。
        """
        task = task if isinstance(task, dict) else {}
        tid = str(task.get("id") or "").strip()
        _state = ""
        fn = getattr(self, "_link_task_state", None)
        if callable(fn) and tid:
            try:
                _state, _ = fn(tid)
            except Exception:
                _state = ""
        elif tid:
            act = getattr(self, "_link_active", None) or {}
            if str(act.get("task_id") or "") == tid:
                _state = "active"
            elif any(str((it or {}).get("task_id") or "") == tid
                     for it in (getattr(self, "_link_queue", []) or [])):
                _state = "queued"
            elif tid in (getattr(self, "_link_paused", {}) or {}):
                _state = "paused"
        if _state:
            return "link"
        src = str(task.get("source") or "").strip().lower()
        kind = str(task.get("kind") or "").strip().lower()
        if src == "link" or kind == "link":
            return "link"
        return "worker"

    def _hub_sync_remove_button(self, rows=None):
        """按所选行状态同步“移除”按钮可用性与 tooltip（活动任务也可直接移除，移除会先停止后台任务）。"""
        btn = getattr(self, "btn_hub_remove", None)
        if btn is None:
            return
        if rows is None:
            rows = self._hub_action_targets() if hasattr(self, "_hub_action_targets") else self._hub_selected_rows()
        rows = list(rows)
        _rm_full = getattr(self, "_hub_row_removable_full", None)
        _rm_check = _rm_full if callable(_rm_full) else self._hub_row_removable
        can_remove = any(_rm_check(r) for r in rows)
        btn.setEnabled(can_remove)
        if can_remove:
            active = any(
                _hub.normalize_status(r.get("status")) not in _hub.TERMINAL_STATUSES
                and (r.get("has_task") or r.get("has_record")) for r in rows)
            if active:
                tip = T("移除所选任务/历史记录：进行中、排队、暂挂的任务会先真正停止并取消，再彻底删除记录，不会在后台继续或复活（不删除视频文件）",
                        "Remove selected tasks/history: active, queued and paused tasks are stopped and cancelled first, then fully removed—no ghost downloads (video files are kept)")
            else:
                tip = T("移除所选任务或历史记录（只删记录，不删除视频文件）",
                        "Remove selected task/history records (records only; video files are kept)")
        else:
            local_only = any(
                not (r.get("has_task") or r.get("has_record")) for r in rows if isinstance(r, dict))
            if not rows:
                tip = T("请先选择任务或历史记录（只删记录，不删除视频文件）",
                        "Select a task or history record first (records only; video files are kept)")
            elif local_only:
                tip = T("纯本地文件没有任务/历史记录，不能移除；请打开所在目录管理文件",
                        "Local-only files have no task/history record and cannot be removed here; manage them in their folder")
            else:
                tip = T("移除所选任务或历史记录（只删记录，不删除视频文件）",
                        "Remove selected task/history records (records only; video files are kept)")
        btn.setToolTip(tip)

    def _hub_clearable_counts(self):
        """统计可被“清空记录”清掉的内容：下载历史条数与任务条数（包含正在下载/排队/暂挂的任务）。"""
        rows = list(getattr(self, "_hub_all_rows", []) or [])
        n_records = 0
        n_tasks = 0
        for r in rows:
            if not isinstance(r, dict):
                continue
            if r.get("has_record"):
                n_records += 1
            if r.get("has_task"):
                n_tasks += 1
        return n_tasks, n_records

    def _hub_sync_clear_button(self):
        """清空按钮在有任务（含活动任务）或历史记录时启用，并说明活动任务会先停止再移除。"""
        btn = getattr(self, "btn_hub_clear", None)
        if btn is None:
            return
        history_on = core.feature_on(self.cfg, "capture_history")
        task_on = bool(_task_store is not None and self._task_store_enabled())
        n_tasks, n_records = self._hub_clearable_counts()
        can_hist = bool(history_on and n_records > 0)
        can_tasks = bool(task_on and n_tasks > 0)
        can = bool(can_hist or can_tasks)
        btn.setEnabled(can)
        if can:
            btn.setToolTip(TF(
                "清空 {r} 条下载历史与 {t} 条任务记录（正在下载/排队/暂挂的任务会先暂停并彻底停止、移除，不会在后台继续或复活；不删除视频文件）",
                "Clear {r} download history item(s) and {t} task record(s) (active/queued/paused tasks are stopped and removed first—no ghost downloads; video files are kept)",
                r=n_records if can_hist else 0, t=n_tasks if can_tasks else 0))
        else:
            tip = T("当前没有可清空的下载历史或任务记录（纯本地文件不会被清空）",
                    "No download history or task records to clear (local-only files are kept)")
            btn.setToolTip(tip)

    def _on_hub_selection_changed(self, preserve_scroll=False):
        if not hasattr(self, "btn_hub_start"):
            return
        self._hub_update_checked_label()
        rows = self._hub_selected_rows()
        action_rows = self._hub_action_targets() if hasattr(self, "_hub_action_targets") else rows
        task_rows = [r for r in action_rows if r.get("has_task") and r.get("task_id")]
        statuses = {_hub.normalize_status(r.get("status")) for r in task_rows}
        task_on = bool(_task_store is not None and self._task_store_enabled())
        _startable = ("waiting", "queued", "paused", "failed", "cancelled", "skipped")
        self.btn_hub_start.setEnabled(task_on and any(
            r.get("has_task") and _hub.normalize_status(r.get("status")) in _startable for r in action_rows))
        self.btn_hub_pause.setEnabled(task_on and any(
            r.get("has_task") and _hub.normalize_status(r.get("status")) in
            ("queued", "waiting", "downloading", "recording") for r in action_rows))
        self.btn_hub_resume.setEnabled(task_on and any(
            r.get("has_task") and _hub.normalize_status(r.get("status")) == "paused" for r in action_rows))
        self.btn_hub_cancel.setEnabled(task_on and bool(statuses - _hub.TERMINAL_STATUSES))
        self.btn_hub_retry.setEnabled(any(
            _hub.normalize_status(r.get("status")) in ("failed", "cancelled", "skipped")
            and (r.get("has_task") or self._hub_has_http_url(r)) for r in action_rows))
        self._hub_sync_remove_button(action_rows)
        self.btn_hub_play.setEnabled(any(bool(r.get("exists")) for r in action_rows))
        self.btn_hub_folder.setEnabled(any(bool(r.get("exists")) for r in action_rows))
        self.btn_hub_copy_url.setEnabled(any(self._hub_has_http_url(r) for r in action_rows))
        self._hub_sync_clear_button()
        if hasattr(self, "btn_hub_export"):
            self.btn_hub_export.setEnabled(bool(getattr(self, "_hub_all_rows", None)))
        if len(rows) == 1:
            self._show_hub_preview(rows[0], preserve_scroll=bool(preserve_scroll))
        elif len(rows) > 1:
            multi_key = ("multi", tuple(str(r.get("key") or "") for r in rows))
            if preserve_scroll and self._hub_preview_key == multi_key:
                return
            self._hub_preview_key = multi_key
            self._hub_preview_sig = None
            self._thumb_token += 1
            self._hub_cover_token = int(getattr(self, "_hub_cover_token", 0) or 0) + 1
            self._hub_cover_url = ""
            self._hub_cover_fallback_fp = ""
            self._hub_cover_failed_url = ""
            self._hub_thumb_key = None
            self._hub_thumb_pixmap = None
            self._hub_thumb_pending = None
            self._hub_thumb_failed_key = None
            try:
                self.lbl_hub_thumb.setPixmap(QPixmap())
                self.lbl_hub_thumb.setText(TF("已选择 {n} 条记录", "{n} item(s) selected", n=len(rows)))
                self.txt_hub_detail.setHtml(self._hub_detail_html(
                    TF("已选择 {n} 条记录", "{n} item(s) selected", n=len(rows)),
                    [T("使用上方按钮统一打开、复制、重试或移除；详细预览需单选一条。",
                       "Use the buttons above to open, copy, retry or remove; select one item for full preview.")]))
                self.txt_hub_detail.verticalScrollBar().setValue(0)
                self.lbl_hub_parts.setVisible(False)
                self.lst_hub_parts.setVisible(False)
                self.lst_hub_parts.clear()
                self.btn_hub_open_file.setText(T("播放 / 打开文件", "Play / Open file"))
            except Exception:
                pass
        else:
            self._reset_hub_preview()

    @staticmethod
    def _hub_detail_html(title, meta_lines=None, note="", path="", err=""):
        """把预览详情拼成安全转义的富文本（由 QTextBrowser 自动换行/滚动）。"""
        esc = html.escape
        out = ['<div style="font-weight:700;color:#111827;font-size:13px;">%s</div>'
               % esc(str(title or "")).replace("\n", "<br>")]
        lines = [esc(str(x)) for x in (meta_lines or []) if str(x or "").strip()]
        if lines:
            out.append('<div style="color:#4b5563;margin-top:5px;">%s</div>' % "<br>".join(lines))
        if str(note or "").strip():
            out.append('<div style="color:#6b7280;margin-top:5px;">%s</div>' % esc(str(note)))
        if str(path or "").strip():
            out.append('<div style="color:#6b7280;margin-top:5px;">%s</div>' % esc(str(path)))
        if str(err or "").strip():
            out.append('<div style="color:#d97706;margin-top:5px;">%s</div>' % esc(str(err)))
        return "".join(out)

    def _reset_hub_preview(self):
        self._thumb_token += 1
        self._hub_cover_token = int(getattr(self, "_hub_cover_token", 0) or 0) + 1
        self._hub_cover_url = ""
        self._hub_cover_fallback_fp = ""
        self._hub_cover_failed_url = ""
        self._hub_preview_key = None
        self._hub_preview_sig = None
        self._hub_thumb_key = None
        self._hub_thumb_pixmap = None
        self._hub_thumb_pending = None
        self._hub_thumb_failed_key = None
        if not hasattr(self, "lbl_hub_thumb"):
            return
        self.btn_hub_open_file.setText(T("播放 / 打开文件", "Play / Open file"))
        self.lbl_hub_thumb.setPixmap(QPixmap())
        self.lbl_hub_thumb.setText(T("选择一条记录查看预览", "Select an item to preview"))
        self.txt_hub_detail.setHtml("")
        self.lbl_hub_parts.setVisible(False)
        self.lst_hub_parts.setVisible(False)
        self.lst_hub_parts.clear()
        for name in ("btn_hub_open_file", "btn_hub_open_dir", "btn_hub_open_src", "btn_hub_copy_path"):
            b = getattr(self, name, None)
            if b is not None:
                b.setEnabled(False)

    def _show_hub_thumb_pixmap(self, pm):
        try:
            if pm is None or pm.isNull():
                return
            w = max(16, self.lbl_hub_thumb.width() - 8)
            h = max(16, self.lbl_hub_thumb.height() - 8)
            self.lbl_hub_thumb.setText("")
            self.lbl_hub_thumb.setPixmap(pm.scaled(w, h, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        except Exception:
            pass

    def _hub_cover_url_for_row(self, row):
        """从记录行/任务/历史及其 media_sel 中解析视频封面地址。"""
        def _from(obj):
            if not isinstance(obj, dict):
                return ""
            cu = str(obj.get("cover_url") or "").strip()
            if cu:
                return cu
            raw = str(obj.get("media_sel") or "").strip()
            if raw:
                try:
                    d = json.loads(raw)
                    if isinstance(d, dict):
                        return str(d.get("cover_url") or "").strip()
                except Exception:
                    pass
            return ""
        if not isinstance(row, dict):
            return ""
        for src in (row, row.get("task"), row.get("record")):
            cu = _from(src)
            if cu:
                return cu
        return ""

    def _show_hub_cover_pixmap(self, pm, cover_url=""):
        if pm is None or pm.isNull():
            return False
        self._hub_thumb_key = ("cover", str(cover_url or ""))
        self._hub_thumb_pixmap = pm
        self._hub_thumb_pending = None
        self._hub_thumb_failed_key = None
        self._hub_cover_failed_url = ""
        self.lbl_hub_thumb.setPixmap(QPixmap())
        self._show_hub_thumb_pixmap(pm)
        return True

    def _show_hub_cover_unavailable(self, ckey=None):
        """封面缓存失败且没有可回退的本地视频时的统一占位状态。"""
        if ckey is not None:
            self._hub_thumb_key = ckey
            self._hub_thumb_pixmap = None
            self._hub_thumb_pending = None
            self._hub_thumb_failed_key = ckey
        self.lbl_hub_thumb.setPixmap(QPixmap())
        self.lbl_hub_thumb.setText(T("封面缓存失败，且没有可预览的本地视频文件",
                                     "Cover caching failed and there is no local video file to preview"))

    def _start_hub_cover_fetch(self, cover_url, row):
        """启动指定封面的后台缓存线程；调用方负责保证 _hub_cover_token 当前有效。"""
        cover_url = str(cover_url or "").strip()
        ckey = ("cover", cover_url)
        ctok = int(getattr(self, "_hub_cover_token", 0) or 0)
        self._hub_cover_url = cover_url
        self._hub_cover_failed_url = ""
        self._hub_thumb_key = ckey
        self._hub_thumb_pixmap = None
        self._hub_thumb_pending = ckey
        self._hub_thumb_failed_key = None
        self.lbl_hub_thumb.setPixmap(QPixmap())
        self.lbl_hub_thumb.setText(T("正在缓存视频封面…", "Caching video cover…"))
        _ref = str(row.get("page_url") or row.get("url") or "")
        _pag = str(row.get("page_url") or row.get("url") or "")
        _cfg_snap = dict(getattr(self, "cfg", {}) or {})

        def _cover_worker(url=cover_url, ref=_ref, page=_pag, tok=ctok, cfg=_cfg_snap):
            out = ""
            try:
                out = core.fetch_link_cover(url, cfg, referer=ref, page_url=page)
            except Exception:
                out = ""
            try:
                self.bridge.sig.emit("hub_cover", {"token": tok, "url": url, "path": out})
            except Exception:
                pass

        try:
            threading.Thread(target=_cover_worker, daemon=True, name="hub-cover").start()
        except Exception:
            self._on_hub_cover({"token": ctok, "url": cover_url, "path": ""})

    def _start_hub_local_thumb(self, fp):
        """回退：用本地视频文件抽帧生成缩略图（无封面或封面缓存失败时）。"""
        video_exts = (".mp4", ".mov", ".mkv", ".flv", ".ts", ".webm", ".m4v", ".avi")
        if not (fp and os.path.isfile(fp) and fp.lower().endswith(video_exts)):
            return False
        try:
            stt = os.stat(fp)
            tkey = (fp, int(getattr(stt, "st_mtime_ns", 0)), int(stt.st_size))
        except Exception:
            tkey = (fp, 0, 0)
        if self._hub_thumb_key == tkey:
            if isinstance(self._hub_thumb_pixmap, QPixmap) and not self._hub_thumb_pixmap.isNull():
                self._show_hub_thumb_pixmap(self._hub_thumb_pixmap)
                return True
            if self._hub_thumb_failed_key == tkey:
                self.lbl_hub_thumb.setPixmap(QPixmap())
                self.lbl_hub_thumb.setText(T("暂无缩略图（缺少 ffmpeg 或视频无法解码）",
                                             "No thumbnail (ffmpeg missing or video cannot be decoded)"))
                return True
            # 同一文件的缩略图仍在后台生成（例如切换预览时 token 已更新）：不能直接返回，
            # 否则旧线程结果因 token 过期被丢弃，新预览会永远停在“正在生成预览图…”。
        self._hub_thumb_key = tkey
        self._hub_thumb_pixmap = None
        self._hub_thumb_pending = tkey
        self._hub_thumb_failed_key = None
        self._thumb_token += 1
        token = self._thumb_token
        self.lbl_hub_thumb.setPixmap(QPixmap())
        self.lbl_hub_thumb.setText(T("正在生成预览图…", "Generating thumbnail…"))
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

        threading.Thread(target=worker, daemon=True, name="hub-thumb").start()
        return True

    def _show_hub_preview(self, row, preserve_scroll=False):
        """刷新右侧详情。自动刷新且行/内容未变时直接返回，保留详情滚动位置，不重复生成缩略图。"""
        if not isinstance(row, dict) or not hasattr(self, "lbl_hub_thumb"):
            self._reset_hub_preview()
            return
        fp = str(row.get("file") or "")
        exists = bool(fp and os.path.isfile(fp))
        ts = float(row.get("ts") or 0.0)
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else "-"
        st = self._hub_status_text(row.get("status"))
        method = self._hub_method_text(row.get("method"))
        meta_lines = [
            TF("时间：{t}", "Time: {t}", t=when),
            TF("下载方式：{m}   状态：{s}", "Method: {m}   Status: {s}", m=method, s=st),
            TF("站点：{site}   大小：{z}", "Site: {site}   Size: {z}",
               site=str(row.get("site") or "-"), z=fmt_size(row.get("bytes") or 0) if row.get("bytes") else "-"),
        ]
        if str(row.get("task_id") or ""):
            meta_lines.append(TF("任务：{tid}", "Task: {tid}", tid=str(row.get("task_id"))))
        if str(row.get("url") or ""):
            meta_lines.append(TF("来源：{u}", "Source: {u}", u=str(row.get("url"))[:180]))
        err_text = str(row.get("detail") or row.get("err") or row.get("why") or "").strip()

        # 直播回看分段（仅历史记录带完整信息时）
        parts = []
        rec = row.get("record")
        if isinstance(rec, dict) and core.capture_kind_group(rec) == "live":
            try:
                parts = core.live_replay_parts(rec, getattr(self, "_hub_records", []) or [])
            except Exception:
                parts = []
        cur_hk = str(row.get("history_key") or "")
        part_sig = tuple((str(p.get("file") or ""), str(p.get("title") or ""), core.capture_record_key(p)) for p in parts)
        is_live = _hub.normalize_status(row.get("status")) == "recording" or bool(row.get("live"))
        key = str(row.get("key") or "")
        cover_url = self._hub_cover_url_for_row(row)
        sig = (key, str(row.get("title") or ""), tuple(meta_lines),
               str(row.get("method") or ""), fp, exists, err_text[:300], is_live, cover_url,
               part_sig, len(getattr(self, "_hub_records", []) or []))
        if preserve_scroll and self._hub_preview_key == key and self._hub_preview_sig == sig:
            return
        old_scroll = 0
        same_row = (self._hub_preview_key == key)
        if preserve_scroll and same_row:
            try:
                old_scroll = int(self.txt_hub_detail.verticalScrollBar().value())
            except Exception:
                old_scroll = 0
        self._hub_preview_key = key
        self._hub_preview_sig = sig

        self.txt_hub_detail.setHtml(self._hub_detail_html(
            str(row.get("title") or T("（无标题）", "(Untitled)")),
            meta_lines,
            TF("下载方法：{m}", "How it downloads: {m}", m=_hub.method_note(row.get("method"), get_language())),
            fp if fp else T("（无本地文件）", "(No local file)"),
            TF("说明：{m}", "Details: {m}", m=err_text[:300]) if err_text else ""))
        try:
            self.txt_hub_detail.verticalScrollBar().setValue(old_scroll if (preserve_scroll and old_scroll) else 0)
        except Exception:
            pass

        self.lst_hub_parts.clear()
        if parts:
            for i, part in enumerate(parts, 1):
                pfp = str(part.get("file") or "")
                p_ok = bool(pfp and os.path.isfile(pfp))
                txt = TF("第 {n} 段 · {z} · {name}", "Part {n} · {z} · {name}",
                         n=i, z=fmt_size(part.get("bytes") or 0) if part.get("bytes") else "-",
                         name=os.path.basename(pfp) or part.get("title") or "-")
                if not p_ok:
                    txt += T("（文件不存在）", " (missing)")
                it = QListWidgetItem(txt)
                it.setData(Qt.UserRole, part)
                self.lst_hub_parts.addItem(it)
                if core.capture_record_key(part) == cur_hk:
                    self.lst_hub_parts.setCurrentItem(it)
            self.lbl_hub_parts.setVisible(True)
            self.lst_hub_parts.setVisible(True)
        else:
            self.lbl_hub_parts.setVisible(False)
            self.lst_hub_parts.setVisible(False)

        self.btn_hub_open_file.setText(T("回看直播片段", "Replay live part") if is_live else T("播放 / 打开文件", "Play / Open file"))
        self.btn_hub_open_file.setEnabled(exists)
        self.btn_hub_open_dir.setEnabled(exists)
        self.btn_hub_copy_path.setEnabled(bool(fp or row.get("url") or row.get("page_url")))
        self.btn_hub_open_src.setEnabled(self._hub_has_http_url(row))

        # 缩略图（v6.0.7）：视频优先用平台封面（磁盘缓存，未下载也能看）；
        # 无封面或封面缓存失败时才回退本地视频抽帧，避免“只能本地预览”。
        video_exts = (".mp4", ".mov", ".mkv", ".flv", ".ts", ".webm", ".m4v", ".avi")
        is_video_file = bool(exists and fp.lower().endswith(video_exts))
        if not same_row:
            # 切到另一行时清掉上一行的封面失败记忆，允许重新尝试；同一行自动刷新不重复请求。
            self._hub_cover_failed_url = ""
        old_cover_url = str(getattr(self, "_hub_cover_url", "") or "")
        ckey = ("cover", cover_url) if cover_url else None
        same_cover_pending = bool(
            ckey and self._hub_thumb_key == ckey and self._hub_thumb_pending == ckey
            and old_cover_url == cover_url)
        self._hub_cover_url = cover_url
        self._hub_cover_fallback_fp = fp if is_video_file else ""
        # 切换预览对象时作废在途的本地截图；同一封面地址的缓存线程仍在跑时保留其 token，
        # 否则切到共享同一封面的另一行会把在途结果作废，新预览永远停在“正在缓存…”。
        self._thumb_token += 1
        if not same_cover_pending:
            self._hub_cover_token = int(getattr(self, "_hub_cover_token", 0) or 0) + 1
        if cover_url:
            cached = core.cached_link_cover_path(cover_url)
            if not cached:
                for _alias in (row.get("page_url"), row.get("url")):
                    _alias = str(_alias or "").strip()
                    if _alias:
                        cached = core.cached_link_cover_path(_alias)
                        if cached:
                            break
            pm0 = QPixmap(cached) if cached else QPixmap()
            if cached and not pm0.isNull():
                self._show_hub_cover_pixmap(pm0, cover_url)
            elif cover_url == self._hub_cover_failed_url:
                # 同一行自动刷新时封面已知失败：不重复请求，直接用本地抽帧或失败占位。
                if not (is_video_file and self._start_hub_local_thumb(fp)):
                    self._show_hub_cover_unavailable(ckey)
            elif same_cover_pending:
                # 封面仍在后台缓存中（线程保留有效 token），保持提示文案等待结果。
                self._hub_thumb_key = ckey
                self._hub_thumb_pixmap = None
                self._hub_thumb_pending = ckey
                self._hub_thumb_failed_key = None
                self.lbl_hub_thumb.setPixmap(QPixmap())
                self.lbl_hub_thumb.setText(T("正在缓存视频封面…", "Caching video cover…"))
            else:
                self._start_hub_cover_fetch(cover_url, row)
        elif is_video_file:
            self._start_hub_local_thumb(fp)
        else:
            self._hub_thumb_key = None
            self._hub_thumb_pixmap = None
            self._hub_thumb_pending = None
            self._hub_thumb_failed_key = None
            self.lbl_hub_thumb.setPixmap(QPixmap())
            self.lbl_hub_thumb.setText(T("该记录没有可预览的本地视频文件或视频封面",
                                         "No local video file or video cover to preview"))

    def _on_hub_cover(self, data):
        try:
            if not isinstance(data, dict):
                return
            if int(data.get("token") or -1) != int(getattr(self, "_hub_cover_token", -1)):
                return
            url = str(data.get("url") or "")
            if url != str(self._hub_cover_url or ""):
                return
            path = str(data.get("path") or "")
            pm = QPixmap(path) if (path and os.path.isfile(path)) else QPixmap()
            if pm is not None and not pm.isNull():
                self._show_hub_cover_pixmap(pm, url or self._hub_cover_url)
                return
            cur_url = url or str(getattr(self, "_hub_cover_url", "") or "")
            ckey = ("cover", cur_url)
            self._hub_cover_failed_url = cur_url
            self._hub_thumb_pending = None
            if self._hub_thumb_key == ckey:
                self._hub_thumb_failed_key = ckey
                self._hub_thumb_pixmap = None
            if self._hub_cover_fallback_fp and self._start_hub_local_thumb(self._hub_cover_fallback_fp):
                return
            self._show_hub_cover_unavailable(ckey)
        except Exception:
            pass

    def _on_hub_thumb(self, data):
        try:
            if not isinstance(data, dict):
                return
            if int(data.get("token") or -1) != int(self._thumb_token):
                return
            self._hub_thumb_pending = None
            path = str(data.get("path") or "")
            if not path or not os.path.isfile(path):
                self._hub_thumb_pixmap = None
                self._hub_thumb_failed_key = self._hub_thumb_key
                self.lbl_hub_thumb.setPixmap(QPixmap())
                self.lbl_hub_thumb.setText(T("暂无缩略图（缺少 ffmpeg 或视频无法解码）",
                                             "No thumbnail (ffmpeg missing or video cannot be decoded)"))
                return
            pm = QPixmap(path)
            if pm.isNull():
                self._hub_thumb_pixmap = None
                self._hub_thumb_failed_key = self._hub_thumb_key
                self.lbl_hub_thumb.setText(T("缩略图读取失败", "Could not read thumbnail"))
                return
            self._hub_thumb_pixmap = pm
            self._hub_thumb_failed_key = None
            self._show_hub_thumb_pixmap(pm)
        except Exception:
            pass

    def _play_hub_live_part(self, item):
        try:
            if item is None:
                return
            part = item.data(Qt.UserRole)
            pfp = str((part or {}).get("file") or "")
            if pfp and os.path.isfile(pfp):
                QDesktopServices.openUrl(QUrl.fromLocalFile(pfp))
            else:
                QMessageBox.information(self, T("文件不存在", "File not found"),
                                        T("这个直播分段没有可播放的本地视频文件。", "This live part has no local video file to play."))
        except Exception:
            pass

    def open_selected_hub_file(self):
        rows = self._hub_action_targets() if hasattr(self, "_hub_action_targets") else self._hub_selected_rows()
        cur = self._hub_current_row()
        ordered = ([cur] if cur else []) + [r for r in rows if r is not cur]
        for r in ordered:
            fp = str((r or {}).get("file") or "")
            if fp and os.path.isfile(fp):
                try:
                    QDesktopServices.openUrl(QUrl.fromLocalFile(fp))
                except Exception as e:
                    QMessageBox.warning(self, T("无法播放", "Could not play"), str(e))
                return
        if rows:
            QMessageBox.information(self, T("文件不存在", "File not found"),
                                    T("所选记录没有可打开的本地视频文件（可能仍在下载、已移动或已删除）。",
                                      "The selected item has no local video file to open (it may still be downloading, moved or deleted)."))

    def open_selected_hub_folder(self):
        cur = self._hub_current_row()
        rows = self._hub_action_targets() if hasattr(self, "_hub_action_targets") else self._hub_selected_rows()
        ordered = ([cur] if cur else []) + [r for r in rows if r is not cur]
        for r in ordered:
            fp = str((r or {}).get("file") or "")
            if not fp:
                continue
            folder = fp if os.path.isdir(fp) else os.path.dirname(fp)
            if folder and os.path.isdir(folder):
                try:
                    QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
                except Exception as e:
                    QMessageBox.warning(self, T("打不开文件夹", "Could not open folder"), str(e))
                return
        if rows:
            QMessageBox.information(self, T("没有文件夹", "No folder"),
                                    T("所选记录没有本地文件路径；未完成的下载可在保存目录查看。",
                                      "The selected item has no local file path; unfinished downloads live in the save folder."))

    def open_selected_hub_source(self):
        r = self._hub_current_row()
        if not r:
            return
        u = str(r.get("page_url") or r.get("url") or "").strip()
        if not u.lower().startswith(("http://", "https://")):
            return
        try:
            QDesktopServices.openUrl(QUrl(u))
        except Exception as e:
            QMessageBox.warning(self, T("打不开链接", "Could not open link"), str(e))

    def copy_selected_hub_urls(self):
        urls = []
        _rows = self._hub_action_targets() if hasattr(self, "_hub_action_targets") else self._hub_selected_rows()
        for r in _rows:
            u = str(r.get("page_url") or r.get("url") or "").strip()
            if u.lower().startswith(("http://", "https://")) and u not in urls:
                urls.append(u)
        if not urls:
            self.set_msg(T("所选记录没有可复制的链接。", "The selected item(s) have no link to copy."), ok=False)
            return
        try:
            QApplication.clipboard().setText("\n".join(urls))
            self.set_msg(TF("已复制 {n} 条链接到剪贴板。", "Copied {n} link(s) to the clipboard.", n=len(urls)), ok=True)
        except Exception:
            pass

    def copy_hub_path(self):
        r = self._hub_current_row()
        if not r:
            return
        text = str(r.get("file") or r.get("page_url") or r.get("url") or "")
        if not text:
            return
        try:
            QApplication.clipboard().setText(text)
            self.set_msg(T("已复制路径到剪贴板。", "Path copied to the clipboard."), ok=True)
        except Exception:
            pass

    @staticmethod
    def _hub_pick_url(row):
        for k in ("url", "page_url"):
            u = str((row or {}).get(k) or "").strip()
            if u.lower().startswith(("http://", "https://")):
                return u
        return ""

    @staticmethod
    def _hub_task_definition_lost(task):
        blob = " ".join(str((task or {}).get(k) or "") for k in ("detail", "err", "why"))
        return "原任务定义已丢失" in blob

    def _hub_merged_link_detail(self, task, default_detail=""):
        """链接任务重试时若已合并到同链接的现有队列项，返回 (真实详情, 是否合并)。"""
        tid = str((task or {}).get("id") or "").strip()
        try:
            cur = _task_store.get_task(tid) if (_task_store is not None and tid) else None
        except Exception:
            cur = None
        if isinstance(cur, dict) and _hub.normalize_status(cur.get("status")) == "cancelled":
            d = str(cur.get("detail") or "")
            if d and "已在" in d:
                return d, True
        return default_detail, False

    def _hub_link_fallback_from_task(self, task, row=None, row_url=""):
        """worker 定义丢失后的知情降级：把原任务按来源链接改走链接下载队列。

        返回 (ok, detail, duplicate)。仅在任务记录里已有“原任务定义已丢失”失败标记时触发，
        所以第一次失败只提示，第二次用户点重试/开始/继续才会真正切换通道。
        """
        task = task if isinstance(task, dict) else {}
        if not MainWindow._hub_task_definition_lost(task):
            return False, "", False
        u = str(row_url or "").strip()
        if not u.lower().startswith(("http://", "https://")):
            u = MainWindow._hub_pick_url(row) or str(task.get("url") or task.get("page_url") or "").strip()
        if not u.lower().startswith(("http://", "https://")):
            return False, "", False
        job = {"url": u, "task_hint": dict(task), "force_link": True}
        if task.get("ssrf_strict") or (row or {}).get("ssrf_strict"):
            job["ssrf_strict"] = True
        try:
            added = int(self._enqueue_link_jobs([job], pump=True) or 0)
        except Exception:
            added = 0
        if added:
            detail = "原任务定义已丢失，已改用链接下载重新开始"
            if MainWindow._hub_queue_paused(self):
                detail = MainWindow._hub_queue_paused_detail(self, "原任务定义已丢失，已改用链接下载加入等待队列")
            return True, detail, False
        # 同一链接已在队列/下载中：合并到已有队列项，不重复排队，也不删除用户当前行
        try:
            qkey = self._link_queue_key(u, None)
            if qkey and qkey in self._link_known_keys():
                _dkind, _ditem = self._link_find_duplicate(qkey)
                _ddetail = ""
                if _dkind == "paused":
                    _ptid = str((_ditem or {}).get("task_id") or "").strip()
                    if _ptid and self._resume_link_task(_ptid):
                        _ddetail = "原任务定义已丢失；同一链接已在暂挂队列，已恢复下载"
                elif _dkind == "queued":
                    _kick_link_pump(self)
                    _ddetail = "原任务定义已丢失；该链接已在下载队列中，已继续处理"
                elif _dkind == "active":
                    _ddetail = "原任务定义已丢失；该链接正在下载中"
                if _ddetail:
                    tid = str(task.get("id") or "").strip()
                    if tid and _task_store is not None:
                        try:
                            self._task_upsert_safe(
                                tid, status="cancelled", err="同一链接已在下载队列中，已合并重试",
                                why="已在队列中", detail=_ddetail, finished=time.time(),
                                updated=time.time(), run_id=task.get("run_id") or "", bump_run=True)
                        except Exception:
                            pass
                    if MainWindow._hub_queue_paused(self) and _dkind == "queued":
                        _ddetail = MainWindow._hub_queue_paused_detail(self, _ddetail)
                    return True, _ddetail, True
        except Exception:
            pass
        return False, "", False

    def retry_selected_hub_rows(self):
        sel = self._hub_action_targets() if hasattr(self, "_hub_action_targets") else self._hub_selected_rows()
        if not sel:
            return
        handled = handled_duplicate = bad = pending_cmd = recovering = skipped = 0
        _fb_fn = getattr(self, "_hub_link_fallback_from_task", None)
        task_rows = getattr(self, "_hub_task_rows", {}) or {}

        def _retry_one_task(task, r):
            nonlocal handled, handled_duplicate, bad, pending_cmd, recovering, skipped
            st = str(task.get("status") or "").strip().lower()
            if st not in ("failed", "cancelled", "skipped"):
                skipped += 1
                return
            if MainWindow._task_queue_backend(self, task) == "link":
                ok = bool(self._hub_requeue_link_task(task, row=r))
                if ok:
                    detail = "已重新加入下载队列并开始下载"
                    if MainWindow._hub_queue_paused(self):
                        detail = MainWindow._hub_queue_paused_detail(self, detail)
                    _mg = getattr(self, "_hub_merged_link_detail", None)
                    detail, _merged = (_mg(task, detail) if callable(_mg) else (detail, False))
                    self._hub_set_action_feedback("✔ 已重试", "pending" if _merged else "success",
                                                  task=task, row=r, detail=detail)
                    handled += 1
                else:
                    self._hub_mark_task_action_result(task, r, False, "重试",
                                                      "缺少来源链接或链接校验未通过")
                    bad += 1
            else:
                _fb_ok, _fb_detail, _fb_dup = (_fb_fn(task, r) if callable(_fb_fn)
                                               else (False, "", False))
                if _fb_ok:
                    self._hub_set_action_feedback(
                        "✔ 已在队列" if _fb_dup else "✔ 已重试",
                        "pending" if _fb_dup else "success",
                        task=task, row=r, detail=_fb_detail)
                    if _fb_dup:
                        handled_duplicate += 1
                    else:
                        handled += 1
                    return
                state, detail = self._hub_send_worker_action(task, r, "retry", "重试")
                if state == "sent":
                    pending_cmd += 1
                elif state == "recovering":
                    recovering += 1
                else:
                    self._hub_mark_task_action_result(task, r, False, "重试", detail)
                    bad += 1

        def _retry_history_row(r):
            nonlocal handled, handled_duplicate, bad, skipped
            st = _hub.normalize_status(r.get("status"))
            if st not in ("failed", "cancelled", "skipped"):
                skipped += 1
                return
            u = self._hub_pick_url(r)
            if not u:
                self._hub_set_action_feedback("✖ 重试失败", "failed", row=r,
                                              detail="缺少来源链接，无法重试")
                bad += 1
                return
            try:
                qkey = self._link_queue_key(u, None)
                if qkey and qkey in self._link_known_keys():
                    _dkind, _ditem = self._link_find_duplicate(qkey)
                    if _dkind == "paused":
                        _ptid = str((_ditem or {}).get("task_id") or "").strip()
                        if not (_ptid and self._resume_link_task(_ptid)):
                            self._hub_set_action_feedback("✖ 重试失败", "failed", row=r, url=u,
                                                          detail="恢复已暂挂任务失败")
                            bad += 1
                            return
                        _ddetail = "已恢复队列中的暂挂任务"
                        if MainWindow._hub_queue_paused(self):
                            _ddetail = MainWindow._hub_queue_paused_detail(self, _ddetail)
                    elif _dkind == "queued":
                        _kick_link_pump(self)
                        _ddetail = "该链接已在下载队列中，已继续推动队列"
                        if MainWindow._hub_queue_paused(self):
                            _ddetail = MainWindow._hub_queue_paused_detail(self, "该链接已在下载队列中")
                    elif _dkind == "active":
                        _ddetail = "该链接正在下载中"
                    else:
                        self._hub_set_action_feedback("✖ 重试失败", "failed", row=r, url=u,
                                                      detail="队列状态异常，无法确认任务是否已启动")
                        bad += 1
                        return
                    self._hub_set_action_feedback("✔ 已在队列", "success", row=r, url=u,
                                                  detail=_ddetail)
                    handled_duplicate += 1
                    return
            except Exception:
                pass
            job = {"url": u}
            if r.get("ssrf_strict"):
                job["ssrf_strict"] = True
            added = self._enqueue_link_jobs([job], pump=True)
            if added:
                detail = "已重新加入下载队列并开始下载"
                if MainWindow._hub_queue_paused(self):
                    detail = MainWindow._hub_queue_paused_detail(self, detail)
                self._hub_set_action_feedback("✔ 已重试", "success", row=r, url=u,
                                              detail=detail)
                handled += 1
            else:
                self._hub_set_action_feedback("✖ 重试失败", "failed", row=r, url=u,
                                              detail="链接校验未通过或状态写入失败，无法重新入队")
                bad += 1

        for r in sel:
            ids = []
            for x in (r.get("task_ids") or []):
                xs = str(x or "").strip()
                if xs and xs not in ids:
                    ids.append(xs)
            tid = str(r.get("task_id") or "").strip()
            if tid and tid not in ids:
                ids.append(tid)
            task_objs = [task_rows.get(x) for x in ids if isinstance(task_rows.get(x), dict)]
            if task_objs:
                # 合并行里可能同时有“已保存”主任务与“失败/取消”附任务：逐个按自身状态处理
                for task in task_objs:
                    _retry_one_task(task, r)
            else:
                _retry_history_row(r)
        self.refresh_downloads(force=True)
        skip_note = TF(" 已跳过 {m} 条当前状态不支持重试的记录。",
                       " Skipped {m} item(s) whose status cannot be retried.", m=skipped) if skipped else ""
        if handled:
            if MainWindow._hub_queue_paused(self):
                _base = TF("已重新加入等待队列 {n} 个任务；保存队列当前已暂停，点「继续保存队列」后开始。",
                           "Queued {n} task(s); the save queue is paused—click Resume queue to start.",
                           n=handled)
            else:
                _base = TF("已重新开始 {n} 个任务，正在下载。",
                           "Restarted {n} task(s); downloading now.", n=handled)
            if handled_duplicate:
                _base += TF(" 另有 {d} 个链接已在队列中。",
                            " {d} more link(s) were already queued.", d=handled_duplicate)
            self.set_msg(_base + skip_note, ok=True)
        elif handled_duplicate:
            _dup_msg = T("该链接已在下载队列中，已继续处理。", "This link is already queued; continuing.")
            if MainWindow._hub_queue_paused(self):
                _dup_msg = MainWindow._hub_queue_paused_detail(self, _dup_msg)
            self.set_msg(_dup_msg + skip_note, ok=True)
        elif recovering:
            self.set_msg(T("后台保存进程未运行，正在自动重启，重启完成后会自动继续重试。",
                           "Background save worker is not running; restarting automatically and retry will continue.") + skip_note, ok=True)
        elif pending_cmd:
            self.set_msg(T("已发送重试请求，等待后台自动保存确认。", "Retry request sent; waiting for auto-save confirmation.") + skip_note, ok=True)
        elif bad:
            self.set_msg(TF("有 {n} 个任务重试失败，请查看左侧状态列的红色提示。",
                            "{n} task(s) failed to retry; check the red status in the list.", n=bad) + skip_note, ok=False)
        elif skipped:
            self.set_msg(T("所选记录当前状态不支持重试（仅失败、已取消或已跳过的记录可重试）。",
                           "The selected item(s) cannot be retried now (only failed, cancelled or skipped items can be retried)."), ok=False)
        else:
            self.set_msg(T("请先选择状态为失败、取消或跳过，且带来源链接/任务的记录。",
                           "Select a failed, cancelled or skipped item that has a task or source link."), ok=False)

    def _mark_link_item_removed(self, item):
        """给链接队列项打上移除标记：取消/杀进程/解除剪贴板抑制；dl_done 识别后清指针并忽略迟到写库。"""
        if not isinstance(item, dict):
            return False
        try:
            item.pop("_pause_intent", None)
            item.pop("_cancel_intent", None)
        except Exception:
            pass
        item["_remove_intent"] = True
        ev = item.get("cancel")
        if ev is not None:
            try:
                ev.set()
            except Exception:
                pass
        proc = None
        ph = item.get("proc_holder")
        if isinstance(ph, dict):
            proc = ph.get("proc")
        if proc is not None:
            try:
                core.terminate_process_tree(proc, timeout=3.0)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
        try:
            MainWindow._clip_forget_url(self, item.get("url"))
        except Exception:
            pass
        return True

    def _remove_link_tasks(self, task_ids, include_untracked=False):
        """彻底停止并移除链接任务（活动/排队/暂挂与持久化队列），不留下幽灵任务。返回移除的运行时项数。"""
        ids = {str(x or "").strip() for x in (task_ids or []) if str(x or "").strip()}
        removed = 0
        removed_keys = set()

        def _key_of(it):
            try:
                k = self._link_queue_key(it)
            except Exception:
                k = ""
            return str(k or "").strip()

        act = getattr(self, "_link_active", None)
        if isinstance(act, dict):
            atid = str(act.get("task_id") or "").strip()
            if include_untracked or (atid and atid in ids):
                _k = _key_of(act)
                if _k:
                    removed_keys.add(_k)
                self._mark_link_item_removed(act)
                dl_cancel = getattr(self, "dl_cancel", None)
                if dl_cancel is not None:
                    try:
                        dl_cancel.set()
                    except Exception:
                        pass
                proc = None
                ph = getattr(self, "dl_proc_holder", None)
                if isinstance(ph, dict):
                    proc = ph.get("proc")
                if proc is not None:
                    try:
                        core.terminate_process_tree(proc, timeout=3.0)
                    except Exception:
                        try:
                            proc.terminate()
                        except Exception:
                            pass
                removed += 1

        q = getattr(self, "_link_queue", None)
        if isinstance(q, list):
            keep = []
            for it in list(q):
                tid = str((it or {}).get("task_id") or "").strip() if isinstance(it, dict) else ""
                if include_untracked or (tid and tid in ids):
                    if isinstance(it, dict):
                        _k = _key_of(it)
                        if _k:
                            removed_keys.add(_k)
                        self._mark_link_item_removed(it)
                    removed += 1
                else:
                    keep.append(it)
            q[:] = keep

        paused = getattr(self, "_link_paused", None)
        if isinstance(paused, dict):
            for tid in list(paused.keys()):
                it = paused.get(tid) or {}
                tid2 = str((it or {}).get("task_id") or tid or "").strip() if isinstance(it, dict) else str(tid)
                if include_untracked or str(tid) in ids or (tid2 and tid2 in ids):
                    paused.pop(tid, None)
                    if isinstance(it, dict):
                        _k = _key_of(it)
                        if _k:
                            removed_keys.add(_k)
                        self._mark_link_item_removed(it)
                    removed += 1

        # 持久化队列同步：逐项 remove_key 才是真正删除；否则重启后 queued 项会复活成幽灵任务
        if include_untracked:
            try:
                import automation as auto
                auto.save_queue([])
            except Exception:
                pass
        else:
            for k in list(removed_keys):
                try:
                    fn = getattr(self, "_sync_persist_queue", None)
                    if callable(fn):
                        fn(remove_key=k)
                    else:
                        import automation as _auto
                        _auto.remove_from_queue(lambda it: self._link_queue_key(it) == k)
                except Exception:
                    pass
        try:
            fn = getattr(self, "_update_link_queue_ui", None)
            if callable(fn):
                fn()
        except Exception:
            pass
        try:
            fn = getattr(self, "_refresh_link_media_statuses", None)
            if callable(fn):
                fn()
        except Exception:
            pass
        return removed

    def _hard_remove_task_ids(self, task_ids, include_untracked_link=False):
        """统一硬移除入口（移除所选/清空记录共用）：
        1) 链接任务：活动进程/队列/暂挂/剪贴板抑制/持久化队列全部清理并打移除标记；
        2) worker 任务：发送 remove 命令（cancel 事件 + 杀进程树 + 清内存/重试 job + tombstone）；
        3) UI 任务库：delete_tasks 写入持久 tombstone，迟到事件无法复活。
        """
        ids = []
        seen = set()
        for x in (task_ids or []):
            xs = str(x or "").strip()
            if xs and xs not in seen:
                seen.add(xs)
                ids.append(xs)
        cache = getattr(self, "_hub_task_rows", None) or {}
        tasks = {}
        for tid in ids:
            t = cache.get(tid) if isinstance(cache, dict) else None
            if not isinstance(t, dict) and _task_store is not None:
                try:
                    t = _task_store.get_task(tid)
                except Exception:
                    t = None
            if isinstance(t, dict):
                tasks[tid] = t
        link_ids = set()
        worker_ids = []
        for tid in ids:
            task = tasks.get(tid) or {}
            try:
                backend = MainWindow._task_queue_backend(self, task) if task else "worker"
            except Exception:
                backend = "worker"
            try:
                fn_state = getattr(self, "_link_task_state", None)
                st = fn_state(tid)[0] if callable(fn_state) else ""
            except Exception:
                st = ""
            if st:
                backend = "link"
            if backend == "link":
                link_ids.add(tid)
            else:
                worker_ids.append(tid)
        link_removed = 0
        if link_ids or include_untracked_link:
            try:
                fn_rm = getattr(self, "_remove_link_tasks", None)
                if callable(fn_rm):
                    link_removed = fn_rm(link_ids, include_untracked=include_untracked_link)
                else:
                    link_removed = MainWindow._remove_link_tasks(self, link_ids, include_untracked=include_untracked_link)
            except Exception:
                link_removed = 0
        worker_removed = 0
        if worker_ids:
            try:
                fn_send = getattr(self, "_hub_send_worker_remove", None)
                if callable(fn_send):
                    worker_removed = fn_send(worker_ids)
                else:
                    worker_removed = MainWindow._hub_send_worker_remove(self, worker_ids)
            except Exception:
                worker_removed = 0
        db_ok = True
        if ids and _task_store is not None:
            try:
                db_ok = bool(_task_store.delete_tasks(ids))
            except Exception:
                db_ok = False
        pending = getattr(self, "_hub_worker_pending", None)
        if isinstance(pending, dict):
            for tid in ids:
                pending.pop(tid, None)
        try:
            fn_ref = getattr(self, "_refresh_link_media_statuses", None)
            if callable(fn_ref):
                fn_ref()
        except Exception:
            pass
        return {"db_ok": db_ok, "link_removed": link_removed,
                "worker_removed": worker_removed, "ids": ids}

    def _hub_send_worker_remove(self, ids):
        """逐个通知 worker 彻底移除任务（包括合并行里的所有 task_id）；链接任务不发给 worker。"""
        if _task_store is None or not ids:
            return 0
        tasks = getattr(self, "_hub_task_rows", None) or {}
        sent = 0
        for tid in ids:
            tid = str(tid or "").strip()
            if not tid:
                continue
            task = tasks.get(tid)
            if isinstance(task, dict):
                try:
                    if MainWindow._task_queue_backend(self, task) == "link":
                        continue
                except Exception:
                    pass
            try:
                if _task_store.send_command("remove", tid):
                    sent += 1
            except Exception:
                continue
        return sent

    def remove_selected_hub_rows(self):
        all_rows = self._hub_action_targets() if hasattr(self, "_hub_action_targets") else self._hub_selected_rows()
        _rm_full = getattr(self, "_hub_row_removable_full", None)
        _rm_check = _rm_full if callable(_rm_full) else self._hub_row_removable
        sel = [r for r in all_rows if _rm_check(r)]
        skipped = max(0, len(all_rows) - len(sel))
        if not sel:
            if all_rows:
                QMessageBox.information(
                    self, T("不能移除", "Cannot remove"),
                    T("所选记录都不能移除：纯本地文件没有任务/历史记录，不能从这里移除；请打开所在目录管理文件。",
                      "The selected item(s) cannot be removed: local-only files have no task/history record; manage them in their folder."))
            return
        active_sel = any(
            _hub.normalize_status(r.get("status")) not in _hub.TERMINAL_STATUSES
            and (r.get("has_task") or r.get("has_record")) for r in sel)
        if active_sel:
            confirm_text = TF("确定移除所选的 {n} 条任务/历史记录吗？\n其中正在下载、排队或暂挂的任务会先真正停止并取消，再彻底从列表删除，不会在后台继续下载，也不会变回幽灵任务；不会删除已保存的视频文件。",
                              "Remove the {n} selected task/history item(s)?\nActive, queued or paused tasks are stopped and cancelled first, then fully removed—nothing keeps downloading in the background or returns as a ghost task. Saved video files are not deleted.", n=len(sel))
        else:
            confirm_text = TF("确定移除所选的 {n} 条任务/历史记录吗？只删除列表记录，不会删除已保存的视频文件。",
                              "Remove the {n} selected task/history item(s)? Saved video files will not be deleted.", n=len(sel))
        if skipped:
            confirm_text += "\n" + TF("其余 {k} 条纯本地文件不会移除。",
                                      "{k} other selected local-only file(s) will not be removed.", k=skipped)
        ans = QMessageBox.question(
            self, T("移除所选记录", "Remove selected items"), confirm_text,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return
        ids = []
        keys = []
        files = []
        for r in sel:
            for x in (r.get("task_ids") or []):
                xs = str(x or "").strip()
                if xs and xs not in ids:
                    ids.append(xs)
            if r.get("task_id") and str(r.get("task_id")) not in ids:
                ids.append(str(r.get("task_id")))
            for x in (r.get("history_keys") or []):
                xs = str(x or "").strip()
                if xs and xs not in keys:
                    keys.append(xs)
            if r.get("history_key") and str(r.get("history_key")) not in keys:
                keys.append(str(r.get("history_key")))
            if r.get("file") and str(r.get("file")) not in files:
                files.append(str(r.get("file")))
        db_failed = False
        if ids or getattr(self, "_link_active", None):
            # 统一硬移除：链接任务停止活动进程/清队列暂挂/清持久化队列；worker 任务发 remove（取消+杀进程+清内存）；
            # UI 任务库 delete_tasks 写 tombstone，三者都完成，避免“记录移除了但后台还在写”的幽灵任务。
            _hard = getattr(self, "_hard_remove_task_ids", None)
            try:
                _rm_info = (_hard(ids) if callable(_hard)
                            else MainWindow._hard_remove_task_ids(self, ids)) or {}
            except Exception:
                _rm_info = {"db_ok": False}
            if ids and _task_store is not None and not _rm_info.get("db_ok", False):
                db_failed = True
        if _task_store is not None:
            _pending = getattr(self, "_hub_worker_pending", None)
            if isinstance(_pending, dict):
                for tid in ids:
                    _pending.pop(tid, None)
        rec_failed = False
        if keys:
            try:
                removed = core.delete_capture_records(keys)
            except Exception:
                removed = -1
            if removed is None or int(removed) < 0:
                rec_failed = True
        # 只有真正删除成功的行才做“本地文件抑制”，避免删除失败却把记录标成纯本地文件。
        ok_files = []
        failed_rows = 0
        removed_row_keys = set()
        for r in sel:
            need_db = bool(r.get("task_ids") or r.get("task_id"))
            need_rec = bool(r.get("history_keys") or r.get("history_key"))
            if (need_db and db_failed) or (need_rec and rec_failed):
                failed_rows += 1
                continue
            rk = str(r.get("key") or "").strip()
            if rk:
                removed_row_keys.add(rk)
            fp = str(r.get("file") or "").strip()
            if fp and fp not in ok_files:
                ok_files.append(fp)
        if removed_row_keys:
            _chk = getattr(self, "_hub_checked_keys", None)
            if isinstance(_chk, set):
                _chk.difference_update(removed_row_keys)
            self._hub_update_checked_label()
        # 被移除记录的本地文件如果还在：记住文件签名，刷新/重启后显示为「本地已保存」，
        # 不再被 auto_log.jsonl / saved_aweme.json 的旧索引拉回来显示成“客户端自动保存”。
        if ok_files and hasattr(_hub, "hub_mark_files_suppressed"):
            try:
                _hub.hub_mark_files_suppressed(getattr(core, "HUB_STATE_FILE", ""), ok_files)
            except Exception:
                pass
        self.refresh_downloads(force=True)
        removed_ok = len(sel) - failed_rows
        if failed_rows:
            reasons = []
            if db_failed:
                reasons.append(T("任务数据库不可写或记录被占用", "task database is busy or not writable"))
            if rec_failed:
                reasons.append(T("下载历史文件正被占用或无权限写入", "download history file is busy or not writable"))
            reason_txt = "；".join(reasons) if get_language() == "zh" else "; ".join(reasons)
            msg = TF("已移除 {ok} 条，{bad} 条移除失败：{r}", "Removed {ok}; {bad} failed: {r}",
                     ok=removed_ok, bad=failed_rows, r=reason_txt)
            self.set_msg(msg, ok=False)
            QMessageBox.warning(self, T("移除未完成", "Remove incomplete"), msg)
        else:
            msg = TF("已移除 {n} 条记录（未删除视频文件）。",
                     "Removed {n} record(s); video files were not deleted.", n=removed_ok)
            if skipped:
                msg += TF(" 已跳过 {k} 条纯本地文件记录。",
                          " Skipped {k} local-only item(s).", k=skipped)
            self.set_msg(msg, ok=True)

    def clear_hub_records(self):
        history_on = core.feature_on(self.cfg, "capture_history")
        task_on = bool(_task_store is not None and self._task_store_enabled())
        n_tasks, n_records = self._hub_clearable_counts()
        rows_all = list(getattr(self, "_hub_all_rows", []) or [])
        runtime_ids = set()
        act = getattr(self, "_link_active", None)
        if isinstance(act, dict) and act.get("task_id"):
            runtime_ids.add(str(act.get("task_id")))
        for it in list(getattr(self, "_link_queue", []) or []):
            if isinstance(it, dict) and it.get("task_id"):
                runtime_ids.add(str(it.get("task_id")))
        for it in list((getattr(self, "_link_paused", {}) or {}).values()):
            if isinstance(it, dict) and it.get("task_id"):
                runtime_ids.add(str(it.get("task_id")))
        db_task_ids = []
        if task_on:
            try:
                for t in (_task_store.load_tasks(limit=0) or []):
                    if isinstance(t, dict) and t.get("id"):
                        db_task_ids.append(str(t.get("id")))
            except Exception:
                db_task_ids = []
        row_task_ids = []
        for r in rows_all:
            if not isinstance(r, dict):
                continue
            for x in (r.get("task_ids") or []):
                xs = str(x or "").strip()
                if xs:
                    row_task_ids.append(xs)
            tid = str(r.get("task_id") or "").strip()
            if tid:
                row_task_ids.append(tid)
        all_task_ids = list(dict.fromkeys(list(db_task_ids) + row_task_ids + list(runtime_ids)))
        do_hist = bool(history_on and n_records > 0)
        do_tasks = bool((task_on and (all_task_ids or n_tasks > 0)) or runtime_ids)
        if not do_hist and not do_tasks:
            self._hub_sync_clear_button()
            self.set_msg(T("没有可清空的下载历史或任务记录（纯本地文件不会被清空）。",
                           "No download history or task records to clear (local-only files are kept)."),
                         ok=True)
            return
        task_count = len(all_task_ids) if do_tasks else 0
        if do_tasks and task_count <= 0:
            task_count = n_tasks
        active_count = sum(
            1 for r in rows_all
            if isinstance(r, dict)
            and (r.get("has_task") or r.get("task_id"))
            and _hub.normalize_status(r.get("status")) not in _hub.TERMINAL_STATUSES)
        if isinstance(act, dict) and act and not act.get("_remove_intent"):
            active_count = max(active_count, 1)
        parts_zh = []
        parts_en = []
        if do_tasks:
            parts_zh.append("%d 条任务（含正在下载/排队/暂挂）" % task_count)
            parts_en.append("%d task(s), including active/queued/paused" % task_count)
        if do_hist:
            parts_zh.append("%d 条下载历史" % n_records)
            parts_en.append("%d download history item(s)" % n_records)
        if get_language() == "zh":
            msg_q = ("确定清空 %s 吗？\n其中正在下载、排队、暂挂的任务会先暂停并彻底停止、取消，然后再从列表移除，不会在后台继续下载，也不会重新变回幽灵任务。\n不会删除任何本地视频文件；已保存的视频仍会以「本地已保存」保留在列表中。" % "、".join(parts_zh))
        else:
            msg_q = ("Clear " + ", ".join(parts_en)
                     + "?\nActive, queued and paused tasks are paused/stopped and cancelled first, then removed—nothing keeps downloading in the background or returns as a ghost task.\nNo local video files are deleted; saved videos remain listed as Local files.")
        ans = QMessageBox.question(
            self, T("清空下载记录", "Clear download records"), msg_q,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return
        # 1) 先通知 worker 一次性清空所有活动/排队/暂挂/延迟/重试任务（含不可见残留）
        if do_tasks and _task_store is not None:
            try:
                _task_store.send_command("clear_all", "*")
            except Exception:
                pass
        # 2) 链接运行时队列/活动进程/持久化队列全部停止并移除（活动任务等待 dl_done 识别 _remove_intent 后静默收尾）
        if do_tasks:
            _ids_for_link = list(all_task_ids)
            if not _ids_for_link and runtime_ids:
                _ids_for_link = list(runtime_ids)
            try:
                _hard = getattr(self, "_hard_remove_task_ids", None)
                if callable(_hard):
                    _hard(_ids_for_link, include_untracked_link=True)
                else:
                    MainWindow._hard_remove_task_ids(self, _ids_for_link, include_untracked_link=True)
            except Exception:
                try:
                    MainWindow._remove_link_tasks(self, set(runtime_ids), include_untracked=True)
                except Exception:
                    pass
        errors = []
        if do_tasks and _task_store is not None:
            try:
                if not _task_store.clear_tasks():
                    errors.append(T("任务记录清空失败（任务数据库不可写）",
                                    "failed to clear task records (task database not writable)"))
            except Exception:
                errors.append(T("任务记录清空失败（任务数据库不可写）",
                                "failed to clear task records (task database not writable)"))
        if do_hist:
            try:
                if not core.clear_download_history():
                    errors.append(T("下载历史清空失败（记录文件被占用或无权限写入）",
                                    "failed to clear download history (file busy or not writable)"))
            except Exception:
                errors.append(T("下载历史清空失败（记录文件被占用或无权限写入）",
                                "failed to clear download history (file busy or not writable)"))
        if errors:
            err_txt = "；".join(errors) if get_language() == "zh" else "; ".join(errors)
            msg_err = TF("清空记录失败：{e}", "Failed to clear records: {e}", e=err_txt)
            self.set_msg(msg_err, ok=False)
            QMessageBox.warning(self, T("清空失败", "Clear failed"), msg_err)
            self._hub_sync_clear_button()
            self.refresh_downloads(force=True)
            return
        # 3) 清理 UI 勾选/反馈/等待中的操作，避免旧任务状态残留在列表或反馈条
        try:
            chk = getattr(self, "_hub_checked_keys", None)
            if isinstance(chk, set):
                chk.clear()
            fb = getattr(self, "_hub_action_feedback", None)
            if isinstance(fb, dict):
                fb.clear()
            wp = getattr(self, "_hub_worker_pending", None)
            if isinstance(wp, dict):
                wp.clear()
            self._hub_update_checked_label()
        except Exception:
            pass
        # 记住清空时间点与现有文件签名：此前由 auto_log/saved_aweme 标记的本地文件统一改显示为“本地已保存”
        if hasattr(_hub, "hub_mark_cleared"):
            try:
                cleared_files = []
                for r in rows_all:
                    fp = str((r or {}).get("file") or "").strip()
                    if fp and fp not in cleared_files:
                        cleared_files.append(fp)
                _hub.hub_mark_cleared(getattr(core, "HUB_STATE_FILE", ""), files=cleared_files)
            except Exception:
                pass
        self.refresh_downloads(force=True)
        if get_language() == "zh":
            self.set_msg("已清空 " + "、".join(parts_zh) + "；进行中的任务已停止并移除（未删除视频文件）。", ok=True)
        else:
            self.set_msg("Cleared " + ", ".join(parts_en) + "; active tasks were stopped and removed (video files were not deleted).", ok=True)

    def export_hub_csv(self, path=None):
        """导出「下载记录」当前筛选结果（含任务/历史/本地文件/自动保存行）。"""
        rows = list((getattr(self, "_hub_rows", {}) or {}).values())
        if not rows:
            self.set_msg(T("当前筛选没有可导出的下载记录。", "No download record in the current filter to export."), ok=False)
            return None
        if path is None:
            default_name = "下载记录_%s.csv" % time.strftime("%Y%m%d_%H%M%S")
            f, _ = QFileDialog.getSaveFileName(self, T("导出下载记录 CSV", "Export downloads CSV"),
                                               os.path.join(os.path.expanduser("~"), default_name), "CSV (*.csv)")
            if not f:
                return None
            path = f
        try:
            n = _hub.hub_rows_to_csv(path, rows, lang=get_language())
            self.set_msg(TF("已导出 {n} 条当前筛选记录：{f}", "Exported {n} filtered record(s): {f}", n=n, f=path), ok=True)
            return n
        except Exception as e:
            QMessageBox.warning(self, T("导出失败", "Export failed"), str(e))
            return None

    def _on_tab_changed(self, idx):
        try:
            page = self.tabs.currentWidget()
            if page is getattr(self, "page_downloads", None):
                self.refresh_downloads()
            elif page is getattr(self, "page_schedules", None):
                self._refresh_schedules_ui()
        except Exception:
            pass

    # ---- 任务操作（复用统一下载列表的任务选择）----
    def _pause_link_task(self, task_id):
        now = time.time()
        act = getattr(self, "_link_active", None) or {}
        if act.get("task_id") == task_id:
            if getattr(self, "dl_running", False) and getattr(self, "dl_cancel", None) is not None:
                # 活动链接任务：先请求取消当前下载并在 dl_done 中识别“暂停意图”，
                # 真正停下后再转入 _link_paused；不在终止进程前假报已暂挂。
                act["_pause_intent"] = True
                act.pop("_cancel_intent", None)
                self.dl_cancel.set()
                proc = (getattr(self, "dl_proc_holder", None) or {}).get("proc")
                if proc is not None:
                    try:
                        core.terminate_process_tree(proc, timeout=3.0)
                    except Exception:
                        try:
                            proc.terminate()
                        except Exception:
                            pass
                self._task_upsert_safe(task_id, detail="正在暂停…", updated=now,
                                       run_id=act.get("run_id") or "")
                self._update_link_queue_ui()
                return True
            # 活动指针残留但下载线程并未在跑：直接转入暂挂
            try:
                self._link_active = None
            except Exception:
                pass
            item = dict(act)
            item.pop("_pause_intent", None)
            item.pop("_cancel_intent", None)
            item["cancel"] = threading.Event()
            item["proc_holder"] = {}
            if not hasattr(self, "_link_paused") or self._link_paused is None:
                self._link_paused = {}
            self._link_paused[task_id] = item
            _pause_fields = dict(status="paused", detail="已暂挂，点继续后排队", updated=now,
                                 run_id=item.get("run_id") or "")
            if item.get("ssrf_strict"):
                _pause_fields["ssrf_strict"] = True
            self._task_upsert_safe(task_id, **_pause_fields)
            try:
                self._sync_persist_queue(remove_key=self._link_queue_key(item))
            except Exception:
                pass
            self._update_link_queue_ui()
            return True
        for i, it in enumerate(list(getattr(self, "_link_queue", []) or [])):
            if it.get("task_id") == task_id:
                self._link_queue.pop(i)
                if not hasattr(self, "_link_paused") or self._link_paused is None:
                    self._link_paused = {}
                it.pop("_pause_intent", None)
                it.pop("_cancel_intent", None)
                self._link_paused[task_id] = it
                _pause_fields = dict(status="paused", detail="已暂挂，点继续后排队", updated=now,
                                     run_id=it.get("run_id") or "")
                if it.get("ssrf_strict"):
                    _pause_fields["ssrf_strict"] = True
                self._task_upsert_safe(task_id, **_pause_fields)
                try:
                    self._sync_persist_queue(remove_key=self._link_queue_key(it))
                except Exception:
                    pass
                self._update_link_queue_ui()
                return True
        return False

    def _resume_link_task(self, task_id, front=False):
        paused = getattr(self, "_link_paused", {}) or {}
        it = paused.pop(task_id, None)
        if it is None:
            return False
        if not hasattr(self, "_link_queue") or self._link_queue is None:
            self._link_queue = []
        it.pop("_pause_intent", None)
        it.pop("_cancel_intent", None)
        it["cancel"] = threading.Event()
        it["proc_holder"] = {}
        # 默认 FIFO 追加到队尾；用户点“开始所选/继续”明确要求优先时插到队首（置顶）。
        if front:
            self._link_queue.insert(0, it)
        else:
            self._link_queue.append(it)
        _resume_fields = dict(status="queued", detail=("已置顶，准备开始" if front else ""),
                              updated=time.time(), run_id=it.get("run_id") or "")
        if it.get("ssrf_strict"):
            _resume_fields["ssrf_strict"] = True
        self._task_upsert_safe(task_id, **_resume_fields)
        try:
            self._sync_persist_queue()
        except Exception:
            pass
        self._update_link_queue_ui()
        _kick_link_pump(self)
        return True

    def _cancel_link_task(self, task_id):
        now = time.time()
        act = getattr(self, "_link_active", None)
        if act and act.get("task_id") == task_id:
            act.pop("_pause_intent", None)
            act["_cancel_intent"] = True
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
            MainWindow._clip_forget_url(self, act.get("url"))
            self._task_upsert_safe(task_id, detail="正在取消…", updated=now,
                                   run_id=act.get("run_id") or "")
            return True
        for i, it in enumerate(list(self._link_queue or [])):
            if it.get("task_id") == task_id:
                self._link_queue.pop(i)
                (it.get("cancel") or threading.Event()).set()
                MainWindow._clip_forget_url(self, it.get("url"))
                self._task_upsert_safe(task_id, status="cancelled", err="已取消下载", why="已取消下载",
                                       finished=now, updated=now, run_id=it.get("run_id") or "",
                                       bump_run=True)
                try:
                    self._sync_persist_queue(remove_key=self._link_queue_key(it))
                except Exception:
                    pass
                self._update_link_queue_ui()
                return True
        paused = getattr(self, "_link_paused", {}) or {}
        if task_id in paused:
            pit = paused.pop(task_id, None) or {}
            MainWindow._clip_forget_url(self, pit.get("url"))
            self._task_upsert_safe(task_id, status="cancelled", err="已取消下载", why="已取消下载",
                                   finished=now, updated=now, run_id=pit.get("run_id") or "",
                                   bump_run=True)
            try:
                self._sync_persist_queue(remove_key=self._link_queue_key(pit))
            except Exception:
                pass
            self._update_link_queue_ui()
            return True
        return False

    def _auto_save_running(self):
        try:
            return bool(core.snapshot(self.cfg).get("running"))
        except Exception:
            return False

    def _hub_requeue_link_task(self, task, row=None, front=False):
        """把链接任务重新送入内存队列（兼容重启后恢复的等待/暂挂任务，不会卡死在列表里）。

        front=True 用于“开始所选/继续”显式优先：暂挂恢复或排队项直接置顶。
        """
        task = task or {}
        tid = str(task.get("id") or "")
        if not tid:
            return False
        now = time.time()
        try:
            _resumed = self._resume_link_task(tid, front=bool(front))
        except TypeError:
            _resumed = self._resume_link_task(tid)
        if _resumed:
            return True
        act = getattr(self, "_link_active", None) or {}
        qitem = act if act.get("task_id") == tid else next(
            (it for it in (getattr(self, "_link_queue", []) or []) if it.get("task_id") == tid), {})
        if qitem:
            if act.get("task_id") == tid and getattr(self, "dl_running", False):
                # 已经是当前正在下载的任务：保持 downloading 状态，不能反写成 queued
                _kick_link_pump(self)
                return True
            if front and qitem is not act:
                try:
                    _qlist = getattr(self, "_link_queue", []) or []
                    _qlist[:] = [it for it in _qlist if it is not qitem]
                    _qlist.insert(0, qitem)
                    self._sync_persist_queue()
                except Exception:
                    pass
            _q_fields = dict(status="queued", detail=("已置顶，准备开始" if front else ""), updated=now,
                             run_id=qitem.get("run_id") or "")
            if qitem.get("ssrf_strict"):
                _q_fields["ssrf_strict"] = True
            self._task_upsert_safe(tid, **_q_fields)
            _kick_link_pump(self)
            return True
        u = self._hub_pick_url(row) or str(task.get("url") or "").strip()
        if not u.lower().startswith(("http://", "https://")):
            return False
        _mi = self._link_task_media_item(task)
        try:
            _dup_key = self._link_queue_key(u, _mi)
        except Exception:
            _dup_key = u
        if _mi:
            _dup = _dup_key in self._link_known_keys()
        else:
            _dup = u in self._link_known_urls()
        if _dup:
            # 同一链接/条目已存在：被暂挂则恢复；排队中则立刻推动；正在下载则无需重复入队
            _dkind, _ditem = self._link_find_duplicate(_dup_key)
            _dup_detail = "该链接已在下载队列中"
            if _dkind == "paused":
                _ptid = str((_ditem or {}).get("task_id") or "").strip()
                if not (_ptid and self._resume_link_task(_ptid)):
                    return False
                _dup_detail = "同一链接已在暂挂队列，已恢复下载"
            elif _dkind == "queued":
                _kick_link_pump(self)
                _dup_detail = "该链接已在下载队列中，已继续推动队列"
            elif _dkind == "active":
                _dup_detail = "该链接正在下载中"
            else:
                return False
            # 不删除用户点击的那一行（删除会让操作反馈挂空）；把它标为已合并的终态并保留提示。
            if _task_store is not None:
                try:
                    self._task_upsert_safe(
                        tid, status="cancelled", err="同一链接已在下载队列中，已合并重试",
                        why="已在队列中", detail=_dup_detail, finished=now, updated=now,
                        run_id=task.get("run_id") or "", bump_run=True)
                except Exception:
                    pass
            return True
        _strict = bool(task.get("ssrf_strict"))
        # 复用原 task_id 重新入队（终态任务由 _enqueue_link_jobs 走 restart 状态机），
        # 这样左侧列表行不会先消失再出现，操作反馈也能准确落在同一行上。
        job = {"url": u, "task_hint": dict(task)}
        if _mi:
            job["media_item"] = _mi
        if _strict:
            job["ssrf_strict"] = True
        added = self._enqueue_link_jobs([job], pump=True)
        return bool(added)

    def _hub_move_active_link_to_paused(self, act, tid, now=None):
        """链接下载停止后应用“暂停意图”：原活动项转入 _link_paused 并落 paused。"""
        now = time.time() if now is None else float(now)
        act = dict(act or {})
        tid = str(tid or act.get("task_id") or "").strip()
        act.pop("_pause_intent", None)
        act.pop("_cancel_intent", None)
        act["cancel"] = threading.Event()
        act["proc_holder"] = {}
        if not hasattr(self, "_link_paused") or self._link_paused is None:
            self._link_paused = {}
        if tid:
            self._link_paused[tid] = act
        try:
            self._task_upsert_safe(tid, status="paused",
                                   detail="已暂停，点继续后排队（支持断点则续传）",
                                   updated=now, run_id=act.get("run_id") or "")
        except Exception:
            pass
        try:
            self._sync_persist_queue(remove_key=self._link_queue_key(act))
        except Exception:
            pass
        try:
            self._hub_set_action_feedback("✔ 已暂挂", "pending",
                                          task={"id": tid, "url": act.get("url") or ""},
                                          url=act.get("url") or "", detail="已暂停，点继续后排队")
        except Exception:
            pass
        return act

    @staticmethod
    def _hub_task_is_live(task):
        task = task or {}
        kind = str(task.get("kind") or "").strip().lower()
        return bool(task.get("live")) or kind in ("live", "live_recording", "live-record")

    def _hub_worker_snapshot(self):
        """读取真实的浏览器保存 worker 存活状态与自动保存服务运行状态（不能只看代理在跑）。"""
        try:
            snap = core.snapshot(self.cfg) or {}
        except Exception:
            snap = {}
        alive = bool(snap.get("browser_worker") or snap.get("browser_worker_pids"))
        return alive, bool(snap.get("running"))

    def _hub_queue_paused(self):
        try:
            return bool(core.queue_paused())
        except Exception:
            return False

    def _hub_queue_paused_detail(self, default=""):
        if MainWindow._hub_queue_paused(self):
            return T("已加入等待队列；保存队列当前已暂停，点「继续保存队列」后开始",
                     "Queued; the save queue is paused and will start after clicking Resume queue")
        return default

    def _hub_worker_expected(self):
        """当前配置是否本来就该有 browser_worker 在跑（避免关掉网页保存后被健康检查反复拉起）。"""
        if bool(self.cfg.get("browser_capture", True)):
            return True
        if bool(self.cfg.get("bili_capture", True)):
            try:
                if core._is_bili_exe(self.cfg.get("bili_exe") or ""):
                    return True
            except Exception:
                return False
        return False

    def _queue_worker_action_after_recover(self, tid, action, label):
        """记录因 worker 失联而暂缓的任务操作，自动重启成功后自动补发（不要求用户再点一次）。"""
        items = getattr(self, "_hub_worker_actions_after_recover", None)
        if not isinstance(items, list):
            items = []
            self._hub_worker_actions_after_recover = items
        tid = str(tid or "").strip()
        if not tid or not action:
            return
        if any(it.get("tid") == tid and it.get("action") == action for it in items):
            return
        if len(items) < 100:
            items.append({"tid": tid, "action": str(action), "label": str(label or "操作")})

    def _hub_request_worker_recovery(self):
        """后台受控重启一次 browser_worker（带冷却、在途防重与代际校验，不会在用户停止后偷偷拉起）。"""
        if getattr(self, "_closing", False):
            return False
        if getattr(self, "_worker_recover_inflight", False):
            return False
        now = time.time()
        last = float(getattr(self, "_worker_recover_last", 0.0) or 0.0)
        if now - last < 15.0:
            return False
        self._worker_recover_last = now
        self._worker_recover_inflight = True
        epoch = int(getattr(self, "_capture_epoch", 0) or 0)
        try:
            cfg_copy = dict(self.cfg)
        except Exception:
            cfg_copy = self.cfg
        try:
            up = core.worker_upstream_now(int(cfg_copy.get("port", 8080)))
        except Exception:
            up = None

        def _auto_save_running():
            try:
                return bool(core.snapshot(cfg_copy).get("running"))
            except Exception:
                return False

        def _stale():
            if getattr(self, "_closing", False):
                return True
            return int(getattr(self, "_capture_epoch", 0) or 0) != epoch

        def _guard():
            if _stale():
                return False
            return _auto_save_running()

        def _run():
            ok, msg, aborted = False, "", False
            before_pids = set()
            try:
                snap_b = core.snapshot(cfg_copy) or {}
                before_pids = set(snap_b.get("browser_worker_pids") or [])
            except Exception:
                pass
            try:
                if _guard():
                    try:
                        ok, msg = core.ensure_browser_worker(cfg_copy, up, lambda _s: None, guard=_guard)
                    except TypeError:
                        # 兼容测试桩/旧实现对 3 参数签名的 monkeypatch
                        if _guard():
                            ok, msg = core.ensure_browser_worker(cfg_copy, up, lambda _s: None)
                    if ok:
                        still_running = _auto_save_running()
                        if _stale() or not still_running:
                            aborted = True
                            ok = False
                            msg = T("自动保存已停止，已取消后台恢复",
                                    "Auto-save stopped; background recovery cancelled")
                            # 如果此线程刚好越过边界拉起了新 worker，而自动保存当前确实未运行，
                            # 立刻清理本次新增 PID（不碰启动前已有 PID，也不在退出清理中抢跑）。
                            if not still_running:
                                try:
                                    snap_a = core.snapshot(cfg_copy) or {}
                                    new_pids = [p for p in (snap_a.get("browser_worker_pids") or [])
                                                if p not in before_pids]
                                    if new_pids and not core.shutdown_requested():
                                        core._kill_pids(new_pids, timeout=3.0)
                                except Exception:
                                    pass
                else:
                    aborted = True
            except Exception as e:
                msg = str(e)
            try:
                self.bridge.sig.emit("worker_recover_done", (bool(ok), str(msg or ""), epoch, bool(aborted)))
            except Exception:
                self._worker_recover_inflight = False

        try:
            threading.Thread(target=_run, daemon=True, name="worker-recover").start()
            return True
        except Exception:
            self._worker_recover_inflight = False
            return False

    def _observe_worker_health(self, snap):
        """运行期对账：自动保存服务在跑但 browser_worker 连续缺失时，受控重启一次。"""
        if getattr(self, "_closing", False):
            return
        snap = snap if isinstance(snap, dict) else {}
        alive = bool(snap.get("browser_worker") or snap.get("browser_worker_pids"))
        running = bool(snap.get("running"))
        if not running or alive or not self._hub_worker_expected():
            self._worker_missing_since = 0.0
            self._worker_recover_notice = False
            return
        if getattr(self, "_worker_recover_notice", False):
            # 本轮失联已自动恢复失败并提示过：不再周期性无限拉起，等 worker 恢复或用户重启自动保存
            return
        if getattr(self, "_worker_recover_inflight", False):
            return
        now = time.time()
        if not float(getattr(self, "_worker_missing_since", 0.0) or 0.0):
            self._worker_missing_since = now
            return
        if now - float(self._worker_missing_since or 0.0) < 2.0:
            return
        if self._hub_request_worker_recovery():
            self._hub_set_action_banner(
                T("后台保存进程未运行，正在自动重启…", "Background save worker is not running; restarting automatically…"),
                "pending")

    def _reconcile_worker_tasks_after_stop(self):
        """用户手动停止自动保存成功后的对账：把已失去 worker 的非终态任务标为可重试失败。

        只在自动保存服务与 worker 都确实停止时执行；链接队列、已暂挂任务和终态任务保持不变。
        """
        try:
            alive, running = self._hub_worker_snapshot()
        except Exception:
            alive, running = True, True
        if alive or running:
            return 0
        if _task_store is None or not self._task_store_enabled():
            return 0
        now = time.time()
        fixed = 0
        try:
            tasks = _task_store.load_tasks(limit=0)
        except Exception:
            return 0
        msg = T("自动保存已停止，任务已中断，可重新重试",
                "Auto-save stopped; task interrupted—retry to continue")
        for t in tasks or []:
            tid = str((t or {}).get("id") or "")
            st = str((t or {}).get("status") or "").strip().lower()
            if not tid or st not in ("waiting", "queued", "downloading", "recording"):
                continue
            if MainWindow._task_queue_backend(self, t) != "worker":
                continue
            ok = self._task_upsert_safe(
                tid, status="failed", err=msg[:600], why=T("自动保存已停止", "Auto-save stopped"),
                detail=msg, finished=now, updated=now, run_id=t.get("run_id") or "")
            if ok:
                fixed += 1
        return fixed

    def _fail_orphan_worker_tasks(self, reason):
        """自动恢复也失败时，把没有进程可执行的自动保存任务纠正为可重试的失败态。

        包含 queued/waiting 以及已失去执行线程的 downloading/recording；已暂挂、链接队列
        和终态任务不动。
        """
        if _task_store is None or not self._task_store_enabled():
            return 0
        now = time.time()
        fixed = 0
        try:
            tasks = _task_store.load_tasks(limit=0)
        except Exception:
            return 0
        for t in tasks or []:
            tid = str((t or {}).get("id") or "")
            st = str((t or {}).get("status") or "").strip().lower()
            if not tid or st not in ("waiting", "queued", "downloading", "recording"):
                continue
            if MainWindow._task_queue_backend(self, t) != "worker":
                continue
            msg = ("后台保存进程未运行，任务已中止，可重新开始/重试（%s）" % str(reason or "").strip()).strip()
            ok = self._task_upsert_safe(tid, status="failed", err=msg[:600], why="后台保存进程未运行",
                                        detail="后台保存进程未运行，任务已中止，可重新开始/重试",
                                        finished=now, updated=now, run_id=t.get("run_id") or "")
            if ok:
                fixed += 1
        return fixed

    def _replay_worker_actions_after_recover(self):
        """补发因 worker 失联而暂缓的用户操作；返回处理条数。仅在确认 worker 已可用后调用。"""
        pending = list(getattr(self, "_hub_worker_actions_after_recover", []) or [])
        self._hub_worker_actions_after_recover = []
        done = 0
        for item in pending:
            tid = str((item or {}).get("tid") or "").strip()
            if not tid:
                continue
            try:
                task = (_task_store.get_task(tid) if _task_store is not None else None) or {"id": tid}
            except Exception:
                task = {"id": tid}
            _state, _detail = self._hub_send_worker_action(
                task, None, (item or {}).get("action"), (item or {}).get("label"),
                allow_recover=False, assume_alive=True)
            if _state == "failed":
                self._hub_mark_task_action_result(task, None, False, str((item or {}).get("label") or "操作"),
                                                  _detail)
            done += 1
        return done

    def _on_worker_recover_done(self, data):
        try:
            ok = bool(data[0])
            msg = str(data[1] if len(data) > 1 else "")
            epoch = data[2] if len(data) > 2 else None
            aborted = bool(data[3]) if len(data) > 3 else False
        except Exception:
            ok, msg, epoch, aborted = False, "", None, False
        self._worker_recover_inflight = False
        if getattr(self, "_closing", False):
            return
        cur_epoch = int(getattr(self, "_capture_epoch", 0) or 0)
        if epoch is not None and int(epoch) != cur_epoch:
            # 恢复期间用户停止/切换设置/重新开启：旧恢复结果必须作废，绝不能用旧成功去补发操作
            try:
                alive, running = self._hub_worker_snapshot()
            except Exception:
                alive, running = False, False
            if running and alive:
                _rp = getattr(self, "_replay_worker_actions_after_recover", None)
                if callable(_rp):
                    _rp()
                else:
                    MainWindow._replay_worker_actions_after_recover(self)
                self._worker_missing_since = 0.0
                self._worker_recover_notice = False
            elif running and self._hub_worker_expected():
                # 忙碌操作/新启动仍在进行，交给后续健康检查或忙碌结束后补发，不误报失败
                self._worker_recover_last = 0.0
                self._worker_missing_since = 0.0
            else:
                self._hub_worker_actions_after_recover = []
                self._worker_recover_last = 0.0
                self._worker_missing_since = 0.0
                self._worker_recover_notice = False
            try:
                self.refresh_downloads(force=True)
            except Exception:
                pass
            return
        if aborted:
            try:
                _alive, running = self._hub_worker_snapshot()
            except Exception:
                running = False
            self._worker_recover_last = 0.0
            if running:
                # 自动保存仍在运行：重置后由健康检查重新受控恢复
                self._worker_missing_since = 0.0
            else:
                self._hub_worker_actions_after_recover = []
                self._worker_missing_since = 0.0
                self._worker_recover_notice = False
            return
        if ok:
            try:
                _alive, running = self._hub_worker_snapshot()
            except Exception:
                running = True
            if not running:
                # 自动保存已被用户停止：不显示“已重启”，也不补发任何操作
                self._hub_worker_actions_after_recover = []
                self._worker_missing_since = 0.0
                self._worker_recover_notice = False
                return
            self._worker_missing_since = 0.0
            self._worker_recover_notice = False
            self._hub_set_action_banner(T("✔ 后台保存进程已自动重启", "✔ Background save worker restarted"), "success")
            self.set_msg(T("后台保存进程已自动重启。", "Background save worker restarted automatically."), ok=True)
            _rp = getattr(self, "_replay_worker_actions_after_recover", None)
            if callable(_rp):
                _rp()
            else:
                MainWindow._replay_worker_actions_after_recover(self)
            try:
                self.refresh_downloads(force=True)
            except Exception:
                pass
        else:
            try:
                _alive, running = self._hub_worker_snapshot()
            except Exception:
                running = True
            if not running:
                # 用户已停止自动保存：不要再标孤儿失败（由停止成功后的专门对账处理）
                self._hub_worker_actions_after_recover = []
                self._worker_missing_since = 0.0
                return
            self._worker_missing_since = 0.0
            self._worker_recover_notice = True
            detail = T("后台保存进程自动重启失败，请重启自动保存后再试",
                       "Failed to restart the background save worker; restart auto-save and try again")
            if msg:
                detail = "%s：%s" % (detail, msg[:200])
            self._hub_set_action_banner("✖ " + detail, "failed")
            self.set_msg(detail, ok=False)
            self._hub_worker_actions_after_recover = []
            self._fail_orphan_worker_tasks("自动重启失败")
            try:
                self.refresh_downloads(force=True)
            except Exception:
                pass

    def _hub_send_worker_action(self, task, row, action, label, allow_recover=True, assume_alive=False):
        """向 browser_worker 发送任务控制命令；返回 (state, detail)，state=sent/recovering/failed。

        非直播自动保存任务必须继续由 worker 执行：保留原 save_dir、浏览器 headers、
        cached_m3u8、清晰度/编码/命名模板与高清升级逻辑，不能改走链接队列。
        """
        task = task if isinstance(task, dict) else {}
        tid = str(task.get("id") or "").strip()
        if not tid or _task_store is None:
            return "failed", "缺少任务 ID 或任务库不可用"
        if action == "resume_task" and core.queue_paused():
            return "failed", "保存队列已暂停，请先点击「继续保存队列」后再继续暂挂任务"
        if MainWindow._task_queue_backend(self, task) == "link":
            return "failed", "该任务属于链接队列，请使用链接队列操作"
        pend = getattr(self, "_hub_worker_pending", None)
        if not isinstance(pend, dict):
            pend = {}
            self._hub_worker_pending = pend
        now = time.time()
        ent = pend.get(tid)
        if isinstance(ent, dict) and ent.get("action") == action and float(ent.get("until") or 0) > now:
            return "sent", "已发送请求，正在等待后台确认"
        if assume_alive:
            alive, running = True, True
        else:
            alive, running = self._hub_worker_snapshot()
        if not alive:
            if running and allow_recover and self._hub_worker_expected():
                if getattr(self, "_worker_recover_inflight", False):
                    self._queue_worker_action_after_recover(tid, action, label)
                    self._hub_set_action_feedback(
                        "…正在重启后台保存进程", "pending", task=task, row=row,
                        detail="后台保存进程未运行，重启完成后自动继续%s" % label, ttl=12.0)
                    return "recovering", "后台保存进程正在自动重启，稍后自动继续"
                if getattr(self, "_worker_recover_notice", False):
                    return "failed", "后台保存进程自动重启失败，请重启自动保存后再试"
                if self._hub_request_worker_recovery():
                    self._queue_worker_action_after_recover(tid, action, label)
                    self._hub_set_action_feedback(
                        "…正在重启后台保存进程", "pending", task=task, row=row,
                        detail="后台保存进程未运行，重启完成后自动继续%s" % label, ttl=12.0)
                    return "recovering", "后台保存进程未运行，正在自动重启，稍后自动继续"
                return "failed", "后台保存进程未运行，请稍后重试或重启自动保存"
            if self._hub_task_is_live(task):
                return "failed", "直播任务需要先开启自动保存"
            _web_on = bool(self.cfg.get("browser_capture", True))
            _bili_on = bool(self.cfg.get("bili_capture", True))
            if not _web_on and not _bili_on:
                return "failed", "网页视频和B站客户端自动保存均已关闭，请先开启对应开关后再试"
            if not _web_on:
                return "failed", "网页视频自动保存已关闭，请先开启网页视频自动保存开关后再试"
            _blob = " ".join(str(task.get(k) or "") for k in ("source", "site", "kind", "url")).lower()
            if not _bili_on and ("bili" in _blob or "哔哩" in _blob):
                return "failed", "B站客户端自动保存已关闭，请先开启B站客户端自动保存开关后再试"
            return "failed", "自动保存未开启，请先在首页开启自动保存"
        try:
            cmd = _task_store.send_command(action, tid)
        except Exception:
            cmd = None
        if cmd is None:
            return "failed", "命令发送失败"
        self._hub_watch_worker_command(tid, row, label, action=action)
        return "sent", "已发送请求，等待后台确认"

    def _hub_watch_worker_command(self, tid, row, action_label, action="", timeout=6.0):
        """等待后台 worker 的真实状态变化再报成功/失败；超时给出明确失败原因，不假报成功。"""
        timeout = max(1.0, float(timeout or 6.0))
        try:
            _init = _task_store.get_task(tid) if _task_store is not None else None
        except Exception:
            _init = None
        _init = _init if isinstance(_init, dict) else {}
        _init_sig = (_hub.normalize_status(_init.get("status")),
                     str(_init.get("detail") or ""), str(_init.get("err") or ""))
        self._hub_set_action_feedback("…%s中" % action_label, "pending", task={"id": tid}, row=row,
                                      detail="已发送给后台自动保存任务，等待响应", ttl=timeout + 0.5)
        self.refresh_downloads(force=True)
        pend = getattr(self, "_hub_worker_pending", None)
        if not isinstance(pend, dict):
            pend = {}
            self._hub_worker_pending = pend
        token = object()
        deadline = time.time() + timeout
        pend[str(tid)] = {"action": action, "label": action_label, "until": deadline + 0.5, "token": token}

        def _is_current():
            cur = pend.get(str(tid))
            return isinstance(cur, dict) and cur.get("token") is token

        def _finish():
            cur = pend.get(str(tid))
            if isinstance(cur, dict) and cur.get("token") is token:
                pend.pop(str(tid), None)

        def _poll():
            try:
                if not _is_current():
                    return
                if getattr(self, "_closing", False):
                    _finish()
                    return
                raw_t = _task_store.get_task(tid) if _task_store is not None else None
                if not isinstance(raw_t, dict):
                    _finish()
                    self._hub_set_action_banner(
                        "✖ 任务记录已被移除，无法%s" % action_label, "failed")
                    self.refresh_downloads(force=True)
                    return
                t = raw_t
                st = _hub.normalize_status(t.get("status"))
                if st in ("queued", "downloading", "recording", "saved") or (
                        st == "waiting" and action == "resume_task"):
                    _finish()
                    detail = "后台自动保存任务已开始处理"
                    if st == "waiting":
                        detail = "已继续，等待开始（手动模式需点「开始」）"
                    elif st == "queued" and MainWindow._hub_queue_paused(self):
                        detail = "已加入等待队列；保存队列当前已暂停，点「继续保存队列」后开始"
                    elif st == "queued":
                        _qdetail = str(t.get("detail") or "").strip()
                        detail = _qdetail if "置顶" in _qdetail else "已重新加入队列，正在开始下载"
                    elif st == "saved":
                        detail = "任务已完成保存"
                    self._hub_set_action_feedback("✔ 已%s" % action_label, "success", task=t, row=row, detail=detail)
                    self.set_msg(TF("已{action}。", "Started: {action}.", action=action_label), ok=True)
                    self.refresh_downloads(force=True)
                    return
                dtxt = str(t.get("detail") or "")
                etxt = str(t.get("err") or "")
                cur_sig = (st, dtxt, etxt)
                changed = cur_sig != _init_sig
                msg_txt = dtxt or etxt
                if changed and any(tok in (dtxt + " " + etxt) for tok in
                                  ("原任务定义已丢失", "无法自动重试", "无法开始", "无法继续")):
                    _finish()
                    fail_reason = msg_txt
                    if "原任务定义已丢失" in msg_txt and MainWindow._hub_pick_url(t):
                        fail_reason = msg_txt + T(
                            "；来源链接已保留，再点一次「重试」将改用链接下载",
                            "; source link kept—click Retry again to download via link queue")
                    self._hub_mark_task_action_result(t, row, False, action_label, fail_reason)
                    self.refresh_downloads(force=True)
                    return
                if changed and st in ("failed", "cancelled", "skipped"):
                    _finish()
                    self._hub_mark_task_action_result(t, row, False, action_label,
                                                      msg_txt or ("任务当前状态为「%s」" % self._hub_status_text(st)))
                    self.refresh_downloads(force=True)
                    return
                if time.time() < deadline:
                    QTimer.singleShot(250, _poll)
                    return
                _finish()
                reason = "后台保存进程未响应，请重启自动保存后再试"
                if msg_txt and ("原任务定义已丢失" in msg_txt
                                or (changed and ("失败" in msg_txt or "未响应" in msg_txt))):
                    reason = msg_txt
                self._hub_mark_task_action_result(t, row, False, action_label, reason)
                self.refresh_downloads(force=True)
            except Exception:
                _finish()

        QTimer.singleShot(250, _poll)

    def _hub_watch_worker_cancel(self, tid, row, timeout=15.0):
        """活动 worker 任务取消：等待 worker 用旧 run_id 停止线程并落 cancelled。"""
        timeout = max(1.0, float(timeout or 15.0))
        self._hub_set_action_feedback("…取消中", "pending", task={"id": tid}, row=row,
                                      detail="正在取消，任务结束后变为已取消", ttl=timeout + 0.5)
        self.refresh_downloads(force=True)
        pend = getattr(self, "_hub_worker_pending", None)
        if not isinstance(pend, dict):
            pend = {}
            self._hub_worker_pending = pend
        token = object()
        deadline = time.time() + timeout
        pend[str(tid)] = {"action": "cancel", "label": "取消", "until": deadline + 0.5, "token": token}

        def _is_current():
            cur = pend.get(str(tid))
            return isinstance(cur, dict) and cur.get("token") is token

        def _finish():
            cur = pend.get(str(tid))
            if isinstance(cur, dict) and cur.get("token") is token:
                pend.pop(str(tid), None)

        def _poll():
            try:
                if not _is_current():
                    return
                if getattr(self, "_closing", False):
                    _finish()
                    return
                t = _task_store.get_task(tid) if _task_store is not None else None
                if not isinstance(t, dict):
                    _finish()
                    self._hub_set_action_banner(
                        "✖ 任务记录已被移除，无法确认取消结果", "failed")
                    self.refresh_downloads(force=True)
                    return
                st = _hub.normalize_status(t.get("status"))
                if st == "cancelled":
                    _finish()
                    self._hub_set_action_feedback("✔ 已取消", "cancelled", task=t, row=row, detail="后台任务已取消")
                    self.set_msg(T("已取消任务。", "Task cancelled."), ok=True)
                    self.refresh_downloads(force=True)
                    return
                if st in ("saved", "failed", "skipped"):
                    _finish()
                    if st == "saved":
                        self._hub_set_action_feedback(
                            "✔ 任务已完成", "success", task=t, row=row,
                            detail="取消生效前任务已经保存完成")
                    elif st == "failed":
                        self._hub_set_action_feedback(
                            "✖ 任务已失败", "failed", task=t, row=row,
                            detail="取消生效前任务已失败，可重新重试")
                    else:
                        self._hub_set_action_feedback(
                            "✔ 任务已跳过", "pending", task=t, row=row,
                            detail="取消生效前任务已跳过")
                    self.refresh_downloads(force=True)
                    return
                if time.time() < deadline:
                    QTimer.singleShot(250, _poll)
                    return
                _finish()
                _dtxt_to = str(t.get("detail") or "")
                if "正在取消" in _dtxt_to:
                    # 后台已确认收到取消、正在等子进程退出：不能假报取消成功，也不误报失败
                    self._hub_set_action_feedback("…取消中", "pending", task=t, row=row,
                                                  detail="后台正在停止下载进程，请稍候", ttl=12.0)
                    self.set_msg(T("已发送取消请求，后台仍在停止下载，请稍候…",
                                   "Cancel requested; the background worker is still stopping the download…"), ok=True)
                else:
                    self._hub_mark_task_action_result(t, row, False, "取消",
                                                      "后台保存进程未响应，请重启自动保存后再试")
                self.refresh_downloads(force=True)
            except Exception:
                _finish()

        QTimer.singleShot(250, _poll)

    def _hub_watch_worker_pause(self, tid, row, timeout=10.0):
        """等待后台 worker 真正把任务落成 paused 再报成功；进程未响应/任务先结束都明确反馈。"""
        timeout = max(1.0, float(timeout or 6.0))
        self._hub_set_action_feedback("…暂挂中", "pending", task={"id": tid}, row=row,
                                      detail="正在通知后台自动保存任务暂挂", ttl=timeout + 0.5)
        self.refresh_downloads(force=True)
        pend = getattr(self, "_hub_worker_pending", None)
        if not isinstance(pend, dict):
            pend = {}
            self._hub_worker_pending = pend
        token = object()
        deadline = time.time() + timeout
        pend[str(tid)] = {"action": "pause_task", "label": "暂挂", "until": deadline + 0.5, "token": token}

        def _is_current():
            cur = pend.get(str(tid))
            return isinstance(cur, dict) and cur.get("token") is token

        def _finish():
            cur = pend.get(str(tid))
            if isinstance(cur, dict) and cur.get("token") is token:
                pend.pop(str(tid), None)

        def _poll():
            try:
                if not _is_current():
                    return
                if getattr(self, "_closing", False):
                    _finish()
                    return
                t = _task_store.get_task(tid) if _task_store is not None else None
                if not isinstance(t, dict):
                    _finish()
                    self._hub_set_action_banner("✖ 任务记录已被移除，无法确认暂挂结果", "failed")
                    self.refresh_downloads(force=True)
                    return
                st = _hub.normalize_status(t.get("status"))
                if st == "paused":
                    _finish()
                    self._hub_set_action_feedback("✔ 已暂挂", "pending", task=t, row=row,
                                                  detail="已暂挂，点继续后排队")
                    self.set_msg(T("已暂挂任务。", "Task paused."), ok=True)
                    self.refresh_downloads(force=True)
                    return
                if st == "saved":
                    _finish()
                    self._hub_set_action_feedback("✔ 任务已完成", "success", task=t, row=row,
                                                  detail="暂挂生效前任务已经保存完成")
                    self.refresh_downloads(force=True)
                    return
                if st in ("failed", "skipped", "cancelled"):
                    _finish()
                    self._hub_set_action_feedback(
                        "✖ 任务已结束", "failed", task=t, row=row,
                        detail="暂挂生效前任务已结束（状态：%s）" % self._hub_status_text(st))
                    self.refresh_downloads(force=True)
                    return
                if time.time() < deadline:
                    QTimer.singleShot(250, _poll)
                    return
                _finish()
                self._hub_mark_task_action_result(t, row, False, "暂挂",
                                                  "后台保存进程未响应，请重启自动保存后再试")
                self.refresh_downloads(force=True)
            except Exception:
                _finish()

        QTimer.singleShot(250, _poll)

    def _hub_mark_task_action_result(self, task, row, ok, action_label, detail=""):
        task = task if isinstance(task, dict) else {}
        tid = str(task.get("id") or (row or {}).get("task_id") or "").strip()
        if ok:
            txt = "✔ 已%s" % action_label
            self._hub_set_action_feedback(txt, "success", task=task, row=row,
                                          detail=detail or ("已%s，正在开始下载" % action_label))
        else:
            txt = "✖ %s失败" % action_label
            reason = str(detail or "无法开始任务").strip()
            if tid:
                self._task_upsert_safe(tid, detail=("%s失败：%s" % (action_label, reason))[:1000],
                                       updated=time.time())
            self._hub_set_action_feedback(txt, "failed", task=task, row=row, detail=reason)
        return txt

    def _hub_selected_task_row_map(self):
        out = {}
        try:
            action_rows = self._hub_action_targets() if hasattr(self, "_hub_action_targets") else self._hub_selected_rows()
            for r in action_rows:
                for x in (r.get("task_ids") or []):
                    xs = str(x or "").strip()
                    if xs and xs not in out:
                        out[xs] = r
                tid = str(r.get("task_id") or "").strip()
                if tid and tid not in out:
                    out[tid] = r
        except Exception:
            pass
        return out

    def start_selected_tasks(self):
        sel = self._selected_task_objs()
        if not sel:
            return
        rows_map = self._hub_selected_task_row_map()
        started = failed = pending_cmd = recovering = skipped = linked_dup = 0
        _fb_fn = getattr(self, "_hub_link_fallback_from_task", None)
        _merged_fn = getattr(self, "_hub_merged_link_detail", None)
        for t in sel:
            tid = str(t.get("id") or "")
            st = str(t.get("status") or "").strip().lower()
            if st not in ("waiting", "queued", "paused", "failed", "cancelled", "skipped"):
                skipped += 1
                continue
            r = rows_map.get(tid)
            if MainWindow._task_queue_backend(self, t) == "link":
                _front = st in ("queued", "paused")
                try:
                    ok = bool(self._hub_requeue_link_task(t, row=r, front=_front))
                except TypeError:
                    ok = bool(self._hub_requeue_link_task(t, row=r))
                if ok:
                    if st == "queued":
                        detail = "已置顶，等待当前任务完成后开始"
                    elif st == "paused":
                        detail = "已继续并置顶，等待开始"
                    else:
                        detail = "已开始下载"
                    if MainWindow._hub_queue_paused(self):
                        detail = MainWindow._hub_queue_paused_detail(self,"已重新加入下载队列")
                    detail, _merged = (_merged_fn(t, detail) if callable(_merged_fn)
                                       else (detail, False))
                    self._hub_set_action_feedback("✔ 已开始", "pending" if _merged else "success",
                                                  task=t, row=r, detail=detail)
                    if _merged:
                        linked_dup += 1
                    else:
                        started += 1
                else:
                    self._hub_mark_task_action_result(t, r, False, "开始", "无法重新送入下载队列")
                    failed += 1
            else:
                _fb_ok, _fb_detail, _fb_dup = (_fb_fn(t, r) if callable(_fb_fn)
                                               else (False, "", False))
                if _fb_ok:
                    self._hub_set_action_feedback(
                        "✔ 已在队列" if _fb_dup else "✔ 已开始",
                        "pending" if _fb_dup else "success", task=t, row=r, detail=_fb_detail)
                    if _fb_dup:
                        linked_dup += 1
                    else:
                        started += 1
                    continue
                if st == "paused":
                    action, _label = "resume_task", "继续"
                elif st in ("waiting", "queued"):
                    action, _label = "start", "开始"
                else:
                    action, _label = "retry", "开始"
                state, detail = self._hub_send_worker_action(t, r, action, _label)
                if state == "sent":
                    pending_cmd += 1
                elif state == "recovering":
                    recovering += 1
                else:
                    self._hub_mark_task_action_result(t, r, False, "开始", detail)
                    failed += 1
        self.refresh_downloads(force=True)
        skip_note = TF(" 已跳过 {m} 条当前状态不支持开始/重试的记录。",
                       " Skipped {m} item(s) that cannot be started now.", m=skipped) if skipped else ""
        if started:
            if MainWindow._hub_queue_paused(self):
                _base = TF("已将 {n} 个任务加入等待队列；保存队列当前已暂停，点「继续保存队列」后开始。",
                           "Queued {n} task(s); the save queue is paused—click Resume queue to start.", n=started)
            else:
                _base = TF("已开始 {n} 个任务，正在下载。", "Started {n} task(s); downloading now.", n=started)
            if linked_dup:
                _base += TF(" 另有 {d} 个链接已在队列中。", " {d} more link(s) were already queued.", d=linked_dup)
            self.set_msg(_base + skip_note, ok=True)
        elif linked_dup:
            _msg = T("该链接已在下载队列中，已继续处理。", "This link is already queued; continuing.")
            if MainWindow._hub_queue_paused(self):
                _msg = MainWindow._hub_queue_paused_detail(self, _msg)
            self.set_msg(_msg + skip_note, ok=True)
        elif recovering:
            self.set_msg(T("后台保存进程未运行，正在自动重启，重启完成后会自动继续开始任务。",
                           "Background save worker is not running; restarting automatically and start will continue.") + skip_note, ok=True)
        elif pending_cmd:
            self.set_msg(T("已发送开始请求，等待后台自动保存确认。", "Start request sent; waiting for auto-save confirmation.") + skip_note, ok=True)
        elif failed:
            self.set_msg(TF("有 {n} 个任务开始失败，请查看左侧状态列的红色提示。",
                            "{n} task(s) failed to start; check the red status in the list.", n=failed) + skip_note, ok=False)
        elif skipped:
            self.set_msg(T("所选任务当前状态不支持开始或重试。", "The selected task(s) cannot be started now."), ok=False)

    def pause_selected_tasks(self):
        sel = self._selected_task_objs()
        if not sel:
            return
        rows_map = self._hub_selected_task_row_map()
        now = time.time()
        paused = failed = pending_pause = skipped = 0
        for t in sel:
            tid = str(t.get("id") or "")
            st = str(t.get("status") or "").strip().lower()
            if st not in ("queued", "waiting", "downloading", "recording"):
                skipped += 1
                continue
            r = rows_map.get(tid)
            if MainWindow._task_queue_backend(self, t) == "link":
                ok = bool(self._pause_link_task(tid))
                if not ok and st in ("queued", "waiting"):
                    ok = bool(self._task_upsert_safe(tid, status="paused", detail="已暂挂，点继续后排队", updated=now))
                if ok:
                    if st in ("downloading", "recording"):
                        # 活动链接需等 dl_done 真正停下转入暂挂，再显示“已暂挂”
                        self._hub_watch_worker_pause(tid, r)
                        pending_pause += 1
                    else:
                        self._hub_set_action_feedback("✔ 已暂挂", "pending", task=t, row=r, detail="已暂挂，点继续后排队")
                        paused += 1
                else:
                    self._hub_set_action_feedback("✖ 暂挂失败", "failed", task=t, row=r, detail="状态写入失败，无法暂挂")
                    failed += 1
            else:
                # worker 存活：发命令并等它真正落 paused 再报成功；不在本地先伪造暂停状态。
                # worker 不在：本地落 paused 是真实状态，但必须明确告知“启动后生效”。
                alive, _running = self._hub_worker_snapshot()
                if alive and _task_store is not None:
                    try:
                        cmd = _task_store.send_command("pause_task", tid)
                    except Exception:
                        cmd = None
                    if cmd is None:
                        self._hub_set_action_feedback("✖ 暂挂失败", "failed", task=t, row=r,
                                                      detail="命令发送失败，无法暂挂")
                        failed += 1
                        continue
                    self._hub_watch_worker_pause(tid, r)
                    pending_pause += 1
                else:
                    ok = bool(self._task_upsert_safe(tid, status="paused", detail="已暂挂，点继续后排队", updated=now))
                    if ok:
                        self._hub_set_action_feedback("✔ 已暂挂", "pending", task=t, row=r,
                                                      detail="后台未运行，已本地暂挂（启动后生效）")
                        paused += 1
                    else:
                        self._hub_set_action_feedback("✖ 暂挂失败", "failed", task=t, row=r,
                                                      detail="状态写入失败，无法暂挂")
                        failed += 1
        # 多选暂挂全部处理完后再推动剩余队列，避免把“也选了暂挂”的下一条提前启动
        _kick_link_pump(self)
        self.refresh_downloads(force=True)
        skip_note = TF(" 已跳过 {m} 个当前不可暂挂的任务。",
                       " Skipped {m} task(s) that cannot be paused.", m=skipped) if skipped else ""
        if paused and pending_pause:
            self.set_msg(TF("已暂挂 {n} 个任务，另有 {m} 个正在暂挂。",
                            "Paused {n} task(s); {m} more pausing.", n=paused, m=pending_pause) + skip_note, ok=True)
        elif paused:
            self.set_msg(TF("已暂挂 {n} 个任务。", "Paused {n} task(s).", n=paused) + skip_note, ok=True)
        elif pending_pause:
            self.set_msg(TF("已发送暂挂请求，正在暂挂 {n} 个任务…",
                            "Pause requested; pausing {n} task(s)…", n=pending_pause) + skip_note, ok=True)
        elif failed:
            self.set_msg(T("暂挂失败，请查看左侧状态列的红色提示。",
                           "Pause failed; check the red status in the list.") + skip_note, ok=False)
        else:
            self.set_msg(T("请先选择等待中或排队中的任务。",
                           "Select a queued or waiting task first."), ok=False)

    def resume_selected_tasks(self):
        sel = self._selected_task_objs()
        if not sel:
            return
        if core.queue_paused():
            # 全局暂停时不能把暂挂任务恢复成下载：UI 曾提示“等待队列”却会被 worker 直接续跑。
            self.set_msg(T("⏸ 保存队列已暂停：请先点击「继续保存队列」，再继续暂挂的任务。",
                           "⏸ Save queue is paused: click \"Resume queue\" first, then resume paused tasks."), ok=False)
            return
        rows_map = self._hub_selected_task_row_map()
        resumed = failed = pending_cmd = recovering = skipped = linked_dup = 0
        _fb_fn = getattr(self, "_hub_link_fallback_from_task", None)
        _merged_fn = getattr(self, "_hub_merged_link_detail", None)
        for t in sel:
            tid = str(t.get("id") or "")
            if str(t.get("status") or "").strip().lower() != "paused":
                skipped += 1
                continue
            r = rows_map.get(tid)
            if MainWindow._task_queue_backend(self, t) == "link":
                ok = bool(self._hub_requeue_link_task(t, row=r))
                if ok:
                    detail = "已继续并开始下载"
                    if MainWindow._hub_queue_paused(self):
                        detail = MainWindow._hub_queue_paused_detail(self,"已恢复链接下载队列")
                    detail, _merged = (_merged_fn(t, detail) if callable(_merged_fn)
                                       else (detail, False))
                    self._hub_set_action_feedback("✔ 已继续", "pending" if _merged else "success",
                                                  task=t, row=r, detail=detail)
                    if _merged:
                        linked_dup += 1
                    else:
                        resumed += 1
                else:
                    self._hub_mark_task_action_result(t, r, False, "继续", "无法恢复链接下载")
                    failed += 1
            else:
                _fb_ok, _fb_detail, _fb_dup = (_fb_fn(t, r) if callable(_fb_fn)
                                               else (False, "", False))
                if _fb_ok:
                    self._hub_set_action_feedback(
                        "✔ 已在队列" if _fb_dup else "✔ 已继续",
                        "pending" if _fb_dup else "success", task=t, row=r, detail=_fb_detail)
                    if _fb_dup:
                        linked_dup += 1
                    else:
                        resumed += 1
                    continue
                state, detail = self._hub_send_worker_action(t, r, "resume_task", "继续")
                if state == "sent":
                    pending_cmd += 1
                elif state == "recovering":
                    recovering += 1
                else:
                    self._hub_mark_task_action_result(t, r, False, "继续", detail)
                    failed += 1
        self.refresh_downloads(force=True)
        skip_note = TF(" 已跳过 {m} 条非暂挂状态的记录。",
                       " Skipped {m} item(s) that are not paused.", m=skipped) if skipped else ""
        if resumed:
            if MainWindow._hub_queue_paused(self):
                _base = TF("已将 {n} 个任务继续到等待队列；保存队列当前已暂停，点「继续保存队列」后开始。",
                           "Resumed {n} task(s) into the queue; the save queue is paused—click Resume queue to start.", n=resumed)
            else:
                _base = TF("已继续 {n} 个任务，正在下载。", "Resumed {n} task(s); downloading now.", n=resumed)
            if linked_dup:
                _base += TF(" 另有 {d} 个链接已在队列中。", " {d} more link(s) were already queued.", d=linked_dup)
            self.set_msg(_base + skip_note, ok=True)
        elif linked_dup:
            _msg = T("该链接已在下载队列中，已继续处理。", "This link is already queued; continuing.")
            if MainWindow._hub_queue_paused(self):
                _msg = MainWindow._hub_queue_paused_detail(self, _msg)
            self.set_msg(_msg + skip_note, ok=True)
        elif recovering:
            self.set_msg(T("后台保存进程未运行，正在自动重启，重启完成后会自动继续任务。",
                           "Background save worker is not running; restarting automatically and resume will continue.") + skip_note, ok=True)
        elif pending_cmd:
            self.set_msg(T("已发送继续请求，等待后台自动保存确认。", "Resume request sent; waiting for auto-save confirmation.") + skip_note, ok=True)
        elif failed:
            self.set_msg(TF("有 {n} 个任务恢复失败，请查看左侧状态列的红色提示。",
                            "{n} task(s) failed to resume; check the red status in the list.", n=failed) + skip_note, ok=False)
        elif skipped:
            self.set_msg(T("所选任务中没有已暂挂的任务，无法继续。", "None of the selected task(s) are paused."), ok=False)

    def cancel_selected_tasks(self):
        sel = self._selected_task_objs()
        if not sel:
            return
        rows_map = self._hub_selected_task_row_map()
        now = time.time()
        cancelled = failed = pending_cancel = skipped = 0
        for t in sel:
            tid = str(t.get("id") or "")
            st = str(t.get("status") or "").strip().lower()
            st_norm = _hub.normalize_status(st)
            if st_norm in ("saved", "failed", "skipped", "cancelled"):
                skipped += 1
                continue
            r = rows_map.get(tid)
            if MainWindow._task_queue_backend(self, t) == "link":
                ok = bool(self._cancel_link_task(tid))
                if not ok:
                    ok = bool(self._task_upsert_safe(tid, status="cancelled", err="已取消下载", why="已取消下载",
                                                     finished=now, updated=now, bump_run=True))
                if ok:
                    if st_norm in ("downloading", "recording"):
                        self._hub_set_action_feedback("…取消中", "pending", task=t, row=r,
                                                      detail="正在取消，任务结束后变为已取消")
                        self._hub_watch_worker_cancel(tid, r)
                        pending_cancel += 1
                    else:
                        self._hub_set_action_feedback("✔ 已取消", "cancelled", task=t, row=r,
                                                      detail="已取消下载")
                        cancelled += 1
                else:
                    self._hub_set_action_feedback("✖ 取消失败", "failed", task=t, row=r, detail="状态写入失败，无法取消")
                    failed += 1
            else:
                alive, _running = self._hub_worker_snapshot()
                if alive and _task_store is not None:
                    # 后台在线：所有非终态任务都只发 cancel 命令，由 worker 在真实出口落 cancelled：
                    # 排队/等待/暂挂无活动线程时 worker 会立刻落 cancelled；活动线程则先取消进程，
                    # 线程真正退出后由 browser-cancelled 事件落终态，避免“界面已取消、后台还在写”。
                    try:
                        cmd = _task_store.send_command("cancel", tid)
                    except Exception:
                        cmd = None
                    if cmd is None:
                        self._hub_set_action_feedback("✖ 取消失败", "failed", task=t, row=r,
                                                      detail="命令发送失败，无法取消")
                        failed += 1
                    else:
                        self._hub_watch_worker_cancel(tid, r)
                        pending_cancel += 1
                else:
                    ok = bool(self._task_upsert_safe(tid, status="cancelled", err="已取消下载（后台进程未运行）",
                                                     why="已取消下载", finished=now, updated=now, bump_run=True))
                    if ok:
                        self._hub_set_action_feedback("✔ 已取消", "cancelled", task=t, row=r,
                                                      detail="后台保存进程未运行，任务已标记为取消")
                        cancelled += 1
                    else:
                        self._hub_set_action_feedback("✖ 取消失败", "failed", task=t, row=r,
                                                      detail="状态写入失败，无法取消")
                        failed += 1
        # 多选取消全部处理完后再推动剩余队列，避免提前启动其它选中项
        _kick_link_pump(self)
        self.refresh_downloads(force=True)
        skip_note = TF(" 已跳过 {m} 条已结束记录。",
                       " Skipped {m} already finished item(s).", m=skipped) if skipped else ""
        if cancelled and pending_cancel:
            self.set_msg(TF("已取消 {n} 个任务，另有 {m} 个正在取消。",
                            "Cancelled {n} task(s); {m} more cancelling.", n=cancelled, m=pending_cancel) + skip_note, ok=True)
        elif cancelled:
            self.set_msg(TF("已取消 {n} 个任务。", "Cancelled {n} task(s).", n=cancelled) + skip_note, ok=True)
        elif pending_cancel:
            self.set_msg(TF("已发送取消请求，正在取消 {n} 个任务…",
                            "Cancel requested; cancelling {n} task(s)…", n=pending_cancel) + skip_note, ok=True)
        elif failed:
            self.set_msg(T("取消失败，请查看左侧状态列的红色提示。", "Cancel failed; check the red status in the list.") + skip_note, ok=False)
        elif skipped:
            self.set_msg(T("所选任务均已结束，无需取消。", "The selected task(s) are already finished; nothing to cancel."), ok=False)

# ================================================================== 定时任务页
    def _build_schedules(self, page):
        lay = QVBoxLayout(page)
        lay.setContentsMargins(20, 16, 20, 14)
        lay.setSpacing(10)

        # ---- 总开关与说明 ----
        top = QFrame()
        top.setObjectName("card")
        tl = QVBoxLayout(top)
        tl.setContentsMargins(20, 14, 20, 14)
        tl.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(12)
        title = QLabel(T("定时任务", "Schedules"))
        title.setObjectName("secTitle")
        head.addWidget(title)
        self.chk_schedule_enabled = QCheckBox(T("启用定时任务", "Enable schedules"))
        self.chk_schedule_enabled.setChecked(bool(self.cfg.get("schedule_enabled", True)))
        self.chk_schedule_enabled.toggled.connect(self._on_schedule_enabled_toggled)
        head.addWidget(self.chk_schedule_enabled)
        head.addStretch(1)
        self.lbl_sched_count = QLabel("")
        self.lbl_sched_count.setObjectName("hint")
        head.addWidget(self.lbl_sched_count)
        tl.addLayout(head)
        hint = QLabel(T(
            "开启后每 15 秒检查一次；到期任务自动加入「链接下载」队列，并按已保存的下载设置处理。",
            "Checked every 15 seconds while enabled; due tasks join the Link download queue and use your saved download settings."))
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        tl.addWidget(hint)
        lay.addWidget(top)

        # ---- 新建任务 ----
        form = QFrame()
        form.setObjectName("card")
        fl = QVBoxLayout(form)
        fl.setContentsMargins(20, 12, 20, 12)
        fl.setSpacing(8)
        ftitle = QLabel(T("新建任务", "New task"))
        ftitle.setObjectName("featureTitle")
        fl.addWidget(ftitle)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        r0 = 0
        grid.addWidget(QLabel(T("链接", "URL")), r0, 0)
        self.edt_sched_url = QLineEdit()
        self.edt_sched_url.setPlaceholderText("https://example.com/video")
        self.edt_sched_url.setClearButtonEnabled(True)
        self.edt_sched_url.returnPressed.connect(self._add_schedule_from_page)
        grid.addWidget(self.edt_sched_url, r0, 1, 1, 5)

        r1 = 1
        grid.addWidget(QLabel(T("时间", "Time")), r1, 0)
        self.edt_sched_at = QLineEdit()
        self.edt_sched_at.setPlaceholderText(T("HH:MM 或 YYYY-MM-DD HH:MM", "HH:MM or YYYY-MM-DD HH:MM"))
        self.edt_sched_at.returnPressed.connect(self._add_schedule_from_page)
        self.edt_sched_at.setMinimumWidth(190)
        self.edt_sched_at.setToolTip(T(
            "填 HH:MM 表示按钟点执行（当天已过则从下次开始）；也可填 YYYY-MM-DD HH:MM 指定具体时刻。",
            "HH:MM runs at that clock time (next occurrence if already past); or use YYYY-MM-DD HH:MM for an exact time."))
        grid.addWidget(self.edt_sched_at, r1, 1)
        grid.addWidget(QLabel(T("重复", "Repeat")), r1, 2)
        self.cmb_sched_repeat = QComboBox()
        self.cmb_sched_repeat.addItem(T("一次", "Once"), "once")
        self.cmb_sched_repeat.addItem(T("每天", "Daily"), "daily")
        self.cmb_sched_repeat.addItem(T("每周", "Weekly"), "weekly")
        self.cmb_sched_repeat.setMinimumWidth(96)
        grid.addWidget(self.cmb_sched_repeat, r1, 3)
        grid.addWidget(QLabel(T("星期", "Weekday")), r1, 4)
        self.cmb_sched_weekday = QComboBox()
        for _wd, (_zh, _en) in enumerate((("周一", "Mon"), ("周二", "Tue"), ("周三", "Wed"),
                                          ("周四", "Thu"), ("周五", "Fri"), ("周六", "Sat"), ("周日", "Sun"))):
            self.cmb_sched_weekday.addItem(T(_zh, _en), _wd)
        self.cmb_sched_weekday.setMinimumWidth(86)
        self.cmb_sched_weekday.setToolTip(T(
            "「每周」且时间填 HH:MM 时生效；时间填具体日期时，按首次日期每 7 天重复。",
            "Used for Weekly with HH:MM; with an exact date, it repeats every 7 days from that date."))
        grid.addWidget(self.cmb_sched_weekday, r1, 5)
        self.cmb_sched_repeat.currentIndexChanged.connect(self._sync_sched_weekday)
        self._sync_sched_weekday()

        r2 = 2
        grid.addWidget(QLabel(T("标题", "Title")), r2, 0)
        self.edt_sched_title = QLineEdit()
        self.edt_sched_title.setPlaceholderText(T("可选，便于在任务列表中辨认", "Optional, shown in the task list"))
        self.edt_sched_title.returnPressed.connect(self._add_schedule_from_page)
        grid.addWidget(self.edt_sched_title, r2, 1, 1, 4)
        self.btn_add_schedule = self._btn(T("添加任务", "Add task"), self._add_schedule_from_page, kind="green", bold=True)
        grid.addWidget(self.btn_add_schedule, r2, 5)
        fl.addLayout(grid)
        lay.addWidget(form)

        # ---- 任务列表 ----
        lcard = QFrame()
        lcard.setObjectName("card")
        ll = QVBoxLayout(lcard)
        ll.setContentsMargins(20, 12, 20, 12)
        ll.setSpacing(8)
        lhead = QHBoxLayout()
        lhead.setSpacing(8)
        ltitle = QLabel(T("任务列表", "Task list"))
        ltitle.setObjectName("featureTitle")
        lhead.addWidget(ltitle)
        lhead.addStretch(1)
        lhead.addWidget(self._btn(T("启用 / 停用所选", "Toggle selected"), self._toggle_selected_schedule, kind="outline"))
        lhead.addWidget(self._btn(T("删除选中", "Delete selected"), self._delete_selected_schedule, kind="outline"))
        lhead.addWidget(self._btn(T("刷新", "Refresh"), lambda: self._refresh_schedules_ui()))
        ll.addLayout(lhead)

        self.tree_schedules = QTreeWidget()
        self.tree_schedules.setColumnCount(6)
        self.tree_schedules.setHeaderLabels([
            T("状态", "Status"), T("时间", "Time"), T("重复", "Repeat"),
            T("标题", "Title"), T("链接", "URL"), T("上次运行", "Last run")])
        self.tree_schedules.setRootIsDecorated(False)
        self.tree_schedules.setAlternatingRowColors(True)
        self.tree_schedules.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree_schedules.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree_schedules.setEditTriggers(QAbstractItemView.NoEditTriggers)
        thdr = self.tree_schedules.header()
        thdr.setSectionResizeMode(QHeaderView.Interactive)
        thdr.setSectionResizeMode(3, QHeaderView.Stretch)
        thdr.setSectionResizeMode(4, QHeaderView.Stretch)
        self.tree_schedules.setColumnWidth(0, 78)
        self.tree_schedules.setColumnWidth(1, 138)
        self.tree_schedules.setColumnWidth(2, 112)
        self.tree_schedules.setColumnWidth(5, 142)
        self.tree_schedules.setMinimumHeight(220)
        ll.addWidget(self.tree_schedules, 1)

        self.lbl_sched_msg = QLabel(T(
            "提示：一次性任务执行后会自动停用；重新启用会再次执行。",
            "Tip: one-time tasks disable after running; re-enabling runs them again."))
        self.lbl_sched_msg.setObjectName("hint")
        self.lbl_sched_msg.setWordWrap(True)
        ll.addWidget(self.lbl_sched_msg)
        lay.addWidget(lcard, 1)
        self._refresh_schedules_ui()

    def _sync_sched_weekday(self, *_a):
        try:
            if hasattr(self, "cmb_sched_weekday") and hasattr(self, "cmb_sched_repeat"):
                self.cmb_sched_weekday.setEnabled(self.cmb_sched_repeat.currentData() == "weekly")
        except Exception:
            pass

    def _selected_schedule_id(self):
        try:
            it = self.tree_schedules.currentItem()
            if it is not None:
                return str(it.data(0, Qt.UserRole) or "")
        except Exception:
            pass
        return ""

    def _refresh_schedules_ui(self, *_a):
        if not hasattr(self, "tree_schedules"):
            return
        import automation as auto
        selected = self._selected_schedule_id()
        try:
            items = auto.load_schedules()
        except Exception:
            items = []
        wd_names = (T("周一", "Mon"), T("周二", "Tue"), T("周三", "Wed"),
                    T("周四", "Thu"), T("周五", "Fri"), T("周六", "Sat"), T("周日", "Sun"))
        enabled_n = 0
        self.tree_schedules.blockSignals(True)
        try:
            self.tree_schedules.clear()
            for s in items:
                sid = str(s.get("id") or "")
                on = bool(s.get("enabled", True))
                if on:
                    enabled_n += 1
                rep = str(s.get("repeat") or "once").lower()
                if rep == "daily":
                    rep_txt = T("每天", "Daily")
                elif rep == "weekly":
                    try:
                        if re.match(r"^\d{1,2}:\d{2}(?::\d{2})?$", str(s.get("at") or "").strip()):
                            wd = int(s.get("weekday", 0))
                        else:
                            # 具体日期计划按首次日期每 7 天重复；星期显示以实际日期为准，避免旧数据/冲突选择误导
                            wd = int(time.localtime(auto.parse_at(str(s.get("at") or ""))).tm_wday)
                    except Exception:
                        try:
                            wd = int(s.get("weekday", 0))
                        except Exception:
                            wd = 0
                    wd_txt = wd_names[wd] if 0 <= wd < len(wd_names) else wd_names[0]
                    rep_txt = TF("每周（{d}）", "Weekly ({d})", d=wd_txt)
                else:
                    rep_txt = T("一次", "Once")
                last = 0.0
                try:
                    last = float(s.get("last_run") or 0)
                except Exception:
                    last = 0.0
                last_txt = time.strftime("%Y-%m-%d %H:%M", time.localtime(last)) if last > 0 else "—"
                status = T("● 启用", "● On") if on else T("○ 停用", "○ Off")
                title = str(s.get("title") or "").strip() or "—"
                url = str(s.get("url") or "")
                it = QTreeWidgetItem([status, str(s.get("at") or ""), rep_txt, title, url, last_txt])
                it.setData(0, Qt.UserRole, sid)
                it.setToolTip(4, url)
                self.tree_schedules.addTopLevelItem(it)
                if sid and sid == selected:
                    self.tree_schedules.setCurrentItem(it)
        finally:
            self.tree_schedules.blockSignals(False)
        if hasattr(self, "lbl_sched_count"):
            self.lbl_sched_count.setText(TF(
                "共 {n} 个 · 启用 {m} 个", "{n} total · {m} enabled", n=len(items), m=enabled_n))

    def _on_schedule_enabled_toggled(self, checked):
        new_val = bool(checked)
        old_val = bool(self.cfg.get("schedule_enabled", True))
        if new_val == old_val:
            return
        new_cfg = dict(self.cfg)
        new_cfg["schedule_enabled"] = new_val
        try:
            core.save_config(new_cfg)
        except Exception as e:
            try:
                self.chk_schedule_enabled.blockSignals(True)
                self.chk_schedule_enabled.setChecked(old_val)
                self.chk_schedule_enabled.blockSignals(False)
            except Exception:
                pass
            QMessageBox.warning(self, T("保存失败", "Save failed"),
                                T("定时任务开关保存失败：", "Could not save schedule switch: ") + str(e))
            return
        self.cfg = new_cfg
        if hasattr(self, "lbl_sched_msg"):
            if new_val:
                self.lbl_sched_msg.setText(T("定时任务已开启，到期任务会自动加入链接下载队列。",
                                             "Schedules enabled; due tasks will join the link download queue."))
            else:
                self.lbl_sched_msg.setText(T("定时任务已关闭，已保存的任务不会自动执行。",
                                             "Schedules disabled; saved tasks will not run."))

    def _add_schedule_from_page(self):
        import automation as auto
        url = self.edt_sched_url.text().strip()
        at = self.edt_sched_at.text().strip()
        repeat = self.cmb_sched_repeat.currentData() or "once"
        title = self.edt_sched_title.text().strip()
        if not re.match(r"^https?://", url, re.I):
            QMessageBox.warning(self, T("链接无效", "Invalid URL"),
                                T("请填写以 http:// 或 https:// 开头的链接。", "Enter a URL starting with http:// or https://."))
            return
        if not at:
            QMessageBox.warning(self, T("缺少时间", "Time required"),
                                T("请填写时间：HH:MM 或 YYYY-MM-DD HH:MM。", "Enter a time: HH:MM or YYYY-MM-DD HH:MM."))
            return
        try:
            auto.parse_at(at)
        except Exception:
            QMessageBox.warning(self, T("时间格式无效", "Invalid time"),
                                T("时间格式无效，请填 HH:MM 或 YYYY-MM-DD HH:MM。",
                                  "Invalid time; use HH:MM or YYYY-MM-DD HH:MM."))
            return
        raw = {"url": url, "at": at, "repeat": repeat, "title": title, "enabled": True}
        # 只有 HH:MM 计划才使用「星期」选择；具体日期每周重复时由日期本身决定星期
        if repeat == "weekly" and re.match(r"^\d{1,2}:\d{2}(?::\d{2})?$", at):
            try:
                raw["weekday"] = int(self.cmb_sched_weekday.currentData())
            except Exception:
                raw["weekday"] = 0
        try:
            auto.add_schedule(raw)
        except Exception as e:
            QMessageBox.warning(self, T("添加失败", "Could not add task"), str(e))
            return
        try:
            self.edt_sched_url.clear()
            self.edt_sched_title.clear()
        except Exception:
            pass
        self._refresh_schedules_ui()
        if hasattr(self, "lbl_sched_msg"):
            self.lbl_sched_msg.setText(T("已添加定时任务。", "Schedule added."))

    def _toggle_selected_schedule(self):
        import automation as auto
        sid = self._selected_schedule_id()
        if not sid:
            QMessageBox.information(self, T("未选择任务", "No task selected"),
                                    T("请先在列表中选中一个任务。", "Select a task in the list first."))
            return
        # 原子读改写：并发 CLI/API/MCP 增删计划时不会互相覆盖
        try:
            hit, _new_on = auto.toggle_schedule(sid)
        except Exception as e:
            QMessageBox.warning(self, T("保存失败", "Save failed"), str(e))
            return
        if not hit:
            self._refresh_schedules_ui()
            QMessageBox.information(self, T("任务不存在", "Task not found"),
                                    T("该任务已被删除，列表已刷新。", "That task no longer exists; the list was refreshed."))
            return
        self._refresh_schedules_ui()
        if hasattr(self, "lbl_sched_msg"):
            self.lbl_sched_msg.setText(T("已切换所选任务的状态。", "Toggled the selected task."))

    def _delete_selected_schedule(self):
        import automation as auto
        sid = self._selected_schedule_id()
        if not sid:
            QMessageBox.information(self, T("未选择任务", "No task selected"),
                                    T("请先在列表中选中一个任务。", "Select a task in the list first."))
            return
        try:
            removed = auto.delete_schedule(sid)
        except Exception as e:
            QMessageBox.warning(self, T("删除失败", "Delete failed"), str(e))
            return
        self._refresh_schedules_ui()
        if hasattr(self, "lbl_sched_msg"):
            if removed:
                self.lbl_sched_msg.setText(T("已删除所选任务。", "Deleted the selected task."))
            else:
                self.lbl_sched_msg.setText(T("该任务已不存在，列表已刷新。", "That task was already gone; the list was refreshed."))

    # ================================================================== 功能介绍页
    def _build_info(self, page):
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        bar = QFrame()
        bar.setObjectName("card")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(18, 10, 18, 10)
        bl.setSpacing(10)
        title = QLabel(T("帮助 · 全部功能说明", "Help · All features"))
        title.setObjectName("secTitle")
        bl.addWidget(title)
        self.lbl_help_count = QLabel("")
        self.lbl_help_count.setObjectName("hint")
        bl.addWidget(self.lbl_help_count)
        bl.addStretch(1)
        self.edt_help_search = QLineEdit()
        self.edt_help_search.setPlaceholderText(T("搜索功能、设置或关键词…", "Search features, settings or keywords…"))
        self.edt_help_search.setClearButtonEnabled(True)
        self.edt_help_search.setFixedWidth(280)
        bl.addWidget(self.edt_help_search)
        outer.addWidget(bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        holder = QWidget()
        holder.setObjectName("settingsHolder")
        vl = QVBoxLayout(holder)
        vl.setContentsMargins(16, 12, 16, 16)
        vl.setSpacing(10)
        scroll.setWidget(holder)
        outer.addWidget(scroll, 1)

        n_sites = 0
        try:
            n_sites = int(_sites.count_active_sites())
        except Exception:
            pass

        def _sec(tzh, ten, dzh, den, items):
            return (T(tzh, ten), T(dzh, den) if dzh else "", items)

        sections = [
            _sec("快速上手", "Quick start",
                 "第一次使用按这三步操作；遇到问题先看「检查与日志」。",
                 "Three steps for first use; check Checks & Log first when something fails.",
                 [
                     (T("设置保存位置", "Set save folders"),
                      T("在「设置 → 保存位置」分别选择视频保存位置和链接下载位置；抖音、B站客户端和网页视频保存到视频保存位置，链接下载保存到链接下载位置。",
                        "Choose the video save folder and link download folder in Settings → Save locations. Douyin, Bilibili app and web videos go to the video folder; link downloads go to the link folder.")),
                     (T("开启自动保存", "Start auto-save"),
                      T("回到首页点「开启自动保存」，然后正常播放视频即可；停止后软件恢复正常联网，不修改系统代理、不设置开机自启。",
                        "Click Start auto-save on the Home tab and play videos normally. Stopping restores normal networking; the system proxy and startup entries are never changed.")),
                     (T("查看结果", "View results"),
                      T("打开「下载记录」页：已保存视频、进行中任务、历史记录和失败原因都在一页，每条都标明下载方式（客户端自动保存/网页自动保存/链接下载/深度嗅探/直播录制/本地已保存），双击已保存文件即可播放。",
                        "Open the Downloads tab: saved videos, active tasks, history and errors live on one page, each row labeled with how it was saved (app auto-save / web auto-save / link / deep sniff / live / local file); double-click a saved file to play.")),
                     (T("检查与日志", "Checks & log"),
                      T("首页点「检查与日志」查看运行环境、组件、证书、端口、网络、保存目录和实时日志；反馈问题时可复制日志内容。",
                        "Click Checks & Log on Home to inspect the runtime, components, certificate, port, network, save folders and live log; copy the log when reporting an issue.")),
                 ]),
            _sec("自动保存与客户端", "Auto-save & apps",
                 "首页的自动保存总开关及客户端/浏览器重开行为。",
                 "The master auto-save switch and client/browser reopen behavior.",
                 [
                     (T("自动保存总开关", "Auto-save master switch"),
                      T("控制整个自动保存服务的开启/停止；具体保存哪些客户端或浏览器由下方「客户端自动保存」和「网页视频」两栏的独立开关决定。",
                        "Starts/stops the whole auto-save service; which apps or browsers are captured is controlled by the independent switches in Desktop app auto-save and Web video.")),
                     (T("客户端自动保存开关", "App auto-save switches"),
                      T("在首页「客户端自动保存」栏分别勾选「抖音客户端自动保存」「B站客户端自动保存」，点「保存客户端选项」生效；关闭的客户端保持普通联网，不会被接管或重启，可只保存其中一个客户端。",
                        "Use the switches in Desktop app auto-save on the Home tab for Douyin and the Bilibili app, then click Save app options. Disabled apps stay on normal networking and are never taken over or reopened; either app can be captured on its own.")),
                     (T("抖音客户端自动保存", "Douyin app auto-save"),
                      T("独立开关在首页「客户端自动保存」栏；开启后播放抖音视频会自动保存，关闭后不接管、不重启抖音，但浏览器里的抖音网页仍由「网页视频」栏保存。",
                        "Controlled by its own switch under Desktop app auto-save on Home. When on, Douyin playback is saved automatically; when off, Douyin is never taken over or reopened, while Douyin web pages are still handled by Web video.")),
                     (T("客户端重启方式", "Client reopen mode"),
                      T("「自动重启（仅已打开）」只重开开启时已经有可见窗口的客户端，绝不主动拉起未打开的程序；「手动重启」需要点「重新打开所选客户端」才重开已打开的客户端。",
                        "Auto (running only) reopens only clients that already had a visible window and never launches closed apps; Manual waits for the Reopen selected clients button and still only restarts running clients.")),
                     (T("暂停保存队列", "Pause save queue"),
                      T("位于「下载记录」页操作按钮行（「移除」按钮旁），无需选中任务；暂停后不再开始新的保存任务，正在下载或录制的任务会先完成；新任务留在队列中不丢失，继续后按原顺序处理。",
                        "Located in the action button row of the Downloads tab next to Remove; no row selection is needed. Pausing stops starting new save tasks while the current task finishes; queued tasks remain and continue in order when resumed.")),
                     (T("清晰度升级替换", "Replace on quality upgrade"),
                      T("同一个视频从低清晰度切到更高清晰度时，用高清版本替换旧文件，避免留下两个重复视频；默认开启，可在设置关闭。",
                        "When the same video switches to a higher quality, the HD version replaces the old file instead of leaving duplicates. On by default; can be disabled in Settings.")),
                     (T("异常自动恢复网络", "Auto-recover network"),
                      T("看门狗检测到服务或联网异常时自动拉起/恢复网络，减少长时间挂机后的失联；安全模式或手动模式也遵循对应的自动恢复规则。",
                        "The watchdog restarts/recover networking when the service or connectivity fails, useful for unattended sessions; Safe and Manual modes follow their own recovery rules.")),
                     (T("识别剪贴板抖音链接", "Clipboard Douyin links"),
                      T("复制抖音分享链接后自动识别并加入链接下载队列，不需要手动粘贴到输入框。",
                        "Copying a Douyin share link detects it and adds it to the link download queue automatically.")),
                     (T("退出时恢复网络", "Restore networking on exit"),
                      T("退出软件时停止自动保存并恢复普通联网，避免退出后浏览器仍然连不上网。",
                        "Stops auto-save and restores normal networking when the app exits so the browser never loses connectivity.")),
                     (T("退出时关闭抖音", "Close Douyin on exit"),
                      T("退出软件时一并关闭由本软件接管/启动的抖音客户端，避免残留占用；默认开启，可在设置关闭。",
                        "Closes the Douyin app taken over/launched by this software on exit to avoid leftovers. On by default; can be disabled.")),
                     (T("桌面通知", "Desktop notifications"),
                      T("保存完成、直播开始/录制完成、保存失败时发送系统桌面通知；可在「功能开关 → 桌面通知」关闭。",
                        "Sends desktop notifications for save completion, live start/end and failures; controlled by the Notifications switch.")),
                     (T("统计与双击播放", "Stats & play"),
                      T("「下载记录」顶部实时统计显示/总数、进行中、等待/暂挂、已保存和失败数量；列表列出时间、下载方式、状态、进度、站点、标题和大小，双击已保存文件用系统默认播放器打开。",
                        "The Downloads header summarizes shown/total, active, waiting/paused, saved and failed counts; rows list time, method, status, progress, site, title and size; double-click a saved file to open it in the default player.")),
                 ]),
            _sec("网页视频与浏览器", "Web video & browsers",
                 "在「自动保存」页的「网页视频」栏管理：Edge/Chrome 网页视频抓取、站点适配与深度嗅探。",
                 "Managed in the Web video section of the Auto-save tab: Edge/Chrome web capture, site adapters and deep sniffing.",
                 [
                     (T("网页视频自动保存", "Web video auto-save"),
                      T("「网页视频」栏的独立开关；关闭后所有浏览器保持普通联网，不会被接管或重启。开启后在 Edge/Chrome 播放标准 MP4/WebM/FLV/HLS/DASH 视频时自动保存，软件不修改系统代理。",
                        "The independent switch in the Web video section; when off, all browsers stay on normal networking and are never taken over or reopened. When on, standard MP4/WebM/FLV/HLS/DASH videos played in Edge/Chrome are saved automatically without modifying the system proxy.")),
                     (T("浏览器选择", "Browser selection"),
                      T("可分别勾选 Edge、Chrome；只接管选中的浏览器，未勾选的浏览器保持普通联网。",
                        "Edge and Chrome can be enabled independently; only selected browsers are captured, others keep normal networking.")),
                     (TF("支持站点（{n} 个）", "Supported sites ({n})", n=n_sites),
                      TF("当前内置 {n} 个可用站点；蓝色为专用适配/页面解析，灰色为通用媒体嗅探。未列出的网站只要播放标准 MP4/FLV/HLS/DASH 也会被通用嗅探捕获。",
                         "{n} built-in sites are available; blue chips use dedicated adapters/page parsers and grey chips use generic sniffing. Unlisted sites playing standard MP4/FLV/HLS/DASH are also captured.", n=n_sites)),
                     (T("清晰度自动保留", "Keep best quality"),
                      T("播放中切换清晰度会自动保留更高清版本，并在「清晰度升级替换」开启时替换旧文件；切换视频时按视频分别保存，不会混流。",
                        "Switching quality while playing keeps the higher-quality copy and replaces the old file when Replace on quality upgrade is on; switching videos saves each separately without mixing.")),
                     (T("页面级深度嗅探", "Page deep sniff"),
                      T("对白名单站点注入只读脚本，采集 DOM、Performance、fetch、XHR、MSE、MediaRecorder、WebRTC 线索，用于普通嗅探抓不到的加密/动态页面；内置站点见高级选项。",
                        "Injects a read-only script into allowlisted pages to collect DOM, Performance, fetch, XHR, MSE, MediaRecorder and WebRTC clues for dynamic/encrypted pages that generic sniffing misses.")),
                     (T("自动深度嗅探", "Auto deep sniff"),
                      T("未列入白名单但 HTML 明显含 video/m3u8/mpd 线索的页面也会自动注入只读脚本；可在「功能开关 → 自动深度嗅探」关闭。",
                        "Non-allowlisted pages whose HTML clearly contains video/m3u8/mpd clues also get the read-only script; controlled by Auto deep sniff.")),
                     (T("手动页面深度嗅探", "Manual deep sniff"),
                      T("在「自动保存」页粘贴任意视频网页链接，用已走抓流服务的 Edge/Chrome 新窗口打开并深度嗅探；一次授权 30 分钟，不会关闭现有窗口。",
                        "Paste any video page URL on the Auto-save tab to open it in a new captured Edge/Chrome window with deep sniffing for 30 minutes; existing windows are not closed.")),
                     (T("深度嗅探缓存", "Deep sniff cache"),
                      T("缓存 m3u8 正文、收集疑似 key、支持对任意页面手动触发深度嗅探，提升加密流和动态页面识别率。",
                        "Caches m3u8 bodies, collects suspected keys and enables manual deep sniffing on any page to improve detection of encrypted and dynamic streams.")),
                     (T("站点过滤", "Site filter"),
                      T("高级选项支持黑名单或白名单：填域名或站点名，多个用逗号分隔；自动保存和链接下载都遵守该名单。",
                        "Advanced options support a blacklist or whitelist of domains/site names separated by commas; applies to both auto-save and link downloads.")),
                     (T("普通 / 安全抓取模式", "Normal / Safe capture mode"),
                      T("普通模式等待更短、重试更多，B站解析失败时可用上游代理兜底；安全模式等待更久收齐清晰度、请求更少、退避更慢、B站始终直连，并按下方安全开关限速和脱敏。",
                        "Normal uses shorter waits, more retries and upstream proxy fallback for Bilibili parsing; Safe waits longer to collect streams, sends fewer requests, backs off slower, keeps Bilibili direct and applies the Safe switches below.")),
                 ]),
            _sec("B站客户端", "Bilibili app",
                 "B站电脑客户端自动保存及专用解析。",
                 "Bilibili desktop app auto-save and dedicated parsing.",
                 [
                     (T("B站客户端自动保存", "Bilibili app auto-save"),
                      T("在哔哩哔哩电脑客户端里播放视频时自动保存原画，无需给客户端挂代理，客户端保持普通联网；独立开关在首页「客户端自动保存」栏，可与抖音分别开启或关闭。",
                        "Saves original-quality videos played in the Bilibili desktop app without proxying the app; the app keeps normal networking. Its own switch is under Desktop app auto-save on Home and can be enabled independently of Douyin.")),
                     (T("客户端路径", "App path"),
                      T("在「设置 → B站客户端」点「自动识别」查找哔哩哔哩.exe，或点「更改程序…」手动选择；路径不对时客户端自动保存不会生效。",
                        "Use Auto-detect in Settings → Bilibili app to find the app, or Change app to select it manually; wrong paths disable app capture.")),
                     (T("B站专用解析", "Dedicated Bilibili parser"),
                      T("B站网页、客户端和链接下载使用专用提取器，支持清晰度/编码选择、分P与合集、弹幕和投稿信息；解析失败时按当前抓取模式决定是否回退。",
                        "Bilibili web, app and link downloads use dedicated extractors supporting quality/codec, multi-part/playlists, danmaku and metadata; failures fall back according to capture mode.")),
                     (T("B站弹幕", "Bilibili danmaku"),
                      T("后处理可同时保存 B站弹幕（XML/ASS 等），由「后处理与自动化 → 字幕/封面 → B站弹幕」控制。",
                        "Post-processing can save Bilibili danmaku (XML/ASS etc.), controlled by Post-processing & automation → Subtitles / cover → Bilibili danmaku.")),
                     (T("B站清晰度升级", "Bilibili quality upgrade"),
                      T("B站视频切清晰度时保留最高画质并按设置替换旧文件；安全模式默认不重复下载和替换（见功能开关）。",
                        "Switching Bilibili quality keeps the best copy and replaces the old file per settings; Safe mode avoids re-downloading/replacing by default (see switches).")),
                     (T("B站 CDN 直连", "Bilibili CDN direct"),
                      T("即使代理模式为「全部走上游」，B站 CDN 仍保持直连以规避节点风控；B站客户端自身始终普通联网。",
                        "Even in All via upstream mode, Bilibili CDNs stay direct to avoid proxy-node risk control; the Bilibili app itself always keeps normal networking.")),
                 ]),
            _sec("链接下载", "Link download",
                 "粘贴页面链接或分享链接，按队列下载并接入账号、后处理与合集。",
                 "Paste page/share links and download via queue with accounts, post-processing and playlists.",
                 [
                     (T("多链接队列", "Multi-link queue"),
                      T("在「链接下载」粘贴一条或多条链接，按换行或空格分隔，按顺序排队；每条任务可单独取消、重试或查看进度。",
                        "Paste one or more links separated by new lines or spaces on the Link download tab; tasks queue in order and can be cancelled, retried or inspected individually.")),
                     (T("媒体列表：视频 / 音频 / 背景音乐 / 图片", "Media lists: video / audio / background music / images"),
                      T("粘贴链接后点「解析媒体列表」，下方会拆成视频、音频、背景音乐、图片四个独立列表：每行前面有复选框（默认全部不勾选），可任意隔一个点一个，勾选后手动点「下载所选」（勾选本身不会自动下载；可点「全选」勾选整列）；视频条目优先显示平台原标题，解析后优先把视频封面缓存到本地（数据目录 covers/），未下载也能直接看封面预览（缓存失败时回退本地缩略图）。背景音乐是平台单独提供的配乐，不会冒充完整人声；短视频没有独立音轨时，音频列表提供「视频原声（提取音频）」，下载视频后自动抽出完整原声并删除源视频；图文帖的图片会完整列入图片列表，不再被默认链路丢弃。同一条链接的视频、音频、背景音乐、图片可以分别入队、单独暂停/继续/取消，重启后自动恢复队列。",
                        "Paste a link and click Parse media lists to split it into separate Video, Audio, Background music and Images lists: every row has a checkbox (all unchecked by default) so you can tick any pattern—every other item if you like—then click Download selected (checking never starts a download; use Select all to check the whole column). Video rows prefer the platform's original title, and the video cover is cached locally first (data folder covers/) so it can be previewed before downloading (falling back to a local thumbnail if the cover cannot be cached). Background music is the separate soundtrack supplied by the platform and is never treated as full voice audio; when a video has no standalone audio track, the Audio list offers Extract audio from video, which downloads the video then extracts the complete soundtrack and removes the source video; images from image posts are listed in full and downloaded by default instead of being dropped. Items from the same link queue independently, pause/resume/cancel separately, and survive restarts.")),
                     (T("抖音无水印原片", "Douyin watermark-free original"),
                      T("抖音分享链接可直接保存无水印原片，免登录；复制分享链接时若开启剪贴板识别会自动加入队列。",
                        "Douyin share links save the watermark-free original without login; with clipboard detection on they are queued automatically when copied.")),
                     (T("平台与通用解析", "Platform & generic parsing"),
                      T("优先使用内置逐站提取器（国内/海外）和 yt-dlp 提取器，长尾站点自动回退通用解析；解析失败会给出分类提示并保留日志。",
                        "Uses built-in per-site extractors (domestic/overseas) and yt-dlp first, falling back to generic parsing for long-tail sites; failures show categorized hints and keep logs.")),
                     (T("合集 / 播放列表", "Playlists"),
                      T("高级选项勾选「下载整个合集」后，链接指向合集/播放列表时批量下载；「选集」可填 1-10 或 1,3 指定集数，留空下载全部。",
                        "Enable Download whole playlist in Advanced options to batch-download playlists; Items accepts 1-10 or 1,3 and blank means all.")),
                     (T("账号 / Cookie / 请求头", "Accounts / cookies / headers"),
                      T("「账号 / Cookie…」管理多个账号档案（Cookie、User-Agent、自定义请求头、适用域名）；链接下载、合集、直播和原生提取器都会合并使用，同名档案覆盖浏览器采集值。",
                        "Manage multiple account profiles in Accounts / cookies (cookies, User-Agent, custom headers, domains). Link downloads, playlists, live streams and native extractors merge them, with profile values overriding browser-captured ones.")),
                     (T("时间段下载", "Time range"),
                      T("高级选项「时间段」只下载指定区间，如 00:01:00-00:05:00，多段用逗号分隔；只对 yt-dlp 下载生效，需要 ffmpeg。",
                        "Time range in Advanced options downloads only selected intervals such as 00:01:00-00:05:00, comma-separated. Applies to yt-dlp downloads and needs ffmpeg.")),
                     (T("音轨语言", "Audio language"),
                      T("高级选项「音轨语言」填首选语言（如 zh,en），下载多音轨视频时优先选择匹配音轨；留空使用站点默认。",
                        "Audio language in Advanced options lists preferred languages (e.g. zh,en) for multi-audio videos; blank uses the site default.")),
                     (T("字幕下载", "Subtitle download"),
                      T("高级选项「字幕」填语言（如 zh,en）和方式：另存为 .srt/.vtt 文件或内嵌进视频（内嵌需要 ffmpeg）；留空不下载字幕。",
                        "Subtitles in Advanced options takes languages (e.g. zh,en) and a mode: sidecar .srt/.vtt files or embedded into the video (embedding needs ffmpeg); blank disables.")),
                     (T("命名模板", "Filename template"),
                      T("高级选项「命名模板」支持占位符 {title} 标题、{id} 视频/任务 ID、{site} 站点、{uploader} 作者、{date} 日期（直播与直链用当天日期）；留空默认 {title}_{id}。",
                        "The Filename template in Advanced options supports {title}, {id} (video/task ID), {site}, {uploader} and {date} (today for live/direct); blank defaults to {title}_{id}.")),
                     (T("元数据与封面", "Metadata & cover"),
                      T("开启「功能开关 → 元数据与封面」后，yt-dlp 下载会同时保存 info.json 和封面图（仅普通模式）。",
                        "With Metadata + cover enabled, yt-dlp downloads also save info.json and the cover image (Normal mode only).")), 
                     (T("链接保存位置", "Link save folder"),
                      T("链接下载默认保存到「设置 → 保存位置 → 链接下载位置」，与自动保存的视频目录分开，便于分类管理。",
                        "Link downloads use the Link download folder in Settings → Save locations, separate from the auto-save video folder.")),
                     (T("自定义格式", "Custom format"),
                      T("设置页「自定义格式」直接作为 yt-dlp 的 -f 参数，填写后优先于清晰度/编码选项；例如 bv*[height<=1080]+ba/b。",
                        "The custom format field in Settings is passed to yt-dlp as -f and overrides resolution/codec when filled, e.g. bv*[height<=1080]+ba/b.")),
                     (T("清晰的保存结果", "Clean results"),
                      T("HLS/DASH 分片在任务临时目录中下载并合并，校验成功后原子改名为单个成品视频，临时分片随后清理，不在保存目录堆放大量切片。",
                        "HLS/DASH fragments download into a per-task temp folder, merge and verify, then atomically rename to one final video and clean temp fragments; the save folder is never cluttered.")),
                 ]),
            _sec("任务与队列", "Tasks & queue",
                 "在「下载记录」统一管理自动保存、深度嗅探、链接下载和直播任务。",
                 "Manage auto-save, deep-sniff, link and live tasks together on the Downloads tab.",
                 [
                     (T("统一任务中心", "Unified task center"),
                      T("「下载记录」页同时显示浏览器自动保存、页面深度嗅探、链接下载队列和直播录制任务；可按关键词、状态、下载方式、站点和最近天数筛选，查看进度与错误。",
                        "The Downloads tab shows browser auto-save, page deep-sniff, link queue and live recording tasks together; filter by keyword, status, method, site and recent days, and inspect progress/errors.")),
                     (T("任务控制", "Task controls"),
                      T("等待中的任务可开始、暂挂、继续或取消；当前下载或录制任务可取消；失败、取消或跳过的任务可重试；可移除任务或历史记录，也可打开目录定位文件。",
                        "Waiting tasks can be started, paused, resumed or cancelled; the active download or recording can be cancelled; failed, cancelled or skipped rows can be retried; remove tasks/records or open the folder to locate files.")),
                     (T("手动开始模式", "Manual start mode"),
                      T("高级选项「识别后」设为「手动开始」时，新识别到的浏览器/深度嗅探资源在「下载记录」中先显示为「等待中」，不会自动占用带宽；选中后点「开始所选」才下载，链接下载队列不受影响。",
                        "When After detection is Start manually, new browser/deep-sniff candidates wait as Waiting in Downloads instead of using bandwidth; select them and click Start selected to download, while the link queue is unaffected.")),
                     (T("全局限速", "Global rate limit"),
                      T("「后处理与自动化 → 限速 / 并发」设置全局下载限速（KB/s，0 为不限速），对所有新任务生效。",
                        "Rate / concurrency in Post-processing & automation sets a global download rate limit in KB/s (0 = unlimited) for new tasks.")),
                     (T("并发任务数", "Concurrent tasks"),
                      T("可设置同时处理 1-4 个任务；默认 1，网络不稳或安全模式建议保持 1。",
                        "Sets 1-4 concurrent tasks; default 1, recommended 1 on unstable networks or in Safe mode.")),
                     (T("续跑失败任务", "Resume failed tasks"),
                      T("启动时自动重试上次失败的任务，并限制最大续跑次数（0-10，默认 3）；适合批量下载后的补漏。",
                        "Retries previously failed tasks on startup up to a limit (0-10, default 3), useful after batch downloads.")),
                     (T("下载重试与超时", "Retries & timeout"),
                      T("高级选项「下载参数」可调分片并发、重试次数、超时秒数、退避毫秒、连接数和最小分片 MB；点「恢复默认」恢复推荐值。",
                        "Download params in Advanced options tunes fragment concurrency, retries, timeout seconds, backoff ms, connections and minimum part MB; Reset restores recommended values.")),
                     (T("多连接 Range 下载", "Range download"),
                      T("直链大文件在普通模式下可使用多连接 Range 分片下载；安全模式固定单连接，关闭「多连接下载」开关也会退回单连接。",
                        "Large direct files can use multi-connection HTTP Range downloads in Normal mode; Safe mode and switching Range download off fall back to single connection.")),
                 ]),
            _sec("下载记录与直播回看", "Downloads & live replay",
                 "任务、历史、已保存视频和保存日志都在「下载记录」一页；支持筛选、预览、批量操作和直播分段回看。",
                 "Tasks, history, saved files and logs all live on the Downloads tab, with filters, previews, batch actions and live replay.",
                 [
                     (T("统一下载记录", "Unified downloads"),
                      T("「下载记录」把任务、下载历史、保存目录里的已保存视频和自动保存日志合并成一页，同一个文件只显示一行；客户端自动保存、网页自动保存、链接下载、深度嗅探、直播录制和本地已保存视频都会出现在这里。",
                        "The Downloads tab merges tasks, download history, saved videos in save folders and auto-save logs into one list, one row per file; app auto-save, web auto-save, link downloads, deep sniff, live recordings and local files all appear here.")),
                     (T("下载方式说明", "How it was saved"),
                      T("每条记录标明下载方式：客户端自动保存、网页自动保存、链接下载、深度嗅探、直播录制、本地已保存；选中记录后右侧会显示该方式的获取方法。",
                        "Every row shows how it was saved: app auto-save, web auto-save, link download, deep sniff, live recording or local file; selecting it shows how to obtain videos that way in the details pane.")),
                     (T("筛选与搜索", "Filter & search"),
                      T("按关键词、状态（进行中/等待/已保存/失败/已取消）、下载方式、站点和最近 1/3/7/30 天过滤；顶部统计实时显示当前结果与总数。",
                        "Filter by keyword, status (active/waiting/saved/failed/cancelled), save method, site and recent 1/3/7/30 days; the header summarizes shown vs total in real time.")),
                     (T("预览与详情", "Preview & details"),
                      T("选中一条记录，右侧显示缩略图、下载方式说明、站点、标题、大小、文件路径、失败原因和直播分段；可播放、打开目录、打开来源或复制路径。",
                        "Select a row to see its thumbnail, method note, site, title, size, file path, error reason and live segments on the right; play it, open its folder/source or copy the path.")),
                     (T("多选批量操作", "Multi-select actions"),
                      T("按住 Ctrl/Shift 多选：开始、暂挂、继续、取消、重试、移除或复制链接；移除只删任务/历史记录，不删视频文件；纯本地文件不允许移除，请到目录中管理。",
                        "Use Ctrl/Shift to multi-select: start, pause, resume, cancel, retry, remove or copy links; removing deletes tasks/history only, never video files; local-only files cannot be removed—manage them in the folder.")),
                     (T("保存日志", "Save log"),
                      T("在「下载记录」底部勾选「显示保存日志」即可查看自动保存、浏览器和任务实时日志；不勾选时折叠隐藏，不占用列表空间。",
                        "Tick Show save log at the bottom of Downloads to view live auto-save, browser and task logs; hidden by default to save space.")),
                     (T("直播分段回看", "Live replay"),
                      T("直播录制按分段列在同一条直播记录下，点击分段即可回看；「后处理与自动化 → 直播 → 下播后回看」可切换回看兜底行为。",
                        "Live recordings list their segments under the same Downloads row; click a segment to replay it; Post-processing & automation → Live → Replay after stream toggles replay fallback.")),
                     (T("直播合并", "Live merge"),
                      T("开启「分段自动合并」后，分段时间录制结束时会自动封装/合并为完整文件；关闭则保留每段文件。",
                        "With Auto-merge segments on, segmented recordings are muxed into one file after the stream; when off each part is kept.")),
                     (T("清空与导出", "Clear & export"),
                      T("「清空记录」删除已完成/失败/取消任务和下载历史，不删除视频文件，已保存的视频仍以「本地已保存」保留；「导出 CSV」位于筛选栏，把当前筛选结果（含任务、历史、本地文件和自动保存行）导出为带 UTF-8 BOM 的表格，Excel 可直接打开。",
                        "Clear records removes finished/failed/cancelled tasks and download history without deleting video files; saved videos stay as Local file rows. Export CSV in the filter bar writes the current filtered view (tasks, history, local files and auto-saved rows) to a UTF-8 BOM spreadsheet for Excel.")),
                 ]),
            _sec("画质、格式与命名", "Quality, format & naming",
                 "画质上限、编码、自定义格式、命名与保存位置。",
                 "Resolution cap, codecs, custom format, naming and save folders.",
                 [
                     (T("优先原画", "Prefer original"),
                      T("优先选择站点原始画质和 H.264/AAC 组合，兼容性最好，也是默认选项。",
                        "Prefers the site original quality with H.264/AAC for the best compatibility; this is the default.")),
                     (T("最佳画质", "Best quality"),
                      T("由 yt-dlp/提取器自动选择最高可用画质，可能得到 H.265/AV1 或更大的文件。",
                        "Lets yt-dlp/extractors pick the highest available quality, which may be H.265/AV1 or larger files.")),
                     (T("清晰度上限", "Max resolution"),
                      T("可选自动、2160p、1440p、1080p、720p、480p、360p 或仅音频；站点提供多档时按上限选择，仅音频用于音乐/播客。",
                        "Choose Auto, 2160p, 1440p, 1080p, 720p, 480p, 360p or Audio only; limits selection when multiple renditions exist, and Audio only suits music/podcasts.")),
                     (T("视频编码", "Video codec"),
                      T("可选自动、H.264、H.265、VP9、AV1；与清晰度上限配合作用于 yt-dlp 下载和部分平台解析。",
                        "Choose Auto, H.264, H.265, VP9 or AV1; combined with max resolution for yt-dlp downloads and supported platform parsers.")),
                     (T("自定义格式", "Custom format"),
                      T("直接填写 yt-dlp -f 表达式，优先级高于清晰度和编码选项；留空按上面的选项选择。",
                        "Enter a raw yt-dlp -f expression; it overrides resolution and codec options. Blank uses the options above.")),
                     (T("命名模板", "Filename template"),
                      T("支持 {title}、{id}、{site}、{uploader}、{date}；不清楚文件名时留空使用默认 {title}_{id}。",
                        "Supports {title}, {id}, {site}, {uploader} and {date}; leave blank for the default {title}_{id}.")),
                     (T("保存位置", "Save folders"),
                      T("视频保存位置用于抖音/B站客户端/网页视频自动保存，链接下载位置用于链接任务；更改后只影响之后保存的文件。",
                        "The video folder stores Douyin/Bilibili app/web captures; the link folder stores link tasks. Changes affect only future saves.")),
                     (T("切换界面语言", "Interface language"),
                      T("设置页可切换简体中文/English，点「保存设置」立即生效，无需重启；切换时正在进行的链接下载需先完成或取消。",
                        "Switch between Simplified Chinese and English in Settings and click Save settings to apply immediately without restart; finish or cancel any running link download first.")),
                 ]),
            _sec("抓取模式与安全", "Capture mode & safety",
                 "普通模式与安全模式的行为差异；每个安全开关详见下方「功能开关详解」。",
                 "Differences between Normal and Safe mode; every Safe switch is detailed in the switch section below.",
                 [
                     (T("普通模式", "Normal mode"),
                      T("等待时间更短、重试更多、分片并发 6 路、大文件多连接 Range、B站解析失败可走上游代理兜底；速度最快，适合网络稳定时使用。",
                        "Shorter waits, more retries, 6-way fragment concurrency, multi-connection Range and upstream fallback for Bilibili parsing; fastest for stable networks.")),
                     (T("安全模式", "Safe mode"),
                      T("等待更久收齐清晰度、请求更少、退避更慢、B站始终直连；默认启用限速、任务间隔、请求头消毒、日志脱敏、临时 Cookie 删除、直播降档和不重复下载。",
                        "Longer waits to collect streams, fewer requests, slower backoff and direct Bilibili; enables rate limits, task delay, header sanitizing, log redaction, temp-cookie deletion, live fallback and no re-download by default.")),
                     (T("安全限速与任务间隔", "Safe rate & delay"),
                      T("安全模式下 yt-dlp/直链约 1 MB/s 限速，且每个任务结束后稍等再处理下一个，降低对站点的请求密度；分别由对应功能开关控制。",
                        "Safe mode limits yt-dlp/direct downloads to about 1 MB/s and waits between tasks to lower request density; controlled by separate switches.")),
                     (T("请求头消毒与日志脱敏", "Header & log safety"),
                      T("安全模式拦截请求头黑名单项和控制字符，被拒后自动回退；诊断日志不记录 Cookie 和签名参数，临时 cookies.txt 在任务结束后立即删除。",
                        "Safe mode blocks denylisted headers and control characters with fallback, redacts cookies/signature parameters from logs and deletes temporary cookies.txt after each task.")),
                 ]),
            _sec("网络、代理与证书", "Network, proxy & certificate",
                 "本地端口、代理分流、TLS 解密/透传和证书状态。",
                 "Local port, proxy split, TLS decryption/passthrough and certificate status.",
                 [
                     (T("服务端口", "Service port"),
                      T("默认 8080，仅本机使用；端口被占用时开启自动保存会自动换一个空闲端口并写回设置，不会弹出新窗口。",
                        "Defaults to 8080 for local use only; if occupied, starting auto-save picks a free port and writes it back to Settings without opening new windows.")),
                     (T("智能分流", "Smart split"),
                      T("默认代理模式：国内网站直连，海外网站走上游代理；本机和局域网地址在任何模式下都直连。",
                        "Default proxy mode: domestic sites connect directly and overseas sites use the upstream proxy; localhost and LAN are always direct.")),
                     (T("全部走上游", "All via upstream"),
                      T("除本机/局域网外的请求都经上游代理；B站 CDN 仍保持直连以避免节点风控。",
                        "All non-local/non-LAN traffic uses the upstream proxy; Bilibili CDNs stay direct to avoid proxy-node risk control.")),
                     (T("仅直连", "Direct only"),
                      T("完全不用上游代理，所有请求按本机网络直连；适合没有海外代理或只抓国内站点时。",
                        "Never uses an upstream proxy; suitable when no overseas proxy is available or only domestic sites are needed.")),
                     (T("保存设置热切换", "Hot apply"),
                      T("自动保存运行中修改代理模式并保存设置时，会自动重启抓流服务并立即切换，不弹出新浏览器窗口。",
                        "Saving a changed proxy mode while auto-save is running restarts the capture service and applies immediately without launching browser windows.")),
                     (T("选择性 TLS 解密", "Selective TLS decrypt"),
                      T("证书固定或敏感域名走直连隧道不解密，其余流量正常抓流；可在「功能开关 → TLS 解密」关闭。",
                        "Pinned/sensitive hosts use direct tunnels without decryption while other traffic is captured; controlled by the TLS decrypt switch.")),
                     (T("TLS 透传规则", "TLS passthrough"),
                      T("高级选项追加透传域名：内置已包含 accounts.google.com、*.apple.com、*.microsoft.com 等；*.domain 含子域名，!host 强制解密，保存后下一次握手生效。",
                        "Advanced options appends passthrough hosts to built-ins such as accounts.google.com, *.apple.com and *.microsoft.com; *.domain includes subdomains, !host forces decryption and changes apply at the next handshake.")),
                     (T("安全证书与网络诊断", "Certificate & diagnostics"),
                      T("安全证书在首次开启自动保存时生成；首页「检查与日志」和「自动保存」页的网页视频运行状态会显示证书、代理连接、端口和浏览器/客户端接入状态。",
                        "The security certificate is generated on first auto-save; Checks & Log and the Web video status on the Auto-save tab show certificate, proxy, port and browser/app connection state.")),
                     (T("卸载软件与证书清理", "Uninstaller & certificate cleanup"),
                      T("便携目录中的独立「卸载软件.exe」（会请求管理员权限）确认后会停止主程序与后台服务、恢复普通联网、按证书指纹移除本软件的 Windows 受信任根证书（发现历史 mitmproxy 证书会单独询问），并可选择是否删除配置/记录/缓存，不会删除已保存的视频。删除数据目录前会检查保存/下载目录、当前目录、软链接与安全标记，不安全或证书删除失败时整个卸载中止并保留软件、证书与数据。",
                        "The standalone Uninstaller.exe in the portable folder (requests administrator rights) stops the app and background services, restores normal networking, removes this app's Windows trusted root certificate by thumbprint (asking separately about legacy mitmproxy certificates) and optionally deletes settings/history/cache without touching saved videos. It preflights save/link folders, the current directory, symlinks and strong data markers, and aborts the whole uninstall while preserving the app, certificate and data if anything is unsafe or certificate removal fails.")),
                 ]),
            _sec("直播录制", "Live recording",
                 "不限时/限时录制、分段、开播监控、断流重试和直播增强。",
                 "Unlimited/timed recording, segmentation, live monitor, recovery and enhancements.",
                 [
                     (T("录制时长", "Recording duration"),
                      T("「不限时」一直录到直播结束（断流或约 2 分钟无新数据时自动封装保存）；「限时录制」可设 1-180 分钟；「不录制」跳过直播流。",
                        "Unlimited records until the stream ends (auto-mux after a drop or about 2 minutes without data); Timed sets 1-180 minutes; Off skips live streams.")),
                     (T("从头下载", "From start"),
                      T("高级选项「直播 → 从头下载」对应 yt-dlp --live-from-start，仅对 yt-dlp 支持的站点和链接下载生效。",
                        "Live → From start maps to yt-dlp --live-from-start for supported sites and link downloads only.")),
                     (T("分段录制", "Segmented recording"),
                      T("高级选项「直播 → 每 N 分钟一段」每录满设定分钟就自动封装保存一段（_part01、_part02…）并继续录下一段，直到直播结束或达到时长上限。",
                        "Live → Every N minutes saves a part (_part01, _part02, …) every N minutes and keeps recording until the stream ends or the duration limit is reached.")),
                     (T("分段自动合并", "Auto-merge segments"),
                      T("「后处理与自动化 → 直播 → 分段自动合并」在分段录制结束后自动合并为完整文件；关闭时保留每段文件。",
                        "Post-processing & automation → Live → Auto-merge segments merges parts into one file after recording; off keeps each part.")),
                     (T("开播监控", "Live monitor"),
                      T("高级选项添加直播间地址到监控名单；开启自动保存后约每分钟检查一次，开播自动录制，结束后冷却，再次开播会重新录制。",
                        "Advanced options keeps a list of live room URLs; while auto-save is on it checks about once a minute, records when live, cools down after ending and re-records on the next stream.")),
                     (T("断流重试", "Retry on drop"),
                      T("「功能开关 → 直播断流重试」在直播分片失败时自动刷新直播源、退避重试，并启用限时/不限时空闲看门狗；关闭后关闭时按普通失败处理。",
                        "Live retry refreshes sources, backs off, retries failed fragments and enables timed/unlimited idle watchdogs; when off failures are handled normally.")),
                     (T("直播失败降档", "Live fallback"),
                      T("首选直播流失败时按备选清晰度或协议自动降档重试；安全模式下最多只尝试 1 个备选流。",
                        "Falls back to alternate live quality or protocol when the preferred stream fails; Safe mode tries at most one alternate.")),
                     (T("记录弹幕 / 聊天", "Record live chat"),
                      T("「后处理与自动化 → 直播 → 记录弹幕/聊天」在录制直播时同步保存弹幕或聊天内容。",
                        "Post-processing & automation → Live → Record live chat saves danmaku/chat alongside the live recording.")),
                     (T("下播后回看", "Replay after stream"),
                      T("直播结束后若主录制失败，可回看/普通下载兜底（受「下播后回看」开关控制）；直播分段会列在「下载记录」页的直播记录下。",
                        "If the main recording fails after the stream ends, replay/regular download fallback is used when enabled; segments are also listed under the live row on the Downloads tab.")),
                     (T("直播与自动保存/监控的关系", "Live & auto-save/monitor"),
                      T("直播录制在后台线程运行，不影响其他视频保存；开播监控使用同一套录制时长与分段设置，录制结果进入「下载记录」任务和桌面通知。",
                        "Live recording runs in a background thread without blocking other saves; the monitor shares duration/segment settings and results go to Downloads tasks and notifications.")),
                 ]),
            _sec("高级选项", "Advanced options",
                 "设置页「高级选项」中的每一项含义（受「高级功能」总开关控制）。",
                 "Every item under Advanced options in Settings (controlled by the Advanced features master switch).",
                 [
                     (T("高级功能", "Advanced features"),
                      T("总开关：关闭后高级选项和下载参数全部按推荐默认值执行，高级选项界面停用；重新打开并保存后恢复自定义值。",
                        "Master switch: when off, advanced options and download params use recommended defaults and the panel is disabled; re-enable and save to restore custom values.")),
                     (T("站点过滤", "Site filter"),
                      T("黑名单跳过或白名单只保存指定站点；域名含子域名匹配，多个用逗号分隔，对自动保存和链接下载都生效。",
                        "Blacklist skips or whitelist keeps only listed sites; domains include subdomains, comma-separated, applying to auto-save and link downloads.")),
                     (T("命名模板", "Filename template"),
                      T("可用占位符：{title} 标题、{id} 视频/任务 ID、{site} 站点、{uploader} 作者、{date} 日期；留空使用默认 {title}_{id}。",
                        "Placeholders: {title}, {id} (video/task ID), {site}, {uploader}, {date}; blank uses the default {title}_{id}.")),
                     (T("音轨语言", "Audio language"),
                      T("首选音轨语言，多个用逗号分隔（如 zh,en）；留空使用站点默认音轨。",
                        "Preferred audio languages, comma-separated (e.g. zh,en); blank uses the site default.")),
                     (T("字幕", "Subtitles"),
                      T("字幕语言（留空不下载）和方式：另存 .srt/.vtt 文件或内嵌进视频（需要 ffmpeg）；也可与后处理字幕选项配合。",
                        "Subtitle languages (blank disables) and mode: sidecar .srt/.vtt or embedded into the video (needs ffmpeg); works with post-processing subtitle options.")),
                     (T("时间段", "Time range"),
                      T("只下载指定区间，如 00:01:00-00:05:00，多段用逗号分隔；只对 yt-dlp 下载生效，需要 ffmpeg。",
                        "Downloads only selected intervals such as 00:01:00-00:05:00, comma-separated; applies to yt-dlp and needs ffmpeg.")),
                     (T("直播（从头下载与分段）", "Live (from start & segments)"),
                      T("「从头下载」对应 yt-dlp --live-from-start；「每 N 分钟一段」每录满自动封装保存 _part01、_part02…，0 表示不分段。",
                        "From start maps to yt-dlp --live-from-start; Every N minutes saves _part01, _part02, … every N minutes, 0 disables segmentation.")),
                     (T("开播监控", "Live monitor"),
                      T("输入直播间/直播页地址加入名单，点「移除」删除选中项；开启自动保存后定时检查并自动录制。",
                        "Add live room/page URLs to the list and Remove to delete selected entries; while auto-save is on it checks and records automatically.")),
                     (T("合集", "Playlist"),
                      T("「下载整个合集」开启后链接指向合集/播放列表时批量下载；「选集」如 1-10 或 1,3 指定集数，留空全部。",
                        "Download whole playlist batches playlist links; Items such as 1-10 or 1,3 selects episodes, blank means all.")),
                     (T("广告关键词", "Ad keywords"),
                      T("URL 命中关键词的 HLS 分片会被当作广告剔除；留空只用内置关键词（/ad/、/ads/、preroll、doubleclick 等），多个逗号分隔。",
                        "HLS segment URLs matching these keywords are treated as ads and removed; blank uses built-ins (/ad/, /ads/, preroll, doubleclick, …), comma-separated.")),
                     (T("TLS 透传", "TLS passthrough"),
                      T("在内置透传规则后追加：*.domain 匹配子域名，!host 强制解密；保存后下一次 TLS 握手生效，无需重启自动保存。",
                        "Appended after built-in passthrough rules: *.domain matches subdomains and !host forces decryption; applies at the next TLS handshake without restarting auto-save.")),
                     (T("HLS 密钥 / IV", "HLS key / IV"),
                      T("直链 m3u8 主通道失败且启用「HLS 手动修复」时，用这里的密钥/IV 解密 AES-128 分片并重封装（不处理 DRM/SAMPLE-AES）；留空自动读取清单内密钥地址。",
                        "When direct m3u8 fails and HLS repair is on, decrypts AES-128 fragments with this key/IV and remuxes (no DRM/SAMPLE-AES); blank reads the key URI from the playlist.")),
                     (T("深度嗅探域名", "Deep-sniff hosts"),
                      T("内置 POC 站点包括西瓜、爱奇艺、腾讯视频、优酷、芒果TV、央视频、France24、腾讯新闻、小红书、微博；追加域名使用 *.domain 子域匹配，!host 排除内置站点，保存后下次页面加载生效。",
                        "Built-in POC hosts include ixigua, iQiyi, Tencent Video, Youku, Mango TV, Yangshipin, France24, Tencent News, Xiaohongshu and Weibo; added hosts use *.domain subdomain matching and !host excludes a built-in site, applying on the next page load.")),
                     (T("识别后", "After detection"),
                      T("自动下载：新识别资源直接入队；手动开始：先在「下载记录」显示为「等待中」，链接下载队列不受影响；保存后对新识别立即生效。",
                        "Auto downloads new candidates directly; Start manually parks new browser/deep-sniff candidates as Waiting in Downloads (link queue unaffected); applies to new detections after saving.")),
                     (T("资源过滤", "Resource filter"),
                      T("允许/屏蔽后缀、MIME 片段、最小/最大 MB、URL 包含/排除正则；只过滤浏览器自动保存/深度嗅探之后新发现的候选，大小未知时不按大小拦截。",
                        "Allowed/blocked extensions, MIME fragments, min/max MB and URL include/exclude regex; only filters new browser/deep-sniff candidates and unknown sizes are not blocked.")),
                     (T("下载参数", "Download params"),
                      T("分片并发、重试次数、超时秒数、退避基数毫秒、分片连接数、最小分片 MB；推荐默认值 6 路 / 重试 7 次 / 30 秒 / 500ms / 3 连接 / 1MB，可点「恢复默认」。",
                        "Fragment concurrency, retries, timeout seconds, backoff base ms, part connections and minimum part MB; defaults are 6 / 7 retries / 30s / 500ms / 3 connections / 1MB, with Reset.")),
                 ]),
            _sec("功能开关详解", "Feature switches",
                 "设置页 29 个开关的逐项说明；默认全部开启，保存后热生效，只影响之后新建的任务。",
                 "Detailed meaning of all 29 switches in Settings; all on by default, applied hot after saving to new tasks only.",
                 [(T(fzh, fen), T(dzh, den)) for _fk, fzh, fen, dzh, den in core.FEATURE_FLAG_HELP]),
            _sec("后处理与预设", "Post-processing & presets",
                 "容器/编码/音频/字幕/封面/元数据/弹幕、成片质检、预设与高级后处理对话框。",
                 "Container/codec/audio/subtitles/cover/metadata/danmaku, output verification, presets and the advanced dialog.",
                 [
                     (T("容器转换", "Container"),
                      T("「后处理与自动化 → 下载后处理 → 容器」可选保持、MP4、MKV、WebM、MOV、MP3、M4A、FLAC、WAV、Opus；容器/编码不兼容时自动调整并给出 warning。",
                        "Post-processing & automation → Post-processing → Container supports Keep, MP4, MKV, WebM, MOV, MP3, M4A, FLAC, WAV and Opus; incompatible combinations are adjusted with a warning.")),
                     (T("仅提取音频", "Audio only"),
                      T("勾选后只保留音频流，配合 MP3/M4A/FLAC/WAV/Opus 容器和音频编码使用，适合音乐/播客。",
                        "Keeps only the audio stream, combined with MP3/M4A/FLAC/WAV/Opus containers and audio codecs for music/podcasts.")),
                     (T("视频编码", "Video codec"),
                      T("支持保持、H.264、H.265、VP9、AV1，以及 NVENC/QSV/AMF 硬件编码（H.264/H.265/AV1）；硬件编码失败时可按设置自动回退 CPU。",
                        "Supports Keep, H.264, H.265, VP9, AV1 and NVENC/QSV/AMF hardware encoders (H.264/H.265/AV1); hardware failures can fall back to CPU.")),
                     (T("音频编码与码率", "Audio codec & bitrate"),
                      T("音频编码可选保持、AAC、MP3、Opus、FLAC、PCM/WAV；码率框填如 192k，留空使用默认。",
                        "Audio codec supports Keep, AAC, MP3, Opus, FLAC and PCM/WAV; bitrate accepts values such as 192k, blank for default.")),
                     (T("硬字幕烧录", "Burn subtitles"),
                      T("把字幕烧进画面（需要 ffmpeg）；适合不支持字幕轨的播放器。",
                        "Burns subtitles into the video image (needs ffmpeg), useful for players without subtitle-track support.")),
                     (T("软字幕混流", "Embed subtitles"),
                      T("把字幕作为可选字幕轨混入容器，不改变画面，可开关关闭字幕。",
                        "Muxes subtitles as a selectable track without changing the picture; can be toggled off in players.")),
                     (T("内嵌封面 / 内嵌元数据", "Embed cover / metadata"),
                      T("「内嵌封面」把封面写入容器；「内嵌元数据」写入标题、作者等标签信息，方便媒体库识别。",
                        "Embed cover writes the cover into the container; Embed metadata writes title/artist tags for media libraries.")),
                     (T("B站弹幕", "Bilibili danmaku"),
                      T("保存 B站视频时一并保存弹幕（XML/ASS 等），与软/硬字幕互不冲突。",
                        "Saves Bilibili danmaku (XML/ASS etc.) with the video, independent of soft/burned subtitles.")),
                     (T("成功后删除源文件", "Remove source after success"),
                      T("后处理成功并通过质检后删除原始下载文件，只保留处理后的成品；失败时保留源文件，默认关闭。",
                        "Deletes the original downloaded file after successful post-processing and verification, keeping only the output; source is kept on failure. Off by default.")),
                     (T("更多后处理", "More post-processing"),
                      T("打开高级后处理四页对话框：48 项选项覆盖 CRF/码率/预设/tune/位深/像素格式/缩放/分辨率/帧率、精确轨道与语言选择、HDR 检测与 tone-mapping、声道/采样率/响度标准化、字幕提取/转换/ASS 样式、章节、元数据、命名模板、截图/缩略图拼图/封面；支持即时校验与取消回滚。",
                        "Opens the four-page advanced dialog: 48 options cover CRF/bitrate/preset/tune/bit depth/pixel format/scale/resolution/fps, exact tracks/languages, HDR detection and tone-mapping, channels/sample rate/loudnorm, subtitle extraction/conversion/ASS style, chapters, metadata, templates, screenshots/contact sheets/cover, with live validation and cancel rollback.")),
                     (T("成片质检", "Output verification"),
                      T("后处理完成后检查流、时长、分辨率和封装完整性；便携版无 ffprobe 时用 ffmpeg -i 与无解码封装校验，失败保留源文件并清理临时文件。",
                        "After post-processing, checks streams, duration, resolution and container integrity; without ffprobe in the portable build it uses ffmpeg -i and a decode-free mux check, keeping source on failure and cleaning temp files.")),
                     (T("预设管理", "Presets"),
                      T("内置 6 个预设（无损/兼容 MP4/移动 720p/音频 MP3/归档 MKV/HEVC 紧凑）并支持保存/删除自定义预设；设置页与预设对话框可套用，CLI/API/MCP 同步支持。",
                        "Six built-in presets (lossless, MP4-compatible, mobile 720p, audio MP3, archive MKV, HEVC compact) plus custom preset save/delete; usable in Settings and the dialog, CLI/API/MCP.")),
                     (T("质检与字幕时间轴", "Verification & subtitle timing"),
                      T("裁剪视频时同步调整字幕时间轴；WebM/MP4/WAV/Opus 等容器约束自动处理；成片不合格时清理临时输出并保留源文件。",
                        "Video trimming shifts subtitle timelines; WebM/MP4/WAV/Opus container constraints are handled automatically; failed outputs are removed while the source is kept.")),
                 ]),
            _sec("账号与自动化", "Accounts & automation",
                 "多账号 Cookie、定时任务、目录监控、批量导入导出、CLI/API/MCP。",
                 "Multi-account cookies, schedules, watched folders, batch import/export, CLI/API/MCP.",
                 [
                     (T("账号 / Cookie 管理", "Accounts / cookies"),
                      T("支持多个账号档案：Cookie、User-Agent、自定义请求头、适用域名和当前启用档案；可在界面或 CLI accounts 管理，档案 Cookie 同名覆盖浏览器采集值。",
                        "Multiple account profiles store cookies, User-Agent, custom headers, domains and the active profile; managed in the GUI or CLI accounts, with profile cookies overriding browser-captured values.")),
                     (T("定时任务", "Schedules"),
                      T("主界面「定时任务」页可新建一次/每天/每周计划，支持启用/停用、删除、列表查看与总开关；到期任务自动加入链接下载队列并透传账号档案，也可用 CLI schedules 管理。",
                        "The Schedules tab creates once/daily/weekly plans with toggle, delete, list view and a master switch; due tasks join the link download queue with account-profile forwarding, also manageable via CLI schedules.")),
                     (T("目录监控", "Watched folders"),
                      T("设置多个监控目录（分号分隔）；启用后放入 .txt/.csv/.url 链接清单会自动导入队列，适合其他软件/脚本投递链接。",
                        "Watch multiple folders separated by semicolons; enabled folders auto-import dropped .txt/.csv/.url link lists into the queue.")),
                     (T("批量导入链接", "Import links"),
                      T("「导入链接…」读取 .csv/.txt/.url 清单并导入链接队列，可容错无表头 CSV/BOM/坏行并导出标准 CSV。",
                        "Import links reads .csv/.txt/.url lists into the queue, tolerating headerless CSV/BOM/bad rows and exporting standard CSV.")),
                     (T("导出记录 CSV", "Export records CSV"),
                      T("设置里的「导出 CSV…」等同「下载记录」页的导出按钮：把当前筛选结果（任务、历史、本地文件和自动保存行）导出为带 UTF-8 BOM 的 CSV，可用 Excel 直接打开；不包含 Cookie 等敏感信息。",
                        "Export CSV in Settings matches the Export CSV button on Downloads: exports the current filtered view (tasks, history, local files and auto-saved rows) as UTF-8 BOM CSV for Excel without cookies or other secrets.")),
                     (T("自动续跑失败任务", "Auto-resume failed tasks"),
                      T("启动时按设定次数重试上次失败任务（0-10 次，默认 3），可配合目录监控与定时任务做长期无人值守。",
                        "Retries previous failed tasks on startup up to a limit (0-10, default 3), useful with watched folders and schedules for unattended runs.")),
                     (T("命令行 CLI", "CLI"),
                      T("vc_cli 支持 version、formats、download、batch、retry-failed、media、accounts、schedules、queue、import-links、export-records、post-presets、serve、mcp；下载命令支持代理、账号档案与全部后处理参数。",
                        "vc_cli supports version, formats, download, batch, retry-failed, media, accounts, schedules, queue, import-links, export-records, post-presets, serve and mcp, with proxy, account profiles and all post-processing flags.")),
                     (T("HTTP API", "HTTP API"),
                      T("本地 HTTP 服务（默认仅监听 127.0.0.1，可配 token）提供 /v1/download、/v1/config、/v1/tasks、/v1/formats、/v1/accounts、/v1/schedules、/v1/queue、/v1/post-presets。无令牌时默认只读，写接口需 `--token`；POST 必须 application/json 并同源，严格拒绝私网/回环下载目标并固定解析 IP；任务记录默认脱敏，仅显式 `reveal=1`（回环或带有效令牌）返回原文。",
                        "The local HTTP service (127.0.0.1 by default, optional token) exposes /v1/download, /v1/config, /v1/tasks, /v1/formats, /v1/accounts, /v1/schedules, /v1/queue and /v1/post-presets. Without a token it is read-only by default and writes require `--token`; POSTs require application/json and same-origin headers, private/loopback download targets are rejected with pinned IP connections, and task records are redacted unless `reveal=1` is explicitly requested on loopback or with a valid token.")),
                     (T("MCP 接入", "MCP"),
                      T("以 MCP stdio 服务器供 AI 客户端接入，工具包括 vcg_version、vcg_formats、vcg_download、vcg_post_presets、vcg_tasks、vcg_accounts、vcg_schedules、vcg_queue、vcg_config。",
                        "Runs an MCP stdio server for AI clients with vcg_version, vcg_formats, vcg_download, vcg_post_presets, vcg_tasks, vcg_accounts, vcg_schedules, vcg_queue and vcg_config.")),
                     (T("代理与账号兼容", "Proxy & profile compatibility"),
                      T("CLI/API/MCP 与 GUI 共用同一配置文件、账号档案和代理策略；非法代理模式、直播时长、后处理选项或未知动作会明确报错而不是静默降级。",
                        "CLI/API/MCP share the GUI config, account profiles and proxy policy; invalid proxy modes, live durations, post-processing options or unknown actions fail loudly instead of silently degrading.")),
                     (T("无人值守组合", "Unattended combo"),
                      T("定时任务 + 目录监控 + 自动续跑 + 全局并发/限速 + 安全模式可组合成长期后台抓取；建议先小批量验证配置再放量。",
                        "Schedules + watched folders + auto-resume + concurrency/rate limits + Safe mode combine for long unattended capture; validate with a small batch first.")),
                 ]),
            _sec("故障排查与边界", "Troubleshooting & boundaries",
                 "常见失败原因、残留文件、兼容边界与合规说明。",
                 "Common failures, leftover files, compatibility boundaries and compliance.",
                 [
                     (T("检查与日志", "Checks & log"),
                      T("首页「检查与日志」显示运行环境、组件、证书、端口、网络、保存目录与实时日志；日志在安全模式会脱敏，反馈问题时附上错误提示和时间。",
                        "Checks & Log on Home shows runtime, components, certificate, port, network, save folders and live log; logs are redacted in Safe mode. Include the error and time when reporting.")),
                     (T("网页视频抓不到", "Web video not captured"),
                      T("确认已开启网页视频自动保存并勾选 Edge/Chrome；如站点在蓝色专用适配之外，尝试开启页面深度嗅探或手动深度嗅探；仍失败时看日志里的站点分类和 HTTP 状态。",
                        "Make sure web auto-save is on and Edge/Chrome is selected; for sites outside blue adapters try page/manual deep sniffing; check site classification and HTTP status in the log.")),
                     (T("链接或站点失败", "Link or site failures"),
                      T("按提示区分未登录、地区限制、反爬、站点改版、网络/代理和提取器问题；先检查账号档案、代理模式和网络，再看是否需要更新站点适配。",
                        "Use the hint to distinguish login, region, anti-bot, site change, network/proxy and extractor issues; check account profiles, proxy mode and connectivity before updating site adapters.")),
                     (T("需要登录或付费 / DRM", "Login, paid or DRM"),
                      T("部分内容需要先在浏览器登录对应账号并配置账号档案；DRM、付费加密和 SAMPLE-AES 按合规边界不处理，视频号仅提示并使用浏览器嗅探/深度嗅探。",
                        "Some content needs sign-in and an account profile; DRM, paid encryption and SAMPLE-AES are intentionally not handled, and Channels only hints and uses browser/deep sniffing.")),
                     (T("代理无网络", "Proxy connectivity"),
                      T("确认代理模式（智能分流/全部走上游/仅直连）、上游代理是否可用和是否需要 TLS 透传；本机/局域网始终直连，修改代理保存后会热重启抓流服务。",
                        "Check the proxy mode (Smart split / All via upstream / Direct only), upstream availability and TLS passthrough needs; localhost/LAN stay direct and proxy changes hot-restart capture.")),
                     (T("半成品 .part 文件", "Partial .part files"),
                      T("下载中的 .part 是临时文件，用于断点续传；不要在任务运行中打开或删除。启动时只清理程序内部临时目录残留，保存目录里的 .part 可能属于未完成任务。",
                        "Active .part files are temporary and used for resume; do not open or delete them during a task. Startup only cleans app internal temp leftovers; .part files in the save folder may belong to unfinished tasks.")),
                     (T("磁盘、路径与权限", "Disk, paths & permissions"),
                      T("确保保存目录存在且可写、磁盘空间足够；Windows 路径过长或文件被播放器占用会导致改名失败，关闭占用程序后重试或重开任务。",
                        "Ensure the save folder exists, is writable and has free space; long Windows paths or files held by players can block renames—close them and retry or restart the task.")),
                     (T("切换设置后行为未变", "Settings not applied"),
                      T("多数设置需点下方「保存设置」后生效，且只影响之后的新任务；代理/抓取模式等保存后会自动重启服务，正在运行的任务可能保留旧参数直到结束。",
                        "Most settings apply after Save settings and only affect new tasks; proxy/capture-mode changes hot-restart the service while already-running tasks may keep old parameters until finished.")),
                     (T("语言与界面", "Language & UI"),
                      T("设置页切换简体中文/English 并保存后立即重建界面；帮助页顶部可按关键词搜索全部功能和设置说明。",
                        "Choose Simplified Chinese/English in Settings and save to rebuild the UI immediately; search at the top of Help filters all feature and setting descriptions.")),
                     (T("合规与边界", "Compliance & boundaries"),
                      T("本项目仅限个人学习、研究与备份，严禁商业使用；请遵守所在地法律法规和平台协议，不绕过 DRM/付费墙，尊重著作权。",
                        "This project is for personal study, research and backup only and is strictly non-commercial; follow local laws and platform terms, never bypass DRM/paywalls, and respect copyright.")),
                 ]),
        ]

        self._help_rows = []
        self._help_cards = []
        for idx, (stitle, sdesc, items) in enumerate(sections):
            card = QFrame()
            card.setObjectName("card")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(18, 10, 18, 10)
            cl.setSpacing(6)
            st = QLabel(stitle)
            st.setObjectName("secTitle")
            cl.addWidget(st)
            if sdesc:
                sd = QLabel(sdesc)
                sd.setObjectName("helpSectionDesc")
                sd.setWordWrap(True)
                sd.setTextFormat(Qt.PlainText)
                cl.addWidget(sd)
            grid = QGridLayout()
            grid.setContentsMargins(0, 2, 0, 0)
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(5)
            grid.setColumnStretch(0, 0)
            grid.setColumnStretch(1, 1)
            card_rows = []
            for ridx, (name, desc) in enumerate(items):
                row = QWidget()
                rl = QHBoxLayout(row)
                rl.setContentsMargins(0, 0, 0, 0)
                rl.setSpacing(12)
                nl = QLabel(name)
                nl.setObjectName("helpName")
                nl.setMinimumWidth(170)
                nl.setMaximumWidth(210)
                nl.setAlignment(Qt.AlignTop | Qt.AlignLeft)
                nl.setWordWrap(True)
                dl = QLabel(desc)
                dl.setObjectName("helpText")
                dl.setWordWrap(True)
                dl.setTextFormat(Qt.PlainText)
                dl.setAlignment(Qt.AlignTop | Qt.AlignLeft)
                dl.setTextInteractionFlags(Qt.TextSelectableByMouse)
                rl.addWidget(nl, 0, Qt.AlignTop)
                rl.addWidget(dl, 1)
                grid.addWidget(row, ridx, 0, 1, 2)
                key = (str(stitle) + " " + str(name) + " " + str(desc)).lower()
                self._help_rows.append((row, key))
                card_rows.append((row, key))
            cl.addLayout(grid)
            vl.addWidget(card)
            self._help_cards.append((card, card_rows))

        total = len(self._help_rows)

        def _apply_filter(q):
            tokens = [t for t in (q or "").strip().lower().split() if t]
            shown = 0
            for card, rows in self._help_cards:
                card_shown = 0
                for row, key in rows:
                    ok = all(tok in key for tok in tokens)
                    row.setVisible(ok)
                    if ok:
                        shown += 1
                        card_shown += 1
                card.setVisible(card_shown > 0)
            self.lbl_help_count.setText(TF("显示 {n} / {total} 项", "Showing {n} / {total}", n=shown, total=total))

        self._apply_help_filter = _apply_filter
        self.edt_help_search.textChanged.connect(_apply_filter)
        _apply_filter("")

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
        lbl_a1.setWordWrap(True)
        lbl_a2 = QLabel("GitHub: " + core.APP_GITHUB + "  ·  Email: " + core.APP_AUTHOR_EMAIL)
        lbl_a2.setObjectName("hint")
        lbl_a2.setWordWrap(True)
        lbl_a2.setTextInteractionFlags(Qt.TextSelectableByMouse)
        avcol.addWidget(lbl_a1)
        avcol.addWidget(lbl_a2)
        al.addLayout(avcol, 1)
        gh_url = core.APP_GITHUB
        al.addWidget(self._btn(T("关注 GitHub（@666906）", "Follow @666906 on GitHub"),
                               lambda: QDesktopServices.openUrl(QUrl(gh_url)), kind="green", bold=True))
        vl.addWidget(author)
        self.lbl_help_foot = QLabel(TF("v{ver} {ed}  ·  全部功能说明以当前版本为准；设置项名称与设置页一致。",
                                       "v{ver} {ed}  ·  This guide matches the current version; setting names follow Settings.",
                                       ver=getattr(core, "APP_VERSION", ""),
                                       ed=T(getattr(core, "APP_EDITION_ZH", ""),
                                            getattr(core, "APP_EDITION_EN", ""))))
        self.lbl_help_foot.setObjectName("hint")
        self.lbl_help_foot.setWordWrap(True)
        vl.addWidget(self.lbl_help_foot)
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
        self.edt_douyin_exe.setPlaceholderText("douyin.exe")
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
        t2b = QLabel(T("B站客户端", "Bilibili app"))
        t2b.setObjectName("secTitle")
        g2b.addWidget(t2b, 0, 0, 1, 2)
        g2b.addWidget(QLabel(T("客户端程序位置", "App path")), 1, 0)
        row_bl = QHBoxLayout()
        row_bl.setSpacing(8)
        self.edt_bili_exe = QLineEdit()
        self.edt_bili_exe.setPlaceholderText("哔哩哔哩.exe")
        row_bl.addWidget(self.edt_bili_exe, 1)
        row_bl.addWidget(self._btn(T("自动识别", "Auto-detect"), self.auto_detect_bili_now, kind="green", bold=True))
        row_bl.addWidget(self._btn(T("更改程序…", "Change app…"), lambda: self._browse_bili_exe_into(), kind="outline"))
        g2b.addLayout(row_bl, 1, 1)
        self.lbl_bili_auto_status = QLabel("")
        self.lbl_bili_auto_status.setWordWrap(True)
        g2b.addWidget(self.lbl_bili_auto_status, 2, 1)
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
        pf.addStretch(1)
        g3.addLayout(pf, 1, 1)

        g3.addWidget(QLabel(T("视频画质", "Video quality")), 2, 0)
        _quality_box = QWidget()
        _qb = QVBoxLayout(_quality_box)
        _qb.setContentsMargins(0, 0, 0, 0)
        _qb.setSpacing(4)
        self.cmb_fmt = QComboBox()
        self.cmb_fmt.addItems([T("优先原画", "Prefer original"), T("最佳画质", "Best quality")])
        self.cmb_fmt.setCurrentIndex(0 if self.cfg.get("link_format", "h264") == "h264" else 1)
        self.cmb_fmt.setFixedWidth(340)
        _qb.addWidget(self.cmb_fmt, 0, Qt.AlignLeft)
        _ql_row = QHBoxLayout()
        _ql_row.setContentsMargins(0, 0, 0, 0)
        _ql_row.setSpacing(8)
        _ql_row.addWidget(QLabel(T("清晰度上限", "Max resolution")))
        self.cmb_quality = QComboBox()
        for _val, _zh, _en in (
            ("best", "自动", "Auto"),
            ("2160", "2160p", "2160p"),
            ("1440", "1440p", "1440p"),
            ("1080", "1080p", "1080p"),
            ("720", "720p", "720p"),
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
            ("h264", "H.264", "H.264"),
            ("h265", "H.265", "H.265"),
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
        self.edt_custom_format.setPlaceholderText(T("自定义格式，如 bv*[height<=1080]+ba/b", "Custom format, e.g. bv*[height<=1080]+ba/b"))
        self.edt_custom_format.setMaximumWidth(520)
        self.edt_custom_format.setToolTip(T("yt-dlp -f 参数", "yt-dlp -f"))
        _qb.addWidget(self.edt_custom_format, 0, Qt.AlignLeft)
        g3.addWidget(_quality_box, 2, 1)

        g3.addWidget(QLabel(T("抓取模式", "Capture mode")), 3, 0)
        mode_box = QWidget()
        mb = QVBoxLayout(mode_box)
        mb.setContentsMargins(0, 0, 0, 0)
        mb.setSpacing(2)
        self.cmb_mode = QComboBox()
        self.cmb_mode.addItems([T("普通模式", "Normal"), T("安全模式", "Safe")])
        self.cmb_mode.setCurrentIndex(1 if core._norm_capture_mode(self.cfg.get("capture_mode", "normal")) == "safe" else 0)
        self.cmb_mode.setFixedWidth(340)
        mb.addWidget(self.cmb_mode, 0, Qt.AlignLeft)
        g3.addWidget(mode_box, 3, 1)

        g3.addWidget(QLabel(T("网络代理", "Proxy mode")), 4, 0)
        proxy_box = QWidget()
        pxb = QVBoxLayout(proxy_box)
        pxb.setContentsMargins(0, 0, 0, 0)
        pxb.setSpacing(2)
        self.cmb_proxy_mode = QComboBox()
        for _val, _zh, _en in (
            ("smart", "智能分流", "Smart split"),
            ("upstream", "全部走上游", "All via upstream"),
            ("direct", "仅直连", "Direct only"),
        ):
            self.cmb_proxy_mode.addItem(T(_zh, _en), _val)
        try:
            _pmi = max(0, self.cmb_proxy_mode.findData(core._norm_proxy_mode(self.cfg.get("proxy_mode", "smart"))))
        except Exception:
            _pmi = 0
        self.cmb_proxy_mode.setCurrentIndex(_pmi)
        self.cmb_proxy_mode.setFixedWidth(520)
        pxb.addWidget(self.cmb_proxy_mode, 0, Qt.AlignLeft)
        g3.addWidget(proxy_box, 4, 1)

        g3.addWidget(QLabel(T("直播流录制", "Live recording")), 5, 0)
        live_box = QWidget()
        lb = QVBoxLayout(live_box)
        lb.setContentsMargins(0, 0, 0, 0)
        lb.setSpacing(2)
        self.cmb_live = QComboBox()
        live_choices = [(-1, T("不限时", "Unlimited")),
                        (-2, T("限时录制", "Timed")),
                        (0, T("不录制", "Off"))]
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

        g3.addWidget(live_box, 5, 1)

        self.chk_replace_old = QCheckBox(T("清晰度升级时替换旧视频", "Replace old video on quality upgrade"))
        self.chk_watchdog = QCheckBox(T("异常时自动恢复网络", "Auto-recover network on error"))
        self.chk_clip = QCheckBox(T("识别剪贴板抖音链接", "Detect Douyin links in clipboard"))
        self.chk_restore = QCheckBox(T("退出时停止并恢复网络", "Stop and restore network on exit"))
        self.chk_close_douyin = QCheckBox(T("退出时关闭抖音", "Close Douyin on exit"))
        self.chk_replace_old.setChecked(bool(self.cfg.get("replace_old_on_upgrade", True)))
        self.chk_watchdog.setChecked(bool(self.cfg.get("use_watchdog", True)))
        self.chk_clip.setChecked(bool(self.cfg.get("clipboard_watch", True)))
        self.chk_restore.setChecked(bool(self.cfg.get("restore_on_exit", True)))
        self.chk_close_douyin.setChecked(bool(self.cfg.get("close_douyin_on_exit", True)))
        r = 6
        for chk in (self.chk_replace_old, self.chk_watchdog, self.chk_clip, self.chk_restore, self.chk_close_douyin):
            g3.addWidget(chk, r, 0, 1, 2)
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
        t4 = QLabel(T("功能开关", "Switches"))
        t4.setObjectName("secTitle")
        g4.addWidget(t4, 0, 0, 1, 2)
        g4.setColumnStretch(0, 1)
        g4.setColumnStretch(1, 1)
        self._flag_checks = {}
        _cur_flags = core.feature_flags_from_cfg(self.cfg)
        _flag_rows = [(fk, T(fzh, fen)) for fk, fzh, fen, _dzh, _den in core.FEATURE_FLAG_HELP]
        _rr = 0
        for _fk, _flabel in _flag_rows:
            _chk = QCheckBox(_flabel)
            _chk.setChecked(bool(_cur_flags.get(_fk, True)))
            g4.addWidget(_chk, 1 + _rr // 2, _rr % 2, Qt.AlignLeft)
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
        t5 = QLabel(T("高级选项", "Advanced options"))
        t5.setObjectName("secTitle")
        self.lbl_adv_title = t5
        g5.addWidget(t5, 0, 0, 1, 2)

        # 站点黑白名单
        g5.addWidget(QLabel(T("站点过滤", "Site filter")), 1, 0, Qt.AlignTop)
        row_sf = QVBoxLayout()
        row_sf.setSpacing(4)
        _sf_row = QHBoxLayout()
        _sf_row.setSpacing(8)
        self.cmb_site_filter = QComboBox()
        self.cmb_site_filter.addItem(T("不限", "All sites"), "off")
        self.cmb_site_filter.addItem(T("黑名单", "Blacklist"), "blacklist")
        self.cmb_site_filter.addItem(T("白名单", "Whitelist"), "whitelist")
        self.cmb_site_filter.setFixedWidth(300)
        _cur_sfm = core._norm_site_filter_mode(self.cfg.get("site_filter_mode", "off"))
        self.cmb_site_filter.setCurrentIndex(max(0, self.cmb_site_filter.findData(_cur_sfm)))
        _sf_row.addWidget(self.cmb_site_filter)
        self.edt_site_list = QLineEdit(", ".join(core.normalize_site_list(self.cfg.get("site_filter_list"))))
        self.edt_site_list.setPlaceholderText(T("域名或站点名，逗号分隔", "Domains or site names, comma separated"))
        _sf_row.addWidget(self.edt_site_list, 1)
        row_sf.addLayout(_sf_row)
        g5.addLayout(row_sf, 1, 1)

        # 命名模板
        g5.addWidget(QLabel(T("命名模板", "Filename template")), 2, 0, Qt.AlignTop)
        _nt_row = QVBoxLayout()
        _nt_row.setSpacing(4)
        self.edt_filename_template = QLineEdit(str(self.cfg.get("filename_template", "") or ""))
        self.edt_filename_template.setPlaceholderText(T("留空默认：{title}_{id}", "Default: {title}_{id}"))
        _nt_row.addWidget(self.edt_filename_template)
        g5.addLayout(_nt_row, 2, 1)

        # 音轨语言
        g5.addWidget(QLabel(T("音轨语言", "Audio language")), 3, 0, Qt.AlignTop)
        self.edt_audio_langs = QLineEdit(str(self.cfg.get("audio_langs", "") or ""))
        self.edt_audio_langs.setPlaceholderText(T("如 zh,en（留空默认）", "e.g. zh,en"))
        self.edt_audio_langs.setMaximumWidth(320)
        g5.addWidget(self.edt_audio_langs, 3, 1, Qt.AlignLeft)

        # 字幕
        g5.addWidget(QLabel(T("字幕", "Subtitles")), 4, 0, Qt.AlignTop)
        _sub_row = QHBoxLayout()
        _sub_row.setSpacing(8)
        self.edt_subtitle_langs = QLineEdit(str(self.cfg.get("subtitle_langs", "") or ""))
        self.edt_subtitle_langs.setPlaceholderText(T("如 zh,en（留空不下载）", "e.g. zh,en"))
        self.edt_subtitle_langs.setMaximumWidth(320)
        _sub_row.addWidget(self.edt_subtitle_langs)
        self.cmb_subtitle_mode = QComboBox()
        self.cmb_subtitle_mode.addItem(T("另存文件", "Sidecar file"), "sidecar")
        self.cmb_subtitle_mode.addItem(T("内嵌", "Embed"), "embed")
        self.cmb_subtitle_mode.setCurrentIndex(0 if core._norm_subtitle_mode(self.cfg.get("subtitle_mode", "sidecar")) == "sidecar" else 1)
        _sub_row.addWidget(self.cmb_subtitle_mode)
        _sub_row.addStretch(1)
        g5.addLayout(_sub_row, 4, 1)

        # 时间段下载
        g5.addWidget(QLabel(T("时间段", "Time range")), 5, 0, Qt.AlignTop)
        _sec_col = QVBoxLayout()
        _sec_col.setSpacing(4)
        self.edt_download_sections = QLineEdit(str(self.cfg.get("download_sections", "") or ""))
        self.edt_download_sections.setPlaceholderText(T("如 00:01:00-00:05:00", "e.g. 00:01:00-00:05:00"))
        self.edt_download_sections.setMaximumWidth(420)
        _sec_col.addWidget(self.edt_download_sections)
        g5.addLayout(_sec_col, 5, 1)

        # 直播选项
        g5.addWidget(QLabel(T("直播", "Live")), 6, 0, Qt.AlignTop)
        _live_col = QVBoxLayout()
        _live_col.setSpacing(4)
        self.chk_live_from_start = QCheckBox(T("从头下载", "From start"))
        self.chk_live_from_start.setChecked(bool(self.cfg.get("live_from_start", False)))
        _live_col.addWidget(self.chk_live_from_start)
        _seg_row = QHBoxLayout()
        _seg_row.setSpacing(8)
        _seg_row.addWidget(QLabel(T("每", "Every")))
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
        _seg_row.addWidget(QLabel(T("分钟一段（0 不分段）", "min per part (0 = off)")))
        _seg_row.addStretch(1)
        _live_col.addLayout(_seg_row)
        g5.addLayout(_live_col, 6, 1)

        # 开播监控
        g5.addWidget(QLabel(T("开播监控", "Live monitor")), 7, 0, Qt.AlignTop)
        _mw_col = QVBoxLayout()
        _mw_col.setSpacing(4)
        _mw_row = QHBoxLayout()
        _mw_row.setSpacing(8)
        self.edt_live_watch_url = QLineEdit()
        self.edt_live_watch_url.setPlaceholderText(T("直播间地址", "Live room URL"))
        _mw_row.addWidget(self.edt_live_watch_url, 1)
        _mw_row.addWidget(self._btn(T("加入监控", "Add"), self.add_live_watch_now, kind="outline"))
        _mw_row.addWidget(self._btn(T("移除", "Remove"), self.remove_live_watch_selected, kind="outline"))
        _mw_col.addLayout(_mw_row)
        self.lst_live_watch = QListWidget()
        self.lst_live_watch.setMaximumHeight(90)
        _mw_col.addWidget(self.lst_live_watch)
        g5.addLayout(_mw_col, 7, 1)

        # 合集批量下载
        g5.addWidget(QLabel(T("合集", "Playlist")), 8, 0, Qt.AlignTop)
        _pl_col = QVBoxLayout()
        _pl_col.setSpacing(4)
        self.chk_link_playlist = QCheckBox(T("下载整个合集", "Download whole playlist"))
        self.chk_link_playlist.setChecked(bool(self.cfg.get("link_playlist", False)))
        _pl_col.addWidget(self.chk_link_playlist)
        _pl_row = QHBoxLayout()
        _pl_row.setSpacing(8)
        _pl_row.addWidget(QLabel(T("选集", "Items")))
        self.edt_link_playlist_items = QLineEdit(str(self.cfg.get("link_playlist_items", "") or ""))
        self.edt_link_playlist_items.setPlaceholderText(T("如 1-10 或 1,3", "e.g. 1-10 or 1,3"))
        self.edt_link_playlist_items.setMaximumWidth(220)
        _pl_row.addWidget(self.edt_link_playlist_items)
        _pl_row.addStretch(1)
        _pl_col.addLayout(_pl_row)
        g5.addLayout(_pl_col, 8, 1)

        # 广告分片关键词
        g5.addWidget(QLabel(T("广告关键词", "Ad keywords")), 9, 0, Qt.AlignTop)
        _ad_col = QVBoxLayout()
        _ad_col.setSpacing(4)
        self.edt_ad_keywords = QLineEdit(str(self.cfg.get("ad_filter_keywords", "") or ""))
        self.edt_ad_keywords.setPlaceholderText(T("逗号分隔（留空用内置）", "Comma separated"))
        _ad_col.addWidget(self.edt_ad_keywords)
        g5.addLayout(_ad_col, 9, 1)

        # 选择性 TLS 透传规则（v4.6.0）
        g5.addWidget(QLabel(T("TLS 透传", "TLS passthrough")), 10, 0, Qt.AlignTop)
        _tls_col = QVBoxLayout()
        _tls_col.setSpacing(4)
        self.edt_tls_passthrough = QLineEdit(str(self.cfg.get("tls_passthrough", "") or ""))
        self.edt_tls_passthrough.setPlaceholderText(T("域名，逗号分隔；!host 强制解密", "Hosts, comma separated; !host decrypts"))
        _tls_col.addWidget(self.edt_tls_passthrough)
        g5.addLayout(_tls_col, 10, 1)

        # HLS 手动修复密钥与 IV（v4.6.0）
        g5.addWidget(QLabel(T("HLS 密钥 / IV", "HLS key / IV")), 11, 0, Qt.AlignTop)
        _hls_col = QVBoxLayout()
        _hls_col.setSpacing(4)
        _hls_row = QHBoxLayout()
        _hls_row.setSpacing(8)
        self.edt_hls_key = QLineEdit(str(self.cfg.get("hls_custom_key", "") or ""))
        self.edt_hls_key.setPlaceholderText(T("密钥（Hex / Base64）", "Key (Hex / Base64)"))
        self.edt_hls_key.setEchoMode(QLineEdit.Password)
        _hls_row.addWidget(self.edt_hls_key, 3)
        self.edt_hls_iv = QLineEdit(str(self.cfg.get("hls_custom_iv", "") or ""))
        self.edt_hls_iv.setPlaceholderText(T("IV（可选）", "IV (optional)"))
        _hls_row.addWidget(self.edt_hls_iv, 2)
        _hls_col.addLayout(_hls_row)
        g5.addLayout(_hls_col, 11, 1)

        # 页面级深度嗅探白名单（v4.7.0）
        g5.addWidget(QLabel(T("深度嗅探域名", "Deep-sniff hosts")), 12, 0, Qt.AlignTop)
        _ds_col = QVBoxLayout()
        _ds_col.setSpacing(4)
        self.edt_deep_sniff = QLineEdit(str(self.cfg.get("deep_sniff_hosts", "") or ""))
        self.edt_deep_sniff.setPlaceholderText(T("留空用内置列表；!host 排除", "Empty = built-in; !host excludes"))
        _ds_col.addWidget(self.edt_deep_sniff)
        g5.addLayout(_ds_col, 12, 1)

        # 嗅探入队模式（v4.8.0）
        g5.addWidget(QLabel(T("识别后", "After detection")), 13, 0, Qt.AlignTop)
        _sq_col = QVBoxLayout()
        _sq_col.setSpacing(4)
        self.cmb_sniff_queue = QComboBox()
        self.cmb_sniff_queue.addItem(T("自动下载", "Download automatically"), "auto")
        self.cmb_sniff_queue.addItem(T("手动开始", "Start manually"), "manual")
        _sq_mode = core._norm_sniff_queue_mode(self.cfg.get("sniff_queue_mode", "auto"))
        self.cmb_sniff_queue.setCurrentIndex(max(0, self.cmb_sniff_queue.findData(_sq_mode)))
        self.cmb_sniff_queue.setFixedWidth(520)
        _sq_col.addWidget(self.cmb_sniff_queue)
        g5.addLayout(_sq_col, 13, 1)

        # 资源过滤规则（v4.8.0）
        g5.addWidget(QLabel(T("资源过滤", "Resource filter")), 14, 0, Qt.AlignTop)
        _rf_col = QVBoxLayout()
        _rf_col.setSpacing(4)
        _rf_row1 = QHBoxLayout()
        _rf_row1.setSpacing(8)
        self.edt_cap_ext_allow = QLineEdit(str(self.cfg.get("capture_ext_allow", "") or ""))
        self.edt_cap_ext_allow.setPlaceholderText(T("允许后缀，如 mp4,m3u8", "Allowed ext, e.g. mp4,m3u8"))
        self.edt_cap_ext_block = QLineEdit(str(self.cfg.get("capture_ext_block", "") or ""))
        self.edt_cap_ext_block.setPlaceholderText(T("屏蔽后缀", "Blocked ext"))
        _rf_row1.addWidget(self.edt_cap_ext_allow, 1)
        _rf_row1.addWidget(self.edt_cap_ext_block, 1)
        _rf_col.addLayout(_rf_row1)
        _rf_row2 = QHBoxLayout()
        _rf_row2.setSpacing(8)
        self.edt_cap_mime_allow = QLineEdit(str(self.cfg.get("capture_mime_allow", "") or ""))
        self.edt_cap_mime_allow.setPlaceholderText(T("MIME，如 video/", "MIME, e.g. video/"))
        _rf_row2.addWidget(self.edt_cap_mime_allow, 1)
        _rf_row2.addWidget(QLabel(T("最小 MB", "Min MB")))
        self.spn_cap_size_min = QDoubleSpinBox()
        self.spn_cap_size_min.setRange(0, 1024 * 1024)
        self.spn_cap_size_min.setDecimals(1)
        self.spn_cap_size_min.setSpecialValueText(T("不限", "No limit"))
        try:
            self.spn_cap_size_min.setValue(float(self.cfg.get("capture_size_min_mb", 0) or 0))
        except Exception:
            self.spn_cap_size_min.setValue(0)
        _rf_row2.addWidget(self.spn_cap_size_min)
        _rf_row2.addWidget(QLabel(T("最大 MB", "Max MB")))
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
        self.edt_cap_url_include.setPlaceholderText(T("包含正则", "Include regex"))
        self.edt_cap_url_exclude = QLineEdit(str(self.cfg.get("capture_url_exclude", "") or ""))
        self.edt_cap_url_exclude.setPlaceholderText(T("排除正则", "Exclude regex"))
        _rf_row3.addWidget(self.edt_cap_url_include, 1)
        _rf_row3.addWidget(self.edt_cap_url_exclude, 1)
        _rf_col.addLayout(_rf_row3)
        g5.addLayout(_rf_col, 14, 1)

        # 下载器推荐参数（v4.9.0，参数取值启发自猫抓 / res-downloader / N_m3u8DL-RE）
        g5.addWidget(QLabel(T("下载参数", "Download params")), 15, 0, Qt.AlignTop)
        _dp_col = QVBoxLayout()
        _dp_col.setSpacing(4)
        _dp_grid = QGridLayout()
        _dp_grid.setContentsMargins(0, 0, 0, 0)
        _dp_grid.setHorizontalSpacing(8)
        _dp_grid.setVerticalSpacing(4)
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
        for _idx, (_attr, _key, _lab, _suf) in enumerate(_dl_specs):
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
            _r, _c = divmod(_idx, 3)
            _dp_grid.addWidget(QLabel(_lab), _r, _c * 2)
            _dp_grid.addWidget(_spn, _r, _c * 2 + 1)
        _btn_dp_reset = self._btn(T("恢复默认", "Reset"), self.reset_recommended_params, kind="outline")
        _dp_grid.addWidget(_btn_dp_reset, 2, 0, 1, 2, Qt.AlignLeft)
        _dp_grid.setColumnStretch(6, 1)
        _dp_col.addLayout(_dp_grid)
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
        t6 = QLabel(T("后处理与自动化", "Post-processing & automation"))
        t6.setObjectName("secTitle")
        g6.addWidget(t6, 0, 0, 1, 2)

        g6.addWidget(QLabel(T("限速 / 并发", "Rate / concurrency")), 1, 0)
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
        self.chk_auto_resume_failed = QCheckBox(T("续跑失败任务", "Resume failed tasks"))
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
        _row_pp = QGridLayout()
        _row_pp.setContentsMargins(0, 0, 0, 0)
        _row_pp.setHorizontalSpacing(8)
        _row_pp.setVerticalSpacing(4)
        self.cmb_post_container = QComboBox()
        self.cmb_post_container.addItem(T("保持", "Keep"), "keep")
        self.cmb_post_container.addItem("MP4", "mp4")
        self.cmb_post_container.addItem("MKV", "mkv")
        self.cmb_post_container.addItem("WebM", "webm")
        self.cmb_post_container.addItem("MOV", "mov")
        self.cmb_post_container.addItem("MP3", "mp3")
        self.cmb_post_container.addItem("M4A", "m4a")
        self.cmb_post_container.addItem("FLAC", "flac")
        self.cmb_post_container.addItem("WAV", "wav")
        self.cmb_post_container.addItem("Opus", "opus")
        try:
            self.cmb_post_container.setCurrentIndex(max(0, self.cmb_post_container.findData(str(self.cfg.get("post_container") or "keep"))))
        except Exception:
            pass
        _row_pp.addWidget(QLabel(T("容器", "Container")), 0, 0)
        _row_pp.addWidget(self.cmb_post_container, 0, 1)
        self.chk_post_audio_only = QCheckBox(T("仅提取音频", "Audio only"))
        self.chk_post_audio_only.setChecked(bool(self.cfg.get("post_audio_only")))
        _row_pp.addWidget(self.chk_post_audio_only, 0, 2)
        self.cmb_post_vcodec = QComboBox()
        self.cmb_post_vcodec.addItem(T("保持", "Keep"), "keep")
        self.cmb_post_vcodec.addItem("H.264", "h264")
        self.cmb_post_vcodec.addItem("H.265", "h265")
        self.cmb_post_vcodec.addItem("VP9", "vp9")
        self.cmb_post_vcodec.addItem("AV1", "av1")
        self.cmb_post_vcodec.addItem("H.264 (NVENC)", "h264_nvenc")
        self.cmb_post_vcodec.addItem("H.264 (QSV)", "h264_qsv")
        self.cmb_post_vcodec.addItem("H.264 (AMF)", "h264_amf")
        self.cmb_post_vcodec.addItem("H.265 (NVENC)", "hevc_nvenc")
        self.cmb_post_vcodec.addItem("H.265 (QSV)", "hevc_qsv")
        self.cmb_post_vcodec.addItem("H.265 (AMF)", "hevc_amf")
        self.cmb_post_vcodec.addItem("AV1 (NVENC)", "av1_nvenc")
        self.cmb_post_vcodec.addItem("AV1 (QSV)", "av1_qsv")
        self.cmb_post_vcodec.addItem("AV1 (AMF)", "av1_amf")
        try:
            self.cmb_post_vcodec.setCurrentIndex(max(0, self.cmb_post_vcodec.findData(str(self.cfg.get("post_video_codec") or "keep"))))
        except Exception:
            pass
        _row_pp.addWidget(QLabel(T("视频编码", "Video codec")), 1, 0)
        _row_pp.addWidget(self.cmb_post_vcodec, 1, 1)
        self.cmb_post_acodec = QComboBox()
        self.cmb_post_acodec.addItem(T("保持", "Keep"), "keep")
        self.cmb_post_acodec.addItem("AAC", "aac")
        self.cmb_post_acodec.addItem("MP3", "mp3")
        self.cmb_post_acodec.addItem("Opus", "opus")
        self.cmb_post_acodec.addItem("FLAC", "flac")
        self.cmb_post_acodec.addItem("PCM/WAV", "pcm")
        try:
            self.cmb_post_acodec.setCurrentIndex(max(0, self.cmb_post_acodec.findData(str(self.cfg.get("post_audio_codec") or "keep"))))
        except Exception:
            pass
        _row_pp.addWidget(QLabel(T("音频编码", "Audio codec")), 2, 0)
        _row_pp.addWidget(self.cmb_post_acodec, 2, 1)
        self.edt_post_abitrate = QLineEdit(str(self.cfg.get("post_audio_bitrate") or ""))
        self.edt_post_abitrate.setPlaceholderText(T("如 192k", "e.g. 192k"))
        self.edt_post_abitrate.setFixedWidth(130)
        _row_pp.addWidget(QLabel(T("音频码率", "Audio bitrate")), 2, 2)
        _row_pp.addWidget(self.edt_post_abitrate, 2, 3)
        try:
            self._pp_adv_values = core._norm_postprocess_cfg(dict(self.cfg or {}))
        except Exception:
            self._pp_adv_values = {}
        self.btn_pp_advanced = QPushButton(T("更多后处理…", "More…"))
        self.btn_pp_advanced.clicked.connect(self.open_pp_advanced_dialog)
        _row_pp.addWidget(self.btn_pp_advanced, 0, 3, Qt.AlignLeft)
        _row_pp.setColumnStretch(4, 1)
        g6.addLayout(_row_pp, 2, 1)

        g6.addWidget(QLabel(T("字幕 / 封面", "Subtitles / cover")), 3, 0)
        _row_pp2 = QGridLayout()
        _row_pp2.setContentsMargins(0, 0, 0, 0)
        _row_pp2.setHorizontalSpacing(12)
        _row_pp2.setVerticalSpacing(4)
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
        for _idx, _w in enumerate((
                self.chk_burn_subtitles, self.chk_embed_subtitles, self.chk_embed_cover,
                self.chk_embed_metadata, self.chk_bili_danmaku, self.chk_remove_source)):
            _r, _c = divmod(_idx, 3)
            _row_pp2.addWidget(_w, _r, _c)
        _row_pp2.setColumnStretch(3, 1)
        g6.addLayout(_row_pp2, 3, 1)

        g6.addWidget(QLabel(T("直播", "Live")), 4, 0)
        _row_lv = QHBoxLayout()
        _row_lv.setSpacing(10)
        self.chk_live_merge_segments = QCheckBox(T("分段自动合并", "Auto-merge segments"))
        self.chk_live_merge_segments.setChecked(bool(self.cfg.get("live_merge_segments", True)))
        self.chk_live_record_chat = QCheckBox(T("记录弹幕/聊天", "Record live chat"))
        self.chk_live_record_chat.setChecked(bool(self.cfg.get("live_record_chat", True)))
        self.chk_live_replay_fallback = QCheckBox(T("下播后回看", "Replay after stream"))
        self.chk_live_replay_fallback.setChecked(bool(self.cfg.get("live_replay_fallback", True)))
        for _w in (self.chk_live_merge_segments, self.chk_live_record_chat, self.chk_live_replay_fallback):
            _row_lv.addWidget(_w)
        _row_lv.addStretch(1)
        g6.addLayout(_row_lv, 4, 1)

        g6.addWidget(QLabel(T("目录监控", "Watched folders")), 5, 0)
        _row_w = QHBoxLayout()
        _row_w.setSpacing(8)
        self.chk_watch_enabled = QCheckBox(T("启用", "Enable"))
        self.chk_watch_enabled.setChecked(bool(self.cfg.get("watch_enabled")))
        _row_w.addWidget(self.chk_watch_enabled)
        self.edt_watch_dirs = QLineEdit("; ".join(core._norm_watch_dirs(self.cfg.get("watch_dirs") or "")))
        self.edt_watch_dirs.setPlaceholderText(T("多个目录用 ; 分隔", "Folders separated by ;"))
        _row_w.addWidget(self.edt_watch_dirs, 1)
        g6.addLayout(_row_w, 5, 1)

        g6.addWidget(QLabel(T("账号与导入", "Accounts & import")), 6, 0)
        _row_auto = QHBoxLayout()
        _row_auto.setSpacing(8)
        _row_auto.addWidget(self._btn(T("账号 / Cookie…", "Accounts / cookies…"), self.open_accounts_dialog, kind="outline"))
        _row_auto.addWidget(self._btn(T("导入链接…", "Import links…"), self.import_link_list_dialog, kind="outline"))
        _row_auto.addWidget(self._btn(T("导出 CSV…", "Export CSV…"), self.export_records_dialog, kind="outline"))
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
            self.lbl_auto_status.setText(T("○ 未识别抖音程序", "○ Douyin app not found"))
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
            self.lbl_bili_auto_status.setText(T("○ 未识别 B站客户端", "○ Bilibili app not found"))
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
        try:
            self.refresh_downloads(force=True)
        except Exception:
            pass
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
                    t.setText(T("高级选项", "Advanced options"))
                    t.setStyleSheet("")
                else:
                    t.setText(T("高级选项（已停用）", "Advanced options (off)"))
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

    def open_pp_advanced_dialog(self):
        """v5.2.0 高级后处理设置 / 预设管理对话框。"""
        try:
            import postprocess as pp
        except Exception as exc:
            QMessageBox.warning(self, T("后处理不可用", "Post-processing unavailable"), str(exc))
            return
        from PySide6.QtWidgets import QInputDialog
        base = dict(getattr(self, "_pp_adv_values", {}) or {})
        try:
            base = core._norm_postprocess_cfg(base)
        except Exception:
            pass
        dlg = QDialog(self)
        dlg.setWindowTitle(T("高级后处理", "Advanced post-processing"))
        dlg.resize(920, 700)
        root = QVBoxLayout(dlg)
        top = QHBoxLayout()
        top.addWidget(QLabel(T("预设", "Preset")))
        cmb_preset = QComboBox()
        cmb_preset.setObjectName("pp_preset_combo")
        cmb_preset.setMinimumWidth(220)
        top.addWidget(cmb_preset)
        btn_apply = QPushButton(T("应用", "Apply"))
        btn_save = QPushButton(T("另存为…", "Save as…"))
        btn_del = QPushButton(T("删除", "Delete"))
        btn_reset = QPushButton(T("重置本页默认", "Reset defaults"))
        btn_apply.setObjectName("pp_btn_apply")
        btn_save.setObjectName("pp_btn_save")
        btn_del.setObjectName("pp_btn_delete")
        btn_reset.setObjectName("pp_btn_reset")
        for _b in (btn_apply, btn_save, btn_del, btn_reset):
            top.addWidget(_b)
        top.addStretch(1)
        root.addLayout(top)
        tabs = QTabWidget()
        root.addWidget(tabs, 1)
        widgets = {}

        def _new_tab(title):
            w = QWidget()
            lay = QGridLayout(w)
            lay.setContentsMargins(12, 12, 12, 12)
            lay.setHorizontalSpacing(10)
            lay.setVerticalSpacing(8)
            lay.setColumnStretch(1, 1)
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            sc.setFrameShape(QFrame.NoFrame)
            sc.setWidget(w)
            tabs.addTab(sc, title)
            return lay

        def _line(lay, row, label, key, placeholder=""):
            ed = QLineEdit(str(base.get(key, "") if base.get(key, "") is not None else ""))
            ed.setObjectName("pp_" + key)
            ed.setPlaceholderText(placeholder)
            lay.addWidget(QLabel(label), row, 0)
            lay.addWidget(ed, row, 1)
            widgets[key] = ("line", ed)
            return ed

        def _combo(lay, row, label, key, items, editable=False):
            cb = QComboBox()
            cb.setObjectName("pp_" + key)
            for lab, data in items:
                cb.addItem(lab, data)
            if editable:
                cb.setEditable(True)
            val = base.get(key, "")
            sv = "" if val is None else str(val)
            found = -1
            for i in range(cb.count()):
                if str(cb.itemData(i)) == sv:
                    found = i
                    break
            if found >= 0:
                cb.setCurrentIndex(found)
            elif editable:
                cb.setCurrentText(sv)
            lay.addWidget(QLabel(label), row, 0)
            lay.addWidget(cb, row, 1)
            widgets[key] = ("editcombo" if editable else "combo", cb)
            return cb

        def _chk(lay, row, label, key):
            ck = QCheckBox(label)
            ck.setObjectName("pp_" + key)
            ck.setChecked(bool(base.get(key)))
            lay.addWidget(ck, row, 0, 1, 2)
            widgets[key] = ("chk", ck)
            return ck

        # ---- 轨道 / 字幕 ----
        lay = _new_tab(T("轨道 / 字幕", "Tracks / subtitles"))
        r = 0
        _line(lay, r, T("视频轨索引（0 起）", "Video track index (0-based)"), "post_video_track", "0"); r += 1
        _line(lay, r, T("音频轨（auto/0/all）", "Audio track (auto/0/all)"), "post_audio_track", "auto"); r += 1
        _line(lay, r, T("音频语言", "Audio language"), "post_audio_lang", "zh"); r += 1
        _chk(lay, r, T("保留全部音轨", "Keep all audio tracks"), "post_keep_all_audio"); r += 1
        _line(lay, r, T("字幕轨", "Subtitle tracks"), "post_subtitle_tracks", "auto"); r += 1
        _line(lay, r, T("字幕语言", "Subtitle language"), "post_subtitle_lang", "zh"); r += 1
        _line(lay, r, T("提取字幕轨（off/all/0,1）", "Extract subtitle tracks"), "post_subtitle_extract", "off"); r += 1
        _combo(lay, r, T("外挂字幕转换", "Convert sidecar subtitles"), "post_subtitle_convert",
               [(T("不转换", "No conversion"), ""), ("SRT", "srt"), ("ASS", "ass"), ("VTT", "vtt")]); r += 1
        _line(lay, r, T("ASS 样式", "ASS style"), "post_subtitle_style",
              "FontName=Microsoft YaHei,FontSize=18"); r += 1
        lay.setRowStretch(r, 1)

        # ---- 视频 / 画质 ----
        lay = _new_tab(T("视频 / 画质", "Video / quality"))
        r = 0
        _combo(lay, r, T("码率控制", "Rate control"), "post_quality_mode",
               [("CRF 恒定质量", "crf"), (T("目标码率", "Target bitrate"), "bitrate")]); r += 1
        _line(lay, r, "CRF", "post_video_crf", "18-28，留空自动"); r += 1
        _line(lay, r, T("视频码率（如 4000k）", "Video bitrate"), "post_video_bitrate", "4000k"); r += 1
        presets = list(getattr(pp, "VIDEO_PRESETS", ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow")))
        preset_items = [(x, x) for x in presets] + [(x, x) for x in ("p1", "p2", "p3", "p4", "p5", "p6", "p7") if x not in presets]
        _combo(lay, r, T("编码预设", "Encoder preset"), "post_video_preset", preset_items, editable=True); r += 1
        _combo(lay, r, "Tune", "post_video_tune",
               [(T("默认", "Default"), ""), ("film", "film"), ("animation", "animation"), ("grain", "grain"),
                ("stillimage", "stillimage"), ("zerolatency", "zerolatency"), ("fastdecode", "fastdecode")]); r += 1
        _combo(lay, r, T("位深", "Bit depth"), "post_bit_depth",
               [("自动", "auto"), ("8-bit", "8"), ("10-bit", "10")]); r += 1
        _combo(lay, r, "像素格式", "post_pix_fmt",
               [("自动", "auto"), ("yuv420p", "yuv420p"), ("yuv420p10le", "yuv420p10le"),
                ("yuv422p10le", "yuv422p10le"), ("yuv444p", "yuv444p"), ("yuv444p10le", "yuv444p10le")]); r += 1
        _line(lay, r, T("分辨率", "Resolution"), "post_resolution", "original"); r += 1
        _line(lay, r, "FPS（auto/30/23.976）", "post_fps", "auto"); r += 1
        _line(lay, r, T("开始时间", "Start time"), "post_start_time", "00:00:00"); r += 1
        _line(lay, r, T("结束时间", "End time"), "post_end_time", ""); r += 1
        _combo(lay, r, T("HDR 处理", "HDR mode"), "post_hdr_mode",
               [("自动", "auto"), (T("保留 HDR", "Preserve HDR"), "preserve"),
                (T("色调映射到 SDR", "Tone-map to SDR"), "tonemap_sdr")]); r += 1
        _combo(lay, r, "Tone-map", "post_tonemap",
               [("hable", "hable"), ("mobius", "mobius"), ("reinhard", "reinhard"),
                ("linear", "linear"), ("clip", "clip")]); r += 1
        _chk(lay, r, T("硬件编码失败回退 CPU", "Fallback to CPU"), "post_hardware_fallback"); r += 1
        lay.setRowStretch(r, 1)

        # ---- 音频 ----
        lay = _new_tab(T("音频", "Audio"))
        r = 0
        _combo(lay, r, T("声道", "Channels"), "post_audio_channels",
               [("自动", "auto"), ("mono", "mono"), ("stereo", "stereo")]); r += 1
        _line(lay, r, T("采样率", "Sample rate"), "post_audio_sample_rate", "auto"); r += 1
        _chk(lay, r, T("响度标准化", "Loudness normalization"), "post_loudnorm"); r += 1
        _line(lay, r, "loudnorm I（目标 LUFS）", "post_loudnorm_i", "-16"); r += 1
        _line(lay, r, "loudnorm TP（真峰值 dB）", "post_loudnorm_tp", "-1.5"); r += 1
        _line(lay, r, "loudnorm LRA", "post_loudnorm_lra", "11"); r += 1
        lay.setRowStretch(r, 1)

        # ---- 附加 / 命名 / 质检 ----
        lay = _new_tab(T("附加 / 命名 / 质检", "Extras / naming / verify"))
        r = 0
        spn_shots = QSpinBox()
        spn_shots.setObjectName("pp_post_screenshots")
        spn_shots.setRange(0, 50)
        try:
            spn_shots.setValue(max(0, min(50, int(base.get("post_screenshots") or 0))))
        except Exception:
            spn_shots.setValue(0)
        lay.addWidget(QLabel(T("截图数量（0 关闭）", "Screenshots (0 off)")), r, 0)
        lay.addWidget(spn_shots, r, 1); widgets["post_screenshots"] = ("spin", spn_shots); r += 1
        _chk(lay, r, T("缩略图拼图", "Contact sheet"), "post_contact_sheet"); r += 1
        _chk(lay, r, T("提取封面图", "Extract cover image"), "post_extract_cover"); r += 1
        _chk(lay, r, T("保留章节信息", "Keep chapters"), "post_keep_chapters"); r += 1
        chap_row = QWidget()
        chap_lay = QHBoxLayout(chap_row); chap_lay.setContentsMargins(0, 0, 0, 0)
        ed_chap = QLineEdit(str(base.get("post_chapters_file") or ""))
        ed_chap.setObjectName("pp_post_chapters_file")
        ed_chap.setPlaceholderText("chapters.json / FFMETADATA")
        btn_chap = QPushButton(T("浏览…", "Browse…"))
        chap_lay.addWidget(ed_chap, 1); chap_lay.addWidget(btn_chap)
        lay.addWidget(QLabel(T("章节文件", "Chapters file")), r, 0)
        lay.addWidget(chap_row, r, 1)
        widgets["post_chapters_file"] = ("line", ed_chap); r += 1

        def _pick_chapters():
            path, _ = QFileDialog.getOpenFileName(self, T("选择章节文件", "Select chapters file"), "", "Chapters (*.json *.txt *.ffmeta);;All files (*.*)")
            if path:
                ed_chap.setText(path)
        btn_chap.clicked.connect(_pick_chapters)

        lay.addWidget(QLabel(T("元数据覆盖（JSON）", "Metadata override (JSON)")), r, 0, Qt.AlignTop)
        ed_meta = QPlainTextEdit()
        ed_meta.setObjectName("pp_post_metadata_override")
        ed_meta.setFixedHeight(90)
        _mo = base.get("post_metadata_override")
        if isinstance(_mo, dict) and _mo:
            ed_meta.setPlainText(json.dumps(_mo, ensure_ascii=False, indent=2))
        elif isinstance(_mo, str):
            ed_meta.setPlainText(_mo)
        lay.addWidget(ed_meta, r, 1); widgets["post_metadata_override"] = ("text", ed_meta); r += 1
        _line(lay, r, T("命名模板", "Output template"), "post_output_template",
              "{title}_{height}p_{vcodec}"); r += 1
        _chk(lay, r, T("成片质检", "Verify output"), "post_verify"); r += 1
        lay.setRowStretch(r, 1)

        # 默认值 / 预设辅助
        def _fill_widgets(cfg_map):
            for key, (kind, w) in widgets.items():
                val = cfg_map.get(key)
                if kind == "line":
                    w.setText("" if val is None else str(val))
                elif kind == "combo":
                    sv = "" if val is None else str(val)
                    idx = -1
                    for i in range(w.count()):
                        if str(w.itemData(i)) == sv:
                            idx = i; break
                    if idx >= 0:
                        w.setCurrentIndex(idx)
                elif kind == "editcombo":
                    w.setCurrentText("" if val is None else str(val))
                elif kind == "chk":
                    w.setChecked(bool(val))
                elif kind == "spin":
                    try:
                        w.setValue(max(0, min(50, int(val or 0))))
                    except Exception:
                        w.setValue(0)
                elif kind == "text":
                    if isinstance(val, dict):
                        w.setPlainText(json.dumps(val, ensure_ascii=False, indent=2) if val else "")
                    else:
                        w.setPlainText("" if val is None else str(val))

        def _collect():
            out = {}
            for key, (kind, w) in widgets.items():
                if kind == "line":
                    out[key] = w.text().strip()
                elif kind == "combo":
                    out[key] = w.currentData()
                elif kind == "editcombo":
                    out[key] = w.currentText().strip()
                elif kind == "chk":
                    out[key] = bool(w.isChecked())
                elif kind == "spin":
                    out[key] = int(w.value())
                elif kind == "text":
                    out[key] = w.toPlainText().strip()
            return out

        def _sel_combo(cb, val, fallback=0):
            sv = str(val or "")
            for i in range(cb.count()):
                if str(cb.itemData(i)) == sv:
                    cb.setCurrentIndex(i)
                    return
            cb.setCurrentIndex(fallback)

        def _basic_snapshot():
            return {
                "post_container": (self.cmb_post_container.currentData() if hasattr(self, "cmb_post_container") else None),
                "post_audio_only": (bool(self.chk_post_audio_only.isChecked()) if hasattr(self, "chk_post_audio_only") else None),
                "post_video_codec": (self.cmb_post_vcodec.currentData() if hasattr(self, "cmb_post_vcodec") else None),
                "post_audio_codec": (self.cmb_post_acodec.currentData() if hasattr(self, "cmb_post_acodec") else None),
                "post_audio_bitrate": (self.edt_post_abitrate.text() if hasattr(self, "edt_post_abitrate") else None),
                "burn_subtitles": (bool(self.chk_burn_subtitles.isChecked()) if hasattr(self, "chk_burn_subtitles") else None),
                "embed_subtitles": (bool(self.chk_embed_subtitles.isChecked()) if hasattr(self, "chk_embed_subtitles") else None),
                "embed_cover": (bool(self.chk_embed_cover.isChecked()) if hasattr(self, "chk_embed_cover") else None),
                "embed_metadata": (bool(self.chk_embed_metadata.isChecked()) if hasattr(self, "chk_embed_metadata") else None),
                "bili_danmaku": (bool(self.chk_bili_danmaku.isChecked()) if hasattr(self, "chk_bili_danmaku") else None),
                "remove_source": (bool(self.chk_remove_source.isChecked()) if hasattr(self, "chk_remove_source") else None),
            }

        def _apply_to_main_basic(cfg_upd):
            try:
                if hasattr(self, "cmb_post_container"):
                    _sel_combo(self.cmb_post_container, cfg_upd.get("post_container"), 0)
                if hasattr(self, "chk_post_audio_only"):
                    self.chk_post_audio_only.setChecked(bool(cfg_upd.get("post_audio_only")))
                if hasattr(self, "cmb_post_vcodec"):
                    _sel_combo(self.cmb_post_vcodec, cfg_upd.get("post_video_codec"), 0)
                if hasattr(self, "cmb_post_acodec"):
                    _sel_combo(self.cmb_post_acodec, cfg_upd.get("post_audio_codec"), 0)
                if hasattr(self, "edt_post_abitrate"):
                    self.edt_post_abitrate.setText(str(cfg_upd.get("post_audio_bitrate") or ""))
                if hasattr(self, "chk_burn_subtitles"):
                    self.chk_burn_subtitles.setChecked(bool(cfg_upd.get("burn_subtitles")))
                if hasattr(self, "chk_embed_subtitles"):
                    self.chk_embed_subtitles.setChecked(bool(cfg_upd.get("embed_subtitles")))
                if hasattr(self, "chk_embed_cover"):
                    self.chk_embed_cover.setChecked(bool(cfg_upd.get("embed_cover")))
                if hasattr(self, "chk_embed_metadata"):
                    self.chk_embed_metadata.setChecked(bool(cfg_upd.get("embed_metadata")))
                if hasattr(self, "chk_bili_danmaku"):
                    self.chk_bili_danmaku.setChecked(bool(cfg_upd.get("bili_danmaku")))
                if hasattr(self, "chk_remove_source"):
                    self.chk_remove_source.setChecked(bool(cfg_upd.get("remove_source")))
            except Exception:
                pass

        def _restore_main_basic(snap):
            try:
                if snap.get("post_container") is not None and hasattr(self, "cmb_post_container"):
                    _sel_combo(self.cmb_post_container, snap.get("post_container"), 0)
                for key, attr in (("post_audio_only", "chk_post_audio_only"),
                                  ("burn_subtitles", "chk_burn_subtitles"),
                                  ("embed_subtitles", "chk_embed_subtitles"),
                                  ("embed_cover", "chk_embed_cover"),
                                  ("embed_metadata", "chk_embed_metadata"),
                                  ("bili_danmaku", "chk_bili_danmaku"),
                                  ("remove_source", "chk_remove_source")):
                    if snap.get(key) is not None and hasattr(self, attr):
                        getattr(self, attr).setChecked(bool(snap.get(key)))
                if snap.get("post_video_codec") is not None and hasattr(self, "cmb_post_vcodec"):
                    _sel_combo(self.cmb_post_vcodec, snap.get("post_video_codec"), 0)
                if snap.get("post_audio_codec") is not None and hasattr(self, "cmb_post_acodec"):
                    _sel_combo(self.cmb_post_acodec, snap.get("post_audio_codec"), 0)
                if snap.get("post_audio_bitrate") is not None and hasattr(self, "edt_post_abitrate"):
                    self.edt_post_abitrate.setText(str(snap.get("post_audio_bitrate")))
            except Exception:
                pass

        def _preset_names():
            try:
                raw = pp.list_presets()
            except Exception:
                return []
            if isinstance(raw, dict):
                return [{"name": k, "builtin": bool((v or {}).get("builtin"))} for k, v in raw.items()]
            if isinstance(raw, (list, tuple)):
                return list(raw)
            return []

        def _refresh_presets(select_name=None):
            cmb_preset.clear()
            for item in _preset_names():
                name = item.get("name") if isinstance(item, dict) else str(item)
                builtin = bool(item.get("builtin")) if isinstance(item, dict) else False
                if not name:
                    continue
                label = (T("内置: ", "Built-in: ") if builtin else T("自定义: ", "Custom: ")) + name
                cmb_preset.addItem(label, name)
            if select_name:
                _sel_combo(cmb_preset, select_name, 0)

        def _on_apply():
            name = cmb_preset.currentData()
            if not name:
                return
            preset = pp.get_preset(name)
            if not preset:
                QMessageBox.warning(dlg, T("预设不存在", "Preset not found"), str(name))
                return
            cfg_upd = pp.config_from_options(preset)
            _fill_widgets(cfg_upd)
            _apply_to_main_basic(cfg_upd)

        def _on_save_as():
            # 保存自定义预设时带上设置页主界面的 11 个基础项（容器/编码/字幕勾选等），
            # 与内置预设保持同样完整的字段，套用时可完整还原。
            vals = dict(base)
            vals.update(_collect())
            opt_preview = pp.options_from_config(vals)
            errs_v = pp.validate_options(opt_preview)
            if errs_v:
                QMessageBox.warning(dlg, T("参数有误", "Invalid options"), "\n".join("· " + e for e in errs_v))
                return
            name, ok = QInputDialog.getText(dlg, T("保存预设", "Save preset"), T("预设名称（不能与内置重名，不能覆盖内置）", "Preset name"))
            if not ok or not str(name or "").strip():
                return
            try:
                saved = pp.save_preset(str(name).strip(), opt_preview)
            except Exception as exc:
                QMessageBox.warning(dlg, T("保存失败", "Save failed"), str(exc))
                return
            if not saved:
                QMessageBox.warning(dlg, T("保存失败", "Save failed"), T("无法保存（内置预设不可覆盖，或名称非法）", "Could not save (built-in name or invalid name)"))
                return
            _refresh_presets(str(name).strip())

        def _on_delete():
            name = cmb_preset.currentData()
            if not name:
                return
            try:
                ok = pp.delete_preset(name)
            except Exception as exc:
                QMessageBox.warning(dlg, T("删除失败", "Delete failed"), str(exc))
                return
            if not ok:
                QMessageBox.warning(dlg, T("无法删除", "Cannot delete"), T("内置预设不可删除", "Built-in presets cannot be deleted"))
                return
            _refresh_presets()

        def _on_reset():
            dflt = pp.config_from_options(pp.DEFAULT_POST_OPTIONS)
            _fill_widgets(dflt)

        btn_apply.clicked.connect(_on_apply)
        btn_save.clicked.connect(_on_save_as)
        btn_del.clicked.connect(_on_delete)
        btn_reset.clicked.connect(_on_reset)
        _refresh_presets()

        bottom = QHBoxLayout()
        lbl_hint = QLabel("")
        lbl_hint.setWordWrap(True)
        bottom.addWidget(lbl_hint, 1)
        btn_ok = QPushButton(T("确定", "OK"))
        btn_cancel = QPushButton(T("取消", "Cancel"))
        btn_ok.setObjectName("pp_btn_ok")
        btn_cancel.setObjectName("pp_btn_cancel")
        bottom.addWidget(btn_cancel)
        bottom.addWidget(btn_ok)
        root.addLayout(bottom)

        def _on_ok():
            vals = _collect()
            opt_preview = pp.options_from_config(vals)
            errs_v = pp.validate_options(opt_preview)
            if errs_v:
                QMessageBox.warning(dlg, T("参数有误", "Invalid options"), "\n".join("· " + e for e in errs_v))
                return
            # 只写入高级字段；11 个基础项仍以设置页主控件为准（套用预设时已同步到主控件）
            _basic_guard = {
                "post_container", "post_audio_only", "post_video_codec", "post_audio_codec",
                "post_audio_bitrate", "burn_subtitles", "embed_subtitles", "embed_cover",
                "embed_metadata", "bili_danmaku", "remove_source", "post_remove_source",
            }
            new_state = dict(base)
            norm_vals = core._norm_postprocess_cfg(vals) if hasattr(core, "_norm_postprocess_cfg") else vals
            for _k, _v in dict(norm_vals or {}).items():
                if _k in _basic_guard:
                    continue
                new_state[_k] = _v
            self._pp_adv_values = new_state
            dlg.accept()

        btn_ok.clicked.connect(_on_ok)
        btn_cancel.clicked.connect(dlg.reject)
        _snap_basic = _basic_snapshot()
        _dlg_res = dlg.exec()
        if _dlg_res != QDialog.Accepted:
            # 点“应用”预设会即时改主界面的基础控件；取消对话框必须回滚，
            # 否则用户点了取消但主界面已被悄悄改动。
            _restore_main_basic(_snap_basic)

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
            if core.queue_paused():
                added = self._enqueue_link_urls(urls, pump=False, priority_by_url=prio)
                if added:
                    self.set_msg(TF("保存队列已暂停：已导入 {n} 条链接到等待队列，点「继续保存队列」后开始下载",
                                    "Save queue is paused: imported {n} link(s) into the waiting queue. Click \"Resume queue\" to start.",
                                    n=added), ok=True)
            else:
                self._enqueue_link_urls(urls, priority_by_url=prio)
                self.set_msg(TF("已从清单导入 {n} 条链接并加入队列", "{n} link(s) imported and queued", n=len(urls)), ok=True)
        except Exception:
            pass

    def export_records_dialog(self):
        """导出统一下载记录当前筛选结果（与「下载记录」页的导出 CSV 按钮一致）。"""
        return self.export_hub_csv()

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
            "burn_subtitles": (
                # 勾选时保留已有的显式字幕路径（可能来自 API/CLI/配置文件），只有原本为空/auto 才写 auto；
                # 以前统一写布尔 True 会把用户配置的字幕文件路径悄悄覆盖成“自动查找”。
                (lambda _cur: (_cur if (_cur.strip() and _cur.strip().lower() != "auto") else "auto"))(
                    str(self.cfg.get("burn_subtitles") or "").strip())
                if self.chk_burn_subtitles.isChecked() else ""
            ) if hasattr(self, "chk_burn_subtitles") else self.cfg.get("burn_subtitles", ""),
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
        # v5.2.0：合并高级后处理对话框状态（基础控件已覆盖的 11 个旧字段不重复写入）
        _pp_basic_keys = {
            "post_container", "post_audio_only", "post_video_codec", "post_audio_codec",
            "post_audio_bitrate", "burn_subtitles", "embed_subtitles", "embed_cover",
            "embed_metadata", "bili_danmaku", "remove_source", "post_remove_source",
        }
        for _pk, _pv in dict(getattr(self, "_pp_adv_values", {}) or {}).items():
            if _pk not in _pp_basic_keys:
                raw[_pk] = _pv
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
        # 同步 remove_source 旧别名：old_cfg 里的 post_remove_source 是上一次保存的值，
        # 不同步时 save_config 的 options_from_config 会优先用旧别名，主界面勾选改动被悄悄吞掉。
        new_cfg["post_remove_source"] = bool(new_cfg.get("remove_source", False))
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
        try:
            self._pp_adv_values = core._norm_postprocess_cfg(new_cfg)
        except Exception:
            pass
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
        if not raw["douyin_exe"] and bool(new_cfg.get("douyin_capture", True)):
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
                self.set_msg(T("设置已保存，但尚未识别到抖音或哔哩哔哩客户端：请到「设置」点「自动识别」，或在「自动保存」页勾选浏览器。",
                               "Settings saved, but neither Douyin nor the Bilibili app was detected: click \"Auto-detect\" in Settings or select a browser on the Auto-save tab."), ok=False)
        else:
            self.lbl_set_msg.setStyleSheet("color: #00a870;")
            self.lbl_set_msg.setText(TF("✔ 设置已保存（{t}）", "✔ Settings saved ({t})", t=time.strftime("%H:%M:%S")))
        self._update_browser_labels()
        self.lbl_dl_dir.setText(TF("保存到：{p}", "Save to: {p}", p=self.cfg['link_dir']))
        try:
            self.refresh_downloads(force=True)
        except Exception:
            pass

        running = core.snapshot(old_cfg)["running"]
        hard_keys = ("save_dir", "port", "use_watchdog", "douyin_exe", "bili_exe",
                     "browser_capture", "browser_edge", "browser_chrome", "browser_auto_reopen",
                     "client_auto_reopen", "douyin_capture", "bili_capture", "capture_mode", "proxy_mode")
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
        if running and not core.has_capture_target(new_cfg):
            self.set_msg(T("当前设置下已没有可用的自动保存目标，正在停止自动保存…",
                           "No usable auto-save target remains in the current settings; stopping auto-save…"),
                         ok=True)

            def stop_job(log):
                return core.stop_capture(old_cfg, log, close_douyin_on_exit=False)

            self._run_busy(T("正在停止自动保存…", "Stopping auto-save…"), stop_job,
                           after_ok=self._reconcile_worker_tasks_after_stop)
        elif running and need_restart:
            self.set_msg(T("设置已保存，正在按新设置重新启动自动保存…", "Settings saved; restarting auto-save with the new settings…"), ok=True)

            def restart_job(log):
                # 新设置启动失败并回滚旧服务时，连同磁盘配置与界面一起回滚到 old_cfg
                return self._restart_capture_job(old_cfg, new_cfg, log)

            self._run_busy(T("正在应用新设置…", "Applying new settings…"), restart_job)
        elif running and need_worker_reload:
            self.set_msg(T("设置已保存，正在应用新的保存任务选项…", "Settings saved; applying new save-worker options…"), ok=True)

            def reload_worker_job(log):
                # 与自动恢复/停止共用一把锁：切换保存选项时不会与在途恢复线程互相拉起/误杀
                with core._CAPTURE_WORKER_LOCK:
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
        # 客户端/网页视频的开关与重启方式属于首页两张独立卡片，各自有保存按钮；
        # 「恢复默认设置」只重置本页设置字段，不再跨页改动首页勾选状态，避免未保存的默认值串栏或显示/配置不一致。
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
            lines = [T("（暂无记录）", "(No records yet)")]
        text = "\n".join(lines[-120:])
        self._last_log_text = text
        b_text = ("\n".join(lines[-100:]) if lines and not (len(lines) == 1 and lines[0] == T("（暂无记录）", "(No records yet)")) else
                  T("（暂无记录）", "(No records yet)"))
        if hasattr(self, "txt_browser_log") and self.txt_browser_log.toPlainText() != b_text:
            sb = self.txt_browser_log.verticalScrollBar()
            self.txt_browser_log.setPlainText(b_text)
            sb.setValue(sb.maximum())
        if self.diag_dialog is not None and self.diag_dialog.isVisible():
            self.diag_dialog.set_log_text(text)

    def _run_busy(self, label, fn, quiet=False, after_ok=None):
        if self.busy:
            return False
        self.busy = True
        self._busy_quiet = bool(quiet)
        self._busy_after_ok = after_ok if callable(after_ok) else None
        # 任何会启停/切换自动保存的忙碌操作开始，都让在途的旧自动恢复结果失效
        self._capture_epoch = int(getattr(self, "_capture_epoch", 0) or 0) + 1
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
                self._on_hub_thumb(data)
                return
            if kind == "link_cover":
                self._on_link_cover(data)
                return
            if kind == "hub_cover":
                self._on_hub_cover(data)
                return
            if kind == "link_lists_done":
                self._on_link_lists_done(data)
                return
            if kind == "auto_schedules_done":
                self._auto_schedules_done(data)
                return
            if kind == "worker_recover_done":
                self._on_worker_recover_done(data)
                return
            if kind == "link_precheck_done":
                try:
                    _item, _err = data
                except Exception:
                    _item, _err = None, "url validation error: invalid precheck result"
                self._apply_link_precheck_result(_item, _err)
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
                after_ok = self._busy_after_ok
                self._busy_after_ok = None
                rollback_cfg = self._pending_cfg_rollback
                self._pending_cfg_rollback = None
                if rollback_cfg is not None:
                    # 新设置失败且旧服务已恢复运行：界面、内存配置与磁盘配置必须一起回到旧设置
                    self.cfg = dict(rollback_cfg)
                    try:
                        self._rebuild_ui_for_language()
                    except Exception:
                        try:
                            self._load_browser_options_to_ui()
                            self._load_client_reopen_to_ui()
                        except Exception:
                            pass
                if ok:
                    self.set_msg("✔ " + msg, ok=True)
                    # 用户操作成功后解除旧恢复失败冷却，后续真正的 worker 失联可重新自动恢复
                    self._worker_recover_notice = False
                    self._worker_missing_since = 0.0
                    self._worker_recover_last = 0.0
                    if callable(after_ok):
                        try:
                            after_ok()
                        except Exception:
                            pass
                    if getattr(self, "_hub_worker_actions_after_recover", None):
                        try:
                            _alive, _run = self._hub_worker_snapshot()
                            if _alive and _run:
                                _replay_fn = getattr(self, "_replay_worker_actions_after_recover", None)
                                if callable(_replay_fn):
                                    _replay_fn()
                                else:
                                    MainWindow._replay_worker_actions_after_recover(self)
                        except Exception:
                            pass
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
                try:
                    self.refresh_downloads(force=True)
                except Exception:
                    pass
                # 忙碌结束立即推动链接队列，不必再等 15 秒 _auto_tick
                if not getattr(self, "_closing", False):
                    try:
                        _kick_link_pump(self)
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
                    self.lbl_dl.setStyleSheet("color:%s;" % _status_color("active"))
                    act = getattr(self, "_link_active", None) or {}
                    if not (act.get("_remove_intent") or act.get("_pause_intent")):
                        self._task_upsert_safe(act.get("task_id") or "", status="downloading",
                                               progress=max(1.0, min(99.0, pct)), updated=time.time(),
                                               run_id=act.get("run_id") or "")
                    try:
                        self._refresh_link_media_statuses()
                    except Exception:
                        pass
            elif kind == "dl_done":
                job, ok, msg, path = data
                if job != self.dl_job:
                    return
                self.dl_running = False
                act = getattr(self, "_link_active", None) or {}
                tid = act.get("task_id") or ""
                now = time.time()
                arid = act.get("run_id") or ""
                if act.get("_remove_intent"):
                    # 用户已移除/清空任务：停止后台线程后静默收尾，不写回任务库、不弹旧反馈、不转暂挂、不复活幽灵行；
                    # 然后按队列模式继续后续（若还有）未移除任务，_link_pump 会处理暂停/忙碌门禁。
                    try:
                        self.btn_dl.setEnabled(True)
                        self.btn_dl_cancel.setEnabled(False)
                    except Exception:
                        pass
                    try:
                        self._link_active = None
                        self._update_link_queue_ui()
                        self._refresh_link_media_statuses()
                    except Exception:
                        pass
                    try:
                        if not core.queue_paused() and not getattr(self, "busy", False):
                            self._link_pump()
                    except Exception:
                        pass
                    return
                pause_intent = bool(act.get("_pause_intent"))
                _msg_s = str(msg or "").strip()
                _was_cancelled = bool(
                    (self.dl_cancel is not None and self.dl_cancel.is_set())
                    or _msg_s in ("已取消", "Cancelled", "Canceled", "已取消下载")
                    or _msg_s.startswith(("已取消", "Cancelled", "Canceled")))
                if ok:
                    self._task_upsert_safe(tid, status="saved", progress=100, file=str(path or ""),
                                           title=os.path.basename(str(path or "")) or (act.get("url") or ""),
                                           bytes=(os.path.getsize(path) if path and os.path.isfile(path) else 0),
                                           finished=now, updated=now, err="", why="", detail="下载完成",
                                           run_id=arid)
                elif pause_intent:
                    # 活动链接暂停：终止当前下载后转入 _link_paused，保留 URL/媒体条目/目录等上下文
                    self._hub_move_active_link_to_paused(act, tid, now=now)
                elif _was_cancelled:
                    self._task_upsert_safe(tid, status="cancelled", err="已取消下载", why="已取消下载",
                                           finished=now, updated=now, run_id=arid)
                    try:
                        self._hub_set_action_feedback("✔ 已取消", "cancelled",
                                                      task={"id": tid, "url": act.get("url") or ""},
                                                      url=act.get("url") or "",
                                                      detail="已取消下载")
                    except Exception:
                        pass
                else:
                    self._task_upsert_safe(tid, status="failed", err=str(msg or "下载失败")[:500],
                                           finished=now, updated=now, run_id=arid)
                self.btn_dl.setEnabled(True)
                self.btn_dl_cancel.setEnabled(False)
                try:
                    self._link_active = None
                    self._update_link_queue_ui()
                except Exception:
                    pass
                try:
                    # 当前完成/失败/取消后，在未暂停且不忙碌时自动开始下一条
                    if not core.queue_paused() and not getattr(self, "busy", False):
                        self._link_pump()
                except Exception:
                    pass
                try:
                    if self.tabs.currentWidget() is getattr(self, "page_downloads", None):
                        self.refresh_downloads(force=True)
                except Exception:
                    pass
                if ok:
                    self.pb.setValue(100)
                    self.lbl_dl.setText(T("下载完成", "Download complete"))
                    self.lbl_dl.setStyleSheet("color:%s;" % _status_color("saved"))
                    self.txt_dl.append(TF("下载完成：{p}", "Download complete: {p}", p=path))
                    self._show_notification(
                        T("链接下载完成", "Link download complete"),
                        TF("{name} 已保存\n{p}", "{name} saved\n{p}",
                           name=os.path.basename(str(path or "")) or str(path or ""), p=path),
                        "info")
                elif pause_intent:
                    self.lbl_dl.setText(T("已暂挂", "Paused"))
                    self.lbl_dl.setStyleSheet("color:%s;" % _status_color("paused"))
                    self.txt_dl.append(T("已暂挂下载，点继续后重新排队", "Download paused; click Resume to queue it again"))
                elif _was_cancelled:
                    self.lbl_dl.setText(T("已取消", "Cancelled"))
                    self.lbl_dl.setStyleSheet("color:%s;" % _status_color("cancelled"))
                    self.txt_dl.append(T("已取消下载", "Download cancelled"))
                    try:
                        MainWindow._clip_forget_url(self, getattr(self, "dl_last_url", ""))
                    except Exception:
                        pass
                else:
                    self.lbl_dl.setText(T("下载失败", "Download failed"))
                    self.lbl_dl.setStyleSheet("color:%s;" % _status_color("failed"))
                    self.txt_dl.append(T("下载失败：", "Download failed: ") + str(msg))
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
                try:
                    self._observe_worker_health(snap)
                except Exception:
                    pass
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
            # 停留在「下载记录」页时，任务/历史/保存目录/日志有变化就自动刷新（不打断当前筛选）
            if (hasattr(self, "tabs") and self.tabs.currentWidget() is getattr(self, "page_downloads", None)):
                if self._hub_sig_now() != getattr(self, "_hub_sig", None):
                    self.refresh_downloads()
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
        # v5.2.8：正常退出时保留“等待中/已暂挂”的链接队列，下次启动由 _restore_link_queue 按原 task_id/run_id 恢复；
        # 不再把它们误标“已取消”。只有真正下载中的链接任务会在退出时被取消（它不在持久化等待队列里）。
        try:
            _now_close = time.time()
            self._closing = True
            try:
                self._sync_persist_queue()
            except Exception:
                pass
            _act_close = getattr(self, "_link_active", None)
            if _act_close:
                self._task_upsert_safe(_act_close.get("task_id") or "", status="cancelled", run_id=_act_close.get("run_id") or "",
                                       err="应用已退出", why="应用已退出", finished=_now_close, updated=_now_close,
                                       bump_run=True)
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
        win.refresh_downloads(force=True)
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
