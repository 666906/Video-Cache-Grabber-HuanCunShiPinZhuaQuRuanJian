# -*- coding: utf-8 -*-
"""跨进程文件锁（v5.2.9 增强版修订6）。

与 task_store 的 _FileLock 同一套机制：POSIX flock / Windows msvcrt，进程崩溃由内核
自动释放；同时用按路径共享的 RLock 约束同进程多线程。调用方不要在同一线程里嵌套
获取同一路径的锁（内部 RMW 函数应使用无锁版本）。
"""
from __future__ import annotations

import os
import threading
import time

_PATH_LOCKS = {}
_PATH_LOCKS_GUARD = threading.Lock()
_THREAD_STATE = threading.local()


def _path_rlock(path):
    with _PATH_LOCKS_GUARD:
        lk = _PATH_LOCKS.get(path)
        if lk is None:
            lk = threading.RLock()
            _PATH_LOCKS[path] = lk
        return lk


class FileLock:
    """跨进程互斥文件锁；用法 ``with FileLock(target_path, timeout=5.0):``。"""

    def __init__(self, target, timeout=8.0, stale=20.0):
        self.path = str(target) + ".lock"
        self.timeout = float(timeout)
        self.stale = float(stale)
        self._fh = None
        self._rlock = None

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        held = getattr(_THREAD_STATE, "held", None)
        if held is None:
            held = {}
            _THREAD_STATE.held = held
        if held.get(self.path, 0) > 0:
            raise RuntimeError("不允许嵌套获取同一路径文件锁：%s" % self.path)
        self._rlock = _path_rlock(self.path)
        if not self._rlock.acquire(timeout=max(0.2, self.timeout)):
            self._rlock = None
            raise TimeoutError("file lock timeout: " + self.path)
        deadline = time.time() + max(0.2, self.timeout)
        try:
            self._fh = open(self.path, "a+b")
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt
                        self._fh.seek(0, os.SEEK_END)
                        if self._fh.tell() == 0:
                            self._fh.write(b"0")
                            self._fh.flush()
                        self._fh.seek(0)
                        msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held[self.path] = 1
                    return self
                except (OSError, IOError):
                    if time.time() >= deadline:
                        raise TimeoutError("file lock timeout: " + self.path)
                    time.sleep(0.02)
        except Exception:
            try:
                if self._fh is not None:
                    self._fh.close()
            except Exception:
                pass
            self._fh = None
            try:
                self._rlock.release()
            except Exception:
                pass
            self._rlock = None
            raise

    def __exit__(self, exc_type, exc, tb):
        fh, rl = self._fh, self._rlock
        self._fh = None
        self._rlock = None
        held = getattr(_THREAD_STATE, "held", None)
        if held is not None:
            held.pop(self.path, None)
        try:
            if fh is not None:
                try:
                    if os.name == "nt":
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
                try:
                    fh.close()
                except Exception:
                    pass
        finally:
            if rl is not None:
                try:
                    rl.release()
                except Exception:
                    pass
        return False