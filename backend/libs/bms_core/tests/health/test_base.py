"""健康检查契约与聚合模板（Kiwi 2990）。

为什么钉住：聚合模板是 `/readyz` 的唯一判定实现，五处口径错了会让探针给出错误结论：
① 空注册表必须视为就绪（否则未装探针的服务永远不 ready）；
② 结果必须按注册顺序（否则报告字段位置随并发漂移）；
③ 单项异常收敛为异常类名（不把堆栈 / 连接串泄漏到探针响应）；
④ 单项超时与整体超时都要兜底，未完成项标 `TimeoutError`；
⑤ 非必需项（`required=False`）失败只标记降级可见，不产生 503。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConflictError
from bms_core.fallback import base as fallback_base
from bms_core.health import base as health_base
from bms_core.health.base import (
    DEFAULT_CHECK_TIMEOUT_MS,
    DEFAULT_TOTAL_TIMEOUT_MS,
    DEPENDENCIES,
    BaseHealthCheck,
    BaseHealthCheckRegistry,
    HealthCheckReport,
    HealthCheckResult,
    get_health_check_registry,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2990)


class _OkCheck(BaseHealthCheck):
    """始终就绪的检查项。"""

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


class _BrokenCheck(_OkCheck):
    """抛错的检查项。"""

    async def check(self) -> HealthCheckResult:
        """恒抛连接异常。"""
        raise ConnectionError("依赖不可达")


class _HangingCheck(_OkCheck):
    """永不返回的检查项（用于验证超时兜底）。"""

    async def check(self) -> HealthCheckResult:
        """等到被超时取消。"""
        await asyncio.Event().wait()
        return HealthCheckResult(name=self.key, ok=True)  # pragma: no cover - 被超时取消后不可达


class _Registry(BaseHealthCheckRegistry):
    """最小注册表实现（键取检查项 key）。"""

    @classmethod
    def _provider_key(cls, provider: BaseHealthCheck) -> str:
        """注册项键。"""
        return provider.key


class TestDataContracts(UnitCase):
    """结果与报告数据契约。"""

    def test_result_defaults(self) -> None:
        """单项结果：就绪时 `error` 为空，名称可读。"""
        result = HealthCheckResult(name="redis", ok=True)

        assert result.error is None

    def test_report_defaults_to_empty_checks(self) -> None:
        """报告缺省检查项为空（不共享可变默认值）。"""
        first = HealthCheckReport(ok=True)
        second = HealthCheckReport(ok=True)

        assert list(first.checks) == []
        assert first.checks is not second.checks

    def test_check_name_alias(self) -> None:
        """检查项 `name` 是 `key` 的等价别名。"""
        check = _OkCheck("database")

        assert check.name == "database"

    def test_constants_and_dependencies(self) -> None:
        """超时缺省值与依赖标识清单（单向复用降级域）。"""
        assert DEFAULT_CHECK_TIMEOUT_MS == 2000
        assert DEFAULT_TOTAL_TIMEOUT_MS == 5000
        assert DEPENDENCIES is fallback_base.DEPENDENCIES


class TestAggregate(UnitCase):
    """聚合模板：空集、保序、异常、两级超时与非必需项。"""

    async def test_empty_registry_is_ready(self) -> None:
        """空注册表视为就绪。"""
        report = await _Registry().aggregate()

        assert report.ok is True
        assert list(report.checks) == []

    async def test_results_keep_registration_order(self) -> None:
        """结果按注册顺序返回，键与检查项一致。"""
        registry = _Registry()
        registry.register(_OkCheck("redis"))
        registry.register(_OkCheck("database"))

        report = await registry.aggregate()

        assert [result.name for result in report.checks] == ["redis", "database"]
        assert report.ok is True

    async def test_check_exception_becomes_error_class_name(self) -> None:
        """单项异常收敛为异常类名，整体不就绪。"""
        registry = _Registry()
        registry.register(_BrokenCheck("database"))

        report = await registry.aggregate()

        assert report.ok is False
        assert report.checks[0].error == "ConnectionError"

    async def test_non_required_failure_keeps_overall_ready(self) -> None:
        """非必需项失败只标记降级可见，不影响整体就绪。"""
        registry = _Registry()
        registry.register(_OkCheck("database"))
        registry.register(_BrokenCheck("catalog", required=False))

        report = await registry.aggregate()

        assert report.ok is True
        assert report.checks[1].error == "ConnectionError"

    async def test_single_check_timeout_marks_timeout_error(self) -> None:
        """单项超时：该项标 TimeoutError，其余照常（单项隔离）。"""
        registry = _Registry(check_timeout_ms=5)
        registry.register(_HangingCheck("redis"))
        registry.register(_OkCheck("database"))

        report = await registry.aggregate()

        assert report.ok is False
        assert report.checks[0].error == "TimeoutError"
        assert report.checks[1].ok is True

    async def test_total_timeout_marks_unfinished_checks(self) -> None:
        """整体超时：未完成项按 TimeoutError 兜底，不留空洞。"""
        registry = _Registry(check_timeout_ms=10_000, total_timeout_ms=5)
        registry.register(_HangingCheck("redis"))

        report = await registry.aggregate()

        assert report.ok is False
        assert report.checks[0].error == "TimeoutError"


class TestRegistryContract(UnitCase):
    """注册表登记语义与提供者。"""

    def test_duplicate_key_is_rejected(self) -> None:
        """同键重复登记拒重（10003）。"""
        registry = _Registry()
        registry.register(_OkCheck("redis"))

        with pytest.raises(ConflictError) as exc:
            registry.register(_OkCheck("redis"))

        assert exc.value.code == 10003

    def test_provider_is_resolved_with_contract_version(self) -> None:
        """依赖注入提供者按装配配置解析，并传契约版本。"""
        sentinel = SimpleNamespace(name="registry")
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(health_base, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_health_check_registry(cast("Any", request)) is sentinel
        assert list(calls) == [
            ("health_check_registry", settings.health_check_registry.provider, BaseHealthCheckRegistry.contract_version)
        ]
