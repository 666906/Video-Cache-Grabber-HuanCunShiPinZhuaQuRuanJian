# -*- coding: utf-8 -*-
"""非标准媒体类型适配（v5.0.0）：微信公众号文章/视频号、普通音乐页、图片图集。

定位：
  · yt-dlp 和现有站点提取器覆盖不到时，作为链接下载失败后的最后兜底；
  · 只提取页面公开 HTML / JSON-LD 中真实存在的媒体地址，不伪造接口、不猜测加密参数；
  · 视频号（channels.weixin.qq.com）页面接口加密且需登录，本模块只做公开 HTML 检查与明确提示，
    实际下载请依赖内置浏览器播放时的网络层嗅探/深度嗅探（已经支持视频号域名注入）；
  · 图片图集/音乐单曲支持直接下载到保存目录，保留原顺序并原子写入。

主要函数：
  classify_url(url) -> "wechat_channels" | "wechat_article" | "music" | "image_gallery" | ""
  extract_media_from_html(html, base_url, preferred="") -> {title, kind, items:[{url,type,ext}]}
  fetch_and_extract(url, headers=None, proxy="", timeout=20.0) -> dict
  download_media(result, out_dir, ...) -> (files, error)
"""
import html as _html
import json
import os
import re
import urllib.parse
import urllib.request

_VIDEO_EXT = ("mp4", "m3u8", "webm", "flv", "mov", "m4v", "ts", "mkv")
_AUDIO_EXT = ("mp3", "m4a", "aac", "flac", "wav", "ogg", "opus")
_IMAGE_EXT = ("jpg", "jpeg", "png", "webp", "gif", "avif", "bmp")
_EXT_TYPE = {}
for _e in _VIDEO_EXT:
    _EXT_TYPE[_e] = "video"
for _e in _AUDIO_EXT:
    _EXT_TYPE[_e] = "audio"
for _e in _IMAGE_EXT:
    _EXT_TYPE[_e] = "image"

_CT_EXT = {
    "video/mp4": "mp4", "video/webm": "webm", "video/quicktime": "mov", "video/x-flv": "flv",
    "video/mp2t": "ts", "application/vnd.apple.mpegurl": "m3u8", "application/x-mpegurl": "m3u8",
    "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/aac": "aac", "audio/flac": "flac",
    "audio/wav": "wav", "audio/x-wav": "wav", "audio/ogg": "ogg", "audio/opus": "opus",
    "image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif",
    "image/avif": "avif",
}

_MUSIC_HOSTS = ("music.163.com", "y.qq.com", "i.y.qq.com", "c.y.qq.com", "kugou.com", "kuwo.cn",
                "migu.cn", "music.migu.cn", "5sing.kugou.com", "lizhi.fm", "qingting.fm",
                "ximalaya.com", "music.weibo.com", "music.youtube.com")
_IMAGE_HOST_HINTS = ("weibo.com", "weibo.cn", "xiaohongshu.com", "xhslink.com", "douyin.com",
                     "iesdouyin.com", "tuchong.com", "500px.com", "pexels.com", "unsplash.com",
                     "pixiv.net", "duitang.com", "huaban.com", "lofter.com", "zcool.com.cn")
_IMAGE_PATH_RE = re.compile(r"/(?:photos?|album|pic|pics|gallery|note|explore|status|mblogpic|p/|photo/|pin/|illust)", re.I)
_SKIP_IMG_RE = re.compile(r"(?:logo|avatar|icon|sprite|blank|loading|qrcode|emoji|favicon|advert|banner_ad)", re.I)
_MEDIA_URL_RE = re.compile(
    r"https?(?::|\\u003a|\\x3a)(?://|\\/\\/|\\u002f\\u002f|\\x2f\\x2f)[^\s\"'<>\\]+?"
    r"(?:\.(?:%s))(?:[^\s\"'<>\\]*)?" % "|".join(_VIDEO_EXT + _AUDIO_EXT + _IMAGE_EXT), re.I)
_WX_MEDIA_RE = re.compile(
    r"https?://(?:mpvideo\.qpic\.cn|finder\.video\.qq\.com|video\.qpic\.cn|mmbiz\.qpic\.cn)/[^\s\"'<>\\]+",
    re.I)


