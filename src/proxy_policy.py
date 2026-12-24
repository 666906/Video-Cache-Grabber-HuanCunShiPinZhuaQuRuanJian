# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""代理模式与分流策略（v5.0.1，所有通道共用）。

三档显式模式：
  · smart    ：智能分流（默认）——本机/局域网/国内站点直连，海外与未知站点走上游
  · upstream ：全部走上游（全局）——除本机/局域网外的外网请求都走上游代理
  · direct   ：仅直连——完全忽略外部上游代理

注意：本模块只决定“出站是否使用上游代理”；浏览器/抖音客户端仍会先经过本软件
MITM 监听，保证页面与媒体线索都能被嗅探到。本机/内网地址在任何模式下都直连，
避免把 localhost / 路由管理页 / 局域网 NAS 误送进代理。
"""
import hashlib
import ipaddress
import urllib.parse

PROXY_MODES = ("smart", "upstream", "direct")
DEFAULT_PROXY_MODE = "smart"

_MODE_ALIASES = {
    "smart": "smart",
    "auto": "smart",
    "split": "smart",
    "智能": "smart",
    "智能分流": "smart",
    "分流": "smart",
    "upstream": "upstream",
    "global": "upstream",
    "all": "upstream",
    "proxy": "upstream",
    "全局": "upstream",
    "全部走上游": "upstream",
    "走上游": "upstream",
    "direct": "direct",
    "none": "direct",
    "off": "direct",
    "直连": "direct",
    "仅直连": "direct",
}

# B站页面/接口/官方媒体 CDN 主机（A3 方案 B，刻意保留的设计初衷）：
# B站媒体与探测通道（browser_worker 媒体直链、capture_addon 探测、NMRE 探流）
# 在任何代理模式下都直连，避免海外代理节点触发 B站地区风控/403 导致播放与下载失败。
# 注意：普通“链接下载”（yt-dlp / 用户粘贴链接）仍按 should_use_upstream(media=False)
# 遵循通用规则（smart 直连、upstream 走上游），不要把它和媒体/探测快速通道混为一谈。
BILI_DIRECT_HOSTS = (
    "bilibili.com", "b23.tv", "bilivideo.com", "bilivideo.cn", "hdslb.com",
    "biliapi.com", "biliapi.net",
)

# 国内常见视频站/CDN/登录支付相关域名；site_registry 未收录的长尾域名靠这里兜底。
DOMESTIC_DOMAINS = (
    "bilibili.com", "b23.tv", "bilivideo.com", "bilivideo.cn", "hdslb.com",
    "biliapi.com", "biliapi.net",
    "douyin.com", "iesdouyin.com", "douyinvod.com", "douyincdn.com",
    "douyinstatic.com", "snssdk.com", "bytedance.com", "pstatp.com", "byteimg.com", "bytecdn.cn",
    "amemv.com", "toutiaoimg.com", "toutiaovod.com",
    "baidu.com", "bdstatic.com", "bdimg.com", "bcebos.com",
    "alicdn.com", "aliyuncs.com", "myqcloud.com", "qcloud.com",
    "qq.com", "gtimg.com", "qpic.cn", "weixin.com", "wechat.com", "weixinbridge.com",
    "iqiyi.com", "iqiyipic.com", "qiyipic.com", "71.am",
    "youku.com", "ykimg.com", "tudou.com",
    "mgtv.com", "hitv.com", "imgo.tv",
    "weibo.com", "weibocdn.com", "sinaimg.cn", "sina.com.cn",
    "xiaohongshu.com", "xhscdn.com",
    "kuaishou.com", "yximgs.com", "gifshow.com", "kuaishouzt.com",
    "ixigua.com", "toutiao.com", "acfun.cn", "zhihu.com", "zhimg.com",
    "163.com", "126.net", "127.net", "sohu.com", "cctv.com", "cntv.cn",
    "yangshipin.cn", "people.cn", "xinhuanet.com", "news.cn", "chinadaily.com.cn",
    "thepaper.cn", "pearvideo.com", "ifeng.com", "letv.com", "pptv.com",
    "miguvideo.com", "douyu.com", "huya.com", "1905.com", "hupu.com", "douban.com",
    "kugou.com", "ximalaya.com", "taobao.com", "tb.cn", "jd.com", "3.cn",
    "alipay.com", "alipayobjects.com", "wechatpay.com",
    "meipai.com", "pipix.com", "miaopai.com", "tangdou.com", "xinpianchang.com",
    "yinyuetai.com", "geekbang.org", "lailianjie.com", "missevan.com", "missevan.cn",
)


def norm_proxy_mode(value):
    """把配置/界面/接口传入的代理模式规整为 smart/upstream/direct（非法值回退 smart）。"""
    s = str(value or "").strip().lower()
    return _MODE_ALIASES.get(s, DEFAULT_PROXY_MODE)


def norm_proxy_url(value):
    """规整上游代理 URL：去首尾空白与末尾斜杠，无协议时补 http://。"""
    s = str(value or "").strip().rstrip("/")
    if s and "://" not in s:
        s = "http://" + s
    return s


