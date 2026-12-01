"""帮助包装载服务（Kiwi 3134）：版本冲突、计划四态、覆盖与冲突跳过、下线与卸载。"""

# pyright: reportPrivateUsage=false
# 理由：装载 / 卸载的内部仓储（`_repo`）是验证「计划落地结果」的最短路径，服务未另开只读出口。

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import (
    HelpAnchorUnresolvedError,
    HelpCategoryPathUnresolvedError,
    HelpPackageInvalidError,
    HelpPackageNotLoadedError,
    HelpPackageVersionConflictError,
)
from bms_core.help.anchors import HelpAnchorKind
from bms_core.help.values import (
    ARTICLE_STATUS_OFFLINE,
    ARTICLE_STATUS_PUBLISHED,
    TARGET_TYPE_ACTION,
    TARGET_TYPE_GLOBAL,
)
from bms_core.models.platform.help import SysHelpArticle, SysHelpCategory
from bms_platform.domains.help import package_spec
from bms_platform.domains.help.services.package import HelpPackageService
from tests_support.cases import PlatformTenantDbCase
from tests_support.help import seed_article, seed_package

pytestmark = pytest.mark.kiwi_id(3134)


class _PackCase(PlatformTenantDbCase):
    """装载 / 卸载用例共用：造包、算锚点、执行装载。

    为什么每篇包内文章都用**本用例独占的动作码锚点**：包内多篇文章不能指向同一目标，
    而 `global` 目标在并行档下会被别的用例的已发布文章占用（跨产品同优先级即冲突），
    用命名空间派生的动作码锚点才能既满足包内唯一、又与他人无交集。
    """

    def product(self) -> str:
        """本用例的产品键（命名空间派生，形态合法）。

        Returns:
            str: 产品键。
        """
        return f"{self.ns.prefix}p"

    def action_key(self, suffix: str = "a") -> str:
        """本用例的动作码锚点。

        Args:
            suffix: 锚点后缀。

        Returns:
            str: 五段式锚点。
        """
        return f"platform::::{self.ns.prefix}{suffix}"

    def category_path(self) -> str:
        """本用例的分类路径（命名空间派生，不与他人共享）。

        Returns:
            str: 分类路径。
        """
        return self.ns.code("cat")

    def article(
        self,
        *,
        suffix: str = "art1",
        category: str | None = None,
        status: str = ARTICLE_STATUS_PUBLISHED,
        target: tuple[str, str] | None = None,
        locales: ConcurrentStableDict[str, str] | None = None,
        is_top: bool = False,
    ) -> Any:
        """构造一篇文章声明（缺省目标为本用例独占动作码锚点）。

        Args:
            suffix: 包内稳定键后缀。
            category: 分类路径。
            status: 状态。
            target: 目标（None 取动作码锚点）。
            locales: 语言 → 标题（None 为默认中文）。
            is_top: 是否置顶。

        Returns:
            Any: 文章声明映射。
        """
        texts = locales or ConcurrentStableDict({"zh-CN": f"标题-{suffix}"})
        resolved = target or (TARGET_TYPE_ACTION, self.action_key(suffix))
        return {
            "source_key": f"{self.product()}.{suffix}",
            "title": f"标题-{suffix}",
            "category_path": category or self.category_path(),
            "status": status,
            "is_top": is_top,
            "targets": [{"type": resolved[0], "key": resolved[1]}],
            "locales": {code: {"title": title, "content": f"<p>{title}</p>"} for code, title in texts.items()},
            "provenance": {"author": "manual"},
        }

    def spec(
        self,
        *,
        name: str = "pkg",
        version: str = "1.0.0",
        categories: ConcurrentStableList[tuple[str, int]] | None = None,
        articles: ConcurrentStableList[Any] | None = None,
    ) -> Any:
        """在临时目录造一个帮助包并解析成规格。

        Args:
            name: 包目录名。
            version: 包版本。
            categories: 分类路径与排序。
            articles: 文章声明。

        Returns:
            Any: 包规格。
        """
        root: Path = self.workdir / name
        root.mkdir(parents=True, exist_ok=True)
        declared = categories or ConcurrentStableList(((self.category_path(), 1),))
        declared_articles = articles or ConcurrentStableList((self.article(),))
        manifest = {
            "schema_version": 1,
            "product_key": self.product(),
            "package_version": version,
            "checksum": "sha256:" + "0" * 64,
            "includes": {"articles": [f"articles/{index}.yaml" for index in range(len(declared_articles))]},
            "categories": [{"path": path, "sort": sort} for path, sort in declared],
        }
        (root / "package.yaml").write_text(
            yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        (root / "articles").mkdir(exist_ok=True)
        for index, article in enumerate(declared_articles):
            (root / "articles" / f"{index}.yaml").write_text(
                yaml.safe_dump(article, allow_unicode=True, sort_keys=False), encoding="utf-8"
            )
        package_spec.write_checksum(root)
        return package_spec.load_package(root)

    def anchors_of(self, spec: Any) -> ConcurrentStableDict[str, HelpAnchorKind]:
        """按规格里的目标算出锚点清单（`global` 不参与）。

        Args:
            spec: 包规格。

        Returns:
            ConcurrentStableDict[str, HelpAnchorKind]: 锚点 → 节点类型。
        """
        keys = ConcurrentStableList(
            target.target_key
            for article in spec.articles
            for target in article.targets
            if target.target_type != TARGET_TYPE_GLOBAL
        )
        return ConcurrentStableDict((key, HelpAnchorKind.ACTION) for key in keys)

    async def load(
        self,
        service: HelpPackageService,
        spec: Any,
        *,
        apply: bool = True,
        lenient: bool = False,
    ) -> Any:
        """按规格的锚点装载（计数与落库同服务入口）。

        Args:
            service: 装载服务。
            spec: 包规格。
            apply: 是否写库。
            lenient: 是否宽松模式。

        Returns:
            Any: 装载结果。
        """
        return await service.load(spec, anchors=self.anchors_of(spec), apply=apply, lenient=lenient)


class TestPlanner(_PackCase):
    """装载计划：四类动作、覆盖与冲突跳过、包内下线。"""

    async def test_created_then_unchanged(self) -> None:
        """首装为 created 并落库；同版本同校验和再装为 unchanged 且计数为零。"""
        service = HelpPackageService(self.session)
        spec = self.spec()

        first = await self.load(service, spec)
        await self.session.commit()
        second = await self.load(service, spec)
        await self.session.commit()

        assert first.package_action == "created"
        assert first.counts.articles_new == 1
        assert first.counts.categories_created == 1
        assert second.package_action == "unchanged"
        assert second.counts.articles_new == 0
        assert second.counts.articles_unchanged == 0

    async def test_dry_run_writes_nothing(self) -> None:
        """预演只给计数，不落包登记与文章。"""
        service = HelpPackageService(self.session)
        spec = self.spec()

        outcome = await self.load(service, spec, apply=False)

        assert outcome.applied is False
        assert outcome.counts.articles_new == 1
        assert not await service._repo.load_packages(self.product())

    async def test_same_version_different_checksum_rejected(self) -> None:
        """同版本不同校验和即 40011（防止内容偷换）。"""
        service = HelpPackageService(self.session)
        await self.load(service, self.spec())
        await self.session.commit()
        changed = self.spec(name="pkg2", articles=ConcurrentStableList((self.article(suffix="art2"),)))

        with pytest.raises(HelpPackageVersionConflictError):
            await self.load(service, changed)

    async def test_downgrade_rejected(self) -> None:
        """装载低版本即 40011。"""
        service = HelpPackageService(self.session)
        await self.load(service, self.spec(version="2.0.0"))
        await self.session.commit()

        with pytest.raises(HelpPackageVersionConflictError):
            await self.load(service, self.spec(name="pkg-old", version="1.0.0"))

    async def test_upgrade_marks_previous_outdated(self) -> None:
        """升级把旧版本置过期，包状态迁移为 upgraded。"""
        service = HelpPackageService(self.session)
        await self.load(service, self.spec())
        await self.session.commit()

        outcome = await self.load(service, self.spec(name="pkg2", version="2.0.0"))
        await self.session.commit()
        rows = await service._repo.load_packages(self.product())

        assert outcome.package_action == "upgraded"
        statuses = {str(row.package_version): str(row.status) for row in rows}
        assert statuses["1.0.0"] == "outdated"
        assert statuses["2.0.0"] == "loaded"

    async def test_restored_after_unload(self) -> None:
        """卸载后重装同版本同校验和即为 restored。"""
        service = HelpPackageService(self.session)
        await self.load(service, self.spec())
        await self.session.commit()
        await service.unload(self.product(), apply=True)
        await self.session.commit()

        outcome = await self.load(service, self.spec())
        await self.session.commit()
        rows = await service._repo.load_packages(self.product())

        assert outcome.package_action == "restored"
        assert all(str(row.status) == "loaded" for row in rows)

    async def test_removed_article_is_offlined(self) -> None:
        """包内移除的文章只置下架（不物理删），计数记为下线。"""
        service = HelpPackageService(self.session)
        keep = self.article(suffix="keep")
        drop = self.article(suffix="drop")
        first_spec = self.spec(articles=ConcurrentStableList((keep, drop)))
        await self.load(service, first_spec)
        await self.session.commit()

        outcome = await self.load(
            service, self.spec(name="pkg2", version="2.0.0", articles=ConcurrentStableList((keep,)))
        )
        await self.session.commit()
        records = await service._repo.load_package_articles(self.product())
        dropped = next(item for item in records if item.article.source_key == f"{self.product()}.drop")

        assert outcome.counts.articles_offline == 1
        assert str(dropped.article.status) == ARTICLE_STATUS_OFFLINE

    async def test_local_override_article_is_skipped(self) -> None:
        """租户本地编辑过的包来源文章，升级时跳过不覆盖。"""
        service = HelpPackageService(self.session)
        await self.load(service, self.spec())
        await self.session.commit()
        records = await service._repo.load_package_articles(self.product())
        records[0].article.local_override = True
        records[0].article.title = "本地改过"
        await self.session.commit()

        outcome = await self.load(
            service, self.spec(name="pkg2", version="2.0.0", articles=ConcurrentStableList((self.article(),)))
        )
        await self.session.commit()
        reloaded = await self.session.get(SysHelpArticle, int(records[0].article.id), populate_existing=True)

        assert outcome.counts.articles_skipped_override == 1
        assert reloaded is not None
        assert str(reloaded.title) == "本地改过"

    async def test_target_conflict_with_higher_priority_article(self) -> None:
        """目标已被更高优先级来源（平台内建）的已发布文章占用时跳过装载。"""
        service = HelpPackageService(self.session)
        key = self.action_key("taken")
        category = await self.create_help_category(suffix="cat")
        await self.create_help_article(
            category_id=int(category.id),
            source="builtin",
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )
        spec = self.spec(articles=ConcurrentStableList((self.article(target=(TARGET_TYPE_ACTION, key)),)))

        outcome = await self.load(service, spec)

        assert outcome.counts.articles_skipped_conflict == 1
        assert outcome.counts.articles_new == 0

    async def test_category_parent_unresolved(self) -> None:
        """分类父级既不在包内也不在租户既有分类里即 40013。"""
        service = HelpPackageService(self.session)
        missing = f"{self.ns.code('absent')}/{self.ns.code('child')}"
        spec = self.spec(
            categories=ConcurrentStableList(((missing, 1),)),
            articles=ConcurrentStableList((self.article(category=missing),)),
        )

        with pytest.raises(HelpCategoryPathUnresolvedError):
            await self.load(service, spec, apply=False)

    async def test_missing_default_locale_rejected(self) -> None:
        """文章缺租户默认语言即 40009（严格模式）。"""
        service = HelpPackageService(self.session)
        english = self.article(suffix="en", locales=ConcurrentStableDict({"en-US": "English"}))
        spec = self.spec(articles=ConcurrentStableList((english,)))

        with pytest.raises(HelpPackageInvalidError):
            await self.load(service, spec, apply=False)

    async def test_lenient_skips_all_articles_rejected(self) -> None:
        """宽松模式过滤后一篇不剩即拒收（避免误下线全部文章）。"""
        service = HelpPackageService(self.session)
        english = self.article(suffix="en", locales=ConcurrentStableDict({"en-US": "English"}))
        spec = self.spec(articles=ConcurrentStableList((english,)))

        with pytest.raises(HelpPackageInvalidError):
            await self.load(service, spec, apply=False, lenient=True)

    async def test_unresolvable_anchor_rejected(self) -> None:
        """严格模式下目标锚点不存在即 40008。"""
        service = HelpPackageService(self.session)
        key = self.action_key("absent")
        spec = self.spec(articles=ConcurrentStableList((self.article(target=(TARGET_TYPE_ACTION, key)),)))
        anchors: ConcurrentStableDict[str, HelpAnchorKind] = ConcurrentStableDict()

        with pytest.raises(HelpAnchorUnresolvedError):
            await service.load(spec, anchors=anchors, apply=False, lenient=False)

    async def test_category_sort_updated(self) -> None:
        """租户既有分类只更新排序，不重建（计数记为更新）。"""
        service = HelpPackageService(self.session)
        existing = await self.create_help_category(suffix="cat", sort=5)
        spec = self.spec(
            categories=ConcurrentStableList(((existing.name, 9),)),
            articles=ConcurrentStableList((self.article(category=existing.name),)),
        )

        outcome = await self.load(service, spec)
        await self.session.commit()
        reloaded = await self.session.get(SysHelpCategory, int(existing.id), populate_existing=True)

        assert outcome.counts.categories_updated == 1
        assert reloaded is not None
        assert int(reloaded.sort) == 9


class TestPlanEdges(_PackCase):
    """计划器的边角分支：更新计数 / 目标迁移 / 本地覆盖不变 / 更新期冲突 / 来源键归集。"""

    async def test_changed_article_is_updated(self) -> None:
        """同来源键内容变化即计入更新（标题与多语言同时改写）。"""
        service = HelpPackageService(self.session)
        await self.load(service, self.spec())
        await self.session.commit()

        outcome = await self.load(
            service,
            self.spec(
                name="pkg2",
                version="2.0.0",
                articles=ConcurrentStableList((self.article(locales=ConcurrentStableDict({"zh-CN": "改过的标题"})),)),
            ),
        )
        await self.session.commit()
        records = await service._repo.load_package_articles(self.product())

        assert outcome.counts.articles_updated == 1
        assert str(records[0].article.title) == "改过的标题"

    async def test_target_moves_to_another_article(self) -> None:
        """目标从被下线的文章挪到新文章时不判冲突（下线文章不参与占用）。"""
        service = HelpPackageService(self.session)
        first_target = self.action_key("first")
        await self.load(
            service,
            self.spec(
                articles=ConcurrentStableList((self.article(suffix="art1", target=(TARGET_TYPE_ACTION, first_target)),))
            ),
        )
        await self.session.commit()

        outcome = await self.load(
            service,
            self.spec(
                name="pkg2",
                version="2.0.0",
                articles=ConcurrentStableList(
                    (self.article(suffix="art2", target=(TARGET_TYPE_ACTION, first_target)),)
                ),
            ),
        )
        await self.session.commit()

        assert outcome.counts.articles_new == 1
        assert outcome.counts.articles_offline == 1
        assert outcome.counts.articles_skipped_conflict == 0

    async def test_local_override_unchanged_still_counts_unchanged(self) -> None:
        """本地覆盖但内容与包内一致时计入「不变」（不误报跳过）。"""
        service = HelpPackageService(self.session)
        await self.load(service, self.spec())
        await self.session.commit()
        records = await service._repo.load_package_articles(self.product())
        records[0].article.local_override = True
        await self.session.commit()

        outcome = await self.load(service, self.spec(name="pkg2", version="2.0.0"))

        assert outcome.counts.articles_unchanged == 1
        assert outcome.counts.articles_skipped_override == 0

    async def test_update_path_conflict_skipped(self) -> None:
        """已有包来源文章的目标被更高优先级文章占用时，更新也跳过。"""
        service = HelpPackageService(self.session)
        key = self.action_key("contested")
        await self.load(
            service, self.spec(articles=ConcurrentStableList((self.article(target=(TARGET_TYPE_ACTION, key)),)))
        )
        await self.session.commit()
        category = await self.create_help_category(suffix="cat")
        await self.create_help_article(
            category_id=int(category.id),
            source="builtin",
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )

        outcome = await self.load(
            service,
            self.spec(
                name="pkg2",
                version="2.0.0",
                articles=ConcurrentStableList((self.article(target=(TARGET_TYPE_ACTION, key)),)),
            ),
        )

        assert outcome.counts.articles_skipped_conflict == 1

    async def test_records_without_source_key_are_ignored(self) -> None:
        """无来源键的包来源文章不参与归集（避免与自建文章互撞）。"""
        service = HelpPackageService(self.session)
        category = await self.create_help_category(suffix="cat")
        package = await seed_package(self.session, product_key=self.product(), version="0.9.0")
        await self.create_help_article(
            category_id=int(category.id),
            suffix="noskey",
            source="product",
            package_id=int(package.id),
            source_key=None,
        )

        outcome = await self.load(service, self.spec())

        assert outcome.counts.articles_new == 1
        assert outcome.counts.articles_offline == 0

    async def test_highest_version_wins_for_same_source_key(self) -> None:
        """同来源键存在多个包版本行时取最高版本那一行（低版本行不参与冲突判定）。"""
        service = HelpPackageService(self.session)
        source_key = f"{self.product()}.dup"
        new_package = await seed_package(self.session, product_key=self.product(), version="2.0.0")
        old_package = await seed_package(self.session, product_key=self.product(), version="1.0.0", status="outdated")
        category = await self.create_help_category(suffix="cat")
        key = self.action_key("dup")
        for package, suffix in ((new_package, "new"), (old_package, "old")):
            await seed_article(
                self.session,
                category_id=int(category.id),
                title=f"标题-{suffix}",
                source="product",
                package_id=int(package.id),
                source_key=source_key,
                targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
            )

        outcome = await self.load(
            service,
            self.spec(
                name="pkg3",
                version="3.0.0",
                articles=ConcurrentStableList((self.article(suffix="dup", target=(TARGET_TYPE_ACTION, key)),)),
            ),
        )

        assert outcome.counts.articles_updated == 1
        assert outcome.counts.articles_new == 0

    async def test_targets_change_counts_as_updated(self) -> None:
        """仅目标变化也算更新（目标集合参与差异判定）。"""
        service = HelpPackageService(self.session)
        first_key = self.action_key("t1")
        second_key = self.action_key("t2")
        await self.load(
            service,
            self.spec(articles=ConcurrentStableList((self.article(target=(TARGET_TYPE_ACTION, first_key)),))),
        )
        await self.session.commit()

        outcome = await self.load(
            service,
            self.spec(
                name="pkg2",
                version="2.0.0",
                articles=ConcurrentStableList((self.article(target=(TARGET_TYPE_ACTION, second_key)),)),
            ),
        )

        assert outcome.counts.articles_updated == 1

    async def test_same_priority_other_product_conflict(self) -> None:
        """同为产品包但来自别的产品时判冲突（同优先级跨产品不互相覆盖）。"""
        service = HelpPackageService(self.session)
        key = self.action_key("cross")
        other_product = f"{self.ns.prefix}other"
        package = await seed_package(self.session, product_key=other_product)
        category = await self.create_help_category(suffix="cat")
        await seed_article(
            self.session,
            category_id=int(category.id),
            title="别家产品",
            source="product",
            package_id=int(package.id),
            source_key=f"{other_product}.art",
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )

        outcome = await self.load(
            service, self.spec(articles=ConcurrentStableList((self.article(target=(TARGET_TYPE_ACTION, key)),)))
        )

        assert outcome.counts.articles_skipped_conflict == 1

    async def test_same_product_other_source_key_takes_over_target(self) -> None:
        """同产品内换了来源键接管同一目标：旧篇下线、新篇装载（不算冲突）。"""
        service = HelpPackageService(self.session)
        key = self.action_key("inner")
        package = await seed_package(self.session, product_key=self.product(), version="0.9.0")
        category = await self.create_help_category(suffix="cat")
        await seed_article(
            self.session,
            category_id=int(category.id),
            title="包内另一篇",
            source="product",
            package_id=int(package.id),
            source_key=f"{self.product()}.occupied",
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )

        outcome = await self.load(
            service, self.spec(articles=ConcurrentStableList((self.article(target=(TARGET_TYPE_ACTION, key)),)))
        )

        assert outcome.counts.articles_new == 1
        assert outcome.counts.articles_offline == 1
        assert outcome.counts.articles_skipped_conflict == 0


class TestUnload(_PackCase):
    """卸载：未装载拒绝、预演计数与实跑。"""

    async def test_unload_not_loaded_rejected(self) -> None:
        """产品没有任何包登记行即 40012。"""
        with pytest.raises(HelpPackageNotLoadedError):
            await HelpPackageService(self.session).unload(self.product(), apply=False)

    async def test_unload_dry_run_then_apply(self) -> None:
        """预演只给计数；实跑把文章下线并把包行置卸载。"""
        service = HelpPackageService(self.session)
        await self.load(service, self.spec())
        await self.session.commit()

        dry = await service.unload(self.product(), apply=False)
        applied = await service.unload(self.product(), apply=True)
        await self.session.commit()
        rows = await service._repo.load_packages(self.product())
        records = await service._repo.load_package_articles(self.product())

        assert dry.applied is False
        assert dry.counts.articles_offline == 1
        assert dry.counts.packages_unloaded == 1
        assert applied.applied is True
        assert all(str(row.status) == "unloaded" for row in rows)
        assert [str(item.article.status) for item in records] == [ARTICLE_STATUS_OFFLINE]

    async def test_second_unload_counts_unchanged(self) -> None:
        """已下线的文章再卸载计入「不变」。"""
        service = HelpPackageService(self.session)
        await self.load(service, self.spec())
        await self.session.commit()
        await service.unload(self.product(), apply=True)
        await self.session.commit()

        again = await service.unload(self.product(), apply=True)

        assert again.counts.articles_offline == 0
        assert again.counts.articles_unchanged == 1
