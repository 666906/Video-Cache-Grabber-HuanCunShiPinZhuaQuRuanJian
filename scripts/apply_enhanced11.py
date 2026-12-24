# -*- coding: utf-8 -*-
"""发布脚本（临时）：把 v5.2.9 增强版 修订 11（六审问题修复）应用到仓库源码。

由 GitHub Actions 的一次性工作流在检出仓库后执行：
  1. 对 src/ 下 10 个文件做精确锚点替换（每个替换校验出现次数，锚点缺失即失败）；
  2. 新增回归测试 tests/test_v529_enhanced11_review_fixes.py；
  3. 在 CHANGELOG.md 顶部插入修订 11 说明。
脚本本身与一次性工作流在提交成功后由工作流删除。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ----------------------------------------------------------------------
# src/ssrf_guard.py  (P1-1 IPv6 过渡前缀 / P2-5 反斜杠 authority)
# ----------------------------------------------------------------------
SSRF_OLD_BLOCK = r'''def _ip_blocked(ip):
    try:
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if ip.is_multicast or ip.is_loopback or ip.is_link_local or ip.is_unspecified:
            return True
        if getattr(ip, "is_site_local", False):
            return True
        return not ip.is_global
    except Exception:
        return True'''
SSRF_NEW_BLOCK = r'''# IPv6 过渡/映射前缀：低 32 位内嵌 IPv4，必须先解包再判定，不能只看 is_global
# （CPython 3.13 对 64:ff9b::/96、::/96、::ffff:0:0:0/96 会返回 is_global=True）。
_IPV6_EMBEDDED_V4_NETS = (
    ipaddress.ip_network("64:ff9b::/96"),      # NAT64 well-known prefix (RFC 6052)
    ipaddress.ip_network("::/96"),             # IPv4-compatible (deprecated, RFC 4291)
    ipaddress.ip_network("::ffff:0:0:0/96"),   # IPv4-translated (RFC 2765)
)
# NAT64 local-use prefix (RFC 8215)：仅用于本地网络内部映射，严格模式一律禁止。
_IPV6_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")


def _ip_blocked(ip):
    try:
        if isinstance(ip, ipaddress.IPv6Address):
            if ip.ipv4_mapped is not None:
                ip = ip.ipv4_mapped
            elif ip in _IPV6_NAT64_LOCAL:
                return True
            else:
                for _net in _IPV6_EMBEDDED_V4_NETS:
                    if ip in _net:
                        # 内嵌 IPv4 为内网/回环/元数据等则拒绝；为公网则按公网放行，
                        # 避免在 IPv6-only NAT64 网络下误伤正常站点。
                        return _ip_blocked(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip.is_multicast or ip.is_loopback or ip.is_link_local or ip.is_unspecified:
            return True
        if getattr(ip, "is_site_local", False):
            return True
        return not ip.is_global
    except Exception:
        return True'''

SSRF_VALIDATE_OLD = r'''    if scheme not in ("http", "https") or not p.netloc:
        return "invalid url", info
    try:
        port = p.port'''
SSRF_VALIDATE_NEW = r'''    if scheme not in ("http", "https") or not p.netloc:
        return "invalid url", info
    # authority 中出现反斜杠/空白/原始百分号主机名时，urlsplit 与 requests/浏览器
    # 可能解析出不同主机（如 http://127.0.0.1:80\@example.com/ 被 urlsplit 当成
    # example.com，requests 却连接 127.0.0.1）。直接按非法 URL 拒绝。
    _hostport = p.netloc.rsplit("@", 1)[-1]
    if "\\" in p.netloc or "%" in _hostport or any(ch.isspace() for ch in p.netloc):
        return "invalid url", info
    try:
        port = p.port'''


# ----------------------------------------------------------------------
# src/safe_stream_gateway.py  (P1-2 gzip 清单 / P2-1 UTF-16 声明编码)
# ----------------------------------------------------------------------
GW_HELPERS = r'''_XML_DECL_RE = re.compile(r"^\s*<\?xml\b[^>]*\?>", re.IGNORECASE)
_XML_ENC_RE = re.compile(r"""(\bencoding\s*=\s*)(["'])[^"']*\2""", re.IGNORECASE)
_GZIP_SNIFF_LIMIT = 256 * 1024


def _normalize_manifest_encoding(text):
    """清单统一以 UTF-8 字节下发，这里把开头 XML 声明里的 encoding 同步改为 UTF-8。

    UTF-16 清单经 _decode_manifest_text 转成 str 后若仍保留 encoding="UTF-16"，
    严格 XML 解析器会按 UTF-16 解读 UTF-8 字节导致失败或乱码。
    """
    s = str(text or "")
    m = _XML_DECL_RE.match(s)
    if not m:
        return s
    decl = m.group(0)
    if _XML_ENC_RE.search(decl):
        new_decl = _XML_ENC_RE.sub(lambda mm: mm.group(1) + '"UTF-8"', decl, count=1)
    else:
        new_decl = re.sub(r"\?>\s*$", ' encoding="UTF-8"?>', decl, count=1)
    if new_decl != decl:
        s = new_decl + s[m.end():]
    return s


def _gzip_decompress_limited(data, limit=_MAX_MANIFEST_BYTES):
    """有上限地解压 gzip，返回 (bytes, err)。err 为空串表示成功。"""
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = bytearray()
    buf = bytes(data or b"")
    try:
        while True:
            room = int(limit) - len(out)
            piece = d.decompress(buf, max(1, room + 1))
            out += piece
            if len(out) > limit:
                return b"", "manifest too large"
            if d.eof:
                break
            new_buf = d.unconsumed_tail
            if not new_buf:
                break
            if new_buf == buf and not piece:
                return b"", "invalid gzip manifest"
            buf = new_buf
        tail = d.flush(max(1, int(limit) - len(out) + 1))
        out += tail
        if len(out) > limit:
            return b"", "manifest too large"
    except Exception:
        return b"", "invalid gzip manifest"
    if not d.eof:
        if len(out) >= limit and d.unconsumed_tail:
            return b"", "manifest too large"
        return b"", "invalid gzip manifest"
    return bytes(out), ""


def _gzip_sniff_manifest_kind(target_url, final_url, content_type, first_bytes):
    """对 gzip 响应的前若干字节做有上限解压后嗅探清单类型；解压失败按非清单处理。"""
    out, err = _gzip_decompress_limited(first_bytes, limit=_GZIP_SNIFF_LIMIT)
    if err or not out:
        return ""
    return _GatewayState.manifest_kind(target_url, final_url, content_type, out[:8192])'''

GW_SNIFF_OLD = r'''    ctype = str(resp.headers.get("Content-Type") or "")
            try:
                enc = str(resp.headers.get("Content-Encoding") or "").lower()
            except Exception:
                enc = ""
            final_url = resp.geturl() or target
            declared_clen = None
            try:
                raw_cl = resp.headers.get("Content-Length")
                if raw_cl is not None and str(raw_cl).strip().isdigit():
                    declared_clen = int(str(raw_cl).strip())
            except Exception:
                declared_clen = None
            first = b""
            kind = ""
            # M4：只有 2xx 响应才可能是清单；错误状态码（401/403/404/500）必须原样透传，
            # 不能因为 URL 后缀或 Content-Type 被改写成 200 清单/触发整段读取。
            if 200 <= status < 300:
                try:
                    first = resp.read(65536)
                except Exception:
                    first = b""
                kind = _GatewayState.manifest_kind(target, final_url, ctype, first)
            if kind:'''
GW_SNIFF_NEW = r'''    ctype = str(resp.headers.get("Content-Type") or "")
            final_url = resp.geturl() or target
            declared_clen = None
            try:
                raw_cl = resp.headers.get("Content-Length")
                if raw_cl is not None and str(raw_cl).strip().isdigit():
                    declared_clen = int(str(raw_cl).strip())
            except Exception:
                declared_clen = None
            first = b""
            kind = ""
            try:
                _enc = str(resp.headers.get("Content-Encoding") or "").strip().lower()
            except Exception:
                _enc = ""
            _is_gzip = _enc in ("gzip", "x-gzip")
            # M4：只有 2xx 响应才可能是清单；错误状态码（401/403/404/500）必须原样透传，
            # 不能因为 URL 后缀或 Content-Type 被改写成 200 清单/触发整段读取。
            if 200 <= status < 300:
                try:
                    first = resp.read(65536)
                except Exception:
                    first = b""
                kind = _GatewayState.manifest_kind(target, final_url, ctype, first)
                # enhanced11：gzip 清单在 decode_content=False 下是压缩字节，必须先按
                # Content-Encoding 有上限解压再嗅探，否则永远识别不出 #EXTM3U/<mpd>，
                # 会原样透传并绕过清单改写与逐 URL 校验。
                if not kind and _is_gzip and first:
                    kind = _gzip_sniff_manifest_kind(target, final_url, ctype, first)
            if kind:'''

GW_BODY_OLD = r'''    raw_body = b"".join(chunks)
                if enc == "gzip":
                    try:
                        raw_body = gzip.decompress(raw_body)
                    except Exception:
                        self._send_simple(502, "invalid gzip manifest", head_only)
                        return
                text = _decode_manifest_text(raw_body)
                # 深度复核正文：解码后仍必须是真清单，避免被误认为清单的损坏内容被改写。
                if not state.manifest_kind(final_url, final_url, "", text.encode("utf-8", "replace")[:8192]):
                    self._send_simple(502, "invalid manifest body", head_only)
                    return
                if kind == "hls":
                    out_text = state.rewrite_hls(text, final_url)
                    out_ct = "application/vnd.apple.mpegurl"
                else:
                    out_text = state.rewrite_dash(text, final_url)
                    out_ct = "application/dash+xml"
                out = out_text.encode("utf-8")'''
GW_BODY_NEW = r'''    raw_body = b"".join(chunks)
                if _is_gzip:
                    raw_body, _gz_err = _gzip_decompress_limited(raw_body, _MAX_MANIFEST_BYTES)
                    if _gz_err:
                        self._send_simple(502, _gz_err, head_only)
                        return
                text = _decode_manifest_text(raw_body)
                # 深度复核正文：解码后仍必须是真清单，避免被误认为清单的损坏内容被改写。
                if not state.manifest_kind(final_url, final_url, "", text.encode("utf-8", "replace")[:8192]):
                    self._send_simple(502, "invalid manifest body", head_only)
                    return
                if kind == "hls":
                    out_text = state.rewrite_hls(text, final_url)
                    out_ct = "application/vnd.apple.mpegurl"
                else:
                    out_text = state.rewrite_dash(text, final_url)
                    out_ct = "application/dash+xml"
                out_text = _normalize_manifest_encoding(out_text)
                out = out_text.encode("utf-8")'''

GW_VIRTUAL_OLD = r'''    out_text = state.rewrite_dash(text, base_url)
                        out_ct = "application/dash+xml"
                    self._send_manifest(out_ct, out_text.encode("utf-8"), head_only)'''
GW_VIRTUAL_NEW = r'''    out_text = state.rewrite_dash(text, base_url)
                        out_ct = "application/dash+xml"
                    self._send_manifest(out_ct, _normalize_manifest_encoding(out_text).encode("utf-8"), head_only)'''


# ----------------------------------------------------------------------
# src/vc_mcp.py  (P2-2 严格布尔解析)
# ----------------------------------------------------------------------
MCP_HELPER_OLD = r'''def _text_result(text, is_error=False):
    return {"content": [{"type": "text", "text": str(text)}], "isError": bool(is_error)}


def _cfg_from_args(args):'''
MCP_HELPER_NEW = r'''def _text_result(text, is_error=False):
    return {"content": [{"type": "text", "text": str(text)}], "isError": bool(is_error)}


def _as_bool(value, default=False):
    """严格布尔解析：避免 LLM/客户端把 "false" 字符串传给 bool() 被误判为 True。

    与 task_store 的严格布尔归一保持一致：布尔/0-1/常见中英文真值字符串之外
    一律按默认值（脱敏等安全默认取 False）处理，不接受其它类型隐式转真。
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("1", "true", "yes", "on", "是", "开启"):
            return True
        if s in ("0", "false", "no", "off", "", "否", "关闭"):
            return False
    return default


def _arg_bool(args, key, default=False):
    return _as_bool((args or {}).get(key), default)


def _cfg_from_args(args):'''


# ----------------------------------------------------------------------
# src/vc_api.py  (P3-1 严格布尔解析)
# ----------------------------------------------------------------------
API_HELPER_OLD = r'''def _valid_url(u):'''
API_HELPER_NEW = r'''def _as_bool(value, default=False):
    """严格布尔解析：避免 JSON 中字符串 "false" 被 bool() 误判为 True。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("1", "true", "yes", "on", "是", "开启"):
            return True
        if s in ("0", "false", "no", "off", "", "否", "关闭"):
            return False
    return default


def _valid_url(u):'''

API_PLAYLIST_OLD = r'''    if payload.get("playlist"):
        cfg["link_playlist"] = True'''
API_PLAYLIST_NEW = r'''    if _as_bool(payload.get("playlist")):
        cfg["link_playlist"] = True'''

API_ASYNC_OLD = r'''    _wait_v = payload.get("wait", None)
        _async = bool(payload.get("async") or payload.get("background"))
        if _wait_v is not None and (str(_wait_v).strip().lower() in ("0", "false", "no", "off")):
            _async = True'''
API_ASYNC_NEW = r'''    _wait_v = payload.get("wait", None)
        _async = _as_bool(payload.get("async")) or _as_bool(payload.get("background"))
        if _wait_v is not None and (str(_wait_v).strip().lower() in ("0", "false", "no", "off")):
            _async = True'''


# ----------------------------------------------------------------------
# src/automation.py  (P3-2 CSV 公式注入)
# ----------------------------------------------------------------------
AUTO_OLD = r'''def export_links_csv(path, items, fields=None):
    fields = fields or ["url", "title", "priority", "save_dir", "format", "profile"]
    rows = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        rows.append({k: it.get(k, "") for k in fields})
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return len(rows)


def export_records_csv(path, records, fields=None):
    fields = fields or ["ts", "site", "title", "status", "url", "file", "bytes", "err", "why", "via"]
    rows = []
    for r in records or []:
        if not isinstance(r, dict):
            continue
        row = {}
        for k in fields:
            v = r.get(k, "")
            if k == "ts":
                try:
                    v = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(v)))
                except Exception:
                    v = str(v or "")
            row[k] = v
        rows.append(row)'''
AUTO_NEW = r'''_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell_safe(value):
    """防 CSV 公式注入：远程可控文本以 = + - @ 或制表符/回车开头时前置单引号。"""
    if value is None:
        return ""
    if isinstance(value, str) and value and value[0] in _CSV_FORMULA_PREFIXES:
        return "'" + value
    return value


