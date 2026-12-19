"""流程定义管理接口：`/api/v1/wf/processes`（列表 / 保存草稿 / 发布 / 详情 / 历史 / 下架 / 删除）。

- 权限：读接口 `wf:query`、写接口 `wf:define`；操作审计中间件按权限码自动记录操作日志；
- 版本定位：子资源路径 `/{definition_key}/versions/{definition_version}`，详情缺省最大版本；
- 统一响应 `ApiResponse`、分页 `BasePageResponse`；业务失败 HTTP 200 + 工作流段业务码。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Path, Query

from bms_core.api.base import BaseRouter, page_query, require_auth
from bms_core.api.deps import get_distributed_lock, get_outbox_store, get_uow
from bms_core.core.context import current_tenant
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.lock.base import BaseDistributedLock
from bms_core.outbox.base import BaseOutboxStore
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_core.schemas.pagination import BasePageQuery, BasePageResponse
from bms_workflow.domains.workflow.schemas.process import (
    PROCESS_DEFINITION_KEY_PATTERN,
    ProcessDefinitionDetail,
    ProcessDefinitionListItem,
    ProcessDefinitionSaveRequest,
)
from bms_workflow.domains.workflow.services.definition.service import ProcessDefinitionService
from bms_workflow.domains.workflow.services.definition.validator import (
    DefinitionValidator,
    get_definition_validator,
)

__all__ = ["router"]

router = BaseRouter(
    key="wf_process",
    prefix="/wf",
    tags=["wf-process"],
    dependencies=[Depends(require_auth)],
)

_REQUIRE_QUERY = Depends(require_permission("wf:query"))
_REQUIRE_DEFINE = Depends(require_permission("wf:define"))

UowDep = Annotated[DbUnitOfWork, Depends(get_uow)]
ValidatorDep = Annotated[DefinitionValidator, Depends(get_definition_validator)]
OutboxDep = Annotated[BaseOutboxStore, Depends(get_outbox_store)]
LockDep = Annotated[BaseDistributedLock, Depends(get_distributed_lock)]
PageDep = Annotated[BasePageQuery, Depends(page_query)]

DefinitionKeyPath = Annotated[
    str,
    Path(pattern=PROCESS_DEFINITION_KEY_PATTERN, description="流程标识（snake_case，1~64）"),
]
DefinitionVersionPath = Annotated[int, Path(ge=1, description="流程版本号")]
DefinitionKeyQuery = Annotated[
    str | None,
    Query(pattern=PROCESS_DEFINITION_KEY_PATTERN, description="流程标识（精确筛选）"),
]
KeywordQuery = Annotated[str | None, Query(max_length=128, description="流程标识 / 名称关键字（模糊筛选）")]
StatusQuery = Annotated[str | None, Query(description="状态（draft / published / offline）")]
VersionQuery = Annotated[int | None, Query(ge=1, description="流程版本号（详情缺省最大版本）")]


def _service(
    uow: UowDep,
    validator: ValidatorDep,
    outbox: OutboxDep,
    lock: LockDep,
) -> ProcessDefinitionService:
    """构造流程定义管理服务（请求级依赖组合）。

    Args:
        uow: 请求级工作单元（workflow 服务租户库）。
        validator: 定义校验器。
        outbox: 事务性发件箱。
        lock: 分布式锁（按定义键串行）。

    Returns:
        ProcessDefinitionService: 定义管理服务。
    """
    return ProcessDefinitionService(
        uow=uow,
        validator=validator,
        outbox=outbox,
        lock=lock,
        tenant=current_tenant.get(),
    )


ServiceDep = Annotated[ProcessDefinitionService, Depends(_service)]


@router.get("/processes", dependencies=[_REQUIRE_QUERY])
async def list_process_definitions(
    service: ServiceDep,
    page: PageDep,
    definition_key: DefinitionKeyQuery = None,
    keyword: KeywordQuery = None,
    status: StatusQuery = None,
    definition_version: VersionQuery = None,
) -> ApiResponse[BasePageResponse[ProcessDefinitionListItem]]:
    """流程定义版本分页列表（含版本 / 状态筛选）。

    Args:
        service: 流程定义管理服务。
        page: 分页与排序参数。
        definition_key: 流程标识精确筛选。
        keyword: 流程标识 / 名称模糊筛选。
        status: 状态筛选（`draft` / `published` / `offline`）。
        definition_version: 版本号精确筛选。

    Returns:
        ApiResponse[BasePageResponse[ProcessDefinitionListItem]]: 版本摘要分页。
    """
    result = await service.list_definitions(
        page,
        definition_key=definition_key,
        keyword=keyword,
        status=status,
        definition_version=definition_version,
    )
    return ApiResponse.ok(result)


@router.post("/processes", dependencies=[_REQUIRE_DEFINE])
async def save_process_definition(
    service: ServiceDep,
    req: ProcessDefinitionSaveRequest,
) -> ApiResponse[ProcessDefinitionDetail]:
    """保存流程定义草稿（同 `definition_key` 覆盖唯一草稿）。

    Args:
        service: 流程定义管理服务。
        req: 保存草稿请求。

    Returns:
        ApiResponse[ProcessDefinitionDetail]: 保存后的草稿详情。
    """
    return ApiResponse.ok(await service.save_draft(req))


@router.post("/processes/{definition_key}/deploy", dependencies=[_REQUIRE_DEFINE])
async def deploy_process_definition(
    service: ServiceDep,
    definition_key: DefinitionKeyPath,
) -> ApiResponse[ProcessDefinitionDetail]:
    """发布流程当前草稿（原地置已发布并写 `wf.process.deployed` 事件）。

    Args:
        service: 流程定义管理服务。
        definition_key: 流程标识。

    Returns:
        ApiResponse[ProcessDefinitionDetail]: 已发布版本详情（无草稿且已发布时幂等返回）。
    """
    return ApiResponse.ok(await service.deploy(definition_key))


@router.get("/processes/{definition_key}", dependencies=[_REQUIRE_QUERY])
async def get_process_definition(
    service: ServiceDep,
    definition_key: DefinitionKeyPath,
    definition_version: VersionQuery = None,
) -> ApiResponse[ProcessDefinitionDetail]:
    """取流程定义版本详情（缺省最大版本行；可指定历史版本只读查询）。

    Args:
        service: 流程定义管理服务。
        definition_key: 流程标识。
        definition_version: 版本号（None 取最大版本）。

    Returns:
        ApiResponse[ProcessDefinitionDetail]: 版本详情（含 BPMN XML）。
    """
    return ApiResponse.ok(await service.get_definition(definition_key, definition_version))


@router.get("/processes/{definition_key}/versions", dependencies=[_REQUIRE_QUERY])
async def list_process_versions(
    service: ServiceDep,
    definition_key: DefinitionKeyPath,
    # bare-collections:allow（OpenAPI 数组形态；Pydantic 不支持并发集合泛型）
) -> ApiResponse[list[ProcessDefinitionListItem]]:
    """取流程全部版本摘要（按版本号倒序、只读）。

    Args:
        service: 流程定义管理服务。
        definition_key: 流程标识。

    Returns:
        ApiResponse[list[ProcessDefinitionListItem]]: 版本摘要清单（统一响应 data 数组）。
    """
    return ApiResponse.ok(list(await service.list_versions(definition_key)))


@router.post(
    "/processes/{definition_key}/versions/{definition_version}/offline",
    dependencies=[_REQUIRE_DEFINE],
)
async def offline_process_definition(
    service: ServiceDep,
    definition_key: DefinitionKeyPath,
    definition_version: DefinitionVersionPath,
) -> ApiResponse[ProcessDefinitionListItem]:
    """下架已发布版本（不改实例与快照；重复下架幂等）。

    Args:
        service: 流程定义管理服务。
        definition_key: 流程标识。
        definition_version: 版本号。

    Returns:
        ApiResponse[ProcessDefinitionListItem]: 下架后的版本摘要。
    """
    return ApiResponse.ok(await service.offline(definition_key, definition_version))


@router.delete(
    "/processes/{definition_key}/versions/{definition_version}",
    dependencies=[_REQUIRE_DEFINE],
)
async def delete_process_definition(
    service: ServiceDep,
    definition_key: DefinitionKeyPath,
    definition_version: DefinitionVersionPath,
) -> ApiResponse[None]:
    """软删除流程定义版本（被未删实例引用返回 60007；重复删除幂等）。

    Args:
        service: 流程定义管理服务。
        definition_key: 流程标识。
        definition_version: 版本号。

    Returns:
        ApiResponse[None]: 删除成功 `data=null`。
    """
    await service.delete(definition_key, definition_version)
    return ApiResponse.ok(None)