def _esc(s):
    return _html.unescape(str(s or "")).strip()


def _decode_js_url(s):
    s = _esc(s)
    s = s.replace("\\u002F", "/").replace("\\u002f", "/").replace("\\/", "/")
    s = s.replace("\\u0026", "&").replace("\\x26", "&").replace("\\x2f", "/").replace("\\x3a", ":")
    return s.strip().strip("\"'")


def _ext_of(url):
    try:
        p = urllib.parse.urlparse(str(url or ""))
        path = urllib.parse.unquote(p.path or "")
        ext = os.path.splitext(path)[1].lower().lstrip(".")
        if ext in _EXT_TYPE:
            return ext
        # 部分地址把扩展名放在查询参数里（如 format=mp4 / type=mp3）
        q = urllib.parse.parse_qs(p.query)
        for k in ("format", "type", "ext", "fmt"):
            v = str((q.get(k) or [""])[0]).lower().lstrip(".")
            if v in _EXT_TYPE:
                return v
    except Exception:
        pass
    return ""



def classify_url(url):
    try:
        p = urllib.parse.urlparse(str(url or ""))
        h = (p.hostname or "").lower().rstrip(".")
        path = p.path or ""
    except Exception:
        return ""
    if not h:
        return ""
    if h == "channels.weixin.qq.com" or (h.endswith("weixin.qq.com") and "/sph" in path):
        return "wechat_channels"
    if h == "mp.weixin.qq.com":
        return "wechat_article"
    if any(h == d or h.endswith("." + d) for d in _MUSIC_HOSTS):
        return "music"
    if any(h == d or h.endswith("." + d) for d in _IMAGE_HOST_HINTS):
        if _IMAGE_PATH_RE.search(path) or h in ("xhslink.com",):
            return "image_gallery"
        # 抖音图文笔记链接
        if h.endswith("douyin.com") and "/note/" in path:
            return "image_gallery"
    return ""


def _parse_json_ld(html_text):
    out = []
    for m in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
                         html_text, re.I | re.S):
        raw = (m.group(1) or "").strip()
        raw = re.sub(r"^\s*<!--|-->\s*$", "", raw).strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        out.append(data)
    return out


def _walk_json(obj, add_url, depth=0):
    if depth > 10 or obj is None:
        return
    if isinstance(obj, dict):
        typ = str(obj.get("@type") or "").lower()
        if any(t in typ for t in ("audioobject", "musicrecording", "videoobject", "imageobject", "imagegallery")):
            for k in ("contentUrl", "contentURL", "url", "thumbnailUrl", "embedUrl"):
                v = obj.get(k)
                if isinstance(v, str) and v.startswith(("http://", "https://", "//")):
                    is_thumb = "thumbnail" in k.lower()
                    if not is_thumb:
                        add_url(v, "", "")
            for k in ("associatedMedia", "audio", "video", "image", "images"):
                _walk_json(obj.get(k), add_url, depth + 1)
        for k, v in obj.items():
            lk = str(k).lower()
            if isinstance(v, str) and v.startswith(("http://", "https://", "//")):
                if any(t in lk for t in ("playurl", "play_url", "musicurl", "music_url", "audiourl", "audio_url",
                                         "videourl", "video_url", "mp3", "m4a", "hls", "m3u8", "contenturl",
                                         "src", "url", "images", "pics")):
                    hint = "image" if any(x in lk for x in ("image", "pic", "img", "cover")) else ""
                    add_url(v, hint, "")
            elif isinstance(v, (dict, list)):
                _walk_json(v, add_url, depth + 1)
    elif isinstance(obj, list):
        for it in obj[:400]:
            _walk_json(it, add_url, depth + 1)


def _pick_srcset(srcset):
    best = ""
    best_score = -1
    for part in str(srcset or "").split(","):
        bits = part.strip().split()
        if not bits:
            continue
        u = bits[0]
        score = 1
        if len(bits) > 1 and bits[1].endswith("w"):
            try:
                score = int(bits[1][:-1])
            except Exception:
                score = 1
        if score >= best_score:
            best, best_score = u, score
    return best


