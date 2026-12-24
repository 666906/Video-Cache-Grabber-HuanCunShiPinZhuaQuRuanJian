# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906
#  Email       : 1909572420@qq.com
# ============================================================
"""独立卸载程序核心逻辑（仅依赖 Python 标准库）。

职责：
  1. 只按本软件数据目录中的 CA 证书指纹，从 Windows 受信任根证书存储中精确删除证书；
  2. 单独确认后清理历史遗留的 mitmproxy 根证书，避免误删用户自己的其他根证书；
  3. 停止本软件目录下的主程序 / worker / ffmpeg / N_m3u8DL-RE 等进程，并尽量调用随包
     runtime 的 app_core.stop_capture() 把已接管的抖音与浏览器恢复为普通联网；
  4. 验证目标目录确为本软件目录后删除软件目录，可选清理 %LOCALAPPDATA% 下的配置数据；
  5. 永远不删除用户已保存的视频文件。

该模块被独立打包的「卸载软件.exe」与单元测试共用，不导入 app_core / PySide6。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time

APP_MARKER_NAMES = ("缓存视频抓取软件.exe", "Video-Cache-Grabber.exe")
APP_MARKER_PATHS = (os.path.join("runtime", "engine", "app_core.py"),)
DATA_DIR_NAME = "DouyinVideoHelper"
CERT_REL_PATHS = (
    os.path.join("mitmproxy", "mitmproxy-ca-cert.cer"),
    os.path.join("mitmproxy", "mitmproxy-ca-cert.pem"),
)
# 数据目录“强标记”：必须真实存在本软件产生的数据才允许清理，绝不只凭目录名或 --data-dir。
CONFIG_MARKER_KEYS = {
    "language", "save_dir", "link_dir", "port", "proxy_mode", "upstream_proxy",
    "video_quality", "auto_save", "capture_ports", "ui_language", "first_run",
    "notify", "proxy_port", "auto_start", "download_dir", "theme",
}
CAPTURE_MARKER_NAMES = (
    "schedules.json", "link_queue.json", "queue.json", "watch_state.json",
    "task_store.db", "resource_filter.json", "download_history.jsonl",
    "browser_commands.jsonl", "task_events.jsonl", "browser_cookies.json",
)
DATA_MARKER_FILES = (
    ".vcg_data_marker", "vcg_data_marker.json", "vcg_install.json",
    "schedules.json", "link_queue.json", "queue.json",
)
DATA_TOP_WHITELIST = {
    "config.json", "mitmproxy", "capture", "logs", "proxy_backup.json",
    "schedules.json", "link_queue.json", "queue.json", "watch_state.json",
    "accounts.json", "account.json", "presets.json", "preset.json",
    "cookies.json", "browser_cookies.json", "history.json", "history.jsonl",
    "download_history.jsonl", "smoke_result.txt", "tasks.json",
    "task_store.db", "task_store.db-wal", "task_store.db-shm",
    "resource_filter.json", "browser_commands.jsonl", "browser_commands_state.json",
    "task_events.jsonl", ".vcg_data_marker", "vcg_data_marker.json", "vcg_install.json",
}
LEGACY_SUBJECT = "mitmproxy"
CREATE_NO_WINDOW = 0x08000000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
SYNCHRONIZE = 0x00100000

_ROOT_CERT_REG = r"Software\Microsoft\SystemCertificates\Root\Certificates"


# ======================================================================
# 路径与基础工具
# ======================================================================
def local_appdata(env=None):
    env = os.environ if env is None else env
    return env.get("LOCALAPPDATA") or os.path.join(
        env.get("USERPROFILE") or os.path.expanduser("~"), "AppData", "Local")


def default_data_dir(env=None):
    """返回默认数据目录候选；DY_DATA_DIR 只是候选路径，是否可清理必须再经强标记校验。"""
    env = os.environ if env is None else env
    raw = env.get("DY_DATA_DIR") or os.path.join(local_appdata(env), DATA_DIR_NAME)
    return os.path.abspath(raw)


def installed_app_dir(executable=None):
    exe = executable or sys.executable
    if os.path.basename(os.path.normpath(exe)).lower() in ("python.exe", "pythonw.exe"):
        return os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(os.path.abspath(exe))


def _norm_path(path):
    p = os.path.abspath(path)
    try:
        p = os.path.realpath(p)
    except Exception:
        pass
    return p


def is_path_under(path, root):
    """path 是否等于 root 或位于 root 目录下（Windows 大小写不敏感）。"""
    try:
        p = _norm_path(path)
        r = _norm_path(root)
        if os.name == "nt":
            p, r = p.casefold(), r.casefold()
        return p == r or p.startswith(r.rstrip("\\/") + os.sep)
    except Exception:
        return False


def _has_symlink_component(path):
    """原始路径中任意已存在的目录分量是符号链接/目录联接时返回 True。"""
    try:
        raw = os.path.abspath(os.fspath(path))
    except Exception:
        return True
    drive, tail = os.path.splitdrive(raw)
    cur = drive + os.sep if drive else os.sep
    parts = [x for x in tail.replace("\\", os.sep).replace("/", os.sep).split(os.sep) if x]
    for part in parts:
        cur = os.path.join(cur, part)
        try:
            if not os.path.lexists(cur):
                break
            if os.path.islink(cur):
                return True
            isjunction = getattr(os.path, "isjunction", None)
            if callable(isjunction) and isjunction(cur):
                return True
        except Exception:
            return True
    return False


def _protected_system_dirs():
    out = set()
    cands = [
        os.path.expanduser("~"),
        tempfile.gettempdir(),
        sys.prefix,
        getattr(sys, "base_prefix", ""),
        local_appdata(),
        os.environ.get("USERPROFILE") or "",
        os.environ.get("SystemRoot") or os.environ.get("WINDIR") or "",
        os.environ.get("ProgramFiles") or "",
        os.environ.get("ProgramFiles(x86)") or "",
        os.environ.get("ProgramData") or "",
    ]
    if os.name != "nt":
        cands += ["/", "/home", "/Users", "/tmp", "/var", "/usr", "/etc", "/opt", "/root", "/bin", "/sbin"]
    else:
        cands += ["C:\\Users", "C:\\Windows", "C:\\Program Files", "C:\\Program Files (x86)", "C:\\ProgramData"]
    for c in cands:
        if not c:
            continue
        try:
            out.add(os.path.normcase(_norm_path(c)))
        except Exception:
            continue
    return out


def _safe_abs_dir(path):
    """拒绝空路径、根目录、过短路径、符号链接父目录与系统关键目录。"""
    if not isinstance(path, (str, os.PathLike)):
        return ""
    try:
        raw = os.fspath(path)
    except Exception:
        return ""
    if not str(raw).strip():
        return ""
    if _has_symlink_component(raw):
        return ""
    try:
        p = _norm_path(raw)
    except Exception:
        return ""
    stripped = p.rstrip("\\/")
    if not stripped:
        return ""
    if os.path.dirname(stripped) == stripped:
        return ""
    drive, tail = os.path.splitdrive(stripped)
    if drive and not tail.strip("\\/"):
        return ""
    if len(stripped) < 4:
        return ""
    try:
        if os.path.normcase(p) in _protected_system_dirs():
            return ""
    except Exception:
        return ""
    return p


def is_app_dir(path):
    """确认目标目录确实是本软件的便携目录，避免误删无关文件夹。"""
    try:
        p = _safe_abs_dir(path)
        if not p or not os.path.isdir(p):
            return False
        for name in APP_MARKER_NAMES:
            if os.path.isfile(os.path.join(p, name)):
                return True
        for rel in APP_MARKER_PATHS:
            if os.path.isfile(os.path.join(p, rel)):
                return True
        return False
    except Exception:
        return False


def _read_json_limited(path, limit=1024 * 1024):
    try:
        if not os.path.isfile(path):
            return None
        if os.path.getsize(path) > limit:
            return None
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _has_strong_data_marker(data_dir):
    """目录内必须存在本软件真实产生过的数据标记（证书/配置/计划/队列/任务库/安装标记）。"""
    d = _safe_abs_dir(data_dir)
    if not d or not os.path.isdir(d):
        return False
    # 1) mitmproxy 证书
    for rel in CERT_REL_PATHS:
        try:
            if os.path.isfile(os.path.join(d, rel)):
                return True
        except Exception:
            pass
    # 2) config.json：必须是含本软件字段的 JSON 对象
    cfg = _read_json_limited(os.path.join(d, "config.json"))
    if isinstance(cfg, dict) and any(k in cfg for k in CONFIG_MARKER_KEYS):
        return True
    # 3) schedules / queue / watch_state 等 JSON 文件
    for name in ("schedules.json", "link_queue.json", "queue.json", "watch_state.json"):
        obj = _read_json_limited(os.path.join(d, name))
        if isinstance(obj, list):
            return True
        if isinstance(obj, dict):
            if name == "watch_state.json":
                return True
            if any(k in obj for k in ("schedules", "items", "queue", "entries", "version")):
                return True
    # 4) capture 子目录中的任务/筛选/历史数据
    cap = os.path.join(d, "capture")
    if os.path.isdir(cap):
        for name in CAPTURE_MARKER_NAMES:
            try:
                if os.path.isfile(os.path.join(cap, name)) and os.path.getsize(os.path.join(cap, name)) >= 0:
                    return True
            except Exception:
                pass
    # 5) 明确的安装/数据标记文件
    for name in DATA_MARKER_FILES:
        p = os.path.join(d, name)
        try:
            if not os.path.isfile(p):
                continue
            if os.path.splitext(name)[1].lower() == ".json":
                obj = _read_json_limited(p)
                if not isinstance(obj, dict):
                    continue
                blob = json.dumps(obj, ensure_ascii=False).lower()
            else:
                with open(p, "r", encoding="utf-8", errors="replace") as f:
                    blob = f.read(4096).lower()
            if "douyinvideohelper" in blob or "video-cache-grabber" in blob or "缓存视频抓取软件" in blob:
                return True
        except Exception:
            continue
    return False


def unknown_data_entries(data_dir):
    """返回数据目录顶层不在白名单内的条目（用于发现未知文件时保留整个目录并告警）。"""
    d = _safe_abs_dir(data_dir)
    if not d or not os.path.isdir(d):
        return []
    out = []
    try:
        names = os.listdir(d)
    except Exception:
        return ["<目录无法读取>"]
    for name in names:
        low = str(name).casefold()
        if low in DATA_TOP_WHITELIST:
            continue
        if low.startswith(".tmp") or ".tmp-" in low or low.endswith(".tmp"):
            continue
        if low.startswith("vcg_"):
            continue
        out.append(str(name))
    return sorted(out)


def is_safe_data_dir(path, allow_custom=None):
    """数据目录安全校验。

    必须同时满足：
      1. 路径本身安全（非根/非系统目录/无符号链接父目录）；
      2. 目录内存在本软件强数据标记（不看目录名，不只看是否存在）；
      3. 位于默认数据根，或属于用户显式确认/配置过的自定义根（allow_custom / DY_DATA_DIR）。
    """
    p = _safe_abs_dir(path)
    if not p or not os.path.isdir(p):
        return False
    if not _has_strong_data_marker(p):
        return False
    try:
        default_root = _norm_path(os.path.join(local_appdata(), DATA_DIR_NAME))
    except Exception:
        default_root = ""
    if default_root and os.path.normcase(p) == os.path.normcase(default_root):
        return True
    if allow_custom is None:
        env_val = os.environ.get("DY_DATA_DIR")
        env_norm = _norm_path(env_val) if env_val and str(env_val).strip() else ""
        allow_custom = bool(env_norm and os.path.normcase(env_norm) == os.path.normcase(p))
    return bool(allow_custom)


def cert_candidates(data_dir):
    d = _safe_abs_dir(data_dir)
    if not d:
        return []
    return [os.path.join(d, rel) for rel in CERT_REL_PATHS]


def find_ca_cert(data_dir):
    for p in cert_candidates(data_dir):
        if os.path.isfile(p):
            return p
    return ""


# ======================================================================
# CA 证书指纹（与 app_core.cert_thumbprint 保持完全一致的算法）
# ======================================================================
def cert_der_bytes(cer_path):
    with open(cer_path, "rb") as f:
        raw = f.read()
    if b"BEGIN CERTIFICATE" in raw:
        txt = raw.decode("ascii", "ignore")
        blocks = re.findall(r"-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----", txt, re.S)
        if not blocks:
            raise ValueError("no PEM block")
        raw = base64.b64decode("".join(blocks[0].split()))
    if not raw:
        raise ValueError("empty certificate")
    return raw


def cert_thumbprint(cer_path):
    return hashlib.sha1(cert_der_bytes(cer_path)).hexdigest().upper()


def read_current_thumbprint(data_dir):
    """读取本软件当前 CA 证书的 SHA1 指纹；证书不存在或损坏返回空串。"""
    for p in cert_candidates(data_dir):
        if not os.path.isfile(p):
            continue
        try:
            return cert_thumbprint(p)
        except Exception:
            continue
    return ""


def _valid_thumb(thumb):
    s = str(thumb or "").strip().replace(" ", "").upper()
    return s if re.fullmatch(r"[0-9A-F]{40}", s) else ""


# ======================================================================
# Windows 根证书存储枚举 / 精确删除
# ======================================================================
_CRYPT32_CACHE = {}


def _crypt32():
    if os.name != "nt":
        raise OSError("Windows only")
    if _CRYPT32_CACHE:
        return _CRYPT32_CACHE["api"], _CRYPT32_CACHE["types"]
    import ctypes
    from ctypes import wintypes as wt

    class CERT_CONTEXT(ctypes.Structure):
        _fields_ = [
            ("dwCertEncodingType", wt.DWORD),
            ("pbCertEncoded", ctypes.c_void_p),
            ("cbCertEncoded", wt.DWORD),
            ("pCertInfo", ctypes.c_void_p),
            ("hCertStore", ctypes.c_void_p),
        ]

    class CRYPT_HASH_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wt.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    api = ctypes.WinDLL("crypt32", use_last_error=True)
    api.CertOpenStore.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.LPCWSTR]
    api.CertOpenStore.restype = ctypes.c_void_p
    api.CertCloseStore.argtypes = [ctypes.c_void_p, wt.DWORD]
    api.CertCloseStore.restype = wt.BOOL
    api.CertEnumCertificatesInStore.argtypes = [ctypes.c_void_p, ctypes.POINTER(CERT_CONTEXT)]
    api.CertEnumCertificatesInStore.restype = ctypes.POINTER(CERT_CONTEXT)
    api.CertGetNameStringW.argtypes = [ctypes.POINTER(CERT_CONTEXT), wt.DWORD, wt.DWORD,
                                       ctypes.c_void_p, wt.LPWSTR, wt.DWORD]
    api.CertGetNameStringW.restype = wt.DWORD
    api.CertFindCertificateInStore.argtypes = [ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.DWORD,
                                               ctypes.c_void_p, ctypes.c_void_p]
    api.CertFindCertificateInStore.restype = ctypes.POINTER(CERT_CONTEXT)
    api.CertDeleteCertificateFromStore.argtypes = [ctypes.POINTER(CERT_CONTEXT)]
    api.CertDeleteCertificateFromStore.restype = wt.BOOL
    api.CertFreeCertificateContext.argtypes = [ctypes.POINTER(CERT_CONTEXT)]
    api.CertFreeCertificateContext.restype = wt.BOOL
    _CRYPT32_CACHE.update({"api": api, "types": (CERT_CONTEXT, CRYPT_HASH_BLOB, wt)})
    return api, (CERT_CONTEXT, CRYPT_HASH_BLOB, wt)


def _open_root_store(api, wt, store):
    flags = 0x00010000 if store == "user" else 0x00020000
    # CERT_STORE_PROV_SYSTEM_W == (LPCSTR) 10
    h = api.CertOpenStore(10, 0, None, flags, "ROOT")
    if not h:
        err = ctypes_get_last_error()
        raise OSError(f"CertOpenStore({store}) failed: {err}")
    return h


def ctypes_get_last_error():
    try:
        import ctypes
        return ctypes.get_last_error()
    except Exception:
        return 0


def _cert_name(api, wt, ctx_ptr, issuer=False):
    flags = 1 if issuer else 0
    n = api.CertGetNameStringW(ctx_ptr, 4, flags, None, None, 0)  # CERT_NAME_SIMPLE_DISPLAY_TYPE
    if not n:
        return ""
    buf = ctypes_unicode_buffer(n)
    api.CertGetNameStringW(ctx_ptr, 4, flags, None, buf, n)
    return buf.value


def ctypes_unicode_buffer(n):
    import ctypes
    return ctypes.create_unicode_buffer(n)


def enum_root_certificates(store="user"):
    """枚举指定根证书存储，返回 [{thumbprint, subject, issuer}]（Windows only）。"""
    if os.name != "nt":
        return []
    import ctypes
    api, types = _crypt32()
    CERT_CONTEXT, _, wt = types
    out = []
    h = _open_root_store(api, wt, store)
    try:
        p = api.CertEnumCertificatesInStore(h, None)
        while p:
            ctx = p.contents
            if ctx.pbCertEncoded and ctx.cbCertEncoded:
                der = ctypes.string_at(ctx.pbCertEncoded, ctx.cbCertEncoded)
                out.append({
                    "thumbprint": hashlib.sha1(der).hexdigest().upper(),
                    "subject": _cert_name(api, wt, p, issuer=False),
                    "issuer": _cert_name(api, wt, p, issuer=True),
                })
            # 传入上一个 context 时 CertEnumCertificatesInStore 会释放它
            p = api.CertEnumCertificatesInStore(h, p)
    finally:
        api.CertCloseStore(h, 0)
    return out


def _cert_reg_installed(store, thumb):
    if os.name != "nt":
        return False
    thumb = _valid_thumb(thumb)
    if not thumb:
        return False
    try:
        import winreg
        hive = winreg.HKEY_CURRENT_USER if store == "user" else winreg.HKEY_LOCAL_MACHINE
        with winreg.OpenKey(hive, _ROOT_CERT_REG + "\\" + thumb):
            return True
    except Exception:
        return False


def is_cert_installed_anywhere(thumb):
    return _cert_reg_installed("user", thumb) or _cert_reg_installed("machine", thumb)


_CERT_DIALOG_TITLES = (
    "根证书存储", "Root Certificate Store",
    "安全警告", "Security Warning",
)


def _cert_dialog_title_ok(title):
    t = str(title or "").strip()
    if not t:
        return False
    for x in _CERT_DIALOG_TITLES:
        if x.casefold() in t.casefold():
            return True
    return False


def _click_cert_dialogs_for_pid(pid, clicked):
    """自动确认指定进程的 Windows 根证书存储确认框（只点“是/确定”，绝不点“否”）。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes as wt

        u = ctypes.WinDLL("user32", use_last_error=True)
        EP = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        u.EnumWindows.argtypes = [EP, wt.LPARAM]
        u.EnumChildWindows.argtypes = [wt.HWND, EP, wt.LPARAM]
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]

        def text(h):
            b = ctypes.create_unicode_buffer(512)
            u.GetWindowTextW(h, b, 512)
            return b.value

        def cls(h):
            b = ctypes.create_unicode_buffer(128)
            u.GetClassNameW(h, b, 128)
            return b.value

        def each_top(h, _l):
            p = wt.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(p))
            if p.value != int(pid) or cls(h) != "#32770":
                return True
            title = text(h)
            if not _cert_dialog_title_ok(title):
                return True

            def each_child(c, _l2):
                if cls(c) == "Button":
                    t = text(c).replace("&", "").strip()
                    tl = t.lower()
                    if (t.startswith("是") or tl.startswith("yes")
                            or t.startswith("确定") or tl.startswith("ok")):
                        key = (int(c), t, title)
                        if key not in clicked:
                            clicked.add(key)
                            u.PostMessageW(c, 0x00F5, 0, 0)  # BM_CLICK
                return True

            u.EnumChildWindows(h, EP(each_child), 0)
            return True

        u.EnumWindows(EP(each_top), 0)
    except Exception:
        pass


