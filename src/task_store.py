# -*- coding: utf-8 -*-
"""统一任务/资源状态存储（v5.2.8 加固版）。

设计目标：
  · 浏览器插件、browser_worker、桌面 GUI 分属不同进程，任务状态统一落在 SQLite（WAL）里；
  · 状态迁移带合法性校验、版本号与 run_id，迟到的旧任务回调不能覆盖取消/重试后的新状态；
  · 控制命令采用 JSONL 追加 + 状态文件认领/确认（claim/ack）：处理中崩溃会重新投递，不再丢命令；
  · 首次启动自动把旧的 task_events.jsonl 事件重放迁移进数据库，旧任务 ID 与字段保持兼容；
  · 跨进程锁用操作系统文件锁（POSIX flock / Windows msvcrt），进程崩溃自动释放，不再靠超时抢锁。
"""
import hashlib
import json
import os
import sqlite3
import threading
import time


def _default_root():
    return os.path.abspath(os.environ.get("DY_CAPTURE_ROOT") or os.path.join(
        os.environ.get("LOCALAPPDATA") or os.path.join(
            os.environ.get("USERPROFILE") or os.path.expanduser("~"), "AppData", "Local"),
        "DouyinVideoHelper", "capture"))


ROOT = _default_root()


def set_root(root):
    """测试/嵌入使用：切换存储根目录并重置派生路径与缓存。"""
    global ROOT, EVENTS_FILE, COMMANDS_FILE, CMD_STATE_FILE, DB_FILE, _DB_READY_ROOT, _LAST_REJECT
    ROOT = os.path.abspath(str(root or ""))
    EVENTS_FILE = os.path.join(ROOT, "task_events.jsonl")
    COMMANDS_FILE = os.path.join(ROOT, "browser_commands.jsonl")
    CMD_STATE_FILE = os.path.join(ROOT, "browser_commands_state.json")
    DB_FILE = os.path.join(ROOT, "task_store.db")
    _DB_READY_ROOT = ""
    _LAST_REJECT = [None]
    _CACHE["sig"] = None
    _CACHE["tasks"] = {}
    _CACHE["seq"] = 0


EVENTS_FILE = os.path.join(ROOT, "task_events.jsonl")
COMMANDS_FILE = os.path.join(ROOT, "browser_commands.jsonl")
CMD_STATE_FILE = os.path.join(ROOT, "browser_commands_state.json")
DB_FILE = os.path.join(ROOT, "task_store.db")
_CACHE = {"sig": None, "tasks": {}, "seq": 0}
_DB_READY_ROOT = ""
_LAST_REJECT = [None]

TASK_STATUSES = ("waiting", "queued", "paused", "downloading", "recording",
                 "saved", "failed", "skipped", "cancelled")
TERMINAL_STATUSES = ("saved", "failed", "skipped", "cancelled")
ACTIVE_STATUSES = ("downloading", "recording")
CMD_ACTIONS = ("start", "cancel", "retry", "pause_task", "resume_task", "remove", "clear_all")

# 普通更新允许的状态迁移；终态 -> 非终态只能通过显式 retry/restart=True 触发。
_TRANSITIONS = {
    "waiting": {"waiting", "queued", "paused", "downloading", "recording", "cancelled", "failed", "skipped"},
    "queued": {"queued", "waiting", "paused", "downloading", "recording", "saved", "cancelled", "failed", "skipped"},
    "paused": {"paused", "waiting", "queued", "downloading", "recording", "saved", "cancelled", "failed", "skipped"},
    "downloading": {"downloading", "recording", "paused", "saved", "failed", "skipped", "cancelled"},
    "recording": {"recording", "downloading", "paused", "saved", "failed", "skipped", "cancelled"},
    "saved": {"saved"},
    "failed": {"failed", "cancelled"},
    "skipped": {"skipped", "cancelled"},
    "cancelled": {"cancelled"},
}

