# -*- coding: utf-8 -*-
"""下载后处理（v5.2.0）：转码 / 改容器 / 提取音频 / 字幕混流与烧录 /
封面与元数据内嵌 / 轨道精确选择 / 硬件编码 / 分辨率与帧率 / 裁剪 /
HDR 色调映射 / 响度标准化 / 章节与命名模板 / 预设 / 成片质检 / B 站弹幕。

设计原则：
- 全部基于 ffmpeg（随便携版附带）与纯 Python，不依赖 ffprobe（没有时用
  `ffmpeg -hide_banner -i` 解析流信息，并用 `-c copy -f null -` 校验封装完整性）。
- 新能力全部以“新增选项”的方式叠加，默认值与 v5.1.x 保持兼容：
  默认不转码、默认输出仍为 `<name>_post.<ext>`、旧的 `DY_PP_*` 环境变量与
  配置键继续有效。
- 目标文件先写同目录临时文件，通过质检后再原子替换；任何失败都保留源文件。
- 不绕过 DRM；杜比视界动态元数据无法无损重建，仅保留原流或按基础层做
  HDR→SDR tone-mapping，并在文档中明确说明。
"""
import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

CONTAINERS = ("auto", "mp4", "mkv", "webm", "mov", "mp3", "m4a", "flac", "wav", "opus")
AUDIO_CONTAINERS = ("mp3", "m4a", "flac", "wav", "opus")
VIDEO_CODECS = (
    "copy", "h264", "h265", "vp9", "av1",
    "h264_nvenc", "h264_qsv", "h264_amf",
    "hevc_nvenc", "hevc_qsv", "hevc_amf",
    "av1_nvenc", "av1_qsv", "av1_amf",
)
AUDIO_CODECS = ("copy", "aac", "mp3", "opus", "flac", "pcm")
VIDEO_PRESETS = ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium",
                 "slow", "slower", "veryslow", "placebo")
VIDEO_TUNES = ("", "film", "animation", "grain", "stillimage", "zerolatency", "fastdecode")
PIX_FMTS = ("auto", "yuv420p", "yuv420p10le", "yuv422p10le", "yuv444p", "yuv444p10le")
BIT_DEPTHS = ("auto", "8", "10")
HDR_MODES = ("auto", "preserve", "tonemap_sdr")
TONEMAP_ALGOS = ("hable", "mobius", "reinhard", "linear", "clip")
SUBTITLE_FORMATS = ("srt", "ass", "vtt")
TEMPLATE_FIELDS = ("title", "id", "site", "uploader", "date", "quality", "height",
                   "width", "vcodec", "acodec", "container", "orig_name")

DEFAULT_POST_OPTIONS = {
    # --- v5.1.0 原有选项（默认值保持完全兼容）---
    "container": "auto",
    "audio_only": False,
    "video_codec": "copy",
    "audio_codec": "copy",
    "audio_bitrate": "192k",
    "burn_subtitles": "",
    "embed_subtitles": False,
    "embed_cover": False,
    "embed_metadata": False,
    "bili_danmaku": False,
    "remove_source": False,
    # --- v5.2.0 轨道选择 ---
    "video_track": "0",
    "audio_track": "auto",
    "audio_lang": "",
    "keep_all_audio": False,
    "subtitle_tracks": "auto",
    "subtitle_lang": "",
    "subtitle_extract": "",
    "subtitle_convert": "",
    "subtitle_style": "",
    # --- 编码 / 画质 ---
    "quality_mode": "crf",
    "video_crf": "",
    "video_bitrate": "",
    "video_preset": "medium",
    "video_tune": "",
    "bit_depth": "auto",
    "pix_fmt": "auto",
    "resolution": "original",
    "fps": "auto",
    "start_time": "",
    "end_time": "",
    "hardware_fallback": True,
    # --- HDR / 杜比视界 ---
    "hdr_mode": "auto",
    "tonemap": "hable",
    # --- 音频 ---
    "audio_channels": "auto",
    "audio_sample_rate": "auto",
    "loudnorm": False,
    "loudnorm_i": -16.0,
    "loudnorm_tp": -1.5,
    "loudnorm_lra": 11.0,
    # --- 附加产物 / 章节 / 元数据 / 命名 ---
    "screenshots": 0,
    "contact_sheet": False,
    "extract_cover": False,
    "keep_chapters": True,
    "chapters_file": "",
    "metadata_override": {},
    "output_template": "",
    # --- 成片质检 ---
    "verify": True,
}

# 配置键 <-> 后处理选项映射（GUI/API/MCP/worker/链接下载共用一份，避免漏字段）
CFG_TO_OPTION = {
    "post_container": "container",
    "post_audio_only": "audio_only",
    "post_video_codec": "video_codec",
    "post_audio_codec": "audio_codec",
    "post_audio_bitrate": "audio_bitrate",
    "burn_subtitles": "burn_subtitles",
    "embed_subtitles": "embed_subtitles",
    "embed_cover": "embed_cover",
    "embed_metadata": "embed_metadata",
    "bili_danmaku": "bili_danmaku",
    "remove_source": "remove_source",
    "post_video_track": "video_track",
    "post_audio_track": "audio_track",
    "post_audio_lang": "audio_lang",
    "post_keep_all_audio": "keep_all_audio",
    "post_subtitle_tracks": "subtitle_tracks",
    "post_subtitle_lang": "subtitle_lang",
    "post_subtitle_extract": "subtitle_extract",
    "post_subtitle_convert": "subtitle_convert",
    "post_subtitle_style": "subtitle_style",
    "post_quality_mode": "quality_mode",
    "post_video_crf": "video_crf",
    "post_video_bitrate": "video_bitrate",
    "post_video_preset": "video_preset",
    "post_video_tune": "video_tune",
    "post_bit_depth": "bit_depth",
    "post_pix_fmt": "pix_fmt",
    "post_resolution": "resolution",
    "post_fps": "fps",
    "post_start_time": "start_time",
    "post_end_time": "end_time",
    "post_hardware_fallback": "hardware_fallback",
    "post_hdr_mode": "hdr_mode",
    "post_tonemap": "tonemap",
    "post_audio_channels": "audio_channels",
    "post_audio_sample_rate": "audio_sample_rate",
    "post_loudnorm": "loudnorm",
    "post_loudnorm_i": "loudnorm_i",
    "post_loudnorm_tp": "loudnorm_tp",
    "post_loudnorm_lra": "loudnorm_lra",
    "post_screenshots": "screenshots",
    "post_contact_sheet": "contact_sheet",
    "post_extract_cover": "extract_cover",
    "post_keep_chapters": "keep_chapters",
    "post_chapters_file": "chapters_file",
    "post_metadata_override": "metadata_override",
    "post_output_template": "output_template",
    "post_verify": "verify",
}
OPTION_TO_CFG = {v: k for k, v in CFG_TO_OPTION.items()}
# 子进程传播用环境变量（旧 DY_PP_* 名称保持不变，新增字段沿用同一命名规则）
ENV_KEYS = {
    "container": "DY_PP_CONTAINER", "audio_only": "DY_PP_AUDIO_ONLY",
    "video_codec": "DY_PP_VIDEO_CODEC", "audio_codec": "DY_PP_AUDIO_CODEC",
    "audio_bitrate": "DY_PP_AUDIO_BITRATE", "burn_subtitles": "DY_PP_BURN_SUBS",
    "embed_subtitles": "DY_PP_EMBED_SUBS", "embed_cover": "DY_PP_EMBED_COVER",
    "embed_metadata": "DY_PP_EMBED_METADATA", "bili_danmaku": "DY_PP_BILI_DANMAKU",
    "remove_source": "DY_PP_REMOVE_SOURCE",
    "video_track": "DY_PP_VIDEO_TRACK", "audio_track": "DY_PP_AUDIO_TRACK",
    "audio_lang": "DY_PP_AUDIO_LANG", "keep_all_audio": "DY_PP_KEEP_ALL_AUDIO",
    "subtitle_tracks": "DY_PP_SUBTITLE_TRACKS", "subtitle_lang": "DY_PP_SUBTITLE_LANG",
    "subtitle_extract": "DY_PP_SUBTITLE_EXTRACT", "subtitle_convert": "DY_PP_SUBTITLE_CONVERT",
    "subtitle_style": "DY_PP_SUBTITLE_STYLE",
    "quality_mode": "DY_PP_QUALITY_MODE", "video_crf": "DY_PP_VIDEO_CRF",
    "video_bitrate": "DY_PP_VIDEO_BITRATE", "video_preset": "DY_PP_VIDEO_PRESET",
    "video_tune": "DY_PP_VIDEO_TUNE", "bit_depth": "DY_PP_BIT_DEPTH",
    "pix_fmt": "DY_PP_PIX_FMT", "resolution": "DY_PP_RESOLUTION", "fps": "DY_PP_FPS",
    "start_time": "DY_PP_START_TIME", "end_time": "DY_PP_END_TIME",
    "hardware_fallback": "DY_PP_HW_FALLBACK", "hdr_mode": "DY_PP_HDR_MODE",
    "tonemap": "DY_PP_TONEMAP",
    "audio_channels": "DY_PP_AUDIO_CHANNELS", "audio_sample_rate": "DY_PP_AUDIO_SAMPLE_RATE",
    "loudnorm": "DY_PP_LOUDNORM", "loudnorm_i": "DY_PP_LOUDNORM_I",
    "loudnorm_tp": "DY_PP_LOUDNORM_TP", "loudnorm_lra": "DY_PP_LOUDNORM_LRA",
    "screenshots": "DY_PP_SCREENSHOTS", "contact_sheet": "DY_PP_CONTACT_SHEET",
    "extract_cover": "DY_PP_EXTRACT_COVER", "keep_chapters": "DY_PP_KEEP_CHAPTERS",
    "chapters_file": "DY_PP_CHAPTERS_FILE", "metadata_override": "DY_PP_METADATA_OVERRIDE",
    "output_template": "DY_PP_OUTPUT_TEMPLATE", "verify": "DY_PP_VERIFY",
}

# 便携 / 内置预设（partial 即可，应用时会经过 normalize_options 补全默认值）
BUILTIN_PRESETS = {
    "lossless": {
        "container": "auto", "video_codec": "copy", "audio_codec": "copy",
        "embed_metadata": True, "verify": True,
    },
    "mp4-compatible": {
        "container": "mp4", "video_codec": "h264", "video_preset": "fast",
        "video_crf": "21", "audio_codec": "aac", "audio_bitrate": "192k",
        "embed_metadata": True, "verify": True,
    },
    "mobile-720p": {
        "container": "mp4", "video_codec": "h264", "video_preset": "veryfast",
        "video_crf": "24", "resolution": "720", "fps": "30",
        "audio_codec": "aac", "audio_bitrate": "128k",
        "embed_metadata": True, "verify": True,
    },
    "audio-mp3": {
        "container": "mp3", "audio_only": True, "audio_codec": "mp3",
        "audio_bitrate": "192k", "embed_metadata": True, "embed_cover": True,
        "verify": True,
    },
    "archive-mkv": {
        "container": "mkv", "video_codec": "copy", "audio_codec": "copy",
        "embed_subtitles": True, "embed_metadata": True, "keep_chapters": True,
        "verify": True,
    },
    "hevc-compact": {
        "container": "mp4", "video_codec": "h265", "video_preset": "slow",
        "video_crf": "28", "bit_depth": "8", "audio_codec": "aac",
        "audio_bitrate": "160k", "embed_metadata": True, "verify": True,
    },
}

_LANG_ALIASES = {
    "zh": "chi", "zh-cn": "chi", "zh-hans": "chi", "zho": "chi", "chs": "chi", "chi": "chi",
    "zh-tw": "chi", "zh-hant": "chi", "cht": "chi", "tw": "chi", "cn": "chi",
    "en": "eng", "eng": "eng", "en-us": "eng", "en-gb": "eng", "english": "eng",
    "ja": "jpn", "jpn": "jpn", "jp": "jpn", "japanese": "jpn",
    "ko": "kor", "kor": "kor", "kr": "kor", "korean": "kor",
    "fr": "fra", "fra": "fra", "fre": "fra", "de": "deu", "deu": "deu", "ger": "deu",
    "es": "spa", "spa": "spa", "ru": "rus", "rus": "rus", "pt": "por", "por": "por",
    "it": "ita", "ita": "ita", "und": "", "unknown": "", "": "",
}
_TEXT_SUB_CODECS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text", "microdvd",
                    "sami", "realtext", "subviewer", "subviewer1", "vplayer", "scc"}
_BITMAP_SUB_CODECS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub", "dvb_teletext"}


# ======================================================================
# 0. 基础规范化
# ======================================================================
def _clean_bool(v):
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "yes", "on", "是", "开启")


def _norm_text(v, max_len=300):
    return str(v if v is not None else "").replace("\x00", "").replace("\r", " ").replace("\n", " ").strip()[:max_len]


def _norm_lang_list(v):
    if isinstance(v, (list, tuple)):
        parts = [str(x) for x in v]
    else:
        parts = re.split(r"[,，;；\s]+", str(v or ""))
    out = []
    for p in parts:
        key = str(p or "").strip().lower().replace("_", "-")
        if not key:
            continue
        tag = _LANG_ALIASES.get(key, key[:10])
        if tag and tag not in out:
            out.append(tag)
    return ",".join(out)


def _norm_video_track(v):
    s = str(v if v is not None else "").strip().lower()
    if s in ("", "auto", "first", "default"):
        return "0"
    m = re.match(r"^v?:?(\d+)$", s)
    if m:
        return str(int(m.group(1)))
    return "0"


def _norm_audio_track(v):
    s = str(v if v is not None else "").strip().lower()
    if s in ("", "auto", "first", "default"):
        return "auto"
    if s in ("all", "*"):
        return "all"
    m = re.match(r"^a?:?(\d+)$", s)
    if m:
        return str(int(m.group(1)))
    return "auto"


def _norm_subtitle_tracks(v):
    s = str(v if v is not None else "").strip().lower()
    if s in ("", "auto"):
        return "auto"
    if s in ("none", "off", "no", "skip", "disable"):
        return "none"
    if s in ("all", "*"):
        return "all"
    idx = []
    for part in re.split(r"[,，\s]+", s):
        if not part:
            continue
        if part.isdigit():
            idx.append(str(int(part)))
        else:
            return "auto"
    return ",".join(dict.fromkeys(idx)) if idx else "auto"


def _norm_subtitle_extract(v):
    s = str(v if v is not None else "").strip().lower()
    if s in ("", "off", "none", "no"):
        return ""
    if s in ("all", "*", "true", "yes", "on", "1"):
        return "all"
    idx = []
    for part in re.split(r"[,，\s]+", s):
        if not part:
            continue
        if part.isdigit():
            idx.append(str(int(part)))
        else:
            return ""
    return ",".join(dict.fromkeys(idx))


def _norm_subtitle_convert(v):
    s = str(v if v is not None else "").strip().lower().lstrip(".")
    if s in ("", "off", "none", "keep", "auto"):
        return ""
    if s == "webvtt":
        return "vtt"
    return s if s in SUBTITLE_FORMATS else ""


def _norm_pix_fmt(v):
    s = str(v if v is not None else "").strip().lower()
    if s in ("", "auto", "source", "keep"):
        return "auto"
    if s in ("10bit", "yuv420p10", "p010le"):
        return "yuv420p10le"
    return s if s in PIX_FMTS else "auto"


def _norm_bit_depth(v):
    s = str(v if v is not None else "").strip().lower().replace("bit", "")
    if s in ("10", "10le"):
        return "10"
    if s in ("8", "8le"):
        return "8"
    return "auto"


def _norm_resolution(v):
    s = str(v if v is not None else "").strip().lower()
    if s in ("", "auto", "original", "source", "orig", "keep", "原始"):
        return "original"
    m = re.match(r"^(\d{3,4})[pP]?$", s)
    if m:
        h = int(m.group(1))
        return str(h) if 144 <= h <= 4320 else "original"
    m = re.match(r"^(\d{2,4})[x×*](\d{2,4})$", s)
    if m:
        w, h = int(m.group(1)), int(m.group(2))
        if 64 <= w <= 7680 and 64 <= h <= 4320:
            return "%dx%d" % (w, h)
    return "original"


def _norm_fps(v):
    s = str(v if v is not None else "").strip().lower()
    if s in ("", "auto", "source", "original", "keep"):
        return "auto"
    if re.match(r"^\d+(\.\d+)?$", s):
        f = float(s)
        return s if 1 <= f <= 240 else "auto"
    m = re.match(r"^(\d+)/(\d+)$", s)
    if m and int(m.group(1)) > 0 and int(m.group(2)) > 0:
        f = int(m.group(1)) / int(m.group(2))
        return s if 1 <= f <= 240 else "auto"
    return "auto"