def _watch_cert_dialogs(stop_event, pids=None):
    clicked = set()
    pid_list = list(pids or [os.getpid()])
    while not stop_event.is_set():
        for pid in pid_list:
            _click_cert_dialogs_for_pid(pid, clicked)
        stop_event.wait(0.05)


def _start_dialog_watcher(stop_event, pids=None):
    if os.name != "nt":
        return None
    try:
        t = threading.Thread(target=_watch_cert_dialogs, args=(stop_event, pids), daemon=True)
        t.start()
        return t
    except Exception:
        return None


def _certutil_path():
    p = shutil.which("certutil.exe")
    if p:
        return p
    cand = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "certutil.exe")
    return cand if os.path.isfile(cand) else ""


def _certutil_delete(store, thumb, timeout=15.0):
    certutil = _certutil_path()
    if not certutil:
        return False, "找不到 certutil.exe"
    args = [certutil]
    if store == "user":
        args.append("-user")
    args += ["-delstore", "Root", thumb]
    try:
        p = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except Exception as e:
        return False, f"certutil 执行失败：{e}"
    stop = threading.Event()
    watcher = _start_dialog_watcher(stop, [p.pid, os.getpid()])
    out = err = b""
    timed_out = False
    t0 = time.time()
    try:
        while p.poll() is None:
            if time.time() - t0 > timeout:
                timed_out = True
                try:
                    p.kill()
                except Exception:
                    pass
                break
            time.sleep(0.05)
        try:
            out, err = p.communicate(timeout=3)
        except Exception:
            out, err = b"", b""
    finally:
        stop.set()
        if watcher is not None:
            try:
                watcher.join(timeout=1.0)
            except Exception:
                pass
    if timed_out:
        return False, "等待证书删除确认超时"
    if p.returncode == 0:
        return True, ""
    out = (out or b"") + b"\n" + (err or b"")
    text = out.decode("mbcs" if os.name == "nt" else "utf-8", "replace").strip()
    return False, f"certutil 退出码 {p.returncode}：{text[:200]}"


