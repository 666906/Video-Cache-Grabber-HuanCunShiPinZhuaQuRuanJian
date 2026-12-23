# -*- coding: utf-8 -*-
"""可选 JS 运行时（py_mini_racer）加载器。

抖音/拼多多/腾讯频道的 JS 签名与 WAF 挑战需要 py_mini_racer；
未安装时解析器仍可导入，只在真正调用签名时抛错或由调用方降级。

E7（v5.2.9 增强版修订3）：Windows 下 py_mini_racer 通过 V8 C API 以窄字符路径打开
``snapshot_blob.bin`` / DLL。便携版默认目录名是中文时，V8 会报
``Failed to open startup resource`` 并直接终止进程，Python 的 try/except 拦不住。
这里在包路径含非 ASCII 字符时，把整个 ``py_mini_racer`` 包（含 snapshot/DLL）复制到
纯 ASCII 的临时目录再导入，源目录保持原样；同一版本只复制一次，之后多进程复用缓存目录。
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import os
import secrets
import shutil
import sys
import tempfile
import time
from typing import Any

_MINI_RACER_CLS = None
_LOAD_ATTEMPTED = False


def _is_ascii_text(s):
    try:
        return all(ord(ch) < 128 for ch in str(s or ""))
    except Exception:
        return False


def _windows_short_path(path):
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(32768)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, 32768)
        if n and buf.value:
            return buf.value
    except Exception:
        pass
    return ""


def _ascii_cache_root():
    """选一个纯 ASCII、可写的缓存根目录；优先系统临时目录，其次其 8.3 短路径。"""
    candidates = []
    try:
        candidates.append(tempfile.gettempdir())
    except Exception:
        pass
    if os.name == "nt":
        try:
            tmp = tempfile.gettempdir()
            sp = _windows_short_path(tmp)
            if sp:
                candidates.append(sp)
        except Exception:
            pass
        for env in ("PUBLIC", "ProgramData"):
            try:
                v = os.environ.get(env) or ""
                if v:
                    candidates.append(os.path.join(v, "VCGTemp"))
            except Exception:
                pass
        candidates.append(os.path.join(os.environ.get("SystemDrive", "C:") + os.sep, "Temp"))
    for base in candidates:
        if not base or not _is_ascii_text(base):
            continue
        try:
            os.makedirs(base, exist_ok=True)
            probe = os.path.join(base, ".vcg_write_test_%d" % os.getpid())
            with open(probe, "wb") as f:
                f.write(b"ok")
            try:
                os.remove(probe)
            except Exception:
                pass
            return base
        except Exception:
            continue
    return ""


def _dir_fingerprint(src_dir):
    h = hashlib.sha256()
    h.update(str(sys.version_info[:3]).encode("ascii", "ignore"))
    entries = []
    for root, dirs, files in os.walk(src_dir):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for fn in sorted(files):
            if fn.endswith((".pyc", ".pyo")):
                continue
            p = os.path.join(root, fn)
            rel = os.path.relpath(p, src_dir).replace("\\", "/")
            try:
                st = os.stat(p)
                entries.append((rel, int(st.st_size), int(getattr(st, "st_mtime_ns", 0))))
            except Exception:
                entries.append((rel, -1, -1))
    for rel, size, mtime_ns in entries:
        h.update(("%s|%d|%d\n" % (rel, size, mtime_ns)).encode("utf-8", "replace"))
    return h.hexdigest()


def _cache_entry_ok(entry, src_dir):
    """校验缓存副本是否完整：除完成标记外，关键二进制文件必须存在且大小与源一致。"""
    marker = os.path.join(entry, ".vcg_staged_ok")
    pkg_dest = os.path.join(entry, "py_mini_racer")
    if not (os.path.isfile(marker) and os.path.isdir(pkg_dest)):
        return False
    try:
        for root, dirs, files in os.walk(src_dir):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for fn in files:
                if fn.endswith((".pyc", ".pyo")):
                    continue
                src_p = os.path.join(root, fn)
                rel = os.path.relpath(src_p, src_dir)
                # 只强制校验原生运行所需的大文件/二进制；普通 .py 由导入阶段自然兜底
                if not fn.lower().endswith((".bin", ".dat", ".dll", ".so", ".pyd", ".dylib")):
                    continue
                dst_p = os.path.join(pkg_dest, rel)
                if (not os.path.isfile(dst_p) or os.path.getsize(dst_p) != os.path.getsize(src_p)
                        or os.path.getsize(dst_p) <= 0):
                    return False
    except Exception:
        return False
    return True


def _cleanup_stale_staging(root, keep_entry):
    """清理旧版本 py_mini_racer 缓存副本与残留临时目录，避免每次指纹变化累积约 34MB。"""
    try:
        keep = os.path.abspath(keep_entry)
        now = time.time()
        entries = []
        for name in os.listdir(root):
            if not (name.startswith("vcg_mini_racer_") or name.startswith(".vcg_mini_racer_")):
                continue
            p = os.path.join(root, name)
            if os.path.abspath(p) == keep or not os.path.isdir(p):
                continue
            try:
                mtime = os.path.getmtime(p)
            except Exception:
                mtime = now
            if ".tmp_" in name or "tmp_" in name:
                if now - mtime > 3600:
                    shutil.rmtree(p, ignore_errors=True)
                continue
            entries.append((mtime, p))
        entries.sort(reverse=True)
        for idx, (mtime, p) in enumerate(entries):
            # 保留最近 2 份其他副本给并发进程；更老的、或超过 1 天的旧副本清理掉
            if idx >= 2 or now - mtime > 86400:
                shutil.rmtree(p, ignore_errors=True)
    except Exception:
        pass


def _stage_mini_racer_package(src_dir, cache_root=""):
    """把 py_mini_racer 包复制到纯 ASCII 缓存目录，返回可直接加入 sys.path 的父目录。"""
    src_dir = os.path.abspath(str(src_dir or ""))
    if not os.path.isdir(src_dir):
        raise RuntimeError("py_mini_racer 包目录不存在")
    root = str(cache_root or "").strip() or _ascii_cache_root()
    if not root or not _is_ascii_text(root):
        raise RuntimeError("找不到可用的纯 ASCII 临时目录来加载 py_mini_racer")
    os.makedirs(root, exist_ok=True)
    fp = _dir_fingerprint(src_dir)[:20]
    entry = os.path.join(root, "vcg_mini_racer_" + fp)
    if _cache_entry_ok(entry, src_dir):
        _cleanup_stale_staging(root, entry)
        return entry
    # 缓存损坏：先删掉坏副本再重建，避免 os.replace 因目标已存在而失败
    if os.path.isdir(entry):
        shutil.rmtree(entry, ignore_errors=True)
    tmp = entry + ".tmp_%d_%s" % (os.getpid(), secrets.token_hex(4))
    try:
        os.makedirs(tmp, exist_ok=True)
        shutil.copytree(src_dir, os.path.join(tmp, "py_mini_racer"),
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
        with open(os.path.join(tmp, ".vcg_staged_ok"), "w", encoding="utf-8") as f:
            f.write("ok")
        try:
            os.replace(tmp, entry)
        except OSError:
            if _cache_entry_ok(entry, src_dir):
                shutil.rmtree(tmp, ignore_errors=True)
            else:
                shutil.rmtree(entry, ignore_errors=True)
                os.replace(tmp, entry)
        _cleanup_stale_staging(root, entry)
        return entry
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _find_mini_racer_package_dir():
    """只定位包目录，不执行包内代码（避免在导入阶段触发 V8 崩溃）。"""
    try:
        spec = importlib.util.find_spec("py_mini_racer")
    except Exception:
        return ""
    if spec is None:
        return ""
    locs = list(getattr(spec, "submodule_search_locations", None) or [])
    for loc in locs:
        try:
            if loc and os.path.isdir(loc):
                return os.path.abspath(loc)
        except Exception:
            continue
    origin = getattr(spec, "origin", "") or ""
    if origin and origin not in ("built-in", "frozen"):
        d = os.path.dirname(os.path.abspath(origin))
        if os.path.isdir(d):
            return d
    return ""


def _import_mini_racer_from(staged_parent):
    """从指定父目录导入 py_mini_racer，返回 MiniRacer 类或 None。"""
    base_abs = os.path.abspath(staged_parent).lower()
    for name in list(sys.modules.keys()):
        if name == "py_mini_racer" or name.startswith("py_mini_racer."):
            mod = sys.modules.get(name)
            f = str(getattr(mod, "__file__", "") or "")
            try:
                if not f or not os.path.abspath(f).lower().startswith(base_abs):
                    sys.modules.pop(name, None)
            except Exception:
                sys.modules.pop(name, None)
    old_path = list(sys.path)
    try:
        sys.path.insert(0, staged_parent)
        importlib.invalidate_caches()
        try:
            importlib.import_module("py_mini_racer")
        except Exception:
            pass
        try:
            mod = importlib.import_module("py_mini_racer._mini_racer")
            cls = getattr(mod, "MiniRacer", None)
            if cls is not None:
                return cls
        except Exception:
            pass
        try:
            mod = importlib.import_module("py_mini_racer")
            return getattr(mod, "MiniRacer", None)
        except Exception:
            return None
    finally:
        sys.path[:] = old_path


def load_mini_racer() -> Any:
    """加载 MiniRacer 类；路径含中文时自动从 ASCII 临时副本加载。失败返回 None。"""
    global _MINI_RACER_CLS, _LOAD_ATTEMPTED
    if _MINI_RACER_CLS is not None:
        return _MINI_RACER_CLS
    if _LOAD_ATTEMPTED:
        # 本进程已尝试并失败：短路返回，避免每次签名都重复复制约 34MB 或触发 V8 崩溃
        return None
    pkg_dir = _find_mini_racer_package_dir()
    if not pkg_dir:
        return None
    if not _is_ascii_text(pkg_dir):
        # E7：非 ASCII 路径只允许从纯 ASCII 缓存副本导入；staging 失败时绝不回退直接导入，
        # 否则 V8 会在 C 层直接终止进程，Python 的 try/except 拦不住。
        try:
            staged_parent = _stage_mini_racer_package(pkg_dir)
            cls = _import_mini_racer_from(staged_parent)
            if cls is not None:
                _MINI_RACER_CLS = cls
                _LOAD_ATTEMPTED = True
                return cls
        except Exception:
            pass
        _LOAD_ATTEMPTED = True
        return None
    try:
        try:
            from py_mini_racer._mini_racer import MiniRacer  # type: ignore
            _MINI_RACER_CLS = MiniRacer
            _LOAD_ATTEMPTED = True
            return MiniRacer
        except Exception:
            pass
        try:
            from py_mini_racer import MiniRacer  # type: ignore
            _MINI_RACER_CLS = MiniRacer
            _LOAD_ATTEMPTED = True
            return MiniRacer
        except Exception:
            pass
    except Exception:
        pass
    _LOAD_ATTEMPTED = True
    return None


def require_mini_racer() -> Any:
    cls = load_mini_racer()
    if cls is None:
        raise RuntimeError("需要可选依赖 py_mini_racer 才能执行 JS 签名/挑战解析")
    return cls