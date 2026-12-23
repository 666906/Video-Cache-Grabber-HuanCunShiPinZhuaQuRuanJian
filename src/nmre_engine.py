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
    "range", "if-range", "upgrade", "proxy-connection", "te", "trailer",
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


def find_output_file(save_dir, save_name="", min_bytes=1):
    """在 save_dir 里找 N_m3u8DL-RE 的成品媒体文件（优先精确 save_name.mp4 → 最大媒体文件）。"""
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
            sz = os.path.getsize(p)
        except Exception:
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
        if _thr > 0 and not confirmed and large_confirm is not None:
            _cur = _dir_size(work_dirs)
            if _cur >= _thr:
                try:
                    _allow, _why = large_confirm(proc, _cur)
                except Exception:
                    _allow, _why = True, ""
                if _allow:
                    confirmed = True
                else:
                    declined = True
                    decline_err = str(_why or "用户取消下载")
                    _kill(proc)
                    break
        if _idle_limit > 0 and work_dirs:
            _now_m = time.monotonic()
            if (_now_m - _last_size_check) >= 0.5:
                _last_size_check = _now_m
                _cur_sz = _dir_size(work_dirs)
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
    cmd = build_command(
        exe, url, save_dir, save_name=save_name, headers=headers, proxy=proxy,
        ffmpeg_path=ffmpeg_path, live=live, max_sec=max_sec, tmp_dir=use_tmp,
        thread_count=thread_count, timeout=timeout, retry_count=retry_count,
        extra_args=extra_args, pre_args=pre_args)
    res = run_command(cmd, cancel_check=cancel_check, timeout=timeout_limit,
                      on_line=on_line, popen=popen, large_confirm=large_confirm,
                      confirm_threshold=confirm_threshold,
                      work_dirs=[save_dir, use_tmp], idle_timeout=idle_timeout)
    if res.get("idle_stopped"):
        fp = find_output_file(save_dir, save_name=save_name)
        if fp:
            return True, fp, ""
        return False, "", "N_m3u8DL-RE 长时间没有新数据（空闲超时）"
    if not res.get("ok"):
        return False, "", str(res.get("err") or "N_m3u8DL-RE 下载失败")
    fp = find_output_file(save_dir, save_name=save_name)
    if not fp:
        return False, "", "N_m3u8DL-RE 已退出但未找到输出文件"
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
        pxy = str(proxy or "").strip()
        if pxy.lower().startswith(("http://", "https://")):
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": pxy, "https": pxy}))
        else:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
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
            text = fetch_manifest_text(nxt, headers=headers, proxy=proxy, timeout=timeout)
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