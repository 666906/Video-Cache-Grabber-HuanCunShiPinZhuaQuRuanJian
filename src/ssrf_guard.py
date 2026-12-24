# -*- coding: utf-8 -*-
"""统一 SSRF 防护（API / MCP / 清单与重定向拉取共享）。

设计参考 OWASP SSRF Prevention Cheat Sheet：
  · 只允许 http/https，必须有主机名；
  · 拒绝 localhost / *.local / *.internal / *.lan / *.home.arpa 等内网名称；
  · 拒绝私网、回环、链路本地、多播、保留、未指定地址（含 IPv4-mapped IPv6）；
  · 域名解析失败必须按失败关闭处理（不能静默放行）；
  · 每次重定向都重新校验目标 URL 与 DNS 解析结果；
  · 通过 contextvars 在 API / MCP / 异步任务线程内传播严格模式（异步线程用
    contextvars.copy_context() 继承父上下文）。
"""
from __future__ import annotations

import contextlib
import contextvars
import ipaddress
import queue
import socket
import threading
import urllib.parse

# 域名解析硬超时：Python 的 socket.getaddrinfo() 没有 timeout 参数且不可取消
# （CPython issue #22889；asyncio 文档也明确提示默认线程池饱和会导致解析排队），
# 系统解析器在部分网络环境下可能阻塞数秒到数十秒。严格校验使用固定上限的
# 守护工作线程池等待结果，超时按失败关闭处理，避免 GUI 线程被同步 DNS 卡死。
DNS_TIMEOUT = 5.0
# 固定有界 DNS 工作线程上限；达到上限时严格校验直接失败关闭，绝不无限创建线程。
DNS_MAX_WORKERS = 8

_ACTIVE = contextvars.ContextVar("vcg_ssrf_active", default=False)
_ALLOW_PRIVATE = contextvars.ContextVar("vcg_ssrf_allow_private", default=False)
# 已通过校验的公网域名解析结果（host, port -> IP 列表）。严格作用域/网关请求内
# 建连时只连接这里固定的 IP，避免“校验时解析到公网、真正连接时 DNS 重绑定到内网”。
_PINS = contextvars.ContextVar("vcg_ssrf_pins", default=None)

_BLOCKED_SUFFIXES = (
    ".localhost", ".local", ".localdomain", ".internal", ".lan", ".home.arpa",
    ".intranet", ".corp", ".private",
)
_LOCAL_NAMES = ("localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback")


@contextlib.contextmanager
def scope(allow_private=False):
    """在 with 块内启用严格 SSRF 校验，并指定是否允许访问本机/内网地址。"""
    t1 = _ACTIVE.set(True)
    t2 = _ALLOW_PRIVATE.set(bool(allow_private))
    t3 = _PINS.set({})
    try:
        yield
    finally:
        _PINS.reset(t3)
        _ALLOW_PRIVATE.reset(t2)
        _ACTIVE.reset(t1)


@contextlib.contextmanager
def pin_scope():
    """启用一份新的 DNS 固定表（供网关工作线程在无 strict contextvar 时使用）。"""
    token = _PINS.set({})
    try:
        yield
    finally:
        _PINS.reset(token)


def pins_active():
    return _PINS.get() is not None


def _remember_pins(host, port, addrs):
    pins = _PINS.get()
    if pins is None:
        return
    key = (_strip_host(host), int(port))
    out = []
    for ip in addrs or []:
        txt = str(ip)
        if txt and txt not in out:
            out.append(txt)
    if out:
        pins[key] = out


def pinned_ips(host, port):
    """返回当前上下文内为此 (host, port) 校验并固定的 IP 列表（无则空）。"""
    pins = _PINS.get()
    if not pins:
        return []
    try:
        key = (_strip_host(host), int(port))
    except Exception:
        return []
    return list(pins.get(key) or ())


def pin_create_connection(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT,
                          source_address=None, **kwargs):
    """带 DNS 固定的 socket.create_connection 兼容封装。

    当前上下文没有固定 IP 时与原函数完全一致；有固定 IP 时只尝试校验时解析出的
    公网地址，绝不重新解析域名。
    """
    try:
        host, port = address[0], int(address[1])
    except Exception:
        return socket.create_connection(address, timeout, source_address, **kwargs)
    ips = pinned_ips(host, port)
    if not ips:
        return socket.create_connection(address, timeout, source_address, **kwargs)
    last_err = None
    for ip in ips:
        try:
            return socket.create_connection((ip, port), timeout, source_address, **kwargs)
        except OSError as e:
            last_err = e
    if last_err is not None:
        raise last_err
    return socket.create_connection(address, timeout, source_address, **kwargs)