_ALLOWED_FIELDS = {
    "id", "source", "kind", "url", "page_url", "site", "title", "status", "progress",
    "bytes", "total", "speed", "file", "err", "why", "ts", "updated", "started",
    "finished", "live", "attempt", "parent", "via", "ext", "media_type", "key_clues",
    "cached_m3u8", "detail", "duration", "target", "headers_hint", "run_id",
    "media_sel", "ssrf_strict", "cover_url",
}
_INT_FIELDS = ("bytes", "total", "attempt", "duration")
_FLOAT_FIELDS = ("progress", "speed")
_STR_LIMITS = {
    "id": 160, "source": 24, "kind": 24, "url": 4096, "page_url": 2048,
    "site": 64, "title": 240, "status": 24, "file": 1024, "err": 600, "why": 600,
    "via": 60, "ext": 16, "media_type": 24, "detail": 1200, "target": 40,
    "parent": 160, "cached_m3u8": 1024, "run_id": 80, "media_sel": 8000,
    "cover_url": 1024,
}
_TRUE_TEXTS = ("1", "true", "yes", "on", "是", "开启")

CMD_LEASE_SECONDS = 60.0
CMD_MAX_ATTEMPTS = 3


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


def _as_bool(v):
    """宽松布尔归一化：兼容 SQLite/旧 JSON 里的 0/1、true/false 字符串。"""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() in _TRUE_TEXTS
    return bool(v)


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
        elif k == "ssrf_strict":
            out[k] = _as_bool(v)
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


# ----------------------------------------------------------------------
# 跨进程文件锁：操作系统锁随进程退出自动释放，避免“超时 20 秒抢锁”
# ----------------------------------------------------------------------
_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS = {}


def _path_rlock(path):
    with _PATH_LOCKS_GUARD:
        lk = _PATH_LOCKS.get(path)
        if lk is None:
            lk = threading.RLock()
            _PATH_LOCKS[path] = lk
        return lk


class _FileLock:
    """跨进程互斥：持有期间用 OS 文件锁保护；进程崩溃由内核自动释放。"""

    def __init__(self, target, timeout=5.0, stale=20.0):
        self.path = str(target) + ".lock"
        self.timeout = float(timeout)
        self.stale = float(stale)  # 保留参数兼容旧调用；不再按时间强删锁
        self._fh = None
        self._rlock = None

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self._rlock = _path_rlock(self.path)
        # 进程内多线程也要遵守同一个超时，避免一个长事务把其他线程永久挂死
        if not self._rlock.acquire(timeout=max(0.2, self.timeout)):
            self._rlock = None
            raise TimeoutError("task store lock timeout: " + self.path)
        deadline = time.time() + max(0.2, self.timeout)
        try:
            self._fh = open(self.path, "a+b")
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt
                        self._fh.seek(0, os.SEEK_END)
                        if self._fh.tell() == 0:
                            self._fh.write(b"0")
                            self._fh.flush()
                        self._fh.seek(0)
                        msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return self
                except (OSError, IOError):
                    if time.time() >= deadline:
                        raise TimeoutError("task store lock timeout: " + self.path)
                    time.sleep(0.02)
        except Exception:
            try:
                if self._fh is not None:
                    self._fh.close()
            except Exception:
                pass
            self._fh = None
            try:
                self._rlock.release()
            except Exception:
                pass
            raise

    def __exit__(self, exc_type, exc, tb):
        fh, rl = self._fh, self._rlock
        self._fh = None
        self._rlock = None
        try:
            if fh is not None:
                try:
                    if os.name == "nt":
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
                try:
                    fh.close()
                except Exception:
                    pass
        finally:
            if rl is not None:
                try:
                    rl.release()
                except Exception:
                    pass
        return False


# ----------------------------------------------------------------------
# 旧 JSONL 事件日志（仅用于首次迁移和兼容读取）
# ----------------------------------------------------------------------
def _legacy_apply_event(tasks, ev):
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
        cur["version"] = int(cur.get("version") or 0) + 1
        cur.setdefault("run_id", "")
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
                _legacy_apply_event(tasks, ev)
    except Exception:
        pass
    return tasks


# ----------------------------------------------------------------------
# SQLite 状态库
# ----------------------------------------------------------------------
def _is_locked_error(e):
    msg = str(e).lower()
    return "locked" in msg or "busy" in msg


