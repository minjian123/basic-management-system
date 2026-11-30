"""健康注册表占位实现（Kiwi 2992）。

为什么钉住：未接入真实探针时，占位注册表必须「恒就绪且不探依赖」——若它开始聚合登记项
或抛出未就绪，未装探针的部署会被误判为不 ready。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.exceptions import ConflictError
from bms_core.health.base import BaseHealthCheck, HealthCheckResult
from bms_core.health.null import NullHealthCheckRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2992)


class _OkCheck(BaseHealthCheck):
    """始终就绪的检查项。"""

    @property
    def key(self) -> str:
        """检查项键。"""
        return "redis"

    def describe(self) -> str:
        """元信息描述。"""
        return "检查项 redis"

    async def check(self) -> HealthCheckResult:
        """返回就绪。"""
        return HealthCheckResult(name=self.key, ok=True)


class TestNullRegistry(UnitCase):
    """占位注册表：检查项恒空、聚合恒通过。"""

    def test_checks_are_always_empty(self) -> None:
        """即便登记了检查项，占位注册表的检查项集也为空。"""
        registry = NullHealthCheckRegistry()
        registry.register(_OkCheck())

        assert list(registry.checks()) == []
        assert list(registry.keys()) == ["redis"]

    async def test_aggregate_is_always_ready(self) -> None:
        """聚合固定通过（不探依赖）。"""
        registry = NullHealthCheckRegistry()
        registry.register(_OkCheck())

        report = await registry.aggregate()

        assert report.ok is True
        assert list(report.checks) == []

    def test_duplicate_key_is_rejected(self) -> None:
        """登记仍走公共唯一性语义（重复键不许静默覆盖）。"""
        registry = NullHealthCheckRegistry()
        registry.register(_OkCheck())

        with pytest.raises(ConflictError):
            registry.register(_OkCheck())
