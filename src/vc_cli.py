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
try:  # v5.3.0：与下载流程共用同一份 JS 运行时探测
    import ytdlp_runtime as _ytdlp_runtime
except Exception:
    _ytdlp_runtime = None


# v5.2.0：CLI 后处理参数 → 选项名（argparse dest, 选项名）
_CLI_POST_OPTS = [
    ("post_container", "container"), ("post_audio_only", "audio_only"),
    ("post_video_codec", "video_codec"), ("post_audio_codec", "audio_codec"),
    ("post_audio_bitrate", "audio_bitrate"), ("post_burn_subtitles", "burn_subtitles"),
    ("post_embed_subtitles", "embed_subtitles"), ("post_embed_cover", "embed_cover"),
    ("post_embed_metadata", "embed_metadata"), ("post_bili_danmaku", "bili_danmaku"),
    ("post_remove_source", "remove_source"), ("post_video_track", "video_track"),
    ("post_audio_track", "audio_track"), ("post_audio_lang", "audio_lang"),
    ("post_keep_all_audio", "keep_all_audio"), ("post_subtitle_tracks", "subtitle_tracks"),
    ("post_subtitle_lang", "subtitle_lang"), ("post_subtitle_extract", "subtitle_extract"),
    ("post_subtitle_convert", "subtitle_convert"), ("post_subtitle_style", "subtitle_style"),
    ("post_quality_mode", "quality_mode"), ("post_video_crf", "video_crf"),
    ("post_video_bitrate", "video_bitrate"), ("post_video_preset", "video_preset"),
    ("post_video_tune", "video_tune"), ("post_bit_depth", "bit_depth"),
    ("post_pix_fmt", "pix_fmt"), ("post_resolution", "resolution"), ("post_fps", "fps"),
    ("post_start_time", "start_time"), ("post_end_time", "end_time"),
    ("post_hardware_fallback", "hardware_fallback"), ("post_hdr_mode", "hdr_mode"),
    ("post_tonemap", "tonemap"), ("post_audio_channels", "audio_channels"),
    ("post_audio_sample_rate", "audio_sample_rate"), ("post_loudnorm", "loudnorm"),
    ("post_loudnorm_i", "loudnorm_i"), ("post_loudnorm_tp", "loudnorm_tp"),
    ("post_loudnorm_lra", "loudnorm_lra"), ("post_screenshots", "screenshots"),
    ("post_contact_sheet", "contact_sheet"), ("post_extract_cover", "extract_cover"),
    ("post_keep_chapters", "keep_chapters"), ("post_chapters_file", "chapters_file"),
    ("post_metadata_override", "metadata_override"), ("post_output_template", "output_template"),
    ("post_verify", "verify"),
]
_CLI_POST_BOOL = {
    "post_audio_only", "post_embed_subtitles", "post_embed_cover", "post_embed_metadata",
    "post_bili_danmaku", "post_remove_source", "post_keep_all_audio", "post_loudnorm",
    "post_contact_sheet", "post_extract_cover",
}
_CLI_POST_BOOL_OPTIONAL = {"post_hardware_fallback", "post_keep_chapters", "post_verify"}


def _add_post_args(parser):
    """给子命令追加 v5.2.0 专业后处理参数。未传的参数继承当前配置。"""
    g = parser.add_argument_group("post-processing (v5.2.0)")
    g.add_argument("--post-preset", default="", help="套用后处理预设名（内置：lossless/mp4-compatible/mobile-720p/audio-mp3/archive-mkv/hevc-compact 或自定义）")
    for dest, opt in _CLI_POST_OPTS:
        flag = "--" + dest.replace("_", "-")
        if dest == "post_burn_subtitles":
            g.add_argument(flag, dest=dest, default=None, metavar="SPEC",
                           help="硬字幕烧录：auto=自动外挂字幕 / 具体字幕文件路径 / 留空关闭")
        elif dest in _CLI_POST_BOOL or dest in _CLI_POST_BOOL_OPTIONAL:
            # 统一支持 --post-xxx / --no-post-xxx：套用预设后也能用显式参数把布尔开关关掉
            g.add_argument(flag, dest=dest, action=argparse.BooleanOptionalAction, default=None)
        elif dest in ("post_screenshots", "post_video_track"):
            g.add_argument(flag, dest=dest, type=int, default=None)
        elif dest in ("post_loudnorm_i", "post_loudnorm_tp", "post_loudnorm_lra"):
            g.add_argument(flag, dest=dest, type=float, default=None)
        else:
            g.add_argument(flag, dest=dest, default=None, metavar="VALUE")
    return parser


