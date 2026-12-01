"""帮助文章目标校验（Kiwi 3121）：目标类型映射、锚点形态匹配、可解析性判定。"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict
from bms_core.help.anchors import HelpAnchorKind
from bms_core.help.values import (
    TARGET_TYPE_ACTION,
    TARGET_TYPE_FIELD,
    TARGET_TYPE_FORM,
    TARGET_TYPE_GLOBAL,
    TARGET_TYPE_MODULE,
    TARGET_TYPES,
)
from bms_platform.domains.help import targets
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3121)

_MENU_KEY = "prod:mod:::"
_FORM_KEY = "prod:mod:form::"
_FIELD_KEY = "prod:mod:form:field:"
_BUTTON_KEY = "prod:mod:form::btn"
_ACTION_KEY = "platform::::act"


class TestTargetTypeMapping(PlatformUnitCase):
    """目标类型 → 允许锚点节点类型的静态映射。"""

    async def test_mapping_covers_four_referencing_types(self) -> None:
        """映射表只含四类需要引用锚点的目标类型（`global` 不引用锚点，不在表内）。"""
        assert set(targets.TARGET_ANCHOR_KINDS) == {
            TARGET_TYPE_MODULE,
            TARGET_TYPE_FORM,
            TARGET_TYPE_FIELD,
            TARGET_TYPE_ACTION,
        }
        assert TARGET_TYPE_GLOBAL not in targets.TARGET_ANCHOR_KINDS

    async def test_allowed_kinds_per_type(self) -> None:
        """模块 → 菜单、表单 → 表单、字段 → 字段、动作 → 按钮或动作码。"""
        assert list(targets.allowed_anchor_kinds(TARGET_TYPE_MODULE) or ()) == [HelpAnchorKind.MENU]
        assert list(targets.allowed_anchor_kinds(TARGET_TYPE_FORM) or ()) == [HelpAnchorKind.FORM]
        assert list(targets.allowed_anchor_kinds(TARGET_TYPE_FIELD) or ()) == [HelpAnchorKind.FIELD]
        assert list(targets.allowed_anchor_kinds(TARGET_TYPE_ACTION) or ()) == [
            HelpAnchorKind.BUTTON,
            HelpAnchorKind.ACTION,
        ]

    async def test_allowed_kinds_none_for_global_and_unknown(self) -> None:
        """`global` 与未知类型都没有允许的锚点节点类型。"""
        assert targets.allowed_anchor_kinds(TARGET_TYPE_GLOBAL) is None
        assert targets.allowed_anchor_kinds("unknown") is None

    async def test_is_known_target_type(self) -> None:
        """值域内五种类型均认得，其余不认得。"""
        for name in TARGET_TYPES:
            assert targets.is_known_target_type(name) is True
        assert targets.is_known_target_type("menu") is False
        assert targets.is_known_target_type("") is False


class TestTargetKeyMatching(PlatformUnitCase):
    """锚点键形态与目标类型的匹配（不含存在性）。"""

    async def test_module_matches_menu_shape(self) -> None:
        """模块目标接受菜单形态（首两段非空）的锚点。"""
        assert targets.target_key_matches(TARGET_TYPE_MODULE, _MENU_KEY) is True

    async def test_form_and_field_shapes(self) -> None:
        """表单目标接受三段锚点、字段目标接受四段锚点。"""
        assert targets.target_key_matches(TARGET_TYPE_FORM, _FORM_KEY) is True
        assert targets.target_key_matches(TARGET_TYPE_FIELD, _FIELD_KEY) is True

    async def test_action_accepts_button_and_action_shapes(self) -> None:
        """动作目标接受按钮形态（1/2/3/5 段）与动作码形态（1/5 段）。"""
        assert targets.target_key_matches(TARGET_TYPE_ACTION, _BUTTON_KEY) is True
        assert targets.target_key_matches(TARGET_TYPE_ACTION, _ACTION_KEY) is True

    async def test_shape_mismatch_rejected(self) -> None:
        """形态与类型不符一律不匹配（动作码形态不能当模块锚点）。"""
        assert targets.target_key_matches(TARGET_TYPE_MODULE, _ACTION_KEY) is False
        assert targets.target_key_matches(TARGET_TYPE_FORM, _MENU_KEY) is False

    async def test_global_or_blank_never_matches(self) -> None:
        """`global` 不引用锚点；空白键直接不匹配。"""
        assert targets.target_key_matches(TARGET_TYPE_GLOBAL, _MENU_KEY) is False
        assert targets.target_key_matches(TARGET_TYPE_MODULE, "   ") is False


class TestTargetProblem(PlatformUnitCase):
    """目标可解析性判定（存在性 + 类型匹配）。"""

    async def test_global_always_resolvable(self) -> None:
        """`global` 目标不需要锚点，恒可解析。"""
        anchors = ConcurrentStableFrozenDict({_MENU_KEY: HelpAnchorKind.MENU})

        assert targets.target_problem(TARGET_TYPE_GLOBAL, "", anchors) is None

    async def test_missing_anchor_reported(self) -> None:
        """锚点不存在时给出可读原因（含类型与键）。"""
        problem = targets.target_problem(TARGET_TYPE_MODULE, _MENU_KEY, ConcurrentStableFrozenDict())

        assert problem is not None
        assert problem.startswith("锚点不存在")
        assert _MENU_KEY in problem

    async def test_kind_mismatch_reported(self) -> None:
        """锚点存在但节点类型不符时给出实际类型。"""
        anchors = ConcurrentStableFrozenDict({_MENU_KEY: HelpAnchorKind.ACTION})

        problem = targets.target_problem(TARGET_TYPE_MODULE, _MENU_KEY, anchors)

        assert problem is not None
        assert problem.startswith("锚点类型不匹配")
        assert HelpAnchorKind.ACTION.value in problem

    async def test_unknown_type_with_existing_anchor_is_mismatch(self) -> None:
        """未知目标类型即使锚点存在也判为不匹配（没有允许类型集合）。"""
        anchors = ConcurrentStableFrozenDict({_ACTION_KEY: HelpAnchorKind.ACTION})

        problem = targets.target_problem("unknown", _ACTION_KEY, anchors)

        assert problem is not None
        assert problem.startswith("锚点类型不匹配")

    async def test_matched_anchor_returns_none(self) -> None:
        """锚点存在且类型匹配时无可解析问题。"""
        anchors = ConcurrentStableFrozenDict({_ACTION_KEY: HelpAnchorKind.ACTION, _BUTTON_KEY: HelpAnchorKind.BUTTON})

        assert targets.target_problem(TARGET_TYPE_ACTION, _ACTION_KEY, anchors) is None
        assert targets.target_problem(TARGET_TYPE_ACTION, _BUTTON_KEY, anchors) is None
