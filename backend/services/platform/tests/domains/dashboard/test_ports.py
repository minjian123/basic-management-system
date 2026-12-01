"""首页工作台域端口协议（Kiwi 3183）：五个 Protocol 的方法集合、异步语义与不可实例化。

域实现只依赖这些接口（角色读面 / 待办 / 未读 / 数据集探测由装配面注入），协议面漂移会让适配器与
测试桩同时失配，故用护栏用例锁定。
"""

from __future__ import annotations

import inspect

import pytest

from bms_platform.domains.dashboard import ports
from bms_platform.domains.dashboard.ports import (
    DatasetProbePort,
    NotificationBadgePort,
    RolePort,
    RoleSummaryView,
    TodoCountPort,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3183)

_PROTOCOLS = (DatasetProbePort, NotificationBadgePort, RolePort, RoleSummaryView, TodoCountPort)


class TestPortSurface(PlatformUnitCase):
    """协议导出面与不可实例化。"""

    async def test_declares_five_symbols(self) -> None:
        """`__all__` 恰好五项。"""
        assert sorted(ports.__all__) == sorted(
            ("DatasetProbePort", "NotificationBadgePort", "RolePort", "RoleSummaryView", "TodoCountPort")
        )

    async def test_protocols_are_not_instantiable(self) -> None:
        """协议不可实例化（实现由装配面注入）。"""
        for protocol in _PROTOCOLS:
            with pytest.raises(TypeError):
                protocol()  # type: ignore[call-arg]

    async def test_declared_symbols_resolve(self) -> None:
        """每个导出符号都能取到对象且非私有。"""
        for symbol in ports.__all__:
            assert getattr(ports, symbol, None) is not None
            assert not symbol.startswith("_")


class TestRolePorts(PlatformUnitCase):
    """角色读面协议。"""

    async def test_roles_of_user_signature(self) -> None:
        """`roles_of_user` 是协程且只带 `user_id`。"""
        method = RolePort.roles_of_user

        assert inspect.iscoroutinefunction(method)
        assert list(inspect.signature(method).parameters) == ["self", "user_id"]

    async def test_roles_by_ids_signature(self) -> None:
        """`roles_by_ids` 是协程且只带主键清单（角色模板绑定校验用）。"""
        method = RolePort.roles_by_ids

        assert inspect.iscoroutinefunction(method)
        assert list(inspect.signature(method).parameters) == ["self", "role_ids"]

    async def test_summary_view_has_three_properties(self) -> None:
        """角色摘要视图含主键 / 类型 / 状态三个属性（状态用于「启用才可绑模板」）。"""
        assert {"id", "role_type", "status"} <= set(dir(RoleSummaryView))


class TestBadgePorts(PlatformUnitCase):
    """角标与数据集探测协议。"""

    async def test_todo_and_notification_are_coroutines(self) -> None:
        """待办与未读都是协程且只带 `user_id`。"""
        for method in (TodoCountPort.todo_count, NotificationBadgePort.unread_count):
            assert inspect.iscoroutinefunction(method)
            assert list(inspect.signature(method).parameters) == ["self", "user_id"]

    async def test_dataset_probe_returns_tristate(self) -> None:
        """数据集探测是协程且只带数据集标识（三态：可用 / 不可用 / 未接入）。"""
        method = DatasetProbePort.is_available

        assert inspect.iscoroutinefunction(method)
        assert list(inspect.signature(method).parameters) == ["self", "dataset_id"]