def _crypt32_delete(store, thumb):
    if os.name != "nt":
        return False, "Windows only"
    import ctypes
    api, types = _crypt32()
    CERT_CONTEXT, CRYPT_HASH_BLOB, wt = types
    raw = bytes.fromhex(thumb)
    arr = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    blob = CRYPT_HASH_BLOB(cbData=len(raw), pbData=ctypes.cast(arr, ctypes.POINTER(ctypes.c_ubyte)))
    h = _open_root_store(api, wt, store)
    try:
        p = api.CertFindCertificateInStore(
            h, 0x00010001, 0, 0x00010000, ctypes.cast(ctypes.byref(blob), ctypes.c_void_p), None)
        if not p:
            return False, "未在证书存储中找到该指纹"
        # Windows 删除用户根证书时会弹出“根证书存储”确认框；用后台线程自动点“是”。
        # 注意：CertDeleteCertificateFromStore 无论成功失败都会释放 p，不能再 Free。
        stop = threading.Event()
        watcher = _start_dialog_watcher(stop, [os.getpid()])
        try:
            ok = api.CertDeleteCertificateFromStore(p)
            err = 0 if ok else ctypes_get_last_error()
        finally:
            stop.set()
            if watcher is not None:
                try:
                    watcher.join(timeout=1.0)
                except Exception:
                    pass
        if ok:
            return True, ""
        return False, f"CertDeleteCertificateFromStore 失败：{err}"
    finally:
        api.CertCloseStore(h, 0)


