# -*- coding: utf-8 -*-
"""统一任务/资源状态存储（v4.8.0）。

设计目标：
  · 浏览器插件、browser_worker、桌面 GUI 分属不同进程，统一通过只追加 JSONL 事件日志交换任务状态；
  · 所有写入使用短时文件锁 + 原子追加，避免 Windows 上跨进程并发写坏文件；
  · 读端按事件顺序重放，损坏行跳过，缺失/损坏文件自动回退为空任务表；
  · GUI 对 browser_worker 的控制（取消/重试/暂挂/恢复/开始手动任务）写 browser_commands.jsonl，
    worker 用独立偏移文件消费，避免重启后重复执行旧命令。
"""
import hashlib
import json
import os
import time


def _default_root():
    return os.path.abspath(os.environ.get("DY_CAPTURE_ROOT") or os.path.join(
        os.environ.get("LOCALAPPDATA") or os.path.join(
            os.environ.get("USERPROFILE") or os.path.expanduser("~"), "AppData", "Local"),
        "DouyinVideoHelper", "capture"))


ROOT = _default_root()


def set_root(root):
    """测试/嵌入使用：切换存储根目录并重置派生路径与缓存。"""
    global ROOT, EVENTS_FILE, COMMANDS_FILE, CMD_STATE_FILE
    ROOT = os.path.abspath(str(root or ""))
    EVENTS_FILE = os.path.join(ROOT, "task_events.jsonl")
    COMMANDS_FILE = os.path.join(ROOT, "browser_commands.jsonl")
    CMD_STATE_FILE = os.path.join(ROOT, "browser_commands_state.json")
    _CACHE["sig"] = None
    _CACHE["tasks"] = {}
    _CACHE["seq"] = 0


EVENTS_FILE = os.path.join(ROOT, "task_events.jsonl")
COMMANDS_FILE = os.path.join(ROOT, "browser_commands.jsonl")
CMD_STATE_FILE = os.path.join(ROOT, "browser_commands_state.json")
_CACHE = {"sig": None, "tasks": {}, "seq": 0}

TASK_STATUSES = ("waiting", "queued", "paused", "downloading", "recording",
                 "saved", "failed", "skipped", "cancelled")
TERMINAL_STATUSES = ("saved", "failed", "skipped", "cancelled")
ACTIVE_STATUSES = ("downloading", "recording")
CMD_ACTIONS = ("start", "cancel", "retry", "pause_task", "resume_task", "remove")

_ALLOWED_FIELDS = {
    "id", "source", "kind", "url", "page_url", "site", "title", "status", "progress",
    "bytes", "total", "speed", "file", "err", "why", "ts", "updated", "started",
    "finished", "live", "attempt", "parent", "via", "ext", "media_type", "key_clues",
    "cached_m3u8", "detail", "duration", "target", "headers_hint",
}
_INT_FIELDS = ("bytes", "total", "attempt", "duration")
_FLOAT_FIELDS = ("progress", "speed")
_STR_LIMITS = {
    "id": 160, "source": 24, "kind": 24, "url": 4096, "page_url": 2048,
    "site": 64, "title": 240, "status": 24, "file": 1024, "err": 600, "why": 600,
    "via": 60, "ext": 16, "media_type": 24, "detail": 1200, "target": 40,
    "parent": 160, "cached_m3u8": 1024,
}
_TRUE_TEXTS = ("1", "true", "yes", "on", "是", "开启")


def _now():
    return time.time()


def _as_float(v, default=0.0):
    try:
        n = float(v)
        if n != n:  # NaN
            return default
        return n
    except Exception:
        return default


def _as_int(v, default=0):
    try:
        return int(float(v))
    except Exception:
        return default


