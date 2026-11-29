"""国际化能力域出口与缺省实现导入即登记（Kiwi 2901）。

为什么钉住：包出口只有一行「导入即登记」——`bms_core.i18n` 在导入期显式加载 `.null`，
使翻译器 / 缓存域 / 语言清单三个缺省实现在任何 `bms_core.i18n.*` 导入时就完成
`BasePluggable` 自动登记，早于插件注册表构建。若这行被删（或被改成函数内延迟导入），
「先构建注册表、后调 `register_platform_plugins`」的服务里 `.null` 模块永不导入，
`locale_registry` 等端口会在装配期抛 `KeyError` 并导致服务拒启——这条用例把顺序钉死。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import sys

import pytest

from bms_core import i18n
from bms_core.core.plugin import resolve_plugin
from bms_core.i18n.cache import I18nCacheRegion
from bms_core.i18n.null import NullI18nCacheRegion, NullLocaleRegistry, NullTranslator
from bms_core.i18n.registry import BaseLocaleRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2901)


class TestI18nPackageExports(UnitCase):
    """包出口：导入即加载缺省实现模块，且不在包根另起导出面。"""

    def test_import_loads_null_module(self) -> None:
        """导入包即把 `.null` 放进模块表（模块级副作用的唯一形态）。"""
        assert "bms_core.i18n.null" in sys.modules
        assert i18n._null is sys.modules["bms_core.i18n.null"]

    def test_package_root_exports_nothing(self) -> None:
        """包根不导出符号（契约从子模块取，避免循环导入）。"""
        assert not i18n.__all__

    def test_null_translator_registered(self) -> None:
        """缺省翻译器可在装配期直接解析（不会 KeyError）。"""
        resolved = resolve_plugin("translator", "null")

        assert isinstance(resolved, NullTranslator)

    def test_null_cache_region_registered(self) -> None:
        """缺省缓存域可在装配期直接解析。"""
        resolved = resolve_plugin("i18n_cache_region", "null")

        assert isinstance(resolved, NullI18nCacheRegion)
        assert isinstance(resolved, I18nCacheRegion)

    def test_null_locale_registry_registered(self) -> None:
        """缺省语言清单可在装配期直接解析。"""
        resolved = resolve_plugin("locale_registry", "null")

        assert isinstance(resolved, NullLocaleRegistry)
        assert isinstance(resolved, BaseLocaleRegistry)
