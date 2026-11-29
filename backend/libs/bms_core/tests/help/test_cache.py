"""帮助内容缓存键与降级读写（Kiwi 2919）。

为什么钉住：帮助解析结果按「租户 + 内容版本 + 语言 + 候选链摘要」缓存 60 秒，两处错了会给出
不相关的帮助或让页面变慢：
① 候选链摘要必须**稳定**（候选已由解析侧排好序）：同一上下文同一键、不同上下文必不同键——
   摘要漏掉层级或锚点，就会把「字段级帮助」当成「模块级帮助」返回给别人；
② 缓存是**旁路**：读写失败一律按未命中 / 只告警（`BizError` / `OSError`），不得把页面请求打成 500；
③ 脏载荷解码失败返回 `None`，由调用方回源重建——逐字段手写校验必然漏字段。
"""

# pyright: reportPrivateUsage=false, reportIndexIssue=false

from __future__ import annotations

import pytest

from bms_core.cache.base import CacheRegion
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.help.cache import (
    CONTENT_VERSION_TTL,
    RESOLVE_CACHE_TTL,
    bump_content_version,
    content_version,
    content_version_key,
    decode_help_result,
    encode_help_result,
    load_cached_result,
    resolve_cache_key,
    store_cached_result,
)
from bms_core.help.content import (
    HelpAnchorCandidate,
    HelpArticle,
    HelpArticleSummary,
    HelpCategory,
    HelpContentResult,
    HelpLevel,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2919)

_CANDIDATES: ConcurrentStableList[HelpAnchorCandidate] = ConcurrentStableList(
    (
        HelpAnchorCandidate(level=HelpLevel.FIELD, help_key="platform:user:form:name:"),
        HelpAnchorCandidate(level=HelpLevel.GLOBAL, help_key=None),
    )
)
"""用例候选链（字段级 + 全局级）。"""


class _FailingCacheRegion(CacheRegion):
    """缓存区替身：异步读写一律抛 `OSError`（模拟缓存不可用）。

    `auto_register = False`：业务侧替身，不进插件注册表。
    """

    auto_register = False

    @property
    def domain(self) -> str:
        """业务域简称。"""
        return "help"

    def get(self, key: str) -> object | None:
        """同步读（本替身不参与同步读）。"""
        del key
        return None

    def set(self, key: str, value: object, ttl: int | None = None) -> None:
        """同步写（空操作）。"""
        del key, value, ttl

    def delete(self, key: str) -> bool:
        """同步删（恒未删到）。"""
        del key
        return False

    def get_global_version(self) -> int:
        """全局版本号恒 0。"""
        return 0

    async def aget(self, key: str) -> object | None:
        """异步读恒抛错。

        Raises:
            OSError: 恒抛。
        """
        del key
        raise OSError("cache down")

    async def aset(self, key: str, value: object, ttl: int | None = None) -> None:
        """异步写恒抛错。

        Raises:
            OSError: 恒抛。
        """
        del key, value, ttl
        raise OSError("cache down")

    async def aincrease(self, key: str) -> int:
        """递增恒抛错。

        Raises:
            OSError: 恒抛。
        """
        del key
        raise OSError("cache down")


def _result() -> HelpContentResult:
    """构造命中结果（含相关内容与分类）。

    Returns:
        HelpContentResult: 解析结果。
    """
    return HelpContentResult(
        level=HelpLevel.FIELD,
        help_key="platform:user:form:name:",
        article=HelpArticle(article_id=11, title="字段帮助", content="<p>正文</p>", source="builtin"),
        related=ConcurrentStableFrozenList((HelpArticleSummary(article_id=12, title="相关内容", source="product"),)),
        categories=ConcurrentStableFrozenList((HelpCategory(category_id=3, name="基础", path="/基础"),)),
    )


