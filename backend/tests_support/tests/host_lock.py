"""测试套件内同时启停多个自定义宿主的串行锁（避免共享 Redis 引擎锁键冲突）。"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from tests_support.system_manifest import runtime_dir

__all__ = ("host_test_lock",)

_STALE_SECONDS = 180.0


@contextmanager
def host_test_lock() -> Generator[None]:
    """同一进程树内串行化自定义宿主 start→stop 窗口（仅测试侧编排保护）。"""
    lock = runtime_dir() / "test_host_serial.lock"
    deadline = time.time() + _STALE_SECONDS
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            break
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except OSError:
                continue
            if age > _STALE_SECONDS:
                lock.unlink(missing_ok=True)
                continue
            if time.time() > deadline:
                raise TimeoutError(f"等待宿主测试串行锁超时：{lock}") from None
            threading.Event().wait(0.1)
    try:
        yield
    finally:
        Path(lock).unlink(missing_ok=True)
