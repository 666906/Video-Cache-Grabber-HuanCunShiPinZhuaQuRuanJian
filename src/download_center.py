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

import csv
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
    if (s in ("B站", "b站", "哔哩哔哩") or "bilibili" in low or "哔哩" in s
            or low == "b23.tv" or low.endswith(".b23.tv")
            or low in ("bili2233.cn", "bili22.cn", "bili33.cn", "biliplus.com")
            or "b23.tv" in low):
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
        "task_ids": [],
        "history_key": "",
        "history_keys": [],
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
        "cover_url": "",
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


def _task_sort_ts(task, status, finished):
    """任务在列表里的时间：完成后用完成时间，进行中/等待用创建或开始时间。

    不能用 updated：进度事件每几百毫秒刷新一次 updated，会让活跃行在自动刷新时来回跳动/重排。
    """
    if status in TERMINAL_STATUSES and finished:
        return finished
    return (_safe_float(task.get("ts")) or _safe_float(task.get("started"))
            or finished or _safe_float(task.get("updated")))


def _cover_url_from(obj):
    """从任务/历史或其 media_sel JSON 中取封面地址（用于记录详情预览缓存封面）。"""
    if not isinstance(obj, dict):
        return ""
    cu = str(obj.get("cover_url") or "").strip()
    if cu:
        return cu[:1024]
    raw = str(obj.get("media_sel") or "").strip()
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return str(data.get("cover_url") or "").strip()[:1024]
        except Exception:
            pass
    return ""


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
    finished = _safe_float(task.get("finished"))
    ts = _task_sort_ts(task, status, finished)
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
        task_ids=[tid] if tid else [],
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
        cover_url=_cover_url_from(task),
        ts=ts,
        updated=_safe_float(task.get("updated")),
        started=_safe_float(task.get("started")),
        finished=finished,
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


def _record_history_key(rec):
    hkey = str(rec.get("key") or "").strip()
    if not hkey:
        # 与 app_core.capture_record_key / delete_capture_records 保持同一套键（ts 统一为 float 字符串）
        hkey = "%s|%s|%s" % (rec.get("file") or "", _safe_float(rec.get("ts")), rec.get("title") or "")
    return hkey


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
        history_keys=[hkey] if hkey else [],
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
        cover_url=_cover_url_from(rec),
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
    # 没有任何任务/历史/自动保存索引的本地文件统一标为“本地已保存”（含链接保存目录里的孤儿文件）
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
        exists=True,
        has_file=True,
    )
    return row


# ---------------- 下载记录页的“清理/移除”抑制状态 ----------------
# 清空记录或移除一条记录后，auto_log.jsonl / saved_aweme.json 仍保留旧索引（它们还负责防重复保存），
# 不能直接删。用一个持久化的 hub_state.json 记住清理时间点和被移除文件的 (mtime_ns, size)：
#   - clear_before：早于该时间保存的事件不再把纯本地文件标成客户端/网页自动保存；
#   - suppressed[path]：被移除记录对应的文件在文件未变化前只显示为「本地已保存」。
_HUB_STATE_LOCK = __import__("threading").RLock()


def _default_hub_state():
    return {"version": 1, "clear_before": 0.0, "suppressed": {}, "updated": 0.0}


def load_hub_state(path):
    st = _default_hub_state()
    p = str(path or "").strip()
    if not p:
        return st
    try:
        if not os.path.isfile(p):
            return st
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return st
        st["clear_before"] = max(0.0, _safe_float(data.get("clear_before")))
        sup = data.get("suppressed")
        if isinstance(sup, dict):
            clean = {}
            for k, v in sup.items():
                nk = _norm_path(k)
                if not nk or not isinstance(v, (list, tuple)) or len(v) < 2:
                    continue
                try:
                    clean[nk] = [int(v[0]), int(v[1])]
                except Exception:
                    continue
            st["suppressed"] = clean
        st["updated"] = _safe_float(data.get("updated"))
    except Exception:
        return _default_hub_state()
    return st


