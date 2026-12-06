"""测试库访问门——**历史空壳**（门已整体删除，2026-11-30）。

为什么退场：门是 SQLite 单写者时代的补丁——用跨进程读写锁把「库级读写独占」变成操作级排队。
现在并发由**真库**承担：测试库唯一连 PostgreSQL，行锁与事务隔离取代排队。

门实现（`bms_core.db.gate` 钩子层、`GATE_CRITICAL_WAIT`、`shared_window` 等）已全部删除；
本模块只剩常量与空实现，**唯一残留引用方是性能微基准** `scripts/tools/perf/perf_micro.py`
（指标 `gate_cycle` / `write_gate`），该脚本待缩编后本文件一并删除。

**新增代码不得引用本模块**，更不得再往这里加锁或等待。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager

__all__ = (
    "PLATFORM_GATE",
    "TENANT_GATE",
    "close_gates",
    "gate_scope",
    "reset_gates",
    "write_window",
)

PLATFORM_GATE = "platform"
"""平台库身份（保留给诊断与归一化；不再对应任何锁）。"""

TENANT_GATE = "tenant"
"""租户库身份（同上）。"""


@asynccontextmanager
async def gate_scope(name: str, *, read_only: bool, wait: float | None = None) -> AsyncGenerator[None]:
    """空区间（门已退场）。

    Args:
        name: 库身份（未使用）。
        read_only: 读写意图（未使用）。
        wait: 等待上限（未使用）。

    Yields:
        None: 什么都不做。
    """
    del name, read_only, wait
    yield


def write_window(db_key: str) -> AbstractAsyncContextManager[None]:
    """空区间（门已退场）。

    Args:
        db_key: 数据源键（未使用）。

    Returns:
        AbstractAsyncContextManager[None]: 空上下文。
    """
    del db_key
    return _null_window()


@asynccontextmanager
async def _null_window() -> AsyncGenerator[None]:
    """空上下文实现。

    Yields:
        None: 什么都不做。
    """
    yield


def close_gates() -> None:
    """空实现（门已退场；会话收尾钩子仍在调）。"""


def reset_gates() -> None:
    """空实现（门已退场；用例隔离钩子仍在调）。"""
