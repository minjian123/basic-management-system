"""国际化三件缺省实现（Kiwi 2909）。

为什么钉住：三个 Null 实现是「未接入真实语言包 / 缓存 / 库」时的**装配兜底**，它们必须
实现全部契约且**无副作用**：翻译器原样返回 key（露出未翻译标记而不是空白）、缓存域读恒未命中
（每次回源，正确性不受影响）、语言清单固定种子条目。若它们开始返回缓存值或抛错，
无库环境的服务会在装配期或首个请求上出问题。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.i18n.base import DEFAULT_LOCALE
from bms_core.i18n.locale import LocaleInfo
from bms_core.i18n.null import NullI18nCacheRegion, NullLocaleRegistry, NullTranslator
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2909)


class TestNullTranslator(UnitCase):
    """占位翻译器：不翻译、不缓存、语言解析取默认。"""

    async def test_translate_returns_key(self) -> None:
        """原样返回 key（参数与语言被忽略）。"""
        translator = NullTranslator()

        assert await translator.translate("common.confirm") == "common.confirm"
        assert await translator.translate("common.confirm", locale="en-US", params=None) == "common.confirm"

    async def test_load_messages_is_empty(self) -> None:
        """语言包恒为空映射。"""
        messages = await NullTranslator().load_messages("zh-CN")

        assert not messages

    def test_resolve_locale_returns_default(self) -> None:
        """语言解析恒为出厂默认语言。"""
        assert NullTranslator().resolve_locale("en-US") == DEFAULT_LOCALE

    def test_marked_as_null_object(self) -> None:
        """标记为占位实现（装配期清单与启动校验可见）。"""
        assert isinstance(NullTranslator(), BaseNullObject)


class TestNullCacheRegion(UnitCase):
    """占位缓存域：读恒未命中、写为空操作、版本恒 0 / 1。"""

    def test_sync_contract_is_noop(self) -> None:
        """同步契约：读 None、删 False、版本 0；写不报错也不留存。"""
        region = NullI18nCacheRegion()

        region.set("k", {"v": 1}, 60)

        assert region.get("k") is None
        assert region.delete("k") is False
        assert region.get_global_version() == 0

    async def test_message_layer_is_noop(self) -> None:
        """语言包层：读未命中、写与删为空操作。"""
        region = NullI18nCacheRegion()

        await region.aset_messages(None, "zh-CN", ConcurrentStableDict({"a": "b"}), version=0, ttl=60)
        await region.adrop_messages(None, "zh-CN")

        assert await region.aget_messages(None, "zh-CN", version=0) is None
        assert await region.aversion(None) == 0
        assert await region.aincrease_version(None) == 1

    async def test_locale_layer_is_noop(self) -> None:
        """语言清单层：读未命中、写与删为空操作。"""
        region = NullI18nCacheRegion()
        locales: ConcurrentStableList[LocaleInfo] = ConcurrentStableList((LocaleInfo(code="zh-CN"),))

        await region.aset_locales(None, locales, version=0, ttl=60)
        await region.adrop_locales(None)

        assert await region.aget_locales(None, version=0) is None


class TestNullLocaleRegistry(UnitCase):
    """占位语言清单：固定种子条目、刷新无 IO。"""

    async def test_list_locales_returns_seed(self) -> None:
        """清单恒为种子两语言（`enabled_only` 等价）。"""
        registry = NullLocaleRegistry()

        all_locales = await registry.list_locales()
        enabled = await registry.list_locales(enabled_only=True)

        assert [item.code for item in all_locales] == ["zh-CN", "en-US"]
        assert [item.code for item in enabled] == ["zh-CN", "en-US"]

    async def test_refresh_replaces_snapshot_with_seed(self) -> None:
        """刷新把快照换成种子清单（此后同步解析生效）。"""
        registry = NullLocaleRegistry()

        await registry.refresh()

        assert [item.code for item in registry.snapshot()] == ["zh-CN", "en-US"]
        assert registry.default_locale() == "zh-CN"
        assert registry.resolve_locale("en-US") == "en-US"

    def test_marked_as_null_object(self) -> None:
        """标记为占位实现。"""
        assert isinstance(NullLocaleRegistry(), BaseNullObject)
