# -*- coding: utf-8 -*-
"""B3：API / MCP 共享的后台下载任务（线程 + 取消 + 进度查询）。

默认同步接口保持兼容；显式 async/background 时才创建后台任务。任务只在当前
进程内存保留最近 200 条，不落盘，避免把含签名 token 的源 URL 写入日志/历史。
"""
from __future__ import annotations

import inspect
import ntpath
import os
import posixpath
import threading
import time
import urllib.parse
import uuid

DOWNLOAD_SLOTS = threading.Semaphore(2)
_TASKS = {}
_TASKS_LOCK = threading.Lock()
_MAX_TASKS = 200
_TERMINAL = ("done", "failed", "cancelled")


def _now():
    return time.time()


def redact_url(url):
    """默认脱敏：去掉 userinfo/query/fragment，只保留协议、主机与路径。"""
    s = str(url or "").strip()
    if not s:
        return ""
    try:
        u = urllib.parse.urlsplit(s)
        host = u.hostname or ""
        if ":" in host and not host.startswith("["):
            host = "[%s]" % host
        netloc = host
        if u.port:
            netloc += ":%d" % u.port
        path = u.path or ""
        out = "%s://%s%s" % (u.scheme, netloc, path) if u.scheme and netloc else path
        if u.query:
            out += "?<redacted>"
        return out
    except Exception:
        return s.split("?", 1)[0].split("#", 1)[0]


def redact_path(path):
    """默认脱敏：只保留文件名，不暴露用户目录结构。"""
    s = str(path or "").strip()
    if not s:
        return ""
    base = ntpath.basename(s) if ("\\" in s or ":" in s[:3]) else posixpath.basename(s)
    base = base or os.path.basename(s.replace("\\", "/"))
    return ("…" + os.sep + base) if base and base != s.replace("\\", "/") else base


def redact_task_record(item, reveal=False):
    if not isinstance(item, dict) or reveal:
        return item
    out = dict(item)
    for key in ("url", "page_url", "source_url", "target", "cached_m3u8"):
        if isinstance(out.get(key), str) and out.get(key):
            out[key] = redact_url(out[key])
    for key in ("file", "path", "out_dir", "save_dir"):
        if isinstance(out.get(key), str) and out.get(key):
            out[key] = redact_path(out[key])
    return out


class DownloadTask:
    def __init__(self, url, cfg):
        self.id = "dl-" + uuid.uuid4().hex[:12]
        self.url = str(url or "")
        self.cfg = dict(cfg or {})
        self.status = "queued"
        self.created = _now()
        self.started = 0.0
        self.finished = 0.0
        self.ok = False
        self.message = ""
        self.file = ""
        self.error = ""
        self.cancel_event = threading.Event()
        self.proc_holder = {}
        self._slot_held = True
        self.thread = None

    def public(self, reveal=False):
        d = {
            "task_id": self.id,
            "status": self.status,
            "created": round(self.created, 3),
            "started": round(self.started, 3) if self.started else 0,
            "finished": round(self.finished, 3) if self.finished else 0,
            "elapsed": round((self.finished or _now()) - (self.started or self.created), 2),
            "ok": bool(self.ok),
            "message": str(self.message or "")[:600],
            "error": str(self.error or "")[:600],
            "source_url": self.url if reveal else redact_url(self.url),
            "file": self.file if reveal else redact_path(self.file),
            "cancel_requested": bool(self.cancel_event.is_set()),
        }
        return d


def _call_download(url, cfg, cancel_event, proc_holder):
    import app_core as core
    fn = core.run_link_download
    supports = False
    try:
        params = inspect.signature(fn).parameters
        supports = ("cancel_event" in params or
                    any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()))
    except Exception:
        supports = False
    if supports:
        return fn(url, cfg, cancel_event=cancel_event, proc_holder=proc_holder)
    return fn(url, cfg)


def _terminate_proc(holder):
    if not isinstance(holder, dict):
        return
    proc = holder.get("proc")
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
    except Exception:
        pass


def _run_task(task):
    task.started = _now()
    task.status = "running"
    if task.cancel_event.is_set():
        task.status = "cancelled"
        task.message = "cancelled"
        task.finished = _now()
        _release(task)
        return
    try:
        ok, msg, fp = _call_download(task.url, task.cfg, task.cancel_event, task.proc_holder)
        task.ok = bool(ok)
        task.message = str(msg or "")
        task.file = str(fp or "")
    except Exception as e:
        task.ok = False
        task.error = repr(e)[:400]
        task.message = "error: " + task.error
    finally:
        if task.cancel_event.is_set():
            task.status = "cancelled"
            task.ok = False
            if not task.message:
                task.message = "cancelled"
        else:
            task.status = "done" if task.ok else "failed"
        task.finished = _now()
        _release(task)


def _release(task):
    if task._slot_held:
        task._slot_held = False
        try:
            DOWNLOAD_SLOTS.release()
        except Exception:
            pass


def _prune_locked():
    if len(_TASKS) <= _MAX_TASKS:
        return
    finished = [(t.finished or t.created, tid) for tid, t in _TASKS.items()
                if t.status in _TERMINAL]
    finished.sort()
    while len(_TASKS) > _MAX_TASKS and finished:
        _, tid = finished.pop(0)
        _TASKS.pop(tid, None)


def start_download_task(url, cfg):
    """创建后台任务并立即返回公开字典；并发槽满时抛 RuntimeError('busy')。"""
    if not DOWNLOAD_SLOTS.acquire(blocking=False):
        raise RuntimeError("too many concurrent downloads (max 2)")
    task = DownloadTask(url, cfg)
    task.thread = threading.Thread(target=_run_task, args=(task,), name="vcg-api-dl-" + task.id,
                                   daemon=True)
    with _TASKS_LOCK:
        _TASKS[task.id] = task
        _prune_locked()
    task.thread.start()
    return task.public(reveal=True)


def get_task(task_id, reveal=False):
    with _TASKS_LOCK:
        task = _TASKS.get(str(task_id or ""))
        if task is None:
            return None
        return task.public(reveal=reveal)


def cancel_task(task_id):
    """请求取消；返回最新公开字典，任务不存在返回 None。"""
    with _TASKS_LOCK:
        task = _TASKS.get(str(task_id or ""))
        if task is None:
            return None
        if task.status in _TERMINAL:
            return task.public(reveal=True)
        task.cancel_event.set()
        if task.status == "queued":
            task.status = "cancelled"
            task.message = "cancelled"
            task.finished = _now()
            task._slot_held = False  # 线程尚未启动，由取消路径释放槽位
            try:
                DOWNLOAD_SLOTS.release()
            except Exception:
                pass
            return task.public(reveal=True)
        task.status = "cancelling"
        holder = task.proc_holder
    _terminate_proc(holder)
    with _TASKS_LOCK:
        return task.public(reveal=True)


def reset_tasks():
    with _TASKS_LOCK:
        for t in _TASKS.values():
            t.cancel_event.set()
            _release(t)
        _TASKS.clear()
