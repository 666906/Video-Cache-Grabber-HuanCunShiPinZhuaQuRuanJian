# -*- coding: utf-8 -*-
"""DASH (MPD) 手动修复/下载器（v5.0.0）。

填补 v4.9.0 只有 HLS 修复、没有 DASH 修复的空白：
  · 解析静态 VOD MPD：BaseURL 单文件、SegmentTemplate（$Number$/$Time$/$Bandwidth$/
    $RepresentationID$ + SegmentTimeline）、SegmentList、各层级 BaseURL 继承；
  · 按清晰度上限 / 编码偏好选择视频与音频 Representation，下载分片后调用 ffmpeg 无转码封装；
  · 识别 ContentProtection（Widevine/PlayReady/FairPlay 等 DRM）并明确拒绝，不做任何解密绕过；
  · 直播（MPD@type="dynamic"）与多 Period 明确报错，避免只下一小段却误报成功；
  · 所有网络请求走调用方传入的代理策略（空字符串 = 强制直连，忽略系统代理）。

对外主要函数：
  parse_mpd(text, base_url="") -> dict
  pick_representations(parsed, quality="best", codec="auto") -> (video_rep, audio_rep)
  repair_dash_to_file(url, dest_mp4, ...) -> (output_path, error)
"""
import os
import re
import shutil
import subprocess
try:
    from child_env import clean_child_env
    def _aux_env():
        return clean_child_env()
except Exception:
    def _aux_env():
        return None
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import format_policy as _fmt_policy
import safe_headers
try:
    import media_validation as _mv
except Exception:  # pragma: no cover
    _mv = None

MAX_SEGMENTS_PER_REP = 20000
MIN_OUTPUT_BYTES = 512  # 增强版4：仅作绝对下限，实际按容器结构 + 真实解码校验（拒绝几十字节伪容器）


class DashRepairError(Exception):
    pass


def _local(tag):
    return str(tag or "").split("}", 1)[-1]


def _children(el, name):
    return [c for c in (list(el) if el is not None else []) if _local(c.tag) == name]


def _child(el, name):
    for c in (list(el) if el is not None else []):
        if _local(c.tag) == name:
            return c
    return None


def _text(el):
    return (el.text or "").strip() if el is not None else ""


def _int(v, default=0):
    try:
        return int(float(str(v).strip()))
    except Exception:
        return default


def _base_url(el, parent_base):
    b = _child(el, "BaseURL")
    raw = _text(b)
    if not raw:
        return parent_base
    try:
        return urllib.parse.urljoin(parent_base or "", raw)
    except Exception:
        return raw


def parse_iso_duration(s):
    """解析 ISO-8601 duration（PT1H2M3.5S / P1DT2H）为秒；失败返回 0。"""
    m = re.match(
        r"^\s*P(?:(?P<d>\d+(?:\.\d+)?)D)?"
        r"(?:T(?:(?P<h>\d+(?:\.\d+)?)H)?(?:(?P<m>\d+(?:\.\d+)?)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?)?\s*$",
        str(s or ""), re.I)
    if not m:
        return 0.0
    try:
        return (float(m.group("d") or 0) * 86400.0 + float(m.group("h") or 0) * 3600.0
                + float(m.group("m") or 0) * 60.0 + float(m.group("s") or 0))
    except Exception:
        return 0.0


def _template_attrs(el):
    if el is None:
        return {}
    return {str(k): str(v) for k, v in el.attrib.items()}


def _merge_template(parent, own):
    out = dict(parent or {})
    out.update(own or {})
    return out


def _fill_template(template, rep_id, bandwidth, number=None, time_val=None, width=None):
    s = str(template or "")
    s = s.replace("$RepresentationID$", str(rep_id or ""))
    s = s.replace("$Bandwidth$", str(bandwidth or 0))
    if width is not None:
        s = s.replace("$Width$", str(width))
    if number is not None:
        # $Number$ 或 $Number%05d$
        def _n(m):
            fmt = m.group(1) or ""
            return _format_number(int(number), fmt)
        s = re.sub(r"\$Number(?:%([0-9]*d))?\$", _n, s)
    if time_val is not None:
        def _t(m):
            fmt = m.group(1) or ""
            return _format_number(int(time_val), fmt)
        s = re.sub(r"\$Time(?:%([0-9]*d))?\$", _t, s)
    return s


