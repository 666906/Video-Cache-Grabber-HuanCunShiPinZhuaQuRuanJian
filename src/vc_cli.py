#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""缓存视频抓取软件命令行工具（v5.0.1）。

用法示例：
  python src/vc_cli.py version
  python src/vc_cli.py formats "https://www.bilibili.com/video/BV..."
  python src/vc_cli.py download "https://..." -o D:\\Videos --quality 1080 --codec h264
  python src/vc_cli.py batch urls.txt -o D:\\Videos --quality 720 --jobs 2
  python src/vc_cli.py serve --port 8765 --token secret
  python src/vc_cli.py mcp

设计：
  · 直接复用 app_core.run_link_download（同一套站点原生提取、Cookie 适配、代理判定、清晰度策略）；
  · 不修改用户图形界面配置，命令行参数只作用于本次进程；
  · 批量模式用线程池并发（默认 2，可用 --jobs 调整；每个任务独立临时 Cookie jar，互不覆盖）；
  · 所有输出使用 UTF-8，错误返回非 0 退出码。
"""
import argparse
import concurrent.futures
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import app_core as core  # noqa: E402
import format_policy as fmtp  # noqa: E402


def _build_cfg(args):
    cfg = dict(core.load_config())
    if getattr(args, "out", None):
        cfg["link_dir"] = os.path.abspath(os.path.expanduser(args.out))
    if getattr(args, "quality", None):
        cfg["video_quality"] = fmtp.norm_quality(args.quality)
    if getattr(args, "codec", None):
        cfg["video_codec"] = fmtp.norm_codec(args.codec)
    if getattr(args, "custom_format", None):
        cfg["custom_format"] = fmtp.norm_custom_format(args.custom_format)
        if args.custom_format and not cfg["custom_format"]:
            raise ValueError("自定义格式表达式非法（不允许换行、引号、分号；示例 bv*[height<=1080]+ba/b）")
    if getattr(args, "format", None):
        cfg["link_format"] = "best" if args.format == "best" else "h264"
    if getattr(args, "playlist", False):
        cfg["link_playlist"] = True
    if getattr(args, "live_minutes", None) is not None:
        cfg["live_record_minutes"] = int(args.live_minutes)
    if getattr(args, "proxy_mode", None):
        raw_pm = str(args.proxy_mode or "").strip()
        if not core._proxy_policy.is_valid_proxy_mode(raw_pm):
            raise ValueError("代理模式非法（可选：smart / upstream / direct）")
        cfg["proxy_mode"] = core._norm_proxy_mode(raw_pm)
    return cfg


def _print_progress(obj):
    try:
        pct = obj.get("percent")
        msg = obj.get("msg") or obj.get("text") or ""
        if pct is not None and msg:
            sys.stderr.write("\r[%5.1f%%] %s" % (float(pct), str(msg)[:120]))
            sys.stderr.flush()
    except Exception:
        pass


def _print_line(s):
    try:
        sys.stderr.write(str(s)[:500] + "\n")
        sys.stderr.flush()
    except Exception:
        pass


def cmd_version(args):
    info = {
        "name": "缓存视频抓取软件 / Video Cache Grabber",
        "version": core.APP_VERSION,
        "quality_choices": list(fmtp.QUALITY_CHOICES),
        "codec_choices": list(fmtp.CODEC_CHOICES),
        "has_ytdlp": bool(core.has_ytdlp()),
    }
    if getattr(args, "json", False):
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print("%s v%s (yt-dlp: %s)" % (info["name"], info["version"],
                                       "OK" if info["has_ytdlp"] else "missing"))
    return 0


def _probe_url(url, cfg, timeout=90):
    """调用 yt-dlp 的 dump-json 获取标题/格式列表；失败返回 (None, err)。"""
    if not core.has_ytdlp():
        return None, "缺少 yt-dlp（便携 runtime 不完整）"
    import subprocess
    cmd = [core.PYTHON, "-m", "yt_dlp", "--dump-single-json", "--skip-download",
           "--no-playlist", "--no-warnings", "--encoding", "utf-8", "--socket-timeout", "20"]
    proxy = ""
    try:
        proxy, perr = core.resolve_link_proxy(url, cfg)
    except Exception as e:
        # v5.0.3：解析代理失败不能静默回退直连（尤其「全部走上游」模式）
        return None, "解析代理配置失败：%r" % (e,)
    if perr:
        return None, perr
    # 显式传入 --proxy（无上游时为空串），避免 yt-dlp 隐式读取系统/环境代理
    cmd += ["--proxy", proxy]
    cmd.append(url)
    env = os.environ.copy()
    for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
               "NO_PROXY", "no_proxy"):
        env.pop(_k, None)
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                           text=True, encoding="utf-8", errors="replace", env=env)
    except Exception as e:
        return None, "解析超时或执行失败：%r" % (e,)
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip().splitlines()
        return None, (detail[-1] if detail else "yt-dlp 解析失败")[:300]
    try:
        return json.loads((r.stdout or "").strip().splitlines()[-1]), ""
    except Exception as e:
        return None, "解析 yt-dlp 输出失败：%r" % (e,)


def cmd_formats(args):
    cfg = _build_cfg(args)
    data, err = _probe_url(args.url, cfg)
    if err:
        print(json.dumps({"ok": False, "error": err}, ensure_ascii=False))
        return 1
    formats = []
    for f in (data.get("formats") or []):
        if not isinstance(f, dict):
            continue
        formats.append({
            "format_id": str(f.get("format_id") or ""),
            "ext": f.get("ext") or "",
            "width": f.get("width"), "height": f.get("height"),
            "vcodec": f.get("vcodec"), "acodec": f.get("acodec"),
            "fps": f.get("fps"), "tbr": f.get("tbr"),
            "filesize": f.get("filesize") or f.get("filesize_approx"),
            "format_note": f.get("format_note") or "",
        })
    formats.sort(key=lambda x: ((x.get("height") or 0), (x.get("tbr") or 0)), reverse=True)
    out = {
        "ok": True, "url": args.url, "title": data.get("title") or "",
        "duration": data.get("duration"), "uploader": data.get("uploader") or "",
        "site": data.get("extractor_key") or "", "is_live": bool(data.get("is_live")),
        "selected": fmtp.describe(cfg.get("link_format", "h264"), cfg.get("video_quality"),
                                   cfg.get("video_codec"), cfg.get("custom_format")),
        "formats": formats,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _download_one(url, cfg, index=0, total=1, quiet=False, retries=0):
    label = "[%d/%d] " % (index + 1, total) if total > 1 else ""
    tries = max(0, int(retries or 0)) + 1
    t0 = time.time()
    res = None
    for attempt in range(1, tries + 1):
        if not quiet:
            suffix = ("（第 %d/%d 次）" % (attempt, tries)) if tries > 1 else ""
            _print_line("%s开始%s：%s" % (label, suffix, url[:160]))
        on_line = None if quiet else (lambda s, _l=label, _a=attempt, _t=tries: _print_line(
            (_l if _t <= 1 else _l + "[%d/%d] " % (_a, _t)) + str(s)))
        on_prog = None if quiet else _print_progress
        try:
            ok, msg, path = core.run_link_download(url, cfg, on_line=on_line, on_progress=on_prog)
            res = {"url": url, "ok": bool(ok), "message": str(msg or "")[:500],
                   "file": str(path or ""), "attempts": attempt,
                   "elapsed": round(time.time() - t0, 2)}
        except KeyboardInterrupt:
            return {"url": url, "ok": False, "message": "用户中断", "file": "",
                    "attempts": attempt, "elapsed": round(time.time() - t0, 2)}
        except Exception as e:
            res = {"url": url, "ok": False, "message": ("程序异常：" + repr(e))[:300], "file": "",
                   "attempts": attempt, "elapsed": round(time.time() - t0, 2)}
        if not quiet and on_prog:
            sys.stderr.write("\n")
        if res["ok"]:
            break
        if attempt < tries:
            _msg_low = str(res.get("message") or "")
            # 用户取消/拒绝大文件/磁盘空间不足不是网络抖动，自动重试只会反复弹确认或继续失败
            if any(tok in _msg_low for tok in ("用户取消", "已取消", "等待用户确认", "磁盘空间不足")):
                break
            time.sleep(min(2.0, 0.5 * attempt))
    return res


def cmd_download(args):
    try:
        cfg = _build_cfg(args)
    except ValueError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 2
    os.makedirs(cfg["link_dir"], exist_ok=True)
    res = _download_one(args.url, cfg, quiet=args.quiet)
    if args.json or args.quiet:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(("成功：" if res["ok"] else "失败：") + res["message"] +
              (("\n文件：" + res["file"]) if res["file"] else ""))
    return 0 if res["ok"] else 1


def _read_url_list(path):
    urls = []
    seen = set()
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            # 允许「1. https://...」或「- https://...」格式
            for tok in s.split():
                u = tok.strip().strip("<>\"'")
                if u.startswith("http://") or u.startswith("https://"):
                    if u not in seen:
                        seen.add(u)
                        urls.append(u)
                    break
    return urls


def _run_batch(args, urls):
    try:
        cfg = _build_cfg(args)
    except ValueError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 2
    if not urls:
        print(json.dumps({"ok": False, "error": "没有可处理的 http(s) 链接"}, ensure_ascii=False))
        return 2
    priority = []
    if getattr(args, "priority", ""):
        try:
            priority = _read_url_list(args.priority)
        except Exception as e:
            print(json.dumps({"ok": False, "error": "读取优先列表失败：" + str(e)}, ensure_ascii=False))
            return 2
    if priority:
        # 优先级：优先列表里的链接排在最前（按优先列表顺序），其余保持原顺序
        pset = set(priority)
        urls = [u for u in priority if u in set(urls)] + [u for u in urls if u not in pset]
    if args.limit and args.limit > 0:
        urls = urls[:args.limit]
    os.makedirs(cfg["link_dir"], exist_ok=True)
    jobs = max(1, min(6, int(args.jobs or 1)))
    retries = max(0, min(10, int(getattr(args, "retries", 0) or 0)))
    results = [None] * len(urls)
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as ex:
        futs = {ex.submit(_download_one, u, dict(cfg), i, len(urls), args.quiet, retries): i
                for i, u in enumerate(urls)}
        for fut in concurrent.futures.as_completed(futs):
            i = futs[fut]
            try:
                results[i] = fut.result()
            except Exception as e:
                results[i] = {"url": urls[i], "ok": False, "message": repr(e)[:300], "file": "",
                              "attempts": 1, "elapsed": 0}
    ok_n = sum(1 for r in results if r and r["ok"])
    summary = {"ok": ok_n == len(urls), "total": len(urls), "succeeded": ok_n,
               "failed": len(urls) - ok_n, "jobs": jobs, "retries": retries,
               "elapsed": round(time.time() - t0, 2), "results": results}
    report = getattr(args, "report", "") or ""
    if report:
        try:
            rp = os.path.abspath(report)
            rdir = os.path.dirname(rp)
            if rdir:
                os.makedirs(rdir, exist_ok=True)
            tmp = rp + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(summary, f, ensure_ascii=False, indent=2)
            os.replace(tmp, rp)
            summary["report"] = rp
        except Exception as e:
            summary["report_error"] = "写入报告失败：" + str(e)[:160]
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if ok_n == len(urls) else 1


def cmd_batch(args):
    try:
        urls = _read_url_list(args.file)
    except Exception as e:
        print(json.dumps({"ok": False, "error": "读取列表失败：" + str(e)}, ensure_ascii=False))
        return 2
    return _run_batch(args, urls)


def cmd_retry_failed(args):
    """集中重试：读取 batch --report 生成的 JSON，只重跑其中失败的链接。"""
    try:
        with open(args.report_file, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception as e:
        print(json.dumps({"ok": False, "error": "读取报告失败：" + str(e)}, ensure_ascii=False))
        return 2
    urls = []
    seen = set()
    for item in (data.get("results") or []):
        if not isinstance(item, dict) or item.get("ok"):
            continue
        u = str(item.get("url") or "").strip()
        if u.startswith(("http://", "https://")) and u not in seen:
            seen.add(u)
            urls.append(u)
    if not urls:
        print(json.dumps({"ok": True, "total": 0, "succeeded": 0, "failed": 0,
                          "message": "报告里没有失败链接", "results": []}, ensure_ascii=False, indent=2))
        return 0
    args.priority = ""
    return _run_batch(args, urls)


def cmd_media(args):
    import alt_media
    try:
        cfg = _build_cfg(args)
    except ValueError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 2
    os.makedirs(cfg["link_dir"], exist_ok=True)
    res = alt_media.fetch_and_extract(args.url, headers={"Referer": args.url})
    if not res.get("ok") and not res.get("items"):
        out = {"ok": False, "kind": res.get("kind"), "error": res.get("error")}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 1
    ff = core.FFMPEG if os.path.isfile(core.FFMPEG) else ""
    files, err = alt_media.download_media(res, cfg["link_dir"], headers={"Referer": args.url}, ffmpeg_path=ff)
    out = {"ok": bool(files), "kind": res.get("kind"), "title": res.get("title"),
           "total_items": len(res.get("items") or []), "files": files, "error": err}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if files else 1


def cmd_serve(args):
    import vc_api
    return vc_api.serve(host=args.host, port=int(args.port), token=args.token or "")


def cmd_mcp(args):
    import vc_mcp
    return vc_mcp.main()


def cmd_accounts(args):
    """v5.1.0：多账号 / Cookie / 请求头管理（列表默认脱敏）。"""
    import auth_profiles as ap
    act = getattr(args, "action", "list") or "list"
    try:
        if act == "list":
            out = [ap.redact_profile(p) for p in ap.load_profiles()]
            print(json.dumps({"ok": True, "profiles": out, "total": len(out)}, ensure_ascii=False, indent=2))
            return 0
        if act == "add":
            cookie = getattr(args, "cookie", "") or ""
            if getattr(args, "cookie_file", ""):
                with open(args.cookie_file, "r", encoding="utf-8-sig", errors="replace") as f:
                    cookie = f.read(200000)
            headers = {}
            for h in (getattr(args, "header", None) or []):
                headers.update(ap.parse_headers(h))
            raw = {"name": getattr(args, "name", "") or "", "domains": getattr(args, "domains", "") or "",
                   "cookie": cookie, "headers": headers, "user_agent": getattr(args, "user_agent", "") or "",
                   "note": getattr(args, "note", "") or ""}
            prof = ap.add_profile(raw)
            print(json.dumps({"ok": True, "profile": ap.redact_profile(prof)}, ensure_ascii=False, indent=2))
            return 0
        if act == "delete":
            ok = ap.delete_profile(getattr(args, "id", "") or "")
            print(json.dumps({"ok": bool(ok)}, ensure_ascii=False))
            return 0 if ok else 1
        if act == "import":
            with open(getattr(args, "file", ""), "r", encoding="utf-8-sig", errors="replace") as f:
                text = f.read(2 * 1024 * 1024)
            saved = ap.import_netscape(text, name_prefix=getattr(args, "name", "") or "导入")
            out = [ap.redact_profile(p) for p in saved]
            print(json.dumps({"ok": True, "imported": len(out), "profiles": out}, ensure_ascii=False, indent=2))
            return 0
        if act == "export":
            text = ap.export_netscape(only_profile_id=getattr(args, "id", "") or "")
            dest = getattr(args, "out", "") or ""
            if dest:
                with open(os.path.abspath(os.path.expanduser(dest)), "w", encoding="utf-8") as f:
                    f.write(text)
                print(json.dumps({"ok": True, "file": os.path.abspath(os.path.expanduser(dest))}, ensure_ascii=False))
            else:
                sys.stdout.write(text)
            return 0
    except Exception as e:
        print(json.dumps({"ok": False, "error": repr(e)[:300]}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": False, "error": "未知操作：" + str(act)}, ensure_ascii=False))
    return 2


def cmd_schedules(args):
    """v5.1.0：定时任务管理；run-due 立即执行所有到期计划。"""
    import automation as auto
    act = getattr(args, "action", "list") or "list"
    try:
        if act == "list":
            items = auto.load_schedules()
            print(json.dumps({"ok": True, "schedules": items, "total": len(items)}, ensure_ascii=False, indent=2))
            return 0
        if act == "add":
            raw = {"url": getattr(args, "url", "") or "", "at": getattr(args, "at", "") or "",
                   "repeat": getattr(args, "repeat", "") or "once",
                   "priority": getattr(args, "priority", "") or "normal",
                   "title": getattr(args, "title", "") or "",
                   "profile": getattr(args, "profile", "") or ""}
            if getattr(args, "weekday", None) is not None:
                raw["weekday"] = args.weekday
            s = auto.add_schedule(raw)
            print(json.dumps({"ok": True, "schedule": s}, ensure_ascii=False, indent=2))
            return 0
        if act == "delete":
            ok = auto.delete_schedule(getattr(args, "id", "") or "")
            print(json.dumps({"ok": bool(ok)}, ensure_ascii=False))
            return 0 if ok else 1
        if act == "run-due":
            due = auto.collect_due_schedules()
            cfg = _build_cfg(args)
            os.makedirs(cfg["link_dir"], exist_ok=True)
            results = []
            for i, s in enumerate(due):
                res = _download_one(s["url"], cfg, index=i, total=len(due), quiet=True)
                res["schedule_id"] = s.get("id", "")
                results.append(res)
            out = {"ok": all(r.get("ok") for r in results), "total": len(due), "results": results}
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
    except Exception as e:
        print(json.dumps({"ok": False, "error": repr(e)[:300]}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": False, "error": "未知操作：" + str(act)}, ensure_ascii=False))
    return 2


def cmd_queue(args):
    """v5.1.0：持久化链接队列（导入/导出/优先级/出队）。"""
    import automation as auto
    act = getattr(args, "action", "list") or "list"
    try:
        if act == "list":
            items = auto.load_queue()
            print(json.dumps({"ok": True, "items": items, "total": len(items)}, ensure_ascii=False, indent=2))
            return 0
        if act == "add":
            items = auto.load_queue()
            items, item = auto.queue_add(items, {"url": getattr(args, "url", "") or "",
                                                 "priority": getattr(args, "priority", "") or "normal",
                                                 "title": getattr(args, "title", "") or ""})
            if not item:
                print(json.dumps({"ok": False, "error": "无效链接"}, ensure_ascii=False))
                return 2
            auto.save_queue(items)
            print(json.dumps({"ok": True, "item": item, "total": len(items)}, ensure_ascii=False, indent=2))
            return 0
        if act == "import":
            src = getattr(args, "file", "") or ""
            got = auto.import_links_file(src)
            items = auto.load_queue()
            added = 0
            for it in got:
                items, item = auto.queue_add(items, {"url": it["url"], "priority": it.get("priority") or "normal",
                                                     "title": it.get("title") or ""})
                if item:
                    added += 1
            auto.save_queue(items)
            print(json.dumps({"ok": True, "imported": added, "total": len(items)}, ensure_ascii=False))
            return 0
        if act == "export":
            dest = os.path.abspath(os.path.expanduser(getattr(args, "out", "") or "queue.csv"))
            n = auto.export_links_csv(dest, auto.load_queue())
            print(json.dumps({"ok": True, "exported": n, "file": dest}, ensure_ascii=False))
            return 0
        if act == "pop":
            items, item = auto.queue_pop_next(auto.load_queue())
            auto.save_queue(items)
            print(json.dumps({"ok": bool(item), "item": item, "remaining": len(items)}, ensure_ascii=False, indent=2))
            return 0 if item else 1
    except Exception as e:
        print(json.dumps({"ok": False, "error": repr(e)[:300]}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": False, "error": "未知操作：" + str(act)}, ensure_ascii=False))
    return 2


def cmd_import_links(args):
    """v5.1.0：读取 .csv/.txt/.url 清单并可选导出为标准 CSV。"""
    import automation as auto
    try:
        items = auto.import_links_file(getattr(args, "file", "") or "")
        if getattr(args, "out", ""):
            dest = os.path.abspath(os.path.expanduser(args.out))
            auto.export_links_csv(dest, items)
            print(json.dumps({"ok": True, "imported": len(items), "file": dest,
                              "items": items}, ensure_ascii=False, indent=2))
        else:
            print(json.dumps({"ok": True, "imported": len(items), "items": items}, ensure_ascii=False, indent=2))
        return 0
    except Exception as e:
        print(json.dumps({"ok": False, "error": repr(e)[:300]}, ensure_ascii=False))
        return 1


def cmd_export_records(args):
    import automation as auto
    import task_store
    try:
        recs = task_store.load_tasks(limit=5000)
        dest = os.path.abspath(os.path.expanduser(getattr(args, "out", "") or "records.csv"))
        n = auto.export_records_csv(dest, recs)
        print(json.dumps({"ok": True, "exported": n, "file": dest}, ensure_ascii=False))
        return 0
    except Exception as e:
        print(json.dumps({"ok": False, "error": repr(e)[:300]}, ensure_ascii=False))
        return 1


def build_parser():
    p = argparse.ArgumentParser(prog="vc_cli", description="缓存视频抓取软件命令行 / Video Cache Grabber CLI")
    sub = p.add_subparsers(dest="cmd")

    v = sub.add_parser("version", help="显示版本与支持的清晰度/编码")
    v.add_argument("--json", action="store_true")
    v.set_defaults(func=cmd_version)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-o", "--out", default="", help="输出目录（默认读取图形界面配置里的保存目录）")
    common.add_argument("-q", "--quality", default="", help="清晰度上限：best/2160/1440/1080/720/480/360/audio")
    common.add_argument("-c", "--codec", default="", help="编码偏好：auto/h264/h265/vp9/av1")
    common.add_argument("--custom-format", default="", help="自定义 yt-dlp 格式表达式（优先于 --quality/--codec）")
    common.add_argument("--format", default="", choices=["", "h264", "best"], help="兼容旧版：h264 优先 / best")
    common.add_argument("--playlist", action="store_true", help="允许下载合集/播放列表")
    common.add_argument("--live-minutes", type=int, default=None, help="直播录制分钟数（-1=录到结束，0=不录）")
    common.add_argument("--proxy-mode", default="", choices=["", "smart", "upstream", "direct"],
                        help="代理模式：smart 智能分流（默认配置）/ upstream 全部走上游 / direct 仅直连")

    f = sub.add_parser("formats", parents=[common], help="列出链接可用格式（不下载）")
    f.add_argument("url")
    f.set_defaults(func=cmd_formats)

    d = sub.add_parser("download", parents=[common], help="下载单个链接")
    d.add_argument("url")
    d.add_argument("--json", action="store_true")
    d.add_argument("--quiet", action="store_true")
    d.set_defaults(func=cmd_download)

    b = sub.add_parser("batch", parents=[common], help="从文本文件批量下载链接")
    b.add_argument("file", help="每行一个链接（# 开头为注释）")
    b.add_argument("--jobs", type=int, default=2, help="并发下载数（1-6，默认 2）")
    b.add_argument("--limit", type=int, default=0, help="最多处理前 N 条（0=全部）")
    b.add_argument("--priority", default="", help="优先列表文件（其中的链接先下载，其余按原顺序）")
    b.add_argument("--retries", type=int, default=0, help="每个失败链接额外重试次数（0-10）")
    b.add_argument("--report", default="", help="把批量结果写入 JSON 报告（可用 retry-failed 集中重试失败项）")
    b.add_argument("--quiet", action="store_true")
    b.set_defaults(func=cmd_batch)

    rf = sub.add_parser("retry-failed", parents=[common], help="读取 batch 的 JSON 报告并集中重试失败链接")
    rf.add_argument("report_file", help="batch --report 生成的 JSON 文件")
    rf.add_argument("--jobs", type=int, default=2, help="并发下载数（1-6，默认 2）")
    rf.add_argument("--limit", type=int, default=0, help="最多重试前 N 条（0=全部）")
    rf.add_argument("--retries", type=int, default=0, help="每个失败链接额外重试次数（0-10）")
    rf.add_argument("--report", default="", help="把本次重试结果写入新的 JSON 报告")
    rf.add_argument("--quiet", action="store_true")
    rf.set_defaults(func=cmd_retry_failed, priority="")

    m2 = sub.add_parser("media", parents=[common], help="非标准媒体适配：公众号文章/普通音乐页/图片图集")
    m2.add_argument("url")
    m2.set_defaults(func=cmd_media)

    # v5.1.0：多账号 / Cookie / 请求头管理
    acc = sub.add_parser("accounts", help="多账号与 Cookie/请求头管理（list/add/delete/import/export）")
    acc.add_argument("action", nargs="?", default="list", choices=["list", "add", "delete", "import", "export"])
    acc.add_argument("--id", default="", help="账号 ID（delete/export 使用）")
    acc.add_argument("--name", default="", help="账号名称")
    acc.add_argument("--domains", default="", help="适用域名，逗号分隔，如 bilibili.com,douyin.com")
    acc.add_argument("--cookie", default="", help="Cookie 字符串")
    acc.add_argument("--cookie-file", default="", help="从文件读取 Cookie（可配合 Netscape 导入）")
    acc.add_argument("--header", action="append", default=[], help="手动请求头，如 'Referer: https://...'（可多次）")
    acc.add_argument("--user-agent", default="", help="自定义 User-Agent")
    acc.add_argument("--note", default="", help="备注")
    acc.add_argument("--file", default="", help="导入的 Netscape cookies.txt 文件")
    acc.add_argument("-o", "--out", default="", help="导出文件路径（export）")
    acc.set_defaults(func=cmd_accounts)

    # v5.1.0：定时计划
    sch = sub.add_parser("schedules", help="定时下载计划（list/add/delete/run-due）")
    sch.add_argument("action", nargs="?", default="list", choices=["list", "add", "delete", "run-due"])
    sch.add_argument("--id", default="", help="计划 ID")
    sch.add_argument("--url", default="", help="下载链接")
    sch.add_argument("--at", default="", help="时间：HH:MM / YYYY-MM-DD HH:MM / ISO8601")
    sch.add_argument("--repeat", default="once", choices=["once", "daily", "weekly"])
    sch.add_argument("--weekday", type=int, default=None, help="每周几（0=周一 … 6=周日）")
    sch.add_argument("--priority", default="normal", choices=["high", "normal", "low"])
    sch.add_argument("--title", default="")
    sch.add_argument("--profile", default="", help="指定账号 ID")
    sch.add_argument("-o", "--out", default="", help="run-due 时的输出目录")
    sch.set_defaults(func=cmd_schedules)

    # v5.1.0：持久化队列
    qu = sub.add_parser("queue", help="持久化链接队列（list/add/import/export/pop）")
    qu.add_argument("action", nargs="?", default="list", choices=["list", "add", "import", "export", "pop"])
    qu.add_argument("--url", default="")
    qu.add_argument("--title", default="")
    qu.add_argument("--priority", default="normal", choices=["high", "normal", "low"])
    qu.add_argument("--file", default="")
    qu.add_argument("-o", "--out", default="")
    qu.set_defaults(func=cmd_queue)

    il = sub.add_parser("import-links", help="读取 .csv/.txt/.url 链接清单并可选导出标准 CSV")
    il.add_argument("file")
    il.add_argument("-o", "--out", default="")
    il.set_defaults(func=cmd_import_links)

    er = sub.add_parser("export-records", help="把任务中心记录导出为 CSV")
    er.add_argument("-o", "--out", default="records.csv")
    er.set_defaults(func=cmd_export_records)

    s = sub.add_parser("serve", help="启动本地 HTTP API 服务（默认仅监听 127.0.0.1）")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--token", default="", help="可选访问令牌（请求头 X-VCG-Token）")
    s.set_defaults(func=cmd_serve)

    m = sub.add_parser("mcp", help="以 MCP stdio 服务器运行（供 AI 客户端接入）")
    m.set_defaults(func=cmd_mcp)
    return p


def main(argv=None):
    p = build_parser()
    args = p.parse_args(argv)
    if not getattr(args, "cmd", None):
        p.print_help()
        return 0
    return int(args.func(args) or 0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)