# -*- coding: utf-8 -*-
"""N_m3u8DL-RE 第二下载引擎封装（v5.3.0）

定位：HLS / DASH / 直播的**兜底引擎**。主通道仍是内置下载器与 yt-dlp；只有它们失败时，
且便携 runtime 中存在 N_m3u8DL-RE 可执行文件（``runtime/N_m3u8DL-RE.exe``，也支持环境变量
``DY_NM3U8DL_RE`` 指定路径/目录），才会调用本模块。不新增任何界面开关，不改变操作方式。

设计要点（与主下载逻辑保持同一套规则）：
- 只使用 release 发行版真实支持的参数（经 v0.6.0-beta 20260628 Linux 二进制逐项实测）；
- 固定 ``--no-log`` / ``--no-ansi-color`` / ``--ui-language en-US``：不写日志文件、输出可解析；
- 固定 ``--use-system-proxy false``：代理策略完全由本软件决定（有上游代理才传 ``--custom-proxy``），
  与 yt-dlp 的 ``--proxy ""`` 逻辑一致，避免被 Windows 系统代理绕过；
- ``--auto-select`` 自动选最佳轨；点播完自动 ``-M format=mp4`` 混流（需要 ffmpeg）；
- 直播：``--live-real-time-merge`` + 时长上限 ``--live-record-limit`` + 空闲超时；
- 大文件确认：``download()`` 轮询下载目录体积，跨过阈值时回调 ``large_confirm(proc, size)``，
  由调用方复用现有 1 GB 暂停/询问机制（暂停进程→弹窗→恢复或终止），绝不绕过确认规则；
- 取消：轮询 ``cancel_check()`` 或外部 kill，返回错误文本“已取消下载”，调用方按原有取消流程处理；
- 失败分类兜底：解码输出尾部错误信息，调用方只把本引擎错误拼在原错误后面，不覆盖主通道提示。

许可证：本文件为本项目原创封装代码；N_m3u8DL-RE 本体为 MIT 许可证（见 THIRD_PARTY_NOTICES.md）。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request

import safe_headers

try:
    import ytdlp_runtime as _ytdlp_runtime
except Exception:  # pragma: no cover
    _ytdlp_runtime = None

NMRE_ENV = "DY_NM3U8DL_RE"
_EXE_NAMES = ("N_m3u8DL-RE.exe", "N_m3u8DL-RE", "nm3u8dl-re.exe", "nm3u8dl-re")
_SUBDIRS = ("", "bin", "tools")

MEDIA_EXTS = (".mp4", ".mkv", ".ts", ".m4a", ".mp3", ".flv", ".webm", ".aac", ".mov")

# 不转发给 N_m3u8DL-RE 的请求头（hop-by-hop / 由它自己计算）
_SKIP_HEADERS = frozenset((
    "host", "content-length", "connection", "transfer-encoding", "accept-encoding",
    "range", "if-range", "upgrade", "proxy-connection", "proxy-authorization",
    "te", "trailer",
))

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _candidate_dirs(runtime_dir=None, engine_dir=None):
    if _ytdlp_runtime is not None:
        try:
            return _ytdlp_runtime.candidate_runtime_dirs(runtime_dir=runtime_dir,
                                                          engine_dir=engine_dir)
        except Exception:
            pass
    out = []
    for d in (runtime_dir, os.environ.get("DY_RUNTIME_DIR", "")):
        if d and os.path.isdir(d):
            out.append(os.path.abspath(d))
    return out


def find_nmre(runtime_dir=None, engine_dir=None):
    """定位 N_m3u8DL-RE 可执行文件；找不到返回空串。

    查找顺序：环境变量 ``DY_NM3U8DL_RE``（文件或目录）→ 便携 runtime 目录及 bin/tools 子目录
    → 程序目录（engine 的上一级 / 传入的 engine_dir）。不扫描系统 PATH，避免调用到版本不明的旧文件。
    """
    env_val = os.environ.get(NMRE_ENV, "").strip().strip('"')
    if env_val:
        if os.path.isfile(env_val):
            return os.path.abspath(env_val)
        if os.path.isdir(env_val):
            for nm in _EXE_NAMES:
                p = os.path.join(env_val, nm)
                if os.path.isfile(p):
                    return os.path.abspath(p)
    for base in _candidate_dirs(runtime_dir, engine_dir):
        for sub in _SUBDIRS:
            d = os.path.join(base, sub) if sub else base
            for nm in _EXE_NAMES:
                p = os.path.join(d, nm)
                try:
                    if os.path.isfile(p):
                        return os.path.abspath(p)
                except Exception:
                    continue
    return ""


def media_kind(url, content_type=""):
    """判断 URL 是否直链 HLS/DASH；返回 ``"hls"`` / ``"dash"`` / ``""``。"""
    s = str(url or "").strip()
    ct = str(content_type or "").lower()
    try:
        path = urllib.parse.urlparse(s).path.lower()
        ext = os.path.splitext(path)[1]
    except Exception:
        ext = ""
    if "mpegurl" in ct and ext not in (".mpd",):
        return "hls"
    if "dash+xml" in ct:
        return "dash"
    if ext in (".m3u8", ".m3u"):
        return "hls"
    if ext == ".mpd":
        return "dash"
    return ""


def is_hls_or_dash_url(url, content_type=""):
    return bool(media_kind(url, content_type))


def _url_origin(url):
    """返回 (scheme, hostname, port)；用于判断是否跨源/降级（含不同端口）。"""
    return safe_headers.url_origin(url)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """跨源/跨端口/降级重定向时仅保留安全头白名单，避免任意自定义认证头泄露。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return None
        try:
            if safe_headers.redirect_requires_header_strip(req.full_url, new.full_url or newurl):
                for store in (new.headers, new.unredirected_hdrs):
                    safe_headers.strip_unsafe_headers_in_place(store)
        except Exception:
            pass
        return new


