# -*- coding: utf-8 -*-
"""批量与无人值守自动化（v5.1.0）。

包含：
  · 定时下载计划（一次/每天/每周）本地 JSON 存储与到期计算；
  · 目录监控：自动扫描 .url / .txt / .csv 链接清单并移入 processed 子目录；
  · CSV / TXT 链接导入导出与历史记录导出；
  · 持久化链接队列 + 优先级排序（高 > 普通 > 低，同级保持入队顺序）。
"""
import csv
import datetime as _dt
import json
import os
import re
import shutil
import time
import uuid

from file_lock import FileLock
from task_store import _default_root as default_root

PRIORITY_HIGH = "high"
PRIORITY_NORMAL = "normal"
PRIORITY_LOW = "low"
_PRIORITY_RANK = {PRIORITY_HIGH: 2, "2": 2, "高": 2, "1": 1, PRIORITY_NORMAL: 1, "普通": 1, "0": 0, PRIORITY_LOW: 0, "低": 0}
_REPEATS = ("once", "daily", "weekly")
_URL_RE = re.compile(r"https?://[^\s<>\"'，。；;]+", re.I)


def _now():
    return time.time()


def _as_bool(v, default=True):
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on", "是", "开启"):
        return True
    if s in ("0", "false", "no", "off", "否", "关闭"):
        return False
    return default


def _safe_float(v, default=0.0):
    try:
        n = float(v)
        if n != n or n in (float("inf"), float("-inf")):
            return default
        return n
    except Exception:
        return default


