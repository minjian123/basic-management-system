"""首页工作台域公共出口（Kiwi 3184）：DTO 与四个领域端口的再导出同源。

`public.py` 是唯一跨域引用面（D2）：只交不可变 DTO 与领域端口，**实现类与仓储不出本出口**。
"""

from __future__ import annotations

import pytest

from bms_platform.domains.dashboard import dto, ports, public
from bms_platform.domains.dashboard.repositories.adapters import (
    NotificationBadgeAdapter,
    NullDatasetProbe,
    RoleQueryAdapter,
    WorkflowTodoCountAdapter,
)
from bms_platform.domains.dashboard.repositories.card import DashboardCardI18nRepository, DashboardCardRepository
from bms_platform.domains.dashboard.repositories.template import DashboardTemplateRepository
from bms_platform.domains.dashboard.services.dashboard import DashboardService
from bms_platform.domains.dashboard.services.resolve import LayoutResolver
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3184)

_DTO_NAMES = ("BadgeCountView",)
_PORT_NAMES = ("DatasetProbePort", "NotificationBadgePort", "RolePort", "RoleSummaryView", "TodoCountPort")


class TestDashboardPublicExports(PlatformUnitCase):
    """出口符号集合与同源性。"""

    async def test_all_matches_expected_surface(self) -> None:
        """`__all__` 恰好一个 DTO + 五个端口。"""
        expected = set(_DTO_NAMES) | set(_PORT_NAMES)

        assert set(public.__all__) == expected
        assert len(set(public.__all__)) == len(public.__all__)

    async def test_every_symbol_resolvable(self) -> None:
        """每个导出符号都能取到对象，且私有名不入出口。"""
        for symbol in public.__all__:
            assert getattr(public, symbol, None) is not None, symbol
            assert not symbol.startswith("_")

    async def test_dtos_are_same_objects(self) -> None:
        """DTO 与 `dto.py` 同一对象（出口不复制定义）。"""
        for name in _DTO_NAMES:
            assert getattr(public, name) is getattr(dto, name)

    async def test_ports_are_same_objects(self) -> None:
        """端口与 `ports.py` 同一对象。"""
        for name in _PORT_NAMES:
            assert getattr(public, name) is getattr(ports, name)

    async def test_no_implementation_leaks(self) -> None:
        """实现类、仓储与解析器不出本出口（实现由装配面构造后注入）。"""
        leaked = (
            DashboardService,
            LayoutResolver,
            DashboardCardRepository,
            DashboardCardI18nRepository,
            DashboardTemplateRepository,
            RoleQueryAdapter,
            NotificationBadgeAdapter,
            WorkflowTodoCountAdapter,
            NullDatasetProbe,
        )

        for implementation in leaked:
            assert implementation.__name__ not in public.__all__
