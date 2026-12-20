"""表达式校验接口：`/api/v1/wf/expressions/validate` 与 `/api/v1/wf/expressions/context`（02_03）。

- 权限：两只只读校验接口均绑定 `wf:define`（流程建模 / 编辑场景）；
- 校验结果正常返回统一响应（`valid=false` 表示表达式不合规）；XML / 变量声明非法映射 60006、
  定义不存在映射 60001；不写库、不发事件。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from bms_core.api.base import BaseRouter, require_auth
from bms_core.api.deps import get_uow
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_workflow.domains.workflow.schemas.expression import (
    ExpressionContextRequest,
    ExpressionContextResponse,
    ExpressionValidateRequest,
    ExpressionValidateResponse,
)
from bms_workflow.domains.workflow.services.expression.engine import SafeExpressionEngine
from bms_workflow.domains.workflow.services.expression.service import ExpressionService

__all__ = ["router"]

router = BaseRouter(
    key="wf_expression",
    prefix="/wf",
    tags=["wf-expression"],
    dependencies=[Depends(require_auth)],
)

_REQUIRE_DEFINE = Depends(require_permission("wf:define"))
_ENGINE = SafeExpressionEngine()

UowDep = Annotated[DbUnitOfWork, Depends(get_uow)]


def _service(uow: UowDep) -> ExpressionService:
    """构造表达式校验服务（请求级依赖组合）。

    Args:
        uow: 请求级工作单元（workflow 服务租户库）。

    Returns:
        ExpressionService: 表达式校验服务。
    """
    return ExpressionService(uow=uow, engine=_ENGINE)


ServiceDep = Annotated[ExpressionService, Depends(_service)]


@router.post("/expressions/validate", dependencies=[_REQUIRE_DEFINE])
async def validate_expression(
    service: ServiceDep,
    req: ExpressionValidateRequest,
) -> ApiResponse[ExpressionValidateResponse]:
    """校验条件 / 数值表达式或脚本正文并返回问题定位。

    Args:
        service: 表达式校验服务。
        req: 校验请求。

    Returns:
        ApiResponse[ExpressionValidateResponse]: 校验结果。
    """
    return ApiResponse.ok(await service.validate(req))


@router.post("/expressions/context", dependencies=[_REQUIRE_DEFINE])
async def get_expression_context(
    service: ServiceDep,
    req: ExpressionContextRequest,
) -> ApiResponse[ExpressionContextResponse]:
    """输出可用变量提示、白名单函数与限制上限。

    Args:
        service: 表达式校验服务。
        req: 上下文目录请求。

    Returns:
        ApiResponse[ExpressionContextResponse]: 上下文目录。
    """
    return ApiResponse.ok(await service.context(req))
