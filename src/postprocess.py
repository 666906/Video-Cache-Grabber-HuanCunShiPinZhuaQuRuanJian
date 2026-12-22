# -*- coding: utf-8 -*-
"""下载后处理（v5.1.0）：转码 / 改容器 / 提取音频 / 字幕混流与烧录 /
封面与元数据内嵌 / B 站弹幕保存（XML + ASS）。

全部基于 ffmpeg（随便携版附带）与纯 Python，不引入外部服务。目标文件先写临时
文件，成功后再原子替换，失败不会破坏已下载的源文件。
"""
import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

CONTAINERS = ("auto", "mp4", "mkv", "webm", "mov", "mp3", "m4a", "flac", "wav", "opus")
AUDIO_CONTAINERS = ("mp3", "m4a", "flac", "wav", "opus")
VIDEO_CODECS = ("copy", "h264", "h265", "vp9", "av1")
AUDIO_CODECS = ("copy", "aac", "mp3", "opus", "flac", "pcm")

DEFAULT_POST_OPTIONS = {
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
}


def _clean_bool(v):
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "yes", "on", "是", "开启")


def normalize_options(raw=None, env=None):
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
    if container not in CONTAINERS:
        container = "auto"
    audio_only_raw = pick("audio_only", "DY_PP_AUDIO_ONLY", False)
    audio_only = _clean_bool(audio_only_raw) or container in AUDIO_CONTAINERS
    vcodec = str(pick("video_codec", "DY_PP_VIDEO_CODEC", "copy") or "copy").strip().lower()
    if vcodec not in VIDEO_CODECS:
        vcodec = "copy"
    acodec = str(pick("audio_codec", "DY_PP_AUDIO_CODEC", "copy") or "copy").strip().lower()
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
    }
    # 容器与编码的硬约束：webm 只接受 vp9/av1 + opus；不能直接 copy 不兼容编码时自动转码
    if not audio_only:
        if container == "webm":
            if vcodec == "copy" or vcodec not in ("vp9", "av1"):
                opts["video_codec"] = "vp9"
            if acodec == "copy" or acodec not in ("opus", "flac"):
                opts["audio_codec"] = "opus"
        if container == "mp4" and acodec == "opus":
            opts["audio_codec"] = "aac"
    if audio_only:
        if acodec == "copy":
            # 容器与源编码不匹配时 ffmpeg 会报错；按容器给一个合理默认音频编码
            opts["audio_codec"] = {"mp3": "mp3", "m4a": "aac", "flac": "flac",
                                   "wav": "pcm", "opus": "opus"}.get(container, "aac")
        opts["container"] = container if container in AUDIO_CONTAINERS else "m4a"
    return opts


def needs_processing(opts):
    o = opts or {}
    return bool(
        o.get("audio_only") or (o.get("container") not in (None, "", "auto"))
        or o.get("video_codec", "copy") != "copy" or o.get("audio_codec", "copy") != "copy"
        or str(o.get("burn_subtitles") or "").strip()
        or o.get("embed_subtitles") or o.get("embed_cover") or o.get("embed_metadata")
    )


def _escape_sub_path(path):
    p = os.path.abspath(path).replace("\\", "/")
    p = p.replace(":", "\\:").replace("'", "\\'")
    return p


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