def extract_media_from_html(html_text, base_url="", preferred=""):
    """从 HTML 提取公开媒体地址；返回 {title, kind, items}，items 顺序尽量保持页面顺序。"""
    raw = str(html_text or "")
    title = ""
    m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']*)', raw, re.I)
    if not m:
        m = re.search(r'<meta[^>]+content=["\']([^"\']*)["\'][^>]+property=["\']og:title["\']', raw, re.I)
    if m:
        title = _esc(m.group(1))
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.I | re.S)
        if m:
            title = _esc(m.group(1))
    title = re.sub(r"\s+", " ", title)[:160] or "media"

    items = []
    seen = set()

    def _abs(u):
        u = _decode_js_url(u)
        if not u:
            return ""
        if u.startswith("//"):
            scheme = urllib.parse.urlparse(base_url).scheme or "https"
            u = scheme + ":" + u
        elif u.startswith("/"):
            try:
                u = urllib.parse.urljoin(base_url, u)
            except Exception:
                return ""
        if not re.match(r"^https?://", u, re.I):
            return ""
        return u

    def add_url(u, hint="", ext_hint=""):
        u = _abs(u)
        if not u or u in seen or len(items) >= 200:
            return
        low = u.lower()
        if low.startswith("data:") or low.endswith(".svg"):
            return
        if _SKIP_IMG_RE.search(low) and (hint == "image" or not hint):
            return
        ext = (ext_hint or _ext_of(u)).lower()
        if ext in _EXT_TYPE:
            typ = _EXT_TYPE[ext]
        elif hint in ("video", "audio", "image"):
            typ, ext = hint, {"video": "mp4", "audio": "mp3", "image": "jpg"}[hint]
        else:
            return
        if hint and ext in _EXT_TYPE and _EXT_TYPE[ext] != hint:
            # 页面明确标注的类型优先（例如封面图 URL 被误标为视频时不采信）
            return
        if typ == "image":
            # 过滤常见的 1x1 像素/极小图标路径特征
            if any(x in low for x in ("spacer.gif", "1x1", "pixel.gif", "transparent.png")):
                return
        seen.add(u)
        items.append({"url": u, "type": typ, "ext": ext or "jpg"})

    # 1) JSON-LD
    for data in _parse_json_ld(raw):
        _walk_json(data, add_url)

    # 2) OpenGraph / Twitter Card
    for prop, hint in (("og:video", "video"), ("og:video:url", "video"),
                       ("og:audio", "audio"), ("og:audio:url", "audio"),
                       ("og:image", "image"), ("twitter:image", "image")):
        for pat in (r'<meta[^>]+property=["\']%s["\'][^>]+content=["\']([^"\']+)' % re.escape(prop),
                    r'<meta[^>]+name=["\']%s["\'][^>]+content=["\']([^"\']+)' % re.escape(prop),
                    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']%s["\']' % re.escape(prop)):
            for mm in re.finditer(pat, raw, re.I):
                if hint == "image" and not preferred.startswith("image") and preferred in ("music", "wechat_article"):
                    # 文章/音乐页的封面图只有没有任何音视频时才保留，避免下载一堆无关封面
                    continue
                add_url(mm.group(1), hint)

    # 3) <video>/<audio>/<source>/<img> 标签
    for tag in ("video", "audio"):
        for mm in re.finditer(r"<%s\b[^>]*>(.*?)</%s>" % (tag, tag), raw, re.I | re.S):
            block = mm.group(0)
            for attr in re.finditer(r'(?:src|data-src)=["\']([^"\']+)["\']', block, re.I):
                add_url(attr.group(1), tag)
            for attr in re.finditer(r'<source[^>]+src=["\']([^"\']+)["\']', block, re.I):
                add_url(attr.group(1), tag)
    for mm in re.finditer(r"<img\b[^>]*>", raw, re.I):
        tag_s = mm.group(0)
        src = ""
        for attr in ("data-original", "data-src", "data-lazy-src", "src"):
            am = re.search(r'%s=["\']([^"\']+)["\']' % attr, tag_s, re.I)
            if am and not am.group(1).startswith("data:"):
                src = am.group(1)
                break
        if not src:
            sm = re.search(r'srcset=["\']([^"\']+)["\']', tag_s, re.I)
            if sm:
                src = _pick_srcset(sm.group(1))
        if src and (preferred in ("image_gallery", "wechat_article") or len(src) > 30):
            add_url(src, "image")

    # 4) 脚本/JSON 字符串中的转义媒体 URL
    # 同时扫描原文和反转义副本：JS/JSON 常见 https:\/\/host\/path\/a.mp4，
    # 仅扫原文时正则会在第一个 \/ 处截断，漏掉 mpvideo.qpic.cn 等真实视频地址。
    raw_unesc = (raw.replace("\\/", "/").replace("\\u002F", "/").replace("\\u002f", "/")
                 .replace("\\x2f", "/").replace("\\x2F", "/").replace("\\u003a", ":")
                 .replace("\\u003A", ":").replace("\\x3a", ":").replace("\\x3A", ":")
                 .replace("\\u0026", "&").replace("\\x26", "&"))
    for chunk in (raw, raw_unesc):
        for mm in _MEDIA_URL_RE.finditer(chunk):
            u = _decode_js_url(mm.group(0))
            ext = _ext_of(u)
            if ext:
                add_url(u, "", ext)
        for mm in _WX_MEDIA_RE.finditer(chunk):
            add_url(mm.group(0), "video", "mp4")

    # 去重计数
    vids = [it for it in items if it["type"] == "video"]
    auds = [it for it in items if it["type"] == "audio"]
    imgs = [it for it in items if it["type"] == "image"]
    pref = str(preferred or "").lower()
    if pref in ("music", "wechat_channels", "wechat_article"):
        # 有音视频时不要把封面图一起下载；全都没有时才退回图片
        media = vids + auds
        if media:
            items = media + (imgs[:1] if pref == "wechat_article" else [])
        else:
            items = imgs[:80]
    elif pref == "image_gallery":
        # 图集优先图片；若页面里实际是视频（如带视频的笔记）则保留视频
        if len(imgs) >= 1:
            items = imgs[:100] + vids[:5]
        else:
            items = vids + auds
    elif not pref:
        # 自动：视频 > 音频 > 图片（照片很多时按图集）
        if vids or auds:
            items = vids + auds
        else:
            items = imgs[:100]
    if not items:
        kind = "empty"
    elif any(it["type"] == "video" for it in items):
        kind = "video"
    elif any(it["type"] == "audio" for it in items):
        kind = "audio"
    else:
        kind = "image_gallery"
    return {"title": title, "kind": kind, "items": items, "preferred": pref}