def save_hub_state(path, state):
    p = str(path or "").strip()
    if not p:
        return False
    try:
        os.makedirs(os.path.dirname(os.path.abspath(p)) or ".", exist_ok=True)
        data = _default_hub_state()
        data["clear_before"] = max(0.0, _safe_float((state or {}).get("clear_before")))
        data["updated"] = _safe_float((state or {}).get("updated")) or time.time()
        sup = (state or {}).get("suppressed")
        data["suppressed"] = dict(sup) if isinstance(sup, dict) else {}
        tmp = p + ".tmp.%d" % os.getpid()
        with _HUB_STATE_LOCK:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, p)
        return True
    except Exception:
        try:
            if os.path.exists(p + ".tmp.%d" % os.getpid()):
                os.remove(p + ".tmp.%d" % os.getpid())
        except Exception:
            pass
        return False


def _file_sig(fp):
    try:
        st = os.stat(str(fp))
        return [int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1000000000))), int(st.st_size)]
    except Exception:
        return None


def hub_mark_cleared(path, state=None, now=None, files=None):
    """记录一次“清空记录”：之前保存的自动保存索引不再参与下载方式分类。

    files: 清空时列表里现有的本地文件路径。按文件签名快照记录（mtime_ns, size），
    避免仅靠秒级时间戳把“清空同一秒内新保存的文件”误判成旧文件。
    """
    st = state if isinstance(state, dict) else load_hub_state(path)
    ts = time.time() if now is None else _safe_float(now, time.time())
    st["clear_before"] = max(_safe_float(st.get("clear_before")), ts)
    st["updated"] = ts
    sup = st.setdefault("suppressed", {})
    for fp in files or []:
        nk = _norm_path(fp)
        if not nk:
            continue
        sig = _file_sig(fp)
        if sig is not None:
            sup[nk] = sig
    save_hub_state(path, st)
    return st


def hub_mark_files_suppressed(path, files, state=None, now=None):
    """记录被移除记录对应的文件签名；文件未被改动前只显示为本地已保存。"""
    st = state if isinstance(state, dict) else load_hub_state(path)
    sup = st.setdefault("suppressed", {})
    for fp in files or []:
        nk = _norm_path(fp)
        if not nk:
            continue
        sig = _file_sig(fp)
        if sig is not None:
            sup[nk] = sig
    st["updated"] = time.time() if now is None else _safe_float(now, time.time())
    save_hub_state(path, st)
    return st


def _row_file_suppressed(row, state, client_files, browser_files):
    """返回 True 表示这条纯本地行不应再被 auto_log/saved_aweme 标成客户端/网页自动保存。"""
    if not isinstance(state, dict):
        return False
    fp = str((row or {}).get("file") or "").strip()
    if not fp:
        return False
    fnorm = _norm_path(fp)
    sup = state.get("suppressed") or {}
    saved_sig = sup.get(fnorm)
    cur_sig = _file_sig(fp)
    if saved_sig and cur_sig is not None and list(saved_sig) == list(cur_sig):
        return True
    cb = _safe_float(state.get("clear_before"))
    if cb <= 0:
        return False
    item = client_files.get(fnorm) or browser_files.get(fnorm) or {}
    ev_ts = _safe_float((item or {}).get("ts"))
    if ev_ts > 0:
        return ev_ts <= cb
    # browser-saved 事件没有 ts：按文件修改时间判断是否早于清空时间
    if cur_sig is not None and cur_sig[0] < int(cb) * 1000000000:
        return True
    return False


