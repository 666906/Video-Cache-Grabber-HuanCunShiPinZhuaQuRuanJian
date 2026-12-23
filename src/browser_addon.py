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
import fnmatch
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

try:
    import task_store as _task_store
except Exception:  # pragma: no cover
    _task_store = None

try:
    import resource_filter as _resource_filter
except Exception:  # pragma: no cover
    _resource_filter = None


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
DEEP_SNIFF_ONCE_FILE = os.path.join(ROOT, "deep_sniff_once.json")
M3U8_CACHE_DIR = os.path.join(ROOT, "m3u8_cache")
M3U8_CACHE_INDEX = os.path.join(ROOT, "m3u8_cache_index.jsonl")
_M3U8_INDEX_CACHE = {"sig": "init", "map": {}}
_DEEP_ONCE_CACHE = {"sig": "init", "map": {}}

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
                elif any(k in j for k in ("safe_no_upgrade", "safe_limit_rate", "concurrent_fragments", "advanced_features")):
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


# ----------------------------------------------------------------------
# v4.6.0 选择性 TLS 解密（借鉴 res-downloader 的选择性 MITM 思路，代码自行实现）
#   · 证书固定、系统更新、登录/支付类域名默认不拆 TLS，直接透明隧道转发，避免站点/软件断网；
#   · 用户可在高级设置追加规则：example.com（含子域名）、*.example.com、!host（强制解密，覆盖先前规则）；
#   · 内置规则在前、用户规则在后，最后一条命中的规则生效；localhost/回环地址永远不拦截。
# ----------------------------------------------------------------------
_DEFAULT_TLS_PASSTHROUGH = (
    "accounts.google.com", "accounts.youtube.com", "myaccount.google.com",
    "*.googleapis.com", "*.gstatic.com", "*.googleusercontent.com",
    "*.apple.com", "*.icloud.com", "*.mzstatic.com",
    "*.microsoft.com", "*.windowsupdate.com", "*.live.com", "*.office.com",
    "*.mozilla.org", "*.mozilla.net", "*.firefox.com",
    "*.doubleclick.net", "*.googlesyndication.com", "*.googleadservices.com",
    "*.google-analytics.com", "*.googletagmanager.com",
)
TLS_RULES_FILE = os.path.join(ROOT, "tls_passthrough.txt")
_TLS_RULES_CACHE = {"key": "init", "rules": None, "logged": {}}


def _parse_tls_rule_tokens(raw):
    out = []
    if isinstance(raw, (list, tuple)):
        parts = [str(x or "") for x in raw]
    else:
        parts = re.split(r"[\n,;，；\s]+", str(raw or ""))
    for tok in parts:
        s = str(tok or "").strip()
        if not s:
            continue
        neg = s.startswith("!")
        if neg:
            s = s[1:].strip()
        if "://" in s:
            try:
                s = urllib.parse.urlparse(s).hostname or ""
            except Exception:
                s = ""
        if s.count(":") == 1 and s.rsplit(":", 1)[1].isdigit():
            s = s.rsplit(":", 1)[0]
        s = s.rstrip(".").lower()
        if not s or len(s) > 120 or not re.fullmatch(r"[a-z0-9*._-]+", s):
            continue
        out.append((neg, s))
    return out


def _load_tls_rules():
    """返回 [(neg, pattern), ...]：内置安全透传 + 用户规则（文件按 mtime 热加载，其次环境变量）。
    v4.9.0：高级功能总开关关闭时忽略用户追加规则（保留内置安全透传），缓存键纳入开关状态以支持热切换。"""
    adv_on = bool(_flag("advanced_features"))
    try:
        st = os.stat(TLS_RULES_FILE) if os.path.isfile(TLS_RULES_FILE) else None
        key = ((st.st_mtime_ns, st.st_size) if st is not None else ("env", os.environ.get("DY_TLS_PASSTHROUGH", "")), adv_on)
    except Exception:
        st, key = None, (("env", ""), adv_on)
    if _TLS_RULES_CACHE.get("key") == key:
        return _TLS_RULES_CACHE.get("rules") or []
    user_raw = ""
    if adv_on and st is not None:
        try:
            with open(TLS_RULES_FILE, "r", encoding="utf-8") as f:
                user_raw = f.read(20000)
        except Exception:
            user_raw = ""
    elif adv_on:
        user_raw = os.environ.get("DY_TLS_PASSTHROUGH", "")
    rules = [(False, p) for p in _DEFAULT_TLS_PASSTHROUGH] + _parse_tls_rule_tokens(user_raw)
    _TLS_RULES_CACHE["key"] = key
    _TLS_RULES_CACHE["rules"] = rules
    return rules


def _tls_host_match(host, pattern):
    h = str(host or "").lower().rstrip(".")
    p = str(pattern or "").lower().rstrip(".")
    if not h or not p:
        return False
    if p.startswith("*."):
        base = p[2:]
        return h == base or h.endswith("." + base)
    if "*" in p or "?" in p:
        return fnmatch.fnmatchcase(h, p)
    return h == p or h.endswith("." + p)


def _tls_should_bypass(host):
    if not _flag("selective_mitm"):
        return False
    h = str(host or "").lower().rstrip(".")
    if not h or h in ("localhost", "127.0.0.1", "::1"):
        return False
    decision = False
    for neg, pat in _load_tls_rules():
        if _tls_host_match(h, pat):
            decision = not neg
    return decision


# ----------------------------------------------------------------------
# v4.7.0 页面级深度嗅探 POC（功能启发自猫抓 / res-downloader 等页面嗅探思路，代码独立编写）
#   · 仅对白名单站点 HTML 注入同源只读脚本：不拦截/不改写站点自身请求与播放逻辑；
#   · 采集 DOM video/source、Resource Timing、fetch/XHR 媒体链接，并通过已有任务队列保存；
#   · 诊断 MSE / MediaRecorder / WebRTC 线索；MediaRecorder 停止时小体积 Blob（≤48MB）可回传保存；
#   · WebRTC 仅上报诊断，不尝试重编码录制（不兼容且资源占用不可控）。
# ----------------------------------------------------------------------
_DEFAULT_DEEP_SNIFF_HOSTS = (
    # 国内主流视频/短视频/直播/新闻视频站点
    "ixigua.com", "iqiyi.com", "v.qq.com", "youku.com", "mgtv.com", "yangshipin.cn",
    "bilibili.com", "b23.tv", "douyin.com", "kuaishou.com", "haokan.baidu.com",
    "sohu.com", "le.com", "pptv.com", "imgo.tv", "acfun.cn", "zhihu.com",
    "weibo.com", "xiaohongshu.com", "douyu.com", "huya.com", "163.com", "qq.com",
    "channels.weixin.qq.com", "mp.weixin.qq.com",
    "france24.com", "news.qq.com", "thepaper.cn", "people.com.cn", "cctv.com",
    # 海外主流视频/短视频/直播站点
    "youtube.com", "youtu.be", "twitch.tv", "vimeo.com", "dailymotion.com",
    "tiktok.com", "facebook.com", "instagram.com", "x.com", "twitter.com", "reddit.com",
)
DEEP_SNIFF_RULES_FILE = os.path.join(ROOT, "deep_sniff_hosts.txt")
_DEEP_SNIFF_CACHE = {"key": "init", "rules": None, "logged": {}, "diag": {}}
_DEEP_SNIFF_MAX_UPLOAD = 16 * 1024 * 1024          # 单个分片请求上限（JS 端按 8MB 切片）
_DEEP_SNIFF_MAX_TOTAL_UPLOAD = 2048 * 1024 * 1024    # 深度嗅探单文件上限（MediaRecorder/MSE 兜底，v5.1.0 提升至 2GB）
_DEEP_SNIFF_MAX_REPORT = 128 * 1024
_DEEP_UPLOAD_DIR = os.path.join(ROOT, "deep_uploads")


def _load_deep_sniff_rules():
    try:
        st = os.stat(DEEP_SNIFF_RULES_FILE) if os.path.isfile(DEEP_SNIFF_RULES_FILE) else None
        key = (st.st_mtime_ns, st.st_size) if st is not None else ("env", os.environ.get("DY_DEEP_SNIFF_HOSTS", ""))
    except Exception:
        st, key = None, ("env", "")
    if _DEEP_SNIFF_CACHE.get("key") == key:
        return _DEEP_SNIFF_CACHE.get("rules") or []
    if st is not None:
        try:
            with open(DEEP_SNIFF_RULES_FILE, "r", encoding="utf-8") as f:
                user_raw = f.read(20000)
        except Exception:
            user_raw = ""
    else:
        user_raw = os.environ.get("DY_DEEP_SNIFF_HOSTS", "")
    rules = [(False, p) for p in _DEFAULT_DEEP_SNIFF_HOSTS] + _parse_tls_rule_tokens(user_raw)
    _DEEP_SNIFF_CACHE["key"] = key
    _DEEP_SNIFF_CACHE["rules"] = rules
    return rules


def _deep_sniff_once_allowed(host):
    """v4.8.0：GUI 手动触发的一次性域名授权（CAPTURE_ROOT/deep_sniff_once.json，带过期时间）。"""
    h = str(host or "").strip().lower().rstrip(".")
    if not h:
        return False
    try:
        st = os.stat(DEEP_SNIFF_ONCE_FILE) if os.path.isfile(DEEP_SNIFF_ONCE_FILE) else None
        sig = (st.st_mtime_ns, st.st_size) if st is not None else None
    except Exception:
        st, sig = None, None
    if _DEEP_ONCE_CACHE.get("sig") != sig:
        mp = {}
        if st is not None:
            try:
                with open(DEEP_SNIFF_ONCE_FILE, "r", encoding="utf-8") as f:
                    j = json.load(f)
                now = time.time()
                if isinstance(j, dict):
                    for k, v in j.items():
                        try:
                            exp = float(v)
                        except Exception:
                            continue
                        if exp > now:
                            mp[str(k).strip().lower().rstrip(".")] = exp
            except Exception:
                mp = {}
        _DEEP_ONCE_CACHE["sig"] = sig
        _DEEP_ONCE_CACHE["map"] = mp
    mp = _DEEP_ONCE_CACHE.get("map") or {}
    now = time.time()
    for pat, exp in mp.items():
        if exp and exp <= now:
            continue
        if h == pat or h.endswith("." + pat):
            return True
    return False


