"""帮助内容解析实现（Kiwi 3132）：缓存命中回填、未命中不缓存、版本失效、异常降级。"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import cast

import pytest
from sqlalchemy.exc import SQLAlchemyError

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import BizError
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import DbSession
from bms_core.help.cache import bump_content_version, resolve_cache_key
from bms_core.help.content import HelpAnchorCandidate, HelpContentQuery, HelpLevel
from bms_core.help.values import TARGET_TYPE_ACTION
from bms_platform.domains.help.services.resolver import DatabaseHelpContentResolver
from tests_support.cases import PlatformTenantDbCase
from tests_support.db_key_router import ExistingEngineRouter

pytestmark = pytest.mark.kiwi_id(3132)


class TestResolver(PlatformTenantDbCase):
    """解析实现：会话开合口注入 + 缓存两层。"""

    @asynccontextmanager
    async def _opener(self) -> AsyncGenerator[DbSession]:
        """把用例会话当作解析实现的会话来源（不开新引擎、不换会话工厂）。

        Yields:
            DbSession: 用例租户库会话。
        """
        yield self.session

    def query(self, key: str) -> HelpContentQuery:
        """构造单候选解析请求。

        Args:
            key: 动作码锚点。

        Returns:
            HelpContentQuery: 解析请求。
        """
        return HelpContentQuery(
            locale="zh-CN",
            candidates=ConcurrentStableFrozenList((HelpAnchorCandidate(level=HelpLevel.ACTION, help_key=key),)),
        )

    def resolver(self, cache: MemoryCacheRegion | None = None) -> DatabaseHelpContentResolver:
        """构造解析实现（会话开合口注入用例会话）。

        Args:
            cache: 缓存 Region（None 时由实现按配置自行解析）。

        Returns:
            DatabaseHelpContentResolver: 解析实现。
        """
        return DatabaseHelpContentResolver(session_opener=self._opener, cache=cache)

    async def test_miss_then_hit_is_cached(self) -> None:
        """未匹配写入短 TTL 负缓存，内容写路径递增版本后重新命中并缓存。"""
        category = await self.create_help_category(suffix="cat")
        key = f"platform::::{self.ns.prefix}res"
        cache = MemoryCacheRegion()
        resolver = self.resolver(cache)

        miss = await resolver.resolve(self.query(key))
        article = await self.create_help_article(
            category_id=int(category.id), targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),))
        )
        await bump_content_version(cache, tenant=None)
        hit = await resolver.resolve(self.query(key))

        assert not miss.matched
        assert miss.categories
        assert hit.matched
        assert hit.article is not None
        assert hit.article.article_id == int(article.id)
        cached_key = resolve_cache_key(
            tenant=None, version=1, locale="zh-CN", candidates=ConcurrentStableList(self.query(key).candidates)
        )
        assert cache.get(cached_key) is not None

    async def test_cache_serves_after_content_offline(self) -> None:
        """命中结果被缓存：内容下线后同版本键仍返回缓存值（不必回源）。"""
        category = await self.create_help_category(suffix="cat")
        key = f"platform::::{self.ns.prefix}cache"
        article = await self.create_help_article(
            category_id=int(category.id), targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),))
        )
        resolver = self.resolver(MemoryCacheRegion())

        first = await resolver.resolve(self.query(key))
        article.status = "offline"
        await self.session.commit()
        second = await resolver.resolve(self.query(key))

        assert first.article is not None
        assert second.article is not None
        assert second.article.article_id == first.article.article_id

    async def test_version_bump_invalidates_cache(self) -> None:
        """内容版本递增后旧缓存键失效，重新回源读到下线结果。"""
        category = await self.create_help_category(suffix="cat")
        key = f"platform::::{self.ns.prefix}ver"
        article = await self.create_help_article(
            category_id=int(category.id), targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),))
        )
        cache = MemoryCacheRegion()
        resolver = self.resolver(cache)

        await resolver.resolve(self.query(key))
        article.status = "offline"
        await self.session.commit()
        await bump_content_version(cache, tenant=None)
        after_bump = await resolver.resolve(self.query(key))

        assert not after_bump.matched

    async def test_engine_registry_opener_reads_through_session_scope(self) -> None:
        """未注入会话开合口时按引擎注册表开会话（库键 → 既有真引擎，不自建引擎）。"""
        category = await self.create_help_category(suffix="cat")
        key = f"platform::::{self.ns.prefix}engine"
        article = await self.create_help_article(
            category_id=int(category.id), targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),))
        )
        resolver = DatabaseHelpContentResolver(
            engines=cast("EngineRegistry", ExistingEngineRouter(self.db.bind)),
            cache=MemoryCacheRegion(),
        )

        result = await resolver.resolve(self.query(key))

        assert result.article is not None
        assert result.article.article_id == int(article.id)

    async def test_cache_region_resolved_from_plugin(self) -> None:
        """未注入缓存时按配置解析 Region（本环境为进程内实现），命中后走缓存。"""
        category = await self.create_help_category(suffix="cat")
        key = f"platform::::{self.ns.prefix}plugin"
        article = await self.create_help_article(
            category_id=int(category.id), targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),))
        )
        resolver = DatabaseHelpContentResolver(session_opener=self._opener)

        first = await resolver.resolve(self.query(key))

        assert first.article is not None
        assert first.article.article_id == int(article.id)

    async def test_database_error_degrades_to_empty_result(self) -> None:
        """库异常降级为空结果（不阻断页面）。"""

        def broken() -> AbstractAsyncContextManager[DbSession]:
            """打开即失败的会话口。

            Raises:
                SQLAlchemyError: 恒抛（模拟库不可用）。
            """
            raise SQLAlchemyError("库不可用")

        resolver = DatabaseHelpContentResolver(session_opener=broken, cache=MemoryCacheRegion())

        result = await resolver.resolve(self.query(f"platform::::{self.ns.prefix}dberr"))

        assert not result.matched
        assert not result.categories

    async def test_business_error_degrades_to_empty_result(self) -> None:
        """业务异常（无租户上下文等）同样降级为空结果。"""

        def broken() -> AbstractAsyncContextManager[DbSession]:
            """打开即抛业务异常的会话口。

            Raises:
                BizError: 恒抛。
            """
            raise BizError(30001, "无租户上下文")

        resolver = DatabaseHelpContentResolver(session_opener=broken, cache=MemoryCacheRegion())

        result = await resolver.resolve(self.query(f"platform::::{self.ns.prefix}bizerr"))

        assert not result.matched
