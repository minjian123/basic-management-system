"""帮助元数据导入服务（`help-meta`）：按 `source_key` upsert 文章元数据。

- 元数据由表格导入维护（分类 / 标题 / 锚点 / 状态 / 置顶），正文不在此处写入；
- 命中既有行（任意来源）即更新元数据并置 `metadata_locked=true`；未命中则建 `tenant` 占位行，
  本体正文留空，由内容包装载按同键接管并补齐；
- 正文 / 多语言正文的更新只发生在包装载侧（`update_article_content_only`）。
"""

from __future__ import annotations

from bms_core.cache.base import CacheRegion
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.context import get_current_tenant
from bms_core.core.objects import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.help.anchors import HelpAnchorKind
from bms_core.help.cache import bump_content_version
from bms_core.models.platform.help import SysHelpArticle
from bms_core.repositories.help_anchor import load_help_anchor_kinds
from bms_platform.domains.help.repositories.content import HelpContentRepository

__all__ = ["HelpImportService"]


class HelpImportService(BaseFrameworkObject):
    """帮助元数据导入服务（租户库写 + 平台库锚点只读）。"""

    def __init__(
        self,
        *,
        session: DbSession,
        platform_session: DbSession,
        cache: CacheRegion,
        audit: object | None = None,
    ) -> None:
        """初始化。

        Args:
            session: 租户库会话（帮助内容表）。
            platform_session: 平台库会话（锚点清单只读）。
            cache: 缓存域（写后递增内容版本）。
            audit: 审计捕获器（本服务不额外留痕，保留参数位）。
        """
        self._session = session
        self._platform_session = platform_session
        self._cache = cache
        self._audit = audit
        self._repo = HelpContentRepository(session)

    async def category_paths(self) -> ConcurrentStableFrozenDict[str, int]:
        """取「分类路径 → 分类主键」。

        Returns:
            ConcurrentStableFrozenDict[str, int]: 路径 → 主键。
        """
        categories = await self._repo.load_categories()
        id_to_path = self._repo.build_path_map(categories)
        return ConcurrentStableFrozenDict[str, int]((path, model_id) for model_id, path in id_to_path.items())

    async def load_articles(
        self, source_keys: ConcurrentStableList[str]
    ) -> ConcurrentStableFrozenDict[str, SysHelpArticle]:
        """按稳定键取既有文章（包来源优先于租户占位行）。

        Args:
            source_keys: 稳定键集合。

        Returns:
            ConcurrentStableFrozenDict[str, SysHelpArticle]: 稳定键 → 文章行。
        """
        rows = await self._repo.list_by_source_keys(source_keys)
        selected = ConcurrentStableDict[str, SysHelpArticle]()
        for row in rows:
            key = str(row.source_key or "")
            if not key:  # pragma: no cover - 查询按 source_key IN 过滤，空键不会出现在结果里
                continue
            current = selected.get(key)
            if current is None or int(row.package_id or 0) > int(current.package_id or 0):
                selected.set(key, row)
        return ConcurrentStableFrozenDict[str, SysHelpArticle](selected)

    async def load_anchors(self) -> ConcurrentStableFrozenDict[str, HelpAnchorKind]:
        """取「锚点值 → 节点类型」。

        Returns:
            ConcurrentStableFrozenDict[str, HelpAnchorKind]: 锚点映射。
        """
        return await load_help_anchor_kinds(self._platform_session)

    async def upsert_meta(
        self,
        *,
        source_key: str,
        category_id: int,
        title: str,
        titles: ConcurrentStableDict[str, str],
        status: str,
        is_top: bool,
        targets: ConcurrentStableFrozenList[tuple[str, str]],
        author_id: int | None,
    ) -> SysHelpArticle:
        """按稳定键 upsert 文章元数据（正文不动）。

        Args:
            source_key: 包内稳定键。
            category_id: 分类主键。
            title: 默认语言标题。
            titles: 语言 → 标题（用于多语言附表）。
            status: 状态（draft / offline）。
            is_top: 是否置顶。
            targets: 目标（类型, 键）清单。
            author_id: 导入人。

        Returns:
            SysHelpArticle: 写入后的文章行。
        """
        existing = await self._load_one(source_key)
        if existing is None:
            row = await self._repo.create_import_article(
                category_id=category_id,
                title=title,
                status=status,
                is_top=is_top,
                source_key=source_key,
                author_id=author_id,
            )
        else:
            await self._repo.update_import_meta(
                existing,
                category_id=category_id,
                title=title,
                status=status,
                is_top=is_top,
            )
            row = existing
        await self._repo.replace_targets(int(row.id), targets)
        await self._repo.merge_i18n_titles(int(row.id), titles)
        await bump_content_version(self._cache, tenant=get_current_tenant())
        return row

    async def _load_one(self, source_key: str) -> SysHelpArticle | None:
        """按稳定键取单行（包来源优先）。

        Args:
            source_key: 包内稳定键。

        Returns:
            SysHelpArticle | None: 命中行。
        """
        rows = await self.load_articles(ConcurrentStableList((source_key,)))
        return rows.get(source_key)
