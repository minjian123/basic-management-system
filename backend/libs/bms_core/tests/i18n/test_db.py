"""固定文案翻译真实实现（Kiwi 2911）。

为什么钉住：取词三级回退是「用户看不到 key 原文」的全部依据，四处错了会直接暴露内部键：
① 请求语言缺失时回退**系统默认语言**（不是出厂常量，租户可切换）；
② 默认语言也缺才返回 key 原文（排障可见，不能返回空白）；
③ `locale` 显式传入必须经 `ensure_supported` 归一（未登记 / 停用回退默认，不抛错）；
④ 取数异常**降级为空语言包**（缓存与库抖动不得把错误的错误响应再盖成 500）。

隔离口径：文案 key 与表单标识都带用例命名空间前缀，断言只针对本用例自造行。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import I18nSettings
from bms_core.db.tenant import current_tenant_id_str
from bms_core.i18n.cache import MemoryI18nCacheRegion
from bms_core.i18n.db import DbTranslator
from bms_core.i18n.null import NullLocaleRegistry
from bms_core.models.platform.i18n import SysI18nMessage
from bms_core.testing.case import DbCase
from tests_support.db_key_router import ExistingEngineRouter

pytestmark = pytest.mark.kiwi_id(2911)


class _TranslatorCase(DbCase):
    """公共前置：共享租户库造命名空间内的中英文案。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """建路由、缓存、清单与三条文案（中文 / 英文 / 空值）。"""
        await super().setup_layer()
        self.router = ExistingEngineRouter(self.db.bind)
        self.cache = MemoryI18nCacheRegion()
        self.registry = NullLocaleRegistry()
        self.key = self.ns.code("greeting")
        self.zh_only_key = self.ns.code("zh_only")
        self.blank_key = self.ns.code("blank")
        await self.insert_message(self.key, "zh-CN", "你好 {name}", suffix="a")
        await self.insert_message(self.key, "en-US", "Hello {name}", suffix="b")
        await self.insert_message(self.zh_only_key, "zh-CN", "仅中文", suffix="c")
        await self.insert_message(self.blank_key, "zh-CN", "   ", suffix="d")

    async def insert_message(self, msg_key: str, locale: str, value: str, *, suffix: str) -> None:
        """插入一条语言包行（表单标识按命名空间派生，避免唯一约束相撞）。

        Args:
            msg_key: 文案 key。
            locale: 语言。
            value: 文案值。
            suffix: 表单标识后缀（命名空间后缀只允许小写字母 / 数字 / 下划线 / 短横线）。
        """
        self.db.add(
            SysI18nMessage(
                form_key=self.ns.code(f"msg_{suffix}"),
                msg_key=msg_key,
                name=msg_key,
                locale=locale,
                value=value,
            )
        )
        await self.db.commit()

    def translator(self, *, version_check: bool = True, engines: object | None = None) -> DbTranslator:
        """构造翻译器（缺省路由指向本用例共享库引擎）。

        Args:
            version_check: 是否比对版本键。
            engines: 引擎路由（None 用本用例路由）。

        Returns:
            DbTranslator: 翻译器。
        """
        return DbTranslator(
            engines=self.router if engines is None else engines,
            registry=self.registry,
            cache=self.cache,
            options=I18nSettings(version_check=version_check),
        )


class TestTranslate(_TranslatorCase):
    """取词：请求语言 → 默认语言 → key 原文。"""

    async def test_hits_requested_locale(self) -> None:
        """显式语言命中该语言文案。"""
        text = await self.translator().translate(self.key, locale="en-US")

        assert text == "Hello {name}"

    async def test_defaults_to_default_locale(self) -> None:
        """未指定语言用默认语言（种子默认 zh-CN）。"""
        assert await self.translator().translate(self.key) == "你好 {name}"

    async def test_falls_back_to_default_locale(self) -> None:
        """请求语言无该 key 时回退默认语言（不回 key 原文）。"""
        assert await self.translator().translate(self.zh_only_key, locale="en-US") == "仅中文"

    async def test_returns_key_when_both_missing(self) -> None:
        """两语言都缺才返回 key 原文。"""
        assert await self.translator().translate(self.ns.code("absent")) == self.ns.code("absent")

    async def test_interpolates_params(self) -> None:
        """占位符按参数替换。"""
        text = await self.translator().translate(self.key, params=ConcurrentStableDict({"name": "世界"}))

        assert text == "你好 世界"

    async def test_missing_param_keeps_placeholder(self) -> None:
        """缺参数保留占位符（不抛错、不抹成空白）。"""
        text = await self.translator().translate(self.key, params=ConcurrentStableDict({"other": 1}))

        assert text == "你好 {name}"

    async def test_blank_value_is_absent(self) -> None:
        """去空白后为空的文案视为缺失（回退 key 原文）。"""
        assert await self.translator().translate(self.blank_key) == self.blank_key

    async def test_explicit_locale_is_normalized(self) -> None:
        """显式语言经清单归一到清单原始形态（大小写不敏感）。"""
        assert await self.translator().translate(self.key, locale="zh-cn") == "你好 {name}"


class TestLoadMessages(_TranslatorCase):
    """语言包加载：缓存优先，未命中回源并回填。"""

    async def test_first_load_hits_database_and_fills_cache(self) -> None:
        """首次回源取该语言全部非空文案，并把载荷写进缓存。"""
        translator = self.translator()

        messages = await translator.load_messages("en-US")

        assert messages[self.key] == "Hello {name}"
        assert self.blank_key not in messages
        cached = await self.cache.aget_messages(current_tenant_id_str(), "en-US", version=0)
        assert cached is not None
        assert cached[self.key] == "Hello {name}"

    async def test_second_load_uses_cache(self) -> None:
        """二次加载走缓存（库被改也不影响本次结果）。"""
        translator = self.translator()
        await translator.load_messages("zh-CN")
        self.db.add(
            SysI18nMessage(
                form_key=self.ns.code("late"),
                msg_key=self.key,
                name=self.key,
                locale="zh-CN",
                value="改后文案",
            )
        )
        await self.db.commit()

        messages = await translator.load_messages("zh-CN")

        assert messages[self.key] == "你好 {name}"

    async def test_version_check_disabled_uses_zero_version(self) -> None:
        """关闭版本校验时版本恒 0（纯 TTL 模式仍能读到载荷）。"""
        translator = self.translator(version_check=False)

        messages = await translator.load_messages("zh-CN")

        assert messages[self.key] == "你好 {name}"
        assert await self.cache.aversion(current_tenant_id_str()) == 0

    async def test_database_failure_degrades_to_empty(self) -> None:
        """取数失败降级为空语言包（不抛给调用方）。"""
        broken = ExistingEngineRouter(self.db.bind, keys=())
        translator = self.translator(engines=broken)

        messages = await translator.load_messages("zh-CN")

        assert not messages
        assert await translator.translate(self.key) == self.key


class TestResolveLocale(_TranslatorCase):
    """语言解析委托语言清单能力域（同步、零 IO）。"""

    def test_delegates_to_registry(self) -> None:
        """按 Accept-Language 解析（种子清单命中英文）。"""
        translator = self.translator()

        assert translator.resolve_locale("en-US") == "en-US"
        assert translator.resolve_locale(None) == "zh-CN"
