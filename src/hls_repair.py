# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""HLS 手动修复/重封装器（v4.6.0）

设计目标（功能启发自猫抓的密钥/IV 手动修复与 N_m3u8DL-RE 的分片解析功能方向，非代码出处，代码独立重写）：
  · 解析主清单/媒体清单，自动选择最高码率主变体；
  · 支持 EXT-X-KEY(METHOD=AES-128 / NONE)、EXT-X-MAP、EXT-X-BYTERANGE、EXT-X-MEDIA-SEQUENCE 派生 IV；
  · 支持手动指定 16 字节密钥/IV（32 位 Hex、Base64 或 16 字节文本），覆盖清单内 key URI；
  · 解出结果做 TS 同步字节 / fMP4 盒 / ADTS 头校验，密钥错误会明确报错而不是产出乱码文件；
  · TS 分片顺序拼接后调用 ffmpeg 无转码封装成 MP4（faststart），ffmpeg 不可用/失败则保留可播放的 TS；
  · 不处理 DRM / SAMPLE-AES，不用于直播拉流（直播由 browser_worker 的直播录制通道负责）。
"""
import base64
import json
import os
import re
import shutil
try:
    from child_env import clean_child_env
    def _aux_env():
        return clean_child_env()
except Exception:
    def _aux_env():
        return None
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

import format_policy as _fmt_policy
import safe_headers
try:
    import media_validation as _mv
except Exception:  # pragma: no cover
    _mv = None


class HlsRepairError(Exception):
    pass


_ATTR_RE = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')
_BYTERANGE_RE = re.compile(r"^\s*(\d+)(?:@(\d+))?\s*$")
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")


def parse_key_material(raw):
    """把用户输入的密钥/IV 解析为 16 字节；格式错误抛 HlsRepairError。"""
    s = str(raw or "").strip()
    if not s:
        raise HlsRepairError("未提供密钥/IV")
    body = s[2:] if s.lower().startswith("0x") else s
    compact = re.sub(r"\s+", "", body)
    if len(compact) == 32 and _HEX_RE.match(compact):
        return bytes.fromhex(compact)
    try:
        pad = "=" * ((4 - len(compact) % 4) % 4)
        b = base64.b64decode(compact + pad, validate=True)
        if len(b) == 16:
            return b
    except Exception:
        pass
    try:
        b = compact.encode("latin-1")
        if len(b) == 16:
            return b
    except Exception:
        pass
    try:
        b = s.encode("latin-1")
        if len(b) == 16:
            return b
    except Exception:
        pass
    raise HlsRepairError("密钥/IV 格式不正确（请填 32 位 Hex、Base64 或 16 字节文本）")


def _parse_attrs(text):
    out = {}
    for m in _ATTR_RE.finditer(str(text or "")):
        k = (m.group(1) or "").upper()
        v = (m.group(2) or "").strip()
        if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
            v = v[1:-1]
        out[k] = v
    return out


def _parse_byterange(text, prev_end=None, url_key=""):
    m = _BYTERANGE_RE.match(str(text or ""))
    if not m:
        return None
    length = int(m.group(1))
    if m.group(2) is not None:
        off = int(m.group(2))
    elif prev_end is not None and url_key in prev_end:
        off = prev_end[url_key]
    else:
        off = 0
    if length <= 0:
        return None
    if prev_end is not None:
        prev_end[url_key] = off + length
    return length, off


def _abs_url(uri, base_url):
    u = str(uri or "").strip()
    if not u:
        return ""
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", u):
        return u
    try:
        return urllib.parse.urljoin(base_url, u)
    except Exception:
        return u


def _header_request(headers, extra=None):
    hdr = {}
    src = dict(headers or {})
    # 兼容 worker job 的小写字段
    low = {str(k).lower(): v for k, v in src.items() if v is not None}
    ua = str(low.get("user_agent") or low.get("user-agent") or "").strip()
    hdr["User-Agent"] = ua or ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                              "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
    hdr["Accept"] = "*/*"
    hdr["Accept-Encoding"] = "identity"
    if low.get("referer"):
        hdr["Referer"] = str(low["referer"])
    if low.get("origin"):
        hdr["Origin"] = str(low["origin"])
    if low.get("cookie"):
        hdr["Cookie"] = str(low["cookie"])
    if low.get("accept_language") or low.get("accept-language"):
        hdr["Accept-Language"] = str(low.get("accept_language") or low.get("accept-language"))
    if low.get("authorization"):
        hdr["Authorization"] = str(low["authorization"])
    for k, v in (extra or {}).items():
        hdr[k] = str(v)
    return hdr


def _headers_for_target(src_url, dst_url, headers):
    """清单/分片逐 URI 头裁剪：同源保留完整头，跨源/跨端口/降级只留安全头白名单。"""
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


class _SafeRepairRedirectHandler(urllib.request.HTTPRedirectHandler):
    """跨源/跨端口/降级重定向时仅保留安全头白名单，避免任意自定义认证头泄露给第三方 CDN。"""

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


def _http_get(url, headers=None, proxy="", timeout=20.0, max_bytes=256 * 1024 * 1024, range_tuple=None):
    """带显式代理策略的 GET；返回 (bytes, final_url, response_headers)。无代理时绕过系统环境代理。"""
    hdrs = _header_request(headers)
    if range_tuple:
        length, off = range_tuple
        hdrs["Range"] = "bytes=%d-%d" % (int(off), int(off) + int(length) - 1)
    proxy = str(proxy or "").strip()
    # D2：统一出站工厂；SOCKS5 经共享本地桥，空代理显式直连，非法协议显式报错不退回直连。
    try:
        import proxy_transport
        opener = proxy_transport.build_opener(proxy, handlers=[_SafeRepairRedirectHandler()])
    except ValueError:
        raise HlsRepairError("HLS 修复通道不支持该代理协议：%s" % _redact_url(proxy))
    req = urllib.request.Request(url, headers=hdrs)
    last = None
    try:
        from download_limits import read_chunk as _rl_read
    except Exception:
        _rl_read = None
    for attempt in range(3):
        try:
            with opener.open(req, timeout=timeout) as resp:
                final_url = resp.geturl() or url
                rh = {str(k).lower(): v for k, v in resp.headers.items()}
                enc = (rh.get("content-encoding") or "").lower()
                clen = 0
                try:
                    clen = int(rh.get("content-length") or 0)
                except Exception:
                    clen = 0
                if clen and clen > max_bytes + 1024:
                    raise HlsRepairError("响应过大（%d 字节）" % clen)
                buf = bytearray()
                while True:
                    chunk = _rl_read(resp, 65536) if _rl_read else resp.read(65536)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > max_bytes + 1024:
                        raise HlsRepairError("响应过大")
                data = bytes(buf)
                if enc == "gzip":
                    import gzip
                    data = gzip.decompress(data)
                elif enc == "deflate":
                    import zlib
                    try:
                        data = zlib.decompress(data)
                    except Exception:
                        data = zlib.decompress(data, -zlib.MAX_WBITS)
                status = getattr(resp, "status", 200)
                if range_tuple and status == 200:
                    # 服务器忽略 Range 返回整文件：本地切片（哪怕整文件刚好等于 off+len 也要切）
                    length, off = int(range_tuple[0]), int(range_tuple[1])
                    if off > 0 or len(data) > length:
                        data = data[off:off + length]
                return data, final_url, rh
        except urllib.error.HTTPError as e:
            last = "HTTP %s" % e.code
            if e.code in (400, 401, 403, 404, 410, 416):
                raise HlsRepairError("请求失败：%s（%s）" % (last, _redact_url(url)))
            if attempt < 2:
                time.sleep(0.4 * (attempt + 1))
                continue
            raise HlsRepairError("请求失败：%s（%s）" % (last, _redact_url(url)))
        except HlsRepairError:
            raise
        except Exception as e:
            last = repr(e)[:160]
            if attempt < 2:
                time.sleep(0.4 * (attempt + 1))
                continue
            raise HlsRepairError("网络请求失败：%s（%s）" % (last, _redact_url(url)))
    raise HlsRepairError("网络请求失败：%s" % (last or "未知错误"))


def _redact_url(url):
    try:
        p = urllib.parse.urlparse(url)
        return "%s://%s%s" % (p.scheme, p.hostname or "", p.path or "")
    except Exception:
        return "(url)"


def detect_hls_drm(text):
    """检测清单里的 DRM / 受保护流标记；命中返回可读原因（空串=未发现）。

    仅做识别与明确拒绝，不包含任何解密/绕过实现。
    """
    s = str(text or "")
    if "#EXTM3U" not in s[:4096]:
        return ""
    for line in s.splitlines():
        up = line.strip().upper()
        if not up.startswith("#EXT-X-"):
            continue
        if up.startswith("#EXT-X-SESSION-KEY") or up.startswith("#EXT-X-KEY"):
            body = line.split(":", 1)[1] if ":" in line else ""
            attrs = _parse_attrs(body)
            method = (attrs.get("METHOD") or "").upper()
            kf = (attrs.get("KEYFORMAT") or "identity").strip().lower()
            if method.startswith("SAMPLE-AES"):
                return "SAMPLE-AES/%s" % method
            if kf and kf != "identity":
                return "KEYFORMAT=%s" % attrs.get("KEYFORMAT", "")
        if "FAIRPLAY" in up or "WIDEVINE" in up or "PLAYREADY" in up:
            return up[:40]
    return ""


def _parse_master(text, base_url):
    """解析主清单，返回 [(bandwidth, resolution, url)]（按出现顺序）。"""
    variants = []
    lines = str(text or "").splitlines()
    for i, raw in enumerate(lines):
        line = raw.strip()
        if not line.upper().startswith("#EXT-X-STREAM-INF"):
            continue
        attrs = _parse_attrs(line.split(":", 1)[1] if ":" in line else "")
        try:
            bw = int(attrs.get("BANDWIDTH") or 0)
        except Exception:
            bw = 0
        res = attrs.get("RESOLUTION") or ""
        for j in range(i + 1, len(lines)):
            nxt = lines[j].strip()
            if not nxt:
                continue
            if nxt.startswith("#"):
                break
            variants.append((bw, res, _abs_url(nxt, base_url)))
            break
    return variants


def _parse_media(text, base_url):
    """解析媒体清单，返回 {segments, has_endlist, media_sequence, has_map}。"""
    lines = str(text or "").splitlines()
    segs = []
    has_endlist = False
    seq = 0
    current_key = None
    current_map = None
    pending_duration = 0.0
    pending_byterange_raw = ""
    pending_gap = False
    pending_discontinuity = False
    prev_end = {}
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            up = line.upper()
            if up.startswith("#EXT-X-MEDIA-SEQUENCE:"):
                try:
                    seq = int(line.split(":", 1)[1].strip())
                except Exception:
                    seq = 0
            elif up.startswith("#EXT-X-KEY"):
                attrs = _parse_attrs(line.split(":", 1)[1] if ":" in line else "")
                method = (attrs.get("METHOD") or "").upper()
                if method in ("", "NONE", "NULL"):
                    current_key = None
                else:
                    uri = _abs_url(attrs.get("URI") or "", base_url)
                    iv = attrs.get("IV") or ""
                    current_key = {"method": method, "uri": uri, "iv": iv,
                                   "keyformat": (attrs.get("KEYFORMAT") or "identity").lower()}
            elif up.startswith("#EXT-X-MAP"):
                attrs = _parse_attrs(line.split(":", 1)[1] if ":" in line else "")
                map_uri = _abs_url(attrs.get("URI") or "", base_url)
                map_br = None
                if attrs.get("BYTERANGE"):
                    map_br = _parse_byterange(attrs.get("BYTERANGE"), prev_end, "map:" + map_uri)
                current_map = {"uri": map_uri, "byterange": map_br, "key": current_key}
            elif up.startswith("#EXT-X-BYTERANGE:"):
                pending_byterange_raw = line.split(":", 1)[1].strip()
            elif up.startswith("#EXTINF:"):
                try:
                    pending_duration = float(line.split(":", 1)[1].split(",", 1)[0].strip())
                except Exception:
                    pending_duration = 0.0
            elif up.startswith("#EXT-X-GAP"):
                pending_gap = True
            elif up.startswith("#EXT-X-DISCONTINUITY"):
                pending_discontinuity = True
            elif up.startswith("#EXT-X-ENDLIST"):
                has_endlist = True
            continue
        # 媒体分片地址行
        uri = _abs_url(line, base_url)
        br = _parse_byterange(pending_byterange_raw, prev_end, uri) if pending_byterange_raw else None
        segs.append({
            "uri": uri,
            "seq": seq,
            "duration": pending_duration,
            "key": current_key,
            "map": current_map,
            "byterange": br,
            "gap": pending_gap,
            "discontinuity": pending_discontinuity,
        })
        seq += 1
        pending_duration = 0.0
        pending_byterange_raw = ""
        pending_gap = False
        pending_discontinuity = False
    return {"segments": segs, "has_endlist": has_endlist, "media_sequence": seq}


def _load_media_playlist(url, headers, proxy, timeout, depth=0, quality="best"):
    """抓取主/媒体清单；如果是主清单按清晰度偏好选择变体，返回 (text, final_url)。"""
    if depth > 3:
        raise HlsRepairError("主清单嵌套层数过深")
    data, final_url, _rh = _http_get(url, headers, proxy, timeout=timeout, max_bytes=4 * 1024 * 1024)
    try:
        text = data.decode("utf-8-sig")
    except Exception:
        text = data.decode("utf-8", "replace")
    if "#EXTM3U" not in text[:4096]:
        raise HlsRepairError("响应不是有效的 HLS(m3u8) 清单")
    drm = detect_hls_drm(text)
    if drm:
        raise HlsRepairError("检测到 DRM/受保护流（%s），本软件仅支持 AES-128 / 无加密流，不做解密破解" % drm)
    if "#EXT-X-STREAM-INF" in text:
        variants = _parse_master(text, final_url)
        variants = [v for v in variants if v[2]]
        if not variants:
            raise HlsRepairError("主清单里没有可用变体")
        _selected, ordered = _fmt_policy.pick_hls_variant(variants, quality)
        ordered = ordered or sorted(variants, key=lambda x: x[0], reverse=True)
        last_err = None
        for bw, _res, vurl in ordered:
            try:
                # E2：主清单里写死的跨主机变体 URL 也必须按目标 URI 裁剪头，不能只靠 302 处理器
                vheaders = _headers_for_target(url, vurl, headers)
                return _load_media_playlist(vurl, vheaders, proxy, timeout, depth + 1, quality=quality)
            except Exception as e:
                last_err = e
                continue
        raise HlsRepairError("主清单变体均无法加载：%s" % (last_err or "未知错误"))
    return text, final_url


def _aes128_cbc_decrypt(data, key, iv):
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except Exception as e:
        raise HlsRepairError("缺少 cryptography 解密组件：%s" % (repr(e)[:100]))
    try:
        dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        pt = dec.update(data) + dec.finalize()
    except Exception as e:
        raise HlsRepairError("AES-128 解密失败：%s" % (repr(e)[:100]))
    if not pt:
        return pt
    pad = pt[-1]
    if 1 <= pad <= 16 and len(pt) >= pad and pt[-pad:] == bytes([pad]) * pad:
        return pt[:-pad]
    return pt


def _segment_media_kind(data, expect_map=False):
    """识别分片媒体类型：ts / fmp4 / aac / id3-ts / id3-aac / id3-fmp4；未知返回空串。

    M2：ADTS/ID3 包装 AAC 与 TS/fMP4 分开识别，供后续按类型校验与封装，
    不再把裸 AAC 当成 TS 去跑 validate_ts_file。
    """
    if not data or len(data) < 4 or _mv is None:
        return ""
    d = bytes(data)
    if d[:3] == b"ID3":
        payload = _mv.strip_id3v2_bytes(d)
        if not payload:
            return ""
        inner = _segment_media_kind(payload, expect_map=expect_map)
        if inner in ("ts", "fmp4", "aac"):
            return "id3-" + inner
        return ""
    # MPEG-TS：188 字节包全同步 + PES + 非零载荷（片段级不强制每片都有 PAT/PMT）
    if len(d) >= 188 * 2 and d[0] == 0x47:
        if _mv.validate_ts_bytes(d, min_packets=2, require_tables=False):
            return "ts"
    # fMP4 init（moov 轨道表）或媒体分片（moof+mdat）
    head = d[:64]
    if expect_map:
        if len(d) >= 16 and (d[4:8] in (b"ftyp", b"styp", b"moov") or b"moov" in head):
            if _mv.validate_mp4_bytes(d, expect_init=True):
                return "fmp4"
        return ""
    if len(d) >= 16:
        if b"moof" in head or (len(d) >= 8 and d[4:8] in (b"styp", b"moof", b"sidx")):
            if _mv.validate_mp4_bytes(d, expect_media=True):
                return "fmp4"
        if d[4:8] in (b"ftyp", b"moov") or b"ftyp" in head:
            # 完整 MP4 或 init+片段拼接
            if _mv.validate_mp4_bytes(d, expect_init=False):
                return "fmp4"
    # ADTS AAC（严格帧长/连续同步头校验，不能只看 FF Fx + 非零字节）
    if len(d) >= 7 and d[0] == 0xFF and (d[1] & 0xF6) == 0xF0:
        if hasattr(_mv, "validate_adts_bytes"):
            if _mv.validate_adts_bytes(d):
                return "aac"
        elif _mv._adts_frames_ok(d, len(d)):
            return "aac"
    return ""


def _looks_like_media(data, expect_map=False):
    """增强版4/M2：严格校验解密后/下载的分片内容（TS / fMP4 / ADTS AAC / ID3 包装媒体）。"""
    return bool(_segment_media_kind(data, expect_map=expect_map))


def _normalize_segment_kind(kind):
    """把 id3-ts/id3-aac 包装类型规整为底层媒体类型；返回 (media_kind, strip_id3)。"""
    k = str(kind or "")
    if k.startswith("id3-"):
        return k[4:], True
    return k, False


def _output_structure_ok(path, is_fmp4=False, media_kind=""):
    """增强版4/M2：按完整容器结构校验修复产物（TS / fMP4 / ADTS AAC）。"""
    if _mv is None:
        return False
    mk = str(media_kind or ("fmp4" if is_fmp4 else "ts"))
    if mk == "fmp4":
        return bool(_mv.validate_mp4_file(path))
    if mk == "aac":
        try:
            return bool(_mv.validate_other_file(path, ".aac"))
        except Exception:
            return False
    return bool(_mv.validate_ts_file(path))


def _mp4_container_ok(path):
    if _mv is None:
        return False
    return bool(_mv.validate_mp4_file(path))


def _media_fully_usable(path, ffmpeg_path=""):
    """结构校验 + 有 ffmpeg 时真实解码采样。"""
    if _mv is None:
        return False
    if not _mv.validate_structural(path):
        return False
    ff, pr = _mv.find_probe_binary(ffmpeg_path)
    if ff or pr:
        return bool(_mv.probe_media_with_ffmpeg(path, ffmpeg_path))
    return True

def _key_bytes_from_response(data):
    if not data:
        raise HlsRepairError("密钥地址返回空内容")
    if len(data) == 16:
        return data
    txt = data.strip()
    try:
        s = txt.decode("ascii", "strict").strip()
    except Exception:
        s = ""
    if s:
        try:
            return parse_key_material(s)
        except HlsRepairError:
            pass
    if len(data) >= 16:
        return data[:16]
    raise HlsRepairError("密钥长度不是 16 字节（实际 %d 字节）" % len(data))


class _SegmentFetcher:
    def __init__(self, url, headers, proxy, timeout, custom_key_raw="", custom_iv_raw=""):
        # 以入口 URL 作为请求头信任锚：后续每个密钥/MAP/分片都按它裁剪
        self.url = url
        self.headers = headers or {}
        self.proxy = proxy or ""
        self.timeout = timeout
        self.custom_key = bytes(parse_key_material(custom_key_raw)) if str(custom_key_raw or "").strip() else None
        self.custom_iv = bytes(parse_key_material(custom_iv_raw)) if str(custom_iv_raw or "").strip() else None
        self.key_cache = {}
        self.tried_custom_key = False
        self.segments_done = 0

    def _headers_for_uri(self, uri):
        return _headers_for_target(self.url, uri, self.headers)

    def _key_for(self, key_info, seq):
        method = str((key_info or {}).get("method") or "").upper()
        if key_info and method not in ("NONE", "NULL", ""):
            if method != "AES-128":
                raise HlsRepairError("不支持的 HLS 加密方式：%s（仅支持 AES-128，不处理 DRM/SAMPLE-AES）" % method)
            kf = str(key_info.get("keyformat") or "identity").lower()
            if kf not in ("", "identity"):
                raise HlsRepairError("不支持的密钥格式：%s（不处理 DRM）" % kf)
            if self.custom_key is not None:
                iv = self.custom_iv
                if iv is None:
                    iv_hex = str((key_info or {}).get("iv") or "").strip()
                    iv = self._iv_from_hex(iv_hex) if iv_hex else None
                if iv is None:
                    iv = int(seq).to_bytes(16, "big")
                return self.custom_key, iv
        if not key_info or method in ("NONE", "NULL", ""):
            return None, None
        uri = str(key_info.get("uri") or "").strip()
        if not uri:
            raise HlsRepairError("清单声明 AES-128 加密但缺少密钥地址，请在设置里填写 HLS 手动修复密钥")
        if uri.lower().startswith(("skd://", "data:")):
            raise HlsRepairError("该密钥地址不是标准 HTTP 密钥（可能是 DRM），不支持")
        kb = self.key_cache.get(uri)
        if kb is None:
            data, _fu, _rh = _http_get(uri, self._headers_for_uri(uri), self.proxy, timeout=self.timeout, max_bytes=1024 * 1024)
            kb = _key_bytes_from_response(data)
            self.key_cache[uri] = kb
        iv_hex = str(key_info.get("iv") or "").strip()
        iv = self._iv_from_hex(iv_hex) if iv_hex else int(seq).to_bytes(16, "big")
        return kb, iv

    @staticmethod
    def _iv_from_hex(iv_hex):
        s = str(iv_hex or "").strip()
        if s.lower().startswith("0x"):
            s = s[2:]
        if len(s) != 32 or not _HEX_RE.match(s):
            raise HlsRepairError("清单里的 IV 格式无效")
        return bytes.fromhex(s)

    def _decode_maybe_encrypted(self, data, key_info, seq, validate=True):
        kb, iv = self._key_for(key_info, seq)
        if kb is not None:
            pt = _aes128_cbc_decrypt(data, kb, iv)
            if validate and not _looks_like_media(pt):
                raise HlsRepairError("密钥/IV 校验失败：解密后的内容不是有效的 TS/fMP4 媒体数据")
            return pt
        # 清单没有声明加密，但用户手动给了密钥：内容若不像媒体则尝试用自定义密钥解密（兼容清单缺 KEY 行）
        if self.custom_key is not None and validate and not _looks_like_media(data):
            iv2 = self.custom_iv or int(seq).to_bytes(16, "big")
            pt = _aes128_cbc_decrypt(data, self.custom_key, iv2)
            if _looks_like_media(pt):
                return pt
            raise HlsRepairError("密钥/IV 校验失败：自定义密钥无法解出有效媒体数据")
        return data

    def fetch_segment(self, seg, attempts=3):
        uri = seg["uri"]
        br = seg.get("byterange")
        last = None
        for attempt in range(attempts):
            try:
                data, _fu, _rh = _http_get(uri, self._headers_for_uri(uri), self.proxy, timeout=self.timeout,
                                           max_bytes=256 * 1024 * 1024,
                                           range_tuple=br if isinstance(br, tuple) else None)
                if br and len(data) < int(br[0]):
                    raise HlsRepairError("分片字节范围响应不完整（期望 %d 字节，实际 %d 字节）" % (
                        int(br[0]), len(data)))
                return self._decode_maybe_encrypted(data, seg.get("key"), seg.get("seq", 0))
            except HlsRepairError as e:
                last = e
                if attempt < attempts - 1:
                    time.sleep(0.4 * (attempt + 1))
                    continue
                raise
            except Exception as e:
                last = e
                if attempt < attempts - 1:
                    time.sleep(0.4 * (attempt + 1))
                    continue
                raise HlsRepairError("分片下载失败：%s" % (repr(e)[:140]))
        raise HlsRepairError(str(last or "分片下载失败"))

    def fetch_map(self, map_info, seq=0, attempts=3):
        uri = map_info.get("uri") or ""
        if not uri:
            return b""
        br = map_info.get("byterange")
        data = None
        last = None
        for attempt in range(attempts):
            try:
                data, _fu, _rh = _http_get(uri, self._headers_for_uri(uri), self.proxy, timeout=self.timeout,
                                           max_bytes=64 * 1024 * 1024,
                                           range_tuple=br if isinstance(br, tuple) else None)
                if br and len(data) < int(br[0]):
                    raise HlsRepairError("初始化段字节范围响应不完整（期望 %d 字节，实际 %d 字节）" % (
                        int(br[0]), len(data)))
                break
            except HlsRepairError as e:
                last = e
                if attempt < attempts - 1:
                    time.sleep(0.4 * (attempt + 1))
                    continue
                raise
            except Exception as e:
                last = e
                if attempt < attempts - 1:
                    time.sleep(0.4 * (attempt + 1))
                    continue
                raise HlsRepairError("初始化段下载失败：%s" % (repr(e)[:140]))
        if data is None:
            raise HlsRepairError(str(last or "初始化段下载失败"))
        key_info = map_info.get("key")
        return self._decode_maybe_encrypted(data, key_info, seq, validate=True)


def _unique_dest(path):
    """M5：实际输出扩展名统一查重，已有同名文件时追加 _1/_2...，绝不静默覆盖。"""
    path = str(path or "")
    if not path or not os.path.exists(path):
        return path
    root, ext = os.path.splitext(path)
    i = 1
    while True:
        cand = "%s_%d%s" % (root, i, ext)
        if not os.path.exists(cand):
            return cand
        i += 1


def _remux_ts_to_mp4(ffmpeg_path, ts_path, mp4_path):
    if not ffmpeg_path or not os.path.isfile(ffmpeg_path):
        return False
    cmd = [ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
           "-i", ts_path, "-c", "copy", "-movflags", "+faststart", "-f", "mp4", mp4_path]
    try:
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           text=True, encoding="utf-8", errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=900,
                           env=_aux_env())
        if (r.returncode == 0 and os.path.isfile(mp4_path) and _mp4_container_ok(mp4_path)
                and _media_fully_usable(mp4_path, ffmpeg_path)):
            return True
    except Exception:
        pass
    try:
        if os.path.exists(mp4_path):
            os.remove(mp4_path)
    except Exception:
        pass
    return False


def repair_hls_to_file(url, dest_mp4, dest_ts="", headers=None, proxy="", custom_key="",
                       custom_iv="", ffmpeg_path="", work_dir="", progress=None,
                       timeout=20.0, max_segments=20000, confirm_large=None, playlist_text="",
                       preferred_quality="best"):
    """下载并修复一条 HLS 直链，返回 (output_path, error)。

    · 支持 AES-128（清单密钥地址或手动密钥/IV）、EXT-X-MAP、EXT-X-BYTERANGE、主清单自动选最高码率；
    · 输出优先封装为 MP4；ffmpeg 不可用/封装失败且 TS 有效时保留 .ts 文件；
    · confirm_large(est_total_bytes) -> (allow, deny_message)：按已下载分片大小与时长动态估算总大小，
      预计超过大文件阈值时由调用方询问用户（与 yt-dlp / 直链下载共用 1GB 确认规则）；
    · 失败时返回 ("", 错误信息)，不抛出异常（调用方负责在日志/界面展示）。
    """
    work = ""
    try:
        if not str(url or "").strip():
            return "", "缺少 HLS 地址"
        custom_key_s = str(custom_key or "").strip()
        custom_iv_s = str(custom_iv or "").strip()
        if custom_key_s:
            parse_key_material(custom_key_s)   # 尽早校验格式
        if custom_iv_s:
            parse_key_material(custom_iv_s)
        if str(playlist_text or "").strip():
            # v4.8.0：优先用插件缓存下来的已绝对化 m3u8 正文，解决一次性/过期清单 URL 无法重新拉取的问题
            text = str(playlist_text)
            base_url = str(url or "")
            if "#EXTM3U" not in text[:4096]:
                raise HlsRepairError("缓存的 HLS(m3u8) 正文无效")
            if "#EXT-X-STREAM-INF" in text:
                variants = _parse_master(text, base_url)
                variants = [v for v in variants if v[2]]
                if not variants:
                    raise HlsRepairError("缓存的主清单里没有可用变体")
                _selected, ordered = _fmt_policy.pick_hls_variant(variants, preferred_quality)
                ordered = ordered or sorted(variants, key=lambda x: x[0], reverse=True)
                # 主清单里是绝对化后的变体地址；按清晰度偏好逐个尝试网络拉取
                loaded = None
                last_err = None
                for _bw, _res, vurl in ordered:
                    try:
                        # v4.9.2：缓存主清单的变体同样逐 URI 裁剪请求头
                        vheaders = _headers_for_target(url, vurl, headers or {})
                        loaded = _load_media_playlist(vurl, vheaders, proxy or "", timeout,
                                                      quality=preferred_quality)
                        break
                    except Exception as e:
                        last_err = e
                if loaded is None:
                    raise HlsRepairError("缓存主清单的变体均无法加载：%s" % (last_err or "未知错误"))
                text, base_url = loaded
        else:
            text, base_url = _load_media_playlist(url, headers or {}, proxy or "", timeout,
                                                  quality=preferred_quality)
        drm = detect_hls_drm(text)
        if drm:
            raise HlsRepairError("检测到 DRM/受保护流（%s），本软件仅支持 AES-128 / 无加密流，不做解密破解" % drm)
        parsed = _parse_media(text, base_url)
        segments = parsed["segments"]
        if not parsed["has_endlist"] and len(segments) > 0:
            # 没有 ENDLIST 的清单大概率是直播/事件流，修复器只适合 VOD，避免只录到开头几秒就报成功
            raise HlsRepairError("该 HLS 清单是直播/未结束流（缺少 #EXT-X-ENDLIST），请使用直播录制功能")
        if not segments:
            raise HlsRepairError("HLS 清单里没有可下载的分片")
        if len(segments) > max_segments:
            raise HlsRepairError("分片数量超过上限（%d）" % max_segments)
        # 跳过 EXT-X-GAP 空分片；如果全被跳过则报错
        usable = [s for s in segments if not s.get("gap")]
        if not usable:
            raise HlsRepairError("清单里的分片都被标记为不可用（EXT-X-GAP）")
        os.makedirs(work_dir or tempfile.gettempdir(), exist_ok=True)
        work = tempfile.mkdtemp(prefix="hls_repair_", dir=(work_dir or None))
        fetcher = _SegmentFetcher(url, headers or {}, proxy or "", timeout,
                                  custom_key_raw=custom_key_s, custom_iv_raw=custom_iv_s)
        is_fmp4 = any(s.get("map") for s in usable)
        media_kind = "fmp4" if is_fmp4 else ""
        raw_path = os.path.join(work, "init+segments.mp4" if is_fmp4 else "segments.bin")
        written = 0
        written_media = 0
        downloaded_dur = 0.0
        total_dur = sum(max(0.0, float(s.get("duration") or 0.0)) for s in usable)
        written_map_uri = ""
        total = len(usable)
        with open(raw_path, "wb") as f:
            for idx, seg in enumerate(usable):
                map_info = seg.get("map")
                if map_info and map_info.get("uri") and map_info.get("uri") != written_map_uri:
                    # 新的 EXT-X-MAP 初始化段：写到当前输出最前面（同一 MAP 不重复写）
                    init_data = fetcher.fetch_map(map_info, seg.get("seq", 0))
                    if init_data:
                        if not _looks_like_media(init_data, expect_map=True):
                            raise HlsRepairError("EXT-X-MAP 初始化段校验失败")
                        f.write(init_data)
                        written += len(init_data)
                        is_fmp4 = True
                        media_kind = "fmp4"
                        written_map_uri = map_info.get("uri") or ""
                data = fetcher.fetch_segment(seg)
                if not data:
                    raise HlsRepairError("第 %d 个分片内容为空" % (idx + 1))
                _sk = _segment_media_kind(data)
                if not _sk:
                    # 任何一片既不是有效 TS / fMP4 也不是 ADTS/ID3 包装 AAC：拒绝拼进成品
                    raise HlsRepairError("第 %d 个分片内容不是有效的 TS/fMP4/ADTS AAC 媒体数据（可能加密方式不支持或分片损坏）" % (idx + 1))
                _mk, _strip_id3 = _normalize_segment_kind(_sk)
                if not media_kind:
                    media_kind = _mk
                elif media_kind != _mk:
                    raise HlsRepairError("分片媒体类型不一致（%s 与 %s），无法拼接为单一成品" % (media_kind, _mk))
                if _strip_id3:
                    data = _mv.strip_id3v2_bytes(data) if _mv is not None else data
                    if not data:
                        raise HlsRepairError("第 %d 个分片 ID3 标签剥离后内容为空" % (idx + 1))
                written_media += len(data)
                downloaded_dur += max(0.0, float(seg.get("duration") or 0.0))
                if confirm_large is not None:
                    try:
                        if total_dur > 0 and downloaded_dur > 0:
                            est = int(written_media * total_dur / downloaded_dur)
                        else:
                            est = int(written_media * total / (idx + 1))
                        allow, deny_msg = confirm_large(est)
                        if not allow:
                            raise HlsRepairError(str(deny_msg or "用户取消下载"))
                    except HlsRepairError:
                        raise
                    except Exception:
                        pass
                f.write(data)
                written += len(data)
                fetcher.segments_done = idx + 1
                if progress:
                    try:
                        progress(idx + 1, total)
                    except Exception:
                        pass
        if not media_kind:
            media_kind = "fmp4" if is_fmp4 else "ts"
        if not _output_structure_ok(raw_path, is_fmp4=(media_kind == "fmp4"), media_kind=media_kind):
            raise HlsRepairError("修复结果过小或容器不完整（%d 字节，类型 %s），可能分片下载不完整" % (written, media_kind))
        os.makedirs(os.path.dirname(dest_mp4) or ".", exist_ok=True)
        # M2：纯 ADTS AAC 音频 HLS：有 ffmpeg 时重封装为 .m4a 并复核；无 ffmpeg 时保留 .aac
        if media_kind == "aac":
            _base_out = os.path.splitext(dest_mp4)[0]
            if ffmpeg_path and os.path.isfile(ffmpeg_path):
                dest_m4a = _unique_dest(_base_out + ".m4a")
                tmp_m4a = os.path.join(work, "audio_remux.m4a")
                cmd = [ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
                       "-i", raw_path, "-c", "copy", "-movflags", "+faststart", "-f", "ipod", tmp_m4a]
                try:
                    r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                       text=True, encoding="utf-8", errors="replace",
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=900,
                           env=_aux_env())
                except Exception:
                    r = None
                if (r is None or r.returncode != 0 or not os.path.isfile(tmp_m4a)
                        or not _mp4_container_ok(tmp_m4a)
                        or not _media_fully_usable(tmp_m4a, ffmpeg_path)):
                    raise HlsRepairError("ADTS AAC 重新封装或解码校验失败（分片可能损坏或伪造）")
                shutil.move(tmp_m4a, dest_m4a)
                return dest_m4a, ""
            dest_aac = _unique_dest(_base_out + ".aac")
            shutil.move(raw_path, dest_aac)
            return dest_aac, ""
        if media_kind == "fmp4":
            dest_mp4 = _unique_dest(dest_mp4)
            # 已是 fMP4 容器：有 ffmpeg 时必须成功重新封装并通过真实解码校验，失败不得 raw 回退
            if ffmpeg_path and os.path.isfile(ffmpeg_path):
                tmp_mp4 = os.path.join(work, "remux.mp4")
                cmd = [ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
                       "-i", raw_path, "-c", "copy", "-movflags", "+faststart", "-f", "mp4", tmp_mp4]
                try:
                    r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                       text=True, encoding="utf-8", errors="replace",
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=900,
                           env=_aux_env())
                except Exception:
                    r = None
                if (r is None or r.returncode != 0 or not os.path.isfile(tmp_mp4)
                        or not _mp4_container_ok(tmp_mp4)
                        or not _media_fully_usable(tmp_mp4, ffmpeg_path)):
                    raise HlsRepairError("fMP4 重新封装或解码校验失败（分片可能损坏或伪造）")
                shutil.move(tmp_mp4, dest_mp4)
                return dest_mp4, ""
            if not _media_fully_usable(raw_path, ffmpeg_path):
                raise HlsRepairError("fMP4 拼接结果容器/媒体校验未通过")
            shutil.move(raw_path, dest_mp4)
            return dest_mp4, ""
        # MPEG-TS：结构校验已在上方完成；有 ffmpeg 时封装失败必须确认 TS 本身可解码才能保留
        if ffmpeg_path and os.path.isfile(ffmpeg_path):
            _mp4_out = _unique_dest(dest_mp4)
            if _remux_ts_to_mp4(ffmpeg_path, raw_path, _mp4_out):
                return _mp4_out, ""
            if not _media_fully_usable(raw_path, ffmpeg_path):
                raise HlsRepairError("TS 封装失败且原 TS 媒体校验未通过（分片可能损坏或伪造）")
        elif not _media_fully_usable(raw_path, ffmpeg_path):
            raise HlsRepairError("TS 产物结构校验未通过")
        ts_out = _unique_dest(dest_ts or (os.path.splitext(dest_mp4)[0] + ".ts"))
        os.makedirs(os.path.dirname(ts_out) or ".", exist_ok=True)
        shutil.move(raw_path, ts_out)
        return ts_out, ""
    except HlsRepairError as e:
        return "", str(e)
    except Exception as e:
        return "", "HLS 修复失败：" + repr(e)[:180]
    finally:
        try:
            if work and os.path.isdir(work):
                shutil.rmtree(work, ignore_errors=True)
        except Exception:
            pass


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 3:
        print("usage: hls_repair.py <m3u8_url> <out.mp4> [key] [iv]")
        raise SystemExit(2)
    _k = sys.argv[3] if len(sys.argv) > 3 else ""
    _iv = sys.argv[4] if len(sys.argv) > 4 else ""
    _ff = os.environ.get("DY_FFMPEG") or ""
    out, err = repair_hls_to_file(sys.argv[1], sys.argv[2], headers={}, custom_key=_k, custom_iv=_iv,
                                  ffmpeg_path=_ff, work_dir=tempfile.gettempdir())
    print(json.dumps({"file": out, "err": err}, ensure_ascii=False))