def clean_task_fields(fields):
    """白名单裁剪字段，防止 Cookie/大对象/坏类型落盘拖慢界面。"""
    out = {}
    if not isinstance(fields, dict):
        return out
    for k, v in fields.items():
        if k not in _ALLOWED_FIELDS:
            continue
        if k in _INT_FIELDS:
            out[k] = max(0, _as_int(v, 0))
        elif k == "progress":
            out[k] = min(100.0, max(0.0, _as_float(v, 0.0)))
        elif k in _FLOAT_FIELDS:
            out[k] = max(0.0, _as_float(v, 0.0))
        elif k == "live":
            out[k] = bool(v)
        elif k == "key_clues":
            arr = []
            if isinstance(v, (list, tuple)):
                for it in v[:12]:
                    s = str(it or "").strip()[:500]
                    if s and s not in arr:
                        arr.append(s)
            out[k] = arr
        elif k == "ts" or k == "updated" or k == "started" or k == "finished":
            n = _as_float(v, 0.0)
            if n > 0:
                out[k] = n
        elif k == "status":
            s = str(v or "").strip().lower()[:24]
            out[k] = s
        else:
            s = str(v if v is not None else "").strip()
            lim = _STR_LIMITS.get(k, 240)
            out[k] = s[:lim]
    return out


def _task_id(value=""):
    s = str(value or "").strip()
    if s:
        return s[:160]
    seed = "%s|%s|%s" % (os.getpid(), time.time_ns(), hashlib.sha1(
        str(os.urandom(8)).encode("ascii", "ignore")).hexdigest()[:6])
    return "t-" + hashlib.sha1(seed.encode("utf-8", "replace")).hexdigest()[:16]


class _FileLock:
    """跨进程互斥：O_EXCL 创建 lock 文件；锁文件超过 20 秒视为陈旧锁自动回收。"""

    def __init__(self, target, timeout=5.0, stale=20.0):
        self.path = str(target) + ".lock"
        self.timeout = float(timeout)
        self.stale = float(stale)
        self.fd = None

    def __enter__(self):
        deadline = time.time() + max(0.2, self.timeout)
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        while True:
            try:
                self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(self.fd, ("%d %s" % (os.getpid(), time.time())).encode("ascii", "ignore"))
                except Exception:
                    pass
                return self
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.path) > self.stale:
                        os.unlink(self.path)
                        continue
                except Exception:
                    pass
                if time.time() >= deadline:
                    raise TimeoutError("task store lock timeout: " + self.path)
                time.sleep(0.02)
            except Exception:
                raise

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.fd is not None:
                os.close(self.fd)
        except Exception:
            pass
        self.fd = None
        try:
            os.unlink(self.path)
        except Exception:
            pass
        return False


def _repair_tail(path):
    """若上次异常退出留下半截 JSON 行，先补换行避免新事件粘在坏行后面被一起丢弃。"""
    try:
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            with open(path, "rb") as rf:
                rf.seek(-1, os.SEEK_END)
                if rf.read(1) != b"\n":
                    with open(path, "ab") as af:
                        af.write(b"\n")
    except Exception:
        pass


def _append_event(ev):
    os.makedirs(ROOT, exist_ok=True)
    with _FileLock(EVENTS_FILE):
        _repair_tail(EVENTS_FILE)
        with open(EVENTS_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False, separators=(",", ":")) + "\n")
        _maybe_compact_locked()


def _maybe_compact_locked():
    """事件日志过大时压缩为最近状态快照，防止无限增长拖慢重放。"""
    try:
        if os.path.getsize(EVENTS_FILE) < 4 * 1024 * 1024:
            return
        tasks = _replay_events_locked()
        # 只保留最近 1500 条，压缩为单个快照事件
        ordered = sorted(tasks.values(), key=lambda t: _as_float(t.get("updated"), 0.0), reverse=True)[:1500]
        tmp = "%s.%d.%d.tmp" % (EVENTS_FILE, os.getpid(), time.time_ns())
        with open(tmp, "w", encoding="utf-8") as f:
            for t in ordered:
                f.write(json.dumps({"op": "upsert", "id": t["id"], "fields": t,
                                    "ts": t.get("updated") or _now()}, ensure_ascii=False, separators=(",", ":")) + "\n")
        os.replace(tmp, EVENTS_FILE)
        _CACHE["sig"] = None
    except Exception:
        pass


