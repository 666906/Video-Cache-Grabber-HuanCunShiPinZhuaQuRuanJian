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

import threading
import urllib.parse
import urllib.request

SUPPORTED_PROXY_SCHEMES = ("http", "https", "socks5", "socks5h")
_ALIAS_SCHEMES = {"socks": "socks5"}

_BRIDGES = {}
_BRIDGES_LOCK = threading.Lock()


def _canonical_proxy_url(proxy):
    s = str(proxy or "").strip()
    if not s:
        return ""
    if "://" not in s:
        s = "http://" + s
    try:
        u = urllib.parse.urlsplit(s)
    except Exception:
        raise ValueError("上游代理地址无效：%s" % (str(proxy)[:120],))
    scheme = (u.scheme or "").lower()
    scheme = _ALIAS_SCHEMES.get(scheme, scheme)
    if scheme not in SUPPORTED_PROXY_SCHEMES:
        raise ValueError("不支持的上游代理协议：%s（仅支持 http/https/socks5/socks5h）" % (scheme or "空",))
    host = (u.hostname or "").strip()
    if not host:
        raise ValueError("上游代理地址无效：%s" % (str(proxy)[:120],))
    try:
        port = int(u.port or (443 if scheme == "https" else (1080 if scheme.startswith("socks") else 80)))
    except Exception:
        raise ValueError("上游代理端口无效：%s" % (str(proxy)[:120],))
    if not (1 <= port <= 65535):
        raise ValueError("上游代理端口无效：%s" % (str(proxy)[:120],))
    user = urllib.parse.unquote(u.username or "")
    pwd = urllib.parse.unquote(u.password or "")
    host_txt = "[%s]" % host if ":" in host else host
    if user or pwd:
        auth = urllib.parse.quote(user, safe="")
        if u.password is not None:
            auth += ":" + urllib.parse.quote(pwd, safe="")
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


def _bridge_for(canon):
    with _BRIDGES_LOCK:
        entry = _BRIDGES.get(canon)
        if entry is not None:
            return entry
    # 启动本地分流器（恒走上游、失败不直连）。启动期间不持锁，避免阻塞其它请求。
    from proxy_router import start_proxy_router
    router = start_proxy_router(canon, lambda _host: True, fallback_direct=False)
    with _BRIDGES_LOCK:
        entry = _BRIDGES.get(canon)
        if entry is not None:
            try:
                router.close()
            except Exception:
                pass
            return entry
        entry = (router, router.url)
        _BRIDGES[canon] = entry
        return entry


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
    if scheme in ("http", "https") and "@" not in canon.split("://", 1)[1]:
        return canon
    return child_proxy_url(canon)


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
        if user and password:
            import base64
            user_pass = "%s:%s" % (urllib.parse.unquote(user), urllib.parse.unquote(password))
            creds = base64.b64encode(user_pass.encode("utf-8")).decode("ascii")
            req.add_header("Proxy-authorization", "Basic " + creds)
        hostport = urllib.parse.unquote(hostport)
        req.set_proxy(hostport, proxy_type)
        if orig_type == proxy_type or orig_type == "https":
            return None
        return self.parent.open(req, timeout=req.timeout)


def make_proxy_handler(proxy="", strict=True, use_bridge=True):
    """构造 urllib 的 ProxyHandler；空代理时显式禁用环境代理。"""
    if not str(proxy or "").strip():
        return (StrictProxyHandler if strict else urllib.request.ProxyHandler)({})
    resolved = child_proxy_url(proxy) if use_bridge else upstream_http_proxy_url(proxy)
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
    return urllib.request.build_opener(*items)


def close_all_bridges():
    """关闭全部共享本地桥（测试清理/进程退出用）。"""
    with _BRIDGES_LOCK:
        items = list(_BRIDGES.values())
        _BRIDGES.clear()
    for router, _url in items:
        try:
            router.close()
        except Exception:
            pass