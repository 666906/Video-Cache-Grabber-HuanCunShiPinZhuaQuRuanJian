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
import format_policy as fmtp  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"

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
            "properties": {"url": {"type": "string", "description": "视频页面 URL"}},
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "vcg_download",
        "description": "用缓存视频抓取软件下载一个链接（同步阻塞直到完成）。支持清晰度上限、编码偏好、仅音频、合集、直播录制时长。",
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
            },
            "required": ["url"],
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
            },
            "additionalProperties": False,
        },
    },
]


def _text_result(text, is_error=False):
    return {"content": [{"type": "text", "text": str(text)}], "isError": bool(is_error)}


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
    if args.get("playlist"):
        cfg["link_playlist"] = True
    if args.get("live_minutes") is not None:
        try:
            cfg["live_record_minutes"] = int(args["live_minutes"])
        except Exception:
            pass
    return cfg


def call_tool(name, args):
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
        try:
            cfg = _cfg_from_args(args)
        except ValueError as e:
            return _text_result(str(e), True)
        os.makedirs(cfg["link_dir"], exist_ok=True)
        t0 = time.time()
        try:
            ok, msg, fp = core.run_link_download(url, cfg)
        except Exception as e:
            return _text_result(json.dumps({"ok": False, "error": repr(e)[:300]}, ensure_ascii=False), True)
        return _text_result(json.dumps({"ok": bool(ok), "message": str(msg or "")[:500],
                                        "file": str(fp or ""), "elapsed": round(time.time() - t0, 2)},
                                       ensure_ascii=False), not bool(ok))
    if name == "vcg_tasks":
        try:
            limit = max(1, min(200, int(args.get("limit") or 30)))
        except Exception:
            limit = 30
        import task_store
        tasks = task_store.load_tasks(limit=limit, status=str(args.get("status") or ""))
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
        proto = str(params.get("protocolVersion") or PROTOCOL_VERSION)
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