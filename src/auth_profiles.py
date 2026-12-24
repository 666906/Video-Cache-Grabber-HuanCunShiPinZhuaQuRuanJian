# -*- coding: utf-8 -*-
"""多账号 / Cookie / 请求头管理（v5.1.0）。

设计目标：
  · 一个站点可以保存多个登录态（账号），按站点域名或任务指定的 profile id 选用；
  · 支持 Cookie 字符串、Netscape cookies.txt、JSON 的导入/导出，也支持手动请求头；
  · 所有内容只存在本机 capture 目录，日志/API/界面列表默认脱敏；
  · 严格过滤请求头中的 CR/LF 与 hop-by-hop 字段，避免请求头注入；
  · 为 yt-dlp 导出临时 Netscape Cookie 文件，任务结束由调用方清理（安全模式立即删）。
"""
import atexit
import json
import os
import re
import tempfile
import threading
import time
import urllib.parse
import uuid

from task_store import _default_root as default_root

# 本进程创建的临时 Cookie 文件登记表：异常退出时由 atexit 尽力清理，避免明文残留。
_TEMP_COOKIE_FILES = set()
_TEMP_COOKIE_FILES_LOCK = threading.Lock()


def _cleanup_all_temp_cookie_files():
    with _TEMP_COOKIE_FILES_LOCK:
        paths = list(_TEMP_COOKIE_FILES)
        _TEMP_COOKIE_FILES.clear()
    for p in paths:
        try:
            if p and os.path.isfile(p):
                os.remove(p)
        except Exception:
            pass


atexit.register(_cleanup_all_temp_cookie_files)

PROFILES_FILE_NAME = "accounts.json"
_FORBIDDEN_HEADERS = {
    "host", "content-length", "connection", "transfer-encoding", "upgrade",
    "proxy-connection", "keep-alive", "te", "trailer",
}
_SENSITIVE_HEADERS = {"cookie", "set-cookie", "authorization", "proxy-authorization",
                      "x-api-key", "x-auth-token", "x-csrf-token", "x-xsrf-token", "x-session-id"}
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,80}$")
_HEADER_VALUE_BAD_RE = re.compile(r"[\r\n\x00]")


def profiles_path(path=None):
    if path:
        return os.path.abspath(str(path))
    env = os.environ.get("DY_ACCOUNT_PROFILES_FILE", "").strip()
    if env:
        return os.path.abspath(env)
    return os.path.join(default_root(), PROFILES_FILE_NAME)


def _now():
    return time.time()


def _clean_text(value, limit=4096):
    s = str(value or "")
    s = re.sub(r"[\r\n\x00]+", " ", s).strip()
    return s[:limit]


def _as_bool(v, default=True):
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on", "是", "开启"):
        return True
    if s in ("0", "false", "no", "off", "否", "关闭"):
        return False
    return default


def _safe_float(v, default=0.0):
    try:
        n = float(v)
        if n != n or n in (float("inf"), float("-inf")):
            return default
        return n
    except Exception:
        return default


def _norm_domains(site):
    if isinstance(site, (list, tuple, set)):
        parts = [str(x) for x in site]
    else:
        parts = str(site or "").replace(";", ",").replace("，", ",").replace("\n", ",").split(",")
    out = []
    for part in parts:
        s = part.strip().lower()
        if not s:
            continue
        if "://" in s:
            try:
                s = urllib.parse.urlparse(s).hostname or ""
            except Exception:
                s = ""
        s = s.strip(".")
        if s and re.match(r"^[a-z0-9.-]+$", s) and s not in out:
            out.append(s)
    return out[:30]


def parse_cookie_header(text):
    """把 `a=1; b=2; c="x=y"` 解析为 [(name, value)]，保持顺序并去重（后者覆盖前者）。"""
    ordered = []
    index = {}
    raw = str(text or "").strip()
    if raw.lower().startswith("cookie:"):
        raw = raw.split(":", 1)[1]
    for part in raw.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
            v = v[1:-1]
        if not k or _HEADER_VALUE_BAD_RE.search(k) or _HEADER_VALUE_BAD_RE.search(v):
            continue
        if k in index:
            ordered[index[k]] = (k, v)
        else:
            index[k] = len(ordered)
            ordered.append((k, v))
    return ordered