def _norm_time(v):
    s = str(v if v is not None else "").strip()
    if not s:
        return ""
    m = re.match(r"^(\d{1,3}):(\d{2}):(\d{2}(?:\.\d+)?)$", s)
    if m:
        # 分/秒必须落在 0..59，拒绝 00:99:00 之类的畸形时间
        if int(m.group(2)) >= 60 or float(m.group(3)) >= 60:
            return ""
        return s
    m = re.match(r"^(\d{1,3}):(\d{2}(?:\.\d+)?)$", s)
    if m:
        if float(m.group(2)) >= 60:
            return ""
        mm = int(m.group(1))
        return "%02d:%02d:%s" % (mm // 60, mm % 60, m.group(2))
    if re.match(r"^\d+(\.\d+)?$", s):
        return s
    return ""


def _norm_bitrate(v, default=""):
    s = str(v if v is not None else "").strip().lower()
    if not s:
        return default
    if re.match(r"^\d{2,5}$", s):
        return s + "k"
    if re.match(r"^\d{2,5}[km]$", s):
        return s
    return default


def _norm_preset(v):
    s = str(v if v is not None else "").strip().lower()
    if s in VIDEO_PRESETS:
        return s
    if re.match(r"^p[1-7]$", s):
        return s
    # 常见别名
    return {
        "normal": "medium", "default": "medium", "high": "slow", "best": "veryslow",
        "low": "fast", "fastest": "ultrafast", "quality": "slow",
    }.get(s, "medium")


def _norm_crf(v):
    s = str(v if v is not None else "").strip()
    if not s or s.lower() in ("auto", "default"):
        return ""
    try:
        n = int(float(s))
    except Exception:
        return ""
    return str(max(0, min(51, n)))


def _norm_sample_rate(v):
    s = str(v if v is not None else "").strip().lower()
    if s in ("", "auto", "source", "keep"):
        return "auto"
    m = re.match(r"^(\d{4,6})$", s)
    if m:
        n = int(m.group(1))
        return str(n) if 4000 <= n <= 192000 else "auto"
    return "auto"


def _norm_channels(v):
    s = str(v if v is not None else "").strip().lower()
    if s in ("", "auto", "source", "keep"):
        return "auto"
    if s in ("1", "mono", "单声道"):
        return "mono"
    if s in ("2", "stereo", "双声道", "立体声"):
        return "stereo"
    return "auto"


def _norm_metadata_override(v):
    if isinstance(v, dict):
        data = v
    elif isinstance(v, str) and v.strip():
        try:
            data = json.loads(v)
        except Exception:
            return {}
    else:
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for k, val in list(data.items())[:30]:
        key = re.sub(r"[^A-Za-z0-9_\- .]", "", str(k or "")).strip()[:40]
        if not key:
            continue
        if isinstance(val, (list, tuple)):
            val = val[0] if val else ""
        s = str(val if val is not None else "").replace("\r", " ").replace("\n", " ").strip()[:500]
        out[key] = s
    return out


def _norm_output_template(v):
    t = _norm_text(v, 200)
    if not t:
        return ""
    if any(ch in t for ch in '\\/:*?"<>|\r\n\t'):
        return ""
    stripped = re.sub(r"\{[^{}]*\}", "", t)
    if "{" in stripped or "}" in stripped:
        return ""
    for name in re.findall(r"\{([^{}]*)\}", t):
        if name.strip() not in TEMPLATE_FIELDS:
            return ""
    return t


def _norm_audio_extract(v):
    # 旧版 GUI 用 "keep" 表示不改容器；normalize 统一成 auto
    s = str(v if v is not None else "").strip().lower()
    return "auto" if s in ("", "keep") else s


def normalize_options(raw=None, env=None):
    """把任意来源的原始选项规范化为完整 dict（未知/非法值回退到安全默认值）。"""
    env = env if env is not None else os.environ
    raw = raw or {}

    def pick(key, env_key, default):
        if key in raw and raw.get(key) not in (None, ""):
            return raw.get(key)
        ev = env.get(env_key)
        if ev not in (None, ""):
            return ev
        return default

    container = str(pick("container", "DY_PP_CONTAINER", "auto") or "auto").strip().lower().lstrip(".")
    container = _norm_audio_extract(container)
    if container not in CONTAINERS:
        container = "auto"
    audio_only_raw = pick("audio_only", "DY_PP_AUDIO_ONLY", False)
    audio_only = _clean_bool(audio_only_raw) or container in AUDIO_CONTAINERS
    vcodec = str(pick("video_codec", "DY_PP_VIDEO_CODEC", "copy") or "copy").strip().lower()
    if vcodec in ("keep", "auto", ""):
        vcodec = "copy"
    if vcodec in ("hevc", "h265_nvenc"):
        vcodec = "h265" if vcodec == "hevc" else "hevc_nvenc"
    if vcodec in ("avc", "h264_cpu"):
        vcodec = "h264"
    if vcodec not in VIDEO_CODECS:
        vcodec = "copy"
    acodec = str(pick("audio_codec", "DY_PP_AUDIO_CODEC", "copy") or "copy").strip().lower()
    if acodec in ("keep", "auto", ""):
        acodec = "copy"
    if acodec not in AUDIO_CODECS:
        acodec = "copy"
    bitrate = str(pick("audio_bitrate", "DY_PP_AUDIO_BITRATE", "192k") or "192k").strip().lower()
    if not re.match(r"^\d{2,4}k?$", bitrate):
        bitrate = "192k"
    if bitrate.isdigit():
        bitrate += "k"
    burn = pick("burn_subtitles", "DY_PP_BURN_SUBS", "")
    if isinstance(burn, bool):
        burn = "auto" if burn else ""
    burn = str(burn or "").strip()

    # --- 新增字段 ---
    video_track = _norm_video_track(pick("video_track", "DY_PP_VIDEO_TRACK", "0"))
    audio_track = _norm_audio_track(pick("audio_track", "DY_PP_AUDIO_TRACK", "auto"))
    audio_lang = _norm_lang_list(pick("audio_lang", "DY_PP_AUDIO_LANG", ""))
    keep_all_audio = _clean_bool(pick("keep_all_audio", "DY_PP_KEEP_ALL_AUDIO", False))
    subtitle_tracks = _norm_subtitle_tracks(pick("subtitle_tracks", "DY_PP_SUBTITLE_TRACKS", "auto"))
    subtitle_lang = _norm_lang_list(pick("subtitle_lang", "DY_PP_SUBTITLE_LANG", ""))
    subtitle_extract = _norm_subtitle_extract(pick("subtitle_extract", "DY_PP_SUBTITLE_EXTRACT", ""))
    subtitle_convert = _norm_subtitle_convert(pick("subtitle_convert", "DY_PP_SUBTITLE_CONVERT", ""))
    subtitle_style = _norm_text(pick("subtitle_style", "DY_PP_SUBTITLE_STYLE", ""), 300)
    subtitle_style = subtitle_style.replace("'", "").replace("\\", "")
    video_bitrate = _norm_bitrate(pick("video_bitrate", "DY_PP_VIDEO_BITRATE", ""), "")
    quality_mode_raw = str(pick("quality_mode", "DY_PP_QUALITY_MODE", "") or "").strip().lower()
    if quality_mode_raw in ("bitrate", "abr", "vbr", "码率"):
        quality_mode = "bitrate"
    elif quality_mode_raw in ("crf", "cq", "quality", "画质"):
        quality_mode = "crf"
    else:
        quality_mode = "bitrate" if video_bitrate else "crf"
    video_crf = _norm_crf(pick("video_crf", "DY_PP_VIDEO_CRF", ""))
    video_preset = _norm_preset(pick("video_preset", "DY_PP_VIDEO_PRESET", "medium"))
    video_tune = str(pick("video_tune", "DY_PP_VIDEO_TUNE", "") or "").strip().lower()
    if video_tune not in VIDEO_TUNES:
        video_tune = ""
    # 兼容旧环境变量名字（bit_depth 也曾写作 10bit 布尔）
    bit_depth_raw = pick("bit_depth", "DY_PP_BIT_DEPTH", "auto")
    bit_depth = _norm_bit_depth(bit_depth_raw)
    pix_fmt = _norm_pix_fmt(pick("pix_fmt", "DY_PP_PIX_FMT", "auto"))
    resolution = _norm_resolution(pick("resolution", "DY_PP_RESOLUTION", "original"))
    fps = _norm_fps(pick("fps", "DY_PP_FPS", "auto"))
    start_time = _norm_time(pick("start_time", "DY_PP_START_TIME", ""))
    end_time = _norm_time(pick("end_time", "DY_PP_END_TIME", ""))
    hdr_mode_raw = str(pick("hdr_mode", "DY_PP_HDR_MODE", "auto") or "auto").strip().lower()
    if hdr_mode_raw in ("tonemap", "sdr", "tonemap_sdr", "转sdr", "色调映射"):
        hdr_mode = "tonemap_sdr"
    elif hdr_mode_raw in ("preserve", "keep", "keep_hdr", "保留"):
        hdr_mode = "preserve"
    else:
        hdr_mode = "auto"
    tonemap = str(pick("tonemap", "DY_PP_TONEMAP", "hable") or "hable").strip().lower()
    if tonemap not in TONEMAP_ALGOS:
        tonemap = "hable"
    audio_channels = _norm_channels(pick("audio_channels", "DY_PP_AUDIO_CHANNELS", "auto"))
    audio_sample_rate = _norm_sample_rate(pick("audio_sample_rate", "DY_PP_AUDIO_SAMPLE_RATE", "auto"))
    loudnorm = _clean_bool(pick("loudnorm", "DY_PP_LOUDNORM", False))

    def _flt(key, env_key, default, lo, hi):
        try:
            val = float(pick(key, env_key, default))
        except Exception:
            val = default
        return max(lo, min(hi, val))

    loudnorm_i = _flt("loudnorm_i", "DY_PP_LOUDNORM_I", -16.0, -70.0, -5.0)
    loudnorm_tp = _flt("loudnorm_tp", "DY_PP_LOUDNORM_TP", -1.5, -9.0, 0.0)
    loudnorm_lra = _flt("loudnorm_lra", "DY_PP_LOUDNORM_LRA", 11.0, 1.0, 50.0)
    try:
        screenshots = int(float(pick("screenshots", "DY_PP_SCREENSHOTS", 0) or 0))
    except Exception:
        screenshots = 0
    screenshots = max(0, min(20, screenshots))
    contact_sheet = _clean_bool(pick("contact_sheet", "DY_PP_CONTACT_SHEET", False))
    extract_cover = _clean_bool(pick("extract_cover", "DY_PP_EXTRACT_COVER", False))
    keep_chapters = _clean_bool(pick("keep_chapters", "DY_PP_KEEP_CHAPTERS", True))
    chapters_file = _norm_text(pick("chapters_file", "DY_PP_CHAPTERS_FILE", ""), 500)
    metadata_override = _norm_metadata_override(pick("metadata_override", "DY_PP_METADATA_OVERRIDE", {}))
    output_template = _norm_output_template(pick("output_template", "DY_PP_OUTPUT_TEMPLATE", ""))
    verify = _clean_bool(pick("verify", "DY_PP_VERIFY", True))
    hardware_fallback = _clean_bool(pick("hardware_fallback", "DY_PP_HW_FALLBACK", True))

    opts = {
        "container": container,
        "audio_only": audio_only,
        "video_codec": vcodec,
        "audio_codec": acodec,
        "audio_bitrate": bitrate,
        "burn_subtitles": burn,
        "embed_subtitles": _clean_bool(pick("embed_subtitles", "DY_PP_EMBED_SUBS", False)),
        "embed_cover": _clean_bool(pick("embed_cover", "DY_PP_EMBED_COVER", False)),
        "embed_metadata": _clean_bool(pick("embed_metadata", "DY_PP_EMBED_METADATA", False)),
        "bili_danmaku": _clean_bool(pick("bili_danmaku", "DY_PP_BILI_DANMAKU", False)),
        "remove_source": _clean_bool(pick("remove_source", "DY_PP_REMOVE_SOURCE", False)),
        "video_track": video_track,
        "audio_track": audio_track,
        "audio_lang": audio_lang,
        "keep_all_audio": keep_all_audio,
        "subtitle_tracks": subtitle_tracks,
        "subtitle_lang": subtitle_lang,
        "subtitle_extract": subtitle_extract,
        "subtitle_convert": subtitle_convert,
        "subtitle_style": subtitle_style,
        "quality_mode": quality_mode,
        "video_crf": video_crf,
        "video_bitrate": video_bitrate,
        "video_preset": video_preset,
        "video_tune": video_tune,
        "bit_depth": bit_depth,
        "pix_fmt": pix_fmt,
        "resolution": resolution,
        "fps": fps,
        "start_time": start_time,
        "end_time": end_time,
        "hardware_fallback": hardware_fallback,
        "hdr_mode": hdr_mode,
        "tonemap": tonemap,
        "audio_channels": audio_channels,
        "audio_sample_rate": audio_sample_rate,
        "loudnorm": loudnorm,
        "loudnorm_i": loudnorm_i,
        "loudnorm_tp": loudnorm_tp,
        "loudnorm_lra": loudnorm_lra,
        "screenshots": screenshots,
        "contact_sheet": contact_sheet,
        "extract_cover": extract_cover,
        "keep_chapters": keep_chapters,
        "chapters_file": chapters_file,
        "metadata_override": metadata_override,
        "output_template": output_template,
        "verify": verify,
    }
    # 容器与编码的硬约束：webm 只接受 vp9/av1 + opus；不能直接 copy 不兼容编码时自动转码
    if not audio_only:
        if container == "webm":
            if opts["video_codec"] == "copy" or opts["video_codec"] not in ("vp9", "av1"):
                opts["video_codec"] = "vp9"
            # WebM 规范只允许 Opus / Vorbis 音频；本软件只提供 Opus 编码器
            if opts["audio_codec"] != "opus":
                opts["audio_codec"] = "opus"
        if container == "mp4" and opts["audio_codec"] == "opus":
            opts["audio_codec"] = "aac"
        # 用户显式设置了画质/编码细节但编码仍是 copy 时，自动切换为 CPU H.264 编码，
    # 避免“设置 CRF/位深/预设却没有任何效果”的隐性 bug。
    if not audio_only and opts["video_codec"] == "copy":
        if (opts["video_crf"] or opts["video_bitrate"] or opts["video_tune"]
                or opts["bit_depth"] != "auto" or opts["pix_fmt"] != "auto"
                or opts["video_preset"] != "medium"):
            opts["video_codec"] = "h264"
    if audio_only:
        if opts["audio_codec"] == "copy":
            # 容器与源编码不匹配时 ffmpeg 会报错；按容器给一个合理默认音频编码
            opts["audio_codec"] = {"mp3": "mp3", "m4a": "aac", "flac": "flac",
                                   "wav": "pcm", "opus": "opus"}.get(container, "aac")
        opts["container"] = container if container in AUDIO_CONTAINERS else "m4a"
        # 纯音频输出时强制编码无法承载视频滤镜，保留基础选项但清空视频轨选择
        opts["video_codec"] = "copy"
    # 视频/音频流编码为 copy 时，声道/采样率/响度处理不会生效（ffmpeg 会忽略 -ac/-ar），
    # 必须自动升级为可编码音频，否则用户设置了却静默无效（成片质检也会失败）。
    if opts["audio_codec"] == "copy":
        if opts["loudnorm"] or opts["audio_channels"] != "auto" or opts["audio_sample_rate"] != "auto":
            opts["audio_codec"] = "opus" if opts["container"] == "webm" else "aac"
    if not opts["output_template"]:
        opts["output_template"] = ""
    return opts


def validate_options(raw=None, env=None):
    """严格校验用户原始输入，返回中文错误列表（normalize 会静默回退，不适合提示用户）。"""
    env = env if env is not None else os.environ
    raw = raw or {}
    errs = []

    def pick(key, env_key, default=None):
        if key in raw and raw.get(key) not in (None, ""):
            return raw.get(key)
        ev = env.get(env_key)
        if ev not in (None, ""):
            return ev
        return default

    container = str(pick("container", "DY_PP_CONTAINER", "auto") or "auto").strip().lower().lstrip(".")
    if _norm_audio_extract(container) not in CONTAINERS:
        errs.append("不支持的目标容器：%s" % container)
    vcodec = str(pick("video_codec", "DY_PP_VIDEO_CODEC", "copy") or "copy").strip().lower()
    if vcodec not in ("keep", "auto", "hevc", "avc", "h264_cpu", "h265_nvenc") and vcodec not in VIDEO_CODECS:
        errs.append("不支持的视频编码：%s" % vcodec)
    acodec = str(pick("audio_codec", "DY_PP_AUDIO_CODEC", "copy") or "copy").strip().lower()
    if acodec not in ("keep", "auto") and acodec not in AUDIO_CODECS:
        errs.append("不支持的音频编码：%s" % acodec)
    for key, env_key, label, pat in (
        ("audio_bitrate", "DY_PP_AUDIO_BITRATE", "音频码率", r"^\d{2,4}k?$"),
        ("video_bitrate", "DY_PP_VIDEO_BITRATE", "视频码率", r"^\d{2,5}[km]?$"),
    ):
        val = str(pick(key, env_key, "") or "").strip().lower()
        if val and not re.match(pat, val):
            errs.append("%s格式无效：%s（示例 192k / 2500k / 4m）" % (label, val))
    vbt = str(pick("video_bitrate", "DY_PP_VIDEO_BITRATE", "") or "").strip()
    if len(vbt) > 1 and vbt[-1].lower() in ("k", "m"):
        try:
            num = float(vbt[:-1])
            lim = 200000 if vbt[-1].lower() == "k" else 200
            if not (1 <= num <= lim):
                errs.append("视频码率超出合理范围：%s" % vbt)
        except Exception:
            pass
    crf = str(pick("video_crf", "DY_PP_VIDEO_CRF", "") or "").strip()
    if crf and crf.lower() not in ("auto", "default"):
        try:
            if not (0 <= int(float(crf)) <= 51):
                errs.append("CRF 必须在 0-51 之间：%s" % crf)
        except Exception:
            errs.append("CRF 必须是数字：%s" % crf)
    preset = str(pick("video_preset", "DY_PP_VIDEO_PRESET", "medium") or "medium").strip().lower()
    if preset not in VIDEO_PRESETS and not re.match(r"^p[1-7]$", preset) and preset not in (
            "normal", "default", "high", "best", "low", "fastest", "quality"):
        errs.append("不支持的编码预设：%s" % preset)
    tune = str(pick("video_tune", "DY_PP_VIDEO_TUNE", "") or "").strip().lower()
    if tune not in VIDEO_TUNES:
        errs.append("不支持的 tune 参数：%s" % tune)
    bit_depth = str(pick("bit_depth", "DY_PP_BIT_DEPTH", "auto") or "auto").strip().lower()
    if _norm_bit_depth(bit_depth) not in BIT_DEPTHS:
        errs.append("位深仅支持 auto/8/10：%s" % bit_depth)
    elif bit_depth not in ("", "auto", "8", "10", "8bit", "10bit", "auto"):
        errs.append("位深仅支持 auto/8/10：%s" % bit_depth)
    pf = str(pick("pix_fmt", "DY_PP_PIX_FMT", "auto") or "auto").strip().lower()
    if _norm_pix_fmt(pf) not in PIX_FMTS:
        errs.append("不支持的像素格式：%s（支持 auto/yuv420p/yuv420p10le/yuv422p10le/yuv444p/yuv444p10le）" % pf)
    res = str(pick("resolution", "DY_PP_RESOLUTION", "original") or "original").strip().lower()
    if _norm_resolution(res) == "original" and res not in (
            "", "auto", "original", "source", "orig", "keep", "原始"):
        errs.append("分辨率格式无效：%s（示例 1080 / 720 / 1920x1080）" % res)
    fps = str(pick("fps", "DY_PP_FPS", "auto") or "auto").strip().lower()
    if _norm_fps(fps) == "auto" and fps not in ("", "auto", "source", "original", "keep"):
        errs.append("帧率格式无效：%s（示例 30 / 60 / 30000/1001）" % fps)
    st = str(pick("start_time", "DY_PP_START_TIME", "") or "").strip()
    et = str(pick("end_time", "DY_PP_END_TIME", "") or "").strip()
    if st and not _norm_time(st):
        errs.append("开始时间格式无效：%s（示例 00:00:05 或 12.5）" % st)
    if et and not _norm_time(et):
        errs.append("结束时间格式无效：%s（示例 00:01:00 或 60）" % et)
    st2, et2 = _norm_time(st), _norm_time(et)
    if st2 and et2 and _time_to_seconds(et2) <= _time_to_seconds(st2):
        errs.append("结束时间必须大于开始时间")
    hdr = str(pick("hdr_mode", "DY_PP_HDR_MODE", "auto") or "auto").strip().lower()
    if hdr not in ("auto", "preserve", "tonemap_sdr", "tonemap", "sdr", "keep", "keep_hdr", "保留", "转sdr", "色调映射") \
            and hdr not in HDR_MODES:
        errs.append("HDR 模式无效：%s（auto/preserve/tonemap_sdr）" % hdr)
    tm = str(pick("tonemap", "DY_PP_TONEMAP", "hable") or "hable").strip().lower()
    if tm not in TONEMAP_ALGOS:
        errs.append("tone-mapping 算法无效：%s" % tm)
    ch = str(pick("audio_channels", "DY_PP_AUDIO_CHANNELS", "auto") or "auto").strip().lower()
    if ch not in ("", "auto", "source", "keep", "1", "2", "mono", "stereo", "单声道", "双声道", "立体声"):
        errs.append("声道设置仅支持 auto/mono/stereo：%s" % ch)
    sr = str(pick("audio_sample_rate", "DY_PP_AUDIO_SAMPLE_RATE", "auto") or "auto").strip().lower()
    if _norm_sample_rate(sr) == "auto" and sr not in ("", "auto", "source", "keep"):
        errs.append("采样率无效：%s（示例 44100 / 48000）" % sr)
    if _clean_bool(pick("loudnorm", "DY_PP_LOUDNORM", False)):
        for key, env_key, label, lo, hi in (
            ("loudnorm_i", "DY_PP_LOUDNORM_I", "响度目标 I", -70, -5),
            ("loudnorm_tp", "DY_PP_LOUDNORM_TP", "真峰值 TP", -9, 0),
            ("loudnorm_lra", "DY_PP_LOUDNORM_LRA", "响度范围 LRA", 1, 50),
        ):
            try:
                v = float(pick(key, env_key, {"loudnorm_i": -16, "loudnorm_tp": -1.5, "loudnorm_lra": 11}[key]))
                if not (lo <= v <= hi):
                    errs.append("%s 超出范围 %s..%s：%s" % (label, lo, hi, v))
            except Exception:
                errs.append("%s 必须是数字" % label)
    try:
        n = int(float(pick("screenshots", "DY_PP_SCREENSHOTS", 0) or 0))
        if not (0 <= n <= 20):
            errs.append("截图数量必须在 0-20 之间：%s" % n)
    except Exception:
        errs.append("截图数量必须是 0-20 的整数")
    sc = str(pick("subtitle_convert", "DY_PP_SUBTITLE_CONVERT", "") or "").strip().lower()
    if sc and sc not in ("off", "none", "keep", "auto", "srt", "ass", "vtt", "webvtt"):
        errs.append("字幕转换目标仅支持 srt/ass/vtt：%s" % sc)
    ex = str(pick("subtitle_extract", "DY_PP_SUBTITLE_EXTRACT", "") or "").strip().lower()
    if ex and ex not in ("off", "none", "no", "all", "*", "true", "yes", "on", "1"):
        if any(not p.isdigit() for p in re.split(r"[,，\s]+", ex) if p):
            errs.append("提取字幕轨道格式无效：%s（示例 all 或 0,1）" % ex)
    tr = str(pick("subtitle_tracks", "DY_PP_SUBTITLE_TRACKS", "auto") or "auto").strip().lower()
    if tr not in ("", "auto", "none", "off", "no", "skip", "disable", "all", "*"):
        if any(not p.isdigit() for p in re.split(r"[,，\s]+", tr) if p):
            errs.append("内嵌字幕轨道格式无效：%s（示例 auto/none/all/0,1）" % tr)
    at = str(pick("audio_track", "DY_PP_AUDIO_TRACK", "auto") or "auto").strip().lower()
    if at not in ("", "auto", "first", "default", "all", "*") and not re.match(r"^a?:?\d+$", at):
        errs.append("音频轨道格式无效：%s（示例 auto/0/1/all）" % at)
    vt = str(pick("video_track", "DY_PP_VIDEO_TRACK", "0") or "0").strip().lower()
    if vt not in ("", "auto", "first", "default") and not re.match(r"^v?:?\d+$", vt):
        errs.append("视频轨道格式无效：%s（示例 0/1）" % vt)
    tpl_raw = str(pick("output_template", "DY_PP_OUTPUT_TEMPLATE", "") or "").strip()
    if tpl_raw and not _norm_output_template(tpl_raw):
        errs.append("命名模板无效：%s（仅支持字段 %s，不能含路径分隔符）" % (
            tpl_raw[:80], "/".join("{%s}" % f for f in TEMPLATE_FIELDS)))
    mo_raw = pick("metadata_override", "DY_PP_METADATA_OVERRIDE", None)
    if mo_raw not in (None, "", {}):
        if isinstance(mo_raw, dict):
            pass
        elif isinstance(mo_raw, str):
            try:
                parsed = json.loads(mo_raw)
                if not isinstance(parsed, dict):
                    errs.append("元数据覆盖必须是 JSON 对象，例如 {\"title\":\"标题\"}")
            except Exception:
                errs.append("元数据覆盖不是合法 JSON")
        else:
            errs.append("元数据覆盖必须是 JSON 对象或字典")
    cf = str(pick("chapters_file", "DY_PP_CHAPTERS_FILE", "") or "").strip()
    if cf and not os.path.isfile(os.path.abspath(os.path.expanduser(cf))):
        errs.append("章节文件不存在：%s" % cf)
    return errs


def needs_processing(opts):
    o = opts or {}
    if (o.get("audio_only") or (o.get("container") not in (None, "", "auto"))
            or o.get("video_codec", "copy") != "copy" or o.get("audio_codec", "copy") != "copy"
            or str(o.get("burn_subtitles") or "").strip()
            or o.get("embed_subtitles") or o.get("embed_cover") or o.get("embed_metadata")):
        return True
    for key in ("video_track", "audio_track", "audio_lang", "keep_all_audio", "subtitle_tracks",
                "subtitle_lang", "subtitle_extract", "subtitle_convert", "subtitle_style",
                "quality_mode", "video_crf", "video_bitrate", "video_preset", "video_tune",
                "bit_depth", "pix_fmt", "resolution", "fps", "start_time", "end_time",
                "hdr_mode", "tonemap", "audio_channels", "audio_sample_rate", "loudnorm",
                "screenshots", "contact_sheet", "extract_cover", "chapters_file", "output_template"):
        val = o.get(key)
        dflt = DEFAULT_POST_OPTIONS.get(key)
        if val not in (None, "", False, 0, 0.0, "auto", "original", "crf", "medium", "hable", "0"):
            if key == "audio_track" and val == "auto":
                continue
            if key == "subtitle_tracks" and val in ("auto", "none"):
                continue
            if key == "hdr_mode" and val in ("auto", "preserve"):
                continue
            if val != dflt:
                return True
    if o.get("metadata_override"):
        return True
    if o.get("keep_chapters") is False:
        return True
    # 仅关闭成片质检不触发转码
    return False


def option_key_for(key):
    """把选项名 / 配置键(post_*) / 旧别名统一解析为规范选项名；未知返回空串。"""
    k = str(key or "").strip()
    if not k:
        return ""
    if k in DEFAULT_POST_OPTIONS:
        return k
    if k in CFG_TO_OPTION:
        return CFG_TO_OPTION[k]
    if k == "post_remove_source":
        return "remove_source"
    if k.startswith("post_") and k[5:] in DEFAULT_POST_OPTIONS:
        return k[5:]
    pk = k if k.startswith("post_") else "post_" + k
    if pk in CFG_TO_OPTION:
        return CFG_TO_OPTION[pk]
    if pk == "post_remove_source":
        return "remove_source"
    return ""


def options_from_config(cfg):
    """从完整配置 dict 提取后处理原始选项（兼容旧 post_remove_source 别名）。"""
    cfg = cfg or {}
    raw = {}
    for ck, opt in CFG_TO_OPTION.items():
        if ck in cfg:
            raw[opt] = cfg.get(ck)
    if "post_remove_source" in cfg:
        # 旧键名优先于规范键：load_config/save_config 会同步两者；API 只改旧键时不能被旧值覆盖
        raw["remove_source"] = cfg.get("post_remove_source")
    return raw


def config_from_options(opts):
    """把规范化后的后处理选项映射回完整配置键（含旧键名与别名）。"""
    o = normalize_options(opts, env={})
    out = {ck: copy.deepcopy(o.get(opt)) for ck, opt in CFG_TO_OPTION.items()}
    out["post_remove_source"] = o.get("remove_source", False)
    return out


def apply_options_to_config(cfg, opts):
    cfg = cfg if isinstance(cfg, dict) else {}
    cfg.update(config_from_options(opts))
    return cfg


# ======================================================================
# 1. 预设管理
# ======================================================================
def _presets_file(path=""):
    if path:
        return os.path.abspath(os.path.expanduser(str(path)))
    envp = os.environ.get("DY_PP_PRESETS_FILE")
    if envp:
        return os.path.abspath(os.path.expanduser(envp))
    try:
        import app_core
        root = getattr(app_core, "CAPTURE_ROOT", "") or os.path.join(os.path.expanduser("~"), ".video_cache_grabber")
        return os.path.join(root, "postprocess_presets.json")
    except Exception:
        return os.path.join(os.path.expanduser("~"), ".video_cache_grabber", "postprocess_presets.json")


def _valid_preset_name(name):
    s = str(name or "").strip()
    if s in (".", ".."):
        return False
    return bool(re.match(r"^[\w\u4e00-\u9fff .\-]{1,40}$", s))


def _is_builtin_preset_name(name):
    s = str(name or "").strip().lower()
    return any(s == str(k).strip().lower() for k in BUILTIN_PRESETS)


def load_presets(path=""):
    """读取用户预设（返回 name -> 原始选项 dict）；损坏文件不崩溃；屏蔽内置同名。"""
    fp = _presets_file(path)
    try:
        with open(fp, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return {}
    if isinstance(data, dict) and isinstance(data.get("presets"), dict):
        src = data["presets"]
    elif isinstance(data, dict):
        src = data
    else:
        return {}
    out = {}
    for k, v in src.items():
        name = str(k or "").strip()
        if isinstance(v, dict) and _valid_preset_name(name) and not _is_builtin_preset_name(name):
            out[name] = v
    return out


def save_presets(presets, path=""):
    fp = _presets_file(path)
    os.makedirs(os.path.dirname(fp) or ".", exist_ok=True)
    clean = {}
    for k, v in (presets or {}).items():
        name = str(k or "").strip()
        if _valid_preset_name(name) and isinstance(v, dict) and not _is_builtin_preset_name(name):
            clean[name] = v
    tmp = fp + ".tmp.%d.%d" % (os.getpid(), int(time.time() * 1000000))
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "presets": clean}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, fp)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        raise
    return fp


