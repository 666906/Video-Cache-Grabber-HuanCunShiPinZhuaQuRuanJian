# -*- coding: utf-8 -*-
"""资源过滤规则（v4.8.0）。

规则来源优先级：
  1) ROOT/resource_filter.json（app_core.save_config 原子写入，插件/worker 按 mtime 热加载）
  2) 环境变量 DY_RESOURCE_FILTER（JSON 字符串）
  3) 内置默认：全部允许

支持规则：
  · ext_allow / ext_block：按 URL 路径扩展名（不含点，逗号/空格分隔）
  · mime_allow：MIME 片段白名单（如 video/, application/vnd.apple.mpegurl）；空=不限
  · size_min_mb / size_max_mb：已知大小范围（0=不限；大小未知时不拦截）
  · url_include / url_exclude：URL 正则（包含/排除，排除优先）
"""
import json
import os
import re
import time


def _default_root():
    return os.path.abspath(os.environ.get("DY_CAPTURE_ROOT") or os.path.join(
        os.environ.get("LOCALAPPDATA") or os.path.join(
            os.environ.get("USERPROFILE") or os.path.expanduser("~"), "AppData", "Local"),
        "DouyinVideoHelper", "capture"))


ROOT = _default_root()
FILTER_FILE = os.path.join(ROOT, "resource_filter.json")
DEFAULT_RULES = {
    "ext_allow": [],
    "ext_block": [],
    "mime_allow": [],
    "size_min_mb": 0.0,
    "size_max_mb": 0.0,
    "url_include": "",
    "url_exclude": "",
}
_CACHE = {"sig": "init", "rules": None}


def set_root(root):
    global ROOT, FILTER_FILE
    ROOT = os.path.abspath(str(root or ""))
    FILTER_FILE = os.path.join(ROOT, "resource_filter.json")
    _CACHE["sig"] = "init"
    _CACHE["rules"] = None


def normalize_ext_list(raw):
    """规整扩展名列表（去点、小写、去重、限制 60 个）。非法 token 丢弃。"""
    if isinstance(raw, (list, tuple)):
        text = ",".join(str(x or "") for x in raw)
    else:
        text = str(raw or "")
    out = []
    for tok in re.split(r"[\s,;，；]+", text.strip()):
        t = tok.strip().lower().lstrip("*.").strip(".")
        if not t:
            continue
        if len(t) > 16 or not re.match(r"^[a-z0-9][a-z0-9+_-]*$", t):
            continue
        if t not in out:
            out.append(t)
        if len(out) >= 60:
            break
    return out


def normalize_mime_list(raw):
    if isinstance(raw, (list, tuple)):
        text = ",".join(str(x or "") for x in raw)
    else:
        text = str(raw or "")
    out = []
    for tok in re.split(r"[\s,;，；]+", text.strip()):
        t = tok.strip().lower()
        if not t or len(t) > 80:
            continue
        if not re.match(r"^[a-z0-9.+-]+(?:/[a-z0-9.+*_-]*)?$", t):
            continue
        if t not in out:
            out.append(t)
        if len(out) >= 40:
            break
    return out


def _norm_size_mb(v):
    try:
        n = float(v)
    except Exception:
        return 0.0
    if n != n or n < 0:
        return 0.0
    return min(n, 1024.0 * 1024.0)


def normalize_rules(raw):
    """把配置/JSON 字典规整成标准规则；缺失键按默认值。"""
    src = raw if isinstance(raw, dict) else {}
    # 兼容直接传 app_core 配置（capture_* 键）或 resource_filter.json（短键）
    ext_allow = src.get("ext_allow", src.get("capture_ext_allow", ""))
    ext_block = src.get("ext_block", src.get("capture_ext_block", ""))
    mime_allow = src.get("mime_allow", src.get("capture_mime_allow", ""))
    size_min = src.get("size_min_mb", src.get("capture_size_min_mb", 0))
    size_max = src.get("size_max_mb", src.get("capture_size_max_mb", 0))
    url_include = src.get("url_include", src.get("capture_url_include", ""))
    url_exclude = src.get("url_exclude", src.get("capture_url_exclude", ""))
    return {
        "ext_allow": normalize_ext_list(ext_allow),
        "ext_block": normalize_ext_list(ext_block),
        "mime_allow": normalize_mime_list(mime_allow),
        "size_min_mb": _norm_size_mb(size_min),
        "size_max_mb": _norm_size_mb(size_max),
        "url_include": str(url_include or "").strip()[:300],
        "url_exclude": str(url_exclude or "").strip()[:300],
    }


def validate_rules(raw, lang="zh"):
    """返回错误列表（空 = 合法）：校验正则可编译、大小范围合理。"""
    errs = []
    r = normalize_rules(raw)
    try:
        if r["url_include"]:
            re.compile(r["url_include"])
    except Exception:
        errs.append("URL 包含正则无效" if lang != "en" else "Invalid URL include regex")
    try:
        if r["url_exclude"]:
            re.compile(r["url_exclude"])
    except Exception:
        errs.append("URL 排除正则无效" if lang != "en" else "Invalid URL exclude regex")
    if r["size_min_mb"] > 0 and r["size_max_mb"] > 0 and r["size_max_mb"] < r["size_min_mb"]:
        errs.append("最小文件大小不能大于最大文件大小" if lang != "en"
                    else "Minimum size cannot be greater than maximum size")
    # 检查原始字符串里是否出现被丢弃的非法扩展名 token
    src = raw if isinstance(raw, dict) else {}
    for key, label_zh, label_en in (("ext_allow", "允许后缀", "Allowed extensions"),
                                    ("capture_ext_allow", "允许后缀", "Allowed extensions"),
                                    ("ext_block", "屏蔽后缀", "Blocked extensions"),
                                    ("capture_ext_block", "屏蔽后缀", "Blocked extensions")):
        if key not in src:
            continue
        rawv = src.get(key)
        text = ",".join(str(x) for x in rawv) if isinstance(rawv, (list, tuple)) else str(rawv or "")
        for tok in re.split(r"[\s,;，；]+", text.strip()):
            t = tok.strip()
            if not t:
                continue
            tt = t.lower().lstrip("*.").strip(".")
            if len(tt) > 16 or not re.match(r"^[a-z0-9][a-z0-9+_-]*$", tt):
                errs.append(("扩展名格式不正确：%s（示例：mp4,m3u8,mp3）" % t[:24]) if lang != "en"
                            else ("Invalid extension: %s (e.g. mp4,m3u8,mp3)" % t[:24]))
                break
    return errs


