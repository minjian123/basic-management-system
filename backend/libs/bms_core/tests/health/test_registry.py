"""健康检查真实注册表（Kiwi 2993）。

为什么钉住：真实注册表是装配期登记的落点——键取检查项 `key`（重复键必须拒重，否则后登记的探针
会静默顶掉前面的），超时值经构造注入（`[health]` 配置的唯一下传口），聚合走基座模板（不另写一份）。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.exceptions import ConflictError
from bms_core.health.base import (
    DEFAULT_CHECK_TIMEOUT_MS,
    DEFAULT_TOTAL_TIMEOUT_MS,
    BaseHealthCheck,
    HealthCheckResult,
)
from bms_core.health.registry import HealthCheckRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2993)


class _Check(BaseHealthCheck):
    """按给定键返回就绪的检查项。"""

    def __init__(self, key: str, *, required: bool = True) -> None:
        self._key = key
        self.required = required

    @property
    def key(self) -> str:
        """检查项键。"""
        return self._key

    def describe(self) -> str:
        """元信息描述。"""
        return f"检查项 {self._key}"

    async def check(self) -> HealthCheckResult:
        """返回就绪。"""
        return HealthCheckResult(name=self._key, ok=True)


class TestHealthCheckRegistry(UnitCase):
    """登记 / 解析 / 顺序 / 聚合与超时注入。"""

    def test_default_timeouts(self) -> None:
        """缺省超时取本域常量。"""
        registry = HealthCheckRegistry()

        assert registry._check_timeout_ms == DEFAULT_CHECK_TIMEOUT_MS
        assert registry._total_timeout_ms == DEFAULT_TOTAL_TIMEOUT_MS

    def test_timeouts_are_injectable(self) -> None:
        """超时值经构造注入（装配工厂取 `[health]` 配置下传）。"""
        registry = HealthCheckRegistry(check_timeout_ms=123, total_timeout_ms=456)

        assert registry._check_timeout_ms == 123
        assert registry._total_timeout_ms == 456

    def test_registration_keeps_order_and_resolves_by_key(self) -> None:
        """登记保序、按 key 解析。"""
        registry = HealthCheckRegistry()
        redis = _Check("redis")
        database = _Check("database")

        registry.register(redis)
        registry.register(database)

        assert list(registry.keys()) == ["redis", "database"]
        assert registry.get("redis") is redis
        assert registry.get("missing") is None
        assert [check.key for check in registry.checks()] == ["redis", "database"]

    def test_duplicate_key_is_rejected(self) -> None:
        """同键重复登记拒重（10003）。"""
        registry = HealthCheckRegistry()
        registry.register(_Check("redis"))

        with pytest.raises(ConflictError) as exc:
            registry.register(_Check("redis"))

        assert exc.value.code == 10003

    async def test_aggregate_uses_base_template(self) -> None:
        """聚合走基座模板：必需项全通过即就绪，非必需项出现在报告里。"""
        registry = HealthCheckRegistry()
        registry.register(_Check("redis"))
        registry.register(_Check("catalog", required=False))

        report = await registry.aggregate()

        assert report.ok is True
        assert [result.name for result in report.checks] == ["redis", "catalog"]
