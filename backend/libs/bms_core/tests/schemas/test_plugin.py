"""插件清单契约（Kiwi 2708）：注册实现、能力分组与跨服务聚合视图。

为什么钉住：这份契约是「平台超管统一查看插件」的面板数据面，`status` 用字面量区分「当前选中（active）」
与「仅注册（registered）」——若放宽成任意字符串，面板就无法区分「选中的实现」与「可选项」；
跨服务聚合里 `unreachable` 是**正常结果**（条目保留、组为空），不是错误，聚合响应不能因此整单失败，
所以 `placeholder` 与 `status` 的语义都要在契约层钉住。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.plugin import (
    PluginAggregateResponse,
    PluginAggregateServiceResponse,
    PluginGroupResponse,
    PluginImplementationResponse,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2708)


def _implementation(status: str = "active") -> PluginImplementationResponse:
    """构造一条注册实现条目。

    Args:
        status: 状态值（非法取值由校验拒绝，属被测行为本身）。

    Returns:
        PluginImplementationResponse: 实现条目。
    """
    return PluginImplementationResponse.model_validate(
        {"plugin_name": "default", "contract_version": "1.0.0", "status": status}
    )


class TestImplementation(UnitCase):
    """注册实现条目：状态字面量取值。"""

    async def test_two_states_are_allowed(self) -> None:
        """只有「选中」与「已注册」两种状态（面板据此区分实现角色）。"""
        assert _implementation("active").status == "active"
        assert _implementation("registered").status == "registered"

    async def test_unknown_state_is_rejected(self) -> None:
        """未登记状态即校验失败（任意字符串会让面板无法分流）。"""
        with pytest.raises(ValidationError):
            _implementation("maybe")


class TestGroup(UnitCase):
    """能力分组：选中实现与实现清单。"""

    async def test_group_keeps_implementation_order(self) -> None:
        """实现清单保序（按实现名升序由上层排好，契约不重排）。"""
        group = PluginGroupResponse(
            plugin_key="masking",
            provider="default",
            implementations=ConcurrentStableList([_implementation(), _implementation("registered")]),
        )

        assert group.provider == "default"
        assert isinstance(group.implementations, ConcurrentStableList)
        assert [item.status for item in group.implementations] == ["active", "registered"]


class TestAggregate(UnitCase):
    """跨服务聚合：不可达服务保留条目、占位标记。"""

    async def test_unreachable_service_keeps_entry(self) -> None:
        """取数失败的服务仍在清单里（组为空），不使整请求失败。"""
        service = PluginAggregateServiceResponse(
            service_key="report", service_title="报表服务", status="unreachable", groups=ConcurrentStableList()
        )

        assert service.status == "unreachable"
        assert len(service.groups) == 0

    async def test_placeholder_flag_and_services(self) -> None:
        """占位实现时 `placeholder=true` 且服务清单为空（前端据此显示「待接入」）。"""
        response = PluginAggregateResponse(placeholder=True, services=ConcurrentStableList())

        assert response.placeholder is True
        assert isinstance(response.services, ConcurrentStableList)
        assert response.model_dump_json() == '{"placeholder":true,"services":[]}'