_ALT_REDIRECT_STRIP_HEADERS = frozenset((
    "cookie", "authorization", "proxy-authorization", "x-api-key", "x-auth-token",
    "x-csrf-token", "x-xsrf-token", "x-session-id",
))


class _SafeAltRedirectHandler(urllib.request.HTTPRedirectHandler):
    """跨站/HTTPS→HTTP 降级重定向时剥离 Cookie/Authorization 等凭据（R1）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return None
        def _org(u):
            su = urllib.parse.urlsplit(str(u or ""))
            sc = (su.scheme or "").lower()
            ho = (su.hostname or "").lower().strip(".")
            try:
                po = su.port
            except Exception:
                po = None
            if po is None:
                po = 443 if sc == "https" else (80 if sc == "http" else None)
            return sc, ho, po
        try:
            old_o = _org(req.full_url)
            new_o = _org(new.full_url or newurl)
            downgrade = (old_o[0] == "https" and new_o[0] != "https")
            if old_o != new_o or downgrade:
                for store in (new.headers, new.unredirected_hdrs):
                    for name in list(store.keys()):
                        if str(name).strip().lower() in _ALT_REDIRECT_STRIP_HEADERS:
                            store.pop(name, None)
        except Exception:
            pass
        return new


def _http_get(url, headers=None, proxy="", timeout=20.0, max_bytes=16 * 1024 * 1024):
    hdr = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
           "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8"}
    for k, v in dict(headers or {}).items():
        if v is None:
            continue
        lk = str(k).lower()
        if lk == "referer":
            hdr["Referer"] = str(v)
        elif lk == "user_agent":
            hdr["User-Agent"] = str(v)
        elif lk == "cookie":
            hdr["Cookie"] = str(v)
        elif lk == "origin":
            hdr["Origin"] = str(v)
        else:
            hdr[str(k)] = str(v)
    p = str(proxy or "").strip()
    if p:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": p, "https": p}), _SafeAltRedirectHandler())
    else:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _SafeAltRedirectHandler())
    req = urllib.request.Request(url, headers=hdr)
    with opener.open(req, timeout=timeout) as r:
        data = r.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("页面超过大小上限")
        return data, dict(r.headers.items()), getattr(r, "status", 200)


def fetch_and_extract(url, headers=None, proxy="", timeout=20.0):
    """抓取页面并提取媒体；返回 {ok, kind, title, items, error}。"""
    url = str(url or "").strip()
    kind0 = classify_url(url)
    if not re.match(r"^https?://", url, re.I):
        return {"ok": False, "kind": kind0, "title": "", "items": [], "error": "链接格式不正确"}
    try:
        data, _rh, status = _http_get(url, headers, proxy, timeout)
    except Exception as e:
        return {"ok": False, "kind": kind0, "title": "", "items": [],
                "error": "页面抓取失败：" + repr(e)[:140]}
    try:
        html_text = data.decode("utf-8-sig")
    except Exception:
        html_text = data.decode("utf-8", "replace")
    res = extract_media_from_html(html_text, base_url=url, preferred=kind0)
    if not res["items"]:
        if kind0 == "wechat_channels":
            msg = ("视频号页面接口加密且需要登录，无法从静态 HTML 直接解析；"
                   "请在本软件内置浏览器播放该视频，由网络层/深度嗅探自动捕获（视频号域名已加入深度嗅探白名单）")
        elif kind0 == "music":
            msg = "页面里没有发现公开音频直链（站点可能需要登录或动态加载），请在浏览器播放后自动抓取"
        elif kind0 == "wechat_article":
            msg = "文章里没有发现公开的视频/音频/图片地址（可能已失效或需要登录）"
        else:
            msg = "页面里没有发现可下载的媒体地址"
        return {"ok": False, "kind": kind0 or res["kind"], "title": res["title"], "items": [], "error": msg}
    return {"ok": True, "kind": kind0 or res["kind"], "title": res["title"], "items": res["items"],
            "error": "", "page_url": url}


def _safe_title(s):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(s or "media")).strip(" .")
    return (s or "media")[:80]


def _looks_like_payload(ext, head):
    h = bytes(head or b"")[:64].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if h.startswith((b"<!doctype html", b"<html", b"{", b"[")):
        return False
    if ext in ("jpg", "jpeg"):
        return head[:2] == b"\xff\xd8" or b"JFIF" in head[:32] or b"Exif" in head[:32]
    if ext == "png":
        return head[:8] == b"\x89PNG\r\n\x1a\n"
    if ext == "gif":
        return head[:4] in (b"GIF8",)
    if ext == "webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext == "avif":
        return b"ftyp" in head[:32]
    if ext == "mp3":
        return head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)
    if ext in ("m4a", "mp4", "mov", "m4v"):
        return head[4:8] in (b"ftyp", b"moov", b"mdat", b"free", b"wide")
    if ext in ("flac",):
        return head[:4] == b"fLaC"
    if ext in ("ogg", "opus"):
        return head[:4] == b"OggS"
    if ext == "wav":
        return head[:4] == b"RIFF"
    if ext in ("webm", "mkv"):
        return head[:4] == b"\x1aE\xdf\xa3"
    if ext == "flv":
        return head[:3] == b"FLV"
    if ext == "ts":
        return head[:1] == b"\x47"
    return len(head) >= 4


def download_media(result, out_dir, headers=None, proxy="", timeout=20.0, max_items=100,
                   progress=None, cancel_event=None, ffmpeg_path="", header_for_url=None):
    """把 fetch_and_extract 的结果下载到 out_dir；返回 (saved_file_list, error)。"""
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception as e:
        return [], "无法创建保存目录：%r" % (e,)
    items = list((result or {}).get("items") or [])[:max(1, int(max_items or 100))]
    if not items:
        return [], (result or {}).get("error") or "没有可下载的媒体"
    title = _safe_title((result or {}).get("title") or "media")
    saved = []
    errors = []
    referer = str((result or {}).get("page_url") or "")
    hdr = dict(headers or {})
    if referer and not any(str(k).lower() == "referer" for k in hdr):
        hdr["Referer"] = referer
    total = len(items)
    for idx, it in enumerate(items):
        if cancel_event is not None and cancel_event.is_set():
            break
        u = str(it.get("url") or "")
        typ = str(it.get("type") or "image")
        ext = str(it.get("ext") or "jpg").lower()
        if not u:
            continue
        # 每个媒体条目独立裁剪请求头：解析出的异域 CDN 地址不携带页面站点的 Cookie/Authorization
        try:
            item_hdr = header_for_url(u) if callable(header_for_url) else hdr
        except Exception:
            item_hdr = hdr
        if not isinstance(item_hdr, dict):
            item_hdr = hdr
        tmp = ""
        try:
            suffix = "" if total == 1 else "_%03d" % (idx + 1)
            if ext == "m3u8":
                # HLS 主/媒体清单交给内置修复器下载分片并封装，绝不把 m3u8 文本当成视频保存
                try:
                    import hls_repair
                except Exception as e:
                    errors.append("第 %d 项为 HLS 流但修复器不可用：%s" % (idx + 1, e))
                    continue
                fp = os.path.join(out_dir, "%s%s.mp4" % (title, suffix))
                base, ext2 = os.path.splitext(fp)
                n = 1
                while os.path.exists(fp):
                    n += 1
                    fp = "%s_%d%s" % (base, n, ext2)
                _okp, _errp = hls_repair.repair_hls_to_file(
                    u, fp, headers=item_hdr, proxy=proxy, ffmpeg_path=ffmpeg_path, timeout=timeout)
                if _okp and os.path.isfile(_okp):
                    saved.append({"file": _okp, "url": u, "type": typ, "bytes": os.path.getsize(_okp)})
                else:
                    errors.append("第 %d 项 HLS 失败：%s" % (idx + 1, _errp))
                if progress:
                    try:
                        progress(idx + 1, total)
                    except Exception:
                        pass
                continue
            data, rh, status = _http_get(u, item_hdr, proxy, timeout, max_bytes=1024 * 1024 * 1024)
            if len(data) < 512:
                errors.append("第 %d 项过小" % (idx + 1))
                continue
            ct = str(rh.get("Content-Type") or rh.get("content-type") or "").split(";")[0].strip().lower()
            if ct.startswith(("text/html", "application/json", "text/plain")):
                errors.append("第 %d 项返回 %s 而非媒体" % (idx + 1, ct))
                continue
            if ct in _CT_EXT:
                ext = _CT_EXT[ct]
            if not _looks_like_payload(ext, data[:64]):
                errors.append("第 %d 项文件头校验失败" % (idx + 1))
                continue
            fp = os.path.join(out_dir, "%s%s.%s" % (title, suffix, ext))
            base, ext2 = os.path.splitext(fp)
            n = 1
            while os.path.exists(fp):
                n += 1
                fp = "%s_%d%s" % (base, n, ext2)
            tmp = fp + ".part"
            with open(tmp, "wb") as wf:
                wf.write(data)
            os.replace(tmp, fp)
            tmp = ""
            saved.append({"file": fp, "url": u, "type": typ, "bytes": len(data)})
            if progress:
                try:
                    progress(idx + 1, total)
                except Exception:
                    pass
        except Exception as e:
            errors.append("第 %d 项失败：%s" % (idx + 1, repr(e)[:100]))
            try:
                if tmp and os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
    if not saved:
        return [], ("全部下载失败：" + "；".join(errors[:3])) if errors else "没有可下载的媒体"
    return saved, ""