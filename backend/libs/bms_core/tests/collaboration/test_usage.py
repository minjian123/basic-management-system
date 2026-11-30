"""能力降级声明校验与统一执行入口（Kiwi 3044）。

为什么钉住：降级只能由消费方**显式声明**、且写 / 强一致路径一律不许声明——校验漏一条，
写链路就会在失败时静默返回空集；执行入口漏判一条，未声明降级的失败会被吞掉。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import pytest

from bms_core.collaboration.base import CapabilityEndpoint
from bms_core.collaboration.usage import (
    DEGRADE_EMPTY,
    DEGRADE_MODES,
    DEGRADE_NONE,
    DEGRADE_STALE,
    METRIC_CAPABILITY_DEGRADE,
    METRIC_CAPABILITY_RESOLVE_ERROR,
    CapabilityUsage,
    call_capability,
    capability_usage_view,
    capability_usages,
    find_capability_usage,
    inspect_capability_usages,
    register_capability_usages,
    validate_capability_usages,
)
from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.exceptions import CatalogError, ParamError
from bms_core.services.module_registry import (
    CollaborationRecord,
    register_collaboration_records,
    register_domain_services,
)
from bms_core.testing.case import UnitCase
from tests_support.collaboration import isolated_collaboration_catalogs
from tests_support.metrics import RecordingMetrics

pytestmark = pytest.mark.kiwi_id(3044)

_READ = "biz.identity.user.read"
_WRITE = "biz.identity.user.write"
_DISABLED = "biz.identity.user.disabled"
_CODES = "biz.identity.user.codes"


class _UsageCase(UnitCase):
    """协作域进程级登记隔离。"""

    async def setup_layer(self) -> None:
        """用例前保存并清空协作域登记。"""
        await super().setup_layer()
        self._stack.enter_context(isolated_collaboration_catalogs())

    def install(self) -> None:
        """登记能力目录（禁用条目改状态）与域承载。"""
        records = ConcurrentStableList(
            (
                CollaborationRecord(
                    name=_READ,
                    domain="identity",
                    kind="read",
                    contract_version="1.0.0",
                    path="/api/v1/identity/users",
                ),
                CollaborationRecord(
                    name=_WRITE,
                    domain="identity",
                    kind="write",
                    contract_version="1.0.0",
                    path="/api/v1/identity/users",
                ),
                CollaborationRecord(
                    name=_DISABLED,
                    domain="identity",
                    kind="read",
                    contract_version="1.0.0",
                    path="/api/v1/identity/users",
                    status="disabled",
                ),
                CollaborationRecord(
                    name=_CODES,
                    domain="identity",
                    kind="codes",
                    contract_version="1.0.0",
                ),
            )
        )
        register_collaboration_records(records)
        register_domain_services(ConcurrentStableFrozenDict({"identity": "identity"}))


class TestRegisterAndView(_UsageCase):
    """使用声明登记与视图。"""

    def test_degrade_modes_are_three(self) -> None:
        """降级模式三档固定。"""
        assert list(DEGRADE_MODES) == [DEGRADE_NONE, DEGRADE_EMPTY, DEGRADE_STALE]

    def test_register_is_idempotent_for_same_value(self) -> None:
        """同消费方同值重复登记：覆盖不报错。"""
        declared = ConcurrentStableList((CapabilityUsage(name=_READ),))

        register_capability_usages("platform", declared)
        register_capability_usages("platform", declared)

        assert [item.name for item in capability_usages("platform")] == [_READ]

    def test_register_conflict_is_rejected(self) -> None:
        """同消费方异值登记：拒（不静默取一侧）。"""
        register_capability_usages("platform", (CapabilityUsage(name=_READ),))

        with pytest.raises(CatalogError) as exc:
            register_capability_usages("platform", (CapabilityUsage(name=_WRITE),))

        assert "能力使用登记冲突" in str(exc.value)

    def test_empty_consumer_is_rejected(self) -> None:
        """消费方标识为空：拒。"""
        with pytest.raises(CatalogError) as exc:
            register_capability_usages("", (CapabilityUsage(name=_READ),))

        assert "缺少消费方标识" in str(exc.value)

    def test_view_and_lookup(self) -> None:
        """视图可读、按名查找命中与未命中。"""
        register_capability_usages("platform", (CapabilityUsage(name=_READ, degrade=DEGRADE_EMPTY, reason="读侧可空"),))

        view = capability_usage_view()
        found = find_capability_usage("platform", _READ)

        assert list(view) == ["platform"]
        assert found is not None
        assert found.degrade == DEGRADE_EMPTY
        assert find_capability_usage("platform", _WRITE) is None
        assert not capability_usages("identity")


class TestInspectUsages(_UsageCase):
    """声明校验九类问题。"""

    def test_valid_declarations_pass(self) -> None:
        """全部合法：无错误。"""
        self.install()

        errors = inspect_capability_usages("platform", (CapabilityUsage(name=_READ),))

        assert not errors

    def test_invalid_degrade_mode(self) -> None:
        """降级模式非法。"""
        self.install()

        errors = inspect_capability_usages("platform", (CapabilityUsage(name=_READ, degrade="cache", reason="x"),))

        assert len(errors) == 1
        assert "降级模式非法" in errors[0]

    def test_degrade_requires_reason(self) -> None:
        """声明降级必须给理由。"""
        self.install()

        errors = inspect_capability_usages("platform", (CapabilityUsage(name=_READ, degrade=DEGRADE_EMPTY),))

        assert len(errors) == 1
        assert "须给出理由" in errors[0]

    def test_stale_degrade_is_unsupported(self) -> None:
        """旧副本降级尚无投影来源：声明即拒。"""
        self.install()

        errors = inspect_capability_usages(
            "platform", (CapabilityUsage(name=_READ, degrade=DEGRADE_STALE, reason="旧副本"),)
        )

        assert len(errors) == 1
        assert "暂不支持" in errors[0]

    def test_duplicate_declaration(self) -> None:
        """同一消费方重复声明同一能力。"""
        self.install()

        errors = inspect_capability_usages("platform", (CapabilityUsage(name=_READ), CapabilityUsage(name=_READ)))

        assert len(errors) == 1
        assert "使用声明重复" in errors[0]

    def test_undeclared_capability_of_deployed_product(self) -> None:
        """声明了未登记能力（产品已部署）：拒。"""
        self.install()

        errors = inspect_capability_usages("platform", (CapabilityUsage(name="biz.identity.user.missing"),))

        assert len(errors) == 1
        assert "声明了未登记的能力" in errors[0]

    def test_undeployed_provider_is_skipped(self) -> None:
        """提供方产品未部署：跳过校验（单仓部署不得拒启）。"""
        self.install()

        errors = inspect_capability_usages("platform", (CapabilityUsage(name="mdm.identity.user.read"),))

        assert not errors

    def test_disabled_capability_is_rejected(self) -> None:
        """声明了已禁用的能力：拒。"""
        self.install()

        errors = inspect_capability_usages("platform", (CapabilityUsage(name=_DISABLED),))

        assert len(errors) == 1
        assert "已禁用的能力" in errors[0]

    def test_write_capability_cannot_degrade(self) -> None:
        """写 / 强一致能力不得声明降级。"""
        self.install()

        errors = inspect_capability_usages(
            "platform", (CapabilityUsage(name=_WRITE, degrade=DEGRADE_EMPTY, reason="写侧可空"),)
        )

        assert len(errors) == 1
        assert "不得声明降级" in errors[0]

    def test_validate_passes_when_all_clean(self) -> None:
        """全部合法：校验通过（不抛错）。"""
        self.install()

        validate_capability_usages("platform", (CapabilityUsage(name=_READ),))

    def test_validate_raises_with_all_errors(self) -> None:
        """校验失败即拒启，消息按能力逐条汇总。"""
        self.install()

        with pytest.raises(CatalogError) as exc:
            validate_capability_usages(
                "platform",
                (
                    CapabilityUsage(name=_READ, degrade="cache", reason="x"),
                    CapabilityUsage(name=_DISABLED, degrade="bad", reason="x"),
                ),
            )

        assert "能力使用登记校验失败" in str(exc.value)
        assert "降级模式非法" in str(exc.value)


class TestCallCapability(_UsageCase):
    """统一执行入口四态。"""

    async def test_success_returns_business_value(self) -> None:
        """取用与调用都成功：原样返回业务值。"""
        self.install()
        metrics = RecordingMetrics()

        async def _call(endpoint: CapabilityEndpoint) -> str:
            return endpoint.name

        result = await call_capability(
            _READ,
            consumer="platform",
            metrics=metrics,
            call=_call,
            fallback=lambda: "fallback",
        )

        assert result == _READ
        assert not metrics.counters

    async def test_resolve_failure_is_raised_without_declaration(self) -> None:
        """取用失败且未声明降级：原样上抛，并计取用失败。"""
        self.install()
        metrics = RecordingMetrics()

        async def _call(endpoint: CapabilityEndpoint) -> str:
            return endpoint.name

        with pytest.raises(ParamError):
            await call_capability(
                "biz.identity.user.missing",
                consumer="platform",
                metrics=metrics,
                call=_call,
                fallback=lambda: "fallback",
            )

        assert metrics.counter_values(METRIC_CAPABILITY_RESOLVE_ERROR) == [1.0]

    async def test_resolve_failure_degrades_when_declared(self) -> None:
        """取用失败但已声明空集降级：计数后返回兜底值。"""
        self.install()
        register_capability_usages(
            "platform", (CapabilityUsage(name="biz.identity.user.missing", degrade=DEGRADE_EMPTY, reason="启动窗口"),)
        )
        metrics = RecordingMetrics()

        async def _call(endpoint: CapabilityEndpoint) -> str:
            return endpoint.name

        result = await call_capability(
            "biz.identity.user.missing",
            consumer="platform",
            metrics=metrics,
            call=_call,
            fallback=lambda: "fallback",
        )

        assert result == "fallback"
        assert metrics.counter_values(METRIC_CAPABILITY_RESOLVE_ERROR) == [1.0]
        assert metrics.counter_values(METRIC_CAPABILITY_DEGRADE) == [1.0]

    async def test_call_failure_is_raised_without_declaration(self) -> None:
        """调用失败且未声明降级：原样上抛。"""
        self.install()
        metrics = RecordingMetrics()

        async def _call(endpoint: CapabilityEndpoint) -> str:
            raise ConnectionError("down")

        with pytest.raises(ConnectionError):
            await call_capability(
                _READ,
                consumer="platform",
                metrics=metrics,
                call=_call,
                fallback=lambda: "fallback",
            )

        assert not metrics.counters

    async def test_call_failure_degrades_when_declared(self) -> None:
        """调用失败但已声明降级：计数后返回兜底值。"""
        self.install()
        register_capability_usages("platform", (CapabilityUsage(name=_READ, degrade=DEGRADE_EMPTY, reason="卡片可空"),))
        metrics = RecordingMetrics()

        async def _call(endpoint: CapabilityEndpoint) -> str:
            raise ConnectionError("down")

        result = await call_capability(
            _READ,
            consumer="platform",
            metrics=metrics,
            call=_call,
            fallback=lambda: "fallback",
        )

        assert result == "fallback"
        assert metrics.counter_values(METRIC_CAPABILITY_DEGRADE) == [1.0]
        first = metrics.labels_of(METRIC_CAPABILITY_DEGRADE)[0]
        assert first is not None
        assert dict(first) == {"capability": _READ, "consumer": "platform", "mode": DEGRADE_EMPTY}

    async def test_missing_metrics_is_tolerated(self) -> None:
        """无指标器时降级照常执行（不因打点缺失失败）。"""
        self.install()
        register_capability_usages("platform", (CapabilityUsage(name=_READ, degrade=DEGRADE_EMPTY, reason="卡片可空"),))

        async def _call(endpoint: CapabilityEndpoint) -> str:
            raise ConnectionError("down")

        assert (
            await call_capability(_READ, consumer="platform", metrics=None, call=_call, fallback=lambda: "empty")
            == "empty"
        )
