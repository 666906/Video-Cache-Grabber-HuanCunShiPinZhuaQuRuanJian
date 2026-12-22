# -*- coding: utf-8 -*-
"""全局带宽限速（v5.1.0）：跨线程共享的令牌桶 + 流式读取辅助。

· 普通模式可设置全局 KB/s 上限；安全模式仍保留原有 1MB/s 保护，二者取更严格值；
· 直接下载 / HLS / DASH 分片线程通过同一个 limiter 共享总带宽；
· yt-dlp 子进程通过 --limit-rate 传入相同上限（每个任务一份，避免子进程无限制占用）。
"""
import threading
import time


class GlobalRateLimiter:
    def __init__(self, rate_kb=0, burst_seconds=1.0, clock=None, sleeper=None):
        self._lock = threading.Lock()
        self._clock = clock or time.monotonic
        self._sleep = sleeper or time.sleep
        self._rate_bps = 0.0
        self._burst = 1.0
        self._tokens = 0.0
        self._last = self._clock()
        self.configure(rate_kb, burst_seconds=burst_seconds)

    @staticmethod
    def _to_bps(rate_kb):
        try:
            kb = float(rate_kb or 0)
        except Exception:
            kb = 0.0
        if kb <= 0 or kb != kb:
            return 0.0
        return kb * 1024.0

    def configure(self, rate_kb=0, burst_seconds=None):
        bps = self._to_bps(rate_kb)
        with self._lock:
            now = self._clock()
            self._refill_locked(now)
            self._rate_bps = bps
            if burst_seconds is not None:
                self._burst = max(0.25, min(10.0, float(burst_seconds)))
            if bps <= 0:
                self._tokens = 0.0
            else:
                cap = bps * self._burst
                self._tokens = min(max(self._tokens, 0.0), cap)
                # 新开启限速时给少量突发额度，避免首包等待过久
                if self._tokens <= 0:
                    self._tokens = min(cap, bps * 0.25)

    @property
    def rate_kb(self):
        with self._lock:
            return self._rate_bps / 1024.0

    @property
    def enabled(self):
        return self.rate_kb > 0

    def _refill_locked(self, now):
        if self._rate_bps <= 0:
            self._last = now
            return
        elapsed = max(0.0, now - self._last)
        self._last = now
        if elapsed <= 0:
            return
        cap = self._rate_bps * self._burst
        self._tokens = min(cap, self._tokens + elapsed * self._rate_bps)

    def acquire(self, nbytes):
        """阻塞直到允许发送/读取 nbytes；限速关闭时立即返回。"""
        remaining = max(0, int(nbytes or 0))
        if remaining <= 0:
            return 0.0
        slept = 0.0
        while remaining > 0:
            with self._lock:
                bps = self._rate_bps
                if bps <= 0:
                    return slept
                now = self._clock()
                self._refill_locked(now)
                cap = bps * self._burst
                want = min(remaining, max(1024.0, cap * 0.5), remaining)
                if self._tokens <= 0:
                    wait = min(0.25, max(0.005, (want - self._tokens) / bps))
                elif self._tokens >= want:
                    self._tokens -= want
                    remaining -= int(want)
                    continue
                else:
                    take = self._tokens
                    self._tokens = 0.0
                    remaining -= int(take)
                    wait = min(0.25, max(0.005, (want - take) / bps))
            self._sleep(wait)
            slept += wait
        return slept

    def reset(self):
        with self._lock:
            self._tokens = 0.0
            self._last = self._clock()


_GLOBAL_LIMITER = GlobalRateLimiter(0)


def get_limiter():
    return _GLOBAL_LIMITER


def configure(rate_kb=0):
    _GLOBAL_LIMITER.configure(rate_kb)
    return _GLOBAL_LIMITER.rate_kb


def acquire(nbytes):
    return _GLOBAL_LIMITER.acquire(nbytes)


def read_chunk(resp, chunk_size, limiter=None):
    """从 requests/urllib3 风格响应读取一块并计入限速（兼容 iter_content/raw.read）。"""
    lim = limiter if limiter is not None else _GLOBAL_LIMITER
    data = b""
    if hasattr(resp, "read"):
        data = resp.read(chunk_size)
    elif hasattr(resp, "recv"):
        data = resp.recv(chunk_size)
    elif hasattr(resp, "content"):
        data = resp.content
    if data:
        lim.acquire(len(data))
    return data


def iter_throttled(chunks, limiter=None):
    lim = limiter if limiter is not None else _GLOBAL_LIMITER
    for chunk in chunks:
        if chunk:
            lim.acquire(len(chunk))
            yield chunk


def effective_rate_kb(cfg=None, feature_flags=None, capture_mode=None):
    """综合配置计算生效的全局限速 KB/s；0 表示不限速。"""
    cfg = cfg or {}
    flags = feature_flags if isinstance(feature_flags, dict) else (cfg.get("feature_flags") or {})
    candidates = []
    try:
        g = float(cfg.get("global_rate_limit_kb") or 0)
        if g > 0:
            candidates.append(g)
    except Exception:
        pass
    safe_on = bool(flags.get("safe_limit_rate", True))
    mode = str(capture_mode or cfg.get("capture_mode") or "normal")
    if mode == "safe" and safe_on:
        candidates.append(1024.0)
    return min(candidates) if candidates else 0.0


def ytdlp_rate_args(rate_kb):
    try:
        kb = float(rate_kb or 0)
    except Exception:
        kb = 0.0
    if kb <= 0:
        return []
    # yt-dlp 的 --limit-rate 支持 K/M 后缀；整 MB 用 M（如 1024K -> 1M），其余保留 K 精度
    if kb >= 1024 and abs(kb % 1024) < 1e-6:
        val = ("%.3f" % (kb / 1024.0)).rstrip("0").rstrip(".")
        return ["--limit-rate", val + "M"]
    val = ("%.3f" % kb).rstrip("0").rstrip(".")
    return ["--limit-rate", val + "K"]