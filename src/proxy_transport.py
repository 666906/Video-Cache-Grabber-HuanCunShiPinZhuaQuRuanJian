# -*- coding: utf-8 -*-
"""统一出站代理工厂（v5.2.9 增强版修订6）。

全软件的出站代理从这里统一落地，避免各通道各自判断协议、把 socks5 直接交给
只认识 HTTP 代理的 urllib，或把含账号密码的代理地址明文放进子进程命令行：

* ``http:// / https:// / socks5:// / socks5h:// / socks://`` 上游：全部通过共享的
  本地 ``ProxyRouter``（仅监听 127.0.0.1、随机端口、恒走上游、失败不直连）转成一个
  无凭据的本地 HTTP 代理地址；urllib / yt-dlp / N_m3u8DL-RE / mitmproxy 只看到
  ``http://127.0.0.1:<port>``，账号密码不进 argv；
* 其他协议（socks4、ftp 等）一律抛 ``ValueError("不支持的上游代理协议…")``，绝不
  静默退回直连；
* 无上游时显式 ``ProxyHandler({})``，屏蔽系统/环境代理，保持原有“显式代理策略”。

注意：本地桥按规范化后的代理地址（含凭据）做进程内缓存，桥对象随进程退出结束；
不要把它写入磁盘或日志。
"""
from __future__ import annotations

from collections import OrderedDict
import contextlib
import contextvars
import http.client
import threading
import urllib.parse
import urllib.request

import proxy_policy
import ssrf_guard

SUPPORTED_PROXY_SCHEMES = ("http", "https", "socks5", "socks5h")
_ALIAS_SCHEMES = {"socks": "socks5"}

# R5 / P2-02：进程级桥缓存有界 LRU，避免长驻 GUI 反复切换代理/轮换密码不断累积线程与端口。
# 关键约束：
#   · 引用计数按“桥实例（id(router)）”统计，不按规范化代理 key 统计；同一 key 新建桥不会
#     覆盖旧退休桥的释放逻辑；
#   · LRU 淘汰只允许淘汰 引用=0 且 active_connections()=0 的桥；还有活跃连接时跳过本次
#     淘汰（允许暂时超过上限），避免切换/并发布局把正在传输的隧道关闭；
#   · 仍被引用但需要让位的桥按实例放入 _RETIRED_BRIDGES，等最后一个 release 且没有活跃
#     连接后再关闭；close_idle_bridges 也会回收已无引用的退休桥。
_BRIDGES = OrderedDict()          # canon -> (router, url)
_BRIDGES_LOCK = threading.Lock()
_BRIDGES_MAX = 8
_BRIDGE_REFS = {}                 # id(router) -> refcount
_RETIRED_BRIDGES = OrderedDict()  # id(router) -> (router, url)
_STRICT_EGRESS_URL = contextvars.ContextVar("vcg_strict_egress_url", default="")


def _router_refs(router):
    return int(_BRIDGE_REFS.get(id(router)) or 0)


def _inc_router_ref(router):
    rid = id(router)
    _BRIDGE_REFS[rid] = int(_BRIDGE_REFS.get(rid) or 0) + 1


def _router_active(router):
    try:
        return int(router.active_connections() or 0) > 0
    except Exception:
        return False


def _trim_bridges_locked(protect_key=None):
    """在持有 _BRIDGES_LOCK 时裁剪 LRU；返回需要在锁外 close 的 entry 列表。

    len 超过上限时：
      · 引用计数 > 0 的桥可从活跃表移入退休表（不关闭，等最后一个 release）；
      · 引用=0 且 active_connections=0 的桥可立即移出关闭；
      · 引用=0 但仍有活跃连接的桥必须跳过，绝不淘汰；找不到可淘汰项时保留超额。
    """
    to_close = []
    while len(_BRIDGES) > _BRIDGES_MAX:
        chosen_key = None
        chosen_kind = ""
        for key, entry in list(_BRIDGES.items()):
            if protect_key is not None and key == protect_key:
                continue
            router = entry[0]
            if _router_refs(router) > 0:
                chosen_key, chosen_kind = key, "retire"
                break
            if not _router_active(router):
                chosen_key, chosen_kind = key, "close"
                break
        if chosen_key is None:
            break
        entry = _BRIDGES.pop(chosen_key)
        if chosen_kind == "retire":
            _RETIRED_BRIDGES[id(entry[0])] = entry
        else:
            to_close.append(entry)
    # 顺手回收已无引用且无活跃连接的退休桥（按实例管理，避免 key 覆盖导致泄漏）
    for rid, entry in list(_RETIRED_BRIDGES.items()):
        router = entry[0]
        if _router_refs(router) > 0:
            continue
        if _router_active(router):
            continue
        _RETIRED_BRIDGES.pop(rid, None)
        to_close.append(entry)
    return to_close