def export_links_csv(path, items, fields=None):
    fields = fields or ["url", "title", "priority", "save_dir", "format", "profile"]
    rows = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        rows.append({k: _csv_cell_safe(it.get(k, "")) for k in fields})
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return len(rows)


def export_records_csv(path, records, fields=None):
    fields = fields or ["ts", "site", "title", "status", "url", "file", "bytes", "err", "why", "via"]
    rows = []
    for r in records or []:
        if not isinstance(r, dict):
            continue
        row = {}
        for k in fields:
            v = r.get(k, "")
            if k == "ts":
                try:
                    v = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(v)))
                except Exception:
                    v = str(v or "")
            row[k] = _csv_cell_safe(v)
        rows.append(row)'''


# ----------------------------------------------------------------------
# src/download_confirm.py  (P3-4 fail-closed + rid 校验)
# ----------------------------------------------------------------------
DC1_OLD = r'''    try:
        root = confirm_dir()
    except Exception:
        return True, "unavailable"'''
DC1_NEW = r'''    try:
        root = confirm_dir()
    except Exception:
        # 确认目录不可用时失败关闭：超过阈值的大文件下载不再静默放行。
        return False, "unavailable"'''

DC2_OLD = r'''    os.replace(tmp, req_path)
    except Exception:
        return True, "unavailable"'''
DC2_NEW = r'''    os.replace(tmp, req_path)
    except Exception:
        return False, "unavailable"'''

DC3_OLD = r'''def write_answer(root, req_path, allow):
    """供 GUI 调用：读取请求 ID 并写回应答文件。成功返回 True。"""
    try:
        with open(req_path, "r", encoding="utf-8") as f:
            req = json.load(f)
        rid = str(req.get("id") or "")
        if not rid:
            return False
        ans_path = os.path.join(root, "ans-%s.json" % rid)
        tmp = ans_path + ".tmp"'''
DC3_NEW = r'''def write_answer(root, req_path, allow):
    """供 GUI 调用：读取请求 ID 并写回应答文件。成功返回 True。"""
    try:
        with open(req_path, "r", encoding="utf-8") as f:
            req = json.load(f)
        rid = str(req.get("id") or "")
        # 请求文件内容可能来自同机其它进程：只接受安全字符，禁止路径分隔符/..
        if not rid or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", rid):
            return False
        root_abs = os.path.abspath(root or ".")
        ans_path = os.path.join(root_abs, "ans-%s.json" % rid)
        if os.path.dirname(os.path.abspath(ans_path)) != root_abs:
            return False
        tmp = ans_path + ".tmp"'''


# ----------------------------------------------------------------------
# src/auth_profiles.py  (P3-5 临时 Cookie 文件登记与退出清理)
# ----------------------------------------------------------------------
AP1_OLD = r'''import json
import os
import re
import tempfile
import time
import urllib.parse
import uuid

