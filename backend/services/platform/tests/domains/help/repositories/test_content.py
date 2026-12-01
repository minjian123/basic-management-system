"""帮助内容仓储（Kiwi 3130）：分类与路径映射、包登记、文章读写、目标占用、解析读面。"""

# pyright: reportPrivateUsage=false
# 理由：路径记忆（`_path_of`）是公共入口的分支之一（二次解析命中缓存），只能直调该辅助验证。

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import HelpPackageNotLoadedError
from bms_core.help.content import HelpAnchorCandidate, HelpContentQuery, HelpLevel
from bms_core.help.values import (
    ARTICLE_STATUS_DRAFT,
    ARTICLE_STATUS_OFFLINE,
    ARTICLE_STATUS_PUBLISHED,
    TARGET_TYPE_ACTION,
    TARGET_TYPE_GLOBAL,
)
from bms_core.models.platform.help import SysHelpCategory
from bms_platform.domains.help.repositories.content import HelpContentRepository
from tests_support.cases import PlatformTenantDbCase
from tests_support.help import seed_article, seed_package

pytestmark = pytest.mark.kiwi_id(3130)

_MISSING_ID = 9_000_000_000_000_000_001


def _query(*candidates: tuple[HelpLevel, str | None]) -> HelpContentQuery:
    """构造解析请求（候选有序）。

    Args:
        *candidates: （层级, 锚点）对。

    Returns:
        HelpContentQuery: 解析请求。
    """
    return HelpContentQuery(
        locale="zh-CN",
        candidates=ConcurrentStableFrozenList(
            HelpAnchorCandidate(level=level, help_key=key) for level, key in candidates
        ),
    )


class TestCategoryTree(PlatformTenantDbCase):
    """分类读面与路径映射。"""

    def repo(self) -> HelpContentRepository:
        """取仓储实例（本用例租户库会话）。

        Returns:
            HelpContentRepository: 仓储。
        """
        return HelpContentRepository(self.session)

    async def test_load_categories_skips_soft_deleted(self) -> None:
        """未软删分类按主键升序返回，软删行不参与。"""
        first = await self.create_help_category(suffix="root")
        removed = await self.create_help_category(suffix="gone")
        removed.soft_delete()
        await self.session.commit()

        rows = await self.repo().load_categories()

        ids = [int(item.id) for item in rows]
        assert int(first.id) in ids
        assert int(removed.id) not in ids
        assert ids == sorted(ids)

    async def test_build_path_map_nested(self) -> None:
        """父子链拼出「主键 → 根/叶路径」。"""
        root = await self.create_help_category(suffix="root")
        child = await self.create_help_category(suffix="child", parent_id=int(root.id))
        leaf = await self.create_help_category(suffix="leaf", parent_id=int(child.id))

        paths = self.repo().build_path_map(await self.repo().load_categories())

        assert paths[int(leaf.id)] == f"{root.name}/{child.name}/{leaf.name}"
        assert paths[int(root.id)] == root.name

    async def test_build_path_map_skips_broken_and_cyclic(self) -> None:
        """断链（父级缺失）与成环（互相指父）的分支不进映射。"""
        orphan = SysHelpCategory(parent_id=_MISSING_ID, name=self.ns.code("orphan"), sort=0, status="enabled")
        first = SysHelpCategory(parent_id=0, name=self.ns.code("cycle-a"), sort=0, status="enabled")
        self.session.add(orphan)
        self.session.add(first)
        await self.session.flush()
        second = SysHelpCategory(parent_id=int(first.id), name=self.ns.code("cycle-b"), sort=0, status="enabled")
        self.session.add(second)
        await self.session.flush()
        first.parent_id = int(second.id)
        await self.session.commit()

        paths = self.repo().build_path_map(await self.repo().load_categories())

        assert int(orphan.id) not in paths
        assert int(first.id) not in paths
        assert int(second.id) not in paths

    async def test_update_category_sort(self) -> None:
        """更新排序后落库生效。"""
        root = await self.create_help_category(suffix="sort", sort=1)

        await self.repo().update_category_sort(root, 9)
        await self.session.commit()
        reloaded = await self.session.get(SysHelpCategory, int(root.id), populate_existing=True)

        assert reloaded is not None
        assert int(reloaded.sort) == 9

    async def test_default_locale_uses_tenant_locale_list(self) -> None:
        """默认语言取自租户语言清单（初始化通道播种的 `zh-CN`）。"""
        assert await self.repo().default_locale() == "zh-CN"


