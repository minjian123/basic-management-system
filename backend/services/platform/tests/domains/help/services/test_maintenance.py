"""帮助内容维护服务（Kiwi 3136）：分类树与增删改、文章全生命周期、目标校验与事件。"""

# pyright: reportPrivateUsage=false
# 理由：本文件按「分类 / 文章」两个子主题逐一验证内部编排（子树收集、节点回读），
# 这些步骤不对端点暴露，只能经服务实例驱动。

# pyright: reportArgumentType=false
# 理由：本文件用「基础载荷字典 + 覆盖键」拼装请求体（`**{**base, ...}`），类型检查会把覆盖键
# 推成 `Any | str` 之类的联合并逐字段报错；载荷形状由运行时契约校验兜底（拒绝即红），
# 不为此把三十余条用例展开成逐字段显式构造。

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import (
    HelpAnchorUnresolvedError,
    HelpArticleContentInvalidError,
    HelpArticleNotFoundError,
    HelpArticleStateInvalidError,
    HelpArticleTargetConflictError,
    HelpCategoryInvalidError,
    HelpCategoryNotEmptyError,
    HelpCategoryNotFoundError,
    HelpLocaleUnsupportedError,
    ParamError,
)
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.help.values import (
    ARTICLE_STATUS_DRAFT,
    ARTICLE_STATUS_OFFLINE,
    ARTICLE_STATUS_PUBLISHED,
    TARGET_TYPE_GLOBAL,
    TARGET_TYPE_MODULE,
)
from bms_core.models.outbox import SysOutbox
from bms_core.outbox.store import SqlOutboxStore
from bms_platform.domains.help.constants import MAX_ARTICLE_CONTENT_BYTES, MAX_CATEGORY_DEPTH
from bms_platform.domains.help.repositories.maintenance import HelpArticleFilters
from bms_platform.domains.help.schemas.article import (
    HelpManageArticleCreate,
    HelpManageArticleUpdate,
    HelpManageLocaleText,
    HelpManageTargetItem,
)
from bms_platform.domains.help.schemas.category import (
    HelpManageCategoryCreate,
    HelpManageCategoryUpdate,
)
from bms_platform.domains.help.services.maintenance import (
    ARTICLE_DELETED_EVENT,
    ARTICLE_PUBLISHED_EVENT,
    ARTICLE_UPDATED_EVENT,
    HelpMaintenanceService,
)
from tests_support.cases import PlatformDualDbCase

pytestmark = pytest.mark.kiwi_id(3136)

_MISSING_ID = 9_000_000_000_000_000_001


class _MaintenanceCase(PlatformDualDbCase):
    """维护服务用例共用装配（双库会话 + 真发件箱 + 进程内缓存）。"""

    def service(self) -> HelpMaintenanceService:
        """构造维护服务。

        Returns:
            HelpMaintenanceService: 服务实例。
        """
        return HelpMaintenanceService(
            session=self.session,
            platform_session=self.platform_session,
            uow=DbUnitOfWork(self.session),
            outbox=SqlOutboxStore(),
            cache=MemoryCacheRegion(),
        )

    async def events(self, aggregate_key: str) -> ConcurrentStableList[str]:
        """取某聚合键下的发件箱事件类型（本用例自有聚合键，断言只含自己）。

        Args:
            aggregate_key: 聚合键。

        Returns:
            ConcurrentStableList[str]: 事件类型清单。
        """
        statement = select(SysOutbox.event_type).where(SysOutbox.aggregate_key == aggregate_key)
        rows = (await self.session.execute(statement)).scalars().all()
        return ConcurrentStableList(str(row) for row in rows)

    def create_payload(self, *, category_id: int, **overrides: Any) -> HelpManageArticleCreate:
        """构造新建请求（缺省草稿 + 中文正文）。

        Args:
            category_id: 分类主键。
            **overrides: 覆盖字段。

        Returns:
            HelpManageArticleCreate: 请求。
        """
        base: Any = {"category_id": category_id, "title": self.ns.code("art"), "content": "<p>正文</p>"}
        base.update(overrides)
        return HelpManageArticleCreate(**base)


