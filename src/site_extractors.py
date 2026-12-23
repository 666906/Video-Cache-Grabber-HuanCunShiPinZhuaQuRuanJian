# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""逐站提取适配调度（v4.3.0：上游引擎选型 + 国内移植 + 海外 lux/DTDA/DLR 原生兜底）。

v4.1.0 手写的 12 站「简化版」提取器会让 yt-dlp 原本能拿到的多清晰度 DASH / 字幕 / 分P
降级成单条 720P，已全部撤掉。v4.2.0 改为「逐站对比上游源码，选最适配的那一个，直接拿来改」；
v4.3.0 再为全部海外注册站补上 yt-dlp 失败后的二级原生兜底（lux / DTDA / DLR，见 module 尾部合并逻辑）：

  ┌────────────┬──────────────────┬──────────────────────────────────────────────┐
  │ 站点        │ 最终引擎          │ 上游方案（对比后选定）                          │
  ├────────────┼──────────────────┼──────────────────────────────────────────────┤
  │ 哔哩哔哩     │ yt-dlp           │ yt-dlp BiliBiliIE/BangumiIE（WBI+DASH+字幕+分P）│
  │            │                  │ 已有 backupUrl 高速 CDN 补丁（worker 进程内）    │
  │ 腾讯视频     │ yt-dlp           │ yt-dlp TencentBaseIE/VQQVideoIE（cKey AES 多档  │
  │            │                  │ + HLS/MP4 + 原生字幕），强于 lux 的单档 getinfo  │
  │ AcFun      │ yt-dlp           │ yt-dlp AcFunVideoIE/BangumiIE（ksPlayJson 多清晰度│
  │ 虎牙（视频）  │ yt-dlp           │ yt-dlp HuyaVideoIE                            │
  │ 虎牙（直播）  │ 原生（移植 DLR）   │ ihmily/DouyinLiveRecorder：mp.huya.com profileRoom│
  │            │                  │ multiLine 已签名 hls/flv（mp 接口移动端 CDN 更稳）│
  │ 微博        │ yt-dlp           │ yt-dlp WeiboIE/WeiboVideoIE/WeiboUserIE       │
  │ 小红书      │ yt-dlp           │ yt-dlp XiaoHongShuIE（noteDetailMap 多编码流）  │
  │ 西瓜视频     │ yt-dlp           │ yt-dlp IxiguaIE（浏览器 Cookie 由本软件注入）    │
  │ YouTube    │ yt-dlp           │ yt-dlp 全部 YouTube 提取器（含 JS 挑战/多客户端）│
  │ TikTok     │ yt-dlp           │ yt-dlp TikTokIE（web/app API，功能远多于 embed） │
  │ 抖音（视频）  │ 原生（移植 DTDA）  │ Douyin_TikTok_Download_API：ABogus + x-secsdk- │
  │            │                  │ web-signature 详情接口；无 UIFID 时自动用分享页  │
  │ 抖音（直播）  │ 原生（移植 DTDA/DLR）│ live web-enter 接口（ABogus，2026-12-21 实测 200）│
  │            │                  │ + SDK stream_data 原画流 + 页面内嵌数据兜底     │
  │ 快手        │ 原生（移植 lux）   │ lux kuaishou：先取页面 Cookie 再请求 + photoUrl │
  │            │                  │ + 页面状态多流解析                              │
  │ 好看视频     │ 原生（移植 lux）   │ lux haokan：video 标签 / playurl 正则 +          │
  │            │                  │ __PRELOADED_STATE__（加密页回退 yt-dlp）         │
  └────────────┴──────────────────┴──────────────────────────────────────────────┘

关键规则：**yt-dlp 已覆盖的站点不再被原生提取抢先执行**（`uses_native(sid)` 为 False），
直接走 yt-dlp 完整提取器；只有 yt-dlp 没有提取器的站点（抖音 / 快手 / 好看）和虎牙直播
（DLR profileRoom 更稳）走本模块原生适配。下载失败/未命中由调用方回退 yt-dlp 或嗅探。

