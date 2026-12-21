# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""抖音 Web 接口适配（v4.2.0，直接移植上游方案并改造）。

上游来源（均已保留原项目许可与署名，许可兼容）：
  · Evil0ctal/Douyin_TikTok_Download_API（Apache-2.0）
      - signing/native/abogus.py  → douyin_abogus.py（纯 Python a_bogus）
      - signing/native/sm3.py     → douyin_sm3.py（SM3 摘要）
      - signing/native/websign.py → douyin_websign.py（x-secsdk-web-signature）
      - signing/native/tokens.py  → 假 msToken / verify_fp 生成、ttwid 注册
      - platforms/douyin/params.py → base_params / live_room_params 参数集
      - platforms/douyin/parser.py → 详情 payload 的 play_addr / bit_rate 解析
  · ihmily/DouyinLiveRecorder（MIT）
      - 直播清晰度映射思路（FULL_HD1 优先于 HD1/SD1/SD2）与 hls/flv 双通道

相对上游的改造：
  1. 只依赖 Python 标准库（urllib + CookieJar），不引入 httpx / structlog；
  2. 同步调用、每次调用独立会话与独立随机源，天然线程安全，无全局缓存；
  3. 直播 `live.douyin.com/webcast/room/web/enter/` 接口 2026-12-21 实测无需 UIFID，
     带 ttwid + s_v_web_id + 假 msToken + a_bogus 即返回 200；额外解析
     live_core_sdk_data.pull_data.stream_data，拿到原画(origin)/超高清(uhd) 流并排在最前；
  4. 视频详情 `/aweme/v1/web/aweme/detail/` 受 UIFID 保护：只有调用方 Cookie 里带
     UIFID（浏览器打开过抖音自然就有）才发签名请求；没有就立即跳过，由 douyin_share
     分享页解析兜底，不在错误路径上浪费用户时间；
  5. 任何异常都不抛出，统一返回 {"ok": False, ...}；摘要/错误文本绝不包含带签名 URL。