def _connect_raw():
    os.makedirs(ROOT, exist_ok=True)
    conn = sqlite3.connect(DB_FILE, timeout=15.0, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def _migrate_legacy_locked(conn):
    row = conn.execute("SELECT value FROM meta WHERE key='legacy_jsonl_migrated'").fetchone()
    if row:
        return
    tasks = _replay_events_locked() if os.path.isfile(EVENTS_FILE) else {}
    if tasks:
        count = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        if not count:
            for tid, t in tasks.items():
                out = dict(t)
                out["id"] = tid
                st = str(out.get("status") or "queued").lower()
                if st not in TASK_STATUSES:
                    st = "queued"
                out["status"] = st
                out["version"] = max(1, _as_int(out.get("version"), 1))
                out["run_id"] = str(out.get("run_id") or "")[:80]
                out.setdefault("ts", _now())
                out.setdefault("updated", _now())
                _upsert_task_locked(conn, out)
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('legacy_jsonl_migrated',?)",
                 (str(_now()),))


def _ensure_db():
    global _DB_READY_ROOT
    if _DB_READY_ROOT == ROOT and os.path.isfile(DB_FILE):
        return
    os.makedirs(ROOT, exist_ok=True)
    last = None
    for attempt in range(8):
        conn = None
        try:
            conn = _connect_raw()
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS tasks ("
                    "id TEXT PRIMARY KEY, data TEXT NOT NULL, status TEXT NOT NULL, "
                    "updated REAL NOT NULL DEFAULT 0, ts REAL NOT NULL DEFAULT 0, "
                    "version INTEGER NOT NULL DEFAULT 1, run_id TEXT NOT NULL DEFAULT '')")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_updated ON tasks(updated)")
                conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
                # 持久删除/取消账本（类似 yt-dlp download-archive）：记录被移除或取消的任务 ID 与时间，
                # 不受 browser_worker processed 状态条数裁剪/丢失影响，防止已删除记录被旧 browser_jobs 重新下载。
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS task_tombstones ("
                    "id TEXT PRIMARY KEY, deleted REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT '')")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_task_tombstones_deleted ON task_tombstones(deleted)")
                _migrate_legacy_locked(conn)
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            _DB_READY_ROOT = ROOT
            return
        except sqlite3.OperationalError as e:
            last = e
            if not _is_locked_error(e):
                raise
            time.sleep(0.05 * (attempt + 1))
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    if last is not None:
        raise last
    raise RuntimeError("task store database init failed")


def _with_read(fn):
    last = None
    for attempt in range(6):
        conn = None
        try:
            _ensure_db()
            conn = _connect_raw()
            return fn(conn)
        except sqlite3.OperationalError as e:
            last = e
            if not _is_locked_error(e):
                raise
            time.sleep(0.05 * (attempt + 1))
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    if last is not None:
        raise last
    return fn(None)


def _with_write(fn):
    last = None
    for attempt in range(8):
        conn = None
        try:
            _ensure_db()
            conn = _connect_raw()
            conn.execute("BEGIN IMMEDIATE")
            try:
                res = fn(conn)
                conn.execute("COMMIT")
                return res
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
        except sqlite3.OperationalError as e:
            last = e
            if not _is_locked_error(e):
                raise
            time.sleep(0.05 * (attempt + 1))
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    if last is not None:
        raise last
    return False


def _upsert_task_locked(conn, task):
    tid = str(task.get("id") or "").strip()[:160]
    if not tid:
        return
    out = dict(task)
    out["id"] = tid
    st = str(out.get("status") or "queued").lower()
    if st not in TASK_STATUSES:
        st = "queued"
    out["status"] = st
    out["version"] = max(1, _as_int(out.get("version"), 1))
    out["run_id"] = str(out.get("run_id") or "")[:80]
    upd = _as_float(out.get("updated"), 0.0)
    ts = _as_float(out.get("ts"), upd)
    conn.execute(
        "INSERT OR REPLACE INTO tasks(id,data,status,updated,ts,version,run_id) VALUES(?,?,?,?,?,?,?)",
        (tid, json.dumps(out, ensure_ascii=False, separators=(",", ":")), st, upd, ts,
         int(out["version"]), out["run_id"]))


