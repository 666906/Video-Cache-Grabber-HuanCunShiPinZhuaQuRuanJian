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
import ipaddress
import json
import os
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import app_core as core
import async_tasks
import format_policy as fmtp
import ssrf_guard

_MAX_BODY = 1024 * 1024
_DOWNLOAD_SLOTS = async_tasks.DOWNLOAD_SLOTS


def _sanitize_pp_cfg(pp_cfg):
    """GET /v1/config 不暴露本地文件路径：字幕/章节文件等路径只保留文件名。"""
    out = dict(pp_cfg or {})
    for k in ("burn_subtitles", "chapters_file"):
        v = out.get(k)
        if isinstance(v, str) and v.strip() and v.strip().lower() != "auto":
            out[k] = os.path.basename(v.replace("\\", "/"))
    return out


def _as_bool(value, default=False):
    """严格布尔解析：避免 JSON 中字符串 "false" 被 bool() 误判为 True。"""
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


def _valid_url(u):
    try:
        p = urllib.parse.urlparse(str(u or "").strip())
        return p.scheme.lower() in ("http", "https") and bool(p.netloc)
    except Exception:
        return False


def _is_loopback_host(host):
    h = str(host or "").strip().lower()
    if h in ("localhost", "::1"):
        return True
    if h.startswith("127."):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except Exception:
        return False


def _ip_blocked(ip):
    return ssrf_guard._ip_blocked(ip)


def _target_url_error(url, allow_private=False):
    """统一 SSRF 防护：拒绝回环/内网/链路本地/保留地址、内网域名与解析失败（含重定向）。"""
    return ssrf_guard.url_error(url, allow_private=bool(allow_private), strict_dns=True)


def _safe_out_dir_value(payload, cfg, allow_any=False):
    raw = payload.get("out_dir") if isinstance(payload, dict) else None
    if not raw:
        return None
    requested = os.path.abspath(os.path.expanduser(str(raw)[:1000]))
    if allow_any:
        return requested
    base_raw = str(cfg.get("link_dir") or "").strip() or os.path.join(
        os.path.expanduser("~"), "Downloads")
    base = os.path.realpath(os.path.abspath(os.path.expanduser(base_raw)))
    try:
        real_req = os.path.realpath(requested)
        if os.path.commonpath([base, real_req]) != base:
            raise ValueError("out_dir 必须位于当前链接下载目录内（可在服务端显式允许自定义目录）")
    except ValueError as e:
        if "out_dir" in str(e):
            raise
        raise ValueError("out_dir 必须位于当前链接下载目录内（可在服务端显式允许自定义目录）")
    return requested