def _cookie_pairs(profile):
    return parse_cookie_header((profile or {}).get("cookie_header", ""))


def parse_headers(text):
    """解析 `Key: Value` 或 `Key=Value` 多行请求头；过滤非法名称/控制字符/危险头。"""
    out = {}
    if isinstance(text, dict):
        items = list(text.items())
    else:
        items = []
        for line in str(text or "").replace("\r", "\n").split("\n"):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if ":" in line:
                k, v = line.split(":", 1)
            elif "=" in line:
                k, v = line.split("=", 1)
            else:
                continue
            items.append((k, v))
    for k, v in items:
        key = str(k or "").strip()
        val = str(v or "").strip()
        lk = key.lower()
        if not _HEADER_NAME_RE.match(key) or lk in _FORBIDDEN_HEADERS:
            continue
        if _HEADER_VALUE_BAD_RE.search(val):
            continue
        # 同名请求头不区分大小写去重，后者覆盖前者，避免同时发出 User-Agent / user-agent
        for old_k in [x for x in out if x.lower() == lk]:
            out.pop(old_k, None)
        out[key] = val[:2048]
    return out


def sanitize_profile(raw, existing_id=""):
    if not isinstance(raw, dict):
        return None
    name = _clean_text(raw.get("name") or raw.get("label"), 80)
    site = raw.get("site") or raw.get("sites") or raw.get("domains") or ""
    domains = _norm_domains(site)
    cookie_header_pairs = parse_cookie_header(raw.get("cookie_header") if "cookie_header" in raw else raw.get("cookie", ""))
    cookie_header = "; ".join("%s=%s" % (k, v) for k, v in cookie_header_pairs)
    headers = parse_headers(raw.get("headers", {}))
    ua = _clean_text(raw.get("user_agent", ""), 512)
    if ua:
        for old_k in [x for x in headers if x.lower() == "user-agent"]:
            headers.pop(old_k, None)
    p = {
        "id": _clean_text(raw.get("id") or existing_id, 64) or ("acc-" + uuid.uuid4().hex[:12]),
        "name": name or (domains[0] if domains else "default"),
        "domains": domains,
        "cookie_header": cookie_header,
        "headers": headers,
        "user_agent": ua,
        "enabled": _as_bool(raw.get("enabled", True), True),
        "note": _clean_text(raw.get("note", ""), 240),
        "updated": _safe_float(raw.get("updated"), 0.0) or _now(),
    }
    if not p["id"].replace("-", "").replace("_", "").isalnum():
        p["id"] = "acc-" + uuid.uuid4().hex[:12]
    return p


def load_profiles(path=None):
    p = profiles_path(path)
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    items = data.get("profiles") if isinstance(data, dict) else data
    out = []
    if isinstance(items, list):
        seen = set()
        for raw in items:
            prof = sanitize_profile(raw)
            if not prof or prof["id"] in seen:
                continue
            seen.add(prof["id"])
            out.append(prof)
    return out


def save_profiles(profiles, path=None, mode=0o600):
    p = profiles_path(path)
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    clean = []
    for raw in profiles or []:
        prof = sanitize_profile(raw)
        if prof:
            clean.append(prof)
    tmp = p + ".tmp-%s" % uuid.uuid4().hex[:8]
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "profiles": clean}, f, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp, mode)
        except Exception:
            pass
        os.replace(tmp, p)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        raise
    return clean


def add_profile(raw, path=None):
    profiles = load_profiles(path)
    prof = sanitize_profile(raw)
    if not prof:
        raise ValueError("无效的账号配置")
    profiles = [x for x in profiles if x["id"] != prof["id"]]
    profiles.append(prof)
    save_profiles(profiles, path)
    return prof


def update_profile(profile_id, patch, path=None):
    profiles = load_profiles(path)
    for i, prof in enumerate(profiles):
        if prof["id"] == profile_id:
            merged = dict(prof)
            merged.update(patch or {})
            merged["id"] = profile_id
            updated = sanitize_profile(merged, existing_id=profile_id)
            profiles[i] = updated
            save_profiles(profiles, path)
            return updated
    return None


def delete_profile(profile_id, path=None):
    profiles = load_profiles(path)
    kept = [p for p in profiles if p["id"] != profile_id]
    if len(kept) == len(profiles):
        return False
    save_profiles(kept, path)
    return True


