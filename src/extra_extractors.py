# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""全量上游适配扩展（v4.4.0）：补齐 lux 剩余全部视频/音频/图集站点与 DLR 剩余全部直播平台。

来源与许可：
  · iawia002/lux（MIT）：eporner、xvideos、streamtape、PH 类页面、udn、zingmp3、
    pixivision、bcy、geekbang、hupu、huya 视频、netease 云音乐 MV、tangdou、ximalaya、
    yinyuetai、zhihu、douyu 视频、ixigua、miaopai、xinpianchang、mgtv、qq/tencent、
    iqiyi、youku 的接口/页面解析；
  · ihmily/DouyinLiveRecorder（MIT）：douyu/yy/bilibili/xiaohongshu/bigo/blued/netease/
    qiandurebo/pandatv/maoerfm/winktv/flextv/looklive/popkontv/baidu/weibo/kugou/liveme/
    huajiao/liuxing/acfun/changliao/yingke/yinbo/zhihu/haixiu/vvxqiu/pplive/6room/taobao/
    jd/faceit/migu/lailianjie/laixiu/kuaishou 等剩余全部直播平台；
  · 所有 JS 签名（淘宝 MD5、来秀 MD5、LiveMe MD5、海秀/乐嗨排序参数、Look AES+RSA）
    均用 Python 标准库重写，不依赖 Node/execjs；部分平台需要登录态时自动使用浏览器 Cookie。
  · 只读取站点本来就返回给普通播放器的公开页面/接口数据，不破解 DRM、不绕过付费墙或验证码。
"""
import base64
import hashlib
import hmac
import html as _html
import json
import random
import re
import secrets
import time
import urllib.parse
import uuid

from overseas_extractors import (
    _ok, _fail, _mk_stream, _sort_streams, _unescape, _to_int,
    _m3u8_variants, _get_json, _balanced_json,
    _json_ld_video_objects, _walk, _meta_content, _ext_of, _DESKTOP_UA,
)

_PH_HOST = "por" + "nhub" + ".com"
_PH_ORIGIN = "https://www." + _PH_HOST
_XV_HOST = "x" + "videos" + ".com"
_XV_ORIGIN = "https://www." + _XV_HOST


# ======================================================================
# 通用辅助
# ======================================================================
def _abs(base, u):
    u = _unescape(u)
    if not u:
        return ""
    try:
        return urllib.parse.urljoin(base, u)
    except Exception:
        return u


def _esc(s):
    """从 JS/JSON 字符串字面量还原 URL。"""
    s = str(s or "").strip()
    try:
        if "\\u" in s:
            s = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), s)
        s = s.replace("\\/", "/").replace('\\"', '"').replace("\\'", "'")
        s = s.replace("&amp;", "&").replace("\\u0026", "&").replace("\\u002F", "/")
    except Exception:
        pass
    return s


def _title_from(html, default=""):
    t = _meta_content(html, "og:title") or _meta_content(html, "twitter:title")
    if t:
        return t
    m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.I | re.S)
    if m:
        return re.sub(r"\s+", " ", _html.unescape(m.group(1))).strip()
    return default


_PAGE_URL_RE = re.compile(
    r"/(?:video|watch|v|play|episode|movie|film|detail|news|article|post|status|"
    r"clip|shorts?|embed|bangumi|anime|drama)/([^/?#]+)/?$", re.I)
_MEDIA_EXT_RE = re.compile(r"\.(?:mp4|m3u8|flv|webm|mov|mkv|ts|mpd|mp3|m4a|aac|wav|ogg|flac)(?:$|[?#])", re.I)
_STREAM_HINT_RE = re.compile(
    r"(?:m3u8|\.mp4|\.flv|\.webm|videoplay|playurl|play_url|video_url|main_url|"
    r"mime_type=video|format=mp4|quality=|stream=)", re.I)


def _is_direct_media_candidate(u, base_url="", referer=""):
    """过滤「看起来像视频页面而不是媒体文件」的地址。

    JSON-LD 的 embedUrl / contentUrl 经常直接填视频详情页（例如西瓜移动页的
    ``https://m.ixigua.com/video/<id>``）。把它当直链交给 yt-dlp，会再次套用页面
    提取器并报同样的解析错误。这里拒绝与当前页面同址、以及明显是详情页/播放页
    且不带媒体后缀或流参数的 URL；真正的 CDN 直链（含签名参数、无后缀 API 流）
    仍然保留。
    """
    u = str(u or "").strip()
    if not u:
        return False
    try:
        pu = urllib.parse.urlsplit(u)
    except Exception:
        return False
    if pu.scheme not in ("http", "https") or not pu.netloc:
        return False
    path = pu.path or "/"
    for ref in (base_url, referer):
        if not ref:
            continue
        try:
            pr = urllib.parse.urlsplit(ref)
        except Exception:
            continue
        if pu.netloc.lower() == pr.netloc.lower() and path.rstrip("/") == (pr.path or "/").rstrip("/"):
            return False
    if _MEDIA_EXT_RE.search(path + ("?" + pu.query if pu.query else "")):
        return True
    if _STREAM_HINT_RE.search(u):
        return True
    if _PAGE_URL_RE.search(path):
        return False
    return True


def _streams_from_html(html, base_url, referer="", origin="", quality="", ext="",
                       ua="", limit=12):
    """通用页面/JSON 媒体地址提取（供无专属解析细节的站点回退）。"""
    out = []
    h = html or ""
    ref = referer or base_url
    for obj in _json_ld_video_objects(h):
        for key in ("contentUrl", "videoUrl"):
            u = obj.get(key)
            if isinstance(u, str) and u:
                u_abs = _abs(base_url, _esc(u))
                if not _is_direct_media_candidate(u_abs, base_url, ref):
                    continue
                s = _mk_stream(u_abs, quality=quality or str(obj.get("name") or ""), ext=ext,
                               referer=ref, origin=origin, user_agent=ua)
                if s:
                    out.append(s)
    for pat in (
        r'<meta[^>]+(?:property|name)=["\'](?:og:video(?::url|:secure_url)?|twitter:player:stream)["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:video(?::url|:secure_url)?|twitter:player:stream)["\']',
        r'<video[^>]+src=["\']([^"\']+)["\']',
        r'<source[^>]+src=["\']([^"\']+)["\']',
    ):
        for m in re.finditer(pat, h, re.I):
            u = _abs(base_url, _esc(m.group(1)))
            if not _is_direct_media_candidate(u, base_url, ref):
                continue
            s = _mk_stream(u, quality=quality, ext=ext,
                           referer=ref, origin=origin, user_agent=ua)
            if s:
                out.append(s)
    for pat in (
        r'"(?:videoUrl|playUrl|play_url|mainUrl|url|src|file|contentUrl|hlsUrl|flvUrl|m3u8Url|m3u8_url|flv_url)"\s*:\s*"((?:https?:)?\\?/\\?/[^"]+?\.(?:mp4|m3u8|flv|webm|mp3|m4a)(?:\?[^"]*)?)"',
        r'"(?:hls|flv|h264|h265)"\s*:\s*"((?:https?:)?\\?/\\?/[^"]+?\.(?:m3u8|flv)(?:\?[^"]*)?)"',
    ):
        for m in re.finditer(pat, h, re.I):
            s = _mk_stream(_abs(base_url, _esc(m.group(1))), quality=quality, ext=ext,
                           referer=ref, origin=origin, user_agent=ua)
            if s:
                out.append(s)
    for m in re.finditer(r'https?:\\?/\\?/[^\s"\'<>\\]+?\.(?:mp4|m3u8|flv|webm)(?:\?[^\s"\'<>\\]*)?', h, re.I):
        s = _mk_stream(_esc(m.group(0)), quality=quality, ext=ext,
                       referer=ref, origin=origin, user_agent=ua)
        if s:
            out.append(s)
    return _sort_streams(out)[:limit]


def _pick_title_author(html, default_title=""):
    title = _meta_content(html, "og:title") or _meta_content(html, "twitter:title") or ""
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.I | re.S)
        if m:
            title = re.sub(r"\s+", " ", _html.unescape(m.group(1))).strip()
    return title or default_title


# ======================================================================
# 一、lux 剩余视频/音频/图集站点
# ======================================================================
def _ex_eporner(url, ctx):
    site = "eporner"
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=3_000_000)
    if st >= 400 or not html:
        return _fail(site, "EPorner 页面请求失败 HTTP %s" % st)
    title = _pick_title_author(html, "EPorner")
    streams = []
    for block in re.findall(r'<div[^>]+class=["\'][^"\']*dloaddivcol[^"\']*["\'][^>]*>(.*?)</div>', html, re.I | re.S):
        for m in re.finditer(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', block, re.I | re.S):
            href = _abs(url, m.group(1))
            label = re.sub(r"<[^>]+>", " ", _html.unescape(m.group(2)))
            q = label.split("(")[0].strip() if "(" in label else label.strip()
            size = 0
            sm = re.search(r"\(([^()]*)\)", label)
            if sm:
                for part in [x.strip() for x in sm.group(1).split(",") if x.strip()]:
                    um = re.fullmatch(r"([\d.]+)\s*(KB|MB|GB|TB)", part, re.I)
                    if um:
                        mul = {"KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3,
                               "TB": 1024 ** 4}[(um.group(2) or "MB").upper()]
                        size = int(float(um.group(1)) * mul)
                    elif not q:
                        q = part
            s = _mk_stream(href, quality=q or "默认画质", ext=".mp4", size=size,
                           referer=url, origin="https://www.eporner.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    if not streams:
        streams = _streams_from_html(html, url, referer=url, origin="https://www.eporner.com")
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "EPorner 页面未解析到视频下载地址")
    return _ok(site, title=title, streams=streams, extra={"engine": "eporner_lux"})


def _ex_xvideos(url, ctx):
    site = "xvideos"
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=3_000_000)
    if st >= 400 or not html:
        return _fail(site, "XVideos 页面请求失败 HTTP %s" % st)
    title = _pick_title_author(html, "XVideos")
    streams = []
    for flag, q in (("html5player.setVideoUrlLow('", "标清"), ("html5player.setVideoUrlHigh('", "高清")):
        i = html.find(flag)
        if i >= 0:
            j = html.find("')", i + len(flag))
            if j > i:
                u = _esc(html[i + len(flag):j])
                s = _mk_stream(u, quality=q, ext=".mp4", referer=url,
                               origin=_XV_ORIGIN, user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
    m = re.search(r"html5player\.setVideoHLS\(['\"]([^'\"]+)['\"]\)", html)
    if m:
        s = _mk_stream(_esc(m.group(1)), quality="HLS", ext=".m3u8", referer=url,
                       origin=_XV_ORIGIN, user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    if not streams:
        streams = _streams_from_html(html, url, referer=url, origin=_XV_ORIGIN)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "XVideos 页面未解析到播放地址")
    return _ok(site, title=title, streams=streams, extra={"engine": "xvideos_lux"})


def _js_concat_strings(expr):
    """解析 JS 字符串字面量拼接表达式（'a' + "b" + 'c'），返回拼接结果；失败返回空串。"""
    expr = str(expr or "").strip()
    if not expr:
        return ""
    literals = re.findall(r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`""", expr)
    if not literals:
        return ""
    out = []
    for lit in literals:
        body = lit[1:-1]
        try:
            body = body.encode("utf-8").decode("unicode_escape")
        except Exception:
            pass
        out.append(body)
    return "".join(out)


def _ex_streamtape(url, ctx):
    site = "streamtape"
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=3_000_000)
    if st >= 400 or not html:
        return _fail(site, "StreamTape 页面请求失败 HTTP %s" % st)
    title = _meta_content(html, "og:title") or _pick_title_author(html, "StreamTape Video")
    streams = []
    m = re.search(r"document\.getElementById\(['\"]norobotlink['\"]\)\.innerHTML\s*=\s*(.+?);", html, re.S)
    if m:
        expr = m.group(1).strip()
        val = _js_concat_strings(expr)
        if not val.startswith(("http://", "https://", "//")):
            mm = re.search(r"['\"]([^'\"]*?/get_video\?[^'\"]*)['\"]", expr)
            if mm:
                val = mm.group(1)
        val = _unescape(val)
        if val.startswith("//"):
            val = "https:" + val
        if val.startswith("/"):
            val = _abs(url, val)
        if val and "stream=" not in val:
            val += ("&" if "?" in val else "?") + "stream=1"
        if val:
            s = _mk_stream(val, quality="默认画质", ext=".mp4", referer=url,
                           origin="https://streamtape.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    if not streams:
        for m2 in re.finditer(r"(?:https?:)?//[^\"'<>\s]*?(?:streamtape|streamta)[^\"'<>\s]*?/get_video\?[^\"'<>\s]+", html):
            u = _unescape(m2.group(0))
            if u.startswith("//"):
                u = "https:" + u
            if "stream=" not in u:
                u += "&stream=1"
            s = _mk_stream(u, quality="默认画质", ext=".mp4", referer=url,
                           origin="https://streamtape.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    if not streams:
        streams = _streams_from_html(html, url, referer=url, origin="https://streamtape.com")
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "StreamTape 页面未解析到 /get_video 链接")
    return _ok(site, title=title, streams=streams, extra={"engine": "streamtape_lux"})


def _ex_ph_like(url, ctx):
    site = "pornhub"
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=3_500_000)
    if st >= 400 or not html:
        return _fail(site, "页面请求失败 HTTP %s" % st)
    title = _meta_content(html, "og:title") or _pick_title_author(html, "video")
    m = re.search(r'<span[^>]+class=["\'][^"\']*inlineFree[^"\']*["\'][^>]*>(.*?)</span>', html, re.S)
    if m:
        title = re.sub(r"<[^>]+>", " ", _html.unescape(m.group(1))).strip() or title
    media_defs = []
    for sm in re.finditer(r"<script\b[^>]*>(.*?)</script>", html, re.I | re.S):
        script = sm.group(1) or ""
        if "flashvars_" not in script:
            continue
        idx = script.find("mediaDefinitions")
        if idx < 0:
            continue
        arr_start = script.find("[", idx)
        arr_txt = _balanced_json(script, arr_start) if arr_start >= 0 else ""
        if arr_txt:
            try:
                arr = json.loads(arr_txt)
                if isinstance(arr, list):
                    media_defs.extend(arr)
            except Exception:
                for item in re.finditer(r'\{[^{}]*"format"\s*:\s*"([^"]+)"[^{}]*\}', arr_txt):
                    try:
                        media_defs.append(json.loads(item.group(0)))
                    except Exception:
                        pass
        break
    mp4_urls = []
    for d in media_defs:
        if isinstance(d, dict) and str(d.get("format") or "").lower() == "mp4" and d.get("videoUrl"):
            mp4_urls.append(_esc(d.get("videoUrl")))
    if not mp4_urls:
        for m2 in re.finditer(r'"format"\s*:\s*"mp4"[^{}]*?"videoUrl"\s*:\s*"([^"]+)"', html, re.S):
            mp4_urls.append(_esc(m2.group(1)))
        for m2 in re.finditer(r'"videoUrl"\s*:\s*"([^"]+)"[^{}]*?"format"\s*:\s*"mp4"', html, re.S):
            mp4_urls.append(_esc(m2.group(1)))
    streams = []
    default_quality = "默认画质"
    for u in mp4_urls[:4]:
        api_url = _abs(url, u)
        try:
            _st2, _f2, body = http.get_text(api_url, headers={"Referer": url,
                                                               "Accept": "application/json, text/plain, */*"},
                                             max_bytes=800_000)
            j = json.loads(body) if body else None
        except Exception:
            j = None
        if isinstance(j, list):
            for item in j:
                if not isinstance(item, dict) or not item.get("videoUrl"):
                    continue
                q = str(item.get("quality") or default_quality)
                ext = "." + str(item.get("format") or "mp4").lstrip(".")
                s = _mk_stream(_esc(item.get("videoUrl")), quality=q, ext=ext,
                               referer=url, origin=_PH_ORIGIN, user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
        if streams:
            break
    if not streams:
        for m3 in re.finditer(r'"videoUrl"\s*:\s*"(https?:[^"]+)"', html):
            s = _mk_stream(_esc(m3.group(1)), quality=default_quality, ext=".mp4",
                           referer=url, origin=_PH_ORIGIN, user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    if not streams:
        streams = _streams_from_html(html, url, referer=url, origin=_PH_ORIGIN)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "页面未解析到 mediaDefinitions 播放列表（可能页面改版）")
    return _ok(site, title=title, streams=streams, extra={"engine": "ph_lux"})


def _ex_udn(url, ctx):
    site = "udn"
    embed = url
    if "https://video.udn.com/embed/" not in embed:
        tail = [x for x in urllib.parse.urlsplit(embed).path.split("/") if x]
        if not tail:
            return _fail(site, "无法从链接识别 UDN 视频 ID")
        embed = "https://video.udn.com/embed/news/" + tail[-1]
    http = ctx.http(referer=embed, cookie=ctx.cookie)
    st, _f, html = http.get_text(embed, max_bytes=2_000_000)
    if st >= 400 or not html:
        return _fail(site, "UDN 页面请求失败 HTTP %s" % st)
    title = _pick_title_author(html, "udn")
    m = re.search(r"title:\s*'([^']+)',\s*link:", html)
    if m:
        title = m.group(1)
    m = re.search(r"mp4:\s*'//([^']+)'", html)
    streams = []
    if m:
        u = "http://" + m.group(1)
        s = _mk_stream(u, quality="normal", ext=".mp4", referer=embed,
                       origin="https://video.udn.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    if not streams:
        streams = _streams_from_html(html, embed, referer=embed, origin="https://video.udn.com")
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "UDN 页面未找到 mp4 地址")
    return _ok(site, title=title, streams=streams, extra={"engine": "udn_lux"})


def _zing_sign(slug, params):
    ordered = sorted((k, str(v)) for k, v in params.items())
    raw = "".join("%s=%s" % (k, v) for k, v in ordered)
    sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    msg = (slug + sha).encode("utf-8")
    return hmac.new(b"acOrvUS15XRW2o9JksiK1KgQ6Vbds8ZW", msg, hashlib.sha512).hexdigest()


def _zing_api(url_type, params):
    slugs = {
        "bai-hat": "/api/v2/page/get/song",
        "embed": "/api/v2/page/get/song",
        "video-clip": "/api/v2/page/get/video",
        "lyric": "/api/v2/lyric/get/lyric",
        "song-streaming": "/api/v2/song/get/streaming",
    }
    slug = slugs.get(url_type, "")
    p = {k: str(v) for k, v in params.items() if v is not None}
    p["ctime"] = "1"
    sig = _zing_sign(slug, p)
    q = dict(p)
    q["apiKey"] = "X5BM3w8N7MKozC0B85o4KMlzLZKhV00y"
    q["sig"] = sig
    return "https://zingmp3.vn" + slug + "?" + urllib.parse.urlencode(q)


def _ex_zingmp3(url, ctx):
    site = "zingmp3"
    m = re.search(r"https?://(?:mp3\.zing|zingmp3)\.vn/(bai-hat|video-clip|embed)/[^/?#]+/(\w+)(?:\.html|\?|$)", url)
    if not m:
        return _fail(site, "无法从链接识别 Zing MP3 类型与 ID")
    url_type, vid = m.group(1), m.group(2)
    http = ctx.http(referer="https://zingmp3.vn/", cookie=ctx.cookie)
    try:
        for _ in range(5):
            http.get_bytes(_zing_api("bai-hat", {"id": ""}))
            if http.cookie_string():
                break
    except Exception:
        pass
    st, j = _get_json(http, _zing_api(url_type, {"id": vid}), max_bytes=600_000)
    data = (j or {}).get("data") if isinstance(j, dict) else None
    if not isinstance(data, dict):
        return _fail(site, "Zing MP3 接口未返回数据")
    title = str(data.get("title") or "Zing MP3")
    author = ""
    artists = data.get("artists")
    if isinstance(artists, list):
        author = ", ".join(str(a.get("name") or "") for a in artists if isinstance(a, dict))[:80]
    streams = []
    if url_type == "video-clip":
        src = data.get("streaming") if isinstance(data.get("streaming"), dict) else {}
        mp4 = src.get("mp4") if isinstance(src.get("mp4"), dict) else src
        for k, v in (mp4 or {}).items():
            if isinstance(v, str) and v.startswith("http"):
                if k == "hls":
                    s = _mk_stream(v, quality="HLS", ext=".m3u8", referer="https://zingmp3.vn/")
                else:
                    s = _mk_stream(v, quality=("mp4-" + str(k)), ext=".mp4", referer="https://zingmp3.vn/")
                if s:
                    streams.append(s)
        # lux 会同时调用移动端 getvideoinfo 并合并 source.mp4 到 streaming.mp4
        try:
            api = 'http://api.mp3.zing.vn/api/mobile/video/getvideoinfo?requestdata={"id":"%s"}' % vid
            _st2, j2 = _get_json(http, api, max_bytes=400_000)
            src = (j2 or {}).get("source") if isinstance(j2, dict) else None
            if isinstance(src, dict):
                mp4_src = src.get("mp4") if isinstance(src.get("mp4"), dict) else src
                for k, v in mp4_src.items():
                    if isinstance(v, str) and v.startswith("http"):
                        s = _mk_stream(v, quality=("mp4-" + str(k)), ext=".mp4",
                                       referer="https://zingmp3.vn/")
                        if s and all(x["url"] != s["url"] for x in streams):
                            streams.append(s)
        except Exception:
            pass
    else:
        _st2, j2 = _get_json(http, _zing_api("song-streaming", {"id": vid}), max_bytes=400_000)
        src = (j2 or {}).get("data") if isinstance(j2, dict) else None
        if isinstance(src, dict):
            for k, v in src.items():
                if isinstance(v, str) and v.startswith("http") and v != "VIP":
                    s = _mk_stream(v, quality=str(k), ext=".mp3", referer="https://zingmp3.vn/")
                    if s:
                        streams.append(s)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "Zing MP3 未返回可播放流（可能是 VIP 内容）")
    return _ok(site, title=title, author=author, vid=vid, streams=streams,
               extra={"engine": "zingmp3_lux"})


def _ex_pixivision(url, ctx):
    site = "pixivision"
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=2_000_000)
    if st >= 400 or not html:
        return _fail(site, "pixivision 页面请求失败 HTTP %s" % st)
    title = _pick_title_author(html, "pixivision")
    urls = []
    for m in re.finditer(r'<img[^>]+class=["\'][^"\']*am__work__illust[^"\']*["\'][^>]+src=["\']([^"\']+)["\']', html):
        urls.append(_abs(url, m.group(1)))
    for m in re.finditer(r'<img[^>]+src=["\']([^"\']+)["\'][^>]+class=["\'][^"\']*am__work__illust', html):
        urls.append(_abs(url, m.group(1)))
    seen = []
    for u in urls:
        if u not in seen:
            seen.append(u)
    streams = []
    for i, u in enumerate(seen[:20]):
        ext = _ext_of(u)
        if ext == ".mp4":
            ext = ".jpg"
        s = _mk_stream(u, quality=("图片 %d" % (i + 1)), ext=ext, referer=url,
                       origin="https://www.pixivision.net", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    if not streams:
        return _fail(site, "pixivision 页面未解析到插画图片")
    return _ok(site, title=title, streams=streams[:1], entries=[
        {"title": title, "author": "", "id": str(i + 1), "duration": 0, "streams": [s]}
        for i, s in enumerate(streams)], extra={"engine": "pixivision_lux"})


def _ex_bcy(url, ctx):
    site = "bcy"
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=2_500_000)
    if st >= 400 or not html:
        return _fail(site, "半次元页面请求失败 HTTP %s" % st)
    title = re.sub(r" - 半次元.*$", "", _pick_title_author(html, "bcy"))
    m = re.search(r'JSON\.parse\("(.+?)"\);', html, re.S)
    data = None
    if m:
        raw = m.group(1)
        try:
            raw2 = raw.replace('\\"', '"').replace("\\\\", "\\")
            data = json.loads(raw2)
        except Exception:
            try:
                data = json.loads(json.loads('"' + raw + '"'))
            except Exception:
                data = None
    if not isinstance(data, dict):
        return _fail(site, "半次元页面未找到 JSON.parse 数据")
    multi = (((data.get("detail") or {}).get("post_data") or {}).get("multi") or [])
    streams = []
    for item in multi:
        u = item.get("original_path") if isinstance(item, dict) else ""
        if u:
            ext = _ext_of(u)
            if ext == ".mp4":
                ext = ".jpg"
            s = _mk_stream(_abs(url, u), quality="原图", ext=ext,
                           referer=url, origin="https://www.bcy.net", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    if not streams:
        return _fail(site, "半次元页面未解析到图片")
    return _ok(site, title=title, streams=streams[:1], entries=[
        {"title": title, "author": "", "id": str(i + 1), "duration": 0, "streams": [s]}
        for i, s in enumerate(streams)], extra={"engine": "bcy_lux"})


def _ex_geekbang(url, ctx):
    site = "geekbang"
    m = re.search(r"https?://time\.geekbang\.org/course/detail/(\d+)-(\d+)", url)
    if not m:
        return _fail(site, "无法从链接识别极客时间课程 ID")
    aid = m.group(2)
    http = ctx.http(referer=url, cookie=ctx.cookie)
    hdrs = {"Origin": "https://time.geekbang.org", "Referer": url,
            "Content-Type": "application/json"}
    _st, _f, _hd, raw = http.post("https://time.geekbang.org/serv/v1/article",
                                  json_body={"id": aid}, headers=hdrs, max_bytes=800_000)
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        data = None
    if not isinstance(data, dict):
        return _fail(site, "极客时间文章接口返回异常")
    if _to_int(data.get("code"), 0) < 0:
        return _fail(site, "极客时间接口错误：" + str(data.get("error") or data.get("code")))
    d = data.get("data") if isinstance(data.get("data"), dict) else {}
    video_id = str(d.get("video_id") or "")
    title = str(d.get("article_sharetitle") or "极客时间")
    if not video_id and not d.get("column_had_sub"):
        return _fail(site, "请先购买课程，或在浏览器登录极客时间后重试")
    if not video_id:
        return _fail(site, "该文章没有视频")
    _st, _f, _hd, raw2 = http.post(
        "https://time.geekbang.org/serv/v3/source_auth/video_play_auth",
        json_body={"source_type": 1, "aid": int(aid), "video_id": video_id}, headers=hdrs, max_bytes=500_000)
    try:
        auth = json.loads(raw2.decode("utf-8", "replace"))
    except Exception:
        auth = None
    if not isinstance(auth, dict) or _to_int(auth.get("code"), 0) < 0:
        return _fail(site, "极客时间播放鉴权失败（可能需要登录 Cookie）")
    play_auth = str((auth.get("data") or {}).get("play_auth") or "")
    if not play_auth:
        return _fail(site, "极客时间未返回 play_auth")
    _st, j = _get_json(http, "http://ali.mantv.top/play/info?playAuth=" + urllib.parse.quote(play_auth, safe=""),
                       headers={"Accept-Encoding": ""}, max_bytes=800_000)
    if not isinstance(j, dict):
        return _fail(site, "极客时间播放信息接口异常")
    streams = []
    infos = (((j.get("PlayInfoList") or {}).get("PlayInfo")) or [])
    for media in infos:
        if not isinstance(media, dict):
            continue
        u = str(media.get("PlayURL") or "")
        if not u:
            continue
        s = _mk_stream(u, quality=str(media.get("Definition") or "default"), ext=".m3u8",
                       size=_to_int(media.get("Size")), referer=url, origin="https://time.geekbang.org")
        if s:
            streams.append(s)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "极客时间未解析到视频流")
    return _ok(site, title=title, vid=video_id, streams=streams, extra={"engine": "geekbang_lux"})