def _write_json_atomic(path, obj, indent=None):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp-%s" % uuid.uuid4().hex[:8]
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            if indent is None:
                json.dump(obj, f, ensure_ascii=False)
            else:
                json.dump(obj, f, ensure_ascii=False, indent=indent)
        os.replace(tmp, path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        raise


def _automation_root(root=""):
    return os.path.abspath(root) if root else default_root()


def schedules_path(root=""):
    return os.path.join(_automation_root(root), "schedules.json")


def queue_path(root=""):
    return os.path.join(_automation_root(root), "link_queue.json")


def watch_state_path(root=""):
    return os.path.join(_automation_root(root), "watch_state.json")


def normalize_priority(v):
    s = str(v if v is not None else "").strip().lower()
    if s in _PRIORITY_RANK:
        return {2: PRIORITY_HIGH, 1: PRIORITY_NORMAL, 0: PRIORITY_LOW}[_PRIORITY_RANK[s]]
    return PRIORITY_NORMAL


def priority_rank(v):
    return _PRIORITY_RANK.get(normalize_priority(v), 1)


def sort_queue_by_priority(items):
    indexed = list(enumerate(items or []))
    indexed.sort(key=lambda pair: (-priority_rank((pair[1] or {}).get("priority")), pair[0]))
    return [it for _, it in indexed]


# ---------------- 定时计划 ----------------
def load_schedules(root=""):
    p = schedules_path(root)
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    items = data.get("schedules") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    out = []
    for raw in items or []:
        s = sanitize_schedule(raw)
        if s:
            out.append(s)
    return out


def _save_schedules_unlocked(items, root=""):
    p = schedules_path(root)
    clean = [s for s in (sanitize_schedule(x) for x in items or []) if s]
    _write_json_atomic(p, {"version": 1, "schedules": clean}, indent=2)
    return clean


def save_schedules(items, root=""):
    """跨进程加锁覆盖保存计划表（直接改写整表时使用；RMW 请用 update_schedules/add/delete）。"""
    with FileLock(schedules_path(root)):
        return _save_schedules_unlocked(items, root)


def update_schedules(mutator, root=""):
    """原子读改写计划表：mutator(items) -> None 或新 items（或 (items, extra)）。"""
    with FileLock(schedules_path(root)):
        items = load_schedules(root)
        res = mutator(items)
        extra = None
        if res is None:
            new_items = items
        elif isinstance(res, tuple) and len(res) == 2:
            new_items, extra = res
        else:
            new_items = res
        clean = _save_schedules_unlocked(new_items, root)
        return clean, extra


def sanitize_schedule(raw):
    if not isinstance(raw, dict):
        return None
    url = str(raw.get("url") or "").strip()
    if not re.match(r"^https?://", url, re.I):
        return None
    at = str(raw.get("at") or "").strip()
    repeat = str(raw.get("repeat") or "once").strip().lower()
    if repeat not in _REPEATS:
        repeat = "once"
    if not at:
        return None
    # 校验时间格式（用当前时间而不是 epoch 0，避免 Windows 上 1970 本地时间戳转换报错）
    try:
        parse_at(at)
    except Exception:
        return None
    s = {
        "id": str(raw.get("id") or "").strip() or ("sch-" + uuid.uuid4().hex[:10]),
        "url": url[:4096],
        "at": at[:64],
        "repeat": repeat,
        "enabled": _as_bool(raw.get("enabled", True), True),
        "priority": normalize_priority(raw.get("priority", "normal")),
        "title": str(raw.get("title") or "").strip()[:240],
        "profile": str(raw.get("profile") or "").strip()[:64],
        "last_run": _safe_float(raw.get("last_run"), 0.0),
        "created": _safe_float(raw.get("created"), 0.0) or _now(),
    }
    # M1：由 API/MCP 等非本机用户入口写入的计划，执行前必须继续按不可信 URL 严格校验；
    # 桌面端用户手工添加的本地/局域网流媒体计划不受影响（保持原有设计）。
    if raw.get("ssrf_strict"):
        s["ssrf_strict"] = True
    if repeat == "weekly":
        wd = raw.get("weekday")
        if wd is not None and str(wd).strip() != "":
            try:
                wdi = int(wd)
                if 0 <= wdi <= 6:
                    s["weekday"] = wdi
            except Exception:
                pass
        if "weekday" not in s:
            # 未指定星期：HH:MM 计划取创建当天；具体日期/时间戳计划取目标日期当天，避免跑错星期
            try:
                if re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", s["at"]):
                    s["weekday"] = _dt.datetime.fromtimestamp(s["created"]).weekday()
                else:
                    s["weekday"] = _dt.datetime.fromtimestamp(parse_at(s["at"], now=s["created"])).weekday()
            except Exception:
                try:
                    s["weekday"] = _dt.datetime.fromtimestamp(s["created"]).weekday()
                except Exception:
                    s["weekday"] = _dt.datetime.now().weekday()
    return s


def add_schedule(raw, root="", strict_ssrf=False):
    raw2 = dict(raw) if isinstance(raw, dict) else raw
    if isinstance(raw2, dict) and strict_ssrf:
        raw2["ssrf_strict"] = True
    s = sanitize_schedule(raw2)
    if not s:
        raise ValueError("定时任务格式无效（需要 http(s) 链接与 at 时间）")
    with FileLock(schedules_path(root)):
        items = load_schedules(root)
        items = [x for x in items if x["id"] != s["id"]] + [s]
        _save_schedules_unlocked(items, root)
    return s


def delete_schedule(schedule_id, root=""):
    with FileLock(schedules_path(root)):
        items = load_schedules(root)
        kept = [x for x in items if x["id"] != schedule_id]
        if len(kept) == len(items):
            return False
        _save_schedules_unlocked(kept, root)
    return True


def toggle_schedule(schedule_id, root=""):
    """原子切换计划启停；返回 (found, enabled)。一次性任务重新启用时清空 last_run。"""
    with FileLock(schedules_path(root)):
        items = load_schedules(root)
        hit, new_on = False, False
        for s in items:
            if str(s.get("id") or "") != str(schedule_id or ""):
                continue
            hit = True
            new_on = not bool(s.get("enabled", True))
            s["enabled"] = new_on
            if new_on and str(s.get("repeat") or "once").lower() == "once":
                try:
                    if float(s.get("last_run") or 0) > 0:
                        s["last_run"] = 0.0
                except Exception:
                    s["last_run"] = 0.0
            break
        if hit:
            _save_schedules_unlocked(items, root)
    return hit, new_on


def parse_at(at, now=None):
    """支持 'HH:MM'（每天）、'YYYY-MM-DD HH:MM'、ISO8601、Unix 时间戳；返回 epoch 秒。"""
    now = time.time() if now is None else float(now)
    s = str(at or "").strip()
    if not s:
        raise ValueError("缺少时间")
    if re.match(r"^\d+(\.\d+)?$", s):
        return float(s)
    m = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", s)
    if m:
        now_dt = _dt.datetime.fromtimestamp(now)
        dt = now_dt.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=int(m.group(3) or 0), microsecond=0)
        if dt.timestamp() <= now:
            dt += _dt.timedelta(days=1)
        return dt.timestamp()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M"):
        try:
            return _dt.datetime.strptime(s, fmt).timestamp()
        except ValueError:
            continue
    try:
        v = _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if v.tzinfo is None:
            v = v.replace(tzinfo=_dt.datetime.now().astimezone().tzinfo)
        return v.timestamp()
    except Exception:
        raise ValueError("无法解析时间: " + s)