def _deep_sniff_allowed(host):
    if not _flag("page_deep_sniff") or not _flag("advanced_features"):
        return False
    h = str(host or "").strip().lower().rstrip(".")
    if not h or h in ("localhost", "127.0.0.1", "::1") or re.fullmatch(r"[0-9.]+", h):
        return False
    decision = False
    for neg, pat in _load_deep_sniff_rules():
        if _tls_host_match(h, pat):
            decision = not neg
    if _flag("deep_sniff_cache"):
        try:
            if _deep_sniff_once_allowed(h):
                decision = True
        except Exception:
            pass
    return decision


def _deep_sniff_log_injected(host):
    try:
        now = time.time()
        with _LOCK:
            logged = _DEEP_SNIFF_CACHE.setdefault("logged", {})
            if now - float(logged.get(host) or 0) < 600.0:
                return
            logged[host] = now
            if len(logged) > 300:
                _DEEP_SNIFF_CACHE["logged"] = {k: v for k, v in logged.items() if now - float(v) < 600.0}
        _log({"t": time.strftime("%H:%M:%S"), "event": "deep-sniff-injected", "host": host})
    except Exception:
        pass


def _deep_sniff_extract_nonce(csp, body):
    nonce = ""
    for m in re.finditer(r"'nonce-([A-Za-z0-9+/=_-]{4,128})'", str(csp or ""), re.I):
        nonce = m.group(1)
        break
    if not nonce and body:
        m = re.search(rb"<script[^>]+nonce=[\"']([A-Za-z0-9+/=_-]{4,128})[\"']", body[:200000], re.I)
        if m:
            try:
                nonce = m.group(1).decode("ascii", "ignore")
            except Exception:
                nonce = ""
    return nonce


def _deep_sniff_body_has_video_hint(body):
    """判断未列入白名单的 HTML 页面是否明显包含视频线索（用于可选自动深度嗅探）。"""
    try:
        sample = bytes(body or b"")[:2 * 1024 * 1024].lower()
    except Exception:
        return False
    return any(tok in sample for tok in (
        b"<video", b"<source", b"mpegurl", b".m3u8", b".mpd", b"video/mp4", b"video/webm",
        b"blob:", b"mediasource", b"mediaRecorder".lower(),
    ))


def _deep_sniff_inject(flow, url):
    """向命中白名单（或带视频线索且启用了 auto 模式）的 HTML 页面注入同源只读深度嗅探脚本。"""
    try:
        if flow.metadata.get("dy_synth"):
            return False
        host = flow.request.host
        allowed = _deep_sniff_allowed(host)
        auto_ok = (not allowed) and _flag("deep_sniff_auto") and _flag("page_deep_sniff") and _flag("advanced_features")
        if not allowed and not auto_ok:
            return False
        resp = flow.response
        if resp is None or resp.status_code not in (200, 206) or getattr(resp, "stream", False):
            return False
        try:
            dest = (flow.request.headers.get("sec-fetch-dest") or "").lower()
            if dest and dest not in ("document", "iframe", "frame"):
                return False
        except Exception:
            pass
        ce = (resp.headers.get("content-encoding") or "").strip().lower()
        if ce and ce != "identity":
            return False
        body = resp.content or b""
        if not body or len(body) > 12 * 1024 * 1024 or b"__dy_deep_sniff.js" in body:
            return False
        if not allowed:
            if not _deep_sniff_body_has_video_hint(body):
                return False
            host = host or ""
        csp = resp.headers.get("content-security-policy") or ""
        nonce = _deep_sniff_extract_nonce(csp, body)
        if csp and not nonce:
            cl = csp.lower()
            if re.search(r"(?:script-src|script-src-elem|default-src)[^;]*'strict-dynamic'", cl) \
                    or re.search(r"(?:script-src|script-src-elem|default-src)\s+'none'", cl):
                return False
        tag = '<script src="/__dy_deep_sniff.js?v=1" data-dy-deep-sniff="1"'
        if nonce:
            tag += ' nonce="%s"' % nonce.replace('"', "")
        tag += "></script>"
        tag_b = tag.encode("utf-8")
        low = body.lower()
        pos = low.rfind(b"</body>")
        if pos < 0:
            pos = low.rfind(b"</html>")
        if pos >= 0:
            new_body = body[:pos] + tag_b + body[pos:]
        else:
            new_body = body + tag_b
        if len(new_body) > 14 * 1024 * 1024:
            return False
        try:
            resp.headers.pop("content-encoding", None)
        except Exception:
            pass
        resp.content = new_body
        try:
            resp.headers["content-length"] = str(len(new_body))
        except Exception:
            pass
        try:
            flow.metadata["dy_deep_sniff_injected"] = True
        except Exception:
            pass
        _deep_sniff_log_injected((flow.request.host or "").lower())
        return True
    except Exception as e:
        _log({"t": time.strftime("%H:%M:%S"), "event": "addon-error", "err": "deep-inject:" + repr(e)[:180]})
        return False


