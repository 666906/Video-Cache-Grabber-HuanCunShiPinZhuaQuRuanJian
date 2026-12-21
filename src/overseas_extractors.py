# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""海外站点原生提取 / 兜底适配（v4.3.0）。

定位：海外站点的**第一引擎仍然是 yt-dlp 完整提取器**（多清晰度 DASH、字幕、播放列表
由 yt-dlp 上游持续维护）。本模块把此前 v4.2.0 只做了「站点注册表 + yt-dlp」的海外站点，
按开源上游项目的真实方案补齐为**二级原生提取/回退层**：

  · iawia002/lux（MIT）：YouTube / X / Facebook / Instagram / TikTok / Vimeo /
    Reddit / Pinterest / Tumblr / VK / Odysee / BitChute / Rumble / Threads 的页面/接口解析；
  · Evil0ctal/Douyin_TikTok_Download_API（Apache-2.0）：TikTok Web 单作品详情接口 +
    x-dynosaur / x-gnarly / x-bogus 签名（tiktok_sign.py），以及直播房间接口字段解析；
  · ihmily/DouyinLiveRecorder（MIT）：YouTube / Twitch / TikTok / SOOP / CHZZK /
    Showroom / TwitCasting / 17LIVE / LangLive / Picarto / Shopee Live 海外直播；
  · yt-dlp（Unlicense）：运行时第一提取引擎；本模块仅在 yt-dlp 失败时接管或处理其
    没有提取器的站点（Threads / Kwai / Triller；OK.ru 原生优先，yt-dlp OdnoklassnikiIE 兜底）。

另外补了：
  · OK.ru（API metadata + 页面 flashvars metadata 双路解析）、Kwai、Triller 的原生解析（内置 yt-dlp 无提取器）；
  · 对任意海外网页的通用兜底（JSON-LD VideoObject / og:video / <video><source> / HLS/MP4）；
  · 所有请求只读取站点本就公开返回给普通播放器的页面/接口数据，不破解 DRM、不绕过付费墙、
    登录或验证码；任何异常都返回 ok=False，由调用方给出明确错误并保留 yt-dlp 原始信息。

