# -*- coding: utf-8 -*-
"""N_m3u8DL-RE 第二下载引擎封装（v5.3.0）

定位：HLS / DASH / 直播的**兜底引擎**。主通道仍是内置下载器与 yt-dlp；只有它们失败时，
且便携 runtime 中存在 N_m3u8DL-RE 可执行文件（``runtime/N_m3u8DL-RE.exe``，也支持环境变量
``DY_NM3U8DL_RE`` 指定路径/目录），才会调用本模块。不新增任何界面开关，不改变操作方式。

设计要点（与主下载逻辑保持同一套规则）：
- 只使用 release 发行版真实支持的参数（经 v0.6.0-beta 20260628 Linux 二进制逐项实测）；
- 固定 ``--no-log`` / ``--no-ansi-color`` / ``--ui-language en-US``：不写日志文件、输出可解析；
- 固定 ``--use-system-proxy false``：代理策略完全由本软件决定（有上游代理才传 ``--custom-proxy``），
  与 yt-dlp 的 ``--proxy ""`` 逻辑一致，避免被 Windows 系统代理绕过；
- ``--auto-select`` 自动选最佳轨；点播完自动 ``-M format=mp4`` 混流（需要 ffmpeg）；
- 直播：``--live-real-time-merge`` + 时长上限 ``--live-record-limit`` + 空闲超时；
- 大文件确认：``download()`` 轮询下载目录体积，跨过阈值时回调 ``large_confirm(proc, size)``，
  由调用方复用现有 1 GB 暂停/询问机制（暂停进程→弹窗→恢复或终止），绝不绕过确认规则；
- 取消：轮询 ``cancel_check()`` 或外部 kill，返回错误文本“已取消下载”，调用方按原有取消流程处理；
- 失败分类兜底：解码输出尾部错误信息，调用方只把本引擎错误拼在原错误后面，不覆盖主通道提示。

许可证：本文件为本项目原创封装代码；N_m3u8DL-RE 本体为 MIT 许可证（见 THIRD_PARTY_NOTICES.md）。
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request

import proxy_transport
import safe_headers
import ssrf_guard
try:
    import media_validation as _mv
except Exception:  # pragma: no cover
    _mv = None

try:
    import ytdlp_runtime as _ytdlp_runtime
except Exception:  # pragma: no cover
    _ytdlp_runtime = None

NMRE_ENV = "DY_NM3U8DL_RE"
_EXE_NAMES = ("N_m3u8DL-RE.exe", "N_m3u8DL-RE", "nm3u8dl-re.exe", "nm3u8dl-re")
_SUBDIRS = ("", "bin", "tools")

MEDIA_EXTS = (".mp4", ".mkv", ".ts", ".m4a", ".mp3", ".flv", ".webm", ".aac", ".mov")

# 不转发给 N_m3u8DL-RE 的请求头（hop-by-hop / 由它自己计算）
_SKIP_HEADERS = frozenset((
    "host", "content-length", "connection", "transfer-encoding", "accept-encoding",
    "range", "if-range", "upgrade", "proxy-connection", "proxy-authorization",
    "te", "trailer",
))

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _candidate_dirs(runtime_dir=None, engine_dir=None):
    if _ytdlp_runtime is not None:
        try:
            return _ytdlp_runtime.candidate_runtime_dirs(runtime_dir=runtime_dir,
                                                          engine_dir=engine_dir)
        except Exception:
            pass
    out = []
    for d in (runtime_dir, os.environ.get("DY_RUNTIME_DIR", "")):
        if d and os.path.isdir(d):
            out.append(os.path.abspath(d))
    return out


def find_nmre(runtime_dir=None, engine_dir=None):
    """定位 N_m3u8DL-RE 可执行文件；找不到返回空串。

    查找顺序：环境变量 ``DY_NM3U8DL_RE``（文件或目录）→ 便携 runtime 目录及 bin/tools 子目录
    → 程序目录（engine 的上一级 / 传入的 engine_dir）。不扫描系统 PATH，避免调用到版本不明的旧文件。
    """
    env_val = os.environ.get(NMRE_ENV, "").strip().strip('"')
    if env_val:
        if os.path.isfile(env_val):
            return os.path.abspath(env_val)
        if os.path.isdir(env_val):
            for nm in _EXE_NAMES:
                p = os.path.join(env_val, nm)
                if os.path.isfile(p):
                    return os.path.abspath(p)
    for base in _candidate_dirs(runtime_dir, engine_dir):
        for sub in _SUBDIRS:
            d = os.path.join(base, sub) if sub else base
            for nm in _EXE_NAMES:
                p = os.path.join(d, nm)
                try:
                    if os.path.isfile(p):
                        return os.path.abspath(p)
                except Exception:
                    continue
    return ""


def media_kind(url, content_type=""):
    """判断 URL 是否直链 HLS/DASH；返回 ``"hls"`` / ``"dash"`` / ``""``。"""
    s = str(url or "").strip()
    ct = str(content_type or "").lower()
    try:
        path = urllib.parse.urlparse(s).path.lower()
        ext = os.path.splitext(path)[1]
    except Exception:
        ext = ""
    if "mpegurl" in ct and ext not in (".mpd",):
        return "hls"
    if "dash+xml" in ct:
        return "dash"
    if ext in (".m3u8", ".m3u"):
        return "hls"
    if ext == ".mpd":
        return "dash"
    return ""


def is_hls_or_dash_url(url, content_type=""):
    return bool(media_kind(url, content_type))


def _url_origin(url):
    """返回 (scheme, hostname, port)；用于判断是否跨源/降级（含不同端口）。"""
    return safe_headers.url_origin(url)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """跨源/跨端口/降级重定向时仅保留安全头白名单，避免任意自定义认证头泄露。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # M1：每一次重定向都重新验证目标（独立于初始 URL 检查，防公网→内网跳转）。
        ssrf_guard.assert_redirect_allowed(req.full_url, newurl)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return None
        try:
            if safe_headers.redirect_requires_header_strip(req.full_url, new.full_url or newurl):
                for store in (new.headers, new.unredirected_hdrs):
                    safe_headers.strip_unsafe_headers_in_place(store)
        except Exception:
            pass
        return new


def _build_safe_opener(proxy="", cookie_jar=None):
    """统一走 proxy_transport：支持 http/https/socks5/socks5h，空代理显式直连。

    不支持的协议（如 socks4://）直接抛 ValueError，绝不静默退回直连。
    """
    return proxy_transport.build_opener(
        proxy, cookie_jar=cookie_jar, handlers=[_SafeRedirectHandler()],
        strict=True, use_bridge=False)


def _headers_for_target(src_url, dst_url, headers):
    """跨源/跨端口或 HTTPS→HTTP 降级时只保留安全头白名单（主清单→变体流同规则）。"""
    if not isinstance(headers, dict) or not headers:
        return headers
    try:
        if not safe_headers.redirect_requires_header_strip(src_url, dst_url):
            return headers
    except Exception:
        pass
    return safe_headers.filter_cross_origin_headers(headers)


