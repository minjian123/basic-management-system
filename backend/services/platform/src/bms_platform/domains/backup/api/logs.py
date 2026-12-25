"""备份执行记录查询与恢复演练登记端点：`/api/v1/backup/logs`（05_03）。

- **鉴权**：模块级 `require_auth`；查询挂 `backup:query`（不声明 `audit_read`），恢复演练登记挂
  `backup:manage`；
- **库**：`sys_backup_log` 落平台服务库 `bms_platform`，统一注入 `get_platform_uow`；
- **审计**：写接口（恢复演练登记）由 `OperationAuditMiddleware` 自动留痕；`sys_backup_log` 不纳入
  字段级审计（高频执行流水）；
- **幂等**：恢复演练登记支持可选 `Idempotency-Key`（命名空间化结果回放）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, cast

from fastapi import Depends, Header, Query

from bms_core.api.base import BaseRouter, page_query, require_auth
from bms_core.api.deps import get_idempotency_store, get_platform_uow
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.idempotency.base import IDEMPOTENCY_HEADER, IdempotencyStore
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_core.schemas.pagination import BasePageQuery
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from bms_platform.domains.backup.schemas.backup import BackupLogItem, BackupLogPage
from bms_platform.domains.backup.services.logs import BackupLogService

__all__ = ["router"]

router = BaseRouter(
    key="backup_logs",
    prefix="/backup/logs",
    tags=["backup"],
    dependencies=[Depends(require_auth)],
)

_REQUIRE_QUERY = Depends(require_permission("backup:query"))
_REQUIRE_MANAGE = Depends(require_permission("backup:manage"))

UowDep = Annotated[UnitOfWork, Depends(get_platform_uow)]
PageDep = Annotated[BasePageQuery, Depends(page_query)]
IdempotencyDep = Annotated[IdempotencyStore, Depends(get_idempotency_store)]
TaskIdQuery = Annotated[int | None, Query(description="备份任务主键精确筛选")]
TargetQuery = Annotated[str | None, Query(description="目标精确筛选（db / minio）")]
StatusQuery = Annotated[str | None, Query(description="状态精确筛选（running / success / failed / skipped）")]
StartedFromQuery = Annotated[datetime | None, Query(description="开始时间下限（UTC，闭区间）")]
StartedToQuery = Annotated[datetime | None, Query(description="开始时间上限（UTC，闭区间）")]
IdempotencyKeyHeader = Annotated[
    str | None, Header(alias=IDEMPOTENCY_HEADER, description="幂等键（可选；重复登记回放首次结果）")
]


def _service(uow: UnitOfWork, idempotency: IdempotencyStore) -> BackupLogService:
    """构造备份执行记录服务。

    Args:
        uow: 平台库工作单元。
        idempotency: 幂等存储。

    Returns:
        BackupLogService: 备份执行记录服务实例。
    """
    session = cast("DbSession", uow.session)
    return BackupLogService(
        BackupLogRepository(session),
        BackupTaskRepository(session),
        uow,
        idempotency=idempotency,
    )


@router.get("", dependencies=[_REQUIRE_QUERY])
async def list_logs(
    uow: UowDep,
    page: PageDep,
    idempotency: IdempotencyDep,
    task_id: TaskIdQuery = None,
    target: TargetQuery = None,
    status: StatusQuery = None,
    started_from: StartedFromQuery = None,
    started_to: StartedToQuery = None,
) -> ApiResponse[BackupLogPage]:
    """备份执行记录列表（分页 + 任务 / 目标 / 状态 / 开始时间范围筛选，固定主键倒序）。

    需要 `backup:query` 权限。

    Args:
        uow: 平台库工作单元。
        page: 分页参数。
        idempotency: 幂等存储（服务构造依赖）。
        task_id: 备份任务主键筛选。
        target: 目标筛选。
        status: 状态筛选。
        started_from: 开始时间下限（UTC）。
        started_to: 开始时间上限（UTC）。

    Returns:
        ApiResponse[BackupLogPage]: 统一响应，data 为执行记录分页结果。
    """
    service = _service(uow, idempotency)
    return ApiResponse.ok(
        await service.page(
            page=page.page,
            size=page.size,
            task_id=task_id,
            target=target,
            status=status,
            started_from=started_from,
            started_to=started_to,
        )
    )


@router.post("/{log_id}/restore-verify", dependencies=[_REQUIRE_MANAGE])
async def restore_verify(
    log_id: int,
    uow: UowDep,
    idempotency: IdempotencyDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> ApiResponse[BackupLogItem]:
    """恢复演练登记（仅成功记录；可选幂等键回放首次结果；写操作自动留痕）。

    需要 `backup:manage` 权限。

    Args:
        log_id: 执行记录主键。
        uow: 平台库工作单元。
        idempotency: 幂等存储。
        idempotency_key: 幂等键请求头（可选）。

    Returns:
        ApiResponse[BackupLogItem]: 统一响应，data 为登记后的执行记录条目。
    """
    service = _service(uow, idempotency)
    return ApiResponse.ok(await service.restore_verify(log_id, idempotency_key=idempotency_key))