class TestPackageRegistry(PlatformTenantDbCase):
    """包登记读写与状态迁移。"""

    def repo(self) -> HelpContentRepository:
        """取仓储实例。

        Returns:
            HelpContentRepository: 仓储。
        """
        return HelpContentRepository(self.session)

    async def test_create_and_load_packages(self) -> None:
        """新建包登记行后可按键取回（主键升序）。"""
        created = await self.repo().create_package(
            product_key=self.ns.code("pkg"),
            package_version="1.0.0",
            schema_version=1,
            checksum="sha256:" + "1" * 64,
            article_count=1,
            generated_at=datetime.now(UTC).replace(tzinfo=None),
        )
        await self.session.commit()

        rows = await self.repo().load_packages(self.ns.code("pkg"))

        assert [int(item.id) for item in rows] == [int(created.id)]
        assert str(rows[0].status) == "loaded"

    async def test_get_package_missing_raises(self) -> None:
        """取不存在的包登记行即 40012。"""
        with pytest.raises(HelpPackageNotLoadedError):
            await self.repo().get_package(_MISSING_ID)

    async def test_mark_loaded_restores_row(self) -> None:
        """恢复行会把校验和 / 文章数 / 生成时间 / 状态一次性刷新。"""
        row = await self.create_help_package(suffix="pkg", status="unloaded")
        generated = datetime(2026, 5, 6, 7, 8, 9)

        await self.repo().mark_package_loaded(
            row, checksum="sha256:" + "2" * 64, article_count=7, generated_at=generated
        )
        await self.session.commit()

        assert str(row.status) == "loaded"
        assert int(row.article_count) == 7
        assert row.generated_at == generated

    async def test_outdate_other_packages(self) -> None:
        """同产品其它已装载行置过期，当前行保持装载态。"""
        current = await self.create_help_package(suffix="pkg", version="2.0.0")
        older = await self.create_help_package(suffix="pkg", version="1.0.0")

        await self.repo().outdate_other_packages(self.ns.code("pkg"), int(current.id))
        await self.session.commit()

        assert str(current.status) == "loaded"
        assert str(older.status) == "outdated"

    async def test_unload_packages_marks_all_rows(self) -> None:
        """卸载把该产品全部包行置 unloaded 并返回受影响行。"""
        await self.create_help_package(suffix="pkg", version="1.0.0")
        await self.create_help_package(suffix="pkg", version="2.0.0")

        rows = await self.repo().unload_packages(self.ns.code("pkg"))
        await self.session.commit()

        assert len(rows) == 2
        assert {str(row.status) for row in rows} == {"unloaded"}

    async def test_load_package_articles_joins_version(self) -> None:
        """包来源文章带出所属包版本与产品键。"""
        package = await self.create_help_package(suffix="pkg", version="3.1.4")
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(
            category_id=int(category.id),
            package_id=int(package.id),
            source_key=self.ns.code("pkg").replace("-", "."),
            source="product",
        )

        records = await self.repo().load_package_articles(self.ns.code("pkg"))

        assert [int(item.article.id) for item in records] == [int(article.id)]
        assert records[0].package_version == "3.1.4"
        assert records[0].product_key == self.ns.code("pkg")