_DEEP_SNIFF_JS = r"""(function () {
  if (window.__dyDeepSniffLoaded) return;
  window.__dyDeepSniffLoaded = true;
  var REPORT = "/__dy_deep_report";
  var UPLOAD = "/__dy_deep_upload";
  var MAX_UPLOAD = 1024 * 1024 * 1024;
  var UPLOAD_CHUNK = 8 * 1024 * 1024;
  var nativeFetch = (typeof window.fetch === "function") ? window.fetch.bind(window) : null;
  var mseRecorders = [];
  var seen = {};
  var pending = [];
  var allFound = {};
  var dirty = false;
  var lastSig = "";
  var signals = { mse: false, mseMime: "", mseBuffers: 0, mseBytes: 0, mediaRecorder: false, rtc: false, rtcInfo: "" };

  function looks(u) {
    if (!u || typeof u !== "string") return false;
    if (u.indexOf("blob:") === 0 || u.indexOf("data:") === 0) return false;
    return /\.(m3u8|mpd|mp4|m4v|webm|flv|mov|mkv)([?#]|$)/i.test(u);
  }
  function abs(u) {
    try { return new URL(u, location.href).href; } catch (e) { return ""; }
  }
  function markDirty() { dirty = true; }
  function markRtc(detail) {
    if (!signals.rtc) signals.rtc = true;
    if (!signals.rtcInfo) signals.rtcInfo = String(detail || "");
    markDirty();
  }
  function add(u, via) {
    var s = String(u || "").trim();
    if (!s) return;
    if (s.indexOf("//") === 0) s = location.protocol + s;
    s = abs(s);
    if (!looks(s) || s.length > 4000) return;
    if (!allFound[s]) allFound[s] = via || "";
    if (seen[s]) return;
    seen[s] = 1;
    if (pending.length < 30) pending.push({ url: s, via: via || "", mime: "" });
    markDirty();
  }
  function postJson(obj) {
    if (!nativeFetch) return;
    try {
      nativeFetch(REPORT, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(obj),
        credentials: "same-origin",
        keepalive: true
      }).catch(function () {});
    } catch (e) {}
  }
  function flush(force) {
    var sig = JSON.stringify(signals);
    var urls = pending.slice(0, 30);
    pending = [];
    if (!urls.length && sig === lastSig && !force) { dirty = false; return; }
    lastSig = sig;
    dirty = false;
    postJson({ page: location.href, title: document.title || "", urls: urls, signals: signals });
  }
  function makeUploadId() {
    try {
      var a = new Uint8Array(16);
      if (window.crypto && window.crypto.getRandomValues) window.crypto.getRandomValues(a);
      else for (var i = 0; i < 16; i++) a[i] = Math.floor(Math.random() * 256);
      var s = "";
      for (var j = 0; j < 16; j++) s += ("0" + a[j].toString(16)).slice(-2);
      return s;
    } catch (e) { return String(Date.now()) + Math.floor(Math.random() * 1e9); }
  }
  function scanText(t, via) {
    if (!t || typeof t !== "string" || t.length > 600000) return;
    var found = 0;
    try {
      var m;
      var re = /(?:https?:)?\/\/[^\s"'<>\\]+?\.(?:m3u8|mpd|mp4|m4v|webm|flv|mov|mkv)(?:\?[^\s"'<>\\]*)?/gi;
      while ((m = re.exec(t)) && found < 30) { add(m[0], via); found++; }
      if (t.indexOf("\\/") >= 0) {
        var t2 = t.replace(/\\\//g, "/");
        var re2 = /https?:\/\/[^\s"'<>\\]+?\.(?:m3u8|mpd|mp4|m4v|webm|flv|mov|mkv)(?:\?[^\s"'<>\\]*)?/gi;
        while ((m = re2.exec(t2)) && found < 60) { add(m[0], via); found++; }
      }
    } catch (e) {}
  }
  function baseUploadQs(ext) {
    return "ext=" + encodeURIComponent(ext || "webm") +
      "&page=" + encodeURIComponent(location.href) +
      "&title=" + encodeURIComponent(String(document.title || "").slice(0, 120));
  }
  function mseMimeInfo(mime) {
    var t = String(mime || "").toLowerCase();
    var ext = t.indexOf("webm") >= 0 ? "webm" : ((t.indexOf("mp4") >= 0 || t.indexOf("m4s") >= 0) ? "mp4" : "ts");
    var ctype = /^(video|audio)\//.test(t) ? String(mime || "").split(";")[0] : "video/mp4";
    return { ext: ext, ctype: ctype };
  }
  function makeMseUploader(mime) {
    var info = mseMimeInfo(mime);
    var uid = makeUploadId();
    var idx = 0;
    var stopped = false;
    var bytes = 0;
    var chain = Promise.resolve();
    var api = {
      send: function (buf) {
        if (stopped || !buf || idx > 20000) return;
        var n = 0;
        try { n = (buf.byteLength || buf.length || (buf.size || 0)); } catch (e) {}
        if (n <= 0 || bytes + n > MAX_UPLOAD) return;
        var myIdx = idx++;
        bytes += n;
        try {
          var body = (typeof Blob !== "undefined" && buf instanceof Blob) ? buf : new Blob([buf], { type: info.ctype });
          var u = UPLOAD + "?" + baseUploadQs(info.ext) + "&upload_id=" + uid + "&stream=1&chunk_index=" + myIdx;
          chain = chain.then(function () {
            return nativeFetch(u, { method: "POST", headers: { "Content-Type": info.ctype }, body: body, credentials: "same-origin" });
          }).catch(function () {});
        } catch (e) {}
      },
      finish: function (useBeacon) {
        if (stopped) return;
        stopped = true;
        if (idx <= 0) return;
        var fqi = idx;
        function doFinish() {
          try {
            var u = UPLOAD + "?" + baseUploadQs(info.ext) + "&upload_id=" + uid + "&stream=1&chunk_index=" + fqi + "&finish=1";
            if (useBeacon && navigator.sendBeacon) {
              navigator.sendBeacon(u, new Blob([], { type: info.ctype }));
              return;
            }
            if (nativeFetch) nativeFetch(u, { method: "POST", headers: { "Content-Type": info.ctype }, body: new Blob([], { type: info.ctype }), credentials: "same-origin", keepalive: true }).catch(function () {});
          } catch (e) {}
        }
        if (useBeacon) doFinish();
        else { try { chain = chain.then(doFinish).catch(function () {}); } catch (e) { doFinish(); } }
      }
    };
    mseRecorders.push(api);
    if (mseRecorders.length > 12) mseRecorders.shift();
    return api;
  }
  function uploadBlob(blob, ext) {
    if (!nativeFetch || !blob || blob.size < 1024 || blob.size > MAX_UPLOAD) return;
    try {
      var qs = baseUploadQs(ext);
      var mime = blob.type || "video/webm";
      if (blob.size <= UPLOAD_CHUNK) {
        nativeFetch(UPLOAD + "?" + qs, {
          method: "POST",
          headers: { "Content-Type": mime },
          body: blob,
          credentials: "same-origin"
        }).catch(function () {});
        return;
      }
      var uid = makeUploadId();
      var totalChunks = Math.ceil(blob.size / UPLOAD_CHUNK);
      (function sendNext(idx) {
        if (idx >= totalChunks) return;
        var boundary = Math.min(blob.size, (idx + 1) * UPLOAD_CHUNK);
        var part = blob.slice(idx * UPLOAD_CHUNK, boundary, mime);
        var url = UPLOAD + "?" + qs + "&upload_id=" + uid + "&chunk_index=" + idx +
          "&chunks=" + totalChunks + "&final=" + (idx === totalChunks - 1 ? "1" : "0");
        nativeFetch(url, {
          method: "POST",
          headers: { "Content-Type": mime },
          body: part,
          credentials: "same-origin"
        }).then(function (r) {
          if (!r || !r.ok) return;
          sendNext(idx + 1);
        }).catch(function () {});
      })(0);
    } catch (e) {}
  }
  function scanDom() {
    try {
      var els = document.querySelectorAll("video, audio, source");
      for (var i = 0; i < els.length && i < 60; i++) {
        var el = els[i];
        var u = el.currentSrc || el.src || el.getAttribute("src") || "";
        if (u) add(u, el.tagName.toLowerCase());
        if (el.srcObject) markRtc("srcObject");
        if (el.tagName && el.tagName.toLowerCase() !== "source" && el.querySelectorAll) {
          var ss = el.querySelectorAll("source");
          for (var j = 0; j < ss.length && j < 10; j++) {
            var su = ss[j].src || ss[j].getAttribute("src") || "";
            if (su) add(su, "source");
          }
        }
      }
      if (window.performance && performance.getEntriesByType) {
        var ents = performance.getEntriesByType("resource") || [];
        for (var k = 0; k < ents.length && k < 500; k++) {
          var e = ents[k];
          var n = String(e.name || "");
          if (e.initiatorType === "video" || e.initiatorType === "audio" || looks(n)) {
            add(n, "res:" + (e.initiatorType || ""));
          }
        }
      }
    } catch (e) {}
  }

  try {
    var origFetch = window.fetch;
    if (typeof origFetch === "function") {
      window.fetch = function (input, init) {
        try {
          var fu = (typeof input === "string") ? input : ((input && input.url) || "");
          if (fu && fu.indexOf(REPORT) < 0 && fu.indexOf(UPLOAD) < 0) add(fu, "fetch");
        } catch (e) {}
        var ret = origFetch.apply(this, arguments);
        try {
          if (ret && typeof ret.then === "function") {
            ret.then(function (resp) {
              try {
                if (!resp || !resp.clone || !resp.headers) return;
                var ct = String(resp.headers.get("content-type") || "").toLowerCase();
                var cl = parseInt(resp.headers.get("content-length") || "0", 10) || 0;
                if (cl > 600000) return;
                if (!(ct.indexOf("json") >= 0 || ct.indexOf("text") >= 0 || ct.indexOf("javascript") >= 0 || ct.indexOf("xml") >= 0)) return;
                resp.clone().text().then(function (t) { scanText(t, "fetch-body"); }).catch(function () {});
              } catch (e) {}
            }).catch(function () {});
          }
        } catch (e) {}
        return ret;
      };
    }
  } catch (e) {}
  try {
    if (window.XMLHttpRequest && XMLHttpRequest.prototype && XMLHttpRequest.prototype.open) {
      var origOpen = XMLHttpRequest.prototype.open;
      XMLHttpRequest.prototype.open = function (method, url) {
        try { if (url) add(url, "xhr"); } catch (e) {}
        return origOpen.apply(this, arguments);
      };
      var origXSend = XMLHttpRequest.prototype.send;
      if (typeof origXSend === "function" && !origXSend.__dyDeepWrapped) {
        var dyXSend = function () {
          try {
            var xhr = this;
            xhr.addEventListener("load", function () {
              try {
                var rt = xhr.responseType;
                if (rt && rt !== "text" && rt !== "json") return;
                var ct = "";
                try { ct = String(xhr.getResponseHeader("content-type") || "").toLowerCase(); } catch (e1) {}
                if (ct && !(ct.indexOf("json") >= 0 || ct.indexOf("text") >= 0 || ct.indexOf("javascript") >= 0 || ct.indexOf("xml") >= 0)) return;
                var t = (rt === "json") ? JSON.stringify(xhr.response || {}) : String(xhr.responseText || "");
                if (t) scanText(t, "xhr-body");
              } catch (e2) {}
            });
          } catch (e) {}
          return origXSend.apply(this, arguments);
        };
        dyXSend.__dyDeepWrapped = true;
        XMLHttpRequest.prototype.send = dyXSend;
      }
    }
  } catch (e) {}
  try {
    var MS = window.MediaSource;
    if (MS && MS.prototype && MS.prototype.addSourceBuffer) {
      var origAddSB = MS.prototype.addSourceBuffer;
      MS.prototype.addSourceBuffer = function (mime) {
        try {
          signals.mse = true;
          signals.mseBuffers = (signals.mseBuffers || 0) + 1;
          if (!signals.mseMime) signals.mseMime = String(mime || "");
          markDirty();
        } catch (e) {}
        var sb = origAddSB.apply(this, arguments);
        try {
          if (sb && typeof sb.appendBuffer === "function" && !sb.__dyAppendWrapped) {
            try { sb.__dyRec = makeMseUploader(mime); } catch (e0) {}
            var origAppend = sb.appendBuffer.bind(sb);
            sb.appendBuffer = function (buf) {
              try {
                var n = (buf && (buf.byteLength || buf.length)) || 0;
                if (n > 0) {
                  signals.mseBytes = (signals.mseBytes || 0) + n;
                  if (sb.__dyRec) sb.__dyRec.send(buf);
                  if ((signals.mseBuffers + (signals.mseBytes % 4 === 0 ? 1 : 0)) && !sb.__dyTick) {
                    sb.__dyTick = Date.now();
                    markDirty();
                  }
                }
              } catch (e) {}
              return origAppend.apply(sb, arguments);
            };
            sb.__dyAppendWrapped = true;
          }
        } catch (e) {}
        return sb;
      };
      if (MS.prototype.endOfStream && !MS.prototype.endOfStream.__dyDeepWrapped) {
        var origEOS = MS.prototype.endOfStream;
        var dyEOS = function () {
          try {
            for (var mi = 0; mi < mseRecorders.length; mi++) { try { mseRecorders[mi].finish(false); } catch (e3) {} }
            mseRecorders = [];
          } catch (e) {}
          return origEOS.apply(this, arguments);
        };
        dyEOS.__dyDeepWrapped = true;
        MS.prototype.endOfStream = dyEOS;
      }
    }
  } catch (e) {}
  try {
    window.addEventListener("pagehide", function () {
      try {
        for (var mi = 0; mi < mseRecorders.length; mi++) { try { mseRecorders[mi].finish(true); } catch (e4) {} }
      } catch (e) {}
    });
  } catch (e) {}
  try {
    var OrigMR = window.MediaRecorder;
    if (OrigMR && typeof OrigMR === "function" && !OrigMR.__dyDeepWrapped) {
      var DyMR = function (stream, opts) {
        signals.mediaRecorder = true;
        markDirty();
        var rec = opts ? new OrigMR(stream, opts) : new OrigMR(stream);
        try {
          var chunks = [];
          var total = 0;
          var uploaded = false;
          rec.addEventListener("dataavailable", function (ev) {
            try {
              var b = ev && ev.data;
              if (b && b.size) {
                if (total + b.size <= MAX_UPLOAD) { chunks.push(b); total += b.size; }
              }
            } catch (e) {}
          });
          rec.addEventListener("stop", function () {
            try {
              if (uploaded || !chunks.length) return;
              uploaded = true;
              var type = (chunks[0] && chunks[0].type) || "video/webm";
              if (!/^(video|audio)\//i.test(type)) type = "video/webm";
              var ext = type.indexOf("mp4") >= 0 ? "mp4" : (type.indexOf("webm") >= 0 ? "webm" : "webm");
              var blob = new Blob(chunks, { type: type });
              chunks = [];
              if (blob.size >= 1024 && blob.size <= MAX_UPLOAD) uploadBlob(blob, ext);
            } catch (e) {}
          });
        } catch (e) {}
        return rec;
      };
      DyMR.prototype = OrigMR.prototype;
      try { DyMR.isTypeSupported = OrigMR.isTypeSupported ? OrigMR.isTypeSupported.bind(OrigMR) : function () { return false; }; } catch (e) {}
      try { DyMR.__dyDeepWrapped = true; window.MediaRecorder = DyMR; } catch (e) {}
    }
  } catch (e) {}
  try {
    var RTC = window.RTCPeerConnection;
    if (RTC && RTC.prototype) {
      var names = ["createOffer", "createAnswer", "setRemoteDescription"];
      for (var ri = 0; ri < names.length; ri++) {
        (function (fn) {
          var orig = RTC.prototype[fn];
          if (typeof orig !== "function" || orig.__dyDeepWrapped) return;
          var wrapped = function () { markRtc(fn); return orig.apply(this, arguments); };
          wrapped.__dyDeepWrapped = true;
          RTC.prototype[fn] = wrapped;
        })(names[ri]);
      }
    }
  } catch (e) {}
  try {
    if (navigator.mediaDevices && typeof navigator.mediaDevices.getUserMedia === "function") {
      var origGUM = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
      navigator.mediaDevices.getUserMedia = function (c) { markRtc("getUserMedia"); return origGUM(c); };
    }
  } catch (e) {}
  try {
    var mo = new MutationObserver(function (muts) {
      for (var i = 0; i < muts.length && i < 40; i++) {
        var m = muts[i];
        if (m.type === "attributes" && m.target && (m.target.tagName === "VIDEO" || m.target.tagName === "AUDIO" || m.target.tagName === "SOURCE")) {
          markDirty(); break;
        }
        if (m.addedNodes && m.addedNodes.length) { markDirty(); break; }
      }
    });
    if (document.documentElement) mo.observe(document.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ["src"] });
  } catch (e) {}

  setTimeout(scanDom, 500);
  setTimeout(scanDom, 2200);
  setInterval(function () { scanDom(); if (dirty) flush(false); }, 2500);
  setTimeout(function () {
    scanDom();
    var extra = [];
    for (var u in allFound) {
      if (extra.length >= 30) break;
      extra.push({ url: u, via: allFound[u] || "deep" });
    }
    if (extra.length) postJson({ page: location.href, title: document.title || "", urls: extra, signals: signals, resend: true });
  }, 12000);
})();"""