def _candidate_rank(row):
    st = normalize_status((row or {}).get("status"))
    base = {
        "downloading": 650, "recording": 650,
        "paused": 550, "queued": 540, "waiting": 530,
        "saved": 450,
        "failed": 300,
        "cancelled": 200, "skipped": 200,
    }.get(st, 100)
    kind_rank = {"task": 2, "record": 1, "file": 0}.get(str((row or {}).get("kind") or ""), 0)
    ts = _safe_float((row or {}).get("ts")) or _safe_float((row or {}).get("updated"))
    # 同一状态：任务 > 历史记录 > 本地文件；同类型取较新的记录。已完成任务/记录/本地文件都排在失败任务之前。
    return (base + kind_rank * 0.1, ts)


def _merge_bucket(cands):
    """把同一文件的多条候选（任务/历史/本地文件）合成唯一一行。

    关键规则：
      - 文件真实存在且来自保存目录（有 saved 状态的本地候选）时，旧失败/取消任务不能把整行压成“失败”；
      - 同一状态的任务/历史/本地文件按 任务 > 历史 > 本地 取主行；
      - 所有 task_ids / history_keys 都累加，移除时一次清干净，不会删一条后同一文件又冒出来。
    """
    cands = [c for c in cands if isinstance(c, dict)]
    if not cands:
        return None
    primary = max(cands, key=_candidate_rank)
    out = dict(primary)
    out["task_ids"] = []
    out["history_keys"] = []
    out["has_task"] = False
    out["has_record"] = False
    out["has_file"] = False
    task_id = ""
    history_key = ""
    task_obj = None
    rec_obj = None
    for c in cands:
        ids = c.get("task_ids") if isinstance(c.get("task_ids"), list) else []
        if not ids and c.get("task_id"):
            ids = [c.get("task_id")]
        for tid in ids:
            tid_s = str(tid or "").strip()
            if tid_s and tid_s not in out["task_ids"]:
                out["task_ids"].append(tid_s)
        hks = c.get("history_keys") if isinstance(c.get("history_keys"), list) else []
        if not hks and c.get("history_key"):
            hks = [c.get("history_key")]
        for hk in hks:
            hk_s = str(hk or "").strip()
            if hk_s and hk_s not in out["history_keys"]:
                out["history_keys"].append(hk_s)
        if c.get("has_task") or c.get("task_id"):
            out["has_task"] = True
        if c.get("has_record") or c.get("history_key"):
            out["has_record"] = True
        if c.get("has_file"):
            out["has_file"] = True
        if not task_obj and isinstance(c.get("task"), dict):
            task_obj = c.get("task")
        if not rec_obj and isinstance(c.get("record"), dict):
            rec_obj = c.get("record")
        if c.get("live"):
            out["live"] = True
    # 以主行的 task_id / history_key 为优先，其他来自次要候选
    for c in [primary] + [x for x in cands if x is not primary]:
        if not task_id and c.get("task_id"):
            task_id = str(c.get("task_id"))
        if not history_key and c.get("history_key"):
            history_key = str(c.get("history_key"))
    out["task_id"] = task_id
    out["history_key"] = history_key
    out["task"] = task_obj or primary.get("task")
    out["record"] = rec_obj or primary.get("record")
    # 主行是“只有本地文件”的候选、且没有自动保存索引分类时，优先沿用次要任务/记录里的真实下载方式与链接信息
    if primary.get("kind") == "file" and str(primary.get("method") or "") in (METHOD_LOCAL, METHOD_OTHER, ""):
        best = None
        for c in cands:
            if c is primary or c.get("kind") == "file":
                continue
            if str(c.get("method") or "") not in (METHOD_LOCAL, METHOD_OTHER, ""):
                if best is None or _candidate_rank(c) > _candidate_rank(best):
                    best = c
        if best is not None:
            out["method"] = best.get("method") or out.get("method")
    # 补全缺失元数据（不改主行的状态/进度/错误信息）
    for c in [primary] + [x for x in cands if x is not primary]:
        for k in ("url", "page_url", "source", "kind_task", "cover_url"):
            if not out.get(k) and c.get(k):
                out[k] = c.get(k)
        if not out.get("file") and c.get("file"):
            out["file"] = c.get("file")
        if not out.get("site") and c.get("site"):
            out["site"] = c.get("site")
        if _is_generic_title(out.get("title")) and not _is_generic_title(c.get("title")):
            out["title"] = c.get("title")
        if not _safe_int(out.get("bytes")) and _safe_int(c.get("bytes")):
            out["bytes"] = _safe_int(c.get("bytes"))
        if str(out.get("method") or "") in (METHOD_OTHER, "") and c.get("method"):
            out["method"] = c.get("method")
        if not out.get("ts") and c.get("ts"):
            out["ts"] = c.get("ts")
        if not out.get("detail") and normalize_status(out.get("status")) not in SAVED_STATUSES:
            out["detail"] = c.get("detail") or ""
    # 主行是已保存状态时，不把次要失败任务的错误/原因带到已保存行上
    if normalize_status(out.get("status")) == "saved":
        out["err"] = ""
        out["why"] = ""
        out["progress"] = 100
    return out


