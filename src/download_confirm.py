# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""大文件下载前询问用户确认（跨进程文件握手，默认阈值 1 GB）。

设计：
  - worker / mitmproxy 插件 / 下载线程在发现文件将超过阈值时写入
    `<capture_root>/_large_confirm/req-<id>.json`，然后轮询 `ans-<id>.json`；
  - 主程序 GUI 的定时轮询读取请求并弹窗询问，用户选择后写回应答；
  - 子进程（worker_download / yt-dlp 等）可暂停进程等待确认，避免用户在
    思考期间继续下载浪费流量（yt-dlp 通过挂起/恢复进程实现）；
  - 环境变量：
      DY_LARGE_CONFIRM_BYTES  覆盖阈值（字节；0 = 不询问）
      DY_AUTO_CONFIRM_LARGE   1/0 = 跳过弹窗自动同意/拒绝（测试用）
      DY_CONFIRM_TIMEOUT      等待应答秒数（默认 300）
      DY_CONFIRM_DIR          覆盖确认目录（测试用）
"""
import json
import os
import re
import shutil
import signal
import time
import uuid

DEFAULT_CONFIRM_BYTES = 1024 ** 3  # 1 GB（1024^3 字节）
MIN_FREE_BYTES = 64 * 1024 ** 2
DEFAULT_CONFIRM_TIMEOUT = 300.0


def format_size(n):
    try:
        v = float(n or 0)
    except Exception:
        v = 0.0
    if v < 1024:
        return "%d B" % int(v)
    for unit in ("KB", "MB", "GB", "TB"):
        v /= 1024.0
        if v < 1024 or unit == "TB":
            return "%.2f %s" % (v, unit)
    return "%.2f TB" % v


def confirm_dir():
    d = (os.environ.get("DY_CONFIRM_DIR") or "").strip()
    if not d:
        root = (os.environ.get("DY_CAPTURE_ROOT") or "").strip()
        if not root:
            data = (os.environ.get("DY_DATA_DIR") or "").strip()
            if not data:
                data = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                                    "DouyinVideoHelper")
            root = os.path.join(data, "capture")
        d = os.path.join(root, "_large_confirm")
    os.makedirs(d, exist_ok=True)
    return d


def threshold_bytes():
    raw = os.environ.get("DY_LARGE_CONFIRM_BYTES")
    if raw is not None and str(raw).strip() != "":
        try:
            return max(0, int(float(raw)))
        except Exception:
            pass
    return DEFAULT_CONFIRM_BYTES


def needs_confirm(size_bytes):
    th = threshold_bytes()
    try:
        size = int(size_bytes or 0)
    except Exception:
        return False
    return th > 0 and size > th


def threshold_text():
    """当前确认阈值的可读文本；默认 1 GB，测试/覆盖阈值时如实显示，避免提示里写死 1 GB。"""
    th = threshold_bytes()
    for unit, size in (("TB", 1024 ** 4), ("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if th >= size and th % size == 0:
            return "%d %s" % (th // size, unit)
    return format_size(th)


def declined_message(size_bytes, reason="denied"):
    sz = format_size(size_bytes)
    if reason == "cancelled":
        return "已取消下载"
    lim = threshold_text()
    if reason == "timeout":
        return "等待用户确认超时（文件约 %s，超过 %s），已取消下载" % (sz, lim)
    if reason == "auto-deny":
        return "用户取消下载（文件约 %s，超过 %s）" % (sz, lim)
    return "用户取消下载（文件约 %s，超过 %s）" % (sz, lim)


def request_confirmation(size_bytes, title="", site="", kind="", timeout=None, cancel_event=None):
    """请求用户确认是否继续下载。返回 (allowed, reason)。
    reason: below-threshold / auto-allow / auto-deny / unavailable / allowed / denied / timeout / cancelled。"""
    if not needs_confirm(size_bytes):
        return True, "below-threshold"
    auto = os.environ.get("DY_AUTO_CONFIRM_LARGE")
    if auto is not None and str(auto).strip() != "":
        if str(auto).strip().lower() in ("1", "true", "yes", "on"):
            return True, "auto-allow"
        return False, "auto-deny"
    try:
        root = confirm_dir()
    except Exception:
        # 确认目录不可用时失败关闭：超过阈值的大文件下载不再静默放行。
        return False, "unavailable"
    rid = "%d_%s" % (os.getpid(), uuid.uuid4().hex[:12])
    req_path = os.path.join(root, "req-%s.json" % rid)
    ans_path = os.path.join(root, "ans-%s.json" % rid)
    payload = {
        "id": rid,
        "bytes": int(size_bytes or 0),
        "size_text": format_size(size_bytes),
        "title": str(title or "")[:160],
        "site": str(site or "")[:60],
        "kind": str(kind or ""),
        "pid": os.getpid(),
        "ts": time.time(),
    }
    try:
        tmp = req_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, req_path)
    except Exception:
        return False, "unavailable"
    if timeout is None:
        try:
            timeout = float(os.environ.get("DY_CONFIRM_TIMEOUT") or DEFAULT_CONFIRM_TIMEOUT)
        except Exception:
            timeout = DEFAULT_CONFIRM_TIMEOUT
    deadline = time.time() + max(0.05, timeout)
    allow = False
    reason = "timeout"
    try:
        while time.time() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                allow, reason = False, "cancelled"
                break
            if os.path.exists(ans_path):
                try:
                    with open(ans_path, "r", encoding="utf-8") as f:
                        ans = json.load(f)
                    allow = bool(ans.get("allow"))
                    reason = "allowed" if allow else "denied"
                except Exception:
                    allow, reason = False, "denied"
                break
            time.sleep(0.15)
    finally:
        for p in (req_path, ans_path, req_path + ".tmp"):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass
    return allow, reason


def process_alive(pid):
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    try:
        import psutil
        return bool(psutil.pid_exists(pid))
    except Exception:
        pass
    if os.name == "nt":
        try:
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            if h:
                ctypes.windll.kernel32.CloseHandle(h)
                return True
            return False
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def pending_requests(root=None):
    """列出待确认请求 [(path, data)]，按时间升序；顺带清理超时陈旧或进程已退出的请求。"""
    try:
        root = root or confirm_dir()
        names = os.listdir(root)
    except Exception:
        return []
    out = []
    now = time.time()
    for n in names:
        if not n.startswith("req-") or not n.endswith(".json"):
            continue
        p = os.path.join(root, n)
        try:
            if os.path.getmtime(p) < now - 900:
                try:
                    os.remove(p)
                except Exception:
                    pass
                continue
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                _pid = d.get("pid")
                if _pid and not process_alive(_pid):
                    try:
                        os.remove(p)
                    except Exception:
                        pass
                    continue
                out.append((p, d))
        except Exception:
            continue
    out.sort(key=lambda x: float(x[1].get("ts") or 0))
    return out


def cleanup_stale_answers(root=None):
    try:
        root = root or confirm_dir()
        names = os.listdir(root)
    except Exception:
        return
    now = time.time()
    for n in names:
        if not (n.startswith("ans-") or n.endswith(".tmp")):
            continue
        p = os.path.join(root, n)
        try:
            if os.path.getmtime(p) < now - 300:
                os.remove(p)
        except Exception:
            pass


def write_answer(root, req_path, allow):
    """供 GUI 调用：读取请求 ID 并写回应答文件。成功返回 True。"""
    try:
        with open(req_path, "r", encoding="utf-8") as f:
            req = json.load(f)
        rid = str(req.get("id") or "")
        # 请求文件内容可能来自同机其它进程：只接受安全字符，禁止路径分隔符/..
        if not rid or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", rid):
            return False
        root_abs = os.path.abspath(root or ".")
        ans_path = os.path.join(root_abs, "ans-%s.json" % rid)
        if os.path.dirname(os.path.abspath(ans_path)) != root_abs:
            return False
        tmp = ans_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"id": rid, "allow": bool(allow), "ts": time.time()}, f)
        os.replace(tmp, ans_path)
        try:
            os.remove(req_path)
        except Exception:
            pass
        return True
    except Exception:
        return False


def pause_process(proc_or_pid):
    """挂起进程（用于 yt-dlp 等待用户确认期间暂停下载）。返回恢复令牌或 None。"""
    pid = getattr(proc_or_pid, "pid", proc_or_pid)
    if not pid:
        return None
    try:
        import psutil
        p = psutil.Process(int(pid))
        p.suspend()
        return ("psutil", p)
    except Exception:
        pass
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x0800, False, int(pid))  # PROCESS_SUSPEND_RESUME
            if h:
                fn = ctypes.windll.ntdll.NtSuspendProcess
                fn.argtypes = [ctypes.c_void_p]
                fn.restype = ctypes.c_long
                if fn(h) == 0:
                    return ("nt", h)
                k32.CloseHandle(h)
        except Exception:
            pass
        return None
    try:
        os.kill(int(pid), signal.SIGSTOP)
        return ("sig", int(pid))
    except Exception:
        return None


def resume_process(token):
    if not token:
        return
    try:
        kind, obj = token
        if kind == "psutil":
            obj.resume()
        elif kind == "nt":
            import ctypes
            fn = ctypes.windll.ntdll.NtResumeProcess
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = ctypes.c_long
            fn(obj)
            ctypes.windll.kernel32.CloseHandle(obj)
        elif kind == "sig":
            os.kill(obj, signal.SIGCONT)
    except Exception:
        pass


def maybe_pause_and_confirm(proc, size_bytes, title="", site="", kind="",
                            cancel_event=None, timeout=None):
    """暂停 proc → 询问用户 → 恢复 proc。返回 (allowed, reason)。"""
    token = pause_process(proc)
    try:
        return request_confirmation(size_bytes, title=title, site=site, kind=kind,
                                    cancel_event=cancel_event, timeout=timeout)
    finally:
        resume_process(token)


def parse_ytdlp_total(line):
    """从 yt-dlp 输出行解析文件总大小（字节）。支持 before_dl 标记与下载进度行。"""
    s = str(line or "").strip()
    if s.startswith("__DY_SIZE__:"):
        tok = s[len("__DY_SIZE__:"):].strip()
        tok = tok.split()[0] if tok else ""
        try:
            return max(0, int(float(tok)))
        except Exception:
            return 0
    if "[download]" not in s or " of " not in s:
        return 0
    m = re.search(r"\[download\][^\r\n]*?\bof\s+~?\s*([\d.]+)\s*(TiB|GiB|MiB|KiB|GB|MB|KB|B)\b", s)
    if not m:
        return 0
    try:
        val = float(m.group(1))
        unit = m.group(2)
        mul = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "TiB": 1024 ** 4,
               "KB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3}[unit]
        return int(val * mul)
    except Exception:
        return 0


def disk_space_problem(path, remaining_bytes=0):
    """检查目标目录剩余空间；足够返回 ''，不足返回中文错误文本。"""
    try:
        free = shutil.disk_usage(os.path.dirname(os.path.abspath(path)) or ".").free
    except Exception:
        return ""
    try:
        rem = max(0, int(remaining_bytes or 0))
    except Exception:
        rem = 0
    if free < rem + MIN_FREE_BYTES:
        return "磁盘空间不足：还需要约 %s，可用 %s" % (format_size(rem), format_size(free))
    return ""