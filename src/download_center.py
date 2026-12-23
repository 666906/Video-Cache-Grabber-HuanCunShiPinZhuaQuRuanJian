# -*- coding: utf-8 -*-
"""下载记录统一页的数据聚合与筛选（纯逻辑，不依赖 Qt）。

把四类原本分散的数据合并成一张表，并保留来源、下载方式与去重关系：
1. 任务中心 task_store 的任务（进行中、等待、失败、完成等）
2. 下载历史 download_history.jsonl
3. 保存目录/链接目录里的已保存视频
4. auto_log.jsonl 与 saved_aweme.json 里的客户端/网页自动保存索引

同一文件只生成一行，优先级：任务 > 历史记录 > 本地已保存文件。
只做只读汇总，不修改任何文件。
"""

import json
import os
import re
import time

METHOD_CLIENT = "client"
METHOD_AUTO = "auto"
METHOD_LINK = "link"
METHOD_DEEP = "deep"
METHOD_LIVE = "live"
METHOD_LOCAL = "local"
METHOD_OTHER = "other"

METHOD_CHOICES = (
    ("", "全部方式", "All methods"),
    (METHOD_CLIENT, "客户端自动保存", "App auto-save"),
    (METHOD_AUTO, "网页自动保存", "Web auto-save"),
    (METHOD_LINK, "链接下载", "Link download"),
    (METHOD_DEEP, "深度嗅探", "Deep sniff"),
    (METHOD_LIVE, "直播录制", "Live recording"),
    (METHOD_LOCAL, "本地已保存", "Local file"),
)

METHOD_LABELS_ZH = {
    METHOD_CLIENT: "客户端自动保存",
    METHOD_AUTO: "网页自动保存",
    METHOD_LINK: "链接下载",
    METHOD_DEEP: "深度嗅探",
    METHOD_LIVE: "直播录制",
    METHOD_LOCAL: "本地已保存",
    METHOD_OTHER: "其他方式",
}
METHOD_LABELS_EN = {
    METHOD_CLIENT: "App auto-save",
    METHOD_AUTO: "Web auto-save",
    METHOD_LINK: "Link download",
    METHOD_DEEP: "Deep sniff",
    METHOD_LIVE: "Live recording",
    METHOD_LOCAL: "Local file",
    METHOD_OTHER: "Other",
}
METHOD_NOTES_ZH = {
    METHOD_CLIENT: "打开抖音客户端播放视频后自动保存；无需复制链接。",
    METHOD_AUTO: "在 Edge / Chrome 打开网页并播放视频，或 B站自动保存开启时自动保存。",
    METHOD_LINK: "在「链接下载」页粘贴视频链接后下载，可批量排队和改清晰度。",
    METHOD_DEEP: "在「自动保存」页的深度嗅探输入网址，自动查出页面里的视频源后下载。",
    METHOD_LIVE: "在直播页面开启自动保存后录制直播，结束后自动合并分段。",
    METHOD_LOCAL: "保存目录里已有的本地视频文件，没有对应的任务或历史记录。",
    METHOD_OTHER: "由其他入口保存的视频。",
}
METHOD_NOTES_EN = {
    METHOD_CLIENT: "Play a video in the Douyin desktop app; it saves automatically without pasting a link.",
    METHOD_AUTO: "Play a video in Edge/Chrome, or use Bilibili auto-save; it saves automatically.",
    METHOD_LINK: "Paste video links on the Link download tab to queue downloads and pick quality.",
    METHOD_DEEP: "Enter a page URL in the deep-sniff box on the Auto-save tab to find video sources.",
    METHOD_LIVE: "Start auto-save on a live page; segments are recorded and merged when it ends.",
    METHOD_LOCAL: "A video already present in a save folder without any task or history record.",
    METHOD_OTHER: "Saved through another entry point.",
}

ACTIVE_STATUSES = {"downloading", "recording"}
PENDING_STATUSES = {"queued", "waiting", "paused"}
SAVED_STATUSES = {"saved"}
FAILED_STATUSES = {"failed"}
CANCELLED_STATUSES = {"cancelled", "skipped"}
TERMINAL_STATUSES = SAVED_STATUSES | FAILED_STATUSES | CANCELLED_STATUSES