def _load_info_meta(info):
    if isinstance(info, dict):
        data = info
    elif isinstance(info, str) and os.path.isfile(info):
        try:
            with open(info, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
    else:
        data = {}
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


_VIDEO_ENCODERS = {
    "h264": ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p"],
    "h265": ["-c:v", "libx265", "-preset", "medium", "-crf", "24", "-tag:v", "hvc1", "-pix_fmt", "yuv420p"],
    "vp9": ["-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0", "-deadline", "good", "-cpu-used", "4"],
    "av1": ["-c:v", "libaom-av1", "-crf", "32", "-b:v", "0", "-cpu-used", "6"],
}
_AUDIO_ENCODERS = {
    "aac": ["-c:a", "aac"],
    "mp3": ["-c:a", "libmp3lame"],
    "opus": ["-c:a", "libopus"],
    "flac": ["-c:a", "flac"],
    "pcm": ["-c:a", "pcm_s16le"],
}


def build_ffmpeg_command(ffmpeg, src, dst, opts, sub_files=None, cover_file="", meta=None):
    o = opts or normalize_options()
    cmd = [str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error", "-i", os.path.abspath(src)]
    sub_files = list(sub_files or [])
    cover_file = cover_file or ""
    if o.get("embed_cover") and cover_file and not o.get("audio_only"):
        cmd += ["-i", os.path.abspath(cover_file)]
    for sf in sub_files:
        cmd += ["-i", os.path.abspath(sf)]
    if o.get("audio_only"):
        enc = _AUDIO_ENCODERS.get(o.get("audio_codec", "aac"), ["-c:a", "aac"])
        if cover_file and o.get("embed_cover"):
            # 音频封面：附加封面图作为 attached_pic（输出仅音频 + 封面图）
            cmd = [str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
                   "-i", os.path.abspath(src), "-i", os.path.abspath(cover_file),
                   "-map", "0:a:0", "-map", "1:v:0"]
            cmd += enc
            if o.get("audio_codec") not in ("flac", "pcm"):
                cmd += ["-b:a", o.get("audio_bitrate", "192k")]
            cmd += ["-c:v", "mjpeg", "-disposition:v:0", "attached_pic"]
            if o.get("container") == "mp3":
                cmd += ["-id3v2_version", "3"]
        else:
            cmd += ["-vn", "-sn", "-dn"]
            cmd += enc
            if o.get("audio_codec") not in ("flac", "pcm"):
                cmd += ["-b:a", o.get("audio_bitrate", "192k")]
        if o.get("embed_metadata") and meta:
            for k, v in meta.items():
                cmd += ["-metadata", "%s=%s" % (k, v)]
        cmd += [os.path.abspath(dst)]
        return cmd

    # 视频路径：映射首条视频+音频（如果有）
    cmd += ["-map", "0:v:0?", "-map", "0:a:0?"]
    sub_idx = 1 + (1 if (o.get("embed_cover") and cover_file) else 0)
    for i in range(len(sub_files)):
        cmd += ["-map", "%d:0" % (sub_idx + i)]
    vcodec = o.get("video_codec", "copy")
    if vcodec != "copy":
        cmd += _VIDEO_ENCODERS.get(vcodec, [])
    else:
        cmd += ["-c:v", "copy"]
    acodec = o.get("audio_codec", "copy")
    if acodec != "copy":
        cmd += _AUDIO_ENCODERS.get(acodec, ["-c:a", "aac"])
        if acodec != "flac":
            cmd += ["-b:a", o.get("audio_bitrate", "192k")]
    else:
        cmd += ["-c:a", "copy"]

    if sub_files:
        container = o.get("container", "auto")
        if container in ("mp4", "mov"):
            cmd += ["-c:s", "mov_text"]
        else:
            cmd += ["-c:s", "copy"]
    else:
        cmd += ["-sn"]

    burn = str(o.get("burn_subtitles") or "").strip()
    if burn:
        vf = "subtitles='%s'" % _escape_sub_path(sub_files[0] if (burn.lower() == "auto" and sub_files) else burn)
        if vcodec == "copy":
            # 烧录字幕必须重编码视频
            cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p"]
        cmd += ["-vf", vf]

    if o.get("embed_cover") and cover_file:
        container = o.get("container", "auto")
        if container == "mkv":
            cmd += ["-map", "1:v:0", "-c:v:1", "copy", "-disposition:v:1", "attached_pic",
                    "-metadata:s:v:1", "title=Cover", "-metadata:s:v:1", "comment=Cover (front)"]
        else:
            cmd += ["-map", "1:v:0", "-c:v:1", "mjpeg", "-disposition:v:1", "attached_pic"]
    if o.get("embed_metadata") and meta:
        for k, v in meta.items():
            cmd += ["-metadata", "%s=%s" % (k, v)]
    container = o.get("container", "auto")
    if container in ("mp4", "mov"):
        cmd += ["-movflags", "+faststart"]
    cmd += [os.path.abspath(dst)]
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
                except Exception:
                    pass
                return False, "已取消"
            if timeout and time.time() - start > timeout:
                try:
                    proc.kill()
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


def postprocess_file(src, opts=None, info=None, ffmpeg="", out_dir="", cancel=None, log=None):
    """对单个下载文件执行后处理。返回 dict:
    {ok, output, error, changed, files}；不需要后处理时 ok=True, changed=False。
    """
    o = normalize_options(opts) if opts is not None else normalize_options()
    result = {"ok": True, "output": src, "error": "", "changed": False, "files": [src] if src else []}
    if not src or not os.path.isfile(src):
        result.update(ok=False, error="源文件不存在")
        return result
    do_burn = str(o.get("burn_subtitles") or "").strip()
    side_subs = _sidecar_subs(src, do_burn or (o.get("embed_subtitles") and True or "")) if (
        o.get("embed_subtitles") or do_burn) else []
    if do_burn and do_burn.lower() != "auto":
        side_subs = _sidecar_subs(src, do_burn)
    cover = _sidecar_cover(src) if o.get("embed_cover") else ""
    meta = _load_info_meta(info) if o.get("embed_metadata") else {}
    _core_change = bool(o.get("audio_only") or o.get("container") not in (None, "", "auto")
                        or o.get("video_codec", "copy") != "copy"
                        or o.get("audio_codec", "copy") != "copy"
                        or str(o.get("burn_subtitles") or "").strip())
    if not _core_change and not (o.get("embed_subtitles") and side_subs) \
            and not (o.get("embed_cover") and cover) and not (o.get("embed_metadata") and meta):
        # 没有可执行的后处理项（例如要求嵌字幕但旁边没有字幕文件）：原样返回，不生成重复文件
        return result
    if not needs_processing(o) or not ffmpeg or not os.path.isfile(str(ffmpeg)):
        if needs_processing(o) and not os.path.isfile(str(ffmpeg or "")):
            result.update(ok=False, error="未找到 ffmpeg，无法执行后处理")
        return result
    container = o.get("container", "auto")
    src_ext = os.path.splitext(src)[1].lstrip(".").lower()
    if container == "auto":
        out_ext = ("m4a" if o.get("audio_only") else (src_ext or "mp4"))
    else:
        out_ext = container
    out_dir = out_dir or os.path.dirname(src) or "."
    base, _ = os.path.splitext(src)
    if os.path.basename(base).endswith("_post"):
        dst = _unique_path(os.path.join(out_dir, os.path.basename(base) + "." + out_ext))
    else:
        dst = _unique_path(os.path.join(out_dir, os.path.basename(base) + "_post." + out_ext))
    # 临时文件名必须以目标扩展名结尾，否则 ffmpeg 无法推断输出封装格式
    tmp_dst = os.path.join(out_dir, ".%s.pp.%s.%s.%s" % (
        os.path.basename(base)[:40], os.getpid(), int(time.time() * 1000) % 100000, out_ext))
    cmd = build_ffmpeg_command(ffmpeg, src, tmp_dst, o, sub_files=side_subs, cover_file=cover, meta=meta)
    ok, err = run_ffmpeg(cmd, cancel=cancel)
    if ok and (not os.path.isfile(tmp_dst) or os.path.getsize(tmp_dst) <= 0):
        ok, err = False, "ffmpeg 输出为空"
    if not ok:
        try:
            if os.path.isfile(tmp_dst):
                os.remove(tmp_dst)
        except Exception:
            pass
        result.update(ok=False, error=err or "后处理失败")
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
    files = [dst]
    if o.get("remove_source") and os.path.abspath(dst) != os.path.abspath(src):
        try:
            os.remove(src)
        except Exception:
            files.append(src)
    else:
        files.append(src)
    if log:
        try:
            log("后处理完成: %s" % dst)
        except Exception:
            pass
    result.update(ok=True, output=dst, changed=True, files=files)
    return result


# ---------------- B 站弹幕保存 ----------------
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