上游许可：yt-dlp（Unlicense）、lux（MIT）、Douyin_TikTok_Download_API（Apache-2.0）、
DouyinLiveRecorder（MIT），本项目均保留了源项目署名与许可说明。
"""
import gzip
import http.cookiejar
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
import zlib

import safe_headers

try:
    import site_registry as _sr
except Exception:  # pragma: no cover - 单独运行本模块时降级
    _sr = None

try:
    import overseas_extractors as _overseas
except Exception:  # pragma: no cover - 裁剪包/单测缺模块时不影响国内适配
    _overseas = None

try:
    import extra_extractors as _extra
except Exception:  # pragma: no cover - 裁剪包/单测缺模块时不影响国内适配
    _extra = None

_DESKTOP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
_MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")

# 适配信息表（也用于 GUI 站点列表/文档展示；engine/live_engine 是调度依据）
NATIVE_ADAPTER_INFO = {
    "bilibili": {
        "zh": "哔哩哔哩", "en": "Bilibili", "kind": "video", "verified": "live",
        "engine": "yt-dlp",
        "source": "yt-dlp BiliBiliIE/BiliBiliBangumiIE + 本软件 backupUrl 补丁",
        "desc": "完整 yt-dlp 提取器：WBI 签名、DASH 1080P+/4K、多 P、番剧、字幕；浏览器登录 Cookie 自动注入",
    },
    "tencent": {
        "zh": "腾讯视频", "en": "Tencent Video", "kind": "video", "verified": "live",
        "engine": "yt-dlp",
        "source": "yt-dlp TencentBaseIE / VQQVideoIE",
        "desc": "完整 yt-dlp 提取器：cKey AES-CBC 签名、ld/sd/hd/shd/fhd 多档循环、HLS/MP4、原生字幕",
    },
    "acfun": {
        "zh": "AcFun", "en": "AcFun", "kind": "video", "verified": "live",
        "engine": "yt-dlp",
        "source": "yt-dlp AcFunVideoIE / AcFunBangumiIE",
        "desc": "完整 yt-dlp 提取器：ksPlayJson 多清晰度 m3u8、多 P、番剧、字幕",
    },
    "douyin": {
        "zh": "抖音", "en": "Douyin", "kind": "video+live", "verified": "live",
        "engine": "native", "live_engine": "native",
        "source": "Douyin_TikTok_Download_API（ABogus + websign） + DouyinLiveRecorder 直播映射",
        "desc": "视频：带 UIFID 时走官方 web 详情接口（多码率无水印），否则分享页 _ROUTER_DATA；直播：web-enter 接口 + SDK 原画流 + 页面内嵌兜底",
    },
    "huya": {
        "zh": "虎牙直播", "en": "Huya Live", "kind": "live", "verified": "live",
        "engine": "yt-dlp", "live_engine": "native",
        "source": "yt-dlp HuyaVideoIE（视频）；ihmily/DouyinLiveRecorder profileRoom（直播）",
        "desc": "直播走 mp.huya.com profileRoom 已签名 hls/flv multiLine（按 webPriorityRate 排序），未命中自动回退 yt-dlp",
    },
    "haokan": {
        "zh": "百度好看视频", "en": "Baidu Haokan", "kind": "video", "verified": "live",
        "engine": "native",
        "source": "lux haokan（video 标签 / playurl 正则）+ __PRELOADED_STATE__",
        "desc": "自动领 BAIDUID Cookie；先读 __PRELOADED_STATE__.curVideoMeta 多清晰度，再按 lux 方案兜底 video 标签 / playurl；加密页回退 yt-dlp",
    },
    "youtube": {
        "zh": "YouTube", "en": "YouTube", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp",
        "source": "yt-dlp YouTube 提取器组",
        "desc": "完整 yt-dlp 提取器：多客户端/JS 挑战、DASH 高码率、字幕、直播",
    },
    "tiktok": {
        "zh": "TikTok", "en": "TikTok", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp",
        "source": "yt-dlp TikTokIE",
        "desc": "完整 yt-dlp 提取器（web/app API、短链、多清晰度），替代原 embed 单流方案",
    },
    "weibo": {
        "zh": "微博", "en": "Weibo", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp",
        "source": "yt-dlp WeiboIE / WeiboVideoIE / WeiboUserIE",
        "desc": "完整 yt-dlp 提取器：tv/show、视频详情、用户页多视频，自动带站点请求头",
    },
    "kuaishou": {
        "zh": "快手", "en": "Kuaishou", "kind": "video", "verified": "fixture",
        "engine": "native",
        "source": "lux kuaishou（Cookie 引导 + photoUrl） + 页面状态多流解析",
        "desc": "先访问站点拿 did 等 Cookie 再请求作品页（lux 方案），解析 photoUrl / __APOLLO_STATE__ 多流；短链自动跟随",
    },
    "xiaohongshu": {
        "zh": "小红书", "en": "Xiaohongshu", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp",
        "source": "yt-dlp XiaoHongShuIE",
        "desc": "完整 yt-dlp 提取器：noteDetailMap 多编码流（h264/h265/av1）与图文笔记",
    },
    "xigua": {
        "zh": "西瓜视频", "en": "Xigua Video", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp",
        "source": "yt-dlp IxiguaIE",
        "desc": "完整 yt-dlp 提取器（需要站点 Cookie，本软件自动注入浏览器 Cookie 与指纹）",
    },
}

if _overseas is not None:
    # v4.3.0：海外站点元数据（yt-dlp 主引擎 + 原生兜底 / Threads/OK/Kwai/Triller 原生主引擎）
    for _sid, _meta in getattr(_overseas, "ADAPTER_INFO", {}).items():
        NATIVE_ADAPTER_INFO[_sid] = dict(_meta)

# 所有注册表里的海外站点都补一份元数据：即使没有专属原生解析器，也有通用页面兜底
if _sr is not None:
    for _cat in getattr(_sr, "CATEGORIES", []):
        for _site in _cat.get("sites", []):
            _sid = str(_site.get("id") or "")
            if _sid in getattr(_sr, "OVERSEAS_SITE_IDS", set()) and _sid not in NATIVE_ADAPTER_INFO:
                NATIVE_ADAPTER_INFO[_sid] = {
                    "zh": str(_site.get("zh") or _sid), "en": str(_site.get("en") or _sid),
                    "kind": "video", "verified": "fixture",
                    "engine": "yt-dlp", "fallback_engine": "native",
                    "source": "yt-dlp 上游提取器（主）+ 本软件通用海外页面兜底（副）",
                    "desc": "主链路走 yt-dlp 完整提取器（多清晰度/字幕/播放列表）；失败时按 JSON-LD VideoObject、og:video、video 标签与媒体直链做通用兜底",
                }

_OVERSEAS = {"youtube", "tiktok", "x", "instagram", "facebook", "twitch", "vimeo", "dailymotion",
             "reddit", "pinterest", "snapchat", "likee", "kwai", "overseas", "web"}
if _sr is not None:
    try:
        _OVERSEAS |= set(getattr(_sr, "OVERSEAS_SITE_IDS", set()))
    except Exception:
        pass

_QUALITY_HEIGHT = {
    "8k": 4320, "4k": 2160, "2k": 1440, "1080p+": 1080, "1080p": 1080, "1080": 1080,
    "720p": 720, "720": 540, "540p": 540, "480p": 480, "360p": 360, "270p": 270, "240p": 240,
    "原画": 1080, "超清": 720, "高清": 480, "标清": 360, "流畅": 240,
}


# ======================================================================
# HTTP 会话（stdlib：urllib + CookieJar；直连/代理可选；限制读取大小）
# ======================================================================
def _decompress_body(raw, headers=None):
    """按 Content-Encoding 解压 gzip/deflate 响应；兼容服务端未协商也返回 gzip 的情况。
    截断的压缩流用 decompressobj 尽量还原已收到的部分，绝不把压缩字节当文本解析。"""
    if not raw or headers is None:
        return raw if isinstance(raw, (bytes, bytearray)) else b""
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


def _safe_err_text(exc, limit=100):
    s = " ".join(str(exc or "").split())
    if not s:
        return type(exc).__name__
    return s[:limit]


def _ssl_context():
    """标准 TLS 校验上下文：系统证书库 + certifi 公共根证书补充。
    Windows 便携 runtime 的系统证书库可能缺少部分公共根证书（如 ok.ru），
    只靠 ssl.create_default_context() 会报 CERTIFICATE_VERIFY_FAILED；
    在保留系统证书（含企业/代理自签根）的基础上追加 certifi，二者取并集。"""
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


class _SafeSiteRedirectHandler(urllib.request.HTTPRedirectHandler):
    """E3：跨源/跨端口/HTTPS→HTTP 降级重定向时剥离旧 Cookie/Authorization/自定义头；
    新目标若在 CookieJar 中有本域 Cookie，随后由 HTTPCookieProcessor 正常补上。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return new
        try:
            if safe_headers.redirect_requires_header_strip(req.full_url, new.full_url or newurl):
                for store in (new.headers, getattr(new, "unredirected_hdrs", {})):
                    safe_headers.strip_unsafe_headers_in_place(store)
        except Exception:
            pass
        return new


class _Http:
    """极简 HTTP 客户端：自动维护 Cookie（含服务端 Set-Cookie），默认直连不走系统代理。"""

    def __init__(self, headers=None, cookie="", proxy="", timeout=10.0, max_bytes=3_000_000):
        self.timeout = float(timeout or 10.0)
        self.max_bytes = int(max_bytes or 3_000_000)
        self.jar = http.cookiejar.CookieJar()
        handlers = [urllib.request.HTTPCookieProcessor(self.jar), _SafeSiteRedirectHandler()]
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        else:
            handlers.append(urllib.request.ProxyHandler({}))
        try:
            ctx = _ssl_context()
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        except Exception:
            pass
        self.opener = urllib.request.build_opener(*handlers)
        self.headers = {
            "User-Agent": _DESKTOP_UA,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
            "Accept-Encoding": "gzip, deflate",
        }
        if headers:
            for k, v in headers.items():
                if v:
                    self.headers[str(k)] = str(v)
        self.extra_cookies = {}
        for part in str(cookie or "").split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip():
                    self.extra_cookies[k.strip()] = v.strip()

    def add_cookie(self, name, value):
        if name:
            self.extra_cookies[str(name)] = str(value or "")

    def cookie_string(self):
        ck = {}
        for c in self.jar:
            ck[c.name] = c.value
        ck.update(self.extra_cookies)
        return "; ".join("%s=%s" % (k, v) for k, v in ck.items() if v)

    def _req(self, url, method="GET", data=None, headers=None, timeout=None, max_bytes=None):
        hdrs = dict(self.headers)
        if self.extra_cookies or len(self.jar):
            hdrs["Cookie"] = self.cookie_string()
        if headers:
            for k, v in headers.items():
                if v is None:
                    continue
                ks = str(k)
                for _ek in list(hdrs.keys()):
                    if _ek.lower() == ks.lower():
                        hdrs.pop(_ek, None)
                hdrs[ks] = str(v)
        req = urllib.request.Request(str(url), data=data, headers=hdrs, method=method)
        try:
            with self.opener.open(req, timeout=timeout or self.timeout) as r:
                raw = r.read(int(max_bytes or self.max_bytes))
                hd = r.headers
                raw = _decompress_body(raw, hd)
                return r.getcode() or 200, r.geturl() or str(url), hd, raw
        except urllib.error.HTTPError as e:
            try:
                raw = e.read(200_000)
            except Exception:
                raw = b""
            hd = getattr(e, "headers", None)
            raw = _decompress_body(raw, hd)
            return int(e.code or 0), str(url), hd, raw

    def get_bytes(self, url, headers=None, timeout=None, max_bytes=None):
        return self._req(url, "GET", None, headers, timeout, max_bytes)

    def get_text(self, url, headers=None, timeout=None, max_bytes=None):
        st, final, hd, raw = self._req(url, "GET", None, headers, timeout, max_bytes)
        enc = "utf-8"
        try:
            if hd is not None:
                enc = hd.get_content_charset() or "utf-8"
        except Exception:
            pass
        try:
            txt = raw.decode(enc, "replace")
        except Exception:
            txt = raw.decode("utf-8", "replace")
        return st, final, txt

    def get_json(self, url, headers=None, timeout=None, max_bytes=None):
        st, final, txt = self.get_text(url, headers=headers, timeout=timeout, max_bytes=max_bytes)
        return st, final, _json_or_none(txt)

    def post(self, url, body=b"", headers=None, timeout=None, max_bytes=None, form=None, json_body=None):
        hdrs = dict(headers or {})
        data = body
        if form is not None:
            data = urllib.parse.urlencode(form).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")
        elif json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json; charset=UTF-8")
        elif isinstance(data, str):
            data = data.encode("utf-8")
        return self._req(url, "POST", data, hdrs, timeout, max_bytes)

    def post_json(self, url, json_body=None, headers=None, timeout=None, max_bytes=None):
        st, final, hd, raw = self.post(url, headers=headers, timeout=timeout, max_bytes=max_bytes, json_body=json_body)
        return st, _json_or_none(raw.decode("utf-8", "replace"))