def _delete_cert_in_store(store, thumb):
    """先试 Crypt32 精确删除，失败再回退 certutil；最后以注册表校验为准。"""
    thumb = _valid_thumb(thumb)
    if not thumb:
        return False, "证书指纹格式不正确"
    if os.name != "nt":
        return False, "仅支持 Windows 证书存储"
    if not _cert_reg_installed(store, thumb):
        return True, "absent"
    errors = []
    try:
        ok, msg = _crypt32_delete(store, thumb)
        if ok and not _cert_reg_installed(store, thumb):
            return True, "crypt32"
        if not ok:
            errors.append(msg)
    except Exception as e:
        errors.append(f"Crypt32 异常：{e}")
    ok, msg = _certutil_delete(store, thumb)
    if ok and not _cert_reg_installed(store, thumb):
        return True, "certutil"
    if not ok:
        errors.append(msg)
    if _cert_reg_installed(store, thumb):
        errors.append("删除后证书仍在存储中")
    return False, "；".join(x for x in errors if x) or "删除失败"


def remove_certificates(thumbprints, stores=("user", "machine"), dry_run=False):
    """按精确 SHA1 指纹删除根证书；不按主题批量删除任意证书。

    返回 {"removed":[{"thumbprint","store","method"}], "absent":[...], "failed":[...]}。
    """
    removed, absent, failed = [], [], []
    seen = set()
    for raw in thumbprints or ():
        thumb = _valid_thumb(raw)
        if not thumb or thumb in seen:
            continue
        seen.add(thumb)
        for store in stores:
            installed = _cert_reg_installed(store, thumb)
            if dry_run:
                if installed:
                    removed.append({"thumbprint": thumb, "store": store, "method": "dry-run"})
                else:
                    absent.append({"thumbprint": thumb, "store": store})
                continue
            if not installed:
                absent.append({"thumbprint": thumb, "store": store})
                continue
            ok, msg = _delete_cert_in_store(store, thumb)
            if ok:
                removed.append({"thumbprint": thumb, "store": store,
                                "method": msg if msg != "absent" else "already-absent"})
            else:
                failed.append({"thumbprint": thumb, "store": store, "error": msg})
    return {"removed": removed, "absent": absent, "failed": failed}


def _legacy_match(subject, issuer):
    """宽松匹配 mitmproxy 自签根证书的显示名（Windows 简单显示名通常为 mitmproxy）。"""
    s = str(subject or "").strip().casefold()
    i = str(issuer or "").strip().casefold()
    return "mitmproxy" in s and "mitmproxy" in i


def find_legacy_mitmproxy_certs(exclude=(), enumerator=None):
    """查找历史遗留的 mitmproxy 根证书（默认排除当前证书指纹）。"""
    enum_fn = enumerator or enum_root_certificates
    ex = {_valid_thumb(x) for x in (exclude or ())}
    ex.discard("")
    out = []
    for store in ("user", "machine"):
        try:
            certs = enum_fn(store) or []
        except Exception:
            continue
        for c in certs:
            thumb = _valid_thumb(c.get("thumbprint"))
            if not thumb or thumb in ex:
                continue
            if not _legacy_match(c.get("subject"), c.get("issuer")):
                continue
            out.append({
                "thumbprint": thumb,
                "store": store,
                "subject": str(c.get("subject") or ""),
                "issuer": str(c.get("issuer") or ""),
            })
    return out


