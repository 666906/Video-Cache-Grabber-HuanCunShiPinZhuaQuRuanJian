# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""便携运行时入口：用真实 Python 解释器运行 mitmdump（避免 PyInstaller 打包 mitmproxy 联网异常）。

v5.0.1 起按 DY_PROXY_MODE 选择网络路径：
  · smart  ：进程内启动 127.0.0.1 分流器，mitmproxy upstream 指向它；分流器再按域名
             让国内直连、海外走上游（不依赖 Hiddify 自身规则模式）。
  · upstream：mitmproxy 直接 upstream 到外部代理（所有外网请求走代理）。
  · direct  ：不使用 upstream（完全直连）。
同时把实际生效的上游与模式写入 capture/mitm_route.json，供主程序判断是否需要热切换。
"""
import json
import os
import re
import sys
import threading
import time

os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

_ROUTE_FILE_NAME = "mitm_route.json"


def _route_state_path():
    root = str(os.environ.get("DY_CAPTURE_ROOT") or "").strip()
    if not root:
        return ""
    return os.path.join(root, _ROUTE_FILE_NAME)


def _write_route_state(mode, upstream, router_port=0, port=0, router_stats=None):
    path = _route_state_path()
    if not path:
        return
    try:
        try:
            from proxy_policy import redact_proxy_url, proxy_url_hash
            shown = redact_proxy_url(upstream)
            up_hash = proxy_url_hash(upstream)
        except Exception:
            shown = re.sub(r"(?<=://)[^/@\s]+@", "", str(upstream or "")).strip()
            up_hash = ""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = {
            "pid": os.getpid(),
            "mode": str(mode or "smart"),
            # v5.0.3：状态文件只落脱敏地址 + 指纹，避免把带认证代理的密码明文写入磁盘
            "upstream": shown,
            "upstream_hash": up_hash,
            "router_port": int(router_port or 0),
            "port": int(port or 0),
            "router_stats": dict(router_stats or {}),
            "ts": time.time(),
        }
        tmp = "%s.tmp.%d" % (path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def _start_route_heartbeat(mode, upstream, router, listen_port, interval=5.0):
    """R4：周期刷新 mitm_route.json 的 router_stats，供主程序/诊断读取实时分流统计。"""
    stop_ev = threading.Event()

    def _run():
        while not stop_ev.wait(float(interval)):
            stats = None
            if router is not None and hasattr(router, "stats"):
                try:
                    stats = router.stats()
                except Exception:
                    stats = None
            _write_route_state(mode, upstream,
                               router_port=int(getattr(router, "port", 0) or 0),
                               port=listen_port, router_stats=stats)

    t = threading.Thread(target=_run, name="vcg-route-heartbeat", daemon=True)
    t.start()

    def _stop():
        stop_ev.set()
        try:
            t.join(timeout=2.0)
        except Exception:
            pass

    return _stop


def _remove_route_state():
    path = _route_state_path()
    if not path:
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if int(data.get("pid") or 0) == os.getpid():
            os.remove(path)
    except Exception:
        pass


def _strip_upstream_mode(args):
    out = []
    i = 0
    while i < len(args):
        tok = str(args[i])
        if tok == "--mode" and i + 1 < len(args) and str(args[i + 1]).startswith("upstream:"):
            i += 2
            continue
        if tok.startswith("--mode=upstream:"):
            i += 1
            continue
        if tok.startswith("upstream:"):
            i += 1
            continue
        out.append(tok)
        i += 1
    return out


def _listen_port_from_args(args):
    try:
        for i, tok in enumerate(args):
            if tok == "--listen-port" and i + 1 < len(args):
                return int(args[i + 1])
            if str(tok).startswith("--listen-port="):
                return int(str(tok).split("=", 1)[1])
    except Exception:
        pass
    return 0


def prepare_mitm_args(argv, mode="smart", upstream="", start_router=None):
    """按代理模式准备 mitmdump 参数。

    返回 (args, effective_upstream, router_obj)。router_obj 仅在 smart/upstream 且有上游时
    非 None；调用方必须保持该对象存活到 mitmdump 退出，并在退出时调用 close()。

    A1：upstream 模式所有协议（http/https/socks5/socks5h）都经 ProxyRouter 本地桥，
    mitmproxy 只看到无凭据的 127.0.0.1 地址；不再使用 --upstream-auth，账号密码不会
    出现在任何子进程命令行中。不支持的代理协议显式抛 ValueError。
    """
    try:
        from proxy_policy import norm_proxy_mode
    except Exception:
        def norm_proxy_mode(v):
            s = str(v or "").strip().lower()
            return s if s in ("smart", "upstream", "direct") else "smart"
    m = norm_proxy_mode(mode)
    up = str(upstream or "").strip()
    args = _strip_upstream_mode([str(x) for x in (argv or [])])
    if m == "upstream" and not up:
        # 全部走上游模式绝不允许静默退回直连：即使调用方漏了主程序层校验也必须直接拒绝
        raise ValueError("全部走上游模式缺少上游代理地址，已拒绝以直连方式启动")
    if m == "direct" or not up:
        return args, "", None
    if m == "upstream":
        # 无论 HTTP 还是 SOCKS，一律经本地分流器（恒走上游、失败不直连、凭据不进 argv）
        try:
            import proxy_transport
            proxy_transport.validated_proxy_url(up)
        except ValueError as e:
            raise ValueError("上游代理协议无效：%s" % (e,))
        if start_router is None:
            def start_router(upstream_url):
                from proxy_router import start_proxy_router
                return start_proxy_router(upstream_url, lambda host: True, fallback_direct=False)
        router = start_router(up)
        if router is None:
            raise ValueError("无法启动本地代理桥")
        return args + ["--mode", "upstream:%s" % router.url], up, router
    # smart：内部起一个本地分流器，让 mitmproxy 的 upstream 指向它
    if start_router is None:
        from proxy_policy import should_use_upstream
        from proxy_router import start_proxy_router

        def start_router(upstream_url):
            return start_proxy_router(
                upstream_url, lambda host: should_use_upstream(host=host, mode="smart"),
                fallback_direct=True)
    router = start_router(up)
    return args + ["--mode", "upstream:%s" % router.url], up, router


def main():
    raw_args = list(sys.argv[1:])
    try:
        from proxy_policy import norm_proxy_mode
    except Exception:
        def norm_proxy_mode(v):
            s = str(v or "").strip().lower()
            return s if s in ("smart", "upstream", "direct") else "smart"
    mode = norm_proxy_mode(os.environ.get("DY_PROXY_MODE", "smart"))
    upstream = str(os.environ.get("DY_UPSTREAM_PROXY") or "").strip()
    if mode == "direct":
        upstream = ""
    router = None
    stop_heartbeat = None
    try:
        args, effective_upstream, router = prepare_mitm_args(raw_args, mode, upstream)
        _port = _listen_port_from_args(args)
        _stats = None
        if router is not None and hasattr(router, "stats"):
            try:
                _stats = router.stats()
            except Exception:
                _stats = None
        _write_route_state(mode, effective_upstream,
                           router_port=int(getattr(router, "port", 0) or 0),
                           port=_port, router_stats=_stats)
        stop_heartbeat = _start_route_heartbeat(mode, effective_upstream, router, _port)
        from mitmproxy.tools.main import mitmdump
        return mitmdump(args)
    except ValueError as e:
        try:
            sys.stderr.write((str(e) or "代理配置无效") + "\n")
            sys.stderr.flush()
        except Exception:
            pass
        return 2
    finally:
        if stop_heartbeat is not None:
            stop_heartbeat()
        if router is not None:
            try:
                router.close()
            except Exception:
                pass
        _remove_route_state()


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except KeyboardInterrupt:
        sys.exit(0)