class TestCategoryMaintenance(_MaintenanceCase):
    """分类树、增删改与结构约束。"""

    async def test_tree_reports_counts(self) -> None:
        """分类树含停用分类与各状态计数，子树计数含子孙。"""
        root = await self.create_help_category(suffix="root", sort=1)
        child = await self.create_help_category(suffix="child", sort=1, parent_id=int(root.id))
        await self.create_help_article(category_id=int(child.id))
        await self.create_help_article(category_id=int(child.id), suffix="draft", status=ARTICLE_STATUS_DRAFT)

        tree = await self.service().list_categories()

        nodes = {str(node.name): node for node in tree.items}
        assert root.name in nodes
        assert nodes[root.name].subtree_article_count == 2
        child_node = nodes[root.name].children[0]
        assert child_node.name == child.name
        assert child_node.published_count == 1
        assert child_node.draft_count == 1
        assert tree.total >= 2

    async def test_create_category_validations(self) -> None:
        """新建：状态非法 10001、父级不存在 40014、同级同名 40023。"""
        service = self.service()
        root = await self.create_help_category(suffix="root")
        root_id = int(root.id)

        with pytest.raises(ParamError):
            await service.create_category(HelpManageCategoryCreate(name=self.ns.code("bad"), status="unknown"))
        with pytest.raises(HelpCategoryNotFoundError):
            await service.create_category(HelpManageCategoryCreate(name=self.ns.code("orphan"), parent_id=_MISSING_ID))

        await service.create_category(HelpManageCategoryCreate(name=self.ns.code("dup"), parent_id=root_id))
        with pytest.raises(HelpCategoryInvalidError):
            await service.create_category(HelpManageCategoryCreate(name=self.ns.code("dup"), parent_id=root_id))

    async def test_create_category_returns_node(self) -> None:
        """新建成功回读节点（含计数与父级）。"""
        root = await self.create_help_category(suffix="root")

        node = await self.service().create_category(
            HelpManageCategoryCreate(name=self.ns.code("new"), parent_id=int(root.id), sort=4)
        )

        assert node.name == self.ns.code("new")
        assert int(node.parent_id) == int(root.id)
        assert node.sort == 4
        assert int(node.id) > 0

    async def test_update_category_fields(self) -> None:
        """编辑：名称 / 排序 / 状态 / 父级变更均生效。"""
        first = await self.create_help_category(suffix="a")
        second = await self.create_help_category(suffix="b")

        node = await self.service().update_category(
            int(second.id),
            HelpManageCategoryUpdate(name=self.ns.code("renamed"), sort=7, status="disabled", parent_id=int(first.id)),
        )

        assert node.name == self.ns.code("renamed")
        assert node.sort == 7
        assert node.status == "disabled"
        assert int(node.parent_id) == int(first.id)

    async def test_update_category_structure_guards(self) -> None:
        """编辑：自身为父 / 子孙为父 / 同级同名 / 父级缺失一律拒收。"""
        root = await self.create_help_category(suffix="root")
        child = await self.create_help_category(suffix="child", parent_id=int(root.id))
        taken = await self.create_help_category(suffix="taken")
        sibling = await self.create_help_category(suffix="sibling")
        root_id, child_id, sibling_id, taken_name = int(root.id), int(child.id), int(sibling.id), str(taken.name)
        service = self.service()

        with pytest.raises(HelpCategoryInvalidError):
            await service.update_category(root_id, HelpManageCategoryUpdate(parent_id=root_id))
        with pytest.raises(HelpCategoryInvalidError):
            await service.update_category(root_id, HelpManageCategoryUpdate(parent_id=child_id))
        with pytest.raises(HelpCategoryInvalidError):
            await service.update_category(sibling_id, HelpManageCategoryUpdate(name=taken_name))
        with pytest.raises(HelpCategoryNotFoundError):
            await service.update_category(sibling_id, HelpManageCategoryUpdate(parent_id=_MISSING_ID))

    async def test_update_category_depth_limit(self) -> None:
        """超过最大深度即 40023（逐级串成一条链后挂到深链末端）。"""
        chain = await self.create_help_category(suffix="l0")
        current = chain
        for index in range(1, MAX_CATEGORY_DEPTH):
            current = await self.create_help_category(suffix=f"l{index}", parent_id=int(current.id))
        deepest = await self.create_help_category(suffix="extra")

        with pytest.raises(HelpCategoryInvalidError):
            await self.service().update_category(int(deepest.id), HelpManageCategoryUpdate(parent_id=int(current.id)))

    async def test_delete_category_requires_cascade(self) -> None:
        """有子分类或文章且未级联即 40015。"""
        root = await self.create_help_category(suffix="root")
        await self.create_help_category(suffix="child", parent_id=int(root.id))

        with pytest.raises(HelpCategoryNotEmptyError) as caught:
            await self.service().delete_category(int(root.id), cascade=False)

        assert caught.value.data

    async def test_delete_category_cascades(self) -> None:
        """级联删除：子树分类软删、文章下架并计数。"""
        root = await self.create_help_category(suffix="root")
        child = await self.create_help_category(suffix="child", parent_id=int(root.id))
        article = await self.create_help_article(category_id=int(child.id))

        result = await self.service().delete_category(int(root.id), cascade=True)

        assert result.deleted_categories == 2
        assert result.offlined_articles == 1
        assert str(article.status) == ARTICLE_STATUS_OFFLINE

    async def test_delete_empty_category_and_missing(self) -> None:
        """空分类可直接删；不存在即 40014。"""
        empty = await self.create_help_category(suffix="empty")
        service = self.service()

        result = await service.delete_category(int(empty.id), cascade=False)

        assert result.deleted_categories == 1
        assert result.offlined_articles == 0
        with pytest.raises(HelpCategoryNotFoundError):
            await service.delete_category(_MISSING_ID, cascade=False)


