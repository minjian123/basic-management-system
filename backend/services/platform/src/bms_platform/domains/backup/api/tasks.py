"""备份任务配置与手动触发端点：`/api/v1/backup/tasks`。

- **鉴权**：模块级 `require_auth`；查询挂 `backup:query`，新增 / 修改 / 启停挂 `backup:manage`，
  手动触发挂 `backup:trigger`；
- **库**：`sys_backup_task` / `sys_backup_log` 落平台服务库 `bms_platform`，统一注入 `get_platform_uow`；
- **审计**：GET 列表不声明 `audit_read`；POST / PUT / run 由 `OperationAuditMiddleware` 自动留痕，
  `sys_backup_task` 由既有字段级审计登记自动捕获；
- **幂等与限流**：`/run` 支持可选 `Idempotency-Key`（命名空间化结果回放）与登录用户维度收紧限流。
"""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import Depends, Header, Query

from bms_core.api.base import BaseRouter, page_query, require_auth
from bms_core.api.deps import (
    current_tenant_id_of,
    get_config_source,
    get_distributed_lock,
    get_idempotency_store,
    get_platform_uow,
    get_rate_limiter,
    get_tenant,
)
from bms_core.config.base import BaseConfigSource
from bms_core.core.context import get_current_user_id
from bms_core.db.session import DbSession
from bms_core.db.tenant import TenantContext
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.idempotency.base import IDEMPOTENCY_HEADER, IdempotencyStore
from bms_core.lock.base import BaseDistributedLock
from bms_core.permission.base import require_permission
from bms_core.ratelimit.base import BaseRateLimiter
from bms_core.schemas.common import ApiResponse
from bms_core.schemas.pagination import BasePageQuery
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from bms_platform.domains.backup.schemas.backup import (
    BackupTaskCreateRequest,
    BackupTaskItem,
    BackupTaskPage,
    BackupTaskUpdateRequest,
    BackupTriggerResult,
)
from bms_platform.domains.backup.services.task import BackupTaskService
from bms_platform.jobs import build_runner

__all__ = ["router"]

router = BaseRouter(
    key="backup_tasks",
    prefix="/backup/tasks",
    tags=["backup"],
    dependencies=[Depends(require_auth)],
)

_REQUIRE_QUERY = Depends(require_permission("backup:query"))
_REQUIRE_MANAGE = Depends(require_permission("backup:manage"))
_REQUIRE_TRIGGER = Depends(require_permission("backup:trigger"))

UowDep = Annotated[UnitOfWork, Depends(get_platform_uow)]
PageDep = Annotated[BasePageQuery, Depends(page_query)]
NameQuery = Annotated[str | None, Query(description="任务名称关键字（模糊匹配）")]
StatusQuery = Annotated[str | None, Query(description="状态筛选（enabled / disabled）")]
TargetQuery = Annotated[str | None, Query(description="目标筛选（db / minio）")]
ConfigSourceDep = Annotated[BaseConfigSource, Depends(get_config_source)]
LockDep = Annotated[BaseDistributedLock, Depends(get_distributed_lock)]
IdempotencyDep = Annotated[IdempotencyStore, Depends(get_idempotency_store)]
LimiterDep = Annotated[BaseRateLimiter, Depends(get_rate_limiter)]
TenantDep = Annotated[TenantContext | None, Depends(get_tenant)]
IdempotencyKeyHeader = Annotated[
    str | None, Header(alias=IDEMPOTENCY_HEADER, description="幂等键（可选；重复触发回放首次结果）")
]


def _service(
    uow: UnitOfWork,
    config_source: BaseConfigSource,
    lock: BaseDistributedLock,
    idempotency: IdempotencyStore,
    limiter: BaseRateLimiter,
) -> BackupTaskService:
    """构造备份任务服务。

    Args:
        uow: 平台库工作单元。
        config_source: 系统参数取数来源（缺省保留期回落）。
        lock: 应用分布式锁。
        idempotency: 幂等存储。
        limiter: 限流器。

    Returns:
        BackupTaskService: 备份任务服务实例。
    """
    session = cast("DbSession", uow.session)
    return BackupTaskService(
        BackupTaskRepository(session),
        BackupLogRepository(session),
        uow,
        runner=build_runner(),
        lock=lock,
        idempotency=idempotency,
        limiter=limiter,
        config_source=config_source,
    )


