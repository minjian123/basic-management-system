"""开放接口调用日志内部只读能力端点（`platform.log.open-log-query`，03_02）。

- 鉴权：`require_capability(CAPABILITY_PLATFORM_LOG_OPEN_QUERY)`（只接受服务 JWT 且调用方拥有该能力分配）；
- 路径：`POST /api/v1/platform/internal/audit/open-logs/query`（声明在 `deploy/registry/platform.toml`）；
- 库：平台库只读会话（`get_platform_read_db`）；
- 响应：统一 `ApiResponse[OpenLogQueryResult]`（明细分页 + 统计），不回显敏感值。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from bms_core.api.base import BaseRouter
from bms_core.api.capability import require_capability
from bms_core.api.deps import get_metrics, get_platform_read_db
from bms_core.core.config import get_settings
from bms_core.db.session import DbSession
from bms_core.metrics.base import BaseMetrics
from bms_core.schemas.common import ApiResponse
from bms_platform.capabilities import CAPABILITY_PLATFORM_LOG_OPEN_QUERY
from bms_platform.domains.log.schemas.open_log import OpenLogQueryRequest, OpenLogQueryResult
from bms_platform.domains.log.services.open_log_query import OpenLogQueryService

__all__ = ["router"]

router = BaseRouter(
    key="platform_internal_open_logs",
    prefix="/platform/internal/audit/open-logs",
    tags=["platform-internal"],
    dependencies=[Depends(require_capability(CAPABILITY_PLATFORM_LOG_OPEN_QUERY))],
)

DbDep = Annotated[DbSession, Depends(get_platform_read_db)]
MetricsDep = Annotated[BaseMetrics, Depends(get_metrics)]


@router.post("/query")
async def query_open_logs(
    session: DbDep, metrics: MetricsDep, req: OpenLogQueryRequest
) -> ApiResponse[OpenLogQueryResult]:
    """查询开放接口调用日志明细分页与统计（只读能力）。

    Args:
        session: 平台库只读会话。
        metrics: 指标器（拒绝计数）。
        req: 查询请求（租户主键 + 筛选 + 排序白名单 + 分页）。

    Returns:
        ApiResponse: 统一响应，data 为明细分页与统计。
    """
    service = OpenLogQueryService(session, get_settings().audit_log, metrics=metrics)
    return ApiResponse.ok(await service.query(req))