def _row_to_task(row):
    if not row:
        return None
    try:
        t = json.loads(row[0])
        if not isinstance(t, dict):
            return None
        t["id"] = str(row[1] if len(row) > 1 else t.get("id") or "")
        return t
    except Exception:
        return None


def _select_task(conn, tid):
    row = conn.execute("SELECT data,id,version FROM tasks WHERE id=?", (str(tid),)).fetchone()
    if not row:
        return None, 0
    data = _row_to_task((row[0], row[1]))
    if not isinstance(data, dict):
        return None, 0
    ver = _as_int(row[2], 1)
    data["version"] = ver
    data.setdefault("run_id", "")
    return data, ver


def _load_all():
    def _read(conn):
        rows = conn.execute("SELECT data,id,version FROM tasks").fetchall()
        tasks = {}
        for row in rows:
            t = _row_to_task((row[0], row[1]))
            if not isinstance(t, dict):
                continue
            t["version"] = _as_int(row[2], 1)
            t.setdefault("run_id", "")
            tasks[str(t.get("id") or "")] = t
        return tasks
    tasks = _with_read(_read)
    _CACHE["tasks"] = tasks
    return tasks


def load_tasks(limit=600, status="", source="", query="", tasks=None):
    """读取任务表（最新在前），按状态/来源/关键词过滤。"""
    try:
        all_tasks = _load_all()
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


def get_task(task_id):
    if not task_id:
        return None
    try:
        def _read(conn):
            t, _ = _select_task(conn, str(task_id))
            return dict(t) if isinstance(t, dict) else None
        return _with_read(_read)
    except Exception:
        return None


def new_run_id(prefix="run"):
    return "%s-%s-%s" % (str(prefix or "run")[:12], time.strftime("%Y%m%d%H%M%S"),
                         hashlib.sha1(os.urandom(16)).hexdigest()[:12])


