"""业务流程模板登记导入接口：内部导入 + 管理端可追溯查询（02_04）。

- 内部导入 `POST /api/v1/wf/internal/process-templates/import`：纯服务身份 JWT
  （`require_service()` + 拒绝网关代发票据 / 空主体），`product_key` 取自服务身份；
- 管理端查询 `GET /api/v1/wf/process-templates` 与 `GET /api/v1/wf/process-templates/{template_id}`：
  登录态 + 权限码 `wf:query`；
- 统一响应 `ApiResponse`、分页 `BasePageResponse`；业务失败 HTTP 200 + 工作流段业务码。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Path, Query

from bms_core.api.base import (
    DEFAULT_GATEWAY_SERVICE_IDENTITY,
    BaseRouter,
    page_query,
    require_auth,
    require_service,
)
from bms_core.api.deps import get_distributed_lock, get_outbox_store, get_uow
from bms_core.core.context import current_tenant
from bms_core.core.exceptions import PermissionError as BizPermissionError
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.lock.base import BaseDistributedLock
from bms_core.oauth.verify import VerifiedToken
from bms_core.outbox.base import BaseOutboxStore
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_core.schemas.pagination import BasePageQuery, BasePageResponse
from bms_workflow.domains.workflow.api.action_support import mark_define_audit_action
from bms_workflow.domains.workflow.schemas.template import (
    PROCESS_TEMPLATE_KEY_PATTERN,
    PROCESS_TEMPLATE_VERSION_PATTERN,
    ProcessTemplateImportRequest,
    ProcessTemplateImportResult,
    ProcessTemplateRecord,
)
from bms_workflow.domains.workflow.services.definition.validator import (
    DefinitionValidator,
    get_definition_validator,
)
from bms_workflow.domains.workflow.services.template.service import ProcessTemplateService

__all__ = ["internal_router", "router"]

internal_router = BaseRouter(
    key="wf_template_internal",
    prefix="/wf",
    tags=["wf-template-internal"],
)

router = BaseRouter(
    key="wf_template",
    prefix="/wf",
    tags=["wf-template"],
    dependencies=[Depends(require_auth)],
)

_REQUIRE_QUERY = Depends(require_permission("wf:query"))

UowDep = Annotated[DbUnitOfWork, Depends(get_uow)]
ValidatorDep = Annotated[DefinitionValidator, Depends(get_definition_validator)]
OutboxDep = Annotated[BaseOutboxStore, Depends(get_outbox_store)]
LockDep = Annotated[BaseDistributedLock, Depends(get_distributed_lock)]
PageDep = Annotated[BasePageQuery, Depends(page_query)]

ProductKeyQuery = Annotated[str | None, Query(max_length=64, description="来源产品键（精确筛选）")]
TemplateKeyQuery = Annotated[
    str | None,
    Query(pattern=PROCESS_TEMPLATE_KEY_PATTERN, max_length=64, description="模板键（精确筛选）"),
]
DefinitionKeyQuery = Annotated[
    str | None,
    Query(pattern=PROCESS_TEMPLATE_KEY_PATTERN, max_length=64, description="流程定义标识（精确筛选）"),
]
TemplateVersionQuery = Annotated[
    str | None,
    Query(pattern=PROCESS_TEMPLATE_VERSION_PATTERN, max_length=32, description="模板版本（精确筛选）"),
]
ImportStatusQuery = Annotated[str | None, Query(description="导入状态（imported / failed）")]
TemplateIdPath = Annotated[int, Path(ge=1, description="模板登记行主键")]


async def _caller_service(
    verified: Annotated[VerifiedToken, Depends(require_service())],
) -> str:
    """取并校验模板登记调用方的服务身份（拒绝网关代发票据 / 空主体）。

    Args:
        verified: 校验通过的服务身份声明（`require_service()` 仅接受 `aud=service` 服务 JWT）。

    Returns:
        str: 调用方服务标识（作为来源 `product_key`）。

    Raises:
        PermissionError: 服务身份缺少服务标识，或网关代发的服务票据不得作为模板登记来源。
    """
    service = str(verified.service or "").strip()
    if not service or service == DEFAULT_GATEWAY_SERVICE_IDENTITY:
        raise BizPermissionError("服务身份无效或为网关代发票据，不得登记业务流程模板")
    return service


def _service(
    uow: UowDep,
    validator: ValidatorDep,
    outbox: OutboxDep,
    lock: LockDep,
) -> ProcessTemplateService:
    """构造模板登记服务（请求级依赖组合）。

    Args:
        uow: 请求级工作单元（workflow 服务租户库）。
        validator: 定义校验器。
        outbox: 事务性发件箱。
        lock: 分布式锁（与定义管理写路径共用锁键）。

    Returns:
        ProcessTemplateService: 模板登记服务。
    """
    return ProcessTemplateService(
        uow=uow,
        validator=validator,
        outbox=outbox,
        lock=lock,
        tenant=current_tenant.get(),
    )


ServiceDep = Annotated[ProcessTemplateService, Depends(_service)]
ProductKeyDep = Annotated[str, Depends(_caller_service)]


@internal_router.post(
    "/internal/process-templates/import",
    dependencies=[Depends(mark_define_audit_action)],
)
async def import_process_template(
    service: ServiceDep,
    product_key: ProductKeyDep,
    req: ProcessTemplateImportRequest,
) -> ApiResponse[ProcessTemplateImportResult]:
    """登记并导入产品自持业务流程模板（幂等；草稿或声明发布）。

    Args:
        service: 模板登记服务。
        product_key: 来源产品键（取自服务身份，不取请求体）。
        req: 模板导入请求。

    Returns:
        ApiResponse[ProcessTemplateImportResult]: 登记记录与结果分类。
    """
    return ApiResponse.ok(await service.import_template(product_key, req))


@router.get("/process-templates", dependencies=[_REQUIRE_QUERY])
async def list_process_templates(
    service: ServiceDep,
    page: PageDep,
    product_key: ProductKeyQuery = None,
    template_key: TemplateKeyQuery = None,
    definition_key: DefinitionKeyQuery = None,
    template_version: TemplateVersionQuery = None,
    import_status: ImportStatusQuery = None,
) -> ApiResponse[BasePageResponse[ProcessTemplateRecord]]:
    """管理端分页查询业务流程模板登记记录（来源 / 版本 / 摘要 / 导入结果）。

    Args:
        service: 模板登记服务。
        page: 分页与排序参数。
        product_key: 来源产品键精确筛选。
        template_key: 模板键精确筛选。
        definition_key: 流程定义标识精确筛选。
        template_version: 模板版本精确筛选。
        import_status: 导入状态精确筛选（imported / failed）。

    Returns:
        ApiResponse[BasePageResponse[ProcessTemplateRecord]]: 登记记录分页。
    """
    return ApiResponse.ok(
        await service.list_templates(
            page,
            product_key=product_key,
            template_key=template_key,
            definition_key=definition_key,
            template_version=template_version,
            import_status=import_status,
        )
    )


@router.get("/process-templates/{template_id}", dependencies=[_REQUIRE_QUERY])
async def get_process_template(
    service: ServiceDep,
    template_id: TemplateIdPath,
) -> ApiResponse[ProcessTemplateRecord]:
    """取单条业务流程模板登记详情。

    Args:
        service: 模板登记服务。
        template_id: 登记行主键。

    Returns:
        ApiResponse[ProcessTemplateRecord]: 登记记录详情。
    """
    return ApiResponse.ok(await service.get_template(template_id))
