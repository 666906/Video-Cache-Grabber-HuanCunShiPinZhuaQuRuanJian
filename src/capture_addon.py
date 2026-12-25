# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""抖音电脑版 · 网络层抓流插件（mitmproxy addon，便携精简版）

原理：
  1. 抖音播放视频时会加载推荐流 / 详情 JSON，其中带有无水印 H.264 原片地址（play_addr_h264）。
  2. 播放器随后拉取视频流（bvc2 私有编码或 H.264 直连）。
  3. 本插件记录 JSON 里的 H.264 地址；看到播放器拉流后，按「对象 token」或「时长」匹配，
     直接把无水印 H.264 MP4 原片下载到保存目录。

与旧版相比：
  - 不再依赖 ffmpeg：用纯 Python 解析 MP4 盒（ftyp / moov / mvhd / avc1）校验；
  - 流式下载到 .part 临时文件，避免整段视频读进内存；
  - 只读取 JSON 响应体，视频流不碰 response.content，避免 mitmproxy 缓冲大视频；
  - 所有路径均来自环境变量，不写死用户名或目录。
"""
import copy
import json
import mmap
import os
import re
import ssl
import threading
import time
import urllib.parse
import urllib.request

from mitmproxy import http

try:
    import download_confirm as _download_confirm
except Exception:
    _download_confirm = None


def _desktop_dir():
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
            return buf.value
    except Exception:
        pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


TOOL = os.environ.get("DY_TOOL_DIR") or os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("DY_CAPTURE_ROOT") or os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "DouyinVideoHelper", "capture")
OUT = os.environ.get("DY_OUT_DIR") or os.path.join(_desktop_dir(), "缓存视频导出", "自动保存")
CATALOG = os.path.join(ROOT, "catalog.json")
SAVED = os.path.join(ROOT, "saved_aweme.json")
AUTOLOG = os.path.join(ROOT, "auto_log.jsonl")
QUEUE_PAUSE_FILE = os.path.join(ROOT, "queue_pause.json")
PENDING_FILE = os.path.join(ROOT, "capture_pending.json")
for _d in (ROOT, OUT):
    try:
        os.makedirs(_d, exist_ok=True)
    except Exception:
        pass

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
BASE_HDR = {"User-Agent": UA, "Referer": "https://www.douyin.com/", "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.9", "Accept-Encoding": "identity"}
# 桌面端不再设固定文件大小上限：超过 1 GB 时由 download_confirm 跨进程询问用户是否继续，
# 是否写得下由磁盘实际剩余空间决定（不足时给出明确中文提示并停止，避免无限重试）。
# 旧 500MB / 4GB 上限会误杀 4K 长视频（如实测 35 分钟 4K 视频超过 500MB 被算作 file too large）。

_lock = threading.RLock()
_catalog = {}       # aweme_id -> info
_seen_fid = set()   # 已触发过的视频流 fid
_seen_aid = {}      # fid -> aweme_id（已保存文件被删时可重新抓取）
_vpath_seen = set() # 调试：见过的视频流路径
_saved = {}         # 已保存的 aweme_id -> filename
_workers = {}       # 正在下载的 aweme_id
_h264_tokens = {}   # h264 URL 路径里的长对象 id(小写) -> aweme_id
_pending = {}       # 保存队列暂停时暂存的抓取任务（key -> job），恢复后由后台线程续跑
_PENDING_MAX_ATTEMPTS = 4
_PENDING_RETRY_DELAYS = (30.0, 120.0, 600.0)
_PENDING_DISK_RETRY_DELAY = 1800.0
_PENDING_WORKER_STARTED = False
_pending_io_lock = threading.Lock()
_DOUYIN_CAPTURE_ENABLED = os.environ.get("DY_DOUYIN_CAPTURE", "1").strip() != "0"


def _log(obj):
    try:
        if isinstance(obj, dict):
            obj = dict(obj)
            obj.setdefault("ts", time.time())
        with _lock:
            with open(AUTOLOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(obj, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _cleanup_hidden_parts():
    """启动时清掉上次进程被强杀遗留的 .<aweme_id>.part；否则会影响浏览器链路的“正在下载”判断。"""
    try:
        for n in os.listdir(OUT):
            if re.match(r"^\.[0-9]{6,}\.part$", n):
                try:
                    os.remove(os.path.join(OUT, n))
                except Exception:
                    pass
    except Exception:
        pass


# ---------- 持久化 ----------
def _saved_file_ok(fname):
    try:
        if not fname:
            return False
        fp = os.path.join(OUT, str(fname))
        return os.path.isfile(fp) and os.path.getsize(fp) > 50 * 1024
    except Exception:
        return False


def _claim_seen(key, aid=None):
    """同一视频流只触发一次下载；但若上次下载失败或成品已被删除，则允许重新触发。"""
    with _lock:
        if key in _seen_fid:
            prev_aid = _seen_aid.get(key) or aid or ""
            if not prev_aid:
                # Stream/probe still in flight (aid not resolved yet): keep deduplicating.
                # A failed probe or download explicitly calls _forget_seen()/discards the key.
                return False
            if _saved_file_ok(_saved.get(prev_aid) or ""):
                return False
            _seen_fid.discard(key)
            _seen_aid.pop(key, None)
        _seen_fid.add(key)
        if aid:
            _seen_aid[key] = aid
        return True


try:
    with open(SAVED, encoding="utf-8") as _sf:
        _saved = json.load(_sf)
    if not isinstance(_saved, dict):
        _saved = {}
except Exception:
    _saved = {}
# 用户手工删除/被清理工具删掉的成品：不能继续当作“已保存”而永久跳过，自动剔除记录允许重下
_saved = {k: v for k, v in _saved.items() if isinstance(k, str) and isinstance(v, str) and _saved_file_ok(v)}
try:
    with open(CATALOG, encoding="utf-8") as _cf:
        _cat = json.load(_cf)
    if isinstance(_cat, dict):
        _catalog = _cat
except Exception:
    _catalog = {}


def _register_tokens(urls, aid):
    with _lock:
        for u in (urls or []):
            try:
                p = urllib.parse.urlparse(u).path
                for seg in p.split("/"):
                    if len(seg) >= 24:
                        _h264_tokens[seg.lower()] = aid
            except Exception:
                pass


for _aid0, _it0 in list(_catalog.items()):
    try:
        _register_tokens(_it0.get("h264") or [], _aid0)
    except Exception:
        pass


def _persist_catalog():
    try:
        with _lock:
            items = sorted(_catalog.items(), key=lambda kv: kv[1].get("ts", 0), reverse=True)[:400]
            tmp = CATALOG + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(dict(items), f, ensure_ascii=False)
            os.replace(tmp, CATALOG)
    except Exception:
        pass


def _persist_saved():
    try:
        with _lock:
            tmp = SAVED + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(_saved, f, ensure_ascii=False, indent=1)
            os.replace(tmp, SAVED)
    except Exception:
        pass


def _queue_is_paused():
    """保存队列暂停开关（与 app_core.set_queue_paused / browser_worker._queue_is_paused 同源）。"""
    try:
        if not os.path.isfile(QUEUE_PAUSE_FILE):
            return False
        with open(QUEUE_PAUSE_FILE, "r", encoding="utf-8") as f:
            j = json.load(f)
        if not isinstance(j, dict):
            return False
        v = j.get("paused")
        if v is True:
            return True
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "on")
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return v == 1
        return False
    except Exception:
        return False


_pending_wake = threading.Event()
_PENDING_WORKER_ENABLED = True


def _load_pending():
    """加载暂停期间登记的待办任务（不设 TTL/条数上限，不再静默淘汰用户视频）。"""
    try:
        if not os.path.isfile(PENDING_FILE):
            return {}
        with open(PENDING_FILE, "r", encoding="utf-8") as f:
            rd = json.load(f)
        if not isinstance(rd, dict):
            return {}
        out = {}
        for k, v in rd.items():
            if isinstance(k, str) and isinstance(v, dict) and v.get("kind") in ("h264", "video"):
                out[k] = v
        return out
    except Exception as e:
        _log({"t": time.strftime("%H:%M:%S"), "event": "pending-load-error", "err": repr(e)[:200]})
        return {}


def _persist_pending():
    """原子落盘待办队列：进程内串行化 + 每次唯一临时文件，避免并发写覆盖或写坏 JSON。"""
    try:
        with _pending_io_lock:
            with _lock:
                snap = copy.deepcopy(_pending)
            tmp = "%s.%d.%d.tmp" % (PENDING_FILE, os.getpid(), threading.get_ident())
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(snap, f, ensure_ascii=False)
                    f.flush()
                    try:
                        os.fsync(f.fileno())
                    except Exception:
                        pass
                os.replace(tmp, PENDING_FILE)
            finally:
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except Exception:
                    pass
    except Exception as e:
        _log({"t": time.strftime("%H:%M:%S"), "event": "pending-persist-error", "err": repr(e)[:200]})


def _make_h264_pending_job(aweme, dur_ms, fid, why, live_url="", ts=None):
    job = {"kind": "h264", "aweme_id": str((aweme or {}).get("aweme_id") or ""),
           "aweme": copy.deepcopy(dict(aweme or {})), "dur_ms": dur_ms, "fid": fid,
           "why": why, "live_url": live_url or ""}
    if ts is not None:
        try:
            job["ts"] = float(ts)
        except Exception:
            pass
    return job


def _refresh_pending_h264(info):
    """目录里出现同一视频的新 H.264 地址时刷新待办，解除 needs_refresh/重试等待并立即续跑。"""
    try:
        aid = str((info or {}).get("aweme_id") or "")
        new_urls = (info or {}).get("h264") or []
        if not aid or not new_urls:
            return
        changed = False
        with _lock:
            job = _pending.get("h264:" + aid)
            if isinstance(job, dict):
                old = job.get("aweme") if isinstance(job.get("aweme"), dict) else {}
                old_urls = old.get("h264") or []
                if old_urls != new_urls:
                    job["aweme"] = copy.deepcopy(info)
                    job["live_url"] = ""
                    for fld in ("attempts", "next_ts", "needs_refresh", "last_err"):
                        job.pop(fld, None)
                    changed = True
        if changed:
            _persist_pending()
            _pending_wake.set()
    except Exception:
        pass


def _defer_job(key, job, event="deferred-paused", **meta):
    """保存队列暂停：只登记待抓任务，绝不启动下载；恢复后由后台线程按原顺序续跑。"""
    if not key:
        return
    job = copy.deepcopy(dict(job or {}))
    job.setdefault("ts", time.time())
    # 关闭抖音客户端自动保存时，本进程仍在为浏览器抓流；新登记的待办只能来自网页侧，
    # 标记 web_only 让后台线程在门控关闭时仍能补存，旧客户端待办（无此标记）继续保留等待。
    if not _DOUYIN_CAPTURE_ENABLED:
        job.setdefault("web_only", True)
    with _lock:
        prev = _pending.get(key)
        if isinstance(prev, dict):
            merged = copy.deepcopy(prev)
            old_ts = prev.get("ts")
            for fld, val in job.items():
                if fld == "ts":
                    continue
                if val is None or val == "" or val == [] or val == {}:
                    continue
                merged[fld] = val
            if old_ts:
                merged["ts"] = old_ts
            for fld in ("attempts", "next_ts", "needs_refresh", "last_err"):
                merged.pop(fld, None)
            _pending[key] = merged
        else:
            for fld in ("attempts", "next_ts", "needs_refresh", "last_err"):
                job.pop(fld, None)
            _pending[key] = job
    _persist_pending()
    rec = {"t": time.strftime("%H:%M:%S"), "event": event, "key": key}
    rec.update(meta)
    _log(rec)
    _pending_wake.set()


def _pending_job_ts(job):
    try:
        return float((job or {}).get("ts") or 0)
    except Exception:
        return 0.0


def _pop_pending_job(ready_only=False, now=None, web_only_only=False):
    """取出最早登记的一条待办；ready_only=True 时跳过退避等待/待刷新条目；
    web_only_only=True（关闭抖音客户端自动保存）时只取网页侧登记的 web_only 待办。"""
    now = time.time() if now is None else float(now)
    job, key = None, ""
    changed = False
    with _lock:
        keys = sorted(_pending.keys(), key=lambda k: _pending_job_ts(_pending.get(k)))
        for k in keys:
            ent = _pending.get(k)
            if not isinstance(ent, dict):
                _pending.pop(k, None)
                changed = True
                continue
            if web_only_only and not ent.get("web_only"):
                continue
            if ready_only:
                if ent.get("needs_refresh"):
                    continue
                try:
                    if float(ent.get("next_ts") or 0) > now:
                        continue
                except Exception:
                    pass
            job = _pending.pop(k, None)
            key = k
            changed = True
            break
    if changed:
        _persist_pending()
    return job, key


def _finish_pending_job(key):
    if not key:
        return
    removed = False
    with _lock:
        if key in _pending:
            _pending.pop(key, None)
            removed = True
    if removed:
        _persist_pending()


def _pending_job_aweme_id(job):
    if not isinstance(job, dict):
        return ""
    aid = str(job.get("aweme_id") or "")
    if not aid:
        snap = job.get("aweme")
        if isinstance(snap, dict):
            aid = str(snap.get("aweme_id") or "")
    return aid


def _finish_pending_for_aweme(aweme_id):
    """同一视频已保存/已跳过后，清理它对应的 h264 待办与所有同 aweme_id 的 bvc2 待办。"""
    aid = str(aweme_id or "")
    if not aid:
        return
    removed = False
    with _lock:
        hk = "h264:" + aid
        if hk in _pending:
            _pending.pop(hk, None)
            removed = True
        for k in list(_pending.keys()):
            if not str(k).startswith("video:"):
                continue
            if _pending_job_aweme_id(_pending.get(k)) == aid:
                _pending.pop(k, None)
                removed = True
    if removed:
        _persist_pending()


def _cleanup_superseded_video_pending(aweme_id, keep_fid=""):
    """新播放的 bvc2 流已匹配到同一视频时，清掉同 aweme_id 的旧 video 待办，避免重播换路径后残留。"""
    aid = str(aweme_id or "")
    if not aid:
        return
    keep_key = ("video:" + str(keep_fid or "")) if keep_fid else ""
    removed = False
    with _lock:
        for k in list(_pending.keys()):
            if not str(k).startswith("video:") or k == keep_key:
                continue
            if _pending_job_aweme_id(_pending.get(k)) == aid:
                _pending.pop(k, None)
                removed = True
    if removed:
        _persist_pending()


def _requeue_pending_failure(key, job, err="", permanent=False, delay=None, count_attempt=True):
    """失败不丢待办：保留原顺序，按退避重试；多次失败或需重新抓地址时保留并等待播放刷新。"""
    if not key:
        return
    now = time.time()
    job = copy.deepcopy(dict(job or {}))
    try:
        attempts = int(job.get("attempts") or 0)
    except Exception:
        attempts = 0
    if count_attempt:
        attempts += 1
    job["attempts"] = attempts
    job["last_err"] = str(err or "")[:200]
    wait = 0.0
    if permanent:
        job["needs_refresh"] = True
        job["next_ts"] = 0.0
    else:
        if delay is not None:
            wait = float(delay)
        else:
            delays = _PENDING_RETRY_DELAYS
            wait = float(delays[min(max(attempts - 1, 0), len(delays) - 1)]) if delays else 60.0
        if count_attempt and attempts >= _PENDING_MAX_ATTEMPTS:
            job["needs_refresh"] = True
            job["next_ts"] = 0.0
        else:
            job.pop("needs_refresh", None)
            job["next_ts"] = now + max(0.1, wait)
    with _lock:
        if key in _pending:
            # 已经有新的播放事件刷新了同一条待办，不用旧状态覆盖
            return
        _pending[key] = job
    _persist_pending()
    _pending_wake.set()
    _log({"t": time.strftime("%H:%M:%S"),
          "event": ("pending-needs-refresh" if job.get("needs_refresh") else "pending-retry"),
          "key": key, "attempts": attempts, "err": job["last_err"], "wait": round(wait, 1)})


def _run_pending_job(job):
    """按登记时的类型续跑一条暂存任务（保存队列恢复后调用），返回处理状态字符串。"""
    if not isinstance(job, dict):
        return "failed"
    kind = job.get("kind")
    if kind == "video":
        return _handle_video(job.get("url") or "", job.get("fid") or "", job.get("headers"),
                             _from_pending=True, _pending_ts=job.get("ts"), _pending_job=job)
    if kind == "h264":
        aid = str(job.get("aweme_id") or "")
        with _lock:
            aweme = _catalog.get(aid)
            if isinstance(aweme, dict):
                aweme = copy.deepcopy(aweme)
            else:
                snap = job.get("aweme")
                aweme = copy.deepcopy(snap) if isinstance(snap, dict) else None
        if not isinstance(aweme, dict) or not aweme:
            _log({"t": time.strftime("%H:%M:%S"), "event": "pending-missing", "aweme_id": aid})
            return "missing"
        aweme["aweme_id"] = str(aweme.get("aweme_id") or aid)
        if not (job.get("live_url") or aweme.get("h264")):
            _log({"t": time.strftime("%H:%M:%S"), "event": "pending-missing", "aweme_id": aid})
            return "missing"
        return _download_h264(aweme, float(job.get("dur_ms") or 0),
                              str(job.get("fid") or ("h264:" + aid)),
                              str(job.get("why") or "direct"),
                              job.get("live_url") or None,
                              _pending_ts=job.get("ts"))
    return "failed"


def _pending_worker_main():
    while True:
        try:
            if _PENDING_WORKER_ENABLED and not _queue_is_paused():
                # 关闭抖音客户端自动保存时，旧客户端待办保持保留；仅消费本进程为网页侧登记的 web_only 待办
                job, key = _pop_pending_job(ready_only=True, web_only_only=not _DOUYIN_CAPTURE_ENABLED)
                if job:
                    try:
                        res = _run_pending_job(job)
                    except Exception as e:
                        res = "failed"
                        _log({"t": time.strftime("%H:%M:%S"), "event": "pending-error",
                              "key": key, "err": repr(e)[:200]})
                    if res == "deferred":
                        pass
                    elif res in ("saved", True, None):
                        _finish_pending_job(key)
                    elif res == "busy":
                        _requeue_pending_failure(key, job, "busy", delay=5.0, count_attempt=False)
                    elif res == "declined":
                        _requeue_pending_failure(key, job, "declined", permanent=True)
                    elif res == "no_space":
                        # 磁盘空间不足只延迟重试，不消耗普通失败额度，避免 4 次后被误判 needs_refresh
                        _requeue_pending_failure(key, job, "no_space",
                                                 delay=_PENDING_DISK_RETRY_DELAY, count_attempt=False)
                    elif res == "missing":
                        _requeue_pending_failure(key, job, "missing", permanent=True)
                    else:
                        _requeue_pending_failure(key, job, str(res or "failed"))
                    time.sleep(0.3)
                    continue
        except Exception:
            pass
        _pending_wake.wait(0.35)
        _pending_wake.clear()


def _ensure_pending_worker():
    global _PENDING_WORKER_STARTED
    with _lock:
        if _PENDING_WORKER_STARTED:
            return
        _PENDING_WORKER_STARTED = True
    try:
        threading.Thread(target=_pending_worker_main, daemon=True,
                         name="capture-pending-queue").start()
    except Exception:
        with _lock:
            _PENDING_WORKER_STARTED = False


def _sanitize(s, n=26):
    s = re.sub(r"#\S+", "", s or "")
    s = re.sub(r"@\S+", "", s)
    s = re.sub(r"[\r\n\t]", " ", s)
    s = re.sub(r'[\\/:*?"<>|]', "", s)
    s = re.sub(r"\s+", " ", s).strip(" ._-#")
    return s[:n].strip() or "抖音视频"


# ---------- 目录：从 feed / 详情 JSON 收录视频 ----------
def _ingest_aweme(a):
    if not isinstance(a, dict):
        return
    v = a.get("video") or {}
    if not isinstance(v, dict):
        return
    aweme_id = str(a.get("aweme_id") or a.get("group_id") or "")
    if not aweme_id:
        return
    h264 = v.get("play_addr_h264") or {}
    urls = [u for u in (h264.get("url_list") or []) if isinstance(u, str) and u.startswith("http")]
    if not urls:
        return
    a2 = a.get("author") or {}
    info = {
        "aweme_id": aweme_id,
        "desc": (a.get("desc") or "").strip(),
        "author": (a2.get("nickname") or "") if isinstance(a2, dict) else "",
        "duration": v.get("duration") or 0,
        "w": v.get("width") or 0,
        "h": v.get("height") or 0,
        "h264": urls,
        "size": h264.get("data_size") or 0,
        "ts": time.time(),
    }
    with _lock:
        _catalog[aweme_id] = info
        _register_tokens(urls, aweme_id)
    _refresh_pending_h264(info)


def _ingest_feed_body(body):
    try:
        j = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return 0
    if not isinstance(j, dict):
        return 0
    n = 0
    al = j.get("aweme_list")
    if isinstance(al, list):
        for a in al:
            _ingest_aweme(a)
            n += 1
    ad = j.get("aweme_detail")
    if isinstance(ad, dict):
        _ingest_aweme(ad)
        n += 1
    ads = j.get("aweme_details")
    if isinstance(ads, list):
        for a in ads:
            _ingest_aweme(a)
            n += 1
    if n:
        _persist_catalog()
    return n


# ---------- HTTP 小工具 ----------
# 抖音 CDN 为国内直连资源，显式禁用系统/环境代理，避免系统代理残留或外部代理拖慢/切断抓取。
def _ssl_context():
    """系统证书库 + certifi 补充（Windows 便携 runtime 缺部分公共根证书时仍可正常校验）。"""
    try:
        ctx = ssl.create_default_context()
    except Exception:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.check_hostname = True
    try:
        import certifi
        ctx.load_verify_locations(cafile=certifi.where())
    except Exception:
        pass
    return ctx


_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=_ssl_context()))
_OPENER_CACHE = {}


def _probe_proxy_for(url):
    """addon 内部探测/下载抖音原片时也遵循显式代理模式（smart/upstream/direct）。

    D1/A3：统一调用 proxy_policy.should_use_upstream(..., media=True)；B站/CDN 与
    浏览器插件快速通道保持一致，任何模式都直连（刻意避免代理节点触发 B站风控）。
    """
    up = str(os.environ.get("DY_UPSTREAM_PROXY") or "").strip()
    mode = str(os.environ.get("DY_PROXY_MODE") or "smart").strip().lower()
    if not up or mode == "direct":
        return ""
    try:
        import proxy_policy as _pp
        return up if _pp.should_use_upstream(url=url, mode=mode, media=True) else ""
    except Exception:
        return up if mode == "upstream" else ""


def _opener_for(url):
    proxy = _probe_proxy_for(url)
    if not proxy:
        return _DIRECT_OPENER
    op = _OPENER_CACHE.get(proxy)
    if op is None:
        # D2：统一出站工厂（HTTP/SOCKS5 都支持，凭据不出进程，非法协议显式报错）。
        import proxy_transport
        op = proxy_transport.build_opener(
            proxy, handlers=[urllib.request.HTTPSHandler(context=_ssl_context())])
        _OPENER_CACHE[proxy] = op
    return op


def _open(url, rng=None, timeout=30, headers=None):
    h = dict(BASE_HDR)
    if headers:
        h.update(headers)
    if rng:
        h["Range"] = rng
    req = urllib.request.Request(url, headers=h)
    return _opener_for(url).open(req, timeout=timeout)


def _probe_mp4_duration_ms(url, req_headers=None):
    """只读少量字节，从 mp4 的 mvhd 盒子里取时长（毫秒）。"""
    total = 0
    try:
        with _open(url, "bytes=0-1023", 20, req_headers) as r:
            cr = r.headers.get("Content-Range") or ""
            size_s = cr.split("/")[-1].strip() if "/" in cr else ""
            if size_s.isdigit():
                total = int(size_s)
            else:
                cl_s = str(r.headers.get("Content-Length") or "").strip()
                total = int(cl_s) if cl_s.isdigit() else 0
            # 有的服务器忽略 Range 返回整片：必须限长，不能把整个视频读进内存
            head = r.read(1024)
    except Exception:
        head = b""

    def parse(buf):
        i = buf.find(b"mvhd")
        if i < 0 or i + 40 >= len(buf):
            return None
        p = i + 4
        ver = buf[p]
        p += 4
        if ver == 1:
            p += 16
            ts = int.from_bytes(buf[p:p + 4], "big")
            du = int.from_bytes(buf[p + 4:p + 12], "big")
        else:
            p += 8
            ts = int.from_bytes(buf[p:p + 4], "big")
            du = int.from_bytes(buf[p + 4:p + 8], "big")
        return (du / ts * 1000.0) if ts else None

    if head and len(head) >= 1024:
        d = parse(head)
        if d:
            return d
    try:
        with _open(url, "bytes=0-524287", 30, req_headers) as r:
            d = parse(r.read(524288))
            if d:
                return d
    except Exception:
        pass
    if total > 0:
        try:
            with _open(url, f"bytes={max(0, total - 1048576)}-{total - 1}", 30, req_headers) as r:
                d = parse(r.read(1048576))
                if d:
                    return d
        except Exception:
            pass
    return None


def _mp4_ok(path):
    """纯 Python 校验：是 MP4、含 moov/avc1(或 avc3) 且 mvhd 时长 > 0，不用 ffmpeg。"""
    try:
        if os.path.getsize(path) < 50000:
            return False
        with open(path, "rb") as f:
            mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
            try:
                if mm.find(b"ftyp", 0, 4096) < 0:
                    return False
                if mm.find(b"moov") < 0:
                    return False
                if mm.find(b"avc1") < 0 and mm.find(b"avc3") < 0:
                    return False
                i = mm.find(b"mvhd")
                if i >= 0 and i + 40 < len(mm):
                    ver = mm[i + 4]
                    if ver == 1:
                        ts = int.from_bytes(mm[i + 24:i + 28], "big")
                        du = int.from_bytes(mm[i + 28:i + 36], "big")
                    else:
                        ts = int.from_bytes(mm[i + 16:i + 20], "big")
                        du = int.from_bytes(mm[i + 20:i + 24], "big")
                    if ts and du <= 0:
                        return False
                return True
            finally:
                mm.close()
    except Exception:
        return False


# ---------- 匹配 + 下载 ----------
def _match_catalog(dur_ms, w, h):
    with _lock:
        items = list(_catalog.values())
    if not items:
        return None, "catalog-empty"
    if not dur_ms:
        return None, "no-dur"
    cands = []
    for it in items:
        d0 = it.get("duration") or 0
        if not d0:
            continue
        diff = abs(d0 - dur_ms)
        if diff <= 3000:
            cands.append((diff, -it.get("ts", 0), it))
    if not cands:
        return None, "no-match dur=%.0f" % dur_ms
    cands.sort(key=lambda x: (x[0], x[1]))
    best = cands[0]
    why = "exact" if best[0] <= 600 else ("near %dms" % best[0])
    return best[2], why


def _move_into_place(part, dest):
    """把 .part 原子改名为最终文件；若目标文件正被播放器占用（Windows PermissionError），
    自动改用带序号的新文件名，避免同一个视频因文件被占用而整次保存失败。"""
    try:
        os.replace(part, dest)
        return dest
    except PermissionError:
        base, ext = os.path.splitext(dest)
        for i in range(2, 100):
            alt = "%s_%d%s" % (base, i, ext)
            if os.path.exists(alt):
                continue
            try:
                os.replace(part, alt)
                return alt
            except PermissionError:
                continue
        raise


class _DownloadDeclined(Exception):
    """用户在 >1GB 确认弹窗中选择取消；不重试其它候选地址。"""


class _DiskSpaceStop(Exception):
    """磁盘空间不足；换候选地址也无法解决，直接停止重试。"""


def _download_h264(aweme, dur_ms, fid, why, live_url=None, _pending_ts=None):
    aweme_id = aweme["aweme_id"]
    skip_file = None
    stale_cache = False
    with _lock:
        if aweme_id in _saved:
            fn0 = _saved[aweme_id]
            if _saved_file_ok(fn0):
                skip_file = fn0
            else:
                _saved.pop(aweme_id, None)
                stale_cache = True
        if skip_file is None and aweme_id in _workers:
            return "busy"
    if stale_cache:
        _persist_saved()
    if skip_file is not None:
        _log({"t": time.strftime("%H:%M:%S"), "event": "skip-saved", "aweme_id": aweme_id, "file": skip_file})
        _finish_pending_for_aweme(aweme_id)
        return "saved"
    # 全局保存队列暂停：新匹配到的客户端视频绝不启动下载，登记后待恢复再保存
    if _queue_is_paused():
        _defer_job("h264:" + aweme_id,
                   _make_h264_pending_job(aweme, dur_ms, fid, why, live_url, _pending_ts),
                   "deferred-h264", aweme_id=aweme_id, fid=fid)
        return "deferred"
    with _lock:
        if aweme_id in _workers:
            return "busy"
        _workers[aweme_id] = True

    desc = _sanitize(aweme.get("desc") or "")
    fname = f"{desc}_{aweme_id[-8:]}.mp4"
    dest = os.path.join(OUT, fname)
    part = os.path.join(OUT, "." + aweme_id + ".part")
    urls = []
    if live_url:
        urls.append(live_url)
    for u in (aweme.get("h264") or []):
        if u not in urls:
            urls.append(u)
    last_err = ""
    skipped_large = ""
    ok = False
    deferred = False
    confirm_checked = False
    status = "failed"
    try:
        for u in urls[:5]:
            # 换候选地址前再检查一次暂停：暂停期间不能因为前一个地址失败而悄悄开始新下载
            if _queue_is_paused():
                deferred = True
                _defer_job("h264:" + aweme_id,
                           _make_h264_pending_job(aweme, dur_ms, fid, why, live_url, _pending_ts),
                           "deferred-h264", aweme_id=aweme_id, fid=fid)
                return "deferred"
            try:
                t0 = time.time()
                total = 0
                cl = 0
                last_disk_check = 0
                with _open(u, None, 180) as r, open(part, "wb") as f:
                    try:
                        cl = int(r.headers.get("Content-Length") or 0)
                    except Exception:
                        cl = 0
                    if cl > 0 and _download_confirm is not None and not confirm_checked \
                            and _download_confirm.needs_confirm(cl):
                        confirm_checked = True
                        allow, why_c = _download_confirm.request_confirmation(
                            cl, title=desc, site="抖音", kind="capture")
                        if not allow:
                            skipped_large = _download_confirm.declined_message(cl, why_c)
                            raise _DownloadDeclined(skipped_large)
                    if _download_confirm is not None:
                        _disk_err = _download_confirm.disk_space_problem(part, cl if cl > 0 else 0)
                        if _disk_err:
                            raise _DiskSpaceStop(_disk_err)
                    while True:
                        chunk = r.read(262144)
                        if not chunk:
                            break
                        f.write(chunk)
                        total += len(chunk)
                        if _download_confirm is not None:
                            if not confirm_checked and _download_confirm.needs_confirm(total):
                                confirm_checked = True
                                allow, why_c = _download_confirm.request_confirmation(
                                    total, title=desc, site="抖音", kind="capture")
                                if not allow:
                                    skipped_large = _download_confirm.declined_message(total, why_c)
                                    raise _DownloadDeclined(skipped_large)
                            if total - last_disk_check >= 32 * 1024 * 1024:
                                last_disk_check = total
                                _rem = max(0, cl - total) if cl > 0 else 0
                                _disk_err = _download_confirm.disk_space_problem(part, _rem)
                                if _disk_err:
                                    raise _DiskSpaceStop(_disk_err)
                if total < 50000:
                    last_err = "too-small %d" % total
                    continue
                if cl > 0 and total != cl:
                    last_err = "incomplete %d/%d" % (total, cl)
                    continue
                if not _mp4_ok(part):
                    last_err = "not-h264-mp4"
                    continue
                final_dest = _move_into_place(part, dest)
                secs = time.time() - t0
                with _lock:
                    _saved[aweme_id] = os.path.basename(final_dest)
                _persist_saved()
                _log({"t": time.strftime("%H:%M:%S"), "event": "saved", "aweme_id": aweme_id, "title": desc,
                      "why": why, "dur_ms": dur_ms, "bytes": total, "secs": round(secs, 1),
                      "file": final_dest, "fid": fid})
                ok = True
                status = "saved"
                _finish_pending_for_aweme(aweme_id)
                return "saved"
            except _DownloadDeclined as e:
                last_err = str(e)
                skipped_large = last_err
                status = "declined"
                break
            except _DiskSpaceStop as e:
                last_err = str(e)
                status = "no_space"
                break
            except Exception as e:
                if getattr(e, "errno", None) == 28:  # ENOSPC
                    last_err = "磁盘空间不足：写入失败（磁盘已满）"
                    status = "no_space"
                    break
                last_err = repr(e)[:200]
                continue
    finally:
        if not ok:
            try:
                if os.path.exists(part):
                    os.remove(part)
            except Exception:
                pass
        with _lock:
            _workers.pop(aweme_id, None)
            if not ok and not deferred:
                _seen_fid.discard(fid)
                _seen_aid.pop(fid, None)
        if not ok and not deferred:
            if skipped_large:
                _log({"t": time.strftime("%H:%M:%S"), "event": "skip-large", "aweme_id": aweme_id,
                      "title": desc, "err": skipped_large, "fid": fid})
            else:
                _log({"t": time.strftime("%H:%M:%S"), "event": "failed", "aweme_id": aweme_id,
                      "err": last_err, "fid": fid})
    return status


# Made by Glum Ghost (666906) · GitHub: https://github.com/666906 · Follow for updates
def _forget_seen(fid):
    with _lock:
        _seen_fid.discard(fid)
        _seen_aid.pop(fid, None)


def _handle_video(url, fid, req_headers, _from_pending=False, _pending_ts=None, _pending_job=None):
    try:
        hint = _pending_job if isinstance(_pending_job, dict) else None
        if _queue_is_paused():
            job = {"kind": "video", "url": url, "fid": fid, "headers": req_headers or {}}
            if _pending_ts is not None:
                try:
                    job["ts"] = float(_pending_ts)
                except Exception:
                    pass
            if hint:
                for fld in ("aweme_id", "dur_ms", "aweme", "web_only"):
                    if fld in hint and hint.get(fld) not in (None, "", {}, []):
                        job[fld] = copy.deepcopy(hint[fld])
            _defer_job("video:" + fid, job, "deferred-video", fid=fid)
            return "deferred"
        # 首次匹配成功后写入的 aweme 快照：重启/目录裁剪/旧流地址失效后仍可直接续下，不再依赖旧 URL 探测
        if hint:
            hint_aid = str(hint.get("aweme_id") or "")
            if hint_aid:
                aweme = None
                with _lock:
                    aw = _catalog.get(hint_aid)
                    if isinstance(aw, dict) and aw:
                        aweme = copy.deepcopy(aw)
                if aweme is None:
                    snap = hint.get("aweme")
                    if isinstance(snap, dict) and snap:
                        aweme = copy.deepcopy(snap)
                if aweme is not None:
                    aweme["aweme_id"] = str(aweme.get("aweme_id") or hint_aid)
                    try:
                        dur_hint = float(hint.get("dur_ms") or aweme.get("duration") or 0)
                    except Exception:
                        dur_hint = 0.0
                    with _lock:
                        _seen_aid[fid] = aweme["aweme_id"]
                    _cleanup_superseded_video_pending(aweme["aweme_id"], keep_fid=fid)
                    _log({"t": time.strftime("%H:%M:%S"), "event": "matched", "fid": fid,
                          "aweme_id": aweme["aweme_id"], "why": "pending-snapshot",
                          "title": (aweme.get("desc") or "")[:40]})
                    return _download_h264(aweme, dur_hint, fid, "pending-snapshot", _pending_ts=_pending_ts)
        _log({"t": time.strftime("%H:%M:%S"), "event": "video-seen", "fid": fid, "url": url[:160]})
        dur = None
        for _ in range(3):
            dur = _probe_mp4_duration_ms(url, req_headers)
            if dur:
                break
            time.sleep(0.5)
        _log({"t": time.strftime("%H:%M:%S"), "event": "probe", "fid": fid, "dur_ms": dur})
        if not dur:
            _forget_seen(fid)
            return "failed"
        aweme, why = _match_catalog(dur, 0, 0)
        if aweme is None:
            for _ in range(10):
                time.sleep(1.0)
                aweme, why = _match_catalog(dur, 0, 0)
                if aweme:
                    break
        if aweme is None:
            _forget_seen(fid)
            _log({"t": time.strftime("%H:%M:%S"), "event": "unmatched", "fid": fid, "dur_ms": dur, "why": why})
            return "failed"
        with _lock:
            _seen_aid[fid] = aweme["aweme_id"]
        if hint is not None:
            try:
                hint["aweme_id"] = aweme["aweme_id"]
                hint["dur_ms"] = dur
                hint["aweme"] = copy.deepcopy(aweme)
            except Exception:
                pass
        _cleanup_superseded_video_pending(aweme["aweme_id"], keep_fid=fid)
        _log({"t": time.strftime("%H:%M:%S"), "event": "matched", "fid": fid, "aweme_id": aweme["aweme_id"],
              "why": why, "title": (aweme.get("desc") or "")[:40]})
        return _download_h264(aweme, dur, fid, why, _pending_ts=_pending_ts)
    except Exception as e:
        _forget_seen(fid)
        _log({"t": time.strftime("%H:%M:%S"), "event": "worker-error", "err": repr(e)[:300]})
        return "failed"


# ---------- mitmproxy 钩子 ----------
class Capture:
    def response(self, flow: http.HTTPFlow):
        try:
            req = flow.request
            resp = flow.response
            if resp is None:
                return
            url = req.pretty_url
            host = (req.host or "").lower()
            path = req.path.split("?")[0]
            low_path = path.lower()
            ct = (resp.headers.get("content-type") or "").lower()
            is_video_host = ("douyinvod" in host or "/video/tos/" in low_path
                             or "bytecdn" in host or "smtcdns" in host)
            is_json = "json" in ct
            # 只信任抖音/字节官方接口返回的推荐流 JSON：插件同时挂在浏览器抓取代理上，
            # 绝不能因为其它网站的 JSON 里碰巧出现 aweme_list/play_addr_h264 就写入目录，
            # 否则可能被注入伪造条目，污染时长匹配并下载到错误/恶意地址。
            is_douyin_feed_host = any(host == d or host.endswith("." + d)
                                      for d in ("douyin.com", "iesdouyin.com", "amemv.com", "snssdk.com"))

            # 1) 视频流：只在需要时读取 JSON；绝不访问视频响应的 content（避免缓冲大文件）
            if is_json and is_douyin_feed_host:
                try:
                    body = resp.content or b""
                except Exception:
                    body = b""
                if len(body) > 2000 and (b"play_addr_h264" in body or b"aweme_list" in body
                                         or b"aweme_detail" in body):
                    n = _ingest_feed_body(body)
                    if n:
                        _log({"t": time.strftime("%H:%M:%S"), "event": "feed-ingested", "n": n,
                              "len": len(body), "url": url[:120]})

            if is_video_host:
                # 0) 调试：每种视频流路径只记一次（用 Header 长度，不读取响应体）
                key = low_path[:140]
                with _lock:
                    first_seen = key not in _vpath_seen
                    if first_seen:
                        _vpath_seen.add(key)
                if first_seen:
                    _log({"t": time.strftime("%H:%M:%S"), "event": "vreq", "host": host,
                          "tail": low_path[-70:], "ct": ct[:30],
                          "len": resp.headers.get("content-length", ""), "st": resp.status_code})

                # 2a) 直接请求 H.264 原片地址 → 路径里的对象 id 直接对上目录
                if "media-video" not in low_path and resp.status_code in (200, 206):
                    aid = None
                    aweme = None
                    with _lock:
                        for seg in low_path.split("/"):
                            if len(seg) >= 24:
                                hit = _h264_tokens.get(seg.lower())
                                if hit:
                                    aid = hit
                                    break
                        if aid:
                            aweme = _catalog.get(aid)
                    if aid and aweme:
                        fkey = "h264:" + aid
                        fresh = _claim_seen(fkey, aid)
                        if fresh:
                            _log({"t": time.strftime("%H:%M:%S"), "event": "fresh-h264",
                                  "aweme_id": aid, "title": (aweme.get("desc") or "")[:30]})
                            if _queue_is_paused():
                                _defer_job("h264:" + aid,
                                           _make_h264_pending_job(aweme, 0, fkey, "direct", url),
                                           "deferred-h264", aweme_id=aid, fid=fkey)
                            else:
                                _finish_pending_job("h264:" + aid)
                                threading.Thread(target=_download_h264,
                                                 args=(aweme, 0, fkey, "direct", url), daemon=True).start()

                # 2b) bvc2 等私有编码流 → 读 mvhd 时长，回目录里找同一视频的 H.264 地址再下
                elif "media-video" in low_path:
                    # 用完整路径做流去重键，避免长路径前 240 字符相同导致不同视频被误判为同一流
                    vkey = "bvc2:" + low_path
                    fresh = _claim_seen(vkey)
                    if fresh:
                        _log({"t": time.strftime("%H:%M:%S"), "event": "fresh-video", "key": vkey[-70:]})
                        if _queue_is_paused():
                            _defer_job("video:" + vkey,
                                       {"kind": "video", "url": url, "fid": vkey, "headers": {}},
                                       "deferred-video", fid=vkey)
                        else:
                            _finish_pending_job("video:" + vkey)
                            threading.Thread(target=_handle_video, args=(url, vkey, None), daemon=True).start()
        except Exception as e:
            _log({"t": time.strftime("%H:%M:%S"), "event": "addon-error", "err": repr(e)[:300]})


_cleanup_hidden_parts()
try:
    _pending.update(_load_pending())
except Exception:
    pass
_ensure_pending_worker()
_log({"t": time.strftime("%H:%M:%S"), "event": "addon-loaded", "pid": os.getpid(),
      "catalog": len(_catalog), "saved": len(_saved), "pending": len(_pending)})
addons = [Capture()]

# 浏览器视频抓取插件（同目录 browser_addon.py）：只识别页面/媒体并入队，由 browser_worker.py 下载
try:
    import sys as _sys
    _here = os.path.dirname(os.path.abspath(__file__))
    if _here not in _sys.path:
        _sys.path.insert(0, _here)
    import browser_addon as _browser_addon
    addons += list(getattr(_browser_addon, "addons", []) or [])
except Exception as _be:
    _log({"t": time.strftime("%H:%M:%S"), "event": "addon-error",
          "err": "browser_addon 加载失败：" + repr(_be)[:250]})