def _apply_event(tasks, ev):
    if not isinstance(ev, dict):
        return
    op = str(ev.get("op") or "").lower()
    if op == "upsert":
        tid = str(ev.get("id") or "").strip()[:160]
        fields = ev.get("fields") if isinstance(ev.get("fields"), dict) else {}
        if not tid or not fields:
            return
        cur = dict(tasks.get(tid) or {})
        cur.update(clean_task_fields(fields))
        cur["id"] = tid
        cur.setdefault("ts", _as_float(ev.get("ts"), _now()))
        cur["updated"] = _as_float(ev.get("ts"), _as_float(cur.get("updated"), _now()))
        tasks[tid] = cur
    elif op == "delete":
        ids = ev.get("ids") if isinstance(ev.get("ids"), list) else ([ev.get("id")] if ev.get("id") else [])
        for tid in ids:
            tasks.pop(str(tid), None)
    elif op == "clear":
        sts = ev.get("statuses")
        if isinstance(sts, list) and sts:
            allow = {str(s).lower() for s in sts}
            for tid in [k for k, t in tasks.items() if str(t.get("status") or "").lower() in allow]:
                tasks.pop(tid, None)
        else:
            tasks.clear()


def _replay_events_locked(events_path=None):
    path = events_path or EVENTS_FILE
    tasks = {}
    try:
        if not os.path.isfile(path):
            return tasks
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    ev = json.loads(ln)
                except Exception:
                    continue
                _apply_event(tasks, ev)
    except Exception:
        pass
    return tasks


def load_tasks(limit=600, status="", source="", query="", tasks=None):
    """读取任务表（最新在前），按状态/来源/关键词过滤。"""
    try:
        all_tasks = _load_all_cached()
    except Exception:
        all_tasks = {}
    rows = list(all_tasks.values())
    want_status = str(status or "").strip().lower()
    want_source = str(source or "").strip().lower()
    q = str(query or "").strip().casefold()
    out = []
    for t in rows:
        st = str(t.get("status") or "").lower()
        if want_status and want_status not in ("all", "*"):
            if want_status in ("active", "进行中"):
                if st not in ACTIVE_STATUSES:
                    continue
            elif want_status in ("failed", "失败"):
                if st != "failed":
                    continue
            elif want_status in ("done", "completed", "已完成"):
                if st not in TERMINAL_STATUSES:
                    continue
            elif st != want_status:
                continue
        if want_source and want_source not in ("all", "*"):
            if str(t.get("source") or "").lower() != want_source:
                continue
        if q:
            hay = " ".join(str(t.get(k) or "") for k in ("title", "site", "url", "page_url", "file", "err", "why", "id")).casefold()
            if q not in hay:
                continue
        out.append(dict(t))
    out.sort(key=lambda x: (_as_float(x.get("updated"), 0.0), _as_float(x.get("ts"), 0.0)), reverse=True)
    try:
        lim = int(limit)
    except Exception:
        lim = 600
    if lim > 0:
        out = out[:lim]
    return out


def _load_all_cached():
    try:
        st = os.stat(EVENTS_FILE) if os.path.isfile(EVENTS_FILE) else None
        sig = (st.st_mtime_ns, st.st_size) if st is not None else None
    except Exception:
        sig = None
    if _CACHE.get("sig") == sig and isinstance(_CACHE.get("tasks"), dict):
        return _CACHE["tasks"]
    with _FileLock(EVENTS_FILE, timeout=2.0):
        tasks = _replay_events_locked()
    _CACHE["sig"] = sig
    _CACHE["tasks"] = tasks
    return tasks


def get_task(task_id):
    if not task_id:
        return None
    try:
        t = _load_all_cached().get(str(task_id))
        return dict(t) if isinstance(t, dict) else None
    except Exception:
        return None


def update_task(task_id, **fields):
    """创建/更新任务（字段白名单清洗）；失败返回 False，不抛异常影响下载主流程。"""
    tid = str(task_id or "").strip()[:160]
    if not tid:
        return False
    clean = clean_task_fields(fields)
    clean["id"] = tid
    now = _now()
    clean.setdefault("updated", now)
    if "status" in clean:
        clean["status"] = str(clean["status"]).lower()
    try:
        _append_event({"op": "upsert", "id": tid, "fields": clean, "ts": now})
        # 当前进程缓存立即失效，保证紧随其后的 load_tasks 看到更新
        _CACHE["sig"] = None
        return True
    except Exception:
        return False


