# -*- coding: utf-8 -*-
"""直播增强（v5.1.0）：分段自动合并、B 站直播弹幕/聊天记录、回看提示辅助。"""
import glob
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


def bili_live_room_id(url):
    s = str(url or "")
    m = re.search(r"live\.bilibili\.com/(?:blanc/|h5/)?(\d+)", s)
    if m:
        return m.group(1)
    m2 = re.search(r"[?&]room_id=(\d+)", s)
    return m2.group(1) if m2 else ""


def _get_json(url, timeout=10, headers=None):
    req = urllib.request.Request(url, headers=headers or {
        "User-Agent": _UA,
        "Referer": "https://live.bilibili.com/",
        "Accept": "application/json, text/plain, */*",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(2 * 1024 * 1024)
    return json.loads(raw.decode("utf-8", "replace"))


def fetch_bili_room_info(room_id, timeout=10):
    room_id = str(room_id or "").strip()
    if not room_id.isdigit():
        return {}
    data = _get_json("https://api.live.bilibili.com/xlive/web-room/v1/index/getInfoByRoom?room_id=" + room_id, timeout=timeout)
    info = (data.get("data") or {}).get("room_info") or {}
    return {
        "room_id": str(info.get("room_id") or room_id),
        "short_id": str(info.get("short_id") or ""),
        "uid": str(info.get("uid") or ""),
        "title": str(info.get("title") or ""),
        "live_status": int(info.get("live_status") or 0),
    }


def fetch_bili_chat_history(room_id, timeout=10):
    room_id = str(room_id or "").strip()
    if not room_id.isdigit():
        return []
    data = _get_json("https://api.live.bilibili.com/xlive/web-room/v1/dM/gethistory?roomid=" + room_id, timeout=timeout)
    room = ((data.get("data") or {}).get("room")) or []
    out = []
    for m in room:
        if not isinstance(m, dict):
            continue
        text = str(m.get("text") or "").strip()
        if not text:
            continue
        out.append({
            "timeline": str(m.get("timeline") or ""),
            "uid": str(m.get("uid") or ""),
            "user": str(m.get("nickname") or m.get("uname") or ""),
            "text": text[:2000],
            "privilege": int(m.get("privilege_type") or 0) if str(m.get("privilege_type") or "0").isdigit() else 0,
        })
    return out


def _timeline_epoch(timeline):
    s = str(timeline or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return time.mktime(time.strptime(s, fmt))
        except Exception:
            continue
    return 0.0


class LiveChatRecorder:
    """轮询式直播聊天记录器（B 站直播，纯 HTTP，无需 WebSocket 依赖）。"""

    def __init__(self, out_base, room_id="", url="", interval=5.0, fetcher=None,
                 fetcher_info=None, since_ts=None, log=None, max_errors=8):
        self.out_base = str(out_base or "")
        rid = str(room_id or bili_live_room_id(url) or "").strip()
        self.room_id = rid
        self.interval = max(0.2, float(interval or 5.0))
        self.fetcher = fetcher or (lambda r: fetch_bili_chat_history(r))
        self.fetcher_info = fetcher_info or (lambda r: fetch_bili_room_info(r))
        self.since_ts = float(since_ts) if since_ts else 0.0
        self.log = log
        self.max_errors = max(1, int(max_errors))
        self._seen = set()
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self.bytes = 0
        self.count = 0
        self.jsonl_path = self.out_base + ".chat.jsonl"
        self.txt_path = self.out_base + ".chat.txt"
        self.error = ""

    def start(self):
        if not self.room_id or not self.out_base:
            return False
        if self._thread and self._thread.is_alive():
            return True
        self._thread = threading.Thread(target=self._run, daemon=True, name="live-chat-" + self.room_id)
        self._thread.start()
        return True

    def stop(self, timeout=2.0):
        self._stop.set()
        th = self._thread
        if th and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=timeout)
        return self.count

    def running(self):
        return bool(self._thread and self._thread.is_alive())

    def _write_msgs(self, msgs, now=None):
        if not msgs:
            return 0
        now = now or time.time()
        new = []
        for m in msgs:
            key = (m.get("timeline", ""), m.get("uid", ""), m.get("text", ""))
            if key in self._seen:
                continue
            self._seen.add(key)
            new.append(m)
        if not new:
            return 0
        os.makedirs(os.path.dirname(self.out_base) or ".", exist_ok=True)
        with self._lock:
            with open(self.jsonl_path, "a", encoding="utf-8") as jf:
                for m in new:
                    rec = {"ts": now, "timeline": m.get("timeline", ""), "uid": m.get("uid", ""),
                           "user": m.get("user", ""), "text": m.get("text", ""),
                           "privilege": m.get("privilege", 0)}
                    line = json.dumps(rec, ensure_ascii=False) + "\n"
                    jf.write(line)
                    self.bytes += len(line.encode("utf-8"))
            with open(self.txt_path, "a", encoding="utf-8") as tf:
                for m in new:
                    tl = m.get("timeline", "") or time.strftime("%H:%M:%S", time.localtime(now))
                    line = "[%s] %s: %s\n" % (tl, m.get("user", ""), m.get("text", ""))
                    tf.write(line)
            self.count += len(new)
        return len(new)

    def poll_once(self, now=None):
        try:
            msgs = self.fetcher(self.room_id) or []
        except Exception as e:
            self.error = repr(e)[:200]
            return -1
        if self.since_ts:
            filtered = []
            for m in msgs:
                ep = _timeline_epoch(m.get("timeline", ""))
                if ep and ep < self.since_ts - 60:
                    continue
                filtered.append(m)
            msgs = filtered
        return self._write_msgs(msgs, now=now)

    def _run(self):
        errors = 0
        # 开播检测：live_status == 0 时仍继续轮询短时间，允许刚开播/状态延迟
        while not self._stop.is_set():
            n = self.poll_once()
            if n < 0:
                errors += 1
                if errors >= self.max_errors:
                    break
                wait = min(30.0, self.interval * (1 + errors))
            else:
                errors = 0
                wait = self.interval
            if self._stop.wait(wait):
                break
        if self.log and self.error:
            try:
                self.log("直播聊天记录停止: " + self.error)
            except Exception:
                pass


# ---------------- 分段合并 ----------------
def find_segment_parts(out_path):
    """查找同一场直播分段录制产生的分片：`<base>_0001.ts` / `<base>_part1.ts` 等。

    传入任意一个分段文件（如 `xxx_part02.ts`）时也会回退到去掉分段后缀的基名查找。
    """
    base, _ = os.path.splitext(str(out_path or ""))
    if not base:
        return []
    bases = [base]
    stripped = re.sub(r"(?:_part\d+|_\d{4})$", "", base)
    if stripped and stripped != base:
        bases.append(stripped)
    found = []
    for b in bases:
        pats = [b + "_[0-9][0-9][0-9][0-9].*", b + "_part[0-9]*.*", b + "_[0-9]*.*"]
        for pat in pats:
            for p in sorted(glob.glob(pat)):
                if p.endswith((".part", ".tmp", ".chat.jsonl", ".chat.txt", ".json")):
                    continue
                low = os.path.splitext(p)[1].lower()
                if low not in (".ts", ".mp4", ".mkv", ".flv", ".m4v", ".mov"):
                    continue
                if p not in found and os.path.isfile(p) and os.path.getsize(p) > 0:
                    found.append(p)
            if found:
                break
        if found:
            break
    return sorted(found)


def merge_segments(parts, out_path, ffmpeg="", timeout=1800, cancel=None, remove_parts=False):
    """用 ffmpeg concat demuxer 无损合并直播分段；返回合并后的路径（失败返回空串）。"""
    parts = [os.path.abspath(p) for p in (parts or []) if p and os.path.isfile(p) and os.path.getsize(p) > 0]
    if len(parts) < 2 or not ffmpeg or not os.path.isfile(str(ffmpeg)):
        return ""
    out_path = os.path.abspath(str(out_path or ""))
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    base, ext = os.path.splitext(out_path)
    if not ext:
        ext = os.path.splitext(parts[0])[1] or ".mp4"
    tmp_list = base + ".concat.txt"
    tmp_out = base + ".merge_tmp" + ext
    try:
        with open(tmp_list, "w", encoding="utf-8") as f:
            for p in parts:
                f.write("file '%s'\n" % p.replace("'", "'\\''"))
        cmd = [str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
               "-f", "concat", "-safe", "0", "-i", tmp_list, "-c", "copy", tmp_out]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        start = time.time()
        while proc.poll() is None:
            if cancel is not None and hasattr(cancel, "is_set") and cancel.is_set():
                proc.kill()
                break
            if timeout and time.time() - start > timeout:
                proc.kill()
                break
            time.sleep(0.05)
        try:
            proc.stderr.close()
        except Exception:
            pass
        if proc.returncode != 0 or not os.path.isfile(tmp_out) or os.path.getsize(tmp_out) <= 0:
            try:
                os.remove(tmp_out)
            except Exception:
                pass
            return ""
        os.replace(tmp_out, out_path)
        if remove_parts:
            for p in parts:
                try:
                    os.remove(p)
                except Exception:
                    pass
        return out_path
    except Exception:
        try:
            if os.path.isfile(tmp_out):
                os.remove(tmp_out)
        except Exception:
            pass
        return ""
    finally:
        try:
            os.remove(tmp_list)
        except Exception:
            pass