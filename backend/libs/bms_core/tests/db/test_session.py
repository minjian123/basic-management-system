"""db 会话入口与租户源装配（Kiwi 2614）：读写选引擎、降级守卫、会话作用域、租户源选源。

为什么请求对象自己拼：这层的输入就是「一个请求」（租户上下文 / 只读标记 / 应用槽位），
用装配态的引擎注册表与会话工厂、配一个最小 ASGI scope，就能把「选哪个库、走主还是副本、
降级时写不被放行」逐条跑出来，而不必为每种组合各造一个服务应用。槽位仍取装配态实例，
不写任何 `app.state`。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError
from bms_core.db import tenant_source as tenant_source_module
from bms_core.db.tenant_source import (
    DEFAULT_TENANT_SOURCE,
    TENANT_SERVICE_KEY,
    build_tenant_lookup,
    register_tenant_lookup,
    registered_tenant_sources,
)
from bms_core.testing.case import FlowCase

pytestmark = pytest.mark.kiwi_id(2614)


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
