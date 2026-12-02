"""审计日志域造数助手（只造信封、只读分片行；不建表、不自建会话）。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库**：三类分片（`sys_operation_log_yyyyMM` / `sys_login_log_yyyyMM` /
  `sys_data_audit_log_yyyyMM`）与台账 `sys_audit_shard` 由**初始化通道**建好
  （`tests_support/shared_db.py::_ensure_audit_shards`，与生产启动钩子同源）；用例侧只做 DML，
  绝不触发运行期建表；
- **只写自己的行**：`tenant_id` 由用例命名空间派生（它同时是**链分组键**——两个用例共用
  一个租户键会让并发写入各自读到同一 `prev_hash`，链立刻断），`module` / `action` / `path` /
  `username` 同样按命名空间派生，查询断言一律「时间范围 + 主键集合限定 + 包含性」；
- **不篡改他人行**：链断裂分支由基座 `bms_core.audit.verifier` 的专项用例承担（其模块已登记
  覆盖待补），本域用例只在「本月分片」上断言合法链，不构造坏行——坏行会让并行 worker 的
  整月校验一起失败。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select

from bms_core.audit.events import DATA_CHANGED_EVENT, LOGIN_LOG_EVENT, OPERATION_LOG_EVENT
from bms_core.audit.shards import (
    LOGIC_TABLES,
    build_shard_table,
    month_key,
    month_shift,
    shard_table_name,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.db.session import DbSession
from bms_core.events.base import EventEnvelope

__all__ = [
    "LOGIC_TABLES",
    "current_month",
    "data_audit_event",
    "event_row_id",
    "login_event",
    "month_pair",
    "operation_event",
    "raw_event",
    "shard_rows",
    "utc_now",
]


def utc_now() -> datetime:
    """当前 UTC naive 时间（与库内存储口径一致）。

    Returns:
        datetime: 当前时刻（无时区信息，按 UTC 解释）。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def current_month() -> str:
    """当前分片月份（`yyyyMM`，由真实时钟派生）。

    Returns:
        str: 月份键。
    """
    return month_key(utc_now())


def month_pair() -> tuple[str, str]:
    """初始化通道预建的月份对（当月、次月），用于断言台账内容。

    Returns:
        tuple[str, str]: （当月, 次月）。
    """
    current = current_month()
    return current, month_shift(current, 1)


def raw_event(
    event_type: str,
    payload: ConcurrentStableDict[str, object] | None = None,
    *,
    event_id: str | None = None,
    tenant_id: str | None = None,
    occurred_at: datetime | None = None,
) -> EventEnvelope:
    """构造任意事件信封（毒消息 / 缺字段分支用）。

    Args:
        event_type: 事件类型（含未知类型）。
        payload: 事件载荷（None = 空载荷）。
        event_id: 幂等键。
        tenant_id: 租户主键（信封级，作业链键用）。
        occurred_at: 事件发生时间。

    Returns:
        EventEnvelope: 事件信封。
    """
    return EventEnvelope(
        event_type=event_type,
        payload=payload if payload is not None else ConcurrentStableDict(),
        event_id=event_id,
        tenant_id=tenant_id,
        occurred_at=occurred_at,
    )