def update_task(task_id, **fields):
    """创建/更新任务（白名单清洗 + 状态机 + 版本号 + run_id 防串写）。

    可选内部控制参数（不落盘）：
      restart=True     从终态显式重试：只允许终态任务，自动换新 run_id；
      takeover=True    新捕获任务接管旧的 waiting/queued/paused 占位任务（显式换新 run_id）；
      bump_run=True    生成新 run_id（取消时用来作废旧回调）；
      expected_run_id  仅当当前 run_id 匹配时才更新。
    """
    tid = str(task_id or "").strip()[:160]
    if not tid:
        return False
    restart = bool(fields.pop("restart", False) or fields.pop("new_run", False))
    takeover = bool(fields.pop("takeover", False))
    allow_resurrect = bool(fields.pop("allow_resurrect", True))
    bump_run = bool(fields.pop("bump_run", False))
    expected_run_id = fields.pop("expected_run_id", None)
    clean = clean_task_fields(fields)
    clean["id"] = tid
    now = _now()
    clean.setdefault("updated", now)
    if "status" in clean:
        if clean["status"] not in TASK_STATUSES:
            _LAST_REJECT[0] = {"id": tid, "reason": "bad_status", "ts": now}
            return False
    if "run_id" in clean and not clean["run_id"]:
        clean.pop("run_id", None)

    def _tx(conn):
        cur, ver = _select_task(conn, tid)
        if expected_run_id is not None and cur is not None:
            if str(expected_run_id or "") != str(cur.get("run_id") or ""):
                return (False, "expected_run_id")
        new_status = clean.get("status")
        cur_status = str((cur or {}).get("status") or "")
        cur_rid = str((cur or {}).get("run_id") or "")
        explicit_rid = str(clean.get("run_id") or "")
        # 严格标记是单调安全属性：持久化过的严格任务不能被迟到/通用更新降级为普通任务。
        if cur is not None and bool(cur.get("ssrf_strict")) and not clean.get("ssrf_strict"):
            if "ssrf_strict" in clean:
                clean["ssrf_strict"] = True

        if cur is None:
            if not allow_resurrect:
                # 迟到事件/旧回调/旧控制命令不允许把已移除、已清空（持久 tombstone 仍在）的任务复活成幽灵行；
                # 新捕获/新入队使用全新 task_id（无 tombstone）仍可正常创建；restart/takeover 也不能绕过。
                tomb = conn.execute("SELECT 1 FROM task_tombstones WHERE id=?", (tid,)).fetchone()
                if tomb is not None:
                    return (False, "tombstoned")
            final_status = (new_status or "queued") if (new_status or "queued") in TASK_STATUSES else "queued"
            out = dict(clean)
            out["id"] = tid
            out["status"] = final_status
            final_rid = explicit_rid or (new_run_id() if (restart or bump_run) else "")
            if final_rid:
                out["run_id"] = final_rid
            else:
                out.pop("run_id", None)
            out.setdefault("ts", now)
            out.setdefault("updated", now)
            out["version"] = 1
            _upsert_task_locked(conn, out)
            conn.execute("DELETE FROM task_tombstones WHERE id=?", (tid,))
            if final_status == "cancelled":
                conn.execute("INSERT OR IGNORE INTO task_tombstones(id, deleted, status) VALUES(?,?,?)",
                             (tid, now, "cancelled"))
            return (True, "")

        if explicit_rid and cur_rid and explicit_rid != cur_rid and not restart and not takeover:
            return (False, "stale_run_id")

        # 状态迁移合法性
        if new_status and new_status != cur_status:
            if takeover:
                if cur_status not in ("waiting", "queued", "paused") or new_status not in ("queued", "waiting"):
                    return (False, "takeover_illegal:%s->%s" % (cur_status, new_status))
            elif restart:
                if cur_status not in TERMINAL_STATUSES:
                    return (False, "restart_non_terminal")
                if new_status in TERMINAL_STATUSES:
                    return (False, "restart_to_terminal")
            else:
                if new_status not in _TRANSITIONS.get(cur_status, set()):
                    return (False, "illegal_transition:%s->%s" % (cur_status, new_status))

        if takeover and cur_status not in ("waiting", "queued", "paused"):
            return (False, "takeover_non_replaceable")
        out = dict(cur)
        final_rid = cur_rid
        if restart:
            if cur_status not in TERMINAL_STATUSES:
                return (False, "restart_non_terminal")
            if not new_status:
                new_status = "queued"
                clean["status"] = new_status
            final_rid = explicit_rid if (explicit_rid and explicit_rid != cur_rid) else new_run_id()
            clean["run_id"] = final_rid
            if "attempt" not in clean:
                clean["attempt"] = _as_int(cur.get("attempt"), 0) + 1
        elif takeover:
            final_rid = explicit_rid if (explicit_rid and explicit_rid != cur_rid) else new_run_id()
            clean["run_id"] = final_rid
            if "attempt" not in clean:
                clean["attempt"] = _as_int(cur.get("attempt"), 0) + 1
        elif bump_run:
            final_rid = new_run_id()
            clean["run_id"] = final_rid
        elif explicit_rid:
            final_rid = explicit_rid

        out.update(clean)
        out["id"] = tid
        out["status"] = new_status or cur_status or out.get("status") or "queued"
        if final_rid:
            out["run_id"] = final_rid
        else:
            out.pop("run_id", None)
        out["version"] = max(1, int(ver or out.get("version") or 0)) + 1
        out.setdefault("ts", now)
        out.setdefault("updated", now)
        _upsert_task_locked(conn, out)
        # 任何成功写入（新捕获接管/重试 restart）都会解除旧抑制；仅当最终状态仍为 cancelled 时保留抑制。
        conn.execute("DELETE FROM task_tombstones WHERE id=?", (tid,))
        if str(out.get("status") or "") == "cancelled":
            conn.execute("INSERT OR IGNORE INTO task_tombstones(id, deleted, status) VALUES(?,?,?)",
                         (tid, now, "cancelled"))
        return (True, "")

    try:
        ok, reason = _with_write(_tx)
    except Exception:
        _LAST_REJECT[0] = {"id": tid, "reason": "write_failed", "ts": now}
        return False
    if not ok:
        _LAST_REJECT[0] = {"id": tid, "reason": reason or "rejected", "ts": now}
        return False
    _CACHE["sig"] = None
    _CACHE["tasks"] = {}
    return True