def _build_safe_opener(proxy=""):
    pxy = str(proxy or "").strip()
    if pxy.lower().startswith(("http://", "https://")):
        ph = urllib.request.ProxyHandler({"http": pxy, "https": pxy})
    else:
        ph = urllib.request.ProxyHandler({})
    return urllib.request.build_opener(ph, _SafeRedirectHandler())


def _headers_for_target(src_url, dst_url, headers):
    """跨源/跨端口或 HTTPS→HTTP 降级时只保留安全头白名单（主清单→变体流同规则）。"""
    if not isinstance(headers, dict) or not headers:
        return headers
    try:
        if not safe_headers.redirect_requires_header_strip(src_url, dst_url):
            return headers
    except Exception:
        pass
    return safe_headers.filter_cross_origin_headers(headers)


_DIRECT_MEDIA_EXTS = frozenset((
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".flv", ".ts", ".m4a", ".mp3",
    ".aac", ".ogg", ".oga", ".wav", ".opus", ".3gp", ".avi", ".wmv", ".m2ts", ".mts",
))


def _url_looks_manifest_path(url):
    """路径/查询参数是否可能指向 HLS/DASH（含无扩展名的 /hls/、/vod/、/v/ 与 ?format=m3u8）。

    E4：已知直链媒体扩展名（.mp4/.mov/.mkv/...）不能因为路径里带 live/v/play/stream
    就预探测；否则一次性签名 URL 会被 Range 探测提前消耗，普通 MP4 也会多发一次 GET。
    只有明确清单扩展名/查询参数，或无扩展名/非媒体扩展名且路径分词像清单时才探测。
    """
    try:
        u = urllib.parse.urlparse(str(url or "").strip())
        path = urllib.parse.unquote(u.path or "").lower()
        query = urllib.parse.parse_qs(u.query or "", keep_blank_values=False)
    except Exception:
        return False
    ext = os.path.splitext(path)[1]
    # 明确清单扩展名一定探测（即使路径里同时带 .mp4 之类的伪装后缀也不影响）
    if ext in (".m3u8", ".m3u", ".mpd") or any(tok in path for tok in (".m3u8", ".m3u", ".mpd")):
        return True
    # 查询参数明确指定清单格式时仍探测
    for key in ("format", "type", "ext", "extension", "output", "container", "fmt", "outputformat"):
        for val in query.get(key, []):
            low = str(val or "").lower()
            if any(tok in low for tok in ("m3u8", "m3u", "mpd", "mpegurl", "hls", "dash")):
                return True
    # 已知直链媒体扩展名：跳过路径词预探测，走单次 GET + 响应驱动兜底
    if ext in _DIRECT_MEDIA_EXTS:
        return False
    # 路径按 / _ . - 分词，避免仅匹配少量固定子串而漏掉 /hls/abc、/vod/abc、/v/abc。
    tokens = {tok for tok in re.split(r"[/_.\-]+", path) if tok}
    if tokens & {"hls", "dash", "live", "vod", "play", "v", "stream", "manifest",
                 "playlist", "master", "m3u8", "m3u", "mpd"}:
        return True
    return False


def probe_media_kind(url, headers=None, proxy="", timeout=6.0):
    """对无扩展名签名地址做一次轻量嗅探，返回 ``"hls"`` / ``"dash"`` / ``""``。

    只读取响应头与前 4 KB（带 Range），用于识别 ``/stream?token=...`` 这类地址。
    """
    kind = media_kind(url)
    if kind:
        return kind
    import urllib.request
    s = str(url or "").strip()
    if not s.lower().startswith(("http://", "https://")):
        return ""
    # 无扩展名直链（/download?id=... 等）不做额外探测 GET：避免每条目多发一次请求，
    # 更避免一次性签名 URL 被探测请求提前消耗。只有路径像播放清单时才轻量嗅探（N8）。
    if url and not _url_looks_manifest_path(s):
        return ""
    hdr = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
    if isinstance(headers, dict):
        for k, v in headers.items():
            name = clean_header_value(k)
            low = name.lower()
            if not name or low in _SKIP_HEADERS or low == "accept-encoding":
                continue
            val = clean_header_value(v)
            if val:
                hdr[name] = val
    hdr["Accept-Encoding"] = "identity"
    hdr["Range"] = "bytes=0-4095"
    try:
        opener = _build_safe_opener(proxy)
        req = urllib.request.Request(s, headers=hdr)
        with opener.open(req, timeout=float(timeout or 6.0)) as resp:
            ctype = ""
            try:
                ctype = str(resp.headers.get("Content-Type") or "")
            except Exception:
                pass
            kind = media_kind(s, ctype)
            if kind:
                return kind
            try:
                data = resp.read(4096)
            except Exception:
                data = b""
        low = data.decode("utf-8", "replace").lstrip("\ufeff \t\r\n").lower()
        if low.startswith("#extm3u"):
            return "hls"
        if "<mpd" in low[:2048] or (low.startswith("<?xml") and "<mpd" in low[:2048]):
            return "dash"
    except Exception:
        return ""
    return ""