_URLLIB3_HOOK_LOCK = __import__("threading").Lock()


def install_urllib3_pin_hook():
    """给 urllib3 的底层 create_connection 安装上下文感知的 DNS 固定包装。

    只在当前线程上下文存在 pin_scope() 固定表时替换连接 IP；其他线程/普通 GUI
    调用完全透传原函数，不改变任何既有行为。重复调用幂等。
    """
    with _URLLIB3_HOOK_LOCK:
        try:
            import urllib3.util.connection as u3conn
        except Exception:
            return False
        cur = getattr(u3conn, "create_connection", None)
        if cur is None or getattr(cur, "_vcg_pin_wrapper", False):
            return True
        orig = cur

        def _wrapped(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT,
                     source_address=None, **kwargs):
            try:
                host, port = address[0], int(address[1])
            except Exception:
                return orig(address, timeout, source_address=source_address, **kwargs)
            ips = pinned_ips(host, port)
            if not ips:
                return orig(address, timeout, source_address=source_address, **kwargs)
            last_err = None
            for ip in ips:
                try:
                    return orig((ip, port), timeout, source_address=source_address, **kwargs)
                except OSError as e:
                    last_err = e
            if last_err is not None:
                raise last_err
            return orig(address, timeout, source_address=source_address, **kwargs)

        _wrapped._vcg_pin_wrapper = True
        _wrapped._vcg_original = orig
        u3conn.create_connection = _wrapped
        return True


def is_active():
    return bool(_ACTIVE.get())


def allow_private():
    return bool(_ALLOW_PRIVATE.get())


def _strip_host(host):
    h = str(host or "").strip().lower().rstrip(".")
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    return h


# IPv6 过渡/映射前缀：低 32 位内嵌 IPv4，必须先解包再判定，不能只看 is_global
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
        return True


def _is_local_host_literal(host):
    h = _strip_host(host)
    if not h:
        return False
    if h in _LOCAL_NAMES or h.endswith(_BLOCKED_SUFFIXES):
        return True
    try:
        return _ip_blocked(ipaddress.ip_address(h.split("%", 1)[0]))
    except ValueError:
        return False


def _resolve_host(host, port):
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except Exception:
        return None
    out = []
    for info in infos or []:
        try:
            addr = str(info[4][0]).split("%", 1)[0]
            out.append(ipaddress.ip_address(addr))
        except Exception:
            continue
    return out


# ----------------------------------------------------------------------
# 有界 DNS 解析线程池（enhanced10 / P3-03）
#   · 后台守护线程最多 DNS_MAX_WORKERS 个，懒创建、长期复用，不会每次超时都新建；
#   · 同一 (host, port) 的在途解析自动合并，多个调用者等待同一个结果；
#   · 在途数达到上限时不再创建线程/排队，严格校验立即按失败关闭处理；
#   · 工作线程为 daemon，系统解析器卡死也不会阻塞进程正常退出。
# ----------------------------------------------------------------------
_DNS_LOCK = threading.Lock()
_DNS_QUEUE = queue.Queue()
_DNS_JOBS = {}       # (host, port) -> {"event", "addrs", "error", "done"}
_DNS_WORKERS = []    # 已创建的守护线程列表（上限 DNS_MAX_WORKERS）


def _dns_worker_loop():
    while True:
        try:
            item = _DNS_QUEUE.get()
        except Exception:
            continue
        if item is None:
            return
        key, host, port, job = item
        addrs = None
        error = None
        try:
            addrs = _resolve_host(host, port)
        except Exception as e:
            error = e
        with _DNS_LOCK:
            if _DNS_JOBS.get(key) is job:
                _DNS_JOBS.pop(key, None)
            job["addrs"] = addrs
            job["error"] = error
            job["done"] = True
            job["event"].set()


def _ensure_dns_workers_locked():
    """在 _DNS_LOCK 内按当前在途任务数懒补足守护线程，但永不超过上限。"""
    try:
        alive = [w for w in _DNS_WORKERS if getattr(w, "is_alive", lambda: False)()]
        if len(alive) != len(_DNS_WORKERS):
            _DNS_WORKERS[:] = alive
    except Exception:
        pass
    want = min(DNS_MAX_WORKERS, len(_DNS_JOBS))
    while len(_DNS_WORKERS) < want:
        t = threading.Thread(target=_dns_worker_loop, daemon=True, name="vcg-dns-resolve")
        t.start()
        _DNS_WORKERS.append(t)