_STATUS_ALIASES = {
    "done": "saved",
    "success": "saved",
    "ok": "saved",
    "complete": "saved",
    "completed": "saved",
    "error": "failed",
    "canceled": "cancelled",
    "skip": "skipped",
    "running": "downloading",
    "starting": "downloading",
    "pending": "waiting",
    "paused": "paused",
    "wait": "waiting",
}

_GENERIC_TITLES = {
    "",
    "-",
    "抖音",
    "抖音-记录美好生活",
    "记录美好生活",
    "哔哩哔哩",
    "bilibili",
    "b站",
    "视频",
    "video",
    "untitled",
}

_DOUYIN_RE = re.compile(r"抖音|douyin|aweme", re.I)
_BILI_RE = re.compile(r"哔哩|bilibili|b站|bilivideo|b23\.tv|(?:^|[^a-z])bv[0-9a-z]{8,}", re.I)


def normalize_status(value):
    s = str(value or "").strip().lower()
    return _STATUS_ALIASES.get(s, s)


def status_group(status):
    s = normalize_status(status)
    if s in ACTIVE_STATUSES:
        return "active"
    if s in PENDING_STATUSES:
        return "pending"
    if s in SAVED_STATUSES:
        return "saved"
    if s in FAILED_STATUSES:
        return "failed"
    if s in CANCELLED_STATUSES:
        return "cancelled"
    return "other"


def status_label(status, lang="zh"):
    s = normalize_status(status)
    zh = {
        "downloading": "下载中",
        "recording": "录制中",
        "queued": "排队中",
        "waiting": "等待中",
        "paused": "已暂挂",
        "saved": "已保存",
        "failed": "失败",
        "skipped": "已跳过",
        "cancelled": "已取消",
    }
    en = {
        "downloading": "Downloading",
        "recording": "Recording",
        "queued": "Queued",
        "waiting": "Waiting",
        "paused": "Paused",
        "saved": "Saved",
        "failed": "Failed",
        "skipped": "Skipped",
        "cancelled": "Cancelled",
    }
    table = en if str(lang).lower().startswith("en") else zh
    return table.get(s, s or ("未知" if not str(lang).lower().startswith("en") else "Unknown"))


def method_label(method, lang="zh"):
    table = METHOD_LABELS_EN if str(lang).lower().startswith("en") else METHOD_LABELS_ZH
    return table.get(str(method or METHOD_OTHER), table[METHOD_OTHER])


def method_note(method, lang="zh"):
    table = METHOD_NOTES_EN if str(lang).lower().startswith("en") else METHOD_NOTES_ZH
    return table.get(str(method or METHOD_OTHER), table[METHOD_OTHER])


def _safe_float(value, default=0.0):
    try:
        n = float(value)
        if n != n or n in (float("inf"), float("-inf")):
            return default
        return n
    except Exception:
        return default


def _safe_int(value, default=0):
    try:
        return int(float(value))
    except Exception:
        return default


def _norm_path(path):
    path = str(path or "").strip()
    if not path:
        return ""
    try:
        return os.path.normcase(os.path.abspath(path))
    except Exception:
        return path.lower()


def _file_title(path):
    base = os.path.basename(str(path or "").replace("\\", "/"))
    stem = os.path.splitext(base)[0]
    m = re.match(r"^(.*)_([0-9A-Za-z]{6,12}|\d{13,25})$", stem)
    if m and m.group(1).strip():
        return m.group(1).strip()
    return stem.strip() or base


def _is_generic_title(title):
    t = str(title or "").strip()
    if not t:
        return True
    return t.lower() in _GENERIC_TITLES


def _display_title(title, file_path="", url="", page_url=""):
    t = str(title or "").strip()
    fp = str(file_path or "").strip()
    if fp:
        base = os.path.basename(fp.replace("\\", "/")).lower()
        # 历史记录常把文件名直接当标题：去掉扩展名和末尾 ID，列表更干净
        if not t or t.lower() == base:
            ft = _file_title(fp)
            if ft and not _is_generic_title(ft):
                return ft
            if ft:
                return ft
    if not _is_generic_title(t):
        return t
    if fp:
        ft = _file_title(fp)
        if ft and not _is_generic_title(ft):
            return ft
    for u in (page_url, url):
        if u:
            return str(u)
    return t or "（无标题）"