def detect_media_kind(url, headers=None, proxy="", timeout=6.0, content_type=""):
    """扩展名/Content-Type 优先；无法判断时再对地址做一次轻量内容嗅探。"""
    kind = media_kind(url, content_type)
    if kind:
        return kind
    return probe_media_kind(url, headers=headers, proxy=proxy, timeout=timeout)


def format_hms(seconds):
    """秒 → HH:MM:SS（N_m3u8DL-RE --live-record-limit 格式）。"""
    try:
        total = max(0, int(round(float(seconds or 0))))
    except Exception:
        total = 0
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return "%02d:%02d:%02d" % (h, m, s)


def clean_header_value(v):
    """去掉 CR/LF 等控制字符，防止通过请求头注入额外行。"""
    s = str(v if v is not None else "")
    s = s.replace("\r", "").replace("\n", "").replace("\x00", "")
    return s.strip()


def build_command(nmre_path, url, save_dir, save_name="", headers=None, proxy="",
                  ffmpeg_path="", live=False, max_sec=0, tmp_dir="", thread_count=0,
                  timeout=30, retry_count=0, extra_args=None,
                  pre_args=None):
    """构造 N_m3u8DL-RE 命令参数列表（纯函数，便于测试）。

    ``pre_args`` 仅用于测试替身（如 ``["-c", code]`` 传给 Python 解释器），正常调用不传。
    """
    args = [str(nmre_path)] + list(pre_args or [])
    args += [str(url)]
    # 注意：v0.6.0-beta release (20260628) 不支持 --no-config / --live-idle-timeout（那是
    # 仓库更新版 README 的未发布参数，传了会直接参数错误），这里只发 release 支持的参数；
    # 直播空闲看门狗改由 run_command 内部监控下载目录体积实现。
    args += ["--no-log", "--no-ansi-color", "--ui-language", "en-US",
             "--auto-select", "--use-system-proxy", "false"]
    if save_dir:
        args += ["--save-dir", str(save_dir)]
    if save_name:
        args += ["--save-name", str(save_name)]
    if tmp_dir:
        args += ["--tmp-dir", str(tmp_dir)]
    if ffmpeg_path:
        args += ["--ffmpeg-binary-path", str(ffmpeg_path)]
    # 点播：完成后尝试用 ffmpeg 混流成 mp4；直播：实时合并（--live-real-time-merge），
    # 结束后同样按 mp4 混流（ffmpeg 可用时）
    args += ["-M", "format=mp4"]
    try:
        _to = int(float(timeout or 0))
    except Exception:
        _to = 0
    if _to > 0:
        args += ["--http-request-timeout", str(_to)]
    try:
        _rc = int(retry_count or 0)
    except Exception:
        _rc = 0
    if _rc > 0:
        args += ["--download-retry-count", str(_rc)]
    try:
        _tc = int(thread_count or 0)
    except Exception:
        _tc = 0
    if _tc > 0:
        args += ["--thread-count", str(_tc)]
    if live:
        args += ["--live-real-time-merge", "--live-keep-segments", "false"]
        try:
            _ms = float(max_sec or 0)
        except Exception:
            _ms = 0.0
        if _ms > 0:
            args += ["--live-record-limit", format_hms(_ms)]
    # 请求头：逐条 -H "Name: value"（过滤 hop-by-hop 头，清洗 CR/LF）
    hdr = headers or {}
    if isinstance(hdr, dict):
        for k, v in hdr.items():
            name = clean_header_value(k)
            if not name or name.lower() in _SKIP_HEADERS:
                continue
            val = clean_header_value(v)
            if not val:
                continue
            args += ["-H", "%s: %s" % (name, val)]
    # 代理：总是禁用系统代理；有显式上游代理才用 --custom-proxy
    pxy = str(proxy or "").strip()
    if pxy.lower().startswith(("http://", "https://")):
        args += ["--custom-proxy", pxy]
    args += list(extra_args or [])
    return args


def _dir_size(paths):
    total = 0
    for root in paths or ():
        if not root:
            continue
        try:
            if os.path.isfile(root):
                total += os.path.getsize(root)
                continue
            for dirpath, _dirs, files in os.walk(root):
                for fn in files:
                    try:
                        total += os.path.getsize(os.path.join(dirpath, fn))
                    except Exception:
                        pass
        except Exception:
            pass
    return total


