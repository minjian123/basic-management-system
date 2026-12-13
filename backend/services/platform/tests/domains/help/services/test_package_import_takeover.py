"""帮助包装载接管导入占位行（16-5）：只补正文、保留导入元数据。"""

# pyright: reportPrivateUsage=false
# 理由：`_repo` 是装载结果的唯一只读出口；占位行经 `HelpContentRepository` 直接造数（不建结构）。

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.help.anchors import HelpAnchorKind
from bms_core.help.values import (
    ARTICLE_SOURCE_PRODUCT,
    ARTICLE_STATUS_DRAFT,
    ARTICLE_STATUS_PUBLISHED,
    TARGET_TYPE_ACTION,
)
from bms_core.models.platform.help import SysHelpArticle, SysHelpArticleI18n
from bms_platform.domains.help import package_spec
from bms_platform.domains.help.package_spec import HelpPackageSpec
from bms_platform.domains.help.repositories.content import HelpContentRepository
from bms_platform.domains.help.services.package import HelpPackageService
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3537)


class _TakeoverCase(PlatformTenantDbCase):
    """占位行接管用例：造包规格、占位行并装载。"""

    def product(self) -> str:
        """本用例产品键。"""
        return f"{self.ns.prefix}p"

    def action_key(self, suffix: str = "a") -> str:
        """本用例动作锚点。"""
        return f"platform::::{self.ns.prefix}{suffix}"

    def category_path(self) -> str:
        """本用例分类路径（两级）。"""
        return f"{self.ns.code('cat')}/sub"

    def article_spec(self, *, source_key: str, content: str = "<p>包正文</p>") -> ConcurrentStableDict[str, object]:
        """包内文章声明（正文由包提供）。"""
        return ConcurrentStableDict[str, object](
            {
                "source_key": source_key,
                "title": "包标题",
                "category_path": self.category_path(),
                "status": ARTICLE_STATUS_PUBLISHED,
                "is_top": False,
                "targets": [{"type": TARGET_TYPE_ACTION, "key": self.action_key()}],
                "locales": {"zh-CN": {"title": "包标题", "content": content}},
                "provenance": {"author": "manual"},
            }
        )

    def build_spec(self, *, source_key: str, version: str = "1.0.0", content: str = "<p>包正文</p>") -> HelpPackageSpec:
        """在临时目录造包并解析成规格。"""
        root: Path = self.workdir / f"pkg-{version}"
        root.mkdir(parents=True, exist_ok=True)
        (root / "articles").mkdir(exist_ok=True)
        manifest = {
            "schema_version": 1,
            "product_key": self.product(),
            "package_version": version,
            "checksum": "sha256:" + "0" * 64,
            "includes": {"articles": ["articles/0.yaml"]},
            "categories": [{"path": self.category_path(), "sort": 1}],
        }
        (root / "package.yaml").write_text(
            yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        (root / "articles" / "0.yaml").write_text(
            yaml.safe_dump(
                json.loads(json.dumps(self.article_spec(source_key=source_key, content=content), default=dict)),
                allow_unicode=True,
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        package_spec.write_checksum(root)
        return package_spec.load_package(root)

    async def seed_category(self) -> int:
        """逐级造分类，返回末端主键。"""
        repo = HelpContentRepository(self.session)
        parent_id = 0
        for name in self.category_path().split("/"):
            row = await repo.create_category(name=name, parent_id=parent_id, sort=0)
            parent_id = int(row.id)
        await self.session.flush()
        return parent_id

    async def seed_placeholder(self, *, source_key: str, category_id: int) -> SysHelpArticle:
        """造导入占位行（元数据锁定、正文空、挂同一锚点）。"""
        repo = HelpContentRepository(self.session)
        row = await repo.create_import_article(
            category_id=category_id,
            title="导入标题",
            status=ARTICLE_STATUS_DRAFT,
            is_top=True,
            source_key=source_key,
            author_id=int(self.ns.prefix[1:], 16) + 1,
        )
        await repo.replace_targets(
            int(row.id),
            ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, self.action_key()),)),
        )
        await repo.merge_i18n_titles(int(row.id), ConcurrentStableDict({"zh-CN": "导入标题"}))
        await self.session.flush()
        return row