# ======================================================================
# 通用解析工具
# ======================================================================
class _Ctx:
    def __init__(self, site_id="", cookie="", headers=None, proxy="", timeout=10.0, log=None):
        self.site_id = site_id
        self.cookie = cookie or ""
        self.headers = headers or {}
        self.proxy = proxy or ""
        self.timeout = timeout or 10.0
        self.log = log or (lambda s: None)

    def proxy_for(self):
        """遵循调用方按代理模式算好的出站代理：智能分流下国内站点调用方传入空串（直连），
        全部走上游模式下调用方传入上游代理；本方法不再按站点强制直连，避免覆盖显式代理模式。"""
        return self.proxy

    def http(self, referer="", ua="", mobile=False, proxy=None, cookie=None):
        h = {"User-Agent": ua or (_MOBILE_UA if mobile else _DESKTOP_UA)}
        if referer:
            h["Referer"] = referer
        for k, v in self.headers.items():
            if v and k.lower() not in ("cookie", "referer", "user-agent"):
                h[k] = v
        use_proxy = proxy if proxy is not None else self.proxy_for()
        return _Http(headers=h, cookie=self.cookie if cookie is None else cookie, proxy=use_proxy, timeout=self.timeout)


def _json_or_none(txt):
    if not txt:
        return None
    try:
        return json.loads(txt)
    except Exception:
        i0, i1 = txt.find("{"), txt.rfind("}")
        if 0 <= i0 < i1:
            try:
                return json.loads(txt[i0:i1 + 1])
            except Exception:
                return None
        return None


def _json_block_at(text, start, open_ch="{", close_ch="}"):
    """从 start（应为 open_ch）开始按括号配平截取一段 JSON，尊重字符串与转义。失败返回 ""。"""
    if start is None or start < 0 or start >= len(text) or text[start] != open_ch:
        return ""
    depth = 0
    instr = False
    esc = False
    for k in range(start, min(len(text), start + 6_000_000)):
        c = text[k]
        if instr:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                instr = False
            continue
        if c == '"':
            instr = True
        elif c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return text[start:k + 1]
    return ""


def json_after_marker(text, marker, limit=8):
    """在页面文本里找到 marker 后截取紧随其后的 JSON 对象/数组并解析（JS 里的 undefined 当 null）。"""
    if not text or not marker:
        return None
    idx = text.find(marker)
    tries = 0
    while idx >= 0 and tries < limit:
        tries += 1
        cand_pos = []
        for ch in ("{", "["):
            p = text.find(ch, idx + len(marker), idx + len(marker) + 400)
            if p >= 0:
                cand_pos.append(p)
        for p in sorted(cand_pos):
            blk = _json_block_at(text, p, text[p], "}" if text[p] == "{" else "]")
            if not blk:
                continue
            for variant in (blk, re.sub(r"(?<=[:\[,]\s)undefined\b", "null", blk), blk.replace("undefined", "null")):
                try:
                    return json.loads(variant)
                except Exception:
                    continue
        idx = text.find(marker, idx + 1)
    return None


def _unescape_js_url(u):
    s = str(u or "").strip()
    if not s:
        return ""
    try:
        if "\\u" in s or "\\/" in s:
            s = s.replace("\\/", "/")
            s = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), s)
    except Exception:
        pass
    s = s.replace("&amp;", "&").replace("\\u0026", "&")
    if s.startswith("//"):
        s = "https:" + s
    return s


def _height_of(label="", height=0):
    try:
        if height:
            return int(height)
    except Exception:
        pass
    s = str(label or "").lower()
    m = re.search(r"(\d{3,4})\s*[pP]", s)
    if m:
        return int(m.group(1))
    for k, v in _QUALITY_HEIGHT.items():
        if k in s:
            return v
    return 0


def _mk_stream(url, quality="", height=0, ext="", size=0, backup=None, referer="", origin="",
               headers=None, user_agent=""):
    u = _unescape_js_url(url)
    if not u or not u.startswith(("http://", "https://")):
        return None
    h = _height_of(quality, height)
    ext_l = str(ext or "").lower()
    if not ext_l:
        low = u.split("?")[0].lower()
        if low.endswith(".m3u8"):
            ext_l = ".m3u8"
        elif low.endswith(".flv"):
            ext_l = ".flv"
        else:
            ext_l = ".mp4"
    return {
        "url": u,
        "quality": str(quality or (("%dP" % h) if h else "")),
        "height": h,
        "ext": ext_l,
        "size": int(size or 0),
        "backup": [_unescape_js_url(x) for x in (backup or []) if _unescape_js_url(x)][:4],
        "referer": str(referer or ""),
        "origin": str(origin or ""),
        "user_agent": str(user_agent or ""),
        "headers": dict(headers or {}),
    }


def _sort_streams(streams):
    out = []
    seen = set()
    for s in streams or []:
        if not s or not s.get("url"):
            continue
        key = (s["url"].split("?")[0], s.get("height") or 0)
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
    out.sort(key=lambda x: (-(x.get("height") or 0), -(x.get("size") or 0)))
    return out


def _ok(site, title="", author="", vid="", streams=None, entries=None, extra=None):
    if entries is None:
        entries = [{"title": title, "author": author, "id": vid, "duration": 0, "streams": _sort_streams(streams or [])}]
    res = {"ok": True, "site": site, "title": title, "author": author, "id": vid, "entries": entries}
    if extra:
        res.update(extra)
    return res


def _fail(site, error):
    return {"ok": False, "site": site, "error": str(error or "未命中")[:160], "entries": []}


def _walk(obj, path="", depth=0, max_depth=14):
    """深度遍历 dict/list，产出 (path, value)。"""
    if depth > max_depth:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = path + "/" + str(k)
            yield p, v
            if isinstance(v, (dict, list)):
                for x in _walk(v, p, depth + 1, max_depth):
                    yield x
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:80]):
            p = "%s[%d]" % (path, i)
            yield p, v
            if isinstance(v, (dict, list)):
                for x in _walk(v, p, depth + 1, max_depth):
                    yield x


# ======================================================================
# 1. 好看视频（lux haokan + __PRELOADED_STATE__ 多清晰度）
# ======================================================================
def _ex_haokan(url, ctx):
    site = "haokan"
    p = urllib.parse.urlsplit(url)
    q = urllib.parse.parse_qs(p.query or "")
    vid = ""
    for v in q.get("vid", []):
        if v:
            vid = v
            break
    if not vid:
        m = re.search(r"/v/(\d{8,})", p.path or "")
        if m:
            vid = m.group(1)
    if not vid:
        return _fail(site, "无法从链接识别好看视频 vid")
    http = ctx.http(referer="https://haokan.baidu.com/", cookie=ctx.cookie)
    # 实测：没有百度系 Cookie（BAIDUID）时页面只返回通用空壳，先访问一次百度首页拿 Cookie
    if "BAIDUID=" not in (ctx.cookie or "") + http.cookie_string():
        try:
            http.get_text("https://www.baidu.com/", max_bytes=60_000)
        except Exception:
            pass
    st, _f, html = http.get_text("https://haokan.baidu.com/v?vid=%s" % urllib.parse.quote(vid, safe=""))
    html = html or ""
    streams = []
    title = ""
    author = ""
    state = json_after_marker(html, "__PRELOADED_STATE__")
    encrypted = False
    if isinstance(state, dict):
        vm = state.get("curVideoMeta")
        if isinstance(vm, dict) and vm:
            title = str(vm.get("title") or "")
            author = str(vm.get("author") or vm.get("source") or "")
            durl = vm.get("playurl") or vm.get("playUrl") or ""
            if isinstance(durl, dict):
                durl = durl.get("url") or ""
            s = _mk_stream(durl, quality=vm.get("clarity") or "高清", height=0, ext=".mp4",
                           referer="https://haokan.baidu.com/", origin="https://haokan.baidu.com")
            if s:
                s["quality"] = str(vm.get("clarity") or "高清")
                streams.append(s)
            for item in (vm.get("clarityUrl") or []):
                if not isinstance(item, dict):
                    continue
                u = item.get("url") or ""
                if isinstance(u, list):
                    u = u[0] if u else ""
                label = str(item.get("title") or item.get("clarity") or "")
                s2 = _mk_stream(u, quality=label, height=_height_of(label), ext=".mp4",
                                referer="https://haokan.baidu.com/", origin="https://haokan.baidu.com")
                if s2:
                    streams.append(s2)
        elif state.get("encrptedVideoMeta"):
            encrypted = True
    # lux haokan 方案兜底：旧版 <video class="video" src="..."> 或新版 JSON 里的 "playurl"
    if not streams:
        for pat, qlabel in (
                (r'<video[^>]+class="[^"]*video[^"]*"[^>]+src="?([^"\s>]+)', ""),
                (r'<video[^>]+src="?([^"\s>]+)', ""),
                (r'"playurl"\s*:\s*"(https?:.+?)"', "默认画质"),
                (r'<meta[^>]+property="og:video"[^>]+content="([^"]+)"', "默认画质")):
            for m in re.finditer(pat, html):
                s = _mk_stream(_unescape_js_url(m.group(1)), quality=qlabel, ext="",
                               referer="https://haokan.baidu.com/", origin="https://haokan.baidu.com")
                if s:
                    streams.append(s)
                if len(streams) >= 8:
                    break
    if not title:
        m = re.search(r'property="og:title"\s+content="([^"]+)"', html)
        if m:
            title = m.group(1).strip()
    if not title:
        m = re.search(r"<title>([^<]+)</title>", html, re.I)
        if m:
            title = m.group(1).strip()
    streams = _sort_streams(streams)
    if not streams:
        if encrypted:
            return _fail(site, "页面已改为加密视频信息（encrptedVideoMeta），交由 yt-dlp 处理")
        if isinstance(state, dict) and isinstance(state.get("curVideoMeta"), dict):
            return _fail(site, "curVideoMeta 里没有播放地址")
        return _fail(site, "页面未找到可解析的视频地址（页面结构可能已改版）")
    return _ok(site, title=title or ("好看视频_" + vid), author=author, vid=vid, streams=streams,
               extra={"engine": "native"})


