# -*- coding: utf-8 -*-
"""Test bootstrap for the Linux/cloud environment.

The application targets Windows, so tests provide tiny stubs for Windows-only
modules and build a temporary capture/output directory before any src module
is imported.
"""
import ctypes as _ctypes
import importlib
import os
import shutil
import sys
import tempfile
import types

import pytest


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
TESTS_DIR = os.path.join(ROOT_DIR, "tests")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)


def _install_stubs():
    # mitmproxy is only used for type annotations / runtime hooks in addons.
    if "mitmproxy" not in sys.modules:
        mitmproxy = types.ModuleType("mitmproxy")
        http = types.ModuleType("mitmproxy.http")

        class HTTPFlow:  # pragma: no cover - placeholder type
            pass

        http.HTTPFlow = HTTPFlow

        class _StubResponse:
            @staticmethod
            def make(status_code=200, content=b"", headers=None):
                return types.SimpleNamespace(
                    status_code=status_code,
                    content=content if isinstance(content, (bytes, bytearray)) else str(content).encode("utf-8"),
                    headers=dict(headers or {}),
                )

        http.Response = _StubResponse
        mitmproxy.http = http
        sys.modules["mitmproxy"] = mitmproxy
        sys.modules["mitmproxy.http"] = http

    # winreg is imported by app_core at module import time.
    if "winreg" not in sys.modules:
        winreg = types.ModuleType("winreg")
        winreg.HKEY_CURRENT_USER = 0x80000001
        winreg.HKEY_LOCAL_MACHINE = 0x80000002
        winreg.KEY_SET_VALUE = 0x0002
        winreg.REG_SZ = 1
        winreg.REG_DWORD = 4
        winreg.OpenKey = lambda *a, **k: (_ for _ in ()).throw(OSError("stub"))
        winreg.QueryValueEx = lambda *a, **k: (_ for _ in ()).throw(OSError("stub"))
        winreg.SetValueEx = lambda *a, **k: None
        sys.modules["winreg"] = winreg

    # ctypes.wintypes is unavailable on non-Windows CPython builds.
    if "ctypes.wintypes" not in sys.modules:
        try:
            importlib.import_module("ctypes.wintypes")
        except Exception:
            wt = types.ModuleType("ctypes.wintypes")
            for name in ("DWORD", "HANDLE", "HWND", "LPARAM", "WPARAM", "BOOL", "LPCWSTR", "UINT"):
                setattr(wt, name, _ctypes.c_void_p)
            sys.modules["ctypes.wintypes"] = wt
            setattr(_ctypes, "wintypes", wt)


_install_stubs()

# Isolate all module-level paths from the developer machine before importing src.
_TMP_ROOT = tempfile.mkdtemp(prefix="vcg_tests_")
_CAPTURE_ROOT = os.path.join(_TMP_ROOT, "capture")
_OUT_DIR = os.path.join(_TMP_ROOT, "out")
_DATA_DIR = os.path.join(_TMP_ROOT, "data")
for _d in (_CAPTURE_ROOT, _OUT_DIR, _DATA_DIR):
    os.makedirs(_d, exist_ok=True)

os.environ["DY_CAPTURE_ROOT"] = _CAPTURE_ROOT
os.environ["DY_OUT_DIR"] = _OUT_DIR
os.environ["DY_DATA_DIR"] = _DATA_DIR
os.environ["DY_LINK_FORMAT"] = "h264"
os.environ["DY_CAPTURE_MODE"] = "normal"
os.environ["DY_LIVE_MAX_SECONDS"] = "-1"
os.environ["DY_BILI_CAPTURE"] = "0"
os.environ["DY_DOUYIN_CAPTURE"] = "0"


def _clear_dir(path):
    try:
        for name in os.listdir(path):
            p = os.path.join(path, name)
            try:
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p)
                else:
                    os.remove(p)
            except Exception:
                pass
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _clean_runtime_dirs():
    _clear_dir(_CAPTURE_ROOT)
    _clear_dir(_OUT_DIR)
    yield
    _clear_dir(_CAPTURE_ROOT)
    _clear_dir(_OUT_DIR)


@pytest.fixture
def capture_root():
    return _CAPTURE_ROOT


@pytest.fixture
def out_dir():
    return _OUT_DIR


@pytest.fixture
def data_dir():
    return _DATA_DIR