def kill_process(proc):
    """结束 N_m3u8DL-RE 及其可能拉起的 ffmpeg 子进程。"""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:
        pass
    try:
        import psutil
        p = psutil.Process(int(proc.pid))
        kids = p.children(recursive=True)
        for c in kids:
            try:
                c.kill()
            except Exception:
                pass
        try:
            p.kill()
        except Exception:
            pass
        # 只回收孙进程，绝不 wait 主进程：Popen 自己要 waitpid 它，
        # 若此处先回收，Popen.poll()/wait() 会因 ECHILD 误报退出码 0。
        if kids:
            try:
                psutil.wait_procs(kids, timeout=3)
            except Exception:
                pass
        return
    except Exception:
        pass
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _clean_env():
    env = os.environ.copy()
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy",
              "all_proxy", "NO_PROXY", "no_proxy"):
        env.pop(k, None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _strip_ansi(s):
    return _ANSI_RE.sub("", str(s or ""))


def _quick_file_sig(path):
    """E8：读取首尾各 64KB 的 sha256，用于识别同名文件被覆盖成更小内容。"""
    try:
        import hashlib
        size = os.path.getsize(path)
        h = hashlib.sha256()
        with open(path, "rb") as f:
            h.update(f.read(65536))
            if size > 65536:
                f.seek(max(65536, size - 65536))
                h.update(f.read(65536))
        return h.hexdigest()
    except Exception:
        return ""


def _snapshot_output_files(save_dir, save_name=""):
    """记录调用前已存在的候选媒体文件（大小/mtime/首尾指纹），防止把同名旧文件误当成本次成果。"""
    snap = {}
    prefix = str(save_name or "")
    try:
        names = os.listdir(save_dir)
    except Exception:
        return snap
    for fn in names:
        low = fn.lower()
        if not low.endswith(MEDIA_EXTS):
            continue
        if prefix and not fn.startswith(prefix):
            continue
        p = os.path.join(save_dir, fn)
        try:
            if os.path.isfile(p):
                st = os.stat(p)
                snap[os.path.abspath(p)] = {
                    "size": int(st.st_size),
                    "mtime_ns": int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
                    "sig": _quick_file_sig(p),
                }
        except Exception:
            continue
    return snap


def find_output_file(save_dir, save_name="", min_bytes=1, before_snapshot=None):
    """在 save_dir 里找 N_m3u8DL-RE 成品媒体文件（优先精确 save_name.mp4 → 最大媒体文件）。

    ``before_snapshot`` 传入调用前 ``_snapshot_output_files`` 结果时，只接受本次运行
    新出现、体积变化、mtime 变化或首尾指纹变化的文件；预置的同名旧文件完全未动时
    即使体积足够也不会被误判为成功，同名覆盖成更小的合法新文件则能被识别（E8）。
    """
    try:
        names = os.listdir(save_dir)
    except Exception:
        return ""
    cands = []
    prefix = str(save_name or "")
    for fn in names:
        low = fn.lower()
        if not low.endswith(MEDIA_EXTS):
            continue
        if prefix and not fn.startswith(prefix):
            continue
        p = os.path.join(save_dir, fn)
        try:
            if not os.path.isfile(p):
                continue
            st = os.stat(p)
            sz = int(st.st_size)
            mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
        except Exception:
            continue
        if before_snapshot is not None:
            old = before_snapshot.get(os.path.abspath(p))
            if old is not None:
                if isinstance(old, dict):
                    old_sz = int(old.get("size", -1))
                    old_m = old.get("mtime_ns")
                    old_sig = old.get("sig") or ""
                    changed = (sz != old_sz)
                    if not changed and old_m is not None and mtime_ns != int(old_m):
                        changed = True
                    if not changed and old_sig and _quick_file_sig(p) != old_sig:
                        changed = True
                    if not changed:
                        continue
                else:
                    if sz <= int(old):
                        continue
        if sz < max(1, int(min_bytes or 1)):
            continue
        rank = 0
        if prefix and fn == prefix + ".mp4":
            rank = 3
        elif prefix and fn.startswith(prefix):
            rank = 2 if low.endswith(".mp4") else 1
        cands.append((rank, sz, p))
    if not cands:
        return ""
    cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return cands[0][2]


def run_command(cmd, cwd=None, cancel_check=None, timeout=None, on_line=None,
                popen=None, large_confirm=None, confirm_threshold=0,
                work_dirs=None, env=None, kill_fn=None, poll_interval=0.15,
                idle_timeout=None):
    """执行命令并轮询取消 / 超时 / 大文件确认，返回结果 dict。

    返回键：``ok`` (returncode==0 且未取消/未拒绝/未超时)、``returncode``、``canceled``、
    ``declined``、``timed_out``、``idle_stopped``、``err``、``tail``。
    ``idle_timeout`` > 0 时监控 ``work_dirs`` 体积，长时间无增长视为卡死并结束进程。
    """
    _env = _clean_env() if env is None else env
    _no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    _popen = popen or subprocess.Popen
    _kill = kill_fn or kill_process
    try:
        proc = _popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                      stdin=subprocess.DEVNULL, cwd=cwd, env=_env,
                      text=True, encoding="utf-8", errors="replace", bufsize=1,
                      creationflags=_no_win)
    except Exception as e:
        return {"ok": False, "returncode": -1, "canceled": False, "declined": False,
                "timed_out": False, "idle_stopped": False,
                "err": "无法启动 N_m3u8DL-RE：%s" % (e,), "tail": ""}
    tail = []
    lock = threading.Lock()

    def _reader():
        try:
            out = proc.stdout
            if out is None:
                return
            for raw in out:
                line = _strip_ansi(raw.rstrip("\r\n"))
                if not line:
                    continue
                with lock:
                    tail.append(line)
                    if len(tail) > 80:
                        del tail[:-80]
                if on_line is not None:
                    try:
                        on_line(line)
                    except Exception:
                        pass
        except Exception:
            pass

    rt = threading.Thread(target=_reader, daemon=True)
    rt.start()
    started = time.monotonic()
    canceled = False
    declined = False
    timed_out = False
    idle_stopped = False
    decline_err = ""
    confirmed = False
    _thr = int(confirm_threshold or 0)
    try:
        _idle_limit = float(idle_timeout or 0)
    except Exception:
        _idle_limit = 0.0
    _last_growth = time.monotonic()
    _last_size = -1
    _last_size_check = 0.0
    # 大文件确认与空闲监测共用同一份目录体积结果；统一节流，避免每 0.15s 全目录 os.walk。
    _last_confirm_check = 0.0
    _size_scan_interval = 0.5
    while proc.poll() is None:
        if cancel_check is not None:
            try:
                if cancel_check():
                    canceled = True
                    _kill(proc)
                    break
            except Exception:
                pass
        if timeout is not None:
            try:
                if (time.monotonic() - started) >= float(timeout):
                    timed_out = True
                    _kill(proc)
                    break
            except Exception:
                pass
        _now_m = time.monotonic()
        _need_confirm = (_thr > 0 and not confirmed and large_confirm is not None
                         and (_now_m - _last_confirm_check) >= _size_scan_interval)
        _need_idle = (_idle_limit > 0 and bool(work_dirs)
                      and (_now_m - _last_size_check) >= _size_scan_interval)
        if _need_confirm or _need_idle:
            _cur_sz = _dir_size(work_dirs)
            if _need_confirm:
                _last_confirm_check = _now_m
                if _cur_sz >= _thr:
                    try:
                        _allow, _why = large_confirm(proc, _cur_sz)
                    except Exception:
                        _allow, _why = True, ""
                    if _allow:
                        confirmed = True
                    else:
                        declined = True
                        decline_err = str(_why or "用户取消下载")
                        _kill(proc)
                        break
            if _need_idle:
                _last_size_check = _now_m
                if _cur_sz > _last_size:
                    _last_size = _cur_sz
                    _last_growth = _now_m
                elif (_now_m - _last_growth) >= _idle_limit:
                    idle_stopped = True
                    _kill(proc)
                    break
        time.sleep(poll_interval)
    try:
        _rc = proc.wait(timeout=8)
    except Exception:
        try:
            _kill(proc)
        except Exception:
            pass
        try:
            _rc = proc.wait(timeout=5)
        except Exception:
            _rc = -1
    try:
        rt.join(timeout=3)
    except Exception:
        pass
    with lock:
        tail_text = "\n".join(tail)
    # 外部（任务中心/取消按钮）用 psutil 结束并回收子进程时，Popen.poll() 可能因 ECHILD 返回 0；
    # 以取消信号为准，绝不把已取消的任务误判为成功。
    if not (canceled or declined or timed_out or idle_stopped) and cancel_check is not None:
        try:
            if cancel_check():
                canceled = True
        except Exception:
            pass
    if canceled:
        return {"ok": False, "returncode": _rc, "canceled": True, "declined": False,
                "timed_out": False, "idle_stopped": False, "err": "已取消下载", "tail": tail_text}
    if declined:
        return {"ok": False, "returncode": _rc, "canceled": False, "declined": True,
                "timed_out": False, "idle_stopped": False, "err": decline_err, "tail": tail_text}
    if timed_out:
        return {"ok": False, "returncode": _rc, "canceled": False, "declined": False,
                "timed_out": True, "idle_stopped": False, "err": "N_m3u8DL-RE 执行超时", "tail": tail_text}
    if idle_stopped:
        return {"ok": False, "returncode": _rc, "canceled": False, "declined": False,
                "timed_out": False, "idle_stopped": True,
                "err": "N_m3u8DL-RE 长时间没有新数据（空闲超时）", "tail": tail_text}
    if _rc == 0:
        return {"ok": True, "returncode": 0, "canceled": False, "declined": False,
                "timed_out": False, "idle_stopped": False, "err": "", "tail": tail_text}
    lines = [ln.strip() for ln in tail_text.splitlines() if ln.strip()]
    msg = " | ".join(lines[-4:]) if lines else ("N_m3u8DL-RE 退出码 %s" % _rc)
    return {"ok": False, "returncode": _rc, "canceled": False, "declined": False,
            "timed_out": False, "idle_stopped": idle_stopped, "err": msg[:400],
            "tail": tail_text}