def list_presets(path=""):
    """返回 {name: {"builtin": bool, "options": dict}}，内置在前、用户在后。"""
    out = {}
    for k, v in BUILTIN_PRESETS.items():
        out[k] = {"builtin": True, "options": normalize_options(v, env={})}
    for k, v in load_presets(path).items():
        out[k] = {"builtin": False, "options": normalize_options(v, env={})}
    return out


def get_preset(name, path=""):
    name = str(name or "").strip()
    if name in BUILTIN_PRESETS:
        return normalize_options(BUILTIN_PRESETS[name], env={})
    up = load_presets(path)
    if name in up:
        return normalize_options(up[name], env={})
    return None


def save_preset(name, opts, path=""):
    if not _valid_preset_name(name):
        raise ValueError("预设名称无效（1-40 位中英文/数字/空格/._-）")
    if _is_builtin_preset_name(name):
        raise ValueError("不能覆盖内置预设：%s" % str(name).strip())
    presets = load_presets(path)
    presets[str(name).strip()] = normalize_options(opts, env={})
    return save_presets(presets, path)


def delete_preset(name, path=""):
    name = str(name or "").strip()
    if _is_builtin_preset_name(name):
        raise ValueError("内置预设不可删除：%s" % name)
    presets = load_presets(path)
    if name not in presets:
        return False
    del presets[name]
    save_presets(presets, path)
    return True


def apply_preset_to_config(cfg, name, path=""):
    preset = get_preset(name, path)
    if preset is None:
        return None
    cfg = cfg if isinstance(cfg, dict) else {}
    cfg.update(config_from_options(preset))
    cfg["post_preset"] = str(name).strip()
    return cfg