def _safe_cfg(payload, allow_any_out_dir=False):
    cfg = core.load_config()
    if not isinstance(payload, dict):
        payload = {}
    _od = _safe_out_dir_value(payload, cfg, allow_any=allow_any_out_dir)
    if _od:
        cfg["link_dir"] = _od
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
    if _as_bool(payload.get("playlist")):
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

    def _request_origin_ok(self):
        """Host / Origin / Referer / Sec-Fetch-Site 校验，防止 DNS rebinding 与跨站表单 CSRF。"""
        host_hdr = str(self.headers.get("Host") or "").strip()
        bind_host = getattr(self.server, "vcg_bind_host", "") or (
            str(self.server.server_address[0]) if getattr(self.server, "server_address", None) else "")
        if not ssrf_guard.host_header_ok(host_hdr, bind_host):
            return False
        sfs = str(self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sfs and sfs not in ("same-origin", "none"):
            return False
        origin = str(self.headers.get("Origin") or "").strip()
        referer = str(self.headers.get("Referer") or "").strip()
        if origin:
            if origin.lower() == "null":
                return False
            if not self._same_origin_as_host(origin, host_hdr):
                return False
        elif referer:
            if not self._same_origin_as_host(referer, host_hdr):
                return False
        return True

    @staticmethod
    def _same_origin_as_host(url, host_hdr):
        try:
            u = urllib.parse.urlsplit(str(url or "").strip())
            if u.scheme.lower() != "http" or not u.hostname:
                return False
            oh = str(u.hostname or "").strip().lower().rstrip(".")
            op = u.port or 80
            hp = urllib.parse.urlsplit("//" + str(host_hdr or "").strip())
            hh = str(hp.hostname or "").strip().lower().rstrip(".")
            hport = hp.port or 80
            return bool(oh and hh and oh == hh and int(op) == int(hport))
        except Exception:
            return False

    def _json_content_type(self):
        ct = str(self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        return ct == "application/json"

    def _writes_allowed(self):
        """默认令牌存在（_authorized 已校验）或服务端显式 vcg_allow_writes=True 才允许写操作。"""
        if getattr(self.server, "vcg_allow_writes", False):
            return True
        return bool(str(getattr(self.server, "vcg_token", "") or "").strip())

    def _reject_if_origin_bad(self):
        if not self._request_origin_ok():
            self._send(403, {"ok": False, "error": "forbidden request origin/host"})
            return True
        return False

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
        try:
            h = self.headers.get("X-VCG-Token") or ""
            if not h:
                auth = self.headers.get("Authorization") or ""
                if auth.lower().startswith("bearer "):
                    h = auth[7:].strip()
            # B2：按 UTF-8 字节比较，非 ASCII token/请求头不再触发 TypeError
            return hmac.compare_digest(str(h).encode("utf-8", "surrogateescape"),
                                       str(token).encode("utf-8", "surrogateescape"))
        except Exception:
            return False

    def _client_is_loopback(self):
        try:
            addr = str((self.client_address or [""])[0] or "").split("%", 1)[0]
            return _is_loopback_host(addr)
        except Exception:
            return False

    def _allow_reveal(self, q):
        try:
            want = str((q.get("reveal") or ["0"])[0]).strip().lower() in ("1", "true", "yes", "on")
        except Exception:
            want = False
        if not want:
            return False
        # 仅本机回环，或已配置访问令牌并携带合法令牌的请求可还原完整 URL/路径
        return bool(self._client_is_loopback() or getattr(self.server, "vcg_token", ""))

    def do_GET(self):
        if self._reject_if_origin_bad():
            return
        if not self._authorized():
            self._send(401, {"ok": False, "error": "unauthorized"})
            return
        try:
            with ssrf_guard.scope(allow_private=bool(getattr(self.server, "vcg_allow_private", False))):
                self._handle_get()
        except Exception as e:
            self._send(500, {"ok": False, "error": repr(e)[:200]})

    def _handle_get(self):
        p = urllib.parse.urlparse(self.path)
        path = p.path.rstrip("/") or "/"
        q = urllib.parse.parse_qs(p.query)
        if path.startswith("/v1/tasks/"):
            tid = urllib.parse.unquote(path[len("/v1/tasks/"):]).strip("/")
            task = async_tasks.get_task(tid, reveal=self._allow_reveal(q))
            if task is None:
                self._send(404, {"ok": False, "error": "task not found"})
            else:
                self._send(200, {"ok": True, "task": task})
            return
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
            _reveal = self._allow_reveal(q)
            items = [async_tasks.redact_task_record(x, _reveal) for x in auto.load_schedules()]
            self._send(200, {"ok": True, "data": {"schedules": items, "total": len(items)}})
        elif path == "/v1/queue":
            import automation as auto
            _reveal = self._allow_reveal(q)
            items = [async_tasks.redact_task_record(x, _reveal) for x in auto.load_queue()]
            self._send(200, {"ok": True, "data": {"items": items, "total": len(items)}})
        elif path == "/v1/formats":
            url = (q.get("url") or [""])[0]
            if not _valid_url(url):
                self._send(400, {"ok": False, "error": "invalid url"})
                return
            _t_err = _target_url_error(url, allow_private=bool(getattr(self.server, "vcg_allow_private", False)))
            if _t_err:
                self._send(403, {"ok": False, "error": _t_err})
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
            _reveal = self._allow_reveal(q)
            tasks = task_store.load_tasks(limit=limit, status=status)
            tasks = [async_tasks.redact_task_record(t, _reveal) for t in tasks]
            self._send(200, {"ok": True, "data": {"tasks": tasks, "counts": task_store.task_counts(
                task_store.load_tasks(limit=1000))}})
        else:
            self._send(404, {"ok": False, "error": "not found"})

    def _validate_payload_urls(self, payload):
        """校验 schedules/queue 中所有可能执行的 URL（含 media_item.url）通过 SSRF 防护。"""
        allow_p = bool(getattr(self.server, "vcg_allow_private", False))
        urls = []
        for key in ("url", "link", "链接"):
            if isinstance(payload.get(key), str) and payload.get(key).strip():
                urls.append(payload[key].strip())
        mi = payload.get("media_item")
        if isinstance(mi, dict) and isinstance(mi.get("url"), str) and mi.get("url").strip():
            urls.append(mi["url"].strip())
        for u in urls:
            if not _valid_url(u):
                return "invalid url"
            err = _target_url_error(u, allow_private=allow_p)
            if err:
                return err
        return ""

    def do_POST(self):
        if self._reject_if_origin_bad():
            return
        if not self._authorized():
            self._send(401, {"ok": False, "error": "unauthorized"})
            return
        if not self._writes_allowed():
            self._send(403, {"ok": False, "error": "write API disabled: start the API with --token"})
            return
        if not self._json_content_type():
            self._send(415, {"ok": False, "error": "Content-Type must be application/json"})
            return
        try:
            with ssrf_guard.scope(allow_private=bool(getattr(self.server, "vcg_allow_private", False))):
                self._handle_post()
        except Exception as e:
            self._send(500, {"ok": False, "error": repr(e)[:200]})

    def _handle_post(self):
        p = urllib.parse.urlparse(self.path)
        path = p.path.rstrip("/") or "/"
        q_params = urllib.parse.parse_qs(p.query)
        _reveal = self._allow_reveal(q_params)
        _is_task_cancel = path.startswith("/v1/tasks/") and path.endswith("/cancel")
        if path not in ("/v1/download", "/v1/config", "/v1/accounts", "/v1/schedules", "/v1/queue",
                        "/v1/queue/pop", "/v1/post-presets") and not _is_task_cancel:
            self._send(404, {"ok": False, "error": "not found"})
            return
        if _is_task_cancel:
            tid = urllib.parse.unquote(path[len("/v1/tasks/"):-len("/cancel")]).strip("/")
            task = async_tasks.cancel_task(tid, reveal=_reveal)
            if task is None:
                self._send(404, {"ok": False, "error": "task not found"})
            else:
                self._send(200, {"ok": True, "task_id": tid, "status": task.get("status"),
                                 "task": task})
            return
        # 取消接口允许空 body；其余 POST 必须提供 JSON body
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
            import postprocess as pp
            allowed = {"global_rate_limit_kb", "max_concurrent_tasks", "link_format", "video_quality",
                       "video_codec", "custom_format", "proxy_mode", "post_preset",
                       "live_merge_segments", "live_record_chat", "live_replay_fallback",
                       "auto_resume_failed", "auto_resume_max", "active_account_profile"}
            allowed |= set(pp.CFG_TO_OPTION.keys()) | {"post_remove_source"}
            def _apply_cfg(cfg):
                if str(payload.get("post_preset") or "").strip():
                    _pn = str(payload.get("post_preset")).strip()
                    out = pp.apply_preset_to_config(cfg, _pn)
                    if out is None:
                        raise ValueError("post preset not found")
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
                    raise ValueError("; ".join(str(x) for x in errs)[:500])
                return cfg
            try:
                cfg = core.update_config(_apply_cfg)
            except ValueError as e:
                self._send(400, {"ok": False, "error": str(e)[:500]})
                return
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
        if path in ("/v1/schedules", "/v1/queue"):
            _uerr = self._validate_payload_urls(payload)
            if _uerr:
                code = 400 if _uerr == "invalid url" else 403
                self._send(code, {"ok": False, "error": _uerr})
                return
            import automation as auto
            if path == "/v1/schedules":
                try:
                    s = auto.add_schedule(payload, strict_ssrf=True)
                except ValueError as e:
                    self._send(400, {"ok": False, "error": str(e)[:300]})
                    return
                self._send(200, {"ok": True, "data": async_tasks.redact_task_record(s, _reveal)})
                return
            items, item = auto.queue_add_item(payload, strict_ssrf=True)
            if not item:
                self._send(400, {"ok": False, "error": "invalid url"})
                return
            self._send(200, {"ok": True, "data": {"item": async_tasks.redact_task_record(item, _reveal),
                                                  "total": len(items)}})
            return
        if path == "/v1/queue/pop":
            import automation as auto
            items, item = auto.queue_pop_item()
            _item_out = async_tasks.redact_task_record(item, _reveal) if item else None
            self._send(200, {"ok": bool(item), "data": {"item": _item_out, "remaining": len(items)}})
            return
        if not isinstance(payload, dict) or not _valid_url(payload.get("url")):
            self._send(400, {"ok": False, "error": "invalid url"})
            return
        _t_err = _target_url_error(payload.get("url"),
                                   allow_private=bool(getattr(self.server, "vcg_allow_private", False)))
        if _t_err:
            self._send(403, {"ok": False, "error": _t_err})
            return
        try:
            cfg = _safe_cfg(payload, allow_any_out_dir=bool(getattr(self.server, "vcg_allow_any_out_dir", False)))
        except ValueError as e:
            self._send(400, {"ok": False, "error": str(e)})
            return
        os.makedirs(cfg["link_dir"], exist_ok=True)
        _wait_v = payload.get("wait", None)
        _async = _as_bool(payload.get("async")) or _as_bool(payload.get("background"))
        if _wait_v is not None and (str(_wait_v).strip().lower() in ("0", "false", "no", "off")):
            _async = True
        if _async:
            try:
                task = async_tasks.start_download_task(payload["url"], cfg, reveal=_reveal)
            except RuntimeError as e:
                self._send(429, {"ok": False, "error": str(e)[:200]})
                return
            self._send(202, {"ok": True, "async": True, "task_id": task["task_id"],
                             "status": task["status"], "task": task})
            return
        if not _DOWNLOAD_SLOTS.acquire(blocking=False):
            self._send(429, {"ok": False, "error": "too many concurrent downloads (max 2)"})
            return
        t0 = time.time()
        try:
            ok, msg, fp = core.run_link_download(payload["url"], cfg)
        finally:
            _DOWNLOAD_SLOTS.release()
        msg_s = str(msg or "")[:500]
        fp_s = str(fp or "")
        if not _reveal:
            msg_s = async_tasks.redact_text(msg_s)
            fp_s = async_tasks.redact_path(fp_s)
        self._send(200, {"ok": bool(ok), "message": msg_s,
                         "file": fp_s, "elapsed": round(time.time() - t0, 2)})

    def do_DELETE(self):
        if self._reject_if_origin_bad():
            return
        if not self._authorized():
            self._send(401, {"ok": False, "error": "unauthorized"})
            return
        if not self._writes_allowed():
            self._send(403, {"ok": False, "error": "write API disabled: start the API with --token"})
            return
        try:
            with ssrf_guard.scope(allow_private=bool(getattr(self.server, "vcg_allow_private", False))):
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
    host_s = str(host or "127.0.0.1").strip() or "127.0.0.1"
    token_s = str(token or "")
    # B1：非回环监听必须带访问令牌，否则拒绝启动，避免局域网/公网无鉴权控制本机下载
    if not _is_loopback_host(host_s) and not token_s.strip():
        raise ValueError("拒绝在没有访问令牌（--token）的情况下监听非回环地址；"
                         "请改用 127.0.0.1 或显式设置访问令牌")
    srv = ThreadingHTTPServer((host_s, int(port)), _Handler)
    srv.vcg_token = token_s
    srv.vcg_bind_host = host_s
    # 回环无令牌时默认关闭所有写接口；显式 --token 后才允许写（读接口仍可无令牌访问）。
    srv.vcg_allow_writes = bool(token_s.strip())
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