def schedule_due(schedule, now=None):
    """判断计划是否到期（不修改状态）。"""
    if not schedule or not schedule.get("enabled", True):
        return False
    now = time.time() if now is None else float(now)
    last = float(schedule.get("last_run") or 0)
    at = str(schedule.get("at") or "").strip()
    repeat = str(schedule.get("repeat") or "once").lower()
    try:
        if re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", at):
            m = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", at)
            now_dt = _dt.datetime.fromtimestamp(now)
            today = now_dt.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=int(m.group(3) or 0), microsecond=0)
            target_ts = today.timestamp()
            try:
                created = float(schedule.get("created") or 0)
            except Exception:
                created = 0.0
            if repeat == "once":
                # 一次性 HH:MM：按创建时刻推算下一次钟点；创建时当天钟点已过就等明天，绝不立即触发
                base = created if created > 0 else now
                try:
                    due_ts = parse_at(at, now=base)
                except Exception:
                    due_ts = target_ts
                return last <= 0 and now >= due_ts
            if repeat == "weekly":
                if int(schedule.get("weekday", now_dt.weekday())) != now_dt.weekday():
                    return False
                # 当天目标时刻早于创建时刻：等下周同一天，避免刚建好就立即执行
                if created > 0 and target_ts < created - 0.5:
                    return False
                return now >= target_ts and last < target_ts - 0.5
            # daily：当天目标时刻早于创建时刻则从明天开始
            if created > 0 and target_ts < created - 0.5:
                return False
            return now >= target_ts and last < target_ts - 0.5
        due_ts = parse_at(at, now=now)
        if repeat == "once":
            return last <= 0 and now >= due_ts
        if repeat == "daily":
            if now < due_ts:
                return False
            return last <= 0 or (now - last) >= 86400 - 60
        if repeat == "weekly":
            if now < due_ts:
                return False
            return last <= 0 or (now - last) >= 7 * 86400 - 60
        return False
    except Exception:
        return False


def _due_schedule_copies(now=None, root=""):
    """锁内快速读取到期计划快照（不执行任何网络/DNS 校验，不修改状态）。"""
    now = time.time() if now is None else float(now)
    with FileLock(schedules_path(root)):
        items = load_schedules(root)
    return [dict(s) for s in items if schedule_due(s, now)]


def preview_due_schedules(now=None, root=""):
    """返回到期计划快照；只在极短的文件锁内读取列表，网络校验必须在锁外完成。"""
    return _due_schedule_copies(now=now, root=root)


def _same_schedule_snapshot(current, snapshot):
    """判断计划在预览后是否被用户/其他进程改动（删除/启停/改时间/改 URL 都不等）。"""
    if not isinstance(current, dict) or not isinstance(snapshot, dict):
        return False
    return current == snapshot


