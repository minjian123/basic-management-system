"""帮助五级解析链编排（Kiwi 2917）。

为什么钉住：五级解析（字段 → 动作 → 表单 → 模块 → 全局）决定「用户在这个页面点帮助看到哪篇文章」。
四处错了会给出不相关的帮助且不报错：
① 顺序必须是**由最贴近上下文到最宽**、逐级降级；同一锚点只保留首次出现（否则候选链会重复探询）；
② 动作入参可写动作码或完整权限码（`业务码:动作码`）；带前缀且与表单不一致时**不产生按钮候选**，
   但仍可落到动作码全局兜底（这是「按钮没配锚点但动词有通用帮助」的正常路径）；
③ 模块级无自然键列，只按锚点第 2 段匹配，且平台锚点优先、同产品按主键升序（保证候选顺序确定）；
④ 末项恒为全局级（锚点 None），由内容侧按 `target_type=global` 取文章。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

from typing import Any

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.help.content import (
    BaseHelpContentResolver,
    HelpContentQuery,
    HelpContentResult,
    HelpLevel,
)
from bms_core.help.context import (
    HelpContextInput,
    build_help_candidates,
    has_anchor,
    resolve_help_context,
)
from bms_core.help.index import HelpAnchorIndex, HelpMenuAnchor
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2917)

_FIELD_KEY = "platform:user:form:name:"
"""字段锚点。"""

_FORM_KEY = "platform:user:form::"
"""表单锚点。"""

_MENU_KEY = "platform:user:::"
"""菜单（模块级）锚点。"""

_BUTTON_KEY = "platform:user:form::create"
"""按钮锚点。"""

_ACTION_KEY = "platform::::create"
"""动作码兜底锚点。"""


def _index() -> HelpAnchorIndex:
    """构造覆盖五级的锚点索引。

    Returns:
        HelpAnchorIndex: 锚点索引。
    """
    return HelpAnchorIndex(
        menus=ConcurrentStableFrozenList(
            (
                HelpMenuAnchor(product="biz", module_key="user", help_key="biz:user:::", model_id=2),
                HelpMenuAnchor(product="platform", module_key="user", help_key=_MENU_KEY, model_id=9),
            )
        ),
        forms=ConcurrentStableFrozenDict({"user.form": _FORM_KEY}),
        fields=ConcurrentStableFrozenDict({("user.form", "name"): _FIELD_KEY}),
        buttons=ConcurrentStableFrozenDict({("user.form", "create"): _BUTTON_KEY}),
        actions=ConcurrentStableFrozenDict({"create": _ACTION_KEY}),
    )


class _RecordingResolver(BaseHelpContentResolver):
    """内容侧替身：记录收到的解析请求并返回空结果。

    `auto_register = False`：业务侧替身，不进插件注册表。
    """

    auto_register = False

    def __init__(self) -> None:
        """初始化请求记录。"""
        self.queries: ConcurrentStableList[HelpContentQuery] = ConcurrentStableList()
        self.requests: ConcurrentStableList[object] = ConcurrentStableList()

    async def resolve(self, query: HelpContentQuery, *, request: Any = None) -> HelpContentResult:
        """记录请求并返回未命中结果。

        Args:
            query: 解析请求。
            request: 当前请求。

        Returns:
            HelpContentResult: 空结果。
        """
        self.queries.add(query)
        self.requests.add(request)
        return HelpContentResult()


class TestContextInput(UnitCase):
    """入参归一：去空白，空串视为未提供。"""

    def test_trims_and_clears_blank(self) -> None:
        """首尾空白去掉，纯空白视为未提供。"""
        context = HelpContextInput.of(
            product_key=" platform ",
            module_key="  ",
            form_key="user.form",
            field_key="",
            action_code=" create ",
        )

        assert context.product_key == "platform"
        assert context.module_key is None
        assert context.form_key == "user.form"
        assert context.field_key is None
        assert context.action_code == "create"

    def test_all_missing(self) -> None:
        """全不提供时各字段为 None（只走全局级）。"""
        context = HelpContextInput.of()

        assert (context.product_key, context.module_key, context.form_key, context.field_key) == (
            None,
            None,
            None,
            None,
        )
        assert context.action_code is None


class TestBuildCandidates(UnitCase):
    """候选链构建：顺序、去重、末项全局。"""

    def test_full_chain_order(self) -> None:
        """字段 → 按钮 → 表单 → 模块 → 全局。"""
        candidates = build_help_candidates(
            _index(),
            HelpContextInput(
                product_key="platform",
                module_key="user",
                form_key="user.form",
                field_key="name",
                action_code="create",
            ),
        )

        assert [(item.level, item.help_key) for item in candidates] == [
            (HelpLevel.FIELD, _FIELD_KEY),
            (HelpLevel.ACTION, _BUTTON_KEY),
            (HelpLevel.ACTION, _ACTION_KEY),
            (HelpLevel.FORM, _FORM_KEY),
            (HelpLevel.MODULE, _MENU_KEY),
            (HelpLevel.GLOBAL, None),
        ]

    def test_empty_context_only_global(self) -> None:
        """全空上下文只剩全局级（唯一恒存在的候选）。"""
        candidates = build_help_candidates(_index(), HelpContextInput())

        assert len(candidates) == 1
        assert candidates[0].level is HelpLevel.GLOBAL
        assert has_anchor(candidates) is False

    def test_field_requires_form_key(self) -> None:
        """只给字段键、不给表单键时不产生字段候选。"""
        candidates = build_help_candidates(_index(), HelpContextInput(field_key="name"))

        assert [item.level for item in candidates] == [HelpLevel.GLOBAL]

    def test_duplicate_anchor_kept_once(self) -> None:
        """同一锚点出现在两级时只保留首次（字段级优先）。"""
        index = HelpAnchorIndex(
            forms=ConcurrentStableFrozenDict({"user.form": _FIELD_KEY}),
            fields=ConcurrentStableFrozenDict({("user.form", "name"): _FIELD_KEY}),
        )

        candidates = build_help_candidates(index, HelpContextInput(form_key="user.form", field_key="name"))

        assert [(item.level, item.help_key) for item in candidates] == [
            (HelpLevel.FIELD, _FIELD_KEY),
            (HelpLevel.GLOBAL, None),
        ]

    def test_action_with_business_prefix(self) -> None:
        """完整权限码拆成业务码 + 动作码，命中按钮锚点。"""
        candidates = build_help_candidates(
            _index(),
            HelpContextInput(form_key="user.form", action_code="user.form:create"),
        )

        assert [(item.level, item.help_key) for item in candidates] == [
            (HelpLevel.ACTION, _BUTTON_KEY),
            (HelpLevel.ACTION, _ACTION_KEY),
            (HelpLevel.FORM, _FORM_KEY),
            (HelpLevel.GLOBAL, None),
        ]

    def test_action_prefix_mismatch_skips_button(self) -> None:
        """带前缀且与表单不一致时不产生按钮候选，只剩动作码兜底。"""
        candidates = build_help_candidates(
            _index(),
            HelpContextInput(form_key="user.form", action_code="order:create"),
        )

        assert [(item.level, item.help_key) for item in candidates] == [
            (HelpLevel.ACTION, _ACTION_KEY),
            (HelpLevel.FORM, _FORM_KEY),
            (HelpLevel.GLOBAL, None),
        ]

    def test_bare_action_code_uses_form_key(self) -> None:
        """裸动作码按表单键定位按钮。"""
        candidates = build_help_candidates(
            _index(),
            HelpContextInput(form_key="user.form", action_code="create"),
        )

        assert candidates[0].help_key == _BUTTON_KEY

    def test_action_without_form_key(self) -> None:
        """无表单键时按钮候选的业务码为空（不命中按钮，仍有动作码兜底）。"""
        candidates = build_help_candidates(_index(), HelpContextInput(action_code="create"))

        assert [(item.level, item.help_key) for item in candidates] == [
            (HelpLevel.ACTION, _ACTION_KEY),
            (HelpLevel.GLOBAL, None),
        ]

    def test_module_anchors_platform_first_then_pk(self) -> None:
        """模块级按平台优先后主键升序（候选顺序确定）。"""
        index = HelpAnchorIndex(
            menus=ConcurrentStableFrozenList(
                (
                    HelpMenuAnchor(product="biz", module_key="user", help_key="biz:user:::", model_id=1),
                    HelpMenuAnchor(product="platform", module_key="user", help_key=_MENU_KEY, model_id=7),
                    HelpMenuAnchor(product="platform", module_key="user", help_key="platform:user2:::", model_id=3),
                    HelpMenuAnchor(product="platform", module_key="order", help_key="platform:order:::", model_id=4),
                )
            )
        )

        candidates = build_help_candidates(index, HelpContextInput(module_key="user", product_key="platform"))

        assert [item.help_key for item in candidates] == ["platform:user2:::", _MENU_KEY, None]

    def test_module_anchors_without_product_filter(self) -> None:
        """不给产品段时同模块段的两个产品锚点都进候选（平台优先）。"""
        candidates = build_help_candidates(_index(), HelpContextInput(module_key="user"))

        assert [item.help_key for item in candidates] == [_MENU_KEY, "biz:user:::", None]

    def test_has_anchor_true_when_any_key(self) -> None:
        """任一非全局锚点即视为「有锚点」（按钮显隐的另一半判据）。"""
        candidates = build_help_candidates(_index(), HelpContextInput(module_key="user", product_key="platform"))

        assert has_anchor(candidates) is True


class TestResolveContext(UnitCase):
    """解析编排：构建候选 → 交给内容侧。"""

    async def test_builds_candidates_when_not_given(self) -> None:
        """未传候选时按索引现构建，并把上下文键透传。"""
        resolver = _RecordingResolver()
        request = object()

        result = await resolve_help_context(
            index=_index(),
            context=HelpContextInput(form_key="user.form", action_code="create"),
            locale="zh-CN",
            resolver=resolver,
            request=request,
        )

        assert result.matched is False
        query = resolver.queries[0]
        assert query.locale == "zh-CN"
        assert query.form_key == "user.form"
        assert query.action_code == "create"
        assert [item.level for item in query.candidates] == [
            HelpLevel.ACTION,
            HelpLevel.ACTION,
            HelpLevel.FORM,
            HelpLevel.GLOBAL,
        ]
        assert resolver.requests[0] is request

    async def test_reuses_given_candidates(self) -> None:
        """调用方已构建候选时复用（避免重复构建）。"""
        resolver = _RecordingResolver()
        candidates = ConcurrentStableList(build_help_candidates(_index(), HelpContextInput()))

        await resolve_help_context(
            index=_index(),
            context=HelpContextInput(),
            locale="en-US",
            resolver=resolver,
            candidates=candidates,
        )

        query = resolver.queries[0]
        assert query.locale == "en-US"
        assert [(item.level, item.help_key) for item in query.candidates] == [(HelpLevel.GLOBAL, None)]
        assert resolver.requests[0] is None