def _redact_proxy(proxy):
    try:
        return proxy_policy.redact_proxy_url(proxy)
    except Exception:
        return "<proxy>"


def _canonical_proxy_url(proxy):
    s = str(proxy or "").strip()
    if not s:
        return ""
    if "://" not in s:
        s = "http://" + s
    try:
        u = urllib.parse.urlsplit(s)
    except Exception:
        raise ValueError("上游代理地址无效：%s" % (_redact_proxy(proxy),))
    scheme = (u.scheme or "").lower()
    scheme = _ALIAS_SCHEMES.get(scheme, scheme)
    if scheme not in SUPPORTED_PROXY_SCHEMES:
        raise ValueError("不支持的上游代理协议：%s（仅支持 http/https/socks5/socks5h）" % (scheme or "空",))
    host = (u.hostname or "").strip()
    if not host:
        raise ValueError("上游代理地址无效：%s" % (_redact_proxy(proxy),))
    try:
        port = int(u.port or (443 if scheme == "https" else (1080 if scheme.startswith("socks") else 80)))
    except Exception:
        raise ValueError("上游代理端口无效：%s" % (_redact_proxy(proxy),))
    if not (1 <= port <= 65535):
        raise ValueError("上游代理端口无效：%s" % (_redact_proxy(proxy),))
    user = urllib.parse.unquote(u.username or "")
    pwd = urllib.parse.unquote(u.password or "")
    host_txt = "[%s]" % host if ":" in host else host
    # R5：只要原 URL 带 userinfo（含仅用户名/空密码），规范化时统一保留冒号，
    # 与 urllib._parse_proxy、网关 urllib3 及本地桥的认证语义保持一致。
    if "@" in (u.netloc or "") or user or pwd:
        auth = (urllib.parse.quote(user, safe="") + ":" +
                urllib.parse.quote(pwd, safe=""))
        return "%s://%s@%s:%d" % (scheme, auth, host_txt, port)
    return "%s://%s:%d" % (scheme, host_txt, port)


def validated_proxy_url(proxy):
    """校验并规范化代理地址；空串返回空串，不支持/非法抛 ValueError。"""
    return _canonical_proxy_url(proxy)


def upstream_http_proxy_url(proxy):
    """给 urllib3 网关使用的上游代理：http(s) 保留原地址，socks 走本地共享桥。"""
    if not str(proxy or "").strip():
        return ""
    canon = _canonical_proxy_url(proxy)
    scheme = canon.split("://", 1)[0].lower()
    if scheme in ("http", "https"):
        return canon
    return _bridge_for(canon)[1]


