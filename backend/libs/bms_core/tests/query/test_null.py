"""查询提供者占位实现（Kiwi 2733）：恒定空结果、不执行 SQL。

为什么钉住：未接入报表 / 字典高级查询时装配的是它——「查询恒空」是显式缺省，且**登记能力仍要可用**
（占位注册表要能收提供者、能解析），否则装配期一注册就报错，等于占位档装不起来。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList
from bms_core.query.base import BaseQueryProvider, QueryResult
from bms_core.query.null import NullQueryProvider, NullQueryProviderRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2733)


class _NamedProvider(BaseQueryProvider):
    """占位注册表用例用：只用于验证登记能力。"""

    @property
    def key(self) -> str:
        """提供者标识。

        Returns:
            str: 固定标识。
        """
        return "named"

    async def query(self, params: ConcurrentStableDict[str, object]) -> QueryResult:
        """恒定空结果。

        Args:
            params: 查询参数（忽略）。

        Returns:
            QueryResult: 空结果。
        """
        del params
        return QueryResult(rows=ConcurrentStableFrozenList(), total=0)

    def describe(self) -> str:
        """元信息描述。

        Returns:
            str: 提供者说明。
        """
        return f"查询提供者 {self.key}（用例）"


class TestNullProvider(UnitCase):
    """占位提供者。"""

    async def test_identity_and_description(self) -> None:
        """标识固定且元信息标明占位。"""
        provider = NullQueryProvider()

        assert provider.key == "null_query_provider"
        assert "占位实现" in provider.describe()

    async def test_query_is_always_empty(self) -> None:
        """查询恒空（不执行 SQL）。"""
        result = await NullQueryProvider().query(ConcurrentStableDict({"q": 1}))

        assert result.total == 0
        assert len(result.rows) == 0


class TestNullRegistry(UnitCase):
    """占位注册表：登记可用、查询恒空。"""

    async def test_registration_still_works(self) -> None:
        """占位档也要能收提供者（否则装配期直接失败）。"""
        registry = NullQueryProviderRegistry()
        registry.register(_NamedProvider())

        assert registry.get("named") is not None

    async def test_query_returns_empty_without_lookup(self) -> None:
        """查询不查表也不抛错（未命中与命中同为空结果）。"""
        registry = NullQueryProviderRegistry()

        assert (await registry.query("ghost", ConcurrentStableDict())).total == 0
        assert len((await registry.query("ghost", ConcurrentStableDict())).rows) == 0
