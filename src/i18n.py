# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""界面语言模块（中文 / English）。

默认中文，保持历史行为与全部既有测试兼容；配置 language="en" 时界面与日志切换为英文。
T(zh, en) 取当前界面语言；TF 在选定语言后再做格式化；core 可按传入语言使用 pick/pickf。
"""

LANG = "zh"

_ALIASES_EN = ("en", "en-us", "en-gb", "english", "英文", "英语")
_ALIASES_ZH = ("zh", "zh-cn", "zh-hans", "chinese", "中文", "简体中文", "汉语")


def normalize_language(v):
    s = str(v or "").strip().lower()
    if s in _ALIASES_EN:
        return "en"
    return "zh"


def set_language(v):
    global LANG
    LANG = normalize_language(v)
    return LANG


def get_language():
    return LANG


def pick(lang, zh_s, en_s=None):
    """按语言取文案；参数名避开 en，允许格式化参数里出现 en=...。"""
    l = LANG if lang is None else normalize_language(lang)
    if l == "en" and en_s is not None:
        return en_s
    return zh_s


def pickf(lang, zh_s, en_s, **kwargs):
    s = pick(lang, zh_s, en_s)
    try:
        return s.format(**kwargs)
    except Exception:
        return s


def T(zh_s, en_s=None):
    return pick(None, zh_s, en_s)


def TF(zh_s, en_s, **kwargs):
    return pickf(None, zh_s, en_s, **kwargs)