def _ensure_bridge(canon, acquire=False):
    """获取或创建 canon 对应的本地桥；acquire=True 时同时增加该桥实例的引用计数。"""
    with _BRIDGES_LOCK:
        entry = _BRIDGES.get(canon)
        if entry is not None:
            _BRIDGES.move_to_end(canon)
            if acquire:
                _inc_router_ref(entry[0])
            return entry
    # 启动本地分流器（恒走上游、失败不直连）。启动期间不持锁，避免阻塞其它请求。
    try:
        from proxy_router import start_proxy_router
        router = start_proxy_router(canon, lambda _host: True, fallback_direct=False)
    except Exception:
        raise
    to_close = []
    with _BRIDGES_LOCK:
        entry = _BRIDGES.get(canon)
        if entry is not None:
            # 并发创建竞态：保留先进入缓存的实例，关闭新建实例；若本次需要引用则加在赢家上。
            _BRIDGES.move_to_end(canon)
            if acquire:
                _inc_router_ref(entry[0])
            to_close.append((router, getattr(router, "url", "")))
        else:
            entry = (router, router.url)
            _BRIDGES[canon] = entry
            if acquire:
                _inc_router_ref(router)
            to_close.extend(_trim_bridges_locked(canon))
    for _router, _url in to_close:
        try:
            _router.close()
        except Exception:
            pass
    return entry


def _bridge_for(canon):
    return _ensure_bridge(canon, acquire=False)


def _release_bridge_router(router):
    """释放一个桥实例的引用；被退休的桥在最后一个 ref 释放且无活跃连接时关闭。"""
    close_now = None
    with _BRIDGES_LOCK:
        rid = id(router)
        n = int(_BRIDGE_REFS.get(rid) or 0) - 1
        if n > 0:
            _BRIDGE_REFS[rid] = n
            return
        _BRIDGE_REFS.pop(rid, None)
        retired = _RETIRED_BRIDGES.get(rid)
        if retired is not None and not _router_active(router):
            _RETIRED_BRIDGES.pop(rid, None)
            close_now = retired
    if close_now is not None:
        try:
            close_now[0].close()
        except Exception:
            pass


def acquire_bridge(proxy):
    """获取一个带引用计数的本地桥，返回 ``(proxy_url, release_callable)``。

    调用方在不再使用该桥（网关/下载/子进程结束）时调用 release；被 LRU 淘汰但仍被持有
    的桥会等到 release 后才真正 close，避免活跃传输被代理轮换打断。
    """
    if not str(proxy or "").strip():
        return "", (lambda: None)
    canon = _canonical_proxy_url(proxy)
    entry = _ensure_bridge(canon, acquire=True)
    router = entry[0]
    released = [False]

    def _release():
        if released[0]:
            return
        released[0] = True
        _release_bridge_router(router)

    return str(entry[1]), _release


@contextlib.contextmanager
def hold_proxy_bridge(proxy):
    """在 with 块生命周期内持有代理桥引用（供下载/子进程调用方使用）。

    对无认证 HTTP 上游是无操作；对带凭据/SOCKS/HTTPS 上游会创建并引用本地桥，
    块期间 LRU 淘汰与 close_idle_bridges 都不会关闭该桥。
    """
    _url, release = acquire_subprocess_proxy_url(proxy)
    try:
        yield _url
    finally:
        try:
            release()
        except Exception:
            pass


def acquire_upstream_http_proxy_url(proxy):
    """网关池专用：返回 ``(upstream_proxy_url, release_callable)``。"""
    if not str(proxy or "").strip():
        return "", (lambda: None)
    canon = _canonical_proxy_url(proxy)
    scheme = canon.split("://", 1)[0].lower()
    if scheme in ("http", "https"):
        return canon, (lambda: None)
    return acquire_bridge(canon)


def child_proxy_url(proxy):
    """返回无凭据的本地 HTTP 桥地址（供需要强制隐藏凭据/统一协议的子进程使用）。"""
    if not str(proxy or "").strip():
        return ""
    canon = _canonical_proxy_url(proxy)
    return _bridge_for(canon)[1]


def subprocess_proxy_url(proxy):
    """子进程命令行用代理地址：普通无认证 HTTP(S) 保持原地址；带凭据或 SOCKS 走本地桥。

    保留无认证 HTTP 原地址兼容既有测试/日志；只要 user:pass@ 出现或协议不是
    http/https，就一律替换为 127.0.0.1 随机端口桥，argv 中不出现任何凭据。
    """
    if not str(proxy or "").strip():
        return ""
    canon = _canonical_proxy_url(proxy)
    scheme = canon.split("://", 1)[0].lower()
    authority = canon.split("://", 1)[1]
    # R1：只有“无认证的 http:// 上游”可以原样交给外部子进程；https:// 上游在
    # CPython urllib 中会以明文 CONNECT/错把代理自身当目标，必须改走本地桥。
    if scheme == "http" and "@" not in authority:
        return canon
    return child_proxy_url(canon)


