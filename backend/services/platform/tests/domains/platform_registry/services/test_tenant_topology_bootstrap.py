"""租户拓扑启动装配（Kiwi 3355）：只读装载、写路径收敛、并发冲突重试与库不可用拒启。

为什么用「轻量 app + 真引擎路由 + 配置副本」：钩子只读 `app.state` 的四项（配置 / 审计插件解析 /
引擎注册表 / 会话工厂）与 `app.state.resources`；P5 不允许改装配态 `app.state`，故自带一个只带这些
字段的轻量对象，引擎仍是共享测试库真引擎（路由适配器只做「库键 → 既有引擎」查表）。

默认拓扑是全局单行：写路径以 `default_status` 方法替换驱动（返回「无版本」），`ensure_default` 内部
按现有库收敛为只读，**不会写 `tenant_id=0` 任何行**。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.exc import SQLAlchemyError

from bms_core.collaboration.topology import (
    DEFAULT_TOPOLOGY_TENANT,
    TenantTopologyResolver,
    resolve_topology,
    topology_snapshot,
)
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings, get_settings
from bms_core.core.exceptions import CatalogError, ConflictError
from bms_core.core.resources import ResourceManager
from bms_core.db.session import SessionFactory
from bms_core.models.platform.tenant_topology import SysTenantTopology
from bms_core.services.module_registry import domain_service_view
from bms_platform.domains.platform_registry.repositories.tenant_topology import TenantTopologyRepository
from bms_platform.domains.platform_registry.services.tenant_topology import TenantTopologyService
from bms_platform.domains.platform_registry.services.tenant_topology_bootstrap import bootstrap_tenant_topologies
from tests_support.cases import PlatformDbCase
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.platform_registry import preserved_topology_state
from tests_support.shared_access import shared_engine, shared_platform_url

pytestmark = pytest.mark.kiwi_id(3355)


class _UnavailableRegistry:
    """取引擎即抛 `SQLAlchemyError` 的查表视图（构造「库未就绪」分支）。"""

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
            SQLAlchemyError: 恒失败。
        """
        del db_key, read_only
        raise SQLAlchemyError("库未就绪（用例注入）")


class _BrokenRegistry:
    """取引擎即抛普通异常的查表视图（构造包装分支）。"""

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
    """取配置副本（审计降为占位，避开请求级暂存）。

    Args:
        service: 服务标识。

    Returns:
        Settings: 配置副本。
    """
    copied = get_settings().model_copy(deep=True)
    copied.app.service = service
    copied.audit.provider = "null"
    return copied


def _app(*, engine_registry: object, settings: Settings | None = None) -> Any:
    """构造只带钩子所读字段的轻量 app。

    Args:
        engine_registry: 引擎注册表。
        settings: 配置副本。

    Returns:
        Any: 具备 `state` 的轻量对象。
    """
    return SimpleNamespace(
        state=SimpleNamespace(
            settings=settings if settings is not None else _settings_copy(),
            engine_registry=engine_registry,
            session_factory=SessionFactory(),
            resources=ResourceManager(),
        )
    )


async def _db_max_version(session: Any) -> int:
    """直接读库内默认拓扑的最大版本（绕开被替换的仓库方法）。

    Args:
        session: 平台库会话。

    Returns:
        int: 最大拓扑版本；无行返回 0。
    """
    from sqlalchemy import func, select

    statement = select(func.max(SysTenantTopology.topology_version)).where(
        SysTenantTopology.mid == DEFAULT_TOPOLOGY_TENANT
    )
    return int((await session.execute(statement)).scalar_one() or 0)


class _BootstrapCase(PlatformDbCase):
    """共享库真引擎与拓扑全局保存-恢复。"""

    async def setup_layer(self) -> None:
        """前置：开共享库真引擎并保存拓扑全局基线。"""
        await super().setup_layer()
        self._engine = shared_engine(shared_platform_url())
        self._state = preserved_topology_state()
        self._state.__enter__()

    async def cleanup_layer(self) -> None:
        """后置：恢复拓扑全局并释放引擎。"""
        self._state.__exit__(None, None, None)
        await self._engine.dispose()
        await super().cleanup_layer()

    def router(self) -> ExistingEngineRouter:
        """库键 → 共享库真引擎的路由。

        Returns:
            ExistingEngineRouter: 路由适配器。
        """
        return ExistingEngineRouter(self._engine)


