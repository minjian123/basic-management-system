#!/usr/bin/env python3
"""写库微基准（2026-12-06 缩编）：两项，各跑 N 次，出平均 / p50 / p95。

**为什么从六项缩到两项**：原六项里三项量的是**已退场机制**——文件读写门（`bms_core.testing.locks`）、
`gate_scope` 写门取放、操作系统原生锁（`rwlock` 私有后端）。门锁体系 2026-11-30 整体删除（测试并发
改由 PostgreSQL 行锁与事务隔离承担，见《测试规范》§2 第 9 / 12 条），这些 API 不复存在，硬凑「等价
实现」只会把旧口径的假相等写进基线。

现行口径只保留与**平台真实写入路径**有关的两个粒度：

- `write_cold_connection`：冷连接（`NullPool`）建表 + 写一行 + 提交——含建连、DDL、fsync；
- `write_warm_connection`：复用同一连接写一行——同一库上的**纯写入**成本（与冷连接之差即连接开销）。
"""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing.paths import configure_project_root

DEFAULT_COUNT = 200
"""每项微基准的采样次数（与任务书 §2.3 一致）。"""


@dataclass(frozen=True)
class MicroResult:
    """单项微基准结果。

    Attributes:
        key: 稳定键（基线对比用，勿随意改名）。
        label: 中文口径名。
        count: 采样次数。
        avg_ms: 平均值（毫秒）。
        p50_ms: 中位数（毫秒，最近秩法）。
        p95_ms: p95（毫秒，最近秩法）。
    """

    key: str
    label: str
    count: int
    avg_ms: float
    p50_ms: float
    p95_ms: float


def percentile(samples: ConcurrentStableList[float], quantile: float) -> float:
    """最近秩法百分位（第 ⌈q·n⌉ 个样本）。

    Args:
        samples: 采样值。
        quantile: 分位（0 < q ≤ 1）。

    Returns:
        float: 分位值；空样本返回 0。
    """
    if not samples:
        return 0.0
    ordered = sorted(samples)
    index = max(1, math.ceil(quantile * len(ordered))) - 1
    return ordered[min(index, len(ordered) - 1)]


def summarize(key: str, label: str, samples: ConcurrentStableList[float]) -> MicroResult:
    """把采样值汇总成一行结果（毫秒）。

    Args:
        key: 稳定键。
        label: 中文口径名。
        samples: 采样值（秒）。

    Returns:
        MicroResult: 汇总结果。
    """
    count = len(samples)
    total = 0.0
    for sample in samples:
        total += sample
    average = total / count if count else 0.0
    return MicroResult(
        key=key,
        label=label,
        count=count,
        avg_ms=round(average * 1000, 3),
        p50_ms=round(percentile(samples, 0.50) * 1000, 3),
        p95_ms=round(percentile(samples, 0.95) * 1000, 3),
    )


def _tidy(workdir: Path) -> Path:
    """清掉上一轮的微基准库文件并返回工作目录。

    Args:
        workdir: 微基准工作目录。

    Returns:
        Path: 工作目录（已创建）。
    """
    workdir.mkdir(parents=True, exist_ok=True)
    for path in sorted(workdir.glob("*.db")):
        try:
            path.unlink()
        except OSError:
            continue
    return workdir


async def _create_and_insert(url: str, table: str) -> float:
    """建表 + 写一行 + 提交（`NullPool`，每次冷连接），返回耗时秒数。

    Args:
        url: SQLite 连接串。
        table: 本次使用的表名（每次唯一，避免重名冲突）。

    Returns:
        float: 耗时（秒）。
    """
    started = time.perf_counter()
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, v TEXT)")
            await connection.exec_driver_sql(f"INSERT INTO {table} (v) VALUES ('x')")
    finally:
        await engine.dispose()
    return time.perf_counter() - started


async def _measure_write_cold(count: int, url: str, prefix: str) -> ConcurrentStableList[float]:
    """#1 冷连接：建表 + 写一行 + 提交（每次新建引擎与连接）。"""
    samples: ConcurrentStableList[float] = ConcurrentStableList()
    for index in range(count):
        samples.add(await _create_and_insert(url, f"{prefix}_{index}"))
    return samples


async def _measure_write_warm(count: int, url: str, table: str) -> ConcurrentStableList[float]:
    """#2 温热连接：建一次表，复用同一连接逐次写一行（纯写入成本）。"""
    samples: ConcurrentStableList[float] = ConcurrentStableList()
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.exec_driver_sql(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, v TEXT)")
            await connection.commit()
            for _ in range(count):
                started = time.perf_counter()
                await connection.exec_driver_sql(f"INSERT INTO {table} (v) VALUES ('x')")
                await connection.commit()
                samples.add(time.perf_counter() - started)
    finally:
        await engine.dispose()
    return samples


async def run_micro(backend: Path, count: int = DEFAULT_COUNT) -> ConcurrentStableList[MicroResult]:
    """跑完两项微基准。

    Args:
        backend: `backend/` 目录（微基准库落其 `.cache/perf/micro/`）。
        count: 每项采样次数。

    Returns:
        ConcurrentStableList[MicroResult]: 两项结果（固定顺序：冷连接、温热连接）。
    """
    configure_project_root(str(backend))
    workdir = _tidy(backend / ".cache" / "perf" / "micro")
    # 两项各用一个独立库文件：冷连接项每轮建 200 张表，共用库会把它自己的 fsync 成本推高到温热项上。
    urls = {name: f"sqlite+aiosqlite:///{(workdir / f'{name}.db').as_posix()}" for name in ("cold", "warm")}
    results: ConcurrentStableList[MicroResult] = ConcurrentStableList()
    results.add(
        summarize(
            "write_cold_connection",
            "冷连接：建表 + 写一行 + 提交",
            await _measure_write_cold(count, urls["cold"], "t1"),
        )
    )
    results.add(
        summarize(
            "write_warm_connection",
            "温热连接：复用连接写一行 + 提交",
            await _measure_write_warm(count, urls["warm"], "t2"),
        )
    )
    return results


def run_micro_sync(backend: Path, count: int = DEFAULT_COUNT) -> ConcurrentStableList[MicroResult]:
    """`run_micro` 的同步入口（脚本侧调用）。

    Args:
        backend: `backend/` 目录。
        count: 每项采样次数。

    Returns:
        ConcurrentStableList[MicroResult]: 两项结果。
    """
    return asyncio.run(run_micro(backend, count))