# ======================================================================
# 2. 抖音视频（DTDA 签名详情接口 + 分享页兜底，统一到 site_extractors）
# ======================================================================
def _ex_douyin(url, ctx):
    site = "douyin"
    import douyin_share as _ds
    import douyin_web as _dw
    aid = ""
    try:
        aid = str(_ds.douyin_aweme_id(url) or "")
    except Exception:
        aid = ""
    if not aid:
        m = re.search(r"(\d{15,25})", str(url or ""))
        if m:
            aid = m.group(1)
    if not aid:
        return _fail(site, "无法从链接识别抖音视频 ID")
    res = _dw.extract_video_result(aid, cookie=ctx.cookie, proxy=ctx.proxy_for(),
                                   timeout=ctx.timeout, log=ctx.log)
    if res.get("ok"):
        streams = []
        for s in (res.get("streams") or []):
            st = _mk_stream(s.get("url"), quality=s.get("quality") or "", height=s.get("height") or 0,
                            ext=s.get("ext") or ".mp4", size=s.get("size") or 0,
                            backup=s.get("backup") or [], referer=s.get("referer") or "https://www.douyin.com/",
                            origin=s.get("origin") or "https://www.douyin.com")
            if st:
                streams.append(st)
        return _ok(site, title=res.get("title") or "", author=res.get("author") or "", vid=aid,
                   streams=streams, extra={"engine": res.get("engine") or "douyin_web_abogus"})
    if not res.get("skipped"):
        ctx.log("抖音签名详情接口未命中：%s，改用分享页解析" % (res.get("error") or "未知"))
    try:
        item = _ds._douyin_share_item(aid, ctx.log, proxy=ctx.proxy_for())
        engine = "douyin_share"
    except Exception as e:
        return _fail(site, "抖音详情接口与分享页均未命中：%s" % str(e)[:100])
    streams = []
    for s in _dw._video_streams(item):
        st = _mk_stream(s.get("url"), quality=s.get("quality") or "", height=s.get("height") or 0,
                        ext=s.get("ext") or ".mp4", size=s.get("size") or 0,
                        backup=s.get("backup") or [], referer=s.get("referer") or "https://www.douyin.com/",
                        origin=s.get("origin") or "https://www.douyin.com")
        if st:
            streams.append(st)
    if not streams:
        return _fail(site, "分享页里没有视频地址（可能是图文作品）")
    author = item.get("author") if isinstance(item.get("author"), dict) else {}
    desc = str(item.get("desc") or "抖音视频").strip()
    return _ok(site, title=desc, author=str(author.get("nickname") or ""), vid=aid,
               streams=streams, extra={"engine": engine})


# ======================================================================
# 3. 抖音直播（DTDA web-enter 接口 + ABogus；失败回退页面内嵌 stream_url）
# ======================================================================
def _douyin_live_title(text):
    """抖音直播页为 RSC 流式数据，昵称/标题可能以 JSON 片段出现；找不到就留空由调用方取名。"""
    for pat in (r'"nickname"\s*:\s*"([^"$\\]{1,40})"', r'"roomName"\s*:\s*"([^"$\\]{1,60})"'):
        for m in re.finditer(pat, text):
            v = m.group(1).strip()
            if v and v not in ("$undefined",):
                return v
    return ""


def _douyin_live_page(rid, ctx):
    """页面内嵌数据兜底（v4.1 方案保留，接口风控时仍可用）。"""
    site = "douyin"
    page = "https://live.douyin.com/%s" % rid
    http = ctx.http(referer="https://live.douyin.com/", cookie=ctx.cookie)
    st, final, html = http.get_text(page, max_bytes=2_500_000)
    text = (html or "").replace('\\"', '"').replace("\\u0026", "&").replace("\\/", "/")
    su = None
    idx = text.find('"stream_url":')
    _tries = 0
    while idx >= 0 and _tries < 4 and not isinstance(su, dict):
        _tries += 1
        j0 = text.find("{", idx, idx + 80)
        if j0 >= 0:
            blk = _json_block_at(text, j0)
            if blk:
                _cand = _json_or_none(blk)
                if isinstance(_cand, dict):
                    su = _cand
                    break
        idx = text.find('"stream_url":', idx + 1)
    if not isinstance(su, dict):
        if "直播已结束" in (html or "") or "已下播" in (html or "") or "not live" in (html or "").lower():
            return _fail(site, "主播当前未开播")
        return _fail(site, "直播页未找到 stream_url（可能未开播或页面结构变化）")
    order = ["ORIGIN", "FULL_HD1", "HD1", "SD1", "SD2", "SD3", "LD1"]
    hls_map = su.get("hls_pull_url_map") or {}
    hls_urls = []
    for k in order:
        u = hls_map.get(k) if isinstance(hls_map, dict) else None
        if u:
            hls_urls.append((k, _unescape_js_url(u)))
    if isinstance(hls_map, dict):
        for k, u in hls_map.items():
            if k not in order and u:
                hls_urls.append((str(k), _unescape_js_url(u)))
    if su.get("hls_pull_url"):
        hls_urls.append(("DEFAULT", _unescape_js_url(su.get("hls_pull_url"))))
    flv_map = su.get("flv_pull_url") or {}
    flv_urls = []
    if isinstance(flv_map, dict):
        for k in order:
            if flv_map.get(k):
                flv_urls.append((k, _unescape_js_url(flv_map[k])))
    seen = set()
    hls = []
    for k, u in hls_urls:
        if u and u not in seen:
            seen.add(u)
            hls.append(u)
    flv = []
    for k, u in flv_urls:
        if u and u not in seen:
            seen.add(u)
            flv.append(u)
    if not hls and not flv:
        return _fail(site, "stream_url 为空（主播未开播）")
    title = _douyin_live_title(text) or ("抖音直播_" + rid)
    return {"ok": True, "site": site, "live": True, "id": rid, "title": title, "author": "",
            "hls": hls, "flv": flv, "entries": [],
            "headers": {"referer": "https://live.douyin.com/", "user_agent": _DESKTOP_UA},
            "engine": "douyin_live_page"}