def _format_number(val, fmt):
    if not fmt:
        return str(val)
    try:
        # fmt 形如 05d
        m = re.match(r"^0?(\d*)d$", fmt)
        if m:
            width = int(m.group(1) or 0)
            return str(val).zfill(width)
    except Exception:
        pass
    return str(val)


def _abs(base, u):
    try:
        return urllib.parse.urljoin(base or "", str(u or ""))
    except Exception:
        return str(u or "")


def _parse_byterange(raw):
    s = str(raw or "").strip()
    if not s:
        return None
    m = re.match(r"^\s*(\d+)\s*-\s*(\d+)\s*$", s)
    if not m:
        return None
    start, end = int(m.group(1)), int(m.group(2))
    if start < 0 or end < start:
        return None
    return start, end


def _parse_segment_template(tpl_attrs, rep_el, rep_base, rep, period_dur, max_segments):
    """根据 SegmentTemplate + 可选 SegmentTimeline 展开分片列表。"""
    tpl = _merge_template(tpl_attrs, _template_attrs(_child(rep_el, "SegmentTemplate")))
    media = tpl.get("media") or ""
    init = tpl.get("initialization") or ""
    if not media:
        return None
    init_url = _abs(rep_base, _fill_template(init, rep["id"], rep["bandwidth"], number=0, time_val=0,
                                             width=rep.get("width"))) if init else ""
    segs = []
    timescale = _int(tpl.get("timescale"), 1) or 1
    start_number = _int(tpl.get("startNumber"), 1)
    st_el = _child(rep_el, "SegmentTemplate")
    tl_el = _child(st_el, "SegmentTimeline") if st_el is not None else None
    if tl_el is None:
        tl_el = _child(rep_el, "SegmentTimeline")
    if tl_el is not None:
        t = 0
        s_els = _children(tl_el, "S")
        for s_idx, s_el in enumerate(s_els):
            if len(segs) >= max_segments:
                break
            d = _int(s_el.attrib.get("d"), 0)
            if d <= 0:
                continue
            if "t" in s_el.attrib:
                t = _int(s_el.attrib.get("t"), t)
            r = _int(s_el.attrib.get("r"), 0)
            if r < 0:
                # r=-1：重复到下一个 S@t（或 Period 结束/上限）
                next_t = None
                if s_idx + 1 < len(s_els) and "t" in s_els[s_idx + 1].attrib:
                    next_t = _int(s_els[s_idx + 1].attrib.get("t"), 0)
                end_t = next_t if next_t and next_t > t else (t + int(max(0.0, period_dur or 0.0) * timescale))
                repeat = max(0, int((end_t - t + d - 1) // d) - 1) if end_t > t else 0
                repeat = min(repeat, max_segments - len(segs) - 1)
            else:
                repeat = max(0, min(r, max_segments - len(segs) - 1))
            for i in range(repeat + 1):
                if len(segs) >= max_segments:
                    break
                u = _abs(rep_base, _fill_template(media, rep["id"], rep["bandwidth"],
                                                  time_val=t, width=rep.get("width")))
                segs.append({"url": u, "range": None, "duration": d / float(timescale)})
                t += d
    else:
        sd = _int(tpl.get("duration"), 0)
        if sd <= 0 or period_dur <= 0:
            return None
        total_dur = period_dur
        count = int((total_dur * timescale + sd - 1) // sd)
        count = max(1, min(count, max_segments))
        for i in range(count):
            num = start_number + i
            u = _abs(rep_base, _fill_template(media, rep["id"], rep["bandwidth"],
                                              number=num, width=rep.get("width")))
            segs.append({"url": u, "range": None, "duration": sd / float(timescale)})
    return {"kind": "template", "init_url": init_url, "segments": segs}


def _parse_segment_list(rep_el, rep_base, rep):
    sl = _child(rep_el, "SegmentList")
    if sl is None:
        return None
    init_el = _child(sl, "Initialization")
    init_url = ""
    if init_el is not None:
        src = init_el.attrib.get("sourceURL") or ""
        if src:
            init_url = _abs(rep_base, src)
    segs = []
    for s in _children(sl, "SegmentURL"):
        media = s.attrib.get("media") or ""
        if not media:
            continue
        segs.append({"url": _abs(rep_base, media),
                     "range": _parse_byterange(s.attrib.get("mediaRange") or ""),
                     "duration": 0.0})
    return {"kind": "list", "init_url": init_url, "segments": segs}


def parse_mpd(text, base_url=""):
    """解析 MPD 文本，返回结构化 dict；遇到 DRM/dynamic 等标记只记录，不抛异常。

    返回字段：
      drm: 命中 ContentProtection 时的 scheme 描述（空串=无）
      dynamic: 是否直播清单
      periods: Period 数量
      duration: 秒
      representations: [{id, type(video/audio/other), mime, codecs, width, height, bandwidth,
                         base_url, segment:{kind, init_url, segments} | None}]
      error: 解析失败原因（空串=正常）
    """
    out = {"drm": "", "dynamic": False, "periods": 0, "duration": 0.0,
           "representations": [], "error": "", "base_url": str(base_url or "")}
    raw = str(text or "")
    if not raw.strip():
        out["error"] = "MPD 内容为空"
        return out
    if "<!DOCTYPE" in raw.upper() or "<!ENTITY" in raw.upper():
        out["error"] = "MPD 包含 DOCTYPE/ENTITY，出于安全考虑拒绝解析"
        return out
    try:
        root = ET.fromstring(raw)
    except Exception as e:
        out["error"] = "MPD XML 解析失败：" + str(e)[:120]
        return out
    if _local(root.tag) != "MPD":
        out["error"] = "根节点不是 MPD"
        return out
    out["base_url"] = _base_url(root, base_url)
    mpd_base = out["base_url"]
    out["dynamic"] = str(root.attrib.get("type") or "static").strip().lower() == "dynamic"
    out["duration"] = parse_iso_duration(root.attrib.get("mediaPresentationDuration"))
    # DRM 检测：任一 ContentProtection 节点都视为受保护流
    for el in root.iter():
        if _local(el.tag) == "ContentProtection":
            scheme = (el.attrib.get("schemeIdUri") or el.attrib.get("value") or "ContentProtection")
            if not out["drm"]:
                out["drm"] = str(scheme)[:160]
    periods = _children(root, "Period")
    out["periods"] = len(periods)
    if not periods:
        return out
    period = periods[0]
    p_base = _base_url(period, mpd_base)
    p_dur = parse_iso_duration(period.attrib.get("duration")) or out["duration"]
    for aset in _children(period, "AdaptationSet"):
        a_base = _base_url(aset, p_base)
        a_tpl_el = _child(aset, "SegmentTemplate")
        a_tpl_attrs = _template_attrs(a_tpl_el)
        a_tl = _child(a_tpl_el, "SegmentTimeline") if a_tpl_el is not None else None
        a_mime = (aset.attrib.get("mimeType") or "").strip().lower()
        a_ct = (aset.attrib.get("contentType") or "").strip().lower()
        reps = _children(aset, "Representation")
        if not reps:
            # 没有 Representation 时把 AdaptationSet 自身当作一个流
            reps = [aset]
        for rep_el in reps:
            rep_base = _base_url(rep_el, a_base)
            mime = (rep_el.attrib.get("mimeType") or a_mime or "").strip().lower()
            ct = (rep_el.attrib.get("contentType") or a_ct or "").strip().lower()
            typ = "video" if ("video" in mime or "video" in ct) else (
                "audio" if ("audio" in mime or "audio" in ct) else "other")
            rep = {
                "id": rep_el.attrib.get("id") or "",
                "type": typ,
                "mime": mime,
                "content_type": ct,
                "codecs": rep_el.attrib.get("codecs") or aset.attrib.get("codecs") or "",
                "width": _int(rep_el.attrib.get("width") or aset.attrib.get("width"), 0),
                "height": _int(rep_el.attrib.get("height") or aset.attrib.get("height"), 0),
                "bandwidth": _int(rep_el.attrib.get("bandwidth") or aset.attrib.get("bandwidth"), 0),
                "base_url": rep_base,
                "segment": None,
            }
            # 1) SegmentTemplate（Representation 覆盖 AdaptationSet 属性；Timeline 也做合并）
            merged_tpl = _merge_template(a_tpl_attrs, _template_attrs(_child(rep_el, "SegmentTemplate")))
            rep_tl = _child(rep_el, "SegmentTimeline")
            if rep_tl is None and a_tl is not None:
                rep_tl = a_tl
            tl_dur = 0.0
            if rep_tl is not None:
                # 计算 timeline 时长供 confirm_large 估算
                ts = _int(merged_tpl.get("timescale"), 1) or 1
                for s_el in _children(rep_tl, "S"):
                    r = _int(s_el.attrib.get("r"), 0)
                    d = _int(s_el.attrib.get("d"), 0)
                    tl_dur += max(0, r + 1) * (d / float(ts))
            # 构造临时 rep_el 让 SegmentTemplate 解析能拿到合并后的属性和 Timeline
            rep_el_for_seg = rep_el
            if merged_tpl and _child(rep_el, "SegmentTemplate") is None:
                rep_el_for_seg = ET.Element("Representation", rep_el.attrib)
                st_el = ET.SubElement(rep_el_for_seg, "SegmentTemplate", merged_tpl)
                if rep_tl is not None:
                    st_el.append(rep_tl)
            seg = _parse_segment_template(merged_tpl if merged_tpl else None, rep_el_for_seg, rep_base, rep,
                                          tl_dur or p_dur, MAX_SEGMENTS_PER_REP)
            if seg is None:
                seg = _parse_segment_list(rep_el, rep_base, rep)
            if seg is None:
                # 3) BaseURL 直接指向单文件（SegmentBase 或省略分段信息）
                seg = {"kind": "base", "init_url": "", "segments": [{"url": rep_base, "range": None, "duration": 0.0}]}
            rep["segment"] = seg
            rep["duration"] = tl_dur or p_dur or out["duration"]
            out["representations"].append(rep)
    return out


def _codec_match(rep, codec):
    c = _fmt_policy.norm_codec(codec)
    if c == "auto":
        return True
    s = str(rep.get("codecs") or "").lower()
    if c == "h264":
        return "avc" in s or "h264" in s
    if c == "h265":
        return "hev" in s or "hvc" in s or "h265" in s
    if c == "vp9":
        return "vp09" in s or "vp9" in s
    if c == "av1":
        return "av01" in s or "av1" in s
    return True


def pick_representations(parsed, quality="best", codec="auto"):
    """从解析结果中挑出 (video_rep, audio_rep)（可能为 None）。"""
    reps = list((parsed or {}).get("representations") or [])
    videos = [r for r in reps if r.get("type") == "video"]
    audios = [r for r in reps if r.get("type") == "audio"]
    q = _fmt_policy.norm_quality(quality)
    c = _fmt_policy.norm_codec(codec)

    def _sort_key(r):
        h = _int(r.get("height"), 0)
        return (h, _int(r.get("bandwidth"), 0), _int(r.get("width"), 0))

    if videos:
        if c != "auto":
            matched = [r for r in videos if _codec_match(r, c)]
            if matched:
                videos = matched
        if q == "audio":
            video = None
        elif q == "best":
            video = sorted(videos, key=_sort_key, reverse=True)[0]
        else:
            limit = int(q)
            within = [r for r in videos if 0 < _int(r.get("height"), 0) <= limit]
            unknown = [r for r in videos if _int(r.get("height"), 0) <= 0]
            if within:
                video = sorted(within, key=_sort_key, reverse=True)[0]
            elif unknown:
                video = sorted(unknown, key=lambda r: _int(r.get("bandwidth"), 0), reverse=True)[0]
            else:
                # 只有高于上限的档位：选最接近上限的（高度最小），同高度取高码率
                video = sorted(videos, key=lambda r: (_int(r.get("height"), 0), _int(r.get("bandwidth"), 0)))[0]
    else:
        video = None
    audio = sorted(audios, key=lambda r: _int(r.get("bandwidth"), 0), reverse=True)[0] if audios else None
    return video, audio


class _SafeDashRedirectHandler(urllib.request.HTTPRedirectHandler):
    """E3：跨源/跨端口/HTTPS→HTTP 降级重定向时剥离非白名单头。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return new
        try:
            if safe_headers.redirect_requires_header_strip(req.full_url, new.full_url or newurl):
                for store in (new.headers, getattr(new, "unredirected_hdrs", {})):
                    safe_headers.strip_unsafe_headers_in_place(store)
        except Exception:
            pass
        return new


def _proxy_opener(proxy):
    p = str(proxy or "").strip()
    # D2：统一出站工厂；SOCKS5 经共享本地桥，空代理显式直连，非法协议显式报错不退回直连。
    try:
        import proxy_transport
        return proxy_transport.build_opener(p, handlers=[_SafeDashRedirectHandler()])
    except ValueError:
        try:
            import proxy_policy
            _safe = proxy_policy.redact_proxy_url(p)
        except Exception:
            _safe = ""
        raise DashRepairError("DASH 修复通道不支持该代理协议：%s" % (_safe or "无效代理地址"))


def _headers_for_target(src_url, dst_url, headers):
    """E3：按实际目标 URI 裁剪头；同源保留完整头，跨源/跨端口/降级只留安全头白名单。"""
    if not isinstance(headers, dict) or not headers:
        return headers
    try:
        cross = safe_headers.redirect_requires_header_strip(src_url, dst_url)
    except Exception:
        cross = True
    if not cross:
        return headers
    out = {}
    for k, v in headers.items():
        name = str(k or "").strip()
        low = name.lower()
        if low == "user_agent":
            name = "User-Agent"
        elif low == "accept_language":
            name = "Accept-Language"
        if name and safe_headers.is_safe_cross_origin_header(name):
            out[name] = v
    return out


def _http_get(url, headers, proxy, timeout, range_hdr=None, max_bytes=512 * 1024 * 1024, return_final=False):
    hdr = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
    for k, v in dict(headers or {}).items():
        if v is None:
            continue
        lk = str(k).lower()
        if lk == "referer":
            hdr["Referer"] = str(v)
        elif lk == "user_agent":
            hdr["User-Agent"] = str(v)
        elif lk == "cookie":
            hdr["Cookie"] = str(v)
        elif lk == "origin":
            hdr["Origin"] = str(v)
        elif lk == "accept_language":
            hdr["Accept-Language"] = str(v)
        else:
            hdr[str(k)] = str(v)
    if range_hdr:
        hdr["Range"] = "bytes=%d-%d" % (range_hdr[0], range_hdr[1])
    last_err = ""
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=hdr)
            opener = _proxy_opener(proxy)
            with opener.open(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                if status not in (200, 206):
                    raise DashRepairError("HTTP %s" % status)
                buf = bytearray()
                while len(buf) <= max_bytes:
                    chunk = resp.read(min(65536, max_bytes + 1 - len(buf)))
                    if not chunk:
                        break
                    buf.extend(chunk)
                    try:
                        from download_limits import acquire as _rl_acquire
                        _rl_acquire(len(chunk))
                    except Exception:
                        pass
                data = bytes(buf)
                if len(data) > max_bytes:
                    raise DashRepairError("分片超过大小上限")
                if return_final:
                    return data, (resp.geturl() or url)
                return data
        except DashRepairError:
            raise
        except urllib.error.HTTPError as e:
            last_err = "HTTP %s" % e.code
            if e.code in (400, 401, 403, 404, 410, 416):
                raise DashRepairError("请求失败：%s" % last_err)
        except Exception as e:
            last_err = repr(e)[:160]
        if attempt < 2:
            time.sleep(0.4 * (attempt + 1))
    raise DashRepairError("网络请求失败：%s" % (last_err or "未知错误"))


def _download_rep(rep, headers, proxy, timeout, tmp_path, progress, confirm_large, max_segments=MAX_SEGMENTS_PER_REP,
                  headers_base_url=""):
    seg_info = rep.get("segment") or {}
    segs = list(seg_info.get("segments") or [])
    if not segs:
        raise DashRepairError("Representation 没有可下载分片")
    if len(segs) > max_segments:
        raise DashRepairError("分片数量超过上限（%d）" % max_segments)
    # 体积预估与 1GB 确认规则
    if confirm_large is not None:
        est = 0
        dur = float(rep.get("duration") or 0.0)
        bw = _int(rep.get("bandwidth"), 0)
        if dur > 0 and bw > 0:
            est = int(bw * dur / 8.0)
        elif bw > 0 and len(segs):
            est = int(bw * 2 * len(segs) / 8.0)
        if est > 0:
            try:
                allow, deny = confirm_large(est)
                if not allow:
                    raise DashRepairError(str(deny or "用户取消下载"))
            except DashRepairError:
                raise
            except Exception:
                pass
    init_url = seg_info.get("init_url") or ""
    total = len(segs) + (1 if init_url else 0)
    done = 0
    written = 0
    with open(tmp_path, "wb") as f:
        if init_url:
            data = _http_get(init_url, _headers_for_target(headers_base_url, init_url, headers), proxy, timeout)
            if not data:
                raise DashRepairError("初始化分片为空")
            f.write(data)
            written += len(data)
            done += 1
            if progress:
                try:
                    progress(done, total)
                except Exception:
                    pass
        for idx, seg in enumerate(segs):
            _seg_url = seg.get("url") or ""
            data = _http_get(_seg_url, _headers_for_target(headers_base_url, _seg_url, headers),
                             proxy, timeout, range_hdr=seg.get("range"))
            if not data:
                raise DashRepairError("第 %d 个分片内容为空" % (idx + 1))
            f.write(data)
            written += len(data)
            done += 1
            if progress:
                try:
                    progress(done, total)
                except Exception:
                    pass
    if written < 16:
        raise DashRepairError("下载内容过小（%d 字节），可能分片不完整" % written)
    return written


def _looks_like_media(path):
    """增强版4：严格容器结构校验（真实 moov 轨道表 / TS PAT+PMT+PES / 非零载荷）。"""
    if _mv is None:
        return False
    return bool(_mv.validate_structural(path))


def _media_usable(path, ffmpeg_path=""):
    if _mv is None:
        return False
    if not _mv.validate_structural(path):
        return False
    ff, pr = _mv.find_probe_binary(ffmpeg_path)
    if ff or pr:
        return bool(_mv.probe_media_with_ffmpeg(path, ffmpeg_path))
    return True

def _mux_with_ffmpeg(ffmpeg_path, video_path, audio_path, dest_mp4, timeout=1800):
    if not ffmpeg_path or not os.path.isfile(ffmpeg_path):
        return False, "缺少 ffmpeg，无法合并 DASH 音视频"
    cmd = [ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error", "-nostdin"]
    if video_path:
        cmd += ["-i", video_path]
    if audio_path:
        cmd += ["-i", audio_path]
    cmd += ["-c", "copy", "-movflags", "+faststart"]
    if video_path and audio_path:
        cmd += ["-map", "0:v:0", "-map", "1:a:0"]
    cmd += [dest_mp4]
    try:
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                           encoding="utf-8", errors="replace", env=_aux_env(),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=timeout)
    except Exception as e:
        return False, "ffmpeg 执行失败：" + repr(e)[:120]
    if (r.returncode != 0 or not os.path.isfile(dest_mp4) or not _looks_like_media(dest_mp4)):
        detail = (r.stderr or "").strip().splitlines()[-1:] or [""]
        return False, "ffmpeg 封装失败：" + str(detail[0])[:160]
    return True, ""


def repair_dash_to_file(url, dest_mp4, headers=None, proxy="", ffmpeg_path="", work_dir="",
                        progress=None, timeout=20.0, max_segments=MAX_SEGMENTS_PER_REP,
                        confirm_large=None, preferred_quality="best", preferred_codec="auto",
                        mpd_text=""):
    """下载/修复一条 DASH (MPD) 地址，成功返回 (输出路径, "")，失败返回 ("", 错误信息)。"""
    work = ""
    try:
        url = str(url or "").strip()
        if not url and not str(mpd_text or "").strip():
            return "", "缺少 DASH(MPD) 地址"
        if str(mpd_text or "").strip():
            text = str(mpd_text)
            base_url = url
        else:
            data, _mpd_final = _http_get(url, headers or {}, proxy or "", timeout,
                                         max_bytes=4 * 1024 * 1024, return_final=True)
            try:
                text = data.decode("utf-8-sig")
            except Exception:
                text = data.decode("utf-8", "replace")
            base_url = _mpd_final or url
        parsed = parse_mpd(text, base_url)
        if parsed.get("error"):
            return "", "DASH 解析失败：" + str(parsed["error"])
        if parsed.get("drm"):
            return "", ("检测到 DRM 版权保护流（%s），本软件不支持解密破解，已停止下载"
                        % parsed["drm"])
        if parsed.get("dynamic"):
            return "", "该 DASH 清单是直播流（type=dynamic），请使用直播录制功能"
        if _int(parsed.get("periods"), 0) > 1:
            return "", "该 DASH 清单包含多个 Period，暂不支持多 Period 拼接下载"
        video, audio = pick_representations(parsed, preferred_quality, preferred_codec)
        if not video and not audio:
            return "", "DASH 清单里没有可用的视频或音频流"
        if _fmt_policy.norm_quality(preferred_quality) == "audio":
            if not audio:
                return "", "DASH 清单里没有可用的音频流"
            video = None
        os.makedirs(work_dir or tempfile.gettempdir(), exist_ok=True)
        work = tempfile.mkdtemp(prefix="dash_repair_", dir=(work_dir or None))
        v_path = os.path.join(work, "video.mp4") if video else ""
        a_path = os.path.join(work, "audio.m4a") if audio else ""

        def _seg_count(rep):
            return len((rep or {}).get("segment", {}).get("segments") or []) + (
                1 if ((rep or {}).get("segment") or {}).get("init_url") else 0)

        v_count = _seg_count(video)
        a_count = _seg_count(audio)
        total_all = max(1, v_count + a_count)

        def _wrap_progress(offset):
            def _cb(done, total):
                if not progress:
                    return
                try:
                    progress(min(total_all, offset + int(done)), total_all)
                except Exception:
                    pass
            return _cb

        if video:
            _download_rep(video, headers or {}, proxy or "", timeout, v_path,
                          _wrap_progress(0), confirm_large, max_segments=max_segments,
                          headers_base_url=url)
        if audio:
            _download_rep(audio, headers or {}, proxy or "", timeout, a_path,
                          _wrap_progress(v_count), confirm_large, max_segments=max_segments,
                          headers_base_url=url)
        os.makedirs(os.path.dirname(dest_mp4) or ".", exist_ok=True)
        if video and audio:
            ok, err = _mux_with_ffmpeg(ffmpeg_path, v_path, a_path, dest_mp4)
            if not ok:
                return "", err
        else:
            only = v_path if video else a_path
            if not _looks_like_media(only):
                return "", "DASH 下载结果容器结构无效（可能被拦截、分片损坏或伪造）"
            if ffmpeg_path and os.path.isfile(ffmpeg_path):
                ok, err = _mux_with_ffmpeg(ffmpeg_path, only if video else "", only if audio else "", dest_mp4)
                if ok:
                    pass
                elif video and _media_usable(only, ffmpeg_path):
                    # 仅在源文件本身通过真实解码校验时才允许回退复制，绝不无条件复制损坏/伪容器
                    shutil.copyfile(only, dest_mp4)
                else:
                    return "", err
            else:
                if not _media_usable(only, ""):
                    return "", "DASH 下载结果媒体校验未通过"
                shutil.copyfile(only, dest_mp4)
        try:
            _dsz = os.path.getsize(dest_mp4) if os.path.isfile(dest_mp4) else 0
        except Exception:
            _dsz = 0
        if _dsz < MIN_OUTPUT_BYTES:
            return "", "DASH 下载结果过小，可能未完整下载"
        if not _looks_like_media(dest_mp4):
            return "", "DASH 下载结果校验失败（不是有效媒体文件）"
        if not _media_usable(dest_mp4, ffmpeg_path):
            return "", "DASH 最终成品真实解码校验失败（可能媒体数据损坏）"
        return dest_mp4, ""
    except DashRepairError as e:
        return "", str(e)
    except Exception as e:
        return "", "DASH 修复失败：" + repr(e)[:180]
    finally:
        try:
            if work and os.path.isdir(work):
                shutil.rmtree(work, ignore_errors=True)
        except Exception:
            pass