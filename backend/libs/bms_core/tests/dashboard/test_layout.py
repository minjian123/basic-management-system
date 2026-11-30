"""工作台布局归一与严格校验（Kiwi 3056）。

为什么钉住：模板与个人布局共用同一份结构——保存期不严格会让越界 / 重叠 / 重复码进库，读取期
不宽容会让一条脏配置把整页打成白屏。两态共用一份解析实现（本文件同时钉住两种模式）。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false

from __future__ import annotations

import json

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.dashboard import layout as parse_layout_module
from bms_core.dashboard.layout import (
    CARD_CODE_PATTERN,
    CHART_TYPES,
    DEFAULT_CARD_HEIGHT,
    DEFAULT_CARD_WIDTH,
    GRID_COLUMNS,
    MAX_CARD_HEIGHT,
    MAX_CARD_WIDTH,
    MAX_LAYOUT_CARDS,
    MIN_CARD_HEIGHT,
    MIN_CARD_WIDTH,
    CardPlacement,
    CardSize,
    DashboardLayout,
    filter_placements,
    is_layout_empty,
    is_valid_card_code,
    layout_json,
    load_layout_config,
    minimal_layout,
    normalize_layout,
    parse_layout,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3056)


def _sizes() -> ConcurrentStableFrozenDict[str, CardSize]:
    """卡片默认尺寸表（`todo` 6×3，其余未登记）。

    Returns:
        ConcurrentStableFrozenDict[str, CardSize]: 尺寸表。
    """
    return ConcurrentStableFrozenDict({"todo": CardSize(code="todo", width=6, height=3)})


def _layout(*cards: CardPlacement) -> DashboardLayout:
    """构造布局。

    Args:
        *cards: 卡片放置清单。

    Returns:
        DashboardLayout: 布局。
    """
    return DashboardLayout(cards=ConcurrentStableFrozenList(cards))


def _reasons(issues: object) -> ConcurrentStableList[str]:
    """取问题项原因清单。

    Args:
        issues: 问题项序列。

    Returns:
        ConcurrentStableList[str]: 原因清单。
    """
    return ConcurrentStableList(item.reason for item in issues)  # type: ignore[union-attr]


class TestConstantsAndCode(UnitCase):
    """常量与卡片标识形态。"""

    def test_grid_and_size_limits(self) -> None:
        """网格与卡片尺寸区间。"""
        assert GRID_COLUMNS == 12
        assert (MIN_CARD_WIDTH, MAX_CARD_WIDTH) == (2, 12)
        assert (MIN_CARD_HEIGHT, MAX_CARD_HEIGHT) == (2, 6)
        assert (DEFAULT_CARD_WIDTH, DEFAULT_CARD_HEIGHT) == (4, 2)
        assert MAX_LAYOUT_CARDS == 24
        assert CARD_CODE_PATTERN == r"^[a-z][a-z0-9_]{1,63}$"
        assert "line" in CHART_TYPES
        assert "map" in CHART_TYPES

    @pytest.mark.parametrize(
        ("code", "expected"),
        (
            ("ab", True),
            ("todo_list", True),
            ("a", False),
            ("A1", False),
            ("1ab", False),
            ("_ab", False),
            ("a" * 65, False),
        ),
    )
    def test_card_code_shape(self, code: str, expected: bool) -> None:
        """卡片标识：小写字母开头、2~64 位。"""
        assert is_valid_card_code(code) is expected


class TestParseStrict(UnitCase):
    """保存期严格解析：问题项逐类产出。"""

    def test_structure_not_mapping(self) -> None:
        """整体不是对象：结构问题，布局为空。"""
        layout, issues = parse_layout(["not-a-mapping"], sizes=_sizes())

        assert not layout.cards
        assert _reasons(issues) == ["structure"]

    def test_cards_not_sequence(self) -> None:
        """`cards` 不是数组（字符串 / 标量）：结构问题。"""
        layout, issues = parse_layout({"cards": "todo"}, sizes=_sizes())

        assert not layout.cards
        assert _reasons(issues) == ["structure"]

    def test_missing_cards_defaults_to_empty(self) -> None:
        """缺 `cards` 键：按空数组处理（无问题）。"""
        layout, issues = parse_layout({}, sizes=_sizes())

        assert not layout.cards
        assert not issues

    def test_too_many_cards(self) -> None:
        """超过卡片数上限：严格模式直接拒收（空布局）。"""
        raw = {"cards": [{"code": f"c{index}"} for index in range(MAX_LAYOUT_CARDS + 1)]}

        layout, issues = parse_layout(raw, sizes=_sizes())

        assert not layout.cards
        assert _reasons(issues) == ["too-many-cards"]

    def test_non_mapping_item_is_structure_issue(self) -> None:
        """数组元素不是对象：结构问题并跳过。"""
        layout, issues = parse_layout({"cards": [1]}, sizes=_sizes())

        assert not layout.cards
        assert _reasons(issues) == ["structure"]

    def test_invalid_code_is_skipped(self) -> None:
        """卡片标识非法：记 `code-invalid` 并跳过。"""
        layout, issues = parse_layout({"cards": [{"code": "BAD"}]}, sizes=_sizes())

        assert not layout.cards
        assert _reasons(issues) == ["code-invalid"]

    def test_duplicate_code_keeps_first(self) -> None:
        """重复标识：记 `duplicate-code`，保留首个。"""
        layout, issues = parse_layout(
            {"cards": [{"code": "todo", "x": 0, "y": 0}, {"code": "todo", "x": 6, "y": 0}]},
            sizes=_sizes(),
        )

        assert len(layout.cards) == 1
        assert layout.cards[0].x == 0
        assert _reasons(issues) == ["duplicate-code"]

    def test_invalid_size_is_skipped_in_strict_mode(self) -> None:
        """宽 / 高非整数：记 `size-invalid`，严格模式跳过该卡片。"""
        layout, issues = parse_layout({"cards": [{"code": "todo", "w": "abc"}]}, sizes=_sizes())

        assert not layout.cards
        assert _reasons(issues) == ["size-invalid"]

    def test_width_and_height_out_of_range(self) -> None:
        """宽超上限 / 高超上限：记问题项并夹取到合法区间。"""
        layout, issues = parse_layout({"cards": [{"code": "todo", "w": 13, "h": 9}]}, sizes=_sizes())

        assert _reasons(issues) == ["width-out-of-range", "height-out-of-range"]
        placement = layout.cards[0]
        assert (placement.w, placement.h) == (MAX_CARD_WIDTH, MAX_CARD_HEIGHT)

    def test_position_not_integer(self) -> None:
        """x / y 非整数：记 `position-out-of-range` 并回落自动排布。"""
        layout, issues = parse_layout({"cards": [{"code": "todo", "x": "aa", "y": "bb"}]}, sizes=_sizes())

        assert _reasons(issues) == ["position-out-of-range", "position-out-of-range"]
        assert (layout.cards[0].x, layout.cards[0].y) == (0, 0)

    def test_position_beyond_grid(self) -> None:
        """x 超网格 / y 为负：记问题项并夹取。"""
        layout, issues = parse_layout({"cards": [{"code": "todo", "x": 10, "y": -3}]}, sizes=_sizes())

        assert _reasons(issues) == ["position-out-of-range", "position-out-of-range"]
        placement = layout.cards[0]
        assert placement.x == GRID_COLUMNS - placement.w
        assert placement.y == 0

    def test_overlap_is_reported(self) -> None:
        """两张可见卡片网格重叠：记 `overlap`。"""
        _layout_value, issues = parse_layout(
            {
                "cards": [
                    {"code": "todo", "x": 0, "y": 0, "w": 6, "h": 2},
                    {"code": "note", "x": 2, "y": 0, "w": 4, "h": 2},
                ]
            },
            sizes=_sizes(),
        )

        assert _reasons(issues) == ["overlap"]

    def test_invisible_cards_do_not_overlap(self) -> None:
        """不可见卡片不占网格、不参与重叠判定。"""
        _layout_value, issues = parse_layout(
            {
                "cards": [
                    {"code": "todo", "x": 0, "y": 0, "w": 6, "h": 2},
                    {"code": "note", "x": 0, "y": 0, "w": 6, "h": 2, "visible": False},
                ]
            },
            sizes=_sizes(),
        )

        assert not issues


class TestNormalize(UnitCase):
    """读取期容错归一：夹取、丢弃、自动排布。"""

    def test_structure_error_yields_empty_layout(self) -> None:
        """结构非法：返回空布局（不抛错）。"""
        assert not normalize_layout("garbage", sizes=_sizes()).cards
        assert not normalize_layout({"cards": 5}, sizes=_sizes()).cards

    def test_clamps_and_drops_invalid_items(self) -> None:
        """越界夹取、非法尺寸项丢弃（容错模式不跳过整条）。"""
        layout = normalize_layout(
            {
                "cards": [
                    {"code": "todo", "w": 20, "h": 1},
                    {"code": "BAD"},
                    {"code": "note", "x": 99, "y": -5},
                ]
            },
            sizes=_sizes(),
        )

        assert [item.code for item in layout.cards] == ["todo", "note"]
        todo = layout.cards[0]
        assert (todo.w, todo.h) == (MAX_CARD_WIDTH, MIN_CARD_HEIGHT)
        note = layout.cards[1]
        assert (note.x, note.y) == (GRID_COLUMNS - note.w, 0)

    def test_invalid_size_falls_back_to_default(self) -> None:
        """宽 / 高非整数：容错模式回落默认尺寸（不丢弃）。"""
        layout = normalize_layout({"cards": [{"code": "todo", "w": True, "h": 1.5}]}, sizes=_sizes())

        placement = layout.cards[0]
        assert (placement.w, placement.h) == (6, 3)

    def test_float_and_string_numbers_are_accepted(self) -> None:
        """整数值浮点与数字字符串照收（JSON 与表单两种来源）。"""
        layout = normalize_layout({"cards": [{"code": "todo", "w": 6.0, "h": "3"}]}, sizes=_sizes())

        placement = layout.cards[0]
        assert (placement.w, placement.h) == (6, 3)

    def test_unknown_code_size_falls_back_to_global_default(self) -> None:
        """未登记默认尺寸的卡片：回落全局缺省（4×2）。"""
        layout = normalize_layout({"cards": [{"code": "note"}]}, sizes=_sizes())

        placement = layout.cards[0]
        assert (placement.w, placement.h) == (DEFAULT_CARD_WIDTH, DEFAULT_CARD_HEIGHT)

    def test_missing_position_flows_into_rows(self) -> None:
        """缺位置：行流式排布，放不下自动换行。"""
        sizes = ConcurrentStableFrozenDict(
            {
                "wide_a": CardSize(code="wide_a", width=8, height=2),
                "wide_b": CardSize(code="wide_b", width=8, height=3),
            }
        )

        layout = normalize_layout({"cards": [{"code": "wide_a"}, {"code": "wide_b"}]}, sizes=sizes)

        assert [(item.x, item.y) for item in layout.cards] == [(0, 0), (0, 2)]

    def test_explicit_row_end_advances_cursor(self) -> None:
        """显式给出贴右边界的位置后，后续自动排布另起一行。"""
        layout = normalize_layout(
            {
                "cards": [
                    {"code": "todo", "x": 6, "y": 0, "w": 6, "h": 2},
                    {"code": "note"},
                ]
            },
            sizes=_sizes(),
        )

        assert [(item.x, item.y) for item in layout.cards] == [(6, 0), (0, 2)]

    def test_non_boolean_visible_defaults_true(self) -> None:
        """`visible` 非布尔：按可见处理。"""
        layout = normalize_layout({"cards": [{"code": "todo", "visible": 0}]}, sizes=_sizes())

        assert layout.cards[0].visible is True

    def test_too_many_cards_is_kept_in_lenient_mode(self) -> None:
        """容错模式超量：记问题项但仍解析（不整份丢弃）。"""
        raw = {"cards": [{"code": f"c{index}"} for index in range(MAX_LAYOUT_CARDS + 1)]}

        layout, issues = parse_layout_module._parse(raw, sizes=_sizes(), strict=False)

        assert len(layout.cards) == MAX_LAYOUT_CARDS + 1
        assert _reasons(issues) == ["too-many-cards"]


class TestMinimalLayout(UnitCase):
    """空回退最小布局。"""

    def test_flows_into_rows(self) -> None:
        """按给定顺序行流式排布，每行不超过 12 列。"""
        sizes = ConcurrentStableFrozenList(
            (
                CardSize(code="a", width=6, height=2),
                CardSize(code="b", width=6, height=3),
                CardSize(code="c", width=6, height=2),
            )
        )

        layout = minimal_layout(sizes)

        assert [(item.code, item.x, item.y) for item in layout.cards] == [("a", 0, 0), ("b", 6, 0), ("c", 0, 3)]

    def test_clamps_oversized_card(self) -> None:
        """默认尺寸越界：夹取后再排布。"""
        layout = minimal_layout(ConcurrentStableFrozenList((CardSize(code="huge", width=20, height=9),)))

        placement = layout.cards[0]
        assert (placement.w, placement.h) == (MAX_CARD_WIDTH, MAX_CARD_HEIGHT)

    def test_empty_input(self) -> None:
        """无卡片：空布局。"""
        assert not minimal_layout(ConcurrentStableFrozenList()).cards


class TestEmptyAndFilter(UnitCase):
    """空布局判定与按注册表过滤。"""

    def test_empty_when_no_visible_cards(self) -> None:
        """无可见卡片即视为空（继续回退下一级）。"""
        assert is_layout_empty(_layout(CardPlacement(code="todo", visible=False))) is True
        assert is_layout_empty(_layout()) is True
        assert is_layout_empty(_layout(CardPlacement(code="todo"))) is False

    def test_filter_keeps_enabled(self) -> None:
        """已注册且启用：保留。"""
        layout = _layout(CardPlacement(code="todo"), CardPlacement(code="note"), CardPlacement(code="off"))

        filtered, issues = filter_placements(
            layout,
            enabled=ConcurrentStableFrozenDict({"todo": True, "note": True, "off": False}),
        )

        assert [item.code for item in filtered.cards] == ["todo", "note"]
        assert _reasons(issues) == ["card_disabled"]

    def test_filter_drops_unknown(self) -> None:
        """未注册卡片：剔除并记 `card_unknown`。"""
        filtered, issues = filter_placements(
            _layout(CardPlacement(code="ghost")),
            enabled=ConcurrentStableFrozenDict({"todo": True}),
        )

        assert not filtered.cards
        assert _reasons(issues) == ["card_unknown"]


class TestJsonRoundTrip(UnitCase):
    """落库形态：布局 ↔ JSON 文本。"""

    def test_layout_json_round_trip(self) -> None:
        """转文本再读回归一：位置尺寸与可见性保持。"""
        layout = _layout(CardPlacement(code="todo", x=2, y=1, w=6, h=3, visible=False))

        text = layout_json(layout)
        restored = normalize_layout(load_layout_config(text), sizes=_sizes())

        assert json.loads(text)["cards"][0] == {
            "code": "todo",
            "x": 2,
            "y": 1,
            "w": 6,
            "h": 3,
            "visible": False,
        }
        assert restored.cards[0] == layout.cards[0]

    def test_layout_json_is_not_escaped(self) -> None:
        """JSON 文本不转义非 ASCII（便于库内排查与人工比对）。"""
        text = layout_json(_layout(CardPlacement(code="todo", w=4, h=2)))

        assert "\\u" not in text

    def test_bad_json_falls_back_to_empty_mapping(self) -> None:
        """坏 JSON / 非字符串：回落空映射（由归一成空布局）。"""
        assert load_layout_config("{not-json") == {}
        assert load_layout_config(None) == {}  # type: ignore[arg-type]
        assert not normalize_layout(load_layout_config("{not-json"), sizes=_sizes()).cards
