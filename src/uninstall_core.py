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


def _safe_abs_dir(path):
    """拒绝空路径、根目录与明显过短的路径。"""
    if not isinstance(path, (str, os.PathLike)):
        return ""
    try:
        raw = os.fspath(path)
    except Exception:
        return ""
    if not str(raw).strip():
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


def is_safe_data_dir(path, allow_custom=None):
    """数据目录只允许默认的 DouyinVideoHelper 或显式 DY_DATA_DIR 指定的目录。"""
    p = _safe_abs_dir(path)
    if not p:
        return False
    base = os.path.basename(p.rstrip("\\/"))
    if base.casefold() == DATA_DIR_NAME.casefold():
        return True
    if allow_custom is None:
        allow_custom = bool(os.environ.get("DY_DATA_DIR"))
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
    try:
        env["DY_TOOL_DIR"] = os.path.abspath(app_dir)
        runtime_dir = os.path.dirname(py)
        if runtime_dir:
            env["DY_RUNTIME_DIR"] = runtime_dir
    except Exception:
        pass
    try:
        cp = subprocess.run(
            [py, "-c", _restore_script(), engine],
            cwd=app_dir,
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


def remove_directory(path, retries=10, delay=0.4):
    """删除目录，Windows 文件短暂占用时重试；返回 (ok, error)。"""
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
def _configured_save_dirs(data_dir):
    """读取 config.json 中位于数据目录内的保存/链接下载目录，防止删数据时误删视频。"""
    cfg_path = os.path.join(data_dir, "config.json")
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        return []
    if not isinstance(cfg, dict):
        return []
    out = []
    for key in ("save_dir", "link_dir"):
        raw = cfg.get(key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        raw = os.path.expandvars(os.path.expanduser(raw.strip()))
        if not os.path.isabs(raw):
            raw = os.path.join(data_dir, raw)
        try:
            if is_path_under(os.path.abspath(raw), data_dir):
                out.append((key, os.path.abspath(raw)))
        except Exception:
            continue
    return out


def perform_uninstall(target_dir, data_dir=None, delete_data=False, cleanup_legacy=False,
                      parent_pid=None, engine_timeout=25.0, log=None,
                      allow_custom_data_dir=None):
    """执行完整卸载并返回结构化结果。

    - target_dir: 本软件便携目录（必须含软件 exe 或 runtime\\engine\\app_core.py 标记）；
    - data_dir: 数据目录，默认 %LOCALAPPDATA%\\DouyinVideoHelper 或 DY_DATA_DIR；
    - delete_data: 是否删除配置/记录/证书文件等本地数据（不影响已保存视频）；
    - cleanup_legacy: 是否一并移除历史遗留的 mitmproxy 根证书；
    - parent_pid: 由父进程转交临时 exe 时，等待父进程退出后再删除原目录；
    - allow_custom_data_dir: 非默认数据目录是否允许删除；默认仅认 DY_DATA_DIR 环境变量。
    """
    log = log or (lambda s: None)
    target = _safe_abs_dir(target_dir)
    data_dir = os.path.abspath(data_dir or default_data_dir())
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
        "errors": [],
        "warnings": [],
    }
    errors = result["errors"]
    warnings = result["warnings"]

    if not target or not is_app_dir(target):
        errors.append("目标目录不像本软件目录，已停止卸载")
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

    # 再校验一次当前证书是否还残留
    for thumb in thumbs:
        if is_cert_installed_anywhere(thumb) and not any(
                f.get("thumbprint") == thumb for f in result["cert_failures"]):
            errors.append(f"证书仍在受信任根存储中（SHA1 {thumb[:16]}…）")

    # 4) 删除软件目录
    app_ok, app_err = remove_directory(target)
    result["app_dir_removed"] = bool(app_ok)
    if not app_ok:
        errors.append("软件目录删除失败：" + str(app_err))

    # 5) 按用户选择清理配置/记录/缓存（绝不递归删除已保存视频目录）
    if delete_data:
        save_inside = _configured_save_dirs(data_dir)
        if save_inside:
            where = "、".join(f"{k}={v}" for k, v in save_inside[:2])
            warnings.append(f"检测到已保存视频目录位于数据目录内（{where}），为避免误删视频，已保留整个数据目录")
        elif not is_safe_data_dir(data_dir, allow_custom=allow_custom_data_dir):
            errors.append("数据目录不在允许清理的范围，已跳过删除：" + data_dir)
        elif os.path.exists(data_dir):
            data_ok, data_err = remove_directory(data_dir)
            result["data_dir_removed"] = bool(data_ok)
            if not data_ok:
                errors.append("软件数据目录删除失败：" + str(data_err))
        else:
            result["data_dir_removed"] = True

    result["ok"] = not errors
    return result


def cleanup_temp_dir(temp_dir):
    """同步清理临时目录（供无自删除约定的测试调用）。"""
    p = _safe_abs_dir(temp_dir)
    if not p or not os.path.basename(p).startswith("vcg_uninstall_"):
        return False, "临时目录名不安全"
    return remove_directory(p)