from task_store import _default_root as default_root'''
AP1_NEW = r'''import atexit
import json
import os
import re
import tempfile
import threading
import time
import urllib.parse
import uuid

from task_store import _default_root as default_root

# 本进程创建的临时 Cookie 文件登记表：异常退出时由 atexit 尽力清理，避免明文残留。
_TEMP_COOKIE_FILES = set()
_TEMP_COOKIE_FILES_LOCK = threading.Lock()


def _cleanup_all_temp_cookie_files():
    with _TEMP_COOKIE_FILES_LOCK:
        paths = list(_TEMP_COOKIE_FILES)
        _TEMP_COOKIE_FILES.clear()
    for p in paths:
        try:
            if p and os.path.isfile(p):
                os.remove(p)
        except Exception:
            pass


atexit.register(_cleanup_all_temp_cookie_files)'''

AP2_OLD = r'''        try:
            os.remove(fp)
        except Exception:
            pass
        return ""
    return fp'''
AP2_NEW = r'''        try:
            os.remove(fp)
        except Exception:
            pass
        return ""
    with _TEMP_COOKIE_FILES_LOCK:
        _TEMP_COOKIE_FILES.add(fp)
    return fp'''

AP3_OLD = r'''def cleanup_cookie_file(path):
    if path:
        try:
            os.remove(path)
        except Exception:
            pass'''
AP3_NEW = r'''def cleanup_cookie_file(path):
    if path:
        with _TEMP_COOKIE_FILES_LOCK:
            _TEMP_COOKIE_FILES.discard(path)
        try:
            os.remove(path)
        except Exception:
            pass'''


# ----------------------------------------------------------------------
# src/uninstall_core.py  (P2-3 隔离模式与临时工作目录缓解)
# ----------------------------------------------------------------------
UN_OLD = r'''    env = os.environ.copy()
    env["DY_DATA_DIR"] = os.path.abspath(data_dir)
    try:
        env["DY_TOOL_DIR"] = os.path.abspath(app_dir)
        runtime_dir = os.path.dirname(py)
        if runtime_dir:
            env["DY_RUNTIME_DIR"] = runtime_dir
    except Exception:
        pass
    try:
        cp = subprocess.run(
            [py, "-c", _restore_script(), engine],
            cwd=app_dir,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )'''
UN_NEW = r'''    env = os.environ.copy()
    env["DY_DATA_DIR"] = os.path.abspath(data_dir)
    # 清理 Python 注入类环境变量；配合 -I 隔离模式防止 cwd/用户 site/PYTHONPATH 劫持。
    for _k in list(env.keys()):
        if str(_k).upper().startswith("PYTHON"):
            env.pop(_k, None)
    try:
        env["DY_TOOL_DIR"] = os.path.abspath(app_dir)
        runtime_dir = os.path.dirname(py)
        if runtime_dir:
            env["DY_RUNTIME_DIR"] = runtime_dir
    except Exception:
        pass
    try:
        # enhanced11（P2-3 缓解）：以隔离模式、无 __pycache__ 写入、临时目录为 cwd 运行，
        # 避免从 app_dir 自动加载 sitecustomize / 当前目录模块；脚本通过 sys.argv[1]
        # 显式加入 engine 目录（保留原有 stop_capture 恢复联网功能）。
        cp = subprocess.run(
            [py, "-I", "-B", "-c", _restore_script(), engine],
            cwd=tempfile.gettempdir(),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )'''


# ----------------------------------------------------------------------
# src/postprocess.py  (P3-3 弹幕辅助请求遵守严格出口)
# ----------------------------------------------------------------------
PP_OLD = r'''def _http_get_bytes(url, timeout=15, headers=None):
    req = urllib.request.Request(url, headers=headers or _bili_headers())
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        enc = ""
        try:
            enc = resp.headers.get("Content-Encoding") or ""
        except Exception:
            enc = ""
    return _decode_http_body(data, enc)'''
PP_NEW = r'''def _http_get_bytes(url, timeout=15, headers=None):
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
    return _decode_http_body(data, enc)'''


PATCHES = {
    "src/ssrf_guard.py": [
        (SSRF_OLD_BLOCK, SSRF_NEW_BLOCK, 1),
        (SSRF_VALIDATE_OLD, SSRF_VALIDATE_NEW, 1),
    ],
    "src/safe_stream_gateway.py": [
        ("import email.message\nimport gzip\nimport html", "import email.message\nimport html", 1),
        ("import urllib.request\n\ntry:", "import urllib.request\nimport zlib\n\ntry:", 1),
        (
            '    except Exception:\n        return ""\n\n\nclass _GatewayRedirectHandler',
            '    except Exception:\n        return ""\n\n\n' + GW_HELPERS + '\n\n\nclass _GatewayRedirectHandler',
            1,
        ),
        (GW_SNIFF_OLD, GW_SNIFF_NEW, 1),
        (GW_BODY_OLD, GW_BODY_NEW, 1),
        (GW_VIRTUAL_OLD, GW_VIRTUAL_NEW, 1),
    ],
    "src/media_parsers/parsers/douyin_parser.py": [
        ("verify=False", "verify=True", 3),
    ],
    "src/vc_mcp.py": [
        (MCP_HELPER_OLD, MCP_HELPER_NEW, 1),
        (r'if args.get("playlist"):', r'if _arg_bool(args, "playlist"):', 1),
        (r'reveal = bool(args.get("reveal"))', r'reveal = _arg_bool(args, "reveal")', 5),
        (r'if args.get("background"):', r'if _arg_bool(args, "background"):', 1),
        (r'if args.get("cancel") or act == "cancel":', r'if _arg_bool(args, "cancel") or act == "cancel":', 1),
    ],
    "src/vc_api.py": [
        (API_HELPER_OLD, API_HELPER_NEW, 1),
        (API_PLAYLIST_OLD, API_PLAYLIST_NEW, 1),
        (API_ASYNC_OLD, API_ASYNC_NEW, 1),
    ],
    "src/automation.py": [
        (AUTO_OLD, AUTO_NEW, 1),
    ],
    "src/download_confirm.py": [
        (DC1_OLD, DC1_NEW, 1),
        (DC2_OLD, DC2_NEW, 1),
        (DC3_OLD, DC3_NEW, 1),
    ],
    "src/auth_profiles.py": [
        (AP1_OLD, AP1_NEW, 1),
        (AP2_OLD, AP2_NEW, 1),
        (AP3_OLD, AP3_NEW, 1),
    ],
    "src/uninstall_core.py": [
        (UN_OLD, UN_NEW, 1),
    ],
    "src/postprocess.py": [
        (PP_OLD, PP_NEW, 1),
    ],
}
# 注意：上面直接以普通字符串定义了个别锚点（含 \n），下方统一修正为真实换行文本。
for _rel, _ops in list(PATCHES.items()):
    _fixed = []
    for _old, _new, _cnt in _ops:
        _fixed.append((_old.replace("\\n", "\n") if "\\n" in _old and "\n" not in _old else _old,
                       _new.replace("\\n", "\n") if "\\n" in _new and "\n" not in _new else _new,
                       _cnt))
    PATCHES[_rel] = _fixed


TEST_SRC = r'''# -*- coding: utf-8 -*-
"""v5.2.9 增强版 修订 11（六审问题修复）定向回归测试。"""
import gzip
import inspect
import json
import os