# ======================================================================
# 2. 字幕 / 封面 / 信息 / 时间 / 轨道辅助
# ======================================================================
def _escape_sub_path(path):
    p = os.path.abspath(path).replace("\\", "/")
    # subtitles 滤镜参数里冒号/单引号/逗号/分号/方括号都有语法含义，统一反斜杠转义
    p = p.replace(":", "\\:").replace("'", "\\'").replace(",", "\\,")\
        .replace(";", "\\;").replace("[", "\\[").replace("]", "\\]")
    return p


def _infer_sub_lang(path):
    name = os.path.basename(str(path or "")).lower()
    stem = os.path.splitext(name)[0]
    # 先找点号/下划线/空格分隔的 token；兼容中文关键词
    for key, tag in (("简体", "chi"), ("简中", "chi"), ("繁中", "chi"), ("繁体", "chi"),
                     ("中文", "chi"), ("中字", "chi"), ("english", "eng"), ("japanese", "jpn"),
                     ("korean", "kor")):
        if key in name:
            return tag
    tokens = [t for t in re.split(r"[._\-\s\[\]()]+", stem) if t]
    for tok in reversed(tokens):
        key = tok.strip().lower().replace("_", "-")
        if key in _LANG_ALIASES and _LANG_ALIASES[key]:
            return _LANG_ALIASES[key]
    return ""


def _lang_matches(lang, wanted_csv):
    wanted = [x for x in str(wanted_csv or "").split(",") if x]
    if not wanted:
        return True
    norm = _LANG_ALIASES.get(str(lang or "").strip().lower(), str(lang or "").strip().lower())
    if not norm:
        return False
    return norm in wanted or str(lang or "").strip().lower() in wanted


def _sidecar_subs(src, override=""):
    base, ext = os.path.splitext(src)
    if isinstance(override, (list, tuple)):
        return [os.path.abspath(str(p)) for p in override if str(p) and os.path.isfile(str(p))]
    if override is True:
        override = "auto"
    if override and str(override).strip() and str(override).strip().lower() != "auto":
        p = os.path.abspath(str(override).strip())
        return [p] if os.path.isfile(p) else []
    out = []
    try:
        for name in sorted(os.listdir(os.path.dirname(src) or ".")):
            low = name.lower()
            if not low.endswith((".srt", ".ass", ".vtt", ".ssa")):
                continue
            stem = os.path.splitext(name)[0]
            if stem == os.path.basename(base) or stem.startswith(os.path.basename(base) + "."):
                out.append(os.path.join(os.path.dirname(src) or ".", name))
    except Exception:
        pass
    return out


def _select_sidecar_subs(files, lang_filter=""):
    files = list(files or [])
    if not lang_filter:
        return files
    matched = [f for f in files if _lang_matches(_infer_sub_lang(f), lang_filter)]
    return matched


def _sidecar_cover(src, override=""):
    if override and str(override).strip().lower() != "auto":
        p = os.path.abspath(str(override).strip())
        return p if os.path.isfile(p) else ""
    base, _ = os.path.splitext(src)
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        for cand in (base + ext, base + ".cover" + ext, base + ".thumb" + ext):
            if os.path.isfile(cand):
                return cand
    try:
        d = os.path.dirname(src) or "."
        b = os.path.basename(base)
        for name in sorted(os.listdir(d)):
            low = name.lower()
            if os.path.splitext(name)[0].startswith(b) and low.endswith((".jpg", ".jpeg", ".png", ".webp")):
                return os.path.join(d, name)
    except Exception:
        pass
    return ""


def _load_info_dict(info):
    if isinstance(info, dict):
        return info
    if isinstance(info, str) and os.path.isfile(info):
        try:
            with open(info, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}


def _load_info_meta(info):
    data = _load_info_dict(info)
    meta = {}
    if not isinstance(data, dict):
        return meta
    mapping = {
        "title": data.get("title"), "artist": data.get("uploader") or data.get("artist"),
        "album": data.get("album") or data.get("playlist_title"),
        "comment": data.get("description") or data.get("webpage_url"),
        "date": data.get("upload_date") or data.get("release_date"),
        "genre": data.get("genre"),
        "track": data.get("track") or data.get("playlist_index"),
    }
    for k, v in mapping.items():
        if isinstance(v, (list, tuple)):
            v = v[0] if v else ""
        s = str(v or "").replace("\r", " ").replace("\n", " ").strip()
        if s:
            meta[k] = s[:500]
    return meta


def _time_to_seconds(v):
    s = str(v or "").strip()
    if not s:
        return 0.0
    if re.match(r"^\d+(\.\d+)?$", s):
        try:
            return float(s)
        except Exception:
            return 0.0
    m = re.match(r"^(\d{1,3}):(\d{2}):(\d{2}(?:\.\d+)?)$", s)
    if m:
        h, mm, ss = int(m.group(1)), int(m.group(2)), float(m.group(3))
        if mm >= 60 or ss >= 60:
            return 0.0
        return h * 3600 + mm * 60 + ss
    m = re.match(r"^(\d{1,3}):(\d{2}(?:\.\d+)?)$", s)
    if m:
        mm, ss = int(m.group(1)), float(m.group(2))
        if ss >= 60:
            return 0.0
        return mm * 60 + ss
    return 0.0


def _parse_track_indices(spec, n_streams):
    s = str(spec or "").strip().lower()
    if s in ("", "auto", "all", "*"):
        return list(range(n_streams))
    out = []
    for p in re.split(r"[,，\s]+", s):
        if not p:
            continue
        if p.isdigit():
            i = int(p)
            if 0 <= i < n_streams and i not in out:
                out.append(i)
    return out


def _select_video_stream(o, probe):
    """按 video_track 选择用于尺寸/HDR/模板的正片视频流 dict（找不到时回退第一条）。"""
    vs = (probe or {}).get("video_streams") or []
    if not vs:
        return {}
    try:
        idx = int(str((o or {}).get("video_track") or "0").strip() or 0)
    except Exception:
        idx = 0
    return vs[idx] if 0 <= idx < len(vs) else vs[0]


def _select_audio_track(o, probe):
    """返回音频轨相对索引（0-based）或 'all'。"""
    spec = str(o.get("audio_track") or "auto").strip().lower()
    if spec == "all" or o.get("keep_all_audio"):
        return "all"
    if spec.isdigit():
        return int(spec)
    audio_streams = (probe or {}).get("audio_streams") or []
    if not audio_streams:
        return 0
    lang_wanted = o.get("audio_lang") or ""
    if lang_wanted:
        for i, st in enumerate(audio_streams):
            if _lang_matches(st.get("language"), lang_wanted):
                return i
    # 优先默认轨（如果 probe 解析到 default 标记）
    for i, st in enumerate(audio_streams):
        if st.get("default"):
            return i
    return 0


def _selected_embedded_subs(o, probe):
    """返回选中的内嵌字幕流 dict 列表（带 track 相对索引）。"""
    if not o.get("embed_subtitles"):
        return []
    spec = str(o.get("subtitle_tracks") or "auto").strip().lower()
    if spec in ("none", "off", "no", "skip", "disable"):
        return []
    subs = list((probe or {}).get("subtitle_streams") or [])
    if not subs:
        return []
    container = str(o.get("container") or "auto").lower()
    text_only = container in ("mp4", "mov", "webm")

    def _text_compatible(streams):
        if not text_only:
            return list(streams)
        return [s for s in streams if str(s.get("codec") or "").lower() not in _BITMAP_SUB_CODECS]

    if spec in ("", "auto", "all", "*"):
        cands = list(subs)
        if o.get("subtitle_lang"):
            # 指定语言后严格按语言过滤，没匹配到就一条都不嵌（不再偷偷回退成全部语言）
            cands = [s for s in cands if _lang_matches(s.get("language"), o.get("subtitle_lang"))]
        return _text_compatible(cands)
    idxs = _parse_track_indices(spec, len(subs))
    # 显式指定的轨道同样按容器过滤：MP4/MOV/WebM 不能装位图字幕，过滤后为空就不嵌
    return _text_compatible([subs[i] for i in idxs if 0 <= i < len(subs)])


def _render_output_name(template, info_data, probe, o, src, out_ext):
    data = info_data if isinstance(info_data, dict) else {}
    src_base = os.path.splitext(os.path.basename(src))[0]
    height = ""
    width = ""
    vcodec_guess = ""
    if probe:
        vfirst = _select_video_stream(o, probe)
        if vfirst:
            height = str(vfirst.get("height") or "")
            width = str(vfirst.get("width") or "")
            vcodec_guess = str(vfirst.get("codec") or "")
    res = str(o.get("resolution") or "original")
    if res.isdigit():
        height = res
    elif "x" in res:
        try:
            width, height = res.split("x", 1)
        except Exception:
            pass
    site = data.get("extractor_key") or data.get("extractor") or data.get("site") or ""
    uploader = data.get("uploader") or data.get("channel") or data.get("artist") or ""
    date = data.get("upload_date") or data.get("release_date") or ""
    date = re.sub(r"[^0-9\-]", "", str(date or ""))[:10]
    quality = (height + "p") if str(height).isdigit() else ""
    # 模板里的 {vcodec}/{acodec}：编码为 copy 时回退到源文件实际编码，而不是输出字符串 "copy"
    vcodec_opt = str(o.get("video_codec") or "copy")
    acodec_opt = str(o.get("audio_codec") or "copy")
    _vmap = {"avc": "h264", "h264": "h264", "hevc": "h265", "h265": "h265",
             "vp8": "vp8", "vp9": "vp9", "av1": "av1"}
    _amap = {"aac": "aac", "mp3": "mp3", "opus": "opus", "flac": "flac",
             "vorbis": "vorbis", "pcm_s16le": "pcm", "pcm_s24le": "pcm", "pcm_f32le": "pcm"}
    if vcodec_opt == "copy":
        raw_v = str(vcodec_guess or "").lower()
        vcodec_opt = _vmap.get(raw_v, raw_v or "copy")
    if acodec_opt == "copy":
        raw_a = ""
        if probe:
            _aus = probe.get("audio_streams") or []
            if _aus:
                raw_a = str(_aus[0].get("codec") or "").lower()
        acodec_opt = _amap.get(raw_a, raw_a or "copy")
    elif probe:
        _sel_a = _select_audio_track(o, probe)
        _aus2 = probe.get("audio_streams") or []
        if _aus2:
            _ai = 0 if _sel_a in ("all", "auto") else int(_sel_a)
            if 0 <= _ai < len(_aus2):
                raw_a = str(_aus2[_ai].get("codec") or "").lower()
                acodec_opt = _amap.get(raw_a, raw_a or acodec_opt)
    vals = {
        "title": str(data.get("title") or src_base),
        "id": str(data.get("id") or ""),
        "site": str(site),
        "uploader": str(uploader),
        "date": str(date),
        "quality": str(quality),
        "height": str(height),
        "width": str(width),
        "vcodec": vcodec_opt,
        "acodec": acodec_opt,
        "container": str(out_ext or ""),
        "orig_name": src_base,
    }

    def repl(m):
        key = m.group(1).strip()
        v = vals.get(key, "")
        # 每个字段单独清理非法文件名字符，避免路径穿越
        v = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(v))
        v = re.sub(r"\s+", " ", v).strip(" .")
        return v[:120]

    name = re.sub(r"\{([^{}]*)\}", repl, template)
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    name = name[:180].strip(" .") or src_base
    # 不能只判断名字里有没有 "."：像 "v1.0_{title}" 里的版本号点号不是扩展名。
    # 必须确认末尾是已知媒体扩展名，否则补上目标扩展名（否则 ffmpeg 无法推断容器格式）。
    known_exts = set(CONTAINERS) - {"auto"}
    known_exts.update({"m4v", "ts", "m2ts", "mpg", "mpeg", "avi", "flv", "wmv", "3gp", "ogg",
                       "mka", "mks", "aiff", "aif", "alac", "oga"})
    cur_ext = os.path.splitext(name)[1].lstrip(".").lower()
    want_ext = (out_ext or "mp4").lstrip(".").lower()
    if cur_ext in known_exts:
        # 模板如果写了别的媒体扩展名，以真实输出容器为准改名，避免 MKV 内容装成 .mp4
        if cur_ext != want_ext:
            name = name[:-(len(cur_ext) + 1)] + "." + want_ext
    else:
        name = name + "." + want_ext
    return name


# ======================================================================
# 3. 媒体探测（ffmpeg -i 解析，不依赖 ffprobe）与成片质检
# ======================================================================
def _parse_stream_paren_color(color_info):
    """解析 ffmpeg 的 color 括号，如 'tv, bt2020nc/bt2020/smpte2084, progressive'。"""
    out = {"range": "", "space": "", "primaries": "", "transfer": ""}
    parts = [p.strip() for p in str(color_info or "").split(",")]
    if not parts:
        return out
    for p in parts:
        if p in ("tv", "pc", "limited", "full"):
            out["range"] = p
        elif "/" in p:
            seg = p.split("/")
            if len(seg) >= 3:
                out["space"], out["primaries"], out["transfer"] = seg[0], seg[1], seg[2]
    return out


def _parse_channels(text):
    t = str(text or "").lower()
    if "mono" in t:
        return 1
    if "stereo" in t:
        return 2
    m = re.search(r"(\d+\.\d+)", t)
    if m:
        try:
            return int(round(float(m.group(1)))) + 1
        except Exception:
            pass
    m = re.search(r"(\d+)\s+channels", t)
    if m:
        return int(m.group(1))
    return 0