class TestPackageTakeover(_TakeoverCase):
    """包装载按同键接管占位行。"""

    async def test_takeover_fills_content_and_keeps_import_metadata(self) -> None:
        """接管后正文由包提供，标题 / 置顶 / 状态仍为导入值，来源转产品包。"""
        source_key = f"{self.product()}.art"
        category_id = await self.seed_category()
        placeholder = await self.seed_placeholder(source_key=source_key, category_id=category_id)
        spec = self.build_spec(source_key=source_key)
        service = HelpPackageService(self.session)
        anchors = ConcurrentStableDict({self.action_key(): HelpAnchorKind.ACTION})

        outcome = await service.load(spec, anchors=anchors, apply=True, lenient=False)
        await self.session.commit()

        assert outcome.counts.articles_new == 0
        assert outcome.counts.articles_updated == 1
        row = await service._repo.get_article(int(placeholder.id))
        assert row.content == "<p>包正文</p>"
        assert row.title == "导入标题"
        assert bool(row.is_top) is True
        assert row.status == ARTICLE_STATUS_DRAFT
        assert row.source == ARTICLE_SOURCE_PRODUCT
        assert row.metadata_locked is True
        assert row.package_id is not None

    async def test_duplicate_placeholder_ids_are_deduped(self) -> None:
        """占位行被重复返回时不重复加入待查主键（防御分支）。"""
        source_key = f"{self.product()}.art"
        category_id = await self.seed_category()
        placeholder = await self.seed_placeholder(source_key=source_key, category_id=category_id)
        spec = self.build_spec(source_key=source_key)
        service = HelpPackageService(self.session)
        anchors = ConcurrentStableDict({self.action_key(): HelpAnchorKind.ACTION})

        async def _twice(_keys: ConcurrentStableList[str]) -> ConcurrentStableList[SysHelpArticle]:
            return ConcurrentStableList((placeholder, placeholder))

        self.monkeypatch.setattr(service._repo, "load_import_placeholders", _twice)
        outcome = await service.load(spec, anchors=anchors, apply=False, lenient=False)

        assert outcome.counts.articles_updated == 1

    async def test_metadata_locked_package_row_updates_content_only(self) -> None:
        """元数据锁定的包行在升级时只更新正文，保留导入维护的标题。"""
        source_key = f"{self.product()}.art"
        await self.seed_category()
        service = HelpPackageService(self.session)
        anchors = ConcurrentStableDict({self.action_key(): HelpAnchorKind.ACTION})
        await service.load(self.build_spec(source_key=source_key), anchors=anchors, apply=True, lenient=False)
        await self.session.commit()
        row = (await service._repo.list_by_source_keys(ConcurrentStableList((source_key,))))[0]
        row.metadata_locked = True
        row.title = "导入标题"
        await self.session.flush()

        outcome = await service.load(
            self.build_spec(source_key=source_key, version="1.0.1", content="<p>新正文</p>"),
            anchors=anchors,
            apply=True,
            lenient=False,
        )
        await self.session.commit()

        assert outcome.counts.articles_updated == 1
        updated = await service._repo.get_article(int(row.id))
        assert updated.title == "导入标题"
        assert updated.content == "<p>新正文</p>"
        assert updated.metadata_locked is True

    async def test_metadata_locked_row_with_same_content_is_unchanged(self) -> None:
        """正文相同的升级不重复写入（只比较正文与来源）。"""
        source_key = f"{self.product()}.art"
        await self.seed_category()
        service = HelpPackageService(self.session)
        anchors = ConcurrentStableDict({self.action_key(): HelpAnchorKind.ACTION})
        await service.load(self.build_spec(source_key=source_key), anchors=anchors, apply=True, lenient=False)
        await self.session.commit()
        row = (await service._repo.list_by_source_keys(ConcurrentStableList((source_key,))))[0]
        row.metadata_locked = True
        await self.session.flush()

        outcome = await service.load(
            self.build_spec(source_key=source_key, version="1.0.1"),
            anchors=anchors,
            apply=True,
            lenient=False,
        )
        await self.session.commit()

        assert outcome.counts.articles_updated == 0
        assert outcome.counts.articles_unchanged == 1

    async def test_metadata_locked_row_with_i18n_drift_updates_content(self) -> None:
        """主表正文相同但多语言正文漂移时仍按正文更新。"""
        source_key = f"{self.product()}.art"
        await self.seed_category()
        service = HelpPackageService(self.session)
        anchors = ConcurrentStableDict({self.action_key(): HelpAnchorKind.ACTION})
        await service.load(self.build_spec(source_key=source_key), anchors=anchors, apply=True, lenient=False)
        await self.session.commit()
        row = (await service._repo.list_by_source_keys(ConcurrentStableList((source_key,))))[0]
        row.metadata_locked = True
        statement = select(SysHelpArticleI18n).where(
            SysHelpArticleI18n.mid == int(row.id),
            SysHelpArticleI18n.locale == "zh-CN",
            SysHelpArticleI18n.deleted_at.is_(None),
        )
        i18n_row = (await self.session.execute(statement)).scalars().first()
        assert i18n_row is not None
        i18n_row.content = "<p>漂移正文</p>"
        await self.session.flush()

        outcome = await service.load(
            self.build_spec(source_key=source_key, version="1.0.1"),
            anchors=anchors,
            apply=True,
            lenient=False,
        )
        await self.session.commit()

        assert outcome.counts.articles_updated == 1