import auth_profiles
import automation
import download_confirm
import postprocess
import proxy_transport
import safe_stream_gateway as sgw
import ssrf_guard
import uninstall_core
import vc_api
import vc_mcp


def test_ipv6_embedded_and_nat64_prefixes_blocked():
    for u in (
        "http://[64:ff9b::7f00:1]/",
        "http://[64:ff9b::a9fe:a9fe]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::127.0.0.1]/",
        "http://[64:ff9b:1::7f00:1]/",
    ):
        err, _info = ssrf_guard.validate_target(u, allow_private=False, strict_dns=True)
        assert err, u
    import ipaddress
    assert ssrf_guard._ip_blocked(ipaddress.ip_address("64:ff9b::127.0.0.1")) is True
    assert ssrf_guard._ip_blocked(ipaddress.ip_address("64:ff9b::808:808")) is False


def test_backslash_and_percent_authority_rejected():
    for u in (
        "http://example.com\\@127.0.0.1/",
        "http://127.0.0.1\\evil.com/",
        "http://exa mple.com/",
    ):
        assert ssrf_guard.url_error(u, allow_private=False, strict_dns=True) == "invalid url"
    assert ssrf_guard.url_error("http://example.com%2f@127.0.0.1/", allow_private=False, strict_dns=True)