class TestArticleRows(PlatformTenantDbCase):
    """文章读写与目标 / 多语言替换。"""

    def repo(self) -> HelpContentRepository:
        """取仓储实例。

        Returns:
            HelpContentRepository: 仓储。
        """
        return HelpContentRepository(self.session)

    async def test_create_and_get_article(self) -> None:
        """新建包来源文章后可按键取回（含发布时间）。"""
        package = await self.create_help_package(suffix="pkg")
        category = await self.create_help_category(suffix="cat")

        row = await self.repo().create_article(
            category_id=int(category.id),
            title="标题",
            content="<p>正文</p>",
            status=ARTICLE_STATUS_PUBLISHED,
            is_top=True,
            source="product",
            package_id=int(package.id),
            source_key=self.ns.code("key").replace("-", "."),
            generated_by="manual",
            ai_model=None,
            reviewed_by=None,
        )
        await self.session.commit()

        loaded = await self.repo().get_article(int(row.id))

        assert loaded.id == row.id
        assert loaded.publish_at is not None

    async def test_get_article_missing_raises(self) -> None:
        """取不存在的文章即 40012（装载口径的不存在）。"""
        with pytest.raises(HelpPackageNotLoadedError):
            await self.repo().get_article(_MISSING_ID)

    async def test_update_article_sets_publish_at_once(self) -> None:
        """更新不会覆盖既有发布时间；草稿转发布时补写一次。"""
        package = await self.create_help_package(suffix="pkg")
        category = await self.create_help_category(suffix="cat")
        row = await self.repo().create_article(
            category_id=int(category.id),
            title="标题",
            content="<p>正文</p>",
            status=ARTICLE_STATUS_DRAFT,
            is_top=False,
            source="product",
            package_id=int(package.id),
            source_key=self.ns.code("key").replace("-", "."),
            generated_by="manual",
            ai_model=None,
            reviewed_by=None,
        )
        assert row.publish_at is None

        await self.repo().update_article(
            row,
            category_id=int(category.id),
            title="新标题",
            content="<p>新正文</p>",
            status=ARTICLE_STATUS_PUBLISHED,
            is_top=True,
            package_id=int(package.id),
            generated_by="manual",
            ai_model=None,
            reviewed_by=None,
        )
        first_publish = row.publish_at
        await self.repo().update_article(
            row,
            category_id=int(category.id),
            title="再改",
            content="<p>再改</p>",
            status=ARTICLE_STATUS_PUBLISHED,
            is_top=True,
            package_id=int(package.id),
            generated_by="manual",
            ai_model=None,
            reviewed_by=None,
        )
        await self.session.commit()

        assert first_publish is not None
        assert row.publish_at == first_publish
        assert str(row.title) == "再改"

    async def test_offline_article_is_idempotent(self) -> None:
        """已下架的文章再下架不重复落库。"""
        category = await self.create_help_category(suffix="cat")
        row = await self.create_help_article(category_id=int(category.id), status=ARTICLE_STATUS_OFFLINE)

        await self.repo().offline_article(row)

        assert str(row.status) == ARTICLE_STATUS_OFFLINE

    async def test_replace_targets_and_i18n(self) -> None:
        """目标与多语言整体替换：旧行软删、新集合插行。"""
        category = await self.create_help_category(suffix="cat")
        row = await self.create_help_article(
            category_id=int(category.id),
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_GLOBAL, ""),)),
            locales=ConcurrentStableFrozenList((("zh-CN", "标题", "<p>正文</p>"),)),
        )

        await self.repo().replace_targets(
            row_id := int(row.id), ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, "k"),))
        )
        await self.repo().replace_i18n(row_id, ConcurrentStableFrozenDict((("en-US", ("Title", "<p>body</p>")),)))
        await self.session.commit()

        targets = await self.repo().load_article_targets(ConcurrentStableList((row_id,)))
        texts = await self.repo().load_article_i18n(ConcurrentStableList((row_id,)))

        assert [item for item in targets[row_id]] == [(TARGET_TYPE_ACTION, "k")]
        assert list(texts[row_id]) == ["en-US"]
        assert texts[row_id]["en-US"] == ("Title", "<p>body</p>")

    async def test_loaders_skip_empty_input(self) -> None:
        """空主键集合直接返回空映射（不查库）。"""
        assert not await self.repo().load_article_targets(ConcurrentStableList())
        assert not await self.repo().load_article_i18n(ConcurrentStableList())


class TestTargetOccupancy(PlatformTenantDbCase):
    """目标占用归集（冲突检测输入）。"""

    def repo(self) -> HelpContentRepository:
        """取仓储实例。

        Returns:
            HelpContentRepository: 仓储。
        """
        return HelpContentRepository(self.session)

    async def test_occupancy_includes_package_and_tenant_sources(self) -> None:
        """包来源文章带出产品键与版本，租户自建文章两者为空串。"""
        package = await self.create_help_package(suffix="pkg", version="2.0.1")
        category = await self.create_help_category(suffix="cat")
        key = f"platform::::{self.ns.prefix}occ"
        packaged = await self.create_help_article(
            category_id=int(category.id),
            suffix="pkg-art",
            source="product",
            package_id=int(package.id),
            source_key=self.ns.code("pkg").replace("-", "."),
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )
        tenant = await self.create_help_article(
            category_id=int(category.id),
            suffix="tenant-art",
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )

        occupancy = await self.repo().load_target_occupancy(
            ConcurrentStableList(((TARGET_TYPE_ACTION, key), (TARGET_TYPE_ACTION, "platform::::absent")))
        )

        entries = {item.article_id: item for item in occupancy[(TARGET_TYPE_ACTION, key)]}
        assert set(entries) == {int(packaged.id), int(tenant.id)}
        assert entries[int(packaged.id)].product_key == self.ns.code("pkg")
        assert entries[int(packaged.id)].package_version == "2.0.1"
        assert entries[int(tenant.id)].product_key == ""

    async def test_occupancy_ignores_unpublished_and_unknown_pairs(self) -> None:
        """未发布文章不占目标；请求里没提到的目标键不进结果。"""
        category = await self.create_help_category(suffix="cat")
        key = f"platform::::{self.ns.prefix}draft"
        await self.create_help_article(
            category_id=int(category.id),
            status=ARTICLE_STATUS_DRAFT,
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )

        occupancy = await self.repo().load_target_occupancy(ConcurrentStableList(((TARGET_TYPE_ACTION, key),)))

        assert not occupancy
        assert not await self.repo().load_target_occupancy(ConcurrentStableList())