def get_last_reject():
    """最近一次被状态机/run_id 拒绝的写入，用于诊断，不影响主流程。"""
    return dict(_LAST_REJECT[0]) if isinstance(_LAST_REJECT[0], dict) else None


def delete_tasks(task_ids):
    ids = []
    seen = set()
    for x in (task_ids or []):
        xs = str(x or "").strip()[:160]
        if xs and xs not in seen:
            seen.add(xs)
            ids.append(xs)
    if not ids:
        return False
    def _tx(conn):
        now = time.time()
        marks = ",".join("?" for _ in ids)
        rows = conn.execute("SELECT id, status FROM tasks WHERE id IN (%s)" % marks, tuple(ids)).fetchall()
        for r in rows or []:
            conn.execute("INSERT OR REPLACE INTO task_tombstones(id, deleted, status) VALUES(?,?,?)",
                         (str(r[0]), now, str(r[1] or "")))
        conn.executemany("DELETE FROM tasks WHERE id=?", [(tid,) for tid in ids])
        return True
    try:
        ok = _with_write(_tx)
        _CACHE["sig"] = None
        _CACHE["tasks"] = {}
        return bool(ok)
    except Exception:
        return False


def clear_tasks(statuses=None):
    clean = [str(s).lower() for s in (statuses or []) if str(s or "").strip()] or None
    def _tx(conn):
        now = time.time()
        if clean:
            marks = ",".join("?" for _ in clean)
            rows = conn.execute("SELECT id, status FROM tasks WHERE status IN (%s)" % marks, tuple(clean)).fetchall()
        else:
            rows = conn.execute("SELECT id, status FROM tasks").fetchall()
        for r in rows or []:
            conn.execute("INSERT OR REPLACE INTO task_tombstones(id, deleted, status) VALUES(?,?,?)",
                         (str(r[0]), now, str(r[1] or "")))
        if clean:
            marks = ",".join("?" for _ in clean)
            conn.execute("DELETE FROM tasks WHERE status IN (%s)" % marks, tuple(clean))
        else:
            conn.execute("DELETE FROM tasks")
        return True
    try:
        ok = _with_write(_tx)
        _CACHE["sig"] = None
        _CACHE["tasks"] = {}
        return bool(ok)
    except Exception:
        return False


def tombstone_times(task_ids=None):
    """返回 {task_id: deleted_ts}。task_ids=None 时返回全部抑制/删除记录。"""
    ids = None
    if task_ids is not None:
        ids = []
        seen = set()
        for x in task_ids:
            xs = str(x or "").strip()[:160]
            if xs and xs not in seen:
                seen.add(xs)
                ids.append(xs)
        if not ids:
            return {}
    try:
        def _read(conn):
            out = {}
            if ids is None:
                rows = conn.execute("SELECT id, deleted FROM task_tombstones").fetchall()
                for r in rows or []:
                    out[str(r[0])] = _as_float(r[1], 0.0)
            else:
                for start in range(0, len(ids), 400):
                    chunk = ids[start:start + 400]
                    marks = ",".join("?" for _ in chunk)
                    rows = conn.execute(
                        "SELECT id, deleted FROM task_tombstones WHERE id IN (%s)" % marks,
                        tuple(chunk)).fetchall()
                    for r in rows or []:
                        out[str(r[0])] = _as_float(r[1], 0.0)
            return out
        res = _with_read(_read)
        return res if isinstance(res, dict) else {}
    except Exception:
        return {}


def is_tombstoned(task_id):
    tid = str(task_id or "").strip()
    if not tid:
        return False
    return tid in tombstone_times([tid])


def task_counts(tasks):
    out = {k: 0 for k in TASK_STATUSES}
    for t in tasks or []:
        st = str((t or {}).get("status") or "queued").lower()
        out[st] = out.get(st, 0) + 1
    return out


def new_task_id(prefix="t"):
    return "%s-%s-%s" % (str(prefix or "t")[:12], time.strftime("%Y%m%d%H%M%S"),
                         hashlib.sha1(os.urandom(12)).hexdigest()[:6])


def store_signature():
    """GUI 轮询用签名：数据库、WAL 文件任一变化都会改变返回值。"""
    parts = []
    for p in (DB_FILE, DB_FILE + "-wal"):
        try:
            st = os.stat(p)
            parts.append((p, st.st_mtime_ns, st.st_size))
        except Exception:
            parts.append((p, 0, 0))
    return tuple(parts)