def _live_douyin(url, ctx):
    site = "douyin"
    p = urllib.parse.urlsplit(url)
    host = (p.hostname or "").lower()
    m = re.search(r"/(\d{1,20})(?=/|$)", p.path or "")
    rid = m.group(1) if m else ""
    if not rid:
        q = urllib.parse.parse_qs(p.query or "")
        for k in ("web_rid", "room_id", "rid"):
            for v in q.get(k, []):
                if v.isdigit():
                    rid = v
                    break
            if rid:
                break
    if not rid or not (host == "live.douyin.com" or host.endswith(".douyin.com")):
        return _fail(site, "无法识别抖音直播间号")
    try:
        import douyin_web as _dw
        res = _dw.extract_live(rid, cookie=ctx.cookie, proxy=ctx.proxy_for(),
                               timeout=ctx.timeout, log=ctx.log)
    except Exception as e:
        res = {"ok": False, "error": "抖音直播接口异常：" + type(e).__name__}
    if isinstance(res, dict) and res.get("ok"):
        return res
    if isinstance(res, dict) and res.get("offline"):
        return _fail(site, res.get("error") or "主播当前未开播")
    ctx.log("抖音直播接口未命中：%s，改用页面内嵌数据兜底" % ((res or {}).get("error") or "未知"))
    return _douyin_live_page(rid, ctx)


# ======================================================================
# 4. 虎牙直播（DouyinLiveRecorder 方案：mp.huya.com profileRoom 接口）
# ======================================================================
def _live_huya(url, ctx):
    site = "huya"
    p = urllib.parse.urlsplit(url)
    rid = ""
    m = re.search(r"/(?:room/)?(\d{2,12})/?$", p.path or "")
    if m:
        rid = m.group(1)
    if not rid:
        q = urllib.parse.parse_qs(p.query or "")
        for v in q.get("roomid", []) + q.get("rid", []):
            if v.isdigit():
                rid = v
                break
    if not rid:
        return _fail(site, "无法识别虎牙直播间号")
    api = "https://mp.huya.com/cache.php?m=Live&do=profileRoom&roomid=%s" % rid
    http = ctx.http(referer="https://www.huya.com/%s" % rid, mobile=True, cookie=ctx.cookie)
    st, _f, j = http.get_json(api)
    if not isinstance(j, dict) or j.get("status") != 200:
        return _fail(site, "profileRoom 返回异常")
    d = j.get("data") if isinstance(j.get("data"), dict) else {}
    live_status = str(d.get("liveStatus") or "")
    ld = d.get("liveData") if isinstance(d.get("liveData"), dict) else {}
    title = str(ld.get("introduction") or ld.get("roomName") or ("虎牙直播_" + rid))
    author = str(ld.get("nick") or "")
    if live_status in ("OFF", "REPLAY"):
        return _fail(site, "主播当前未开播（%s）" % live_status)

    def _lines(kind):
        ml = ((d.get("stream") or {}).get(kind) or {}).get("multiLine") or []
        arr = []
        for it in ml:
            if isinstance(it, dict) and it.get("url"):
                try:
                    pr = int(float(it.get("webPriorityRate") or 0))
                except Exception:
                    pr = 0
                arr.append((pr, str(it.get("url"))))
        arr.sort(key=lambda x: -x[0])
        return [u for _r, u in arr]

    hls = _lines("hls")
    flv = _lines("flv")
    if not hls and not flv:
        return _fail(site, "profileRoom 未返回直播流地址（未开播或需要登录）")
    return {"ok": True, "site": site, "live": True, "id": rid, "title": title, "author": author,
            "hls": hls, "flv": flv, "entries": [],
            "headers": {"referer": "https://www.huya.com/%s" % rid, "user_agent": _DESKTOP_UA},
            "engine": "native"}


# ======================================================================
# 5. 快手（lux kuaishou：先领 Cookie 再请求 + photoUrl，另叠加页面状态多流解析）
# ======================================================================
def _ex_kuaishou(url, ctx):
    site = "kuaishou"
    p = urllib.parse.urlsplit(url)
    vid = ""
    m = re.search(r"/(?:short-video|photo)/([A-Za-z0-9_-]{6,})", p.path or "")
    if m:
        vid = m.group(1)
    if not vid:
        # 快手分享短链常见落地页 /fw/photo/<id> 或 /f/<id>
        m = re.search(r"/(?:fw/photo|f)/([A-Za-z0-9_-]{6,})", p.path or "")
        if m:
            vid = m.group(1)
    if not vid:
        q = urllib.parse.parse_qs(p.query or "")
        for v in q.get("photoId", []) + q.get("vid", []):
            if v:
                vid = v
                break
    http = ctx.http(referer="https://www.kuaishou.com/", cookie=ctx.cookie)
    htmls = []
    if not vid:
        # 短链（v.kuaishou.com/xxx 等）：跟随跳转，拿到真实作品页地址 / 首屏 HTML
        try:
            st, final, html0 = http.get_text(url, max_bytes=2_500_000)
            if html0:
                htmls.append(html0)
            m = re.search(r"/(?:short-video|photo|fw/photo|f)/([A-Za-z0-9_-]{6,})",
                          urllib.parse.urlsplit(final or "").path or "")
            if m:
                vid = m.group(1)
        except Exception:
            pass
    if not vid:
        return _fail(site, "无法从链接识别快手作品 ID")
    pages = ["https://www.kuaishou.com/short-video/%s" % vid,
             "https://v.m.chenzhongtech.com/fw/photo/%s" % vid]
    # lux 方案第一步：先访问一次让服务端下发 did 等 Cookie（_Http 的 CookieJar 自动带入后续请求）
    try:
        _st, _final, first_html = http.get_text(pages[0], max_bytes=2_500_000)
        if first_html:
            htmls.insert(0, first_html)
    except Exception:
        pass
    for page in pages:
        try:
            st, _f, html = http.get_text(page, max_bytes=2_500_000)
        except Exception:
            continue
        if html and st < 400:
            htmls.append(html)
    streams = []
    title = ""
    author = ""
    seen_html = set()
    for html in htmls:
        h = html or ""
        if h in seen_html:
            continue
        seen_html.add(h)
        # 1) 页面 JSON 状态（__APOLLO_STATE__ / __NEXT_DATA__ / __INITIAL_STATE__）
        for marker in ("__APOLLO_STATE__", "__NEXT_DATA__", "window.__INITIAL_STATE__"):
            if marker not in h:
                continue
            state = json_after_marker(h, marker)
            if not isinstance(state, (dict, list)):
                continue
            for path, val in _walk(state):
                if isinstance(val, str):
                    cand = ""
                    if (".mp4" in val or ".m3u8" in val) and val.startswith("http"):
                        cand = val
                    elif re.fullmatch(r"https?%3A%2F%2F.+", val):
                        cand = urllib.parse.unquote(val)
                    if cand:
                        s = _mk_stream(cand, quality="", ext="", referer="https://www.kuaishou.com/",
                                       origin="https://www.kuaishou.com")
                        if s:
                            streams.append(s)
                    if len(streams) >= 12:
                        break
                    if not title and "/caption" in path and val.strip():
                        title = val.strip()[:120]
                    if not author and "/userName" in path and val.strip() and len(val) < 40:
                        author = val.strip()
            if streams:
                break
        # 2) lux kuaishou 的核心正则："photoUrl":"..."
        for m in re.finditer(r'"photoUrl"\s*:\s*"([^"]+)"', h):
            s = _mk_stream(_unescape_js_url(m.group(1)), quality="", ext="",
                           referer="https://www.kuaishou.com/", origin="https://www.kuaishou.com")
            if s:
                streams.append(s)
            if len(streams) >= 12:
                break
        # 3) <video src> / og:video / og:title / <title>
        for pat in (r'<video[^>]+src=["\']([^"\']+)["\']',
                    r'<meta[^>]+property="og:video"[^>]+content="([^"]+)"'):
            for m in re.finditer(pat, h):
                s = _mk_stream(_unescape_js_url(m.group(1)), quality="", ext="",
                               referer="https://www.kuaishou.com/", origin="https://www.kuaishou.com")
                if s:
                    streams.append(s)
        # 4) 兜底：直接正则找页面里带签名参数的视频地址
        for m in re.finditer(r'https?:\\?/\\?/(?:[^"\'\\\s]|\\/)+?\.(?:mp4|m3u8)(?:[^"\'\\\s]|\\/)*', h):
            s = _mk_stream(_unescape_js_url(m.group(0)), quality="", ext="",
                           referer="https://www.kuaishou.com/", origin="https://www.kuaishou.com")
            if s:
                streams.append(s)
            if len(streams) >= 12:
                break
        if not title:
            m = re.search(r'property="og:title"[^>]+content="([^"]+)"', h)
            if m:
                title = m.group(1).strip()
        if not title:
            m = re.search(r"<title>([^<]+)</title>", h, re.I)
            if m:
                title = m.group(1).strip()
        if len(streams) >= 4:
            break
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "快手页面未解析到播放地址（可能需要登录 Cookie）")
    return _ok(site, title=title or ("快手_" + vid), author=author, vid=vid, streams=streams,
               extra={"engine": "native"})


