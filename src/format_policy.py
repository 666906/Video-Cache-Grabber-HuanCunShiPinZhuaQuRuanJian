# -*- coding: utf-8 -*-
"""v5.0.0 统一清晰度 / 编码 / 自定义格式选择策略。

集中在这里，供 app_core（链接下载提示、yt-dlp 参数）、browser_worker（运行时下载）、
cli（命令行）以及 hls_repair（HLS 主清单选流）共用，避免各写一套导致行为不一致。

设计原则：
  · 默认配置（link_format=h264 / best、quality=best、codec=auto、custom_format 为空）
    生成的 selector 与 v4.9.0 完全一致，保证热升级不改变老用户的默认下载行为；
  · custom_format 非空时优先使用（严格校验字符集，拒绝换行/引号/分号，防止参数注入）；
  · quality=audio 时只下音频；无 ffmpeg 时退化为单文件 progressive，避免产出无声视频。
"""

import re

QUALITY_CHOICES = ("best", "2160", "1440", "1080", "720", "480", "360", "audio")
CODEC_CHOICES = ("auto", "h264", "h265", "vp9", "av1")

_HEIGHT_LIMIT = {"2160": 2160, "1440": 1440, "1080": 1080, "720": 720, "480": 480, "360": 360}
_CODEC_FILTER = {
    "h264": "vcodec^=avc1",
    "h265": "vcodec^=hev",
    "vp9": "vcodec^=vp0",
    "av1": "vcodec^=av01",
}
_CUSTOM_FORMAT_RE = re.compile(r"^[0-9A-Za-z_.*+\-/\[\]=<>!?:()&|~, ]{1,200}$")


def norm_quality(v):
    s = str(v or "").strip().lower()
    if s in ("", "best", "auto", "max", "source", "原画", "最佳", "自动"):
        return "best"
    if s in ("audio", "audio_only", "audioonly", "仅音频", "音频"):
        return "audio"
    if s in ("4k", "2160p", "2160"):
        return "2160"
    if s in ("2k", "1440p", "1440"):
        return "1440"
    if s in ("1080p", "fhd", "1080"):
        return "1080"
    if s in ("720p", "hd", "720"):
        return "720"
    if s in ("480p", "480"):
        return "480"
    if s in ("360p", "360"):
        return "360"
    return "best"


def norm_codec(v):
    s = str(v or "").strip().lower()
    if s in ("", "auto", "自动"):
        return "auto"
    if s in ("h264", "avc", "avc1", "x264"):
        return "h264"
    if s in ("h265", "hevc", "hev", "hevc1", "x265"):
        return "h265"
    if s in ("vp9", "vp09", "vp0"):
        return "vp9"
    if s in ("av1", "av01"):
        return "av1"
    return "auto"


def norm_custom_format(v):
    """校验自定义 yt-dlp -f 表达式；非法返回空串（调用方按未设置处理）。"""
    s = str(v or "").strip()
    if not s:
        return ""
    if not _CUSTOM_FORMAT_RE.match(s):
        return ""
    # 至少包含一个格式占位符，避免用户误填普通文字
    if not re.search(r"(?:bv|ba|b|\d)", s):
        return ""
    return s


def height_of_resolution(res):
    """把 HLS 的 RESOLUTION=1920x1080 解析成 1080；解析失败返回 0。"""
    m = re.match(r"^\s*(\d{2,5})\s*[xX]\s*(\d{2,5})\s*$", str(res or ""))
    if not m:
        return 0
    try:
        return min(int(m.group(1)), int(m.group(2)))
    except Exception:
        return 0


def pick_hls_variant(variants, quality="best"):
    """按清晰度上限从 HLS 主清单变体中选择：返回 (selected, ordered_fallback_list)。

    variants: [(bandwidth:int, resolution:str, url:str), ...]
    规则：
      · 自动/Best 或 audio：按码率从高到低（保持 v4.9.0 行为）；
      · 指定 2160/1440/1080/720/480/360：优先选不超过该高度的最高码率变体；
        全部变体都高于上限时（例如只有 1080p 一档却选了 720p），选择最接近上限的那一档，而不是直接失败；
      · 选中项排第一，其余按码率降序作为回退。
    """
    items = [v for v in (variants or []) if len(v) >= 3 and v[2]]
    if not items:
        return None, []
    q = norm_quality(quality)
    by_bw = sorted(items, key=lambda v: int(v[0] or 0), reverse=True)
    limit = _HEIGHT_LIMIT.get(q)
    if not limit:
        return by_bw[0], by_bw
    within = []
    above = []
    unknown = []
    for v in by_bw:
        h = height_of_resolution(v[1])
        if h <= 0:
            unknown.append(v)
        elif h <= limit:
            within.append(v)
        else:
            above.append(v)
    # 同高度优先码率；这里 by_bw 已按码率降序，within 顺序天然满足
    ordered = within + unknown + sorted(above, key=lambda v: (height_of_resolution(v[1]), int(v[0] or 0)))
    return ordered[0], ordered


