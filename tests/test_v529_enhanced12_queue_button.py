# -*- coding: utf-8 -*-
"""v5.2.9 增强版 修订 12：保存队列暂停按钮从首页迁移到下载记录页的静态回归。"""
import ast
import os


def _main_window_methods():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "src", "douyin_helper.py")
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
    lines = src.splitlines()
    methods = {}
    for node in cls.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            methods[node.name] = "\n".join(lines[node.lineno - 1:node.end_lineno])
    return src, methods


def test_queue_pause_button_created_only_in_downloads_page():
    src, methods = _main_window_methods()
    home = methods["_build_home"]
    downloads = methods["_build_downloads"]

    assert "btn_queue_pause" not in home
    assert "self.btn_queue_pause = QPushButton(" in downloads
    assert "self.btn_queue_pause.setCursor(Qt.PointingHandCursor)" in downloads
    assert "self.btn_queue_pause.clicked.connect(self.on_toggle_queue_pause)" in downloads
    assert 'self.btn_queue_pause.setToolTip(T("暂停新任务；当前任务会先完成",' in downloads
    assert "self._sync_queue_pause_btn()" in downloads
    # 全文件只保留一个按钮入口，不产生重复/隐藏入口
    assert src.count("self.btn_queue_pause = ") == 1
    assert src.count("self.btn_queue_pause.clicked.connect(self.on_toggle_queue_pause)") == 1


def test_queue_pause_handlers_semantics_unchanged_and_docs_updated():
    src, methods = _main_window_methods()
    assert "core.set_queue_paused(new_state)" in methods["on_toggle_queue_pause"]
    assert "paused = core.queue_paused()" in methods["_sync_queue_pause_btn"]
    assert "位于「下载记录」页操作按钮行" in src
    assert "Located in the action button row of the Downloads tab" in src

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for rel in ("README.md", "CHANGELOG.md", os.path.join("docs", "使用说明.txt")):
        text = open(os.path.join(root, rel), encoding="utf-8").read()
        assert "下载记录" in text and "保存队列" in text, rel
    en = open(os.path.join(root, "docs", "User Guide (EN).txt"), encoding="utf-8").read()
    assert "Downloads tab" in en and "queue" in en.lower()
