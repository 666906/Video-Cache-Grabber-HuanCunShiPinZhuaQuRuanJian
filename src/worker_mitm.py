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
import sys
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


def _write_route_state(mode, upstream, router_port=0, port=0):
    path = _route_state_path()
    if not path:
        return
    try:
        try:
            from proxy_policy import redact_proxy_url, proxy_url_hash
            shown = redact_proxy_url(upstream)
            up_hash = proxy_url_hash(upstream)
        except Exception:
            shown = str(upstream or "").strip()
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
            "ts": time.time(),
        }
        tmp = "%s.tmp.%d" % (path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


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


def _split_upstream_auth(upstream_url):
    """mitmproxy 的 upstream 模式地址不接受 user:pass@；拆成无凭据地址与 --upstream-auth 参数。"""
    raw = str(upstream_url or "").strip()
    try:
        from urllib.parse import urlsplit, unquote
        u = urlsplit(raw)
        if u.scheme in ("http", "https") and u.hostname:
            host = "[%s]" % u.hostname if ":" in u.hostname else u.hostname
            port = u.port or (443 if u.scheme == "https" else 80)
            base = "%s://%s:%d" % (u.scheme, host, port)
            auth = ""
            if u.username is not None:
                auth = "%s:%s" % (unquote(u.username), unquote(u.password or ""))
            return base, auth
    except Exception:
        pass
    return raw, ""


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

    返回 (args, effective_upstream, router_obj)。router_obj 仅在 smart 且有上游时非 None；
    调用方必须保持该对象存活到 mitmdump 退出，并在退出时调用 close()。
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
        scheme = up.split("://", 1)[0].lower() if "://" in up else ""
        if scheme in ("socks5", "socks5h"):
            # mitmproxy 原生 upstream 模式不接受 socks5：复用内置分流器（全部走上游、失败不直连）
            if start_router is None:
                def start_router(upstream_url):
                    from proxy_router import start_proxy_router
                    return start_proxy_router(upstream_url, lambda host: True, fallback_direct=False)
            router = start_router(up)
            return args + ["--mode", "upstream:%s" % router.url], up, router
        base, auth = _split_upstream_auth(up)
        extra = ["--mode", "upstream:%s" % base]
        if auth:
            extra += ["--upstream-auth", auth]
        return args + extra, up, None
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
    try:
        args, effective_upstream, router = prepare_mitm_args(raw_args, mode, upstream)
        _write_route_state(mode, effective_upstream,
                           router_port=int(getattr(router, "port", 0) or 0),
                           port=_listen_port_from_args(args))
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