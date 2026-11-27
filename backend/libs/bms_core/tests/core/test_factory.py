"""工厂基类与工厂注册表 ：校验 / 抽象创建 / 零参调用，登记拒重与解析回退。

为什么把「按次新建」写进断言：工厂是无状态生产者或应用级资源持有者，注册表只存构造器；
若解析被改成缓存实例，所有按配置切换实现的装配都会拿到旧实例，且难以从表面察觉。
"""

from __future__ import annotations

from typing import Any

import pytest

from bms_core.core.exceptions import PluginError
from bms_core.core.factory import (
    BaseApplicationFactory,
    BaseDbFactory,
    BaseFactory,
    BaseIdFactory,
    BasePluginFactory,
    register_factory,
    resolve_factory,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2598)


class _EchoFactory(BaseFactory[None, str]):
    """最小具体工厂：创建返回固定标记。"""

    auto_register = False  # 测试替身不进默认插件注册表

    def create(self, options: None) -> str:
        """创建产出物。

        Args:
            options: 未使用。

        Returns:
            str: 固定标记。
        """
        return "created"


class _PluginFactory(BasePluginFactory[str]):
    """插件实现工厂：验证零参调用口径。"""

    auto_register = False

    def create(self, options: None) -> str:
        """创建产出物。

        Args:
            options: 未使用。

        Returns:
            str: 固定标记。
        """
        return "plugin-created"


class _Product:
    """可被登记为工厂实现的产出物。"""

    def __init__(self) -> None:
        self.marker: Any = object()


class TestBaseFactory(UnitCase):
    """工厂基类：默认校验空实现、创建抽象、域工厂键稳定。"""

    async def test_validate_defaults_to_noop(self) -> None:
        """基类 `validate` 是空实现（子类不覆写即不校验，不拦创建）。"""
        assert _EchoFactory().validate(None) is None

    async def test_create_is_abstract(self) -> None:
        """未实现 `create` 无法实例化（工厂必须给出产出物）。"""
        with pytest.raises(TypeError):
            BaseFactory()  # pyright: ignore[reportAbstractUsage]

    async def test_domain_factory_keys_are_stable(self) -> None:
        """四个域工厂基类的键是装配与配置的选择依据，不得改名。"""
        assert BaseFactory.key == "factory"
        assert BaseApplicationFactory.key == "application_factory"
        assert BaseDbFactory.key == "db_factory"
        assert BaseIdFactory.key == "id_factory"
        assert BasePluginFactory.key == "plugin_factory"

    async def test_plugin_factory_call_delegates_to_create(self) -> None:
        """插件工厂可零参调用（兼容插件注册表 `PluginImpl` 口径）。"""
        factory = _PluginFactory()

        assert factory() == "plugin-created"
        assert factory() == factory.create(None)


class TestFactoryRegistry(UnitCase):
    """工厂注册表：同键同实现幂等、同键异实现拒登、解析按次新建。"""

    async def test_resolve_creates_new_instance_each_time(self) -> None:
        """每次解析都新建实例（不缓存、不复用）。"""
        register_factory("_test_factory_new", "default", _Product)

        first = resolve_factory("_test_factory_new")
        second = resolve_factory("_test_factory_new")

        assert isinstance(first, _Product)
        assert isinstance(second, _Product)
        assert first is not second

    async def test_resolve_defaults_to_default_impl(self) -> None:
        """实现名缺省 / 空串都回退 `default`。"""
        register_factory("_test_factory_default", "default", _Product)

        assert isinstance(resolve_factory("_test_factory_default"), _Product)
        assert isinstance(resolve_factory("_test_factory_default", ""), _Product)

    async def test_register_same_impl_twice_is_idempotent(self) -> None:
        """同一实现重复登记不报错（模块导入顺序不同不应导致装配失败）。"""
        register_factory("_test_factory_same", "default", _Product)
        register_factory("_test_factory_same", "default", _Product)

        assert isinstance(resolve_factory("_test_factory_same"), _Product)

    async def test_register_conflicting_impl_is_rejected(self) -> None:
        """同键同实现名换实现即拒登（防两个模块抢同一实现名）。"""
        register_factory("_test_factory_conflict", "default", _Product)

        with pytest.raises(PluginError, match="重复登记"):
            register_factory("_test_factory_conflict", "default", _EchoFactory)

    async def test_resolve_unknown_lists_registered_names(self) -> None:
        """未登记实现报错并列出已登记名（排障直接看到可选项）。"""
        register_factory("_test_factory_names", "alpha", _Product)
        register_factory("_test_factory_names", "beta", _Product)

        with pytest.raises(PluginError, match="未登记的工厂实现") as error:
            resolve_factory("_test_factory_names", "gamma")

        message = str(error.value)
        assert "alpha" in message
        assert "beta" in message

    async def test_resolve_unknown_without_any_registration(self) -> None:
        """键下一条未登记：提示「无」而不是空列表。"""
        with pytest.raises(PluginError, match="无") as error:
            resolve_factory("_test_factory_empty_key")

        assert "已登记：无" in str(error.value)