def _resolve_host_timed(host, port, timeout=DNS_TIMEOUT):
    """在有界线程池中执行 _resolve_host，返回 ``(addrs, timed_out)``。

    getaddrinfo 本身不可取消（CPython issue #22889 说明 libc 无每调用超时接口），
    所以等待方在 timeout 后立即按失败关闭返回，底层工作线程最多只有固定上限个，
    后续同 (host, port) 合并在途查询，池满时严格调用直接返回超时/失败关闭。
    """
    try:
        timeout = float(timeout)
    except Exception:
        timeout = 0.0
    if timeout <= 0:
        return _resolve_host(host, port), False
    try:
        key = (_strip_host(host), int(port))
    except Exception:
        try:
            return _resolve_host(host, port), False
        except Exception:
            return None, False
    with _DNS_LOCK:
        job = _DNS_JOBS.get(key)
        if job is None:
            if len(_DNS_JOBS) >= DNS_MAX_WORKERS:
                # 有界池饱和：不新建线程、不排队，由调用方按超时失败关闭处理。
                return None, True
            job = {"event": threading.Event(), "addrs": None, "error": None, "done": False}
            _DNS_JOBS[key] = job
            try:
                _ensure_dns_workers_locked()
            except Exception:
                if _DNS_JOBS.get(key) is job:
                    _DNS_JOBS.pop(key, None)
                return None, False
            _DNS_QUEUE.put((key, host, port, job))
    if not job["event"].wait(timeout):
        return None, True
    if job.get("error") is not None:
        return None, False
    return job.get("addrs"), False


def validate_target(url, allow_private=False, strict_dns=True, dns_timeout=DNS_TIMEOUT):
    """校验目标 URL 并返回 ``(error, info)``。

    info 包含 ``scheme``、``host``、``port`` 以及本次校验解析出的 ``ips``（公网 IP 列表）。
    严格出站代理（yt-dlp 等子进程）使用同一份解析结果直接连接固定 IP，避免
    “校验后重新解析被 DNS 重绑定到内网”的 TOCTOU 窗口；解析结果仍会写入当前
    上下文固定表供 urllib/urllib3 使用。空 error 表示允许。
    """
    info = {"scheme": "", "host": "", "port": 0, "ips": []}
    raw = str(url or "").strip()
    if not raw or any(ord(ch) < 0x20 for ch in raw):
        return "invalid url", info
    try:
        p = urllib.parse.urlsplit(raw)
    except Exception:
        return "invalid url", info
    scheme = p.scheme.lower()
    if scheme not in ("http", "https") or not p.netloc:
        return "invalid url", info
    # authority 中出现反斜杠/空白/原始百分号主机名时，urlsplit 与 requests/浏览器
    # 可能解析出不同主机（如 http://127.0.0.1:80\@example.com/ 被 urlsplit 当成
    # example.com，requests 却连接 127.0.0.1）。直接按非法 URL 拒绝。
    _hostport = p.netloc.rsplit("@", 1)[-1]
    if "\\" in p.netloc or "%" in _hostport or any(ch.isspace() for ch in p.netloc):
        return "invalid url", info
    try:
        port = p.port
    except Exception:
        return "invalid url", info
    host = _strip_host(p.hostname)
    if not host:
        return "invalid url", info
    if not port:
        port = 443 if scheme == "https" else 80
    info.update({"scheme": scheme, "host": host, "port": int(port)})
    if host in _LOCAL_NAMES or host.endswith(_BLOCKED_SUFFIXES):
        if not allow_private:
            return "url target is not allowed (local/private host)", info
        return "", info
    if allow_private:
        return "", info
    # IP 字面量（含 IPv6 / IPv4-mapped）
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
        if _ip_blocked(ip):
            return "url target is not allowed (private/loopback address)", info
        info["ips"] = [str(ip)]
        return "", info
    except ValueError:
        pass
    # 域名：必须成功解析且所有地址都是公网地址；解析带硬超时，超时按失败关闭。
    addrs, timed_out = _resolve_host_timed(host, port, timeout=dns_timeout)
    if timed_out:
        if strict_dns:
            return "url target resolution timed out", info
        return "", info
    if addrs is None:
        if strict_dns:
            return "url target could not be resolved", info
        return "", info
    if not addrs:
        return ("url target could not be resolved" if strict_dns else ""), info
    for ip in addrs:
        if _ip_blocked(ip):
            return "url target is not allowed (resolves to private/loopback address)", info
    _remember_pins(host, port, addrs)
    info["ips"] = [str(ip) for ip in addrs]
    return "", info