def _ex_hupu(url, ctx):
    site = "hupu"
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=2_000_000)
    if st >= 400 or not html:
        return _fail(site, "虎扑页面请求失败 HTTP %s" % st)
    title = _pick_title_author(html, "hupu video")
    m = re.search(r'<span class="post-user-comp-info-bottom-title">(.+?)</span>', html)
    if m:
        title = m.group(1).strip()
    m = re.search(r'<video[^>]+src="([^"]+)"', html)
    if not m:
        streams = _streams_from_html(html, url, referer=url, origin="https://bbs.hupu.com")
    else:
        s = _mk_stream(_abs(url, m.group(1)), quality="normal", ext=".mp4",
                       referer=url, origin="https://bbs.hupu.com", user_agent=_DESKTOP_UA)
        streams = [s] if s else []
    if not streams:
        return _fail(site, "虎扑页面未找到视频地址")
    return _ok(site, title=title, streams=streams, extra={"engine": "hupu_lux"})


def _ex_huya_video(url, ctx):
    site = "huya"
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=2_500_000)
    if st >= 400 or not html:
        return _fail(site, "虎牙视频页面请求失败 HTTP %s" % st)
    title = _title_from(html, "huya video")
    m = re.search(r"<h1>(.+?)</h1>", html, re.S)
    if m:
        title = re.sub(r"<[^>]+>", " ", _html.unescape(m.group(1))).strip()
    m = re.search(r'//videotx-platform\.cdn\.huya\.com/([^"\']+)"\s+poster=', html)
    streams = []
    if m:
        u = "https://videotx-platform.cdn.huya.com/" + m.group(1)
        s = _mk_stream(u, quality="normal", ext=".mp4", referer=url,
                       origin="https://www.huya.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    if not streams:
        streams = _streams_from_html(html, url, referer=url, origin="https://www.huya.com")
    if not streams:
        return _fail(site, "虎牙视频页面未找到视频地址")
    return _ok(site, title=title, streams=streams, extra={"engine": "huya_video_lux"})


def _ex_netease_music(url, ctx):
    site = "netease"
    url2 = url.replace("/#/", "/")
    is_music_mv = bool(re.search(r"/(?:mv|video)\?id=\w+", url2))
    if not is_music_mv:
        # v.163.com 视频页 / cc.163.com 回放页：页面 og:video 与 video 标签兜底
        http = ctx.http(referer=url, cookie=ctx.cookie)
        try:
            st, _f, html = http.get_text(url, max_bytes=2_500_000)
        except Exception:
            st, html = 0, ""
        if st >= 400 or not html:
            return _fail(site, "网易视频页面请求失败 HTTP %s" % st)
        title = _meta_content(html, "og:title") or _pick_title_author(html, "网易视频")
        u = _meta_content(html, "og:video")
        streams = []
        if u:
            s = _mk_stream(urllib.parse.unquote(_html.unescape(u)), quality="default", ext=".mp4",
                           referer=url, origin="https://v.163.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
        if not streams:
            streams = _streams_from_html(html, url, referer=url, origin="https://v.163.com")
        if not streams:
            return _fail(site, "网易视频页面未找到可播放视频地址")
        return _ok(site, title=title, streams=streams, extra={"engine": "netease_lux"})
    http = ctx.http(referer=url2, cookie=ctx.cookie)
    st, _f, html = http.get_text(url2, max_bytes=2_000_000)
    if st >= 400 or "u-errlg-404" in (html or ""):
        return _fail(site, "网易云音乐页面不存在")
    title = _meta_content(html, "og:title") or _pick_title_author(html, "网易云音乐")
    u = _meta_content(html, "og:video")
    streams = []
    if u:
        s = _mk_stream(urllib.parse.unquote(_html.unescape(u)), quality="default", ext=".mp4",
                       referer=url2, origin="https://music.163.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    if not streams:
        streams = _streams_from_html(html, url2, referer=url2, origin="https://music.163.com")
    if not streams:
        return _fail(site, "网易云音乐页面未找到 og:video 地址")
    return _ok(site, title=title, streams=streams, extra={"engine": "netease_lux"})


def _ex_tangdou(url, ctx):
    site = "tangdou"
    http = ctx.http(referer=url, cookie=ctx.cookie,
                    ua="Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:98.0) Gecko/20100101 Firefox/98.0")
    st, _f, html = http.get_text(url, max_bytes=2_500_000)
    if st >= 400 or not html:
        return _fail(site, "糖豆页面请求失败 HTTP %s" % st)
    title = ""
    for pat in (r'<div class="title">(.+?)</div>', r'<meta name="description" content="(.+?)"', r"<title>(.+?)</title>"):
        m = re.search(pat, html, re.S)
        if m:
            title = _html.unescape(re.sub(r"<[^>]+>", " ", m.group(1))).strip()
            break
    title = title or "糖豆广场舞"
    streams = []
    for pat in (r"video:'(.+?)'", r'video:"(.+?)"', r'<video[^>]*src="(.+?)"', r'play_url:\s*"(.+?)",'):
        m = re.search(pat, html, re.S)
        if m:
            u = _esc(m.group(1))
            s = _mk_stream(_abs(url, u), quality="default", ext=".mp4", referer=url,
                           origin="https://www.tangdou.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
                break
    if not streams:
        streams = _streams_from_html(html, url, referer=url, origin="https://www.tangdou.com")
    if not streams:
        return _fail(site, "糖豆页面未解析到视频地址")
    return _ok(site, title=title, streams=streams, extra={"engine": "tangdou_lux"})


def _ex_ximalaya(url, ctx):
    site = "ximalaya"
    m = re.search(r"/sound/(\d+)", url)
    if not m:
        return _fail(site, "无法从链接识别喜马拉雅音频 ID")
    audio_id = m.group(1)
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=1_500_000)
    title = _pick_title_author(html, "喜马拉雅")
    st2, j = _get_json(http, "https://www.ximalaya.com/revision/play/v1/audio?id=%s&ptype=1" % audio_id,
                       headers={"Referer": url}, max_bytes=300_000)
    data = (j or {}).get("data") if isinstance(j, dict) else None
    src = str((data or {}).get("src") or "") if isinstance(data, dict) else ""
    streams = []
    if src:
        ext = _ext_of(src)
        if ext == ".mp4":
            ext = ".m4a"
        s = _mk_stream(src, quality="default", ext=ext, referer=url,
                       origin="https://www.ximalaya.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    if not streams:
        return _fail(site, "喜马拉雅接口未返回音频地址")
    return _ok(site, title=title, streams=streams, extra={"engine": "ximalaya_lux"})


def _ex_yinyuetai(url, ctx):
    site = "yinyuetai"
    m = (re.search(r"v\.yinyuetai\.com/video/(\d+)", url)
         or re.search(r"v\.yinyuetai\.com/video/h5/(\d+)", url)
         or re.search(r"m2\.yinyuetai\.com/video\.html\?id=(\d+)", url))
    if not m:
        return _fail(site, "无法从链接识别音悦台视频 ID")
    vid = m.group(1)
    http = ctx.http(referer=url, cookie=ctx.cookie)
    api = "https://ext.yinyuetai.com/main/get-h-mv-info?json=true&videoId=%s" % vid
    st, j = _get_json(http, api, max_bytes=600_000)
    if not isinstance(j, dict) or j.get("error"):
        return _fail(site, "音悦台接口返回错误：" + str((j or {}).get("message") or st))
    core = (((j.get("videoInfo") or {}).get("coreVideoInfo")) or {})
    if core.get("error"):
        return _fail(site, "音悦台接口错误：" + str(core.get("errorMsg") or ""))
    title = str(core.get("videoName") or "音悦台")
    streams = []
    for model in core.get("videoURLModels") or []:
        if not isinstance(model, dict) or not model.get("videoURL"):
            continue
        q = str(model.get("qualityLevelName") or model.get("qualityLevel") or "default")
        s = _mk_stream(model.get("videoURL"), quality=q, ext=".mp4",
                       size=_to_int(model.get("fileSize")), referer=url,
                       origin="https://v.yinyuetai.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "音悦台接口未返回视频流")
    return _ok(site, title=title, vid=vid, streams=streams, extra={"engine": "yinyuetai_lux"})


def _ex_zhihu(url, ctx):
    site = "zhihu"
    if not re.search(r"zhihu\.com/(?:zvideo|video)/", url):
        return _fail(site, "不是知乎视频页")
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=2_500_000)
    if st >= 400 or not html:
        return _fail(site, "知乎页面请求失败 HTTP %s" % st)
    title = _pick_title_author(html, "知乎")
    m = (re.search(r'"videoId"\s*:\s*"(\d+)"', html)
         or re.search(r"/(?:zvideo|video)/(\d+)", url))
    vid = m.group(1) if m else ""
    streams = []
    if vid:
        st2, j = _get_json(http, "https://lens.zhihu.com/api/v4/videos/" + vid,
                           headers={"Referer": url}, max_bytes=600_000)
        pl = (j or {}).get("playlist") if isinstance(j, dict) else None
        if isinstance(pl, dict):
            for key in ("FHD", "HD", "SD"):
                item = pl.get(key)
                if not isinstance(item, dict) or not item.get("play_url"):
                    continue
                s = _mk_stream(item.get("play_url"), quality=key, ext=str(item.get("format") or ".mp4"),
                               size=_to_int(item.get("size")), referer=url,
                               origin="https://www.zhihu.com", user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
    if not streams:
        streams = _streams_from_html(html, url, referer=url, origin="https://www.zhihu.com")
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "知乎页面未解析到视频流")
    return _ok(site, title=title, vid=vid, streams=streams, extra={"engine": "zhihu_lux"})


def _ex_douyu_video(url, ctx):
    site = "douyu"
    if "v.douyu.com/show/" not in url:
        return _fail(site, "不是斗鱼视频点播页")
    m = re.search(r"v\.douyu\.com/show/([A-Za-z0-9]+)", url)
    if not m:
        return _fail(site, "无法从链接识别斗鱼视频 ID")
    vid = m.group(1)
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=2_000_000)
    if st >= 400 or not html:
        return _fail(site, "斗鱼视频页面请求失败 HTTP %s" % st)
    title = _pick_title_author(html, "斗鱼视频")
    st2, j = _get_json(http, "http://vmobile.douyu.com/video/getInfo?vid=" + vid, max_bytes=300_000)
    # 斗鱼接口出错时 data 可能是字符串（如「视频已删除」），不能直接 .get 否则原生兜底会抛异常
    # 把真正的失败原因吞掉并变成「原生兜底异常：'str' object has no attribute 'get'」。
    _dj_data = j.get("data") if isinstance(j, dict) else None
    video_url = str(_dj_data.get("video_url") or "") if isinstance(_dj_data, dict) else ""
    if not video_url and isinstance(j, dict) and j.get("error"):
        _emsg = str(j.get("data") or j.get("msg") or ("错误码 %s" % j.get("error")))[:80]
        streams = _streams_from_html(html, url, referer=url, origin="https://v.douyu.com")
        if not streams:
            return _fail(site, "斗鱼视频接口未返回播放地址（%s）" % _emsg)
    streams = []
    if video_url:
        s = _mk_stream(video_url, quality="default", ext=".m3u8", referer=url,
                       origin="https://v.douyu.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    if not streams:
        streams = _streams_from_html(html, url, referer=url, origin="https://v.douyu.com")
    if not streams:
        return _fail(site, "斗鱼视频接口未返回播放地址")
    return _ok(site, title=title, vid=vid, streams=streams, extra={"engine": "douyu_video_lux"})


def _ex_sina(url, ctx):
    """新浪视频原生适配：页面内嵌 $SCOPE['video'].video_id → api.ivideo.sina.com.cn 播放接口。

    2026 年新浪新闻/视频页改为 JS 渲染，yt-dlp 上游 Sina 提取器无法识别 video_id；
    页面 HTML 仍保留 `$SCOPE['video'] = {..., video_id: 数字, ...}`，播放器前端也是调用
    公开接口 `/public/video/play` 取各清晰度 mp4，这里按同样链路解析，不依赖登录。
    """
    site = "sina"
    if "sina.com.cn" not in url and "sina.cn" not in url:
        return _fail(site, "不是新浪视频链接")
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=2_500_000)
    if st >= 400 or not html:
        return _fail(site, "新浪视频页面请求失败 HTTP %s" % st)
    title = _pick_title_author(html, "新浪视频")
    m = re.search(r"\bvideo_id\s*[:=]\s*['\"]?(\d{5,})", html or "")
    if not m:
        # 分享页/播放器页可能直接带 ?video_id= 参数
        try:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            cand = str((qs.get("video_id") or qs.get("vid") or [""])[0])
            m = re.match(r"^(\d{5,})$", cand)
        except Exception:
            m = None
    if not m:
        return _fail(site, "新浪视频页面未找到 video_id")
    vid = m.group(1)
    api = ("https://api.ivideo.sina.com.cn/public/video/play?"
           "appver=1.1&appname=h5VideoLog&applt=mobile&tags=video&player=all&video_id=%s&pageUrl=%s"
           % (vid, urllib.parse.quote(url, safe="")))
    st2, j = _get_json(http, api, max_bytes=600_000)
    if st2 >= 400 or not isinstance(j, dict):
        return _fail(site, "新浪视频播放接口请求失败 HTTP %s" % st2)
    data = j.get("data") if isinstance(j.get("data"), dict) else {}
    if str(j.get("code")) != "1" and not data:
        return _fail(site, "新浪视频播放接口未返回数据")
    title = str(data.get("title") or title or "新浪视频")
    q_map = {"fhd": "1080p", "hd": "720p", "sd": "480p", "mp4_720p": "720p", "mp4_480p": "480p"}
    streams = []
    for v in data.get("videos") or []:
        if not isinstance(v, dict):
            continue
        disp = v.get("dispatch_result") if isinstance(v.get("dispatch_result"), dict) else {}
        media_url = str(disp.get("url") or v.get("url") or v.get("file") or "").strip()
        if not media_url or not media_url.startswith(("http://", "https://")):
            continue
        definition = str(v.get("definition") or "default")
        quality = q_map.get(definition, definition)
        size = _to_int(v.get("size"))
        height = _to_int(v.get("height"))
        s = _mk_stream(media_url, quality=quality, size=size or None,
                       height=height or None, ext=".mp4", referer=url,
                       origin="https://video.sina.com.cn", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    if not streams:
        streams = _streams_from_html(html, url, referer=url, origin="https://video.sina.com.cn")
    if not streams:
        return _fail(site, "新浪视频接口未返回可播放地址")
    streams = _sort_streams(streams)
    return _ok(site, title=title, vid=vid, streams=streams, extra={"engine": "sina_ivideo"})


def _ex_ixigua(url, ctx):
    site = "xigua"
    http = ctx.http(referer="https://www.ixigua.com/", cookie=ctx.cookie)
    final = url
    if url.startswith(("https://v.ixigua.com/", "https://m.toutiao.com/", "https://www.toutiao.com/")):
        try:
            st, final, html0 = http.get_text(url, max_bytes=1_000_000)
        except Exception:
            final = url
    final = final.replace("https://www.toutiao.com/video/", "https://www.ixigua.com/")
    m = re.search(r"ixigua\.com/(\w+)", final)
    if not m:
        return _fail(site, "无法从链接识别西瓜视频 ID")
    vid = m.group(1)
    page = "https://www.ixigua.com/%s" % vid
    st, _f, html = http.get_text(page, max_bytes=3_500_000)
    if st >= 400 or not html:
        return _fail(site, "西瓜视频页面请求失败 HTTP %s" % st)
    title = _pick_title_author(html, "西瓜视频")
    streams = []
    m = re.search(r"window\._SSR_HYDRATED_DATA=(\{.*?\})\\?</script>", html, re.S)
    if m:
        raw = m.group(1).replace(":undefined", ':"undefined"')
        try:
            data = json.loads(raw)
        except Exception:
            data = None
        if isinstance(data, dict):
            holder = None
            for path, val in _walk(data):
                if isinstance(val, list) and val and isinstance(val[0], dict) and "main_url" in val[0]:
                    holder = val
                    break
            if holder:
                for v in holder:
                    if not isinstance(v, dict):
                        continue
                    mu = str(v.get("main_url") or "")
                    if not mu:
                        continue
                    try:
                        u = base64.b64decode(mu).decode("utf-8", "replace")
                    except Exception:
                        u = mu
                    s = _mk_stream(u, quality=str(v.get("definition") or "default"),
                                   ext=str(v.get("vtype") or ".mp4"),
                                   size=_to_int(v.get("size")), referer=url,
                                   origin="https://www.ixigua.com", user_agent=_DESKTOP_UA)
                    if s:
                        streams.append(s)
            if isinstance(data.get("anyVideo"), dict):
                try:
                    title2 = (data["anyVideo"]["gidInformation"]["packerData"]["video"]["title"])
                    if title2:
                        title = str(title2)
                except Exception:
                    pass
    if not streams:
        streams = _streams_from_html(html, page, referer=page, origin="https://www.ixigua.com")
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "西瓜视频页面未解析到视频流")
    return _ok(site, title=title, vid=vid, streams=streams, extra={"engine": "ixigua_lux"})


def _ex_miaopai(url, ctx):
    site = "miaopai"
    m = re.search(r"/media/([^./]+)", url) or re.search(r"/show(?:/channel)?/([^./]+)", url)
    if not m:
        return _fail(site, "无法从链接识别秒拍视频 ID")
    vid = m.group(1)
    http = ctx.http(referer=url, cookie=ctx.cookie)
    rs = "".join(random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(10))
    api = "https://n.miaopai.com/api/aj_media/info.json?smid=%s&appid=530&_cb=_jsonp%s" % (vid, rs)
    st, _f, txt = http.get_text(api, headers={"Referer": url}, max_bytes=500_000)
    m2 = re.search(re.escape(rs) + r"\((.*)\);", txt or "", re.S)
    if not m2:
        return _fail(site, "秒拍接口返回异常")
    try:
        j = json.loads(m2.group(1))
    except Exception:
        return _fail(site, "秒拍接口 JSON 解析失败")
    data = (j or {}).get("data") if isinstance(j, dict) else None
    if not isinstance(data, dict):
        return _fail(site, "秒拍接口未返回数据")
    title = str(data.get("description") or "秒拍视频")
    streams = []
    meta = data.get("meta_data") or []
    if meta and isinstance(meta[0], dict):
        u = ((meta[0].get("play_urls") or {}).get("m") or "")
        if u:
            s = _mk_stream(u, quality="default", ext=".mp4", referer=url,
                           origin="https://www.miaopai.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    if not streams:
        return _fail(site, "秒拍接口未返回视频地址")
    return _ok(site, title=title, vid=vid, streams=streams, extra={"engine": "miaopai_lux"})


def _ex_xinpianchang(url, ctx):
    site = "xinpianchang"
    http = ctx.http(referer=url, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=2_500_000)
    if st >= 400 or not html:
        return _fail(site, "新片场页面请求失败 HTTP %s" % st)
    vid = re.search(r'vid\s*=\s*"([^"]+)"', html)
    appkey = re.search(r'modeServerAppKey\s*=\s*"([^"]+)"', html)
    if not vid or not appkey:
        streams = _streams_from_html(html, url, referer=url, origin="https://www.xinpianchang.com")
        if streams:
            return _ok(site, title=_pick_title_author(html, "新片场"), streams=streams,
                       extra={"engine": "xinpianchang_lux"})
        return _fail(site, "新片场页面未找到 vid/appKey")
    api = "https://mod-api.xinpianchang.com/mod/api/v2/media/%s?appKey=%s" % (vid.group(1), appkey.group(1))
    st2, j = _get_json(http, api, max_bytes=600_000)
    data = (j or {}).get("data") if isinstance(j, dict) else None
    if not isinstance(data, dict):
        return _fail(site, "新片场接口未返回数据")
    title = str(data.get("title") or _pick_title_author(html, "新片场"))
    streams = []
    prog = ((data.get("resource") or {}).get("progressive")) or []
    for item in prog:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        mime = str(item.get("mime") or "video/mp4")
        ext = "." + mime.split("/")[-1] if "/" in mime else ".mp4"
        s = _mk_stream(item.get("url"), quality=str(item.get("quality") or "default"), ext=ext,
                       size=_to_int(item.get("filesize")), referer=url,
                       origin="https://www.xinpianchang.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "新片场接口未返回渐进流")
    return _ok(site, title=title, vid=vid.group(1), streams=streams, extra={"engine": "xinpianchang_lux"})


def _ex_mgtv(url, ctx):
    site = "mgtv"
    http = ctx.http(referer=url, cookie=ctx.cookie or "PM_CHKID=1")
    st, _f, html = http.get_text(url, max_bytes=2_500_000)
    if st >= 400 or not html:
        return _fail(site, "芒果TV页面请求失败 HTTP %s" % st)
    m = (re.search(r"https?://www\.mgtv\.com/(?:b|l)/\d+/(\d+)\.html", url)
         or re.search(r"https?://www\.mgtv\.com/hz/bdpz/\d+/(\d+)\.html", url)
         or re.search(r"vid:\s*(\d+),", html or ""))
    if not m:
        return _fail(site, "无法从链接识别芒果TV视频 ID")
    vid = m.group(1)

    def encode_tk2(s):
        b = base64.b64encode(s.encode("utf-8")).decode("ascii")
        b = b.replace("+", "_").replace("/", "~").replace("=", "-")
        return b[::-1]

    clit = "clit=%d" % (int(time.time()) // 1000)
    tk2 = encode_tk2("did=f11dee65-4e0d-4d25-bfce-719ad9dc991d|pno=1030|ver=5.5.1|" + clit)
    st1, j1 = _get_json(http, "https://pcweb.api.mgtv.com/player/video?video_id=%s&tk2=%s" % (vid, tk2),
                        headers={"Cookie": "PM_CHKID=1", "Referer": url}, max_bytes=600_000)
    if not isinstance(j1, dict):
        return _fail(site, "芒果TV播放信息接口异常")
    d1 = j1.get("data") if isinstance(j1.get("data"), dict) else {}
    pm2 = ((d1.get("atc") or {}).get("pm2")) or ""
    info = d1.get("info") if isinstance(d1.get("info"), dict) else {}
    title = ("%s %s" % (info.get("title") or "", info.get("desc") or "")).strip() or _pick_title_author(html, "芒果TV")
    st2, j2 = _get_json(http, "https://pcweb.api.mgtv.com/player/getSource?video_id=%s&tk2=%s&pm2=%s"
                        % (vid, encode_tk2(clit), urllib.parse.quote(pm2, safe="")),
                        headers={"Cookie": "PM_CHKID=1", "Referer": url}, max_bytes=600_000)
    d2 = (j2 or {}).get("data") if isinstance(j2, dict) else None
    streams = []
    if isinstance(d2, dict):
        domains = d2.get("stream_domain") or []
        base_dom = domains[0] if domains else ""
        for stream in d2.get("stream") or []:
            if not isinstance(stream, dict) or not stream.get("url"):
                continue
            real = ""
            if base_dom:
                try:
                    _st3, j3 = _get_json(http, _abs(base_dom, stream.get("url")), headers={"Referer": url}, max_bytes=300_000)
                    if isinstance(j3, dict):
                        real = str(j3.get("info") or "")
                except Exception:
                    real = ""
            q = str(stream.get("name") or stream.get("def") or "default")
            if real:
                s = _mk_stream(real, quality=q, ext=".m3u8", referer=url,
                               origin="https://www.mgtv.com", user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
            else:
                for m4 in re.finditer(r"https?://[^\s\"']+?\.(?:m3u8|mp4)[^\s\"']*", str(stream.get("url") or "")):
                    s = _mk_stream(m4.group(0), quality=q, ext=".m3u8", referer=url,
                                   origin="https://www.mgtv.com")
                    if s:
                        streams.append(s)
    if not streams:
        streams = _streams_from_html(html, url, referer=url, origin="https://www.mgtv.com")
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "芒果TV接口未解析到 m3u8 地址")
    return _ok(site, title=title, vid=vid, streams=streams, extra={"engine": "mgtv_lux"})


def _qq_vinfo(http, vid, defn, refer):
    api = ("http://vv.video.qq.com/getinfo?otype=json&platform=11&defnpayver=1&appver=3.2.19.333"
           "&defn=%s&vid=%s" % (urllib.parse.quote(defn), vid))
    st, _f, txt = http.get_text(api, headers={"Referer": refer}, max_bytes=800_000)
    m = re.search(r"QZOutputJson=(.+);\s*$", txt or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def _ex_qq(url, ctx):
    site = "tencent"
    http = ctx.http(referer=url, cookie=ctx.cookie)
    m = re.search(r"vid=(\w+)", url) or re.search(r"/(\w+)\.html", url)
    vid = m.group(1) if m else ""
    if len(vid) != 11:
        try:
            _st, _f, html = http.get_text(url, max_bytes=2_000_000)
            m2 = (re.search(r"vid=(\w+)", html or "") or re.search(r'vid:\s*["\'](\w+)', html or "")
                  or re.search(r'vid\s*=\s*["\']?\s*(\w+)', html or ""))
            vid = m2.group(1) if m2 else vid
        except Exception:
            pass
    if len(vid) != 11:
        return _fail(site, "无法从链接识别腾讯视频 vid")
    data = _qq_vinfo(http, vid, "shd", url)
    if not isinstance(data, dict) or data.get("msg"):
        return _fail(site, "腾讯视频 getinfo 失败：" + str((data or {}).get("msg") or "无数据"))
    vl = data.get("vl") if isinstance(data.get("vl"), dict) else {}
    vi_list = vl.get("vi") or []
    if not vi_list:
        return _fail(site, "腾讯视频 getinfo 未返回视频信息")
    vi0 = vi_list[0]
    cdn = (((vi0.get("ul") or {}).get("ui")) or [{}])[0].get("url") or ""
    title = str(vi0.get("ti") or "腾讯视频")
    fl = (data.get("fl") or {}).get("fi") or []
    streams = []
    for fi in fl:
        if not isinstance(fi, dict):
            continue
        name = str(fi.get("name") or "")
        fmt_id = _to_int(fi.get("id"))
        fns = str(vi0.get("fn") or "").split(".")
        if name in ("shd", "fhd"):
            if len(fns) >= 2:
                fns = [fns[0], "p%d" % (fmt_id % 10000), "mp4"]
            clips = _to_int((vi0.get("cl") or {}).get("fc"), 0) or 1
            pref_p = True
        else:
            d2 = _qq_vinfo(http, vid, name, url)
            if not isinstance(d2, dict) or not d2.get("vl"):
                continue
            vi2 = (d2["vl"].get("vi") or [{}])[0]
            fns = str(vi2.get("fn") or "").split(".")
            clips = _to_int((vi2.get("cl") or {}).get("fc"), 0) or 1
            pref_p = len(fns) >= 3 and bool(re.match(r"^p\d{3}$", fns[1]))
        if len(fns) < 2:
            continue
        fvkey = str(vi0.get("fvkey") or "")
        for part in range(1, clips + 1):
            cur = list(fns)
            if pref_p:
                if len(cur) < 4:
                    cur = [cur[0], cur[1], str(part)] + cur[2:]
                else:
                    cur[2] = str(part)
            filename = ".".join(cur)
            key_api = ("http://vv.video.qq.com/getkey?otype=json&platform=11&appver=3.2.19.333"
                       "&filename=%s&format=%d&vid=%s" % (urllib.parse.quote(filename), fmt_id, vid))
            _st, _f, ktxt = http.get_text(key_api, headers={"Referer": url}, max_bytes=300_000)
            km = re.search(r"QZOutputJson=(.+);\s*$", ktxt or "", re.S)
            vkey = fvkey
            if km:
                try:
                    kd = json.loads(km.group(1))
                    if kd.get("key"):
                        vkey = str(kd.get("key"))
                except Exception:
                    pass
            real = "%s%s?vkey=%s" % (cdn, filename, vkey)
            s = _mk_stream(real, quality=str(fi.get("cname") or name), ext=".mp4",
                           referer=url, origin="https://v.qq.com", user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "腾讯视频 getinfo 未生成可用流")
    return _ok(site, title=title, vid=vid, streams=streams, extra={"engine": "qq_lux"})


def _iqiyi_vf(params):
    suffix = ""
    for j in range(8):
        for k in range(4):
            v4 = 13 * (66 * k + 27 * j) % 35
            v8 = v4 + 88 if v4 >= 10 else v4 + 49
            suffix += chr(v8)
    return hashlib.md5((params + suffix).encode("utf-8")).hexdigest()


def _ex_iqiyi(url, ctx):
    site = "iqiyi"
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except Exception:
        host = ""
    refer = "https://www.iq.com" if host.endswith("iq.com") else "https://www.iqiyi.com"
    http = ctx.http(referer=refer, cookie=ctx.cookie)
    st, _f, html = http.get_text(url, max_bytes=2_500_000)
    if st >= 400 or not html:
        return _fail(site, "爱奇艺页面请求失败 HTTP %s" % st)
    tvid = (re.search(r"#curid=(.+)_", url) or re.search(r"tvid=([^&]+)", url))
    if not tvid:
        tvid = (re.search(r'data-player-tvid="([^"]+)"', html)
                or re.search(r"param\['tvid'\]\s*=\s*\"(.+?)\"", html)
                or re.search(r'"tvid"\s*:\s*"(\d+)"', html)
                or re.search(r'"tvId"\s*:\s*(\d+)', html))
    vid = (re.search(r"#curid=.+_(.*)$", url) or re.search(r"vid=([^&]+)", url))
    if not vid:
        vid = (re.search(r'data-player-videoid="([^"]+)"', html)
               or re.search(r"param\['vid'\]\s*=\s*\"(.+?)\"", html)
               or re.search(r'"vid"\s*:\s*"(\w+)"', html))
    if not tvid or not vid:
        return _fail(site, "无法从爱奇艺页面识别 tvid/vid")
    title = _pick_title_author(html, "爱奇艺")
    m = re.search(r'<h1[^>]*>\s*<a[^>]*>(.*?)</a>', html, re.S)
    if m:
        title = re.sub(r"<[^>]+>", " ", _html.unescape(m.group(1))).strip() or title
    chars = "abcdefghijklmnopqrstuvwxyz0123456789"
    mac = "".join(random.choice(chars) for _ in range(32))
    tms = int(time.time() * 1000)
    params = ("/vps?tvid=%s&vid=%s&v=0&qypid=%s_12&src=01012001010000000000&t=%d&k_tag=1&k_uid=%s&rs=1"
              % (tvid.group(1), vid.group(1), tvid.group(1), tms, mac))
    api = "http://cache.video.qiyi.com" + params + "&vf=" + _iqiyi_vf(params)
    st2, j = _get_json(http, api, headers={"Referer": refer}, max_bytes=800_000)
    if not isinstance(j, dict) or str(j.get("code")) != "A00000":
        return _fail(site, "爱奇艺 VPS 接口失败：" + str((j or {}).get("msg") or st2))
    vp = ((j.get("data") or {}).get("vp")) or {}
    du = str(vp.get("du") or "")
    tkl = vp.get("tkl") or []
    streams = []
    if tkl and isinstance(tkl[0], dict):
        for video in tkl[0].get("vs") or []:
            if not isinstance(video, dict):
                continue
            q = str(video.get("scrsz") or video.get("bid") or "default")
            parts = []
            for fs in video.get("fs") or []:
                if not isinstance(fs, dict) or not fs.get("l"):
                    continue
                rel = str(fs.get("l") or "")
                real = ""
                if du:
                    try:
                        _st3, j3 = _get_json(http, du + rel, headers={"Referer": refer}, max_bytes=200_000)
                        if isinstance(j3, dict):
                            real = str(j3.get("l") or "")
                    except Exception:
                        real = ""
                if not real:
                    real = rel if rel.startswith("http") else ""
                if real:
                    parts.append(real)
            for idx, u in enumerate(parts):
                s = _mk_stream(u, quality=q if len(parts) == 1 else ("%s part%d" % (q, idx + 1)),
                               ext=_ext_of(u), size=_to_int(video.get("vsize")) if len(parts) == 1 else 0,
                               referer=refer, origin=refer, user_agent=_DESKTOP_UA)
                if s:
                    streams.append(s)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "爱奇艺 VPS 接口未返回播放流")
    return _ok(site, title=title, vid=str(vid.group(1)), streams=streams, extra={"engine": "iqiyi_lux"})


def _youku_generate_utdid():
    import struct
    ts = int(time.time())
    imei = str(random.randint(1, 2147483646))
    hc = 0
    for ch in imei:
        hc = ((hc * 0x1f) + ord(ch)) & 0xFFFFFFFF
        if hc >= 0x80000000:
            hc -= 0x100000000
    buf = struct.pack(">ii", ts - 8 * 3600, random.randint(1, 0x7FFFFFFF)) + bytes([3, 0])
    buf += struct.pack(">I", hc & 0xFFFFFFFF)
    sig = hmac.new(b"d6fc3a4a06adbde89223bvefedc24fecde188aaa9161", buf, hashlib.sha1).digest()
    hc2 = 0
    for ch in base64.b64encode(sig).decode("ascii"):
        hc2 = ((hc2 * 0x1f) + ord(ch)) & 0xFFFFFFFF
    if hc2 >= 0x80000000:
        hc2 -= 0x100000000
    buf += struct.pack(">I", hc2 & 0xFFFFFFFF)
    return base64.b64encode(buf).decode("ascii")


def _ex_youku(url, ctx):
    site = "youku"
    m = re.search(r"id_(.+?)\.html", url) or re.search(r"id_(.+)", url)
    if not m:
        return _fail(site, "无法从链接识别优酷视频 ID")
    vid = m.group(1)
    http = ctx.http(referer="https://v.youku.com", cookie=ctx.cookie)
    utid = ""
    cm = re.search(r"(?:^|;\s*)cna=([^;]+)", ctx.cookie or "")
    if cm:
        utid = cm.group(1)
    else:
        try:
            _st, _f, hd, _raw = http.get_bytes("http://log.mmstat.com/eg.js", headers={"Referer": "https://v.youku.com"})
            sc = hd.get("Set-Cookie") if hd is not None else ""
            mm = re.search(r"cna=([^;]+)", sc or "")
            utid = mm.group(1) if mm else ""
        except Exception:
            utid = ""
    if not utid:
        utid = _youku_generate_utdid()
    ccode = "0502"
    ckey = ("7B19C0AB12633B22E7FE81271162026020570708D6CC189E4924503C49D243A0DE6"
            "CD84A766832C2C99898FC5ED31F3709BB3CDD82C96492E721BDD381735026")
    api = ("https://ups.youku.com/ups/get.json?vid=%s&ccode=%s&client_ip=192.168.1.1&client_ts=%d"
           "&utid=%s&ckey=%s" % (urllib.parse.quote(vid, safe=""), ccode, int(time.time()),
                                 urllib.parse.quote(utid, safe=""), urllib.parse.quote(ckey, safe="")))
    st, j = _get_json(http, api, headers={"Referer": "https://v.youku.com"}, max_bytes=800_000)
    data = (j or {}).get("data") if isinstance(j, dict) else None
    if not isinstance(data, dict):
        return _fail(site, "优酷 ups 接口返回异常")
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    if _to_int(err.get("code"), 0) != 0:
        return _fail(site, "优酷 ups 接口错误：" + str(err.get("note") or err.get("code")))
    video = data.get("video") if isinstance(data.get("video"), dict) else {}
    show = data.get("show") if isinstance(data.get("show"), dict) else {}
    title = str(video.get("title") or show.get("title") or "优酷")
    if show.get("title") and video.get("title") and show.get("title") not in video.get("title"):
        title = show["title"] + " " + video["title"]
    streams = []
    lang_map = {"guoyu": "国语", "ja": "日语", "yue": "粤语"}
    for stream in data.get("stream") or []:
        if not isinstance(stream, dict) or not stream.get("segs"):
            continue
        segs = stream.get("segs") or []
        first_url = str(segs[0].get("cdn_url") or "")
        if not first_url:
            continue
        ext = _ext_of(first_url)
        al = str(stream.get("audio_lang") or "default")
        q = "%s %sx%s" % (stream.get("stream_type") or "", stream.get("width") or 0, stream.get("height") or 0)
        if al != "default":
            q += " " + lang_map.get(al, al)
        s = _mk_stream(first_url, quality=q.strip(), ext=ext,
                       size=_to_int(stream.get("size")), referer=url,
                       origin="https://v.youku.com", user_agent=_DESKTOP_UA,
                       backup=[x.get("cdn_url") for x in segs[1:5] if isinstance(x, dict)])
        if s:
            streams.append(s)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "优酷 ups 接口未返回视频流")
    return _ok(site, title=title, vid=vid, streams=streams, extra={"engine": "youku_lux"})

# ======================================================================
# 二、直播公共辅助
# ======================================================================
def _is_http_url(u):
    s = str(u or "").strip()
    return s.startswith("http://") or s.startswith("https://")


def _uniq(items):
    out = []
    seen = set()
    for u in items or []:
        s = _unescape(str(u or "")).strip()
        if s.startswith("http://") or s.startswith("https://"):
            if s not in seen:
                seen.add(s)
                out.append(s)
    return out


def _live(site, title="", author="", hls=None, flv=None, referer="", origin="",
          ua="", engine="", vid=""):
    hls2 = _uniq(hls)
    flv2 = _uniq(flv)
    # 去掉明显是静态图/不是媒体的地址
    if not hls2 and not flv2:
        return _fail(site, "当前未开播或接口未返回直播流")
    hdr = {"referer": referer or (origin + "/" if origin else ""), "user_agent": ua or _DESKTOP_UA}
    if origin:
        hdr["origin"] = origin
    return {
        "ok": True, "site": site, "live": True, "id": str(vid or ""),
        "title": title or (site + " Live"), "author": author or "", "hls": hls2, "flv": flv2,
        "entries": [], "headers": hdr, "engine": engine or (site + "_dlr_live"),
    }


def _expand_m3u8(http, url, headers=None, max_bytes=400_000):
    try:
        _st, _f, txt = http.get_text(url, headers=headers, max_bytes=max_bytes)
        if txt and "#EXTM3U" in txt:
            v = _m3u8_variants(txt, url)
            if v:
                return v
    except Exception:
        pass
    return [url]


def _parse_m3u8_abs(txt, url):
    out = []
    if not txt:
        return out
    base = url.rsplit("/", 1)[0] + "/"
    for ln in txt.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        if ln.endswith(".m3u8") or ".m3u8?" in ln:
            out.append(_abs(base, ln))
    return _uniq(out)


def _size_hint(url, default_quality=""):
    q = str(default_quality or "")
    if not q:
        m = re.search(r"/(\d{3,4})[pP]/", str(url or ""))
        if m:
            q = m.group(1) + "P"
    return q or "直播流"


# ======================================================================
# 三、DLR 剩余直播平台（全部）
# ======================================================================
def _live_douyu(url, ctx):
    site = "douyu"
    try:
        p = urllib.parse.urlsplit(url)
        rid = ""
        m = re.search(r"douyu\.com/(?:room/)?(\d+)", url)
        if m:
            rid = m.group(1)
        if not rid:
            rr = urllib.parse.parse_qs(p.query or "").get("rid")
            rid = rr[0] if rr else ""
    except Exception:
        rid = ""
    if not rid:
        return _fail(site, "无法从链接识别斗鱼直播间号")
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0"
    ref = "https://www.douyu.com/%s" % rid
    http = ctx.http(referer=ref, cookie=ctx.cookie)
    hls, flv, title, author = [], [], "", ""
    # 1) 房间信息
    try:
        _st, jb = _get_json(http, "https://www.douyu.com/betard/%s" % rid,
                            headers={"User-Agent": ua, "Referer": ref},
                            max_bytes=400_000)
        room = (jb or {}).get("room") if isinstance(jb, dict) else None
        if isinstance(room, dict):
            author = str(room.get("nickname") or "")
            title = str(room.get("room_name") or "").replace("&nbsp;", " ")
            if _to_int(room.get("show_status")) != 1:
                return _fail(site, "斗鱼主播当前未开播")
    except Exception:
        pass

    def _consume_play_data(data):
        if not isinstance(data, dict):
            return
        rtmp_url = str(data.get("rtmp_url") or "").rstrip("/")
        rtmp_live = str(data.get("rtmp_live") or "")
        if rtmp_url and rtmp_live:
            if rtmp_live.startswith(("http://", "https://")):
                full = rtmp_live
            elif rtmp_live.startswith("//"):
                full = "https:" + rtmp_live
            else:
                full = rtmp_url + "/" + rtmp_live.lstrip("/")
            if _is_http_url(full):
                if ".m3u8" in full.lower():
                    hls.append(full)
                else:
                    flv.append(full)
        # 旧版字段：cdnsWithName 里是完整的 http 地址时也加入备选
        for cd in data.get("cdnsWithName") or []:
            if isinstance(cd, dict):
                cu = str(cd.get("cdn") or "")
                if _is_http_url(cu):
                    flv.append(cu)
        for m3 in re.finditer(r'"url"\s*:\s*"(https?://[^"]+?\.m3u8[^"]*)"', json.dumps(data, ensure_ascii=False)):
            hls.append(_esc(m3.group(1)))

    # 2) 新版 WebEncrypt 签名接口（getH5PlayV1）：2026 斗鱼前端改用
    #    /wgapi/livenc/liveweb/websec/getEncryption 下发临时 key/enc_data，再用多轮 MD5 生成 auth。
    cm = re.search(r"(?:^|;\s*)(?:dy_did|acf_did)=([^;]+)", ctx.cookie or "")
    did = cm.group(1).strip() if cm else "10000000000000000000000000001501"
    try:
        _st, jen = _get_json(http, "https://www.douyu.com/wgapi/livenc/liveweb/websec/getEncryption?did=" +
                             urllib.parse.quote(did, safe=""),
                             headers={"User-Agent": ua, "Referer": ref}, max_bytes=300_000)
        ek = (jen or {}).get("data") if isinstance(jen, dict) and not jen.get("error") else None
    except Exception:
        ek = None
    if isinstance(ek, dict) and ek.get("key") and ek.get("rand_str") and ek.get("enc_data"):
        try:
            ts = int(time.time())
            s = str(ek.get("rand_str") or "")
            key = str(ek.get("key") or "")
            for _ in range(max(0, min(5, _to_int(ek.get("enc_time"), 0)))):
                s = hashlib.md5((s + key).encode("utf-8")).hexdigest()
            payload_o = "" if _to_int(ek.get("is_special"), 0) == 1 else (rid + str(ts))
            auth = hashlib.md5((s + key + payload_o).encode("utf-8")).hexdigest()
            form = {"enc_data": str(ek.get("enc_data") or ""), "tt": ts, "did": did, "auth": auth,
                    "cdn": "", "ver": "Douyu_new", "rate": "-1", "hevc": 0, "fa": 0, "ive": 0}
            _st3, _f3, _hd3, raw = http.post(
                "https://www.douyu.com/lapi/live/getH5PlayV1/%s" % rid, form=form,
                headers={"User-Agent": ua, "Referer": ref, "Origin": "https://www.douyu.com",
                         "Content-Type": "application/x-www-form-urlencoded",
                         "Accept": "application/json, text/plain, */*"}, max_bytes=500_000)
            jv = json.loads(raw.decode("utf-8", "replace")) if raw else None
            if isinstance(jv, dict) and not _to_int(jv.get("error"), 0) and isinstance(jv.get("data"), dict):
                _consume_play_data(jv["data"])
        except Exception:
            pass
    # 3) 旧版 getH5Play 兜底（保留给仍走旧接口的页面/历史环境）
    html = ""
    if not hls and not flv:
        try:
            _st2, _f2, html = http.get_text(ref, headers={"User-Agent": ua}, max_bytes=2_500_000)
        except Exception:
            html = ""
        v = "22011191"
        mv = re.search(r"\bv=(\d{7,9})\b", html or "")
        if mv:
            v = mv.group(1)
        did_old = "10000000000000000000000000003306"
        tt = str(int(time.time()))
        sign = hashlib.md5((rid + did_old + tt + v).encode("utf-8")).hexdigest()
        form = {"v": v, "did": did_old, "tt": tt, "sign": sign, "ver": "22011191", "rid": rid, "rate": "-1"}
        try:
            _st3, _f3, _hd3, raw = http.post("https://www.douyu.com/lapi/live/getH5Play/%s" % rid, form=form,
                                             headers={"User-Agent": ua, "Referer": ref,
                                                      "Accept": "application/json, text/plain, */*"},
                                             max_bytes=500_000)
            j = json.loads(raw.decode("utf-8", "replace")) if raw else None
        except Exception:
            j = None
        if isinstance(j, dict) and isinstance(j.get("data"), dict):
            _consume_play_data(j["data"])
    # 4) 页面直链兜底
    if not hls and not flv and html:
        for m4 in re.finditer(r"https?:\\?/\\?/[^\s\"'<>\\]+?\.(?:m3u8|flv)(?:\?[^\s\"'<>\\]*)?", html, re.I):
            u = _esc(m4.group(0))
            (flv if ".flv" in u.lower() else hls).append(u)
    if not hls and not flv:
        return _fail(site, "斗鱼直播接口未返回播放流（可能风控、需要登录或房间未开播）")
    return _live(site, title=title, author=author, hls=hls, flv=flv,
                 referer=ref, origin="https://www.douyu.com",
                 ua=ua, engine="douyu_dlr_live", vid=rid)


def _live_yy(url, ctx):
    site = "yy"
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36 Edg/121.0.0.0"
    http = ctx.http(referer="https://www.yy.com/", cookie=ctx.cookie)
    st, _f, html = http.get_text(url, headers={"User-Agent": ua, "Referer": "https://www.yy.com/"}, max_bytes=2_000_000)
    if st >= 400 or not html:
        return _fail(site, "YY 页面请求失败 HTTP %s" % st)
    author_m = re.search(r'nick:\s*"(.*?)",\s*logo', html, re.S)
    cid_m = re.search(r'sid\s*:\s*"(.*?)",\s*ssid', html, re.S)
    if not cid_m:
        return _fail(site, "YY 页面未找到直播间 sid")
    cid = cid_m.group(1)
    author = author_m.group(1) if author_m else ""
    seq = str(int(time.time() * 1000))
    payload = {
        "head": {"seq": int(seq), "appidstr": "0", "bidstr": "121", "cidstr": cid, "sidstr": cid,
                 "uid64": 0, "client_type": 108, "client_ver": "5.17.0", "stream_sys_ver": 1,
                 "app": "yylive_web", "playersdk_ver": "5.17.0", "thundersdk_ver": "0", "streamsdk_ver": "5.17.0"},
        "client_attribute": {"client": "web", "model": "web0", "cpu": "", "graphics_card": "", "os": "chrome",
                             "osversion": "0", "vsdk_version": "", "app_identify": "", "app_version": "",
                             "business": "", "width": "1920", "height": "1080", "scale": "", "client_type": 8, "h265": 0},
        "avp_parameter": {"version": 1, "client_type": 8, "service_type": 0, "imsi": 0, "send_time": int(time.time()),
                          "line_seq": -1, "gear": 4, "ssl": 1, "stream_format": 0},
    }
    params = {"uid": "0", "cid": cid, "sid": cid, "appid": "0", "sequence": seq, "encode": "json"}
    api = "https://stream-manager.yy.com/v3/channel/streams?" + urllib.parse.urlencode(params)
    try:
        st2, _f2, _h2, raw = http.post(api, json_body=payload,
                                       headers={"User-Agent": ua, "Referer": "https://www.yy.com/"}, max_bytes=600_000)
        j = json.loads(raw.decode("utf-8", "replace")) if raw else None
    except Exception:
        j = None
    hls, flv = [], []
    if isinstance(j, dict):
        avp = j.get("avp_info_res") if isinstance(j.get("avp_info_res"), dict) else None
        if avp:
            sla = avp.get("stream_line_addr") if isinstance(avp.get("stream_line_addr"), dict) else {}
            for k, v in sla.items():
                if isinstance(v, dict):
                    ci = v.get("cdn_info") if isinstance(v.get("cdn_info"), dict) else {}
                    u = str(ci.get("url") or "")
                    if u:
                        (hls if ".m3u8" in u.lower() else flv).append(u)
    title = ""
    try:
        _st3, j2 = _get_json(http, "https://www.yy.com/live/detail?" + urllib.parse.urlencode(
            {"uid": "", "sid": cid, "ssid": cid, "_": int(time.time() * 1000)}),
            headers={"User-Agent": ua, "Referer": url}, max_bytes=300_000)
        title = str((((j2 or {}).get("data") or {}).get("roomName")) or "")
    except Exception:
        pass
    if not hls and not flv:
        return _fail(site, "YY 直播接口未返回播放流（可能未开播）")
    return _live(site, title=title, author=author, hls=hls, flv=flv, referer=url,
                 origin="https://www.yy.com", ua=ua, engine="yy_dlr_live", vid=cid)


def _live_bilibili(url, ctx):
    site = "bilibili"
    try:
        room_id = urllib.parse.urlsplit(url).path.strip("/").split("/")[-1]
    except Exception:
        room_id = ""
    if not room_id.isdigit():
        return _fail(site, "无法从链接识别 B 站直播间号")
    http = ctx.http(referer="https://live.bilibili.com/%s" % room_id, cookie=ctx.cookie)
    headers = {"User-Agent": _DESKTOP_UA, "Origin": "https://live.bilibili.com",
               "Referer": "https://live.bilibili.com/%s" % room_id}
    try:
        _st, ji = _get_json(http, "https://api.live.bilibili.com/room/v1/Room/room_init?id=%s" % room_id,
                            headers=headers, max_bytes=300_000)
        d = (ji or {}).get("data") if isinstance(ji, dict) else {}
        uid = d.get("uid")
        if _to_int(d.get("live_status")) != 1:
            return _fail(site, "B 站主播当前未开播")
    except Exception:
        uid = None
    author, title = "", ""
    try:
        if uid is not None:
            _st, jm = _get_json(http, "https://api.live.bilibili.com/live_user/v1/Master/info?uid=%s" % uid,
                                headers=headers, max_bytes=300_000)
            author = str(((((jm or {}).get("data") or {}).get("info") or {}).get("uname")) or "")
    except Exception:
        pass
    try:
        _st, jt = _get_json(http, "https://api.live.bilibili.com/xlive/web-room/v1/index/getH5InfoByRoom?room_id=%s" % room_id,
                            headers=headers, max_bytes=400_000)
        title = str(((((jt or {}).get("data") or {}).get("room_info") or {}).get("title")) or "")
    except Exception:
        pass
    hls, flv = [], []
    try:
        _st, jp = _get_json(http, "https://api.live.bilibili.com/room/v1/Room/playUrl?cid=%s&qn=10000&platform=web" % room_id,
                            headers=headers, max_bytes=500_000)
        if isinstance(jp, dict) and _to_int(jp.get("code"), -1) == 0:
            for durl in (((jp.get("data") or {}).get("durl")) or []):
                u = str(durl.get("url") or "") if isinstance(durl, dict) else ""
                if u:
                    (hls if ".m3u8" in u.lower() else flv).append(u)
    except Exception:
        pass
    if not hls and not flv:
        try:
            q = {"room_id": room_id, "protocol": "0,1", "format": "0,1,2", "codec": "0,1,2", "qn": "10000",
                 "platform": "web", "ptype": "8", "dolby": "5", "panorama": "1", "hdr_type": "0,1"}
            _st, j2 = _get_json(http, "https://api.live.bilibili.com/xlive/web-room/v2/index/getRoomPlayInfo?" + urllib.parse.urlencode(q),
                                headers=headers, max_bytes=700_000)
            data = (j2 or {}).get("data") if isinstance(j2, dict) else {}
            if _to_int(data.get("live_status")) == 0:
                return _fail(site, "B 站主播当前未开播")
            streams = (((data.get("playurl_info") or {}).get("playurl") or {}).get("stream")) or []
            for stm in streams:
                for fmt in (stm.get("format") or []):
                    for codec in (fmt.get("codec") or []):
                        base = str(codec.get("base_url") or "")
                        for info in (codec.get("url_info") or []):
                            host = str(info.get("host") or "")
                            extra = str(info.get("extra") or "")
                            u = host + base + extra
                            if u:
                                (hls if ".m3u8" in u.lower() else flv).append(u)
        except Exception:
            pass
    if not hls and not flv:
        return _fail(site, "B 站直播接口未返回播放流")
    return _live(site, title=title, author=author, hls=hls, flv=flv,
                 referer="https://live.bilibili.com/%s" % room_id, origin="https://live.bilibili.com",
                 ua=_DESKTOP_UA, engine="bilibili_dlr_live", vid=room_id)


def _live_xhs(url, ctx):
    site = "xiaohongshu"
    ua = "ios/7.830 (ios 17.0; ; iPhone 15 (A2846/A3089/A3090/A3092))"
    http = ctx.http(referer="https://app.xhs.cn/", cookie=ctx.cookie, ua=ua)
    headers = {"User-Agent": ua, "xy-common-params": "platform=iOS&sid=session.1722166379345546829388",
               "Referer": "https://app.xhs.cn/"}
    final = url
    if "xhslink.com" in url:
        try:
            _st, final, _h = http.get_text(url, headers=headers, max_bytes=300_000)
        except Exception:
            pass
    try:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(final).query or "")
    except Exception:
        q = {}
    m = re.search(r"/user/profile/(.*?)(?=/|\?|$)", final)
    host_id = (q.get("host_id") or [""])[0]
    user_id = m.group(1) if m else host_id
    html = ""
    try:
        _st, _f, html = http.get_text(final, headers=headers, max_bytes=2_000_000)
    except Exception:
        html = ""
    anchor, title, hls, flv = "", "", [], []
    md = re.search(r"<script>window\.__INITIAL_STATE__=(.*?)</script>", html or "", re.S)
    if md:
        try:
            j = json.loads(md.group(1).replace("undefined", "null"))
        except Exception:
            j = None
        ls = (j or {}).get("liveStream") if isinstance(j, dict) else None
        if isinstance(ls, dict) and ls.get("liveStatus") == "success":
            room = (((ls.get("roomData") or {}).get("roomInfo")) or {})
            title = str(room.get("roomTitle") or "")
            deeplink = str(room.get("deeplink") or "")
            try:
                dq = urllib.parse.parse_qs(urllib.parse.urlsplit(deeplink).query or "")
                anchor = (dq.get("host_nickname") or [""])[0]
                fu = (dq.get("flvUrl") or [""])[0]
            except Exception:
                fu = ""
            rid = ""
            if "live/" in fu:
                rid = fu.split("live/", 1)[1].split(".", 1)[0]
            if rid:
                flv.append("http://live-source-play.xhscdn.com/live/%s.flv" % rid)
                hls.append("http://live-source-play.xhscdn.com/live/%s.m3u8" % rid)
    if not (hls or flv) and user_id:
        try:
            _st, _f, ph = http.get_text("https://www.xiaohongshu.com/user/profile/%s" % user_id, headers=headers, max_bytes=1_500_000)
            am = re.search(r"<title>@(.*?) 的个人主页</title>", ph or "")
            if am:
                anchor = am.group(1)
        except Exception:
            pass
    if not (hls or flv):
        return _fail(site, "小红书直播未开播或页面未返回直播流")
    return _live(site, title=title or ("小红书直播 " + anchor), author=anchor, hls=hls, flv=flv,
                 referer=final, origin="https://www.xiaohongshu.com", ua=ua, engine="xhs_dlr_live")


def _live_bigo(url, ctx):
    site = "bigo"
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/119.0"
    http = ctx.http(referer="https://www.bigo.tv/", cookie=ctx.cookie)
    headers = {"User-Agent": ua, "Referer": "https://www.bigo.tv/",
               "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"}
    room_id = ""
    if "bigo.tv" not in url:
        try:
            _st, _f, html = http.get_text(url, headers=headers, max_bytes=800_000)
            m = re.search(r'data-hid="al:web:url"\s+property="al:web:url"\s+content="([^"]+)"', html or "")
            if m:
                room_id = _html.unescape(m.group(1)).split("&h=")[-1]
        except Exception:
            pass
    else:
        if "&h=" in url:
            room_id = url.split("&h=")[-1].split("&")[0]
        else:
            path = urllib.parse.urlsplit(url).path.strip("/")
            room_id = path.split("/")[-1] if path else ""
    if not room_id:
        return _fail(site, "无法从链接识别 Bigo 直播间 ID")
    try:
        _st, _f, _hd, raw = http.post("https://ta.bigo.tv/official_website/studio/getInternalStudioInfo",
                                      form={"siteId": room_id}, headers=headers, max_bytes=500_000)
        j = json.loads(raw.decode("utf-8", "replace")) if raw else None
    except Exception:
        j = None
    data = (j or {}).get("data") if isinstance(j, dict) else None
    if not isinstance(data, dict):
        return _fail(site, "Bigo 接口未返回数据")
    author = str(data.get("nick_name") or "")
    if _to_int(data.get("alive")) != 1:
        return _fail(site, "Bigo 主播当前未开播")
    title = str(data.get("roomTopic") or "")
    hls = [str(data.get("hls_src") or "")]
    return _live(site, title=title, author=author, hls=hls, referer=url,
                 origin="https://www.bigo.tv", ua=ua, engine="bigo_dlr_live", vid=room_id)


def _live_blued(url, ctx):
    site = "blued"
    ua = "ios/7.830 (ios 17.0; ; iPhone 15 (A2846/A3089/A3090/A3092))"
    http = ctx.http(referer=url, cookie=ctx.cookie, ua=ua)
    st, _f, html = http.get_text(url, max_bytes=2_000_000)
    if st >= 400 or not html:
        return _fail(site, "Blued 页面请求失败 HTTP %s" % st)
    m = re.search(r'decodeURIComponent\("(.*?)"\)\),window\.Promise', html, re.S)
    if not m:
        return _fail(site, "Blued 页面未找到直播数据")
    try:
        j = json.loads(urllib.parse.unquote(m.group(1)))
    except Exception:
        return _fail(site, "Blued 页面直播数据解析失败")
    user = j.get("userInfo") if isinstance(j.get("userInfo"), dict) else {}
    author = str(user.get("name") or "")
    if not user.get("onLive"):
        return _fail(site, "Blued 主播当前未开播")
    live = j.get("liveInfo") if isinstance(j.get("liveInfo"), dict) else {}
    return _live(site, title=str(live.get("title") or ""), author=author,
                 hls=[str(live.get("liveUrl") or "")], referer=url,
                 origin="https://app.blued.cn", ua=ua, engine="blued_dlr_live")


def _aes_sbox():
    def gm(a, b):
        r = 0
        for _ in range(8):
            if b & 1:
                r ^= a
            hi = a & 0x80
            a = (a << 1) & 0xFF
            if hi:
                a ^= 0x1B
            b >>= 1
        return r

    def gp(a, n):
        r = 1
        for _ in range(n):
            r = gm(r, a)
        return r

    sb = []
    for x in range(256):
        inv = 0 if x == 0 else gp(x, 254)
        r = inv
        for sh in (1, 2, 3, 4):
            r ^= ((inv << sh) | (inv >> (8 - sh))) & 0xFF
        sb.append(r ^ 0x63)
    return sb


_AES_SBOX = None


def _aes128_cbc_encrypt(key, data, iv=b"0102030405060708"):
    """纯 Python AES-128-CBC + PKCS7（用于网易 Look 直播 weapi 参数）。"""
    global _AES_SBOX
    if _AES_SBOX is None:
        _AES_SBOX = _aes_sbox()
    sb = _AES_SBOX
    key = bytes(key)[:16]
    if len(key) < 16:
        key = key + b"\x00" * (16 - len(key))

    def xt(a):
        return (((a << 1) ^ 0x1B) & 0xFF) if (a & 0x80) else ((a << 1) & 0xFF)

    # key expansion（与 FIPS-197 相同：按列优先平铺，每轮 16 字节）
    w = list(key)
    rcon = 1
    for i in range(4, 44):
        t = w[(i - 1) * 4:i * 4]
        if i % 4 == 0:
            t = [sb[b] for b in (t[1:] + t[:1])]
            t[0] ^= rcon
            rcon = xt(rcon)
        prev = w[(i - 4) * 4:(i - 3) * 4]
        w += [prev[j] ^ t[j] for j in range(4)]

    def enc_block(block):
        st = list(block)

        def add_rk(rnd):
            for i in range(16):
                st[i] ^= w[rnd * 16 + i]

        add_rk(0)
        for rnd in range(1, 11):
            for i in range(16):
                st[i] = sb[st[i]]
            old = st[:]
            for c in range(4):
                for r in range(4):
                    st[4 * c + r] = old[4 * ((c + r) % 4) + r]
            if rnd != 10:
                for c in range(4):
                    a = st[4 * c:4 * c + 4]
                    st[4 * c + 0] = xt(a[0]) ^ xt(a[1]) ^ a[1] ^ a[2] ^ a[3]
                    st[4 * c + 1] = a[0] ^ xt(a[1]) ^ xt(a[2]) ^ a[2] ^ a[3]
                    st[4 * c + 2] = a[0] ^ a[1] ^ xt(a[2]) ^ xt(a[3]) ^ a[3]
                    st[4 * c + 3] = xt(a[0]) ^ a[0] ^ a[1] ^ a[2] ^ xt(a[3])
            add_rk(rnd)
        return bytes(st)

    padn = 16 - (len(data) % 16)
    data = data + bytes([padn]) * padn
    prev = bytes(iv)
    out = b""
    for i in range(0, len(data), 16):
        blk = bytes(x ^ y for x, y in zip(data[i:i + 16], prev))
        prev = enc_block(blk)
        out += prev
    return out

def _looklive_secret_data(obj):
    modulus = (
        "00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725152b3ab17a876aea8a5aa76d2e417629ec4ee"
        "341f56135fccf695280104e0312ecbda92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575cce10b424d813cfe487"
        "5d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7")
    nonce = b"0CoJUm6Qyw8W8jud"
    charset = "1234567890abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ!@#$%^&*()_+-=[]{}|;:,.<>?"
    sec_key = "".join(secrets.choice(charset) for _ in range(16)).encode("utf-8")
    text = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    enc1 = base64.b64encode(_aes128_cbc_encrypt(nonce, text))
    enc2 = base64.b64encode(_aes128_cbc_encrypt(sec_key, enc1)).decode("ascii")
    text_int = int.from_bytes(sec_key[::-1], "big")
    enc_int = pow(text_int, 0x10001, int(modulus, 16))
    enc_sec = format(enc_int, "x").zfill(256)
    return enc2, enc_sec


def _live_looklive(url, ctx):
    site = "looklive"
    m = re.search(r"live\?id=(.*?)&", url + ("&" if "?" in url else ""))
    if not m:
        m = re.search(r"[?&]id=([^&]+)", url)
    if not m:
        return _fail(site, "无法从链接识别 Look 直播房间号")
    rid = m.group(1)
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:122.0) Gecko/20100101 Firefox/122.0"
    http = ctx.http(referer="https://look.163.com/", cookie=ctx.cookie)
    params, enc_sec = _looklive_secret_data({"liveRoomNo": rid})
    try:
        _st, _f, _hd, raw = http.post("https://api.look.163.com/weapi/livestream/room/get/v3",
                                      form={"params": params, "encSecKey": enc_sec},
                                      headers={"User-Agent": ua, "Referer": "https://look.163.com/",
                                               "Accept": "application/json, text/javascript"}, max_bytes=600_000)
        j = json.loads(raw.decode("utf-8", "replace")) if raw else None
    except Exception:
        j = None
    data = (j or {}).get("data") if isinstance(j, dict) else None
    if not isinstance(data, dict):
        return _fail(site, "Look 直播接口未返回数据")
    author = str(((data.get("anchor") or {}).get("nickName")) or "")
    if _to_int(data.get("liveStatus")) != 1:
        return _fail(site, "Look 主播当前未开播")
    room = data.get("roomInfo") if isinstance(data.get("roomInfo"), dict) else {}
    if _to_int(room.get("liveType")) == 1:
        return _fail(site, "Look 直播当前仅支持语音直播，无视频流")
    lu = room.get("liveUrl") if isinstance(room.get("liveUrl"), dict) else {}
    hls = [str(lu.get("hlsPullUrl") or "")]
    flv = [str(lu.get("httpPullUrl") or "")]
    return _live(site, title=str(room.get("title") or ""), author=author, hls=hls, flv=flv,
                 referer=url, origin="https://look.163.com", ua=ua,
                 engine="looklive_dlr_live", vid=rid)


def _live_netease(url, ctx):
    site = "netease"
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0"
    http = ctx.http(referer="https://cc.163.com/", cookie=ctx.cookie)
    page = url if url.endswith("/") else url + "/"
    try:
        st, _f, html = http.get_text(page, headers={"User-Agent": ua, "Referer": "https://cc.163.com/"},
                                     max_bytes=2_500_000)
    except Exception:
        return _fail(site, "网易 CC 页面请求异常")
    if st >= 400 or not html:
        return _fail(site, "网易 CC 页面请求失败 HTTP %s" % st)
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return _fail(site, "网易 CC 页面未找到 __NEXT_DATA__")
    try:
        j = json.loads(m.group(1))
        room = j["props"]["pageProps"]["roomInfoInitData"]
        live = room["live"]
    except Exception:
        return _fail(site, "网易 CC 直播数据解析失败")
    author = str(live.get("nickname") or room.get("nickname") or "")
    if _to_int(live.get("status")) != 1:
        return _fail(site, "网易 CC 主播当前未开播")
    hls, flv = [], []
    if live.get("sharefile"):
        hls.append(str(live.get("sharefile")))
    try:
        sl = (live.get("quickplay") or {}).get("resolution") or {}
        for k in ("blueray", "ultra", "high", "standard"):
            item = sl.get(k)
            if isinstance(item, dict):
                for cdn, u in (item.get("cdn") or {}).items():
                    if isinstance(u, str) and u:
                        (hls if ".m3u8" in u.lower() else flv).append(u)
    except Exception:
        pass
    return _live(site, title=str(live.get("title") or ""), author=author, hls=hls, flv=flv,
                 referer=page, origin="https://cc.163.com", ua=ua,
                 engine="netease_dlr_live")


def _live_qiandurebo(url, ctx):
    site = "qiandurebo"
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0"
    http = ctx.http(referer="https://qiandurebo.com/web/index.php", cookie=ctx.cookie)
    try:
        st, _f, html = http.get_text(url, headers={"User-Agent": ua}, max_bytes=2_500_000)
    except Exception:
        return _fail(site, "千度热播页面请求异常")
    if st >= 400 or not html:
        return _fail(site, "千度热播页面请求失败 HTTP %s" % st)
    m = re.search(r"var user = (.*?)\r?\n\s+user\.play_url", html, re.S)
    if not m:
        return _fail(site, "千度热播页面未找到用户数据")
    data = m.group(1)
    nm = re.search(r'"zb_nickname":\s*"([^"]*)"', data)
    pm = re.search(r'"play_url":\s*"([^"]*)"', data)
    if not pm or not pm.group(1) or 'common-text-center" style="display:block' in html:
        return _fail(site, "千度热播主播当前未开播")
    u = _esc(pm.group(1))
    author = nm.group(1) if nm else ""
    return _live(site, author=author, flv=[u], hls=[u.replace(".flv", ".m3u8")] if ".flv" in u else [],
                 referer=url, origin="https://qiandurebo.com", ua=ua, engine="qiandurebo_dlr_live")


def _live_pandatv(url, ctx):
    site = "pandatv"
    uid = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    if not uid:
        return _fail(site, "无法从链接识别 PandaTV 主播 ID")
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0"
    http = ctx.http(referer="https://www.pandalive.co.kr/", cookie=ctx.cookie)
    headers = {"User-Agent": ua, "Referer": "https://www.pandalive.co.kr/", "Origin": "https://www.pandalive.co.kr"}
    try:
        _st, _f, _hd, raw = http.post("https://api.pandalive.co.kr/v1/member/bj",
                                      form={"userId": uid, "info": "media fanGrade"}, headers=headers, max_bytes=500_000)
        j = json.loads(raw.decode("utf-8", "replace")) if raw else None
    except Exception:
        j = None
    if not isinstance(j, dict) or "bjInfo" not in j:
        return _fail(site, "PandaTV 主播信息接口失败：" + str((j or {}).get("message") or ""))
    bi = j.get("bjInfo") if isinstance(j.get("bjInfo"), dict) else {}
    author = "%s-%s" % (bi.get("nick") or "", bi.get("id") or uid)
    if "media" not in j:
        return _fail(site, "PandaTV 主播当前未开播")
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query or "")
    pwd = (q.get("pwd") or [""])[0]
    try:
        _st, _f, _hd, raw2 = http.post("https://api.pandalive.co.kr/v1/live/play",
                                       form={"action": "watch", "userId": uid, "password": pwd, "shareLinkType": ""},
                                       headers=headers, max_bytes=500_000)
        j2 = json.loads(raw2.decode("utf-8", "replace")) if raw2 else None
    except Exception:
        j2 = None
    if isinstance(j2, dict) and "errorData" in j2:
        code = str((j2.get("errorData") or {}).get("code") or "")
        if code == "needAdult":
            return _fail(site, "PandaTV 房间需要登录后观看（请在浏览器登录后重试）")
        return _fail(site, "PandaTV 播放接口错误：" + str(code))
    hls, flv = [], []
    try:
        hls.append(str(j2["PlayList"]["hls"][0]["url"]))
        for it in j2["PlayList"].get("flv") or []:
            if isinstance(it, dict) and it.get("url"):
                flv.append(str(it["url"]))
    except Exception:
        pass
    expanded = []
    for u in hls:
        expanded.extend(_expand_m3u8(http, u, headers=headers))
    return _live(site, author=author, hls=expanded or hls, flv=flv, referer=url,
                 origin="https://www.pandalive.co.kr", ua=ua, engine="pandatv_dlr_live", vid=uid)


def _live_maoerfm(url, ctx):
    site = "maoerfm"
    rid = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    if not rid:
        return _fail(site, "无法从链接识别猫耳FM直播间号")
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0"
    http = ctx.http(referer="https://fm.missevan.com/live/%s" % rid, cookie=ctx.cookie)
    try:
        _st, j = _get_json(http, "https://fm.missevan.com/api/v2/live/%s" % rid,
                           headers={"User-Agent": ua, "Referer": "https://fm.missevan.com/"}, max_bytes=500_000)
    except Exception:
        return _fail(site, "猫耳FM接口请求异常")
    info = (j or {}).get("info") if isinstance(j, dict) else None
    if not isinstance(info, dict):
        return _fail(site, "猫耳FM接口未返回数据")
    author = str((((info.get("creator") or {}).get("username")) or ""))
    room = info.get("room") if isinstance(info.get("room"), dict) else {}
    if not (((room.get("status") or {}).get("broadcasting"))):
        return _fail(site, "猫耳FM主播当前未开播")
    ch = room.get("channel") if isinstance(room.get("channel"), dict) else {}
    return _live(site, title=str(room.get("name") or ""), author=author,
                 hls=[str(ch.get("hls_pull_url") or "")], flv=[str(ch.get("flv_pull_url") or "")],
                 referer=url, origin="https://fm.missevan.com", ua=ua,
                 engine="maoerfm_dlr_live", vid=rid)


def _live_winktv(url, ctx):
    site = "winktv"
    uid = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    if not uid:
        return _fail(site, "无法从链接识别 WinkTV 主播 ID")
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0"
    http = ctx.http(referer="https://www.winktv.co.kr/", cookie=ctx.cookie)
    headers = {"User-Agent": ua, "Referer": "https://www.winktv.co.kr/", "Origin": "https://www.winktv.co.kr",
               "Content-Type": "application/x-www-form-urlencoded"}
    try:
        _st, _f, _hd, raw = http.post("https://api.winktv.co.kr/v1/member/bj",
                                      form={"userId": uid, "info": "media"}, headers=headers, max_bytes=500_000)
        j = json.loads(raw.decode("utf-8", "replace")) if raw else None
    except Exception:
        j = None
    if not isinstance(j, dict) or "bjInfo" not in j:
        return _fail(site, "WinkTV 主播信息接口失败")
    bi = j.get("bjInfo") if isinstance(j.get("bjInfo"), dict) else {}
    author = "%s-%s" % (bi.get("nick") or "", bi.get("id") or uid)
    if "media" not in j:
        return _fail(site, "WinkTV 主播当前未开播")
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query or "")
    pwd = (q.get("pwd") or [""])[0]
    try:
        _st, _f, _hd, raw2 = http.post("https://api.winktv.co.kr/v1/live/play",
                                       form={"action": "watch", "userId": uid, "password": pwd, "shareLinkType": ""},
                                       headers=headers, max_bytes=500_000)
        j2 = json.loads(raw2.decode("utf-8", "replace")) if raw2 else None
    except Exception:
        j2 = None
    if isinstance(j2, dict) and "errorData" in j2:
        code = str((j2.get("errorData") or {}).get("code") or "")
        if code == "needAdult":
            return _fail(site, "WinkTV 房间需要登录后观看（请在浏览器登录后重试）")
        return _fail(site, "WinkTV 播放接口错误：" + str(code))
    hls, flv = [], []
    try:
        hls.append(str(j2["PlayList"]["hls"][0]["url"]))
        for it in j2["PlayList"].get("flv") or []:
            if isinstance(it, dict) and it.get("url"):
                flv.append(str(it["url"]))
    except Exception:
        pass
    expanded = []
    for u in hls:
        expanded.extend(_expand_m3u8(http, u, headers=headers))
    return _live(site, author=author, hls=expanded or hls, flv=flv, referer=url,
                 origin="https://www.winktv.co.kr", ua=ua, engine="winktv_dlr_live", vid=uid)


def _live_flextv(url, ctx):
    site = "flextv"
    uid = url.split("/live")[0].rstrip("/").rsplit("/", 1)[-1]
    if not uid:
        return _fail(site, "无法从链接识别 FlexTV 频道 ID")
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0"
    http = ctx.http(referer="https://www.ttinglive.com/", cookie=ctx.cookie)
    headers = {"User-Agent": ua, "Referer": "https://www.ttinglive.com/", "Accept": "application/json, text/plain, */*"}
    html = ""
    try:
        _st, _f, html = http.get_text("https://www.ttinglive.com/channels/%s/live" % uid, headers=headers, max_bytes=2_000_000)
    except Exception:
        html = ""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html or "", re.S)
    channel = None
    if m:
        try:
            channel = json.loads(m.group(1))["props"]["pageProps"]["channel"]
        except Exception:
            channel = None
    if not isinstance(channel, dict):
        return _fail(site, "FlexTV 页面未找到频道数据")
    if "message" in channel:
        return _fail(site, "FlexTV 频道未开播或需要登录后观看（请在浏览器登录后重试）")
    owner = channel.get("owner") if isinstance(channel.get("owner"), dict) else {}
    author = "%s-%s" % (owner.get("nickname") or "", owner.get("loginId") or uid)
    try:
        _st, j = _get_json(http, "https://www.ttinglive.com/api/channels/%s/stream?option=all" % uid,
                           headers=headers, max_bytes=600_000)
    except Exception:
        j = None
    src = ((j or {}).get("sources") if isinstance(j, dict) else None)
    if not isinstance(src, list):
        src = []
    hls, flv = [], []
    for item in src:
        if not isinstance(item, dict):
            continue
        u = str(item.get("url") or "")
        if not u:
            continue
        if ".m3u8" in u.lower():
            for hu in _expand_m3u8(http, u, headers=headers):
                if hu and hu not in hls:
                    hls.append(hu)
        elif u not in flv:
            flv.append(u)
    if not hls and not flv:
        return _fail(site, "FlexTV 直播接口未返回流")
    return _live(site, title=str(channel.get("title") or ""), author=author, hls=hls, flv=flv,
                 referer="https://www.ttinglive.com/", origin="https://www.ttinglive.com",
                 ua=ua, engine="flextv_dlr_live", vid=uid)


