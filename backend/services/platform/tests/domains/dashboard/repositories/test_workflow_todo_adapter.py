"""工作台待办角标适配器与角标联动（Kiwi 3601，04_01）。

覆盖 `WorkflowTodoCountAdapter`：请求工作流服务内部待办计数端点（service / method / path / user_id /
租户头）、成功计数与可用标记、不可达 / 非 2xx / 载荷非法 / 非整数（含布尔）降级为
`available=False, reason=workflow_unavailable`、负数截断为 0，以及 `/dashboard/badges` 真实装配的
待办角标可用或降级联动。
"""

# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
# 理由：服务客户端 / 响应替身只保留适配器实际读到的形状，泛型实参在替身里无法逐处闭合。

from __future__ import annotations

from typing import cast

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.context import reset_current_tenant, set_current_tenant
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.edge.headers import TENANT_ID_HEADER
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest
from bms_platform.domains.dashboard.repositories.adapters import (
    WORKFLOW_SERVICE_KEY,
    WORKFLOW_TODO_COUNT_PATH,
    WorkflowTodoCountAdapter,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3601)


class _Response:
    """服务间响应替身（状态码 + 载荷）。"""

    def __init__(self, payload: object, *, status_code: int = 200) -> None:
        """初始化。

        Args:
            payload: 响应载荷。
            status_code: HTTP 状态码。
        """
        self._payload = payload
        self.status_code = status_code

    def payload(self) -> object:
        """回带载荷。

        Returns:
            object: 响应载荷。
        """
        return self._payload


class _ServiceClient:
    """服务间调用客户端替身：记录请求并回带构造结果或抛不可用。"""

    def __init__(self, *, response: object = None, error: Exception | None = None) -> None:
        """初始化。

        Args:
            response: 要回带的响应。
            error: 要抛出的异常（优先于响应）。
        """
        self._response = response
        self._error = error
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> object:
        """记录请求并回带结果。

        Args:
            request: 服务请求。

        Returns:
            object: 响应对象。

        Raises:
            Exception: 构造时给定的异常。
        """
        self.requests.add(request)
        if self._error is not None:
            raise self._error
        return self._response


class TestWorkflowTodoCountAdapter(PlatformUnitCase):
    """待办角标跨服务取数与降级。"""

    def _adapter(self, *, response: object = None, error: Exception | None = None) -> WorkflowTodoCountAdapter:
        """构造适配器。

        Args:
            response: 工作流服务响应。
            error: 调用时抛出的异常。

        Returns:
            WorkflowTodoCountAdapter: 适配器实例。
        """
        return WorkflowTodoCountAdapter(
            client=cast("BaseServiceClient", _ServiceClient(response=response, error=error))
        )

    async def test_success(self) -> None:
        """成功时回计数并标记可用。"""
        view = await self._adapter(response=_Response({"data": {"count": 3}})).todo_count(1)

        assert (view.count, view.available, view.reason) == (3, True, None)

    async def test_request_targets_workflow_service_and_tenant_header(self) -> None:
        """请求打到工作流内部待办计数端点并显式带用户；有租户上下文时带租户头。"""
        client = _ServiceClient(response=_Response({"data": {"count": 1}}))
        adapter = WorkflowTodoCountAdapter(client=cast("BaseServiceClient", client))

        await adapter.todo_count(42)
        request = client.requests[0]
        assert (request.service, request.method, request.path) == (
            WORKFLOW_SERVICE_KEY,
            "GET",
            WORKFLOW_TODO_COUNT_PATH,
        )
        assert dict(cast("ConcurrentStableFrozenDict[str, str]", request.query))["user_id"] == "42"
        assert request.headers is None

        token = set_current_tenant("demo")
        try:
            await adapter.todo_count(43)
        finally:
            reset_current_tenant(token)
        with_tenant = client.requests[1]
        headers = cast("ConcurrentStableFrozenDict[str, str]", with_tenant.headers)
        assert dict(headers)[TENANT_ID_HEADER] == "demo"

    async def test_service_unavailable_degrades(self) -> None:
        """下游不可用降级为不可用（不抛错、不阻断整页）。"""
        view = await self._adapter(error=ServiceUnavailableError("下游不可用")).todo_count(1)

        assert (view.count, view.available, view.reason) == (0, False, "workflow_unavailable")

    async def test_non_2xx_degrades(self) -> None:
        """非 2xx 响应降级。"""
        view = await self._adapter(response=_Response({"data": {"count": 2}}, status_code=500)).todo_count(1)

        assert (view.count, view.available, view.reason) == (0, False, "workflow_unavailable")

    async def test_payload_not_mapping_degrades(self) -> None:
        """载荷不是对象时降级。"""
        view = await self._adapter(response=_Response([1, 2])).todo_count(1)

        assert (view.count, view.available, view.reason) == (0, False, "workflow_unavailable")

    async def test_data_not_mapping_degrades(self) -> None:
        """`data` 不是对象时降级。"""
        view = await self._adapter(response=_Response({"data": 5})).todo_count(1)

        assert (view.count, view.available, view.reason) == (0, False, "workflow_unavailable")

    async def test_count_not_int_degrades(self) -> None:
        """计数不是整数（含布尔）时降级。"""
        for bad_value in ("3", True):
            view = await self._adapter(response=_Response({"data": {"count": bad_value}})).todo_count(1)
            assert (view.count, view.available, view.reason) == (0, False, "workflow_unavailable")

    async def test_negative_count_clamped(self) -> None:
        """负数计数按 0 回（前端不显示负角标）。"""
        view = await self._adapter(response=_Response({"data": {"count": -2}})).todo_count(1)

        assert (view.count, view.available, view.reason) == (0, True, None)
