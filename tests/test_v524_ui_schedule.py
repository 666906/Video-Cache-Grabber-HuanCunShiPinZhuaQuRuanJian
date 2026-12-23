# -*- coding: utf-8 -*-
"""v5.2.6：自动保存+网页视频合并页、独立定时任务页、定时 HH:MM 首次触发逻辑回归。

纯离线测试，不访问网络、不触碰用户配置目录。
"""
import os
import time

import pytest

import automation as auto


def _ts(s):
    return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M:%S"))


def test_once_hhmm_created_after_time_waits_until_tomorrow(tmp_path):
    root = str(tmp_path)
    created = _ts("2026-12-23 10:00:00")
    s = auto.add_schedule({"url": "https://example.com/once", "at": "09:00",
                           "repeat": "once", "created": created}, root=root)
    # 创建时当天 09:00 已过：不能立刻触发，应等到明天 09:00
    assert auto.schedule_due(s, now=_ts("2026-12-23 10:05:00")) is False
    assert auto.schedule_due(s, now=_ts("2026-12-23 23:59:00")) is False
    assert auto.schedule_due(s, now=_ts("2026-12-24 08:59:00")) is False
    assert auto.schedule_due(s, now=_ts("2026-12-24 09:01:00")) is True
    due = auto.collect_due_schedules(now=_ts("2026-12-24 09:01:00"), root=root)
    assert len(due) == 1 and due[0]["enabled"] is False and due[0]["last_run"] > 0
    # 一次性任务跑完自动停用，不重复触发
    assert auto.collect_due_schedules(now=_ts("2026-12-25 09:01:00"), root=root) == []


def test_once_hhmm_created_before_time_runs_today(tmp_path):
    root = str(tmp_path)
    s = auto.add_schedule({"url": "https://example.com/once2", "at": "09:00", "repeat": "once",
                           "created": _ts("2026-12-23 08:00:00")}, root=root)
    assert auto.schedule_due(s, now=_ts("2026-12-23 08:59:00")) is False
    assert auto.schedule_due(s, now=_ts("2026-12-23 09:01:00")) is True


def test_daily_hhmm_created_after_time_waits_until_tomorrow(tmp_path):
    root = str(tmp_path)
    s = auto.add_schedule({"url": "https://example.com/daily", "at": "09:00", "repeat": "daily",
                           "created": _ts("2026-12-23 10:00:00")}, root=root)
    assert auto.schedule_due(s, now=_ts("2026-12-23 10:05:00")) is False
    assert auto.schedule_due(s, now=_ts("2026-12-24 08:59:00")) is False
    assert auto.schedule_due(s, now=_ts("2026-12-24 09:01:00")) is True
    # 执行过一次后当天不重复，次日再次到期
    auto.collect_due_schedules(now=_ts("2026-12-24 09:01:00"), root=root)
    s2 = auto.load_schedules(root=root)[0]
    assert auto.schedule_due(s2, now=_ts("2026-12-24 18:00:00")) is False
    assert auto.schedule_due(s2, now=_ts("2026-12-25 09:01:00")) is True


def test_weekly_hhmm_created_same_day_after_time_waits_next_week(tmp_path):
    root = str(tmp_path)
    # 2026-12-23 是周三（weekday=2）
    s = auto.add_schedule({"url": "https://example.com/weekly", "at": "09:00",
                           "repeat": "weekly", "weekday": 2,
                           "created": _ts("2026-12-23 10:00:00")}, root=root)
    assert auto.schedule_due(s, now=_ts("2026-12-23 10:05:00")) is False
    assert auto.schedule_due(s, now=_ts("2026-12-24 09:01:00")) is False
    assert auto.schedule_due(s, now=_ts("2026-12-30 08:59:00")) is False
    assert auto.schedule_due(s, now=_ts("2026-12-30 09:01:00")) is True


def test_weekly_hhmm_created_before_target_day_runs_on_day(tmp_path):
    root = str(tmp_path)
    s = auto.add_schedule({"url": "https://example.com/weekly2", "at": "09:00",
                           "repeat": "weekly", "weekday": 2,
                           "created": _ts("2026-12-20 08:00:00")}, root=root)
    assert auto.schedule_due(s, now=_ts("2026-12-22 09:01:00")) is False  # 周二
    assert auto.schedule_due(s, now=_ts("2026-12-23 09:01:00")) is True   # 周三 09:00 后


def test_exact_date_once_still_runs_after_due(tmp_path):
    root = str(tmp_path)
    s = auto.add_schedule({"url": "https://example.com/exact", "at": "2026-12-24 09:00",
                           "repeat": "once", "created": _ts("2026-12-23 10:00:00")}, root=root)
    assert auto.schedule_due(s, now=_ts("2026-12-23 10:00:00")) is False
    assert auto.schedule_due(s, now=_ts("2026-12-24 09:05:00")) is True


def test_source_has_no_obsolete_browser_page_or_schedule_dialog():
    here = os.path.dirname(os.path.abspath(__file__))
    src_dir = os.path.join(os.path.dirname(here), "src")
    with open(os.path.join(src_dir, "douyin_helper.py"), "r", encoding="utf-8") as f:
        py = f.read()
    assert "def _build_browser" not in py
    assert "page_browser" not in py
    assert "open_schedules_dialog" not in py
    assert "def _build_schedules" in py
    assert "page_schedules" in py
    # 合并页仍保留原两页所有关键控件与刷新接线
    for attr in ("chk_browser_capture", "chk_browser_edge", "chk_browser_chrome",
                 "cmb_browser_reopen", "chk_bili_capture", "edt_deep_url",
                 "btn_restart_browsers", "lbl_browser_runtime", "txt_browser_log",
                 "tree_hub", "lbl_hub_stats", "btn_toggle", "cmb_client_reopen"):
        assert attr in py, attr
    # 旧的独立任务页/记录页/首页保存列表已全部移除，统一到「下载记录」一页
    for old in ("def _build_tasks", "def _build_records", "page_tasks", "page_records",
                "self.tree = QTreeWidget", "refresh_saved(", "refresh_tasks(", "refresh_records("):
        assert old not in py, old
    assert "下载记录" in py and "page_downloads" in py
    # 设置页不再创建定时任务开关/入口（只在新页面创建一次）
    assert py.count("self.chk_schedule_enabled = QCheckBox") == 1
    assert "open_schedules_dialog" not in py
    assert 'self.tabs.addTab(self.page_schedules' in py
    assert 'self.tabs.addTab(self.page_home' in py


def test_core_messages_point_to_merged_page():
    here = os.path.dirname(os.path.abspath(__file__))
    src_dir = os.path.join(os.path.dirname(here), "src")
    with open(os.path.join(src_dir, "app_core.py"), "r", encoding="utf-8") as f:
        core_py = f.read()
    assert "「网页视频」页" not in core_py
    assert "「网页视频」里的" not in core_py
    assert "「自动保存」页的「重新打开所选浏览器」" in core_py
    assert "Web video tab" not in core_py
    assert "on the Auto-save tab" in core_py