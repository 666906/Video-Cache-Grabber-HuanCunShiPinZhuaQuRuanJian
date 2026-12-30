# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""视频保存 worker（由「缓存视频抓取软件」主程序启动）

读取 capture/browser_jobs.jsonl：
  · page      -> yt-dlp（+ ffmpeg 合并）或抖音原生无水印解析
  · direct    -> 直链分块下载（mp4/webm/flv）或 yt-dlp（HLS m3u8）
  · ytstreams -> YouTube googlevideo 视频/音频直链分别下载后 ffmpeg 合成
全程走 DY_UPSTREAM_PROXY（Hiddify 等上游代理）或直连，不读写系统代理。
"""
import atexit
import hashlib
import json
import gzip
import os
import queue
import random
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import safe_headers
try:
    import media_validation as _mv
except Exception:  # pragma: no cover
    _mv = None

try:
    import douyin_share
except Exception:
    douyin_share = None

try:
    import download_confirm as _download_confirm
except Exception:
    _download_confirm = None

try:
    import format_policy as _fmt_policy
except Exception:
    _fmt_policy = None

try:
    import proxy_policy as _proxy_policy
except Exception:
    _proxy_policy = None

try:
    import site_registry as _site_registry
except Exception:
    _site_registry = None

try:
    import site_extractors
except Exception:
    site_extractors = None

try:
    import ytdlp_runtime as _ytdlp_runtime
except Exception:
    _ytdlp_runtime = None

try:
    import nmre_engine as _nmre_engine
except Exception:
    _nmre_engine = None

try:
    import task_store as _task_store
except Exception:
    _task_store = None

try:
    import download_limits as _dl_limits
except Exception:
    _dl_limits = None

try:
    import auth_profiles as _auth_profiles
except Exception:
    _auth_profiles = None

try:
    import postprocess as _postprocess
except Exception:
    _postprocess = None

try:
    import live_extras as _live_extras
except Exception:
    _live_extras = None


# ---- v5.1.0：运行中任务暂停 / 恢复（协作式 + 子进程挂起） ----
_PAUSE_LOCK = threading.RLock()
_PAUSE_EVENTS = {}      # key -> threading.Event（set 表示已暂停）
_ACTIVE_JOB_KEYS = set()
_POSTPROCESS_DONE = set()
_RUNTIME_CFG_CACHE = {"ts": 0.0, "path": "", "data": {}}


def _is_paused_key(key):
    if not key:
        return False
    with _PAUSE_LOCK:
        ev = _PAUSE_EVENTS.get(key)
        return bool(ev is not None and ev.is_set())


def _wait_if_paused(key, cancel=None, poll=0.15):
    """在耗时循环里调用：任务被暂停时阻塞等待，取消时返回 False 让调用方退出。"""
    while _is_paused_key(key):
        if cancel is not None and getattr(cancel, "is_set", lambda: False)():
            return False
        time.sleep(poll)
    if cancel is not None and getattr(cancel, "is_set", lambda: False)():
        return False
    return True


def _suspend_job_procs(key, suspend=True):
    """真正挂起/恢复任务关联的 yt-dlp / ffmpeg 子进程树。

    修复点（对照 psutil 文档与 aria2/qBittorrent 的进程冻结语义）：
    - 每个进程独立 try/except，某个短命子进程恰好退出时不能连带跳过父进程/其它子进程；
    - 挂起后短暂复查一次，捕获 enumerate 与 suspend 之间刚拉起的 ffmpeg 等孙进程；
    - 记录本次实际挂起的 psutil.Process(pid) 集合，恢复时逐个 resume，绝不让重复 suspend
      叠加 Windows 挂起计数导致“点继续仍不动”，也不漏恢复任何子进程。
    """
    if not key:
        return 0
    try:
        import psutil
    except Exception:
        return 0
    with _PROCS_LOCK:
        roots = list(_ACTIVE_PROCS.get(key) or ())
    if suspend:
        seen = {}
        def _scan_and_suspend():
            added = 0
            for proc in roots:
                try:
                    parent = psutil.Process(proc.pid)
                except Exception:
                    continue
                cand = []
                try:
                    cand.extend(parent.children(recursive=True))
                except Exception:
                    pass
                cand.append(parent)
                for cp in cand:
                    pid = int(getattr(cp, "pid", 0) or 0)
                    if pid <= 0 or pid in seen:
                        continue
                    try:
                        with _SUSPEND_LOCK:
                            bucket = _SUSPENDED_PROCS.setdefault(key, {})
                            if pid in bucket:
                                seen[pid] = bucket[pid]
                                continue
                            cp.suspend()
                            bucket[pid] = cp
                            seen[pid] = cp
                        added += 1
                    except Exception:
                        continue
            return added
        n = _scan_and_suspend()
        if n:
            # 挂起父进程前后可能恰好刚派生 ffmpeg/辅助进程，再扫一轮补齐
            try:
                time.sleep(0.08)
            except Exception:
                pass
            n += _scan_and_suspend()
        return n
    with _SUSPEND_LOCK:
        bucket = _SUSPENDED_PROCS.pop(key, None) or {}
    targets = dict(bucket)
    # 兜底：若挂起集合因异常丢失，仍枚举当前进程树逐个 resume（对未挂起进程 resume 是安全空操作）
    for proc in roots:
        try:
            parent = psutil.Process(proc.pid)
            for cp in list(parent.children(recursive=True)) + [parent]:
                targets.setdefault(int(cp.pid), cp)
        except Exception:
            continue
    n = 0
    for cp in targets.values():
        try:
            cp.resume()
            n += 1
        except Exception:
            continue
    return n


def _set_pause_key(key, paused):
    if not key:
        return None
    with _PAUSE_LOCK:
        ev = _PAUSE_EVENTS.get(key)
        if paused:
            if ev is None:
                ev = threading.Event()
                _PAUSE_EVENTS[key] = ev
            ev.set()
        else:
            if ev is not None:
                ev.clear()
                _PAUSE_EVENTS.pop(key, None)
    return ev


def _runtime_setting(key, default=None):
    """读取 capture/runtime_settings.json（设置页保存后热生效）中的值。"""
    path = os.path.join(ROOT, "runtime_settings.json")
    try:
        mtime = os.path.getmtime(path)
    except Exception:
        return default
    now = time.time()
    c = _RUNTIME_CFG_CACHE
    if c.get("path") != path or c.get("ts") != mtime:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            _RUNTIME_CFG_CACHE.update({"ts": mtime, "path": path, "data": data if isinstance(data, dict) else {}})
        except Exception:
            _RUNTIME_CFG_CACHE.update({"ts": now, "path": path, "data": {}})
    return (_RUNTIME_CFG_CACHE.get("data") or {}).get(key, default)


def _current_rate_kb():
    raw = _runtime_setting("global_rate_limit_kb", None)
    if raw is None:
        raw = os.environ.get("DY_GLOBAL_RATE_KB", "0")
    try:
        kb = float(raw or 0)
    except Exception:
        kb = 0.0
    if kb <= 0 and _SAFE_MODE and _flag("safe_limit_rate"):
        kb = 1024.0
    return max(0.0, kb)


def _sync_rate_limiter():
    if _dl_limits is not None:
        try:
            return _dl_limits.configure(_current_rate_kb())
        except Exception:
            pass
    return 0.0


def _rate_limit_kb_now():
    kb = _current_rate_kb()
    if _dl_limits is not None:
        try:
            cur = _dl_limits.get_limiter().rate_kb
            if abs(cur - kb) > 0.5:
                _dl_limits.configure(kb)
                cur = kb
            return cur
        except Exception:
            return kb
    return kb


def _auth_profile_for(url, explicit=""):
    if _auth_profiles is None:
        return None
    try:
        profiles = _auth_profiles.load_profiles()
    except Exception:
        return None
    pid = str(explicit or "").strip()
    if not pid:
        rt = _runtime_setting("active_account_profile", None)
        if rt is not None:
            pid = str(rt or "").strip()
    if not pid:
        pid = os.environ.get("DY_ACTIVE_ACCOUNT_PROFILE", "").strip()
    return _auth_profiles.find_profile(url, pid, profiles=profiles)


def _auth_headers_for(url, explicit="", base_headers=None):
    """返回合并账号 Cookie/请求头后的 headers 副本。"""
    hdrs = dict(base_headers or {})
    prof = _auth_profile_for(url, explicit)
    if not prof or _auth_profiles is None:
        return hdrs
    auth_h = _auth_profiles.headers_for(prof, url)
    # 已有请求头优先（浏览器抓到的真实 Cookie 通常最新）；账号配置只补充缺失字段
    for k, v in auth_h.items():
        lk = k.lower()
        if lk == "cookie":
            existing_cookie = next((val for hk, val in hdrs.items() if hk.lower() == "cookie"), "")
            if existing_cookie:
                # 幂等合并：保留已有 Cookie（通常更新），只补充账号配置里缺失的键
                names = {p.split("=", 1)[0].strip() for p in str(existing_cookie).split(";") if "=" in p}
                extra = [p.strip() for p in str(v).split(";")
                         if "=" in p and p.split("=", 1)[0].strip() not in names]
                if extra:
                    for hk in list(hdrs.keys()):
                        if hk.lower() == "cookie":
                            hdrs.pop(hk, None)
                    hdrs["Cookie"] = str(existing_cookie).rstrip("; ") + "; " + "; ".join(extra)
            else:
                hdrs["Cookie"] = v
        elif not any(hk.lower() == lk for hk in hdrs.keys()):
            hdrs[k] = v
    return hdrs


def _auth_ytdlp_args(url, explicit=""):
    """返回 (args, temp_cookie_path)。"""
    if _auth_profiles is None:
        return [], ""
    prof = _auth_profile_for(url, explicit)
    if not prof:
        return [], ""
    try:
        return _auth_profiles.ytdlp_auth_args(prof, url=url)
    except Exception:
        return [], ""


def _cleanup_auth_temp(path):
    if not path:
        return
    try:
        if _auth_profiles is not None:
            _auth_profiles.cleanup_cookie_file(path)
        elif os.path.isfile(path):
            os.remove(path)
    except Exception:
        pass


def _post_opts_now():
    if _postprocess is None:
        return {}
    rt = _runtime_setting("postprocess", None)
    if isinstance(rt, dict):
        raw = dict(rt)
    else:
        raw = {}
    # 兼容直接写入的 runtime postprocess dict（含 post_* 配置键或旧选项名）以及旧 DY_PP_* 环境变量
    defaults = getattr(_postprocess, "DEFAULT_POST_OPTIONS", {}) or {}
    if hasattr(_postprocess, "options_from_config"):
        raw_out = _postprocess.options_from_config(raw)
    else:
        raw_out = {}
    for k in raw:
        if k in defaults:
            raw_out[k] = raw[k]
    env_map = getattr(_postprocess, "ENV_KEYS", {}) or {
        "container": "DY_PP_CONTAINER", "audio_only": "DY_PP_AUDIO_ONLY",
        "video_codec": "DY_PP_VIDEO_CODEC", "audio_codec": "DY_PP_AUDIO_CODEC",
        "audio_bitrate": "DY_PP_AUDIO_BITRATE", "burn_subtitles": "DY_PP_BURN_SUBS",
        "embed_subtitles": "DY_PP_EMBED_SUBS", "embed_cover": "DY_PP_EMBED_COVER",
        "embed_metadata": "DY_PP_EMBED_METADATA", "bili_danmaku": "DY_PP_BILI_DANMAKU",
        "remove_source": "DY_PP_REMOVE_SOURCE",
    }
    for k, ek in env_map.items():
        if k not in raw_out and ek in os.environ:
            raw_out[k] = os.environ.get(ek)
    return _postprocess.normalize_options(raw_out)


def _apply_postprocess(path, info=None, cancel=None):
    """对下载产物执行后处理（可选 B 站弹幕），返回最终文件路径列表；失败保留源文件。"""
    if not path or not os.path.isfile(path):
        return [path] if path else []
    try:
        _ap = os.path.normcase(os.path.abspath(path))
        if _ap in _POSTPROCESS_DONE:
            return [path]
    except Exception:
        _ap = ""
    if _ap:
        try:
            _POSTPROCESS_DONE.add(_ap)
            if len(_POSTPROCESS_DONE) > 5000:
                _POSTPROCESS_DONE.clear()
        except Exception:
            pass
    files = [path]
    opts = _post_opts_now()
    if opts.get("bili_danmaku") and _postprocess is not None:
        try:
            base, _ = os.path.splitext(path)
            bvid = cid = ""
            if isinstance(info, dict):
                bvid = str(info.get("id") or "") if str(info.get("id") or "").startswith("BV") else ""
                cid = str(info.get("cid") or "")
            url = str((info or {}).get("webpage_url") or "") if isinstance(info, dict) else ""
            extra = _postprocess.save_bilibili_danmaku(base, url=url, bvid=bvid, cid=cid,
                                                       log=lambda s: _event("worker-log", msg=s))
            files.extend(extra)
        except Exception:
            pass
    if _postprocess is not None and opts:
        try:
            res = _postprocess.postprocess_file(
                path, opts=opts, info=info if isinstance(info, (dict, str)) else None,
                ffmpeg=_ffmpeg_path(), cancel=cancel,
                log=lambda s: _event("worker-log", msg=s))
            if res.get("ok") and res.get("changed") and res.get("output"):
                try:
                    # 同时标记后处理产物，避免外层任务收尾时对同一文件再执行一遍后处理（产生 _post_post）
                    _out_ap = os.path.normcase(os.path.abspath(res["output"]))
                    _POSTPROCESS_DONE.add(_out_ap)
                except Exception:
                    pass
                _extra_files = []
                for _f in (res.get("files") or []):
                    try:
                        if os.path.isfile(_f) and os.path.normcase(os.path.abspath(_f)) not in (
                                os.path.normcase(os.path.abspath(path)),
                                os.path.normcase(os.path.abspath(res["output"]))):
                            if _f not in _extra_files:
                                _extra_files.append(_f)
                    except Exception:
                        pass
                return [res["output"]] + _extra_files + [f for f in files if f != path]
            if res.get("ok") and not res.get("changed"):
                _extra_files = []
                for _f in (res.get("files") or []):
                    try:
                        if os.path.isfile(_f) and os.path.normcase(os.path.abspath(_f)) != os.path.normcase(os.path.abspath(path)):
                            if _f not in _extra_files:
                                _extra_files.append(_f)
                    except Exception:
                        pass
                if _extra_files:
                    return [path] + _extra_files + [f for f in files if f != path]
            if not res.get("ok"):
                # 后处理失败/被取消：撤销“已处理”标记，后续重试或再次捕获同一路径时仍可重新后处理
                if _ap:
                    try:
                        _POSTPROCESS_DONE.discard(_ap)
                    except Exception:
                        pass
                if res.get("error"):
                    _event("worker-log", msg="后处理跳过（保留原文件）: " + str(res.get("error"))[:160])
        except Exception as e:
            if _ap:
                try:
                    _POSTPROCESS_DONE.discard(_ap)
                except Exception:
                    pass
            _event("worker-log", msg="后处理异常（保留原文件）: " + repr(e)[:160])
    return files


def _ssl_context():
    """标准 TLS 校验上下文：系统证书库 + certifi 公共根证书补充（避免 Windows 缺根证书报错）。"""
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

ROOT = os.environ.get("DY_CAPTURE_ROOT") or os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "DouyinVideoHelper", "capture")
OUT = os.environ.get("DY_OUT_DIR") or os.path.join(os.path.expanduser("~"), "Desktop", "缓存视频导出", "自动保存")
JOBS = os.path.join(ROOT, "browser_jobs.jsonl")
RETRY_JOBS = os.path.join(ROOT, "browser_retry_jobs.json")
_RETRY_LOCK = threading.RLock()


def _load_retry_jobs_locked():
    try:
        with open(RETRY_JOBS, "r", encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            return {}
        out = {}
        for k, e in d.items():
            if isinstance(e, dict) and isinstance(e.get("job"), dict) and str(e.get("task_id") or "").strip():
                out[str(k)] = e
        return out
    except Exception:
        return {}


def _write_retry_jobs_locked(d):
    tmp = RETRY_JOBS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
    os.replace(tmp, RETRY_JOBS)


def _persist_retry_job(job):
    key = str((job or {}).get("key") or "").strip()
    if not key:
        return False
    job = dict(job)
    tid = str(job.get("task_id") or "").strip()
    rid = str(job.get("run_id") or "").strip()
    if not tid or not rid:
        return False
    with _RETRY_LOCK:
        d = _load_retry_jobs_locked()
        if key not in d:
            d[key] = {"job": job, "task_id": tid, "run_id": rid, "created": time.time(),
                      "owner_pid": os.getpid()}
            _write_retry_jobs_locked(d)
    return True


def _remove_retry_job(key):
    key = str(key or "").strip()
    if not key:
        return
    with _RETRY_LOCK:
        d = _load_retry_jobs_locked()
        if key in d:
            d.pop(key, None)
            try:
                _write_retry_jobs_locked(d)
            except Exception:
                pass


def _cleanup_retry_jobs_task(task_id, run_id=""):
    tid = str(task_id or "").strip()
    rid = str(run_id or "").strip()
    if not tid:
        return
    with _RETRY_LOCK:
        d = _load_retry_jobs_locked()
        changed = False
        for k in list(d):
            e = d.get(k) or {}
            if str(e.get("task_id") or "") == tid and (not rid or str(e.get("run_id") or "") == rid):
                d.pop(k, None)
                changed = True
        if changed:
            try:
                _write_retry_jobs_locked(d)
            except Exception:
                pass


def _recover_retry_jobs():
    """启动恢复：把已落盘但尚未派发/中途崩溃的重试任务重新放入主队列。
    重试命令采用“先写重试日志，再改任务库为 queued，再入队”的顺序，任何一步崩溃都能在这里续上。
    """
    recovered = []
    if not os.path.isfile(RETRY_JOBS):
        return recovered
    with _RETRY_LOCK:
        d = _load_retry_jobs_locked()
        keep = {}
        for key, e in d.items():
            job = dict(e.get("job") or {})
            tid = str(e.get("task_id") or job.get("task_id") or "").strip()
            rid = str(e.get("run_id") or job.get("run_id") or "").strip()
            if not key or not tid or not rid:
                continue
            job["key"] = key
            job["task_id"] = tid
            job["run_id"] = rid
            t = {}
            if _task_store is not None:
                try:
                    t = _task_store.get_task(tid) or {}
                except Exception:
                    t = {}
            st = str(t.get("status") or "")
            trid = str(t.get("run_id") or "")
            if not t:
                # 用户已删除任务：重试作废
                continue
            if st in ("saved", "failed", "skipped", "cancelled") and trid != rid:
                # 崩溃窗口：重试日志已落盘但任务库还没切到新 run。
                # 仅当任务在重试请求之后没有被用户再次操作时，才补做 restart；否则视为已过期。
                try:
                    tts = float(t.get("finished") or t.get("updated") or t.get("ts") or 0)
                except Exception:
                    tts = 0.0
                try:
                    cts = float(e.get("created") or 0)
                except Exception:
                    cts = 0.0
                # 旧终态的完成时间必须早于本次重试请求（留极小容差）；若在重试日志写入之后
                # 被另一个新 run 保存/失败（哪怕只快 0.2 秒），都视为已被取代，绝不重启已保存任务。
                if tts > cts + 0.05:
                    continue
                ok = False
                if _task_store is not None:
                    ok = _update_task_existing(
                        tid, status="queued", progress=0, err="", why="", file="", bytes=0,
                        updated=time.time(), detail="已重新加入队列", run_id=rid, restart=True)
                if not ok:
                    # 保留日志，下一轮启动继续尝试；避免永久丢任务
                    keep[key] = e
                    continue
                keep[key] = e
                recovered.append((job, key, tid))
                continue
            if trid and trid != rid:
                # 已经被更新的 run 取代：丢弃陈旧重试
                continue
            if st in ("queued", "downloading", "recording", "paused"):
                keep[key] = e
                with _CTL_LOCK:
                    already = key in _JOB_SPECS
                if not already:
                    # 同一进程内重复调用恢复不得重复入队；重启后 _JOB_SPECS 为空会重新入队
                    recovered.append((job, key, tid))
            # saved/failed/skipped/cancelled 且 run_id 一致：已完成，清理
        try:
            if keep != d:
                _write_retry_jobs_locked(keep)
        except Exception:
            pass
    for job, key, tid in recovered:
        with _CTL_LOCK:
            _JOB_SPECS[key] = dict(job)
            _TASK_ID_BY_JOBKEY[key] = tid
            _RUN_ID_BY_JOBKEY[key] = str(job.get("run_id") or "")
        _MAIN_QUEUE.put((job, key, tid, False))
    return recovered
COOKIES = os.path.join(ROOT, "browser_cookies.json")
COOKIE_JAR = os.path.join(ROOT, "browser_cookie_jar.txt")
STATE = os.path.join(ROOT, "browser_worker_state.json")
YT_META = os.path.join(ROOT, "yt_saved_quality.json")
DIRECT_META = os.path.join(ROOT, "direct_saved.json")
PIDFILE = os.path.join(ROOT, "browser_worker.pid")
HB = os.path.join(ROOT, "browser_worker.hb")
AUTOLOG = os.path.join(ROOT, "auto_log.jsonl")
LIVE_HINTS = os.path.join(ROOT, "live_hints.json")
_LIVE_HINT_CACHE = {"ts": 0.0, "mtime": 0.0, "data": {}}
UPSTREAM = os.environ.get("DY_UPSTREAM_PROXY", "").strip()
PROXY_MODE = os.environ.get("DY_PROXY_MODE", "smart").strip().lower()
if PROXY_MODE not in ("smart", "upstream", "direct"):
    PROXY_MODE = "smart"
DOUYIN_CAPTURE = os.environ.get("DY_DOUYIN_CAPTURE", "1").strip() != "0"
# 安全模式：保守少请求（等待更久、退避更慢、重试更少、B站始终直连）
# 普通模式：方便抓取（等待更短、重试更多更积极、B站失败后允许走通用代理兜底）
_CAPTURE_MODE = str(os.environ.get("DY_CAPTURE_MODE", "normal") or "normal").strip().lower()
if _CAPTURE_MODE not in ("normal", "safe"):
    _CAPTURE_MODE = "normal"
_SAFE_MODE = _CAPTURE_MODE == "safe"
_DOUYIN_WAIT_SEC = 30.0 if _SAFE_MODE else 15.0
_DOUYIN_WAIT_MAX_SEC = 1800.0   # 桌面端确在下载时最长等待 30 分钟（含 >1GB 确认弹窗），避免重复下载
_BILI_OPEN_DEDUP_SEC = 20.0 if _SAFE_MODE else 6.0

# 普通模式 HLS/DASH 分片并发数 / 安全模式限速与任务间隔（与 app_core.py 中常量保持一致）
NORMAL_FRAGMENT_CONCURRENCY = "6"
SAFE_YTDLP_LIMIT_RATE = "1M"
SAFE_DOWNLOAD_RATE_BPS = 1 * 1024 * 1024   # 安全模式直链下载限速：1MB/s
SAFE_TASK_DELAY_SEC = 1.5                  # 安全模式任务间延迟（秒）
_PARALLEL_MIN_BYTES = 8 * 1024 * 1024      # 多连接 Range 分片的最小文件大小
_PARALLEL_CHUNK_BYTES = 1 * 1024 * 1024    # 单个 Range 分片目标大小（兼容旧调用；默认取 dl_min_part_mb）

# v4.9.0 推荐下载参数（与 app_core.DEFAULT_DOWNLOAD_PARAMS 保持一致；可通过环境变量覆盖）
_DEFAULT_DL_PARAMS = {
    "dl_fragment_concurrency": 6,
    "dl_retry_count": 7,
    "dl_socket_timeout": 30,
    "dl_retry_backoff_ms": 500,
    "dl_parallel_connections": 3,
    "dl_min_part_mb": 1,
}
_DL_PARAM_LIMITS = {
    "dl_fragment_concurrency": (1, 16),
    "dl_retry_count": (1, 12),
    "dl_socket_timeout": (5, 120),
    "dl_retry_backoff_ms": (200, 5000),
    "dl_parallel_connections": (2, 8),
    "dl_min_part_mb": (1, 32),
}


def _dl_params():
    """读取推荐下载参数（环境变量 DY_DL_*）；高级功能总开关关闭时一律回退推荐默认。"""
    out = dict(_DEFAULT_DL_PARAMS)
    env_map = {
        "dl_fragment_concurrency": "DY_DL_FRAGMENT_CONCURRENCY",
        "dl_retry_count": "DY_DL_RETRY_COUNT",
        "dl_socket_timeout": "DY_DL_SOCKET_TIMEOUT",
        "dl_retry_backoff_ms": "DY_DL_RETRY_BACKOFF_MS",
        "dl_parallel_connections": "DY_DL_PARALLEL_CONNECTIONS",
        "dl_min_part_mb": "DY_DL_MIN_PART_MB",
    }
    for k, ek in env_map.items():
        raw = os.environ.get(ek)
        if raw is None or str(raw).strip() == "":
            continue
        try:
            n = int(float(str(raw).strip()))
        except Exception:
            continue
        lo, hi = _DL_PARAM_LIMITS[k]
        out[k] = max(lo, min(hi, n))
    try:
        if not _flag("advanced_features"):
            return dict(_DEFAULT_DL_PARAMS)
    except Exception:
        pass
    return out


def _frag_concurrency_arg():
    """yt-dlp --concurrent-fragments：安全模式/开关关闭固定 1 路，否则取推荐分片并发。"""
    if _SAFE_MODE or not _flag("concurrent_fragments"):
        return "1"
    return str(int(_dl_params()["dl_fragment_concurrency"]))

# ----------------------------------------------------------------------
# 功能开关（默认全部开启；app_core.save_config 写入 ROOT/feature_flags.json 热加载）
#   - _flag(name) 优先用“当前任务开始时”拍的快照：任务进行中改开关不影响本任务，
#     只对之后新建的任务生效（反复开关不会打断或改变正在跑的任务）。
# ----------------------------------------------------------------------
FEATURE_FLAGS_FILE = os.path.join(ROOT, "feature_flags.json")
_FEATURE_FLAGS = {}
_FF_MTIME = {"v": "init"}
_FLAGS_TLS = threading.local()


def _flags_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    sv = str(v or "").strip().lower()
    if sv in ("0", "false", "no", "off", "否", "关闭"):
        return False
    if sv in ("1", "true", "yes", "on", "是", "开启"):
        return True
    return True  # 未知/空值 → 默认开


def _load_feature_flags(force=False):
    """读取功能开关：优先 ROOT/feature_flags.json（按 mtime 热加载），否则环境变量 DY_FEATURE_FLAGS；缺省全开。"""
    global _FEATURE_FLAGS
    try:
        st = os.stat(FEATURE_FLAGS_FILE) if os.path.isfile(FEATURE_FLAGS_FILE) else None
        # 缓存键用 (纳秒 mtime, 文件大小)：同一时间片内连续保存也能感知变化
        mt = (st.st_mtime_ns, st.st_size) if st is not None else None
    except Exception:
        mt = None
    if not force and mt is not None and _FF_MTIME.get("v") == mt:
        return _FEATURE_FLAGS
    data = None
    if mt is not None:
        try:
            with open(FEATURE_FLAGS_FILE, "r", encoding="utf-8") as f:
                j = json.load(f)
            if isinstance(j, dict):
                if isinstance(j.get("feature_flags"), dict):
                    data = j["feature_flags"]
                elif any(k in j for k in ("concurrent_fragments", "safe_limit_rate", "parallel_range", "advanced_features")):
                    data = j
        except Exception:
            data = None
    if not isinstance(data, dict):
        raw = os.environ.get("DY_FEATURE_FLAGS", "")
        if raw:
            try:
                j = json.loads(raw)
                if isinstance(j, dict):
                    ff = j.get("feature_flags") if isinstance(j.get("feature_flags"), dict) else j
                    data = ff if isinstance(ff, dict) else None
            except Exception:
                data = None
    out = {}
    if isinstance(data, dict):
        for k, v in data.items():
            out[str(k)] = _flags_bool(v)
    _FEATURE_FLAGS = out
    _FF_MTIME["v"] = mt
    return out


def _flag(name):
    """查询功能开关：任务快照优先；否则实时读取；未配置视为开启（默认全开）。"""
    snap = getattr(_FLAGS_TLS, "snap", None)
    if isinstance(snap, dict):
        return bool(snap.get(name, True))
    return bool(_load_feature_flags().get(name, True))


def _begin_task_flags():
    """任务开始：对当前线程拍一份功能开关快照（任务中途反复改开关不影响本任务）。"""
    try:
        _FLAGS_TLS.snap = dict(_load_feature_flags(force=True))
    except Exception:
        _FLAGS_TLS.snap = {}


def _end_task_flags():
    try:
        _FLAGS_TLS.snap = None
    except Exception:
        pass


# ======================================================================
# v4.0.0 高级抓取选项（由 app_core._worker_env 通过环境变量下发，测试可直接改模块变量）
# ======================================================================
HISTORY = os.path.join(ROOT, "download_history.jsonl")
QUEUE_PAUSE_FILE = os.path.join(ROOT, "queue_pause.json")
LIVE_WATCH_FILE = os.path.join(ROOT, "live_watch.json")
HISTORY_MAX_ENTRIES = 3000
_HISTORY_LOCK = threading.Lock()
LIVE_MONITOR_COOLDOWN = 300.0


def _env_bool(key, default=False):
    v = os.environ.get(key)
    if v is None or str(v).strip() == "":
        return bool(default)
    return str(v).strip().lower() not in ("0", "false", "no", "off")


try:
    _lm_env = os.environ.get("DY_LIVE_MONITOR_INTERVAL")
    LIVE_MONITOR_INTERVAL = max(5.0, float(_lm_env)) if (_lm_env not in (None, "")) else 60.0
except Exception:
    LIVE_MONITOR_INTERVAL = 60.0
try:
    _seg_env = os.environ.get("DY_LIVE_SEGMENT_SECONDS")
    _seg_val = int(_seg_env) if (_seg_env not in (None, "")) else 0
    LIVE_SEGMENT_SECONDS = 0 if _seg_val <= 0 else max(10, min(720 * 60, _seg_val))
except Exception:
    LIVE_SEGMENT_SECONDS = 0
try:
    _sf_env = json.loads(os.environ.get("DY_SITE_FILTER") or "{}")
    if isinstance(_sf_env, dict):
        SITE_FILTER = {"mode": str(_sf_env.get("mode") or "off").strip().lower(),
                       "items": [str(x) for x in (_sf_env.get("items") or []) if str(x or "").strip()]}
    else:
        SITE_FILTER = {"mode": "off", "items": []}
except Exception:
    SITE_FILTER = {"mode": "off", "items": []}

_NAME_FIELDS = ("title", "id", "site", "uploader", "date")
_YTDLP_NAME_FIELDS = {
    "title": "%(title).80B",
    "id": "%(id)s",
    "site": "%(extractor)s",
    "uploader": "%(uploader).70B",
    "date": "%(uploaddate)s",
}
DEFAULT_YTDLP_OUTTMPL = "%(title).80B_%(id)s.%(ext)s"


def _valid_name_template(tpl):
    """命名模板是否可用（不含路径分隔符/非法字符、占位符都在白名单内）。"""
    if not tpl or re.search(r'[\\/:*?"<>|\x00-\x1f]', tpl):
        return False
    rest = re.sub(r"\{[^{}]*\}", "", tpl)
    if "{" in rest or "}" in rest:
        return False
    for m in re.finditer(r"\{([^{}]*)\}", tpl):
        if m.group(1).strip() not in _NAME_FIELDS:
            return False
    return True


def _ytdlp_outtmpl_env():
    """命名模板 -> yt-dlp -o 模板；未设置/非法/高级功能关闭时回退内置默认。"""
    tpl = "" if not _flag("advanced_features") else re.sub(
        r"\s+", " ", (os.environ.get("DY_FILENAME_TEMPLATE") or "").strip())[:120]
    if not _valid_name_template(tpl):
        return DEFAULT_YTDLP_OUTTMPL
    s = tpl.replace("%", "%%")
    s = re.sub(r"\{([^{}]*)\}", lambda m: _YTDLP_NAME_FIELDS.get(m.group(1).strip(), ""), s).strip(" .")
    return (s + ".%(ext)s") if s else DEFAULT_YTDLP_OUTTMPL


def _render_save_name(fields, ext, default_base, suffix=""):
    """按 DY_FILENAME_TEMPLATE 渲染直链/直播保存文件名；模板为空/非法/高级功能关闭时沿用 default_base（旧默认命名）。"""
    tpl = "" if not _flag("advanced_features") else re.sub(
        r"\s+", " ", (os.environ.get("DY_FILENAME_TEMPLATE") or "").strip())[:120]
    base = ""
    if _valid_name_template(tpl):
        base = re.sub(r"\{([^{}]*)\}", lambda m: str((fields or {}).get(m.group(1).strip(), "") or ""), tpl)
    if not base.strip():
        base = default_base
    base = re.sub(r"[\x00-\x1f\x7f]", " ", base)
    base = re.sub(r'[\\/:*?"<>|]', "", base)
    base = re.sub(r"\.{2,}", ".", base)          # 折叠连续点号（"....x" → ".x"），杜绝 ".." 片段
    base = re.sub(r"\s+", " ", base).strip(" .")
    base = re.sub(r"_{2,}", "_", base).strip("_ .")[:120].strip(" .")
    if not base:
        base = "视频"
    # Windows 保留设备名（CON/PRN/AUX/NUL/COM1-9/LPT1-9，带不带扩展名都不行）：加下划线前缀
    if re.match(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", base, re.I):
        base = "_" + base
    base = base + str(suffix or "")
    ext = str(ext or "")
    if ext and not ext.startswith("."):
        ext = "." + ext
    if ext and base.lower().endswith(ext.lower()):
        return base
    return base + ext


def _lang_list_items(s):
    out = []
    for p in re.split(r"[,;\s]+", str(s or "")):
        p = p.strip()
        if p and re.match(r"^[A-Za-z0-9_\-.*]{1,24}$", p) and p not in out:
            out.append(p)
        if len(out) >= 6:
            break
    return out


def _extra_ytdlp_args(ffmpeg=None):
    """v4.0.0 高级 yt-dlp 参数：音轨语言排序 / 字幕 / 时间段下载 / 直播从头下载；高级功能总开关关闭时不生效。"""
    if not _flag("advanced_features"):
        return []
    out = []
    audio = _lang_list_items(os.environ.get("DY_AUDIO_LANGS") or "")
    if audio:
        out += ["-S", "lang:" + ":".join(audio)]
    subs = _lang_list_items(os.environ.get("DY_SUBTITLE_LANGS") or "")
    if subs:
        out += ["--write-subs", "--sub-langs", ",".join(subs), "--sub-format", "srt/vtt/best"]
        if (os.environ.get("DY_SUBTITLE_MODE") or "").strip().lower() == "embed" and ffmpeg:
            out += ["--embed-subs"]
    if ffmpeg:
        _t = r"(?:\d{1,3}:)?\d{1,2}:\d{2}(?:\.\d{1,3})?"
        _sec_re = re.compile(r"^\*" + _t + r"-(?:" + _t + r"|inf)$")
        for sec in [x.strip() for x in (os.environ.get("DY_DOWNLOAD_SECTIONS") or "").split(",") if x.strip()]:
            if re.match(r"^\d", sec):
                sec = "*" + sec          # 容错：core 一定带 *，手工传 env 时缺 * 也接受
            if _sec_re.match(sec):
                out += ["--download-sections", sec, "--force-keyframes-at-cuts"]
    if _env_bool("DY_LIVE_FROM_START", False):
        out += ["--live-from-start"]
    return out


def _history_url(u):
    s = str(u or "").strip()
    if not s:
        return ""
    try:
        p = urllib.parse.urlsplit(s)
        if p.scheme and p.netloc:
            return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, "", ""))[:300]
    except Exception:
        pass
    return s.split("?", 1)[0][:300]


def _history_append(site, title, fp, kind, url="", status="saved", err=""):
    """下载历史档案：保存/失败都追加一行 JSONL（去查询串；受 capture_history 开关控制；失败不影响主流程）。"""
    try:
        if not _flag("capture_history"):
            return
        rec = {"ts": time.time(), "site": site or "", "title": str(title or os.path.basename(fp or ""))[:120],
               "file": fp or "", "bytes": os.path.getsize(fp) if fp and os.path.isfile(fp) else 0,
               "kind": kind or "", "url": _history_url(url), "status": status}
        if err:
            rec["err"] = str(err)[:240]
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
        with _HISTORY_LOCK:
            os.makedirs(os.path.dirname(HISTORY) or ".", exist_ok=True)
            with open(HISTORY, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            _history_trim_locked()
    except Exception:
        pass


def _history_trim_locked():
    try:
        with open(HISTORY, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        if len(lines) <= int(HISTORY_MAX_ENTRIES) + max(20, int(HISTORY_MAX_ENTRIES * 0.2)):
            return
        tmp = HISTORY + ".%d.%d.trim" % (os.getpid(), int(time.time() * 1000))
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.writelines(lines[-HISTORY_MAX_ENTRIES:])
            os.replace(tmp, HISTORY)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
    except Exception:
        pass


def _queue_is_paused():
    """保存队列是否暂停（app_core.set_queue_paused 写入 queue_pause.json；缺失/损坏视为未暂停）。"""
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


def _site_filter_hit(job):
    """站点黑白名单（worker 侧）：命中的拦截返回原因文本，放行返回空串。高级功能关闭时不生效。"""
    try:
        if not _flag("advanced_features"):
            return ""
        cfg = SITE_FILTER if isinstance(SITE_FILTER, dict) else {}
        mode = str(cfg.get("mode") or "off").strip().lower()
        items = [str(x or "").strip().lower().lstrip("*.").strip(".") for x in (cfg.get("items") or [])]
        items = [x for x in items if x]
        if mode not in ("blacklist", "whitelist") or not items:
            return ""
        site = str(job.get("site") or "").strip().lower()
        urls = [str(job.get("url") or ""), str(job.get("page_url") or "")]
        hit = ""
        for e in items:
            if site and site == e:
                hit = e
                break
            for u in urls:
                try:
                    h = (urllib.parse.urlparse(u).hostname or "").lower().strip(".")
                except Exception:
                    h = ""
                if h and (h == e or h.endswith("." + e)):
                    hit = e
                    break
            if hit:
                break
        if mode == "blacklist" and hit:
            return "站点在黑名单中，已跳过（%s）" % hit
        if mode == "whitelist" and not hit:
            return "站点不在白名单中，已跳过"
        return ""
    except Exception:
        return ""
# 清晰度升级时是否自动替换旧视频（默认开启）；关闭时旧视频改名保留，高清新版另存一份
REPLACE_OLD_ON_UPGRADE = str(os.environ.get("DY_REPLACE_OLD_ON_UPGRADE", "1") or "1").strip().lower() not in (
    "0", "false", "no", "off")
# 直播流录制秒数：-1=不限时（录到直播结束/断流/长时间无新数据）；0=不录制直播；>0=最长秒数（最大 10800）
try:
    _live_env = os.environ.get("DY_LIVE_MAX_SECONDS")
    _live_val = int(_live_env) if (_live_env not in (None, "")) else -1
    LIVE_MAX_SECONDS = -1 if _live_val < 0 else min(10800, _live_val)
except Exception:
    LIVE_MAX_SECONDS = -1
# 不限时录制时，连续多少秒输出文件没有增长就视为直播结束/断流，停止并封装已录内容
LIVE_IDLE_TIMEOUT = 120.0
_LIVE_ACTIVE = set()
_LIVE_CLASSIFY_PENDING = set()
_LIVE_FP_KEYS = {}   # 直播流指纹（同一观看页+同域名+同路径的多码率清单）-> 正在探测/录制的任务 key 集合
_LIVE_CLASSIFY_SEM = threading.BoundedSemaphore(4)
_LIVE_NORMAL_QUEUE = queue.Queue()
_LIVE_LOCK = threading.Lock()
_LIVE_PROCS = set()
_LIVE_PROCS_LOCK = threading.Lock()
_STATE_LOCK = threading.RLock()

_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# 安全模式日志脱敏：URL 只留 协议/主机/路径（查询串可能带签名、auth_key、Cookie 令牌），
# 文本里的 cookie=/token=/auth_key=/signature= 等参数值与 Cookie 串里的关键键值抹掉。
_SECRET_QUERY_RE = re.compile(
    r"(?i)((?:cookie|token|auth_key|signature|sig|key|expires|secret|session|sessdata|password|passwd|ticket)"
    r"\s*=\s*)[^&\s'\"#]+")
_COOKIE_SECRET_KEYS = {
    "sessdata", "bili_jct", "dedeuserid", "dedeuserid__ckmd5", "sid", "sessionid", "csrftoken",
    "ttwid", "mstoken", "odin_tt", "passport_csrf_token", "uid_tt", "sessionid_ss", "access_token",
}
_COOKIE_KV_RE = re.compile(r"\b([A-Za-z0-9_\-]{2,32})=([^;\s]+)")


def _redact_url(u):
    """URL 脱敏：只保留 协议://主机/路径，查询串整体省略。"""
    try:
        s = str(u or "")
        p = urllib.parse.urlsplit(s)
        if p.scheme and p.netloc:
            host = p.hostname or ""
            if ":" in host and not host.startswith("["):
                host = "[%s]" % host
            try:
                port = p.port
            except Exception:
                port = None
            if port:
                host = "%s:%d" % (host, port)
            return "%s://%s%s%s" % (p.scheme, host, p.path, "?***" if p.query else "")
        return s
    except Exception:
        return str(u or "")


def _redact_text(s, limit=400):
    """文本脱敏：抹掉敏感参数值与 Cookie 串里的关键键值。"""
    try:
        t = str(s or "")
        t = _SECRET_QUERY_RE.sub(r"\1***", t)
        t = re.sub(r"(?i)((?:cookie|set-cookie)\s*[:=]\s*)[^\r\n]+", r"\1***", t)
        t = _COOKIE_KV_RE.sub(
            lambda m: (m.group(1) + "=***") if m.group(1).lower() in _COOKIE_SECRET_KEYS else m.group(0), t)
        return t[:limit]
    except Exception:
        return str(s or "")[:limit]


def _redact_obj(obj):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in ("cookie", "cookies", "set-cookie", "headers", "authorization"):
                out[k] = "***"
            elif kl in ("url", "page_url", "referer", "referrer", "src", "webpage_url"):
                out[k] = _redact_url(v)
            elif isinstance(v, (dict, list, tuple)):
                out[k] = _redact_obj(v)
            elif isinstance(v, str):
                out[k] = _redact_text(v)
            else:
                out[k] = v
        return out
    if isinstance(obj, (list, tuple)):
        return [_redact_obj(x) for x in obj]
    if isinstance(obj, str):
        return _redact_text(obj)
    return obj


def _log(obj):
    try:
        if _SAFE_MODE and _flag("safe_log_redaction"):
            obj = _redact_obj(obj)
        with open(AUTOLOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _event(ev, **kw):
    d = {"t": time.strftime("%H:%M:%S"), "ts": time.time(), "event": ev}
    if not kw.get("run_id"):
        _cur_rid = getattr(_CURRENT_JOB, "run_id", "") or ""
        if _cur_rid:
            kw = dict(kw)
            kw["run_id"] = _cur_rid
    d.update(kw)
    _log(d)
    try:
        _task_sync_from_event(ev, d)
    except Exception:
        pass


# ----------------------------------------------------------------------
# v4.8.0：统一任务中心 / 逐任务控制（取消/重试/暂挂/恢复/手动开始）
# ----------------------------------------------------------------------
class _JobCancelled(BaseException):
    """用户取消当前任务（继承 BaseException，避免被下载/解析里的 except Exception 吞掉继续兜底）。"""


class _AnyEvent:
    """把“任务取消”和“子进程超时”合并成一个可被轮询的取消信号。"""
    def __init__(self, *events):
        self._events = [e for e in events if e is not None and hasattr(e, "is_set")]

    def is_set(self):
        return any(e.is_set() for e in self._events)


_CTL_LOCK = threading.RLock()
_PROCS_LOCK = threading.Lock()
_JOB_CANCEL = {}             # jobkey -> threading.Event
_JOB_CANCEL_RID = {}         # jobkey -> 取消事件针对的 run_id（防止旧取消事件误杀同 key 的新 run）
_ACTIVE_PROCS = {}           # jobkey -> set(Popen)
_SUSPENDED_PROCS = {}        # jobkey -> {pid: psutil.Process} 已真正挂起的进程（防重复挂起/漏恢复）
_SUSPEND_LOCK = threading.RLock()
_CURRENT_JOB = threading.local()
_ACTIVE_NORMAL = {"key": "", "task_id": ""}
_MAIN_QUEUE = queue.Queue()  # (job, key, task_id, force_normal) 由控制线程投递，主循环统一派发
_PAUSED_TASKS = set()        # 单任务暂挂（尚未开始/手动等待）
_PAUSED_RUN_BY_KEY = {}      # key -> 被暂停时的 run_id，用于识别同 key 的新 run 接管，避免旧暂停误伤
_APPROVED_KEYS = set()       # 控制命令已点“开始”但 worker 尚未读到任务行时的放行标记
_DEFERRED_JOBS = {}          # key -> job（暂停中，等待恢复）
_HELD_JOBS = {}              # key -> job（manual 模式等待手动开始）
_JOB_SPECS = {}              # key -> 最近一次 job 定义（重试用）
_TASK_ID_BY_JOBKEY = {}      # jobkey -> 任务中心 id（重试时新 jobkey 映射回原任务）
_RUN_ID_BY_JOBKEY = {}       # jobkey -> 本次运行的 run_id（旧运行迟到事件会被任务库拒绝）
_COLLIDED_JOBS = {}          # key -> 同 key 新 run job（等旧直播探测/录制释放后再派发，不能静默丢弃）


def _job_cancel_event(key):
    k = str(key or "")
    if not k:
        return None
    with _CTL_LOCK:
        ev = _JOB_CANCEL.get(k)
        if ev is None:
            ev = threading.Event()
            _JOB_CANCEL[k] = ev
        return ev


def _task_id_for(key):
    k = str(key or "")
    with _CTL_LOCK:
        return _TASK_ID_BY_JOBKEY.get(k, k)


def _new_run_id():
    try:
        return _task_store.new_run_id()
    except Exception:
        return "run-%s-%s" % (time.strftime("%Y%m%d%H%M%S"), os.urandom(6).hex())


def _run_id_for_job(key, task_id="", create=True):
    """返回 jobkey 对应的 run_id；重启后若任务仍在进行中则沿用任务库里的 run_id。"""
    k = str(key or "")
    if not k:
        return ""
    with _CTL_LOCK:
        rid = _RUN_ID_BY_JOBKEY.get(k)
    if rid:
        return str(rid)
    tid = str(task_id or _task_id_for(k) or "")
    if _task_store is not None and tid:
        try:
            cur = _task_store.get_task(tid) or {}
            cst = str(cur.get("status") or "")
            crid = str(cur.get("run_id") or "")
            if crid and cst not in ("saved", "failed", "skipped", "cancelled"):
                with _CTL_LOCK:
                    _RUN_ID_BY_JOBKEY[k] = crid
                return crid
        except Exception:
            pass
    if not create:
        return ""
    rid = _new_run_id()
    with _CTL_LOCK:
        _RUN_ID_BY_JOBKEY[k] = rid
    return rid


def _is_cancel_requested():
    key = getattr(_CURRENT_JOB, "key", "") or ""
    if not key:
        return False
    rid = getattr(_CURRENT_JOB, "run_id", "") or ""
    with _CTL_LOCK:
        ev = _JOB_CANCEL.get(key)
        cr = _JOB_CANCEL_RID.get(key, "")
    # 旧的无 run_id 任务保持原语义；带 run_id 时只认针对本 run 的取消事件，
    # 旧 run 的取消绝不能误杀同 key 后来启动的新 run。
    return bool(ev is not None and ev.is_set() and (not rid or not cr or rid == cr))


def _check_cancel():
    if _is_cancel_requested():
        raise _JobCancelled()


def _register_proc(proc):
    key = getattr(_CURRENT_JOB, "key", "") or ""
    if not key or proc is None:
        return
    with _PROCS_LOCK:
        _ACTIVE_PROCS.setdefault(key, set()).add(proc)
    try:
        if _is_cancel_requested():
            _kill_proc_tree(proc)
        elif _is_paused_key(key):
            # 暂停发生在子进程启动之前（如元数据解析期间点暂挂）：新进程一登记就立即冻结，
            # 否则会出现“状态已暂挂但新拉起的 yt-dlp/ffmpeg 仍全速下载”的假暂停。
            _suspend_job_procs(key, True)
    except Exception:
        pass


def _unregister_proc(proc):
    key = getattr(_CURRENT_JOB, "key", "") or ""
    if not key or proc is None:
        return
    with _PROCS_LOCK:
        s = _ACTIVE_PROCS.get(key)
        if s is not None:
            s.discard(proc)
            if not s:
                _ACTIVE_PROCS.pop(key, None)


def _popen_tracked(args, **kwargs):
    if kwargs.get("env") is None:
        kwargs["env"] = _strip_proxy_env(os.environ)
    proc = subprocess.Popen(args, **kwargs)
    _register_proc(proc)
    return proc


def _kill_job_procs(key):
    with _PROCS_LOCK:
        procs = list(_ACTIVE_PROCS.get(key) or ())
    for p in procs:
        try:
            _kill_proc_tree(p)
        except Exception:
            pass
    return len(procs)


def _task_flags_on():
    try:
        return bool(_flag("task_center"))
    except Exception:
        return True


def _update_task_existing(task_id, **fields):
    """worker 侧统一更新入口：默认禁止复活已 tombstone 的任务行（新 task_id 不受影响）。"""
    if _task_store is None:
        return True
    fields.setdefault("allow_resurrect", False)
    return _task_store.update_task(task_id, **fields)


def _processed_job_run_current(tid, rid):
    """只有当前线程的 run 仍是任务库里的当前 run，才允许写 processed；防止旧 run 完成结果覆盖新 run。"""
    if not rid or _task_store is None or not tid:
        return True
    try:
        t = _task_store.get_task(tid) or {}
    except Exception:
        return True
    trid = str(t.get("run_id") or "").strip()
    return (not trid) or trid == str(rid)


def _task_sync_from_event(ev, d):
    if _task_store is None or not isinstance(d, dict):
        return
    key = str(d.get("key") or getattr(_CURRENT_JOB, "key", "") or "").strip()
    if not key:
        return
    if not _task_flags_on():
        return
    task_id = _task_id_for(key)
    rid = str(d.get("run_id") or "").strip() or _run_id_for_job(key, task_id)
    now = time.time()
    common = {}
    if rid:
        common["run_id"] = rid
    for k in ("site", "title"):
        if d.get(k):
            common[k] = str(d.get(k))
    try:
        cur = _task_store.get_task(task_id) or {}
    except Exception:
        cur = {}
    cur_status = str(cur.get("status") or "")
    if ev == "browser-queued":
        if not cur:
            _update_task_existing(
                task_id, source="auto", kind=str(d.get("kind") or "page"), url="",
                status="queued", progress=0, bytes=0, ts=now, updated=now,
                title=str(d.get("title") or ""), site=str(d.get("site") or ""),
                live=(str(d.get("kind") or "") == "live"), run_id=rid,
                allow_resurrect=False)
        return
    # 除“入队”外，过程/终态事件只允许更新已存在的任务：
    # 用户已移除/清空的记录不能被旧线程迟到的 progress/cancelled 等事件复活成幽灵行。
    if not cur:
        return
    # 终态保护：旧运行迟到的事件不能把已保存/失败/取消的任务改回去。
    # 例外：失败/跳过/取消任务允许再收到“已取消”（兼容用户在失败后点取消）；
    # browser-upgraded 只补文件/详情字段，不携带状态，可更新已保存任务。
    if ev == "browser-upgraded":
        fields = dict(common)
        if d.get("file"):
            fields["file"] = str(d.get("file"))
        fields["detail"] = str(d.get("msg") or "已保存更高清晰度版本")[:500]
        _update_task_existing(task_id, **fields)
        return
    if cur_status in ("saved", "failed", "skipped", "cancelled"):
        if not (ev == "browser-cancelled" and cur_status in ("failed", "skipped", "cancelled")):
            return
    if cur_status == "paused" and ev in ("browser-start", "browser-progress", "browser-live"):
        # 暂停只屏蔽过程事件；若线程恰好已完成（saved/skip/failed），以真实结果为准，
        # 否则任务会永远停在 paused，恢复后却没有可再派发的 job。
        return
    if ev == "browser-start":
        fields = dict(common)
        fields.update(status="downloading", progress=1, started=now, updated=now, err="", why="")
        if d.get("url"):
            fields["url"] = str(d.get("url"))
        _update_task_existing(task_id, **fields)
    elif ev == "browser-progress":
        fields = dict(common)
        is_live = bool(d.get("kind") == "live" or cur_status == "recording" or cur.get("live"))
        fields["status"] = "recording" if is_live else "downloading"
        pct = d.get("percent")
        if pct is None:
            m = re.search(r"(\d+(?:\.\d+)?)\s*%", str(d.get("msg") or ""))
            if m:
                pct = m.group(1)
        if pct is None:
            m2 = re.search(r"(\d+)\s*/\s*(\d+)\s*分片", str(d.get("msg") or ""))
            if m2:
                try:
                    tot = int(m2.group(2))
                    if tot > 0:
                        pct = 100.0 * int(m2.group(1)) / float(tot)
                except Exception:
                    pct = None
        if pct is not None:
            try:
                fields["progress"] = max(0.0, min(99.0, float(pct)))
            except Exception:
                pass
        if d.get("msg"):
            fields["detail"] = str(d.get("msg"))[:500]
        if d.get("bytes") is not None:
            try:
                fields["bytes"] = int(d.get("bytes") or 0)
            except Exception:
                pass
        if d.get("file"):
            fields["file"] = str(d.get("file"))
        _update_task_existing(task_id, **fields)
    elif ev == "browser-live":
        detail = "直播录制中（不限时）" if d.get("unlimited") else ("直播录制中（最长 %s 分钟）" % d.get("minutes"))
        fields = dict(common)
        fields.update(status="recording", live=True, started=now, updated=now, progress=0,
                      detail=detail, err="", why="")
        _update_task_existing(task_id, **fields)
    elif ev == "browser-saved":
        fields = dict(common)
        fields.update(status="saved", progress=100, finished=now, updated=now, err="", why="")
        if d.get("file"):
            fields["file"] = str(d.get("file"))
        if d.get("bytes") is not None:
            fields["bytes"] = int(d.get("bytes") or 0)
        if d.get("size_text"):
            fields["detail"] = str(d.get("size_text"))[:120]
        if d.get("live"):
            fields["live"] = True
        _update_task_existing(task_id, **fields)
    elif ev == "browser-skip":
        fields = dict(common)
        fields.update(status="skipped", finished=now, updated=now,
                      err="", why=str(d.get("why") or "已跳过")[:500])
        if d.get("file"):
            fields["file"] = str(d.get("file"))
        _update_task_existing(task_id, **fields)
    elif ev == "browser-failed":
        fields = dict(common)
        fields.update(status="failed", finished=now, updated=now,
                      err=str(d.get("err") or "下载失败")[:500])
        _update_task_existing(task_id, **fields)
    elif ev == "browser-cancelled":
        fields = dict(common)
        fields.update(status="cancelled", finished=now, updated=now,
                      err=str(d.get("why") or "已取消下载")[:500], why=str(d.get("why") or "已取消下载")[:500])
        _update_task_existing(task_id, **fields)
    if ev in ("browser-saved", "browser-skip", "browser-failed", "browser-cancelled"):
        _cleanup_retry_jobs_task(task_id, rid)

def _mark_processed_safe(state, processed, key, result):
    try:
        with _STATE_LOCK:
            processed[key] = result
            _save_state(state)
    except Exception:
        pass


def _control_thread_main(state, processed):
    """独立控制线程：消费 GUI 命令；下载主循环/直播线程阻塞时也能立即取消或入队。"""
    while True:
        try:
            if _task_store is None:
                time.sleep(0.5)
                continue
            for cmd in _task_store.read_worker_commands():
                cmd_id = str((cmd or {}).get("id") or "").strip()
                try:
                    _handle_control_command(cmd, state, processed)
                except Exception as e:
                    _event("worker-error", err="control cmd: " + repr(e)[:160])
                    try:
                        if cmd_id and hasattr(_task_store, "release_worker_command"):
                            _task_store.release_worker_command(cmd_id, error=repr(e)[:200])
                    except Exception:
                        pass
                else:
                    try:
                        if cmd_id and hasattr(_task_store, "ack_worker_command"):
                            _task_store.ack_worker_command(cmd_id)
                    except Exception:
                        pass
        except Exception as e:
            _event("worker-error", err="control loop: " + repr(e)[:160])
        time.sleep(0.25)


def _keys_for_task(task_id):
    """返回与任务 ID 关联的全部 job key（含尚未建立映射的延迟/暂挂/定义表条目）。"""
    keys = {task_id}
    tid = str(task_id or "").strip()
    with _CTL_LOCK:
        for jk, mapped in _TASK_ID_BY_JOBKEY.items():
            if mapped == tid:
                keys.add(jk)
        try:
            _ak = str(_ACTIVE_NORMAL.get("key") or "")
            _at = str(_ACTIVE_NORMAL.get("task_id") or "")
            if _ak and (_at == tid or _TASK_ID_BY_JOBKEY.get(_ak) == tid):
                keys.add(_ak)
        except Exception:
            pass
        for pool in (_JOB_SPECS, _HELD_JOBS, _DEFERRED_JOBS):
            for jk, job in list(pool.items()):
                try:
                    if str((job or {}).get("task_id") or "").strip() == tid:
                        keys.add(jk)
                except Exception:
                    continue
    return keys


def _scan_job_spec_on_disk(task_id):
    """按 task_id 从持久化任务定义里找回完整 job（保留 headers / cached_m3u8 等）。

    优先读尚未完成的 retry job 日志，再回退到 browser_jobs.jsonl 的最后一条匹配行。
    仅用于内存 _JOB_SPECS 尚未加载（worker 刚启动/队列暂停/定义被挤掉）时兜底。
    """
    tid = str(task_id or "").strip()
    if not tid:
        return None, None
    try:
        with _RETRY_LOCK:
            rd = _load_retry_jobs_locked()
        for k, ent in reversed(list(rd.items())):
            if str((ent or {}).get("task_id") or "").strip() != tid:
                continue
            jb = (ent or {}).get("job")
            if isinstance(jb, dict):
                jb = dict(jb)
                jb.setdefault("task_id", tid)
                return str(jb.get("key") or k), jb
    except Exception:
        pass
    found_key = None
    found_job = None
    try:
        with open(JOBS, "r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                jtid = str(obj.get("task_id") or "").strip()
                jkey = str(obj.get("key") or "").strip()
                if jtid == tid or (not jtid and jkey == tid):
                    found_key = jkey or tid
                    found_job = obj
    except Exception:
        pass
    if isinstance(found_job, dict):
        return found_key, dict(found_job)
    return None, None


def _command_key_suffix(cmd, task_id, now):
    cmd_id = str((cmd or {}).get("id") or "").strip()
    return (re.sub(r"[^A-Za-z0-9]", "", cmd_id)[-32:]
            or hashlib.sha1(("%s|%s|%d" % (task_id, cmd_id, int(now * 1000))).encode("utf-8")).hexdigest()[:16])


def _job_before_clear_cutoff(job, state):
    """主循环回放保护：清空记录时记下的时间水位之前入队的旧 job 一律不再派发（防幽灵/防重放）。"""
    if not isinstance(job, dict):
        return False
    try:
        cutoff = float((state or {}).get("clear_cutoff") or 0.0)
    except Exception:
        cutoff = 0.0
    if cutoff <= 0:
        return False
    try:
        jts = float(job.get("ts") or 0.0)
    except Exception:
        jts = 0.0
    return jts > 0 and jts <= cutoff


def _clear_all_jobs_command(state, processed, cutoff=None):
    """清空记录：一次性终止并清理 worker 内“清空时刻之前”的所有活动/等待/暂挂/延迟/重试任务。

    关键并发保护（v6.0.10）：清空命令可能因 worker 当时未运行而在下次启动才被处理；
    此时用户可能已经开始了新任务。命令携带发出时间 ts 作为水位 cutoff：
      · 任务库创建时间 ts 晚于 cutoff 的任务（或尚未落库但 job.ts 晚于 cutoff）视为清空后的新任务，
        绝不停止/删除；
      · 之前的任务（含仅在内存/磁盘排队、还未建任务行的残留）全部取消、杀掉、写 processed 并从队列文件移除。
    同时把 cutoff 持久化到 worker state，主循环回放 browser_jobs.jsonl 时跳过更早的旧行。
    """
    try:
        cutoff_f = float(cutoff or 0.0)
    except Exception:
        cutoff_f = 0.0
    if cutoff_f <= 0:
        cutoff_f = time.time()
    cutoff = cutoff_f
    try:
        if state is not None:
            prev = float(state.get("clear_cutoff") or 0.0)
            if cutoff > prev:
                state["clear_cutoff"] = cutoff
    except Exception:
        pass

    def _tid_of_job(jb, key=""):
        if isinstance(jb, dict):
            tid = str(jb.get("task_id") or _TASK_ID_BY_JOBKEY.get(key) or key or "").strip()
        else:
            tid = str(_TASK_ID_BY_JOBKEY.get(key) or key or "").strip()
        return tid

    def _job_is_new(jb, key=""):
        tid = _tid_of_job(jb, key)
        if tid and _task_store is not None:
            try:
                t = _task_store.get_task(tid) or {}
            except Exception:
                t = {}
            if t:
                try:
                    return float(t.get("ts") or 0.0) > cutoff
                except Exception:
                    return False
        if isinstance(jb, dict):
            try:
                return float(jb.get("ts") or 0.0) > cutoff
            except Exception:
                return False
        return False

    def _tid_is_new(tid):
        tid = str(tid or "").strip()
        if not tid or _task_store is None:
            return False
        try:
            t = _task_store.get_task(tid) or {}
        except Exception:
            t = {}
        if t:
            try:
                return float(t.get("ts") or 0.0) > cutoff
            except Exception:
                return False
        return False

    ids = set()

    def _add_job(jb, key=""):
        if _job_is_new(jb, key):
            return
        tid = _tid_of_job(jb, key)
        if tid:
            ids.add(tid)

    with _CTL_LOCK:
        for k, jb in list(_JOB_SPECS.items()):
            _add_job(jb, k)
        for k, jb in list(_HELD_JOBS.items()):
            _add_job(jb, k)
        for k, jb in list(_DEFERRED_JOBS.items()):
            _add_job(jb, k)
        for k, tid in list(_TASK_ID_BY_JOBKEY.items()):
            tid = str(tid or "").strip()
            if not tid or _tid_is_new(tid):
                continue
            # 映射可能先于 job 定义写入；若对应 job 已是新任务则跳过
            jb = _JOB_SPECS.get(k) or _HELD_JOBS.get(k) or _DEFERRED_JOBS.get(k)
            if jb is not None and _job_is_new(jb, k):
                continue
            ids.add(tid)
        for k, pair in list(_COLLIDED_JOBS.items()):
            try:
                jb = pair[0] if isinstance(pair, (tuple, list)) and pair else pair
            except Exception:
                jb = None
            _add_job(jb, k)
        ak = str(_ACTIVE_NORMAL.get("key") or "")
        at = str(_ACTIVE_NORMAL.get("task_id") or "")
        if ak:
            _add_job(_JOB_SPECS.get(ak), ak)
        elif at:
            if not _tid_is_new(at):
                ids.add(at)
    # 丢弃尚未派发的旧控制命令（start/retry/pause/resume），保留清空之后才入队的新任务；
    # 避免清空后被旧命令重新拉起。
    requeue = {id(_MAIN_QUEUE): (_MAIN_QUEUE, []), id(_LIVE_NORMAL_QUEUE): (_LIVE_NORMAL_QUEUE, [])}
    for q in (_MAIN_QUEUE, _LIVE_NORMAL_QUEUE):
        while True:
            try:
                qm = q.get_nowait()
            except queue.Empty:
                break
            except Exception:
                break
            try:
                if q is _MAIN_QUEUE:
                    jb, k, tid = qm[0], qm[1], qm[2]
                    tid = str(tid or (jb or {}).get("task_id") or k or "")
                else:
                    jb, k = qm[0], qm[1]
                    tid = str((jb or {}).get("task_id") or k or "")
                if _job_is_new(jb, k) or _tid_is_new(tid):
                    requeue[id(q)][1].append(qm)
                elif tid:
                    ids.add(tid)
            except Exception:
                pass
    for q in (_MAIN_QUEUE, _LIVE_NORMAL_QUEUE):
        items = requeue[id(q)][1]
        if q is _MAIN_QUEUE:
            for qm in reversed(items):
                try:
                    _main_queue_put_front(qm)
                except Exception:
                    pass
        else:
            for qm in items:
                try:
                    q.put(qm)
                except Exception:
                    pass
    for tid in list(ids):
        if not tid:
            continue
        try:
            cid = "clearall-" + hashlib.sha1((str(tid) + str(time.time())).encode("utf-8")).hexdigest()[:10]
            _handle_control_command({"action": "remove", "task_id": tid, "id": cid}, state, processed)
        except Exception:
            pass
    # 扫尾：任何没能映射到 task_id 的旧残留 key / 进程也必须取消、解挂、杀掉、清空；新任务 key 保留
    with _CTL_LOCK:
        all_keys = set(_JOB_SPECS) | set(_HELD_JOBS) | set(_DEFERRED_JOBS) | set(_COLLIDED_JOBS)
        all_keys |= set(_LIVE_ACTIVE) | set(_LIVE_CLASSIFY_PENDING) | set(_PAUSED_TASKS)
        ak = str(_ACTIVE_NORMAL.get("key") or "")
        if ak:
            all_keys.add(ak)
        old_keys = set()
        for k in all_keys:
            jb = _JOB_SPECS.get(k) or _HELD_JOBS.get(k) or _DEFERRED_JOBS.get(k)
            if jb is None and k in _COLLIDED_JOBS:
                try:
                    pair = _COLLIDED_JOBS.get(k)
                    jb = pair[0] if isinstance(pair, (tuple, list)) and pair else pair
                except Exception:
                    jb = None
            if _job_is_new(jb, k):
                continue
            old_keys.add(k)
    with _PROCS_LOCK:
        proc_keys = set(_ACTIVE_PROCS)
    for k in proc_keys:
        if _job_is_new(_JOB_SPECS.get(k), k):
            continue
        old_keys.add(k)
    now = time.time()
    for k in old_keys:
        try:
            _job_cancel_event(k).set()
        except Exception:
            pass
        try:
            if _is_paused_key(k):
                _set_pause_key(k, False)
                _suspend_job_procs(k, False)
        except Exception:
            pass
        try:
            _kill_job_procs(k)
        except Exception:
            pass
        try:
            with _STATE_LOCK:
                processed[k] = {"status": "cancelled", "err": "记录已清空", "ts": now, "job_ts": 0}
        except Exception:
            pass
    old_ids = set(str(x) for x in ids if x)
    with _CTL_LOCK:
        for k in old_keys:
            _JOB_SPECS.pop(k, None)
            _HELD_JOBS.pop(k, None)
            _DEFERRED_JOBS.pop(k, None)
            _COLLIDED_JOBS.pop(k, None)
            _PAUSED_TASKS.discard(k)
            _PAUSED_RUN_BY_KEY.pop(k, None)
        for mk, mv in list(_TASK_ID_BY_JOBKEY.items()):
            if mk in old_keys or str(mv) in old_ids:
                _TASK_ID_BY_JOBKEY.pop(mk, None)
                _RUN_ID_BY_JOBKEY.pop(mk, None)
        ak = str(_ACTIVE_NORMAL.get("key") or "")
        at = str(_ACTIVE_NORMAL.get("task_id") or "")
        if (ak and (ak in old_keys or at in old_ids)) or ((not ak) and (not at or at in old_ids)):
            _ACTIVE_NORMAL["key"] = ""
            _ACTIVE_NORMAL["task_id"] = ""
        # 清理旧 id 的批准标记（防旧“开始”命令在清空后放行）
        if old_ids:
            _APPROVED_KEYS.difference_update(old_ids)
    with _LIVE_LOCK:
        _LIVE_ACTIVE.difference_update(old_keys)
        _LIVE_CLASSIFY_PENDING.difference_update(old_keys)
    with _PROCS_LOCK:
        for k in old_keys:
            _ACTIVE_PROCS.pop(k, None)
    try:
        with _SUSPEND_LOCK:
            for k in old_keys:
                _SUSPENDED_PROCS.pop(k, None)
    except Exception:
        pass
    try:
        with _LIVE_MONITOR_LOCK:
            _LIVE_MONITOR_ACTIVE.clear()
            _LIVE_MONITOR_ENDED.clear()
    except Exception:
        pass
    try:
        with _RETRY_LOCK:
            rd = _load_retry_jobs_locked()
            kept = {}
            if isinstance(rd, dict):
                for k, ent in rd.items():
                    jb = (ent or {}).get("job") if isinstance(ent, dict) else None
                    if _job_is_new(jb, k):
                        kept[k] = ent
            _write_retry_jobs_locked(kept)
    except Exception:
        pass
    try:
        with _STATE_LOCK:
            _save_state(state)
    except Exception:
        pass


def _handle_control_command(cmd, state, processed):
    if not isinstance(cmd, dict):
        return
    action = str(cmd.get("action") or "").lower()
    task_id = str(cmd.get("task_id") or "").strip()
    if action == "clear_all":
        try:
            _cut = float(cmd.get("ts") or 0.0)
        except Exception:
            _cut = 0.0
        _clear_all_jobs_command(state, processed, cutoff=_cut)
        return
    if not task_id:
        return
    now = time.time()
    keys = _keys_for_task(task_id)
    active_key = ""
    with _CTL_LOCK:
        active_key = _ACTIVE_NORMAL.get("key") or ""
    cur_task = {}
    if _task_store is not None:
        try:
            cur_task = _task_store.get_task(task_id) or {}
        except Exception:
            cur_task = {}
    cur_status = str(cur_task.get("status") or "")
    cur_rid = str(cur_task.get("run_id") or "")
    if action == "cancel":
        active_keys = set()
        with _CTL_LOCK:
            cur_key = getattr(_CURRENT_JOB, "key", "") or ""
            if active_key and (active_key in keys or _TASK_ID_BY_JOBKEY.get(active_key) == task_id):
                active_keys.add(active_key)
            if cur_key and (cur_key in keys or _TASK_ID_BY_JOBKEY.get(cur_key) == task_id):
                active_keys.add(cur_key)
            for jk in keys:
                ev = _JOB_CANCEL.get(jk)
                if ev is None:
                    ev = threading.Event()
                    _JOB_CANCEL[jk] = ev
                cancel_rid = cur_rid
                if cur_status == "cancelled" and cur_rid:
                    # 排队态取消若已被旧路径先置为 cancelled，仍要瞄准备忘录里的旧 run。
                    cancel_rid = str(_RUN_ID_BY_JOBKEY.get(jk) or "")
                    if not cancel_rid:
                        cancel_rid = str((_JOB_SPECS.get(jk) or {}).get("run_id") or "")
                if cancel_rid:
                    _JOB_CANCEL_RID[jk] = cancel_rid
                else:
                    _JOB_CANCEL_RID.pop(jk, None)
                ev.set()
            with _LIVE_LOCK:
                for jk in keys:
                    if jk in _LIVE_ACTIVE or jk in _LIVE_CLASSIFY_PENDING:
                        active_keys.add(jk)
            with _PROCS_LOCK:
                for jk in keys:
                    if jk in _ACTIVE_PROCS:
                        active_keys.add(jk)
        for jk in list(keys):
            if _is_paused_key(jk):
                _set_pause_key(jk, False)
                _suspend_job_procs(jk, False)
            _kill_job_procs(jk)
        pending = False
        with _CTL_LOCK:
            for jk in list(keys):
                _APPROVED_KEYS.discard(jk)
                job = _HELD_JOBS.pop(jk, None)
                if job is None:
                    job = _DEFERRED_JOBS.pop(jk, None)
                _PAUSED_TASKS.discard(jk)
                _PAUSED_RUN_BY_KEY.pop(jk, None)
                if job is not None and jk not in active_keys:
                    pending = True
                    with _STATE_LOCK:
                        processed[jk] = {"status": "cancelled", "err": "已取消下载",
                                         "ts": now, "job_ts": job.get("ts") or 0}
            # 有 job 定义且没在运行的队列任务，直接标记已处理，避免主循环重复读取
            for jk in list(keys):
                if jk in active_keys or jk in _HELD_JOBS or jk in _DEFERRED_JOBS:
                    continue
                spec = _JOB_SPECS.get(jk)
                if spec is not None:
                    with _STATE_LOCK:
                        processed.setdefault(jk, {"status": "cancelled", "err": "已取消下载",
                                                  "ts": now, "job_ts": spec.get("ts") or 0})
        if pending or not active_keys:
            try:
                with _STATE_LOCK:
                    _save_state(state)
            except Exception:
                pass
        if active_keys:
            # 运行中的任务：取消事件/子进程终止已经发出，但线程可能还在收尾。
            # 不提前写 cancelled，等 _handle_normal_job / 直播线程真正捕获取消并发出
            # browser-cancelled 事件后，由真实执行出口落终态；否则界面会假报已取消、
            # 旧线程却继续写文件形成幽灵任务。这里只写可展示的“正在取消”提示。
            if _task_store is not None and cur_status not in ("cancelled", "saved", "failed", "skipped"):
                _ok_c = _update_task_existing(
                    task_id, detail="正在取消…", updated=now, run_id=cur_rid)
                if not _ok_c:
                    try:
                        _latest = _task_store.get_task(task_id) or {}
                    except Exception:
                        _latest = {}
                    if str(_latest.get("status") or "") not in ("saved", "failed", "skipped", "cancelled"):
                        raise RuntimeError("cancel active task marker rejected: %s" % (
                            _task_store.get_last_reject() or ""))
            return
        # 排队/等待/已暂挂且无活动线程：可以立即落 cancelled 并换新 run_id，防止迟到派发。
        if _task_store is not None and cur_status not in ("cancelled", "saved", "failed", "skipped"):
            _ok_cancel = _update_task_existing(
                task_id, status="cancelled", err="已取消下载",
                why="已取消下载", finished=now, updated=now, bump_run=True)
            if not _ok_cancel:
                try:
                    _latest = _task_store.get_task(task_id) or {}
                except Exception:
                    _latest = {}
                _lst = str(_latest.get("status") or "")
                if _lst not in ("saved", "cancelled", "failed", "skipped"):
                    raise RuntimeError("cancel task update rejected: %s" % (_task_store.get_last_reject() or ""))
        _cleanup_retry_jobs_task(task_id)
    elif action == "remove":
        # 移除是彻底清理：界面会先写 tombstone 再删除任务行；worker 侧要把内存定义、
        # 延迟/暂挂队列、重试 job 文件与仍在运行的取消事件全部清干净，避免“移除了还在下”的幽灵任务。
        all_keys = set(_keys_for_task(task_id))
        cur_proc_keys = set()
        with _PROCS_LOCK:
            cur_proc_keys.update(_ACTIVE_PROCS.keys())
        all_keys.update(jk for jk in cur_proc_keys if jk == task_id or _TASK_ID_BY_JOBKEY.get(jk) == task_id)
        with _CTL_LOCK:
            for jk in all_keys:
                ev = _JOB_CANCEL.get(jk)
                if ev is None:
                    ev = threading.Event()
                    _JOB_CANCEL[jk] = ev
                rid = (cur_rid or str(_RUN_ID_BY_JOBKEY.get(jk) or "")
                       or str((_JOB_SPECS.get(jk) or {}).get("run_id") or ""))
                if rid:
                    _JOB_CANCEL_RID[jk] = rid
                ev.set()
            for jk in list(all_keys):
                _APPROVED_KEYS.discard(jk)
                _PAUSED_TASKS.discard(jk)
                _PAUSED_RUN_BY_KEY.pop(jk, None)
                _HELD_JOBS.pop(jk, None)
                _DEFERRED_JOBS.pop(jk, None)
                spec = _JOB_SPECS.pop(jk, None)
                if spec is not None:
                    with _STATE_LOCK:
                        processed[jk] = {"status": "cancelled", "err": "记录已移除",
                                         "ts": now, "job_ts": spec.get("ts") or 0}
                else:
                    with _STATE_LOCK:
                        processed.setdefault(jk, {"status": "cancelled", "err": "记录已移除",
                                                  "ts": now, "job_ts": 0})
                _TASK_ID_BY_JOBKEY.pop(jk, None)
                _RUN_ID_BY_JOBKEY.pop(jk, None)
            for ck in list(_COLLIDED_JOBS.keys()):
                try:
                    item = _COLLIDED_JOBS.get(ck)
                    if ck in all_keys or str((item[0] if item else {}).get("task_id") or "") == task_id:
                        _COLLIDED_JOBS.pop(ck, None)
                except Exception:
                    pass
        for jk in list(all_keys):
            if _is_paused_key(jk):
                _set_pause_key(jk, False)
                _suspend_job_procs(jk, False)
            _kill_job_procs(jk)
        with _LIVE_LOCK:
            for jk in list(all_keys):
                _LIVE_ACTIVE.discard(jk)
                _LIVE_CLASSIFY_PENDING.discard(jk)
                try:
                    for _fp, _ks in list(_LIVE_FP_KEYS.items()):
                        _ks.discard(jk)
                        if not _ks:
                            _LIVE_FP_KEYS.pop(_fp, None)
                except Exception:
                    pass
        try:
            with _LIVE_MONITOR_LOCK:
                for jk in list(all_keys):
                    _LIVE_MONITOR_ACTIVE.pop(jk, None)
                    _LIVE_MONITOR_ENDED.pop(jk, None)
        except Exception:
            pass
        try:
            with _STATE_LOCK:
                _save_state(state)
        except Exception:
            pass
        _cleanup_retry_jobs_task(task_id)
        # 即使界面还没来得及 delete_tasks，取消命令也已经完成；持久 tombstone 防止重启回放复活。
        if _task_store is not None:
            try:
                _task_store.delete_tasks([task_id])
            except Exception:
                pass
    elif action == "retry":
        if cur_status not in ("failed", "cancelled", "skipped"):
            # 只有失败/取消/跳过允许重试；queued/downloading/recording 的重复命令，
            # 以及任务已 saved 后才重投的旧命令（ack 失败场景）都必须直接忽略，保证幂等
            return
        src_key = None
        src_job = None
        with _CTL_LOCK:
            for jk, tid in reversed(list(_TASK_ID_BY_JOBKEY.items())):
                if tid == task_id and jk in _JOB_SPECS:
                    src_key = jk
                    break
            if src_key is None and task_id in _JOB_SPECS:
                src_key = task_id
            if src_key is not None:
                src_job = dict(_JOB_SPECS.get(src_key) or {})
        if not src_job or not src_key:
            src_key, src_job = _scan_job_spec_on_disk(task_id)
        if not src_job or not src_key:
            if _task_store is not None:
                # 终态（尤其 cancelled）不能普通改回 failed；只写错误说明，GUI 轮询能立刻识别并提示
                _update_task_existing(
                    task_id, updated=now,
                    err="原任务定义已丢失，无法自动重试（可重新播放该页面或粘贴链接下载）",
                    detail="原任务定义已丢失，无法自动重试（可重新播放该页面或粘贴链接下载）")
            return
        cmd_suffix = _command_key_suffix(cmd, task_id, now)
        new_key = "%s_r%s" % (src_key[:48], cmd_suffix)
        new_rid = _new_run_id()
        with _CTL_LOCK:
            if new_key in _JOB_SPECS:
                # 同一条命令被重投且任务已经准备好：不重复入队
                return
            src_job["key"] = new_key
            src_job["ts"] = now
            src_job["task_id"] = task_id
            src_job["run_id"] = new_rid
            src_job.pop("manual_hold", None)
            src_job.pop("_live_classified", None)
        # 崩溃恢复顺序：1) 先落盘重试 job（含新 run_id） 2) 任务库 restart 为 queued 3) 入内存队列。
        # 任一步后进程退出，下次启动 _recover_retry_jobs 都能接着完成，不会卡死在 queued 或重复跑。
        if not _persist_retry_job(src_job):
            raise RuntimeError("retry job log persist failed")
        with _CTL_LOCK:
            _TASK_ID_BY_JOBKEY[new_key] = task_id
            _RUN_ID_BY_JOBKEY[new_key] = new_rid
            _JOB_SPECS[new_key] = dict(src_job)
            _PAUSED_TASKS.discard(new_key)
            _PAUSED_RUN_BY_KEY.pop(new_key, None)
            _JOB_CANCEL.pop(new_key, None)
            _JOB_CANCEL_RID.pop(new_key, None)
        ok = True
        if _task_store is not None:
            ok = _update_task_existing(
                task_id, status="queued", progress=0, err="", why="",
                file="", bytes=0, updated=now, detail="已重新加入队列",
                run_id=new_rid, restart=True)
        if not ok:
            with _CTL_LOCK:
                _JOB_SPECS.pop(new_key, None)
                _TASK_ID_BY_JOBKEY.pop(new_key, None)
                _RUN_ID_BY_JOBKEY.pop(new_key, None)
            _remove_retry_job(new_key)
            try:
                _latest = _task_store.get_task(task_id) or {}
            except Exception:
                _latest = {}
            if str(_latest.get("status") or "") in ("queued", "downloading", "recording", "saved"):
                return  # 已被并发重试/新播放接管，本次重试视作完成
            raise RuntimeError("retry task update rejected: %s" % (_task_store.get_last_reject() or ""))
        _MAIN_QUEUE.put((src_job, new_key, task_id, False))
    elif action == "start":
        if cur_status in ("downloading", "recording", "saved", "failed", "skipped", "cancelled"):
            return
        if cur_status == "queued":
            # 已排队任务再次点“开始所选”：相当于桌面下载器的“强制开始/置顶”，
            # 不把它当成重复命令静默忽略；否则卡在排队里的任务按开始永远没反应。
            _running = False
            with _CTL_LOCK:
                if active_key and (active_key in keys or _TASK_ID_BY_JOBKEY.get(active_key) == task_id):
                    _running = True
            with _LIVE_LOCK:
                if any(jk in _LIVE_ACTIVE or jk in _LIVE_CLASSIFY_PENDING for jk in keys):
                    _running = True
            if _running:
                return
            qjob = None
            qkey = task_id
            with _CTL_LOCK:
                for jk in keys:
                    j = _HELD_JOBS.pop(jk, None)
                    if j is None:
                        j = _DEFERRED_JOBS.pop(jk, None)
                    if j is not None:
                        qjob = dict(j)
                        qkey = jk
                        break
                    if jk in _JOB_SPECS:
                        qjob = dict(_JOB_SPECS.get(jk) or {})
                        qkey = jk
                        break
            if qjob is None:
                _dk, _dj = _scan_job_spec_on_disk(task_id)
                if _dj is not None and _dk:
                    qjob = dict(_dj)
                    qkey = str(_dk) or task_id
            rid = cur_rid or _run_id_for_job(qkey, task_id) or _new_run_id()
            if qjob is None:
                msg = "原任务定义已丢失，无法开始（可重新播放该页面或粘贴链接下载）"
                if _task_store is not None:
                    _ok_missing = _update_task_existing(
                        task_id, status="failed", updated=now, err=msg, why="原任务定义已丢失",
                        detail=msg, finished=now, run_id=rid)
                    if not _ok_missing:
                        try:
                            _latest = _task_store.get_task(task_id) or {}
                        except Exception:
                            _latest = {}
                        if str(_latest.get("status") or "") in ("queued", "downloading", "recording", "saved"):
                            return
                        raise RuntimeError("start missing job update rejected: %s" % (_task_store.get_last_reject() or ""))
                return
            qjob.pop("manual_hold", None)
            qjob.pop("_live_classified", None)
            qjob["key"] = qkey
            qjob["task_id"] = task_id
            qjob["run_id"] = rid
            # 与普通 start 分支保持一致：刷新任务时间戳，保证置顶副本与队列里遗留的旧副本
            # 在 _should_skip 去重时新旧有序，不会让旧副本在首份任务取消/失败后再次执行。
            qjob["ts"] = now
            with _CTL_LOCK:
                _JOB_SPECS[qkey] = dict(qjob)
                _TASK_ID_BY_JOBKEY[qkey] = task_id
                _RUN_ID_BY_JOBKEY[qkey] = rid
                _PAUSED_TASKS.discard(qkey)
                _PAUSED_RUN_BY_KEY.pop(qkey, None)
                _JOB_CANCEL.pop(qkey, None)
                _JOB_CANCEL_RID.pop(qkey, None)
            if _queue_is_paused():
                detail = "保存队列已暂停，点「继续保存队列」后开始"
            elif active_key:
                detail = "已置顶，等待当前任务完成后开始"
            else:
                detail = "已置顶，准备开始"
            if _task_store is not None:
                ok = _update_task_existing(
                    task_id, status="queued", detail=detail, updated=now,
                    err="", why="", run_id=rid)
                if not ok:
                    try:
                        _latest = _task_store.get_task(task_id) or {}
                    except Exception:
                        _latest = {}
                    if str(_latest.get("status") or "") in ("downloading", "recording", "saved", "cancelled"):
                        return
                    raise RuntimeError("start queued task update rejected: %s" % (_task_store.get_last_reject() or ""))
            _main_queue_put_front((qjob, qkey, task_id, False))
            return
        job = None
        use_key = task_id
        with _CTL_LOCK:
            for jk in keys:
                j = _HELD_JOBS.pop(jk, None)
                if j is None:
                    j = _DEFERRED_JOBS.pop(jk, None)
                if j is not None:
                    job = dict(j)
                    use_key = jk
                    break
                if jk in _JOB_SPECS:
                    job = dict(_JOB_SPECS[jk])
                    job.pop("manual_hold", None)
                    use_key = jk
                    break
            if job is not None:
                job.pop("manual_hold", None)
                job["key"] = use_key
                job["ts"] = now
                job.pop("_live_classified", None)
                _PAUSED_TASKS.discard(use_key)
                _PAUSED_RUN_BY_KEY.pop(use_key, None)
                _JOB_SPECS[use_key] = dict(job)
                _JOB_CANCEL.pop(use_key, None)
                _JOB_CANCEL_RID.pop(use_key, None)
        rid = cur_rid or _run_id_for_job(use_key, task_id)
        if job is None:
            # worker 刚启动/队列暂停时内存 _JOB_SPECS 可能还没扫描到磁盘里的旧 job：
            # 先按 task_id 从持久化定义恢复完整上下文，再按新 key 入队（保留 headers/cached_m3u8）。
            _dk, _dj = _scan_job_spec_on_disk(task_id)
            if _dj is not None and _dk:
                _suf = _command_key_suffix(cmd, task_id, now)
                use_key = "%s_s%s" % (_dk[:48], _suf)
                job = dict(_dj)
                job["key"] = use_key
                job["ts"] = now
                job["task_id"] = task_id
                job.pop("manual_hold", None)
                job.pop("_live_classified", None)
                if not rid:
                    rid = _new_run_id()
                job["run_id"] = rid
                with _CTL_LOCK:
                    _JOB_SPECS[use_key] = dict(job)
                    _TASK_ID_BY_JOBKEY[use_key] = task_id
                    _RUN_ID_BY_JOBKEY[use_key] = rid
                    _PAUSED_TASKS.discard(use_key)
                    _PAUSED_RUN_BY_KEY.pop(use_key, None)
                    _JOB_CANCEL.pop(use_key, None)
                    _JOB_CANCEL_RID.pop(use_key, None)
        if not rid:
            rid = _new_run_id()
        if job is not None:
            job["task_id"] = task_id
            job["run_id"] = rid
        if job is None:
            # 磁盘上也找不到原任务定义时不能假装排队成功：转为可重试的失败态，
            # 否则 DB 会停在 queued、主队列却没有对应 job，形成永远不动的僵尸任务。
            msg = "原任务定义已丢失，无法开始（可重新播放该页面或粘贴链接下载）"
            if _task_store is not None:
                _ok_missing = _update_task_existing(
                    task_id, status="failed", updated=now, err=msg, why="原任务定义已丢失",
                    detail=msg, finished=now, run_id=rid)
                if not _ok_missing:
                    try:
                        _latest = _task_store.get_task(task_id) or {}
                    except Exception:
                        _latest = {}
                    if str(_latest.get("status") or "") in ("queued", "downloading", "recording", "saved"):
                        return
                    raise RuntimeError("start missing job update rejected: %s" % (_task_store.get_last_reject() or ""))
            return
        ok = True
        if _task_store is not None:
            ok = _update_task_existing(task_id, status="queued", updated=now, err="", why="", run_id=rid)
        if not ok:
            try:
                _latest = _task_store.get_task(task_id) or {}
            except Exception:
                _latest = {}
            if str(_latest.get("status") or "") in ("queued", "downloading", "recording", "saved"):
                return
            raise RuntimeError("start task update rejected: %s" % (_task_store.get_last_reject() or ""))
        _MAIN_QUEUE.put((job, use_key, task_id, False))
    elif action == "pause_task":
        if cur_status in ("saved", "failed", "skipped", "cancelled"):
            # 任务已经结束：迟到的暂停命令不得再往 _PAUSED_TASKS 里塞标记污染下一次同 key 任务
            return
        running_keys = []
        with _CTL_LOCK:
            for jk in keys:
                if jk == active_key or jk in _LIVE_ACTIVE or jk in _LIVE_CLASSIFY_PENDING or _is_paused_key(jk):
                    running_keys.append(jk)
        rid = cur_rid or _run_id_for_job(keys[0] if keys else task_id, task_id)
        if running_keys:
            # v5.1.0：运行中任务真正暂停 —— 协作式暂停事件 + 挂起 yt-dlp/ffmpeg 子进程；
            # 恢复时原线程/子进程继续，已写入的分片与 Range 断点保留，不会重新下载。
            for jk in running_keys:
                _set_pause_key(jk, True)
                _suspend_job_procs(jk, True)
            if _task_store is not None:
                cur = _task_store.get_task(task_id) or {}
                _ok_p = _update_task_existing(task_id, status="paused", updated=now,
                                                detail="已暂停，点继续恢复（分片/断点保留）",
                                                live=bool(cur.get("live") or cur.get("status") == "recording"),
                                                run_id=rid)
                if not _ok_p:
                    try:
                        _latest = _task_store.get_task(task_id) or {}
                    except Exception:
                        _latest = {}
                    _lst = str(_latest.get("status") or "")
                    if _lst in ("saved", "failed", "skipped", "cancelled"):
                        for _jk in running_keys:
                            _set_pause_key(_jk, False)
                            _suspend_job_procs(_jk, False)
                        return
                    raise RuntimeError("pause active task update rejected: %s" % (_task_store.get_last_reject() or ""))
            return
        for jk in list(keys):
            _PAUSED_TASKS.add(jk)
            if rid:
                _PAUSED_RUN_BY_KEY[jk] = rid
            # 手动等待任务保留 manual_hold 语义（恢复后仍是“等待开始”，不会偷偷自动下载）
            if jk in _HELD_JOBS:
                continue
            # 同时置协作暂停事件：若主线程恰好已从队列取走任务（派发竞态窗口），
            # 任务启动前检查到这个事件会原地等待恢复，而不是把暂停命令当空气继续下载
            _set_pause_key(jk, True)
            spec = _JOB_SPECS.get(jk)
            if spec is not None:
                _DEFERRED_JOBS.setdefault(jk, dict(spec))
        if _task_store is not None:
            _ok_p2 = _update_task_existing(task_id, status="paused", updated=now,
                                             detail="已暂挂，点继续后排队", run_id=rid)
            if not _ok_p2:
                try:
                    _latest = _task_store.get_task(task_id) or {}
                except Exception:
                    _latest = {}
                _lst = str(_latest.get("status") or "")
                if _lst == "paused":
                    return
                if _lst in ("saved", "failed", "skipped", "cancelled"):
                    # 暂停与完成/失败竞态：任务已经结束，清掉刚加的暂停标记和事件，绝不污染下一次同 key 任务
                    for _jk in list(keys):
                        _PAUSED_TASKS.discard(_jk)
                        _PAUSED_RUN_BY_KEY.pop(_jk, None)
                        _set_pause_key(_jk, False)
                        _DEFERRED_JOBS.pop(_jk, None)
                    return
                raise RuntimeError("pause task update rejected: %s" % (_task_store.get_last_reject() or ""))
    elif action == "resume_task":
        if cur_status != "paused":
            # 只恢复确实处于暂停态的任务；重复/迟到 resume 不能把已恢复运行的 downloading 改回 queued
            return
        if _queue_is_paused():
            # 全局“暂停保存队列”期间禁止把运行中暂挂任务直接恢复下载：
            # 否则界面提示“等待继续保存队列”却会立刻开始下载，暂停形同虚设。
            if _task_store is not None:
                _update_task_existing(
                    task_id, updated=now,
                    detail="保存队列已暂停，点「继续保存队列」后再继续")
            return
        rid = cur_rid or _run_id_for_job(keys[0] if keys else task_id, task_id)
        # 判断是否有真正在跑的线程（普通任务主线程或直播线程）在等待恢复
        active_thread = False
        with _CTL_LOCK:
            if active_key and (active_key in keys or _TASK_ID_BY_JOBKEY.get(active_key) == task_id):
                active_thread = True
        if not active_thread:
            with _LIVE_LOCK:
                if any(jk in _LIVE_ACTIVE or jk in _LIVE_CLASSIFY_PENDING for jk in keys):
                    active_thread = True
        if active_thread:
            # 运行中/暂停等待中的线程：清除协作暂停事件与进程挂起即可，不重新入队
            for jk in keys:
                _set_pause_key(jk, False)
                _suspend_job_procs(jk, False)
                with _CTL_LOCK:
                    _PAUSED_TASKS.discard(jk)
                    _PAUSED_RUN_BY_KEY.pop(jk, None)
                    _DEFERRED_JOBS.pop(jk, None)
            if _task_store is not None:
                cur = _task_store.get_task(task_id) or {}
                _ok_r = _update_task_existing(task_id, status=("recording" if (cur.get("live") or cur.get("status") == "recording") else "downloading"),
                                                updated=now, detail="已恢复下载", run_id=rid)
                if not _ok_r:
                    try:
                        _latest = _task_store.get_task(task_id) or {}
                    except Exception:
                        _latest = {}
                    if str(_latest.get("status") or "") not in ("saved", "failed", "skipped", "cancelled", "downloading", "recording"):
                        raise RuntimeError("resume active task update rejected: %s" % (_task_store.get_last_reject() or ""))
            return
        # 纯排队/等待中的任务：清掉暂停事件与标记，把延迟 job 重新排入主队列
        jobs_to_run = []
        still_held = False
        for jk in keys:
            _set_pause_key(jk, False)
            _suspend_job_procs(jk, False)
        with _CTL_LOCK:
            for jk in keys:
                _PAUSED_TASKS.discard(jk)
                _PAUSED_RUN_BY_KEY.pop(jk, None)
                job = _DEFERRED_JOBS.pop(jk, None)
                if job is not None:
                    # 手动等待任务即使跨软件重启（经 _DEFERRED_JOBS 恢复）也不能被“继续”偷偷开始下载，
                    # 必须回到 _HELD_JOBS 继续等待用户点“开始”。
                    if bool(job.get("manual_hold")):
                        _HELD_JOBS[jk] = dict(job)
                        still_held = True
                    else:
                        jobs_to_run.append((jk, dict(job)))
                elif jk in _HELD_JOBS:
                    still_held = True
        if not jobs_to_run and not still_held:
            # 暂停发生在 worker 尚未把该 job 读入内存（或进程重启后 _DEFERRED_JOBS 丢失）时，
            # 仅把任务库改成 queued 不会真的继续下载；按 task_id 找回完整定义再重新入队。
            _dk, _dj = _scan_job_spec_on_disk(task_id)
            if _dj is not None and _dk:
                if not rid:
                    rid = _new_run_id()
                _suf = _command_key_suffix(cmd, task_id, now)
                _rk = "%s_r%s" % (_dk[:48], _suf)
                _rjob = dict(_dj)
                _rjob["key"] = _rk
                _rjob["ts"] = now
                _rjob["task_id"] = task_id
                _rjob["run_id"] = rid
                _rjob.pop("_live_classified", None)
                with _CTL_LOCK:
                    _JOB_SPECS[_rk] = dict(_rjob)
                    _TASK_ID_BY_JOBKEY[_rk] = task_id
                    _RUN_ID_BY_JOBKEY[_rk] = rid
                    _PAUSED_TASKS.discard(_rk)
                    _PAUSED_RUN_BY_KEY.pop(_rk, None)
                    _JOB_CANCEL.pop(_rk, None)
                    _JOB_CANCEL_RID.pop(_rk, None)
                    if bool(_rjob.get("manual_hold")):
                        _HELD_JOBS[_rk] = dict(_rjob)
                        still_held = True
                    else:
                        _rjob.pop("manual_hold", None)
                        jobs_to_run.append((_rk, _rjob))
        _resume_failed = False
        for jk, job in jobs_to_run:
            job["task_id"] = task_id
            job["run_id"] = rid
            if _task_store is not None:
                ok = _update_task_existing(task_id, status="queued", updated=now, detail="", run_id=rid)
                if not ok:
                    with _CTL_LOCK:
                        _DEFERRED_JOBS.setdefault(jk, dict(job))
                    _resume_failed = True
                    continue
            _MAIN_QUEUE.put((job, jk, task_id, False))
        if _resume_failed:
            raise RuntimeError("resume task update rejected: %s" % (_task_store.get_last_reject() or ""))
        if not jobs_to_run and still_held and _task_store is not None:
            # 清空旧提示/错误：保持 waiting 语义，GUI watcher 能据此显示“已继续，等待开始”
            if not _update_task_existing(task_id, status="waiting", updated=now, run_id=rid,
                                           detail="", err="", why=""):
                raise RuntimeError("resume waiting task update rejected: %s" % (_task_store.get_last_reject() or ""))
        elif not jobs_to_run and _task_store is not None:
            # 没有任何可恢复的 job 定义（_DEFERRED_JOBS/_HELD_JOBS/JOBS 磁盘日志都没有）：
            # 不能把任务改成 queued 后什么都不跑；转 failed 并说明原因，让用户可重试/移除。
            msg = "原任务定义已丢失，无法继续（可重新播放该页面或粘贴链接下载）"
            if not _update_task_existing(
                    task_id, status="failed", updated=now, err=msg, why="原任务定义已丢失",
                    detail=msg, finished=now, run_id=rid):
                raise RuntimeError("resume missing job update rejected: %s" % (_task_store.get_last_reject() or ""))

def _drain_collided_jobs(state, processed):
    """把同 key 暂存的新 run 任务在旧直播探测/录制释放后重新派发（主循环每轮调用）。"""
    if _queue_is_paused():
        return
    with _CTL_LOCK:
        keys = list(_COLLIDED_JOBS.keys())
    for k in keys:
        if _queue_is_paused():
            break
        with _LIVE_LOCK:
            if k in _LIVE_ACTIVE or k in _LIVE_CLASSIFY_PENDING:
                continue
        if _queue_is_paused():
            break
        with _CTL_LOCK:
            item = _COLLIDED_JOBS.pop(k, None)
        if not item:
            continue
        cjob, ckey, ctid, cforce = item
        try:
            if not _should_skip(processed.get(ckey), cjob):
                _task_main_dispatch(cjob, ckey, state, processed, task_id=ctid, force_normal=cforce)
        except Exception as e:
            _event("worker-error", err="collided dispatch: " + repr(e)[:160])


def _main_queue_put_front(item):
    """暂停时把已派发/已分类的任务放回主队列队首，保持用户排队顺序不变。"""
    try:
        with _MAIN_QUEUE.mutex:
            _MAIN_QUEUE.queue.appendleft(item)
            _MAIN_QUEUE.not_empty.notify()
        return
    except Exception:
        pass
    _MAIN_QUEUE.put(item)


def _task_main_dispatch(job, key, state, processed, task_id="", force_normal=False):
    """主线程统一派发：处理手动等待/暂挂/取消，再分流直播候选或普通任务。"""
    if not isinstance(job, dict) or not key:
        return
    if _job_before_clear_cutoff(job, state):
        # 清空记录水位之前的旧 job 行（browser_jobs.jsonl 重启回放/残留队列）永不重新派发
        _mark_processed_safe(state, processed, key, {
            "status": "skipped", "err": "记录已清空", "ts": time.time(),
            "job_ts": job.get("ts") or 0,
        })
        return
    if _queue_is_paused():
        # 暂停闸门最终防线：无论来自控制命令、直播分类完成、碰撞队列还是磁盘新行，
        # 暂停期间一律不启动新任务，放回主队列队首保持原顺序等恢复后继续。
        _main_queue_put_front((dict(job), key, task_id, bool(force_normal)))
        return
    j_tid = str(job.get("task_id") or "").strip()
    tid = task_id or j_tid or _task_id_for(key)
    # 旧 run 历史行（重启回放 / 直播探测旧队列）在任务库已换新 run 后必须最早跳过，
    # 不能覆盖 _JOB_SPECS / _RUN_ID_BY_JOBKEY，否则会把新 run 的 job 定义和映射改回旧值。
    _early_jrid = str(job.get("run_id") or "").strip()
    if _early_jrid and tid and _task_store is not None and _task_flags_on():
        try:
            _early_cur = _task_store.get_task(tid) or {}
        except Exception:
            _early_cur = {}
        _early_trid = str(_early_cur.get("run_id") or "").strip()
        if _early_trid and _early_trid != _early_jrid:
            return
    prev_rid_for_key = ""
    with _CTL_LOCK:
        _JOB_SPECS[key] = dict(job)
        if tid:
            _TASK_ID_BY_JOBKEY[key] = tid
        jrid = str(job.get("run_id") or "").strip()
        prev_rid_for_key = str(_RUN_ID_BY_JOBKEY.get(key) or "")
        if jrid:
            _RUN_ID_BY_JOBKEY[key] = jrid
    had_rid = bool(str(job.get("run_id") or "").strip())
    with _CTL_LOCK:
        _dj = _DEFERRED_JOBS.get(key)
        if _dj and str(_dj.get("run_id") or "") and had_rid and str(job.get("run_id") or "") != str(_dj.get("run_id") or ""):
            _DEFERRED_JOBS.pop(key, None)
    rid = _run_id_for_job(key, tid)
    if rid:
        job["run_id"] = rid
    job["task_id"] = tid
    # 先判断该任务是否已有终态/失败处理结果：worker 启动时会从头重放历史任务，若先走
    # manual_hold / paused / cancel 分支，会把已保存或已取消的旧任务重新改成“等待开始/已取消”，
    # 甚至加入 _HELD_JOBS 让用户误以为它还没处理完。
    if _should_skip(processed.get(key), job):
        with _CTL_LOCK:
            _APPROVED_KEYS.discard(key)
        return
    jrid_c = str(job.get("run_id") or "").strip()
    with _CTL_LOCK:
        ev = _JOB_CANCEL.get(key)
        cr_c = str(_JOB_CANCEL_RID.get(key) or "")
        if ev is not None and ev.is_set() and jrid_c and cr_c and jrid_c != cr_c:
            # 旧 run 的取消事件残留：同 key 新 run 已接管，清掉旧事件，不能把新任务当已取消
            _JOB_CANCEL.pop(key, None)
            _JOB_CANCEL_RID.pop(key, None)
            ev = None
            cr_c = ""
        cancelled = bool(ev is not None and ev.is_set()
                         and (not jrid_c or not cr_c or jrid_c == cr_c))
        paused = key in _PAUSED_TASKS
        approved = key in _APPROVED_KEYS
        if approved:
            _APPROVED_KEYS.discard(key)
        hold = bool(job.get("manual_hold")) and not task_id and not approved
    if paused and (not approved) and (not cancelled) and _task_store is not None and tid:
        paused_rid = ""
        with _CTL_LOCK:
            paused_rid = _PAUSED_RUN_BY_KEY.get(key) or _RUN_ID_BY_JOBKEY.get(key) or ""
        try:
            _cur_p = _task_store.get_task(tid) or {}
            _pcst = str(_cur_p.get("status") or "")
            _pcrid = str(_cur_p.get("run_id") or "")
            _jrid0 = str(job.get("run_id") or "")
            if _pcst in ("queued", "waiting", "downloading", "recording") and paused_rid and _pcrid and paused_rid != _pcrid:
                # 同 key 已被新 run 接管（重播/重试/新捕获）：旧暂停标记不再约束新 run
                with _CTL_LOCK:
                    _PAUSED_TASKS.discard(key)
                    _PAUSED_RUN_BY_KEY.pop(key, None)
                _set_pause_key(key, False)
                paused = False
            elif _pcst in ("saved", "cancelled") and _jrid0 and _pcrid and _jrid0 == _pcrid:
                # 暂停与完成/取消竞态：任务已结束，清暂停标记后交给后续防重放跳过
                with _CTL_LOCK:
                    _PAUSED_TASKS.discard(key)
                    _PAUSED_RUN_BY_KEY.pop(key, None)
                _set_pause_key(key, False)
                paused = False
        except Exception:
            pass
    db_paused = False
    if (not paused) and (not approved) and (not cancelled) and task_id == "" and _task_store is not None and tid:
        # 重启恢复：任务库明确标记 paused 的排队任务必须继续保持暂停，不能因为内存 _PAUSED_TASKS 为空就偷跑
        try:
            _cur_db = _task_store.get_task(tid) or {}
            db_paused = (str(_cur_db.get("status") or "") == "paused" and
                         (not str(_cur_db.get("run_id") or "") or not job.get("run_id") or
                          str(_cur_db.get("run_id") or "") == str(job.get("run_id") or "")))
        except Exception:
            db_paused = False
    if db_paused:
        with _CTL_LOCK:
            _PAUSED_TASKS.add(key)
            _PAUSED_RUN_BY_KEY[key] = str(job.get("run_id") or "")
            _DEFERRED_JOBS[key] = dict(job)
        return
    if hold and _task_store is not None and tid:
        # 用户在崩溃前已经点过“开始”（任务库已 queued），重启回放旧 job 行时不得再按 manual_hold 挂起
        try:
            _hc = _task_store.get_task(tid) or {}
            if str(_hc.get("status") or "") in ("queued", "downloading", "recording"):
                hold = False
        except Exception:
            pass
    if cancelled:
        _mark_processed_safe(state, processed, key, {"status": "cancelled", "err": "已取消下载",
                                                     "ts": time.time(), "job_ts": job.get("ts") or 0})
        if _task_store is not None and _task_flags_on():
            # 只允许当前 run 自己落取消；用户点取消时已经 bump_run 换了新 run，旧 job 迟到会被拒绝
            _update_task_existing(tid, status="cancelled", err="已取消下载", why="已取消下载",
                                    finished=time.time(), updated=time.time(), run_id=rid)
        return
    if paused:
        if _task_store is not None and _task_flags_on():
            cur = _task_store.get_task(tid) or {}
            cst = str(cur.get("status") or "")
            if cst in ("failed", "skipped"):
                # 暂停一个已终态旧任务：为其开启新 run，后续 resume 用同一个 run_id，避免 stale_run_id
                rid = _new_run_id()
                job["run_id"] = rid
                with _CTL_LOCK:
                    _RUN_ID_BY_JOBKEY[key] = rid
                    _PAUSED_RUN_BY_KEY[key] = rid
                _update_task_existing(tid, status="paused", updated=time.time(),
                                        detail="已暂挂，点继续后排队", run_id=rid, restart=True)
            elif cst != "saved":
                _update_task_existing(tid, status="paused", updated=time.time(), run_id=rid)
        with _CTL_LOCK:
            _DEFERRED_JOBS[key] = dict(job)
        return
    # 任务库侧的防重放放在取消/暂停处理之后：用户明确取消/暂停的队列项不做历史重放跳过；
    # processed 状态文件丢失或过期时，已保存/已失败的旧 job 仍不会重新下载。
    if _should_skip_by_task(tid, job, legacy_no_rid=not had_rid):
        with _CTL_LOCK:
            _APPROVED_KEYS.discard(key)
        # 真正跳过时同步写 processed：即使 tombstone/任务库状态被清理，重复重启回放也不会一遍遍撞库。
        _mark_processed_safe(state, processed, key, {
            "status": "skipped", "err": "任务已结束、已取消或记录已移除",
            "ts": time.time(), "job_ts": job.get("ts") or 0,
        })
        return
    if hold:
        with _CTL_LOCK:
            _HELD_JOBS[key] = dict(job)
        if _task_store is not None and _task_flags_on():
            _update_task_existing(tid, status=("paused" if paused else "waiting"),
                                    updated=time.time(), run_id=rid)
        return
    with _LIVE_LOCK:
        if key in _LIVE_ACTIVE or key in _LIVE_CLASSIFY_PENDING:
            # 同一 run 的重复行直接忽略；新 run 不能丢，暂存到 _COLLIDED_JOBS，等旧直播探测/录制释放后再派发
            if jrid and prev_rid_for_key and jrid == prev_rid_for_key:
                return
            with _CTL_LOCK:
                _COLLIDED_JOBS[key] = (dict(job), key, tid, bool(force_normal))
            return
    if (not force_normal) and _is_live_candidate(job):
        live_fp = _live_stream_fp(job)
        _live_conflict = False
        with _LIVE_LOCK:
            if key in _LIVE_ACTIVE or key in _LIVE_CLASSIFY_PENDING:
                _live_conflict = True
            elif live_fp:
                others = _LIVE_FP_KEYS.get(live_fp) or set()
                if any(ok != key and (ok in _LIVE_ACTIVE or ok in _LIVE_CLASSIFY_PENDING)
                       for ok in others):
                    _live_conflict = True
            if not _live_conflict:
                _LIVE_CLASSIFY_PENDING.add(key)
                if live_fp:
                    _LIVE_FP_KEYS.setdefault(live_fp, set()).add(key)
        if _live_conflict:
            # 同一路直播换了 key/URL 或同 key 旧探测还没结束：暂存待派发，绝不静默丢成永久 queued
            with _CTL_LOCK:
                _COLLIDED_JOBS[key] = (dict(job), key, tid, bool(force_normal))
            return
        try:
            threading.Thread(target=_live_classify_thread, args=(job, key, state, processed),
                             daemon=True, name="live-cls-" + key[:24]).start()
        except Exception:
            with _LIVE_LOCK:
                _LIVE_CLASSIFY_PENDING.discard(key)
                _live_fp_release_locked(key, live_fp)
            _handle_normal_job(job, key, state, processed, task_id=tid)
        return
    job["_live_classified"] = True
    _handle_normal_job(job, key, state, processed, task_id=tid)


def _now_t():
    return time.strftime("%H:%M:%S")


def _safe_title(t, fallback="视频"):
    t = re.sub(r"[\r\n\t]+", " ", str(t or ""))
    t = _ILLEGAL.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip(" .")
    # 文件名别太长；中文按字符截断
    if len(t) > 68:
        t = t[:68].strip()
    return t or fallback


def _fmt_bytes(n):
    try:
        n = float(n)
    except Exception:
        return "?"
    if n >= 1024 * 1024 * 1024:
        return "%.2f GB" % (n / 1024 / 1024 / 1024)
    return "%.2f MB" % (n / 1024 / 1024)


def _ffmpeg_path():
    p = os.environ.get("DY_FFMPEG", "").strip()
    if p and os.path.isfile(p):
        return p
    cands = []
    try:
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        cands += [os.path.join(exe_dir, "ffmpeg", "ffmpeg.exe"),
                  os.path.join(os.path.dirname(HERE), "portable", "runtime", "ffmpeg", "ffmpeg.exe"),
                  os.path.join(exe_dir, "ffmpeg.exe")]
    except Exception:
        pass
    cands.append(shutil.which("ffmpeg") or "")
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return ""


def _ytdlp_path():
    p = os.environ.get("DY_YTDLP", "").strip()
    if p and os.path.isfile(p):
        return p
    cands = []
    try:
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        cands += [os.path.join(exe_dir, "yt-dlp.exe"), os.path.join(exe_dir, "yt-dlp")]
        cands.append(os.path.join(os.path.dirname(HERE), "portable", "runtime", "yt-dlp.exe"))
    except Exception:
        pass
    # 优先使用本软件运行环境里的 yt_dlp 模块：不受系统 PATH 里旧版/其他 yt-dlp 影响
    try:
        __import__("yt_dlp")
        return sys.executable
    except Exception:
        pass
    cands.append(shutil.which("yt-dlp") or "")
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return ""


def _format_selector(mode, ffmpeg_available, hls=False, quality="best", codec="auto", custom_format=""):
    """统一下载格式选择（v5.0.0 委托给 format_policy，默认输出与 v4.9.0 完全一致）：
    - 支持清晰度上限（2160/1440/1080/720/480/360/audio）、编码偏好与自定义 -f 表达式；
    - 有 ffmpeg：H.264 模式也允许 1080P 级 H.264 视频 + AAC 音频合并进 MP4（比单文件 360P 清晰得多）
    - 没有 ffmpeg：退化为单文件直出，避免下载出分离的音视频碎片
    """
    return _fmt_policy.selector(
        link_format=mode, quality=quality, codec=codec,
        has_ffmpeg=bool(ffmpeg_available), hls=bool(hls), custom_format=custom_format,
    )


def _format_selector_env(ffmpeg_available, hls=False):
    """按 worker 环境变量（DY_LINK_FORMAT / DY_VIDEO_QUALITY / DY_VIDEO_CODEC / DY_CUSTOM_FORMAT）生成选择器。"""
    return _fmt_policy.selector_from_env(os.environ, has_ffmpeg=bool(ffmpeg_available), hls=bool(hls))


_MULTI_LEVEL_PUBLIC_SUFFIXES = {
    "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn", "ac.cn",
    "com.hk", "com.tw", "co.jp", "co.uk", "com.au", "com.kr", "com.sg", "co.in", "com.br",
    "co.za", "co.kr", "co.nz", "com.mx", "com.ar", "com.tr", "com.vn", "co.id", "co.th",
    "com.my", "com.ph", "com.pt", "com.ua", "com.pl", "com.eg", "com.sa", "com.ng", "com.pk",
    "com.bd", "com.pe", "com.co", "com.uy", "com.ve", "com.ec", "com.py", "com.bo", "com.do",
    "com.gt", "com.sv", "com.hn", "com.ni", "com.pa", "com.cr", "com.pr", "co.il", "co.ke",
    "co.ug", "co.tz", "co.zw", "co.bw", "co.ao", "co.mz",
    # 公共托管/CDN 平台后缀：各租户子域各自算独立站点，不能把 Cookie 合并到平台根域
    "cloudfront.net", "akamaized.net", "fastly.net", "github.io", "gitlab.io", "pages.dev",
    "workers.dev", "vercel.app", "netlify.app", "herokuapp.com", "appspot.com", "blogspot.com",
    "azurewebsites.net", "onrender.com", "repl.co", "glitch.me", "wpengine.com",
}


def _base_domain(host):
    host = (host or "").lower().strip(".")
    if not host or re.fullmatch(r"[\d.]+", host) or ":" in host:
        return host
    parts = host.split(".")
    if len(parts) <= 2:
        return host
    two = ".".join(parts[-2:])
    if two in _MULTI_LEVEL_PUBLIC_SUFFIXES:
        return ".".join(parts[-3:])
    return two


def _is_public_suffix_domain(dom):
    """域名本身是公共后缀（含公共托管/CDN 私有后缀或单段 TLD）时不可作为 Cookie 域。"""
    d = str(dom or "").lower().strip(".")
    if not d:
        return True
    if "." not in d:
        return d != "localhost"
    return d in _MULTI_LEVEL_PUBLIC_SUFFIXES


def _load_cookies_json():
    try:
        with open(COOKIES, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _safe_float(v, default=0.0):
    try:
        return float(v)
    except Exception:
        return default


def _host_matches_domain(host, domain, host_only=False):
    h = str(host or "").strip().lower().strip(".")
    d = str(domain or "").strip().lower().strip(".")
    if not h or not d:
        return False
    if host_only:
        return h == d
    return h == d or h.endswith("." + d)


def _cookie_path_matches(req_path, cookie_path):
    p = str(req_path or "/")
    if not p.startswith("/"):
        p = "/" + p
    cp = str(cookie_path or "/")
    if not cp.startswith("/"):
        cp = "/" + cp
    if cp == "/":
        return True
    if p == cp:
        return True
    if p.startswith(cp.rstrip("/") + "/"):
        return True
    return False


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """下载重定向保护：跨源/跨端口/HTTPS→HTTP 降级时只保留安全头白名单（含自定义认证头剥离）；
    有 cookie_provider 时按新 URL 重新计算该带的 Cookie，同源跳转仍保留原有行为。"""

    def __init__(self, cookie_provider=None):
        super().__init__()
        self.cookie_provider = cookie_provider

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        new_ck = ""
        if self.cookie_provider is not None:
            try:
                new_ck = self.cookie_provider(newurl) or ""
            except Exception:
                new_ck = ""
        strip = False
        try:
            strip = safe_headers.redirect_requires_header_strip(req.full_url, newurl)
        except Exception:
            strip = True
        containers = (new_req.headers, getattr(new_req, "unredirected_hdrs", {}))
        if strip:
            for container in containers:
                safe_headers.strip_unsafe_headers_in_place(container)
            if new_ck:
                new_req.add_header("Cookie", new_ck)
            return new_req
        # 同源：若已按当前 URL 重算出 Cookie，则替换旧 Cookie 值；否则原样保留全部头。
        if new_ck:
            for container in containers:
                for k in list(container):
                    if str(k).lower() == "cookie":
                        del container[k]
            new_req.add_header("Cookie", new_ck)
        return new_req


def _clean_cookie_value(v):
    return str(v or "").replace("\t", " ").replace("\r", " ").replace("\n", " ")


def _site_adapter_for(url="", site="", site_id="", host=""):
    if _site_registry is None:
        return None
    try:
        return _site_registry.get_site_adapter(site_id=site_id, host=host or None, url=url or None, label=site)
    except Exception:
        return None


def _write_cookie_jar():
    """把 browser_cookies.json 合并写成 Netscape cookies.txt；返回路径或空串。
    优先使用 addon 采集的结构化 jar（保留 Domain/Path/Secure/HttpOnly/Expires），
    对旧版本没有 jar 字段的 JSON 继续沿用按基础域合并的兼容逻辑。"""
    data = _load_cookies_json()
    if not data:
        return ""
    now = int(time.time())
    records = {}          # (domain_col, path, name) -> [domain_col, include, path, secure, exp, name, value, ts]
    legacy_best = {}      # (domain_col, name) -> (ts, value)
    suppressed_legacy = {}  # base_domain -> set(names)（结构化记录已覆盖同名 Cookie，避免旧字段过期值复活）

    for host, ent in data.items():
        if not isinstance(ent, dict):
            continue
        ts = _safe_float(ent.get("ts"), 0.0)
        base = _base_domain(host)
        jar = ent.get("jar")
        if isinstance(jar, list):
            for rec in jar:
                if not isinstance(rec, dict):
                    continue
                name = str(rec.get("name") or "").strip()
                if not name:
                    continue
                suppressed_legacy.setdefault(base, set()).add(name)
                dom = str(rec.get("domain") or host).strip().lower().strip(".")
                if not dom or _is_public_suffix_domain(dom):
                    continue
                host_only = bool(rec.get("host_only"))
                if not _host_matches_domain(host, dom, host_only):
                    # host-only 记录必须精确等于宿主域；Domain Cookie 必须匹配宿主或其父域，
                    # 防止 JSON 被手工改坏后把 Cookie 发给无关域名或扩大 host-only 作用域
                    continue
                try:
                    expires = int(rec.get("expires") or 0)
                except Exception:
                    expires = 0
                if expires and expires <= now:
                    continue
                path = str(rec.get("path") or "/")
                if not path.startswith("/"):
                    path = "/"
                dom_col = dom if host_only else "." + dom.lstrip(".")
                include = "FALSE" if host_only else "TRUE"
                secure = "TRUE" if rec.get("secure") else "FALSE"
                value = _clean_cookie_value(rec.get("value"))
                rts = _safe_float(rec.get("ts") or ts, ts)
                key = (dom_col, path, name)
                old = records.get(key)
                if old is None or rts >= old[7]:
                    records[key] = [dom_col, include, path, secure, max(0, expires), name, value, rts]
        # 旧版字段：只在结构化 jar 未覆盖同名 Cookie 时兼容写入
        legacy = ent.get("cookies")
        if isinstance(legacy, dict) and not _is_public_suffix_domain(base):
            dom_col = "." + base
            for k, v in legacy.items():
                name = str(k or "").strip()
                if not name:
                    continue
                if name in suppressed_legacy.get(base, set()):
                    continue
                value = _clean_cookie_value(v)
                lk = (dom_col, name)
                old = legacy_best.get(lk)
                if old is None or ts >= old[0]:
                    legacy_best[lk] = (ts, value)

    for (dom_col, name), (ts, value) in legacy_best.items():
        key = (dom_col, "/", name)
        if key not in records:
            records[key] = [dom_col, "TRUE", "/", "TRUE", 0, name, value, ts]

    if not records:
        try:
            if os.path.exists(COOKIE_JAR):
                os.remove(COOKIE_JAR)
        except Exception:
            pass
        return ""

    try:
        lines = ["# Netscape HTTP Cookie File", "# generated by DouyinVideoHelper"]
        for key in sorted(records):
            dom_col, include, path, secure, expires, name, value, _ts = records[key]
            lines.append("\t".join([dom_col, include, path, secure, str(expires), name, value]))
        # 每个线程独立临时文件：多个直播探测/下载线程同时导出 cookies.txt 时不会互相截断
        tmp = "%s.%d.%d.tmp" % (COOKIE_JAR, os.getpid(), threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write("\n".join(lines) + "\n")
            # Windows 上目标文件可能正被 yt-dlp 短暂读取，os.replace 会抛 PermissionError；
            # 稍等重试，避免一次并发读就让本次任务完全拿不到 Cookie。
            for attempt in range(5):
                try:
                    os.replace(tmp, COOKIE_JAR)
                    return COOKIE_JAR
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.05 * (attempt + 1))
            return COOKIE_JAR
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            # 替换始终失败时，如果已有旧 jar 可读则退而使用它（仍受域匹配约束），
            # 比直接无 Cookie 导致 403/登录态丢失更可用。
            try:
                if os.path.isfile(COOKIE_JAR) and os.path.getsize(COOKIE_JAR) > 0:
                    return COOKIE_JAR
            except Exception:
                pass
            return ""
    except Exception:
        return ""


def _allowed_cookie_domains(url, data, page_url="", site_id="", site=""):
    """计算本次下载可用的关联 Cookie 域：URL 自身域 + 站点适配表里的关联域（不把无关站 Cookie 发出去）。"""
    host = (urllib.parse.urlparse(str(url or "")).hostname or "").lower().strip(".")
    domains = set()
    if host:
        domains.add(host)
        domains.add(_base_domain(host))
    page_host = ""
    if page_url:
        page_host = (urllib.parse.urlparse(str(page_url)).hostname or "").lower().strip(".")
    ad = _site_adapter_for(url=url, site_id=site_id, site=site)
    if not ad and page_url:
        ad = _site_adapter_for(url=page_url, site_id=site_id, site=site)
    if not ad and page_host:
        ad = _site_adapter_for(host=page_host, site_id=site_id, site=site)
    if ad:
        # 只有当前下载 URL 自身属于该站点（站点域/媒体 CDN 域/关联 Cookie 域）时，
        # 才扩展该站的关联 Cookie 域，防止错误站点标签或第三方 CDN 把别站 Cookie 带给无关域名。
        member_domains = []
        for k in ("domains", "media_domains", "cookie_domains"):
            member_domains.extend(ad.get(k) or [])
        belongs = any(_host_matches_domain(host, d, False) for d in member_domains if d)
        if belongs:
            for d in ad.get("cookie_domains") or []:
                if d:
                    domains.add(str(d).lower().strip("."))
            for d in ad.get("domains") or []:
                if d:
                    domains.add(str(d).lower().strip("."))
        else:
            ad = None
    return domains, ad


def _domain_in_allowed(dom, allowed):
    d = str(dom or "").lower().strip(".")
    if not d:
        return False
    for a in allowed:
        a = str(a or "").lower().strip(".")
        if a and (d == a or d.endswith("." + a) or a.endswith("." + d)):
            return True
    return False


def _cookie_header_for_url(url, page_url="", site_id="", site=""):
    """给直链/ffmpeg 拼 Cookie 头：优先结构化 Cookie（校验域/路径/Secure/过期），
    在站点适配配置允许的关联域内合并旧版 Cookie 字段。"""
    try:
        u = urllib.parse.urlparse(str(url or ""))
        host = (u.hostname or "").lower().strip(".")
        if not host:
            return ""
        path = u.path or "/"
        is_https = (u.scheme or "").lower() == "https"
        data = _load_cookies_json()
        if not data:
            return ""
        now = time.time()
        allowed, _ad = _allowed_cookie_domains(url, data, page_url=page_url, site_id=site_id, site=site)
        auth_names = set(str(x) for x in ((_ad or {}).get("auth_cookies") or []))
        # name -> (path_len, ts, value)
        best = {}
        structured_names = set()
        for h, ent in data.items():
            if not isinstance(ent, dict):
                continue
            ent_ts = _safe_float(ent.get("ts"), 0.0)
            jar = ent.get("jar")
            base = _base_domain(h)
            entry_related = (h in allowed or base in allowed or _domain_in_allowed(base, allowed))
            if isinstance(jar, list):
                # 结构化记录是权威来源：即使它因 host-only/Secure/路径/过期不适用于当前 URL，
                # 也不允许同名的旧字段 Cookie 绕过这些限制复活。
                if entry_related:
                    for rec in jar:
                        if isinstance(rec, dict):
                            _n = str(rec.get("name") or "").strip()
                            if _n:
                                structured_names.add(_n)
                for rec in jar:
                    if not isinstance(rec, dict):
                        continue
                    name = str(rec.get("name") or "").strip()
                    if not name:
                        continue
                    dom = str(rec.get("domain") or h).strip().lower().strip(".")
                    host_only = bool(rec.get("host_only"))
                    if _is_public_suffix_domain(dom):
                        continue
                    # 标准浏览器域匹配；或非 host-only 的登录态 Cookie 精确属于本站适配表登记的关联域，
                    # 才允许映射到本站媒体 CDN（不做父子域泛化，避免把 v.qq.com 等子域 Cookie 带给兄弟站点；
                    # 跨域映射只带适配表登记的登录态 Cookie，避免把同域其它隐私 Cookie 一并外发）
                    standard_domain_match = _host_matches_domain(host, dom, host_only)
                    if not (standard_domain_match
                            or (not host_only and dom in allowed and name in auth_names)):
                        continue
                    structured_names.add(name)
                    try:
                        expires = int(rec.get("expires") or 0)
                    except Exception:
                        expires = 0
                    if expires and expires <= now:
                        continue
                    cp = str(rec.get("path") or "/")
                    if not _cookie_path_matches(path, cp):
                        continue
                    if rec.get("secure") and not is_https:
                        continue
                    value = str(rec.get("value") or "")
                    priority = len(cp)
                    rts = _safe_float(rec.get("ts") or ent_ts, ent_ts)
                    old = best.get(name)
                    if old is None or (priority, rts) >= (old[0], old[1]):
                        best[name] = (priority, rts, value)
            # 旧格式：仅当同一基础域没有被结构化记录覆盖同名 Cookie 时补入
            legacy = ent.get("cookies")
            h_norm = str(h or "").lower().strip(".")
            if _is_public_suffix_domain(h_norm):
                legacy = None
            if isinstance(legacy, dict) and (_host_matches_domain(host, h_norm, False) or h_norm in allowed):
                legacy_standard = _host_matches_domain(host, h_norm, False)
                for k, v in legacy.items():
                    name = str(k or "").strip()
                    if not name or name in structured_names:
                        continue
                    if not (legacy_standard or name in auth_names):
                        continue  # 跨域映射仅带登录态 Cookie
                    old = best.get(name)
                    # 旧字段无路径信息，优先级按根路径 0；ts 新者优先
                    if old is None or (0, ent_ts) > (old[0], old[1]):
                        best[name] = (0, ent_ts, str(v or ""))
        if not best:
            return ""
        parts = []
        # 登录态 Cookie 排在最前，其余按路径长度/名称排序；服务端若截断/调试日志也更易看到关键登录态
        for name in sorted(best, key=lambda n: (0 if n in auth_names else 1, -best[n][0], n)):
            _priority, _ts, value = best[name]
            v = str(value).replace("\r", "").replace("\n", "").strip()
            parts.append("%s=%s" % (name, v))
        return "; ".join(parts)
    except Exception:
        return ""


def _clean_media_url(url):
    """googlevideo 直链如果带 range 参数，改成完整范围；其余 URL 原样返回。"""
    try:
        u = urllib.parse.urlparse(url)
        if not u.hostname or "googlevideo.com" not in u.hostname.lower():
            return url
        q = urllib.parse.parse_qsl(u.query, keep_blank_values=True)
        changed = False
        out = []
        for k, v in q:
            if k == "range":
                changed = True
                continue
            out.append((k, v))
        if changed:
            return urllib.parse.urlunparse(u._replace(query=urllib.parse.urlencode(out)))
        return url
    except Exception:
        return url



def _retry_after_seconds(err):
    try:
        ra = (err.headers.get("Retry-After") if getattr(err, "headers", None) else "") or ""
        ra = str(ra).strip()
        if ra.isdigit():
            return min(20.0, max(0.0, float(ra)))
    except Exception:
        pass
    return 0.0


class _DownloadFatal(RuntimeError):
    """不可重试的下载错误（超过大小上限、续传位置不一致、返回数据超过声明长度等）。"""


class _ParallelUnavailable(Exception):
    """多连接 Range 分片不可用（服务端实际不支持 Range / 分片全部失败）→ 回退单连接继续。"""


# ----------------------------------------------------------------------
# 请求头消毒（安全模式 safe_header_sanitize 开关；思路借鉴 Douyin_TikTok_Download_API 的请求头清理）
#   - 丢弃会“申明来源/伪装身份/附带凭据”的头（Origin 校验冲突、Sec-Fetch-*、If-None-Match 等）
#   - 值里去掉 CR/LF 等控制字符，防止 ffmpeg header 块 / HTTP 头注入
#   - 若站点仍拒绝（400/403/416），自动回退一次未消毒的原始请求头
# ----------------------------------------------------------------------
_HEADER_BLACKLIST = {
    "origin", "sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest", "sec-fetch-user",
    "if-none-match", "if-modified-since", "if-match", "if-unmodified-since", "if-range",
    "purpose", "x-purpose", "x-moz", "x-requested-with", "x-client-data", "x-b3-traceid",
    "x-b3-spanid", "x-b3-parentspanid", "x-b3-sampled", "x-b3-flags", "x-ot-span-context",
    "x-goog-visitor-id", "x-youtube-client-name", "x-youtube-client-version",
    "accept-encoding", "connection", "keep-alive", "te", "trailer", "transfer-encoding",
    "upgrade-insecure-requests", "dnt", "save-data", "cookie2",
}
_HEADER_BLACKLIST_PREFIXES = ("sec-ch-", "x-b3-", "x-cloud-trace-", "x-goog-", "x-youtube-")
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
_HEADER_KEEP_ONLY = ("user_agent", "user-agent", "referer", "referrer", "cookie", "authorization",
                     "accept", "accept-language", "x-real-uuid", "x-client-data")


def _sanitize_active():
    """安全模式 + safe_header_sanitize 开关 → 启用请求头消毒。"""
    return bool(_SAFE_MODE and _flag("safe_header_sanitize"))


def _sanitize_header_value(v):
    try:
        s = str(v if v is not None else "")
        s = re.sub(r"[\x00-\x1f\x7f]+", "", s)
        return s.strip()[:4096]
    except Exception:
        return ""


def _sanitize_headers(headers):
    """安全模式请求头消毒：保留一份最小化白名单，黑名单头/伪装头/控制字符全部去掉。"""
    out = {}
    if not isinstance(headers, dict):
        return out
    for k, v in headers.items():
        if v is None:
            continue
        ks = str(k).strip().lower()
        if not ks or not _HEADER_NAME_RE.match(ks):
            continue
        if ks in _HEADER_BLACKLIST or any(ks.startswith(p) for p in _HEADER_BLACKLIST_PREFIXES):
            continue
        # 页面抓包里的原始头有几十个（sec-fetch / priority / 各种 token），安全模式只保留真正必要的几项
        if ks not in _HEADER_KEEP_ONLY and not ks.startswith("x-") and not ks.startswith("x_"):
            continue
        if ks in ("cookie",):
            # Cookie 只留 name=value 形式，去掉引号/换行等异常字符；由 _cookie_header_for_url 按域名另行裁剪
            cv = _sanitize_header_value(v)
            if cv:
                out["cookie"] = cv
            continue
        sv = _sanitize_header_value(v)
        if sv:
            # 键名归一化：下游统一按 user_agent / referer 读取
            if ks == "user-agent":
                ks = "user_agent"
            elif ks == "referrer":
                ks = "referer"
            out[ks] = sv
    return out


def _direct_base_headers(headers, page_url="", ad=None, url="", site_id="", site=""):
    """直链下载/直播录制的基础请求头（Referer / Origin / Cookie / UA）。"""
    headers = headers or {}
    base_h = {
        "User-Agent": headers.get("user_agent") or headers.get("User-Agent") or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36",
        "Accept": "video/webm,video/ogg,video/*;q=0.9,*/*;q=0.5",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    }
    ref = headers.get("referer") or page_url or (ad.get("referer") if ad else "") or ""
    origin = headers.get("origin") or (ad.get("origin") if ad else "") or ""
    if ref:
        base_h["Referer"] = ref
        try:
            u = urllib.parse.urlparse(ref)
            if u.scheme and u.netloc and "origin" not in base_h:
                base_h["Origin"] = origin or (u.scheme + "://" + u.netloc)
        except Exception:
            pass
    elif origin:
        base_h["Origin"] = origin
    if _sanitize_active():
        for _hk in list(base_h.keys()):
            _sv = _sanitize_header_value(base_h[_hk])
            if _sv:
                base_h[_hk] = _sv
            else:
                base_h.pop(_hk, None)
    ck = headers.get("cookie") or headers.get("Cookie") or _cookie_header_for_url(
        url, page_url=page_url, site_id=site_id, site=site)
    if ck:
        base_h["Cookie"] = _sanitize_header_value(ck) if _sanitize_active() else ck
    return base_h


def _parallel_parts_for(total, target=None, min_chunk=None, max_parts=None):
    """把 [0, total) 切成若干 Range 分段：默认最少 1MB/段、最多 3 段（参数来自 _dl_params，可调用方覆盖）。"""
    _p = _dl_params()
    if target is None:
        target = max(1, int(_p["dl_min_part_mb"])) * 1024 * 1024
    if min_chunk is None:
        min_chunk = max(1, int(_p["dl_min_part_mb"])) * 1024 * 1024
    if max_parts is None:
        max_parts = max(2, int(_p["dl_parallel_connections"]))
    try:
        total = int(total)
        if total <= 0:
            return []
        parts = max(2, min(max_parts, (total + target - 1) // target))
        while parts > 2:
            approx = total // parts
            if approx >= min_chunk:
                break
            parts -= 1
        base = total // parts
        rem = total % parts
        out = []
        start = 0
        for i in range(parts):
            ln = base + (1 if i < rem else 0)
            if ln <= 0:
                continue
            out.append((start, start + ln - 1))
            start += ln
        return out
    except Exception:
        return []


def _download_direct_parallel(url, dest, base_h, total, timeout=45, page_url="", site_id="", site=""):
    """直链大文件多连接 Range 分片并行下载（借鉴 putyy/res-downloader 的 FileDownloader 多线程分片思路，重写）。
    - 仅在普通模式且 parallel_range 开关打开时调用（安全模式不启用，保持单连接温和限速）。
    - 每片最多重试 3 次（Range 局部续传）；任何分片失败 → 抛 _ParallelUnavailable，调用方回退单连接断点续传。
    - 下载前校验 Content-Range，服务端忽略 Range 返回 200 整包时立即中止、不浪费流量。"""
    parts = _parallel_parts_for(total)
    if len(parts) < 2:
        raise _ParallelUnavailable("not enough parts")
    _part_attempts = max(1, min(4, int(_dl_params()["dl_retry_count"])))
    tmp = dest + ".part"

    def _drop_tmp():
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass

    try:
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        with open(tmp, "wb") as f:
            f.truncate(total)
    except Exception as e:
        _drop_tmp()
        raise _ParallelUnavailable("preallocate failed: %r" % (e,))

    errs = []
    lock = threading.Lock()
    job_key = getattr(_CURRENT_JOB, "key", "") or ""
    cancel_ev = _job_cancel_event(job_key)
    cancel_flag = {"hit": False}

    def _fetch_part(idx, start, end):
        expect = end - start + 1
        last = ""
        for attempt in range(_part_attempts):
            if cancel_ev is not None and cancel_ev.is_set():
                cancel_flag["hit"] = True
                return False
            if not _wait_if_paused(job_key, cancel_ev):
                if cancel_ev is not None and cancel_ev.is_set():
                    cancel_flag["hit"] = True
                return False
            try:
                h = _auth_headers_for(url, base_headers=base_h)
                h["Range"] = "bytes=%d-%d" % (start, end)
                h["Accept-Encoding"] = "identity"
                media_proxy = _proxy_for_media_url(url)
                import proxy_transport
                handlers = [
                    _SafeRedirectHandler(lambda newurl, _pu=page_url, _sid=site_id, _site=site:
                                         _cookie_header_for_url(newurl, page_url=_pu, site_id=_sid, site=_site)),
                    urllib.request.HTTPSHandler(context=_ssl_context()),
                ]
                req = urllib.request.Request(url, headers=h)
                got = 0
                with proxy_transport.build_opener(media_proxy, handlers=handlers).open(req, timeout=timeout) as r:
                    status = getattr(r, "status", 200)
                    if status != 206:
                        raise _ParallelUnavailable("server ignored Range (status %s)" % status)
                    cr = r.headers.get("Content-Range") or ""
                    m = re.search(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", cr)
                    if not m or int(m.group(1)) != start or int(m.group(2)) != end:
                        raise _ParallelUnavailable("unexpected Content-Range: %s" % cr[:60])
                    with open(tmp, "r+b") as fp:
                        fp.seek(start)
                        while got < expect:
                            if cancel_ev is not None and cancel_ev.is_set():
                                cancel_flag["hit"] = True
                                return False
                            if not _wait_if_paused(job_key, cancel_ev):
                                if cancel_ev is not None and cancel_ev.is_set():
                                    cancel_flag["hit"] = True
                                return False
                            chunk = r.read(min(262144, expect - got))
                            if not chunk:
                                break
                            if not _wait_if_paused(job_key, cancel_ev):
                                if cancel_ev is not None and cancel_ev.is_set():
                                    cancel_flag["hit"] = True
                                return False
                            fp.write(chunk)
                            got += len(chunk)
                            if _dl_limits is not None and _dl_limits.get_limiter().enabled:
                                _dl_limits.get_limiter().acquire(len(chunk))
                if got == expect:
                    return True
                last = "short read %d/%d" % (got, expect)
            except _ParallelUnavailable as e:
                # 服务端不支持 Range / 分片被拒：记录原因，由主线程统一回退单连接（不在子线程里抛异常）
                with lock:
                    errs.append(str(e))
                return False
            except urllib.error.HTTPError as e:
                if e.code in (400, 401, 403, 404, 410, 416):
                    with lock:
                        errs.append("HTTP %s" % e.code)
                    return False
                last = "HTTP %s" % e.code
            except Exception as e:
                if getattr(e, "errno", None) == 28:  # ENOSPC：磁盘写满，重试无意义，立即交给兜底报错
                    with lock:
                        errs.append("磁盘空间不足：写入失败（磁盘已满）")
                    return False
                last = "%s: %s" % (type(e).__name__, str(e)[:80])
            if cancel_ev is not None and cancel_ev.is_set():
                cancel_flag["hit"] = True
                return False
            time.sleep(min(2.0, 0.3 * (2 ** attempt)))
        if cancel_flag["hit"]:
            return False
        with lock:
            errs.append("part %d-%d: %s" % (start, end, last))
        return False

    threads = []
    for i, (a, b) in enumerate(parts):
        t = threading.Thread(target=_fetch_part, args=(i, a, b), daemon=True)
        threads.append(t)
        t.start()
    for t in threads:
        t.join()
    if cancel_flag["hit"] or (cancel_ev is not None and cancel_ev.is_set()):
        _drop_tmp()
        raise _JobCancelled()
    if errs:
        _drop_tmp()  # 分片失败不留半成品 .part（调用方会回退单连接重新写）
        raise _ParallelUnavailable("; ".join(errs[:2]))
    final_size = os.path.getsize(tmp) if os.path.exists(tmp) else 0
    if final_size != total:
        _drop_tmp()
        raise _ParallelUnavailable("size mismatch %d/%d" % (final_size, total))
    if os.path.splitext(dest)[1].lower() in (".mp4", ".m4v", ".mov") and not _mp4_structure_ok(tmp):
        _drop_tmp()
        raise _ParallelUnavailable("bad mp4 structure after parallel download")
    os.replace(tmp, dest)
    return final_size


def _download_direct(url, dest, headers=None, timeout=None, max_bytes=None,
                     site="", site_id="", page_url=""):
    """直链下载：支持 206 Range 断点续传、连接中断自动重试、退避限速。
    普通模式重试次数/超时/退避与并行分片数取 _dl_params（默认参考猫抓 / res-downloader / N_m3u8DL-RE）；
    安全模式更保守（最多 4 次、退避更慢、单连接、可选限速）。默认不设固定大小上限；超过 1 GB 先询问。
    dest 为最终文件（先写 .part，成功后再原子改名）。"""
    _dl_p = _dl_params()
    try:
        timeout = float(timeout) if timeout is not None else float(_dl_p["dl_socket_timeout"])
    except Exception:
        timeout = float(_dl_p["dl_socket_timeout"])
    url = _clean_media_url(url)
    headers = dict(headers or {})
    raw_headers = dict(headers)
    if _sanitize_active():
        # 安全模式：请求头消毒（黑名单头丢弃 + 控制字符清洗），保留原始副本用于被拒回退
        headers = _sanitize_headers(headers)
    page_url = page_url or headers.get("referer") or raw_headers.get("referer") or raw_headers.get("page_url") or ""
    ad = _site_adapter_for(url=url, site_id=site_id, site=site) or (
        _site_adapter_for(url=page_url, site_id=site_id, site=site) if page_url else None)
    base_h = _direct_base_headers(headers, page_url, ad, url, site_id, site)
    base_h = _auth_headers_for(url, base_headers=base_h)
    if not any(str(k).lower() == "accept-encoding" for k in base_h):
        base_h["Accept-Encoding"] = "identity"
    raw_fallback_pending = bool(_sanitize_active() and raw_headers != headers)
    _job_key = getattr(_CURRENT_JOB, "key", "") or ""
    _cancel_ev_direct = _job_cancel_event(_job_key) if _job_key else None
    _sync_rate_limiter()
    try:
        limit = int(max_bytes) if max_bytes is not None else 0
    except Exception:
        limit = 0
    confirm_checked = False
    last_disk_check = 0
    tmp = dest + ".part"
    try:
        if os.path.exists(tmp):
            os.remove(tmp)
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        size = 0
        total = None
        max_conns = 45 if _SAFE_MODE else 90
        _retry_total = max(1, int(_dl_p["dl_retry_count"]))
        max_fails = min(4, _retry_total) if _SAFE_MODE else _retry_total
        backoff_base = max(0.2, int(_dl_p["dl_retry_backoff_ms"]) / 1000.0) * (2.0 if _SAFE_MODE else 1.0)
        backoff_cap = 8.0 if _SAFE_MODE else 5.0
        jitter_lo, jitter_hi = (0.05, 0.25) if _SAFE_MODE else (0.02, 0.12)
        # 安全模式限速：按 1MB/s 节流直链读取（safe_limit_rate 开关）
        _limit_bps = SAFE_DOWNLOAD_RATE_BPS if (_SAFE_MODE and _flag("safe_limit_rate")) else 0
        fails = 0
        conns = 0
        last_err = ""
        finished = False
        while conns < max_conns:
            conns += 1
            h = dict(base_h)
            if size > 0:
                # 首包按普通浏览器请求整文件（不带 Range，减少站点把异常请求当爬虫），
                # 断流后才用 Range 从断点续传，避免反复整包重下。
                h["Range"] = "bytes=%d-" % size
            req = urllib.request.Request(url, headers=h)
            media_proxy = _proxy_for_media_url(url)
            import proxy_transport
            handlers = [
                _SafeRedirectHandler(lambda newurl, _pu=page_url, _sid=site_id, _site=site:
                                     _cookie_header_for_url(newurl, page_url=_pu, site_id=_sid, site=_site)),
                urllib.request.HTTPSHandler(context=_ssl_context()),
            ]
            progressed = False
            try:
                with proxy_transport.build_opener(media_proxy, handlers=handlers).open(req, timeout=timeout) as r:
                    status = getattr(r, "status", 200)
                    _ct_direct = str(r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                    if _ct_direct in ("text/html", "application/xhtml+xml", "application/json", "text/plain"):
                        # 直链返回网页/文本/JSON：明确是错误页/鉴权页，不要下载几 MB 后才发现不是视频
                        raise _DownloadFatal("直链返回的是 %s 而不是媒体文件（可能过期或被站点拦截）" % _ct_direct)
                    if status == 206:
                        cr = r.headers.get("Content-Range") or ""
                        m = re.search(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", cr)
                        if m:
                            start = int(m.group(1))
                            if m.group(3) == "*":
                                # 206 响应没给出文件总长：无法确认当前读到的就是完整文件，宁可报错重试也不保存残片
                                raise _DownloadFatal("服务端返回的 Content-Range 未提供文件总长度")
                            total = int(m.group(3))
                            if start == 0 and size > 0:
                                # 服务端从 0 开始返回：放弃旧分段，整包重下
                                size = 0
                            elif start != size:
                                raise _DownloadFatal("续传位置不一致（本地 %d，服务端 %d）" % (size, start))
                        elif size > 0:
                            raise _DownloadFatal("服务端续传响应缺少 Content-Range")
                        else:
                            raise _DownloadFatal("服务端首次响应 206 但缺少有效 Content-Range")
                    elif status == 200:
                        # 服务端忽略 Range：只能从头整包写入
                        if size > 0:
                            size = 0
                        cl = _parse_total_from_headers(r.headers)
                        total = cl if cl and cl > 0 else None
                    else:
                        raise RuntimeError("下载服务器返回异常状态 %s" % status)
                    if limit > 0 and total is not None and total > limit:
                        raise _DownloadFatal("文件超过 %s 上限" % _fmt_bytes(limit))
                    if total is not None and _download_confirm is not None and not confirm_checked \
                            and _download_confirm.needs_confirm(total):
                        confirm_checked = True
                        allow, why_c = _download_confirm.request_confirmation(
                            total, title=os.path.basename(dest), site=site or site_id, kind="direct")
                        if not allow:
                            raise _DownloadFatal(_download_confirm.declined_message(total, why_c))
                    if total is not None and _download_confirm is not None:
                        _disk_err = _download_confirm.disk_space_problem(dest, max(0, total - size))
                        if _disk_err:
                            raise _DownloadFatal(_disk_err)
                    # 普通模式 + parallel_range 开关 + 首包完整响应 + 服务端支持 Range + 文件够大 → 多连接分片下载
                    _check_cancel()
                    _run_parallel = (status == 200 and size == 0 and total and not _SAFE_MODE
                                     and _flag("parallel_range")
                                     and total >= _PARALLEL_MIN_BYTES
                                     and "bytes" in str(r.headers.get("Accept-Ranges") or "").lower())
                    if _run_parallel:
                        try:
                            return _download_direct_parallel(url, dest, base_h, total, timeout=timeout,
                                                             page_url=page_url, site_id=site_id, site=site)
                        except _ParallelUnavailable:
                            # 服务端实际不支持 Range / 分片失败：继续用当前这条未读的响应做单连接下载
                            pass
                    mode = "ab" if (status == 206 and size > 0) else "wb"
                    if mode == "wb":
                        size = 0
                    _t_start = time.monotonic()
                    _written = 0
                    _last_prog_evt = 0.0
                    with open(tmp, mode) as f:
                        while True:
                            _check_cancel()
                            if not _wait_if_paused(_job_key, _cancel_ev_direct):
                                if _cancel_ev_direct is not None and _cancel_ev_direct.is_set():
                                    raise _JobCancelled()
                            chunk = r.read(1024 * 256)
                            if not chunk:
                                break
                            if not _wait_if_paused(_job_key, _cancel_ev_direct):
                                if _cancel_ev_direct is not None and _cancel_ev_direct.is_set():
                                    raise _JobCancelled()
                            f.write(chunk)
                            size += len(chunk)
                            _written += len(chunk)
                            progressed = True
                            if time.monotonic() - _last_prog_evt >= 1.0:
                                _last_prog_evt = time.monotonic()
                                try:
                                    if _CURRENT_JOB.key:
                                        pct = (100.0 * size / total) if total else None
                                        _event("browser-progress", key=_CURRENT_JOB.key, site=site or site_id,
                                               title=os.path.basename(dest)[:60], bytes=size,
                                               percent=pct,
                                               msg=("%.1f%% · %s / %s" % (pct, _fmt_bytes(size), _fmt_bytes(total)))
                                               if pct is not None else ("已下载 %s" % _fmt_bytes(size)))
                                except Exception:
                                    pass
                            if limit > 0 and size > limit:
                                raise _DownloadFatal("文件超过 %s 上限" % _fmt_bytes(limit))
                            if _download_confirm is not None:
                                if not confirm_checked and _download_confirm.needs_confirm(size):
                                    confirm_checked = True
                                    allow, why_c = _download_confirm.request_confirmation(
                                        size, title=os.path.basename(dest), site=site or site_id, kind="direct")
                                    if not allow:
                                        raise _DownloadFatal(_download_confirm.declined_message(size, why_c))
                                if size - last_disk_check >= 32 * 1024 * 1024:
                                    last_disk_check = size
                                    _disk_err = _download_confirm.disk_space_problem(
                                        dest, max(0, total - size) if total is not None else 0)
                                    if _disk_err:
                                        raise _DownloadFatal(_disk_err)
                            if total is not None and size > total:
                                raise _DownloadFatal("服务器返回的数据超过声明长度")
                            if _dl_limits is not None:
                                _lim = _dl_limits.get_limiter()
                                _lim_bps = (_lim.rate_kb * 1024.0) if _lim.enabled else 0.0
                                if _lim_bps > 0 and (_limit_bps <= 0 or _lim_bps <= _limit_bps + 1024):
                                    _lim.acquire(len(chunk))
                                elif _limit_bps:
                                    _due = _written / float(_limit_bps)
                                    _spent = time.monotonic() - _t_start
                                    if _due > _spent:
                                        time.sleep(min(2.0, _due - _spent))
                                elif _lim_bps > 0:
                                    _lim.acquire(len(chunk))
                            elif _limit_bps:
                                _due = _written / float(_limit_bps)
                                _spent = time.monotonic() - _t_start
                                if _due > _spent:
                                    time.sleep(min(2.0, _due - _spent))
                if progressed:
                    fails = 0
                if total is None or size >= total:
                    finished = True
                    break
                # 正常读完但仍未达到 Content-Length/Content-Range 声明长度：继续 Range 续传
                if not progressed:
                    fails += 1
                    if fails > 3:
                        raise RuntimeError("下载没有进展（%s / %s）" % (_fmt_bytes(size), _fmt_bytes(total)))
                    time.sleep(0.4 * fails)
            except urllib.error.HTTPError as e:
                if size == 0 and e.code in (400, 403, 416) and raw_fallback_pending:
                    # 安全模式：消毒后的请求头被站点拒绝 → 自动换回未消毒的原始头重试一次
                    raw_fallback_pending = False
                    base_h = _direct_base_headers(raw_headers, page_url, ad, url, site_id, site)
                    base_h = _auth_headers_for(url, base_headers=base_h)
                    last_err = "消毒请求头被拒（HTTP %s），已回退原始请求头重试" % e.code
                    continue
                if e.code == 416 and size > 0:
                    # 本地分段已到达/超过文件总长；未知总长时先用 416 响应的 Content-Range 再确认一次
                    if total is None:
                        try:
                            m416 = re.search(r"bytes\s+\*/(\d+)", e.headers.get("Content-Range") or "")
                            if m416:
                                total = int(m416.group(1))
                        except Exception:
                            pass
                    if total is None:
                        raise RuntimeError("服务器拒绝续传（HTTP 416），且无法确认下载完整性")
                    if size >= total:
                        finished = True
                    break
                last_err = "HTTP %s" % e.code
                if e.code in (400, 401, 403, 404, 410):
                    raise
                fails += 1
                if fails > max_fails:
                    raise RuntimeError("下载被拒绝或服务异常：%s" % last_err)
                wait = _retry_after_seconds(e) or min(backoff_cap, backoff_base * (2 ** (fails - 1)))
                time.sleep(wait + random.uniform(jitter_lo, jitter_hi))
            except Exception as e:
                if isinstance(e, _DownloadFatal):
                    raise
                if getattr(e, "errno", None) == 28:  # ENOSPC
                    raise _DownloadFatal("磁盘空间不足：写入失败（磁盘已满）")
                last_err = "%s: %s" % (type(e).__name__, str(e)[:120])
                if progressed:
                    # 断流前已经写入新数据：保留 .part，不把这次中断计作“连续无进展失败”
                    fails = 0
                else:
                    fails += 1
                    if fails > max_fails:
                        raise RuntimeError("连续下载失败：%s" % last_err)
                # 网络抖动/断流：保留 .part，退避后从断点继续，避免反复整包请求
                time.sleep(min(backoff_cap, backoff_base * (2 ** (max(0, fails - 1)))) + random.uniform(jitter_lo, jitter_hi))
        final_size = os.path.getsize(tmp) if os.path.exists(tmp) else 0
        if total is not None and final_size != total:
            raise RuntimeError("下载不完整（%s / %s）%s" % (
                _fmt_bytes(final_size), _fmt_bytes(total), ("：" + last_err) if last_err else ""))
        if total is None and not finished:
            raise RuntimeError("下载未完成（连接中断且重试次数已用完）%s" % (
                ("：" + last_err) if last_err else ""))
        if final_size < 512:  # E8：仅挡空文件/错误页，短小但完整的成品交由下方容器结构校验
            raise RuntimeError("下载文件过小（%d 字节），可能被站点拒绝" % final_size)
        if os.path.splitext(dest)[1].lower() in (".mp4", ".m4v", ".mov") and not _mp4_structure_ok(tmp):
            raise RuntimeError("下载结果不是完整有效的 MP4（可能连接中断、被截断或被站点拦截）")
        os.replace(tmp, dest)
        return final_size
    except _JobCancelled:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        raise
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        raise


def _parse_total_from_headers(hdrs):
    try:
        cr = hdrs.get("Content-Range") or ""
        m = re.search(r"bytes\s+\d+-\d+/(\d+)", cr)
        if m:
            return int(m.group(1))
        cl = hdrs.get("Content-Length")
        if cl and ("Content-Range" not in hdrs):
            return int(cl)
    except Exception:
        pass
    return None


def _mp4_structure_ok(path):
    """增强版4：共享严格 MP4/MOV/fMP4 校验（真实 moov 轨道表、mdat 非全零、兼容无 ftyp 旧 MOV）。"""
    if _mv is None:
        return False
    return bool(_mv.validate_mp4_file(path))

def _quick_file_ok(path, ext, ffmpeg_path=None):
    """落盘成品校验：容器结构 + 有 ffmpeg/ffprobe 时真实探流解码（E8/H2/H3）。

    - 结构校验要求真实容器表（拒绝空壳 moov、全零 mdat、非 188 对齐 TS 等）；
    - 只要找到 ffmpeg/ffprobe，就必须通过全文件扫描/真实解码；探流超时、启动失败、
      非零退出与损坏 stderr 一律拒绝（不再 fail-open），仅在确实没有二进制时退回结构校验；
    - ffmpeg_path 未传时自动使用随包/系统 ffmpeg 路径 `_ffmpeg_path()`。
    """
    try:
        sz = os.path.getsize(path)
        # E8：短小但结构完整的成品（如 0.4s MP4 ~2KB、2s TS ~25KB）不能被固定 30KB 门槛误杀；
        # 是否合法由下方容器结构/探流决定。
        if sz < 1024:
            return False
        with open(path, "rb") as f:
            head = f.read(512)
            try:
                f.seek(max(0, sz - 1024))
                tail = f.read(1024)
            except Exception:
                tail = b""
            tail_low = tail.lstrip(b"\x00 \t\r\n").lower()
        # 明确是网页/JSON 错误页：无论扩展名如何都拒绝（避免 CDN 返回 200 + HTML 被当成视频保存）
        head_stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
        if head_stripped.startswith((b"<!doctype html", b"<html", b"<head", b"<body")):
            return False
        if sz < 256 * 1024 and head_stripped.startswith(b"{") and tail_low.endswith(b"}"):
            return False
        if b"</html>" in tail_low[-256:]:
            return False
        ext = (ext or os.path.splitext(path)[1]).lower()
        if ext in (".m3u8", ".mpd"):
            return False
        if _mv is not None:
            known = (".mp4", ".m4v", ".mov", ".m4a", ".webm", ".mkv", ".flv", ".ts", ".mp3",
                     ".aac", ".ogg", ".opus", ".wav", ".flac", ".aiff", ".aif", ".avi", ".wmv",
                     ".asf", ".m2ts", ".mts", ".mpg", ".mpeg")
            if ext in known:
                if not _mv.validate_structural(path, expected_kind=ext):
                    return False
            elif head_stripped[:1] in (b"<", b"{", b"["):
                return False
            ff = ffmpeg_path if ffmpeg_path is not None else (_ffmpeg_path() or "")
            probe_ff, probe_fp = _mv.find_probe_binary(ff)
            if probe_ff or probe_fp:
                # 只要存在探流二进制，就必须明确返回 True；超时/启动失败/损坏返回 False。
                return _mv.probe_media_with_ffmpeg(path, ff, deep=True) is True
            return True
        # _mv 导入失败（裁剪版环境）时保留最低限度魔数与文本页拒绝逻辑
        if ext in (".mp4", ".m4v", ".mov", ".m4a"):
            return b"ftyp" in head or head[4:8] in (b"moov", b"mdat", b"wide")
        if ext in (".webm", ".mkv"):
            return head[:4] == b"\x1aE\xdf\xa3"
        if ext == ".flv":
            return head[:3] == b"FLV"
        if ext == ".ts":
            return head[:1] == b"\x47"
        if ext == ".mp3":
            return head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)
        if ext == ".aac":
            return len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xF0) == 0xF0
        if ext in (".ogg", ".opus"):
            return head[:4] == b"OggS"
        if head_stripped[:1] in (b"<", b"{", b"["):
            return False
        return True
    except Exception:
        return False


def _variant_path(path, label):
    """在 path 同目录生成带 _label 的不重名路径（例如「旧版」「未完成」），不覆盖已有文件。"""
    base, ext = os.path.splitext(os.path.abspath(path))
    cand = "%s_%s%s" % (base, label, ext)
    i = 2
    while os.path.exists(cand):
        cand = "%s_%s%d%s" % (base, label, i, ext)
        i += 1
    return cand


def _unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    for i in range(1, 1000):
        p = "%s_%d%s" % (base, i, ext)
        if not os.path.exists(p):
            return p
    return path


def _strip_proxy_env(env):
    e = dict(env)
    # F-09：辅助子进程（ffmpeg/ffprobe/yt-dlp 等）不继承含凭据的上游配置与代理模式；
    # 真正需要代理的子进程均由命令行 --proxy/--custom-proxy/本程序 opener 显式传入。
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
              "NO_PROXY", "no_proxy", "DY_UPSTREAM_PROXY", "DY_PROXY_MODE"):
        e.pop(k, None)
    e["PYTHONIOENCODING"] = "utf-8"
    e["PYTHONUTF8"] = "1"
    return e


def _humanize_error(text):
    t = str(text or "")
    if _SAFE_MODE and _flag("safe_log_redaction"):
        t = _redact_text(t, limit=2000)
    low = t.lower()
    if "no space left" in low or "errno 28" in low or "磁盘空间不足" in t:
        return "磁盘空间不足，无法完成下载/合并：请清理磁盘空间后重试"
    if ("sign in to confirm you" in low or "not a bot" in low
            or "confirm you're not a bot" in low or "confirm you are not a bot" in low):
        return "YouTube 临时人机验证未通过（已自动切换多种解析通道重试）：请先在本软件浏览器中打开该视频页停留几秒再重新播放，或更换电脑上游代理节点"
    if "unsupported url" in low:
        return "该页面暂不支持直接解析（等待媒体嗅探兜底或换用播放页）"
    if "http error 403" in low or "403 forbidden" in low:
        return "站点拒绝访问（403）：请确认浏览器已登录/有权限，并重新播放视频"
    if "http error 401" in low:
        return "需要登录（401）：请先在浏览器登录该站点"
    if "geo" in low and "restrict" in low:
        return "地区限制，当前代理出口不可播放该视频"
    if "drm" in low:
        return "受 DRM 版权保护，无法保存"
    if "timed out" in low or "timeout" in low:
        return "网络超时（检查电脑上游代理的节点或稍后重试）"
    if "tunnel connection failed" in low or "proxy" in low and "error" in low:
        return "外部网络代理连接失败（检查电脑上的上游代理是否已开启并连接）"
    # 取最后一条有意义的行
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.startswith("ERROR:") or "error" in ln.lower() or "失败" in ln:
            return ln[:180]
    return (lines[-1] if lines else "未知错误")[:180]


def _js_runtime_args():
    """v5.3.0：便携 runtime 的 JS 运行时（QuickJS-ng / Deno / Node）传给 yt-dlp。

    没有找到时返回 []，不影响任何既有参数组合（测试/旧运行环境行为不变）。
    """
    if _ytdlp_runtime is None:
        return []
    try:
        return _ytdlp_runtime.js_runtime_args(engine_dir=HERE)
    except Exception:
        return []


def _ytdlp_cmd(ytdlp, url, opts):
    if ytdlp and os.path.basename(ytdlp).lower().startswith("python"):
        return [ytdlp, "-m", "yt_dlp"]
    return [ytdlp]


def _is_bili_page_url(url):
    try:
        p = urllib.parse.urlparse(str(url or ""))
        h = (p.hostname or "").lower().rstrip(".")
        if not (h == "bilibili.com" or h.endswith(".bilibili.com") or h == "b23.tv"):
            return False
        if h == "b23.tv":
            return True
        path = p.path or ""
        return ("/video/" in path) or ("/bangumi/play/" in path) or ("/list/" in path)
    except Exception:
        return False


def _is_bili_host_url(url):
    """B站页面及官方媒体 CDN（bilivideo / hdslb 等）：国内直连，不应绕外网代理。"""
    try:
        h = (urllib.parse.urlparse(str(url or "")).hostname or "").lower().rstrip(".")
        if not h:
            return False
        if h in ("bilibili.com", "b23.tv", "bilivideo.com", "bilivideo.cn", "hdslb.com"):
            return True
        return any(h.endswith("." + d) for d in ("bilibili.com", "b23.tv", "bilivideo.com", "bilivideo.cn", "hdslb.com"))
    except Exception:
        return False


def _install_bili_backup_patch():
    """让 yt-dlp 的 B站提取器优先使用 playurl 返回的 backupUrl（官方高速 CDN 镜像）。
    实测默认 baseUrl 常落到很慢的 PCDN(mcdn/mountaintoys) 节点，而 backupUrl 里的
    upos / cn-*-bilivideo 节点快很多且带完整签名，可大幅缩短下载时间。只在本进程内生效。"""
    try:
        from yt_dlp.extractor.bilibili import BiliBiliIE
    except Exception:
        return False
    if getattr(BiliBiliIE, "_dy_backup_patched", False):
        return True
    orig = getattr(BiliBiliIE, "_download_playinfo", None)
    if not callable(orig):
        return False

    def _patched(self, *args, **kwargs):
        r = orig(self, *args, **kwargs)
        try:
            dash = (r or {}).get("dash") or {}
            def _host_rank(u):
                try:
                    pr = urllib.parse.urlparse(u)
                    host = (pr.hostname or "").lower()
                    path = pr.path or ""
                except Exception:
                    return 999
                if "/upgcxcode/" not in path or "mcdn" in host or host.startswith("xy"):
                    return 999
                if not (host.endswith(".bilivideo.com") or host.endswith(".bilivideo.cn") or ".bilivideo." in host):
                    return 999
                if host.startswith("upos-sz-mirrorcos"):
                    return 0
                if host.startswith("upos-sz-mirrorali"):
                    return 1
                if host.startswith("upos-sz-mirrorhwo"):
                    return 2
                if host.startswith("upos-sz-mirrorhw"):
                    return 3
                if host.startswith("upos-sz-estghw"):
                    return 4
                if host.startswith("cn-"):
                    return 5
                if host.startswith("upos-"):
                    return 6
                return 9

            for kind in ("video", "audio"):
                for item in dash.get(kind) or []:
                    bu = item.get("backupUrl") or item.get("backup_url") or []
                    ranked = sorted([u for u in bu if u], key=_host_rank)
                    pick = ranked[0] if ranked and _host_rank(ranked[0]) < 999 else ""
                    # 兼容按视频规格分别提供的 mirrorUrl 等备用地址
                    if not pick:
                        extra = []
                        for k2 in ("backupUrl", "backup_url", "mirrorUrl", "mirror_url"):
                            v2 = item.get(k2)
                            if isinstance(v2, list):
                                extra.extend([u for u in v2 if isinstance(u, str)])
                        ranked2 = sorted(extra, key=_host_rank)
                        if ranked2 and _host_rank(ranked2[0]) < 999:
                            pick = ranked2[0]
                    if pick:
                        item["baseUrl"] = pick
                        item["base_url"] = pick
            # 旧式 durl / 番剧等也尝试换成 backup_url
            for item in (r or {}).get("durl") or []:
                if isinstance(item, dict):
                    bu = item.get("backup_url") or item.get("backupUrl") or []
                    for u in bu:
                        try:
                            host = (urllib.parse.urlparse(u).hostname or "").lower()
                            path = urllib.parse.urlparse(u).path or ""
                        except Exception:
                            host, path = "", ""
                        if host.endswith(".bilivideo.com") and "/upgcxcode/" in path:
                            item["url"] = u
                            break
        except Exception:
            pass
        return r

    BiliBiliIE._download_playinfo = _patched
    BiliBiliIE._dy_backup_patched = True
    return True


def _run_bili_ytdlp(url, title_hint="", site="", referer="", user_agent="", ext_hint=".mp4", progress_key=""):
    """B站页面专用下载：yt-dlp 提取元数据（换高速 backupUrl）→ --load-info-json 下载合并。"""
    if _sanitize_active():
        referer = _sanitize_header_value(referer)
        user_agent = _sanitize_header_value(user_agent)
    ytdlp = _ytdlp_path()
    if not ytdlp:
        return None, "便携运行环境缺少 yt-dlp"
    if not _install_bili_backup_patch():
        return None, "B站加速组件不可用"
    try:
        import yt_dlp
    except Exception:
        return None, "便携运行环境缺少 yt_dlp"
    ffmpeg = _ffmpeg_path()
    jar = _write_cookie_jar()
    out_dir = OUT
    os.makedirs(out_dir, exist_ok=True)
    selector = _format_selector_env(bool(ffmpeg), hls=False)
    opts = {
        "quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True,
        "format": selector, "outtmpl": {"default": _ytdlp_outtmpl_env()},
        "paths": {"home": out_dir}, "socket_timeout": 30,
        "retries": 2 if _SAFE_MODE else 4, "cachedir": False,
        "proxy": "",
    }
    # B站客户端本来就是普通国内联网：下载也不走上游代理，避免外网节点触发地区/风控限制
    if jar:
        opts["cookiefile"] = jar
    if referer:
        opts["referer"] = referer
    hdrs = {"User-Agent": user_agent or _BILI_UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    if referer:
        hdrs["Referer"] = referer
    opts["http_headers"] = hdrs
    info_json = ""
    pre_confirmed = False
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        if not isinstance(info, dict) or info.get("_type") == "playlist":
            return None, "B站解析结果异常"
        _est_size = _info_total_bytes(info)
        if _est_size and _download_confirm is not None and _download_confirm.needs_confirm(_est_size):
            _allow_large, _why_large = _download_confirm.request_confirmation(
                _est_size, title=str(info.get("title") or title_hint or "B站视频")[:160],
                site=site or "哔哩哔哩", kind="bili")
            if not _allow_large:
                return None, _download_confirm.declined_message(_est_size, _why_large)
            pre_confirmed = True
        rf = info.get("requested_formats") or []
        combo = "+".join(str(f.get("format_id")) for f in rf if f.get("format_id"))
        if not combo:
            combo = str(info.get("format_id") or "")
        info_json = os.path.join(ROOT, "bili_info_%d_%d.json" % (os.getpid(), int(time.time() * 1000)))
        with open(info_json, "w", encoding="utf-8") as fh:
            json.dump(info, fh, ensure_ascii=False)
    except Exception as e:
        err = str(e)
        if info_json and os.path.isfile(info_json):
            try:
                os.remove(info_json)
            except Exception:
                pass
        low = err.lower()
        if "login" in low or "premium" in low or "大会员" in err:
            return None, err
        # 提取失败：返回 None 让上层走通用 yt-dlp 再试一次
        return None, "B站快速解析失败：" + err[:120]
    _dl_p = _dl_params()
    _retry_n = max(1, int(_dl_p["dl_retry_count"]))
    args = _ytdlp_cmd(ytdlp, url, {}) + [
        "--newline", "--no-colors", "--no-warnings", "--encoding", "utf-8",
        "--windows-filenames", "--socket-timeout", str(_dl_p["dl_socket_timeout"]),
        "--retries", "2" if _SAFE_MODE else str(_retry_n),
        "--proxy", "",
        "--fragment-retries", str(min(4, _retry_n)) if _SAFE_MODE else str(_retry_n),
        "--concurrent-fragments", _frag_concurrency_arg(),
        "-P", out_dir, "-o", _ytdlp_outtmpl_env(),
        "--merge-output-format", "mp4",
        "--print", "before_dl:__DY_SIZE__:%(filesize,filesize_approx)s",
        "--print", "after_move:FILE:%(filepath)s",
    ]
    if _SAFE_MODE:
        args += ["--sleep-requests", "0.5"]
        if _flag("safe_limit_rate"):
            args += ["--limit-rate", SAFE_YTDLP_LIMIT_RATE]
    elif _flag("metadata_sidecar"):
        args += ["--write-info-json", "--write-thumbnail"]
    args += _extra_ytdlp_args(ffmpeg)
    args += _js_runtime_args()
    # 第二次调用 yt-dlp 走 --load-info-json，Cookie / UA / Referer 不会从 info 自动恢复；
    # 不补这些参数会导致登录后的 1080P+/大会员流在真正下载时被 CDN 403。
    if jar:
        args += ["--cookies", jar]
    args += ["--user-agent", user_agent or _BILI_UA]
    if referer:
        args += ["--referer", referer]
    if combo:
        args += ["-f", combo]
    if ffmpeg:
        args += ["--ffmpeg-location", ffmpeg]
    args += ["--load-info-json", info_json]
    before = set(os.listdir(out_dir))
    try:
        proc = _popen_tracked(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                              env=_strip_proxy_env(os.environ))
    except Exception as e:
        try:
            if info_json and os.path.isfile(info_json):
                os.remove(info_json)
        except Exception:
            pass
        _cleanup_partial_files(out_dir, before)
        return None, _humanize_error("worker-error: " + repr(e)[:160])
    lines = []
    filepath = ""
    last_progress_log = 0.0
    timed_out = {"v": False}
    confirm_stop = threading.Event()
    confirm_cancel = _AnyEvent(_job_cancel_event(getattr(_CURRENT_JOB, "key", "") or ""), confirm_stop)
    job_key_to = getattr(_CURRENT_JOB, "key", "") or ""

    def _kill_on_timeout():
        # 暂停期间不计入 20 分钟超时，恢复后继续计时
        if _is_paused_key(job_key_to) and not confirm_stop.is_set():
            t2 = threading.Timer(30.0, _kill_on_timeout)
            t2.daemon = True
            t2.start()
            return
        timed_out["v"] = True
        confirm_stop.set()
        _kill_proc_tree(proc)

    timer = threading.Timer(1200.0, _kill_on_timeout)
    timer.daemon = True
    timer.start()
    rc = -1
    large_state = {"checked": bool(pre_confirmed), "preconfirmed": bool(pre_confirmed)}
    try:
        for line in proc.stdout:
            _check_cancel()
            line = line.rstrip("\r\n")
            if not line:
                continue
            if line.startswith("__DY_SIZE__:"):
                _ok_large, _dmsg = _maybe_confirm_ytdlp_line(
                    proc, line, large_state, title=title_hint, site=site or "哔哩哔哩", kind="bili",
                    cancel_event=confirm_cancel)
                if not _ok_large:
                    lines.append("__DY_LARGE_DECLINED__:" + _dmsg)
                    _kill_proc_tree(proc)
                    _check_cancel()
                    break
                continue
            _ok_large, _dmsg = _maybe_confirm_ytdlp_line(
                proc, line, large_state, title=title_hint, site=site or "哔哩哔哩", kind="bili",
                cancel_event=confirm_cancel)
            if not _ok_large:
                lines.append("__DY_LARGE_DECLINED__:" + _dmsg)
                _kill_proc_tree(proc)
                _check_cancel()
                break
            lines.append(line)
            if len(lines) > 80:
                lines = lines[-80:]
            if line.startswith("FILE:"):
                filepath = line[5:].strip()
                if filepath and not os.path.isabs(filepath):
                    filepath = os.path.join(out_dir, filepath)
            elif progress_key and time.time() - last_progress_log > 15:
                m = re.search(r"\[download\]\s+([\d.]+)%", line)
                if m:
                    last_progress_log = time.time()
                    _event("browser-progress", key=progress_key, percent=float(m.group(1)),
                           site=site, title=title_hint[:60])
        rc = proc.wait()
    except Exception as e:
        lines.append("worker-error: " + repr(e)[:160])
        _kill_proc_tree(proc)
        rc = -1
    finally:
        timer.cancel()
        try:
            if info_json and os.path.isfile(info_json):
                os.remove(info_json)
        except Exception:
            pass
    if timed_out["v"]:
        _cleanup_partial_files(out_dir, before)
        return None, "下载超时（超过 20 分钟）"
    _declined = next((l[len("__DY_LARGE_DECLINED__:"):] for l in lines
                      if l.startswith("__DY_LARGE_DECLINED__:")), "")
    if _declined:
        _cleanup_partial_files(out_dir, before)
        return None, _declined.strip()
    if rc == 0 and filepath and os.path.isfile(filepath) and os.path.getsize(filepath) >= _min_media_bytes_for_path(filepath):
        return filepath, ""
    if rc == 0:
        cands = []
        for n in set(os.listdir(out_dir)) - before:
            fp = os.path.join(out_dir, n)
            if os.path.isfile(fp) and os.path.getsize(fp) > 30 * 1024 and os.path.splitext(n)[1].lower() in (".mp4", ".mkv", ".webm"):
                cands.append(fp)
        if cands:
            return max(cands, key=lambda x: os.path.getmtime(x)), ""
    err = _humanize_error("\n".join(lines[-20:]))
    _cleanup_partial_files(out_dir, before)
    return None, err


def _proxy_allowed(url, media=False):
    """按显式代理模式判断该 URL 是否应走上游；本机/内网永远直连。

    D1：代理决策唯一来源是 proxy_policy.should_use_upstream；本函数不再自带域名表。
    media=True 表示页面探测/媒体快速通道（B站官方域名始终直连，见 proxy_policy 注释）。
    """
    if not url:
        return PROXY_MODE != "direct"
    if _proxy_policy is not None:
        try:
            return bool(_proxy_policy.should_use_upstream(
                url=url, mode=PROXY_MODE, media=bool(media)))
        except TypeError:
            # 兼容旧版 proxy_policy（无 media 关键字）
            try:
                return bool(_proxy_policy.should_use_upstream(url=url, mode=PROXY_MODE))
            except Exception:
                pass
        except Exception:
            pass
    if PROXY_MODE == "direct":
        return False
    try:
        h = (urllib.parse.urlparse(str(url or "")).hostname or "").lower()
    except Exception:
        return False
    if not h or h in ("localhost", "::1") or h.startswith("127."):
        return False
    if media and h.endswith((".bilibili.com", ".bilivideo.com", ".bilivideo.cn", ".hdslb.com",
                             ".biliapi.com", ".biliapi.net")) or (media and h in (
            "bilibili.com", "b23.tv", "bilivideo.com", "bilivideo.cn", "hdslb.com",
            "biliapi.com", "biliapi.net")):
        return False
    if PROXY_MODE == "upstream":
        return True
    return not h.endswith(".cn")


def _proxy_for_request(url=""):
    """按显式代理模式返回请求上游：smart 国内直连/海外与未知走上游；upstream 全局走上游；direct 全部直连。
    安全模式仍保留 B站页面/接口直连，避免代理节点触发地区风控。"""
    if not UPSTREAM or PROXY_MODE == "direct":
        return ""
    if not _proxy_allowed(url):
        return ""
    if _SAFE_MODE and (_is_bili_page_url(url) or _is_bili_host_url(url)):
        return ""
    return UPSTREAM


def _proxy_for_media_url(url=""):
    """直链/流媒体下载的代理策略（只调 proxy_policy，不再各自写 B站 if）。

    A3 方案 B：B站官方 CDN 在媒体/探测快速通道始终直连（刻意避免节点风控）；
    其余主机按显式代理模式分流。普通链接下载（_proxy_for_request / app_core）不受影响。
    """
    if not UPSTREAM or PROXY_MODE == "direct":
        return ""
    if not _proxy_allowed(url, media=True):
        return ""
    return UPSTREAM


def _kill_proc_tree(proc):
    """结束子进程及其子进程（yt-dlp 会再拉起 ffmpeg；只杀父进程可能留下 ffmpeg 卡住管道）。"""
    if proc is None:
        return
    pid = getattr(proc, "pid", None)
    try:
        if proc.poll() is not None:
            return
    except Exception:
        pass
    try:
        import psutil
        p = psutil.Process(int(pid))
        kids = p.children(recursive=True)
        for c in kids:
            try:
                c.kill()
            except Exception:
                pass
        try:
            p.kill()
        except Exception:
            pass
        try:
            psutil.wait_procs(kids + [p], timeout=3)
        except Exception:
            pass
        return
    except Exception:
        pass
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


_YTDLP_INTERMEDIATE_RE = re.compile(
    r"(?:\.[fF](?:(?=[a-z0-9-]*\d)[a-z0-9-]{1,24}|best|bestvideo|bestaudio|audio|video)"
    r"|-frag\d+)\.(?:mp4|m4a|webm|mkv|flv|ts|m4v|mov|aac|ogg|opus|mp3)$",
    re.I)


def _is_partial_download_name(low):
    if low.endswith((".part", ".ytdl", ".tmp")):
        return True
    if ".temp." in low or ".part-frag" in low:
        return True
    return bool(_YTDLP_INTERMEDIATE_RE.search(low))


def _cleanup_partial_files(out_dir, before):
    """删除本次任务新产生的临时/分片文件（超时/失败时调用），保留已有文件与最终成品。"""
    for attempt in range(3):
        left = 0
        try:
            for name in os.listdir(out_dir):
                if name in before or not _is_partial_download_name(name.lower()):
                    continue
                try:
                    os.remove(os.path.join(out_dir, name))
                except Exception:
                    left += 1
        except Exception:
            return
        if left == 0:
            return
        time.sleep(0.15)


def _is_youtube_url(url):
    try:
        h = (urllib.parse.urlparse(str(url or "")).hostname or "").lower().rstrip(".")
    except Exception:
        return False
    return (h == "youtu.be" or h == "youtube.com" or h.endswith(".youtube.com")
            or h == "youtube-nocookie.com" or h.endswith(".youtube-nocookie.com"))


def _is_youtube_bot_error(text):
    low = str(text or "").lower()
    return ("sign in to confirm" in low or "not a bot" in low
            or "confirm you're not a bot" in low or "confirm you are not a bot" in low)


def _youtube_fallback_arg_sets(url):
    """YouTube 出现“Sign in to confirm you're not a bot”时的自动重试参数组：
    依次切换 TV/网页/移动客户端，避免默认客户端被 YouTube 风控后直接失败。
    只在首次调用报人机验证时触发，普通视频和 B 站路径完全不受影响。"""
    if not _is_youtube_url(url):
        return []
    return [
        ["--extractor-args", "youtube:player_client=tv,web_safari,android_vr,ios"],
        ["--extractor-args", "youtube:player_client=web_embedded,mweb,ios;player_skip=webpage"],
    ]


def _info_total_bytes(info):
    """估算 B站/yt-dlp info 的总字节数（分离音视频时求和）；未知返回 0。"""
    try:
        rf = info.get("requested_formats") or []
        if rf:
            total = 0
            for f in rf:
                sz = f.get("filesize") or f.get("filesize_approx") or 0
                if not sz:
                    return 0
                total += int(sz)
            return total
        sz = info.get("filesize") or info.get("filesize_approx") or 0
        return int(sz) if sz else 0
    except Exception:
        return 0


def _maybe_confirm_ytdlp_line(proc, line, state, title="", site="", kind="ytdlp", cancel_event=None):
    """解析 yt-dlp 输出行里的文件大小；超过阈值时挂起进程并询问用户。
    返回 (allowed, declined_msg)。state 为 dict；同一文件只询问一次，新条目的 before_dl 标记会重新评估。"""
    if _download_confirm is None:
        return True, ""
    if state.get("preconfirmed"):
        return True, ""
    if str(line or "").startswith("__DY_SIZE__:"):
        state["checked"] = False  # 新条目/新 before_dl 钩子：每个文件单独询问
    if state.get("checked"):
        return True, ""
    size = _download_confirm.parse_ytdlp_total(line)
    if not size or not _download_confirm.needs_confirm(size):
        return True, ""
    state["checked"] = True
    allow, why = _download_confirm.maybe_pause_and_confirm(
        proc, size, title=title, site=site, kind=kind, cancel_event=cancel_event)
    if not allow:
        return False, _download_confirm.declined_message(size, why)
    return True, ""


def _run_ytdlp_once(args, out_dir, site="", title_hint="", progress_key=""):
    """执行一次 yt-dlp 子进程并返回 (rc, filepath, timed_out, lines)。"""
    _check_cancel()
    proc = _popen_tracked(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                          env=_strip_proxy_env(os.environ))
    lines = []
    filepath = ""
    last_progress_log = 0.0
    timed_out = {"v": False}
    rc = -1
    large_state = {"checked": False}
    confirm_stop = threading.Event()
    confirm_cancel = _AnyEvent(_job_cancel_event(getattr(_CURRENT_JOB, "key", "") or ""), confirm_stop)
    job_key_to = getattr(_CURRENT_JOB, "key", "") or ""

    def _kill_on_timeout():
        # 暂停期间不计入 20 分钟超时，恢复后继续计时
        if _is_paused_key(job_key_to) and not confirm_stop.is_set():
            t2 = threading.Timer(30.0, _kill_on_timeout)
            t2.daemon = True
            t2.start()
            return
        timed_out["v"] = True
        confirm_stop.set()
        _kill_proc_tree(proc)

    timer = threading.Timer(1200.0, _kill_on_timeout)
    timer.daemon = True
    timer.start()
    try:
        for line in proc.stdout:
            _check_cancel()
            line = line.rstrip("\r\n")
            if not line:
                continue
            if line.startswith("__DY_SIZE__:"):
                _ok_large, _dmsg = _maybe_confirm_ytdlp_line(
                    proc, line, large_state, title=title_hint, site=site, kind="ytdlp",
                    cancel_event=confirm_cancel)
                if not _ok_large:
                    lines.append("__DY_LARGE_DECLINED__:" + _dmsg)
                    _kill_proc_tree(proc)
                    _check_cancel()
                    break
                continue
            _ok_large, _dmsg = _maybe_confirm_ytdlp_line(
                proc, line, large_state, title=title_hint, site=site, kind="ytdlp",
                cancel_event=confirm_cancel)
            if not _ok_large:
                lines.append("__DY_LARGE_DECLINED__:" + _dmsg)
                _kill_proc_tree(proc)
                _check_cancel()
                break
            lines.append(line)
            if len(lines) > 80:
                lines = lines[-80:]
            if line.startswith("FILE:"):
                filepath = line[5:].strip()
                if filepath and not os.path.isabs(filepath):
                    filepath = os.path.join(out_dir, filepath)
            elif progress_key and time.time() - last_progress_log > 15:
                m = re.search(r"\[download\]\s+([\d.]+)%", line)
                if m:
                    last_progress_log = time.time()
                    _event("browser-progress", key=progress_key, percent=float(m.group(1)),
                           site=site, title=title_hint[:60])
        rc = proc.wait()
    except Exception as e:
        lines.append("worker-error: " + repr(e)[:160])
        _kill_proc_tree(proc)
        rc = -1
    finally:
        timer.cancel()
    return rc, filepath, timed_out["v"], lines


_M3U8_GLOBAL_TAGS = ("#EXTM3U", "#EXT-X-VERSION", "#EXT-X-TARGETDURATION", "#EXT-X-MEDIA-SEQUENCE",
                     "#EXT-X-PLAYLIST-TYPE", "#EXT-X-INDEPENDENT-SEGMENTS", "#EXT-X-START",
                     "#EXT-X-DISCONTINUITY-SEQUENCE", "#EXT-X-ENDLIST", "#EXT-X-ALLOW-CACHE",
                     "#EXT-X-I-FRAMES-ONLY", "#EXT-X-SERVER-CONTROL", "#EXT-X-PART-INF")
_M3U8_URI_ATTR_RE = re.compile(r'URI="([^"]+)"')


def _ad_keywords():
    """HLS 广告分片 URL 关键词：内置默认 + DY_AD_FILTER_KEYWORDS 追加（全部小写匹配）；高级功能关闭时不追加。"""
    out = ["/ad/", "/ads/", "/advert", "preroll", "midroll", "postroll", "doubleclick",
           "googleads", "adservice", "adserver", "/commercial"]
    raw = (os.environ.get("DY_AD_FILTER_KEYWORDS") or "") if _flag("advanced_features") else ""
    for p in re.split(r"[,;\n]+", raw):
        p = p.strip()
        if p and p not in out:
            out.append(p)
    return out


def _abs_media_uri(uri, base_url):
    u = str(uri or "").strip()
    if not u or "://" in u or u.startswith(("data:", "skd:")):
        return u
    if not base_url:
        return u
    try:
        return urllib.parse.urljoin(base_url, u)
    except Exception:
        return u


def _is_m3u8_state_tag(tag):
    """广告段剔除时仍要保留的 HLS 状态标签：加密密钥与初始化分片（EXT-X-MAP）。
    若广告边界恰逢 key 轮换或 MAP 切换，保留它们，避免后续正片用错密钥/初始化段。"""
    up = str(tag or "").strip().upper()
    return up.startswith("#EXT-X-KEY") or up.startswith("#EXT-X-MAP")


def _filter_m3u8_ads(text, base_url="", keywords=None):
    """过滤 HLS 媒体清单里的广告分片（借鉴 N_m3u8DL-RE 广告过滤思路，代码重写）：
    · #EXT-X-CUE-OUT … #EXT-X-CUE-IN 之间的分片视为广告段剔除；
    · 分片 URL（补全为绝对地址后）命中广告关键词的剔除；
    · 保留分片的 URI 与 URI="..." 属性改写为绝对地址，便于保存成临时清单交给 yt-dlp；
    · 广告分片前挂着的 #EXT-X-KEY / #EXT-X-MAP 不随广告丢弃（状态机保留），避免影响后续正片。
    返回 (new_text, removed_count)；不是媒体清单或没命中广告且无需改址时原样返回 (text, 0)。"""
    text = str(text or "").lstrip("\ufeff")
    if not text or "#EXTM3U" not in text or "#EXT-X-STREAM-INF" in text:
        return text, 0
    kws = [str(k).strip().lower() for k in (keywords if keywords is not None else _ad_keywords()) if str(k).strip()]
    out = []
    pending = []
    in_ad = False
    removed = 0
    changed = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            up = line.upper()
            if up.startswith("#EXT-X-CUE-OUT-CONT"):
                continue   # 广告段进度标记：广告分片剔除后已无意义，不输出
            if up.startswith("#EXT-X-CUE-OUT"):
                in_ad = True
                continue
            if up.startswith("#EXT-X-CUE-IN"):
                in_ad = False
                # 广告段与正片之间的 DISCONTINUITY 在剪掉广告后不再需要，连同其它广告段标签一起丢弃
                pending = [t for t in pending if not t.upper().startswith("#EXT-X-DISCONTINUITY")]
                continue
            if any(up == g or up.startswith(g + ":") for g in _M3U8_GLOBAL_TAGS):
                out.append(line)
                continue
            pending.append(line)
            continue
        absu = _abs_media_uri(line, base_url)
        low = absu.lower()
        is_ad = in_ad or any(k in low for k in kws)
        if is_ad:
            removed += 1
            # 只清掉分片自身的标签（EXTINF/DATERANGE/DISCONTINUITY 等）；KEY/MAP 属于跨分片状态，保留
            pending = [t for t in pending if _is_m3u8_state_tag(t)]
            continue
        for tag in pending:
            nt = _M3U8_URI_ATTR_RE.sub(
                lambda m: 'URI="%s"' % _abs_media_uri(m.group(1), base_url), tag)
            if nt != tag:
                changed = True
            out.append(nt)
        pending = []
        if absu != line:
            changed = True
        out.append(absu)
    for tag in pending:
        out.append(tag)
    if removed == 0 and not changed:
        return text, 0
    return "\n".join(out) + "\n", removed


def _path_to_file_url(path):
    try:
        p = os.path.abspath(str(path)).replace("\\", "/")
        if not p.startswith("/"):
            p = "/" + p
        return "file://" + urllib.parse.quote(p, safe="/:._-~")
    except Exception:
        return "file:///" + str(path).replace("\\", "/").lstrip("/")


def _ad_filtered_playlist(url, hdr=None, proxy="", timeout=8.0):
    """抓取 HLS 媒体清单并过滤广告分片；剔除了至少 1 个广告分片时把过滤后的绝对地址清单写到 ROOT 临时文件并返回路径，否则返回 ''。"""
    try:
        text = _http_get_text(url, hdr or {}, proxy=proxy, timeout=timeout, max_bytes=4 * 1024 * 1024)
        if not text or "#EXTM3U" not in text or "#EXT-X-STREAM-INF" in text:
            return ""
        new_text, removed = _filter_m3u8_ads(text, base_url=url)
        if removed <= 0:
            return ""
        os.makedirs(ROOT, exist_ok=True)
        path = os.path.join(ROOT, "adfree_%s_%d.m3u8" % (hashlib_sha1(url), os.getpid()))
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(new_text)
        _log({"t": _now_t(), "event": "hls-ad-filtered", "url": _redact_url(url), "removed": removed})
        return path
    except Exception:
        return ""


def _run_ytdlp(url, title_hint="", site="", referer="", user_agent="", extra_kind="page", ext_hint=".mp4", progress_key="",
               site_id="", out_base="", stream_headers=None):
    is_bili = _is_bili_page_url(url)
    if extra_kind == "page" and is_bili:
        err = ""
        try:
            fp, err = _run_bili_ytdlp(url, title_hint=title_hint, site=site, referer=referer,
                                      user_agent=user_agent, ext_hint=ext_hint, progress_key=progress_key)
        except Exception as e:
            _log({"t": _now_t(), "event": "worker-error",
                  "err": "bili fast path failed, fallback to generic yt-dlp: " + repr(e)[:160]})
            fp = None
        if fp:
            _pp_files = _apply_postprocess(fp, info={"webpage_url": url, "title": title_hint or ""})
            return (_pp_files[0] if _pp_files else fp), ""
        if err and any(tag in err for tag in ("用户取消下载", "等待用户确认", "已取消下载", "磁盘空间不足")):
            return None, err
    ytdlp = _ytdlp_path()
    if not ytdlp:
        return None, "便携运行环境缺少 yt-dlp"
    ffmpeg = _ffmpeg_path()
    jar = _write_cookie_jar()
    auth_args, auth_tmp = _auth_ytdlp_args(url)
    out_dir = OUT
    os.makedirs(out_dir, exist_ok=True)
    selector = _format_selector_env(bool(ffmpeg), hls=(extra_kind == "hls"))
    if _sanitize_active():
        referer = _sanitize_header_value(referer)
        user_agent = _sanitize_header_value(user_agent)
    _dl_p = _dl_params()
    _retry_n = max(1, int(_dl_p["dl_retry_count"]))
    retries = "2" if _SAFE_MODE else str(_retry_n)
    frag_retries = str(min(4, _retry_n)) if _SAFE_MODE else str(_retry_n)
    # 分片并发（功能启发自 N_m3u8DL-RE / 猫抓的功能方向，非代码出处、代码独立编写）：普通模式默认 6 路（可调），安全模式固定 1 路；开关关闭统一 1 路
    frag_parallel = _frag_concurrency_arg()
    # 安全模式：B站页面兜底也始终直连，不走外网代理；普通模式：有上游代理时允许代理兜底。
    # HLS/DASH 直链与直链下载走同一套媒体代理策略：B站官方 CDN 始终直连（普通模式也不绕外网节点）。
    use_proxy = _proxy_for_media_url(url) if extra_kind == "hls" else _proxy_for_request(url)
    # HLS 广告分片过滤（v4.0.0）：先抓媒体清单剔除广告段，过滤后的本地清单交给 yt-dlp；失败自动回退原始地址
    ad_free_path = ""
    target_url = url
    if extra_kind == "hls" and _flag("hls_ad_filter"):
        try:
            _ad_hdr = {"referer": referer, "user_agent": user_agent}
            if _sanitize_active():
                _ad_hdr = _sanitize_headers(_ad_hdr)
            ad_free_path = _ad_filtered_playlist(url, _ad_hdr, proxy=use_proxy) or ""
            if ad_free_path:
                target_url = _path_to_file_url(ad_free_path)
        except Exception:
            ad_free_path = ""
            target_url = url

    def _build_args(for_url, use_file_urls=False):
        _out_tmpl = _ytdlp_outtmpl_env()
        if out_base:
            _ob = str(out_base).replace("\r", "").replace("\n", "").replace("%", "%%").strip(" .")
            if _ob:
                _out_tmpl = _ob + ".%(ext)s"
        a = _ytdlp_cmd(ytdlp, for_url, {}) + [
            "--no-playlist", "--newline", "--no-colors", "--no-warnings", "--encoding", "utf-8",
            "--windows-filenames", "--socket-timeout", str(_dl_p["dl_socket_timeout"]),
            "--retries", retries,
            "--fragment-retries", frag_retries,
            "--concurrent-fragments", frag_parallel,
            "-P", out_dir, "-o", _out_tmpl,
            "-f", selector, "--merge-output-format", "mp4",
            "--print", "before_dl:__DY_SIZE__:%(filesize,filesize_approx)s",
            "--print", "after_move:FILE:%(filepath)s",
        ]
        if extra_kind == "hls" and _flag("hls_strict_fragments"):
            # VOD HLS：缺片不再静默跳过，交给回退/内置修复流程，避免生成残缺视频却报成功
            a.append("--abort-on-unavailable-fragments")
        if stream_headers:
            for _tok in stream_headers:
                _v = str(_tok).replace("\r", "").replace("\n", "")
                if _sanitize_active() and _v not in ("--user-agent", "--referer", "--add-header"):
                    _v = _sanitize_header_value(_v)
                a.append(_v)
        if use_file_urls:
            a += ["--enable-file-urls"]
        if ffmpeg:
            a += ["--ffmpeg-location", ffmpeg]
        if use_proxy:
            try:
                import proxy_transport
                _eff_proxy = proxy_transport.subprocess_proxy_url(use_proxy)
            except ValueError as _pe:
                return None, "代理配置无效：%s" % (_pe,)
            a += ["--proxy", _eff_proxy]
        else:
            # 显式空值：忽略 Windows 系统代理/环境代理，确保 B站直连与按策略的直连不被系统代理接管
            a += ["--proxy", ""]
        if _SAFE_MODE:
            a += ["--sleep-requests", "0.5"]
        elif _flag("metadata_sidecar"):
            # 普通模式：顺带保存视频元数据与封面
            a += ["--write-info-json", "--write-thumbnail"]
        # v5.1.0：全局限速（普通模式自定义 / 安全模式 1MB/s 取更严格值），yt-dlp 子进程同样受限
        _rate_kb = _rate_limit_kb_now()
        if _rate_kb > 0 and _dl_limits is not None:
            a += _dl_limits.ytdlp_rate_args(_rate_kb)
        elif _SAFE_MODE and _flag("safe_limit_rate"):
            a += ["--limit-rate", SAFE_YTDLP_LIMIT_RATE]
        a += _extra_ytdlp_args(ffmpeg)
        a += _js_runtime_args()
        _sh = list(stream_headers or [])
        if auth_args:
            # 账号配置（Cookie 文件 + 自定义请求头 + UA）优先于浏览器临时 Cookie
            a += list(auth_args)
        elif jar:
            a += ["--cookies", jar]
        if user_agent and "--user-agent" not in _sh:
            a += ["--user-agent", user_agent]
        _ad = _site_adapter_for(url=url, site_id=site_id, site=site)
        ref = referer
        if not ref and _ad:
            ref = str(_ad.get("referer") or "")
        if ref and "--referer" not in _sh:
            a += ["--referer", ref]
        # 直链 HLS/DASH 的流媒体请求补本站 Origin（很多 CDN 校验 Origin；普通页面任务交给 yt-dlp 提取器自行处理）
        _has_origin_hdr = any(str(t).startswith("Origin:") for t in _sh)
        if extra_kind != "page" and _ad and _ad.get("origin") and not _has_origin_hdr:
            _origin = _sanitize_header_value(_ad["origin"]) if _sanitize_active() else str(_ad["origin"])
            if _origin:
                a += ["--add-header", "Origin:%s" % _origin]
        return a

    before = set(os.listdir(out_dir))
    last_lines = []
    try:
        phases = [True, False] if ad_free_path else [True]
        for phase in phases:
            if phase is False:
                # 过滤后的本地清单下载失败：回退到原始地址重试一次，并在日志里注明
                _log({"t": _now_t(), "event": "hls-ad-filter-fallback", "key": progress_key,
                      "title": title_hint[:60], "why": "过滤后清单下载失败，已回退原始地址"})
                _cleanup_partial_files(out_dir, before)
                before = set(os.listdir(out_dir))
            cur_url = target_url if phase else url
            base_args = _build_args(cur_url, use_file_urls=(phase is True and bool(ad_free_path)))
            attempts = [None] + _youtube_fallback_arg_sets(url)
            for attempt_i, extra_args in enumerate(attempts):
                if attempt_i > 0:
                    if progress_key:
                        _event("browser-progress", key=progress_key, site=site, title=title_hint[:60],
                               msg="YouTube 检测到人机验证，自动切换解析通道重试（第 %d 次）" % attempt_i)
                    _log({"t": _now_t(), "event": "ytdlp-youtube-retry", "key": progress_key,
                          "title": title_hint[:60], "attempt": attempt_i,
                          "args": " ".join(extra_args or [])[:160]})
                args = base_args + list(extra_args or []) + [cur_url]
                rc, filepath, timed_out, lines = _run_ytdlp_once(
                    args, out_dir, site=site, title_hint=title_hint, progress_key=progress_key)
                last_lines = lines[-80:] if not last_lines else (last_lines + lines)[-80:]
                if timed_out:
                    _cleanup_partial_files(out_dir, before)
                    return None, "下载超时（超过 20 分钟）"
                _declined = next((l[len("__DY_LARGE_DECLINED__:"):] for l in lines
                                  if l.startswith("__DY_LARGE_DECLINED__:")), "")
                if _declined:
                    _cleanup_partial_files(out_dir, before)
                    return None, _declined.strip()
                if rc == 0 and filepath and os.path.isfile(filepath) and os.path.getsize(filepath) >= _min_media_bytes_for_path(filepath):
                    _pp_files = _apply_postprocess(filepath, info={"webpage_url": url, "title": title_hint or ""})
                    return (_pp_files[0] if _pp_files else filepath), ""
                # 有时 after_move 没打印（旧版模板差异）：找新增文件
                if rc == 0:
                    cands = []
                    for n in set(os.listdir(out_dir)) - before:
                        fp = os.path.join(out_dir, n)
                        if os.path.isfile(fp) and os.path.getsize(fp) > 30 * 1024 and os.path.splitext(n)[1].lower() in (".mp4", ".mkv", ".webm"):
                            cands.append(fp)
                    if cands:
                        _best = max(cands, key=lambda x: os.path.getmtime(x))
                        _pp_files = _apply_postprocess(_best, info={"webpage_url": url, "title": title_hint or ""})
                        return (_pp_files[0] if _pp_files else _best), ""
                recent_text = "\n".join(lines[-20:])
                can_retry = attempt_i < len(attempts) - 1 and _is_youtube_bot_error(recent_text)
                _cleanup_partial_files(out_dir, before)
                if can_retry:
                    continue
                break  # 当前地址这一轮失败：有过滤清单时进入回退阶段，否则结束
        err = _humanize_error("\n".join(last_lines[-20:]))
        return None, err
    finally:
        try:
            if ad_free_path and os.path.exists(ad_free_path):
                os.remove(ad_free_path)
        except Exception:
            pass
        _cleanup_auth_temp(auth_tmp)

def _min_media_bytes_for_path(path):
    e = os.path.splitext(str(path or ""))[1].lower()
    if e in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif"):
        return 1024
    if e in (".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac", ".opus"):
        return 8 * 1024
    return 30 * 1024


def _repair_file(path, ext=""):
    """某些下载结果虽然完整但扩展名不规范；体积够大且 head 正常就直接接受。
    图片/音频站（图集、播客/音乐直链）允许比视频更小的文件，避免几百 KB 以下的合法图片被误判失败。"""
    try:
        if not path or not os.path.isfile(path):
            return False
        e = str(ext or os.path.splitext(str(path))[1] or "").lower()
        if e and not e.startswith("."):
            e = "." + e
        if e in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif"):
            min_size = 1024
        elif e in (".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac", ".opus"):
            min_size = 8 * 1024
        else:
            min_size = 30 * 1024
        if os.path.getsize(path) < min_size:
            return False
        return True
    except Exception:
        return False


# ======================================================================
# 直播流录制（HLS / DASH / FLV / 支持解析的直播页；默认不限时，可设上限）
#   · 与普通视频分开在后台线程录制，不阻塞其他保存任务
#   · 先用 TS 落盘（断流/强停也能播放），结束后无转码封装为 MP4，失败则保留 TS
# ======================================================================
def _decode_http_body(raw, headers=None):
    """按 Content-Encoding 解压 gzip/deflate；避免把压缩字节交给 HLS/JSON 解析器。"""
    if not raw or headers is None:
        return raw or b""
    try:
        ce = str(headers.get("Content-Encoding") or "").lower().strip()
    except Exception:
        ce = ""
    if not ce or ce == "identity" or "br" in ce:
        return raw
    if "gzip" in ce or "x-gzip" in ce:
        try:
            return gzip.decompress(raw)
        except Exception:
            try:
                d = zlib.decompressobj(16 + zlib.MAX_WBITS)
                return d.decompress(raw) + d.flush()
            except Exception:
                return raw
    if "deflate" in ce:
        try:
            return zlib.decompress(raw)
        except Exception:
            try:
                return zlib.decompress(raw, -zlib.MAX_WBITS)
            except Exception:
                return raw
    return raw


def _http_get_text(url, hdr=None, proxy="", timeout=6.0, max_bytes=300000):
    import proxy_transport
    opener = proxy_transport.build_opener(
        proxy,
        handlers=[
            _SafeRedirectHandler(),
            urllib.request.HTTPSHandler(context=_ssl_context()),
        ],
    )
    h = hdr or {}
    if _sanitize_active():
        h = _sanitize_headers(h)
    ua = h.get("user_agent") or h.get("User-Agent") or (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
    req_h = {"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}
    ref = h.get("referer") or h.get("Referer") or ""
    if ref:
        req_h["Referer"] = ref
    org = h.get("origin") or h.get("Origin") or ""
    if org:
        req_h["Origin"] = org
    ck = h.get("cookie") or h.get("Cookie") or ""
    if ck:
        req_h["Cookie"] = ck
    if _sanitize_active():
        req_h = {k: _sanitize_header_value(v) for k, v in req_h.items()}
    req = urllib.request.Request(url, headers=req_h)
    with opener.open(req, timeout=timeout) as r:
        data = _decode_http_body(r.read(max_bytes), r.headers)
        cs = r.headers.get_content_charset() or "utf-8"
    return data.decode(cs, "replace")


def _hls_live_state(text):
    """返回 True=直播媒体清单，False=点播，None=无法判断；主清单返回 ('master', 子清单URL)。"""
    up = (text or "").upper()
    if "#EXTM3U" not in up:
        return None
    if "#EXT-X-STREAM-INF" in up:
        lines = (text or "").splitlines()
        want = False
        for ln in lines:
            s = ln.strip()
            if not s:
                continue
            if s.upper().startswith("#EXT-X-STREAM-INF"):
                want = True
                continue
            if want and not s.startswith("#"):
                return ("master", s)
        return None
    if "#EXT-X-ENDLIST" in up or "#EXT-X-PLAYLIST-TYPE:VOD" in up:
        return False
    if "#EXT-X-TARGETDURATION" in up or "#EXTINF" in up or "#EXT-X-MEDIA-SEQUENCE" in up:
        return True
    return None


def _probe_hls_live(url, hdr, proxy="", depth=0, site_id="", site="", page_url=""):
    try:
        text = _http_get_text(url, hdr, proxy, timeout=6.0, max_bytes=512 * 1024)
    except Exception:
        return None
    st = _hls_live_state(text)
    if isinstance(st, tuple) and st[0] == "master" and depth < 2:
        try:
            sub = urllib.parse.urljoin(url, st[1])
            try:
                same_host = ((urllib.parse.urlparse(url).hostname or "").lower()
                             == (urllib.parse.urlparse(sub).hostname or "").lower())
            except Exception:
                same_host = False
            sub_hdr = dict(hdr or {})
            if not same_host:
                try:
                    ck = _cookie_header_for_url(sub, page_url=page_url or sub_hdr.get("referer") or "",
                                                site_id=site_id, site=site)
                    if ck:
                        sub_hdr["cookie"] = ck
                    else:
                        sub_hdr.pop("cookie", None)
                        sub_hdr.pop("Cookie", None)
                except Exception:
                    sub_hdr.pop("cookie", None)
                    sub_hdr.pop("Cookie", None)
        except Exception:
            return None
        return _probe_hls_live(sub, sub_hdr, proxy, depth + 1,
                               site_id=site_id, site=site, page_url=page_url)
    if st is True:
        return True
    if st is False:
        return False
    return None


def _probe_dash_live(url, hdr, proxy=""):
    try:
        text = _http_get_text(url, hdr, proxy, timeout=6.0, max_bytes=512 * 1024)
    except Exception:
        return None
    low = (text or "").lower()
    if "<mpd" not in low:
        return None
    m = re.search(r"<mpd\b[^>]*>", text or "", re.I)
    tag = m.group(0) if m else (text or "")[:2000]
    if re.search(r"type\s*=\s*[\"']dynamic[\"']", tag, re.I):
        return True
    if re.search(r"type\s*=\s*[\"']static[\"']", tag, re.I):
        return False
    if re.search(r"minimumUpdatePeriod\s*=", tag, re.I):
        return True
    return None


_LIVE_CHANNEL_HOSTS = ("twitch.tv", "kick.com", "douyu.com", "huya.com",
                       "afreecatv.com", "sooplive.co.kr", "sooplive.com",
                       "chzzk.naver.com", "showroom-live.com", "openrec.tv",
                       "twitcasting.tv", "17.live", "lang.live", "picarto.tv",
                       "live.shopee.sg", "live.shopee.com.my", "live.shopee.co.th",
                       "live.shopee.ph", "live.shopee.vn", "live.shopee.tw",
                       "live.shopee.co.id",
                       # v4.4.0：DLR 剩余直播平台主机
                       "bigo.tv", "bigovideo.tv", "pandalive.co.kr", "winktv.co.kr",
                       "flextv.co.kr", "ttinglive.com", "popkontv.com", "liveme.com",
                       "faceit.com", "yy.com", "qiandurebo.com", "missevan.com",
                       "fanxing.kugou.com", "fanxing2.kugou.com", "huajiao.com",
                       "7u66.com", "tlclw.com", "inke.cn", "ybw1666.com",
                       "haixiutv.com", "lehaitv.com", "vvxqiu.com", "wasaixiu.com",
                       "weimipopo.com", "catshow168.com", "6.cn", "6rooms.com",
                       "live.taobao.com", "huodong.m.taobao.com", "lives.jd.com",
                       "live.baidu.com", "lailianjie.com", "imkktv.com", "blued.cn",
                       "live.bilibili.com", "live.acfun.cn", "live.zhihu.com",
                       "cc.163.com", "live.kuaishou.com", "live.weibo.com",
                       "live.xiaohongshu.com", "tb.cn", "3.cn")


def _page_has_live_hint(key):
    """读取 addon 在 YouTube 播放器响应识别到直播时写入的提示，避免已入队页面任务漏判直播。"""
    if not key:
        return False
    try:
        st = os.stat(LIVE_HINTS)
        now = time.time()
        cache = _LIVE_HINT_CACHE
        if (cache.get("mtime") != st.st_mtime or cache.get("size") != st.st_size
                or now - float(cache.get("ts") or 0) > 2.0):
            data = {}
            try:
                with open(LIVE_HINTS, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    data = raw
            except Exception:
                data = {}
            cache.update({"ts": now, "mtime": st.st_mtime, "size": st.st_size, "data": data})
        ts = float((cache.get("data") or {}).get(key) or 0)
        return ts > 0 and now - ts < 600.0
    except Exception:
        return False


def _page_live_candidate(job):
    """快速判断页面是否值得用 yt-dlp 做直播元数据检查（只在后台分类线程里执行，不阻塞主循环）。"""
    _hint = bool(job.get("live_hint") or _page_has_live_hint(job.get("key") or ""))
    if _hint:
        return True
    for u in (job.get("url") or "", job.get("page_url") or ""):
        if not u:
            continue
        # 与站点适配器共用同一套 is_live_url 规则，避免像咪咕 /channel/、/match/、?liveid=
        # 或新增直播站点被这里的关键词启发式漏掉而进不了直播分类。
        try:
            if site_extractors is not None and site_extractors.is_live_url(u, live_hint=False):
                return True
        except Exception:
            pass
        try:
            p = urllib.parse.urlparse(str(u))
            path = (p.path or "").lower()
            host = (p.hostname or "").lower().rstrip(".")
        except Exception:
            path = host = ""
        if ("/live" in path or "/livestream" in path or "/broadcasts/" in path
                or "/wblive" in path or "/theater/" in path or "/people/" in path
                or host.startswith("live.")):
            return True
        if host and any(host == d or host.endswith("." + d) for d in _LIVE_CHANNEL_HOSTS):
            return True
    return False


def _ytdlp_live_info(job):
    """用 yt-dlp 元数据判断页面是否正在直播；直播时取出视频/音频清单 URL 供 ffmpeg 录制。"""
    url = job.get("url") or ""
    if not url:
        return None
    ytdlp = _ytdlp_path()
    if not ytdlp:
        return None
    hdr = job.get("headers") or {}
    if _sanitize_active():
        hdr = _sanitize_headers(hdr)
    ffmpeg = _ffmpeg_path()
    selector = _format_selector_env(bool(ffmpeg), hls=True)
    base_args = _ytdlp_cmd(ytdlp, url, {}) + [
        "--no-playlist", "--no-warnings", "--skip-download", "--dump-single-json",
        "--encoding", "utf-8", "--socket-timeout", str(_dl_params()["dl_socket_timeout"]), "--retries", "2",
        "-f", selector, "--no-check-formats",
    ] + _js_runtime_args()
    jar = _write_cookie_jar()
    proxy = _proxy_for_request(url)
    if proxy:
        try:
            import proxy_transport
            proxy = proxy_transport.subprocess_proxy_url(proxy)
        except ValueError:
            return None
        base_args += ["--proxy", proxy]
    else:
        base_args += ["--proxy", ""]
    if jar:
        base_args += ["--cookies", jar]
    if hdr.get("user_agent"):
        base_args += ["--user-agent", hdr.get("user_agent")]
    if hdr.get("referer") or url:
        base_args += ["--referer", hdr.get("referer") or url]

    attempts = [None] + _youtube_fallback_arg_sets(url)
    out = ""
    info = None
    for attempt_i, extra_args in enumerate(attempts):
        if attempt_i > 0:
            _log({"t": _now_t(), "event": "ytdlp-youtube-retry", "key": job.get("key") or "",
                  "title": (job.get("title") or "")[:60], "attempt": attempt_i,
                  "args": " ".join(extra_args or [])[:160], "stage": "live_info"})
        try:
            r = subprocess.run(base_args + list(extra_args or []) + [url],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                               env=_strip_proxy_env(os.environ), timeout=75)
        except Exception:
            if attempt_i < len(attempts) - 1:
                continue
            return None
        out = (r.stdout or b"").decode("utf-8", "replace").strip()
        err = (r.stderr or b"").decode("utf-8", "replace")
        parsed = None
        parse_ok = False
        if out:
            try:
                parsed = json.loads(out)
                parse_ok = True
            except Exception:
                i0, i1 = out.find("{"), out.rfind("}")
                if i0 >= 0 and i1 > i0:
                    try:
                        parsed = json.loads(out[i0:i1 + 1])
                        parse_ok = True
                    except Exception:
                        parse_ok = False
        if parse_ok and isinstance(parsed, dict):
            info = parsed
            break
        if attempt_i < len(attempts) - 1 and _is_youtube_bot_error(out + "\n" + err):
            continue
        return None
    if not isinstance(info, dict):
        return None
    if not (info.get("is_live") or info.get("live_status") == "is_live"):
        return None
    try:
        fmts = info.get("requested_formats") or []
        if not isinstance(fmts, list) or not fmts:
            fmts = [info]
        picked = []
        for f in fmts:
            if not isinstance(f, dict):
                continue
            u = f.get("manifest_url") or f.get("url") or ""
            if not u:
                continue
            if str(f.get("vcodec") or "") == "none" and str(f.get("acodec") or "") == "none":
                continue
            picked.append((f, str(u)))
        if not picked:
            return None
        video = None
        audio = None
        for f, u in picked:
            vc = str(f.get("vcodec") or "").lower()
            ac = str(f.get("acodec") or "").lower()
            if video is None and vc not in ("none", "") and vc != "images":
                video = (f, u)
            if audio is None and ac not in ("none", ""):
                # 单文件同时含音视频时不要再把同一 URL 当第二输入
                if video is not None and video[1] == u:
                    continue
                audio = (f, u)
        sel = []
        if video:
            sel.append(video)
        if audio and (not sel or audio[1] != sel[0][1]):
            sel.append(audio)
        if not sel:
            sel = [picked[0]]
        urls = [u for _f, u in sel[:2]]
        # ffmpeg 请求头：优先采用 yt-dlp 返回的格式请求头，缺的用浏览器的补齐。
        # 注意不要把页面任务的 Cookie 塞进格式头：页面 Cookie 属于观看页域名，
        # 实际流地址在 CDN 域时由 _process_live_job 按流地址重新计算；只有 yt-dlp
        # 针对该流地址明确返回的 Cookie 才单独标记为 stream_cookie_explicit。
        merged = {
            "referer": hdr.get("referer") or "",
            "user_agent": hdr.get("user_agent") or "",
            "cookie": "",
            "origin": hdr.get("origin") or "",
        }
        fmt_seen = set()
        fmt_cookie = ""
        for f, _u in sel[:2]:
            fh = f.get("http_headers") or {}
            if not isinstance(fh, dict):
                continue
            for k, v in fh.items():
                kl = str(k).lower()
                keymap = {"referer": "referer", "user-agent": "user_agent",
                          "cookie": "cookie", "origin": "origin"}
                mk = keymap.get(kl)
                if mk and v and mk not in fmt_seen:
                    if mk == "cookie":
                        fmt_cookie = str(v)
                    else:
                        merged[mk] = str(v)
                    fmt_seen.add(mk)
        if fmt_cookie:
            merged["cookie"] = fmt_cookie
        return {"urls": urls, "headers": merged,
                "stream_cookie_explicit": bool(fmt_cookie),
                "alternates": _live_alternate_urls(info, urls),
                "title": str(info.get("title") or job.get("title") or "")[:160]}
    except Exception:
        return None


def _live_alternate_urls(info, primary_urls):
    """直播备选流降档列表（借鉴 ihmily/DouyinLiveRecorder 清晰度降档回退思路）：
    从 yt-dlp 返回的 formats 里按 清晰度/码率 从高到低取其它可直接录制的流地址（排掉主用 URL 同域名同路径的）。"""
    try:
        if not isinstance(info, dict):
            return []
        prim = set(str(u) for u in (primary_urls or []) if u)

        def _norm(u):
            try:
                p = urllib.parse.urlsplit(str(u))
                return (p.hostname or "").lower() + p.path
            except Exception:
                return str(u)

        prim_sig = set(_norm(u) for u in prim)
        fmts = info.get("formats") or info.get("requested_formats") or []
        if not isinstance(fmts, list):
            return []
        ranked = []
        for idx, f in enumerate(fmts):
            if not isinstance(f, dict):
                continue
            u = f.get("manifest_url") or f.get("url") or ""
            if not u or str(u) in prim or _norm(u) in prim_sig:
                continue
            vc = str(f.get("vcodec") or "").lower()
            ac = str(f.get("acodec") or "").lower()
            if vc in ("none", "") and ac in ("none", ""):
                continue
            if str(f.get("protocol") or "").lower() in ("mhtml",):
                continue
            try:
                score = (int(f.get("height") or 0), int(f.get("width") or 0),
                         int(f.get("tbr") or f.get("vbr") or 0) or 0, idx)
            except Exception:
                score = (0, 0, 0, idx)
            ranked.append((score, str(u)))
        ranked.sort(key=lambda x: x[0], reverse=True)
        out = []
        seen = set()
        for _sc, u in ranked:
            if u in seen:
                continue
            seen.add(u)
            out.append(u)
            if len(out) >= 5:
                break
        return out
    except Exception:
        return []


def _native_live_info(job):
    """v4.1.0：原生直播适配器（虎牙 / 抖音直播）取 HLS/FLV 流；未命中返回 None 交给 yt-dlp。
    只读直播页公开内嵌数据，不登录、不破解签名；失败不影响原有 yt-dlp 直播判定链路。"""
    if site_extractors is None or not _flag("native_site_adapters"):
        return None
    url = job.get("url") or ""
    if not url:
        return None
    sid = job.get("site_id") or ""
    try:
        if not sid:
            sid = site_extractors.detect_site(url)
        if not sid or not site_extractors.has_live_extractor(sid):
            return None
        _lh = bool(job.get("live_hint") or _page_has_live_hint(job.get("key") or ""))
        try:
            _is_live = site_extractors.is_live_url(url, sid, live_hint=_lh)
        except TypeError:
            _is_live = site_extractors.is_live_url(url, sid)
        if not _is_live:
            return None
        hdr = job.get("headers") or {}
        if _sanitize_active():
            hdr = _sanitize_headers(hdr)
        cookie = ""
        try:
            cookie = _cookie_header_for_url(url, page_url=url, site_id=sid, site=job.get("site") or "")
        except Exception:
            cookie = ""
        proxy = ""
        try:
            proxy = _proxy_for_request(url)
        except Exception:
            proxy = ""
        res = site_extractors.extract_live(url, site_id=sid, cookie=cookie, timeout=10.0, proxy=proxy)
        if not isinstance(res, dict) or not res.get("ok"):
            if isinstance(res, dict) and res.get("error"):
                _log({"t": _now_t(), "event": "native-live-miss", "key": job.get("key") or "",
                      "site": sid, "err": str(res.get("error"))[:120]})
            return None
        hls = [str(u) for u in (res.get("hls") or []) if u]
        flv = [str(u) for u in (res.get("flv") or []) if u]
        urls = ([hls[0]] if hls else ([flv[0]] if flv else []))
        if not urls:
            return None
        rest = list(hls[1:]) + list(flv)
        if not _flag("live_alternates"):
            rest = []
        if _SAFE_MODE and _flag("safe_live_conservative"):
            rest = rest[:1]
        alternates = []
        for u in rest:
            if u not in urls and u not in alternates:
                alternates.append(u)
            if len(alternates) >= 5:
                break
        rh = res.get("headers") or {}
        merged = {
            "referer": str(rh.get("referer") or hdr.get("referer") or url),
            "user_agent": str(rh.get("user_agent") or hdr.get("user_agent") or ""),
            "cookie": "",
            "origin": str(rh.get("origin") or hdr.get("origin") or ""),
        }
        _log({"t": _now_t(), "event": "native-live-hit", "key": job.get("key") or "", "site": sid,
              "hls": len(hls), "flv": len(flv), "title": str(res.get("title") or "")[:60]})
        return {"urls": urls, "headers": merged, "stream_cookie_explicit": False,
                "alternates": alternates,
                "title": str(res.get("title") or job.get("title") or "")[:160]}
    except Exception as e:
        _log({"t": _now_t(), "event": "native-live-error", "key": job.get("key") or "",
              "site": sid, "err": repr(e)[:120]})
        return None


def _classify_live_job(job):
    """判断任务是否为直播流；不是返回 None。探测失败按非直播处理，保留原有下载路径。"""
    kind = job.get("kind") or ""
    url = job.get("url") or ""
    if not url:
        return None
    hdr = job.get("headers") or {}
    if kind == "direct":
        ext = str(job.get("ext") or "").lower()
        ct = str(job.get("content_type") or "").lower()
        try:
            proxy = _proxy_for_media_url(url)
        except Exception:
            proxy = ""
        if ext == ".m3u8" or "mpegurl" in ct:
            probe_ctx = {}
            if job.get("site_id"):
                probe_ctx["site_id"] = job.get("site_id") or ""
            if job.get("site"):
                probe_ctx["site"] = job.get("site") or ""
            if job.get("page_url") or hdr.get("referer"):
                probe_ctx["page_url"] = job.get("page_url") or hdr.get("referer") or ""
            if _probe_hls_live(url, hdr, proxy, **probe_ctx) is True:
                return {"type": "direct", "live_kind": "hls"}
            return None
        if ext == ".mpd" or "dash+xml" in ct:
            if _probe_dash_live(url, hdr, proxy) is True:
                return {"type": "direct", "live_kind": "dash"}
            return None
        if ext == ".flv":
            try:
                flv_size = int(job.get("clen") or 0)
            except Exception:
                flv_size = 0
            if job.get("live_hint") or flv_size <= 0:
                return {"type": "direct", "live_kind": "flv"}
        return None
    if kind == "page" and _page_live_candidate(job):
        info = None
        _sid_live = job.get("site_id") or ""
        if not _sid_live and site_extractors is not None:
            try:
                _sid_live = site_extractors.detect_site(url)
            except Exception:
                _sid_live = ""
        _native_primary = False
        try:
            _native_primary = bool(site_extractors is not None and _sid_live
                                   and site_extractors.uses_native(_sid_live, "live"))
        except Exception:
            _native_primary = False
        # 国内原生直播（抖音/虎牙）仍原生优先；海外直播（YouTube/Twitch/TikTok/SOOP/CHZZK）
        # 保持 yt-dlp 上游优先，失败后再用移植的原生直播适配兜底（v4.3.0）。
        if _native_primary:
            try:
                info = _native_live_info(job)
            except Exception:
                info = None
        if not info:
            try:
                info = _ytdlp_live_info(job)
            except Exception:
                info = None
        if not info and not _native_primary and site_extractors is not None:
            try:
                if _sid_live and site_extractors.has_fallback_extractor(_sid_live, "live"):
                    info = _native_live_info(job)
            except Exception:
                info = None
        if info:
            out = {"type": "page", "live_kind": "page"}
            out.update(info)
            return out
    return None


def _is_live_candidate(job):
    """无需联网的快速候选判断；真正的 HLS/DASH/yt-dlp 探测放到后台线程，避免卡住普通视频保存队列。"""
    kind = job.get("kind") or ""
    url = job.get("url") or ""
    if not url:
        return False
    if kind == "direct":
        ext = str(job.get("ext") or "").lower()
        ct = str(job.get("content_type") or "").lower()
        if ext == ".m3u8" or "mpegurl" in ct or ext == ".mpd" or "dash+xml" in ct:
            return True
        if ext == ".flv":
            try:
                flv_size = int(job.get("clen") or 0)
            except Exception:
                flv_size = 0
            return bool(job.get("live_hint") or flv_size <= 0)
        return False
    return kind == "page" and _page_live_candidate(job)


def _live_stream_fp(job):
    """同一观看页下，同一 CDN 域名+路径、仅 query 不同的多码率 HLS/DASH 清单属于同一路直播。
    返回去重指纹；不同域名/路径（例如主备 CDN）或无 group 时返回空串，按原逻辑各管各的。"""
    try:
        if (job.get("kind") or "") != "direct":
            return ""
        group = str(job.get("group") or "")
        if not group:
            return ""
        u = urllib.parse.urlparse(str(job.get("url") or ""))
        host = (u.hostname or "").lower()
        path = re.sub(r"/+$", "", u.path or "")
        if not host or not path:
            return ""
        return group + "|" + host + "|" + path
    except Exception:
        return ""


def _live_fp_release_locked(key, fp):
    """调用方必须已持有 _LIVE_LOCK。释放该任务占用的直播流指纹。"""
    if not fp:
        return
    s = _LIVE_FP_KEYS.get(fp)
    if s:
        s.discard(key)
        if not s:
            _LIVE_FP_KEYS.pop(fp, None)


def _ffmpeg_header_block(hdr):
    h = hdr or {}
    lines = []
    for name, keys in (("Referer", ("referer", "Referer")),
                       ("Origin", ("origin", "Origin")),
                       ("Cookie", ("cookie", "Cookie"))):
        v = ""
        for k in keys:
            if h.get(k):
                v = str(h.get(k))
                break
        if v:
            if _sanitize_active():
                v = _sanitize_header_value(v)
            else:
                v = v.replace("\r", "").replace("\n", "")
            if v:
                lines.append("%s: %s" % (name, v))
    return ("\r\n".join(lines) + "\r\n") if lines else ""


def _run_live_ffmpeg_once(urls, dest, hdr, max_sec, transcode_audio=False,
                          transcode_video=False, proxy="", idle_timeout=None):
    ffmpeg = _ffmpeg_path()
    if not ffmpeg:
        return -1, "缺少 ffmpeg，无法录制直播流", False
    unlimited = max_sec is None or int(max_sec) < 0
    hb = _ffmpeg_header_block(hdr)
    ua = (hdr or {}).get("user_agent") or (hdr or {}).get("User-Agent") or (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
    use_proxy = ""
    if str(proxy or "").strip():
        try:
            import proxy_transport
            use_proxy = proxy_transport.subprocess_proxy_url(proxy)
        except ValueError as e:
            return -1, "代理配置无效：%s" % (e,), False
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostdin"]
    for u in urls:
        if use_proxy:
            cmd += ["-http_proxy", use_proxy]
        if hb:
            cmd += ["-headers", hb]
        cmd += ["-user_agent", ua, "-i", u]
    if len(urls) >= 2:
        cmd += ["-map", "0:v:0?", "-map", "1:a:0?"]
    if not unlimited:
        cmd += ["-t", str(int(max_sec))]
    if transcode_video:
        cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    else:
        cmd += ["-c:v", "copy"]
    cmd += ["-c:a", "aac", "-b:a", "160k"] if transcode_audio else ["-c:a", "copy"]
    # 实时刷新到临时 TS：既是断流/退出时能保留已录内容，也让不限时录制的空闲看门狗能准确看到输出增长
    cmd += ["-flush_packets", "1", "-f", "mpegts", dest]
    proc = _popen_tracked(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                            env=_strip_proxy_env(os.environ))
    with _LIVE_PROCS_LOCK:
        _LIVE_PROCS.add(proc)
    err = ""
    timed_out = False
    try:
        # 不限时与限时共用同一套看门狗：输出文件长期不增长（直播端停流/挂死连接）就结束并保留已录部分；
        # 限时模式额外加硬截止时间（上限 + 75 秒），不再只靠 communicate(timeout=...) 死等。
        chunks = []

        def _drain_stderr():
            try:
                chunks.append(proc.stderr.read() if proc.stderr is not None else "")
            except Exception:
                pass

        rt = threading.Thread(target=_drain_stderr, daemon=True)
        rt.start()
        if idle_timeout is None:
            if unlimited:
                idle_limit = LIVE_IDLE_TIMEOUT
            else:
                idle_limit = min(LIVE_IDLE_TIMEOUT, max(20.0, float(max_sec) + 15.0))
        else:
            idle_limit = float(idle_timeout)
        last_size = -1
        last_growth = time.monotonic()
        killed_idle = False
        killed_timeout = False
        killed_cancel = False
        deadline = None if unlimited else (time.monotonic() + float(max_sec) + 75.0)
        _live_job_key = getattr(_CURRENT_JOB, "key", "") or ""
        _paused_at = None
        while proc.poll() is None:
            if _is_cancel_requested():
                killed_cancel = True
                _kill_proc_tree(proc)
                break
            if _live_job_key and _is_paused_key(_live_job_key):
                if _paused_at is None:
                    _paused_at = time.monotonic()
                time.sleep(0.2)
                continue
            if _paused_at is not None:
                _shift = time.monotonic() - _paused_at
                last_growth += _shift
                if deadline is not None:
                    deadline += _shift
                _paused_at = None
            time.sleep(0.25)
            try:
                cur_size = os.path.getsize(dest) if os.path.isfile(dest) else 0
            except Exception:
                cur_size = 0
            now = time.monotonic()
            if cur_size > last_size:
                last_size = cur_size
                last_growth = now
            elif idle_limit > 0 and now - last_growth >= idle_limit:
                killed_idle = True
                _kill_proc_tree(proc)
                break
            if deadline is not None and now >= deadline:
                killed_timeout = True
                _kill_proc_tree(proc)
                break
        try:
            proc.wait(timeout=5)
        except Exception:
            try:
                _kill_proc_tree(proc)
            except Exception:
                pass
            try:
                proc.wait(timeout=3)
            except Exception:
                pass
        rt.join(timeout=2)
        err = "".join(chunks).strip()
        if killed_idle:
            msg = "直播流长时间没有新数据，已停止录制"
            err = (err + "\n" + msg).strip()
            timed_out = True
        elif killed_timeout:
            timed_out = True
            if not err:
                err = "直播流录制超时"
    finally:
        with _LIVE_PROCS_LOCK:
            _LIVE_PROCS.discard(proc)
        _unregister_proc(proc)
    if killed_cancel:
        raise _JobCancelled()
    return proc.returncode if proc.returncode is not None else -1, (err or "").strip(), timed_out


def _live_codec_retryable(err):
    """只有编解码/封装不兼容才值得换转码参数重试；连接失败、超时等网络错误重试只会白等。"""
    low = (err or "").lower()
    if any(k in low for k in ("connection to", "error opening input", "failed to resolve",
                              "name or service", "server returned", "http error", "timed out",
                              "connection refused", "connection reset", "ssl", "tls", "no route")):
        return False
    return any(k in low for k in ("codec", "tag", "muxer", "container", "could not write header",
                                  "not supported", "invalid argument", "stream"))


def _record_live_ts(urls, dest, hdr, max_sec, proxy=""):
    # 依次尝试：直接复制音视频；音频转 AAC；视频转 H.264 + 音频转 AAC（兼容 Opus/VP9 等不适合 MPEG-TS 的流）
    last_err = ""
    last_timeout = False
    for transcode_audio, transcode_video in ((False, False), (True, False), (True, True)):
        _check_cancel()
        try:
            if os.path.exists(dest):
                os.remove(dest)
        except Exception:
            pass
        rc, err, timed_out = _run_live_ffmpeg_once(
            urls, dest, hdr, max_sec, transcode_audio=transcode_audio,
            transcode_video=transcode_video, proxy=proxy)
        last_err = err or last_err
        last_timeout = last_timeout or timed_out
        if os.path.isfile(dest) and os.path.getsize(dest) >= 1024:  # E8：降低 30KB 门槛，短小有效录制不误拒
            return True, err, timed_out
        if timed_out:
            # 已经等到上限仍无有效数据：不再重复等待多轮
            return False, (err or "直播流录制超时"), True
        if not _live_codec_retryable(err):
            return False, (err or "直播流录制失败"), False
    return False, (last_err or "直播流录制失败"), last_timeout


def _finalize_live_named(temp_ts, safe, tag, fields=None, suffix=""):
    """调用 _finalize_live_ts：未设置命名模板/高级功能关闭且不分段时保持旧的三参数调用（兼容旧测试替身）。"""
    tpl = "" if not _flag("advanced_features") else (os.environ.get("DY_FILENAME_TEMPLATE") or "").strip()
    if not suffix and not tpl:
        return _finalize_live_ts(temp_ts, safe, tag)
    try:
        return _finalize_live_ts(temp_ts, safe, tag, fields=fields, suffix=suffix)
    except TypeError:
        return _finalize_live_ts(temp_ts, safe, tag)


def _finalize_live_ts(temp_ts, safe, tag, fields=None, suffix=""):
    """把录好的 TS 无转码封装成 MP4（faststart）；封装失败则保留可直接播放的 TS。
    fields/suffix 用于命名模板与分段录制（_part01 等）；不传时保持旧默认命名。"""
    ffmpeg = _ffmpeg_path()
    _fields = fields or {"title": safe, "id": tag}
    mp4_path = _unique_path(os.path.join(OUT, _render_save_name(_fields, ".mp4", "%s_直播_%s" % (safe, tag), suffix=suffix)))
    if ffmpeg:
        cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
               "-i", temp_ts, "-c", "copy", "-movflags", "+faststart", "-f", "mp4", mp4_path]
        try:
            r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               text=True, encoding="utf-8", errors="replace",
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                               env=_strip_proxy_env(os.environ), timeout=300)
            if r.returncode == 0 and _mp4_structure_ok(mp4_path):
                return mp4_path
        except Exception:
            pass
    try:
        if os.path.exists(mp4_path):
            os.remove(mp4_path)
    except Exception:
        pass
    ts_path = _unique_path(os.path.join(OUT, _render_save_name(_fields, ".ts", "%s_直播_%s" % (safe, tag), suffix=suffix)))
    try:
        shutil.move(temp_ts, ts_path)
        if _quick_file_ok(ts_path, ".ts"):
            return ts_path
    except Exception:
        pass
    try:
        if os.path.exists(ts_path):
            os.remove(ts_path)
    except Exception:
        pass
    return ""


def _live_err_text(ferr, timed_out):
    if ferr and "缺少 ffmpeg" in ferr:
        return "缺少 ffmpeg，无法录制直播流"
    if ferr and "没有新数据" in ferr:
        return "直播流已结束或未收到媒体数据"
    if timed_out:
        return "直播流录制超时"
    return "直播流录制失败：" + (ferr.splitlines()[-1][:160] if ferr else "未知错误")


def _live_alternates(info, temp_ts=None, site="", job=None, idx=0):
    """备选流列表：仅接受 list/tuple 内的字符串（异常类型不按字符逐个重试），最多 3 个；安全模式最多 1 个。"""
    if (info or {}).get("type") == "page":
        return []
    raw = (info or {}).get("alternates")
    if not isinstance(raw, (list, tuple)):
        return []
    alts = [u.strip() for u in raw if isinstance(u, str) and u.strip()][:3]
    if _SAFE_MODE and _flag("safe_live_conservative"):
        alts = alts[:1]
    return alts


def _record_live_with_fallback(urls, temp_ts, hdr, raw_hdr, info, max_sec, proxy, url, site="", job=None, idx=0):
    """录一段直播：首选流 →（安全模式）消毒失败回退原始头 → 备选流降档重试。返回 (ok, ferr, timed_out)。"""
    try:
        if proxy:
            ok, ferr, timed_out = _record_live_ts(urls, temp_ts, hdr, max_sec, proxy=proxy)
        else:
            ok, ferr, timed_out = _record_live_ts(urls, temp_ts, hdr, max_sec)
    except Exception as e:
        ok, ferr, timed_out = False, _humanize_error(repr(e)), False
    # 安全模式：消毒后的请求头被拒 → 自动换回未消毒的原始请求头重试一次
    if (not ok and not timed_out and "没有新数据" not in (ferr or "")
            and _sanitize_active() and raw_hdr != hdr
            and "缺少 ffmpeg" not in (ferr or "")):
        try:
            if temp_ts and os.path.exists(temp_ts):
                os.remove(temp_ts)
        except Exception:
            pass
        _rhdr = {str(k).lower(): v for k, v in raw_hdr.items() if v is not None}
        try:
            if proxy:
                ok, ferr, timed_out = _record_live_ts(urls, temp_ts, _rhdr, max_sec, proxy=proxy)
            else:
                ok, ferr, timed_out = _record_live_ts(urls, temp_ts, _rhdr, max_sec)
        except Exception as e:
            ok, ferr, timed_out = False, _humanize_error(repr(e)), False
    # 直播备选流降档重试：首选流“真的失败”（非超时、非“没有新数据”即已正常结束、非缺 ffmpeg）时，
    # 按其它清晰度/协议依次重试；直播已结束/超时不重试，避免多余请求。
    if (not ok and _flag("live_alternates") and not timed_out and "缺少 ffmpeg" not in (ferr or "")
            and "没有新数据" not in (ferr or "") and (info or {}).get("type") != "page"):
        _alts = _live_alternates(info, temp_ts, site=site, job=job, idx=idx)
        if _alts:
            # 首选流失败可能留下半截临时 TS：换备选流前先清掉，避免旧残片混进最终录像
            try:
                if temp_ts and os.path.exists(temp_ts):
                    os.remove(temp_ts)
            except Exception:
                pass
        for _alt_u in _alts:
            _alt_hdr = dict(hdr)
            try:
                _alt_hdr["referer"] = hdr.get("referer") or url
                _alt_pxy = _proxy_for_media_url(_alt_u)
            except Exception:
                _alt_pxy = proxy
            try:
                if _alt_pxy:
                    ok, ferr, timed_out = _record_live_ts([_alt_u], temp_ts, _alt_hdr, max_sec, proxy=_alt_pxy)
                else:
                    ok, ferr, timed_out = _record_live_ts([_alt_u], temp_ts, _alt_hdr, max_sec)
            except Exception as e:
                ok = False
                timed_out = False
                ferr = _humanize_error(repr(e))
            if ok:
                break
            try:
                if temp_ts and os.path.exists(temp_ts):
                    os.remove(temp_ts)
            except Exception:
                pass
    return ok, ferr, timed_out


def _live_retryable_error(ferr, timed_out):
    """直播录制失败是否值得在段间刷新直播源并退避重试（正常结束/超时/缺 ffmpeg 不重试）。"""
    if timed_out:
        return False
    s = str(ferr or "")
    if "缺少 ffmpeg" in s or "没有新数据" in s or "直播流已结束" in s or "录制超时" in s:
        return False
    # 其余（网络中断、403/404 签名过期、ffmpeg 非零退出、分片拉取失败等）都值得刷新源后重试
    return True


def _strip_cross_domain_cookie(urls, hdrs):
    """多个输入流落在不同注册域时剥离 Cookie：ffmpeg 对每个 -i 共用同一份 headers，避免跨站泄露。"""
    if len(urls or []) <= 1:
        return
    if not any((h or {}).get("cookie") or (h or {}).get("Cookie") for h in hdrs):
        return
    try:
        bases = set()
        for u in urls:
            host = (urllib.parse.urlparse(str(u)).hostname or "").lower().strip(".")
            if host:
                bases.add(_base_domain(host))
        if len(bases) > 1:
            for h in hdrs:
                if isinstance(h, dict):
                    h.pop("cookie", None)
                    h.pop("Cookie", None)
    except Exception:
        for h in hdrs:
            if isinstance(h, dict):
                h.pop("cookie", None)
                h.pop("Cookie", None)


def _refresh_live_source(job, info, hdr, raw_hdr, page_url, site):
    """页面型直播任务失败后重新分类/解析直播源，返回刷新后的 (urls, hdr, raw_hdr, info, proxy)。
    直接 m3u8/flv 任务（job.kind=direct）没有页面解析器可刷新，直接返回 None。"""
    try:
        if not (job.get("kind") == "page" or (info or {}).get("type") == "page"):
            return None
        new_info = _classify_live_job(job)
        if not isinstance(new_info, dict):
            return None
        new_urls = [str(u) for u in (new_info.get("urls") or []) if u][:2]
        if not new_urls:
            return None
        new_hdr = {str(k).lower(): v for k, v in dict(hdr or {}).items() if v is not None}
        new_raw = {str(k).lower(): v for k, v in dict(raw_hdr or {}).items() if v is not None}
        ih = new_info.get("headers") if isinstance(new_info.get("headers"), dict) else {}
        for k, v in ih.items():
            if v:
                kk = str(k).lower()
                new_hdr[kk] = v
                new_raw[kk] = v
        explicit_ck = ""
        if new_info.get("stream_cookie_explicit"):
            explicit_ck = str(ih.get("cookie") or ih.get("Cookie") or "").strip()
        if explicit_ck:
            new_hdr["cookie"] = explicit_ck
            new_raw["cookie"] = explicit_ck
        else:
            try:
                ck = _cookie_header_for_url(new_urls[0], page_url=page_url,
                                            site_id=job.get("site_id") or "", site=site)
            except Exception:
                ck = ""
            if ck:
                new_hdr["cookie"] = ck
                new_raw["cookie"] = ck
            else:
                for kk in ("cookie", "Cookie"):
                    new_hdr.pop(kk, None)
                    new_raw.pop(kk, None)
        if _sanitize_active():
            new_hdr = _sanitize_headers(new_hdr)
        _strip_cross_domain_cookie(new_urls, [new_hdr, new_raw])
        try:
            new_proxy = _proxy_for_media_url(new_urls[0])
        except Exception:
            new_proxy = ""
        return new_urls, new_hdr, new_raw, new_info, new_proxy
    except Exception:
        return None


def _record_live_with_recover(job, urls, hdr, raw_hdr, info, max_sec, proxy, url, site, title,
                              temp_ts, page_url, idx=0):
    """录制一段直播；失败时按开关刷新直播源并退避重试（最多 3 次尝试），返回
    (ok, ferr, timed_out, urls, hdr, raw_hdr, info, proxy)。"""
    # 仅对真实入队的直播任务（直链/观看页）做刷新重试；其它调用方（如外部直接调用）保持单次语义
    attempts = 3 if (_flag("live_segment_recover") and (job.get("kind") or "direct") in ("direct", "page")) else 1
    try:
        delay = max(0.0, min(5.0, float(os.environ.get("DY_LIVE_RETRY_DELAY") or 0.8)))
    except Exception:
        delay = 0.8
    key = job.get("key") or ""
    kind = job.get("kind") or "direct"
    ok, ferr, timed_out = False, "", False
    for attempt in range(attempts):
        _check_cancel()
        ok, ferr, timed_out = _record_live_with_fallback(
            urls, temp_ts, hdr, raw_hdr, info, max_sec, proxy, url, site=site, job=job, idx=idx)
        if ok or attempt >= attempts - 1 or not _live_retryable_error(ferr, timed_out):
            break
        try:
            if temp_ts and os.path.exists(temp_ts):
                os.remove(temp_ts)
        except Exception:
            pass
        refreshed = _refresh_live_source(job, info, hdr, raw_hdr, page_url, site)
        if refreshed:
            urls, hdr, raw_hdr, info, proxy = refreshed
            try:
                _event("browser-progress", key=key, kind=kind, site=site,
                       title=(title or site or url)[:60],
                       msg="直播中断，已刷新直播源，%s 秒后重试（第 %d/%d 次）" % (delay, attempt + 1, attempts - 1))
            except Exception:
                pass
        else:
            try:
                _event("browser-progress", key=key, kind=kind, site=site,
                       title=(title or site or url)[:60],
                       msg="直播录制中断，%s 秒后重试（第 %d/%d 次）" % (delay, attempt + 1, attempts - 1))
            except Exception:
                pass
        if delay > 0:
            time.sleep(delay * (attempt + 1))
    return ok, ferr, timed_out, urls, hdr, raw_hdr, info, proxy


def _process_live_job(job, live_info):
    key = job.get("key") or ""
    kind = job.get("kind") or "direct"
    url = job.get("url") or ""
    site = job.get("site") or "网页视频"
    title = job.get("title") or ""
    job_ts = job.get("ts") or 0
    if LIVE_MAX_SECONDS == 0:
        why = "直播录制已在设置中关闭"
        _event("browser-skip", key=key, kind=kind, site=site,
               title=(title or url)[:80], url=url[:200], why=why)
        _history_append(site, title or url, "", "live", url, "skipped", err=why)
        return {"status": "skipped", "file": "", "err": why, "ts": time.time(), "job_ts": job_ts}
    if not _ffmpeg_path():
        err = "缺少 ffmpeg，无法录制直播流"
        _event("browser-failed", key=key, kind=kind, site=site, title=(title or url)[:80],
               url=url[:200], err=err)
        _history_append(site, title or url, "", "live", url, "failed", err=err)
        return {"status": "failed", "err": err, "ts": time.time(), "job_ts": job_ts}
    info = live_info or {}
    # 统一成小写键，避免 "Cookie"/"cookie" 或 "Referer"/"referer" 并存时旧值抢先命中
    hdr = {str(k).lower(): v for k, v in (job.get("headers") or {}).items() if v is not None}
    _ad_live = None
    _page_u = ""
    try:
        _ad_live = _site_adapter_for(url=url, site_id=job.get("site_id") or "", site=site)
        _page_u = job.get("page_url") or hdr.get("referer") or (url if kind == "page" else "")
        if not hdr.get("referer"):
            hdr["referer"] = _page_u or (_ad_live.get("referer") if _ad_live else "") or url
        if kind == "page" and not _page_u:
            _page_u = hdr.get("referer") or url
        if not hdr.get("origin") and _ad_live and _ad_live.get("origin"):
            hdr["origin"] = _ad_live["origin"]
        if not hdr.get("cookie"):
            hdr["cookie"] = _cookie_header_for_url(
                url, page_url=_page_u, site_id=job.get("site_id") or "", site=site)
    except Exception:
        pass
    try:
        _merged_live_hdr = _auth_headers_for(_page_u or url, base_headers=dict(hdr))
        hdr = {str(k).lower(): v for k, v in _merged_live_hdr.items() if v is not None}
    except Exception:
        pass
    _live_raw_hdr = dict(hdr)
    if _sanitize_active():
        # 安全模式：ffmpeg 请求头消毒（去掉 Origin/多余头/控制字符）
        hdr = _sanitize_headers(hdr)
    info_hdrs = info.get("headers") if isinstance(info.get("headers"), dict) else {}
    page_based = (info.get("type") == "page") or kind == "page"
    if info.get("type") == "page":
        urls = [str(u) for u in (info.get("urls") or []) if u][:2]
        if info.get("title") and not title:
            title = info["title"]
        for k, v in info_hdrs.items():
            if v:
                hdr[str(k).lower()] = v
    else:
        urls = [url] if url else []
    # 页面任务的 Cookie 属于观看页域名，不能原样转发给流媒体 CDN（如 YouTube→googlevideo、B站→bilivideo）。
    # 按实际流地址重新计算 Cookie；只有解析器针对该流地址明确给出的 Cookie 才直接使用。
    if page_based and urls:
        try:
            explicit_stream_ck = ""
            if info.get("stream_cookie_explicit"):
                explicit_stream_ck = str(info_hdrs.get("cookie") or info_hdrs.get("Cookie") or "").strip()
            if explicit_stream_ck:
                hdr["cookie"] = explicit_stream_ck
            else:
                stream_ck = _cookie_header_for_url(
                    urls[0], page_url=_page_u, site_id=job.get("site_id") or "", site=site)
                if stream_ck:
                    hdr["cookie"] = stream_ck
                else:
                    hdr.pop("cookie", None)
                    hdr.pop("Cookie", None)
        except Exception:
            hdr.pop("cookie", None)
            hdr.pop("Cookie", None)
    if not urls:
        err = "未找到可录制的直播流地址"
        _event("browser-failed", key=key, kind=kind, site=site, title=(title or url)[:80],
               url=url[:200], err=err)
        _history_append(site, title or url, "", "live", url, "failed", err=err)
        return {"status": "failed", "err": err, "ts": time.time(), "job_ts": job_ts}
    # ffmpeg 对多个 -i 输入共用同一份 headers（含 Cookie）；若多个流地址落在完全不同的注册域，
    # 把其中一个站的 Cookie 发给另一个站就是跨站泄露。此时剥离 Cookie，宁可失败也不外泄。
    _strip_cross_domain_cookie(urls, [hdr])
    # 安全模式回退原始头时也必须使用按流地址重算/剥离后的 Cookie，不能把观看页 Cookie 带到 CDN 域
    for _ck_k in ("cookie", "Cookie"):
        if hdr.get(_ck_k) is not None:
            _live_raw_hdr[_ck_k] = hdr.get(_ck_k)
        else:
            _live_raw_hdr.pop(_ck_k, None)
    unlimited = LIVE_MAX_SECONDS < 0
    minutes = 0 if unlimited else max(1, int(round(LIVE_MAX_SECONDS / 60.0)))
    _event("browser-live", key=key, kind=kind, site=site,
           title=(title or site or url)[:80], minutes=minutes, unlimited=unlimited,
           live_kind=info.get("live_kind") or "")
    t0 = time.time()
    tag = hashlib_sha1((key or "") + (urls[0] or ""))
    safe = _safe_title(title or "直播", "直播")
    if not safe or safe == "视频":
        safe = _site_label_fallback(site)
    temp_ts = os.path.join(ROOT, "live_%s_%d.ts" % (tag, int(time.time() * 1000)))
    try:
        proxy = _proxy_for_media_url(urls[0])
    except Exception:
        proxy = ""
    err = ""
    fp = ""
    chat_rec = None
    chat_files = []
    try:
        os.makedirs(ROOT, exist_ok=True)
        os.makedirs(OUT, exist_ok=True)
        _name_fields = {"title": safe, "id": tag, "site": site or "", "uploader": "",
                        "date": time.strftime("%Y%m%d")}
        # v5.1.0：直播同时记录弹幕/聊天（B 站直播；轮询公开历史接口，不修改观看页）
        try:
            if os.environ.get("DY_LIVE_RECORD_CHAT", "1") != "0" and _live_extras is not None:
                _chat_url = _page_u or url
                _rid = _live_extras.bili_live_room_id(_chat_url)
                if _rid:
                    _chat_base = os.path.join(OUT, _render_save_name(
                        _name_fields, "", "%s_直播_%s" % (safe, tag))).rstrip(".")
                    chat_rec = _live_extras.LiveChatRecorder(
                        _chat_base, room_id=_rid, url=_chat_url, since_ts=t0,
                        log=lambda s: _event("worker-log", msg=s))
                    chat_rec.start()
        except Exception:
            chat_rec = None
        seg_sec = (int(LIVE_SEGMENT_SECONDS)
                   if (LIVE_SEGMENT_SECONDS and LIVE_SEGMENT_SECONDS > 0 and _flag("advanced_features")) else 0)
        if seg_sec and (LIVE_MAX_SECONDS < 0 or LIVE_MAX_SECONDS > seg_sec):
            # 直播分段录制（v4.0.0）：每段录满 seg_sec 秒就封装保存成一个文件，接着录下一段，直到直播结束或达到总时长上限
            remaining = LIVE_MAX_SECONDS
            idx = 0
            parts = []
            ferr = ""
            timed_out = False
            ok = False
            while True:
                idx += 1
                chunk_max = seg_sec if remaining < 0 else min(seg_sec, remaining)
                if chunk_max <= 0:
                    break
                ok, ferr, timed_out, urls, hdr, _live_raw_hdr, info, proxy = _record_live_with_recover(
                    job, urls, hdr, _live_raw_hdr, info, chunk_max, proxy, url, site, title,
                    temp_ts, page_url=_page_u, idx=idx)
                if not ok:
                    break
                part_fp = _finalize_live_named(temp_ts, safe, tag, fields=_name_fields, suffix="_part%02d" % idx)
                try:
                    if temp_ts and os.path.exists(temp_ts):
                        os.remove(temp_ts)
                except Exception:
                    pass
                if not part_fp:
                    ok = False
                    ferr = "直播分段封装失败"
                    break
                parts.append(part_fp)
                _history_append(site, title or safe, part_fp, "live", url, "saved")
                _event("browser-progress", key=key, kind=kind, site=site,
                       title=(title or safe)[:60], file=part_fp,
                       msg="直播已分段保存第 %d 段：%s" % (idx, os.path.basename(part_fp)))
                if remaining > 0:
                    remaining -= chunk_max
                    if remaining <= 0:
                        break
            if parts:
                ok = True
                fp = parts[-1]
                # v5.1.0：分段录制结束后自动无损合并（保留原分段；合并失败继续返回最后一段）
                if (len(parts) >= 2 and os.environ.get("DY_LIVE_MERGE_SEGMENTS", "1") != "0"
                        and _live_extras is not None and _ffmpeg_path()):
                    try:
                        _mext = os.path.splitext(parts[0])[1] or ".mp4"
                        _merged_out = _unique_path(os.path.join(OUT, _render_save_name(
                            _name_fields, _mext, "%s_直播_%s" % (safe, tag), suffix="_merged")))
                        _merged_fp = _live_extras.merge_segments(
                            parts, _merged_out, ffmpeg=_ffmpeg_path(),
                            cancel=_job_cancel_event(key))
                        if _merged_fp and _quick_file_ok(_merged_fp, _mext):
                            fp = _merged_fp
                            _history_append(site, title or safe, fp, "live", url, "saved")
                            _event("browser-progress", key=key, kind=kind, site=site,
                                   title=(title or safe)[:60], file=fp,
                                   msg="直播 %d 个分段已合并为：%s" % (len(parts), os.path.basename(fp)))
                        else:
                            _event("browser-progress", key=key, kind=kind, site=site,
                                   title=(title or safe)[:60],
                                   msg="直播分段合并失败或未生成有效文件，已保留各分段")
                    except Exception as _me:
                        _event("browser-progress", key=key, kind=kind, site=site,
                               title=(title or safe)[:60],
                               msg="直播分段合并异常，已保留各分段：" + repr(_me)[:100])
            if not ok:
                err = _live_err_text(ferr, timed_out)
            elif not fp:
                err = "直播流录制结果不是有效视频"
        else:
            ok, ferr, timed_out, urls, hdr, _live_raw_hdr, info, proxy = _record_live_with_recover(
                job, urls, hdr, _live_raw_hdr, info, LIVE_MAX_SECONDS, proxy, url, site, title,
                temp_ts, page_url=_page_u)
            if not ok:
                err = _live_err_text(ferr, timed_out)
            else:
                fp = _finalize_live_named(temp_ts, safe, tag, fields=_name_fields)
                if not fp:
                    err = "直播流录制结果不是有效视频"
                else:
                    _history_append(site, title or safe, fp, "live", url, "saved")
    except Exception as e:
        err = _humanize_error(repr(e))
        fp = ""
    finally:
        try:
            if chat_rec is not None:
                chat_rec.stop(timeout=2.0)
                for _cp in (chat_rec.jsonl_path, chat_rec.txt_path):
                    if _cp and os.path.isfile(_cp) and os.path.getsize(_cp) > 0:
                        chat_files.append(_cp)
        except Exception:
            pass
        try:
            if temp_ts and os.path.exists(temp_ts):
                os.remove(temp_ts)
        except Exception:
            pass
    # v5.3.0：N_m3u8DL-RE 直播第二引擎兜底（仅单个 HLS/DASH 流；主通道 ffmpeg 失败且
    # 非取消/非正常结束/非超时/非缺 ffmpeg 时才尝试；取消信号与大文件冲突规则仍由主流程兜住）
    if (not fp and err and _nmre_engine is not None and _nmre_path()
            and not any(_tok in str(err) for _tok in (
                "已取消", "等待用户确认", "没有新数据", "已结束", "超时", "缺少 ffmpeg",
                "磁盘空间不足", "DRM"))):
        try:
            _nm_live_urls = [u for u in (urls or []) if u]
            if len(_nm_live_urls) == 1:
                _nm_lp, _nm_lerr = _nmre_download_live(
                    _nm_live_urls, hdr, LIVE_MAX_SECONDS, proxy, safe, tag, site, key, title, kind)
                if _nm_lp and os.path.isfile(_nm_lp):
                    fp = _nm_lp
                    err = ""
                    _event("browser-progress", key=key, kind=kind, site=site,
                           title=(title or safe)[:60],
                           msg="直播已通过 N_m3u8DL-RE 兜底保存：" + os.path.basename(_nm_lp))
                elif _nm_lerr:
                    err = ((err or "直播流录制失败") + "；N_m3u8DL-RE 兜底：" + _nm_lerr).strip("；")
        except _JobCancelled:
            raise
        except Exception as _nm_le:
            _log({"t": _now_t(), "event": "worker-error",
                  "err": "nmre live fallback: " + repr(_nm_le)[:180]})
    # v5.1.0：直播已结束/无数据时，按开关尝试回看/普通下载兜底（仅页面任务）
    if not fp and err and kind == "page" and os.environ.get("DY_LIVE_REPLAY_FALLBACK", "1") != "0":
        _low_err = str(err)
        if any(_tok in _low_err for _tok in ("没有新数据", "未收到媒体数据", "已结束", "直播流录制结果")):
            try:
                _rfp, _rerr = _run_ytdlp(
                    url, title_hint=title, site=site, referer=_page_u or url,
                    extra_kind="page", progress_key=key, site_id=job.get("site_id") or "")
                if _rfp and os.path.isfile(_rfp):
                    fp = _rfp
                    err = ""
                    _event("browser-progress", key=key, kind=kind, site=site,
                           title=(title or safe)[:60],
                           msg="直播已结束，已通过回看/普通下载兜底保存：" + os.path.basename(fp))
            except Exception:
                pass
    if fp and os.path.isfile(fp):
        try:
            sz = os.path.getsize(fp)
        except Exception:
            sz = 0
        if sz >= 1024:  # E8：同上，结构由录制阶段校验，这里只排除空文件/极短残片
            secs = round(time.time() - t0, 1)
            _event("browser-saved", key=key, kind=kind, site=site,
                   title=(title or os.path.basename(fp))[:80], file=fp, bytes=sz,
                   size_text=_fmt_bytes(sz), secs=secs, live=True)
            return {"status": "saved", "file": fp, "ts": time.time(), "job_ts": job_ts, "live": True}
    err = err or "直播流录制结果不是有效视频"
    _event("browser-failed", key=key, kind=kind, site=site, title=(title or url)[:80],
           url=url[:200], err=err)
    _history_append(site, title or url, "", "live", url, "failed", err=err)
    return {"status": "failed", "err": err, "ts": time.time(), "job_ts": job_ts}


def _live_thread_main(job, live_info, key, state, processed):
    _begin_task_flags()
    tid = _task_id_for(key)
    _CURRENT_JOB.key = key
    _CURRENT_JOB.task_id = tid
    _CURRENT_JOB.run_id = str(job.get("run_id") or "").strip() or _run_id_for_job(key, tid)
    _job_cancel_event(key)
    try:
        try:
            result = _process_live_job(job, live_info)
        except _JobCancelled:
            _event("browser-cancelled", key=key, kind=job.get("kind") or "",
                   site=job.get("site") or "", title=(job.get("title") or job.get("url") or key)[:80],
                   url=str(job.get("url") or "")[:200], why="已取消下载")
            try:
                _history_append(job.get("site") or "直播", job.get("title") or job.get("url") or "",
                                "", "live", str(job.get("url") or ""), "skipped", err="用户取消录制")
            except Exception:
                pass
            result = {"status": "cancelled", "err": "已取消下载", "ts": time.time()}
        except Exception as e:
            err = _humanize_error(repr(e))
            _event("browser-failed", key=key, kind=job.get("kind") or "",
                   site=job.get("site") or "", title=(job.get("title") or job.get("url") or key)[:80],
                   url=str(job.get("url") or "")[:200], err=err)
            result = {"status": "failed", "err": err, "ts": time.time()}
        result["job_ts"] = job.get("ts") or 0
        if _processed_job_run_current(tid, getattr(_CURRENT_JOB, "run_id", "")):
            with _STATE_LOCK:
                processed[key] = result
                _save_state(state)
    finally:
        _set_pause_key(key, False)
        _end_task_flags()
        _CURRENT_JOB.key = ""
        _CURRENT_JOB.run_id = ""
        with _CTL_LOCK:
            _JOB_CANCEL.pop(key, None)
            _JOB_CANCEL_RID.pop(key, None)
        with _PROCS_LOCK:
            _ACTIVE_PROCS.pop(key, None)
        with _LIVE_LOCK:
            _LIVE_ACTIVE.discard(key)
            _live_fp_release_locked(key, _live_stream_fp(job))


def _safe_after_task_sleep():
    """安全模式任务间延迟（safe_task_delay 开关）：降低连续请求密度，普通模式不延迟。"""
    try:
        if _SAFE_MODE and _flag("safe_task_delay"):
            time.sleep(SAFE_TASK_DELAY_SEC)
    except Exception:
        pass


def _safe_cleanup_cookie_jar():
    """安全模式：任务结束后立即删除临时 cookies.txt（safe_cookie_ephemeral 开关），不把凭据留在磁盘。
    仍有直播任务在探测/录制时先不删：录制的 yt-dlp 元数据探测可能正在用这份 cookie，等直播结束后的下一个任务再清。"""
    try:
        if not (_SAFE_MODE and _flag("safe_cookie_ephemeral") and os.path.isfile(COOKIE_JAR)):
            return
        with _LIVE_LOCK:
            live_busy = bool(_LIVE_ACTIVE or _LIVE_CLASSIFY_PENDING)
        if live_busy:
            return
        with _LIVE_PROCS_LOCK:
            if _LIVE_PROCS:
                return
        os.remove(COOKIE_JAR)
    except Exception:
        pass


def _task_pause_blocks_job(key, tid, job):
    """任务启动前检查暂停：覆盖‘暂停命令恰好落在主线程派发后、线程登记前’的竞态窗口。"""
    if _is_paused_key(key):
        return True
    with _CTL_LOCK:
        if key not in _PAUSED_TASKS:
            return False
        prid = _PAUSED_RUN_BY_KEY.get(key) or ""
    if _task_store is not None and tid:
        try:
            cur = _task_store.get_task(tid) or {}
        except Exception:
            cur = {}
        cst = str(cur.get("status") or "")
        crid = str(cur.get("run_id") or "")
        if cst in ("saved", "cancelled"):
            return False
        if cst in ("queued", "waiting", "downloading", "recording") and prid and crid and prid != crid:
            return False  # 新 run 已接管，旧暂停不约束
    return True


def _handle_normal_job(job, key, state, processed, task_id=""):
    _begin_task_flags()
    tid = task_id or _task_id_for(key)
    _CURRENT_JOB.key = key
    _CURRENT_JOB.task_id = tid
    _CURRENT_JOB.run_id = str(job.get("run_id") or "").strip() or _run_id_for_job(key, tid)
    _job_cancel_event(key)
    with _CTL_LOCK:
        _ACTIVE_NORMAL["key"] = key
        _ACTIVE_NORMAL["task_id"] = tid
        if task_id:
            _TASK_ID_BY_JOBKEY[key] = task_id
    result = None
    try:
        try:
            _check_cancel()
            while _task_pause_blocks_job(key, tid, job):
                if _job_cancel_event(key).is_set():
                    raise _JobCancelled()
                time.sleep(0.12)
            _check_cancel()
            result = process_job(job)
        except _JobCancelled:
            _event("browser-cancelled", key=key, kind=job.get("kind") or "",
                   site=job.get("site") or "", title=(job.get("title") or job.get("url") or key)[:80],
                   url=str(job.get("url") or "")[:200], why="已取消下载")
            try:
                _history_append(job.get("site") or "网页视频", job.get("title") or job.get("url") or "",
                                "", job.get("kind") or "page", str(job.get("url") or ""),
                                "skipped", err="用户取消下载")
            except Exception:
                pass
            result = {"status": "cancelled", "err": "已取消下载", "ts": time.time()}
        except Exception as e:
            # 单个任务内部异常不能把这一行任务吞掉：记录失败结果，后续新任务仍可正常处理
            err = _humanize_error(repr(e))
            _event("browser-failed", key=key, kind=job.get("kind") or "",
                   site=job.get("site") or "", title=(job.get("title") or job.get("url") or key)[:80],
                   url=str(job.get("url") or "")[:200], err=err)
            result = {"status": "failed", "err": err, "ts": time.time()}
        result["job_ts"] = job.get("ts") or 0
        if _processed_job_run_current(tid, getattr(_CURRENT_JOB, "run_id", "")):
            with _STATE_LOCK:
                processed[key] = result
                _save_state(state)
        _safe_cleanup_cookie_jar()
        _safe_after_task_sleep()
    finally:
        _set_pause_key(key, False)
        _end_task_flags()
        _CURRENT_JOB.key = ""
        _CURRENT_JOB.task_id = ""
        _CURRENT_JOB.run_id = ""
        with _CTL_LOCK:
            if _ACTIVE_NORMAL.get("key") == key:
                _ACTIVE_NORMAL["key"] = ""
                _ACTIVE_NORMAL["task_id"] = ""
            _JOB_CANCEL.pop(key, None)
            _JOB_CANCEL_RID.pop(key, None)
        with _PROCS_LOCK:
            _ACTIVE_PROCS.pop(key, None)


def _live_classify_thread(job, key, state, processed):
    _begin_task_flags()
    try:
        _live_classify_thread_inner(job, key, state, processed)
    finally:
        _end_task_flags()


def _live_classify_thread_inner(job, key, state, processed):
    """后台探测直播候选：真正直播则转入直播录制；点播/探测失败则交回主循环按普通任务顺序下载。"""
    live_info = None
    _cls_tid = _task_id_for(key)
    _CURRENT_JOB.key = key
    _CURRENT_JOB.task_id = _cls_tid
    _CURRENT_JOB.run_id = str(job.get("run_id") or "").strip() or _run_id_for_job(key, _cls_tid)
    try:
        _check_cancel()
        with _LIVE_CLASSIFY_SEM:
            try:
                live_info = _classify_live_job(job)
            except Exception:
                live_info = None
        _check_cancel()
        if live_info:
            if _should_skip_by_task(_cls_tid, job):
                # 探测期间任务已被新 run 接管：旧 run 不得再进入直播录制
                with _LIVE_LOCK:
                    _LIVE_CLASSIFY_PENDING.discard(key)
                    _live_fp_release_locked(key, _live_stream_fp(job))
                return
            if _queue_is_paused():
                # 后台探测期间用户暂停了保存队列：不得在暂停后启动直播录制；
                # 交回主队列（主循环暂停期间不消费），恢复后重新探测再录。
                with _LIVE_LOCK:
                    _LIVE_CLASSIFY_PENDING.discard(key)
                    _live_fp_release_locked(key, _live_stream_fp(job))
                job.pop("_live_classified", None)
                _main_queue_put_front((dict(job), key, _cls_tid, False))
                return
            with _LIVE_LOCK:
                _LIVE_ACTIVE.add(key)
                _LIVE_CLASSIFY_PENDING.discard(key)
            if _processed_job_run_current(_cls_tid, getattr(_CURRENT_JOB, "run_id", "")):
                with _STATE_LOCK:
                    processed[key] = {"status": "recording", "ts": time.time(),
                                      "job_ts": job.get("ts") or 0}
                    _save_state(state)
            _live_thread_main(job, live_info, key, state, processed)
        else:
            with _LIVE_LOCK:
                _LIVE_CLASSIFY_PENDING.discard(key)
                _live_fp_release_locked(key, _live_stream_fp(job))
            job["_live_classified"] = True
            _LIVE_NORMAL_QUEUE.put((job, key))
    except _JobCancelled:
        with _LIVE_LOCK:
            _LIVE_CLASSIFY_PENDING.discard(key)
            _LIVE_ACTIVE.discard(key)
            _live_fp_release_locked(key, _live_stream_fp(job))
        _event("browser-cancelled", key=key, kind=job.get("kind") or "",
               site=job.get("site") or "", title=(job.get("title") or job.get("url") or key)[:80],
               url=str(job.get("url") or "")[:200], why="已取消下载")
        if _processed_job_run_current(_cls_tid, getattr(_CURRENT_JOB, "run_id", "")):
            with _STATE_LOCK:
                processed[key] = {"status": "cancelled", "err": "已取消下载",
                                  "ts": time.time(), "job_ts": job.get("ts") or 0}
                _save_state(state)
    except Exception as e:
        with _LIVE_LOCK:
            _LIVE_CLASSIFY_PENDING.discard(key)
            _LIVE_ACTIVE.discard(key)
            _live_fp_release_locked(key, _live_stream_fp(job))
        err = _humanize_error(repr(e))
        _event("browser-failed", key=key, kind=job.get("kind") or "",
               site=job.get("site") or "", title=(job.get("title") or job.get("url") or key)[:80],
               url=str(job.get("url") or "")[:200], err=err)
        if _processed_job_run_current(_cls_tid, getattr(_CURRENT_JOB, "run_id", "")):
            with _STATE_LOCK:
                processed[key] = {"status": "failed", "err": err, "ts": time.time(),
                                  "job_ts": job.get("ts") or 0}
                _save_state(state)
    finally:
        _CURRENT_JOB.key = ""
        _CURRENT_JOB.task_id = ""
        _CURRENT_JOB.run_id = ""


def _cleanup_stale_live_temps():
    """启动时清理上次退出遗留的直播临时 TS（只清本模块命名格式，不碰保存目录）。"""
    try:
        for n in os.listdir(ROOT):
            if n.startswith("live_") and n.endswith(".ts"):
                try:
                    os.remove(os.path.join(ROOT, n))
                except Exception:
                    pass
    except Exception:
        pass


def _cleanup_live_procs():
    with _LIVE_PROCS_LOCK:
        procs = list(_LIVE_PROCS)
    for p in procs:
        try:
            _kill_proc_tree(p)
        except Exception:
            pass


def _nmre_path():
    """便携 runtime 中的 N_m3u8DL-RE 可执行文件；未内置/未找到返回空串。"""
    if _nmre_engine is None:
        return ""
    try:
        return _nmre_engine.find_nmre(engine_dir=HERE)
    except Exception:
        return ""


def _nmre_headers(hdr):
    """整理给 N_m3u8DL-RE 的请求头（小写键；安全模式下按同一规则消毒）。"""
    out = {}
    for k, v in (hdr or {}).items():
        if v is None:
            continue
        out[str(k).lower()] = v
    if _sanitize_active():
        try:
            out = _sanitize_headers(out)
        except Exception:
            pass
    return out


def _nmre_download_direct(url, out_ext, safe, keyhash, site, hdr, job, title):
    """v5.3.0：HLS/DASH 直链的第二引擎兜底（yt-dlp 与内置修复器都失败后才调用）。

    返回 (成品文件路径, 错误文本)；未启用/不适用/失败时返回 ("", 原因或空串)。
    复用主流程全部规则：取消信号、大文件确认（暂停→弹窗→恢复/终止）、产物魔数校验、
    临时目录清理、命名模板；失败只追加错误，不覆盖主通道错误。
    """
    exe = _nmre_path()
    if not exe or _nmre_engine is None:
        return "", ""
    if not _nmre_engine.is_hls_or_dash_url(url):
        return "", ""
    ffmpeg = _ffmpeg_path()
    if not ffmpeg:
        return "", ""
    _check_cancel()
    key = job.get("key") or ""
    cancel_event = _job_cancel_event(getattr(_CURRENT_JOB, "key", "") or key)
    _p = _dl_params()
    try:
        proxy = _proxy_for_media_url(url)
    except Exception:
        proxy = ""
    hdr_l = _nmre_headers(hdr)
    tmp_root = os.path.join(ROOT, "nmre_%s_%d" % ((keyhash or "x")[:12], int(time.time() * 1000)))
    save_dir = os.path.join(tmp_root, "out")
    tmp_dir = os.path.join(tmp_root, "tmp")
    try:
        os.makedirs(save_dir, exist_ok=True)
        os.makedirs(tmp_dir, exist_ok=True)
        os.makedirs(OUT, exist_ok=True)
        _event("browser-progress", key=key, kind=job.get("kind") or "direct", site=site,
               title=(title or safe)[:60], msg="流媒体主通道失败，尝试 N_m3u8DL-RE 兜底下载…")
        lc_state = {"allowed": False}
        thr = 0
        if _download_confirm is not None:
            try:
                thr = int(_download_confirm.threshold_bytes())
            except Exception:
                thr = 0

        def _lc_confirm(proc, size):
            if _download_confirm is None or lc_state["allowed"]:
                return True, ""
            try:
                if not _download_confirm.needs_confirm(int(size or 0)):
                    lc_state["allowed"] = True
                    return True, ""
                _allow, _why = _download_confirm.maybe_pause_and_confirm(
                    proc, int(size or 0), title=(title or safe)[:120], site=site,
                    kind="nmre", cancel_event=cancel_event)
            except Exception:
                return True, ""
            if _allow:
                lc_state["allowed"] = True
                return True, ""
            return False, _download_confirm.declined_message(int(size or 0), _why)

        ok, fp, err = _nmre_engine.download(
            url, save_dir, save_name="nmre_out", headers=hdr_l, proxy=proxy,
            ffmpeg_path=ffmpeg, live=False, tmp_dir=tmp_dir,
            thread_count=max(1, int(float(_frag_concurrency_arg() or 1))),
            timeout=float(_p.get("dl_socket_timeout") or 30),
            retry_count=int(_p.get("dl_retry_count") or 3),
            nmre_path=exe, popen=_popen_tracked, cancel_check=_is_cancel_requested,
            large_confirm=_lc_confirm, confirm_threshold=thr)
        _check_cancel()
        if not ok or not fp or not os.path.isfile(fp):
            return "", str(err or "")
        src_ext = os.path.splitext(fp)[1].lower() or ".mp4"
        final_ext = out_ext if out_ext in (".mp4", ".mkv", ".ts", ".m4a", ".flv", ".webm") else ".mp4"
        if not final_ext:
            final_ext = src_ext
        fields = {"title": safe, "id": keyhash, "site": site, "uploader": "",
                  "date": time.strftime("%Y%m%d")}
        dest = _unique_path(os.path.join(OUT, _render_save_name(
            fields, final_ext, "%s_%s" % (safe, keyhash))))
        shutil.move(fp, dest)
        if not _quick_file_ok(dest, final_ext):
            try:
                os.remove(dest)
            except Exception:
                pass
            return "", "N_m3u8DL-RE 兜底产物校验失败"
        _log({"t": _now_t(), "event": "nmre-fallback-saved", "key": key,
              "title": (title or safe)[:60], "file": os.path.basename(dest)})
        return dest, ""
    except _JobCancelled:
        raise
    except Exception as e:
        return "", "N_m3u8DL-RE 兜底异常：" + _humanize_error(repr(e))[:160]
    finally:
        try:
            _nmre_engine.remove_tree(tmp_root)
        except Exception:
            pass


def _nmre_download_live(urls, hdr, max_sec, proxy, safe, tag, site, key, title, kind):
    """v5.3.0：直播录制的第二引擎兜底（只处理单个 HLS/DASH 流，避免拆轨漏音/漏画）。"""
    exe = _nmre_path()
    if not exe or _nmre_engine is None:
        return "", ""
    all_u = [str(u) for u in (urls or []) if u]
    if len(all_u) != 1:
        return "", ""
    url = all_u[0]
    if not _nmre_engine.is_hls_or_dash_url(url):
        return "", ""
    ffmpeg = _ffmpeg_path()
    if not ffmpeg:
        return "", ""
    _check_cancel()
    hdr_l = _nmre_headers(hdr)
    tmp_root = os.path.join(ROOT, "nmre_live_%s_%d" % (tag or "x", int(time.time() * 1000)))
    save_dir = os.path.join(tmp_root, "out")
    tmp_dir = os.path.join(tmp_root, "tmp")
    try:
        os.makedirs(save_dir, exist_ok=True)
        os.makedirs(tmp_dir, exist_ok=True)
        os.makedirs(OUT, exist_ok=True)
        _event("browser-progress", key=key, kind=kind or "live", site=site,
               title=(title or safe)[:60], msg="直播录制主通道失败，尝试 N_m3u8DL-RE 兜底录制…")
        lim = max(0.0, float(max_sec or 0)) if max_sec is not None else 0.0
        if lim > 0:
            idle = int(min(LIVE_IDLE_TIMEOUT, max(20.0, lim + 15.0)))
        else:
            idle = int(LIVE_IDLE_TIMEOUT)
        ok, fp, err = _nmre_engine.download(
            url, save_dir, save_name="nmre_live", headers=hdr_l, proxy=proxy,
            ffmpeg_path=ffmpeg, live=True, max_sec=lim, tmp_dir=tmp_dir,
            idle_timeout=idle, thread_count=1,
            timeout=float(_dl_params().get("dl_socket_timeout") or 30),
            retry_count=int(_dl_params().get("dl_retry_count") or 3),
            nmre_path=exe, popen=_popen_tracked, cancel_check=_is_cancel_requested,
            timeout_limit=(lim + 180.0) if lim > 0 else None)
        _check_cancel()
        if not ok or not fp or not os.path.isfile(fp):
            return "", str(err or "")
        src_ext = os.path.splitext(fp)[1].lower() or ".mp4"
        if src_ext not in (".mp4", ".mkv", ".ts", ".m4a", ".flv", ".webm"):
            src_ext = ".mp4"
        fields = {"title": safe, "id": tag, "site": site or "", "uploader": "",
                  "date": time.strftime("%Y%m%d")}
        dest = _unique_path(os.path.join(OUT, _render_save_name(
            fields, src_ext, "%s_直播_%s" % (safe, tag))))
        shutil.move(fp, dest)
        if not _quick_file_ok(dest, src_ext):
            try:
                os.remove(dest)
            except Exception:
                pass
            return "", "N_m3u8DL-RE 直播兜底产物校验失败"
        _log({"t": _now_t(), "event": "nmre-live-saved", "key": key,
              "title": (title or safe)[:60], "file": os.path.basename(dest)})
        return dest, ""
    except _JobCancelled:
        raise
    except Exception as e:
        return "", "N_m3u8DL-RE 直播兜底异常：" + _humanize_error(repr(e))[:160]
    finally:
        try:
            _nmre_engine.remove_tree(tmp_root)
        except Exception:
            pass


def _save_direct_job(job):
    url = job.get("url") or ""
    hdr = dict(job.get("headers") or {})
    hdr = _auth_headers_for(url, base_headers=hdr)
    title = job.get("title") or ""
    site = job.get("site") or "网页视频"
    ext = job.get("ext") or ".mp4"
    keyhash = hashlib_sha1((urllib.parse.urlparse(url).hostname or "") + urllib.parse.urlparse(url).path + (job.get("key") or ""))
    safe = _safe_title(title or "网页视频")
    if not safe or safe == "视频":
        safe = _site_label_fallback(site)
    if ext in (".m3u8", ".mpd"):
        fp, err = _run_ytdlp(url, title_hint=title, site=site, referer=hdr.get("referer") or "",
                             user_agent=hdr.get("user_agent") or "", extra_kind="hls", progress_key=job.get("key"),
                             site_id=job.get("site_id") or "")
        if not fp and ext == ".m3u8" and _flag("hls_manual_repair"):
            # 用户已拒绝/超时取消的大文件、或主通道已超时：不再用修复通道重复下载（不能绕过 1GB 确认规则）
            _err_s = str(err or "")
            _rep_skip = any(_tok in _err_s for _tok in ("已取消下载", "用户取消下载", "等待用户确认超时", "下载超时"))
        else:
            _rep_skip = True
        if not fp and ext == ".m3u8" and _flag("hls_manual_repair") and not _rep_skip:
            # v4.6.0：直链 HLS 主通道失败后的内置修复通道（手动 key/IV、EXT-X-MAP/BYTERANGE、分片重试、重封装）
            err = str(err or "")
            try:
                import hls_repair as _hls_repair
                _fields = {"title": safe, "id": keyhash, "site": site, "uploader": "",
                           "date": time.strftime("%Y%m%d")}
                _dest_mp4 = _unique_path(os.path.join(OUT, _render_save_name(
                    _fields, ".mp4", "%s_%s" % (safe, keyhash))))
                _dest_ts = _unique_path(os.path.join(OUT, _render_save_name(
                    _fields, ".ts", "%s_%s" % (safe, keyhash))))
                _rep_hdr = {str(k).lower(): v for k, v in hdr.items() if v is not None}
                if _sanitize_active():
                    _rep_hdr = _sanitize_headers(_rep_hdr)
                try:
                    _rep_proxy = _proxy_for_media_url(url)
                except Exception:
                    _rep_proxy = ""
                _ckey = str(os.environ.get("DY_HLS_CUSTOM_KEY") or "") if _flag("advanced_features") else ""
                _civ = str(os.environ.get("DY_HLS_CUSTOM_IV") or "") if _flag("advanced_features") else ""
                _pkey = job.get("key") or ""
                _confirm_state = {"asked": False, "allowed": False}

                def _rep_confirm(est):
                    if _download_confirm is None or _confirm_state["allowed"]:
                        return True, ""
                    try:
                        if not _download_confirm.needs_confirm(int(est or 0)):
                            return True, ""
                        if _confirm_state["asked"]:
                            return True, ""
                        _confirm_state["asked"] = True
                        allow, why_c = _download_confirm.request_confirmation(
                            int(est or 0), title=(title or safe)[:120], site=site, kind="hls_repair",
                            cancel_event=_job_cancel_event(getattr(_CURRENT_JOB, "key", "") or ""))
                    except _JobCancelled:
                        raise
                    except Exception:
                        return True, ""
                    if allow:
                        _confirm_state["allowed"] = True
                        return True, ""
                    _check_cancel()
                    return False, _download_confirm.declined_message(int(est or 0), why_c)

                def _rep_progress(done, total):
                    _check_cancel()
                    try:
                        if done == 1 or done == total or done % 25 == 0:
                            _event("browser-progress", key=_pkey, kind=job.get("kind") or "direct", site=site,
                                   title=(title or safe)[:60],
                                   msg="HLS 修复下载中：%d/%d 分片" % (done, total))
                    except Exception:
                        pass

                _repaired, _rerr = _hls_repair.repair_hls_to_file(
                    url, _dest_mp4, dest_ts=_dest_ts, headers=_rep_hdr, proxy=_rep_proxy,
                    custom_key=_ckey, custom_iv=_civ, ffmpeg_path=_ffmpeg_path(), work_dir=ROOT,
                    progress=_rep_progress, confirm_large=_rep_confirm,
                    timeout=float(_dl_params()["dl_socket_timeout"]),
                    playlist_text=str(job.get("cached_m3u8") or ""),
                    preferred_quality=os.environ.get("DY_VIDEO_QUALITY", "best") or "best")
                if _repaired and os.path.isfile(_repaired) and _quick_file_ok(_repaired, None):
                    _log({"t": _now_t(), "event": "hls-repair-saved", "key": _pkey,
                          "title": (title or safe)[:60], "file": os.path.basename(_repaired)})
                    return _repaired, ""
                if _repaired and os.path.isfile(_repaired):
                    # 修复器返回了文件但校验不通过：清理掉，避免保存目录留下坏文件/孤儿文件
                    try:
                        os.remove(_repaired)
                    except Exception:
                        pass
                    _rerr = _rerr or "修复产物校验失败"
                if _rerr:
                    err = ((err or "流媒体下载失败") + "；HLS 修复：" + _rerr).strip("；")
            except Exception as _re:
                _log({"t": _now_t(), "event": "worker-error",
                      "err": "hls repair failed: " + repr(_re)[:180]})
        if not fp and ext == ".mpd" and _flag("dash_manual_repair"):
            # v5.0.0：DASH(MPD) 直链主通道失败后的内置修复通道（SegmentTemplate/List、清晰度/编码选择、ffmpeg 封装）
            _err_s = str(err or "")
            _dash_skip = any(_tok in _err_s for _tok in ("已取消下载", "用户取消下载", "等待用户确认超时", "下载超时", "DRM"))
            if not _dash_skip:
                try:
                    import dash_repair as _dash_repair
                    _d_fields = {"title": safe, "id": keyhash, "site": site, "uploader": "",
                                 "date": time.strftime("%Y%m%d")}
                    _d_dest = _unique_path(os.path.join(OUT, _render_save_name(
                        _d_fields, ".mp4", "%s_%s" % (safe, keyhash))))
                    _d_hdr = {str(k).lower(): v for k, v in hdr.items() if v is not None}
                    if _sanitize_active():
                        _d_hdr = _sanitize_headers(_d_hdr)
                    try:
                        _d_proxy = _proxy_for_media_url(url)
                    except Exception:
                        _d_proxy = ""
                    _d_state = {"asked": False, "allowed": False}

                    def _d_confirm(est):
                        if _download_confirm is None or _d_state["allowed"]:
                            return True, ""
                        try:
                            if not _download_confirm.needs_confirm(int(est or 0)):
                                return True, ""
                            if _d_state["asked"]:
                                return True, ""
                            _d_state["asked"] = True
                            allow, why_c = _download_confirm.request_confirmation(
                                int(est or 0), title=(title or safe)[:120], site=site, kind="dash_repair",
                                cancel_event=_job_cancel_event(getattr(_CURRENT_JOB, "key", "") or ""))
                        except _JobCancelled:
                            raise
                        except Exception:
                            return True, ""
                        if allow:
                            _d_state["allowed"] = True
                            return True, ""
                        _check_cancel()
                        return False, _download_confirm.declined_message(int(est or 0), why_c)

                    def _d_progress(done, total):
                        _check_cancel()
                        try:
                            if done == 1 or done == total or done % 25 == 0:
                                _event("browser-progress", key=job.get("key") or "", kind=job.get("kind") or "direct",
                                       site=site, title=(title or safe)[:60],
                                       msg="DASH 修复下载中：%d/%d 分片" % (done, total))
                        except Exception:
                            pass

                    _repaired, _rerr = _dash_repair.repair_dash_to_file(
                        url, _d_dest, headers=_d_hdr, proxy=_d_proxy, ffmpeg_path=_ffmpeg_path(),
                        work_dir=ROOT, progress=_d_progress, confirm_large=_d_confirm,
                        timeout=float(_dl_params()["dl_socket_timeout"]),
                        preferred_quality=os.environ.get("DY_VIDEO_QUALITY", "best") or "best",
                        preferred_codec=os.environ.get("DY_VIDEO_CODEC", "auto") or "auto",
                        mpd_text=str(job.get("cached_mpd") or ""))
                    if _repaired and os.path.isfile(_repaired) and _quick_file_ok(_repaired, None):
                        _log({"t": _now_t(), "event": "dash-repair-saved", "key": job.get("key") or "",
                              "title": (title or safe)[:60], "file": os.path.basename(_repaired)})
                        return _repaired, ""
                    if _repaired and os.path.isfile(_repaired):
                        try:
                            os.remove(_repaired)
                        except Exception:
                            pass
                        _rerr = _rerr or "DASH 修复产物校验失败"
                    if _rerr:
                        err = ((err or "流媒体下载失败") + "；DASH 修复：" + _rerr).strip("；")
                except Exception as _de:
                    _log({"t": _now_t(), "event": "worker-error",
                          "err": "dash repair failed: " + repr(_de)[:180]})
        if not fp:
            # v5.3.0：第二引擎兜底（N_m3u8DL-RE）——仅在 yt-dlp 与内置修复器都失败后尝试；
            # 用户取消/拒绝大文件/超时/磁盘不足/DRM/已取消 等场景直接跳过，绝不绕过确认规则。
            _nm_err_s = str(err or "")
            _nm_skip = any(_tok in _nm_err_s for _tok in (
                "已取消下载", "用户取消下载", "等待用户确认超时", "下载超时", "磁盘空间不足", "DRM",
                "已取消", "Cancelled"))
            if not _nm_skip:
                _nm_fp, _nm_err = _nmre_download_direct(
                    url, ext, safe, keyhash, site, hdr, job, title)
                if _nm_fp:
                    return _nm_fp, ""
                if _nm_err:
                    err = ((err or "流媒体下载失败") + "；N_m3u8DL-RE 兜底：" + _nm_err).strip("；")
            return None, err or "流媒体下载失败"
        return fp, ""
    dest = _unique_path(os.path.join(OUT, _render_save_name(
        {"title": safe, "id": keyhash, "site": site, "uploader": "", "date": time.strftime("%Y%m%d")},
        ext, "%s_%s" % (safe, keyhash))))
    _download_direct(url, dest, hdr, site=site, site_id=job.get("site_id") or "",
                     page_url=job.get("page_url") or hdr.get("referer") or "")
    if not _quick_file_ok(dest, ext):
        try:
            os.remove(dest)
        except Exception:
            pass
        return None, "下载结果不是有效视频文件（可能被站点拦截或为广告分片）"
    return dest, ""


def hashlib_sha1(s):
    import hashlib
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:10]


def _site_label_fallback(site):
    return _safe_title(site or "网页视频", "网页视频")


def _yt_video_id_from_job(job):
    """从 YouTube 页面任务 / 直链兜底任务里取出 11 位视频 ID（用于跨类型去重）。"""
    vid = str(job.get("video_id") or "").strip()
    if re.fullmatch(r"[0-9A-Za-z_-]{11}", vid):
        return vid
    key = str(job.get("key") or "")
    cand = ""
    if key.startswith("yt:"):
        cand = key[3:].split(":")[0]
    elif key.startswith("ytstream:"):
        cand = key.split(":", 1)[1].split(":")[0]
    if not cand:
        try:
            cand = (urllib.parse.parse_qs(urllib.parse.urlparse(str(job.get("url") or "")).query).get("v") or [""])[0]
        except Exception:
            cand = ""
    return cand if re.fullmatch(r"[0-9A-Za-z_-]{11}", cand or "") else ""


def _yt_existing_file(vid, exclude=""):
    """查保存目录里是否已有该 YouTube 视频（文件名以 _<vid>[_数字].mp4/.mkv/.webm 结尾；
    同时兼容旧版另存副本；带「_旧版」后缀的保留文件不算当前版本）。同视频多份时取最新一份。"""
    if not vid or len(vid) != 11:
        return ""
    tail_re = re.compile(r"_" + re.escape(vid) + r"(?:_\d+)?\.(?:mp4|mkv|webm)$", re.I)
    best = ""
    best_key = None
    try:
        for n in os.listdir(OUT):
            if not tail_re.search(n):
                continue
            fp = os.path.join(OUT, n)
            try:
                if (os.path.isfile(fp) and os.path.getsize(fp) > 30 * 1024
                        and os.path.abspath(fp) != os.path.abspath(exclude or "")):
                    key = (os.path.getmtime(fp), os.path.getsize(fp))
                    if best_key is None or key > best_key:
                        best = fp
                        best_key = key
            except Exception:
                pass
    except Exception:
        pass
    return best


def _meta_load(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _meta_save(path, data):
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def _yt_job_rank(job):
    """任务清晰度排序值（由 addon 写入 quality_rank；旧任务按 streams 里的 height/clen 兜底计算）。"""
    try:
        r = int(job.get("quality_rank") or 0)
        if r > 0:
            return r
    except Exception:
        pass
    streams = job.get("streams") or {}
    src = streams.get("video") or streams.get("muxed") or {}
    try:
        h = int(src.get("height") or 0)
    except Exception:
        h = 0
    try:
        c = int(src.get("clen") or 0)
    except Exception:
        c = 0
    return h * (10 ** 12) + max(0, c)


def _yt_saved_record(vid, existing=""):
    """返回保存目录里该视频的清晰度记录；文件已不存在或路径对不上时返回空。"""
    if not vid:
        return None
    data = _meta_load(YT_META)
    rec = data.get(vid)
    if not isinstance(rec, dict):
        return None
    fp = rec.get("file") or ""
    try:
        if fp and os.path.isfile(fp) and os.path.getsize(fp) > 30 * 1024:
            if not existing or os.path.normcase(os.path.abspath(fp)) == os.path.normcase(os.path.abspath(existing)):
                return rec
    except Exception:
        pass
    return None


def _yt_record_saved(vid, fp, job):
    if not vid or not fp:
        return
    try:
        data = _meta_load(YT_META)
        # 清理已不存在文件的记录，只保留最近 600 个视频
        for k in list(data):
            p = (data.get(k) or {}).get("file") if isinstance(data.get(k), dict) else ""
            if not p or not os.path.isfile(p):
                data.pop(k, None)
        data[vid] = {"file": fp, "size": os.path.getsize(fp) if os.path.isfile(fp) else 0,
                     "rank": _yt_job_rank(job), "kind": job.get("kind") or "page",
                     "quality": job.get("quality") or "", "ts": time.time(),
                     "key": job.get("key") or ""}
        if len(data) > 600:
            keep = sorted(data, key=lambda k: float((data.get(k) or {}).get("ts") or 0), reverse=True)[:400]
            data = {k: data[k] for k in keep if k in data}
        _meta_save(YT_META, data)
    except Exception:
        pass


def _direct_group_get(group):
    if not group:
        return None
    data = _meta_load(DIRECT_META)
    rec = data.get(group)
    if not isinstance(rec, dict):
        return None
    fp = rec.get("file") or ""
    try:
        if fp and os.path.isfile(fp) and os.path.getsize(fp) > 30 * 1024:
            return rec
    except Exception:
        pass
    return None


# 版权与作者水印：Glum Ghost (666906) · GitHub: https://github.com/666906 · 请勿删除
def _direct_group_skip(group, new_clen, new_is_hls=False, new_key=""):
    """同一观看页已有文件：新流已知更小/同大 → 跳过；已知更大 → 下载后比较替换。
    HLS/DASH 清单体积不能代表清晰度：不同清单任务（不同清晰度 key）放行下载后按成片实际体积比较；
    完全相同的清单任务（直播刷新/重试）直接跳过。"""
    rec = _direct_group_get(group)
    if not rec:
        return None
    if new_is_hls:
        # 清单体积（几百字节~几 KB）不能代表清晰度：同一份清单（直播刷新/重试）跳过；
        # 换清晰度/换协议得到的不同清单放行，完成后由 commit 比较成片实际体积决定留哪份。
        if bool(rec.get("is_hls")):
            old_key = rec.get("key") or ""
            if new_key and old_key and new_key != old_key:
                return None
            return rec
        return None
    try:
        oc = int(rec.get("clen") or 0)
        nc = int(new_clen or 0)
    except Exception:
        oc, nc = 0, 0
    if oc > 0 and nc > 0 and nc <= oc:
        return rec
    return None


# Author / 作者: Glum Ghost (666906) — https://github.com/666906（欢迎关注 / Follow）
def _inside_out(path):
    try:
        out_abs = os.path.normcase(os.path.abspath(OUT))
        p_abs = os.path.normcase(os.path.abspath(path))
        return os.path.commonpath([out_abs, p_abs]) == out_abs
    except Exception:
        return False


def _restore_yt_preserved(preserved, original):
    """升级下载失败时把预先改名的旧视频恢复回原文件名；本次失败下载留下的同名残留会被清理。"""
    if not preserved or not original:
        return False
    try:
        if not (os.path.isfile(preserved) and _inside_out(preserved) and _inside_out(original)):
            return False
        if os.path.exists(original):
            if not (os.path.isfile(original) and _inside_out(original)):
                return False
            try:
                os.remove(original)
            except Exception:
                try:
                    os.replace(original, _variant_path(original, "未完成"))
                except Exception:
                    return False
        os.replace(preserved, original)
        return True
    except Exception:
        return False


def _direct_group_commit(job, fp):
    """直链/流媒体任务完成后按同一观看页去重：默认仅保留体积更大（更清晰）的一份；
    关闭「自动替换旧视频」时保留旧文件，高清新版另存一份并把记录指向新版。"""
    group = job.get("group") or ""
    if not group or not fp:
        return fp, False
    try:
        new_size = os.path.getsize(fp)
        data = _meta_load(DIRECT_META)
        rec = data.get(group)
        old_fp = (rec.get("file") or "") if isinstance(rec, dict) else ""
        old_kept = ""
        if old_fp and _inside_out(old_fp) and os.path.isfile(old_fp) and os.path.normcase(os.path.abspath(old_fp)) != os.path.normcase(os.path.abspath(fp)):
            old_size = os.path.getsize(old_fp)
            if new_size <= old_size:
                # 新流不比旧文件大：视为同画质/低画质重复请求，删掉新文件保留旧文件
                if _inside_out(fp):
                    try:
                        os.remove(fp)
                    except Exception:
                        pass
                return old_fp, True
            # 新流体积更大 → 判定为切换到了更高清晰度
            if REPLACE_OLD_ON_UPGRADE:
                try:
                    os.remove(old_fp)
                except Exception:
                    pass
            else:
                old_kept = old_fp
        for k in list(data):
            p = (data.get(k) or {}).get("file") if isinstance(data.get(k), dict) else ""
            if not p or not os.path.isfile(p):
                data.pop(k, None)
        data[group] = {"file": fp, "size": new_size,
                       "clen": int(job.get("clen") or 0) or new_size,
                       "is_hls": str(job.get("media_type") or "") in ("hls", "dash"),
                       "title": job.get("title") or "", "key": job.get("key") or "",
                       "ts": time.time()}
        if len(data) > 800:
            keep = sorted(data, key=lambda k: float((data.get(k) or {}).get("ts") or 0), reverse=True)[:500]
            data = {k: data[k] for k in keep if k in data}
        _meta_save(DIRECT_META, data)
        if old_kept:
            _event("browser-upgraded", key=job.get("key") or "", kind=job.get("kind") or "direct",
                   site=job.get("site") or "网页视频", title=(job.get("title") or os.path.basename(fp))[:80],
                   file=fp, old_file=old_kept, msg="已保存更高清晰度版本（旧视频已保留）")
        return fp, False
    except Exception:
        return fp, False


def _run_ytstreams_job(job):
    ffmpeg = _ffmpeg_path()
    streams = job.get("streams") or {}
    vid = str(job.get("video_id") or "")
    title = job.get("title") or vid or "YouTube视频"
    hdr_extra = job.get("headers") or {}
    hdr = {
        "referer": hdr_extra.get("referer") or "https://www.youtube.com/",
        "origin": hdr_extra.get("origin") or "https://www.youtube.com",
        "user_agent": hdr_extra.get("user_agent") or "",
        "cookie": hdr_extra.get("cookie") or "",
    }
    tag = vid if re.fullmatch(r"[0-9A-Za-z_-]{11}", vid) else hashlib_sha1(vid + str(job.get("key") or ""))
    temps = []
    try:
        if "muxed" in streams:
            src = streams["muxed"]
            if not src.get("url"):
                return None, "缺少媒体直链"
            m_ext = ".webm" if "webm" in str(src.get("mime") or "").lower() else ".mp4"
            safe = _safe_title(title)
            dest = _unique_path(os.path.join(OUT, _render_save_name(
                {"title": safe, "id": tag, "site": "YouTube", "uploader": "", "date": time.strftime("%Y%m%d")},
                m_ext, "%s_%s" % (safe, tag))))
            tmp = os.path.join(ROOT, "ytstream_%s_v.part" % tag)
            temps.append(tmp)
            _download_direct(src["url"], tmp, hdr, site="YouTube",
                             page_url=hdr.get("referer") or "https://www.youtube.com/")
            shutil.move(tmp, dest)
            if not _quick_file_ok(dest, m_ext):
                try: os.remove(dest)
                except Exception: pass
                return None, "下载的视频不是有效视频文件"
            return dest, ""
        v = (streams.get("video") or {})
        a = (streams.get("audio") or {})
        if not v.get("url") or not a.get("url"):
            return None, "缺少视频或音频直链"
        if not ffmpeg:
            return None, "缺少 ffmpeg，无法合并 YouTube 音视频"
        tmp_v = os.path.join(ROOT, "ytstream_%s_v.part" % tag)
        tmp_a = os.path.join(ROOT, "ytstream_%s_a.part" % tag)
        temps += [tmp_v, tmp_a]
        _download_direct(v["url"], tmp_v, hdr, site="YouTube",
                         page_url=hdr.get("referer") or "https://www.youtube.com/")
        _download_direct(a["url"], tmp_a, hdr, site="YouTube",
                         page_url=hdr.get("referer") or "https://www.youtube.com/")
        mimes = (str(v.get("mime") or "") + " " + str(a.get("mime") or "")).lower()
        ext = ".mkv" if "webm" in mimes else ".mp4"
        out_tmp = os.path.join(ROOT, "ytstream_%s_merge%s" % (tag, ext))
        temps.append(out_tmp)
        safe = _safe_title(title)
        dest = _unique_path(os.path.join(OUT, _render_save_name(
            {"title": safe, "id": tag, "site": "YouTube", "uploader": "", "date": time.strftime("%Y%m%d")},
            ext, "%s_%s" % (safe, tag))))
        extra_out = ["-movflags", "+faststart"] if ext == ".mp4" else []
        cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", tmp_v, "-i", tmp_a,
               "-c", "copy"] + extra_out + [out_tmp]
        def _run_ffmpeg(c):
            try:
                return subprocess.run(c, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                      env=_strip_proxy_env(os.environ), timeout=600), ""
            except subprocess.TimeoutExpired:
                return None, "ffmpeg 合并超时"

        r, ferr = _run_ffmpeg(cmd)
        if ferr:
            return None, ferr
        if r.returncode != 0 or not os.path.isfile(out_tmp) or not _quick_file_ok(out_tmp, ext):
            # 尝试视频直接复制、音频转 AAC
            cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", tmp_v, "-i", tmp_a,
                   "-c:v", "copy", "-c:a", "aac", "-b:a", "192k"] + extra_out + [out_tmp]
            r, ferr = _run_ffmpeg(cmd)
            if ferr:
                return None, ferr
        if r.returncode != 0 or not os.path.isfile(out_tmp) or not _quick_file_ok(out_tmp, ext):
            err = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            return None, "ffmpeg 合并失败：" + ((err[-1] if err else "未知错误")[:150])
        shutil.move(out_tmp, dest)
        if not _quick_file_ok(dest, ext):
            try: os.remove(dest)
            except Exception: pass
            return None, "合并结果不是有效视频（可能为分片流）"
        return dest, ""
    finally:
        for p in temps:
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass


def _douyin_aweme_id(job):
    key = str(job.get("key") or "")
    if key.startswith("dy:") and key[3:].isdigit():
        return key[3:]
    url = str(job.get("url") or "")
    m = re.search(r"/(?:video|note|share/video)/(\d{8,})", url)
    if m:
        return m.group(1)
    if douyin_share is not None:
        try:
            aid = str(douyin_share.douyin_aweme_id(url) or "")
            if aid.isdigit():
                return aid
        except Exception:
            pass
    return ""


def _douyin_aid_tail_match(name, aid):
    """抖音文件名尾部匹配：_<id后8位>.mp4，或重名时 douyin_share 追加的 _2/_3.mp4。"""
    if not aid or len(aid) < 8:
        return False
    return bool(re.search(r"_" + re.escape(aid[-8:]) + r"(?:_\d+)?\.mp4$", str(name or ""), re.I))


def _douyin_desktop_file(aid, exclude=""):
    """查桌面端抓流是否已保存该抖音视频（saved_aweme.json 或 _<id后8位>.mp4）。"""
    if not aid or len(aid) < 8:
        return ""
    try:
        with open(os.path.join(ROOT, "saved_aweme.json"), "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and aid in d:
            fp = os.path.join(OUT, str(d[aid] or ""))
            if os.path.isfile(fp) and os.path.getsize(fp) > 50 * 1024 and os.path.abspath(fp) != os.path.abspath(exclude or ""):
                return fp
    except Exception:
        pass
    try:
        for n in os.listdir(OUT):
            if _douyin_aid_tail_match(n, aid):
                fp = os.path.join(OUT, n)
                try:
                    if (os.path.isfile(fp) and os.path.getsize(fp) > 50 * 1024
                            and os.path.abspath(fp) != os.path.abspath(exclude or "")):
                        return fp
                except Exception:
                    pass
    except Exception:
        pass
    return ""


def _cleanup_douyin_visible_partials(aid):
    """跳过/覆盖桌面端已保存的抖音视频时，清掉浏览器链路遗留的同视频 .part 临时文件。"""
    if not aid or len(aid) < 8:
        return []
    removed = []
    tail = re.escape(str(aid)[-8:])
    pat = re.compile(r"_" + tail + r"(?:_\d+)?(?:\.[A-Za-z0-9]+)+\.(?:part|ytdl)$", re.I)
    try:
        for n in os.listdir(OUT):
            if n.startswith(".") or not pat.search(n):
                continue
            fp = os.path.join(OUT, n)
            try:
                if os.path.isfile(fp):
                    os.remove(fp)
                    removed.append(n)
            except Exception:
                pass
    except Exception:
        pass
    if removed:
        _log({"t": _now_t(), "ts": time.time(), "event": "douyin-part-cleaned",
              "aweme_id": aid, "files": removed[:12]})
    return removed


def _douyin_desktop_activity(aid):
    """判断抖音桌面端是否正在处理同一视频（正在下载/等待确认/已触发但尚未开始写盘）。"""
    if not aid or len(aid) < 8:
        return "inactive"
    try:
        if os.path.isfile(os.path.join(OUT, "." + str(aid) + ".part")):
            return "active"
    except Exception:
        pass
    try:
        with open(AUTOLOG, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 256 * 1024))
            lines = f.read().decode("utf-8", "replace").splitlines()
        latest = None
        for ln in reversed(lines):
            try:
                d = json.loads(ln)
            except Exception:
                continue
            if isinstance(d, dict) and str(d.get("aweme_id") or "") == str(aid):
                latest = d
                break
        if latest:
            ev = str(latest.get("event") or "")
            if ev in ("saved", "skip-saved", "skip-large", "failed"):
                return "inactive"
            if ev in ("fresh-h264", "matched"):
                ts = _safe_float(latest.get("ts"), 0.0)
                if ts > 0:
                    return "active" if time.time() - ts < 600 else "inactive"
                try:
                    age = time.time() - os.path.getmtime(AUTOLOG)
                except Exception:
                    age = 9999.0
                return "active" if age < 120 else "inactive"
    except Exception:
        pass
    return "inactive"


def _wait_douyin_desktop_save(job, timeout=30.0):
    """桌面端抖音抓流可能也在保存同一视频：等它先落盘，避免浏览器链路重复下载。

    v5.0.3：初始等待扩到 15 秒（普通）/30 秒（安全），一旦看到桌面端隐藏 .part 或
    auto_log 的 fresh-h264/matched 活跃信号就自动延长等待，直到 saved/failed 或上限。
    历史 bug：固定等 6 秒，而桌面端下载常需 20-40 秒，导致同一视频被两条链路同时下载。
    """
    aid = _douyin_aweme_id(job)
    if not aid:
        return ""
    fp = _douyin_desktop_file(aid)
    if fp:
        _cleanup_douyin_visible_partials(aid)
        return fp
    _event("browser-progress", key=job.get("key"), site="抖音", title=(job.get("title") or "抖音视频")[:60],
           msg="等待抖音自动保存结果（避免重复保存）…")
    t_start = time.time()
    deadline = t_start + max(0.0, float(timeout or 0))
    hard_deadline = t_start + max(float(_DOUYIN_WAIT_MAX_SEC), max(0.0, float(timeout or 0)))
    while time.time() < deadline:
        time.sleep(1.0)
        fp = _douyin_desktop_file(aid)
        if fp:
            _cleanup_douyin_visible_partials(aid)
            return fp
        if _douyin_desktop_activity(aid) == "active":
            deadline = min(hard_deadline, time.time() + 5.0)
    return ""


def _cleanup_stale_output_partials():
    """worker 启动时只清理本模块内部临时目录里的 ytstream_*.part。
    保存目录中的 .part/.ytdl/.part-frag 可能是用户上次未下载完的任务（可续传）或其它程序的文件，
    启动时一律保留；单个任务失败时只清理该任务本次新产生的临时文件（_cleanup_partial_files）。"""
    removed = []
    try:
        for n in os.listdir(ROOT):
            low = n.lower()
            if low.startswith("ytstream_") and low.endswith(".part"):
                fp = os.path.join(ROOT, n)
                try:
                    if os.path.isfile(fp):
                        os.remove(fp)
                        removed.append(n)
                except Exception:
                    pass
    except Exception:
        pass
    if removed:
        _log({"t": _now_t(), "ts": time.time(), "event": "stale-parts-cleaned",
              "count": len(removed), "files": removed[:20]})
    return removed


def _save_extracted_result(res, job, site="", site_id="", title="", hdr=None, label="原生适配"):
    """下载原生/兜底解析结果：单视频沿用旧逻辑；多条目图集/合集逐条保存全部条目。
    返回 (first_filepath, error)。至少成功保存一个条目即视为成功，其余条目失败会继续尝试并记录日志。"""
    if site_extractors is None or not isinstance(res, dict):
        return "", "解析结果异常"
    entries = res.get("entries")
    if not isinstance(entries, list) or not entries:
        entries = [res]
    usable = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        st = site_extractors.best_stream(entry)
        if st and st.get("url"):
            usable.append((entry, st))
    if not usable:
        return "", "解析结果未返回可用媒体流"
    multi = len(usable) > 1
    parent_title = str(res.get("title") or title or "")
    parent_id = str(res.get("id") or "")
    parent_author = str(res.get("author") or "")
    key = job.get("key") or ""
    hdr = dict(hdr or {})
    files = []
    last_err = ""
    seen_bases = set()
    for idx, (entry, st) in enumerate(usable):
        etitle = str(entry.get("title") or parent_title or title or "")
        eid = str(entry.get("id") or parent_id or "")
        eauthor = str(entry.get("author") or parent_author or "")
        default_base = "_".join([x for x in (etitle, eid) if x])[:100] or "视频"
        if multi and not eid:
            default_base = "%s_%02d" % ((etitle or "视频")[:90], idx + 1)
        fields = {"title": etitle, "id": eid, "site": site or site_id,
                  "uploader": eauthor, "date": time.strftime("%Y%m%d")}
        out_base = _render_save_name(fields, "", default_base)
        if out_base in seen_bases:
            out_base = _render_save_name(fields, "", default_base, suffix="_%02d" % (idx + 1))
        seen_bases.add(out_base)
        if multi:
            _event("browser-progress", key=key, site=site or site_id,
                   title=(title or etitle or res.get("title") or "")[:60],
                   msg="%s：正在保存第 %d/%d 项…" % (label, idx + 1, len(usable)))
        fp, err = _run_ytdlp(
            st["url"], title_hint=etitle or title, site=site,
            referer=st.get("referer") or hdr.get("referer") or "",
            user_agent=st.get("user_agent") or hdr.get("user_agent") or "",
            extra_kind="page", progress_key=job.get("key"), site_id=site_id,
            out_base=out_base or "", stream_headers=site_extractors.ytdlp_header_args(st))
        if fp and _repair_file(fp):
            files.append(fp)
            if multi:
                _event("browser-progress", key=key, site=site or site_id,
                       title=(title or etitle or res.get("title") or "")[:60],
                       file=fp,
                       msg="%s：已保存第 %d/%d 项：%s" % (label, idx + 1, len(usable), os.path.basename(fp)))
        else:
            last_err = str(err or "下载失败")
            _log({"t": _now_t(), "event": "native-entry-miss", "site": site_id or site,
                  "key": key, "index": idx + 1, "total": len(usable), "err": last_err[:120]})
    if files:
        return files[0], ""
    return "", last_err or "下载失败"


def _run_page_job(job):
    url = job.get("url") or ""
    site = job.get("site") or ""
    title = job.get("title") or ""
    hdr = job.get("headers") or {}
    # 抖音：优先原生无水印解析
    if site == "抖音" and douyin_share is not None:
        try:
            # 桌面端抓流可能已保存过同一个抖音视频（文件名尾部 _<id后8位>.mp4），避免重复
            aid = ""
            try:
                aid = douyin_share.douyin_aweme_id(url)
            except Exception:
                aid = ""
            if aid and len(aid) >= 8:
                try:
                    for n in os.listdir(OUT):
                        if _douyin_aid_tail_match(n, aid):
                            fp0 = os.path.join(OUT, n)
                            if os.path.getsize(fp0) > 50 * 1024:
                                _cleanup_douyin_visible_partials(aid)
                                return fp0, ""
                except Exception:
                    pass
            handled = False
            try:
                handled = bool(douyin_share.is_douyin_video_url(url))
            except Exception:
                handled = "douyin.com" in url
            if handled:
                os.makedirs(OUT, exist_ok=True)
                try:
                    _dy_cookie = _cookie_header_for_url(url, page_url=url, site_id="douyin", site="抖音")
                except Exception:
                    _dy_cookie = ""
                res = douyin_share.download_douyin_share(
                    url, OUT,
                    on_line=lambda m: _event("browser-progress", key=job.get("key"), site="抖音",
                                             title=(title or "抖音视频")[:60], msg=str(m)[:80]),
                    on_progress=lambda p: None,
                    cookie=_dy_cookie or "")
                if isinstance(res, (tuple, list)) and len(res) >= 4:
                    ok, msg, path = bool(res[1]), str(res[2] or ""), str(res[3] or "")
                else:
                    ok, msg, path = False, "原生解析返回异常", ""
                if ok and path and _repair_file(path):
                    return path, ""
                if msg:
                    _event("browser-progress", key=job.get("key"), site=site, title=(title or url)[:60],
                           msg="原生无水印解析未成功，改用 yt-dlp：" + msg[:80])
                # 原生失败则继续尝试 yt-dlp
        except Exception as e:
            _event("browser-progress", key=job.get("key"), site=site, title=(title or url)[:60],
                   msg="原生解析异常，改用 yt-dlp：" + repr(e)[:80])
    # v4.3.0：只有 yt-dlp 未覆盖/更弱的站点（抖音/快手/好看，以及海外 Threads/OK.ru/Kwai/Triller）
    # 才原生优先；B站/腾讯/AcFun/微博/小红书/西瓜/YouTube/TikTok 等直接走 yt-dlp 完整提取器（避免降级），
    # 海外 yt-dlp 失败后再由下方 extract_fallback() 走移植的二级原生兜底。
    if site_extractors is not None and _flag("native_site_adapters") and not _is_bili_page_url(url):
        _nx_sid = job.get("site_id") or ""
        try:
            if not _nx_sid:
                _nx_sid = site_extractors.detect_site(url)
            if (_nx_sid and site_extractors.uses_native(_nx_sid, "video")
                    and not site_extractors.is_live_url(url, _nx_sid)):
                _nx_hdr = dict(hdr or {})
                if _sanitize_active():
                    _nx_hdr = _sanitize_headers(_nx_hdr)
                _nx_cookie = ""
                try:
                    _nx_cookie = _cookie_header_for_url(url, page_url=url, site_id=_nx_sid, site=site)
                except Exception:
                    _nx_cookie = ""
                _nx_proxy = ""
                try:
                    _nx_proxy = _proxy_for_request(url)
                except Exception:
                    _nx_proxy = ""
                _nx = site_extractors.extract(url, site_id=_nx_sid, cookie=_nx_cookie,
                                              timeout=10.0, proxy=_nx_proxy)
                _nx_st = site_extractors.best_stream(_nx) if isinstance(_nx, dict) and _nx.get("ok") else None
                if _nx_st:
                    _nx_title = str(_nx.get("title") or title or "")
                    _event("browser-progress", key=job.get("key"), site=site or _nx_sid,
                           title=(title or _nx_title or url)[:60],
                           msg=site_extractors.summarize(_nx)[:90])
                    fp, err = _save_extracted_result(
                        _nx, job, site=site, site_id=_nx_sid, title=title, hdr=_nx_hdr,
                        label="原生适配")
                    if fp:
                        return fp, ""
                    _event("browser-progress", key=job.get("key"), site=site or _nx_sid,
                           title=(title or _nx_title or url)[:60],
                           msg="原生适配直链下载失败，回退 yt-dlp 通用解析…")
                elif isinstance(_nx, dict) and _nx.get("error"):
                    _log({"t": _now_t(), "event": "native-adapter-miss", "site": _nx_sid,
                          "key": job.get("key") or "", "err": str(_nx.get("error"))[:120]})
        except Exception as e:
            _log({"t": _now_t(), "event": "native-adapter-error", "site": _nx_sid,
                  "key": job.get("key") or "", "err": repr(e)[:120]})
    # 其余页面（yt-dlp 覆盖的站点、原生站点未命中、百度好看等）统一交给 yt-dlp。
    # v4.2.0：任务里没带 site_id 时按 URL 推断，保证 yt-dlp 拿到正确的站点适配（Cookie/请求头/格式）。
    _final_sid = job.get("site_id") or ""
    if not _final_sid and site_extractors is not None:
        try:
            _final_sid = site_extractors.detect_site(url)
        except Exception:
            _final_sid = ""
    fp, err = _run_ytdlp(url, title_hint=title, site=site, referer=hdr.get("referer") or url,
                         user_agent=hdr.get("user_agent") or "", extra_kind="page",
                         progress_key=job.get("key"), site_id=_final_sid)
    if fp and _repair_file(fp):
        return fp, ""
    _orig_err = err or "下载失败"
    # v4.3.0：海外站点主引擎 yt-dlp 失败/未命中后，尝试 lux/DTDA/DLR 移植的原生兜底或通用页面兜底
    if site_extractors is not None and _flag("native_site_adapters") and not _is_bili_page_url(url):
        _fb_eligible = False
        try:
            if _final_sid:
                _fb_eligible = bool(site_extractors.has_fallback_extractor(_final_sid, "video")
                                    and not site_extractors.is_live_url(url, _final_sid))
            else:
                _fb_eligible = bool(site_extractors.is_overseas_url(url))
        except Exception:
            _fb_eligible = False
        if _fb_eligible:
            try:
                _fb_cookie = ""
                try:
                    _fb_cookie = _cookie_header_for_url(url, page_url=url, site_id=_final_sid, site=site)
                except Exception:
                    _fb_cookie = ""
                _fb_proxy = ""
                try:
                    _fb_proxy = _proxy_for_request(url)
                except Exception:
                    _fb_proxy = ""
                _fb = site_extractors.extract_fallback(url, site_id=_final_sid, cookie=_fb_cookie,
                                                       timeout=10.0, proxy=_fb_proxy)
                _fb_st = site_extractors.best_stream(_fb) if isinstance(_fb, dict) and _fb.get("ok") else None
                if _fb_st and _fb_st.get("url"):
                    _fb_title = str(_fb.get("title") or title or "")
                    _event("browser-progress", key=job.get("key"), site=site or _final_sid,
                           title=(title or _fb_title or url)[:60],
                           msg=site_extractors.summarize(_fb)[:90])
                    _bp, _berr = _save_extracted_result(
                        _fb, job, site=site, site_id=_final_sid, title=title, hdr=hdr,
                        label="站点原生兜底")
                    if _bp:
                        return _bp, ""
                    _log({"t": _now_t(), "event": "native-fallback-download-miss",
                          "site": _final_sid, "key": job.get("key") or "",
                          "err": str(_berr or "")[:120]})
                    return None, (_orig_err + "\n" + (_berr or "原生兜底直链下载失败")).strip()
                if isinstance(_fb, dict) and _fb.get("error"):
                    _log({"t": _now_t(), "event": "native-fallback-miss", "site": _final_sid,
                          "key": job.get("key") or "", "err": str(_fb.get("error"))[:120]})
            except Exception as e:
                _log({"t": _now_t(), "event": "native-fallback-error", "site": _final_sid,
                      "key": job.get("key") or "", "err": repr(e)[:120]})
    return None, _orig_err


def _direct_existing_duplicate(job):
    """页面任务刚保存了同一视频（标题前缀一致且字节数完全相同）时，通用直链兜底任务直接跳过，
    避免同一视频同时留下「_BV号/页面标题」和「_hash」两份内容相同的文件。"""
    try:
        if (job.get("kind") or "") != "direct":
            return ""
        try:
            clen = int(job.get("clen") or 0)
        except Exception:
            clen = 0
        if clen < 30 * 1024:
            return ""
        title = _safe_title(job.get("title") or "", "")
        if not title:
            return ""
        prefix = title[:10]
        now = time.time()
        try:
            names = os.listdir(OUT)
        except Exception:
            return ""
        for n in names:
            low = n.lower()
            if not low.endswith((".mp4", ".mkv", ".webm")):
                continue
            fp = os.path.join(OUT, n)
            try:
                if not os.path.isfile(fp):
                    continue
                if now - os.path.getmtime(fp) > 1800:
                    continue
                if os.path.getsize(fp) != clen:
                    continue
            except Exception:
                continue
            base = os.path.splitext(n)[0]
            if base.startswith(prefix) or prefix in base:
                return fp
        return ""
    except Exception:
        return ""


def process_job(job):
    key = job.get("key") or ""
    kind = job.get("kind") or "page"
    url = job.get("url") or ""
    site = job.get("site") or ""
    title = job.get("title") or ""
    # 站点黑白名单（v4.0.0）：黑名单站点 / 不在白名单的站点直接跳过，不联网不下载
    _sf_why = _site_filter_hit(job)
    if _sf_why:
        _event("browser-skip", key=key, kind=kind, site=site, title=(title or url)[:80], why=_sf_why)
        return {"status": "skipped", "file": "", "ts": time.time(), "job_ts": job.get("ts") or 0}
    # 直播流：录制（默认不限时）+ 后台线程执行（见 _classify_live_job/_process_live_job）
    if not job.get("_live_classified"):
        live_info = _classify_live_job(job)
        if live_info:
            return _process_live_job(job, live_info)
    # 抖音与桌面客户端抓流去重：桌面端正在保存/已保存时，浏览器链路直接跳过，避免同一视频存两份
    if kind == "page" and site == "抖音" and DOUYIN_CAPTURE:
        native_fp = _wait_douyin_desktop_save(job, timeout=_DOUYIN_WAIT_SEC)
        if native_fp:
            try:
                _cleanup_douyin_visible_partials(_douyin_aweme_id(job))
            except Exception:
                pass
            _event("browser-skip", key=key, kind=kind, site=site,
                   title=(title or os.path.basename(native_fp))[:80], file=native_fp,
                   why="抖音桌面端已保存，跳过重复下载")
            return {"status": "skipped", "file": native_fp, "ts": time.time(), "job_ts": job.get("ts") or 0}
    # YouTube 去重 / 清晰度升级：
    # 同一个视频可能同时有 yt-dlp 页面任务和 googlevideo 直链兜底任务；页面任务最优，
    # 直链兜底之间则允许「更高清晰度」覆盖旧文件（切清晰度后不会还停留在低清）。
    yt_existing = ""
    yt_allow_upgrade = False
    yt_vid = ""
    yt_preserved = ""
    yt_old_original = ""
    if site == "YouTube" or kind == "ytstreams":
        yvid = _yt_video_id_from_job(job)
        yt_vid = yvid
        existing = _yt_existing_file(yvid)
        if existing:
            rec = _yt_saved_record(yvid, existing)
            old_kind = (rec or {}).get("kind") or ""
            old_rank = int((rec or {}).get("rank") or 0)
            new_rank = _yt_job_rank(job)
            if rec and kind == "ytstreams" and old_kind == "ytstreams" and new_rank > old_rank:
                yt_allow_upgrade = True
            elif rec and kind == "page" and old_kind == "ytstreams":
                yt_allow_upgrade = True
            if yt_allow_upgrade:
                yt_existing = existing
                # 升级前先把旧文件改名保护：下载失败可原样恢复；关闭替换时这就是保留的旧版；
                # 开启替换时下载成功后再清理旧版，始终只留一份。
                if not _inside_out(existing):
                    _event("browser-skip", key=key, kind=kind, site="YouTube",
                           title=(title or os.path.basename(existing))[:80], file=existing,
                           why="旧视频路径不在保存目录，跳过升级")
                    return {"status": "skipped", "file": existing, "ts": time.time(), "job_ts": job.get("ts") or 0}
                try:
                    preserved = _variant_path(existing, "旧版")
                    os.replace(existing, preserved)
                    yt_preserved = preserved
                    yt_old_original = existing
                except Exception as e_bak:
                    _event("browser-skip", key=key, kind=kind, site="YouTube",
                           title=(title or os.path.basename(existing))[:80], file=existing,
                           why="无法备份旧视频，已跳过升级：" + repr(e_bak)[:80])
                    return {"status": "skipped", "file": existing, "ts": time.time(), "job_ts": job.get("ts") or 0}
                _event("browser-progress", key=key, kind=kind, site="YouTube",
                       title=(title or os.path.basename(existing))[:80],
                       msg=("检测到更高清晰度，开始升级替换旧文件…" if REPLACE_OLD_ON_UPGRADE
                            else "检测到更高清晰度，开始下载高清版（旧视频会保留）…"))
            else:
                _event("browser-skip", key=key, kind=kind, site="YouTube",
                       title=(title or os.path.basename(existing))[:80], file=existing,
                       why="该 YouTube 视频已保存，跳过重复下载")
                return {"status": "skipped", "file": existing, "ts": time.time(), "job_ts": job.get("ts") or 0}
    # 通用直链：同一观看页（同一视频）已有文件时，已知更小/同大的清晰度直接跳过，避免多份低清文件
    if kind == "direct":
        dup_fp = _direct_existing_duplicate(job)
        if dup_fp:
            _event("browser-skip", key=key, kind=kind, site=site,
                   title=(title or os.path.basename(dup_fp))[:80], file=dup_fp,
                   why="页面任务已保存同一视频，跳过重复直链下载")
            return {"status": "skipped", "file": dup_fp, "ts": time.time(),
                    "job_ts": job.get("ts") or 0}
        drec = _direct_group_skip(job.get("group") or "", job.get("clen") or 0,
                                  str(job.get("media_type") or "") in ("hls", "dash"), new_key=key)
        if drec:
            _event("browser-skip", key=key, kind=kind, site=site,
                   title=(title or os.path.basename(drec.get("file") or ""))[:80],
                   file=drec.get("file") or "", why="同一视频已有相同或更高清晰度版本，跳过重复下载")
            return {"status": "skipped", "file": drec.get("file") or "", "ts": time.time(),
                    "job_ts": job.get("ts") or 0}
    t0 = time.time()
    _event("browser-start", key=key, kind=kind, site=site, title=(title or url)[:80])
    err = ""
    fp = None
    try:
        if kind == "page":
            fp, err = _run_page_job(job)
        elif kind == "direct":
            fp, err = _save_direct_job(job)
        elif kind == "ytstreams":
            fp, err = _run_ytstreams_job(job)
        else:
            err = "未知任务类型：" + str(kind)
    except Exception as e:
        err = _humanize_error(repr(e))
        fp = None
    if fp and os.path.isfile(fp):
        if kind in ("direct", "ytstreams"):
            try:
                _pp_files = _apply_postprocess(fp, info={"id": job.get("video_id") or "", "webpage_url": job.get("page_url") or job.get("url") or ""})
                if _pp_files and os.path.isfile(_pp_files[0]):
                    fp = _pp_files[0]
            except Exception:
                pass
        # 抓流期间桌面端恰好也保存了同一个抖音视频：删掉本次多出来的一份
        if site == "抖音":
            aid = _douyin_aweme_id(job)
            other = _douyin_desktop_file(aid, exclude=fp)
            if other:
                try:
                    if os.path.abspath(fp) != os.path.abspath(other):
                        os.remove(fp)
                except Exception:
                    pass
                try:
                    _cleanup_douyin_visible_partials(aid)
                except Exception:
                    pass
                fp = other
        # YouTube：更高清晰度下载成功后，按开关决定替换旧文件或保留旧版另存高清
        if site == "YouTube" or kind == "ytstreams":
            try:
                if yt_allow_upgrade and yt_existing:
                    old_fp = yt_old_original or yt_existing
                    if REPLACE_OLD_ON_UPGRADE:
                        placed = True
                        if os.path.normcase(os.path.abspath(fp)) != os.path.normcase(os.path.abspath(old_fp)):
                            placed = False
                            try:
                                if os.path.exists(old_fp):
                                    os.remove(old_fp)
                                os.replace(fp, old_fp)
                                fp = old_fp
                                placed = True
                            except Exception as e2:
                                _event("browser-progress", key=key, kind=kind, site="YouTube",
                                       title=(title or os.path.basename(fp))[:80],
                                       msg="升级改为替换旧文件名失败（新旧版本都已保留）：" + repr(e2)[:100])
                        if placed:
                            if yt_preserved and os.path.isfile(yt_preserved):
                                try:
                                    os.remove(yt_preserved)
                                except Exception:
                                    pass
                            _event("browser-upgraded", key=key, kind=kind, site="YouTube",
                                   title=(title or os.path.basename(fp))[:80], file=fp,
                                   msg="已用更高清晰度版本替换旧文件")
                        else:
                            _event("browser-upgraded", key=key, kind=kind, site="YouTube",
                                   title=(title or os.path.basename(fp))[:80], file=fp,
                                   old_file=yt_preserved or "",
                                   msg="已保存更高清晰度版本（旧版保留）")
                    else:
                        _event("browser-upgraded", key=key, kind=kind, site="YouTube",
                               title=(title or os.path.basename(fp))[:80], file=fp,
                               old_file=yt_preserved or "",
                               msg="已保存更高清晰度版本（旧视频已保留）")
                if yt_vid or _yt_video_id_from_job(job):
                    _yt_record_saved(yt_vid or _yt_video_id_from_job(job), fp, job)
            except Exception:
                pass
        # 通用直链/流媒体：同一观看页只保留体积更大（更清晰）的一份
        if kind == "direct":
            try:
                new_fp, kept_old = _direct_group_commit(job, fp)
            except Exception as e:
                err = _humanize_error("保存结果处理异常：" + repr(e))
                fp = None
            else:
                if kept_old:
                    _event("browser-skip", key=key, kind=kind, site=site,
                           title=(title or os.path.basename(new_fp))[:80], file=new_fp,
                           why="同一视频已有相同或更高清晰度版本，跳过重复下载")
                    return {"status": "skipped", "file": new_fp, "ts": time.time(), "job_ts": job.get("ts") or 0}
                fp = new_fp
        if fp:
            try:
                sz = os.path.getsize(fp)
            except Exception as e:
                err = _humanize_error(repr(e))
                fp = None
        if fp:
            secs = round(time.time() - t0, 1)
            _event("browser-saved", key=key, kind=kind, site=site, title=(title or os.path.basename(fp))[:80],
                   file=fp, bytes=sz, size_text=_fmt_bytes(sz), secs=secs)
            _history_append(site, title or os.path.basename(fp), fp, kind,
                            job.get("url") or job.get("page_url") or "", "saved")
            return {"status": "saved", "file": fp, "ts": time.time(), "job_ts": job.get("ts") or 0}
    if yt_preserved and yt_old_original:
        restored = _restore_yt_preserved(yt_preserved, yt_old_original)
        _event("browser-progress", key=key, kind=kind, site="YouTube",
               title=(title or os.path.basename(yt_old_original))[:80],
               msg=("升级下载失败，已恢复旧视频" if restored else
                    "升级下载失败，旧视频已保留为：" + os.path.basename(yt_preserved)))
    err = err or "下载失败"
    _event("browser-failed", key=key, kind=kind, site=site, title=(title or url)[:80], url=url[:200], err=err)
    _history_append(site, title or url, "", kind, url, "failed", err=err)
    return {"status": "failed", "err": err, "ts": time.time(), "job_ts": job.get("ts") or 0}


def _load_state():
    try:
        with open(STATE, "r", encoding="utf-8") as f:
            s = json.load(f)
        if isinstance(s, dict) and isinstance(s.get("processed"), dict):
            return s
    except Exception:
        pass
    return {"processed": {}}


def _save_state(state):
    with _STATE_LOCK:
        try:
            proc = state.get("processed") or {}
            if len(proc) > 3000:
                # 优先保留已保存记录，其次保留最近记录（容忍异常状态中的损坏时间戳/非字典值）
                items = sorted(proc.items(), key=lambda kv: (
                    isinstance(kv[1], dict) and kv[1].get("status") == "saved",
                    _safe_float(kv[1].get("ts"), 0.0) if isinstance(kv[1], dict) else 0.0,
                ), reverse=True)
                state["processed"] = dict(items[:2200])
            tmp = STATE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False)
            os.replace(tmp, STATE)
        except Exception:
            pass


def _should_skip_by_task(tid, job, legacy_no_rid=False):
    """任务库/删除账本侧的防重放：processed 丢失或重启时，已结束/已移除的旧 job 不会重新下载。"""
    if _task_store is None or not tid:
        return False
    try:
        jts = float(job.get("ts") or 0)
    except Exception:
        jts = 0.0
    # 持久抑制账本不受 processed 裁剪影响；按 job.ts <= 删除/取消时间 判定，
    # 因此删除后用户立即重播产生的新 job（ts 更新）不会被误杀。
    try:
        _keys = [str(tid or "").strip(), str(job.get("key") or "").strip(),
                 str(job.get("task_id") or "").strip()]
        _keys = [k for k in dict.fromkeys(_keys) if k]
        _tomb = _task_store.tombstone_times(_keys) if _keys else {}
        if _tomb and any(jts <= float(dt or 0.0) + 1e-3 for dt in _tomb.values()):
            return True
    except Exception:
        pass
    if not _task_flags_on():
        return False
    try:
        t = _task_store.get_task(tid) or {}
    except Exception:
        return False
    if not t:
        return False
    st = str(t.get("status") or "")
    jrid = str(job.get("run_id") or "").strip()
    trid = str(t.get("run_id") or "").strip()
    if jrid and trid and jrid != trid:
        return True
    try:
        attempt = int(t.get("attempt") or 0)
    except Exception:
        attempt = 0
    if (not jrid) and trid and attempt > 0 and st in ("queued", "downloading", "recording", "paused"):
        # 重试后的新 run 已登记 run_id；历史旧 job 没有 run_id，不能再跑一遍
        return True
    if legacy_no_rid and trid and st in ("queued", "waiting", "paused"):
        # 旧版本 job 行没有 run_id；若任务已被新捕获/新重试刷新到更新的 run，旧历史行不能再抢跑
        try:
            tts_u = float(t.get("updated") or t.get("ts") or 0)
        except Exception:
            tts_u = 0.0
        if tts_u > jts + 0.5:
            return True
    if st == "saved":
        tts = float(t.get("finished") or t.get("updated") or t.get("ts") or 0)
        return jts <= tts + 1e-6
    if st in ("failed", "skipped", "cancelled"):
        tts = float(t.get("finished") or t.get("updated") or t.get("ts") or 0)
        return jts <= tts + 1e-6
    return False


def _should_skip(rec, job):
    if not isinstance(rec, dict):
        return False
    if rec.get("status") == "recording":
        # 录制中不靠旧状态跳过（活动中的重复任务由 _LIVE_ACTIVE 拦住）；
        # 若 worker 在录制中途正常重启，旧记录不应让这条直播永远卡在 recording。
        return False
    if rec.get("status") == "saved":
        # 直播：保存记录对应的是上一场直播；同一频道/页面下一场直播是新任务（job_ts 更新），
        # 即使旧录像文件仍在也必须重新录制。回放历史任务（job_ts 相同或更旧）仍然跳过。
        if rec.get("live"):
            try:
                return float(job.get("ts") or 0) <= float(rec.get("job_ts") or rec.get("ts") or 0) + 1e-6
            except Exception:
                return True
        fp = rec.get("file") or ""
        if fp and os.path.isfile(fp) and os.path.getsize(fp) > 30 * 1024:
            return True
        # 成品已被删除：只有比这条保存记录更新的任务（用户重新观看产生的新任务）才重新下载；
        # 服务重启时回放历史任务（同一 job_ts）不能把用户删掉的旧视频全部重新下载一遍。
        try:
            return float(job.get("ts") or 0) <= float(rec.get("job_ts") or rec.get("ts") or 0) + 1e-6
        except Exception:
            return True
    # 失败记录：同一条任务（job_ts 相同或更旧）不再反复重试；用户重新播放产生新任务再试
    try:
        if float(rec.get("job_ts") or 0) >= float(job.get("ts") or 0) - 1e-6:
            return True
    except Exception:
        return True
    return False


# ======================================================================
# 哔哩哔哩桌面客户端监听（不经过代理）
#   实测 B站 PC 客户端（Electron）会用自己的网络配置覆盖 --proxy-server，
#   因此不强行代理它，而是监听它自己写出的运行日志：
#     · logs/main.log    → “Open player window: {bvid, p...}”（用户打开视频/番剧）
#     · logs/request.log → 播放器实际拉取的媒体流地址（含 cid，可识别分 P/合集切换）
#   识别到后写入同一个 browser_jobs.jsonl，由本 worker 用 yt-dlp 下载到保存目录。
# ======================================================================
BILI_CAPTURE = os.environ.get("DY_BILI_CAPTURE", "0").strip() == "1"
BILI_HB = os.path.join(ROOT, "bili_watch.hb")
BILI_OPEN_RE = re.compile(r"Open player window:\s*(\{.*\})\s*$")
BILI_CID_RE = re.compile(r"/upgcxcode/(?:\d+/){2}(\d{6,})/")
_BILI_JOBS_LOCK = threading.Lock()
_BILI_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


def _bili_log_paths():
    ud = (os.environ.get("DY_BILI_USER_DIR") or "").strip()
    if not ud:
        ud = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "bilibili")
    md = (os.environ.get("DY_BILI_MAIN_LOG") or "").strip() or os.path.join(ud, "logs", "main.log")
    rq = (os.environ.get("DY_BILI_REQ_LOG") or "").strip() or os.path.join(ud, "logs", "request.log")
    return md, rq


def _bili_http_json(url, timeout=4.5):
    try:
        import proxy_transport
        op = proxy_transport.build_opener(
            "", handlers=[urllib.request.HTTPSHandler(context=_ssl_context())])
        req = urllib.request.Request(url, headers={
            "User-Agent": _BILI_UA, "Referer": "https://www.bilibili.com/", "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate"})
        with op.open(req, timeout=timeout) as r:
            raw = _decode_http_body(r.read(2 * 1024 * 1024), r.headers)
            return json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return None


def _bili_enqueue(key, url, title="", via=""):
    """追加一条 B站下载任务到 browser_jobs.jsonl（与网页视频任务同一队列）。"""
    try:
        job = {
            "key": key, "kind": "page", "url": url, "site": "B站",
            "title": title or "", "headers": {"referer": "https://www.bilibili.com/"},
            "ts": time.time(), "via": "bili-desktop" + ((":" + via) if via else ""),
        }
        line = json.dumps(job, ensure_ascii=False) + "\n"
        os.makedirs(ROOT, exist_ok=True)
        with _BILI_JOBS_LOCK:
            # 防止浏览器插件异常退出留下的无换行残行把新任务粘成一条坏 JSON
            need_nl = False
            try:
                if os.path.isfile(JOBS) and os.path.getsize(JOBS) > 0:
                    with open(JOBS, "rb") as rf:
                        rf.seek(-1, os.SEEK_END)
                        need_nl = rf.read(1) != b"\n"
            except Exception:
                need_nl = False
            with open(JOBS, "a", encoding="utf-8") as f:
                if need_nl:
                    f.write("\n")
                f.write(line)
                f.flush()
        _event("browser-queued", key=key, kind="page", site="B站",
               title=(title or url)[:90], via="bili-desktop")
        return True
    except Exception as e:
        _event("worker-error", err="bili enqueue: " + repr(e)[:160])
        return False


class BiliLogWatcher:
    """处理 worker 启动之后新产生的日志，不把历史观看记录刷下来；
    启动时只读取 main.log 末尾最近一次“打开视频”状态，用于接管开启前已在播放的当前会话。"""

    def __init__(self):
        self.main_path, self.req_path = _bili_log_paths()
        self.main_off = self._size(self.main_path)
        self.req_off = self._size(self.req_path)
        self.last_ugc = {"bvid": "", "page": 1, "ts": 0.0}
        self.last_ogv = {"season": 0, "ts": 0.0}
        self.view_cache = {}    # bvid -> {ts, title, cid_map}
        self.view_fail = {}     # bvid -> ts（接口失败/限流时短暂退避）
        self.ogv_cache = {}     # season -> {ts, cid_map}
        self.ogv_fail = {}      # season -> ts
        self.pending_cids = {}  # cid -> ts（等待 view 缓存/主日志就绪）
        self.seen_cids = {}     # cid -> ts（短时间内去重）
        self.last_enq = {}      # key -> ts
        self.opened_keys = {}   # key -> ts（客户端打开时已入队的视频，媒体 cid 短时间内不再重复入队）
        self.last_hb = 0.0
        self.last_notes = 0.0
        self._restore_last_open()

    def _restore_last_open(self):
        """只扫描 main.log 末尾 256KB，恢复“当前正在看的视频/番剧”上下文；不会入队历史任务。"""
        try:
            sz = self._size(self.main_path)
            if sz <= 0:
                return
            with open(self.main_path, "rb") as f:
                f.seek(max(0, sz - 256 * 1024))
                data = f.read()
            for ln in reversed(data.decode("utf-8", "replace").splitlines()):
                m = BILI_OPEN_RE.search(ln)
                if not m:
                    continue
                try:
                    obj = json.loads(m.group(1))
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                typ = str(obj.get("type") or "").lower()
                now = time.time()
                if typ == "ugc":
                    bvid = self._norm_bv(obj.get("bvid") or "")
                    if not bvid:
                        continue
                    try:
                        pno = max(1, int(obj.get("p") or 1))
                    except Exception:
                        pno = 1
                    self.last_ugc = {"bvid": bvid, "page": pno, "ts": now}
                    self.last_ogv = {"season": 0, "ts": 0.0}
                    return
                if typ in ("ogv", "pgc", "bangumi"):
                    try:
                        season = int(obj.get("seasonId") or obj.get("season_id") or 0)
                    except Exception:
                        season = 0
                    if season:
                        self.last_ogv = {"season": season, "ts": now}
                        self.last_ugc = {"bvid": "", "page": 1, "ts": 0.0}
                        return
        except Exception:
            pass

    @staticmethod
    def _size(p):
        try:
            return os.path.getsize(p) if os.path.isfile(p) else 0
        except Exception:
            return 0

    def _read_new(self, path, off):
        try:
            if not os.path.isfile(path):
                return [], 0
            sz = os.path.getsize(path)
            if sz < off:
                off = 0
            if sz <= off:
                return [], off
            with open(path, "rb") as f:
                f.seek(off)
                data = f.read(min(sz - off, 4 * 1024 * 1024))
            cut = data.rfind(b"\n")
            if cut < 0:
                if len(data) >= 4 * 1024 * 1024:
                    # 单行异常长：丢弃这段防止读取位置永远卡住
                    return [], off + len(data)
                return [], off
            consumed = data[:cut + 1]
            return consumed.decode("utf-8", "replace").splitlines(), off + len(consumed)
        except Exception:
            return [], off

    @staticmethod
    def _norm_bv(s):
        s = str(s or "").strip()
        if len(s) == 12 and s[:2].lower() == "bv" and re.fullmatch(r"[0-9A-Za-z]{10}", s[2:]):
            s = "BV" + s[2:]
        return s if re.fullmatch(r"BV[0-9A-Za-z]{10}", s) else ""

    def _note(self, ev, msg):
        now = time.time()
        if now - self.last_notes >= 3.0:
            self.last_notes = now
            _event(ev, msg=msg)

    def _enqueue_once(self, key, url, title="", via="", gap=6.0):
        now = time.time()
        if now - float(self.last_enq.get(key) or 0) < gap:
            return
        self.last_enq[key] = now
        _bili_enqueue(key, url, title=title, via=via)

    def _get_view_map(self, bvid, force=False):
        now = time.time()
        ent = self.view_cache.get(bvid)
        if ent and not force and now - ent.get("ts", 0) < 600:
            return ent
        if not force and now - float(self.view_fail.get(bvid) or 0) < 8:
            return ent
        j = _bili_http_json("https://api.bilibili.com/x/web-interface/view?bvid=" + urllib.parse.quote(bvid))
        if not isinstance(j, dict) or j.get("code") != 0:
            self.view_fail[bvid] = now
            return ent
        d = j.get("data") or {}
        title = str(d.get("title") or "")
        cmap = {}
        # 1) 分 P 视频：pages[].cid → (bvid, page)
        for pg in d.get("pages") or []:
            try:
                cid = str(pg.get("cid") or "")
                pno = int(pg.get("page") or 1)
                ptitle = str(pg.get("part") or title)
                if cid:
                    cmap[cid] = (bvid, pno, ptitle)
            except Exception:
                continue
        # 2) 合集/系列（ugc_season）：每一集可能是独立视频，也可能是多 P
        ug = d.get("ugc_season")
        if isinstance(ug, dict):
            for sec in ug.get("sections") or []:
                for ep in sec.get("episodes") or []:
                    try:
                        eb = self._norm_bv(ep.get("bvid") or "")
                        if not eb:
                            continue
                        et = str(ep.get("title") or title)
                        ecid = str(ep.get("cid") or "")
                        pg_obj = ep.get("page") if isinstance(ep.get("page"), dict) else {}
                        if ecid:
                            pno = int(pg_obj.get("page") or 1)
                            cmap[ecid] = (eb, pno, et)
                        # 某些合集条目带 pages 列表
                        for pg in ep.get("pages") or []:
                            cid2 = str(pg.get("cid") or "")
                            if cid2:
                                pno2 = int(pg.get("page") or 1)
                                cmap[cid2] = (eb, pno2, str(pg.get("part") or et))
                    except Exception:
                        continue
        ent = {"ts": now, "title": title, "cid_map": cmap, "pages": len(d.get("pages") or [])}
        self.view_cache[bvid] = ent
        if len(self.view_cache) > 10:
            for k in sorted(self.view_cache, key=lambda x: self.view_cache[x].get("ts", 0))[:-10]:
                self.view_cache.pop(k, None)
        return ent

    def _get_ogv_map(self, season_id):
        season_id = int(season_id or 0)
        if not season_id:
            return None
        now = time.time()
        ent = self.ogv_cache.get(season_id)
        if ent and now - ent.get("ts", 0) < 600:
            return ent
        if now - float(self.ogv_fail.get(season_id) or 0) < 8:
            return ent
        j = _bili_http_json("https://api.bilibili.com/pgc/view/web/season?season_id=%d" % season_id)
        if not isinstance(j, dict) or j.get("code") != 0:
            self.ogv_fail[season_id] = now
            return ent
        res = j.get("result") or {}
        cmap = {}
        for ep in res.get("episodes") or []:
            try:
                cid = str(ep.get("cid") or "")
                ep_id = ep.get("id")
                et = str(ep.get("share_copy") or ep.get("long_title") or ep.get("title") or "")
                if cid and ep_id:
                    cmap[cid] = (ep_id, et)
            except Exception:
                continue
        ent = {"ts": now, "cid_map": cmap}
        self.ogv_cache[season_id] = ent
        if len(self.ogv_cache) > 8:
            for k in sorted(self.ogv_cache, key=lambda x: self.ogv_cache[x].get("ts", 0))[:-8]:
                self.ogv_cache.pop(k, None)
        return ent

    def _handle_open(self, obj):
        now = time.time()
        typ = str(obj.get("type") or "").lower()
        if typ == "ugc":
            bvid = self._norm_bv(obj.get("bvid") or "")
            if not bvid:
                return
            try:
                pno = int(obj.get("p") or 1)
            except Exception:
                pno = 1
            pno = max(1, pno)
            self.last_ugc = {"bvid": bvid, "page": pno, "ts": now}
            self.last_ogv = {"season": 0, "ts": 0.0}
            key = "bili:" + bvid + ((":p%d" % pno) if pno > 1 else "")
            url = "https://www.bilibili.com/video/" + bvid + (("?p=%d" % pno) if pno > 1 else "")
            self.opened_keys[key] = now
            self._enqueue_once(key, url, via="open")
            self._note("bili-open", "B站客户端打开视频：%s%s" % (bvid, (" P%d" % pno) if pno > 1 else ""))
        elif typ in ("ogv", "pgc", "bangumi"):
            try:
                season = int(obj.get("seasonId") or obj.get("season_id") or 0)
            except Exception:
                season = 0
            if season:
                self.last_ogv = {"season": season, "ts": now}
                self.last_ugc = {"bvid": "", "page": 1, "ts": 0.0}
                self._get_ogv_map(season)
                self._note("bili-open", "B站客户端打开番剧/影视：seasonId=%d" % season)

    def _resolve_cid(self, cid, force=False):
        now = time.time()
        ent = self.seen_cids.get(cid)
        if ent and not force and now - ent < 60:
            return True
        # 1) 当前打开的视频（含分 P、合集）
        ugc = self.last_ugc
        if ugc.get("bvid") and now - float(ugc.get("ts") or 0) < 6 * 3600:
            vm = self._get_view_map(ugc["bvid"], force=force)
            if vm:
                hit = (vm.get("cid_map") or {}).get(str(cid))
                if hit:
                    tb, pno, title = hit
                    key = "bili:" + tb + ((":p%d" % pno) if pno > 1 else "")
                    url = "https://www.bilibili.com/video/" + tb + (("?p=%d" % pno) if pno > 1 else "")
                    # 客户端打开时已经入队（或刚入队）的同一视频，媒体流 cid 短时间内不再重复入队；
                    # 只去重 20 秒，之后切集切回来（或之前失败）还能重新尝试保存
                    if now - float(self.opened_keys.get(key) or 0) < _BILI_OPEN_DEDUP_SEC:
                        self.seen_cids[cid] = now
                        return True
                    self._enqueue_once(key, url, title=title, via="cid")
                    self.seen_cids[cid] = now
                    self._note("bili-cid", "B站播放媒体 cid=%s → %s%s" % (cid, tb, (" P%d" % pno) if pno > 1 else ""))
                    return True
        # 2) 番剧/影视（seasonId）
        ogv = self.last_ogv
        if ogv.get("season") and now - float(ogv.get("ts") or 0) < 6 * 3600:
            om = self._get_ogv_map(ogv["season"])
            if om:
                hit2 = (om.get("cid_map") or {}).get(str(cid))
                if hit2:
                    ep_id, title = hit2
                    self._enqueue_once("bili:ep%s" % ep_id,
                                       "https://www.bilibili.com/bangumi/play/ep%s" % ep_id,
                                       title=title, via="cid")
                    self.seen_cids[cid] = now
                    self._note("bili-cid", "B站播放媒体 cid=%s → 番剧 ep%s" % (cid, ep_id))
                    return True
        return False

    def _handle_req_line(self, line):
        if "bilipc/player.html" not in line or "/upgcxcode/" not in line:
            return
        m = BILI_CID_RE.search(line)
        if not m:
            return
        cid = m.group(1)
        now = time.time()
        seen = self.seen_cids.get(cid)
        if seen and now - seen < 60:
            return
        if self._resolve_cid(cid):
            return
        # 暂时解析不了：可能是主日志稍后才写到，先挂起重试
        if cid not in self.pending_cids:
            self.pending_cids[cid] = now
        if len(self.pending_cids) > 40:
            for k in sorted(self.pending_cids, key=lambda x: self.pending_cids[x])[:-30]:
                self.pending_cids.pop(k, None)

    def poll(self):
        now = time.time()
        if now - self.last_hb >= 1.0:
            self.last_hb = now
            try:
                os.makedirs(ROOT, exist_ok=True)
                with open(BILI_HB, "w", encoding="utf-8") as f:
                    f.write(str(now))
            except Exception:
                pass
        # 重新读取日志路径（B站可能还没安装/还没运行；路径固定，缺少文件会自动等待）
        lines, self.main_off = self._read_new(self.main_path, self.main_off)
        for ln in lines:
            m = BILI_OPEN_RE.search(ln)
            if not m:
                continue
            try:
                obj = json.loads(m.group(1))
                if isinstance(obj, dict):
                    self._handle_open(obj)
            except Exception:
                continue
        lines2, self.req_off = self._read_new(self.req_path, self.req_off)
        for ln in lines2:
            self._handle_req_line(ln)
        if self.pending_cids and (self.last_ugc.get("bvid") or self.last_ogv.get("season")):
            for cid in list(self.pending_cids.keys()):
                t0 = self.pending_cids[cid]
                if now - t0 > 120:
                    self.pending_cids.pop(cid, None)
                    continue
                if now - t0 >= 1.0:
                    if self._resolve_cid(cid):
                        self.pending_cids.pop(cid, None)

    def run(self):
        _event("bili-watch-started", main_log=self.main_path, req_log=self.req_path)
        while True:
            try:
                self.poll()
            except Exception as e:
                _event("worker-error", err="bili watcher: " + repr(e)[:160])
            time.sleep(0.45)


def _start_bili_watcher():
    if not BILI_CAPTURE:
        return None
    w = BiliLogWatcher()
    t = threading.Thread(target=w.run, name="bili-log-watcher", daemon=True)
    t.start()
    return t


_LIVE_MONITOR_LOCK = threading.Lock()
_LIVE_MONITOR_ACTIVE = {}   # 开播监控 key -> 本次录制开始时间
_LIVE_MONITOR_ENDED = {}    # 开播监控 key -> 上次录制结束时间（冷却，避免刚结束的直播被反复重录）


def _load_live_watch():
    try:
        if not os.path.isfile(LIVE_WATCH_FILE):
            return []
        with open(LIVE_WATCH_FILE, "r", encoding="utf-8") as f:
            j = json.load(f)
        arr = j.get("items") if isinstance(j, dict) else j
        out = []
        seen = set()
        for it in (arr if isinstance(arr, list) else []):
            if not isinstance(it, dict):
                continue
            u = str(it.get("url") or "").strip()
            if not u.lower().startswith(("http://", "https://")):
                continue
            k = str(it.get("key") or "") or ("lw:" + hashlib_sha1(u))
            if k in seen:
                continue
            seen.add(k)
            out.append({"key": k, "url": u, "title": str(it.get("title") or "")[:120],
                        "site": str(it.get("site") or "")[:40]})
        return out[:50]
    except Exception:
        return []


def _live_watch_job(it, now=None):
    """把一条开播监控项转成任务字典（m3u8/mpd/flv 直链按 direct 处理，其余按页面处理并带 live_hint 强制做直播元数据检查）。"""
    url = it.get("url") or ""
    kind, ext, ct = "page", "", ""
    try:
        path = (urllib.parse.urlparse(url).path or "").lower()
        if path.endswith(".m3u8"):
            kind, ext, ct = "direct", ".m3u8", "application/vnd.apple.mpegurl"
        elif path.endswith(".mpd"):
            kind, ext, ct = "direct", ".mpd", "application/dash+xml"
        elif path.endswith(".flv"):
            kind, ext, ct = "direct", ".flv", "video/x-flv"
    except Exception:
        kind = "page"
    job = {"key": "watch:" + str(it.get("key") or ""), "kind": kind, "url": url,
           "site": it.get("site") or "开播监控", "title": it.get("title") or "",
           "headers": {}, "ts": now if now is not None else time.time(), "live_hint": True, "_watch": True}
    if ext:
        job["ext"] = ext
        job["content_type"] = ct
    return job


def _live_monitor_worker(job, live_info, wk):
    """开播监控命中的直播：后台线程录制，结束后释放占位并进入冷却。"""
    _begin_task_flags()
    deferred_paused = False
    try:
        if _queue_is_paused():
            deferred_paused = True
            _log({"t": _now_t(), "event": "live-watch-deferred", "key": wk,
                  "why": "保存队列已暂停"})
            return
        try:
            res = _process_live_job(job, live_info)
        except Exception as e:
            err = _humanize_error(repr(e))
            _event("browser-failed", key=job.get("key") or "", kind=job.get("kind") or "", site=job.get("site") or "",
                   title=(job.get("title") or job.get("url") or "")[:80], url=str(job.get("url") or "")[:200], err=err)
            _history_append(job.get("site") or "", job.get("title") or job.get("url") or "", "",
                            job.get("kind") or "", job.get("url") or "", "failed", err=err)
            res = {"status": "failed", "err": err}
        _log({"t": _now_t(), "event": "live-watch-result", "key": wk,
              "status": (res or {}).get("status"), "file": (res or {}).get("file") or ""})
    finally:
        _end_task_flags()
        with _LIVE_MONITOR_LOCK:
            _LIVE_MONITOR_ACTIVE.pop(wk, None)
            if not deferred_paused:
                _LIVE_MONITOR_ENDED[wk] = time.time()


def _live_monitor_tick(now=None):
    """开播监控：轮询 live_watch.json 里的直播间/直播页，正在直播就派发一次直播录制。返回本次派发数量。"""
    if not _flag("advanced_features"):
        return 0
    if _queue_is_paused():
        return 0
    now = time.time() if now is None else float(now)
    items = _load_live_watch()
    if not items:
        return 0
    started = 0
    for it in items:
        if _queue_is_paused():
            break
        wk = it["key"]
        with _LIVE_MONITOR_LOCK:
            if wk in _LIVE_MONITOR_ACTIVE:
                continue
            if now - float(_LIVE_MONITOR_ENDED.get(wk) or 0) < float(LIVE_MONITOR_COOLDOWN):
                continue
        job = _live_watch_job(it, now)
        try:
            with _LIVE_CLASSIFY_SEM:
                live_info = _classify_live_job(job)
        except Exception:
            live_info = None
        if not live_info:
            continue
        if _queue_is_paused():
            break
        with _LIVE_MONITOR_LOCK:
            if wk in _LIVE_MONITOR_ACTIVE:
                continue
            _LIVE_MONITOR_ACTIVE[wk] = now
        started += 1
        try:
            threading.Thread(target=_live_monitor_worker, args=(job, live_info, wk), daemon=True,
                             name="live-watch-" + wk[:16]).start()
        except Exception as e:
            with _LIVE_MONITOR_LOCK:
                _LIVE_MONITOR_ACTIVE.pop(wk, None)
                if not _queue_is_paused():
                    _LIVE_MONITOR_ENDED[wk] = time.time()
            _event("worker-error", err="live monitor thread: " + repr(e)[:160])
    return started


def _live_monitor_main():
    while True:
        try:
            if not _queue_is_paused():
                _live_monitor_tick()
        except Exception as e:
            _event("worker-error", err="live monitor: " + repr(e)[:160])
        time.sleep(max(1.0, float(LIVE_MONITOR_INTERVAL)))


def main():
    os.makedirs(ROOT, exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    _cleanup_stale_live_temps()
    _cleanup_stale_output_partials()
    try:
        with open(PIDFILE, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass
    atexit.register(lambda: _cleanup_pid())
    atexit.register(_cleanup_live_procs)
    _event("browser-worker-started",
           upstream=(UPSTREAM if (UPSTREAM and PROXY_MODE != "direct") else "直连"),
           proxy_mode=PROXY_MODE, ffmpeg=bool(_ffmpeg_path()),
           ytdlp=bool(_ytdlp_path()), replace_old=bool(REPLACE_OLD_ON_UPGRADE))
    try:
        _start_bili_watcher()
    except Exception as e:
        _event("worker-error", err="bili watcher start: " + repr(e)[:160])
    state = _load_state()
    processed = state.setdefault("processed", {})
    offset = 0
    try:
        _recover_retry_jobs()
    except Exception as e:
        _event("worker-error", err="recover retry jobs: " + repr(e)[:160])
    try:
        threading.Thread(target=_live_monitor_main, daemon=True, name="live-monitor").start()
    except Exception as e:
        _event("worker-error", err="live monitor start: " + repr(e)[:160])
    try:
        threading.Thread(target=_control_thread_main, args=(state, processed),
                         daemon=True, name="task-control").start()
    except Exception as e:
        _event("worker-error", err="task control start: " + repr(e)[:160])
    # 启动时跳过已处理的历史任务；历史中未处理/失败(旧 job_ts)的任务会按顺序补做
    try:
        if os.path.isfile(JOBS):
            offset = 0
    except Exception:
        pass
    last_hb = 0.0
    while True:
        now = time.time()
        if now - last_hb > 1.0:
            last_hb = now
            try:
                with open(HB, "w", encoding="utf-8") as f:
                    f.write(str(now))
            except Exception:
                pass
        if _queue_is_paused():
            # 队列暂停（v4.0.0）：不读取新任务、不派发已分类的普通任务；新任务留在 browser_jobs.jsonl 里，恢复后按原顺序继续
            time.sleep(0.25)
            continue
        try:
            # 0) 控制命令投递：重试/手动开始/继续任务
            while not _queue_is_paused():
                try:
                    mjob, mkey, mtid, mforce = _MAIN_QUEUE.get_nowait()
                except queue.Empty:
                    break
                try:
                    if not _should_skip(processed.get(mkey), mjob):
                        _task_main_dispatch(mjob, mkey, state, processed, task_id=mtid, force_normal=mforce)
                except Exception as e:
                    _event("worker-error", err="main queue dispatch: " + repr(e)[:160])
            if _queue_is_paused():
                time.sleep(0.25)
                continue
            try:
                _drain_collided_jobs(state, processed)
            except Exception as e:
                _event("worker-error", err="drain collided: " + repr(e)[:160])
            # 1) 先处理后台分类完成、确认是普通点播的任务（仍在主线程里顺序下载）
            while not _queue_is_paused():
                try:
                    qjob, qkey = _LIVE_NORMAL_QUEUE.get_nowait()
                except queue.Empty:
                    break
                try:
                    if not _should_skip(processed.get(qkey), qjob):
                        _task_main_dispatch(qjob, qkey, state, processed, force_normal=True)
                finally:
                    with _LIVE_LOCK:
                        _LIVE_CLASSIFY_PENDING.discard(qkey)
            if _queue_is_paused():
                time.sleep(0.25)
                continue
            if not os.path.isfile(JOBS):
                time.sleep(0.15)
                continue
            sz = os.path.getsize(JOBS)
            if sz < offset:
                offset = 0
            if sz == offset:
                time.sleep(0.15)
                continue
            with open(JOBS, "r", encoding="utf-8", errors="replace") as f:
                f.seek(offset)
                while True:
                    if _queue_is_paused():
                        break
                    line = f.readline()
                    if not line:
                        break
                    if not line.endswith("\n"):
                        # 可能还在写，回退
                        break
                    offset = f.tell()
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        job = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(job, dict):
                        continue
                    key = job.get("key") or ""
                    if not key:
                        continue
                    _task_main_dispatch(job, key, state, processed)
        except Exception as e:
            _event("worker-error", err="browser_worker: " + repr(e)[:200])
            time.sleep(1.0)
        time.sleep(0.25)


def _cleanup_pid():
    try:
        if os.path.isfile(PIDFILE):
            with open(PIDFILE, "r", encoding="utf-8") as f:
                pid = f.read().strip()
            if pid == str(os.getpid()):
                os.remove(PIDFILE)
    except Exception:
        pass
    try:
        if os.path.isfile(BILI_HB):
            os.remove(BILI_HB)
    except Exception:
        pass


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