def detect_legacy_certificates(data_dir, enumerator=None):
    """返回 (当前证书指纹, 历史 mitmproxy 根证书列表)。"""
    thumb = read_current_thumbprint(data_dir)
    legacy = find_legacy_mitmproxy_certs(exclude=(thumb,) if thumb else (), enumerator=enumerator)
    return thumb, legacy


# ======================================================================
# 停止进程与恢复普通联网
# ======================================================================
def _restore_script():
    return (
        "import json, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "try:\n"
        "    import app_core as c\n"
        "except Exception as e:\n"
        "    print(json.dumps({'ok': False, 'msg': 'import app_core failed: %r' % (e,)}))\n"
        "    raise SystemExit(0)\n"
        "try:\n"
        "    c.begin_shutdown()\n"
        "except Exception:\n"
        "    pass\n"
        "try:\n"
        "    cfg = c.load_config()\n"
        "except Exception:\n"
        "    cfg = {}\n"
        "ok, msg = False, ''\n"
        "try:\n"
        "    ok, msg = c.stop_capture(cfg)\n"
        "except Exception as e:\n"
        "    msg = repr(e)\n"
        "try:\n"
        "    c.cleanup_tracked_processes(kinds=('transient', 'download'))\n"
        "except Exception:\n"
        "    pass\n"
        "try:\n"
        "    c.cleanup_background_processes(cfg)\n"
        "except Exception:\n"
        "    pass\n"
        "print(json.dumps({'ok': bool(ok), 'msg': str(msg)}, ensure_ascii=False))\n"
    )


def parse_restore_output(stdout):
    lines = [x.strip() for x in str(stdout or "").splitlines() if x.strip()]
    for line in reversed(lines):
        try:
            obj = json.loads(line)
            if isinstance(obj, dict) and "ok" in obj:
                return bool(obj.get("ok")), str(obj.get("msg") or "")
        except Exception:
            continue
    return False, "无法解析恢复结果"


def _find_engine(app_dir):
    runtime_candidates = [
        os.path.join(app_dir, "runtime"),
        os.path.join(app_dir, "pyenv"),
    ]
    for runtime in runtime_candidates:
        py = os.path.join(runtime, "python.exe")
        if not os.path.isfile(py):
            py = os.path.join(runtime, "Scripts", "python.exe")
        if not os.path.isfile(py):
            continue
        for engine in (os.path.join(runtime, "engine"), runtime, app_dir):
            if os.path.isfile(os.path.join(engine, "app_core.py")):
                return py, engine
    return "", ""


def restore_network_via_engine(app_dir, data_dir, timeout=25.0):
    """尝试调用随包 runtime 停止自动保存并恢复抖音/浏览器普通联网（尽力而为）。"""
    py, engine = _find_engine(app_dir)
    if not py or not engine:
        return {"ok": None, "skipped": True, "message": "未找到便携 runtime，跳过自动恢复联网"}
    env = os.environ.copy()
    env["DY_DATA_DIR"] = os.path.abspath(data_dir)
    # 清理 Python 注入类环境变量；配合 -I 隔离模式防止 cwd/用户 site/PYTHONPATH 劫持。
    for _k in list(env.keys()):
        if str(_k).upper().startswith("PYTHON"):
            env.pop(_k, None)
    try:
        env["DY_TOOL_DIR"] = os.path.abspath(app_dir)
        runtime_dir = os.path.dirname(py)
        if runtime_dir:
            env["DY_RUNTIME_DIR"] = runtime_dir
    except Exception:
        pass
    try:
        # enhanced11（P2-3 缓解）：以隔离模式、无 __pycache__ 写入、临时目录为 cwd 运行，
        # 避免从 app_dir 自动加载 sitecustomize / 当前目录模块；脚本通过 sys.argv[1]
        # 显式加入 engine 目录（保留原有 stop_capture 恢复联网功能）。
        cp = subprocess.run(
            [py, "-I", "-B", "-c", _restore_script(), engine],
            cwd=tempfile.gettempdir(),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "skipped": False, "message": "停止保存服务并恢复联网超时"}
    except Exception as e:
        return {"ok": False, "skipped": False, "message": f"无法调用便携 runtime：{e}"}
    out = (cp.stdout or b"").decode("utf-8", "replace")
    err = (cp.stderr or b"").decode("utf-8", "replace")
    ok, msg = parse_restore_output(out)
    if not ok and not msg:
        msg = (err or f"退出码 {cp.returncode}").strip()
    return {"ok": ok, "skipped": False, "message": msg}


if os.name == "nt":
    import ctypes
    from ctypes import wintypes as _wt

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", _wt.DWORD),
            ("cntUsage", _wt.DWORD),
            ("th32ProcessID", _wt.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", _wt.DWORD),
            ("cntThreads", _wt.DWORD),
            ("th32ParentProcessID", _wt.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", _wt.DWORD),
            ("szExeFile", _wt.WCHAR * 260),
        ]


def _win_list_processes():
    if os.name != "nt":
        return []
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.argtypes = [_wt.DWORD, _wt.DWORD]
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
    k32.Process32FirstW.restype = _wt.BOOL
    k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
    k32.Process32NextW.restype = _wt.BOOL
    k32.OpenProcess.argtypes = [_wt.DWORD, _wt.BOOL, _wt.DWORD]
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, _wt.DWORD, _wt.LPWSTR, ctypes.POINTER(_wt.DWORD)]
    k32.QueryFullProcessImageNameW.restype = _wt.BOOL
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.restype = _wt.BOOL
    snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return []
    out = []
    try:
        pe = _PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(pe)
        ok = k32.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            pid = int(pe.th32ProcessID)
            if pid and pid != os.getpid():
                h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if h:
                    try:
                        buf = ctypes.create_unicode_buffer(32768)
                        size = _wt.DWORD(len(buf))
                        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                            out.append((pid, buf.value))
                    finally:
                        k32.CloseHandle(h)
            pe.dwSize = ctypes.sizeof(pe)
            ok = k32.Process32NextW(snap, ctypes.byref(pe))
    finally:
        k32.CloseHandle(snap)
    return out


def find_processes_under(root_dir, processes=None):
    """返回可执行文件路径位于 root_dir 下的进程 [(pid, path)]。"""
    if os.name != "nt":
        return []
    procs = _win_list_processes() if processes is None else list(processes)
    return [(pid, path) for pid, path in procs
            if pid != os.getpid() and path and is_path_under(path, root_dir)]


