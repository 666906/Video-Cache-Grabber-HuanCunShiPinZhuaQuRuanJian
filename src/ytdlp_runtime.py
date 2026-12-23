# -*- coding: utf-8 -*-
"""yt-dlp 运行时增强（v5.3.0）

集中处理两件事，供 app_core / browser_worker / vc_cli 共用，避免各处重复拼参数：

1. JS 运行时探测：YouTube 等站点的 JS 挑战需要 Deno / Node / QuickJS（yt-dlp 2025.11+
   的 EJS 机制）。本软件便携 runtime 自带 QuickJS-ng（``runtime/qjs.exe``，单文件
   约 1.9MB），也兼容放 ``deno.exe`` / ``node.exe`` 或用户通过环境变量
   ``DY_JS_RUNTIME`` 指向已有可执行文件。探测只做本地文件存在性判断，**不在每次
   下载时启动子进程**（版本校验交给 yt-dlp 自身；诊断页会明确提示运行时可用性）。
   未找到任何 JS 运行时时返回空列表，yt-dlp 仍按默认行为（PATH 中找 deno）工作，
   完全不影响旧环境。

2. 便携 runtime 组件状态：检查 ``runtime/Lib/site-packages`` 中 yt-dlp 增强依赖
   （yt-dlp-ejs / curl-cffi / requests / urllib3 / websockets）是否就位，
   供「诊断/自检」界面显示。

许可证：本文件为本项目原创代码（与第三方项目无代码复用）。
"""

from __future__ import annotations

import os
import shutil
import sys

# 便携 runtime 中 yt-dlp 增强依赖对应的顶层包/模块名
RUNTIME_COMPONENTS = (
    ("yt_dlp_ejs", "yt-dlp-ejs", "YouTube JS 挑战求解（EJS）"),
    ("curl_cffi", "curl-cffi", "浏览器 TLS 指纹模拟（--impersonate）"),
    ("requests", "requests", "媒体解析器 HTTP 会话"),
    ("urllib3", "urllib3", "requests 传输层"),
    ("websockets", "websockets", "yt-dlp 部分站点支持"),
)

# 环境变量可显式指定 JS 运行时文件或所在目录
JS_RUNTIME_ENV = "DY_JS_RUNTIME"

# runtime 目录内候选文件名（按优先级排列）；kind 必须是 yt-dlp --js-runtimes 认识的名字
_BUNDLED_CANDIDATES = (
    ("quickjs", ("qjs.exe", "qjs", "quickjs.exe", "quickjs")),
    ("deno", ("deno.exe", "deno")),
    ("node", ("node.exe", "node")),
)

# 候选子目录（有些用户喜欢把工具放 runtime/bin 或 runtime/js）
_SUBDIRS = ("", "bin", "js", "tools")


def _candidate_runtime_dirs(runtime_dir=None, engine_dir=None):
    """推导可能存放 qjs.exe 的 runtime 目录（去重、保持顺序）。"""
    cands = []
    if runtime_dir:
        cands.append(str(runtime_dir))
    env_rt = os.environ.get("DY_RUNTIME_DIR", "").strip()
    if env_rt:
        cands.append(env_rt)
    for origin in (engine_dir, os.path.dirname(os.path.abspath(__file__))):
        if not origin:
            continue
        origin = os.path.abspath(str(origin))
        parent = os.path.dirname(origin)
        # 便携版布局：<根>/runtime/engine/<模块>.py，运行时在上一级 runtime
        if os.path.basename(origin).lower() == "engine" and os.path.isfile(
                os.path.join(parent, "python.exe")):
            cands.append(parent)
        cands.append(os.path.join(origin, "runtime"))
        cands.append(origin)
    try:
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        if exe_dir and exe_dir not in ("/", "\\"):
            cands.append(exe_dir)
    except Exception:
        pass
    out = []
    seen = set()
    for d in cands:
        if not d:
            continue
        key = os.path.normcase(os.path.abspath(d))
        if key in seen:
            continue
        seen.add(key)
        out.append(os.path.abspath(d))
    return out


