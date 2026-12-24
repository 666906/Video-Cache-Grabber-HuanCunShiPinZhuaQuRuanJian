# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""本地智能分流代理（v5.0.1）。

mitmproxy 的 `--mode upstream:<url>` 是进程级全局设置，无法按域名让国内直连、
海外走上游。这里在 worker_mitm 进程内启动一个仅监听 127.0.0.1 的小型 HTTP 代理，
再让 mitmproxy 把 upstream 指向它：

    mitmproxy --mode upstream:http://127.0.0.1:<router_port>
        └─ 本模块按域名判断 ── 国内/本地：直接连接目标
                           └─ 海外/未知：CONNECT/请求转发给 Hiddify 等上游

浏览器与抖音客户端仍然先连本软件的 mitmproxy 端口完成 TLS 解密与嗅探；本模块
只负责 mitmproxy 的出站选路，所以不会漏抓页面/媒体线索，也不依赖 Hiddify 自身
的规则模式。支持 HTTPS CONNECT 隧道与普通 HTTP 请求（单请求短连接）。
"""
import base64
import select
import socket
import socketserver
import ssl
import threading
import time
import urllib.parse
import ipaddress

import proxy_policy
import ssrf_guard


def _redact_upstream(value):
    try:
        return proxy_policy.redact_proxy_url(value)
    except Exception:
        return "<proxy>"


def _format_host_literal(host):
    """按 RFC 3986 §3.2.2 格式化主机：IPv6 字面量必须用 [] 包住，IPv4/域名原样返回。"""
    h = str(host or "").strip()
    if h.startswith("[") and h.endswith("]"):
        return h
    if ":" in h:
        return "[%s]" % h
    return h


def _format_authority(host, port=None, omit_default_port=False):
    """把 host/port 拼成合法 authority（IPv6 自动加括号；可选省略 80/443 默认端口）。"""
    h = _format_host_literal(host)
    try:
        p = int(port)
    except Exception:
        return h
    if omit_default_port and p in (80, 443):
        return h
    return "%s:%d" % (h, p)

_IO_TIMEOUT = 20.0
_RELAY_IDLE = 300.0
_MAX_HEAD = 64 * 1024


def _parse_upstream(upstream_url):
    s = str(upstream_url or "").strip()
    if not s:
        raise ValueError("上游代理地址为空")
    if "://" not in s:
        s = "http://" + s
    u = urllib.parse.urlsplit(s)
    scheme = (u.scheme or "http").lower()
    if scheme not in ("http", "https", "socks5", "socks5h"):
        raise ValueError("不支持的代理协议：%s（仅支持 http/https/socks5/socks5h）" % scheme)
    host = (u.hostname or "").strip()
    if not host:
        raise ValueError("上游代理地址无效：%s" % _redact_upstream(upstream_url))
    default_port = 443 if scheme == "https" else (1080 if scheme.startswith("socks") else 80)
    try:
        port = int(u.port or default_port)
    except Exception:
        raise ValueError("上游代理端口无效：%s" % _redact_upstream(upstream_url))
    user = urllib.parse.unquote(u.username or "")
    pwd = urllib.parse.unquote(u.password or "")
    auth = ""
    if (user or pwd) and not scheme.startswith("socks"):
        token = base64.b64encode(("%s:%s" % (user, pwd)).encode("utf-8")).decode("ascii")
        auth = "Basic " + token
    host_url = _format_host_literal(host)
    return {
        "scheme": scheme, "host": host, "port": port,
        "auth": auth, "url": "%s://%s:%d" % (scheme, host_url, port),
        "user": user, "password": pwd,
    }


def _split_host_port(target, default_port):
    s = str(target or "").strip()
    if not s:
        return "", 0
    if s.startswith("["):
        end = s.find("]")
        if end < 0:
            return "", 0
        host = s[1:end]
        rest = s[end + 1:]
        if rest.startswith(":"):
            try:
                return host, int(rest[1:])
            except Exception:
                return "", 0
        return host, int(default_port or 0)
    if ":" in s:
        host, port_s = s.rsplit(":", 1)
        try:
            return host.strip(), int(port_s)
        except Exception:
            return "", 0
    return s, int(default_port or 0)


def _read_head(sock, timeout=None):
    """读取到 \\r\\n\\r\\n，返回 (head_bytes, leftover_bytes) 或 (b'', b'')。"""
    if timeout is not None:
        try:
            sock.settimeout(timeout)
        except OSError:
            pass
    buf = b""
    while b"\r\n\r\n" not in buf:
        try:
            chunk = sock.recv(4096)
        except OSError:
            return b"", b""
        if not chunk:
            return b"", b""
        buf += chunk
        if len(buf) > _MAX_HEAD:
            return b"", b""
    head, rest = buf.split(b"\r\n\r\n", 1)
    return head, rest


def _parse_head(head):
    lines = head.decode("latin-1", "replace").split("\r\n")
    if not lines:
        return "", "", "", []
    first = lines[0].strip().split(" ", 2)
    if len(first) < 2:
        return "", "", "", []
    method = first[0].upper()
    target = first[1]
    version = first[2] if len(first) > 2 else "HTTP/1.1"
    headers = []
    for line in lines[1:]:
        if not line or ":" not in line:
            continue
        k, v = line.split(":", 1)
        headers.append((k.strip(), v.strip()))
    return method, target, version, headers


def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        try:
            chunk = sock.recv(n - len(buf))
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
    return buf


def _header_get(headers, name, default=""):
    low = str(name or "").lower()
    for k, v in headers:
        if k.lower() == low:
            return v
    return default


def _rebuild_head(first_line, headers, extra_headers=None, drop=()):
    drop_low = {str(x).lower() for x in drop}
    lines = [first_line]
    for k, v in headers:
        if k.lower() in drop_low:
            continue
        lines.append("%s: %s" % (k, v))
    for k, v in (extra_headers or []):
        if not v:
            continue
        drop_low.add(k.lower())
        lines = [ln for ln in lines if not ln.lower().startswith(k.lower() + ":")]
        lines.append("%s: %s" % (k, v))
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace")


def _relay(a, b, initial_a_to_b=b"", initial_b_to_a=b"", idle_timeout=_RELAY_IDLE,
           close_on_any_eof=False):
    """双向转发 TCP/TLS 字节；正确处理非阻塞 SSLSocket 的 WantRead/WantWrite。

    F-08 / P1-02 / P3-01：
      · 任一方向遇到 WantRead/WantWrite 时只登记重试意图，不关闭隧道；
      · 背压按“写入目标”方向检查：读源 socket s 前检查 pending[peers[s]] 剩余空间，
        且单次 recv 不超过剩余空间，避免慢客户端时源端继续读取导致内存越过上限；
      · 写路径遇到 SSLWantReadError 时把 socket 记入 want_read，并暂时移出写监听，
        等可读事件（TLS 控制数据/重协商数据到达）再重试发送，避免可写事件空转；
      · 待写缓冲未清空前延迟对端 SHUT_WR，避免客户端提前收到 FIN 丢响应。
    """
    try:
        if initial_a_to_b:
            b.sendall(initial_a_to_b)
        if initial_b_to_a:
            a.sendall(initial_b_to_a)
        a.setblocking(False)
        b.setblocking(False)
    except OSError:
        return
    peers = {a: b, b: a}
    eof = set()
    pending = {a: bytearray(), b: bytearray()}
    deferred_shutdown = set()
    force_write = set()   # recv 遇到 SSLWantWriteError：需要可写事件重试 recv
    want_read = set()     # send 遇到 SSLWantReadError：需要可读事件重试 send
    _MAX_PENDING = 4 * 1024 * 1024

    def _shutdown_write(sock):
        # F-08：SSLSocket 直接 shutdown(SHUT_WR) 只发 TCP FIN、不发 TLS close_notify，
        # 部分 TLS 服务端会把它当作截断连接并放弃未发完的响应。TLS 方向不主动半关闭，
        # 等对端正常收完/EOF 后由调用方关闭连接；明文 TCP 仍按原语义转发半关闭。
        if isinstance(sock, ssl.SSLSocket):
            return
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def _flush_shutdown(sock):
        if sock in deferred_shutdown and not pending.get(sock):
            deferred_shutdown.discard(sock)
            _shutdown_write(sock)

    def _mark_eof(s):
        peer = peers.get(s)
        if peer is None:
            return True
        if close_on_any_eof:
            return False
        force_write.discard(s)
        want_read.discard(s)
        eof.add(s)
        if pending[peer]:
            deferred_shutdown.add(peer)
        else:
            _shutdown_write(peer)
        return True

    def _room_for(s):
        peer = peers.get(s)
        if peer is None:
            return 0
        return _MAX_PENDING - len(pending[peer])

    def _do_read(s):
        """返回 True 表示可继续循环；False 表示应结束整个 relay。"""
        peer = peers.get(s)
        if peer is None or s in eof:
            return True
        room = _room_for(s)
        if room <= 0:
            return True
        try:
            data = s.recv(min(65536, room))
        except (ssl.SSLWantReadError, BlockingIOError, InterruptedError):
            return True
        except ssl.SSLWantWriteError:
            force_write.add(s)
            return True
        except OSError:
            # F-08：TLS 对端可能未发 close_notify 即断开；按 EOF 处理并先冲刷
            # 另一方向已缓冲的待写数据，不能因 recv 异常把响应尾包直接丢掉。
            return _mark_eof(s)
        if not data:
            return _mark_eof(s)
        pending[peer].extend(data)
        return True

    def _attempt_read(s):
        force_write.discard(s)
        return _do_read(s)

    def _do_write(s):
        """返回 True 表示可继续循环；False 表示应结束整个 relay。"""
        buf = pending.get(s)
        if not buf:
            want_read.discard(s)
            _flush_shutdown(s)
            return True
        try:
            sent = s.send(bytes(buf))
        except ssl.SSLWantReadError:
            # P3-01：发送需要先读取 TLS 控制数据，登记 want_read 并在可读事件后重试；
            # 写监听中临时移除该 socket，避免“可写但 SSL 需要读”造成空转。
            want_read.add(s)
            return True
        except (ssl.SSLWantWriteError, BlockingIOError, InterruptedError):
            want_read.discard(s)
            return True
        except OSError:
            return False
        if sent <= 0:
            return False
        want_read.discard(s)
        del buf[:sent]
        if not buf:
            _flush_shutdown(s)
        return True

    while peers:
        # 排空 SSLSocket 已解密但仍在 OpenSSL 缓冲区里的数据（select 不会报告它可读）
        for s in list(peers):
            if s in eof:
                continue
            try:
                if isinstance(s, ssl.SSLSocket) and s.pending() > 0 and not pending[s]:
                    if not _attempt_read(s):
                        return
            except Exception:
                pass
        if eof and not any(pending.values()):
            if all(s in eof for s in peers):
                return
        read_list = []
        write_list = []
        for s in peers:
            can_read = (s not in eof and _room_for(s) > 0)
            # 目标缓冲未满才读源端；want_read 的 socket 即使目标已满也要监听可读，
            # 以便 TLS 控制数据到达后继续发送其待写缓冲。
            if can_read or (s in want_read and s not in eof):
                read_list.append(s)
            if (pending[s] or s in force_write) and s not in want_read:
                write_list.append(s)
        if not read_list and not write_list:
            return
        try:
            readable, writable, _ = select.select(read_list, write_list, [], idle_timeout)
        except (OSError, ValueError):
            return
        if not readable and not writable:
            return
        for s in readable:
            # 发送曾遇 SSLWantRead：可读事件同时用来重试待写缓冲
            if pending[s] and not _do_write(s):
                return
            if s not in eof and _room_for(s) > 0:
                if not _attempt_read(s):
                    return
        for s in writable:
            if s in force_write:
                force_write.discard(s)
                if s not in eof and not _attempt_read(s):
                    return
            if pending[s] and s not in want_read and not _do_write(s):
                return
        for s in list(peers):
            if s in eof:
                _flush_shutdown(peers[s])
        if all(s in eof for s in peers) and not any(pending.values()):
            return

class _RouterServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, addr, handler, router):
        self.router = router
        super().__init__(addr, handler)


_DIRECT_FALLBACK_TTL = 90.0


class ProxyRouter:
    """本地 HTTP 分流代理：upstream_url 为空时全部直连。

    fallback_direct=True（智能分流）时，未收录的域名本来会走上游；仅当“连不上上游 /
    上游隧道无响应即断开”时才回退直连一次，并临时记住该域名 90 秒。上游明确应答
    非 2xx（如 407 认证失败、403 拒绝）时绝不回退直连，避免绕过代理泄露真实 IP。
    """

    def __init__(self, upstream_url, classifier, host="127.0.0.1", port=0,
                 fallback_direct=False, strict_ssrf=False, allow_private=False):
        self.upstream = _parse_upstream(upstream_url) if str(upstream_url or "").strip() else None
        self.classifier = classifier
        self.fallback_direct = bool(fallback_direct)
        # P1-03：给 yt-dlp 等子进程使用的严格出口代理。开启后每个 CONNECT/HTTP 目标
        # 都先做 SSRF 校验并固定解析出的公网 IP，直连与上游隧道都只连固定 IP，
        # 子进程自己跟随的每次重定向/变体/分片请求也都会重新经过这里。
        self.strict_ssrf = bool(strict_ssrf)
        self.allow_private = bool(allow_private)
        self._direct_hosts = {}
        self._direct_lock = threading.Lock()
        self._route_lock = threading.Lock()
        self._route_stats = {"direct": 0, "upstream": 0, "fallback_direct": 0,
                             "upstream_error": 0, "last_error": ""}
        self._active_lock = threading.Lock()
        self._active_conns = 0
        self._closed = False
        self._server = _RouterServer((host, int(port)), _RouterHandler, self)
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        kwargs={"poll_interval": 0.2},
                                        name="proxy-router", daemon=True)

    @property
    def port(self):
        return int(self._server.server_address[1])

    @property
    def url(self):
        host, p = self._server.server_address[0], self._server.server_address[1]
        return "http://%s" % _format_authority(host, p)

    def set_upstream(self, upstream_url):
        """热切换上游时同步清空临时直连记忆与计数，避免沿用过期的直连白名单。"""
        up = _parse_upstream(upstream_url) if str(upstream_url or "").strip() else None
        with self._direct_lock:
            self.upstream = up
            self._direct_hosts.clear()
        with self._route_lock:
            self._route_stats["fallback_direct"] = 0
            self._route_stats["last_error"] = ""
        return up

    update_upstream = set_upstream

    def _note_route(self, kind, error=""):
        key = str(kind or "")
        with self._route_lock:
            if key in self._route_stats:
                self._route_stats[key] = int(self._route_stats.get(key) or 0) + 1
            if error:
                self._route_stats["last_error"] = str(error)[:200]

    def _rollback_route(self, kind):
        key = str(kind or "")
        with self._route_lock:
            if key in self._route_stats:
                self._route_stats[key] = max(0, int(self._route_stats.get(key) or 0) - 1)

    def conn_begin(self):
        with self._active_lock:
            self._active_conns += 1

    def conn_end(self):
        with self._active_lock:
            self._active_conns = max(0, self._active_conns - 1)

    def active_connections(self):
        with self._active_lock:
            return int(self._active_conns)

    def stats(self):
        """返回分流统计（direct / upstream / fallback_direct / upstream_error）与当前临时直连主机数。"""
        now = time.time()
        with self._direct_lock:
            expired = [h for h, until in self._direct_hosts.items() if until <= now]
            for h in expired:
                self._direct_hosts.pop(h, None)
            active_hosts = sorted(self._direct_hosts.keys())
        with self._route_lock:
            out = dict(self._route_stats)
        out["fallback_hosts"] = len(active_hosts)
        out["fallback_host_list"] = active_hosts[:20]
        out["fallback_ttl"] = _DIRECT_FALLBACK_TTL
        return out

    def remember_direct(self, host, ttl=_DIRECT_FALLBACK_TTL):
        h = str(host or "").strip().lower().rstrip(".")
        if not h:
            return
        with self._direct_lock:
            self._direct_hosts[h] = time.time() + float(ttl)

    def _is_temporarily_direct(self, host):
        h = str(host or "").strip().lower().rstrip(".")
        now = time.time()
        with self._direct_lock:
            until = self._direct_hosts.get(h)
            if until is None:
                return False
            if until <= now:
                self._direct_hosts.pop(h, None)
                return False
            return True

    def should_use_upstream(self, host):
        if not self.upstream:
            return False
        if self._is_temporarily_direct(host):
            return False
        try:
            return bool(self.classifier(host))
        except Exception:
            # 分流判断异常时保守走上游，避免海外站点直接失败
            return True

    def start(self):
        self._thread.start()
        return self

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if self._thread.is_alive():
                self._server.shutdown()
        except Exception:
            pass
        try:
            self._server.server_close()
        except Exception:
            pass

    def _connect(self, host, port, timeout=_IO_TIMEOUT):
        sock = socket.create_connection((str(host), int(port)), timeout=timeout)
        sock.settimeout(None)
        return sock

    def _connect_upstream(self):
        up = self.upstream
        sock = self._connect(up["host"], up["port"], timeout=_IO_TIMEOUT)
        if up["scheme"] == "https":
            ctx = ssl.create_default_context()
            try:
                sock = ctx.wrap_socket(sock, server_hostname=up["host"])
            except Exception:
                try:
                    sock.close()
                except Exception:
                    pass
                raise
        return sock

    def strict_validate(self, target_url):
        """严格模式下校验目标并返回 (err, info)；非严格模式返回 ("", {})。"""
        if not self.strict_ssrf:
            return "", {}
        return ssrf_guard.validate_target(target_url, allow_private=self.allow_private,
                                          strict_dns=True)

    def _connect_pinned(self, ips, port, timeout=_IO_TIMEOUT):
        """只连接校验阶段固定的 IP 列表，绝不重新做 DNS 解析（防 DNS 重绑定）。"""
        last_err = None
        for ip in ips or ():
            try:
                sock = socket.create_connection((str(ip), int(port)), timeout=timeout)
                sock.settimeout(None)
                return sock
            except OSError as e:
                last_err = e
        if last_err is not None:
            raise last_err
        raise OSError("no pinned address available")

    def open_upstream_tunnel(self, target_host, target_port):
        """打开到目标的隧道：http/https 上游返回连到上游的 TCP/TLS；socks5 上游完成握手后返回。"""
        up = self.upstream
        if not up:
            raise OSError("未配置上游代理")
        if up["scheme"] in ("socks5", "socks5h"):
            return self._socks5_connect(up, target_host, int(target_port))
        return self._connect_upstream()

    def _socks5_connect(self, up, target_host, target_port):
        """最小 SOCKS5 客户端：支持无认证与用户名/密码认证（RFC 1928/1929），域名交由代理解析。"""
        sock = self._connect(up["host"], up["port"], timeout=_IO_TIMEOUT)
        try:
            sock.settimeout(_IO_TIMEOUT)
            user = up.get("user") or ""
            pwd = up.get("password") or ""
            if user or pwd:
                sock.sendall(b"\x05\x02\x00\x02")
            else:
                sock.sendall(b"\x05\x01\x00")
            head = _recv_exact(sock, 2)
            if len(head) != 2 or head[0] != 5:
                raise OSError("SOCKS5 上游握手响应无效")
            method = head[1]
            if method == 0x02:
                ub = user.encode("utf-8")[:255]
                pb = pwd.encode("utf-8")[:255]
                sock.sendall(b"\x01" + bytes([len(ub)]) + ub + bytes([len(pb)]) + pb)
                ar = _recv_exact(sock, 2)
                if len(ar) != 2 or ar[1] != 0:
                    raise OSError("SOCKS5 上游认证失败")
            elif method != 0x00:
                raise OSError("SOCKS5 上游不接受认证方式: %d" % method)
            host = str(target_host or "").strip("[]")
            port = int(target_port)
            try:
                ip = ipaddress.ip_address(host)
                if ip.version == 4:
                    addr = b"\x01" + ip.packed
                else:
                    addr = b"\x04" + ip.packed
            except ValueError:
                hb = host.encode("idna")[:255]
                addr = b"\x03" + bytes([len(hb)]) + hb
            sock.sendall(b"\x05\x01\x00" + addr + port.to_bytes(2, "big"))
            reply = _recv_exact(sock, 4)
            if len(reply) != 4 or reply[0] != 5 or reply[1] != 0:
                raise OSError("SOCKS5 上游连接目标失败: %s" % (reply[1] if len(reply) >= 2 else "?"))
            atyp = reply[3]
            if atyp == 1:
                _recv_exact(sock, 4 + 2)
            elif atyp == 4:
                _recv_exact(sock, 16 + 2)
            elif atyp == 3:
                ln = _recv_exact(sock, 1)
                if not ln:
                    raise OSError("SOCKS5 上游响应截断")
                _recv_exact(sock, ln[0] + 2)
            else:
                raise OSError("SOCKS5 上游返回未知地址类型: %d" % atyp)
            sock.settimeout(None)
            return sock
        except Exception:
            try:
                sock.close()
            except Exception:
                pass
            raise


class _RouterHandler(socketserver.BaseRequestHandler):
    def handle(self):
        client = self.request
        router = getattr(self.server, "router", None)
        if router is not None:
            router.conn_begin()
        try:
            head, rest = _read_head(client, timeout=_IO_TIMEOUT)
            if not head:
                return
            method, target, version, headers = _parse_head(head)
            if not method or not target:
                self._send_error(400, "Bad Request")
                return
            if method == "CONNECT":
                self._handle_connect(client, target, rest)
            else:
                self._handle_http(client, method, target, version, headers, rest)
        except Exception:
            try:
                self._send_error(502, "Bad Gateway")
            except Exception:
                pass
        finally:
            try:
                client.close()
            except Exception:
                pass
            if router is not None:
                router.conn_end()

    def _send_error(self, code, reason):
        body = ("%d %s" % (code, reason)).encode("ascii", "replace")
        head = ("HTTP/1.1 %d %s\r\nContent-Type: text/plain\r\nContent-Length: %d\r\n"
                "Connection: close\r\n\r\n" % (code, reason, len(body))).encode("ascii")
        self.request.sendall(head + body)

    def _handle_connect(self, client, target, rest):
        host, port = _split_host_port(target, 443)
        if not host or not (1 <= int(port) <= 65535):
            self._send_error(400, "Bad CONNECT target")
            return
        router = self.server.router
        strict_ips = None
        if router.strict_ssrf:
            authority = _format_authority(host, port)
            err, info = router.strict_validate("https://%s/" % authority)
            if err:
                router._note_route("upstream_error", "strict SSRF blocked: %s" % err)
                self._send_error(403, "Forbidden: " + err)
                return
            strict_ips = list(info.get("ips") or [])
            if not strict_ips:
                self._send_error(403, "Forbidden: target has no resolved address")
                return
        if router.should_use_upstream(host):
            self._connect_via_upstream(client, host, int(port), rest, strict_ips=strict_ips)
        else:
            router._note_route("direct")
            self._connect_direct(client, host, int(port), rest, strict_ips=strict_ips)

    def _connect_direct(self, client, host, port, rest, remember=False, strict_ips=None):
        try:
            if strict_ips is not None:
                out = self.server.router._connect_pinned(strict_ips, port)
            else:
                out = self.server.router._connect(host, port)
        except Exception:
            self._send_error(502, "Bad Gateway")
            return False
        try:
            client.sendall(b"HTTP/1.1 200 Connection Established\r\nProxy-Agent: VCG-Router\r\n\r\n")
            if rest:
                out.sendall(rest)
            if remember:
                self.server.router.remember_direct(host)
            _relay(client, out)
            return True
        finally:
            try:
                out.close()
            except Exception:
                pass

    def _connect_via_upstream(self, client, host, port, rest, strict_ips=None):
        router = self.server.router
        up = router.upstream
        # P1-03：严格模式下把已校验的固定公网 IP 交给上游隧道，避免上游再次解析域名
        # 时被 DNS 重绑定到本机/私网。
        connect_host = str(strict_ips[0]) if strict_ips else host
        if up["scheme"] in ("socks5", "socks5h"):
            try:
                out = router.open_upstream_tunnel(connect_host, port)
            except Exception:
                if router.fallback_direct:
                    router._note_route("fallback_direct")
                    self._connect_direct(client, host, port, rest, remember=True, strict_ips=strict_ips)
                    return
                router._note_route("upstream_error", "SOCKS5 upstream unreachable")
                self._send_error(502, "Upstream proxy unreachable")
                return
            router._note_route("upstream")
            try:
                client.sendall(b"HTTP/1.1 200 Connection Established\r\nProxy-Agent: VCG-Router\r\n\r\n")
                if rest:
                    out.sendall(rest)
                _relay(client, out)
            finally:
                try:
                    out.close()
                except Exception:
                    pass
            return
        authority = _format_authority(connect_host, port)
        lines = [
            "CONNECT %s HTTP/1.1" % authority,
            "Host: %s" % authority,
            "Proxy-Connection: keep-alive",
        ]
        if up.get("auth"):
            lines.append("Proxy-Authorization: %s" % up["auth"])
        req = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace")
        try:
            out = router._connect_upstream()
        except Exception:
            if router.fallback_direct:
                router._note_route("fallback_direct")
                self._connect_direct(client, host, port, rest, remember=True, strict_ips=strict_ips)
                return
            router._note_route("upstream_error", "upstream proxy unreachable")
            self._send_error(502, "Upstream proxy unreachable")
            return
        try:
            out.sendall(req)
            resp_head, resp_rest = _read_head(out, timeout=_IO_TIMEOUT)
            if not resp_head:
                if router.fallback_direct:
                    try:
                        out.close()
                    except Exception:
                        pass
                    out = None
                    router._note_route("fallback_direct")
                    self._connect_direct(client, host, port, rest, remember=True, strict_ips=strict_ips)
                    return
                router._note_route("upstream_error", "upstream proxy closed connection")
                self._send_error(502, "Upstream proxy closed connection")
                return
            first = resp_head.split(b"\r\n", 1)[0].decode("latin-1", "replace").strip()
            parts = first.split(" ", 2)
            code = 0
            try:
                code = int(parts[1]) if len(parts) >= 2 else 0
            except Exception:
                code = 0
            if not (200 <= code < 300):
                # 上游已明确应答（如 407 认证失败/403）时不能绕过代理改走直连，避免泄露真实 IP
                router._note_route("upstream_error", "upstream CONNECT rejected: HTTP %d" % code)
                client.sendall(resp_head + b"\r\n\r\n" + (resp_rest or b""))
                return
            router._note_route("upstream")
            client.sendall(b"HTTP/1.1 200 Connection Established\r\nProxy-Agent: VCG-Router\r\n\r\n")
            if rest:
                out.sendall(rest)
            if resp_rest:
                client.sendall(resp_rest)
            _relay(client, out)
        finally:
            if out is not None:
                try:
                    out.close()
                except Exception:
                    pass

    def _handle_http(self, client, method, target, version, headers, rest):
        router = self.server.router
        url = urllib.parse.urlsplit(target) if "://" in target else None
        if url is not None:
            scheme = (url.scheme or "http").lower()
            host = (url.hostname or "").strip()
            try:
                port = int(url.port or (443 if scheme == "https" else 80))
            except Exception:
                port = 0
            path = url.path or "/"
            if url.query:
                path += "?" + url.query
        else:
            host_hdr = _header_get(headers, "Host")
            host, port = _split_host_port(host_hdr, 80)
            scheme = "http"
            path = target if target.startswith("/") else ("/" + target)
        if not host or not (1 <= int(port) <= 65535) or scheme not in ("http", "https"):
            self._send_error(400, "Bad Request target")
            return
        if scheme == "https":
            # 上游代理接收 absolute-form；HTTPS 目标必须先经 CONNECT 建立隧道（见 _handle_connect）
            self._send_error(400, "Use CONNECT for HTTPS targets")
            return
        strict_ips = None
        if router.strict_ssrf:
            if url is not None:
                _val_target = target
            else:
                # P3-02：origin-form 的 Host 可能是 IPv6 字面量，拼校验 URL 时必须加 []。
                _val_target = "http://%s%s" % (_format_authority(host, int(port)), path)
            err, info = router.strict_validate(_val_target)
            if err:
                router._note_route("upstream_error", "strict SSRF blocked: %s" % err)
                self._send_error(403, "Forbidden: " + err)
                return
            strict_ips = list(info.get("ips") or [])
            if not strict_ips:
                self._send_error(403, "Forbidden: target has no resolved address")
                return
        use_up = router.should_use_upstream(host)
        up = router.upstream if use_up else None
        if use_up and not up:
            use_up = False
        router._note_route("upstream" if use_up else "direct")
        is_upgrade = bool(_header_get(headers, "Upgrade")) or any(
            "upgrade" in str(v).lower() for k, v in headers if k.lower() == "connection")
        conn_hdr = [("Connection", "Upgrade")] if is_upgrade else [("Connection", "close")]
        fallback_tried = False
        out = None
        out_head = None
        if use_up:
            is_socks = up["scheme"] in ("socks5", "socks5h")
            _pin_host = str(strict_ips[0]) if strict_ips else host
            try:
                if is_socks:
                    out = router.open_upstream_tunnel(_pin_host, int(port))
                    first = "%s %s %s" % (method, path, version)
                    _extra = list(conn_hdr)
                    if not _header_get(headers, "Host"):
                        _extra.append(("Host", _format_authority(host, int(port), omit_default_port=True)))
                    out_head = _rebuild_head(first, headers, extra_headers=_extra,
                                             drop=("Proxy-Connection", "Connection", "Proxy-Authorization"))
                else:
                    if strict_ips:
                        # 严格模式：absolute-form 目标使用固定 IP，原 Host 头保持不变
                        _auth = _format_authority(_pin_host, int(port))
                        _up_target = "%s://%s%s" % (scheme, _auth, path)
                    else:
                        _up_target = (target if "://" in target
                                      else ("http://%s%s" % (_format_authority(host, port), path)))
                    first = "%s %s %s" % (method, _up_target, version)
                    extra = [("Proxy-Connection", "close" if not is_upgrade else "keep-alive")] + conn_hdr
                    if not _header_get(headers, "Host"):
                        extra.append(("Host", _format_authority(host, int(port), omit_default_port=True)))
                    if up.get("auth"):
                        extra.append(("Proxy-Authorization", up["auth"]))
                    out_head = _rebuild_head(first, headers, extra_headers=extra,
                                             drop=("Proxy-Connection", "Connection", "Proxy-Authorization"))
                    out = router._connect_upstream()
            except Exception:
                if out is not None:
                    try:
                        out.close()
                    except Exception:
                        pass
                out = None
                out_head = None
                if not router.fallback_direct:
                    self._send_error(502, "Upstream proxy unreachable")
                    return
                # 智能分流：未收录域名走上游失败时回退直连一次，并记住该域名
                # R4：回滚先前记在 upstream 上的计数，避免一次回退同时落两个桶。
                router._rollback_route("upstream")
                use_up = False
                fallback_tried = True
        if not use_up:
            first = "%s %s %s" % (method, path, version)
            out_head = _rebuild_head(first, headers, extra_headers=conn_hdr,
                                     drop=("Proxy-Connection", "Connection", "Proxy-Authorization"))
            try:
                if strict_ips is not None:
                    out = router._connect_pinned(strict_ips, int(port))
                else:
                    out = router._connect(host, int(port))
            except Exception as e:
                router._note_route("upstream_error", "direct connect failed: %s" % (e,))
                self._send_error(502, "Bad Gateway")
                return
            if fallback_tried:
                router.remember_direct(host)
                router._note_route("fallback_direct")
        try:
            out.sendall(out_head + (rest or b""))
            _relay(client, out, idle_timeout=(_RELAY_IDLE if is_upgrade else 120.0))
        finally:
            try:
                out.close()
            except Exception:
                pass


def start_proxy_router(upstream_url, classifier, host="127.0.0.1", port=0,
                       fallback_direct=False, strict_ssrf=False, allow_private=False):
    """启动本地分流代理并返回 ProxyRouter 实例（已开始监听）。"""
    router = ProxyRouter(upstream_url, classifier, host=host, port=port,
                         fallback_direct=fallback_direct, strict_ssrf=strict_ssrf,
                         allow_private=allow_private)
    return router.start()