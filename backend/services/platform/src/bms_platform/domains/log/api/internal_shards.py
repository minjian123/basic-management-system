"""分片表预创建通用内部端点（阶段十三 02_03；服务间调用，不经网关）。

- **鉴权**：`require_service()`（只接受服务 JWT；用户票据 / 网关票据一律拒）。
- **入口**：按分片注册表已启用项驱动通用预创建（当前覆盖四类审计日志）；`ai_chat_log` 等
  `planned` 预留项不进入类型 / 请求矩阵。
- **结果**：返回计划月份 / 类型 / 逻辑表 / 新建 / 已存在 / 失败数与失败明细；部分类型失败
  仍返回统一成功响应（code 0），由调用方（内置任务）据 `failed` 转任务失败终态。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from bms_core.api.base import BaseRouter, require_service
from bms_core.api.deps import get_metrics, get_platform_write_db
from bms_core.audit.precreate import audit_shard_type_label
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.session import DbSession
from bms_core.metrics.base import BaseMetrics
from bms_core.schemas.common import ApiResponse
from bms_core.sharding.precreate import SHARD_PRECREATE_FAILED
from bms_platform.domains.log.schemas.shard_precreate import (
    PrecreateShardFailure,
    PrecreateShardsRequest,
    PrecreateShardsResult,
)
from bms_platform.domains.log.services.shard_bootstrap import precreate_shard_tables

router = BaseRouter(
    key="shard_internal",
    prefix="/platform/internal/shards",
    tags=["shard-internal"],
    dependencies=[Depends(require_service())],
)

DbDep = Annotated[DbSession, Depends(get_platform_write_db)]
MetricsDep = Annotated[BaseMetrics, Depends(get_metrics)]


@router.post("/precreate")
async def precreate_shards(
    session: DbDep, metrics: MetricsDep, req: PrecreateShardsRequest
) -> ApiResponse[PrecreateShardsResult]:
    """按分片注册表已启用项预创建当月 / 提前月分片表。

    Args:
        session: 平台库主库会话。
        metrics: 指标器（记录次月就绪信号）。
        req: 预创建请求（提前月数）。

    Returns:
        ApiResponse: 统一响应，data 为类型 / 月份 / 计数 / 失败明细报告。
    """
    async with session.begin():
        report = await precreate_shard_tables(session, months_ahead=req.months_ahead, metrics=metrics)
    failures: ConcurrentStableList[PrecreateShardFailure] = ConcurrentStableList()
    for item in report.items:
        if item.outcome == SHARD_PRECREATE_FAILED:
            failures.add(
                PrecreateShardFailure(
                    logical_table=item.logical_table,
                    type_key=audit_shard_type_label(item.logical_table),
                    month=item.month,
                    error=item.error,
                )
            )
    result = PrecreateShardsResult(
        months=ConcurrentStableList(report.months),
        types=ConcurrentStableList(audit_shard_type_label(table) for table in report.types),
        logical_tables=ConcurrentStableList(report.types),
        created=report.created_count,
        existing=report.existing_count,
        failed=report.failed_count,
        failures=failures,
    )
    return ApiResponse.ok(result)
