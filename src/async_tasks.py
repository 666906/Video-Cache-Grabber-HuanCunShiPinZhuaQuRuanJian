# -*- coding: utf-8 -*-
"""B3：API / MCP 共享的后台下载任务（线程 + 取消 + 进度查询）。

默认同步接口保持兼容；显式 async/background 时才创建后台任务。任务只在当前
进程内存保留最近 200 条，不落盘，避免把含签名 token 的源 URL 写入日志/历史。
"""
from __future__ import annotations

import contextvars
import inspect
import ntpath
import posixpath
import re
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
    """默认脱敏：去掉 userinfo/query/fragment，只保留协议、主机与路径；本地路径转 redact_path。"""
    s = str(url or "").strip()
    if not s:
        return ""
    if "://" not in s:
        return redact_path(s)
    try:
        u = urllib.parse.urlsplit(s)
        if not u.scheme or not u.netloc:
            return redact_path(s)
        host = u.hostname or ""
        if ":" in host and not host.startswith("["):
            host = "[%s]" % host
        netloc = host
        try:
            if u.port:
                netloc += ":%d" % u.port
        except Exception:
            pass
        path = u.path or ""
        out = "%s://%s%s" % (u.scheme, netloc, path)
        if u.query:
            out += "?<redacted>"
        return out
    except Exception:
        cleaned = s.split("?", 1)[0].split("#", 1)[0]
        cleaned = re.sub(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)[^/@]*@", r"\1", cleaned)
        return cleaned


def redact_path(path):
    """默认脱敏：先剥离 query/fragment 与盘符目录，只保留最终文件名，兼容 Windows 路径与 UNC。"""
    s = str(path or "").strip().strip('"').strip("'")
    if not s:
        return ""
    s = re.split(r"[?#]", s, 1)[0].strip()
    if not s:
        return ""
    if s.lower().startswith("file://"):
        try:
            s = urllib.parse.unquote(urllib.parse.urlsplit(s).path or "")
        except Exception:
            pass
    # 统一分隔符后取最终文件名（Windows 盘符/UNC/混合斜杠都安全）
    norm = s.replace("\\", "/").rstrip("/")
    base = posixpath.basename(norm)
    if not base:
        base = ntpath.basename(s.rstrip("\\/")) or ""
    if not base:
        return ""
    if norm == base:
        return base
    return "…/" + base


_CRED_RE = re.compile(
    r"(?i)\b(token|access_token|refresh_token|password|passwd|pwd|secret|client_secret|"
    r"cookie|set-cookie|authorization|api[_-]?key|signature|sig|x-vcg-token)\b"
    r"(\s*[:=]\s*)([^\s&;,\"'<>]+)")
_BEARER_RE = re.compile(r"(?i)(\bBearer\s+)([^\s\"',;]+)")
_URL_RE = re.compile(r"(?i)(?:https?|file)://[^\s\"'<>]+")
_WIN_PATH_RE = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]:[\\/]|\\\\)[^\s\"'<>|]+")
_POSIX_PATH_RE = re.compile(r"(?<![A-Za-z0-9:/])/(?:[^\s/\"'<>]+/)+[^\s\"'<>]*")


def redact_text(text):
    """对任意消息/错误文本做最小必要脱敏：URL 凭据、路径与常见凭据键值。

    先 URL/Windows 路径替换为私有区占位符，再跑凭据与 POSIX 路径正则，最后还原，
    避免已脱敏 URL 中的路径段被 POSIX 路径规则二次替换成 ``…/name``。
    """
    s = str(text or "")
    if not s:
        return ""
    saved = []

    def _hold(val):
        idx = len(saved)
        saved.append(val)
        return "\ue000%d\ue001" % idx

    def _u(m):
        raw = m.group(0)
        tail = ""
        while raw and raw[-1] in ".,;:)]}":
            tail = raw[-1] + tail
            raw = raw[:-1]
        return _hold(redact_url(raw)) + tail

    def _wp(m):
        return _hold(redact_path(m.group(0)))

    s = _URL_RE.sub(_u, s)
    s = _WIN_PATH_RE.sub(_wp, s)
    s = _BEARER_RE.sub(r"\1<redacted>", s)
    s = _CRED_RE.sub(r"\1\2<redacted>", s)
    s = _POSIX_PATH_RE.sub(_wp, s)
    for idx, val in enumerate(saved):
        s = s.replace("\ue000%d\ue001" % idx, val)
    return s