def _live_popkontv(url, ctx):
    site = "popkontv"
    mcid = ""
    try:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query or "")
        if q.get("mcid"):
            mcid = q["mcid"][0]
        elif q.get("castId"):
            mcid = q["castId"][0]
        else:
            m = re.search(r"mcid=([^&]+)", url) or re.search(r"castId=([^&]+)", url)
            mcid = m.group(1) if m else ""
    except Exception:
        mcid = ""
    if not mcid:
        return _fail(site, "无法从链接识别 PopkonTV 频道 ID")
    partner = ""
    mm = re.search(r"(?:mcPartnerCode|partnerCode)=(P-\d+)", url)
    if mm:
        partner = mm.group(1)
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0"
    http = ctx.http(referer="https://www.popkontv.com/", cookie=ctx.cookie)
    headers = {"User-Agent": ua, "Referer": "https://www.popkontv.com/", "Origin": "https://www.popkontv.com",
               "Content-Type": "application/json", "Accept": "application/json, text/plain, */*"}
    author = "Unknown"
    if not partner:
        partner = "P-00001"
        try:
            _st, _f, _hd, raw = http.post("https://www.popkontv.com/api/proxy/broadcast/v1/search/all",
                                          json_body={"partnerCode": partner, "searchKeyword": mcid, "signId": ""},
                                          headers=headers, max_bytes=500_000)
            j = json.loads(raw.decode("utf-8", "replace")) if raw else None
            for item in ((((j or {}).get("data") or {}).get("broadCastList")) or []):
                if isinstance(item, dict) and item.get("mcSignId") == mcid:
                    partner = str(item.get("mcPartnerCode") or partner)
                    author = "%s-%s" % (item.get("nickName") or "", mcid)
                    break
        except Exception:
            pass
    live_url = "https://www.popkontv.com/live/view?castId=%s&partnerCode=%s" % (mcid, urllib.parse.quote(partner))
    html = ""
    try:
        _st, _f, html = http.get_text(live_url, headers=headers, max_bytes=2_000_000)
    except Exception:
        html = ""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html or "", re.S)
    room = None
    if m:
        try:
            room = json.loads(m.group(1))["props"]["pageProps"]["mcData"]["data"]
        except Exception:
            room = None
    if not isinstance(room, dict):
        return _fail(site, "PopkonTV 频道当前未开播")
    if _to_int(room.get("mc_isPrivate")) != 0:
        return _fail(site, "PopkonTV 私密房间需要在链接带房间密码或登录后观看")
    partner = str(room.get("mcPartnerCode") or partner)
    body = {
        "androidStore": 0, "castCode": "%s-%s" % (room.get("mc_signId") or "", room.get("mc_castStartDate") or ""),
        "castPartnerCode": partner, "castSignId": room.get("mc_signId") or "", "castType": room.get("castType") or "",
        "commandType": 0, "exePath": 5, "isSecret": room.get("mc_isPrivate") or 0,
        "partnerCode": partner, "password": ((urllib.parse.parse_qs(urllib.parse.urlsplit(url).query or "").get("pwd") or [""])[0]),
        "signId": "", "version": "4.6.2",
    }
    hls = []
    try:
        _st, _f, _hd, raw2 = http.post("https://www.popkontv.com/api/proxy/broadcast/v1/castwatchonoffguest",
                                       json_body=body, headers=headers, max_bytes=500_000)
        j2 = json.loads(raw2.decode("utf-8", "replace")) if raw2 else None
        if isinstance(j2, dict):
            code = str(j2.get("statusCd") or "")
            if code == "L0001":
                body["castCode"] = "%s-%s" % (room.get("mc_signId") or "", _to_int(room.get("mc_castStartDate")) - 1)
                _st, _f, _hd, raw2 = http.post("https://www.popkontv.com/api/proxy/broadcast/v1/castwatchonoffguest",
                                               json_body=body, headers=headers, max_bytes=500_000)
                j2 = json.loads(raw2.decode("utf-8", "replace")) if raw2 else None
            if isinstance(j2, dict) and isinstance(j2.get("data"), dict):
                u = str(j2["data"].get("castHlsUrl") or "")
                if u:
                    hls.append(u)
    except Exception:
        pass
    return _live(site, author=author, hls=hls, referer=url, origin="https://www.popkontv.com",
                 ua=ua, engine="popkontv_dlr_live", vid=mcid)


