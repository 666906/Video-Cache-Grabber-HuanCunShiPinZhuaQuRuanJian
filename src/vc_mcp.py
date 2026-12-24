# -*- coding: utf-8 -*-
"""MCP stdio 服务器（v5.0.0）：把缓存视频抓取软件的查询/下载能力暴露给 AI 客户端。

启动：python src/vc_cli.py mcp  （或直接 python src/vc_mcp.py）
传输：MCP stdio，每行一条 JSON-RPC 2.0（兼容旧式 Content-Length 帧头输入）。
工具：
  vcg_version  -> 版本与清晰度/编码选项
  vcg_formats  -> 探测链接可用格式
  vcg_download -> 下载一个链接（复用 run_link_download，同一套站点适配/代理/Cookie 策略）
  vcg_tasks    -> 读取任务中心最近任务
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import app_core as core  # noqa: E402
import async_tasks  # noqa: E402
import format_policy as fmtp  # noqa: E402
import ssrf_guard  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")

_TOOLS = [
    {
        "name": "vcg_version",
        "description": "返回缓存视频抓取软件版本号与支持的清晰度/编码选项。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "vcg_formats",
        "description": "探测一个视频链接有哪些可用清晰度/编码格式（只解析，不下载；需要 yt-dlp 的站点）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "视频页面 URL"},
                "proxy_mode": {"type": "string", "enum": ["smart", "upstream", "direct"], "description": "代理模式（可选）"},
                "account_profile": {"type": "string", "description": "账号档案 id（可选）"},
            },
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vcg_download",
        "description": "用缓存视频抓取软件下载一个链接（默认同步阻塞直到完成；传 background:true 立即返回 task_id，用 vcg_task 查询/取消）。支持清晰度上限、编码偏好、仅音频、合集、直播录制时长。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "out_dir": {"type": "string", "description": "保存目录；省略则用软件当前配置"},
                "quality": {"type": "string", "enum": list(fmtp.QUALITY_CHOICES)},
                "codec": {"type": "string", "enum": list(fmtp.CODEC_CHOICES)},
                "custom_format": {"type": "string", "description": "自定义 yt-dlp -f 表达式（可选）"},
                "playlist": {"type": "boolean", "description": "是否允许合集/播放列表"},
                "live_minutes": {"type": "integer", "description": "直播录制分钟数；-1 录到结束，0 不录"},
                "proxy_mode": {"type": "string", "enum": ["smart", "upstream", "direct"], "description": "代理模式（可选）"},
                "account_profile": {"type": "string", "description": "账号档案 id（可选）"},
                "post_preset": {"type": "string", "description": "v5.2.0 后处理预设名（lossless/mp4-compatible/mobile-720p/audio-mp3/archive-mkv/hevc-compact 或自定义）"},
                "postprocess": {"type": "object", "description": "v5.2.0 后处理选项覆盖（如 {resolution:'720p', video_codec:'h265', video_crf:'24', subtitle_lang:'zh', loudnorm:true}）"},
                "background": {"type": "boolean", "description": "true 时立即返回 task_id，不阻塞 MCP 会话；用 vcg_task 查询进度或取消"},
                "reveal": {"type": "boolean", "description": "默认脱敏签名 URL/路径/错误文本；显式 true 才返回原文"},
            },
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vcg_task",
        "description": "查询或取消 background 下载任务（B3）：传入 task_id；cancel:true 请求取消；默认脱敏源 URL 与文件路径，reveal:true 可还原。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "cancel": {"type": "boolean"},
                "action": {"type": "string", "enum": ["get", "cancel"]},
                "reveal": {"type": "boolean"},
            },
            "required": ["task_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vcg_post_presets",
        "description": "v5.2.0 后处理预设管理：list 列出内置/自定义预设；show 查看预设；save 保存自定义预设；delete 删除自定义预设。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "show", "save", "delete"]},
                "name": {"type": "string"},
                "options": {"type": "object", "description": "save 时的选项字典（支持选项名或 post_* 配置键）"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vcg_tasks",
        "description": "读取任务中心最近任务（只读）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                "status": {"type": "string", "description": "可选状态过滤：failed/saved/downloading 等"},
                "reveal": {"type": "boolean", "description": "默认脱敏签名 URL 与完整路径；本机显式传 true 才返回原文"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vcg_accounts",
        "description": "多账号/Cookie/请求头管理（v5.1.0）：list 列出脱敏账号；add 添加账号（name/domains/cookie/headers）；delete 按 id 删除。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "add", "delete"]},
                "id": {"type": "string"},
                "name": {"type": "string"},
                "domains": {"type": "string", "description": "适用域名，逗号分隔"},
                "cookie": {"type": "string", "description": "Cookie 字符串（明文，仅本机保存）"},
                "headers": {"type": "object", "description": "手动请求头键值"},
                "user_agent": {"type": "string"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vcg_schedules",
        "description": "定时下载计划（v5.1.0）：list/add/delete。add 需要 url 与 at（HH:MM / YYYY-MM-DD HH:MM / ISO8601）及 repeat(once/daily/weekly)。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "add", "delete"]},
                "id": {"type": "string"},
                "url": {"type": "string"},
                "at": {"type": "string"},
                "repeat": {"type": "string", "enum": ["once", "daily", "weekly"]},
                "weekday": {"type": "integer", "minimum": 0, "maximum": 6},
                "priority": {"type": "string", "enum": ["high", "normal", "low"]},
                "title": {"type": "string"},
                "profile": {"type": "string"},
                "reveal": {"type": "boolean", "description": "默认脱敏 URL/标题；显式 true 才返回原文"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vcg_queue",
        "description": "持久化链接队列（v5.1.0）：list/add/pop。按 high/normal/low 优先级出队。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "add", "pop"]},
                "url": {"type": "string"},
                "priority": {"type": "string", "enum": ["high", "normal", "low"]},
                "title": {"type": "string"},
                "reveal": {"type": "boolean", "description": "默认脱敏 URL/标题；显式 true 才返回原文"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vcg_config",
        "description": "读取或更新轻量运行设置（全局限速/并发/后处理/直播增强/自动重试）。action=get 读取，action=set 按 values 更新（保存前校验）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["get", "set"]},
                "values": {"type": "object", "description": "要更新的设置键值，如 {global_rate_limit_kb: 2048, post_audio_only: true}"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
]


def _text_result(text, is_error=False):
    return {"content": [{"type": "text", "text": str(text)}], "isError": bool(is_error)}


def _as_bool(value, default=False):
    """严格布尔解析：避免 LLM/客户端把 "false" 字符串传给 bool() 被误判为 True。

    与 task_store 的严格布尔归一保持一致：布尔/0-1/常见中英文真值字符串之外
    一律按默认值（脱敏等安全默认取 False）处理，不接受其它类型隐式转真。
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("1", "true", "yes", "on", "是", "开启"):
            return True
        if s in ("0", "false", "no", "off", "", "否", "关闭"):
            return False
    return default


