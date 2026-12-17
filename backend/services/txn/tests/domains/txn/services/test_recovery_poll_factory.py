"""恢复器工厂与会话开启：按配置构造、按 state 取依赖、按注册表幂等登记。

工厂只做「读配置 + 从 state 取已装配依赖」的组装，不承载业务逻辑；四类依赖缺省各有明确回落
（锁回落空实现、驱动回落不可用、指标回落不上报、会话开启器取引擎注册表）——回落语义错一处就会
变成「静默成功」或「装配期崩」。
"""

# 本文件直调工厂的私有取用助手（四类依赖的回落分支只在这里可达），故放开私有访问。
# pyright: reportPrivateUsage=false

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import FastAPI

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.core.exceptions import PluginError
from bms_core.core.plugin import PluginRegistry
from bms_core.lock.null import NullDistributedLock
from bms_txn.domains.txn.services.driver import BranchDriver, UnavailableBranchDriver
from bms_txn.domains.txn.services.ledger_cleanup import DEFAULT_RETENTION_DAYS
from bms_txn.domains.txn.services.recovery import DEFAULT_BATCH_LIMIT
from bms_txn.domains.txn.services.recovery_poll import (
    POLL_PROVIDER_NAME,
    PollTransactionRecovery,
    PollTransactionRecoveryFactory,
    _driver_of,
    _lock_of,
    _metrics_of,
    _session_opener,
    register_transaction_recovery,
)
from tests_support.service_cases import ServiceUnitCase
from tests_support.txn import RecordingBranchDriver, RecordingMetrics, ScriptedLock

pytestmark = pytest.mark.kiwi_id(3507)


class TestFactoryCreate(ServiceUnitCase):
    """按 `[transaction_manager]` 段构造。"""

    async def test_create_reads_section_values(self) -> None:
        """间隔 / 锁键 / TTL / 截止 / 保留期 / 扫描上限都取自配置段。"""
        settings = get_settings().model_copy(deep=True)
        section = settings.transaction_manager
        section.recovery_interval_seconds = 12.5
        section.leader_lock_key = "bms:global:lock:txn:test"
        section.leader_lock_ttl_seconds = 45
        section.deadline_seconds = 120.0
        section.ledger_retention_days = 7
        app = cast("FastAPI", SimpleNamespace(state=SimpleNamespace()))

        instance = PollTransactionRecoveryFactory(settings, app).create()

        assert isinstance(instance, PollTransactionRecovery)
        assert instance._interval_seconds == 12.5  # pyright: ignore[reportPrivateUsage]
        assert instance._leader_lock_key == "bms:global:lock:txn:test"  # pyright: ignore[reportPrivateUsage]
        assert instance._leader_lock_ttl == 45  # pyright: ignore[reportPrivateUsage]
        assert instance._deadline_seconds == 120.0  # pyright: ignore[reportPrivateUsage]
        assert instance._ledger_retention_days == 7  # pyright: ignore[reportPrivateUsage]
        assert instance._batch_limit == DEFAULT_BATCH_LIMIT  # pyright: ignore[reportPrivateUsage]
        assert instance._all_scopes is True  # pyright: ignore[reportPrivateUsage]

    async def test_factory_declares_plugin_identity(self) -> None:
        """工厂声明恢复器插件键与实现名（`transaction_recovery` × `poll`）。"""
        app = cast("FastAPI", SimpleNamespace(state=SimpleNamespace()))

        factory = PollTransactionRecoveryFactory(get_settings().model_copy(deep=True), app)

        assert factory.plugin_key == "transaction_recovery"
        assert factory.plugin_name == POLL_PROVIDER_NAME

    async def test_default_retention(self) -> None:
        """保留期缺省为 30 天（与配置段缺省同源）。"""
        assert DEFAULT_RETENTION_DAYS == 30


class TestDependencyFallbacks(ServiceUnitCase):
    """四类依赖的取用与回落。"""

    async def test_lock_falls_back_to_null(self) -> None:
        """未装配锁 ⇒ 空实现（单副本恒为 leader）。"""
        app = cast("FastAPI", SimpleNamespace(state=SimpleNamespace()))

        assert isinstance(_lock_of(app), NullDistributedLock)

    async def test_lock_returns_assembled_instance(self) -> None:
        """已装配锁原样返回（继续走真实实现）。"""
        lock = ScriptedLock()
        app = cast("FastAPI", SimpleNamespace(state=SimpleNamespace(distributed_lock=lock)))

        assert _lock_of(app) is lock

    async def test_driver_falls_back_to_unavailable(self) -> None:
        """未装配驱动 ⇒ 不可用实现（驱动即明确失败，不静默成功）。"""
        app = cast("FastAPI", SimpleNamespace(state=SimpleNamespace()))

        assert isinstance(_driver_of(app), UnavailableBranchDriver)

    async def test_driver_returns_assembled_instance(self) -> None:
        """已装配驱动原样返回。"""
        driver = RecordingBranchDriver()
        app = cast("FastAPI", SimpleNamespace(state=SimpleNamespace(branch_driver=driver)))

        assert _driver_of(app) is driver
        assert isinstance(_driver_of(app), BranchDriver)

    async def test_metrics_falls_back_to_none(self) -> None:
        """未装配指标 ⇒ 不上报（None）。"""
        app = cast("FastAPI", SimpleNamespace(state=SimpleNamespace()))

        assert _metrics_of(app) is None

    async def test_metrics_returns_assembled_instance(self) -> None:
        """已装配指标原样返回。"""
        metrics = RecordingMetrics()
        app = cast("FastAPI", SimpleNamespace(state=SimpleNamespace(metrics=metrics)))

        assert _metrics_of(app) is metrics


