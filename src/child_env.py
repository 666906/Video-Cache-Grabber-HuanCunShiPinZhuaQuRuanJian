# -*- coding: utf-8 -*-
"""辅助子进程（ffmpeg/ffprobe/N_m3u8DL-RE 等）环境变量清理。

F-09：上游代理凭据与内部代理模式只允许通过显式命令行参数或本地无凭据桥传递，
不能经环境变量（DY_UPSTREAM_PROXY / DY_PROXY_MODE / *_PROXY）泄露给子进程及其派生进程。
"""
from __future__ import annotations

import os

_STRIP_KEYS = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
    "NO_PROXY", "no_proxy", "DY_UPSTREAM_PROXY", "DY_PROXY_MODE",
)


def clean_child_env(base=None, extra=None):
    env = dict(os.environ if base is None else base)
    for k in _STRIP_KEYS:
        env.pop(k, None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if extra:
        for k, v in dict(extra).items():
            env[str(k)] = str(v)
    return env