def _infer_site(*texts):
    hay = " ".join(str(x or "") for x in texts)
    if _DOUYIN_RE.search(hay):
        return "抖音"
    if _BILI_RE.search(hay):
        return "哔哩哔哩"
    return ""


def _canon_site(site):
    """统一站点显示名，避免「B站 / 哔哩哔哩 / bilibili」在筛选里裂成三份。"""
    s = str(site or "").strip()
    low = s.lower()
    if not s:
        return ""
    if s == "抖音" or low in ("douyin", "aweme") or "douyin" in low:
        return "抖音"
    if s in ("B站", "b站", "哔哩哔哩") or "bilibili" in low or "哔哩" in s:
        return "哔哩哔哩"
    return s


def _task_method(task):
    src = str(task.get("source") or "").strip().lower()
    kind = str(task.get("kind") or "").strip().lower()
    st = normalize_status(task.get("status"))
    if bool(task.get("live")) or kind == "live" or st == "recording":
        return METHOD_LIVE
    if src == "link":
        return METHOD_LINK
    if src == "deep":
        return METHOD_DEEP
    if src == "auto":
        return METHOD_AUTO
    return METHOD_OTHER


def _record_method(rec, client_files, browser_files):
    fp = _norm_path(rec.get("file"))
    if fp and fp in client_files:
        return METHOD_CLIENT
    src = str(rec.get("source") or "").strip().lower()
    kind = str(rec.get("kind") or "").strip().lower()
    via = str(rec.get("via") or "").strip().lower()
    st = normalize_status(rec.get("status"))
    if "deep" in via:
        return METHOD_DEEP
    if bool(rec.get("live")) or kind in ("live", "live_replay") or st == "recording":
        return METHOD_LIVE
    if src in (METHOD_CLIENT, METHOD_AUTO, METHOD_LINK, METHOD_DEEP, METHOD_LIVE):
        return src
    if src == "web":
        return METHOD_AUTO
    if kind in ("link",):
        return METHOD_LINK
    if kind in ("deep", "direct", "sniff", "m3u8", "hls", "dash"):
        return METHOD_DEEP if fp not in browser_files else METHOD_AUTO
    if kind in ("page", "web", "video"):
        return METHOD_AUTO
    if fp and fp in browser_files:
        return METHOD_AUTO
    return METHOD_OTHER


def _clean_detail(*vals, limit=360):
    out = []
    for v in vals:
        s = str(v or "").strip()
        if s and s not in out:
            out.append(s)
    return "；".join(out)[:limit]


_AUTOLOG_CACHE = {}