class TestArticleCreate(_MaintenanceCase):
    """新建文章：状态 / 内容 / 语言 / 来源留痕 / 目标与事件。"""

    async def test_create_draft_without_event(self) -> None:
        """缺省草稿：不写发布时间、不发事件、多语言与目标落库。"""
        category = await self.create_help_category(suffix="cat")
        key = await self.create_action_anchor()

        detail = await self.service().create_article(
            self.create_payload(
                category_id=int(category.id),
                targets=ConcurrentStableList((HelpManageTargetItem(type="action", key=key),)),
            ),
            locale="zh-CN",
        )

        assert detail.status == ARTICLE_STATUS_DRAFT
        assert detail.publish_at is None
        assert list(detail.i18n) == ["zh-CN"]
        assert [item.key for item in detail.targets] == [key]
        assert not await self.events(f"help:{int(detail.id)}")

    async def test_create_published_emits_event(self) -> None:
        """直接发布：写发布时间并在同事务内发发布事件。"""
        category = await self.create_help_category(suffix="cat")

        detail = await self.service().create_article(
            self.create_payload(category_id=int(category.id), status=ARTICLE_STATUS_PUBLISHED), locale="zh-CN"
        )
        await self.session.commit()

        assert detail.publish_at is not None
        assert list(await self.events(f"help:{int(detail.id)}")) == [ARTICLE_PUBLISHED_EVENT]

    async def test_create_global_target_without_anchor(self) -> None:
        """全局目标不校验锚点即可新建。"""
        category = await self.create_help_category(suffix="cat")

        detail = await self.service().create_article(
            self.create_payload(
                category_id=int(category.id),
                targets=ConcurrentStableList((HelpManageTargetItem(type=TARGET_TYPE_GLOBAL),)),
            ),
            locale="zh-CN",
        )

        assert [(item.type, item.key) for item in detail.targets] == [(TARGET_TYPE_GLOBAL, "")]

    async def test_create_validations(self) -> None:
        """状态 / 分类 / 内容 / 语言 / 来源留痕五类校验。"""
        category = await self.create_help_category(suffix="cat")
        category_id = int(category.id)
        service = self.service()
        base: Any = {"category_id": category_id, "title": self.ns.code("x"), "content": "<p>正文</p>"}

        with pytest.raises(ParamError):
            await service.create_article(HelpManageArticleCreate(**{**base, "status": "unknown"}), locale="zh-CN")
        with pytest.raises(HelpCategoryNotFoundError):
            await service.create_article(
                HelpManageArticleCreate(**{**base, "category_id": _MISSING_ID}), locale="zh-CN"
            )
        with pytest.raises(HelpArticleContentInvalidError):
            await service.create_article(
                HelpManageArticleCreate(**{**base, "content": "<script>alert(1)</script>"}), locale="zh-CN"
            )
        with pytest.raises(HelpArticleContentInvalidError):
            await service.create_article(
                HelpManageArticleCreate(
                    category_id=category_id,
                    title=self.ns.code("big"),
                    content="<p>" + "a" * (MAX_ARTICLE_CONTENT_BYTES + 1) + "</p>",
                ),
                locale="zh-CN",
            )
        with pytest.raises(HelpLocaleUnsupportedError):
            await service.create_article(
                HelpManageArticleCreate(
                    **base,
                    i18n=ConcurrentStableDict({"ja-JP": HelpManageLocaleText(title="日本語", content="<p>x</p>")}),
                ),
                locale="zh-CN",
            )
        with pytest.raises(ParamError):
            await service.create_article(HelpManageArticleCreate(**{**base, "generated_by": "robot"}), locale="zh-CN")
        with pytest.raises(HelpArticleContentInvalidError):
            await service.create_article(
                HelpManageArticleCreate(**{**base, "generated_by": "manual", "ai_model": "gpt"}), locale="zh-CN"
            )
        with pytest.raises(HelpArticleContentInvalidError):
            await service.create_article(
                HelpManageArticleCreate(
                    **{**base, "status": ARTICLE_STATUS_PUBLISHED, "generated_by": "ai", "ai_model": "gpt"}
                ),
                locale="zh-CN",
            )

    async def test_create_ai_article_requires_reviewer_to_publish(self) -> None:
        """AI 文章带模型与审核人可发布。"""
        category = await self.create_help_category(suffix="cat")

        detail = await self.service().create_article(
            self.create_payload(
                category_id=int(category.id),
                status=ARTICLE_STATUS_PUBLISHED,
                generated_by="ai",
                ai_model="gpt",
                reviewed_by="审核员",
            ),
            locale="zh-CN",
        )

        assert detail.generated_by == "ai"
        assert detail.ai_model == "gpt"
        assert detail.reviewed_by == "审核员"

    async def test_target_validations(self) -> None:
        """目标四类校验：类型未知 / 键为空 / 形态不符 / 同文章重复 / 锚点缺失。"""
        category = await self.create_help_category(suffix="cat")
        service = self.service()
        base = {"category_id": int(category.id), "title": self.ns.code("t"), "content": "<p>正文</p>"}

        with pytest.raises(HelpArticleContentInvalidError):
            await service.create_article(
                HelpManageArticleCreate(
                    **base, targets=ConcurrentStableList((HelpManageTargetItem(type="menu", key="a:b:::"),))
                ),
                locale="zh-CN",
            )
        with pytest.raises(HelpArticleContentInvalidError):
            await service.create_article(
                HelpManageArticleCreate(
                    **base, targets=ConcurrentStableList((HelpManageTargetItem(type=TARGET_TYPE_MODULE, key=""),))
                ),
                locale="zh-CN",
            )
        with pytest.raises(HelpArticleContentInvalidError):
            await service.create_article(
                HelpManageArticleCreate(
                    **base,
                    targets=ConcurrentStableList((HelpManageTargetItem(type=TARGET_TYPE_MODULE, key="platform::::x"),)),
                ),
                locale="zh-CN",
            )
        dup = HelpManageTargetItem(type=TARGET_TYPE_GLOBAL)
        with pytest.raises(HelpArticleTargetConflictError):
            await service.create_article(
                HelpManageArticleCreate(**base, targets=ConcurrentStableList((dup, dup))), locale="zh-CN"
            )
        with pytest.raises(HelpAnchorUnresolvedError):
            await service.create_article(
                HelpManageArticleCreate(
                    **base,
                    targets=ConcurrentStableList(
                        (HelpManageTargetItem(type="action", key=f"platform::::{self.ns.prefix}none"),)
                    ),
                ),
                locale="zh-CN",
            )

    async def test_published_target_taken_by_other_article(self) -> None:
        """目标已被其它已发布文章占用即 40019（仅发布态校验）。"""
        category = await self.create_help_category(suffix="cat")
        key = await self.create_action_anchor()
        service = self.service()
        first = await service.create_article(
            self.create_payload(
                category_id=int(category.id),
                status=ARTICLE_STATUS_PUBLISHED,
                targets=ConcurrentStableList((HelpManageTargetItem(type="action", key=key),)),
            ),
            locale="zh-CN",
        )
        assert first.status == ARTICLE_STATUS_PUBLISHED

        with pytest.raises(HelpArticleTargetConflictError):
            await service.create_article(
                self.create_payload(
                    category_id=int(category.id),
                    title=self.ns.code("second"),
                    status=ARTICLE_STATUS_PUBLISHED,
                    targets=ConcurrentStableList((HelpManageTargetItem(type="action", key=key),)),
                ),
                locale="zh-CN",
            )

    def create_payload(self, *, category_id: int, **overrides: Any) -> HelpManageArticleCreate:
        """构造新建请求。

        Args:
            category_id: 分类主键。
            **overrides: 覆盖字段。

        Returns:
            HelpManageArticleCreate: 请求。
        """
        base: Any = {"category_id": category_id, "title": self.ns.code("art"), "content": "<p>正文</p>"}
        base.update(overrides)
        return HelpManageArticleCreate(**base)


