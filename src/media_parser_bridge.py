"""media-parser 中文平台解析器桥接层（v5.3.0）。

职责：
1. 把 media-parser（MIT）的解析器包装成主程序可调用的纯 Python API（失败绝不抛异常）；
2. 遵守主程序的显式代理策略（由调用方解析出 proxy 后传入，空串即显式直连，绝不偷读环境代理）；
3. 提供直连媒体文件下载（requests 流式，支持取消/进度/大文件确认/磁盘空间保护）与
   HLS/DASH 交由 N_m3u8DL-RE 下载的统一入口；
4. 不依赖 Flask / 数据库 / 代理池 / py_mini_racer（可选依赖缺失时相关平台优雅失败）。
"""
import os
import re
import time
import shutil
from urllib.parse import urlparse

import requests

import safe_headers
try:
    import media_validation as _media_validation
except Exception:  # pragma: no cover
    _media_validation = None

# 本模块被 app_core 以顶层模块方式导入（src 在 sys.path 中）
try:
    import nmre_engine as _nmre_engine
except Exception:  # pragma: no cover - 测试环境桩
    _nmre_engine = None

_MEDIA_EXT_WHITELIST = (
    ".mp4", ".m4v", ".mov", ".webm", ".mkv", ".flv", ".ts",
    ".m4a", ".mp3", ".aac", ".ogg", ".wav", ".flac",
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp",
)
_CT_EXT_MAP = {
    "video/mp4": ".mp4", "video/webm": ".webm", "video/x-flv": ".flv",
    "video/quicktime": ".mov", "video/x-matroska": ".mkv", "video/mp2t": ".ts",
    "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/aac": ".aac",
    "audio/ogg": ".ogg", "audio/wav": ".wav", "audio/x-wav": ".wav",
    "audio/flac": ".flac",
    "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png",
    "image/webp": ".webp", "image/gif": ".gif", "image/avif": ".avif",
    "image/bmp": ".bmp",
}
_PLAYLIST_CT_HINTS = ("mpegurl", "dash+xml")
_PLAYLIST_BODY_PREFIX = (b"#EXTM3U", b"<MPD", b"<mpd")