# ======================================================================
# 引擎调度：哪些站点走原生、哪些交给 yt-dlp 上游提取器
# ======================================================================
_VIDEO_HANDLERS = {
    "douyin": _ex_douyin,
    "haokan": _ex_haokan,
    "kuaishou": _ex_kuaishou,
}

_LIVE_HANDLERS = {
    "huya": _live_huya,
    "douyin": _live_douyin,
}

if _overseas is not None:
    _VIDEO_HANDLERS.update(getattr(_overseas, "VIDEO_HANDLERS", {}))
    _LIVE_HANDLERS.update(getattr(_overseas, "LIVE_HANDLERS", {}))

if _extra is not None:
    # v4.4.0：lux 剩余全部提取器 + DLR 剩余全部直播平台（含已有站点的二级兜底/直播增强）
    for _esid, _emeta in getattr(_extra, "ADAPTER_INFO", {}).items():
        if _esid in NATIVE_ADAPTER_INFO:
            NATIVE_ADAPTER_INFO[_esid].update(dict(_emeta))
        else:
            NATIVE_ADAPTER_INFO[_esid] = dict(_emeta)
    _VIDEO_HANDLERS.update(getattr(_extra, "VIDEO_HANDLERS", {}))
    _LIVE_HANDLERS.update(getattr(_extra, "LIVE_HANDLERS", {}))


def _norm_site_id(site_id):
    sid = str(site_id or "").strip()
    if not sid:
        return ""
    if sid in NATIVE_ADAPTER_INFO:
        return sid
    if _sr is not None:
        try:
            # 注册表里的所有站点（即使没有专属原生适配器）也应识别为规范 site_id，
            # 否则通用页面兜底/站点过滤在显式传入 sohu、cctv 等 id 时会失效。
            if _sr.site_by_id(sid):
                return sid
            got = _sr.site_id_from_label(sid)
            if got:
                return got
        except Exception:
            pass
    return ""


def engine_for(site_id="", kind="video"):
    """该站点在指定类型下最终选用的引擎："yt-dlp" / "native" / ""（未登记）。"""
    sid = _norm_site_id(site_id)
    if not sid:
        return ""
    info = NATIVE_ADAPTER_INFO.get(sid) or {}
    if str(kind) == "live":
        return str(info.get("live_engine") or "")
    return str(info.get("engine") or "")


def uses_native(site_id="", kind="video"):
    """True 表示该站点/类型应由本模块原生适配器执行（yt-dlp 未覆盖或更弱）。"""
    return engine_for(site_id, kind) == "native"


def supported_ids():
    return sorted(NATIVE_ADAPTER_INFO)


def native_video_ids():
    return sorted(sid for sid in NATIVE_ADAPTER_INFO if engine_for(sid, "video") == "native")


def native_live_ids():
    return sorted(sid for sid in NATIVE_ADAPTER_INFO if engine_for(sid, "live") == "native")


def fallback_engine_for(site_id="", kind="video"):
    """该站点主引擎失败后是否有二级原生兜底（v4.3.0 海外站点）。"""
    sid = _norm_site_id(site_id)
    if not sid:
        return ""
    info = NATIVE_ADAPTER_INFO.get(sid) or {}
    if str(kind) == "live":
        return "native" if info.get("live_fallback") else ""
    return str(info.get("fallback_engine") or "")


def uses_fallback(site_id="", kind="video"):
    """主引擎不是 native，但另有 native 二级兜底。"""
    return (engine_for(site_id, kind) != "native"
            and fallback_engine_for(site_id, kind) == "native")


def fallback_video_ids():
    return sorted(sid for sid in NATIVE_ADAPTER_INFO if uses_fallback(sid, "video"))


def fallback_live_ids():
    return sorted(sid for sid in NATIVE_ADAPTER_INFO if uses_fallback(sid, "live"))


def has_fallback_extractor(site_id="", kind="video"):
    """是否存在可执行的原生兜底提取器（含所有可用注册站点的通用页面兜底）。

    v4.5.0：通用页面兜底（JSON-LD / 内嵌 JSON / og:video / video 标签 / 媒体直链）不再只限
    海外站点；国内没有专属解析器的页面型/嗅探型站点在主引擎失败后也可尝试一次通用解析。
    纯直播站点（如 Bigo/PandaTV）不伪造视频兜底能力；已停运站点不参与。
    """
    sid = _norm_site_id(site_id)
    if not sid:
        return False
    if _sr is not None:
        try:
            if _sr.is_site_offline(sid):
                return False
        except Exception:
            pass
    if str(kind) == "live":
        return bool(uses_fallback(sid, "live") and sid in _LIVE_HANDLERS)
    if sid in _VIDEO_HANDLERS:
        return True
    if _sr is not None:
        try:
            _site = _sr.site_by_id(sid)
            _info = (_sr.native_adapter_map() or {}).get(sid) or {}
            if _site and str(_info.get("kind") or "") == "live" and not _info.get("video"):
                return False
        except Exception:
            pass
    if uses_fallback(sid, "video"):
        return True
    if _sr is not None:
        try:
            if _sr.site_by_id(sid) and not _sr.is_site_offline(sid):
                return True
        except Exception:
            pass
    return False


_DOMESTIC_URL_SUFFIXES = (
    "bilibili.com", "b23.tv", "bilivideo.com", "bilivideo.cn", "hdslb.com",
    "douyin.com", "iesdouyin.com", "douyinvod.com", "douyincdn.com",
    "baidu.com", "bdstatic.com", "qq.com", "gtimg.com", "iqiyi.com", "iqiyipic.com",
    "youku.com", "mgtv.com", "weibo.com", "weibocdn.com", "xiaohongshu.com", "xhscdn.com",
    "kuaishou.com", "yximgs.com", "gifshow.com", "ixigua.com", "bytedance.com", "pstatp.com",
    "acfun.cn", "zhihu.com", "163.com", "sohu.com", "cctv.com", "79.com", "douyu.com",
    "huya.com", "miguvideo.com", "mgtv.com", "cntv.cn", "people.cn", "xinhuanet.com",
    "chinadaily.com.cn", "thepaper.cn", "pearvideo.com", "meipai.com", "pipix.com",
    "toutiao.com", "douban.com", "ifeng.com", "letv.com", "pptv.com", "1905.com",
    "yy.com", "yy.com.cn", "huajiao.com", "inke.cn", "kugou.com", "taobao.com", "tb.cn",
    "jd.com", "3.cn", "6.cn", "hupu.com", "ximalaya.com", "tangdou.com", "miaopai.com",
    "bcy.net", "xinpianchang.com", "yinyuetai.com", "time.geekbang.org", "geekbang.org",
    "lailianjie.com", "imkktv.com", "tlclw.com", "7u66.com", "ybw1666.com", "haixiutv.com",
    "lehaitv.com", "vvxqiu.com", "wasaixiu.com", "weimipopo.com", "catshow168.com",
    "blued.cn", "qiandurebo.com", "missevan.com", "missevan.cn", "lives.jd.com",
    "look.163.com", "cc.163.com", "live.baidu.com",
)


def is_overseas_url(url):
    """用于是否启用「海外站点通用兜底」：本地/内网/国内站点返回 False，其余海外域名返回 True。"""
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        host = (p.hostname or "").lower().rstrip(".")
    except Exception:
        return False
    if not host or host in ("localhost", "::1") or host.startswith("127."):
        return False
    try:
        import ipaddress
        ip = ipaddress.ip_address(host)
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified):
            return False
    except ValueError:
        if "." not in host:
            return False
        if host.endswith((".local", ".lan", ".internal", ".localhost", ".home.arpa")):
            return False
    sid = detect_site(url)
    if sid:
        if _sr is not None and hasattr(_sr, "is_overseas_site"):
            return bool(_sr.is_overseas_site(sid))
        return sid in _OVERSEAS
    if host.endswith(".cn") or any(host == d or host.endswith("." + d) for d in _DOMESTIC_URL_SUFFIXES):
        return False
    if _sr is not None:
        try:
            for _cat in getattr(_sr, "CATEGORIES", []):
                for _site in _cat.get("sites", []):
                    _sid_cat = str(_site.get("id") or "")
                    if hasattr(_sr, "is_overseas_site") and _sr.is_overseas_site(_sid_cat):
                        continue
                    for _d in _site.get("domains", []):
                        if host == _d or host.endswith("." + _d):
                            return False
        except Exception:
            pass
    return True