class TestResolve(PlatformTenantDbCase):
    """解析读面（五级候选 + 未命中兜底）。"""

    def repo(self) -> HelpContentRepository:
        """取仓储实例。

        Returns:
            HelpContentRepository: 仓储。
        """
        return HelpContentRepository(self.session)

    async def test_field_level_hit_with_related_and_chain(self) -> None:
        """命中字段级文章：带出正文、其余同锚点文章进相关内容、分类链路按根到叶给出路径。"""
        root = await self.create_help_category(suffix="root")
        leaf = await self.create_help_category(suffix="leaf", parent_id=int(root.id))
        key = f"prod:mod:form:field:{self.ns.prefix}"
        primary = await self.create_help_article(
            category_id=int(leaf.id),
            suffix="primary",
            targets=ConcurrentStableFrozenList((("field", key),)),
            locales=ConcurrentStableFrozenList((("zh-CN", "字段帮助", "<p>字段正文</p>"),)),
        )
        related = await self.create_help_article(
            category_id=int(leaf.id),
            suffix="related",
            targets=ConcurrentStableFrozenList((("field", key),)),
        )

        result = await self.repo().resolve(_query((HelpLevel.FIELD, key)))

        assert result.matched
        assert result.level is HelpLevel.FIELD
        assert result.help_key == key
        assert result.article is not None
        assert result.article.article_id == int(primary.id)
        assert result.article.title == "字段帮助"
        assert [item.article_id for item in result.related] == [int(related.id)]
        assert [item.path for item in result.categories] == [root.name, f"{root.name}/{leaf.name}"]

    async def test_source_priority_decides_primary(self) -> None:
        """同锚点按来源优先级取主文章（内建优先于租户自建）。"""
        category = await self.create_help_category(suffix="cat")
        key = f"platform::::{self.ns.prefix}prio"
        tenant = await self.create_help_article(
            category_id=int(category.id),
            suffix="tenant",
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )
        builtin = await self.create_help_article(
            category_id=int(category.id),
            suffix="builtin",
            source="builtin",
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )

        result = await self.repo().resolve(_query((HelpLevel.ACTION, key)))

        assert result.article is not None
        assert result.article.article_id == int(builtin.id)
        assert [item.article_id for item in result.related] == [int(tenant.id)]

    async def test_candidate_without_known_level_is_skipped(self) -> None:
        """未知层级候选直接跳过（向前兼容新增层级时的防御分支）。"""
        category = await self.create_help_category(suffix="cat")
        key = f"platform::::{self.ns.prefix}skip"
        await self.create_help_article(
            category_id=int(category.id),
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )
        unknown = HelpAnchorCandidate(level=cast("HelpLevel", "future_level"), help_key=key)

        result = await self.repo().resolve(
            HelpContentQuery(locale="zh-CN", candidates=ConcurrentStableFrozenList((unknown,)))
        )

        assert not result.matched

    async def test_miss_returns_top_categories(self) -> None:
        """未命中返回空结果与顶层启用分类（供前端打开分类列表，最多 50 条）。"""
        root = await self.create_help_category(suffix="root")
        await self.create_help_category(suffix="child", parent_id=int(root.id))

        result = await self.repo().resolve(_query((HelpLevel.MODULE, "prod:mod:::")))

        assert not result.matched
        assert result.level is None
        assert len(result.categories) <= 50
        assert all("/" not in item.path for item in result.categories)

    async def test_broken_chain_keeps_partial_categories(self) -> None:
        """分类链断在中间时只回已有部分（不抛错）。"""
        category = await self.create_help_category(suffix="solo")
        key = f"platform::::{self.ns.prefix}chain"
        await self.create_help_article(
            category_id=int(category.id),
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )
        category.parent_id = _MISSING_ID
        await self.session.commit()

        result = await self.repo().resolve(_query((HelpLevel.ACTION, key)))

        assert [item.name for item in result.categories] == [category.name]


