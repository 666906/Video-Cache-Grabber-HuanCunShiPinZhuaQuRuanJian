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

# 设为 1 时不禁用 yt-dlp 的默认运行器（默认：只用本次探测到的运行器，结果可复现）
JS_ALLOW_SYSTEM_ENV = "DY_JS_ALLOW_SYSTEM"

# 便携 engine 目录中的增强模块（诊断页显示；缺失不影响主流程启动）
ENGINE_COMPONENTS = (
    ("nmre_engine.py", "N_m3u8DL-RE 第二引擎", "HLS/DASH 直链第二引擎兜底"),
    ("media_parser_bridge.py", "中文平台解析器桥", "media-parser 解析兜底"),
    ("media_parsers", "中文平台解析器包", "50 个平台解析器（含签名/协议）"),
)

# 便携 runtime 目录中新增的原生可执行文件（诊断页显示）
RUNTIME_BINARIES = (
    ("N_m3u8DL-RE.exe", "N_m3u8DL-RE"),
    ("qjs.exe", "QuickJS-ng"),
)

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
    # 仅当调用方没有显式指定 runtime_dir / engine_dir 时，才把解释器所在目录
    # 作为兜底候选。否则便携版自带 runtime\python.exe 的真实随包二进制会污染
    # 显式目录探测（测试里传入空 tmp_path 仍找到 qjs / N_m3u8DL-RE）。
    if not runtime_dir and not engine_dir:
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
    """生成 yt-dlp 的 JS 运行时参数；没有发现运行时返回 ``[]``。

    v5.3.0 修复：yt-dlp 的运行器优先级固定为 deno > node > quickjs，且只会选
    「启用且可用」里优先级最高的那个，失败也不会回落。用户机器上若有残缺的
    deno/node（装了但跑不起来、被拦截、版本过旧），会优先于我们随包自带的
    qjs.exe 被选中，表现为「YouTube 高清/风控站偶发失败」，很难排查。
    因此这里先 ``--no-js-runtimes`` 清空默认（deno）与之前累积的条目，再显式
    只启用本次探测到的绝对路径，保证任何机器上都用同一个可执行文件。
    需要恢复 yt-dlp 原生行为时设环境变量 ``DY_JS_ALLOW_SYSTEM=1``。
    """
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
    if str(os.environ.get(JS_ALLOW_SYSTEM_ENV, "")).strip() in ("1", "true", "yes", "on"):
        return ["--js-runtimes", spec]
    return ["--no-js-runtimes", "--js-runtimes", spec]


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


def _engine_dir_of(engine_dir=None):
    """推导 engine 目录并确认确实是本程序目录（含 app_core.py），否则返回 ""。

    显式传入 engine_dir 时只认它（校验失败返回空串，不静默换成别处），
    避免调用方传错目录却拿到一份“看起来正常”的自检结果。
    """
    cands = []
    if engine_dir:
        cands.append(str(engine_dir))
    else:
        cands.append(os.path.dirname(os.path.abspath(__file__)))
        try:
            cands.append(os.path.dirname(os.path.abspath(sys.argv[0])))
        except Exception:
            pass
    for d in cands:
        try:
            if d and os.path.isfile(os.path.join(d, "app_core.py")):
                return os.path.abspath(d)
        except Exception:
            continue
    return ""


def engine_component_status(engine_dir=None, runtime_dir=None):
    """检查 v5.3.0 新增的引擎模块与原生可执行文件是否就位（诊断页显示用）。

    返回 ``{名称: bool}``；无法确定 engine 目录时返回空 dict（不误报）。
    缺失通常意味着：只复制了部分文件、解压不完整，或 N_m3u8DL-RE/qjs 被杀毒软件隔离。
    """
    ed = _engine_dir_of(engine_dir)
    if not ed:
        return {}
    out = {}
    for name, disp, _desc in ENGINE_COMPONENTS:
        p = os.path.join(ed, name)
        try:
            out[disp] = os.path.isdir(p) if name == "media_parsers" else os.path.isfile(p)
        except Exception:
            out[disp] = False
    rt = ""
    for d in _candidate_runtime_dirs(runtime_dir, ed):
        try:
            if os.path.isdir(os.path.join(d, "Lib", "site-packages")):
                rt = d
                break
        except Exception:
            continue
    for fname, disp in RUNTIME_BINARIES:
        found = False
        for base in ([rt] if rt else []) + [ed, os.path.dirname(ed)]:
            if not base:
                continue
            try:
                if os.path.isfile(os.path.join(base, fname)):
                    found = True
                    break
            except Exception:
                continue
        out[disp] = found
    return out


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
    # v5.3.0：新增引擎模块/原生程序也纳入自检，缺失时明确提示（常见原因：杀毒隔离/解压不全）
    extra = engine_component_status(engine_dir=engine_dir, runtime_dir=runtime_dir)
    lost = [k for k, v in extra.items() if not v]
    if zh:
        tail = ""
        if lost:
            tail = "；增强模块缺失：%s（可能是解压不完整或被杀毒软件隔离，请恢复并加入白名单）" % "、".join(lost)
        if st.get("ok"):
            _e = ("；缺少可选：" + "、".join(missing)) if missing else ""
            return True, "JS 运行时：%s；EJS/curl-cffi 已就绪%s%s" % (jr_txt, _e, tail)
        miss_core = []
        if not comp.get("yt_dlp_ejs"):
            miss_core.append("yt-dlp-ejs")
        if not jr:
            miss_core.append("JS 运行时")
        if not comp.get("curl_cffi"):
            miss_core.append("curl-cffi")
        return False, "缺少 %s（YouTube 部分格式/高清或风控站可能受限；JS 运行时：%s）%s" % (
            "、".join(miss_core), jr_txt, tail)
    tail = ""
    if lost:
        tail = "; missing engine parts: %s (incomplete unzip or quarantined by antivirus; restore and whitelist)" % ", ".join(lost)
    if st.get("ok"):
        _e = ("; missing optional: " + ", ".join(missing)) if missing else ""
        return True, "JS runtime: %s; EJS/curl-cffi ready%s%s" % (jr_txt, _e, tail)
    miss_core = []
    if not comp.get("yt_dlp_ejs"):
        miss_core.append("yt-dlp-ejs")
    if not jr:
        miss_core.append("JS runtime")
    if not comp.get("curl_cffi"):
        miss_core.append("curl-cffi")
    return False, "Missing %s (some YouTube formats or protected sites may be limited; JS runtime: %s)%s" % (
        ", ".join(miss_core), jr_txt, tail)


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