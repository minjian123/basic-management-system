"""所有权守卫契约与计数（Kiwi 2724）：模式取值、计数快照与依赖注入。

为什么钉住：运行模式是「渐进治理」的唯一开关（`warn` 先可观测、`enforce` 才阻断），取值清单被人读与
配置校验共用；计数快照的三个字段是「守卫到底看没看、拦没拦」的唯一证据，字段名进指标与运维看板，
改名等于看板静默归零。依赖注入口按装配配置解析实现，测试里必须能拿到端口实例而不是空值。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request

from bms_core.boundary.base import (
    BOUNDARY_METRIC_CROSS_ACCESS,
    DEFAULT_OWNERSHIP_MODE,
    OWNERSHIP_MODES,
    BaseDataOwnershipGuard,
    OwnershipStats,
    OwnershipViolation,
    get_data_ownership_guard,
)
from bms_core.core.config import Settings
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2724)


class TestContract(UnitCase):
    """端口常量与抽象面。"""

    async def test_modes_and_default(self) -> None:
        """三种运行模式，缺省 `warn`（先可观测再阻断）。"""
        assert list(OWNERSHIP_MODES) == ["off", "warn", "enforce"]
        assert DEFAULT_OWNERSHIP_MODE == "warn"

    async def test_metric_name(self) -> None:
        """跨库访问指标名固定（运维看板按它取数）。"""
        assert BOUNDARY_METRIC_CROSS_ACCESS == "bms_boundary_cross_access_total"

    async def test_port_identity(self) -> None:
        """端口标识与契约版本（装配按 `[data_ownership].provider` 解析）。"""
        assert BaseDataOwnershipGuard.key == "data_ownership_guard"
        assert BaseDataOwnershipGuard.plugin_key == "data_ownership_guard"
        assert BaseDataOwnershipGuard.contract_version == "0.1.0"

    async def test_abstract_surface(self) -> None:
        """端口只要求「判定」与「取计数」两件事。"""
        assert BaseDataOwnershipGuard.__abstractmethods__ == frozenset({"assess", "snapshot"})

    async def test_violation_is_reexported(self) -> None:
        """越界契约与判定模块同一对象（避免两处各定义一份形状）。"""
        from bms_core.boundary.assess import OwnershipViolation as Assessed

        assert OwnershipViolation is Assessed


class TestStats(UnitCase):
    """计数快照。"""

    async def test_defaults_are_zero(self) -> None:
        """三项计数缺省为零。"""
        stats = OwnershipStats()

        assert (stats.statements, stats.violations, stats.blocked) == (0, 0, 0)

    async def test_count_fields_are_declared(self) -> None:
        """计数口径显式声明（汇总 / 上报按它取字段）。"""
        assert list(OwnershipStats.COUNT_FIELDS) == ["statements", "violations", "blocked"]


class TestInjection(UnitCase):
    """依赖注入口：按装配配置解析守卫实现。"""

    async def test_resolves_from_assembly_settings(self) -> None:
        """从请求装配的配置解析实现（测试基座声明 null 档即得占位守卫）。"""
        settings = Settings.model_validate({"data_ownership": {"provider": "null"}})
        request = cast("Request", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings))))

        guard: Any = get_data_ownership_guard(request)

        assert isinstance(guard, BaseDataOwnershipGuard)
        assert len(guard.assess("select * from sys_user", service="platform")) == 0