def _decode_manifest_payload(data):
    """解码清单字节（UTF-8/BOM/UTF-16 LE/BE 兼容）。"""
    b = bytes(data or b"")
    if b.startswith(b"\xff\xfe"):
        try:
            return b[2:].decode("utf-16-le")
        except Exception:
            pass
    if b.startswith(b"\xfe\xff"):
        try:
            return b[2:].decode("utf-16-be")
        except Exception:
            pass
    if b.startswith(b"\xef\xbb\xbf"):
        b = b[3:]
    try:
        return b.decode("utf-8")
    except Exception:
        pass
    sample = b[:512]
    if sample:
        even_nul = sample[0::2].count(0)
        odd_nul = sample[1::2].count(0)
        half = max(1, len(sample) // 2)
        if even_nul > half * 0.3 and odd_nul < half * 0.1:
            return b.decode("utf-16-be", "replace")
        if odd_nul > half * 0.3 and even_nul < half * 0.1:
            return b.decode("utf-16-le", "replace")
    return b.decode("utf-8", "replace")


def _strip_leading_bom_ws(data):
    """E5：比较播放列表前缀前先剥 BOM 与前导空白，避免 BOM+#EXTM3U 被当媒体落盘。"""
    b = bytes(data or b"")
    if b.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = _decode_manifest_payload(b[:8192]).lstrip("\ufeff \t\r\n\x00").lower()
            return text.encode("utf-8")
        except Exception:
            pass
    if b.startswith(b"\xef\xbb\xbf"):
        b = b[3:]
    return b.lstrip(b" \t\r\n\x00")


def _looks_like_playlist_bytes(data):
    head = _strip_leading_bom_ws(bytes(data or b"")[:8192])
    if not head:
        return False
    low = head.lower()
    if low.startswith(b"#extm3u"):
        return True
    if b"<mpd" in low[:4096]:
        return True
    # XML 声明后跟 MPD
    if low.startswith(b"<?xml") and b"<mpd" in low[:4096]:
        return True
    return False
_UA_DEFAULT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")


class _SafeMediaSession(requests.Session):
    """跨源/跨端口/降级重定向时仅保留安全头，requests 默认会原样转发 X-API-Key 等自定义头。"""

    def rebuild_auth(self, prepared_request, response):
        try:
            old_req = getattr(response, "request", None)
            src = getattr(old_req, "url", "") if old_req is not None else ""
            dst = getattr(prepared_request, "url", "")
            if safe_headers.redirect_requires_header_strip(src, dst):
                safe_headers.strip_unsafe_headers_in_place(prepared_request.headers)
        except Exception:
            pass
        try:
            super().rebuild_auth(prepared_request, response)
        except Exception:
            pass

_loaded = False
_import_error = ""
_platform_errors = []
_last_platform_error = ""
_mod = None


def _load():
    """延迟加载 media_parsers 包（避免主程序启动时就扫描 49 个解析器）。"""
    global _loaded, _import_error, _mod
    if _loaded:
        return _mod
    _loaded = True
    try:
        from media_parsers.web_fetcher import WebFetcher, UrlParser  # type: ignore
        from media_parsers.parser_factory import ParserFactory  # type: ignore
        from media_parsers.transport import Attempt, attempt_context  # type: ignore
        from media_parsers.cookie_manager import with_platform_cookies  # type: ignore
        _mod = {
            "WebFetcher": WebFetcher, "UrlParser": UrlParser,
            "ParserFactory": ParserFactory, "Attempt": Attempt,
            "attempt_context": attempt_context,
            "with_platform_cookies": with_platform_cookies,
        }
    except Exception as e:  # pragma: no cover
        _import_error = repr(e)[:200]
        _mod = None
    return _mod


def available() -> bool:
    return _load() is not None


def last_import_error() -> str:
    if not _loaded:
        _load()
    return _import_error


def _refresh_platform_errors(factory):
    """读取解析器工厂的单模块发现错误（兼容无该接口的测试桩）。"""
    global _platform_errors, _last_platform_error
    _platform_errors = []
    _last_platform_error = ""
    try:
        fn = getattr(factory, "discovery_errors", None)
        if callable(fn):
            errs = fn()
            if isinstance(errs, (list, tuple)):
                _platform_errors = [str(x) for x in errs if str(x).strip()]
    except Exception as e:
        _last_platform_error = "%s: %s" % (type(e).__name__, e)


def platform_count() -> int:
    """已注册的平台解析器数量（会触发一次解析器扫描，诊断用）。"""
    global _last_platform_error
    m = _load()
    if not m:
        return 0
    try:
        factory = m["ParserFactory"]
        factory._discover()
        _refresh_platform_errors(factory)
        return len(factory.platform_to_parser)
    except Exception as e:
        _last_platform_error = repr(e)[:300]
        return 0


def platform_errors() -> list:
    """返回解析器扫描时单个模块导入失败的原因列表。"""
    m = _load()
    if not m:
        return []
    try:
        factory = m["ParserFactory"]
        factory._discover()
        _refresh_platform_errors(factory)
    except Exception as e:
        global _last_platform_error
        _last_platform_error = repr(e)[:300]
    return list(_platform_errors)


def last_platform_error() -> str:
    """返回平台解析器整体发现失败原因（单模块失败用 platform_errors()）。"""
    if not _loaded:
        _load()
    if _import_error:
        return _import_error
    if not _platform_errors and not _last_platform_error:
        platform_count()
    if _last_platform_error:
        return _last_platform_error
    if _platform_errors:
        return "；".join(_platform_errors[:3])
    return ""


def detect_platform(url: str) -> str:
    """识别链接所属平台（无法识别返回空串；不发起网络请求）。"""
    m = _load()
    if not m:
        return ""
    try:
        text = _extract_url(url)
        if not text:
            return ""
        return m["UrlParser"].get_platform(text) or ""
    except Exception:
        return ""


def _extract_url(text: str) -> str:
    if not isinstance(text, str):
        return ""
    s = text.strip()
    if not s:
        return ""
    try:
        u = _load()["UrlParser"].get_url(s)
        if u:
            return u
    except Exception:
        pass
    if re.match(r"^https?://", s, re.I):
        return s
    return ""


class _BridgeProxy:
    def __init__(self, url: str):
        self.url = url
        self.address = url
        self.expires_at = time.time() + 86400.0


class _BridgeManager:
    """单次解析用的极简代理管理器（只做当前 proxy 的固定路由，不做池化/重试）。"""

    def __init__(self):
        self.enabled = False

    def valid(self, proxy):
        return True

    def invalidate(self, proxy, reason=""):
        return None


def _cookie_mapping(cookie: str):
    if not cookie:
        return {}
    try:
        from media_parsers.cookie_manager import PLATFORM_COOKIE_ALIASES  # type: ignore
        keys = set(PLATFORM_COOKIE_ALIASES.keys())
        for aliases in PLATFORM_COOKIE_ALIASES.values():
            for a in aliases:
                n = str(a or "").lower().replace("_cookie", "").strip("_")
                if n:
                    keys.add(n)
    except Exception:
        keys = {"douyin", "xiaohongshu", "weibo", "zhihu", "kuaishou", "pinduoduo",
                "wechat_channels", "yuanbao", "doubao", "jimeng"}
    return {k: cookie for k in keys}


def _safe_call(fn, default=None):
    if not callable(fn):
        return default
    try:
        return fn()
    except Exception:
        return default


def _first_str(v):
    if isinstance(v, str):
        return v.strip()
    return ""


def author_name(author) -> str:
    if isinstance(author, dict):
        for k in ("nickname", "name", "author", "username", "unique_id", "user_id", "id"):
            val = author.get(k)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""
    if isinstance(author, str):
        return author.strip()
    return ""


def _norm_image_list(imgs):
    out = []
    for it in imgs or []:
        u = ""
        if isinstance(it, str):
            u = it.strip()
        elif isinstance(it, dict):
            u = _first_str(it.get("url") or it.get("src") or it.get("origin_url"))
        if u and re.match(r"^https?://", u, re.I) and u not in out:
            out.append(u)
    return out


def parse_url(url, *, proxy="", cookie="", timeout=25.0):
    """解析分享链接/文本，返回统一字典；任何情况下都不抛异常。

    返回键：ok/skipped/error/platform/resolved_url/title/desc/video_url/video_list/
    audio_url/image_list/cover_url/author/author_name/subtitles/is_preview/full_duration。
    """
    res = {
        "ok": False, "skipped": False, "error": "", "platform": "",
        "resolved_url": "", "title": "", "desc": "", "video_url": "",
        "video_list": [], "audio_url": "", "audio_role": "", "image_list": [], "cover_url": "",
        "author": None, "author_name": "", "subtitles": None,
        "is_preview": False, "full_duration": None,
    }
    m = _load()
    if not m:
        res["skipped"] = True
        return res
    share_url = _extract_url(url)
    if not share_url:
        res["skipped"] = True
        return res
    try:
        platform = m["UrlParser"].get_platform(share_url)
    except Exception:
        platform = ""
    if not platform:
        res["skipped"] = True
        return res
    res["platform"] = platform
    try:
        deadline = time.monotonic() + max(3.0, float(timeout or 25.0))
        attempt = m["Attempt"](deadline, _BridgeManager(),
                               _BridgeProxy(proxy) if proxy else None)
        with m["attempt_context"](attempt):
            with m["with_platform_cookies"](_cookie_mapping(cookie)):
                WebFetcher = m["WebFetcher"]
                UrlParser = m["UrlParser"]
                ParserFactory = m["ParserFactory"]

                def _https(u):
                    try:
                        u2 = UrlParser.convert_to_https(u)
                    except Exception:
                        u2 = u
                    return _first_str(u2)
                redirect_url = WebFetcher.fetch_redirect_url(share_url)
                attempt.check()
                if not redirect_url:
                    res["error"] = "分享链接无法访问或识别（可能需要 Cookie/代理）"
                    return res
                platform2 = UrlParser.get_platform(redirect_url)
                if not platform2:
                    res["error"] = "该链接尚未支持提取"
                    return res
                res["platform"] = platform2
                res["resolved_url"] = redirect_url
                try:
                    parser = ParserFactory.create_parser(
                        platform2, UrlParser.extract_video_address(redirect_url))
                except ValueError as _ce:
                    # 平台模块因缺少可选依赖（bs4 / pycryptodome / py_mini_racer 等）导入失败时，
                    # 工厂只会报“不支持的平台”；这里把真实的模块导入原因透出给用户和诊断页。
                    _derr = []
                    try:
                        _fn = getattr(ParserFactory, "discovery_errors", None)
                        if callable(_fn):
                            _derr = [str(x) for x in (_fn() or []) if str(x).strip()]
                    except Exception:
                        _derr = []
                    if _derr and "不支持的平台" in str(_ce):
                        res["error"] = "平台解析器模块加载失败：" + "；".join(_derr[:3])[:300]
                        return res
                    raise
                attempt.check()
                # 小红书 Cookie 校验偶发失败，沿用上游重试 3 次
                attempts = 3 if platform2 == "小红书" else 1
                data = {}
                for i in range(attempts):
                    data = {
                        "title": _safe_call(parser.get_title_content, ""),
                        "desc": _safe_call(getattr(parser, "get_description", None), None),
                        "video_url": _safe_call(parser.get_real_video_url, ""),
                        "video_list": _safe_call(getattr(parser, "get_video_list", None), []),
                        "cover_url": _safe_call(parser.get_cover_photo_url, ""),
                        "author": _safe_call(parser.get_author_info, None),
                        "image_list": _safe_call(getattr(parser, "get_image_list", None), []),
                        "audio_url": _safe_call(getattr(parser, "get_audio_url", None), None),
                        "audio_role": _safe_call(getattr(parser, "get_audio_role", None), ""),
                        "subtitles": _safe_call(getattr(parser, "get_subtitles", None), None),
                        "is_preview": _safe_call(lambda: getattr(parser, "is_preview", False), False),
                        "full_duration": _safe_call(lambda: getattr(parser, "full_duration", None), None),
                    }
                    if (data["video_url"] or data["video_list"] or data["image_list"]
                            or data["audio_url"]):
                        break
                    if i < attempts - 1:
                        time.sleep(0.2)
                attempt.check()
                title = _first_str(data.get("title"))
                desc = _first_str(data.get("desc"))
                if not title and desc:
                    title = desc
                vids = []
                primary = _https(data.get("video_url"))
                if primary:
                    vids.append(primary)
                vlist = data.get("video_list") or []
                if isinstance(vlist, str):
                    vlist = [vlist]
                if isinstance(vlist, (list, tuple)):
                    for v in vlist:
                        u = _https(v if isinstance(v, str) else (v.get("url") if isinstance(v, dict) else ""))
                        if u and u not in vids:
                            vids.append(u)
                audio = _https(data.get("audio_url"))
                imgs = [_https(u) for u in _norm_image_list(data.get("image_list"))]
                imgs = [u for u in imgs if re.match(r"^https?://", u, re.I)]
                res.update({
                    "title": title, "desc": desc,
                    "video_url": primary or (vids[0] if vids else ""),
                    "video_list": vids,
                    "audio_url": audio,
                    "audio_role": infer_audio_role(res.get("platform", ""),
                                                   data.get("audio_role"), bool(vids or imgs)),
                    "image_list": imgs,
                    "cover_url": _https(data.get("cover_url")),
                    "author": data.get("author"),
                    "author_name": author_name(data.get("author")),
                    "subtitles": data.get("subtitles"),
                    "is_preview": bool(data.get("is_preview")),
                    "full_duration": data.get("full_duration"),
                })
                if not (vids or audio or imgs):
                    detail = getattr(parser, "terminal_error", None)
                    if isinstance(detail, dict):
                        res["error"] = _first_str(detail.get("detail_msg") or detail.get("notice")) \
                            or "平台未返回可下载媒体"
                    elif getattr(parser, "cookie_required", False):
                        res["error"] = "该链接需要登录 Cookie 校验"
                    else:
                        res["error"] = "未解析到可下载的视频/音频/图片"
                    return res
                res["ok"] = True
                return res
    except Exception as e:
        try:
            res["error"] = _humanize_parse_error(e)
        except Exception:
            res["error"] = "解析异常：%s" % type(e).__name__
        return res


def _humanize_parse_error(e):
    code = getattr(e, "code", "")
    msg = str(getattr(e, "message", "") or e or "")
    if code == "PARSE_TIMEOUT" or "解析超时" in msg:
        return "解析超时，请稍后重试"
    if type(e).__name__ == "ProxyAccessFailure":
        return "代理访问失败：%s" % (msg or "代理不可用")
    if "py_mini_racer" in msg:
        return "该平台需要可选依赖 py_mini_racer 才能解析"
    if "timed out" in msg.lower() or "timeout" in msg.lower():
        return "解析超时，请稍后重试"
    return "解析失败：%s" % (msg[:160] or type(e).__name__)


# 这些平台的 audio_url 是视频配乐/原声 BGM，不是视频里完整的对白/解说音轨。
_BGM_PLATFORMS = frozenset({"抖音", "快手", "视频号", "微信视频号", "剪映", "快影", "快手影记"})


def infer_audio_role(platform, explicit="", has_visual=False) -> str:
    """返回 audio_url 的语义：``"bgm"``（背景音乐/配乐）或 ``"audio"``（独立主音频）。"""
    r = str(explicit or "").strip().lower()
    if r in ("bgm", "audio"):
        return r
    if str(platform or "").strip() in _BGM_PLATFORMS and has_visual:
        return "bgm"
    return "audio"


def _ordered_video_urls(parsed):
    vids = []
    for u in list(parsed.get("video_list") or []) + [parsed.get("video_url") or ""]:
        if isinstance(u, str) and re.match(r"^https?://", u.strip(), re.I):
            u = u.strip()
            if u not in vids:
                vids.append(u)
    primary = _first_str(parsed.get("video_url"))
    if primary and primary in vids:
        vids = [primary] + [u for u in vids if u != primary]
    return vids


def media_lists(parsed, lang="zh"):
    """把解析结果拆成四个可独立下载的列表：视频 / 音频 / 背景音乐 / 图片。

    - 视频：平台返回的全部视频流（已按主视频优先去重）；
    - 音频：独立主音频（音乐/公众号语音等）；若平台只给背景音乐且视频自带完整人声，
      则提供一个“视频原声（从视频提取）”条目，下载视频后强制抽出完整音轨；
    - 背景音乐：抖音/快手/视频号等平台单独返回的 BGM/配乐直链，绝不冒充完整音频；
    - 图片：图文/图集帖的全部图片，随列表返回，供单独下载（L2）。
    每个条目带 ``list_key`` 与列表内 ``index``，供界面选择后精确重下；``lang="en"`` 时标签为英文（L5）。
    """
    empty = {"video": [], "audio": [], "bgm": [], "image": []}
    if not isinstance(parsed, dict) or not parsed.get("ok"):
        return empty
    en = str(lang or "zh").lower().startswith("en")
    vids = _ordered_video_urls(parsed)
    audio = _first_str(parsed.get("audio_url"))
    if audio and not re.match(r"^https?://", audio, re.I):
        audio = ""
    imgs = _norm_image_list(parsed.get("image_list"))
    role = infer_audio_role(parsed.get("platform", ""), parsed.get("audio_role"),
                            bool(vids or imgs))
    # 视频条目优先展示平台返回的视频原标题（空白折叠为单空格）；无标题时才回退为
    # “视频 N / Video N”。同一条链接返回多条视频流时，第 2 条起在标题后加序号
    # 区分，避免列表里出现多条同名条目；同时保留 title 字段供界面切换语言时重建。
    _vtitle = _first_str(parsed.get("title")) or _first_str(parsed.get("desc"))
    _vtitle = re.sub(r"\s+", " ", _vtitle).strip()
    video_items = []
    for i, u in enumerate(vids):
        if _vtitle:
            label = _vtitle if i == 0 else "%s (%d)" % (_vtitle, i + 1)
        else:
            label = ("Video %d" if en else "视频 %d") % (i + 1)
        video_items.append({
            "url": u, "kind": "video", "role": "video", "list_key": "video", "index": i,
            "title": _vtitle, "label": label,
            "cover_url": str(parsed.get("cover_url") or "").strip(),
        })
    audio_items = []
    bgm_items = []
    if audio:
        if role == "bgm":
            bgm_items.append({"url": audio, "kind": "audio", "role": "bgm", "list_key": "bgm",
                              "index": 0, "label": "Background music" if en else "背景音乐"})
        else:
            audio_items.append({"url": audio, "kind": "audio", "role": "audio", "list_key": "audio",
                                "index": 0, "label": "Audio" if en else "音频"})
    # 没有独立完整音轨、但有视频时，提供“视频原声”下载：先下视频再强制抽取完整音轨，
    # 避免把配乐当人声、也避免出现无法单独下音频的情况。
    if vids and (role == "bgm" or not audio):
        audio_items.append({"url": vids[0], "kind": "video", "role": "audio",
                            "extract_audio": True, "list_key": "audio",
                            "index": len(audio_items),
                            "label": "Original audio (extracted)" if en else "视频原声（提取音频）"})
    image_items = [
        {"url": u, "kind": "image", "role": "image", "list_key": "image", "index": i,
         "label": ("Image %d" if en else "图片 %d") % (i + 1)}
        for i, u in enumerate(imgs)
    ]
    return {"video": video_items, "audio": audio_items, "bgm": bgm_items,
            "image": image_items}


def plan_items(parsed, *, prefer_audio=False):
    """从解析结果中规划下载条目：视频优先，其次图片（图文帖），最后音频。

    ``prefer_audio=True``（用户把「清晰度上限」设成“仅音频”时）：
    - 平台给了独立主音频时只下一份音频；
    - 抖音/快手/视频号等只有 BGM 的视频，绝不再把 BGM 当完整音频返回，
      而是下载视频并标记 ``extract_audio=True``，由后处理强制抽出完整原声；
    - 仅图片+BGM 且无视频时，BGM 是唯一音频，才作为退路返回。
    """
    if not isinstance(parsed, dict) or not parsed.get("ok"):
        return []
    def _plan_item(it):
        d = {"url": it["url"], "kind": it.get("kind") or "video"}
        if it.get("extract_audio"):
            d["extract_audio"] = True
        return d

    lists = media_lists(parsed)
    if prefer_audio:
        for it in lists["audio"]:
            if it.get("role") == "audio" and not it.get("extract_audio"):
                return [_plan_item(it)]
        for it in lists["audio"]:
            if it.get("extract_audio"):
                return [_plan_item(it)]
        if lists["bgm"]:
            return [_plan_item(lists["bgm"][0])]
        if lists["video"]:
            return [_plan_item(lists["video"][0])]
    s = set()
    items = []
    if lists["video"]:
        for it in lists["video"]:
            if it["url"] not in s:
                s.add(it["url"])
                items.append(_plan_item(it))
        return items
    # 图文/图集帖：默认必须下全部图片，不再把配乐当成唯一结果而丢掉图片（L2）；
    # 配乐/独立音频仍在 bgm/audio 列表里，可按需单独下载。
    if lists.get("image"):
        for it in lists["image"]:
            if it["url"] not in s:
                s.add(it["url"])
                items.append({"url": it["url"], "kind": "image"})
        return items
    audio = _first_str(parsed.get("audio_url"))
    if audio and re.match(r"^https?://", audio, re.I):
        return [{"url": audio, "kind": "audio"}]
    return items


def _looks_like_image(path):
    try:
        with open(path, "rb") as f:
            h = f.read(64)
    except Exception:
        return False
    if h.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF87a", b"GIF89a", b"BM")):
        return True
    if h[:4] == b"RIFF" and h[8:12] == b"WEBP":
        return True
    if b"ftypavif" in h[:32] or b"ftypheic" in h[:32]:
        return True
    return False


def looks_like_image(path):
    return _looks_like_image(path)


def _guess_ext(url, content_type=""):
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if ct in ("text/html", "application/json", "text/plain", "application/xml"):
        return ""
    try:
        path = urlparse(url).path.lower()
        root, ext = os.path.splitext(path)
        if ext in _MEDIA_EXT_WHITELIST:
            return ext
    except Exception:
        pass
    if ct in _CT_EXT_MAP:
        return _CT_EXT_MAP[ct]
    if ct.startswith("video/"):
        return ".mp4"
    if ct.startswith("audio/"):
        return ".m4a"
    if ct.startswith("image/"):
        return ".jpg"
    return ""


def _safe_base(name, fallback="media"):
    s = re.sub(r"[\x00-\x1f\x7f]", " ", str(name or ""))
    s = re.sub(r'[\\/:*?"<>|]', "", s)
    s = re.sub(r"\.{2,}", ".", s)
    s = re.sub(r"\s+", " ", s).strip(" .")[:80].strip(" .")
    if not s:
        s = fallback
    if re.match(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", s, re.I):
        s = "_" + s
    return s


def _human_size(n):
    try:
        v = float(n or 0)
    except Exception:
        v = 0.0
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if v < 1024 or unit == "TB":
            return ("%d %s" % (int(v), unit)) if unit == "B" else ("%.1f %s" % (v, unit))
        v /= 1024.0
    return "%.1f TB" % v


def _session_cookies(sess):
    out = []
    try:
        for c in sess.cookies:
            out.append({"name": c.name, "value": c.value, "domain": c.domain,
                        "path": c.path or "/", "secure": bool(c.secure)})
    except Exception:
        pass
    return out


_STRICT_MEDIA_EXTS = frozenset((
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".flv", ".ts", ".m4a", ".mp3",
    ".aac", ".ogg", ".oga", ".wav", ".opus", ".3gp", ".avi", ".wmv", ".m2ts", ".mts",
    ".flac", ".aiff", ".aif", ".asf", ".mpg", ".mpeg",
))
_PLAYLIST_SNIFF_WINDOW = 4096
_MANIFEST_CAPTURE_CAP = 8 * 1024 * 1024


def _download_direct(url, save_dir, save_name, *, kind="video", headers=None, proxy="",
                     ffmpeg_path="", cancel_check=None, on_progress=None, timeout=30.0,
                     large_confirm=None, confirm_threshold=0, _raise_needs_stream=False):
    """流式下载直链媒体文件，返回 (ok, filepath, err)。

    增强版4（E4/E5）：嗅探累积到 4KB 或 EOF 再判定；命中播放清单时读完整份清单随
    ``_NeedsStream`` 交给 NMRE 复用（单次 GET，不再二次请求消耗一次性 token）；
    下载完成前对产物再做一次播放清单/文本与容器结构复查。
    """
    cancel_check = cancel_check or (lambda: False)
    if cancel_check():
        return False, "", "已取消下载"
    pu = urlparse(url)
    if pu.scheme not in ("http", "https") or not pu.hostname:
        return False, "", "不支持的媒体地址"
    use_proxy = ""
    if proxy:
        # D2：SOCKS 上游也经统一本地桥转 HTTP，绝不把 socks5:// 丢给不支持的 requests；
        # 不支持的协议由 proxy_transport 显式报错，不静默直连。
        try:
            import proxy_transport as _pt
            use_proxy = _pt.child_proxy_url(proxy)
        except Exception as e:
            return False, "", "不支持该代理类型 / 代理配置无效：%s" % (e,)
    sess = _SafeMediaSession()
    try:
        sess.trust_env = False
        hdrs = {k: v for k, v in (headers or {}).items()
                if str(k).lower() not in ("host", "content-length", "connection", "transfer-encoding",
                                          "accept-encoding", "range", "if-range")}
        if not any(str(k).lower() == "user-agent" for k in hdrs):
            hdrs["User-Agent"] = _UA_DEFAULT
        if not any(str(k).lower() == "accept" for k in hdrs):
            hdrs["Accept"] = "*/*"
        if not any(str(k).lower() == "accept-encoding" for k in hdrs):
            hdrs["Accept-Encoding"] = "identity"
        if use_proxy:
            sess.proxies = {"http": use_proxy, "https": use_proxy}
        else:
            sess.proxies = {}
        safe = _safe_base(save_name)
        part = None
        final = ""
        confirmed = {"ok": False}
        try:
            resp = sess.get(url, headers=hdrs, stream=True, timeout=(min(15.0, timeout), timeout),
                            allow_redirects=True)
            try:
                if cancel_check():
                    return False, "", "已取消下载"
                if resp.status_code >= 400:
                    return False, "", "HTTP %d" % resp.status_code
                ct = (resp.headers.get("Content-Type") or "").lower()
                if kind != "image" and any(h in ct for h in _PLAYLIST_CT_HINTS):
                    # 清单类 Content-Type：读取正文供后续复用的同时转交 NMRE
                    cap = bytearray()
                    try:
                        for more in resp.iter_content(256 * 1024):
                            if cancel_check():
                                raise _Canceled()
                            if not more:
                                continue
                            cap.extend(more)
                            if len(cap) >= _MANIFEST_CAPTURE_CAP:
                                break
                    except _Canceled:
                        raise
                    except Exception:
                        pass
                    raise _NeedsStream(bytes(cap), final_url=str(getattr(resp, "url", "") or url),
                                       content_type=ct, cookies=_session_cookies(sess))
                ct0 = ct.split(";", 1)[0].strip()
                # E5：text/plain、application/xml、text/xml 可能是配置错误的 HLS/DASH 清单；
                # 先累积正文做 BOM 剥离后的前缀嗅探，再决定转交 NMRE 还是按文本拒绝。
                defer_text_reject = ct0 in ("text/plain", "application/xml", "text/xml")
                if (not defer_text_reject) and (ct0.startswith("text/") or ct0 in (
                        "application/json", "application/javascript", "application/xhtml+xml")):
                    return False, "", "该地址返回的是网页/JSON/文本而非媒体文件"
                ext = _guess_ext(url, ct)
                if not ext:
                    ext = {"video": ".mp4", "audio": ".m4a", "image": ".jpg"}.get(kind, ".mp4")
                try:
                    total = int(resp.headers.get("Content-Length") or 0)
                except Exception:
                    total = 0
                free = 0
                try:
                    free = shutil.disk_usage(save_dir).free
                except Exception:
                    free = 0
                if free:
                    reserve = 64 * 1024 * 1024
                    need = (total if total > 0 else 0) + reserve
                    if free < need:
                        return False, "", "磁盘空间不足（剩余 %s，需要约 %s）" % (
                            _human_size(free), _human_size(need))
                if (total > 0 and large_confirm is not None and confirm_threshold > 0
                        and total > confirm_threshold and not confirmed["ok"]):
                    allow, why = large_confirm(None, total)
                    if not allow:
                        return False, "", (why or "用户取消下载")
                    confirmed["ok"] = True
                final = os.path.join(save_dir, safe + ext)
                part = final + ".part"
                got = 0
                last_cb = 0.0
                next_disk_check = 32 * 1024 * 1024
                sniff_buf = bytearray()
                pending = []
                sniff_done = False

                def _accept_chunk(f, chunk):
                    nonlocal got, last_cb, next_disk_check
                    f.write(chunk)
                    got += len(chunk)
                    if (large_confirm is not None and not confirmed["ok"]
                            and confirm_threshold > 0 and got > confirm_threshold):
                        allow, why = large_confirm(None, got)
                        if not allow:
                            raise _Declined(why or "用户取消下载")
                        confirmed["ok"] = True
                    if got >= next_disk_check:
                        next_disk_check += 32 * 1024 * 1024
                        try:
                            if shutil.disk_usage(save_dir).free < 16 * 1024 * 1024:
                                raise _DiskFull()
                        except OSError:
                            pass
                    now = time.monotonic()
                    if on_progress and total > 0 and (now - last_cb) >= 0.2:
                        last_cb = now
                        try:
                            on_progress(min(0.999, got / float(total)))
                        except Exception:
                            pass

                def _capture_playlist(prefix_chunks):
                    cap = bytearray(b"".join(prefix_chunks))
                    try:
                        for more in resp.iter_content(256 * 1024):
                            if cancel_check():
                                raise _Canceled()
                            if not more:
                                continue
                            cap.extend(more)
                            if len(cap) >= _MANIFEST_CAPTURE_CAP:
                                break
                    except _Canceled:
                        raise
                    except Exception:
                        pass
                    return _NeedsStream(bytes(cap), final_url=str(getattr(resp, "url", "") or url),
                                        content_type=ct, cookies=_session_cookies(sess))

                with open(part, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=256 * 1024):
                        if cancel_check():
                            raise _Canceled()
                        if not chunk:
                            continue
                        if not sniff_done:
                            pending.append(chunk)
                            if len(sniff_buf) < _PLAYLIST_SNIFF_WINDOW:
                                sniff_buf.extend(chunk[:_PLAYLIST_SNIFF_WINDOW - len(sniff_buf)])
                            if kind != "image" and _looks_like_playlist_bytes(bytes(sniff_buf)):
                                raise _capture_playlist(pending)
                            if len(sniff_buf) >= _PLAYLIST_SNIFF_WINDOW:
                                if defer_text_reject:
                                    raise _BadPayload("该地址返回的是网页/JSON/文本而非媒体文件")
                                sniff_done = True
                                for pc in pending:
                                    _accept_chunk(f, pc)
                                pending = []
                            continue
                        _accept_chunk(f, chunk)
                    if not sniff_done and pending:
                        if kind != "image" and _looks_like_playlist_bytes(bytes(sniff_buf)):
                            raise _capture_playlist(pending)
                        if defer_text_reject:
                            raise _BadPayload("该地址返回的是网页/JSON/文本而非媒体文件")
                        for pc in pending:
                            _accept_chunk(f, pc)
                        pending = []
                if got <= 0:
                    raise _BadPayload("下载内容为空")
                # 下载完成前复查：小型/慢速文本产物可能首窗未命中，再次按播放清单/文本特征核验
                try:
                    with open(part, "rb") as f:
                        recheck = f.read(8192)
                except Exception:
                    recheck = b""
                if kind != "image" and _looks_like_playlist_bytes(recheck):
                    try:
                        with open(part, "rb") as f:
                            full_manifest = f.read(_MANIFEST_CAPTURE_CAP)
                    except Exception:
                        full_manifest = recheck
                    raise _NeedsStream(full_manifest, final_url=str(getattr(resp, "url", "") or url),
                                       content_type=ct, cookies=_session_cookies(sess))
                # 魔数/类型校验
                if kind == "image":
                    if not _looks_like_image(part):
                        raise _BadPayload("图片文件校验未通过")
                else:
                    with open(part, "rb") as f:
                        head = f.read(512).lstrip(b"\xef\xbb\xbf \t\r\n")
                    if not head:
                        raise _BadPayload("下载内容为空")
                    low = head[:256].lower()
                    if head[:1] in (b"{", b"[") or low.startswith(
                            (b"<!doctype", b"<html", b"<head", b"<body", b"<?xml", b"<svg")):
                        raise _BadPayload("返回的是网页/JSON 而非媒体文件")
                    # 增强版4：已知媒体扩展名/容器魔数必须通过严格结构校验（拒绝几十字节伪 MP4/TS）
                    low_ext = str(ext or "").lower()
                    looks_container = (head[4:8] in (b"ftyp", b"styp", b"moov", b"moof", b"mdat", b"wide")
                                       or head[:1] == b"\x47" or head[:3] == b"FLV"
                                       or head[:4] in (b"\x1aE\xdf\xa3", b"OggS", b"RIFF"))
                    if _media_validation is not None and (low_ext in _STRICT_MEDIA_EXTS or looks_container):
                        if not _media_validation.validate_structural(part, expected_kind=low_ext):
                            raise _BadPayload("下载的媒体文件容器结构校验未通过（可能被拦截或为伪媒体）")
                        # H2/H3：直链落盘自身也做真实探流（有 ffmpeg/ffprobe 时），不依赖主程序事后补检。
                        if ffmpeg_path:
                            res = _media_validation.probe_media_with_ffmpeg(part, ffmpeg_path, deep=True)
                            if res is False:
                                raise _BadPayload("下载的媒体文件真实探流/解码校验未通过（码流损坏或不完整）")
                os.replace(part, final)
                part = None
                if on_progress:
                    try:
                        on_progress(1.0)
                    except Exception:
                        pass
                return True, final, ""
            finally:
                try:
                    resp.close()
                except Exception:
                    pass
        finally:
            try:
                if part and os.path.exists(part):
                    os.remove(part)
            except Exception:
                pass
    except _Canceled:
        return False, "", "已取消下载"
    except _Declined as e:
        return False, "", str(e)
    except _DiskFull:
        return False, "", "磁盘空间不足"
    except _NeedsStream:
        if _raise_needs_stream:
            raise
        return False, "", "该地址返回流媒体播放列表，需要 N_m3u8DL-RE 处理"
    except _BadPayload as e:
        return False, "", str(e)
    except requests.RequestException as e:
        msg = str(e)
        if cancel_check():
            return False, "", "已取消下载"
        return False, "", "下载失败：%s" % (msg[:180] or type(e).__name__)
    except OSError as e:
        if getattr(e, "errno", None) == 28 or "No space left" in str(e):
            return False, "", "磁盘空间不足"
        if cancel_check():
            return False, "", "已取消下载"
        return False, "", "写入失败：%s" % (str(e)[:180] or type(e).__name__)
    except Exception as e:
        if cancel_check():
            return False, "", "已取消下载"
        return False, "", "下载异常：%s" % (repr(e)[:180])
    finally:
        try:
            sess.close()
        except Exception:
            pass


class _Canceled(Exception):
    pass


class _Declined(Exception):
    pass


class _DiskFull(Exception):
    pass


class _BadPayload(Exception):
    pass


class _NeedsStream(Exception):
    """响应头/正文表明该地址实际是 HLS/DASH 播放列表，需要改走 NMRE。"""

    def __init__(self, data=None, final_url="", content_type="", cookies=None):
        super().__init__("playlist")
        self.data = bytes(data or b"")
        self.final_url = str(final_url or "")
        self.content_type = str(content_type or "")
        self.cookies = list(cookies or [])


def _captured_manifest_kind(text, url="", content_type=""):
    low = str(text or "").lstrip("\ufeff \t\r\n").lower()
    if low.startswith("#extm3u") or "mpegurl" in str(content_type or "").lower():
        return "hls"
    if "<mpd" in low[:8192] or "dash+xml" in str(content_type or "").lower():
        return "dash"
    try:
        path = urlparse(str(url or "")).path.lower()
        if path.endswith((".m3u8", ".m3u")):
            return "hls"
        if path.endswith(".mpd"):
            return "dash"
    except Exception:
        pass
    return ""


def download_media_item(url, save_dir, save_name, *, kind="video", headers=None, proxy="",
                        ffmpeg_path="", nmre_path="", tmp_dir="", cancel_check=None,
                        on_progress=None, timeout=30.0, large_confirm=None,
                        confirm_threshold=0, nmre_popen=None, live=False, max_sec=0,
                        idle_timeout=120.0, is_stream=None):
    """下载单个媒体条目，返回 (ok, filepath, err)。

    HLS/DASH 且提供 N_m3u8DL-RE 时走 nmre_engine；其余直链走流式下载。
    无回退静默直连：proxy 由调用方按主程序策略解析，空串即显式直连。
    增强版4：响应驱动的清单捕获会连同正文/Cookie/最终 URL 一起复用给 NMRE，
    避免一次性签名清单被探测请求和下载请求重复消耗。
    """
    try:
        os.makedirs(save_dir, exist_ok=True)
    except Exception as e:
        return False, "", "无法创建临时目录：%r" % (e,)
    cancel_check = cancel_check or (lambda: False)
    if cancel_check():
        return False, "", "已取消下载"
    if kind == "image":
        # E5：图片条目只允许直连下载与位图校验，绝不转交 HLS/DASH/NMRE
        is_stream = False
    elif is_stream is None:
        is_stream = False
        if _nmre_engine is not None:
            try:
                fn = getattr(_nmre_engine, "detect_media_kind", None)
                if callable(fn):
                    is_stream = bool(fn(url, headers=headers, proxy=proxy))
                else:
                    is_stream = bool(_nmre_engine.is_hls_or_dash_url(url))
            except Exception:
                is_stream = False
    else:
        is_stream = bool(is_stream)

    def _download_via_nmre(captured=None):
        if not nmre_path or not ffmpeg_path or _nmre_engine is None:
            return False, "", "该地址返回流媒体播放列表，需要 N_m3u8DL-RE 处理"
        use_tmp = tmp_dir or os.path.join(save_dir, "nmre_tmp")
        try:
            os.makedirs(use_tmp, exist_ok=True)
        except Exception:
            pass

        def _lc(proc, size):
            if large_confirm is None:
                return True, ""
            return large_confirm(proc, size)

        safe = _safe_base(save_name)
        m_text = ""
        m_base = ""
        m_kind = ""
        m_cookies = None
        if captured is not None and getattr(captured, "data", b""):
            text = _decode_manifest_payload(captured.data).lstrip("\ufeff \t\r\n\x00")
            mk = _captured_manifest_kind(text, captured.final_url or url, captured.content_type)
            if mk:
                use_snapshot = not live
                if use_snapshot and _nmre_engine is not None:
                    try:
                        live_cls = _nmre_engine.manifest_live_from_text(
                            text, mk, captured.final_url or url,
                            headers=headers, proxy=proxy, allow_variant_fetch=False)
                        if live_cls is True:
                            use_snapshot = False
                    except Exception:
                        pass
                if use_snapshot:
                    m_text = text
                    m_base = captured.final_url or url
                    m_kind = mk
                m_cookies = getattr(captured, "cookies", None) or None
        ok, fp, err = _nmre_engine.download(
            url, save_dir, save_name=safe, headers=headers, proxy=proxy,
            ffmpeg_path=ffmpeg_path, live=bool(live), max_sec=int(max_sec or 0),
            tmp_dir=use_tmp, thread_count=1 if live else 6, timeout=30, retry_count=3,
            idle_timeout=(idle_timeout if live else 0), nmre_path=nmre_path,
            popen=nmre_popen, cancel_check=cancel_check,
            timeout_limit=(max_sec + 180.0) if (live and max_sec > 0) else None,
            large_confirm=_lc, confirm_threshold=confirm_threshold,
            manifest_text=m_text, manifest_base_url=m_base, manifest_kind=m_kind,
            captured_cookies=m_cookies)
        if ok and fp and os.path.isfile(fp):
            return True, fp, ""
        if cancel_check():
            return False, "", "已取消下载"
        return False, "", str(err or "N_m3u8DL-RE 下载失败")

    if is_stream:
        return _download_via_nmre()
    try:
        return _download_direct(
            url, save_dir, save_name, kind=kind, headers=headers, proxy=proxy,
            ffmpeg_path=ffmpeg_path, cancel_check=cancel_check, on_progress=on_progress, timeout=timeout,
            large_confirm=large_confirm, confirm_threshold=confirm_threshold,
            _raise_needs_stream=True)
    except _NeedsStream as exc:
        # 响应驱动兜底：地址路径不显眼但实际返回播放列表时，复用同一份已捕获清单转交 NMRE。
        return _download_via_nmre(captured=exc)
