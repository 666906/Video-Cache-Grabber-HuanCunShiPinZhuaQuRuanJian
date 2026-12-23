# -*- coding: utf-8 -*-
"""跨源重定向与跨站媒体请求的统一安全头策略（v5.2.9 增强版修订）。

规则：同一源（scheme + host + port）内跳转不改变请求头；一旦跨源、跨端口或
HTTPS→HTTP 降级，只保留与身份无关的安全头（UA / Accept / Range / Referer 等），
其余全部剥离。使用白名单而不是固定黑名单，确保用户账号档案里的任意自定义认证头
（X-Weibo-Token、X-Custom-Auth 等）都不会被带到第三方 CDN 或重定向目标。
"""
import urllib.parse

SAFE_CROSS_ORIGIN_HEADERS = frozenset((
    "user-agent", "accept", "accept-language", "accept-encoding",
    "range", "if-range", "referer", "cache-control", "pragma",
    "connection", "dnt", "te", "priority",
    "sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform",
    "sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site", "sec-fetch-user",
))


def header_name(name):
    return str(name or "").strip().lower()


def is_safe_cross_origin_header(name):
    return header_name(name) in SAFE_CROSS_ORIGIN_HEADERS


def filter_cross_origin_headers(headers):
    """返回仅保留安全头的新字典（不修改入参）；空输入原样返回。"""
    if not headers:
        return headers
    return {k: v for k, v in headers.items() if is_safe_cross_origin_header(k)}


def url_origin(url):
    """返回 (scheme, hostname, port)，默认端口归一化。"""
    try:
        u = urllib.parse.urlsplit(str(url or "").strip())
        scheme = (u.scheme or "").lower()
        host = (u.hostname or "").lower().strip(".")
        try:
            port = u.port
        except Exception:
            port = None
        if port is None:
            port = 443 if scheme == "https" else (80 if scheme == "http" else None)
        return scheme, host, port
    except Exception:
        return "", "", None


def redirect_requires_header_strip(src_url, dst_url):
    """跨源（scheme/host/port 任一变化）或 HTTPS→HTTP 降级时返回 True。"""
    a = url_origin(src_url)
    b = url_origin(dst_url)
    if not a[1] or not b[1]:
        return True
    if a != b:
        return True
    return bool(a[0] == "https" and b[0] != "https")


def strip_unsafe_headers_in_place(store):
    """原地剥离 store 中所有非白名单请求头（兼容 dict/urllib 头容器）。"""
    try:
        keys = list(store.keys())
    except Exception:
        return
    for name in keys:
        if not is_safe_cross_origin_header(name):
            try:
                store.pop(name, None)
            except Exception:
                pass