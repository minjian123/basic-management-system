"""帮助解析服务（Kiwi 3299）：锚点索引 → 五级候选链 → 内容侧 → 响应映射。

两级判据必须分开验：

- `anchor_found`：候选链里**有已登记锚点**（页面内帮助入口据此显隐）；
- `matched` / `button_visible`：锚点**且有可展示文章**（缺省内容实现恒定未命中，故装配态下
  `anchor_found=True / matched=False` 才是常态）。

命中路径用记录型内容解析替身（业务端口，`auto_register=False`）覆盖：装配态 `[help_content].provider`
为空 → 空实现恒定未命中，真命中分支在端点上不可达。锚点索引缓存用本用例独占的内存 Region。
"""

from __future__ import annotations

from typing import cast

import pytest
from sqlalchemy import select

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.help.content import (
    BaseHelpContentResolver,
    HelpArticle,
    HelpArticleSummary,
    HelpCategory,
    HelpContentQuery,
    HelpContentResult,
    HelpLevel,
)
from bms_core.help.context import HelpContextInput
from bms_core.models.platform.permission_meta import SysAction
from bms_platform.domains.menu_form.services.help_context import HelpContextService
from tests_support.cases import PlatformDualSessionCase, PlatformUnitCase
from tests_support.menu_form import seed_button, seed_field, seed_form, seed_menu
from tests_support.role import ensure_action, ensure_business, seed_permission

pytestmark = pytest.mark.kiwi_id(3299)

_TTL = 60