_DIRECT_MEDIA_EXTS = frozenset((
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".flv", ".ts", ".m4a", ".mp3",
    ".aac", ".ogg", ".oga", ".wav", ".opus", ".3gp", ".avi", ".wmv", ".m2ts", ".mts",
))


def _url_looks_manifest_path(url):
    """路径/查询参数是否可能指向 HLS/DASH（仅明确清单线索，避免消耗一次性直链 token）。

    增强版4：去除 ;jsessionid=... 矩阵参数与尾部斜杠后判断扩展名；不再因 live/v/play/stream
    这类通用路径词触发预探测（例如 /live/stream、/live/clip.mp4;jsessionid=ABC 不再误判）。
    """
    try:
        u = urllib.parse.urlparse(str(url or "").strip())
        raw_path = urllib.parse.unquote(u.path or "").lower()
        query = urllib.parse.parse_qs(u.query or "", keep_blank_values=False)
    except Exception:
        return False
    # 去掉路径参数（如 ;jsessionid=ABC）与尾部斜杠
    path = re.sub(r";[^/]*$", "", raw_path.rstrip("/"))
    ext = os.path.splitext(path)[1]
    if ext in (".m3u8", ".m3u", ".mpd") or any(tok in path for tok in (".m3u8", ".m3u", ".mpd")):
        return True
    for key in ("format", "type", "ext", "extension", "output", "container", "fmt", "outputformat"):
        for val in query.get(key, []):
            low = str(val or "").lower()
            if any(tok in low for tok in ("m3u8", "m3u", "mpd", "mpegurl", "hls", "dash")):
                return True
    if ext in _DIRECT_MEDIA_EXTS:
        return False
    tokens = {tok for tok in re.split(r"[/_.\-]+", path) if tok}
    if tokens & {"hls", "dash", "vod", "manifest", "playlist", "master", "m3u8", "m3u", "mpd"}:
        return True
    return False

_PROBE_CACHE = {}
# Cookie 捕获票据与探测正文分开存放：正文缓存本身不含 Cookie；只有带相同请求指纹
# （URL + 全部请求头指纹 + 代理指纹）的 download 在 pop 时才能原子取走对应 Cookie。
_PROBE_COOKIE_TICKETS = {}
_PROBE_CACHE_LOCK = threading.Lock()
_PROBE_CACHE_TTL = 30.0
_PROBE_CACHE_MAX = 16


def _sensitive_headers_fingerprint(headers):
    """只输出不可逆摘要，缓存键绝不保存 Cookie/Authorization 原值。"""
    if not isinstance(headers, dict) or not headers:
        return "noheaders"
    items = []
    for k, v in headers.items():
        name = clean_header_value(k).lower()
        if not name or name in _SKIP_HEADERS:
            continue
        val = clean_header_value(v)
        if val:
            items.append(name + "=" + val)
    items.sort()
    return hashlib.sha256("\n".join(items).encode("utf-8", "replace")).hexdigest()[:32]


def _proxy_fingerprint(proxy):
    s = str(proxy or "").strip()
    if not s:
        return "noproxy"
    return hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()[:32]


def _probe_cache_key(url, headers=None, proxy=""):
    raw = "%s\0%s\0%s" % (str(url or "").strip(),
                              _sensitive_headers_fingerprint(headers),
                              _proxy_fingerprint(proxy))
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()


def _purge_probe_cache_locked(now):
    for k in [k for k, v in _PROBE_CACHE.items() if now - float(v.get("ts", 0)) > _PROBE_CACHE_TTL]:
        _PROBE_CACHE.pop(k, None)
        _PROBE_COOKIE_TICKETS.pop(k, None)
    for k in [k for k, v in _PROBE_COOKIE_TICKETS.items()
              if now - float((v or {}).get("ts", 0)) > _PROBE_CACHE_TTL]:
        _PROBE_COOKIE_TICKETS.pop(k, None)


def _probe_cache_put(url, kind, text, final_url, cookies=None, source="probe",
                     headers=None, proxy="", fetch_sig=None):
    base = str(url or "").strip()
    if not base or not kind or not text:
        return
    key = _probe_cache_key(base, headers=headers, proxy=proxy)
    now = time.time()
    rec = {"kind": str(kind), "text": str(text), "final_url": str(final_url or base),
           "source": source, "ts": now}
    if fetch_sig is not None:
        rec["fetch_sig"] = fetch_sig
    with _PROBE_CACHE_LOCK:
        _purge_probe_cache_locked(now)
        while len(_PROBE_CACHE) >= _PROBE_CACHE_MAX:
            oldest = min(_PROBE_CACHE.items(), key=lambda kv: kv[1].get("ts", 0))[0]
            _PROBE_CACHE.pop(oldest, None)
            _PROBE_COOKIE_TICKETS.pop(oldest, None)
        _PROBE_CACHE[key] = rec
        if cookies:
            _PROBE_COOKIE_TICKETS[key] = {"cookies": [dict(c) for c in cookies if isinstance(c, dict)], "ts": now}
        else:
            _PROBE_COOKIE_TICKETS.pop(key, None)


def _probe_cache_set_variant(url, variant, headers=None, proxy="", source=None):
    """把主清单探测得到的变体快照登记到对应主清单缓存记录（不覆盖主清单本身）。"""
    base = str(url or "").strip()
    if not base or not isinstance(variant, dict):
        return
    key = _probe_cache_key(base, headers=headers, proxy=proxy)
    with _PROBE_CACHE_LOCK:
        rec = _PROBE_CACHE.get(key)
        if rec is None:
            return
        if source and rec.get("source") != source:
            return
        rec = dict(rec)
        rec["variant"] = dict(variant)
        rec["ts"] = time.time()
        _PROBE_CACHE[key] = rec


def _probe_cache_get(url, pop=False, source=None, headers=None, proxy="", fetch_sig=None,
                     include_cookies=False):
    base = str(url or "").strip()
    if not base:
        return None
    key = _probe_cache_key(base, headers=headers, proxy=proxy)
    now = time.time()
    with _PROBE_CACHE_LOCK:
        _purge_probe_cache_locked(now)
        rec = _PROBE_CACHE.get(key)
        if rec is not None and source and rec.get("source") != source:
            rec = None
        if rec is not None and fetch_sig is not None and rec.get("fetch_sig") != fetch_sig:
            rec = None
        if rec is not None and pop:
            # dict.pop 原子取走正文与对应 Cookie 票据；并发请求只有一个能拿到。
            rec = _PROBE_CACHE.pop(key, None)
            ticket = _PROBE_COOKIE_TICKETS.pop(key, None) or {}
            if rec is not None:
                rec = dict(rec)
                rec["captured_cookies"] = list(ticket.get("cookies") or [])
        elif rec is not None and include_cookies:
            # 仅读取（不消费）主清单 Cookie，供变体预载/直播判断使用，不能破坏后续 download 票据。
            ticket = _PROBE_COOKIE_TICKETS.get(key) or {}
            rec = dict(rec)
            rec["captured_cookies"] = list(ticket.get("cookies") or [])
        return dict(rec) if rec is not None else None