def operation_event(
    *,
    event_id: str,
    tenant_id: int | str | None = None,
    module: str = "test",
    action: str = "query",
    method: str = "POST",
    path: str = "/api/v1/demo",
    status: int | str = 200,
    user_id: int | str | None = None,
    username: str | None = None,
    occurred_at: datetime | None = None,
    **payload_extra: object,
) -> EventEnvelope:
    """构造一条操作日志事件（`sys.operation.logged`）。

    Args:
        event_id: 幂等键。
        tenant_id: 租户主键（链分组键；用例须派生）。
        module: 模块。
        action: 动作 / 权限码。
        method: HTTP 方法。
        path: 请求路径。
        status: HTTP 状态码。
        user_id: 操作人主键。
        username: 操作账号快照。
        occurred_at: 事件发生时间。
        **payload_extra: 其余载荷字段（如 `query` / `params` / `ip` / `cost_time`）。

    Returns:
        EventEnvelope: 事件信封。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "module": module,
            "action": action,
            "method": method,
            "path": path,
            "status": status,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "username": username,
        }
    )
    for key, value in payload_extra.items():
        payload.set(key, value)
    return raw_event(OPERATION_LOG_EVENT, payload, event_id=event_id, occurred_at=occurred_at)


def login_event(
    *,
    event_id: str,
    tenant_id: int | str | None = None,
    username: str = "tester",
    status: str = "success",
    fail_reason: str | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
    user_id: int | str | None = None,
    occurred_at: datetime | None = None,
) -> EventEnvelope:
    """构造一条登录日志事件（`sys.login.logged`）。

    Args:
        event_id: 幂等键。
        tenant_id: 租户主键（链分组键；用例须派生）。
        username: 登录名。
        status: 结果（`success` / `failed`）。
        fail_reason: 失败原因。
        ip: 客户端 IP。
        user_agent: User-Agent。
        user_id: 命中用户主键。
        occurred_at: 事件发生时间。

    Returns:
        EventEnvelope: 事件信封。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "username": username,
            "status": status,
            "fail_reason": fail_reason,
            "ip": ip,
            "user_agent": user_agent,
            "tenant_id": tenant_id,
            "user_id": user_id,
        }
    )
    return raw_event(LOGIN_LOG_EVENT, payload, event_id=event_id, occurred_at=occurred_at)


def data_audit_event(
    *,
    event_id: str,
    tenant_id: int | str | None = None,
    table: str = "sys_demo",
    field: str = "name",
    model_id: int | str | None = 1,
    old_value: str | None = None,
    new_value: str | None = None,
    operator_id: int | str | None = None,
    domain_key: str | None = None,
    occurred_at: datetime | None = None,
) -> EventEnvelope:
    """构造一条字段级审计事件（`sys.data.changed`）。

    Args:
        event_id: 幂等键。
        tenant_id: 租户主键（链分组键；用例须派生）。
        table: 源表名。
        field: 字段名。
        model_id: 行主键（写入时落 `record_id`）。
        old_value: 旧值。
        new_value: 新值。
        operator_id: 操作人主键。
        domain_key: 业务域键（超长按 64 截断）。
        occurred_at: 事件发生时间。

    Returns:
        EventEnvelope: 事件信封。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "table": table,
            "field": field,
            "model_id": model_id,
            "old_value": old_value,
            "new_value": new_value,
            "operator_id": operator_id,
            "domain_key": domain_key,
            "tenant_id": tenant_id,
        }
    )
    return raw_event(DATA_CHANGED_EVENT, payload, event_id=event_id, occurred_at=occurred_at)


async def event_row_id(session: DbSession, log_type: str, event_id: str) -> int:
    """按事件幂等键取当前分片内的日志主键（详情端点 / 服务断言用）。

    Args:
        session: 平台库会话。
        log_type: 日志类型（`operation` / `login` / `data_audit`）。
        event_id: 事件幂等键。

    Returns:
        int: 日志主键。
    """
    table = build_shard_table(log_type, shard_table_name(log_type, current_month()))
    result = await session.execute(select(table.c.id).where(table.c.event_id == event_id).limit(1))
    return int(result.scalar_one())


async def shard_rows(
    session: DbSession,
    log_type: str,
    month: str,
    *,
    tenant_id: int | None,
) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
    """读取某租户在某月分片内的全部行（主键升序；链断言与详情断言共用）。

    Args:
        session: 平台库会话。
        log_type: 日志类型（`operation` / `login` / `data_audit`）。
        month: 分片月份（`yyyyMM`）。
        tenant_id: 租户主键（None = 平台级链）。

    Returns:
        ConcurrentStableList[ConcurrentStableDict[str, object]]: 行映射（按主键升序）。
    """
    table = build_shard_table(log_type, shard_table_name(log_type, month))
    condition = table.c.tenant_id.is_(None) if tenant_id is None else table.c.tenant_id == tenant_id
    result = await session.execute(select(table).where(condition).order_by(table.c.id))
    return ConcurrentStableList(ConcurrentStableDict(dict(row)) for row in result.mappings().all())