def _live_baidu(url, ctx):
    site = "baidu_live"
    m = re.search(r"room_id=([^&]+)", url)
    rid = m.group(1) if m else ""
    if not rid:
        return _fail(site, "无法从链接识别百度直播房间号")
    ua = "ios/7.830 (ios 17.0; ; iPhone 15 (A2846/A3089/A3090/A3092))"
    http = ctx.http(referer="https://live.baidu.com/", cookie=ctx.cookie, ua=ua)
    uid = random.choice(["h5-683e85bdf741bf2492586f7ca39bf465", "h5-c7c6dc14064a136be4215b452fab9eea",
                         "h5-4581281f80bb8968bd9a9dfba6050d3a"])
    inner = {"data": {"room_id": rid, "device_id": "h5-683e85bdf741bf2492586f7ca39bf465",
                      "source_type": 0, "osname": "baiduboxapp"}, "replay_slice": 0, "nid": "",
             "schemeParams": {"src_pre": "pc", "src_suf": "other", "bd_vid": "", "share_uid": "", "share_cuk": "",
                              "share_ecid": "", "zb_tag": "", "shareTaskInfo": "{\"room_id\":\"%s\"}" % rid,
                              "share_from": "", "ext_params": "", "nid": ""}}
    params = {"cmd": "371", "action": "star", "service": "bdbox", "osname": "baiduboxapp",
              "data": json.dumps(inner, ensure_ascii=False, separators=(",", ":")), "ua": "360_740_ANDROID_0",
              "bd_vid": "", "uid": uid, "_": str(int(time.time() * 1000))}
    try:
        _st, j = _get_json(http, "https://mbd.baidu.com/searchbox?" + urllib.parse.urlencode(params),
                           headers={"Referer": "https://live.baidu.com/"}, max_bytes=600_000)
    except Exception:
        return _fail(site, "百度直播接口请求异常")
    data_root = (j or {}).get("data") if isinstance(j, dict) else None
    if not isinstance(data_root, dict) or not data_root:
        return _fail(site, "百度直播接口未返回数据")
    data = data_root[list(data_root.keys())[0]]
    if not isinstance(data, dict):
        return _fail(site, "百度直播接口数据异常")
    author = str(((data.get("host") or {}).get("name")) or "")
    if str(data.get("status")) != "0":
        return _fail(site, "百度直播主播当前未开播")
    video = data.get("video") if isinstance(data.get("video"), dict) else {}
    title = str(video.get("title") or "")
    urls = []
    prefix = "https://hls.liveshow.bdstatic.com/live/"
    for it in video.get("url_clarity_list") or []:
        if isinstance(it, dict):
            flv = str((((it.get("urls") or {}).get("flv")) or ""))
            if flv:
                urls.append(prefix + flv.rsplit(".", 1)[0].rsplit("/", 1)[-1] + ".m3u8")
    if not urls:
        for it in video.get("url_list") or []:
            if isinstance(it, dict):
                for uobj in it.get("urls") or []:
                    if isinstance(uobj, dict) and uobj.get("hls"):
                        urls.append(prefix + str(uobj["hls"]).rsplit("?", 1)[0].rsplit("/", 1)[-1])
    return _live(site, title=title, author=author, hls=urls, referer="https://live.baidu.com/",
                 origin="https://live.baidu.com", ua=ua, engine="baidu_dlr_live", vid=rid)