def url_error(url, allow_private=False, strict_dns=True, dns_timeout=DNS_TIMEOUT):
    """返回错误字符串；空串表示允许。strict_dns=True 时解析失败/超时按失败关闭处理。"""
    err, _info = validate_target(url, allow_private=allow_private, strict_dns=strict_dns,
                                 dns_timeout=dns_timeout)
    return err


def assert_url_allowed(url, allow_private_override=None, strict_dns=None):
    """校验待请求 URL；不通过时抛出 ValueError。

    - 处于 API/MCP 严格作用域时：默认使用作用域内的 allow_private，且 DNS 失败必须拒绝；
    - 未启用作用域（本地 GUI/CLI/测试）：允许直接访问本机/内网地址（用户显式操作的本地内容），
      但对公网地址仍会拒绝解析到内网的目标；DNS 失败时交由真实连接阶段报错。
    """
    if allow_private_override is not None:
        allow = bool(allow_private_override)
    elif is_active():
        allow = allow_private()
    else:
        allow = _is_local_url(url)
    if strict_dns is None:
        strict_dns = is_active()
    err = url_error(url, allow_private=allow, strict_dns=bool(strict_dns))
    if err:
        raise ValueError(err)


def _is_local_url(url):
    try:
        p = urllib.parse.urlsplit(str(url or "").strip())
        return _is_local_host_literal(p.hostname)
    except Exception:
        return False


def assert_redirect_allowed(old_url, new_url):
    """重定向逐跳校验：公网 -> 内网/本机始终拒绝；严格作用域下按作用域策略执行。"""
    if is_active():
        allow = allow_private()
        strict = True
    else:
        # 本地显式访问（旧地址本身是本机/内网）时允许本地重定向，保留本地 HLS/测试；
        # 从公网/未知地址跳转到内网/本机则始终拒绝。
        allow = _is_local_url(old_url)
        strict = False
    err = url_error(new_url, allow_private=allow, strict_dns=strict)
    if err:
        raise ValueError("redirect blocked: " + err)


def _local_interface_ips():
    """返回本机网卡地址集合（用于 0.0.0.0/:: 监听时允许通过本机局域网 IP 访问）。"""
    out = set()
    try:
        import psutil
        for _name, addrs in (psutil.net_if_addrs() or {}).items():
            for a in addrs or ():
                try:
                    addr = str(getattr(a, "address", "") or "").split("%", 1)[0].strip().lower()
                    if not addr:
                        continue
                    ip = ipaddress.ip_address(addr)
                    out.add(str(ip))
                except Exception:
                    continue
    except Exception:
        pass
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None):
            try:
                addr = str(info[4][0]).split("%", 1)[0].strip().lower()
                ip = ipaddress.ip_address(addr)
                out.add(str(ip))
            except Exception:
                continue
    except Exception:
        pass
    return out


def host_header_ok(host_header, bind_host):
    """校验 HTTP Host 头是否为绑定地址/回环地址之一，防 DNS rebinding 访问 API。"""
    raw = str(host_header or "").strip()
    if not raw:
        return False
    if raw.startswith("["):
        host = raw[1:].split("]", 1)[0]
    else:
        host = raw.rsplit(":", 1)[0] if raw.count(":") == 1 else raw
    host = _strip_host(host)
    if not host:
        return False
    bind = _strip_host(bind_host)
    if host in _LOCAL_NAMES or host == "127.0.0.1" or host == "::1":
        # 绑定非回环地址时，回环 Host 也允许（服务同时可被本机访问）
        return True
    if bind and host == bind:
        return True
    try:
        if bind and ipaddress.ip_address(host) == ipaddress.ip_address(bind):
            return True
    except Exception:
        pass
    if bind in ("0.0.0.0", "::", ""):
        # 绑定全部网卡时也只允许本机实际地址/主机名，拒绝任意外部域名 Host（防 DNS rebinding）
        local_names = {"localhost", "127.0.0.1", "::1"}
        local_names.add(_strip_host(socket.gethostname()))
        local_ips = _local_interface_ips()
        local_names.update(local_ips)
        if host in local_names:
            return True
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_loopback:
                return True
            # 仅允许确实配置在本机网卡上的地址，拒绝任意外部域名/伪造私网 Host
            return str(ip) in local_ips
        except Exception:
            return False
    return False
