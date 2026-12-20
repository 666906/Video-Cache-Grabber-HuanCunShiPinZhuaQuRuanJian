# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
# ============================================================
"""便携运行时入口：用真实 Python 解释器运行 mitmdump（避免 PyInstaller 打包 mitmproxy 联网异常）。"""
import os
import sys

os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")


def main():
    from mitmproxy.tools.main import mitmdump
    return mitmdump(sys.argv[1:])


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except KeyboardInterrupt:
        sys.exit(0)
