"""查询提供者与注册表契约（Kiwi 2731）：只读数据源约束 + 聚合查询模板。

为什么钉住：报表数据集与字典高级查询都经这里取数，端口必须钉住「只读」这件事——提供者只能
`query`，没有写方法；注册表的 `query(key, params)` 是模板方法（解析 → 委托），未命中必须抛
`NotFoundError`（10002 / 404）而不是返回空结果，否则前端会把「提供者配错了」误当成「查询没数据」。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import NotFoundError
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION, NULL_PLUGIN_NAME
from bms_core.query.base import (
    BaseQueryProvider,
    BaseQueryProviderRegistry,
    QueryResult,
    get_query_provider_registry,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2731)


class _EchoProvider(BaseQueryProvider):
    """回显参数的查询提供者（契约用例用）。"""

    @property
    def key(self) -> str:
        """提供者标识。

        Returns:
            str: 固定标识。
        """
        return "echo"

    async def query(self, params: ConcurrentStableDict[str, object]) -> QueryResult:
        """原样回显参数行数。

        Args:
            params: 查询参数。

        Returns:
            QueryResult: 单行结果。
        """
        return QueryResult(rows=ConcurrentStableFrozenList([dict(params)]), total=1)  # type: ignore[arg-type]

    def describe(self) -> str:
        """元信息描述。

        Returns:
            str: 提供者说明。
        """
        return f"查询提供者 {self.key}（用例）"


class _EchoRegistry(BaseQueryProviderRegistry):
    """按提供者 `key` 登记的查询注册表（契约用例用）。"""

    @classmethod
    def _provider_key(cls, provider: BaseQueryProvider) -> str:
        """注册项键：提供者 `key`。

        Args:
            provider: 查询提供者。

        Returns:
            str: 提供者标识。
        """
        return provider.key


class TestResult(UnitCase):
    """查询结果契约。"""

    async def test_defaults(self) -> None:
        """缺省总数为 0，行是冻结列表（只读数据面）。"""
        result = QueryResult(rows=ConcurrentStableFrozenList())

        assert result.total == 0
        assert len(result.rows) == 0


class TestProvider(UnitCase):
    """提供者契约：只有只读查询。"""

    async def test_abstract_surface(self) -> None:
        """端口面只有标识、只读查询与元信息三项（无写方法，只读约束落在契约层）。"""
        assert BaseQueryProvider.__abstractmethods__ == frozenset({"key", "query", "describe"})

    async def test_describe_is_readable(self) -> None:
        """元信息可用于排障（列出已接入哪些查询提供者）。"""
        provider = _EchoProvider()

        assert "echo" in provider.describe()

    async def test_query_is_read_only_shape(self) -> None:
        """查询返回结果契约（行 + 总数），不返回可写句柄。"""
        result = await _EchoProvider().query(ConcurrentStableDict({"q": 1}))

        assert result.total == 1
        assert dict(result.rows[0]) == {"q": 1}  # type: ignore[arg-type]


class TestRegistry(UnitCase):
    """注册表：登记、解析、模板查询与未命中。"""

    async def test_identity(self) -> None:
        """注册表标识与插件默认名（装配按 `[query_provider_registry].provider` 解析）。"""
        assert BaseQueryProviderRegistry.key == "query_provider_registry"
        assert BaseQueryProviderRegistry.plugin_key == "query_provider_registry"
        assert BaseQueryProviderRegistry.plugin_name == NULL_PLUGIN_NAME
        assert BaseQueryProviderRegistry.contract_version == DEFAULT_CONTRACT_VERSION

    async def test_register_and_resolve(self) -> None:
        """登记后可按 key 解析，并按登记序输出清单。"""
        registry = _EchoRegistry()
        provider = _EchoProvider()

        registry.register(provider)

        assert registry.get("echo") is provider
        assert list(registry.keys()) == ["echo"]
        assert list(registry.values()) == [provider]

    async def test_query_delegates_to_provider(self) -> None:
        """模板方法解析后委托提供者。"""
        registry = _EchoRegistry()
        registry.register(_EchoProvider())

        result = await registry.query("echo", ConcurrentStableDict({"q": 2}))

        assert result.total == 1

    async def test_query_unknown_provider_raises_not_found(self) -> None:
        """未命中抛 `NotFoundError`（不返回空结果掩盖配置错误）。"""
        with pytest.raises(NotFoundError, match="查询提供者不存在"):
            await _EchoRegistry().query("ghost", ConcurrentStableDict())


class TestInjection(UnitCase):
    """依赖注入口：按装配配置解析注册表。"""

    async def test_resolves_from_assembly_settings(self) -> None:
        """从请求装配配置解析（测试基座声明 null 档即得占位注册表）。"""
        settings = Settings.model_validate({"query_provider_registry": {"provider": "null"}})
        request = cast("Request", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings))))

        registry: Any = get_query_provider_registry(request)

        assert isinstance(registry, BaseQueryProviderRegistry)
        assert len(ConcurrentStableList(registry.keys())) == 0
