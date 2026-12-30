# -*- coding: utf-8 -*-
"""v6.0.2：下载记录页按钮位置、行反馈与真实任务执行的静态回归。"""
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
    assert 'APP_VERSION = "6.0.11"' in core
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
                 "_hub_feedback_expire", "_hub_feedback_lookup", "_hub_set_action_banner",
                 "_hub_send_worker_action", "_hub_watch_worker_command", "_hub_watch_worker_cancel",
                 "_hub_mark_task_action_result", "_hub_selected_task_row_map", "_task_queue_backend",
                 "_hub_sync_remove_button", "_observe_worker_health", "_on_worker_recover_done",
                 "_fail_orphan_worker_tasks"):
        assert name in methods, name
    # 自动保存任务不再被伪装成链接任务重试
    assert "_hub_requeue_task_via_link" not in methods
    view = methods["_hub_row_view"]
    for marker in ('fb_group == "failed"', 'fb_group == "success"', 'fb_group == "pending"',
                   '_hub_feedback_lookup(r)'):
        assert marker in view, marker
    apply_v = methods["_apply_hub_item_view"]
    assert "_status_color" in apply_v
    for marker in ("#00a870", "#dc2626", "#d97706", "#2563eb"):
        assert marker in src, marker
    retry_body = methods["retry_selected_hub_rows"]
    start_body = methods["start_selected_tasks"]
    resume_body = methods["resume_selected_tasks"]
    assert "self._hub_requeue_link_task(" in retry_body
    assert 'self._hub_send_worker_action(task, r, "retry", "重试")' in retry_body
    assert "self._hub_requeue_link_task(" in start_body
    assert 'action, _label = "resume_task", "继续"' in start_body
    assert 'action, _label = "start", "开始"' in start_body
    assert 'action, _label = "retry", "开始"' in start_body
    assert 'self._hub_send_worker_action(t, r, action, _label)' in start_body
    assert "self._hub_requeue_link_task(" in resume_body
    assert 'self._hub_send_worker_action(t, r, "resume_task", "继续")' in resume_body
    # 取消活动自动保存任务时不提前 bump_run，交给 worker 用旧 run_id 匹配后自己 bump
    cancel_body = methods["cancel_selected_tasks"]
    assert "self._hub_watch_worker_cancel(" in cancel_body
    assert "命令发送失败，无法取消" in cancel_body
    assert "bump_run=True" in cancel_body
    assert "MainWindow._task_queue_backend(self" in methods["pause_selected_tasks"]
    assert 'status="paused"' in methods["pause_selected_tasks"] or 'status = "paused"' in methods["pause_selected_tasks"]
    assert "self.lbl_hub_action_msg = QLabel(\"\")" in methods["_build_downloads"]
    assert "self._hub_action_feedback = {}" in methods["_build_downloads"]
    assert "self._hub_feedback_cleanup()" in methods["refresh_downloads"]
    assert "self._hub_sync_remove_button(" in methods["_on_hub_selection_changed"]
    assert '("waiting", "queued", "paused", "failed", "cancelled", "skipped")' in methods["_on_hub_selection_changed"]
    assert "self.refresh_downloads(force=True)" in src
    assert "self._task_upsert_safe" in methods["_enqueue_link_jobs"]
    assert 'raw.get("takeover")' not in methods["_enqueue_link_jobs"]
    assert "self._enqueue_link_jobs(" in retry_body
    assert "core.queue_paused()" in methods["_link_pump"]
    assert "core.queue_paused()" in methods["_link_pump_if_ready"]
    # worker 侧从磁盘恢复完整任务定义（headers/cached_m3u8），缺失时明确失败
    bw_src = open(os.path.join(ROOT, "src", "browser_worker.py"), encoding="utf-8").read()
    assert "def _scan_job_spec_on_disk(" in bw_src
    assert "原任务定义已丢失，无法开始" in bw_src
    assert "原任务定义已丢失，无法继续" in bw_src
    assert "原任务定义已丢失，无法自动重试" in bw_src