def _mp4_top_level_types(path):
    """读取 ISO BMFF 顶层盒类型；只收录边界完整（不越过文件尾）的盒，截断即停止。"""
    types = []
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            off = 0
            for _i in range(128):
                if off + 8 > size:
                    break
                f.seek(off)
                hdr = f.read(16)
                if len(hdr) < 8:
                    break
                bsize = int.from_bytes(hdr[:4], "big")
                btype = hdr[4:8].decode("latin1", "replace")
                hsize = 8
                if bsize == 1:
                    if len(hdr) < 16:
                        break
                    bsize = int.from_bytes(hdr[8:16], "big")
                    hsize = 16
                elif bsize == 0:
                    bsize = size - off
                if bsize < hsize or bsize > size - off:
                    break
                if btype.strip("\x00") == "":
                    break
                types.append(btype)
                off += bsize
    except Exception:
        return []
    return types


def _find_probe_binary(ffmpeg_path):
    fp = str(ffmpeg_path or "").strip()
    if not fp or not os.path.isfile(fp):
        return "", ""
    d = os.path.dirname(fp)
    base = os.path.basename(fp)
    cands = []
    if "ffmpeg" in base.lower():
        cands.append(os.path.join(d, base.replace("ffmpeg", "ffprobe").replace("FFmpeg", "ffprobe")))
    cands.extend((os.path.join(d, "ffprobe.exe"), os.path.join(d, "ffprobe")))
    probe = ""
    for c in cands:
        try:
            if os.path.isfile(c):
                probe = c
                break
        except Exception:
            continue
    return fp, probe