class TestReadOnlyPath(_BootstrapCase):
    """已覆盖全部登记域：只读装载 + 登记解析器。"""

    async def test_read_path_registers_snapshots_and_resolver(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """不写库：装载快照、替换解析实现并登记资源释放器。

        `default_status` 以状态方法替换返回「已自举且无缺失」：并行档里别的用例可能临时把自造业务域
        投影进进程内域视图，真读会判缺域并去补版本——那是对全局单行的写入，测试绝不真做。
        """

        async def _covered(self: TenantTopologyService) -> tuple[int, ConcurrentStableList[str]]:
            """状态方法替换：谎报「已覆盖全部域」。"""
            del self
            return 1, ConcurrentStableList()

        monkeypatch.setattr(TenantTopologyService, "default_status", _covered)
        app = _app(engine_registry=self.router())

        result = await bootstrap_tenant_topologies(app)

        assert result is None
        snapshot = topology_snapshot(DEFAULT_TOPOLOGY_TENANT)
        assert snapshot is not None
        assert snapshot.version >= 1
        assert isinstance(resolve_topology(), TenantTopologyResolver)
        assert app.state.resources is not None

    async def test_catalog_error_propagates_unchanged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """装载阶段抛 `CatalogError` 原样上抛（已是拒启级错误，不再包装）。"""

        async def _raises(self: TenantTopologyService) -> tuple[int, ConcurrentStableList[str]]:
            """状态探测抛目录错误。"""
            del self
            raise CatalogError("业务域登记为空（用例注入）")

        monkeypatch.setattr(TenantTopologyService, "default_status", _raises)
        app = _app(engine_registry=self.router())

        with pytest.raises(CatalogError) as excinfo:
            await bootstrap_tenant_topologies(app)

        assert "业务域登记为空" in str(excinfo.value)

    async def test_database_unavailable_rejects(self) -> None:
        """库未就绪即拒启（不带病启动）。"""
        app = _app(engine_registry=_UnavailableRegistry())

        with pytest.raises(CatalogError) as excinfo:
            await bootstrap_tenant_topologies(app)

        assert "库未就绪" in str(excinfo.value)

    async def test_unexpected_error_wrapped(self) -> None:
        """非库类异常包装成 `CatalogError`。"""
        app = _app(engine_registry=_BrokenRegistry())

        with pytest.raises(CatalogError) as excinfo:
            await bootstrap_tenant_topologies(app)

        assert "RuntimeError" in str(excinfo.value)


class TestWritePath(_BootstrapCase):
    """写路径（探测为「无版本」时进入自举段）。"""

    async def test_write_path_converges_without_writing_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """探测返回「无版本」→ 进写事务段；内部按现有库收敛为只读，默认拓扑不被改写。

        为什么连仓库方法一起替换：并行档里别的用例可能临时把自造业务域投影进进程内域视图，
        真读会判「默认拓扑缺域」并尝试补版本——那是对全局单行的写入，测试绝不真做。
        """
        registered = ConcurrentStableList(domain_service_view().keys())

        async def _no_version(self: TenantTopologyService) -> tuple[int, ConcurrentStableList[str]]:
            """状态方法替换：谎报未自举，驱动进入写段。"""
            del self
            return 0, ConcurrentStableList()

        async def _version(self: TenantTopologyRepository, tenant_id: int) -> int:
            """仓库替身：默认拓扑当前版本 9。"""
            del self, tenant_id
            return 9

        async def _current(self: TenantTopologyRepository, tenant_id: int) -> ConcurrentStableList[SysTenantTopology]:
            """仓库替身：默认拓扑已覆盖全部已登记域。"""
            del self
            return ConcurrentStableList(
                SysTenantTopology(
                    mid=tenant_id,
                    domain_key=domain,
                    unit_key="unit-a",
                    topology_version=9,
                    status="enabled",
                    note=None,
                )
                for domain in registered
            )

        before_max = await _db_max_version(self.session)
        monkeypatch.setattr(TenantTopologyService, "default_status", _no_version)
        monkeypatch.setattr(TenantTopologyRepository, "current_version", _version)
        monkeypatch.setattr(TenantTopologyRepository, "list_current", _current)
        app = _app(engine_registry=self.router())

        result = await bootstrap_tenant_topologies(app)

        assert result is None
        assert await _db_max_version(self.session) == before_max, "默认拓扑不应被写入新版本"
        assert isinstance(resolve_topology(), TenantTopologyResolver)
        assert topology_snapshot(DEFAULT_TOPOLOGY_TENANT) is not None

    async def test_conflict_converges_on_retry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """并发冲突（`ConflictError`）后换新事务重跑一次即收敛。"""
        attempts: ConcurrentStableList[int] = ConcurrentStableList()

        async def _no_version(self: TenantTopologyService) -> tuple[int, ConcurrentStableList[str]]:
            """状态方法替换：驱动进入写段。"""
            del self
            return 0, ConcurrentStableList()

        async def _flaky(self: TenantTopologyService, *, actor: int | None = None) -> int:
            """首次抛冲突、再次返回版本（模拟并发自举）。"""
            del self, actor
            attempts.add(1)
            if len(attempts) == 1:
                raise ConflictError("拓扑版本须递增（用例注入）")
            return 1

        monkeypatch.setattr(TenantTopologyService, "default_status", _no_version)
        monkeypatch.setattr(TenantTopologyService, "ensure_default", _flaky)
        app = _app(engine_registry=self.router())

        result = await bootstrap_tenant_topologies(app)

        assert result is None
        assert len(list(attempts)) == 2
