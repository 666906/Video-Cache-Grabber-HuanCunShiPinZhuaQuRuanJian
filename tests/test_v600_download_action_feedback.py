# -*- coding: utf-8 -*-
"""v6.0.0：下载记录页按钮位置、行反馈与真实任务执行的静态回归。"""
import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _helper():
    path = os.path.join(ROOT, "src", "douyin_helper.py")
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
    lines = src.splitlines()
    return src, {n.name: "\n".join(lines[n.lineno - 1:n.end_lineno])
                 for n in cls.body if isinstance(n, ast.FunctionDef)}


def test_v600_version_and_queue_button_in_action_row():
    core = open(os.path.join(ROOT, "src", "app_core.py"), encoding="utf-8").read()
    assert 'APP_VERSION = "6.0.0"' in core
    src, methods = _helper()
    b = methods["_build_downloads"]
    assert "self.btn_queue_pause = QPushButton(" in b
    assert "重试/开始/移除等任务操作放在同一行" in b
    assert "self.btn_queue_pause.clicked.connect(self.on_toggle_queue_pause)" in b
    assert "self.hub_action_feedback" not in b and "self._hub_action_feedback = {}" in b
    assert "self.tree_hub.setColumnWidth(2, 118)" in b or "setColumnWidth(2, 118)" in b
    # 按钮创建不应再出现在下载记录页之外的构建方法
    for name in ("_build_home",):
        assert "self.btn_queue_pause = " not in methods[name]


def test_v600_row_feedback_and_real_download_helpers():
    src, methods = _helper()
    for name in ("_hub_feedback_cleanup", "_hub_feedback_keys", "_hub_set_action_feedback",
                 "_hub_feedback_expire", "_hub_feedback_lookup", "_hub_requeue_task_via_link",
                 "_hub_watch_worker_command", "_hub_mark_task_action_result", "_hub_selected_task_row_map"):
        assert name in methods, name
    view = methods["_hub_row_view"]
    for marker in ('fb_group == "failed"', 'fb_group == "success"', 'fb_group == "pending"',
                   '_hub_feedback_lookup(r)'):
        assert marker in view, marker
    apply_v = methods["_apply_hub_item_view"]
    for marker in ("#00a870", "#dc2626", "#d97706", "#2563eb"):
        assert marker in apply_v, marker
    for name in ("retry_selected_hub_rows", "start_selected_tasks", "resume_selected_tasks"):
        body = methods[name]
        assert "self._hub_requeue_task_via_link(" in body or "self._hub_requeue_link_task(" in body, name
    assert "self._hub_watch_worker_command(" in methods["retry_selected_hub_rows"]
    assert "status=\"paused\"" in methods["pause_selected_tasks"] or "status = \"paused\"" in methods["pause_selected_tasks"]
    assert "bump_run=True" in methods["cancel_selected_tasks"]
    assert "self._hub_action_feedback = {}" in methods["_build_downloads"]
    assert "self._hub_feedback_cleanup()" in methods["refresh_downloads"]
    assert "self.refresh_downloads(force=True)" in src
    assert "self._task_upsert_safe" in methods["_enqueue_link_jobs"]
    assert 'raw.get("takeover")' in methods["_enqueue_link_jobs"]
    assert "self._enqueue_link_jobs(" in methods["_hub_requeue_task_via_link"]