def _select_unchanged_due(items, candidates, now):
    """在已持有文件锁的前提下，筛出仍与快照一致且到期的计划（按 id 去重）。"""
    by_id = {}
    for c in candidates or []:
        if isinstance(c, dict):
            sid = str(c.get("id") or "")
            if sid and sid not in by_id:
                by_id[sid] = dict(c)
    out = []
    if not by_id:
        return out
    for s in items or []:
        sid = str(s.get("id") or "")
        snap = by_id.get(sid)
        if not snap:
            continue
        if not _same_schedule_snapshot(s, snap):
            continue
        if not schedule_due(s, now):
            continue
        out.append((s, snap))
    return out


def confirm_due_schedules(candidates, now=None, root=""):
    """锁内复核候选计划仍存在、未被修改且仍到期；仅读取，不消费。

    用于 GUI 在真正入队前确认后台校验结果没有过期（乐观并发检查）。
    """
    now = time.time() if now is None else float(now)
    with FileLock(schedules_path(root)):
        items = load_schedules(root)
        matched = _select_unchanged_due(items, candidates, now)
    return [dict(snap) for _cur, snap in matched]


def consume_due_schedules(candidates, now=None, root="", history=None):
    """锁内复核候选仍到期且快照未变后，原子写入 last_run 并禁用一次性计划。

    返回实际消费的计划列表。快照不一致（被并发启用/修改/删除）或已不再到期的
    计划会被跳过，绝不覆盖并发操作；``history`` 仅记录实际消费的计划，供回滚。
    """
    now = time.time() if now is None else float(now)
    due = []
    with FileLock(schedules_path(root)):
        items = load_schedules(root)
        matched = _select_unchanged_due(items, candidates, now)
        changed = False
        for s, snap in matched:
            prev_last = snap.get("last_run", 0)
            prev_enabled = bool(snap.get("enabled", True))
            s["last_run"] = now
            if s.get("repeat") == "once":
                s["enabled"] = False
            due.append(dict(s))
            if history is not None:
                history.append({"id": str(s.get("id") or ""), "last_run": prev_last,
                                "enabled": prev_enabled, "consumed_last_run": now})
            changed = True
        if changed:
            _save_schedules_unlocked(items, root)
    return due


def collect_due_schedules(now=None, root="", validator=None, rejected=None, history=None):
    """返回到期的计划并更新 last_run；一次性计划执行后自动禁用。

    P3-01（enhanced10）：网络/DNS 校验（``validator``）完全放在文件锁之外：
    先在锁内取到期快照，释放锁后逐条校验；通过后再重新加锁复核计划仍存在、
    未被并发修改且仍到期，才原子写入 last_run/禁用。这样慢 DNS 校验或校验
    回调不会占用 schedules.json 文件锁，界面新增/启停/删除计划不再阻塞超时。

    P3-02（enhanced10）：校验期不修改计划；若调用方只调用 :func:`preview_due_schedules`
    并交给 GUI 入队，可再通过 :func:`confirm_due_schedules` / :func:`consume_due_schedules`
    完成乐观并发确认与消费，后台线程不再提前消耗一次性计划。

    ``validator(schedule)`` 返回空串/None/True 表示允许执行，返回非空错误字符串/False
    表示拒绝，抛异常按失败关闭处理；被拒绝的计划原样保留，不消耗。

    ``rejected`` 若传入列表，会追加 ``{"schedule": 副本, "error": 错误文本}``。
    ``history`` 若传入列表，会为每个实际消费的计划追加消费前状态与本次写入的
    last_run，供调用方在“已消费但入队失败”时通过 :func:`restore_consumed_schedules`
    精确回滚。
    """
    now = time.time() if now is None else float(now)
    candidates = preview_due_schedules(now=now, root=root)
    validated = []
    for s in candidates:
        if validator is not None:
            try:
                verdict = validator(s)
            except Exception as e:
                verdict = "validation error: " + repr(e)[:160]
            if verdict is True:
                verdict = ""
            elif verdict is False:
                verdict = "url blocked"
            elif verdict is None:
                verdict = ""
            else:
                verdict = str(verdict)
            if verdict:
                if rejected is not None:
                    rejected.append({"schedule": dict(s), "error": verdict})
                continue
        validated.append(dict(s))
    if not validated:
        return []
    return consume_due_schedules(validated, now=now, root=root, history=history)


