"""开放接口调用日志管理面契约：明细 / 统计 / 分页响应（03_02）。

- 字段与 `platform.log.open-log-query` 只读能力返回同构（雪花 ID 为字符串）；
- 响应沿用分页结构 `{list, total, page, size}` 并追加 `stats`（调用量 / 失败率统计）；
- 不回显敏感值（`error_msg` 已在写入前脱敏并截断 512 字符）。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from bms_core.schemas.base import BaseSchema, SnowflakeIdStr
from bms_core.schemas.pagination import BasePageResponse

__all__ = ["OpenLogItem", "OpenLogPage", "OpenLogStats"]


class OpenLogItem(BaseSchema):
    """开放调用日志明细。"""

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


class OpenLogPage(BasePageResponse[OpenLogItem]):
    """开放调用日志分页响应（明细 + 统计）。"""

    stats: OpenLogStats = Field(description="调用量与失败率统计")