def _cookies_from_jar(jar, origin_url=""):
    out = []
    try:
        for c in jar:
            item = {
                "name": str(c.name), "value": str(c.value), "domain": str(c.domain),
                "path": str(c.path or "/"), "secure": bool(c.secure),
                "expires": c.expires,
            }
            if origin_url:
                item["origin"] = str(origin_url)
            out.append(item)
    except Exception:
        return []
    return out


def _cookie_matches_target(cookie, target_url):
    """按 domain/path 判断 Cookie 是否适用于目标 URL（不跨源，仅用于同源预载）。"""
    try:
        host = (urllib.parse.urlsplit(str(target_url or "")).hostname or "").lower()
        path = urllib.parse.urlsplit(str(target_url or "")).path or "/"
        dom = str(cookie.get("domain") or "").strip().lower()
        if dom:
            if dom.startswith("."):
                if not (host == dom[1:] or host.endswith(dom)):
                    return False
            elif host != dom:
                return False
        cpath = str(cookie.get("path") or "/")
        if cpath and not path.startswith(cpath):
            return False
        if cookie.get("secure") and urllib.parse.urlsplit(str(target_url or "")).scheme.lower() != "https":
            return False
        return True
    except Exception:
        return False


def _cookies_for_target(cookies, cookie_origin, target_url):
    """M3：仅当目标与 Cookie 来源同源（scheme+host+port）时才附加预载 Cookie。"""
    if not cookies or not cookie_origin:
        return []
    try:
        if safe_headers.url_origin(cookie_origin) != safe_headers.url_origin(target_url):
            return []
    except Exception:
        return []
    out = []
    for c in cookies:
        if not isinstance(c, dict) or not c.get("name"):
            continue
        c_origin = c.get("origin") or cookie_origin
        try:
            if safe_headers.url_origin(c_origin) != safe_headers.url_origin(target_url):
                continue
        except Exception:
            continue
        if _cookie_matches_target(c, target_url):
            out.append(dict(c))
    return out


def _merge_cookie_headers(*headers):
    """合并多段 Cookie 头，同名 cookie 以后出现的（服务端新下发）为准。"""
    pairs = []
    index = {}
    for raw in headers:
        for part in str(raw or "").split(";"):
            item = part.strip()
            if not item or "=" not in item:
                continue
            name, val = item.split("=", 1)
            name = name.strip()
            if not name:
                continue
            if name in index:
                pairs[index[name]] = (name, val.strip())
            else:
                index[name] = len(pairs)
                pairs.append((name, val.strip()))
    return "; ".join("%s=%s" % (k, v) for k, v in pairs)


def _merge_cookie_lists(*lists):
    merged = {}
    order = []
    for lst in lists:
        for c in (lst or []):
            if not isinstance(c, dict) or not c.get("name"):
                continue
            key = (str(c.get("name")), str(c.get("domain") or ""), str(c.get("path") or "/"), bool(c.get("secure")))
            if key not in merged:
                order.append(key)
            merged[key] = dict(c)
    return [merged[k] for k in order]


def _decode_manifest_bytes(raw):
    b = bytes(raw or b"")
    if b.startswith(b"\xff\xfe"):
        try:
            return b[2:].decode("utf-16-le")
        except Exception:
            pass
    if b.startswith(b"\xfe\xff"):
        try:
            return b[2:].decode("utf-16-be")
        except Exception:
            pass
    if b.startswith(b"\xef\xbb\xbf"):
        b = b[3:]
    try:
        return b.decode("utf-8")
    except Exception:
        pass
    return b.decode("utf-16", "replace") if (b[:2] in (b"\xff\xfe", b"\xfe\xff")) else b.decode("utf-8", "replace")


def probe_media_kind(url, headers=None, proxy="", timeout=6.0):
    """对无扩展名签名地址做一次轻量嗅探，返回 ``"hls"`` / ``"dash"`` / ``""``。

    增强版4：不再发送 Range 探测；探测到清单时一次性读完整份清单并缓存
    （含最终 URL 与响应 Cookie），后续 NMRE 下载直接复用该响应，避免一次性 token 二次请求。
    """
    kind = media_kind(url)
    if kind:
        return kind
    import http.cookiejar
    s = str(url or "").strip()
    if not s.lower().startswith(("http://", "https://")):
        return ""
    if url and not _url_looks_manifest_path(s):
        return ""
    hdr = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
    if isinstance(headers, dict):
        for k, v in headers.items():
            name = clean_header_value(k)
            low = name.lower()
            if not name or low in _SKIP_HEADERS or low == "accept-encoding":
                continue
            val = clean_header_value(v)
            if val:
                hdr[name] = val
    hdr["Accept-Encoding"] = "identity"
    jar = http.cookiejar.CookieJar()
    if str(proxy or "").strip():
        # M4：不支持的代理协议显式抛 ValueError，不能被 except 吞掉后退回直连。
        proxy_transport.validated_proxy_url(proxy)
    try:
        ssrf_guard.assert_url_allowed(s)
        opener = _build_safe_opener(proxy, cookie_jar=jar)
        req = urllib.request.Request(s, headers=hdr)
        with opener.open(req, timeout=float(timeout or 6.0)) as resp:
            ctype = ""
            try:
                ctype = str(resp.headers.get("Content-Type") or "")
            except Exception:
                pass
            try:
                final_url = resp.geturl() or s
            except Exception:
                final_url = s
            kind = media_kind(s, ctype) or media_kind(final_url, ctype)
            try:
                first = resp.read(8192)
            except Exception:
                first = b""
            if not kind:
                low = _decode_manifest_bytes(first)[:8192].lstrip("\ufeff \t\r\n").lower()
                if low.startswith("#extm3u"):
                    kind = "hls"
                elif "<mpd" in low[:4096] or (low.startswith("<?xml") and "<mpd" in low[:4096]):
                    kind = "dash"
            if not kind:
                return ""
            chunks = [first]
            total = len(first)
            attempts = 0
            while total < 8 * 1024 * 1024 and attempts < 128:
                try:
                    chunk = resp.read(min(65536, 8 * 1024 * 1024 - total))
                except Exception:
                    chunk = b""
                attempts += 1
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            text = _decode_manifest_bytes(b"".join(chunks))
            _probe_cache_put(s, kind, text, final_url,
                             _cookies_from_jar(jar, origin_url=final_url), source="probe",
                             headers=headers, proxy=proxy)
            return kind
    except Exception:
        return ""
    return ""

def detect_media_kind(url, headers=None, proxy="", timeout=6.0, content_type=""):
    """扩展名/Content-Type 优先；无法判断时再对地址做一次轻量内容嗅探。"""
    kind = media_kind(url, content_type)
    if kind:
        return kind
    return probe_media_kind(url, headers=headers, proxy=proxy, timeout=timeout)


def format_hms(seconds):
    """秒 → HH:MM:SS（N_m3u8DL-RE --live-record-limit 格式）。"""
    try:
        total = max(0, int(round(float(seconds or 0))))
    except Exception:
        total = 0
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return "%02d:%02d:%02d" % (h, m, s)