def _media_probe_usable(path, ffmpeg_path):
    """E8：有 ffprobe 用 ffprobe，没有 ffprobe 时用 ffmpeg 本身探流/校验前 0.5 秒。

    仅当调用方提供了真实存在的 ffmpeg/ffprobe 才执行；未提供或二进制无法启动时
    返回 True，由容器结构校验兜底，避免测试环境缺失二进制误杀有效录制。
    """
    ffmpeg, probe = _find_probe_binary(ffmpeg_path)
    if not ffmpeg and not probe:
        return True
    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    if probe:
        try:
            r = subprocess.run(
                [probe, "-v", "error", "-show_entries", "stream=codec_type",
                 "-of", "default=nw=1:nk=1", path],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                encoding="utf-8", errors="replace", timeout=8, env=_clean_env(),
                creationflags=no_win)
            return bool(r.returncode == 0 and str(r.stdout or "").strip())
        except Exception:
            pass
    if ffmpeg:
        try:
            r = subprocess.run(
                [ffmpeg, "-v", "error", "-nostdin", "-i", path,
                 "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-t", "0.5",
                 "-f", "null", "-"],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10,
                env=_clean_env(), creationflags=no_win)
            return r.returncode == 0
        except Exception:
            pass
    return True


def _ffprobe_usable(path, ffmpeg_path):
    """兼容旧调用名：委托给 _media_probe_usable。"""
    return _media_probe_usable(path, ffmpeg_path)


def _ts_structure_usable(path):
    """E8：校验 MPEG-TS 连续 188 字节同步字节 + PES 起始码，不再只看固定 16KB 门槛。"""
    try:
        size = os.path.getsize(path)
        if size < 188 * 2:
            return False
        with open(path, "rb") as f:
            data = f.read(188 * 64)
    except Exception:
        return False
    cnt = len(data) // 188
    if cnt < 2:
        return False
    check = min(16, cnt)
    for i in range(check):
        if data[i * 188] != 0x47:
            return False
    pes_seen = 0
    for i in range(cnt):
        p = data[i * 188:(i + 1) * 188]
        if len(p) < 188 or p[0] != 0x47:
            return False
        pusi = bool(p[1] & 0x40)
        afc = (p[3] >> 4) & 0x03
        off = 4
        if afc & 0x02:
            if off >= 188:
                continue
            off = 5 + p[4]
        if pusi and (afc & 0x01) and off + 3 <= 188 and p[off:off + 3] == b"\x00\x00\x01":
            pes_seen += 1
    # 至少要有 2 个 TS 包；包数足够时要求看到合法 PES 起始（首包 PAT 不算）
    return (pes_seen > 0) if cnt >= 8 else True


def _flv_structure_usable(path):
    """E8：校验 FLV 头 + 前若干 tag 结构与边界，不再只看固定 8KB 门槛。"""
    try:
        size = os.path.getsize(path)
        if size < 9 + 4 + 11:
            return False
        with open(path, "rb") as f:
            head = f.read(min(size, 512 * 1024))
    except Exception:
        return False
    if len(head) < 9 or head[:3] != b"FLV":
        return False
    if head[3] > 1:
        return False
    try:
        data_off = int.from_bytes(head[5:9], "big")
    except Exception:
        return False
    if data_off < 9 or data_off + 11 > size:
        return False
    if data_off + 4 > len(head):
        return True
    off = data_off + 4
    tags = 0
    has_av = False
    while off + 11 <= size and tags < 16:
        if off + 11 > len(head):
            break
        ttype = head[off]
        if ttype not in (8, 9, 18):
            return False
        dsize = int.from_bytes(head[off + 1:off + 4], "big")
        if off + 11 + dsize + 4 > size:
            return False
        if ttype in (8, 9):
            has_av = True
        off += 11 + dsize + 4
        tags += 1
    return tags >= 1 and has_av


