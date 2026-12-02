"""数据变更审计造数助手（只造数、不建表、不自建会话）。

为什么复用 log 域的写入器：字段级审计行的链字段（`prev_hash` / `record_hash`）由
`bms_platform.domains.log.services.writer.AuditLogWriter` 统一计算，用例自己插行就得自造第二套
哈希实现——那样链校验用例会因哈希口径不同而失真。写入器内部 `ensure_shard` 在分片已存在时
直接返回（分片与台账由初始化通道预建，见 `tests_support/shared_db.py`），全程零 DDL。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **只写自己的行**：`event_id` / `table_name` / `domain_key` / `field` 由用例命名空间派生；
  `tenant_id` 同时是**链分组键**（两例共用会让并发写入读到同一 `prev_hash`，链立刻断），故每例独立；
- **不篡改他人行**：链断裂分支由基座校验器专项用例承担，本模块只写合法链行；
- **写入即提交**：端点另开只读会话读取，未提交的行它看不到。

发生时间一律取「当前时刻往前几分钟」（仍在**当月**分片内，且排序稳定）；不允许跨越到未预建的月份。
"""

from __future__ import annotations

from datetime import timedelta

from bms_core.audit.sha256 import Sha256HashChain
from bms_core.db.session import DbSession
from bms_platform.domains.log.services.writer import AuditLogWriter
from tests_support.log import data_audit_event, event_row_id, utc_now

__all__ = ["seed_data_audit"]


async def seed_data_audit(
    session: DbSession,
    *,
    event_id: str,
    tenant_id: int | None,
    table_name: str,
    field: str = "name",
    model_id: int = 1,
    operator_id: int | None = None,
    domain_key: str | None = None,
    old_value: str | None = None,
    new_value: str | None = None,
    minutes_ago: int = 1,
) -> int:
    """写一条字段级变更审计行（当月分片）并返回其主键。

    Args:
        session: 平台库会话（分片表所在库）。
        event_id: 事件幂等键（用例按命名空间派生，重复即幂等跳过）。
        tenant_id: 租户主键（链分组键；None = 平台级链）。
        table_name: 被审计的逻辑表名。
        field: 变更字段名。
        model_id: 被审计记录主键（落 `record_id`）。
        operator_id: 操作人主键。
        domain_key: 业务域归属。
        old_value: 变更前值（JSON 文本）。
        new_value: 变更后值（JSON 文本）。
        minutes_ago: 发生时间在「当前时刻」之前多少分钟（当月内，仅用于排序稳定）。

    Returns:
        int: 审计行主键。
    """
    event = data_audit_event(
        event_id=event_id,
        tenant_id=tenant_id,
        table=table_name,
        field=field,
        model_id=model_id,
        old_value=old_value,
        new_value=new_value,
        operator_id=operator_id,
        domain_key=domain_key,
        occurred_at=utc_now() - timedelta(minutes=minutes_ago),
    )
    await AuditLogWriter(session, Sha256HashChain()).write(event)
    # 写入器只负责落行（事务归调用方）：端点另开只读会话读取，不提交就看不到。
    await session.commit()
    return await event_row_id(session, "data_audit", event_id)