def test_gateway_gzip_manifest_sniff_decompress_and_limits():
    hls = b"#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:1,\nseg1.ts\n"
    gz = gzip.compress(hls)
    out, err = sgw._gzip_decompress_limited(gz)
    assert err == "" and out == hls
    assert sgw._gzip_sniff_manifest_kind("https://x/a.m3u8", "https://x/a.m3u8", "", gz) == "hls"
    bad, err2 = sgw._gzip_decompress_limited(b"notgzip")
    assert bad == b"" and err2 == "invalid gzip manifest"
    too_big = gzip.compress(b"#EXTM3U\n" + b"a" * (sgw._MAX_MANIFEST_BYTES + 64))
    assert sgw._gzip_decompress_limited(too_big)[1] == "manifest too large"


def test_manifest_encoding_normalized_to_utf8():
    raw = b"\xff\xfe" + '<?xml version="1.0" encoding="UTF-16"?><MPD></MPD>'.encode("utf-16-le")
    text = sgw._decode_manifest_text(raw)
    out = sgw._normalize_manifest_encoding(text)
    assert 'encoding="UTF-8"' in out
    assert out.encode("utf-8").startswith(b"<?xml")
    assert sgw._normalize_manifest_encoding("<?xml version=\"1.0\"?><MPD/>").startswith(
        '<?xml version="1.0" encoding="UTF-8"?>')