def _deep_synth_response(flow, status, body, content_type, extra_headers=None):
    try:
        hdrs = {
            "Content-Type": content_type,
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
        if extra_headers:
            hdrs.update(extra_headers)
        flow.response = http.Response.make(status, body, hdrs)
        try:
            flow.metadata["dy_synth"] = True
        except Exception:
            pass
    except Exception as e:
        _log({"t": time.strftime("%H:%M:%S"), "event": "addon-error", "err": "deep-synth:" + repr(e)[:180]})


def _deep_sniff_host_for_request(flow):
    h = (flow.request.host or "").strip().lower().rstrip(".")
    if not h:
        try:
            h = (urllib.parse.urlparse(flow.request.pretty_url).hostname or "").lower()
        except Exception:
            h = ""
    return h


def _deep_sniff_handle_js(flow):
    try:
        hdrs = {"Content-Type": "application/javascript; charset=utf-8", "Cache-Control": "public, max-age=300"}
        flow.response = http.Response.make(200, _DEEP_SNIFF_JS.encode("utf-8"), hdrs)
        try:
            flow.metadata["dy_synth"] = True
        except Exception:
            pass
    except Exception as e:
        _log({"t": time.strftime("%H:%M:%S"), "event": "addon-error", "err": "deep-js:" + repr(e)[:180]})


def _deep_sniff_enqueue_url(flow, page_url, title, host, item):
    try:
        if not isinstance(item, dict):
            item = {"url": str(item or "")}
        cand = str(item.get("url") or "").strip()
        if not (8 <= len(cand) <= 4096):
            return False
        if cand.startswith("//"):
            cand = "https:" + cand
        if not re.match(r"^https?://", cand, re.I):
            return False
        if not _looks_like_media_url(cand):
            return False
        low = cand.lower()
        if any(x in low for x in ("/ad/", "/ads/", "doubleclick", "googleads", "pagead", "tracking", "beacon")):
            return False
        info = _media_url_kind(cand)
        if not info:
            return False
        kind, ext = info
        try:
            if _page_job_handles(page_url):
                return False
        except Exception:
            pass
        u = urllib.parse.urlparse(cand)
        key_src = "deep|" + (u.hostname or "").lower() + (u.path or "")
        qpairs = urllib.parse.parse_qs(u.query, keep_blank_values=True)
        qbits = []
        for k in _QUALITY_QUERY_KEYS:
            for v in qpairs.get(k, [])[:2]:
                qbits.append((k, v))
        if kind == "hls" or kind == "dash":
            if qbits:
                key_src += "|q=" + "&".join("%s=%s" % (k, v) for k, v in sorted(qbits))
        key_src += "|ext=" + ext
        key = "deep:" + hashlib.sha1(key_src.encode("utf-8", "replace")).hexdigest()[:16]
        hdr = {
            "referer": page_url or ("https://" + host + "/"),
            "origin": (urllib.parse.urlparse(page_url).scheme or "https") + "://" + host if host else "",
            "cookie": flow.request.headers.get("cookie") or "",
            "user_agent": flow.request.headers.get("user-agent") or "",
        }
        site_label = _site_label(host)
        page_key = hashlib.sha1(_norm_page_url(page_url or host).encode("utf-8", "replace")).hexdigest()[:16]
        mime = str(item.get("mime") or "")
        ct = ("application/vnd.apple.mpegurl" if kind == "hls" else
              "application/dash+xml" if kind == "dash" else "video/mp4")
        _extra = {"ext": ext, "content_type": mime or ct, "referer_url": page_url,
                  "group": "deep:" + page_key, "page_url": page_url,
                  "media_type": kind, "live_hint": False, "via": "deep-sniff"}
        if kind == "hls":
            _cm = _m3u8_cache_lookup(cand)
            if _cm:
                _extra["cached_m3u8"] = str(_cm.get("file") or "")
                _extra["key_clues"] = list(_cm.get("keys") or [])
        ok = _enqueue_job(key, "direct", cand, site_label, title or _get_title_for(page_url, cand),
                          headers=hdr, extra=_extra)
        if ok:
            _log({"t": time.strftime("%H:%M:%S"), "event": "deep-sniff-hit", "host": host,
                  "site": site_label, "kind": kind, "title": title or cand[:80],
                  "url": cand[:200], "via": str(item.get("via") or "")})
        return bool(ok)
    except Exception:
        return False


def _deep_sniff_page_host_ok(page_url, host):
    """校验 page 字段归属：必须是当前请求域名本身或父子域，防止第三方页面伪造记录。"""
    try:
        ph = (urllib.parse.urlparse(str(page_url or "")).hostname or "").lower()
    except Exception:
        ph = ""
    if not ph or not host:
        return False
    return ph == host or ph.endswith("." + host) or host.endswith("." + ph)


def _deep_sniff_handle_report(flow):
    host = _deep_sniff_host_for_request(flow)
    try:
        raw = flow.request.content or b""
        if len(raw) > _DEEP_SNIFF_MAX_REPORT:
            _deep_synth_response(flow, 413, b'{"ok":false,"error":"too_large"}', "application/json; charset=utf-8")
            return
        data = json.loads(raw.decode("utf-8", "replace") or "{}")
        if not isinstance(data, dict):
            data = {}
        page_url = str(data.get("page") or "").strip()[:2000]
        if page_url and not re.match(r"^https?://", page_url, re.I):
            page_url = ""
        title = _clean_title(data.get("title") or "")
        # 校验页面归属：page 字段必须是当前请求域名或其子域（防止脚本被第三方页面滥用）
        if page_url and not _deep_sniff_page_host_ok(page_url, host):
            page_url = ""
        if not page_url:
            page_url = "https://" + host + "/"
        sig = data.get("signals") if isinstance(data.get("signals"), dict) else {}
        urls = data.get("urls") if isinstance(data.get("urls"), list) else []
        accepted = 0
        seen = set()
        for item in urls[:40]:
            if isinstance(item, dict):
                u = str(item.get("url") or "")
            else:
                u = str(item or "")
            if not u or u in seen:
                continue
            seen.add(u)
            if _deep_sniff_enqueue_url(flow, page_url, title, host, item):
                accepted += 1
        # 诊断日志：同一页面 20 秒内只记一次，避免脚本定时上报刷屏
        try:
            now = time.time()
            dkey = (host, _norm_page_url(page_url))
            with _LOCK:
                diag = _DEEP_SNIFF_CACHE.setdefault("diag", {})
                last = float(diag.get(dkey) or 0)
                if now - last >= 20.0:
                    diag[dkey] = now
                    if len(diag) > 400:
                        _DEEP_SNIFF_CACHE["diag"] = {k: v for k, v in diag.items() if now - float(v) < 120.0}
                    should_log = True
                else:
                    should_log = False
            if should_log and (sig or urls or data.get("resend")):
                _log({"t": time.strftime("%H:%M:%S"), "event": "deep-sniff-diag",
                      "host": host, "site": _site_label(host), "title": title or "",
                      "mse": bool(sig.get("mse")), "mse_mime": str(sig.get("mseMime") or "")[:80],
                      "mse_bytes": int(sig.get("mseBytes") or 0),
                      "recorder": bool(sig.get("mediaRecorder")),
                      "rtc": bool(sig.get("rtc")), "rtc_info": str(sig.get("rtcInfo") or "")[:80],
                      "urls": len(urls), "resend": bool(data.get("resend"))})
        except Exception:
            pass
        body = json.dumps({"ok": True, "accepted": accepted}, ensure_ascii=False).encode("utf-8")
        _deep_synth_response(flow, 200, body, "application/json; charset=utf-8")
    except Exception as e:
        _log({"t": time.strftime("%H:%M:%S"), "event": "addon-error", "err": "deep-report:" + repr(e)[:180]})
        try:
            _deep_synth_response(flow, 400, b'{"ok":false}', "application/json; charset=utf-8")
        except Exception:
            pass


def _deep_sniff_append_history(rec):
    try:
        if not _flag("capture_history"):
            return
        path = os.path.join(ROOT, "download_history.jsonl")
        line = json.dumps(rec, ensure_ascii=False) + "\n"
        with _LOCK:
            need_nl = False
            try:
                if os.path.isfile(path) and os.path.getsize(path) > 0:
                    with open(path, "rb") as rf:
                        rf.seek(-1, os.SEEK_END)
                        need_nl = rf.read(1) != b"\n"
            except Exception:
                need_nl = False
            with open(path, "a", encoding="utf-8") as f:
                if need_nl:
                    f.write("\n")
                f.write(line)
    except Exception:
        pass


def _deep_sniff_cleanup_uploads(max_age=86400):
    try:
        if not os.path.isdir(_DEEP_UPLOAD_DIR):
            return
        now = time.time()
        for n in os.listdir(_DEEP_UPLOAD_DIR):
            fp = os.path.join(_DEEP_UPLOAD_DIR, n)
            try:
                if os.path.isfile(fp) and now - os.path.getmtime(fp) > max_age:
                    os.remove(fp)
            except Exception:
                pass
    except Exception:
        pass


def _deep_sniff_handle_upload(flow):
    host = _deep_sniff_host_for_request(flow)
    tmp = ""
    try:
        try:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(flow.request.pretty_url).query)
        except Exception:
            q = {}
        def q1(k, default=""):
            vals = q.get(k) or []
            return str(vals[0] if vals else default)

        raw = flow.request.content or b""
        size = len(raw)
        is_stream = q1("stream", "0") == "1"
        is_finish = q1("finish", "0") == "1"
        if size > _DEEP_SNIFF_MAX_UPLOAD or (size <= 0 and not (is_stream and is_finish)):
            _deep_synth_response(flow, 413 if size > _DEEP_SNIFF_MAX_UPLOAD else 400,
                                 b'{"ok":false,"error":"too_large_or_empty"}', "application/json; charset=utf-8")
            return
        ct = (flow.request.headers.get("content-type") or "").split(";")[0].strip().lower()
        if not ct.startswith(("video/", "audio/")):
            _deep_synth_response(flow, 415, b'{"ok":false,"error":"bad_type"}', "application/json; charset=utf-8")
            return
        ext = re.sub(r"[^a-z0-9]", "", q1("ext", "webm").lower())
        if ext not in ("webm", "mp4", "mkv", "mov", "flv", "ts", "m4a", "mp3", "ogg", "wav"):
            ext = "webm"
        page_url = q1("page", "")
        if page_url and not re.match(r"^https?://", page_url, re.I):
            page_url = ""
        if page_url and not _deep_sniff_page_host_ok(page_url, host):
            page_url = ""
        title = _clean_title(q1("title", "")) or (time.strftime("%Y%m%d_%H%M%S") + "_" + ("录屏" if get_language_zh() else "recording"))
        site_label = _site_label(host)

        upload_id = q1("upload_id", "").strip().lower()
        if upload_id:
            # v5.0.0 分片上传：MediaRecorder 长录制按 8MB 逐片上传，避免单请求过大拖垮 mitmproxy/内存
            if not re.match(r"^[a-f0-9]{8,40}$", upload_id):
                _deep_synth_response(flow, 400, b'{"ok":false,"error":"bad_upload_id"}', "application/json; charset=utf-8")
                return
            try:
                chunk_index = int(q1("chunk_index", "-1"))
                chunks = int(q1("chunks", "0"))
            except Exception:
                chunk_index, chunks = -1, 0
            if is_stream:
                # v5.1.0：MSE appendBuffer 连续流式上传——总分片数未知，按到达顺序追加，finish=1 收尾
                if chunk_index < 0 or chunk_index > 200000:
                    _deep_synth_response(flow, 400, b'{"ok":false,"error":"bad_chunk"}', "application/json; charset=utf-8")
                    return
                chunks = 0
            elif chunks < 1 or chunks > 512 or chunk_index < 0 or chunk_index >= chunks:
                _deep_synth_response(flow, 400, b'{"ok":false,"error":"bad_chunk"}', "application/json; charset=utf-8")
                return
            is_final = (q1("final", "0") == "1") or is_finish
            os.makedirs(_DEEP_UPLOAD_DIR, exist_ok=True)
            _deep_sniff_cleanup_uploads()
            part = os.path.join(_DEEP_UPLOAD_DIR, upload_id + ".part")
            meta_p = os.path.join(_DEEP_UPLOAD_DIR, upload_id + ".json")
            total = size
            err_status, err_body = 0, b""
            with _LOCK:
                if chunk_index == 0 and size > 0:
                    if os.path.exists(part):
                        try:
                            os.remove(part)
                        except Exception:
                            pass
                    with open(part, "wb") as wf:
                        wf.write(raw)
                    with open(meta_p, "w", encoding="utf-8") as mf:
                        json.dump({"ext": ext, "page_url": page_url, "title": title,
                                   "site_label": site_label, "chunks": chunks, "total": size,
                                   "stream": bool(is_stream)}, mf, ensure_ascii=False)
                else:
                    if not os.path.isfile(part) or not os.path.isfile(meta_p):
                        err_status, err_body = 409, b'{"ok":false,"error":"upload_not_found"}'
                    else:
                        try:
                            with open(meta_p, "r", encoding="utf-8") as mf:
                                meta = json.load(mf)
                        except Exception:
                            meta = {}
                        prev = os.path.getsize(part)
                        total = prev + size
                        if total > _DEEP_SNIFF_MAX_TOTAL_UPLOAD:
                            err_status, err_body = 413, b'{"ok":false,"error":"too_large"}'
                        elif size > 0:
                            with open(part, "ab") as wf:
                                wf.write(raw)
                        if size > 0:
                            try:
                                meta["total"] = total
                                with open(meta_p, "w", encoding="utf-8") as mf:
                                    json.dump(meta, mf, ensure_ascii=False)
                            except Exception:
                                pass
            if err_status:
                _deep_synth_response(flow, err_status, err_body, "application/json; charset=utf-8")
                return
            if not is_final:
                body = json.dumps({"ok": True, "received": chunk_index + 1, "total": total}).encode("utf-8")
                _deep_synth_response(flow, 200, body, "application/json; charset=utf-8")
                return
            # 最后一片：校验大小并移动到最终输出目录
            if not is_stream and chunk_index != chunks - 1:
                _deep_synth_response(flow, 400, b'{"ok":false,"error":"final_before_last"}', "application/json; charset=utf-8")
                return
            if total < 1024:
                try:
                    os.remove(part)
                    os.remove(meta_p)
                except Exception:
                    pass
                _deep_synth_response(flow, 400, b'{"ok":false,"error":"empty"}', "application/json; charset=utf-8")
                return
            if total > _DEEP_SNIFF_MAX_TOTAL_UPLOAD:
                try:
                    os.remove(part)
                    os.remove(meta_p)
                except Exception:
                    pass
                _deep_synth_response(flow, 413, b'{"ok":false,"error":"too_large"}', "application/json; charset=utf-8")
                return
            try:
                os.makedirs(OUT, exist_ok=True)
                stamp = time.strftime("%Y%m%d_%H%M%S")
                safe_site = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]", "_", site_label or "web")[:20]
                fname = "deep_%s_%s_%s.%s" % (
                    safe_site, stamp,
                    hashlib.sha1((page_url + upload_id).encode("utf-8", "replace")).hexdigest()[:6], ext)
                fp = os.path.join(OUT, fname)
                os.replace(part, fp)
                try:
                    os.remove(meta_p)
                except Exception:
                    pass
            except Exception as e:
                _log({"t": time.strftime("%H:%M:%S"), "event": "deep-sniff-failed", "host": host,
                      "title": title, "err": "保存失败：" + repr(e)[:160]})
                _deep_synth_response(flow, 500, b'{"ok":false,"error":"write_failed"}', "application/json; charset=utf-8")
                return
            rec = {"ts": time.time(), "title": title, "file": fp, "bytes": total, "site": site_label,
                   "kind": "web", "url": page_url, "status": "saved", "via": "deep-sniff-recorder"}
            _deep_sniff_append_history(rec)
            _log({"t": time.strftime("%H:%M:%S"), "event": "deep-sniff-saved", "host": host,
                  "site": site_label, "title": title, "file": fp, "bytes": total})
            _deep_synth_response(flow, 200, b'{"ok":true}', "application/json; charset=utf-8")
            return

        if size < 1024:
            _deep_synth_response(flow, 400, b'{"ok":false,"error":"empty"}', "application/json; charset=utf-8")
            return
        try:
            os.makedirs(OUT, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            safe_site = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]", "_", site_label or "web")[:20]
            fname = "deep_%s_%s_%s.%s" % (safe_site, stamp, hashlib.sha1((page_url + str(time.time())).encode("utf-8", "replace")).hexdigest()[:6], ext)
            fp = os.path.join(OUT, fname)
            tmp = fp + ".part"
            with open(tmp, "wb") as wf:
                wf.write(raw)
            os.replace(tmp, fp)
            tmp = ""
        except Exception as e:
            _log({"t": time.strftime("%H:%M:%S"), "event": "deep-sniff-failed", "host": host,
                  "title": title, "err": "保存失败：" + repr(e)[:160]})
            _deep_synth_response(flow, 500, b'{"ok":false,"error":"write_failed"}', "application/json; charset=utf-8")
            return
        rec = {"ts": time.time(), "title": title, "file": fp, "bytes": size, "site": site_label,
               "kind": "web", "url": page_url, "status": "saved", "via": "deep-sniff-recorder"}
        _deep_sniff_append_history(rec)
        _log({"t": time.strftime("%H:%M:%S"), "event": "deep-sniff-saved", "host": host,
              "site": site_label, "title": title, "file": fp, "bytes": size})
        _deep_synth_response(flow, 200, b'{"ok":true}', "application/json; charset=utf-8")
    except Exception as e:
        try:
            if tmp and os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        _log({"t": time.strftime("%H:%M:%S"), "event": "addon-error", "err": "deep-upload:" + repr(e)[:180]})
        try:
            _deep_synth_response(flow, 500, b'{"ok":false}', "application/json; charset=utf-8")
        except Exception:
            pass


