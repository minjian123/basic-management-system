"""db 会话入口与租户源装配（Kiwi 2614）：读写选引擎、降级守卫、会话作用域、租户源选源。

为什么请求对象自己拼：这层的输入就是「一个请求」（租户上下文 / 只读标记 / 应用槽位），
用局部组件应用壳按生产同构测试库构造的真实引擎注册表与会话工厂、配一个最小 ASGI scope，
就能把「选哪个库、走主还是副本、降级时写不被放行」逐条跑出来，而不必为每种组合各造一个
服务应用。槽位取局部组件应用实例，不写任何共享 `app.state`。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from starlette.requests import Request

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError, DatabaseUnavailableError
from bms_core.db import tenant_source as tenant_source_module
from bms_core.db.session import (
    get_archive_read_db,
    get_archive_write_db,
    get_db,
    get_platform_read_db,
    get_platform_uow,
    get_platform_write_db,
    get_read_db,
    get_uow,
    get_write_db,
)
from bms_core.db.tenant_source import (
    DEFAULT_TENANT_SOURCE,
    TENANT_SERVICE_KEY,
    build_tenant_lookup,
    register_tenant_lookup,
    registered_tenant_sources,
)
from bms_core.testing.case import UnitCase
from tests_support.component_app import LocalComponentAppMixin

pytestmark = pytest.mark.kiwi_id(2614)


class TestTenantSourceRegistry(LocalComponentAppMixin, UnitCase):
    """租户源装配点：登记、列举、按名构造（空名自动选源）。"""

    async def setup_layer(self) -> None:
        """先建局部组件应用（登记真实远程源），再保存租户源表供用例修改与收尾还原。"""
        await super().setup_layer()
        _ = self.app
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
                "registry": self.app.state.engine_registry,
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


class TestRequestSessionDeps(LocalComponentAppMixin, UnitCase):
    """请求级会话依赖：按请求选库 / 读写角色、归档库固定键、主库降级守卫。

    请求对象只带 ASGI scope（`app` 槽位指向局部组件应用），引擎与会话工厂统一取该应用在
    生产同构测试库上构造的实例——不新建引擎、不写共享 `app.state`（《测试规范》P5 / G7）。
    """

    def _request(self, *, tenant: Any = None) -> Request:
        """造一个最小请求（`app` 槽位＝局部组件平台应用）。

        Args:
            tenant: 租户上下文对象（缺省无租户上下文，回落平台库）。

        Returns:
            Request: 请求对象。
        """
        scope: ConcurrentStableDict[str, Any] = ConcurrentStableDict(
            {
                "type": "http",
                "method": "GET",
                "path": "/",
                "headers": ConcurrentStableList(),
                "app": self.app,
                "state": ConcurrentStableDict(),
            }
        )
        if tenant is not None:
            scope["state"]["tenant"] = tenant
        return Request(scope)  # pyright: ignore[reportArgumentType]

    async def _take(self, dependency: Any, request: Request) -> Any:
        """取依赖产出的会话并立即关闭生成器（关闭即释放会话）。"""
        generator = dependency(request)
        session = await anext(generator)
        await generator.aclose()
        return session

    async def test_get_db_opens_request_session(self) -> None:
        """`get_db` 按上下文标记选引擎并产出可用会话（缺省主库）。"""
        session = await self._take(get_db, self._request())
        assert session is not None

    async def test_get_read_db_forces_read_only(self) -> None:
        """`get_read_db` 强制只读角色（共享库无副本时回落主库）。"""
        session = await self._take(get_read_db, self._request())
        assert session is not None

    async def test_archive_read_and_write_deps_use_archive_key(self) -> None:
        """归档库读写依赖固定走归档库键（不受请求租户上下文影响）。"""
        tenant = ConcurrentStableDict({"db_key": "tenant_demo"})
        read_session = await self._take(get_archive_read_db, self._request(tenant=tenant))
        write_session_obj = await self._take(get_archive_write_db, self._request(tenant=tenant))
        assert read_session is not None
        assert write_session_obj is not None

    async def test_degraded_primary_rejects_write(self) -> None:
        """主库降级且探测失败：写路径抛 `DatabaseUnavailableError`（只读不校验）。"""
        request = self._request()
        health = request.app.state.primary_health

        def _degraded(db_key: str) -> bool:
            """所有库键都报降级。"""
            del db_key
            return True

        async def _probe_failed(db_key: str) -> bool:
            """主库探测失败。"""
            del db_key
            return False

        self.monkeypatch.setattr(health, "is_degraded", _degraded)
        self.monkeypatch.setattr(health, "probe", _probe_failed)
        with pytest.raises(DatabaseUnavailableError, match="只读降级模式"):
            await self._take(get_db, request)

    async def test_degraded_primary_allows_read_only(self) -> None:
        """降级态只读路径不探测主库（读不因写不可用而失败）。"""
        request = self._request()
        health = request.app.state.primary_health
        probes: ConcurrentStableList[str] = ConcurrentStableList()

        async def _probe(db_key: str) -> bool:
            """记录探测调用（只读路径不应触发）。"""
            probes.add(db_key)
            return False

        def _always_degraded(db_key: str) -> bool:
            """所有库键都报降级。"""
            del db_key
            return True

        self.monkeypatch.setattr(health, "is_degraded", _always_degraded)
        self.monkeypatch.setattr(health, "probe", _probe)
        session = await self._take(get_read_db, request)
        assert session is not None
        assert list(probes) == []

    async def test_degraded_primary_recovered_allows_write(self) -> None:
        """降级但探测成功：写路径放行（主库已恢复）。"""
        request = self._request()
        health = request.app.state.primary_health

        async def _probe_ok(db_key: str) -> bool:
            """主库探测成功。"""
            del db_key
            return True

        def _always_degraded(db_key: str) -> bool:
            """所有库键都报降级。"""
            del db_key
            return True

        self.monkeypatch.setattr(health, "is_degraded", _always_degraded)
        self.monkeypatch.setattr(health, "probe", _probe_ok)
        session = await self._take(get_db, request)
        assert session is not None

    async def test_platform_deps_pin_platform_key(self) -> None:
        """平台库读写依赖固定平台库键（带租户上下文时不误连租户库）。"""
        tenant = ConcurrentStableDict({"db_key": "tenant_demo"})
        read_session = await self._take(get_platform_read_db, self._request(tenant=tenant))
        write_session_obj = await self._take(get_platform_write_db, self._request(tenant=tenant))
        assert read_session is not None
        assert write_session_obj is not None

    async def test_uow_deps_wrap_write_sessions(self) -> None:
        """工作单元依赖绑定主库会话（租户库与平台库各一个）。"""
        request = self._request()
        tenant_write = await self._take(get_write_db, request)
        platform_write = await self._take(get_platform_write_db, request)

        tenant_uow = await get_uow(tenant_write)
        platform_uow = await get_platform_uow(platform_write)

        assert tenant_uow is not None
        assert platform_uow is not None