def acquire_subprocess_proxy_url(proxy):
    """P2-02：获取子进程使用的代理地址并持有对应桥引用，返回 ``(url, release)``。

    子进程（yt-dlp/ffmpeg/N_m3u8DL-RE 等）整个生命周期内调用方持有 release，LRU 淘汰
    与 close_idle_bridges 都不会关闭它正在使用的本地桥。
    """
    if not str(proxy or "").strip():
        return "", (lambda: None)
    canon = _canonical_proxy_url(proxy)
    scheme = canon.split("://", 1)[0].lower()
    authority = canon.split("://", 1)[1]
    if scheme == "http" and "@" not in authority:
        return canon, (lambda: None)
    return acquire_bridge(canon)


@contextlib.contextmanager
def strict_egress_proxy(proxy=""):
    """启动临时严格 SSRF 出口代理，返回 ``http://127.0.0.1:<port>`` 给子进程 ``--proxy``。

    每个 CONNECT/HTTP 请求都会重新做 SSRF 校验并固定解析 IP（防 DNS 重绑定与 302
    跳转到内网）；上游代理配置经 acquire_subprocess_proxy_url 持有桥引用，退出时关闭
    临时代理并释放引用。
    """
    upstream_url, release_upstream = acquire_subprocess_proxy_url(proxy)
    router = None
    try:
        from proxy_router import start_proxy_router
        router = start_proxy_router(
            upstream_url, lambda _host: True, fallback_direct=False,
            strict_ssrf=True, allow_private=False)
        yield str(router.url)
    finally:
        if router is not None:
            try:
                router.close()
            except Exception:
                pass
        try:
            release_upstream()
        except Exception:
            pass


class StrictProxyHandler(urllib.request.ProxyHandler):
    """忽略 no_proxy 环境变量的 ProxyHandler：配置了上游就必须走上游。"""

    def proxy_open(self, req, proxy, type):
        orig_type = req.type
        parse = getattr(urllib.request, "_parse_proxy", None)
        if parse is None:
            return super().proxy_open(req, proxy, type)
        proxy_type, user, password, hostport = parse(proxy)
        if proxy_type is None:
            proxy_type = orig_type
        # urllib 内部会给 req.type 改成代理 scheme，这里保留原始目标 scheme
        req.type = orig_type
        if user is not None or password is not None:
            import base64
            user_pass = "%s:%s" % (urllib.parse.unquote(user or ""),
                                   urllib.parse.unquote(password or ""))
            creds = base64.b64encode(user_pass.encode("utf-8")).decode("ascii")
            req.add_header("Proxy-authorization", "Basic " + creds)
        hostport = urllib.parse.unquote(hostport)
        req.set_proxy(hostport, proxy_type)
        if orig_type == proxy_type or orig_type == "https":
            return None
        return self.parent.open(req, timeout=req.timeout)


class _PinnedConnectMixin:
    """连接前启用 ssrf_guard 的 DNS 固定表（无固定表时与原行为完全一致）。"""

    def connect(self):
        orig = self._create_connection
        self._create_connection = ssrf_guard.pin_create_connection
        try:
            super().connect()
        finally:
            self._create_connection = orig


class _PinnedHTTPConnection(_PinnedConnectMixin, http.client.HTTPConnection):
    pass


class _PinnedHTTPSConnection(_PinnedConnectMixin, http.client.HTTPSConnection):
    pass


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_PinnedHTTPConnection, req)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PinnedHTTPSConnection, req, context=self._context)