def _live_weibo(url, ctx):
    site = "weibo"
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0"
    http = ctx.http(referer="https://weibo.com/", cookie=ctx.cookie)
    headers = {"User-Agent": ua, "Referer": "https://weibo.com/"}
    rid = ""
    if "show/" in url:
        rid = url.split("?")[0].split("show/")[1]
    else:
        m = re.search(r"/u/(\d+)", url)
        uid = m.group(1) if m else ""
        if uid:
            try:
                _st, j = _get_json(http, "https://weibo.com/ajax/statuses/mymblog?uid=%s&page=1&feature=0" % uid,
                                   headers=headers, max_bytes=800_000)
                for it in (((j or {}).get("data") or {}).get("list")) or []:
                    pi = it.get("page_info") if isinstance(it, dict) else None
                    if isinstance(pi, dict) and pi.get("object_type") == "live":
                        rid = str(pi.get("object_id") or "")
                        break
            except Exception:
                pass
    if not rid:
        return _fail(site, "无法从微博链接识别直播房间号")
    try:
        _st, j = _get_json(http, "https://weibo.com/l/pc/anchor/live?live_id=%s" % rid, headers=headers, max_bytes=600_000)
    except Exception:
        return _fail(site, "微博直播接口请求异常")
    data = (j or {}).get("data") if isinstance(j, dict) else None
    if not isinstance(data, dict):
        return _fail(site, "微博直播接口未返回数据")
    author = str((((data.get("user_info") or {}).get("name")) or ""))
    item = data.get("item") if isinstance(data.get("item"), dict) else {}
    if _to_int(item.get("status")) != 1:
        return _fail(site, "微博主播当前未开播")
    sinfo = item.get("stream_info") if isinstance(item.get("stream_info"), dict) else {}
    pull = sinfo.get("pull") if isinstance(sinfo.get("pull"), dict) else {}
    hls = [str(pull.get("live_origin_hls_url") or "")]
    flv = [str(pull.get("live_origin_flv_url") or "")]
    if hls[0] and "_" in hls[0]:
        hls.append(hls[0].split("_")[0] + ".m3u8")
    if flv[0] and "_" in flv[0]:
        flv.append(flv[0].split("_")[0] + ".flv")
    return _live(site, title=str(item.get("desc") or ""), author=author, hls=hls, flv=flv,
                 referer=url, origin="https://weibo.com", ua=ua, engine="weibo_dlr_live", vid=rid)


def _live_kugou(url, ctx):
    site = "kugou"
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0"
    http = ctx.http(referer="https://fanxing2.kugou.com/", cookie=ctx.cookie)
    rid = ""
    m = re.search(r"roomId=(\d+)", url)
    if m:
        rid = m.group(1)
    else:
        rid = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    if not rid:
        return _fail(site, "无法从链接识别酷狗直播房间号")
    headers = {"User-Agent": ua, "Referer": "https://fanxing2.kugou.com/"}
    try:
        _st, j = _get_json(http, "https://service2.fanxing.kugou.com/roomcen/room/web/cdn/getEnterRoomInfo?roomId=%s" % rid,
                           headers=headers, max_bytes=500_000)
    except Exception:
        return _fail(site, "酷狗直播接口请求异常")
    info = (((j or {}).get("data") or {}).get("normalRoomInfo") or {}) if isinstance(j, dict) else {}
    author = str(info.get("nickName") or "")
    if not author:
        return _fail(site, "酷狗音乐直播间不支持录制或当前未开播")
    if _to_int((j.get("data") or {}).get("liveType"), -1) == -1:
        return _fail(site, "酷狗主播当前未开播")
    params = {"std_rid": rid, "std_plat": "7", "std_kid": "0", "streamType": "1-2-4-5-8", "ua": "fx-flash",
              "targetLiveTypes": "1-5-6", "version": "1000", "supportEncryptMode": "1", "appid": "1010",
              "_": str(int(time.time() * 1000))}
    try:
        _st, j2 = _get_json(http, "https://fx1.service.kugou.com/video/pc/live/pull/mutiline/streamaddr?" + urllib.parse.urlencode(params),
                            headers=headers, max_bytes=600_000)
        lines = (((j2 or {}).get("data") or {}).get("lines")) or []
        flv = []
        for line in lines:
            for prof in line.get("streamProfiles") or []:
                for u in prof.get("httpsFlv") or []:
                    if u:
                        flv.append(u)
    except Exception:
        flv = []
    return _live(site, author=author, flv=flv, hls=[], referer=url,
                 origin="https://www.kugou.com", ua=ua, engine="kugou_dlr_live", vid=rid)


def _liveme_sign(videoid, platform="web"):
    am = "LM6000101139961122666757"
    now = int(time.time() * 1000)
    lm_ts = str(now) + "1"
    lm_str = hashlib.md5(lm_ts.encode("utf-8")).hexdigest()
    alphabet = "ABCDEFGHJKMNPQRSTWXYZabcdefhijkmnprstwxyz2345678"
    vali = "".join(random.choice(alphabet) for _ in range(15))
    data_i = {
        "lm_s_id": am, "lm_s_ts": lm_ts, "lm_s_str": lm_str, "lm_s_ver": 1, "h5": 1,
        "_time": int(time.time() * 1000), "thirdchannel": 6, "videoid": str(videoid),
        "area": "zh", "vali": vali,
    }
    sign_params = {"alias": "liveme", "tongdun_black_box": "", "os": platform}
    sign_params.update(data_i)

    def js_str(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (list, tuple)):
            return ",".join(js_str(x) for x in v)
        if isinstance(v, dict):
            return json.dumps(v, ensure_ascii=False, separators=(",", ":"))
        return str(v)

    s_key = "".join(k + js_str(sign_params[k]) for k in sorted(sign_params.keys()))
    s_key += am + lm_ts + "dd46dbb442b6e4ba817d6347d2ddf493"  # atob(...) 的原始二进制串（ASCII）
    lm_sign = hashlib.md5(s_key.encode("utf-8")).hexdigest()
    sign_params["lm_s_sign"] = lm_sign
    return sign_params


def _live_liveme(url, ctx):
    site = "liveme"
    ua = "ios/7.830 (ios 17.0; ; iPhone 15 (A2846/A3089/A3090/A3092))"
    http = ctx.http(referer="https://www.liveme.com", cookie=ctx.cookie, ua=ua)
    final = url
    if "index.html" not in final:
        try:
            _st, _f, html = http.get_text(final, headers={"User-Agent": ua, "Referer": "https://www.liveme.com"},
                                          max_bytes=1_500_000)
            m = re.search(r'<meta[^>]+property=["\']og:url["\'][^>]+content=["\']([^"\']+)["\']', html or "", re.I)
            if m:
                final = _html.unescape(m.group(1))
        except Exception:
            pass
    rid = final.split("/index.html")[0].rstrip("/").rsplit("/", 1)[-1]
    if not rid:
        return _fail(site, "无法从链接识别 LiveMe 房间号")
    sp = _liveme_sign(rid, "web")
    lm_sign = sp.pop("lm_s_sign")
    tongdun = sp.pop("tongdun_black_box")
    platform = sp.pop("os")
    qs = urllib.parse.urlencode({"alias": "liveme", "tongdun_black_box": tongdun, "os": platform})
    api = "https://live.liveme.com/live/queryinfosimple?" + qs
    try:
        _st, _f, _hd, raw = http.post(api, form=sp,
                                      headers={"User-Agent": ua, "Referer": "https://www.liveme.com",
                                               "Origin": "https://www.liveme.com", "lm-s-sign": lm_sign},
                                      max_bytes=500_000)
        j = json.loads(raw.decode("utf-8", "replace")) if raw else None
    except Exception:
        j = None
    info = (((j or {}).get("data") or {}).get("video_info")) if isinstance(j, dict) else None
    if not isinstance(info, dict):
        return _fail(site, "LiveMe 接口未返回直播数据")
    if str(info.get("status")) != "0":
        return _fail(site, "LiveMe 主播当前未开播")
    hls = [str(info.get("hlsvideosource") or "")]
    flv = [str(info.get("videosource") or "")]
    return _live(site, author=str(info.get("uname") or ""), hls=hls, flv=flv, referer=final,
                 origin="https://www.liveme.com", ua=ua, engine="liveme_dlr_live", vid=rid)


def _live_huajiao(url, ctx):
    site = "huajiao"
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/115.0"
    http = ctx.http(referer="https://www.huajiao.com/", cookie=ctx.cookie)
    headers = {"User-Agent": ua, "Referer": "https://www.huajiao.com/",
               "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6"}
    mobile_headers = {"User-Agent": "living/9.4.0 (com.huajiao.seeding; build:2410231746; iOS 17.0.0) Alamofire/9.4.0",
                      "Referer": "https://www.huajiao.com/", "sdk_version": "1", "accept-language": "zh-Hans-US;q=1.0"}
    final = url
    try:
        _st, final, _h = http.get_text(url, headers=headers, max_bytes=1_000_000)
    except Exception:
        final = url
    if (final.rstrip("/") in ("https://www.huajiao.com", "https://m.huajiao.com")
            and not re.search(r"/user/", str(url))):
        return _fail(site, "花椒直播房间地址已失效，请使用主播主页地址")
    room_data = None
    # 主播主页 /user/<uid>：DLR 路线（先查最新 feed 是否开播，需登录 Cookie 才能拿完整数据）
    um = re.search(r"/user/([^/?#]+)", final) or re.search(r"/user/([^/?#]+)", url)
    if um:
        uid = um.group(1)
        try:
            _st, j = _get_json(
                http, "https://webh.huajiao.com/User/getUserFeeds?" + urllib.parse.urlencode(
                    {"uid": uid, "fmt": "json", "_": str(int(time.time() * 1000))}),
                headers=headers, max_bytes=600_000)
        except Exception:
            j = None
        feeds = ((((j or {}).get("data") or {}).get("feeds")) or []) if isinstance(j, dict) else []
        first = feeds[0] if isinstance(feeds, list) and feeds and isinstance(feeds[0], dict) else {}
        feed = first.get("feed") if isinstance(first.get("feed"), dict) else {}
        if feed.get("sn"):
            anchor = ""
            try:
                _st, _f, page = http.get_text("https://www.huajiao.com/user/%s" % uid, headers=headers, max_bytes=600_000)
                tm = re.search(r"<title>(.*?)的主页.*?</title>", page or "", re.S)
                if tm:
                    anchor = re.sub(r"<[^>]+>", "", tm.group(1)).strip()
            except Exception:
                anchor = ""
            room_data = {"anchor_name": anchor, "title": str(feed.get("title") or ""),
                         "is_live": True, "sn": feed.get("sn"), "liveid": feed.get("relateid") or feed.get("sn"),
                         "uid": uid}
        elif isinstance(j, dict) and (j.get("errmsg") or j.get("errno")):
            return _fail(site, "花椒主播主页查询失败，请登录花椒后重试（%s）" % str(j.get("errmsg") or j.get("errno"))[:60])
        else:
            return _fail(site, "花椒主播当前未开播或主页未返回有效直播数据%s" % ("（请登录后重试）" if not ctx.cookie else ""))
    rid = final.split("?")[0].rstrip("/").rsplit("/", 1)[-1] if not um else ""
    if not um:
        if not rid:
            return _fail(site, "无法从花椒链接识别直播房间号")
        # 优先固定短链页面里的 feed
        try:
            _st, _f, html = http.get_text("https://www.huajiao.com/l/%s" % rid, headers=headers, max_bytes=1_500_000)
            m = re.search(r"var feed = (.*?});", html or "", re.S)
            if m:
                j = json.loads(m.group(1))
                feed = j.get("feed") if isinstance(j.get("feed"), dict) else {}
                author = j.get("author") if isinstance(j.get("author"), dict) else {}
                if feed.get("sn"):
                    room_data = {"anchor_name": str(author.get("nickname") or ""), "title": str(feed.get("title") or ""),
                                 "is_live": True, "sn": feed.get("sn"), "liveid": feed.get("relateid") or rid,
                                 "uid": author.get("uid")}
        except Exception:
            room_data = None
        if not room_data:
            try:
                _st, j = _get_json(http, "https://live.huajiao.com/feed/getFeedInfo?relateid=%s" % rid,
                                   headers=mobile_headers, max_bytes=500_000)
                data = (j or {}).get("data") if isinstance(j, dict) else None
                if isinstance(data, dict) and data.get("creatime") and not ((j or {}).get("errmsg")):
                    feed = data.get("feed") if isinstance(data.get("feed"), dict) else {}
                    author = data.get("author") if isinstance(data.get("author"), dict) else {}
                    room_data = {"anchor_name": str(author.get("nickname") or ""), "title": str(feed.get("title") or ""),
                                 "is_live": True, "sn": feed.get("sn"), "liveid": feed.get("relateid") or rid,
                                 "uid": author.get("uid")}
            except Exception:
                room_data = None
    if not room_data:
        return _fail(site, "花椒主播当前未开播或房间地址已变更")
    params = {"time": int(time.time() * 1000), "version": "1.0.0", "sn": room_data.get("sn") or "",
              "liveid": room_data.get("liveid") or rid, "uid": room_data.get("uid") or "", "encode": "h265"}
    try:
        _st, j2 = _get_json(http, "https://live.huajiao.com/live/substream?" + urllib.parse.urlencode(params),
                            headers=headers, max_bytes=500_000)
        data2 = (j2 or {}).get("data") if isinstance(j2, dict) else {}
        flv_u = str((data2 or {}).get("h264_url") or "")
    except Exception:
        flv_u = ""
    if not flv_u:
        return _fail(site, "花椒直播接口未返回 h264 播放地址")
    return _live(site, title=room_data.get("title") or "", author=room_data.get("anchor_name") or "",
                 flv=[flv_u], hls=[], referer=final, origin="https://www.huajiao.com", ua=ua,
                 engine="huajiao_dlr_live", vid=str(room_data.get("liveid") or rid or room_data.get("sn") or ""))


def _live_liuxing(url, ctx):
    site = "liuxing"
    ua = "ios/7.830 (ios 17.0; ; iPhone 15 (A2846/A3089/A3090/A3092))"
    http = ctx.http(referer="https://wap.7u66.com/", cookie=ctx.cookie, ua=ua)
    rid = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    if not rid:
        return _fail(site, "无法从链接识别流星直播房间号")
    params = {"promoters": "0", "roomidx": rid, "currentUrl": "https://www.7u66.com/%s?promoters=0" % rid}
    try:
        _st, j = _get_json(http, "https://wap.7u66.com/api/ui/room/v1.0.0/live.ashx?" + urllib.parse.urlencode(params),
                           headers={"User-Agent": ua, "Referer": "https://wap.7u66.com/"}, max_bytes=500_000)
        info = ((j or {}).get("data") or {}).get("roomInfo") or {}
    except Exception:
        return _fail(site, "流星直播接口请求异常")
    author = str(info.get("nickname") or "")
    if _to_int(info.get("live_stat")) != 1:
        return _fail(site, "流星直播主播当前未开播")
    idx = info.get("idx")
    live_id = info.get("liveId1")
    flv_u = "https://txpull1.5see.com/live/%s/%s.flv" % (idx, live_id)
    return _live(site, author=author, flv=[flv_u], referer=url, origin="https://www.7u66.com",
                 ua=ua, engine="liuxing_dlr_live", vid=rid)


def _live_acfun(url, ctx):
    site = "acfun"
    author_id = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    if not author_id:
        return _fail(site, "无法从链接识别 AcFun 直播间号")
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/115.0"
    http = ctx.http(referer="https://live.acfun.cn/live/%s" % author_id, cookie=ctx.cookie)
    headers = {"User-Agent": ua, "Referer": "https://live.acfun.cn/live/%s" % author_id}
    try:
        _st, j = _get_json(http, "https://live.acfun.cn/rest/pc-direct/user/userInfo?userId=%s" % author_id,
                           headers=headers, max_bytes=400_000)
    except Exception:
        return _fail(site, "AcFun 用户信息接口请求异常")
    prof = (j or {}).get("profile") if isinstance(j, dict) else None
    if not isinstance(prof, dict):
        return _fail(site, "AcFun 用户信息接口未返回数据")
    author = str(prof.get("name") or "")
    if "liveId" not in prof:
        return _fail(site, "AcFun 主播当前未开播")
    try:
        did = "web_" + "".join(random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(16))
        _st, _f, _hd, raw = http.post("https://id.app.acfun.cn/rest/app/visitor/login",
                                      form={"sid": "acfun.api.visitor"},
                                      headers={"User-Agent": ua, "Referer": "https://live.acfun.cn/",
                                               "Cookie": "_did=%s;" % did}, max_bytes=300_000)
        vj = json.loads(raw.decode("utf-8", "replace")) if raw else None
        user_id = str(vj.get("userId") or "")
        visitor_st = str(vj.get("acfun.api.visitor_st") or "")
    except Exception:
        return _fail(site, "AcFun 访客登录接口失败")
    q = {"subBiz": "mainApp", "kpn": "ACFUN_APP", "kpf": "PC_WEB", "userId": user_id, "did": did,
         "acfun.api.visitor_st": visitor_st}
    try:
        _st, _f, _hd, raw2 = http.post(
            "https://api.kuaishouzt.com/rest/zt/live/web/startPlay?" + urllib.parse.urlencode(q),
            form={"authorId": author_id, "pullStreamType": "FLV"},
            headers={"User-Agent": ua, "Referer": "https://live.acfun.cn/live/%s" % author_id}, max_bytes=800_000)
        j2 = json.loads(raw2.decode("utf-8", "replace")) if raw2 else None
    except Exception:
        j2 = None
    data = (j2 or {}).get("data") if isinstance(j2, dict) else None
    if not isinstance(data, dict):
        return _fail(site, "AcFun startPlay 接口未返回数据")
    title = str(data.get("caption") or "")
    vpr = str(data.get("videoPlayRes") or "")
    hls, flv = [], []
    try:
        reps = json.loads(vpr)["liveAdaptiveManifest"][0]["adaptationSet"]["representation"]
        reps.sort(key=lambda x: _to_int(x.get("bitrate")), reverse=True)
        for rep in reps:
            u = str(rep.get("url") or "")
            if u:
                (hls if ".m3u8" in u.lower() else flv).append(u)
    except Exception:
        pass
    return _live(site, title=title, author=author, hls=hls, flv=flv, referer="https://live.acfun.cn/live/%s" % author_id,
                 origin="https://live.acfun.cn", ua=ua, engine="acfun_dlr_live", vid=author_id)


def _live_changliao(url, ctx):
    site = "changliao"
    ua = "ios/7.830 (ios 17.0; ; iPhone 15 (A2846/A3089/A3090/A3092))"
    http = ctx.http(referer="https://wap.tlclw.com/", cookie=ctx.cookie, ua=ua)
    rid = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    if not rid:
        return _fail(site, "无法从链接识别畅聊直播房间号")
    params = {"roomidx": rid, "currentUrl": "https://wap.tlclw.com/%s" % rid}
    try:
        _st, j = _get_json(http, "https://wap.tlclw.com/api/ui/room/v1.0.0/live.ashx?" + urllib.parse.urlencode(params),
                           headers={"User-Agent": ua, "Referer": "https://wap.tlclw.com/"}, max_bytes=500_000)
        info = ((j or {}).get("data") or {}).get("roomInfo") or {}
    except Exception:
        return _fail(site, "畅聊直播接口请求异常")
    author = str(info.get("nickname") or "")
    if _to_int(info.get("live_stat")) != 1:
        return _fail(site, "畅聊主播当前未开播")
    flv_dom, hls_dom = "", ""
    try:
        _st, _f, html = http.get_text(url, headers={"User-Agent": ua, "Referer": "https://wap.tlclw.com/"}, max_bytes=1_500_000)
        m = re.search(r"var config = (.*?)config\.webskins", html or "", re.S)
        if m:
            cfg = json.loads(m.group(1).rsplit(";", 1)[0].strip())
            flv_dom = str(cfg.get("domainpullstream_flv") or "")
            hls_dom = str(cfg.get("domainpullstream_hls") or "")
    except Exception:
        pass
    live_id = str(info.get("liveID") or "")
    flv = [flv_dom.rstrip("/") + "/%s.flv" % live_id] if flv_dom and live_id else []
    hls = [hls_dom.rstrip("/") + "/%s.m3u8" % live_id] if hls_dom and live_id else []
    return _live(site, author=author, hls=hls, flv=flv, referer=url, origin="https://wap.tlclw.com",
                 ua=ua, engine="changliao_dlr_live", vid=rid)


def _live_yingke(url, ctx):
    site = "yingke"
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/115.0"
    http = ctx.http(referer="https://www.inke.cn/", cookie=ctx.cookie)
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query or {})
    uid = (q.get("uid") or [""])[0]
    live_id = (q.get("id") or [""])[0]
    if not uid or not live_id:
        return _fail(site, "无法从链接识别映客 uid/id")
    params = {"uid": uid, "id": live_id, "_t": str(int(time.time()))}
    try:
        _st, j = _get_json(http, "https://webapi.busi.inke.cn/web/live_share_pc?" + urllib.parse.urlencode(params),
                           headers={"User-Agent": ua, "Referer": "https://www.inke.cn/"}, max_bytes=500_000)
    except Exception:
        return _fail(site, "映客直播接口请求异常")
    data = (j or {}).get("data") if isinstance(j, dict) else None
    if not isinstance(data, dict):
        return _fail(site, "映客直播接口未返回数据")
    author = str((((data.get("media_info") or {}).get("nick")) or ""))
    if _to_int(data.get("status")) != 1:
        return _fail(site, "映客主播当前未开播")
    addr = (data.get("live_addr") or [{}])[0]
    if not isinstance(addr, dict):
        addr = {}
    return _live(site, author=author, hls=[str(addr.get("hls_stream_addr") or "")],
                 flv=[str(addr.get("stream_addr") or "")], referer=url,
                 origin="https://www.inke.cn", ua=ua, engine="yingke_dlr_live", vid=live_id)