def restore_consumed_schedules(history, root=""):
    """回滚本轮由 ``collect_due_schedules(history=...)`` 消费、但未能入队的计划。

    只有当前 last_run 仍等于该轮写入值时才恢复消费前状态，避免覆盖并发运行结果。
    返回实际恢复的计划数。
    """
    targets = {}
    for h in history or []:
        if not isinstance(h, dict):
            continue
        sid = str(h.get("id") or "")
        if sid:
            targets[sid] = h
    if not targets:
        return 0
    restored = 0
    with FileLock(schedules_path(root)):
        items = load_schedules(root)
        changed = False
        for s in items:
            sid = str(s.get("id") or "")
            h = targets.get(sid)
            if not h:
                continue
            try:
                cur_last = float(s.get("last_run") or 0)
                expected = float(h.get("consumed_last_run") or 0)
            except Exception:
                continue
            if abs(cur_last - expected) > 1e-6:
                continue
            s["last_run"] = h.get("last_run", 0)
            s["enabled"] = bool(h.get("enabled", True))
            changed = True
            restored += 1
        if changed:
            _save_schedules_unlocked(items, root)
    return restored


# ---------------- 链接导入导出 ----------------
def read_text_lines(path, limit=10000):
    try:
        with open(path, "rb") as f:
            raw = f.read(2 * 1024 * 1024)
        for enc in ("utf-8-sig", "utf-16", "gb18030", "big5", "latin-1"):
            if enc == "utf-16" and not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                continue
            try:
                text = raw.decode(enc)
                break
            except Exception:
                continue
        else:
            text = raw.decode("utf-8", "replace")
    except Exception:
        return []
    if len(text) > 2 * 1024 * 1024:
        text = text[:2 * 1024 * 1024]
    return text.splitlines()[:limit]


def _extract_urls_from_text(text):
    out = []
    for m in _URL_RE.finditer(str(text or "")):
        u = m.group(0).rstrip(".,;!?)]}，。；")
        if u and u not in out:
            out.append(u)
    return out


def _norm_item(raw, default_title=""):
    if isinstance(raw, str):
        raw = {"url": raw}
    if not isinstance(raw, dict):
        return None
    url = str(raw.get("url") or raw.get("link") or raw.get("链接") or "").strip()
    if not re.match(r"^https?://", url, re.I):
        return None
    item = {
        "url": url[:4096],
        "title": str(raw.get("title") or raw.get("标题") or default_title or "").strip()[:240],
        "priority": normalize_priority(raw.get("priority") or raw.get("优先级") or "normal"),
        "save_dir": str(raw.get("save_dir") or raw.get("目录") or "").strip()[:1024],
        "format": str(raw.get("format") or raw.get("格式") or "").strip()[:32],
        "profile": str(raw.get("profile") or raw.get("account") or raw.get("账号") or "").strip()[:64],
    }
    if raw.get("ssrf_strict"):
        item["ssrf_strict"] = True
    mi = raw.get("media_item")
    if isinstance(mi, dict):
        lk = str(mi.get("list_key") or "").strip()
        mu = str(mi.get("url") or "").strip()
        if lk in ("video", "audio", "bgm", "image") and re.match(r"^https?://", mu, re.I):
            try:
                idx = int(mi.get("index", 0))
            except Exception:
                idx = 0
            item["media_item"] = {
                "list_key": lk,
                "index": max(0, idx),
                "url": mu[:4096],
                "kind": str(mi.get("kind") or (
                    "video" if lk == "video" else "image" if lk == "image" else "audio"))[:16],
                "role": str(mi.get("role") or lk)[:16],
                "extract_audio": bool(mi.get("extract_audio")),
                "label": str(mi.get("label") or "")[:120],
            }
    return item


