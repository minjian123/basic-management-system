"""开放调用审计归档流转用例辅助：开放事件构造与临时库表集元数据（阶段十 03_02）。

- `open_call_event(...)`：按业务字段构造 `open.call.logged` 信封；
- `build_platform_metadata()` / `build_archive_metadata()`：临时库建表集（只复制所需模型表，
  不建整平台表集）；建表动作经 `tests_support.init_channel.apply_temporary_schema` 落到一次性库。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast

from sqlalchemy import MetaData, Table

from bms_core.audit.events import build_open_call_event
from bms_core.events.base import EventEnvelope
from bms_core.models.outbox import SysOutbox
from bms_core.models.platform.archive import (
    SysArchiveChainTail,
    SysArchiveLog,
    SysArchivePolicy,
    SysArchiveRecord,
)
from bms_core.models.platform.log import SysAuditShard

__all__ = ["build_archive_metadata", "build_platform_metadata", "open_call_event", "write_open_call_events"]


def build_platform_metadata() -> MetaData:
    """开放调用审计归档流转所需的平台库表集（归档策略 / 执行记录 / 链尾 / 分片台账 / 发件箱）。

    Returns:
        MetaData: 仅含上述五张表的建表集元数据。
    """
    metadata = MetaData()
    for table in (
        SysArchivePolicy.__table__,
        SysArchiveLog.__table__,
        SysArchiveChainTail.__table__,
        SysAuditShard.__table__,
        SysOutbox.__table__,
    ):
        cast("Table", table).to_metadata(metadata)
    return metadata


def build_archive_metadata() -> MetaData:
    """开放调用审计归档流转所需的归档库表集（归档数据行）。

    Returns:
        MetaData: 仅含 `sys_archive_record` 的建表集元数据。
    """
    metadata = MetaData()
    cast("Table", SysArchiveRecord.__table__).to_metadata(metadata)
    return metadata


def open_call_event(
    *,
    event_id: str,
    tenant_id: int | str | None,
    occurred_at: datetime,
    client_id: str = "client-a",
    method: str = "POST",
    path: str = "/api/open/v1/demo",
    ip: str = "10.0.0.1",
    status: int = 200,
    cost_time: int = 12,
    error_code: str = "",
    error_msg: str = "",
) -> EventEnvelope:
    """构造一条开放调用审计事件（业务字段直传 `build_open_call_event`）。

    Args:
        event_id: 事件幂等键。
        tenant_id: 租户主键（可为空串 → 平台级链）。
        occurred_at: 事件发生时间（UTC naive）。
        client_id: 调用方应用标识。
        method: HTTP 方法。
        path: 请求路径。
        ip: 来源 IP。
        status: HTTP 状态码。
        cost_time: 耗时（毫秒）。
        error_code: 业务错误码。
        error_msg: 错误摘要。

    Returns:
        EventEnvelope: 事件信封。
    """
    return build_open_call_event(
        event_id=event_id,
        tenant_id=None if tenant_id in (None, "") else str(tenant_id),
        client_id=client_id,
        method=method,
        path=path,
        ip=ip,
        status=status,
        cost_time=cost_time,
        error_code=error_code,
        error_msg=error_msg,
        occurred_at=occurred_at,
    )


async def write_open_call_events(session: Any, events: Any) -> int:
    """把开放调用审计事件经真实写入器落 `sys_open_log` 分片并提交（系统档 E2E 用）。

    为什么放测试支撑：`open` 服务测试不得直接导入他服务包（服务边界护栏），
    而落库链路的链哈希与字段映射必须复用平台真实 `AuditLogWriter`，故由共享测试支撑承载。
    调用方负责只传入本用例命名空间校验过的事件；幂等跳过不计入返回数。

    Args:
        session: 平台库会话（分片表所在库）。
        events: 已校验事件信封序列（`ConcurrentStableList[EventEnvelope]`）。

    Returns:
        int: 实际写入条数（幂等跳过不计）。
    """
    from bms_core.audit.sha256 import Sha256HashChain
    from bms_platform.domains.log.services.writer import AuditLogWriter

    writer = AuditLogWriter(session, Sha256HashChain())
    written = 0
    for event in events:
        if await writer.write(event):
            written += 1
    await session.commit()
    return written