def recorded_output_usable(path, ffmpeg_path=""):
    """判断直播空闲收尾/同名覆盖时已落盘的文件是不是可用录制成品。

    E8：按容器结构而不是固定字节数判断——MP4 顶层盒完整、TS 同步字节+PES、FLV 头/tag；
    短小但有效的 2KB 级 MP4、12KB TS、7KB FLV 不再误拒；随后有 ffprobe/ffmpeg 时再探流，
    拒绝 ftyp+moov+全零 mdat 之类伪结构。
    """
    try:
        size = os.path.getsize(path)
    except Exception:
        return False
    if size < 32:
        return False
    try:
        with open(path, "rb") as f:
            head = f.read(512)
    except Exception:
        return False
    # ISO BMFF / MP4 / M4A：顶层盒必须边界完整，且包含 moov + mdat/moof
    if len(head) >= 12 and head[4:8] in (b"ftyp", b"styp"):
        types = _mp4_top_level_types(path)
        if not ("moov" in types and ("mdat" in types or "moof" in types)):
            return False
        return _media_probe_usable(path, ffmpeg_path)
    # MPEG-TS：同步字节 + PES 结构
    if head[:1] == b"\x47":
        if not _ts_structure_usable(path):
            return False
        return _media_probe_usable(path, ffmpeg_path)
    # FLV：头 + tag 结构
    if head[:3] == b"FLV":
        if not _flv_structure_usable(path):
            return False
        return _media_probe_usable(path, ffmpeg_path)
    # Matroska / Ogg / WAV / ID3 / ADTS：至少满足最小容器头长度，再由可选探流校验
    if head[:4] in (b"\x1aE\xdf\xa3", b"OggS"):
        if size < 128:
            return False
        return _media_probe_usable(path, ffmpeg_path)
    if head[:4] == b"RIFF" and len(head) >= 12 and head[8:12] == b"WAVE":
        if size < 44:
            return False
        return _media_probe_usable(path, ffmpeg_path)
    if head[:3] == b"ID3":
        if size < 128:
            return False
        return _media_probe_usable(path, ffmpeg_path)
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        if size < 64:
            return False
        return _media_probe_usable(path, ffmpeg_path)
    return False


def _has_sensitive_headers(headers):
    """请求头里是否存在跨源必须剥离的认证/自定义头（Cookie/Authorization/X-* 等）。"""
    if not isinstance(headers, dict) or not headers:
        return False
    for k, v in headers.items():
        name = clean_header_value(k)
        if not name or not clean_header_value(v):
            continue
        low = name.lower()
        if low in _SKIP_HEADERS or low == "accept-encoding":
            continue
        if not safe_headers.is_safe_cross_origin_header(low):
            return True
    return False


def download(url, save_dir, save_name="", headers=None, proxy="", ffmpeg_path="",
             live=False, max_sec=0, tmp_dir="", thread_count=0, timeout=30,
             retry_count=0, idle_timeout=0, nmre_path="", popen=None,
             cancel_check=None, timeout_limit=None, on_line=None,
             large_confirm=None, confirm_threshold=0, extra_args=None,
             pre_args=None, runtime_dir=None, engine_dir=None):
    """下载一条 HLS/DASH（点播或直播）到 save_dir，返回 ``(ok, filepath, err)``。

    - ``save_dir`` / ``tmp_dir`` 由调用方准备并负责事后清理；成品文件名以 ``save_name`` 为前缀，
      实际路径通过 ``find_output_file`` 检测返回；
    - ``large_confirm(proc, current_bytes) -> (allow, message)`` 在下载体积达到
      ``confirm_threshold`` 时被调用（调用方应使用现有暂停/弹窗/恢复逻辑）；
    - ``cancel_check() -> bool`` 返回 True 时结束进程并返回 ``"已取消下载"``。
    """
    exe = str(nmre_path or "").strip() or find_nmre(runtime_dir=runtime_dir, engine_dir=engine_dir)
    if not exe:
        return False, "", "未找到 N_m3u8DL-RE 引擎"
    if not str(url or "").strip():
        return False, "", "缺少流媒体地址"
    try:
        os.makedirs(save_dir, exist_ok=True)
        use_tmp = tmp_dir or os.path.join(save_dir, "_tmp")
        os.makedirs(use_tmp, exist_ok=True)
    except Exception as e:
        return False, "", "无法创建临时目录：%s" % (e,)
    before_outputs = _snapshot_output_files(save_dir, save_name=save_name)
    # E1：只要请求头里含认证/自定义头，就绝不能把原头通过 -H 交给外部 N_m3u8DL-RE。
    # 改由本地安全网关承接真实请求，NMRE 只拿到本地地址和白名单安全头；
    # 网关按目标 origin 逐跳裁剪，HLS 变体/分片/密钥/MAP 与 DASH MPD/分片全部走网关。
    gateway = None
    effective_url = str(url)
    effective_headers = headers
    effective_proxy = proxy
    if _has_sensitive_headers(headers):
        try:
            from safe_stream_gateway import SafeStreamGateway
            gateway = SafeStreamGateway(url, headers=headers, proxy=proxy,
                                        timeout=max(10.0, float(timeout or 30)))
            effective_url = gateway.start()
            effective_headers = safe_headers.filter_cross_origin_headers(headers)
            effective_proxy = ""
        except Exception as e:
            try:
                if gateway is not None:
                    gateway.stop()
            except Exception:
                pass
            return False, "", "安全转发网关启动失败：%s" % (e,)
    try:
        cmd = build_command(
            exe, effective_url, save_dir, save_name=save_name, headers=effective_headers,
            proxy=effective_proxy, ffmpeg_path=ffmpeg_path, live=live, max_sec=max_sec,
            tmp_dir=use_tmp, thread_count=thread_count, timeout=timeout,
            retry_count=retry_count, extra_args=extra_args, pre_args=pre_args)
        res = run_command(cmd, cancel_check=cancel_check, timeout=timeout_limit,
                          on_line=on_line, popen=popen, large_confirm=large_confirm,
                          confirm_threshold=confirm_threshold,
                          work_dirs=[save_dir, use_tmp], idle_timeout=idle_timeout)
    finally:
        if gateway is not None:
            try:
                gateway.stop()
            except Exception:
                pass
    if res.get("idle_stopped"):
        # 直播空闲超时是“主播下播/断流”的正常收尾条件：只要已经录到可用的容器成品，
        # 就必须保留已录内容并返回成功，调用方随后会把它移动到保存目录（L1）。
        # 点播空闲超时、或直播只留下 16 字节残片/无 moov 的截断文件，仍按失败处理。
        if live:
            _fp_idle = find_output_file(save_dir, save_name=save_name, min_bytes=1,
                                        before_snapshot=before_outputs)
            if _fp_idle and recorded_output_usable(_fp_idle, ffmpeg_path=ffmpeg_path):
                return True, _fp_idle, ""
        return False, "", "N_m3u8DL-RE 长时间没有新数据（空闲超时）"
    if not res.get("ok"):
        return False, "", str(res.get("err") or "N_m3u8DL-RE 下载失败")
    fp = find_output_file(save_dir, save_name=save_name, before_snapshot=before_outputs)
    if not fp:
        return False, "", "N_m3u8DL-RE 已退出但未找到输出文件"
    # E8：同名旧文件被本次覆盖时，用容器结构/探流确认新内容确实可播放（允许新文件更小）
    if before_outputs and os.path.abspath(fp) in before_outputs:
        if not recorded_output_usable(fp, ffmpeg_path=ffmpeg_path):
            return False, "", "N_m3u8DL-RE 覆盖后的输出文件校验未通过"
    return True, fp, ""