def profile_matches(profile, url):
    if not profile or not profile.get("enabled", True):
        return False
    domains = profile.get("domains") or []
    if not domains:
        return True
    host = ""
    try:
        host = (urllib.parse.urlparse(str(url or "")).hostname or "").lower()
    except Exception:
        host = ""
    if not host:
        return False
    for d in domains:
        d = str(d or "").lower().strip(".")
        if not d:
            continue
        if host == d or host.endswith("." + d):
            return True
    return False


def find_profile(url="", profile_id="", profiles=None, path=None):
    """优先按 profile_id 精确取；否则按 URL 域名匹配（越具体域名优先）。"""
    items = profiles if profiles is not None else load_profiles(path)
    pid = str(profile_id or "").strip()
    if pid:
        for p in items:
            if p.get("id") == pid and p.get("enabled", True):
                return p
        return None
    best = None
    best_len = -1
    for p in items:
        if not profile_matches(p, url):
            continue
        domains = p.get("domains") or []
        score = max([len(d) for d in domains] or [0])
        if score > best_len:
            best, best_len = p, score
    return best


def redact_profile(profile, reveal=False):
    if not isinstance(profile, dict):
        return {}
    out = {
        "id": profile.get("id", ""),
        "name": profile.get("name", ""),
        "domains": list(profile.get("domains") or []),
        "enabled": bool(profile.get("enabled", True)),
        "note": profile.get("note", ""),
        "has_cookie": bool(profile.get("cookie_header")),
        "has_headers": bool(profile.get("headers")),
        "user_agent": profile.get("user_agent", ""),
        "cookie_preview": "***" if profile.get("cookie_header") else "",
        "headers_preview": {k: ("***" if k.lower() in _SENSITIVE_HEADERS else v)
                            for k, v in (profile.get("headers") or {}).items()},
    }
    if reveal:
        out["cookie_header"] = profile.get("cookie_header", "")
        out["headers"] = dict(profile.get("headers") or {})
    return out


def headers_for(profile, url=""):
    """返回可合并到 requests/urllib 的请求头字典（含 Cookie/UA/Referer）。"""
    if not profile:
        return {}
    out = dict(parse_headers(profile.get("headers") or {}))
    ua = profile.get("user_agent") or ""
    if ua and not _HEADER_VALUE_BAD_RE.search(ua):
        out["User-Agent"] = ua
    cookie_pairs = _cookie_pairs(profile)
    if cookie_pairs:
        # 显式 Cookie 头优先于 headers 里的旧 Cookie，避免重复
        for k in list(out.keys()):
            if k.lower() == "cookie":
                out.pop(k, None)
        out["Cookie"] = "; ".join("%s=%s" % (k, v) for k, v in cookie_pairs)
    return out


def headers_to_text(headers):
    return "\n".join("%s: %s" % (k, v) for k, v in (headers or {}).items())


def parse_netscape_cookies(text):
    cookies = []
    for line in str(text or "").replace("\r", "\n").split("\n"):
        raw = line.strip()
        if not raw or raw.startswith("# ") or raw == "#":
            continue
        http_only = False
        if raw.startswith("#HttpOnly_"):
            raw = raw[len("#HttpOnly_"):]
            http_only = True
        parts = raw.split("\t")
        if len(parts) < 7:
            continue
        domain, flag, path, secure, expires, name, value = parts[:7]
        if not name or _HEADER_VALUE_BAD_RE.search(name) or _HEADER_VALUE_BAD_RE.search(value):
            continue
        cookies.append({
            "domain": domain.strip().lower(),
            "path": path or "/",
            "secure": str(secure).upper() == "TRUE",
            "expires": expires,
            "name": name.strip(),
            "value": value.strip(),
            "http_only": http_only,
        })
    return cookies


def _domain_key(domain):
    d = str(domain or "").strip().lower().lstrip(".")
    return d