def _arg_bool(args, key, default=False):
    return _as_bool((args or {}).get(key), default)


def _cfg_from_args(args):
    cfg = dict(core.load_config())
    args = args if isinstance(args, dict) else {}
    if args.get("out_dir"):
        cfg["link_dir"] = os.path.abspath(os.path.expanduser(str(args["out_dir"])[:1000]))
    if args.get("quality"):
        cfg["video_quality"] = fmtp.norm_quality(args["quality"])
    if args.get("codec"):
        cfg["video_codec"] = fmtp.norm_codec(args["codec"])
    if args.get("custom_format"):
        cf = fmtp.norm_custom_format(args["custom_format"])
        if not cf:
            raise ValueError("自定义格式表达式非法")
        cfg["custom_format"] = cf
    if _arg_bool(args, "playlist"):
        cfg["link_playlist"] = True
    if args.get("live_minutes") is not None:
        try:
            _lm = int(args["live_minutes"])
        except Exception:
            raise ValueError("live_minutes 必须为 -1 或 0–180 的整数")
        if _lm != -1 and not (0 <= _lm <= 180):
            raise ValueError("live_minutes 必须为 -1 或 0–180 的整数")
        cfg["live_record_minutes"] = _lm
    if str(args.get("proxy_mode") or "").strip():
        _pm = str(args.get("proxy_mode")).strip()
        if not core._proxy_policy.is_valid_proxy_mode(_pm):
            raise ValueError("代理模式非法（可选：smart/upstream/direct）")
        cfg["proxy_mode"] = core._norm_proxy_mode(_pm)
    if str(args.get("account_profile") or args.get("active_account_profile") or "").strip():
        cfg["active_account_profile"] = str(args.get("account_profile") or args.get("active_account_profile")).strip()[:64]
    try:
        import postprocess as pp
    except Exception:
        pp = None
    if pp is not None:
        changed = False
        pn = str(args.get("post_preset") or "").strip()
        if pn:
            out = pp.apply_preset_to_config(cfg, pn)
            if out is None:
                raise ValueError("后处理预设不存在：" + pn)
            cfg = out
            cfg["post_preset"] = pn
            changed = True
        pin = args.get("postprocess")
        if isinstance(pin, dict):
            cur = pp.options_from_config(cfg)
            bad = []
            for k, v in pin.items():
                opt = pp.option_key_for(k)
                if not opt:
                    bad.append(str(k))
                    continue
                cur[opt] = v
            if bad:
                raise ValueError("未知后处理选项：" + "、".join(bad[:6]))
            errs = pp.validate_options(cur)
            if errs:
                raise ValueError("后处理参数有误：" + "；".join(str(e) for e in errs[:6]))
            cfg.update(pp.config_from_options(pp.normalize_options(cur, env={})))
            changed = True
        if changed:
            errs = pp.validate_options(pp.options_from_config(cfg))
            if errs:
                raise ValueError("后处理参数有误：" + "；".join(str(e) for e in errs[:6]))
            cfg.update(core._norm_postprocess_cfg(cfg))
    return cfg


