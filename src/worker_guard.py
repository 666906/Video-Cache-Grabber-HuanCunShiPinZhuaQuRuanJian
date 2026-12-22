# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""自动恢复：视频保存服务意外退出时，自动结束仍指向失效代理的抖音与 Edge/Chrome，
并用普通模式重新启动（浏览器保留登录态和标签页），同时清理网页视频保存任务。

由主程序用便携 runtime 的 pythonw.exe 拉起，仅依赖标准库 + psutil。
不修改系统代理。
"""
import argparse
import ctypes
import ctypes.wintypes as _wt
import os
import re
import socket
import subprocess
import time

import psutil

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
BROWSER_PROC = {"edge": "msedge.exe", "chrome": "chrome.exe"}
_BROWSER_WINDOWLESS = ("--no-startup-window", "--headless", "--crashpad-handler", "--type=")


def _visible_window_pids():
    """返回拥有可见顶层窗口的 PID 集合；非 Windows 或枚举失败返回 None。"""
    if os.name != "nt":
        return None
    try:
        user32 = ctypes.windll.user32
        try:
            dwmapi = ctypes.windll.dwmapi
        except Exception:
            dwmapi = None
        pids = set()
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, _wt.HWND, _wt.LPARAM)

        def _cb(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                if dwmapi is not None:
                    cloaked = ctypes.c_int(0)
                    try:
                        if (dwmapi.DwmGetWindowAttribute(_wt.HWND(hwnd), 14, ctypes.byref(cloaked),
                                                         ctypes.sizeof(cloaked)) == 0
                                and cloaked.value):
                            return True
                    except Exception:
                        pass
                title_len = int(user32.GetWindowTextLengthW(hwnd) or 0)
                cls_buf = ctypes.create_unicode_buffer(128)
                try:
                    user32.GetClassNameW(hwnd, cls_buf, 128)
                except Exception:
                    pass
                if title_len <= 0 and "Chrome_WidgetWin" not in cls_buf.value:
                    return True
                pid = _wt.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value:
                    pids.add(int(pid.value))
            except Exception:
                pass
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return pids
    except Exception:
        return None


def browser_had_visible_window(main_procs, cmdline_fn, visible_pids=None):
    """判断即将被清理的浏览器进程里是否有“用户真正打开的窗口”。
    只有确实有可见窗口才在服务退出后自动重启；后台/启动增强残留进程只清理、不拉起窗口。"""
    eligible = [p for p in (main_procs or [])
                if not any(f in str(cmdline_fn(p) or "").lower() for f in _BROWSER_WINDOWLESS)]
    if not eligible:
        return False
    if visible_pids is None:
        return True
    for p in eligible:
        try:
            pid = int(getattr(p, "pid", 0) or 0)
        except Exception:
            pid = 0
        if pid > 0 and pid in visible_pids:
            return True
    return False

def douyin_had_visible_window(main_procs, cmdline_fn, visible_pids=None):
    """抖音客户端是否确有用户可见窗口；仅托盘/后台驻留时只清理，不自动重启弹窗。"""
    eligible = [p for p in (main_procs or []) if "--type=" not in str(cmdline_fn(p) or "")]
    if not eligible:
        return False
    if visible_pids is None:
        return True
    for p in eligible:
        try:
            pid = int(getattr(p, "pid", 0) or 0)
        except Exception:
            pid = 0
        if pid > 0 and pid in visible_pids:
            return True
    return False


_PROXY_PORT_RE = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\]):(\d+)(?!\d)", re.I)


def _proxy_url(host, port):
    h = str(host or "127.0.0.1").strip()
    if h in ("", "0.0.0.0", "::"):
        h = "127.0.0.1"
    if ":" in h and not h.startswith("["):
        h = "[" + h + "]"
    return f"http://{h}:{int(port)}"


def proxy_port_from_cmdline(cmd):
    """从命令行里解析 --proxy-server=... 的本地端口；无代理返回 0。"""
    s = str(cmd or "")
    for m in re.finditer(r"--proxy-server=(?:\"[^\"]*\"|'[^']*'|\S+)", s, re.I):
        seg = m.group(0)
        mp = _PROXY_PORT_RE.search(seg)
        if mp:
            try:
                return int(mp.group(1))
            except Exception:
                continue
    return 0


def _listener_pid_on(port):
    """返回监听指定本地端口的进程 PID；拿不到返回 0。"""
    try:
        for c in psutil.net_connections(kind="tcp"):
            try:
                if c.status == psutil.CONN_LISTEN and c.laddr and int(c.laddr.port) == int(port) and c.pid:
                    return int(c.pid)
            except Exception:
                continue
    except Exception:
        pass
    return 0


def _is_our_mitm_process(pid, data_dir=""):
    """判断进程是不是本数据目录下的 worker_mitm（避免把恰好占用同端口的外部程序当保存服务）。"""
    if not pid or int(pid) <= 0:
        return False
    try:
        cmd = " ".join(psutil.Process(int(pid)).cmdline() or []).lower()
    except Exception:
        return False
    if "worker_mitm.py" not in cmd and not ("mitmdump" in cmd and "capture_addon" in cmd):
        return False
    dl = str(data_dir or "").lower()
    if dl and dl not in cmd:
        return False
    return True


def listener_is_ours(owner_pid, mitm_pid, data_dir=""):
    """端口监听者归属校验：指定了本软件 worker PID 时必须匹配，或监听者确为本数据目录 worker。"""
    owner_pid = int(owner_pid or 0)
    mitm_pid = int(mitm_pid or 0)
    if owner_pid <= 0:
        return False
    if mitm_pid > 0 and owner_pid == mitm_pid:
        return True
    return _is_our_mitm_process(owner_pid, data_dir)


class DouyinLaunchWatcher:
    """等待用户自己打开抖音，然后触发一次性切到 --proxy-server 模式。

    设计约束：
    - 绝不会因为“开启自动保存”而主动拉起抖音；
    - 启动时已经存在的普通模式抖音（创建时间 <= start_ts）列入忽略名单，不关闭、不重启；
    - 用户关闭旧抖音后重新打开（新 PID/新创建时间），才调用 on_switch()；
    - 切换后等待带当前端口代理的抖音主进程出现；超时或失败只记日志并冷却，不循环弹窗。
    """

    def __init__(self, port, exe, start_ts=0.0, list_main=None, on_switch=None, log=None, now=None):
        self.port = int(port)
        self.exe = exe or ""
        self.start_ts = float(start_ts or 0.0)
        self.list_main = list_main or (lambda: [])
        self.on_switch = on_switch or (lambda: False)
        self._log = log or (lambda _s: None)
        self._now = now or time.time
        self.ignored = set()
        self.initialized = False
        self.pending = False
        self.pending_until = 0.0
        self.cooldown_until = 0.0
        self.switch_count = 0

    @staticmethod
    def _key(m):
        try:
            return (int(m.get("pid") or 0), round(float(m.get("created") or 0.0), 3))
        except Exception:
            return (0, 0.0)

    def _on_port(self, cmd):
        return proxy_port_from_cmdline(cmd) == self.port

    def poll(self):
        now = self._now()
        mains = [m for m in (self.list_main() or []) if isinstance(m, dict)]
        alive = {self._key(m) for m in mains}
        self.ignored &= alive
        proxied = [m for m in mains if self._on_port(m.get("cmdline") or "")]
        unproxied = [m for m in mains if not self._on_port(m.get("cmdline") or "")]
        if not self.initialized:
            for m in unproxied:
                created = float(m.get("created") or 0.0)
                if self.start_ts <= 0 or created <= 0 or created <= self.start_ts + 0.5:
                    self.ignored.add(self._key(m))
            self.initialized = True
        else:
            for m in unproxied:
                created = float(m.get("created") or 0.0)
                if self.start_ts > 0 and created > 0 and created <= self.start_ts + 0.5:
                    self.ignored.add(self._key(m))
        if self.pending:
            if proxied:
                self.pending = False
                self._log("检测到你打开的抖音已进入自动保存模式")
                return "capturing"
            if now < self.pending_until:
                return "switching"
            self.pending = False
            self.cooldown_until = now + 8.0
            for m in unproxied:
                self.ignored.add(self._key(m))
            self._log("自动切换抖音超时：没有检测到带保存代理的抖音进程；请关闭抖音后重新打开再试")
            return "timeout"
        if proxied:
            return "capturing"
        if now < self.cooldown_until:
            return "cooldown"
        fresh = [m for m in unproxied
                 if self._key(m) not in self.ignored and self._key(m)[0] > 0]
        if not fresh:
            return "idle"
        self._log("检测到你手动打开了抖音，正在自动切换为自动保存模式…")
        try:
            ok = bool(self.on_switch())
        except Exception as e:
            self._log(f"自动切换抖音失败：{e}")
            ok = False
        if ok:
            self.pending = True
            self.switch_count += 1
            self.pending_until = self._now() + 12.0
            return "switching"
        for m in unproxied:
            self.ignored.add(self._key(m))
        self.cooldown_until = now + 10.0
        self._log("自动切换抖音失败：请关闭抖音后重新打开再试")
        return "failed"


def _detect_browser_path(exe, key):
    if exe and os.path.isfile(exe):
        return exe
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", "")
    cands = []
    if key == "edge":
        cands = [os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe"),
                 os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"),
                 os.path.join(local, "Microsoft", "Edge", "Application", "msedge.exe")]
    elif key == "chrome":
        cands = [os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"),
                 os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe"),
                 os.path.join(local, "Google", "Chrome", "Application", "chrome.exe")]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--douyin-exe", required=True)
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--conf-dir", default="")
    ap.add_argument("--mitm-pid", type=int, default=0)
    ap.add_argument("--browser-edge", default="")
    ap.add_argument("--browser-chrome", default="")
    ap.add_argument("--watch-douyin", action="store_true")
    ap.add_argument("--no-recover-service", action="store_true")
    ap.add_argument("--start-ts", type=float, default=0.0)
    args = ap.parse_args()

    logs = os.path.join(args.data_dir, "logs")
    try:
        os.makedirs(logs, exist_ok=True)
    except Exception:
        pass
    log_path = os.path.join(logs, "guard.log")

    def log(msg):
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")
        except Exception:
            pass

    def port_ok():
        try:
            with socket.create_connection((args.host, args.port), timeout=0.8):
                return True
        except Exception:
            return False

    def mitm_alive():
        if args.mitm_pid <= 0:
            return True
        try:
            p = psutil.Process(args.mitm_pid)
            return p.is_running() and p.status() != psutil.STATUS_ZOMBIE
        except Exception:
            return False

    base = os.path.basename(args.douyin_exe or "douyin.exe").lower()
    data_low = args.data_dir.lower()

    def ping():
        if not port_ok() or not mitm_alive():
            return False
        owner = _listener_pid_on(args.port)
        if args.mitm_pid > 0 and owner <= 0:
            # 极少数拿不到端口 PID 的情况：已确认本软件 worker 存活且端口可连接
            return True
        return listener_is_ours(owner, args.mitm_pid, args.data_dir)

    def procs_by_name(name):
        res = []
        for p in psutil.process_iter(["pid", "name"]):
            try:
                if (p.info.get("name") or "").lower() == name:
                    res.append(p)
            except Exception:
                pass
        return res

    def cmdline(p):
        try:
            return " ".join(p.cmdline() or [])
        except Exception:
            return ""

    def kill_all(procs, timeout=4.0):
        for p in procs:
            try:
                p.terminate()
            except Exception:
                pass
        end = time.time() + timeout
        while time.time() < end:
            alive = False
            for p in procs:
                try:
                    if p.is_running() and p.status() != psutil.STATUS_ZOMBIE:
                        alive = True
                        break
                except Exception:
                    pass
            if not alive:
                break
            time.sleep(0.15)
        for p in procs:
            try:
                if p.is_running():
                    p.kill()
            except Exception:
                pass
        time.sleep(0.3)

    def _port_ours_or_dead(port):
        """判断一个本地代理端口是否属于本软件：当前端口、我们的 worker 在监听、或已无人监听（残留死代理）。"""
        if port <= 0:
            return False
        if port == args.port:
            return True
        owner = _listener_pid_on(port)
        if owner <= 0:
            return True  # 端口没人监听 → 我们退出后的死代理残留
        return _is_our_mitm_process(owner, args.data_dir)

    def restore_douyin():
        procs = procs_by_name(base) if base else []
        if not procs:
            return False
        proxied = [p for p in procs if "--type=" not in cmdline(p)
                   and _port_ours_or_dead(proxy_port_from_cmdline(cmdline(p)))]
        if not proxied:
            return False
        visible = _visible_window_pids()
        was_open = douyin_had_visible_window(proxied, cmdline, visible)
        log(f"发现 {len(proxied)} 个自动保存模式抖音主进程、共 {len(procs)} 个抖音进程，正在结束…")
        kill_all(procs, 4.0)
        time.sleep(0.7)
        if not was_open:
            log("抖音仅有后台/托盘进程，已清理；不会自动拉起抖音窗口。")
            return True
        exe = args.douyin_exe
        if not os.path.isfile(exe):
            log(f"找不到抖音程序，未重启：{exe}")
            return True
        try:
            subprocess.Popen([exe], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                             close_fds=True)
            log("抖音已用普通模式重新启动，联网恢复。")
        except Exception as e:
            log(f"重启抖音失败：{e}")
        return True

    def restore_browsers():
        did = False
        paths = {"edge": _detect_browser_path(args.browser_edge, "edge"),
                 "chrome": _detect_browser_path(args.browser_chrome, "chrome")}
        visible = _visible_window_pids()
        for key, proc_name in BROWSER_PROC.items():
            procs = procs_by_name(proc_name)
            if not procs:
                continue
            proxied = [p for p in procs if "--type=" not in cmdline(p)
                       and _port_ours_or_dead(proxy_port_from_cmdline(cmdline(p)))]
            if not proxied:
                continue
            was_open = browser_had_visible_window(proxied, cmdline, visible)
            did = True
            log(f"发现 {len(proxied)} 个自动保存模式 {key} 进程，正在关闭并恢复为普通联网…")
            kill_all(procs, 4.0)
            # 清掉可能延迟退出的残留进程
            time.sleep(0.5)
            left = procs_by_name(proc_name)
            if left:
                kill_all(left, 2.0)
            if not was_open:
                log(f"{key} 仅有后台残留进程，已清理；不会自动拉起浏览器窗口。")
                continue
            exe = paths.get(key) or ""
            if not os.path.isfile(exe):
                log(f"找不到 {key} 程序，无法自动重启：{exe}")
                continue
            try:
                subprocess.Popen([exe, "--restore-last-session", "--no-first-run", "--no-default-browser-check"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                                 close_fds=True)
                log(f"{key} 已用普通模式重新启动（尝试恢复标签页）。")
                time.sleep(0.6)
            except Exception as e:
                log(f"重启 {key} 失败：{e}")
        return did

    def kill_browser_workers():
        killed = 0
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                cmd = " ".join(p.info.get("cmdline") or [])
                low = cmd.lower()
                if "cmd.exe" in (p.info.get("name") or "").lower():
                    continue
                if "browser_worker.py" in low and data_low in low:
                    kill_all([p], 2.0)
                    killed += 1
            except Exception:
                pass
        return killed

    def list_douyin_main():
        """返回抖音主进程（排除 --type= 渲染/GPU 子进程），带创建时间供判断是否启动前已存在。"""
        res = []
        for p in psutil.process_iter(["pid", "name", "cmdline", "create_time"]):
            try:
                info = p.info
                if (info.get("name") or "").lower() != base:
                    continue
                cmd = " ".join(info.get("cmdline") or [])
                if "--type=" in cmd:
                    continue
                created = info.get("create_time")
                if created is None:
                    try:
                        created = p.create_time()
                    except Exception:
                        created = 0.0
                res.append({"pid": int(info.get("pid") or p.pid), "cmdline": cmd,
                            "created": float(created or 0.0)})
            except Exception:
                pass
        return res

    def switch_to_proxy():
        """结束用户刚打开的普通模式抖音，仅这一次用 --proxy-server 重新启动。"""
        exe = args.douyin_exe
        if not base or not os.path.isfile(exe):
            log(f"找不到抖音程序，无法自动切换：{exe}")
            return False
        procs = procs_by_name(base)
        if procs:
            log(f"正在关闭普通模式抖音（{len(procs)} 个进程）并切换为自动保存模式（端口 {args.port}）…")
            kill_all(procs, 4.0)
            time.sleep(0.6)
            left = procs_by_name(base)
            if left:
                kill_all(left, 2.0)
        if procs_by_name(base):
            log("抖音未能完全关闭，本次自动切换中止。")
            return False
        if not ping():
            log("视频保存服务已退出，取消本次抖音自动切换。")
            return False
        url = _proxy_url(args.host, args.port)
        try:
            subprocess.Popen([exe, "--proxy-server=" + url], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=CREATE_NO_WINDOW, close_fds=True,
                             cwd=os.path.dirname(exe) or None)
            log(f"已重新启动抖音（自动保存模式，{url}）。")
            return True
        except Exception as e:
            log(f"重新启动抖音失败：{e}")
            return False

    watcher = None
    if args.watch_douyin and base and args.douyin_exe:
        watcher = DouyinLaunchWatcher(args.port, args.douyin_exe, start_ts=args.start_ts,
                                      list_main=list_douyin_main, on_switch=switch_to_proxy, log=log)
        log("抖音自动接管监视已启动：不会主动弹出抖音；只有你自己打开抖音时才自动切换为自动保存模式。")

    # 等主程序把视频保存服务拉起（最多 8 秒）；服务已就绪时立刻进入监视循环
    t0 = time.time()
    while time.time() - t0 < 8.0 and not ping():
        time.sleep(0.25)

    fails = 0
    while True:
        time.sleep(0.8)
        if ping():
            fails = 0
            if watcher is not None:
                try:
                    watcher.poll()
                except Exception as e:
                    log(f"抖音自动接管检查出错：{e}")
            continue
        fails += 1
        if args.no_recover_service:
            if fails >= 3:
                log("视频保存服务已退出，抖音自动接管监视结束。")
                return 0
            continue
        if fails < 2:
            continue
        log("检测到视频保存服务已退出，开始恢复抖音与浏览器为普通联网…")
        try:
            restored = False
            n = kill_browser_workers()
            if n:
                log(f"已清理 {n} 个网页视频保存任务。")
            restored = restore_douyin() or restored
            restored = restore_browsers() or restored
            if not restored:
                log("当前没有仍挂在代理上的抖音或浏览器，无需恢复。")
            else:
                log("恢复完成，网络已恢复正常。")
            return 0
        except Exception as e:
            log(f"恢复过程中出错：{e}")
            return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0)