def has_extractor(site_id=""):
    """该站点是否有提取适配（含由 yt-dlp 完整提取器覆盖的站点）。"""
    sid = _norm_site_id(site_id)
    if sid in NATIVE_ADAPTER_INFO:
        return True
    return sid in _VIDEO_HANDLERS or sid in _LIVE_HANDLERS


def has_live_extractor(site_id=""):
    return _norm_site_id(site_id) in _LIVE_HANDLERS


def adapter_info():
    out = []
    for sid in supported_ids():
        info = dict(NATIVE_ADAPTER_INFO.get(sid) or {})
        info["site_id"] = sid
        info["engine"] = engine_for(sid, "video")
        info["live_engine"] = engine_for(sid, "live")
        info["video"] = bool(info.get("engine"))
        info["live"] = bool(info.get("live_engine")) or sid in _LIVE_HANDLERS
        out.append(info)
    return out


def detect_site(url):
    """按 URL 推断 site_registry 的站点 id（live.douyin.com 归 douyin，huya 房间页归 huya）。"""
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        host = (p.hostname or "").lower().rstrip(".")
        path = p.path or "/"
    except Exception:
        return ""
    if not host:
        return ""
    if host == "live.douyin.com" or host.endswith(".live.douyin.com"):
        return "douyin"
    # TikTok 短链（vm./vt.tiktok.com）与 embed 页不在站点注册表的视频页 path 规则内
    if host.endswith(".tiktok.com") or host == "tiktok.com":
        if host.startswith(("vm.", "vt.", "m.")) or "/embed/" in path:
            return "tiktok"
    if _sr is not None:
        try:
            site = _sr.match_site(host, path)
            if site:
                return str(site.get("id") or "")
        except Exception:
            pass
    return ""


def is_live_url(url, site_id="", live_hint=False):
    """判断是否明确是直播链接（直播页/直播房间）。live_hint=True 时对 YouTube/TikTok
    等需要网络确认的页面也允许进入原生直播探测（失败会回退 yt-dlp）。"""
    sid = _norm_site_id(site_id) or detect_site(url)
    if sid not in _LIVE_HANDLERS:
        return False
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        host = (p.hostname or "").lower()
        path = (p.path or "").lower()
    except Exception:
        return False
    if sid == "douyin":
        return host == "live.douyin.com" or host.endswith(".live.douyin.com") or "/live" in path
    if sid == "huya":
        return bool(re.search(r"/(?:room/)?\d{2,12}/?$", path)) or "/live" in path
    if sid == "youtube":
        return ("/live/" in path or "/live" == path.rstrip("/")
                or bool(live_hint) and ("/watch" in path or "/shorts/" in path))
    if sid == "twitch":
        if not (host == "twitch.tv" or host.endswith(".twitch.tv")):
            return False
        seg = path.strip("/").split("/")[0] if path.strip("/") else ""
        reserved = {"directory", "downloads", "pricing", "turbo", "login", "signup",
                    "settings", "search", "prime", "wallet", "inventory", "friends",
                    "messages", "subscriptions", "team", "jobs", "brand", "creators",
                    "legal", "privacy", "terms", "store", "blog", "support", "videos",
                    "clips", "vod", "podcast", "video"}
        return bool(re.fullmatch(r"[a-z0-9_]{3,30}", seg or "")) and seg not in reserved
    if sid == "tiktok":
        if not (host == "tiktok.com" or host.endswith(".tiktok.com")):
            return False
        return "/live" in path or bool(live_hint and ("/video/" in path or "/@/" in path or path.startswith("/@")))
    if sid == "soop":
        if not any(host == d or host.endswith("." + d) for d in
                   ("sooplive.co.kr", "sooplive.com", "afreecatv.com")):
            return False
        if "/video/" in path or "/vod/" in path or "/clip/" in path:
            return False
        return bool(path.strip("/")) or bool(live_hint)
    if sid == "chzzk":
        return host.endswith("chzzk.naver.com") and path.startswith("/live/")
    if sid == "twitcasting":
        return (host == "twitcasting.tv" or host.endswith(".twitcasting.tv")) and \
            bool(re.fullmatch(r"/[A-Za-z0-9_]{2,}/?", path)) and "/movie/" not in path
    if sid == "showroom":
        return (host == "showroom-live.com" or host.endswith(".showroom-live.com")) and (
            path.startswith("/r/") or "/room/profile" in path)
    if sid == "17live":
        return host == "17.live" or host.endswith(".17.live")
    if sid == "langlive":
        return host == "lang.live" or host.endswith(".lang.live")
    if sid == "picarto":
        return ((host == "picarto.tv" or host.endswith(".picarto.tv"))
                and "/video/" not in path and bool(path.strip("/")))
    if sid == "shopee_live":
        if "shopee." not in host:
            return False
        return any(k in path for k in ("/share", "/live", "/session", "/product")) or "/uid" in path
    # ---- v4.4.0：剩余 DLR 直播平台（站点属性为直播的站点直接认定为直播） ----
    live_only = {
        "bigo", "pandatv", "winktv", "flextv", "popkontv", "liveme", "faceit",
        "blued", "qiandurebo", "maoerfm", "looklive", "huajiao", "liuxing",
        "changliao", "yingke", "yinbo", "haixiu", "vvxqiu", "pplive", "sixroom",
        "taobao", "jd", "baidu_live", "lianjie", "laixiu",
    }
    if sid in live_only:
        _sp = urllib.parse.urlsplit(str(url or ""))
        return bool(path.strip("/") or _sp.query or _sp.fragment)
    if sid == "kugou":
        # kugou.com 也是音乐站点：只有繁星/直播子域或 /live/ 路径才视为直播，避免把普通歌曲页当直播。
        return (host.startswith(("fanxing.", "fanxing2.", "live."))
                or "/live/" in path or path.rstrip("/") == "/live")
    if sid == "yy":
        seg = path.strip("/").split("/")[0] if path.strip("/") else ""
        return bool(seg and not seg.startswith(("static", "download", "login", "help", "about", "channel", "ent", "category", "search", "index")))
    if sid == "douyu":
        if "/show/" in path or "/video/" in path or "/vod/" in path:
            return False
        return bool(re.search(r"/(?:room/)?\d{2,}", path))
    if sid == "bilibili":
        return host == "live.bilibili.com" or host.endswith(".live.bilibili.com") or path.startswith("/live/")
    if sid == "xiaohongshu":
        return host.startswith("live.") or "/livestream" in path or "/live" in path or (host == "xhslink.com" and bool(live_hint))
    if sid == "weibo":
        return (host.startswith("live.") or "/l/wblive" in path or "/live/" in path
                or "live_id=" in str(urllib.parse.urlsplit(str(url or "")).query or ""))
    if sid == "acfun":
        return host.startswith("live.") or "/live/" in path
    if sid == "zhihu":
        return host.startswith("live.") or "/theater/" in path or "/people/" in path
    if sid == "migu":
        return ("/live/" in path or "/p/live" in path or "/channel/" in path or "/match/" in path
                or "liveid=" in str(urllib.parse.urlsplit(str(url or "")).query or "").lower())
    if sid == "netease":
        return host == "cc.163.com" or host.endswith(".cc.163.com") or "/live/" in path
    if sid == "kuaishou":
        return host.startswith("live.") or path.startswith("/u/")
    return False


def _make_ctx(site_id, cookie, headers, proxy, timeout, log):
    return _Ctx(site_id=site_id, cookie=cookie, headers=headers, proxy=proxy, timeout=timeout, log=log)


