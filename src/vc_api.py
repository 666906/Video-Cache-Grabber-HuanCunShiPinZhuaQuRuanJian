# -*- coding: utf-8 -*-
"""本地 HTTP API（v5.0.0）：供脚本 / 自动化 / 局域网工具调用缓存视频抓取软件。

端点（默认只监听 127.0.0.1，不暴露公网）：
  GET  /health                  -> {"ok":true,"version":...}
  GET  /v1/config               -> 当前下载选项（不含 Cookie/路径等敏感信息）
  GET  /v1/formats?url=...      -> 可用格式列表
  POST /v1/download             -> 同步下载一个链接；JSON: {url, out_dir, quality, codec, custom_format, playlist, live_minutes}
  GET  /v1/tasks?limit=50&status= -> 任务中心任务列表（只读）

安全：
  · 可选访问令牌 `--token`，请求头 `X-VCG-Token: <token>` 或 `Authorization: Bearer <token>`；
  · 仅允许 http/https 链接；请求体上限 1MB；同时最多 2 个下载任务（防止把机器打满）；
  · 默认绑定 127.0.0.1，除非用户显式传 --host 0.0.0.0。
"""
import hmac
import json
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import app_core as core
import format_policy as fmtp

_MAX_BODY = 1024 * 1024
_DOWNLOAD_SLOTS = threading.Semaphore(2)


def _sanitize_pp_cfg(pp_cfg):
    """GET /v1/config 不暴露本地文件路径：字幕/章节文件等路径只保留文件名。"""
    out = dict(pp_cfg or {})
    for k in ("burn_subtitles", "chapters_file"):
        v = out.get(k)
        if isinstance(v, str) and v.strip() and v.strip().lower() != "auto":
            out[k] = os.path.basename(v.replace("\\", "/"))
    return out


def _valid_url(u):
    try:
        p = urllib.parse.urlparse(str(u or "").strip())
        return p.scheme.lower() in ("http", "https") and bool(p.netloc)
    except Exception:
        return False


def _safe_cfg(payload):
    cfg = core.load_config()
    if not isinstance(payload, dict):
        payload = {}
    if payload.get("out_dir"):
        cfg["link_dir"] = os.path.abspath(os.path.expanduser(str(payload["out_dir"])[:1000]))
    if payload.get("quality"):
        cfg["video_quality"] = fmtp.norm_quality(payload.get("quality"))
    if payload.get("codec"):
        cfg["video_codec"] = fmtp.norm_codec(payload.get("codec"))
    if payload.get("custom_format"):
        cf = fmtp.norm_custom_format(payload.get("custom_format"))
        if not cf:
            raise ValueError("自定义格式表达式非法")
        cfg["custom_format"] = cf
    if payload.get("format") in ("h264", "best"):
        cfg["link_format"] = payload["format"]
    if payload.get("playlist"):
        cfg["link_playlist"] = True
    if payload.get("live_minutes") is not None:
        try:
            _lm = int(payload["live_minutes"])
        except Exception:
            raise ValueError("live_minutes 必须为 -1 或 0–180 的整数")
        if _lm != -1 and not (0 <= _lm <= 180):
            raise ValueError("live_minutes 必须为 -1 或 0–180 的整数")
        cfg["live_record_minutes"] = _lm
    if str(payload.get("proxy_mode") or "").strip():
        _pm = str(payload.get("proxy_mode")).strip()
        if not core._proxy_policy.is_valid_proxy_mode(_pm):
            raise ValueError("代理模式非法（可选：smart/upstream/direct）")
        cfg["proxy_mode"] = core._norm_proxy_mode(_pm)
    if str(payload.get("account_profile") or payload.get("active_account_profile") or "").strip():
        cfg["active_account_profile"] = str(payload.get("account_profile") or payload.get("active_account_profile")).strip()[:64]
    # v5.2.0：单次下载可指定后处理预设或选项（postprocess/post_options 字典，支持选项名或 post_* 配置键）
    try:
        import postprocess as pp
    except Exception:
        pp = None
    if pp is not None:
        _post_changed = False
        preset_name = str(payload.get("post_preset") or "").strip()
        if preset_name:
            out = pp.apply_preset_to_config(cfg, preset_name)
            if out is None:
                raise ValueError("后处理预设不存在：" + preset_name)
            cfg = out
            cfg["post_preset"] = preset_name
            _post_changed = True
        pin = payload.get("postprocess")
        if pin is None:
            pin = payload.get("post_options")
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
            # 严格校验原始值（normalize 会把非法值静默回退成默认值，必须先校验再规整）
            errs = pp.validate_options(cur)
            if errs:
                raise ValueError("后处理参数有误：" + "；".join(str(e) for e in errs[:6]))
            cfg.update(pp.config_from_options(pp.normalize_options(cur, env={})))
            _post_changed = True
        _top_post = {}
        for k in list(payload.keys()):
            if k in pp.CFG_TO_OPTION or k == "post_remove_source":
                cfg[k] = payload[k]
                if k in ("remove_source", "post_remove_source"):
                    cfg["remove_source"] = payload[k]
                    cfg["post_remove_source"] = payload[k]
                _top_post[k] = payload[k]
        if _top_post or _post_changed:
            errs = pp.validate_options(pp.options_from_config(cfg))
            if errs:
                raise ValueError("后处理参数有误：" + "；".join(str(e) for e in errs[:6]))
            cfg.update(core._norm_postprocess_cfg(cfg))
    return cfg