def _url_error(url):
    return ssrf_guard.url_error(str(url or "").strip(), allow_private=False, strict_dns=True)


def call_tool(name, args):
    with ssrf_guard.scope(allow_private=False):
        return _call_tool_impl(name, args)


def _call_tool_impl(name, args):
    import vc_cli
    args = args if isinstance(args, dict) else {}
    if name == "vcg_version":
        return _text_result(json.dumps({
            "version": core.APP_VERSION, "has_ytdlp": bool(core.has_ytdlp()),
            "quality_choices": list(fmtp.QUALITY_CHOICES),
            "codec_choices": list(fmtp.CODEC_CHOICES),
        }, ensure_ascii=False))
    if name == "vcg_formats":
        url = str(args.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            return _text_result("invalid url", True)
        _ue = _url_error(url)
        if _ue:
            return _text_result(json.dumps({"ok": False, "error": _ue}, ensure_ascii=False), True)
        try:
            cfg = _cfg_from_args(args)
        except ValueError as e:
            return _text_result(str(e), True)
        data, err = vc_cli._probe_url(url, cfg)
        if err:
            return _text_result(json.dumps({"ok": False, "error": err}, ensure_ascii=False), True)
        fmts = [{"format_id": f.get("format_id"), "ext": f.get("ext"), "height": f.get("height"),
                 "width": f.get("width"), "vcodec": f.get("vcodec"), "acodec": f.get("acodec"),
                 "tbr": f.get("tbr"), "filesize": f.get("filesize") or f.get("filesize_approx")}
                for f in (data.get("formats") or []) if isinstance(f, dict)]
        fmts.sort(key=lambda x: ((x.get("height") or 0), (x.get("tbr") or 0)), reverse=True)
        return _text_result(json.dumps({"ok": True, "title": data.get("title") or "",
                                        "site": data.get("extractor_key") or "",
                                        "formats": fmts}, ensure_ascii=False))
    if name == "vcg_download":
        url = str(args.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            return _text_result("invalid url", True)
        _ue = _url_error(url)
        if _ue:
            return _text_result(json.dumps({"ok": False, "error": _ue}, ensure_ascii=False), True)
        reveal = _arg_bool(args, "reveal")
        try:
            cfg = _cfg_from_args(args)
        except ValueError as e:
            return _text_result(str(e), True)
        os.makedirs(cfg["link_dir"], exist_ok=True)
        if _arg_bool(args, "background"):
            try:
                task = async_tasks.start_download_task(url, cfg, reveal=reveal)
            except RuntimeError as e:
                return _text_result(json.dumps({"ok": False, "error": str(e)[:200]}, ensure_ascii=False), True)
            return _text_result(json.dumps({"ok": True, "async": True, "task_id": task["task_id"],
                                            "status": task["status"], "task": task}, ensure_ascii=False))
        # R6：MCP 同步下载与 API/异步任务共享全局下载并发槽，避免绕过上限。
        if not async_tasks.DOWNLOAD_SLOTS.acquire(blocking=False):
            return _text_result(json.dumps({"ok": False,
                                            "error": "too many concurrent downloads (max 2)"},
                                           ensure_ascii=False), True)
        t0 = time.time()
        try:
            ok, msg, fp = core.run_link_download(url, cfg)
        except Exception as e:
            err_s = repr(e)[:300]
            if not reveal:
                err_s = async_tasks.redact_text(err_s)
            return _text_result(json.dumps({"ok": False, "error": err_s}, ensure_ascii=False), True)
        finally:
            async_tasks.DOWNLOAD_SLOTS.release()
        msg_s = str(msg or "")[:500]
        fp_s = str(fp or "")
        if not reveal:
            msg_s = async_tasks.redact_text(msg_s)
            fp_s = async_tasks.redact_path(fp_s)
        return _text_result(json.dumps({"ok": bool(ok), "message": msg_s,
                                        "file": fp_s, "elapsed": round(time.time() - t0, 2)},
                                       ensure_ascii=False), not bool(ok))
    if name == "vcg_task":
        tid = str(args.get("task_id") or "").strip()
        if not tid:
            return _text_result(json.dumps({"ok": False, "error": "task_id required"}, ensure_ascii=False), True)
        act = str(args.get("action") or "").strip().lower()
        reveal = _arg_bool(args, "reveal")
        if _arg_bool(args, "cancel") or act == "cancel":
            task = async_tasks.cancel_task(tid, reveal=reveal)
        else:
            task = async_tasks.get_task(tid, reveal=reveal)
        if task is None:
            return _text_result(json.dumps({"ok": False, "error": "task not found"}, ensure_ascii=False), True)
        return _text_result(json.dumps({"ok": True, "task": task}, ensure_ascii=False))
    if name == "vcg_accounts":
        import auth_profiles as ap
        act = str(args.get("action") or "list")
        if act == "list":
            items = [ap.redact_profile(p) for p in ap.load_profiles()]
            return _text_result(json.dumps({"ok": True, "profiles": items}, ensure_ascii=False))
        if act == "add":
            prof = ap.add_profile({"name": args.get("name", ""), "domains": args.get("domains", ""),
                                   "cookie": args.get("cookie", ""), "headers": args.get("headers") or {},
                                   "user_agent": args.get("user_agent", "")})
            return _text_result(json.dumps({"ok": True, "profile": ap.redact_profile(prof)}, ensure_ascii=False))
        if act == "delete":
            ok = ap.delete_profile(str(args.get("id") or ""))
            return _text_result(json.dumps({"ok": bool(ok)}, ensure_ascii=False), not ok)
        return _text_result(json.dumps({"ok": False, "error": "unknown action"}, ensure_ascii=False), True)
    if name == "vcg_schedules":
        import automation as auto
        act = str(args.get("action") or "list")
        reveal = _arg_bool(args, "reveal")
        if act == "list":
            items = [async_tasks.redact_task_record(x, reveal) for x in auto.load_schedules()]
            return _text_result(json.dumps({"ok": True, "schedules": items}, ensure_ascii=False))
        if act == "add":
            _ue = _url_error(args.get("url") or "")
            if _ue:
                return _text_result(json.dumps({"ok": False, "error": _ue}, ensure_ascii=False), True)
            raw = {k: args.get(k) for k in ("url", "at", "repeat", "priority", "title", "profile") if k in args}
            if args.get("weekday") is not None:
                raw["weekday"] = args["weekday"]
            s = auto.add_schedule(raw, strict_ssrf=True)
            return _text_result(json.dumps({"ok": True, "schedule": async_tasks.redact_task_record(s, reveal)},
                                           ensure_ascii=False))
        if act == "delete":
            ok = auto.delete_schedule(str(args.get("id") or ""))
            return _text_result(json.dumps({"ok": bool(ok)}, ensure_ascii=False), not ok)
        return _text_result(json.dumps({"ok": False, "error": "unknown action"}, ensure_ascii=False), True)
    if name == "vcg_queue":
        import automation as auto
        act = str(args.get("action") or "list")
        reveal = _arg_bool(args, "reveal")
        if act == "list":
            items = [async_tasks.redact_task_record(x, reveal) for x in auto.load_queue()]
            return _text_result(json.dumps({"ok": True, "items": items}, ensure_ascii=False))
        if act == "add":
            _ue = _url_error(args.get("url") or "")
            if _ue:
                return _text_result(json.dumps({"ok": False, "error": _ue}, ensure_ascii=False), True)
            items, item = auto.queue_add_item({"url": args.get("url", ""),
                                               "priority": args.get("priority", "normal"),
                                               "title": args.get("title", "")},
                                              strict_ssrf=True)
            if not item:
                return _text_result(json.dumps({"ok": False, "error": "invalid url"}, ensure_ascii=False), True)
            return _text_result(json.dumps({"ok": True, "item": async_tasks.redact_task_record(item, reveal)},
                                           ensure_ascii=False))
        if act == "pop":
            items, item = auto.queue_pop_item()
            out_item = async_tasks.redact_task_record(item, reveal) if item else None
            return _text_result(json.dumps({"ok": bool(item), "item": out_item}, ensure_ascii=False), not bool(item))
        return _text_result(json.dumps({"ok": False, "error": "unknown action"}, ensure_ascii=False), True)
    if name == "vcg_post_presets":
        import postprocess as pp
        act = str(args.get("action") or "list").strip().lower()
        pname = str(args.get("name") or "").strip()
        try:
            if act == "list":
                raw = pp.list_presets()
                items = [{"name": k, "builtin": bool((v or {}).get("builtin"))} for k, v in raw.items()]
                return _text_result(json.dumps({"ok": True, "presets": items, "total": len(items)}, ensure_ascii=False))
            if act == "show":
                preset = pp.get_preset(pname)
                if preset is None:
                    return _text_result(json.dumps({"ok": False, "error": "preset not found", "name": pname}, ensure_ascii=False), True)
                return _text_result(json.dumps({"ok": True, "name": pname, "builtin": pname in pp.BUILTIN_PRESETS,
                                                "options": preset}, ensure_ascii=False))
            if act == "save":
                opts_in = args.get("options") if isinstance(args.get("options"), dict) else {}
                if not opts_in and isinstance(args.get("payload"), dict):
                    opts_in = args["payload"]
                cur = {}
                bad = []
                for k, v in opts_in.items():
                    opt = pp.option_key_for(k)
                    if not opt:
                        bad.append(str(k))
                        continue
                    cur[opt] = v
                if bad:
                    return _text_result(json.dumps({"ok": False, "error": "未知后处理选项：" + "、".join(bad[:6])},
                                                   ensure_ascii=False), True)
                errs = pp.validate_options(cur)
                if errs:
                    return _text_result(json.dumps({"ok": False, "error": "；".join(errs[:6])}, ensure_ascii=False), True)
                fp = pp.save_preset(pname, cur)
                return _text_result(json.dumps({"ok": True, "name": pname, "file": fp}, ensure_ascii=False))
            if act == "delete":
                ok = pp.delete_preset(pname)
                return _text_result(json.dumps({"ok": bool(ok), "name": pname}, ensure_ascii=False), not ok)
        except Exception as e:
            return _text_result(json.dumps({"ok": False, "error": str(e)[:300]}, ensure_ascii=False), True)
        return _text_result(json.dumps({"ok": False, "error": "unknown action"}, ensure_ascii=False), True)
    if name == "vcg_config":
        act = str(args.get("action") or "get")
        try:
            import postprocess as pp
        except Exception:
            pp = None
        allowed = {"global_rate_limit_kb", "max_concurrent_tasks", "link_format", "video_quality",
                   "video_codec", "custom_format", "proxy_mode", "post_preset",
                   "live_merge_segments", "live_record_chat", "live_replay_fallback",
                   "auto_resume_failed", "auto_resume_max", "active_account_profile"}
        if pp is not None:
            allowed |= set(pp.CFG_TO_OPTION.keys()) | {"post_remove_source"}
        cfg = core.load_config()
        if act == "get":
            out_cfg = {k: cfg.get(k) for k in sorted(allowed)}
            for k in ("burn_subtitles", "chapters_file"):
                v = out_cfg.get(k)
                if isinstance(v, str) and v.strip() and v.strip().lower() != "auto":
                    out_cfg[k] = os.path.basename(v.replace("\\", "/"))
            return _text_result(json.dumps({"ok": True, "config": out_cfg}, ensure_ascii=False))
        if act == "set":
            vals = args.get("values") if isinstance(args.get("values"), dict) else {}

            def _apply_cfg(c):
                if pp is not None and str(vals.get("post_preset") or "").strip():
                    _pn = str(vals.get("post_preset")).strip()
                    out = pp.apply_preset_to_config(c, _pn)
                    if out is None:
                        raise ValueError("preset not found")
                    c = out
                    c["post_preset"] = _pn
                for k in list(vals.keys()):
                    if k in allowed and k != "post_preset":
                        c[k] = vals[k]
                        if k in ("remove_source", "post_remove_source"):
                            c["remove_source"] = vals[k]
                            c["post_remove_source"] = vals[k]
                errs = core.validate_config(c)
                if errs:
                    raise ValueError("; ".join(errs)[:400])
                return c
            try:
                cfg = core.update_config(_apply_cfg)
            except ValueError as e:
                return _text_result(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False), True)
            try:
                core.save_runtime_settings(cfg)
            except Exception:
                pass
            return _text_result(json.dumps({"ok": True, "saved": sorted(k for k in vals if k in allowed)},
                                           ensure_ascii=False))
        return _text_result(json.dumps({"ok": False, "error": "unknown action"}, ensure_ascii=False), True)
    if name == "vcg_tasks":
        try:
            limit = max(1, min(200, int(args.get("limit") or 30)))
        except Exception:
            limit = 30
        import task_store
        reveal = _arg_bool(args, "reveal")
        tasks = task_store.load_tasks(limit=limit, status=str(args.get("status") or ""))
        tasks = [async_tasks.redact_task_record(t, reveal) for t in tasks]
        return _text_result(json.dumps({"ok": True, "tasks": tasks}, ensure_ascii=False))
    return _text_result("unknown tool: " + str(name), True)


def handle_message(msg):
    """处理单条 JSON-RPC 消息；通知（无 id）返回 None。"""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    mid = msg.get("id")
    method = str(msg.get("method") or "")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    if mid is None:
        return None
    if method == "initialize":
        req_proto = str(params.get("protocolVersion") or "").strip()
        proto = req_proto if req_proto in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": proto,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "video-cache-grabber", "version": core.APP_VERSION},
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": _TOOLS}}
    if method == "tools/call":
        name = str(params.get("name") or "")
        try:
            result = call_tool(name, params.get("arguments") or {})
        except Exception as e:
            result = _text_result("tool error: " + repr(e)[:300], True)
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"resources": []}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"prompts": []}}
    return {"jsonrpc": "2.0", "id": mid,
            "error": {"code": -32601, "message": "Method not found: " + method}}


def main():
    """stdio 主循环。注意 stdout 只输出 JSON-RPC，任何日志都走 stderr。"""
    inp = sys.stdin.buffer
    out = sys.stdout
    while True:
        try:
            line = inp.readline()
        except Exception:
            break
        if not line:
            break
        if not line.strip():
            continue
        # 兼容 Content-Length 帧头
        if line.lower().startswith(b"content-length:"):
            try:
                n = int(line.split(b":", 1)[1].strip())
            except Exception:
                continue
            # 读取剩余的头部直到空行
            while True:
                h = inp.readline()
                if not h or h in (b"\r\n", b"\n"):
                    break
            data = inp.read(n)
            try:
                msg = json.loads(data.decode("utf-8", "replace"))
            except Exception:
                continue
        else:
            try:
                msg = json.loads(line.decode("utf-8", "replace"))
            except Exception:
                resp = {"jsonrpc": "2.0", "id": None,
                        "error": {"code": -32700, "message": "Parse error"}}
                out.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out.flush()
                continue
        resp = handle_message(msg)
        if resp is not None:
            try:
                out.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out.flush()
            except Exception:
                break
    return 0


if __name__ == "__main__":
    sys.exit(main())