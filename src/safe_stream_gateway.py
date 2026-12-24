# -*- coding: utf-8 -*-
"""本地安全转发网关（v5.2.9 增强版修订4）。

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

import base64
import email.message
import html
import http.cookiejar
import http.server
import re
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
import zlib

try:
    import urllib3
except Exception:  # pragma: no cover
    urllib3 = None

import safe_headers
import ssrf_guard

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


def _decode_manifest_text(raw):
    """清单解码：支持 UTF-8/UTF-8 BOM/UTF-16 LE/BE（DASH 规范允许 UTF-16）。"""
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
    # 无 BOM 的 UTF-16 猜测：偶/奇字节存在大量 NUL
    sample = b[:512]
    if sample:
        even_nul = sample[0::2].count(0)
        odd_nul = sample[1::2].count(0)
        half = max(1, len(sample) // 2)
        try:
            if even_nul > half * 0.3 and odd_nul < half * 0.1:
                return b.decode("utf-16-be", "replace")
            if odd_nul > half * 0.3 and even_nul < half * 0.1:
                return b.decode("utf-16-le", "replace")
        except Exception:
            pass
    return b.decode("utf-8", "replace")


def _sniff_manifest_head(first_bytes):
    """把首块字节统一解码为文本，便于识别 BOM/UTF-16 清单。"""
    try:
        return _decode_manifest_text(first_bytes)[:8192]
    except Exception:
        return ""


_XML_DECL_RE = re.compile(r"^\s*<\?xml\b[^>]*\?>", re.IGNORECASE)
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
    return _GatewayState.manifest_kind(target_url, final_url, content_type, out[:8192])


class _GatewayRedirectHandler(urllib.request.HTTPRedirectHandler):
    """跨源/跨端口/降级重定向时剥离非白名单头。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # M1：逐跳重定向校验（网关线程无 contextvars，按非作用域规则至少阻断公网→内网）。
        old_url = getattr(req, "full_url", "") or ""
        try:
            ssrf_guard.assert_redirect_allowed(old_url, newurl)
        except ValueError:
            raise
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


class _StrictProxyHandler(urllib.request.ProxyHandler):
    """强制所有网关出口流量走上游代理，不受系统 NO_PROXY/no_proxy 环境变量影响。

    urllib 默认 ProxyHandler 会按环境变量 no_proxy 绕过代理直连；安全转发网关一旦
    配置了上游代理，绕过就意味着真实 IP/上游流量泄露，因此这里显式忽略 bypass。
    """

    def proxy_open(self, req, proxy, type):
        orig_type = req.type
        parse = getattr(urllib.request, "_parse_proxy", None)
        if parse is None:
            return super().proxy_open(req, proxy, type)
        proxy_type, user, password, hostport = parse(proxy)
        if proxy_type is None:
            proxy_type = orig_type
        if user and password:
            user_pass = "%s:%s" % (urllib.parse.unquote(user), urllib.parse.unquote(password))
            creds = base64.b64encode(user_pass.encode()).decode("ascii")
            req.add_header("Proxy-authorization", "Basic " + creds)
        hostport = urllib.parse.unquote(hostport)
        req.set_proxy(hostport, proxy_type)
        if orig_type == proxy_type or orig_type == "https":
            return None
        return self.parent.open(req, timeout=req.timeout)


class _PooledResponse:
    """urllib3 响应的轻量适配层：与 urllib 响应一样支持 status/headers/read/close/geturl。

    仅在有 Content-Length 且完整读完后把连接放回连接池；中途异常/提前关闭则关闭连接，
    绝不把半读连接复用给下一个分片。
    """

    def __init__(self, resp, final_url):
        self._resp = resp
        self._final_url = final_url
        self._released = False

    @property
    def status(self):
        return int(getattr(self._resp, "status", 0) or 0)

    @property
    def headers(self):
        return self._resp.headers

    def geturl(self):
        return self._final_url

    def read(self, amt=None):
        if self._released:
            return b""
        data = self._resp.read(amt, decode_content=False)
        if not data:
            self.release()
        return data

    def release(self):
        if self._released:
            return
        self._released = True
        try:
            self._resp.release_conn()
        except Exception:
            pass

    def close(self):
        if self._released:
            return
        self._released = True
        try:
            self._resp.close()
        except Exception:
            pass


