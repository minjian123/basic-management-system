"""应用台账读写（16-3）：`sys_seed_ledger` 的预检只读查询与分支内写入。

口径（详设 §3）：

| 操作 | 时机 | 说明 |
| --- | --- | --- |
| 读 | 预检（事务外）与分支内复核 | 按 `name` 取本库未删台账行；软删除行视为未应用 |
| 写 | 与种子数据同一会话、同一分支事务 | 成功写入后 upsert 版本 / 指纹 / 时间 / 形态 / 四类计数 |
| 冲突 | 判定为拒绝 | 不写台账，整体回滚 |
| 退役 | 声明删除或 `status=retired` | 台账行软删除（本轮只留语义，触发点归后续任务） |

**为什么台账与数据同库同事务**：离线脚本只保证单库原子，台账必须与数据同库才能自洽；写入失败
与数据一起回滚，不出现「数据已写、台账未记」。

**为什么读用连接、写用会话**：预检在事务外只有只读连接（异步），分支内才有事务会话（同步门面 /
异步）；两处都用 Core 语句，避免 ORM 事件与身份上下文依赖。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Protocol, cast

from sqlalchemy import Table, insert, select, update

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.id import id_generator
from bms_core.models.platform.seed_ledger import SysSeedLedger
from bms_core.seed.state import LedgerState

__all__ = ["read_ledger", "read_retired_count", "write_ledger"]

SOURCE_ENGINE = "engine"
"""执行形态：执行器写入（脚本形态由 16-4 传 `script`）。"""


class Executable(Protocol):
    """可执行 Core 语句的对象（异步连接 / 同步或异步会话的共同能力）。"""

    async def execute(self, statement: Any) -> Any:
        """执行语句。

        Args:
            statement: SQLAlchemy 语句。

        Returns:
            Any: 结果集。
        """
        ...


async def read_ledger(source: Executable, name: str) -> LedgerState | None:
    """按种子名读本库台账（软删除行视为未应用）。

    Args:
        source: 只读连接或事务会话（具备 `execute`）。
        name: 种子名。

    Returns:
        LedgerState | None: 应用态（未应用 / 已软删返回 None）。
    """
    table = cast("Table", SysSeedLedger.__table__)
    statement = (
        select(table.c.declared_version, table.c.content_hash)
        .where(table.c.name == name, table.c.deleted_at.is_(None))
        .limit(1)
    )
    row = (await source.execute(statement)).first()
    if row is None:
        return None
    return LedgerState(declared_version=int(row[0]), content_hash=str(row[1]))


async def read_retired_count(source: Executable, name: str) -> int:
    """读本库台账记录的上一次清退行数（未应用 / 已软删返回 0）。

    清退是软删除，统计探针按存活行快照求差算不出；报告「清退」列在执行提交后经本函数回填。

    Args:
        source: 只读连接或事务会话（具备 `execute`）。
        name: 种子名。

    Returns:
        int: 上一次清退行数。
    """
    table = cast("Table", SysSeedLedger.__table__)
    statement = select(table.c.retired_count).where(table.c.name == name, table.c.deleted_at.is_(None)).limit(1)
    row = (await source.execute(statement)).first()
    return int(row[0]) if row is not None else 0


async def write_ledger(
    session: Executable,
    *,
    name: str,
    db_key: str,
    declared_version: int,
    content_hash: str,
    inserted: int = 0,
    updated: int = 0,
    skipped: int = 0,
    retired: int = 0,
    source: str = SOURCE_ENGINE,
) -> None:
    """写应用台账（同一分支事务内 upsert；软删行保留、重新应用新建行）。

    Args:
        session: 分支事务会话（异步或同步门面）。
        name: 种子名。
        db_key: 展开后的目标库键（审计与对账用）。
        declared_version: 本次应用的声明版本。
        content_hash: 本次应用的内容指纹。
        inserted: 本次新建行数。
        updated: 本次更新行数。
        skipped: 本次跳过行数。
        retired: 本次清退行数。
        source: 执行形态（`engine` / `script`）。
    """
    table = cast("Table", SysSeedLedger.__table__)
    now = datetime.now(UTC).replace(tzinfo=None)
    current = (
        await session.execute(select(table.c.id).where(table.c.name == name, table.c.deleted_at.is_(None)).limit(1))
    ).first()
    counts: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    counts.set("db_key", db_key)
    counts.set("declared_version", declared_version)
    counts.set("content_hash", content_hash)
    counts.set("applied_at", now)
    counts.set("source", source)
    counts.set("inserted_count", inserted)
    counts.set("updated_count", updated)
    counts.set("skipped_count", skipped)
    counts.set("retired_count", retired)
    counts.set("updated_at", now)
    if current is None:
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        payload.set("id", id_generator.next_id())
        payload.set("name", name)
        payload.set("created_at", now)
        payload.set("version", 1)
        payload.update(counts)
        await session.execute(insert(table).values(payload))
        return
    values: ConcurrentStableDict[str, object] = ConcurrentStableDict(counts)
    values.set("version", table.c.version + 1)
    await session.execute(update(table).where(table.c.id == current[0]).values(values))
