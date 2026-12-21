# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""逐站原生提取适配器（v4.1.0）。

把主流开源下载器对各站点的适配思路，按本软件的任务/下载模型重写为「原生提取器」：
只取站点公开页面 / 公开接口里本来就发给普通播放器的媒体地址，不破解 DRM、不绕过付费墙、
登录、验证码；任何一步不符合预期就返回失败，由调用方无缝回退到 yt-dlp / 嗅探链路。

来源与分工（只借鉴思路与公开接口用法，代码全部重写）：
  ┌──────────────┬───────────────────────────┬──────────────────────────────────────────────┐
  │ 站点          │ 借鉴的开源方案              │ 本软件原生适配做法                              │
  ├──────────────┼───────────────────────────┼──────────────────────────────────────────────┤
  │ 哔哩哔哩      │ BBDown / yt-dlp BiliBili  │ buvid 指纹 → view 接口取 cid/分P → playurl       │
  │              │ / bilibili-API-collect    │ html5 通道（fnval=1&platform=html5&qn=64）取     │
  │              │                           │ 720P 单文件 MP4（免登录；DASH 分离流仍交给 yt-dlp）│
  │ 腾讯视频      │ yt-dlp TencentPlay / lux  │ vv.video.qq.com/getinfo 取 fn+fvkey+ul → 拼直链  │
  │              │                           │ 封面页用 float_vinfo2 取首个 video_id            │
  │ AcFun        │ lux acfun / yt-dlp acfun  │ 页面 window.pageInfo → currentVideoInfo.        │
  │              │                           │ ksPlayJson（H.264 m3u8 多清晰度 + 备用 CDN）      │
  │ 好看视频      │ lux haokan（旧版结构）     │ __PRELOADED_STATE__.curVideoMeta（新版加密页   │
  │              │                           │ 自动放弃并回退 yt-dlp，不尝试解密）              │
  │ 抖音直播      │ ihmily/DouyinLiveRecorder │ live.douyin.com/{web_rid} 页面内嵌 stream_url：   │
  │              │                           │ hls_pull_url_map / flv_pull_url 按清晰度排序     │
  │ 虎牙直播      │ ihmily/DouyinLiveRecorder │ mp.huya.com cache.php profileRoom → stream.hls/ │
  │              │                           │ flv multiLine（已带签名，按 webPriorityRate 排序）│
  │ 抖音视频      │ Douyin_TikTok_Download_API│ 已有内置 douyin_share（分享页 _ROUTER_DATA，     │
  │              │                           │ playwm→play 无水印原片），统一登记在本表          │
  │ YouTube      │ yt-dlp / youtubei 文档     │ InnerTube player（ANDROID→IOS→WEB 依次尝试）取   │
  │              │                           │ 渐进式 MP4（音视频合一）                         │
  │ TikTok       │ Douyin_TikTok_Download_API│ embed v2 页 / __UNIVERSAL_DATA_FOR_REHYDRATION__ │
  │              │                           │ → itemStruct.video.playAddr                     │
  │ 微博          │ yt-dlp weibo / WeiboVideo │ m.weibo.cn statuses/show → page_info.media_info  │
  │              │                           │ （stream_url_hd / stream_url），失败再试 tv 接口  │
  │ 快手          │ yt-dlp Kuaishou / lux     │ 页面 __APOLLO_STATE__ / __NEXT_DATA__ 中找       │
  │              │                           │ mainMvUrls / photoUrl                           │
  │ 小红书        │ xhs 页面 __INITIAL_STATE__ │ noteDetailMap[*].note.video.media.stream         │
  │              │                           │ .h264/h265/av1[0].masterUrl                     │
  │ 西瓜视频      │ lux xigua / yt-dlp        │ _SSR_HYDRATED_DATA / __INITIAL_STATE__ 中的      │
  │              │                           │ video_list（main_url 可能为 base64）             │
  └──────────────┴───────────────────────────┴──────────────────────────────────────────────┘

实测状态（见 NATIVE_ADAPTER_INFO["verified"]）：
  · "live"     ：2026-12-21 在开发机对本软件实际网络入口调通并校验了返回结构 / 可拉流；
  · "fixture"  ：「按开源项目公开接口/页面结构实现 + 离线样例夹具测试」，现场网络受限无法实测，
                 失败会自动回退 yt-dlp，不会让原本能下载的链接变差。
