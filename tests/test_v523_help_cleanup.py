# -*- coding: utf-8 -*-
"""v5.2.6 静态回归：帮助页全功能说明、功能开关单一事实来源、废弃代码清理与作者 GitHub 关注入口恢复。"""
import os

import app_core as core

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")


def _read(name):
    return open(os.path.join(SRC, name), encoding="utf-8").read()


def test_feature_flag_help_matches_all_flags():
    assert len(core.FEATURE_FLAG_HELP) == 29
    keys = [row[0] for row in core.FEATURE_FLAG_HELP]
    assert len(keys) == len(set(keys))
    assert keys == list(core.FEATURE_FLAG_ORDER)
    assert set(keys) == set(core.DEFAULT_FEATURE_FLAGS)
    for fk, zh, en, dzh, den in core.FEATURE_FLAG_HELP:
        assert fk and zh and en and dzh and den, fk
        assert len(dzh.strip()) >= 12 and len(den.strip()) >= 12, fk


def test_help_page_covers_sections_flags_search_and_author_card():
    helper = _read("douyin_helper.py")
    # 废弃的隐藏提示函数已彻底删除
    assert "_adv_hint" not in helper
    # 设置页标签与帮助页详解共用 FEATURE_FLAG_HELP（单一事实来源）
    assert "core.FEATURE_FLAG_HELP" in helper
    assert helper.count("core.FEATURE_FLAG_HELP") >= 2
    # 帮助页段落齐全
    for marker in (
        "帮助 · 全部功能说明", "搜索功能、设置或关键词", "快速上手",
        "自动保存与客户端", "网页视频与浏览器", "B站客户端", "链接下载",
        "任务与队列", "记录与直播回看", "画质、格式与命名", "抓取模式与安全",
        "网络、代理与证书", "直播录制", "高级选项", "功能开关详解",
        "后处理与预设", "账号与自动化", "故障排查与边界",
    ):
        assert marker in helper, marker
    # 搜索过滤逻辑存在
    assert "textChanged.connect(_apply_filter)" in helper
    assert "setVisible(ok)" in helper and "card.setVisible(card_shown > 0)" in helper
    # 恢复作者与 GitHub 关注卡片
    assert "作者水印与 GitHub 关注卡片" in helper
    assert "关注 GitHub（@666906）" in helper
    assert "core.APP_GITHUB" in helper and "QDesktopServices.openUrl(QUrl(gh_url))" in helper
    assert "作者：{name}  ·  欢迎关注 GitHub 支持更新" in helper


def test_dead_ui_and_helper_code_removed():
    helper = _read("douyin_helper.py")
    assert "_adv_hint" not in helper
    for name in (
        "def _url_type(", "def _any_browser_proxied_ours(", "def _browser_names_selected(",
        "def _mp4_quick_ok(", "def _is_key_running(", "def _open_url(",
        "def _stream_response_to_file(", "def _parse_m3u8_abs(", "def _size_hint(",
        "def _task_id(",
    ):
        assert name not in _read("alt_media.py") + _read("app_core.py") + _read("browser_worker.py") + _read("extra_extractors.py") + _read("task_store.py"), name


def test_version_bumped_to_v525():
    assert core.APP_VERSION == "5.2.7"