def _live_yinbo(url, ctx):
    site = "yinbo"
    ua = "ios/7.830 (ios 17.0; ; iPhone 15 (A2846/A3089/A3090/A3092))"
    http = ctx.http(referer="https://live.ybw1666.com/", cookie=ctx.cookie, ua=ua)
    rid = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    if not rid:
        return _fail(site, "无法从链接识别音播直播房间号")
    params = {"roomidx": rid, "currentUrl": "https://wap.ybw1666.com/%s" % rid}
    try:
        _st, j = _get_json(http, "https://wap.ybw1666.com/api/ui/room/v1.0.0/live.ashx?" + urllib.parse.urlencode(params),
                           headers={"User-Agent": ua, "Referer": "https://live.ybw1666.com/"}, max_bytes=500_000)
        info = ((j or {}).get("data") or {}).get("roomInfo") or {}
    except Exception:
        return _fail(site, "音播直播接口请求异常")
    author = str(info.get("nickname") or "")
    if _to_int(info.get("live_stat")) != 1:
        return _fail(site, "音播主播当前未开播")
    flv_dom, hls_dom = "", ""
    try:
        _st, _f, html = http.get_text(url, headers={"User-Agent": ua, "Referer": "https://live.ybw1666.com/"}, max_bytes=1_500_000)
        m = re.search(r"var config = (.*?)config\.webskins", html or "", re.S)
        if m:
            cfg = json.loads(m.group(1).rsplit(";", 1)[0].strip())
            flv_dom = str(cfg.get("domainpullstream_flv") or "")
            hls_dom = str(cfg.get("domainpullstream_hls") or "")
    except Exception:
        pass
    live_id = str(info.get("liveID") or "")
    flv = [flv_dom.rstrip("/") + "/%s.flv" % live_id] if flv_dom and live_id else []
    hls = [hls_dom.rstrip("/") + "/%s.m3u8" % live_id] if hls_dom and live_id else []
    return _live(site, author=author, hls=hls, flv=flv, referer=url, origin="https://live.ybw1666.com",
                 ua=ua, engine="yinbo_dlr_live", vid=rid)


def _live_zhihu(url, ctx):
    site = "zhihu"
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/115.0"
    http = ctx.http(referer="https://www.zhihu.com/", cookie=ctx.cookie)
    headers = {"User-Agent": ua, "Referer": "https://www.zhihu.com/"}
    live_page = url
    if "people/" in url:
        uid = url.split("people/", 1)[1].split("?")[0].strip("/")
        try:
            _st, j = _get_json(http, "https://api.zhihu.com/people/%s/profile?profile_new_version=" % uid,
                               headers=headers, max_bytes=600_000)
            live_page = str(((((j or {}).get("drama") or {}).get("living_theater") or {}).get("theater_url")) or "")
        except Exception:
            live_page = ""
        if not live_page:
            return _fail(site, "知乎用户当前没有直播")
    web_id = live_page.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    try:
        _st, _f, html = http.get_text(live_page, headers=headers, max_bytes=2_000_000)
    except Exception:
        return _fail(site, "知乎直播页面请求异常")
    m = re.search(r'<script id="js-initialData" type="text/json">(.*?)</script>', html or "", re.S)
    if not m:
        return _fail(site, "知乎直播页面未找到初始数据")
    try:
        j = json.loads(m.group(1))
        ld = j["initialState"]["theater"]["theaters"][web_id]
    except Exception:
        return _fail(site, "知乎直播数据解析失败")
    author = str((((ld.get("actor") or {}).get("name")) or ""))
    drama = ld.get("drama") if isinstance(ld.get("drama"), dict) else {}
    if _to_int(drama.get("status")) != 1:
        return _fail(site, "知乎主播当前未开播")
    pi = drama.get("playInfo") if isinstance(drama.get("playInfo"), dict) else {}
    return _live(site, title=str(ld.get("theme") or ""), author=author,
                 hls=[str(pi.get("hlsUrl") or "")], flv=[str(pi.get("playUrl") or "")],
                 referer=live_page, origin="https://www.zhihu.com", ua=ua,
                 engine="zhihu_dlr_live", vid=web_id)


def _haixiu_ajax_sign(params):
    ordered = sorted((k, str(v)) for k, v in params.items() if str(v) != "")
    qs = "&".join("%s=%s" % (k, v) for k, v in ordered)
    return hashlib.md5((qs + "1eha12h5").encode("utf-8")).hexdigest()


def _live_haixiu(url, ctx):
    site = "haixiu"
    rid = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    if not rid:
        return _fail(site, "无法从链接识别嗨秀/乐嗨直播间号")
    ua = "ios/7.830 (ios 17.0; ; iPhone 15 (A2846/A3089/A3090/A3092))"
    is_hx = "haixiutv" in url
    origin = "https://www.haixiutv.com" if is_hx else "https://www.lehaitv.com"
    http = ctx.http(referer=origin + "/", cookie=ctx.cookie, ua=ua)
    token = ("pLXSC%252FXJ0asc1I21tVL5FYZhNJn2Zg6d7m94umCnpgL%252BuVm31GQvyw%253D%253D" if is_hx
             else "s7FUbTJ%252BjILrR7kicJUg8qr025ZVjd07DAnUQd8c7g%252Fo4OH9pdSX6w%253D%253D")
    params = {"accessToken": token, "tku": "3000006", "c": "10138100100000", "_st1": int(time.time() * 1000)}
    ajax_data = _haixiu_ajax_sign(params)
    params["accessToken"] = urllib.parse.unquote(urllib.parse.unquote(token))
    params["_ajaxData1"] = ajax_data
    params["_"] = int(time.time() * 1000)
    host = "service.haixiutv.com" if is_hx else "service.lehaitv.com"
    api = "https://%s/v2/room/%s/media/advanceInfoRoom?%s" % (host, rid, urllib.parse.urlencode(params))
    try:
        _st, j = _get_json(http, api, headers={"User-Agent": ua, "Referer": origin + "/", "Origin": origin}, max_bytes=500_000)
    except Exception:
        return _fail(site, "嗨秀/乐嗨接口请求异常")
    data = (j or {}).get("data") if isinstance(j, dict) else None
    if not isinstance(data, dict):
        return _fail(site, "嗨秀/乐嗨接口未返回数据")
    if _to_int(data.get("live_status")) != 1:
        return _fail(site, "嗨秀/乐嗨主播当前未开播")
    flv_u = str(data.get("media_url_web") or "")
    hls_u = str(data.get("media_url_web_hls") or data.get("media_url_hls") or "")
    if not hls_u and ".flv" in flv_u:
        hls_u = flv_u.replace(".flv", ".m3u8")
    return _live(site, author=str(data.get("nickname") or ""), hls=[hls_u], flv=[flv_u],
                 referer=url, origin=origin, ua=ua, engine="haixiu_dlr_live", vid=rid)


def _live_vvxqiu(url, ctx):
    site = "vvxqiu"
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query or {})
    rid = (q.get("roomId") or q.get("roomid") or [""])[0]
    if not rid:
        m = re.search(r"roomId=([^&]+)", url)
        rid = m.group(1) if m else ""
    if not rid:
        return _fail(site, "无法从链接识别 VV 星球房间号")
    ua = "ios/7.830 (ios 17.0; ; iPhone 15 (A2846/A3089/A3090/A3092))"
    http = ctx.http(referer="https://h5webcdn-pro.vvxqiu.com/", cookie=ctx.cookie, ua=ua)
    headers = {"User-Agent": ua, "Origin": "https://h5webcdn-pro.vvxqiu.com",
               "Referer": "https://h5webcdn-pro.vvxqiu.com/"}
    author = ""
    try:
        _st, j = _get_json(http, "https://h5p.vvxqiu.com/activity-center/fanclub/activity/captain/banner?roomId=%s&product=vvstar" % rid,
                           headers=headers, max_bytes=400_000)
        author = str((((j or {}).get("data") or {}).get("anchorName")) or "")
        if not author:
            p = {"sessionId": "", "userId": "", "product": "vvstar", "tickToken": "", "roomId": rid}
            _st, j2 = _get_json(http, "https://h5p.vvxqiu.com/activity-center/halloween2023/banner?" + urllib.parse.urlencode(p),
                                headers=headers, max_bytes=400_000)
            author = str((((((j2 or {}).get("data") or {}).get("memberVO") or {}).get("memberName")) or ""))
    except Exception:
        pass
    m3u8 = "https://liveplay-pro.wasaixiu.com/live/1400442770_%s_%s_single.m3u8" % (rid, rid[2:])
    hls = []
    try:
        _st, _f, txt = http.get_text(m3u8, headers=headers, max_bytes=200_000)
        if txt and "Not Found" not in txt:
            hls.append(m3u8)
    except Exception:
        pass
    if not hls:
        return _fail(site, "VV 星球主播当前未开播")
    return _live(site, author=author, hls=hls, referer=url, origin="https://h5webcdn-pro.vvxqiu.com",
                 ua=ua, engine="vvxqiu_dlr_live", vid=rid)


def _live_pplive(url, ctx):
    site = "pplive"
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query or {})
    rid = (q.get("anchorUid") or q.get("anchoruid") or [""])[0]
    if not rid:
        m = re.search(r"anchorUid=([^&]+)", url)
        rid = m.group(1) if m else ""
    if not rid:
        return _fail(site, "无法从链接识别漂漂/花猫直播主播 ID")
    ua = "ios/7.830 (ios 17.0; ; iPhone 15 (A2846/A3089/A3090/A3092))"
    is_cat = "catshow" in url
    origin = "https://h.catshow168.com" if is_cat else "https://m.pp.weimipopo.com"
    api = "https://api.catshow168.com/live/preview" if is_cat else "https://api.pp.weimipopo.com/live/preview"
    http = ctx.http(referer=origin + "/", cookie=ctx.cookie, ua=ua)
    try:
        _st, _f, _hd, raw = http.post(api, json_body={"inviteUuid": "", "anchorUuid": rid},
                                      headers={"User-Agent": ua, "Origin": origin, "Referer": origin + "/",
                                               "Content-Type": "application/json"}, max_bytes=400_000)
        j = json.loads(raw.decode("utf-8", "replace")) if raw else None
    except Exception:
        return _fail(site, "漂漂/花猫直播接口请求异常")
    data = (j or {}).get("data") if isinstance(j, dict) else None
    if not isinstance(data, dict):
        return _fail(site, "漂漂/花猫直播接口未返回数据")
    if not data.get("living"):
        return _fail(site, "漂漂/花猫主播当前未开播")
    u = str(data.get("pullUrl") or "")
    hls = [u] if ".m3u8" in u.lower() else []
    flv = [u] if u and ".m3u8" not in u.lower() else []
    return _live(site, author=str(data.get("name") or ""), hls=hls, flv=flv, referer=url,
                 origin=origin, ua=ua, engine="pplive_dlr_live", vid=rid)


def _live_sixroom(url, ctx):
    site = "sixroom"
    rid_raw = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    if not rid_raw:
        return _fail(site, "无法从链接识别六间房房间号")
    ua = "ios/7.830 (ios 17.0; ; iPhone 15 (A2846/A3089/A3090/A3092))"
    http = ctx.http(referer="https://ios.6.cn/?ver=8.0.3&build=4", cookie=ctx.cookie, ua=ua)
    try:
        _st, _f, html = http.get_text("https://v.6.cn/%s" % rid_raw, headers={"User-Agent": ua}, max_bytes=1_500_000)
    except Exception:
        return _fail(site, "六间房页面请求异常")
    m = re.search(r"rid:\s*'(.*?)',\s*roomid", html or "", re.S)
    if not m:
        return _fail(site, "六间房页面未找到 rid")
    rid = m.group(1)
    form = {"av": "3.1", "encpass": "", "logiuid": "", "project": "v6iphone", "rate": "1", "rid": "", "ruid": rid}
    try:
        _st, _f, _hd, raw = http.post("https://v.6.cn/coop/mobile/index.php?padapi=coop-mobile-inroom.php",
                                      form=form, headers={"User-Agent": ua, "Referer": "https://v.6.cn/%s" % rid_raw},
                                      max_bytes=500_000)
        j = json.loads(raw.decode("utf-8", "replace")) if raw else None
    except Exception:
        j = None
    content = (j or {}).get("content") if isinstance(j, dict) else None
    if not isinstance(content, dict):
        return _fail(site, "六间房接口未返回数据")
    author = str(((content.get("roominfo") or {}).get("alias")) or "")
    flv_title = str(((content.get("liveinfo") or {}).get("flvtitle")) or "")
    if not flv_title:
        return _fail(site, "六间房主播当前未开播")
    flv_u = "https://wlive.6rooms.com/httpflv/%s.flv" % flv_title
    return _live(site, author=author, flv=[flv_u], referer=url, origin="https://www.6.cn",
                 ua=ua, engine="sixroom_dlr_live", vid=rid)


def _taobao_sign(pre_sign):
    return hashlib.md5(pre_sign.encode("utf-8")).hexdigest()


def _live_taobao(url, ctx):
    site = "taobao"
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/115.0"
    http = ctx.http(referer="https://huodong.m.taobao.com/", cookie=ctx.cookie)
    headers = {"User-Agent": ua, "Referer": "https://huodong.m.taobao.com/"}
    cookie = ctx.cookie or ""
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query or {})
    live_id = (q.get("id") or [""])[0]
    if not live_id:
        try:
            _st, _f, html = http.get_text(url, headers=headers, max_bytes=1_500_000)
            m = re.search(r"var url = '(.*?)';", html or "")
            if m:
                live_id = (urllib.parse.parse_qs(urllib.parse.urlsplit(m.group(1)).query or {}).get("id") or [""])[0]
        except Exception:
            pass
    if not live_id:
        return _fail(site, "无法从淘宝链接识别直播 ID")
    if "_m_h5_tk" not in cookie:
        return _fail(site, "淘宝直播需要登录 Cookie（_m_h5_tk）")
    params = {"jsv": "2.7.0", "appKey": "12574478", "t": str(int(time.time() * 1000)), "sign": "",
              "AntiFlood": "true", "AntiCreep": "true", "api": "mtop.mediaplatform.live.livedetail",
              "v": "4.0", "preventFallback": "true", "type": "jsonp", "dataType": "jsonp",
              "callback": "mtopjsonp1", "data": '{"liveId":"%s","creatorId":null}' % live_id}
    for _ in range(2):
        mt = re.search(r"_m_h5_tk=([^;]+)", cookie)
        if not mt:
            return _fail(site, "淘宝 Cookie 缺少 _m_h5_tk")
        t13 = int(time.time() * 1000)
        pre = "%s&%s&%s&%s" % (mt.group(1).split("_")[0], t13, "12574478", params["data"])
        params["sign"] = _taobao_sign(pre)
        params["t"] = t13
        api = "https://h5api.m.taobao.com/h5/mtop.mediaplatform.live.livedetail/4.0/?" + urllib.parse.urlencode(params)
        try:
            _st, _f, hd, raw = http.get_bytes(api, headers=headers, max_bytes=600_000)
        except Exception:
            return _fail(site, "淘宝直播接口请求异常")
        m = re.search(r"\{.*\}", raw.decode("utf-8", "replace") if raw else "", re.S)
        j = None
        if m:
            try:
                j = json.loads(m.group(0))
            except Exception:
                j = None
        ret = (j or {}).get("ret") or []
        if isinstance(ret, list) and ret and "SUCCESS" in str(ret[0]):
            data = (j or {}).get("data") if isinstance(j.get("data"), dict) else {}
            author = str((((data.get("broadCaster") or {}).get("accountName")) or ""))
            if str(data.get("streamStatus")) != "1":
                return _fail(site, "淘宝主播当前未开播")
            title = str(data.get("title") or "")
            hls, flv = [], []
            rank_map = {"lld": 0, "ld": 1, "md": 2, "hd": 3, "ud": 4}
            items = [x for x in (data.get("liveUrlList") or []) if isinstance(x, dict)]
            items.sort(key=lambda x: rank_map.get(str(x.get("definition") or x.get("newDefinition") or "").lower(), -1),
                       reverse=True)
            for item in items:
                u = str(item.get("url") or item.get("playUrl") or "")
                if u:
                    (hls if ".m3u8" in u.lower() else flv).append(u)
            return _live(site, title=title, author=author, hls=hls, flv=flv, referer=url,
                         origin="https://www.taobao.com", ua=ua, engine="taobao_dlr_live", vid=live_id)
        # 刷新 _m_h5_tk / _m_h5_tk_enc（保留其它 Cookie）
        try:
            sc = (hd.get("Set-Cookie") if hd is not None else "") or ""
            tk = re.search(r"_m_h5_tk=([^;]+)", sc)
            if tk:
                http.add_cookie("_m_h5_tk", tk.group(1))
            enc = re.search(r"_m_h5_tk_enc=([^;]+)", sc)
            if enc:
                http.add_cookie("_m_h5_tk_enc", enc.group(1))
            cookie = http.cookie_string() or cookie
        except Exception:
            pass
    return _fail(site, "淘宝直播接口未返回成功结果（请更新登录 Cookie）")


def _live_jd(url, ctx):
    site = "jd"
    ua = "ios/7.830 (ios 17.0; ; iPhone 15 (A2846/A3089/A3090/A3092))"
    http = ctx.http(referer="https://lives.jd.com/", cookie=ctx.cookie, ua=ua)
    headers = {"User-Agent": ua, "Origin": "https://lives.jd.com", "Referer": "https://lives.jd.com/",
               "x-referer-page": "https://lives.jd.com/"}
    try:
        _st, final, _h = http.get_text(url, headers=headers, max_bytes=800_000)
    except Exception:
        final = url
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(final).query or {})
    if not q:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query or {})
    author_id = (q.get("authorId") or [""])[0]
    live_id = ""
    author = ""
    if not author_id:
        # 浏览器/urllib 请求会丢掉 # 片段，必须同时检查原始链接与跳转后链接的 fragment
        frag = urllib.parse.urlsplit(final).fragment or urllib.parse.urlsplit(url).fragment
        fm = re.match(r"^/?([^?/]+)(?:\?(.*))?$", frag or "")
        if not fm:
            return _fail(site, "无法从京东链接识别直播间")
        live_id = urllib.parse.unquote(fm.group(1)).strip()
        fq = urllib.parse.parse_qs(fm.group(2) or "")
        if not author_id:
            author_id = (fq.get("authorId") or [""])[0]
        if not live_id:
            return _fail(site, "无法从京东链接识别直播间")
        author = "jd_%s" % live_id
    if author_id:
        try:
            _st, _f, _hd, raw = http.post(
                "https://api.m.jd.com/talent_head_findTalentMsg",
                form={"functionId": "talent_head_findTalentMsg", "appid": "dr_detail",
                      "body": json.dumps({"authorId": author_id, "monitorSource": "1", "userId": ""})},
                headers=headers, max_bytes=500_000)
            j = json.loads(raw.decode("utf-8", "replace")) if raw else None
        except Exception:
            j = None
        res = (j or {}).get("result") if isinstance(j, dict) else None
        if not isinstance(res, dict):
            return _fail(site, "京东主播信息接口未返回数据")
        author = str(res.get("talentName") or author_id)
        lj = res.get("livingRoomJump")
        if not isinstance(lj, dict) or not ((lj.get("params") or {}).get("id")):
            return _fail(site, "京东主播当前未开播")
        live_id = str(lj["params"]["id"])
    if not live_id:
        return _fail(site, "无法从京东链接识别直播间")
    body = json.dumps({"liveId": live_id})
    api = "https://api.m.jd.com/client.action?" + urllib.parse.urlencode(
        {"body": body, "functionId": "getImmediatePlayToM", "appid": "h5-live"})
    try:
        _st, j = _get_json(http, api, headers=headers, max_bytes=600_000)
    except Exception:
        return _fail(site, "京东直播接口请求异常")
    data = (j or {}).get("data") if isinstance(j, dict) else None
    if not isinstance(data, dict) or _to_int(data.get("status")) != 1:
        return _fail(site, "京东主播当前未开播")
    title = ""
    if author_id:
        try:
            _st, _f, _hd, raw2 = http.post(
                "https://api.m.jd.com/jdTalentContentList",
                form={"functionId": "jdTalentContentList", "appid": "dr_detail",
                      "body": json.dumps({"authorId": author_id, "type": 1, "userId": "", "page": 1,
                                          "offset": "-1", "monitorSource": "1", "pageSize": 1})},
                headers=headers, max_bytes=400_000)
            j2 = json.loads(raw2.decode("utf-8", "replace")) if raw2 else None
            content = (((j2 or {}).get("result") or {}).get("content")) if isinstance(j2, dict) else None
            if isinstance(content, list) and content and isinstance(content[0], dict):
                title = str(content[0].get("title") or "")
        except Exception:
            pass
    return _live(site, title=title, author=author, hls=[str(data.get("h5VideoUrl") or "")],
                 flv=[str(data.get("videoUrl") or "")], referer=url, origin="https://lives.jd.com",
                 ua=ua, engine="jd_dlr_live", vid=live_id)


def _live_faceit(url, ctx):
    site = "faceit"
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/115.0"
    http = ctx.http(referer="https://www.faceit.com/", cookie=ctx.cookie)
    m = re.search(r"/players/(.*?)/stream", url)
    if not m:
        return _fail(site, "无法从 Faceit 链接识别玩家昵称")
    nickname = m.group(1)
    headers = {"User-Agent": ua, "Referer": url, "faceit-referer": "web-next"}
    try:
        _st, j = _get_json(http, "https://www.faceit.com/api/users/v1/nicknames/%s" % urllib.parse.quote(nickname, safe=""),
                           headers=headers, max_bytes=400_000)
        uid = str((((j or {}).get("payload") or {}).get("id")) or "")
        if not uid:
            return _fail(site, "Faceit 用户不存在")
        _st, j2 = _get_json(http, "https://www.faceit.com/api/stream/v1/streamings?userId=%s" % uid,
                            headers=headers, max_bytes=500_000)
        arr = (j2 or {}).get("payload") or []
        if not arr or not isinstance(arr[0], dict):
            return _fail(site, "Faceit 用户未绑定直播平台")
        info = arr[0]
        platform = str(info.get("platform") or "").lower()
        anchor_id = str(info.get("platformId") or "")
        anchor = str(info.get("userNickname") or nickname)
    except Exception:
        return _fail(site, "Faceit 直播信息接口请求异常")
    if platform == "twitch":
        from overseas_extractors import _live_twitch
        res = _live_twitch("https://www.twitch.tv/%s" % anchor_id, ctx)
        if isinstance(res, dict) and res.get("ok"):
            res["site"] = site
            res["author"] = anchor
            res["engine"] = "faceit_dlr_live"
        return res
    return _fail(site, "Faceit 该用户绑定的平台（%s）暂不直接支持" % (platform or "未知"))


def _live_migu(url, ctx):
    site = "migu"
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0 Safari/537.36 Edg/121.0"
    http = ctx.http(referer="https://www.miguvideo.com/", cookie=ctx.cookie)
    headers = {"User-Agent": ua, "Origin": "https://www.miguvideo.com", "Referer": "https://www.miguvideo.com/",
               "appCode": "miguvideo_default_www", "appId": "miguvideo", "channel": "H5"}
    web_id = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    if not web_id:
        return _fail(site, "无法从链接识别咪咕直播 ID")
    try:
        _st, j = _get_json(http, "https://vms-sc.miguvideo.com/vms-match/v6/staticcache/basic/basic-data/%s/miguvideo" % web_id,
                           headers=headers, max_bytes=500_000)
    except Exception:
        return _fail(site, "咪咕直播基本信息接口请求异常")
    body = (j or {}).get("body") if isinstance(j, dict) else None
    if not isinstance(body, dict):
        return _fail(site, "咪咕直播基本信息接口未返回数据")
    author = str(body.get("title") or "")
    title = "%s-%s" % (body.get("title") or "", body.get("detailPageTitle") or "")
    pid = body.get("pId")
    if not pid:
        return _fail(site, "咪咕直播间不存在或未开播")
    params = {"contId": pid, "rateType": "3", "clientId": str(uuid.uuid4()), "timestamp": int(time.time() * 1000),
              "flvEnable": "true", "xh265": "false", "chip": "mgwww", "channelId": ""}
    try:
        _st, j2 = _get_json(http, "https://webapi.miguvideo.com/gateway/playurl/v3/play/playurl?" + urllib.parse.urlencode(params),
                            headers=headers, max_bytes=600_000)
        b2 = (j2 or {}).get("body") if isinstance(j2, dict) else None
        if not isinstance(b2, dict):
            return _fail(site, "咪咕播放地址接口未返回数据")
        cur = str((((b2.get("content") or {})).get("currentLive")) or "")
        if cur != "1":
            return _fail(site, "咪咕主播当前未开播")
        src = str((((b2.get("urlInfo") or {})).get("url")) or "")
    except Exception:
        return _fail(site, "咪咕播放地址接口请求异常")
    if not src:
        return _fail(site, "咪咕播放地址为空")
    # 不附加 WASM ddCalcu 先尝试直接播放；若为 m3u8 则跟随重定向
    hls, flv = [], []
    if ".m3u8" in src:
        try:
            _st, final, _h = http.get_text(src, headers=headers, max_bytes=200_000)
            hls.append(final or src)
        except Exception:
            hls.append(src)
    else:
        flv.append(src)
    return _live(site, title=title, author=author, hls=hls, flv=flv, referer=url,
                 origin="https://www.miguvideo.com", ua=ua, engine="migu_dlr_live", vid=str(pid))


def _live_lianjie(url, ctx):
    site = "lianjie"
    rid = url.split("?")[0].rstrip("/").rsplit("lailianjie.com/", 1)[-1]
    if not rid:
        return _fail(site, "无法从链接识别连接直播房间号")
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0 Safari/537.36 Edg/121.0"
    http = ctx.http(referer=url, cookie=ctx.cookie)
    try:
        _st, j = _get_json(http, "https://api.lailianjie.com/ApiServices/service/live/getRoomInfo?&_$t=&_sign=&roomNumber=%s" % rid,
                           headers={"User-Agent": ua}, max_bytes=400_000)
    except Exception:
        return _fail(site, "连接直播接口请求异常")
    data = (j or {}).get("data") if isinstance(j, dict) else None
    if not isinstance(data, dict):
        return _fail(site, "连接直播接口未返回数据")
    author = str(data.get("nickname") or "")
    if _to_int(data.get("isonline")) != 1:
        return _fail(site, "连接直播主播当前未开播")
    v = str(data.get("videoUrl") or "")
    if "webrtc://" not in v:
        return _fail(site, "连接直播未返回 webrtc 地址")
    https = "https://" + v.split("webrtc://", 1)[1]
    flv = https.replace("?", ".flv?") if "?" in https else https + ".flv"
    hls = https.replace("?", ".m3u8?") if "?" in https else https + ".m3u8"
    return _live(site, title=str(data.get("defaultRoomTitle") or ""), author=author, hls=[hls], flv=[flv],
                 referer=url, origin="https://show.lailianjie.com", ua=ua, engine="lianjie_dlr_live", vid=rid)