def get_language_zh():
    """深度嗅探上传默认文件名用：跟随界面语言配置（默认中文）。"""
    try:
        cfgp = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                            "DouyinVideoHelper", "config.json")
        with open(cfgp, "r", encoding="utf-8") as f:
            j = json.load(f)
        return str(j.get("language") or "zh").lower() != "en"
    except Exception:
        return True


# ----------------------------------------------------------------------
# v4.6.0 媒体正文有限嗅探（功能启发自猫抓 / res-downloader 的响应分类方向，非代码出处，代码独立编写）
# ----------------------------------------------------------------------
_MEDIA_URL_LONG_RE = re.compile(r"\.(?:mp4|m4v|webm|flv|mov|mkv|m3u8|mpd)(?:[?#]|$)", re.I)
_SNIFF_MAX_BODY = 16 * 1024 * 1024
_SNIFF_JSON_MAX_BODY = 2 * 1024 * 1024


def _media_url_kind(u):
    try:
        path_low = (urllib.parse.urlparse(str(u or "")).path or "").lower()
    except Exception:
        return None
    if path_low.endswith(".m3u8"):
        return "hls", ".m3u8"
    if path_low.endswith(".mpd"):
        return "dash", ".mpd"
    for ext in (".mp4", ".m4v", ".webm", ".flv", ".mov", ".mkv"):
        if path_low.endswith(ext):
            return "progressive", (".mp4" if ext == ".m4v" else ext)
    return None