class _UrllibResponseAdapter:
    """无 urllib3 环境下的 urllib 响应适配（保留兼容路径）。"""

    def __init__(self, resp):
        self._resp = resp

    @property
    def status(self):
        return int(getattr(self._resp, "status", None) or self._resp.getcode() or 0)

    @property
    def headers(self):
        return self._resp.headers

    def geturl(self):
        try:
            return self._resp.geturl()
        except Exception:
            return ""

    def read(self, amt=None):
        return self._resp.read() if amt is None else self._resp.read(amt)

    def release(self):
        pass

    def close(self):
        try:
            self._resp.close()
        except Exception:
            pass


class _OriginScopedCookieJar:
    """按完整 origin（scheme + host + port）隔离的上游 CookieJar。

    标准 ``http.cookiejar.CookieJar`` 只按域/path 匹配，不区分端口也不区分
    HTTP/HTTPS；在安全转发网关里这会破坏跨端口隔离边界：A 端口下发的 Cookie
    会被自动带到同主机 B 端口的上游请求（即使认证头已被裁剪）。这里为每个
    origin 维护独立 CookieJar，实现与请求头相同的同源（scheme+host+port）语义。
    """

    def __init__(self):
        self._jars = {}
        self._lock = threading.RLock()

    @staticmethod
    def _origin(url):
        try:
            parts = urllib.parse.urlsplit(str(url or ""))
            scheme = (parts.scheme or "http").lower()
            host = (parts.hostname or "").lower()
            port = parts.port
        except Exception:
            return ("", "", 0)
        if port is None:
            port = 443 if scheme == "https" else 80
        return (scheme, host, int(port))

    @staticmethod
    def _request_url(request):
        try:
            return request.get_full_url() or request.full_url or ""
        except Exception:
            return ""

    def _jar_for_url(self, url, create=False):
        key = self._origin(url)
        with self._lock:
            jar = self._jars.get(key)
            if jar is None and create:
                jar = http.cookiejar.CookieJar()
                self._jars[key] = jar
            return jar

    def add_cookie_header(self, request):
        jar = self._jar_for_url(self._request_url(request))
        if jar is not None:
            with self._lock:
                jar.add_cookie_header(request)

    def extract_cookies(self, response, request):
        jar = self._jar_for_url(self._request_url(request), create=True)
        with self._lock:
            jar.extract_cookies(response, request)

    def set_cookie_for_origin(self, cookie, origin_url):
        jar = self._jar_for_url(origin_url, create=True)
        with self._lock:
            jar.set_cookie(cookie)

    def clear(self):
        with self._lock:
            self._jars.clear()