class _RecordingResolver(BaseHelpContentResolver):
    """内容解析替身：记录查询并返回固定结果。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(self, result: HelpContentResult | None = None) -> None:
        """初始化。

        Args:
            result: 固定返回结果（None = 空结果）。
        """
        self.queries: ConcurrentStableList[HelpContentQuery] = ConcurrentStableList()
        self._result = result if result is not None else HelpContentResult()

    async def resolve(self, query: HelpContentQuery, *, request: object | None = None) -> HelpContentResult:
        """记录查询并返回固定结果。"""
        del request
        self.queries.add(query)
        return self._result


class _ContextCase(PlatformDualSessionCase):
    """帮助解析用例的公共构造。"""

    cache: MemoryCacheRegion

    async def setup_layer(self) -> None:
        """备独占缓存（锚点索引键）。"""
        await super().setup_layer()
        self.cache = MemoryCacheRegion()

    def service(self, resolver: BaseHelpContentResolver | None = None) -> HelpContextService:
        """构造帮助解析服务。

        Args:
            resolver: 内容侧实现（None = 记录型空结果替身）。

        Returns:
            HelpContextService: 服务实例。
        """
        return HelpContextService(
            session=self.platform_session,
            cache=self.cache,
            resolver=cast("BaseHelpContentResolver", resolver if resolver is not None else _RecordingResolver()),
        )

    def anchors(self, suffix: str = "a") -> tuple[str, str, str, str, str]:
        """拼一组互不相同的合法锚点（菜单 / 表单 / 字段 / 按钮 / 动作）。"""
        module = self.slug("mod")
        form = self.slug(f"form-{suffix}")
        return (
            f"platform:{module}:::",
            f"platform:{module}:{form}::",
            f"platform:{module}:{form}:{self.slug('fld')}:",
            f"platform:{module}:{form}::{self.slug('act')}",
            f"platform::::{self.slug('verb')}",
        )

    async def own_business_code(self, *, suffix: str = "biz") -> str:
        """造业务码并返回其码值。"""
        code = self.slug(suffix)
        await ensure_business(self.platform_session, code=code)
        return code

    async def own_form_with_anchor(self, *, suffix: str = "a") -> tuple[str, str]:
        """造带表单锚点的表单，返回（业务码, 表单锚点）。"""
        _, form_anchor, _, _, _ = self.anchors(suffix)
        code = await self.own_business_code(suffix=suffix)
        business_id = await ensure_business(self.platform_session, code=code)
        await seed_form(self.platform_session, business_id=business_id, help_key=form_anchor)
        return code, form_anchor

    async def resolve(self, context: HelpContextInput, resolver: BaseHelpContentResolver | None = None):
        """按固定语言与 TTL 解析。"""
        return await self.service(resolver).resolve(context, locale="zh-CN", ttl=_TTL)


class TestMissedPaths(_ContextCase):
    """未命中与「有锚点无文章」。"""

    async def test_no_anchor_reports_nothing(self) -> None:
        """候选链只有全局级：两个判据都为假、分类为空。"""
        response = await self.resolve(HelpContextInput.of())

        assert response.anchor_found is False
        assert response.matched is False
        assert response.button_visible is False
        assert response.level is None
        assert response.help_key is None
        assert response.article is None
        assert list(response.categories) == []

    async def test_form_anchor_without_article(self) -> None:
        """登记了表单锚点但无文章：`anchor_found=True` 而 `matched=False`。"""
        code, _ = await self.own_form_with_anchor(suffix="noart")

        response = await self.resolve(HelpContextInput.of(form_key=code))

        assert response.anchor_found is True
        assert response.matched is False
        assert response.button_visible is False

    async def test_field_anchor_requires_form_key(self) -> None:
        """字段锚点需要同时给表单键才进入候选。"""
        code = await self.own_business_code(suffix="field-biz")
        form_anchor = self.anchors("field")[1]
        field_anchor = self.anchors("field")[2]
        business_id = await ensure_business(self.platform_session, code=code)
        form = await seed_form(self.platform_session, business_id=business_id, help_key=form_anchor)
        await seed_field(self.platform_session, form_id=int(form.id), field_key=self.slug("fk"), help_key=field_anchor)

        hit_resolver = _RecordingResolver()
        miss_resolver = _RecordingResolver()
        hit = await self.resolve(HelpContextInput.of(form_key=code, field_key=self.slug("fk")), hit_resolver)
        await self.resolve(HelpContextInput.of(field_key=self.slug("fk")), miss_resolver)
        hit_keys = [item.help_key for item in hit_resolver.queries[0].candidates]
        miss_keys = [item.help_key for item in miss_resolver.queries[0].candidates]

        assert hit.anchor_found is True
        assert field_anchor in hit_keys
        assert field_anchor not in miss_keys

    async def test_action_anchor_from_button(self) -> None:
        """按钮锚点按「业务码:动作码」进入动作级候选。"""
        suffix = "btn"
        _, form_anchor, _, button_anchor, _ = self.anchors(suffix)
        code = await self.own_business_code(suffix=suffix)
        business_id = await ensure_business(self.platform_session, code=code)
        form = await seed_form(self.platform_session, business_id=business_id, help_key=form_anchor)
        action_id = await ensure_action(self.platform_session, code=self.slug("act"))
        permission = await seed_permission(self.platform_session, business_id=business_id, action_id=action_id)
        await seed_button(
            self.platform_session, form_id=int(form.id), permission_id=int(permission.id), help_key=button_anchor
        )

        resolver = _RecordingResolver()
        response = await self.resolve(
            HelpContextInput.of(form_key=code, action_code=f"{code}:{self.slug('act')}"), resolver
        )
        keys = [item.help_key for item in resolver.queries[0].candidates]

        assert response.anchor_found is True
        assert button_anchor in keys

    async def test_action_anchor_from_global_verb(self) -> None:
        """动作码兜底锚点（`platform::::动词`）在只给动作码时命中。"""
        verb = self.slug("verb")
        action_anchor = f"platform::::{verb}"
        await ensure_action(self.platform_session, code=verb)
        # 动作码锚点的写面在本批之外（权限元数据域），造数直插即可——只改本用例自己造的动作码行。
        row = (
            (await self.platform_session.execute(select(SysAction).where(SysAction.code == verb).limit(1)))
            .scalars()
            .first()
        )
        assert row is not None
        row.help_key = action_anchor
        await self.platform_session.commit()

        resolver = _RecordingResolver()
        response = await self.resolve(HelpContextInput.of(action_code=verb), resolver)
        keys = [item.help_key for item in resolver.queries[0].candidates]

        assert response.anchor_found is True
        assert action_anchor in keys

    async def test_module_anchor_from_menu(self) -> None:
        """模块锚点：菜单锚点第 2 段与 `module_key` 匹配即命中（模块级）。"""
        menu_anchor = self.anchors("menu")[0]
        await seed_menu(
            self.platform_session,
            path=f"/{self.ns.code('help-mod')}",
            name="帮助菜单",
            help_key=menu_anchor,
        )

        resolver = _RecordingResolver()
        response = await self.resolve(HelpContextInput.of(module_key=self.slug("mod")), resolver)
        keys = [item.help_key for item in resolver.queries[0].candidates]

        assert response.anchor_found is True
        assert menu_anchor in keys


class TestMatchedPath(_ContextCase):
    """命中路径（内容侧真给文章）。"""

    async def test_hit_maps_article_and_relations(self) -> None:
        """命中：层级 / 锚点 / 文章 / 相关内容 / 分类逐项映射，`button_visible` 与 `matched` 同真。"""
        _, form_anchor, _, _, _ = self.anchors("hit")
        code = await self.own_business_code(suffix="hit")
        business_id = await ensure_business(self.platform_session, code=code)
        await seed_form(self.platform_session, business_id=business_id, help_key=form_anchor)
        result = HelpContentResult(
            level=HelpLevel.FORM,
            help_key=form_anchor,
            article=HelpArticle(article_id=11, title="表单帮助", content="<p>正文</p>", source="builtin"),
            related=ConcurrentStableFrozenList([HelpArticleSummary(article_id=12, title="相关", source="tenant")]),
            categories=ConcurrentStableFrozenList([HelpCategory(category_id=13, name="分类", path="根/子")]),
        )
        resolver = _RecordingResolver(result)

        response = await self.resolve(HelpContextInput.of(form_key=code), resolver)

        assert response.matched is True
        assert response.button_visible is True
        assert response.anchor_found is True
        assert response.level == "form"
        assert response.help_key == form_anchor
        assert response.article is not None
        assert response.article.id == 11
        assert response.article.source == "builtin"
        assert [item.id for item in response.related] == [12]
        assert [(item.id, item.path) for item in response.categories] == [(13, "根/子")]

    async def test_resolver_receives_ordered_candidates(self) -> None:
        """候选链末项恒为全局级、首项最贴近上下文（内容侧按序取首个命中）。"""
        _, form_anchor, _, _, _ = self.anchors("order")
        code = await self.own_business_code(suffix="order")
        business_id = await ensure_business(self.platform_session, code=code)
        await seed_form(self.platform_session, business_id=business_id, help_key=form_anchor)
        resolver = _RecordingResolver()

        await self.resolve(HelpContextInput.of(form_key=code), resolver)

        query = resolver.queries[0]
        assert query.candidates[-1].level == HelpLevel.GLOBAL
        assert query.candidates[-1].help_key is None
        assert query.form_key == code


class TestIndexCache(_ContextCase):
    """锚点索引缓存（同一 Region 二次解析结果一致）。"""

    async def test_second_call_is_consistent(self) -> None:
        """同一 Region 连续解析两次：结果一致（索引来自缓存而非重建）。"""
        code, _ = await self.own_form_with_anchor(suffix="cache")
        service = self.service()

        first = await service.resolve(HelpContextInput.of(form_key=code), locale="zh-CN", ttl=_TTL)
        second = await service.resolve(HelpContextInput.of(form_key=code), locale="zh-CN", ttl=_TTL)

        assert first.anchor_found == second.anchor_found is True
        assert first.help_key == second.help_key

    async def test_new_region_sees_new_anchor(self) -> None:
        """换一个空 Region（无缓存）后重新回源，两个判据与结论一致。"""
        code, form_anchor = await self.own_form_with_anchor(suffix="fresh")
        cached_resolver = _RecordingResolver()
        fresh_resolver = _RecordingResolver()

        cached = await self.resolve(HelpContextInput.of(form_key=code), cached_resolver)
        fresh = await HelpContextService(
            session=self.platform_session, cache=MemoryCacheRegion(), resolver=fresh_resolver
        ).resolve(HelpContextInput.of(form_key=code), locale="zh-CN", ttl=_TTL)
        fresh_keys = [item.help_key for item in fresh_resolver.queries[0].candidates]

        assert cached.anchor_found is True
        assert fresh.anchor_found is True
        assert form_anchor in fresh_keys


class TestExports(PlatformUnitCase):
    """服务导出面（只导出服务类）。"""

    async def test_module_exports_service_only(self) -> None:
        """`__all__` 恰为服务类。"""
        from bms_platform.domains.menu_form.services import help_context as module

        assert list(module.__all__) == ["HelpContextService"]


class TestTtlVariation(_ContextCase):
    """TTL 只影响索引缓存生命周期，不改变解析结论。"""

    async def test_short_ttl_still_resolves(self) -> None:
        """TTL=1 的空上下文解析仍返回未登记。"""
        response = await self.service().resolve(HelpContextInput.of(), locale="zh-CN", ttl=1)

        assert response.anchor_found is False