class TestPathHelpers(PlatformTenantDbCase):
    """路径与文案归一的辅助分支（记忆命中 / 类型不符跳过 / 无文案回退）。"""

    async def test_path_of_reuses_resolved_cache(self) -> None:
        """同一分类二次解析命中记忆（不重复爬父链）。"""
        root = await self.create_help_category(suffix="root")
        child = await self.create_help_category(suffix="child", parent_id=int(root.id))
        repo = HelpContentRepository(self.session)
        categories = await repo.load_categories()
        by_id = ConcurrentStableDict((int(row.id), row) for row in categories)
        resolved: ConcurrentStableDict[int, str] = ConcurrentStableDict()

        first = repo._path_of(child, by_id, resolved)
        second = repo._path_of(child, by_id, resolved)

        assert first == f"{root.name}/{child.name}"
        assert second == first

    async def test_occupancy_skips_pairs_not_requested(self) -> None:
        """同一锚点键但类型不在请求清单内时跳过（不误判为占用）。"""
        category = await self.create_help_category(suffix="cat")
        key = f"{self.ns.prefix}-shared-key"
        await self.create_help_article(
            category_id=int(category.id),
            targets=ConcurrentStableFrozenList((("field", key),)),
        )

        occupancy = await HelpContentRepository(self.session).load_target_occupancy(
            ConcurrentStableList((("action", key),))
        )

        assert not occupancy

    async def test_resolve_article_without_locales_uses_snapshot(self) -> None:
        """文章没有多语言行时用主表快照（文案回退最后一级）。"""
        category = await self.create_help_category(suffix="cat")
        key = f"platform::::{self.ns.prefix}noloc"
        row = await HelpContentRepository(self.session).create_article(
            category_id=int(category.id),
            title="快照标题",
            content="<p>快照正文</p>",
            status=ARTICLE_STATUS_PUBLISHED,
            is_top=False,
            source="product",
            package_id=0,
            source_key=self.ns.code("noloc").replace("-", "."),
            generated_by="manual",
            ai_model=None,
            reviewed_by=None,
        )
        await HelpContentRepository(self.session).replace_targets(
            int(row.id), ConcurrentStableFrozenList((("action", key),))
        )
        await self.session.commit()

        result = await HelpContentRepository(self.session).resolve(_query((HelpLevel.ACTION, key)))

        assert result.article is not None
        assert result.article.title == "快照标题"
        assert result.article.content == "<p>快照正文</p>"

    async def test_cast_mapping_normalizes_plain_dict_and_others(self) -> None:
        """文案映射归一：插入序字典原样、普通字典转插入序、其它类型给空映射。"""
        from bms_platform.domains.help.repositories.content import cast_mapping

        plain = cast_mapping({"title": "标题", "content": "<p>正文</p>"})
        other = cast_mapping(42)
        stable = cast_mapping(ConcurrentStableDict({"title": "标题"}))

        assert plain["title"] == "标题"
        assert not other
        assert stable["title"] == "标题"


class TestVersionKey(PlatformTenantDbCase):
    """包版本排序键（非法 / 空版本按文档口径排在合法版本之后）。"""

    async def test_invalid_version_sorts_last(self) -> None:
        """同来源下按包版本升序取主：非法版本键排最后，合法版本胜出。"""
        category = await self.create_help_category(suffix="cat")
        bad_package = await seed_package(self.session, product_key=self.ns.code("badpkg"), version="oops")
        good_package = await seed_package(self.session, product_key=self.ns.code("goodpkg"), version="1.0.0")
        key = f"platform::::{self.ns.prefix}ver"
        bad = await seed_article(
            self.session,
            category_id=int(category.id),
            title="坏版本",
            source="product",
            package_id=int(bad_package.id),
            source_key=self.ns.code("badart").replace("-", "."),
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )
        good = await seed_article(
            self.session,
            category_id=int(category.id),
            title="好版本",
            source="product",
            package_id=int(good_package.id),
            source_key=self.ns.code("goodart").replace("-", "."),
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )

        result = await HelpContentRepository(self.session).resolve(_query((HelpLevel.ACTION, key)))

        assert result.article is not None
        assert result.article.article_id == int(good.id)
        assert [item.article_id for item in result.related] == [int(bad.id)]
