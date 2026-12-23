# -*- coding: utf-8 -*-
"""本地安全转发网关（v5.2.9 增强版修订3）。

N_m3u8DL-RE 是外部进程，认证头一旦通过全局 ``-H`` 交给它，它自己的 HTTP 栈就会把
Cookie / Authorization / 自定义认证头原样带给跨主机 CDN 分片和 302 跳转目标，Python
层无法拦截。本模块在本机 127.0.0.1 启动一个随机端口 + 随机令牌的临时 HTTP 网关：

* 传给 N_m3u8DL-RE 的只有本地网关地址和白名单安全头（UA / Referer / Accept 等）；
* 所有真正的上游请求由网关按「原始入口 URL → 实际目标 URL」逐目标裁剪请求头：
  同源（scheme+host+port）保留完整头，跨源/跨端口/HTTPS→HTTP 降级只保留安全头；
* 上游 302/301/307/308 重定向逐跳执行同一裁剪规则；
* HLS 清单（含主清单/媒体清单/密钥/MAP/直播刷新）中所有 URL 改写为经网关的本地地址；
* DASH MPD 中所有绝对 URL 改写为本地地址，并修正顶层 BaseURL，保证相对 SegmentTemplate
  在入口发生跨主机重定向时仍解析到真正的清单最终地址；
* 分片支持 Range 透传与流式转发，清单响应禁缓存，直播刷新每次回源。

网关只监听 127.0.0.1，令牌使用 ``secrets`` 随机生成，请求结束即关闭。
"""
from __future__ import annotations

import gzip
import html
import http.server
import re
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request

import safe_headers

_HOP_BY_HOP = frozenset((
    "host", "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "content-length", "accept-encoding",
))
_FORWARD_RESPONSE_HEADERS = (
    "Content-Type", "Content-Length", "Content-Range", "Accept-Ranges",
    "Last-Modified", "ETag", "Content-Encoding", "Content-Disposition",
)
_URI_ATTR_RE = re.compile(r"""(\bURI\s*=\s*)(["'])(.*?)\2""", re.IGNORECASE)
_ABS_URL_RE = re.compile(r"(?i)https?://")
_DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
_MAX_MANIFEST_BYTES = 32 * 1024 * 1024


def _clean(v):
    return str(v if v is not None else "").replace("\r", "").replace("\n", "").replace("\x00", "").strip()