def build_hub_rows(tasks=None, records=None, saved_files=None, autolog_path="",
                   saved_json_path="", use_cache=False, hub_state_path=""):
    """合并任务、历史记录、已保存视频与 auto_log 索引，同一文件只生成一行，按时间倒序返回。"""
    tasks = [t for t in (tasks or []) if isinstance(t, dict)]
    records = [r for r in (records or []) if isinstance(r, dict)]
    saved_files = [s for s in (saved_files or []) if isinstance(s, dict)]
    idx = read_autolog_index(autolog_path, use_cache=use_cache)
    client_files = idx["client_files"]
    browser_files = idx["browser_files"]
    aweme_files = read_saved_aweme_map(saved_json_path)
    hub_state = load_hub_state(hub_state_path) if str(hub_state_path or "").strip() else None

    buckets = {}      # fnorm -> [候选行]
    loose_rows = []   # 没有 file 的任务/历史各自独立成行

    def _add_candidate(row):
        fnorm = _norm_path(row.get("file"))
        if fnorm:
            buckets.setdefault(fnorm, []).append(row)
        else:
            loose_rows.append([row])

    # 1) 任务：每条任务先作为候选，同一文件的多个任务稍后合并为一行
    for t in tasks:
        _add_candidate(_row_from_task(t, client_files, browser_files, aweme_files))

    # 2) 历史记录：同一个 history_key 只收一次；同文件的记录也进入同一个桶
    seen_hk = set()
    for rec in records:
        hkey = _record_history_key(rec)
        if hkey in seen_hk:
            continue
        seen_hk.add(hkey)
        _add_candidate(_row_from_record(rec, hkey, client_files, browser_files, aweme_files))

    # 3) 保存目录里的已保存视频：作为 saved 候选进入同文件桶；文件已存在时优先级高于失败/取消任务
    seen_file = set()
    for item in saved_files:
        fp = str(item.get("path") or "").strip()
        if not fp:
            continue
        fnorm = _norm_path(fp)
        if fnorm in seen_file:
            continue
        seen_file.add(fnorm)
        _add_candidate(_row_from_file(item, str(item.get("dir_role") or ""), client_files, browser_files, aweme_files))

    groups = list(buckets.values()) + loose_rows
    rows = []
    for group in groups:
        row = _merge_bucket(group) if len(group) > 1 else dict(group[0])
        if not row:
            continue
        # ensure list fields exist on single-candidate rows too
        if not isinstance(row.get("task_ids"), list):
            row["task_ids"] = [str(row.get("task_id"))] if row.get("task_id") else []
        if not isinstance(row.get("history_keys"), list):
            row["history_keys"] = [str(row.get("history_key"))] if row.get("history_key") else []
        if row.get("task_id") and row["task_id"] not in row["task_ids"]:
            row["task_ids"].insert(0, str(row.get("task_id")))
        if row.get("history_key") and row["history_key"] not in row["history_keys"]:
            row["history_keys"].insert(0, str(row.get("history_key")))
        rows.append(row)

    # 4) 统一整理排序与展示字段
    exists_cache = {}
    for row in rows:
        st = normalize_status(row.get("status"))
        row["status"] = st
        if st == "saved":
            row["progress"] = 100
        row["title"] = _display_title(row.get("title"), row.get("file"), row.get("url"), row.get("page_url"))
        row["site"] = (_canon_site(str(row.get("site") or "").strip())
                       or _canon_site(_infer_site(row.get("title"), row.get("file"))))
        row["detail"] = _clean_detail(row.get("detail"), row.get("err"), row.get("why"))
        fp = str(row.get("file") or "")
        fn = _norm_path(fp)
        if fn:
            if fn not in exists_cache:
                exists_cache[fn] = bool(os.path.isfile(fp))
            row["exists"] = exists_cache[fn]
        else:
            row["exists"] = False
        # 清空记录/移除记录后，纯本地文件不再被旧 auto_log/saved_aweme 索引误标成客户端/网页自动保存
        if (hub_state and not row.get("has_task") and not row.get("has_record") and fp
                and _row_file_suppressed(row, hub_state, client_files, browser_files)):
            row["method"] = METHOD_LOCAL
        row["ts"] = _safe_float(row.get("ts"))

    def _sort_key(r):
        ts = _safe_float(r.get("ts"))
        active = 1 if normalize_status(r.get("status")) in (ACTIVE_STATUSES | PENDING_STATUSES) else 0
        return (ts, active)

    rows.sort(key=_sort_key, reverse=True)
    return rows