@router.get("", dependencies=[_REQUIRE_QUERY])
async def list_tasks(
    uow: UowDep,
    page: PageDep,
    config_source: ConfigSourceDep,
    lock: LockDep,
    idempotency: IdempotencyDep,
    limiter: LimiterDep,
    name: NameQuery = None,
    status: StatusQuery = None,
    target: TargetQuery = None,
) -> ApiResponse[BackupTaskPage]:
    """备份任务列表（分页 + 名称 / 状态 / 目标筛选，固定 id 倒序）。

    需要 `backup:query` 权限。

    Args:
        uow: 平台库工作单元。
        page: 分页参数。
        config_source: 系统参数取数来源。
        lock: 应用分布式锁（服务构造依赖）。
        idempotency: 幂等存储（服务构造依赖）。
        limiter: 限流器（服务构造依赖）。
        name: 名称关键字。
        status: 状态筛选。
        target: 目标筛选。

    Returns:
        ApiResponse[BackupTaskPage]: 统一响应，data 为任务分页结果。
    """
    service = _service(uow, config_source, lock, idempotency, limiter)
    return ApiResponse.ok(await service.page(page=page.page, size=page.size, name=name, status=status, target=target))


@router.post("", dependencies=[_REQUIRE_MANAGE])
async def create_task(
    request: BackupTaskCreateRequest,
    uow: UowDep,
    config_source: ConfigSourceDep,
    lock: LockDep,
    idempotency: IdempotencyDep,
    limiter: LimiterDep,
) -> ApiResponse[BackupTaskItem]:
    """新增备份任务（校验名称 / cron / 目标 / 保留期 / 状态，重名 94001）。

    需要 `backup:manage` 权限；写操作自动留痕。

    Args:
        request: 新增请求。
        uow: 平台库工作单元。
        config_source: 系统参数取数来源（缺省保留期）。
        lock: 应用分布式锁（服务构造依赖）。
        idempotency: 幂等存储（服务构造依赖）。
        limiter: 限流器（服务构造依赖）。

    Returns:
        ApiResponse[BackupTaskItem]: 统一响应，data 为新建任务。
    """
    service = _service(uow, config_source, lock, idempotency, limiter)
    return ApiResponse.ok(await service.create(request))


@router.put("/{task_id}", dependencies=[_REQUIRE_MANAGE])
async def update_task(
    task_id: int,
    request: BackupTaskUpdateRequest,
    uow: UowDep,
    config_source: ConfigSourceDep,
    lock: LockDep,
    idempotency: IdempotencyDep,
    limiter: LimiterDep,
) -> ApiResponse[BackupTaskItem]:
    """修改备份任务（乐观锁 version，含启停）。

    需要 `backup:manage` 权限；写操作自动留痕。

    Args:
        task_id: 任务主键。
        request: 修改请求（`version` 必填）。
        uow: 平台库工作单元。
        config_source: 系统参数取数来源。
        lock: 应用分布式锁（服务构造依赖）。
        idempotency: 幂等存储（服务构造依赖）。
        limiter: 限流器（服务构造依赖）。

    Returns:
        ApiResponse[BackupTaskItem]: 统一响应，data 为修改后的任务。
    """
    service = _service(uow, config_source, lock, idempotency, limiter)
    return ApiResponse.ok(await service.update(task_id, request))


@router.post("/{task_id}/run", dependencies=[_REQUIRE_TRIGGER])
async def run_task(
    task_id: int,
    uow: UowDep,
    config_source: ConfigSourceDep,
    lock: LockDep,
    idempotency: IdempotencyDep,
    limiter: LimiterDep,
    tenant: TenantDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> ApiResponse[BackupTriggerResult]:
    """手动触发一次备份（幂等键去重 / 回放、限流、同任务并发保护、写记录并提交作业）。

    需要 `backup:trigger` 权限；写操作自动留痕。

    Args:
        task_id: 任务主键。
        uow: 平台库工作单元。
        config_source: 系统参数取数来源。
        lock: 应用分布式锁。
        idempotency: 幂等存储。
        limiter: 限流器。
        tenant: 当前租户上下文（限流键租户位）。
        idempotency_key: 幂等键请求头（可选）。

    Returns:
        ApiResponse[BackupTriggerResult]: 统一响应，data 为任务 / 执行记录 / 作业主键。
    """
    service = _service(uow, config_source, lock, idempotency, limiter)
    return ApiResponse.ok(
        await service.trigger(
            task_id,
            idempotency_key=idempotency_key,
            operator_id=get_current_user_id(),
            tenant_id=current_tenant_id_of(tenant),
        )
    )