def probe_media(path, ffmpeg="ffmpeg", timeout=30):
    """不依赖 ffprobe 的媒体探测：运行 `ffmpeg -hide_banner -i` 解析 stderr。

    返回 {ok, error, path, format, duration, video_streams, audio_streams,
          subtitle_streams, chapters, is_hdr, dolby_vision}。
    """
    info = {"ok": False, "error": "", "path": str(path or ""), "format": "", "duration": 0.0,
            "video_streams": [], "audio_streams": [], "subtitle_streams": [],
            "attached_pics": [], "_attached_tracks": [],
            "chapters": 0, "is_hdr": False, "dolby_vision": False}
    p = str(path or "")
    if not p or not os.path.isfile(p):
        info["error"] = "文件不存在"
        return info
    ff = str(ffmpeg or "")
    if not ff:
        info["error"] = "未提供 ffmpeg"
        return info
    try:
        r = subprocess.run([ff, "-hide_banner", "-i", os.path.abspath(p)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=timeout)
        raw = (r.stderr or b"").decode("utf-8", "replace")
    except Exception as e:
        info["error"] = "探测失败: " + repr(e)[:160]
        return info
    if not raw.strip():
        info["error"] = "ffmpeg 未返回媒体信息"
        return info
    info["ok"] = True
    mdur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", raw)
    if mdur:
        info["duration"] = int(mdur.group(1)) * 3600 + int(mdur.group(2)) * 60 + float(mdur.group(3))
    mfmt = re.search(r"Input #0,\s*([^,]+)", raw)
    if mfmt:
        info["format"] = mfmt.group(1).strip().lower()
    info["chapters"] = len(re.findall(r"^\s*Chapter #0:\d+", raw, re.M))
    info["dolby_vision"] = bool(re.search(r"DOVI|Dolby Vision|\b(?:dvhe|dvh1|dav1)\b", raw, re.I))

    stream_re = re.compile(
        r"^\s*Stream #0:(\d+)(?:\[[^\]]*\])?(?:\(([^)]*)\))?:\s*(Video|Audio|Subtitle|Data|Attachment):\s*([^,]+?)(?:,\s*(.*))?$")
    meta_re = re.compile(r"^\s{4,}([A-Za-z_]+)\s*:\s*(.*)$")
    current = None
    v_pos = 0
    lines = raw.splitlines()
    for line in lines:
        ms = stream_re.match(line)
        if ms:
            gidx, glang, kind, codec_raw, rest = ms.groups()
            rest = rest or ""
            codec = re.split(r"\s+\(", codec_raw.strip())[0].strip().lower()
            lang = (glang or "").strip().lower()
            if lang == "und":
                lang = ""
            st = {
                "index": int(gidx), "kind": kind.lower(), "codec": codec,
                "language": _LANG_ALIASES.get(lang, lang) if lang else "",
                "raw_language": lang, "title": "", "default": bool(re.search(r"\((?:default|default\.)\)", rest)),
            }
            if kind == "Video":
                pm = re.search(r"(\d{2,5})x(\d{2,5})", rest)
                if pm:
                    st["width"], st["height"] = int(pm.group(1)), int(pm.group(2))
                else:
                    st["width"], st["height"] = 0, 0
                pfm = re.match(r"^\s*([A-Za-z0-9_]+)(?:\(([^)]*)\))?", rest)
                if pfm:
                    st["pix_fmt"] = pfm.group(1).lower()
                    color_info = pfm.group(2) or ""
                else:
                    st["pix_fmt"] = ""
                    color_info = ""
                colors = _parse_stream_paren_color(color_info)
                st.update({"color_range": colors["range"], "color_space": colors["space"],
                           "color_primaries": colors["primaries"], "color_transfer": colors["transfer"]})
                fm = re.search(r"([\d.]+)\s+fps", rest)
                if not fm:
                    fm = re.search(r"([\d.]+)\s+tbr", rest)
                try:
                    st["fps"] = float(fm.group(1)) if fm else 0.0
                except Exception:
                    st["fps"] = 0.0
                st["attached_pic"] = bool(re.search(r"attached\s*pic|\(attached pic\)", rest, re.I))
                transfer = colors["transfer"].lower()
                pix = st["pix_fmt"]
                bit_depth = 10 if re.search(r"10(le|be)$|p010|p016|12(le|be)$", pix) else 8
                st["bit_depth"] = bit_depth
                st["hdr"] = bool(
                    transfer in ("smpte2084", "arib-std-b67") or "smpte2084" in color_info.lower()
                    or "arib-std-b67" in color_info.lower() or info["dolby_vision"]
                    or ("bt2020" in color_info.lower() and bit_depth >= 10))
                st["track"] = v_pos
                v_pos += 1
                if st["attached_pic"]:
                    # attached_pic 是嵌入封面而非正片视频：单独记录，并保留它在 0:v:N 中的真实相对序号
                    info["attached_pics"].append({"stream_index": st["index"], "track": st["track"],
                                                  "codec": st["codec"]})
                    info["_attached_tracks"].append(st["track"])
                else:
                    info["video_streams"].append(st)
            elif kind == "Audio":
                srm = re.search(r"(\d+)\s*Hz", rest)
                st["sample_rate"] = int(srm.group(1)) if srm else 0
                st["channels"] = _parse_channels(rest)
                st["track"] = len(info["audio_streams"])
                info["audio_streams"].append(st)
            elif kind == "Subtitle":
                st["track"] = len(info["subtitle_streams"])
                info["subtitle_streams"].append(st)
            current = st
            continue
        if re.match(r"^\s*Stream #0:", line):
            current = None
            continue
        mm = meta_re.match(line)
        if mm and current is not None:
            key, val = mm.group(1).lower(), mm.group(2).strip()
            if key == "language" and val:
                low = val.lower()
                current["raw_language"] = low
                current["language"] = _LANG_ALIASES.get(low, low)
            elif key in ("title", "handler_name") and val:
                if not current.get("title") or key == "title":
                    current["title"] = val[:200]
    if not (info["video_streams"] or info["audio_streams"] or info["subtitle_streams"]
            or info["attached_pics"] or info["format"] or info["duration"]):
        info["ok"] = False
        info["error"] = "未识别到有效媒体流"
        return info
    info["is_hdr"] = bool(any(s.get("hdr") for s in info["video_streams"]))
    return info


def probe_media_full(path, ffmpeg="ffmpeg", timeout=30):
    """兼容旧 API：probe_media 现已一次性收集 attached_pics，无需二次启动 ffmpeg。"""
    return probe_media(path, ffmpeg=ffmpeg, timeout=timeout)


def verify_media_output(path, ffmpeg, opts=None, src_probe=None, expected_subs=0, timeout=120):
    """成片质检：探测输出流/时长/关键参数 + 无解码封装完整性校验。返回 (ok, error)。"""
    o = opts or {}
    if not path or not os.path.isfile(path) or os.path.getsize(path) <= 0:
        return False, "输出文件不存在或为空"
    out = probe_media(path, ffmpeg=ffmpeg)
    if not out.get("ok"):
        return False, "成片无法解析: " + str(out.get("error") or "")
    sp = src_probe or {}
    # 基础流存在性
    if o.get("audio_only"):
        if not out.get("audio_streams"):
            return False, "成片缺少音频流"
    else:
        src_has_video = bool(sp.get("video_streams"))
        src_has_audio = bool(sp.get("audio_streams"))
        if src_has_video and not out.get("video_streams"):
            return False, "成片缺少视频流"
        if src_has_audio and not out.get("audio_streams"):
            return False, "成片缺少音频流"
        if not sp.get("video_streams") and not sp.get("audio_streams"):
            # 源探测不到（极少数容器/图片）：只要求输出至少有一个流
            if not (out.get("video_streams") or out.get("audio_streams")):
                return False, "成片不包含可用音视频流"
        if expected_subs > 0 and len(out.get("subtitle_streams") or []) < expected_subs:
            return False, "成片缺少内嵌字幕流（预期 %d 条，实际 %d 条）" % (
                expected_subs, len(out.get("subtitle_streams") or []))
    # 时长校验（裁剪后预期时长）
    src_dur = float(sp.get("duration") or 0)
    if src_dur > 0:
        a = _time_to_seconds(o.get("start_time")) if o.get("start_time") else 0.0
        b = _time_to_seconds(o.get("end_time")) if o.get("end_time") else src_dur
        if b <= 0 or b > src_dur:
            b = src_dur
        exp = max(0.0, b - a)
        out_dur = float(out.get("duration") or 0)
        if exp > 0.2:
            tol = max(0.35, min(2.0, exp * 0.05))
            if out_dur <= 0.0:
                return False, "成片缺少时长信息"
            if out_dur < exp - tol:
                return False, "成片时长异常偏短：%.2fs < 预期 %.2fs" % (out_dur, exp)
            if out_dur > exp + max(5.0, exp * 0.15):
                return False, "成片时长异常偏长：%.2fs > 预期 %.2fs" % (out_dur, exp)
    # 关键参数抽查
    vs = out.get("video_streams") or []
    if vs and not o.get("audio_only"):
        v0 = vs[0]
        res = str(o.get("resolution") or "original")
        if res.isdigit():
            h = int(res)
            if v0.get("height", 0) > h + 2:
                return False, "输出分辨率高于目标：%sp > %sp" % (v0.get("height"), h)
        elif "x" in res:
            try:
                w, h = [int(x) for x in res.split("x", 1)]
                if v0.get("width", 0) > w + 2 or v0.get("height", 0) > h + 2:
                    return False, "输出分辨率高于目标：%sx%s" % (v0.get("width"), v0.get("height"))
            except Exception:
                pass
        bd = o.get("bit_depth")
        reencoded = o.get("video_codec") not in ("copy", "", None)
        if reencoded and bd == "10" and str(v0.get("bit_depth")) != "10":
            return False, "输出位深不是 10bit：%s" % v0.get("pix_fmt")
        if reencoded and bd == "8" and str(v0.get("bit_depth")) != "8":
            return False, "输出位深不是 8bit：%s" % v0.get("pix_fmt")
    aus = out.get("audio_streams") or []
    if aus:
        a0 = aus[0]
        ch = str(o.get("audio_channels") or "auto")
        want_ch = 1 if ch == "mono" else (2 if ch == "stereo" else 0)
        if want_ch and a0.get("channels") and a0.get("channels") != want_ch:
            return False, "输出声道数不符：%s != %s" % (a0.get("channels"), want_ch)
        sr = str(o.get("audio_sample_rate") or "auto")
        if sr.isdigit() and a0.get("sample_rate") and int(a0["sample_rate"]) != int(sr):
            # AAC 等编码器可能强制 44100/48000 重采样；仅在显式要求时严格校验
            return False, "输出采样率不符：%s != %s" % (a0.get("sample_rate"), sr)
    # 封装完整性：只做 demux 不做完整解码，速度快且能发现截断/损坏
    try:
        r = subprocess.run(
            [str(ffmpeg), "-hide_banner", "-v", "error", "-xerror", "-i", os.path.abspath(path),
             "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-f", "null", "-"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=timeout)
        if r.returncode != 0:
            err = (r.stderr or b"").decode("utf-8", "replace").strip()[-300:]
            return False, "成片封装完整性校验失败：" + (err or ("ffmpeg exit %s" % r.returncode))
    except subprocess.TimeoutExpired:
        return False, "成片完整性校验超时"
    except Exception as e:
        return False, "成片完整性校验异常：" + repr(e)[:160]
    return True, ""


# ======================================================================
# 4. 编码参数 / 滤镜 / 章节
# ======================================================================
_AUDIO_ENCODERS = {
    "aac": ["-c:a", "aac"],
    "mp3": ["-c:a", "libmp3lame"],
    "opus": ["-c:a", "libopus"],
    "flac": ["-c:a", "flac"],
    "pcm": ["-c:a", "pcm_s16le"],
}
_HW_CODECS = {
    "h264_nvenc", "h264_qsv", "h264_amf",
    "hevc_nvenc", "hevc_qsv", "hevc_amf",
    "av1_nvenc", "av1_qsv", "av1_amf",
}
_CPU_FALLBACK = {
    "h264_nvenc": "h264", "h264_qsv": "h264", "h264_amf": "h264",
    "hevc_nvenc": "h265", "hevc_qsv": "h265", "hevc_amf": "h265",
    "av1_nvenc": "av1", "av1_qsv": "av1", "av1_amf": "av1",
}
# NVENC 原生的 p1..p7 预设（p1 最快 / p7 最慢最高质量）；CPU 编码器不认识 pN，需要映射回标准档位
_NVENC_PRESET = {"ultrafast": "p1", "superfast": "p2", "veryfast": "p3", "faster": "p3",
                 "fast": "p4", "medium": "p4", "slow": "p5", "slower": "p6",
                 "veryslow": "p7", "placebo": "p7",
                 "p1": "p1", "p2": "p2", "p3": "p3", "p4": "p4", "p5": "p5", "p6": "p6", "p7": "p7"}
_P_TO_CPU = {"p1": "fast", "p2": "fast", "p3": "faster", "p4": "medium",
             "p5": "slow", "p6": "slower", "p7": "veryslow"}
_QSV_PRESET = {"ultrafast": "veryfast", "superfast": "veryfast", "veryfast": "veryfast",
               "faster": "faster", "fast": "fast", "medium": "medium", "slow": "slow",
               "slower": "slower", "veryslow": "veryslow", "placebo": "veryslow",
               "p1": "veryfast", "p2": "faster", "p3": "fast", "p4": "medium",
               "p5": "slow", "p6": "slower", "p7": "veryslow"}
_AMF_PRESET = {"ultrafast": "speed", "superfast": "speed", "veryfast": "speed",
               "faster": "speed", "fast": "speed", "medium": "balanced",
               "slow": "quality", "slower": "quality", "veryslow": "quality",
               "placebo": "quality", "p1": "speed", "p2": "speed", "p3": "speed",
               "p4": "balanced", "p5": "quality", "p6": "quality", "p7": "quality"}


def _resolve_pix_fmt(o, vcodec, is_hdr):
    explicit = o.get("pix_fmt") or "auto"
    if explicit != "auto":
        if explicit == "yuv420p10le" and vcodec in _HW_CODECS:
            return "p010le" if vcodec.endswith(("_nvenc", "_qsv")) else "yuv420p10le"
        return explicit
    bd = o.get("bit_depth") or "auto"
    hw = vcodec in _HW_CODECS
    if bd == "10":
        return "p010le" if hw else "yuv420p10le"
    if bd == "8":
        return "yuv420p"
    # auto：HDR 且重编码时保持 10bit，其余保持 8bit 以兼容播放器
    if is_hdr and vcodec != "copy":
        return "p010le" if hw else "yuv420p10le"
    if hw:
        return "yuv420p"
    return "yuv420p"


def _video_default_crf(vcodec):
    base = _CPU_FALLBACK.get(vcodec, vcodec)
    return {"h264": 20, "h265": 24, "vp9": 30, "av1": 32}.get(base, 23)


def _video_encode_args(vcodec, o, pix_fmt):
    """生成视频编码参数；默认值与原版保持一致。"""
    preset = o.get("video_preset") or "medium"
    cpu_preset = _P_TO_CPU.get(preset, preset)
    tune = o.get("video_tune") or ""
    crf = o.get("video_crf")
    crf_val = int(crf) if str(crf or "").strip().isdigit() else _video_default_crf(vcodec)
    mode = o.get("quality_mode") or "crf"
    vbr = str(o.get("video_bitrate") or "").strip()
    use_br = (mode == "bitrate" and bool(vbr))
    args = []
    if vcodec == "h264":
        args = ["-c:v", "libx264", "-preset", cpu_preset]
        if use_br:
            args += ["-b:v", vbr]
        else:
            args += ["-crf", str(crf_val)]
        if tune:
            args += ["-tune", tune]
        args += ["-pix_fmt", pix_fmt]
    elif vcodec == "h265":
        args = ["-c:v", "libx265", "-preset", cpu_preset]
        if use_br:
            args += ["-b:v", vbr]
        else:
            args += ["-crf", str(crf_val)]
        if tune:
            args += ["-tune", tune]
        args += ["-tag:v", "hvc1", "-pix_fmt", pix_fmt]
    elif vcodec == "vp9":
        args = ["-c:v", "libvpx-vp9", "-deadline", "good",
                "-cpu-used", str({"ultrafast": 8, "superfast": 7, "veryfast": 6, "faster": 5,
                                  "fast": 5, "medium": 4, "slow": 3, "slower": 2,
                                  "veryslow": 1, "placebo": 0}.get(cpu_preset, 4))]
        if use_br:
            args += ["-b:v", vbr]
        else:
            args += ["-crf", str(crf_val), "-b:v", "0"]
        args += ["-pix_fmt", pix_fmt]
    elif vcodec == "av1":
        args = ["-c:v", "libaom-av1", "-cpu-used", "6"]
        if use_br:
            args += ["-b:v", vbr]
        else:
            args += ["-crf", str(crf_val), "-b:v", "0"]
        args += ["-pix_fmt", pix_fmt]
    elif vcodec == "h264_nvenc":
        args = ["-c:v", "h264_nvenc", "-preset", _NVENC_PRESET.get(preset, "p4")]
        if use_br:
            args += ["-rc", "vbr", "-b:v", vbr]
        else:
            args += ["-rc", "vbr", "-cq", str(crf_val), "-b:v", "0"]
        args += ["-pix_fmt", pix_fmt]
    elif vcodec == "hevc_nvenc":
        args = ["-c:v", "hevc_nvenc", "-preset", _NVENC_PRESET.get(preset, "p4")]
        if use_br:
            args += ["-rc", "vbr", "-b:v", vbr]
        else:
            args += ["-rc", "vbr", "-cq", str(crf_val), "-b:v", "0"]
        args += ["-tag:v", "hvc1", "-pix_fmt", pix_fmt]
    elif vcodec == "av1_nvenc":
        args = ["-c:v", "av1_nvenc", "-preset", _NVENC_PRESET.get(preset, "p4")]
        if use_br:
            args += ["-rc", "vbr", "-b:v", vbr]
        else:
            args += ["-rc", "vbr", "-cq", str(crf_val), "-b:v", "0"]
        args += ["-pix_fmt", pix_fmt]
    elif vcodec in ("h264_qsv", "hevc_qsv", "av1_qsv"):
        args = ["-c:v", vcodec, "-preset", _QSV_PRESET.get(preset, "medium")]
        if use_br:
            args += ["-b:v", vbr]
        else:
            args += ["-global_quality", str(crf_val)]
        if vcodec == "hevc_qsv":
            args += ["-tag:v", "hvc1"]
        args += ["-pix_fmt", pix_fmt]
    elif vcodec in ("h264_amf", "hevc_amf", "av1_amf"):
        args = ["-c:v", vcodec, "-quality", _AMF_PRESET.get(preset, "balanced")]
        if use_br:
            args += ["-rc", "vbr_peak", "-b:v", vbr]
        else:
            args += ["-rc", "cqp", "-qp_i", str(crf_val), "-qp_p", str(crf_val)]
        if vcodec == "hevc_amf":
            args += ["-tag:v", "hvc1"]
        args += ["-pix_fmt", pix_fmt]
    else:
        args = ["-c:v", "copy"]
    return args


def _audio_encode_args(o, acodec):
    """返回 (args, 实际使用的音频编码)。copy + 任何音频处理时强制转 AAC/Opus。"""
    af = bool(o.get("loudnorm") or o.get("audio_channels") != "auto"
              or str(o.get("audio_sample_rate") or "auto") != "auto")
    eff = acodec
    if eff == "copy" and af:
        eff = "opus" if str(o.get("container") or "").lower() == "webm" else "aac"
    args = []
    if eff == "copy":
        return ["-c:a", "copy"], eff
    args += list(_AUDIO_ENCODERS.get(eff, ["-c:a", "aac"]))
    if eff not in ("flac", "pcm"):
        args += ["-b:a", o.get("audio_bitrate") or "192k"]
    return args, eff


def _build_audio_filters(o):
    parts = []
    if o.get("loudnorm"):
        parts.append("loudnorm=I=%.1f:TP=%.1f:LRA=%.1f" % (
            float(o.get("loudnorm_i", -16.0)), float(o.get("loudnorm_tp", -1.5)),
            float(o.get("loudnorm_lra", 11.0))))
    return ",".join(parts)


def _build_video_filters(o, probe, pix_fmt, burn_filter=""):
    """按 顺序 生成视频滤镜链：HDR tonemap -> scale -> fps -> subtitles。"""
    parts = []
    is_hdr = bool((probe or {}).get("is_hdr"))
    hm = str(o.get("hdr_mode") or "auto")
    vcodec = o.get("video_codec") or "copy"
    apply_tone = False
    if hm == "tonemap_sdr":
        if probe is None or is_hdr:
            apply_tone = True
    elif hm == "auto" and is_hdr and vcodec != "copy":
        if str(pix_fmt).startswith("yuv420p") and "10" not in str(pix_fmt) and "p010" not in str(pix_fmt):
            apply_tone = True
    if apply_tone:
        algo = o.get("tonemap") or "hable"
        parts.append("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
                     "tonemap=tonemap=%s:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p" % algo)
    res = str(o.get("resolution") or "original")
    src_v = _select_video_stream(o, probe) if probe else {}
    src_w, src_h = int(src_v.get("width") or 0), int(src_v.get("height") or 0)
    if res.isdigit():
        h = int(res)
        if not (src_h and src_h <= h):
            parts.append("scale=-2:'min(ih,%d)'" % h)
    elif "x" in res:
        try:
            w, h = [int(x) for x in res.split("x", 1)]
            if not (src_w and src_h and src_w <= w and src_h <= h):
                parts.append("scale='min(iw,%d)':'min(ih,%d)':force_original_aspect_ratio=decrease:force_divisible_by=2" % (w, h))
        except Exception:
            pass
    fps = str(o.get("fps") or "auto")
    if fps != "auto":
        if not (probe and src_v.get("fps") and abs(float(src_v["fps"]) - _eval_fps(fps)) < 0.01):
            parts.append("fps=%s" % fps)
    if burn_filter:
        # 使用 -ss 裁剪后，视频 PTS 会从 0 重新开始，但字幕文件/字幕轨仍是原始时间轴；
        # 必须先把视频 PTS 加回裁剪起点再烧录，最后再归零，否则烧录字幕整体错位 start_time 秒。
        burn_start = _time_to_seconds(o.get("start_time")) if o.get("start_time") else 0.0
        if burn_start > 0:
            parts.append("setpts=PTS+%.6f/TB" % burn_start)
            parts.append(burn_filter)
            parts.append("setpts=PTS-STARTPTS")
        else:
            parts.append(burn_filter)
    return ",".join(parts)


def _eval_fps(spec):
    s = str(spec or "").strip()
    if "/" in s:
        try:
            a, b = s.split("/", 1)
            return float(a) / float(b) if float(b) else 0.0
        except Exception:
            return 0.0
    try:
        return float(s)
    except Exception:
        return 0.0


def _prepare_chapters_file(src, chapters_file, tmp_dir, ffmpeg=""):
    """把 JSON 章节列表转成 FFMETADATA 临时文件；其他格式（已是 ffmetadata）原样返回。返回 (path, error)。"""
    p = str(chapters_file or "").strip()
    if not p:
        return "", ""
    p = os.path.abspath(os.path.expanduser(p))
    if not os.path.isfile(p):
        return "", "章节文件不存在：%s" % p
    if p.lower().endswith(".json"):
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            return "", "章节 JSON 解析失败：" + repr(e)[:120]
        items = data.get("chapters") if isinstance(data, dict) else data
        if not isinstance(items, list) or not items:
            return "", "章节 JSON 必须是非空数组或含 chapters 数组"
        lines = [";FFMETADATA1"]
        for it in items:
            if not isinstance(it, dict):
                continue
            title = str(it.get("title") or "")
            title = title.replace("\\", "\\\\").replace("=", "\\=").replace(";", "\\;")\
                .replace("#", "\\#").replace("\n", " ").replace("\r", " ").strip()[:200]
            start = _time_to_seconds(it.get("start", it.get("start_time", 0)))
            end = _time_to_seconds(it.get("end", it.get("end_time", 0)))
            if end <= start:
                continue
            lines += ["[CHAPTER]", "TIMEBASE=1/1000",
                      "START=%d" % int(round(start * 1000)),
                      "END=%d" % int(round(end * 1000)), "title=%s" % title]
        if len(lines) <= 1:
            return "", "章节文件没有有效章节（start/end/title）"
        out = os.path.join(tmp_dir, "chapters.ffmeta.%d.txt" % int(time.time() * 1000))
        with open(out, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return out, ""
    return p, ""


def build_ffmpeg_command(ffmpeg, src, dst, opts, sub_files=None, cover_file="", meta=None,
                         probe=None, sub_meta=None, chapters_file="", burn_file=""):
    """构造 ffmpeg 命令。兼容旧调用签名（前 7 个参数不变）。"""
    o = normalize_options(opts or {}, env={})
    cmd = [str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error"]
    src_abs = os.path.abspath(src)
    dst_abs = os.path.abspath(dst)
    sub_files = list(sub_files or [])
    sub_meta = list(sub_meta or [])
    cover_file = cover_file or ""
    container = o.get("container", "auto")
    eff_container = container
    if eff_container == "auto":
        eff_container = (os.path.splitext(dst_abs)[1].lstrip(".").lower()
                         or ("m4a" if o.get("audio_only") else "mp4"))
    # 容器能力硬约束：WAV / Opus 纯音频容器无法承载 attached_pic 视频流；
    # WebM 只允许 VP8/VP9/AV1 视频 + Opus/Vorbis 音频 + WebVTT 字幕，不能塞 MJPEG 封面。
    if o.get("embed_cover") and cover_file:
        if o.get("audio_only") and eff_container not in ("mp3", "m4a", "flac"):
            cover_file = ""
        elif (not o.get("audio_only")) and eff_container == "webm":
            cover_file = ""
    # 裁剪：-ss 放在输入前做快速 seek；-t 在输出前
    start_s = _time_to_seconds(o.get("start_time")) if o.get("start_time") else 0.0
    end_s = _time_to_seconds(o.get("end_time")) if o.get("end_time") else 0.0
    dur_s = 0.0
    if end_s > 0:
        dur_s = (end_s - start_s) if start_s > 0 else end_s
        if dur_s <= 0:
            dur_s = 0.0
    if start_s > 0:
        cmd += ["-ss", o.get("start_time")]
    cmd += ["-i", src_abs]

    # 封面/字幕/章节输入（保持旧顺序：封面在字幕前，章节最后）
    next_input = 1
    cover_input = -1
    if o.get("embed_cover") and cover_file:
        cover_input = next_input
        cmd += ["-i", os.path.abspath(cover_file)]
        next_input += 1
    sub_spec = str(o.get("subtitle_tracks") or "auto").strip().lower()
    embed_subs_requested = (bool(o.get("embed_subtitles"))
                            and sub_spec not in ("none", "off", "no", "skip", "disable"))
    emb_subs = []
    emb_generic = False
    emb_explicit_indices = []
    if (not o.get("audio_only")) and embed_subs_requested:
        # 以最终输出容器为准过滤位图字幕（container=auto 时必须按目标扩展名判断 MP4/MOV/WebM）
        emb_subs = _selected_embedded_subs(dict(o, container=eff_container), probe)
        if probe is None:
            # 没有探测信息时只能按用户字面意图直接映射，交给 ffmpeg 决定
            if sub_spec in ("", "auto", "all", "*"):
                emb_generic = True
            else:
                emb_explicit_indices = _parse_track_indices(sub_spec, 100000)
    sub_inputs = []
    emb_input = 0
    need_emb_second_input = bool(
        start_s > 0 and embed_subs_requested
        and (probe is None or emb_generic or emb_explicit_indices or emb_subs))
    if not o.get("audio_only"):
        if need_emb_second_input:
            # 输入 -ss 不会把内嵌字幕包的时间戳一起平移（ffmpeg 实测字幕仍停留在原始 2s）。
            # 额外开一个带 -itsoffset -start -ss start 的同源输入，只用于映射字幕流，
            # 这样内嵌字幕时间轴与裁剪后的视频对齐，且仍是快速 seek、不额外解码。
            emb_input = next_input
            cmd += ["-itsoffset", "-%.3f" % start_s, "-ss", o.get("start_time"), "-i", src_abs]
            next_input += 1
        for sf in sub_files:
            sub_inputs.append((next_input, sf))
            if start_s > 0:
                # 外挂字幕输入不在 -ss 作用范围内，需要把时间轴整体前移裁剪起点
                cmd += ["-itsoffset", "-%.3f" % start_s]
            cmd += ["-i", os.path.abspath(sf)]
            next_input += 1
    chap_input = -1
    if chapters_file and os.path.isfile(chapters_file):
        chap_input = next_input
        cmd += ["-i", os.path.abspath(chapters_file)]
        next_input += 1

    # 音频滤镜 / 编码（先确定，因为可能需要把 copy 升级为 aac/opus）
    af = _build_audio_filters(o)
    audio_args, eff_acodec = _audio_encode_args(o, o.get("audio_codec", "copy"))

    # 音频轨索引
    audio_map = "0:a:0?"
    if o.get("audio_only"):
        a_sel = _select_audio_track(o, probe)
        if a_sel == "all":
            audio_map = "0:a:0?"  # 纯音频只取第一条，避免多轨混流
        else:
            audio_map = "0:a:%d" % int(a_sel)
    else:
        a_sel = _select_audio_track(o, probe)
        if a_sel == "all":
            audio_map = "0:a?"
        else:
            audio_map = "0:a:%d?" % int(a_sel)

    if o.get("audio_only"):
        # ---------- 纯音频路径 ----------
        cmd += ["-map", audio_map]
        if cover_file and o.get("embed_cover"):
            cmd += ["-map", "%d:v:0" % cover_input]
            cmd += audio_args
        else:
            cmd += ["-vn", "-sn", "-dn"]
            cmd += audio_args
        if af:
            cmd += ["-af", af]
        if o.get("audio_channels") == "mono":
            cmd += ["-ac", "1"]
        elif o.get("audio_channels") == "stereo":
            cmd += ["-ac", "2"]
        if str(o.get("audio_sample_rate") or "auto").isdigit():
            cmd += ["-ar", str(o.get("audio_sample_rate"))]
        if cover_file and o.get("embed_cover"):
            cmd += ["-c:v", "mjpeg", "-disposition:v:0", "attached_pic"]
            if eff_container == "mp3":
                cmd += ["-id3v2_version", "3"]
        meta_all = {}
        if o.get("embed_metadata") and meta:
            meta_all.update(meta)
        if o.get("metadata_override"):
            meta_all.update(o.get("metadata_override") or {})
        for k, v in meta_all.items():
            cmd += ["-metadata", "%s=%s" % (k, v)]
        if chap_input >= 0:
            cmd += ["-map_chapters", str(chap_input)]
        elif o.get("keep_chapters") is False:
            cmd += ["-map_chapters", "-1"]
        if dur_s > 0:
            cmd += ["-t", ("%.3f" % dur_s).rstrip("0").rstrip(".")]
        cmd += [dst_abs]
        return cmd

    # ---------- 视频路径 ----------
    v_idx = int(o.get("video_track") or 0) if str(o.get("video_track") or "0").isdigit() else 0
    # 视频轨实际映射序号：probe.video_streams[i]["track"] 已计入被剔除的 attached_pic
    v_sel = _select_video_stream(o, probe) if probe else {}
    v_map_idx = v_idx
    if probe and v_sel and "track" in v_sel:
        v_map_idx = int(v_sel.get("track", v_idx))
    cmd += ["-map", "0:v:%d?" % v_map_idx, "-map", audio_map]

    # 内嵌字幕轨（已在输入构造前按最终容器过滤位图字幕）
    if emb_generic:
        cmd += ["-map", "%d:s?" % emb_input]
    elif probe is None:
        for i in emb_explicit_indices:
            cmd += ["-map", "%d:s:%d?" % (emb_input, int(i))]
    else:
        for st in emb_subs:
            cmd += ["-map", "%d:s:%d?" % (emb_input, int(st.get("track", 0)))]
    if emb_generic:
        cmd += ["-map", "%d:s?" % emb_input]
    elif probe is None:
        for i in emb_explicit_indices:
            cmd += ["-map", "%d:s:%d?" % (emb_input, int(i))]
    else:
        for st in emb_subs:
            cmd += ["-map", "%d:s:%d?" % (emb_input, int(st.get("track", 0)))]
    # 外挂字幕
    for si, (inp_idx, sf) in enumerate(sub_inputs):
        cmd += ["-map", "%d:0" % inp_idx]
    has_subs = emb_generic or bool(emb_subs) or bool(emb_explicit_indices) or bool(sub_inputs)

    vcodec = o.get("video_codec", "copy")
    is_hdr = bool((probe or {}).get("is_hdr"))

    # 字幕烧录 filter
    burn = str(o.get("burn_subtitles") or "").strip()
    burn_filter = ""
    if burn:
        if burn.lower() in ("auto", "true", "1", "yes", "on"):
            burn_path = burn_file or (sub_files[0] if sub_files else "")
        else:
            burn_path = burn_file or os.path.abspath(os.path.expanduser(burn))
        if burn_path:
            esc = _escape_sub_path(burn_path)
            style = str(o.get("subtitle_style") or "").strip()
            burn_filter = "subtitles='%s'" % esc
            if style:
                burn_filter += ":force_style='%s'" % style
    # 需要视频滤镜（缩放/帧率/烧录）时，copy 必须升级为重编码，且要在计算像素格式
    # 和 HDR 决策之前完成，否则 HDR 自动映射会漏掉。
    if vcodec == "copy" and (
            burn_filter or str(o.get("resolution") or "original") != "original"
            or str(o.get("fps") or "auto") != "auto"):
        vcodec = "h264"
    # 计算像素格式（若只是 copy 则忽略）
    pix_fmt = _resolve_pix_fmt(o, vcodec, is_hdr)
    # 显式 tone-map 到 SDR 时，默认输出 8bit（否则 _resolve_pix_fmt 会因源是 HDR 给 10bit，
    # 导致滤镜链转 8bit 后被编码器 -pix_fmt 又转回 10bit，SDR 输出失效）
    if (str(o.get("hdr_mode") or "auto") == "tonemap_sdr"
            and (probe is None or is_hdr) and o.get("pix_fmt") == "auto"):
        pix_fmt = "yuv420p"
    # 视频滤镜
    vf = _build_video_filters(o, probe, pix_fmt, burn_filter=burn_filter)
    if vf and vcodec == "copy":
        vcodec = "h264"
        pix_fmt = _resolve_pix_fmt(o, vcodec, is_hdr)
    if vcodec != "copy":
        cmd += _video_encode_args(vcodec, o, pix_fmt)
    else:
        cmd += ["-c:v", "copy"]

    # 音频编码参数
    cmd += audio_args
    if af:
        cmd += ["-af", af]
    if o.get("audio_channels") == "mono":
        cmd += ["-ac", "1"]
    elif o.get("audio_channels") == "stereo":
        cmd += ["-ac", "2"]
    if str(o.get("audio_sample_rate") or "auto").isdigit():
        cmd += ["-ar", str(o.get("audio_sample_rate"))]

    # 字幕编码与语言标记
    if has_subs:
        if eff_container in ("mp4", "mov"):
            cmd += ["-c:s", "mov_text"]
        elif eff_container == "webm":
            cmd += ["-c:s", "webvtt"]
        else:
            cmd += ["-c:s", "copy"]
        # 输出字幕流的起始序号：只有能确定前面内嵌字幕数量时才给后续流写 metadata，
        # 否则（probe 缺失 + 泛映射/显式映射）批改到错误的流上。
        if probe is not None:
            emb_meta_count = None if emb_generic else len(emb_subs)
        else:
            emb_meta_count = 0 if (not emb_generic and not emb_explicit_indices) else None
        out_sub_i = emb_meta_count or 0
        # 内嵌字幕 metadata（仅带 probe 时能拿到 language/title）
        if probe is not None and not emb_generic:
            for st in emb_subs:
                lang = st.get("language") or "und"
                title = st.get("title") or ("Subtitle %d" % out_sub_i)
                cmd += ["-metadata:s:s:%d" % out_sub_i, "language=%s" % lang]
                cmd += ["-metadata:s:s:%d" % out_sub_i, "title=%s" % str(title).replace("\n", " ")[:120]]
                out_sub_i += 1
        if emb_meta_count is not None:
            for si, (inp_idx, sf) in enumerate(sub_inputs):
                sm = sub_meta[si] if si < len(sub_meta) and isinstance(sub_meta[si], dict) else {}
                lang = sm.get("language") or _infer_sub_lang(sf) or "und"
                title = sm.get("title") or os.path.splitext(os.path.basename(sf))[0][:80]
                cmd += ["-metadata:s:s:%d" % out_sub_i, "language=%s" % lang]
                cmd += ["-metadata:s:s:%d" % out_sub_i, "title=%s" % str(title).replace("\n", " ")[:120]]
                out_sub_i += 1
    else:
        cmd += ["-sn"]

    if vf:
        cmd += ["-vf", vf]

    # 封面（输出流索引 1，因为当前只映射了一条视频）
    if o.get("embed_cover") and cover_file:
        if eff_container == "mkv":
            cmd += ["-map", "%d:v:0" % cover_input, "-c:v:1", "copy", "-disposition:v:1", "attached_pic",
                    "-metadata:s:v:1", "title=Cover", "-metadata:s:v:1", "comment=Cover (front)"]
        else:
            cmd += ["-map", "%d:v:0" % cover_input, "-c:v:1", "mjpeg", "-disposition:v:1", "attached_pic"]

    # 元数据
    meta_all = {}
    if o.get("embed_metadata") and meta:
        meta_all.update(meta)
    if o.get("metadata_override"):
        meta_all.update(o.get("metadata_override") or {})
    for k, v in meta_all.items():
        cmd += ["-metadata", "%s=%s" % (k, v)]

    # HDR 保留：重编码时显式写入色彩标记（copy 时原样透传）
    if vcodec != "copy" and is_hdr and str(o.get("hdr_mode") or "auto") != "tonemap_sdr":
        v0 = _select_video_stream(o, probe)
        for opt_key, txt in (("-colorspace", v0.get("color_space")),
                             ("-color_primaries", v0.get("color_primaries")),
                             ("-color_trc", v0.get("color_transfer"))):
            if txt and txt.lower() not in ("unknown", "reserved"):
                cmd += [opt_key, txt]

    # 章节
    if chap_input >= 0:
        cmd += ["-map_chapters", str(chap_input)]
    elif o.get("keep_chapters") is False:
        cmd += ["-map_chapters", "-1"]

    if eff_container in ("mp4", "mov"):
        cmd += ["-movflags", "+faststart"]
    if dur_s > 0:
        cmd += ["-t", ("%.3f" % dur_s).rstrip("0").rstrip(".")]
    cmd += [dst_abs]
    return cmd


def run_ffmpeg(cmd, timeout=3600, cancel=None, cwd=None):
    """执行 ffmpeg；返回 (ok, err_text)。支持 cancel Event 与超时。"""
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, cwd=cwd)
    except Exception as e:
        return False, "无法启动 ffmpeg: " + repr(e)[:160]
    start = time.time()
    try:
        while proc.poll() is None:
            if cancel is not None and hasattr(cancel, "is_set") and cancel.is_set():
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:
                    pass
                return False, "已取消"
            if timeout and time.time() - start > timeout:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:
                    pass
                return False, "ffmpeg 超时"
            time.sleep(0.05)
        err = proc.stderr.read() if proc.stderr else b""
        text = err.decode("utf-8", "replace")[-800:]
        return proc.returncode == 0, ("" if proc.returncode == 0 else text.strip())
    finally:
        try:
            if proc.stderr:
                proc.stderr.close()
        except Exception:
            pass


def _unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    for i in range(1, 1000):
        cand = "%s_%d%s" % (base, i, ext)
        if not os.path.exists(cand):
            return cand
    return "%s_%d%s" % (base, int(time.time()), ext)


def _unique_seq_base(base):
    """为图片序列（_shot_%02d.jpg）找一个不会覆盖旧文件的基名。"""
    if not any(os.path.exists("%s_%02d.jpg" % (base, i)) for i in range(1, 21)):
        return base
    for k in range(1, 100):
        cand = "%s_%d" % (base, k)
        if not any(os.path.exists("%s_%02d.jpg" % (cand, i)) for i in range(1, 21)):
            return cand
    return base + "_%d" % int(time.time())


# ======================================================================
# 5. 附加产物（字幕提取/转换、截图、图集、封面提取）
# ======================================================================
def _run_extras(src, main_out, o, ffmpeg, probe_src, out_dir, sidecars_all, cancel=None, log=None):
    extras = []
    warnings = []

    def _log(msg):
        if log:
            try:
                log(msg)
            except Exception:
                pass

    def _cancelled():
        return cancel is not None and hasattr(cancel, "is_set") and cancel.is_set()

    main_base = os.path.splitext(main_out)[0]
    extracted_langs = set()
    # 1) 提取内嵌字幕
    ext_spec = str(o.get("subtitle_extract") or "").strip().lower()
    if ext_spec and probe_src:
        subs = probe_src.get("subtitle_streams") or []
        if ext_spec == "all":
            sel = list(range(len(subs)))
        else:
            sel = _parse_track_indices(ext_spec, len(subs))
        target_fmt = str(o.get("subtitle_convert") or "").strip().lower() or "srt"
        codec_map = {"srt": "srt", "ass": "ass", "vtt": "webvtt"}
        for i in sel:
            if _cancelled():
                break
            st = subs[i]
            scodec = str(st.get("codec") or "").lower()
            lang = st.get("language") or ("sub%d" % i)
            if scodec in _BITMAP_SUB_CODECS:
                ext = "sup" if "pgs" in scodec else "sub"
                args = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", os.path.abspath(src),
                        "-map", "0:s:%d" % i, "-c:s", "copy"]
            else:
                ext = target_fmt
                args = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", os.path.abspath(src),
                        "-map", "0:s:%d" % i, "-c:s", codec_map.get(ext, "srt")]
            out = _unique_path(os.path.join(out_dir, "%s.%s.%s" % (os.path.basename(main_base), lang, ext)))
            args += [out]
            ok, err = run_ffmpeg(args, timeout=600, cancel=cancel)
            if ok and os.path.isfile(out) and os.path.getsize(out) > 0:
                extras.append(out)
                extracted_langs.add(lang)
                _log("已提取字幕: %s" % out)
            else:
                warnings.append("提取字幕轨 %d 失败: %s" % (i, (err or "")[:120]))
    # 2) 外挂字幕格式转换
    conv = str(o.get("subtitle_convert") or "").strip().lower()
    if conv and sidecars_all:
        codec = {"srt": "srt", "ass": "ass", "vtt": "webvtt"}.get(conv, "srt")
        for sf in sidecars_all:
            if _cancelled():
                break
            cur_ext = os.path.splitext(sf)[1].lstrip(".").lower()
            if cur_ext == conv:
                continue
            lang = _infer_sub_lang(sf) or "sub"
            if lang != "sub" and lang in extracted_langs:
                # 同语言的内嵌字幕已经提取成同格式，避免生成重复的 _1 文件
                continue
            out = _unique_path(os.path.join(out_dir, "%s.%s.%s" % (os.path.basename(main_base), lang, conv)))
            ok, err = run_ffmpeg([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", os.path.abspath(sf),
                                  "-c:s", codec, out], timeout=300, cancel=cancel)
            if ok and os.path.isfile(out) and os.path.getsize(out) > 0:
                extras.append(out)
                _log("字幕转换完成: %s" % out)
            else:
                warnings.append("字幕转换失败 %s: %s" % (os.path.basename(sf), (err or "")[:120]))
    # 3) 截图 / 缩略图图集（仅视频输出）
    need_shots = int(o.get("screenshots") or 0) > 0
    need_sheet = bool(o.get("contact_sheet"))
    if (need_shots or need_sheet) and o.get("audio_only"):
        warnings.append("纯音频输出没有视频画面，已跳过截图/缩略图图集")
    if (need_shots or need_sheet) and not o.get("audio_only"):
        dur = float((probe_src or {}).get("duration") or 0)
        if dur <= 0.2:
            warnings.append("视频时长未知或过短，跳过截图/图集")
        else:
            if need_shots:
                if _cancelled():
                    return extras, warnings
                n = int(o.get("screenshots") or 1)
                seq_base = _unique_seq_base(main_base + "_shot")
                pattern = seq_base + "_%02d.jpg"
                fps = max(0.01, (n + 0.25) / dur)
                ok, err = run_ffmpeg([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", os.path.abspath(main_out),
                                      "-vf", "fps=%.6f" % fps, "-frames:v", str(n), "-q:v", "3", pattern],
                                     timeout=600, cancel=cancel)
                if ok:
                    for i in range(1, n + 1):
                        fp = pattern % i
                        if os.path.isfile(fp) and os.path.getsize(fp) > 0:
                            extras.append(fp)
                else:
                    warnings.append("截图失败: " + (err or "")[:120])
            if need_sheet:
                if _cancelled():
                    return extras, warnings
                n = int(o.get("screenshots") or 0) or 9
                cols = 3
                rows = max(1, (n + cols - 1) // cols)
                cells = cols * rows
                fps = max(0.01, (cells + 1) / dur)
                out = _unique_path(main_base + "_contact.jpg")
                ok, err = run_ffmpeg([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", os.path.abspath(main_out),
                                      "-vf", "fps=%.6f,scale=320:-2,tile=%dx%d" % (fps, cols, rows),
                                      "-frames:v", "1", "-q:v", "3", out], timeout=600, cancel=cancel)
                if ok and os.path.isfile(out) and os.path.getsize(out) > 0:
                    extras.append(out)
                    _log("缩略图图集完成: %s" % out)
                else:
                    warnings.append("缩略图图集失败: " + (err or "")[:120])
    # 4) 封面提取
    if o.get("extract_cover"):
        done_cover = False
        pics = (probe_src or {}).get("attached_pics") or []
        if pics:
            # attached_pics 里的 track 就是 ffmpeg -map 0:v:N 的真实相对序号（含 attached_pic 自身计数）；
            # 兼容旧 probe：缺少 track 时回退到 _attached_tracks。
            cov_tracks = []
            for pic in pics:
                if isinstance(pic, dict) and pic.get("track") is not None:
                    try:
                        t = int(pic.get("track"))
                    except Exception:
                        continue
                    if t not in cov_tracks:
                        cov_tracks.append(t)
            for vt in (probe_src.get("_attached_tracks") or []):
                try:
                    t = int(vt)
                except Exception:
                    continue
                if t not in cov_tracks:
                    cov_tracks.append(t)
            for vt in cov_tracks:
                if _cancelled():
                    break
                out = _unique_path(main_base + ".cover.jpg")
                ok, err = run_ffmpeg([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", os.path.abspath(src),
                                      "-map", "0:v:%d" % vt, "-frames:v", "1", "-q:v", "2", out],
                                     timeout=180, cancel=cancel)
                if ok and os.path.isfile(out) and os.path.getsize(out) > 0:
                    extras.append(out)
                    done_cover = True
                    break
        if not done_cover:
            cov = _sidecar_cover(src)
            if cov:
                ext = os.path.splitext(cov)[1] or ".jpg"
                out = _unique_path(main_base + ".cover" + ext)
                try:
                    shutil.copy2(cov, out)
                    extras.append(out)
                    done_cover = True
                except Exception as e:
                    warnings.append("复制封面失败: " + repr(e)[:100])
        if not done_cover:
            warnings.append("未找到可提取的封面（无内嵌封面且无同名封面文件）")
    return extras, warnings


# ======================================================================
# 6. 主后处理流程
# ======================================================================
def _needs_main_rewrite(o, side_subs, emb_subs, cover, meta, chapters_file="", burn_active=None):
    """主文件是否需要走 ffmpeg 重写/重封装（单一事实来源，避免 _has_action 与 main_change 漂移）。"""
    burn = bool(str(o.get("burn_subtitles") or "").strip()) if burn_active is None else bool(burn_active)
    if o.get("audio_only") or o.get("container") not in (None, "", "auto"):
        return True
    if o.get("video_codec", "copy") != "copy" or o.get("audio_codec", "copy") != "copy":
        return True
    if burn:
        return True
    if o.get("embed_subtitles") and (
            side_subs or emb_subs or o.get("subtitle_tracks") not in ("auto", "none")):
        return True
    if o.get("embed_cover") and cover:
        return True
    if o.get("embed_metadata") and meta:
        return True
    if o.get("metadata_override"):
        return True
    if o.get("keep_chapters") is False or chapters_file:
        return True
    for key in ("resolution", "fps", "start_time", "end_time"):
        val = o.get(key)
        if val not in (None, "", "auto", "original"):
            return True
    if o.get("hdr_mode") == "tonemap_sdr":
        return True
    if o.get("loudnorm") or o.get("audio_channels") != "auto" or o.get("audio_sample_rate") != "auto":
        return True
    if o.get("quality_mode") == "bitrate" or o.get("video_crf") or o.get("video_bitrate"):
        return True
    if o.get("bit_depth") != "auto" or o.get("pix_fmt") != "auto" or o.get("video_tune"):
        return True
    if o.get("video_preset") != "medium" or o.get("audio_track") not in ("auto", "0") \
            or o.get("video_track") not in ("0", "") or o.get("keep_all_audio") \
            or o.get("audio_lang"):
        return True
    if o.get("subtitle_lang") and o.get("embed_subtitles"):
        return True
    return False


def _has_action(o, probe, side_subs, emb_subs, cover, meta, template, burn_active=None):
    if _needs_main_rewrite(o, side_subs, emb_subs, cover, meta, o.get("chapters_file") or "", burn_active=burn_active):
        return True
    if template:
        return True
    if int(o.get("screenshots") or 0) > 0 or o.get("contact_sheet") or o.get("extract_cover"):
        return True
    if o.get("subtitle_extract") or o.get("subtitle_convert"):
        return True
    return False


def postprocess_file(src, opts=None, info=None, ffmpeg="", out_dir="", cancel=None, log=None):
    """对单个下载文件执行后处理。返回 dict:
    {ok, output, error, changed, files, extras, warnings}；不需要后处理时 ok=True, changed=False。
    """
    o = normalize_options(opts, env={}) if opts is not None else normalize_options(env={})
    result = {"ok": True, "output": src, "error": "", "changed": False,
              "files": [src] if src else [], "extras": [], "warnings": []}
    if not src or not os.path.isfile(src):
        result.update(ok=False, error="源文件不存在")
        return result

    def _log(msg):
        if log:
            try:
                log(msg)
            except Exception:
                pass

    def _cancelled():
        return cancel is not None and hasattr(cancel, "is_set") and cancel.is_set()

    ffmpeg_ok = bool(ffmpeg and os.path.isfile(str(ffmpeg)))
    if not ffmpeg_ok:
        if not needs_processing(o):
            return result
        result.update(ok=False, error="未找到 ffmpeg，无法执行后处理")
        return result

    # 章节文件提前校验
    chapters_file_norm = str(o.get("chapters_file") or "").strip()
    if chapters_file_norm:
        chapters_file_norm = os.path.abspath(os.path.expanduser(chapters_file_norm))
        if not os.path.isfile(chapters_file_norm):
            result.update(ok=False, error="章节文件不存在: %s" % chapters_file_norm)
            return result
    # 显式烧录字幕路径校验
    burn_raw = str(o.get("burn_subtitles") or "").strip()
    explicit_burn = bool(burn_raw) and burn_raw.lower() not in ("auto", "true", "1", "yes", "on")
    if explicit_burn and not os.path.isfile(os.path.abspath(os.path.expanduser(burn_raw))):
        result.update(ok=False, error="烧录字幕文件不存在: %s" % burn_raw)
        return result

    # 探测源文件（probe_media 已一次性收集 attached_pics / _attached_tracks，无需二次启动 ffmpeg）
    probe_src = probe_media_full(src, ffmpeg=ffmpeg) if ffmpeg_ok else {}
    if probe_src and not probe_src.get("ok"):
        probe_src = {}

    # 外挂字幕 / 封面 / 元数据
    sidecars_all = _sidecar_subs(src, "auto")
    side_subs_embed = _select_sidecar_subs(sidecars_all, o.get("subtitle_lang")) if o.get("embed_subtitles") else []
    container = o.get("container", "auto")
    src_ext = os.path.splitext(src)[1].lstrip(".").lower()
    if container == "auto":
        out_ext = ("m4a" if o.get("audio_only") else (src_ext or "mp4"))
    else:
        out_ext = container
    # 烧录字幕：显式路径 / auto -> 选中的外挂字幕（语言过滤） / 无外挂时尝试内嵌字幕
    burn_file = ""
    burn_needs_extract = None
    if burn_raw:
        if explicit_burn:
            burn_file = os.path.abspath(os.path.expanduser(burn_raw))
        else:
            burn_cands = _select_sidecar_subs(sidecars_all, o.get("subtitle_lang")) or sidecars_all
            if burn_cands:
                burn_file = burn_cands[0]
            elif probe_src.get("subtitle_streams"):
                emb_for_burn = _selected_embedded_subs(
                    dict(o, embed_subtitles=True, container=out_ext), probe_src)
                pick = emb_for_burn[0] if emb_for_burn else probe_src["subtitle_streams"][0]
                burn_needs_extract = pick
    burn_effective = bool(explicit_burn or burn_file or burn_needs_extract is not None)
    if burn_raw and not burn_effective:
        result["warnings"].append("未找到可烧录的字幕，已跳过字幕烧录")
    # 容器不支持内嵌封面的场景提前禁用并给出明确提示，避免 ffmpeg 必败或做无意义转码
    if o.get("embed_cover"):
        if o.get("audio_only") and out_ext in ("wav", "opus"):
            o["embed_cover"] = False
            result["warnings"].append("纯音频容器 %s 不支持内嵌封面，已跳过封面内嵌" % out_ext.upper())
        elif (not o.get("audio_only")) and out_ext == "webm":
            o["embed_cover"] = False
            result["warnings"].append("WebM 容器不支持内嵌封面，已跳过封面内嵌")
    # container=auto 时必须按最终扩展名判断容器字幕能力（例如 MP4 不能内嵌 PGS 位图字幕）
    emb_subs = _selected_embedded_subs(dict(o, container=out_ext), probe_src)
    cover = _sidecar_cover(src) if o.get("embed_cover") else ""
    info_data = _load_info_dict(info)
    meta = _load_info_meta(info)
    template = str(o.get("output_template") or "")

    if not _has_action(o, probe_src, side_subs_embed, emb_subs, cover, meta, template,
                       burn_active=burn_effective):
        return result
    if _cancelled():
        result.update(ok=False, error="已取消")
        return result

    out_dir = out_dir or os.path.dirname(src) or "."
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception as e:
        result.update(ok=False, error="无法创建输出目录: " + repr(e)[:120])
        return result
    base, _ = os.path.splitext(src)
    if template:
        name = _render_output_name(template, info_data, probe_src, o, src, out_ext)
        dst = _unique_path(os.path.join(out_dir, name))
    elif os.path.basename(base).endswith("_post"):
        dst = _unique_path(os.path.join(out_dir, os.path.basename(base) + "." + out_ext))
    else:
        dst = _unique_path(os.path.join(out_dir, os.path.basename(base) + "_post." + out_ext))

    src_abs = os.path.abspath(src)
    dst_abs = os.path.abspath(dst)
    tmp_dir = tempfile.mkdtemp(prefix="vcg_pp_")
    tmp_dst = os.path.join(out_dir, ".%s.pp.%s.%s.%s" % (
        os.path.basename(base)[:40], os.getpid(), int(time.time() * 1000) % 100000, out_ext))
    tmp_artifacts = []

    try:
        # 如果烧录目标是内嵌字幕，先抽取到临时文件
        if burn_needs_extract is not None:
            st = burn_needs_extract
            idx = int(st.get("track", 0))
            scodec = str(st.get("codec") or "").lower()
            if scodec in _BITMAP_SUB_CODECS:
                result.update(ok=False, error="烧录内嵌位图字幕暂不支持（请使用外挂 SRT/ASS 或先提取）")
                return result
            ext = "ass" if scodec in ("ass", "ssa") else "srt"
            burn_file = os.path.join(tmp_dir, "burn.%d.%s" % (idx, ext))
            ok, err = run_ffmpeg([str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
                                  "-i", src_abs, "-map", "0:s:%d" % idx,
                                  "-c:s", "ass" if ext == "ass" else "srt", burn_file],
                                 timeout=300, cancel=cancel)
            if not ok or not os.path.isfile(burn_file):
                result.update(ok=False, error="提取内嵌字幕用于烧录失败: " + (err or "")[:160])
                return result
            tmp_artifacts.append(burn_file)
        # 准备章节文件
        chap_file_eff = ""
        if chapters_file_norm:
            chap_file_eff, cerr = _prepare_chapters_file(src, chapters_file_norm, tmp_dir, ffmpeg=ffmpeg)
            if cerr:
                result.update(ok=False, error=cerr)
                return result
            if chap_file_eff and chap_file_eff.startswith(tmp_dir):
                tmp_artifacts.append(chap_file_eff)

        # 是否主文件需要 ffmpeg 重写；如果只是命名模板 / 附加产物，则走复制/移动快路径
        main_change = _needs_main_rewrite(
            o, side_subs_embed, emb_subs, cover, meta,
            chapters_file=chap_file_eff, burn_active=burn_effective)
        # 只有附加产物/命名模板等非转码需求时，不生成多余的 _post 主文件副本
        if not main_change and not template:
            dst = src
            dst_abs = src_abs

        probe_main = probe_src
        if main_change:
            # 真实探测：如果只是改了 subtitle_tracks 等但最终没有字幕，可能回退到无需转码？
            # 保持明确：用户显式改轨/改预设则执行。
            cmd = build_ffmpeg_command(
                ffmpeg, src, tmp_dst, o, sub_files=side_subs_embed, cover_file=cover, meta=meta,
                probe=probe_src, chapters_file=chap_file_eff, burn_file=burn_file)
            _log("执行后处理: " + os.path.basename(src) + " -> " + os.path.basename(dst))
            ok, err = run_ffmpeg(cmd, cancel=cancel)
            # 硬件编码器运行期不可用（无显卡/驱动）时自动回退 CPU 一次
            if not ok and o.get("hardware_fallback") and o.get("video_codec") in _HW_CODECS:
                cpu = _CPU_FALLBACK.get(o.get("video_codec"), "h264")
                _log("硬件编码失败，回退 CPU 编码 %s：%s" % (cpu, (err or "")[:120]))
                o2 = dict(o)
                o2["video_codec"] = cpu
                try:
                    if os.path.isfile(tmp_dst):
                        os.remove(tmp_dst)
                except Exception:
                    pass
                cmd = build_ffmpeg_command(
                    ffmpeg, src, tmp_dst, o2, sub_files=side_subs_embed, cover_file=cover, meta=meta,
                    probe=probe_src, chapters_file=chap_file_eff, burn_file=burn_file)
                ok, err = run_ffmpeg(cmd, cancel=cancel)
                if ok:
                    result["warnings"].append("硬件编码不可用，已回退 CPU 编码 %s" % cpu)
            if ok and (not os.path.isfile(tmp_dst) or os.path.getsize(tmp_dst) <= 0):
                ok, err = False, "ffmpeg 输出为空"
            if not ok:
                result.update(ok=False, error=err or "后处理失败")
                return result
            if o.get("verify", True):
                expected_subs = (len(side_subs_embed) + len(emb_subs)) if o.get("embed_subtitles") else 0
                v_ok, v_err = verify_media_output(tmp_dst, ffmpeg, o, src_probe=probe_src, expected_subs=expected_subs)
                if not v_ok:
                    try:
                        if os.path.isfile(tmp_dst):
                            os.remove(tmp_dst)
                    except Exception:
                        pass
                    result.update(ok=False, error=v_err or "成片质检失败")
                    return result
            try:
                os.replace(tmp_dst, dst)
            except Exception as e:
                try:
                    if os.path.isfile(tmp_dst):
                        os.remove(tmp_dst)
                except Exception:
                    pass
                result.update(ok=False, error="写入输出失败: " + repr(e)[:160])
                return result
            probe_main = probe_media(dst, ffmpeg=ffmpeg) or probe_src
            changed = True
        else:
            # 仅改名（命名模板）或仅附加产物：复制到目标名；必要时保留/删除源
            if src_abs != dst_abs:
                try:
                    shutil.copy2(src_abs, tmp_dst)
                    os.replace(tmp_dst, dst_abs)
                except Exception as e:
                    try:
                        if os.path.isfile(tmp_dst):
                            os.remove(tmp_dst)
                    except Exception:
                        pass
                    result.update(ok=False, error="写入输出失败: " + repr(e)[:160])
                    return result
                changed = True
            else:
                dst_abs = src_abs
                changed = False
        # 附加产物：截图/图集应按最终成片（可能已裁剪）的时长采样，而不是源文件时长
        extras_probe = dict(probe_src or {})
        if probe_main and probe_main.get("duration"):
            extras_probe["duration"] = probe_main.get("duration")
        extras, warns = _run_extras(src, dst_abs, o, ffmpeg, extras_probe, out_dir, sidecars_all,
                                    cancel=cancel, log=log)
        result["warnings"].extend(warns)
        # 删除源文件（仅当输出是不同文件且 remove_source）
        src_removed = False
        if o.get("remove_source") and dst_abs != src_abs:
            try:
                os.remove(src)
                src_removed = True
            except Exception:
                result["warnings"].append("删除源文件失败，已保留")
        files = [dst_abs] + ([] if src_removed else [src]) + extras
        # 保序去重
        seen = set()
        files = [f for f in files if not (os.path.normcase(os.path.abspath(f)) in seen or seen.add(os.path.normcase(os.path.abspath(f))))]
        if changed:
            _log("后处理完成: %s" % dst_abs)
        result.update(ok=True, output=dst_abs, changed=changed, files=files, extras=extras)
        return result
    finally:
        try:
            if os.path.isfile(tmp_dst):
                os.remove(tmp_dst)
        except Exception:
            pass
        for fp in tmp_artifacts:
            try:
                if os.path.isfile(fp):
                    os.remove(fp)
            except Exception:
                pass
        try:
            if os.path.isdir(tmp_dir):
                shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass


# ======================================================================
# 7. B 站弹幕保存（保持 v5.1.x 行为不变）
# ======================================================================
def _bili_headers():
    return {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Referer": "https://www.bilibili.com/",
        "Accept": "application/json, text/xml, */*",
    }


def _decode_http_body(data, encoding=""):
    """urllib 不会自动解压 Content-Encoding；弹幕接口实际返回 raw deflate（0x7c 0xda 开头）,
    不解压会把压缩字节当 XML 保存/判定为空，导致 B 站弹幕永远保存失败。"""
    enc = str(encoding or "").lower().strip()
    if not data:
        return data
    try:
        if enc == "gzip" or data[:2] == b"\x1f\x8b":
            import gzip
            return gzip.decompress(data)
        if enc == "deflate":
            import zlib
            try:
                return zlib.decompress(data)
            except Exception:
                return zlib.decompress(data, -15)
        if enc == "br":
            try:
                import brotli
                return brotli.decompress(data)
            except Exception:
                return data
    except Exception:
        return data
    return data


def _http_get_bytes(url, timeout=15, headers=None):
    req = urllib.request.Request(url, headers=headers or _bili_headers())
    # P3-3：严格出口作用域内（持久化计划/API/MCP 等）弹幕辅助请求必须同样走
    # 固定 DNS + 跳转复验的严格代理并先做 SSRF 校验，不能退回裸 urlopen 直连。
    _strict_url = ""
    try:
        import proxy_transport as _pt_dm
        _strict_url = _pt_dm.current_strict_egress_url()
    except Exception:
        _strict_url = ""
    if _strict_url:
        try:
            import ssrf_guard as _sg_dm
            if _sg_dm.is_active():
                _sg_dm.assert_url_allowed(url)
        except ImportError:
            pass
        import proxy_transport as _pt_dm2
        opener = _pt_dm2.build_opener(_strict_url, strict=True, use_bridge=False)
        with opener.open(req, timeout=timeout) as resp:
            data = resp.read()
            enc = ""
            try:
                enc = resp.headers.get("Content-Encoding") or ""
            except Exception:
                enc = ""
        return _decode_http_body(data, enc)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        enc = ""
        try:
            enc = resp.headers.get("Content-Encoding") or ""
        except Exception:
            enc = ""
    return _decode_http_body(data, enc)


def extract_bvid_cid(url="", bvid="", cid=""):
    text = str(url or "")
    m = re.search(r"(BV[0-9A-Za-z]{10})", text)
    bv = str(bvid or (m.group(1) if m else "")).strip()
    cid_val = str(cid or "").strip()
    if not cid_val:
        m2 = re.search(r"[?&]cid=(\d+)", text)
        if m2:
            cid_val = m2.group(1)
    return bv, cid_val


def save_bilibili_danmaku(out_base, url="", bvid="", cid="", timeout=15, log=None):
    """下载 B 站弹幕 XML 并转成 ASS 字幕；返回生成的文件路径列表（失败返回 []）。"""
    bv, cid_val = extract_bvid_cid(url, bvid, cid)
    if not cid_val and bv:
        try:
            raw = _http_get_bytes("https://api.bilibili.com/x/web-interface/view?bvid=" + urllib.parse.quote(bv), timeout=timeout)
            data = json.loads(raw.decode("utf-8", "replace"))
            cid_val = str(((data.get("data") or {}).get("cid")) or "")
        except Exception as e:
            if log:
                log("获取 B 站 cid 失败: " + repr(e)[:120])
            return []
    if not cid_val:
        return []
    try:
        xml_bytes = _http_get_bytes("https://comment.bilibili.com/%s.xml" % urllib.parse.quote(str(cid_val)), timeout=timeout)
    except Exception as e:
        if log:
            log("下载 B 站弹幕失败: " + repr(e)[:120])
        return []
    if not xml_bytes or b"<d " not in xml_bytes and b"<d>" not in xml_bytes:
        return []
    os.makedirs(os.path.dirname(out_base) or ".", exist_ok=True)
    xml_path = out_base + ".danmaku.xml"
    ass_path = out_base + ".danmaku.ass"
    with open(xml_path, "wb") as f:
        f.write(xml_bytes)
    try:
        ass_text = danmaku_xml_to_ass(xml_bytes)
    except Exception as e:
        if log:
            log("转换弹幕 ASS 失败: " + repr(e)[:120])
        return [xml_path]
    with open(ass_path, "w", encoding="utf-8-sig") as f:
        f.write(ass_text)
    return [xml_path, ass_path]


def _ass_time(sec):
    sec = max(0.0, float(sec or 0))
    cs = int(round(sec * 100))
    h = cs // 360000
    m = (cs % 360000) // 6000
    s = (cs % 6000) // 100
    c = cs % 100
    return "%d:%02d:%02d.%02d" % (h, m, s, c)


def _ass_escape(text):
    return str(text or "").replace("\\", "＼").replace("{", "｛").replace("}", "｝").replace("\n", " ")


def danmaku_xml_to_ass(xml_bytes, width=1920, height=1080, duration=8.0):
    """把 B 站弹幕 XML 转成基础 ASS：滚动弹幕按行错开，顶部/底部固定显示。"""
    root = ET.fromstring(xml_bytes)
    rows = []
    lane_next = {}
    for d in root.findall(".//d"):
        p = str(d.attrib.get("p") or "").split(",")
        if len(p) < 4:
            continue
        try:
            t = float(p[0])
            mode = int(float(p[1]))
            size = int(float(p[2]))
            color_int = int(float(p[3]))
        except Exception:
            continue
        text = "".join(d.itertext()).strip()
        if not text:
            continue
        rows.append((t, mode, size, color_int, text))
    rows.sort(key=lambda x: x[0])
    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: %d" % width,
        "PlayResY: %d" % height,
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Danmaku,Microsoft YaHei,36,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,"
        "0,0,0,0,100,100,0,0,1,2,0,7,10,10,10,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    events = []
    max_lanes = max(6, height // 52)
    for t, mode, size, color_int, text in rows:
        r = (color_int >> 16) & 0xFF
        g = (color_int >> 8) & 0xFF
        b = color_int & 0xFF
        # ASS 颜色是 BGR + &H
        ass_color = "&H%02X%02X%02X" % (b, g, r)
        safe = _ass_escape(text)
        if mode in (4, 5):
            align = 2 if mode == 4 else 8
            tag = r"{\an%d\c%s}" % (align, ass_color)
            events.append("Dialogue: 0,%s,%s,Danmaku,,0,0,0,,%s%s" % (
                _ass_time(t), _ass_time(t + 4.0), tag, safe))
        else:
            # 滚动弹幕：按开始时间选一条空闲轨道
            lane = None
            for i in range(max_lanes):
                if lane_next.get(i, 0) <= t:
                    lane = i
                    break
            if lane is None:
                lane = int(t * 10) % max_lanes
            y = 40 + lane * 48
            lane_next[lane] = t + max(2.0, duration * 0.75)
            tag = r"{\an7\pos(%d,%d)\move(%d,%d,%d,%d)\c%s}" % (
                width, y, width, y, -int(len(text) * 30), y, ass_color)
            events.append("Dialogue: 0,%s,%s,Danmaku,,0,0,0,,%s%s" % (
                _ass_time(t), _ass_time(t + duration), tag, safe))
    return "\n".join(header + events) + "\n"