def import_links_file(path, limit=10000):
    """读取 .csv/.txt/.url 文件，返回规范化条目列表；无效条目跳过。"""
    ext = os.path.splitext(str(path))[1].lower()
    items = []
    if ext == ".csv":
        lines = read_text_lines(path, limit=limit)
        try:
            reader = csv.DictReader(lines)
            fields = {(str(f or "").strip().lower()) for f in (reader.fieldnames or [])}
            known_cols = {"url", "link", "链接", "title", "标题", "save_dir", "目录",
                          "priority", "优先级", "format", "格式", "profile", "account", "账号"}
            if fields & known_cols:
                for row in reader:
                    item = _norm_item(row)
                    if item:
                        items.append(item)
            else:
                # 无表头的 CSV（每行一个 URL）按文本提取，避免 DictReader 把首行 URL 当表头吃掉
                for line in lines:
                    for u in _extract_urls_from_text(line):
                        it = _norm_item({"url": u})
                        if it:
                            items.append(it)
        except Exception:
            for line in lines:
                for u in _extract_urls_from_text(line):
                    it = _norm_item({"url": u})
                    if it:
                        items.append(it)
    elif ext == ".url":
        for line in read_text_lines(path, limit=200):
            if line.strip().lower().startswith("url="):
                for u in _extract_urls_from_text(line.split("=", 1)[1]):
                    items.append(_norm_item({"url": u}))
    else:
        for line in read_text_lines(path, limit=limit):
            for u in _extract_urls_from_text(line):
                items.append(_norm_item({"url": u}))
    # 去重保持顺序
    out, seen = [], set()
    for it in items:
        if it["url"] in seen:
            continue
        seen.add(it["url"])
        out.append(it)
    return out


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell_safe(value):
    """防 CSV 公式注入：远程可控文本以 = + - @ 或制表符/回车开头时前置单引号。"""
    if value is None:
        return ""
    if isinstance(value, str) and value and value[0] in _CSV_FORMULA_PREFIXES:
        return "'" + value
    return value


def export_links_csv(path, items, fields=None):
    fields = fields or ["url", "title", "priority", "save_dir", "format", "profile"]
    rows = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        rows.append({k: _csv_cell_safe(it.get(k, "")) for k in fields})
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return len(rows)


def export_records_csv(path, records, fields=None):
    fields = fields or ["ts", "site", "title", "status", "url", "file", "bytes", "err", "why", "via"]
    rows = []
    for r in records or []:
        if not isinstance(r, dict):
            continue
        row = {}
        for k in fields:
            v = r.get(k, "")
            if k == "ts":
                try:
                    v = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(v)))
                except Exception:
                    v = str(v or "")
            row[k] = _csv_cell_safe(v)
        rows.append(row)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return len(rows)