def redact_proxy_url(value):
    """只保留 scheme://host[:port]，去掉 user:pass@ 与路径，防止密码进入日志/状态文件。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        s = raw if "://" in raw else "http://" + raw
        u = urllib.parse.urlsplit(s)
        scheme = (u.scheme or "http").lower()
        host = u.hostname or ""
        if not host:
            # 解析失败时用正则兜底清掉 userinfo
            return __import__("re").sub(r"(?<=://)[^/@\s]+@", "", raw).rstrip("/")
        host = "[%s]" % host if ":" in host else host
        try:
            port = u.port
        except Exception:
            port = None
        if port is None:
            if scheme == "https":
                port = 443
            elif scheme == "http":
                port = 80
            elif scheme.startswith("socks"):
                port = 1080
            else:
                port = None
        if port is not None:
            return "%s://%s:%d" % (scheme, host, int(port))
        return "%s://%s" % (scheme, host)
    except Exception:
        return ""


def proxy_url_hash(value):
    """代理地址指纹：用于在不保存明文凭据的前提下比对上游是否变化。"""
    raw = norm_proxy_url(value)
    if not raw:
        return ""
    try:
        # 保留 scheme/host/port/凭据/路径的完整信息，仅做规范化大小写
        u = urllib.parse.urlsplit(raw)
        scheme = (u.scheme or "http").lower()
        host = (u.hostname or "").lower()
        host = "[%s]" % host if ":" in host else host
        port = u.port
        if port is None:
            if scheme == "https":
                port = 443
            elif scheme == "http":
                port = 80
            elif scheme.startswith("socks"):
                port = 1080
            else:
                port = 0
        user = urllib.parse.unquote(u.username or "")
        pwd = urllib.parse.unquote(u.password or "")
        path = u.path or ""
        canon = "%s://%s@%s:%s%s" % (scheme, user + (":" + pwd if pwd else ""), host, port, path)
        return hashlib.sha256(canon.encode("utf-8", "replace")).hexdigest()
    except Exception:
        return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()


def is_valid_proxy_mode(value):
    """配置校验用：接受规范值及明确别名，拒绝无法识别的字符串。"""
    s = str(value or "").strip().lower()
    return s in _MODE_ALIASES


def _host_from_url(url):
    try:
        p = urllib.parse.urlsplit(str(url or "").strip())
        return (p.hostname or "").lower().rstrip(".")
    except Exception:
        return ""


def _host_from_hostport(value, default_port=None):
    """解析 host 或 host:port（支持 [IPv6]:port），失败返回空串。"""
    s = str(value or "").strip()
    if not s:
        return ""
    if s.startswith("["):
        end = s.find("]")
        if end < 0:
            return ""
        return s[1:end].lower().rstrip(".")
    # 纯 IPv6（多个冒号且没有端口）直接返回
    if s.count(":") > 1:
        try:
            ipaddress.IPv6Address(s)
            return s.lower()
        except ValueError:
            return ""
    if ":" in s:
        host, port = s.rsplit(":", 1)
        if port.isdigit() or default_port is not None:
            return host.lower().rstrip(".")
        return ""
    return s.lower().rstrip(".")


def is_local_host(host):
    """本机 / 局域网 / 内网主机名：任何代理模式下都直连。"""
    h = str(host or "").strip().lower().strip("[]").rstrip(".")
    if not h:
        return True
    if h in ("localhost", "::1", "ip6-localhost", "ip6-loopback"):
        return True
    if h.endswith((".localhost", ".local", ".lan", ".internal", ".home.arpa")):
        return True
    try:
        ip = ipaddress.ip_address(h)
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified):
            return True
    except ValueError:
        if "." not in h:
            return True
    return False


def is_local_url(url):
    return is_local_host(_host_from_url(url))


def _match_registry_region(host):
    """返回 True=国内注册站，False=海外注册站，None=未匹配/模块不可用。"""
    try:
        import site_registry as _sr
    except Exception:
        return None
    try:
        site = _sr.match_site(host)
        if not site:
            return None
        sid = str(site.get("id") or "")
        if hasattr(_sr, "is_overseas_site"):
            return not bool(_sr.is_overseas_site(sid))
        # 老版本注册表没有 is_overseas_site 时退回分类判断
        for cat in getattr(_sr, "CATEGORIES", []):
            for item in cat.get("sites", []):
                if item.get("id") == sid:
                    return cat.get("id") not in ("global_video", "global_short", "tv_course", "news_media")
    except Exception:
        pass
    return None


def _matches_any(host, domains):
    return any(host == d or host.endswith("." + d) for d in domains)


def is_domestic_host(host):
    """国内站点/国内 CDN（含 .cn 与常见大陆平台域名）。"""
    h = str(host or "").strip().lower().strip("[]").rstrip(".")
    if not h:
        return False
    reg = _match_registry_region(h)
    if reg is not None:
        return bool(reg)
    if h.endswith(".cn") or h.endswith(".中国"):
        return True
    return _matches_any(h, DOMESTIC_DOMAINS)


def is_bilibili_host(host_or_url):
    """判断主机/URL 是否属于 B站页面或官方 CDN（A3 媒体/探测直连例外）。"""
    s = str(host_or_url or "").strip()
    if not s:
        return False
    if "://" in s:
        h = _host_from_url(s)
    else:
        # 可能是 host、host:port 或带路径的写法
        h = _host_from_hostport(s.split("/", 1)[0], default_port=443)
    if not h:
        return False
    return _matches_any(h, BILI_DIRECT_HOSTS)


def should_use_upstream(url=None, mode=DEFAULT_PROXY_MODE, host=None, media=False):
    """是否应把该请求交给上游代理。

    · 本机/局域网/无点主机名：永远 False
    · direct ：False
    · 媒体/探测快速通道（media=True）：B站官方域名永远 False（A3 方案 B，见 BILI_DIRECT_HOSTS）
    · upstream：True（排除本机/局域网；media=False 的普通链接下载保持这一语义）
    · smart  ：已知海外站点或未识别域名 → True；国内站点/CDN → False
    """
    m = norm_proxy_mode(mode)
    if host is None:
        host = _host_from_url(url)
    else:
        host = _host_from_hostport(host)
    if not host or is_local_host(host):
        return False
    if m == "direct":
        return False
    if media and is_bilibili_host(host):
        # B站媒体/探测快速通道：任何模式都直连，避免代理节点触发风控（刻意设计）
        return False
    if m == "upstream":
        return True
    reg = _match_registry_region(host)
    if reg is True:
        return False
    if reg is False:
        return True
    if is_domestic_host(host):
        return False
    # 智能分流下，未识别的域名默认走上游（与旧版“未知域名兜底”一致）
    return True