def _looks_like_media_url(u):
    s = str(u or "").strip()
    if not (8 <= len(s) <= 4096):
        return False
    if not re.match(r"^https?://", s, re.I):
        return False
    try:
        p = urllib.parse.urlparse(s)
        if not p.hostname:
            return False
    except Exception:
        return False
    return bool(_MEDIA_URL_LONG_RE.search(s.split("#", 1)[0]))


def _sniff_json_media_urls(data, base_url=""):
    """从 JSON 响应体里有限挖掘媒体直链（最多 4 条，去重，跳过明显广告）；返回 [(url, kind, ext)]。"""
    if not data or len(data) > _SNIFF_JSON_MAX_BODY:
        return []
    try:
        text = data.decode("utf-8-sig", "replace").strip()
    except Exception:
        return []
    if not text or text[0] not in "{[":
        return []
    try:
        obj = json.loads(text)
    except Exception:
        return []
    out = []
    seen = set()
    nodes = [0]

    def _clean_candidate(s):
        # 兼容被二次转义的 JSON/JS 字符串：https:\/\/、\u0026、&amp;
        try:
            s = s.replace("\\/", "/").replace("\\u0026", "&").replace("&amp;", "&")
        except Exception:
            pass
        return s.strip()

    def _consider_string(s):
        if len(out) >= 4:
            return
        s = _clean_candidate(s)
        if not (8 <= len(s) <= 4096):
            return
        cand = ""
        if re.match(r"^https?://", s, re.I):
            cand = s
        elif s.startswith("//"):
            scheme = urllib.parse.urlparse(base_url).scheme or "https"
            cand = scheme + ":" + s
        elif s.startswith("/") and _MEDIA_URL_LONG_RE.search(s.split("#", 1)[0]):
            try:
                cand = urllib.parse.urljoin(base_url, s)
            except Exception:
                cand = ""
        if not cand or cand in seen or not _looks_like_media_url(cand):
            return
        low = cand.lower()
        if any(x in low for x in ("/ad/", "/ads/", "doubleclick", "googleads", "pagead", "tracking")):
            return
        info = _media_url_kind(cand)
        if not info:
            return
        seen.add(cand)
        out.append((cand, info[0], info[1]))

    def walk(v, depth=0):
        if len(out) >= 4 or depth > 10 or nodes[0] > 6000:
            return
        nodes[0] += 1
        if isinstance(v, dict):
            # 优先走播放地址/流地址键，命中后可更早拿到主视频而不是封面/广告
            items = list(v.items())
            items.sort(key=lambda kv: 0 if re.search(
                r"(?:play|stream|video|media|url|src|m3u8|mp4|dash|hls)", str(kv[0]), re.I) else 1)
            for _k, val in items:
                if len(out) >= 4:
                    break
                walk(val, depth + 1)
        elif isinstance(v, list):
            for val in v[:300]:
                if len(out) >= 4:
                    break
                walk(val, depth + 1)
        elif isinstance(v, str):
            s = v.strip()
            # 嵌套 JSON 字符串（部分接口把播放信息二次序列化成字符串）
            if len(s) >= 8 and s[0] in "{[" and len(s) <= _SNIFF_JSON_MAX_BODY:
                try:
                    nested = json.loads(s)
                    if isinstance(nested, (dict, list)):
                        walk(nested, depth + 1)
                        return
                except Exception:
                    pass
            _consider_string(s)

    try:
        walk(obj)
    except Exception:
        return []
    return out


def _sniff_media_bytes(data, ct="", url=""):
    """依据有限正文前缀识别媒体类型（返回 {kind, ext, live_hint} 或 None；JSON 另行处理）。"""
    if not data:
        return None
    head = data[:8192]
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith(b"#EXTM3U"):
        # 媒体清单末尾没有 ENDLIST 且不是主清单 → 很可能是直播
        sample = data[:300000]
        is_master = b"#EXT-X-STREAM-INF" in sample
        live_hint = (not is_master) and (b"#EXT-X-ENDLIST" not in sample)
        info = {"kind": "hls", "ext": ".m3u8", "live_hint": live_hint}
        # DRM 识别（仅标记，不尝试解密）：SAMPLE-AES / 非 identity KEYFORMAT
        s_up = sample.upper()
        if b"SAMPLE-AES" in s_up or b"KEYFORMAT=" in s_up:
            for _line in sample.splitlines():
                _lu = _line.strip().upper()
                if not _lu.startswith(b"#EXT-X-") or b"KEY" not in _lu:
                    continue
                if b"SAMPLE-AES" in _lu:
                    info["drm"] = "SAMPLE-AES"
                    break
                if b"KEYFORMAT=" in _lu and b"KEYFORMAT=\"IDENTITY\"" not in _lu and b"KEYFORMAT=IDENTITY" not in _lu:
                    info["drm"] = "non-identity KEYFORMAT"
                    break
        return info
    if b"<MPD" in head or (stripped.startswith(b"<?xml") and b"<MPD" in data[:65536]):
        info = {"kind": "dash", "ext": ".mpd", "live_hint": False}
        if b"<ContentProtection" in data[:65536] or b"<contentprotection" in data[:65536].lower():
            info["drm"] = "ContentProtection"
        return info
    if len(data) >= 12 and data[4:8] == b"ftyp":
        brand = data[8:12]
        return {"kind": "progressive", "ext": ".mov" if brand == b"qt  " else ".mp4", "live_hint": False}
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return {"kind": "progressive", "ext": ".webm", "live_hint": False}
    if data[:3] == b"FLV":
        return {"kind": "progressive", "ext": ".flv", "live_hint": False}
    return None


def _sniff_response_body(flow, ct, url):
    """对响应体做有限嗅探；流式响应、超大响应、非 200/206、已知媒体类型直接跳过，绝不读取视频大文件。"""
    try:
        if not _flag("media_body_sniff"):
            return None
        resp = flow.response
        if resp is None or getattr(resp, "status_code", 0) not in (200, 206):
            return None
        if getattr(flow, "metadata", None) and flow.metadata.get("dy_streamed"):
            return None
        # 地址后缀或 Content-Type 已经明确是媒体/清单：无需再读正文做魔数嗅探（避免把整段视频读进内存）
        try:
            _path_low = (urllib.parse.urlparse(str(url or "")).path or "/").lower()
        except Exception:
            _path_low = ""
        if (_MEDIA_EXT_RE.search(_path_low) or "mpegurl" in ct or "dash+xml" in ct
                or ct.startswith(("video/", "audio/"))):
            return None
        clen = 0
        try:
            clen = int(resp.headers.get("content-length") or 0)
        except Exception:
            clen = 0
        if clen > _SNIFF_MAX_BODY:
            return None
        body = resp.content or b""
        if not body or len(body) > _SNIFF_MAX_BODY:
            return None
        info = _sniff_media_bytes(body, ct, url)
        if info:
            return info
        # JSON 接口/文本直链：只有可能承载 JSON 时才解析，避免对随机二进制做无意义工作
        if (ct in ("application/json", "text/plain", "application/octet-stream", "")
                or body[:1] in (b"{", b"[")):
            items = _sniff_json_media_urls(body, url)
            if items:
                return {"kind": "json", "items": items}
        return None
    except Exception:
        return None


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
_MEDIA_EXT_RE = re.compile(r"\.(mp4|m4v|m3u8|mpd|webm|flv|mov|mkv)$", re.I)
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
    extra = dict(extra or {})
    # v4.8.0：资源过滤规则（只作用于直接嗅探到的媒体；页面任务/手动链接不拦）
    if kind == "direct" and _flag("resource_filter") and _resource_filter is not None:
        try:
            _mime = str(extra.get("content_type") or "")
            try:
                _sz = int(extra.get("clen") or 0)
            except Exception:
                _sz = 0
            _ok_f, _why_f = _resource_filter.check_extension_hint(
                url, ext_hint=str(extra.get("ext") or ""), mime=_mime,
                size=(_sz if _sz > 0 else None))
            if not _ok_f:
                _log({"t": time.strftime("%H:%M:%S"), "event": "browser-filtered",
                      "key": key, "kind": kind, "site": site or "", "title": _clean_title(title) or url[:60],
                      "why": _why_f})
                return False
        except Exception:
            pass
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
    manual_hold = (_runtime_sniff_queue_mode() == "manual")
    if manual_hold:
        extra["manual_hold"] = True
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
    # v5.2.8：任务库与 job 行共用同一个 run_id，避免插件/worker 双写互相不认识。
    # 新捕获任务遇到旧的 waiting/queued/paused 占位会显式 takeover 换新 run，
    # 遇到终态旧任务则 restart，避免“重播同一视频时任务库仍是旧的 saved 导致被防重放跳过”。
    task_op = ""
    task_tid = str(key)
    task_rid = ""
    if _flag("task_center") and _task_store is not None:
        try:
            cur_t = _task_store.get_task(task_tid) or {}
        except Exception:
            cur_t = {}
        try:
            fresh_rid = _task_store.new_run_id()
        except Exception:
            fresh_rid = ""
        cst = str(cur_t.get("status") or "").lower()
        if not cur_t:
            task_op, task_rid = "create", fresh_rid
        elif cst in ("saved", "failed", "skipped", "cancelled"):
            task_op, task_rid = "restart", fresh_rid
        elif cst in ("waiting", "queued"):
            task_op, task_rid = "takeover", fresh_rid
        elif cst in ("downloading", "recording", "paused"):
            # paused 不能 takeover：暂停中的活动任务线程仍在等待恢复，换新 run 会把旧线程挂在同 key 上，
            # 主线程被占住、新任务也派发不了（任务错乱）。复用原 run 并把作业排入队列：
            # 用户点继续后原线程完成；若恢复失败/取消，这条重复作业会被终态防重放跳过，不丢原任务。
            task_op, task_rid = "reuse", str(cur_t.get("run_id") or fresh_rid)
        else:
            task_op, task_rid = "takeover", fresh_rid
        if task_rid:
            job["task_id"] = task_tid
            job["run_id"] = task_rid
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
        # v4.8.0：统一任务中心入库（等待/排队 → worker 开始后更新为下载中/完成/失败）
        if _flag("task_center") and task_op:
            _via = str(job.get("via") or "")
            _src = "deep" if _via == "deep-sniff" else "auto"
            _kind = ("live" if job.get("live_hint") else
                     ("hls" if job.get("media_type") == "hls" else
                      ("dash" if job.get("media_type") == "dash" else kind)))
            if task_op == "reuse":
                # 已有正在下载/录制的任务：只复用 run_id，不重置状态/进度
                if task_rid and not str(cur_t.get("run_id") or ""):
                    _task_upsert(task_tid, run_id=task_rid, updated=job["ts"])
            else:
                _fields = dict(
                    source=_src, kind=_kind, url=url,
                    page_url=str(job.get("page_url") or job.get("referer_url") or hdrs.get("referer") or ""),
                    site=job.get("site") or "", title=job.get("title") or url[:80],
                    status=("waiting" if manual_hold else "queued"), progress=0, bytes=0,
                    file="", err="", why="", live=bool(job.get("live_hint") or _kind == "live"),
                    ext=str(job.get("ext") or ""), media_type=str(job.get("media_type") or ""),
                    via=_via, key_clues=list(job.get("key_clues") or []),
                    cached_m3u8=str(job.get("cached_m3u8") or ""),
                    ts=job["ts"], updated=job["ts"], parent="",
                )
                if task_op == "create":
                    _fields["attempt"] = 0
                if task_rid:
                    _fields["run_id"] = task_rid
                if task_op == "restart":
                    _fields["restart"] = True
                elif task_op == "takeover":
                    _fields["takeover"] = True
                _task_upsert(task_tid, **_fields)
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


