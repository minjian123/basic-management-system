"""审批动作接口公共辅助（03_03）：操作人上下文、附件入参归一与异常数据构造。"""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import Depends, Request

from bms_core.api.base import DEFAULT_GATEWAY_SERVICE_IDENTITY, require_service
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import get_current_user_id
from bms_core.core.exceptions import PermissionError as BizPermissionError
from bms_core.core.serialization import normalize_collections
from bms_core.oauth.verify import VerifiedToken
from bms_core.workflow.errors import WorkflowTaskNotFoundError
from bms_workflow.domains.workflow.schemas.record import ApprovalAttachment

__all__ = [
    "attachment_payload",
    "error_payload",
    "mark_approve_audit_action",
    "mark_define_audit_action",
    "require_operator",
    "verify_internal_service_caller",
]


def _mark_audit_action(request: Request, code: str) -> None:
    """为当前请求登记操作审计动作（与 `require_permission` 写入位置同源）。

    仅设置 `scope["state"]["audit_action"]`，不做任何鉴权 / 校验；供纯服务身份内部写路由在
    无权限依赖时显式标注权限码动作。

    Args:
        request: 当前请求对象。
        code: 权限码动作（如 `wf:approve` / `wf:define`）。
    """
    request.scope.setdefault("state", {}).setdefault("audit_action", code)


def mark_approve_audit_action(request: Request) -> None:
    """内部写路由审计动作：标注为 `wf:approve`（实例启动 / 事件触发）。"""
    _mark_audit_action(request, "wf:approve")


def mark_define_audit_action(request: Request) -> None:
    """内部写路由审计动作：标注为 `wf:define`（业务流程模板导入）。"""
    _mark_audit_action(request, "wf:define")


async def verify_internal_service_caller(
    verified: Annotated[VerifiedToken, Depends(require_service())],
) -> None:
    """校验内部调用方为纯服务身份（拒绝用户令牌 / 网关代发票据 / 空主体）。

    Args:
        verified: 服务身份声明（`require_service()` 仅接受 `aud=service` 服务 JWT）。

    Raises:
        BizPermissionError: 服务身份缺少服务标识，或为网关代发票据（30001 / 403）。
    """
    service = str(verified.service or "").strip()
    if not service or service == DEFAULT_GATEWAY_SERVICE_IDENTITY:
        raise BizPermissionError("服务身份无效或为网关代发票据，不得调用内部服务接口")


def error_payload(reason: str, **extra: object) -> object:
    """构造业务异常随附数据（规整为 JSON 内置容器）。

    Args:
        reason: 原因分类。
        **extra: 标识字段。

    Returns:
        object: 内置容器映射。
    """
    data = ConcurrentStableDict[str, object]()
    data.set("reason", reason)
    for key, value in extra.items():
        data.set(key, value)
    return normalize_collections(data)


def require_operator(reason: str) -> int:
    """取当前登录用户标识（缺失按 60003 拒绝）。

    Args:
        reason: 缺失原因分类（写入异常 `data.reason`，如 `task_not_found` / `not_initiator` / `operator_missing`）。

    Returns:
        int: 当前用户标识。

    Raises:
        WorkflowTaskNotFoundError: 缺少当前用户上下文（60003）。
    """
    operator = get_current_user_id()
    if operator is None:
        raise WorkflowTaskNotFoundError("缺少当前用户上下文", data=error_payload(reason))
    return operator


def attachment_payload(
    items: ConcurrentStableList[ApprovalAttachment] | None,
) -> ConcurrentStableList[ConcurrentStableDict[str, object]] | None:
    """把请求契约附件模型转为引擎契约的映射列表（None 透传）。

    Args:
        items: 请求附件模型列表（可空）。

    Returns:
        ConcurrentStableList[ConcurrentStableDict[str, object]] | None: 附件映射列表（可空）。
    """
    if items is None:
        return None
    payload: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
    for item in items:
        entry = ConcurrentStableDict[str, object]()
        dumped = cast("dict[str, object]", item.model_dump())
        for key, value in dumped.items():
            entry.set(key, value)
        payload.add(entry)
    return payload