def import_netscape(text, name_prefix="导入", path=None, replace=False):
    """把 Netscape cookies.txt 按可注册域拆成账号配置并保存；每个域名一个 profile。"""
    cookies = parse_netscape_cookies(text)
    if not cookies:
        return []
    grouped = {}
    order = []
    for c in cookies:
        key = _domain_key(c["domain"])
        if not key:
            continue
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(c)
    profiles = [] if replace else load_profiles(path)
    for d in order:
        pairs = parse_cookie_header("; ".join("%s=%s" % (c["name"], c["value"]) for c in grouped[d]))
        header = "; ".join("%s=%s" % (k, v) for k, v in pairs)
        raw = {
            "name": "%s-%s" % (name_prefix, d),
            "site": d,
            "cookie_header": header,
            "enabled": True,
        }
        prof = sanitize_profile(raw)
        existing = next((p for p in profiles if (p.get("domains") or []) == [d]), None)
        if existing:
            prof["id"] = existing["id"]
            profiles[profiles.index(existing)] = prof
        else:
            profiles.append(prof)
        # 同一 profile 里只返回新/更新后的那个
        updated = prof
        profiles = [x for x in profiles if x["id"] != updated["id"]] + [updated]
    saved = save_profiles(profiles, path)
    saved_ids = {p["id"] for p in saved}
    return [p for p in saved if p["id"] in saved_ids and (p.get("domains") or [""])[0] in grouped]


def export_netscape(profiles=None, path=None, only_profile_id=""):
    items = profiles if profiles is not None else load_profiles(path)
    lines = ["# Netscape HTTP Cookie File", "# Exported by Video Cache Grabber"]
    for p in items:
        if only_profile_id and p.get("id") != only_profile_id:
            continue
        pairs = _cookie_pairs(p)
        if not pairs:
            continue
        domains = p.get("domains") or ["."]
        for d in domains:
            dom = "." + d.lstrip(".") if not d.startswith(".") else d
            for k, v in pairs:
                flag = "TRUE" if dom.startswith(".") else "FALSE"
                lines.append("\t".join([dom, flag, "/", "TRUE", "0", k, v]))
    return "\n".join(lines) + "\n"


def cookie_file_for(profile, url=""):
    """写临时 Netscape cookies.txt，返回绝对路径；无 Cookie 返回空字符串。
    profile 未填域名时回退到本次 URL 主机名，避免“匹配所有站点”的档案反而导不出 Cookie。"""
    if not profile or not profile.get("cookie_header"):
        return ""
    pairs = _cookie_pairs(profile)
    if not pairs:
        return ""
    domains = profile.get("domains") or []
    dom = domains[0] if domains else ""
    if not dom:
        try:
            dom = (urllib.parse.urlparse(str(url or "")).hostname or "").lower().strip(".")
        except Exception:
            dom = ""
    if not dom:
        return ""
    dom_clean = dom.lstrip(".")
    # Netscape 约定：.example.com + TRUE 表示包含子域名；裸域 + FALSE 只匹配完全相等主机，
    # 会导致 www.example.com 访问时收不到给 example.com 配置的 Cookie。
    dom_ns = "." + dom_clean
    fd, fp = tempfile.mkstemp(prefix="vcg_cookies_", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("# Netscape HTTP Cookie File\n")
            for k, v in pairs:
                f.write("\t".join([dom_ns, "TRUE", "/", "TRUE", "0", k, v]) + "\n")
        try:
            os.chmod(fp, 0o600)
        except Exception:
            pass
    except Exception:
        try:
            os.close(fd)
        except Exception:
            pass
        try:
            os.remove(fp)
        except Exception:
            pass
        return ""
    with _TEMP_COOKIE_FILES_LOCK:
        _TEMP_COOKIE_FILES.add(fp)
    return fp


def ytdlp_auth_args(profile, url=""):
    """返回 (args, temp_cookie_path)；没有 profile 返回 ([], "")。"""
    if not profile:
        return [], ""
    args = []
    cookie_file = cookie_file_for(profile, url=url)
    if cookie_file:
        args += ["--cookies", cookie_file]
    if profile.get("user_agent"):
        ua = _clean_text(profile["user_agent"], 512)
        if ua:
            args += ["--user-agent", ua]
    for k, v in headers_for(profile, url=url).items():
        if k.lower() in ("cookie", "user-agent"):
            continue
        args += ["--add-header", "%s:%s" % (k, v)]
    return args, cookie_file


def cleanup_cookie_file(path):
    if path:
        with _TEMP_COOKIE_FILES_LOCK:
            _TEMP_COOKIE_FILES.discard(path)
        try:
            os.remove(path)
        except Exception:
            pass