上游许可与修改说明见 THIRD_PARTY_NOTICES.md 与 licenses/。
"""
import html as _html
import json
import random
import re
import urllib.parse

try:
    import tiktok_sign as _tiktok_sign
except Exception:  # pragma: no cover - 裁剪包或单测环境
    _tiktok_sign = None

_DESKTOP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
_MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
# lux twitter.go 中公开的 Twitter Web 应用 Bearer（仅作为视频配置接口兜底）
_TWITTER_BEARER = ("AAAAAAAAAAAAAAAAAAAAAIK1zgAAAAAA2tUWuhGZ2JceoId5GwYWU5GspY4%3D"
                   "Uq7gzFoCZs1QfwGoVdvSac3IniczZEYXIcDyumCauIXpcAPorE")
_TWITCH_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"
_TWITCH_RESERVED = {
    "directory", "downloads", "pricing", "turbo", "login", "signup", "settings", "search",
    "prime", "wallet", "inventory", "friends", "messages", "subscriptions", "team", "jobs",
    "brand", "creators", "legal", "privacy", "terms", "store", "blog", "support", "videos",
    "clips", "vod", "podcast",
}
_JSON_LD_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.I | re.S)
_MEDIA_URL_RE = re.compile(
    r'https?:\\?/\\?/[^\s"\'<>\\]+?\.(?:mp4|m3u8|mpd|webm|flv|mov)(?:\?[^\s"\'<>\\]*)?', re.I)


# ======================================================================
# 通用工具
# ======================================================================
def _unescape(value):
    """还原 HTML/JS/JSON 中常见的 URL 转义（不改变签名查询串的既有编码）。"""
    s = str(value or "").strip()
    if not s:
        return ""
    try:
        s = s.replace("\\u002F", "/").replace("\\u002f", "/").replace("\\/", "/")
        s = s.replace("\\u0026", "&").replace("\\u003D", "=").replace("\\u003d", "=")
        s = s.replace("\\u003F", "?").replace("\\u003f", "?")
        if "\\u" in s:
            s = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), s)
    except Exception:
        pass
    s = _html.unescape(s).replace('\\"', '"')
    if s.startswith("//"):
        s = "https:" + s
    return s.strip()


def _to_int(value, default=0):
    try:
        if value is None or value == "":
            return default
        return int(float(value))
    except Exception:
        return default


def _ext_of(url):
    try:
        path = urllib.parse.urlsplit(str(url or "")).path.lower()
    except Exception:
        path = str(url or "").lower().split("?", 1)[0]
    for ext in (".m3u8", ".mp4", ".mpd", ".webm", ".flv", ".mov", ".mkv", ".ts",
                ".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac",
                ".jpg", ".jpeg", ".png", ".webp", ".gif"):
        if path.endswith(ext):
            return ext
    return ".mp4"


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
    m = re.search(r"(\d{3,4})\s*[xX]\s*(\d{3,4})", s)
    if m:
        return min(int(m.group(1)), int(m.group(2)))
    m = re.search(r"(?:^|[^0-9])(\d{3,4})(?:[^0-9]|$)", s)
    if m:
        return int(m.group(1))
    return 0


def _mk_stream(url, quality="", height=0, ext="", size=0, backup=None, referer="",
               origin="", headers=None, user_agent=""):
    u = _unescape(url)
    if u.startswith("//"):
        u = "https:" + u
    if not u or not u.startswith(("http://", "https://")):
        return None
    h = _height_of(quality, height)
    ext_l = str(ext or "").lower()
    if not ext_l.startswith("."):
        ext_l = "." + ext_l if ext_l else _ext_of(u)
    if ext_l not in (".mp4", ".m3u8", ".webm", ".flv", ".mov", ".mkv", ".ts",
                     ".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac",
                     ".jpg", ".jpeg", ".png", ".webp", ".gif", ".mpd"):
        ext_l = _ext_of(u)
    bks = []
    for item in (backup or []):
        bu = _unescape(item)
        if bu and bu.startswith(("http://", "https://")) and bu != u and bu not in bks:
            bks.append(bu)
    return {
        "url": u,
        "quality": str(quality or (("%dP" % h) if h else "默认画质")),
        "height": h,
        "ext": ext_l,
        "size": _to_int(size),
        "backup": bks[:4],
        "referer": str(referer or ""),
        "origin": str(origin or ""),
        "user_agent": str(user_agent or ""),
        "headers": dict(headers or {}),
    }


def _sort_streams(streams):
    out = []
    seen = set()
    for s in streams or []:
        if not isinstance(s, dict) or not s.get("url"):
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
        entries = [{"title": title, "author": author, "id": vid, "duration": 0,
                    "streams": _sort_streams(streams or [])}]
    res = {"ok": True, "site": site, "title": title, "author": author, "id": vid,
           "entries": entries}
    if extra:
        res.update(extra)
    return res


def _fail(site, error):
    return {"ok": False, "site": site, "error": str(error or "未命中")[:160], "entries": []}


def _balanced_json(text, start):
    if not text or start is None or start < 0 or start >= len(text) or text[start] not in "{[":
        return ""
    open_ch = text[start]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 0
    instr = False
    esc = False
    limit = min(len(text), start + 4_000_000)
    for i in range(start, limit):
        c = text[i]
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
                return text[start:i + 1]
    return ""


def _json_after_marker(text, marker, limit=8):
    if not text or not marker:
        return None
    idx = text.find(marker)
    tries = 0
    while idx >= 0 and tries < limit:
        tries += 1
        candidates = []
        for ch in ("{", "["):
            p = text.find(ch, idx + len(marker), idx + len(marker) + 600)
            if p >= 0:
                candidates.append(p)
        for p in sorted(candidates):
            blk = _balanced_json(text, p)
            if not blk:
                continue
            for variant in (blk, re.sub(r"(?<=[:\[,]\s)undefined\b", "null", blk),
                            blk.replace("undefined", "null")):
                try:
                    return json.loads(variant)
                except Exception:
                    continue
        idx = text.find(marker, idx + 1)
    return None


def _walk(obj, depth=0, max_depth=12):
    if depth > max_depth:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k, v
            if isinstance(v, (dict, list)):
                for x in _walk(v, depth + 1, max_depth):
                    yield x
    elif isinstance(obj, list):
        for v in obj[:60]:
            if isinstance(v, (dict, list)):
                for x in _walk(v, depth + 1, max_depth):
                    yield x


def _meta_content(html, key):
    key_l = key.lower()
    for m in re.finditer(r"<meta\b[^>]*>", html or "", re.I):
        tag = m.group(0)
        if key_l not in tag.lower():
            continue
        cm = re.search(r'content\s*=\s*["\']([^"\']+)["\']', tag, re.I)
        if cm:
            return _unescape(cm.group(1))
    return ""


def _chrome_title(html):
    t = _meta_content(html, "og:title")
    if t:
        return t
    m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.I | re.S)
    if m:
        return _html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
    return ""


def _json_ld_blocks(html):
    out = []
    for raw in _JSON_LD_RE.findall(html or ""):
        try:
            obj = json.loads(_unescape(raw))
        except Exception:
            try:
                obj = json.loads(raw)
            except Exception:
                continue
        if isinstance(obj, list):
            out.extend([x for x in obj if isinstance(x, (dict, list))])
        elif isinstance(obj, dict):
            out.append(obj)
    return out


def _json_ld_video_objects(html):
    out = []

    def visit(obj, depth=0):
        if depth > 8:
            return
        if isinstance(obj, list):
            for x in obj:
                visit(x, depth + 1)
        elif isinstance(obj, dict):
            typ = obj.get("@type") or obj.get("type") or ""
            types = typ if isinstance(typ, list) else [typ]
            if any(str(x).lower() in ("videoobject", "video", "clip", "movie")
                   for x in types) or obj.get("contentUrl"):
                if obj.get("contentUrl") or obj.get("videoUrl") or obj.get("embedUrl"):
                    out.append(obj)
            for key in ("@graph", "mainEntity", "itemListElement"):
                if key in obj:
                    visit(obj[key], depth + 1)

    for block in _json_ld_blocks(html):
        visit(block)
    return out


def _m3u8_variants(text, base_url):
    """从 HLS 主清单解析出按清晰度排序的子清单 URL；无变体返回 []。"""
    if not text or "#EXT-X-STREAM-INF" not in text.upper():
        return []
    rows = []
    lines = [ln.strip() for ln in text.splitlines()]
    pending = None
    for ln in lines:
        if not ln:
            continue
        if ln.startswith("#EXT-X-STREAM-INF"):
            h = 0
            m = re.search(r"RESOLUTION=\d+x(\d+)", ln, re.I)
            if m:
                h = int(m.group(1))
            nm = re.search(r'NAME="([^"]+)"', ln)
            label = nm.group(1) if nm else ""
            pending = (h or _height_of(label), label)
            continue
        if ln.startswith("#"):
            continue
        if pending is not None:
            u = _unescape(urllib.parse.urljoin(base_url, ln))
            if u.startswith(("http://", "https://")):
                rows.append((pending[0], pending[1], u))
            pending = None
    rows.sort(key=lambda x: -(x[0] or 0))
    out = []
    seen = set()
    for _h, _l, u in rows:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _url_from_holder(node):
    """TikTok/抖音的 playAddr 既可能是字符串，也可能是 {urlList:[...]}。"""
    urls = []

    def take(x):
        if isinstance(x, str):
            u = _unescape(x)
            if u.startswith(("http://", "https://")) and u not in urls:
                urls.append(u)
        elif isinstance(x, dict):
            for key in ("urlList", "UrlList", "url", "Url", "playAddr", "PlayAddr"):
                if key in x:
                    take(x[key])
        elif isinstance(x, list):
            for it in x:
                take(it)

    take(node)
    return urls


def _cookie_dict(ctx, http):
    ck = {}
    raw = ""
    try:
        raw = http.cookie_string() or ""
    except Exception:
        raw = ""
    for part in (raw + ";" + str(ctx.cookie or "")).split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip():
                ck[k.strip()] = v.strip()
    return ck



def _get_json(http, url, **kw):
    """兼容 _Http.get_json 的 (status, final_url, json) 与测试桩的 (status, json)。"""
    r = http.get_json(url, **kw)
    if isinstance(r, tuple):
        if len(r) >= 3:
            return r[0], r[2]
        if len(r) == 2:
            return r[0], r[1]
    return 0, None


def _post_json(http, url, **kw):
    r = http.post_json(url, **kw)
    if isinstance(r, tuple):
        if len(r) >= 3:
            return r[0], r[2]
        if len(r) == 2:
            return r[0], r[1]
    return 0, None


# ======================================================================
# 1. YouTube（页面内嵌 ytInitialPlayerResponse / DLR 直播读取）
# ======================================================================
def _yt_video_id(url):
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        host = (p.hostname or "").lower()
        path = p.path or ""
        q = urllib.parse.parse_qs(p.query or "")
    except Exception:
        return ""
    if host == "youtu.be":
        return path.strip("/").split("/")[0]
    for key in ("v", "video_id"):
        for v in q.get(key, []):
            if re.fullmatch(r"[0-9A-Za-z_-]{11}", v or ""):
                return v
    for prefix in ("/shorts/", "/live/", "/embed/", "/v/"):
        if path.startswith(prefix):
            cand = path[len(prefix):].strip("/").split("/")[0]
            if re.fullmatch(r"[0-9A-Za-z_-]{11}", cand or ""):
                return cand
    return ""


def _yt_player(html):
    if not html:
        return None
    for marker in ("ytInitialPlayerResponse =", "ytInitialPlayerResponse="):
        j = _json_after_marker(html, marker, limit=2)
        if isinstance(j, dict) and (j.get("streamingData") or j.get("videoDetails")
                                    or j.get("playabilityStatus")):
            return j
    return None


def _yt_streams_from_player(player, referer="https://www.youtube.com/"):
    streams = []
    sd = player.get("streamingData") if isinstance(player, dict) else None
    if not isinstance(sd, dict):
        sd = {}
    title = ""
    author = ""
    vid = ""
    vd = player.get("videoDetails") if isinstance(player, dict) else None
    if isinstance(vd, dict):
        title = str(vd.get("title") or "")
        author = str(vd.get("author") or "")
        vid = str(vd.get("videoId") or "")
    # 渐进式格式（带音轨）
    for f in (sd.get("formats") or []):
        if not isinstance(f, dict) or not f.get("url") or f.get("signatureCipher"):
            continue
        ac = str(f.get("acodec") or "").lower()
        if ac == "none":
            continue
        mime = str(f.get("mimeType") or "")
        ext = ".mp4" if "mp4" in mime else _ext_of(f.get("url"))
        if ext not in (".mp4", ".webm", ".m3u8"):
            ext = ".mp4"
        q = str(f.get("qualityLabel") or f.get("quality") or "")
        h = _to_int(f.get("height"))
        s = _mk_stream(f.get("url"), quality=q, height=h, ext=ext,
                       size=_to_int(f.get("contentLength")), referer=referer,
                       origin="https://www.youtube.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    # HLS 清单（直播/部分视频有音视频合一）
    hm = sd.get("hlsManifestUrl")
    if hm:
        s = _mk_stream(hm, quality="HLS", ext=".m3u8", referer=referer,
                       origin="https://www.youtube.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    # 自适应格式里若只有 video-only，则仅在没有任何带音轨格式时作为最后手段
    if not streams:
        for f in (sd.get("adaptiveFormats") or []):
            if not isinstance(f, dict) or not f.get("url") or f.get("signatureCipher"):
                continue
            ac = str(f.get("acodec") or "").lower()
            vc = str(f.get("vcodec") or "").lower()
            if ac != "none" or vc == "none" or not vc:
                continue
            q = str(f.get("qualityLabel") or f.get("quality") or "")
            s = _mk_stream(f.get("url"), quality=(q + " 仅视频"), height=_to_int(f.get("height")),
                           ext=".mp4", size=_to_int(f.get("contentLength")),
                           referer=referer, origin="https://www.youtube.com",
                           user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
                break
    return streams, title, author, vid


def _ex_youtube(url, ctx):
    site = "youtube"
    vid = _yt_video_id(url)
    if not vid:
        return _fail(site, "无法从链接识别 YouTube 视频 ID")
    http = ctx.http(referer="https://www.youtube.com/", cookie=ctx.cookie)
    watch = "https://www.youtube.com/watch?v=%s&hl=en&bpctr=9999999999&has_verified=1" % vid
    st, final_url, html = http.get_text(watch, max_bytes=3_500_000)
    player = _yt_player(html)
    if not isinstance(player, dict):
        return _fail(site, "YouTube 页面人机验证/同意页/区域限制，未拿到内嵌 playerResponse")
    streams, title, author, player_vid = _yt_streams_from_player(player)
    if not streams:
        ps = player.get("playabilityStatus") if isinstance(player.get("playabilityStatus"), dict) else {}
        reason = str(ps.get("reason") or ps.get("status") or "")
        if reason:
            return _fail(site, "YouTube 未返回可下载渐进格式：%s" % reason[:90])
        return _fail(site, "YouTube 页面未包含可下载的渐进格式（可能仅 DASH 分离流）")
    return _ok(site, title=title or ("YouTube " + (player_vid or vid)),
               author=author, vid=player_vid or vid, streams=streams,
               extra={"engine": "youtube_lux_dlr"})


def _live_youtube(url, ctx):
    site = "youtube"
    http = ctx.http(referer="https://www.youtube.com/", cookie=ctx.cookie)
    st, final_url, html = http.get_text(url, max_bytes=3_500_000)
    vid = _yt_video_id(final_url) or _yt_video_id(url)
    player = _yt_player(html)
    if not isinstance(player, dict):
        return _fail(site, "YouTube 直播页未拿到内嵌 playerResponse")
    vd = player.get("videoDetails") if isinstance(player.get("videoDetails"), dict) else {}
    is_live = bool(vd.get("isLive")) or bool((player.get("playabilityStatus") or {}).get("liveStreamability"))
    if not is_live:
        return _fail(site, "YouTube 当前未开播或这是普通点播视频")
    sd = player.get("streamingData") if isinstance(player.get("streamingData"), dict) else {}
    hls_url = str(sd.get("hlsManifestUrl") or "")
    if not hls_url:
        return _fail(site, "YouTube 直播未返回 hlsManifestUrl")
    variants = []
    try:
        _st, _fu, manifest = http.get_text(hls_url, max_bytes=300_000)
        variants = _m3u8_variants(manifest, hls_url)
    except Exception:
        variants = []
    hls = variants or [hls_url]
    return {
        "ok": True, "site": site, "live": True, "id": vid,
        "title": str(vd.get("title") or ("YouTube Live " + vid)),
        "author": str(vd.get("author") or ""), "hls": hls, "flv": [], "entries": [],
        "headers": {"referer": "https://www.youtube.com/", "user_agent": _DESKTOP_UA},
        "engine": "youtube_lux_dlr_live",
    }


# ======================================================================
# 2. X / Twitter（lux API 配置接口 + 页面兜底）
# ======================================================================
def _ex_x(url, ctx):
    site = "x"
    m = re.search(r"/status(?:es)?/(\d+)", str(url or ""))
    if not m:
        return _fail(site, "无法从链接识别推文 ID")
    tid = m.group(1)
    http = ctx.http(referer="https://x.com/", cookie=ctx.cookie)
    streams = []
    title = ""
    author = ""
    # lux 方案：呼叫公开的推文视频配置接口
    try:
        api = "https://api.twitter.com/1.1/videos/tweet/config/%s.json" % tid
        st, j = _get_json(http, api, headers={
            "Authorization": "Bearer " + _TWITTER_BEARER,
            "Accept": "application/json",
        }, max_bytes=500_000)
        if isinstance(j, dict):
            urls = []

            def collect(obj, depth=0):
                if depth > 6:
                    return
                if isinstance(obj, dict):
                    for k, v in obj.items():
                        if k in ("playbackUrl", "url") and isinstance(v, str) \
                                and (".m3u8" in v or ".mp4" in v):
                            urls.append(v)
                        elif isinstance(v, (dict, list)):
                            collect(v, depth + 1)
                elif isinstance(obj, list):
                    for it in obj:
                        collect(it, depth + 1)

            collect(j)
            for u in urls:
                _h = _height_of(u)
                s = _mk_stream(u, quality=(("%dP" % _h) if _h else ""), height=_h,
                               ext=_ext_of(u), referer="https://x.com/",
                               origin="https://x.com", user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
            tr = j.get("track") if isinstance(j.get("track"), dict) else {}
            title = str(tr.get("contentId") or "") or title
    except Exception:
        pass
    # 页面兜底：og 标题 + video.twimg.com 直链
    try:
        st, _final, html = http.get_text(url, max_bytes=2_500_000)
        og_title = _meta_content(html, "og:title")
        if og_title:
            title = title or og_title
            author = og_title
        desc = _meta_content(html, "og:description")
        if desc and not title:
            title = desc[:120]
        cand = []
        for pat in (r"https?:\\?/\\?/video\.twimg\.com/[^\"'\s<>\\]+?\.(?:mp4|m3u8)[^\"'\s<>\\]*",
                    r"https?:\\?/\\?/[^\"'\s<>\\]+?\.twimg\.com/[^\"'\s<>\\]+?\.(?:mp4|m3u8)[^\"'\s<>\\]*"):
            for mm in re.finditer(pat, html or ""):
                cand.append(_unescape(mm.group(0)))
        for meta_key in ("og:video", "og:video:secure_url", "twitter:player:stream"):
            v = _meta_content(html, meta_key)
            if v:
                cand.append(v)
        for u in cand:
            if not u.startswith(("http://", "https://")):
                continue
            _h = _height_of(u)
            s = _mk_stream(u, quality=(("%dP" % _h) if _h else ""), height=_h,
                           ext=_ext_of(u), referer="https://x.com/",
                           origin="https://x.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    except Exception:
        pass
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "推文里没有可公开解析的视频（可能需登录或非视频推文）")
    return _ok(site, title=title or ("X 视频 " + tid), author=author, vid=tid,
               streams=streams, extra={"engine": "x_lux"})


# ======================================================================
# 3. Facebook（lux playable_url 解析 + HD 字段扩展）
# ======================================================================
def _ex_facebook(url, ctx):
    site = "facebook"
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, final_url, html = http.get_text(url, max_bytes=3_000_000)
    title = _chrome_title(html)
    streams = []
    keys = [
        ("playable_url_quality_hd", "HD"),
        ("browser_native_hd_url", "HD"),
        ("hd_src_no_ratelimit", "HD"),
        ("playable_url", "SD"),
        ("browser_native_sd_url", "SD"),
        ("sd_src_no_ratelimit", "SD"),
        ("hd_src", "HD"),
        ("sd_src", "SD"),
    ]
    for key, q in keys:
        for m in re.finditer(r'"%s"\s*:\s*"((?:[^"\\]|\\.)+)"' % re.escape(key), html or ""):
            u = _unescape(m.group(1))
            if not u.startswith(("http://", "https://")):
                continue
            s = _mk_stream(u, quality=q, height=(720 if q == "HD" else 0),
                           ext=_ext_of(u), referer="https://www.facebook.com/",
                           origin="https://www.facebook.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    # 页面里的 video_url / og:video 再兜一层
    for pat in (r'<meta[^>]+property="og:video(?::url|:secure_url)?"[^>]+content="([^"]+)"',
                r'"video_url"\s*:\s*"((?:[^"\\]|\\.)+)"'):
        for m in re.finditer(pat, html or "", re.I):
            u = _unescape(m.group(1))
            s = _mk_stream(u, ext=_ext_of(u), referer="https://www.facebook.com/",
                           origin="https://www.facebook.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "Facebook 页面未返回可公开播放的视频地址（可能需登录/私密/非视频）")
    vid = ""
    mm = re.search(r"/(?:videos|reel|watch)/?(?:v=)?(\d{5,})", final_url or url or "")
    if mm:
        vid = mm.group(1)
    return _ok(site, title=title or "Facebook 视频", vid=vid, streams=streams,
               extra={"engine": "facebook_lux"})


# ======================================================================
# 4. Instagram（lux embed 页面 gql_data + 页面兜底）
# ======================================================================
def _ig_from_media(shortcode_media, referer="https://www.instagram.com/"):
    streams = []
    title = ""
    author = ""
    if not isinstance(shortcode_media, dict):
        return streams, title, author
    cap = shortcode_media.get("edge_media_to_caption")
    if isinstance(cap, dict):
        edges = cap.get("edges") or []
        if edges and isinstance(edges[0], dict):
            node = edges[0].get("node") if isinstance(edges[0].get("node"), dict) else {}
            title = str(node.get("text") or "")[:160]
    owner = shortcode_media.get("owner") if isinstance(shortcode_media.get("owner"), dict) else {}
    author = str(owner.get("username") or "")
    vids = []

    def add_video(u, h=0, q=""):
        s = _mk_stream(u, quality=q, height=h, ext=_ext_of(u), referer=referer,
                       origin="https://www.instagram.com", user_agent=_DESKTOP_UA)
        if s:
            vids.append(s)

    if shortcode_media.get("is_video") and shortcode_media.get("video_url"):
        add_video(shortcode_media.get("video_url"), _to_int(shortcode_media.get("dimensions", {}).get("height"))
                  if isinstance(shortcode_media.get("dimensions"), dict) else 0)
    side = shortcode_media.get("edge_sidecar_to_children")
    if isinstance(side, dict):
        for edge in side.get("edges") or []:
            node = edge.get("node") if isinstance(edge, dict) else None
            if isinstance(node, dict) and node.get("video_url"):
                add_video(node.get("video_url"))
    return vids, title, author


def _ex_instagram(url, ctx):
    site = "instagram"
    m = re.search(r"/(p|reel|reels|tv)/([A-Za-z0-9_-]+)", str(url or ""))
    if not m:
        return _fail(site, "无法从链接识别 Instagram 短码")
    kind = "reel" if m.group(1) in ("reel", "reels") else m.group(1)
    code = m.group(2)
    http = ctx.http(referer="https://www.instagram.com/", cookie=ctx.cookie)
    streams = []
    title = ""
    author = ""
    # lux 方案：embed/captioned 页面中的 gql_data
    for embed_kind in (kind, "p"):
        try:
            embed_url = "https://www.instagram.com/%s/%s/embed/captioned/" % (embed_kind, code)
            st, _f, html = http.get_text(embed_url, max_bytes=2_500_000)
        except Exception:
            continue
        if not html:
            continue
        un = html.replace('\\"', '"').replace("\\/", "/")
        data_obj = None
        for marker in ('"gql_data":', '"gql_data": '):
            data_obj = _json_after_marker(un, marker, limit=4)
            if isinstance(data_obj, dict):
                break
        if not isinstance(data_obj, dict):
            ctx_json = _json_after_marker(un, '"contextJSON":', limit=2)
            if isinstance(ctx_json, dict):
                data_obj = ctx_json
        media_obj = None
        if isinstance(data_obj, dict):
            media_obj = data_obj.get("shortcode_media")
            if not isinstance(media_obj, dict):
                for _k, v in _walk(data_obj):
                    if isinstance(v, dict) and ("shortcode_media" in v or "video_url" in v):
                        media_obj = v.get("shortcode_media") if isinstance(v.get("shortcode_media"), dict) else v
                        break
        if isinstance(media_obj, dict):
            got, t, a = _ig_from_media(media_obj)
            streams.extend(got)
            title = title or t
            author = author or a
            if streams:
                break
        # embed 页面里偶有直接 video_url 字段
        for mm in re.finditer(r'"video_url"\s*:\s*"((?:[^"\\]|\\.)+)"', un):
            s = _mk_stream(_unescape(mm.group(1)), ext=".mp4",
                           referer="https://www.instagram.com/",
                           origin="https://www.instagram.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
        if streams:
            break
    # 主页面兜底（公开内容）
    if not streams:
        try:
            st, final_u, html = http.get_text(url, max_bytes=3_000_000)
            title = title or _meta_content(html, "og:title") or _chrome_title(html)
            for pat in (r'<meta[^>]+property="og:video"[^>]+content="([^"]+)"',
                        r'"video_url"\s*:\s*"((?:[^"\\]|\\.)+)"',
                        r'"video_versions"\s*:\s*\[\s*\{[^}]*?"url"\s*:\s*"((?:[^"\\]|\\.)+)"'):
                for mm in re.finditer(pat, html or "", re.I | re.S):
                    s = _mk_stream(_unescape(mm.group(1)), ext=".mp4",
                                   referer="https://www.instagram.com/",
                                   origin="https://www.instagram.com", user_agent=_DESKTOP_UA)
                    if s:
                        streams.append(s)
        except Exception:
            pass
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "Instagram 未解析到公开视频（可能是私密账号/仅图片/需登录）")
    return _ok(site, title=title or ("Instagram " + code), author=author, vid=code,
               streams=streams, extra={"engine": "instagram_lux"})


# ======================================================================
# 5. TikTok（DTDA Web 签名详情接口 + lux 页面兜底 + 直播）
# ======================================================================
def _tiktok_wid_from_html(html):
    """从页面 __UNIVERSAL_DATA_FOR_REHYDRATION__ 里读取当前会话的 wid。

    DTDA 实测：TikTok 会把视频直链绑定到请求时用的 device_id 与当前 tt_chain_token 上，
    随机 device_id 拿到的直链常常 403；优先使用页面 stated 的 webapp.app-context.wid。"""
    if not html:
        return ""
    obj = _json_after_marker(html, "__UNIVERSAL_DATA_FOR_REHYDRATION__", limit=2)
    if isinstance(obj, dict):
        scope = obj.get("__DEFAULT_SCOPE__") if isinstance(obj.get("__DEFAULT_SCOPE__"), dict) else {}
        app_ctx = scope.get("webapp.app-context") if isinstance(scope.get("webapp.app-context"), dict) else {}
        wid = app_ctx.get("wid")
        if isinstance(wid, (str, int)) and str(wid).strip().isdigit():
            return str(wid).strip()
    m = re.search(r'"wid"\s*:\s*"?(\d{15,22})"?', html or "")
    return m.group(1) if m else ""


def _tiktok_base_pairs(device_id=""):
    if not device_id:
        rng = random.SystemRandom()
        device_id = str(rng.randint(1, 9)) + "".join(str(rng.randint(0, 9)) for _ in range(18))
    return [
        ("aid", "1988"),
        ("app_language", "en"),
        ("app_name", "tiktok_web"),
        ("browser_language", "en-US"),
        ("browser_name", "Mozilla"),
        ("browser_online", "true"),
        ("browser_platform", "Win32"),
        ("browser_version", "5.0 (Windows)"),
        ("channel", "tiktok_web"),
        ("cookie_enabled", "true"),
        ("device_id", device_id),
        ("device_platform", "web_pc"),
        ("focus_state", "true"),
        ("from_page", "user"),
        ("history_len", "4"),
        ("is_fullscreen", "false"),
        ("is_page_visible", "true"),
        ("language", "en"),
        ("os", "windows"),
        ("priority_region", "US"),
        ("referer", ""),
        ("region", "US"),
        ("root_referer", "https://www.tiktok.com/"),
        ("screen_height", "1080"),
        ("screen_width", "1920"),
        ("tz_name", "America/Los_Angeles"),
        ("webcast_language", "en"),
    ]


def _tiktok_signed_get(ctx, http, endpoint, pairs, timeout=None):
    if _tiktok_sign is None:
        return None, "缺少 TikTok 签名模块"
    cookies = _cookie_dict(ctx, http)
    ms_token = cookies.get("msToken") or ""
    try:
        query, _added = _tiktok_sign.sign(list(pairs), _DESKTOP_UA, ms_token=ms_token)
    except Exception as e:
        return None, "TikTok 签名失败：" + type(e).__name__
    url = endpoint + ("&" if "?" in endpoint else "?") + query
    hdrs = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.tiktok.com/",
        "User-Agent": _DESKTOP_UA,
    }
    if cookies:
        hdrs["Cookie"] = "; ".join("%s=%s" % (k, v) for k, v in cookies.items())
    try:
        st, j = _get_json(http, url, headers=hdrs, timeout=timeout or ctx.timeout, max_bytes=2_000_000)
    except Exception as e:
        return None, "TikTok 接口请求异常：" + type(e).__name__
    if st == 200 and isinstance(j, dict):
        return j, ""
    if isinstance(j, dict) and (j.get("statusCode") not in (None, 0)):
        return j, "statusCode=%s" % j.get("statusCode")
    return j, "HTTP %s" % st


def _tiktok_streams_from_video(video, referer="https://www.tiktok.com/"):
    streams = []
    if not isinstance(video, dict):
        return streams
    try:
        height = _to_int(video.get("height"))
    except Exception:
        height = 0
    try:
        size0 = _to_int(video.get("size"))
    except Exception:
        size0 = 0
    play = _url_from_holder(video.get("playAddr")) or _url_from_holder(video.get("playAddrStruct"))
    download = _url_from_holder(video.get("downloadAddr"))
    main_urls = play or download
    if main_urls:
        s = _mk_stream(main_urls[0], quality=(("%dP" % height) if height else "原画"),
                       height=height, ext=".mp4", size=size0, backup=main_urls[1:],
                       referer=referer, origin="https://www.tiktok.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    for gear in (video.get("bitrateInfo") or []):
        if not isinstance(gear, dict):
            continue
        addr = gear.get("PlayAddr") or gear.get("playAddr") or {}
        urls = _url_from_holder(addr)
        if not urls:
            continue
        br = 0
        try:
            br = _to_int(gear.get("Bitrate"))
        except Exception:
            br = 0
        try:
            gsize = _to_int(addr.get("DataSize")) if isinstance(addr, dict) else 0
        except Exception:
            gsize = 0
        q = (("%dP" % height) if height else "") + ((" %dkbps" % (br // 1000)) if br else "")
        s = _mk_stream(urls[0], quality=q or "原画", height=height, ext=".mp4",
                       size=gsize, backup=urls[1:], referer=referer,
                       origin="https://www.tiktok.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    return streams


def _tiktok_item_to_result(item, engine="tiktok_dtda"):
    if not isinstance(item, dict):
        return _fail("tiktok", "TikTok itemStruct 为空")
    video = item.get("video") if isinstance(item.get("video"), dict) else {}
    streams = _sort_streams(_tiktok_streams_from_video(video))
    if not streams:
        return _fail("tiktok", "TikTok 作品未返回可播放地址（图文作品或需要登录）")
    author_obj = item.get("author") if isinstance(item.get("author"), dict) else {}
    title = str(item.get("desc") or item.get("title") or "")
    author = str(author_obj.get("nickname") or author_obj.get("uniqueId") or "")
    vid = str(item.get("id") or "")
    return _ok("tiktok", title=title or ("TikTok " + vid), author=author, vid=vid,
               streams=streams, extra={"engine": engine})


def _tiktok_find_item(obj):
    if not isinstance(obj, (dict, list)):
        return None

    def looks_item(d):
        if not isinstance(d, dict):
            return False
        v = d.get("video")
        return isinstance(v, dict) and any(k in v for k in ("playAddr", "downloadAddr", "bitrateInfo"))

    if looks_item(obj):
        return obj
    for _k, v in _walk(obj):
        if looks_item(v):
            return v
    return None


def _tiktok_page_parse(html, vid="", final_url="https://www.tiktok.com/"):
    if not html:
        return _fail("tiktok", "TikTok 页面为空")
    item = None
    for marker in ("__UNIVERSAL_DATA_FOR_REHYDRATION__", "SIGI_STATE", "window['SIGI_STATE']"):
        obj = _json_after_marker(html, marker, limit=2)
        if isinstance(obj, (dict, list)):
            item = _tiktok_find_item(obj)
            if item:
                break
    if item:
        res = _tiktok_item_to_result(item, engine="tiktok_lux_page")
        if res.get("ok"):
            return res
    streams = []
    title = _chrome_title(html)
    for key in ("downloadAddr", "playAddr"):
        for mm in re.finditer(r'"%s"\s*:\s*"((?:[^"\\]|\\.)+)"' % key, html):
            u = _unescape(mm.group(1))
            s = _mk_stream(u, ext=".mp4", referer="https://www.tiktok.com/",
                           origin="https://www.tiktok.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    for mm in re.finditer(r'"desc"\s*:\s*"((?:[^"\\]|\\.)*)"', html):
        cand = _unescape(mm.group(1))
        if cand and len(cand) > 2 and cand != "TikTok - Make Your Day":
            title = title or cand
            break
    streams = _sort_streams(streams)
    if not streams:
        return _fail("tiktok", "TikTok 页面未解析到视频地址")
    return _ok("tiktok", title=title or ("TikTok " + str(vid)), vid=str(vid),
               streams=streams, extra={"engine": "tiktok_lux_page"})


def _ex_tiktok(url, ctx):
    site = "tiktok"
    http = ctx.http(referer="https://www.tiktok.com/", cookie=ctx.cookie)
    html = ""
    final_url = str(url or "")
    try:
        st, final_url, html = http.get_text(url, max_bytes=2_500_000)
    except Exception:
        html = ""
    vid = ""
    for u in (final_url, str(url or "")):
        mm = re.search(r"/video/(\d{8,})", u or "")
        if mm:
            vid = mm.group(1)
            break
    if not vid and html:
        mm = re.search(r'"itemId"\s*:\s*"(\d{8,})"', html)
        if mm:
            vid = mm.group(1)
    api_err = ""
    if vid and _tiktok_sign is not None:
        wid = _tiktok_wid_from_html(html)
        if not wid:
            try:
                _st_h, _fu_h, home_html = http.get_text("https://www.tiktok.com/", max_bytes=2_500_000)
                wid = _tiktok_wid_from_html(home_html)
            except Exception:
                wid = ""
        pairs = _tiktok_base_pairs(wid)
        pairs.append(("itemId", vid))
        j, err = _tiktok_signed_get(ctx, http, "https://www.tiktok.com/api/item/detail/", pairs)
        if isinstance(j, dict):
            item = None
            info = j.get("itemInfo")
            if isinstance(info, dict) and isinstance(info.get("itemStruct"), dict):
                item = info.get("itemStruct")
            if item is None:
                item = _tiktok_find_item(j)
            if item:
                res = _tiktok_item_to_result(item, engine="tiktok_dtda")
                if res.get("ok"):
                    return res
                api_err = res.get("error") or ""
            else:
                api_err = "接口未返回 itemStruct"
        else:
            api_err = err or "接口未返回数据"
    res2 = _tiktok_page_parse(html, vid=vid, final_url=final_url)
    if res2.get("ok"):
        return res2
    detail = api_err or res2.get("error") or "未命中"
    return _fail(site, "TikTok 接口与页面解析均未命中（%s）" % detail[:100])


def _tiktok_live_urls_from_stream_data(stream_data):
    hls, flv = [], []
    if not stream_data:
        return hls, flv
    obj = stream_data
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except Exception:
            return hls, flv
    data = obj.get("data") if isinstance(obj, dict) else None
    if not isinstance(data, dict):
        return hls, flv
    order = ["origin", "uhd", "hd", "sd", "ld", "ao"]
    keys = [k for k in order if k in data] + [k for k in data if k not in order]
    for q in keys:
        ent = data.get(q)
        main = ent.get("main") if isinstance(ent, dict) else None
        if not isinstance(main, dict):
            continue
        for fmt, bucket in (("hls", hls), ("flv", flv)):
            u = main.get(fmt)
            if isinstance(u, str) and u.startswith(("http://", "https://")) and u not in bucket:
                bucket.append(u)
    return hls, flv


def _tiktok_live_parse_page(html):
    if not html:
        return _fail("tiktok", "TikTok 直播页为空")
    hls, flv = [], []
    for marker in ("__UNIVERSAL_DATA_FOR_REHYDRATION__", "SIGI_STATE"):
        obj = _json_after_marker(html, marker, limit=2)
        if not isinstance(obj, (dict, list)):
            continue

        def find_stream_data(o, depth=0):
            if depth > 12 or not isinstance(o, (dict, list)):
                return None
            if isinstance(o, dict):
                for key in ("stream_data", "streamData"):
                    if key in o:
                        got = _tiktok_live_urls_from_stream_data(o[key])
                        if got[0] or got[1]:
                            return o[key]
                for v in o.values():
                    if isinstance(v, (dict, list)):
                        got = find_stream_data(v, depth + 1)
                        if got is not None:
                            return got
            elif isinstance(o, list):
                for v in o:
                    got = find_stream_data(v, depth + 1)
                    if got is not None:
                        return got
            return None

        sd = find_stream_data(obj)
        if sd:
            hls, flv = _tiktok_live_urls_from_stream_data(sd)
            if hls or flv:
                break
    if not hls and not flv:
        for mm in re.finditer(
                r'https?:\\?/\\?/[^"\'\s<>\\]+?(?:\.m3u8|\.flv|pull[^"\'\s<>\\]*)[^"\'\s<>\\]*',
                html):
            u = _unescape(mm.group(0))
            if not u.startswith(("http://", "https://")):
                continue
            if ".m3u8" in u and u not in hls:
                hls.append(u)
            elif ".flv" in u and u not in flv:
                flv.append(u)
    if not hls and not flv:
        return _fail("tiktok", "TikTok 直播未开播或页面未返回流地址")
    title = _meta_content(html, "og:title") or _chrome_title(html) or "TikTok Live"
    return {"ok": True, "hls": hls, "flv": flv, "title": title, "author": ""}


def _live_tiktok(url, ctx):
    site = "tiktok"
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        path = p.path or ""
    except Exception:
        path = ""
    handle = ""
    rid = ""
    mm = re.search(r"/@([^/]+)/live", path)
    if mm:
        handle = mm.group(1)
    mr = re.search(r"/live/(\d{8,})", path)
    if mr:
        rid = mr.group(1)
    http = ctx.http(referer="https://www.tiktok.com/", cookie=ctx.cookie)
    html = ""
    try:
        st, _final, html = http.get_text(url, max_bytes=2_500_000)
    except Exception:
        html = ""
    api_err = ""
    if (handle or rid) and _tiktok_sign is not None:
        wid = _tiktok_wid_from_html(html)
        if not wid:
            try:
                _st_h, _fu_h, home_html = http.get_text("https://www.tiktok.com/", max_bytes=2_500_000)
                wid = _tiktok_wid_from_html(home_html)
            except Exception:
                wid = ""
        pairs = _tiktok_base_pairs(wid)
        if handle:
            pairs.append(("uniqueId", handle))
            pairs.append(("sourceType", "54"))
            j, err = _tiktok_signed_get(ctx, http, "https://www.tiktok.com/api-live/user/room/", pairs)
        else:
            pairs.append(("room_id", rid))
            j, err = _tiktok_signed_get(ctx, http, "https://webcast.tiktok.com/webcast/room/info/", pairs)
        if isinstance(j, dict):
            data = j.get("data") if isinstance(j.get("data"), dict) else {}
            if handle:
                user = data.get("user") if isinstance(data.get("user"), dict) else {}
                room = data.get("liveRoom") if isinstance(data.get("liveRoom"), dict) else {}
                owner = {}
                stream_node = room.get("streamData") if isinstance(room.get("streamData"), dict) else {}
                sd = ((stream_node.get("pull_data") or {}).get("stream_data")) or ""
                _live_id = handle
            else:
                room = data
                owner = room.get("owner") if isinstance(room.get("owner"), dict) else {}
                user = owner
                stream_node = room.get("stream_url") if isinstance(room.get("stream_url"), dict) else {}
                sdk = stream_node.get("live_core_sdk_data") if isinstance(stream_node.get("live_core_sdk_data"), dict) else {}
                sd = ((sdk.get("pull_data") or {}).get("stream_data")) or ""
                _live_id = str(owner.get("display_id") or rid)
            status = room.get("status")
            try:
                status_i = int(status)
            except Exception:
                status_i = 0
            if status_i != 2:
                api_err = "主播当前未开播"
            else:
                hls, flv = _tiktok_live_urls_from_stream_data(sd)
                if not hls and not flv and isinstance(stream_node, dict):
                    hls = [u for u in (stream_node.get("hls_pull_url_map") or {}).values()
                           if isinstance(u, str)] if isinstance(stream_node.get("hls_pull_url_map"), dict) else []
                    flv = [u for u in (stream_node.get("flv_pull_url") or {}).values()
                           if isinstance(u, str)] if isinstance(stream_node.get("flv_pull_url"), dict) else []
                if hls or flv:
                    title = str(room.get("title") or user.get("nickname") or ("TikTok Live @" + _live_id))
                    author = str(user.get("nickname") or (("@%s" % _live_id) if handle else _live_id))
                    return {"ok": True, "site": site, "live": True, "id": _live_id,
                            "title": title, "author": author, "hls": hls, "flv": flv,
                            "entries": [], "headers": {
                                "referer": ("https://www.tiktok.com/@%s/live" % handle) if handle else str(url),
                                "user_agent": _DESKTOP_UA},
                            "engine": "tiktok_dtda_live"}
                api_err = "接口未返回直播流"
        else:
            api_err = err or "接口未返回数据"
    res = _tiktok_live_parse_page(html)
    if res.get("ok"):
        return {"ok": True, "site": site, "live": True, "id": handle,
                "title": res.get("title") or ("TikTok Live " + handle),
                "author": res.get("author") or "", "hls": res.get("hls") or [],
                "flv": res.get("flv") or [], "entries": [],
                "headers": {"referer": str(url), "user_agent": _DESKTOP_UA},
                "engine": "tiktok_live_page"}
    return _fail(site, api_err or res.get("error") or "TikTok 直播未开播")


# ======================================================================
# 6. Vimeo（lux playerConfig）
# ======================================================================
def _ex_vimeo(url, ctx):
    site = "vimeo"
    p = urllib.parse.urlsplit(str(url or ""))
    path = p.path or ""
    vid = ""
    hash_ = ""
    mm = re.search(r"/(\d{5,})(?:/([0-9A-Za-z]+))?", path)
    if mm:
        vid = mm.group(1)
        hash_ = mm.group(2) or ""
    if not vid:
        return _fail(site, "无法从链接识别 Vimeo 视频 ID")
    q = urllib.parse.parse_qs(p.query or "")
    if not hash_:
        hash_ = (q.get("h") or [""])[0]
    player_url = "https://player.vimeo.com/video/%s" % vid + (("?h=" + hash_) if hash_ else "")
    http = ctx.http(referer="https://vimeo.com/", cookie=ctx.cookie)
    st, final_u, html = http.get_text(player_url, max_bytes=2_500_000)
    cfg = None
    for marker in ("window.playerConfig =", "playerConfig =", "window.config ="):
        j = _json_after_marker(html, marker, limit=3)
        if isinstance(j, dict) and ("request" in j or "video" in j):
            cfg = j
            break
    if not isinstance(cfg, dict):
        return _fail(site, "Vimeo playerConfig 未找到（可能被删除或限制嵌入）")
    streams = []
    req = cfg.get("request") if isinstance(cfg.get("request"), dict) else {}
    files = req.get("files") if isinstance(req.get("files"), dict) else {}
    for item in files.get("progressive") or []:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        qlabel = str(item.get("quality") or "")
        h = _to_int(item.get("height")) or _height_of(qlabel)
        s = _mk_stream(item.get("url"), quality=qlabel, height=h, ext=".mp4",
                       size=_to_int(item.get("size")), referer="https://vimeo.com/",
                       origin="https://vimeo.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    for kind, ext in (("hls", ".m3u8"), ("dash", ".mpd")):
        holder = files.get(kind)
        if not isinstance(holder, dict):
            continue
        cdns = holder.get("cdns") if isinstance(holder.get("cdns"), dict) else {}
        for name in ([holder.get("default_cdn")] if holder.get("default_cdn") else []) + list(cdns):
            ent = cdns.get(name) if isinstance(cdns.get(name), dict) else None
            u = ent.get("url") if ent else None
            if u:
                s = _mk_stream(u, quality=kind.upper(), ext=ext, referer="https://vimeo.com/",
                               origin="https://vimeo.com", user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
                    break
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "Vimeo 未返回可下载的 progressive/HLS 地址")
    video = cfg.get("video") if isinstance(cfg.get("video"), dict) else {}
    owner = video.get("owner") if isinstance(video.get("owner"), dict) else {}
    return _ok(site, title=str(video.get("title") or ("Vimeo " + vid)),
               author=str(owner.get("name") or ""), vid=vid, streams=streams,
               extra={"engine": "vimeo_lux"})


# ======================================================================
# 7. Reddit（lux 页面 + reddit_video JSON）
# ======================================================================
def _reddit_streams_from_video(rv):
    streams = []
    if not isinstance(rv, dict):
        return streams
    h = _to_int(rv.get("height"))
    hls = str(rv.get("hls_url") or "")
    fallback = str(rv.get("fallback_url") or "")
    if hls:
        s = _mk_stream(hls, quality=(("%dP HLS" % h) if h else "HLS"), height=h, ext=".m3u8",
                       referer="https://www.reddit.com/", origin="https://www.reddit.com",
                       user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    if fallback:
        s = _mk_stream(fallback, quality=(("%dP" % h) if h else "默认画质"), height=h,
                       ext=".mp4", referer="https://www.reddit.com/",
                       origin="https://www.reddit.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    return streams


def _ex_reddit(url, ctx):
    site = "reddit"
    mm = re.search(r"/(?:comments|video|v)/([a-zA-Z0-9]+)", str(url or ""))
    vid = mm.group(1) if mm else ""
    if not vid:
        return _fail(site, "无法从链接识别 Reddit 帖子 ID")
    http = ctx.http(referer="https://www.reddit.com/", cookie=ctx.cookie)
    streams = []
    title = ""
    author = ""
    # 公开 JSON 接口优先
    try:
        api = "https://www.reddit.com/comments/%s.json?raw_json=1" % vid
        st, j = _get_json(http, api, headers={"Accept": "application/json"}, max_bytes=3_000_000)
        if not isinstance(j, list) or not j:
            _st_old, _j_old = _get_json(http, "https://old.reddit.com/comments/%s.json?raw_json=1" % vid,
                                        headers={"Accept": "application/json"}, max_bytes=3_000_000)
            if isinstance(_j_old, list) and _j_old:
                j = _j_old
        if isinstance(j, list) and j:
            post = None
            try:
                post = j[0]["data"]["children"][0]["data"]
            except Exception:
                post = None
            if isinstance(post, dict):
                title = str(post.get("title") or "")
                author = str(post.get("author") or "")
                rv = None
                sm = post.get("secure_media")
                if isinstance(sm, dict) and isinstance(sm.get("reddit_video"), dict):
                    rv = sm.get("reddit_video")
                if rv is None:
                    m = post.get("media")
                    if isinstance(m, dict) and isinstance(m.get("reddit_video"), dict):
                        rv = m.get("reddit_video")
                if rv is not None:
                    streams.extend(_reddit_streams_from_video(rv))
                if post.get("is_video") and not streams:
                    cross = post.get("crosspost_parent_list") or []
                    for cp in cross if isinstance(cross, list) else []:
                        if isinstance(cp, dict):
                            sm2 = cp.get("secure_media")
                            if isinstance(sm2, dict) and isinstance(sm2.get("reddit_video"), dict):
                                streams.extend(_reddit_streams_from_video(sm2.get("reddit_video")))
                                break
    except Exception:
        pass
    # 页面 HTML 兜底（lux 正则）
    if not streams:
        try:
            st, _f, html = http.get_text(url, max_bytes=2_500_000)
            title = title or _chrome_title(html)
            hv = re.search(r"v\.redd\.it/([A-Za-z0-9]+)/HLSPlaylist", html or "")
            if hv:
                hls = "https://v.redd.it/%s/HLSPlaylist.m3u8" % hv.group(1)
                s = _mk_stream(hls, quality="HLS", ext=".m3u8", referer="https://www.reddit.com/",
                               origin="https://www.reddit.com", user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
            if not streams:
                mm2 = re.search(r"https://v\.redd\.it/([A-Za-z0-9]+)/DASH_720\.mp4", html or "")
                if mm2:
                    for res, part in (("1080p", "/DASH_1080.mp4"), ("720p", "/DASH_720.mp4"),
                                      ("480p", "/DASH_480.mp4"), ("360p", "/DASH_360.mp4")):
                        u = "https://v.redd.it/%s%s" % (mm2.group(1), part)
                        s = _mk_stream(u, quality=res, height=_height_of(res), ext=".mp4",
                                       referer="https://www.reddit.com/",
                                       origin="https://www.reddit.com", user_agent=_DESKTOP_UA)
                        if s:
                            streams.append(s)
            for mm2 in re.finditer(r'https:\\?/\\?/preview\.redd\.it/[^"\s]+?\.gif\?format=mp4[^"\s]*',
                                   html or ""):
                s = _mk_stream(_unescape(mm2.group(0)), ext=".mp4",
                               referer="https://www.reddit.com/", user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
                    break
        except Exception:
            pass
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "Reddit 帖子未返回可下载视频（可能是图片/外链/已删除）")
    return _ok(site, title=title or ("Reddit " + vid), author=author, vid=vid,
               streams=streams, extra={"engine": "reddit_lux_json"})


# ======================================================================
# 8. Pinterest（lux contentUrl 解析）
# ======================================================================
def _ex_pinterest(url, ctx):
    site = "pinterest"
    http = ctx.http(referer="https://www.pinterest.com/", cookie=ctx.cookie)
    st, final_u, html = http.get_text(url, max_bytes=2_500_000)
    title = _chrome_title(html)
    streams = []
    for mm in re.finditer(r'"contentUrl"\s*:\s*"(https?:[^"]+?\.(?:mp4|m3u8)(?:\?[^"]*)?)"', html or ""):
        u = _unescape(mm.group(1))
        h = _height_of(u)
        s = _mk_stream(u, quality=(("%dP" % h) if h else "默认画质"), height=h,
                       ext=_ext_of(u), referer="https://www.pinterest.com/",
                       origin="https://www.pinterest.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    for mm in re.finditer(r'https://v\d*\.pinimg\.com/videos/[^"\s]+?\.mp4', html or ""):
        s = _mk_stream(mm.group(0), ext=".mp4", referer="https://www.pinterest.com/",
                       origin="https://www.pinterest.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    for obj in _json_ld_video_objects(html):
        u = obj.get("contentUrl") or obj.get("videoUrl")
        if isinstance(u, list):
            u = u[0] if u else ""
        if u:
            s = _mk_stream(u, ext=_ext_of(u), referer="https://www.pinterest.com/",
                           origin="https://www.pinterest.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
        if not title and obj.get("name"):
            title = str(obj.get("name"))
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "Pinterest 页面未找到视频（可能是图片 Pin）")
    vid = ""
    mm = re.search(r"/pin/(\d+)", final_u or url or "")
    if mm:
        vid = mm.group(1)
    return _ok(site, title=(title or "Pinterest").split("|", 1)[0].strip(),
               vid=vid, streams=streams, extra={"engine": "pinterest_lux"})


# ======================================================================
# 9. Tumblr（lux iframe + 直链兜底）
# ======================================================================
def _ex_tumblr(url, ctx):
    site = "tumblr"
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=2_500_000)
    title = _chrome_title(html)
    streams = []

    def add(u, q=""):
        s = _mk_stream(u, quality=q, ext=_ext_of(u), referer=url,
                       origin="https://www.tumblr.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)

    for obj in _json_ld_video_objects(html):
        u = obj.get("contentUrl") or obj.get("videoUrl")
        if isinstance(u, list):
            u = u[0] if u else ""
        if u:
            add(u)
    for pat in (r'<iframe[^>]+src=["\']([^"\']*tumblr\.com/video[^"\']*)["\']',
                r'<source[^>]+src=["\']([^"\']+)["\']',
                r'<video[^>]+src=["\']([^"\']+)["\']'):
        for mm in re.finditer(pat, html or "", re.I):
            u = _unescape(mm.group(1))
            if "tumblr.com/video" in u and not u.lower().endswith((".mp4", ".m3u8", ".webm")):
                try:
                    st2, _f2, vhtml = http.get_text(u, max_bytes=1_200_000)
                    for mm2 in re.finditer(r'<source[^>]+src=["\']([^"\']+)["\']', vhtml or "", re.I):
                        add(_unescape(mm2.group(1)))
                except Exception:
                    pass
            elif u.startswith(("http://", "https://")) and any(k in u.lower() for k in (
                    ".mp4", ".m3u8", ".webm", "video_file", "va.media.tumblr")):
                add(u)
    for mm in re.finditer(r'https?://[^"\'\s<>]+?\.(?:mp4|m3u8|webm)(?:\?[^"\'\s<>]*)?', html or "", re.I):
        u = _unescape(mm.group(0))
        if "tumblr" in u:
            add(u)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "Tumblr 帖子未解析到视频（可能是图片/文字帖）")
    return _ok(site, title=title or "Tumblr", streams=streams, extra={"engine": "tumblr_lux"})


# ======================================================================
# 10. VK / VK Video（lux 移动页 source 解析）
# ======================================================================
def _ex_vk(url, ctx):
    site = "vk"
    raw = str(url or "").strip()
    if "z=" in raw:
        cand = raw.split("z=", 1)[1]
        cand = urllib.parse.unquote(cand).split("&", 1)[0]
        if cand.startswith("video"):
            cand = cand.split("/", 1)[0]
            raw = "https://vk.com/" + cand
    try:
        p = urllib.parse.urlsplit(raw)
        host = (p.hostname or "").lower()
        path = p.path or "/"
        query = p.query or ""
    except Exception:
        host, path, query = "", "/", ""
    # 统一走 m.vk.com（lux 方案）：保留 vkvideo.ru / video_ext.php 的路径与查询参数
    if host.endswith("vkvideo.ru") or host.endswith("vk.com") or host.endswith("vk.ru"):
        if host.endswith("vkvideo.ru") and not path.startswith(("/video", "/video_ext")):
            path = "/video" + (path if path != "/" else "")
        mob = "https://m.vk.com" + path + (("?" + query) if query else "")
    else:
        mob = "https://m.vk.com/" + raw.split("vk.com", 1)[-1].lstrip("/")
    cookie = (ctx.cookie + "; " if ctx.cookie else "") + \
        "remixlang=0; remixaudio_show_alert_today=0; remixff=0; remixmdevice=1920/1080/1/!!-!!!!!!"
    http = ctx.http(referer="https://m.vk.com/", mobile=True, cookie=cookie)
    st, _f, html = http.get_text(mob, max_bytes=3_000_000)
    title = _chrome_title(html)
    mm = re.search(r'<h1[^>]*class="VideoPageInfoRow__title"[^>]*>(.*?)</h1>', html or "", re.I | re.S)
    if mm:
        title = _html.unescape(re.sub(r"<[^>]+>", "", mm.group(1))).strip() or title
    streams = []
    for sm in re.finditer(r"<source\b([^>]*?)/?>", html or "", re.I):
        attrs = sm.group(1)
        mm2 = re.search(r'src=["\']([^"\']+)["\']', attrs, re.I)
        if not mm2:
            continue
        u = _unescape(mm2.group(1))
        if not u.startswith(("http://", "https://")) or "vk.com" in urllib.parse.urlsplit(u).hostname:
            continue
        # 质量名称从 URL 或属性里取
        q = ""
        qm = re.search(r"(?:quality|q)=(\d{3,4})", u)
        if qm:
            q = qm.group(1) + "P"
        elif re.search(r"/(\d{3,4})\.mp4", u):
            q = re.search(r"/(\d{3,4})\.mp4", u).group(1) + "P"
        s = _mk_stream(u, quality=q, height=_height_of(q), ext=".mp4",
                       referer="https://vk.com/", origin="https://vk.com",
                       user_agent=_MOBILE_UA)
        if s:
            streams.append(s)
    if not streams:
        for mm2 in re.finditer(r'https?://[^"\'\s<>]+?\.mp4(?:\?[^"\'\s<>]*)?', html or ""):
            u = _unescape(mm2.group(0))
            host = (urllib.parse.urlsplit(u).hostname or "").lower()
            if host.endswith("vk.com") or host.endswith("userapi.com") or host.endswith("vk-cdn.net"):
                if host.endswith("vk.com") and "video_ext" not in u:
                    continue
                s = _mk_stream(u, ext=".mp4", referer="https://vk.com/",
                               origin="https://vk.com", user_agent=_MOBILE_UA)
                if s:
                    streams.append(s)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "VK 页面未解析到视频地址（可能需要登录或链接不是视频页）")
    vid = ""
    vm = re.search(r"video(-?\d+_\d+)", raw)
    if vm:
        vid = vm.group(1)
    return _ok(site, title=title or "VK 视频", vid=vid, streams=streams,
               extra={"engine": "vk_lux"})


# ======================================================================
# 11. Odysee（lux JSON-LD contentUrl）
# ======================================================================
def _ex_odysee(url, ctx):
    site = "odysee"
    http = ctx.http(referer="https://odysee.com/", cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=2_500_000)
    streams = []
    title = _chrome_title(html)
    for obj in _json_ld_video_objects(html):
        u = obj.get("contentUrl") or obj.get("videoUrl")
        if isinstance(u, list):
            u = u[0] if u else ""
        if u:
            s = _mk_stream(u, ext=_ext_of(u), referer="https://odysee.com/",
                           origin="https://odysee.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
        if obj.get("name"):
            title = str(obj.get("name"))
    if not streams:
        for mm in re.finditer(r'"contentUrl"\s*:\s*"(https?:[^"]+)"', html or ""):
            s = _mk_stream(_unescape(mm.group(1)), ext=_ext_of(mm.group(1)),
                           referer="https://odysee.com/", origin="https://odysee.com",
                           user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "Odysee 页面未解析到 contentUrl")
    return _ok(site, title=title or "Odysee", streams=streams, extra={"engine": "odysee_lux"})


# ======================================================================
# 12. BitChute（lux beta9 embed API）
# ======================================================================
def _ex_bitchute(url, ctx):
    site = "bitchute"
    mm = re.search(r"/video/([^?/#]+)", str(url or ""))
    if not mm:
        return _fail(site, "无法从链接识别 BitChute 视频 ID")
    vid = mm.group(1)
    http = ctx.http(referer="https://www.bitchute.com/", cookie=ctx.cookie)
    streams = []
    title = ""
    try:
        api = "https://www.bitchute.com/api/beta9/embed/?videoID=%s" % urllib.parse.quote(vid, safe="")
        st, _f, html = http.get_text(api, max_bytes=2_000_000)
        if html:
            mm2 = re.search(r"media_url\s*=\s*['\"](https://[^'\"]+?\.mp4[^'\"]*)['\"]", html)
            if mm2:
                s = _mk_stream(mm2.group(1), ext=".mp4", referer="https://www.bitchute.com/",
                               origin="https://www.bitchute.com", user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
            mm3 = re.search(r'video_name\s*=\s*["\']\\?"?(.*?)["\']\s*;?', html)
            if mm3:
                title = _unescape(mm3.group(1))
    except Exception:
        pass
    if not streams:
        try:
            st, _f, html = http.get_text(url, max_bytes=2_500_000)
            title = title or _chrome_title(html)
            for pat in (r'<meta[^>]+property="og:video"[^>]+content="([^"]+)"',
                        r'<source[^>]+src=["\']([^"\']+)["\']',
                        r'https?://[^"\'\s<>]+?\.bitchute\.com/[^"\'\s<>]+?\.mp4'):
                for mm2 in re.finditer(pat, html or "", re.I):
                    u = _unescape(mm2.group(1) if mm2.lastindex else mm2.group(0))
                    s = _mk_stream(u, ext=".mp4", referer="https://www.bitchute.com/",
                                   origin="https://www.bitchute.com", user_agent=_DESKTOP_UA)
                    if s:
                        streams.append(s)
        except Exception:
            pass
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "BitChute 未解析到 media_url")
    return _ok(site, title=title or ("BitChute " + vid), vid=vid, streams=streams,
               extra={"engine": "bitchute_lux"})


# ======================================================================
# 13. Rumble（lux embedJS 多清晰度接口）
# ======================================================================
def _ex_rumble(url, ctx):
    site = "rumble"
    http = ctx.http(referer="https://rumble.com/", cookie=ctx.cookie)
    st, final_u, html = http.get_text(url, max_bytes=2_500_000)
    title = _chrome_title(html)
    embed_url = ""
    for obj in _json_ld_video_objects(html):
        if obj.get("embedUrl"):
            embed_url = str(obj.get("embedUrl"))
            break
        if obj.get("name") and obj.get("name") != title:
            title = str(obj.get("name")) or title
    vid = ""
    if embed_url:
        em = re.search(r"/embed/([^/?#]+)", embed_url)
        if em:
            vid = em.group(1)
    if not vid:
        mm = re.search(r"/(v[a-z0-9]{5,})", str(url or ""), re.I)
        if mm:
            vid = mm.group(1)
    if not vid:
        return _fail(site, "Rumble 页面未识别到视频 ID / embedUrl")
    api = ('https://rumble.com/embedJS/u3/?request=video&ver=2&v=%s'
           '&ext=%s&ad_wt=0') % (urllib.parse.quote(vid, safe=""),
                                 urllib.parse.quote('{"ad_count":null}', safe=""))
    try:
        st2, _f2, txt = http.get_text(api, max_bytes=2_000_000)
        data = json.loads(txt)
    except Exception:
        return _fail(site, "Rumble embedJS 接口未返回 JSON")
    streams = []
    ua = data.get("ua") if isinstance(data, dict) else None
    if isinstance(ua, dict):
        for kind, ext in (("mp4", ".mp4"), ("webm", ".webm")):
            holder = ua.get(kind)
            if not isinstance(holder, dict):
                continue
            for qname, entry in holder.items():
                if not isinstance(entry, dict):
                    continue
                u = entry.get("url")
                if not u:
                    continue
                meta = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
                h = _to_int(meta.get("h")) or _height_of(qname)
                s = _mk_stream(u, quality=(("%dP" % h) if h else str(qname)),
                               height=h, ext=ext, size=_to_int(meta.get("size")),
                               referer="https://rumble.com/", origin="https://rumble.com",
                               user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
        hls = ua.get("hls") if isinstance(ua.get("hls"), dict) else {}
        auto = hls.get("auto") if isinstance(hls.get("auto"), dict) else {}
        if auto.get("url"):
            s = _mk_stream(auto.get("url"), quality="HLS", ext=".m3u8",
                           referer="https://rumble.com/", origin="https://rumble.com",
                           user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
        tar = ua.get("tar") if isinstance(ua.get("tar"), dict) else {}
        for qname, entry in tar.items():
            if not isinstance(entry, dict) or not entry.get("url"):
                continue
            meta = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
            h = _to_int(meta.get("h")) or _height_of(qname)
            s = _mk_stream(entry.get("url"), quality=(("%dP" % h) if h else str(qname)),
                           height=h, ext=_ext_of(entry.get("url")), size=_to_int(meta.get("size")),
                           referer="https://rumble.com/", origin="https://rumble.com",
                           user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "Rumble 未返回可播放流（可能被删除或受限）")
    return _ok(site, title=title or ("Rumble " + vid), vid=vid, streams=streams,
               extra={"engine": "rumble_lux"})


# ======================================================================
# 14. Threads（lux embed 页面 video source 解析）
# ======================================================================
def _ex_threads(url, ctx):
    site = "threads"
    raw = str(url or "")
    mm = re.search(r"/@([^/]+)/post/([A-Za-z0-9_-]+)", raw)
    if not mm:
        return _fail(site, "无法从链接识别 Threads 帖子短码")
    poster, code = mm.group(1), mm.group(2)
    base = "https://www.threads.net/@%s/post/%s" % (poster, code)
    http = ctx.http(referer=base, cookie=ctx.cookie)
    streams = []
    title = ""
    for embed_url in (base + "/embed", "https://www.threads.com/@%s/post/%s/embed" % (poster, code)):
        try:
            st, _f, html = http.get_text(embed_url, max_bytes=2_000_000)
        except Exception:
            continue
        if not html:
            continue
        title = title or _meta_content(html, "og:title") or _chrome_title(html)
        for sm in re.finditer(r"<video\b[^>]*>(.*?)</video>", html, re.I | re.S):
            block = sm.group(0)
            for mm2 in re.finditer(r'<source[^>]+src=["\']([^"\']+)["\']', block, re.I):
                s = _mk_stream(_unescape(mm2.group(1)), ext=_ext_of(mm2.group(1)),
                               referer=base, origin="https://www.threads.net",
                               user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
            vm = re.search(r'<video[^>]+src=["\']([^"\']+)["\']', block, re.I)
            if vm:
                s = _mk_stream(_unescape(vm.group(1)), ext=_ext_of(vm.group(1)),
                               referer=base, origin="https://www.threads.net",
                               user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
        for pat in (r'<meta[^>]+property="og:video"[^>]+content="([^"]+)"',
                    r'"video_url"\s*:\s*"((?:[^"\\]|\\.)+)"',
                    r'"video_versions"\s*:\s*\[\s*\{[^}]*?"url"\s*:\s*"((?:[^"\\]|\\.)+)"'):
            for mm2 in re.finditer(pat, html or "", re.I | re.S):
                u = _unescape(mm2.group(1))
                s = _mk_stream(u, ext=_ext_of(u), referer=base,
                               origin="https://www.threads.net", user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
        if streams:
            break
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "Threads 帖子未解析到视频（可能是纯文字/仅图片/需登录）")
    return _ok(site, title=title or ("Threads %s - %s" % (poster, code)),
               author="@" + poster, vid=code, streams=streams,
               extra={"engine": "threads_lux"})


# ======================================================================
# 15. OK.ru（匿名 API 常返回登录页；同时解析页面 flashvars metadata，yt-dlp OdnoklassnikiIE 兜底）
# ======================================================================
def _ex_ok(url, ctx):
    site = "ok"
    raw = str(url or "")
    vid = ""
    mm = re.search(r"/video/(\d+)", raw)
    if mm:
        vid = mm.group(1)
    if not vid:
        try:
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(raw).query or "")
            for key in ("mid", "videoId"):
                if q.get(key) and str(q.get(key)[0]).isdigit():
                    vid = str(q.get(key)[0])
                    break
        except Exception:
            pass
    if not vid:
        return _fail(site, "无法从链接识别 OK.ru 视频 ID")
    http = ctx.http(referer="https://ok.ru/video/%s" % vid, cookie=ctx.cookie)
    streams = []
    title = ""
    author = ""

    def _add_from_metadata(j):
        nonlocal title, author
        if not isinstance(j, dict):
            return
        movie = j.get("movie") if isinstance(j.get("movie"), dict) else {}
        if not title:
            title = str(movie.get("title") or "")
        if not author:
            author = str(movie.get("user") or "")
        for v in (j.get("videos") or []):
            if not isinstance(v, dict) or not v.get("url"):
                continue
            name = str(v.get("name") or "")
            low = name.lower()
            h = _height_of(name)
            if not h:
                if any(k in low for k in ("2160", "4k")):
                    h = 2160
                elif any(k in low for k in ("1440", "2k")):
                    h = 1440
                elif any(k in low for k in ("1080", "full")):
                    h = 1080
                elif any(k in low for k in ("720", "hd")) or "high" in low:
                    h = 720
                elif any(k in low for k in ("480", "sd")) or "medium" in low:
                    h = 480
                elif any(k in low for k in ("mobile", "lowest")):
                    h = 240
                elif "low" in low:
                    h = 360
            s = _mk_stream(v.get("url"), quality=(("%dP" % h) if h else (name or "默认画质")),
                           height=h, ext=_ext_of(v.get("url")),
                           size=_to_int(v.get("size")), referer="https://ok.ru/video/%s" % vid,
                           origin="https://ok.ru", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)

    page_html = ""
    try:
        api = "https://ok.ru/dk?cmd=videoPlayerMetadata&mid=%s" % vid
        st, j = _get_json(http, api, headers={
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
        }, max_bytes=2_000_000)
        if isinstance(j, dict):
            _add_from_metadata(j)
    except Exception:
        pass
    if not streams:
        try:
            st, _f, html = http.get_text(url, max_bytes=2_500_000)
            page_html = html or ""
            title = title or _chrome_title(page_html)
            # OK.ru 新版页面把播放器 metadata JSON 放在 HTML 转义后的 flashvars 里：
            # &quot;metadata&quot;:{...&quot;movie&quot;...&quot;videos&quot;...}；API 对匿名请求可能返回登录页，
            # 此时直接解析页面内嵌 metadata（与 yt-dlp OdnoklassnikiIE 同源思路，不绕过登录）。
            unescaped = page_html
            try:
                unescaped = _html.unescape(page_html)
                meta = _json_after_marker(unescaped, '"metadata":', limit=3)
                if isinstance(meta, dict):
                    _add_from_metadata(meta)
            except Exception:
                pass
            for obj in _json_ld_video_objects(page_html):
                u = obj.get("contentUrl")
                if u:
                    s = _mk_stream(u, ext=_ext_of(u), referer="https://ok.ru/",
                                   origin="https://ok.ru", user_agent=_DESKTOP_UA)
                    if s:
                        streams.append(s)
            for mm2 in re.finditer(r'https?://vd\d+\.okcdn\.ru/[^"\'\s<>]+?\.mp4(?:\?[^"\'\s<>]*)?', unescaped):
                s = _mk_stream(_unescape(mm2.group(0)), ext=".mp4",
                               referer="https://ok.ru/", origin="https://ok.ru",
                               user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
        except Exception:
            pass
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "OK.ru 未返回可播放视频（可能需要登录或内容受限）")
    return _ok(site, title=title or ("OK.ru " + vid), author=author, vid=vid,
               streams=streams, extra={"engine": "ok_native"})


# ======================================================================
# 16. Kwai（与快手同源海外版页面解析）
# ======================================================================
def _ex_kwai(url, ctx):
    site = "kwai"
    http = ctx.http(referer="https://www.kwai.com/", cookie=ctx.cookie)
    try:
        st, final_u, html = http.get_text(url, max_bytes=2_500_000)
    except Exception as e:
        return _fail(site, "Kwai 页面请求失败：" + type(e).__name__)
    title = _chrome_title(html)
    author = ""
    state_title = ""
    state_author = ""
    streams = []
    for marker in ("__APOLLO_STATE__", "__NEXT_DATA__", "window.__INITIAL_STATE__"):
        obj = _json_after_marker(html, marker, limit=2)
        if not isinstance(obj, (dict, list)):
            continue
        count = 0
        for k, v in _walk(obj):
            if isinstance(v, str):
                cand = ""
                if v.startswith("http") and (".mp4" in v or ".m3u8" in v):
                    cand = v
                elif re.fullmatch(r"https?%3A%2F%2F.+", v):
                    cand = urllib.parse.unquote(v)
                if cand:
                    s = _mk_stream(cand, ext=_ext_of(cand), referer="https://www.kwai.com/",
                                   origin="https://www.kwai.com", user_agent=_DESKTOP_UA)
                    if s:
                        streams.append(s)
                        count += 1
                kl = str(k).lower()
                if not state_title and ("caption" in kl or "desc" in kl) and len(v.strip()) > 1:
                    state_title = v.strip()[:120]
                if not state_author and ("username" in kl or "authorname" in kl) and len(v.strip()) < 40:
                    state_author = v.strip()
            if count >= 8:
                break
        if streams:
            break
    if state_title:
        title = state_title
    if state_author:
        author = state_author
    for pat in (r'"photoUrl"\s*:\s*"((?:[^"\\]|\\.)+)"',
                r'<video[^>]+src=["\']([^"\']+)["\']',
                r'<meta[^>]+property="og:video"[^>]+content="([^"]+)"'):
        for mm in re.finditer(pat, html or "", re.I):
            u = _unescape(mm.group(1))
            s = _mk_stream(u, ext=_ext_of(u), referer="https://www.kwai.com/",
                           origin="https://www.kwai.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    for mm in re.finditer(r'https?:\\?/\\?/[^"\'\s<>\\]+?\.(?:mp4|m3u8)[^"\'\s<>\\]*', html or ""):
        s = _mk_stream(_unescape(mm.group(0)), ext=_ext_of(mm.group(0)),
                       referer="https://www.kwai.com/", origin="https://www.kwai.com",
                       user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
            if len(streams) >= 8:
                break
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "Kwai 页面未解析到视频地址")
    vid = ""
    mm = re.search(r"/(?:video|photo)/([A-Za-z0-9_-]+)", final_u or url or "")
    if mm:
        vid = mm.group(1)
    return _ok(site, title=title or "Kwai", author=author, vid=vid, streams=streams,
               extra={"engine": "kwai_native"})


# ======================================================================
# 17. Triller（JSON-LD / og:video 原生解析）
# ======================================================================
def _ex_triller(url, ctx):
    site = "triller"
    http = ctx.http(referer="https://triller.co/", cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=2_500_000)
    title = _chrome_title(html)
    streams = []
    for obj in _json_ld_video_objects(html):
        u = obj.get("contentUrl") or obj.get("videoUrl")
        if isinstance(u, list):
            u = u[0] if u else ""
        if u:
            s = _mk_stream(u, ext=_ext_of(u), referer=url, origin="https://triller.co",
                           user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
        if obj.get("name"):
            title = str(obj.get("name"))
    for key in ("og:video", "og:video:secure_url"):
        u = _meta_content(html, key)
        if u:
            s = _mk_stream(u, ext=_ext_of(u), referer=url, origin="https://triller.co",
                           user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    for mm in re.finditer(r'https?:\\?/\\?/[^"\'\s<>\\]+?\.(?:mp4|m3u8)[^"\'\s<>\\]*', html or ""):
        s = _mk_stream(_unescape(mm.group(0)), ext=_ext_of(mm.group(0)), referer=url,
                       origin="https://triller.co", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "Triller 页面未解析到视频地址")
    return _ok(site, title=title or "Triller", streams=streams, extra={"engine": "triller_native"})


# ======================================================================
# 18. 通用海外网页兜底（JSON-LD / 内嵌状态 JSON / og:video / video 标签 / 媒体直链）
# ======================================================================
_JSON_SCRIPT_RE = re.compile(
    r'<script[^>]*type=["\']application/(?:json|ld\+json)["\'][^>]*>(.*?)</script>',
    re.I | re.S)
_JSON_VIDEO_KEY_HINTS = (
    "video", "play", "stream", "hls", "dash", "media", "file",
    "contenturl", "videourl", "playurl", "playaddr", "mp4",
)
_JSON_URL_SKIP_HOSTS = (
    "google-analytics.com", "googletagmanager.com", "doubleclick.net",
    "facebook.com/tr", "schema.org", "w3.org", "gstatic.com",
)


def _json_embedded_video_urls(html, max_blocks=24, max_nodes=60000):
    """从 __NEXT_DATA__ / __NUXT__ / 内嵌 application/json 状态里递归找视频地址。

    只接受明确的媒体扩展名，或键名带 video/play/stream/hls/dash 的 URL；过滤图片与统计域名。
    """
    out = []
    seen = set()
    blocks = _JSON_SCRIPT_RE.findall(html or "")
    total_visited = 0
    for raw in blocks[:max_blocks]:
        if not raw or len(raw) > 2_000_000:
            continue
        if total_visited >= max_nodes:
            break
        try:
            root = json.loads(raw)
        except Exception:
            try:
                root = json.loads(_unescape(raw))
            except Exception:
                continue
        stack = [(root, "", 0)]
        while stack and total_visited < max_nodes:
            node, keypath, depth = stack.pop()
            total_visited += 1
            if isinstance(node, dict):
                if depth < 12:
                    for k, v in node.items():
                        kl = str(k).lower()
                        stack.append((v, (keypath + "." + kl) if keypath else kl, depth + 1))
            elif isinstance(node, list):
                if depth < 12:
                    for v in node[:200]:
                        stack.append((v, keypath, depth + 1))
            elif isinstance(node, str):
                v = node.strip()
                if len(v) < 8 or len(v) > 4000:
                    continue
                if not v.startswith(("http://", "https://", "//")):
                    continue
                u = _unescape(v)
                if u.startswith("//"):
                    u = "https:" + u
                if not u.startswith(("http://", "https://")):
                    continue
                low = u.lower()
                try:
                    path_q = (urllib.parse.urlsplit(u).path or "").lower() + "?" + \
                             (urllib.parse.urlsplit(u).query or "").lower()
                except Exception:
                    path_q = low
                if any(x in path_q for x in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg",
                                             ".css", ".woff", ".ico")):
                    continue
                if any(h in low for h in _JSON_URL_SKIP_HOSTS):
                    continue
                last_key = keypath.rsplit(".", 1)[-1] if keypath else ""
                is_media = bool(_MEDIA_URL_RE.search(u)) or any(
                    x in path_q for x in (".mp4", ".m3u8", ".mpd", ".webm", ".flv",
                                          "videoplayback", "master.m3u8"))
                is_hinted = any(h in keypath for h in _JSON_VIDEO_KEY_HINTS) or \
                    last_key in ("file", "src", "url")
                if not (is_media or (is_hinted and any(
                        x in path_q for x in (".mp4", ".m3u8", ".mpd", ".webm", ".flv",
                                              "googlevideo.com/videoplayback")))):
                    continue
                if u in seen:
                    continue
                seen.add(u)
                out.append(u)
                if len(out) >= 24:
                    return out
    return out


def _ex_generic_page(url, ctx, site="overseas"):
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, final_u, html = http.get_text(url, max_bytes=3_000_000)
    if st >= 400 or not html:
        return _fail(site, "页面请求失败（HTTP %s）" % st)
    title = _chrome_title(html)
    streams = []
    # 1) JSON-LD VideoObject
    for obj in _json_ld_video_objects(html):
        for key in ("contentUrl", "videoUrl"):
            u = obj.get(key)
            if isinstance(u, list):
                u = u[0] if u else ""
            if isinstance(u, str) and u.startswith(("http://", "https://")):
                _h = _height_of(u)
                s = _mk_stream(u, quality=(("%dP" % _h) if _h else "默认画质"), height=_h,
                               ext=_ext_of(u), referer=final_u or url, user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
        if not title and obj.get("name"):
            title = str(obj.get("name"))
    # 1b) 内嵌状态 JSON（__NEXT_DATA__ / __NUXT__ / application/json）与 JSON-LD 深层字段
    for u in _json_embedded_video_urls(html):
        _h = _height_of(u)
        s = _mk_stream(u, quality=(("%dP" % _h) if _h else "默认画质"), height=_h,
                       ext=_ext_of(u), referer=final_u or url, user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    # 2) og:video / twitter:player:stream
    for key in ("og:video", "og:video:secure_url", "og:video:url", "twitter:player:stream",
                "contentUrl", "videoUrl"):
        u = _meta_content(html, key)
        if u:
            s = _mk_stream(u, ext=_ext_of(u), referer=final_u or url, user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    # 3) <video src> / <source src>
    for pat in (r'<video[^>]+(?:data-)?src=["\']([^"\']+)["\']',
                r'<source[^>]+(?:data-)?src=["\']([^"\']+)["\']'):
        for mm in re.finditer(pat, html or "", re.I):
            u = _unescape(mm.group(1))
            if not u.startswith(("http://", "https://", "//")):
                continue
            s = _mk_stream(u, ext=_ext_of(u), referer=final_u or url, user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    # 4) 脚本里的媒体直链（限长，避免把整页无关 URL 都抓进来）
    if len(streams) < 4:
        for mm in re.finditer(
                r'https?:\\?/\\?/[^"\'\s<>\\]+?\.(?:mp4|m3u8|mpd|webm)(?:\?[^"\'\s<>\\]*)?',
                html or ""):
            u = _unescape(mm.group(0))
            host = (urllib.parse.urlsplit(u).hostname or "").lower()
            if not host or "localhost" in host:
                continue
            s = _mk_stream(u, ext=_ext_of(u), referer=final_u or url, user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
            if len(streams) >= 8:
                break
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "通用页面兜底未找到可播放媒体地址")
    return _ok(site, title=title or str(site), streams=streams,
               extra={"engine": "generic_page"})


# ======================================================================
# 19. Twitch 直播（DLR GQL + usher HLS）
# ======================================================================
def _live_twitch(url, ctx):
    site = "twitch"
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        path = (p.path or "").strip("/")
    except Exception:
        path = ""
    seg = path.split("/")[0].lower() if path else ""
    if not seg or seg in _TWITCH_RESERVED or not re.fullmatch(r"[a-z0-9_]{3,30}", seg):
        return _fail(site, "无法从链接识别 Twitch 频道名")
    channel = path.split("/")[0]
    http = ctx.http(referer="https://www.twitch.tv/%s" % channel, cookie=ctx.cookie)
    gql = "https://gql.twitch.tv/gql"
    headers = {
        "Client-ID": _TWITCH_CLIENT_ID,
        "Referer": "https://www.twitch.tv/",
        "Origin": "https://www.twitch.tv",
        "Content-Type": "text/plain;charset=UTF-8",
    }
    token_payload = {
        "operationName": "PlaybackAccessToken_Template",
        "query": ("query PlaybackAccessToken_Template($login: String!, $isLive: Boolean!, "
                  "$vodID: ID!, $isVod: Boolean!, $playerType: String!) {  "
                  "streamPlaybackAccessToken(channelName: $login, params: {platform: \"web\", "
                  "playerBackend: \"mediaplayer\", playerType: $playerType}) @include(if: $isLive) "
                  "{ value signature authorization { isForbidden forbiddenReasonCode } __typename }  "
                  "videoPlaybackAccessToken(id: $vodID, params: {platform: \"web\", "
                  "playerBackend: \"mediaplayer\", playerType: $playerType}) @include(if: $isVod) "
                  "{ value signature __typename } }"),
        "variables": {"isLive": True, "login": channel, "isVod": False, "vodID": "",
                      "playerType": "site"},
    }
    try:
        st, j = _post_json(http, gql, json_body=token_payload, headers=headers, max_bytes=600_000)
    except Exception as e:
        return _fail(site, "Twitch GQL 请求异常：" + type(e).__name__)
    obj = j[0] if isinstance(j, list) and j else j
    data = obj.get("data") if isinstance(obj, dict) else None
    tok = data.get("streamPlaybackAccessToken") if isinstance(data, dict) else None
    if not isinstance(tok, dict) or not tok.get("value"):
        return _fail(site, "Twitch 频道当前未开播或不存在")
    auth = tok.get("authorization") if isinstance(tok.get("authorization"), dict) else {}
    if auth.get("isForbidden"):
        return _fail(site, "Twitch 拒绝访问该直播流（%s）" % (auth.get("forbiddenReasonCode") or "forbidden"))
    play_session_id = random.SystemRandom().choice([
        "bdd22331a986c7f1073628f2fc5b19da", "064bc3ff1722b6f53b0b5b8c01e46ca5"])
    params = {
        "acmb": "e30=", "allow_source": "true", "browser_family": "firefox",
        "browser_version": "124.0", "cdm": "wv", "fast_bread": "true",
        "os_name": "Windows", "os_version": "NT%2010.0", "p": "3553732",
        "platform": "web", "play_session_id": play_session_id,
        "player_backend": "mediaplayer", "player_version": "1.28.0-rc.1",
        "playlist_include_framerate": "true", "reassignments_supported": "true",
        "sig": str(tok.get("signature") or ""), "token": str(tok.get("value") or ""),
        "transcode_mode": "cbr_v1",
    }
    usher = "https://usher.ttvnw.net/api/channel/hls/%s.m3u8?%s" % (
        urllib.parse.quote(channel), urllib.parse.urlencode(params))
    hls = []
    try:
        st2, _f, manifest = http.get_text(usher, headers={
            "Referer": "https://www.twitch.tv/" + channel,
            "User-Agent": _DESKTOP_UA,
        }, max_bytes=400_000)
        if manifest and "#EXTM3U" in manifest:
            hls = _m3u8_variants(manifest, usher)
    except Exception:
        hls = []
    if not hls:
        hls = [usher]
    titles = []
    author = channel
    try:
        shell = {"operationName": "ChannelShell",
                 "variables": {"login": channel},
                 "extensions": {"persistedQuery": {
                     "version": 1, "sha256Hash": "580ab410bcd0c1ad194224957ae2241e5d252b2c5173d8e0cce9d32d5bb14efe"}}}
        st3, j3 = _post_json(http, gql, json_body=[shell], headers=headers, max_bytes=300_000)
        o3 = j3[0] if isinstance(j3, list) and j3 else j3
        ud = (((o3 or {}).get("data") or {}).get("userOrError") or {}) if isinstance(o3, dict) else {}
        if isinstance(ud, dict):
            if ud.get("displayName"):
                author = str(ud.get("displayName"))
            stream_obj = ud.get("stream") if isinstance(ud.get("stream"), dict) else {}
            if stream_obj.get("title"):
                titles.append(str(stream_obj.get("title")))
    except Exception:
        pass
    title = titles[0] if titles else ("Twitch Live " + channel)
    return {
        "ok": True, "site": site, "live": True, "id": channel, "title": title,
        "author": author, "hls": hls, "flv": [], "entries": [],
        "headers": {"referer": "https://www.twitch.tv/" + channel, "user_agent": _DESKTOP_UA},
        "engine": "twitch_dlr_live",
    }


# ======================================================================
# 20. SOOP 直播（DLR global API + master.m3u8）
# ======================================================================
def _live_soop(url, ctx):
    site = "soop"
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        host = (p.hostname or "").lower()
        segs = [s for s in (p.path or "").split("/") if s]
        q = urllib.parse.parse_qs(p.query or "")
    except Exception:
        host, segs, q = "", [], {}
    bj_id = ""
    if segs:
        if segs[0].lower() == "station" and len(segs) >= 2:
            bj_id = segs[1]
        elif segs[0].lower() == "player" and len(segs) >= 2:
            bj_id = segs[-1]
        elif host.startswith("play.") and len(segs) >= 1:
            bj_id = segs[0]
        else:
            bj_id = segs[0]
    if not bj_id:
        for key in ("bj", "bjId", "channel"):
            if q.get(key):
                bj_id = q[key][0]
                break
    if not bj_id or not re.fullmatch(r"[A-Za-z0-9_]{2,32}", bj_id):
        return _fail(site, "无法从链接识别 SOOP 主播 ID")
    http = ctx.http(referer="https://m.sooplive.co.kr/", mobile=True, cookie=ctx.cookie)
    headers = {"Accept": "application/json, text/plain, */*",
               "Referer": "https://m.sooplive.co.kr/", "Origin": "https://m.sooplive.co.kr"}
    author = bj_id
    title = "SOOP Live " + bj_id
    try:
        st, j = _get_json(http, "https://api.sooplive.com/v2/stream/info/%s" % bj_id,
                              headers=headers, max_bytes=500_000)
        data = j.get("data") if isinstance(j, dict) else None
        if not isinstance(data, dict):
            return _fail(site, "SOOP 直播接口未返回数据")
        if not data.get("isStream"):
            return _fail(site, "SOOP 主播当前未开播")
        title = str(data.get("title") or title)
    except Exception as e:
        return _fail(site, "SOOP 直播接口异常：" + type(e).__name__)
    try:
        st2, j2 = _get_json(http, "https://api.sooplive.com/v2/channel/info/%s" % bj_id,
                                headers=headers, max_bytes=500_000)
        cdata = j2.get("data") if isinstance(j2, dict) else None
        info = (cdata or {}).get("streamerChannelInfo") if isinstance(cdata, dict) else None
        if isinstance(info, dict):
            author = " - ".join([x for x in (info.get("nickname"), info.get("channelId")) if x]) or bj_id
    except Exception:
        pass
    master = "https://global-media.sooplive.com/live/%s/master.m3u8" % bj_id
    hls = []
    try:
        st3, _f3, manifest = http.get_text(master, headers={"User-Agent": _DESKTOP_UA},
                                            max_bytes=400_000)
        if manifest and "#EXTM3U" in manifest:
            hls = _m3u8_variants(manifest, master)
    except Exception:
        hls = []
    if not hls:
        hls = [master]
    return {
        "ok": True, "site": site, "live": True, "id": bj_id, "title": title,
        "author": author, "hls": hls, "flv": [], "entries": [],
        "headers": {"referer": "https://play.sooplive.co.kr/", "user_agent": _DESKTOP_UA},
        "engine": "soop_dlr_live",
    }


# ======================================================================
# 21. CHZZK 直播（DLR v3 live-detail + livePlaybackJson）
# ======================================================================
def _live_chzzk(url, ctx):
    site = "chzzk"
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        segs = [s for s in (p.path or "").split("/") if s]
    except Exception:
        segs = []
    room_id = ""
    if len(segs) >= 2 and segs[0] == "live":
        room_id = segs[1]
    if not room_id:
        return _fail(site, "无法从链接识别 CHZZK 直播 ID")
    http = ctx.http(referer="https://chzzk.naver.com/live/%s" % room_id, cookie=ctx.cookie)
    headers = {"Accept": "application/json, text/plain, */*",
               "Origin": "https://chzzk.naver.com",
               "Referer": "https://chzzk.naver.com/live/%s" % room_id}
    api = "https://api.chzzk.naver.com/service/v3/channels/%s/live-detail" % room_id
    try:
        st, j = _get_json(http, api, headers=headers, max_bytes=800_000)
    except Exception as e:
        return _fail(site, "CHZZK 直播接口异常：" + type(e).__name__)
    content = j.get("content") if isinstance(j, dict) else None
    if not isinstance(content, dict):
        return _fail(site, "CHZZK 直播接口未返回数据")
    if content.get("status") != "OPEN":
        return _fail(site, "CHZZK 主播当前未开播")
    channel = content.get("channel") if isinstance(content.get("channel"), dict) else {}
    title = str(content.get("liveTitle") or ("CHZZK Live " + room_id))
    author = str(channel.get("channelName") or "")
    hls = []
    pj = content.get("livePlaybackJson")
    if isinstance(pj, str) and pj.strip():
        try:
            pj = json.loads(pj)
        except Exception:
            pj = None
    if isinstance(pj, dict):
        for m in (pj.get("media") or []):
            if isinstance(m, dict) and m.get("path") and str(m.get("path")).startswith("http"):
                hls.append(str(m.get("path")))
    if not hls:
        return _fail(site, "CHZZK 未返回直播流地址")
    variants = []
    try:
        st2, _f2, manifest = http.get_text(hls[0], max_bytes=400_000)
        variants = _m3u8_variants(manifest, hls[0])
    except Exception:
        variants = []
    if variants:
        hls = variants + hls[1:]
    return {
        "ok": True, "site": site, "live": True, "id": room_id, "title": title,
        "author": author, "hls": hls, "flv": [], "entries": [],
        "headers": {"referer": "https://chzzk.naver.com/live/%s" % room_id,
                    "user_agent": _DESKTOP_UA},
        "engine": "chzzk_dlr_live",
    }


# ======================================================================
# 22. 更多海外直播（DLR 移植）：Showroom / TwitCasting / 17LIVE / LangLive / Picarto / Shopee Live
# ======================================================================
def _live_showroom(url, ctx):
    site = "showroom"
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        segs = [x for x in (p.path or "").split("/") if x]
        q = urllib.parse.parse_qs(p.query or "")
    except Exception:
        segs, q = [], {}
    room_id = ""
    if len(segs) >= 2 and segs[0] == "r":
        room_id = segs[1]
    if not room_id:
        room_id = (q.get("room_id") or [""])[0]
    if not room_id:
        return _fail(site, "无法从链接识别 SHOWROOM 房间号")
    http = ctx.http(referer="https://www.showroom-live.com/r/%s" % room_id, cookie=ctx.cookie)
    base = "https://www.showroom-live.com"
    try:
        _st, j = _get_json(http, base + "/api/live/live_info?room_id=%s" % room_id,
                               headers={"Accept": "application/json"}, max_bytes=300_000)
    except Exception as e:
        return _fail(site, "SHOWROOM 直播接口异常：" + type(e).__name__)
    if not isinstance(j, dict):
        return _fail(site, "SHOWROOM 直播接口未返回数据")
    title = str(j.get("room_name") or ("SHOWROOM " + room_id))
    author = str(j.get("main_name") or "")
    try:
        live_status = int(j.get("live_status") or 0)
    except Exception:
        live_status = 0
    if live_status != 2:
        return _fail(site, "SHOWROOM 主播当前未开播")
    hls = []
    try:
        _st2, js = _get_json(http, base + "/api/live/streaming_url?room_id=%s&abr_available=1" % room_id,
                                  headers={"Accept": "application/json"}, max_bytes=500_000)
        if isinstance(js, dict):
            for item in (js.get("streaming_url_list") or []):
                if isinstance(item, dict) and item.get("url") and str(item.get("type") or "").startswith("hls"):
                    hls.append(str(item.get("url")))
    except Exception:
        hls = []
    if not hls:
        return _fail(site, "SHOWROOM 未返回 HLS 直播流")
    for i, u in enumerate(list(hls[:1])):
        try:
            _s3, _f3, manifest = http.get_text(u, max_bytes=300_000)
            variants = _m3u8_variants(manifest, u)
            if variants:
                hls = variants + hls[1:]
                break
        except Exception:
            pass
    return {"ok": True, "site": site, "live": True, "id": room_id, "title": title,
            "author": author, "hls": hls, "flv": [], "entries": [],
            "headers": {"referer": "https://www.showroom-live.com/r/%s" % room_id,
                        "user_agent": _DESKTOP_UA},
            "engine": "showroom_dlr_live"}


def _live_twitcasting(url, ctx):
    site = "twitcasting"
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        segs = [x for x in (p.path or "").split("/") if x]
    except Exception:
        segs = []
    if not segs:
        return _fail(site, "无法从链接识别 TwitCasting 账号")
    account = segs[0]
    if len(segs) >= 2 and segs[1] == "movie":
        return _fail(site, "这是 TwitCasting 点播视频，交给 yt-dlp 处理")
    http = ctx.http(referer="https://twitcasting.tv/%s" % account, cookie=ctx.cookie)
    try:
        _st, _f, html = http.get_text(url, max_bytes=2_000_000)
    except Exception as e:
        return _fail(site, "TwitCasting 页面请求异常：" + type(e).__name__)
    if not html:
        return _fail(site, "TwitCasting 页面为空")
    m_on = re.search(r'data-is-onlive\s*=\s*["\']([^"\']+)["\']', html, re.I)
    if not m_on or m_on.group(1).lower() != "true":
        return _fail(site, "TwitCasting 主播当前未开播")
    title = ""
    m_title = re.search(r'<meta[^>]+name="twitter:title"[^>]+content="([^"]+)"', html, re.I)
    if m_title:
        title = _unescape(m_title.group(1))
    if not title:
        title = _chrome_title(html) or ("TwitCasting " + account)
    author = account
    m_anchor = re.search(r"<title>([^<]+?)\s*\(@([^)]+)\)", html)
    if m_anchor:
        author = m_anchor.group(2).strip()
    try:
        _st2, j = _get_json(http, "https://twitcasting.tv/streamserver.php?target=%s&mode=client&player=pc_web"
                                 % urllib.parse.quote(account), headers={"Accept": "application/json"},
                                 max_bytes=500_000)
    except Exception as e:
        return _fail(site, "TwitCasting 直播流接口异常：" + type(e).__name__)
    streams = (((j or {}).get("tc-hls") or {}).get("streams") or {}) if isinstance(j, dict) else {}
    if not isinstance(streams, dict) or not streams:
        return _fail(site, "TwitCasting 未返回 tc-hls 流")
    order = {"high": 0, "medium": 1, "low": 2, "mobilesource": 3}
    hls = []
    for q, u in sorted(streams.items(), key=lambda kv: order.get(str(kv[0]).lower(), 9)):
        if isinstance(u, str) and u.startswith(("http://", "https://")) and u not in hls:
            hls.append(u)
    if not hls:
        return _fail(site, "TwitCasting 未返回可用 HLS 地址")
    return {"ok": True, "site": site, "live": True, "id": account, "title": title,
            "author": author, "hls": hls, "flv": [], "entries": [],
            "headers": {"referer": "https://twitcasting.tv/%s" % account,
                        "user_agent": _DESKTOP_UA},
            "engine": "twitcasting_dlr_live"}


def _live_17live(url, ctx):
    site = "17live"
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        segs = [x for x in (p.path or "").split("/") if x]
    except Exception:
        segs = []
    room_id = segs[-1] if segs else ""
    if not room_id:
        return _fail(site, "无法从链接识别 17LIVE 房间号")
    headers = {"Origin": "https://17.live", "Referer": "https://17.live/",
               "Accept": "application/json"}
    http = ctx.http(referer="https://17.live/", mobile=True, cookie=ctx.cookie)
    try:
        _st, j = _get_json(http, "https://wap-api.17app.co/api/v1/user/room/%s"
                               % urllib.parse.quote(room_id, safe=""), headers=headers, max_bytes=500_000)
    except Exception as e:
        return _fail(site, "17LIVE 房间接口异常：" + type(e).__name__)
    if not isinstance(j, dict):
        return _fail(site, "17LIVE 房间接口未返回数据")
    author = str(j.get("displayName") or "")
    try:
        _st2, j2 = _post_json(http, "https://wap-api.17app.co/api/v1/lives/%s/viewers/alive"
                              % urllib.parse.quote(room_id, safe=""),
                              json_body={"liveStreamID": room_id}, headers=headers, max_bytes=500_000)
    except Exception as e:
        return _fail(site, "17LIVE 开播状态接口异常：" + type(e).__name__)
    status = 0
    if isinstance(j2, dict):
        try:
            status = int(j2.get("status") or 0)
        except Exception:
            status = 0
    if status != 2:
        return _fail(site, "17LIVE 主播当前未开播")
    flv = []
    pull = j2.get("pullURLsInfo") if isinstance(j2.get("pullURLsInfo"), dict) else {}
    for item in (pull.get("rtmpURLs") or []):
        if not isinstance(item, dict):
            continue
        for key in ("urlHighQuality", "urlLowQuality", "url"):
            u = item.get(key)
            if isinstance(u, str) and u.startswith(("http://", "https://")) and u not in flv:
                flv.append(u)
    if not flv:
        return _fail(site, "17LIVE 未返回直播流地址")
    return {"ok": True, "site": site, "live": True, "id": room_id,
            "title": str(j2.get("liveTitle") or j2.get("title") or ("17LIVE " + (author or room_id))),
            "author": author, "hls": [], "flv": flv, "entries": [],
            "headers": {"referer": "https://17.live/", "origin": "https://17.live",
                        "user_agent": _MOBILE_UA},
            "engine": "17live_dlr_live"}


def _live_langlive(url, ctx):
    site = "langlive"
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        segs = [x for x in (p.path or "").split("/") if x]
    except Exception:
        segs = []
    room_id = segs[-1] if segs else ""
    if not room_id:
        return _fail(site, "无法从链接识别 LangLive 房间号")
    headers = {"Origin": "https://www.lang.live", "Referer": "https://www.lang.live/",
               "Accept": "application/json"}
    http = ctx.http(referer="https://www.lang.live/", mobile=True, cookie=ctx.cookie)
    try:
        _st, j = _get_json(http, "https://api.lang.live/langweb/v1/room/liveinfo?room_id=%s"
                               % urllib.parse.quote(room_id, safe=""), headers=headers, max_bytes=500_000)
    except Exception as e:
        return _fail(site, "LangLive 直播接口异常：" + type(e).__name__)
    data = (j or {}).get("data") if isinstance(j, dict) else None
    info = data.get("live_info") if isinstance(data, dict) and isinstance(data.get("live_info"), dict) else None
    if not isinstance(info, dict):
        return _fail(site, "LangLive 直播接口未返回数据")
    try:
        live_status = int(info.get("live_status") or 0)
    except Exception:
        live_status = 0
    if live_status != 1:
        return _fail(site, "LangLive 主播当前未开播")
    hls = []
    flv = []
    if info.get("liveurl_hls"):
        hls.append(str(info.get("liveurl_hls")))
    if info.get("liveurl"):
        flv.append(str(info.get("liveurl")))
    if not hls and not flv:
        return _fail(site, "LangLive 未返回直播流地址")
    if hls:
        try:
            _s2, _f2, manifest = http.get_text(hls[0], max_bytes=300_000)
            variants = _m3u8_variants(manifest, hls[0])
            if variants:
                hls = variants + hls[1:]
        except Exception:
            pass
    return {"ok": True, "site": site, "live": True, "id": room_id,
            "title": str(info.get("room_name") or info.get("live_title") or ("LangLive " + room_id)),
            "author": str(info.get("nickname") or ""), "hls": hls, "flv": flv, "entries": [],
            "headers": {"referer": "https://www.lang.live/", "origin": "https://www.lang.live",
                        "user_agent": _MOBILE_UA},
            "engine": "langlive_dlr_live"}


def _live_picarto(url, ctx):
    site = "picarto"
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        segs = [x for x in (p.path or "").split("/") if x]
    except Exception:
        segs = []
    channel = segs[-1] if segs else ""
    if not channel:
        return _fail(site, "无法从链接识别 Picarto 频道名")
    http = ctx.http(referer="https://picarto.tv/%s" % channel, cookie=ctx.cookie)
    try:
        _st, j = _get_json(http, "https://ptvintern.picarto.tv/api/channel/detail/%s"
                               % urllib.parse.quote(channel, safe=""),
                               headers={"Accept": "application/json"}, max_bytes=500_000)
    except Exception as e:
        return _fail(site, "Picarto 接口异常：" + type(e).__name__)
    ch = (j or {}).get("channel") if isinstance(j, dict) else None
    if not isinstance(ch, dict):
        return _fail(site, "Picarto 接口未返回数据")
    if not ch.get("online"):
        return _fail(site, "Picarto 频道当前未开播")
    name = str(ch.get("name") or channel)
    m3u8 = "https://1-edge1-us-newyork.picarto.tv/stream/hls/golive+%s/index.m3u8" % name
    hls = [m3u8]
    try:
        _st2, _f2, manifest = http.get_text(m3u8, max_bytes=300_000)
        variants = _m3u8_variants(manifest, m3u8)
        if variants:
            hls = variants
    except Exception:
        pass
    return {"ok": True, "site": site, "live": True, "id": name,
            "title": str(ch.get("title") or ("Picarto " + name)), "author": name,
            "hls": hls, "flv": [], "entries": [],
            "headers": {"referer": "https://picarto.tv/%s" % name, "user_agent": _DESKTOP_UA},
            "engine": "picarto_dlr_live"}


def _live_shopee(url, ctx):
    site = "shopee_live"
    http = ctx.http(referer="https://live.shopee.sg/", mobile=True, cookie=ctx.cookie)
    final_url = str(url or "")
    try:
        _st, final_url, html = http.get_text(url, max_bytes=600_000)
    except Exception:
        final_url = str(url or "")
    try:
        p = urllib.parse.urlsplit(final_url)
        host = (p.hostname or "").lower()
        q = urllib.parse.parse_qs(p.query or "")
    except Exception:
        host, q = "", {}
    if "live.shopee." in host:
        suffix = host.split("live.shopee.", 1)[1]
    elif "shopee." in host:
        suffix = host.split("shopee.", 1)[1]
    else:
        return _fail(site, "无法从链接识别 Shopee Live 站点区域")
    session_id = (q.get("session") or [""])[0]
    uid = (q.get("uid") or [""])[0]
    api_host = "https://live.shopee.%s" % suffix
    headers = {"Referer": final_url, "Accept": "application/json, text/plain, */*"}
    if not session_id and uid:
        try:
            _s, j = _get_json(http, api_host + "/api/v1/shop_page/live/ongoing?uid=%s" % urllib.parse.quote(uid),
                                  headers=headers, max_bytes=600_000)
            ongoing = ((j or {}).get("data") or {}).get("ongoing_live") if isinstance(j, dict) else None
            if isinstance(ongoing, dict):
                session_id = str(ongoing.get("session_id") or "")
        except Exception as e:
            return _fail(site, "Shopee Live 进行中接口异常：" + type(e).__name__)
    if not session_id:
        return _fail(site, "Shopee Live 主播当前未开播或无法识别场次")
    try:
        _s2, j2 = _get_json(http, api_host + "/api/v1/session/%s" % urllib.parse.quote(session_id),
                                 headers=headers, max_bytes=800_000)
    except Exception as e:
        return _fail(site, "Shopee Live 场次接口异常：" + type(e).__name__)
    data = (j2 or {}).get("data") if isinstance(j2, dict) else None
    sess = data.get("session") if isinstance(data, dict) and isinstance(data.get("session"), dict) else None
    if not isinstance(sess, dict):
        return _fail(site, "Shopee Live 场次接口未返回数据")
    try:
        status = int(sess.get("status") or 0)
    except Exception:
        status = 0
    if status != 1:
        return _fail(site, "Shopee Live 主播当前未开播")
    play_url = str(sess.get("play_url") or "")
    if not play_url:
        return _fail(site, "Shopee Live 未返回播放地址")
    flv = [play_url] if ".flv" in play_url.lower() or ".m3u8" not in play_url.lower() else []
    hls = [play_url] if ".m3u8" in play_url.lower() else []
    if not flv and not hls:
        flv = [play_url]
    return {"ok": True, "site": site, "live": True, "id": session_id,
            "title": str(sess.get("title") or ("Shopee Live " + session_id)),
            "author": str(sess.get("nickname") or ""), "hls": hls, "flv": flv, "entries": [],
            "headers": {"referer": final_url or api_host, "user_agent": _MOBILE_UA},
            "engine": "shopee_dlr_live"}


# ======================================================================
# 导出表（由 site_extractors.py 合并调度）
# ======================================================================
VIDEO_HANDLERS = {
    "youtube": _ex_youtube,
    "x": _ex_x,
    "facebook": _ex_facebook,
    "instagram": _ex_instagram,
    "tiktok": _ex_tiktok,
    "vimeo": _ex_vimeo,
    "reddit": _ex_reddit,
    "pinterest": _ex_pinterest,
    "tumblr": _ex_tumblr,
    "vk": _ex_vk,
    "odysee": _ex_odysee,
    "bitchute": _ex_bitchute,
    "rumble": _ex_rumble,
    "threads": _ex_threads,
    "ok": _ex_ok,
    "kwai": _ex_kwai,
    "triller": _ex_triller,
}

LIVE_HANDLERS = {
    "youtube": _live_youtube,
    "twitch": _live_twitch,
    "tiktok": _live_tiktok,
    "soop": _live_soop,
    "chzzk": _live_chzzk,
    "showroom": _live_showroom,
    "twitcasting": _live_twitcasting,
    "17live": _live_17live,
    "langlive": _live_langlive,
    "picarto": _live_picarto,
    "shopee_live": _live_shopee,
}

# 这些站点没有 yt-dlp 可用提取器（2026.12.12 实测），由原生方案直接作为主引擎
NATIVE_PRIMARY_IDS = {"threads", "ok", "kwai", "triller"}

# 原生兜底元数据（yt-dlp 为主引擎、原生解析为失败回退）
ADAPTER_INFO = {
    "youtube": {
        "zh": "YouTube", "en": "YouTube", "kind": "video+live", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native", "live_engine": "yt-dlp",
        "live_fallback": True,
        "source": "yt-dlp YouTube 提取器组（主）+ lux/DLR 页面 playerResponse 兜底（副）",
        "desc": "主链路走 yt-dlp 完整提取器（多客户端/JS 挑战/DASH/字幕/直播，人机验证自动多参数重试）；失败时用页面内嵌 ytInitialPlayerResponse / hlsManifestUrl 原生兜底",
    },
    "x": {
        "zh": "X", "en": "X", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native",
        "source": "yt-dlp twitter 提取器（主）+ lux twitter 配置接口/页面视频地址（副）",
        "desc": "主链路 yt-dlp 支持推文/多视频/转推；失败时用推文视频配置接口（Bearer）与 video.twimg.com 页面地址兜底，浏览器登录 Cookie 自动注入",
    },
    "vimeo": {
        "zh": "Vimeo", "en": "Vimeo", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native",
        "source": "yt-dlp Vimeo 提取器（主）+ lux vimeo playerConfig（副）",
        "desc": "主链路 yt-dlp（域名/密码/多清晰度）；失败时解析 player.vimeo.com 的 playerConfig progressive/HLS/DASH 地址，支持 unlisted hash",
    },
    "dailymotion": {
        "zh": "Dailymotion", "en": "Dailymotion", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native",
        "source": "yt-dlp dailymotion 提取器（主）+ 通用页面兜底（副）",
        "desc": "yt-dlp 完整提取多清晰度 HLS/MP4；失败时对页面 JSON-LD/og:video/视频直链做通用兜底",
    },
    "twitch": {
        "zh": "Twitch", "en": "Twitch", "kind": "video+live", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native", "live_engine": "yt-dlp",
        "live_fallback": True,
        "source": "yt-dlp Twitch 提取器（主）+ DouyinLiveRecorder GQL/usher 直播（副）",
        "desc": "点播/剪辑走 yt-dlp；直播失败时用 GQL PlaybackAccessToken + usher 主清单原生解析 HLS 多档流，并保留跳转与 Cookie",
    },
    "rumble": {
        "zh": "Rumble", "en": "Rumble", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native",
        "source": "yt-dlp Rumble 提取器（主）+ lux embedJS ua 多清晰度（副）",
        "desc": "失败时解析 Rumble 页面 JSON-LD embedUrl，再调用 embedJS 接口取 mp4/webm/hls/tar 多档清晰度",
    },
    "odysee": {
        "zh": "Odysee", "en": "Odysee", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native",
        "source": "yt-dlp lbry 提取器（主）+ lux Odysee JSON-LD contentUrl（副）",
        "desc": "失败时读取页面 JSON-LD VideoObject 的 contentUrl 直链",
    },
    "bitchute": {
        "zh": "BitChute", "en": "BitChute", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native",
        "source": "yt-dlp BitChute 提取器（主）+ lux beta9 embed API（副）",
        "desc": "失败时调用官方公开 beta9/embed 接口解析 media_url 与标题",
    },
    "tiktok": {
        "zh": "TikTok", "en": "TikTok", "kind": "video+live", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native", "live_engine": "yt-dlp",
        "live_fallback": True,
        "source": "yt-dlp TikTok 提取器（主）+ Douyin_TikTok_Download_API 签名接口/lux 页面/直播（副）",
        "desc": "主链路 yt-dlp；失败时走移植自 DTDA 的 TikTok Web 签名请求（x-dynosaur/x-gnarly/x-bogus + device_id），再兜底页面 SIGI_STATE/UNIVERSAL_DATA 与直播 pull_data.stream_data",
    },
    "instagram": {
        "zh": "Instagram", "en": "Instagram", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native",
        "source": "yt-dlp Instagram 提取器（主）+ lux embed/captioned gql_data（副）",
        "desc": "主链路 yt-dlp（登录 Cookie 自动注入）；失败时解析 embed 页 gql_data/shortcode_media 与主页面视频字段，支持多视频 sidecar",
    },
    "facebook": {
        "zh": "Facebook", "en": "Facebook", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native",
        "source": "yt-dlp Facebook 提取器（主）+ lux playable_url + HD 字段（副）",
        "desc": "失败时解析页面 playable_url/quality_hd、browser_native_hd/sd_url、hd_src_no_ratelimit 与 og:video",
    },
    "reddit": {
        "zh": "Reddit", "en": "Reddit", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native",
        "source": "yt-dlp Reddit 提取器（主）+ lux HLS/DASH + reddit_video JSON（副）",
        "desc": "失败时读取 reddit_video 的 hls_url/fallback_url 或页面 v.redd.it HLSPlaylist / DASH / preview gif",
    },
    "vk": {
        "zh": "VK", "en": "VK", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native",
        "source": "yt-dlp VK 提取器（主）+ lux vk 移动页 source（副）",
        "desc": "失败时改用 m.vk.com 移动页（附带高清晰度所需 Cookie）解析 h1 标题与 <source> 多档直链",
    },
    "ok": {
        "zh": "OK.ru", "en": "OK.ru", "kind": "video", "verified": "fixture",
        "engine": "native",
        "source": "本软件原生 OK.ru videoPlayerMetadata + 页面 flashvars metadata 适配（yt-dlp OdnoklassnikiIE 兜底）",
        "desc": "匿名 API 返回登录页时解析页面内嵌 metadata JSON 获取多清晰度视频，失败再回退 JSON-LD/直链与 yt-dlp OdnoklassnikiIE",
    },
    "pinterest": {
        "zh": "Pinterest", "en": "Pinterest", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native",
        "source": "yt-dlp Pinterest 提取器（主）+ lux contentUrl 正则（副）",
        "desc": "失败时解析 JSON-LD VideoObject / contentUrl 的 v1.pinimg.com 视频直链",
    },
    "tumblr": {
        "zh": "Tumblr", "en": "Tumblr", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native",
        "source": "yt-dlp Tumblr 提取器（主）+ lux iframe/source 解析（副）",
        "desc": "失败时解析 JSON-LD / tumblr.com/video iframe / source / media.tumblr.com 直链",
    },
    "snapchat": {
        "zh": "Snapchat", "en": "Snapchat", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native",
        "source": "yt-dlp SnapchatSpotlight 提取器（主）+ 通用页面兜底（副）",
        "desc": "主链路 yt-dlp；失败时对 JSON-LD/og:video/视频标签做通用兜底",
    },
    "likee": {
        "zh": "Likee", "en": "Likee", "kind": "video", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native",
        "source": "yt-dlp Likee 提取器（主）+ 通用页面兜底（副）",
        "desc": "主链路 yt-dlp；失败时对页面 JSON-LD/og:video/视频直链做通用兜底",
    },
    "triller": {
        "zh": "Triller", "en": "Triller", "kind": "video", "verified": "fixture",
        "engine": "native",
        "source": "本软件原生 Triller JSON-LD/og:video 适配（yt-dlp 2026.12.12 无 Triller 提取器）",
        "desc": "解析页面 JSON-LD VideoObject、og:video 与媒体直链，未命中回退 yt-dlp 通用解析",
    },
    "kwai": {
        "zh": "Kwai", "en": "Kwai", "kind": "video", "verified": "fixture",
        "engine": "native",
        "source": "本软件原生 Kwai 页面状态/photoUrl 适配（yt-dlp 2026.12.12 无 Kwai 提取器）",
        "desc": "解析 __APOLLO_STATE__/__NEXT_DATA__/__INITIAL_STATE__ 与 photoUrl 多流，未命中回退 yt-dlp 通用解析",
    },
    "threads": {
        "zh": "Threads", "en": "Threads", "kind": "video", "verified": "fixture",
        "engine": "native",
        "source": "lux threads embed 页面 video/source 解析（yt-dlp 2026.12.12 无 Threads 提取器）",
        "desc": "抓取 Threads 帖子 embed 页的 <video><source> 与页面 video_url 字段，失败回退 yt-dlp 通用解析",
    },
    "soop": {
        "zh": "SOOP Live", "en": "SOOP Live", "kind": "live", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native", "live_engine": "yt-dlp",
        "live_fallback": True,
        "source": "yt-dlp SOOP 提取器（主）+ DouyinLiveRecorder 全球版 API + master.m3u8（副）",
        "desc": "直播主链路 yt-dlp；失败时调用 api.sooplive.com 全球版 stream/channel 信息并解析 global-media master.m3u8",
    },
    "chzzk": {
        "zh": "CHZZK", "en": "CHZZK", "kind": "live", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native", "live_engine": "yt-dlp",
        "live_fallback": True,
        "source": "yt-dlp CHZZK 提取器（主）+ DouyinLiveRecorder v3 live-detail/livePlaybackJson（副）",
        "desc": "直播主链路 yt-dlp；失败时调用 api.chzzk.naver.com v3 channels/{id}/live-detail 并解析 livePlaybackJson 的 HLS 路径",
    },
    "twitcasting": {
        "zh": "TwitCasting", "en": "TwitCasting", "kind": "live", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native", "live_engine": "yt-dlp",
        "live_fallback": True,
        "source": "yt-dlp TwitCasting 提取器（主）+ DouyinLiveRecorder streamserver.php tc-hls（副）",
        "desc": "直播主链路 yt-dlp；失败时解析页面 data-is-onlive 与 streamserver.php 的 high/medium/low HLS 流",
    },
    "showroom": {
        "zh": "SHOWROOM", "en": "SHOWROOM", "kind": "live", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native", "live_engine": "yt-dlp",
        "live_fallback": True,
        "source": "yt-dlp SHOWROOM 提取器（主）+ DouyinLiveRecorder live_info/streaming_url（副）",
        "desc": "直播主链路 yt-dlp；失败时调用 showroom-live.com 的 live_info 与 streaming_url（hls_all）接口",
    },
    "17live": {
        "zh": "17LIVE", "en": "17LIVE", "kind": "live", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native", "live_engine": "yt-dlp",
        "live_fallback": True,
        "source": "yt-dlp 17live 提取器（主）+ DouyinLiveRecorder wap-api 房间/开播接口（副）",
        "desc": "直播主链路 yt-dlp；失败时调用 wap-api.17app.co 的房间/开播状态接口取 rtmpURLs 直播地址",
    },
    "langlive": {
        "zh": "LangLive", "en": "LangLive", "kind": "live", "verified": "fixture",
        "engine": "", "fallback_engine": "native", "live_engine": "native",
        "source": "DouyinLiveRecorder api.lang.live langweb/v1/room/liveinfo（yt-dlp 无 LangLive 提取器）",
        "desc": "原生调用 api.lang.live 的 liveinfo 接口解析 liveurl/liveurl_hls 双通道",
    },
    "picarto": {
        "zh": "Picarto", "en": "Picarto", "kind": "live", "verified": "fixture",
        "engine": "yt-dlp", "fallback_engine": "native", "live_engine": "yt-dlp",
        "live_fallback": True,
        "source": "yt-dlp picarto 提取器（主）+ DouyinLiveRecorder ptvintern channel/detail（副）",
        "desc": "直播主链路 yt-dlp；失败时调用 ptvintern.picarto.tv 的频道详情接口并拼接 HLS 地址",
    },
    "shopee_live": {
        "zh": "Shopee Live", "en": "Shopee Live", "kind": "live", "verified": "fixture",
        "engine": "", "fallback_engine": "native", "live_engine": "native",
        "source": "DouyinLiveRecorder Shopee Live session 接口（yt-dlp 无 Shopee Live 提取器）",
        "desc": "原生跟随分享链接定位站点区域，调用 ongoing/session 接口取直播 play_url（FLV/HLS）",
    },
}