# ----------------------------------------------------------------------
# GUI -> browser_worker 控制命令：追加 JSONL + claim/ack 状态机
# ----------------------------------------------------------------------
def send_command(action, task_id="", **kw):
    """向 browser_worker 写控制命令；返回命令对象，写失败返回 None。"""
    act = str(action or "").strip().lower()
    tid = str(task_id or "").strip()[:160]
    if act not in CMD_ACTIONS:
        return None
    if act == "clear_all":
        tid = tid or "*"
    if not tid:
        return None
    cmd = {"id": new_task_id("c"), "action": act, "task_id": tid, "ts": _now()}
    for k in ("url", "title", "attempt"):
        if k in kw:
            cmd[k] = kw[k]
    try:
        os.makedirs(ROOT, exist_ok=True)
        with _FileLock(COMMANDS_FILE):
            with open(COMMANDS_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(cmd, ensure_ascii=False, separators=(",", ":")) + "\n")
                f.flush()
                try:
                    os.fsync(f.fileno())
                except Exception:
                    pass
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


def _pid_alive(pid):
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not h:
                return False
            try:
                code = ctypes.c_ulong()
                ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
                return bool(ok and code.value == 259)  # STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def _cmd_state_default():
    return {"offset": 0, "inflight": {}, "failed": []}


def _load_cmd_state_unlocked():
    st = _cmd_state_default()
    if not os.path.isfile(CMD_STATE_FILE):
        return st  # 首次运行：从 0 读取命令日志
    try:
        with open(CMD_STATE_FILE, "r", encoding="utf-8") as f:
            j = json.load(f)
        if not isinstance(j, dict):
            raise ValueError("bad command state")
        st["offset"] = max(0, _as_int(j.get("offset"), 0))
        infl = j.get("inflight")
        if isinstance(infl, dict):
            st["inflight"] = {str(k): v for k, v in infl.items() if isinstance(v, dict)}
        failed = j.get("failed")
        if isinstance(failed, list):
            st["failed"] = failed[-50:]
        return st
    except Exception:
        # 状态文件存在但损坏：绝不能退回 offset=0（会把历史上已完成的 retry/start 全部重放，
        # 已保存/已失败的任务会被意外重新下载）。跳过旧日志，仅接收之后新追加的命令。
        try:
            size = os.path.getsize(COMMANDS_FILE) if os.path.isfile(COMMANDS_FILE) else 0
        except Exception:
            size = 0
        st = _cmd_state_default()
        st["offset"] = max(0, int(size))
        st["failed"] = [{"id": "", "action": "state_recovered",
                         "error": "command state corrupted; skipped historical log", "ts": _now()}]
        try:
            # 立即写回修复后的状态；否则下一次读取仍会判定损坏并把新追加的命令也跳过
            _save_cmd_state_unlocked(st)
        except Exception:
            pass
        return st


def _save_cmd_state_unlocked(state):
    os.makedirs(ROOT, exist_ok=True)
    try:
        state["failed"] = list(state.get("failed") or [])[-50:]
    except Exception:
        pass
    tmp = "%s.%d.%d.tmp" % (CMD_STATE_FILE, os.getpid(), time.time_ns())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
    os.replace(tmp, CMD_STATE_FILE)