class TestVersionKeys(UnitCase):
    """内容版本键与读写。"""

    def test_key_shape(self) -> None:
        """版本键按租户位拼（全局 / 租户）。"""
        assert content_version_key(tenant=None) == "bms:global:help:content_version"
        assert content_version_key(tenant="7") == "bms:7:help:content_version"
        assert CONTENT_VERSION_TTL == 0
        assert RESOLVE_CACHE_TTL == 60

    async def test_read_returns_integer(self) -> None:
        """整数值原样返回。"""
        cache = MemoryCacheRegion(domain="help")
        await cache.aset(content_version_key(tenant=None), 5)

        assert await content_version(cache, tenant=None) == 5

    async def test_non_integer_is_zero(self) -> None:
        """非整数 / 布尔值按 0（脏值不得让版本判定失控）。"""
        cache = MemoryCacheRegion(domain="help")
        await cache.aset(content_version_key(tenant=None), "abc")

        assert await content_version(cache, tenant=None) == 0

        await cache.aset(content_version_key(tenant=None), True)

        assert await content_version(cache, tenant=None) == 0

    async def test_missing_version_is_zero(self) -> None:
        """未初始化按 0。"""
        assert await content_version(MemoryCacheRegion(domain="help"), tenant=None) == 0

    async def test_read_failure_is_zero(self) -> None:
        """缓存不可用按 0（只告警）。"""
        assert await content_version(_FailingCacheRegion(), tenant=None) == 0

    async def test_bump_increases(self) -> None:
        """递增返回新版本号。"""
        cache = MemoryCacheRegion(domain="help")

        assert await bump_content_version(cache, tenant=None) == 1
        assert await bump_content_version(cache, tenant=None) == 2
        assert await content_version(cache, tenant=None) == 2

    async def test_bump_failure_is_none(self) -> None:
        """缓存不可用返回 None（不影响业务写）。"""
        assert await bump_content_version(_FailingCacheRegion(), tenant=None) is None


class TestResolveKey(UnitCase):
    """解析缓存键：候选链摘要稳定。"""

    def test_key_contains_version_locale_digest(self) -> None:
        """键含版本、语言与 16 位摘要。"""
        key = resolve_cache_key(tenant=None, version=4, locale="zh-CN", candidates=_CANDIDATES)

        digest = key.rsplit(":", 1)[-1]
        assert key.startswith("bms:global:help:resolve:v4:zh-CN:")
        assert len(digest) == 16

    def test_same_input_same_key(self) -> None:
        """同一输入两次得到同一键（确定性）。"""
        first = resolve_cache_key(tenant=None, version=1, locale="zh-CN", candidates=_CANDIDATES)
        second = resolve_cache_key(tenant=None, version=1, locale="zh-CN", candidates=_CANDIDATES)

        assert first == second

    def test_candidates_change_key(self) -> None:
        """候选链变了键就变（不能把字段级帮助当模块级返回）。"""
        other = ConcurrentStableList((HelpAnchorCandidate(level=HelpLevel.MODULE, help_key="platform:user:::"),))

        assert resolve_cache_key(tenant=None, version=1, locale="zh-CN", candidates=_CANDIDATES) != resolve_cache_key(
            tenant=None, version=1, locale="zh-CN", candidates=other
        )

    def test_version_locale_tenant_change_key(self) -> None:
        """版本 / 语言 / 租户任一变化即不同键。"""
        base = resolve_cache_key(tenant=None, version=1, locale="zh-CN", candidates=_CANDIDATES)

        assert resolve_cache_key(tenant=None, version=2, locale="zh-CN", candidates=_CANDIDATES) != base
        assert resolve_cache_key(tenant=None, version=1, locale="en-US", candidates=_CANDIDATES) != base
        assert resolve_cache_key(tenant="7", version=1, locale="zh-CN", candidates=_CANDIDATES) != base