# ---------------- 目录监控 ----------------
def _watch_state_load(root=""):
    try:
        with open(watch_state_path(root), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _watch_state_save(state, root=""):
    p = watch_state_path(root)
    _write_json_atomic(p, state)


def scan_watch_dirs(dirs, root="", move_processed=True, limit=500):
    """扫描监控目录中的 .url/.txt/.csv；新文件转成条目并移入 processed/ 防止重复导入。"""
    if isinstance(dirs, str):
        dirs = [x.strip() for x in re.split(r"[\n;]+", dirs) if x.strip()]
    state = _watch_state_load(root)
    seen = state.setdefault("processed", {})
    out = []
    now = time.time()
    for d in dirs or []:
        d = os.path.abspath(os.path.expanduser(str(d).strip()))
        if not d or not os.path.isdir(d):
            continue
        try:
            names = sorted(os.listdir(d))
        except Exception:
            continue
        for name in names:
            if len(out) >= limit:
                break
            low = name.lower()
            if not low.endswith((".url", ".txt", ".csv")):
                continue
            fp = os.path.join(d, name)
            if not os.path.isfile(fp):
                continue
            try:
                st = os.stat(fp)
            except Exception:
                continue
            sig = "%s|%s|%s" % (fp, st.st_size, int(st.st_mtime_ns))
            if sig in seen:
                continue
            # 刚写入的文件稍等，避免读到半截
            if now - st.st_mtime < 0.5:
                continue
            items = import_links_file(fp, limit=limit - len(out))
            seen[sig] = now
            if items:
                out.extend(items)
            if move_processed:
                dest_dir = os.path.join(d, "processed")
                try:
                    os.makedirs(dest_dir, exist_ok=True)
                    dest = os.path.join(dest_dir, "%s_%s" % (time.strftime("%Y%m%d_%H%M%S"), name))
                    if os.path.exists(dest):
                        dest = dest + "_%d" % int(time.time() * 1000)
                    shutil.move(fp, dest)
                except Exception:
                    pass
    # 清理 30 天前的记录，防止状态文件膨胀
    cutoff = now - 30 * 86400
    cleaned = {}
    for k, v in seen.items():
        try:
            if _safe_float(v, 0.0) >= cutoff:
                cleaned[k] = v
        except Exception:
            continue
    state["processed"] = cleaned
    _watch_state_save(state, root)
    return out


# ---------------- 持久化链接队列 ----------------
def load_queue(root=""):
    p = queue_path(root)
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    out = []
    for raw in items:
        item = _norm_item(raw)
        if not item:
            continue
        if isinstance(raw, dict):
            item["status"] = str(raw.get("status") or "queued")[:24]
            item["id"] = str(raw.get("id") or "").strip() or ("q-" + uuid.uuid4().hex[:10])
            item["added"] = _safe_float(raw.get("added"), 0.0) or _now()
        out.append(item)
    return out


def _save_queue_unlocked(items, root=""):
    p = queue_path(root)
    _write_json_atomic(p, {"version": 1, "items": list(items or [])}, indent=2)
    return list(items or [])


def save_queue(items, root=""):
    with FileLock(queue_path(root)):
        return _save_queue_unlocked(items, root)


def update_queue(mutator, root=""):
    """原子读改写队列：mutator(items) -> None / 新 items / (新 items, extra)。"""
    with FileLock(queue_path(root)):
        items = load_queue(root)
        res = mutator(list(items))
        extra = None
        if res is None:
            new_items = items
        elif isinstance(res, tuple) and len(res) == 2:
            new_items, extra = res
        else:
            new_items = res
        saved = _save_queue_unlocked(new_items, root)
        return saved, extra


def queue_add_item(raw, root="", limit=None, strict_ssrf=False):
    """原子入队（并发 API/MCP/CLI/GUI 不丢更新）；返回 (items, item)。"""
    if isinstance(raw, dict) and strict_ssrf:
        raw = dict(raw)
        raw["ssrf_strict"] = True

    def _mut(items):
        out, item = queue_add(items, raw)
        if limit:
            out = out[:int(limit)]
        return out, item
    return update_queue(_mut, root=root)


def queue_pop_item(root=""):
    """原子取出队首；返回 (items, item)。"""
    def _mut(items):
        return queue_pop_next(items)
    return update_queue(_mut, root=root)


def queue_add(items, raw):
    item = _norm_item(raw)
    if not item:
        return items, None
    item["status"] = "queued"
    item["id"] = "q-" + uuid.uuid4().hex[:10]
    item["added"] = _now()
    out = list(items or [])
    out.append(item)
    return sort_queue_by_priority(out), item


def queue_pop_next(items):
    """取出最高优先级的 queued 条目（同级 FIFO）。"""
    queued = [it for it in (items or []) if it.get("status") == "queued"]
    if not queued:
        return items, None
    queued_sorted = sort_queue_by_priority(queued)
    pick = queued_sorted[0]
    out = []
    removed = False
    for it in items or []:
        if not removed and it is pick:
            removed = True
            continue
        out.append(it)
    return out, pick