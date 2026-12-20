# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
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