def clean_header_value(v):
    """去掉 CR/LF 等控制字符，防止通过请求头注入额外行。"""
    s = str(v if v is not None else "")
    s = s.replace("\r", "").replace("\n", "").replace("\x00", "")
    return s.strip()


def build_command(nmre_path, url, save_dir, save_name="", headers=None, proxy="",
                  ffmpeg_path="", live=False, max_sec=0, tmp_dir="", thread_count=0,
                  timeout=30, retry_count=0, extra_args=None,
                  pre_args=None):
    """构造 N_m3u8DL-RE 命令参数列表（纯函数，便于测试）。

    ``pre_args`` 仅用于测试替身（如 ``["-c", code]`` 传给 Python 解释器），正常调用不传。
    """
    args = [str(nmre_path)] + list(pre_args or [])
    args += [str(url)]
    # 注意：v0.6.0-beta release (20260628) 不支持 --no-config / --live-idle-timeout（那是
    # 仓库更新版 README 的未发布参数，传了会直接参数错误），这里只发 release 支持的参数；
    # 直播空闲看门狗改由 run_command 内部监控下载目录体积实现。
    args += ["--no-log", "--no-ansi-color", "--ui-language", "en-US",
             "--auto-select", "--use-system-proxy", "false"]
    if save_dir:
        args += ["--save-dir", str(save_dir)]
    if save_name:
        args += ["--save-name", str(save_name)]
    if tmp_dir:
        args += ["--tmp-dir", str(tmp_dir)]
    if ffmpeg_path:
        args += ["--ffmpeg-binary-path", str(ffmpeg_path)]
    # 点播：完成后尝试用 ffmpeg 混流成 mp4；直播：实时合并（--live-real-time-merge），
    # 结束后同样按 mp4 混流（ffmpeg 可用时）
    args += ["-M", "format=mp4"]
    try:
        _to = int(float(timeout or 0))
    except Exception:
        _to = 0
    if _to > 0:
        args += ["--http-request-timeout", str(_to)]
    try:
        _rc = int(retry_count or 0)
    except Exception:
        _rc = 0
    if _rc > 0:
        args += ["--download-retry-count", str(_rc)]
    try:
        _tc = int(thread_count or 0)
    except Exception:
        _tc = 0
    if _tc > 0:
        args += ["--thread-count", str(_tc)]
    if live:
        args += ["--live-real-time-merge", "--live-keep-segments", "false"]
        try:
            _ms = float(max_sec or 0)
        except Exception:
            _ms = 0.0
        if _ms > 0:
            args += ["--live-record-limit", format_hms(_ms)]
    # 请求头：逐条 -H "Name: value"（过滤 hop-by-hop 头，清洗 CR/LF）
    hdr = headers or {}
    if isinstance(hdr, dict):
        for k, v in hdr.items():
            name = clean_header_value(k)
            if not name or name.lower() in _SKIP_HEADERS:
                continue
            val = clean_header_value(v)
            if not val:
                continue
            args += ["-H", "%s: %s" % (name, val)]
    # 代理：总是禁用系统代理；有显式上游代理才用 --custom-proxy。
    # M4/A1/D2：SOCKS5 或带账号密码的代理经共享本地 HTTP 桥转成 127.0.0.1 地址，
    # 既不静默直连，也不让凭据出现在子进程 argv；不支持的协议显式抛 ValueError。
    pxy = str(proxy or "").strip()
    if pxy:
        eff_proxy = proxy_transport.subprocess_proxy_url(pxy)
        if eff_proxy:
            args += ["--custom-proxy", eff_proxy]
    args += list(extra_args or [])
    return args


def _dir_size(paths):
    total = 0
    for root in paths or ():
        if not root:
            continue
        try:
            if os.path.isfile(root):
                total += os.path.getsize(root)
                continue
            for dirpath, _dirs, files in os.walk(root):
                for fn in files:
                    try:
                        total += os.path.getsize(os.path.join(dirpath, fn))
                    except Exception:
                        pass
        except Exception:
            pass
    return total