def _enqueue_direct_media_job(flow, media_url, ct, is_hls, is_dash, is_video, path_low, host,
                              ext_hint="", sniff_live=False, sniffed_size=None, cache_meta=None):
    """把一条已识别的媒体地址写入任务队列（原地址或 JSON 响应里嗅探出的候选直链共用）。"""
    try:
        if not media_url:
            return
        resp = flow.response
        clen = 0
        total = 0
        if sniffed_size is None:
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
        else:
            effective_size = max(0, int(sniffed_size or 0))
        if not is_hls and not is_dash and effective_size and effective_size < _MIN_MEDIA_BYTES:
            return
        lowurl = media_url.lower()
        if any(k in lowurl for k in ("/ad/", "advert", "doubleclick", "pagead", "tracking", "beacon")):
            return
        hdr = _headers_for_media(flow)
        ref_url = (hdr.get("referer") or "").split("#")[0]
        if ref_url:
            _note_site_page(ref_url)
        if _page_job_handles(ref_url):
            return
        title = _get_title_for(ref_url, media_url)
        if not title:
            base = os.path.basename(urllib.parse.urlparse(media_url).path) or "视频"
            title = os.path.splitext(base)[0][:60] or "视频"
        ref_pid = _spa_ref_from_url(ref_url) if ref_url else None
        if ref_pid and ref_pid.get("key"):
            group = "page:" + str(ref_pid["key"])
        elif ref_url:
            group = "ref:" + hashlib.sha1(_norm_page_url(ref_url).encode("utf-8", "replace")).hexdigest()[:16]
        else:
            group = "media:" + host + urllib.parse.urlparse(media_url).path
        u = urllib.parse.urlparse(media_url)
        host_key = (u.hostname or host or "").lower()
        key_src = host_key + u.path
        qpairs = [(k, v) for k, vals in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()
                  for v in vals]
        qbits = sorted((k, v) for k, v in qpairs if k.lower() in _QUALITY_QUERY_KEYS)
        if not (is_hls or is_dash) and effective_size > 0:
            key_src += "|sz=" + str(effective_size)
        elif qbits:
            key_src += "|q=" + "&".join("%s=%s" % (k, v) for k, v in qbits)
        else:
            stable_qs = sorted((k, v) for k, v in qpairs if k.lower() not in _VOLATILE_QUERY_KEYS)
            if stable_qs:
                key_src += "|qs=" + "&".join("%s=%s" % (k, v) for k, v in stable_qs)
        key = "direct:" + hashlib.sha1(key_src.encode("utf-8", "replace")).hexdigest()[:16]
        ext = ext_hint or (".m3u8" if is_hls else ".mpd" if is_dash else
                           ".webm" if (ct.startswith("video/webm") or path_low.endswith(".webm")) else
                           ".flv" if (ct.startswith("video/x-flv") or path_low.endswith(".flv")) else
                           ".mov" if (ct.startswith("video/quicktime") or path_low.endswith(".mov")) else
                           ".mkv" if path_low.endswith(".mkv") else ".mp4")
        site_label = _site_label(host_key)
        if ref_url:
            try:
                ref_label = _site_label(urllib.parse.urlparse(ref_url).hostname or "")
                if ref_label and ref_label != "网页视频":
                    site_label = ref_label
            except Exception:
                pass
        live_hint = bool(sniff_live or (ext == ".flv" and not effective_size))
        _extra = {"ext": ext, "content_type": ct, "referer_url": ref_url,
                  "clen": int(effective_size or clen or 0), "group": group,
                  "page_url": ref_url, "media_type": ("hls" if is_hls else "dash" if is_dash else "progressive"),
                  "live_hint": live_hint}
        if is_hls:
            _cm = cache_meta or _m3u8_cache_lookup(media_url)
            if _cm:
                _extra["cached_m3u8"] = str(_cm.get("file") or "")
                _extra["key_clues"] = list(_cm.get("keys") or [])
        _enqueue_job(key, "direct", media_url, site_label, title, headers=hdr, extra=_extra)
    except Exception as e:
        _log({"t": time.strftime("%H:%M:%S"), "event": "addon-error", "err": "direct:" + repr(e)[:200]})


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
        resp = flow.response
        status = resp.status_code if resp is not None else 0
        if status not in (200, 206):
            return
        is_hls = ("mpegurl" in ct) or path_low.endswith(".m3u8")
        is_dash = ("dash+xml" in ct) or path_low.endswith(".mpd")
        is_video = ct.startswith(("video/mp4", "video/webm", "video/x-flv", "video/quicktime")) or bool(_MEDIA_EXT_RE.search(path_low))
        recognized = bool(is_hls or is_dash or is_video)
        ct_blocks = ct.startswith(("text/html", "application/xhtml", "application/json", "text/plain"))

        # 有限正文嗅探：识别伪装成 text/plain、application/json、octet-stream 或无后缀的媒体
        sniff = _sniff_response_body(flow, ct, url) if _flag("media_body_sniff") else None
        sniff_kind = (sniff or {}).get("kind") or ""
        ext_hint = ""
        sniff_live = False
        sniffed_size = None
        if sniff_kind in ("hls", "dash", "progressive"):
            if sniff.get("drm"):
                _log({"t": time.strftime("%H:%M:%S"), "event": "drm-skipped", "host": host,
                      "kind": sniff_kind, "why": str(sniff.get("drm"))[:80]})
                return
            is_hls = sniff_kind == "hls"
            is_dash = sniff_kind == "dash"
            is_video = sniff_kind == "progressive"
            ext_hint = str(sniff.get("ext") or "")
            sniff_live = bool(sniff.get("live_hint"))
            recognized = True
            try:
                _cl = int(resp.headers.get("content-length") or 0)
            except Exception:
                _cl = 0
            if not _cl:
                sniffed_size = len(resp.content or b"")
        elif sniff_kind == "json":
            for cand, k, cext in (sniff.get("items") or []):
                try:
                    cp = (urllib.parse.urlparse(cand).path or "/").lower()
                    ch = (urllib.parse.urlparse(cand).hostname or host or "").lower()
                except Exception:
                    cp, ch = "/", host
                _enqueue_direct_media_job(flow, cand, "", k == "hls", k == "dash", k == "progressive",
                                          cp, ch, ext_hint=cext, sniff_live=False,
                                          sniffed_size=0)
            return
        elif recognized and ct_blocks:
            # 路径像视频但实际是网页/接口错误页/播放统计文本：不入队
            return
        if not recognized:
            return
        cache_meta = None
        if is_hls and _flag("deep_sniff_cache"):
            try:
                cache_meta = _cache_m3u8_response(flow, url, resp.content, (flow.request.headers.get("referer") or ""))
            except Exception:
                cache_meta = None
        _enqueue_direct_media_job(flow, url, ct, is_hls, is_dash, is_video, path_low, host,
                                  ext_hint=ext_hint, sniff_live=sniff_live, sniffed_size=sniffed_size,
                                  cache_meta=cache_meta)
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