def _apply_post_args(args, cfg):
    try:
        import postprocess as pp
    except Exception as e:
        raise ValueError("后处理模块不可用：%r" % (e,))
    changed = False
    preset_name = str(getattr(args, "post_preset", "") or "").strip()
    if preset_name:
        try:
            out = pp.apply_preset_to_config(cfg, preset_name)
        except ValueError as e:
            raise ValueError(str(e))
        if out is None:
            raise ValueError("后处理预设不存在：%s" % preset_name)
        cfg = out
        changed = True
    # 显式参数覆盖预设里的同名字段
    for dest, opt in _CLI_POST_OPTS:
        val = getattr(args, dest, None)
        if val is not None:
            ck = [k for k, o in pp.CFG_TO_OPTION.items() if o == opt]
            if ck:
                cfg[ck[0]] = val
                # remove_source 同时写旧别名 post_remove_source：options_from_config 以别名为准，
                # 只写规范键会被 load_config 带入的旧别名默认值压掉（CLI --post-remove-source 失效）。
                if opt == "remove_source":
                    cfg["post_remove_source"] = val
                changed = True
    if changed:
        errs = pp.validate_options(pp.options_from_config(cfg))
        if errs:
            raise ValueError("后处理参数有误：" + "；".join(str(e) for e in errs[:6]))
        cfg.update(core._norm_postprocess_cfg(cfg))
    return cfg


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
        _lm = int(args.live_minutes)
        if _lm != -1 and not (0 <= _lm <= 180):
            raise ValueError("直播录制分钟数必须为 -1（不限时）、0（不录制）或 1–180")
        cfg["live_record_minutes"] = _lm
    if getattr(args, "proxy_mode", None):
        raw_pm = str(args.proxy_mode or "").strip()
        if not core._proxy_policy.is_valid_proxy_mode(raw_pm):
            raise ValueError("代理模式非法（可选：smart / upstream / direct）")
        cfg["proxy_mode"] = core._norm_proxy_mode(raw_pm)
    cfg = _apply_post_args(args, cfg)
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
    proxy = ""
    try:
        proxy, perr = core.resolve_link_proxy(url, cfg)
    except Exception as e:
        # v5.0.3：解析代理失败不能静默回退直连（尤其「全部走上游」模式）
        return None, "解析代理配置失败：%r" % (e,)
    if perr:
        return None, perr
    env = os.environ.copy()
    for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
               "NO_PROXY", "no_proxy"):
        env.pop(_k, None)
    try:
        import ssrf_guard as _ssrf
        _strict = bool(_ssrf.is_active() and not _ssrf.allow_private())
    except Exception:
        _strict = False

    def _run_with_proxy(proxy_arg):
        cmd = [core.PYTHON, "-m", "yt_dlp", "--dump-single-json", "--skip-download",
               "--no-playlist", "--no-warnings", "--encoding", "utf-8", "--socket-timeout", "20",
               "--proxy", proxy_arg]
        if _ytdlp_runtime is not None:
            try:
                cmd += _ytdlp_runtime.js_runtime_args(runtime_dir=core.RUNTIME)
            except Exception:
                pass
        cmd.append(url)
        return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                              text=True, encoding="utf-8", errors="replace", env=env)

    try:
        import proxy_transport
        if _strict:
            # P1-03：严格作用域下 yt-dlp 子进程必须经本地严格出口代理，不能自行解析 DNS/跟随重定向。
            try:
                with proxy_transport.strict_egress_proxy(proxy) as _strict_url:
                    r = _run_with_proxy(_strict_url)
            except ValueError as e:
                return None, "代理配置无效：%s" % (e,)
        else:
            # 显式传入 --proxy（无上游时为空串），避免 yt-dlp 隐式读取系统/环境代理；
            # A1：带凭据/SOCKS 代理经本地桥转成无凭据 127.0.0.1 地址，凭据不进 argv
            try:
                _proxy_arg, _release_proxy = proxy_transport.acquire_subprocess_proxy_url(proxy)
            except ValueError as e:
                return None, "代理配置无效：%s" % (e,)
            except Exception:
                _proxy_arg, _release_proxy = proxy, (lambda: None)
            try:
                r = _run_with_proxy(_proxy_arg)
            finally:
                try:
                    _release_proxy()
                except Exception:
                    pass
    except Exception as e:
        return None, "解析超时或执行失败：%r" % (e,)
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip().splitlines()
        return None, (detail[-1] if detail else "yt-dlp 解析失败")[:300]
    try:
        data = json.loads((r.stdout or "").strip().splitlines()[-1])
    except Exception as e:
        return None, "解析 yt-dlp 输出失败：%r" % (e,)
    if not isinstance(data, dict):
        return None, "yt-dlp 输出不是 JSON 对象"
    return data, ""


