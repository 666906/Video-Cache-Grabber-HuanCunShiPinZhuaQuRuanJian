# -*- coding: utf-8 -*-
"""v6.0.11 状态显示风格统一回归：
- 下载记录状态列/反馈条不再显示 ✔/✖/⏳/⏸/▶ 等勾叉符号
- 下载记录、链接媒体列表、链接队列共用同一套状态语义色
- 链接队列改为纯文字 + 语义色，链接下载状态栏去掉勾叉/暂停符号
"""
import os
import re
import types

import douyin_helper as dh


def _bind(win, *names):
    for n in names:
        setattr(win, n, types.MethodType(getattr(dh.MainWindow, n), win))
    return win


def test_status_decor_strip_covers_check_cross_and_queue_symbols():
    assert dh._strip_status_decor("✔ 已暂挂") == "已暂挂"
    assert dh._strip_status_decor("✖ 暂挂失败") == "暂挂失败"
    assert dh._strip_status_decor("✓ 已取消") == "已取消"
    assert dh._strip_status_decor("⏸ 已暂挂：https://e/a") == "已暂挂：https://e/a"
    assert dh._strip_status_decor("⏳ 等待 1：https://e/a") == "等待 1：https://e/a"
    assert dh._strip_status_decor("▶ 正在下载：https://e/a") == "正在下载：https://e/a"
    assert dh._strip_status_decor("普通文本") == "普通文本"


def test_hub_row_feedback_and_banner_hide_decorations():
    win = types.SimpleNamespace(
        _hub_feedback_lookup=lambda r: {"text": "✔ 已暂挂", "group": "pending",
                                        "detail": "已暂挂，点继续后排队", "until": 9e12},
        lbl_hub_action_msg=types.SimpleNamespace(
            setText=lambda s: setattr(win, "_banner_text", s),
            setStyleSheet=lambda s: setattr(win, "_banner_style", s),
            setVisible=lambda v: setattr(win, "_banner_vis", v)),
    )
    _bind(win, "_hub_method_text", "_hub_status_text", "_hub_row_view")
    row = {"ts": 1700000000, "status": "downloading", "title": "A", "site": "抖音",
           "method": "link", "detail": "下载中", "progress": 10}
    view = dh.MainWindow._hub_row_view(win, row)
    assert view[2] == "已暂挂"
    assert "✔" not in view[2] and "✖" not in view[2]
    _bind(win, "_hub_set_action_banner")
    win._hub_set_action_banner("✔ 已暂挂 · 已暂挂，点继续后排队", "pending")
    assert win._banner_text == "已暂挂 · 已暂挂，点继续后排队"
    assert "✔" not in win._banner_text
    assert "#d97706" in win._banner_style
    # 失败/取消/成功同样使用统一的语义色
    for group, color in (("failed", "#dc2626"), ("cancelled", "#6b7280"),
                         ("success", "#00a870"), ("pending", "#d97706")):
        win._hub_set_action_banner("✖" if group == "failed" else "✔ 已处理", group)
        assert color in win._banner_style
        assert not win._banner_text.startswith(("✔", "✖"))


def test_all_status_surfaces_share_one_palette():
    win = types.SimpleNamespace(
        _link_lists_page_url="https://e/p", _link_lists={"video": [{"url": "https://e/v.mp4", "title": "V"}]},
        _link_active=None, _link_queue=[], _link_paused={}, dl_pct=0.0,
        _task_store_enabled=lambda: False)
    _bind(win, "_link_item_media", "_link_task_media_item", "_link_media_status_snapshot",
          "_link_media_status_display")
    expected = {
        "not_started": "#6b7280", "queued": "#d97706", "downloading": "#2563eb",
        "paused": "#d97706", "saved": "#00a870", "failed": "#dc2626",
        "cancelled": "#6b7280", "skipped": "#6b7280",
    }
    for key, color in expected.items():
        assert win._link_media_status_display(key, 0)[0]
        assert win._link_media_status_display(key, 0)[1] == color
    for group, color in (("active", "#2563eb"), ("downloading", "#2563eb"),
                         ("pending", "#d97706"), ("paused", "#d97706"),
                         ("saved", "#00a870"), ("success", "#00a870"),
                         ("failed", "#dc2626"), ("cancelled", "#6b7280")):
        assert dh._status_color(group) == color


class _Item:
    def __init__(self, text):
        self._text = text
        self.fg = None
    def text(self):
        return self._text
    def setForeground(self, c):
        self.fg = c


class _List:
    def __init__(self):
        self.items = []
    def clear(self):
        self.items = []
    def addItem(self, it):
        self.items.append(it)


def test_link_queue_list_uses_plain_text_and_semantic_colors():
    win = types.SimpleNamespace(
        lst_link_queue=_List(),
        _link_active={"url": "https://e/active"},
        _link_queue=[{"url": "https://e/wait"}],
        _link_paused={"p": {"url": "https://e/paused"}},
        _link_item_media=lambda it: None,
        lbl_dl_queue=types.SimpleNamespace(setText=lambda s: None),
        btn_dl_clear=types.SimpleNamespace(setEnabled=lambda v: None),
        _refresh_link_media_statuses=lambda: None,
    )
    _bind(win, "_link_queue_display", "_update_link_queue_ui")
    win._update_link_queue_ui()
    texts = [it.text() for it in win.lst_link_queue.items]
    assert texts == ["正在下载：https://e/active", "等待 1：https://e/wait", "已暂挂：https://e/paused"]
    for t in texts:
        assert not re.match(r"^[▶⏳⏸✔✖✓\s]", t), t
    colors = [it.foreground().color().name() for it in win.lst_link_queue.items]
    assert colors == ["#2563eb", "#d97706", "#d97706"]


def test_link_download_status_label_has_no_check_cross_or_pause_icons():
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "src", "douyin_helper.py"), encoding="utf-8").read()
    for bad in ('T("✔ 下载完成"', 'T("✖ 下载失败"', 'T("⏸ 已暂挂"',
                'TF("✔ 下载完成：', 'T("✖ 下载失败：'):
        assert bad not in src, bad
    assert 'T("下载完成", "Download complete")' in src
    assert 'T("下载失败", "Download failed")' in src
    assert 'T("已暂挂", "Paused")' in src