class TestSessionOpener(ServiceUnitCase):
    """会话开启器按引擎注册表新建平台库会话（局部组件：自建引擎注册表，不依赖全局装配）。"""

    def _local_app(self) -> FastAPI:
        """构造只带真实引擎注册表的最小应用对象（连生产同构 txn 平台库）。"""
        from bms_core.core.config import get_settings
        from bms_core.db.engine import EngineFactory
        from bms_core.db.registry import EngineRegistry
        from bms_core.lock.null import NullDistributedLock
        from bms_core.metrics.null import NullMetrics
        from tests_support.system_init import database_url

        settings = get_settings().model_copy(deep=True)
        platform = settings.database.platform.model_copy(update={"url": database_url("platform", "txn")})
        database = settings.database.model_copy(update={"platform": platform})
        settings = settings.model_copy(
            update={"database": database, "app": settings.app.model_copy(update={"service": "txn"})}
        )
        factory = EngineFactory(settings)
        registry = EngineRegistry(factory, lock=NullDistributedLock(), metrics=NullMetrics())
        return cast("FastAPI", SimpleNamespace(state=SimpleNamespace(engine_registry=registry)))

    async def test_opener_opens_session(self) -> None:
        """开启器产出可用会话（每轮新建，不与用例会话共用事务）。"""
        opened = _session_opener(self._local_app())

        async with opened() as session:
            assert session is not None
            result = await session.execute(__import__("sqlalchemy").text("select 1"))
            assert result.scalar_one() == 1

    async def test_opener_pins_platform_db_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """开启器显式给平台库键（后台任务无租户上下文，缺省会落到演示租户库）。"""
        from contextlib import asynccontextmanager

        from bms_txn.domains.txn.services import recovery_poll

        keys: ConcurrentStableList[str | None] = ConcurrentStableList()

        @asynccontextmanager
        async def _recorder(registry: object, *, db_key: str | None = None, **_: object):
            del registry
            keys.append(db_key)
            yield SimpleNamespace()

        monkeypatch.setattr(recovery_poll, "session_scope", _recorder)
        app = cast("FastAPI", SimpleNamespace(state=SimpleNamespace(engine_registry=object())))
        opened = _session_opener(app)

        async with opened() as session:
            assert session is not None

        assert list(keys) == ["platform"]


class TestPluginRegistration(ServiceUnitCase):
    """恢复器工厂登记（按注册表实例幂等）。"""

    async def test_register_succeeds_on_writable_registry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """可写注册表 ⇒ 登记成功（返回真）。"""
        from bms_txn.domains.txn.services import recovery_poll

        registry = PluginRegistry()
        monkeypatch.setattr(recovery_poll, "default_plugin_registry", lambda: registry)
        monkeypatch.setattr(recovery_poll, "_REGISTERED_REGISTRIES", _empty())
        monkeypatch.setattr(recovery_poll, "register_plugin", _register_into(registry))

        settings = get_settings().model_copy(deep=True)
        assert register_transaction_recovery(settings, cast("FastAPI", SimpleNamespace())) is True
        assert len(registry._explicit) == 1  # pyright: ignore[reportPrivateUsage]

    async def test_register_is_idempotent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """同一注册表再次登记 ⇒ 直接返回真、不重复写显式登记。"""
        from bms_txn.domains.txn.services import recovery_poll

        registry = PluginRegistry()
        monkeypatch.setattr(recovery_poll, "default_plugin_registry", lambda: registry)
        monkeypatch.setattr(recovery_poll, "_REGISTERED_REGISTRIES", _empty())
        monkeypatch.setattr(recovery_poll, "register_plugin", _register_into(registry))
        settings = get_settings().model_copy(deep=True)

        assert register_transaction_recovery(settings, cast("FastAPI", SimpleNamespace())) is True
        assert register_transaction_recovery(settings, cast("FastAPI", SimpleNamespace())) is True
        assert len(registry._explicit) == 1  # pyright: ignore[reportPrivateUsage]

    async def test_register_reports_frozen_registry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """注册表已冻结 ⇒ 返回假并告警（调用方据此不下发 `poll`）。"""
        from bms_txn.domains.txn.services import recovery_poll

        def _frozen(*_args: object) -> None:
            """模拟「注册表已构建」的拒绝。

            Args:
                *_args: 登记参数（忽略）。

            Raises:
                PluginError: 恒定抛出（真实实现同口径）。
            """
            raise PluginError("插件注册表已构建，运行期只读，禁止再登记")

        monkeypatch.setattr(recovery_poll, "default_plugin_registry", lambda: PluginRegistry())
        monkeypatch.setattr(recovery_poll, "_REGISTERED_REGISTRIES", _empty())
        monkeypatch.setattr(recovery_poll, "register_plugin", _frozen)

        result = register_transaction_recovery(get_settings().model_copy(deep=True), cast("FastAPI", SimpleNamespace()))

        assert result is False


def _empty() -> object:
    """构造空的「已登记注册表」清单。

    Returns:
        object: 空插入序列表。
    """
    from bms_core.core.concurrent import ConcurrentStableList

    return ConcurrentStableList()


def _register_into(registry: PluginRegistry) -> object:
    """构造可登记的登记函数（写入给定注册表）。

    Args:
        registry: 目标注册表。

    Returns:
        object: 三参登记函数。
    """

    def _register(plugin_key: str, plugin_name: str, impl: object) -> None:
        """登记实现。

        Args:
            plugin_key: 能力域键。
            plugin_name: 实现名。
            impl: 实现类或零参工厂。
        """
        registry.register(plugin_key, plugin_name, impl)  # pyright: ignore[reportArgumentType]

    return _register