def delete_tasks(task_ids):
    ids = [str(x).strip()[:160] for x in (task_ids or []) if str(x or "").strip()]
    if not ids:
        return False
    try:
        _append_event({"op": "delete", "ids": ids, "ts": _now()})
        _CACHE["sig"] = None
        return True
    except Exception:
        return False


def clear_tasks(statuses=None):
    try:
        clean = [str(s).lower() for s in (statuses or []) if str(s or "").strip()] or None
        _append_event({"op": "clear", "statuses": clean, "ts": _now()})
        _CACHE["sig"] = None
        return True
    except Exception:
        return False


def task_counts(tasks):
    out = {k: 0 for k in TASK_STATUSES}
    for t in tasks or []:
        st = str((t or {}).get("status") or "queued").lower()
        out[st] = out.get(st, 0) + 1
    return out


def new_task_id(prefix="t"):
    return "%s-%s-%s" % (str(prefix or "t")[:12], time.strftime("%Y%m%d%H%M%S"),
                         hashlib.sha1(str(os.urandom(12)).encode("ascii", "ignore")).hexdigest()[:6])


# ----------------------------------------------------------------------
# GUI -> browser_worker 控制命令
# ----------------------------------------------------------------------
def send_command(action, task_id="", **kw):
    """向 browser_worker 写控制命令；返回命令对象，写失败返回 None。"""
    act = str(action or "").strip().lower()
    tid = str(task_id or "").strip()[:160]
    if act not in CMD_ACTIONS or not tid:
        return None
    cmd = {"id": new_task_id("c"), "action": act, "task_id": tid, "ts": _now()}
    for k in ("url", "title", "attempt"):
        if k in kw:
            cmd[k] = kw[k]
    try:
        os.makedirs(ROOT, exist_ok=True)
        with _FileLock(COMMANDS_FILE):
            _repair_tail(COMMANDS_FILE)
            with open(COMMANDS_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(cmd, ensure_ascii=False, separators=(",", ":")) + "\n")
        return cmd
    except Exception:
        return None


def read_commands(offset=0, path=None):
    """从字节偏移读取完整命令；返回 (new_offset, commands)。半截行留到下次。"""
    path = path or COMMANDS_FILE
    try:
        offset = max(0, int(offset or 0))
    except Exception:
        offset = 0
    cmds = []
    try:
        if not os.path.isfile(path):
            return 0, []
        size = os.path.getsize(path)
        if offset > size:
            offset = 0
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
        end = data.rfind(b"\n")
        if end < 0:
            return offset, []
        chunk = data[:end + 1]
        for raw in chunk.splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                continue
            if isinstance(obj, dict):
                cmds.append(obj)
        return offset + len(chunk), cmds
    except Exception:
        return offset, cmds


def read_worker_commands():
    """worker 调用：读取自上次处理位置以来的新命令并推进状态文件。"""
    offset = 0
    try:
        if os.path.isfile(CMD_STATE_FILE):
            with open(CMD_STATE_FILE, "r", encoding="utf-8") as f:
                j = json.load(f)
            offset = int((j or {}).get("offset") or 0)
    except Exception:
        offset = 0
    new_offset, cmds = read_commands(offset)
    if new_offset != offset:
        try:
            os.makedirs(ROOT, exist_ok=True)
            tmp = "%s.%d.tmp" % (CMD_STATE_FILE, os.getpid())
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"offset": new_offset, "updated": _now()}, f)
            os.replace(tmp, CMD_STATE_FILE)
        except Exception:
            pass
    return cmds


def reset_worker_command_offset(offset=None):
    """测试/维护：未指定 offset 时定位到文件末尾（忽略历史旧命令）。"""
    try:
        if offset is None:
            offset = os.path.getsize(COMMANDS_FILE) if os.path.isfile(COMMANDS_FILE) else 0
        os.makedirs(ROOT, exist_ok=True)
        with open(CMD_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"offset": int(offset), "updated": _now()}, f)
    except Exception:
        pass