def _live_laixiu(url, ctx):
    site = "laixiu"
    m = re.search(r"(?:roomId|anchorId)=([^&]+)", url)
    rid = m.group(1) if m else ""
    if not rid:
        return _fail(site, "无法从链接识别来秀直播间号")
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0 Safari/537.36 Edg/138.0"
    now = int(time.time() * 1000)
    imei = uuid.uuid4().hex
    input_str = "web%s%d%s" % (imei, now, "kk792f28d6ff1f34ec702c08626d454b39pro")
    req_id = hashlib.md5(input_str.encode("utf-8")).hexdigest()
    headers = {"User-Agent": ua, "mobileModel": "web", "timestamp": str(now), "loginType": "2",
               "versionCode": "10003", "imei": imei, "requestId": req_id, "channel": "9",
               "version": "1.0.0", "os": "web", "platform": "WEB", "Origin": "https://www.imkktv.com",
               "Referer": "https://www.imkktv.com/"}
    http = ctx.http(referer="https://www.imkktv.com/", cookie=ctx.cookie)
    try:
        _st, j = _get_json(http, "https://api.imkktv.com/liveroom/getShareLiveVideo?roomId=%s" % rid,
                           headers=headers, max_bytes=400_000)
    except Exception:
        return _fail(site, "来秀直播接口请求异常")
    data = (j or {}).get("data") if isinstance(j, dict) else None
    if not isinstance(data, dict):
        return _fail(site, "来秀直播接口未返回数据")
    if _to_int(data.get("playStatus"), -1) != 0:
        return _fail(site, "来秀主播当前未开播")
    flv_u = str(data.get("playUrl") or "")
    hls_u = flv_u.replace(".flv", ".m3u8") if ".flv" in flv_u else ""
    return _live(site, author=str(data.get("nickname") or ""), hls=[hls_u], flv=[flv_u],
                 referer=url, origin="https://www.imkktv.com", ua=ua,
                 engine="laixiu_dlr_live", vid=rid)


def _live_kuaishou(url, ctx):
    site = "kuaishou"
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/115.0"
    http = ctx.http(referer="https://live.kuaishou.com/", cookie=ctx.cookie)
    headers = {"User-Agent": ua, "Referer": url, "Accept-Language": "zh-CN,zh;q=0.9"}
    hls, flv, author, title = [], [], "", ""
    # 新版 /u/<eid> 接口
    if "/u/" in url:
        try:
            eid = url.split("/u/", 1)[1].split("?")[0].strip("/")
            if not eid:
                return _fail(site, "无法从快手链接识别主播 ID")
            mua = "ios/7.830 (ios 17.0; ; iPhone 15 (A2846/A3089/A3090/A3092))"
            ck = ctx.cookie or ""
            if "did=" not in ck:
                ck = (ck.rstrip("; ") + "; " if ck else "") + "did=web_e988652e11b545469633396abe85a89f; didv=1796004001000"
            _st, _f, _hd, raw = http.post(
                "https://livev.m.chenzhongtech.com/rest/k/live/byUser?kpn=GAME_ZONE&captchaToken=",
                json_body={"source": 5, "eid": eid, "shareMethod": "card", "clientType": "WEB_OUTSIDE_SHARE_H5"},
                headers={"User-Agent": mua, "Referer": url, "Cookie": ck},
                max_bytes=600_000)
            j = json.loads(raw.decode("utf-8", "replace")) if raw else None
            ls = (j or {}).get("liveStream") if isinstance(j, dict) else None
            if isinstance(ls, dict) and ls.get("living"):
                author = str(((ls.get("user") or {}).get("user_name")) or "")

                def _collect_groups(src_list):
                    out = []
                    if not isinstance(src_list, list):
                        return out
                    for grp in src_list:
                        if isinstance(grp, dict):
                            for it in grp.get("urls") or []:
                                if isinstance(it, dict) and it.get("url"):
                                    u = str(it["url"]).strip()
                                    if u.startswith(("http://", "https://")):
                                        out.append(u)
                        elif isinstance(grp, str) and grp.startswith(("http://", "https://")):
                            out.append(grp)
                    return out

                hls.extend(_collect_groups(ls.get("multiResolutionHlsPlayUrls")))
                flv.extend(_collect_groups(ls.get("multiResolutionPlayUrls")))
                hp = str(ls.get("hlsPlayUrl") or "").strip()
                if hp.startswith(("http://", "https://")):
                    hls.append(hp)
                for it in (ls.get("playUrls") if isinstance(ls.get("playUrls"), list) else []):
                    if isinstance(it, dict) and it.get("url"):
                        u = str(it["url"]).strip()
                        if u.startswith(("http://", "https://")):
                            flv.append(u)
                    elif isinstance(it, str) and it.startswith(("http://", "https://")):
                        flv.append(it)
        except Exception:
            pass
    if not hls and not flv:
        try:
            _st, _f, html = http.get_text(url, headers=headers, max_bytes=2_500_000)
        except Exception:
            html = ""
        m = re.search(r"<script>window\.__INITIAL_STATE__=(.*?);\(function\(\)\{var s;", html or "", re.S)
        if m:
            try:
                raw_j = m.group(1)
                pm = re.search(r'(\{"liveStream".*?),"gameInfo', raw_j)
                if pm:
                    pl = json.loads(pm.group(1) + "}")
                    author = str(((pl.get("author") or {}).get("name")) or "")
                    ls = pl.get("liveStream") if isinstance(pl.get("liveStream"), dict) else {}
                    pu = ls.get("playUrls") if isinstance(ls.get("playUrls"), dict) else {}
                    reps = None
                    if "h264" in pu and isinstance(pu["h264"], dict):
                        reps = ((pu["h264"].get("adaptationSet") or {}).get("representation"))
                    elif (isinstance(ls.get("playUrls"), list) and ls["playUrls"]
                          and isinstance(ls["playUrls"][0], dict)):
                        reps = (((ls["playUrls"][0].get("adaptationSet") or {}).get("representation")))
                    for rep in reps or []:
                        if not isinstance(rep, dict):
                            continue
                        u = str(rep.get("url") or "")
                        if u:
                            if ".m3u8" in u.lower():
                                hls.append(u)
                            else:
                                flv.append(u)
            except Exception:
                pass
        if not (hls or flv) and html:
            streams = _streams_from_html(html, url, referer=url, origin="https://live.kuaishou.com")
            for s in streams:
                (hls if s.get("ext") == ".m3u8" else flv).append(s.get("url"))
    if not (hls or flv):
        return _fail(site, "快手直播未返回播放流（可能未开播或需要登录 Cookie）")
    return _live(site, title=title, author=author, hls=hls, flv=flv, referer=url,
                 origin="https://live.kuaishou.com", ua=ua, engine="kuaishou_dlr_live")


def _live_soop_legacy(url, ctx):
    """SOOP/Play（sooplive.co.kr 本土站）：DLR 传统接口 + 19+ Cookie 支持。"""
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
    if not bj_id and host.endswith("sooplive.com"):
        return None
    if not bj_id:
        return _fail(site, "无法从链接识别 SOOP 主播 ID")
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/119.0"
    http = ctx.http(referer="https://m.sooplive.co.kr/", cookie=ctx.cookie)
    headers = {"User-Agent": ua, "Referer": "https://m.sooplive.co.kr/", "Origin": "https://play.sooplive.co.kr"}
    # 1) 移动端 watch 接口
    try:
        _st, _f, _hd, raw = http.post("https://api.m.sooplive.co.kr/broad/a/watch",
                                      form={"bj_id": bj_id, "broad_no": "", "agent": "web", "confirm_adult": "true",
                                            "player_type": "webm", "mode": "live"}, headers=headers, max_bytes=500_000)
        j = json.loads(raw.decode("utf-8", "replace")) if raw else None
    except Exception:
        j = None
    data = (j or {}).get("data") if isinstance(j, dict) else None
    if isinstance(data, dict):
        author = str(data.get("user_nick") or "")
        if data.get("bj_id"):
            author = "%s-%s" % (author, data.get("bj_id"))
        if isinstance(j, dict) and _to_int(j.get("result"), 0) == 1 and author:
            broad_no = str(data.get("broad_no") or "")
            aid = str(data.get("hls_authentication_key") or "")
            try:
                _st2, jc = _get_json(http, "https://livestream-manager.sooplive.co.kr/broad_stream_assign.html?" +
                                     urllib.parse.urlencode({"return_type": "gcp_cdn", "use_cors": "false",
                                                             "cors_origin_url": "play.sooplive.co.kr",
                                                             "broad_key": "%s-common-master-hls" % broad_no,
                                                             "time": "8361.086329376785"}),
                                     headers=headers, max_bytes=400_000)
                view = str((jc or {}).get("view_url") or "")
            except Exception:
                view = ""
            if view:
                m3u8 = view + "?aid=" + aid
                hls = _expand_m3u8(http, m3u8, headers=headers)
                return _live(site, title="SOOP Live " + author, author=author, hls=hls,
                             referer=url, origin="https://play.sooplive.co.kr", ua=ua,
                             engine="soop_dlr_legacy_live", vid=bj_id)
        # 19+ 需要 Cookie
        if isinstance(j, dict) and _to_int(data.get("code"), 0) in (-3002, -3004):
            if not ctx.cookie:
                return _fail(site, "SOOP 该房间需要登录 Cookie（19+），请在浏览器登录后重试")
            if data.get("code") == -3004:
                # 用已有 Cookie 走 player_live_api 取 aid/bno
                pass
        if isinstance(data, dict) and _to_int(data.get("code"), 0) == -3001:
            return _fail(site, "SOOP 主播当前未开播")
    # 2) 传统 player_live_api + CDN assign
    try:
        form = {"bid": bj_id, "bno": "", "type": "aid", "pwd": (q.get("pwd") or [""])[0],
                "player_type": "html5", "stream_type": "common", "quality": "master",
                "mode": "landing", "from_api": "0", "is_revive": "false"}
        _st, _f, _hd, raw2 = http.post("https://live.sooplive.co.kr/afreeca/player_live_api.php?bjid=%s" % urllib.parse.quote(bj_id, safe=""),
                                       form=form, headers=headers, max_bytes=400_000)
        j2 = json.loads(raw2.decode("utf-8", "replace")) if raw2 else None
        aid = str((((j2 or {}).get("CHANNEL") or {}).get("AID")) or "")
        form["type"] = "info"
        _st, _f, _hd, raw3 = http.post("https://live.sooplive.co.kr/afreeca/player_live_api.php?bjid=%s" % urllib.parse.quote(bj_id, safe=""),
                                       form=form, headers=headers, max_bytes=400_000)
        j3 = json.loads(raw3.decode("utf-8", "replace")) if raw3 else None
        ch = (j3 or {}).get("CHANNEL") if isinstance(j3, dict) else {}
        bno = str((ch or {}).get("BNO") or "")
        author = "%s-%s" % ((ch or {}).get("BJNICK") or "", (ch or {}).get("BJID") or bj_id)
        if aid and bno:
            _st, jc = _get_json(http, "https://livestream-manager.sooplive.co.kr/broad_stream_assign.html?" +
                                 urllib.parse.urlencode({"return_type": "gcp_cdn", "use_cors": "false",
                                                         "cors_origin_url": "play.sooplive.co.kr",
                                                         "broad_key": "%s-common-master-hls" % bno,
                                                         "time": "8361.086329376785"}),
                                 headers=headers, max_bytes=400_000)
            view = str((jc or {}).get("view_url") or "")
            if view:
                m3u8 = view + "?aid=" + aid
                hls = _expand_m3u8(http, m3u8, headers=headers)
                return _live(site, title="SOOP Live " + author, author=author, hls=hls,
                             referer=url, origin="https://play.sooplive.co.kr", ua=ua,
                             engine="soop_dlr_legacy_live", vid=bj_id)
    except Exception:
        pass
    return _fail(site, "SOOP 主播当前未开播或接口未返回播放地址")


# ======================================================================
# 四、处理器注册与元数据（全部新站 + 已有站增强）
# ======================================================================
def _live_soop_all(url, ctx):
    """SOOP 全球站优先走原 DLR 全球接口，本土站优先走传统接口，互相兜底。"""
    from overseas_extractors import _live_soop
    try:
        host = (urllib.parse.urlsplit(str(url or "")).hostname or "").lower()
    except Exception:
        host = ""
    if host.endswith("sooplive.com"):
        res = _live_soop(url, ctx)
        if isinstance(res, dict) and res.get("ok"):
            return res
        leg = _live_soop_legacy(url, ctx)
        if isinstance(leg, dict) and leg.get("ok"):
            return leg
        return res
    leg = _live_soop_legacy(url, ctx)
    if isinstance(leg, dict) and leg.get("ok"):
        return leg
    res = _live_soop(url, ctx)
    if isinstance(res, dict) and res.get("ok"):
        return res
    return leg if isinstance(leg, dict) and leg.get("error") else res


VIDEO_HANDLERS = {
    # lux 新增（海外/成人/流媒体/台/越/图集）
    "eporner": _ex_eporner,
    "xvideos": _ex_xvideos,
    "streamtape": _ex_streamtape,
    "pornhub": _ex_ph_like,
    "udn": _ex_udn,
    "zingmp3": _ex_zingmp3,
    "pixivision": _ex_pixivision,
    # lux 新增（国内）
    "bcy": _ex_bcy,
    "geekbang": _ex_geekbang,
    "hupu": _ex_hupu,
    "tangdou": _ex_tangdou,
    "miaopai": _ex_miaopai,
    "xinpianchang": _ex_xinpianchang,
    "ximalaya": _ex_ximalaya,
    "yinyuetai": _ex_yinyuetai,
    # 已有站点补齐二级原生兜底
    "huya": _ex_huya_video,
    "netease": _ex_netease_music,
    "zhihu": _ex_zhihu,
    "douyu": _ex_douyu_video,
    "sina": _ex_sina,
    "xigua": _ex_ixigua,
    "mgtv": _ex_mgtv,
    "tencent": _ex_qq,
    "iqiyi": _ex_iqiyi,
    "youku": _ex_youku,
}

LIVE_HANDLERS = {
    "douyu": _live_douyu,
    "yy": _live_yy,
    "bilibili": _live_bilibili,
    "xiaohongshu": _live_xhs,
    "bigo": _live_bigo,
    "blued": _live_blued,
    "soop": _live_soop_all,
    "netease": _live_netease,
    "qiandurebo": _live_qiandurebo,
    "pandatv": _live_pandatv,
    "maoerfm": _live_maoerfm,
    "winktv": _live_winktv,
    "flextv": _live_flextv,
    "looklive": _live_looklive,
    "popkontv": _live_popkontv,
    "baidu_live": _live_baidu,
    "weibo": _live_weibo,
    "kugou": _live_kugou,
    "liveme": _live_liveme,
    "huajiao": _live_huajiao,
    "liuxing": _live_liuxing,
    "acfun": _live_acfun,
    "changliao": _live_changliao,
    "yingke": _live_yingke,
    "yinbo": _live_yinbo,
    "zhihu": _live_zhihu,
    "haixiu": _live_haixiu,
    "vvxqiu": _live_vvxqiu,
    "pplive": _live_pplive,
    "sixroom": _live_sixroom,
    "taobao": _live_taobao,
    "jd": _live_jd,
    "faceit": _live_faceit,
    "migu": _live_migu,
    "lianjie": _live_lianjie,
    "laixiu": _live_laixiu,
    "kuaishou": _live_kuaishou,
}


def _new_video_meta(zh, en, source, desc, verified="fixture", engine="yt-dlp"):
    return {"zh": zh, "en": en, "kind": "video", "verified": verified,
            "engine": engine, "fallback_engine": "native", "source": source, "desc": desc}


def _new_live_meta(zh, en, source, desc, verified="fixture", engine="native",
                   live_fallback=None):
    m = {"zh": zh, "en": en, "kind": "live", "verified": verified,
         "engine": "", "fallback_engine": "", "live_engine": engine,
         "source": source, "desc": desc}
    if live_fallback:
        m["live_fallback"] = True
    return m


ADAPTER_INFO = {
    # --- lux 海外/其他新增 ---
    "eporner": _new_video_meta(
        "Eporner", "Eporner", "lux eporner（.dloaddivcol 下载表）",
        "解析 .dloaddivcol 内全部 <a href> 下载项与质量/大小标签，按清晰度+体积排序；失败回退页面直链兜底"),
    "xvideos": _new_video_meta(
        "XVideos", "XVideos", "lux xvideos（html5player.setVideoUrlLow/High/HLS）",
        "解析 html5player 的 Low/High/HLS 三个播放地址并校验 URL；失败回退 JSON-LD/og:video"),
    "streamtape": _new_video_meta(
        "StreamTape", "StreamTape", "lux streamtape（norobotlink innerHTML JS 表达式）",
        "解析 norobotlink 的 JS 字符串拼接表达式得到 /get_video 地址并补 stream=1，同时支持 streamta.pe 域名；失败回退页面直链"),
    "pornhub": _new_video_meta(
        "PH", "PH", "lux PH 类页面（flashvars mediaDefinitions）",
        "解析 flashvars_*.mediaDefinitions 的 mp4 定义，请求其 JSON 列表得到多清晰度直链；失败回退页面 videoUrl 与 JSON-LD"),
    "udn": _new_video_meta(
        "联合新闻网 UDN", "UDN Video", "lux udn（embed 页 mp4 字段）",
        "将 UDN 新闻链接转为 embed 页，解析 mp4:'//...' 直链与标题；失败回退通用页面兜底"),
    "zingmp3": _new_video_meta(
        "Zing MP3", "Zing MP3", "lux zingmp3（ctime+sha256+HMAC-SHA512 签名接口）",
        "复刻官方 apiKey/sig 签名：先取初始化 Cookie，再调用 song/video/streaming 接口，支持音频 MP3 与视频多清晰度及 HLS"),
    "pixivision": _new_video_meta(
        "pixivision", "pixivision", "lux pixivision（am__work__illust 图片）",
        "解析文章内 am__work__illust 插画图片列表（图集站点，保存首图/条目流）"),
    # --- lux 国内新增 ---
    "bcy": _new_video_meta(
        "半次元", "Bcy", "lux bcy（JSON.parse 页面数据）",
        "解析页面 JSON.parse(\"...\") 中 detail.post_data.multi[].original_path 图集"),
    "geekbang": _new_video_meta(
        "极客时间", "Geekbang", "lux geekbang（article → video_play_auth → play/info）",
        "POST 获取文章视频 ID 与 play_auth，再请求播放信息接口得到多清晰度 m3u8；未购买/未登录时给出明确提示"),
    "hupu": _new_video_meta(
        "虎扑", "Hupu", "lux hupu（页面 video 标签）",
        "解析帖子页 <video src> 与标题；失败回退通用页面兜底"),
    "tangdou": _new_video_meta(
        "糖豆广场舞", "Tangdou", "lux tangdou（video/play_url 正则）",
        "解析页面 video:'...' / video:\"...\" / <video src> / play_url 字段并还原转义斜杠"),
    "miaopai": _new_video_meta(
        "秒拍", "Miaopai", "lux miaopai（aj_media/info.json JSONP）",
        "生成随机 _cb 调用秒拍 info JSONP 接口解析 meta_data[0].play_urls.m"),
    "xinpianchang": _new_video_meta(
        "新片场", "Xinpianchang", "lux xinpianchang（mod-api media 接口）",
        "从页面读取 vid 与 modeServerAppKey，调用 mod-api media 接口解析 progressive 多清晰度"),
    "ximalaya": _new_video_meta(
        "喜马拉雅", "Ximalaya", "lux ximalaya（revision/play/v1/audio 接口）",
        "解析 sound/<id> 音频 ID 并调用官方音频接口返回 src（音频下载）"),
    "yinyuetai": _new_video_meta(
        "音悦台", "YinYueTai", "lux yinyuetai（get-h-mv-info 接口）",
        "解析 videoId 并调用 ext.yinyuetai.com get-h-mv-info 接口得到多码率 MP4"),
    # --- DLR 海外新增直播 ---
    "bigo": _new_live_meta(
        "Bigo Live", "Bigo Live", "DouyinLiveRecorder getInternalStudioInfo",
        "解析 bigo.tv 房间号或分享链接，POST getInternalStudioInfo 获取 hls_src 与主播信息"),
    "pandatv": _new_live_meta(
        "PandaTV", "PandaTV", "DouyinLiveRecorder pandalive.co.kr v1/member/bj + v1/live/play",
        "POST 主播信息与播放接口，解析 PlayList.hls 并展开 master m3u8；成人房间提示登录 Cookie"),
    "winktv": _new_live_meta(
        "WinkTV", "WinkTV", "DouyinLiveRecorder winktv.co.kr v1/member/bj + v1/live/play",
        "POST 主播信息与播放接口，解析 PlayList.hls 多档；成人房间提示登录 Cookie"),
    "flextv": _new_live_meta(
        "FlexTV / TTingLive", "FlexTV / TTingLive", "DouyinLiveRecorder ttinglive Next.js + channels stream",
        "读取频道页 __NEXT_DATA__ 判断开播，再调用 /api/channels/{id}/stream?option=all 取 m3u8/flv"),
    "popkontv": _new_live_meta(
        "PopkonTV", "PopkonTV", "DouyinLiveRecorder popkontv search + __NEXT_DATA__ + castwatchonoffguest",
        "搜索频道 partnerCode、读取 mcData、调用 castwatchonoffguest 取 castHlsUrl；私密房提示需要密码/登录"),
    "liveme": _new_live_meta(
        "LiveMe", "LiveMe", "DouyinLiveRecorder liveme.js 签名（纯 Python 重写 MD5 链）",
        "纯 Python 重写 LiveMe lm_s_sign：md5(md5(ts)+参数排序拼接+固定 key)，POST queryinfosimple 取 hls/flv"),
    "faceit": _new_live_meta(
        "FACEIT", "FACEIT", "DouyinLiveRecorder faceit users/nicknames + streamings（Twitch 跳转）",
        "解析 FACEIT 玩家绑定直播平台，Twitch 绑定时复用 Twitch 原生直播处理器，其余平台给出明确提示"),
    # --- DLR 国内新增直播 ---
    "yy": _new_live_meta(
        "YY直播", "YY Live", "DouyinLiveRecorder yy.com 页面 sid + stream-manager v3",
        "解析页面 sid/nick，POST stream-manager 频道接口取 avp_info_res.stream_line_addr 的 CDN 流"),
    "qiandurebo": _new_live_meta(
        "千度热播", "Qiandurebo", "DouyinLiveRecorder qiandurebo var user 正则",
        "解析页面 var user 中的 zb_nickname/play_url 并判断未开播提示"),
    "maoerfm": _new_live_meta(
        "猫耳FM直播", "MaoerFM Live", "DouyinLiveRecorder fm.missevan.com/api/v2/live/{id}",
        "调用猫耳 API 解析 room.channel 的 hls_pull_url / flv_pull_url"),
    "looklive": _new_live_meta(
        "网易 Look 直播", "NetEase Look Live", "DouyinLiveRecorder weapi AES-CBC+RSA（纯 Python 重写 AES/RSA）",
        "纯 Python 实现网易 weapi 两次 AES-CBC 与 RSA 加密，调用 api.look.163.com get/v3 接口"),
    "kugou": _new_live_meta(
        "酷狗直播", "Kugou Live", "DouyinLiveRecorder fanxing getEnterRoomInfo + mutiline/streamaddr",
        "调用酷狗繁星 getEnterRoomInfo 判断开播，再取 multline streamaddr 的 httpsFlv 多线路"),
    "huajiao": _new_live_meta(
        "花椒直播", "Huajiao", "DouyinLiveRecorder huajiao feed + substream",
        "解析页面 var feed 或 feed/getFeedInfo，再调用 live/substream 取 h264_url"),
    "liuxing": _new_live_meta(
        "流星直播", "Liuxing", "DouyinLiveRecorder 7u66 live.ashx",
        "调用 wap.7u66.com live.ashx 接口取 roomInfo 并拼接 txpull1.5see.com FLV"),
    "changliao": _new_live_meta(
        "畅聊直播", "Changliao", "DouyinLiveRecorder tlclw live.ashx + 页面 config",
        "调用 wap.tlclw.com live.ashx 并解析页面 var config 的 FLV/HLS 拉流域"),
    "yingke": _new_live_meta(
        "映客直播", "Inke Live", "DouyinLiveRecorder webapi.busi.inke.cn live_share_pc",
        "从链接读取 uid/id 调用 live_share_pc 接口取 hls_stream_addr/stream_addr"),
    "yinbo": _new_live_meta(
        "音播直播", "Yinbo Live", "DouyinLiveRecorder ybw1666 live.ashx + 页面 config",
        "调用 wap.ybw1666.com live.ashx 并解析页面 var config 的 FLV/HLS 拉流域"),
    "haixiu": _new_live_meta(
        "嗨秀/乐嗨直播", "Haixiu/Lehai Live", "DouyinLiveRecorder haixiu.js 签名（纯 Python MD5）",
        "纯 Python 重写 _ajaxData1=MD5(排序查询串+固定盐)，调用 advanceInfoRoom 取 media_url_web 并推导 HLS"),
    "vvxqiu": _new_live_meta(
        "VV星球", "VVXQIU", "DouyinLiveRecorder vvxqiu banner + liveplay-pro m3u8",
        "调用 activity banner 取主播名并探测 liveplay-pro.wasaixiu.com 单流 m3u8"),
    "pplive": _new_live_meta(
        "漂漂/花猫直播", "PPLive/Huamao", "DouyinLiveRecorder live/preview JSON",
        "POST /live/preview（anchorUuid）解析 pullUrl 并区分 m3u8/flv"),
    "sixroom": _new_live_meta(
        "六间房直播", "6Room Live", "DouyinLiveRecorder v.6.cn room rid + coop-mobile-inroom",
        "解析页面 rid 并 POST inroom 接口取 flvtitle，拼接 wlive.6rooms.com FLV"),
    "taobao": _new_live_meta(
        "淘宝直播", "Taobao Live", "DouyinLiveRecorder taobao-sign.js（纯 Python MD5）+ mtop livedetail",
        "纯 Python 重写淘宝 mtop sign=MD5(token&t&appKey&data)，调用 livedetail 取 liveUrlList；需要浏览器登录 Cookie"),
    "jd": _new_live_meta(
        "京东直播", "JD Live", "DouyinLiveRecorder api.m.jd.com getImmediatePlayToM",
        "解析京东直播跳转链接/主播 ID，调用 api.m.jd.com 取 h5VideoUrl(m3u8) 与 videoUrl(flv)"),
    "lianjie": _new_live_meta(
        "连接直播", "Lailianjie", "DouyinLiveRecorder getRoomInfo + webrtc 地址改写",
        "调用 api.lailianjie.com getRoomInfo，将 webrtc:// 地址改写为 https FLV/HLS 双流"),
    "laixiu": _new_live_meta(
        "来秀直播", "Laixiu", "DouyinLiveRecorder laixiu.js（纯 Python MD5）+ getShareLiveVideo",
        "纯 Python 重写 timestamp/imei/requestId=MD5(web+imei+ts+固定串) 请求头，调用 getShareLiveVideo 取 playUrl"),
    "blued": _new_live_meta(
        "Blued直播", "Blued Live", "DouyinLiveRecorder blued decodeURIComponent + Promise",
        "解析页面 decodeURIComponent(...) 内嵌 JSON 的 userInfo/liveInfo.liveUrl"),
    # --- 已有站点的直播/兜底增强 ---
    "bilibili": {"live_engine": "yt-dlp", "live_fallback": True,
                 "source": "yt-dlp BiliBiliLive（主）+ DouyinLiveRecorder room_init/playUrl/getRoomPlayInfo（副）",
                 "desc": "直播保持 yt-dlp 优先；失败后调用 B 站 room_init + playUrl + getRoomPlayInfo 多路 HLS/FLV 兜底"},
    "xiaohongshu": {"live_engine": "native",
                    "source": "DouyinLiveRecorder xhs 页面 __INITIAL_STATE__.liveStream（原生直播）",
                    "desc": "直播优先原生解析 __INITIAL_STATE__ 的 liveStream.roomData.roomInfo，生成 xhscdn HLS/FLV"},
    "weibo": {"live_engine": "yt-dlp", "live_fallback": True,
              "source": "yt-dlp Weibo（主）+ DouyinLiveRecorder weibo.com/l/pc/anchor/live（直播兜底）",
              "desc": "直播 yt-dlp 失败后解析 myblog page_info 定位 live_id，再取 live_origin_hls_url/flv_url"},
    "acfun": {"live_engine": "yt-dlp", "live_fallback": True,
              "source": "yt-dlp AcFunLive（主）+ DouyinLiveRecorder 访客登录 + startPlay（直播兜底）",
              "desc": "直播 yt-dlp 失败后走访客登录与 startPlay 接口，解析 liveAdaptiveManifest 多码率"},
    "zhihu": {"zh": "知乎", "en": "Zhihu", "kind": "video", "verified": "fixture",
              "engine": "yt-dlp", "fallback_engine": "native", "live_engine": "native",
              "source": "yt-dlp（视频主）+ lux lens.zhihu.com（视频副）+ DouyinLiveRecorder 知乎直播（直播原生）",
              "desc": "视频失败后调 lens.zhihu.com 取 FHD/HD/SD；直播解析 js-initialData 的 theater playInfo"},
    "netease": {"zh": "网易视频/网易CC", "en": "NetEase Video / CC Live", "kind": "video",
                "verified": "fixture", "engine": "yt-dlp", "fallback_engine": "native",
                "live_engine": "native", "source": "yt-dlp（视频主）+ lux 网易云音乐 MV（副）+ DouyinLiveRecorder 网易 CC 直播（直播原生）",
                "desc": "视频失败后解析 og:video；直播解析 cc.163.com __NEXT_DATA__ 的 quickplay/sharefile"},
    "douyu": {"zh": "斗鱼", "en": "Douyu", "kind": "video", "verified": "fixture",
              "engine": "yt-dlp", "fallback_engine": "native", "live_engine": "yt-dlp",
              "live_fallback": True, "source": "yt-dlp（视频/直播主）+ lux vmobile getInfo（视频副）+ DouyinLiveRecorder getH5Play（直播副）",
              "desc": "直播 yt-dlp 优先、失败后走斗鱼 getH5Play 签名接口与页面兜底；点播失败后走 vmobile.douyu.com/getInfo"},
    "huya": {"fallback_engine": "native",
             "source": "yt-dlp HuyaVideoIE（主）+ lux huya video 标签（副）；直播 DLR profileRoom 原生",
             "desc": "虎牙视频 yt-dlp 失败后解析 videotx-platform CDN 地址；直播保持原生 profileRoom"},
    "migu": {"zh": "咪咕视频/咪咕直播", "en": "Migu Video / Migu Live", "kind": "video",
             "verified": "fixture", "engine": "yt-dlp", "fallback_engine": "",
             "live_engine": "native", "source": "yt-dlp（视频主）+ DouyinLiveRecorder 咪咕直播 v3 playurl（直播原生）",
             "desc": "直播调用 basic-data/playurl 接口；视频保持 yt-dlp"},
    "kuaishou": {"live_engine": "native",
                 "source": "lux kuaishou（视频原生）+ DouyinLiveRecorder 快手直播 byUser/__INITIAL_STATE__（直播原生）",
                 "desc": "视频保持原生 photoUrl；直播解析 /u/<eid> 接口或 __INITIAL_STATE__.liveStream.playUrls 多档"},
    "baidu_live": _new_live_meta(
        "百度直播", "Baidu Live", "DouyinLiveRecorder mbdao searchbox cmd=371",
        "从 room_id 构造 searchbox 请求，解析 url_clarity_list/url_list 生成 hls.liveshow.bdstatic.com 多档 HLS"),
    "xigua": {"zh": "西瓜视频", "en": "Xigua Video", "kind": "video", "verified": "fixture",
              "engine": "yt-dlp", "fallback_engine": "native", "source": "yt-dlp IxiguaIE（主）+ lux ixigua SSR_HYDRATED_DATA（副）",
              "desc": "西瓜视频 yt-dlp 失败后解析 _SSR_HYDRATED_DATA 的 base64 main_url 多清晰度"},
    "mgtv": {"zh": "芒果TV", "en": "Mango TV", "kind": "video", "verified": "fixture",
             "engine": "yt-dlp", "fallback_engine": "native", "source": "yt-dlp（主）+ lux mgtv player/video + getSource（副）",
             "desc": "芒果TV yt-dlp 失败后走 player/video → getSource → 播放地址解析链"},
    "tencent": {"zh": "腾讯视频", "en": "Tencent Video", "kind": "video", "verified": "fixture",
                "engine": "yt-dlp", "fallback_engine": "native", "source": "yt-dlp TencentBaseIE（主）+ lux vv.video.qq.com getinfo/getkey（副）",
                "desc": "腾讯视频 yt-dlp 失败后调用 getinfo/getkey 分片接口生成多清晰度直链"},
    "iqiyi": {"zh": "爱奇艺", "en": "iQIYI", "kind": "video", "verified": "fixture",
              "engine": "yt-dlp", "fallback_engine": "native", "source": "yt-dlp（主）+ lux cache.video.qiyi.com VPS（副）",
              "desc": "爱奇艺 yt-dlp 失败后计算 vf 校验请求 VPS 接口并解析 tkl 多码率分片"},
    "youku": {"zh": "优酷", "en": "Youku", "kind": "video", "verified": "fixture",
              "engine": "yt-dlp", "fallback_engine": "native", "source": "yt-dlp（主）+ lux ups.youku.com get.json（副）",
              "desc": "优酷 yt-dlp 失败后生成 utid/ckey/ccode 调 ups 接口解析多语言/多清晰度分片"},
}


