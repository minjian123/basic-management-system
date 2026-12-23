"""开放接口调用日志查询端点：`GET /api/v1/open/logs`（03_02）。

- 鉴权：`require_auth` + `open:view`；强制仅当前租户（租户主键经能力入参传平台，平台侧强制过滤）；
- 筛选：调用方（精确）/ 接口路径（精确）/ 方法（精确）/ 结果（`success` / `failed`）/ 状态码（精确）/
  时间范围（UTC 闭区间）；排序白名单 `occurred_at`（默认）/ `cost_time` / `status` / `id`，方向 `asc` / `desc`
  （默认 `desc`）；非法排序 / 结果值由参数校验按 `10001` 拒绝；
- 时间范围复用 `[audit_log]` 口径（缺省回看 / 最大跨度），本地先行收敛（`90203`）；平台侧兜底复核；
- 取数经平台只读能力 `platform.log.open-log-query`（`degrade=none`，不可达 / 响应非法统一 `10007/503`）；
- 响应分页 `{list, total, page, size}` 追加 `stats`，明细不含敏感值。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import Depends, Query, Request

from bms_core.api.base import BaseRouter, page_query, require_auth
from bms_core.api.deps import get_service_client
from bms_core.audit.query_range import resolve_query_range
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.core.exceptions import AuthError
from bms_core.db.tenant import current_tenant_id_str
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_core.schemas.pagination import BasePageQuery
from bms_open.domains.open.schemas.open_log import OpenLogItem, OpenLogPage, OpenLogStats
from bms_open.domains.open.services.open_log_query import OpenLogQueryClient, OpenLogQueryOutcome

__all__ = ["router"]

router = BaseRouter(
    key="open_logs",
    prefix="/open/logs",
    tags=["open"],
    dependencies=[Depends(require_auth)],
)

PageDep = Annotated[BasePageQuery, Depends(page_query)]
ClientIdQuery = Annotated[str | None, Query(description="调用方应用标识（精确）", max_length=64)]
PathQuery = Annotated[str | None, Query(description="请求路径（精确）", max_length=512)]
MethodQuery = Annotated[str | None, Query(description="HTTP 方法（精确）", max_length=8)]
ResultQuery = Annotated[Literal["success", "failed"] | None, Query(description="调用结果筛选")]
StatusQuery = Annotated[int | None, Query(description="HTTP 状态码（精确）", ge=100, le=599)]
OccurredFromQuery = Annotated[datetime | None, Query(description="事件时间下界（UTC，含）")]
OccurredToQuery = Annotated[datetime | None, Query(description="事件时间上界（UTC，含）")]
SortByQuery = Annotated[
    Literal["occurred_at", "cost_time", "status", "id"],
    Query(description="排序字段（白名单：occurred_at / cost_time / status / id）"),
]
SortOrderQuery = Annotated[Literal["asc", "desc"], Query(description="排序方向（asc / desc）")]


@router.get(
    "",
    dependencies=[Depends(require_permission("open:view"))],
    openapi_extra={"x-error-codes": [10001, 10007, 90203]},
)
async def list_open_logs(
    request: Request,
    page: PageDep,
    client_id: ClientIdQuery = None,
    path: PathQuery = None,
    method: MethodQuery = None,
    result: ResultQuery = None,
    status: StatusQuery = None,
    occurred_from: OccurredFromQuery = None,
    occurred_to: OccurredToQuery = None,
    sort_by: SortByQuery = "occurred_at",
    sort_order: SortOrderQuery = "desc",
) -> ApiResponse[OpenLogPage]:
    """开放接口调用日志分页查询与统计（仅当前租户）。

    Args:
        request: 请求对象（取服务间调用客户端）。
        page: 分页参数（页码 / 每页条数）。
        client_id: 调用方应用标识（精确）。
        path: 请求路径（精确）。
        method: HTTP 方法（精确）。
        result: 结果筛选（success / failed）。
        status: HTTP 状态码（精确）。
        occurred_from: 事件时间下界（UTC）。
        occurred_to: 事件时间上界（UTC）。
        sort_by: 排序字段（白名单）。
        sort_order: 排序方向。

    Returns:
        ApiResponse: 分页明细与调用量 / 失败率统计。

    Raises:
        AuthError: 缺少租户上下文（20001/401）。
        LogTimeRangeExceededError: 结束早于开始或跨度超限（90203）。
        ServiceUnavailableError: 平台只读能力不可用 / 响应非法（10007/503）。
    """
    tenant_id = current_tenant_id_str()
    if not tenant_id:
        raise AuthError("缺少租户标识")
    now = datetime.now(UTC).replace(tzinfo=None)
    start, end = resolve_query_range(get_settings().audit_log, occurred_from, occurred_to, now=now)
    client = OpenLogQueryClient(client=get_service_client(request))
    outcome = await client.query(
        tenant_id=tenant_id,
        client_id=client_id,
        path=path,
        method=method,
        result=result,
        status=status,
        occurred_from=start,
        occurred_to=end,
        sort_by=sort_by,
        sort_order=sort_order,
        page=page.page,
        size=page.size,
    )
    return ApiResponse.ok(_page_of(outcome))


def _page_of(outcome: OpenLogQueryOutcome) -> OpenLogPage:
    """把能力值对象装配为响应契约。

    Args:
        outcome: 平台能力返回的查询结果。

    Returns:
        OpenLogPage: 响应契约。
    """
    items = ConcurrentStableList(
        OpenLogItem(
            id=item.id,
            event_id=item.event_id,
            tenant_id=item.tenant_id,
            client_id=item.client_id,
            method=item.method,
            path=item.path,
            ip=item.ip,
            status=item.status,
            cost_time=item.cost_time,
            error_code=item.error_code,
            error_msg=item.error_msg,
            occurred_at=item.occurred_at,
            prev_hash=item.prev_hash,
            record_hash=item.record_hash,
            created_at=item.created_at,
        )
        for item in outcome.items
    )
    stats = OpenLogStats(
        total_calls=outcome.stats.total_calls,
        failed_calls=outcome.stats.failed_calls,
        failure_rate=outcome.stats.failure_rate,
        avg_cost_time_ms=outcome.stats.avg_cost_time_ms,
    )
    return OpenLogPage(
        list=items,
        total=outcome.total,
        page=outcome.page,
        size=outcome.size,
        stats=stats,
    )