def candidate_runtime_dirs(runtime_dir=None, engine_dir=None):
    """公开版 runtime 目录候选列表（供 nmre_engine 等模块复用，返回去重后的绝对路径）。"""
    return _candidate_runtime_dirs(runtime_dir=runtime_dir, engine_dir=engine_dir)


def _kind_from_name(name):
    low = str(name or "").lower()
    base = os.path.basename(low)
    if base.startswith("qjs") or "quickjs" in base:
        return "quickjs"
    if base.startswith("deno"):
        return "deno"
    if base.startswith("node"):
        return "node"
    if base.startswith("bun"):
        return "bun"
    return ""


def _scan_dir_for_runtime(d):
    """在单个目录中按优先级找 JS 运行时，返回 (kind, abs_path) 或 ("", "")。"""
    if not d or not os.path.isdir(d):
        return "", ""
    for kind, names in _BUNDLED_CANDIDATES:
        for nm in names:
            p = os.path.join(d, nm)
            try:
                if os.path.isfile(p):
                    return kind, os.path.abspath(p)
            except Exception:
                continue
    return "", ""


def find_js_runtime(runtime_dir=None, engine_dir=None):
    """探测可用的 JS 运行时，返回 ``(kind, path)``；没有则 ``("", "")``。

    查找顺序：
    1. 环境变量 ``DY_JS_RUNTIME``（可执行文件路径或目录，目录内按 qjs→deno→node 找）；
    2. 便携 runtime 目录（及其 bin/js/tools 子目录）里的 qjs / deno / node；
    3. 不再扫描系统 PATH 里的 node：未找到时交给 yt-dlp 默认机制（默认找 deno），
       避免开发机/用户系统碰巧装了旧版 node 造成行为漂移。
    找到的都是绝对路径、且是完整可执行文件名（Windows 带 .exe），直接传给
    ``--js-runtimes kind:path``；不传目录（yt-dlp 对目录不会自动补 .exe）。
    """
    env_val = os.environ.get(JS_RUNTIME_ENV, "").strip().strip('"')
    if env_val:
        if os.path.isdir(env_val):
            kind, path = _scan_dir_for_runtime(env_val)
            if path:
                return kind, path
        elif os.path.isfile(env_val):
            kind = _kind_from_name(env_val)
            if kind:
                return kind, os.path.abspath(env_val)
    for base in _candidate_runtime_dirs(runtime_dir, engine_dir):
        # 只检查确实存在的目录，顺序：base、base/bin、base/js、base/tools
        for sub in _SUBDIRS:
            d = os.path.join(base, sub) if sub else base
            kind, path = _scan_dir_for_runtime(d)
            if path:
                return kind, path
    return "", ""


def js_runtime_args(runtime_dir=None, engine_dir=None):
    """生成 yt-dlp 的 ``--js-runtimes`` 参数；没有发现运行时返回 ``[]``。"""
    kind, path = find_js_runtime(runtime_dir=runtime_dir, engine_dir=engine_dir)
    if not kind or not path:
        return []
    # yt-dlp 对 quickjs 只认 "quickjs"；quickjs-ng 也是这个键（帮助文本里写作 quickjs-ng 是检测后的显示名）
    if kind == "quickjs":
        spec = "quickjs:%s" % path
    elif kind in ("deno", "node", "bun"):
        spec = "%s:%s" % (kind, path)
    else:
        return []
    return ["--js-runtimes", spec]


def _module_present(site_packages, name):
    """判断 site-packages 下是否存在指定顶层包（目录或 .py 单文件）。"""
    if not site_packages or not os.path.isdir(site_packages):
        return False
    for suffix in (".py", ".pyd", ".so", ""):
        p = os.path.join(site_packages, name + suffix)
        try:
            if os.path.exists(p):
                return True
        except Exception:
            continue
    return False