# CSV: 下载记录页当前筛选结果的导出（带 UTF-8 BOM，Excel 直接打开中文不乱码）
HUB_CSV_HEADERS_ZH = ["时间", "下载方式", "状态", "进度", "站点", "标题", "大小(字节)", "文件路径",
                      "来源链接", "页面链接", "任务ID", "历史键", "错误/说明"]
HUB_CSV_HEADERS_EN = ["Time", "Method", "Status", "Progress", "Site", "Title", "Size (bytes)", "File",
                      "Source URL", "Page URL", "Task ID", "History Key", "Error / Detail"]


def hub_rows_to_csv(path, rows, lang="zh"):
    """把统一下载记录行导出为 CSV（UTF-8 BOM）。返回写入条数；失败抛异常。"""
    p = str(path or "").strip()
    if not p:
        raise ValueError("empty csv path")
    is_en = str(lang or "").lower().startswith("en")
    headers = HUB_CSV_HEADERS_EN if is_en else HUB_CSV_HEADERS_ZH
    os.makedirs(os.path.dirname(os.path.abspath(p)) or ".", exist_ok=True)
    n = 0
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(headers)
        for r in rows or []:
            if not isinstance(r, dict):
                continue
            ts = _safe_float(r.get("ts"))
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else ""
            st = normalize_status(r.get("status"))
            method = str(r.get("method") or METHOD_OTHER)
            err = r.get("detail") or "；".join(x for x in (str(r.get("err") or ""), str(r.get("why") or "")) if x) or ""
            w.writerow([
                when,
                method_label(method, "en" if is_en else "zh"),
                status_label(st, "en" if is_en else "zh"),
                "%d%%" % max(0, min(100, _safe_int(r.get("progress")))) if st == "saved" or _safe_int(r.get("progress")) else "-",
                str(r.get("site") or ""),
                str(r.get("title") or ""),
                max(0, _safe_int(r.get("bytes"))),
                str(r.get("file") or ""),
                str(r.get("url") or ""),
                str(r.get("page_url") or ""),
                " ".join(str(x) for x in (r.get("task_ids") or []) if x) or str(r.get("task_id") or ""),
                " ".join(str(x) for x in (r.get("history_keys") or []) if x) or str(r.get("history_key") or ""),
                str(err),
            ])
            n += 1
    return n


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