class _GatewayState:
    def __init__(self, original_url, headers=None, proxy="", timeout=30.0, cookies=None,
                 cookie_origin="", entry_url=""):
        self.original_url = str(original_url or "").strip()
        self.entry_url = str(entry_url or "").strip() or self.original_url
        self.cookie_origin = str(cookie_origin or self.entry_url).strip()
        # 在 API/MCP 严格作用域内创建时，记录严格 SSRF 策略；网关工作线程本身不继承
        # contextvars，因此必须在状态里显式携带，拒绝公网清单把分片/变体指向内网。
        self._ssrf_strict = bool(ssrf_guard.is_active())
        self._ssrf_allow_private = bool(ssrf_guard.allow_private())
        self.full_headers = {}
        if isinstance(headers, dict):
            for k, v in headers.items():
                name = _clean(k)
                val = _clean(v)
                if name and val:
                    self.full_headers[name] = val
        self.proxy = str(proxy or "").strip()
        self._proxy_router = None
        self._proxy_release = None
        self._effective_proxy = ""
        self._pool = None
        if self.proxy:
            # D2/A2：统一走 proxy_transport；http/https 保留原地址（urllib3 自己处理凭据），
            # socks5/socks5h 经共享本地桥转成 http://127.0.0.1:<port>；其余协议显式拒绝。
            try:
                import proxy_transport
                self._effective_proxy, self._proxy_release = \
                    proxy_transport.acquire_upstream_http_proxy_url(self.proxy)
            except ValueError:
                # 安全要求：无法承担的代理协议必须明确失败，不能静默直连泄露真实 IP。
                raise ValueError("安全转发网关不支持该代理协议（仅支持 HTTP/HTTPS/SOCKS5 代理）")
        self.timeout = float(timeout or 30.0)
        self.token = secrets.token_urlsafe(24)
        self.port = 0
        self.cookie_jar = _OriginScopedCookieJar()
        self._cookie_lock = threading.RLock()
        self._manifests = {}
        self._url_manifests = {}
        self._manifest_lock = threading.Lock()
        self._load_cookies(cookies)
        self.opener = None
        self._init_pool()
        if self._pool is None:
            self.opener = self._build_opener()

    def _load_cookies(self, cookies):
        """预加载已捕获的上游 Cookie（requests cookie 字典），按入口/清单最终 origin 与 path 隔离。"""
        if not cookies:
            return
        try:
            items = cookies if isinstance(cookies, (list, tuple)) else [cookies]
            for c in items:
                if not isinstance(c, dict):
                    continue
                name = _clean(c.get("name"))
                value = str(c.get("value") if c.get("value") is not None else "")
                domain = _clean(c.get("domain"))
                if not name or not domain:
                    continue
                path = _clean(c.get("path")) or "/"
                secure = bool(c.get("secure"))
                try:
                    expires = int(c["expires"]) if c.get("expires") not in (None, "") else None
                except Exception:
                    expires = None
                ck = http.cookiejar.Cookie(
                    version=0, name=name, value=value, port=None, port_specified=False,
                    domain=domain, domain_specified=domain.startswith("."), domain_initial_dot=domain.startswith("."),
                    path=path, path_specified=True, secure=secure, expires=expires,
                    discard=expires is None, comment=None, comment_url=None, rest={}, rfc2109=False)
                try:
                    ck_origin = _clean(c.get("origin")) or self.cookie_origin
                    self.cookie_jar.set_cookie_for_origin(ck, ck_origin)
                except Exception:
                    continue
        except Exception:
            pass

    def _init_pool(self):
        """建立上游连接池（HTTP/1.1 keep-alive）。urllib3 不可用时退回 urllib 兜底。"""
        if urllib3 is None:
            return
        try:
            # F-06：严格模式下连接必须固定到校验时解析的公网 IP，防 DNS 重绑定。
            try:
                ssrf_guard.install_urllib3_pin_hook()
            except Exception:
                pass
            if self._effective_proxy:
                u = urllib.parse.urlsplit(self._effective_proxy)
                scheme = (u.scheme or "http").lower()
                host = u.hostname or ""
                host_txt = "[%s]" % host if ":" in host else host
                port = int(u.port or (443 if scheme == "https" else 80))
                proxy_url = "%s://%s:%d" % (scheme, host_txt, port)
                proxy_headers = None
                if u.username is not None:
                    user = urllib.parse.unquote(u.username or "")
                    pwd = urllib.parse.unquote(u.password or "")
                    proxy_headers = urllib3.make_headers(proxy_basic_auth="%s:%s" % (user, pwd))
                self._pool = urllib3.ProxyManager(
                    proxy_url, proxy_headers=proxy_headers,
                    num_pools=16, maxsize=24, block=False)
            else:
                self._pool = urllib3.PoolManager(num_pools=16, maxsize=24, block=False)
        except Exception:
            self._pool = None

    def _extract_response_cookies(self, request_url, headers):
        """把上游响应里的 Set-Cookie 写进对应 origin 的 CookieJar（短锁，不包网络请求）。"""
        try:
            if headers is None:
                return
            if hasattr(headers, "getlist"):
                vals = headers.getlist("Set-Cookie") or []
            elif hasattr(headers, "get_all"):
                vals = headers.get_all("Set-Cookie") or []
            else:
                one = headers.get("Set-Cookie")
                vals = [one] if one else []
            vals = [str(v) for v in vals if v]
            if not vals:
                return
            msg = email.message.Message()
            for v in vals:
                msg.add_header("Set-Cookie", v)
            class _RespShim:
                def info(self_inner):
                    return msg
            req = urllib.request.Request(request_url)
            with self._cookie_lock:
                self.cookie_jar.extract_cookies(_RespShim(), req)
        except Exception:
            pass

    def _assert_target_allowed(self, target_url):
        if self._ssrf_strict:
            err = ssrf_guard.url_error(target_url, allow_private=self._ssrf_allow_private,
                                       strict_dns=True)
            if err:
                raise ValueError("gateway target blocked: " + err)
        else:
            ssrf_guard.assert_url_allowed(target_url)

    def _assert_redirect_allowed(self, old_url, new_url):
        if self._ssrf_strict:
            err = ssrf_guard.url_error(new_url, allow_private=self._ssrf_allow_private,
                                       strict_dns=True)
            if err:
                raise ValueError("gateway redirect blocked: " + err)
        else:
            ssrf_guard.assert_redirect_allowed(old_url, new_url)

    def open_upstream(self, method, target_url, range_header=""):
        """经连接池访问上游；严格模式下在 DNS 固定上下文内完成校验与建连。"""
        if self._ssrf_strict:
            with ssrf_guard.pin_scope():
                return self._open_upstream_inner(method, target_url, range_header)
        return self._open_upstream_inner(method, target_url, range_header)

    def _open_upstream_inner(self, method, target_url, range_header=""):
        """经连接池访问上游（手动逐跳重定向 + Cookie 提取 + 头裁剪），返回响应适配器。

        锁只保护 CookieJar 读写，不包 DNS/TCP/TLS/TTFB；并发分片可同时建连并复用
        HTTP/1.1 keep-alive 连接。重定向最多 10 跳，跨源裁剪由 upstream_headers 负责。
        """
        method = str(method or "GET").upper()
        self._assert_target_allowed(target_url)
        if self._pool is not None:
            cur = str(target_url or "")
            for _hop in range(10):
                headers = self.upstream_headers(cur, range_header)
                try:
                    resp = self._pool.request(
                        method, cur, headers=headers, preload_content=False, redirect=False,
                        retries=False,
                        timeout=urllib3.Timeout(connect=self.timeout, read=self.timeout))
                except urllib3.exceptions.InvalidHeader:
                    # 个别源站 HEAD 会同时回 Content-Length: 0 和真实长度，urllib3
                    # 严格校验拒绝；这类边缘响应退回 urllib 兼容路径，避免误伤播放器探测。
                    return self._open_with_urllib(method, cur, range_header)
                self._extract_response_cookies(cur, resp.headers)
                status = int(getattr(resp, "status", 0) or 0)
                loc = None
                if status in (301, 302, 303, 307, 308):
                    try:
                        loc = resp.headers.get("Location") or resp.headers.get("location")
                    except Exception:
                        loc = None
                if loc:
                    try:
                        resp.close()
                    except Exception:
                        pass
                    nxt = urllib.parse.urljoin(cur, _clean(loc))
                    if not nxt.lower().startswith(("http://", "https://")):
                        raise RuntimeError("unsupported redirect target")
                    self._assert_redirect_allowed(cur, nxt)
                    cur = nxt
                    if status == 303:
                        method = "GET"
                    continue
                return _PooledResponse(resp, cur)
            raise RuntimeError("too many redirects")
        # urllib 兜底路径（无 urllib3 时）：HTTPCookieProcessor 自己处理 Cookie
        return self._open_with_urllib(method, target_url, range_header)

    def _open_with_urllib(self, method, target_url, range_header=""):
        if self.opener is None:
            self.opener = self._build_opener()
        self._assert_target_allowed(target_url)
        req = urllib.request.Request(
            target_url, headers=self.upstream_headers(target_url, range_header), method=method)
        try:
            resp = self.opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            resp = e
        return _UrllibResponseAdapter(resp)

    def _build_opener(self):
        eff = str(getattr(self, "_effective_proxy", self.proxy) or "")
        # R2：禁止异常时回退直连代理，否则会绕过已配置上游代理暴露真实 IP。
        import proxy_transport
        return proxy_transport.build_opener(
            eff, cookie_jar=self.cookie_jar, handlers=[_GatewayRedirectHandler()],
            strict=True, use_bridge=False)

    def close(self):
        router = getattr(self, "_proxy_router", None)
        self._proxy_router = None
        if router is not None:
            try:
                router.close()
            except Exception:
                pass
        pool = getattr(self, "_pool", None)
        self._pool = None
        if pool is not None:
            try:
                pool.clear()
            except Exception:
                pass
        release = getattr(self, "_proxy_release", None)
        self._proxy_release = None
        if release is not None:
            try:
                release()
            except Exception:
                pass

    @staticmethod
    def _manifest_url_key(url):
        s = str(url or "").strip()
        if not s:
            return ""
        try:
            p = urllib.parse.urlsplit(s)
            return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, p.query, ""))
        except Exception:
            return s.split("#", 1)[0]

    def register_manifest(self, text, base_url, kind="", target_url="",
                          refreshable=False, alias_urls=None, refresh_url=""):
        """把已捕获的清单正文登记为本地网关虚拟清单，返回可供 NMRE 访问的本地地址。

        target_url/alias_urls 建立「上游 URL → 虚拟清单」映射，使 NMRE 请求清单内
        的变体地址时直接命中缓存快照（M3/F-05），不再二次请求一次性签名地址。
        refreshable=True 且首次虚拟响应已交付后，后续刷新请求回源 refresh_url，
        保证真实直播能持续刷新最新分片列表。
        """
        k = str(kind or "").strip().lower()
        if k not in ("hls", "dash"):
            try:
                k = self.manifest_kind(base_url, base_url, "",
                                       str(text or "").encode("utf-8", "replace"))
            except Exception:
                k = ""
        if k not in ("hls", "dash"):
            raise ValueError("无法识别清单类型")
        ext = ".m3u8" if k == "hls" else ".mpd"
        mid = secrets.token_urlsafe(12) + ext
        clean_text = str(text or "").lstrip("\ufeff \t\r\n\x00")
        base = str(base_url or self.entry_url or self.original_url)
        tgt = str(target_url or "").strip()
        ref = str(refresh_url or tgt or base).strip()
        aliases = []
        for raw in [tgt] + list(alias_urls or []):
            key = self._manifest_url_key(raw)
            if key and key not in aliases:
                aliases.append(key)
        item = {
            "text": clean_text, "base_url": base, "kind": k,
            "target_url": tgt, "refresh_url": ref if refreshable else "",
            "refreshable": bool(refreshable), "consumed": False,
        }
        with self._manifest_lock:
            self._manifests[mid] = item
            for key in aliases:
                self._url_manifests[key] = mid
        return "%s/%s/m/%s" % (self.local_origin, self.token, mid)

    def lookup_manifest(self, mid):
        with self._manifest_lock:
            item = self._manifests.get(str(mid or ""))
            return dict(item) if item is not None else None

    def claim_manifest(self, mid):
        """领取一次虚拟清单响应；直播清单首次交付后后续请求转回源刷新。"""
        with self._manifest_lock:
            item = self._manifests.get(str(mid or ""))
            if item is None:
                return None
            item = dict(item)
            if item.get("refreshable") and item.get("consumed"):
                item["serve_virtual"] = False
                return item
            if item.get("refreshable"):
                stored = self._manifests.get(str(mid))
                if stored is not None:
                    stored["consumed"] = True
            item["serve_virtual"] = True
            return item

    def lookup_url_manifest(self, target_url):
        key = self._manifest_url_key(target_url)
        if not key:
            return ""
        with self._manifest_lock:
            return self._url_manifests.get(key) or ""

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
        # M3/F-05：已登记虚拟清单（如探测阶段捕获的变体清单）直接映射到 /m/<mid>。
        mapped_mid = self.lookup_url_manifest(s)
        if mapped_mid:
            return "%s/%s/m/%s" % (self.local_origin, self.token, mapped_mid)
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
        # C1：保留 EXT-X-DEFINE 的 {$var} 字面量（{}/$ 不做百分号转义），否则 NMRE 变量替换失效
        path = urllib.parse.quote(path, safe="/%:@!$&'()*+,;=-._~{}")
        query = urllib.parse.quote(u.query or "", safe="=&%:@!$'()*+,;/?-._~{}")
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
        # E1 Cookie 回归：CookieJar 只向上游目标域/path 注入 Cookie，不暴露 Set-Cookie 给本地 NMRE。
        # 与原始 Cookie 头（同源才保留）按名合并，服务端新下发值覆盖同名旧值。
        try:
            with self._cookie_lock:
                dummy = urllib.request.Request(target_url)
                self.cookie_jar.add_cookie_header(dummy)
                jar_cookie = dummy.get_header("Cookie") or dummy.unredirected_hdrs.get("Cookie") or ""
        except Exception:
            jar_cookie = ""
        if jar_cookie:
            ck_key = next((k for k in hdr if safe_headers.header_name(k) == "cookie"), None)
            existing = hdr.get(ck_key, "") if ck_key else ""
            merged = _merge_cookie_headers(existing, jar_cookie)
            if ck_key:
                hdr[ck_key] = merged
            else:
                hdr["Cookie"] = merged
        return hdr

    @staticmethod
    def manifest_kind(target_url, final_url, content_type, first_bytes):
        """M4：只按正文确认清单类型，不再仅凭 Content-Type/URL 后缀误改写普通响应。"""
        head = first_bytes[:8192] if first_bytes else b""
        try:
            text_head = _decode_manifest_text(head).lstrip("\ufeff \t\r\n\x00").lower()
        except Exception:
            text_head = ""
        if text_head.startswith("#extm3u"):
            return "hls"
        if "<mpd" in text_head[:4096] or (text_head.startswith("<?xml") and "<mpd" in text_head[:4096]):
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
    protocol_version = "HTTP/1.1"
    server_version = "VCG-SafeGateway"
    # R3：单连接读写超时，防止慢速/僵死客户端长期占住网关线程。
    timeout = 30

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
            self.end_headers()
            if not head_only:
                self.wfile.write(body)
        except Exception:
            pass

    _HOP_BY_HOP_RESPONSE = frozenset((
        "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
        "te", "trailer", "trailers", "transfer-encoding", "upgrade",
        # send_response 会自动补 Server/Date，避免重复头
        "server", "date",
        # E1 既有安全设计：Cookie 只由网关内部 CookieJar 按 origin 管理，绝不暴露给本地客户端
        "set-cookie", "set-cookie2",
    ))

    def _forward_upstream_headers(self, resp):
        """M4：原样透传上游端到端响应头（含自定义头/WWW-Authenticate）；Cookie 由内部 Jar 管理不暴露。"""
        try:
            items = list(resp.headers.items())
        except Exception:
            items = []
        for name, val in items:
            try:
                low = str(name or "").strip().lower()
            except Exception:
                continue
            if not low or low in self._HOP_BY_HOP_RESPONSE:
                continue
            try:
                self.send_header(str(name), str(val))
            except Exception:
                pass

    def _send_manifest(self, out_ct, out, head_only=False, status=200):
        self.send_response(int(status or 200))
        self.send_header("Content-Type", out_ct)
        self.send_header("Content-Length", str(len(out)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Pragma", "no-cache")
        self.end_headers()
        if not head_only:
            self.wfile.write(out)

    def _serve(self, head_only=False):
        state = getattr(self.server, "gateway_state", None)
        if state is None:
            self._send_simple(500, "gateway state missing", head_only)
            return
        token_prefix = "/%s/" % state.token
        raw_path = str(self.path or "")
        if not raw_path.startswith(token_prefix):
            self._send_simple(404, "not found", head_only)
            return
        # 虚拟清单：已捕获的一次性签名/响应复用清单，不再回源请求清单本身；
        # 直播清单首次虚拟响应已交付后，后续刷新请求回源 refresh_url 获取新分片。
        m_prefix = "/%s/m/" % state.token
        if raw_path.startswith(m_prefix):
            mid = raw_path[len(m_prefix):].split("?", 1)[0]
            item = state.claim_manifest(mid)
            if not item:
                self._send_simple(404, "manifest not found", head_only)
                return
            if item.get("serve_virtual"):
                text = item.get("text") or ""
                base_url = item.get("base_url") or ""
                kind = item.get("kind") or ""
                try:
                    if kind == "hls":
                        out_text = state.rewrite_hls(text, base_url)
                        out_ct = "application/vnd.apple.mpegurl"
                    else:
                        out_text = state.rewrite_dash(text, base_url)
                        out_ct = "application/dash+xml"
                    self._send_manifest(out_ct, _normalize_manifest_encoding(out_text).encode("utf-8"), head_only)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                except Exception:
                    try:
                        self._send_simple(502, "manifest rewrite failed", head_only)
                    except Exception:
                        pass
                return
            refresh_url = item.get("refresh_url") or ""
            if not refresh_url:
                self._send_simple(404, "manifest refresh unavailable", head_only)
                return
            self._serve_remote(state, refresh_url, head_only)
            return
        target = state.parse_local_path(self.path)
        if not target:
            self._send_simple(400, "bad gateway path", head_only)
            return
        self._serve_remote(state, target, head_only)

    def _serve_remote(self, state, target, head_only=False):
        incoming_range = ""
        try:
            incoming_range = self.headers.get("Range") or ""
        except Exception:
            incoming_range = ""
        method = "HEAD" if head_only else "GET"
        # A4：连接池请求 + 手动重定向；CookieJar 的读写锁只在 open_upstream 内部
        # 包住 Cookie 读写，不再包住 DNS/TCP/TLS/TTFB，多个分片可并发建连与复用连接。
        try:
            resp = state.open_upstream(method, target, incoming_range)
        except Exception as e:
            self._send_simple(502, "upstream fetch failed: %s" % type(e).__name__, head_only)
            return

        try:
            status = int(getattr(resp, "status", 0) or 0)
            if status <= 0:
                self._send_simple(502, "upstream returned no status", head_only)
                return
            if head_only:
                # HEAD 原样转发给上游，不读取正文，避免预读 64KB 造成流量/阻塞
                try:
                    self.send_response(status)
                    self._forward_upstream_headers(resp)
                    self.end_headers()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                return
            ctype = str(resp.headers.get("Content-Type") or "")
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
            if kind:
                if declared_clen is not None and declared_clen > _MAX_MANIFEST_BYTES:
                    self._send_simple(502, "manifest too large", head_only)
                    return
                chunks = [first]
                total = len(first)
                too_large = False
                read_error = False
                while total < _MAX_MANIFEST_BYTES:
                    try:
                        chunk = resp.read(min(65536, _MAX_MANIFEST_BYTES - total))
                    except Exception:
                        read_error = True
                        break
                    if not chunk:
                        break
                    chunks.append(chunk)
                    total += len(chunk)
                if total >= _MAX_MANIFEST_BYTES:
                    try:
                        if resp.read(1):
                            too_large = True
                    except Exception:
                        read_error = True
                if too_large or read_error or (declared_clen is not None and total < declared_clen):
                    self._send_simple(502, "manifest incomplete or too large", head_only)
                    return
                raw_body = b"".join(chunks)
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
                out = out_text.encode("utf-8")
                try:
                    self._send_manifest(out_ct, out, head_only=False, status=status)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
            else:
                clen = declared_clen
                no_body = status in (204, 304)
                try:
                    self.send_response(status)
                    self._forward_upstream_headers(resp)
                    if no_body:
                        pass
                    elif clen is None:
                        # 上游未给长度（chunked/EOF 流）：用关闭连接界定响应体
                        self.send_header("Connection", "close")
                        self.close_connection = True
                    self.end_headers()
                    if no_body:
                        return
                    sent = 0
                    if first:
                        self.wfile.write(first)
                        sent += len(first)
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        sent += len(chunk)
                    if clen is not None and sent != clen:
                        # 上游给的 Content-Length 与实际读到的不一致（常见于 206 被截断）：
                        # 不能把不完整连接留在池里，也不能复用本地 keep-alive。
                        self.close_connection = True
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    self.close_connection = True
                except Exception:
                    self.close_connection = True
                    if not self.wfile.closed:
                        try:
                            self.wfile.flush()
                        except Exception:
                            pass
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception:
            try:
                if not getattr(self, "_headers_buffer", None):
                    self._send_simple(502, "gateway streaming failed", head_only)
            except Exception:
                pass
            self.close_connection = True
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

    def __init__(self, original_url, headers=None, proxy="", timeout=30.0, cookies=None,
                 cookie_origin="", entry_url=""):
        self._state = _GatewayState(original_url, headers=headers, proxy=proxy, timeout=timeout,
                                    cookies=cookies, cookie_origin=cookie_origin,
                                    entry_url=entry_url)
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
        self.local_url = self._state.local_url(self._state.entry_url)
        return self.local_url

    def local_url_for(self, target_url):
        return self._state.local_url(target_url)

    def register_manifest(self, text, base_url, kind="", **kwargs):
        return self._state.register_manifest(text, base_url, kind=kind, **kwargs)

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
        try:
            self._state.close()
        except Exception:
            pass

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.stop()
        return False