"""能力授权启动装配（Kiwi 3348）：直读来源、同步两态、来源登记与预热、库不可用拒启。

为什么用「轻量 app + 真引擎路由 + 配置副本」：钩子只读 `app.state` 的四个字段（配置 / 引擎注册表 /
会话工厂 / 指标），P5 不允许改装配态 `app.state`，故按第 72 批分片预热同款自带一个只带 `state` 的
轻量对象；引擎仍是**共享测试库真引擎**（`ExistingEngineRouter` 只做「库键 → 既有引擎」查表）。

声明同步的两种状态用**方法替换**驱动（第 76 批拍板）：真跑同步会按「声明全集」撤销其他声明行，而
并行档多个用例共享一份库；同步本身的差异收敛已由 `services/test_capability_grant.py` 的单条用例覆盖，
这里只需覆盖钩子的控制流（有无差异 → 走不走写事务）。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.exc import SQLAlchemyError

from bms_core.collaboration.bootstrap import warm_capability_grant_views
from bms_core.collaboration.grant import (
    CapabilityGrant,
    GrantSyncPlan,
    grant_view_key,
)
from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.config import Settings, get_settings
from bms_core.core.exceptions import CatalogError
from bms_core.db.session import SessionFactory
from bms_platform.domains.platform_registry.services import capability_grant_bootstrap as module
from bms_platform.domains.platform_registry.services.capability_grant import CapabilityGrantService, GrantSyncReport
from bms_platform.domains.platform_registry.services.capability_grant_bootstrap import (
    PlatformCapabilityGrantSource,
    bootstrap_capability_grants,
)
from tests_support.cases import PlatformDbCase
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.metrics import RecordingMetrics
from tests_support.platform_registry import (
    DeclarationKeys,
    declaration_keys,
    drop_capability_grant,
    extra_declaration,
    grant_view_keys,
    preserved_grant_views,
    seed_capability_grant,
    seed_probe_collaboration,
)
from tests_support.shared_access import shared_engine, shared_platform_url

pytestmark = pytest.mark.kiwi_id(3348)


class _UnavailableRegistry:
    """取引擎即抛 `SQLAlchemyError` 的查表视图（构造「库未就绪」分支）。"""

    def is_sync_only(self, db_key: str) -> bool:
        """异步方言（先过方言判定，才会走到取引擎）。"""
        del db_key
        return False

    async def get(self, db_key: str, *, read_only: bool = False) -> Any:
        """取引擎失败。

        Args:
            db_key: 库键。
            read_only: 是否只读。

        Raises:
            SQLAlchemyError: 恒失败（模拟库未初始化）。
        """
        del db_key, read_only
        raise SQLAlchemyError("库未就绪（用例注入）")


class _BrokenRegistry:
    """取引擎即抛普通异常的查表视图（构造「非库类失败」的包装分支）。"""

    def is_sync_only(self, db_key: str) -> bool:
        """异步方言。"""
        del db_key
        return False

    async def get(self, db_key: str, *, read_only: bool = False) -> Any:
        """取引擎失败。

        Args:
            db_key: 库键。
            read_only: 是否只读。

        Raises:
            RuntimeError: 恒失败。
        """
        del db_key, read_only
        raise RuntimeError("装配异常（用例注入）")


def _settings_copy(*, service: str = "platform") -> Settings:
    """取配置副本：审计降为占位（避开请求级暂存），服务键固定。

    Args:
        service: 服务标识。

    Returns:
        Settings: 配置副本（只改副本，不动进程级配置）。
    """
    copied = get_settings().model_copy(deep=True)
    copied.app.service = service
    copied.audit.provider = "null"
    return copied


def _app(*, engine_registry: object, settings: Settings | None = None, metrics: object | None = None) -> Any:
    """构造只带钩子所读字段的轻量 app。

    Args:
        engine_registry: 引擎注册表（真引擎路由或失败视图）。
        settings: 配置副本（缺省取占位审计副本）。
        metrics: 指标器。

    Returns:
        Any: 具备 `state` 的轻量对象。
    """
    return SimpleNamespace(
        state=SimpleNamespace(
            settings=settings if settings is not None else _settings_copy(),
            engine_registry=engine_registry,
            session_factory=SessionFactory(),
            metrics=metrics,
        )
    )


class _BootstrapCase(PlatformDbCase):
    """共享库真引擎、授权视图保存-恢复与自造行清理。"""

    async def setup_layer(self) -> None:
        """前置：开共享库真引擎并保存授权视图全局。"""
        await super().setup_layer()
        self.keys: DeclarationKeys = declaration_keys(self.ns.prefix)
        self._engine = shared_engine(shared_platform_url())
        self._views = preserved_grant_views()
        self._views.__enter__()
        self._ids: ConcurrentStableList[int] = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """后置：删自造行、恢复授权视图全局并释放引擎。"""
        for row_id in self._ids:
            await drop_capability_grant(self.session, row_id)
        self._views.__exit__(None, None, None)
        await self._engine.dispose()
        await super().cleanup_layer()

    def router(self) -> ExistingEngineRouter:
        """库键 → 共享库真引擎的路由。

        Returns:
            ExistingEngineRouter: 路由适配器。
        """
        return ExistingEngineRouter(self._engine)

    async def seed_grant(self, consumer: str) -> int:
        """造一条启用授权（自造能力 × 指定消费方）。

        Args:
            consumer: 消费方键。

        Returns:
            int: 记录主键。
        """
        row_id = await seed_capability_grant(
            self.session,
            capability_name=self.keys.capability,
            consumer_key=consumer,
        )
        self._ids.add(row_id)
        return row_id


class TestGrantSource(_BootstrapCase):
    """授权视图来源（platform 直读平台库）。"""

    async def test_load_by_provider_and_consumer(self) -> None:
        """两个维度分别取到自造能力的启用授权。"""
        await self.seed_grant("platform")
        source = PlatformCapabilityGrantSource(_app(engine_registry=self.router()))
        with extra_declaration(seed_probe_collaboration(self.keys)):
            provider_grants = await source.load(provider="notification")
            consumer_grants = await source.load(consumer="platform")

        assert self.keys.capability in [grant.capability_name for grant in provider_grants]
        assert self.keys.capability in [grant.capability_name for grant in consumer_grants]

    async def test_load_all_groups_both_dimensions(self) -> None:
        """批量取数后按「承载域 / 消费方」两个视图键分组。"""
        await self.seed_grant("platform")
        source = PlatformCapabilityGrantSource(_app(engine_registry=self.router()))
        with extra_declaration(seed_probe_collaboration(self.keys)):
            views = await source.load_all(
                providers=ConcurrentStableList(("notification",)),
                consumer="platform",
            )

        assert grant_view_key(provider="notification") in views
        assert grant_view_key(consumer="platform") in views


class TestBootstrapHook(_BootstrapCase):
    """启动钩子：无差异早退、有差异走写事务、失败拒启。"""

    async def test_no_diff_path_registers_source_and_warms(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """声明与库内一致：不开写事务，仍登记来源并预热视图。"""

        async def _empty_plan(self: CapabilityGrantService) -> GrantSyncPlan:
            """只读比对返回空计划（无差异）并带一条警示（人工覆盖与声明不一致）。"""
            del self
            return GrantSyncPlan(
                creates=ConcurrentStableFrozenList(),
                restores=ConcurrentStableFrozenList(),
                revokes=ConcurrentStableFrozenList(),
                warnings=ConcurrentStableFrozenList(("声明与人工不一致：探针",)),
            )

        monkeypatch.setattr(CapabilityGrantService, "declared_plan", _empty_plan)
        app = _app(engine_registry=self.router(), metrics=RecordingMetrics())

        await bootstrap_capability_grants(app)

        assert list(grant_view_keys()), "预热后应有授权视图快照"

    async def test_diff_path_runs_sync(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """声明与库内有差异：进写事务段并调用同步（此处以记录型同步方法替换）。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()
        capability = self.keys.capability

        async def _plan_with_create(self: CapabilityGrantService) -> GrantSyncPlan:
            """只读比对返回「需新建一条」的计划。"""
            del self
            return GrantSyncPlan(
                creates=ConcurrentStableFrozenList(
                    (
                        CapabilityGrant(
                            capability_name=capability,
                            consumer_key="platform",
                            source="declared",
                            status="enabled",
                        ),
                    )
                ),
                restores=ConcurrentStableFrozenList(),
                revokes=ConcurrentStableFrozenList(),
                warnings=ConcurrentStableFrozenList(),
            )

        async def _record_sync(this: CapabilityGrantService) -> GrantSyncReport:
            """记录一次同步调用并返回带警示的报告（不落库）。"""
            del this
            calls.add("sync")
            return GrantSyncReport(
                created=1,
                warnings=ConcurrentStableFrozenList(("声明与人工不一致：探针",)),
            )

        monkeypatch.setattr(CapabilityGrantService, "declared_plan", _plan_with_create)
        monkeypatch.setattr(CapabilityGrantService, "sync_declared", _record_sync)
        app = _app(engine_registry=self.router())

        await bootstrap_capability_grants(app)

        assert list(calls) == ["sync"]

    async def test_catalog_error_propagates_unchanged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """同步阶段抛 `CatalogError` 原样上抛（已是拒启级错误，不再包装一次）。"""

        async def _raises(self: CapabilityGrantService) -> GrantSyncPlan:
            """只读比对抛目录错误。"""
            del self
            raise CatalogError("授权视图来源不可用（用例注入）")

        monkeypatch.setattr(CapabilityGrantService, "declared_plan", _raises)
        app = _app(engine_registry=self.router())

        with pytest.raises(CatalogError) as excinfo:
            await bootstrap_capability_grants(app)

        assert "授权视图来源不可用" in str(excinfo.value)

    async def test_warm_failure_rejects_startup(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """视图预热失败即拒启（首访不能依赖惰性加载兜底）。"""

        async def _empty_plan(self: CapabilityGrantService) -> GrantSyncPlan:
            """只读比对返回空计划（无差异）。"""
            del self
            return GrantSyncPlan(
                creates=ConcurrentStableFrozenList(),
                restores=ConcurrentStableFrozenList(),
                revokes=ConcurrentStableFrozenList(),
                warnings=ConcurrentStableFrozenList(),
            )

        async def _warm_fails(service_key: str) -> None:
            """预热恒失败。"""
            del service_key
            raise RuntimeError("预热不可用（用例注入）")

        monkeypatch.setattr(CapabilityGrantService, "declared_plan", _empty_plan)
        monkeypatch.setattr(module, "warm_capability_grant_views", _warm_fails)
        app = _app(engine_registry=self.router())

        with pytest.raises(CatalogError) as excinfo:
            await bootstrap_capability_grants(app)

        assert "预热失败" in str(excinfo.value)

    async def test_database_unavailable_rejects_startup(self) -> None:
        """库未就绪（SQLAlchemyError）即拒启，错误信息标注原因。"""
        app = _app(engine_registry=_UnavailableRegistry())

        with pytest.raises(CatalogError) as excinfo:
            await bootstrap_capability_grants(app)

        assert "库未就绪" in str(excinfo.value)

    async def test_unexpected_error_wrapped_as_catalog_error(self) -> None:
        """非库类异常包装成 `CatalogError`（启动链只认一种失败类型）。"""
        app = _app(engine_registry=_BrokenRegistry())

        with pytest.raises(CatalogError) as excinfo:
            await bootstrap_capability_grants(app)

        assert "RuntimeError" in str(excinfo.value)


class TestModuleSurface(_BootstrapCase):
    """模块出口。"""

    async def test_warm_helper_is_basement_single_implementation(self) -> None:
        """预热实现取自基座（产品侧不另写一份）。"""
        from bms_platform.domains.platform_registry.services import capability_grant_bootstrap as module

        assert module.warm_capability_grant_views is warm_capability_grant_views