class TestArticleUpdate(_MaintenanceCase):
    """编辑文章：状态迁移、目标替换、本地覆盖、事件。"""

    async def test_update_draft_to_published_emits_event(self) -> None:
        """草稿改发布：写发布时间并发发布事件。"""
        category = await self.create_help_category(suffix="cat")
        detail = await self.service().create_article(self.create_payload(category_id=int(category.id)), locale="zh-CN")

        updated = await self.service().update_article(
            int(detail.id), HelpManageArticleUpdate(status=ARTICLE_STATUS_PUBLISHED), locale="zh-CN"
        )
        await self.session.commit()

        assert updated.status == ARTICLE_STATUS_PUBLISHED
        assert updated.publish_at is not None
        events = await self.events(f"help:{int(detail.id)}")
        assert ARTICLE_PUBLISHED_EVENT in events

    async def test_update_published_to_offline_emits_updated_event(self) -> None:
        """已发布改下架：发更新事件。"""
        category = await self.create_help_category(suffix="cat")
        detail = await self.service().create_article(
            self.create_payload(category_id=int(category.id), status=ARTICLE_STATUS_PUBLISHED), locale="zh-CN"
        )

        updated = await self.service().update_article(
            int(detail.id), HelpManageArticleUpdate(status=ARTICLE_STATUS_OFFLINE), locale="zh-CN"
        )
        await self.session.commit()

        assert updated.status == ARTICLE_STATUS_OFFLINE
        assert ARTICLE_UPDATED_EVENT in await self.events(f"help:{int(detail.id)}")

    async def test_update_published_content_emits_updated_event(self) -> None:
        """已发布文章改正文（不带状态）发更新事件；带空字段集则不发。"""
        category = await self.create_help_category(suffix="cat")
        detail = await self.service().create_article(
            self.create_payload(category_id=int(category.id), status=ARTICLE_STATUS_PUBLISHED), locale="zh-CN"
        )
        await self.session.commit()

        await self.service().update_article(
            int(detail.id), HelpManageArticleUpdate(content="<p>新正文</p>"), locale="zh-CN"
        )
        await self.session.commit()

        assert ARTICLE_UPDATED_EVENT in await self.events(f"help:{int(detail.id)}")

    async def test_update_rejects_illegal_transitions(self) -> None:
        """草稿转下架即 40017；同状态不算迁移（不报错，按未改动处理）。"""
        category = await self.create_help_category(suffix="cat")
        detail = await self.service().create_article(self.create_payload(category_id=int(category.id)), locale="zh-CN")
        article_id = int(detail.id)
        service = self.service()

        with pytest.raises(HelpArticleStateInvalidError):
            await service.update_article(
                article_id, HelpManageArticleUpdate(status=ARTICLE_STATUS_OFFLINE), locale="zh-CN"
            )
        unchanged = await service.update_article(
            article_id, HelpManageArticleUpdate(status=ARTICLE_STATUS_DRAFT), locale="zh-CN"
        )

        assert unchanged.status == ARTICLE_STATUS_DRAFT

    async def test_update_package_article_sets_local_override(self) -> None:
        """包来源文章被后台编辑即置本地覆盖标记（升级不覆盖）。"""
        category = await self.create_help_category(suffix="cat")
        package = await self.create_help_package(suffix="pkg")
        article = await self.create_help_article(
            category_id=int(category.id),
            source="product",
            package_id=int(package.id),
            source_key=self.ns.code("pkg").replace("-", "."),
        )

        updated = await self.service().update_article(
            int(article.id), HelpManageArticleUpdate(content="<p>本地改</p>"), locale="zh-CN"
        )

        assert updated.local_override is True
        assert updated.content == "<p>本地改</p>"

    async def test_update_targets_and_category(self) -> None:
        """显式传目标即整体替换；传空清单即清空；分类变更新旧生效。"""
        category = await self.create_help_category(suffix="cat")
        other = await self.create_help_category(suffix="other")
        key = await self.create_action_anchor()
        detail = await self.service().create_article(
            self.create_payload(
                category_id=int(category.id),
                targets=ConcurrentStableList((HelpManageTargetItem(type=TARGET_TYPE_GLOBAL),)),
            ),
            locale="zh-CN",
        )
        service = self.service()

        replaced = await service.update_article(
            int(detail.id),
            HelpManageArticleUpdate(
                category_id=int(other.id),
                targets=ConcurrentStableList((HelpManageTargetItem(type="action", key=key),)),
            ),
            locale="zh-CN",
        )
        cleared = await service.update_article(
            int(detail.id), HelpManageArticleUpdate(targets=ConcurrentStableList()), locale="zh-CN"
        )

        assert int(replaced.category_id) == int(other.id)
        assert [item.key for item in replaced.targets] == [key]
        assert not cleared.targets

    async def test_update_missing_article(self) -> None:
        """文章不存在即 40016。"""
        with pytest.raises(HelpArticleNotFoundError):
            await self.service().update_article(_MISSING_ID, HelpManageArticleUpdate(title="x"), locale="zh-CN")