def runtime_component_status(runtime_dir=None, engine_dir=None):
    """汇总便携 runtime 的 yt-dlp 增强组件状态，返回 dict。

    键：
    - ``runtime_dir``: 实际找到的 runtime 目录（找不到为空串）
    - ``site_packages``: site-packages 路径（找不到为空串）
    - ``js_runtime``: [kind, path] 或 [] （总是给出）
    - ``components``: {模块名: bool}
    - ``ok``: 核心增强（yt-dlp-ejs + JS 运行时 + curl-cffi）是否齐备
    """
    site_packages = ""
    found_rt = ""
    for d in _candidate_runtime_dirs(runtime_dir, engine_dir):
        sp = os.path.join(d, "Lib", "site-packages")
        if os.path.isdir(sp):
            found_rt, site_packages = d, sp
            break
    if not found_rt:
        for d in _candidate_runtime_dirs(runtime_dir, engine_dir):
            if os.path.isdir(d):
                found_rt = d
                break
    kind, path = find_js_runtime(runtime_dir=runtime_dir, engine_dir=engine_dir)
    comp = {name: _module_present(site_packages, name) for name, _, _ in RUNTIME_COMPONENTS}
    ok = bool(comp.get("yt_dlp_ejs") and path and comp.get("curl_cffi"))
    return {
        "runtime_dir": found_rt,
        "site_packages": site_packages,
        "js_runtime": [kind, path] if path else [],
        "components": comp,
        "ok": ok,
    }


def describe_runtime_status(lang="zh", runtime_dir=None, engine_dir=None):
    """生成给诊断页显示的中英文摘要 ``(ok, detail)``。"""
    st = runtime_component_status(runtime_dir=runtime_dir, engine_dir=engine_dir)
    zh = str(lang or "zh").lower().startswith("zh")
    jr = st.get("js_runtime") or []
    if jr:
        jr_txt = "%s（%s）" % (jr[0], jr[1]) if zh else "%s (%s)" % (jr[0], jr[1])
    else:
        jr_txt = "未找到（建议放入 runtime\\qjs.exe）" if zh else "not found (put qjs.exe in runtime\\)"
    comp = st.get("components") or {}
    missing = [disp for name, disp, _ in RUNTIME_COMPONENTS if not comp.get(name)]
    if zh:
        if st.get("ok"):
            extra = ("；缺少可选：" + "、".join(missing)) if missing else ""
            return True, "JS 运行时：%s；EJS/curl-cffi 已就绪%s" % (jr_txt, extra)
        miss_core = []
        if not comp.get("yt_dlp_ejs"):
            miss_core.append("yt-dlp-ejs")
        if not jr:
            miss_core.append("JS 运行时")
        if not comp.get("curl_cffi"):
            miss_core.append("curl-cffi")
        return False, "缺少 %s（YouTube 部分格式/高清或风控站可能受限；JS 运行时：%s）" % (
            "、".join(miss_core), jr_txt)
    if st.get("ok"):
        extra = ("; missing optional: " + ", ".join(missing)) if missing else ""
        return True, "JS runtime: %s; EJS/curl-cffi ready%s" % (jr_txt, extra)
    miss_core = []
    if not comp.get("yt_dlp_ejs"):
        miss_core.append("yt-dlp-ejs")
    if not jr:
        miss_core.append("JS runtime")
    if not comp.get("curl_cffi"):
        miss_core.append("curl-cffi")
    return False, "Missing %s (some YouTube formats or protected sites may be limited; JS runtime: %s)" % (
        ", ".join(miss_core), jr_txt)


def which_ffprobe(runtime_dir=None, engine_dir=None):
    """定位 ffprobe（优先 runtime/ffmpeg/ffprobe.exe，其次同目录 ffmpeg 旁、PATH）。找不到返回 ""。"""
    cands = []
    for d in _candidate_runtime_dirs(runtime_dir, engine_dir):
        cands.append(os.path.join(d, "ffmpeg", "ffprobe.exe"))
        cands.append(os.path.join(d, "ffmpeg", "ffprobe"))
    try:
        w = shutil.which("ffprobe")
        if w:
            cands.append(w)
    except Exception:
        pass
    for c in cands:
        try:
            if c and os.path.isfile(c):
                return os.path.abspath(c)
        except Exception:
            continue
    return ""