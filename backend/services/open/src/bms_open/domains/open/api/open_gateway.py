"""开放接口服务入口：`/api/open/v1` 统一网关路由（登记表 + 自定义 `APIRoute` 包装 + 调用审计）。

- 每个已登记端点都经 `OpenGatewayRoute` 统一包装：先执行安全防线（`OpenAccessGuard`），再走 FastAPI
  参数解析 / 校验 / 业务处理器，最后统一产出 `OpenCallAuditRecord`（成功 / 防线拒绝 / 业务失败 /
  参数校验失败 / 未知异常均一条；记录器异常不影响响应）；
- 未匹配任何已登记路由的路径（404 / 405）由框架直接返回，不落调用审计；
- 本任务按生产登记表挂载两个最小示范端点（03_03：`GET /demo/profile` / `POST /demo/echo`），统一经防线与审计。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.responses import Response

from bms_core.api.base import BaseRouter
from bms_core.api.deps import get_open_call_audit_recorder
from bms_core.audit.open_call import OpenCallAuditRecord, OpenCallAuditRecorder, sanitize_audit_error_msg
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import BizError, ParamError
from bms_core.core.logging import get_logger
from bms_core.db.tenant import current_tenant_id_str
from bms_core.oauth.ip_whitelist import resolve_open_client_ip
from bms_core.services.module_registry import error_code_view
from bms_open.domains.open.services.open_access import OpenAccessGuard, get_open_access_guard
from bms_open.domains.open.services.open_registry import (
    OPEN_ENDPOINT_SPECS,
    OpenEndpointRegistry,
    OpenEndpointSpec,
    build_open_registry,
)

__all__ = ["OpenGatewayRoute", "build_open_gateway_router", "open_api_router"]

_LOGGER = get_logger("bms")
_OPEN_API_PREFIX = "/api/open/v1"


class OpenGatewayRoute(APIRoute):
    """开放接口统一路由类（防线 → 参数解析与处理器 → 调用审计）。"""

    open_spec: OpenEndpointSpec
    """本路由对应的端点登记项（由构建器生成的子类绑定）。"""

    guard_factory: Callable[[Request], OpenAccessGuard]
    """按请求构造防线编排器的工厂。"""

    auditor_provider: Callable[[Request], OpenCallAuditRecorder]
    """按请求取调用审计记录器的提供者。"""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """返回包装后的处理器。

        Returns:
            Callable[[Request], Coroutine[Any, Any, Response]]: 先防线、再处理器、统一审计的处理器。
        """
        original_handler = super().get_route_handler()
        spec = self.open_spec
        guard_factory = self.guard_factory
        auditor_provider = self.auditor_provider

        async def _guarded(request: Request) -> Response:
            started = time.perf_counter()
            occurred_at = datetime.now(UTC).replace(tzinfo=None)
            trace: ConcurrentStableDict[str, str] = ConcurrentStableDict()
            trace.set("tenant_id", current_tenant_id_str() or "")
            trace.set("client_id", "")
            trace.set("ip", resolve_open_client_ip(request))
            status = 200
            error_code = ""
            error_msg = ""
            try:
                guard = guard_factory(request)
                context = await guard.authenticate(request, spec, trace)
                request.state.open_call = context
                response = await original_handler(request)
                status = response.status_code
                return response
            except BizError as exc:
                status = exc.http_status
                error_code = str(exc.code)
                error_msg = sanitize_audit_error_msg(exc.message)
                raise
            except RequestValidationError:
                param = ParamError()
                status = _param_error_status(param)
                error_code = str(param.code)
                error_msg = sanitize_audit_error_msg(param.message)
                raise
            except Exception:
                status = 500
                error_code = ""
                error_msg = "服务异常"
                raise
            finally:
                record = OpenCallAuditRecord(
                    event_id=uuid4().hex,
                    tenant_id=trace.get("tenant_id") or "",
                    client_id=trace.get("client_id") or "",
                    method=request.method,
                    path=request.url.path,
                    ip=trace.get("ip") or "",
                    status=status,
                    cost_time=max(0, int((time.perf_counter() - started) * 1000)),
                    error_code=error_code,
                    error_msg=error_msg,
                    occurred_at=occurred_at,
                )
                await _safe_record(auditor_provider(request), record)

        return _guarded


def build_open_gateway_router(
    *,
    registry: OpenEndpointRegistry | None = None,
    prefix: str = _OPEN_API_PREFIX,
    guard_factory: Callable[[Request], OpenAccessGuard] = get_open_access_guard,
    auditor_provider: Callable[[Request], OpenCallAuditRecorder] = get_open_call_audit_recorder,
) -> BaseRouter:
    """按登记表构建 `/api/open/v1` 统一网关路由。

    Args:
        registry: 端点登记表（None 取 `OPEN_ENDPOINT_SPECS` 构建）。
        prefix: 开放接口前缀（默认 `/api/open/v1`）。
        guard_factory: 防线编排器工厂（默认应用装配提供者）。
        auditor_provider: 调用审计记录器提供者（默认应用装配提供者）。

    Returns:
        BaseRouter: 已绑定统一包装路由的网关路由。
    """
    target = registry if registry is not None else build_open_registry(OPEN_ENDPOINT_SPECS)
    router = BaseRouter(key="open_gateway", prefix=prefix, tags=["open"])
    for spec in target.specs():
        route_class = _make_route_class(spec, guard_factory, auditor_provider)
        router.add_api_route(spec.path, spec.handler, methods=[spec.method], route_class_override=route_class)
    return router


def _make_route_class(
    spec: OpenEndpointSpec,
    guard_factory: Callable[[Request], OpenAccessGuard],
    auditor_provider: Callable[[Request], OpenCallAuditRecorder],
) -> type[APIRoute]:
    """按登记项生成绑定 spec / 工厂的网关路由子类。

    Args:
        spec: 端点登记项。
        guard_factory: 防线编排器工厂。
        auditor_provider: 调用审计记录器提供者。

    Returns:
        type[APIRoute]: 绑定了本次登记项的路由类。
    """
    route_class = type(
        "OpenGatewaySpecRoute",
        (OpenGatewayRoute,),
        {
            "open_spec": spec,
            "guard_factory": staticmethod(guard_factory),
            "auditor_provider": staticmethod(auditor_provider),
        },
    )
    return cast("type[APIRoute]", route_class)


def _param_error_status(param: ParamError) -> int:
    """取参数错误码在平台错误码视图中的 HTTP 状态（未登记回落异常自带状态）。

    Args:
        param: 参数异常（10001）。

    Returns:
        int: HTTP 状态码。
    """
    record = error_code_view().get(param.code)
    return record.http_status if record is not None else param.http_status


async def _safe_record(recorder: OpenCallAuditRecorder, record: OpenCallAuditRecord) -> None:
    """产出调用审计记录（记录器异常吞掉并记告警，不改变调用响应）。

    Args:
        recorder: 调用审计记录器。
        record: 审计记录。
    """
    try:
        await recorder.record(record)
    except Exception:
        _LOGGER.warning("open_call_audit_failed", event_id=record.event_id)


open_api_router = build_open_gateway_router()
"""生产 `/api/open/v1` 网关路由（按 `OPEN_ENDPOINT_SPECS` 登记表挂载示范端点）。"""