class _Handler(BaseHTTPRequestHandler):
    server_version = "VCG-API/" + str(getattr(core, "APP_VERSION", "0"))

    def log_message(self, fmt, *args):
        # 静默默认访问日志里的 URL query，避免把带签名的媒体链接写到控制台
        return

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _authorized(self):
        token = getattr(self.server, "vcg_token", "") or ""
        if not token:
            return True
        h = self.headers.get("X-VCG-Token") or ""
        if not h:
            auth = self.headers.get("Authorization") or ""
            if auth.lower().startswith("bearer "):
                h = auth[7:].strip()
        return hmac.compare_digest(str(h), str(token))

    def do_GET(self):
        if not self._authorized():
            self._send(401, {"ok": False, "error": "unauthorized"})
            return
        try:
            p = urllib.parse.urlparse(self.path)
            path = p.path.rstrip("/") or "/"
            q = urllib.parse.parse_qs(p.query)
            if path in ("/", "/health"):
                self._send(200, {"ok": True, "name": "Video Cache Grabber API",
                                 "version": core.APP_VERSION})
            elif path == "/v1/config":
                cfg = core.load_config()
                try:
                    import postprocess as pp
                    _pp_cfg = _sanitize_pp_cfg(pp.config_from_options(pp.options_from_config(cfg)))
                except Exception:
                    _pp_cfg = _sanitize_pp_cfg({k: cfg.get(k) for k in cfg.keys() if k.startswith("post_") or k in (
                        "burn_subtitles", "embed_subtitles", "embed_cover", "embed_metadata",
                        "bili_danmaku", "remove_source")})
                self._send(200, {"ok": True, "data": {
                    "version": core.APP_VERSION,
                    "link_format": cfg.get("link_format"),
                    "video_quality": cfg.get("video_quality"),
                    "video_codec": cfg.get("video_codec"),
                    "custom_format": cfg.get("custom_format"),
                    "quality_choices": list(fmtp.QUALITY_CHOICES),
                    "codec_choices": list(fmtp.CODEC_CHOICES),
                    "feature_flags": core.normalize_feature_flags(cfg.get("feature_flags")),
                    "global_rate_limit_kb": cfg.get("global_rate_limit_kb", 0),
                    "max_concurrent_tasks": cfg.get("max_concurrent_tasks", 1),
                    "proxy_mode": cfg.get("proxy_mode", "smart"),
                    "postprocess": _pp_cfg,
                    "post_preset": cfg.get("post_preset", ""),
                    "live_merge_segments": bool(cfg.get("live_merge_segments", True)),
                    "live_record_chat": bool(cfg.get("live_record_chat", True)),
                    "live_replay_fallback": bool(cfg.get("live_replay_fallback", True)),
                    "auto_resume_failed": bool(cfg.get("auto_resume_failed")),
                    "auto_resume_max": cfg.get("auto_resume_max", 3),
                }})
            elif path == "/v1/post-presets":
                import postprocess as pp
                raw = pp.list_presets()
                items = []
                for k, v in raw.items():
                    opts = v.get("options") if isinstance(v, dict) else v
                    q_show = (q.get("verbose") or [""])[0] in ("1", "true", "yes")
                    item = {"name": k, "builtin": bool(v.get("builtin")) if isinstance(v, dict) else False}
                    if q_show:
                        item["options"] = opts
                    items.append(item)
                self._send(200, {"ok": True, "data": {"presets": items, "total": len(items)}})
            elif path == "/v1/accounts":
                import auth_profiles as ap
                items = [ap.redact_profile(p) for p in ap.load_profiles()]
                self._send(200, {"ok": True, "data": {"profiles": items, "total": len(items)}})
            elif path == "/v1/schedules":
                import automation as auto
                items = auto.load_schedules()
                self._send(200, {"ok": True, "data": {"schedules": items, "total": len(items)}})
            elif path == "/v1/queue":
                import automation as auto
                items = auto.load_queue()
                self._send(200, {"ok": True, "data": {"items": items, "total": len(items)}})
            elif path == "/v1/formats":
                url = (q.get("url") or [""])[0]
                if not _valid_url(url):
                    self._send(400, {"ok": False, "error": "invalid url"})
                    return
                import vc_cli
                cfg = _safe_cfg({})
                data, err = vc_cli._probe_url(url, cfg)
                if err:
                    self._send(200, {"ok": False, "error": err})
                    return
                fmts = []
                for f in (data.get("formats") or []):
                    if not isinstance(f, dict):
                        continue
                    fmts.append({"format_id": f.get("format_id"), "ext": f.get("ext"),
                                 "width": f.get("width"), "height": f.get("height"),
                                 "vcodec": f.get("vcodec"), "acodec": f.get("acodec"),
                                 "tbr": f.get("tbr"), "filesize": f.get("filesize") or f.get("filesize_approx")})
                fmts.sort(key=lambda x: ((x.get("height") or 0), (x.get("tbr") or 0)), reverse=True)
                self._send(200, {"ok": True, "data": {"title": data.get("title") or "",
                                                      "duration": data.get("duration"),
                                                      "site": data.get("extractor_key") or "",
                                                      "formats": fmts}})
            elif path == "/v1/tasks":
                try:
                    limit = max(1, min(500, int((q.get("limit") or ["50"])[0])))
                except Exception:
                    limit = 50
                status = (q.get("status") or [""])[0]
                import task_store
                tasks = task_store.load_tasks(limit=limit, status=status)
                self._send(200, {"ok": True, "data": {"tasks": tasks, "counts": task_store.task_counts(
                    task_store.load_tasks(limit=1000))}})
            else:
                self._send(404, {"ok": False, "error": "not found"})
        except Exception as e:
            self._send(500, {"ok": False, "error": repr(e)[:200]})

    def do_POST(self):
        if not self._authorized():
            self._send(401, {"ok": False, "error": "unauthorized"})
            return
        try:
            p = urllib.parse.urlparse(self.path)
            path = p.path.rstrip("/") or "/"
            if path not in ("/v1/download", "/v1/config", "/v1/accounts", "/v1/schedules", "/v1/queue",
                            "/v1/queue/pop", "/v1/post-presets"):
                self._send(404, {"ok": False, "error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except Exception:
                length = 0
            if length <= 0 or length > _MAX_BODY:
                self._send(413 if length > _MAX_BODY else 400,
                           {"ok": False, "error": "invalid body size"})
                return
            raw = self.rfile.read(length)
            try:
                payload = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                self._send(400, {"ok": False, "error": "invalid json"})
                return
            if not isinstance(payload, dict):
                self._send(400, {"ok": False, "error": "invalid payload"})
                return
            if path == "/v1/post-presets":
                import postprocess as pp
                act = str(payload.get("action") or "save").strip().lower()
                name = str(payload.get("name") or "").strip()
                if act == "delete":
                    try:
                        ok = pp.delete_preset(name)
                    except Exception as e:
                        self._send(400, {"ok": False, "error": str(e)[:300]})
                        return
                    self._send(200 if ok else 404, {"ok": bool(ok), "name": name})
                    return
                opts_in = payload.get("options") if isinstance(payload.get("options"), dict) else {}
                # 允许直接传选项字段（不带 options 包裹）
                if not opts_in:
                    opts_in = {k: v for k, v in payload.items()
                               if k in pp.DEFAULT_POST_OPTIONS or k in pp.CFG_TO_OPTION}
                try:
                    cur = {}
                    bad = []
                    for k, v in opts_in.items():
                        opt = pp.option_key_for(k)
                        if not opt:
                            bad.append(str(k))
                            continue
                        cur[opt] = v
                    if bad:
                        self._send(400, {"ok": False, "error": "未知后处理选项：" + "、".join(bad[:6])})
                        return
                    errs = pp.validate_options(cur)
                    if errs:
                        self._send(400, {"ok": False, "error": "；".join(errs[:6])})
                        return
                    fp = pp.save_preset(name, cur)
                except Exception as e:
                    self._send(400, {"ok": False, "error": str(e)[:300]})
                    return
                self._send(200, {"ok": True, "data": {"name": name, "file": fp}})
                return
            if path == "/v1/config":
                # v5.1.0+：把 GUI 的轻量运行设置暴露给自动化（仅白名单字段，保存前校验）
                import postprocess as pp
                _ = None
                allowed = {"global_rate_limit_kb", "max_concurrent_tasks", "link_format", "video_quality",
                           "video_codec", "custom_format", "proxy_mode", "post_preset",
                           "live_merge_segments", "live_record_chat", "live_replay_fallback",
                           "auto_resume_failed", "auto_resume_max", "active_account_profile"}
                allowed |= set(pp.CFG_TO_OPTION.keys()) | {"post_remove_source"}
                cfg = core.load_config()
                if str(payload.get("post_preset") or "").strip():
                    _pn = str(payload.get("post_preset")).strip()
                    out = pp.apply_preset_to_config(cfg, _pn)
                    if out is None:
                        self._send(400, {"ok": False, "error": "post preset not found"})
                        return
                    cfg = out
                    cfg["post_preset"] = _pn
                for k in list(payload.keys()):
                    if k in allowed and k != "post_preset":
                        cfg[k] = payload[k]
                        if k in ("remove_source", "post_remove_source"):
                            cfg["remove_source"] = payload[k]
                            cfg["post_remove_source"] = payload[k]
                errs = core.validate_config(cfg)
                if errs:
                    self._send(400, {"ok": False, "error": "; ".join(str(x) for x in errs)[:500]})
                    return
                core.save_config(cfg)
                try:
                    core.save_runtime_settings(cfg)
                except Exception:
                    pass
                self._send(200, {"ok": True, "data": {"saved": sorted(k for k in payload if k in allowed)}})
                return
            if path == "/v1/accounts":
                import auth_profiles as ap
                prof = ap.add_profile(payload)
                self._send(200, {"ok": True, "data": ap.redact_profile(prof)})
                return
            if path == "/v1/schedules":
                import automation as auto
                s = auto.add_schedule(payload)
                self._send(200, {"ok": True, "data": s})
                return
            if path == "/v1/queue":
                import automation as auto
                items, item = auto.queue_add(auto.load_queue(), payload)
                if not item:
                    self._send(400, {"ok": False, "error": "invalid url"})
                    return
                auto.save_queue(items)
                self._send(200, {"ok": True, "data": {"item": item, "total": len(items)}})
                return
            if path == "/v1/queue/pop":
                import automation as auto
                items, item = auto.queue_pop_next(auto.load_queue())
                auto.save_queue(items)
                self._send(200, {"ok": bool(item), "data": {"item": item, "remaining": len(items)}})
                return
            if not isinstance(payload, dict) or not _valid_url(payload.get("url")):
                self._send(400, {"ok": False, "error": "invalid url"})
                return
            try:
                cfg = _safe_cfg(payload)
            except ValueError as e:
                self._send(400, {"ok": False, "error": str(e)})
                return
            os.makedirs(cfg["link_dir"], exist_ok=True)
            if not _DOWNLOAD_SLOTS.acquire(blocking=False):
                self._send(429, {"ok": False, "error": "too many concurrent downloads (max 2)"})
                return
            t0 = time.time()
            try:
                ok, msg, fp = core.run_link_download(payload["url"], cfg)
            finally:
                _DOWNLOAD_SLOTS.release()
            self._send(200, {"ok": bool(ok), "message": str(msg or "")[:500],
                             "file": str(fp or ""), "elapsed": round(time.time() - t0, 2)})
        except Exception as e:
            self._send(500, {"ok": False, "error": repr(e)[:200]})

    def do_DELETE(self):
        if not self._authorized():
            self._send(401, {"ok": False, "error": "unauthorized"})
            return
        try:
            p = urllib.parse.urlparse(self.path)
            path = p.path.rstrip("/") or "/"
            q = urllib.parse.parse_qs(p.query)
            ident = (q.get("id") or [""])[0]
            if path == "/v1/accounts":
                import auth_profiles as ap
                self._send(200, {"ok": bool(ap.delete_profile(ident))})
            elif path == "/v1/schedules":
                import automation as auto
                self._send(200, {"ok": bool(auto.delete_schedule(ident))})
            else:
                self._send(404, {"ok": False, "error": "not found"})
        except Exception as e:
            self._send(500, {"ok": False, "error": repr(e)[:200]})


def serve(host="127.0.0.1", port=8765, token=""):
    srv = ThreadingHTTPServer((str(host or "127.0.0.1"), int(port)), _Handler)
    srv.vcg_token = str(token or "")
    srv.daemon_threads = True
    print("Video Cache Grabber API v%s listening on http://%s:%d (token: %s)"
          % (core.APP_VERSION, host, int(port), "ON" if token else "OFF"), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0