class _GatewayRedirectHandler(urllib.request.HTTPRedirectHandler):
    """跨源/跨端口/降级重定向时剥离非白名单头。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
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


class _GatewayState:
    def __init__(self, original_url, headers=None, proxy="", timeout=30.0):
        self.original_url = str(original_url or "").strip()
        self.full_headers = {}
        if isinstance(headers, dict):
            for k, v in headers.items():
                name = _clean(k)
                val = _clean(v)
                if name and val:
                    self.full_headers[name] = val
        self.proxy = str(proxy or "").strip()
        if self.proxy and not self.proxy.lower().startswith(("http://", "https://")):
            # 安全要求：网关无法承担 SOCKS 等协议时必须明确失败，不能静默直连泄露真实 IP。
            raise ValueError("安全转发网关不支持该代理协议（仅支持 HTTP/HTTPS 代理）")
        self.timeout = float(timeout or 30.0)
        self.token = secrets.token_urlsafe(24)
        self.port = 0
        self.opener = self._build_opener()

    def _build_opener(self):
        if self.proxy.lower().startswith(("http://", "https://")):
            ph = urllib.request.ProxyHandler({"http": self.proxy, "https": self.proxy})
        else:
            ph = urllib.request.ProxyHandler({})
        return urllib.request.build_opener(ph, _GatewayRedirectHandler())

    @property
    def local_origin(self):
        return "http://127.0.0.1:%d" % self.port

    @property
    def _prefix_path(self):
        return "/%s/p/" % self.token

    def local_url(self, target_url):
        """把任意上游 http(s) URL 映射为本地网关地址（保持路径/查询原样）。"""
        s = str(target_url or "").strip()
        try:
            u = urllib.parse.urlsplit(s)
        except Exception:
            return s
        scheme = (u.scheme or "").lower()
        if scheme not in ("http", "https") or not u.hostname:
            return s
        # 已是本地网关地址时避免二次包装
        if s.startswith(self.local_origin + "/" + self.token + "/"):
            return s
        host = u.hostname
        if ":" in host and not host.startswith("["):
            host = "[%s]" % host
        netloc = host
        try:
            port = u.port
        except Exception:
            port = None
        if port:
            netloc += ":%d" % port
        path = u.path or "/"
        if not path.startswith("/"):
            path = "/" + path
        path = urllib.parse.quote(path, safe="/%:@!$&'()*+,;=-._~")
        query = urllib.parse.quote(u.query or "", safe="=&%:@!$'()*+,;/?-._~")
        out = "%s%s%s/%s%s" % (self.local_origin, self._prefix_path, scheme, netloc, path)
        if query:
            out += "?" + query
        return out

    def parse_local_path(self, raw_path):
        """把本地网关请求路径还原为上游 URL；非法返回空串。"""
        raw = str(raw_path or "")
        prefix = self._prefix_path
        if not raw.startswith(prefix):
            return ""
        if "?" in raw:
            p, q = raw.split("?", 1)
        else:
            p, q = raw, ""
        rest = p[len(prefix):]
        parts = rest.split("/", 2)
        if len(parts) < 2:
            return ""
        scheme, hostport = parts[0].lower(), parts[1]
        upstream_path = "/" + parts[2] if len(parts) > 2 else "/"
        if scheme not in ("http", "https") or not hostport:
            return ""
        out = "%s://%s%s" % (scheme, hostport, upstream_path)
        if q:
            out += "?" + q
        return out

    def upstream_headers(self, target_url, range_header=""):
        """按「入口 URL → 实际目标」规则裁剪后构造上游请求头。"""
        try:
            cross = safe_headers.redirect_requires_header_strip(self.original_url, target_url)
        except Exception:
            cross = True
        if cross:
            hdr = dict(safe_headers.filter_cross_origin_headers(self.full_headers) or {})
        else:
            hdr = dict(self.full_headers)
        for name in list(hdr.keys()):
            low = safe_headers.header_name(name)
            if low in _HOP_BY_HOP or low in ("range", "if-range"):
                hdr.pop(name, None)
        if not any(safe_headers.header_name(k) == "user-agent" for k in hdr):
            hdr["User-Agent"] = _DEFAULT_UA
        hdr["Accept-Encoding"] = "identity"
        rng = _clean(range_header)
        if rng:
            hdr["Range"] = rng
        return hdr

    @staticmethod
    def manifest_kind(target_url, final_url, content_type, first_bytes):
        ct = str(content_type or "").lower()
        if "mpegurl" in ct or "x-mpegurl" in ct:
            return "hls"
        if "dash+xml" in ct:
            return "dash"
        for u in (final_url, target_url):
            try:
                ext = urllib.parse.urlsplit(str(u or "")).path.lower().rsplit(".", 1)[-1]
            except Exception:
                ext = ""
            if ext in ("m3u8", "m3u"):
                return "hls"
            if ext == "mpd":
                return "dash"
        head = first_bytes[:8192] if first_bytes else b""
        if head.startswith(b"\xef\xbb\xbf"):
            head = head[3:]
        low = head.lstrip(b" \t\r\n").lower()
        if low.startswith(b"#extm3u"):
            return "hls"
        if b"<mpd" in low[:4096] or (low.startswith(b"<?xml") and b"<mpd" in low[:4096]):
            return "dash"
        return ""

    def rewrite_hls(self, text, base_url):
        out = []
        for raw_line in text.splitlines():
            line = raw_line.rstrip("\r")
            stripped = line.strip()
            if not stripped:
                out.append("")
                continue
            if stripped.startswith("#"):
                def _repl(m):
                    uri = m.group(3).strip()
                    if not uri or uri.lower().startswith(("data:", "skd:")):
                        return m.group(0)
                    try:
                        absu = urllib.parse.urljoin(base_url, uri)
                    except Exception:
                        return m.group(0)
                    if not absu.lower().startswith(("http://", "https://")):
                        return m.group(0)
                    return "%s%s%s" % (m.group(1), m.group(2), self.local_url(absu)) + m.group(2)
                out.append(_URI_ATTR_RE.sub(_repl, line))
            else:
                try:
                    absu = urllib.parse.urljoin(base_url, stripped)
                except Exception:
                    absu = stripped
                if absu.lower().startswith(("http://", "https://")):
                    out.append(self.local_url(absu))
                else:
                    out.append(line)
        joined = "\n".join(out)
        if text.endswith("\n") or out:
            joined += "\n"
        return joined

    def rewrite_dash(self, text, base_url):
        """重写 MPD 内 URL 与顶层 BaseURL，保持 $Number$ 等模板占位符原样。"""
        prefix = self._prefix_path

        def _repl(m):
            scheme = m.group(0).lower().replace("://", "/")
            return "%s%s%s" % (self.local_origin, prefix, scheme)

        rewritten = _ABS_URL_RE.sub(_repl, text)
        # 顶层 BaseURL：有则把内容映射到本地（若是绝对地址前一步已改写），无则在 MPD 根下注入
        mpd_open = re.search(r"<MPD\b[^>]*>", rewritten, re.IGNORECASE)
        if not mpd_open:
            return rewritten
        after_open = mpd_open.end()
        period_pos = rewritten.find("<Period", after_open)
        segment = rewritten[after_open: period_pos if period_pos >= 0 else len(rewritten)]
        bu = re.search(r"(<BaseURL\b[^>]*>)(.*?)(</BaseURL>)", segment, re.IGNORECASE | re.DOTALL)
        local_prefix = self.local_origin + prefix
        if bu:
            raw = html.unescape(bu.group(2)).strip()
            if raw.startswith(local_prefix):
                local = raw
            else:
                try:
                    local = self.local_url(urllib.parse.urljoin(base_url, raw))
                except Exception:
                    local = self.local_url(base_url)
            replacement = "%s%s%s" % (bu.group(1), html.escape(local, quote=False), bu.group(3))
            start = after_open + bu.start()
            end = after_open + bu.end()
            rewritten = rewritten[:start] + replacement + rewritten[end:]
        else:
            injected = "<BaseURL>%s</BaseURL>" % html.escape(self.local_url(base_url), quote=False)
            rewritten = rewritten[:after_open] + injected + rewritten[after_open:]
        return rewritten


class _GatewayHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "VCG-SafeGateway"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        self._serve(head_only=False)

    def do_HEAD(self):
        self._serve(head_only=True)

    def _send_simple(self, code, message="", head_only=False):
        body = str(message or "").encode("utf-8", "replace")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if not head_only:
                self.wfile.write(body)
        except Exception:
            pass

    def _serve(self, head_only=False):
        state = getattr(self.server, "gateway_state", None)
        if state is None:
            self._send_simple(500, "gateway state missing", head_only)
            return
        token_prefix = "/%s/p/" % state.token
        if not str(self.path or "").startswith(token_prefix):
            self._send_simple(404, "not found", head_only)
            return
        target = state.parse_local_path(self.path)
        if not target:
            self._send_simple(400, "bad gateway path", head_only)
            return
        incoming_range = ""
        try:
            incoming_range = self.headers.get("Range") or ""
        except Exception:
            incoming_range = ""
        try:
            req = urllib.request.Request(target, headers=state.upstream_headers(target, incoming_range),
                                         method="GET")
            resp = state.opener.open(req, timeout=state.timeout)
        except urllib.error.HTTPError as e:
            try:
                body = e.read(256 * 1024)
            except Exception:
                body = b""
            try:
                self.send_response(int(e.code or 502))
                ct = e.headers.get("Content-Type") if e.headers else ""
                self.send_header("Content-Type", ct or "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if not head_only and body:
                    self.wfile.write(body)
            except Exception:
                pass
            try:
                e.close()
            except Exception:
                pass
            return
        except Exception as e:
            self._send_simple(502, "upstream fetch failed: %s" % type(e).__name__, head_only)
            return

        try:
            status = int(getattr(resp, "status", 200) or resp.getcode() or 200)
            ctype = str(resp.headers.get("Content-Type") or "")
            try:
                enc = str(resp.headers.get("Content-Encoding") or "").lower()
            except Exception:
                enc = ""
            final_url = resp.geturl() or target
            try:
                first = resp.read(65536)
            except Exception:
                first = b""
            kind = _GatewayState.manifest_kind(target, final_url, ctype, first)
            if kind:
                chunks = [first]
                total = len(first)
                while total < _MAX_MANIFEST_BYTES:
                    try:
                        chunk = resp.read(min(65536, _MAX_MANIFEST_BYTES - total))
                    except Exception:
                        chunk = b""
                    if not chunk:
                        break
                    chunks.append(chunk)
                    total += len(chunk)
                raw_body = b"".join(chunks)
                if enc == "gzip":
                    try:
                        raw_body = gzip.decompress(raw_body)
                    except Exception:
                        pass
                text = raw_body.decode("utf-8-sig", "replace")
                if kind == "hls":
                    out_text = state.rewrite_hls(text, final_url)
                    out_ct = "application/vnd.apple.mpegurl"
                else:
                    out_text = state.rewrite_dash(text, final_url)
                    out_ct = "application/dash+xml"
                out = out_text.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", out_ct)
                self.send_header("Content-Length", str(len(out)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Pragma", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                if not head_only:
                    self.wfile.write(out)
            else:
                try:
                    self.send_response(status)
                    for name in _FORWARD_RESPONSE_HEADERS:
                        val = resp.headers.get(name)
                        if val:
                            self.send_header(name, val)
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if not head_only:
                        if first:
                            self.wfile.write(first)
                        while True:
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception:
            try:
                self._send_simple(502, "gateway streaming failed", head_only)
            except Exception:
                pass
        finally:
            try:
                resp.close()
            except Exception:
                pass


class _ThreadedHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class SafeStreamGateway:
    """N_m3u8DL-RE 本地安全转发网关（上下文管理器）。"""

    def __init__(self, original_url, headers=None, proxy="", timeout=30.0):
        self._state = _GatewayState(original_url, headers=headers, proxy=proxy, timeout=timeout)
        self._server = None
        self._thread = None
        self.local_url = ""

    def start(self):
        if self._server is not None:
            return self.local_url
        server = _ThreadedHTTPServer(("127.0.0.1", 0), _GatewayHandler)
        server.gateway_state = self._state
        self._state.port = int(server.server_address[1])
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05},
            name="vcg-safe-gateway", daemon=True)
        self._thread.start()
        self.local_url = self._state.local_url(self._state.original_url)
        return self.local_url

    def local_url_for(self, target_url):
        return self._state.local_url(target_url)

    def stop(self):
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        if thread is not None:
            try:
                thread.join(timeout=3.0)
            except Exception:
                pass

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.stop()
        return False