class TestCodec(UnitCase):
    """解析结果编解码与脏载荷判定。"""

    def test_round_trip(self) -> None:
        """完整结果往返一致。"""
        source = _result()

        decoded = decode_help_result(encode_help_result(source))

        assert decoded is not None
        assert decoded.level is HelpLevel.FIELD
        assert decoded.help_key == source.help_key
        assert decoded.article is not None
        assert decoded.article.article_id == 11
        assert [item.article_id for item in decoded.related] == [12]
        assert [item.category_id for item in decoded.categories] == [3]

    def test_miss_result_round_trip(self) -> None:
        """未命中结果往返后仍为未命中。"""
        decoded = decode_help_result(encode_help_result(HelpContentResult()))

        assert decoded is not None
        assert decoded.matched is False
        assert not decoded.related

    def test_non_mapping_is_dirty(self) -> None:
        """非对象载荷判脏。"""
        assert decode_help_result("x") is None
        assert decode_help_result(None) is None

    def test_unknown_level_is_dirty(self) -> None:
        """未知层级判脏。"""
        payload = encode_help_result(_result())
        payload["level"] = "unknown"

        assert decode_help_result(payload) is None

    def test_level_type_illegal_is_dirty(self) -> None:
        """层级类型非法判脏。"""
        payload = encode_help_result(_result())
        payload["level"] = 1

        assert decode_help_result(payload) is None

    def test_help_key_type_illegal_is_dirty(self) -> None:
        """锚点类型非法判脏。"""
        payload = encode_help_result(_result())
        payload["help_key"] = 1

        assert decode_help_result(payload) is None

    def test_article_structure_illegal_is_dirty(self) -> None:
        """文章结构非法判脏（非对象 / 主键类型 / 文本类型）。"""
        for broken in ({}, {"article_id": "1", "title": "t", "content": "c", "source": "s"}, ["x"]):
            payload = encode_help_result(_result())
            payload["article"] = broken

            assert decode_help_result(payload) is None

    def test_article_text_type_illegal_is_dirty(self) -> None:
        """文章文本字段类型非法判脏（标题 / 正文 / 来源须为字符串）。"""
        payload = encode_help_result(_result())
        payload["article"] = {"article_id": 1, "title": 1, "content": "c", "source": "s"}

        assert decode_help_result(payload) is None

    def test_article_bool_id_is_dirty(self) -> None:
        """布尔主键按脏（`bool` 是 `int` 子类，必须排除）。"""
        payload = encode_help_result(_result())
        payload["article"] = {"article_id": True, "title": "t", "content": "c", "source": "s"}

        assert decode_help_result(payload) is None

    def test_related_structure_illegal_is_dirty(self) -> None:
        """相关内容结构非法判脏。"""
        for broken in ("x", ["x"], [{"article_id": 1}], [{"article_id": 1, "title": 2, "source": "s"}]):
            payload = encode_help_result(_result())
            payload["related"] = broken

            assert decode_help_result(payload) is None

    def test_related_bool_id_is_dirty(self) -> None:
        """相关内容主键为布尔判脏。"""
        payload = encode_help_result(_result())
        payload["related"] = [{"article_id": False, "title": "t", "source": "s"}]

        assert decode_help_result(payload) is None

    def test_categories_structure_illegal_is_dirty(self) -> None:
        """分类结构非法判脏。"""
        for broken in ("x", ["x"], [{"category_id": 1}], [{"category_id": 1, "name": "n", "path": 2}]):
            payload = encode_help_result(_result())
            payload["categories"] = broken

            assert decode_help_result(payload) is None

    def test_categories_bool_id_is_dirty(self) -> None:
        """分类主键为布尔判脏。"""
        payload = encode_help_result(_result())
        payload["categories"] = [{"category_id": True, "name": "n", "path": "/n"}]

        assert decode_help_result(payload) is None


class TestCachedReadWrite(UnitCase):
    """缓存读写：失败降级、命中回放。"""

    async def test_store_then_load(self) -> None:
        """写入后读到同一结果。"""
        cache = MemoryCacheRegion(domain="help")
        key = resolve_cache_key(tenant=None, version=1, locale="zh-CN", candidates=_CANDIDATES)

        await store_cached_result(cache, key, _result())
        loaded = await load_cached_result(cache, key)

        assert loaded is not None
        assert loaded.article is not None
        assert loaded.article.title == "字段帮助"

    async def test_load_miss_is_none(self) -> None:
        """未命中返回 None。"""
        cache = MemoryCacheRegion(domain="help")

        assert await load_cached_result(cache, "bms:global:help:resolve:v1:zh-CN:absent") is None

    async def test_load_dirty_payload_is_none(self) -> None:
        """脏载荷返回 None（由调用方回源重建）。"""
        cache = MemoryCacheRegion(domain="help")
        key = "bms:global:help:resolve:v1:zh-CN:dirty"
        await cache.aset(key, {"level": "unknown"})

        assert await load_cached_result(cache, key) is None

    async def test_failures_are_swallowed(self) -> None:
        """读写失败只告警（页面不因缓存抖动报错）。"""
        broken = _FailingCacheRegion()

        await store_cached_result(broken, "any", _result())

        assert await load_cached_result(broken, "any") is None