def test_strict_bool_parsing_mcp_and_api():
    assert vc_mcp._as_bool("false") is False
    assert vc_mcp._as_bool("0") is False
    assert vc_mcp._as_bool("true") is True
    assert vc_mcp._as_bool(1) is True
    assert vc_mcp._as_bool(None, True) is True
    assert vc_mcp._arg_bool({"reveal": "false"}, "reveal") is False
    assert vc_api._as_bool("false") is False
    assert vc_api._as_bool("yes") is True


def test_csv_export_formula_injection_mitigated(tmp_path):
    p = tmp_path / "links.csv"
    automation.export_links_csv(str(p), [{"url": "=cmd|calc", "title": "+1+1", "priority": "@x"}])
    txt = p.read_text(encoding="utf-8-sig")
    assert "'=cmd|calc" in txt and "'+1+1" in txt and "'@x" in txt
    p2 = tmp_path / "recs.csv"
    automation.export_records_csv(str(p2), [{"url": "-2+3", "title": "正常标题", "ts": 1700000000}])
    txt2 = p2.read_text(encoding="utf-8-sig")
    assert "'-2+3" in txt2 and "正常标题" in txt2


def test_download_confirm_fail_closed_and_rid_validation(tmp_path, monkeypatch):
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "1")
    monkeypatch.delenv("DY_AUTO_CONFIRM_LARGE", raising=False)
    monkeypatch.setattr(download_confirm, "confirm_dir", lambda: (_ for _ in ()).throw(OSError("boom")))
    allowed, reason = download_confirm.request_confirmation(10)
    assert allowed is False and reason == "unavailable"

    req = tmp_path / "req.json"
    req.write_text(json.dumps({"id": "../evil"}), encoding="utf-8")
    assert download_confirm.write_answer(str(tmp_path), str(req), True) is False
    req.write_text(json.dumps({"id": "dead"}), encoding="utf-8")
    assert download_confirm.write_answer(str(tmp_path), str(req), True) is True
    assert (tmp_path / "ans-dead.json").is_file()


