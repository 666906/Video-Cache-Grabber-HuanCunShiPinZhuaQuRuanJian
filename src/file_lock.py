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

    def __init__(self, target, timeout=8.0):
        # R8：同一文件的不同写法（相对路径/8.3 短名/大小写/符号链接）必须映射到同一锁，
        # 因此先 realpath + abspath 归一，再拼 .lock。
        self.target_path = os.path.realpath(os.path.abspath(str(target)))
        self.path = self.target_path + ".lock"
        self.timeout = float(timeout)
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
        # R8：deadline 只计算一次，线程锁等待与文件锁重试共享同一总超时预算。
        budget = max(0.0, self.timeout)
        deadline = time.time() + budget
        self._rlock = _path_rlock(self.path)
        remain = deadline - time.time()
        if budget <= 0:
            got = self._rlock.acquire(blocking=False)
        else:
            got = remain > 0 and self._rlock.acquire(timeout=max(0.001, remain))
        if not got:
            self._rlock = None
            raise TimeoutError("file lock timeout: " + self.path)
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
                    remain = deadline - time.time()
                    if remain <= 0:
                        raise TimeoutError("file lock timeout: " + self.path)
                    time.sleep(min(0.02, remain))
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