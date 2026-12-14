"""帮助元数据导入定义（16-5）：分类 / 状态 / 锚点校验与占位行写入。"""

# pyright: reportPrivateUsage=false
# 理由：直接读 `HelpContentRepository` 验证占位行形状（source / metadata_locked / 正文空）是最短断言路径。

from __future__ import annotations

import pytest
from sqlalchemy import select

from bms_core.audit.null import NullAuditCapturer
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.help.values import ARTICLE_SOURCE_TENANT, ARTICLE_STATUS_DRAFT, TARGET_TYPE_ACTION
from bms_core.models.platform.help import SysHelpArticle
from bms_core.models.platform.permission_meta import SysAction
from bms_core.transfer.definition import ImportBatchUnitOfWork, ImportDefinitionRegistry
from bms_core.transfer.importer import ParsedRow
from bms_core.transfer.limits import ImportLimits
from bms_core.transfer.openpyxl import OpenpyxlImporter
from bms_platform.domains.help.imports import HelpMetaImportDefinition
from bms_platform.domains.help.repositories.content import HelpContentRepository
from bms_platform.domains.help.services.imports import HelpImportService
from bms_platform.domains.import_export.services.imports import ImportExecutor
from tests_support.cases import PlatformDualDbCase

pytestmark = pytest.mark.kiwi_id(3537)


def _row(row_no: int, **values: object) -> ParsedRow:
    """构造解析行（字段键 → 值）。"""
    return ParsedRow(row_no=row_no, values=ConcurrentStableFrozenDict[str, object](values))


class _HelpCase(PlatformDualDbCase):
    """帮助导入用例共用装配（租户库写 + 平台库锚点读）。"""

    @property
    def actor(self) -> int:
        """导入人（命名空间前缀派生的测试用户主键）。"""
        return int(self.ns.prefix[1:], 16) + 1

    def definition(self) -> HelpMetaImportDefinition:
        """帮助元数据定义（真实域服务）。"""
        return HelpMetaImportDefinition(
            service_factory=lambda session: HelpImportService(
                session=session,
                platform_session=self.platform_session,
                cache=MemoryCacheRegion(),
                audit=NullAuditCapturer(),
            )
        )

    def executor(self, definition: HelpMetaImportDefinition) -> ImportExecutor:
        """构造执行核心（只登记本定义）。"""
        registry = ImportDefinitionRegistry()
        registry.register(definition)
        return ImportExecutor(
            definitions=registry,
            importer=OpenpyxlImporter(),
            limits=ImportLimits(),
            config=None,
            audit=NullAuditCapturer(),
            quota=None,
        )

    async def category(self, path: str) -> int:
        """按路径逐级建分类并返回末端主键（不用导入建分类）。"""
        repo = HelpContentRepository(self.session)
        parent_id = 0
        for name in path.split("/"):
            row = await repo.create_category(name=name, parent_id=parent_id, sort=0)
            parent_id = int(row.id)
        await self.session.flush()
        return parent_id

    async def validate(
        self, definition: HelpMetaImportDefinition, rows: ConcurrentStableList[ParsedRow]
    ) -> ConcurrentStableList[str]:
        """跑 preload + 逐行 validate，返回错误消息。"""
        state = await definition.preload(self.session, rows)
        messages: ConcurrentStableList[str] = ConcurrentStableList()
        for row in rows:
            for error in await definition.validate_row(row, state, config=None):
                messages.add(error.message)
        return messages

    async def write(self, definition: HelpMetaImportDefinition, rows: ConcurrentStableList[ParsedRow]) -> None:
        """按批次语义写行（租户库会话持有事务）。"""
        await self.executor(definition).write(
            definition,
            rows,
            session=self.session,
            uow=ImportBatchUnitOfWork(self.session),
            actor=self.actor,
            tenant_id=None,
            tenant_code=None,
        )
        await self.session.flush()

    async def article(self, source_key: str) -> SysHelpArticle | None:
        """按稳定键取文章行。"""
        statement = select(SysHelpArticle).where(SysHelpArticle.source_key == source_key)
        return (await self.session.execute(statement)).scalars().first()


