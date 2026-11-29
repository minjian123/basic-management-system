"""查询提供者注册表真实实现（Kiwi 2732）：按提供者 `key` 登记，重复拒重。

为什么钉住：真实实现只做一件事——决定「注册项键取什么」。取错了（比如取类名）就会同一提供者的两个
实例都占位成功，聚合查询按 key 取到的可能是任意一个；重复登记必须**报错而不是覆盖**，
否则后注册的实现会静默顶掉先注册的（装配顺序一变行为就变）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList
from bms_core.core.exceptions import ConflictError
from bms_core.query.base import BaseQueryProvider, QueryResult
from bms_core.query.local import LocalQueryProviderRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2732)


class _Provider(BaseQueryProvider):
    """固定标识的查询提供者（用例用）。"""

    def __init__(self, key: str, total: int) -> None:
        """初始化。

        Args:
            key: 提供者标识。
            total: 查询返回的总数。
        """
        self._key = key
        self._total = total

    @property
    def key(self) -> str:
        """提供者标识。

        Returns:
            str: 标识。
        """
        return self._key

    async def query(self, params: ConcurrentStableDict[str, object]) -> QueryResult:
        """返回固定总数。

        Args:
            params: 查询参数（忽略）。

        Returns:
            QueryResult: 结果。
        """
        del params
        return QueryResult(rows=ConcurrentStableFrozenList(), total=self._total)

    def describe(self) -> str:
        """元信息描述。

        Returns:
            str: 提供者说明。
        """
        return f"查询提供者 {self.key}（用例，总数 {self._total}）"


class TestLocalRegistry(UnitCase):
    """真实注册表的登记与委托。"""

    async def test_register_uses_provider_key(self) -> None:
        """注册项键取提供者 `key`（不是类名 / 不是随机标识）。"""
        registry = LocalQueryProviderRegistry()
        registry.register(_Provider("dict_items", 3))

        assert list(registry.keys()) == ["dict_items"]
        assert registry.get("dict_items") is not None

    async def test_duplicate_registration_is_rejected(self) -> None:
        """重复键拒重（不静默覆盖先注册的实现）。"""
        registry = LocalQueryProviderRegistry()
        registry.register(_Provider("dict_items", 1))

        with pytest.raises(ConflictError, match="重复登记"):
            registry.register(_Provider("dict_items", 2))

    async def test_query_delegates_to_registered_provider(self) -> None:
        """聚合查询走基类模板，结果取自命中的提供者。"""
        registry = LocalQueryProviderRegistry()
        registry.register(_Provider("dict_items", 7))

        result = await registry.query("dict_items", ConcurrentStableDict())

        assert result.total == 7