def test_auth_profiles_temp_cookie_tracking_and_cleanup():
    profile = {"id": "p", "cookie_header": "a=1; b=2", "domains": ["example.com"], "headers": {}}
    cf = auth_profiles.cookie_file_for(profile)
    assert cf and cf in auth_profiles._TEMP_COOKIE_FILES
    auth_profiles.cleanup_cookie_file(cf)
    assert cf not in auth_profiles._TEMP_COOKIE_FILES and not os.path.exists(cf)
    cf2 = auth_profiles.cookie_file_for(profile)
    assert cf2
    auth_profiles._cleanup_all_temp_cookie_files()
    assert not os.path.exists(cf2)


def test_uninstaller_restore_uses_isolated_python():
    src = inspect.getsource(uninstall_core.restore_network_via_engine)
    assert '"-I", "-B", "-c"' in src
    assert "tempfile.gettempdir()" in src
    assert 'startswith("PYTHON")' in src


def test_postprocess_http_get_bytes_uses_strict_egress(monkeypatch):
    calls = {}

    class _Resp:
        headers = {"Content-Encoding": ""}

        def read(self):
            return b"hello"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _Opener:
        def open(self, req, timeout=15):
            calls["opened"] = req.full_url
            return _Resp()

    def _build(proxy, cookie_jar=None, handlers=None, strict=True, use_bridge=False):
        calls["proxy"] = proxy
        calls["strict"] = strict
        calls["bridge"] = use_bridge
        return _Opener()

    monkeypatch.setattr(proxy_transport, "current_strict_egress_url", lambda: "http://127.0.0.1:9")
    monkeypatch.setattr(proxy_transport, "build_opener", _build)
    monkeypatch.setattr(ssrf_guard, "is_active", lambda: True)
    monkeypatch.setattr(ssrf_guard, "assert_url_allowed",
                        lambda u, *a, **k: calls.setdefault("checked", u))
    body = postprocess._http_get_bytes("https://example.com/a.xml")
    assert body == b"hello"
    assert calls["checked"] == "https://example.com/a.xml"
    assert calls["proxy"] == "http://127.0.0.1:9"
    assert calls["strict"] is True and calls["bridge"] is False