def _terminate_pid(pid):
    if os.name != "nt":
        return False
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [_wt.DWORD, _wt.BOOL, _wt.DWORD]
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.TerminateProcess.argtypes = [ctypes.c_void_p, _wt.UINT]
    k32.TerminateProcess.restype = _wt.BOOL
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.restype = _wt.BOOL
    h = k32.OpenProcess(PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, int(pid))
    if not h:
        return False
    try:
        ok = bool(k32.TerminateProcess(h, 1))
        try:
            k32.WaitForSingleObject(h, 1500)
        except Exception:
            pass
        return ok
    finally:
        k32.CloseHandle(h)


def wait_pid_exit(pid, timeout=8.0):
    if not pid or os.name != "nt":
        return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [_wt.DWORD, _wt.BOOL, _wt.DWORD]
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, _wt.DWORD]
    k32.WaitForSingleObject.restype = _wt.DWORD
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.restype = _wt.BOOL
    try:
        hn = int(pid)
    except Exception:
        return True
    h = k32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, hn)
    if not h:
        return True
    try:
        rc = k32.WaitForSingleObject(h, max(0, int(timeout * 1000)))
        return rc == 0
    finally:
        k32.CloseHandle(h)


def terminate_app_processes(app_dir, exclude_pids=(), rounds=4, delay=0.35):
    """结束软件目录下的所有进程；返回 (已结束 PID 列表, 仍残留 PID 列表)。"""
    exclude = {int(x) for x in exclude_pids if x}
    killed = []
    if os.name != "nt":
        return killed, []
    for _ in range(max(1, int(rounds))):
        procs = [(pid, path) for pid, path in find_processes_under(app_dir) if pid not in exclude]
        if not procs:
            return killed, []
        for pid, _path in procs:
            if _terminate_pid(pid):
                if pid not in killed:
                    killed.append(pid)
        time.sleep(max(0.0, float(delay)))
    remaining = [pid for pid, _path in find_processes_under(app_dir) if pid not in exclude]
    return killed, remaining


# ======================================================================
# 删除目录与自清理
# ======================================================================
def _make_writable_tree(path):
    for base, dirs, files in os.walk(path):
        for name in dirs + files:
            p = os.path.join(base, name)
            try:
                if os.name == "nt":
                    os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
                else:
                    # 目录必须有执行/进入权限，否则 rmtree 会报 Permission denied
                    os.chmod(p, 0o700 if os.path.isdir(p) else 0o600)
            except Exception:
                pass


def _self_paths_for_protection():
    out = []
    for cand in (sys.executable, globals().get("__file__", ""), sys.argv[0] if sys.argv else ""):
        if not cand:
            continue
        try:
            c = os.fspath(cand)
            if c and not c.startswith("-"):
                out.append(os.path.abspath(c))
        except Exception:
            pass
    return out


def remove_directory(path, retries=10, delay=0.4, protected_paths=None):
    """删除目录，Windows 文件短暂占用时重试；返回 (ok, error)。

    protected_paths 用于保护调用前的工作目录（例如卸载器已 chdir 到 TEMP 后仍需保护启动时 cwd）。
    """
    p = _safe_abs_dir(path)
    if not p:
        return False, "拒绝删除不安全的目录"
    if os.path.isdir(os.path.join(p, ".git")):
        return False, "拒绝删除 Git 仓库目录"
    try:
        if is_path_under(os.getcwd(), p):
            return False, "拒绝删除当前工作目录所在目录"
    except Exception:
        pass
    for prot in (protected_paths or ()):
        try:
            if prot and is_path_under(prot, p):
                return False, "拒绝删除启动时工作目录或其父目录"
        except Exception:
            continue
    # 拒绝删除卸载器自身/正在运行的 Python 所在目录及其祖先目录
    for self_path in _self_paths_for_protection():
        try:
            if self_path and is_path_under(self_path, p):
                return False, "拒绝删除卸载程序自身所在目录"
        except Exception:
            continue
    if not os.path.exists(p):
        return True, ""
    last = ""
    for i in range(max(1, int(retries))):
        try:
            _make_writable_tree(p)
            shutil.rmtree(p)
            if not os.path.exists(p):
                return True, ""
        except Exception as e:
            last = str(e)
        if not os.path.exists(p):
            return True, ""
        if i + 1 < retries:
            time.sleep(max(0.0, float(delay)))
    return False, last or "目录仍被占用"