def read_autolog_index(path, max_bytes=4 * 1024 * 1024, use_cache=False):
    """只读 auto_log.jsonl 尾部，返回按文件路径索引的客户端/网页保存事件。

    use_cache=True 时按 (路径, 文件大小, mtime_ns) 缓存解析结果，供 GUI 轮询复用；
    默认 False 保证单测/外部调用每次都读到磁盘最新内容。
    """
    idx = {"client_files": {}, "browser_files": {}, "events": 0}
    p = str(path or "").strip()
    if not p or not os.path.isfile(p):
        return idx
    try:
        st = os.stat(p)
        size = st.st_size
        ck = (p, int(max_bytes))
        sig = (int(st.st_size), int(getattr(st, "st_mtime_ns", 0)))
        if use_cache:
            hit = _AUTOLOG_CACHE.get(ck)
            if hit and hit[0] == sig:
                return hit[1]
        with open(p, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()
            data = f.read()
        text = data.decode("utf-8", errors="replace")
    except Exception:
        return idx
    for line in text.splitlines():
        line = line.strip()
        if not line or '"event"' not in line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        ev = str(obj.get("event") or "")
        fp = str(obj.get("file") or "").strip()
        if not fp:
            continue
        norm = _norm_path(fp)
        if not norm:
            continue
        item = {
            "file": fp,
            "site": str(obj.get("site") or ""),
            "title": str(obj.get("title") or ""),
            "bytes": _safe_int(obj.get("bytes")),
            "kind": str(obj.get("kind") or ""),
            "key": str(obj.get("key") or ""),
            "aweme_id": str(obj.get("aweme_id") or ""),
            "ts": _safe_float(obj.get("ts")),
        }
        if ev == "saved":
            item["site"] = item["site"] or "抖音"
            idx["client_files"][norm] = item
            idx["events"] += 1
        elif ev == "browser-saved":
            idx["browser_files"][norm] = item
            idx["events"] += 1
    if use_cache:
        if len(_AUTOLOG_CACHE) > 8:
            _AUTOLOG_CACHE.clear()
        _AUTOLOG_CACHE[ck] = (sig, idx)
    return idx


def read_saved_aweme_map(path):
    """返回 {小写文件名: aweme_id}；文件缺失/损坏时返回空 dict。"""
    out = {}
    p = str(path or "").strip()
    if not p or not os.path.isfile(p):
        return out
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            data = json.load(f)
    except Exception:
        return out
    if not isinstance(data, dict):
        return out
    for aid, val in data.items():
        fn = ""
        if isinstance(val, str):
            fn = val
        elif isinstance(val, dict):
            fn = str(val.get("file") or val.get("name") or "")
        fn = os.path.basename(fn.replace("\\", "/")).strip().lower()
        aid_s = str(aid).strip()
        if fn and aid_s:
            out[fn] = aid_s
    return out


def _new_row(key, primary_kind, **kw):
    row = {
        "key": key,
        "kind": primary_kind,
        "task_id": "",
        "history_key": "",
        "has_task": False,
        "has_record": False,
        "has_file": False,
        "source": "",
        "kind_task": "",
        "method": METHOD_OTHER,
        "site": "",
        "title": "",
        "status": "",
        "progress": 0,
        "bytes": 0,
        "total": 0,
        "speed": 0.0,
        "file": "",
        "url": "",
        "page_url": "",
        "ts": 0.0,
        "updated": 0.0,
        "started": 0.0,
        "finished": 0.0,
        "err": "",
        "why": "",
        "detail": "",
        "live": False,
        "exists": False,
        "task": None,
        "record": None,
    }
    row.update(kw)
    return row


def _row_from_task(task, client_files, browser_files, aweme_files):
    tid = str(task.get("id") or "")
    fp = str(task.get("file") or "").strip()
    fnorm = _norm_path(fp)
    source = str(task.get("source") or "").strip().lower()
    kind = str(task.get("kind") or "").strip().lower()
    status = normalize_status(task.get("status"))
    live = bool(task.get("live")) or kind == "live" or status == "recording"
    method = _task_method(task)
    if fnorm and fnorm in client_files and method in (METHOD_AUTO, METHOD_OTHER):
        method = METHOD_CLIENT
    if fnorm and fnorm in browser_files:
        bk = str((browser_files.get(fnorm) or {}).get("kind") or "").lower()
        if bk == "live":
            if method in (METHOD_AUTO, METHOD_OTHER):
                method = METHOD_LIVE
            live = True
        elif method == METHOD_OTHER:
            method = METHOD_AUTO
    if fnorm and method == METHOD_OTHER:
        base = os.path.basename(fp.replace("\\", "/")).lower()
        if base in aweme_files:
            method = METHOD_CLIENT
    site = str(task.get("site") or "")
    title = str(task.get("title") or "")
    url = str(task.get("url") or "")
    page_url = str(task.get("page_url") or "")
    if not site:
        site = _infer_site(title, fp, url, page_url)
    title = _display_title(title, fp, url, page_url)
    ts = (_safe_float(task.get("updated")) or _safe_float(task.get("finished"))
          or _safe_float(task.get("started")) or _safe_float(task.get("ts")))
    if not ts and fnorm and fnorm in client_files:
        ts = _safe_float(client_files[fnorm].get("ts"))
    if not ts and fnorm and os.path.isfile(fp):
        try:
            ts = os.path.getmtime(fp)
        except Exception:
            ts = 0.0
    detail = _clean_detail(task.get("detail"), task.get("err"), task.get("why"))
    row = _new_row(
        "task:%s" % tid, "task",
        task_id=tid,
        has_task=True,
        source=source,
        kind_task=kind,
        method=method,
        site=site,
        title=title,
        status=status,
        progress=max(0, min(100, _safe_int(task.get("progress")))),
        bytes=max(0, _safe_int(task.get("bytes"))),
        total=max(0, _safe_int(task.get("total"))),
        speed=_safe_float(task.get("speed")),
        file=fp,
        url=url,
        page_url=page_url,
        ts=ts,
        updated=_safe_float(task.get("updated")),
        started=_safe_float(task.get("started")),
        finished=_safe_float(task.get("finished")),
        err=str(task.get("err") or ""),
        why=str(task.get("why") or ""),
        detail=detail,
        live=live,
        exists=bool(fp and os.path.isfile(fp)),
        task=task,
    )
    if status == "saved":
        row["progress"] = 100
    return row


def _merge_record_into_row(row, rec, hkey, client_files, browser_files):
    row["has_record"] = True
    if not row.get("history_key"):
        row["history_key"] = hkey
    if row.get("record") is None:
        row["record"] = rec
    fp = str(rec.get("file") or "").strip()
    if fp and not row.get("file"):
        row["file"] = fp
    if not row.get("url"):
        row["url"] = str(rec.get("url") or "")
    if not row.get("page_url"):
        row["page_url"] = str(rec.get("page_url") or "")
    rsite = str(rec.get("site") or "")
    if rsite and (not row.get("site") or row.get("site") == "其他"):
        row["site"] = rsite
    rtitle = str(rec.get("title") or "")
    if _is_generic_title(row.get("title")) and not _is_generic_title(rtitle):
        row["title"] = rtitle
    if not row.get("bytes") and rec.get("bytes"):
        row["bytes"] = _safe_int(rec.get("bytes"))
    if not row.get("ts") and rec.get("ts"):
        row["ts"] = _safe_float(rec.get("ts"))
    if not row.get("err") and rec.get("err"):
        row["err"] = str(rec.get("err") or "")
    if not row.get("why") and rec.get("why"):
        row["why"] = str(rec.get("why") or "")
    if not row.get("detail"):
        row["detail"] = _clean_detail(rec.get("detail"), rec.get("err"), rec.get("why"))
    rlive = bool(rec.get("live")) or str(rec.get("kind") or "").lower() in ("live", "live_replay")
    if rlive:
        row["live"] = True
        if row.get("method") in (METHOD_OTHER, METHOD_AUTO):
            row["method"] = METHOD_LIVE
    if row.get("method") == METHOD_OTHER:
        row["method"] = _record_method(rec, client_files, browser_files)
    return row


def _row_from_record(rec, hkey, client_files, browser_files, aweme_files):
    fp = str(rec.get("file") or "").strip()
    status = normalize_status(rec.get("status"))
    if not status:
        status = "saved" if fp else "failed"
    live = bool(rec.get("live")) or str(rec.get("kind") or "").lower() in ("live", "live_replay")
    method = _record_method(rec, client_files, browser_files)
    if method == METHOD_OTHER and fp:
        fnorm = _norm_path(fp)
        base = os.path.basename(fp.replace("\\", "/")).lower()
        if fnorm in client_files or base in aweme_files:
            method = METHOD_CLIENT
        elif fnorm in browser_files:
            bk = str((browser_files.get(fnorm) or {}).get("kind") or "").lower()
            method = METHOD_LIVE if bk == "live" else METHOD_AUTO
    site = str(rec.get("site") or "")
    url = str(rec.get("url") or "")
    page_url = str(rec.get("page_url") or "")
    title = _display_title(str(rec.get("title") or ""), fp, url, page_url)
    if not site:
        site = _infer_site(title, fp, url, page_url)
    ts = _safe_float(rec.get("ts"))
    if not ts and fp and os.path.isfile(fp):
        try:
            ts = os.path.getmtime(fp)
        except Exception:
            ts = 0.0
    row = _new_row(
        "rec:%s" % hkey, "record",
        history_key=hkey,
        has_record=True,
        source=str(rec.get("source") or "").lower(),
        kind_task=str(rec.get("kind") or "").lower(),
        method=method,
        site=site,
        title=title,
        status=status,
        progress=100 if status == "saved" else 0,
        bytes=max(0, _safe_int(rec.get("bytes"))),
        file=fp,
        url=url,
        page_url=page_url,
        ts=ts,
        updated=ts,
        err=str(rec.get("err") or ""),
        why=str(rec.get("why") or ""),
        detail=_clean_detail(rec.get("detail"), rec.get("err"), rec.get("why")),
        live=live,
        exists=bool(fp and os.path.isfile(fp)),
        record=rec,
    )
    return row


def _row_from_file(item, dir_role, client_files, browser_files, aweme_files):
    fp = str(item.get("path") or "").strip()
    fnorm = _norm_path(fp)
    base = os.path.basename(fp.replace("\\", "/")).lower()
    method = METHOD_LOCAL
    site = ""
    title = str(item.get("title") or "")
    ts = _safe_float(item.get("mtime"))
    idx_item = client_files.get(fnorm) or {}
    if fnorm in client_files or base in aweme_files:
        method = METHOD_CLIENT
        site = str(idx_item.get("site") or "抖音")
        if not ts:
            ts = _safe_float(idx_item.get("ts"))
    elif fnorm in browser_files:
        b = browser_files.get(fnorm) or {}
        bk = str(b.get("kind") or "").lower()
        method = METHOD_LIVE if bk == "live" else METHOD_AUTO
        site = str(b.get("site") or "")
        if not ts:
            ts = _safe_float(b.get("ts"))
    elif dir_role == "link":
        method = METHOD_LINK
    if not site:
        site = _infer_site(title, fp)
    row = _new_row(
        "file:%s" % (fnorm or fp), "file",
        method=method,
        site=site,
        title=_display_title(title, fp),
        status="saved",
        progress=100,
        bytes=max(0, _safe_int(item.get("size"))),
        file=fp,
        ts=ts,
        updated=ts,
        exists=bool(fp and os.path.isfile(fp)),
        has_file=True,
    )
    return row


def build_hub_rows(tasks=None, records=None, saved_files=None, autolog_path="",
                   saved_json_path="", use_cache=False):
    """合并任务、历史记录、已保存视频与 auto_log 索引，去重后按时间倒序返回。"""
    tasks = [t for t in (tasks or []) if isinstance(t, dict)]
    records = [r for r in (records or []) if isinstance(r, dict)]
    saved_files = [s for s in (saved_files or []) if isinstance(s, dict)]
    idx = read_autolog_index(autolog_path, use_cache=use_cache)
    client_files = idx["client_files"]
    browser_files = idx["browser_files"]
    aweme_files = read_saved_aweme_map(saved_json_path)

    rows = []
    by_file = {}
    by_history_key = {}

    # 1) 任务
    for t in tasks:
        row = _row_from_task(t, client_files, browser_files, aweme_files)
        rows.append(row)
        fnorm = _norm_path(row.get("file"))
        if fnorm:
            by_file.setdefault(fnorm, row)

    # 2) 历史记录（有同文件任务则合并；否则独立成行）
    for rec in records:
        hkey = str(rec.get("key") or "").strip()
        if not hkey:
            # 与 app_core.capture_record_key / delete_capture_records 保持同一套键（ts 统一为 float 字符串）
            hkey = "%s|%s|%s" % (rec.get("file") or "", _safe_float(rec.get("ts")), rec.get("title") or "")
        if hkey in by_history_key:
            continue
        fnorm = _norm_path(rec.get("file"))
        target = by_file.get(fnorm) if fnorm else None
        if target is not None:
            _merge_record_into_row(target, rec, hkey, client_files, browser_files)
            by_history_key[hkey] = target
            continue
        row = _row_from_record(rec, hkey, client_files, browser_files, aweme_files)
        rows.append(row)
        by_history_key[hkey] = row
        fnorm = _norm_path(row.get("file"))
        if fnorm:
            by_file.setdefault(fnorm, row)

    # 3) 已保存视频（补充/合并已有行，其余独立成行）
    for item in saved_files:
        fp = str(item.get("path") or "").strip()
        if not fp:
            continue
        fnorm = _norm_path(fp)
        row = by_file.get(fnorm)
        if row is not None:
            row["exists"] = bool(os.path.isfile(fp))
            row["has_file"] = True
            if not row.get("file"):
                row["file"] = fp
            if _is_generic_title(row.get("title")):
                row["title"] = _display_title(item.get("title"), fp)
            sz = max(0, _safe_int(item.get("size")))
            if sz and (not row.get("bytes") or normalize_status(row.get("status")) == "saved"):
                row["bytes"] = sz
            if not row.get("ts"):
                row["ts"] = _safe_float(item.get("mtime"))
            if not row.get("site"):
                row["site"] = _infer_site(row.get("title"), fp)
            if row.get("method") in (METHOD_OTHER, METHOD_LOCAL, ""):
                if fnorm in client_files or os.path.basename(fp.replace("\\", "/")).lower() in aweme_files:
                    row["method"] = METHOD_CLIENT
                    row["site"] = row.get("site") or "抖音"
                elif fnorm in browser_files:
                    bk = str((browser_files.get(fnorm) or {}).get("kind") or "").lower()
                    row["method"] = METHOD_LIVE if bk == "live" else METHOD_AUTO
                elif str(item.get("dir_role") or "") == "link":
                    row["method"] = METHOD_LINK
                else:
                    row["method"] = METHOD_LOCAL
            continue
        dir_role = str(item.get("dir_role") or "")
        row = _row_from_file(item, dir_role, client_files, browser_files, aweme_files)
        rows.append(row)
        by_file[fnorm] = row

    # 4) 统一整理排序与展示字段
    for row in rows:
        st = normalize_status(row.get("status"))
        row["status"] = st
        if st == "saved":
            row["progress"] = 100
        row["title"] = _display_title(row.get("title"), row.get("file"), row.get("url"), row.get("page_url"))
        row["site"] = (_canon_site(str(row.get("site") or "").strip())
                       or _canon_site(_infer_site(row.get("title"), row.get("file"))))
        row["detail"] = _clean_detail(row.get("detail"), row.get("err"), row.get("why"))
        row["exists"] = bool(row.get("file") and os.path.isfile(str(row.get("file"))))
        row["ts"] = _safe_float(row.get("ts"))

    def _sort_key(r):
        ts = _safe_float(r.get("ts")) or _safe_float(r.get("updated")) or _safe_float(r.get("finished"))
        active = 1 if normalize_status(r.get("status")) in (ACTIVE_STATUSES | PENDING_STATUSES) else 0
        return (ts, active)

    rows.sort(key=_sort_key, reverse=True)
    return rows


def filter_rows(rows, query="", status="", method="", site="", days=0, now=None):
    """按关键词、状态分组、下载方式、站点、最近天数筛选。"""
    q = str(query or "").strip().lower()
    terms = [x for x in q.split() if x]
    status = str(status or "").strip().lower()
    method = str(method or "").strip().lower()
    site_q = _canon_site(str(site or "").strip()).lower()
    try:
        days_n = int(days or 0)
    except Exception:
        days_n = 0
    if days_n <= 0:
        cutoff = 0.0
    else:
        base = time.time() if now is None else _safe_float(now, time.time())
        cutoff = base - days_n * 86400.0
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        st = normalize_status(r.get("status"))
        if status and status_group(st) != status:
            continue
        if method and str(r.get("method") or METHOD_OTHER) != method:
            continue
        if site_q:
            hay_site = " ".join((str(r.get("site") or ""), str(r.get("title") or ""),
                                 str(r.get("file") or ""))).lower()
            if site_q not in hay_site:
                continue
        ts_val = _safe_float(r.get("ts"))
        # 没有时间戳的旧记录/任务不因“最近 N 天”筛选凭空消失；只有明确早于截止时间的才过滤
        if cutoff and ts_val and ts_val < cutoff:
            continue
        if terms:
            hay = " ".join(str(r.get(k) or "") for k in (
                "title", "site", "file", "url", "page_url", "err", "why", "detail",
                "task_id", "history_key", "source", "kind_task", "method", "status")).lower()
            if any(term not in hay for term in terms):
                continue
        out.append(r)
    return out


def summarize(rows):
    total = len(rows or [])
    counts = {"active": 0, "pending": 0, "saved": 0, "failed": 0, "cancelled": 0, "other": 0}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        counts[status_group(r.get("status"))] = counts.get(status_group(r.get("status")), 0) + 1
    return {
        "total": total,
        "active": counts["active"],
        "pending": counts["pending"],
        "saved": counts["saved"],
        "failed": counts["failed"],
        "cancelled": counts["cancelled"],
        "other": counts["other"],
    }