def cmd_formats(args):
    try:
        cfg = _build_cfg(args)
    except ValueError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 2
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
    try:
        proxy, perr = core.resolve_link_proxy(args.url, cfg)
    except Exception as e:
        proxy, perr = "", "解析代理配置失败：%r" % (e,)
    if perr:
        print(json.dumps({"ok": False, "error": perr}, ensure_ascii=False, indent=2))
        return 1
    hdr = {"Referer": args.url}
    try:
        prof = core._link_auth_profile(args.url, cfg)
        if prof:
            import auth_profiles as ap
            hdr.update(ap.headers_for(prof, url=args.url))
    except Exception:
        pass
    try:
        ck = core._link_cookie_header_cfg(args.url, cfg)
        if ck:
            hdr["Cookie"] = ck
    except Exception:
        pass
    res = alt_media.fetch_and_extract(args.url, headers=hdr, proxy=proxy)
    if not res.get("ok") and not res.get("items"):
        out = {"ok": False, "kind": res.get("kind"), "error": res.get("error")}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 1
    ff = core.FFMPEG if os.path.isfile(core.FFMPEG) else ""
    files, err = alt_media.download_media(res, cfg["link_dir"], headers=hdr, proxy=proxy, ffmpeg_path=ff)
    notes = []
    for item in files:
        if not isinstance(item, dict) or str(item.get("type") or "") == "image":
            continue
        fp = str(item.get("file") or "")
        if not fp or not os.path.isfile(fp):
            continue
        new_fp, note = core._apply_link_postprocess(fp, args.url, cfg)
        if new_fp:
            item["file"] = new_fp
        if note:
            notes.append(note)
    out = {"ok": bool(files), "kind": res.get("kind"), "title": res.get("title"),
           "total_items": len(res.get("items") or []), "files": files, "error": err}
    if notes:
        out["notes"] = notes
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
            cfg = _build_cfg(args)
            os.makedirs(cfg["link_dir"], exist_ok=True)
            import ssrf_guard as _ssrf
            import async_tasks as _at

            def _schedule_validator(s):
                # P2-01：桌面用户手工创建的计划没有 ssrf_strict，按本地/局域网兼容策略
                # 放行；API/MCP 创建的严格计划仍按 allow_private=False 严格校验。
                _u = str((s or {}).get("url") or "")
                _strict = bool((s or {}).get("ssrf_strict"))
                return _ssrf.url_error(_u, allow_private=not _strict,
                                       strict_dns=_strict) or ""

            rejected = []
            # 校验在 collect_due_schedules 消费计划（写 last_run/禁用一次性计划）之前完成；
            # 被拒绝的计划原样保留，不误杀也不永久消耗。
            due = auto.collect_due_schedules(validator=_schedule_validator, rejected=rejected)
            results = []
            for rj in rejected:
                s = (rj or {}).get("schedule") or {}
                _u = str(s.get("url") or "")
                results.append({"ok": False, "error": "url blocked: " + str((rj or {}).get("error") or "blocked"),
                                "schedule_id": s.get("id", ""),
                                "url": _at.redact_url(_u)})
            total = len(due) + len(rejected)
            for i, s in enumerate(due):
                _u = str(s.get("url") or "")
                cfg_s = cfg
                if str(s.get("profile") or "").strip():
                    cfg_s = dict(cfg)
                    cfg_s["active_account_profile"] = str(s["profile"]).strip()
                # P1-03：严格计划实际执行时进入严格 SSRF 作用域，保证网关/子进程出口一致。
                if s.get("ssrf_strict"):
                    with _ssrf.scope(allow_private=False):
                        res = _download_one(_u, cfg_s, index=i, total=len(due), quiet=True)
                else:
                    res = _download_one(_u, cfg_s, index=i, total=len(due), quiet=True)
                res["schedule_id"] = s.get("id", "")
                results.append(res)
            all_ok = all(r.get("ok") for r in results) if results else True
            out = {"ok": all_ok, "total": total, "results": results}
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0 if all_ok else 1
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
            items, item = auto.queue_add_item({"url": getattr(args, "url", "") or "",
                                               "priority": getattr(args, "priority", "") or "normal",
                                               "title": getattr(args, "title", "") or ""})
            if not item:
                print(json.dumps({"ok": False, "error": "无效链接"}, ensure_ascii=False))
                return 2
            print(json.dumps({"ok": True, "item": item, "total": len(items)}, ensure_ascii=False, indent=2))
            return 0
        if act == "import":
            src = getattr(args, "file", "") or ""
            got = auto.import_links_file(src)
            added = [0]
            def _add_many(items):
                cur = list(items)
                for it in got:
                    cur, item = auto.queue_add(cur, {"url": it["url"],
                                                     "priority": it.get("priority") or "normal",
                                                     "title": it.get("title") or ""})
                    if item:
                        added[0] += 1
                return cur
            items, _ = auto.update_queue(_add_many)
            print(json.dumps({"ok": True, "imported": added[0], "total": len(items)}, ensure_ascii=False))
            return 0
        if act == "export":
            dest = os.path.abspath(os.path.expanduser(getattr(args, "out", "") or "queue.csv"))
            n = auto.export_links_csv(dest, auto.load_queue())
            print(json.dumps({"ok": True, "exported": n, "file": dest}, ensure_ascii=False))
            return 0
        if act == "pop":
            items, item = auto.queue_pop_item()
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