def fetch_manifest_text(url, headers=None, proxy="", timeout=10.0, max_bytes=512 * 1024):
    """轻量拉取 HLS/DASH 清单文本（用于判断直播/点播）；失败返回空串。"""
    import urllib.request
    s = str(url or "").strip()
    if not s.lower().startswith(("http://", "https://")):
        return ""
    hdr = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
    if isinstance(headers, dict):
        for k, v in headers.items():
            name = clean_header_value(k)
            low = name.lower()
            if not name or low in _SKIP_HEADERS or low == "accept-encoding":
                continue
            val = clean_header_value(v)
            if val:
                hdr[name] = val
    hdr["Accept-Encoding"] = "identity"
    try:
        opener = _build_safe_opener(proxy)
        req = urllib.request.Request(s, headers=hdr)
        with opener.open(req, timeout=float(timeout or 10.0)) as resp:
            data = resp.read(int(max_bytes))
        return data.decode("utf-8", "replace")
    except Exception:
        return ""


def manifest_is_live(url, headers=None, proxy="", timeout=8.0):
    """经清单内容判断是否直播流：返回 True/False，无法判断返回 None。"""
    kind = media_kind(url)
    if not kind:
        kind = probe_media_kind(url, headers=headers, proxy=proxy, timeout=min(6.0, float(timeout or 6.0)))
    if not kind:
        return None
    text = fetch_manifest_text(url, headers=headers, proxy=proxy, timeout=timeout)
    if not text:
        return None
    low = text.lower()
    if kind == "hls":
        if "#extm3u" not in low[:4096]:
            return None
        # 主清单（多码率）：尝试取第一个变体再判断
        if "#ext-x-stream-inf" in low:
            nxt = ""
            lines = text.splitlines()
            for i, ln in enumerate(lines):
                if ln.strip().lower().startswith("#ext-x-stream-inf"):
                    for j in range(i + 1, min(i + 8, len(lines))):
                        cand = lines[j].strip()
                        if cand and not cand.startswith("#"):
                            nxt = urllib.parse.urljoin(url, cand)
                            break
                    if nxt:
                        break
            if not nxt:
                return None
            _vhdrs = _headers_for_target(url, nxt, headers)
            text = fetch_manifest_text(nxt, headers=_vhdrs, proxy=proxy, timeout=timeout)
            if not text:
                return None
            low = text.lower()
        return "#ext-x-endlist" not in low
    # DASH
    m = re.search(r"<mpd\b[^>]*>", text, re.I)
    if not m:
        return None
    tag = m.group(0).lower()
    if re.search(r"""type\s*=\s*["']dynamic["']""", tag):
        return True
    if re.search(r"""type\s*=\s*["']static["']""", tag):
        return False
    # 默认 type=static（MPD 标准默认值）
    return "type=" not in tag and "mediapresentationduration" not in tag and "availabilitystarttime" in tag


def engine_available(runtime_dir=None, engine_dir=None):
    """供诊断/调用方快速判断二引擎是否就位。"""
    return bool(find_nmre(runtime_dir=runtime_dir, engine_dir=engine_dir))


def remove_tree(path):
    """安全删除调用方自建的临时目录（容错，不抛异常）。"""
    try:
        if path and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
    except Exception:
        pass