"""开放接口调用日志查询契约：只读能力请求 / 明细 / 统计 / 结果（03_02）。

- 请求体 `OpenLogQueryRequest`：租户主键必填（调用方当前租户，服务端强制过滤）+ 精确筛选 +
  排序白名单（`occurred_at` / `cost_time` / `status` / `id`）+ 分页；
- 明细 `OpenLogItem` 与 `sys_open_log` 字段同构（含链哈希字段，不含令牌 / 密钥等敏感值）；
- 统计 `OpenLogStats`：与筛选集合同范围的调用量 / 失败量 / 失败率 / 平均耗时。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import ConfigDict, Field

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.base import CONTRACT_COLLECTION, BaseSchema, SnowflakeIdStr

__all__ = [
    "OpenLogItem",
    "OpenLogQueryRequest",
    "OpenLogQueryResult",
    "OpenLogStats",
]


class OpenLogQueryRequest(BaseSchema):
    """开放调用日志查询请求（`platform.log.open-log-query`）。"""

    tenant_id: SnowflakeIdStr = Field(description="租户主键（调用方当前租户；服务端强制过滤）")
    client_id: str | None = Field(default=None, max_length=64, description="调用方应用标识（精确）")
    path: str | None = Field(default=None, max_length=512, description="请求路径（精确）")
    method: str | None = Field(default=None, max_length=8, description="HTTP 方法（精确）")
    result: Literal["success", "failed"] | None = Field(default=None, description="调用结果（success / failed）")
    status: int | None = Field(default=None, ge=100, le=599, description="HTTP 状态码（精确）")
    occurred_from: datetime | None = Field(default=None, description="事件时间下界（UTC，含）")
    occurred_to: datetime | None = Field(default=None, description="事件时间上界（UTC，含）")
    sort_by: Literal["occurred_at", "cost_time", "status", "id"] = Field(
        default="occurred_at", description="排序字段（白名单）"
    )
    sort_order: Literal["asc", "desc"] = Field(default="desc", description="排序方向")
    page: int = Field(default=1, ge=1, description="页码（从 1 起）")
    size: int = Field(default=20, ge=1, le=200, description="每页条数（默认 20，上限 200）")


class OpenLogItem(BaseSchema):
    """开放调用日志明细（字段与 `sys_open_log` 同构）。"""

    model_config = ConfigDict(from_attributes=True)

    id: SnowflakeIdStr = Field(description="日志主键（雪花 ID）")
    event_id: str = Field(description="事件幂等键")
    tenant_id: SnowflakeIdStr | None = Field(default=None, description="租户主键（无租户为空）")
    client_id: str = Field(description="调用方应用标识")
    method: str = Field(description="HTTP 方法")
    path: str = Field(description="请求路径（不含查询串）")
    ip: str | None = Field(default=None, description="客户端 IP")
    status: int = Field(description="HTTP 状态码")
    cost_time: int | None = Field(default=None, description="耗时（毫秒）")
    error_code: str | None = Field(default=None, description="业务错误码（成功为空）")
    error_msg: str | None = Field(default=None, description="错误摘要（已脱敏并截断 512 字符）")
    occurred_at: datetime = Field(description="事件发生时间（UTC）")
    prev_hash: str = Field(description="前一条记录哈希")
    record_hash: str = Field(description="本条记录哈希")
    created_at: datetime = Field(description="写入时间（UTC）")


class OpenLogStats(BaseSchema):
    """开放调用日志统计（与筛选集合同范围的全量汇总）。"""

    total_calls: int = Field(description="调用总数")
    failed_calls: int = Field(description="失败调用数（状态码 >= 400）")
    failure_rate: float = Field(description="失败率（0~1 浮点；无调用为 0.0）")
    avg_cost_time_ms: float = Field(description="平均耗时（毫秒；无耗时记录为 0.0）")


class OpenLogQueryResult(BaseSchema):
    """开放调用日志查询结果（分页明细 + 统计）。"""

    list: Annotated[ConcurrentStableList[OpenLogItem], CONTRACT_COLLECTION] = Field(description="当前页明细")
    total: int = Field(description="符合条件的总记录数")
    page: int = Field(description="页码")
    size: int = Field(description="每页条数")
    stats: OpenLogStats = Field(description="调用量与失败率统计")