def selector(link_format="h264", quality="best", codec="auto", has_ffmpeg=True,
             hls=False, custom_format=""):
    """生成 yt-dlp `-f` 选择器。

    默认参数下与 v4.9.0 的 selector 逐字符一致。
    """
    custom = norm_custom_format(custom_format)
    if custom:
        return custom
    mode = "best" if str(link_format or "").strip().lower() == "best" else "h264"
    q = norm_quality(quality)
    c = norm_codec(codec)

    if q == "audio":
        if has_ffmpeg:
            return "ba[ext=m4a]/ba/b"
        return "ba[ext=m4a]/ba/b"

    # ---- 默认路径：保持旧版行为不变 ----
    if q == "best" and c == "auto":
        if hls:
            if has_ffmpeg:
                return "bv*[vcodec^=avc1]+ba/b[ext=mp4]/bv*+ba/b"
            return "b[ext=mp4]/b"
        if mode == "best":
            if has_ffmpeg:
                return "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b[ext=mp4]/b"
            return ("b[ext=mp4][acodec!=none]/b[ext=mp4]/"
                    "b[acodec!=none][ext=mp4]/b[acodec!=none]/b")
        if has_ffmpeg:
            return ("bv*[vcodec^=avc1][ext=mp4]+ba[ext=m4a]/"
                    "b[ext=mp4][vcodec^=avc1]/bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b")
        return ("b[vcodec^=avc1][ext=mp4][acodec!=none]/"
                "b[ext=mp4][acodec!=none][vcodec^=avc1]/"
                "b[ext=mp4][acodec!=none]/b[vcodec^=avc1][acodec!=none]/"
                "b[ext=mp4][vcodec!=none]/b[ext=mp4]/b[acodec!=none]/b")

    # ---- 非默认：根据清晰度上限 + 编码过滤生成受约束的选择器 ----
    filters = []
    if q != "best":
        filters.append("height<=%d" % _HEIGHT_LIMIT[q])
    if c != "auto":
        filters.append(_CODEC_FILTER[c])
    vf = "".join("[%s]" % f for f in filters)
    # 明确指定了 h264 时用 avc1；否则 h264 模式保留 avc1 兼容优先
    want_avc = (c == "h264") or (c == "auto" and mode == "h264")
    vcodec_part = "" if c != "auto" else ("[vcodec^=avc1]" if want_avc else "")

    if hls:
        if has_ffmpeg:
            if want_avc and c == "auto":
                return ("bv*%s[vcodec^=avc1]+ba/b[ext=mp4]%s/bv*%s+ba/b" % (vf, vf, vf))
            return "bv*%s+ba/b[ext=mp4]%s/bv*%s+ba/b" % (vf, vf, vf)
        return "b%s[ext=mp4]/b%s/b" % (vf, vf)

    if mode == "best":
        if has_ffmpeg:
            pp = "vcodec^=avc1" if want_avc else ""
            mid = ("[%s]" % pp) if pp and not vf else ""
            if want_avc and not mid:
                # vf 已包含 vcodec 过滤
                mid = ""
            return "bv*%s[ext=mp4]+ba[ext=m4a]/bv*%s+ba/b[ext=mp4]%s/b" % (vf, vf, vf)
        return ("b%s%s[ext=mp4][acodec!=none]/b%s%s[ext=mp4]/"
                "b%s%s[acodec!=none]/b%s%s/b[acodec!=none]" % (
                    vf, vcodec_part, vf, vcodec_part, vf, vcodec_part, vf, vcodec_part))
    # mode == h264
    if has_ffmpeg:
        if vf:
            return ("bv*%s[ext=mp4]+ba[ext=m4a]/b%s[ext=mp4]/"
                    "bv*%s+ba/b%s[ext=mp4]/b%s/b" % (vf, vf, vf, vf, vf))
        return ("bv*%s[ext=mp4]+ba[ext=m4a]/b[ext=mp4][vcodec^=avc1]/"
                "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b" % (vcodec_part,))
    return ("b%s%s[ext=mp4][acodec!=none]/b%s%s[ext=mp4][acodec!=none]/"
            "b%s%s[acodec!=none]/b%s%s/b[acodec!=none]" % (
                vf, vcodec_part, vf, vcodec_part, vf, vcodec_part, vf, vcodec_part))


def selector_from_env(env, has_ffmpeg=True, hls=False):
    """从 worker 环境变量读取设置并生成 selector。"""
    e = env or {}
    return selector(
        link_format=e.get("DY_LINK_FORMAT", "h264"),
        quality=e.get("DY_VIDEO_QUALITY", "best"),
        codec=e.get("DY_VIDEO_CODEC", "auto"),
        has_ffmpeg=bool(has_ffmpeg),
        hls=bool(hls),
        custom_format=e.get("DY_CUSTOM_FORMAT", ""),
    )


def describe(link_format="h264", quality="best", codec="auto", custom_format=""):
    """给界面/CLI 用的一句话说明。"""
    custom = norm_custom_format(custom_format)
    if custom:
        return "自定义格式: " + custom
    q = norm_quality(quality)
    c = norm_codec(codec)
    mode = "最佳画质" if str(link_format or "").lower() == "best" else "H.264 优先"
    qlabel = {"best": "自动", "audio": "仅音频"}.get(q, q + "p 以内")
    clabel = {"auto": "编码自动", "h264": "H.264", "h265": "H.265/HEVC", "vp9": "VP9", "av1": "AV1"}[c]
    return "%s · %s · %s" % (mode, qlabel, clabel)