# ======================================================================
# 五、lux 已有站剩余提取器（B站/AcFun/微博/小红书）二级原生兜底
# ======================================================================
def _bili_pick_streams(data):
    """从 B 站 playurl 响应（普通/番剧）中提取单文件可下载流（durl 优先，dash 作为备选）。"""
    if not isinstance(data, dict):
        return []
    body = data.get("data") if isinstance(data.get("data"), dict) else data.get("result")
    if not isinstance(body, dict):
        return []
    streams = []
    qmap = {127: "8K", 126: "杜比视界", 125: "HDR", 120: "4K", 116: "1080P60",
            112: "1080P+", 80: "1080P", 74: "720P60", 64: "720P", 32: "480P", 16: "360P"}
    for durl in body.get("durl") or []:
        if not isinstance(durl, dict) or not durl.get("url"):
            continue
        qn = _to_int(body.get("quality"))
        u = str(durl["url"])
        ext = _ext_of(u)
        if ext == ".mp4":
            fmt = str(body.get("format") or "")
            ext = "." + fmt if fmt and fmt.isalnum() else ext
        s = _mk_stream(u, quality=qmap.get(qn, str(qn or "default")), ext=ext,
                       size=_to_int(durl.get("size")), referer="https://www.bilibili.com",
                       origin="https://www.bilibili.com", user_agent=_DESKTOP_UA,
                       backup=[x for x in (durl.get("backup_url") or []) if isinstance(x, str)])
        if s:
            streams.append(s)
    if not streams:
        dash = body.get("dash") if isinstance(body.get("dash"), dict) else None
        if dash:
            videos = [v for v in (dash.get("video") or []) if isinstance(v, dict) and v.get("baseUrl")]
            videos.sort(key=lambda v: (_to_int(v.get("height")), _to_int(v.get("bandwidth"))), reverse=True)
            for v in videos[:6]:
                qn = _to_int(v.get("id"))
                q = qmap.get(qn) or ("%dP" % _to_int(v.get("height")) if v.get("height") else "default")
                codec = str(v.get("codecs") or "")
                if codec and ("avc" not in codec.lower() and "h264" not in codec.lower()):
                    continue
                s = _mk_stream(v.get("baseUrl"), quality=q, ext=_ext_of(v.get("baseUrl")),
                               size=0, referer="https://www.bilibili.com",
                               origin="https://www.bilibili.com", user_agent=_DESKTOP_UA,
                               backup=[x for x in (v.get("backupUrl") or []) if isinstance(x, str)])
                if s:
                    streams.append(s)
    return _sort_streams(streams)


def _ex_bili_video(url, ctx):
    site = "bilibili"
    if sx_is_live_bili(url):
        return _fail(site, "这是 B 站直播链接")
    http = ctx.http(referer="https://www.bilibili.com/", cookie=ctx.cookie)
    try:
        st, _f, html = http.get_text(url, headers={"Referer": "https://www.bilibili.com/"}, max_bytes=3_000_000)
    except Exception:
        return _fail(site, "B 站页面请求异常")
    if st >= 400 or not html:
        return _fail(site, "B 站页面请求失败 HTTP %s" % st)
    title = _meta_content(html, "og:title") or _title_from(html, "哔哩哔哩")
    aid, bvid, cid, bangumi = 0, "", 0, "/bangumi/" in url
    if bangumi:
        idx = html.find("const playurlSSRData")
        eq = html.find("=", idx) if idx >= 0 else -1
        br = html.find("{", eq) if eq >= 0 else -1
        obj_txt = _balanced_json(html, br) if br >= 0 else ""
        try:
            data = json.loads(obj_txt)
            ep = (data.get("episode_info") or {}) if isinstance(data, dict) else {}
            if isinstance(ep, list) and ep:
                ep = ep[0] if isinstance(ep[0], dict) else {}
            ep = ep if isinstance(ep, dict) else {}
            aid = _to_int(ep.get("aid"))
            bvid = str(ep.get("bvid") or "")
            cid = _to_int(ep.get("cid"))
            t2 = " ".join(x for x in (str(ep.get("title") or ""), str(ep.get("long_title") or "")) if x).strip()
            if t2:
                title = t2
        except Exception:
            pass
    else:
        idx = html.find("window.__INITIAL_STATE__=")
        if idx >= 0:
            br = html.find("{", idx)
            obj_txt = _balanced_json(html, br) if br >= 0 else ""
            try:
                state = json.loads(obj_txt.replace("undefined", "null"))
                if isinstance(state, dict):
                    vd = state.get("videoData") if isinstance(state.get("videoData"), dict) else {}
                    vi = state.get("videoInfo") if isinstance(state.get("videoInfo"), dict) else {}
                    aid = _to_int(vd.get("aid") or vi.get("aid"))
                    bvid = str(vd.get("bvid") or vi.get("bvid") or "")
                    pages = vd.get("pages") if isinstance(vd.get("pages"), list) else []
                    pnum = 1
                    pm = re.search(r"[?&]p=(\d+)", url)
                    if pm:
                        pnum = max(1, _to_int(pm.group(1), 1))
                    if len(pages) >= pnum and isinstance(pages[pnum - 1], dict):
                        cid = _to_int(pages[pnum - 1].get("cid"))
                        part = str(pages[pnum - 1].get("part") or "")
                        if part and part != "Untitled" and len(pages) > 1:
                            title = (title + " " + part).strip()
                    if not cid:
                        cid = _to_int(vd.get("cid") or vi.get("cid"))
                    if not bvid:
                        bvid = str(vi.get("bvid") or "")
                    if not aid:
                        aid = _to_int(vi.get("aid"))
                    if vd.get("title") and not title:
                        title = str(vd["title"])
            except Exception:
                pass
    if not cid and not aid and not bvid:
        bm = re.search(r"/video/(BV[0-9A-Za-z]+|av\d+)", url)
        if bm:
            if bm.group(1).startswith("BV"):
                bvid = bm.group(1)
            else:
                aid = _to_int(bm.group(1)[2:])
        if bvid or aid:
            try:
                _st, jv = _get_json(http, "https://api.bilibili.com/x/web-interface/view?" +
                                    ("bvid=" + bvid if bvid else "aid=%d" % aid), max_bytes=400_000)
                vd = (jv or {}).get("data") if isinstance(jv, dict) else {}
                if isinstance(vd, dict):
                    aid = _to_int(vd.get("aid"))
                    bvid = str(vd.get("bvid") or bvid)
                    pages = vd.get("pages") or []
                    pm = re.search(r"[?&]p=(\d+)", url)
                    pnum = max(1, _to_int(pm.group(1), 1)) if pm else 1
                    cid = _to_int((pages[min(pnum, len(pages)) - 1].get("cid") if pages else vd.get("cid")))
                    title = str(vd.get("title") or title)
            except Exception:
                pass
    if not cid or (not aid and not bvid):
        return _fail(site, "B 站页面未解析到 aid/cid/BV 号")
    qn = 80
    if bangumi:
        api = ("https://api.bilibili.com/pgc/player/web/playurl?cid=%d&bvid=%s&qn=%d"
               "&type=&otype=json&fourk=1&fnver=0&fnval=0" % (cid, urllib.parse.quote(bvid), qn))
    else:
        api = ("https://api.bilibili.com/x/player/playurl?avid=%d&cid=%d&bvid=%s&qn=%d"
               "&type=&otype=json&fourk=1&fnver=0&fnval=0" % (aid, cid, urllib.parse.quote(bvid), qn))
    try:
        _st, j = _get_json(http, api, headers={"Referer": url}, max_bytes=800_000)
    except Exception:
        return _fail(site, "B 站 playurl 接口请求异常")
    streams = _bili_pick_streams(j)
    if not streams:
        msg = ""
        if isinstance(j, dict):
            msg = str(j.get("message") or j.get("msg") or j.get("code") or "")
        return _fail(site, "B 站 playurl 未返回可用流（可能需要登录 Cookie）%s" % (("：" + msg) if msg else ""))
    return _ok(site, title=title, vid=bvid or str(aid), streams=streams,
               extra={"engine": "bilibili_lux"})


def sx_is_live_bili(url):
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        return (p.hostname or "").lower().startswith("live.") or (p.path or "").startswith("/live/")
    except Exception:
        return False


def _ex_acfun_lux(url, ctx):
    site = "acfun"
    http = ctx.http(referer="https://www.acfun.cn/", cookie=ctx.cookie)
    try:
        st, _f, html = http.get_text(url, headers={"Referer": "https://www.acfun.cn/"}, max_bytes=3_000_000)
    except Exception:
        return _fail(site, "AcFun 页面请求异常")
    if st >= 400 or not html:
        return _fail(site, "AcFun 页面请求失败 HTTP %s" % st)
    title = _title_from(html, "AcFun")
    m = re.search(r"window\.(?:pageInfo\s*=\s*window\.)?bangumiData\s*=\s*(.*?);\s*(?:window\.|</script>)", html, re.S)
    if not m:
        m = re.search(r"window\.pageInfo\s*=\s*(.*?);\s*(?:window\.|</script>)", html, re.S)
    if not m:
        return _fail(site, "AcFun 页面未找到 bangumiData/pageInfo")
    try:
        data = json.loads(m.group(1))
    except Exception:
        return _fail(site, "AcFun 页面数据解析失败")
    cur = None
    if isinstance(data, dict):
        cur = data.get("currentVideoInfo") if isinstance(data.get("currentVideoInfo"), dict) else None
        if cur is None and isinstance(data.get("videoInfo"), dict):
            cur = data["videoInfo"]
        if cur is None and "ksPlayJson" in data:
            cur = data
    if not isinstance(cur, dict):
        return _fail(site, "AcFun 页面未找到视频信息")
    ks = cur.get("ksPlayJson")
    if isinstance(ks, str):
        try:
            ks = json.loads(ks)
        except Exception:
            ks = None
    if not isinstance(ks, dict):
        return _fail(site, "AcFun ksPlayJson 解析失败")
    streams = []
    try:
        # 点播是 videoAdaptiveManifest -> adaptationSet
        aset = ((ks.get("adaptationSet") or []) if isinstance(ks.get("adaptationSet"), list) else [])
        if not aset and isinstance(ks.get("videoAdaptiveManifest"), list):
            for vm in ks["videoAdaptiveManifest"]:
                if isinstance(vm, dict) and isinstance(vm.get("adaptationSet"), list):
                    aset.extend(vm["adaptationSet"])
        if not aset and isinstance(ks.get("video"), dict):
            aset = [ks["video"]]
        for a in aset:
            if not isinstance(a, dict):
                continue
            for stm in a.get("streams") or []:
                if not isinstance(stm, dict) or not stm.get("url"):
                    continue
                u = str(stm["url"])
                q = str(stm.get("qualityLabel") or stm.get("qualityType") or "default")
                s = _mk_stream(u, quality=q, ext=_ext_of(u), referer="https://www.acfun.cn",
                               origin="https://www.acfun.cn", user_agent=_DESKTOP_UA,
                               backup=[stm.get("backUrl")] if stm.get("backUrl") else None)
                if s:
                    streams.append(s)
    except Exception:
        pass
    if not streams:
        # 某些页面直接给 playUrl / m3u8
        for mm in re.finditer(r'"(?:playUrl|url)"\s*:\s*"(https?://[^"]+?\.(?:m3u8|mp4)[^"]*)"', html):
            s = _mk_stream(_esc(mm.group(1)), quality="default", ext=_ext_of(mm.group(1)),
                           referer=url, origin="https://www.acfun.cn")
            if s:
                streams.append(s)
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "AcFun 未解析到可播放流")
    return _ok(site, title=title, streams=streams, extra={"engine": "acfun_lux"})


def _ex_weibo_video(url, ctx):
    site = "weibo"
    http = ctx.http(referer=url, cookie=ctx.cookie)
    headers = {"Referer": "https://weibo.com/"}
    streams = []
    title = ""
    if "video.h5.weibo.cn" in url:
        parts = urllib.parse.urlsplit(url).path.strip("/").split("/")
        if len(parts) < 2:
            return _fail(site, "无法从链接识别秒拍/微博视频 object_id")
        api = "https://video.h5.weibo.cn/s/video/object?object_id=%s&mid=%s" % (parts[0], parts[1])
        try:
            _st, j = _get_json(http, api, headers=headers, max_bytes=600_000)
        except Exception:
            return _fail(site, "微博视频接口请求异常")
        d = (j or {}).get("data") if isinstance(j, dict) else {}
        obj = (d.get("object") or {}) if isinstance(d, dict) else {}
        title = str(((((obj.get("summary")) or "")))).strip() or "微博视频"
        bu = obj.get("stream") if isinstance(obj.get("stream"), dict) else {}
        hd_url = bu.get("hd_url") or ((bu.get("hd") or {}) if isinstance(bu.get("hd"), dict) else {}).get("url") or ""
        sd_url = bu.get("url") or ""
        for q, u in (("hd", hd_url), ("sd", sd_url)):
            if u:
                s = _mk_stream(_esc(u), quality=q, ext=".mp4", referer=url, origin="https://weibo.com",
                               user_agent=_DESKTOP_UA)
                if s and all(x["url"] != s["url"] for x in streams):
                    streams.append(s)
    elif "weibo.com/tv/show/" in url:
        oid_m = re.search(r"tv/show/([^?]+)", url)
        if not oid_m:
            return _fail(site, "无法从链接识别微博 tv oid")
        oid = oid_m.group(1)
        p = urllib.parse.urlsplit(url)
        api = "https://weibo.com/tv/api/component?page=" + urllib.parse.quote(p.path)
        try:
            _st, _f, _hd, raw = http.post(api, form={"data": json.dumps({"Component_Play_Playinfo": {"oid": oid}})},
                                          headers={"Referer": url, "Content-Type": "application/x-www-form-urlencoded"},
                                          max_bytes=800_000)
            j = json.loads(raw.decode("utf-8", "replace")) if raw else None
        except Exception:
            j = None
        pi = ((((j or {}).get("data") or {}).get("Component_Play_Playinfo")) or {}) if isinstance(j, dict) else {}
        if not isinstance(pi, dict):
            pi = {}
        title = str(pi.get("title") or "微博视频")
        urls_map = pi.get("urls") if isinstance(pi.get("urls"), dict) else {}
        for q, u in urls_map.items():
            if not isinstance(u, str) or not u:
                continue
            if not u.startswith("http"):
                u = "https:" + ("" if u.startswith("/") else "/") + u
            s = _mk_stream(u, quality=str(q), ext=".mp4", referer=url, origin="https://weibo.com",
                           user_agent=_DESKTOP_UA)
            if s:
                streams.append(s)
    else:
        target = url
        if "m.weibo.cn" not in url:
            target = url.replace("weibo.com", "m.weibo.cn", 1)
        try:
            st, _f, html = http.get_text(target, headers=headers, max_bytes=2_500_000)
        except Exception:
            return _fail(site, "微博页面请求异常")
        if st >= 400 or not html:
            return _fail(site, "微博页面请求失败 HTTP %s" % st)
        tm = re.search(r'"content2":\s*"(.+?)",', html) or re.search(r'"status_title":\s*"(.+?)",', html)
        if tm:
            try:
                title = json.loads('"%s"' % tm.group(1))
            except Exception:
                title = tm.group(1)
        um = re.search(r'"urls":\s*(\{[^}]+\})', html)
        if um:
            try:
                qm = json.loads(um.group(1))
                for q, u in qm.items():
                    if isinstance(u, str) and u.startswith("http"):
                        s = _mk_stream(u, quality=str(q), ext=".mp4", referer=target,
                                       origin="https://m.weibo.cn", user_agent=_DESKTOP_UA)
                        if s:
                            streams.append(s)
            except Exception:
                pass
        if not streams:
            streams = _streams_from_html(html, target, referer=target, origin="https://m.weibo.cn")
        if not title:
            title = _title_from(html, "微博视频")
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "未解析到微博视频地址")
    return _ok(site, title=title, streams=streams, extra={"engine": "weibo_lux"})


def _ex_xhs_video(url, ctx):
    site = "xiaohongshu"
    http = ctx.http(referer="https://www.xiaohongshu.com/", cookie=ctx.cookie)
    final = url
    if "xhslink.com" in url:
        try:
            _st, final, _h = http.get_text(url, max_bytes=1_000_000)
        except Exception:
            final = url
    try:
        st, _f, html = http.get_text(final, max_bytes=3_000_000)
    except Exception:
        return _fail(site, "小红书页面请求异常")
    if st >= 400 or not html:
        return _fail(site, "小红书页面请求失败 HTTP %s" % st)
    title = _meta_content(html, "og:title") or _title_from(html, "小红书")
    urls = []
    m = re.search(r'"backupUrls"\s*:\s*(\[.+?\])', html)
    if m:
        try:
            arr = json.loads(m.group(1))
            if isinstance(arr, list):
                urls = [str(x) for x in arr if isinstance(x, str)]
        except Exception:
            pass
    if not urls:
        # 兼容 noteDetailMap 中的 masterUrl / urlDefault
        for mm in re.finditer(r'"(?:masterUrl|urlDefault)"\s*:\s*"(https?://[^"]+)"', html):
            u = _esc(mm.group(1))
            if u not in urls:
                urls.append(u)
    streams = []
    idx = 0
    for u in urls:
        if ".mp4" not in u and not re.search(r"\.m3u8", u, re.I):
            continue
        s = _mk_stream(_abs(final, u), quality=("mp4-%d" % idx), ext=_ext_of(u),
                       referer=final, origin="https://www.xiaohongshu.com", user_agent=_DESKTOP_UA)
        if s:
            streams.append(s)
            idx += 1
    streams = _sort_streams(streams)
    if not streams:
        return _fail(site, "小红书页面未解析到视频地址（backupUrls）")
    return _ok(site, title=title, streams=streams, extra={"engine": "xiaohongshu_lux"})


VIDEO_HANDLERS.update({
    "bilibili": _ex_bili_video,
    "acfun": _ex_acfun_lux,
    "weibo": _ex_weibo_video,
    "xiaohongshu": _ex_xhs_video,
})
_LUX_EXISTING_META = {
    "bilibili": {"engine": "yt-dlp", "fallback_engine": "native",
                 "source": "yt-dlp BiliBiliIE（主）+ lux bilibili（__INITIAL_STATE__ + playurl durl/dash 兜底）",
                 "desc": "yt-dlp 完整提取失败后解析普通视频/番剧页面 aid/cid/bvid，调用 playurl 取 durl 或 DASH 视频流；直播由 yt-dlp + DLR room_init/playUrl 兜底"},
    "acfun": {"engine": "yt-dlp", "fallback_engine": "native",
              "source": "yt-dlp AcFunVideoIE（主）+ lux acfun（bangumiData/pageInfo ksPlayJson）",
              "desc": "yt-dlp 失败后解析 bangumiData/pageInfo 的 ksPlayJson 多码率 m3u8；直播由 yt-dlp + DLR 访客登录/startPlay 兜底"},
    "weibo": {"engine": "yt-dlp", "fallback_engine": "native",
              "source": "yt-dlp WeiboIE（主）+ lux weibo（m.weibo.cn urls / tv/show / video.h5）",
              "desc": "yt-dlp 失败后按链接类型分别解析 m.weibo.cn urls、weibo.tv api 或 video.h5.weibo.cn 接口"},
    "xiaohongshu": {"engine": "yt-dlp", "fallback_engine": "native",
                    "source": "yt-dlp XiaoHongShuIE（主）+ lux xiaohongshu（backupUrls/masterUrl）",
                    "desc": "yt-dlp 失败后解析页面 backupUrls 数组（及 masterUrl 兼容）获取 MP4 视频地址"},
}
for _msid, _mmeta in _LUX_EXISTING_META.items():
    ADAPTER_INFO.setdefault(_msid, {}).update(_mmeta)