def schedule_self_cleanup(temp_dir):
    """退出后由短命令延迟删除临时目录（仅允许删除带 vcg_uninstall_ 前缀的目录）。"""
    if os.name != "nt" or not temp_dir:
        return False
    p = _safe_abs_dir(temp_dir)
    if not p or not os.path.basename(p).startswith("vcg_uninstall_"):
        return False
    try:
        if not is_path_under(p, tempfile.gettempdir()):
            return False
        # 用临时 .cmd 延迟删除：timeout 在无控制台时可能失败，ping 更稳；脚本放 TEMP 根目录避免占用待删目录
        fd, bat = tempfile.mkstemp(prefix="vcg_uninstall_cleanup_", suffix=".cmd")
        os.close(fd)
        with open(bat, "w", encoding="mbcs", errors="replace") as f:
            f.write("@echo off\r\n")
            f.write("ping -n 3 127.0.0.1 >nul\r\n")
            f.write('rmdir /s /q "%s"\r\n' % p.replace("%", "%%"))
            f.write('del /f /q "%~f0" >nul 2>nul\r\n')
        subprocess.Popen(
            ["cmd.exe", "/d", "/c", bat],
            cwd=tempfile.gettempdir(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
        return True
    except Exception:
        return False


# ======================================================================
# 卸载主流程
# ======================================================================
def _configured_save_dirs(config_dir):
    """读取 config_dir/config.json 中全部配置的保存/链接下载目录（不按位于数据目录内过滤）。

    P1-01：保存目录可能在软件目录内、数据目录内或两者之外；必须先完整收集，才能在做
    任何删除动作前判断是否存在包含关系，避免递归删除软件目录/数据目录时静默删除视频。
    相对路径按所在配置目录解析。
    """
    if not config_dir:
        return []
    cfg_path = os.path.join(str(config_dir), "config.json")
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        return []
    if not isinstance(cfg, dict):
        return []
    out = []
    seen = set()
    for key in ("save_dir", "link_dir"):
        raw = cfg.get(key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        raw = os.path.expandvars(os.path.expanduser(raw.strip()))
        if not os.path.isabs(raw):
            raw = os.path.join(str(config_dir), raw)
        try:
            p = os.path.abspath(raw)
            marker = (key, os.path.normcase(p))
            if marker in seen:
                continue
            seen.add(marker)
            out.append((key, p))
        except Exception:
            continue
    return out


def _collect_configured_save_dirs(*config_dirs):
    """收集数据目录/软件目录 config.json 中配置的全部保存目录（去重）。"""
    out = []
    seen = set()
    for cd in config_dirs:
        if not cd:
            continue
        for key, p in _configured_save_dirs(cd):
            marker = (key, os.path.normcase(os.path.abspath(p)))
            if marker in seen:
                continue
            seen.add(marker)
            out.append((key, p))
    return out


def _save_dir_conflict(save_dirs, app_dir="", data_dir="", delete_data=False):
    """返回会因本次卸载被误删的目录冲突说明；无危险返回空串。

    P3-01：仅拦截删除目标确实包含保存数据/数据目录的情况：
      - 数据目录位于软件目录内：删除软件目录会连带删除数据目录，必须中止；
      - 保存目录位于软件目录内（含相等）：软件目录总会递归删除，必须中止；
      - 仅在 delete_data=True 时拦截保存目录位于数据目录内；
      - 保存目录是软件/数据目录的上级目录（如桌面包含便携版目录）不会因删除
        子目录被误删，不再误中止，由提示信息明确说明实际删除范围。
    """
    if data_dir and app_dir and is_path_under(data_dir, app_dir):
        return "数据目录 %s 与软件目录存在包含关系（数据目录位于软件目录内）" % data_dir
    for key, p in save_dirs or ():
        if app_dir and is_path_under(p, app_dir):
            return "保存目录 %s=%s 与软件目录存在包含关系（保存目录位于将被删除的软件目录内）" % (key, p)
        if delete_data and data_dir and is_path_under(p, data_dir):
            return "保存目录 %s=%s 与数据目录存在包含关系（保存目录位于将被删除的数据目录内）" % (key, p)
    return ""


def _save_dir_notices(save_dirs, app_dir="", data_dir="", delete_data=False):
    """返回不阻断卸载、但需明确告知用户的目录范围说明（P3-01）。"""
    out = []
    for key, p in save_dirs or ():
        if app_dir and is_path_under(app_dir, p):
            out.append("保存目录 %s=%s 是软件目录的上级目录；卸载只删除软件目录本身，不会删除保存目录"
                       % (key, p))
        if data_dir and is_path_under(data_dir, p):
            same = os.path.normcase(os.path.abspath(data_dir)) == os.path.normcase(os.path.abspath(p))
            if same:
                out.append("保存目录 %s=%s 与数据目录相同；本次未选择删除数据，卸载不会删除该目录" % (key, p))
            else:
                scope = "数据目录" if delete_data else "数据目录（本次未选择删除数据，大小不变）"
                out.append("保存目录 %s=%s 是%s的上级目录；卸载只删除%s本身，不会删除保存目录"
                           % (key, p, scope, "数据目录" if delete_data else "软件目录"))
        if not delete_data and data_dir and is_path_under(p, data_dir):
            out.append("保存目录 %s=%s 位于数据目录内；本次未选择删除数据，卸载不会删除数据目录和保存目录"
                       % (key, p))
    # 去重保序
    seen = set()
    uniq = []
    for msg in out:
        if msg not in seen:
            seen.add(msg)
            uniq.append(msg)
    return uniq


def perform_uninstall(target_dir, data_dir=None, delete_data=False, cleanup_legacy=False,
                      parent_pid=None, engine_timeout=25.0, log=None,
                      allow_custom_data_dir=None, start_cwd=None):
    """执行完整卸载并返回结构化结果。

    - target_dir: 本软件便携目录（必须含软件 exe 或 runtime\\engine\\app_core.py 标记）；
    - data_dir: 数据目录，默认 %LOCALAPPDATA%\\DouyinVideoHelper 或 DY_DATA_DIR；
    - delete_data: 是否删除配置/记录/证书文件等本地数据（不影响已保存视频）；
    - cleanup_legacy: 是否一并移除历史遗留的 mitmproxy 根证书；
    - parent_pid: 由父进程转交临时 exe 时，等待父进程退出后再删除原目录；
    - allow_custom_data_dir: 非默认数据目录是否允许删除（仍必须通过强数据标记校验）；
    - start_cwd: 调用方启动时的工作目录，删除数据目录时保护它不被当作数据目录删掉。
    """
    log = log or (lambda s: None)
    target = _safe_abs_dir(target_dir)
    try:
        old_cwd = os.path.abspath(start_cwd) if start_cwd else os.path.abspath(os.getcwd())
    except Exception:
        old_cwd = ""
    data_dir_raw = data_dir or default_data_dir()
    try:
        data_dir_input = os.path.abspath(os.fspath(data_dir_raw))
    except Exception:
        data_dir_input = ""
    try:
        data_dir = _norm_path(data_dir_raw)
    except Exception:
        data_dir = os.path.abspath(str(data_dir_raw))
    result = {
        "ok": False,
        "target_dir": target,
        "data_dir": data_dir,
        "delete_data": bool(delete_data),
        "cleanup_legacy": bool(cleanup_legacy),
        "current_thumbprint": "",
        "cert_file": "",
        "legacy_detected": [],
        "removed_thumbprints": [],
        "cert_failures": [],
        "processes_before": [],
        "processes_stopped": [],
        "processes_remaining": [],
        "network_restore": {},
        "app_dir_removed": False,
        "data_dir_removed": False,
        "aborted_for_cert": False,
        "errors": [],
        "warnings": [],
    }
    errors = result["errors"]
    warnings = result["warnings"]

    if not target or not is_app_dir(target):
        errors.append("目标目录不像本软件目录，已停止卸载")
        return result

    # H1 / P1-01 / P3-01：任何删除动作前收集全部配置的保存目录（不区分 delete_data），
    # 仅当保存目录位于“本次确实会递归删除的目录”内部时中止，防止误删已保存视频；
    # 保存目录是上级目录等安全场景允许继续，但写入明确提示。
    save_dirs = _collect_configured_save_dirs(data_dir_input, target)
    conflict = _save_dir_conflict(save_dirs, app_dir=target,
                                  data_dir=data_dir_input or data_dir,
                                  delete_data=bool(delete_data))
    if conflict:
        errors.append("检测到配置的保存目录与将被删除的目录存在危险包含关系（%s），"
                      "为避免误删已保存视频，已停止卸载并保留全部文件；请先迁移视频后再卸载" % conflict)
        return result
    warnings.extend(_save_dir_notices(save_dirs, app_dir=target,
                                      data_dir=data_dir_input or data_dir,
                                      delete_data=bool(delete_data)))

    data_exists = bool(data_dir_input) and os.path.lexists(data_dir_input)
    if delete_data and data_exists:
        if not is_safe_data_dir(data_dir_input, allow_custom=allow_custom_data_dir):
            errors.append("数据目录不在允许清理的范围，已停止卸载并保留全部文件：" + (data_dir_input or data_dir))
            return result
        elif os.path.normcase(data_dir) == os.path.normcase(target or "") or is_path_under(target or "", data_dir):
            errors.append("数据目录包含软件目录，已停止卸载并保留全部文件：" + data_dir)
            return result
        elif old_cwd and is_path_under(old_cwd, data_dir):
            errors.append("数据目录包含启动时工作目录，已停止卸载并保留全部文件：" + data_dir)
            return result
    elif delete_data and data_dir_input:
        if os.path.normcase(data_dir) == os.path.normcase(target or "") or is_path_under(target or "", data_dir):
            errors.append("数据目录包含软件目录，已停止卸载并保留全部文件：" + data_dir)
            return result
        if old_cwd and is_path_under(old_cwd, data_dir):
            errors.append("数据目录包含启动时工作目录，已停止卸载并保留全部文件：" + data_dir)
            return result

    # 注意：必须在删除数据目录前读取证书指纹；parent 是正在运行的卸载器副本时先等它退出
    if parent_pid:
        if not wait_pid_exit(parent_pid, timeout=8.0):
            log("等待原卸载进程退出超时，尝试结束…")
            _terminate_pid(parent_pid)
            wait_pid_exit(parent_pid, timeout=2.0)

    cert_path = find_ca_cert(data_dir)
    current_thumb = read_current_thumbprint(data_dir)
    result["cert_file"] = cert_path
    result["current_thumbprint"] = current_thumb
    legacy = []
    if cleanup_legacy:
        legacy = find_legacy_mitmproxy_certs(exclude=(current_thumb,) if current_thumb else ())
    result["legacy_detected"] = list(legacy)

    # 1) 尽量走随包引擎恢复正常联网，再结束目录内残留进程
    procs_before = find_processes_under(target)
    result["processes_before"] = [{"pid": pid, "path": path} for pid, path in procs_before]
    restore = restore_network_via_engine(target, data_dir, timeout=engine_timeout)
    result["network_restore"] = restore
    if restore.get("ok") is False:
        if procs_before or not restore.get("skipped"):
            warnings.append("恢复普通联网提示：" + str(restore.get("message") or "失败"))
    elif restore.get("skipped") and procs_before:
        warnings.append("未找到便携 runtime，未能自动恢复浏览器/客户端普通联网")

    # 2) 结束所有从本软件目录启动的进程（主程序、worker、ffmpeg、N-M3U8DL-RE 等）
    killed, remaining = terminate_app_processes(target)
    result["processes_stopped"] = killed
    result["processes_remaining"] = remaining
    if remaining:
        errors.append("仍有本软件进程未退出：" + "、".join(str(x) for x in remaining))

    # 3) 精确移除证书：当前证书 + 用户确认过的历史 mitmproxy 根证书
    thumbs = []
    if current_thumb:
        thumbs.append(current_thumb)
    for c in legacy:
        if c.get("thumbprint") and c["thumbprint"] not in thumbs:
            thumbs.append(c["thumbprint"])
    if thumbs:
        rm = remove_certificates(thumbs)
        result["removed_thumbprints"] = rm["removed"]
        result["cert_failures"] = rm["failed"]
        for f in rm["failed"]:
            store_cn = "当前用户" if f.get("store") == "user" else "本地计算机"
            errors.append(f"证书移除失败（{store_cn}，SHA1 {f.get('thumbprint', '')[:16]}…）：{f.get('error', '')}")
    elif cert_path and not current_thumb:
        warnings.append("本软件证书文件无法解析，未执行当前证书移除")
    elif not cert_path:
        warnings.append("未找到本软件证书文件（可能尚未生成或已清理），未执行证书移除")

    # 再校验一次当前证书是否还残留；只要有一项证书删除失败或仍残留，必须中止删除
    # 软件目录和数据目录，保留卸载器/证书以便用户以管理员身份重试，避免留下受信任根证书。
    for thumb in thumbs:
        if is_cert_installed_anywhere(thumb) and not any(
                f.get("thumbprint") == thumb for f in result["cert_failures"]):
            errors.append(f"证书仍在受信任根存储中（SHA1 {thumb[:16]}…）")

    cert_abort = bool(result["cert_failures"]) or any(
        is_cert_installed_anywhere(thumb) for thumb in thumbs)
    if cert_abort:
        result["aborted_for_cert"] = True
        errors.append("证书清理未完成：已中止删除软件目录与数据目录；请右键「卸载软件.exe」选择“以管理员身份运行”后重试")
        result["ok"] = False
        return result

    # 4) 删除软件目录前再次复核路径包含关系（防预检后配置/符号链接变化），
    # 仅复核本次确实会删除的目录；出现危险包含关系则保留软件目录与数据目录。
    late_save_dirs = _collect_configured_save_dirs(data_dir_input, target)
    late_conflict = _save_dir_conflict(
        late_save_dirs, app_dir=target, data_dir=data_dir_input or data_dir,
        delete_data=bool(delete_data))
    if late_conflict:
        errors.append("卸载前复核发现路径包含关系（%s），已停止删除软件目录与数据目录并保留全部文件；"
                      "请先迁移视频后再卸载" % late_conflict)
        result["ok"] = False
        return result
    for msg in _save_dir_notices(late_save_dirs, app_dir=target,
                                 data_dir=data_dir_input or data_dir,
                                 delete_data=bool(delete_data)):
        if msg not in warnings:
            warnings.append(msg)
    app_ok, app_err = remove_directory(target)
    result["app_dir_removed"] = bool(app_ok)
    if not app_ok:
        errors.append("软件目录删除失败：" + str(app_err))

    # 5) 按用户选择清理配置/记录/缓存（保存目录与数据目录存在包含关系时已在预检中止）
    if delete_data:
        if data_dir_input and os.path.exists(data_dir_input):
            unknown = unknown_data_entries(data_dir_input)
            if unknown:
                shown = "、".join(unknown[:5]) + ("…" if len(unknown) > 5 else "")
                warnings.append(f"数据目录包含未知顶层条目（{shown}），为避免误删已保留整个数据目录")
            else:
                data_ok, data_err = remove_directory(data_dir_input, protected_paths=(old_cwd,) if old_cwd else None)
                result["data_dir_removed"] = bool(data_ok)
                if not data_ok:
                    errors.append("软件数据目录删除失败：" + str(data_err))
        elif not data_exists:
            result["data_dir_removed"] = True

    result["ok"] = not errors
    return result


def cleanup_temp_dir(temp_dir):
    """同步清理临时目录（供无自删除约定的测试调用）。"""
    p = _safe_abs_dir(temp_dir)
    if not p or not os.path.basename(p).startswith("vcg_uninstall_"):
        return False, "临时目录名不安全"
    return remove_directory(p)