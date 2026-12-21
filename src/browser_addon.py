# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""浏览器视频抓取插件（mitmproxy addon）

工作方式：
  1. 浏览器通过命令行 --proxy-server 指向本软件抓流代理（不改系统代理）。
  2. 本插件只做轻量识别：页面导航 / 播放器 API / 媒体请求，把「待下载任务」写入
     browser_jobs.jsonl，由 browser_worker.py 用 yt-dlp + ffmpeg / 原生解析下载。
  3. 同时把浏览器请求里的 Cookie 头按域收集到 browser_cookies.json，下载时生成
     Netscape cookies.txt，解决 B站高清、X、YouTube 登录态等问题。

支持触发方式：
  · 页面 URL：YouTube / X / B站 / 抖音网页 / 西瓜 / 微博 / 小红书 / 腾讯 / 优酷 等
  · 播放器/详情 API：YouTube player、B站 view API、X GraphQL、抖音 aweme_id
  · 通用媒体嗅探：video/mp4、webm、flv、HLS(m3u8)（百度好看/百度系视频兜底）
  · YouTube googlevideo 流兜底：记录视频/音频直链，yt-dlp 失败时直接合并下载
"""
import copy
import email.utils
import html as _html
import hashlib
import json
import os
import re
import threading
import time
import urllib.parse

from mitmproxy import http

try:
    import site_registry as _site_registry
except Exception:  # pragma: no cover - 极端环境下退回旧行为
    _site_registry = None


def _desktop_dir():
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
            return buf.value
    except Exception:
        pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


ROOT = os.environ.get("DY_CAPTURE_ROOT") or os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "DouyinVideoHelper", "capture")
OUT = os.environ.get("DY_OUT_DIR") or os.path.join(_desktop_dir(), "缓存视频导出", "自动保存")
JOBS = os.path.join(ROOT, "browser_jobs.jsonl")
COOKIES = os.path.join(ROOT, "browser_cookies.json")
STREAMS = os.path.join(ROOT, "browser_streams.json")
LIVE_HINTS = os.path.join(ROOT, "live_hints.json")
AUTOLOG = os.path.join(ROOT, "auto_log.jsonl")

try:
    os.makedirs(ROOT, exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
except Exception:
    pass

_CAPTURE_MODE = str(os.environ.get("DY_CAPTURE_MODE", "normal") or "normal").strip().lower()
if _CAPTURE_MODE not in ("normal", "safe"):
    _CAPTURE_MODE = "normal"
_SAFE_MODE = _CAPTURE_MODE == "safe"

# ----------------------------------------------------------------------
# 功能开关（默认全部开启；与 worker 共用同一份 ROOT/feature_flags.json，按 mtime 热加载）
# ----------------------------------------------------------------------
FEATURE_FLAGS_FILE = os.path.join(ROOT, "feature_flags.json")
_FF_CACHE = {"mtime": "init", "flags": {}}


def _flags_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    sv = str(v or "").strip().lower()
    if sv in ("0", "false", "no", "off", "否", "关闭"):
        return False
    return True


def _feature_flags():
    """读取功能开关：优先 ROOT/feature_flags.json（mtime 变化即重读），否则环境变量 DY_FEATURE_FLAGS；缺省全开。"""
    try:
        st = os.stat(FEATURE_FLAGS_FILE) if os.path.isfile(FEATURE_FLAGS_FILE) else None
        # 缓存键用 (纳秒 mtime, 文件大小)：同一时间片内连续保存也能感知变化
        mt = (st.st_mtime_ns, st.st_size) if st is not None else None
    except Exception:
        mt = None
    if mt is not None and _FF_CACHE.get("mtime") == mt:
        return _FF_CACHE.get("flags") or {}
    data = None
    if mt is not None:
        try:
            with open(FEATURE_FLAGS_FILE, "r", encoding="utf-8") as f:
                j = json.load(f)
            if isinstance(j, dict):
                if isinstance(j.get("feature_flags"), dict):
                    data = j["feature_flags"]
                elif any(k in j for k in ("safe_no_upgrade", "safe_limit_rate", "concurrent_fragments")):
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
    _FF_CACHE["mtime"] = mt
    _FF_CACHE["flags"] = out
    return out


def _flag(name):
    return bool(_feature_flags().get(name, True))


_LOCK = threading.Lock()
_QUEUED = set()
_QUEUED_AT = {}         # key -> 入队时间；超过 _QUEUE_TTL 后允许重试（之前失败/重播也会被永久去重）
# 普通模式：更短去重窗口，删文件/失败后重播能很快重试；安全模式：更长窗口，减少重复请求
_QUEUE_TTL_DEFAULT = 900.0 if _SAFE_MODE else 20.0
try:
    _QUEUE_TTL = float(os.environ.get("DY_QUEUE_TTL_SEC") or _QUEUE_TTL_DEFAULT)
except Exception:
    _QUEUE_TTL = _QUEUE_TTL_DEFAULT
_COOKIES = {}
_LAST_COOKIE_SAVE = 0.0
_HOST_TITLES = {}       # host -> (title, ts)
_URL_TITLES = {}        # url -> (title, ts)
_YT_STREAMS = {}        # video_id -> {title, streams:{itag:{...}}, ts}
_LAST_YT_ID = {"id": "", "title": "", "ts": 0.0}
_YT_PENDING = {}        # video_id -> {"timer": Timer, "first": ts}（收齐清晰度，新流到达时顺延）
_YT_LAST_QUEUED = {}    # video_id -> {"rank","key","quality","ts"}（切清晰度后只升不降，高清晰度另入升级任务）
_PAGE_SEEN = {}         # 页面任务 key -> ts（SPA 当前页识别用，避免每个请求都重复入队）
_LAST_SITE_PAGE = {}    # site_id -> (page_url, ts)（媒体请求缺 Referer 时按站点回退）
_PAGE_SEEN_TTL = 600.0
_FAILED_KEYS = {}       # key -> ts（worker 上报过保存失败的页面，队列窗口过后允许重试）
_FAILED_SCAN_TS = 0.0
try:
    _FAILED_SCAN_SIZE = os.path.getsize(AUTOLOG) if os.path.isfile(AUTOLOG) else 0
except Exception:
    _FAILED_SCAN_SIZE = 0  # 从当前日志末尾开始增量读取，不把历史失败当成这次会话的失败
_BILI_CID_MAP = {}      # (bvid_lower, cid) -> {pno,title}（B站 view 接口学到的分 P 映射）
_BILI_PENDING_CIDS = {} # (bvid_lower, cid) -> ts（playurl 先到、view 映射后到时补入队）
_BILI_AV2BV = {}        # aid(str) -> bvid（av 页面与 BV 页面是同一个视频，用于去重与补入队）
_BILI_BV2AID = {}       # bvid_lower -> aid(str)
# 安全模式等更久把清晰度收齐，只发一次请求；普通模式更快触发下载
_YT_DEBOUNCE_DEFAULT = 4.0 if _SAFE_MODE else 1.5
try:
    _YT_DEBOUNCE = max(0.0, float(os.environ.get("DY_YT_DEBOUNCE_SEC") or _YT_DEBOUNCE_DEFAULT))
except Exception:
    _YT_DEBOUNCE = _YT_DEBOUNCE_DEFAULT
# 通用媒体嗅探最小体积：安全模式过滤更多碎片；普通模式更容易抓到短小视频
_MIN_MEDIA_BYTES = (150 if _SAFE_MODE else 64) * 1024

_MUXED_ITAGS = {"18", "22", "37", "38", "43", "44", "45", "46", "59", "78", "82", "83", "84", "85"}
# YouTube itag -> 画面高度（用于判断切清晰度是升级还是降级；未知 itag 高度按 0 处理）
_YT_ITAG_HEIGHT = {
    "5": 240, "6": 240, "17": 144, "18": 360, "22": 720, "37": 1080, "38": 3072,
    "43": 360, "44": 480, "45": 720, "46": 1080, "59": 480, "78": 480,
    "82": 360, "83": 480, "84": 720, "85": 1080,
    "92": 240, "93": 360, "94": 480, "95": 720, "96": 1080,
    "132": 240, "133": 240, "134": 360, "135": 480, "136": 720, "137": 1080,
    "138": 2160, "160": 144, "212": 1080, "213": 1080, "216": 720, "229": 2160,
    "231": 2160, "232": 2160, "234": 2160, "235": 2160, "236": 2160, "237": 2160,
    "238": 2160, "239": 2160, "242": 240, "243": 360, "244": 480, "245": 480,
    "246": 480, "247": 720, "248": 1080, "264": 1440, "266": 2160,
    "271": 1440, "272": 2160, "278": 144, "298": 720, "299": 1080,
    "302": 720, "303": 1080, "304": 1440, "305": 1440, "306": 1440,
    "308": 1440, "311": 720, "312": 1080, "313": 2160, "314": 2160,
    "315": 2160, "316": 1080, "317": 1080, "318": 1080, "330": 144,
    "331": 240, "332": 360, "333": 480, "334": 720, "335": 1080, "336": 1440, "337": 2160,
    "394": 144, "395": 240, "396": 360, "397": 480, "398": 720, "399": 1080,
    "400": 1440, "401": 2160, "402": 4320,
}
_IGNORE_MEDIA_HOSTS = (
    "googlevideo.com", "douyinvod.com", "douyinpic.com", "bytecdn", "smtcdns",
    # B站媒体 CDN 交给页面任务 yt-dlp 处理，避免与页面任务重复保存
    "bilivideo",
    # X 的 m3u8/mp4 分片交给页面任务由 yt-dlp 统一处理，避免同一视频被嗅探成多个画质重复下载
    "twimg.com",
    "doubleclick.net", "googlesyndication.com", "googleadservices.com",
    "adsystem.com", "adservice.google", "pagead2", "pangle", "pangolin",
    "scorecardresearch", "branch.io", "app-measurement", "analytics",
)
_MEDIA_EXT_RE = re.compile(r"\.(mp4|m3u8|mpd|webm|flv)$", re.I)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def _log(obj):
    try:
        with _LOCK:
            with open(AUTOLOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(obj, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ---------------- 持久化加载 / 原子保存 ----------------
try:
    with open(COOKIES, "r", encoding="utf-8") as _f:
        _c0 = json.load(_f)
    if isinstance(_c0, dict):
        _COOKIES = _c0
except Exception:
    _COOKIES = {}
try:
    with open(STREAMS, "r", encoding="utf-8") as _f:
        _s0 = json.load(_f)
    if isinstance(_s0, dict):
        _YT_STREAMS = _s0
except Exception:
    _YT_STREAMS = {}


def _atomic_json(path, obj):
    # 每个线程使用独立临时文件，避免并发保存同一个 JSON 时互相截断/替换半成品
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                # Windows 上 worker 可能正短暂打开目标 JSON；短暂重试避免直接丢掉本次 Cookie/队列状态
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass


def _save_cookies(force=False):
    global _LAST_COOKIE_SAVE
    now = time.time()
    if not force and now - _LAST_COOKIE_SAVE < 0.8:
        return
    _LAST_COOKIE_SAVE = now
    with _LOCK:
        # 限制体积：最多保留 300 个域；深拷贝快照，避免写盘时别的线程继续改嵌套字典
        items = sorted(((k, v) for k, v in _COOKIES.items() if isinstance(v, dict)),
                       key=lambda kv: _safe_float(kv[1].get("ts"), 0.0), reverse=True)[:300]
        try:
            snap = copy.deepcopy(dict(items))
        except Exception:
            snap = {k: v for k, v in items}
    _atomic_json(COOKIES, snap)


# ---------------- 通用小工具 ----------------
def _sec_fetch_browserish(flow):
    h = flow.request.headers
    if h.get("sec-fetch-mode") or h.get("sec-fetch-dest") or h.get("sec-fetch-site"):
        return True
    ua = (h.get("user-agent") or "").lower()
    return ("chrome/" in ua or "edg/" in ua) and "mozilla/5.0" in ua


def _host_in(host, *domains):
    """严格域名匹配：www.youtube.com 属于 youtube.com，notyoutube.com 不属于。"""
    h = str(host or "").lower().rstrip(".")
    return any(h == d or h.endswith("." + d) for d in domains)


def _clean_title(t):
    try:
        t = _html.unescape(str(t or ""))
    except Exception:
        pass
    t = re.sub(r"[\r\n\t]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    # 去掉常见站点尾巴（可能连续出现两段，如「xxx_哔哩哔哩_bilibili」）
    for _ in range(3):
        t2 = re.sub(r"\s*[-_|—–,，、]\s*(YouTube|哔哩哔哩|bilibili|好看视频|抖音|X)$", "", t, flags=re.I).strip()
        if t2 == t:
            break
        t = t2
    return t[:160]


def _note_title(host, url, title):
    title = _clean_title(title)
    if not title:
        return
    now = time.time()
    if host:
        _HOST_TITLES[host] = (title, now)
    if url:
        _URL_TITLES[url] = (title, now)
        nurl = _norm_page_url(url)
        if nurl and nurl != url:
            _URL_TITLES[nurl] = (title, now)
    if len(_HOST_TITLES) > 500:
        for k in sorted(_HOST_TITLES, key=lambda x: _HOST_TITLES[x][1])[:100]:
            _HOST_TITLES.pop(k, None)
    if len(_URL_TITLES) > 800:
        for k in sorted(_URL_TITLES, key=lambda x: _URL_TITLES[x][1])[:200]:
            _URL_TITLES.pop(k, None)


def _norm_page_url(url):
    """页面身份归一化：去掉 fragment 与常见跟踪参数，保留视频 id / 分P 等关键参数。"""
    try:
        u = urllib.parse.urlparse(str(url or ""))
        if not u.scheme or not u.netloc:
            return str(url or "")
        drop = {"spm", "spm_id_from", "vd_source", "share_source", "share_from", "share_medium",
                "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
                "fbclid", "gclid", "igshid", "from", "from_source", "is_story_h5",
                "app_platform", "app_version", "share_token", "timestamp", "tt_from", "u_code"}
        q = [(k, v) for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True)
             if k.lower() not in drop]
        q.sort()
        return urllib.parse.urlunparse((u.scheme.lower(), u.netloc.lower(), u.path or "/", "", urllib.parse.urlencode(q), ""))
    except Exception:
        return str(url or "")


def _scan_failed_keys(now=None):
    """增量读取 worker 写入的 browser-failed 事件：失败过的页面在队列去重窗口过后允许重新入队。"""
    global _FAILED_SCAN_TS, _FAILED_SCAN_SIZE
    now = time.time() if now is None else float(now)
    if now - _FAILED_SCAN_TS < 2.0:
        return
    _FAILED_SCAN_TS = now
    try:
        if not os.path.isfile(AUTOLOG):
            if _FAILED_SCAN_SIZE < 0:
                _FAILED_SCAN_SIZE = 0
            return
        sz = os.path.getsize(AUTOLOG)
        if _FAILED_SCAN_SIZE < 0:
            _FAILED_SCAN_SIZE = 0
        if sz < _FAILED_SCAN_SIZE:
            _FAILED_SCAN_SIZE = 0  # 日志被清空/轮转
        if sz <= _FAILED_SCAN_SIZE:
            return
        start = _FAILED_SCAN_SIZE
        with open(AUTOLOG, "rb") as f:
            f.seek(start)
            data = f.read(sz - start)
        # 只消费完整行：最后一行可能正在写入（没有换行符），不能把半行计入扫描偏移。
        cut = data.rfind(b"\n")
        if cut < 0:
            return
        consumed = data[:cut + 1]
        _FAILED_SCAN_SIZE = start + len(consumed)
        for ln in consumed.decode("utf-8", "replace").splitlines():
            try:
                ev = json.loads(ln)
            except Exception:
                continue
            if isinstance(ev, dict) and ev.get("event") == "browser-failed":
                k = str(ev.get("key") or "")
                if k:
                    _FAILED_KEYS[k] = now
        if len(_FAILED_KEYS) > 2000:
            keep = sorted(_FAILED_KEYS, key=lambda k: _FAILED_KEYS.get(k, 0), reverse=True)[:1000]
            _FAILED_KEYS.clear()
            _FAILED_KEYS.update({k: now for k in keep})
    except Exception:
        pass


def _page_seen_recent(key, ttl=None):
    if not key:
        return False
    now = time.time()
    ts = _PAGE_SEEN.get(key)
    eff = ttl if ttl is not None else _PAGE_SEEN_TTL
    if ts is not None and now - float(ts or 0) < eff:
        _scan_failed_keys(now)
        fts = _FAILED_KEYS.get(key)
        # 上次页面任务确实失败过：队列去重窗口一过就不再被 _PAGE_SEEN 压制，可立即重试
        if fts and fts > float(ts or 0) and now - float(ts or 0) >= _QUEUE_TTL:
            return False
        return True
    return False


def _note_page_seen(key):
    if not key:
        return
    now = time.time()
    _PAGE_SEEN[key] = now
    if len(_PAGE_SEEN) > 2000:
        base = now - _PAGE_SEEN_TTL
        for k in list(_PAGE_SEEN):
            if float(_PAGE_SEEN.get(k) or 0) < base:
                _PAGE_SEEN.pop(k, None)
        if len(_PAGE_SEEN) > 2000:
            keep = set(sorted(_PAGE_SEEN, key=lambda k: _PAGE_SEEN.get(k, 0), reverse=True)[:1000])
            for k in list(_PAGE_SEEN):
                if k not in keep:
                    _PAGE_SEEN.pop(k, None)


def _douyin_ref_from_url(url):
    """抖音网页 SPA 地址识别（含 /video/<id> 与 ?modal_id=<id>）；不改动 parse_page_url 的对外行为。"""
    try:
        u = urllib.parse.urlparse(str(url or ""))
        host = (u.hostname or "").lower()
        if not (_host_in(host, "douyin.com") or _host_in(host, "iesdouyin.com")):
            return None
        path = u.path or "/"
        m = re.search(r"/(?:video|note|share/video|slides)/(\d{8,})", path)
        aid = ""
        if m:
            aid = m.group(1)
        else:
            q = urllib.parse.parse_qs(u.query)
            for k in ("modal_id", "aweme_id", "item_id", "group_id"):
                vals = q.get(k) or []
                if vals and re.fullmatch(r"\d{8,}", str(vals[0])):
                    aid = str(vals[0])
                    break
        if aid:
            page = "https://www.douyin.com/video/" + aid
            return {"key": "dy:" + aid, "url": page, "site": "抖音", "enqueue": True,
                    "id": aid, "title": _get_title_for(page) or _get_title_for(url)}
        if host == "v.douyin.com":
            code = path.strip("/").split("/")[0]
            if code:
                return {"key": "dy:short:" + code, "url": "https://v.douyin.com/" + code + "/",
                        "site": "抖音", "enqueue": True, "id": code, "title": _get_title_for(url)}
    except Exception:
        pass
    return None


def _spa_ref_from_url(url):
    ref = parse_page_url(url)
    if ref:
        return ref
    return _douyin_ref_from_url(url)


def _flow_page_headers(flow, referer=""):
    h = flow.request.headers
    return {
        "referer": referer or h.get("referer") or "",
        "origin": h.get("origin") or "",
        "cookie": h.get("cookie") or "",
        "user_agent": h.get("user-agent") or "",
    }


def _enqueue_spa_page(flow, ref, via="spa"):
    """SPA 切换视频/分P 时按当前页面补入队；同一页面 10 分钟内只认一次，避免普通后台请求刷任务。"""
    if not ref or not ref.get("enqueue") or not ref.get("key"):
        return False
    _note_site_page(ref.get("url") or flow.request.headers.get("referer") or "")
    key = ref["key"]
    if _page_seen_recent(key):
        return False
    title = ref.get("title") or _get_title_for(ref.get("url") or "") or _get_title_for(flow.request.headers.get("referer") or "")
    ok = _enqueue_job(key, "page", ref.get("url") or "", ref.get("site") or "", title,
                      headers=_flow_page_headers(flow, flow.request.headers.get("referer") or ""),
                      extra={"page_url": flow.request.headers.get("referer") or ref.get("url") or "", "via": via})
    if ok:
        _note_page_seen(key)
    return ok


def _get_title_for(referer_url, media_url=""):
    try:
        if referer_url:
            t = _URL_TITLES.get(referer_url)
            if t:
                return t[0]
            nref = _norm_page_url(referer_url)
            t = _URL_TITLES.get(nref)
            if t:
                return t[0]
            h = (urllib.parse.urlparse(referer_url).hostname or "").lower()
            t = _HOST_TITLES.get(h)
            if t:
                # 根页面/刚记住标题的页面可直接用 host 标题；若 SPA 已切到新视频且新 URL 没重新学过标题，
                # 旧 host 标题会张冠李戴，此时宁可不传旧标题（由下载器自己取标题或用媒体文件名）
                path0 = (urllib.parse.urlparse(referer_url).path or "/").strip()
                if path0 in ("", "/") or (time.time() - float(t[1] or 0)) < 20.0:
                    return t[0]
        h2 = (urllib.parse.urlparse(media_url).hostname or "").lower() if media_url else ""
        t = _HOST_TITLES.get(h2)
        if t:
            return t[0]
    except Exception:
        pass
    return ""


_COOKIE_PUBLIC_SUFFIXES = {
    "com", "net", "org", "cn", "hk", "tw", "jp", "uk", "de", "fr", "es", "it", "ru", "kr",
    "au", "ca", "in", "br", "sg", "se", "no", "dk", "fi", "nl", "pl", "ch", "at", "be", "tv",
    "io", "me", "cc", "co", "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn", "ac.cn",
    "com.hk", "com.tw", "co.jp", "co.uk", "com.au", "com.kr", "com.sg", "co.in", "com.br",
    "co.za", "co.kr", "co.nz", "com.mx", "com.ar", "com.tr", "com.vn", "co.id", "co.th",
    "com.my", "com.ph", "com.pt", "com.ua", "com.pl", "com.eg", "com.sa", "com.ng", "com.pk",
    "com.bd", "com.pe", "com.co", "com.uy", "com.ve", "com.ec", "com.py", "com.bo", "com.do",
    "com.gt", "com.sv", "com.hn", "com.ni", "com.pa", "com.cr", "com.pr", "co.il", "co.ke",
    "co.ug", "co.tz", "co.zw", "co.bw", "co.ao", "co.mz",
    # 常见公共托管/CDN 私有后缀（PSL private section）：租户之间绝不能共享 Domain Cookie
    "cloudfront.net", "akamaized.net", "fastly.net", "github.io", "gitlab.io", "pages.dev",
    "workers.dev", "vercel.app", "netlify.app", "herokuapp.com", "appspot.com", "blogspot.com",
    "azurewebsites.net", "onrender.com", "repl.co", "glitch.me", "wpengine.com",
}


def _safe_float(v, default=0.0):
    """把 JSON 中可能损坏的时间戳安全转成 float，避免单条坏数据让整个 Cookie 流程抛异常。"""
    try:
        return float(v)
    except Exception:
        return default


def _cookie_header_to_map(s):
    res = {}
    if not s:
        return res
    for part in str(s).split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        if not k or len(k) > 120 or len(v) > 4096:
            continue
        res[k] = v.strip()
    return res


def _cookie_host_key(host):
    return str(host or "").strip().lower().strip(".")


def _cookie_domain_allowed(request_host, domain_attr):
    """RFC 6265 基础校验：Domain 属性必须是当前请求域的父域，且不能是裸公共后缀。"""
    h = _cookie_host_key(request_host)
    d = _cookie_host_key(domain_attr).lstrip(".")
    if not h or not d:
        return False
    if h == d:
        return True
    if not h.endswith("." + d):
        return False
    return ("." in d) and (d not in _COOKIE_PUBLIC_SUFFIXES)


def _cookie_default_path(req_path):
    try:
        path = urllib.parse.urlparse(str(req_path or "/")).path or "/"
    except Exception:
        path = "/"
    if not path.startswith("/"):
        return "/"
    idx = path.rfind("/")
    if idx <= 0:
        return "/"
    return path[:idx]


def _cookie_record_matches(x, name, domain, path):
    try:
        return (str(x.get("name") or "") == name
                and _cookie_host_key(x.get("domain")) == _cookie_host_key(domain)
                and str(x.get("path") or "/") == path)
    except Exception:
        return False


def _auth_cookie_names_for_host(host):
    """站点适配表里登记的登录态 Cookie 名：裁剪 Cookie 存储时优先保留，避免把登录态挤掉。"""
    if _site_registry is None:
        return set()
    try:
        return set(str(x) for x in _site_registry.auth_cookies_for(host=host) or [])
    except Exception:
        return set()


def _cookie_trim_entry(ent, host_key):
    """裁剪单个 Cookie 条目：站点适配表里的登录态 Cookie 优先保留。"""
    auth_names = _auth_cookie_names_for_host(host_key)
    jar = ent.get("jar")
    if isinstance(jar, list):
        dicts = [x for x in jar if isinstance(x, dict)]
        if len(dicts) > 600:
            dicts = sorted(dicts, key=lambda x: (
                1 if str(x.get("name") or "") in auth_names else 0,
                _safe_float(x.get("ts"), 0.0)))[-600:]
        ent["jar"] = dicts
    m = ent.get("cookies")
    if isinstance(m, dict) and len(m) > 200:
        auth_items = [(k, v) for k, v in m.items() if k in auth_names]
        other_items = [(k, v) for k, v in m.items() if k not in auth_names]
        if len(auth_items) >= 200:
            kept = auth_items[-200:]
        else:
            kept = auth_items + other_items[-(200 - len(auth_items)):]
        ent["cookies"] = dict(kept)


def _cookie_entry_belongs_to_domain(entry_host, domain):
    eh = _cookie_host_key(entry_host)
    dom = _cookie_host_key(domain)
    return bool(eh and dom and (eh == dom or eh.endswith("." + dom)))


def _apply_cookie_record(host_key, rec):
    """把一条结构化 Cookie 合并进 _COOKIES（跨子域共享的 Domain Cookie 在整个存储中查找/更新/删除，
    避免同一 Cookie 在不同子域留下互相打架的旧副本；同时维护旧版 cookies 字段兼容旧 worker）。"""
    if not host_key or not isinstance(rec, dict):
        return False
    name = str(rec.get("name") or "")
    if not name:
        return False
    now = float(rec.get("ts") or time.time())
    domain = _cookie_host_key(rec.get("domain") or host_key)
    path = str(rec.get("path") or "/")
    with _LOCK:
        if rec.get("delete"):
            changed = False
            for hk, ent in list(_COOKIES.items()):
                if not isinstance(ent, dict):
                    continue
                ent_changed = False
                jar = ent.get("jar")
                m = ent.get("cookies")
                if not isinstance(m, dict):
                    m = {}
                if isinstance(jar, list):
                    new_jar = []
                    for x in jar:
                        if isinstance(x, dict) and _cookie_record_matches(x, name, domain, path):
                            ent_changed = True
                            changed = True
                            continue
                        if isinstance(x, dict):
                            new_jar.append(x)
                    jar = new_jar
                    # 旧字段是粗粒度 name->value：仅当该条目属于此 Cookie 域，且没有同名结构化记录时才删除
                    if (_cookie_entry_belongs_to_domain(hk, domain)
                            and not any(str(x.get("name") or "") == name for x in jar)):
                        if name in m:
                            m.pop(name, None)
                            ent_changed = True
                            changed = True
                elif _cookie_entry_belongs_to_domain(hk, domain):
                    # 兼容旧版本只有 cookies 字段、没有 jar 的条目
                    if name in m and _cookie_host_key(hk) in (domain, _cookie_host_key(domain)):
                        m.pop(name, None)
                        ent_changed = True
                        changed = True
                    elif name in m and _cookie_host_key(hk).endswith("." + domain):
                        m.pop(name, None)
                        ent_changed = True
                        changed = True
                if ent_changed:
                    ent["jar"] = jar if isinstance(jar, list) else []
                    ent["cookies"] = m
                    ent["ts"] = now
            return changed

        value = str(rec.get("value") or "")
        owner_key = None
        owner_ent = None
        owner_idx = None
        owner_ts = -1.0
        for hk, ent in list(_COOKIES.items()):
            if not isinstance(ent, dict):
                continue
            jar = ent.get("jar")
            if not isinstance(jar, list):
                continue
            for i, x in enumerate(jar):
                if isinstance(x, dict) and _cookie_record_matches(x, name, domain, path):
                    try:
                        xts = float(x.get("ts") or 0)
                    except Exception:
                        xts = 0.0
                    if xts > owner_ts:
                        owner_ts, owner_key, owner_ent, owner_idx = xts, hk, ent, i

        if owner_ent is not None:
            rec2 = dict(rec)
            rec2["name"] = name
            rec2["value"] = value
            rec2["domain"] = domain
            rec2["path"] = path
            rec2.setdefault("host_only", False)
            rec2.setdefault("secure", False)
            rec2.setdefault("httponly", False)
            rec2.setdefault("expires", 0)
            rec2["ts"] = now
            jar = owner_ent.get("jar") or []
            jar[owner_idx] = rec2
            # 清理同一 Cookie 在其它子域条目里的重复旧副本
            for hk, ent in list(_COOKIES.items()):
                if not isinstance(ent, dict) or ent is owner_ent:
                    continue
                other_jar = ent.get("jar")
                if not isinstance(other_jar, list):
                    continue
                kept = [x for x in other_jar
                        if not (isinstance(x, dict) and _cookie_record_matches(x, name, domain, path))]
                if len(kept) != len(other_jar):
                    ent["jar"] = kept
                    # 同一 Cookie 的权威结构化记录已迁到 owner，清理重复条目里的旧字段，避免过期值复活
                    if not any(isinstance(x, dict) and str(x.get("name") or "") == name for x in kept):
                        m_other = ent.get("cookies")
                        if isinstance(m_other, dict):
                            m_other.pop(name, None)
                            ent["cookies"] = m_other
                    ent["ts"] = max(_safe_float(ent.get("ts"), 0.0), now)
            owner_ent["jar"] = jar
            m = owner_ent.get("cookies")
            if not isinstance(m, dict):
                m = {}
            m[name] = value
            owner_ent["cookies"] = m
            owner_ent["ts"] = now
            _cookie_trim_entry(owner_ent, owner_key)
            _COOKIES[owner_key] = owner_ent
            # 同步所有属于该 Cookie 域的旧字段，保持旧 worker 兼容
            for hk, ent in list(_COOKIES.items()):
                if not isinstance(ent, dict) or ent is owner_ent:
                    continue
                if not _cookie_entry_belongs_to_domain(hk, domain):
                    continue
                if any(isinstance(x, dict) and str(x.get("name") or "") == name
                       for x in (ent.get("jar") or [])):
                    continue
                m2 = ent.get("cookies")
                if isinstance(m2, dict):
                    m2[name] = value
                    ent["cookies"] = m2
            return True

        ent = _COOKIES.get(host_key)
        if not isinstance(ent, dict):
            ent = {"cookies": {}, "jar": [], "ts": 0}
        m = ent.get("cookies")
        if not isinstance(m, dict):
            m = {}
        jar = ent.get("jar")
        if not isinstance(jar, list):
            jar = []
        rec2 = dict(rec)
        rec2["name"] = name
        rec2["value"] = value
        rec2["domain"] = domain
        rec2["path"] = path
        rec2.setdefault("host_only", False)
        rec2.setdefault("secure", False)
        rec2.setdefault("httponly", False)
        rec2.setdefault("expires", 0)
        rec2["ts"] = now
        jar.append(rec2)
        m[name] = value
        ent = {"cookies": m, "jar": jar, "ts": now}
        _cookie_trim_entry(ent, host_key)
        _COOKIES[host_key] = ent
    return True


def _parse_set_cookie(raw, req_host, req_path, now=None):
    """解析单条 Set-Cookie（保留 Domain/Path/Secure/HttpOnly/Max-Age/Expires），失败返回 None。"""
    try:
        raw = str(raw or "").strip()
        if not raw:
            return None
        first = raw.split(";", 1)[0].strip()
        if "=" not in first:
            return None
        name, value = first.split("=", 1)
        name = name.strip()
        value = value.strip()
        if not name or len(name) > 120 or len(value) > 4096:
            return None
        req_host = _cookie_host_key(req_host)
        if not req_host:
            return None
        now = time.time() if now is None else float(now)
        domain = req_host
        host_only = True
        path = _cookie_default_path(req_path)
        secure = False
        httponly = False
        expires = 0
        expires_set = False
        max_age = None
        invalid = False
        for part in raw.split(";")[1:]:
            part = part.strip()
            if not part:
                continue
            if "=" in part:
                k, a = part.split("=", 1)
                k = k.strip().lower()
                a = a.strip()
            else:
                k, a = part.strip().lower(), ""
            if k == "domain":
                dd = a.strip().strip('"').lstrip(".").lower()
                if _cookie_domain_allowed(req_host, dd):
                    domain = dd
                    host_only = False
                else:
                    invalid = True
            elif k == "path":
                if a.startswith("/"):
                    path = a
            elif k == "secure":
                secure = True
            elif k == "httponly":
                httponly = True
            elif k == "max-age":
                try:
                    max_age = int(a)
                except Exception:
                    pass
            elif k == "expires":
                try:
                    dt = email.utils.parsedate_to_datetime(a)
                    if dt is not None:
                        if getattr(dt, "tzinfo", None) is None:
                            import datetime
                            dt = dt.replace(tzinfo=datetime.timezone.utc)
                        expires = int(dt.timestamp())
                        expires_set = True
                except Exception:
                    pass
        if invalid:
            return None
        # RFC 6265bis Cookie 前缀规则：浏览器会拒绝不合规的 __Secure-/__Host- Cookie，代理侧保持一致
        lname = name.lower()
        if lname.startswith("__secure-") and not secure:
            return None
        if lname.startswith("__host-"):
            if not secure or not host_only or path != "/":
                return None
        if max_age is not None:
            if max_age <= 0:
                return {"delete": True, "name": name, "domain": domain, "path": path, "ts": now}
            expires = int(now + max_age)
        if expires_set and expires <= int(now):
            return {"delete": True, "name": name, "domain": domain, "path": path, "ts": now}
        return {
            "name": name, "value": value, "domain": domain, "host_only": host_only,
            "path": path, "secure": bool(secure), "httponly": bool(httponly),
            "expires": int(expires or 0), "ts": now,
        }
    except Exception:
        return None


def _response_set_cookie_values(resp):
    if resp is None:
        return []
    hdrs = getattr(resp, "headers", None)
    if hdrs is None:
        return []
    vals = []
    try:
        if hasattr(hdrs, "get_all"):
            vals = hdrs.get_all("set-cookie") or []
        else:
            v = hdrs.get("set-cookie")
            if isinstance(v, (list, tuple)):
                vals = list(v)
            elif v:
                vals = [v]
    except Exception:
        vals = []
    out = []
    for v in vals:
        if isinstance(v, (list, tuple)):
            out.extend(str(x) for x in v if x)
        elif v:
            out.append(str(v))
    return out


def _update_response_cookies(flow):
    """采集响应 Set-Cookie（含 HttpOnly/Path/Secure/过期属性与删除事件），补齐只靠请求头收集会漏掉的新登录态。"""
    try:
        host = _cookie_host_key(flow.request.host)
        if not host:
            return False
        vals = _response_set_cookie_values(flow.response)
        if not vals:
            return False
        req_path = urllib.parse.urlparse(flow.request.path or "/").path or "/"
        now = time.time()
        changed = False
        for raw in vals:
            rec = _parse_set_cookie(raw, host, req_path, now)
            if rec and _apply_cookie_record(host, rec):
                changed = True
        if changed:
            _save_cookies()
        return changed
    except Exception:
        return False


def _cookie_path_match(req_path, cookie_path):
    """RFC 6265 path-match。"""
    rp = str(req_path or "/")
    cp = str(cookie_path or "/")
    if rp == cp:
        return True
    if not rp.startswith(cp):
        return False
    if cp.endswith("/"):
        return True
    return len(rp) > len(cp) and rp[len(cp)] == "/"


def _update_cookies(flow):
    """采集请求 Cookie 头；跨子域查找匹配的结构化记录并刷新值，保留 Domain/Path/Secure 等属性。"""
    try:
        host = _cookie_host_key(flow.request.host)
        if not host:
            return
        ck = flow.request.headers.get("cookie") or ""
        if not ck:
            return
        pairs = _cookie_header_to_map(ck)
        if not pairs:
            return
        now = time.time()
        req_path = urllib.parse.urlparse(flow.request.path or "/").path or "/"
        changed = False
        for name, value in pairs.items():
            best = None
            best_key = None
            best_ent = None
            with _LOCK:
                for hk, ent in list(_COOKIES.items()):
                    if not isinstance(ent, dict):
                        continue
                    jar = ent.get("jar")
                    if not isinstance(jar, list):
                        continue
                    for x in jar:
                        if not isinstance(x, dict) or str(x.get("name") or "") != name:
                            continue
                        dom = _cookie_host_key(x.get("domain"))
                        if not _cookie_domain_allowed(host, dom):
                            continue
                        p = str(x.get("path") or "/")
                        if not _cookie_path_match(req_path, p):
                            continue
                        try:
                            xts = float(x.get("ts") or 0)
                        except Exception:
                            xts = 0.0
                        key = (len(p), xts)
                        best_prev_key = ((len(str(best.get("path") or "/")), _safe_float(best.get("ts"), 0.0))
                                         if best is not None else None)
                        if best_prev_key is None or key > best_prev_key:
                            best, best_key, best_ent = x, hk, ent
                if best is not None:
                    best["value"] = value
                    best["ts"] = now
                    # 浏览器本次请求确实携带了该 Cookie，说明它仍有效；若旧记录的过期时间
                    # 已过期（例如只靠请求头捕获到刷新后的值），必须清掉过期时间，否则
                    # worker 筛选时会再次把它当成过期 Cookie 丢掉。
                    try:
                        _exp = int(best.get("expires") or 0)
                    except Exception:
                        _exp = 0
                    if _exp and _exp <= now:
                        best["expires"] = 0
                    m = best_ent.get("cookies")
                    if not isinstance(m, dict):
                        m = {}
                    m[name] = value
                    best_ent["cookies"] = m
                    best_ent["ts"] = now
                    _cookie_trim_entry(best_ent, best_key)
                    _COOKIES[best_key] = best_ent
            if best is None:
                _apply_cookie_record(host, {
                    "name": name, "value": value, "domain": host, "host_only": True,
                    "path": "/", "secure": False, "httponly": False, "expires": 0, "ts": now,
                })
            changed = True
        if changed:
            _save_cookies()
    except Exception:
        pass


def _note_site_page(url):
    """记录各站最近访问的观看页，供媒体请求缺 Referer 时按站点回退（不跨站乱用）。"""
    try:
        if not url or _site_registry is None:
            return
        ad = _site_registry.get_site_adapter(url=url)
        if not ad:
            return
        clean = str(url).split("#", 1)[0]
        with _LOCK:
            _LAST_SITE_PAGE[ad["site_id"]] = (clean, time.time())
            if len(_LAST_SITE_PAGE) > 200:
                keep = sorted(_LAST_SITE_PAGE, key=lambda k: float(_LAST_SITE_PAGE[k][1] or 0), reverse=True)[:100]
                for k in list(_LAST_SITE_PAGE):
                    if k not in keep:
                        _LAST_SITE_PAGE.pop(k, None)
    except Exception:
        pass


def _recent_site_page(site_id, max_age=21600.0):
    try:
        with _LOCK:
            ent = _LAST_SITE_PAGE.get(site_id)
        if not ent:
            return ""
        url, ts = ent
        if time.time() - float(ts or 0) <= float(max_age):
            return str(url or "")
    except Exception:
        pass
    return ""

def _enqueue_job(key, kind, url, site="", title="", headers=None, extra=None):
    if not key or not url:
        return False
    now = time.time()
    with _LOCK:
        if key in _QUEUED:
            ts = _QUEUED_AT.get(key)
            # 超过去重窗口后允许同一视频重新入队：失败后重播、或用户删掉文件后重看都能再试
            if ts is not None and now - ts < _QUEUE_TTL:
                return False
            _QUEUED.discard(key)
        _QUEUED.add(key)
        _QUEUED_AT[key] = now
        if len(_QUEUED) > 6000:
            # 防无限增长：只保留最近一半，避免把刚入队的任务清掉
            try:
                keep = set(sorted(_QUEUED_AT, key=lambda k: _QUEUED_AT.get(k, 0), reverse=True)[:3000])
                _QUEUED.intersection_update(keep)
                for k in list(_QUEUED_AT):
                    if k not in _QUEUED:
                        _QUEUED_AT.pop(k, None)
            except Exception:
                pass
    hdrs = dict(headers or {})
    site_id = ""
    ad = None
    try:
        if _site_registry is not None:
            # 直链任务若带观看页 Referer，以 Referer 页面所属站点为准（共享父域媒体 CDN 如 qq.com 才能正确归到微视/腾讯视频）
            ref_for_site = str(hdrs.get("referer") or "").strip()
            ad = _site_registry.get_site_adapter(url=ref_for_site) if ref_for_site else None
            if not ad:
                ad = _site_registry.get_site_adapter(url=url, label=site)
            if ad:
                site_id = str(ad.get("site_id") or "")
                if not hdrs.get("referer"):
                    hdrs["referer"] = hdrs.get("origin") or ad.get("referer") or url
                if not hdrs.get("origin") and ad.get("origin"):
                    hdrs["origin"] = ad.get("origin")
                if kind == "page" and site_id:
                    _note_site_page(hdrs.get("referer") or url)
    except Exception:
        pass
    job = {
        "key": key,
        "kind": kind,
        "url": url,
        "site": site or "",
        "site_id": site_id,
        "title": _clean_title(title),
        "headers": hdrs,
        "ts": time.time(),
    }
    if extra:
        job.update(extra)
    try:
        # 入队前强制落盘：避免 _save_cookies 的 0.8 秒节流导致 worker 读不到刚 Set-Cookie 的新登录态
        try:
            _save_cookies(force=True)
        except Exception:
            pass
        line = json.dumps(job, ensure_ascii=False)
        with _LOCK:
            # 若上次异常退出留下没有换行的半截 JSON 行，先补一个换行把它隔离成坏行；
            # 否则新任务会粘在残行后面，worker 的 json.loads 会把新任务一起丢弃。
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
                f.write(line + "\n")
        _log({"t": time.strftime("%H:%M:%S"), "event": "browser-queued",
              "key": key, "kind": kind, "site": job["site"], "title": job["title"] or url[:60]})
        return True
    except Exception as e:
        # 写队列失败时撤销去重标记，否则该视频在本次运行内永远不会再入队
        with _LOCK:
            _QUEUED.discard(key)
            _QUEUED_AT.pop(key, None)
        _log({"t": time.strftime("%H:%M:%S"), "event": "browser-failed", "key": key,
              "title": title, "err": f"写入任务失败：{e}", "site": site})
        return False


def _headers_for_media(flow):
    h = flow.request.headers
    hdr_referer = h.get("referer") or ""
    origin = h.get("origin") or ""
    referer = hdr_referer
    ad = None
    try:
        if _site_registry is not None:
            req_host = flow.request.host or ""
            req_url = getattr(flow.request, "pretty_url", "") or ""
            # 优先按 Referer 页面匹配站点；媒体 CDN 域名按媒体域映射回所属站点
            ad = _site_registry.get_site_adapter(url=referer) if referer else None
            if not ad:
                ad = _site_registry.get_site_adapter(url=req_url) or _site_registry.get_site_adapter(host=req_host)
            if ad:
                sid = ad.get("site_id") or ""
                if not referer:
                    # 只有 Origin（没有 Referer）时，优先用最近打开的本站观看页（完整视频 URL），
                    # 其次适配表默认 Referer；都不能才退回 Origin，避免把 Origin 根地址当观看页。
                    referer = _recent_site_page(sid) or ad.get("referer") or referer
                if not origin and ad.get("origin"):
                    origin = ad.get("origin") or ""
    except Exception:
        pass
    if not referer:
        referer = origin
    return {
        "referer": referer,
        "origin": origin,
        "cookie": h.get("cookie") or "",
        "user_agent": h.get("user-agent") or "",
    }


# ---------------- 页面 URL 识别 ----------------
def _registry_ref_from_url(url, host, path):
    """注册表扩展站点：page 入队 yt-dlp，sniff 只登记站点名/标题（由通用媒体嗅探兜底）。"""
    if _site_registry is None:
        return None
    try:
        site = _site_registry.match_site(host, path)
    except Exception:
        site = None
    if not site or site.get("mode") == "special":
        return None
    try:
        clean = _norm_page_url(url)
        digest = hashlib.sha1(clean.encode("utf-8", "replace")).hexdigest()[:16]
        ref = {"key": "%s:%s" % (site["id"], digest), "url": clean, "site": site["zh"],
               "enqueue": site.get("mode") == "page", "id": digest, "title": _get_title_for(clean)}
        if "/live" in (path or "").lower():
            ref["live_hint"] = True
        return ref
    except Exception:
        return None


def parse_page_url(url):
    """返回 dict(key,url,site,enqueue) 或 None。"""
    try:
        u = urllib.parse.urlparse(url)
        host = (u.hostname or "").lower()
        path = u.path or "/"
        q = urllib.parse.parse_qs(u.query)
    except Exception:
        return None
    if not host:
        return None

    # YouTube
    if _host_in(host, "youtube.com") or host == "youtu.be":
        vid = ""
        if host == "youtu.be":
            vid = path.strip("/").split("/")[0]
        elif path == "/watch":
            vid = (q.get("v") or [""])[0]
        elif path.startswith("/shorts/") or path.startswith("/live/") or path.startswith("/embed/"):
            vid = path.strip("/").split("/")[1] if len(path.strip("/").split("/")) > 1 else ""
        if re.fullmatch(r"[0-9A-Za-z_-]{11}", vid or ""):
            return {"key": "yt:" + vid, "url": "https://www.youtube.com/watch?v=" + vid,
                    "site": "YouTube", "enqueue": True, "id": vid,
                    "live_hint": path.startswith("/live/"), "title": _get_title_for(url)}
        return None

    # X / Twitter
    if host in ("x.com", "www.x.com", "mobile.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"):
        m = re.search(r"/status(?:es)?/(\d+)", path)
        if m:
            tid = m.group(1)
            return {"key": "x:" + tid, "url": "https://x.com/i/status/" + tid,
                    "site": "X", "enqueue": True, "id": tid, "title": _get_title_for(url)}
        m = re.search(r"/i/broadcasts/([0-9A-Za-z_-]+)", path)
        if m:
            bid = m.group(1)
            return {"key": "xbc:" + bid, "url": "https://x.com/i/broadcasts/" + bid,
                    "site": "X", "enqueue": True, "id": bid, "live_hint": True, "title": _get_title_for(url)}
        return None

    # Bilibili
    if _host_in(host, "bilibili.com"):
        # 直播间（live.bilibili.com/房间号）：交给页面任务，由 yt-dlp/直播探测处理
        if host.startswith("live.") and re.fullmatch(r"/(?:blanc/)?\d+/?", path):
            room = re.search(r"(\d+)", path).group(1)
            live_url = "https://live.bilibili.com/" + room
            return {"key": "bili:live:" + room, "url": live_url, "site": "B站",
                    "enqueue": True, "id": room, "live_hint": True, "title": _get_title_for(url)}
        m = re.search(r"/video/(BV[0-9A-Za-z]{10}|av\d+)", path, re.I)
        if m:
            vid = m.group(1)
            if vid.lower().startswith("av"):
                vid = vid.lower()
                key_vid = vid
            else:
                vid = "BV" + vid[2:]
                key_vid = vid
            # 多 P 视频必须把 ?p=N 带进任务键和 URL，否则在浏览器里看 P2 会误下载成 P1
            pno = 1
            try:
                pno = int((q.get("p") or ["1"])[0])
            except Exception:
                pno = 1
            pno = max(1, pno)
            page_url = "https://www.bilibili.com/video/" + vid + (("?p=%d" % pno) if pno > 1 else "")
            return {"key": "bili:" + key_vid + ((":p%d" % pno) if pno > 1 else ""), "url": page_url,
                    "site": "B站", "enqueue": True, "id": vid, "title": _get_title_for(page_url)}
        m = re.search(r"/bangumi/play/(ep\d+|ss\d+)", path, re.I)
        if m:
            eid = m.group(1).lower()
            return {"key": "bili:" + eid, "url": "https://www.bilibili.com/bangumi/play/" + eid,
                    "site": "B站", "enqueue": True, "id": eid, "title": _get_title_for(url)}
        return None
    if host == "b23.tv":
        code = path.strip("/").split("/")[0]
        if code:
            return {"key": "bili:short:" + code, "url": "https://b23.tv/" + code,
                    "site": "B站", "enqueue": True, "id": code, "title": _get_title_for(url)}

    # 抖音（网页版）
    if _host_in(host, "douyin.com") or _host_in(host, "iesdouyin.com"):
        m = re.search(r"/(?:video|note|share/video|slides)/(\d+)", path)
        if m:
            aid = m.group(1)
            return {"key": "dy:" + aid, "url": "https://www.douyin.com/video/" + aid,
                    "site": "抖音", "enqueue": True, "id": aid, "title": _get_title_for(url)}
        if host == "v.douyin.com":
            code = path.strip("/").split("/")[0]
            if code:
                return {"key": "dy:short:" + code, "url": "https://v.douyin.com/" + code + "/",
                        "site": "抖音", "enqueue": True, "id": code, "title": _get_title_for(url)}

    # Facebook 短链（fb.watch/xxxx）：跳转到 facebook.com 视频页，直接交给 yt-dlp
    if host == "fb.watch":
        code = path.strip("/").split("/")[0]
        if code:
            return {"key": "facebook:short:" + code, "url": "https://fb.watch/" + code + "/",
                    "site": "Facebook", "enqueue": True, "id": code, "title": _get_title_for(url)}

    # 百度好看视频 / 百度系视频：yt-dlp 不支持，靠媒体嗅探（只登记标题，不入队页面任务）
    if _host_in(host, "haokan.baidu.com"):
        vid = (q.get("vid") or [""])[0]
        if vid:
            return {"key": "baidu:haokan:" + vid, "url": url, "site": "百度好看",
                    "enqueue": False, "id": vid, "title": _get_title_for(url)}
        return None
    if _host_in(host, "mbd.baidu.com") and "videolanding" in path:
        nid = (q.get("nid") or [""])[0]
        return {"key": "baidu:mbd:" + (nid or "page"), "url": url, "site": "百度视频",
                "enqueue": False, "id": nid, "title": _get_title_for(url)}
    if _host_in(host, "baike.baidu.com") and "video" in path:
        clean = url.split("#", 1)[0]
        return {"key": "baidu:baike:" + hashlib.sha1(clean.encode()).hexdigest()[:12],
                "url": clean, "site": "百度百科", "enqueue": False, "title": _get_title_for(clean)}

    # 其他国内主流（yt-dlp 能直接处理就处理，不支持时由通用媒体嗅探兜底）
    if _host_in(host, "ixigua.com"):
        m = re.search(r"/(\d{8,})", path)
        if m:
            return {"key": "xigua:" + m.group(1), "url": "https://www.ixigua.com/" + m.group(1),
                    "site": "西瓜", "enqueue": True, "id": m.group(1), "title": _get_title_for(url)}
    if _host_in(host, "kuaishou.com", "gifshow.com"):
        m = re.search(r"/(?:short-video|photo)/([0-9A-Za-z_-]+)", path)
        if m:
            return {"key": "ks:" + m.group(1), "url": url, "site": "快手",
                    "enqueue": True, "id": m.group(1), "title": _get_title_for(url)}
    if _host_in(host, "weibo.com", "weibo.cn"):
        m = re.search(r"/(?:tv/show|status)/([0-9A-Za-z:]+)", path)
        if m:
            return {"key": "wb:" + m.group(1), "url": url, "site": "微博",
                    "enqueue": True, "id": m.group(1), "title": _get_title_for(url)}
        if host in ("video.weibo.com", "www.video.weibo.com") and path.rstrip("/") == "/show":
            fid = (q.get("fid") or [""])[0]
            if re.fullmatch(r"\d+:[0-9A-Za-z]+", fid or ""):
                return {"key": "wb:" + fid, "url": "https://video.weibo.com/show?fid=" + fid,
                        "site": "微博", "enqueue": True, "id": fid, "title": _get_title_for(url)}
        m = re.fullmatch(r"/(\d{5,})/([0-9A-Za-z]{6,})/?", path)
        if m:
            return {"key": "wb:" + m.group(2), "url": url, "site": "微博",
                    "enqueue": True, "id": m.group(2), "title": _get_title_for(url)}
    if _host_in(host, "xiaohongshu.com"):
        m = re.search(r"/(?:explore|discovery/item)/([0-9A-Za-z]+)", path)
        if m:
            return {"key": "xhs:" + m.group(1), "url": url, "site": "小红书",
                    "enqueue": True, "id": m.group(1), "title": _get_title_for(url)}
    if _host_in(host, "v.qq.com"):
        m = re.search(r"/x/(?:page|cover)/([0-9A-Za-z]+)", path)
        if m and path.endswith(".html"):
            return {"key": "qq:" + m.group(1), "url": url, "site": "腾讯视频",
                    "enqueue": True, "id": m.group(1), "title": _get_title_for(url)}
    if _host_in(host, "iqiyi.com"):
        m = re.search(r"/(v_[0-9A-Za-z]+)\.html", path)
        if m:
            return {"key": "iqiyi:" + m.group(1), "url": url, "site": "爱奇艺",
                    "enqueue": True, "id": m.group(1), "title": _get_title_for(url)}
    if _host_in(host, "youku.com"):
        m = re.search(r"/v_show/id_([0-9A-Za-z=]+)\.html", path)
        if m:
            return {"key": "youku:" + m.group(1), "url": url, "site": "优酷",
                    "enqueue": True, "id": m.group(1), "title": _get_title_for(url)}
    if _host_in(host, "mgtv.com"):
        m = re.search(r"/(?:b|h)/([0-9A-Za-z]+)", path)
        if m:
            return {"key": "mgtv:" + m.group(1), "url": url, "site": "芒果TV",
                    "enqueue": True, "id": m.group(1), "title": _get_title_for(url)}
    if _host_in(host, "acfun.cn"):
        m = re.search(r"/v/(ac[_\d]+)", path, re.I)
        if m:
            aid = m.group(1).lower()
            return {"key": "ac:" + aid, "url": url, "site": "AcFun",
                    "enqueue": True, "id": aid, "title": _get_title_for(url)}
        m = re.search(r"/bangumi/(a[ac][_\d]+)", path, re.I)
        if m:
            aid = m.group(1).lower()
            return {"key": "ac:" + aid, "url": url, "site": "AcFun",
                    "enqueue": True, "id": aid, "title": _get_title_for(url)}
    return _registry_ref_from_url(url, host, path)


def _yt_json_is_live(j, vid=""):
    """播放器 JSON 是否表示正在直播（isLive / 微格式 isLiveNow）。"""
    try:
        if not isinstance(j, dict):
            return False
        vd = j.get("videoDetails") or {}
        if not isinstance(vd, dict):
            return False
        if vid and str(vd.get("videoId") or "") != str(vid):
            return False
        if vd.get("isLive"):
            return True
        mf = j.get("microformat") or {}
        pm = mf.get("playerMicroformatRenderer") if isinstance(mf, dict) else {}
        lb = pm.get("liveBroadcastDetails") if isinstance(pm, dict) else {}
        return bool(isinstance(lb, dict) and lb.get("isLiveNow"))
    except Exception:
        return False


def _yt_html_live_hint(body, vid):
    """从 YouTube 页面内嵌的 ytInitialPlayerResponse 判断当前视频是否正在直播。"""
    try:
        if not body or not vid:
            return False
        text = (body[:3000000].decode("utf-8", "replace")
                if isinstance(body, (bytes, bytearray)) else str(body)[:3000000])
        m = re.search(r"ytInitialPlayerResponse\s*=\s*\{", text)
        if not m:
            return False
        start = m.end() - 1
        depth = 0
        in_str = False
        esc = False
        end = -1
        limit = min(len(text), start + 2000000)
        for i in range(start, limit):
            c = text[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
            else:
                if c == '"':
                    in_str = True
                elif c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        end = i + 1
                        break
        if end < 0:
            return False
        j = json.loads(text[start:end])
        return _yt_json_is_live(j, vid)
    except Exception:
        return False


def _yt_html_has_player_response(body):
    try:
        text = (body[:3000000].decode("utf-8", "replace")
                if isinstance(body, (bytes, bytearray)) else str(body)[:3000000])
        return bool(re.search(r"ytInitialPlayerResponse\s*=\s*\{", text))
    except Exception:
        return False


def _note_live_hint(key):
    """记下播放器确认的直播任务键，让已排队的页面任务也能被 worker 识别为直播。"""
    if not key:
        return
    try:
        now = time.time()
        with _LOCK:
            data = {}
            try:
                if os.path.isfile(LIVE_HINTS):
                    with open(LIVE_HINTS, "r", encoding="utf-8") as f:
                        raw = json.load(f)
                    if isinstance(raw, dict):
                        data = raw
            except Exception:
                data = {}
            data[str(key)] = now
            data = {k: v for k, v in data.items()
                    if isinstance(v, (int, float)) and now - float(v) < 600.0}
            if len(data) > 200:
                keep = sorted(data, key=lambda k: data.get(k, 0), reverse=True)[:100]
                data = {k: data[k] for k in keep}
            _atomic_json(LIVE_HINTS, data)
    except Exception:
        pass


def _handle_page_document(flow, url):
    _note_site_page(url)
    ref = _spa_ref_from_url(url)
    if ref:
        title = _get_title_for(url)
        body_html = b""
        try:
            if flow.response is not None:
                body_html = flow.response.content or b""
                if len(body_html) > 0:
                    m = _TITLE_RE.search(body_html[:300000].decode("utf-8", "replace"))
                    if m:
                        t = _clean_title(m.group(1))
                        if t and not re.match(r"^(YouTube|哔哩哔哩|好看视频|抖音)$", t, re.I):
                            title = t
                            _note_title((urllib.parse.urlparse(url).hostname or "").lower(), url, t)
        except Exception:
            pass
        if ref.get("enqueue"):
            if ref.get("site") == "B站" and _bili_key_seen(ref["key"]):
                return
            extra_page = {"page_url": url}
            try:
                _p_low = (urllib.parse.urlparse(url).path or "").lower()
            except Exception:
                _p_low = ""
            yt_live = False
            if ref.get("site") == "YouTube":
                has_pr = _yt_html_has_player_response(body_html)
                yt_live = bool(has_pr and _yt_html_live_hint(body_html, ref.get("id") or ""))
                # 没有内嵌 ytInitialPlayerResponse 的页面（验证码/同意页等）先不入队，
                # 等 /youtubei/v1/player 响应带准确的 isLive 状态再入队；若该响应也没抓到，
                # googlevideo 媒体嗅探仍会走 ytstreams 兜底保存。
                if not has_pr and not ref.get("live_hint") and "/live" not in _p_low:
                    return
            if ref.get("live_hint") or "/live" in _p_low or yt_live:
                extra_page["live_hint"] = True
                if ref.get("site") == "YouTube":
                    _note_live_hint(ref["key"])
            ok = _enqueue_job(ref["key"], "page", ref["url"], ref["site"], title,
                              headers={
                                  "referer": url,
                                  "user_agent": flow.request.headers.get("user-agent") or "",
                                  "cookie": flow.request.headers.get("cookie") or "",
                              },
                              extra=extra_page)
            if ok:
                _note_page_seen(ref["key"])
        return
    # 普通网页也记住 <title>（按 URL 归一化存储）：站内 SPA 换视频后媒体请求换了 Referer 仍能对上标题
    try:
        if flow.response is not None:
            body = flow.response.content or b""
            if body:
                m = _TITLE_RE.search(body[:300000].decode("utf-8", "replace"))
                if m:
                    t = _clean_title(m.group(1))
                    if t:
                        _note_title((urllib.parse.urlparse(url).hostname or "").lower(), url, t)
    except Exception:
        pass


# ---------------- 媒体任务 ----------------
_QUALITY_QUERY_KEYS = {
    "quality", "qn", "definition", "def", "level", "res", "resolution",
    "height", "bitrate", "br", "itag", "format", "video_bitrate", "audio_bitrate",
}
# 每次请求都会变的鉴权/过期/分片参数：比较“是否同一路径的不同视频”时不能算进去
_VOLATILE_QUERY_KEYS = {
    "token", "sig", "signature", "expire", "expires", "auth_key", "policy", "key-pair-id", "key_pair_id",
    "hdnea", "st", "e", "range", "rn", "rbuf", "cpn", "cver", "mh", "mm", "mn", "ms", "mv", "mt",
    "sparams", "ei", "exp", "txp", "spc", "a_bogus", "mstoken", "x-bogus", "w_rid", "wts",
    "deadline", "sign", "trid", "buvid", "b_nut", "webid",
}


def _page_job_handles(ref_url):
    """观看页已有待处理的页面解析任务时，不再重复入队同一页面的直链嗅探；页面任务失败后放行兜底。"""
    try:
        if not ref_url:
            return False
        ref = parse_page_url(ref_url)
        if not ref or not ref.get("enqueue") or not ref.get("key"):
            return False
        key = str(ref.get("key") or "")
        if key not in _QUEUED:
            return False
        _scan_failed_keys()
        fts = float(_FAILED_KEYS.get(key) or 0)
        qts = float(_QUEUED_AT.get(key) or 0)
        if fts and fts >= qts - 0.5:
            return False  # 页面任务失败，允许通用媒体嗅探兜底
        return True
    except Exception:
        return False


def _handle_direct_media(flow, url, ct, path_low):
    try:
        host = (flow.request.host or "").lower()
        if any(k in host for k in _IGNORE_MEDIA_HOSTS):
            # B站直播 CDN 的 FLV 直播流允许嗅探录制（点播 m4s/分片仍交由页面任务处理）
            if not ("bilivideo" in host and path_low.endswith((".flv", ".m3u8"))):
                return
        # 路径 m4s / ts 分片不直接处理（B站等由页面任务处理）
        if path_low.endswith((".m4s", ".ts", ".m4a", ".mp3", ".aac", ".vtt", ".srt")):
            return
        is_hls = ("mpegurl" in ct) or path_low.endswith(".m3u8")
        is_dash = ("dash+xml" in ct) or path_low.endswith(".mpd")
        is_video = ct.startswith(("video/mp4", "video/webm", "video/x-flv", "video/quicktime")) or bool(_MEDIA_EXT_RE.search(path_low))
        if not (is_hls or is_dash or is_video):
            return
        # 路径像视频但实际是网页/接口（登录页、错误页、播放统计 JSON）时不入队
        if ct.startswith(("text/html", "application/xhtml", "application/json", "text/plain")):
            return
        resp = flow.response
        status = resp.status_code if resp is not None else 0
        if status not in (200, 206):
            return
        clen = 0
        total = 0
        try:
            cl = resp.headers.get("content-length") or "0"
            clen = int(cl)
        except Exception:
            clen = 0
        try:
            mcr = re.search(r"bytes\s+\d+-\d+/(\d+)", resp.headers.get("content-range") or "")
            if mcr:
                total = int(mcr.group(1))
        except Exception:
            total = 0
        effective_size = total or clen
        if not is_hls and not is_dash and effective_size and effective_size < _MIN_MEDIA_BYTES:
            return
        # 去掉明显的广告/追踪
        lowurl = url.lower()
        if any(k in lowurl for k in ("/ad/", "advert", "doubleclick", "pagead", "tracking", "beacon")):
            return
        hdr = _headers_for_media(flow)
        ref_url = (hdr.get("referer") or "").split("#")[0]
        if ref_url:
            _note_site_page(ref_url)
        if _page_job_handles(ref_url):
            return
        title = _get_title_for(ref_url, url)
        if not title:
            # 从 referer 域名或媒体文件名取一个
            base = os.path.basename(urllib.parse.urlparse(url).path) or "视频"
            title = os.path.splitext(base)[0][:60] or "视频"
        # 同一观看页（同一视频）的媒体归到一个组：切清晰度后由 worker 只保留更清晰的一份
        ref_pid = _spa_ref_from_url(ref_url) if ref_url else None
        if ref_pid and ref_pid.get("key"):
            group = "page:" + str(ref_pid["key"])
        elif ref_url:
            group = "ref:" + hashlib.sha1(_norm_page_url(ref_url).encode("utf-8", "replace")).hexdigest()[:16]
        else:
            group = "media:" + host + urllib.parse.urlparse(url).path
        # key 原为 host+path，切换清晰度若同一路径靠 query 区分（如 itag/quality）会被去重挡住；
        # 把总大小纳入 key：同清晰度重试仍去重，不同清晰度（体积不同）可正常入队。
        # 体积未知或 HLS/DASH 清单没有体积可比时，退而用 query 里明确的清晰度参数区分。
        u = urllib.parse.urlparse(url)
        key_src = host + u.path
        qpairs = [(k, v) for k, vals in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()
                  for v in vals]
        qbits = sorted((k, v) for k, v in qpairs if k.lower() in _QUALITY_QUERY_KEYS)
        if not (is_hls or is_dash) and effective_size > 0:
            key_src += "|sz=" + str(effective_size)
        elif qbits:
            key_src += "|q=" + "&".join("%s=%s" % (k, v) for k, v in qbits)
        else:
            # 体积未知且没有明确清晰度参数：用去掉易变 token 后的 query 区分不同视频（同一路径不同 id）
            stable_qs = sorted((k, v) for k, v in qpairs if k.lower() not in _VOLATILE_QUERY_KEYS)
            if stable_qs:
                key_src += "|qs=" + "&".join("%s=%s" % (k, v) for k, v in stable_qs)
        key = "direct:" + hashlib.sha1(key_src.encode("utf-8", "replace")).hexdigest()[:16]
        ext = (".m3u8" if is_hls else ".mpd" if is_dash else
               ".webm" if (ct.startswith("video/webm") or path_low.endswith(".webm")) else
               ".flv" if (ct.startswith("video/x-flv") or path_low.endswith(".flv")) else
               ".mov" if (ct.startswith("video/quicktime") or path_low.endswith(".mov")) else ".mp4")
        # 站点标签优先取观看页 Referer 所属站点：共享父域媒体 CDN（如 qq.com 同时被腾讯视频/微视使用）
        # 仅凭媒体域名会误判为腾讯视频，导致 Cookie/请求头归属错误。
        site_label = _site_label(host)
        if ref_url:
            try:
                ref_label = _site_label(urllib.parse.urlparse(ref_url).hostname or "")
                if ref_label and ref_label != "网页视频":
                    site_label = ref_label
            except Exception:
                pass
        _enqueue_job(key, "direct", url, site_label, title, headers=hdr,
                     extra={"ext": ext, "content_type": ct, "referer_url": ref_url,
                            "clen": int(effective_size or clen or 0), "group": group,
                            "page_url": ref_url, "media_type": ("hls" if is_hls else "dash" if is_dash else "progressive"),
                            "live_hint": bool(ext == ".flv" and not effective_size)})
    except Exception as e:
        _log({"t": time.strftime("%H:%M:%S"), "event": "addon-error", "err": "direct:" + repr(e)[:200]})


def _site_label(host):
    h = (host or "").lower()
    for suf, label in (("haokan.baidu.com", "百度好看"), ("baidu.com", "百度"), ("bilibili.com", "B站"),
                       ("douyin.com", "抖音"), ("douyinvod.com", "抖音"), ("ixigua.com", "西瓜"),
                       ("weibo.com", "微博"), ("xiaohongshu.com", "小红书"), ("kuaishou.com", "快手"),
                       ("v.qq.com", "腾讯视频"), ("iqiyi.com", "爱奇艺"), ("youku.com", "优酷"),
                       ("mgtv.com", "芒果TV"), ("youtube.com", "YouTube"), ("googlevideo.com", "YouTube"),
                       ("x.com", "X"), ("twimg.com", "X")):
        if h == suf or h.endswith("." + suf):
            return label
    if _site_registry is not None:
        try:
            site = _site_registry.match_media_site(h)
            if site:
                return site["zh"]
        except Exception:
            pass
    return "网页视频"


# ---------------- YouTube 播放器响应 / 直链兜底 ----------------
def _yt_req_video_id(flow):
    """从 /youtubei/v1/player 请求体里取 videoId；SPA 切视频时它比 Referer 更能代表本次目标。"""
    try:
        c = flow.request.content
        if not c:
            return ""
        j = json.loads(c.decode("utf-8", "replace"))
        if isinstance(j, dict):
            vid = str(j.get("videoId") or "")
            if re.fullmatch(r"[0-9A-Za-z_-]{11}", vid):
                return vid
    except Exception:
        pass
    return ""


def _yt_nav_from_referer(flow):
    """YouTube 是 SPA：点进新视频不会重新加载整页 HTML。用站内请求的 Referer 及时跟进当前观看页。"""
    try:
        ref_url = flow.request.headers.get("referer") or ""
        ref = parse_page_url(ref_url)
        if ref and ref.get("site") == "YouTube" and ref.get("id") and ref["id"] != _LAST_YT_ID.get("id"):
            title = _get_title_for(ref.get("url") or "")
            _LAST_YT_ID.update({"id": ref["id"], "title": title or "", "ts": time.time()})
    except Exception:
        pass


def _handle_youtube_player_response(flow, body):
    try:
        j = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return
    if not isinstance(j, dict):
        return
    vd = j.get("videoDetails") or {}
    vid = str(vd.get("videoId") or "")
    title = _clean_title(vd.get("title") or "")
    if not vid and isinstance(j.get("videoId"), str):
        vid = j["videoId"]
    if re.fullmatch(r"[0-9A-Za-z_-]{11}", vid or ""):
        # 忽略广告 / 预加载推荐视频的 player 响应：只接受当前观看页 URL 对应的视频。
        # 例外：YouTube SPA 切到新视频时，/player 请求体里的 videoId 与响应一致且响应无广告标记，
        # 这时视为用户已切到新视频（即使 Referer 还是旧的，或原页面是推荐流）。
        expected = ""
        ref_for_headers = flow.request.headers.get("referer") or ""
        ref_pid = None
        try:
            ref_pid = parse_page_url(ref_for_headers)
            if ref_pid:
                expected = ref_pid.get("id") or ""
        except Exception:
            expected = ""
        expected = expected or str(_LAST_YT_ID.get("id") or "")
        req_vid = _yt_req_video_id(flow)
        is_ad = bool(j.get("adPlacements") or j.get("playerAds"))
        if req_vid and vid != req_vid and vid != expected:
            return
        if expected and vid != expected:
            # 仅当：请求体明确要的就是这个视频、响应不是广告、且带正常流信息时才视为切视频
            if not (req_vid == vid and not is_ad and isinstance(j.get("streamingData"), dict)):
                return
        _LAST_YT_ID.update({"id": vid, "title": title, "ts": time.time()})
        if title:
            _note_title("www.youtube.com", "https://www.youtube.com/watch?v=" + vid, title)
            _note_title("youtube.com", "", title)
            with _LOCK:
                ent = _YT_STREAMS.get(vid)
                if isinstance(ent, dict) and not ent.get("title"):
                    ent["title"] = title
        ps = (j.get("playabilityStatus") or {}).get("status")
        if ps and ps not in ("OK", "LIVE_STREAM_OFFLINE"):
            _log({"t": time.strftime("%H:%M:%S"), "event": "browser-blocked",
                  "site": "YouTube", "title": title or vid,
                  "err": str((j.get("playabilityStatus") or {}).get("reason") or ps)[:120]})
        # 直播标记：YouTube 正在直播的视频页地址通常是 /watch?v=...（不是 /live/...）。
        # 把播放器返回的直播状态写入页任务，worker 才会走直播录制（支持不限时），
        # 否则会被当成普通点播，20 分钟超时后中断。
        is_live = _yt_json_is_live(j, vid)
        # 把页任务补齐标题；带上浏览器真实 UA / Cookie / Referer，减少触发人机验证的概率
        key = "yt:" + vid
        if is_live:
            _note_live_hint(key)
        with _LOCK:
            already = key in _QUEUED and (time.time() - _QUEUED_AT.get(key, 0) < _QUEUE_TTL)
        if already and is_live:
            # 如果之前的页面任务已失败（例如开播前打开页面被判定为离线），立即放行一次直播重试。
            _scan_failed_keys()
            fts = float(_FAILED_KEYS.get(key) or 0)
            with _LOCK:
                qts = float(_QUEUED_AT.get(key) or 0)
            if fts and fts >= qts - 0.5:
                with _LOCK:
                    _QUEUED.discard(key)
                    _QUEUED_AT.pop(key, None)
                already = False
        if not already:
            # SPA 切视频时 Referer 可能还是上一个视频，页面任务的 Referer 必须指向本次视频本身
            if not ref_pid or (ref_pid.get("id") or "") != vid:
                ref_for_headers = "https://www.youtube.com/watch?v=" + vid
            page_extra = {"page_url": "https://www.youtube.com/watch?v=" + vid}
            if is_live:
                page_extra["live_hint"] = True
            ok = _enqueue_job(key, "page", "https://www.youtube.com/watch?v=" + vid, "YouTube", title,
                              headers={"referer": ref_for_headers,
                                       "user_agent": flow.request.headers.get("user-agent") or "",
                                       "cookie": flow.request.headers.get("cookie") or ""},
                              extra=page_extra)
            if ok:
                _note_page_seen(key)


def _yt_itag_height(itag, mime=""):
    try:
        h = int(_YT_ITAG_HEIGHT.get(str(itag or "").strip(), 0) or 0)
    except Exception:
        h = 0
    if h <= 0:
        m = re.search(r"(\d{3,4})p", str(mime or ""), re.I)
        if m:
            try:
                h = int(m.group(1))
            except Exception:
                h = 0
    return h


def _yt_pick_rank(pick):
    """清晰度排序值：画面高度优先，同高度按视频体积（码率）细分；只升不降。"""
    if not isinstance(pick, dict):
        return 0
    src = pick.get("video") or pick.get("muxed") or {}
    try:
        h = int(src.get("height") or _yt_itag_height(src.get("itag"), src.get("mime") or "") or 0)
    except Exception:
        h = 0
    try:
        clen = int(src.get("clen") or 0)
    except Exception:
        clen = 0
    return h * (10 ** 12) + max(0, clen)


def _runtime_link_format():
    """读取运行中可热更新的画质偏好（capture/runtime_settings.json），没有或损坏时回退环境变量。
    这样在软件里切换「视频画质」后，无需重启 mitmproxy/浏览器，下一次识别网页视频就采用新偏好。"""
    try:
        rp = os.path.join(ROOT, "runtime_settings.json")
        if os.path.isfile(rp):
            with open(rp, "r", encoding="utf-8") as f:
                d = json.load(f)
            v = str((d or {}).get("link_format") or "").strip().lower() if isinstance(d, dict) else ""
            if v in ("h264", "best"):
                return v
    except Exception:
        pass
    return str(os.environ.get("DY_LINK_FORMAT", "h264") or "h264").strip().lower()


def _yt_streams_snapshot(video_id):
    """锁内复制 YouTube 流信息：避免 timer/事件线程并发修改 _YT_STREAMS 导致遍历时字典大小变化。"""
    with _LOCK:
        ent = _YT_STREAMS.get(video_id)
        if not isinstance(ent, dict):
            return None
        streams = ent.get("streams") or {}
        if not isinstance(streams, dict):
            streams = {}
        return {
            "title": str(ent.get("title") or ""),
            "streams": {k: dict(v) for k, v in streams.items() if isinstance(v, dict)},
            "headers": dict(ent.get("headers") or {}) if isinstance(ent.get("headers"), dict) else {},
            "ts": ent.get("ts"),
        }


def _yt_mime_is_h264(s):
    mime = str(s.get("mime") or "").lower()
    return ("avc1" in mime) or ("h264" in mime) or ("h.264" in mime)


def _pick_ytstreams(video_id):
    """从已观察到的 googlevideo 直链里选最高的一套：
    - 优先原画（h264）模式：优先 H.264 MP4 + M4A（兼容 Windows 播放器），
      有 H.264 时优先于 AV1/VP9（即使后者分辨率更高），同编码按高度/码率最高；
    - 最佳画质（best）模式：不挑容器，按画面高度/码率选最高。
    切清晰度时新出现的更高清流会排在旧流前面，低清重播不会覆盖已选高清。"""
    ent = _yt_streams_snapshot(video_id)
    if not isinstance(ent, dict):
        return None, None, ""
    streams = ent.get("streams") or {}
    if not isinstance(streams, dict) or not streams:
        return None, None, ""
    prefer_h264 = _runtime_link_format() != "best"
    muxed = []
    vids = []
    auds = []
    for itag, s in list(streams.items()):
        if not isinstance(s, dict) or not s.get("url"):
            continue
        mime = str(s.get("mime") or "").lower()
        try:
            clen = int(s.get("clen") or 0)
        except Exception:
            clen = 0
        try:
            height = int(s.get("height") or _yt_itag_height(itag, mime) or 0)
        except Exception:
            try:
                height = int(_yt_itag_height(itag, mime) or 0)
            except Exception:
                height = 0
        if itag in _MUXED_ITAGS or (mime.startswith("video/") and s.get("muxed")):
            muxed.append((height, clen, itag, s))
        elif mime.startswith("audio/"):
            auds.append((clen, itag, s))
        elif mime.startswith("video/") or s.get("kind") == "video":
            vids.append((height, clen, itag, s))

    def _rank_video(x):
        return (x[0], x[1])

    def _pick_h264_pool(pool):
        avc = [x for x in pool if _yt_mime_is_h264(x[3])]
        if avc:
            return max(avc, key=_rank_video), 3
        mp4 = [x for x in pool if "mp4" in str(x[3].get("mime") or "").lower()]
        if mp4:
            return max(mp4, key=_rank_video), 2
        return max(pool, key=_rank_video), 1

    def _pick_audio(pool, video_mime=""):
        if prefer_h264 or "mp4" in str(video_mime or "").lower():
            m4a = [x for x in pool if "mp4" in str(x[2].get("mime") or "").lower()]
            return max(m4a or pool, key=lambda x: x[0])
        return max(pool, key=lambda x: x[0])

    dash_ok = bool(vids and auds)
    if dash_ok:
        if prefer_h264:
            v_choice, v_kind = _pick_h264_pool(vids)
            if muxed:
                m_choice, m_kind = _pick_h264_pool(muxed)
                if (m_kind > v_kind
                        or (m_kind == v_kind and _rank_video(m_choice) > _rank_video(v_choice))):
                    mheight, _mclen, _mitag, m = m_choice
                    pick = {"muxed": {"url": m["url"], "itag": m.get("itag"), "clen": m.get("clen"),
                                      "mime": m.get("mime"), "height": mheight}}
                    return pick, "muxed-%s" % m.get("itag"), ent.get("title") or ""
        else:
            v_choice = max(vids, key=_rank_video)
            if muxed:
                m_choice = max(muxed, key=_rank_video)
                if m_choice[0] > v_choice[0]:
                    mheight, _mclen, _mitag, m = m_choice
                    pick = {"muxed": {"url": m["url"], "itag": m.get("itag"), "clen": m.get("clen"),
                                      "mime": m.get("mime"), "height": mheight}}
                    return pick, "muxed-%s" % m.get("itag"), ent.get("title") or ""
        v_rank, _vclen, _vitag, v = v_choice
        a = _pick_audio(auds, v.get("mime") or "")
        pick = {"video": {"url": v["url"], "itag": v.get("itag"), "clen": v.get("clen"),
                          "mime": v.get("mime"), "height": v_rank},
                "audio": {"url": a[2]["url"], "itag": a[2].get("itag"), "clen": a[2].get("clen"),
                          "mime": a[2].get("mime")}}
        return pick, "dash-%s-%s" % (v.get("itag"), a[2].get("itag")), ent.get("title") or ""
    if muxed:
        if prefer_h264:
            m_choice, _mk = _pick_h264_pool(muxed)
        else:
            m_choice = max(muxed, key=_rank_video)
        mheight, _mclen, _mitag, m = m_choice
        pick = {"muxed": {"url": m["url"], "itag": m.get("itag"), "clen": m.get("clen"),
                          "mime": m.get("mime"), "height": mheight}}
        return pick, "muxed-%s" % m.get("itag"), ent.get("title") or ""
    return None, None, ""


def _flush_ytstreams(video_id, token=None):
    """等待一小段时间收齐音视频流后入队；切清晰度后更高清会另入一条升级任务，低清任务不会压制高清。"""
    with _LOCK:
        pend = _YT_PENDING.get(video_id)
        if token is not None and isinstance(pend, dict) and pend.get("timer") is not token:
            return  # 已有更新的清晰度流到达，旧定时器作废
        _YT_PENDING.pop(video_id, None)
    try:
        pick, quality, title = _pick_ytstreams(video_id)
        if not pick:
            return
        ent = _yt_streams_snapshot(video_id) or {}
        if not title:
            title = _get_title_for("https://www.youtube.com/watch?v=" + video_id)
        with _LOCK:
            last_id = dict(_LAST_YT_ID)
        if not title and last_id.get("id") == video_id:
            title = last_id.get("title") or ""
        title = title or video_id
        rank = _yt_pick_rank(pick)
        base_key = "ytstream:" + video_id
        now = time.time()
        with _LOCK:
            last = _YT_LAST_QUEUED.get(video_id)
            if isinstance(last, dict):
                last_rank = int(last.get("rank") or 0)
                if rank < last_rank:
                    return  # 用户切回低清：保留已入队/已保存的高清版本
                if rank == last_rank:
                    qts = _QUEUED_AT.get(last.get("key") or base_key)
                    if qts is not None and now - float(qts or 0) < _QUEUE_TTL:
                        return
                    key = last.get("key") or base_key
                    upgrade = False
                else:
                    if _SAFE_MODE and _flag("safe_no_upgrade"):
                        # 安全模式：切到更高清晰度时不重复下载/替换已保存版本，避免额外请求（safe_no_upgrade 开关）
                        return
                    suffix = re.sub(r"[^0-9A-Za-z_-]", "", str(quality or ""))[:40]
                    key = base_key + ":q:" + (suffix or str(rank))
                    upgrade = True
            else:
                key = base_key
                upgrade = False
        ok = _enqueue_job(key, "ytstreams", "https://www.youtube.com/watch?v=" + video_id, "YouTube", title,
                          headers=ent.get("headers") or {},
                          extra={"video_id": video_id, "streams": pick, "quality": quality,
                                 "quality_rank": rank, "upgrade": bool(upgrade)})
        if ok:
            with _LOCK:
                _YT_LAST_QUEUED[video_id] = {"rank": rank, "key": key, "quality": quality, "ts": time.time()}
    except Exception as e:
        _log({"t": time.strftime("%H:%M:%S"), "event": "addon-error", "err": "ytstreams flush:" + repr(e)[:200]})


def _maybe_enqueue_ytstreams(video_id):
    if not video_id:
        return
    pick, _quality, _title = _pick_ytstreams(video_id)
    if not pick:
        return
    if _YT_DEBOUNCE <= 0:
        _flush_ytstreams(video_id)
        return
    with _LOCK:
        now = time.time()
        ent = _YT_PENDING.get(video_id)
        if isinstance(ent, dict):
            # 用户刚切清晰度：把等待窗口顺延到最后一帧新流之后；最长不超过 4 倍防抖时间
            if now - float(ent.get("first") or now) >= _YT_DEBOUNCE * 4:
                return
            try:
                ent.get("timer").cancel()
            except Exception:
                pass
            first = float(ent.get("first") or now)
        else:
            first = now
        t = threading.Timer(_YT_DEBOUNCE, _flush_ytstreams, args=(video_id,))
        t.args = (video_id, t)
        t.daemon = True
        _YT_PENDING[video_id] = {"timer": t, "first": first}
        t.start()


_YT_REQUEST_VARIANT_KEYS = {"range", "rn", "rbuf", "cpn"}


def _yt_stream_sig(url):
    """直链身份签名：忽略仅随分段/播放请求变化的参数（range/rn/rbuf/cpn），
    但保留签名/过期/客户端标识等鉴权参数——同一清晰度重新播放时签名刷新必须更新 URL。"""
    try:
        u = urllib.parse.urlparse(url)
        q = [(k, v) for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True)
             if k.lower() not in _YT_REQUEST_VARIANT_KEYS]
        return urllib.parse.urlunparse(u._replace(query=urllib.parse.urlencode(q)))
    except Exception:
        return url


def _handle_yt_videoplayback(flow, url):
    try:
        # 请求发出时就记录当时正在看的视频：切视频瞬间旧视频还在传输的响应不会被误记到新视频名下
        meta = getattr(flow, "metadata", None) or {}
        vid = str(meta.get("dy_yt_vid") or _LAST_YT_ID.get("id") or "")
        if not vid:
            return
        u = urllib.parse.urlparse(url)
        q = urllib.parse.parse_qs(u.query)
        itag = (q.get("itag") or [""])[0]
        mime = (q.get("mime") or [""])[0]
        clen = 0
        try:
            clen = int((q.get("clen") or ["0"])[0])
        except Exception:
            clen = 0
        height = _yt_itag_height(itag, mime)
        # googlevideo 的 mime 可能是 video/mp4 或 audio/webm
        if not mime:
            if itag in ("139", "140", "141", "249", "250", "251", "256", "258", "325", "328", "338"):
                mime = "audio/webm"
            else:
                mime = "video/mp4"
        if url.startswith("//"):
            url = "https:" + url
        sig = _yt_stream_sig(url)
        with _LOCK:
            ent = _YT_STREAMS.get(vid)
            if not isinstance(ent, dict):
                ent = {"title": str(meta.get("dy_yt_title") or (_LAST_YT_ID.get("title") if _LAST_YT_ID.get("id") == vid else "") or ""),
                       "streams": {}, "ts": time.time()}
                _YT_STREAMS[vid] = ent
            if not ent.get("title") and meta.get("dy_yt_title"):
                ent["title"] = str(meta.get("dy_yt_title") or "")
            streams = ent.setdefault("streams", {})
            new_stream = False
            if itag:
                old_s = streams.get(itag)
                old_sig = ""
                if isinstance(old_s, dict):
                    old_sig = old_s.get("sig") or _yt_stream_sig(old_s.get("url") or "")
                # 同一清晰度重新播放时直链签名会刷新：必须更新成最新 URL
                if not isinstance(old_s, dict) or old_sig != sig:
                    ent["ts"] = time.time()
                    ent["headers"] = _headers_for_media(flow)
                    streams[itag] = {
                        "url": url, "itag": itag, "mime": mime, "clen": clen,
                        "muxed": itag in _MUXED_ITAGS, "height": height, "sig": sig,
                        "kind": "audio" if mime.startswith("audio/") else "video",
                    }
                    new_stream = True
        if new_stream:
            # 在锁内做一次快照再写盘（防止其它线程同时改字典导致 json.dump 失败），
            # 同时限制只保留最近的 40 个视频直链，避免 browser_streams.json 无限增长。
            with _LOCK:
                if len(_YT_STREAMS) > 40:
                    keep_ids = sorted(_YT_STREAMS, key=lambda k: float((_YT_STREAMS.get(k) or {}).get("ts") or 0),
                                      reverse=True)[:30]
                    for old_id in list(_YT_STREAMS):
                        if old_id not in keep_ids:
                            _YT_STREAMS.pop(old_id, None)
                snap_streams = json.loads(json.dumps(_YT_STREAMS, ensure_ascii=False))
            _atomic_json(STREAMS, snap_streams)
            _maybe_enqueue_ytstreams(vid)
    except Exception as e:
        _log({"t": time.strftime("%H:%M:%S"), "event": "addon-error", "err": "yt:" + repr(e)[:200]})


# ---------------- 请求钩子：Cookie / SPA API / YouTube 流 ----------------
def _parse_x_tweet_id(flow):
    try:
        u = urllib.parse.urlparse(flow.request.path)
        if "/graphql/" not in u.path:
            return ""
        q = urllib.parse.parse_qs(u.query)
        raw = (q.get("variables") or [""])[0]
        if not raw:
            # 少数 POST 请求 variables 在 JSON body
            try:
                if flow.request.method == "POST" and flow.request.content:
                    j = json.loads(flow.request.content.decode("utf-8", "replace"))
                    raw = json.dumps((j.get("variables") or {}) if isinstance(j, dict) else {})
            except Exception:
                raw = ""
        if raw:
            try:
                v = json.loads(raw) if raw.strip().startswith("{") else {}
            except Exception:
                v = {}
            for k in ("focalTweetId", "tweetId", "rest_id"):
                if v.get(k):
                    return str(v[k])
            # 有些 query 参数把 id 放在 URL 里
            m = re.search(r'"(?:focalTweetId|tweetId|rest_id)"\s*:\s*"(\d+)"', raw)
            if m:
                return m.group(1)
    except Exception:
        pass
    return ""


def _bili_norm_bv(s):
    s = str(s or "").strip()
    if len(s) == 12 and s[:2].lower() == "bv" and re.fullmatch(r"[0-9A-Za-z]{10}", s[2:]):
        s = "BV" + s[2:]
    return s if re.fullmatch(r"BV[0-9A-Za-z]{10}", s) else ""


def _bili_key_seen(key):
    """B站任务键是否已入过队（含 av<->BV 同一视频的别名去重）。"""
    if not key:
        return False
    if _page_seen_recent(key):
        return True
    m = re.match(r"^bili:(av\d+|BV[0-9A-Za-z]{10})(:p\d+)?$", str(key))
    if not m:
        return False
    vid, suf = m.group(1), m.group(2) or ""
    if vid.lower().startswith("av"):
        bv = _BILI_AV2BV.get(vid[2:], "")
        alt = ("bili:" + bv + suf) if bv else ""
    else:
        aid = _BILI_BV2AID.get(vid.lower(), "")
        alt = ("bili:av" + aid + suf) if aid else ""
    return bool(alt and _page_seen_recent(alt))


def _bili_page_url(bvid, pno=1):
    pno = max(1, int(pno or 1))
    return "https://www.bilibili.com/video/" + bvid + (("?p=%d" % pno) if pno > 1 else "")


def _bili_ref_pno(ref):
    """从当前 B站页面 URL/任务键解析分P号；SPA 切换分P时 Referer 已带 ?p=N，不能再固定成 P1。"""
    try:
        pno = 1
        if isinstance(ref, dict):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(ref.get("url") or "").query)
            vals = q.get("p") or []
            if vals:
                pno = int(vals[0])
            else:
                m = re.search(r":p(\d+)$", str(ref.get("key") or ""))
                if m:
                    pno = int(m.group(1))
        return max(1, pno)
    except Exception:
        return 1


# [Author Watermark] Glum Ghost (666906) · GitHub: https://github.com/666906 · 欢迎关注 / Follow on GitHub
def _enqueue_bili_page(flow, bvid, pno=1, title="", via="api", headers_override=None):
    bvid = _bili_norm_bv(bvid)
    if not bvid:
        return False
    pno = max(1, int(pno or 1))
    url = _bili_page_url(bvid, pno)
    key = "bili:" + bvid + ((":p%d" % pno) if pno > 1 else "")
    if _bili_key_seen(key):
        return False
    if isinstance(headers_override, dict):
        headers = dict(headers_override)
        ref = headers.get("referer") or url
    else:
        h = flow.request.headers if flow is not None else {}
        ref = (h.get("referer") or "https://www.bilibili.com/") if h else "https://www.bilibili.com/"
        headers = {"referer": ref, "user_agent": (h.get("user-agent") or ""),
                   "cookie": (h.get("cookie") or "")}
    ok = _enqueue_job(key, "page", url, "B站", title or _get_title_for(url),
                      headers=headers,
                      extra={"page_url": ref, "via": via})
    if ok:
        _note_page_seen(key)
    return ok


def _bili_learn_view_map(j):
    """从 B站 view 接口响应学习 pages[].cid -> 分P；切 P 后 playurl 先到时用它补入队。"""
    try:
        d = j.get("data") or {}
        bvid = _bili_norm_bv(d.get("bvid") or "")
        if not bvid:
            return
        title = _clean_title(d.get("title") or "")
        if title:
            _note_title("www.bilibili.com", "https://www.bilibili.com/video/" + bvid, title)
        # av 页面和 BV 页面是同一个视频：记住映射，并把已入过队的 av/BV 别名记为已见，避免重复下载
        aid = str(d.get("aid") or "")
        if aid.isdigit():
            _BILI_AV2BV[aid] = bvid
            _BILI_BV2AID[bvid.lower()] = aid
            pnos = []
            for pg in (d.get("pages") or []):
                try:
                    pnos.append(max(1, int(pg.get("page") or 1)))
                except Exception:
                    continue
            for pno in (pnos or [1]):
                suf = (":p%d" % pno) if pno > 1 else ""
                av_key = "bili:av" + aid + suf
                bv_key = "bili:" + bvid + suf
                if _page_seen_recent(av_key) or _page_seen_recent(bv_key):
                    _note_page_seen(av_key)
                    _note_page_seen(bv_key)
            if len(_BILI_AV2BV) > 3000:
                for k in list(_BILI_AV2BV)[:1000]:
                    old_bv = _BILI_AV2BV.pop(k, "")
                    if old_bv:
                        _BILI_BV2AID.pop(old_bv.lower(), None)
        for pg in d.get("pages") or []:
            try:
                cid = str(pg.get("cid") or "")
                pno = max(1, int(pg.get("page") or 1))
                ptitle = _clean_title(pg.get("part") or title)
            except Exception:
                continue
            if not cid:
                continue
            _BILI_CID_MAP[(bvid.lower(), cid)] = {"bvid": bvid, "pno": pno, "title": ptitle or title, "ts": time.time()}
            # 若播放器在 view 响应之前就请求了这个 cid，这里补入队（沿用 playurl 请求带来的 Cookie/UA/Referer）
            pk = (bvid.lower(), cid)
            if pk in _BILI_PENDING_CIDS:
                pend = _BILI_PENDING_CIDS.pop(pk, None)
                pend_h = pend.get("headers") if isinstance(pend, dict) else None
                key = "bili:" + bvid + ((":p%d" % pno) if pno > 1 else "")
                if not _bili_key_seen(key):
                    _enqueue_bili_page(None, bvid, pno, title=ptitle or title, via="cid-late",
                                       headers_override=pend_h)
        if len(_BILI_CID_MAP) > 5000:
            keep = set(sorted(_BILI_CID_MAP, key=lambda k: _BILI_CID_MAP[k].get("ts", 0), reverse=True)[:2500])
            for k in list(_BILI_CID_MAP):
                if k not in keep:
                    _BILI_CID_MAP.pop(k, None)
        if len(_BILI_PENDING_CIDS) > 300:
            for k in sorted(_BILI_PENDING_CIDS,
                            key=lambda x: float((_BILI_PENDING_CIDS[x].get("ts") if isinstance(_BILI_PENDING_CIDS[x], dict) else _BILI_PENDING_CIDS[x]) or 0))[:-100]:
                _BILI_PENDING_CIDS.pop(k, None)
    except Exception:
        pass


def _enqueue_bili_ref(flow, ref, via="spa-ref"):
    """按当前 Referer 页面补入队；保留真实分P号，番剧 ep 页面直接按原任务键入队。"""
    if not ref or not ref.get("enqueue") or not ref.get("key"):
        return False
    key = ref["key"]
    if _bili_key_seen(key):
        return False
    url = ref.get("url") or ""
    if str(key).startswith(("bili:ep", "bili:ss", "bili:av")):
        title = ref.get("title") or _get_title_for(url)
        ok = _enqueue_job(key, "page", url, "B站", title,
                          headers=_flow_page_headers(flow, url),
                          extra={"page_url": url, "via": via})
        if ok:
            _note_page_seen(key)
        return ok
    return _enqueue_bili_page(flow, ref.get("id") or "", _bili_ref_pno(ref),
                              title=ref.get("title") or "", via=via,
                              headers_override=_flow_page_headers(flow, url))


def _handle_bilibili_api_request(flow):
    try:
        host = (flow.request.host or "").lower()
        if not _host_in(host, "bilibili.com"):
            return
        if (flow.request.headers.get("sec-fetch-dest") or "").lower() == "document":
            return  # 整页文档交给 HTML 响应钩子处理，避免把上一页 Referer 当当前页
        # 只在当前页面本身是 B站视频/番剧页时才根据 API 参数入队：
        # 避免首页/推荐流的预取接口把未观看的视频当成已观看视频刷进队列
        ref = parse_page_url(flow.request.headers.get("referer") or "")
        if not ref or ref.get("site") != "B站" or not ref.get("enqueue"):
            return
        u = urllib.parse.urlparse(flow.request.path)
        path = u.path or ""
        q = urllib.parse.parse_qs(u.query)
        # 1) 详情接口：目标 bvid 与当前页不同 → 点了相关视频/换视频；相同但当前页没见过 HTML →
        #    SPA 原地换视频（例如推荐流或站内跳转没重新拉文档），也要补入队
        if "/x/web-interface/view" in path:
            bvid = _bili_norm_bv((q.get("bvid") or [""])[0])
            if bvid:
                ref_bv = _bili_norm_bv(ref.get("id") or "")
                if not ref_bv:
                    m_av = re.fullmatch(r"av(\d+)", str(ref.get("id") or ""), re.I)
                    if m_av:
                        ref_bv = _BILI_AV2BV.get(m_av.group(1), "")
                if ref_bv:
                    if bvid != ref_bv:
                        _enqueue_bili_page(flow, bvid, 1, via="view-other")
                    elif not _bili_key_seen(ref["key"]):
                        # SPA 原地换分 P 时地址栏 ?p=N 已变但页面没重新加载：按当前地址的分 P 入队，别错入 P1
                        _enqueue_bili_page(flow, bvid, _bili_ref_pno(ref), via="view-spa")
                # ref 是 av 页面但尚未从 view 响应学到映射：不在这里重复入队，
                # av 页面任务已由文档钩子入队；映射学到后后续 playurl/cid 会按别名去重或补入队
            return
        # 2) 播放地址/播放器接口：按 cid 判断是否切了分 P（清晰度切换同 cid 不会重复入队）
        if "playurl" in path or "/x/player/" in path:
            ep_id = (q.get("ep_id") or [""])[0]
            if re.fullmatch(r"\d{4,}", str(ep_id or "")):
                ep_key = "bili:ep" + ep_id
                if not _page_seen_recent(ep_key):
                    ep_url = "https://www.bilibili.com/bangumi/play/ep" + ep_id
                    title_ep = (_get_title_for(ep_url) or _get_title_for(ref.get("url") or "")
                                or ref.get("title") or "")
                    ep_ok = _enqueue_job(ep_key, "page", ep_url, "B站", title_ep,
                                         headers=_flow_page_headers(flow, ref.get("url") or ""),
                                         extra={"page_url": ref.get("url") or "", "via": "playurl-ep"})
                    if ep_ok:
                        _note_page_seen(ep_key)
                return
            cid = str((q.get("cid") or [""])[0] or "")
            bvid = _bili_norm_bv((q.get("bvid") or [""])[0]) or _bili_norm_bv(ref.get("id") or "")
            q_av = str((q.get("avid") or q.get("aid") or [""])[0] or "")
            if not bvid and q_av.isdigit():
                bvid = _BILI_AV2BV.get(q_av, "")
            if bvid and cid:
                hit = _BILI_CID_MAP.get((bvid.lower(), cid))
                if hit:
                    pno = int(hit.get("pno") or 1)
                    _enqueue_bili_page(flow, bvid, pno, title=hit.get("title") or "", via="playurl-cid")
                    return
                _BILI_PENDING_CIDS[(bvid.lower(), cid)] = {
                    "ts": time.time(),
                    "headers": _flow_page_headers(flow, ref.get("url") or ""),
                }
            # 解析不了 cid 时至少别漏掉当前 referer 的新页面（保留真实分P，避免看 P2 却把 P1 入队）
            if not _bili_key_seen(ref["key"]):
                _enqueue_bili_ref(flow, ref, via="playurl-ref")
            return
        # 3) 其他站内接口：当前页没被 HTML 文档入过队（SPA 切换/浏览器缓存加载）时补入队
        if not _bili_key_seen(ref["key"]):
            _enqueue_bili_ref(flow, ref, via="spa-ref")
        # 不再凭 aid/avid 盲目入队（播放器心跳/推荐预取接口常带随机 aid）
    except Exception:
        pass


def _handle_douyin_api_request(flow):
    try:
        host = (flow.request.host or "").lower()
        if not (_host_in(host, "douyin.com") or _host_in(host, "iesdouyin.com")):
            return
        if (flow.request.headers.get("sec-fetch-dest") or "").lower() == "document":
            return  # 文档导航由 HTML 响应钩子处理
        path = flow.request.path or ""
        # 桌面客户端的 aweme/v1 接口不当作浏览器流量（避免和抖音客户端抓流重复）
        if "/aweme/v1/" in path and "/web/" not in path:
            return
        q = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
        aid = ""
        for k in ("aweme_id", "modal_id", "item_id", "group_id"):
            vals = q.get(k) or []
            if vals and re.fullmatch(r"\d{8,}", str(vals[0])):
                aid = str(vals[0])
                break
        referer = flow.request.headers.get("referer") or ""
        ref = _douyin_ref_from_url(referer)
        if aid:
            # 当前观看页已经指向另一个视频时，带旧/推荐 id 的接口多为预取：优先保存当前页，避免刷进未看的视频
            if ref and ref.get("id") and ref.get("id") != aid:
                if not _page_seen_recent(ref["key"]):
                    _enqueue_spa_page(flow, ref, via="douyin-spa")
                return
            key = "dy:" + aid
            if not _page_seen_recent(key):
                title = (ref or {}).get("title") if ref and ref.get("id") == aid else ""
                title = title or _get_title_for("https://www.douyin.com/video/" + aid) or _get_title_for(referer)
                ok_dy = _enqueue_job(key, "page", "https://www.douyin.com/video/" + aid, "抖音", title,
                                     headers={"referer": referer or "https://www.douyin.com/",
                                              "cookie": flow.request.headers.get("cookie") or "",
                                              "user_agent": flow.request.headers.get("user-agent") or ""},
                                     extra={"page_url": referer, "via": "api"})
                if ok_dy:
                    _note_page_seen(key)
        # SPA 切视频后很多接口不带目标 id，但 Referer 已是 /video/<新id> 或 ?modal_id=<新id>
        if ref and ref.get("enqueue") and (not aid or ref.get("id") != aid) and not _page_seen_recent(ref["key"]):
            _enqueue_spa_page(flow, ref, via="douyin-spa")
    except Exception:
        pass


# ---------------- mitmproxy 钩子 ----------------
class BrowserCapture:
    def request(self, flow: http.HTTPFlow):
        try:
            if not _sec_fetch_browserish(flow):
                return
            _update_cookies(flow)
            host = (flow.request.host or "").lower()
            url = flow.request.pretty_url
            path = flow.request.path or ""
            low_path = path.lower()
            if _host_in(host, "youtube.com") or host == "youtu.be":
                ref = parse_page_url(url)
                if ref and ref.get("site") == "YouTube":
                    title = _get_title_for(ref.get("url") or "")
                    _LAST_YT_ID.update({"id": ref["id"], "title": title or "", "ts": time.time()})
                # SPA 切视频后，站内接口的 Referer 已变成新 watch/shorts 地址：同步当前观看 ID；
                # 文档导航请求的 Referer 是上一页，不能拿来覆盖当前视频或入队。
                # 页任务统一等 /youtubei/v1/player 响应再入队（响应里有准确的 isLive 直播标记），
                # 避免这里提前用旧 Referer 入队后，播放器返回的直播状态被去重逻辑丢掉；
                # 即使 player 响应缺失，googlevideo 媒体嗅探仍会走 ytstreams 任务兜底保存。
                is_doc = (flow.request.headers.get("sec-fetch-dest") or "").lower() == "document"
                if not ref and not is_doc:
                    _yt_nav_from_referer(flow)
            if host in ("x.com", "www.x.com", "mobile.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"):
                tid = _parse_x_tweet_id(flow)
                if tid:
                    key = "x:" + tid
                    if not _page_seen_recent(key):
                        ok_x = _enqueue_job(key, "page", "https://x.com/i/status/" + tid, "X", "",
                                            headers={"referer": flow.request.headers.get("referer") or "https://x.com/",
                                                     "cookie": flow.request.headers.get("cookie") or "",
                                                     "user_agent": flow.request.headers.get("user-agent") or ""},
                                            extra={"page_url": flow.request.headers.get("referer") or "", "via": "graphql"})
                        if ok_x:
                            _note_page_seen(key)
                # 推荐流/单条推文 SPA 切换时 Referer 变成新推文地址；文档导航的 Referer 是上一页，跳过
                is_doc = (flow.request.headers.get("sec-fetch-dest") or "").lower() == "document"
                xref = parse_page_url(flow.request.headers.get("referer") or "")
                if not is_doc and xref and xref.get("site") == "X" and xref.get("enqueue") and (not tid or xref.get("id") == tid):
                    if not _page_seen_recent(xref["key"]):
                        _enqueue_spa_page(flow, xref, via="x-spa")
            if _host_in(host, "bilibili.com"):
                _handle_bilibili_api_request(flow)
            if _host_in(host, "douyin.com") or _host_in(host, "iesdouyin.com"):
                _handle_douyin_api_request(flow)
            if _host_in(host, "googlevideo.com") and "/videoplayback" in low_path:
                # 绑定该媒体请求发起时的观看视频，防止切视频竞态串台
                try:
                    flow.metadata["dy_yt_vid"] = str(_LAST_YT_ID.get("id") or "")
                    flow.metadata["dy_yt_title"] = str(_LAST_YT_ID.get("title") or "")
                except Exception:
                    pass
            # 新增 page 站点的 SPA 切视频：文档没重载时，站内接口 Referer 已指向新视频页
            try:
                is_doc = (flow.request.headers.get("sec-fetch-dest") or "").lower() == "document"
                ref_url = (flow.request.headers.get("referer") or "").split("#")[0]
                if not is_doc and ref_url and _site_registry is not None:
                    ru = urllib.parse.urlparse(ref_url)
                    rsite = _site_registry.match_site((ru.hostname or "").lower(), ru.path or "/")
                    if rsite and rsite.get("mode") == "page":
                        rref = parse_page_url(ref_url)
                        if rref and rref.get("enqueue") and not _page_seen_recent(rref["key"]):
                            _enqueue_spa_page(flow, rref, via="page-spa")
            except Exception:
                pass
        except Exception as e:
            _log({"t": time.strftime("%H:%M:%S"), "event": "addon-error", "err": repr(e)[:250]})

    def response(self, flow: http.HTTPFlow):
        try:
            if not _sec_fetch_browserish(flow):
                return
            req = flow.request
            resp = flow.response
            if resp is None:
                return
            _update_response_cookies(flow)
            url = req.pretty_url
            host = (req.host or "").lower()
            ct = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
            path = urllib.parse.urlparse(url).path or "/"
            low_path = path.lower()

            # 1) HTML 页面文档：识别站点 + 标题 + 入队
            if ct in ("text/html", "application/xhtml+xml") and resp.status_code in (200, 206):
                _handle_page_document(flow, url)
                return

            # 2) YouTube 播放器 API 响应
            if _host_in(host, "youtube.com") and "/youtubei/v1/player" in req.path:
                try:
                    body = resp.content or b""
                    if body:
                        _handle_youtube_player_response(flow, body)
                except Exception:
                    pass
                return

            # 3) B站详情 API 标题 + 分 P cid 映射（切 P/清晰度时用于确认当前播放的是哪一 P）
            if _host_in(host, "bilibili.com") and "/x/web-interface/view" in req.path and "json" in ct:
                try:
                    j = json.loads((resp.content or b"{}").decode("utf-8", "replace"))
                    _bili_learn_view_map(j)
                except Exception:
                    pass
                return

            # 4) YouTube 媒体直链（只在浏览器成功拿到 200/206 时记录，避免记录 403 死链）
            if _host_in(host, "googlevideo.com") and "/videoplayback" in low_path:
                if resp.status_code in (200, 206):
                    _handle_yt_videoplayback(flow, url)
                return

            # 5) 通用媒体嗅探
            _handle_direct_media(flow, url, ct, low_path)
        except Exception as e:
            _log({"t": time.strftime("%H:%M:%S"), "event": "addon-error", "err": repr(e)[:250]})


addons = [BrowserCapture()]
_log({"t": time.strftime("%H:%M:%S"), "event": "browser-addon-loaded", "pid": os.getpid()})
