"""工作台端口适配器（Kiwi 3190）：角色读面、未读角标跨服务降级与两个占位实现。

未读角标以通知服务为唯一口径：本适配器只转发，任何异常 / 非 2xx / 载荷非约定形态都降级为
`available=False`（前端隐藏角标，不阻断整页）。服务间调用以业务端口替身注入，不连真实服务。
"""

from __future__ import annotations

# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
# 理由：角色摘要 / 响应 / 客户端三个替身只保留适配器实际读到的形状（协议完整形状由实现类用例保证），
# 泛型实参在替身里无法逐处闭合，静态检查会判为「类型部分未知」。
from dataclasses import dataclass
from typing import cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest
from bms_platform.domains.dashboard.repositories.adapters import (
    NOTIFICATION_SERVICE_KEY,
    NOTIFICATION_UNREAD_PATH,
    NotificationBadgeAdapter,
    NullDatasetProbe,
    NullTodoCountProvider,
    RoleQueryAdapter,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3190)


@dataclass(frozen=True)
class _RoleSummary:
    """角色摘要替身。"""

    id: int
    role_type: str
    status: str = "enabled"


class _RoleReader:
    """角色读面替身：按用户与按主键回带构造清单。"""

    def __init__(self, summaries: ConcurrentStableFrozenDict[int, _RoleSummary] | None = None) -> None:
        """初始化。

        Args:
            summaries: 主键 → 摘要（None 表示空）。
        """
        self._summaries = summaries if summaries is not None else ConcurrentStableFrozenDict()

    async def list_by_user(self, user_id: int) -> ConcurrentStableList[_RoleSummary]:
        """按用户回带构造清单。

        Args:
            user_id: 用户主键。

        Returns:
            ConcurrentStableList[_RoleSummary]: 摘要。
        """
        del user_id
        return ConcurrentStableList(self._summaries.values())

    async def list_by_ids(self, role_ids: ConcurrentStableList[int]) -> ConcurrentStableList[_RoleSummary]:
        """按主键回带命中的摘要（不存在的键不返回）。

        Args:
            role_ids: 角色主键清单。

        Returns:
            ConcurrentStableList[_RoleSummary]: 摘要。
        """
        return ConcurrentStableList(self._summaries[key] for key in role_ids if key in self._summaries)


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
    """服务间调用客户端替身：回带构造结果或抛不可用。"""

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


class TestRoleQueryAdapter(PlatformUnitCase):
    """角色读面适配。"""

    async def test_roles_of_user_converts_pairs(self) -> None:
        """按插入序转成 `(role_type, role_id)`。"""
        reader = _RoleReader(
            ConcurrentStableFrozenDict(
                {7: _RoleSummary(id=7, role_type="custom"), 3: _RoleSummary(id=3, role_type="system")}
            )
        )

        pairs = await RoleQueryAdapter(reader).roles_of_user(1)

        assert list(pairs) == [("custom", 7), ("system", 3)]

    async def test_roles_by_ids_delegates(self) -> None:
        """按主键批量取摘要原样回带（不存在的键不返回）。"""
        reader = _RoleReader(ConcurrentStableFrozenDict({7: _RoleSummary(id=7, role_type="custom")}))
        adapter = RoleQueryAdapter(reader)

        found = await adapter.roles_by_ids(ConcurrentStableList((7, 8)))

        assert [int(item.id) for item in found] == [7]

    async def test_empty(self) -> None:
        """无角色时两侧都回空。"""
        adapter = RoleQueryAdapter(_RoleReader())

        assert not await adapter.roles_of_user(1)
        assert not await adapter.roles_by_ids(ConcurrentStableList((1,)))


class TestNotificationBadgeAdapter(PlatformUnitCase):
    """未读角标跨服务取数与降级。"""

    def _adapter(self, *, response: object = None, error: Exception | None = None) -> NotificationBadgeAdapter:
        """构造适配器。

        Args:
            response: 通知服务响应。
            error: 调用时抛出的异常。

        Returns:
            NotificationBadgeAdapter: 适配器实例。
        """
        return NotificationBadgeAdapter(
            client=cast("BaseServiceClient", _ServiceClient(response=response, error=error))
        )

    async def test_success(self) -> None:
        """成功时回计数并标记可用。"""
        view = await self._adapter(response=_Response({"data": {"count": 3}})).unread_count(1)

        assert (view.count, view.available, view.reason) == (3, True, None)

    async def test_request_targets_notification_service(self) -> None:
        """请求打到通知服务内部未读端点并显式带用户。"""
        client = _ServiceClient(response=_Response({"data": {"count": 1}}))
        adapter = NotificationBadgeAdapter(client=cast("BaseServiceClient", client))

        await adapter.unread_count(42)

        request = client.requests[0]
        assert (request.service, request.method, request.path) == (
            NOTIFICATION_SERVICE_KEY,
            "GET",
            NOTIFICATION_UNREAD_PATH,
        )
        assert dict(cast("ConcurrentStableFrozenDict[str, str]", request.query))["user_id"] == "42"

    async def test_service_unavailable_degrades(self) -> None:
        """下游不可用降级为不可用（不抛错、不阻断整页）。"""
        view = await self._adapter(error=ServiceUnavailableError("下游不可用")).unread_count(1)

        assert (view.count, view.available, view.reason) == (0, False, "notification_unavailable")

    async def test_non_2xx_degrades(self) -> None:
        """非 2xx 响应降级。"""
        view = await self._adapter(response=_Response({"data": {"count": 2}}, status_code=500)).unread_count(1)

        assert (view.available, view.reason) == (False, "notification_unavailable")

    async def test_payload_not_mapping_degrades(self) -> None:
        """载荷不是对象时降级。"""
        assert not (await self._adapter(response=_Response([1, 2])).unread_count(1)).available

    async def test_data_not_mapping_degrades(self) -> None:
        """`data` 不是对象时降级。"""
        assert not (await self._adapter(response=_Response({"data": 5})).unread_count(1)).available

    async def test_count_not_int_degrades(self) -> None:
        """计数不是整数（含布尔）时降级。"""
        assert not (await self._adapter(response=_Response({"data": {"count": "3"}})).unread_count(1)).available
        assert not (await self._adapter(response=_Response({"data": {"count": True}})).unread_count(1)).available

    async def test_negative_count_clamped(self) -> None:
        """负数计数按 0 回（前端不显示负角标）。"""
        view = await self._adapter(response=_Response({"data": {"count": -2}})).unread_count(1)

        assert (view.count, view.available) == (0, True)


class TestPlaceholders(PlatformUnitCase):
    """两个占位实现。"""

    async def test_todo_unavailable(self) -> None:
        """待办占位恒不可用（工作流未落地）。"""
        view = await NullTodoCountProvider().todo_count(1)

        assert (view.count, view.available, view.reason) == (0, False, "workflow_unavailable")

    async def test_dataset_probe_returns_none(self) -> None:
        """数据集探测恒回「未接入」（None）。"""
        assert await NullDatasetProbe().is_available("ns_ds") is None