def cmd_post_presets(args):
    """v5.2.0：后处理预设管理（list/show/save/delete）。"""
    import postprocess as pp
    act = getattr(args, "action", "list") or "list"
    name = str(getattr(args, "name", "") or "").strip()
    try:
        if act == "list":
            items = pp.list_presets()
            out = {}
            for k, v in items.items():
                out[k] = {"builtin": bool(v.get("builtin")),
                          "options": v.get("options") if getattr(args, "verbose", False) else None}
                if out[k]["options"] is None:
                    out[k].pop("options")
            print(json.dumps({"ok": True, "presets": out, "total": len(out)}, ensure_ascii=False, indent=2))
            return 0
        if act == "show":
            if not name:
                print(json.dumps({"ok": False, "error": "需要 --name"}, ensure_ascii=False)); return 2
            preset = pp.get_preset(name)
            if preset is None:
                print(json.dumps({"ok": False, "error": "预设不存在", "name": name}, ensure_ascii=False)); return 1
            print(json.dumps({"ok": True, "name": name, "builtin": name in pp.BUILTIN_PRESETS,
                              "options": preset}, ensure_ascii=False, indent=2))
            return 0
        if act == "save":
            if not name:
                print(json.dumps({"ok": False, "error": "需要 --name"}, ensure_ascii=False)); return 2
            base_raw = {}
            fj = str(getattr(args, "from_json", "") or "").strip()
            if fj:
                with open(os.path.abspath(os.path.expanduser(fj)), "r", encoding="utf-8-sig") as f:
                    base_raw = json.load(f)
                if not isinstance(base_raw, dict):
                    raise ValueError("--from-json 文件必须是 JSON 对象")
            explicit = {}
            for dest, opt in _CLI_POST_OPTS:
                val = getattr(args, dest, None)
                if val is not None:
                    explicit[opt] = val
            if not base_raw and not explicit:
                print(json.dumps({"ok": False, "error": "需要至少一个后处理参数或 --from-json"}, ensure_ascii=False)); return 2
            if isinstance(base_raw.get("options"), dict):
                # 兼容直接保存 post-presets show 的输出 {"name":..., "options": {...}}
                base_raw = dict(base_raw["options"])
            mapped = {}
            bad_keys = []
            for k, v in base_raw.items():
                opt = pp.option_key_for(k)
                if not opt:
                    bad_keys.append(str(k))
                    continue
                mapped[opt] = v
            if bad_keys:
                raise ValueError("未知后处理选项：" + "、".join(bad_keys[:6]))
            # 命令行显式参数优先级最高（覆盖 JSON 里同义别名）
            mapped.update(explicit)
            errs = pp.validate_options(mapped)
            if errs:
                print(json.dumps({"ok": False, "error": "；".join(errs[:6])}, ensure_ascii=False)); return 2
            saved = pp.save_preset(name, mapped)
            print(json.dumps({"ok": True, "name": name, "file": saved}, ensure_ascii=False, indent=2))
            return 0
        if act == "delete":
            if not name:
                print(json.dumps({"ok": False, "error": "需要 --name"}, ensure_ascii=False)); return 2
            ok = pp.delete_preset(name)
            print(json.dumps({"ok": bool(ok), "name": name}, ensure_ascii=False))
            return 0 if ok else 1
        print(json.dumps({"ok": False, "error": "未知操作：" + str(act)}, ensure_ascii=False))
        return 2
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)[:400]}, ensure_ascii=False))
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
    common.add_argument("--proxy-mode", default="",
                        help="代理模式：smart/auto/智能、upstream/global/全部走上游、direct/直连（支持别名，非法值由下载前校验拒绝）")
    post_args = argparse.ArgumentParser(add_help=False)
    _add_post_args(post_args)

    f = sub.add_parser("formats", parents=[common], help="列出链接可用格式（不下载）")
    f.add_argument("url")
    f.set_defaults(func=cmd_formats)

    d = sub.add_parser("download", parents=[common, post_args], help="下载单个链接")
    d.add_argument("url")
    d.add_argument("--json", action="store_true")
    d.add_argument("--quiet", action="store_true")
    d.set_defaults(func=cmd_download)

    b = sub.add_parser("batch", parents=[common, post_args], help="从文本文件批量下载链接")
    b.add_argument("file", help="每行一个链接（# 开头为注释）")
    b.add_argument("--jobs", type=int, default=2, help="并发下载数（1-6，默认 2）")
    b.add_argument("--limit", type=int, default=0, help="最多处理前 N 条（0=全部）")
    b.add_argument("--priority", default="", help="优先列表文件（其中的链接先下载，其余按原顺序）")
    b.add_argument("--retries", type=int, default=0, help="每个失败链接额外重试次数（0-10）")
    b.add_argument("--report", default="", help="把批量结果写入 JSON 报告（可用 retry-failed 集中重试失败项）")
    b.add_argument("--quiet", action="store_true")
    b.set_defaults(func=cmd_batch)

    rf = sub.add_parser("retry-failed", parents=[common, post_args], help="读取 batch 的 JSON 报告并集中重试失败链接")
    rf.add_argument("report_file", help="batch --report 生成的 JSON 文件")
    rf.add_argument("--jobs", type=int, default=2, help="并发下载数（1-6，默认 2）")
    rf.add_argument("--limit", type=int, default=0, help="最多重试前 N 条（0=全部）")
    rf.add_argument("--retries", type=int, default=0, help="每个失败链接额外重试次数（0-10）")
    rf.add_argument("--report", default="", help="把本次重试结果写入新的 JSON 报告")
    rf.add_argument("--quiet", action="store_true")
    rf.set_defaults(func=cmd_retry_failed, priority="")

    m2 = sub.add_parser("media", parents=[common, post_args], help="非标准媒体适配：公众号文章/普通音乐页/图片图集")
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

    # v5.2.0：高级后处理预设管理
    pp = sub.add_parser("post-presets", parents=[post_args],
                        help="后处理预设管理（list/show/save/delete；内置：lossless/mp4-compatible/mobile-720p/audio-mp3/archive-mkv/hevc-compact）")
    pp.add_argument("action", nargs="?", default="list", choices=["list", "show", "save", "delete"])
    pp.add_argument("--name", default="", help="预设名称（save/show/delete 必填）")
    pp.add_argument("--from-json", default="", help="save 时从 JSON 文件读取选项字典")
    pp.add_argument("--verbose", action="store_true", help="list 时输出每个预设的完整选项")
    pp.set_defaults(func=cmd_post_presets)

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