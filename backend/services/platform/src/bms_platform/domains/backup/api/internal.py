"""备份任务调度派发内部端点：`/api/v1/platform/internal/backups`（服务间调用，不经网关）。

- **鉴权**：`require_service()`（只接受服务 JWT）；
- **用途**：供 05_03 每日备份内置任务经既有 `sys_task` 调度链路调用；扫描到期启用备份任务，
  条件 UPDATE 抢占排期、写 `sys_backup_log` 并提交 `platform.backup.run` 作业（到期只产作业）；
- **事务**：平台库工作单元；逐任务独立锁与事务，单任务失败不拖垮整批。
"""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import Depends

from bms_core.api.base import BaseRouter, require_service
from bms_core.api.deps import get_distributed_lock, get_platform_uow
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.lock.base import BaseDistributedLock
from bms_core.schemas.common import ApiResponse
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from bms_platform.domains.backup.schemas.backup import BackupDispatchResult
from bms_platform.domains.backup.services.dispatch import BackupDispatchService
from bms_platform.jobs import build_runner

__all__ = ["router"]

router = BaseRouter(
    key="backup_internal",
    prefix="/platform/internal/backups",
    tags=["backup-internal"],
    dependencies=[Depends(require_service())],
)

UowDep = Annotated[UnitOfWork, Depends(get_platform_uow)]
LockDep = Annotated[BaseDistributedLock, Depends(get_distributed_lock)]


@router.post("/dispatch")
async def dispatch_backups(uow: UowDep, lock: LockDep) -> ApiResponse[BackupDispatchResult]:
    """派发全部到期备份任务（服务令牌鉴权）。

    Args:
        uow: 平台库工作单元。
        lock: 应用分布式锁（同任务短锁）。

    Returns:
        ApiResponse[BackupDispatchResult]: 统一响应，data 为扫描 / 派发 / 跳过 / 失败汇总。
    """
    session = cast("DbSession", uow.session)
    service = BackupDispatchService(
        BackupTaskRepository(session),
        BackupLogRepository(session),
        uow,
        runner=build_runner(),
        lock=lock,
    )
    return ApiResponse.ok(await service.dispatch(ensure_default=True))
