"""跨进程测试锁（已退场，2026-11-27 拍板）。

历史：单库化后在 SQLite 上用 `.cache/test/*.lock` 串行「先查后写 / 先查后建」，并配套心跳刷新与
陈旧判定（Windows `unlink` 被读句柄拒绝会产生残锁，需要自愈）。

现状：并发由档位承担——并行档 PostgreSQL 用行锁与事务隔离，串行档单 worker 无竞争。本模块只保留
`file_lock` 与 `DEFAULT_TIMEOUT` 两个名字供调用点过渡：直通、不建文件、不等待、不抛超时。
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

__all__ = ("DEFAULT_TIMEOUT", "file_lock")

DEFAULT_TIMEOUT = 10.0
"""保留常量（调用点仍在引用）；锁已退场，该值不参与任何等待。"""


@contextmanager
def file_lock(name: str, *, timeout: float = DEFAULT_TIMEOUT) -> Generator[None]:
    """空区间（跨进程锁已退场）。

    Args:
        name: 锁名（未使用，保留签名）。
        timeout: 等锁上限（未使用，保留签名）。

    Yields:
        None: 什么都不做。
    """
    del name, timeout
    yield