def redact_task_record(item, reveal=False):
    """返回脱敏后的任务/计划/队列记录（不修改原对象）；reveal=True 原样返回。"""
    if reveal or not isinstance(item, (dict, list, tuple)):
        return item

    url_keys = {"url", "page_url", "source_url", "target", "cached_m3u8", "link", "href",
                "media_url", "download_url", "stream_url", "origin_url", "referer"}
    path_keys = {"file", "path", "out_dir", "save_dir", "dir", "dest", "dest_dir",
                 "output", "output_path", "filepath", "filename", "link_dir", "download_dir",
                 "cwd", "cert_file"}

    def _walk(obj, depth=0):
        if depth > 10:
            return obj
        if isinstance(obj, dict):
            out = {}
            for k, v in obj.items():
                low = str(k).strip().lower()
                if isinstance(v, str) and v:
                    if low in url_keys:
                        out[k] = redact_url(v)
                    elif low in path_keys:
                        out[k] = redact_path(v)
                    else:
                        out[k] = redact_text(v)
                elif isinstance(v, (dict, list, tuple)):
                    out[k] = _walk(v, depth + 1)
                else:
                    out[k] = v
            return out
        if isinstance(obj, list):
            return [_walk(v, depth + 1) for v in obj]
        if isinstance(obj, tuple):
            return tuple(_walk(v, depth + 1) for v in obj)
        if isinstance(obj, str):
            return redact_text(obj)
        return obj

    return _walk(item)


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
            "message": (str(self.message or "") if reveal else redact_text(str(self.message or "")))[:600],
            "error": (str(self.error or "") if reveal else redact_text(str(self.error or "")))[:600],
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
    with _TASKS_LOCK:
        if task.status in _TERMINAL or task.cancel_event.is_set():
            if task.status not in _TERMINAL:
                task.status = "cancelled"
                task.message = "cancelled"
                task.finished = _now()
            task.ok = False
            _release(task)
            return
        task.started = _now()
        task.status = "running"
    try:
        ok, msg, fp = _call_download(task.url, task.cfg, task.cancel_event, task.proc_holder)
        with _TASKS_LOCK:
            if task.status in _TERMINAL:
                return
            task.ok = bool(ok)
            task.message = str(msg or "")
            task.file = str(fp or "")
    except Exception as e:
        with _TASKS_LOCK:
            if task.status in _TERMINAL:
                return
            task.ok = False
            task.error = repr(e)[:400]
            task.message = "error: " + task.error
    finally:
        with _TASKS_LOCK:
            if task.status not in _TERMINAL:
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
    # 优先淘汰已结束的最旧任务；若全部仍在运行，也必须有界淘汰最旧项，避免内存无限增长。
    candidates = [(t.finished or t.created, tid) for tid, t in _TASKS.items()
                  if t.status in _TERMINAL]
    candidates.sort()
    while len(_TASKS) > _MAX_TASKS and candidates:
        _, tid = candidates.pop(0)
        _TASKS.pop(tid, None)
    if len(_TASKS) > _MAX_TASKS:
        oldest = sorted((t.created, tid) for tid, t in _TASKS.items())
        while len(_TASKS) > _MAX_TASKS and oldest:
            _, tid = oldest.pop(0)
            _TASKS.pop(tid, None)


def start_download_task(url, cfg, reveal=False):
    """创建后台任务并立即返回公开字典；并发槽满时抛 RuntimeError('busy')。"""
    if not DOWNLOAD_SLOTS.acquire(blocking=False):
        raise RuntimeError("too many concurrent downloads (max 2)")
    task = DownloadTask(url, cfg)
    ctx = contextvars.copy_context()
    task.thread = threading.Thread(target=ctx.run, args=(_run_task, task),
                                   name="vcg-api-dl-" + task.id, daemon=True)
    with _TASKS_LOCK:
        _TASKS[task.id] = task
        _prune_locked()
    try:
        task.thread.start()
    except Exception:
        with _TASKS_LOCK:
            _TASKS.pop(task.id, None)
            _release(task)
        raise
    return task.public(reveal=reveal)


def get_task(task_id, reveal=False):
    with _TASKS_LOCK:
        task = _TASKS.get(str(task_id or ""))
        if task is None:
            return None
        return task.public(reveal=reveal)


def cancel_task(task_id, reveal=False):
    """请求取消；返回最新公开字典，任务不存在返回 None。所有状态迁移均在锁内完成。"""
    with _TASKS_LOCK:
        task = _TASKS.get(str(task_id or ""))
        if task is None:
            return None
        if task.status in _TERMINAL:
            return task.public(reveal=reveal)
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
            return task.public(reveal=reveal)
        if task.status != "cancelling":
            task.status = "cancelling"
        holder = task.proc_holder
        # 取出 holder 后尽快释放锁再终止进程；最终状态由工作线程在锁内收敛为 cancelled。
    _terminate_proc(holder)
    with _TASKS_LOCK:
        return task.public(reveal=reveal)


def reset_tasks():
    with _TASKS_LOCK:
        for t in _TASKS.values():
            t.cancel_event.set()
            _release(t)
        _TASKS.clear()
