# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""缓存视频抓取软件 v3 · 核心逻辑（不依赖界面，可被单元测试直接调用）

v2 设计要点：
  · 便携：GUI 是 PyInstaller 单文件 exe；视频保存 / 自动恢复 / 下载使用同目录 runtime（官方嵌入版 Python +
    mitmproxy + yt-dlp + psutil），不依赖本机 Python，也不依赖 PowerShell 脚本和 ffmpeg。
  · 绝不修改系统代理：只给抖音进程加 --proxy-server=http://127.0.0.1:<port>；仅清理旧版遗留的本地代理残留。
  · 自动识别：启动/开启时自动寻找 douyin.exe；首次开启自动生成并信任视频保存 CA（certutil + 自动确认）；
    端口被占用时自动改用空闲端口；视频保存组件纯 Python 校验 MP4。
  · 数据目录：默认 %LOCALAPPDATA%\\DouyinVideoHelper（可用 DY_DATA_DIR 覆盖）；不写开机自启。
"""
import base64
import ctypes
import hashlib
import ctypes.wintypes as _wt
import itertools
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import winreg

import douyin_share as _douyin_share
import download_confirm as _download_confirm
import format_policy as _fmt_policy
import alt_media as _alt_media
import i18n as _i18n
import proxy_policy as _proxy_policy
import site_registry as _site_registry
import safe_headers as _safe_headers
try:
    import media_validation as _media_validation
except Exception:  # pragma: no cover
    _media_validation = None
try:
    import ytdlp_runtime as _ytdlp_runtime
except Exception:
    _ytdlp_runtime = None
try:
    import nmre_engine as _nmre_engine
except Exception:
    _nmre_engine = None
try:
    import media_parser_bridge as _media_parser_bridge
except Exception:
    _media_parser_bridge = None
try:
    import site_extractors as _site_extractors
except Exception:
    _site_extractors = None

try:
    import psutil
except Exception:  # pragma: no cover
    psutil = None

APP_NAME = "缓存视频抓取软件"
APP_VERSION = "6.0.11"
# v6.0.7 正式版：链接下载媒体列表的视频条目优先显示平台原标题，无标题回退“视频 N”，
# 多条视频流自动加序号，中英文切换保留原标题；其余沿用 v6.0.6。
# v6.0.6 正式版：下载列表/队列结构性重构（活动任务可暂挂、排队/暂挂任务可开始或置顶、活动取消等待真实线程退出、
# worker 新增 remove 彻底清理取消/移除后的幽灵任务、合并行与新增勾选列按全部 task_id 批量操作、链接活动任务
# 暂停/恢复/置顶）；保留既有保存队列按钮位置与操作方式，下载引擎 5.3.0 标注保持不变。
APP_EDITION_ZH = "正式版（下载引擎 5.3.0）"
APP_EDITION_EN = "Official (download engine 5.3.0)"
APP_AUTHOR = "Glum Ghost (666906)"
APP_GITHUB = "https://github.com/666906"
APP_AUTHOR_EMAIL = "1909572420@qq.com"
APP_WATERMARK = "Author: Glum Ghost (666906) · GitHub: https://github.com/666906 · 欢迎关注 / Follow on GitHub"

PROXY_HOST = "127.0.0.1"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_SHUTDOWN_LOCK = threading.RLock()
_SHUTDOWN_STATE = {"requested": False}
# 串行化 browser_worker 的启动（含自动恢复）与停止：防止“手动停止自动保存/切换设置”和
# 后台自动恢复线程同时操作，出现停止后又被旧恢复线程拉起 worker 的竞态。
_CAPTURE_WORKER_LOCK = threading.RLock()
_REAL_POPEN = subprocess.Popen
_TRACKED_LOCK = threading.RLock()
_TRACKED_PROCS = {}  # pid -> (Popen, kind)  kind: background / download / transient（不含用户客户端）


def begin_shutdown():
    """界面退出清理开始前调用：此后禁止再启动新的后台/下载子进程，避免关闭瞬间又拉起新进程残留。"""
    with _SHUTDOWN_LOCK:
        _SHUTDOWN_STATE["requested"] = True


def reset_shutdown():
    with _SHUTDOWN_LOCK:
        _SHUTDOWN_STATE["requested"] = False


def shutdown_requested():
    return bool(_SHUTDOWN_STATE["requested"])


def _prune_tracked_locked():
    for pid, (p, _kind) in list(_TRACKED_PROCS.items()):
        try:
            if p.poll() is not None:
                _TRACKED_PROCS.pop(pid, None)
        except Exception:
            _TRACKED_PROCS.pop(pid, None)


def _spawn_process(args, track=None, allow_shutdown=False, kind=None, **kwargs):
    """受退出保护的 subprocess.Popen：退出开始后拒绝新后台进程，并登记本软件子进程便于退出时兜底清理。
    allow_shutdown=True 仅用于把用户已打开/被杀掉的客户端重新以普通联网模式恢复，不用于后台 worker。
    kind=None 表示用户客户端（抖音/浏览器/B站），不登记，避免清理时误杀用户应用。
    """
    with _SHUTDOWN_LOCK:
        if _SHUTDOWN_STATE["requested"] and not allow_shutdown:
            raise RuntimeError("软件正在退出，已取消启动新进程")
        proc = subprocess.Popen(args, **kwargs)
        if track is not None:
            try:
                track["proc"] = proc
            except Exception:
                pass
        if kind and isinstance(proc, _REAL_POPEN):
            with _TRACKED_LOCK:
                _prune_tracked_locked()
                _TRACKED_PROCS[proc.pid] = (proc, kind)
        return proc


def cleanup_tracked_processes(kinds=None, log=None):
    """结束后台仍存活的已登记子进程（含其子进程树），绝不碰用户客户端和外部程序。
    kinds 为 None 时清理全部；返回结束后仍存活的 PID 列表。"""
    log = log or (lambda s: None)
    want = None if kinds is None else set(kinds)
    with _TRACKED_LOCK:
        _prune_tracked_locked()
        items = [(pid, p, k) for pid, (p, k) in _TRACKED_PROCS.items()
                 if want is None or k in want]
    for _pid, proc, _kind in items:
        try:
            alive = proc.poll() is None
        except Exception:
            alive = False
        if alive:
            try:
                terminate_process_tree(proc, timeout=2.5)
            except Exception:
                pass
    alive_pids = []
    with _TRACKED_LOCK:
        _prune_tracked_locked()
        for pid, proc, _kind in items:
            try:
                if proc.poll() is None:
                    alive_pids.append(int(pid))
            except Exception:
                pass
    if alive_pids:
        log("仍有已登记子进程未退出：" + "、".join(str(x) for x in alive_pids))
    return alive_pids


def _run_capture(args, timeout=None, text=False, encoding=None, errors=None, env=None,
                 allow_shutdown=False, **kwargs):
    """替代 subprocess.run(capture_output=True)：子进程纳入退出追踪，退出/超时时连同子进程树一起结束。"""
    kwargs.setdefault("creationflags", CREATE_NO_WINDOW)
    proc = _spawn_process(args, kind="transient", allow_shutdown=allow_shutdown,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          stdin=subprocess.DEVNULL, text=text, encoding=encoding, errors=errors,
                          env=env, **kwargs)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            terminate_process_tree(proc, timeout=2.0)
        except Exception:
            pass
        try:
            out, err = proc.communicate(timeout=1.0)
        except Exception:
            out, err = ("", "") if text else (b"", b"")
        raise subprocess.TimeoutExpired(args, timeout, output=out, stderr=err)
    except BaseException:
        try:
            terminate_process_tree(proc, timeout=2.0)
        except Exception:
            pass
        raise
    return subprocess.CompletedProcess(args, proc.returncode, out, err)


REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
_LOCAL_PROXY_RE = re.compile(r"--proxy-server=https?://(?:127\.0\.0\.1|localhost):(\d+)", re.I)
_BROWSER_PROXY_RE = re.compile(r"--proxy-server=(?:https?://)?(?:127\.0\.0\.1|localhost):(\d+)", re.I)
_URL_RE = re.compile(r"https?://[^\s<>\"'，。！？、）)】\]]+", re.I)
# 用户经常直接粘贴不带协议头的网址（例如 www.douyin.com/video/... 或 b23.tv/...）。
# 只在“以 www. 开头”或“属于常见视频站点”时才自动补 https://，避免把普通英文/文件名误判成链接。
_BARE_URL_RE = re.compile(
    r"(?<![A-Za-z0-9@._-])((?:www\.)?[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+)(?::\d{1,5})?"
    r"(/[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]*)?", re.I)
_BARE_VIDEO_DOMAINS = (
    "douyin.com", "iesdouyin.com", "bilibili.com", "b23.tv", "youtube.com", "youtu.be",
    "tiktok.com", "x.com", "twitter.com", "ixigua.com", "kuaishou.com", "xiaohongshu.com",
    "xhslink.com", "weibo.com", "weibo.cn", "acfun.cn", "iqiyi.com", "youku.com", "mgtv.com",
    "vimeo.com", "facebook.com", "instagram.com", "twitch.tv", "dailymotion.com", "baidu.com",
)

BROWSER_NAMES = {"edge": "Edge", "chrome": "Chrome"}
BROWSER_PROC = {"edge": "msedge.exe", "chrome": "chrome.exe"}
BILI_PROC_NAMES = ("哔哩哔哩.exe", "bilibili.exe")
_BILI_DETECT_CACHE = {"ts": 0.0, "exe": ""}


# ======================================================================
# 路径解析（便携化：程序目录 / 运行环境 / 数据目录都动态确定）
# ======================================================================
def _app_dir():
    env = os.environ.get("DY_TOOL_DIR")
    if env and os.path.isdir(env):
        return os.path.abspath(env)
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


APP_DIR = _app_dir()


def _runtime_dir():
    cands = []
    env = os.environ.get("DY_RUNTIME_DIR")
    if env:
        cands.append(env)
    # 便携版布局：<便携根>\runtime\engine\vc_cli.py 直接用 runtime\python.exe 运行时，
    # 运行环境是 engine 的上一级 runtime 目录（否则 has_ytdlp/ffmpeg 会全部找不到）。
    _parent = os.path.dirname(APP_DIR)
    if (os.path.basename(APP_DIR).lower() == "engine"
            and os.path.isfile(os.path.join(_parent, "python.exe"))):
        cands.append(_parent)
    cands += [os.path.join(APP_DIR, "runtime"), os.path.join(APP_DIR, "pyenv")]
    for d in cands:
        if (os.path.isfile(os.path.join(d, "python.exe"))
                or os.path.isfile(os.path.join(d, "Scripts", "python.exe"))):
            return os.path.abspath(d)
    return os.path.join(APP_DIR, "runtime")


RUNTIME = _runtime_dir()
PYTHON = os.path.join(RUNTIME, "python.exe")
if not os.path.isfile(PYTHON):
    PYTHON = os.path.join(RUNTIME, "Scripts", "python.exe")
PYTHONW = os.path.join(RUNTIME, "pythonw.exe")
if not os.path.isfile(PYTHONW):
    PYTHONW = PYTHON


def _engine_dir():
    for d in (os.path.join(RUNTIME, "engine"), APP_DIR):
        if os.path.isfile(os.path.join(d, "worker_mitm.py")):
            return d
    return os.path.join(RUNTIME, "engine")


ENGINE = _engine_dir()
WORKER_MITM = os.path.join(ENGINE, "worker_mitm.py")
WORKER_GUARD = os.path.join(ENGINE, "worker_guard.py")
WORKER_DOWNLOAD = os.path.join(ENGINE, "worker_download.py")
WORKER_BROWSER = os.path.join(ENGINE, "browser_worker.py")
ADDON = os.path.join(ENGINE, "capture_addon.py")
BROWSER_ADDON = os.path.join(ENGINE, "browser_addon.py")
FFMPEG = os.path.join(RUNTIME, "ffmpeg", "ffmpeg.exe")
SITE_PACKAGES = os.path.join(RUNTIME, "Lib", "site-packages")


def _desktop_dir():
    try:
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
            return buf.value
    except Exception:
        pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


def _localappdata():
    return os.environ.get("LOCALAPPDATA") or os.path.join(
        os.environ.get("USERPROFILE") or os.path.expanduser("~"), "AppData", "Local")


DATA_DIR = os.path.abspath(os.environ.get("DY_DATA_DIR") or os.path.join(_localappdata(), "DouyinVideoHelper"))
CONFIG = os.path.join(DATA_DIR, "config.json")
CAPTURE_ROOT = os.path.abspath(os.environ.get("DY_CAPTURE_ROOT") or os.path.join(DATA_DIR, "capture"))
try:
    os.environ.setdefault("DY_MEDIA_PARSER_CACHE_DIR",
                      os.path.join(os.path.dirname(CAPTURE_ROOT), "media_parser"))
except Exception:
    pass
FEATURE_FLAGS_FILE = os.path.join(CAPTURE_ROOT, "feature_flags.json")
RUNTIME_SETTINGS = os.path.join(CAPTURE_ROOT, "runtime_settings.json")
TLS_RULES_FILE = os.path.join(CAPTURE_ROOT, "tls_passthrough.txt")
DEEP_SNIFF_RULES_FILE = os.path.join(CAPTURE_ROOT, "deep_sniff_hosts.txt")
DEEP_SNIFF_ONCE_FILE = os.path.join(CAPTURE_ROOT, "deep_sniff_once.json")
RESOURCE_FILTER_FILE = os.path.join(CAPTURE_ROOT, "resource_filter.json")
UPSTREAM_FALLBACK = os.path.join(CAPTURE_ROOT, "upstream_fallback.json")
MITM_ROUTE = os.path.join(CAPTURE_ROOT, "mitm_route.json")
AUTOLOG = os.path.join(CAPTURE_ROOT, "auto_log.jsonl")
SAVED = os.path.join(CAPTURE_ROOT, "saved_aweme.json")
CATALOG = os.path.join(CAPTURE_ROOT, "catalog.json")
MITM_CONF = os.path.join(DATA_DIR, "mitmproxy")
LOGS_DIR = os.path.join(DATA_DIR, "logs")
MITM_OUT = os.path.join(LOGS_DIR, "mitm.out.log")
MITM_ERR = os.path.join(LOGS_DIR, "mitm.err.log")
GUARD_LOG = os.path.join(LOGS_DIR, "guard.log")
DOUYIN_LAUNCH_LOG = os.path.join(LOGS_DIR, "douyin_launch.log")
PROXY_BACKUP = os.path.join(DATA_DIR, "proxy_backup.json")
BILI_HB = os.path.join(CAPTURE_ROOT, "bili_watch.hb")
CA_CERT = os.path.join(MITM_CONF, "mitmproxy-ca-cert.cer")

_EXPORT_ROOT = os.path.join(_desktop_dir(), "缓存视频导出")

# ----------------------------------------------------------------------
# 功能开关（默认全部开启，可在「设置 → 功能开关」逐项关闭）
#   - 旧配置缺 feature_flags 时按“默认全开”补齐；单个键缺失同样默认开。
#   - save_config 会把规整后的开关同步写到 CAPTURE_ROOT/feature_flags.json，
#     worker / 浏览器插件按文件修改时间热加载：改开关无需重启，只影响之后新建的任务。
# ----------------------------------------------------------------------
DEFAULT_FEATURE_FLAGS = {
    # ---- v4.9.0：高级功能总开关（默认开启） ----
    "advanced_features": True,       # 高级功能总开关：关闭后「高级抓取选项」与推荐下载参数全部按默认推荐值执行、高级界面停用
    "concurrent_fragments": True,    # HLS/DASH 分片并发下载（普通模式 6 路；安全模式固定 1 路）
    "parallel_range": True,          # 直链大文件多连接 Range 分片下载（仅普通模式）
    "live_alternates": True,         # 直播首选流失败时按备选清晰度/协议降档重试
    "metadata_sidecar": True,        # yt-dlp 下载时顺带保存 info.json 与封面（仅普通模式）
    "safe_limit_rate": True,         # 安全模式下载限速（yt-dlp --limit-rate 1M / 直链 1MB/s）
    "safe_task_delay": True,         # 安全模式每个任务结束后稍等再处理下一个（降低请求密度）
    "safe_header_sanitize": True,    # 安全模式请求头消毒（黑名单 + 控制字符清洗，被拒自动回退）
    "safe_log_redaction": True,      # 安全模式诊断日志脱敏（不写 Cookie / 签名参数）
    "safe_cookie_ephemeral": True,   # 安全模式任务结束后立即删除临时 cookies.txt
    "safe_live_conservative": True,  # 安全模式直播：备选流最多试 1 个
    "safe_no_upgrade": True,         # 安全模式插件侧：切到更高清晰度时不重复下载/替换
    "hls_ad_filter": True,           # HLS(m3u8) 广告分片过滤（按 #EXT-X-CUE-OUT/IN 与广告 URL 关键词剔除）
    "hls_strict_fragments": True,    # VOD HLS 缺片直接报错，不静默跳过缺失分片生成残缺视频
    "hls_manual_repair": True,       # HLS 直链主通道失败时启用内置修复（手动 key/IV、分片重连、重封装）
    "dash_manual_repair": True,      # v5.0.0：DASH(MPD) 直链主通道失败时启用内置修复（SegmentTemplate/List、清晰度选择、ffmpeg 封装）
    "alt_media_adapters": True,      # v5.0.0：常规下载失败后尝试公众号文章/普通音乐页/图片图集等非标准媒体兜底（视频号仅提示+嗅探）
    "selective_mitm": True,          # 选择性 TLS 解密：证书固定/敏感域名走直连隧道，其余照常抓流
    "media_body_sniff": True,        # 无后缀/文本/JSON 响应的有限正文嗅探（HLS/DASH/媒体魔数/JSON 直链）
    "live_segment_recover": True,    # 直播分段失败自动刷新直播源、退避重试与限时/不限时空闲看门狗
    "native_site_adapters": True,    # v4.3.0：国内/海外逐站最强提取器 + 海外 lux/DTDA/DLR 原生兜底，失败自动回退通用解析
    # ---- v4.7.0：记录/通知/页面级深度嗅探（全部默认开启，可按项关闭） ----
    "capture_history": True,         # 识别记录：保存/失败/跳过写入下载历史，支持记录页过滤与预览
    "desktop_notifications": True,   # 桌面通知：保存完成、直播开始/录制完成、保存失败
    "page_deep_sniff": True,         # 页面级深度嗅探 POC：选定站点 HTML 注入轻量脚本，捕获 DOM/perf/fetch/XHR/MSE/MediaRecorder/WebRTC 线索
    "deep_sniff_auto": True,         # v5.0.0：未列入白名单但 HTML 明显含 <video>/m3u8/mpd 线索的页面也自动注入只读深度嗅探脚本
    # ---- v4.8.0：任务中心/资源过滤/记录管理/深度嗅探缓存（全部默认开启，可按项关闭） ----
    "task_center": True,             # 统一任务中心与链接多任务队列（逐任务取消/重试/暂挂，候选资源手动开始）
    "resource_filter": True,         # 资源过滤规则：后缀/MIME/大小/URL 正则，只影响之后新嗅探的候选
    "deep_sniff_cache": True,        # 深度嗅探增强：缓存 m3u8 正文、收集疑似 key、手动针对任意页面触发
    "record_management": True,       # 识别记录管理：多选、失败重试、移除记录、复制链接
}
# 功能开关的界面名称与详细说明（单一事实来源：设置页短标签、帮助页详细说明共用）
FEATURE_FLAG_HELP = [
    ("advanced_features", "高级功能", "Advanced features",
     "高级功能总开关：关闭后高级选项和下载参数改按推荐默认值执行，高级选项界面停用。",
     "Master switch for advanced features: when off, advanced options and download parameters fall back to recommended defaults and the advanced panel is disabled."),
    ("concurrent_fragments", "分片并发", "Parallel fragments",
     "HLS/DASH 分片并发下载；普通模式 6 路，安全模式固定 1 路。",
     "Concurrent HLS/DASH fragment downloads: 6 streams in Normal mode, fixed to 1 in Safe mode."),
    ("parallel_range", "多连接下载", "Range download",
     "直链大文件多连接 Range 分片下载，仅普通模式启用。",
     "Multi-connection HTTP Range download for large direct files, enabled in Normal mode only."),
    ("live_alternates", "直播失败降档", "Live fallback",
     "直播首选流失败时按备选清晰度或协议自动降档重试。",
     "When the preferred live stream fails, automatically fall back to alternate quality or protocol."),
    ("metadata_sidecar", "元数据与封面", "Metadata + cover",
     "下载时同时保存 info.json 和封面图，仅普通模式。",
     "Also save info.json and the cover image beside the video, in Normal mode only."),
    ("safe_limit_rate", "安全模式限速", "Safe: rate limit",
     "安全模式下载限速：yt-dlp 与直链下载约 1 MB/s。",
     "Rate limit in Safe mode: about 1 MB/s for yt-dlp and direct downloads."),
    ("safe_task_delay", "安全模式任务间隔", "Safe: task delay",
     "安全模式每个任务结束后稍等再处理下一个，降低请求密度。",
     "In Safe mode, wait briefly after each task before starting the next to lower request density."),
    ("safe_header_sanitize", "请求头消毒", "Header sanitize",
     "安全模式清洗请求头：拦截黑名单项和控制字符，被拒后自动回退。",
     "Safe mode sanitizes headers: blocks denylisted entries and control characters, falling back if rejected."),
    ("safe_log_redaction", "日志脱敏", "Log redaction",
     "安全模式诊断日志自动脱敏，不写入 Cookie 和签名参数。",
     "Safe mode redacts diagnostics logs so cookies and signature parameters are never written."),
    ("safe_cookie_ephemeral", "任务后删临时 Cookie", "Delete temp cookies",
     "安全模式任务结束后立即删除临时 cookies.txt。",
     "In Safe mode, delete the temporary cookies.txt immediately after each task."),
    ("safe_live_conservative", "安全模式直播降档", "Safe: live fallback",
     "安全模式直播最多只尝试 1 个备选流。",
     "Safe mode tries at most one alternate live stream."),
    ("safe_no_upgrade", "安全模式不重复下载", "Safe: no re-download",
     "安全模式网页插件切到更高清晰度时不重复下载和替换。",
     "In Safe mode, switching to a higher quality in the browser add-on does not re-download or replace the file."),
    ("hls_ad_filter", "HLS 广告过滤", "HLS ad filter",
     "按 #EXT-X-CUE-OUT/IN 和广告 URL 关键词剔除 HLS 广告分片。",
     "Removes HLS ad segments using #EXT-X-CUE-OUT/IN markers and ad URL keywords."),
    ("hls_strict_fragments", "HLS 缺片报错", "Strict HLS",
     "点播 HLS 缺片时直接报错，不静默生成残缺视频。",
     "VOD HLS fails loudly on missing fragments instead of silently producing an incomplete video."),
    ("hls_manual_repair", "HLS 手动修复", "HLS repair",
     "HLS 直链主通道失败时启用内置修复：手动 key/IV、分片重连、重封装。",
     "When a direct HLS download fails, use the built-in repairer: manual key/IV, fragment reconnects and remuxing."),
    ("dash_manual_repair", "DASH 修复", "DASH repair",
     "DASH(MPD) 直链主通道失败时启用内置修复：SegmentTemplate/List、清晰度选择、ffmpeg 封装。",
     "When a direct DASH (MPD) download fails, use the built-in repairer: SegmentTemplate/List, quality selection and ffmpeg muxing."),
    ("alt_media_adapters", "公众号 / 音乐 / 图集", "WeChat / music / gallery",
     "常规下载失败后尝试公众号文章、普通音乐页、图片图集等非标准媒体兜底（视频号只提示和嗅探）。",
     "Falls back to non-standard media adapters for WeChat articles, music pages and image galleries (Channels only hints and sniffs)."),
    ("selective_mitm", "TLS 解密", "TLS decrypt",
     "选择性 TLS 解密：证书固定或敏感域名走直连隧道，其余正常抓流。",
     "Selective TLS decryption: pinned or sensitive hosts use direct tunnels, while other traffic is captured normally."),
    ("media_body_sniff", "正文嗅探", "Body sniff",
     "对无后缀、文本或 JSON 响应做有限正文嗅探，识别 HLS/DASH、媒体魔数和 JSON 直链。",
     "Limited body sniffing for suffix-less, text or JSON responses to find HLS/DASH, media magic bytes and JSON direct links."),
    ("live_segment_recover", "直播断流重试", "Live retry",
     "直播分片失败时自动刷新源、退避重试，并启用限时/不限时空闲看门狗。",
     "Refreshes live sources, backs off and retries failed fragments, with timed/unlimited idle watchdogs."),
    ("native_site_adapters", "专用站点提取器", "Site extractors",
     "国内/海外逐站提取器与海外 lux/DTDA/DLR 原生兜底，失败后回退通用解析。",
     "Dedicated domestic/overseas site extractors plus lux/DTDA/DLR fallbacks; failures fall back to generic parsing."),
    ("capture_history", "下载记录", "Downloads",
     "保存、失败、跳过都写入下载历史，可在「下载记录」页筛选、预览和重试。",
     "Saved, failed and skipped captures are recorded for filtering, preview and retry on the Downloads tab."),
    ("desktop_notifications", "桌面通知", "Notifications",
     "保存完成、直播开始/录制完成、保存失败时发送桌面通知。",
     "Desktop notifications for save completion, live start/end and save failures."),
    ("page_deep_sniff", "页面深度嗅探", "Page deep sniff",
     "在选定站点页面注入只读脚本，捕获 DOM、Performance、fetch、XHR、MSE、MediaRecorder、WebRTC 线索。",
     "Injects a read-only script into allowlisted pages to collect DOM, Performance, fetch, XHR, MSE, MediaRecorder and WebRTC clues."),
    ("deep_sniff_auto", "自动深度嗅探", "Auto deep sniff",
     "未列入白名单但 HTML 明显含 video/m3u8/mpd 线索的页面也自动启用只读深度嗅探。",
     "Automatically enables read-only deep sniffing on non-allowlisted pages whose HTML clearly contains video/m3u8/mpd clues."),
    ("task_center", "任务管理", "Tasks",
     "统一任务与链接多任务队列：逐任务取消、重试、暂挂、移除和候选资源手动开始。",
     "Unified tasks and link queue: per-task cancel, retry, pause, remove and manual start for candidates."),
    ("resource_filter", "资源过滤", "Resource filter",
     "按后缀、MIME、大小、URL 正则过滤新嗅探的候选资源。",
     "Filters newly sniffed candidates by extension, MIME, size and URL regex."),
    ("deep_sniff_cache", "深度嗅探缓存", "Deep sniff cache",
     "深度嗅探增强：缓存 m3u8 正文、收集疑似 key、支持对任意页面手动触发。",
     "Deep-sniff enhancements: caches m3u8 bodies, collects suspected keys and allows manual triggering on any page."),
    ("record_management", "记录管理", "Records",
     "在「下载记录」多选、失败重试、移除记录和复制链接，不会删除视频文件。",
     "On the Downloads tab: multi-select, retry failures, remove records and copy links without deleting video files."),
]
FEATURE_FLAG_ORDER = list(DEFAULT_FEATURE_FLAGS.keys())

# 普通模式 HLS/DASH 分片并发数 / 安全模式 yt-dlp 限速参数（与 browser_worker.py 中常量保持一致）
YTDLP_FRAGMENT_CONCURRENCY_NORMAL = "6"
SAFE_YTDLP_LIMIT_RATE = "1M"

# v4.9.0 推荐下载参数（参考开源同类工具默认值后折中）：
#   cat-catch：m3u8 并发 6、重试 3 次、退避 500ms×次数；默认屏蔽 ts/srt/vtt 片段类资源
#   res-downloader：并行连接 3、最小分片 1MB、重试 3 次；多分片失败回退单连接
#   N_m3u8DL-RE：重试 7 次、重试等待上限 5s、超时较宽松（100s）、分片并发按 CPU 核数
#   yt-dlp：socket 超时默认 20s；综合取 30s 以兼顾国内 CDN 抖动与失败及时反馈
DEFAULT_DOWNLOAD_PARAMS = {
    "dl_fragment_concurrency": 6,   # 普通模式 HLS/DASH 分片并发（1–16）
    "dl_retry_count": 7,            # 网络/分片连续失败重试次数（1–12）
    "dl_socket_timeout": 30,        # 连接/读取超时秒数（5–120）
    "dl_retry_backoff_ms": 500,     # 指数退避基数毫秒（200–5000），上限 5 秒
    "dl_parallel_connections": 3,   # 直链多连接 Range 并行分片数（2–8）
    "dl_min_part_mb": 1,            # 直链 Range 最小分片大小 MB（1–32）
}
DL_PARAM_LIMITS = {
    "dl_fragment_concurrency": (1, 16),
    "dl_retry_count": (1, 12),
    "dl_socket_timeout": (5, 120),
    "dl_retry_backoff_ms": (200, 5000),
    "dl_parallel_connections": (2, 8),
    "dl_min_part_mb": (1, 32),
}


def _norm_dl_param(key, value):
    """把单个下载参数规整为合法整数；非法值回退推荐默认。"""
    lo, hi = DL_PARAM_LIMITS[key]
    dv = int(DEFAULT_DOWNLOAD_PARAMS[key])
    try:
        if isinstance(value, bool):
            raise ValueError
        n = int(float(value))
    except Exception:
        return dv
    return max(lo, min(hi, n))


def _norm_dl_params(raw):
    """返回规整后的复制字典（只含 6 个下载参数）。"""
    src = raw if isinstance(raw, dict) else {}
    return {k: _norm_dl_param(k, src.get(k, DEFAULT_DOWNLOAD_PARAMS[k])) for k in DEFAULT_DOWNLOAD_PARAMS}


def normalize_feature_flags(raw):
    """规整功能开关：未知键丢弃；缺失键或非法值一律按默认 True（全开）。"""
    out = dict(DEFAULT_FEATURE_FLAGS)
    if isinstance(raw, dict):
        for k in out:
            if k not in raw:
                continue
            v = raw.get(k)
            # 空值 / 空白字符串视为“未填写”→ 保持默认开（与 worker / 插件侧 _flags_bool 保持一致）
            if v is None or (isinstance(v, str) and not v.strip()):
                out[k] = True
            else:
                out[k] = _coerce_bool(v, True)
    return out


def feature_flags_from_cfg(cfg):
    """从配置里取规整后的功能开关字典（缺省=全开）。"""
    return normalize_feature_flags((cfg or {}).get("feature_flags"))


def feature_on(cfg, name):
    """查询某个功能开关是否开启（缺省=True）。"""
    return bool(feature_flags_from_cfg(cfg).get(name, True))


_RUNTIME_FF_CACHE = {"key": None, "flags": {}}


def runtime_feature_flags():
    """从 CAPTURE_ROOT/feature_flags.json 读取当前生效开关（供无 cfg 的核心写盘函数使用；缺省全开）。"""
    try:
        st = os.stat(FEATURE_FLAGS_FILE) if os.path.isfile(FEATURE_FLAGS_FILE) else None
        key = (st.st_mtime_ns, st.st_size) if st is not None else None
    except Exception:
        key = None
    if key is not None and _RUNTIME_FF_CACHE.get("key") == key:
        return dict(_RUNTIME_FF_CACHE.get("flags") or {})
    flags = dict(DEFAULT_FEATURE_FLAGS)
    if key is not None:
        try:
            with open(FEATURE_FLAGS_FILE, "r", encoding="utf-8") as f:
                j = json.load(f)
            raw = j.get("feature_flags") if isinstance(j, dict) and isinstance(j.get("feature_flags"), dict) else j
            if isinstance(raw, dict):
                flags = normalize_feature_flags(raw)
        except Exception:
            pass
    _RUNTIME_FF_CACHE["key"] = key
    _RUNTIME_FF_CACHE["flags"] = flags
    return dict(flags)


def runtime_feature_on(name, default=True):
    try:
        return bool(runtime_feature_flags().get(name, default))
    except Exception:
        return bool(default)


DEFAULT_CONFIG = {
    "save_dir": os.path.join(_EXPORT_ROOT, "自动保存"),
    "link_dir": os.path.join(_EXPORT_ROOT, "链接下载"),
    "douyin_exe": "",
    "bili_exe": "",
    "douyin_capture": True,
    "bili_capture": True,
    "port": 8080,
    "use_watchdog": True,
    "clipboard_watch": True,
    "restore_on_exit": True,
    "link_format": "h264",
    # v5.0.0：清晰度 / 编码 / 自定义 yt-dlp 格式表达式（默认保持 v4.9.0 行为）
    "video_quality": "best",     # best/2160/1440/1080/720/480/360/audio
    "video_codec": "auto",       # auto/h264/h265/vp9/av1
    "custom_format": "",         # 留空=按上面两项生成；非空优先（高级用户手动 -f）
    "capture_mode": "normal",   # normal=普通模式（方便抓取，默认）；safe=安全模式（保守、少请求）
    # v5.0.1：显式网络代理模式。smart=智能分流（国内直连、海外走上游）；upstream=全部走上游；direct=仅直连
    "proxy_mode": "smart",
    "replace_old_on_upgrade": True,   # 清晰度升级时自动替换旧视频；False=保留旧视频，高清版另存一份
    "live_record_minutes": -1,   # 直播录制：-1=不限时（录到直播结束）；0=不录制；1-180=最长录制分钟数
    "language": "zh",   # zh=简体中文；en=English
    "browser_capture": True,
    "browser_edge": True,
    "browser_chrome": True,
    "browser_auto_reopen": True,   # True=开启自动保存时自动重开所选浏览器（默认）；False=只在点「重新打开所选浏览器」时执行
    "client_auto_reopen": True,    # True=开启自动保存时自动重开已打开的抖音/哔哩哔哩客户端（默认，不主动弹出未打开的）；False=只在点「重新打开所选客户端」时重开
    "close_douyin_on_exit": True,  # True=关闭软件（退出）时自动关闭抖音，而不是以普通模式重新打开；False=恢复为普通模式重启抖音
    "feature_flags": dict(DEFAULT_FEATURE_FLAGS),  # 功能开关（默认全部开启，可按项关闭）
    # ---- v4.0.0 高级抓取选项 ----
    "site_filter_mode": "off",        # off=不限制；blacklist=黑名单站点跳过；whitelist=只保存白名单站点
    "site_filter_list": [],           # 站点名单：域名（youtube.com / *.bilibili.com）或站点名（YouTube / 哔哩哔哩）
    "filename_template": "",          # 命名模板，空=内置默认；占位符：{title} {id} {site} {uploader} {date}
    "audio_langs": "",                # 首选音轨语言（逗号分隔，如 zh,en）；空=站点默认
    "subtitle_langs": "",             # 要下载的字幕语言（逗号分隔，如 zh,en）；空=不下载字幕
    "subtitle_mode": "sidecar",       # sidecar=字幕另存文件；embed=内嵌进视频（需要 ffmpeg）
    "download_sections": "",          # 只下载指定时间段，如 00:01:00-00:05:00（逗号分隔多段，需要 ffmpeg）
    "live_from_start": False,         # 直播从中断点/开头开始下载（yt-dlp --live-from-start）
    "live_segment_minutes": 0,        # 直播分段录制：0=不分段；1-720=每段多少分钟后自动切成新文件继续录
    "link_playlist": False,           # 链接下载：把合集/播放列表整页批量下载
    "link_playlist_items": "",        # 合集只下第几项，如 1-10 或 1,3,5-8；空=全部（最多 2000 项）
    "ad_filter_keywords": "",         # 追加的 HLS 广告分片 URL 关键词（逗号分隔；默认关键词始终生效）
    # ---- v4.6.0 高级抓取选项 ----
    "tls_passthrough": "",            # 选择性 TLS 解密透传规则（逗号/换行分隔；支持 *.example.com 与 !host 强制解密）
    "hls_custom_key": "",             # HLS 手动修复密钥（32 位 Hex / Base64 / 16 字节文本）
    "hls_custom_iv": "",              # HLS 手动修复 IV（可选；32 位 Hex / Base64 / 16 字节文本，空=按清单/序号）
    # ---- v4.7.0：页面级深度嗅探域名 ----
    "deep_sniff_hosts": "",           # 追加页面深度嗅探域名（逗号/换行；支持 !host 关闭内置 POC 站点；留空=仅内置 POC 列表）
    # ---- v4.8.0：资源列表/任务中心/过滤规则 ----
    "sniff_queue_mode": "auto",        # auto=嗅探到就自动保存（默认）；manual=先进入任务中心等待手动开始
    "capture_ext_allow": "",           # 只允许这些后缀（逗号分隔，空=不限）
    "capture_ext_block": "ts,m4s,srt,vtt,ass",  # 屏蔽这些后缀（逗号分隔；默认参考猫抓屏蔽 HLS 分片/字幕片段）
    "capture_mime_allow": "",          # MIME 片段白名单（逗号分隔，空=不限）
    "capture_size_min_mb": 0,          # 小于该 MB 的候选不下载（0=不限；大小未知时不拦截）
    "capture_size_max_mb": 0,          # 大于该 MB 的候选不下载（0=不限）
    "capture_url_include": "",         # URL 必须匹配的正则（空=不限）
    "capture_url_exclude": "",         # URL 命中即屏蔽的正则（空=不屏蔽）
    # ---- v4.9.0：推荐下载参数（参考猫抓 / res-downloader / N_m3u8DL-RE 后选取） ----
    "dl_fragment_concurrency": 6,
    "dl_retry_count": 7,
    "dl_socket_timeout": 30,
    "dl_retry_backoff_ms": 500,
    "dl_parallel_connections": 3,
    "dl_min_part_mb": 1,
    # ---- v5.1.0：账号/Cookie、全局限速、后处理、自动化、直播增强 ----
    "active_account_profile": "",       # 账号配置 id；空=按站点域名自动匹配
    "global_rate_limit_kb": 0,          # 全局总带宽上限 KB/s（0=不限速；安全模式仍受 1MB/s 约束）
    "max_concurrent_tasks": 1,          # 链接队列并发数（1=顺序；2-4 并行）
    "post_container": "auto",           # auto/mp4/mkv/webm/mov/mp3/m4a/flac/wav/opus
    "post_audio_only": False,           # 仅提取音频
    "post_video_codec": "copy",         # copy/h264/h265/vp9/av1
    "post_audio_codec": "copy",         # copy/aac/mp3/opus/flac/pcm
    "post_audio_bitrate": "192k",
    "burn_subtitles": "",               # 硬字幕烧录：空=关闭；auto=自动找同名字幕；或字幕文件路径
    "embed_subtitles": False,           # 外挂字幕混入视频容器（软字幕轨）
    "embed_cover": False,               # 内嵌封面
    "embed_metadata": False,            # 写入标题/作者/日期等元数据
    "bili_danmaku": False,              # B 站视频同时保存弹幕 XML+ASS
    "remove_source": False,             # 后处理成功后删除源文件
    "auto_resume_failed": False,        # 启动时自动重试上次失败任务（每个任务最多 auto_resume_max 次）
    "auto_resume_max": 2,
    "watch_dirs": "",                   # 目录监控（每行一个目录；扫描 .url/.txt/.csv 并导入）
    "watch_enabled": False,
    "schedule_enabled": False,          # 启用定时下载计划
    "live_merge_segments": True,        # 直播分段录制结束后自动无损合并
    "live_record_chat": True,           # 直播录制同时保存弹幕/聊天记录（支持 B 站）
    "live_replay_fallback": True,       # 直播源拉流失败时尝试回看/普通下载兜底
    "keep_monitor_in_tray": False,      # 关闭主窗口时保留托盘与后台开播监控（需手动退出）
}
# v5.2.0：注册专业后处理全部默认配置键（与 postprocess.DEFAULT_POST_OPTIONS 单一事实来源）
try:
    import postprocess as _pp_defaults
    DEFAULT_CONFIG.update(_pp_defaults.config_from_options(_pp_defaults.DEFAULT_POST_OPTIONS))
except Exception:
    pass
DEFAULT_CONFIG.setdefault("post_preset", "")

SITE_FILTER_MODES = ("off", "blacklist", "whitelist")
SNIFF_QUEUE_MODES = ("auto", "manual")
FILENAME_TEMPLATE_FIELDS = ("title", "id", "site", "uploader", "date")
DEFAULT_YTDLP_OUTTMPL = "%(title).80B_%(id)s.%(ext)s"
AD_FILTER_DEFAULT_KEYWORDS = ("/ad/", "/ads/", "/advert", "preroll", "midroll", "postroll",
                              "doubleclick", "googleads", "adservice", "adserver", "/commercial")



def _norm_capture_mode(v):
    return "safe" if str(v or "").strip().lower() in ("safe", "安全", "安全模式") else "normal"


def _norm_proxy_mode(v):
    return _proxy_policy.norm_proxy_mode(v)


def _redact_proxy_url(v):
    try:
        return _proxy_policy.redact_proxy_url(v)
    except Exception:
        return ""


def _proxy_url_hash(v):
    try:
        return _proxy_policy.proxy_url_hash(v)
    except Exception:
        return ""


def _proxy_url_same(a, a_hash, b):
    """比较两个上游地址（a 可能只保存了脱敏显示地址 + 指纹）。"""
    b = _norm_upstream_url(b)
    if not b:
        return not _norm_upstream_url(a) and not a_hash
    if a_hash:
        return a_hash == _proxy_url_hash(b)
    return _norm_upstream_url(a) == b


def _norm_link_format(v):
    return "best" if str(v or "").strip().lower() == "best" else "h264"


def _norm_sniff_queue_mode(v):
    return "manual" if str(v or "").strip().lower() in ("manual", "list", "queue", "手动", "先选后下") else "auto"


def _norm_language(v):
    return _i18n.normalize_language(v)


def _norm_site_filter_mode(v):
    s = str(v or "").strip().lower()
    if s in ("blacklist", "black", "黑名单"):
        return "blacklist"
    if s in ("whitelist", "white", "白名单"):
        return "whitelist"
    return "off"


def _norm_site_entry(it):
    """规整一条站点名单：支持域名、*.域名、整条 URL（取主机名）、站点名（如 YouTube / 哔哩哔哩）；非法返回空串。"""
    s = str(it or "").strip().lower()
    if not s:
        return ""
    if "://" in s:
        try:
            s = (urllib.parse.urlparse(s).hostname or "").strip().lower()
        except Exception:
            return ""
    s = s.strip().strip("/")
    while s.startswith("*."):
        s = s[2:]
    if s.startswith("www."):
        s = s[4:]
    s = s.strip(".")
    if not s or len(s) > 120 or " " in s or "/" in s:
        return ""
    if not re.match(r"^[0-9a-z\u4e00-\u9fff._\-]+$", s):
        return ""
    return s


def normalize_site_list(items):
    """规整站点名单（列表或逗号/分号/换行分隔的字符串）：去重、保序、最多 200 条。"""
    if isinstance(items, (list, tuple, set)):
        seq = list(items)
    elif isinstance(items, str):
        seq = re.split(r"[\n,;，；]+", items)
    else:
        seq = []
    out = []
    for it in seq:
        e = _norm_site_entry(it)
        if e and e not in out:
            out.append(e)
    return out[:200]


def normalize_site_filter(mode, items):
    """规整站点过滤配置，返回 (mode, list)。"""
    return _norm_site_filter_mode(mode), normalize_site_list(items)


def site_matches(entry, url="", site=""):
    """站点名单条目是否匹配（站点名相等，或 URL 主机名等于该域名 / 为其子域名）。"""
    e = _norm_site_entry(entry)
    if not e:
        return False
    if site and str(site).strip().lower() == e:
        return True
    host = ""
    try:
        u = str(url or "")
        if "://" in u:
            host = (urllib.parse.urlparse(u).hostname or "").lower().strip(".")
    except Exception:
        host = ""
    if not host:
        return False
    return host == e or host.endswith("." + e)


def site_blocked(url, site="", cfg=None):
    """站点黑白名单判定：被拦截时返回原因文本（中文，用于日志/提示），放行返回空串。"""
    cfg = cfg or {}
    mode = _norm_site_filter_mode(cfg.get("site_filter_mode"))
    items = normalize_site_list(cfg.get("site_filter_list"))
    if mode == "off" or not items:
        return ""
    hit = ""
    for it in items:
        if site_matches(it, url, site):
            hit = it
            break
    if mode == "blacklist" and hit:
        return "站点在黑名单中，已跳过（%s）" % hit
    if mode == "whitelist" and not hit:
        return "站点不在白名单中，已跳过"
    return ""


def normalize_lang_list(v):
    """语言代码列表规整：'zh, en;ja' -> 'zh,en,ja'；非法字符丢弃、去重，最多 6 个。"""
    if isinstance(v, (list, tuple)):
        raw = ",".join(str(x) for x in v)
    else:
        raw = str(v or "")
    out = []
    for part in re.split(r"[,;\s]+", raw):
        p = part.strip()
        if not p or not re.match(r"^[A-Za-z0-9_\-.*]{1,24}$", p):
            continue
        if p not in out:
            out.append(p)
        if len(out) >= 6:
            break
    return ",".join(out)


def lang_list_items(v):
    return [x for x in normalize_lang_list(v).split(",") if x]


def _norm_subtitle_mode(v):
    return "embed" if str(v or "").strip().lower() in ("embed", "内嵌", "嵌入") else "sidecar"


def _norm_watch_dirs(v):
    if isinstance(v, (list, tuple)):
        parts = [str(x).strip() for x in v]
    else:
        parts = [x.strip() for x in re.split(r"[\r\n;]+", str(v or "")) if x.strip()]
    out = []
    for p in parts:
        p = os.path.normpath(p) if p else ""
        if p and p not in out:
            out.append(p)
    return out[:20]


def _norm_postprocess_cfg(cfg):
    """规整后处理配置（委托 postprocess.normalize_options 保持校验一致，v5.2.0 含全部新字段）。"""
    try:
        import postprocess as _pp
        raw = _pp.options_from_config(cfg or {})
        o = _pp.normalize_options(raw, env={})
        out = _pp.config_from_options(o)
        # 保留 preset 名称（仅记录 UI 最近选择，不覆盖其它字段）
        preset = str((cfg or {}).get("post_preset") or "").strip()[:40]
        out["post_preset"] = preset
        return out
    except Exception:
        return {}


_SECTION_TIME = r"(?:\d{1,3}:)?\d{1,2}:\d{2}(?:\.\d{1,3})?"
_SECTION_RE = re.compile(r"^\*?\s*(?P<a>inf|" + _SECTION_TIME + r")\s*-\s*(?P<b>inf|" + _SECTION_TIME + r")$", re.I)


def normalize_download_sections(v):
    """规整时间段下载表达式：'00:01:00-00:05:00, 10:00-inf' -> '*00:01:00-00:05:00,*10:00-inf'；非法返回 ''。"""
    s = str(v or "").strip()
    if not s or len(s) > 120:
        return ""
    parts = [p.strip() for p in re.split(r"[;,；，]+", s) if p.strip()]
    if not parts or len(parts) > 4:
        return ""
    out = []
    for p in parts:
        m = _SECTION_RE.match(p)
        if not m:
            return ""
        a, b = m.group("a").lower(), m.group("b").lower()
        if a == "inf":
            return ""
        out.append("*%s-%s" % (a, b))
    return ",".join(out)


def download_sections_items(v):
    s = normalize_download_sections(v)
    return [x for x in s.split(",") if x]


def normalize_filename_template(v):
    return re.sub(r"\s+", " ", str(v or "").strip())[:120]


def validate_filename_template(v, lang="zh"):
    """校验命名模板；合法返回空串，否则返回错误提示。"""
    s = normalize_filename_template(v)
    if not s:
        return ""
    lg = _norm_language(lang)
    if re.search(r'[\\/:*?"<>|\x00-\x1f]', s):
        return _i18n.pick(lg, "命名模板不能包含 \\ / : * ? \" < > | 这些字符",
                          "Filename template cannot contain \\ / : * ? \" < > |")
    for m in re.finditer(r"\{([^{}]*)\}", s):
        name = m.group(1).strip()
        if name not in FILENAME_TEMPLATE_FIELDS:
            return _i18n.pickf(lg, "命名模板里有不认识的占位符：{%s}（可用：{title} {id} {site} {uploader} {date}）",
                               "Unknown placeholder in filename template: {%s} (available: {title} {id} {site} {uploader} {date})", s=name)
    rest = re.sub(r"\{[^{}]*\}", "", s)
    if "{" in rest or "}" in rest:
        return _i18n.pick(lg, "命名模板里的花括号不成对", "Unbalanced braces in filename template")
    return ""


def render_filename(template, fields, ext=".mp4", fallback="视频", n=120):
    """按命名模板渲染实际文件名（直链 / 直播等非 yt-dlp 路径用）：填占位符并清洗非法字符。"""
    tpl = normalize_filename_template(template)
    fields = fields or {}
    _bad_tpl = False
    if tpl:
        _rest = re.sub(r"\{[^{}]*\}", "", tpl)
        _bad_tpl = bool(re.search(r'[\\/:*?"<>|\x00-\x1f]', tpl) or "{" in _rest or "}" in _rest
                        or any(m.group(1).strip() not in FILENAME_TEMPLATE_FIELDS for m in re.finditer(r"\{([^{}]*)\}", tpl)))
    if not tpl or _bad_tpl:
        base = str(fallback or "视频")
    else:
        def _sub(m):
            val = fields.get(m.group(1).strip(), "")
            return "" if val is None else str(val)
        base = re.sub(r"\{([^{}]*)\}", _sub, tpl)
    base = re.sub(r"[\x00-\x1f\x7f]", " ", base)
    base = re.sub(r'[\\/:*?"<>|]', "", base)
    base = re.sub(r"\.{2,}", ".", base)
    base = re.sub(r"\s+", " ", base).strip(" .")
    base = re.sub(r"_{2,}", "_", base).strip("_ .")
    base = base[:n].strip(" .")
    if not base:
        base = sanitize_filename(fallback, n)
    if re.match(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", base, re.I):
        base = "_" + base
    ext = str(ext or "")
    if ext and not ext.startswith("."):
        ext = "." + ext
    if ext and base.lower().endswith(ext.lower()):
        return base
    return base + ext


_YTDLP_FIELD_MAP = {
    "title": "%(title).80B",
    "id": "%(id)s",
    "site": "%(extractor)s",
    "uploader": "%(uploader).70B",
    "date": "%(uploaddate)s",
}


def ytdlp_outtmpl(template):
    """把命名模板转成 yt-dlp 的 -o 模板；空/非法时回退内置默认 %(title).80B_%(id)s.%(ext)s。"""
    tpl = normalize_filename_template(template)
    if not tpl or validate_filename_template(tpl, "en"):
        return DEFAULT_YTDLP_OUTTMPL
    s = tpl.replace("%", "%%")
    s = re.sub(r"\{([^{}]*)\}", lambda m: _YTDLP_FIELD_MAP.get(m.group(1).strip(), ""), s)
    s = s.strip(" .")
    if not s:
        return DEFAULT_YTDLP_OUTTMPL
    return s + ".%(ext)s"


def valid_playlist_items(s):
    """合集下载范围（如 1-10 / 1,3,5-8）：合法返回 True（每项 1–2000，起止不颠倒）。"""
    s = str(s or "").strip()
    if not s:
        return True
    if not re.match(r"^\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*$", s):
        return False
    for part in s.split(","):
        nums = [int(x) for x in part.split("-")]
        if any(n < 1 or n > 2000 for n in nums):
            return False
        if len(nums) == 2 and nums[0] > nums[1]:
            return False
    return True


def normalize_tls_passthrough(v):
    """选择性 TLS 透传规则：支持域名、*.域名、可选 ! 前缀（强制解密，覆盖前面的透传规则）。
    可写整条 URL（自动取主机名）或 host:port；去重、小写，最多 200 条。"""
    if isinstance(v, (list, tuple)):
        parts = list(v)
    else:
        parts = re.split(r"[\n,;，；\s]+", str(v or ""))
    out = []
    for it in parts:
        s = str(it or "").strip()
        if not s:
            continue
        neg = s.startswith("!")
        if neg:
            s = s[1:].strip()
        if "://" in s:
            try:
                s = urllib.parse.urlparse(s).hostname or ""
            except Exception:
                s = ""
        if s.count(":") == 1 and s.rsplit(":", 1)[1].isdigit():
            s = s.rsplit(":", 1)[0]
        s = s.rstrip(".").lower()
        if not s or len(s) > 120:
            continue
        if not re.fullmatch(r"[a-z0-9*._-]+", s):
            continue
        tok = ("!" if neg else "") + s
        if tok not in out:
            out.append(tok)
        if len(out) >= 200:
            break
    return ",".join(out)


def normalize_deep_sniff_hosts(v):
    """页面级深度嗅探域名规则：与 TLS 透传同一格式（域名 / *.域名 / !host 关闭内置 POC 站点 / 整条 URL）。"""
    return normalize_tls_passthrough(v)


def parse_hls_material(raw, label="key"):
    """解析 HLS 手动密钥/IV 文本为 16 字节；空返回 (None, '')，格式错误返回 (None, 'invalid')。"""
    s = str(raw or "").strip()
    if not s:
        return None, ""
    body = s
    if body.lower().startswith("0x"):
        body = body[2:]
    compact = re.sub(r"\s+", "", body)
    if len(compact) == 32 and re.fullmatch(r"[0-9a-fA-F]{32}", compact):
        return bytes.fromhex(compact), ""
    try:
        pad = "=" * ((4 - len(compact) % 4) % 4)
        b = base64.b64decode(compact + pad, validate=True)
        if len(b) == 16:
            return b, ""
    except Exception:
        pass
    try:
        b = compact.encode("latin-1")
        if len(b) == 16:
            return b, ""
    except Exception:
        pass
    try:
        b = s.encode("latin-1")
        if len(b) == 16:
            return b, ""
    except Exception:
        pass
    return None, "invalid"


def normalize_ad_keywords(v):
    """追加的 HLS 广告分片关键词：列表或逗号/换行分隔字符串 → 去重列表（最多 30 个，每个 ≤48 字符）。"""
    if isinstance(v, (list, tuple)):
        raw = ",".join(str(x) for x in v)
    else:
        raw = str(v or "")
    out = []
    for p in re.split(r"[\n,;，；]+", raw):
        p = p.strip()
        if p and len(p) <= 48 and p not in out:
            out.append(p)
        if len(out) >= 30:
            break
    return out


# ======================================================================
# 配置
# ======================================================================
def _coerce_bool(v, default):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("1", "true", "yes", "on", "是", "开启"):
            return True
        if s in ("0", "false", "no", "off", "否", "关闭", ""):
            return False
    return bool(default)


def load_config(path=None):
    """读取配置；缺失/损坏回退默认值，绝不抛异常。"""
    path = path or CONFIG
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k in DEFAULT_CONFIG:
                if k not in data:
                    continue
                v = data[k]
                dv = DEFAULT_CONFIG[k]
                if isinstance(dv, bool):
                    cfg[k] = _coerce_bool(v, dv)
                elif isinstance(dv, int):
                    try:
                        cfg[k] = int(v)
                    except Exception:
                        pass
                elif isinstance(dv, list):
                    cfg[k] = normalize_site_list(v)
                elif isinstance(dv, dict):
                    # v5.2.0：字典型配置（如 post_metadata_override）不能因类型分支被丢弃
                    if isinstance(v, dict):
                        cfg[k] = v
                    elif isinstance(v, str) and v.strip():
                        cfg[k] = v  # 允许 JSON 字符串，交给后续 _norm_postprocess_cfg 解析
                    else:
                        cfg[k] = dict(dv)
                elif isinstance(dv, str):
                    if isinstance(v, str):
                        if k == "capture_mode":
                            cfg[k] = _norm_capture_mode(v)
                        elif k == "proxy_mode":
                            cfg[k] = _norm_proxy_mode(v)
                        elif k == "link_format":
                            cfg[k] = _norm_link_format(v)
                        elif k == "video_quality":
                            cfg[k] = _fmt_policy.norm_quality(v)
                        elif k == "video_codec":
                            cfg[k] = _fmt_policy.norm_codec(v)
                        elif k == "custom_format":
                            cfg[k] = _fmt_policy.norm_custom_format(v)
                        elif k == "language":
                            cfg[k] = _norm_language(v)
                        elif k in ("douyin_exe", "bili_exe"):
                            cfg[k] = v.strip()
                        elif k == "site_filter_mode":
                            cfg[k] = _norm_site_filter_mode(v)
                        elif k == "subtitle_mode":
                            cfg[k] = _norm_subtitle_mode(v)
                        elif k in ("audio_langs", "subtitle_langs"):
                            cfg[k] = normalize_lang_list(v)
                        elif k == "download_sections":
                            cfg[k] = normalize_download_sections(v)
                        elif k == "filename_template":
                            cfg[k] = normalize_filename_template(v)
                        elif k in ("link_playlist_items", "ad_filter_keywords", "hls_custom_key", "hls_custom_iv"):
                            cfg[k] = v.strip()
                        elif k == "tls_passthrough":
                            cfg[k] = normalize_tls_passthrough(v)
                        elif k == "deep_sniff_hosts":
                            cfg[k] = normalize_deep_sniff_hosts(v)
                        elif k == "sniff_queue_mode":
                            cfg[k] = _norm_sniff_queue_mode(v)
                        elif k in ("capture_ext_allow", "capture_ext_block", "capture_mime_allow",
                                   "capture_url_include", "capture_url_exclude"):
                            cfg[k] = v.strip()
                        elif k in DL_PARAM_LIMITS:
                            cfg[k] = _norm_dl_param(k, v)
                        else:
                            cfg[k] = v
            # 旧版配置文件只有 remove_source（没有 v5.2 的 post_remove_source 别名）。DEFAULT_CONFIG 里
            # 别名默认 False 会覆盖用户旧值，必须先按旧键迁移，避免升级后“成功后删除源文件”被悄悄关掉。
            if isinstance(data, dict) and "post_remove_source" not in data and "remove_source" in data:
                cfg["post_remove_source"] = _coerce_bool(data.get("remove_source"), False)
            for _pp in _norm_postprocess_cfg(cfg).items():
                cfg[_pp[0]] = _pp[1]
            cfg["watch_dirs"] = "\n".join(_norm_watch_dirs(cfg.get("watch_dirs", "")))
            cfg["active_account_profile"] = str(cfg.get("active_account_profile") or "").strip()[:64]
            try:
                cfg["global_rate_limit_kb"] = max(0, min(10485760, int(float(cfg.get("global_rate_limit_kb") or 0))))
            except Exception:
                cfg["global_rate_limit_kb"] = 0
            try:
                cfg["max_concurrent_tasks"] = max(1, min(4, int(float(cfg.get("max_concurrent_tasks") or 1))))
            except Exception:
                cfg["max_concurrent_tasks"] = 1
            try:
                cfg["auto_resume_max"] = max(0, min(10, int(float(cfg.get("auto_resume_max") or 0))))
            except Exception:
                cfg["auto_resume_max"] = 2
            if isinstance(data.get("feature_flags"), dict):
                cfg["feature_flags"] = normalize_feature_flags(data.get("feature_flags"))
    except FileNotFoundError:
        pass
    except Exception:
        try:
            if os.path.exists(path):
                os.replace(path, path + ".corrupt")
        except Exception:
            pass
    return cfg


_TMP_SEQ = itertools.count(1)


def _atomic_tmp_name(path):
    """每次写盘唯一的临时文件名（pid + 线程 + 递增序号）：同一进程多线程同时保存配置也不会互相撞名。"""
    return "%s.%d.%d.%d.tmp" % (path, os.getpid(), threading.get_ident(), next(_TMP_SEQ))


_CONFIG_SAVE_LOCK = threading.Lock()


def _replace_retry(src, dst, attempts=15, delay=0.02):
    """Windows 下并发 os.replace 可能短暂 PermissionError（共享冲突/杀毒扫描），退避重试。"""
    last = None
    for i in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError as e:
            last = e
            if i < attempts - 1:
                try:
                    time.sleep(min(delay * (i + 1), 0.25))
                except Exception:
                    pass
    if last is not None:
        raise last


def save_config(cfg, path=None, _lock=True):
    """原子写入配置（只保存已知字段）。跨进程文件锁 + 同进程线程锁串行写入。"""
    path = path or CONFIG
    if not _lock:
        return _save_config_body(cfg, path)
    try:
        from file_lock import FileLock
    except Exception:
        return _save_config_body(cfg, path)
    with FileLock(path):
        return _save_config_body(cfg, path)


def update_config(mutator, path=None):
    """原子读改写配置：mutator(cfg) 可就地修改并返回 None，或抛异常中止且不落盘。"""
    path = path or CONFIG
    try:
        from file_lock import FileLock
    except Exception:
        cfg = load_config(path)
        res = mutator(cfg)
        if res is not None:
            cfg = res
        _save_config_under_lock(cfg, path)
        return cfg
    with FileLock(path):
        cfg = load_config(path)
        res = mutator(cfg)
        if res is not None:
            cfg = res
        _save_config_under_lock(cfg, path)
        return cfg


def _save_config_under_lock(cfg, path):
    """锁内保存；兼容旧测试把 save_config  monkeypatch 成 (cfg, path=None) 的情况。"""
    try:
        return save_config(cfg, path, _lock=False)
    except TypeError as e:
        if "_lock" not in str(e):
            raise
        return save_config(cfg, path)


def _save_config_body(cfg, path=None):
    path = path or CONFIG
    old_proxy_mode = None
    try:
        with open(path, "r", encoding="utf-8") as _f:
            _old = json.load(_f)
        if isinstance(_old, dict):
            old_proxy_mode = _norm_proxy_mode(_old.get("proxy_mode", "smart"))
    except Exception:
        old_proxy_mode = None
    data = {k: cfg.get(k, DEFAULT_CONFIG[k]) for k in DEFAULT_CONFIG}
    data["feature_flags"] = normalize_feature_flags(data.get("feature_flags"))
    data["capture_mode"] = _norm_capture_mode(data.get("capture_mode"))
    data["proxy_mode"] = _norm_proxy_mode(data.get("proxy_mode"))
    data["link_format"] = _norm_link_format(data.get("link_format"))
    data["video_quality"] = _fmt_policy.norm_quality(data.get("video_quality"))
    data["video_codec"] = _fmt_policy.norm_codec(data.get("video_codec"))
    data["custom_format"] = _fmt_policy.norm_custom_format(data.get("custom_format"))
    data["language"] = _norm_language(data.get("language"))
    data["site_filter_mode"] = _norm_site_filter_mode(data.get("site_filter_mode"))
    data["site_filter_list"] = normalize_site_list(data.get("site_filter_list"))
    data["subtitle_mode"] = _norm_subtitle_mode(data.get("subtitle_mode"))
    data["audio_langs"] = normalize_lang_list(data.get("audio_langs"))
    data["subtitle_langs"] = normalize_lang_list(data.get("subtitle_langs"))
    data["download_sections"] = normalize_download_sections(data.get("download_sections"))
    data["filename_template"] = normalize_filename_template(data.get("filename_template"))
    data["link_playlist_items"] = str(data.get("link_playlist_items") or "").strip()
    data["ad_filter_keywords"] = str(data.get("ad_filter_keywords") or "").strip()
    data["tls_passthrough"] = normalize_tls_passthrough(data.get("tls_passthrough"))
    data["deep_sniff_hosts"] = normalize_deep_sniff_hosts(data.get("deep_sniff_hosts"))
    data["hls_custom_key"] = str(data.get("hls_custom_key") or "").strip()
    data["hls_custom_iv"] = str(data.get("hls_custom_iv") or "").strip()
    data["sniff_queue_mode"] = _norm_sniff_queue_mode(data.get("sniff_queue_mode"))
    for _k in ("capture_ext_allow", "capture_ext_block", "capture_mime_allow",
               "capture_url_include", "capture_url_exclude"):
        data[_k] = str(data.get(_k) or "").strip()
    for _k in ("capture_size_min_mb", "capture_size_max_mb"):
        try:
            data[_k] = max(0, min(1048576, int(float(data.get(_k) or 0))))
        except Exception:
            data[_k] = 0
    for _pp in _norm_postprocess_cfg(data).items():
        data[_pp[0]] = _pp[1]
    data["watch_dirs"] = "\n".join(_norm_watch_dirs(data.get("watch_dirs", "")))
    data["active_account_profile"] = str(data.get("active_account_profile") or "").strip()[:64]
    try:
        data["global_rate_limit_kb"] = max(0, min(10485760, int(float(data.get("global_rate_limit_kb") or 0))))
    except Exception:
        data["global_rate_limit_kb"] = 0
    try:
        data["max_concurrent_tasks"] = max(1, min(4, int(float(data.get("max_concurrent_tasks") or 1))))
    except Exception:
        data["max_concurrent_tasks"] = 1
    try:
        data["auto_resume_max"] = max(0, min(10, int(float(data.get("auto_resume_max") or 0))))
    except Exception:
        data["auto_resume_max"] = 2
    for _k in DL_PARAM_LIMITS:
        data[_k] = _norm_dl_param(_k, data.get(_k))
    _adv_on = bool(data.get("feature_flags", {}).get("advanced_features", True))
    with _CONFIG_SAVE_LOCK:
        os.makedirs(os.path.dirname(path) or DATA_DIR, exist_ok=True)
        tmp = _atomic_tmp_name(path)
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            _replace_retry(tmp, path)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            raise
        # 同步写功能开关文件：worker / 插件热加载用（原子替换；失败不影响配置保存）
        try:
            os.makedirs(os.path.dirname(FEATURE_FLAGS_FILE) or ".", exist_ok=True)
            ff_tmp = _atomic_tmp_name(FEATURE_FLAGS_FILE)
            with open(ff_tmp, "w", encoding="utf-8") as f:
                json.dump({"feature_flags": data["feature_flags"]}, f, ensure_ascii=False)
            _replace_retry(ff_tmp, FEATURE_FLAGS_FILE)
        except Exception:
            try:
                if "ff_tmp" in locals() and os.path.exists(ff_tmp):
                    os.remove(ff_tmp)
            except Exception:
                pass
        # 同步写 TLS 透传规则文件：插件按 mtime 热加载，保存后下一次 TLS 握手即生效
        try:
            os.makedirs(os.path.dirname(TLS_RULES_FILE) or ".", exist_ok=True)
            tls_tmp = _atomic_tmp_name(TLS_RULES_FILE)
            with open(tls_tmp, "w", encoding="utf-8") as f:
                f.write(data["tls_passthrough"] if _adv_on else "")
            _replace_retry(tls_tmp, TLS_RULES_FILE)
        except Exception:
            try:
                if "tls_tmp" in locals() and os.path.exists(tls_tmp):
                    os.remove(tls_tmp)
            except Exception:
                pass
        # 同步写页面级深度嗅探域名规则文件：插件按 mtime 热加载，保存后下一次 HTML 响应即生效
        try:
            os.makedirs(os.path.dirname(DEEP_SNIFF_RULES_FILE) or ".", exist_ok=True)
            ds_tmp = _atomic_tmp_name(DEEP_SNIFF_RULES_FILE)
            with open(ds_tmp, "w", encoding="utf-8") as f:
                f.write(data["deep_sniff_hosts"] if _adv_on else "")
            _replace_retry(ds_tmp, DEEP_SNIFF_RULES_FILE)
        except Exception:
            try:
                if "ds_tmp" in locals() and os.path.exists(ds_tmp):
                    os.remove(ds_tmp)
            except Exception:
                pass
        # v4.8.0：资源过滤规则文件（插件按 mtime 热加载，只影响之后新嗅探的候选资源）
        try:
            import resource_filter as _rf
            _rf.write_rules_file(data if _adv_on else {}, path=RESOURCE_FILTER_FILE)
        except Exception:
            pass
    # F-09/R5：代理模式（直连/智能/全部上游）变化后清掉空闲本地桥，避免长驻进程
    # 继续保留旧代理的监听端口/线程；仍被网关等持有引用的桥延迟到释放时关闭。
    if old_proxy_mode is None or old_proxy_mode != data["proxy_mode"]:
        try:
            import proxy_transport as _pt
            _pt.close_idle_bridges()
        except Exception:
            pass


def validate_config(cfg, require_douyin=False):
    """返回错误信息列表（空列表 = 合法）。按配置语言输出。"""
    errs = []
    lg = _norm_language(cfg.get("language"))
    try:
        port = int(cfg.get("port", 8080))
        if not (1024 <= port <= 65535):
            errs.append(_i18n.pick(lg, "端口必须在 1024–65535 之间", "Port must be between 1024 and 65535"))
    except Exception:
        errs.append(_i18n.pick(lg, "端口必须是数字", "Port must be a number"))
    for key, label, en_label in (("save_dir", "保存目录", "Save folder"), ("link_dir", "链接下载目录", "Link download folder")):
        v = (cfg.get(key) or "").strip()
        if not v:
            errs.append(_i18n.pickf(lg, "{label}不能为空", "{label} cannot be empty", label=_i18n.pick(lg, label, en_label)))
        elif os.path.exists(v) and not os.path.isdir(v):
            errs.append(_i18n.pickf(lg, "{label}指向了一个文件：{v}", "{label} points to a file: {v}", label=_i18n.pick(lg, label, en_label), v=v))
        elif not os.path.isabs(v):
            errs.append(_i18n.pickf(lg, "{label}必须是完整路径（例如 D:\\文件夹）", "{label} must be an absolute path (e.g. D:\\Folder)", label=_i18n.pick(lg, label, en_label)))
    exe = (cfg.get("douyin_exe") or "").strip()
    if exe and not os.path.isfile(exe):
        errs.append(_i18n.pickf(lg, "找不到抖音程序：{exe}", "Douyin executable not found: {exe}", exe=exe))
    elif require_douyin and not exe:
        errs.append(_i18n.pick(lg, "还没有识别到抖音程序，请在设置里点「自动识别」或手动选择", "Douyin app not detected yet. Click \"Auto-detect\" in Settings or select it manually."))
    bexe = (cfg.get("bili_exe") or "").strip()
    if bexe and not os.path.isfile(bexe):
        errs.append(_i18n.pickf(lg, "找不到哔哩哔哩客户端：{bexe}", "Bilibili desktop app not found: {bexe}", bexe=bexe))
    if cfg.get("link_format") not in ("h264", "best"):
        errs.append(_i18n.pick(lg, "下载格式选项非法", "Invalid download format option"))
    _raw_q = str(cfg.get("video_quality", "best") or "").strip().lower()
    if _raw_q not in ("", "best", "auto", "max", "source") and _raw_q not in _fmt_policy.QUALITY_CHOICES:
        errs.append(_i18n.pick(lg, "清晰度选项非法（可选：best/2160/1440/1080/720/480/360/audio）",
                               "Invalid quality option (use best/2160/1440/1080/720/480/360/audio)"))
    _raw_c = str(cfg.get("video_codec", "auto") or "").strip().lower()
    if _raw_c not in ("", "auto") and _raw_c not in _fmt_policy.CODEC_CHOICES:
        errs.append(_i18n.pick(lg, "视频编码选项非法（可选：auto/h264/h265/vp9/av1）",
                               "Invalid video codec option (use auto/h264/h265/vp9/av1)"))
    if str(cfg.get("custom_format", "") or "").strip() and not _fmt_policy.norm_custom_format(cfg.get("custom_format")):
        errs.append(_i18n.pick(lg, "自定义格式表达式格式不正确（示例：bv*[height<=1080]+ba/b；不允许换行、引号、分号）",
                               "Invalid custom format expression (e.g. bv*[height<=1080]+ba/b; no newlines, quotes, or semicolons)"))
    if cfg.get("capture_mode", "normal") not in ("normal", "safe"):
        errs.append(_i18n.pick(lg, "抓取模式选项非法", "Invalid capture mode option"))
    if not _proxy_policy.is_valid_proxy_mode(cfg.get("proxy_mode", "smart")):
        errs.append(_i18n.pick(lg, "代理模式选项非法（可选：smart/upstream/direct）",
                               "Invalid proxy mode option (use smart/upstream/direct)"))
    try:
        live_m = int(cfg.get("live_record_minutes", -1))
        if live_m != -1 and not (0 <= live_m <= 180):
            errs.append(_i18n.pick(lg, "直播录制时长必须为 -1（不限时）、0（不录制）或 1–180 分钟",
                                   "Live recording duration must be -1 (unlimited), 0 (disabled) or 1–180 minutes"))
    except Exception:
        errs.append(_i18n.pick(lg, "直播录制时长必须是数字", "Live recording duration must be a number"))
    # ---- v5.1.0：全局限速 / 并发 / 自动重试 / 后处理校验 ----
    try:
        _gr = float(cfg.get("global_rate_limit_kb") or 0)
        if _gr < 0 or _gr > 10485760:
            errs.append(_i18n.pick(lg, "全局限速必须在 0–10485760 KB/s 之间（0=不限速）",
                                   "Global speed limit must be between 0 and 10485760 KB/s (0 = unlimited)"))
    except Exception:
        errs.append(_i18n.pick(lg, "全局限速必须是数字", "Global speed limit must be a number"))
    for _k, _lo, _hi, _zh, _en in (
        ("max_concurrent_tasks", 1, 4, "链接队列并发数", "Link queue concurrency"),
        ("auto_resume_max", 0, 10, "失败任务自动重试次数", "Auto-retry failed tasks count"),
    ):
        try:
            _iv = int(cfg.get(_k))
            if not (_lo <= _iv <= _hi):
                errs.append(_i18n.pickf(lg, "{label}必须在 {lo}–{hi} 之间", "{label} must be between {lo} and {hi}",
                                        label=_i18n.pick(lg, _zh, _en), lo=_lo, hi=_hi))
        except Exception:
            errs.append(_i18n.pickf(lg, "{label}必须是数字", "{label} must be a number", label=_i18n.pick(lg, _zh, _en)))
    for _wd in _norm_watch_dirs(cfg.get("watch_dirs", "")):
        if os.path.exists(_wd) and not os.path.isdir(_wd):
            errs.append(_i18n.pickf(lg, "目录监控路径不是文件夹：{v}", "Watch folder path is not a folder: {v}", v=_wd[:120]))
    # ---- v5.2.0 专业后处理参数校验（不受高级功能开关影响） ----
    try:
        import postprocess as _pp_val
        for _e in _pp_val.validate_options(_pp_val.options_from_config(cfg or {}), env={}):
            errs.append(_i18n.pickf(lg, "后处理：{e}", "Post-processing: {e}", e=_e))
    except Exception:
        pass
    # ---- v4.0.0 高级选项校验（v4.9.0：高级功能总开关关闭时跳过，运行时按推荐默认执行） ----
    if not feature_on(cfg, "advanced_features"):
        return errs
    if str(cfg.get("site_filter_mode", "off")) not in SITE_FILTER_MODES:
        errs.append(_i18n.pick(lg, "站点过滤模式选项非法", "Invalid site filter mode"))
    raw_list = cfg.get("site_filter_list")
    items = normalize_site_list(raw_list)
    if isinstance(raw_list, (list, tuple)):
        for it in raw_list:
            if str(it or "").strip() and not _norm_site_entry(it):
                errs.append(_i18n.pickf(lg, "站点名单格式不正确：{v}（请填写域名，如 youtube.com）",
                                        "Invalid site entry: {v} (use a domain such as youtube.com)", v=str(it)[:40]))
                break
    elif isinstance(raw_list, str) and raw_list.strip() and not items:
        errs.append(_i18n.pick(lg, "站点名单格式不正确（请填写域名，如 youtube.com）",
                               "Invalid site list (use domains such as youtube.com)"))
    if _norm_site_filter_mode(cfg.get("site_filter_mode")) == "whitelist" and not items:
        errs.append(_i18n.pick(lg, "白名单模式需要至少填写一个站点", "Whitelist mode needs at least one site"))
    tpl_err = validate_filename_template(cfg.get("filename_template"), lg)
    if tpl_err:
        errs.append(tpl_err)
    for key, label, en_label in (("audio_langs", "首选音轨语言", "Preferred audio languages"),
                                 ("subtitle_langs", "字幕语言", "Subtitle languages")):
        raw_v = cfg.get(key)
        raw_s = ",".join(str(x) for x in raw_v) if isinstance(raw_v, (list, tuple)) else str(raw_v or "")
        if raw_s.strip():
            toks = [t for t in re.split(r"[,;\s]+", raw_s.strip()) if t]
            if not toks or len(toks) > 6 or any(not re.match(r"^[A-Za-z0-9_\-.*]{1,24}$", t) for t in toks):
                errs.append(_i18n.pickf(lg, "{label}格式不正确（示例：zh,en，最多 6 个）", "{label} has an invalid format (e.g. zh,en; up to 6)",
                                        label=_i18n.pick(lg, label, en_label)))
    if str(cfg.get("subtitle_mode", "sidecar")) not in ("sidecar", "embed"):
        errs.append(_i18n.pick(lg, "字幕保存方式选项非法", "Invalid subtitle mode"))
    sec_raw = str(cfg.get("download_sections") or "").strip()
    if sec_raw and not normalize_download_sections(sec_raw):
        errs.append(_i18n.pick(lg, "时间段格式不正确（示例：00:01:00-00:05:00，或 10:15-inf 表示到结尾）",
                               "Invalid time range (e.g. 00:01:00-00:05:00, or 10:15-inf for until the end)"))
    try:
        seg_m = int(cfg.get("live_segment_minutes", 0))
        if not (seg_m == 0 or 1 <= seg_m <= 720):
            errs.append(_i18n.pick(lg, "直播分段录制时长必须为 0（不分段）或 1–720 分钟",
                                   "Live segment duration must be 0 (off) or 1–720 minutes"))
    except Exception:
        errs.append(_i18n.pick(lg, "直播分段录制时长必须是数字", "Live segment duration must be a number"))
    pl_items = str(cfg.get("link_playlist_items") or "").strip()
    if pl_items and not valid_playlist_items(pl_items):
        errs.append(_i18n.pick(lg, "合集下载范围格式不正确（示例：1-10 或 1,3,5-8，范围 1–2000）",
                               "Invalid playlist items range (e.g. 1-10 or 1,3,5-8, within 1-2000)"))
    # ---- v4.6.0 选择性透传 / HLS 手动密钥校验 ----
    tls_raw = cfg.get("tls_passthrough")
    if isinstance(tls_raw, (list, tuple)):
        _tls_tokens = [str(x or "").strip() for x in tls_raw if str(x or "").strip()]
    else:
        _tls_tokens = [x for x in re.split(r"[\n,;，；\s]+", str(tls_raw or "")) if x]
    for tok in _tls_tokens:
        if not normalize_tls_passthrough(tok):
            errs.append(_i18n.pickf(lg, "TLS 透传规则格式不正确：{v}（示例：example.com、*.example.com，!host 表示强制解密）",
                                    "Invalid TLS passthrough rule: {v} (e.g. example.com, *.example.com; !host forces MITM)", v=tok[:40]))
            break
    if parse_hls_material(cfg.get("hls_custom_key"), "key")[1]:
        errs.append(_i18n.pick(lg, "HLS 手动密钥格式不正确（请填写 32 位 Hex、Base64 或 16 字节文本）",
                               "Invalid HLS key (use 32-char hex, Base64, or 16-byte text)"))
    if parse_hls_material(cfg.get("hls_custom_iv"), "iv")[1]:
        errs.append(_i18n.pick(lg, "HLS 手动 IV 格式不正确（请填写 32 位 Hex、Base64 或 16 字节文本，留空则自动推导）",
                               "Invalid HLS IV (use 32-char hex, Base64, or 16-byte text, or leave empty)"))
    # ---- v4.7.0 页面深度嗅探域名校验 ----
    ds_raw = cfg.get("deep_sniff_hosts")
    if isinstance(ds_raw, (list, tuple)):
        _ds_tokens = [str(x or "").strip() for x in ds_raw if str(x or "").strip()]
    else:
        _ds_tokens = [x for x in re.split(r"[\n,;，；\s]+", str(ds_raw or "")) if x]
    for tok in _ds_tokens:
        if not normalize_deep_sniff_hosts(tok):
            errs.append(_i18n.pickf(lg, "深度嗅探域名格式不正确：{v}（示例：example.com、*.example.com，!host 表示关闭内置站点）",
                                    "Invalid deep sniff host rule: {v} (e.g. example.com, *.example.com; !host disables a built-in site)", v=tok[:40]))
            break
    # ---- v4.8.0 资源过滤规则 / 嗅探队列模式 ----
    if str(cfg.get("sniff_queue_mode", "auto")) not in SNIFF_QUEUE_MODES:
        errs.append(_i18n.pick(lg, "嗅探处理模式选项非法", "Invalid sniff handling mode"))
    try:
        import resource_filter as _rf
        for e in _rf.validate_rules(cfg, lang=lg):
            errs.append(e)
    except Exception:
        pass
    try:
        smin = int(float(cfg.get("capture_size_min_mb") or 0))
        smax = int(float(cfg.get("capture_size_max_mb") or 0))
        if smin < 0 or smax < 0:
            errs.append(_i18n.pick(lg, "文件大小过滤不能为负数", "File size filters cannot be negative"))
        elif smin > 0 and smax > 0 and smax < smin:
            errs.append(_i18n.pick(lg, "最小文件大小不能大于最大文件大小",
                                   "Minimum file size cannot be greater than maximum file size"))
    except Exception:
        errs.append(_i18n.pick(lg, "文件大小过滤必须是数字", "File size filters must be numbers"))
    # ---- v4.9.0 推荐下载参数校验 ----
    for _k, (_lo, _hi) in DL_PARAM_LIMITS.items():
        _label_zh = {
            "dl_fragment_concurrency": "分片并发数",
            "dl_retry_count": "重试次数",
            "dl_socket_timeout": "连接超时（秒）",
            "dl_retry_backoff_ms": "重试退避（毫秒）",
            "dl_parallel_connections": "直链并行连接数",
            "dl_min_part_mb": "最小分片大小（MB）",
        }[_k]
        _label_en = {
            "dl_fragment_concurrency": "Fragment concurrency",
            "dl_retry_count": "Retry count",
            "dl_socket_timeout": "Socket timeout (s)",
            "dl_retry_backoff_ms": "Retry backoff (ms)",
            "dl_parallel_connections": "Direct download connections",
            "dl_min_part_mb": "Minimum part size (MB)",
        }[_k]
        _raw_v = cfg.get(_k, DEFAULT_DOWNLOAD_PARAMS[_k])
        try:
            if isinstance(_raw_v, bool):
                raise ValueError
            _iv = int(float(_raw_v))
        except Exception:
            errs.append(_i18n.pickf(lg, "{label}必须是数字", "{label} must be a number",
                                    label=_i18n.pick(lg, _label_zh, _label_en)))
            continue
        if not (_lo <= _iv <= _hi):
            errs.append(_i18n.pickf(lg, "{label}必须在 {lo}–{hi} 之间", "{label} must be between {lo} and {hi}",
                                    label=_i18n.pick(lg, _label_zh, _label_en), lo=_lo, hi=_hi))
    return errs


def ensure_dirs(cfg):
    for key in ("save_dir", "link_dir"):
        try:
            if cfg.get(key):
                os.makedirs(cfg[key], exist_ok=True)
        except Exception:
            pass
    for d in (DATA_DIR, CAPTURE_ROOT, MITM_CONF, LOGS_DIR):
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass


def save_runtime_settings(cfg):
    """把需要热生效的轻量设置写入 capture/runtime_settings.json（供正在运行的 mitmproxy 插件读取）。
    目前用于「视频画质」：修改后无需重启 mitmproxy/浏览器即可让后续网页视频识别立即采用新画质偏好。"""
    tmp = ""
    try:
        cfg = cfg or {}
        data = {}
        _ff_present = isinstance(cfg.get("feature_flags"), dict) or "advanced_features" in cfg
        _adv_on = feature_on(cfg, "advanced_features") if _ff_present else True
        if "link_format" in cfg:
            data["link_format"] = _norm_link_format(cfg.get("link_format"))
        if "video_quality" in cfg:
            data["video_quality"] = _fmt_policy.norm_quality(cfg.get("video_quality"))
        if "video_codec" in cfg:
            data["video_codec"] = _fmt_policy.norm_codec(cfg.get("video_codec"))
        if "custom_format" in cfg:
            data["custom_format"] = _fmt_policy.norm_custom_format(cfg.get("custom_format"))
        if "proxy_mode" in cfg:
            data["proxy_mode"] = _norm_proxy_mode(cfg.get("proxy_mode"))
        try:
            import postprocess as _pp_rt
            _pp_cfg_keys = set(_pp_rt.CFG_TO_OPTION.keys())
        except Exception:
            _pp_cfg_keys = {"post_container"}
        if any(k in cfg for k in _pp_cfg_keys):
            data["postprocess"] = _norm_postprocess_cfg(cfg)
        if "global_rate_limit_kb" in cfg:
            try:
                _rate = float(cfg.get("global_rate_limit_kb") or 0)
                if _rate <= 0:
                    _rate = 0.0
                _pf = cfg.get("feature_flags") if isinstance(cfg.get("feature_flags"), dict) else {}
                if str(cfg.get("capture_mode") or "normal") == "safe" and _pf.get("safe_limit_rate", True):
                    _rate = min(_rate, 1024.0) if _rate > 0 else 1024.0
                data["global_rate_limit_kb"] = _rate
            except Exception:
                pass
        for _k in ("active_account_profile", "live_merge_segments", "live_record_chat",
                   "live_replay_fallback", "auto_resume_failed", "auto_resume_max"):
            if _k in cfg:
                data[_k] = cfg.get(_k)
        if "sniff_queue_mode" in cfg or (_ff_present and not _adv_on):
            data["sniff_queue_mode"] = (_norm_sniff_queue_mode(cfg.get("sniff_queue_mode"))
                                         if _adv_on else "auto")
        _rf_keys = ("ext_allow", "ext_block", "mime_allow", "size_min_mb", "size_max_mb",
                    "url_include", "url_exclude", "capture_ext_allow", "capture_ext_block",
                    "capture_mime_allow", "capture_size_min_mb", "capture_size_max_mb",
                    "capture_url_include", "capture_url_exclude")
        if any(k in cfg for k in _rf_keys) or (_ff_present and not _adv_on):
            try:
                import resource_filter as _rf
                data["resource_filter"] = _rf.normalize_rules(cfg if _adv_on else {})
            except Exception:
                pass
        os.makedirs(CAPTURE_ROOT, exist_ok=True)
        tmp = RUNTIME_SETTINGS + ".tmp.%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, RUNTIME_SETTINGS)
        return True
    except Exception:
        try:
            if tmp and os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


# ======================================================================
# 自动识别抖音程序
# ======================================================================
def _norm_file(p):
    try:
        return os.path.normpath(os.path.abspath(str(p).strip().strip('"')))
    except Exception:
        return ""


def _is_douyin_exe(p):
    try:
        return bool(p) and os.path.isfile(p) and os.path.basename(p).lower() == "douyin.exe"
    except Exception:
        return False


def _exe_from_text(s):
    if not s:
        return ""
    s = str(s).strip()
    for pat in (r'"([^"]+?\.exe)"', r'([A-Za-z]:\\[^\r\n"]*?douyin\.exe)'):
        m = re.search(pat, s, re.I)
        if m:
            cand = _norm_file(m.group(1))
            if _is_douyin_exe(cand):
                return cand
    cand = _norm_file(s.split(",")[0])
    if _is_douyin_exe(cand):
        return cand
    return ""


def _scan_registry_uninstall():
    hits = []
    views = (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY)
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in views:
            try:
                with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
                                    0, winreg.KEY_READ | view) as root:
                    n = winreg.QueryInfoKey(root)[0]
                    for i in range(n):
                        try:
                            sub = winreg.EnumKey(root, i)
                            with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | view) as k:
                                def qv(name):
                                    try:
                                        return str(winreg.QueryValueEx(k, name)[0])
                                    except Exception:
                                        return ""
                                dn = qv("DisplayName")
                                if "抖音" not in dn and "douyin" not in dn.lower():
                                    continue
                                for val in (qv("DisplayIcon"), qv("InstallLocation"), qv("UninstallString")):
                                    exe = _exe_from_text(val)
                                    if exe:
                                        hits.append(exe)
                                loc = qv("InstallLocation").strip().strip('"')
                                if loc:
                                    for rel in ("douyin.exe", os.path.join("douyin", "douyin.exe"),
                                                os.path.join("Douyin", "douyin.exe")):
                                        cand = _norm_file(os.path.join(loc, rel))
                                        if _is_douyin_exe(cand):
                                            hits.append(cand)
                        except Exception:
                            continue
            except Exception:
                continue
    return hits


def _scan_app_paths():
    hits = []
    sub = r"Software\Microsoft\Windows\CurrentVersion\App Paths\douyin.exe"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | view) as k:
                    val = str(winreg.QueryValueEx(k, "")[0])
                    exe = _exe_from_text(val)
                    if exe:
                        hits.append(exe)
            except Exception:
                pass
    return hits


def _scan_common_paths():
    hits = []
    env = os.environ
    roots = []
    for base in (env.get("LOCALAPPDATA"), env.get("APPDATA"), env.get("ProgramFiles"),
                 env.get("ProgramFiles(x86)"), env.get("USERPROFILE")):
        if base:
            roots.append(base)
    for base in roots:
        for rel in ("douyin/douyin.exe", "Douyin/douyin.exe", "Programs/douyin/douyin.exe",
                    "Programs/Douyin/douyin.exe", "抖音/douyin.exe"):
            cand = _norm_file(os.path.join(base, rel))
            if _is_douyin_exe(cand):
                hits.append(cand)
    drives = []
    try:
        for part in psutil.disk_partitions(all=False):
            mp = part.mountpoint
            if mp and mp not in drives:
                drives.append(mp)
    except Exception:
        pass
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        mp = letter + ":\\"
        if os.path.isdir(mp) and mp not in drives:
            drives.append(mp)
    for mp in drives:
        for rel in ("douyin/douyin.exe", "抖音/douyin.exe", "apps/douyin/douyin.exe",
                    "software/douyin/douyin.exe", "Program Files/douyin/douyin.exe",
                    "Program Files (x86)/douyin/douyin.exe"):
            cand = _norm_file(os.path.join(mp, rel))
            if _is_douyin_exe(cand):
                hits.append(cand)
    w = shutil.which("douyin.exe") or shutil.which("douyin")
    if _is_douyin_exe(w):
        hits.append(_norm_file(w))
    return hits


def _scan_running_process():
    if psutil is None:
        return []
    hits = []
    for p in psutil.process_iter(["pid", "name", "exe", "cmdline"]):
        try:
            if (p.info.get("name") or "").lower() != "douyin.exe":
                continue
            exe = p.info.get("exe") or ""
            cmd = " ".join(p.info.get("cmdline") or [])
            if _is_douyin_exe(exe):
                if "--type=" not in cmd:
                    hits.insert(0, _norm_file(exe))
                else:
                    hits.append(_norm_file(exe))
        except Exception:
            continue
    return hits


def _scan_shortcuts():
    """扫描桌面 / 开始菜单里的 .lnk（名字含 抖音 / douyin），用 PowerShell 解析目标路径。"""
    dirs = []
    for d in (os.path.join(_desktop_dir(), ""), os.path.join(os.environ.get("PUBLIC") or r"C:\Users\Public", "Desktop"),
              os.path.join(os.environ.get("APPDATA") or "", r"Microsoft\Windows\Start Menu\Programs"),
              os.path.join(os.environ.get("ProgramData") or r"C:\ProgramData", r"Microsoft\Windows\Start Menu\Programs")):
        if d and os.path.isdir(d) and d not in dirs:
            dirs.append(d)
    if not dirs:
        return []
    ps = shutil.which("powershell.exe") or r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    if not os.path.isfile(ps):
        return []
    list_code = ";".join("'" + d.replace("'", "''") + "'" for d in dirs)
    script = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
        "$ws=New-Object -ComObject WScript.Shell;"
        f"$dirs=@({list_code});"
        "foreach($d in $dirs){ if(Test-Path -LiteralPath $d){"
        " Get-ChildItem -LiteralPath $d -Filter *.lnk -Recurse -ErrorAction SilentlyContinue | "
        " Where-Object { $_.Name -match '抖音|douyin' } | ForEach-Object {"
        "  try { $t=$ws.CreateShortcut($_.FullName).TargetPath; if($t){ Write-Output ('LNK:'+$t) } } catch {}"
        " } } }"
    )
    try:
        p = _run_capture([ps, "-NoProfile", "-NonInteractive", "-Command", script],
                         timeout=8, text=True, encoding="utf-8", errors="replace")
        hits = []
        for ln in (p.stdout or "").splitlines():
            if ln.startswith("LNK:"):
                exe = _norm_file(ln[4:].strip())
                if _is_douyin_exe(exe):
                    hits.append(exe)
        return hits
    except Exception:
        return []


def detect_douyin_exe(previous=""):
    """自动寻找抖音客户端 douyin.exe；找不到返回空串。"""
    env = os.environ.get("DY_DOUYIN_EXE")
    if _is_douyin_exe(env):
        return _norm_file(env)
    if _is_douyin_exe(previous):
        return _norm_file(previous)
    for fn in (_scan_running_process, _scan_app_paths, _scan_registry_uninstall, _scan_common_paths):
        try:
            for cand in fn():
                if _is_douyin_exe(cand):
                    return _norm_file(cand)
        except Exception:
            continue
    try:
        for cand in _scan_shortcuts():
            if _is_douyin_exe(cand):
                return _norm_file(cand)
    except Exception:
        pass
    return ""


def ensure_douyin_exe(cfg, save=False):
    """确保 cfg['douyin_exe'] 有效；无效时自动识别并写回内存中的 cfg。返回路径或空串。
    默认不写盘，避免识别/恢复/重启路径产生意外的配置写入副作用；仅在显式传入 save=True 时保存。"""
    exe = cfg.get("douyin_exe") or ""
    if _is_douyin_exe(exe):
        return _norm_file(exe)
    found = detect_douyin_exe(exe)
    if found:
        cfg["douyin_exe"] = found
        if save:
            try:
                save_config(cfg)
            except Exception:
                pass
    return found


# ======================================================================
# 自动识别哔哩哔哩桌面客户端（B站 PC 版，Electron）
# ======================================================================
def _is_bili_exe(p):
    try:
        return bool(p) and os.path.isfile(p) and os.path.basename(p).lower() in BILI_PROC_NAMES
    except Exception:
        return False


def _bili_exe_from_text(s):
    if not s:
        return ""
    s = str(s).strip()
    for pat in (r'"([^"]+?\.exe)"', r'([A-Za-z]:\\[^\r\n"]*?(?:哔哩哔哩|bilibili)\.exe)'):
        m = re.search(pat, s, re.I)
        if m:
            cand = _norm_file(m.group(1))
            if _is_bili_exe(cand):
                return cand
    # DisplayIcon 常是卸载图标 / UninstallString 是卸载程序：取所在目录再找主程序
    raw = s.split(",")[0].strip().strip('"')
    if raw and not raw.lower().endswith(".exe"):
        for rel in ("哔哩哔哩.exe", "bilibili.exe"):
            cand = _norm_file(os.path.join(raw, rel))
            if _is_bili_exe(cand):
                return cand
    if raw.lower().endswith(".exe"):
        folder = os.path.dirname(_norm_file(raw))
        for rel in ("哔哩哔哩.exe", "bilibili.exe"):
            cand = _norm_file(os.path.join(folder, rel))
            if _is_bili_exe(cand):
                return cand
    return ""


def _bili_from_folder(folder):
    folder = (folder or "").strip().strip('"')
    if not folder:
        return ""
    for rel in ("哔哩哔哩.exe", "bilibili.exe", os.path.join("app", "哔哩哔哩.exe"),
                os.path.join("app", "bilibili.exe")):
        cand = _norm_file(os.path.join(folder, rel))
        if _is_bili_exe(cand):
            return cand
    return ""


def _scan_bili_registry():
    hits = []
    views = (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY)
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in views:
            try:
                with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
                                    0, winreg.KEY_READ | view) as root:
                    n = winreg.QueryInfoKey(root)[0]
                    for i in range(n):
                        try:
                            sub = winreg.EnumKey(root, i)
                            with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | view) as k:
                                def qv(name):
                                    try:
                                        return str(winreg.QueryValueEx(k, name)[0])
                                    except Exception:
                                        return ""
                                dn = qv("DisplayName")
                                low = dn.lower()
                                if ("哔哩哔哩" not in dn and "bilibili" not in low) or "卸载" in dn:
                                    continue
                                for val in (qv("DisplayIcon"), qv("InstallLocation"), qv("UninstallString")):
                                    exe = _bili_exe_from_text(val)
                                    if exe:
                                        hits.append(exe)
                                    folder = val.split(",")[0].strip().strip('"')
                                    folder = os.path.dirname(_norm_file(folder)) if folder.lower().endswith(".exe") else _norm_file(folder)
                                    exe2 = _bili_from_folder(folder)
                                    if exe2:
                                        hits.append(exe2)
                                loc = qv("InstallLocation").strip().strip('"')
                                exe3 = _bili_from_folder(loc)
                                if exe3:
                                    hits.append(exe3)
                        except Exception:
                            continue
            except Exception:
                continue
    return hits


def _scan_bili_common_paths():
    hits = []
    env = os.environ
    roots = []
    for base in (env.get("LOCALAPPDATA"), env.get("APPDATA"), env.get("ProgramFiles"),
                 env.get("ProgramFiles(x86)"), env.get("USERPROFILE")):
        if base:
            roots.append(base)
    rels = ("bilibili/哔哩哔哩.exe", "bilibili/bilibili.exe",
            "Bilibili/哔哩哔哩.exe", "Programs/bilibili/哔哩哔哩.exe",
            "Programs/bilibili/bilibili.exe", "Programs/Bilibili/哔哩哔哩.exe",
            "哔哩哔哩/哔哩哔哩.exe")
    for base in roots:
        for rel in rels:
            cand = _norm_file(os.path.join(base, rel))
            if _is_bili_exe(cand):
                hits.append(cand)
    drives = []
    try:
        for part in psutil.disk_partitions(all=False):
            mp = part.mountpoint
            if mp and mp not in drives:
                drives.append(mp)
    except Exception:
        pass
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        mp = letter + ":\\"
        if os.path.isdir(mp) and mp not in drives:
            drives.append(mp)
    for mp in drives:
        for rel in ("Program Files/bilibili/哔哩哔哩.exe", "Program Files (x86)/bilibili/哔哩哔哩.exe",
                    "bilibili/哔哩哔哩.exe", "apps/bilibili/哔哩哔哩.exe",
                    "software/bilibili/哔哩哔哩.exe", "Program Files/Bilibili/哔哩哔哩.exe",
                    "Program Files/bilibili/bilibili.exe"):
            cand = _norm_file(os.path.join(mp, rel))
            if _is_bili_exe(cand):
                hits.append(cand)
    return hits


def _scan_bili_running_process():
    if psutil is None:
        return []
    hits = []
    for p in psutil.process_iter(["pid", "name", "exe", "cmdline"]):
        try:
            name = (p.info.get("name") or "").lower()
            if name not in BILI_PROC_NAMES:
                continue
            exe = p.info.get("exe") or ""
            cmd = " ".join(p.info.get("cmdline") or [])
            if _is_bili_exe(exe):
                if "--type=" not in cmd:
                    hits.insert(0, _norm_file(exe))
                else:
                    hits.append(_norm_file(exe))
        except Exception:
            continue
    return hits


def detect_bili_exe(previous="", use_cache=True):
    env = os.environ.get("DY_BILI_EXE")
    if _is_bili_exe(env):
        return _norm_file(env)
    if _is_bili_exe(previous):
        return _norm_file(previous)
    now = time.time()
    if use_cache and _BILI_DETECT_CACHE.get("exe") and now - float(_BILI_DETECT_CACHE.get("ts") or 0) < 60:
        if _is_bili_exe(_BILI_DETECT_CACHE["exe"]):
            return _BILI_DETECT_CACHE["exe"]
    for fn in (_scan_bili_running_process, _scan_bili_registry, _scan_bili_common_paths):
        try:
            for cand in fn():
                if _is_bili_exe(cand):
                    found = _norm_file(cand)
                    _BILI_DETECT_CACHE.update({"ts": now, "exe": found})
                    return found
        except Exception:
            continue
    _BILI_DETECT_CACHE.update({"ts": now, "exe": ""})
    return ""


def ensure_bili_exe(cfg, save=False):
    """确保 cfg['bili_exe'] 有效；无效时自动识别并写回内存中的 cfg。返回路径或空串。
    默认不写盘，避免识别/恢复/重启路径产生意外的配置写入副作用；仅在显式传入 save=True 时保存。"""
    exe = cfg.get("bili_exe") or ""
    if _is_bili_exe(exe):
        _BILI_DETECT_CACHE.update({"ts": time.time(), "exe": _norm_file(exe)})
        return _norm_file(exe)
    found = detect_bili_exe(exe)
    if found and found != exe:
        cfg["bili_exe"] = found
        if save:
            try:
                save_config(cfg)
            except Exception:
                pass
    return found


def bili_user_data_dir():
    """B站客户端用户数据目录（日志在其 logs/ 下）；可通过环境变量覆盖。"""
    env = (os.environ.get("DY_BILI_USER_DIR") or "").strip()
    if env:
        return _norm_file(env)
    if psutil is not None:
        try:
            for p in psutil.process_iter(["name", "cmdline"]):
                try:
                    if (p.info.get("name") or "").lower() not in BILI_PROC_NAMES:
                        continue
                    cmd = p.info.get("cmdline") or []
                    for i, arg in enumerate(cmd):
                        a = str(arg)
                        if a.startswith("--user-data-dir="):
                            return _norm_file(a.split("=", 1)[1])
                        if a == "--user-data-dir" and i + 1 < len(cmd):
                            return _norm_file(cmd[i + 1])
                except Exception:
                    continue
        except Exception:
            pass
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(base, "bilibili")


def bili_log_paths():
    ud = bili_user_data_dir()
    md = (os.environ.get("DY_BILI_MAIN_LOG") or "").strip() or os.path.join(ud, "logs", "main.log")
    rq = (os.environ.get("DY_BILI_REQ_LOG") or "").strip() or os.path.join(ud, "logs", "request.log")
    return md, rq


def bili_watcher_alive():
    """日志监听线程心跳是否新鲜（worker 每 ~1 秒刷新 capture/bili_watch.hb）。"""
    try:
        if not os.path.isfile(BILI_HB):
            return False
        if time.time() - os.path.getmtime(BILI_HB) > 6.0:
            return False
        with open(BILI_HB, "r", encoding="utf-8", errors="ignore") as f:
            v = float((f.read() or "0").strip() or 0)
        return time.time() - v <= 6.0
    except Exception:
        return False


def get_bili_runtime(cfg):
    exe = cfg.get("bili_exe") if _is_bili_exe(cfg.get("bili_exe") or "") else ""
    if not exe:
        exe = detect_bili_exe("", use_cache=True)
    return {"exe": exe, "installed": bool(exe), "enabled": bool(cfg.get("bili_capture", True)),
            "watching": bool(bili_watcher_alive())}


# ======================================================================
# Windows 系统代理（只做残留清理，绝不开启）
# ======================================================================
def _reg_get(name):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH) as k:
            val, _t = winreg.QueryValueEx(k, name)
            return val
    except Exception:
        return None


def _reg_set(name, value, typ):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, name, 0, typ, value)


def read_system_proxy():
    en = _reg_get("ProxyEnable")
    srv = _reg_get("ProxyServer")
    try:
        en = int(en) if en is not None else 0
    except Exception:
        en = 0
    return en, ("" if srv is None else str(srv))


def original_proxy_server():
    """从旧版备份里取用户原始 ProxyServer；本地地址/空值一律视为没有原始配置。"""
    try:
        with open(PROXY_BACKUP, "r", encoding="utf-8") as f:
            bk = json.load(f)
        srv = str(bk.get("ProxyServer") or "").strip()
        if srv and not _is_local_proxy_server(srv) and "127.0.0.1:8080" not in srv:
            return srv
    except Exception:
        pass
    return ""


def _proxy_url(host, port, scheme="http", auth=""):
    """拼出合法的代理 URL（IPv6 地址自动加方括号，避免 http://::1:12334 这类无效地址）。"""
    h = str(host or "").strip()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if ":" in h:
        h = f"[{h}]"
    prefix = f"{scheme}://{auth}@" if auth else f"{scheme}://"
    return f"{prefix}{h}:{int(port)}"


def _host_port_text(host, port):
    h = str(host or "").strip()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if ":" in h:
        h = f"[{h}]"
    return f"{h}:{int(port)}"


def _proxy_entries_full(srv):
    """解析 ProxyServer 值，保留每一项的原始写法与协议。返回 [{'raw','host','port','local','scheme'}]。

    修复 A2：Windows ProxyServer 形如 ``socks=127.0.0.1:1080;https=...`` 时必须保留
    ``socks5``/``https`` 协议，不能再一律补成 http://（否则会向 SOCKS 端口发 HTTP CONNECT）。
    """
    res = []
    for part in re.split(r"[;\s]+", str(srv or "").strip()):
        raw = part.strip()
        if not raw:
            continue
        val = raw
        scheme = "http"
        if "=" in val and "://" not in val.split("=", 1)[0]:
            key, rest = val.split("=", 1)
            key = key.strip().lower()
            val = rest.strip()
            if key in ("http", "https", "socks", "socks5", "socks5h"):
                scheme = "socks5" if key == "socks" else key
            elif key == "ftp":
                scheme = "ftp"
        elif "://" in val:
            scheme = (val.split("://", 1)[0] or "http").strip().lower()
            if scheme == "socks":
                scheme = "socks5"
        if not val:
            continue
        parsed = val if "://" in val else (scheme + "://" + val)
        try:
            u = urllib.parse.urlparse(parsed)
            if u.hostname and u.port:
                host = str(u.hostname)
                item = {"raw": raw, "host": host, "port": int(u.port), "scheme": scheme,
                        "local": host.lower() in ("127.0.0.1", "localhost", "::1")}
                if not any(e["raw"] == item["raw"] for e in res):
                    res.append(item)
        except Exception:
            continue
    return res


def _proxy_entries(srv):
    """解析 ProxyServer 值（支持 http=127.0.0.1:12334;https=... 或 http://127.0.0.1:12334）。返回 [(host, port)]。"""
    res = []
    for ent in _proxy_entries_full(srv):
        item = (ent["host"], ent["port"])
        if item not in res:
            res.append(item)
    return res


def _first_local_proxy(srv):
    for ent in _proxy_entries_full(srv):
        if str(ent.get("host") or "").lower() in ("127.0.0.1", "localhost", "::1"):
            return str(ent["host"]), int(ent["port"])
    return None


def _first_local_proxy_entry(srv, supported_only=False):
    supported = ("http", "https", "socks5", "socks5h")
    for ent in _proxy_entries_full(srv):
        if supported_only and str(ent.get("scheme") or "http").lower() not in supported:
            continue
        if str(ent.get("host") or "").lower() in ("127.0.0.1", "localhost", "::1"):
            return ent
    return None


def read_system_pac():
    """读取 Windows 系统 PAC 自动配置地址（AutoConfigURL）；非 Windows 或读取失败返回空串。"""
    if os.name != "nt":
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as k:
            val, _typ = winreg.QueryValueEx(k, "AutoConfigURL")
            return str(val or "").strip()[:1024]
    except Exception:
        return ""


def _is_local_proxy_server(srv):
    return _first_local_proxy(srv) is not None


def _port_owned_by_our_mitm(port):
    if psutil is None:
        return False
    try:
        for c in psutil.net_connections(kind="tcp"):
            try:
                if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == int(port) and c.pid:
                    try:
                        cmd = " ".join(psutil.Process(c.pid).cmdline() or []).lower()
                    except Exception:
                        cmd = ""
                    return ("worker_mitm.py" in cmd) or ("mitmdump" in cmd and "capture_addon" in cmd)
            except Exception:
                continue
    except Exception:
        pass
    return False


def _classify_system_proxy(port=None):
    """区分：本软件残留 / 失效本地代理 / 用户正在运行的外部本地代理（Hiddify 等）。"""
    en, srv = read_system_proxy()
    pac_url = read_system_pac()
    info = {
        "enabled": en == 1, "server": srv, "local": None, "live": False,
        "ours": False, "external": False, "owner": "", "upstream_url": "",
        "risky": False, "stale": False, "scheme": "http", "pac_url": pac_url,
    }
    ent = _first_local_proxy_entry(srv, supported_only=True)
    if ent is None:
        return info
    host, p = str(ent["host"]), int(ent["port"])
    scheme = str(ent.get("scheme") or "http").lower()
    if scheme == "socks":
        scheme = "socks5"
    info["scheme"] = scheme
    info["local"] = (host, p)
    live = port_listening(p, PROXY_HOST)
    info["live"] = live
    owner = port_owner(p) if live else ""
    info["owner"] = owner or ""
    ours = live and _port_owned_by_our_mitm(p)
    info["ours"] = ours
    # 关键：Hiddify 等「正在监听的外部本地代理」必须保留，不能当作异常关掉；
    # 但只有系统代理确实启用（ProxyEnable=1）时，才把它算作当前生效的外部网络代理。
    live_external = bool(live and not ours)
    info["external"] = bool(en == 1 and live_external)
    info["stale"] = bool(en == 1 and not live)
    if en == 1:
        info["risky"] = not info["external"]   # 指向我们自己 / 死代理 → 异常；指向运行中的外部代理 → 正常上游
    if info["external"]:
        info["upstream_url"] = _proxy_url(host, p, scheme=scheme)
    return info


def detect_upstream_proxy(port=None):
    """检测可用的外部网络代理（Hiddify / 系统代理 / 进程环境代理）。不会修改任何系统设置。

    修复 C7：
    · 系统代理保留 socks=/https= 协议；PAC（AutoConfigURL）无法自动解析时把状态明确写入
      ``pac_url``/``desc``，避免用户误以为已识别 PAC；
    · 环境变量回退保留协议与账号密码，并允许显式的非回环上游（不再只认 127.0.0.1）；
      回环代理仍要求端口正在监听且不是本软件自己的 mitm 端口。
    """
    info = _classify_system_proxy(port)
    pac_url = str(info.get("pac_url") or "")
    pac_note = ""
    if pac_url:
        pac_note = "；注意：系统启用了 PAC 自动配置（%s），本软件不自动解析 PAC，请手动填写上游代理或关闭 PAC 后使用系统代理" % pac_url
    if info["external"] and info["upstream_url"]:
        owner = info["owner"] or ""
        src = "Hiddify" if "hiddify" in owner.lower() else "系统代理"
        desc = f"{src}（{_host_port_text(info['local'][0], info['local'][1])}）"
        if info.get("scheme") and info.get("scheme") != "http":
            desc += f"[{info.get('scheme')}]"
        return {"url": info["upstream_url"], "source": src,
                "desc": desc + pac_note,
                "stale": False, "raw": info, "pac_url": pac_url}
    # 环境变量兜底（显式设置的环境代理：本地回环需在监听且非本软件端口；远程主机按显式配置信任）
    for var in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy"):
        val = (os.environ.get(var) or "").strip()
        if not val:
            continue
        try:
            raw = val if "://" in val else "http://" + val
            u = urllib.parse.urlparse(raw)
            host = u.hostname or ""
            p = int(u.port or 0)
            scheme = (u.scheme or "http").lower()
            if scheme == "socks":
                scheme = "socks5"
        except Exception:
            continue
        if scheme not in ("http", "https", "socks5", "socks5h") or not host or not p:
            continue
        is_local = host.lower() in ("127.0.0.1", "localhost", "::1")
        if is_local:
            if port is not None and p == int(port):
                continue
            if not port_listening(p, PROXY_HOST) or _port_owned_by_our_mitm(p):
                continue
            owner = port_owner(p) or ""
        else:
            owner = ""
        src = "Hiddify" if "hiddify" in owner.lower() else "环境代理"
        auth = ""
        if u.username is not None:
            auth = urllib.parse.quote(urllib.parse.unquote(u.username), safe="")
            if u.password is not None:
                auth += ":" + urllib.parse.quote(urllib.parse.unquote(u.password), safe="")
        return {"url": _proxy_url(host, p, scheme=scheme, auth=auth), "source": src,
                "desc": f"{src}（{_host_port_text(host, p)}）" + pac_note,
                "stale": False, "raw": info, "pac_url": pac_url}
    if info["stale"]:
        return {"url": "", "source": "", "desc": "系统代理指向未运行的本地代理（不启用上游）" + pac_note,
                "stale": True, "raw": info, "pac_url": pac_url}
    return {"url": "", "source": "", "desc": "未检测到外部网络代理" + pac_note,
            "stale": False, "raw": info, "pac_url": pac_url}


def clean_system_proxy(port=None, log=None):
    """只清理【指向本软件】的本地系统代理残留；绝不碰 Hiddify 等外部代理（无论正在运行还是暂时没监听）。
    支持 http=...;https=... 这种多协议项写法：只移除本软件自己的本地项，保留其它代理项。
    返回 (changed, notes)。
    """
    changed = False
    notes = []
    try:
        port = int(port or 0)
    except Exception:
        port = 0
    try:
        en, srv = read_system_proxy()
        entries = _proxy_entries_full(srv)
        local_entries = [e for e in entries if e["local"]]
        if not local_entries:
            return changed, notes
        # 只清理“确定是本软件”的本地项：
        #   - 正在监听且监听者就是我们的 mitm worker（live + ours）；
        #   - 端口等于本软件当前端口且已没人监听（我们退出后的死端口残留）。
        # 其它任何本地项（Hiddify 等在运行或暂时没监听的端口）一律保留，避免误清用户自己的代理。
        to_remove = []
        for e in local_entries:
            live = port_listening(e["port"], PROXY_HOST)
            ours = live and _port_owned_by_our_mitm(e["port"])
            dead_ours = (not live) and port > 0 and int(e["port"]) == port
            if ours or dead_ours:
                to_remove.append(e)
        if not to_remove:
            return changed, notes
        removed_ports = sorted({int(e["port"]) for e in to_remove})
        remaining = [e for e in entries if e not in to_remove]
        if remaining:
            new_srv = ";".join(e["raw"] for e in remaining)
            if new_srv.strip() != srv.strip():
                _reg_set("ProxyServer", new_srv, winreg.REG_SZ)
                changed = True
                notes.append("已移除本软件自己的本地代理项（端口 %s），保留其它代理设置" %
                             "、".join(str(x) for x in removed_ports))
        else:
            if en == 1:
                _reg_set("ProxyEnable", 0, winreg.REG_DWORD)
                changed = True
                notes.append("系统代理指向本软件服务端口 %s，已关闭（浏览器只使用进程参数，不改系统代理）" %
                             "、".join(str(x) for x in removed_ports))
            orig = original_proxy_server()
            if srv.strip() != orig:
                _reg_set("ProxyServer", orig, winreg.REG_SZ)
                changed = True
                if orig:
                    notes.append("系统代理地址残留 %s 已还原为 %s" % (srv, orig))
                else:
                    notes.append("系统代理地址残留 %s 已清空" % srv)
        if changed:
            try:
                ctypes.windll.wininet.InternetSetOptionW(0, 39, 0, 0)
                ctypes.windll.wininet.InternetSetOptionW(0, 37, 0, 0)
            except Exception:
                pass
    except Exception as e:
        notes.append("清理系统代理时出错：%s" % e)
    return changed, notes


def system_proxy_risky(port=None):
    return bool(_classify_system_proxy(port).get("risky"))


# ======================================================================
# 进程 / 端口探测
# ======================================================================
def port_listening(port, host=PROXY_HOST):
    port = int(port)
    if psutil is not None:
        try:
            for c in psutil.net_connections(kind="tcp"):
                try:
                    if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port:
                        return True
                except Exception:
                    continue
            return False
        except Exception:
            pass
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.3)
    try:
        return s.connect_ex((host, port)) == 0
    finally:
        s.close()


def port_owner(port):
    if psutil is None:
        return ""
    try:
        for c in psutil.net_connections(kind="tcp"):
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == int(port) and c.pid:
                try:
                    return psutil.Process(c.pid).name()
                except Exception:
                    return f"PID {c.pid}"
    except Exception:
        pass
    return ""


def _port_free(port):
    if port_listening(port):
        return False
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((PROXY_HOST, int(port)))
        return True
    except Exception:
        return False
    finally:
        s.close()


def find_available_port(preferred):
    """优先用 preferred；被占用则顺延 +1..+30，最后让系统分配。"""
    try:
        preferred = int(preferred)
    except Exception:
        preferred = 8080
    for p in range(preferred, min(65536, preferred + 31)):
        if _port_free(p):
            return p
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((PROXY_HOST, 0))
        return int(s.getsockname()[1])
    except Exception:
        return preferred
    finally:
        s.close()


def count_estab(port):
    """统计连到本地服务端口的已建立连接数（laddr.port == port）。"""
    if psutil is None:
        return 0
    n = 0
    try:
        for c in psutil.net_connections(kind="tcp"):
            try:
                if (c.status == psutil.CONN_ESTABLISHED and c.laddr
                        and c.laddr.port == int(port)):
                    n += 1
            except Exception:
                continue
    except Exception:
        pass
    return n


def _pid_listening_on(port):
    """返回正在监听指定本地端口的进程 PID（拿不到返回 0）。"""
    if psutil is None:
        return 0
    try:
        for c in psutil.net_connections(kind="tcp"):
            try:
                if (c.status == psutil.CONN_LISTEN and c.laddr
                        and int(c.laddr.port) == int(port) and c.pid):
                    return int(c.pid)
            except Exception:
                continue
    except Exception:
        pass
    return 0


def _our_mitm_pid_on_port(port):
    """若监听该端口的是当前数据目录下本软件的 mitmproxy worker，返回其 PID；否则返回 0。
    必须同时匹配 DATA_DIR（worker 命令行带 confdir），避免 --allow-multi 多开时误杀另一份实例的 worker。
    """
    if psutil is None:
        return 0
    pid = _pid_listening_on(port)
    if not pid:
        return 0
    try:
        cmd = " ".join(psutil.Process(pid).cmdline() or []).lower().replace("/", "\\")
    except Exception:
        cmd = ""
    data_norm = DATA_DIR.lower().replace("/", "\\")
    if data_norm and data_norm not in cmd:
        return 0
    if "worker_mitm.py" in cmd or ("mitmdump" in cmd and "capture_addon" in cmd):
        return pid
    return 0


def _kill_mitm_listener_on_port(port, timeout=3.5):
    """仅结束占用该端口的本软件 worker，绝不碰其他程序的监听端口。"""
    pid = _our_mitm_pid_on_port(port)
    if pid:
        _kill_pids([pid], timeout=timeout)
        return True
    return False


def _stale_mitm_pids(snap, keep_port):
    """复用当前端口服务时，找出属于本软件但监听在其它端口的残留 worker。"""
    items = snap.get("mitm_worker_ports") or []
    if not items:
        return []
    listener = _pid_listening_on(keep_port)
    keep_pid = listener if listener and any(int(x.get("pid") or 0) == listener for x in items) else 0
    stale = []
    for it in items:
        try:
            pid = int(it.get("pid") or 0)
            wport = int(it.get("port") or 0)
        except Exception:
            continue
        if not pid:
            continue
        if wport <= 0:
            # 解析不到端口的 worker 不贸然清理，避免误杀当前正在复用的服务
            continue
        if wport == int(keep_port) and (pid == keep_pid or not keep_pid):
            if not keep_pid:
                keep_pid = pid
            continue
        stale.append(pid)
    return stale


def douyin_capture_enabled(cfg):
    """是否启用抖音客户端自动保存：独立开关打开且已识别到有效抖音程序。"""
    cfg = cfg or {}
    return bool(cfg.get("douyin_capture", True)) and _is_douyin_exe(cfg.get("douyin_exe") or "")


def _douyin_capture_state(cfg):
    """返回抖音当前状态（主进程数、代理数、是否已挂在当前端口）。"""
    try:
        s = snapshot(cfg)
        port = int(cfg.get("port", 8080))
        ports = [int(x) for x in (s.get("douyin_proxy_ports") or [])]
        return {
            "all": int(s.get("douyin_all") or 0),
            "main": int(s.get("douyin_main") or 0),
            "proxied": int(s.get("douyin_proxied") or 0),
            "proxied_on_port": port in ports,
        }
    except Exception:
        return {"all": 0, "main": 0, "proxied": 0, "proxied_on_port": False}


def snapshot(cfg):
    """一次扫描得到进程/端口/浏览器状态。"""
    port = int(cfg.get("port", 8080))
    exe_base = os.path.basename(cfg.get("douyin_exe") or "douyin.exe").lower()
    data_low = DATA_DIR.lower().replace("/", "\\")
    out = {
        "mitm_pids": [], "mitm_worker_ports": [],
        "watchdog_pids": [], "douyin_watcher_pids": [], "browser_worker_pids": [],
        "douyin_all": 0, "douyin_main": 0, "douyin_proxied": 0, "douyin_proxy_ports": [],
        "bili_all": 0, "bili_main": 0,
        "browser_proc_counts": {"edge": 0, "chrome": 0},
        "browser_main_counts": {"edge": 0, "chrome": 0},
        "browser_proxied_counts": {"edge": 0, "chrome": 0},
        "browser_ports": {"edge": [], "chrome": []},
    }
    douyin_main_pids = []
    bili_main_pids = []
    browser_pids = {"edge": [], "chrome": []}
    proc_to_key = {v: k for k, v in BROWSER_PROC.items()}
    try:
        proc_iter = psutil.process_iter(["pid", "name", "cmdline"])
    except Exception:
        proc_iter = []
    for p in proc_iter:
            try:
                info = p.info
                name = (info.get("name") or "").lower()
                cmd = " ".join(info.get("cmdline") or [])
                low = cmd.lower()
                low_norm = low.replace("/", "\\")
            except Exception:
                continue
            if name in ("cmd.exe", "conhost.exe"):
                continue
            if ("worker_mitm.py" in low or ("mitmdump" in low and "capture_addon" in low)) and data_low in low_norm:
                out["mitm_pids"].append(info["pid"])
                # 记下每个 worker 实际监听的端口，复用旧服务时可清理端口不符的残留 worker
                mport = 0
                mm = re.search(r"--listen-port(?:=|\s+)(\d+)", low)
                if mm:
                    try:
                        mport = int(mm.group(1))
                    except Exception:
                        mport = 0
                out["mitm_worker_ports"].append({"pid": info["pid"], "port": mport})
                continue
            if "worker_guard.py" in low and data_low in low_norm:
                # 仅负责“手动打开抖音后自动接管”的守卫不算自动恢复，界面与配置显示要区分开
                if "--no-recover-service" in low:
                    out["douyin_watcher_pids"].append(info["pid"])
                else:
                    out["watchdog_pids"].append(info["pid"])
                continue
            if "browser_worker.py" in low and data_low in low_norm:
                out["browser_worker_pids"].append(info["pid"])
                continue
            if name == exe_base:
                out["douyin_all"] += 1
                if "--type=" not in cmd:
                    out["douyin_main"] += 1
                    try:
                        douyin_main_pids.append(int(info["pid"]))
                    except Exception:
                        pass
                    m = _LOCAL_PROXY_RE.search(cmd)
                    if m:
                        out["douyin_proxied"] += 1
                        try:
                            out["douyin_proxy_ports"].append(int(m.group(1)))
                        except Exception:
                            pass
                continue
            if name in BILI_PROC_NAMES:
                out["bili_all"] += 1
                if "--type=" not in cmd:
                    out["bili_main"] += 1
                    try:
                        bili_main_pids.append(int(info["pid"]))
                    except Exception:
                        pass
                continue
            bkey = proc_to_key.get(name)
            if bkey:
                out["browser_proc_counts"][bkey] += 1
                try:
                    browser_pids[bkey].append(int(info["pid"]))
                except Exception:
                    pass
                # 启动增强/无窗口后台进程（--no-startup-window / --headless）不算用户已打开浏览器
                if ("--type=" not in cmd and "--no-startup-window" not in low
                        and "--headless" not in low):
                    out["browser_main_counts"][bkey] += 1
                    m = _BROWSER_PROXY_RE.search(cmd)
                    if m:
                        out["browser_proxied_counts"][bkey] += 1
                        try:
                            out["browser_ports"][bkey].append(int(m.group(1)))
                        except Exception:
                            pass
    # 与 browser_is_open() 保持同一口径：只有拥有可见顶层窗口的进程才算“用户真的打开了应用”。
    # Edge 启动增强 / Chrome 后台模式 / 客户端最小化到托盘时可能只剩无窗口后台进程，
    # 不能让界面显示“运行中/已连接”，也不能让自动重启误把已关闭的应用弹出来。
    try:
        visible_pids = _visible_window_pids()
    except Exception:
        visible_pids = None

    def _visible_count(pids, has_main=True):
        if not has_main or not pids:
            return 0
        if visible_pids is None:
            return len(pids)
        return sum(1 for pid in set(pids) if pid in visible_pids)

    out["douyin_visible"] = _visible_count(douyin_main_pids, out["douyin_main"] > 0)
    out["bili_visible"] = _visible_count(bili_main_pids, out["bili_main"] > 0)
    out["browser_visible_counts"] = {
        k: _visible_count(browser_pids[k], out["browser_main_counts"][k] > 0)
        for k in ("edge", "chrome")
    }
    listening = port_listening(port)
    pinfo = _classify_system_proxy(port)
    risk = bool(pinfo.get("risky"))
    # 只有“当前端口确实由本软件 worker 监听”才算运行中：
    # 其它端口的残留 worker + 当前端口被外部程序占用时，不能误判成正在运行。
    worker_pids_on_port = [int(it.get("pid") or 0) for it in out["mitm_worker_ports"]
                           if int(it.get("port") or 0) == port and int(it.get("pid") or 0)]
    listener_pid = _pid_listening_on(port) if listening else 0
    if not listening:
        running = False
    elif worker_pids_on_port:
        running = (not listener_pid) or (listener_pid in worker_pids_on_port)
    elif listener_pid:
        running = _our_mitm_pid_on_port(port) == listener_pid
    else:
        running = False
    browser_proxied_total = sum(out["browser_proxied_counts"].values())
    if running:
        state = "on"
    elif out["douyin_proxied"] or browser_proxied_total or risk:
        state = "abnormal"
    else:
        state = "off"
    try:
        installed = detect_browsers()
    except Exception:
        installed = {}
    if not isinstance(installed, dict):
        installed = {}
    browsers_ui = {}
    for key, name in BROWSER_NAMES.items():
        prox_ports = out["browser_ports"][key]
        browsers_ui[key] = {
            "key": key, "name": name, "exe": installed.get(key, ""),
            "installed": bool(installed.get(key)),
            "running": out["browser_visible_counts"][key] > 0,
            "has_background": (out["browser_main_counts"][key] > 0
                               and out["browser_visible_counts"][key] <= 0),
            "proxied": bool(prox_ports),
            "proxied_on_port": int(port) in prox_ports,
            "proxy_ports": prox_ports,
        }
    try:
        bili_info = get_bili_runtime(cfg)
    except Exception:
        bili_info = {}
    if not isinstance(bili_info, dict):
        bili_info = {}
    bili_info["running"] = out["bili_visible"] > 0
    bili_info["has_background"] = out["bili_main"] > 0 and out["bili_visible"] <= 0
    bili_info["watching"] = bool(bili_info.get("watching") and out["browser_worker_pids"])
    _pmode = _norm_proxy_mode(cfg.get("proxy_mode", "smart"))
    upstream = _upstream_from_info(pinfo)
    if _pmode == "direct":
        upstream = {"url": "", "source": "", "desc": "仅直连模式（不使用外部网络代理）",
                    "stale": False, "direct": True}
    out.update({
        "state": state, "running": running, "listening": listening, "port": port,
        "conns": count_estab(port) if listening else 0,
        "watchdog": bool(out["watchdog_pids"]),
        "douyin_watcher": bool(out["douyin_watcher_pids"]),
        "browser_worker": bool(out["browser_worker_pids"]),
        "proxy_enable": 1 if pinfo.get("enabled") else 0, "proxy_server": pinfo.get("server") or "",
        "proxy_risky": risk,
        "proxy_external": bool(pinfo.get("external")),
        "proxy_owner": pinfo.get("owner") or "",
        "proxy_mode": _pmode,
        "upstream": upstream,
        "browser_proxied": browser_proxied_total,
        "browsers": browsers_ui,
        "browser_main_total": sum(out["browser_main_counts"].values()),
        "browser_visible_total": sum(out["browser_visible_counts"].values()),
        "douyin_visible": out["douyin_visible"],
        "bili_visible": out["bili_visible"],
        "bili": bili_info,
        "bili_running": out["bili_visible"] > 0,
        "bili_watching": bili_info["watching"],
    })
    return out


def _upstream_from_info(info):
    if info.get("external") and info.get("upstream_url"):
        owner = info.get("owner") or ""
        src = "Hiddify" if "hiddify" in owner.lower() else "系统代理"
        return {"url": info["upstream_url"], "source": src,
                "desc": f"{src}（{_host_port_text(info['local'][0], info['local'][1])}）",
                "stale": False}
    if info.get("stale"):
        return {"url": "", "source": "", "desc": "系统代理指向未运行的本地代理（不启用上游）", "stale": True}
    return {"url": "", "source": "", "desc": "未检测到外部网络代理", "stale": False}


def _norm_upstream_url(value):
    return str(value or "").strip().rstrip("/")


def _save_upstream_fallback(desired, chosen):
    try:
        os.makedirs(CAPTURE_ROOT, exist_ok=True)
        tmp = UPSTREAM_FALLBACK + ".tmp.%d" % os.getpid()
        # v5.0.3：不把带认证代理的密码明文落入 fallback 文件，只留脱敏地址 + 指纹
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({
                "desired": _redact_proxy_url(desired),
                "chosen": _redact_proxy_url(chosen),
                "desired_hash": _proxy_url_hash(desired),
                "chosen_hash": _proxy_url_hash(chosen),
            }, f)
        os.replace(tmp, UPSTREAM_FALLBACK)
    except Exception:
        pass


# Made by Glum Ghost (666906) · GitHub: https://github.com/666906 · Follow for updates
def _read_upstream_fallback():
    try:
        with open(UPSTREAM_FALLBACK, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            raw_des = str(d.get("desired") or "").strip()
            raw_cho = str(d.get("chosen") or "").strip()
            dh = str(d.get("desired_hash") or "")
            ch = str(d.get("chosen_hash") or "")
            # 兼容旧版明文文件并顺带脱敏迁移（旧版可能把带账号密码的上游直接写进文件）
            if raw_des and not dh:
                dh = _proxy_url_hash(raw_des)
            if raw_cho and not ch:
                ch = _proxy_url_hash(raw_cho)
            if "@" in raw_des or "@" in raw_cho or (raw_des and not d.get("desired_hash")):
                try:
                    _save_upstream_fallback(raw_des, raw_cho)
                except Exception:
                    pass
            return {"desired": _norm_upstream_url(_redact_proxy_url(raw_des)),
                    "chosen": _norm_upstream_url(_redact_proxy_url(raw_cho)),
                    "desired_hash": dh,
                    "chosen_hash": ch}
    except Exception:
        pass
    return None


def clear_upstream_fallback():
    try:
        if os.path.isfile(UPSTREAM_FALLBACK):
            os.remove(UPSTREAM_FALLBACK)
    except Exception:
        pass


def _upstream_from_mitm_cmd(cmd):
    """从 mitmproxy 命令行参数解析 --mode upstream:... 的上游地址；直连返回空串。"""
    tokens = [str(x) for x in (cmd or [])]
    for i, tok in enumerate(tokens):
        if tok.startswith("upstream:"):
            return _norm_upstream_url(tok[len("upstream:"):])
        if tok == "--mode" and i + 1 < len(tokens):
            nxt = tokens[i + 1]
            if nxt.startswith("upstream:"):
                return _norm_upstream_url(nxt[len("upstream:"):])
    return ""


def _read_mitm_route(pid=None):
    """读取 worker_mitm 写出的实际选路状态；PID/端口不匹配时返回 None（忽略残留文件）。"""
    try:
        with open(MITM_ROUTE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return None
        if pid is not None and int(data.get("pid") or 0) != int(pid):
            return None
        # 兼容旧版明文路由文件：顺手脱敏迁移，避免代理账号密码继续留在 capture/mitm_route.json
        up_raw = str(data.get("upstream") or "")
        if up_raw and "@" in up_raw:
            data = dict(data)
            data["upstream_hash"] = _proxy_url_hash(up_raw)
            data["upstream"] = _redact_proxy_url(up_raw)
            try:
                tmp = "%s.tmp.%d" % (MITM_ROUTE, os.getpid())
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)
                os.replace(tmp, MITM_ROUTE)
            except Exception:
                pass
        return data
    except Exception:
        return None


def active_mitm_state(port):
    """返回当前监听端口的保存服务实际选路状态 {upstream, mode, router_port}；无法判断返回 None。

    v5.0.3：路由文件缺失/损坏时不再把智能分流的内部 router 误判为外部 upstream；
    若同一进程同时监听 mitm 端口和 upstream 指向的回环端口，识别为内置分流器。
    """
    if psutil is None:
        return None
    try:
        port = int(port)
        pid = 0
        conns = []
        try:
            conns = list(psutil.net_connections(kind="tcp") or [])
        except Exception:
            conns = []
        for c in conns:
            if c.status == psutil.CONN_LISTEN and c.laddr and int(c.laddr.port) == port and c.pid:
                pid = int(c.pid)
                break
        if not pid:
            return None
        p = psutil.Process(pid)
        cmd = p.cmdline() or []
        low = " ".join(cmd).lower()
        if "worker_mitm.py" not in low and "mitmdump" not in low:
            return None
        route = _read_mitm_route(pid)
        if route:
            rport = 0
            try:
                rport = int(route.get("port") or 0)
            except Exception:
                rport = 0
            if not rport or rport == port:
                mode = str(route.get("mode") or "")
                if mode in _proxy_policy.PROXY_MODES:
                    return {
                        "upstream": _norm_upstream_url(route.get("upstream")),
                        "mode": mode,
                        "router_port": int(route.get("router_port") or 0),
                        "upstream_hash": str(route.get("upstream_hash") or ""),
                    }
        upstream = _upstream_from_mitm_cmd(cmd)
        if upstream:
            # 兼容无路由文件的旧版本：若 upstream 指回本进程自己监听的另一个回环端口，
            # 说明这是 worker_mitm 内置分流器，而不是用户外部代理，不能当成 upstream 模式。
            internal_router = False
            try:
                u = urllib.parse.urlsplit(upstream if "://" in upstream else "http://" + upstream)
                uhost = (u.hostname or "").lower()
                uport = int(u.port or 0)
                if uhost in ("127.0.0.1", "localhost", "::1") and uport and uport != port:
                    for c in conns:
                        if (c.status == psutil.CONN_LISTEN and c.laddr
                                and int(c.laddr.port) == uport and c.pid
                                and int(c.pid) == pid):
                            internal_router = True
                            break
                if internal_router:
                    return {"upstream": "", "mode": "smart", "router_port": uport,
                            "upstream_unknown": True}
            except Exception:
                pass
            return {
                "upstream": upstream,
                "mode": "upstream",
                "router_port": 0,
            }
        return {
            "upstream": "",
            "mode": "",
            "router_port": 0,
        }
    except Exception:
        return None


def active_mitm_upstream(port):
    """返回当前监听端口的视频保存服务实际使用的上游代理 URL（直连为空串）；无法判断时返回 None。"""
    st = active_mitm_state(port)
    if st is None:
        return None
    shown = _norm_upstream_url(st.get("upstream"))
    up_hash = str(st.get("upstream_hash") or "")
    if not up_hash:
        return shown
    # 路由文件只保存脱敏地址 + 指纹：用当前检测到的完整地址比对指纹，匹配时恢复带凭据的地址
    try:
        det = _norm_upstream_url(detect_upstream_proxy(port).get("url"))
        if det and _proxy_url_hash(det) == up_hash:
            return det
    except Exception:
        pass
    fb = _read_upstream_fallback()
    if fb:
        if fb.get("chosen_hash") == up_hash and fb.get("chosen") and "@" in fb.get("chosen", ""):
            return _norm_upstream_url(fb.get("chosen"))
        if fb.get("desired_hash") == up_hash and fb.get("desired") and "@" in fb.get("desired", ""):
            return _norm_upstream_url(fb.get("desired"))
    return shown


def _desired_upstream_url(cfg, port=None):
    """按当前代理模式计算期望上游：仅直连模式始终为空，其余模式使用检测到的外部代理。"""
    if _norm_proxy_mode((cfg or {}).get("proxy_mode", "smart")) == "direct":
        return ""
    return _norm_upstream_url(detect_upstream_proxy(port).get("url"))


def worker_upstream_now(port):
    """返回与当前正在监听的视频保存服务实际一致的上游信息（给下载 worker 用）；无法判断时退回系统检测。"""
    actual = active_mitm_upstream(port)
    if actual is not None:
        actual = _norm_upstream_url(actual)
        if actual:
            return {"url": actual, "source": "当前保存服务",
                    "desc": "当前保存服务正在使用的上游代理", "stale": False, "raw": {}}
        return {"url": "", "source": "", "desc": "当前保存服务直连", "stale": False, "raw": {}}
    return detect_upstream_proxy(port)


def upstream_needs_refresh(cfg, snap=None):
    """判断正在运行的视频保存服务是否需要按当前系统代理状态切换上游。"""
    try:
        port = int(cfg.get("port", 8080))
        if snap is None:
            snap = snapshot(cfg)
        if not snap.get("running"):
            return False
        state = active_mitm_state(port)
        if state is None:
            # 拿不到实际选路状态时按“需要刷新”处理（fail-safe），避免换了模式却继续跑旧路径
            return True
        if state.get("upstream_unknown"):
            # 旧版无路由文件且内置分流器真实上游不可见：刷新一次让新版本写入准确状态
            return True
        actual_mode = str(state.get("mode") or "")
        desired_mode = _norm_proxy_mode(cfg.get("proxy_mode", "smart"))
        if actual_mode != desired_mode:
            return True
        actual = _norm_upstream_url(state.get("upstream"))
        actual_hash = str(state.get("upstream_hash") or "")
        desired = _desired_upstream_url(cfg, port)
        fb = _read_upstream_fallback()
        # 代理彻底关闭后清掉旧的降级标记：下次重新打开同一代理时允许重新尝试，而不是一直卡在直连
        if fb and (fb.get("desired") or fb.get("desired_hash")) and not desired:
            clear_upstream_fallback()
            fb = None
        # v5.0.2：「全部走上游」模式没有可用上游时不允许沿用旧的“回退直连”豁免
        if desired_mode == "upstream" and not desired:
            return True
        if _proxy_url_same(actual, actual_hash, desired):
            return False
        # 回退直连只允许用于智能分流：smart 节点不可用时降级直连并记住该状态，避免反复重启
        if desired_mode == "smart" and fb:
            fb_desired_ok = ((fb.get("desired_hash") and fb.get("desired_hash") == _proxy_url_hash(desired))
                             or (not fb.get("desired_hash") and _norm_upstream_url(fb.get("desired")) == desired))
            fb_chosen_ok = ((fb.get("chosen_hash") and fb.get("chosen_hash") == actual_hash)
                            or (not fb.get("chosen_hash") and _norm_upstream_url(fb.get("chosen")) == actual))
            if fb_desired_ok and fb_chosen_ok:
                return False
        return True
    except Exception:
        # 状态探测异常时同样按需要刷新处理，不能在“不知道当前模式”时假装正常
        return True


def refresh_capture_upstream(cfg, log=None):
    """在视频保存服务运行中检测到系统代理变化（如刚打开/关闭代理）时，自动重启保存服务与下载 worker 切换上游。
    浏览器和抖音仍指向同一个本地端口，不需要重启，不会关闭它们的窗口；返回 (ok, message)。"""
    log = log or (lambda s: None)
    try:
        port = int(cfg.get("port", 8080))
    except Exception:
        return False, "端口配置无效"
    snap = snapshot(cfg)
    if not snap.get("running"):
        return True, ""
    state = active_mitm_state(port)
    if state is None:
        # 读不到选路状态时不能静默认为“无需切换”；按当前配置重建，避免模式已改却仍跑旧路径
        log("无法读取当前保存服务的选路状态，按当前设置重建网络路径…")
        state = {"upstream": "", "mode": "", "router_port": 0, "state_unknown": True}
    actual_mode = str(state.get("mode") or "")
    desired_mode = _norm_proxy_mode(cfg.get("proxy_mode", "smart"))
    actual = _norm_upstream_url(state.get("upstream"))
    actual_hash = str(state.get("upstream_hash") or "")
    desired = _desired_upstream_url(cfg, port)
    if (not state.get("state_unknown") and not state.get("upstream_unknown")
            and actual_mode == desired_mode
            and _proxy_url_same(actual, actual_hash, desired)
            and not (desired_mode == "upstream" and not desired)):
        return True, ""
    log("检测到网络代理状态变化，正在自动切换保存服务的网络路径…")
    if snap.get("browser_worker_pids"):
        log("正在重启网页保存任务；正在下载/录制的任务会中断并自动重新排队，未完成的临时文件会自动清理")
    # 先停掉自动恢复与下载 worker，避免切换期间被误判为服务异常；浏览器和抖音保持运行
    for key, to in (("watchdog_pids", 3.0), ("douyin_watcher_pids", 3.0), ("browser_worker_pids", 3.0)):
        pids = snap.get(key) or []
        if pids:
            _kill_pids(pids, timeout=to)
    _clear_bili_hb()
    if snap.get("mitm_pids"):
        _kill_pids(snap["mitm_pids"], timeout=4.5)
    t0 = time.time()
    while port_listening(port) and time.time() - t0 < 4.5:
        if _kill_mitm_listener_on_port(port, timeout=2.0):
            time.sleep(0.25)
            continue
        time.sleep(0.2)
    if port_listening(port):
        # 旧服务已经停掉、新服务还没起来：继续让浏览器/抖音指向这个端口会把网络弄断，必须先恢复直连
        try:
            _cleanup_proxy(cfg, log)
        except Exception:
            pass
        return False, f"切换网络路径失败：端口 {port} 仍被占用；已停止保存服务并恢复普通联网"
    candidates = []
    last_err = ""
    if desired_mode == "upstream":
        # 全部走上游：只允许选当前期望的上游；没有可用上游或该上游不可用时停机恢复普通联网，绝不降级直连
        if desired:
            candidates = [desired]
        else:
            last_err = ("当前为「全部走上游」模式，但没有检测到可用的上游网络代理"
                        "（Hiddify/系统代理未开启或端口不可用）")
            log("⚠ " + last_err)
    else:
        # 智能分流/仅直连：仍允许尝试旧上游或回退直连（与旧版行为一致）
        for u in (desired, actual, ""):
            nu = _norm_upstream_url(u)
            if nu not in candidates:
                candidates.append(nu)
    chosen = None
    for up in candidates:
        ok_m, err_m, proc_m = _launch_mitm_worker(cfg, up, log)
        if not ok_m:
            last_err = err_m
            continue
        ok_t, tmsg = _check_capture_proxy_health(port, desired_mode, up, timeout=12)
        log(tmsg)
        if ok_t:
            chosen = up
            break
        last_err = f"视频保存服务自检没通过（{tmsg}）"
        pids = []
        if proc_m is not None and getattr(proc_m, "pid", None):
            pids.append(proc_m.pid)
        try:
            for x in (snapshot(cfg).get("mitm_pids") or []):
                if x not in pids:
                    pids.append(x)
        except Exception:
            pass
        _kill_pids(pids, timeout=3.5)
        t1 = time.time()
        while port_listening(port) and time.time() - t1 < 3.2:
            time.sleep(0.2)
    if chosen is None:
        try:
            _cleanup_proxy(cfg, log)
        except Exception:
            pass
        return False, (last_err or "切换网络路径失败") + "；已停止保存服务并恢复普通联网"
    if chosen == desired:
        clear_upstream_fallback()
    else:
        _save_upstream_fallback(desired, chosen)
    ok_cert, cmsg = ensure_ca_trusted(log)
    if not ok_cert:
        try:
            _cleanup_proxy(cfg, log)
        except Exception:
            pass
        return False, cmsg + "，已停止保存服务并恢复普通联网"
    upstream = detect_upstream_proxy(port)
    if _norm_upstream_url(upstream.get("url")) != chosen:
        # 选中的是旧代理或回退直连（或系统代理接口还没刷新），以实际选中的路径为准传给下载 worker
        upstream = {"url": chosen, "source": "", "desc": "", "stale": False}
    has_bili = bool(cfg.get("bili_capture", True)) and _is_bili_exe(cfg.get("bili_exe") or "")
    browser_setting_on = bool(cfg.get("browser_capture", True))
    need_worker = bool(snap.get("browser_worker_pids")) or browser_setting_on or has_bili
    if need_worker:
        ok_w, wmsg = start_browser_worker(cfg, upstream, log)
        if not ok_w:
            log("⚠ " + wmsg)
            ok_w, wmsg = start_browser_worker(cfg, upstream, log)
        if not ok_w:
            try:
                _cleanup_proxy(cfg, log)
            except Exception:
                pass
            return False, "切换网络路径后视频保存任务没有启动：" + wmsg + "；已恢复普通联网"
        if has_bili:
            ok_b, bmsg = ensure_bili_watcher(cfg, upstream, log)
            if not ok_b:
                log("⚠ " + bmsg)
    _ensure_aux(cfg, log)
    if desired_mode == "direct":
        return True, "已切换为「仅直连」模式（所有请求直连），请刷新当前网页继续播放"
    if desired and not chosen:
        return True, "检测到外部网络代理不可用，已切回直连保存（国内站点可继续使用；海外站点暂不可用），请刷新当前网页"
    if not desired and not chosen:
        return True, "检测到外部网络代理已关闭，已切回直连保存，请刷新当前网页"
    if chosen != desired:
        return True, "新网络代理不可用，已保留原网络路径并恢复自动保存，请刷新当前网页"
    return True, "已检测到网络代理变化并自动切换完成，请刷新当前网页继续播放"


def get_status(cfg):
    return snapshot(cfg)


def _kill_pids(pids, timeout=5.0):
    """结束给定进程及其全部子进程（避免 worker 被杀后 yt-dlp/ffmpeg 残留）。"""
    if psutil is None:
        return
    by_pid = {}
    for pid in pids:
        try:
            p = psutil.Process(pid)
            by_pid[p.pid] = p
            for ch in p.children(recursive=True):
                by_pid[ch.pid] = ch
        except Exception:
            pass
    procs = list(by_pid.values())
    if not procs:
        return
    for p in procs:
        try:
            p.terminate()
        except Exception:
            pass
    t0 = time.time()
    while time.time() - t0 < timeout:
        alive = False
        for p in procs:
            try:
                if p.is_running() and p.status() != psutil.STATUS_ZOMBIE:
                    alive = True
                    break
            except Exception:
                pass
        if not alive:
            break
        time.sleep(0.15)
    for p in procs:
        try:
            if p.is_running():
                p.kill()
        except Exception:
            pass
    # 再等极短时间确保子进程真正退出
    time.sleep(0.15)


def kill_aux(include_watchdog=True, include_browser_worker=False, cfg=None):
    if psutil is None:
        return
    snap = _snapshot_for_cleanup(cfg or load_config())
    if include_watchdog and snap.get("watchdog_pids"):
        _kill_pids(snap["watchdog_pids"], timeout=3.0)
    if include_watchdog and snap.get("douyin_watcher_pids"):
        _kill_pids(snap["douyin_watcher_pids"], timeout=3.0)
    if include_browser_worker and snap.get("browser_worker_pids"):
        _kill_pids(snap["browser_worker_pids"], timeout=3.0)


def kill_browser_worker():
    if psutil is None:
        return
    snap = _snapshot_for_cleanup(load_config())
    if snap.get("browser_worker_pids"):
        _kill_pids(snap["browser_worker_pids"], timeout=4.0)


def kill_mitm():
    if psutil is None:
        return
    snap = _snapshot_for_cleanup(load_config())
    if snap.get("mitm_pids"):
        _kill_pids(snap["mitm_pids"], timeout=4.0)


def get_douyin_procs(cfg):
    if psutil is None:
        return []
    base = os.path.basename(cfg.get("douyin_exe") or "douyin.exe").lower()
    res = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            if (p.info.get("name") or "").lower() == base:
                res.append(p)
        except Exception:
            pass
    return res


def get_douyin_proxied_procs(cfg):
    if psutil is None:
        return []
    base = os.path.basename(cfg.get("douyin_exe") or "douyin.exe").lower()
    res = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            info = p.info
            if (info.get("name") or "").lower() != base:
                continue
            cmd = " ".join(info.get("cmdline") or [])
            if "--type=" in cmd:
                continue
            if _LOCAL_PROXY_RE.search(cmd):
                res.append(p)
        except Exception:
            pass
    return res


def douyin_proxied_on_port(cfg):
    port = int(cfg.get("port", 8080))
    for p in get_douyin_proxied_procs(cfg):
        try:
            m = _LOCAL_PROXY_RE.search(" ".join(p.cmdline() or []))
            if m and int(m.group(1)) == port:
                return True
        except Exception:
            continue
    return False


def _wait_no_douyin(cfg, timeout=8.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not get_douyin_procs(cfg):
            return True
        time.sleep(0.2)
    return not get_douyin_procs(cfg)


def restart_douyin(cfg, with_proxy, log=None, launch_if_missing=True):
    """结束全部抖音进程，再以普通 / 自动保存模式启动。
    launch_if_missing=False 时只重启已经在运行的抖音（自动重启模式不主动弹出未打开的抖音）。"""
    log = log or (lambda s: None)
    exe = cfg.get("douyin_exe") or ""
    if not os.path.isfile(exe):
        return False, f"找不到抖音程序：{exe}"
    procs = get_douyin_procs(cfg)
    if not procs and not launch_if_missing:
        return True, "抖音当前未运行，未自动启动"
    if procs and not launch_if_missing and not _procs_have_visible_window(procs):
        # 仅托盘/后台驻留时不能为了接管而弹出窗口；清理后台进程，等用户自己打开新窗口再接管。
        log(f"检测到抖音仅有后台/托盘进程（{len(procs)} 个），正在清理，不自动弹出窗口…")
        _kill_pids([p.pid for p in procs], timeout=6.0)
        if not _wait_no_douyin(cfg, 6.0):
            return False, "抖音后台进程没有完全关闭，请手动关闭抖音后重试。"
        return True, "抖音当前未打开窗口，已清理后台进程，未自动弹出"
    if procs:
        log(f"正在关闭抖音（{len(procs)} 个进程）…")
        _kill_pids([p.pid for p in procs], timeout=6.0)
        if not _wait_no_douyin(cfg, 6.0):
            return False, "抖音没有完全关闭，请手动关闭抖音后重试。"
    time.sleep(0.8)
    port = int(cfg.get("port", 8080))
    args = [f"--proxy-server=http://{PROXY_HOST}:{port}"] if with_proxy else []
    try:
        os.makedirs(LOGS_DIR, exist_ok=True)
    except Exception:
        pass

    _allow_shutdown = not with_proxy
    def launch(redirect):
        if redirect:
            with open(DOUYIN_LAUNCH_LOG, "ab") as f:
                _spawn_process([exe] + args, allow_shutdown=_allow_shutdown, stdout=f, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                               close_fds=True)
        else:
            _spawn_process([exe] + args, allow_shutdown=_allow_shutdown, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=CREATE_NO_WINDOW, close_fds=True)

    def launch_plain_as_fallback():
        # 退出清理已开始：代理模式不允许再启动，但已关闭的抖音要用普通模式重新打开，避免停在关闭状态
        _spawn_process([exe], allow_shutdown=True, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=CREATE_NO_WINDOW, close_fds=True)

    try:
        launch(True)
    except Exception as e:
        if with_proxy and shutdown_requested():
            try:
                launch_plain_as_fallback()
            except Exception as e3:
                return False, f"启动抖音失败：{e3}"
            time.sleep(1.0)
            log("软件正在退出：已把抖音恢复为普通模式启动")
            return False, "软件正在退出，抖音已恢复普通模式启动"
        log(f"启动抖音失败：{e}，重试直接启动…")
        try:
            launch(False)
        except Exception as e2:
            return False, f"启动抖音失败：{e2}"
    time.sleep(1.5)
    if snapshot(cfg)["douyin_main"] == 0:
        try:
            launch(False)
        except Exception as e:
            return False, f"启动抖音失败：{e}"
        time.sleep(1.5)
        if snapshot(cfg)["douyin_main"] == 0:
            return False, "抖音没有成功启动，请手动打开一次抖音确认程序可用。"
    mode = "自动保存模式" if with_proxy else "普通模式"
    log(f"抖音已以{mode}启动")
    return True, f"抖音已以{mode}启动"


def close_douyin(cfg, log=None):
    """结束全部抖音进程（关闭软件退出时用：直接关闭，不再以普通模式重新打开）。返回 (ok, message)。"""
    log = log or (lambda s: None)
    procs = get_douyin_procs(cfg)
    if not procs:
        return True, "抖音当前未运行"
    log(f"正在关闭抖音（{len(procs)} 个进程）…")
    _kill_pids([p.pid for p in procs], timeout=6.0)
    if not _wait_no_douyin(cfg, 6.0):
        return False, "抖音没有完全关闭，请手动关闭抖音。"
    log("抖音已关闭")
    return True, "抖音已关闭"


def get_bili_procs(cfg=None):
    """返回当前所有哔哩哔哩客户端进程（含 Electron 子进程）。"""
    if psutil is None:
        return []
    res = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            if (p.info.get("name") or "").lower() in BILI_PROC_NAMES:
                res.append(p)
        except Exception:
            pass
    return res


def _wait_no_bili(timeout=8.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not get_bili_procs():
            return True
        time.sleep(0.2)
    return not get_bili_procs()


def restart_bili_client(cfg, log=None, exe=None, launch_if_missing=True):
    """关闭并重新打开哔哩哔哩电脑客户端（保持普通联网；保存靠日志监听，不需要代理）。
    launch_if_missing=False 时只处理当前有可见窗口的客户端，绝不拉起未打开/仅后台驻留的客户端。"""
    log = log or (lambda s: None)
    exe = exe or cfg.get("bili_exe") or ""
    if not _is_bili_exe(exe):
        exe = ensure_bili_exe(cfg) or exe
    if not _is_bili_exe(exe):
        return False, f"找不到哔哩哔哩客户端：{exe or '未识别'}"
    procs = get_bili_procs(cfg)
    if not procs and not launch_if_missing:
        return True, "哔哩哔哩客户端当前未运行，未自动启动"
    if procs and not launch_if_missing and not _procs_have_visible_window(procs):
        log(f"检测到哔哩哔哩客户端仅有后台进程（{len(procs)} 个），正在清理，不自动弹出窗口…")
        _kill_pids([p.pid for p in procs], timeout=6.0)
        if not _wait_no_bili(6.0):
            return False, "哔哩哔哩客户端后台进程没有完全关闭，请手动关闭后重试。"
        return True, "哔哩哔哩客户端当前未打开窗口，已清理后台进程，未自动弹出"
    if procs:
        log(f"正在关闭哔哩哔哩客户端（{len(procs)} 个进程）…")
        _kill_pids([p.pid for p in procs], timeout=6.0)
        if not _wait_no_bili(6.0):
            return False, "哔哩哔哩客户端没有完全关闭，请手动关闭后重试。"
    time.sleep(0.8)
    log("正在重新打开哔哩哔哩客户端（保持普通联网，继续监听日志）…")
    try:
        _spawn_process([exe], allow_shutdown=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                       close_fds=True, cwd=os.path.dirname(exe) or None)
    except Exception as e:
        return False, f"启动哔哩哔哩客户端失败：{e}"
    t0 = time.time()
    ok = False
    while time.time() - t0 < 12.0:
        time.sleep(0.35)
        try:
            if snapshot(cfg).get("bili_main", 0) > 0:
                ok = True
                break
        except Exception:
            continue
    if ok:
        log("哔哩哔哩客户端已重新启动（保持普通联网，日志监听会继续保存视频）")
        return True, "哔哩哔哩客户端已重新启动（普通模式）"
    return False, "哔哩哔哩客户端没有成功启动，请手动打开一次确认程序可用。"


# ======================================================================
# Edge / Chrome 浏览器控制（只给浏览器进程加 --proxy-server，不改系统代理）
# ======================================================================
def detect_browser_exe(key):
    key = (key or "").lower()
    env_p = (os.environ.get(f"DY_{key.upper()}_EXE") or "").strip()
    cands = []
    if env_p:
        cands.append(env_p)
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", "")
    if key == "edge":
        cands += [
            os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(local, "Microsoft", "Edge", "Application", "msedge.exe"),
        ]
    elif key == "chrome":
        cands += [
            os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(local, "Google", "Chrome", "Application", "chrome.exe"),
        ]
    for p in cands:
        try:
            if p and os.path.isfile(p):
                return os.path.abspath(p)
        except Exception:
            pass
    exe_name = BROWSER_PROC.get(key)
    if exe_name:
        # 注册表 App Paths
        try:
            for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                for sub in (rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}",):
                    try:
                        with winreg.OpenKey(root, sub) as k:
                            val, _t = winreg.QueryValueEx(k, "")
                            if val and os.path.isfile(val):
                                return os.path.abspath(val)
                    except Exception:
                        pass
        except Exception:
            pass
        w = shutil.which(exe_name)
        if w:
            return os.path.abspath(w)
    return ""


def detect_browsers():
    return {"edge": detect_browser_exe("edge"), "chrome": detect_browser_exe("chrome")}


def _visible_window_pids():
    """返回当前桌面会话中拥有可见顶层窗口的 PID 集合；无法枚举时返回 None。
    用于区分“用户真的打开了浏览器窗口”和 Edge 启动增强/Chrome 后台模式等无窗口残留进程。"""
    if os.name != "nt":
        return None
    try:
        user32 = ctypes.windll.user32
        try:
            dwmapi = ctypes.windll.dwmapi
        except Exception:
            dwmapi = None
        pids = set()
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, _wt.HWND, _wt.LPARAM)

        def _cb(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                if dwmapi is not None:
                    cloaked = ctypes.c_int(0)
                    try:
                        if (dwmapi.DwmGetWindowAttribute(_wt.HWND(hwnd), 14, ctypes.byref(cloaked),
                                                         ctypes.sizeof(cloaked)) == 0
                                and cloaked.value):
                            return True
                    except Exception:
                        pass
                title_len = int(user32.GetWindowTextLengthW(hwnd) or 0)
                cls_buf = ctypes.create_unicode_buffer(128)
                try:
                    user32.GetClassNameW(hwnd, cls_buf, 128)
                except Exception:
                    pass
                if title_len <= 0 and "Chrome_WidgetWin" not in cls_buf.value:
                    return True
                pid = _wt.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value:
                    pids.add(int(pid.value))
            except Exception:
                pass
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return pids
    except Exception:
        return None


def _visible_hwnds_for_pids(pids):
    """返回当前桌面上属于给定 PID 集合的可见顶层窗口句柄（用于 WM_CLOSE 正常关闭）。"""
    if os.name != "nt" or not pids:
        return []
    try:
        import ctypes
        import ctypes.wintypes as _wt
        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, _wt.HWND, _wt.LPARAM)
        out = []

        def _cb(hwnd, lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                pid = _wt.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if int(pid.value) in pids:
                    r = _wt.RECT()
                    user32.GetWindowRect(hwnd, ctypes.byref(r))
                    if r.right > r.left and r.bottom > r.top:
                        out.append(int(hwnd))
            except Exception:
                pass
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return out
    except Exception:
        return []


def _cmdline_of(p):
    try:
        return " ".join(p.cmdline() or [])
    except Exception:
        return ""


def _procs_have_visible_window(procs):
    """给定进程列表中是否有主进程拥有可见顶层窗口。
    无法枚举窗口（非 Windows / 测试替身）时退回“有主进程即视为已打开”。"""
    mains = [p for p in (procs or []) if "--type=" not in _cmdline_of(p)]
    if not mains:
        return False
    visible = _visible_window_pids()
    if visible is None:
        return True
    pids = set()
    for p in mains:
        try:
            pid = int(getattr(p, "pid", 0) or 0)
        except Exception:
            pid = 0
        if pid > 0:
            pids.add(pid)
    if not pids:
        return True
    return bool(pids & visible)


def douyin_is_open(cfg):
    """抖音是否有用户可见窗口（仅托盘/后台驻留不算已打开）。"""
    return _procs_have_visible_window(get_douyin_procs(cfg))


def bili_is_open(cfg=None):
    """哔哩哔哩客户端是否有用户可见窗口。"""
    return _procs_have_visible_window(get_bili_procs(cfg))


def get_browser_procs(key):
    """按进程名返回该浏览器全部进程（含子进程）。"""
    if psutil is None:
        return []
    base = BROWSER_PROC.get((key or "").lower(), "").lower()
    if not base:
        return []
    res = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            if (p.info.get("name") or "").lower() == base:
                res.append(p)
        except Exception:
            pass
    return res


def get_browser_main_procs(key):
    """浏览器主进程（排除渲染/GPU/网络等 --type= 子进程）。"""
    res = []
    for p in get_browser_procs(key):
        if "--type=" not in _cmdline_of(p):
            res.append(p)
    return res


def browser_is_open(key):
    """浏览器当前是否有用户窗口在运行（有可见顶层窗口才算“已打开”）。
    自动重启模式用它判断“已经打开才重开”：Edge 启动增强、Chrome 后台模式等无窗口残留进程
    （--no-startup-window / --headless / --crashpad-handler）绝不算打开，避免未打开的浏览器被主动弹出窗口。"""
    candidates = []
    for p in get_browser_main_procs(key):
        low = _cmdline_of(p).lower()
        if any(f in low for f in ("--no-startup-window", "--headless", "--crashpad-handler")):
            continue
        candidates.append(p)
    if not candidates:
        return False
    visible = _visible_window_pids()
    if visible is None:
        return True
    pids = set()
    for p in get_browser_procs(key):
        try:
            pid = int(getattr(p, "pid", 0) or 0)
        except Exception:
            pid = 0
        if pid > 0:
            pids.add(pid)
    if not pids:
        # 测试替身或无法读取 PID 时退回命令行判断
        return True
    return bool(pids & visible)


def browser_proxied_on_port(key, port):
    for p in get_browser_main_procs(key):
        m = _BROWSER_PROXY_RE.search(_cmdline_of(p))
        if m:
            try:
                if int(m.group(1)) == int(port):
                    return True
            except Exception:
                pass
    return False


def browser_proxy_port(key):
    """返回浏览器主进程命令行里 --proxy-server 指向本机的端口；没有返回 None。"""
    for p in get_browser_main_procs(key):
        m = _BROWSER_PROXY_RE.search(_cmdline_of(p))
        if m:
            try:
                return int(m.group(1))
            except Exception:
                return None
    return None


def browser_proxied_ours(key, port):
    """浏览器是否走本软件的本地代理：当前端口，或本软件已失效/已占用的本地端口。
    用于恢复普通联网时不再只认当前端口——端口被自动切换后，浏览器可能仍挂在旧端口上。"""
    p = browser_proxy_port(key)
    if p is None:
        return False
    if p == int(port):
        return True
    # 端口已没人监听 → 一定是残留的死代理；仍被本软件 worker 监听 → 也是我们的
    if port_listening(p, PROXY_HOST):
        return bool(_our_mitm_pid_on_port(p))
    return True


def selected_browsers(cfg):
    """返回当前设置下需要代理的已安装浏览器列表。[{key,name,exe}]"""
    if not cfg.get("browser_capture", True):
        return []
    installed = detect_browsers()
    res = []
    for key in ("edge", "chrome"):
        if not cfg.get(f"browser_{key}", True):
            continue
        exe = installed.get(key) or ""
        if exe:
            res.append({"key": key, "name": BROWSER_NAMES[key], "exe": exe})
    return res


def has_capture_target(cfg):
    """当前设置下是否至少存在一个可运行的自动保存目标（独立开关 + 已识别程序/浏览器）。"""
    cfg = cfg or {}
    if douyin_capture_enabled(cfg):
        return True
    if bool(cfg.get("bili_capture", True)) and _is_bili_exe(cfg.get("bili_exe") or ""):
        return True
    return bool(selected_browsers(cfg))


_CLIP_SUPPRESS_UNTIL = 0.0


def clipboard_suppressed():
    """内部自动读取标签页 URL 期间暂时屏蔽剪贴板监听，避免把内部复制误当成用户复制链接。"""
    try:
        return time.time() < float(_CLIP_SUPPRESS_UNTIL or 0)
    except Exception:
        return False


def _clipboard_get_text():
    try:
        import ctypes
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [ctypes.c_void_p]
        k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        u32.GetClipboardData.restype = ctypes.c_void_p
        u32.GetClipboardData.argtypes = [ctypes.c_uint]
        for _ in range(20):
            if u32.OpenClipboard(None):
                try:
                    h = u32.GetClipboardData(13)  # CF_UNICODETEXT
                    if not h:
                        return ""
                    p = k32.GlobalLock(h)
                    if not p:
                        return ""
                    try:
                        return ctypes.wstring_at(p)
                    finally:
                        k32.GlobalUnlock(h)
                finally:
                    u32.CloseClipboard()
            time.sleep(0.02)
    except Exception:
        pass
    return ""


def _clipboard_set_text(text):
    try:
        import ctypes
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        k32.GlobalAlloc.restype = ctypes.c_void_p
        k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [ctypes.c_void_p]
        k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        u32.SetClipboardData.restype = ctypes.c_void_p
        u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        data = (str(text or "") + "\x00").encode("utf-16-le")
        for _ in range(20):
            if u32.OpenClipboard(None):
                try:
                    u32.EmptyClipboard()
                    h = k32.GlobalAlloc(0x0002, len(data))
                    if h:
                        p = k32.GlobalLock(h)
                        if p:
                            ctypes.memmove(p, data, len(data))
                            k32.GlobalUnlock(h)
                            u32.SetClipboardData(13, h)
                finally:
                    u32.CloseClipboard()
                return True
            time.sleep(0.02)
    except Exception:
        pass
    return False


def _send_vk_combo(vks, hold=0.05):
    try:
        import ctypes
        u32 = ctypes.windll.user32
        for vk in vks:
            u32.keybd_event(int(vk), 0, 0, 0)
            time.sleep(0.02)
        time.sleep(hold)
        for vk in reversed(vks):
            u32.keybd_event(int(vk), 0, 2, 0)
            time.sleep(0.02)
        return True
    except Exception:
        return False


def _collect_browser_tab_urls(key, log=None):
    """重启浏览器前采集当前窗口标签页 URL（Ctrl+L / Ctrl+C 方式，只读不修改页面）。
    重启后把 URL 作为启动参数重新打开，避免 Edge 忽略 --restore-last-session 导致标签页丢失。
    采集期间自动屏蔽剪贴板监听；结束后原样恢复用户剪贴板文本。返回 URL 列表。"""
    global _CLIP_SUPPRESS_UNTIL
    if os.name != "nt":
        return []
    urls = []
    try:
        procs = get_browser_procs(key)
        pids = set()
        for p in procs:
            try:
                if int(getattr(p, "pid", 0) or 0) > 0:
                    pids.add(int(p.pid))
            except Exception:
                pass
        hwnds = _visible_hwnds_for_pids(pids)
        win_list = []
        try:
            import ctypes
            import ctypes.wintypes as _wt
            u32 = ctypes.windll.user32
            for h in hwnds:
                r = _wt.RECT()
                try:
                    u32.GetWindowRect(h, ctypes.byref(r))
                except Exception:
                    continue
                w, hh = r.right - r.left, r.bottom - r.top
                # 只采集真正的浏览器主窗口；排除“还原页面/提示气泡/下拉建议”等小窗口
                if w >= 600 and hh >= 400:
                    win_list.append(h)
        except Exception:
            win_list = []
        if not win_list:
            return []
        _CLIP_SUPPRESS_UNTIL = time.time() + 60.0
        old_clip = _clipboard_get_text()
        try:
            import ctypes
            import ctypes.wintypes as _wt
            u32 = ctypes.windll.user32
            k32 = ctypes.windll.kernel32
            u32.GetWindowThreadProcessId.restype = _wt.DWORD
            u32.GetWindowThreadProcessId.argtypes = [_wt.HWND, ctypes.POINTER(_wt.DWORD)]
            for hwnd in win_list:
                try:
                    if u32.IsIconic(hwnd):
                        u32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    fg = u32.GetForegroundWindow()
                    if fg != hwnd:
                        tid_fg = u32.GetWindowThreadProcessId(fg, None)
                        tid_cur = k32.GetCurrentThreadId()
                        try:
                            u32.AttachThreadInput(tid_cur, tid_fg, True)
                        except Exception:
                            pass
                        try:
                            u32.BringWindowToTop(hwnd)
                            u32.SetForegroundWindow(hwnd)
                        finally:
                            try:
                                u32.AttachThreadInput(tid_cur, tid_fg, False)
                            except Exception:
                                pass
                        if u32.GetForegroundWindow() != hwnd:
                            try:
                                u32.ShowWindow(hwnd, 6)   # SW_MINIMIZE
                                u32.ShowWindow(hwnd, 9)   # SW_RESTORE → 前台
                            except Exception:
                                pass
                    time.sleep(0.3)
                    first = None
                    seen = set()
                    for _i in range(30):
                        _send_vk_combo([0x11, 0x4C])  # Ctrl+L 选中地址栏
                        time.sleep(0.18)
                        _send_vk_combo([0x11, 0x43])  # Ctrl+C
                        cur = ""
                        for _j in range(6):
                            time.sleep(0.09)
                            cur = (_clipboard_get_text() or "").strip()
                            if cur:
                                break
                        low = cur.lower()
                        if not (cur and len(cur) < 4000 and any(low.startswith(p) for p in (
                                "http://", "https://", "file://", "edge://", "chrome://", "about:"))):
                            _send_vk_combo([0x1B])  # 地址栏没读到：Esc 关掉可能的弹窗后结束该窗口
                            time.sleep(0.15)
                            break
                        if first is None:
                            first = cur
                        if cur in seen:
                            break
                        seen.add(cur)
                        if low.startswith(("http://", "https://", "file://")):
                            urls.append(cur)
                        _send_vk_combo([0x11, 0x09])  # Ctrl+Tab 下一个标签
                        time.sleep(0.45)
                except Exception:
                    continue
        finally:
            try:
                _clipboard_set_text(old_clip)
            except Exception:
                pass
            _CLIP_SUPPRESS_UNTIL = time.time() + 1.5  # 剪贴板恢复后再多屏蔽一会，防止恢复文本被误判
        # 去重保持顺序
        out = []
        seen2 = set()
        for u in urls:
            if u not in seen2:
                seen2.add(u)
                out.append(u)
        if log:
            try:
                log(f"已记录 {len(out)} 个标签页，重启后自动恢复")
            except Exception:
                pass
        return out[:24]
    except Exception as _e:
        if log:
            try:
                log(f"记录标签页失败：{_e}")
            except Exception:
                pass
        return []
    finally:
        try:
            _CLIP_SUPPRESS_UNTIL = max(_CLIP_SUPPRESS_UNTIL, time.time() + 0.5)
        except Exception:
            pass


def _close_browser(key, log=None):
    """先正常关闭（保留会话/标签页），残留进程再强制清理。只操作指定浏览器。
    优先向当前桌面的可见顶层窗口发送 WM_CLOSE：浏览器会像用户点右上角关闭一样把标签页
    写入会话文件，下次带 --restore-last-session 启动才能恢复标签页；taskkill /T 会直接
    连子进程一起干掉，Edge 来不及写会话文件，重开后就只剩“新建标签页 + 还原页面气泡”。"""
    log = log or (lambda s: None)
    procs = get_browser_procs(key)
    if not procs:
        return True
    name = BROWSER_NAMES.get(key, key)
    log(f"正在关闭 {name}（{len(procs)} 个进程，稍后会恢复标签页/登录状态）…")
    # 1) 正常关闭：向当前桌面的所有本浏览器可见顶层窗口发 WM_CLOSE，多等一会儿让会话落盘
    try:
        pids = set()
        for p in procs:
            try:
                if int(getattr(p, "pid", 0) or 0) > 0:
                    pids.add(int(p.pid))
            except Exception:
                pass
        hwnds = _visible_hwnds_for_pids(pids)
        if hwnds:
            import ctypes.wintypes as _wt
            _u32 = ctypes.windll.user32
            # 必须显式声明 64 位 HWND 参数类型：不声明时 ctypes 按 32 位 int 传参，
            # 跨进程 PostMessageW 可能直接失败（返回 0），浏览器就等不到 WM_CLOSE，
            # 最终仍走 taskkill 被当成异常关闭，标签页无法恢复。
            try:
                _u32.PostMessageW.argtypes = [_wt.HWND, _wt.UINT, _wt.WPARAM, _wt.LPARAM]
                _u32.PostMessageW.restype = _wt.BOOL
            except Exception:
                pass
            sent = 0
            for hwnd in hwnds:
                try:
                    if _u32.PostMessageW(hwnd, 0x0010, 0, 0):  # WM_CLOSE
                        sent += 1
                except Exception:
                    pass
            log(f"已向 {name} 的 {sent} 个窗口发送正常关闭请求，等待其保存会话…")
            t0 = time.time()
            while time.time() - t0 < 8.0:
                if not get_browser_procs(key):
                    time.sleep(0.35)  # 给浏览器收尾/写会话文件留一点时间
                    return True
                time.sleep(0.2)
    except Exception:
        pass
    # 2) 仍有残留（后台驻留/关闭被拦截）：按主进程温和结束，再强清
    if get_browser_procs(key):
        try:
            _run_capture(["taskkill", "/PID", str(get_browser_main_procs(key)[0].pid), "/T"],
                         timeout=6, allow_shutdown=True)
        except Exception:
            pass
    t0 = time.time()
    while time.time() - t0 < 2.5:
        if not get_browser_procs(key):
            return True
        time.sleep(0.2)
    for p in get_browser_procs(key):
        try:
            p.terminate()
        except Exception:
            pass
    t0 = time.time()
    while time.time() - t0 < 3.5:
        if not get_browser_procs(key):
            return True
        time.sleep(0.2)
    for p in get_browser_procs(key):
        try:
            p.kill()
        except Exception:
            pass
    t0 = time.time()
    while time.time() - t0 < 2.5:
        if not get_browser_procs(key):
            return True
        time.sleep(0.2)
    # Edge 启动增强等后台进程可能延迟重启，再清一次
    time.sleep(0.3)
    for p in get_browser_procs(key):
        try:
            p.kill()
        except Exception:
            pass
    time.sleep(0.4)
    return not get_browser_procs(key)


def restart_browser(cfg, key, with_proxy, log=None, exe=None, launch_if_missing=False):
    """关闭并用默认用户配置重新打开浏览器（保留登录态与标签页）。
    with_proxy=True 时只给浏览器加 --proxy-server 和 --disable-quic，不改系统代理。
    默认 launch_if_missing=False：只重开已经有可见窗口的浏览器，未打开时绝不主动启动。"""
    log = log or (lambda s: None)
    key = (key or "").lower()
    name = BROWSER_NAMES.get(key, key)
    exe = exe or detect_browser_exe(key)
    if not exe or not os.path.isfile(exe):
        return False, f"未找到 {name} 浏览器"
    if not launch_if_missing and not browser_is_open(key):
        return True, f"{name} 当前未运行，未自动启动"
    tab_urls = []
    if get_browser_procs(key):
        # Edge 在本机忽略 --restore-last-session，先采集当前窗口标签页 URL，重启后直接作为参数打开
        try:
            tab_urls = _collect_browser_tab_urls(key, log)
        except Exception:
            tab_urls = []
        _close_browser(key, log)
        time.sleep(0.55)
        if get_browser_procs(key):
            # 再等一轮
            time.sleep(0.8)
    port = int(cfg.get("port", 8080))
    restore_args = ["--no-first-run", "--no-default-browser-check"]
    if tab_urls:
        restore_args += tab_urls
    else:
        restore_args.append("--restore-last-session")
    args = [exe]
    if with_proxy:
        args += [f"--proxy-server=http://{PROXY_HOST}:{port}", "--disable-quic"]
    args += restore_args
    mode = f"视频保存服务（端口 {port}）" if with_proxy else "普通模式"
    log(f"正在以{mode}启动 {name}…")
    try:
        _spawn_process(args, allow_shutdown=not with_proxy, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW, close_fds=True)
    except Exception as e:
        if with_proxy and shutdown_requested():
            try:
                _spawn_process([exe] + restore_args, allow_shutdown=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW, close_fds=True)
            except Exception as e2:
                return False, f"启动 {name} 失败：{e2}"
            log(f"软件正在退出：已把 {name} 恢复为普通模式启动")
            return False, f"软件正在退出，{name} 已恢复普通模式启动"
        return False, f"启动 {name} 失败：{e}"
    ok = False
    t0 = time.time()
    while time.time() - t0 < 12.0:
        time.sleep(0.35)
        mains = get_browser_main_procs(key)
        if not mains:
            continue
        if with_proxy:
            ok = browser_proxied_on_port(key, port)
        else:
            ok = not browser_proxied_on_port(key, port)
        if ok:
            break
    if ok:
        log(f"{name} 已以{'视频保存服务模式启动（外网会自动走外部网络代理）' if with_proxy else '普通模式启动'}")
        return True, f"{name} 已启动（{mode}）"
    return False, f"{name} 启动超时或没有带上视频保存参数（{mode}）"


def restore_browsers_plain(cfg, log=None, keys=None):
    """把仍指向本软件服务端口的浏览器恢复为普通模式（用默认配置重启，保留标签页）。
    只重启确实有可见窗口的浏览器；只有后台残留进程时只清理进程，绝不自动拉起窗口。"""
    log = log or (lambda s: None)
    port = int(cfg.get("port", 8080))
    restored, errors = [], []
    for key in (keys or ("edge", "chrome")):
        if not browser_proxied_ours(key, port):
            continue
        exe = detect_browser_exe(key)
        if not exe:
            continue
        name = BROWSER_NAMES.get(key, key)
        if not browser_is_open(key):
            if _close_browser(key, log):
                log(f"{name} 仅有后台残留进程，已清理；未自动弹出窗口")
            else:
                errors.append(f"{name} 后台残留进程未能完全退出")
            continue
        ok, msg = restart_browser(cfg, key, False, log, exe=exe, launch_if_missing=False)
        if ok:
            restored.append(BROWSER_NAMES[key])
        else:
            errors.append(msg)
    return restored, errors


def restart_selected_browsers(cfg, with_proxy=True, log=None):
    """手动重启当前确实已打开的所选浏览器，使其立即走/不走视频保存服务。
    绝不拉起未打开的浏览器：只重启有可见窗口的浏览器，未打开的直接跳过。返回 (results, errors)。"""
    log = log or (lambda s: None)
    res, errs = [], []
    for b in selected_browsers(cfg):
        key = b["key"]
        if not browser_is_open(key):
            log(f"{b['name']} 当前未打开，不自动拉起")
            continue
        ok, msg = restart_browser(cfg, key, with_proxy, log, exe=b["exe"], launch_if_missing=False)
        res.append((b["name"], ok, msg))
        if not ok:
            errs.append(msg)
    if not res:
        errs.append("未检测到已打开的 Edge/Chrome；请先自行打开要抓取的浏览器，不会自动拉起未打开的浏览器")
    return res, errs


def restart_selected_clients(cfg, log=None):
    """手动重启当前确实已打开的抖音/哔哩哔哩客户端（与浏览器一致：未打开/仅后台驻留的绝不拉起）。
    只重启有可见窗口的客户端；抖音以自动保存模式启动，哔哩哔哩客户端保持普通联网并重新打开。
    返回 (results, errors)。"""
    log = log or (lambda s: None)
    res, errs = [], []
    if cfg.get("douyin_capture", True) and _is_douyin_exe(cfg.get("douyin_exe") or ""):
        if not douyin_is_open(cfg):
            log("抖音当前未打开（仅后台驻留也算未打开），不自动拉起")
        else:
            ok, msg = restart_douyin(cfg, True, log, launch_if_missing=False)
            if ok and not _procs_have_visible_window(get_douyin_procs(cfg)) and "未自动弹出" in str(msg):
                log("抖音当前未打开窗口，未自动拉起")
            else:
                res.append(("抖音", ok, msg))
                if not ok:
                    errs.append(msg)
    if cfg.get("bili_capture", True):
        bexe = cfg.get("bili_exe") or ""
        if not _is_bili_exe(bexe):
            bexe = ensure_bili_exe(cfg) or bexe
        if _is_bili_exe(bexe):
            if not bili_is_open(cfg):
                log("哔哩哔哩客户端当前未打开（仅后台驻留也算未打开），不自动拉起")
            else:
                ok, msg = restart_bili_client(cfg, log, exe=bexe, launch_if_missing=False)
                if ok and "未自动弹出" in str(msg):
                    log("哔哩哔哩客户端当前未打开窗口，未自动拉起")
                else:
                    res.append(("哔哩哔哩客户端", ok, msg))
                    if not ok:
                        errs.append(msg)
    if not res:
        errs.append("未检测到已打开的抖音/哔哩哔哩客户端；请先自行打开要抓取的客户端，不会自动拉起未打开的客户端")
    return res, errs


# ======================================================================
# 视频保存 CA 证书：查看 + 自动安装（certutil + 自动确认“安全警告”）
# ======================================================================
def _cert_der_bytes(cer_path):
    with open(cer_path, "rb") as f:
        raw = f.read()
    if b"BEGIN CERTIFICATE" in raw:
        txt = raw.decode("ascii", "ignore")
        blocks = re.findall(r"-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----", txt, re.S)
        if not blocks:
            raise ValueError("no PEM block")
        return base64.b64decode("".join(blocks[0].split()))
    return raw


def cert_thumbprint(cer_path=None):
    import hashlib
    p = cer_path or CA_CERT
    return hashlib.sha1(_cert_der_bytes(p)).hexdigest().upper()


def _cert_thumb_installed(thumb):
    if not thumb:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\SystemCertificates\Root\Certificates" + "\\" + thumb):
            return True
    except Exception:
        return False


def cert_status(lang=None):
    """返回 ('missing'|'untrusted'|'trusted', thumbprint, detail)。"""
    lg = _i18n.get_language() if lang is None else _norm_language(lang)
    if not os.path.isfile(CA_CERT):
        return "missing", "", _i18n.pick(lg, "安全证书尚未生成（首次开启自动生成并信任）",
                                         "Security certificate not generated yet (created and trusted on first start)")
    try:
        thumb = cert_thumbprint(CA_CERT)
    except Exception as e:
        return "untrusted", "", _i18n.pickf(lg, "安全证书无法解析：{e}", "Could not parse security certificate: {e}", e=e)
    if _cert_thumb_installed(thumb):
        return "trusted", thumb, _i18n.pickf(lg, "已受信任（SHA1 {t}…）", "Trusted (SHA1 {t}…)", t=thumb[:16])
    return "untrusted", thumb, _i18n.pick(lg, "尚未受信任（开启自动保存时会自动安装）",
                                           "Not trusted yet (installed automatically when auto-save starts)")


_USER32 = None
_ENUM_PROC = None


def _click_cert_dialogs(pid, clicked):
    """找到属于 pid 的 #32770 对话框，自动点“是/确定/Yes/OK”（不点“否/No”）。"""
    global _USER32, _ENUM_PROC
    if os.name != "nt":
        return
    try:
        if _USER32 is None:
            u = ctypes.WinDLL("user32", use_last_error=True)
            EP = ctypes.WINFUNCTYPE(_wt.BOOL, _wt.HWND, _wt.LPARAM)
            u.EnumWindows.argtypes = [EP, _wt.LPARAM]
            u.EnumChildWindows.argtypes = [_wt.HWND, EP, _wt.LPARAM]
            u.GetWindowThreadProcessId.argtypes = [_wt.HWND, ctypes.POINTER(_wt.DWORD)]
            u.GetWindowTextW.argtypes = [_wt.HWND, _wt.LPWSTR, ctypes.c_int]
            u.GetClassNameW.argtypes = [_wt.HWND, _wt.LPWSTR, ctypes.c_int]
            u.PostMessageW.argtypes = [_wt.HWND, _wt.UINT, _wt.WPARAM, _wt.LPARAM]
            _USER32, _ENUM_PROC = u, EP

        def text(h):
            b = ctypes.create_unicode_buffer(512)
            _USER32.GetWindowTextW(h, b, 512)
            return b.value

        def cls(h):
            b = ctypes.create_unicode_buffer(128)
            _USER32.GetClassNameW(h, b, 128)
            return b.value

        def each_top(h, l):
            p = _wt.DWORD()
            _USER32.GetWindowThreadProcessId(h, ctypes.byref(p))
            if p.value == pid and cls(h) == "#32770":
                title = text(h)

                def each_child(c, _l):
                    if cls(c) == "Button":
                        t = text(c).replace("&", "").strip()
                        tl = t.lower()
                        if (t.startswith("是") or tl.startswith("yes")
                                or t.startswith("确定") or tl.startswith("ok")):
                            key = (int(c), t, title)
                            if key not in clicked:
                                clicked.add(key)
                                _USER32.PostMessageW(c, 0x00F5, 0, 0)  # BM_CLICK
                    return True

                _USER32.EnumChildWindows(h, _ENUM_PROC(each_child), 0)
            return True

        _USER32.EnumWindows(_ENUM_PROC(each_top), 0)
    except Exception:
        pass


def _install_ca(cer_path, timeout=15.0):
    """通过 certutil 把 CA 安装进当前用户受信任根；自动点掉 Windows 安全警告。"""
    certutil = shutil.which("certutil.exe") or os.path.join(
        os.environ.get("SystemRoot") or r"C:\Windows", "System32", "certutil.exe")
    if not os.path.isfile(certutil):
        return False, "找不到 certutil.exe"
    try:
        p = _spawn_process([certutil, "-user", "-addstore", "Root", cer_path], kind="transient",
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
    except Exception as e:
        return False, f"无法启动 certutil：{e}"
    clicked = set()
    t0 = time.time()
    while time.time() - t0 < timeout:
        if shutdown_requested():
            try:
                p.kill()
            except Exception:
                pass
            return False, "软件正在退出，已取消安装安全证书"
        _click_cert_dialogs(p.pid, clicked)
        rc = p.poll()
        if rc is not None:
            return rc == 0, f"certutil 退出码 {rc}"
        time.sleep(0.06)
    try:
        p.kill()
    except Exception:
        pass
    return False, "等待安全警告确认超时"


def ensure_ca_trusted(log=None, timeout=8.0):
    """确保证书文件已生成且被当前用户根存储信任；首次自动安装。返回 (ok, message)。"""
    log = log or (lambda s: None)
    t0 = time.time()
    while not os.path.isfile(CA_CERT) and time.time() - t0 < timeout:
        time.sleep(0.2)
    if not os.path.isfile(CA_CERT):
        return False, f"安全证书还没生成：{CA_CERT}"
    try:
        thumb = cert_thumbprint(CA_CERT)
    except Exception as e:
        return False, f"安全证书无法解析：{e}"
    if _cert_thumb_installed(thumb):
        return True, "安全证书已受信任"
    log("首次使用：正在自动安装安全证书到当前用户受信任根…")
    ok, msg = _install_ca(CA_CERT)
    time.sleep(0.25)
    if _cert_thumb_installed(thumb):
        log("安全证书已自动安装并受信任")
        return True, "安全证书已自动安装并受信任"
    return False, f"安全证书自动安装失败（{msg}）"


# ======================================================================
# 自动恢复（便携 runtime 里的 worker_guard.py）
# ======================================================================
def start_watchdog(cfg, log=None, watch_douyin=False, recover_service=True, start_ts=None):
    """启动后台守卫：自动恢复服务可按配置开关；watch_douyin 时等待用户自己打开抖音再一次性切到代理模式。"""
    log = log or (lambda s: None)
    if not os.path.isfile(WORKER_GUARD):
        log(f"缺少自动恢复组件：{WORKER_GUARD}")
        return False
    port = int(cfg.get("port", 8080))
    mitm_pid = 0
    if psutil is not None:
        try:
            # 只传本软件确认过的 worker PID，绝不把恰好占用同端口的外部程序 PID 当保存服务
            mitm_pid = _our_mitm_pid_on_port(port)
        except Exception:
            mitm_pid = 0
    installed = detect_browsers()
    args = [PYTHONW, "-u", WORKER_GUARD, "--port", str(port), "--host", PROXY_HOST,
            "--douyin-exe", cfg.get("douyin_exe") or "", "--data-dir", DATA_DIR,
            "--conf-dir", MITM_CONF, "--mitm-pid", str(mitm_pid),
            "--browser-edge", installed.get("edge") or "",
            "--browser-chrome", installed.get("chrome") or ""]
    if not recover_service:
        args.append("--no-recover-service")
    if watch_douyin:
        args += ["--watch-douyin", "--start-ts", str(float(start_ts if start_ts is not None else time.time()))]
    try:
        os.makedirs(LOGS_DIR, exist_ok=True)
        with open(GUARD_LOG, "ab") as f:
            _spawn_process(args, kind="background", stdin=subprocess.DEVNULL, stdout=f, stderr=f,
                           creationflags=CREATE_NO_WINDOW, close_fds=True,
                           env=_worker_env(cfg.get("save_dir") or "", cfg=cfg))
        if recover_service and watch_douyin:
            log("自动恢复已启动（服务意外退出时恢复联网；你自己打开抖音时自动切换为自动保存模式）")
        elif recover_service:
            log("自动恢复已启动（视频保存服务意外退出时自动恢复抖音与浏览器联网）")
        elif watch_douyin:
            log("抖音自动接管监视已启动（不会主动弹出抖音，只有你自己打开抖音时才自动切换为自动保存模式）")
        return True
    except Exception as e:
        log(f"自动恢复启动失败：{e}")
        return False


def _ensure_aux(cfg, log=None, start_ts=None):
    log = log or (lambda s: None)
    kill_aux(True, include_browser_worker=False)
    time.sleep(0.25)
    has_douyin = douyin_capture_enabled(cfg)
    client_auto_reopen = bool(cfg.get("client_auto_reopen", True))
    recover_service = bool(cfg.get("use_watchdog", True))
    # 自动重启模式：不主动弹抖音，但启动后你自己打开抖音时，守卫自动切到 --proxy-server 模式；
    # 手动重启模式：不自动接管抖音，必须点「重新打开所选客户端」才重开（自动恢复服务仍按设置运行）。
    watch_douyin = bool(has_douyin and client_auto_reopen)
    if not (recover_service or watch_douyin):
        return True
    ok = start_watchdog(cfg, log, watch_douyin=watch_douyin, recover_service=recover_service,
                        start_ts=start_ts)
    if not ok:
        log("⚠ 后台自动接管/恢复组件没有启动，请查看日志或重新开启自动保存")
    return bool(ok)


def _strict_ssrf_execution():
    """当前线程是否处于严格 SSRF 执行作用域（API/MCP/持久化计划）。"""
    try:
        import ssrf_guard as _ssrf
        return bool(_ssrf.is_active() and not _ssrf.allow_private())
    except Exception:
        return False


def _worker_env(out_dir, upstream="", cfg=None):
    env = os.environ.copy()
    # 去掉当前进程继承来的代理环境变量，避免 mitmproxy/yt-dlp 二次代理；上游由参数显式指定
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
              "NO_PROXY", "no_proxy"):
        env.pop(k, None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["DY_DATA_DIR"] = DATA_DIR
    env["DY_CAPTURE_ROOT"] = CAPTURE_ROOT
    env["DY_TOOL_DIR"] = APP_DIR
    _pmode = _norm_proxy_mode((cfg or {}).get("proxy_mode", "smart"))
    _up_for_worker = "" if _pmode == "direct" else (upstream or "").strip()
    # F-09：带凭据/HTTPS/SOCKS 上游不把包含密码的 URL 放进子进程环境变量；
    # 主程序先起本地无凭据桥，worker 只看到 http://127.0.0.1:<port>。无认证 http 保持原样兼容旧测试。
    if _up_for_worker:
        try:
            import proxy_transport as _pt_env
            _canon = _pt_env.validated_proxy_url(_up_for_worker)
            _scheme = _canon.split("://", 1)[0].lower()
            _authpart = _canon.split("://", 1)[1] if "://" in _canon else ""
            if _scheme != "http" or "@" in _authpart:
                _up_for_worker = _pt_env.child_proxy_url(_canon)
        except ValueError:
            pass
        except Exception:
            pass
    # P1-03：严格 SSRF 执行作用域内，所有子进程（抖音 worker 等）统一强制走上游模式并
    # 指向本地严格出口代理（DNS 固定 + 跳转/内嵌地址再校验），即使原模式是 smart/direct。
    try:
        import proxy_transport as _pt_strict
        _strict_url = _pt_strict.current_strict_egress_url()
    except Exception:
        _strict_url = ""
    if _strict_url:
        _pmode = "upstream"
        _up_for_worker = _strict_url
    env["DY_PROXY_MODE"] = _pmode
    env["DY_UPSTREAM_PROXY"] = _up_for_worker
    if out_dir:
        env["DY_OUT_DIR"] = out_dir
    if os.path.isfile(FFMPEG):
        env["DY_FFMPEG"] = FFMPEG
    bili_on = True if cfg is None else bool(cfg.get("bili_capture", True))
    env["DY_BILI_CAPTURE"] = "1" if bili_on else "0"
    fmt = (cfg or {}).get("link_format", "h264")
    env["DY_LINK_FORMAT"] = _norm_link_format(fmt)
    _raw_cfg = cfg or {}
    env["DY_VIDEO_QUALITY"] = _fmt_policy.norm_quality(_raw_cfg.get("video_quality", "best"))
    env["DY_VIDEO_CODEC"] = _fmt_policy.norm_codec(_raw_cfg.get("video_codec", "auto"))
    env["DY_CUSTOM_FORMAT"] = _fmt_policy.norm_custom_format(_raw_cfg.get("custom_format", ""))
    env["DY_CAPTURE_MODE"] = _norm_capture_mode(_raw_cfg.get("capture_mode", "normal"))
    env["DY_REPLACE_OLD_ON_UPGRADE"] = ("1" if bool((cfg or {}).get("replace_old_on_upgrade", True)) else "0")
    try:
        # 功能开关：JSON 下发（默认全开）；worker / 插件热加载 feature_flags.json 优先于本环境变量
        env["DY_FEATURE_FLAGS"] = json.dumps(feature_flags_from_cfg(cfg), ensure_ascii=False, separators=(",", ":"))
    except Exception:
        pass
    try:
        live_m = int((cfg or {}).get("live_record_minutes", -1))
        if live_m < 0:
            live_m = -1
        else:
            live_m = min(180, live_m)
    except Exception:
        live_m = -1
    env["DY_LIVE_MAX_SECONDS"] = "-1" if live_m < 0 else str(live_m * 60)
    env["DY_DOUYIN_CAPTURE"] = "1" if (cfg is None or douyin_capture_enabled(cfg)) else "0"
    # ---- v4.0.0 高级抓取选项（worker 按环境变量读取）；v4.9.0 受「高级功能」总开关控制 ----
    _adv_on = feature_on(cfg, "advanced_features") if cfg is not None else True
    env["DY_ADVANCED_FEATURES"] = "1" if _adv_on else "0"
    try:
        _raw_c = cfg or {}
        if not _adv_on:
            _c = {
                "filename_template": "", "audio_langs": "", "subtitle_langs": "",
                "subtitle_mode": "sidecar", "download_sections": "", "live_from_start": False,
                "live_segment_minutes": 0, "site_filter_mode": "off", "site_filter_list": [],
                "ad_filter_keywords": "", "tls_passthrough": "", "deep_sniff_hosts": "",
                "hls_custom_key": "", "hls_custom_iv": "", "sniff_queue_mode": "auto",
                "capture_ext_allow": "", "capture_ext_block": "", "capture_mime_allow": "",
                "capture_size_min_mb": 0, "capture_size_max_mb": 0,
                "capture_url_include": "", "capture_url_exclude": "",
            }
        else:
            _c = _raw_c
        env["DY_FILENAME_TEMPLATE"] = normalize_filename_template(_c.get("filename_template", ""))
        env["DY_AUDIO_LANGS"] = normalize_lang_list(_c.get("audio_langs", ""))
        env["DY_SUBTITLE_LANGS"] = normalize_lang_list(_c.get("subtitle_langs", ""))
        env["DY_SUBTITLE_MODE"] = _norm_subtitle_mode(_c.get("subtitle_mode", "sidecar"))
        env["DY_DOWNLOAD_SECTIONS"] = normalize_download_sections(_c.get("download_sections", ""))
        env["DY_LIVE_FROM_START"] = "1" if bool(_c.get("live_from_start", False)) else "0"
        try:
            _seg_m = int(_c.get("live_segment_minutes", 0))
            _seg_m = 0 if _seg_m <= 0 else min(720, _seg_m)
        except Exception:
            _seg_m = 0
        env["DY_LIVE_SEGMENT_SECONDS"] = str(_seg_m * 60)
        _sf_mode, _sf_list = normalize_site_filter(_c.get("site_filter_mode", "off"), _c.get("site_filter_list"))
        env["DY_SITE_FILTER"] = json.dumps({"mode": _sf_mode, "items": _sf_list}, ensure_ascii=False, separators=(",", ":"))
        env["DY_AD_FILTER_KEYWORDS"] = ",".join(normalize_ad_keywords(_c.get("ad_filter_keywords", "")))
        env["DY_TLS_PASSTHROUGH"] = normalize_tls_passthrough(_c.get("tls_passthrough", ""))
        env["DY_DEEP_SNIFF_HOSTS"] = normalize_deep_sniff_hosts(_c.get("deep_sniff_hosts", ""))
        env["DY_HLS_CUSTOM_KEY"] = str(_c.get("hls_custom_key", "") or "").strip()
        env["DY_HLS_CUSTOM_IV"] = str(_c.get("hls_custom_iv", "") or "").strip()
        env["DY_SNIFF_QUEUE_MODE"] = _norm_sniff_queue_mode(_c.get("sniff_queue_mode"))
        try:
            import resource_filter as _rf
            env["DY_RESOURCE_FILTER"] = json.dumps(_rf.normalize_rules(_c), ensure_ascii=False, separators=(",", ":"))
        except Exception:
            pass
        _dl_p = _norm_dl_params(_c if _adv_on else {})
        env["DY_DL_FRAGMENT_CONCURRENCY"] = str(_dl_p["dl_fragment_concurrency"])
        env["DY_DL_RETRY_COUNT"] = str(_dl_p["dl_retry_count"])
        env["DY_DL_SOCKET_TIMEOUT"] = str(_dl_p["dl_socket_timeout"])
        env["DY_DL_RETRY_BACKOFF_MS"] = str(_dl_p["dl_retry_backoff_ms"])
        env["DY_DL_PARALLEL_CONNECTIONS"] = str(_dl_p["dl_parallel_connections"])
        env["DY_DL_MIN_PART_MB"] = str(_dl_p["dl_min_part_mb"])
        # v5.1.0 / v5.2.0：后处理 / 全局限速 / 账号 / 直播增强 / 自动续跑
        try:
            import postprocess as _pp_mod
            _pp_opts = _pp_mod.normalize_options(_pp_mod.options_from_config(cfg or {}), env={})
            for _opt, _envk in _pp_mod.ENV_KEYS.items():
                _v = _pp_opts.get(_opt)
                if isinstance(_v, dict):
                    _v = json.dumps(_v, ensure_ascii=False, separators=(",", ":"))
                elif isinstance(_v, bool):
                    _v = "1" if _v else "0"
                env[_envk] = "" if _v is None else str(_v)
        except Exception:
            _pp_o = _norm_postprocess_cfg(cfg or {})
            env["DY_PP_CONTAINER"] = _pp_o.get("post_container", "auto")
            env["DY_PP_AUDIO_ONLY"] = "1" if _pp_o.get("post_audio_only") else "0"
            env["DY_PP_VIDEO_CODEC"] = _pp_o.get("post_video_codec", "copy")
            env["DY_PP_AUDIO_CODEC"] = _pp_o.get("post_audio_codec", "copy")
            env["DY_PP_AUDIO_BITRATE"] = _pp_o.get("post_audio_bitrate", "192k")
            env["DY_PP_BURN_SUBS"] = _pp_o.get("burn_subtitles", "")
            env["DY_PP_EMBED_SUBS"] = "1" if _pp_o.get("embed_subtitles") else "0"
            env["DY_PP_EMBED_COVER"] = "1" if _pp_o.get("embed_cover") else "0"
            env["DY_PP_EMBED_METADATA"] = "1" if _pp_o.get("embed_metadata") else "0"
            env["DY_PP_BILI_DANMAKU"] = "1" if _pp_o.get("bili_danmaku") else "0"
            env["DY_PP_REMOVE_SOURCE"] = "1" if _pp_o.get("remove_source") else "0"
        try:
            import download_limits as _dlim
            env["DY_GLOBAL_RATE_KB"] = str(_dlim.effective_rate_kb(
                cfg or {}, feature_flags_from_cfg(cfg) if cfg is not None else None,
                _norm_capture_mode((cfg or {}).get("capture_mode", "normal"))))
        except Exception:
            env["DY_GLOBAL_RATE_KB"] = "0"
        env["DY_ACTIVE_ACCOUNT_PROFILE"] = str((cfg or {}).get("active_account_profile") or "").strip()
        try:
            import auth_profiles as _acc
            env["DY_ACCOUNT_PROFILES_FILE"] = _acc.profiles_path()
        except Exception:
            pass
        env["DY_LIVE_MERGE_SEGMENTS"] = "1" if bool((cfg or {}).get("live_merge_segments", True)) else "0"
        env["DY_LIVE_RECORD_CHAT"] = "1" if bool((cfg or {}).get("live_record_chat", True)) else "0"
        env["DY_LIVE_REPLAY_FALLBACK"] = "1" if bool((cfg or {}).get("live_replay_fallback", True)) else "0"
        env["DY_AUTO_RESUME_FAILED"] = "1" if bool((cfg or {}).get("auto_resume_failed", False)) else "0"
        try:
            env["DY_AUTO_RESUME_MAX"] = str(max(0, min(10, int((cfg or {}).get("auto_resume_max", 2)))))
        except Exception:
            env["DY_AUTO_RESUME_MAX"] = "2"
    except Exception:
        pass
    try:
        env["DY_BILI_USER_DIR"] = bili_user_data_dir()
        md, rq = bili_log_paths()
        env["DY_BILI_MAIN_LOG"] = md
        env["DY_BILI_REQ_LOG"] = rq
    except Exception:
        pass
    return env


def _clear_bili_hb():
    try:
        if os.path.isfile(BILI_HB):
            os.remove(BILI_HB)
    except Exception:
        pass


def _start_browser_worker_locked(cfg, upstream=None, log=None):
    log = log or (lambda s: None)
    save_runtime_settings(cfg)
    if not os.path.isfile(WORKER_BROWSER):
        return False, f"缺少下载脚本：{WORKER_BROWSER}"
    if not os.path.isfile(PYTHON):
        return False, "缺少 runtime\\python.exe"
    up = upstream.get("url", "") if isinstance(upstream, dict) else (upstream or "")
    env = _worker_env(cfg.get("save_dir") or "", up, cfg)
    args = [PYTHON, "-u", WORKER_BROWSER, "--data-dir", DATA_DIR]
    try:
        os.makedirs(LOGS_DIR, exist_ok=True)
        logpath = os.path.join(LOGS_DIR, "browser_worker.log")
        f = open(logpath, "ab")
    except Exception as e:
        return False, f"无法打开浏览器下载日志：{e}"
    try:
        p = _spawn_process(args, kind="background", stdin=subprocess.DEVNULL, stdout=f, stderr=f,
                           cwd=APP_DIR, env=env, creationflags=CREATE_NO_WINDOW, close_fds=True)
    except Exception as e:
        f.close()
        return False, f"启动视频保存任务失败：{e}"
    f.close()
    t0 = time.time()
    while time.time() - t0 < 3.5:
        time.sleep(0.25)
        if p.poll() is not None:
            tail = _tail_file(os.path.join(LOGS_DIR, "browser_worker.log"), 600)
            return False, "视频保存任务启动后退出：" + (tail.strip()[-300:] or f"退出码 {p.returncode}")
        try:
            snap = snapshot(cfg)
            if snap.get("browser_worker"):
                log("网页视频/哔哩哔哩保存任务已启动")
                return True, ""
        except Exception:
            pass
    # 进程仍在即认为启动（PID 文件可能稍后写）
    if p.poll() is None:
        return True, ""
    return False, "视频保存任务没有成功启动"


def start_browser_worker(cfg, upstream=None, log=None, guard=None):
    """启动视频保存任务（浏览器网页视频 + 哔哩哔哩客户端日志监听；独立子进程，失败不影响抖音/代理服务）。"""
    with _CAPTURE_WORKER_LOCK:
        if guard is not None:
            try:
                if not guard():
                    return False, "自动保存已停止，已取消启动后台保存任务"
            except Exception as e:
                return False, f"已取消启动后台保存任务：{e}"
        if shutdown_requested():
            return False, "软件正在退出，已取消启动视频保存任务"
        return _start_browser_worker_locked(cfg, upstream, log)


def ensure_browser_worker(cfg, upstream=None, log=None, guard=None):
    with _CAPTURE_WORKER_LOCK:
        if guard is not None:
            try:
                if not guard():
                    return False, "自动保存已停止，已取消后台恢复"
            except Exception as e:
                return False, f"已取消后台恢复：{e}"
        if shutdown_requested():
            return False, "软件正在退出，已取消后台恢复"
        try:
            snap = snapshot(cfg)
            if snap.get("browser_worker"):
                return True, ""
        except Exception:
            pass
        return _start_browser_worker_locked(cfg, upstream, log)


def ensure_bili_watcher(cfg, upstream=None, log=None):
    """确保正在运行的 browser_worker 带有 B站日志监听（必要时重启 worker）。"""
    log = log or (lambda s: None)
    if not (cfg.get("bili_capture", True) and _is_bili_exe(cfg.get("bili_exe") or "")):
        return True, ""
    for _ in range(8):
        if bili_watcher_alive():
            return True, ""
        time.sleep(0.2)
    snap = snapshot(cfg)
    if snap.get("browser_worker_pids"):
        log("正在重启视频保存任务以启用哔哩哔哩日志监听…")
        _kill_pids(snap["browser_worker_pids"], timeout=3.0)
    _clear_bili_hb()
    time.sleep(0.35)
    ok, msg = start_browser_worker(cfg, upstream, log)
    if not ok:
        return False, msg
    for _ in range(10):
        if bili_watcher_alive():
            return True, ""
        time.sleep(0.2)
    return False, "哔哩哔哩日志监听没有启动（请检查 B站日志目录是否存在）"


# ======================================================================
# 网络自检
# ======================================================================
def _curl_bin():
    return shutil.which("curl.exe") or r"C:\Windows\System32\curl.exe"


def _clean_proxy_env():
    """curl 自检时剥掉系统/进程代理环境变量，避免 NO_PROXY/ALL_PROXY 让自检绕过本地服务。"""
    env = os.environ.copy()
    for k in list(env.keys()):
        ku = str(k).upper()
        if ku in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "FTP_PROXY") or ku.endswith("_PROXY"):
            env.pop(k, None)
    return env


def _curl_code(url, proxy="", timeout=12):
    args = [_curl_bin(), "-s", "--ssl-no-revoke", "-o", "NUL", "-w", "%{http_code}",
            "--max-time", str(timeout)]
    if proxy:
        args += ["--noproxy", "", "-x", proxy]
    else:
        args += ["--noproxy", "*"]
    args.append(url)
    try:
        p = _run_capture(args, timeout=timeout + 5, text=True, env=_clean_proxy_env())
        return (p.stdout or "").strip(), ""
    except Exception as e:
        return "", str(e)


def test_proxy_https(port, timeout=15):
    """经本地保存服务访问 https://www.baidu.com（仅用于直连/国内路径自检）。"""
    proxy = f"http://{PROXY_HOST}:{int(port)}"
    for attempt in range(2):
        code, cerr = _curl_code("https://www.baidu.com", proxy=proxy, timeout=timeout)
        if code == "200":
            return True, "HTTPS 自检通过 (200)"
        err = f"HTTPS 自检返回 {code or cerr or '空'}"
        if attempt == 0:
            time.sleep(0.5)
    return False, err


def test_overseas_through_proxy(port, timeout=12):
    """经本地保存服务访问海外探针，验证“本地 mitm + 当前选路 + 上游”整条链路。"""
    proxy = f"http://{PROXY_HOST}:{int(port)}"
    probes = (
        ("https://www.google.com/generate_204", ("200", "204")),
        ("https://www.cloudflare.com/cdn-cgi/trace", ("200",)),
        ("https://www.youtube.com/favicon.ico", ("200",)),
    )
    last = ""
    per = max(2.0, min(float(timeout or 8), 8.0))
    t_all = time.time()
    for url, allowed in probes:
        if time.time() - t_all >= float(timeout or per):
            break
        code, cerr = _curl_code(url, proxy=proxy, timeout=per)
        if code in allowed:
            return True, f"外网链路自检通过 ({code})"
        last = code or cerr or "无返回"
    return False, f"外网链路自检失败（{last}）"


def _check_capture_proxy_health(port, mode, upstream="", timeout=15):
    """按代理模式做自检：direct/smart 先验证国内直连路径，upstream 验证经上游的外网路径。

    smart + 有上游时，若外网探针失败即视为上游不可用，让调用方回退直连或换候选上游；
    upstream 模式不再用百度做门槛，避免海外节点访问百度超时/403 被误判成代理不可用。
    """
    m = _norm_proxy_mode(mode)
    up = _norm_upstream_url(upstream) if m != "direct" else ""
    if m == "upstream":
        if not up:
            return False, "全部走上游模式缺少上游代理"
        return test_overseas_through_proxy(port, timeout=timeout)
    ok, msg = test_proxy_https(port, timeout=timeout)
    if not ok:
        return False, msg
    if m == "smart" and up:
        fok, fmsg = test_overseas_through_proxy(port, timeout=timeout)
        if not fok:
            return False, f"智能分流的上游不可用：{fmsg}"
        return True, f"{msg}；{fmsg}"
    return True, msg


def test_direct_net(timeout=10):
    code, err = _curl_code("https://www.baidu.com", proxy="", timeout=timeout)
    return code == "200", code or err or "空"


def curl_http_code(url, proxy="", timeout=12):
    """用系统自带 curl 测 URL，返回 (code, err)。proxy 为空时强制直连（不走环境代理）。"""
    return _curl_code(url, proxy=proxy, timeout=timeout)


def test_upstream_foreign(upstream_url, timeout=12, lang=None):
    """经外部网络代理（Hiddify）测试外网连通性（Google / Cloudflare / YouTube）。"""
    lg = _i18n.get_language() if lang is None else _norm_language(lang)
    if not upstream_url:
        return False, _i18n.pick(lg, "未检测到外部网络代理", "No external network proxy detected")
    probes = (
        ("https://www.google.com/generate_204", ("200", "204")),
        ("https://www.cloudflare.com/cdn-cgi/trace", ("200",)),
        ("https://www.youtube.com/favicon.ico", ("200",)),
    )
    last = ""
    per = max(2.0, min(float(timeout or 8), 8.0))
    t_all = time.time()
    for url, allowed in probes:
        if time.time() - t_all >= float(timeout or per):
            break
        code, err = curl_http_code(url, proxy=upstream_url, timeout=per)
        if code in allowed:
            return True, _i18n.pickf(lg, "经外部网络代理访问外网探针正常 ({code})",
                                     "External probe reachable through network proxy ({code})", code=code)
        last = code or err or _i18n.pick(lg, "无返回", "no response")
    return False, _i18n.pickf(lg, "经外部网络代理访问外网探针失败（{c}）",
                              "External probe unreachable through network proxy ({c})",
                              c=last)


def _tail_file(path, n=1200):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - n))
            return f.read().decode("utf-8", "replace")
    except Exception:
        return ""


# ======================================================================
# 开启 / 停止 / 恢复网络
# ======================================================================
def _runtime_missing(cfg=None):
    miss = []
    if not os.path.isfile(PYTHON):
        miss.append("runtime\\python.exe")
    if not os.path.isfile(WORKER_MITM):
        miss.append("runtime\\engine\\worker_mitm.py")
    if not os.path.isfile(ADDON):
        miss.append("runtime\\engine\\capture_addon.py")
    if not os.path.isfile(WORKER_DOWNLOAD) or not os.path.isfile(os.path.join(ENGINE, "douyin_share.py")):
        miss.append("runtime\\engine\\worker_download.py")
    if not os.path.isfile(BROWSER_ADDON):
        miss.append("runtime\\engine\\browser_addon.py")
    if not os.path.isfile(WORKER_BROWSER):
        miss.append("runtime\\engine\\browser_worker.py")
    if not os.path.isfile(WORKER_GUARD):
        miss.append("runtime\\engine\\worker_guard.py")
    for _req in ("site_registry.py", "site_extractors.py", "overseas_extractors.py", "extra_extractors.py", "tiktok_sign.py"):
        if not os.path.isfile(os.path.join(ENGINE, _req)):
            miss.append("runtime\\engine\\" + _req)
    if not os.path.isfile(FFMPEG):
        miss.append("runtime\\ffmpeg\\ffmpeg.exe")
    if not os.path.isdir(os.path.join(SITE_PACKAGES, "mitmproxy")):
        miss.append("runtime\\Lib\\site-packages\\mitmproxy")
    if not os.path.isdir(os.path.join(SITE_PACKAGES, "yt_dlp")):
        miss.append("runtime\\Lib\\site-packages\\yt_dlp")
    return miss



def _launch_mitm_worker(cfg, up_url, log=None):
    """启动视频保存服务（mitmproxy worker）。成功返回 (True, '', proc)，失败返回 (False, msg, None)。"""
    log = log or (lambda s: None)
    port = int(cfg.get("port", 8080))
    up_url = str(up_url or "").strip()
    pmode = _norm_proxy_mode(cfg.get("proxy_mode", "smart"))
    if pmode == "direct":
        up_url = ""
    env = _worker_env(cfg["save_dir"], up_url, cfg)
    try:
        os.makedirs(LOGS_DIR, exist_ok=True)
        fo = open(MITM_OUT, "ab")
        fe = open(MITM_ERR, "ab")
        err_start = os.path.getsize(MITM_ERR)
    except Exception as e:
        return False, f"无法打开代理日志：{e}", None
    cmd = [PYTHON, "-u", WORKER_MITM, "-q", "-s", ADDON,
           "--listen-host", PROXY_HOST, "--listen-port", str(port),
           "--set", f"confdir={MITM_CONF}"]
    # 上游/直连/智能分流的 mitmproxy 启动参数统一由 worker_mitm 依据 DY_PROXY_MODE 生成：
    # smart 模式下 mitmproxy 会指向 worker 内置的本地分流器，而不是把全部流量塞进上游代理。
    try:
        p = _spawn_process(
            cmd, kind="background", stdout=fo, stderr=fe, stdin=subprocess.DEVNULL, cwd=APP_DIR, env=env,
            creationflags=CREATE_NO_WINDOW, close_fds=True)
    except Exception as e:
        fo.close(); fe.close()
        return False, f"无法启动视频保存服务：{e}", None
    fo.close(); fe.close()

    log("正在启动视频保存服务…")
    ok_listen = False
    t0 = time.time()
    while time.time() - t0 < 18.0:
        time.sleep(0.3)
        if p.poll() is not None:
            break
        if port_listening(port):
            owner = _pid_listening_on(port)
            if owner:
                # 必须确认监听者就是刚启动的 worker，不能把别的程序抢占端口误当启动成功
                wp = int(getattr(p, "pid", 0) or 0)
                if wp and (owner == wp or _our_mitm_pid_on_port(port) == wp):
                    ok_listen = True
                    break
                continue
            # 拿不到 PID 时（极少数权限环境）退回“端口在监听且进程仍存活”
            ok_listen = True
            break
    if not ok_listen:
        pids = []
        try:
            pids = list(snapshot(cfg).get("mitm_pids") or [])
        except Exception:
            pass
        if p.poll() is None and p.pid not in pids:
            pids.append(p.pid)
        _kill_pids(pids, timeout=3.0)
        tail = _tail_file(MITM_ERR, 1600)
        try:
            new_size = os.path.getsize(MITM_ERR) - err_start
            if new_size > 0 and new_size < 1600:
                tail = tail[-new_size:]
        except Exception:
            pass
        msg = f"视频保存服务没能在端口 {port} 启动，已清理干净，系统和抖音/浏览器都没动。"
        if tail.strip():
            msg += "\n错误信息：" + tail.strip()[-400:]
        return False, msg, None
    return True, "", p


def start_capture(cfg, log=None):
    """开启自动视频保存（抖音 + 哔哩哔哩客户端 + 所选 Edge/Chrome）。返回 (ok, message)。绝不写系统代理。
    客户端自动重启模式：只重启开启时已经打开的抖音；未打开的绝不主动弹出（抖音由守卫在你打开后接管）。
    哔哩哔哩客户端不需要代理，开启时也不会关闭/重开它，由日志监听直接接管已打开的客户端。
    客户端手动重启模式：不自动重启客户端，只在用户点「重新打开所选客户端」时重开。
    """
    log = log or (lambda s: None)
    if shutdown_requested():
        return False, "软件正在退出，已取消开启自动保存"
    capture_started_at = time.time()
    if psutil is None:
        return False, ("程序组件 psutil 加载失败，无法可靠识别进程与端口；请使用完整便携版运行，"
                       "或重新安装本软件。")
    douyin_setting_on = bool(cfg.get("douyin_capture", True))
    if douyin_setting_on and not _is_douyin_exe(cfg.get("douyin_exe") or ""):
        found = ensure_douyin_exe(cfg)
        if found:
            log(f"已自动识别抖音：{found}")
    if cfg.get("bili_capture", True) and not _is_bili_exe(cfg.get("bili_exe") or ""):
        found_b = ensure_bili_exe(cfg)
        if found_b:
            log(f"已自动识别哔哩哔哩客户端：{found_b}")
    has_douyin = douyin_capture_enabled(cfg)
    has_bili = bool(cfg.get("bili_capture", True)) and _is_bili_exe(cfg.get("bili_exe") or "")
    installed = detect_browsers()
    bkeys = [b["key"] for b in selected_browsers(cfg)]
    browser_setting_on = bool(cfg.get("browser_capture", True))
    browser_auto_reopen = bool(cfg.get("browser_auto_reopen", True))
    client_auto_reopen = bool(cfg.get("client_auto_reopen", True))
    if not has_douyin and not has_bili and not (browser_setting_on and bkeys):
        if not browser_setting_on:
            if not douyin_setting_on and not cfg.get("bili_capture", True):
                return False, "抖音客户端、B站客户端和网页视频自动保存都已关闭：请在「自动保存」页至少开启一项后再试。"
            return False, "没有可用的保存目标：请在「自动保存」页的客户端和网页视频区勾选开启，或到「设置」识别客户端程序。"
        if not any(installed.values()):
            return False, "没有可用的保存目标：没有检测到 Edge / Chrome 浏览器，请安装浏览器，或在「设置」手动选择客户端程序。"
        return False, "没有可用的保存目标：请在「自动保存」页的网页视频区勾选已安装的 Edge/Chrome，或在「客户端自动保存」区开启客户端。"
    errs = validate_config(cfg, require_douyin=False)
    if errs:
        return False, "；".join(errs)
    miss = _runtime_missing(cfg)
    if miss:
        return False, "便携运行环境不完整（请保留整个「缓存视频抓取软件」文件夹，不要只复制 exe）：缺少 " + "、".join(miss)
    ensure_dirs(cfg)
    save_runtime_settings(cfg)
    port = int(cfg["port"])
    snap = snapshot(cfg)
    # 0) 客户端开关关闭时，释放仍挂在旧保存服务上的抖音，避免它继续被拦截或断网
    if not douyin_setting_on:
        try:
            if get_douyin_proxied_procs(cfg):
                exe = cfg.get("douyin_exe") or ""
                if not os.path.isfile(exe):
                    exe = ensure_douyin_exe(cfg) or exe
                if os.path.isfile(exe):
                    log("抖音客户端自动保存已关闭，正在把抖音恢复为普通联网…")
                    ok_dp, msg_dp = restart_douyin(cfg, False, log, launch_if_missing=False)
                    if not ok_dp:
                        log("⚠ " + msg_dp)
                    else:
                        snap = snapshot(cfg)
        except Exception as e:
            log(f"⚠ 恢复抖音普通联网失败：{e}")

    # 1) 已有视频保存服务在运行 → 复用（确保证书受信任、抖音/浏览器连的是当前端口、自动恢复与保存任务在位）
    if snap["running"]:
        log("检测到视频保存服务已在运行，复用现有服务")
        stale_pids = _stale_mitm_pids(snap, port)
        if stale_pids:
            log("清理监听在其它端口的残留视频保存服务进程…")
            _kill_pids(stale_pids, timeout=4.0)
        changed, notes = clean_system_proxy(port)
        for n in notes:
            log(n)
        refresh_msg = ""
        if upstream_needs_refresh(cfg, snap):
            ok_r, msg_r = refresh_capture_upstream(cfg, log)
            if not ok_r:
                return False, msg_r
            refresh_msg = msg_r or ""
            if refresh_msg:
                log(refresh_msg)
            snap = snapshot(cfg)
            if not snap["running"]:
                return False, "保存服务切换网络路径后没有运行，请重新点击开启"
        ok_cert, cmsg = ensure_ca_trusted(log)
        if not ok_cert:
            return False, cmsg
        if has_douyin:
            cur_dy = _douyin_capture_state(cfg)
            if cur_dy["proxied_on_port"]:
                log("抖音已在自动保存模式运行")
            elif cur_dy["all"] > 0:
                if client_auto_reopen:
                    log("检测到抖音已打开，正在按客户端自动重启设置重开抖音…")
                    ok_d, msg_d = restart_douyin(cfg, True, log, launch_if_missing=False)
                    if ok_d:
                        log("抖音已随自动保存自动重启并接入保存模式")
                    else:
                        log("⚠ " + msg_d)
                elif cur_dy["proxied"] > 0:
                    log("检测到抖音仍挂在旧端口/其它端口上；手动重启模式：不会自动重开抖音，请点首页「重新打开所选客户端」重连")
                else:
                    log("检测到抖音已打开（普通模式）；手动重启模式：不会自动重开抖音，请点首页「重新打开所选客户端」接入保存")
            else:
                if client_auto_reopen:
                    log("抖音当前未打开；不会主动弹出抖音，你自己打开抖音时会自动切换为自动保存模式")
                else:
                    log("抖音当前未打开；手动重启模式：不会自动弹出或接管抖音，打开后请点首页「重新打开所选客户端」接入保存")
        else:
            if douyin_setting_on:
                log("未检测到抖音程序，跳过抖音自动保存（网页视频/B站客户端保存不受影响）")
            else:
                log("抖音客户端自动保存已关闭，跳过抖音接管（网页视频/B站客户端保存不受影响）")
        upstream = worker_upstream_now(port)
        worker_ok = True
        browser_errs = []
        if browser_setting_on or has_bili:
            worker_ok, wmsg = ensure_browser_worker(cfg, upstream, log)
            if not worker_ok:
                log("⚠ " + wmsg)
                browser_errs.append(wmsg)
        ok_bili = False
        if has_bili:
            ok_bili, bmsg = ensure_bili_watcher(cfg, upstream, log)
            if ok_bili:
                log("哔哩哔哩客户端日志监听已在运行")
            else:
                log("⚠ " + bmsg)
                browser_errs.append(bmsg)
        names = []
        browser_waiting = []
        browser_restart_errs = []
        if browser_setting_on:
            for key in bkeys:
                if browser_is_open(key) and browser_proxied_on_port(key, port):
                    names.append(BROWSER_NAMES[key])
                    continue
                if browser_auto_reopen:
                    if not browser_is_open(key):
                        browser_waiting.append(BROWSER_NAMES[key])
                        log(f"{BROWSER_NAMES[key]} 当前未打开；自动重启不会主动弹出浏览器，"
                            "你自己打开后可点「自动保存」页的「重新打开所选浏览器」接入保存")
                        continue
                    log(f"检测到 {BROWSER_NAMES[key]} 已打开，正在按自动重启设置重开并接入保存…")
                    ok_b, msg_b = restart_browser(cfg, key, True, log, exe=installed.get(key),
                                                  launch_if_missing=False)
                    if ok_b and browser_proxied_on_port(key, port):
                        names.append(BROWSER_NAMES[key])
                    elif ok_b:
                        browser_waiting.append(BROWSER_NAMES[key])
                        log(f"{BROWSER_NAMES[key]} 当前未打开；未主动弹出浏览器")
                    else:
                        log("⚠ " + msg_b)
                        browser_errs.append(msg_b)
                        browser_restart_errs.append(msg_b)
            if names:
                log("网页视频保存已在运行：" + "、".join(names))
            if not names:
                if browser_waiting:
                    log("浏览器当前未打开（" + "、".join(browser_waiting) + "）；自动重启不会主动弹出，"
                        "打开后请点「自动保存」页的「重新打开所选浏览器」接入保存")
                elif browser_restart_errs:
                    log("浏览器自动重启没有成功；请点「自动保存」页的「重新打开所选浏览器」重试")
                elif bkeys and not browser_auto_reopen:
                    log("手动重启模式：浏览器不会自动打开或重启；需要保存网页视频时，请点「自动保存」页的「重新打开所选浏览器」")
        browser_target_ok = bool(browser_setting_on and bkeys and worker_ok and
                                 (not browser_auto_reopen or names or
                                  (browser_waiting and not browser_restart_errs)))
        if not worker_ok and not has_douyin:
            _cleanup_proxy(cfg, log)
            return False, ("视频保存任务没有成功启动：" + ("；".join(browser_errs[:2]) or "未知原因") +
                           "，已清理干净，系统未改动。")
        if not has_douyin and not browser_target_ok and not ok_bili:
            _cleanup_proxy(cfg, log)
            return False, ("视频保存任务没有成功启动：" + ("；".join(browser_errs[:2]) or "未知原因") +
                           "，已清理干净，系统未改动。")
        aux_ok = _ensure_aux(cfg, log, start_ts=capture_started_at)
        base_msg = refresh_msg or "自动保存已在运行"
        if has_douyin:
            cur_dy = _douyin_capture_state(cfg)
            if not cur_dy["proxied_on_port"]:
                if cur_dy["all"] > 0:
                    if client_auto_reopen:
                        base_msg += "；抖音自动重启没有成功，请点首页「重新打开所选客户端」重试"
                    else:
                        base_msg += "；手动重启模式：抖音当前已打开但未接入保存，请点首页「重新打开所选客户端」"
                else:
                    if client_auto_reopen:
                        base_msg += "；打开抖音时会自动启用保存"
                    else:
                        base_msg += "；手动重启模式：打开抖音后请点首页「重新打开所选客户端」接入保存"
        if browser_setting_on and bkeys:
            if browser_restart_errs:
                base_msg += "；浏览器自动重启失败，请点「自动保存」页的「重新打开所选浏览器」重试"
            elif browser_auto_reopen and browser_waiting and not names:
                base_msg += ("；浏览器当前未打开，不会主动弹出；打开后请点「自动保存」页的"
                             "「重新打开所选浏览器」接入保存")
            if not browser_auto_reopen and not names:
                base_msg += ("；手动重启模式：浏览器不会自动打开，需要保存网页视频时，请点「自动保存」页的"
                             "「重新打开所选浏览器」")
        if not aux_ok and (has_douyin or cfg.get("use_watchdog", True)):
            base_msg += "；后台自动接管/恢复组件未启动，请查看日志"
        return True, base_msg

    # 2) 清理残留的视频保存服务 / 自动恢复 / 网页视频保存任务
    if snap["mitm_pids"]:
        log("清理残留的视频保存服务进程…")
        _kill_pids(snap["mitm_pids"], timeout=4.0)
        t0 = time.time()
        while port_listening(port) and time.time() - t0 < 4.0:
            if _kill_mitm_listener_on_port(port, timeout=2.0):
                time.sleep(0.25)
                continue
            time.sleep(0.2)
    kill_aux(True, include_browser_worker=True)
    _clear_bili_hb()
    time.sleep(0.25)

    # 3) 端口被其他程序占用 → 自动换端口并写回配置
    if not _port_free(port):
        new_port = find_available_port(port)
        if new_port != port:
            log(f"端口 {port} 已被占用（{port_owner(port) or '未知程序'}），自动改用 {new_port}")
            port = new_port
            cfg["port"] = port
            try:
                save_config(cfg)
            except Exception:
                pass
        else:
            return False, f"端口 {port} 已被其他程序占用，请到「设置」换一个端口。"

    # 4) 系统代理残留清理：只关旧版本地代理/死代理，Hiddify 等运行中的外部代理绝不动
    changed, notes = clean_system_proxy(port)
    for n in notes:
        log(n)
    pmode = _norm_proxy_mode(cfg.get("proxy_mode", "smart"))
    upstream = detect_upstream_proxy(port)
    up_url = upstream.get("url") or ""
    if pmode == "direct":
        log("网络代理模式：仅直连（不使用任何外部代理）")
        up_url = ""
    elif up_url:
        if pmode == "upstream":
            log(f"网络代理模式：全部走上游（所有站点经 {upstream.get('desc')} 访问，不改动系统代理）")
        else:
            log(f"网络代理模式：智能分流（国内直连，海外经 {upstream.get('desc')} 访问，不改动系统代理）")
    elif upstream.get("stale"):
        log("提示：" + str(upstream.get("desc") or "系统代理指向的本地代理未运行") + "（不修改系统代理）")
    if pmode == "upstream" and not up_url:
        _up_missing = ("当前为「全部走上游」模式，但没有检测到可用的上游网络代理（Hiddify/系统代理未开启或端口不可用）。"
                       "请先打开代理后重试，或在「设置 → 网络代理」切换为「智能分流」或「仅直连」；系统未改动。")
        log("⚠ " + _up_missing)
        return False, _up_missing

    # 5) 启动 mitmproxy worker（便携 runtime 的真实 Python）；上游/直连/智能分流由 worker_mitm 按模式接管
    ok_mitm, mitm_err, _mitm_proc = _launch_mitm_worker(cfg, up_url, log)
    if not ok_mitm:
        return False, mitm_err

    # 6) 首次自动生成并信任视频保存 CA；证书没装上就不碰抖音/浏览器
    ok_cert, cmsg = ensure_ca_trusted(log)
    log(cmsg)
    if not ok_cert:
        _cleanup_proxy(cfg, log)
        return False, cmsg + "，已清理干净，系统和抖音/浏览器都没动。"

    # 7) 按代理模式做自检：upstream 测经上游的外网链路；smart/direct 测国内直连，smart 有上游时再验证外网
    used_direct_fallback = False
    ok_https, https_msg = _check_capture_proxy_health(port, pmode, up_url)
    log(https_msg)
    if not ok_https and up_url and pmode == "smart":
        # 智能分流下代理节点/网络不通时，不让它拖死整个自动保存：切回直连，至少国内站点还能用
        # （「全部走上游」模式不允许静默直连，失败时由下方自检失败分支清理并提示用户）
        log(f"⚠ 外部网络代理当前不可用（{https_msg}），尝试切回直连…")
        old_pids = []
        try:
            old_pids = list(snapshot(cfg).get("mitm_pids") or [])
        except Exception:
            pass
        if _mitm_proc is not None and getattr(_mitm_proc, "pid", None) and _mitm_proc.pid not in old_pids:
            old_pids.append(_mitm_proc.pid)
        if old_pids:
            _kill_pids(old_pids, timeout=3.5)
        t0 = time.time()
        while port_listening(port) and time.time() - t0 < 3.5:
            time.sleep(0.2)
        if port_listening(port):
            # 旧服务还没退干净时不能再启一个（新进程会绑定失败，却会误把旧监听当自己启动成功）
            ok_https, https_msg = False, f"旧视频保存服务未完全退出，端口 {port} 仍被占用"
        else:
            ok_m2, err_m2, proc_m2 = _launch_mitm_worker(cfg, "", log)
            if ok_m2:
                ok_https2, https_msg2 = test_proxy_https(port)
                log(https_msg2)
                if ok_https2:
                    _mitm_proc = proc_m2
                    ok_https, https_msg = True, https_msg2
                    _save_upstream_fallback(up_url, "")
                    used_direct_fallback = True
                    upstream = {"url": "", "source": "", "desc": "", "stale": False}
                    up_url = ""
                    log("外部网络代理暂不可用，已切回直连保存（国内站点可继续使用；海外站点暂不可用）")
                else:
                    pids2 = []
                    if getattr(proc_m2, "pid", None):
                        pids2.append(proc_m2.pid)
                    try:
                        for x in (snapshot(cfg).get("mitm_pids") or []):
                            if x not in pids2:
                                pids2.append(x)
                    except Exception:
                        pass
                    _kill_pids(pids2, timeout=3.0)
                    ok_https, https_msg = False, https_msg2
            else:
                ok_https, https_msg = False, err_m2
    if not ok_https:
        _cleanup_proxy(cfg, log)
        _fail_msg = f"视频保存服务自检没通过（{https_msg}），已清理干净，系统和抖音/浏览器都没动。"
        if pmode == "upstream":
            _fail_msg += "当前为「全部走上游」模式，请检查上游代理是否可用，或切换为「智能分流」/「仅直连」后重试。"
        return False, _fail_msg
    if up_url and pmode != "direct":
        if pmode == "upstream":
            # upstream 的健康检查已经验证过经上游外网链路，不重复打一次
            pass
        else:
            ok_foreign, fmsg = test_upstream_foreign(up_url)
            log(("外网链路：" if ok_foreign else "⚠ 外网链路异常：") + fmsg)
    if not used_direct_fallback:
        clear_upstream_fallback()

    # 8) 客户端重启：自动模式只重开开启时已打开的抖音/哔哩哔哩，未打开的绝不主动弹出；手动模式不自动重开
    if has_douyin:
        cur_dy = _douyin_capture_state(cfg)
        if cur_dy["proxied_on_port"]:
            log("抖音已在自动保存模式运行")
        elif cur_dy["all"] > 0:
            if client_auto_reopen:
                log("检测到抖音已经打开（普通模式或旧端口），正在按客户端自动重启设置关闭并重开抖音…")
                ok_d, msg_d = restart_douyin(cfg, True, log, launch_if_missing=False)
                if ok_d and douyin_proxied_on_port(cfg):
                    log("抖音已自动重启并进入自动保存模式")
                else:
                    if not ok_d:
                        log("⚠ " + msg_d)
                    log("抖音自动重启没有成功；请关闭抖音后重新打开，或点首页「重新打开所选客户端」重试")
            elif cur_dy["proxied"] > 0:
                log("检测到抖音仍挂在旧端口/其它端口上；手动重启模式：不会自动重开抖音，请点首页「重新打开所选客户端」重连")
            else:
                log("检测到抖音已经打开（普通模式）；手动重启模式：不会自动重开抖音，请点首页「重新打开所选客户端」接入保存")
        else:
            if client_auto_reopen:
                log("抖音当前未打开；软件不会主动弹出抖音，你自己打开抖音时会自动切换为自动保存模式")
            else:
                log("抖音当前未打开；手动重启模式：不会自动弹出或接管抖音，打开后请点首页「重新打开所选客户端」接入保存")
    else:
        if douyin_setting_on:
            log("未检测到抖音程序，跳过抖音自动保存（网页视频/B站客户端保存不受影响）")
        else:
            log("抖音客户端自动保存已关闭，跳过抖音接管（网页视频/B站客户端保存不受影响）")

    # 9) 启动视频保存任务（网页视频 + 哔哩哔哩客户端日志监听）
    # 哔哩哔哩客户端不需要代理，开启时也【不】关闭/重开它：日志监听在 worker 启动后才读取新增日志，
    # 已打开的客户端会被直接接管，避免用户正在看的时候被强制关掉。
    bili_restart_errs = []
    if has_bili:
        try:
            bili_open_now = bool(get_bili_procs(cfg))
        except Exception:
            bili_open_now = False
        if bili_open_now:
            log("检测到哔哩哔哩客户端已经打开，日志监听会直接接管（不会关闭或重开客户端）")
        else:
            log("哔哩哔哩客户端当前未打开；不会主动弹出，打开后日志监听会自动保存视频")
    browser_names = []
    browser_waiting = []
    browser_restart_errs = []
    browser_errs = []
    worker_ok = True
    if browser_setting_on or has_bili:
        ok_w, wmsg = start_browser_worker(cfg, upstream, log)
        worker_ok = bool(ok_w)
        if not ok_w:
            log("⚠ " + wmsg)
            browser_errs.append(wmsg)
    if browser_setting_on:
        if not bkeys:
            log("未勾选或未安装可用的 Edge/Chrome，网页视频保存本次未启用")
        for key in bkeys:
            if browser_is_open(key) and browser_proxied_on_port(key, port):
                browser_names.append(BROWSER_NAMES[key])
                continue
            if browser_auto_reopen:
                if not browser_is_open(key):
                    browser_waiting.append(BROWSER_NAMES[key])
                    log(f"{BROWSER_NAMES[key]} 当前未打开；自动重启不会主动弹出浏览器，"
                        "你自己打开后可点「自动保存」页的「重新打开所选浏览器」接入保存")
                    continue
                log(f"检测到 {BROWSER_NAMES[key]} 已打开，正在按自动重启设置重开并接入保存…")
                ok_b, msg_b = restart_browser(cfg, key, True, log, exe=installed.get(key),
                                              launch_if_missing=False)
                if ok_b and browser_proxied_on_port(key, port):
                    browser_names.append(BROWSER_NAMES[key])
                elif ok_b:
                    browser_waiting.append(BROWSER_NAMES[key])
                    log(f"{BROWSER_NAMES[key]} 当前未打开；未主动弹出浏览器")
                else:
                    log("⚠ " + msg_b)
                    browser_errs.append(msg_b)
                    browser_restart_errs.append(msg_b)
        if browser_names:
            note = "（已保留原登录状态和标签页）" if browser_auto_reopen else ""
            log("网页视频保存已连接：" + "、".join(browser_names) + note)
        if not browser_names:
            if browser_waiting:
                log("浏览器当前未打开（" + "、".join(browser_waiting) + "）；自动重启不会主动弹出，"
                    "打开后请点「自动保存」页的「重新打开所选浏览器」接入保存")
            elif browser_restart_errs:
                log("浏览器自动重启没有成功；请点「自动保存」页的「重新打开所选浏览器」重试")
            elif bkeys and not browser_auto_reopen:
                log("手动重启模式：浏览器不会自动打开或重启；需要保存网页视频时，请点「自动保存」页的「重新打开所选浏览器」")
    else:
        log("网页视频保存已在设置中关闭" + ("，仅启用客户端自动保存" if (has_douyin or has_bili) else ""))

    bili_ok = False
    if has_bili:
        bili_ok, bmsg = ensure_bili_watcher(cfg, upstream, log)
        if bili_ok:
            log("哔哩哔哩客户端监听已开启（客户端保持普通联网，不经过代理）")
        else:
            log("⚠ " + bmsg)
            browser_errs.append(bmsg)

    browser_target_ok = bool(browser_setting_on and bkeys and worker_ok and
                             (not browser_auto_reopen or browser_names or
                              (browser_waiting and not browser_restart_errs)))
    if not worker_ok and not has_douyin:
        # 浏览器 / B站在没有下载 worker 时即使日志监听起来了也存不下视频，不能误报成功
        _cleanup_proxy(cfg, log)
        return False, ("视频保存任务没有成功启动：" + ("；".join(browser_errs[:2]) or "未知原因") +
                       "，已清理干净，系统未改动。")
    if not has_douyin and not browser_target_ok and not bili_ok:
        _cleanup_proxy(cfg, log)
        return False, ("视频保存任务没有成功启动：" + ("；".join(browser_errs[:2]) or "未知原因") +
                       "，已清理干净，系统未改动。")

    # 10) 后台守卫：自动重启模式下手动打开抖音时自动切到代理模式；手动重启模式不自动接管；按配置决定是否同时做服务崩溃恢复
    aux_ok = _ensure_aux(cfg, log, start_ts=capture_started_at)

    # 11) 仅在已有目标实际连上代理时短暂等待连接（抖音等待用户自己打开时不空等）
    conns = 0
    douyin_ready = bool(has_douyin and douyin_proxied_on_port(cfg))
    if douyin_ready or browser_names:
        for _ in range(8):
            time.sleep(0.7)
            conns = count_estab(port)
            if conns > 0:
                break
        if conns > 0:
            log(f"已有 {conns} 条连接连上视频保存服务")
        else:
            log("等待抖音/浏览器连上视频保存服务…")
    elif has_douyin:
        if client_auto_reopen:
            log("抖音尚未处于自动保存模式，不等待连接；你自己打开抖音后会自动接管")
        else:
            log("抖音尚未处于自动保存模式，不等待连接；手动重启模式：请点首页「重新打开所选客户端」")

    targets = []
    if douyin_ready:
        targets.append("抖音")
    if has_bili and bili_ok:
        targets.append("哔哩哔哩客户端")
    targets.extend(browser_names)
    if targets:
        final = "自动保存已开启：" + "、".join(targets) + "里播放的视频会自动保存"
        if has_douyin and not browser_names and browser_setting_on and not bkeys:
            final += "（浏览器部分未启用）"
    else:
        final = "自动保存已开启"
    if has_douyin and not douyin_ready:
        cur_dy = _douyin_capture_state(cfg)
        if cur_dy["all"] > 0:
            if client_auto_reopen:
                final += "；抖音自动重启没有成功，请关闭抖音后重新打开，或点首页「重新打开所选客户端」重试"
            else:
                final += "；手动重启模式：抖音当前已打开但未接入保存，请点首页「重新打开所选客户端」"
        else:
            if client_auto_reopen:
                final += "；抖音会自动等待：你自己打开抖音后自动启用保存（不会主动弹出抖音）"
            else:
                final += "；手动重启模式：抖音未打开；打开后请点首页「重新打开所选客户端」接入保存"
    if bili_restart_errs:
        final += "；哔哩哔哩客户端自动重启没有成功，请点首页「重新打开所选客户端」重试"
    if browser_setting_on and bkeys:
        if browser_restart_errs:
            final += "；浏览器自动重启失败，请点「自动保存」页的「重新打开所选浏览器」重试"
        elif browser_auto_reopen and browser_waiting and not browser_names:
            final += ("；浏览器当前未打开，不会主动弹出；打开后请点「自动保存」页的"
                      "「重新打开所选浏览器」接入保存")
        if not browser_auto_reopen and not browser_names:
            final += ("；手动重启模式：浏览器不会自动打开，需要保存网页视频时，请点「自动保存」页的"
                      "「重新打开所选浏览器」")
    if not aux_ok and (has_douyin or cfg.get("use_watchdog", True)):
        final += "；后台自动接管/恢复组件未启动，请查看日志"
    if up_url:
        final += "；外网站点会自动经外部网络代理访问"
    return True, final


def _own_background_pids(snap):
    """汇总快照里属于本软件的后台进程 PID（含仅监视抖音的守卫与旧端口残留 worker）。"""
    pids = []
    for key in ("watchdog_pids", "douyin_watcher_pids", "mitm_pids", "browser_worker_pids"):
        for pid in (snap or {}).get(key) or []:
            try:
                pid = int(pid)
            except Exception:
                continue
            if pid > 0 and pid not in pids:
                pids.append(pid)
    return pids


def background_shutdown_needed(snap):
    """退出界面时是否需要清理后台：含只有抖音监视守卫在跑、端口或进程被本软件占用等情况。"""
    s = snap or {}
    return bool(s.get("running") or s.get("mitm_pids") or s.get("watchdog_pids")
                or s.get("douyin_watcher_pids") or s.get("browser_worker_pids")
                or s.get("douyin_proxied") or s.get("browser_proxied") or s.get("proxy_risky"))


def _own_listener_ports(ports):
    busy = []
    for p in sorted(set(ports)):
        try:
            if port_listening(p) and _our_mitm_pid_on_port(p):
                busy.append(int(p))
        except Exception:
            continue
    return busy


def _scan_own_background_snapshot():
    """不依赖浏览器/客户端检测的轻量后台进程扫描：snapshot() 异常时退出清理仍能定位本软件后台。
    只匹配命令行带当前 DATA_DIR 的本软件 worker/守卫/网页视频脚本。"""
    out = {"mitm_pids": [], "mitm_worker_ports": [],
           "watchdog_pids": [], "douyin_watcher_pids": [], "browser_worker_pids": []}
    if psutil is None:
        return out
    data_norm = DATA_DIR.lower().replace("/", "\\")
    try:
        iterator = psutil.process_iter(["pid", "name", "cmdline"])
    except Exception:
        return out
    for p in iterator:
        try:
            info = p.info
            pid = int(info.get("pid") or 0)
            name = (info.get("name") or "").lower()
            if not pid or name in ("cmd.exe", "conhost.exe"):
                continue
            low = " ".join(info.get("cmdline") or []).lower().replace("/", "\\")
        except Exception:
            continue
        if not data_norm or data_norm not in low:
            continue
        if "worker_mitm.py" in low or ("mitmdump" in low and "capture_addon" in low):
            out["mitm_pids"].append(pid)
            mport = 0
            mm = re.search(r"--listen-port(?:=|\s+)(\d+)", low)
            if mm:
                try:
                    mport = int(mm.group(1))
                except Exception:
                    mport = 0
            out["mitm_worker_ports"].append({"pid": pid, "port": mport})
        elif "worker_guard.py" in low:
            if "--no-recover-service" in low:
                out["douyin_watcher_pids"].append(pid)
            else:
                out["watchdog_pids"].append(pid)
        elif "browser_worker.py" in low:
            out["browser_worker_pids"].append(pid)
    return out


def _snapshot_for_cleanup(cfg):
    """优先用完整 snapshot；其抛异常（如客户端检测故障）时退回轻量后台扫描，确保退出清理不静默失效。"""
    try:
        snap = snapshot(cfg)
        if isinstance(snap, dict):
            return snap
    except Exception:
        pass
    return _scan_own_background_snapshot()


def _listening_ports_for_pids(pids):
    """收集指定 PID 正在 TCP 监听的端口（用于补齐命令行未能解析出端口的旧 worker）。"""
    found = set()
    if psutil is None or not pids:
        return found
    try:
        pid_set = {int(x) for x in pids}
    except Exception:
        return found
    try:
        conns = psutil.net_connections(kind="tcp")
    except Exception:
        return found
    for c in conns:
        try:
            if (c.status == psutil.CONN_LISTEN and getattr(c, "pid", None) in pid_set
                    and c.laddr and getattr(c.laddr, "port", None)):
                found.add(int(c.laddr.port))
        except Exception:
            continue
    return found


def cleanup_background_processes(cfg, log=None):
    """兜底收尾：结束后台守卫、视频保存 worker、网页视频/哔哩哔哩 worker（含 yt-dlp/ffmpeg 子进程）
    并释放本软件监听的端口（包括旧端口残留 worker）。只处理属于本软件 DATA_DIR 的后台脚本与
    本软件自己的端口监听者，绝不结束其他程序。返回 (remaining_pids, busy_own_ports)。
    退出流程（shutdown_requested=True）还会清理全部已登记子进程（下载/证书/curl 等短进程）；
    正常停止自动保存时只清 background 类，绝不打断正在进行的链接下载。
    """
    log = log or (lambda s: None)
    ports = set()
    try:
        ports.add(int((cfg or {}).get("port", 8080)))
    except Exception:
        ports.add(8080)
    tracked_kinds = None if shutdown_requested() else ("background",)
    tracked_alive = cleanup_tracked_processes(kinds=tracked_kinds, log=log)

    def _collect(snap_obj):
        s = snap_obj or {}
        for it in s.get("mitm_worker_ports") or []:
            try:
                p2 = int(it.get("port") or 0)
                if p2 > 0:
                    ports.add(p2)
            except Exception:
                pass
        plist = _own_background_pids(s)
        for pid in plist:
            if pid not in pids:
                pids.append(pid)
        try:
            ports.update(_listening_ports_for_pids(plist))
        except Exception:
            pass

    snap = _snapshot_for_cleanup(cfg)
    pids = []
    _collect(snap)
    for pid in tracked_alive or []:
        try:
            pid = int(pid)
        except Exception:
            continue
        if pid > 0 and pid not in pids:
            pids.append(pid)
    busy = _own_listener_ports(ports)
    if not pids and not busy:
        try:
            _clear_bili_hb()
        except Exception:
            pass
        return [], []
    log("正在强制清理剩余后台进程与端口…")
    for pass_no in range(2):
        if pids:
            _kill_pids(pids, timeout=4.0 if pass_no == 0 else 2.5)
        for p2 in list(ports):
            try:
                if port_listening(p2) and _our_mitm_pid_on_port(p2):
                    _kill_mitm_listener_on_port(p2, timeout=2.5)
            except Exception:
                pass
        time.sleep(0.15)
        ta = cleanup_tracked_processes(kinds=tracked_kinds, log=log)
        snap2 = _snapshot_for_cleanup(cfg)
        pids = []
        _collect(snap2)
        for pid in ta or []:
            try:
                pid = int(pid)
            except Exception:
                continue
            if pid > 0 and pid not in pids:
                pids.append(pid)
        busy = _own_listener_ports(ports)
        if not pids and not busy:
            try:
                _clear_bili_hb()
            except Exception:
                pass
            return [], []
    # 给 Windows 进程退出/释放 socket 留一点最后缓冲时间，再复核一次
    t0 = time.time()
    while time.time() - t0 < 1.5:
        time.sleep(0.15)
        ta = cleanup_tracked_processes(kinds=tracked_kinds, log=log)
        snapf = _snapshot_for_cleanup(cfg)
        pids = []
        _collect(snapf)
        for pid in ta or []:
            try:
                pid = int(pid)
            except Exception:
                continue
            if pid > 0 and pid not in pids:
                pids.append(pid)
        busy = _own_listener_ports(ports)
        if not pids and not busy:
            break
    try:
        _clear_bili_hb()
    except Exception:
        pass
    return pids, busy


def _cleanup_proxy(cfg, log=None):
    """启动失败/停止时的彻底回滚：结束视频保存服务/自动恢复/保存任务，恢复抖音与浏览器普通联网，不碰外部代理。"""
    log = log or (lambda s: None)
    clear_upstream_fallback()
    try:
        kill_aux(True, include_browser_worker=True, cfg=cfg)
        snap = _snapshot_for_cleanup(cfg)
        if snap.get("mitm_pids"):
            _kill_pids(snap["mitm_pids"], timeout=4.0)
        if snap.get("browser_worker_pids"):
            _kill_pids(snap["browser_worker_pids"], timeout=3.0)
        _clear_bili_hb()
    except Exception:
        pass
    try:
        cleanup_background_processes(cfg, log)
    except Exception:
        pass
    try:
        port = int(cfg.get("port", 8080))
    except Exception:
        port = 8080
    try:
        if port_listening(port) and _our_mitm_pid_on_port(port):
            _kill_mitm_listener_on_port(port, timeout=3.0)
    except Exception:
        pass
    try:
        clean_system_proxy(port, log=log)
    except Exception:
        pass
    try:
        if get_douyin_proxied_procs(cfg):
            exe = cfg.get("douyin_exe") or ""
            if not os.path.isfile(exe):
                exe = ensure_douyin_exe(cfg) or exe
            if os.path.isfile(exe):
                restart_douyin(cfg, False, log, launch_if_missing=False)
    except Exception:
        pass
    try:
        restore_browsers_plain(cfg, log)
    except Exception:
        pass


def stop_mitm_only(cfg, log=None):
    log = log or (lambda s: None)
    snap = _snapshot_for_cleanup(cfg)
    if snap.get("mitm_pids"):
        log("正在停止视频保存服务…")
        _kill_pids(snap["mitm_pids"], timeout=4.0)
    try:
        _kill_mitm_listener_on_port(int(cfg.get("port", 8080)), timeout=3.0)
    except Exception:
        pass


def stop_capture(cfg, log=None, restart_douyin_plain=True, restore_browsers=True, close_douyin_on_exit=False):
    """关闭自动视频保存并把抖音与浏览器恢复普通联网。返回 (ok, message)。
    restart_douyin_plain / restore_browsers 设为 False 时只停后台服务，不关闭或重启用户已打开的应用
    （用于运行中应用设置：端口不变时可无缝复用，不会突然弹出新窗口）。
    close_douyin_on_exit=True 时（关闭软件退出）直接关闭抖音，不再以普通模式重新打开。
    """
    log = log or (lambda s: None)
    with _CAPTURE_WORKER_LOCK:
        # 与 start_browser_worker/ensure_browser_worker 同一把锁：保证停止动作完成后，
        # 并发中的旧自动恢复线程不可能再在锁外把 worker 拉起。
        clear_upstream_fallback()
        kill_aux(True, include_browser_worker=True, cfg=cfg)
        snap = _snapshot_for_cleanup(cfg)
        if snap.get("mitm_pids"):
            log("正在停止视频保存服务…")
            _kill_pids(snap["mitm_pids"], timeout=4.5)
        if snap.get("browser_worker_pids"):
            log("正在停止网页视频/哔哩哔哩保存任务…")
            _kill_pids(snap["browser_worker_pids"], timeout=3.5)
        _clear_bili_hb()
    try:
        port = int(cfg.get("port", 8080))
    except Exception:
        port = 8080
    t0 = time.time()
    while port_listening(port) and time.time() - t0 < 4.0:
        if _kill_mitm_listener_on_port(port, timeout=2.0):
            time.sleep(0.25)
            continue
        time.sleep(0.2)
    changed, notes = clean_system_proxy(port)
    for n in notes:
        log(n)
    errs = []
    dy_proxied = get_douyin_proxied_procs(cfg)
    if close_douyin_on_exit and bool(cfg.get("douyin_capture", True)):
        ok, msg = close_douyin(cfg, log)
        if not ok:
            errs.append("关闭抖音失败：" + msg)
    elif restart_douyin_plain and dy_proxied:
        exe = cfg.get("douyin_exe") or ""
        if not os.path.isfile(exe):
            found = ensure_douyin_exe(cfg)
            if found:
                exe = found
        if os.path.isfile(exe):
            ok, msg = restart_douyin(cfg, False, log, launch_if_missing=False)
            if not ok:
                errs.append("恢复抖音失败：" + msg)
    restored, berrs = ([], [])
    if restore_browsers:
        restored, berrs = restore_browsers_plain(cfg, log)
        if berrs:
            errs.extend(berrs)
    remaining, busy_ports = cleanup_background_processes(cfg, log)
    try:
        import proxy_transport as _pt
        if close_douyin_on_exit:
            _pt.close_all_bridges()
        else:
            _pt.close_idle_bridges()
    except Exception:
        pass
    cleanup_err = ""
    if remaining or busy_ports:
        bits = []
        if remaining:
            bits.append("进程 PID " + "、".join(str(x) for x in remaining))
        if busy_ports:
            bits.append("端口 " + "、".join(str(x) for x in busy_ports))
        cleanup_err = "后台未完全退出（" + "；".join(bits) + "）"
    if errs and cleanup_err:
        return False, "视频保存已停止，但恢复时出错：" + "；".join(errs[:2]) + "；" + cleanup_err
    if errs:
        return False, "视频保存已停止，但恢复时出错：" + "；".join(errs[:2])
    if cleanup_err:
        return False, "自动保存已停止，但" + cleanup_err
    extra = ("，浏览器已恢复普通联网：" + "、".join(restored)) if restored else ""
    return True, "自动保存已关闭，已恢复正常联网" + extra


def restart_capture_for_settings(old_cfg, new_cfg, log=None, with_outcome=False):
    """运行中应用新设置：只重启后台保存服务与自动恢复组件，不主动关闭或重启客户端（设置重启本身触发）。
    端口不变时，仍在运行的抖音/浏览器保持连接，新设置立即生效且不会弹出新窗口；
    端口变化时按客户端/浏览器各自的自动或手动重启设置处理；哔哩哔哩不依赖代理，不重复重开。

    with_outcome=True 时返回 (ok, msg, outcome)，outcome 取值：
      applied / rolled_back / stopped / cancelled。
      rolled_back 表示新设置启动失败但旧配置已恢复运行，调用方必须把磁盘配置与界面状态同步回滚到 old_cfg。"""
    log = log or (lambda s: None)

    def _ret(ok, msg, outcome):
        if with_outcome:
            return ok, msg, outcome
        return ok, msg

    if shutdown_requested():
        return _ret(False, "软件正在退出，已取消应用设置", "cancelled")
    try:
        old_port = int(old_cfg.get("port", 8080))
    except Exception:
        old_port = 8080
    old_proxied = []
    try:
        old_proxied = [k for k in ("edge", "chrome") if browser_proxied_on_port(k, old_port)]
    except Exception:
        pass
    old_sel = set()
    try:
        if old_cfg.get("browser_capture", True):
            old_sel = {b["key"] for b in selected_browsers(old_cfg)}
    except Exception:
        pass
    try:
        stop_capture(dict(old_cfg), log, restart_douyin_plain=False, restore_browsers=False)
    except Exception as e:
        log(f"停止旧保存服务时出错：{e}")
    ok, msg = start_capture(new_cfg, log)
    if not ok:
        # v5.0.3：旧服务已停、浏览器/抖音仍指向旧本地端口；新配置启动失败必须回滚，
        # 否则会留下指向死端口的代理导致浏览器/抖音直接断网。
        log("⚠ 新设置没有生效：" + str(msg or "未知原因"))
        if shutdown_requested():
            return _ret(False, str(msg or "新设置未生效"), "stopped")
        restored_ok, restored_msg = False, ""
        try:
            restored_ok, restored_msg = start_capture(dict(old_cfg), log)
        except Exception as e:
            restored_msg = repr(e)
        if restored_ok:
            log("已自动恢复原自动保存设置，浏览器与抖音保持可联网")
            return _ret(False, (str(msg or "新设置未生效") + "；已自动恢复原设置继续运行"), "rolled_back")
        try:
            _cleanup_proxy(old_cfg, log)
        except Exception:
            pass
        log("⚠ 原自动保存设置恢复失败（" + str(restored_msg or "未知原因") + "），已恢复普通联网")
        return _ret(False, (str(msg or "新设置未生效") + "；原自动保存未能恢复，已恢复普通联网"), "stopped")
    # 被用户取消勾选/关闭网页视频的浏览器要恢复普通联网；仍勾选且端口未变的保持连接、不重启窗口。
    try:
        new_sel = {b["key"] for b in selected_browsers(new_cfg)} if new_cfg.get("browser_capture", True) else set()
        need_plain = [k for k in old_proxied if k in old_sel and k not in new_sel]
        if need_plain:
            restore_browsers_plain(old_cfg, log, keys=need_plain)
        try:
            new_port = int(new_cfg.get("port", 8080))
        except Exception:
            new_port = old_port
        if (new_port != old_port and any(k in new_sel for k in old_proxied)
                and not bool(new_cfg.get("browser_auto_reopen", True))):
            log("保存端口已变化：已打开的浏览器仍指向旧端口，请点「自动保存」页的「重新打开所选浏览器」重新连接")
    except Exception:
        pass
    return _ret(ok, msg, "applied")


def emergency_restore(cfg, log=None):
    """恢复正常网络：杀视频保存/自动恢复/保存任务，清理异常系统代理，把抖音和浏览器恢复普通联网。"""
    log = log or (lambda s: None)
    clear_upstream_fallback()
    kill_aux(True, include_browser_worker=True, cfg=cfg)
    snap = snapshot(cfg)
    if snap.get("mitm_pids"):
        log("正在清理视频保存服务进程…")
        _kill_pids(snap["mitm_pids"], timeout=4.5)
    if snap.get("browser_worker_pids"):
        log("正在清理网页视频/哔哩哔哩保存任务…")
        _kill_pids(snap["browser_worker_pids"], timeout=3.5)
    _clear_bili_hb()
    try:
        port = int(cfg.get("port", 8080))
    except Exception:
        port = 8080
    t0 = time.time()
    while port_listening(port) and time.time() - t0 < 3.0:
        if _kill_mitm_listener_on_port(port, timeout=2.0):
            time.sleep(0.25)
            continue
        time.sleep(0.2)
    changed, notes = clean_system_proxy(port)
    for n in notes:
        log(n)
    pinfo = _classify_system_proxy(port)
    if pinfo.get("external") and pinfo.get("enabled"):
        log(f"检测到用户自己的外部代理（{pinfo.get('owner') or '本地代理'} {_redact_proxy_url(pinfo.get('upstream_url'))}），已保留未改动")
    if not changed and not pinfo.get("external"):
        log("系统代理检查：正常（未启用本地代理）")
    errs = []
    if get_douyin_proxied_procs(cfg):
        exe = cfg.get("douyin_exe") or ""
        if not os.path.isfile(exe):
            found = ensure_douyin_exe(cfg)
            exe = found or exe
        if os.path.isfile(exe):
            ok, msg = restart_douyin(cfg, False, log, launch_if_missing=False)
            if not ok:
                errs.append("重启抖音失败：" + msg)
    restored, berrs = restore_browsers_plain(cfg, log)
    if berrs:
        errs.extend(berrs)
    remaining, busy_ports = cleanup_background_processes(cfg, log)
    try:
        import proxy_transport as _pt
        _pt.close_idle_bridges()
    except Exception:
        pass
    if remaining or busy_ports:
        bits = []
        if remaining:
            bits.append("进程 PID " + "、".join(str(x) for x in remaining))
        if busy_ports:
            bits.append("端口 " + "、".join(str(x) for x in busy_ports))
        errs.append("后台未完全退出（" + "；".join(bits) + "）")
    if errs:
        return False, "已停止视频保存服务，但恢复时出错：" + "；".join(errs[:2])
    ok, code = test_direct_net(8)
    extra = ("，浏览器已恢复普通联网：" + "、".join(restored)) if restored else ""
    return True, ("已恢复：视频保存已停止，抖音与浏览器已恢复普通联网" + extra +
                  "；直连网络测试 " + ("通过 (200)" if ok else f"异常 ({code})"))


# ======================================================================
# 日志翻译 / 已保存列表
# ======================================================================
def read_autolog_tail(n=120):
    res = []
    try:
        # 只从文件末尾按字节读取（日志会持续追加，不能每次 readlines 整个文件）
        tail = _tail_file(AUTOLOG, 512 * 1024)
        for ln in tail.splitlines()[-n:]:
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    res.append(obj)
            except Exception:
                continue
    except Exception:
        pass
    return res


_EVENT_TEXT_EN = {
    "桌面端已保存同一视频，避免重复下载": "Already saved by the desktop app; skipping duplicate",
    "已用更高清晰度版本替换旧文件": "Replaced the old file with the higher-quality version",
    "已保存更高清晰度版本（旧视频已保留）": "Saved the higher-quality version (old video kept)",
    "已保存更高清晰度版本（旧版保留）": "Saved the higher-quality version (old version kept)",
    "抖音桌面端已保存，跳过重复下载": "Saved by Douyin desktop app; skipping duplicate",
    "该 YouTube 视频已保存，跳过重复下载": "This YouTube video is already saved; skipping duplicate",
    "同一视频已有相同或更高清晰度版本，跳过重复下载": "A same or higher-quality version already exists; skipping duplicate",
    "升级下载失败，已恢复旧视频": "Upgrade failed; old video restored",
    "升级下载失败，旧视频已保留为：": "Upgrade failed; old video kept as: ",
    "无法备份旧视频，已跳过升级：": "Could not back up the old video; upgrade skipped: ",
    "升级改为替换旧文件名失败（新旧版本都已保留）：": "Could not rename old file for replacement (both versions kept): ",
    "旧视频路径不在保存目录，跳过升级": "Old video is outside the save folder; upgrade skipped",
    "检测到更高清晰度，开始升级替换旧文件…": "Higher quality detected; upgrading and replacing old file…",
    "检测到更高清晰度，开始下载高清版（旧视频会保留）…": "Higher quality detected; downloading HD version (old video kept)…",
    "B站快速解析失败：": "Bilibili fast parse failed: ",
    "直连": "Direct",
    # 浏览器/网页视频 worker 常见错误（英文界面日志）
    "YouTube 要求登录/人机验证：请在浏览器登录 YouTube 后重新播放，或更换电脑上游代理的节点":
        "YouTube requires sign-in/captcha: sign in to YouTube in the browser and replay, or switch the computer's upstream proxy node",
    "YouTube 要求登录/人机验证：": "YouTube requires sign-in/captcha: ",
    "YouTube 临时人机验证未通过（已自动切换多种解析通道重试）：请先在本软件浏览器中打开该视频页停留几秒再重新播放，或更换电脑上游代理节点":
        "YouTube temporary bot check did not pass after automatic parser fallbacks: open the video page in this app's browser for a few seconds and replay, or switch the computer's upstream proxy node",
    "YouTube 临时人机验证未通过": "YouTube temporary bot check did not pass",
    "该页面暂不支持直接解析（等待媒体嗅探兜底或换用播放页）": "This page cannot be parsed directly (waiting for media sniffing fallback or use the playback page)",
    "站点拒绝访问（403）：请确认浏览器已登录/有权限，并重新播放视频": "Site denied access (403): confirm you are signed in / have permission in the browser and replay the video",
    "需要登录（401）：请先在浏览器登录该站点": "Sign-in required (401): sign in to this site in the browser first",
    "地区限制，当前代理出口不可播放该视频": "Region-restricted: this video cannot be played through the current proxy exit",
    "受 DRM 版权保护，无法保存": "DRM-protected content cannot be saved",
    "网络超时（检查电脑上游代理的节点或稍后重试）": "Network timeout (check the computer's upstream proxy node or try again later)",
    "外部网络代理连接失败（检查电脑上的上游代理是否已开启并连接）": "External network proxy connection failed (check that the computer's upstream proxy is running and connected)",
    "未知错误": "Unknown error",
    "便携运行环境缺少 yt-dlp": "Portable runtime is missing yt-dlp",
    "便携运行环境缺少 yt_dlp": "Portable runtime is missing yt_dlp",
    "B站解析结果异常": "Unexpected Bilibili parse result",
    "下载超时（超过 20 分钟）": "Download timed out (over 20 minutes)",
    "下载超时": "Download timed out",
    "流媒体下载失败": "Stream download failed",
    "直播录制已在设置中关闭": "Live recording is disabled in settings",
    "缺少 ffmpeg，无法录制直播流": "ffmpeg is missing; cannot record live streams",
    "未找到可录制的直播流地址": "No recordable live stream URL was found",
    "直播流录制超时": "Live recording timed out",
    "直播流录制失败：": "Live recording failed: ",
    "直播流录制结果不是有效视频": "Live recording did not produce a valid video",
    "直播流已结束或未收到媒体数据": "The live stream ended or sent no media data",
    "直播流长时间没有新数据，已停止录制": "No new live data arrived for a long time; recording stopped",
    "下载结果不是有效视频文件（可能被站点拦截或为广告分片）": "Download result is not a valid video file (blocked by the site or an ad segment)",
    "缺少媒体直链": "Missing direct media URL",
    "下载的视频不是有效视频文件": "Downloaded video is not a valid video file",
    "缺少视频或音频直链": "Missing video or audio direct URL",
    "缺少 ffmpeg，无法合并 YouTube 音视频": "ffmpeg is missing; cannot merge YouTube video and audio",
    "ffmpeg 合并失败：": "ffmpeg merge failed: ",
    "ffmpeg 合并超时": "ffmpeg merge timed out",
    "保存结果处理异常：": "Failed to finalize download: ",
    "合并结果不是有效视频（可能为分片流）": "Merged result is not a valid video (possibly segmented streams)",
    "原生解析返回异常": "Native parser returned an error",
    "下载失败": "Download failed",
    "服务端续传响应缺少 Content-Range": "Resume response from server is missing Content-Range",
    "服务端首次响应 206 但缺少有效 Content-Range": "Server's first response was 206 but lacked a valid Content-Range",
    "服务端返回的 Content-Range 未提供文件总长度": "Server's Content-Range did not provide the total file length",
    "服务器拒绝续传（HTTP 416），且无法确认下载完整性": "Server refused resume (HTTP 416) and download integrity cannot be confirmed",
    "服务器返回的数据超过声明长度": "Server sent more data than declared",
    "写入任务失败：": "Could not write task: ",
    "未知任务类型：": "Unknown task type: ",
    "下载服务器返回异常状态 ": "Download server returned abnormal status ",
    "下载没有进展（": "Download made no progress (",
    "下载被拒绝或服务异常：": "Download rejected or service error: ",
    "连续下载失败：": "Repeated download failures: ",
    "下载文件过小（": "Downloaded file too small (",
    "下载不完整（": "Download incomplete (",
    "文件超过 ": "File exceeds ",
    "续传位置不一致（": "Resume position mismatch (",
}
_EVENT_SITE_EN = {
    "B站": "Bilibili", "哔哩哔哩": "Bilibili", "bilibili": "Bilibili",
    "抖音": "Douyin", "网页视频": "Web video", "网页": "Web page", "网站": "Website",
    "百度": "Baidu", "好看视频": "Haokan", "百度好看": "Baidu Haokan",
    "百度视频": "Baidu Video", "百度百科": "Baidu Baike", "西瓜": "Xigua", "西瓜视频": "Xigua",
    "快手": "Kuaishou", "微博": "Weibo", "小红书": "Xiaohongshu",
    "腾讯视频": "Tencent Video", "爱奇艺": "iQIYI", "优酷": "Youku", "芒果TV": "Mango TV",
    "AcFun": "AcFun", "YouTube": "YouTube", "X": "X",
}
try:
    # 注册表里新增的站点也要能在英文界面正确显示，避免日志里残留中文站点名
    for _zh_name, _en_name in _site_registry.site_en_map().items():
        _EVENT_SITE_EN.setdefault(_zh_name, _en_name)
except Exception:
    pass


def _event_text_en(s):
    s = str(s or "")
    # 有些错误以 repr(异常) 形式进入日志（如 RuntimeError('...')）：剥掉外壳再查翻译表
    mw = re.match(r"^[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|TimeoutExpired)\((['\"])(.*)\1\)$", s, re.S)
    if mw:
        inner = mw.group(2).replace("\\'", "'").replace('\\"', '"').replace("\\\\", "\\")
        return _event_text_en(inner)
    if s in _EVENT_TEXT_EN:
        return _EVENT_TEXT_EN[s]
    m = re.match(r"^下载未完成（连接中断且重试次数已用完）(?::|：)?(.*)$", s)
    if m:
        tail = (m.group(1) or "").strip()
        return "Download incomplete (connection interrupted and retries exhausted)" + (": " + tail if tail else "")
    m = re.match(r"^文件超过 (.+) 上限$", s)
    if m:
        return "File exceeds %s" % m.group(1)
    m = re.match(r"^用户取消下载（文件约 (.+?)，超过 1 GB）$", s)
    if m:
        return "Download cancelled by user (file about %s, larger than 1 GB)" % m.group(1)
    m = re.match(r"^等待用户确认超时（文件约 (.+?)，超过 1 GB），已取消下载$", s)
    if m:
        return "Timed out waiting for user confirmation (file about %s, larger than 1 GB); download cancelled" % m.group(1)
    m = re.match(r"^已取消下载（文件约 (.+?)，超过 1 GB）$", s)
    if m:
        return "Download cancelled (file about %s, larger than 1 GB)" % m.group(1)
    m = re.match(r"^磁盘空间不足：还需要约 (.+?)，可用 (.+?)$", s)
    if m:
        return "Not enough disk space: about %s needed, %s free" % (m.group(1), m.group(2))
    if s == "磁盘空间不足：写入失败（磁盘已满）":
        return "Not enough disk space: write failed (disk full)"
    m = re.match(r"^下载文件过小（(\d+) 字节），可能被站点拒绝$", s)
    if m:
        return "Downloaded file too small (%s bytes), possibly rejected by the site" % m.group(1)
    m = re.match(r"^续传位置不一致（本地 (.+?)，服务端 (.+?)）$", s)
    if m:
        return "Resume position mismatch (local %s, server %s)" % (m.group(1), m.group(2))
    for zh, en in sorted(_EVENT_TEXT_EN.items(), key=lambda kv: -len(kv[0])):
        if zh.endswith(("：", "…", "（", " ")) and s.startswith(zh):
            s = en + s[len(zh):]
            break
    # 动态错误文本里残留的中文全角括号转成英文括号（正文内容不动）
    return s.replace("（", " (").replace("）", ")")


def _event_site_en(s, lang):
    s = str(s or "")
    if _norm_language(lang) == "zh":
        return s
    return _EVENT_SITE_EN.get(s, s)


def translate_event(ev, lang=None):
    lg = _i18n.normalize_language(_i18n.get_language() if lang is None else lang)
    en = (lg == "en")
    P = lambda zh, en_s: _i18n.pick(lg, zh, en_s)
    e = ev.get("event") or ""
    t = ev.get("t") or ""
    if e == "saved":
        mb = (ev.get("bytes") or 0) / 1048576.0
        if en:
            return f"[{t}] ✔ Saved: {ev.get('title') or ev.get('aweme_id')}  ({mb:.1f} MB, {ev.get('secs')}s)"
        return f"[{t}] ✔ 已保存：{ev.get('title') or ev.get('aweme_id')}  （{mb:.1f} MB，耗时 {ev.get('secs')}s）"
    if e == "skip-saved":
        return None
    if e == "fresh-h264":
        title = (ev.get("title") or "")[:34]
        return (f"[{t}] → Video found (H.264 original): {title}" if en
                else f"[{t}] → 发现视频（H.264 原片）：{title}")
    if e == "fresh-video":
        return (f"[{t}] → Playback started, reading original duration…" if en
                else f"[{t}] → 开始播放，解析原片时长…")
    if e == "matched":
        title = (ev.get("title") or "")[:34]
        why = _event_text_en(ev.get("why")) if en else ev.get("why")
        return (f"[{t}] → Original matched: {title} ({why})" if en
                else f"[{t}] → 匹配到原片：{title}（{why}）")
    if e == "unmatched":
        return (f"[{t}] ⚠ No catalog match (duration {ev.get('dur_ms')}ms); video info may still be loading" if en
                else f"[{t}] ⚠ 未匹配到目录（时长 {ev.get('dur_ms')}ms），可能视频信息还没加载完")
    if e == "failed":
        return (f"[{t}] ✖ Download failed: {ev.get('aweme_id')}  {str(ev.get('err') or '')[:120]}" if en
                else f"[{t}] ✖ 下载失败：{ev.get('aweme_id')}  {str(ev.get('err') or '')[:120]}")
    if e == "skip-large":
        title = (ev.get("title") or ev.get("aweme_id") or "")[:34]
        err = _event_text_en(ev.get("err")) if en else str(ev.get("err") or "")
        if en:
            return f"[{t}] ↷ Skipped large video: {title} — {err[:120]}"
        return f"[{t}] ↷ 已跳过大文件视频：{title} — {err[:120]}"
    if e == "addon-loaded":
        return (f"[{t}] ● Video capture component loaded (catalog: {ev.get('catalog')}, saved: {ev.get('saved')})" if en
                else f"[{t}] ● 视频保存组件已加载（目录 {ev.get('catalog')} 条，已保存 {ev.get('saved')} 条）")
    if e == "addon-error":
        return (f"[{t}] ✖ Add-on error: {str(ev.get('err') or '')[:160]}" if en
                else f"[{t}] ✖ 插件异常：{str(ev.get('err') or '')[:160]}")
    if e == "worker-error":
        return (f"[{t}] ✖ Worker thread error: {str(ev.get('err') or '')[:160]}" if en
                else f"[{t}] ✖ 工作线程异常：{str(ev.get('err') or '')[:160]}")
    if e == "browser-queued":
        site = _event_site_en(ev.get("site") or P("网页", "Web page"), lg)
        title = (ev.get("title") or ev.get("key") or "")[:44]
        return (f"[{t}] 🌐 Video detected ({site}): {title}" if en
                else f"[{t}] 🌐 识别到视频（{site}）：{title}")
    if e == "browser-start":
        site = _event_site_en(ev.get("site") or P("网页", "Web page"), lg)
        title = (ev.get("title") or "")[:44]
        return (f"[{t}] ↓ Preparing to save ({site}): {title}" if en
                else f"[{t}] ↓ 准备保存（{site}）：{title}")
    if e == "browser-live":
        site = _event_site_en(ev.get("site") or P("网页", "Web page"), lg)
        title = (ev.get("title") or "")[:44]
        mins = int(ev.get("minutes") or 0)
        unlimited = bool(ev.get("unlimited")) or mins <= 0
        if en:
            if unlimited:
                return f"[{t}] ● Live stream detected ({site}): {title} — recording until the stream ends (no time limit)"
            return f"[{t}] ● Live stream detected ({site}): {title} — recording up to {mins} min"
        if unlimited:
            return f"[{t}] ● 检测到直播流（{site}）：{title} — 开始录制（不限时，录到直播结束）"
        return f"[{t}] ● 检测到直播流（{site}）：{title} — 开始录制（最多 {mins} 分钟）"
    if e == "browser-saved":
        site = _event_site_en(ev.get("site") or P("网页", "Web page"), lg)
        sz = ev.get("size_text") or ""
        if not sz:
            sz = f"{(ev.get('bytes') or 0) / 1048576.0:.1f} MB"
        title = (ev.get("title") or "")[:40]
        return (f"[{t}] ✔ Saved ({site}): {title}  ({sz}, {ev.get('secs')}s)" if en
                else f"[{t}] ✔ 已保存（{site}）：{title}  （{sz}，耗时 {ev.get('secs')}s）")
    if e == "browser-failed":
        site = _event_site_en(ev.get("site") or P("网页", "Web page"), lg)
        title = (ev.get("title") or "")[:36]
        err = _event_text_en(ev.get("err")) if en else str(ev.get("err") or "")
        if en:
            return f"[{t}] ✖ Save failed ({site}): {title} — {err[:120]}"
        return f"[{t}] ✖ 保存失败（{site}）：{title} — {err[:120]}"
    if e == "browser-blocked":
        site = _event_site_en(ev.get("site") or P("网站", "Website"), lg)
        title = (ev.get("title") or "")[:36]
        err = _event_text_en(ev.get("err")) if en else str(ev.get("err") or "")
        if en:
            return f"[{t}] ⚠ Login/captcha required on {site}: {title} ({err[:80]})"
        return f"[{t}] ⚠ {site} 要求登录/人机验证：{title}（{err[:80]}）"
    if e == "browser-skip":
        site = _event_site_en(ev.get("site") or P("网页", "Web page"), lg)
        if en:
            why = _event_text_en(ev.get("why") or "Already saved by the desktop app; skipping duplicate")
            return f"[{t}] ↷ Skipped ({site}): {why}"
        why = str(ev.get("why") or "桌面端已保存同一视频，避免重复下载")
        return f"[{t}] ↷ 已跳过（{site}）：{why}"
    if e == "browser-cancelled":
        site = _event_site_en(ev.get("site") or P("网页", "Web page"), lg)
        title = (ev.get("title") or "")[:40]
        why = str(ev.get("why") or ("Cancelled by user" if en else "用户取消下载"))
        return (f"[{t}] ↷ Cancelled ({site}): {title} — {why[:100]}" if en
                else f"[{t}] ↷ 已取消（{site}）：{title} — {why[:100]}")
    if e == "browser-filtered":
        site = _event_site_en(ev.get("site") or P("网页", "Web page"), lg)
        why = str(ev.get("why") or ev.get("reason") or "")
        return (f"[{t}] ↷ Filtered candidate ({site}): {why[:100]}" if en
                else f"[{t}] ↷ 候选资源被过滤规则跳过（{site}）：{why[:100]}")
    if e == "browser-upgraded":
        site = _event_site_en(ev.get("site") or P("网页", "Web page"), lg)
        title = (ev.get("title") or "")[:40]
        if en:
            msg = _event_text_en(ev.get("msg") or "Replaced the old file with the higher-quality version")
            return f"[{t}] ↑ {msg} ({site}): {title}"
        msg = str(ev.get("msg") or "已用更高清晰度版本替换旧文件")
        return f"[{t}] ↑ {msg}（{site}）：{title}"
    if e == "browser-worker-started":
        if en:
            up = str(ev.get("upstream") or "Direct")
            up = "Direct" if up == "直连" else up
            return f"[{t}] ● Web video save worker started (network: {up})"
        return f"[{t}] ● 网页视频保存任务已启动（网络：{ev.get('upstream') or '直连'}）"
    if e == "tls-passthrough":
        host = str(ev.get("host") or "")[:80]
        return (f"[{t}] ↷ TLS passthrough: {host} (not decrypted)" if en
                else f"[{t}] ↷ TLS 透传直连：{host}（不拆证书）")
    if e == "hls-repair-saved":
        title = str(ev.get("title") or ev.get("file") or "")[:60]
        return (f"[{t}] ✔ HLS repaired: {title} ({ev.get('file') or ''})" if en
                else f"[{t}] ✔ HLS 修复成功：{title}（{ev.get('file') or ''}）")
    if e == "deep-sniff-hit":
        src = str(ev.get("source") or "page")[:20]
        title = str(ev.get("title") or ev.get("site") or ev.get("media_url") or "")[:70]
        return (f"[{t}] 🔍 Deep page sniff ({src}): {title}" if en
                else f"[{t}] 🔍 页面深度嗅探（{src}）：{title}")
    if e == "deep-sniff-diag":
        kind = str(ev.get("kind") or "")[:40]
        detail = str(ev.get("detail") or "")[:80]
        return (f"[{t}] 🔍 Deep page sniff detected: {kind} {detail}" if en
                else f"[{t}] 🔍 页面深度嗅探识别到：{kind} {detail}")
    if e == "deep-sniff-saved":
        title = str(ev.get("title") or ev.get("file") or "")[:70]
        return (f"[{t}] ✔ Deep capture saved: {title}" if en
                else f"[{t}] ✔ 页面深度捕获已保存：{title}")
    if e in ("browser-progress", "browser-addon-loaded"):
        return None
    if e in ("probe", "feed-ingested", "vreq", "video-seen"):
        return None
    return None


_UI_MSG_EN_EXACT = {
    "自动保存已开启": "Auto-save started",
    "自动保存已开启：": "Auto-save started: ",
    "自动保存已在运行": "Auto-save is already running",
    "自动保存已关闭，已恢复正常联网": "Auto-save stopped and normal networking restored",
    "已检测到网络代理变化并自动切换完成，请刷新当前网页继续播放":
        "Network proxy change detected and applied; refresh the current page to continue playback",
    "检测到外部网络代理已关闭，已切回直连保存，请刷新当前网页":
        "External proxy is now off; switched to direct saving — refresh the current page",
    "检测到外部网络代理不可用，已切回直连保存（国内站点可继续使用；海外站点暂不可用），请刷新当前网页":
        "External proxy is unavailable; switched to direct saving (domestic sites work, overseas sites are temporarily unavailable) — refresh the current page",
    "新网络代理不可用，已保留原网络路径并恢复自动保存，请刷新当前网页":
        "The new proxy is unavailable; kept the previous network path and restored auto-save — refresh the current page",
    "保存服务切换网络路径后没有运行，请重新点击开启":
        "The capture service is not running after switching networks; click Start again",
    "抖音客户端、B站客户端和网页视频自动保存都已关闭：请在「自动保存」页至少开启一项后再试。":
        "Douyin app, Bilibili app and web video auto-save are all off. Enable at least one on the Auto-save tab and try again.",
    "没有可用的保存目标：请在「自动保存」页的客户端和网页视频区勾选开启，或到「设置」识别客户端程序。":
        "No capture target is available: enable an app or browser in the Auto-save tab, or detect an app in Settings.",
    "没有可用的保存目标：没有检测到 Edge / Chrome 浏览器，请安装浏览器，或在「设置」手动选择客户端程序。":
        "No capture target is available: no Edge/Chrome browser was detected. Install a browser or select an app manually in Settings.",
    "没有可用的保存目标：请在「自动保存」页的网页视频区勾选已安装的 Edge/Chrome，或在「客户端自动保存」区开启客户端。":
        "No capture target is available: select an installed Edge/Chrome under Web video on the Auto-save tab, or enable an app under Desktop app auto-save.",
    "未找到抖音或哔哩哔哩客户端，且「自动保存」页里的网页视频已关闭：请到「设置」识别客户端，或在「自动保存」页勾选开启。":
        "Douyin and the Bilibili desktop app were not found and Web video is off on the Auto-save tab. Detect apps in Settings or enable it on the Auto-save tab.",
    "未找到抖音或哔哩哔哩客户端，也没有检测到 Edge / Chrome 浏览器。请安装浏览器，或在「设置」手动选择客户端程序。":
        "Douyin and the Bilibili desktop app were not found, and no Edge/Chrome browser was detected. Install a browser or select an app manually in Settings.",
    "没有可用的保存目标：请在「自动保存」页的网页视频区勾选 Edge/Chrome，或在「设置」识别抖音/哔哩哔哩客户端。":
        "No capture target is available: select Edge/Chrome under Web video on the Auto-save tab, or detect Douyin/Bilibili in Settings.",
    "安全证书已受信任": "Security certificate is trusted",
    "安全证书已自动安装并受信任": "Security certificate installed and trusted automatically",
    "HTTPS 自检通过 (200)": "HTTPS self-test passed (200)",
    "视频保存任务没有成功启动": "The web video save worker did not start",
    "哔哩哔哩日志监听没有启动（请检查 B站日志目录是否存在）":
        "Bilibili log watcher did not start (check that the Bilibili log folder exists)",
    "抖音没有成功启动，请手动打开一次抖音确认程序可用。":
        "Douyin did not start; open Douyin manually once to confirm the app works.",
    "未知原因": "unknown reason",
    "未知程序": "unknown program",
    "未检测到已打开的 Edge/Chrome；请先自行打开要抓取的浏览器，不会自动拉起未打开的浏览器":
        "No running Edge/Chrome window detected; open the browser you want to capture first (closed browsers are never launched automatically)",
    "未检测到已打开的抖音/哔哩哔哩客户端；请先自行打开要抓取的客户端，不会自动拉起未打开的客户端":
        "No running Douyin/Bilibili window detected; open the client you want to capture first (closed apps are never launched automatically)",
    "没有可重启的客户端：请先在「设置」识别抖音或哔哩哔哩客户端。":
        "No client to reopen: detect Douyin or the Bilibili app in Settings first.",
    "缺少 runtime\\python.exe": "Missing runtime\\python.exe",
    "找不到 certutil.exe": "certutil.exe not found",
    "等待安全警告确认超时": "Timed out waiting for the security warning confirmation",
    "缺失": "missing",
    "空": "empty",
}
_UI_MSG_EN_PREFIXES = (
    ("无法启动 certutil：", "Could not start certutil: "),
    ("安全证书自动安装失败（", "Automatic certificate installation failed ("),
    ("安全证书还没生成：", "Security certificate has not been generated yet: "),
    ("安全证书无法解析：", "Could not parse security certificate: "),
    ("找不到抖音程序：", "Douyin executable not found: "),
    ("启动抖音失败：", "Could not start Douyin: "),
    ("抖音没有成功启动，请手动打开一次抖音确认程序可用。", "Douyin did not start; open Douyin manually once to confirm the app works."),
    ("缺少下载脚本：", "Download script missing: "),
    ("无法打开浏览器下载日志：", "Could not open browser download log: "),
    ("启动视频保存任务失败：", "Could not start web video save worker: "),
    ("视频保存任务启动后退出：", "Web video save worker exited after starting: "),
    ("无法打开代理日志：", "Could not open proxy log: "),
    ("无法启动视频保存服务：", "Could not start the video capture service: "),
    ("便携运行环境不完整（请保留整个「缓存视频抓取软件」文件夹，不要只复制 exe）：缺少 ",
     "Incomplete portable runtime (keep the entire app folder, do not copy only the exe): missing "),
    ("视频保存服务没能在端口 ", "The video capture service could not start on port "),
    ("视频保存服务自检没通过（", "Video capture service self-test failed ("),
    ("恢复抖音失败：", "Could not restore Douyin: "),
    ("重启抖音失败：", "Could not restart Douyin: "),
    ("视频保存已停止，但恢复时出错：", "Video capture stopped, but restoring networking failed: "),
    ("已停止视频保存服务，但恢复时出错：", "Video capture service stopped, but restoring networking failed: "),
    ("自动保存已开启：", "Auto-save started: videos played in "),
    ("切换网络路径失败：", "Failed to switch network path: "),
    ("切换网络路径后视频保存任务没有启动：", "Web video save worker did not start after switching networks: "),
    ("已停止保存服务并恢复普通联网", "capture service stopped and normal networking restored"),
    ("已恢复：视频保存已停止，抖音与浏览器已恢复普通联网", "Recovered: video capture stopped and Douyin/browsers are back on normal networking"),
)
_UI_MSG_EN_SUBS = (
    ("缺少下载脚本：", "download script missing: "),
    ("重启抖音失败：", "could not restart Douyin: "),
    ("恢复抖音失败：", "could not restore Douyin: "),
    ("启动抖音失败：", "could not start Douyin: "),
    ("找不到抖音程序：", "Douyin executable not found: "),
    ("恢复浏览器失败：", "could not restore browsers: "),
    ("无法启动 certutil：", "could not start certutil: "),
    ("无法打开浏览器下载日志：", "could not open browser download log: "),
    ("启动视频保存任务失败：", "could not start web video save worker: "),
    ("视频保存任务启动后退出：", "web video save worker exited after starting: "),
    ("视频保存服务（端口 ", "video capture service (port "),
    ("普通模式", "normal mode"),
    ("HTTPS 自检返回 空", "HTTPS self-test returned empty"),
    ("HTTPS 自检返回 ", "HTTPS self-test returned "),
    ("HTTPS 自检失败：", "HTTPS self-test failed: "),
    ("异常 (空)", "failed (empty)"),
    ("系统找不到指定的文件。", "The system cannot find the file specified."),
    ("文件不存在", "File not found"),
    ("拒绝访问。", "Access is denied."),
    ("另一个程序正在使用此文件，进程无法访问。", "The process cannot access the file because it is being used by another process."),
    ("由于目标计算机积极拒绝，无法连接。", "No connection could be made because the target machine actively refused it."),
    ("，已清理干净，系统和抖音/浏览器都没动。", "; everything was cleaned up and nothing on the system, Douyin or browsers was changed."),
    ("，已清理干净，系统未改动。", "; everything was cleaned up and the system was not changed."),
    (",已清理干净，系统未改动。", "; everything was cleaned up and the system was not changed."),
    ("；外网站点会自动经外部网络代理访问", "; overseas sites will use the network proxy automatically"),
    ("；抖音会自动等待：你自己打开抖音后自动启用保存（不会主动弹出抖音）",
     "; Douyin is waiting: open Douyin yourself and auto-save will start automatically (this app will not launch Douyin)"),
    ("；抖音自动重启没有成功，请关闭抖音后重新打开，或点首页「重新打开所选客户端」重试",
     "; Douyin auto-reopen failed; close and reopen Douyin, or click \"Reopen selected clients\" on the Auto-save tab to retry"),
    ("；抖音自动重启没有成功，请点首页「重新打开所选客户端」重试",
     "; Douyin auto-reopen failed; click \"Reopen selected clients\" on the Auto-save tab to retry"),
    ("；手动重启模式：抖音当前已打开但未接入保存，请点首页「重新打开所选客户端」",
     "; manual reopen mode: Douyin is open but not connected; click \"Reopen selected clients\" on the Auto-save tab"),
    ("；手动重启模式：打开抖音后请点首页「重新打开所选客户端」接入保存",
     "; manual reopen mode: after opening Douyin, click \"Reopen selected clients\" on the Auto-save tab to connect"),
    ("；手动重启模式：抖音未打开；打开后请点首页「重新打开所选客户端」接入保存",
     "; manual reopen mode: Douyin is not running; open it and click \"Reopen selected clients\" on the Auto-save tab to connect"),
    ("；哔哩哔哩客户端自动重启没有成功，请点首页「重新打开所选客户端」重试",
     "; Bilibili app auto-reopen failed; click \"Reopen selected clients\" on the Auto-save tab to retry"),
    ("；抖音当前已打开但未处于自动保存状态（普通模式或旧端口），关闭后重新打开会自动启用保存",
     "; Douyin is open but not in capture mode (normal mode or old port); close and reopen it to enable auto-save"),
    ("；检测到抖音当前不是自动保存状态（普通模式或旧端口），关闭后重新打开会自动启用保存",
     "; Douyin is currently not in capture mode (normal mode or old port); close and reopen it to enable auto-save"),
    ("；浏览器自动重启失败，请点「自动保存」页的「重新打开所选浏览器」重试",
     "; browser auto-reopen failed; click \"Reopen selected browsers\" on the Auto-save tab to retry"),
    ("；手动重启模式：浏览器不会自动打开，需要保存网页视频时，请点「自动保存」页的「重新打开所选浏览器」",
     "; manual reopen mode: browsers are not opened automatically; to capture web video, click \"Reopen selected browsers\" on the Auto-save tab"),
    ("；浏览器当前未打开，不会主动弹出；打开后请点「自动保存」页的「重新打开所选浏览器」接入保存",
     "; browser is not running and was not launched automatically; open it yourself, then click \"Reopen selected browsers\" on the Auto-save tab to connect"),
    ("手动重启模式：浏览器不会自动打开或重启；需要保存网页视频时，请点「自动保存」页的「重新打开所选浏览器」",
     "Manual reopen mode: browsers are not opened or restarted automatically; to capture web video, click \"Reopen selected browsers\" on the Auto-save tab"),
    ("浏览器自动重启没有成功；请点「自动保存」页的「重新打开所选浏览器」重试",
     "Browser auto-reopen did not succeed; click \"Reopen selected browsers\" on the Auto-save tab to retry"),
        ("；后台自动接管/恢复组件未启动，请查看日志",
     "; background takeover/recovery component did not start; check the log"),
    ("保存端口已变化：已打开的浏览器仍指向旧端口，请点「自动保存」页的「重新打开所选浏览器」重新连接",
     "Save port changed: open browsers still point to the old port; click \"Reopen selected browsers\" on the Auto-save tab to reconnect"),
    ("抖音客户端自动保存已关闭，跳过抖音接管", "Douyin app auto-save is off; skipping Douyin capture"),
    ("抖音客户端自动保存已关闭，正在把抖音恢复为普通联网…", "Douyin app auto-save is off; restoring Douyin to normal networking…"),
    ("；打开抖音时会自动启用保存", "; auto-save turns on automatically when you open Douyin"),
    ("里播放的视频会自动保存", " are saved automatically"),
    ("（浏览器部分未启用）", " (browser capture not enabled)"),
    ("；直连网络测试 ", "; direct network test "),
    ("通过 (200)", "passed (200)"),
    ("异常 (", "failed ("),
    ("，浏览器已恢复普通联网：", "; browsers restored to normal networking: "),
    ("，已恢复正常联网", ", normal networking restored"),
    ("，已清理干净", ", cleaned up"),
    ("端口 ", "port "),
    (" 已被其他程序占用，请到「设置」换一个端口。", " is in use by another program; choose another port in Settings."),
    (" 失败：", " failed: "),
    (" 已启动（", " started ("),
    (" 启动超时或没有带上视频保存参数（", " start timed out or did not apply capture parameters ("),
    ("退出码 ", "exit code "),
    (" 浏览器", " browser"),
    ("；", "; "),
    ("、", ", "),
    ("（", " ("),
    ("）", ")"),
    ("：", ": "),
)
_UI_MSG_RE_BROWSER = (
    (re.compile(r"启动 (Edge|Chrome) 失败："), r"Could not start \1: "),
    (re.compile(r"未找到 (Edge|Chrome) 浏览器"), r"\1 browser not found"),
    (re.compile(r"网页视频保存没有成功启动：(.+?)，已清理干净，系统未改动。"),
     r"Web video capture did not start: \1; everything was cleaned up and the system was not changed."),
    (re.compile(r"视频保存任务没有成功启动：(.+?)，已清理干净，系统未改动。"),
     r"Video save worker did not start: \1; everything was cleaned up and the system was not changed."),
    (re.compile(r"视频保存服务没能在端口 (\d+) 启动，已清理干净，系统和抖音/浏览器都没动。"),
     r"The video capture service could not start on port \1; everything was cleaned up and nothing on the system, Douyin or browsers was changed."),
    (re.compile(r"视频保存任务启动后退出："),
     r"Web video save worker exited after starting: "),
    (re.compile(r"错误信息："), r"Error details: "),
    (re.compile(r"已在运行"), r"already running"),
)


def localize_ui_message(msg, lang=None):
    """把 core 返回给界面的状态/错误消息按语言转换（默认中文原样返回，保持全部旧测试不变）。"""
    lg = _i18n.get_language() if lang is None else _i18n.normalize_language(lang)
    s = str(msg or "")
    if lg != "en" or not s:
        return s
    if s in _UI_MSG_EN_EXACT:
        return _UI_MSG_EN_EXACT[s]
    out = s
    if out.startswith("自动保存已开启："):
        _rest = out[len("自动保存已开启："):]
        _marker = "里播放的视频会自动保存"
        if _marker in _rest:
            _tg, _tail = _rest.split(_marker, 1)
            _tmap = {"抖音": "Douyin", "哔哩哔哩客户端": "Bilibili app", "Edge": "Edge", "Chrome": "Chrome"}
            _parts = [_tmap.get(x.strip(), x.strip()) for x in _tg.split("、") if x.strip()]
            out = ("Auto-save started: videos played in " + ", ".join(_parts)
                   + " are saved automatically" + _tail)
        else:
            out = "Auto-save started: " + _rest
    for zh, en in _UI_MSG_EN_EXACT.items():
        if zh in out and zh not in ("未知原因", "未知程序", "缺失", "空", "自动保存已在运行"):
            out = out.replace(zh, en)
    out = out.replace("未知原因", "unknown reason").replace("未知程序", "unknown program")
    for pat, repl in _UI_MSG_RE_BROWSER:
        out = pat.sub(repl, out)
    for _pass in range(4):
        _changed = False
        for zh, en in _UI_MSG_EN_PREFIXES:
            if out.startswith(zh):
                out = en + out[len(zh):]
                _changed = True
                break
        if not _changed:
            break
    for zh, en in _UI_MSG_EN_SUBS:
        out = out.replace(zh, en)
    # 去掉英文模式残留的“，、；：（）”中文标点（路径中的中文不动，仅标点）
    out = out.replace("，", ", ").replace("；", "; ").replace("：", ": ").replace("（", " (").replace("）", ")")
    return out


def list_saved_videos(save_dir, limit=None):
    """按修改时间倒序返回保存目录里的视频：dict(name,path,size,mtime,title)。"""
    items = []
    try:
        with os.scandir(save_dir) as it:
            for de in it:
                try:
                    if not de.is_file():
                        continue
                    low = de.name.lower()
                    if not low.endswith((".mp4", ".mov", ".mkv", ".flv", ".ts")):
                        continue
                    if de.name.startswith("."):
                        continue
                    st = de.stat()
                    stem = os.path.splitext(de.name)[0]
                    title = stem
                    # 去掉末尾的下载器 ID：短哈希/BV 号（6–12 位）或抖音等长数字作品 ID（13–25 位）
                    m = re.match(r"^(.*)_([0-9A-Za-z]{6,12}|\d{13,25})$", stem)
                    if m and m.group(1).strip():
                        title = m.group(1).strip()
                    items.append({"name": de.name, "path": de.path, "size": st.st_size,
                                  "mtime": st.st_mtime, "title": title})
                except Exception:
                    continue
    except Exception:
        pass
    items.sort(key=lambda x: x["mtime"], reverse=True)
    if limit:
        items = items[:limit]
    return items


def _norm_url_trailing(u):
    return u.rstrip(".,;!?，。；！？、)]）】」』\"'")


def _is_bare_video_host(host):
    host = (host or "").lower().rstrip(".")
    if not host:
        return False
    if host.startswith("www.") and host.count(".") >= 2:
        return True
    return any(host == d or host.endswith("." + d) for d in _BARE_VIDEO_DOMAINS)


def _iter_extracted_urls(text):
    """按出现顺序提取 http(s) 链接；如果没有带协议头的链接，再兼容不带协议头的常见视频网址。"""
    if not text:
        return
    s = str(text)
    seen = set()
    found_scheme = False
    for m in _URL_RE.finditer(s):
        u = _norm_url_trailing(m.group(0))
        if u.lower().startswith("https://"):
            u = "https://" + u[8:]
        elif u.lower().startswith("http://"):
            u = "http://" + u[7:]
        if u and u not in seen:
            found_scheme = True
            seen.add(u)
            yield u
    if found_scheme:
        return
    for m in _BARE_URL_RE.finditer(s):
        host = (m.group(1) or "").lower().rstrip(".")
        if not _is_bare_video_host(host):
            continue
        u = _norm_url_trailing("https://" + m.group(0))
        if not u or u in seen:
            continue
        try:
            host2 = (urllib.parse.urlparse(u).hostname or "").lower()
        except Exception:
            continue
        if not _is_bare_video_host(host2):
            continue
        seen.add(u)
        yield u


def extract_url(text):
    if not text:
        return None
    for u in _iter_extracted_urls(text):
        return u
    return None


def extract_douyin_url(text):
    if not text:
        return None
    for u in _iter_extracted_urls(text):
        try:
            host = (urllib.parse.urlparse(u).hostname or "").lower()
        except Exception:
            continue
        if not any(host == d or host.endswith("." + d) for d in ("douyin.com", "iesdouyin.com")):
            continue
        low = u.lower()
        has_aweme = False
        try:
            has_aweme = bool(_douyin_share.douyin_aweme_id(u))
        except Exception:
            has_aweme = False
        if ("v.douyin.com/" in low or "/video/" in low or "/note/" in low
                or "/share/video/" in low or "/slides/" in low or has_aweme):
            return u
    return None


def sanitize_filename(s, n=60):
    s = re.sub(r"[\x00-\x1f\x7f]", " ", s or "")
    s = re.sub(r'[\\/:*?"<>|]', "", s)
    s = re.sub(r"\.{2,}", ".", s)
    s = re.sub(r"\s+", " ", s).strip(" .")[:n].strip(" .")
    if not s:
        return "视频"
    if re.match(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", s, re.I):
        s = "_" + s
    return s


# ======================================================================
# v4.0.0 运行期文件：下载历史档案 / 保存队列暂停 / 开播监控名单
# ======================================================================
HISTORY_FILE = os.path.join(CAPTURE_ROOT, "download_history.jsonl")
HUB_STATE_FILE = os.path.join(CAPTURE_ROOT, "hub_state.json")
QUEUE_PAUSE_FILE = os.path.join(CAPTURE_ROOT, "queue_pause.json")
LIVE_WATCH_FILE = os.path.join(CAPTURE_ROOT, "live_watch.json")
HISTORY_MAX_ENTRIES = 3000
_HISTORY_LOCK = threading.RLock()


def history_path(path=None):
    return path or HISTORY_FILE


def redact_history_url(u, limit=300):
    """历史档案里的链接只保留 协议://主机/路径（去掉查询串与锚点，避免签名/token 落盘）。"""
    s = str(u or "").strip()
    if not s:
        return ""
    try:
        p = urllib.parse.urlsplit(s)
        if p.scheme and p.netloc:
            return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, "", ""))[:limit]
    except Exception:
        pass
    return s.split("?", 1)[0].split("#", 1)[0][:limit]


def append_download_history(rec, path=None):
    """追加一条下载历史（JSONL，自动裁剪到最近 HISTORY_MAX_ENTRIES 条）。失败不抛异常，返回是否写入。"""
    path = history_path(path)
    if not isinstance(rec, dict):
        return False
    if not runtime_feature_on("capture_history", True):
        return False
    item = dict(rec)
    item.setdefault("ts", time.time())
    item.setdefault("status", "saved")
    if "url" in item:
        item["url"] = redact_history_url(item.get("url"))
    try:
        with _HISTORY_LOCK:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
            _trim_history_locked(path)
        return True
    except Exception:
        return False


def _trim_history_locked(path, max_entries=None):
    max_entries = HISTORY_MAX_ENTRIES if max_entries is None else int(max_entries)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        if len(lines) <= max_entries + max(20, int(max_entries * 0.2)):
            return
        keep = lines[-max_entries:]
        tmp = _atomic_tmp_name(path)
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.writelines(keep)
            os.replace(tmp, path)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
    except Exception:
        pass


def load_download_history(limit=200, path=None):
    """读取下载历史（按时间倒序，最新在前）；文件缺失/损坏返回 []。"""
    path = history_path(path)
    out = []
    try:
        limit = int(limit)
    except Exception:
        limit = 200
    if limit <= 0:
        return []
    try:
        with _HISTORY_LOCK:
            if not os.path.isfile(path):
                return []
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
        for ln in reversed(lines):
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
            except Exception:
                continue
            if isinstance(obj, dict):
                out.append(obj)
            if len(out) >= max(0, int(limit)):
                break
    except Exception:
        return out
    return out


def clear_download_history(path=None):
    path = history_path(path)
    try:
        with _HISTORY_LOCK:
            if os.path.exists(path):
                os.remove(path)
        return True
    except Exception:
        return False


def capture_record_key(rec):
    """记录唯一键（文件|时间戳|标题）；ts 统一按 float 字符串比较，兼容 JSON 里 int/float 混写。"""
    if not isinstance(rec, dict):
        return ""
    try:
        ts = float(rec.get("ts") or 0.0)
    except Exception:
        ts = 0.0
    return "%s|%s|%s" % (rec.get("file") or "", ts, rec.get("title") or "")


def delete_capture_records(keys, path=None):
    """按唯一键删除识别记录（只改 history 索引，不删除本地视频文件）；返回删除条数，失败返回 -1。"""
    want = {str(k) for k in (keys or []) if str(k or "")}
    if not want:
        return 0
    path = history_path(path)
    removed = 0
    try:
        with _HISTORY_LOCK:
            if not os.path.isfile(path):
                return 0
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            keep = []
            for ln in lines:
                s = ln.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except Exception:
                    keep.append(ln if ln.endswith("\n") else ln + "\n")
                    continue
                if isinstance(obj, dict) and capture_record_key(obj) in want:
                    removed += 1
                    continue
                keep.append(ln if ln.endswith("\n") else ln + "\n")
            if removed:
                tmp = _atomic_tmp_name(path)
                try:
                    with open(tmp, "w", encoding="utf-8") as f:
                        f.writelines(keep)
                    _replace_retry(tmp, path)
                except Exception:
                    try:
                        if os.path.exists(tmp):
                            os.remove(tmp)
                    except Exception:
                        pass
                    return -1
        return removed
    except Exception:
        return -1


# ----------------------------------------------------------------------
# v4.8.0 任意页面手动深度嗅探：一次性授权 + 走抓流代理启动新窗口
# ----------------------------------------------------------------------
def arm_deep_sniff_url(url, ttl=1800):
    """给指定 URL 的域名写入一次性深度嗅探授权（默认 30 分钟），返回 (ok, host, msg)。"""
    try:
        u = urllib.parse.urlparse(str(url or "").strip())
        host = (u.hostname or "").strip().lower().rstrip(".")
        if u.scheme not in ("http", "https") or not host or "." not in host:
            return False, "", "请输入完整的 http/https 网页链接"
        if host in ("localhost", "127.0.0.1", "::1") or re.fullmatch(r"[0-9.]+", host):
            return False, "", "不支持对本机或纯 IP 地址开启深度嗅探"
        now = time.time()
        data = {}
        if os.path.isfile(DEEP_SNIFF_ONCE_FILE):
            try:
                with open(DEEP_SNIFF_ONCE_FILE, "r", encoding="utf-8") as f:
                    j = json.load(f)
                if isinstance(j, dict):
                    data = {str(k).lower(): float(v) for k, v in j.items()
                            if str(k).strip() and float(v or 0) > now}
            except Exception:
                data = {}
        data[host] = now + max(60, min(int(ttl or 1800), 24 * 3600))
        try:
            os.makedirs(CAPTURE_ROOT, exist_ok=True)
            tmp = _atomic_tmp_name(DEEP_SNIFF_ONCE_FILE)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            _replace_retry(tmp, DEEP_SNIFF_ONCE_FILE)
        except Exception as e:
            return False, host, "写入一次性深度嗅探授权失败：%s" % e
        return True, host, ""
    except Exception as e:
        return False, "", "解析链接失败：%s" % e


def open_url_for_deep_sniff(cfg, url, log=None):
    """把任意页面交给已配置抓流代理的 Edge/Chrome 新窗口打开（不关闭、不抢占现有窗口）。
    返回 (ok, message)。要求自动保存正在运行且至少一个所选浏览器已走本软件代理。"""
    log = log or (lambda s: None)
    u = str(url or "").strip()
    if not re.match(r"^https?://", u, re.I):
        return False, "请输入完整的 http/https 网页链接"
    _armed, _ahost, _amsg = arm_deep_sniff_url(u)
    if not _armed:
        return False, _amsg or "无法授权该页面深度嗅探"
    cfg = cfg or {}
    try:
        if not snapshot(cfg).get("running"):
            return False, "请先回到首页点「开启自动保存」，再使用深度嗅探打开页面"
    except Exception:
        pass
    port = int(cfg.get("port", 8080))
    browsers = selected_browsers(cfg)
    if not browsers:
        return False, "「自动保存」页的网页视频未启用或未选择 Edge/Chrome，无法打开深度嗅探页面"
    open_browsers = [b for b in browsers if browser_is_open(b["key"])]
    proxied_open = [b for b in open_browsers if browser_proxied_ours(b["key"], port)]
    if proxied_open:
        pick = proxied_open[0]
    elif open_browsers:
        pick = open_browsers[0]
        return False, (f"检测到 {pick['name']} 正在运行但没有走本软件抓流服务；"
                       "请到「自动保存」页点「重新打开所选浏览器」后重试（不会自动打开其他浏览器）")
    else:
        # 用户明确点击“打开深度嗅探页面”且当前没有任何浏览器窗口：只启动所选列表里的第一个浏览器，绝不同时拉起两个
        pick = browsers[0]
    try:
        if pick in open_browsers:
            # 已走代理的浏览器进程：再启动一次 exe 并带 URL，会把新窗口/标签交给现有进程（继承其代理参数）
            args = [pick["exe"], "--new-window", u]
            log("正在已走抓流服务的 %s 中新开深度嗅探窗口…" % pick["name"])
        else:
            args = [pick["exe"], f"--proxy-server=http://{PROXY_HOST}:{port}", "--disable-quic",
                    "--new-window", u]
            log("正在启动 %s 打开深度嗅探页面（%s）…" % (pick["name"], pick["key"]))
        _spawn_process(args, allow_shutdown=False, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=CREATE_NO_WINDOW, close_fds=True)
    except Exception as e:
        return False, "打开浏览器失败：%s" % e
    return True, "已用 %s 打开页面；本页正在深度嗅探（30 分钟内同域名自动生效）" % pick["name"]


# ----------------------------------------------------------------------
# v4.7.0 识别记录：规整 / 过滤 / 直播回看分组 / 缩略图预览
# ----------------------------------------------------------------------
def _short_size_text(n):
    try:
        n = float(n)
    except Exception:
        return ""
    if n >= 1048576:
        return "%.1f MB" % (n / 1048576.0)
    if n >= 1024:
        return "%.0f KB" % (n / 1024.0)
    return "%d B" % int(n)


def capture_kind_group(rec):
    """把记录 kind 归为界面分组：live（直播回看）/ link（链接下载）/ web（网页/客户端）。"""
    if not isinstance(rec, dict):
        return "web"
    k = str(rec.get("kind") or "").strip().lower()
    if k == "live" or rec.get("live"):
        return "live"
    if k == "link":
        return "link"
    return "web"


def normalize_capture_record(rec):
    """规整一条历史记录（不修改原 dict）：补齐 status/ts/字符串字段，兼容旧版本没有 status 的记录。"""
    if not isinstance(rec, dict):
        return None
    out = dict(rec)
    st = str(out.get("status") or "").strip().lower()
    out["status"] = st or "saved"
    try:
        out["ts"] = float(out.get("ts") or 0.0)
    except Exception:
        out["ts"] = 0.0
    for k in ("title", "site", "kind", "file", "url", "err", "why"):
        if out.get(k) is None:
            out[k] = ""
        elif not isinstance(out.get(k), str):
            out[k] = str(out.get(k))
    try:
        out["bytes"] = int(out.get("bytes") or 0)
    except Exception:
        out["bytes"] = 0
    if not out.get("title") and out.get("file"):
        out["title"] = os.path.basename(out["file"])
    return out


def load_capture_records(limit=800, path=None):
    """读取并规整识别/下载记录（最新在前），过滤坏行；缺失返回 []。"""
    rows = load_download_history(limit=limit, path=path)
    out = []
    for r in rows:
        nr = normalize_capture_record(r)
        if nr is not None:
            out.append(nr)
    return out


def filter_capture_records(records, query="", site="", kind="", status="", days=0, now=None):
    """按关键词/站点/类型/状态/最近天数过滤识别记录（纯函数，供 GUI 与单测使用）。

    kind: ''/all=全部；live=直播回看；link=链接下载；web=网页/客户端；其余按 kind 原值精确匹配。
    status: ''/all=全部；saved=已保存（旧记录缺省也视为已保存）；failed=失败；skipped=跳过。
    days: 0/None=不限；>0 只保留最近 N 天（按 ts）。
    """
    q = str(query or "").strip().casefold()
    want_site = str(site or "").strip().casefold()
    if want_site in ("all", "*", "全部"):
        want_site = ""
    want_kind = str(kind or "").strip().lower()
    if want_kind in ("all", "*", "全部"):
        want_kind = ""
    want_status = str(status or "").strip().lower()
    if want_status in ("all", "*", "全部"):
        want_status = ""
    try:
        days_n = float(days or 0)
    except Exception:
        days_n = 0.0
    cutoff = None
    if days_n > 0:
        base_now = time.time() if now is None else float(now)
        cutoff = base_now - days_n * 86400.0
    out = []
    for raw in records or []:
        rec = normalize_capture_record(raw)
        if rec is None:
            continue
        if cutoff is not None and rec["ts"] and rec["ts"] < cutoff:
            continue
        if cutoff is not None and not rec["ts"]:
            continue
        if want_site and want_site not in rec["site"].casefold():
            continue
        if want_kind:
            if want_kind == "live":
                if capture_kind_group(rec) != "live":
                    continue
            elif want_kind == "link":
                if capture_kind_group(rec) != "link":
                    continue
            elif want_kind == "web":
                if capture_kind_group(rec) != "web":
                    continue
            elif rec["kind"].lower() != want_kind:
                continue
        if want_status:
            st = rec["status"]
            if want_status == "saved":
                if st not in ("saved", "ok", "done", "success"):
                    continue
            elif st != want_status:
                continue
        if q:
            hay = " ".join([rec["title"], rec["site"], rec["file"], rec["url"], rec["err"], rec["why"]]).casefold()
            if q not in hay:
                continue
        out.append(rec)
    return out


def capture_record_sites(records):
    """返回记录中出现的站点集合（过滤下拉框用，去空、排序）。"""
    sites = set()
    for r in records or []:
        if isinstance(r, dict):
            s = str(r.get("site") or "").strip()
            if s:
                sites.add(s)
    return sorted(sites, key=lambda s: s.casefold())


def _live_part_number(rec):
    for key in ("file", "title"):
        s = os.path.basename(str(rec.get(key) or ""))
        m = re.search(r"part[_\-]?\s*(\d{1,4})(?:\D|$)", s, re.I)
        if m:
            try:
                return int(m.group(1))
            except Exception:
                pass
    return 0


def _live_title_base(title):
    s = os.path.basename(str(title or ""))
    s = re.sub(r"\.(?:mp4|mkv|ts|webm|flv|mov|m4v)$", "", s, flags=re.I)
    s = re.sub(r"[_\-\s]*[\[\(【（]?part[_\-]?\s*\d{1,4}[\]\)】）]?$", "", s, flags=re.I)
    return s.strip()


def live_replay_parts(record, records):
    """直播回看：找出与选中直播记录同站点/同标题（24 小时内）的所有分段，按分段号/时间排序。"""
    rec = normalize_capture_record(record)
    if not rec or capture_kind_group(rec) != "live":
        return []
    base = _live_title_base(rec.get("title") or rec.get("file") or "")
    if not base:
        return []
    site = rec.get("site") or ""
    ts0 = float(rec.get("ts") or 0.0)
    picked = []
    for raw in records or []:
        r = normalize_capture_record(raw)
        if not r or capture_kind_group(r) != "live":
            continue
        if (r.get("site") or "") != site:
            continue
        rb = _live_title_base(r.get("title") or r.get("file") or "")
        if rb != base:
            continue
        if ts0 and r.get("ts") and abs(r["ts"] - ts0) > 24 * 3600:
            continue
        picked.append(r)
    # 去重（同文件/同记录）
    uniq = []
    seen = set()
    for r in picked:
        k = (r.get("file") or "", r.get("ts") or 0.0, r.get("title") or "")
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    uniq.sort(key=lambda r: (_live_part_number(r) or 999999, r.get("ts") or 0.0, os.path.basename(r.get("file") or "")))
    return uniq


def thumbnail_cache_dir(cache_dir=None):
    d = cache_dir or os.path.join(CAPTURE_ROOT, "thumbs")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


def video_thumbnail_path(video_path, cache_dir=None):
    """返回视频缩略图缓存路径（不检查是否存在）；同一文件修改后 key 自动变化。"""
    fp = os.path.abspath(str(video_path or ""))
    try:
        st = os.stat(fp)
        sig = "%s|%d|%d" % (fp.casefold(), int(st.st_mtime_ns), int(st.st_size))
    except Exception:
        sig = fp.casefold()
    key = hashlib.sha1(sig.encode("utf-8", "replace")).hexdigest()[:20]
    return os.path.join(thumbnail_cache_dir(cache_dir), key + ".jpg")


def make_video_thumbnail(video_path, ffmpeg_path=None, cache_dir=None, timeout=12.0):
    """用 ffmpeg 抽取视频缩略图（带磁盘缓存）；成功返回 jpg 路径，失败返回 ''，不抛异常。"""
    try:
        fp = str(video_path or "")
        if not fp or not os.path.isfile(fp):
            return ""
        out = video_thumbnail_path(fp, cache_dir)
        try:
            if os.path.isfile(out) and os.path.getsize(out) >= 512:
                return out
        except Exception:
            pass
        ff = str(ffmpeg_path or "").strip()
        if not ff or not os.path.isfile(ff):
            try:
                ff = FFMPEG if os.path.isfile(FFMPEG) else (shutil.which("ffmpeg") or "")
            except Exception:
                ff = ""
        if not ff:
            return ""
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        # 临时文件名带线程/进程标识：同一视频在刷新记录时被并发抽帧不会互踩临时文件
        tmp = "%s.%d.%d.tmp.jpg" % (out, os.getpid(), threading.get_ident())
        base_cmd = [ff, "-hide_banner", "-loglevel", "error", "-nostdin"]
        attempts = [
            base_cmd + ["-ss", "1", "-i", fp, "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", "-y", tmp],
            base_cmd + ["-i", fp, "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", "-y", tmp],
        ]
        for cmd in attempts:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            try:
                _run_capture(cmd, timeout=timeout)
            except Exception:
                continue
            try:
                if os.path.isfile(tmp) and os.path.getsize(tmp) >= 512:
                    _replace_retry(tmp, out)
                    return out
            except Exception:
                pass
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return ""
    except Exception:
        return ""


# ----------------------------------------------------------------------
# v6.0.7 视频封面磁盘缓存：解析/入队时优先缓存平台封面，供媒体列表与下载记录预览
# ----------------------------------------------------------------------
COVER_CACHE_MAX_BYTES = 8 * 1024 * 1024


def link_cover_cache_dir():
    """封面缓存目录（位于数据/捕获目录的 covers 下，自动创建）。"""
    d = os.path.join(CAPTURE_ROOT, "covers")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


def link_cover_cache_path(cover_url):
    """按封面 URL 生成稳定缓存路径；非 http(s) 返回空串。"""
    u = str(cover_url or "").strip()
    if not re.match(r"^https?://", u, re.I):
        return ""
    key = hashlib.sha1(u.encode("utf-8", "replace")).hexdigest()[:24]
    return os.path.join(link_cover_cache_dir(), key + ".img")


def cached_link_cover_path(cover_url):
    """返回已缓存的封面文件路径；不存在/损坏（过小或不是图片）返回空串，不访问网络。"""
    p = link_cover_cache_path(cover_url)
    try:
        if p and os.path.isfile(p) and os.path.getsize(p) >= 64:
            with open(p, "rb") as _f:
                if _cover_image_ext(_f.read(16)):
                    return p
    except Exception:
        pass
    return ""


def _cover_image_ext(data):
    """按文件头识别常见位图格式，拒绝 HTML/JSON/文本等非图片响应。"""
    b = bytes(data[:16] or b"")
    if b.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if b.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if len(b) >= 12 and b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "webp"
    if b.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if b.startswith(b"BM"):
        return "bmp"
    return ""


class _SafeCoverRedirectHandler(urllib.request.HTTPRedirectHandler):
    """封面下载重定向校验：每跳都必须是公网 http(s)，跨源跳转剥离 Referer。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            import ssrf_guard as _ssrf
            if _ssrf.url_error(newurl, allow_private=False, strict_dns=False):
                return None
        except Exception:
            return None
        try:
            if (req.headers.get("Referer")
                    and _safe_headers.url_origin(req.full_url) != _safe_headers.url_origin(newurl)):
                req.remove_header("Referer")
        except Exception:
            pass
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _cover_urlopen(req, proxy="", timeout=10.0):
    """打开封面请求：统一走带重定向校验的 opener（有代理时经代理）。"""
    handlers = [_SafeCoverRedirectHandler()]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers).open(req, timeout=float(timeout or 10.0))


def _prune_link_cover_cache(max_files=300, max_age_days=30):
    """封面缓存上限：最多保留 300 个文件，并清掉超过 30 天的旧文件/残留临时文件。"""
    try:
        d = link_cover_cache_dir()
        now = time.time()
        olds = []
        for name in os.listdir(d):
            p = os.path.join(d, name)
            if not os.path.isfile(p):
                continue
            try:
                mt = os.path.getmtime(p)
            except Exception:
                continue
            if (name.endswith(".tmp") and now - mt > 3600) or (now - mt > max_age_days * 86400):
                olds.append((mt, p))
        for _mt, p in olds:
            try:
                os.remove(p)
            except Exception:
                pass
        files = []
        for name in os.listdir(d):
            p = os.path.join(d, name)
            if os.path.isfile(p) and not name.endswith(".tmp"):
                try:
                    files.append((os.path.getmtime(p), p))
                except Exception:
                    pass
        if len(files) > max_files:
            files.sort()
            for _mt, p in files[:len(files) - max_files]:
                try:
                    os.remove(p)
                except Exception:
                    pass
    except Exception:
        pass


def fetch_link_cover(cover_url, cfg=None, referer="", timeout=10.0, page_url=""):
    """下载并磁盘缓存视频封面。成功返回本地路径，失败返回空串，不抛异常。

    - 已缓存直接返回，不重复下载；
    - 仅接受 http/https，经 ssrf_guard 做结构校验（不强制 DNS）；
    - 限制体积（8MB），按魔数校验确实是图片后才原子落盘；
    - 同时按页面 URL 写一份别名缓存，下载记录只有页面 URL 时也能命中；
    - 代理沿用链接下载的 resolve_link_proxy；Cookies 不跨域发送（封面 CDN 不需要）。
    """
    cu = str(cover_url or "").strip()
    if not re.match(r"^https?://", cu, re.I):
        return ""
    hit = cached_link_cover_path(cu)
    if hit:
        return hit
    try:
        import ssrf_guard as _ssrf
        if _ssrf.url_error(cu, allow_private=False, strict_dns=False):
            return ""
    except Exception:
        # 安全校验不可用时失败关闭，避免绕过内网/回环地址拦截。
        return ""
    try:
        proxy, perr = resolve_link_proxy(cu, cfg or {})
        if perr:
            # 代理策略（如「全部走上游」）不可用时必须失败关闭，不能静默回退直连。
            return ""
    except Exception:
        return ""
    try:
        req = urllib.request.Request(cu, headers={
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
            "Accept": "image/avif,image/webp,image/apng,image/jpeg,image/png,image/gif,*/*;q=0.5",
        })
        rf = str(referer or "").strip()
        if re.match(r"^https?://", rf, re.I):
            try:
                req.add_header("Referer", rf)
            except Exception:
                pass
        resp = _cover_urlopen(req, proxy, timeout)
        try:
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if ctype and "text/" in ctype:
                return ""
            try:
                clen = int(resp.headers.get("Content-Length") or 0)
                if clen > COVER_CACHE_MAX_BYTES:
                    return ""
            except Exception:
                pass
            chunks = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > COVER_CACHE_MAX_BYTES:
                    return ""
                chunks.append(chunk)
        finally:
            try:
                resp.close()
            except Exception:
                pass
        data = b"".join(chunks)
        if not _cover_image_ext(data):
            return ""
        out = link_cover_cache_path(cu)
        if not out:
            return ""
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        tmp = "%s.%d.%d.tmp" % (out, os.getpid(), threading.get_ident())
        try:
            with open(tmp, "wb") as f:
                f.write(data)
            _replace_retry(tmp, out)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            return ""
        pu = str(page_url or "").strip()
        if re.match(r"^https?://", pu, re.I):
            alias = link_cover_cache_path(pu)
            if alias and alias != out:
                try:
                    tmp2 = "%s.%d.%d.tmp" % (alias, os.getpid(), threading.get_ident())
                    with open(tmp2, "wb") as f:
                        f.write(data)
                    _replace_retry(tmp2, alias)
                except Exception:
                    try:
                        if os.path.exists(tmp2):
                            os.remove(tmp2)
                    except Exception:
                        pass
        _prune_link_cover_cache()
        return out
    except Exception:
        return ""


# ----------------------------------------------------------------------
# v4.7.0 桌面通知：增量读取 auto_log，按事件生成通知内容（纯函数可单测）
# ----------------------------------------------------------------------
def autolog_size(path=None):
    p = path or AUTOLOG
    try:
        return int(os.path.getsize(p)) if os.path.isfile(p) else 0
    except Exception:
        return 0


def read_autolog_since(offset, path=None, max_bytes=512 * 1024):
    """从字节 offset 起增量读取 auto_log.jsonl 的完整行；返回 (新 offset, [事件 dict])。

    · 只消费到最后一个换行，避免读到半行 JSON；
    · 文件被截断/轮转（size < offset）自动从头读；
    · 单次读取超过 max_bytes 时只读到该上限，剩余下次继续。
    """
    p = path or AUTOLOG
    try:
        off = max(0, int(offset or 0))
    except Exception:
        off = 0
    try:
        if not os.path.isfile(p):
            return 0, []
        size = os.path.getsize(p)
        if size < off:
            off = 0
        if size == off:
            return off, []
        want = min(int(max_bytes or 512 * 1024), size - off)
        with open(p, "rb") as f:
            f.seek(off)
            data = f.read(want)
        if not data:
            return off, []
        nl = data.rfind(b"\n")
        if nl < 0:
            # 单行超过上限或尚未写完：避免卡死，若已读满一块就丢弃这行继续往后
            if len(data) >= int(max_bytes or 512 * 1024):
                return off + len(data), []
            return off, []
        chunk = data[:nl + 1]
        new_off = off + nl + 1
        events = []
        for raw in chunk.splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                ev = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                continue
            if isinstance(ev, dict):
                events.append(ev)
        return new_off, events
    except Exception:
        return off, []


def notification_for_event(ev, lang="zh"):
    """把 auto_log 事件转成桌面通知 dict(title/body/level)；不需要通知返回 None。"""
    if not isinstance(ev, dict):
        return None
    en = str(lang or "zh").lower().startswith("en")
    name = str(ev.get("event") or "").strip()
    title = str(ev.get("title") or ev.get("aweme_id") or "").strip()
    title = title[:80] if title else ""
    site = str(ev.get("site") or "").strip()[:40]
    size_text = str(ev.get("size_text") or "").strip() or _short_size_text(ev.get("bytes") or 0)
    if name == "browser-saved":
        live = bool(ev.get("live")) or str(ev.get("kind") or "").lower() == "live"
        if live:
            head = "直播录制完成" if not en else "Live recording saved"
        else:
            head = "视频已保存" if not en else "Video saved"
        parts = [p for p in (title, site, size_text) if p]
        return {"title": head, "body": " · ".join(parts) or (str(ev.get("file") or "")[:120]), "level": "saved"}
    if name == "saved":
        parts = [p for p in (title, site, size_text) if p]
        return {"title": "视频已保存" if not en else "Video saved",
                "body": " · ".join(parts) or (str(ev.get("file") or "")[:120]), "level": "saved"}
    if name == "browser-live":
        mins = ev.get("minutes")
        try:
            mins_i = int(mins or 0)
        except Exception:
            mins_i = 0
        if ev.get("unlimited") or mins_i <= 0:
            dur = "不限时" if not en else "unlimited"
        else:
            dur = ("%d 分钟" % mins_i) if not en else ("%d min" % mins_i)
        body = " · ".join([p for p in (title, site, dur) if p])
        return {"title": "直播开始录制" if not en else "Live recording started", "body": body, "level": "live"}
    if name == "browser-failed" or name == "failed":
        err = str(ev.get("err") or "").strip()[:160]
        parts = [p for p in (title, site, err) if p]
        return {"title": "保存失败" if not en else "Save failed", "body": " · ".join(parts) or "请打开检查与日志查看详情", "level": "error"}
    if name == "skip-large":
        err = str(ev.get("err") or "").strip()[:160]
        body = " · ".join([p for p in (title, err) if p])
        return {"title": "大文件已跳过" if not en else "Large file skipped", "body": body, "level": "warn"}
    if name == "browser-skip":
        why = str(ev.get("why") or "")
        if any(k in why for k in ("超过", "过大", "大文件")):
            body = " · ".join([p for p in (title, site, why[:160]) if p])
            return {"title": "大文件已跳过" if not en else "Large file skipped", "body": body, "level": "warn"}
    return None


def set_queue_paused(paused, path=None, reason=""):
    """暂停/继续自动保存队列（worker 主循环每轮检查 queue_pause.json；已在进行中的任务不受影响）。"""
    path = path or QUEUE_PAUSE_FILE
    data = {"paused": bool(paused), "ts": time.time(), "reason": str(reason or "")}
    tmp = ""
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = _atomic_tmp_name(path)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            if tmp and os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def queue_paused(path=None):
    """查询保存队列是否处于暂停状态（文件缺失/损坏视为未暂停）。"""
    path = path or QUEUE_PAUSE_FILE
    try:
        if not os.path.isfile(path):
            return False
        with open(path, "r", encoding="utf-8") as f:
            j = json.load(f)
        if not isinstance(j, dict):
            return False
        v = j.get("paused")
        if v is True:
            return True
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "on")
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return v == 1
        return False
    except Exception:
        return False


def capture_pending_summary(path=None, cfg=None):
    """统计保存队列暂停期间暂存的抓取待办（供界面提示，不修改任何任务状态）。

    返回 total / needs_refresh / eligible / eligible_needs_refresh / blocked_client。
    传入 cfg 且抖音客户端自动保存关闭时：只有网页侧登记的 web_only 待办计入 eligible，
    其余旧客户端待办计入 blocked_client（仍保留，开启客户端自动保存后补存）。
    """
    path = path or os.path.join(CAPTURE_ROOT, "capture_pending.json")
    out = {"total": 0, "needs_refresh": 0,
           "eligible": 0, "eligible_needs_refresh": 0, "blocked_client": 0}
    client_ok = True
    if cfg is not None:
        try:
            client_ok = bool(douyin_capture_enabled(cfg))
        except Exception:
            client_ok = True
    try:
        if not os.path.isfile(path):
            return out
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return out
        for v in data.values():
            if isinstance(v, dict) and v.get("kind") in ("h264", "video"):
                out["total"] += 1
                nr = bool(v.get("needs_refresh"))
                if nr:
                    out["needs_refresh"] += 1
                if client_ok or v.get("web_only"):
                    out["eligible"] += 1
                    if nr:
                        out["eligible_needs_refresh"] += 1
                else:
                    out["blocked_client"] += 1
    except Exception:
        pass
    return out


def _live_watch_key(url):
    return "lw:" + hashlib.sha1(str(url or "").encode("utf-8", "replace")).hexdigest()[:12]


def _clean_live_watch_items(items):
    clean = []
    seen = set()
    for it in (items or []):
        if not isinstance(it, dict):
            continue
        u = str(it.get("url") or "").strip()
        if not u.lower().startswith(("http://", "https://")):
            continue
        k = str(it.get("key") or "") or _live_watch_key(u)
        if k in seen:
            continue
        seen.add(k)
        try:
            added = float(it.get("added") or 0)
        except Exception:
            added = 0.0
        clean.append({"key": k, "url": u, "title": str(it.get("title") or "")[:120],
                      "site": str(it.get("site") or "")[:40], "added": added})
    return clean[:50]


def load_live_watch(path=None):
    """读取开播监控名单：返回 list[dict]（每项含 key/url/title/site/added）；缺失/损坏返回 []。"""
    path = path or LIVE_WATCH_FILE
    try:
        if not os.path.isfile(path):
            return []
        with open(path, "r", encoding="utf-8") as f:
            j = json.load(f)
        arr = j.get("items") if isinstance(j, dict) else j
        return _clean_live_watch_items(arr if isinstance(arr, list) else [])
    except Exception:
        return []


def save_live_watch(items, path=None):
    path = path or LIVE_WATCH_FILE
    clean = _clean_live_watch_items(items)
    tmp = ""
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = _atomic_tmp_name(path)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"items": clean}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            if tmp and os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def add_live_watch(url, title="", site="", path=None):
    """把直播页/直播间地址加入开播监控（按 URL 去重）。返回 (ok, entry)。"""
    u = str(url or "").strip()
    if not u.lower().startswith(("http://", "https://")):
        return False, None
    items = load_live_watch(path)
    k = _live_watch_key(u)
    for it in items:
        if it["key"] == k or it["url"] == u:
            return True, it
    if len(items) >= 50:
        return False, None
    ent = {"key": k, "url": u, "title": str(title or "")[:120], "site": str(site or "")[:40], "added": time.time()}
    items.append(ent)
    return (True, ent) if save_live_watch(items, path) else (False, None)


def remove_live_watch(key_or_url, path=None):
    """从开播监控名单移除一项（按 key 或 URL 匹配）。返回是否删除了内容。"""
    items = load_live_watch(path)
    k = str(key_or_url or "").strip()
    keep = [it for it in items if it["key"] != k and it["url"] != k]
    if len(keep) == len(items):
        return False
    return bool(save_live_watch(keep, path))


# ======================================================================
# 抖音链接下载（交给便携 runtime 的 worker_download.py 子进程执行）
# ======================================================================
def is_douyin_video_url(u):
    return _douyin_share.is_douyin_video_url(u)



# Author / 作者: Glum Ghost (666906) — https://github.com/666906（欢迎关注 / Follow）
def terminate_process_tree(proc, timeout=5.0):
    """结束下载进程及其子进程（yt-dlp 会拉起 ffmpeg；只杀父进程会留下子进程占用中间文件）。"""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
        pid = proc.pid
    except Exception:
        return
    kids = []
    if psutil is not None:
        try:
            parent = psutil.Process(pid)
            kids = parent.children(recursive=True)
            for ch in kids:
                try:
                    ch.terminate()
                except Exception:
                    pass
            if kids:
                try:
                    _gone, alive = psutil.wait_procs(kids, timeout=min(1.5, max(0.2, timeout / 2.0)))
                    for ch in alive:
                        try:
                            ch.kill()
                        except Exception:
                            pass
                except Exception:
                    for ch in kids:
                        try:
                            ch.kill()
                        except Exception:
                            pass
        except Exception:
            pass
    try:
        if proc.poll() is None:
            proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=timeout)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=2.0)
        except Exception:
            pass


def _run_douyin_worker(url, out_dir, on_line, on_progress, cancel_event, proc_holder, cfg=None):
    """抖音链接原生下载（无水印）。返回 (handled, ok, msg, path)。
    handled=False 时表示分享页解析不可用，调用方可以改用 yt-dlp 再试。
    v5.0.2：按显式代理模式下发 DY_PROXY_MODE/DY_UPSTREAM_PROXY，全部走上游模式下抖音请求也经上游。"""
    if not os.path.isfile(WORKER_DOWNLOAD):
        on_line(f"缺少抖音下载脚本：{WORKER_DOWNLOAD}")
        return False, False, "", ""
    if cancel_event.is_set() or shutdown_requested():
        return True, False, "已取消", ""
    _cfg = cfg or {}
    _dy_proxy, _dy_perr = resolve_link_proxy(url, _cfg)
    if _dy_perr:
        try:
            on_line(_dy_perr)
        except Exception:
            pass
        return True, False, _dy_perr, ""
    _dy_env = _worker_env("", _dy_proxy, _cfg)
    if _dy_proxy:
        try:
            on_line(f"检测到可用网络代理，抖音将经它访问：{_redact_proxy_url(_dy_proxy)}")
        except Exception:
            pass
    try:
        # v4.2.0：把浏览器采集到的抖音 Cookie（含 UIFID 时）带进下载子进程，
        # 让 download_douyin_share 优先走 ABogus 官方详情接口（多码率无水印），失败再回退分享页
        _dy_ck = _link_cookie_header(url)
        if _dy_ck:
            _dy_env["DY_DOUYIN_COOKIE"] = _dy_ck
    except Exception:
        pass
    try:
        proc = _spawn_process(
            [PYTHON, "-u", WORKER_DOWNLOAD, "--url", url, "--out-dir", out_dir],
            track=proc_holder, kind="download",
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            env=_dy_env, creationflags=CREATE_NO_WINDOW)
    except Exception as e:
        if cancel_event.is_set() or shutdown_requested():
            return True, False, "已取消", ""
        on_line(f"无法启动抖音下载进程：{e}")
        return False, False, "", ""
    filepath = ""
    not_handled = False
    err = ""
    tail = []
    try:
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            if not line:
                continue
            if line.startswith("LOG:"):
                on_line(line[4:].strip())
            elif line.startswith("PROGRESS:"):
                try:
                    on_progress(max(0.0, min(100.0, float(line[9:].strip()))))
                except Exception:
                    pass
            elif line.startswith("FILE:"):
                filepath = line[5:].strip()
            elif line.startswith("NOT_HANDLED"):
                not_handled = True
            elif line.startswith("ERROR:"):
                err = line[6:].strip()
                on_line("抖音解析下载：" + err)
            tail.append(line)
            if len(tail) > 30:
                tail = tail[-30:]
            if cancel_event.is_set() or shutdown_requested():
                terminate_process_tree(proc, timeout=5.0)
                break
        try:
            rc = proc.wait(timeout=10)
        except Exception:
            proc.kill()
            rc = proc.wait()
    finally:
        if proc_holder is not None:
            proc_holder.pop("proc", None)
    if cancel_event.is_set() or shutdown_requested():
        return True, False, "已取消", ""
    if not_handled:
        return False, False, "", ""
    if rc == 0 and filepath and os.path.isfile(filepath):
        on_progress(100.0)
        return True, True, "下载完成", filepath
    if not err:
        err = "\n".join(tail[-4:]) if tail else f"抖音下载进程退出码 {rc}"
    return True, False, err, ""


# ======================================================================
# 链接下载（便携 runtime 里的 yt-dlp；有 ffmpeg 时自动合并高清音视频）
# ======================================================================
def has_ytdlp():
    return os.path.isfile(PYTHON) and os.path.isfile(os.path.join(SITE_PACKAGES, "yt_dlp", "__init__.py"))


_DIRECT_LINK_DOMAINS = (
    "bilibili.com", "b23.tv", "bilivideo.com", "bilivideo.cn", "hdslb.com",
    "douyin.com", "iesdouyin.com", "douyinvod.com", "douyincdn.com",
    "baidu.com", "bdstatic.com", "qq.com", "gtimg.com", "iqiyi.com", "iqiyipic.com",
    "youku.com", "mgtv.com", "weibo.com", "weibocdn.com", "xiaohongshu.com", "xhscdn.com",
    "kuaishou.com", "yximgs.com", "ixigua.com", "bytedance.com", "acfun.cn",
    "zhihu.com", "163.com", "sohu.com", "cctv.com",
)


def _url_should_use_upstream(url, mode=None):
    """链接下载/非标准媒体：按代理模式判断是否走上游（兼容只看 URL 的旧调用方式）。"""
    m = _norm_proxy_mode(mode) if mode is not None else "smart"
    return bool(_proxy_policy.should_use_upstream(url=url, mode=m))


def _link_should_use_upstream(url, cfg):
    """带配置的代理判断；兼容测试把 _url_should_use_upstream 替换成单参数 lambda 的情况。"""
    mode = _norm_proxy_mode((cfg or {}).get("proxy_mode", "smart"))
    try:
        return bool(_url_should_use_upstream(url, mode=mode))
    except TypeError:
        return bool(_url_should_use_upstream(url))


def resolve_link_proxy(url, cfg):
    """按显式代理模式解析链接下载/原生提取使用的上游代理。返回 (proxy_url, error_message)。
    · smart    ：国内直连（空串）；海外/未知有上游就用，没有则空串（与旧版一致，允许直连尝试）
    · upstream ：必须走上游；没检测到可用上游时返回明确错误，绝不静默回退直连
    · direct   ：永远空串（完全直连）"""
    cfg = cfg or {}
    if not _link_should_use_upstream(url, cfg):
        return "", ""
    try:
        up = detect_upstream_proxy(int(cfg.get("port", 8080)))
        proxy = _norm_upstream_url((up or {}).get("url"))
    except Exception:
        proxy = ""
    if proxy:
        return proxy, ""
    if _norm_proxy_mode(cfg.get("proxy_mode", "smart")) == "upstream":
        lg = _norm_language(cfg.get("language", "zh"))
        return "", _i18n.pick(
            lg,
            "当前为「全部走上游」模式，但没有检测到可用的上游网络代理：请先打开 Hiddify/系统代理后重试，或在「设置 → 网络代理」切换为「智能分流」或「仅直连」。",
            "\"All via upstream\" mode requires an available upstream proxy, but none was detected. Start Hiddify/system proxy and retry, or switch Proxy mode to \"Smart split\" or \"Direct only\".")
    return "", ""


def _is_youtube_link(url):
    try:
        h = (urllib.parse.urlparse(str(url or "")).hostname or "").lower().rstrip(".")
    except Exception:
        return False
    return (h == "youtu.be" or h == "youtube.com" or h.endswith(".youtube.com")
            or h == "youtube-nocookie.com" or h.endswith(".youtube-nocookie.com"))


def _is_youtube_bot_error(text):
    low = str(text or "").lower()
    return ("sign in to confirm" in low or "not a bot" in low
            or "confirm you're not a bot" in low or "confirm you are not a bot" in low)


def _is_cookie_decrypt_error(text):
    """yt-dlp 读取浏览器 Cookie 时 Windows DPAPI/钥匙串解密失败（不应覆盖原始解析错误）。"""
    low = str(text or "").lower()
    return ("failed to decrypt with dpapi" in low or "cannot decrypt" in low
            or "could not decrypt" in low or "failed to decrypt" in low
            or "unable to decrypt" in low)


def _youtube_link_fallback_arg_sets(url):
    """YouTube 出现“Sign in to confirm you're not a bot”时的自动重试参数组（与网页抓取 worker 保持一致）。"""
    if not _is_youtube_link(url):
        return []
    return [
        ["--extractor-args", "youtube:player_client=tv,web_safari,android_vr,ios"],
        ["--extractor-args", "youtube:player_client=web_embedded,mweb,ios;player_skip=webpage"],
    ]


def browser_cookie_sources(cfg):
    """v4.5.0：yt-dlp 可直接读取的浏览器登录态来源列表（edge / chrome）。

    仅当用户勾选并确实安装了对应浏览器、且本机存在其 User Data 目录时启用。
    读取由 yt-dlp 完成（--cookies-from-browser），不会导出或长期保存 Cookie。
    """
    if os.name != "nt":
        return []
    cfg = cfg if isinstance(cfg, dict) else {}
    if not bool(cfg.get("browser_capture", True)):
        return []
    try:
        installed = detect_browsers()
    except Exception:
        installed = {}
    local = os.environ.get("LOCALAPPDATA", "")
    profiles = {
        "edge": os.path.join(local, "Microsoft", "Edge", "User Data"),
        "chrome": os.path.join(local, "Google", "Chrome", "User Data"),
    }
    out = []
    for key in ("edge", "chrome"):
        if not bool(cfg.get("browser_" + key, True)):
            continue
        if not installed.get(key):
            continue
        root = profiles.get(key) or ""
        if root and os.path.isdir(root):
            out.append(key)
    return out


def browser_cookie_source(cfg):
    """兼容旧调用：返回第一个可用浏览器来源（无则空串）。"""
    try:
        lst = browser_cookie_sources(cfg)
    except Exception:
        lst = []
    return lst[0] if lst else ""


def build_ytdlp_args(url, cfg, out_dir, proxy="", cookie_jar="", unique_names=False,
                     cookies_from_browser=""):
    fmt = _norm_link_format(cfg.get("link_format", "h264"))
    has_ff = os.path.isfile(FFMPEG)
    selector = _fmt_policy.selector(
        link_format=fmt,
        quality=cfg.get("video_quality", "best"),
        codec=cfg.get("video_codec", "auto"),
        has_ffmpeg=has_ff, hls=False,
        custom_format=cfg.get("custom_format", ""),
    )
    try:
        _is_live_sel = bool(_site_extractors is not None
                            and _site_extractors.is_live_url(url, _site_extractors.detect_site(url)))
    except Exception:
        _is_live_sel = False
    if _is_live_sel:
        # 直播流优先 FLV/MP4/TS，避开 yt-dlp 会因扩展名 fmp4 而整条跳过的高清 HLS 格式
        selector = "b[ext=flv]/b[ext=mp4]/b[ext=ts]/b[ext!=fmp4]/b"
    safe_mode = _norm_capture_mode(cfg.get("capture_mode", "normal")) == "safe"
    flags = feature_flags_from_cfg(cfg)
    adv_on = bool(flags.get("advanced_features", True))
    _dl = _norm_dl_params(cfg if adv_on else {})
    _retry_total = int(_dl["dl_retry_count"])
    retries = "2" if safe_mode else str(_retry_total)
    frag_retries = str(min(4, _retry_total)) if safe_mode else str(_retry_total)
    # 分片并发（功能启发自 N_m3u8DL-RE / 猫抓的功能方向，非代码出处、代码独立编写）：普通模式默认 6 路（可在高级选项调整），安全模式固定 1 路；开关关闭统一 1 路
    if safe_mode or not flags.get("concurrent_fragments", True):
        frag_parallel = "1"
    else:
        frag_parallel = str(_dl["dl_fragment_concurrency"])
    playlist = bool(cfg.get("link_playlist", False)) and adv_on
    outtmpl = ytdlp_outtmpl(cfg.get("filename_template", "") if adv_on else "")
    if (playlist or unique_names) and "%(id)s" not in outtmpl and outtmpl.endswith(".%(ext)s"):
        # 合集/多条目图集：模板里没有 {id} 时强制补 %(id)s，避免同标题条目互相覆盖或被 yt-dlp 当作已存在而跳过
        outtmpl = outtmpl[:-len(".%(ext)s")] + "_%(id)s.%(ext)s"
    args = [PYTHON, "-m", "yt_dlp", "--yes-playlist" if playlist else "--no-playlist",
            "--newline", "--progress", "--no-colors", "--no-warnings",
            "--encoding", "utf-8", "--windows-filenames", "--trim-filenames", "100",
            "--socket-timeout", str(_dl["dl_socket_timeout"]),
            "--retries", retries, "--fragment-retries", frag_retries,
            "--concurrent-fragments", frag_parallel,
            "-P", out_dir, "-o", outtmpl,
            "-f", selector,
            "--print", "before_dl:__DY_SIZE__:%(filesize,filesize_approx)s",
            "--print", "after_move:FILE:%(filepath)s"]
    if playlist:
        # 合集/播放列表批量下载：只下指定项（可选 1-10 / 1,3,5-8）
        pl_items = str(cfg.get("link_playlist_items") or "").strip()
        if pl_items and valid_playlist_items(pl_items):
            args += ["--playlist-items", pl_items]
    if adv_on:
        # 首选音轨语言：按 lang 字段做格式排序，匹配语言优先
        audio_items = lang_list_items(cfg.get("audio_langs"))
        if audio_items:
            args += ["-S", "lang:" + ":".join(audio_items)]
        # 字幕：sidecar=另存字幕文件；embed=内嵌进视频（需要 ffmpeg，缺 ffmpeg 时自动按 sidecar 另存）
        sub_items = lang_list_items(cfg.get("subtitle_langs"))
        if sub_items:
            args += ["--write-subs", "--sub-langs", ",".join(sub_items), "--sub-format", "srt/vtt/best"]
            if _norm_subtitle_mode(cfg.get("subtitle_mode")) == "embed" and has_ff:
                args += ["--embed-subs"]
        # 只下载指定时间段（需要 ffmpeg 在剪切点强制关键帧）
        if has_ff:
            for sec in download_sections_items(cfg.get("download_sections")):
                args += ["--download-sections", sec, "--force-keyframes-at-cuts"]
        # 直播从头/中断点开始下载
        if cfg.get("live_from_start", False):
            args += ["--live-from-start"]
    if safe_mode:
        args += ["--sleep-requests", "0.5"]
        if flags.get("safe_limit_rate", True):
            # 安全模式限速：流量更平滑，降低被站点风控的概率
            args += ["--limit-rate", SAFE_YTDLP_LIMIT_RATE]
    elif flags.get("metadata_sidecar", True):
        # 普通模式：顺带保存视频元数据与封面
        args += ["--write-info-json", "--write-thumbnail"]
    if has_ff:
        args += ["--merge-output-format", "mp4", "--ffmpeg-location", FFMPEG]
    if proxy:
        # A1/A2/D2：无认证 HTTP(S) 保持原地址；带账号密码或 SOCKS5 经本地桥转成
        # http://127.0.0.1:<port>，argv 中绝不出现凭据，且不会把 socks5:// 丢给错协议。
        import proxy_transport as _pt
        try:
            _eff_proxy = _pt.subprocess_proxy_url(proxy)
        except ValueError as e:
            raise ValueError("上游代理配置无效：%s" % (e,))
        args += ["--proxy", _eff_proxy]
    else:
        # Windows 系统代理（如 Hiddify 系统代理）会被 urllib 自动读取；显式空值强制直连，
        # 保证「国内站点直连、海外站点走上游」策略不被系统代理绕过。
        args += ["--proxy", ""]
    if cookie_jar:
        # v4.2.0：把浏览器抓取时采集到的该站登录 Cookie 交给 yt-dlp 上游提取器
        # （B站高清晰度/大会员、YouTube 年龄限制、微博/小红书登录可见内容等），任务结束后临时文件即删除
        args += ["--cookies", cookie_jar]
    if cookies_from_browser and not cookie_jar:
        # v4.5.0：主通道失败后读取 Edge/Chrome 登录态重试（youtube / reddit / tumblr / vimeo 等
        # 需要登录 Cookie 的站点）。yt-dlp 自行解密并只在本进程内使用，不写入任务目录。
        args += ["--cookies-from-browser", str(cookies_from_browser)]
    # v5.3.0：把便携 runtime 自带的 QuickJS-ng（或用户指定的 Deno/Node）交给 yt-dlp，
    # 用于 YouTube 等站点的 JS 挑战求解（EJS）；没找到时不追加，保持旧行为。
    if _ytdlp_runtime is not None:
        try:
            args += _ytdlp_runtime.js_runtime_args(runtime_dir=RUNTIME)
        except Exception:
            pass
    args.append(url)
    return args


_YTDLP_INTERMEDIATE_RE = re.compile(
    r"(?:\.f[a-z0-9][a-z0-9-]*|-frag\d+)\.(?:mp4|m4a|webm|mkv|flv|ts|m4v|mov|aac|ogg|opus|mp3)$",
    re.I)


def _is_partial_download_name(low):
    if low.endswith(".part") or low.endswith(".ytdl") or low.endswith(".tmp"):
        return True
    if ".temp." in low or ".part-frag" in low:
        return True
    return bool(_YTDLP_INTERMEDIATE_RE.search(low))


def _cleanup_partial_files(out_dir, before):
    """删除本次下载新产生的临时/分片文件（取消或失败时调用），保留已有文件与最终成品。"""
    for attempt in range(3):
        left = 0
        try:
            for name in os.listdir(out_dir):
                if name in before:
                    continue
                if not _is_partial_download_name(name.lower()):
                    continue
                try:
                    os.remove(os.path.join(out_dir, name))
                except Exception:
                    left += 1
        except Exception:
            return
        if left == 0:
            return
        time.sleep(0.15)


def _media_artifact_ok(path, kind="video", ffmpeg_path=""):
    """增强版4：成品真实性校验（严格容器结构 + 可选真实解码），拒绝几十字节伪 MP4/TS 与损坏 mdat。"""
    try:
        sz = os.path.getsize(path)
    except Exception:
        return False
    if _is_non_media_payload(path):
        return False
    if _media_validation is not None:
        try:
            ext = os.path.splitext(path)[1].lower()
            expected = "ts" if ext == ".ts" else ""
            if not _media_validation.validate_structural(path, expected_kind=expected):
                return False
            ffp = str(ffmpeg_path or "").strip()
            if ffp:
                ff, pr = _media_validation.find_probe_binary(ffp)
                if ff or pr:
                    res = _media_validation.probe_media_with_ffmpeg(path, ffp)
                    if res is False:
                        return False
            return True
        except Exception:
            return False
    floor = 256 if kind == "audio" else 1024
    return sz >= floor


def _is_non_media_payload(path):
    """识别把 JSON/HTML/XML 等接口响应误当视频保存下来的假成功文件。"""
    try:
        with open(path, "rb") as f:
            head = f.read(512)
    except Exception:
        return False
    h = (head or b"").lstrip(b"\xef\xbb\xbf \t\r\n")
    if not h:
        return True
    if h[:1] in (b"{", b"["):
        return True
    if h.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF87a", b"GIF89a")):
        return True
    if h[:4] == b"RIFF" and h[8:12] == b"WEBP":
        return True
    if b"ftypavif" in h[:32] or b"ftypheic" in h[:32] or b"ftypheix" in h[:32]:
        return True
    low = h[:256].lower()
    if low.startswith((b"<!doctype", b"<html", b"<head", b"<body", b"<?xml", b"<svg")):
        return True
    if b"<html" in low[:160] or b"<!doctype html" in low[:160]:
        return True
    return False


_LINK_TEXT_EN = {
    "已取消": "Cancelled",
    "下载完成": "Download complete",
    "下载失败": "Download failed",
    "正在解析抖音短链接…": "Resolving Douyin short link…",
    "未知主机": "Unknown host",
    "下载完成但 MP4 校验未通过": "Download finished but MP4 validation failed",
    "分享页里没有找到视频数据（页面结构可能已变化）": "No video data found in the share page (page structure may have changed)",
    "分享页数据里没有视频信息": "No video info in share-page data",
    "未能从链接里识别出抖音视频 ID": "Could not extract a Douyin video ID from the link",
    "分享页里没有视频地址（可能是图文作品）": "No video URL in the share page (possibly an image post)",
    "这个链接是图文作品，或分享页里没有可下载的视频地址": "This link is an image post or has no downloadable video URL",
    "分享页只给出了带水印地址，已放弃（不下载带水印版本）": "Only watermarked URLs were found; skipped (watermarked copies are not downloaded)",
    "该地址返回的文件校验未通过，换下一个地址…": "File validation failed for this URL; trying the next one…",
    "没有可用地址": "no available URL",
}
_LINK_PREFIX_EN = (
    ("短链接解析失败：", "Short-link parse failed: "),
    ("识别到抖音视频 ID：", "Douyin video ID detected: "),
    ("抖音原片下载失败：", "Douyin original download failed: "),
    ("抖音分享页解析失败：", "Douyin share-page parse failed: "),
    ("保存文件失败：", "Failed to save file: "),
    ("已保存原片：", "Original saved: "),
    ("该地址下载失败：", "Download from this URL failed: "),
    ("下载内容过小（", "Download too small ("),
    ("抖音解析下载：", "Douyin parse/download: "),
    ("缺少抖音下载脚本：", "Douyin download script missing: "),
    ("无法启动抖音下载进程：", "Could not start Douyin download process: "),
    ("抖音下载进程退出码 ", "Douyin download process exit code "),
)
_LINK_PREFIX_RE = (
    (re.compile(r"^尝试地址 (\d+)/(\d+)："), r"Trying URL \1/\2: "),
    (re.compile(r"^找到原片直链（(\d+) 个候选），开始下载："),
     r"Original stream found (\1 candidates), starting download: "),
    (re.compile(r"^下载内容过小（(\d+(?:\.\d+)?)\s*字节）$"), r"Download too small (\1 bytes)"),
    (re.compile(r"^下载内容过小（([^）]*)）$"), r"Download too small (\1)"),
    (re.compile(r"^检测到文件约 (.+?)（超过 1 GB），等待确认是否继续下载…$"),
     r"File is about \1 (over 1 GB); waiting for confirmation..."),
)
_LINK_INLINE_RE = (
    (re.compile(r"用户取消下载（文件约 (.+?)，超过 1 GB）"),
     r"download cancelled by user (file about \1, larger than 1 GB)"),
    (re.compile(r"等待用户确认超时（文件约 (.+?)，超过 1 GB），已取消下载"),
     r"timed out waiting for user confirmation (file about \1, larger than 1 GB); download cancelled"),
    (re.compile(r"已取消下载（文件约 (.+?)，超过 1 GB）"),
     r"download cancelled (file about \1, larger than 1 GB)"),
    (re.compile(r"磁盘空间不足：还需要约 (.+?)，可用 (.+?)"),
     r"not enough disk space: about \1 needed, \2 free"),
    (re.compile(r"磁盘空间不足：写入失败（磁盘已满）"),
     r"not enough disk space: write failed (disk full)"),
)


def _link_text_en(s):
    s = str(s or "")
    if s in _LINK_TEXT_EN:
        return _LINK_TEXT_EN[s]
    for pat, repl in _LINK_PREFIX_RE:
        if pat.search(s):
            return pat.sub(repl, s, count=1)
    out = s
    for zh, en in _LINK_PREFIX_EN:
        if out.startswith(zh):
            out = en + out[len(zh):]
            break
    for zh, en in sorted(_LINK_TEXT_EN.items(), key=lambda kv: len(kv[0]), reverse=True):
        if zh in out:
            out = out.replace(zh, en)
    for pat, repl in _LINK_INLINE_RE:
        out = pat.sub(repl, out)
    return out


def _cookie_domain_match(host, domain, host_only=False):
    host = str(host or "").lower().strip(".")
    domain = str(domain or "").lower().strip(".")
    if not host or not domain:
        return False
    if host_only:
        return host == domain
    return host == domain or host.endswith("." + domain)


_COOKIE_MULTI_LEVEL_SUFFIXES = {
    "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn", "com.hk", "com.tw", "com.sg",
    "com.jp", "co.jp", "ne.jp", "or.jp", "co.uk", "org.uk", "ac.uk", "co.kr", "com.au",
    "net.au", "com.br", "co.in", "com.mx", "co.nz", "com.tr", "com.vn", "com.my",
}


def _cookie_base_domain(host):
    """URL 主机所属的注册域（带常见二级公共后缀保护，避免把 .co.uk 之类公共后缀卷进允许列表）。"""
    host = str(host or "").lower().strip(".")
    if not host or "." not in host or re.fullmatch(r"[\d.]+", host) or ":" in host:
        return host
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return host
    two = ".".join(parts[-2:])
    if two in _COOKIE_MULTI_LEVEL_SUFFIXES:
        return ".".join(parts[-3:])
    return two


def _link_cookie_allowed_domains(url):
    """本次链接下载可携带的 Cookie 域：URL 自身域/注册域 + 站点注册表里该站的关联 Cookie 域。"""
    try:
        host = (urllib.parse.urlparse(str(url or "")).hostname or "").lower().strip(".")
    except Exception:
        host = ""
    allowed = set()
    if not host:
        return host, allowed
    allowed.add(host)
    base = _cookie_base_domain(host)
    if base and base != host:
        allowed.add(base)
    try:
        if _site_registry is not None and getattr(_site_registry, "cookie_domains_for", None):
            for d in (_site_registry.cookie_domains_for(url=url) or []):
                d = str(d or "").lower().strip(".")
                if d:
                    allowed.add(d)
    except Exception:
        pass
    return host, allowed


def _cookie_value_ascii(value):
    """保证 Cookie 值可安全写入 HTTP 头（requests/yt-dlp 只接受 latin-1，中文值会直接崩溃）。"""
    s = str(value or "").replace("\t", " ").replace("\r", " ").replace("\n", " ")
    if all(ord(ch) < 128 for ch in s):
        return s
    try:
        return urllib.parse.quote(s, safe="!#$%&'()*+-./:<=>?@[]^_`{|}~")
    except Exception:
        return "".join(ch if ord(ch) < 128 else "" for ch in s)


def _link_cookie_records(url):
    """读取 browser_cookies.json 中与 url 关联域匹配的 Cookie；只返回属于本 URL 站点的记录。
    返回 [(domain_col, include_sub, path, secure, expires, name, value, ts)]，按 cookie 名去重取最新。"""
    host, allowed = _link_cookie_allowed_domains(url)
    if not host or not allowed:
        return []
    p = os.path.join(CAPTURE_ROOT, "browser_cookies.json")
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    now = int(time.time())
    recs = {}
    covered = {}   # (base_domain, name) -> True（结构化 jar 已有的同名 Cookie，旧字段不再复活）
    for ent_host, ent in data.items():
        if not isinstance(ent, dict):
            continue
        ts = 0.0
        try:
            ts = float(ent.get("ts") or 0.0)
        except Exception:
            ts = 0.0
        jar = ent.get("jar")
        if isinstance(jar, list):
            for rec in jar:
                if not isinstance(rec, dict):
                    continue
                name = str(rec.get("name") or "").strip()
                if not name:
                    continue
                eh = str(ent_host or "").lower().strip(".")
                dom = str(rec.get("domain") or eh).lower().strip(".")
                host_only = bool(rec.get("host_only"))
                eff = dom
                # 必须属于本 URL 的关联域（或其子域），绝不把无关站点 Cookie 塞进 jar
                if "." not in eff or not any(_cookie_domain_match(eff, a, False) for a in allowed):
                    continue
                covered[(_cookie_base_domain(eff), name)] = True
                try:
                    expires = int(rec.get("expires") or 0)
                except Exception:
                    expires = 0
                if expires and expires <= now:
                    continue
                path = str(rec.get("path") or "/")
                if not path.startswith("/"):
                    path = "/"
                dom_col = eff if host_only else "." + eff.lstrip(".")
                include = "FALSE" if host_only else "TRUE"
                secure = "TRUE" if rec.get("secure") else "FALSE"
                val = _cookie_value_ascii(rec.get("value"))
                rts = 0.0
                try:
                    rts = float(rec.get("ts") or ts or 0.0)
                except Exception:
                    rts = ts
                key = (dom_col, path, name)
                old = recs.get(key)
                if old is None or rts >= old[7]:
                    recs[key] = [dom_col, include, path, secure, max(0, expires), name, val, rts]
        legacy = ent.get("cookies")
        if isinstance(legacy, dict):
            eh = str(ent_host or "").lower().strip(".")
            dom = _cookie_base_domain(eh)
            if "." in dom and any(_cookie_domain_match(dom, a, False) for a in allowed):
                for k, v in legacy.items():
                    name = str(k or "").strip()
                    if not name or (dom, name) in covered:
                        continue
                    val = _cookie_value_ascii(v)
                    key = ("." + dom, "/", name)
                    old = recs.get(key)
                    cand = ["." + dom, "TRUE", "/", "TRUE", 0, name, val, ts]
                    if old is None or ts >= old[7]:
                        recs[key] = cand
    return sorted(recs.values(), key=lambda r: (r[0], r[2], r[5]))


def _link_auth_profile(url, cfg=None):
    """v5.2.1：按 cfg.active_account_profile 或 URL 域名自动匹配账号档案。"""
    try:
        import auth_profiles as _ap
        pid = str((cfg or {}).get("active_account_profile") or "").strip()
        prof = _ap.find_profile(url, profile_id=pid) if pid else None
        if prof is None:
            prof = _ap.find_profile(url)
        return prof
    except Exception:
        return None


def _profile_cookie_domain(profile, url=""):
    domains = [str(d or "").strip().lstrip(".") for d in ((profile or {}).get("domains") or [])]
    domains = [d for d in domains if d]
    host = ""
    try:
        host = (urllib.parse.urlparse(str(url or "")).hostname or "").lower().strip(".")
    except Exception:
        host = ""
    if host:
        for d in sorted(domains, key=len, reverse=True):
            if host == d or host.endswith("." + d):
                return d
        if domains:
            return domains[0]
        return host
    return domains[0] if domains else ""


def _domain_family_overlap(a, b):
    a = str(a or "").lstrip(".").lower()
    b = str(b or "").lstrip(".").lower()
    if not a or not b:
        return False
    return a == b or a.endswith("." + b) or b.endswith("." + a)


def _link_cookie_header(url, cfg=None):
    """把匹配该 URL 主机的 Cookie 拼成 Cookie 请求头（给原生提取器使用）。
    v5.2.1：合并账号档案 Cookie（同名覆盖浏览器采集 Cookie）。"""
    host = ""
    try:
        host = (urllib.parse.urlparse(str(url or "")).hostname or "").lower().strip(".")
    except Exception:
        host = ""
    try:
        req_path = urllib.parse.urlparse(str(url or "")).path or "/"
    except Exception:
        req_path = "/"
    ordered = []
    index = {}
    def _put(name, value):
        if name in index:
            ordered[index[name]] = (name, value)
        else:
            index[name] = len(ordered)
            ordered.append((name, value))
    for rec in _link_cookie_records(url):
        dom_col, include, path, secure, expires, name, value, ts = rec
        host_only = (include == "FALSE")
        if not _cookie_domain_match(host, dom_col, host_only):
            continue
        if expires and expires <= int(time.time()):
            continue
        ck_path = str(path or "/")
        if ck_path != "/" and not (req_path == ck_path or req_path.startswith(ck_path.rstrip("/") + "/")):
            continue
        _put(name, value)
    prof = _link_auth_profile(url, cfg)
    if prof:
        try:
            import auth_profiles as _ap
            for k, v in _ap.parse_cookie_header(prof.get("cookie_header", "")):
                _put(k, v)
        except Exception:
            pass
    return "; ".join("%s=%s" % (k, v) for k, v in ordered)


def _link_cookie_header_cfg(url, cfg=None):
    """兼容旧测试/调用方 monkeypatch 的单参数 _link_cookie_header。"""
    try:
        return _link_cookie_header(url, cfg)
    except TypeError:
        return _link_cookie_header(url)


def _link_auth_headers(url, cfg=None):
    """账号档案中的请求头/UA/Cookie（requests/alt_media 用）。"""
    prof = _link_auth_profile(url, cfg)
    if not prof:
        return {}
    try:
        import auth_profiles as _ap
        return _ap.headers_for(prof, url=url)
    except Exception:
        return {}


def _link_auth_ytdlp_args(url, cfg=None):
    """账号档案里的 UA/自定义请求头 → yt-dlp 参数（Cookie 已合并进临时 cookie_jar）。"""
    prof = _link_auth_profile(url, cfg)
    if not prof:
        return []
    out = []
    try:
        import auth_profiles as _ap
        ua = str(prof.get("user_agent") or "").strip()
        if ua:
            out += ["--user-agent", ua]
        for k, v in _ap.headers_for(prof, url=url).items():
            if k.lower() in ("cookie", "user-agent"):
                continue
            out += ["--add-header", "%s:%s" % (k, v)]
    except Exception:
        return []
    return out


def _insert_before_urls(args, extra, targets=None):
    """把额外 yt-dlp 参数插到末尾目标 URL 列表之前（支持一个或多个 URL）。

    P1-03 实测补充：yt-dlp 参数里 `--proxy http://127.0.0.1:PORT`（以及 --referer
    等）的值本身也是 http(s) URL，旧实现只按“末尾连续 http URL”回退会把代理地址误当
    目标 URL，把额外参数插进 `--proxy` 与其值之间，导致代理失效。调用方传入 targets
    时按精确后缀定位；未传 targets 的旧调用也会在遇到带值选项时停止回退。
    """
    if not extra or not args:
        return list(args)
    items = list(args)
    idx = len(items)
    matched = False
    if targets:
        tlist = [targets] if isinstance(targets, str) else [str(t) for t in targets]
        if tlist and len(items) >= len(tlist) and items[-len(tlist):] == tlist:
            idx = len(items) - len(tlist)
            matched = True
    if not matched:
        _url_value_opts = {
            "--proxy", "--referer", "--add-header", "--cookies", "--cookies-from-browser",
            "--js-runtimes", "--user-agent", "--http-headers", "--impersonate",
            "--ffmpeg-location", "-o", "-f", "-P",
        }
        while idx > 0 and isinstance(items[idx - 1], str) and items[idx - 1].startswith(("http://", "https://")):
            if idx >= 2 and isinstance(items[idx - 2], str) and items[idx - 2] in _url_value_opts:
                break
            idx -= 1
    return items[:idx] + list(extra) + items[idx:]


def _link_cookie_jar_for(url, cfg=None):
    """为单次链接下载生成独立临时 Netscape cookies.txt；无可用 Cookie 时返回空串。
    使用 mkstemp 唯一文件名，多个下载并发进行时互不覆盖、不删别人的文件。
    v5.2.1：合并账号档案 Cookie（同名同族域覆盖浏览器采集 Cookie）。"""
    recs = _link_cookie_records(url)
    prof = _link_auth_profile(url, cfg)
    prof_pairs = []
    prof_dom = ""
    if prof:
        try:
            import auth_profiles as _ap
            prof_pairs = _ap.parse_cookie_header(prof.get("cookie_header", ""))
        except Exception:
            prof_pairs = []
        prof_dom = _profile_cookie_domain(prof, url)
    if not recs and not prof_pairs:
        return ""
    if not prof_pairs or not prof_dom:
        prof_pairs = []
    prof_names = {k for k, _v in prof_pairs}
    lines = ["# Netscape HTTP Cookie File", "# generated by Video Cache Grabber (temporary)"]
    for dom_col, include, path, secure, expires, name, value, ts in recs:
        if prof_pairs and name in prof_names and _domain_family_overlap(dom_col, prof_dom):
            continue
        lines.append("\t".join([dom_col, include, path, secure, str(expires), name, value]))
    dom_ns = "." + prof_dom.lstrip(".")
    for k, v in prof_pairs:
        lines.append("\t".join([dom_ns, "TRUE", "/", "TRUE", "0", k, v]))
    fd, path = -1, ""
    try:
        fd, path = tempfile.mkstemp(prefix="vcg_cookies_", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        return path
    except Exception:
        try:
            if fd >= 0:
                os.close(fd)
        except Exception:
            pass
        try:
            if path:
                os.remove(path)
        except Exception:
            pass
        return ""


_MULTI_PART_SUFFIXES = frozenset((
    # 国家/地区多段公共后缀
    "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn", "co.uk", "org.uk", "ac.uk",
    "co.jp", "ne.jp", "or.jp", "com.hk", "com.tw", "com.mo", "com.sg", "com.au",
    "net.au", "org.au", "co.kr", "or.kr", "co.nz", "co.in", "com.br", "com.mx", "com.tr",
    "co.id", "co.th", "com.vn", "com.my", "com.ph", "co.za", "com.ar", "com.co",
    "com.pe", "com.ua", "com.ru", "com.pl", "com.es", "com.it", "com.de", "com.fr",
    # 多租户共享托管/云平台：不同子域属于不同用户，绝不能视为同站而转发 Cookie/Authorization
    "github.io", "githubusercontent.com", "gitlab.io", "pages.dev", "workers.dev",
    "vercel.app", "netlify.app", "herokuapp.com", "appspot.com", "firebaseapp.com",
    "web.app", "blogspot.com", "wordpress.com", "tumblr.com", "cloudfront.net",
    "amazonaws.com", "azurewebsites.net", "googleusercontent.com", "fastly.net",
    "edgekey.net", "akamaized.net", "sourceforge.io", "readthedocs.io", "surge.sh",
    "now.sh", "fly.dev", "onrender.com", "railway.app", "glitch.me", "repl.co",
    "replit.dev", "wixsite.com", "weebly.com", "squarespace.com", "tistory.com",
    "itch.io", "ngrok.io", "ngrok-free.app", "trycloudflare.com", "ddns.net",
    "no-ip.org", "duckdns.org",
))


def _url_hostname(url):
    try:
        return (urllib.parse.urlparse(str(url or "")).hostname or "").lower().strip(".")
    except Exception:
        return ""


def _credential_site_key(host):
    """注册域/租户边界：github.io、vercel.app 等共享托管平台按子域隔离（L6）。"""
    h = str(host or "").lower().strip(".")
    if not h:
        return ""
    parts = h.split(".")
    if len(parts) < 2:
        return h
    for i in range(len(parts) - 1):
        cand = ".".join(parts[i:])
        if cand in _MULTI_PART_SUFFIXES:
            # 主机本身就是公共后缀（如裸 github.io）时不与任何租户共享
            if i == 0:
                return h
            return ".".join(parts[i - 1:])
    return ".".join(parts[-2:])


def _hosts_share_site(a, b):
    a = str(a or "").lower().strip(".")
    b = str(b or "").lower().strip(".")
    if not a or not b:
        return False
    if a == b:
        return True
    ka, kb = _credential_site_key(a), _credential_site_key(b)
    return bool(ka and kb and ka == kb)


def _media_url_trusted_for_credentials(media_url, page_url, cfg=None):
    """解析出的媒体直链是否属于页面站点/账号档案域，允许携带 Cookie/Authorization。

    跨域 CDN（如 douyinvod.com）绝不转发平台登录态；CDN 自身使用签名 URL 即可下载。
    """
    mh = _url_hostname(media_url)
    ph = _url_hostname(page_url)
    if not mh or not ph:
        return False
    # E6：同站可信还必须同协议、同端口；HTTPS 页面绝不把登录态明文发给 HTTP 媒体地址，
    # 同主机不同端口也视为不同服务，不转发 Cookie/Authorization/自定义认证头。
    try:
        mscheme, _mhost, mport = _safe_headers.url_origin(media_url)
        pscheme, _phost, pport = _safe_headers.url_origin(page_url)
    except Exception:
        return False
    if not mscheme or not pscheme or mscheme != pscheme or mport != pport:
        return False
    if _hosts_share_site(mh, ph):
        return True
    try:
        prof = _link_auth_profile(page_url, cfg)
        for d in ((prof or {}).get("domains") or []):
            d = str(d or "").strip().lstrip(".").lower()
            if d and (mh == d or mh.endswith("." + d)):
                return True
    except Exception:
        pass
    return False


def _headers_for_media_target(media_url, page_url, headers, cfg=None):
    """按目标媒体主机裁剪请求头：跨域 CDN 仅保留安全白名单头，任意自定义认证头一并剥离。"""
    h = dict(headers or {})
    if not h:
        return {}
    if _media_url_trusted_for_credentials(media_url, page_url, cfg):
        return h
    return _safe_headers.filter_cross_origin_headers(h)


def _link_named_basename(cfg, fallback, ext="", *, title="", site="", uploader="",
                         ident="", date=""):
    """直链/解析兜底统一遵守「命名模板」；未开启或模板为空时沿用 fallback。"""
    tpl = normalize_filename_template((cfg or {}).get("filename_template"))
    if tpl and feature_on(cfg or {}, "advanced_features") and not validate_filename_template(tpl, "en"):
        fields = {
            "title": title or fallback,
            "id": ident,
            "site": site,
            "uploader": uploader,
            "date": date or time.strftime("%Y%m%d"),
        }
        name = render_filename(tpl, fields, ext="", fallback=fallback, n=110)
        if name:
            return name
    return sanitize_filename(fallback, 80)


def _link_audio_extract_cfg(cfg):
    """仅音频/视频原声列表：强制抽取完整音轨并删除源视频，避免留下两份文件。"""
    c = dict(cfg or {})
    c["post_audio_only"] = True
    c["post_container"] = "m4a"
    c["post_remove_source"] = True
    c["remove_source"] = True
    return c


def _link_history_site_kind(url):
    """按链接推断站点显示名与直播/普通链接类型，避免历史里固定空白站名与 link 徽标（L4）。"""
    site, kind = "", "link"
    sid = ""
    try:
        if _site_extractors is not None:
            sid = str(_site_extractors.detect_site(url) or "")
    except Exception:
        sid = ""
    if not sid:
        try:
            host = _url_hostname(url)
            path = urllib.parse.urlparse(str(url or "")).path or "/"
            st = _site_registry.match_site(host, path) if _site_registry is not None else None
            if isinstance(st, dict):
                sid = str(st.get("id") or st.get("site_id") or "")
        except Exception:
            sid = ""
    if sid:
        try:
            st = _site_registry.site_by_id(sid) if _site_registry is not None else None
            if isinstance(st, dict):
                site = str(st.get("zh") or st.get("name") or sid)
            else:
                site = sid
        except Exception:
            site = sid
    if not site:
        site = _url_hostname(url)
    try:
        if _site_extractors is not None and sid and _site_extractors.is_live_url(url, sid):
            kind = "live"
    except Exception:
        pass
    return site, kind


def _record_link_download_history(files, url, site="", kind=""):
    """只记录后处理完成后的最终成品文件，保证一次下载只产生一条有效历史记录。"""
    _site, _kind = _link_history_site_kind(url)
    site = str(site or _site or "")
    kind = str(kind or _kind or "link")
    n = 0
    for fp in files or []:
        if not fp or not os.path.isfile(fp):
            continue
        try:
            _sz = os.path.getsize(fp)
        except Exception:
            _sz = 0
        try:
            append_download_history({
                "site": site, "title": os.path.basename(fp), "file": fp,
                "bytes": _sz, "kind": kind, "url": url})
            n += 1
        except Exception:
            pass
    return n


_IMAGE_LINK_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif", ".heic", ".jfif")


def _apply_link_postprocess(filepath, url, cfg, on_line=None, cancel_event=None):
    """链接下载（GUI/CLI/API/MCP）成功后统一执行 v5.1.0 后处理与 B 站弹幕保存。
    返回 (最终文件路径, 附加说明)；任何失败都保留源文件，绝不让后处理失败吞掉已下载文件。"""
    if not filepath or not os.path.isfile(filepath):
        return filepath, ""
    # 图集图片不参与转码/抽音频/封面等视频后处理，避免逐张出现“后处理跳过”噪音提示
    if str(filepath).lower().endswith(_IMAGE_LINK_EXTS):
        return filepath, ""
    try:
        import postprocess as _pp
    except Exception:
        return filepath, ""
    raw = _pp.options_from_config(cfg or {})
    try:
        opts = _pp.normalize_options(raw, env={})
    except Exception:
        return filepath, ""
    notes = []
    # 1) B 站弹幕（与网页捕获路径一致：生成 .danmaku.xml / .danmaku.ass）
    if opts.get("bili_danmaku"):
        try:
            base, _ = os.path.splitext(filepath)
            extra = _pp.save_bilibili_danmaku(base, url=url,
                                              log=(lambda s: on_line(s)) if on_line else None)
            if extra:
                notes.append("已保存 B 站弹幕（%d 个文件）" % len(extra))
        except Exception as e:
            notes.append("弹幕保存跳过：" + repr(e)[:120])
    # 2) 转码/音频提取/字幕/封面/元数据（与网页捕获路径共用 postprocess_file）
    info_path = os.path.splitext(filepath)[0] + ".info.json"
    info = info_path if os.path.isfile(info_path) else {"webpage_url": url}
    out_file = filepath
    try:
        res = _pp.postprocess_file(
            filepath, opts=opts, info=info,
            ffmpeg=FFMPEG if os.path.isfile(FFMPEG) else "",
            cancel=cancel_event,
            log=(lambda s: on_line(s)) if on_line else None)
        if res.get("ok") and res.get("changed") and res.get("output"):
            out_file = res["output"]
            notes.append("后处理完成：" + os.path.basename(out_file))
        elif not res.get("ok") and res.get("error"):
            notes.append("后处理跳过（保留原文件）：" + str(res.get("error"))[:160])
        _extras = res.get("extras") or []
        if res.get("ok") and _extras:
            notes.append("附加产物 %d 个：%s" % (len(_extras), ", ".join(os.path.basename(x) for x in _extras[:3])))
        for _w in (res.get("warnings") or [])[:3]:
            notes.append("提示：" + str(_w)[:120])
    except Exception as e:
        notes.append("后处理异常（保留原文件）：" + repr(e)[:120])
    return out_file, "；".join(notes)


def _postprocess_playlist_extras(files, url, cfg, on_line=None, cancel_event=None):
    """合集/图集多文件：返回的单个 fp 由 run_link_download 后处理；这里处理第 2..N 个文件。
    返回 (新的文件列表, 汇总说明)。"""
    out = list(files or [])
    notes = []
    for i in range(1, len(out)):
        fp = out[i]
        if not fp or not os.path.isfile(fp):
            continue
        if str(fp).lower().endswith(_IMAGE_LINK_EXTS):
            continue
        try:
            nf, note = _apply_link_postprocess(fp, url, cfg or {}, on_line=on_line,
                                               cancel_event=cancel_event)
            if nf:
                out[i] = nf
            if note:
                notes.append(note)
        except Exception as e:
            notes.append("后处理异常（保留原文件）：" + repr(e)[:120])
    return out, "\n".join(notes)


def _nmre_link_fallback(url, cfg, on_line=None, on_progress=None, cancel_event=None,
                        proc_holder=None):
    """v5.3.0：HLS/DASH 直链的第二引擎兜底（N_m3u8DL-RE；仅 yt-dlp 失败后调用）。

    返回 (成品文件路径, 错误文本)。严格遵守主流程规则：取消信号、大文件确认（暂停→弹窗→恢复/终止）、
    代理策略（解析失败不静默直连）、直播限时（live_record_minutes）、产物校验与临时目录清理。
    """
    if _nmre_engine is None:
        return "", ""
    try:
        exe = _nmre_engine.find_nmre(runtime_dir=RUNTIME, engine_dir=ENGINE)
    except Exception:
        exe = ""
    if not exe:
        return "", ""
    lg = _norm_language((cfg or {}).get("language", "zh"))
    if (cancel_event is not None and cancel_event.is_set()) or shutdown_requested():
        return "", "已取消下载"
    ffmpeg = FFMPEG if os.path.isfile(FFMPEG) else ""
    if not ffmpeg:
        return "", ""
    out_dir = (cfg or {}).get("link_dir") or "."
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception as e:
        return "", "无法创建链接下载目录：%r" % (e,)
    try:
        before = set(os.listdir(out_dir))
    except Exception:
        before = set()
    tmp_root = ""
    try:
        try:
            proxy, perr = resolve_link_proxy(url, cfg or {})
        except Exception as e:
            return "", "解析代理配置失败：%r" % (e,)
        if perr:
            return "", perr
        try:
            import proxy_transport as _pt_nm
            _nm_strict_url = _pt_nm.current_strict_egress_url()
        except Exception:
            _nm_strict_url = ""
        if _nm_strict_url:
            proxy = _nm_strict_url
        hdr = {}
        try:
            hdr.update(_link_auth_headers(url, cfg))
        except Exception:
            pass
        try:
            _ck = _link_cookie_header_cfg(url, cfg)
            if _ck:
                hdr["Cookie"] = _ck
        except Exception:
            pass
        # 扩展名/Cookie 就绪后再嗅探无后缀签名流地址（/stream?token=...）
        try:
            _detect = getattr(_nmre_engine, "detect_media_kind", None)
            if callable(_detect):
                _kind = _detect(url, headers=hdr, proxy=proxy)
            else:
                _kind = _nmre_engine.media_kind(url)
        except Exception:
            _kind = ""
        if not _kind:
            return "", ""
        # 直播/点播判定：True 直播，False 点播，None 无法判定。
        # 无法判定时按直播保护（空闲看门狗 + 有限时长上限），绝不无上限挂到磁盘满。
        _live_res = None
        try:
            _live_res = _nmre_engine.manifest_is_live(url, headers=hdr, proxy=proxy, timeout=8.0)
        except Exception:
            _live_res = None
        is_live = _live_res is not False
        live_unknown = _live_res is None
        live_min = -1
        max_sec = 0
        if is_live:
            try:
                live_min = int((cfg or {}).get("live_record_minutes", -1))
            except Exception:
                live_min = -1
            if not live_unknown and live_min == 0:
                return "", ""
            if live_unknown:
                # 未知流兜底：即使设置“不限时”，也只给 2 小时安全上限并启用空闲看门狗
                max_sec = (live_min * 60) if live_min > 0 else 7200
                if on_line:
                    try:
                        on_line(_i18n.pick(
                            lg, "无法判定直播/点播，已启用安全保护（空闲 120 秒停止，最长 120 分钟）",
                            "Could not determine live/VOD; safety guard enabled (idle 120s, max 120min)"))
                    except Exception:
                        pass
            elif live_min > 0:
                max_sec = live_min * 60
        try:
            _u = urllib.parse.urlparse(url)
            _raw_base = urllib.parse.unquote(os.path.basename(_u.path or ""))
            _raw_base = os.path.splitext(_raw_base)[0]
            _title = (_raw_base or (_u.hostname or "") or url)[:120]
            _site = _u.hostname or ""
        except Exception:
            _raw_base, _title, _site = "", url[:120], ""
        tmp_root = os.path.join(out_dir, ".nmre_tmp_%d_%d" % (os.getpid(), int(time.time() * 1000)))
        save_dir = os.path.join(tmp_root, "out")
        tmp_dir = os.path.join(tmp_root, "tmp")
        os.makedirs(save_dir, exist_ok=True)
        os.makedirs(tmp_dir, exist_ok=True)
        if on_line:
            try:
                on_line(_i18n.pick(
                    lg, "yt-dlp 未成功，尝试 N_m3u8DL-RE 兜底下载…",
                    "yt-dlp failed; trying N_m3u8DL-RE fallback…"))
            except Exception:
                pass
        lc_state = {"allowed": False}
        thr = 0
        if _download_confirm is not None:
            try:
                thr = int(_download_confirm.threshold_bytes())
            except Exception:
                thr = 0

        def _lc_confirm(proc, size):
            if _download_confirm is None or lc_state["allowed"]:
                return True, ""
            try:
                if not _download_confirm.needs_confirm(int(size or 0)):
                    lc_state["allowed"] = True
                    return True, ""
            except Exception:
                return True, ""
            if on_line:
                try:
                    on_line(_i18n.pickf(
                        lg, "检测到文件约 {s}（超过 {lim}），等待确认是否继续下载…",
                        "File is about {s} (over {lim}); waiting for confirmation…",
                        s=_download_confirm.format_size(int(size or 0)),
                        lim=_download_confirm.threshold_text()))
                except Exception:
                    pass
            try:
                _allow, _why = _download_confirm.maybe_pause_and_confirm(
                    proc, int(size or 0), title=_title, site=_site, kind="link",
                    cancel_event=cancel_event)
            except Exception:
                return True, ""
            if _allow:
                lc_state["allowed"] = True
                return True, ""
            return False, _download_confirm.declined_message(int(size or 0), _why)

        def _popen(cmd, **kw):
            return _spawn_process(cmd, track=proc_holder, kind="download", **kw)

        def _cancel_check():
            return bool((cancel_event is not None and cancel_event.is_set())
                        or shutdown_requested())

        _ok_nm, _fp_nm, _err_nm = _nmre_engine.download(
            url, save_dir, save_name="nmre_out", headers=hdr, proxy=proxy, ffmpeg_path=ffmpeg,
            live=is_live, max_sec=max_sec, tmp_dir=tmp_dir,
            thread_count=1 if is_live else 6, timeout=30, retry_count=3,
            idle_timeout=120 if is_live else 0,
            nmre_path=exe, popen=_popen, cancel_check=_cancel_check,
            timeout_limit=(max_sec + 180.0) if (is_live and max_sec > 0) else None,
            large_confirm=_lc_confirm, confirm_threshold=thr)
        if (cancel_event is not None and cancel_event.is_set()) or shutdown_requested():
            return "", "已取消下载"
        if not _ok_nm or not _fp_nm or not os.path.isfile(_fp_nm):
            return "", str(_err_nm or "")
        ext = os.path.splitext(_fp_nm)[1].lower() or ".mp4"
        if ext not in (".mp4", ".mkv", ".ts", ".m4a", ".flv", ".webm"):
            ext = ".mp4"
        _fb = sanitize_filename(_title, 80)
        if not _fb or _fb == "视频":
            _fb = sanitize_filename(_site or "视频", 60)
        _ident = hashlib.sha1(str(url or "").encode("utf-8", "replace")).hexdigest()[:8]
        base = _link_named_basename(
            cfg or {}, _fb, ext, title=_title or _fb, site=_site,
            uploader="", ident=_ident, date=time.strftime("%Y%m%d"))
        if not base:
            base = _fb
        dest = os.path.join(out_dir, base + ext)
        if os.path.basename(dest) in before or os.path.exists(dest):
            for _i in range(1, 1000):
                _cand = os.path.join(out_dir, "%s_%d%s" % (base, _i, ext))
                if os.path.basename(_cand) not in before and not os.path.exists(_cand):
                    dest = _cand
                    break
        try:
            shutil.move(_fp_nm, dest)
        except Exception as e:
            return "", "保存 N_m3u8DL-RE 产物失败：%r" % (e,)
        try:
            _sz = os.path.getsize(dest)
        except Exception:
            _sz = 0
        if _sz < 512 or not _media_artifact_ok(dest, "video", ffmpeg_path=FFMPEG):
            try:
                os.remove(dest)
            except Exception:
                pass
            return "", "N_m3u8DL-RE 兜底产物校验失败"
        # 下载历史统一在 run_link_download 后处理完成之后写入，避免改名/抽音频后出现幽灵行。
        if on_progress:
            try:
                on_progress(100.0)
            except Exception:
                pass
        if on_line:
            try:
                on_line("FILE:" + dest)
            except Exception:
                pass
        return dest, ""
    except Exception as e:
        return "", "N_m3u8DL-RE 兜底异常：%r" % (e,)
    finally:
        try:
            if isinstance(proc_holder, dict):
                proc_holder.pop("proc", None)
        except Exception:
            pass
        if tmp_root:
            try:
                if _nmre_engine is not None:
                    _nmre_engine.remove_tree(tmp_root)
                else:
                    shutil.rmtree(tmp_root, ignore_errors=True)
            except Exception:
                pass


def _media_parser_link_fallback(url, cfg, on_line=None, on_progress=None,
                                cancel_event=None, proc_holder=None, selection=None):
    """v5.3.0：media-parser（MIT 移植）中文平台解析兜底。

    仅在常规下载、N_m3u8DL-RE 直链兜底、非标准媒体适配都未命中后调用。
    返回 (ok, message, first_file)；未识别平台时静默返回 (False, "", "")。
    严格沿用主流程规则：显式代理策略、1GB 大文件确认、取消、磁盘空间检查、产物校验、
    后处理与下载历史。
    """
    if _media_parser_bridge is None:
        return False, "", ""
    try:
        if not _media_parser_bridge.available():
            return False, "", ""
        _plat = _media_parser_bridge.detect_platform(url)
        if not _plat:
            return False, "", ""
    except Exception:
        return False, "", ""
    lg = _norm_language((cfg or {}).get("language", "zh"))
    if (cancel_event is not None and cancel_event.is_set()) or shutdown_requested():
        return False, "", ""
    out_dir = (cfg or {}).get("link_dir") or "."
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception as e:
        return False, "无法创建链接下载目录：%r" % (e,), ""
    try:
        before = set(os.listdir(out_dir))
    except Exception:
        before = set()
    try:
        proxy, perr = resolve_link_proxy(url, cfg or {})
    except Exception as e:
        return False, "解析代理配置失败：%r" % (e,), ""
    if perr:
        return False, perr, ""
    try:
        import proxy_transport as _pt_mpf
        _mp_strict_url = _pt_mpf.current_strict_egress_url()
    except Exception:
        _mp_strict_url = ""
    if _mp_strict_url:
        proxy = _mp_strict_url
    hdr = {"Referer": url}
    try:
        hdr.update(_link_auth_headers(url, cfg))
    except Exception:
        pass
    _ck = ""
    try:
        _ck = _link_cookie_header_cfg(url, cfg) or ""
    except Exception:
        _ck = ""
    if _ck:
        hdr["Cookie"] = _ck
    try:
        if on_line:
            on_line(_i18n.pickf(
                lg, "常规下载未命中，尝试 media-parser 中文平台解析（{p}）…",
                "Regular download missed; trying media-parser platform parser ({p})…",
                p=_plat))
    except Exception:
        pass
    try:
        res = _media_parser_bridge.parse_url(url, proxy=proxy, cookie=_ck, timeout=30.0)
    except Exception as e:
        res = {"ok": False, "skipped": False, "error": "解析异常：%r" % (e,)}
    if not res.get("ok"):
        if res.get("skipped"):
            return False, "", ""
        return False, str(res.get("error") or "media-parser 未解析到媒体"), ""
    if (cancel_event is not None and cancel_event.is_set()) or shutdown_requested():
        return False, "已取消下载", ""
    # v5.3.0：尊重「清晰度上限」的仅音频设定；平台只给整段视频时由后处理抽音轨
    _q_sel = "best"
    try:
        _q_sel = _fmt_policy.norm_quality((cfg or {}).get("video_quality", "best"))
    except Exception:
        _q_sel = "best"
    if isinstance(selection, dict):
        # 从四列表（视频 / 音频 / 背景音乐 / 图片）中按稳定身份选回原条目并重新解析下载
        _lists = _media_parser_bridge.media_lists(res)
        _chosen = _select_media_list_entry(_lists, selection)
        if _chosen is None:
            return False, "所选媒体条目已不存在，请重新解析链接", ""
        items = [_chosen]
    else:
        items = _media_parser_bridge.plan_items(res, prefer_audio=(_q_sel == "audio"))
    if not items:
        return False, str(res.get("error") or "media-parser 未解析到可下载媒体"), ""
    # v5.3.0：平台解析器内部已按平台最优档取流，不再暴露多档位，故上限无法在这一层裁剪；
    # 明确告知用户，避免以为「清晰度上限」失效（仅音频已在上面的 prefer_audio 处理）。
    if _q_sel not in ("best", "audio"):
        try:
            if on_line:
                on_line(_i18n.pickf(
                    lg, "提示：该平台解析兜底按平台提供的最优清晰度下载，不受「清晰度上限 {q}p」限制。",
                    "Note: this platform-parser fallback uses the platform's best rendition; "
                    "the {q}p cap does not apply here.", q=_q_sel))
        except Exception:
            pass
    _title = str(res.get("title") or res.get("desc") or _plat or "视频")
    _base_fb = sanitize_filename(_title, 80)
    _base_fb = re.sub(r"(?i)\.(mp4|mov|mkv|webm|flv|m4v|ts|m4a|mp3|aac|jpg|jpeg|png|webp|gif)$", "", _base_fb).strip(" .") or "视频"
    _fields_uploader = str(res.get("author_name") or "")
    _fields_ident = hashlib.sha1(str(res.get("resolved_url") or url or "").encode("utf-8", "replace")).hexdigest()[:8]
    base = _link_named_basename(
        cfg or {}, _base_fb, "", title=_title, site=_plat, uploader=_fields_uploader,
        ident=_fields_ident, date=time.strftime("%Y%m%d"))
    if not base:
        base = _base_fb
    ffmpeg = FFMPEG if os.path.isfile(FFMPEG) else ""
    nmre_path = ""
    if _nmre_engine is not None:
        try:
            nmre_path = _nmre_engine.find_nmre(runtime_dir=RUNTIME, engine_dir=ENGINE) or ""
        except Exception:
            nmre_path = ""
    tmp_root = os.path.join(out_dir, ".mp_tmp_%d_%d" % (os.getpid(), int(time.time() * 1000)))
    save_dir = os.path.join(tmp_root, "out")
    tmp_dir = os.path.join(tmp_root, "tmp")
    try:
        os.makedirs(save_dir, exist_ok=True)
        os.makedirs(tmp_dir, exist_ok=True)
    except Exception as e:
        return False, "无法创建 media-parser 临时目录：%r" % (e,), ""
    lc_state = {"allowed": False}
    thr = 0
    if _download_confirm is not None:
        try:
            thr = int(_download_confirm.threshold_bytes())
        except Exception:
            thr = 0

    def _lc_confirm(proc, size):
        if _download_confirm is None or lc_state["allowed"]:
            return True, ""
        try:
            if not _download_confirm.needs_confirm(int(size or 0)):
                lc_state["allowed"] = True
                return True, ""
        except Exception:
            return True, ""
        try:
            if on_line:
                on_line(_i18n.pickf(
                    lg, "检测到文件约 {s}（超过 {lim}），等待确认是否继续下载…",
                    "File is about {s} (over {lim}); waiting for confirmation…",
                    s=_download_confirm.format_size(int(size or 0)),
                    lim=_download_confirm.threshold_text()))
        except Exception:
            pass
        try:
            _allow, _why = _download_confirm.maybe_pause_and_confirm(
                proc, int(size or 0), title=_title[:80], site=_plat, kind="link",
                cancel_event=cancel_event)
        except Exception:
            return True, ""
        if _allow:
            lc_state["allowed"] = True
            return True, ""
        return False, _download_confirm.declined_message(int(size or 0), _why)

    def _popen(cmd, **kw):
        return _spawn_process(cmd, track=proc_holder, kind="download", **kw)

    def _cancel_check():
        return bool((cancel_event is not None and cancel_event.is_set())
                    or shutdown_requested())

    files = []
    errs = []
    notes = []
    _had_live = False
    try:
        n = len(items)
        for idx, it in enumerate(items):
            if _cancel_check():
                return False, "已取消下载", ""
            it = dict(it)
            _item_hdr = _headers_for_media_target(it["url"], url, hdr, cfg or {})
            if it.get("kind") in ("video", "audio") and _nmre_engine is not None:
                _is_stream = False
                try:
                    _detect = getattr(_nmre_engine, "detect_media_kind", None)
                    if callable(_detect):
                        _is_stream = bool(_detect(it["url"], headers=_item_hdr, proxy=proxy))
                    else:
                        _is_stream = bool(_nmre_engine.is_hls_or_dash_url(it["url"]))
                except Exception:
                    _is_stream = False
                it["_is_stream"] = bool(_is_stream)
                if _is_stream:
                    _live_res = None
                    try:
                        _live_res = _nmre_engine.manifest_is_live(
                            it["url"], headers=_item_hdr, proxy=proxy, timeout=8.0)
                    except Exception:
                        _live_res = None
                    _is_live_stream = _live_res is not False
                    _live_unknown = _live_res is None
                    if _is_live_stream:
                        try:
                            _lmin = int((cfg or {}).get("live_record_minutes", -1))
                        except Exception:
                            _lmin = -1
                        if not _live_unknown and _lmin == 0:
                            notes.append("直播录制已关闭，已跳过直播流")
                            continue
                        it["_live"] = True
                        if _live_unknown:
                            it["_max_sec"] = (_lmin * 60) if _lmin > 0 else 7200
                            notes.append("无法判定直播/点播，已启用安全保护（空闲 120 秒，最长 120 分钟）")
                        else:
                            it["_max_sec"] = (_lmin * 60) if _lmin > 0 else 0
            save_name = base if n == 1 else "%s_%d" % (base, idx + 1)
            _is_live_item = bool(it.get("_live"))
            _max_sec = int(it.get("_max_sec") or 0)
            _cb = None
            if on_progress:
                def _progress_cb(frac, _i=idx, _n=n, _func=on_progress):
                    try:
                        _func((_i + float(frac or 0)) * 100.0 / max(1, _n))
                    except Exception:
                        pass
                _cb = _progress_cb
            try:
                _ok, _fp, _err = _media_parser_bridge.download_media_item(
                    it["url"], save_dir, save_name, kind=it.get("kind", "video"),
                    headers=_item_hdr, proxy=proxy, ffmpeg_path=ffmpeg, nmre_path=nmre_path,
                    tmp_dir=tmp_dir, cancel_check=_cancel_check, on_progress=_cb,
                    timeout=30.0, large_confirm=_lc_confirm, confirm_threshold=thr,
                    nmre_popen=_popen, live=_is_live_item, max_sec=_max_sec,
                    is_stream=bool(it.get("_is_stream")))
            except Exception as e:
                _ok, _fp, _err = False, "", "media-parser 下载异常：%r" % (e,)
            if _cancel_check():
                return False, "已取消下载", ""
            if not _ok or not _fp or not os.path.isfile(_fp):
                _emsg = str(_err or "下载失败")
                if any(_tok in _emsg for _tok in ("等待用户确认", "用户取消下载", "已取消", "磁盘空间不足",
                                                   "不允许", "拦截")):
                    return False, _emsg, ""
                errs.append("%s：%s" % (it.get("kind", "video"), _emsg[:160]))
                continue
            _ext = os.path.splitext(_fp)[1].lower()
            if _ext not in (".mp4", ".mkv", ".ts", ".m4a", ".flv", ".webm", ".mp3",
                            ".aac", ".ogg", ".wav", ".flac", ".jpg", ".jpeg", ".png",
                            ".webp", ".gif", ".avif", ".bmp"):
                _ext = {"video": ".mp4", "audio": ".m4a", "image": ".jpg"}.get(it.get("kind"), ".mp4")
            dest = os.path.join(out_dir, save_name + _ext)
            if os.path.basename(dest) in before or os.path.exists(dest):
                for _i in range(1, 1000):
                    _cand = os.path.join(out_dir, "%s_%d%s" % (save_name, _i, _ext))
                    if os.path.basename(_cand) not in before and not os.path.exists(_cand):
                        dest = _cand
                        break
            try:
                shutil.move(_fp, dest)
            except Exception as e:
                errs.append("保存解析产物失败：%r" % (e,))
                continue
            try:
                _sz = os.path.getsize(dest)
            except Exception:
                _sz = 0
            _kind = it.get("kind", "video")
            _valid = False
            if _kind == "image":
                try:
                    _valid = _sz > 0 and bool(_media_parser_bridge.looks_like_image(dest))
                except Exception:
                    _valid = _sz > 0
            elif _kind == "audio":
                _valid = _sz >= 256 and _media_artifact_ok(dest, "audio", ffmpeg_path=ffmpeg)
            else:
                _valid = _sz >= 512 and _media_artifact_ok(dest, "video", ffmpeg_path=ffmpeg)
            if not _valid:
                try:
                    os.remove(dest)
                except Exception:
                    pass
                errs.append("解析产物校验失败（%s）" % _kind)
                continue
            if _is_live_item:
                _had_live = True
            files.append({"path": dest, "kind": _kind, "extract_audio": bool(it.get("extract_audio"))})
            before.add(os.path.basename(dest))
        if not files:
            if notes and not errs:
                return False, "；".join(notes)[:300], ""
            _em = "；".join(errs)[:300] if errs else "未获取到可下载文件"
            if notes:
                _em = (_em + "；" + "；".join(notes))[:300]
            return False, _em, ""
        # 后处理（转码/抽音频/元数据/封面/字幕等设置）与下载历史
        final_files = []
        pp_notes = []
        for _entry in files:
            _fp = _entry["path"]
            _nfp = _fp
            if _entry["kind"] == "image":
                # 图集图片不参与转码/抽音频后处理，避免逐张产生无意义的“后处理跳过”提示
                if os.path.isfile(_nfp) and _nfp not in final_files:
                    final_files.append(_nfp)
                continue
            _req_audio = bool(_entry.get("extract_audio"))
            _pp_cfg = (_link_audio_extract_cfg(cfg or {}) if _req_audio
                       else (cfg or {}))
            _pp_failed_note = ""
            try:
                _nf2, _pnote = _apply_link_postprocess(
                    _fp, url, _pp_cfg, on_line=on_line, cancel_event=cancel_event)
                if _nf2 and os.path.isfile(_nf2):
                    _nfp = _nf2
                if _pnote:
                    pp_notes.append(_pnote)
            except Exception as _pe:
                _pp_failed_note = repr(_pe)[:120]
                pp_notes.append("后处理异常（保留原文件）：" + repr(_pe)[:100])
            if _req_audio:
                # L8：抽原声失败时绝不能把源视频 mp4 当成“音频”成功落盘；
                # 只接受真正生成的音频文件（扩展名+非空+不是源文件本身）。
                _aexts = (".m4a", ".mp3", ".aac", ".flac", ".wav", ".ogg", ".opus")
                _out_ok = False
                try:
                    _same_src = os.path.normcase(os.path.abspath(_nfp)) == os.path.normcase(os.path.abspath(_fp))
                    _out_ok = bool(_nfp and os.path.isfile(_nfp) and not _same_src
                                   and os.path.splitext(_nfp)[1].lower() in _aexts
                                   and os.path.getsize(_nfp) > 0)
                except Exception:
                    _out_ok = False
                if not _out_ok:
                    try:
                        if os.path.isfile(_fp):
                            os.remove(_fp)
                    except Exception:
                        pass
                    try:
                        if _nfp and os.path.isfile(_nfp) and os.path.normcase(os.path.abspath(_nfp)) != os.path.normcase(os.path.abspath(_fp)):
                            os.remove(_nfp)
                    except Exception:
                        pass
                    _detail = _pp_failed_note or (pp_notes[-1] if pp_notes else "")
                    return False, _i18n.pickf(
                        lg, "提取原声失败：未生成有效音频文件（{d}）",
                        "Original-audio extraction failed: no valid audio file produced ({d})",
                        d=_detail[:160]), ""
            if _nfp not in final_files and os.path.isfile(_nfp):
                final_files.append(_nfp)
        if not final_files:
            return False, "解析产物后处理失败", ""
        _record_link_download_history(
            final_files, url, site=_plat, kind=("live" if _had_live else "link"))
        for _fp in final_files:
            if on_line:
                try:
                    on_line("FILE:" + _fp)
                except Exception:
                    pass
        if on_progress:
            try:
                on_progress(100.0)
            except Exception:
                pass
        _msg = _i18n.pickf(
            lg, "下载完成（media-parser 中文平台解析兜底，共 {n} 个文件）",
            "Download complete ({n} files via media-parser fallback)",
            n=len(final_files))
        _extra = []
        if errs:
            _extra.append("部分条目失败：" + "；".join(errs)[:160])
        if notes:
            _extra.extend(notes)
        if pp_notes:
            _extra.extend(pp_notes)
        if _extra:
            _msg = (_msg + "\n" + "\n".join(_extra)).strip()[:900]
        return True, _msg, final_files[0]
    finally:
        try:
            if isinstance(proc_holder, dict):
                proc_holder.pop("proc", None)
        except Exception:
            pass
        try:
            if _nmre_engine is not None:
                _nmre_engine.remove_tree(tmp_root)
            else:
                shutil.rmtree(tmp_root, ignore_errors=True)
        except Exception:
            pass


def preview_link_media_lists(url, cfg=None):
    """解析中文平台链接并返回四个独立列表（视频 / 音频 / 背景音乐 / 图片）供界面选择下载。

    仅做解析、不下载；每次点击下载单项时会重新解析获取新鲜签名地址。
    """
    cfg = cfg or {}
    lg = _norm_language(cfg.get("language", "zh"))
    out = {"ok": False, "error": "", "platform": "", "title": "", "cover_url": "",
           "video": [], "audio": [], "bgm": [], "image": []}
    if _media_parser_bridge is None:
        out["error"] = _i18n.pick(lg, "中文平台解析组件不可用", "Platform parser component unavailable")
        return out
    try:
        if not _media_parser_bridge.available():
            out["error"] = _i18n.pick(lg, "中文平台解析组件不可用", "Platform parser component unavailable")
            return out
        plat = _media_parser_bridge.detect_platform(url)
    except Exception as e:
        out["error"] = _i18n.pickf(lg, "解析组件异常：{s}", "Parser error: {s}", s=str(e)[:120])
        return out
    if not plat:
        out["error"] = _i18n.pick(lg, "该链接不在中文平台解析列表中，可直接下载或换用支持平台",
                                   "This link is not in the platform parser list; try direct download")
        return out
    try:
        proxy, perr = resolve_link_proxy(url, cfg)
    except Exception as e:
        out["error"] = _i18n.pickf(lg, "解析代理配置失败：{s}", "Proxy setup failed: {s}", s=str(e)[:120])
        return out
    if perr:
        out["error"] = str(perr)
        return out
    try:
        ck = _link_cookie_header_cfg(url, cfg) or ""
    except Exception:
        ck = ""
    try:
        res = _media_parser_bridge.parse_url(url, proxy=proxy, cookie=ck, timeout=30.0)
    except Exception as e:
        out["error"] = _i18n.pickf(lg, "解析失败：{s}", "Parse failed: {s}", s=str(e)[:120])
        return out
    if not isinstance(res, dict) or not res.get("ok"):
        out["error"] = str((res or {}).get("error") or _i18n.pick(
            lg, "未解析到可下载媒体", "No downloadable media found"))[:240]
        return out
    try:
        lists = _media_parser_bridge.media_lists(res, lang=lg)
    except Exception as e:
        out["error"] = _i18n.pickf(lg, "生成媒体列表失败：{s}", "Building media lists failed: {s}", s=str(e)[:120])
        return out
    def _pub(items):
        out_items = []
        for it in items or []:
            if not isinstance(it, dict) or not it.get("url"):
                continue
            out_items.append({
                "url": str(it.get("url") or ""),
                "kind": str(it.get("kind") or "video"),
                "role": str(it.get("role") or "video"),
                "extract_audio": bool(it.get("extract_audio")),
                "list_key": str(it.get("list_key") or ""),
                "index": int(it.get("index") or 0),
                "label": str(it.get("label") or ""),
                "title": str(it.get("title") or ""),
                "cover_url": str(it.get("cover_url") or res.get("cover_url") or ""),
            })
        return out_items
    out.update({
        "ok": True, "platform": str(res.get("platform") or plat),
        "title": str(res.get("title") or res.get("desc") or ""),
        "cover_url": str(res.get("cover_url") or ""),
        "video": _pub(lists.get("video")),
        "audio": _pub(lists.get("audio")),
        "bgm": _pub(lists.get("bgm")),
        "image": _pub(lists.get("image")),
    })
    return out


_MEDIA_VOLATILE_QUERY_KEYS = frozenset((
    "sign", "signature", "sig", "token", "expires", "expire", "exp", "e", "t", "ts",
    "timestamp", "nonce", "rand", "random", "rnd", "auth_key", "authkey", "wssecret",
    "wstime", "txsecret", "txtime", "policy", "key-pair-id", "ossaccesskeyid",
    "security-token", "x-amz-signature", "x-amz-expires", "x-amz-credential",
    "x-amz-security-token", "x-amz-algorithm", "x-amz-signedheaders", "x-amz-date",
    "x-goog-signature", "x-goog-expires", "x-goog-credential", "x-goog-date",
))


def _media_url_stable_key(u):
    """去掉一次性签名参数后的媒体身份键：路径 + 非签名查询参数（忽略主机与 scheme）。"""
    try:
        p = urllib.parse.urlsplit(str(u or "").strip())
        path = re.sub(r"/{2,}", "/", p.path or "/")
        kept = []
        for k, v in urllib.parse.parse_qsl(p.query or "", keep_blank_values=True):
            kl = str(k or "").strip().lower()
            if (not kl or kl in _MEDIA_VOLATILE_QUERY_KEYS
                    or kl.startswith("x-amz-") or kl.startswith("x-goog-")
                    or kl.endswith("token") or kl.endswith("signature") or kl.endswith("_sign")):
                continue
            kept.append((kl, v))
        kept.sort()
        return path + "?" + "&".join("%s=%s" % (k, v) for k, v in kept)
    except Exception:
        return str(u or "").split("?", 1)[0].split("#", 1)[0]


def _media_url_path_key(u):
    try:
        return re.sub(r"/{2,}", "/", urllib.parse.urlsplit(str(u or "").strip()).path or "/")
    except Exception:
        return str(u or "").split("?", 1)[0].split("#", 1)[0]


def _select_media_list_entry(lists, selection):
    """重新解析后按媒体身份稳定选回原条目，不按会随重排变化的 index 猜（L3）。"""
    lkey = str(selection.get("list_key") or "")
    bucket = [dict(x) for x in ((lists or {}).get(lkey) or []) if isinstance(x, dict)]
    sel_url = str(selection.get("url") or "").strip()
    sel_role = str(selection.get("role") or "")
    sel_kind = str(selection.get("kind") or "")
    sel_ea = bool(selection.get("extract_audio"))

    def _same_shape(c):
        return ((not sel_role or str(c.get("role") or "") == sel_role)
                and (not sel_kind or str(c.get("kind") or "") == sel_kind)
                and bool(c.get("extract_audio")) == sel_ea)

    def _unique(cands):
        if not cands:
            return None
        uniq = {}
        for c in cands:
            uniq[str(c.get("url") or "").strip()] = c
        if len(uniq) == 1:
            return dict(next(iter(uniq.values())))
        return None

    if sel_url:
        # 1) 精确 URL + 形状
        hit = [c for c in bucket
               if str(c.get("url") or "").strip() == sel_url and _same_shape(c)]
        got = _unique(hit)
        if got is not None:
            return got
        # 2) 去掉签名参数后的稳定身份 + 形状（签名刷新/主机轮换/顺序变化）
        skey = _media_url_stable_key(sel_url)
        hit = [c for c in bucket
               if _media_url_stable_key(c.get("url")) == skey and _same_shape(c)]
        got = _unique(hit)
        if got is not None:
            return got
        # 3) 视频原声（抽取音频）条目：URL 指向视频流，按 video 桶的稳定身份找回
        if sel_ea:
            vb = [dict(x) for x in ((lists or {}).get("video") or []) if isinstance(x, dict)]
            vhit = [c for c in vb if str(c.get("url") or "").strip() == sel_url]
            vgot = _unique(vhit)
            if vgot is None:
                vhit = [c for c in vb if _media_url_stable_key(c.get("url")) == skey]
                vgot = _unique(vhit)
            if vgot is not None:
                vgot.update({"kind": "video", "role": "audio", "extract_audio": True,
                             "list_key": "audio", "index": 0})
                return vgot
        # 4) 同路径唯一候选（仅限非抽取音频；抽音频若视频桶都无法确认绝不乱选）
        if not sel_ea:
            pkey = _media_url_path_key(sel_url)
            hit = [c for c in bucket
                   if _media_url_path_key(c.get("url")) == pkey and _same_shape(c)]
            got = _unique(hit)
            if got is not None:
                return got
        return None
    # 无 URL 的旧调用：仅在 index 与形状明确匹配时按序号选
    try:
        idx = int(selection.get("index", -1))
    except Exception:
        idx = -1
    if 0 <= idx < len(bucket) and (_same_shape(bucket[idx]) or not (sel_role or sel_kind)):
        return dict(bucket[idx])
    if len(bucket) == 1 and (_same_shape(bucket[0]) or not sel_role):
        return dict(bucket[0])
    return None


def run_media_list_item(page_url, selection, cfg, on_line=None, on_progress=None,
                        cancel_event=None, proc_holder=None):
    """下载“视频 / 音频 / 背景音乐 / 图片”列表中的单个选中项（每次重新解析取新鲜直链）。

    P1-03：严格 SSRF 作用域下同样先启动本地严格出口代理，确保 media-parser 解析与
    后续下载子进程不能绕过 SafeStreamGateway 自行解析/跳转。
    """
    def _body():
        return _run_media_list_item_body(page_url, selection, cfg, on_line=on_line,
                                         on_progress=on_progress, cancel_event=cancel_event,
                                         proc_holder=proc_holder)

    try:
        _pre_up, _pre_err = resolve_link_proxy(page_url, cfg or {})
    except Exception:
        return _body()
    if _pre_err:
        return _body()
    if not _strict_ssrf_execution():
        return _call_with_proxy_bridge_lease(_pre_up, _body)
    try:
        import proxy_transport as _pt_ml
        with _pt_ml.strict_egress_context(_pre_up):
            return _body()
    except ValueError as e:
        return False, "代理配置无效：%s" % (e,), ""


def _run_media_list_item_body(page_url, selection, cfg, on_line=None, on_progress=None,
                              cancel_event=None, proc_holder=None):
    if not isinstance(selection, dict):
        return False, "无效的媒体条目", ""
    sel = {
        "list_key": str(selection.get("list_key") or ""),
        "index": selection.get("index", -1),
        "kind": str(selection.get("kind") or ""),
        "url": str(selection.get("url") or ""),
        "role": str(selection.get("role") or ""),
        "extract_audio": bool(selection.get("extract_audio")),
    }
    if sel["list_key"] not in ("video", "audio", "bgm", "image"):
        return False, "无效的媒体列表", ""
    return _media_parser_link_fallback(
        page_url, cfg or {}, on_line=on_line, on_progress=on_progress,
        cancel_event=cancel_event, proc_holder=proc_holder, selection=sel)


def _call_with_proxy_bridge_lease(upstream, fn):
    """非严格下载期间持有本地代理桥引用，覆盖整个函数调用的子进程/worker 生命周期。"""
    if not str(upstream or "").strip():
        return fn()
    try:
        import proxy_transport as _pt_lease
        cm = _pt_lease.hold_proxy_bridge(upstream)
        cm.__enter__()
    except Exception:
        # 代理配置无效时仍交给原流程产出既有错误（不静默改直连）
        return fn()
    try:
        return fn()
    finally:
        try:
            cm.__exit__(None, None, None)
        except Exception:
            pass


def run_link_download(url, cfg, on_line=None, on_progress=None, cancel_event=None, proc_holder=None):
    """下载一个链接（阻塞，必须在后台线程调用）。返回 (ok, message, filepath)。

    P1-03：严格 SSRF 作用域（API/MCP/持久化严格计划/队列）内，download 全流程经本地
    严格出口代理执行（yt-dlp/ffmpeg/N_m3u8DL-RE/站点提取器/抖音 worker 统一经它出站），
    由代理逐请求校验并固定 DNS，绝不自行解析或跟随不安全跳转。
    """
    def _body():
        return _run_link_download_body(url, cfg, on_line=on_line, on_progress=on_progress,
                                       cancel_event=cancel_event, proc_holder=proc_holder)

    try:
        _pre_up, _pre_err = resolve_link_proxy(url, cfg or {})
    except Exception:
        return _body()
    if _pre_err:
        return _body()
    if not _strict_ssrf_execution():
        # P2-02：非严格下载也在整个链接下载生命周期持有代理桥引用（yt-dlp/ffmpeg/抖音
        # worker 等子进程及并发请求期间不会被 LRU 淘汰/设置切换提前关闭）。
        return _call_with_proxy_bridge_lease(_pre_up, _body)
    try:
        import proxy_transport as _pt_link
        with _pt_link.strict_egress_context(_pre_up):
            return _body()
    except ValueError as e:
        return False, "代理配置无效：%s" % (e,), ""


def _run_link_download_body(url, cfg, on_line=None, on_progress=None, cancel_event=None, proc_holder=None):
    """下载一个链接（阻塞，必须在后台线程调用）。返回 (ok, message, filepath)。
    v4.2.0：每次下载生成独立的临时 Cookie jar（只含该站关联域），结束后立即删除。"""
    cookie_jar = ""
    try:
        try:
            cookie_jar = _link_cookie_jar_for(url, cfg or {})
        except TypeError:
            cookie_jar = _link_cookie_jar_for(url)
    except Exception:
        cookie_jar = ""
    # v5.0.2：全部走上游模式下没有可用上游代理时直接给出明确错误，绝不静默改走直连
    _pre_proxy, _pre_err = resolve_link_proxy(url, cfg or {})
    if _pre_err:
        if on_line:
            try:
                on_line(_pre_err)
            except Exception:
                pass
        return False, _pre_err, ""
    try:
        _impl_meta = {}
        import inspect as _inspect
        try:
            _impl_params = _inspect.signature(_run_link_download_impl).parameters
            _impl_has_meta = ("out_meta" in _impl_params
                              or any(p.kind == _inspect.Parameter.VAR_KEYWORD for p in _impl_params.values()))
        except Exception:
            _impl_has_meta = True
        if _impl_has_meta:
            ok, msg, fp = _run_link_download_impl(
                url, cfg, on_line=on_line, on_progress=on_progress,
                cancel_event=cancel_event, proc_holder=proc_holder,
                cookie_jar=cookie_jar, out_meta=_impl_meta)
        else:
            # 兼容旧测试桩/旧调用的 7 参数实现
            ok, msg, fp = _run_link_download_impl(
                url, cfg, on_line=on_line, on_progress=on_progress,
                cancel_event=cancel_event, proc_holder=proc_holder,
                cookie_jar=cookie_jar)
        # v5.1.1：链接下载（GUI/CLI/API/MCP）成功后也执行后处理转码/音频提取/字幕/封面/元数据与 B 站弹幕；
        # 之前只有网页捕获 worker 执行后处理，链接下载完全忽略这些设置。
        if ok and fp and os.path.isfile(fp):
            _orig_fp = fp
            _pp_fp, _pp_note = _apply_link_postprocess(fp, url, cfg or {}, on_line=on_line,
                                                       cancel_event=cancel_event)
            if _pp_fp:
                fp = _pp_fp
            if _pp_note:
                msg = ((msg or "") + "\n" + _pp_note).strip()[:900]
            if isinstance(_impl_meta, dict) and _impl_meta.get("notes"):
                _pl_note = str(_impl_meta.get("notes") or "")
                if _pl_note and _pl_note not in (msg or ""):
                    msg = ((msg or "") + "\n" + _pl_note).strip()[:900]
            # 统一在所有后处理完成之后写历史：一次下载只留最终成品，不再出现指向旧路径的幽灵行
            _final_files = []
            for _x in (_impl_meta.get("files") if isinstance(_impl_meta, dict) else None) or []:
                _cur = fp if _x == _orig_fp else _x
                if _cur and os.path.isfile(_cur) and _cur not in _final_files:
                    _final_files.append(_cur)
            if fp and os.path.isfile(fp) and fp not in _final_files:
                _final_files.append(fp)
            _hsite = str(_impl_meta.get("site") or "") if isinstance(_impl_meta, dict) else ""
            _hkind = str(_impl_meta.get("kind") or "") if isinstance(_impl_meta, dict) else ""
            _record_link_download_history(_final_files, url, site=_hsite, kind=_hkind)
        # v5.3.0：HLS/DASH 直链 yt-dlp 失败后的第二引擎兜底（N_m3u8DL-RE，仅内置可用时生效）
        if (not ok and _nmre_engine is not None
                and not (cancel_event is not None and cancel_event.is_set())
                and not shutdown_requested()):
            _nm_msg_s = str(msg or "")
            _nm_skip = any(_tok in _nm_msg_s for _tok in (
                "已取消", "用户取消", "等待用户确认", "等待确认", "拦截", "Blocked by the site filter",
                "磁盘空间不足", "代理配置失败", "缺少 yt-dlp", "DRM", "Cancelled", "Canceled"))
            if not _nm_skip:
                try:
                    _nm_fp, _nm_err = _nmre_link_fallback(
                        url, cfg or {}, on_line=on_line, on_progress=on_progress,
                        cancel_event=cancel_event, proc_holder=proc_holder)
                except Exception as _nm_ex:
                    _nm_fp, _nm_err = "", ("N_m3u8DL-RE 兜底异常：" + repr(_nm_ex)[:120])
                if _nm_fp and os.path.isfile(_nm_fp):
                    ok, fp = True, _nm_fp
                    _nm_lg = _norm_language((cfg or {}).get("language", "zh"))
                    msg = _i18n.pick(_nm_lg, "下载完成（N_m3u8DL-RE 兜底）",
                                     "Download complete (via N_m3u8DL-RE fallback)")
                    # 与主路径一致：成功后执行后处理（转码/抽音频/元数据等设置）
                    try:
                        _pp2_fp, _pp2_note = _apply_link_postprocess(
                            fp, url, cfg or {}, on_line=on_line, cancel_event=cancel_event)
                        if _pp2_fp:
                            fp = _pp2_fp
                        if _pp2_note:
                            msg = ((msg or "") + "\n" + _pp2_note).strip()[:900]
                    except Exception:
                        pass
                    _record_link_download_history([fp], url)
                elif _nm_err:
                    msg = ((msg or "") + "\nN_m3u8DL-RE 兜底：" + str(_nm_err)).strip()[:900]
                    if (cancel_event is not None and cancel_event.is_set()):
                        ok, msg, fp = False, _i18n.pick(
                            _norm_language((cfg or {}).get("language", "zh")),
                            "已取消", "Cancelled"), ""
        # v5.0.0：非标准媒体兜底（公众号文章/普通音乐页/图片图集；视频号仅做明确提示）
        if (not ok and feature_on(cfg, "alt_media_adapters") and _alt_media is not None
                and not (cancel_event is not None and cancel_event.is_set())):
            _alt_kind = _alt_media.classify_url(url)
            if _alt_kind:
                try:
                    if on_line:
                        on_line(_i18n.pickf(
                            _norm_language(cfg.get("language", "zh")),
                            "常规下载未命中，尝试非标准媒体适配（{k}）…",
                            "Regular download missed; trying non-standard media adapter ({k})…",
                            k=_alt_kind))
                except Exception:
                    pass
                try:
                    _alt_hdr = {"Referer": url}
                    try:
                        _alt_hdr.update(_link_auth_headers(url, cfg))
                    except Exception:
                        pass
                    try:
                        _ck = _link_cookie_header_cfg(url, cfg)
                        if _ck:
                            _alt_hdr["Cookie"] = _ck
                    except Exception:
                        pass
                    _alt_proxy = ""
                    try:
                        _alt_proxy, _alt_perr = resolve_link_proxy(url, cfg or {})
                    except Exception:
                        _alt_proxy, _alt_perr = "", ""
                    if _alt_perr:
                        msg = ((msg or "") + "\n" + _alt_perr).strip()[:600]
                    else:
                        try:
                            import proxy_transport as _pt_alt
                            _alt_strict_url = _pt_alt.current_strict_egress_url()
                        except Exception:
                            _alt_strict_url = ""
                        if _alt_strict_url:
                            _alt_proxy = _alt_strict_url
                        _alt_res = _alt_media.fetch_and_extract(url, headers=_alt_hdr, proxy=_alt_proxy)
                        if _alt_res.get("ok"):
                            _alt_ff = FFMPEG if os.path.isfile(FFMPEG) else ""
                            _alt_files, _alt_err = _alt_media.download_media(
                                _alt_res, cfg.get("link_dir") or ".",
                                headers=_alt_hdr, proxy=_alt_proxy, ffmpeg_path=_alt_ff,
                                header_for_url=(lambda _u: _headers_for_media_target(_u, url, _alt_hdr, cfg)),
                                cancel_event=cancel_event,
                                progress=(lambda d, t: on_progress(100.0 * d / max(1, t))) if on_progress else None)
                            if _alt_files:
                                _alt_notes = []
                                for _af in _alt_files:
                                    _afp = _af.get("file") if isinstance(_af, dict) else ""
                                    if not _afp or not os.path.isfile(_afp):
                                        continue
                                    if str(_af.get("type") or "") == "image":
                                        continue
                                    try:
                                        _nf, _note = _apply_link_postprocess(
                                            _afp, url, cfg or {}, on_line=on_line, cancel_event=cancel_event)
                                        if _nf:
                                            _af["file"] = _nf
                                        if _note:
                                            _alt_notes.append(_note)
                                    except Exception as _pe:
                                        _alt_notes.append("后处理异常（保留原文件）：" + repr(_pe)[:100])
                                try:
                                    if on_progress:
                                        on_progress(100.0)
                                except Exception:
                                    pass
                                _record_link_download_history(
                                    [_af.get("file") for _af in _alt_files if isinstance(_af, dict)],
                                    url)
                                _first = _alt_files[0]["file"]
                                _alms = _i18n.pickf(
                                    _norm_language(cfg.get("language", "zh")),
                                    "下载完成（非标准媒体适配共 {n} 个文件）",
                                    "Download complete ({n} files via non-standard media adapter)",
                                    n=len(_alt_files))
                                if _alt_notes:
                                    _alms = (_alms + "\n" + "\n".join(_alt_notes)).strip()[:900]
                                return True, _alms, _first
                            msg = ((msg or "") + "\n" + (_alt_err or "非标准媒体适配未获取到文件")).strip()[:600]
                        elif _alt_res.get("error"):
                            msg = ((msg or "") + "\n" + str(_alt_res.get("error"))).strip()[:600]
                except Exception as _ae:
                    msg = ((msg or "") + "\n非标准媒体适配异常：" + repr(_ae)[:120]).strip()[:600]
        # v5.3.0：中文平台解析器兜底（media-parser MIT 移植；仅在以上路径全部未命中时生效）
        if (not ok and _media_parser_bridge is not None
                and not (cancel_event is not None and cancel_event.is_set())
                and not shutdown_requested()):
            _mp_msg_s = str(msg or "")
            _mp_skip = any(_tok in _mp_msg_s for _tok in (
                "已取消", "用户取消", "等待用户确认", "等待确认", "拦截", "Blocked by the site filter",
                "磁盘空间不足", "代理配置失败", "DRM", "Cancelled", "Canceled"))
            if not _mp_skip:
                try:
                    _mp_ok, _mp_msg, _mp_fp = _media_parser_link_fallback(
                        url, cfg or {}, on_line=on_line, on_progress=on_progress,
                        cancel_event=cancel_event, proc_holder=proc_holder)
                except Exception as _mp_ex:
                    _mp_ok, _mp_msg, _mp_fp = False, ("media-parser 兜底异常：" + repr(_mp_ex)[:120]), ""
                if _mp_ok and _mp_fp and os.path.isfile(_mp_fp):
                    return True, _mp_msg, _mp_fp
                if _mp_msg:
                    msg = ((msg or "") + "\nmedia-parser 兜底：" + str(_mp_msg)).strip()[:900]
                if (cancel_event is not None and cancel_event.is_set()):
                    ok, fp = False, ""
                    msg = _i18n.pick(_norm_language((cfg or {}).get("language", "zh")),
                                     "已取消", "Cancelled")
        # v5.0.0：所选清晰度/编码站点不提供时给出可执行的中文提示，而不是只抛英文 yt-dlp 错误
        if not ok and msg and "requested format is not available" in msg.lower():
            try:
                _flg = _norm_language(cfg.get("language", "zh"))
                _fhint = _i18n.pick(
                    _flg,
                    "提示：该站点没有所选清晰度/编码，请把「清晰度上限」和「编码」改回「自动」，或清空自定义格式后重试。",
                    "Hint: this site does not offer the selected resolution/codec. Set Max resolution and Codec back to Auto, or clear the custom format, then retry.")
                if _fhint not in msg:
                    msg = (msg + "\n" + _fhint)[:900]
            except Exception:
                pass
        return ok, msg, fp
    finally:
        if cookie_jar:
            try:
                os.remove(cookie_jar)
            except Exception:
                pass


def _extract_result_streams(res):
    """把站点原生/兜底结果展开成可下载流列表：多条目图集/合集返回每项最佳流，单条返回 1 项。"""
    try:
        if not isinstance(res, dict) or not res.get("ok") or _site_extractors is None:
            return []
        entries = res.get("entries")
        streams = []
        if isinstance(entries, list) and entries:
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                st = _site_extractors.best_stream(entry)
                if st and st.get("url"):
                    streams.append(st)
        if not streams:
            st = _site_extractors.best_stream(res)
            if st and st.get("url"):
                streams.append(st)
        return streams
    except Exception:
        return []


def _safe_live_title(name):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "直播")).strip(" .")
    return (s or "直播")[:60]


def _nmre_record_live_stream(stream_url, hdr, out_dir, title, max_sec, proxy,
                            on_line=None, cancel_event=None, proc_holder=None, lg="zh"):
    """v5.3.0：原生直播链接（HLS/DASH 单流）的 N_m3u8DL-RE 兜底录制，返回 (path, err)。"""
    if _nmre_engine is None:
        return "", ""
    try:
        exe = _nmre_engine.find_nmre(runtime_dir=RUNTIME, engine_dir=ENGINE)
    except Exception:
        exe = ""
    if not exe or not _nmre_engine.is_hls_or_dash_url(stream_url):
        return "", ""
    if not os.path.isfile(FFMPEG):
        return "", ""
    if (cancel_event is not None and cancel_event.is_set()) or shutdown_requested():
        return "", "已取消下载"
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception as e:
        return "", "无法创建直播保存目录：%r" % (e,)
    tmp_root = os.path.join(out_dir, ".nmre_live_%d_%d" % (os.getpid(), int(time.time() * 1000)))
    save_dir = os.path.join(tmp_root, "out")
    tmp_dir = os.path.join(tmp_root, "tmp")
    try:
        os.makedirs(save_dir, exist_ok=True)
        os.makedirs(tmp_dir, exist_ok=True)
        if on_line:
            try:
                on_line(_i18n.pick(
                    lg, "直播录制改用 N_m3u8DL-RE 兜底尝试…",
                    "Trying N_m3u8DL-RE fallback for live recording…"))
            except Exception:
                pass
        hdr_l = {str(k).lower(): str(v) for k, v in (hdr or {}).items() if v is not None}
        lim = max(0, int(max_sec or 0))

        def _popen(cmd, **kw):
            return _spawn_process(cmd, track=proc_holder, kind="download", **kw)

        def _cancel_check():
            return bool((cancel_event is not None and cancel_event.is_set())
                        or shutdown_requested())

        ok, fp, err = _nmre_engine.download(
            stream_url, save_dir, save_name="nmre_live", headers=hdr_l, proxy=proxy,
            ffmpeg_path=FFMPEG, live=True, max_sec=lim, tmp_dir=tmp_dir, thread_count=1,
            timeout=30, retry_count=3, idle_timeout=120,
            nmre_path=exe, popen=_popen, cancel_check=_cancel_check,
            timeout_limit=(lim + 180.0) if lim > 0 else None)
        if _cancel_check():
            return "", "已取消下载"
        if not ok or not fp or not os.path.isfile(fp):
            return "", str(err or "")
        ext = os.path.splitext(fp)[1].lower() or ".mp4"
        if ext not in (".mp4", ".mkv", ".ts", ".m4a", ".webm"):
            ext = ".mp4"
        base = "%s_%d" % (_safe_live_title(title), int(time.time()))
        dest = os.path.join(out_dir, base + ext)
        for _i in range(1, 1000):
            if not os.path.exists(dest):
                break
            dest = os.path.join(out_dir, "%s_%d%s" % (base, _i, ext))
        try:
            shutil.move(fp, dest)
        except Exception as e:
            return "", "保存 N_m3u8DL-RE 直播产物失败：%r" % (e,)
        try:
            _sz = os.path.getsize(dest)
        except Exception:
            _sz = 0
        if _sz < 512 or not _media_artifact_ok(dest, "video", ffmpeg_path=FFMPEG):
            try:
                os.remove(dest)
            except Exception:
                pass
            return "", "N_m3u8DL-RE 直播产物校验失败"
        return dest, ""
    except Exception as e:
        return "", "N_m3u8DL-RE 直播兜底异常：%r" % (e,)
    finally:
        try:
            if isinstance(proc_holder, dict):
                proc_holder.pop("proc", None)
        except Exception:
            pass
        try:
            if _nmre_engine is not None:
                _nmre_engine.remove_tree(tmp_root)
            else:
                shutil.rmtree(tmp_root, ignore_errors=True)
        except Exception:
            pass


def _record_native_live_link(stream_url, headers, out_dir, title, max_sec, proxy,
                             on_line, cancel_event, proc_holder, lg="zh"):
    """录制原生直播提取器解析出的直播流（限时或录到结束/空闲超时），返回 (ok, msg, path)。
    v4.5.0：链接下载新增直播原生通道，修复 B站直播 yt-dlp 选中 fmp4 被安全跳过、
    斗鱼直播 yt-dlp 房间号解析失效导致直播链接无法录制的问题。"""
    if not os.path.isfile(FFMPEG):
        return False, "缺少 ffmpeg，无法录制直播流", ""
    hdr = {str(k).lower(): str(v) for k, v in (headers or {}).items() if v}
    ua = hdr.get("user_agent") or ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                   "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
    hlines = []
    for _nm in ("referer", "origin", "cookie"):
        _v = hdr.get(_nm)
        if _v:
            _v = _v.replace("\r", "").replace("\n", "")
            if _v:
                hlines.append("%s: %s" % (_nm.title(), _v))
    ts = os.path.join(out_dir, "__live_%d.ts" % int(time.time() * 1000))
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-nostdin"]
    if proxy:
        cmd += ["-http_proxy", proxy]
    if hlines:
        cmd += ["-headers", "\r\n".join(hlines) + "\r\n"]
    cmd += ["-user_agent", ua, "-i", stream_url]
    if max_sec and int(max_sec) > 0:
        cmd += ["-t", str(int(max_sec))]
    cmd += ["-c", "copy", "-flush_packets", "1", "-f", "mpegts", ts]
    env = dict(os.environ)
    for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
               "NO_PROXY", "no_proxy", "DY_UPSTREAM_PROXY", "DY_PROXY_MODE"):
        env.pop(_k, None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    _no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace",
                                creationflags=_no_win, env=env)
    except Exception as e:
        return False, _i18n.pickf(lg, "无法启动 ffmpeg：{e}", "Could not start ffmpeg: {e}", e=e), ""
    if isinstance(proc_holder, dict):
        proc_holder["proc"] = proc
    err_box = []
    def _drain():
        try:
            err_box.append(proc.stderr.read() if proc.stderr is not None else "")
        except Exception:
            pass
    rt = threading.Thread(target=_drain, daemon=True)
    rt.start()
    timed_out = False
    cancelled = False
    try:
        if max_sec and int(max_sec) > 0:
            try:
                proc.wait(timeout=float(max_sec) + 75.0)
            except subprocess.TimeoutExpired:
                timed_out = True
                terminate_process_tree(proc)
        else:
            last_size, last_growth = -1, time.monotonic()
            while proc.poll() is None:
                time.sleep(0.25)
                if cancel_event.is_set() or shutdown_requested():
                    cancelled = True
                    terminate_process_tree(proc)
                    break
                try:
                    cur = os.path.getsize(ts) if os.path.isfile(ts) else 0
                except Exception:
                    cur = 0
                now = time.monotonic()
                if cur > last_size:
                    last_size, last_growth = cur, now
                elif now - last_growth >= 120.0:
                    timed_out = True
                    terminate_process_tree(proc)
                    break
    finally:
        try:
            proc.wait(timeout=5)
        except Exception:
            terminate_process_tree(proc)
        rt.join(timeout=2)
        if isinstance(proc_holder, dict) and proc_holder.get("proc") is proc:
            proc_holder.pop("proc", None)
    ferr = "".join(err_box).strip()
    try:
        fsize = os.path.getsize(ts) if os.path.isfile(ts) else 0
    except Exception:
        fsize = 0
    if cancelled:
        try:
            os.remove(ts)
        except Exception:
            pass
        return False, _i18n.pick(lg, "已取消", "Cancelled"), ""
    if fsize < 1024:
        try:
            os.remove(ts)
        except Exception:
            pass
        why = ferr.splitlines()[-1][:160] if ferr else ("直播流录制超时" if timed_out else "未收到直播媒体数据")
        # v5.3.0：ffmpeg 失败且非超时/非取消时，HLS/DASH 单流改用 N_m3u8DL-RE 兜底录制
        if not timed_out and _nmre_engine is not None:
            try:
                _nm_lp, _nm_le = _nmre_record_live_stream(
                    stream_url, hdr, out_dir, title, max_sec, proxy,
                    on_line=on_line, cancel_event=cancel_event, proc_holder=proc_holder, lg=lg)
            except Exception as _nm_ex:
                _nm_lp, _nm_le = "", ("N_m3u8DL-RE 直播兜底异常：" + repr(_nm_ex)[:100])
            if _nm_lp and os.path.isfile(_nm_lp):
                return True, _i18n.pick(lg, "下载完成（N_m3u8DL-RE 兜底）",
                                        "Download complete (via N_m3u8DL-RE fallback)"), _nm_lp
            if _nm_le:
                why = ((why or "直播流录制失败") + "；N_m3u8DL-RE 兜底：" + _nm_le).strip("；")
        return False, (why or "直播流录制失败"), ""
    base = "%s_%d" % (_safe_live_title(title), int(time.time()))
    mp4 = os.path.join(out_dir, base + ".mp4")
    try:
        try:
            from child_env import clean_child_env as _clean_child_env
            _remux_env = _clean_child_env()
        except Exception:
            _remux_env = None
        rr = subprocess.run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
                             "-i", ts, "-c", "copy", "-movflags", "+faststart", "-f", "mp4", mp4],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", creationflags=_no_win, timeout=300,
                            env=_remux_env)
        if rr.returncode == 0 and os.path.isfile(mp4) and os.path.getsize(mp4) > 0:
            try:
                os.remove(ts)
            except Exception:
                pass
            return True, "下载完成", mp4
    except Exception:
        pass
    try:
        os.remove(mp4)
    except Exception:
        pass
    ts_out = os.path.join(out_dir, base + ".ts")
    try:
        os.replace(ts, ts_out)
        return True, "下载完成", ts_out
    except Exception:
        try:
            os.remove(ts)
        except Exception:
            pass
    return False, (ferr.splitlines()[-1][:160] if ferr else "直播流封装失败"), ""


def _run_link_download_impl(url, cfg, on_line=None, on_progress=None, cancel_event=None,
                            proc_holder=None, cookie_jar="", out_meta=None):
    """下载一个链接（阻塞，必须在后台线程调用）。返回 (ok, message, filepath)。"""
    cancel_event = cancel_event or threading.Event()
    lg = _norm_language(cfg.get("language"))
    on_line = on_line or (lambda s: None)
    on_progress = on_progress or (lambda p: None)
    try:
        _auth_yt_args = _link_auth_ytdlp_args(url, cfg)
    except Exception:
        _auth_yt_args = []
    out_dir = cfg["link_dir"]
    os.makedirs(out_dir, exist_ok=True)
    try:
        before_files = set(os.listdir(out_dir))
    except Exception:
        before_files = set()
    if cancel_event.is_set() or shutdown_requested():
        _cleanup_partial_files(out_dir, before_files)
        return False, _i18n.pick(lg, "已取消", "Cancelled"), ""
    # 站点黑白名单：被拦截时直接返回原因（自动保存与链接下载共用同一套名单）
    _blocked_why = site_blocked(url, "", cfg)
    if _blocked_why:
        return False, (_i18n.pick(lg, "该站点被站点过滤规则拦截（设置 → 站点黑白名单）", "Blocked by the site filter (Settings → Site allow/deny list)")), ""
    # 抖音链接优先走原生无水印解析：不依赖 yt-dlp，只有原生解析不可用/失败时才回退到 yt-dlp
    if is_douyin_video_url(url):
        _line_cb = (lambda s: on_line(_link_text_en(s))) if lg == "en" else on_line
        handled, ok, msg, path = _run_douyin_worker(url, out_dir, _line_cb, on_progress,
                                                    cancel_event, proc_holder, cfg=cfg)
        if handled:
            if ok and path:
                on_line("FILE:" + path)
            else:
                _cleanup_partial_files(out_dir, before_files)
            if lg == "en":
                msg = _link_text_en(msg)
            return ok, msg, path
        on_line(_i18n.pick(lg, "分享页解析不可用，改用 yt-dlp 再试…", "Share-page parser unavailable; retrying with yt-dlp…"))
    link_proxy = ""
    try:
        _up_proxy, _up_err = resolve_link_proxy(url, cfg or {})
    except Exception as e:
        _up_err = ("解析代理配置失败：" + repr(e))
        return False, _up_err, ""
    if _up_err:
        on_line(_up_err)
        return False, _up_err, ""
    link_proxy = _up_proxy
    try:
        import proxy_transport as _pt_link_impl
        _strict_egress_impl = _pt_link_impl.current_strict_egress_url()
    except Exception:
        _strict_egress_impl = ""
    if link_proxy and _link_should_use_upstream(url, cfg):
        _shown_proxy = _redact_proxy_url(link_proxy)
        if _norm_proxy_mode((cfg or {}).get("proxy_mode", "smart")) == "upstream":
            on_line(_i18n.pickf(lg, "当前为「全部走上游」模式，将通过上游代理下载：{p}", "\"All via upstream\" mode: downloading through the upstream proxy: {p}", p=_shown_proxy))
        else:
            on_line(_i18n.pickf(lg, "检测到可用网络代理，国外站点将通过它下载：{p}", "Network proxy detected; overseas sites will download through it: {p}", p=_shown_proxy))
    if _strict_egress_impl:
        # P1-03：所有本进程解析器/ffmpeg/NMRE 以及 yt-dlp 子进程统一走本地严格出口代理。
        link_proxy = _strict_egress_impl
    # v4.5.0：直播链接优先走站点原生直播提取 + ffmpeg 录制（B站/斗鱼/虎牙等），
    # 失败或未命中再回退 yt-dlp，避免 B站 fmp4 被跳过、斗鱼房间号提取失败。
    try:
        _sid_live = _site_extractors.detect_site(url) if _site_extractors is not None else ""
        _is_live_link = bool(_sid_live and _site_extractors.is_live_url(url, _sid_live))
    except Exception:
        _sid_live, _is_live_link = "", False
    if (_is_live_link and feature_on(cfg, "native_site_adapters")
            and _site_extractors.has_live_extractor(_sid_live)
            and int(cfg.get("live_record_minutes", -1)) != 0):
        try:
            _lc = _link_cookie_header_cfg(url, cfg)
        except Exception:
            _lc = ""
        try:
            _lr = _site_extractors.extract_live(url, site_id=_sid_live, cookie=_lc,
                                                 timeout=10.0, proxy=link_proxy)
        except Exception as _le:
            _lr = {"ok": False, "error": repr(_le)}
        if isinstance(_lr, dict) and _lr.get("ok"):
            _lurls = [str(u) for u in ((_lr.get("flv") or []) + (_lr.get("hls") or [])) if u]
            if _lurls:
                _ltitle = str(_lr.get("title") or _sid_live or "直播")
                _lmin = int(cfg.get("live_record_minutes", -1))
                _lsec = (_lmin * 60) if _lmin > 0 else 0
                on_line(_i18n.pickf(lg, "站点原生直播适配：{s}", "Native live adapter: {s}",
                                    s=_ltitle[:60]))
                _lok, _lmsg, _lpath = _record_native_live_link(
                    _lurls[0], _lr.get("headers") or {}, out_dir, _ltitle, _lsec,
                    link_proxy, on_line, cancel_event, proc_holder, lg=lg)
                if _lok and _lpath:
                    try:
                        if isinstance(out_meta, dict):
                            out_meta["kind"] = "live"
                            out_meta["site"] = _link_history_site_kind(url)[0]
                    except Exception:
                        pass
                    on_line("FILE:" + _lpath)
                    return True, _lmsg, _lpath
                on_line(_i18n.pickf(lg, "原生直播录制失败（{e}），回退 yt-dlp…",
                                    "Native live recording failed ({e}); retrying with yt-dlp…",
                                    e=str(_lmsg or "")[:100]))
        elif isinstance(_lr, dict) and _lr.get("error"):
            on_line(_i18n.pickf(lg, "原生直播适配未命中（{e}），改用 yt-dlp…",
                                "Native live adapter missed ({e}); using yt-dlp…",
                                e=str(_lr.get("error") or "")[:100]))
    if not has_ytdlp():
        return False, _i18n.pickf(lg, "缺少 yt-dlp（便携 runtime 不完整）：{p}",
                                  "yt-dlp is missing (incomplete portable runtime): {p}", p=SITE_PACKAGES), ""
    base_args = _insert_before_urls(
        build_ytdlp_args(url, cfg, out_dir, proxy=link_proxy, cookie_jar=cookie_jar),
        _auth_yt_args, targets=[url])
    _adv_on_link = feature_on(cfg, "advanced_features")
    _link_playlist_on = bool(cfg.get("link_playlist", False)) and _adv_on_link
    # v4.3.0：只有 yt-dlp 未覆盖/更弱的站点（抖音、快手、好看、Threads/OK/Kwai/Triller 等）
    # 才原生优先；B站/腾讯/AcFun/微博/小红书/西瓜/YouTube/TikTok 等继续由 yt-dlp 上游完整提取器
    # 优先（多清晰度 DASH、字幕、分P/合集、站点签名参数由上游持续维护），失败后再走 v4.3.0 的
    # 海外站点原生兜底计划（__overseas_fallback__），绝不降级正常可下载的链接。
    native_args = None
    _native_urls = []
    _sid_video = ""
    try:
        _sid_video = _site_extractors.detect_site(url) if _site_extractors is not None else ""
    except Exception:
        _sid_video = ""
    if (_site_extractors is not None and _sid_video and not _link_playlist_on
            and feature_on(cfg, "native_site_adapters")
            and _site_extractors.uses_native(_sid_video, "video")
            and not _site_extractors.is_live_url(url, _sid_video)):
        try:
            _nx_cookie = ""
            try:
                _nx_cookie = _link_cookie_header_cfg(url, cfg)
            except Exception:
                _nx_cookie = ""
            _nx = _site_extractors.extract(url, timeout=10.0, proxy=link_proxy, cookie=_nx_cookie)
            _nx_streams = _extract_result_streams(_nx)
            if _nx_streams:
                on_line(_i18n.pickf(lg, "站点原生适配：{s}", "Native site adapter: {s}",
                                    s=_site_extractors.summarize(_nx)))
                _nx_urls = [s["url"] for s in _nx_streams]
                _native_urls = list(_nx_urls)
                _nx_multi = len(_nx_urls) > 1
                _nargs = build_ytdlp_args(_nx_urls[0], cfg, out_dir, proxy=link_proxy,
                                          cookie_jar=cookie_jar, unique_names=_nx_multi)
                _hdr_args = _site_extractors.ytdlp_header_args(_nx_streams[0])
                if _hdr_args:
                    _nargs = list(_nargs[:-1]) + list(_hdr_args) + (list(_nx_urls) if _nx_multi else [_nx_urls[0]])
                elif _nx_multi:
                    _nargs = list(_nargs[:-1]) + list(_nx_urls)
                _nargs = _insert_before_urls(_nargs, _auth_yt_args, targets=_nx_urls)
                native_args = _nargs
                if _nx_multi:
                    on_line(_i18n.pickf(lg, "图集/合集共 {n} 项，将逐项全部下载…",
                                        "Gallery/collection has {n} items; downloading all…", n=len(_nx_urls)))
            elif isinstance(_nx, dict) and _nx.get("error"):
                # 仅原生站点（抖音/快手/好看）未命中时提示，随后照常走 yt-dlp 通用解析
                on_line(_i18n.pickf(lg, "原生适配未命中（{e}），改用 yt-dlp…",
                                    "Native adapter missed ({e}); using yt-dlp…", e=str(_nx.get("error") or "")[:80]))
        except Exception:
            native_args = None
    # 站点原生兜底计划（__overseas_fallback__）：yt-dlp 主引擎失败后自动再跑一遍本软件的原生
    # 兜底适配（lux / DTDA / DLR 全量移植 + 国内新站点专属解析 + 通用页面兜底），保留 yt-dlp 的完整能力优先权。
    _overseas_fallback = False
    if (_site_extractors is not None and native_args is None
            and not _link_playlist_on
            and feature_on(cfg, "native_site_adapters")):
        try:
            if (_sid_video and _site_extractors.has_fallback_extractor(_sid_video, "video")
                    and not _site_extractors.is_live_url(url, _sid_video)):
                _overseas_fallback = True
            elif not _sid_video and _site_extractors.is_overseas_url(url):
                _overseas_fallback = True
        except Exception:
            _overseas_fallback = False
    _plans = [p for p in (native_args, base_args) if p is not None]
    if _overseas_fallback:
        _plans.append("__overseas_fallback__")
    env = _worker_env("", link_proxy, cfg)
    # F-09：yt-dlp 等辅助子进程已通过 --proxy 参数获得代理，不需要也不应继承
    # DY_UPSTREAM_PROXY / DY_PROXY_MODE（避免凭据或内部配置经环境泄露）。
    env.pop("DY_UPSTREAM_PROXY", None)
    env.pop("DY_PROXY_MODE", None)
    pct_re = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")
    rc = None
    _last_err = ""
    for _plan_i, _plan_base in enumerate(_plans):
        _plan_overseas_fallback = False
        if _plan_base == "__overseas_fallback__":
            _cleanup_partial_files(out_dir, before_files)
            if cancel_event.is_set() or shutdown_requested():
                return False, _i18n.pick(lg, "已取消", "Cancelled"), ""
            on_line(_i18n.pick(lg, "yt-dlp 未成功，尝试站点原生兜底适配…",
                               "yt-dlp failed; trying native site fallback…"))
            try:
                _fb_cookie = _link_cookie_header_cfg(url, cfg)
            except Exception:
                _fb_cookie = ""
            try:
                _fb = _site_extractors.extract_fallback(
                    url, site_id=_sid_video, cookie=_fb_cookie, timeout=10.0, proxy=link_proxy)
            except Exception:
                _fb = None
            _fb_streams = _extract_result_streams(_fb)
            if _fb_streams:
                on_line(_i18n.pickf(lg, "站点原生兜底适配：{s}", "Native fallback adapter: {s}",
                                    s=_site_extractors.summarize(_fb)))
                _fb_urls = [s["url"] for s in _fb_streams]
                _fb_multi = len(_fb_urls) > 1
                _fb_args = build_ytdlp_args(_fb_urls[0], cfg, out_dir, proxy=link_proxy,
                                            cookie_jar=cookie_jar, unique_names=_fb_multi)
                _fb_hdrs = _site_extractors.ytdlp_header_args(_fb_streams[0])
                if _fb_hdrs:
                    _fb_args = list(_fb_args[:-1]) + list(_fb_hdrs) + (list(_fb_urls) if _fb_multi else [_fb_urls[0]])
                elif _fb_multi:
                    _fb_args = list(_fb_args[:-1]) + list(_fb_urls)
                _fb_args = _insert_before_urls(_fb_args, _auth_yt_args, targets=_fb_urls)
                _plan_base = _fb_args
                _plan_overseas_fallback = True
                if _fb_multi:
                    on_line(_i18n.pickf(lg, "图集/合集共 {n} 项，将逐项全部下载…",
                                        "Gallery/collection has {n} items; downloading all…", n=len(_fb_urls)))
                try:
                    before_files = set(os.listdir(out_dir))
                except Exception:
                    pass
            else:
                _why = (_site_extractors.summarize(_fb) if isinstance(_fb, dict)
                        else _i18n.pick(lg, "原生兜底未命中", "Native fallback missed"))
                on_line(_i18n.pickf(lg, "原生兜底未命中（{s}），返回 yt-dlp 原始错误",
                                    "Native fallback missed ({s}); returning the original yt-dlp error",
                                    s=str(_why)[:100]))
                return False, ((_last_err + "\n" + _why).strip() if _last_err else _why), ""
        _plan_native = bool(native_args is not None and _plan_i == 0
                            and len(_plans) > 1 and not _plan_overseas_fallback)
        _plan_fallback = bool(native_args is not None and _plan_i > 0
                              and not _plan_overseas_fallback)
        if _plan_fallback:
            on_line(_i18n.pick(lg, "原生适配直链下载失败，回退 yt-dlp 通用解析…",
                               "Native stream download failed; falling back to generic yt-dlp…"))
            try:
                before_files = set(os.listdir(out_dir))
            except Exception:
                pass
        base_args = _plan_base
        _cookie_sources = []
        _is_native_plan = bool(native_args is not None and _plan_i == 0)
        if not _plan_overseas_fallback and not cookie_jar and not _is_native_plan:
            try:
                _cookie_sources = list(browser_cookie_sources(cfg) or [])
            except Exception:
                _cookie_sources = []
        _yt_sets = [] if _plan_overseas_fallback else _youtube_link_fallback_arg_sets(url)
        attempts = []
        # 顺序：默认参数组 → 浏览器登录态（Edge/Chrome 依次）→ YouTube 人机验证参数组
        # → 人机验证参数组 + 浏览器登录态。这样即使 YouTube 失败原因不是人机验证
        # （如年龄限制/私有视频/403），也能先尝试浏览器登录 Cookie，不会直接跳到海外兜底。
        attempts.append({"args": [], "kind": "base", "cookie": False})
        for _src in _cookie_sources:
            attempts.append({"args": ["--cookies-from-browser", _src],
                             "kind": "cookie", "cookie": True, "browser": _src})
        _yt_list = list(_yt_sets)
        for _ea in _yt_list:
            attempts.append({"args": list(_ea), "kind": "yt", "cookie": False})
        for _src in _cookie_sources:
            for _ea in _yt_list:
                attempts.append({"args": list(_ea) + ["--cookies-from-browser", _src],
                                 "kind": "cookie", "cookie": True, "browser": _src})
        _switch_plan = False
        _skip_cookie_attempts = False
        _plan_base_err = ""
        for attempt_i, _att in enumerate(attempts):
            if _skip_cookie_attempts and (_att or {}).get("kind") == "cookie":
                continue
            extra_args = list((_att or {}).get("args") or [])
            if cancel_event.is_set() or shutdown_requested():
                _cleanup_partial_files(out_dir, before_files)
                return False, _i18n.pick(lg, "已取消", "Cancelled"), ""
            if (_att or {}).get("kind") == "yt":
                on_line(_i18n.pickf(lg, "YouTube 检测到人机验证，自动切换解析通道重试（第 %d 次）…",
                                    "YouTube bot check detected; retrying with fallback parser %d…", n=attempt_i))
            elif (_att or {}).get("kind") == "cookie":
                _bname = str((_att or {}).get("browser") or "")
                on_line(_i18n.pickf(lg, "yt-dlp 未成功，尝试读取 {b} 登录 Cookie 重试…",
                                    "yt-dlp failed; retrying with {b} browser cookies…",
                                    b=("Edge" if _bname == "edge" else "Chrome")))
            # 重试参数必须插在 URL 之前（base_args 可能含多个 URL 的合集/图集）；
            # 明确传入本轮计划的目标 URL 列表，避免误插到 --proxy 的 URL 值之前。
            if _plan_overseas_fallback:
                _plan_targets = list(_fb_urls)
            elif native_args is not None and _plan_i == 0:
                _plan_targets = list(_native_urls)
            else:
                _plan_targets = [url]
            args = (_insert_before_urls(base_args, extra_args, targets=_plan_targets)
                    if extra_args else list(base_args))
            try:
                proc = _spawn_process(args, track=proc_holder, kind="download", stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                                      errors="replace", bufsize=1, env=env,
                                      creationflags=CREATE_NO_WINDOW)
            except Exception as e:
                if cancel_event.is_set() or shutdown_requested():
                    _cleanup_partial_files(out_dir, before_files)
                    return False, _i18n.pick(lg, "已取消", "Cancelled"), ""
                if _plan_native:
                    _cleanup_partial_files(out_dir, before_files)
                    _switch_plan = True
                    break
                _spawn_err = _i18n.pickf(lg, "无法启动下载器：{e}", "Could not start downloader: {e}", e=e)
                if _overseas_fallback and not _plan_overseas_fallback and not _plan_fallback:
                    _cleanup_partial_files(out_dir, before_files)
                    _last_err = _spawn_err
                    _switch_plan = True
                    break
                if _plan_overseas_fallback and _last_err:
                    return False, (_last_err + "\n" + _spawn_err).strip(), ""
                return False, _spawn_err, ""
            filepath = ""
            filepaths = []
            tail = []
            rc = None
            large_state = {"checked": False, "declined": ""}
            _parsed_url = urllib.parse.urlparse(url)
            _large_title = (urllib.parse.unquote(os.path.basename(_parsed_url.path or ""))
                            or (_parsed_url.hostname or "") or url)[:120]
            _large_site = _parsed_url.hostname or ""

            def _check_large_line(_line):
                if _line.startswith("__DY_SIZE__:"):
                    large_state["checked"] = False  # 新条目：每个文件单独询问
                if large_state["checked"] or _download_confirm.threshold_bytes() <= 0:
                    return True
                _sz = _download_confirm.parse_ytdlp_total(_line)
                if not _sz or not _download_confirm.needs_confirm(_sz):
                    return True
                large_state["checked"] = True
                try:
                    on_line(_i18n.pickf(
                        lg, "检测到文件约 {s}（超过 {lim}），等待确认是否继续下载…",
                        "File is about {s} (over {lim}); waiting for confirmation…",
                        s=_download_confirm.format_size(_sz), lim=_download_confirm.threshold_text()))
                except Exception:
                    pass
                _allow, _why_c = _download_confirm.maybe_pause_and_confirm(
                    proc, _sz, title=_large_title, site=_large_site, kind="link",
                    cancel_event=cancel_event)
                if not _allow:
                    large_state["declined"] = _download_confirm.declined_message(_sz, _why_c)
                    return False
                return True

            try:
                for line in proc.stdout:
                    line = line.rstrip("\r\n")
                    if not line:
                        continue
                    if line.startswith("__DY_SIZE__:"):
                        if not _check_large_line(line):
                            terminate_process_tree(proc, timeout=5.0)
                            break
                        continue
                    if not _check_large_line(line):
                        terminate_process_tree(proc, timeout=5.0)
                        break
                    if line.startswith("FILE:"):
                        _fp_line = line[5:].strip()
                        filepath = _fp_line
                        if _fp_line and _fp_line not in filepaths:
                            filepaths.append(_fp_line)
                    m = pct_re.search(line)
                    if m:
                        try:
                            on_progress(min(100.0, float(m.group(1))))
                        except Exception:
                            pass
                    tail.append(line)
                    if len(tail) > 60:
                        tail = tail[-60:]
                    on_line(line)
                    if cancel_event.is_set() or shutdown_requested():
                        terminate_process_tree(proc, timeout=5.0)
                        break
                try:
                    rc = proc.wait(timeout=10)
                except Exception:
                    proc.kill()
                    rc = proc.wait()
            finally:
                if proc_holder is not None:
                    proc_holder.pop("proc", None)
            if cancel_event.is_set() or shutdown_requested():
                _cleanup_partial_files(out_dir, before_files)
                return False, _i18n.pick(lg, "已取消", "Cancelled"), ""
            if large_state["declined"]:
                _cleanup_partial_files(out_dir, before_files)
                return False, large_state["declined"], ""
            done_files = []
            for _fp in (filepaths or ([filepath] if filepath else [])):
                if _fp and not os.path.isabs(_fp):
                    _fp = os.path.join(out_dir, _fp)
                if _fp and os.path.isfile(_fp) and _fp not in done_files:
                    done_files.append(_fp)
            _bad_media = [fp for fp in done_files if _is_non_media_payload(fp)]
            if _bad_media:
                for fp in _bad_media:
                    try:
                        os.remove(fp)
                    except Exception:
                        pass
                done_files = [fp for fp in done_files if fp not in _bad_media]
                on_line(_i18n.pick(
                    lg, "检测到接口/网页响应而不是视频文件，已忽略该无效结果并清理…",
                    "Detected an API/webpage response instead of a video file; ignored and removed the invalid result…"))
            if rc != 0 and not done_files and _plan_native:
                _cleanup_partial_files(out_dir, before_files)
                _switch_plan = True
                break
            if rc == 0:
                if not done_files:
                    # 只认本次新产生的视频文件，绝不把下载目录里以前存在的旧视频冒充成本次结果
                    new_items = []
                    try:
                        for it in list_saved_videos(out_dir):
                            if it["name"] not in before_files:
                                new_items.append(it)
                    except Exception:
                        new_items = []
                    done_files = [it["path"] for it in new_items if it.get("path")]
                if not done_files and _plan_native:
                    _cleanup_partial_files(out_dir, before_files)
                    _switch_plan = True
                    break
                if not done_files:
                    _cleanup_partial_files(out_dir, before_files)
                    _no_file_err = _i18n.pick(
                        lg, "下载器正常退出但没有生成视频文件（可能链接不是视频或站点未返回可下载格式）",
                        "Downloader exited normally but produced no video file (the link may not be a video or the site returned no downloadable format)")
                    if (_att or {}).get("kind") == "base" and not _plan_base_err:
                        _plan_base_err = _no_file_err
                    _next_att = attempts[attempt_i + 1] if attempt_i + 1 < len(attempts) else None
                    if _next_att and _next_att.get("cookie"):
                        # 某些站点未返回可下载格式其实是未登录导致，尝试浏览器登录态重试
                        continue
                    if _overseas_fallback and not _plan_overseas_fallback and not _plan_fallback:
                        _last_err = _no_file_err
                        _switch_plan = True
                        break
                    if _plan_overseas_fallback and _last_err:
                        return False, (_last_err + "\n" + _no_file_err).strip(), ""
                    return False, _no_file_err, ""
                if done_files:
                    try:
                        on_progress(100.0)
                    except Exception:
                        pass
                    done_files, _pp_extra = _postprocess_playlist_extras(
                        done_files, url, cfg, on_line=on_line, cancel_event=cancel_event)
                    if isinstance(out_meta, dict):
                        out_meta["files"] = list(done_files)
                        out_meta["notes"] = _pp_extra or ""
                    if len(done_files) > 1:
                        _pl_msg = _i18n.pickf(lg, "下载完成（合集共 {n} 个文件）", "Download complete ({n} files in playlist)", n=len(done_files))
                        if _pp_extra:
                            _pl_msg = (_pl_msg + "\n" + _pp_extra).strip()[:900]
                        return True, _pl_msg, done_files[0]
                    _one_msg = _i18n.pick(lg, "下载完成", "Download complete")
                    if _pp_extra:
                        _one_msg = (_one_msg + "\n" + _pp_extra).strip()[:900]
                    return True, _one_msg, done_files[0]
                _cleanup_partial_files(out_dir, before_files)
                return False, _i18n.pick(lg, "下载失败", "Download failed"), ""
            if done_files:
                # 合集批量下载：部分条目失败时保留已成功下载的文件并如实报告（不因个别失败丢掉整批成果）
                try:
                    on_progress(100.0)
                except Exception:
                    pass
                done_files, _pp_extra = _postprocess_playlist_extras(
                    done_files, url, cfg, on_line=on_line, cancel_event=cancel_event)
                if isinstance(out_meta, dict):
                    out_meta["files"] = list(done_files)
                    out_meta["notes"] = _pp_extra or ""
                _part_msg = _i18n.pickf(lg, "合集部分下载完成：成功 {n} 个，其余条目失败", "Playlist partially downloaded: {n} succeeded, some items failed", n=len(done_files))
                if _pp_extra:
                    _part_msg = (_part_msg + "\n" + _pp_extra).strip()[:900]
                return True, _part_msg, done_files[0]
            recent_text = "\n".join(tail[-20:])
            _cookie_decrypt_failed = bool(
                _is_cookie_decrypt_error(recent_text) and (_att or {}).get("kind") == "cookie")
            if _cookie_decrypt_failed:
                _bname = "Edge" if str((_att or {}).get("browser") or "") == "edge" else "Chrome"
                on_line(_i18n.pickf(
                    lg, "读取 {b} 浏览器登录 Cookie 失败（系统加密数据无法解密），跳过后续浏览器 Cookie 重试…",
                    "Failed to read {b} browser cookies (system-encrypted data could not be decrypted); skipping further browser-cookie retries…",
                    b=_bname))
                _skip_cookie_attempts = True
            if (_att or {}).get("kind") == "base" and not _plan_base_err:
                _plan_base_err = ("\n".join(tail[-8:]) if tail
                                  else _i18n.pickf(lg, "yt-dlp 退出码 {rc}", "yt-dlp exit code {rc}", rc=rc))
            _next_att = attempts[attempt_i + 1] if attempt_i + 1 < len(attempts) else None
            _retry_next = False
            if _next_att:
                if _next_att.get("cookie"):
                    _retry_next = True
                elif _next_att.get("kind") == "yt" and (
                        _is_youtube_bot_error(recent_text) or bool((_att or {}).get("cookie"))):
                    # 浏览器 Cookie 读取/解密失败（非人机验证报错）后仍继续尝试 YouTube 参数组
                    _retry_next = True
            if _retry_next:
                _cleanup_partial_files(out_dir, before_files)
                continue
            if _plan_native and not _is_youtube_bot_error(recent_text):
                # 原生直链失败：回退原链接走 yt-dlp 通用解析，绝不让原本能下载的链接因原生适配而失败
                _cleanup_partial_files(out_dir, before_files)
                _switch_plan = True
                break
            err = "\n".join(tail[-8:]) if tail else _i18n.pickf(lg, "yt-dlp 退出码 {rc}", "yt-dlp exit code {rc}", rc=rc)
            if _cookie_decrypt_failed and _plan_base_err:
                err = _plan_base_err
            _cleanup_partial_files(out_dir, before_files)
            if _overseas_fallback and not _plan_overseas_fallback and not _plan_fallback:
                _last_err = err
                _switch_plan = True
                break
            if _plan_overseas_fallback and _last_err:
                return False, ((_last_err + "\n" + err).strip()), ""
            return False, err, ""
        if not _switch_plan and _plan_base_err:
            if _overseas_fallback and not _plan_overseas_fallback and not _plan_fallback:
                _last_err = _plan_base_err
                _switch_plan = True
            else:
                return False, _plan_base_err, ""
        if _switch_plan:
            continue
    return False, _i18n.pick(lg, "下载失败", "Download failed"), ""

# ======================================================================
# 自检 / 诊断
# ======================================================================
def _check_runtime_imports(lang=None):
    lg = _i18n.get_language() if lang is None else _norm_language(lang)
    if not os.path.isfile(PYTHON):
        return False, _i18n.pick(lg, "缺少 runtime\\python.exe", "Missing runtime\\python.exe")
    try:
        _code = ("import sys; sys.path.insert(0, %s); "
                 "import mitmproxy.tools.main, yt_dlp, psutil, site_extractors, overseas_extractors, extra_extractors, tiktok_sign; "
                 "print('OK')") % json.dumps(ENGINE)
        p = _run_capture([PYTHON, "-c", _code],
                         timeout=20, text=True, encoding="utf-8", errors="replace", env=_worker_env(""))
        out = (p.stdout or "").strip()
        if p.returncode == 0 and "OK" in out:
            return True, _i18n.pick(lg, "便携 runtime 正常（mitmproxy / yt-dlp / psutil / 站点适配模块可用）",
                                    "Portable runtime OK (mitmproxy / yt-dlp / psutil / site adapters available)")
        err = ((p.stderr or "") + " " + out).strip().replace("\n", " ")[:180]
        return False, err or _i18n.pickf(lg, "Python 退出码 {rc}", "Python exit code {rc}", rc=p.returncode)
    except Exception as e:
        return False, str(e)


def _dir_writable(path):
    try:
        os.makedirs(path, exist_ok=True)
        tp = os.path.join(path, f".write_test_{os.getpid()}")
        with open(tp, "wb") as f:
            f.write(b"ok")
        os.remove(tp)
        return True, path
    except Exception as e:
        return False, f"{path} ({e})"


def _upstream_desc(lang, upstream):
    lg = _norm_language(lang)
    url = upstream.get("url") or ""
    if lg != "en":
        return upstream.get("desc") or url
    raw = upstream.get("raw") or {}
    src = str(upstream.get("source") or "")
    if "hiddify" in src.lower():
        src_en = "Local proxy"
    elif src == "系统代理":
        src_en = "System proxy"
    elif src == "环境代理":
        src_en = "Environment proxy"
    else:
        src_en = src or "Network proxy"
    loc = raw.get("local") if isinstance(raw, dict) else None
    if loc and len(loc) >= 2:
        return f"{src_en} ({loc[0]}:{loc[1]})"
    return url or src_en


def run_diagnostics(cfg, lang=None):
    """返回 [(名称, 是否正常, 说明), ...]。按语言输出名称与说明。"""
    lg = _i18n.get_language() if lang is None else _norm_language(lang)
    P = lambda zh_s, en_s: _i18n.pick(lg, zh_s, en_s)
    PF = lambda zh_s, en_s, **kw: _i18n.pickf(lg, zh_s, en_s, **kw)
    res = []

    def add(name, ok, detail=""):
        res.append((name, bool(ok), detail))

    add(P("便携程序目录", "Portable app folder"), os.path.isdir(RUNTIME), APP_DIR)
    ok_rt, rt_msg = _check_runtime_imports(lg)
    add(P("便携运行环境", "Portable runtime"), ok_rt, rt_msg)
    if _ytdlp_runtime is not None:
        try:
            _ok_yt, _yt_msg = _ytdlp_runtime.describe_runtime_status(
                "zh" if str(lg).lower().startswith("zh") else "en",
                runtime_dir=RUNTIME, engine_dir=ENGINE)
        except Exception as _e:
            _ok_yt, _yt_msg = False, P("检测失败：", "Check failed: ") + repr(_e)
        add(P("yt-dlp 增强组件（EJS / JS 运行时 / curl-cffi）", "yt-dlp add-ons (EJS / JS runtime / curl-cffi)"),
            _ok_yt, _yt_msg)
    if _nmre_engine is not None:
        try:
            _nm_path = _nmre_engine.find_nmre(runtime_dir=RUNTIME, engine_dir=ENGINE)
        except Exception:
            _nm_path = ""
        add(P("N_m3u8DL-RE 备用引擎", "N_m3u8DL-RE backup engine"), bool(_nm_path),
            PF("已就绪：{p}（HLS/DASH/直播主通道失败时自动兜底）",
               "Ready: {p} (automatic HLS/DASH/live fallback when the primary engine fails)",
               p=_nm_path) if _nm_path else
            P("未找到（若刚更新过，请检查 runtime\\N_m3u8DL-RE.exe 是否被杀毒软件隔离，"
              "恢复并加入白名单后重启；不影响普通下载，只是失去 HLS/DASH 第二引擎兜底）",
              "Not found (if you just updated, check whether runtime\\N_m3u8DL-RE.exe was quarantined "
              "by antivirus, restore it and whitelist it, then restart; normal downloads still work, "
              "only the HLS/DASH second-engine fallback is unavailable)"))
    if _media_parser_bridge is not None:
        try:
            _mp_diag_ok = bool(_media_parser_bridge.available())
            _mp_diag_n = _media_parser_bridge.platform_count() if _mp_diag_ok else 0
            _mp_diag_err = _media_parser_bridge.last_import_error() if not _mp_diag_ok else ""
            if _mp_diag_ok:
                try:
                    _mp_diag_err = _media_parser_bridge.last_platform_error() or _mp_diag_err
                except Exception:
                    _mp_diag_err = ""
            _mp_mod_errs = []
            if _mp_diag_ok:
                try:
                    _mp_mod_errs = list(_media_parser_bridge.platform_errors() or [])
                except Exception:
                    _mp_mod_errs = []
        except Exception as _e:
            _mp_diag_ok, _mp_diag_n, _mp_diag_err, _mp_mod_errs = False, 0, repr(_e), []
        _mp_diag_ready = bool(_mp_diag_ok and _mp_diag_n > 0 and not _mp_mod_errs)
        if _mp_diag_ready:
            _mp_diag_detail = PF("已加载 {n} 个平台解析器（常规下载失败时自动兜底）",
                                 "Loaded {n} platform parsers (automatic fallback when regular download fails)",
                                 n=_mp_diag_n)
        elif _mp_diag_n > 0:
            _mp_diag_detail = PF(
                "已加载 {n} 个平台解析器，但 {m} 个模块加载失败：{err}",
                "Loaded {n} platform parsers, but {m} modules failed to load: {err}",
                n=_mp_diag_n, m=len(_mp_mod_errs), err="; ".join(_mp_mod_errs[:3])[:280])
        else:
            _mp_diag_reason = str(_mp_diag_err or "未发现任何平台解析器")
            _mp_diag_detail = P("解析器不可用：", "Parser unavailable: ") + _mp_diag_reason
        add(P("media-parser 中文平台解析器", "media-parser platform parsers"),
            _mp_diag_ready, _mp_diag_detail)
    add(P("进程识别组件", "Process detection component"), psutil is not None,
        P("psutil 已加载（可识别抖音进程、端口占用并清理残留 worker）",
          "psutil loaded (detects Douyin processes, port owners and clears stale workers)")
        if psutil is not None else
        P("psutil 加载失败：无法可靠识别进程/端口，请使用完整便携版或重新下载",
          "psutil failed to load: cannot reliably detect processes/ports; use the complete portable build"))
    add(P("视频保存组件", "Desktop capture component"),
        os.path.isfile(ADDON) and os.path.isfile(WORKER_MITM),
        ADDON if os.path.isfile(ADDON)
        else P("缺少 runtime\\engine\\capture_addon.py", "Missing runtime\\engine\\capture_addon.py"))
    _extra_engine = ("site_registry.py", "site_extractors.py", "overseas_extractors.py", "extra_extractors.py", "tiktok_sign.py")
    _extra_missing = [x for x in _extra_engine if not os.path.isfile(os.path.join(ENGINE, x))]
    add(P("网页视频组件", "Web video component"),
        os.path.isfile(BROWSER_ADDON) and os.path.isfile(WORKER_BROWSER) and not _extra_missing,
        (BROWSER_ADDON if os.path.isfile(BROWSER_ADDON)
         else P("缺少 runtime\\engine\\browser_addon.py", "Missing runtime\\engine\\browser_addon.py"))
        if (os.path.isfile(BROWSER_ADDON) and os.path.isfile(WORKER_BROWSER) and not _extra_missing)
        else PF("缺少 runtime\\engine\\browser_addon.py、browser_worker.py 或海外适配模块（{x}）",
                "Missing runtime\\engine\\browser_addon.py, browser_worker.py or overseas adapters ({x})",
                x=", ".join(_extra_missing or ["browser_addon.py/browser_worker.py"])))
    add(P("ffmpeg 合并工具", "ffmpeg merger"), os.path.isfile(FFMPEG),
        FFMPEG if os.path.isfile(FFMPEG)
        else P("缺少 runtime\\ffmpeg\\ffmpeg.exe（B站高清合并/HLS/YouTube 需要）",
               "Missing runtime\\ffmpeg\\ffmpeg.exe (needed for Bilibili HD merging / HLS / YouTube)"))
    add(P("自动恢复组件", "Network recovery component"), os.path.isfile(WORKER_GUARD),
        WORKER_GUARD if os.path.isfile(WORKER_GUARD)
        else P("缺少 runtime\\engine\\worker_guard.py", "Missing runtime\\engine\\worker_guard.py"))
    dl_ok = os.path.isfile(WORKER_DOWNLOAD) and os.path.isfile(os.path.join(ENGINE, "douyin_share.py"))
    add(P("链接下载脚本", "Link downloader script"), dl_ok,
        WORKER_DOWNLOAD if dl_ok
        else P("缺少 runtime\\engine\\worker_download.py 或 douyin_share.py",
               "Missing runtime\\engine\\worker_download.py or douyin_share.py"))
    exe = cfg.get("douyin_exe") or ""
    dy_installed = _is_douyin_exe(exe)
    dy_enabled = bool(cfg.get("douyin_capture", True))
    if not dy_installed:
        dy_ok = not dy_enabled
        dy_detail = P("未检测到抖音客户端（自动保存已关闭）", "Douyin app not found (auto-save disabled)") if not dy_enabled else \
            P("尚未识别（点「设置 → 自动识别」；没有抖音也可只用网页视频/B站客户端保存）",
              "Not detected (use Settings → Auto-detect; web video / Bilibili desktop capture also work without Douyin)")
    elif not dy_enabled:
        dy_ok = True
        dy_detail = PF("{exe}（自动保存已关闭）", "{exe} (auto-save disabled)", exe=exe)
    else:
        dy_ok = True
        dy_detail = exe
    add(P("抖音客户端", "Douyin app"), dy_ok, dy_detail)
    snap = snapshot(cfg)
    bili = snap.get("bili") or {}
    bexe = bili.get("exe") or ""
    if not bili.get("installed"):
        bdetail = P("未检测到哔哩哔哩客户端（仅网页视频保存）",
                    "Bilibili desktop app not found (web video capture only)")
        bok = not cfg.get("bili_capture", True)
    elif not cfg.get("bili_capture", True):
        bdetail = PF("{exe}（设置中已关闭）", "{exe} (disabled in Settings)", exe=bexe)
        bok = True
    else:
        if bili.get("watching"):
            stat = P("日志监听中", "watching logs")
        elif bili.get("running"):
            stat = P("客户端运行中，等待开启自动保存", "app running, waiting for auto-save")
        else:
            stat = P("客户端未运行", "app not running")
        bdetail = PF("{exe}（{stat}）", "{exe} ({stat})", exe=bexe, stat=stat)
        bok = True
    add(P("哔哩哔哩客户端", "Bilibili desktop app"), bok, bdetail)
    try:
        port = int(cfg.get("port", 8080))
    except Exception:
        port = 8080
    if not (1024 <= port <= 65535):
        port = 8080
    save_dir = cfg.get("save_dir") or ""
    link_dir = cfg.get("link_dir") or ""
    ok, detail = _dir_writable(save_dir)
    add(P("保存目录可写", "Save folder writable"), ok, detail)
    ok, detail = _dir_writable(link_dir)
    add(P("链接下载目录可写", "Link download folder writable"), ok, detail)

    if snap["running"]:
        add(P("服务端口", "Service port"), True,
            PF("{port} 正在由视频保存服务监听", "{port} is listened to by the video capture service", port=port))
    elif port_listening(port):
        add(P("服务端口", "Service port"), False,
            PF("{port} 被其他程序占用（{owner}）；开启时会自动换端口",
               "{port} is in use by another program ({owner}); a free port is chosen automatically when starting",
               port=port, owner=port_owner(port) or P("未知", "Unknown")))
    else:
        add(P("服务端口", "Service port"), True,
            PF("{port} 空闲可用（被占用会自动换端口）", "{port} is free (switches automatically if occupied)", port=port))

    installed = detect_browsers()
    add(P("浏览器（Edge / Chrome）", "Browsers (Edge / Chrome)"),
        bool(installed.get("edge") or installed.get("chrome")) or not cfg.get("browser_capture", True),
        PF("Edge：{edge}；Chrome：{chrome}", "Edge: {edge}; Chrome: {chrome}",
           edge=installed.get("edge") or P("未安装", "not installed"),
           chrome=installed.get("chrome") or P("未安装", "not installed")))

    pinfo = _classify_system_proxy(port)
    if pinfo.get("enabled") and pinfo.get("external"):
        add(P("系统代理状态", "System proxy status"), True,
            PF("ProxyEnable=1，ProxyServer={srv}（{owner} 正在运行，是本软件的外部网络代理，不是残留；本软件不会修改它）",
               "ProxyEnable=1, ProxyServer={srv} ({owner} is running; used as the external network proxy and left untouched by this app)",
               srv=pinfo.get("server") or "", owner=pinfo.get("owner") or P("本地代理", "local proxy")))
    elif pinfo.get("risky"):
        why = P("指向本软件服务端口", "points to this app's service port") if pinfo.get("ours") else P("指向未运行的本地代理", "points to a local proxy that is not running")
        add(P("系统代理状态", "System proxy status"), False,
            PF("ProxyEnable=1，ProxyServer={srv}  ← 异常/残留（{why}）！请在「检查与日志」点「恢复正常网络」",
               "ProxyEnable=1, ProxyServer={srv}  ← abnormal/leftover ({why})! Click \"Recover network\" in Checks & Log",
               srv=pinfo.get("server") or "", why=why))
    else:
        add(P("系统代理状态", "System proxy status"), True,
            PF("ProxyEnable={en}，ProxyServer={srv}（正常，本软件不会开启系统代理）",
               "ProxyEnable={en}, ProxyServer={srv} (normal; this app never enables the system proxy)",
               en=1 if pinfo.get("enabled") else 0,
               srv=pinfo.get("server") or P("（空）", "(empty)")))

    upstream = detect_upstream_proxy(port)
    _pmode = _norm_proxy_mode(cfg.get("proxy_mode", "smart"))
    add(P("代理模式", "Proxy mode"), True, {
        "direct": P("仅直连：完全不用外部上游代理（本机/国内/海外均直连）",
                    "Direct only: never use an upstream proxy (local/domestic/overseas all direct)"),
        "upstream": P("全部走上游（全局）：除本机/局域网外，所有站点都经上游代理访问",
                      "All via upstream (global): every non-local request goes through the upstream proxy"),
        "smart": P("智能分流：本机/局域网/国内直连，海外站点走上游代理",
                   "Smart split: local/LAN/domestic direct, overseas sites via upstream proxy"),
    }.get(_pmode))
    if _pmode == "direct":
        add(P("海外网站网络", "Overseas site network"), True,
            P("仅直连模式：不使用外部代理；海外站点是否可达取决于本地网络环境",
              "Direct-only mode: no upstream proxy is used; overseas reachability depends on the local network"))
        add(P("外网代理连通性", "External proxy connectivity"), True,
            P("仅直连模式，已跳过外部代理检测", "Direct-only mode; external proxy check skipped"))
    elif upstream.get("url"):
        add(P("海外网站网络", "Overseas site network"), True, _upstream_desc(lg, upstream))
        ok_f, msg_f = test_upstream_foreign(upstream["url"], timeout=10, lang=lg)
        add(P("外网代理连通性", "External proxy connectivity"), ok_f, msg_f)
    else:
        add(P("海外网站网络", "Overseas site network"), not upstream.get("stale"),
            _upstream_desc(lg, upstream) if upstream.get("desc") else P("未检测到外部网络代理", "No external network proxy detected"))
        add(P("外网代理连通性", "External proxy connectivity"), True,
            P("未检测到外部网络代理（国内站点可直连）",
              "No external network proxy detected (domestic sites connect directly)"))

    bstat = []
    for key, name in BROWSER_NAMES.items():
        bi = snap["browsers"].get(key) or {}
        if not bi.get("installed"):
            bstat.append(PF("{name}：未安装", "{name}: not installed", name=name))
        elif not cfg.get(f"browser_{key}", True):
            bstat.append(PF("{name}：未勾选", "{name}: not enabled", name=name))
        elif bi.get("proxied_on_port"):
            bstat.append(PF("{name}：自动保存中（{port}）", "{name}: capturing ({port})", name=name, port=port))
        elif bi.get("running"):
            bstat.append(PF("{name}：运行中（普通模式）", "{name}: running (normal mode)", name=name))
        else:
            bstat.append(PF("{name}：未运行", "{name}: not running", name=name))
    add(P("网页视频状态", "Web video status"), True, P("；", "; ").join(bstat))

    st, thumb, cmsg = cert_status(lg)
    add(P("安全证书", "Security certificate"), st in ("trusted", "missing"),
        cmsg if st != "missing" else P("尚未生成（首次开启时会自动生成并安装信任）",
                                       "Not generated yet (created and trusted automatically on first start)"))
    state_text = {
        "on": P("自动保存运行中", "Auto-save running"),
        "off": P("已停止", "Stopped"),
        "abnormal": P("异常：代理未运行但抖音/浏览器/系统仍指向本地代理",
                      "Abnormal: local proxy is down but Douyin/browser/system still point to it"),
    }.get(snap["state"], snap["state"])
    add(P("当前状态", "Current status"), True, state_text + PF("（端口 {port}）", " (port {port})", port=port))
    add(P("抓取模式", "Capture mode"), True,
        P("安全模式（保守：请求更少、等待更久、B站下载始终直连）",
          "Safe mode (conservative: fewer requests, longer waits, Bilibili always direct)")
        if _norm_capture_mode(cfg.get("capture_mode", "normal")) == "safe"
        else P("普通模式（方便抓取：等待更短、重试更多、B站失败时可走代理兜底）",
               "Normal mode (convenient: shorter waits, more retries, proxy fallback for Bilibili on failure)"))
    return res


def format_diagnostics(items, lang=None):
    lg = _i18n.get_language() if lang is None else _norm_language(lang)
    ok_tag = _i18n.pick(lg, "[正常]", "[OK]")
    bad_tag = _i18n.pick(lg, "[异常]", "[ERROR]")
    sep = _i18n.pick(lg, "：", ": ")
    return "\n".join(f"{ok_tag if ok else bad_tag} {name}{sep}{detail}" for name, ok, detail in items)