def _env_rules():
    raw = os.environ.get("DY_RESOURCE_FILTER", "")
    if not raw:
        return None
    try:
        j = json.loads(raw)
        return normalize_rules(j) if isinstance(j, dict) else None
    except Exception:
        return None


def load_rules(path=None):
    path = path or FILTER_FILE
    st = None
    try:
        st = os.stat(path) if os.path.isfile(path) else None
        sig = (st.st_mtime_ns, st.st_size, path) if st is not None else ("env", os.environ.get("DY_RESOURCE_FILTER", ""), path)
    except Exception:
        st = None
        sig = ("env", "", path)
    if _CACHE.get("sig") == sig and isinstance(_CACHE.get("rules"), dict):
        return dict(_CACHE["rules"])
    rules = None
    if st is not None:
        try:
            with open(path, "r", encoding="utf-8") as f:
                j = json.load(f)
            if isinstance(j, dict):
                rules = normalize_rules(j)
        except Exception:
            rules = None
    if rules is None:
        rules = _env_rules()
    if rules is None:
        rules = normalize_rules({})
    _CACHE["sig"] = sig
    _CACHE["rules"] = rules
    return dict(rules)


def write_rules_file(raw, path=None):
    """原子写 resource_filter.json（供 app_core.save_config 调用）；失败抛异常由调用方吞掉。"""
    path = path or FILTER_FILE
    data = normalize_rules(raw)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), time.time_ns())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        for _ in range(15):
            try:
                os.replace(tmp, path)
                return True
            except PermissionError:
                time.sleep(0.03)
        raise PermissionError("replace failed: " + path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass


def url_extension(url):
    try:
        import urllib.parse
        p = urllib.parse.urlparse(str(url or ""))
        path = (p.path or "").lower().rstrip("/")
        base = os.path.basename(path)
        if "." in base:
            return base.rsplit(".", 1)[-1].lower()
    except Exception:
        pass
    return ""


def is_meaningful(rules=None):
    r = rules if isinstance(rules, dict) else load_rules()
    return bool(r.get("ext_allow") or r.get("ext_block") or r.get("mime_allow")
                or r.get("url_include") or r.get("url_exclude")
                or float(r.get("size_min_mb") or 0) > 0 or float(r.get("size_max_mb") or 0) > 0)


def check_url(url, mime="", size=None, rules=None):
    """检查一条候选资源是否允许下载；返回 (allowed, reason_code)。"""
    r = rules if isinstance(rules, dict) else load_rules()
    u = str(url or "")
    if not u:
        return True, ""
    inc = str(r.get("url_include") or "")
    if inc:
        try:
            if not re.search(inc, u):
                return False, "url_include"
        except Exception:
            pass
    exc = str(r.get("url_exclude") or "")
    if exc:
        try:
            if re.search(exc, u):
                return False, "url_exclude"
        except Exception:
            pass
    ext = url_extension(u)
    allow = r.get("ext_allow") or []
    block = r.get("ext_block") or []
    mimes = r.get("mime_allow") or []
    cm = str(mime or "").lower()
    mime_ok = bool(cm and mimes and any(tok in cm for tok in mimes))
    if allow and ext and ext not in allow:
        return False, "ext_not_allowed"
    if allow and not ext:
        # 无后缀 URL 无法按扩展名判定：只有 MIME 命中白名单才放行，避免显式设置允许后缀却被无后缀地址绕过
        if not mime_ok:
            return False, "ext_not_allowed"
    if block and ext in block:
        return False, "ext_blocked"
    if mimes and cm and not mime_ok:
        return False, "mime_not_allowed"
    try:
        sz = int(size or 0)
    except Exception:
        sz = 0
    if sz > 0:
        min_b = float(r.get("size_min_mb") or 0) * 1024 * 1024
        max_b = float(r.get("size_max_mb") or 0) * 1024 * 1024
        if min_b > 0 and sz < min_b:
            return False, "size_too_small"
        if max_b > 0 and sz > max_b:
            return False, "size_too_large"
    return True, ""


def check_extension_hint(url, ext_hint="", mime="", size=None, rules=None):
    """带 ext_hint / 无后缀地址的收尾检查：把 ext_hint 当成后缀参与 ext_allow/ext_block。"""
    r = rules if isinstance(rules, dict) else load_rules()
    ok, why = check_url(url, mime=mime, size=size, rules=r)
    if not ok:
        return ok, why
    ext = str(ext_hint or "").lower().lstrip(".")
    if not ext:
        return True, ""
    allow = r.get("ext_allow") or []
    block = r.get("ext_block") or []
    if block and ext in block:
        return False, "ext_blocked"
    if allow and url_extension(url) == "" and ext not in allow:
        return False, "ext_not_allowed"
    return True, ""