def _runtime_sniff_queue_mode():
    """auto=嗅探到就自动保存（默认）；manual=先进入任务中心等待手动开始。支持 runtime_settings 热更新。
    高级功能总开关关闭时强制 auto。"""
    if not _flag("advanced_features"):
        return "auto"
    try:
        rp = os.path.join(ROOT, "runtime_settings.json")
        if os.path.isfile(rp):
            with open(rp, "r", encoding="utf-8") as f:
                d = json.load(f)
            v = str((d or {}).get("sniff_queue_mode") or "").strip().lower() if isinstance(d, dict) else ""
            if v in ("auto", "manual"):
                return v
    except Exception:
        pass
    v = str(os.environ.get("DY_SNIFF_QUEUE_MODE", "auto") or "auto").strip().lower()
    return "manual" if v in ("manual", "list", "queue") else "auto"


def _extract_m3u8_key_clues(text):
    """从 m3u8 正文收集 #EXT-X-KEY / #EXT-X-SESSION-KEY 的 URI（绝对化后去重）。"""
    keys = []
    try:
        for ln in str(text or "").splitlines():
            s = ln.strip()
            if not s.upper().startswith(("#EXT-X-KEY", "#EXT-X-SESSION-KEY")):
                continue
            for m in re.finditer(r'URI="([^"]+)"', s, re.I):
                u = m.group(1).strip()
                if u and u not in keys:
                    keys.append(u[:500])
            if len(keys) >= 12:
                break
    except Exception:
        pass
    return keys


def _absolutize_m3u8_text(text, base_url):
    """把 m3u8 内相对 URI（KEY/MAP/分片/变体）全部转成绝对地址，方便离线缓存后继续下载。"""
    out = []
    keys = []
    try:
        for raw in str(text or "").splitlines():
            line = raw.strip()
            if not line:
                out.append("")
                continue
            if line.startswith("#"):
                if "URI=" in line.upper():
                    def _rep(m):
                        u = m.group(1).strip()
                        return 'URI="%s"' % urllib.parse.urljoin(base_url, u)
                    line2 = re.sub(r'URI="([^"]*)"', _rep, line, flags=re.I)
                    if line.upper().startswith(("#EXT-X-KEY", "#EXT-X-SESSION-KEY")):
                        for m in re.finditer(r'URI="([^"]+)"', line2, re.I):
                            if m.group(1) not in keys:
                                keys.append(m.group(1)[:500])
                    out.append(line2)
                else:
                    out.append(line)
            else:
                out.append(urllib.parse.urljoin(base_url, line))
    except Exception:
        return text, []
    return "\n".join(out) + "\n", keys[:12]


def _cache_m3u8_response(flow, media_url, body, page_url=""):
    """v4.8.0：缓存经过代理的 m3u8 正文（已绝对化），供一次性/过期 URL 的修复通道离线复用。"""
    if not _flag("deep_sniff_cache"):
        return None
    try:
        if isinstance(body, str):
            raw = body.encode("utf-8", "replace")
        else:
            raw = bytes(body or b"")
        if not raw or len(raw) > 768 * 1024:
            return None
        try:
            text = raw.decode("utf-8-sig")
        except Exception:
            text = raw.decode("utf-8", "replace")
        if "#EXTM3U" not in text[:4096]:
            return None
        abs_text, keys = _absolutize_m3u8_text(text, media_url)
        sha = hashlib.sha1(media_url.encode("utf-8", "replace")).hexdigest()[:24]
        os.makedirs(M3U8_CACHE_DIR, exist_ok=True)
        fp = os.path.join(M3U8_CACHE_DIR, sha + ".m3u8")
        tmp = "%s.%d.%d.tmp" % (fp, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(abs_text)
        os.replace(tmp, fp)
        ref = str(page_url or flow.request.headers.get("referer") or "").strip()
        rec = {
            "ts": time.time(), "url": media_url, "page_url": ref,
            "host": (urllib.parse.urlparse(media_url).hostname or "").lower(),
            "file": fp, "sha": sha, "keys": keys,
            "live": "#EXT-X-ENDLIST" not in abs_text,
        }
        try:
            with _LOCK:
                with open(M3U8_CACHE_INDEX, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            _M3U8_INDEX_CACHE["sig"] = "dirty"
        except Exception:
            pass
        return rec
    except Exception:
        return None


def _m3u8_cache_lookup(media_url):
    """按 URL 查找最近一次缓存的 m3u8 正文记录；返回 dict 或 None。"""
    if not media_url:
        return None
    try:
        st = os.stat(M3U8_CACHE_INDEX) if os.path.isfile(M3U8_CACHE_INDEX) else None
        sig = (st.st_mtime_ns, st.st_size) if st is not None else None
    except Exception:
        st, sig = None, None
    if _M3U8_INDEX_CACHE.get("sig") != sig:
        mp = {}
        if st is not None:
            try:
                with open(M3U8_CACHE_INDEX, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()[-800:]
                for ln in lines:
                    try:
                        rec = json.loads(ln)
                    except Exception:
                        continue
                    if isinstance(rec, dict) and rec.get("url"):
                        mp[str(rec["url"])] = rec
            except Exception:
                mp = {}
        _M3U8_INDEX_CACHE["sig"] = sig
        _M3U8_INDEX_CACHE["map"] = mp
    rec = (_M3U8_INDEX_CACHE.get("map") or {}).get(str(media_url))
    if isinstance(rec, dict):
        try:
            if rec.get("file") and os.path.isfile(rec["file"]):
                return dict(rec)
        except Exception:
            return None
    return None


def _task_upsert(task_id, **fields):
    """插件侧任务入库：失败静默，不影响抓流。"""
    if _task_store is None:
        return False
    try:
        return bool(_task_store.update_task(task_id, **fields))
    except Exception:
        return False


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
def _deep_sniff_route_request(flow):
    """处理注入脚本发出的同源深度嗅探请求；返回 True 表示已合成响应，不再继续代理。"""
    try:
        path = urllib.parse.urlparse(flow.request.pretty_url).path or ""
        if path not in ("/__dy_deep_sniff.js", "/__dy_deep_report", "/__dy_deep_upload"):
            return False
        host = _deep_sniff_host_for_request(flow)
        if not _deep_sniff_allowed(host):
            return False
        method = str(flow.request.method or "GET").upper()
        if path == "/__dy_deep_sniff.js":
            if method not in ("GET", "HEAD"):
                _deep_synth_response(flow, 405, b"", "text/plain; charset=utf-8")
                return True
            _deep_sniff_handle_js(flow)
            return True
        if path == "/__dy_deep_report":
            if method != "POST":
                _deep_synth_response(flow, 405, b'{"ok":false}', "application/json; charset=utf-8")
                return True
            _deep_sniff_handle_report(flow)
            return True
        if method != "POST":
            _deep_synth_response(flow, 405, b'{"ok":false}', "application/json; charset=utf-8")
            return True
        _deep_sniff_handle_upload(flow)
        return True
    except Exception as e:
        _log({"t": time.strftime("%H:%M:%S"), "event": "addon-error", "err": "deep-route:" + repr(e)[:180]})
        return False


class BrowserCapture:
    def tls_clienthello(self, data):
        """选择性解密：命中透传规则的域名直接透明隧道转发（不拆 TLS），避免证书固定站点/软件断网。"""
        try:
            host = str(getattr(getattr(data, "client_hello", None), "sni", "") or "").strip().lower().rstrip(".")
            if not host or not _tls_should_bypass(host):
                return
            data.ignore_connection = True
            now = time.time()
            with _LOCK:
                last = float(_TLS_RULES_CACHE["logged"].get(host) or 0)
                if now - last > 600.0:
                    _TLS_RULES_CACHE["logged"][host] = now
                    if len(_TLS_RULES_CACHE["logged"]) > 400:
                        _TLS_RULES_CACHE["logged"] = {k: v for k, v in _TLS_RULES_CACHE["logged"].items()
                                                      if now - float(v) < 600.0}
                    should_log = True
                else:
                    should_log = False
            if should_log:
                _log({"t": time.strftime("%H:%M:%S"), "event": "tls-passthrough", "host": host})
        except Exception:
            pass

    def responseheaders(self, flow: http.HTTPFlow):
        """大媒体响应流式转发：不在代理内缓冲整段视频，降低内存/临时磁盘占用和首屏延迟。"""
        try:
            resp = flow.response
            if resp is None or resp.status_code not in (200, 206):
                return
            url = flow.request.pretty_url
            path_low = (urllib.parse.urlparse(url).path or "/").lower()
            ct = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
            if ("mpegurl" in ct or "dash+xml" in ct
                    or path_low.endswith((".m3u8", ".mpd"))):
                return  # 清单很小且需要正文嗅探/改写
            try:
                clen = int(resp.headers.get("content-length") or 0)
            except Exception:
                clen = 0
            is_av = ct.startswith(("video/", "audio/")) and "mp2t" not in ct
            is_media_ext = bool(_MEDIA_EXT_RE.search(path_low))
            # 无后缀 octet-stream：8–16MB 留给正文嗅探（否则流式后拿不到文件头会漏抓），超过嗅探上限才流式省内存
            is_large_unknown = ct in ("application/octet-stream", "binary/octet-stream") and clen > _SNIFF_MAX_BODY
            # 没有 Content-Length（chunked）的二进制/无类型/媒体后缀响应无法预先判断大小：直接流式转发，
            # 避免 mitmproxy 把几百 MB 甚至 GB 级响应整体缓冲进内存/临时盘后再做正文嗅探
            is_unknown_len_binary = (clen == 0 and (
                ct in ("", "application/octet-stream", "binary/octet-stream")
                or bool(_MEDIA_EXT_RE.search(path_low))))
            if (clen >= 2 * 1024 * 1024 and (is_av or is_media_ext)) or is_large_unknown \
                    or is_unknown_len_binary \
                    or (is_av and clen == 0 and not ct.startswith("audio/")):
                resp.stream = True
                try:
                    flow.metadata["dy_streamed"] = True
                except Exception:
                    pass
        except Exception:
            pass

    def request(self, flow: http.HTTPFlow):
        try:
            if _deep_sniff_route_request(flow):
                return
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
            try:
                if flow.metadata.get("dy_synth"):
                    return
            except Exception:
                pass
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
                try:
                    _deep_sniff_inject(flow, url)
                except Exception:
                    pass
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