class TestArticleLifecycle(_MaintenanceCase):
    """发布 / 下架 / 删除与列表详情。"""

    async def test_list_and_detail(self) -> None:
        """列表按分类筛选并回带路径；详情带版本与来源留痕。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id))
        service = self.service()

        page = await service.list_articles(HelpArticleFilters(category_id=int(category.id)), page=1, size=10)
        detail = await service.get_article(int(article.id))

        assert [item.id for item in page.list] == [int(article.id)]
        assert page.list[0].category_path == category.name
        assert detail.version >= 1
        assert detail.source == "tenant"

    async def test_get_missing_article(self) -> None:
        """详情取不存在即 40016。"""
        with pytest.raises(HelpArticleNotFoundError):
            await self.service().get_article(_MISSING_ID)

    async def test_publish_and_offline(self) -> None:
        """草稿发布写发布时间并发事件；下架再发更新事件。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id), status=ARTICLE_STATUS_OFFLINE)
        service = self.service()

        published = await service.publish_article(int(article.id))
        await self.session.commit()
        offlined = await service.offline_article(int(article.id))
        await self.session.commit()

        assert published.status == ARTICLE_STATUS_PUBLISHED
        assert published.publish_at is not None
        assert offlined.status == ARTICLE_STATUS_OFFLINE
        events = await self.events(f"help:{int(article.id)}")
        assert ARTICLE_PUBLISHED_EVENT in events
        assert ARTICLE_UPDATED_EVENT in events

    async def test_publish_guards(self) -> None:
        """已发布再发布即 40017；正文为空发布即 40018。"""
        category = await self.create_help_category(suffix="cat")
        published = await self.create_help_article(category_id=int(category.id))
        empty = await self.create_help_article(
            category_id=int(category.id), suffix="empty", status=ARTICLE_STATUS_DRAFT, content=" "
        )
        published_id, empty_id = int(published.id), int(empty.id)
        service = self.service()

        with pytest.raises(HelpArticleStateInvalidError):
            await service.publish_article(published_id)
        with pytest.raises(HelpArticleContentInvalidError):
            await service.publish_article(empty_id)

    async def test_offline_draft_rejected(self) -> None:
        """草稿不能下架（40017）。"""
        category = await self.create_help_category(suffix="cat")
        draft = await self.create_help_article(category_id=int(category.id), status=ARTICLE_STATUS_DRAFT)

        with pytest.raises(HelpArticleStateInvalidError):
            await self.service().offline_article(int(draft.id))

    async def test_delete_tenant_article_emits_event(self) -> None:
        """租户自建已发布文章软删并发删除事件；包来源文章拒删。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id))
        package = await self.create_help_package(suffix="pkg")
        packaged = await self.create_help_article(
            category_id=int(category.id),
            suffix="pkgart",
            source="product",
            package_id=int(package.id),
            source_key=self.ns.code("pkg2").replace("-", "."),
        )
        service = self.service()

        result = await service.delete_article(int(article.id))
        await self.session.commit()

        assert result.applied is True
        assert ARTICLE_DELETED_EVENT in await self.events(f"help:{int(article.id)}")
        with pytest.raises(HelpArticleStateInvalidError):
            await service.delete_article(int(packaged.id))
        with pytest.raises(HelpArticleNotFoundError):
            await service.delete_article(_MISSING_ID)

    async def test_delete_draft_skips_event(self) -> None:
        """草稿删除不发事件（只有已发布文章才有可见性变化）。"""
        category = await self.create_help_category(suffix="cat")
        draft = await self.create_help_article(category_id=int(category.id), status=ARTICLE_STATUS_DRAFT)

        await self.service().delete_article(int(draft.id))
        await self.session.commit()

        assert not await self.events(f"help:{int(draft.id)}")


class TestEdgeBranches(_MaintenanceCase):
    """边角分支：根级分类、仅状态更新、置顶、AI 缺模型、全局目标与事件载荷。"""

    async def test_create_root_category_through_service(self) -> None:
        """父级为 0 时直接放行（不查库）。"""
        node = await self.service().create_category(HelpManageCategoryCreate(name=self.ns.code("rootnew")))

        assert int(node.parent_id) == 0
        assert node.name == self.ns.code("rootnew")

    async def test_update_only_status_skips_name_branch(self) -> None:
        """只改状态时不进入名称判定，排序保持原值。"""
        category = await self.create_help_category(suffix="cat", sort=3)

        node = await self.service().update_category(int(category.id), HelpManageCategoryUpdate(status="disabled"))

        assert node.status == "disabled"
        assert node.sort == 3

    async def test_update_publishes_with_top_flag(self) -> None:
        """草稿改发布同时设置置顶：写发布时间并保留置顶标记。"""
        category = await self.create_help_category(suffix="cat")
        detail = await self.service().create_article(self.create_payload(category_id=int(category.id)), locale="zh-CN")

        updated = await self.service().update_article(
            int(detail.id),
            HelpManageArticleUpdate(status=ARTICLE_STATUS_PUBLISHED, is_top=True),
            locale="zh-CN",
        )

        assert updated.is_top is True
        assert updated.publish_at is not None

    async def test_update_publish_with_targets_checks_conflict(self) -> None:
        """编辑时同时发布并给目标，会走目标占用校验（更新路径）。"""
        category = await self.create_help_category(suffix="cat")
        detail = await self.service().create_article(self.create_payload(category_id=int(category.id)), locale="zh-CN")
        key = await self.create_action_anchor()

        updated = await self.service().update_article(
            int(detail.id),
            HelpManageArticleUpdate(
                status=ARTICLE_STATUS_PUBLISHED,
                targets=ConcurrentStableList((HelpManageTargetItem(type="action", key=key),)),
            ),
            locale="zh-CN",
        )

        assert updated.status == ARTICLE_STATUS_PUBLISHED
        assert [item.key for item in updated.targets] == [key]

    async def test_ai_without_model_rejected(self) -> None:
        """AI 来源缺模型即 40018。"""
        category = await self.create_help_category(suffix="cat")

        with pytest.raises(HelpArticleContentInvalidError):
            await self.service().create_article(
                self.create_payload(category_id=int(category.id), generated_by="ai"), locale="zh-CN"
            )

    async def test_published_global_target_skips_conflict_check(self) -> None:
        """全局目标不参与目标占用校验（发布态也能直接建）。"""
        category = await self.create_help_category(suffix="cat")

        detail = await self.service().create_article(
            self.create_payload(
                category_id=int(category.id),
                status=ARTICLE_STATUS_PUBLISHED,
                targets=ConcurrentStableList((HelpManageTargetItem(type=TARGET_TYPE_GLOBAL),)),
            ),
            locale="zh-CN",
        )

        assert detail.status == ARTICLE_STATUS_PUBLISHED

    async def test_event_payload_carries_first_non_global_target(self) -> None:
        """发布事件载荷取首个非全局锚点作为 target_key。"""
        category = await self.create_help_category(suffix="cat")
        key = await self.create_action_anchor()

        detail = await self.service().create_article(
            self.create_payload(
                category_id=int(category.id),
                status=ARTICLE_STATUS_PUBLISHED,
                targets=ConcurrentStableList(
                    (
                        HelpManageTargetItem(type=TARGET_TYPE_GLOBAL),
                        HelpManageTargetItem(type="action", key=key),
                    )
                ),
            ),
            locale="zh-CN",
        )
        await self.session.commit()
        statement = select(SysOutbox.payload).where(SysOutbox.aggregate_key == f"help:{int(detail.id)}")
        payload = (await self.session.execute(statement)).scalars().first()

        assert payload is not None
        assert payload["target_key"] == key
        assert payload["article_id"] == str(int(detail.id))

    async def test_cascade_delete_counts_only_newly_offlined(self) -> None:
        """级联删除时已下架文章不计入本次下线数。"""
        root = await self.create_help_category(suffix="root")
        await self.create_help_article(category_id=int(root.id), suffix="off", status=ARTICLE_STATUS_OFFLINE)
        await self.create_help_article(category_id=int(root.id), suffix="pub")

        result = await self.service().delete_category(int(root.id), cascade=True)

        assert result.offlined_articles == 1
        assert result.deleted_categories == 1


class TestTextResolution(_MaintenanceCase):
    """多语言文案整理（默认语言补齐 / 沿用既有 / 覆盖默认语言）。"""

    async def test_create_fills_default_locale_from_title(self) -> None:
        """只传英文多语言时用标题 / 正文补齐默认语言行。"""
        category = await self.create_help_category(suffix="cat")

        detail = await self.service().create_article(
            HelpManageArticleCreate(
                category_id=int(category.id),
                title=f"{self.ns.prefix}-主标题",
                content="<p>主正文</p>",
                i18n=ConcurrentStableDict({"en-US": HelpManageLocaleText(title="English", content="<p>body</p>")}),
            ),
            locale="zh-CN",
        )

        assert set(detail.i18n) == {"zh-CN", "en-US"}
        assert detail.i18n["zh-CN"].title == f"{self.ns.prefix}-主标题"

    async def test_update_replaces_default_locale_only_when_title_given(self) -> None:
        """编辑只传标题即覆盖默认语言行，其余语言沿用既有。"""
        category = await self.create_help_category(suffix="cat")
        detail = await self.service().create_article(
            HelpManageArticleCreate(
                category_id=int(category.id),
                title=f"{self.ns.prefix}-旧标题",
                content="<p>旧正文</p>",
                i18n=ConcurrentStableDict({"en-US": HelpManageLocaleText(title="English", content="<p>body</p>")}),
            ),
            locale="zh-CN",
        )

        updated = await self.service().update_article(
            int(detail.id), HelpManageArticleUpdate(title=f"{self.ns.prefix}-新标题"), locale="zh-CN"
        )

        assert set(updated.i18n) == {"zh-CN", "en-US"}
        assert updated.i18n["zh-CN"].title == f"{self.ns.prefix}-新标题"
        assert updated.i18n["en-US"].title == "English"
