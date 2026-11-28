"""db 会话入口与租户源装配（Kiwi 2614）：读写选引擎、降级守卫、会话作用域、租户源选源。

为什么请求对象自己拼：这层的输入就是「一个请求」（租户上下文 / 只读标记 / 应用槽位），
用装配态的引擎注册表与会话工厂、配一个最小 ASGI scope，就能把「选哪个库、走主还是副本、
降级时写不被放行」逐条跑出来，而不必为每种组合各造一个服务应用。槽位仍取装配态实例，
不写任何 `app.state`。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError, DatabaseUnavailableError
from bms_core.db import tenant_source as tenant_source_module
from bms_core.db.gate import LazyGatedSession, ReadOperationGatedSession
from bms_core.db.keys import ARCHIVE_DB_KEY, PLATFORM_DB_KEY
from bms_core.db.session import (
    SessionFactory,
    get_archive_read_db,
    get_archive_write_db,
    get_db,
    get_platform_read_db,
    get_platform_uow,
    get_platform_write_db,
    get_read_db,
    get_uow,
    get_write_db,
    session_scope,
)
from bms_core.db.tenant import TenantContext
from bms_core.db.tenant_source import (
    DEFAULT_TENANT_SOURCE,
    TENANT_SERVICE_KEY,
    build_tenant_lookup,
    register_tenant_lookup,
    registered_tenant_sources,
)
from bms_core.testing.case import FlowCase

pytestmark = pytest.mark.kiwi_id(2614)


class _StubHealth:
    """主库健康替身：可指定降级态与探测结果。"""

    def __init__(self, *, degraded: bool = False, probe_ok: bool = True) -> None:
        """初始化。

        Args:
            degraded: 初始是否降级。
            probe_ok: 探测结果。
        """
        self.degraded = degraded
        self.probe_ok = probe_ok
        self.probed: ConcurrentStableList[str] = ConcurrentStableList()

    def is_degraded(self, db_key: str) -> bool:
        """是否降级。

        Args:
            db_key: 数据源键。

        Returns:
            bool: 降级态。
        """
        del db_key
        return self.degraded

    async def probe(self, db_key: str) -> bool:
        """探测主库。

        Args:
            db_key: 数据源键。

        Returns:
            bool: 探测结果。
        """
        self.probed.append(db_key)
        return self.probe_ok


class TestSessionEntry(FlowCase):
    """请求级会话：库键解析、读写角色、降级守卫、四类显式依赖。"""

    def _platform_app(self) -> Any:
        """取装配态平台应用（槽位来源）。

        Returns:
            Any: 平台应用。
        """
        return self.system.app("platform")

    async def _engine(self, db_key: str) -> Any:
        """取装配态注册表里该库的引擎（断言会话绑定的就是它）。

        按引擎实例比较而不是按连接串字面量：两档（SQLite / PostgreSQL）引擎不同，
        断言必须与档位无关。

        Args:
            db_key: 数据源键。

        Returns:
            Any: 引擎实例。
        """
        return await self._platform_app().state.engine_registry.get(db_key)

    def _request(
        self,
        *,
        tenant: object | None = None,
        health: _StubHealth | None = None,
        session_factory: SessionFactory | None = None,
    ) -> Request:
        """拼一个最小请求（应用槽位取装配态实例）。

        Args:
            tenant: `request.scope["state"]["tenant"]` 的取值（租户上下文）。
            health: 主库健康替身；None 表示不提供该槽位。
            session_factory: 会话工厂；None 表示不提供该槽位（走缺省工厂）。

        Returns:
            Request: Starlette 请求对象。
        """
        platform = self._platform_app()
        state: Any = SimpleNamespace(
            engine_registry=platform.state.engine_registry,
            session_factory=session_factory,
            primary_health=health,
        )
        app = SimpleNamespace(state=state)
        scope: ConcurrentStableDict[str, Any] = ConcurrentStableDict(
            {
                "type": "http",
                "app": app,
                "state": {},
                "headers": [],
                "method": "GET",
                "path": "/",
                "query_string": b"",
                "scheme": "http",
                "server": ("test", 80),
                "client": ("test", 1),
            }
        )
        request = Request(cast("Any", scope))
        if tenant is not None:
            request.scope["state"]["tenant"] = tenant
        return request

    async def test_session_factory_builds_maker(self) -> None:
        """会话工厂产出 `async_sessionmaker`（提交后不过期，读回同实例）。"""
        engine = await self._platform_app().state.engine_registry.get(PLATFORM_DB_KEY)
        maker = SessionFactory().create(engine)
        assert isinstance(maker, async_sessionmaker)
        assert maker.kw["expire_on_commit"] is False

    async def test_read_only_session_uses_operation_gate(self) -> None:
        """只读会话按操作取读门（每次读短会话，读完即放）。"""
        request = self._request()
        sessions: ConcurrentStableList[Any] = ConcurrentStableList()
        async for session in get_read_db(request):
            sessions.append(session)
        assert len(sessions) == 1
        assert isinstance(sessions[0], ReadOperationGatedSession)

    async def test_write_session_uses_lazy_gate(self) -> None:
        """写会话按操作取写门（`LazyGatedSession`）。"""
        request = self._request()
        sessions: ConcurrentStableList[Any] = ConcurrentStableList()
        async for session in get_write_db(request):
            sessions.append(session)
        assert len(sessions) == 1
        assert isinstance(sessions[0], LazyGatedSession)

    async def test_tenant_context_selects_tenant_engine(self) -> None:
        """请求带租户上下文时按租户库键选引擎（不再读平台库）。"""
        request = self._request(tenant=TenantContext(code="demo", db_key="tenant_demo", name="演示租户"))
        async for session in get_db(request):
            assert isinstance(session, LazyGatedSession)
            assert cast("Any", session).bind is await self._engine("tenant_demo")

    async def test_platform_and_archive_forcing(self) -> None:
        """显式依赖强制库：平台只读 / 平台写 / 归档只读 / 归档写。"""
        request = self._request()
        platform_engine = await self._engine(PLATFORM_DB_KEY)
        async for session in get_platform_read_db(request):
            assert isinstance(session, ReadOperationGatedSession)
            assert cast("Any", session).bind is platform_engine
        async for session in get_platform_write_db(request):
            assert isinstance(session, LazyGatedSession)
            assert cast("Any", session).bind is platform_engine
        async for session in get_archive_read_db(request):
            assert isinstance(session, ReadOperationGatedSession)
        async for session in get_archive_write_db(request):
            assert isinstance(session, LazyGatedSession)

    async def test_custom_session_factory_is_used(self) -> None:
        """应用槽位给了会话工厂时用它（不另建缺省工厂）。"""
        maker_calls: ConcurrentStableList[object] = ConcurrentStableList()

        class _SpyFactory(SessionFactory):
            """记录被调用的会话工厂。"""

            def create(self, options: Any) -> async_sessionmaker[AsyncSession]:
                """记录引擎并产出会话工厂。

                Args:
                    options: 异步引擎。

                Returns:
                    async_sessionmaker[AsyncSession]: 会话工厂。
                """
                maker_calls.append(options)
                return super().create(options)

        request = self._request(session_factory=_SpyFactory())
        async for _session in get_read_db(request):
            pass
        assert len(maker_calls) == 1

    async def test_degraded_write_is_rejected(self) -> None:
        """降级态且探测失败 → 写被拒（只读降级语义）。"""
        health = _StubHealth(degraded=True, probe_ok=False)
        request = self._request(health=health)
        with pytest.raises(DatabaseUnavailableError, match="只读降级模式"):
            async for _session in get_write_db(request):
                pass
        assert health.probed == [PLATFORM_DB_KEY]

    async def test_degraded_read_is_allowed(self) -> None:
        """只读路径不做降级探测（降级期读照常，副本优先）。"""
        health = _StubHealth(degraded=True, probe_ok=False)
        request = self._request(health=health)
        async for session in get_read_db(request):
            assert isinstance(session, ReadOperationGatedSession)
        assert health.probed == []

    async def test_probe_success_allows_write(self) -> None:
        """降级态但探测成功 → 写放行（主库已恢复）。"""
        health = _StubHealth(degraded=True, probe_ok=True)
        request = self._request(health=health)
        async for session in get_write_db(request):
            assert isinstance(session, LazyGatedSession)
        assert health.probed == [PLATFORM_DB_KEY]

    async def test_unit_of_work_dependencies(self) -> None:
        """两个工作单元依赖把会话包成 `DbUnitOfWork`（平台库版本同口径）。"""
        session = cast("Any", SimpleNamespace())
        assert (await get_uow(session)).session is session
        assert (await get_platform_uow(session)).session is session

    async def test_session_scope_roles_and_tenant_default(self) -> None:
        """作用域：显式库键 / 缺省取当前租户；只读走读门、写走写门。"""
        registry = self._platform_app().state.engine_registry
        async with session_scope(registry, db_key=PLATFORM_DB_KEY) as session:
            assert isinstance(session, LazyGatedSession)
        async with session_scope(registry, db_key=PLATFORM_DB_KEY, read_only=True) as session:
            assert isinstance(session, ReadOperationGatedSession)
        async with session_scope(registry) as session:
            assert isinstance(session, LazyGatedSession)
            assert cast("Any", session).bind is await self._engine("tenant_demo")

    async def test_session_scope_accepts_explicit_factory(self) -> None:
        """显式传入会话工厂时不再新建缺省工厂。"""
        registry = self._platform_app().state.engine_registry
        makers: ConcurrentStableList[object] = ConcurrentStableList()

        class _SpyFactory(SessionFactory):
            """记录被调用的会话工厂。"""

            def create(self, options: Any) -> async_sessionmaker[AsyncSession]:
                """记录引擎并产出会话工厂。

                Args:
                    options: 异步引擎。

                Returns:
                    async_sessionmaker[AsyncSession]: 会话工厂。
                """
                makers.append(options)
                return super().create(options)

        async with session_scope(registry, db_key=ARCHIVE_DB_KEY, factory=_SpyFactory()):
            pass
        assert len(makers) == 1


class TestTenantSourceRegistry(FlowCase):
    """租户源装配点：登记、列举、按名构造（空名自动选源）。"""

    async def setup_layer(self) -> None:
        """保存已登记租户源（用例会改它，收尾还原）。"""
        await super().setup_layer()
        self._saved_sources = ConcurrentStableDict(tenant_source_module._LOOKUP_FACTORIES)

    async def cleanup_layer(self) -> None:
        """还原已登记租户源。"""
        tenant_source_module._LOOKUP_FACTORIES.clear()
        for name, factory in self._saved_sources.items():
            tenant_source_module._LOOKUP_FACTORIES.set(name, factory)
        await super().cleanup_layer()

    def _factory(self, calls: ConcurrentStableList[Any], marker: str) -> Callable[..., Any]:
        """构造记录型租户源工厂。

        Args:
            calls: 调用记录容器。
            marker: 返回值标记。

        Returns:
            Callable[..., Any]: 工厂函数。
        """

        def _build(**kwargs: Any) -> Any:
            """记录装配参数并返回标记对象。

            Args:
                **kwargs: 装配参数。

            Returns:
                Any: 标记对象。
            """
            calls.append(dict(kwargs))
            return marker

        return _build

    def _build_kwargs(self, service: str) -> ConcurrentStableDict[str, Any]:
        """构造按名装配的公共参数。

        Args:
            service: `[app].service` 取值（影响空名自动选源）。

        Returns:
            ConcurrentStableDict[str, Any]: 关键字参数。
        """
        cfg = Settings()
        cfg.app.service = service
        return ConcurrentStableDict(
            {
                "settings": cfg,
                "registry": self.system.app("platform").state.engine_registry,
                "cache": None,
                "session_factory": None,
            }
        )

    async def test_register_and_list_sources(self) -> None:
        """登记保序、同名覆盖；空实现名即拒。"""
        tenant_source_module._LOOKUP_FACTORIES.clear()
        register_tenant_lookup("alpha", self._factory(ConcurrentStableList(), "a"))
        register_tenant_lookup("beta", self._factory(ConcurrentStableList(), "b"))
        assert registered_tenant_sources() == ["alpha", "beta"]
        register_tenant_lookup("alpha", self._factory(ConcurrentStableList(), "a2"))
        assert registered_tenant_sources() == ["alpha", "beta"]
        with pytest.raises(ConfigError, match="租户源实现名不得为空"):
            register_tenant_lookup("", self._factory(ConcurrentStableList(), "x"))

    async def test_build_by_name_passes_assembly_inputs(self) -> None:
        """按名构造成员参数原样透传（配置 / 注册表 / 缓存 / 会话工厂）。"""
        calls: ConcurrentStableList[Any] = ConcurrentStableList()
        tenant_source_module._LOOKUP_FACTORIES.clear()
        register_tenant_lookup("alpha", self._factory(calls, "alpha-lookup"))
        built = build_tenant_lookup("alpha", **self._build_kwargs("platform"))
        assert built == "alpha-lookup"
        assert set(calls[0]) == {"settings", "registry", "cache", "session_factory"}

    async def test_empty_name_picks_by_service_identity(self) -> None:
        """空名自动选源：租户服务用 `local`，其它服务用 `remote`。"""
        calls: ConcurrentStableList[Any] = ConcurrentStableList()
        tenant_source_module._LOOKUP_FACTORIES.clear()
        register_tenant_lookup("local", self._factory(calls, "local-lookup"))
        register_tenant_lookup(DEFAULT_TENANT_SOURCE, self._factory(calls, "remote-lookup"))
        assert build_tenant_lookup("", **self._build_kwargs(TENANT_SERVICE_KEY)) == "local-lookup"
        assert build_tenant_lookup("", **self._build_kwargs("platform")) == "remote-lookup"

    async def test_unknown_name_fails_fast(self) -> None:
        """未登记的实现名快速失败，错误信息列出已登记项。"""
        tenant_source_module._LOOKUP_FACTORIES.clear()
        register_tenant_lookup("alpha", self._factory(ConcurrentStableList(), "a"))
        with pytest.raises(ConfigError, match="租户源实现未登记"):
            build_tenant_lookup("nope", **self._build_kwargs("platform"))
        tenant_source_module._LOOKUP_FACTORIES.clear()
        with pytest.raises(ConfigError, match="已登记 （无）"):
            build_tenant_lookup("nope", **self._build_kwargs("platform"))