'''

CHANGELOG_ENTRY = """## v5.2.9 增强版 修订 11（六审问题修复，2026-12-24）

> 基于 `v5.2.9-enhanced10`（commit `10457b2`）逐项修复第六轮代码审查报告发现的问题；界面版本号仍为 `v5.2.9`（下载引擎 5.3.0），不改变原有操作方式与既有功能。B 站媒体/探测直连、MCP `out_dir` 任意目录、`--add-header` 经 argv 等既有设计按原设计保留。

- **P1-1 IPv6 过渡前缀 SSRF**：`ssrf_guard._ip_blocked()` 对 IPv6 先解包 `ipv4_mapped`，命中 NAT64 well-known `64:ff9b::/96`、IPv4-compatible `::/96`、IPv4-translated `::ffff:0:0:0/96` 时按低 32 位内嵌 IPv4 递归判定（内嵌内网/回环/元数据拒绝，内嵌公网放行避免误伤正常站点），NAT64 local-use `64:ff9b:1::/48` 一律拒绝。
- **P1-2 gzip 清单绕过安全网关**：`safe_stream_gateway.py` 在 `decode_content=False` 下按 `Content-Encoding: gzip/x-gzip` 先以最多 256KB 有界解压首块嗅探 `#EXTM3U`/`<mpd>`，命中清单后整段有界解压（上限 `_MAX_MANIFEST_BYTES`），超限/损坏返回 502，再走原有校验、改写与逐 URL 网关化；同时移除原未生效的 `gzip.decompress` 调用与未使用导入，避免压缩清单原样透传绕过改写。
- **P2-1 UTF-16 DASH 清单声明编码**：新增 `_normalize_manifest_encoding()`，把改写后清单开头的 XML 声明 `encoding=` 统一改为 `UTF-8`（无 encoding 时补全），虚拟清单与实际回源清单一律以 UTF-8 字节下发，修复 UTF-16 解码后仍声明 UTF-16 导致严格 XML 解析失败/乱码。
- **P2-2 MCP 布尔参数混淆**：`vc_mcp.py` 新增 `_as_bool()`/`_arg_bool()` 严格布尔解析（`"false"/"0"/"off"` 等为假，仅显式真值或非零数值为真），替换 `playlist`、`reveal`、`background`、`cancel` 的全部 `bool(args.get(...))` 隐式转真，避免 LLM 传入字符串 `"false"` 被误判为开启敏感输出/后台任务。
- **P2-3 卸载器提权执行目标目录代码（缓解）**：`uninstall_core.restore_network_via_engine()` 调用随包 Python 时改为 `-I -B -c` 隔离模式（忽略 `PYTHON*` 环境变量与用户 site、不加载 cwd、不写 `__pycache__`），工作目录改为系统临时目录，并清理子进程环境中的 `PYTHON*` 注入变量；仍显式通过 `sys.argv[1]` 导入随包 `app_core` 以保留恢复联网功能。彻底架构隔离（不执行软件目录内更新后的代码）需重建 `卸载软件.exe`，属已知残余风险。
- **P2-4 抖音解析器关闭 TLS 校验**：`media_parsers/parsers/douyin_parser.py` 三处 `requests` 调用 `verify=False` 全部改为 `verify=True`，恢复服务端证书校验。
- **P2-5 反斜杠/百分号 authority 解析差异**：`ssrf_guard.validate_target()` 在协议检查后拒绝 authority 含反斜杠、空白、或主机端口段含原始 `%` 的 URL（返回 `invalid url`），消除 `urlsplit` 与浏览器/`requests` 解析出不同主机的 SSRF 绕过。
- **P3-1 API 布尔参数混淆**：`vc_api.py` 新增同款 `_as_bool()`，`playlist` 与 `async/background` 不再被字符串 `"false"` 误开启。
- **P3-2 CSV 导出公式注入**：`automation.py` 新增 `_csv_cell_safe()`，`export_links_csv`/`export_records_csv` 单元格文本以 `= + - @`、制表符或回车开头时前置单引号，防止表格软件执行远程可控公式。
- **P3-3 弹幕辅助请求绕过严格出口**：`postprocess._http_get_bytes()` 在 `proxy_transport.current_strict_egress_url()` 非空时改走严格代理 `build_opener(strict=True, use_bridge=False)` 并在 SSRF 作用域激活时先做 `assert_url_allowed()`；非严格 GUI 场景保持原 `urlopen` 行为。
- **P3-4 大文件确认 fail-open 与请求路径校验**：`download_confirm.py` 确认目录不可用/请求写入失败由 `True` 改为 `False`（失败关闭）；`write_answer()` 对请求 `id` 仅接受 `[A-Za-z0-9_-]{1,80}` 并校验应答路径父目录仍为确认根目录，阻断 `..`/路径分隔符穿越。
- **P3-5 临时 Cookie 文件退出清理**：`auth_profiles.py` 登记 `cookie_file_for()` 创建的明文临时 Cookie 文件，进程正常/异常退出通过 `atexit` 尽力删除，`cleanup_cookie_file()` 同步移除登记；保留现有明文 Netscape 格式与 `--add-header` argv 以兼容 yt-dlp 及既有测试。
- **测试与文档**：新增 `tests/test_v529_enhanced11_review_fixes.py` 覆盖上述 IPv6 过渡前缀/authority、gzip 清单解压与上限、XML 声明归一、MCP/API 布尔、CSV 转义、download_confirm 失败关闭与 rid 校验、临时 Cookie 清理、卸载器隔离参数、弹幕严格出口；CHANGELOG 同步记录本次修复与保留项。本地随包 Python 3.13 已完成全引擎 `compileall`、模块导入与定向校验；最终结果以仓库 CI 流程（`compileall`、`pyflakes`、`pytest`）为准。

"""


def _read(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return f.read().replace("\r\n", "\n")


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def apply_all():
    for rel, ops in PATCHES.items():
        path = os.path.join(ROOT, rel)
        text = _read(path)
        for old, new, count in ops:
            if old not in text:
                if new in text:
                    continue
                raise RuntimeError("anchor not found in %s: %r" % (rel, old[:100]))
            actual = text.count(old)
            if actual != count:
                raise RuntimeError("anchor count mismatch in %s: expected %d got %d: %r"
                                   % (rel, count, actual, old[:100]))
            text = text.replace(old, new)
        _write(path, text)

    test_path = os.path.join(ROOT, "tests", "test_v529_enhanced11_review_fixes.py")
    _write(test_path, TEST_SRC)

    cl_path = os.path.join(ROOT, "CHANGELOG.md")
    cl_text = _read(cl_path)
    if "修订 11（六审问题修复" not in cl_text:
        marker = "# Changelog\n\n"
        if not cl_text.startswith(marker):
            raise RuntimeError("unexpected CHANGELOG.md header")
        cl_text = marker + CHANGELOG_ENTRY + cl_text[len(marker):]
        _write(cl_path, cl_text)


if __name__ == "__main__":
    try:
        apply_all()
    except Exception as exc:
        sys.stderr.write("enhanced11 apply failed: %s\n" % exc)
        raise
    print("enhanced11 patches applied")