"""
import base64
import http.cookiejar
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request

try:
    import site_registry as _sr
except Exception:  # pragma: no cover - 单独运行本模块时降级
    _sr = None

_DESKTOP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
_MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
_TV_UA = ("Mozilla/5.0 (Linux; Android 11; SHIELD Android TV Build/RQ1A.210105.003; wv) "
          "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/96.0.4664.104 Mobile Safari/537.36")

# 原生适配信息表（也用于 GUI 站点列表/文档展示；新增适配器时在此登记）
NATIVE_ADAPTER_INFO = {
    "bilibili": {
        "zh": "哔哩哔哩", "en": "Bilibili", "kind": "video", "verified": "live",
        "source": "BBDown / yt-dlp BiliBili / bilibili-API-collect",
        "desc": "buvid 指纹 + view 接口取 cid/分P + playurl html5 通道取 720P 单文件 MP4（免登录）；DASH 高清仍由 yt-dlp 处理",
    },
    "tencent": {
        "zh": "腾讯视频", "en": "Tencent Video", "kind": "video", "verified": "live",
        "source": "yt-dlp TencentPlay / lux",
        "desc": "getinfo 接口取 fn/fvkey/ul 拼直链，封面页用 float_vinfo2 取首个 vid",
    },
    "acfun": {
        "zh": "AcFun", "en": "AcFun", "kind": "video", "verified": "live",
        "source": "lux acfun / yt-dlp acfun",
        "desc": "页面 pageInfo → currentVideoInfo.ksPlayJson，取 H.264 m3u8 多清晰度与备用 CDN",
    },
    "douyin": {
        "zh": "抖音", "en": "Douyin", "kind": "video+live", "verified": "live",
        "source": "Douyin_TikTok_Download_API / ihmily/DouyinLiveRecorder",
        "desc": "视频走内置 douyin_share 分享页解析（无水印原片）；直播读 live.douyin.com 页面内嵌 stream_url（HLS/FLV 多清晰度）",
    },
    "huya": {
        "zh": "虎牙直播", "en": "Huya Live", "kind": "live", "verified": "live",
        "source": "ihmily/DouyinLiveRecorder",
        "desc": "mp.huya.com profileRoom 接口取已签名的 hls/flv multiLine，按 webPriorityRate 排序",
    },
    "haokan": {
        "zh": "百度好看视频", "en": "Baidu Haokan", "kind": "video", "verified": "live",
        "source": "lux haokan（旧版页面结构）",
        "desc": "__PRELOADED_STATE__.curVideoMeta 未加密时直接取 playurl/clarityUrl；新版加密页自动回退 yt-dlp",
    },
    "youtube": {
        "zh": "YouTube", "en": "YouTube", "kind": "video", "verified": "fixture",
        "source": "yt-dlp / youtubei 公开协议",
        "desc": "InnerTube player（ANDROID→IOS→WEB）取渐进式 MP4，失败回退 yt-dlp",
    },
    "tiktok": {
        "zh": "TikTok", "en": "TikTok", "kind": "video", "verified": "fixture",
        "source": "Douyin_TikTok_Download_API",
        "desc": "embed v2 页 / __UNIVERSAL_DATA_FOR_REHYDRATION__ → itemStruct.video.playAddr",
    },
    "weibo": {
        "zh": "微博", "en": "Weibo", "kind": "video", "verified": "fixture",
        "source": "yt-dlp weibo",
        "desc": "m.weibo.cn statuses/show → page_info.media_info，失败再试 tv/api/component",
    },
    "kuaishou": {
        "zh": "快手", "en": "Kuaishou", "kind": "video", "verified": "fixture",
        "source": "yt-dlp Kuaishou / lux",
        "desc": "页面 __APOLLO_STATE__ / __NEXT_DATA__ 中取 mainMvUrls / photoUrl",
    },
    "xiaohongshu": {
        "zh": "小红书", "en": "Xiaohongshu", "kind": "video", "verified": "fixture",
        "source": "小红书页面 __INITIAL_STATE__ 公开结构",
        "desc": "noteDetailMap[*].note.video.media.stream.h264/h265/av1[0].masterUrl",
    },
    "xigua": {
        "zh": "西瓜视频", "en": "Xigua Video", "kind": "video", "verified": "fixture",
        "source": "lux xigua / yt-dlp",
        "desc": "_SSR_HYDRATED_DATA / __INITIAL_STATE__ 里的 video_list（main_url 可能是 base64）",
    },
}

_OVERSEAS = {"youtube", "tiktok", "x", "instagram", "facebook", "twitch", "vimeo", "dailymotion",
             "reddit", "pinterest", "snapchat", "likee", "kwai"}

_QUALITY_HEIGHT = {
    "8k": 4320, "4k": 2160, "2k": 1440, "1080p+": 1080, "1080p": 1080, "1080": 1080,
    "720p": 720, "720": 720, "540p": 540, "480p": 480, "360p": 360, "270p": 270, "240p": 240,
    "原画": 1080, "超清": 720, "高清": 480, "标清": 360, "流畅": 240,
}


# ======================================================================
# HTTP 会话（stdlib：urllib + CookieJar；直连/代理可选；限制读取大小）
# ======================================================================
class _Http:
    """极简 HTTP 客户端：自动维护 Cookie（含服务端 Set-Cookie），默认直连不走系统代理。"""

    def __init__(self, headers=None, cookie="", proxy="", timeout=10.0, max_bytes=3_000_000):
        self.timeout = float(timeout or 10.0)
        self.max_bytes = int(max_bytes or 3_000_000)
        self.jar = http.cookiejar.CookieJar()
        handlers = [urllib.request.HTTPCookieProcessor(self.jar)]
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        else:
            handlers.append(urllib.request.ProxyHandler({}))
        try:
            ctx = ssl.create_default_context()
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        except Exception:
            pass
        self.opener = urllib.request.build_opener(*handlers)
        self.headers = {
            "User-Agent": _DESKTOP_UA,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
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
                if v is not None:
                    hdrs[str(k)] = str(v)
        req = urllib.request.Request(str(url), data=data, headers=hdrs, method=method)
        try:
            with self.opener.open(req, timeout=timeout or self.timeout) as r:
                raw = r.read(int(max_bytes or self.max_bytes))
                return r.getcode() or 200, r.geturl() or str(url), r.headers, raw
        except urllib.error.HTTPError as e:
            try:
                raw = e.read(200_000)
            except Exception:
                raw = b""
            return int(e.code or 0), str(url), getattr(e, "headers", None), raw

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

    def http(self, referer="", ua="", mobile=False, proxy=None, cookie=None):
        h = {"User-Agent": ua or (_MOBILE_UA if mobile else _DESKTOP_UA)}
        if referer:
            h["Referer"] = referer
        for k, v in self.headers.items():
            if v and k.lower() not in ("cookie", "referer", "user-agent"):
                h[k] = v
        use_proxy = proxy if proxy is not None else (self.proxy if self.site_id in _OVERSEAS else "")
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
    if s.startswith("http://") and any(h in s for h in ("bilivideo.com", "acfun.cn", "douyinliving.com", "huya.com")):
        pass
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
        elif low.endswith(".mp4"):
            ext_l = ".mp4"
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


def _b64_url(s):
    """西瓜视频等站点会把媒体地址做 base64（无填充/URL 安全变体都有），解出 http(s) 地址才返回。"""
    if not isinstance(s, str) or not s or s.startswith(("http://", "https://")):
        return s if isinstance(s, str) else ""
    t = s.strip().replace("-", "+").replace("_", "/")
    t += "=" * (-len(t) % 4)
    try:
        dec = base64.b64decode(t, validate=False).decode("utf-8", "ignore").strip()
        if dec.startswith(("http://", "https://")):
            return dec
    except Exception:
        pass
    return ""


# ======================================================================
# 1. 哔哩哔哩（BBDown / bilibili-API-collect 思路）
# ======================================================================
_BILI_QN = {16: "360P", 32: "480P", 64: "720P", 74: "720P60", 80: "1080P", 112: "1080P+", 116: "1080P60", 120: "4K"}
_BILI_QN_H = {16: 360, 32: 480, 64: 720, 74: 720, 80: 1080, 112: 1080, 116: 1080, 120: 2160}


def _ex_bilibili(url, ctx):
    site = "bilibili"
    p = urllib.parse.urlsplit(url)
    q = urllib.parse.parse_qs(p.query or "")
    bvid = ""
    m = re.search(r"/(BV[0-9A-Za-z]{10})", p.path or "")
    if m:
        bvid = m.group(1)
    if not bvid:
        for v in q.get("bvid", []):
            if re.fullmatch(r"BV[0-9A-Za-z]{10}", v or ""):
                bvid = v
                break
    aid = ""
    m = re.search(r"/av(\d+)", p.path or "", re.I)
    if m:
        aid = m.group(1)
    if not aid and not bvid:
        for v in q.get("aid", []):
            if v.isdigit():
                aid = v
                break
    ep_id = ""
    season_id = ""
    m = re.search(r"/bangumi/play/ep(\d+)", p.path or "")
    if m:
        ep_id = m.group(1)
    m = re.search(r"/bangumi/play/ss(\d+)", p.path or "")
    if m:
        season_id = m.group(1)
    http = ctx.http(referer="https://www.bilibili.com/")
    if not (bvid or aid or ep_id or season_id):
        # b23.tv 短链：跟随 302 跳转后的最终地址里再找 BV/av/番剧号（常见分享链接）
        try:
            _st, _final, _t = http.get_text(url, max_bytes=60_000)
        except Exception:
            _final = ""
        if _final and _final != url:
            m2 = re.search(r"/(BV[0-9A-Za-z]{10})", _final)
            if m2:
                bvid = m2.group(1)
            else:
                m2 = re.search(r"/av(\d+)", _final, re.I)
                if m2:
                    aid = m2.group(1)
                else:
                    m2 = re.search(r"/bangumi/play/ep(\d+)", _final)
                    if m2:
                        ep_id = m2.group(1)
                    else:
                        m2 = re.search(r"/bangumi/play/ss(\d+)", _final)
                        if m2:
                            season_id = m2.group(1)
    if not (bvid or aid or ep_id or season_id):
        return _fail(site, "无法从链接识别 B 站视频 ID")
    # 实测（2026-12-21）：api.bilibili.com/x/web-interface/view 不带 buvid 指纹会 412；先取匿名指纹
    if "buvid3=" not in (ctx.cookie or "") + http.cookie_string():
        try:
            st, _f, spij = http.get_json("https://api.bilibili.com/x/frontend/finger/spi",
                                         headers={"Referer": "https://www.bilibili.com/"})
            d = (spij or {}).get("data") or {}
            if d.get("b_3"):
                http.add_cookie("buvid3", d.get("b_3"))
            if d.get("b_4"):
                http.add_cookie("buvid4", d.get("b_4"))
        except Exception:
            pass
    title = ""
    author = ""
    cid = ""
    part_title = ""
    multi_part = False
    vid = bvid or ("av" + aid)
    if ep_id or season_id:
        api = ("https://api.bilibili.com/pgc/view/web/season?ep_id=%s" % ep_id) if ep_id else \
              ("https://api.bilibili.com/pgc/view/web/season?season_id=%s" % season_id)
        st, _f, j = http.get_json(api, headers={"Referer": "https://www.bilibili.com/"})
        d = (j or {}).get("result") or {}
        eps = d.get("episodes") or []
        ep = None
        for e in eps:
            if str(e.get("ep_id")) == str(ep_id) or (not ep_id and not ep):
                ep = e
                break
        if not ep and eps:
            ep = eps[0]
        if not ep:
            return _fail(site, "番剧/影视接口未返回剧集（可能需要登录或地区限制）")
        bvid = ep.get("bvid") or bvid
        cid = str(ep.get("cid") or "")
        vid = bvid or vid
        title = d.get("season_title") or d.get("title") or ""
        part_title = ep.get("title") or ""
        multi_part = bool(part_title)
        author = str((d.get("up_info") or {}).get("uname") or "")
    if not cid:
        api = ("https://api.bilibili.com/x/web-interface/view?bvid=%s" % bvid) if bvid else \
              ("https://api.bilibili.com/x/web-interface/view?aid=%s" % aid)
        st, _f, j = http.get_json(api, headers={"Referer": "https://www.bilibili.com/"})
        j = j or {}
        if j.get("code") != 0:
            return _fail(site, "view 接口返回 %s %s" % (j.get("code"), j.get("message") or ""))
        d = j.get("data") or {}
        title = d.get("title") or ""
        author = str((d.get("owner") or {}).get("name") or "")
        vid = d.get("bvid") or vid
        pages = d.get("pages") or []
        try:
            pno = int((q.get("p") or ["1"])[0] or 1)
        except Exception:
            pno = 1
        if pages:
            page = pages[min(max(pno, 1), len(pages)) - 1]
            cid = str(page.get("cid") or d.get("cid") or "")
            part_title = page.get("part") or ""
            multi_part = len(pages) > 1
        else:
            cid = str(d.get("cid") or "")
        if not cid:
            return _fail(site, "view 接口没有 cid")
    if multi_part and part_title and title and part_title != title and part_title not in title:
        full_title = "%s - %s" % (title, part_title)
    else:
        full_title = title or part_title
    # playurl：html5 通道实测免登录给 720P 单文件 MP4（fnval=1 → durl）；DASH 分离流交给 yt-dlp 合并
    api = ("https://api.bilibili.com/x/player/playurl?bvid=%s&cid=%s&qn=64&fnval=1&fnver=0"
           "&platform=html5&high_quality=1" % (vid if vid.startswith("BV") else bvid, cid))
    st, _f, j = http.get_json(api, headers={"Referer": urllib.parse.urljoin("https://www.bilibili.com/", p.path or "/")})
    j = j or {}
    if j.get("code") != 0:
        return _fail(site, "playurl 返回 %s %s" % (j.get("code"), j.get("message") or ""))
    d = j.get("data") or {}
    durl = d.get("durl") or []
    if len(durl) > 1:
        # 多段 durl 需要按顺序拼接，交给 yt-dlp 处理更稳妥
        return _fail(site, "该视频为多段 durl，交由 yt-dlp 下载")
    streams = []
    qn = int(d.get("quality") or 64)
    label = _BILI_QN.get(qn, "720P" if qn >= 64 else "%dP" % _BILI_QN_H.get(qn, 360))
    for seg in durl[:1]:
        s = _mk_stream(seg.get("url"), quality=label, height=_BILI_QN_H.get(qn, 0), ext=".mp4",
                       size=seg.get("size") or 0, backup=seg.get("backup_url") or [],
                       referer="https://www.bilibili.com/", origin="https://www.bilibili.com")
        if s:
            streams.append(s)
    if not streams:
        return _fail(site, "playurl 未返回可下载地址（可能需要登录）")
    return _ok(site, title=full_title, author=author, vid=vid, streams=streams,
               extra={"duration": 0, "note": "B站原生适配（html5 720P 单文件）；DASH 1080P 由 yt-dlp 处理"})


# ======================================================================
# 2. 腾讯视频（yt-dlp TencentPlay / lux 思路）
# ======================================================================
def _ex_tencent(url, ctx):
    site = "tencent"
    p = urllib.parse.urlsplit(url)
    q = urllib.parse.parse_qs(p.query or "")
    vid = ""
    cid = ""
    m = re.search(r"/x/page/([A-Za-z0-9]{8,})\.html", p.path or "")
    if m:
        vid = m.group(1)
    m = re.search(r"/x/cover/([A-Za-z0-9]{8,})(?:/([A-Za-z0-9]{8,}))?\.html", p.path or "")
    if m:
        cid = cid or m.group(1)
        if m.group(2):
            vid = vid or m.group(2)
    for v in q.get("vid", []):
        if re.fullmatch(r"[A-Za-z0-9]{8,}", v or ""):
            vid = vid or v
    for v in q.get("cid", []):
        cid = cid or v
    http = ctx.http(referer="https://v.qq.com/")
    cover_title = ""
    if not vid and cid:
        st, _f, j = http.get_json("https://node.video.qq.com/x/api/float_vinfo2?cid=%s" % cid)
        c = (j or {}).get("c") or {}
        vids = c.get("video_ids") or []
        if vids:
            vid = str(vids[0])
        cover_title = str(c.get("title") or "")
    if not vid:
        return _fail(site, "无法从链接识别腾讯视频 vid")
    api = ("https://vv.video.qq.com/getinfo?vids=%s&platform=101001&charge=0&otype=json&defn=fhd&fhd=1"
           % vid)
    st, _f, txt = http.get_text(api, headers={"Referer": "https://v.qq.com/"})
    raw = (txt or "").strip()
    if raw.startswith("QZOutputJson="):
        raw = raw[len("QZOutputJson="):].strip().rstrip(";")
    j = _json_or_none(raw)
    if not isinstance(j, dict):
        return _fail(site, "getinfo 返回无法解析")
    if j.get("em"):
        return _fail(site, "getinfo em=%s（可能需要会员/登录或地区限制）" % j.get("em"))
    vl = j.get("vl") or {}
    vis = vl.get("vi") or []
    if not vis:
        return _fail(site, "getinfo 未返回视频信息（可能需要会员/登录）")
    streams = []
    title = cover_title
    author = ""
    duration = 0
    for v in vis[:1]:
        fn = str(v.get("fn") or "")
        fvkey = str(v.get("fvkey") or "")
        ul = v.get("ul") or {}
        ui = ul.get("ui") or []
        base = str((ui[0] or {}).get("url") or "") if ui else ""
        if not base or not fn or not fvkey:
            continue
        url_dl = "%s%s?vkey=%s" % (base, fn, fvkey)
        vh = int(v.get("vh") or 0)
        label = ("%dP" % vh) if vh else "高清"
        backups = [str((u or {}).get("url") or "") + fn + "?vkey=" + fvkey for u in ui[1:4] if (u or {}).get("url")]
        s = _mk_stream(url_dl, quality=label, height=vh, ext=".mp4", size=v.get("fs") or 0, backup=backups,
                       referer="https://v.qq.com/", origin="https://v.qq.com")
        if s:
            streams.append(s)
        if v.get("ti"):
            title = str(v.get("ti"))
        try:
            duration = float(v.get("td") or 0)
        except Exception:
            duration = 0
    if not streams:
        return _fail(site, "getinfo 没有可用的播放地址")
    return _ok(site, title=title or ("腾讯视频_" + vid), author=author, vid=vid, streams=streams,
               extra={"duration": duration})


# ======================================================================
# 3. AcFun（lux acfun 思路）
# ======================================================================
def _ex_acfun(url, ctx):
    site = "acfun"
    p = urllib.parse.urlsplit(url)
    m = re.search(r"/v/(?:ac|ab)(\d+)", p.path or "")
    aid = m.group(1) if m else ""
    if not aid:
        q = urllib.parse.parse_qs(p.query or "")
        for v in q.get("ac", []) + q.get("id", []):
            if str(v).isdigit():
                aid = str(v)
                break
    if not aid:
        return _fail(site, "无法从链接识别 AcFun 稿件号")
    page = "https://www.acfun.cn/v/ac%s" % aid
    st, _f, html = ctx.http(referer="https://www.acfun.cn/").get_text(page)
    pi = json_after_marker(html, "window.pageInfo")
    if not isinstance(pi, dict):
        return _fail(site, "页面未找到 pageInfo（可能触发验证或页面改版）")
    title = str(pi.get("title") or "")
    author = str(((pi.get("user") or {}).get("name")) or "")
    cur = pi.get("currentVideoInfo") or {}
    ks_raw = cur.get("ksPlayJson")
    ks = None
    if isinstance(ks_raw, str) and ks_raw.strip():
        ks = _json_or_none(ks_raw)
    elif isinstance(ks_raw, dict):
        ks = ks_raw
    if not isinstance(ks, dict):
        return _fail(site, "pageInfo 里没有 ksPlayJson（可能为付费/会员/已下架内容）")
    streams = []
    try:
        for aset in (ks.get("adaptationSet") or [])[:1]:
            for r in (aset.get("representation") or []):
                label = str(r.get("qualityLabel") or r.get("qualityType") or "")
                s = _mk_stream(r.get("url"), quality=label, height=r.get("height") or 0, ext=".m3u8",
                               size=0, backup=r.get("backupUrl") or [],
                               referer="https://www.acfun.cn/", origin="https://www.acfun.cn")
                if s:
                    streams.append(s)
    except Exception:
        streams = []
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "ksPlayJson 里没有可用播放地址")
    try:
        duration = float(cur.get("durationMillis") or pi.get("durationMillis") or 0) / 1000.0
    except Exception:
        duration = 0
    return _ok(site, title=title or ("AcFun_" + aid), author=author, vid="ac" + aid, streams=streams,
               extra={"duration": duration})


# ======================================================================
# 4. 好看视频（旧版 curVideoMeta 结构；新版加密页直接放弃）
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
    st, _f, html = http.get_text("https://haokan.baidu.com/v?vid=%s" % vid)
    state = json_after_marker(html, "__PRELOADED_STATE__")
    if not isinstance(state, dict):
        return _fail(site, "页面未找到 __PRELOADED_STATE__")
    vm = state.get("curVideoMeta")
    if not isinstance(vm, dict) or not vm:
        if state.get("encrptedVideoMeta"):
            return _fail(site, "页面已改为加密视频信息（encrptedVideoMeta），交由 yt-dlp 处理")
        return _fail(site, "curVideoMeta 为空（可能已下架或页面改版）")
    title = str(vm.get("title") or "")
    author = str(vm.get("author") or vm.get("source") or "")
    streams = []
    durl = vm.get("playurl") or vm.get("playUrl") or ""
    if isinstance(durl, dict):
        durl = durl.get("url") or ""
    s = _mk_stream(durl, quality=vm.get("clarity") or "高清", height=0, ext=".mp4",
                   size=vm.get("duration") and 0 or 0, referer="https://haokan.baidu.com/",
                   origin="https://haokan.baidu.com")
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
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "curVideoMeta 里没有播放地址")
    return _ok(site, title=title or ("好看视频_" + vid), author=author, vid=vid, streams=streams)


# ======================================================================
# 5. 抖音直播（DouyinLiveRecorder 思路：读取直播页内嵌 stream_url）
# ======================================================================
def _douyin_live_title(text):
    """抖音直播页为 RSC 流式数据，昵称/标题可能以 JSON 片段出现；找不到就留空由调用方取名。"""
    for pat in (r'"nickname"\s*:\s*"([^"$\\]{1,40})"', r'"roomName"\s*:\s*"([^"$\\]{1,60})"'):
        for m in re.finditer(pat, text):
            v = m.group(1).strip()
            if v and v not in ("$undefined",):
                return v
    return ""


def _live_douyin(url, ctx):
    site = "douyin"
    p = urllib.parse.urlsplit(url)
    host = (p.hostname or "").lower()
    m = re.search(r"/(\d{5,15})", p.path or "")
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
        if "直播已结束" in html or "已下播" in html or "not live" in html.lower():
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
            "headers": {"referer": "https://live.douyin.com/", "user_agent": _DESKTOP_UA}}


# ======================================================================
# 6. 虎牙直播（DouyinLiveRecorder 思路：profileRoom 接口）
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
    d = j.get("data") or {}
    live_status = str(d.get("liveStatus") or "")
    ld = d.get("liveData") or {}
    title = str(ld.get("introduction") or ld.get("roomName") or ("虎牙直播_" + rid))
    author = str(ld.get("nick") or "")
    if live_status not in ("ON",):
        if live_status in ("OFF", "REPLAY"):
            return _fail(site, "主播当前未开播（%s）" % live_status)
        # 未知状态仍尝试取流地址（有时 liveStatus 字段缺失但流可用）
    stream = d.get("stream") or {}
    def _lines(kind):
        ml = ((stream.get(kind) or {}).get("multiLine")) or []
        arr = []
        for it in ml:
            if isinstance(it, dict) and it.get("url"):
                arr.append((int(it.get("webPriorityRate") or 0), str(it.get("url")), str(it.get("cdnType") or "")))
        arr.sort(key=lambda x: -x[0])
        return [u for _r, u, _c in arr]
    hls = _lines("hls")
    flv = _lines("flv")
    if not hls and not flv:
        return _fail(site, "profileRoom 未返回直播流地址（未开播或需要登录）")
    return {"ok": True, "site": site, "live": True, "id": rid, "title": title, "author": author,
            "hls": hls, "flv": flv, "entries": [],
            "headers": {"referer": "https://www.huya.com/%s" % rid, "user_agent": _DESKTOP_UA}}


# ======================================================================
# 7. YouTube（InnerTube player；渐进式 MP4）
# ======================================================================
_YT_CLIENTS = [
    ("ANDROID", "AIzaSyA8eiZmM1FaDVjRy-df2KTyQ_vz_yYM39w", {
        "clientName": "ANDROID", "clientVersion": "19.09.37", "androidSdkVersion": 30, "hl": "en", "gl": "US",
        "userAgent": "com.google.android.youtube/19.09.37 (Linux; U; Android 11) gzip"}),
    ("IOS", "AIzaSyB-63vPrdThhKuerbB2N_l7Kwwcxj6yUAc", {
        "clientName": "IOS", "clientVersion": "19.09.3", "deviceModel": "iPhone14,3", "hl": "en", "gl": "US",
        "userAgent": "com.google.ios.youtube/19.09.3 (iPhone14,3; U; CPU iOS 15_6 like Mac OS X)"}),
    ("WEB", "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8", {
        "clientName": "WEB", "clientVersion": "2.20240304.00.00", "hl": "en", "gl": "US"}),
]


def _ex_youtube(url, ctx):
    site = "youtube"
    vid = ""
    for pat in (r"[?&]v=([0-9A-Za-z_-]{11})", r"youtu\.be/([0-9A-Za-z_-]{11})",
                r"/(?:shorts|embed|live|v)/([0-9A-Za-z_-]{11})"):
        m = re.search(pat, url)
        if m:
            vid = m.group(1)
            break
    if not vid:
        return _fail(site, "无法从链接识别 YouTube 视频 ID")
    http = ctx.http()
    last_err = ""
    for cname, key, cctx in _YT_CLIENTS:
        body = {"context": {"client": cctx}, "videoId": vid, "contentCheckOk": True, "racyCheckOk": True}
        hdrs = {"Origin": "https://www.youtube.com", "Referer": "https://www.youtube.com/",
                "X-YouTube-Client-Name": {"ANDROID": "3", "IOS": "5", "WEB": "1"}.get(cname, "1"),
                "X-YouTube-Client-Version": cctx["clientVersion"]}
        ua = cctx.get("userAgent")
        if ua:
            hdrs["User-Agent"] = ua
        api = "https://www.youtube.com/youtubei/v1/player?key=%s&prettyPrint=false" % key
        try:
            st, j = http.post_json(api, json_body=body, headers=hdrs, timeout=12)
        except Exception as e:
            last_err = repr(e)[:80]
            continue
        if not isinstance(j, dict):
            last_err = "HTTP %s" % st
            continue
        ps = j.get("playabilityStatus") or {}
        if str(ps.get("status") or "") not in ("OK", ""):
            last_err = str(ps.get("reason") or ps.get("status") or "")
            continue
        sd = j.get("streamingData") or {}
        vd = j.get("videoDetails") or {}
        streams = []
        for f in (sd.get("formats") or []):
            if not isinstance(f, dict) or not f.get("url"):
                continue
            mime = str(f.get("mimeType") or "")
            if "mp4" not in mime:
                continue
            s = _mk_stream(f.get("url"), quality=str(f.get("qualityLabel") or f.get("quality") or ""),
                           height=f.get("height") or 0, ext=".mp4", size=f.get("contentLength") or 0,
                           referer="https://www.youtube.com/")
            if s:
                streams.append(s)
        if not streams:
            last_err = "没有渐进式 MP4（可能仅 DASH）"
            continue
        try:
            duration = float(vd.get("lengthSeconds") or 0)
        except Exception:
            duration = 0
        return _ok(site, title=str(vd.get("title") or ("YouTube_" + vid)),
                   author=str(vd.get("author") or ""), vid=vid, streams=_sort_streams(streams),
                   extra={"duration": duration, "note": "InnerTube %s 客户端" % cname})
    return _fail(site, "InnerTube 未取得渐进式流：" + (last_err or "未知"))


# ======================================================================
# 8. TikTok（embed 页 / 页面 __UNIVERSAL_DATA_FOR_REHYDRATION__）
# ======================================================================
def _ex_tiktok(url, ctx):
    site = "tiktok"
    vid = ""
    m = re.search(r"/(?:video|photo|v)/(\d{15,25})", url)
    if m:
        vid = m.group(1)
    http = ctx.http(mobile=True)
    final_url = url
    if not vid:
        # vm.tiktok.com / vt.tiktok.com 短链：跟随跳转后再取 ID
        try:
            st, final_url, _t = http.get_text(url, max_bytes=200_000)
        except Exception:
            return _fail(site, "短链解析失败")
        m = re.search(r"/(?:video|photo|v)/(\d{15,25})", final_url or "")
        if not m:
            return _fail(site, "无法从短链识别 TikTok 视频 ID")
        vid = m.group(1)
    streams = []
    title = ""
    author = ""
    # 策略 A：embed v2 页面
    try:
        st, _f, html = http.get_text("https://www.tiktok.com/embed/v2/%s" % vid, max_bytes=1_500_000)
        text = (html or "")
        for pat in (r'"playAddr"\s*:\s*"([^"]+)"', r'"downloadAddr"\s*:\s*"([^"]+)"'):
            for m in re.finditer(pat, text):
                u = _unescape_js_url(m.group(1))
                s = _mk_stream(u, quality="", height=0, ext=".mp4", referer="https://www.tiktok.com/")
                if s:
                    streams.append(s)
        m = re.search(r'"desc"\s*:\s*"([^"]{1,140})"', text)
        if m:
            title = _unescape_js_url(m.group(1))
        m = re.search(r'"uniqueId"\s*:\s*"([^"]{1,60})"', text)
        if m:
            author = m.group(1)
    except Exception:
        pass
    # 策略 B：完整页面结构化数据
    if not streams:
        try:
            st, _f, html = http.get_text("https://www.tiktok.com/@_/video/%s" % vid, max_bytes=2_500_000)
            data = json_after_marker(html, "__UNIVERSAL_DATA_FOR_REHYDRATION__")
            if not isinstance(data, dict):
                data = json_after_marker(html, "SIGI_STATE")
            item = None
            if isinstance(data, dict):
                scope = data.get("__DEFAULT_SCOPE__") if isinstance(data.get("__DEFAULT_SCOPE__"), dict) else data
                for path, val in _walk(scope):
                    if isinstance(val, dict) and ("itemStruct" in path or "ItemModule" in path):
                        if isinstance(val.get("video"), dict) and (val.get("id") == vid or not item):
                            item = val
                            if val.get("id") == vid:
                                break
            if isinstance(item, dict):
                video = item.get("video") or {}
                for key in ("playAddr", "downloadAddr"):
                    u = video.get(key)
                    if isinstance(u, str) and u:
                        s = _mk_stream(u, quality="", ext=".mp4", referer="https://www.tiktok.com/")
                        if s:
                            streams.append(s)
                for br in (video.get("bitrateInfo") or []):
                    try:
                        urls = ((br.get("PlayAddr") or {}).get("UrlList")) or []
                        for u in urls[:2]:
                            s = _mk_stream(u, quality=str((br.get("PlayAddr") or {}).get("DataSize") or ""),
                                           ext=".mp4", size=(br.get("PlayAddr") or {}).get("DataSize") or 0,
                                           referer="https://www.tiktok.com/")
                            if s:
                                streams.append(s)
                    except Exception:
                        continue
                title = title or str(item.get("desc") or "")
                author = author or str((item.get("author") or {}).get("uniqueId") or "")
        except Exception:
            pass
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "TikTok 页面未解析到播放地址（可能需要登录或页面改版）")
    return _ok(site, title=title or ("TikTok_" + vid), author=author, vid=vid, streams=streams)


# ======================================================================
# 9. 微博
# ======================================================================
def _ex_weibo(url, ctx):
    site = "weibo"
    p = urllib.parse.urlsplit(url)
    q = urllib.parse.parse_qs(p.query or "")
    bid = ""
    m = re.search(r"/(?:tv/show|status|detail)/([A-Za-z0-9:]{6,})", p.path or "")
    if m:
        bid = m.group(1)
    if not bid:
        for v in q.get("id", []) + q.get("mid", []) + q.get("fid", []):
            if v:
                bid = v
                break
    if not bid:
        return _fail(site, "无法从链接识别微博视频 ID")
    streams = []
    title = ""
    author = ""
    # 策略 A：移动端 statuses/show（json）
    if not bid.isdigit():
        try:
            http = ctx.http(referer="https://m.weibo.cn/", mobile=True, cookie=ctx.cookie)
            st, _f, j = http.get_json("https://m.weibo.cn/statuses/show?id=%s" % bid)
            if isinstance(j, dict) and isinstance(j.get("data"), dict):
                d = j["data"]
                title = str(d.get("page_info", {}).get("title") or d.get("text_raw") or "")[:140]
                author = str((d.get("user") or {}).get("screen_name") or "")
                mi = ((d.get("page_info") or {}).get("media_info") or {})
                if isinstance(mi, dict):
                    for key, label in (("stream_url_hd", "高清"), ("stream_url", "标清")):
                        u = mi.get(key) or ""
                        s = _mk_stream(u, quality=label, ext=".mp4", referer="https://weibo.com/",
                                       origin="https://weibo.com")
                        if s:
                            streams.append(s)
                urls = ((d.get("page_info") or {}).get("urls") or {})
                if isinstance(urls, dict):
                    for label, u in urls.items():
                        s = _mk_stream(u, quality=str(label).replace("高清", "").replace("标清", "") or "视频",
                                       ext=".mp4", referer="https://weibo.com/", origin="https://weibo.com")
                        if s:
                            streams.append(s)
        except Exception:
            pass
    # 策略 B：weibo.com tv component 接口
    if not streams:
        try:
            http = ctx.http(referer="https://weibo.com/tv/show/%s" % bid, cookie=ctx.cookie)
            st, _f, html = http.get_text("https://weibo.com/tv/show/%s" % bid, max_bytes=1_500_000)
            m = re.search(r'"Component_Play_Playinfo"\s*:\s*\{', html or "")
            if m:
                blk = _json_block_at(html, m.end() - 1)
                cj = _json_or_none(blk) or {}
                oid = str(cj.get("oid") or bid)
                api = "https://weibo.com/tv/api/component?page=/tv/show/%s" % bid
                form = {"data": json.dumps({"Component_Play_Playinfo": {"oid": oid}}, ensure_ascii=False)}
                st2, final2, hd2, raw2 = http.post(api, form=form)
                j2 = _json_or_none((raw2 or b"").decode("utf-8", "replace"))
                urls = ((((j2 or {}).get("data") or {}).get("Component_Play_Playinfo") or {}).get("urls") or {})
                if isinstance(urls, dict):
                    for label, u in urls.items():
                        s = _mk_stream(_unescape_js_url(u), quality=str(label), ext=".mp4",
                                       referer="https://weibo.com/", origin="https://weibo.com")
                        if s:
                            streams.append(s)
                if not title:
                    title = str(cj.get("title") or "")
                if not author:
                    author = str(cj.get("author") or "")
        except Exception:
            pass
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "微博接口未解析到视频地址（可能需要登录 Cookie）")
    return _ok(site, title=title or ("微博视频_" + bid), author=author, vid=bid, streams=streams)


# ======================================================================
# 10. 快手
# ======================================================================
def _ex_kuaishou(url, ctx):
    site = "kuaishou"
    p = urllib.parse.urlsplit(url)
    vid = ""
    m = re.search(r"/(?:short-video|photo)/([A-Za-z0-9_-]{6,})", p.path or "")
    if m:
        vid = m.group(1)
    if not vid:
        q = urllib.parse.parse_qs(p.query or "")
        for v in q.get("photoId", []) + q.get("vid", []):
            if v:
                vid = v
                break
    if not vid:
        return _fail(site, "无法从链接识别快手作品 ID")
    http = ctx.http(referer="https://www.kuaishou.com/", mobile=True, cookie=ctx.cookie)
    streams = []
    title = ""
    author = ""
    for page in ("https://www.kuaishou.com/short-video/%s" % vid,
                 "https://v.m.chenzhongtech.com/fw/photo/%s" % vid):
        try:
            st, _f, html = http.get_text(page, max_bytes=2_500_000)
        except Exception:
            continue
        if not html or st >= 400:
            continue
        state = None
        for marker in ("__APOLLO_STATE__", "__NEXT_DATA__", "window.__INITIAL_STATE__"):
            if marker in html:
                state = json_after_marker(html, marker)
                if isinstance(state, (dict, list)):
                    break
        if isinstance(state, (dict, list)):
            for path, val in _walk(state):
                if not isinstance(val, str):
                    continue
                cand = val
                if (".mp4" in cand or ".m3u8" in cand) and cand.startswith("http"):
                    pass
                elif re.fullmatch(r"https?%3A%2F%2F.+", cand):
                    cand = urllib.parse.unquote(cand)
                else:
                    continue
                s = _mk_stream(cand, quality="", ext=".mp4", referer="https://www.kuaishou.com/",
                               origin="https://www.kuaishou.com")
                if s:
                    streams.append(s)
                if len(streams) >= 12:
                    break
            if not title:
                for path, val in _walk(state):
                    if isinstance(val, str) and "/caption" in path and val.strip():
                        title = val.strip()[:120]
                        break
            if not author:
                for path, val in _walk(state):
                    if isinstance(val, str) and ("/userName" in path or "/name" in path) and val.strip() and len(val) < 40:
                        author = val.strip()
                        break
        # 兜底：直接正则找页面里带签名参数的视频地址
        for m in re.finditer(r'https?:\\?/\\?/(?:[^"\'\\\s]|\\/)+?\.(?:mp4|m3u8)(?:[^"\'\\\s]|\\/)*', html or ""):
            s = _mk_stream(_unescape_js_url(m.group(0)), quality="", ext=".mp4",
                           referer="https://www.kuaishou.com/", origin="https://www.kuaishou.com")
            if s:
                streams.append(s)
            if len(streams) >= 12:
                break
        if streams:
            break
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "快手页面未解析到播放地址（可能需要登录 Cookie）")
    return _ok(site, title=title or ("快手_" + vid), author=author, vid=vid, streams=streams)


# ======================================================================
# 11. 小红书
# ======================================================================
def _ex_xiaohongshu(url, ctx):
    site = "xiaohongshu"
    p = urllib.parse.urlsplit(url)
    vid = ""
    m = re.search(r"/(?:explore|discovery/item|note)/([0-9a-fA-F]{16,32})", p.path or "")
    if m:
        vid = m.group(1)
    if not vid:
        return _fail(site, "无法从链接识别小红书笔记 ID（xhslink 短链请先在浏览器打开）")
    http = ctx.http(referer="https://www.xiaohongshu.com/", cookie=ctx.cookie)
    try:
        http.get_text("https://www.xiaohongshu.com/explore", max_bytes=200_000)
    except Exception:
        pass
    st, final, html = http.get_text(url, max_bytes=2_500_000)
    state = json_after_marker(html or "", "__INITIAL_STATE__")
    if not isinstance(state, dict):
        return _fail(site, "页面未找到 __INITIAL_STATE__（可能触发验证或页面改版）")
    note = None
    nmap = ((state.get("note") or {}).get("noteDetailMap") or {})
    if isinstance(nmap, dict):
        for k, v in nmap.items():
            if isinstance(v, dict) and isinstance(v.get("note"), dict):
                note = v["note"]
                if k == vid:
                    break
    if not isinstance(note, dict):
        return _fail(site, "笔记数据为空（可能已删除或需要登录）")
    title = str(note.get("title") or "")
    author = str((note.get("user") or {}).get("nickname") or "")
    streams = []
    try:
        streams_raw = (((note.get("video") or {}).get("media") or {}).get("stream")) or {}
        for codec in ("h264", "h265", "av1", "h266"):
            for item in (streams_raw.get(codec) or []):
                if not isinstance(item, dict):
                    continue
                u = item.get("masterUrl") or ""
                backups = item.get("backupUrls") if isinstance(item.get("backupUrls"), list) else []
                if not u and backups:
                    u = backups[0]
                h = item.get("height") or 0
                s = _mk_stream(u, quality=("%dp" % h) if h else codec, height=h, ext=".mp4",
                               size=item.get("size") or 0, backup=backups,
                               referer="https://www.xiaohongshu.com/", origin="https://www.xiaohongshu.com")
                if s:
                    s["codec"] = codec
                    streams.append(s)
    except Exception:
        pass
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "笔记里没有视频流（可能是图文笔记）")
    return _ok(site, title=title or ("小红书_" + vid), author=author, vid=vid, streams=streams)


# ======================================================================
# 12. 西瓜视频
# ======================================================================
def _ex_xigua(url, ctx):
    site = "xigua"
    p = urllib.parse.urlsplit(url)
    vid = ""
    for pat in (r"/(?:video/)?(\d{15,22})", r"/(?:i)?(\d{15,22})"):
        m = re.search(pat, p.path or "")
        if m:
            vid = m.group(1)
            break
    if not vid:
        return _fail(site, "无法从链接识别西瓜视频 ID")
    http = ctx.http(referer="https://www.ixigua.com/", cookie=ctx.cookie)
    streams = []
    title = ""
    author = ""
    for page in (url, "https://www.ixigua.com/%s" % vid):
        try:
            st, final, html = http.get_text(page, max_bytes=3_000_000)
        except Exception:
            continue
        if not html or st >= 400:
            continue
        state = None
        for marker in ("_SSR_HYDRATED_DATA", "__INITIAL_STATE__", "window._ROUTER_DATA"):
            if marker in html:
                state = json_after_marker(html, marker)
                if isinstance(state, (dict, list)):
                    break
        if not isinstance(state, (dict, list)):
            continue
        for path, val in _walk(state):
            if isinstance(val, str):
                cand = _b64_url(val) if ("main_url" in path or "backup_url" in path) else val
                if not cand or not isinstance(cand, str):
                    continue
                if not (".mp4" in cand or ".m3u8" in cand or ".flv" in cand):
                    continue
                if not cand.startswith("http"):
                    continue
                s = _mk_stream(cand, quality="", height=0, ext=".mp4", referer="https://www.ixigua.com/",
                               origin="https://www.ixigua.com")
                if s:
                    streams.append(s)
            elif isinstance(val, dict) and ("video_list" in path or "videoResource" in path):
                v1 = val.get("video_1")
                if isinstance(v1, dict):
                    u = _b64_url(v1.get("main_url") or "") or str(v1.get("main_url") or "")
                    s = _mk_stream(u, quality="", height=0, ext=".mp4",
                                   referer="https://www.ixigua.com/", origin="https://www.ixigua.com")
                    if s:
                        streams.append(s)
        if not title:
            for path, val in _walk(state):
                if isinstance(val, str) and val.strip():
                    if path.endswith("/title") and len(val) > 2 and "<" not in val:
                        title = val.strip()[:140]
                        break
        if not author:
            for path, val in _walk(state):
                if isinstance(val, str) and val.strip() and path.endswith(("/name", "/screen_name", "/userName")):
                    author = val.strip()[:60]
                    break
        if streams:
            break
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "西瓜视频页面未解析到播放地址（页面可能改版或触发验证）")
    return _ok(site, title=title or ("西瓜视频_" + vid), author=author, vid=vid, streams=streams)


# ======================================================================
# 调度入口
# ======================================================================
_VIDEO_HANDLERS = {
    "bilibili": _ex_bilibili,
    "tencent": _ex_tencent,
    "acfun": _ex_acfun,
    "haokan": _ex_haokan,
    "youtube": _ex_youtube,
    "tiktok": _ex_tiktok,
    "weibo": _ex_weibo,
    "kuaishou": _ex_kuaishou,
    "xiaohongshu": _ex_xiaohongshu,
    "xigua": _ex_xigua,
}

_LIVE_HANDLERS = {
    "huya": _live_huya,
    "douyin": _live_douyin,
}


def supported_ids():
    return sorted(set(_VIDEO_HANDLERS) | set(_LIVE_HANDLERS) | {"douyin"})


def has_extractor(site_id=""):
    sid = _norm_site_id(site_id)
    return sid in _VIDEO_HANDLERS or sid in _LIVE_HANDLERS


def has_live_extractor(site_id=""):
    return _norm_site_id(site_id) in _LIVE_HANDLERS


def adapter_info():
    out = []
    for sid in supported_ids():
        info = dict(NATIVE_ADAPTER_INFO.get(sid) or {})
        info["site_id"] = sid
        info["live"] = sid in _LIVE_HANDLERS or info.get("kind") == "video+live"
        info["video"] = sid in _VIDEO_HANDLERS or sid == "douyin"
        out.append(info)
    return out


def _norm_site_id(site_id):
    sid = str(site_id or "").strip()
    if not sid:
        return ""
    if sid in NATIVE_ADAPTER_INFO:
        return sid
    if _sr is not None:
        try:
            got = _sr.site_id_from_label(sid)
            if got:
                return got
        except Exception:
            pass
    return ""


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
    # TikTok 短链（vm./vt.tiktok.com）与 embed 页不在站点注册表的视频页 path 规则内，单独识别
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


def is_live_url(url, site_id=""):
    """判断是否明确是直播链接（直播页/直播房间）。"""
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
    return False


def _make_ctx(site_id, cookie, headers, proxy, timeout, log):
    return _Ctx(site_id=site_id, cookie=cookie, headers=headers, proxy=proxy, timeout=timeout, log=log)


def extract(url, site_id="", headers=None, cookie="", log=None, timeout=10.0, proxy=""):
    """原生视频提取。返回 {"ok": bool, ...}；任何失败/不支持都返回 ok=False，绝不抛异常。"""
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
                # 直播链接被当作普通视频提取时返回清晰错误，避免误把直播 m3u8 当点播下载
                return _fail(sid, "这是直播链接，请使用直播录制")
            return lres
        if sid == "douyin":
            return _fail(sid, "抖音视频使用内置无水印分享页解析（douyin_share）")
        handler = _VIDEO_HANDLERS.get(sid)
        if handler is None:
            return _fail(sid, "该站点没有原生适配器")
        ctx = _make_ctx(sid, cookie, headers, proxy, timeout, log)
        res = handler(url, ctx)
        if not isinstance(res, dict):
            return _fail(sid, "适配器返回异常")
        res.setdefault("site", sid)
        return res
    except Exception as e:
        return _fail(sid or _norm_site_id(site_id), "原生适配异常：" + repr(e)[:120])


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
        return res
    except Exception as e:
        return {"ok": False, "site": sid or _norm_site_id(site_id), "error": "直播原生适配异常：" + repr(e)[:120]}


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
    if not result.get("ok"):
        return "原生适配未命中：%s" % (result.get("error") or "")
    if result.get("live"):
        return "原生适配命中直播：%s（HLS %d 路 / FLV %d 路）" % (
            result.get("title") or result.get("id") or "", len(result.get("hls") or []), len(result.get("flv") or []))
    s = best_stream(result)
    if not s:
        return "原生适配未返回可用流"
    return "原生适配命中：%s（%s%s）" % (
        result.get("title") or "", s.get("quality") or "默认画质",
        (" · " + result.get("author")) if result.get("author") else "")