def kill_process(proc):
    """结束 N_m3u8DL-RE 及其可能拉起的 ffmpeg 子进程。"""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:
        pass
    try:
        import psutil
        p = psutil.Process(int(proc.pid))
        kids = p.children(recursive=True)
        for c in kids:
            try:
                c.kill()
            except Exception:
                pass
        try:
            p.kill()
        except Exception:
            pass
        # 只回收孙进程，绝不 wait 主进程：Popen 自己要 waitpid 它，
        # 若此处先回收，Popen.poll()/wait() 会因 ECHILD 误报退出码 0。
        if kids:
            try:
                psutil.wait_procs(kids, timeout=3)
            except Exception:
                pass
        return
    except Exception:
        pass
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _clean_env():
    env = os.environ.copy()
    # F-09：N_m3u8DL-RE 子进程只用 --custom-proxy 参数，不继承含凭据的上游环境变量。
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy",
              "all_proxy", "NO_PROXY", "no_proxy", "DY_UPSTREAM_PROXY", "DY_PROXY_MODE"):
        env.pop(k, None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _strip_ansi(s):
    return _ANSI_RE.sub("", str(s or ""))


def _quick_file_sig(path):
    """增强版4：哈希首/1/4/中/3/4/尾五段各 64KB，识别同名文件被覆盖（含中段变化）。

    只改 mtime 不改内容时指纹不变；同尺寸同 mtime 的中段覆盖也会因采样哈希变化被发现。
    """
    try:
        import hashlib
        size = os.path.getsize(path)
        h = hashlib.sha256()
        offs = []
        for off in (0, size // 4, size // 2, (size * 3) // 4, max(0, size - 65536)):
            off = max(0, min(int(off), max(0, size - 1))) if size > 0 else 0
            if off not in offs:
                offs.append(off)
        with open(path, "rb") as f:
            for off in offs:
                f.seek(off)
                h.update(f.read(65536))
        return h.hexdigest()
    except Exception:
        return ""


def _snapshot_output_files(save_dir, save_name=""):
    """记录调用前已存在的候选媒体文件（大小/mtime/首尾指纹），防止把同名旧文件误当成本次成果。"""
    snap = {}
    prefix = str(save_name or "")
    try:
        names = os.listdir(save_dir)
    except Exception:
        return snap
    for fn in names:
        low = fn.lower()
        if not low.endswith(MEDIA_EXTS):
            continue
        if prefix and not fn.startswith(prefix):
            continue
        p = os.path.join(save_dir, fn)
        try:
            if os.path.isfile(p):
                st = os.stat(p)
                snap[os.path.abspath(p)] = {
                    "size": int(st.st_size),
                    "mtime_ns": int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
                    "sig": _quick_file_sig(p),
                }
        except Exception:
            continue
    return snap


def find_output_file(save_dir, save_name="", min_bytes=1, before_snapshot=None):
    """在 save_dir 里找 N_m3u8DL-RE 成品媒体文件（优先精确 save_name.mp4 → 最大媒体文件）。

    ``before_snapshot`` 传入调用前 ``_snapshot_output_files`` 结果时，只接受本次运行
    新出现、体积变化或五段内容指纹变化（仅 mtime 变化不算）的文件；预置的同名旧文件完全未动时
    即使体积足够也不会被误判为成功，同名覆盖成更小的合法新文件则能被识别（E8）。
    """
    try:
        names = os.listdir(save_dir)
    except Exception:
        return ""
    cands = []
    prefix = str(save_name or "")
    for fn in names:
        low = fn.lower()
        if not low.endswith(MEDIA_EXTS):
            continue
        if prefix and not fn.startswith(prefix):
            continue
        p = os.path.join(save_dir, fn)
        try:
            if not os.path.isfile(p):
                continue
            st = os.stat(p)
            sz = int(st.st_size)
        except Exception:
            continue
        if before_snapshot is not None:
            old = before_snapshot.get(os.path.abspath(p))
            if old is not None:
                if isinstance(old, dict):
                    old_sz = int(old.get("size", -1))
                    old_sig = old.get("sig") or ""
                    # 仅 mtime 变化不算新产物；以大小或首/中/尾内容指纹变化为准
                    changed = (sz != old_sz)
                    if not changed and old_sig and _quick_file_sig(p) != old_sig:
                        changed = True
                    if not changed:
                        continue
                else:
                    if sz <= int(old):
                        continue
        if sz < max(1, int(min_bytes or 1)):
            continue
        rank = 0
        if prefix and fn == prefix + ".mp4":
            rank = 3
        elif prefix and fn.startswith(prefix):
            rank = 2 if low.endswith(".mp4") else 1
        cands.append((rank, sz, p))
    if not cands:
        return ""
    cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return cands[0][2]


def run_command(cmd, cwd=None, cancel_check=None, timeout=None, on_line=None,
                popen=None, large_confirm=None, confirm_threshold=0,
                work_dirs=None, env=None, kill_fn=None, poll_interval=0.15,
                idle_timeout=None):
    """执行命令并轮询取消 / 超时 / 大文件确认，返回结果 dict。

    返回键：``ok`` (returncode==0 且未取消/未拒绝/未超时)、``returncode``、``canceled``、
    ``declined``、``timed_out``、``idle_stopped``、``err``、``tail``。
    ``idle_timeout`` > 0 时监控 ``work_dirs`` 体积，长时间无增长视为卡死并结束进程。
    """
    _env = _clean_env() if env is None else env
    _no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    _popen = popen or subprocess.Popen
    _kill = kill_fn or kill_process
    try:
        proc = _popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                      stdin=subprocess.DEVNULL, cwd=cwd, env=_env,
                      text=True, encoding="utf-8", errors="replace", bufsize=1,
                      creationflags=_no_win)
    except Exception as e:
        return {"ok": False, "returncode": -1, "canceled": False, "declined": False,
                "timed_out": False, "idle_stopped": False,
                "err": "无法启动 N_m3u8DL-RE：%s" % (e,), "tail": ""}
    tail = []
    lock = threading.Lock()

    def _reader():
        try:
            out = proc.stdout
            if out is None:
                return
            for raw in out:
                line = _strip_ansi(raw.rstrip("\r\n"))
                if not line:
                    continue
                with lock:
                    tail.append(line)
                    if len(tail) > 80:
                        del tail[:-80]
                if on_line is not None:
                    try:
                        on_line(line)
                    except Exception:
                        pass
        except Exception:
            pass

    rt = threading.Thread(target=_reader, daemon=True)
    rt.start()
    started = time.monotonic()
    canceled = False
    declined = False
    timed_out = False
    idle_stopped = False
    decline_err = ""
    confirmed = False
    _thr = int(confirm_threshold or 0)
    try:
        _idle_limit = float(idle_timeout or 0)
    except Exception:
        _idle_limit = 0.0
    _last_growth = time.monotonic()
    _last_size = -1
    _last_size_check = 0.0
    # 大文件确认与空闲监测共用同一份目录体积结果；统一节流，避免每 0.15s 全目录 os.walk。
    _last_confirm_check = 0.0
    _size_scan_interval = 0.5
    while proc.poll() is None:
        if cancel_check is not None:
            try:
                if cancel_check():
                    canceled = True
                    _kill(proc)
                    break
            except Exception:
                pass
        if timeout is not None:
            try:
                if (time.monotonic() - started) >= float(timeout):
                    timed_out = True
                    _kill(proc)
                    break
            except Exception:
                pass
        _now_m = time.monotonic()
        _need_confirm = (_thr > 0 and not confirmed and large_confirm is not None
                         and (_now_m - _last_confirm_check) >= _size_scan_interval)
        _need_idle = (_idle_limit > 0 and bool(work_dirs)
                      and (_now_m - _last_size_check) >= _size_scan_interval)
        if _need_confirm or _need_idle:
            _cur_sz = _dir_size(work_dirs)
            if _need_confirm:
                _last_confirm_check = _now_m
                if _cur_sz >= _thr:
                    try:
                        _allow, _why = large_confirm(proc, _cur_sz)
                    except Exception:
                        _allow, _why = True, ""
                    if _allow:
                        confirmed = True
                    else:
                        declined = True
                        decline_err = str(_why or "用户取消下载")
                        _kill(proc)
                        break
            if _need_idle:
                _last_size_check = _now_m
                if _cur_sz > _last_size:
                    _last_size = _cur_sz
                    _last_growth = _now_m
                elif (_now_m - _last_growth) >= _idle_limit:
                    idle_stopped = True
                    _kill(proc)
                    break
        time.sleep(poll_interval)
    try:
        _rc = proc.wait(timeout=8)
    except Exception:
        try:
            _kill(proc)
        except Exception:
            pass
        try:
            _rc = proc.wait(timeout=5)
        except Exception:
            _rc = -1
    try:
        rt.join(timeout=3)
    except Exception:
        pass
    with lock:
        tail_text = "\n".join(tail)
    # 外部（任务中心/取消按钮）用 psutil 结束并回收子进程时，Popen.poll() 可能因 ECHILD 返回 0；
    # 以取消信号为准，绝不把已取消的任务误判为成功。
    if not (canceled or declined or timed_out or idle_stopped) and cancel_check is not None:
        try:
            if cancel_check():
                canceled = True
        except Exception:
            pass
    if canceled:
        return {"ok": False, "returncode": _rc, "canceled": True, "declined": False,
                "timed_out": False, "idle_stopped": False, "err": "已取消下载", "tail": tail_text}
    if declined:
        return {"ok": False, "returncode": _rc, "canceled": False, "declined": True,
                "timed_out": False, "idle_stopped": False, "err": decline_err, "tail": tail_text}
    if timed_out:
        return {"ok": False, "returncode": _rc, "canceled": False, "declined": False,
                "timed_out": True, "idle_stopped": False, "err": "N_m3u8DL-RE 执行超时", "tail": tail_text}
    if idle_stopped:
        return {"ok": False, "returncode": _rc, "canceled": False, "declined": False,
                "timed_out": False, "idle_stopped": True,
                "err": "N_m3u8DL-RE 长时间没有新数据（空闲超时）", "tail": tail_text}
    if _rc == 0:
        return {"ok": True, "returncode": 0, "canceled": False, "declined": False,
                "timed_out": False, "idle_stopped": False, "err": "", "tail": tail_text}
    lines = [ln.strip() for ln in tail_text.splitlines() if ln.strip()]
    msg = " | ".join(lines[-4:]) if lines else ("N_m3u8DL-RE 退出码 %s" % _rc)
    return {"ok": False, "returncode": _rc, "canceled": False, "declined": False,
            "timed_out": False, "idle_stopped": idle_stopped, "err": msg[:400],
            "tail": tail_text}


def _mp4_top_level_types(path):
    """读取 ISO BMFF 顶层盒类型；只收录边界完整（不越过文件尾）的盒，截断即停止。"""
    types = []
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            off = 0
            for _i in range(128):
                if off + 8 > size:
                    break
                f.seek(off)
                hdr = f.read(16)
                if len(hdr) < 8:
                    break
                bsize = int.from_bytes(hdr[:4], "big")
                btype = hdr[4:8].decode("latin1", "replace")
                hsize = 8
                if bsize == 1:
                    if len(hdr) < 16:
                        break
                    bsize = int.from_bytes(hdr[8:16], "big")
                    hsize = 16
                elif bsize == 0:
                    bsize = size - off
                if bsize < hsize or bsize > size - off:
                    break
                if btype.strip("\x00") == "":
                    break
                types.append(btype)
                off += bsize
    except Exception:
        return []
    return types


def _find_probe_binary(ffmpeg_path):
    """兼容旧调用名：委托共享媒体校验模块。"""
    if _mv is not None:
        return _mv.find_probe_binary(ffmpeg_path)
    fp = str(ffmpeg_path or "").strip()
    if not fp or not os.path.isfile(fp):
        return "", ""
    d = os.path.dirname(fp)
    base = os.path.basename(fp)
    cands = []
    if "ffmpeg" in base.lower():
        cands.append(os.path.join(d, base.replace("ffmpeg", "ffprobe").replace("FFmpeg", "ffprobe")))
    cands.extend((os.path.join(d, "ffprobe.exe"), os.path.join(d, "ffprobe")))
    for c in cands:
        try:
            if os.path.isfile(c):
                return fp, c
        except Exception:
            continue
    return fp, ""


def _media_probe_usable(path, ffmpeg_path):
    """E8 增强版4：真实探流 + 解码校验（拒绝退出码 0 但 stderr 报错的损坏 mdat）。

    未提供可用 ffmpeg/ffprobe 时返回 True，由调用方/结构校验兜底。
    """
    if _mv is None:
        return True
    res = _mv.probe_media_with_ffmpeg(path, ffmpeg_path)
    return True if res is None else bool(res)


def _ffprobe_usable(path, ffmpeg_path):
    """兼容旧调用名：委托给 _media_probe_usable。"""
    return _media_probe_usable(path, ffmpeg_path)


def _ts_structure_usable(path):
    """增强版4：MPEG-TS 全包同步 + PAT/PMT + PES + 非零载荷校验。"""
    if _mv is None:
        return False
    return bool(_mv.validate_ts_file(path))


def _flv_structure_usable(path):
    """增强版4：FLV 头 + tag 边界与真实音视频载荷校验。"""
    if _mv is None:
        return False
    return bool(_mv.validate_flv_file(path))


def recorded_output_usable(path, ffmpeg_path=""):
    """判断直播空闲收尾/同名覆盖时已落盘的文件是不是可用录制成品。

    增强版4：严格容器结构（真实 moov 轨道表、mdat 非全零、TS PAT/PMT/PES 连续）
    + 有 ffmpeg/ffprobe 时真实探流与解码采样（同时检查 stderr，拒绝损坏 mdat）。
    """
    try:
        size = os.path.getsize(path)
    except Exception:
        return False
    if size < 64:
        return False
    if _mv is None:
        return False
    if not _mv.validate_structural(path):
        return False
    ffmpeg, probe = _mv.find_probe_binary(ffmpeg_path)
    if ffmpeg or probe:
        res = _mv.probe_media_with_ffmpeg(path, ffmpeg_path)
        return bool(res is True)
    return True

def _has_sensitive_headers(headers):
    """请求头里是否存在跨源必须剥离的认证/自定义头（Cookie/Authorization/X-* 等）。"""
    if not isinstance(headers, dict) or not headers:
        return False
    for k, v in headers.items():
        name = clean_header_value(k)
        if not name or not clean_header_value(v):
            continue
        low = name.lower()
        if low in _SKIP_HEADERS or low == "accept-encoding":
            continue
        if not safe_headers.is_safe_cross_origin_header(low):
            return True
    return False


def download(url, save_dir, save_name="", headers=None, proxy="", ffmpeg_path="",
             live=False, max_sec=0, tmp_dir="", thread_count=0, timeout=30,
             retry_count=0, idle_timeout=0, nmre_path="", popen=None,
             cancel_check=None, timeout_limit=None, on_line=None,
             large_confirm=None, confirm_threshold=0, extra_args=None,
             pre_args=None, runtime_dir=None, engine_dir=None,
             manifest_text="", manifest_base_url="", manifest_kind="",
             captured_cookies=None):
    """下载一条 HLS/DASH（点播或直播）到 save_dir，返回 ``(ok, filepath, err)``。

    - ``save_dir`` / ``tmp_dir`` 由调用方准备并负责事后清理；成品文件名以 ``save_name`` 为前缀，
      实际路径通过 ``find_output_file`` 检测返回；
    - ``large_confirm(proc, current_bytes) -> (allow, message)`` 在下载体积达到
      ``confirm_threshold`` 时被调用（调用方应使用现有暂停/弹窗/恢复逻辑）；
    - ``cancel_check() -> bool`` 返回 True 时结束进程并返回 ``"已取消下载"``。
    """
    exe = str(nmre_path or "").strip() or find_nmre(runtime_dir=runtime_dir, engine_dir=engine_dir)
    if not exe:
        return False, "", "未找到 N_m3u8DL-RE 引擎"
    if not str(url or "").strip():
        return False, "", "缺少流媒体地址"
    try:
        os.makedirs(save_dir, exist_ok=True)
        use_tmp = tmp_dir or os.path.join(save_dir, "_tmp")
        os.makedirs(use_tmp, exist_ok=True)
    except Exception as e:
        return False, "", "无法创建临时目录：%s" % (e,)
    before_outputs = _snapshot_output_files(save_dir, save_name=save_name)
    # E4：复用同一份已捕获清单/Cookie，避免一次性签名清单被探测+下载请求两次。
    # M3/F-05：直播同样先采用探测到的最终 URL/变体快照/Cookie；虚拟清单首次交付后，
    # 网关会为直播刷新回源最终变体地址，不再回头请求原始一次性签名 URL。
    _cached = _probe_cache_get(url, pop=True, headers=headers, proxy=proxy)
    _variant = None
    if _cached:
        if not manifest_text:
            manifest_text = _cached.get("text") or ""
            manifest_base_url = _cached.get("final_url") or str(url)
            manifest_kind = _cached.get("kind") or manifest_kind
        if isinstance(_cached.get("variant"), dict):
            _variant = dict(_cached.get("variant") or {})
        captured_cookies = _merge_cookie_lists(captured_cookies,
                                               _cached.get("captured_cookies") or [])
        if _variant:
            captured_cookies = _merge_cookie_lists(captured_cookies,
                                                   _variant.get("cookies") or [])
    # E1：请求头含认证/自定义头、或捕获了上游 Cookie、或需复用一次性清单时，
    # 由本地安全网关承接真实请求；NMRE 只拿本地地址和白名单安全头。
    gateway = None
    effective_url = str(url)
    effective_headers = headers
    effective_proxy = proxy
    _need_gateway = bool(_has_sensitive_headers(headers) or captured_cookies or manifest_text)
    if _need_gateway:
        try:
            from safe_stream_gateway import SafeStreamGateway
            _entry_url = ""
            if _cached and not manifest_text:
                _entry_url = manifest_base_url or str(url)
            gateway = SafeStreamGateway(url, headers=headers, proxy=proxy,
                                        timeout=max(10.0, float(timeout or 30)),
                                        cookies=captured_cookies or None,
                                        cookie_origin=manifest_base_url or str(url),
                                        entry_url=_entry_url)
            effective_url = gateway.start()
            effective_headers = safe_headers.filter_cross_origin_headers(headers)
            effective_proxy = ""
            if manifest_text:
                # 先登记变体快照映射：主清单经 local_url() 改写变体地址时会命中 /m/<mid>。
                if _variant and _variant.get("text"):
                    _vfinal = str(_variant.get("final_url") or _variant.get("request_url") or "")
                    _vreq = str(_variant.get("request_url") or _vfinal)
                    if _vfinal:
                        gateway.register_manifest(
                            _variant.get("text") or "",
                            _variant.get("final_url") or _vfinal,
                            kind=_variant.get("kind") or "hls",
                            target_url=_vreq or _vfinal,
                            alias_urls=[_vfinal],
                            refreshable=bool(live),
                            refresh_url=_vfinal)
                effective_url = gateway.register_manifest(
                    manifest_text, manifest_base_url or str(url), kind=manifest_kind,
                    target_url=manifest_base_url or str(url), refreshable=bool(live),
                    refresh_url=manifest_base_url or str(url))
        except Exception as e:
            try:
                if gateway is not None:
                    gateway.stop()
            except Exception:
                pass
            return False, "", "安全转发网关启动失败：%s" % (e,)
    try:
        try:
            cmd = build_command(
                exe, effective_url, save_dir, save_name=save_name, headers=effective_headers,
                proxy=effective_proxy, ffmpeg_path=ffmpeg_path, live=live, max_sec=max_sec,
                tmp_dir=use_tmp, thread_count=thread_count, timeout=timeout,
                retry_count=retry_count, extra_args=extra_args, pre_args=pre_args)
        except ValueError as _pe:
            return False, "", "代理配置无效：%s" % (_pe,)
        res = run_command(cmd, cancel_check=cancel_check, timeout=timeout_limit,
                          on_line=on_line, popen=popen, large_confirm=large_confirm,
                          confirm_threshold=confirm_threshold,
                          work_dirs=[save_dir, use_tmp], idle_timeout=idle_timeout)
    finally:
        if gateway is not None:
            try:
                gateway.stop()
            except Exception:
                pass
    if res.get("idle_stopped"):
        # 直播空闲超时是“主播下播/断流”的正常收尾条件：只要已经录到可用的容器成品，
        # 就必须保留已录内容并返回成功，调用方随后会把它移动到保存目录（L1）。
        # 点播空闲超时、或直播只留下 16 字节残片/无 moov 的截断文件，仍按失败处理。
        if live:
            _fp_idle = find_output_file(save_dir, save_name=save_name, min_bytes=1,
                                        before_snapshot=before_outputs)
            if _fp_idle and recorded_output_usable(_fp_idle, ffmpeg_path=ffmpeg_path):
                return True, _fp_idle, ""
        return False, "", "N_m3u8DL-RE 长时间没有新数据（空闲超时）"
    if not res.get("ok"):
        return False, "", str(res.get("err") or "N_m3u8DL-RE 下载失败")
    fp = find_output_file(save_dir, save_name=save_name, before_snapshot=before_outputs)
    if not fp:
        return False, "", "N_m3u8DL-RE 已退出但未找到输出文件"
    # E8：同名旧文件被本次覆盖时，用容器结构/探流确认新内容确实可播放（允许新文件更小）
    if before_outputs and os.path.abspath(fp) in before_outputs:
        if not recorded_output_usable(fp, ffmpeg_path=ffmpeg_path):
            return False, "", "N_m3u8DL-RE 覆盖后的输出文件校验未通过"
    return True, fp, ""


def fetch_manifest_with_meta(url, headers=None, proxy="", timeout=10.0, max_bytes=512 * 1024,
                             cookies=None, cookie_origin=""):
    """拉取清单正文并返回 ``(text, final_url, cookies)``。

    M1：显式 .m3u8/.mpd 经 302 跳转后必须保留最终 URL（相对分片/变体解析基准）与
    Set-Cookie（交给后续下载）；UTF-16 BOM 清单同样正确解码。
    M3：cookies/cookie_origin 允许主清单阶段捕获的同源 Cookie 带到变体请求。
    """
    import http.cookiejar
    s = str(url or "").strip()
    if not s.lower().startswith(("http://", "https://")):
        return "", s, []
    if str(proxy or "").strip():
        proxy_transport.validated_proxy_url(proxy)
    hdr = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
    if isinstance(headers, dict):
        for k, v in headers.items():
            name = clean_header_value(k)
            low = name.lower()
            if not name or low in _SKIP_HEADERS or low == "accept-encoding":
                continue
            val = clean_header_value(v)
            if val:
                hdr[name] = val
    matched = _cookies_for_target(cookies or [], cookie_origin, s)
    if matched:
        sent_cookie = "; ".join("%s=%s" % (c.get("name"), c.get("value", "")) for c in matched)
        ck_key = next((k for k in hdr if safe_headers.header_name(k) == "cookie"), None)
        existing = hdr.get(ck_key, "") if ck_key else ""
        merged = _merge_cookie_headers(existing, sent_cookie)
        if ck_key:
            hdr[ck_key] = merged
        else:
            hdr["Cookie"] = merged
    hdr["Accept-Encoding"] = "identity"
    jar = http.cookiejar.CookieJar()
    try:
        ssrf_guard.assert_url_allowed(s)
        opener = _build_safe_opener(proxy, cookie_jar=jar)
        req = urllib.request.Request(s, headers=hdr)
        with opener.open(req, timeout=float(timeout or 10.0)) as resp:
            try:
                final_url = resp.geturl() or s
            except Exception:
                final_url = s
            data = resp.read(int(max_bytes))
        new_cookies = _cookies_from_jar(jar, origin_url=final_url)
        return (_decode_manifest_bytes(data), final_url,
                _merge_cookie_lists(matched, new_cookies))
    except Exception:
        return "", s, []


def fetch_manifest_text(url, headers=None, proxy="", timeout=10.0, max_bytes=512 * 1024):
    """轻量拉取 HLS/DASH 清单文本（用于判断直播/点播）；失败返回空串。"""
    text, _final, _cookies = fetch_manifest_with_meta(
        url, headers=headers, proxy=proxy, timeout=timeout, max_bytes=max_bytes)
    return text


_ORIGINAL_FETCH_MANIFEST_TEXT = fetch_manifest_text


def manifest_live_from_text(text, kind, url, headers=None, proxy="", timeout=8.0,
                            allow_variant_fetch=True, cookies=None, cookie_origin="",
                            cache_url="", cache_headers=None, cache_proxy="",
                            cache_source=None):
    """按清单正文判断直播/点播：True 直播，False 点播，None 无法判定。

    M3：主清单携带的同源 Cookie 会传给变体请求；变体正文/最终 URL/Cookie 同步写入
    主清单探测缓存，下载阶段可直接建立虚拟变体清单映射，避免二次请求一次性变体地址。
    """
    low = str(text or "").lower()
    kind = str(kind or "").lower()
    if kind == "hls":
        if "#extm3u" not in low[:4096]:
            return None
        if "#ext-x-stream-inf" in low:
            if not allow_variant_fetch:
                return None
            nxt = ""
            lines = str(text or "").splitlines()
            for i, ln in enumerate(lines):
                if ln.strip().lower().startswith("#ext-x-stream-inf"):
                    for j in range(i + 1, min(i + 8, len(lines))):
                        cand = lines[j].strip()
                        if cand and not cand.startswith("#"):
                            nxt = urllib.parse.urljoin(url, cand)
                            break
                    if nxt:
                        break
            if not nxt:
                return None
            _vhdrs = _headers_for_target(url, nxt, headers)
            vfinal = nxt
            vcookies = []
            if fetch_manifest_text is not _ORIGINAL_FETCH_MANIFEST_TEXT:
                # 保持旧测试 monkeypatch fetch_manifest_text(...) -> str 的兼容
                vtext = fetch_manifest_text(nxt, headers=_vhdrs, proxy=proxy, timeout=timeout)
            else:
                vtext, vfinal, vcookies = fetch_manifest_with_meta(
                    nxt, headers=_vhdrs, proxy=proxy, timeout=timeout,
                    cookies=cookies or [], cookie_origin=cookie_origin or url)
            if not vtext:
                return None
            if cache_url:
                try:
                    _probe_cache_set_variant(
                        cache_url,
                        {"text": vtext, "final_url": vfinal or nxt, "request_url": nxt,
                         "kind": "hls", "cookies": list(vcookies or []),
                         "origin": cookie_origin or url},
                        headers=cache_headers if cache_headers is not None else headers,
                        proxy=cache_proxy, source=cache_source)
                except Exception:
                    pass
            low = vtext.lower()
        return "#ext-x-endlist" not in low
    # DASH
    m = re.search(r"<mpd\b[^>]*>", str(text or ""), re.I)
    if not m:
        return None
    tag = m.group(0).lower()
    if re.search(r"""type\s*=\s*["']dynamic["']""", tag):
        return True
    if re.search(r"""type\s*=\s*["']static["']""", tag):
        return False
    return "type=" not in tag and "mediapresentationduration" not in tag and "availabilitystarttime" in tag


def manifest_is_live(url, headers=None, proxy="", timeout=8.0):
    """经清单内容判断是否直播流：返回 True/False，无法判断返回 None。

    优先使用 probe_media_kind 已捕获的清单（零额外请求）；显式 .m3u8/.mpd 地址
    拉取一次并缓存正文、最终 URL 与 Set-Cookie，随后 NMRE download() 复用同一份正文。
    """
    if str(proxy or "").strip():
        proxy_transport.validated_proxy_url(proxy)
    kind = media_kind(url)
    cached = _probe_cache_get(url, source="probe", headers=headers, proxy=proxy,
                              include_cookies=True)
    fetch_sig = id(fetch_manifest_text)
    cookies = list((cached or {}).get("captured_cookies") or [])
    if not kind:
        if cached:
            kind = cached.get("kind") or ""
        else:
            kind = probe_media_kind(url, headers=headers, proxy=proxy,
                                    timeout=min(6.0, float(timeout or 6.0)))
            cached = _probe_cache_get(url, source="probe", headers=headers, proxy=proxy,
                                      include_cookies=True)
            cookies = list((cached or {}).get("captured_cookies") or [])
    if not kind:
        return None
    text = (cached or {}).get("text") or ""
    final_url = (cached or {}).get("final_url") or str(url)
    if not text:
        # 同一 fetch 实现下复用显式清单的 live 缓存（零二次请求）；测试替换
        # fetch_manifest_text 后 fetch_sig 变化，旧缓存自动失效并重新拉取。
        live_cached = _probe_cache_get(url, source="live", headers=headers, proxy=proxy,
                                       fetch_sig=fetch_sig, include_cookies=True)
        if live_cached and live_cached.get("text"):
            text = live_cached.get("text") or ""
            final_url = live_cached.get("final_url") or str(url)
            cookies = list(live_cached.get("captured_cookies") or [])
        else:
            if fetch_manifest_text is not _ORIGINAL_FETCH_MANIFEST_TEXT:
                # 保持旧测试 monkeypatch fetch_manifest_text(...) -> str 的兼容
                text = fetch_manifest_text(url, headers=headers, proxy=proxy, timeout=timeout)
                final_url = str(url)
                cookies = []
            else:
                text, final_url, cookies = fetch_manifest_with_meta(
                    url, headers=headers, proxy=proxy, timeout=timeout)
            if not text:
                return None
            _probe_cache_put(url, kind, text, final_url, cookies, source="live",
                             headers=headers, proxy=proxy, fetch_sig=fetch_sig)
    _eff_headers = headers
    if final_url and final_url != str(url):
        _eff_headers = _headers_for_target(url, final_url, headers)
    return manifest_live_from_text(
        text, kind, final_url or str(url), headers=_eff_headers, proxy=proxy,
        timeout=timeout, cookies=cookies, cookie_origin=final_url or str(url),
        cache_url=url, cache_headers=headers, cache_proxy=proxy)


def engine_available(runtime_dir=None, engine_dir=None):
    """供诊断/调用方快速判断二引擎是否就位。"""
    return bool(find_nmre(runtime_dir=runtime_dir, engine_dir=engine_dir))


def remove_tree(path):
    """安全删除调用方自建的临时目录（容错，不抛异常）。"""
    try:
        if path and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
    except Exception:
        pass