"""
import gzip
import http.cookiejar
import json
import random
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib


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

from douyin_abogus import ABogus, browser_info_from_screen
import douyin_websign

_DESKTOP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")

_TTWID_URL = "https://ttwid.bytedance.com/ttwid/union/register/"
_TTWID_BODY = json.dumps({
    "region": "cn", "aid": 1768, "needFid": False, "service": "www.ixigua.com",
    "migrate_info": {"ticket": "", "source": "node"},
    "cbUrlProtocol": "https", "union": True,
})
_DETAIL_API = "https://www.douyin.com/aweme/v1/web/aweme/detail/"
_LIVE_API = "https://live.douyin.com/webcast/room/web/enter/"

_MS_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+-"
_VERIFY_FP_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"

# DTDA platforms/douyin/params.py：base_params(DEFAULT_PROFILE) 的等价常量（Chrome 130 / Win10）
_BASE_PARAMS = {
    "device_platform": "webapp",
    "aid": "6383",
    "channel": "channel_pc_web",
    "pc_client_type": "1",
    "version_code": "290100",
    "version_name": "29.1.0",
    "cookie_enabled": "true",
    "screen_width": "1920",
    "screen_height": "1080",
    "browser_language": "zh-CN",
    "browser_platform": "Win32",
    "browser_name": "Chrome",
    "browser_version": "130.0.0.0",
    "browser_online": "true",
    "engine_name": "Blink",
    "engine_version": "130.0.0.0",
    "os_name": "Windows",
    "os_version": "10",
    "cpu_core_num": "12",
    "device_memory": "8",
    "platform": "PC",
    "downlink": "10",
    "effective_type": "4g",
    "round_trip_time": "0",
    "update_version_code": "170400",
}

# DTDA platforms/douyin/params.py：_live_site_params(DEFAULT_PROFILE) + live_room_params
_LIVE_BASE_PARAMS = {
    "aid": "6383",
    "app_name": "douyin_web",
    "live_id": "1",
    "device_platform": "web",
    "language": "zh-CN",
    "enter_from": "web_live",
    "cookie_enabled": "true",
    "screen_width": "1920",
    "screen_height": "1080",
    "browser_language": "zh-CN",
    "browser_platform": "Win32",
    "browser_name": "Chrome",
    "browser_version": "130.0.0.0",
}

# 清晰度排序（越小越清晰）。键统一小写比较。
_LIVE_Q_RANK = {
    "origin": 0, "orig": 0, "原画": 0,
    "uhd": 1, "bd": 1, "蓝光": 1,
    "full_hd1": 2, "full_hd": 2, "超清": 2,
    "hd": 3, "hd1": 3, "高清": 3,
    "md": 4, "sd": 5, "sd1": 5, "标清": 5,
    "sd2": 6, "ld": 7, "ld1": 7, "sd3": 7, "流畅": 7,
}
# 查表前会把清晰度名去掉下划线/空格/连字符（FULL_HD1 -> fullhd1），
# 所以表的 key 也必须归一化，否则 full_hd1 / full_hd 永远匹配不到而掉进正则的模糊档位。
_LIVE_Q_RANK_NORM = {re.sub(r"[\s\-_]+", "", k.strip().lower()): v for k, v in _LIVE_Q_RANK.items()}


# ======================================================================
# 访客令牌（移植 DTDA tokens.py 的本地生成部分）
# ======================================================================
def _to_base36(value):
    if value <= 0:
        return "0"
    digits = []
    while value > 0:
        r = value % 36
        digits.append(str(r) if r < 10 else chr(ord("a") + r - 10))
        value //= 36
    return "".join(reversed(digits))


def gen_verify_fp(now_ms=None, rng=None):
    """生成 verify_fp / s_v_web_id：verify_<base36 毫秒>_<36 位 UUID v4 骨架>。"""
    source = rng or random.Random()
    ms = now_ms if now_ms is not None else round(time.time() * 1000)
    tail = [""] * 36
    for idx in (8, 13, 18, 23):
        tail[idx] = "_"
    tail[14] = "4"
    size = len(_VERIFY_FP_ALPHABET)
    for idx in range(36):
        if tail[idx]:
            continue
        pos = int(source.random() * size)
        if idx == 19:
            pos = (3 & pos) | 8
        tail[idx] = _VERIFY_FP_ALPHABET[pos]
    return "verify_" + _to_base36(ms) + "_" + "".join(tail)


def gen_false_ms_token(length=126, rng=None, suffix="=="):
    """本地生成假 msToken（DTDA 实测抖音接受本地假 token）。"""
    source = rng or random.Random()
    n = max(0, int(length or 0))
    return "".join(source.choice(_MS_ALPHABET) for _ in range(n)) + suffix


def cookie_has_uifid(cookie):
    """Cookie 头里是否带 UIFID（抖音签名接口的访客标识）。"""
    return bool(douyin_websign.pick_uifid(_parse_cookie_header(cookie)))


def _parse_cookie_header(cookie):
    out = {}
    for part in str(cookie or "").split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"')
        if k:
            out[k] = v
    return out


def _decode_body(raw, headers=None):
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


# ======================================================================
# HTTP 会话（标准库，独立 CookieJar，默认绕过系统代理）
# ======================================================================
class _Session:
    def __init__(self, cookie="", proxy="", timeout=10.0):
        try:
            self.timeout = max(3.0, min(60.0, float(timeout or 10.0)))
        except Exception:
            self.timeout = 10.0
        self.jar = http.cookiejar.CookieJar()
        handlers = [urllib.request.HTTPCookieProcessor(self.jar)]
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        else:
            handlers.append(urllib.request.ProxyHandler({}))
        try:
            handlers.append(urllib.request.HTTPSHandler(context=_ssl_context()))
        except Exception:
            pass
        self.opener = urllib.request.build_opener(*handlers)
        self.incoming = _parse_cookie_header(cookie)

    def cookie_map(self, extra=None):
        """合并 Cookie：调用方快照 < 本次会话服务端新下发的 Set-Cookie < 本次显式补发/刷新。
        服务端在本次会话里刷新过的值（如新 ttwid）优先于浏览器旧快照；extra 用于本次强制刷新
        的令牌（如假 msToken），优先级最高。"""
        out = {k: v for k, v in self.incoming.items() if v}
        for c in self.jar:
            if c.value:
                out[c.name] = c.value
        for k, v in (extra or {}).items():
            if v:
                out[k] = v
        return out

    def request(self, method, url, headers=None, data=None, timeout=None, max_bytes=3_000_000):
        """返回 (status, raw_bytes)；网络异常统一折成 status=0，不抛异常。"""
        try:
            hdrs = dict(headers or {})
            if not any(str(k).lower() == "accept-encoding" for k in hdrs):
                hdrs["Accept-Encoding"] = "gzip, deflate"
            req = urllib.request.Request(str(url), data=data, headers=hdrs, method=method)
            with self.opener.open(req, timeout=timeout or self.timeout) as r:
                raw = _decode_body(r.read(int(max_bytes)), r.headers)
                return int(r.getcode() or 200), raw
        except urllib.error.HTTPError as e:
            try:
                raw = e.read(200_000)
            except Exception:
                raw = b""
            raw = _decode_body(raw, getattr(e, "headers", None))
            return int(e.code or 0), raw
        except Exception:
            return 0, b""


def _register_ttwid(session, ua, timeout):
    """向字节 ttwid 注册接口领访客 ttwid（失败不抛异常，返回是否拿到）。"""
    data = _TTWID_BODY.encode("utf-8")
    st, _raw = session.request(
        "POST", _TTWID_URL,
        headers={"Content-Type": "text/plain", "User-Agent": ua},
        data=data, timeout=min(8.0, max(3.0, timeout)))
    if st != 200:
        return False
    return bool(session.cookie_map().get("ttwid"))


def _json_headers(referer, ua, session, extra=None):
    cookies = session.cookie_map(extra)
    hdrs = {
        "User-Agent": ua,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
        "Referer": referer,
    }
    ck = "; ".join("%s=%s" % (k, v) for k, v in cookies.items() if v)
    if ck:
        hdrs["Cookie"] = ck
    return hdrs


# ======================================================================
# 签名组装（DTDA NativeSigner._sign_a_bogus + _add_web_signature 的等价实现）
# ======================================================================
def _signed_query(params, ua, cookies):
    """返回 (query, extra_headers)。

    · a_bogus 覆盖 urlencode(params) 原串，追加 `&a_bogus=<percent-encoded>`；
    · Cookie 带 UIFID 时，再按 DTDA 的顺序追加 verifyFp/fp（取 s_v_web_id Cookie）
      并生成 x-secsdk-web-signature；没有 UIFID 则保持不签名（受保护接口会 403，
      未受保护的直播接口正常 200 —— 2026-12-21 实测）。
    """
    query = urllib.parse.urlencode(params)
    bogus = ABogus(ua, browser_info=browser_info_from_screen(1920, 1080, "Win32")).get_value(query)
    q = "%s&a_bogus=%s" % (query, urllib.parse.quote(bogus, safe=""))
    headers = {}
    uifid = douyin_websign.pick_uifid(cookies)
    if not uifid:
        return q, headers
    pairs = []
    for part in q.split("&"):
        if not part:
            continue
        name, _, value = part.partition("=")
        pairs.append((urllib.parse.unquote(name), urllib.parse.unquote(value)))
    verify_fp = (cookies or {}).get(douyin_websign.VERIFY_FP_COOKIE)
    if verify_fp:
        for name in douyin_websign.VERIFY_FP_PARAMS:
            pairs.append((name, verify_fp))
    signed_query, _sig, wh = douyin_websign.sign(pairs, uifid)
    headers.update(wh)
    return signed_query, headers


# ======================================================================
# 直播接口
# ======================================================================
def _rank_of_quality(name):
    key = re.sub(r"[\s\-_]+", "", str(name or "").strip().lower())
    if key in _LIVE_Q_RANK_NORM:
        return _LIVE_Q_RANK_NORM[key]
    m = re.fullmatch(r"(?:full)?hd(\d+)", key)
    if m:
        return 2 + int(m.group(1))
    m = re.fullmatch(r"sd(\d+)", key)
    if m:
        return 4 + int(m.group(1))
    return 50


def _add_url(pairs, url, rank):
    u = str(url or "").strip().replace("\\u0026", "&").replace("\\/", "/")
    if u.startswith("//"):
        u = "https:" + u
    if u.startswith(("http://", "https://")):
        pairs.append((rank, u))


def live_stream_lists(stream_url):
    """把 stream_url 对象拆成按清晰度排序的 (hls 列表, flv 列表)，去重保序。"""
    hls_pairs, flv_pairs = [], []
    su = stream_url if isinstance(stream_url, dict) else {}
    # 1) SDK stream_data：origin / uhd / hd / md / sd / ld 各含 main/backup 的 hls/flv
    try:
        sdk = su.get("live_core_sdk_data") or {}
        pull = sdk.get("pull_data") if isinstance(sdk, dict) else None
        sd = pull.get("stream_data") if isinstance(pull, dict) else None
        if isinstance(sd, str) and sd.strip():
            sd = json.loads(sd)
        if isinstance(sd, dict):
            data = sd.get("data") if isinstance(sd.get("data"), dict) else sd
            if isinstance(data, dict):
                items = sorted(data.items(), key=lambda kv: (_rank_of_quality(kv[0]),))
                for qname, qv in items:
                    if not isinstance(qv, dict):
                        continue
                    rank = _rank_of_quality(qname)
                    for slot in ("main", "backup"):
                        s = qv.get(slot)
                        if not isinstance(s, dict):
                            continue
                        _add_url(hls_pairs, s.get("hls"), rank)
                        _add_url(flv_pairs, s.get("flv"), rank)
    except Exception:
        pass
    # 2) hls_pull_url_map / flv_pull_url（普通清晰度映射，DLR 所用字段）
    for key, target in (("hls_pull_url_map", hls_pairs), ("flv_pull_url", flv_pairs)):
        mp = su.get(key)
        if isinstance(mp, dict):
            for qname, u in sorted(mp.items(), key=lambda kv: (_rank_of_quality(kv[0]),)):
                _add_url(target, u, _rank_of_quality(qname))
    # 3) 单条 hls_pull_url
    _add_url(hls_pairs, su.get("hls_pull_url"), 6)
    # 4) pull_datas（部分版本为清晰度→地址映射）
    pd = su.get("pull_datas")
    if isinstance(pd, dict):
        for qname, u in pd.items():
            if isinstance(u, str) and u.startswith(("http://", "https://")):
                if ".flv" in u.lower().split("?")[0]:
                    _add_url(flv_pairs, u, _rank_of_quality(qname))
                else:
                    _add_url(hls_pairs, u, _rank_of_quality(qname))

    def _ordered(pairs):
        seen, out = set(), []
        for _rank, u in sorted(pairs, key=lambda x: x[0]):
            if u not in seen:
                seen.add(u)
                out.append(u)
        return out

    return _ordered(hls_pairs), _ordered(flv_pairs)


def extract_live(web_rid, cookie="", proxy="", timeout=10.0, log=None):
    """抖音直播 Web enter 接口提取。永不抛异常。

    成功: {"ok": True, "live": True, "id", "title", "author", "room_id", "status",
           "hls": [...], "flv": [...], "headers": {...}, "engine": "douyin_web_abogus"}
    未开播: {"ok": False, "offline": True, "error": "..."}
    """
    log = log or (lambda s: None)
    rid = str(web_rid or "").strip()
    if not rid.isdigit():
        return {"ok": False, "site": "douyin", "error": "抖音直播间号无效"}
    try:
        session = _Session(cookie=cookie, proxy=proxy, timeout=timeout)
        ua = _DESKTOP_UA
        pre = session.cookie_map()
        if not pre.get("ttwid"):
            _register_ttwid(session, ua, session.timeout)
        extra = {}
        if not session.cookie_map().get("s_v_web_id"):
            extra["s_v_web_id"] = gen_verify_fp()
        # 浏览器快照里的 msToken 可能早已过期（有效期远短于登录态）；DTDA 实测随机假 token
        # 即可通过，故每次直播请求都用新鲜 126 字符假 msToken，Cookie 与查询参数保持一致。
        extra["msToken"] = gen_false_ms_token()
        cookies = session.cookie_map(extra)
        params = dict(_LIVE_BASE_PARAMS)
        params["web_rid"] = rid
        params["enter_source"] = ""
        params["is_need_double_stream"] = "false"
        params["msToken"] = cookies.get("msToken") or gen_false_ms_token()
        query, wh = _signed_query(params, ua, cookies)
        hdrs = _json_headers("https://live.douyin.com/", ua, session, extra)
        hdrs.update(wh)
        st, raw = session.request("GET", "%s?%s" % (_LIVE_API, query), headers=hdrs)
        if st != 200:
            log("抖音直播接口返回 HTTP %s" % st)
            return {"ok": False, "site": "douyin", "error": "直播接口返回 HTTP %s" % st}
        try:
            j = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return {"ok": False, "site": "douyin", "error": "直播接口返回非 JSON 数据"}
        if not isinstance(j, dict):
            return {"ok": False, "site": "douyin", "error": "直播接口返回格式异常"}
        code = j.get("status_code")
        data = j.get("data") if isinstance(j.get("data"), dict) else {}
        rooms = data.get("data") if isinstance(data.get("data"), list) else []
        if code not in (0, None):
            msg = str(j.get("status_msg") or "").strip()[:80]
            return {"ok": False, "site": "douyin", "error": "直播接口 status_code=%s %s" % (code, msg)}
        if not rooms:
            return {"ok": False, "site": "douyin", "offline": True,
                    "error": "直播接口未返回房间信息（可能未开播或房间不存在）"}
        room = rooms[0] if isinstance(rooms[0], dict) else {}
        status = room.get("status")
        title = str(room.get("title") or "").strip()
        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        owner = room.get("owner") if isinstance(room.get("owner"), dict) else {}
        author = str(owner.get("nickname") or user.get("nickname") or "").strip()
        if status is not None and str(status) != "2":
            return {"ok": False, "site": "douyin", "offline": True,
                    "error": "主播当前未开播（status=%s）" % status}
        hls, flv = live_stream_lists(room.get("stream_url") or {})
        if not hls and not flv:
            return {"ok": False, "site": "douyin", "offline": True,
                    "error": "直播流列表为空（未开播或需要登录）"}
        log("抖音直播接口命中：%s（HLS %d 路 / FLV %d 路）" % (title or rid, len(hls), len(flv)))
        return {
            "ok": True, "site": "douyin", "live": True, "id": rid,
            "room_id": str(room.get("id_str") or ""), "status": status,
            "title": title or ("抖音直播_" + rid), "author": author,
            "hls": hls, "flv": flv, "entries": [],
            "headers": {"referer": "https://live.douyin.com/", "user_agent": ua},
            "engine": "douyin_web_abogus",
        }
    except Exception as e:
        return {"ok": False, "site": "douyin", "error": "抖音直播接口异常：" + type(e).__name__}


# ======================================================================
# 视频详情接口（需 Cookie 带 UIFID）
# ======================================================================
def extract_video_item(aweme_id, cookie="", proxy="", timeout=10.0, log=None):
    """抖音 Web 详情接口（ABogus + x-secsdk-web-signature）。返回 {"ok", "item"}。

    没有 UIFID Cookie 时不做无谓请求，直接返回 skipped=True。
    """
    log = log or (lambda s: None)
    aid = str(aweme_id or "").strip()
    if not aid.isdigit():
        return {"ok": False, "skipped": True, "error": "抖音作品 ID 无效"}
    if not cookie_has_uifid(cookie):
        return {"ok": False, "skipped": True,
                "error": "Cookie 缺少 UIFID（浏览器打开过抖音后自动获得），改用分享页解析"}
    try:
        session = _Session(cookie=cookie, proxy=proxy, timeout=timeout)
        cookies = session.cookie_map()
        extra = {}
        if not cookies.get("s_v_web_id"):
            extra["s_v_web_id"] = gen_verify_fp()
        # 同直播接口：强制用新鲜假 msToken，避免使用浏览器里已过期的旧 msToken 导致签名请求被拒
        extra["msToken"] = gen_false_ms_token()
        cookies = session.cookie_map(extra)
        ua = _DESKTOP_UA
        params = dict(_BASE_PARAMS)
        params["aweme_id"] = aid
        params["msToken"] = cookies.get("msToken") or gen_false_ms_token()
        query, wh = _signed_query(params, ua, cookies)
        hdrs = _json_headers("https://www.douyin.com/", ua, session, extra)
        hdrs.update(wh)
        st, raw = session.request("GET", "%s?%s" % (_DETAIL_API, query), headers=hdrs)
        if st != 200:
            log("抖音详情接口返回 HTTP %s" % st)
            return {"ok": False, "error": "详情接口返回 HTTP %s" % st}
        try:
            j = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return {"ok": False, "error": "详情接口返回非 JSON 数据"}
        if not isinstance(j, dict):
            return {"ok": False, "error": "详情接口返回格式异常"}
        code = j.get("status_code")
        if code not in (0, None):
            msg = str(j.get("status_msg") or "").strip()[:80]
            return {"ok": False, "error": "详情接口 status_code=%s %s" % (code, msg)}
        ad = j.get("aweme_detail")
        if not isinstance(ad, dict) or not ad:
            return {"ok": False, "error": "详情接口没有作品数据（可能已删除/私密/地区限制）"}
        return {"ok": True, "item": ad, "engine": "douyin_web_abogus"}
    except Exception as e:
        return {"ok": False, "error": "抖音详情接口异常：" + type(e).__name__}


def _clean_play_url(url):
    """把播放地址里的 playwm 改为无水印 play：只替换路径/主机前缀，保留查询串原样
    （查询参数里的签名/令牌若恰好含 playwm 子串不能被破坏）。"""
    try:
        from douyin_share import _replace_playwm_url
        return _replace_playwm_url(url)
    except Exception:
        return str(url)


def _video_streams(item):
    """把详情/分享页作品里的 video.play_addr + bit_rate[*].play_addr 整理成流列表。"""
    video = item.get("video") if isinstance(item, dict) else None
    if not isinstance(video, dict):
        return []
    blocks = []
    if isinstance(video.get("play_addr"), dict):
        blocks.append(video["play_addr"])
    for br in (video.get("bit_rate") or []):
        if isinstance(br, dict) and isinstance(br.get("play_addr"), dict):
            blocks.append(br["play_addr"])
    streams, seen = [], set()
    for pa in blocks:
        urls = [u for u in (pa.get("url_list") or []) if isinstance(u, str) and u.startswith("http")]
        if not urls:
            continue
        try:
            w = int(pa.get("width") or 0)
            h = int(pa.get("height") or 0)
        except Exception:
            w = h = 0
        short = min(w, h) if (w and h) else max(w, h)
        try:
            size = int(pa.get("data_size") or 0)
        except Exception:
            size = 0
        primary = _clean_play_url(urls[0])
        if primary in seen:
            continue
        seen.add(primary)
        bu = [_clean_play_url(u) for u in urls[1:4]]
        streams.append({
            "url": primary,
            "quality": ("%dP" % short) if short else "原画",
            "height": short,
            "ext": ".mp4",
            "size": size,
            "backup": bu,
            "referer": "https://www.douyin.com/",
            "origin": "https://www.douyin.com",
            "user_agent": "",
            "headers": {},
        })
    streams.sort(key=lambda s: (-(s.get("height") or 0), -(s.get("size") or 0)))
    return streams


def extract_video_result(aweme_id, cookie="", proxy="", timeout=10.0, log=None):
    """详情接口提取并整理为统一结果（供 site_extractors / 测试使用）。"""
    res = extract_video_item(aweme_id, cookie=cookie, proxy=proxy, timeout=timeout, log=log)
    if not res.get("ok"):
        return res
    item = res["item"]
    streams = _video_streams(item)
    if not streams:
        return {"ok": False, "error": "作品里没有视频流（可能是图文/相册作品）"}
    author = item.get("author") if isinstance(item.get("author"), dict) else {}
    return {
        "ok": True, "id": str(item.get("aweme_id") or aweme_id),
        "title": str(item.get("desc") or "抖音视频").strip(),
        "author": str(author.get("nickname") or ""),
        "streams": streams, "engine": "douyin_web_abogus",
    }