def read_worker_commands(owner=None):
    """worker 调用：认领未处理命令并返回。

    · 先把命令从 offset 处认领进 inflight 并落盘（崩溃也不会丢）；
    · 同一进程已认领未 ack 的命令不会重复返回；进程死亡/租约超时后自动重投；
    · 调用方处理成功后必须 ack_worker_command(id)，失败调用 release_worker_command(id)。
    """
    owner = _as_int(owner, 0) or os.getpid()
    os.makedirs(ROOT, exist_ok=True)
    with _FileLock(CMD_STATE_FILE):
        state = _load_cmd_state_unlocked()
        now = _now()
        inflight = state.setdefault("inflight", {})
        out = []
        seen = set()
        changed = False
        # 1) 重投崩溃/超时/主动释放的命令
        for cid, item in list(inflight.items()):
            if not isinstance(item, dict):
                inflight.pop(cid, None)
                changed = True
                continue
            cmd = item.get("cmd")
            if not isinstance(cmd, dict):
                inflight.pop(cid, None)
                changed = True
                continue
            ts = _as_float(item.get("ts"), 0.0)
            pid = _as_int(item.get("owner"), 0)
            attempts = max(1, _as_int(item.get("attempt"), 1))
            stale = (now - ts >= CMD_LEASE_SECONDS) or (pid <= 0) or (not _pid_alive(pid))
            if not stale:
                continue
            if attempts >= CMD_MAX_ATTEMPTS:
                inflight.pop(cid, None)
                state.setdefault("failed", []).append({
                    "id": cid, "task_id": str(cmd.get("task_id") or ""),
                    "action": str(cmd.get("action") or ""),
                    "error": str(item.get("error") or "command lease expired")[:300],
                    "ts": now,
                })
                changed = True
                continue
            item["owner"] = owner
            item["ts"] = now
            item["attempt"] = attempts + 1
            out.append(cmd)
            seen.add(cid)
            changed = True
        # 2) 读取新命令并认领
        offset = max(0, _as_int(state.get("offset"), 0))
        new_offset, cmds = read_commands(offset)
        if new_offset != offset:
            state["offset"] = new_offset
            changed = True
            for cmd in cmds:
                cid = str(cmd.get("id") or "").strip()
                if not cid:
                    cid = new_task_id("c")
                    cmd["id"] = cid
                if cid in seen:
                    continue
                if cid in inflight:
                    continue
                inflight[cid] = {"cmd": cmd, "owner": owner, "ts": now, "attempt": 1}
                out.append(cmd)
                seen.add(cid)
        if changed:
            try:
                _save_cmd_state_unlocked(state)
            except Exception:
                pass
        return out


def ack_worker_command(cmd_id):
    """命令处理成功：从 inflight 移除，后续不再重投。"""
    cid = str(cmd_id or "").strip()
    if not cid:
        return False
    try:
        os.makedirs(ROOT, exist_ok=True)
        with _FileLock(CMD_STATE_FILE):
            state = _load_cmd_state_unlocked()
            inflight = state.setdefault("inflight", {})
            if cid in inflight:
                inflight.pop(cid, None)
                _save_cmd_state_unlocked(state)
                return True
            return False
    except Exception:
        return False


def release_worker_command(cmd_id, error=""):
    """命令处理失败：立即释放等待重投；连续失败达到上限后记入 failed 并丢弃。"""
    cid = str(cmd_id or "").strip()
    if not cid:
        return False
    try:
        os.makedirs(ROOT, exist_ok=True)
        with _FileLock(CMD_STATE_FILE):
            state = _load_cmd_state_unlocked()
            inflight = state.setdefault("inflight", {})
            item = inflight.get(cid)
            if not isinstance(item, dict):
                return False
            attempts = max(1, _as_int(item.get("attempt"), 1))
            if attempts >= CMD_MAX_ATTEMPTS:
                inflight.pop(cid, None)
                cmd = item.get("cmd") if isinstance(item.get("cmd"), dict) else {}
                state.setdefault("failed", []).append({
                    "id": cid, "task_id": str(cmd.get("task_id") or ""),
                    "action": str(cmd.get("action") or ""),
                    "error": str(error or "command failed")[:300], "ts": _now(),
                })
            else:
                item["owner"] = 0
                item["ts"] = 0.0
                item["error"] = str(error or "")[:300]
            _save_cmd_state_unlocked(state)
            return True
    except Exception:
        return False


def reset_worker_command_offset(offset=None):
    """测试/维护：未指定 offset 时定位到文件末尾（忽略历史旧命令）。"""
    try:
        if offset is None:
            offset = os.path.getsize(COMMANDS_FILE) if os.path.isfile(COMMANDS_FILE) else 0
        os.makedirs(ROOT, exist_ok=True)
        with _FileLock(CMD_STATE_FILE):
            _save_cmd_state_unlocked({"offset": int(offset), "inflight": {}, "failed": []})
    except Exception:
        pass
