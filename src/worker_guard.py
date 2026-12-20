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
import os
import re
import socket
import subprocess
import time

import psutil

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
BROWSER_PROC = {"edge": "msedge.exe", "chrome": "chrome.exe"}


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

    def ping():
        return mitm_alive() and port_ok()

    base = os.path.basename(args.douyin_exe or "douyin.exe").lower()
    proxy_re = re.compile(re.escape("--proxy-server=") + r"(?:https?://)?(?:127\.0\.0\.1|localhost):%d" % args.port, re.I)
    data_low = args.data_dir.lower()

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

    def restore_douyin():
        procs = procs_by_name(base) if base else []
        if not procs:
            return False
        proxied = [p for p in procs if "--type=" not in cmdline(p) and proxy_re.search(cmdline(p))]
        if not proxied:
            return False
        log(f"发现 {len(proxied)} 个自动保存模式抖音主进程、共 {len(procs)} 个抖音进程，正在结束…")
        kill_all(procs, 4.0)
        time.sleep(0.7)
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
        for key, proc_name in BROWSER_PROC.items():
            procs = procs_by_name(proc_name)
            if not procs:
                continue
            proxied = [p for p in procs if "--type=" not in cmdline(p) and proxy_re.search(cmdline(p))]
            if not proxied:
                continue
            did = True
            log(f"发现 {len(proxied)} 个自动保存模式 {key} 进程，正在关闭并恢复为普通联网…")
            kill_all(procs, 4.0)
            # 清掉可能延迟退出的残留进程
            time.sleep(0.5)
            left = procs_by_name(proc_name)
            if left:
                kill_all(left, 2.0)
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

    # 等主程序把抖音/浏览器以自动保存模式拉起（最多 20 秒）
    t0 = time.time()
    while time.time() - t0 < 20:
        if not ping():
            break
        time.sleep(1.0)

    fails = 0
    while True:
        time.sleep(1.2)
        if ping():
            fails = 0
            continue
        fails += 1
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