def extract(url, site_id="", headers=None, cookie="", log=None, timeout=10.0, proxy=""):
    """原生视频提取。返回 {"ok": bool, ...}；任何失败/不支持都返回 ok=False，绝不抛异常。

    注意：由 yt-dlp 上游提取器覆盖的站点直接返回 ok=False（engine=yt-dlp），
    调用方应让 yt-dlp 完整链路处理，避免降级。
    """
    sid = ""
    try:
        url = str(url or "").strip()
        sid = _norm_site_id(site_id) or detect_site(url)
        if not url or not sid:
            return _fail(sid, "不支持的链接")
        if is_live_url(url, sid):
            lres = extract_live(url, site_id=sid, headers=headers, cookie=cookie, log=log,
                                timeout=timeout, proxy=proxy)
            if lres.get("ok"):
                return _fail(sid, "这是直播链接，请使用直播录制")
            return lres
        if sid not in NATIVE_ADAPTER_INFO:
            return _fail(sid, "该站点没有原生适配器")
        if engine_for(sid, "video") != "native":
            res = _fail(sid, "该站点由 yt-dlp 上游提取器完整处理，不走简化原生提取")
            res["engine"] = engine_for(sid, "video")
            return res
        handler = _VIDEO_HANDLERS.get(sid)
        if handler is None:
            return _fail(sid, "该站点没有原生适配器")
        ctx = _make_ctx(sid, cookie, headers, proxy, timeout, log)
        res = handler(url, ctx)
        if not isinstance(res, dict):
            return _fail(sid, "适配器返回异常")
        res.setdefault("site", sid)
        if res.get("ok"):
            res.setdefault("engine", "native")
        return res
    except Exception as e:
        return _fail(sid or _norm_site_id(site_id), "原生适配异常：" + _safe_err_text(e))


def extract_fallback(url, site_id="", headers=None, cookie="", log=None, timeout=10.0, proxy=""):
    """v4.3.0：海外站点主引擎（yt-dlp）失败后的原生兜底提取。

    对注册表里的海外站点，有专属原生解析器就调用专属解析；没有专属解析器的走通用页面
    兜底（JSON-LD / og:video / video / 媒体直链）。永远返回 dict（ok=False 不抛异常）。
    """
    sid = ""
    try:
        url = str(url or "").strip()
        sid = _norm_site_id(site_id) or detect_site(url)
        if not url:
            return _fail(sid, "不支持的链接")
        if is_live_url(url, sid):
            if sid and (has_fallback_extractor(sid, "live") or uses_native(sid, "live")):
                res = extract_live(url, site_id=sid, headers=headers, cookie=cookie,
                                   log=log, timeout=timeout, proxy=proxy)
                if isinstance(res, dict) and res.get("ok"):
                    res["fallback"] = True
                return res
            return _fail(sid, "该直播链接没有原生直播兜底")
        use_site = sid
        generic_handler = (getattr(_overseas, "_ex_generic_page", None)
                           if _overseas is not None else None)
        if sid and (has_fallback_extractor(sid, "video") or uses_native(sid, "video")):
            handler = _VIDEO_HANDLERS.get(sid)
            if handler is None:
                if _overseas is None or uses_native(sid, "video"):
                    return _fail(sid, "该站点没有原生兜底解析器")
                # v4.5.0：国内/海外所有非纯直播注册站点都允许通用页面兜底
                _info = ((_sr.native_adapter_map() or {}).get(sid) or {}) if _sr else {}
                if str(_info.get("kind") or "") == "live" and not _info.get("video"):
                    return _fail(sid, "该站点是纯直播站点，没有视频兜底解析器")
                handler = generic_handler
            if handler is None:
                return _fail(sid, "该站点没有原生兜底解析器")
            ctx = _make_ctx(sid, cookie, headers, proxy, timeout, log)
        elif not sid and is_overseas_url(url):
            if _overseas is None:
                return _fail("overseas", "缺少海外站点兜底模块")
            handler = generic_handler
            if handler is None:
                return _fail("overseas", "缺少通用海外页面兜底")
            use_site = "overseas"
            ctx = _make_ctx(use_site, cookie, headers, proxy, timeout, log)
        else:
            return _fail(sid, "该站点没有原生兜底解析器")
        used_generic = bool(generic_handler is not None and handler is generic_handler)
        if used_generic:
            res = handler(url, ctx, site=use_site or "overseas")
        else:
            res = handler(url, ctx)
        if not isinstance(res, dict):
            return _fail(use_site or sid, "原生兜底返回异常")
        res.setdefault("site", use_site or sid)
        if res.get("ok"):
            res["fallback"] = True
            res.setdefault("engine", "native")
            return res
        # v4.5.0：专属原生解析器失败时，再用通用页面解析兜一次（站点改版/接口风控时
        # 页面里仍可能有 JSON-LD / 内嵌 JSON / video 标签 / 媒体直链），不放弃任何可用线索。
        if not used_generic and generic_handler is not None:
            try:
                _gres = generic_handler(url, ctx, site=use_site or sid or "overseas")
            except Exception:
                _gres = None
            if isinstance(_gres, dict) and _gres.get("ok"):
                _gres.setdefault("site", use_site or sid)
                _gres["fallback"] = True
                _gres.setdefault("engine", "native")
                _gres["fallback_note"] = "专用解析未命中，已通过通用页面解析兜底"
                return _gres
            if isinstance(_gres, dict) and _gres.get("error"):
                try:
                    res["error"] = ("%s；通用页面解析：%s" % (
                        str(res.get("error") or "专用解析未命中"),
                        str(_gres.get("error") or "")[:120]))
                except Exception:
                    pass
        return res
    except Exception as e:
        return _fail(sid or _norm_site_id(site_id), "原生兜底异常：" + _safe_err_text(e))


def extract_live(url, site_id="", headers=None, cookie="", log=None, timeout=10.0, proxy=""):
    """原生直播提取。返回 {"ok": True, "hls": [...], "flv": [...], "title", "headers", ...}。"""
    sid = ""
    try:
        url = str(url or "").strip()
        sid = _norm_site_id(site_id) or detect_site(url)
        handler = _LIVE_HANDLERS.get(sid)
        if not url or handler is None:
            return {"ok": False, "site": sid, "error": "该站点没有原生直播适配器"}
        ctx = _make_ctx(sid, cookie, headers, proxy, timeout, log)
        res = handler(url, ctx)
        if not isinstance(res, dict):
            return {"ok": False, "site": sid, "error": "直播适配器返回异常"}
        res.setdefault("site", sid)
        if res.get("ok"):
            res.setdefault("engine", "native")
        return res
    except Exception as e:
        return {"ok": False, "site": sid or _norm_site_id(site_id), "error": "直播原生适配异常：" + _safe_err_text(e)}


def best_stream(result_or_entry):
    """取结果（或单个 entry）里清晰度最高的一条流；没有返回 None。"""
    try:
        if not isinstance(result_or_entry, dict):
            return None
        entries = result_or_entry.get("entries")
        if isinstance(entries, list) and entries is not None and "streams" not in result_or_entry:
            if not entries:
                return None
            entry = entries[0]
        else:
            entry = result_or_entry
        streams = entry.get("streams") or []
        if not streams:
            return None
        return _sort_streams(streams)[0]
    except Exception:
        return None


def ytdlp_header_args(stream):
    """把 stream 的 referer / origin / user_agent / headers 转成 yt-dlp CLI 参数（插在 URL 之前）。"""
    out = []
    if not isinstance(stream, dict):
        return out
    ua = str(stream.get("user_agent") or "")
    if ua:
        out += ["--user-agent", ua]
    ref = str(stream.get("referer") or "")
    if ref:
        out += ["--referer", ref]
    org = str(stream.get("origin") or "")
    if org:
        out += ["--add-header", "Origin:%s" % org]
    for k, v in (stream.get("headers") or {}).items():
        kl = str(k).lower()
        if kl in ("referer", "origin", "user-agent", "cookie") or not v:
            continue
        if re.match(r"^[A-Za-z0-9-]+$", str(k)):
            out += ["--add-header", "%s:%s" % (k, str(v).replace("\r", "").replace("\n", ""))]
    return out


def summarize(result):
    """给日志/界面用的一行中文摘要（不包含带签名的完整 URL，避免令牌落日志）。"""
    if not isinstance(result, dict):
        return ""
    is_fb = bool(result.get("fallback"))
    prefix = "原生兜底" if is_fb else "原生适配"
    if not result.get("ok"):
        return "%s未命中：%s" % (prefix, result.get("error") or "")
    if result.get("live"):
        return "%s命中直播：%s（HLS %d 路 / FLV %d 路）" % (
            prefix, result.get("title") or result.get("id") or "",
            len(result.get("hls") or []), len(result.get("flv") or []))
    s = best_stream(result)
    if not s:
        return prefix + "未返回可用流"
    return "%s命中：%s（%s%s）" % (
        prefix, result.get("title") or "", s.get("quality") or "默认画质",
        (" · " + result.get("author")) if result.get("author") else "")