def make_proxy_handler(proxy="", strict=True, use_bridge=True):
    """构造 urllib 的 ProxyHandler；空代理时显式禁用环境代理。"""
    if not str(proxy or "").strip():
        return (StrictProxyHandler if strict else urllib.request.ProxyHandler)({})
    canon = _canonical_proxy_url(proxy)
    scheme = canon.split("://", 1)[0].lower()
    authority = canon.split("://", 1)[1]
    needs_bridge = scheme != "http" or "@" in authority
    # R1：https/socks/带凭据上游一律走本地桥（桥内支持 TLS 上游与 SOCKS5 握手），
    # 避免 urllib 对 https 代理的错误明文 CONNECT；仅无认证 http 保持直传兼容。
    resolved = child_proxy_url(canon) if (use_bridge or needs_bridge) else canon
    handler_cls = StrictProxyHandler if strict else urllib.request.ProxyHandler
    return handler_cls({"http": resolved, "https": resolved})


def build_opener(proxy="", cookie_jar=None, handlers=None, strict=True, use_bridge=False):
    """构造 urllib opener（所有通道共用）。

    cookie_jar：可选 http.cookiejar.CookieJar；handlers：额外的 urllib handler（重定向裁剪等）。
    非法代理协议在此直接抛 ValueError，绝不返回直连 opener。
    """
    items = [make_proxy_handler(proxy, strict=strict, use_bridge=use_bridge)]
    if cookie_jar is not None:
        try:
            items.insert(0, urllib.request.HTTPCookieProcessor(cookie_jar))
        except Exception:
            pass
    for h in handlers or ():
        if h is not None:
            items.append(h)
    # F-06：严格校验后的域名解析结果在本线程上下文固定，urllib 建连只连已校验 IP
    # （防校验后 DNS 重绑定到内网）；没有激活固定表时与默认 HTTP(S)Handler 等价。
    items.extend([_PinnedHTTPHandler(), _PinnedHTTPSHandler()])
    return urllib.request.build_opener(*items)


def close_idle_bridges():
    """关闭当前没有引用计数且没有活跃连接的共享桥/退休桥（代理配置切换时调用）。

    仍被网关/子进程等调用方持有（引用>0）或 active_connections()>0 的桥保持不变，
    等最后一个 release 或 close_all_bridges() 再关闭，避免切换设置时打断正在进行的下载。
    """
    idle = []
    with _BRIDGES_LOCK:
        for key in list(_BRIDGES.keys()):
            entry = _BRIDGES.get(key)
            router = entry[0]
            if _router_refs(router) > 0:
                continue
            if _router_active(router):
                continue  # 有正在转发的连接，保留到下次切换/退出再回收
            idle.append(_BRIDGES.pop(key))
        for rid in list(_RETIRED_BRIDGES.keys()):
            entry = _RETIRED_BRIDGES.get(rid)
            if entry is None:
                continue
            router = entry[0]
            if _router_refs(router) > 0:
                continue
            if _router_active(router):
                continue
            idle.append(_RETIRED_BRIDGES.pop(rid))
    for router, _url in idle:
        try:
            router.close()
        except Exception:
            pass

@contextlib.contextmanager
def strict_egress_context(proxy=""):
    """在严格 SSRF 执行期间（如持久化计划/API/MCP 下载）提供线程级严格出口代理。

    进入时启动一个临时本地严格代理并写入 ContextVar，下载主流程及其内部解析器/子进程
    统一以它为 ``--proxy`` / 上游代理；退出时关闭并释放上游桥引用。
    """
    with strict_egress_proxy(proxy) as url:
        tok = _STRICT_EGRESS_URL.set(str(url))
        try:
            yield str(url)
        finally:
            _STRICT_EGRESS_URL.reset(tok)


def current_strict_egress_url():
    try:
        return str(_STRICT_EGRESS_URL.get() or "")
    except Exception:
        return ""


def close_all_bridges():
    """关闭全部共享本地桥（测试清理/进程退出用）。"""
    with _BRIDGES_LOCK:
        items = list(_BRIDGES.values()) + list(_RETIRED_BRIDGES.values())
        _BRIDGES.clear()
        _RETIRED_BRIDGES.clear()
        _BRIDGE_REFS.clear()
    for router, _url in items:
        try:
            router.close()
        except Exception:
            pass
