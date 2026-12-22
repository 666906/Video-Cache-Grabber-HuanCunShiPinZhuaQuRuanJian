# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""抖音链接原生解析下载（分享页直链，免 cookies、无水印原片）。

既被主程序 app_core 引用，也被便携 runtime 的 worker_download.py 子进程调用：
  · 主程序不直接在自身进程里联网（避免个别安全软件拦截未签名 exe 的 socket），
    统一交给 runtime\\python.exe 子进程执行。
  · 只下载把 playwm 换成 play 后的无水印地址；如果只有带水印地址，宁可放弃也不下载带水印版本。
"""
import gzip
import json
import os
import re
import ssl
import threading
import urllib.parse
import urllib.request
import zlib

try:
    import download_confirm as _download_confirm
except Exception:
    _download_confirm = None

_DL_CTX = threading.local()

DOUYIN_MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
                    "Mobile/15E148 Safari/604.1")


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


def sanitize_filename(s, n=60):
    s = re.sub(r"[\x00-\x1f\x7f]", " ", s or "")
    s = re.sub(r'[\\/:*?"<>|]', "", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s[:n] or "视频"


def _url_host(u):
    try:
        return (urllib.parse.urlparse(u).hostname or "").lower()
    except Exception:
        return ""


def _active_proxy_for(url=""):
    """按主程序下发的显式代理模式（DY_PROXY_MODE / DY_UPSTREAM_PROXY）选择出站上游。
    智能分流下抖音域名直连；全部走上游时抖音请求也走上游；仅直连时永远直连。"""
    mode = str(os.environ.get("DY_PROXY_MODE") or "smart").strip().lower()
    if mode not in ("smart", "upstream", "direct"):
        mode = "smart"
    if mode == "direct":
        return ""
    up = str(os.environ.get("DY_UPSTREAM_PROXY") or "").strip()
    if not up:
        return ""
    try:
        import proxy_policy as _pp
        return up if _pp.should_use_upstream(url=url, mode=mode) else ""
    except Exception:
        if mode == "upstream":
            h = _url_host(url)
            if not h or h in ("localhost", "::1") or h.startswith("127."):
                return ""
            return up
        return ""


def _build_url_opener(proxy, ctx):
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}),
            urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                       urllib.request.HTTPSHandler(context=ctx))


def _replace_playwm_url(u):
    """只替换 URL 路径中的 playwm（或 playwm. 主机前缀），保留签名/查询串里的同名子串不被破坏。"""
    try:
        p = urllib.parse.urlsplit(u)
        path = re.sub(r"/playwm(?=/|$)", "/play", p.path)
        netloc = p.netloc
        if netloc.lower().startswith("playwm."):
            netloc = "play." + netloc[len("playwm."):]
        return urllib.parse.urlunsplit((p.scheme, netloc, path, p.query, p.fragment))
    except Exception:
        return u.replace("/playwm/", "/play/").replace("playwm", "play")


def is_douyin_video_url(u):
    host = _url_host(u)
    if not (host == "douyin.com" or host.endswith(".douyin.com")
            or host == "iesdouyin.com" or host.endswith(".iesdouyin.com")):
        return False
    low = (u or "").lower()
    return ("v.douyin.com/" in low or "/video/" in low or "/share/video/" in low
            or "/note/" in low or "/slides/" in low
            or "modal_id=" in low or "aweme_id=" in low)


def douyin_aweme_id(u):
    if not u:
        return ""
    low = u.lower()
    m = re.search(r"/(?:share/)?video/(\d{15,25})", low)
    if m:
        return m.group(1)
    m = re.search(r"/(?:share/)?note/(\d{15,25})", low)
    if m:
        return m.group(1)
    m = re.search(r"/(?:share/)?slides/(\d{15,25})", low)
    if m:
        return m.group(1)
    try:
        q = urllib.parse.parse_qs(urllib.parse.urlparse(u).query)
    except Exception:
        q = {}
    for key in ("modal_id", "aweme_id", "vid", "item_id"):
        for v in q.get(key, []):
            if v.isdigit() and len(v) >= 15:
                return v
    return ""


def _decode_body(raw, headers=None):
    """解压 gzip/deflate 页面响应（抖音分享页/重定向页可能压缩）。"""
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


def _http_get_text(url, log=None, limit=2_000_000, timeout=15, proxy=None):
    if proxy is None:
        proxy = _active_proxy_for(url)
    req = urllib.request.Request(url, headers={
        "User-Agent": DOUYIN_MOBILE_UA,
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept-Encoding": "gzip, deflate",
    })
    ctx = _ssl_context()
    with _build_url_opener(proxy, ctx).open(req, timeout=timeout) as r:
        final = r.geturl()
        raw = _decode_body(r.read(limit), r.headers)
        enc = "utf-8"
        try:
            enc = r.headers.get_content_charset() or "utf-8"
        except Exception:
            pass
        return final, raw.decode(enc, "replace")


def _resolve_douyin_id(url, log=None, proxy=None):
    log = log or (lambda s: None)
    aid = douyin_aweme_id(url)
    if aid:
        return aid
    log("正在解析抖音短链接…")
    try:
        final, body = _http_get_text(url, log, limit=300_000, timeout=12, proxy=proxy)
    except Exception as e:
        log(f"短链接解析失败：{e}")
        return ""
    aid = douyin_aweme_id(final)
    if aid:
        return aid
    m = re.search(r"/(?:share/)?video/(\d{15,25})", body or "")
    if m:
        return m.group(1)
    m = re.search(r'"aweme_id"\s*:\s*"(\d{15,25})"', body or "")
    return m.group(1) if m else ""


def _douyin_share_item(aweme_id, log=None, depth=0, cookie="", proxy=None):
    """取抖音作品 dict（含 desc / video.play_addr）。

    v4.2.0：浏览器 Cookie 里带 UIFID（打开过抖音就有）时，优先走 DTDA 移植的官方
    web 详情接口（ABogus + x-secsdk-web-signature，返回多码率无水印流）；
    没有 UIFID 或接口失败，自动回退 iesdouyin 分享页 _ROUTER_DATA 解析。
    """
    log = log or (lambda s: None)
    if proxy is None:
        proxy = _active_proxy_for("https://www.douyin.com/")
    if cookie:
        try:
            import douyin_web as _dw
            if _dw.cookie_has_uifid(cookie):
                res = _dw.extract_video_item(aweme_id, cookie=cookie, proxy=proxy, log=log)
                if res.get("ok") and isinstance(res.get("item"), dict):
                    log("抖音视频：官方 web 详情接口命中（ABogus 签名）")
                    return res["item"]
                if not res.get("skipped"):
                    log(f"抖音 web 详情接口未命中（{res.get('error') or '未知'}），回退分享页")
        except Exception as e:
            log(f"抖音 web 详情接口异常（{type(e).__name__}），回退分享页")
    share_url = f"https://www.iesdouyin.com/share/video/{aweme_id}/"
    final, html = _http_get_text(share_url, log, limit=2_500_000, timeout=15, proxy=proxy)
    m = re.search(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>", html, re.S)
    if not m:
        m2 = re.search(r"/(?:share/)?video/(\d{15,25})", final or "")
        if m2 and str(m2.group(1)) != str(aweme_id) and depth < 2:
            return _douyin_share_item(m2.group(1), log, depth + 1, cookie=cookie, proxy=proxy)
        raise RuntimeError("分享页里没有找到视频数据（页面结构可能已变化）")
    obj = json.loads(m.group(1))
    found = []

    def walk(o):
        if isinstance(o, dict):
            v = o.get("video")
            if isinstance(v, dict) and isinstance(v.get("play_addr"), dict):
                found.append(o)
            for x in o.values():
                walk(x)
        elif isinstance(o, list):
            for x in o:
                walk(x)

    walk(obj)
    if not found:
        raise RuntimeError("分享页数据里没有视频信息")
    for it in found:
        if str(it.get("aweme_id") or "") == str(aweme_id):
            return it
    return found[0]


def mp4_quick_ok(path):
    """纯 Python 校验 MP4：完整扫描顶层盒（防止截断）、ftyp 开头、存在 moov 且含视频编码标识。"""
    try:
        size = os.path.getsize(path)
        if size < 4096:
            return False
        has_ftyp = False
        moov = b""
        with open(path, "rb") as f:
            pos = 0
            boxes = 0
            while pos + 8 <= size and boxes < 4096:
                boxes += 1
                f.seek(pos)
                hdr = f.read(16)
                if len(hdr) < 8:
                    return False
                sz = int.from_bytes(hdr[:4], "big")
                typ = hdr[4:8]
                hlen = 8
                if sz == 1:
                    if len(hdr) < 16:
                        return False
                    sz = int.from_bytes(hdr[8:16], "big")
                    hlen = 16
                elif sz == 0:
                    sz = size - pos
                if sz < hlen or pos + sz > size:
                    return False
                if typ == b"ftyp":
                    has_ftyp = True
                if typ == b"moov" and not moov:
                    f.seek(pos + hlen)
                    moov = f.read(min(sz - hlen, 6 * 1024 * 1024))
                pos += sz
            if pos != size:
                return False
        if not has_ftyp or not moov:
            return False
        return any(tag in moov for tag in (b"avc1", b"hvc1", b"hev1", b"av01", b"vp09", b"mp4v"))
    except Exception:
        return False


def _stream_download_url(url, part_path, total_hint, on_progress=None, cancel_event=None, timeout=30,
                         title="", site="", proxy=None):
    """流式下载到 .part；返回 (ok, err, total_bytes)。注意不要带 Referer（会触发 CDN 403）。
    不设固定大小上限：超过 1 GB 时询问用户确认，磁盘空间不足时直接报错。"""
    on_progress = on_progress or (lambda p: None)
    cancel_event = cancel_event or threading.Event()
    title = title or getattr(_DL_CTX, "title", "")
    site = site or getattr(_DL_CTX, "site", "") or "抖音"
    req = urllib.request.Request(url, headers={
        "User-Agent": DOUYIN_MOBILE_UA,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    })
    ctx = _ssl_context()
    total = int(total_hint or 0)
    got = 0
    cl = 0
    last_pct = -1.0
    _ctx_active = bool(getattr(_DL_CTX, "active", False))
    confirm_checked = bool(_ctx_active and getattr(_DL_CTX, "large_confirmed", False))
    last_disk_check = 0

    def _ask_large(n):
        """返回 (allowed, err_msg)；同一视频多个候选地址只确认一次。"""
        nonlocal confirm_checked
        if _download_confirm is None or confirm_checked or not _download_confirm.needs_confirm(n):
            return True, ""
        confirm_checked = True
        allow, why_c = _download_confirm.request_confirmation(
            n, title=title, site=site, kind="douyin", cancel_event=cancel_event)
        if allow:
            if _ctx_active:
                _DL_CTX.large_confirmed = True
            return True, ""
        if why_c == "cancelled":
            return False, "已取消"
        return False, _download_confirm.declined_message(n, why_c)

    if total > 0:
        _ok, _err = _ask_large(total)
        if not _ok:
            return False, _err, total
    if proxy is None:
        proxy = _active_proxy_for(url)
    try:
        opener = _build_url_opener(proxy, ctx)
        with opener.open(req, timeout=timeout) as r:
            try:
                cl = int(r.headers.get("Content-Length") or 0)
                if cl > 0:
                    total = cl
            except Exception:
                cl = 0
            if _download_confirm is not None:
                if cl > 0:
                    _ok, _err = _ask_large(cl)
                    if not _ok:
                        return False, _err, total
                _disk_err = _download_confirm.disk_space_problem(part_path, max(0, total - got) if total > 0 else 0)
                if _disk_err:
                    return False, _disk_err, total
            with open(part_path, "wb") as f:
                while True:
                    if cancel_event.is_set():
                        return False, "已取消", total
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    if _download_confirm is not None:
                        _ok, _err = _ask_large(got)
                        if not _ok:
                            return False, _err, total
                        if got - last_disk_check >= 32 * 1024 * 1024:
                            last_disk_check = got
                            _known = cl if cl > 0 else total
                            _rem = max(0, _known - got) if _known > 0 else 0
                            _disk_err = _download_confirm.disk_space_problem(part_path, _rem)
                            if _disk_err:
                                return False, _disk_err, total
                    if total > 0:
                        pct = min(99.0, got * 100.0 / total)
                        if pct - last_pct >= 0.5 or (pct >= 99.0 and last_pct < 99.0):
                            last_pct = pct
                            try:
                                on_progress(pct)
                            except Exception:
                                pass
        if got < 4096:
            return False, f"下载内容过小（{got} 字节）", total
        expected = cl if cl > 0 else int(total_hint or 0)
        if expected > 0 and got != expected:
            return False, f"下载不完整（{got} / {expected} 字节）", total
        return True, "", total
    except Exception as e:
        if getattr(e, "errno", None) == 28:  # ENOSPC
            return False, "磁盘空间不足：写入失败（磁盘已满）", total
        return False, f"{type(e).__name__}: {e}", total


# [Author Watermark] Glum Ghost (666906) · GitHub: https://github.com/666906 · 欢迎关注 / Follow on GitHub
def download_douyin_share(url, out_dir, on_line=None, on_progress=None, cancel_event=None, cookie="", proxy=None):
    """抖音链接原生下载。返回 (handled, ok, message, filepath)。
    handled=False 表示无法从分享页解析（可交给 yt-dlp 再试）。
    proxy=None 时按 DY_PROXY_MODE / DY_UPSTREAM_PROXY 自动选择；显式传空串表示直连。"""
    on_line = on_line or (lambda s: None)
    on_progress = on_progress or (lambda p: None)
    cancel_event = cancel_event or threading.Event()
    if not is_douyin_video_url(url):
        return False, False, "", ""
    os.makedirs(out_dir, exist_ok=True)
    if proxy is None:
        proxy = _active_proxy_for(url)
    aid = _resolve_douyin_id(url, on_line, proxy=proxy)
    if not aid:
        on_line("未能从链接里识别出抖音视频 ID")
        return False, False, "", ""
    on_line(f"识别到抖音视频 ID：{aid}")
    try:
        if cookie:
            item = _douyin_share_item(aid, on_line, cookie=cookie, proxy=proxy)
        else:
            item = _douyin_share_item(aid, on_line, proxy=proxy)
    except Exception as e:
        on_line(f"抖音分享页解析失败：{e}")
        return False, False, "", ""
    desc = str(item.get("desc") or "抖音视频").strip()
    video = item.get("video") or {}
    raw_urls = []
    raw_hints = {}
    pas = [video.get("play_addr")]
    for br in (video.get("bit_rate") or []):
        if isinstance(br, dict):
            pas.append(br.get("play_addr"))
    for pa in pas:
        if isinstance(pa, dict):
            try:
                hint = int(pa.get("data_size") or 0)
            except Exception:
                hint = 0
            for u in (pa.get("url_list") or []):
                if isinstance(u, str) and u.startswith("http"):
                    if u not in raw_hints:
                        raw_urls.append(u)
                        raw_hints[u] = hint
                    elif not raw_hints.get(u) and hint:
                        raw_hints[u] = hint
    if not raw_urls:
        on_line("分享页里没有视频地址（可能是图文作品）")
        return True, False, "这个链接是图文作品，或分享页里没有可下载的视频地址", ""
    cands = []
    cand_hints = {}
    for u in raw_urls:
        u2 = _replace_playwm_url(u)
        if "playwm" in u2.lower():
            continue
        if u2 not in cand_hints:
            cands.append(u2)
            cand_hints[u2] = raw_hints.get(u, 0)
        elif not cand_hints.get(u2) and raw_hints.get(u, 0):
            cand_hints[u2] = raw_hints.get(u, 0)
    if not cands:
        return True, False, "分享页只给出了带水印地址，已放弃（不下载带水印版本）", ""
    title = re.split(r"#", desc, maxsplit=1)[0].strip() or desc or "抖音视频"
    base = f"{sanitize_filename(title, 60)}_{str(aid)[-8:]}"
    dest = os.path.join(out_dir, base + ".mp4")
    n = 2
    while os.path.exists(dest):
        dest = os.path.join(out_dir, f"{base}_{n}.mp4")
        n += 1
    part = dest + ".part"
    on_line(f"找到原片直链（{len(cands)} 个候选），开始下载：{desc[:40]}")
    last_err = ""
    _DL_CTX.title = desc[:90]
    _DL_CTX.site = "抖音"
    _DL_CTX.large_confirmed = False
    for idx, u in enumerate(cands):
        if cancel_event.is_set():
            try:
                os.remove(part)
            except Exception:
                pass
            return True, False, "已取消", ""
        on_line(f"尝试地址 {idx + 1}/{len(cands)}：{_url_host(u) or '未知主机'}")
        _DL_CTX.active = True
        try:
            ok, err, _total = _stream_download_url(u, part, cand_hints.get(u, 0), on_progress, cancel_event,
                                                       proxy=proxy)
        finally:
            _DL_CTX.active = False
        if cancel_event.is_set():
            try:
                os.remove(part)
            except Exception:
                pass
            return True, False, "已取消", ""
        if ok:
            if mp4_quick_ok(part):
                try:
                    os.replace(part, dest)
                except Exception as e:
                    last_err = f"保存文件失败：{e}"
                else:
                    try:
                        on_progress(100.0)
                    except Exception:
                        pass
                    on_line(f"已保存原片：{os.path.basename(dest)}")
                    return True, True, "下载完成", dest
            else:
                last_err = "下载完成但 MP4 校验未通过"
                on_line("该地址返回的文件校验未通过，换下一个地址…")
        else:
            last_err = err or "下载失败"
            on_line(f"该地址下载失败：{last_err}")
            if any(tag in last_err for tag in ("用户取消下载", "等待用户确认", "已取消下载", "磁盘空间不足")):
                try:
                    os.remove(part)
                except Exception:
                    pass
                break
        try:
            os.remove(part)
        except Exception:
            pass
    return True, False, f"抖音原片下载失败：{last_err or '没有可用地址'}", ""
