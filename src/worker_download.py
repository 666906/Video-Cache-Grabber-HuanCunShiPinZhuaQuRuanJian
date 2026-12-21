# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""便携 runtime 的抖音链接下载工作进程（由主程序用 runtime\\python.exe 启动）。

协议（stdout，每行一条，UTF-8）：
  LOG:<文字>          进度说明
  PROGRESS:<0-100>    下载百分比
  FILE:<绝对路径>     成功产物
  ERROR:<文字>        失败原因
  NOT_HANDLED         分享页解析不可用（主程序会改走 yt-dlp）
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import douyin_share as ds

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def emit(kind, text=""):
    s = str(text).replace("\r", " ").replace("\n", " ").strip()
    print(f"{kind}:{s}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    cookie = os.environ.get("DY_DOUYIN_COOKIE", "")
    try:
        if cookie:
            handled, ok, msg, path = ds.download_douyin_share(
                args.url, args.out_dir,
                on_line=lambda s: emit("LOG", s),
                on_progress=lambda p: emit("PROGRESS", f"{float(p):.2f}"),
                cookie=cookie,
            )
        else:
            handled, ok, msg, path = ds.download_douyin_share(
                args.url, args.out_dir,
                on_line=lambda s: emit("LOG", s),
                on_progress=lambda p: emit("PROGRESS", f"{float(p):.2f}"),
            )
    except Exception as e:
        emit("ERROR", f"{type(e).__name__}: {e}")
        return 2
    if not handled:
        emit("NOT_HANDLED", msg or "")
        return 3
    if ok and path:
        emit("FILE", path)
        return 0
    emit("ERROR", msg or "下载失败")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
