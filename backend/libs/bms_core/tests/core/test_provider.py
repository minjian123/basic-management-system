"""提供者契约与注册表 ：键 + 元信息的公共契约，登记唯一性与保序。

为什么单独立测：`BaseProviderRegistry` 是各能力域注册表的公共父——重复键静默覆盖会让
「谁最后装配谁生效」变成隐式行为，未命中语义与 keys/values 的保序口径一旦漂移，
各域清单与聚合结果就会各自不同。
"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import ConflictError
from bms_core.core.provider import BaseProvider, BaseProviderRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2597)


class _Provider(BaseProvider):
    """最小提供者实现：只声明键与描述。"""

    def __init__(self, key: str) -> None:
        self._key = key

    @property
    def key(self) -> str:
        """注册项键。

        Returns:
            str: 键。
        """
        return self._key

    def describe(self) -> str:
        """元信息描述。

        Returns:
            str: 描述。
        """
        return f"provider:{self._key}"


class _Registry(BaseProviderRegistry[_Provider]):
    """最小注册表实现：键统一取 `provider.key`。"""

    auto_register = False  # 测试替身不进默认插件注册表（防污染插件清单）

    @classmethod
    def _provider_key(cls, provider: _Provider) -> str:
        """注册项键。

        Args:
            provider: 提供者。

        Returns:
            str: 键。
        """
        return provider.key


class TestBaseProviderContract(UnitCase):
    """契约：键与元信息必须由实现类提供（不能只写一个）。"""

    async def test_abstract_contract_cannot_be_instantiated(self) -> None:
        """`key` / `describe` 都是抽象成员：缺一即无法实例化。"""
        with pytest.raises(TypeError):
            BaseProvider()  # pyright: ignore[reportAbstractUsage]

    async def test_concrete_provider_exposes_key_and_description(self) -> None:
        """实现类按契约给出键与描述。"""
        provider = _Provider("alpha")

        assert provider.key == "alpha"
        assert provider.describe() == "provider:alpha"


class TestProviderRegistry(UnitCase):
    """注册表：唯一性拒重、未命中返回 None、键值保注册序。"""

    async def test_starts_empty(self) -> None:
        """初始为空：键与值都是空序列。"""
        registry = _Registry()

        assert list(registry.keys()) == []
        assert list(registry.values()) == []

    async def test_register_then_get(self) -> None:
        """登记后可按键取回同一实例。"""
        registry = _Registry()
        provider = _Provider("alpha")

        registry.register(provider)

        assert registry.get("alpha") is provider

    async def test_get_unknown_returns_none(self) -> None:
        """未命中返回 None（不回落到缺省实现，由调用方决定兜底）。"""
        assert _Registry().get("missing") is None

    async def test_duplicate_key_is_rejected_without_overwrite(self) -> None:
        """重复键拒重（ConflictError），且先登记者保持原样（不静默覆盖）。"""
        registry = _Registry()
        first = _Provider("alpha")
        second = _Provider("alpha")
        registry.register(first)

        with pytest.raises(ConflictError, match="重复登记"):
            registry.register(second)

        assert registry.get("alpha") is first
        assert list(registry.keys()) == ["alpha"]

    async def test_keys_and_values_keep_registration_order(self) -> None:
        """键与值都按登记顺序输出（清单展示与聚合顺序依赖此口径）。"""
        registry = _Registry()
        providers = [_Provider(name) for name in ("gamma", "alpha", "beta")]
        for provider in providers:
            registry.register(provider)

        assert list(registry.keys()) == ["gamma", "alpha", "beta"]
        assert list(registry.values()) == providers