class TestHelpValidation(_HelpCase):
    """帮助元数据行校验。"""

    async def test_missing_category_and_anchor_are_reported(self) -> None:
        """分类不存在 / 锚点不存在逐行报错。"""
        definition = self.definition()
        rows = ConcurrentStableList(
            (
                _row(
                    2,
                    source_key=f"{self.ns.prefix}-a",
                    category_path=f"{self.ns.code('ghost_cat')}",
                    title="标题",
                    anchor="platform::::ghost",
                    status=ARTICLE_STATUS_DRAFT,
                ),
            )
        )

        messages = await self.validate(definition, rows)

        assert any("分类不存在" in message for message in messages)
        assert any("帮助锚点不存在" in message for message in messages)

    async def test_published_is_rejected_and_duplicate_key_reported(self) -> None:
        """published 因正文为空报专属错误；同文件稳定键重复报后出现行。"""
        definition = self.definition()
        path = f"{self.ns.code('cat')}"
        await self.category(path)
        key = f"{self.ns.prefix}-pub"
        rows = ConcurrentStableList(
            (
                _row(2, source_key=key, category_path=path, title="标题", status="published"),
                _row(3, source_key=key, category_path=path, title="标题", status=ARTICLE_STATUS_DRAFT),
            )
        )

        messages = await self.validate(definition, rows)

        assert any("正文为空" in message for message in messages)
        assert any("包内稳定键在文件内重复" in message for message in messages)

    async def test_valid_anchor_is_written_as_target(self) -> None:
        """锚点已登记即通过并落文章目标（动作级锚点）。"""
        anchor = f"platform::::{self.ns.prefix}a"
        action = SysAction(
            form_key="action", code=f"{self.ns.prefix}_a", name="动作", status="enabled", help_key=anchor
        )
        self.platform_session.add(action)
        await self.platform_session.flush()
        definition = self.definition()
        path = f"{self.ns.code('cat')}"
        await self.category(path)
        key = f"{self.ns.prefix}-anchor"
        rows = ConcurrentStableList(
            (
                _row(
                    2,
                    source_key=key,
                    category_path=path,
                    title="锚点标题",
                    anchor=anchor,
                    status=ARTICLE_STATUS_DRAFT,
                ),
            )
        )

        assert not await self.validate(definition, rows)
        await self.write(definition, rows)

        row = await self.article(key)
        assert row is not None
        targets = await HelpContentRepository(self.session).load_article_targets(ConcurrentStableList((int(row.id),)))
        assert list(targets[int(row.id)]) == [(TARGET_TYPE_ACTION, anchor)]

    async def test_empty_source_key_and_blank_category_segment(self) -> None:
        """空稳定键与分类路径空段均按行回执（预取跳过空键）。"""
        definition = self.definition()
        first = f"{self.ns.code('cat')}"
        await self.category(first)
        rows = ConcurrentStableList(
            (
                _row(2, source_key="", category_path=first, title="标题", status=ARTICLE_STATUS_DRAFT),
                _row(3, source_key=f"{self.ns.prefix}-seg", category_path=f"{first}//子", title="标题"),
                _row(4, source_key=123, category_path=first, title="标题"),
            )
        )

        messages = await self.validate(definition, rows)

        assert any("分类路径存在空段" in message for message in messages)

    async def test_preload_with_blank_keys_skips_lookup(self) -> None:
        """全行稳定键为空 / 非文本时不做库内查询（空键列表）。"""
        definition = self.definition()
        rows = ConcurrentStableList((_row(2, source_key=""), _row(3, source_key=123)))

        state = await definition.preload(self.session, rows)

        assert dict(state.articles) == {}

    async def test_preload_keeps_package_row_when_lower_priority_row_follows(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """同键包行先到、租户占位行后到时保留包行（去重的「不覆盖」分支）。

        2026-12-14 补覆盖率：`load_articles` 的 `current is None or package_id 更大` 判定需要有
        「已选中包行、后续行 package_id 更小」的走向；此前用例只覆盖了「租户行先到、包行覆盖」。
        库内取数顺序不保证，故本用例固定仓储返回序（真实行，只固定顺序）。
        """
        path = f"{self.ns.code('cat')}"
        category_id = await self.category(path)
        key = f"{self.ns.prefix}-order"
        package_row = SysHelpArticle(
            category_id=category_id,
            title="包行",
            content="<p>包正文</p>",
            status=ARTICLE_STATUS_DRAFT,
            is_top=False,
            source="product",
            package_id=1,
            source_key=key,
            local_override=False,
            metadata_locked=False,
            generated_by="manual",
        )
        self.session.add(package_row)
        await self.session.flush()
        repo = HelpContentRepository(self.session)
        tenant = await repo.create_import_article(
            category_id=category_id,
            title="租户行",
            status=ARTICLE_STATUS_DRAFT,
            is_top=False,
            source_key=key,
            author_id=self.actor,
        )
        ordered = ConcurrentStableList((package_row, tenant))

        async def _ordered(
            self: HelpContentRepository, source_keys: ConcurrentStableList[str]
        ) -> ConcurrentStableList[SysHelpArticle]:
            del self, source_keys
            return ordered

        monkeypatch.setattr(HelpContentRepository, "list_by_source_keys", _ordered)
        definition = self.definition()

        state = await definition.preload(
            self.session, ConcurrentStableList((_row(2, source_key=key, category_path=path),))
        )

        assert state.articles[key].title == "包行"

    async def test_upsert_prefers_package_row_over_tenant_row(self) -> None:
        """同键同时存在包行与租户行时更新包行（包来源优先）。"""
        path = f"{self.ns.code('cat')}"
        category_id = await self.category(path)
        key = f"{self.ns.prefix}-dual"
        repo = HelpContentRepository(self.session)
        tenant = await repo.create_import_article(
            category_id=category_id,
            title="租户行",
            status=ARTICLE_STATUS_DRAFT,
            is_top=False,
            source_key=key,
            author_id=self.actor,
        )
        package_row = SysHelpArticle(
            category_id=category_id,
            title="包行",
            content="<p>包正文</p>",
            status=ARTICLE_STATUS_DRAFT,
            is_top=False,
            source="product",
            package_id=1,
            source_key=key,
            local_override=False,
            metadata_locked=False,
            generated_by="manual",
        )
        self.session.add(package_row)
        await self.session.flush()
        definition = self.definition()

        await self.write(
            definition,
            ConcurrentStableList((_row(2, source_key=key, category_path=path, title="导入标题"),)),
        )

        assert package_row.title == "导入标题"
        assert tenant.title == "租户行"


class TestHelpWrite(_HelpCase):
    """帮助元数据写：新建占位行、重复导入更新元数据、正文保持空。"""

    async def test_creates_tenant_placeholder(self) -> None:
        """未命中即建 tenant 占位行（正文空、metadata_locked、导入人为作者）。"""
        definition = self.definition()
        path = f"{self.ns.code('cat')}"
        await self.category(path)
        key = f"{self.ns.prefix}-new"
        rows = ConcurrentStableList(
            (
                _row(
                    2,
                    source_key=key,
                    category_path=path,
                    title="导入标题",
                    title_en="Imported",
                    status=ARTICLE_STATUS_DRAFT,
                    is_top=True,
                ),
            )
        )

        await self.write(definition, rows)

        row = await self.article(key)
        assert row is not None
        assert row.source == ARTICLE_SOURCE_TENANT
        assert row.metadata_locked is True
        assert row.content == ""
        assert row.title == "导入标题"
        assert bool(row.is_top) is True

    async def test_reimport_updates_metadata_and_keeps_content(self) -> None:
        """重复导入更新标题 / 置顶，正文（由内容包提供）不被改写。"""
        definition = self.definition()
        path = f"{self.ns.code('cat')}"
        await self.category(path)
        key = f"{self.ns.prefix}-upd"
        await self.write(
            definition,
            ConcurrentStableList(
                (_row(2, source_key=key, category_path=path, title="初版", status=ARTICLE_STATUS_DRAFT),)
            ),
        )
        row = await self.article(key)
        assert row is not None
        row.content = "<p>包正文</p>"
        await self.session.flush()

        await self.write(
            definition,
            ConcurrentStableList((_row(2, source_key=key, category_path=path, title="二版"),)),
        )

        updated = await self.article(key)
        assert updated is not None
        assert updated.title == "二版"
        assert updated.content == "<p>包正文</p>"
        assert updated.metadata_locked is True
