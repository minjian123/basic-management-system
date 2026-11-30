"""表单布局归一与三级解析与失效引用（Kiwi 3011）。

为什么钉住：布局是设计器产物与渲染输入之间唯一的结构契约——归一容错放宽会让脏配置在页面上白屏，
三级解析顺序错乱会让租户看到的不是自己那层布局，而这两种问题都不会在保存时立刻暴露。
"""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
)
from bms_core.core.exceptions import ParamError
from bms_core.formdesign.layout import (
    DEFAULT_LABEL_WIDTH,
    DEFAULT_LAYOUT_COLUMNS,
    DEFAULT_SECTION_KEY,
    DETAIL_WIDTH_RANGE,
    LABEL_WIDTH_RANGE,
    SECTION_COLUMNS,
    SECTION_KEY_PREFIX,
    FormLayout,
    LayoutDetailColumn,
    LayoutDictAdvanced,
    LayoutFieldRef,
    LayoutGroup,
    LayoutMain,
    LayoutQuery,
    LayoutSection,
    collect_field_keys,
    default_layout,
    dump_layout_config,
    empty_layout,
    find_duplicate_fields,
    is_layout_empty,
    layout_to_config,
    normalize_columns,
    normalize_detail_columns,
    normalize_field_refs,
    normalize_layout,
    parse_layout_config,
    resolve_layout_for_level,
    validate_layout_refs,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3011)

# pyright: reportUnknownArgumentType=false


class TestConstants(UnitCase):
    """常量口径（与前端 `form-layout.ts` 同源）。"""

    def test_constants(self) -> None:
        """列数白名单、缺省列数、标签宽与明细宽区间、缺省分区键与前缀。"""
        assert SECTION_COLUMNS == (1, 2, 3)
        assert DEFAULT_LAYOUT_COLUMNS == 3
        assert DEFAULT_LABEL_WIDTH == 100
        assert LABEL_WIDTH_RANGE == (0, 400)
        assert DETAIL_WIDTH_RANGE == (40, 800)
        assert DEFAULT_SECTION_KEY == "default"
        assert SECTION_KEY_PREFIX == "section-"


class TestNormalizeFieldRefs(UnitCase):
    """字段引用归一：剔空键、去重保序、并合跨列标记。"""

    def test_non_list_degrades_to_empty(self) -> None:
        """非列表输入回落空引用集。"""
        assert normalize_field_refs({"key": "a"}) == ConcurrentStableFrozenList(())

    def test_accepts_plain_strings_and_objects(self) -> None:
        """裸字符串与 `{key}` 两种写法都认，空白键剔除。"""
        refs = normalize_field_refs(["a", {"key": "b"}, "  ", {"key": ""}, {"key": 5}, None])

        assert [ref.key for ref in refs] == ["a", "b"]

    def test_duplicate_merges_cross_column_flag(self) -> None:
        """重复引用去重保序，任一写法带跨列则合并为跨列。"""
        refs = normalize_field_refs(["a", {"key": "a", "colSpan": True}, {"key": "b", "colspan": True}])

        assert list(refs) == [
            LayoutFieldRef(key="a", col_span=True),
            LayoutFieldRef(key="b", col_span=True),
        ]

    def test_duplicate_without_cross_column_keeps_flag(self) -> None:
        """已跨列的字段被无标记的重复引用命中时不回退标记。"""
        refs = normalize_field_refs([{"key": "a", "colSpan": True}, "a"])

        assert list(refs) == [LayoutFieldRef(key="a", col_span=True)]


class TestNormalizeColumns(UnitCase):
    """列数归一：仅 1 / 2 / 3 合法。"""

    def test_integer_values(self) -> None:
        """整数合法值原样生效，越界回落缺省。"""
        assert normalize_columns(1) == 1
        assert normalize_columns(3) == 3
        assert normalize_columns(4) == DEFAULT_LAYOUT_COLUMNS

    def test_boolean_falls_back(self) -> None:
        """布尔不算列数（先于整数判定拦截）。"""
        assert normalize_columns(True) == DEFAULT_LAYOUT_COLUMNS

    def test_string_values(self) -> None:
        """字符串解析成功且合法生效，非法回落缺省。"""
        assert normalize_columns(" 2 ") == 2
        assert normalize_columns("9") == DEFAULT_LAYOUT_COLUMNS
        assert normalize_columns("two") == DEFAULT_LAYOUT_COLUMNS

    def test_other_types_fall_back(self) -> None:
        """其它类型回落缺省。"""
        assert normalize_columns(None) == DEFAULT_LAYOUT_COLUMNS


class TestNormalizeDetailColumns(UnitCase):
    """明细列归一：去重保序、宽度夹取。"""

    def test_non_list_degrades_to_empty(self) -> None:
        """非列表输入回落空列集。"""
        assert normalize_detail_columns("amount") == ConcurrentStableFrozenList(())

    def test_keys_and_widths(self) -> None:
        """字符串与 `{key, width}` 混合：宽度夹取到区间，未给宽度的列不写宽度。"""
        columns = normalize_detail_columns(
            ["a", {"key": "b", "width": 5000}, {"key": "c", "width": 1}, "a", {"key": ""}]
        )

        assert list(columns) == [
            LayoutDetailColumn(key="a"),
            LayoutDetailColumn(key="b", width=DETAIL_WIDTH_RANGE[1]),
            LayoutDetailColumn(key="c", width=DETAIL_WIDTH_RANGE[0]),
        ]

    def test_unparsable_width_falls_back_to_zero(self) -> None:
        """宽度不可解析时回落 0（不抛错，渲染按 0 处理）。"""
        columns = normalize_detail_columns([{"key": "a", "width": "wide"}])

        assert list(columns) == [LayoutDetailColumn(key="a", width=0)]


class TestNormalizeLayout(UnitCase):
    """布局归一：缺省补确定值，失败引用不抛错。"""

    def test_non_mapping_degrades_to_empty(self) -> None:
        """非字典输入回落空布局。"""
        assert normalize_layout(None) == empty_layout()
        assert normalize_layout("main") == empty_layout()

    def test_missing_main_degrades_to_empty(self) -> None:
        """`main` 缺失或非对象回落空布局。"""
        assert normalize_layout({"query": {}}) == empty_layout()
        assert normalize_layout({"main": []}) == empty_layout()

    def test_form_layout_input_round_trips(self) -> None:
        """已是布局对象时经配置形态回转（幂等）。"""
        layout = FormLayout(
            main=LayoutMain(
                label_position="left",
                label_width=120,
                sections=ConcurrentStableFrozenList(
                    (
                        LayoutSection(
                            key="s1",
                            title="分区",
                            columns=2,
                            fields=ConcurrentStableFrozenList((LayoutFieldRef("a"),)),
                        ),
                    )
                ),
            )
        )

        assert normalize_layout(layout) == layout

    def test_sections_and_groups_normalization(self) -> None:
        """分区 / 分组缺键按序号生成，非对象项跳过，标题非字符串回落空串。"""
        layout = normalize_layout(
            {
                "main": {
                    "labelPosition": "left",
                    "labelWidth": 9999,
                    "sections": [
                        "skip-me",
                        {
                            "title": 5,
                            "columns": 2,
                            "fields": ["a"],
                            "groups": ["skip-me", {"fields": ["b"]}],
                        },
                        {"key": "given", "title": "标题", "columns": "bad"},
                    ],
                }
            }
        )

        assert layout.main.label_position == "left"
        assert layout.main.label_width == LABEL_WIDTH_RANGE[1]
        first, second = list(layout.main.sections)
        assert first.key == f"{SECTION_KEY_PREFIX}2"
        assert first.title == ""
        assert first.columns == 2
        assert next(iter(first.groups)).key == f"{SECTION_KEY_PREFIX}2-g2"
        assert second.key == "given"
        assert second.columns == DEFAULT_LAYOUT_COLUMNS

    def test_default_label_position_and_width(self) -> None:
        """未声明标签位置时按顶部，未声明宽度时不写宽度。"""
        layout = normalize_layout({"main": {"sections": []}})

        assert layout.main.label_position == "top"
        assert layout.main.label_width is None

    def test_query_detail_and_advanced_are_optional(self) -> None:
        """查询区 / 明细区 / 字典高级查询仅在有内容时生效。"""
        layout = normalize_layout(
            {
                "main": {"sections": []},
                "query": {"fields": []},
                "detail": {"columns": []},
                "dictAdvanced": {"fields": [], "operators": [], "columns": [], "scheme": ""},
            }
        )

        assert layout.query is None
        assert layout.detail is None
        assert layout.dict_advanced is None

    def test_query_detail_and_advanced_are_loaded(self) -> None:
        """三者有内容时按归一结果装配。"""
        layout = normalize_layout(
            {
                "main": {"sections": []},
                "query": {"fields": ["a", "a", "b"]},
                "detail": {"columns": [{"key": "c", "width": 100}]},
                "dictAdvanced": {
                    "fields": ["a"],
                    "operators": ["eq", 5, ""],
                    "columns": ["b"],
                    "scheme": "scheme-1",
                },
            }
        )

        assert layout.query == LayoutQuery(fields=ConcurrentStableFrozenList(("a", "b")))
        assert layout.detail == ConcurrentStableFrozenList((LayoutDetailColumn(key="c", width=100),))
        assert layout.dict_advanced == LayoutDictAdvanced(
            fields=ConcurrentStableFrozenList(("a",)),
            operators=ConcurrentStableFrozenList(("eq",)),
            columns=ConcurrentStableFrozenList(("b",)),
            scheme="scheme-1",
        )

    def test_advanced_with_non_list_operators_and_non_string_scheme(self) -> None:
        """操作符非列表时按空集合，方案标识非字符串时不写。"""
        layout = normalize_layout(
            {"main": {"sections": []}, "dictAdvanced": {"fields": ["a"], "operators": "eq", "scheme": 5}}
        )

        assert layout.dict_advanced is not None
        assert len(layout.dict_advanced.operators) == 0
        assert layout.dict_advanced.scheme is None


class TestLayoutConfigRoundTrip(UnitCase):
    """布局 ↔ `layout_config` 文本。"""

    def test_config_text_round_trips(self) -> None:
        """序列化后解析回等价布局（含查询 / 明细 / 高级查询与跨列标记）。"""
        layout = FormLayout(
            main=LayoutMain(
                label_position="top",
                sections=ConcurrentStableFrozenList(
                    (
                        LayoutSection(
                            key="s1",
                            title="",
                            columns=3,
                            fields=ConcurrentStableFrozenList(
                                (LayoutFieldRef("a", col_span=True), LayoutFieldRef("b"))
                            ),
                            groups=ConcurrentStableFrozenList(
                                (
                                    LayoutGroup(
                                        key="g1",
                                        title="组",
                                        fields=ConcurrentStableFrozenList((LayoutFieldRef("c"),)),
                                    ),
                                )
                            ),
                        ),
                    )
                ),
            ),
            query=LayoutQuery(fields=ConcurrentStableFrozenList(("a",))),
            detail=ConcurrentStableFrozenList((LayoutDetailColumn(key="b"), LayoutDetailColumn(key="c", width=120))),
            dict_advanced=LayoutDictAdvanced(
                fields=ConcurrentStableFrozenList(("a",)),
                operators=ConcurrentStableFrozenList(("eq",)),
                columns=ConcurrentStableFrozenList(("b",)),
                scheme="s",
            ),
        )

        config = layout_to_config(layout)
        text = dump_layout_config(layout)
        main = dict(cast("Any", config["main"]))

        assert main["labelPosition"] == "top"
        assert parse_layout_config(text) == layout
        assert json.loads(text)["main"]["sections"][0]["fields"][0] == {"key": "a", "colSpan": True}
        assert json.loads(text)["detail"]["columns"][0] == {"key": "b"}

    def test_config_skips_absent_parts(self) -> None:
        """未配置查询 / 明细 / 高级查询时不写对应键；无标签宽度时不写。"""
        config = dict(layout_to_config(empty_layout()))
        main = dict(cast("Any", config["main"]))

        assert set(config) == {"main"}
        assert "labelWidth" not in main

    def test_advanced_all_empty_is_not_written(self) -> None:
        """高级查询对象存在但四段全空时不写该键（避免空壳配置）。"""
        layout = FormLayout(
            main=LayoutMain(label_position="top"),
            dict_advanced=LayoutDictAdvanced(
                fields=ConcurrentStableFrozenList(()),
                operators=ConcurrentStableFrozenList(()),
                columns=ConcurrentStableFrozenList(()),
                scheme=None,
            ),
        )

        assert "dictAdvanced" not in dict(layout_to_config(layout))

    def test_broken_json_raises_param_error(self) -> None:
        """库内 JSON 损坏抛参数错误（10001；属配置异常，与渲染容错口径不同）。"""
        with pytest.raises(ParamError) as exc:
            parse_layout_config("{broken")

        assert exc.value.code == 10001
        assert "布局配置 JSON 非法" in str(exc.value)


class TestIsLayoutEmpty(UnitCase):
    """空布局判定。"""

    def test_none_is_empty(self) -> None:
        """None 视为空。"""
        assert is_layout_empty(None) is True

    def test_layout_without_refs_is_empty(self) -> None:
        """无字段引用且无分组引用即为空。"""
        assert is_layout_empty(normalize_layout({"main": {"sections": [{"fields": []}]}})) is True

    def test_section_fields_make_it_non_empty(self) -> None:
        """分区内有字段引用即非空。"""
        assert is_layout_empty(normalize_layout({"main": {"sections": [{"fields": ["a"]}]}})) is False

    def test_group_fields_make_it_non_empty(self) -> None:
        """分组内有字段引用即非空。"""
        layout = normalize_layout({"main": {"sections": [{"groups": [{"fields": ["a"]}]}]}})

        assert is_layout_empty(layout) is False


class TestDefaultLayout(UnitCase):
    """空布局回退：按字段清单顺序生成默认栅格。"""

    def test_skips_disabled_and_inactive_and_keyless(self) -> None:
        """跳过停用、非启用状态与无键字段，保序保留其余。"""
        layout = default_layout(
            ConcurrentStableFrozenList(
                (
                    ConcurrentStableDict({"key": "a"}),
                    ConcurrentStableDict({"key": "b", "disabled": True}),
                    ConcurrentStableDict({"key": "c", "status": "disabled"}),
                    ConcurrentStableDict({"key": "d", "status": ""}),
                    ConcurrentStableDict({"key": ""}),
                    ConcurrentStableDict({"key": 5}),
                    ConcurrentStableDict({"key": "e", "status": "active"}),
                    ConcurrentStableDict({"key": "f", "status": 1}),
                )
            ),
            columns=2,
        )

        section = next(iter(layout.main.sections))
        assert section.key == DEFAULT_SECTION_KEY
        assert section.columns == 2
        assert [ref.key for ref in section.fields] == ["a", "d", "e", "f"]

    def test_default_columns(self) -> None:
        """未声明列数时取缺省 3 列。"""
        layout = default_layout(ConcurrentStableFrozenList(()))

        section = next(iter(layout.main.sections))
        assert section.columns == DEFAULT_LAYOUT_COLUMNS
        assert len(section.fields) == 0


class TestCollectAndValidate(UnitCase):
    """字段键收集、重复识别与失效引用校验。"""

    def test_collect_from_all_parts(self) -> None:
        """主表 / 分组 / 查询 / 明细 / 高级查询全部收齐，去重保序。"""
        layout = normalize_layout(
            {
                "main": {"sections": [{"fields": ["a"], "groups": [{"fields": ["b", "a"]}]}]},
                "query": {"fields": ["c"]},
                "detail": {"columns": ["d", "a"]},
                "dictAdvanced": {"fields": ["e"], "columns": ["f", "c"]},
            }
        )

        assert list(collect_field_keys(layout)) == ["a", "b", "c", "d", "e", "f"]

    def test_collect_none_returns_empty(self) -> None:
        """布局为 None 时返回空键序。"""
        assert collect_field_keys(None) == ConcurrentStableFrozenList(())

    def test_duplicates_detected_once(self) -> None:
        """同一字段被引用三次也只报一次。"""
        layout = normalize_layout(
            {"main": {"sections": [{"fields": ["a"]}, {"fields": ["a", "b"]}, {"fields": ["a"]}]}}
        )

        assert list(find_duplicate_fields(layout)) == ["a"]

    def test_validate_reports_four_issue_kinds(self) -> None:
        """失效 / 停用 / 重复 / 空分区四类问题一次汇总，不抛错。"""
        layout = normalize_layout(
            {
                "main": {
                    "sections": [
                        {"key": "s1", "fields": ["ghost", "off", "a"]},
                        {"key": "s2", "fields": ["a"]},
                        {"key": "s3"},
                    ]
                }
            }
        )

        issues = list(
            validate_layout_refs(
                layout,
                known_keys=ConcurrentStableFrozenList(("a", "off")),
                disabled_keys=ConcurrentStableFrozenList(("off",)),
            )
        )

        kinds = [(issue.kind, issue.field_key or issue.section_key) for issue in issues]
        assert kinds == [
            ("unknown-field", "ghost"),
            ("disabled-field", "off"),
            ("duplicate-field", "a"),
            ("empty-section", "s3"),
        ]

    def test_validate_passes_for_clean_layout(self) -> None:
        """无问题时返回空清单。"""
        layout = normalize_layout({"main": {"sections": [{"fields": ["a"]}]}})

        assert (
            len(
                validate_layout_refs(
                    layout,
                    known_keys=ConcurrentStableFrozenList(("a",)),
                    disabled_keys=ConcurrentStableFrozenList(()),
                )
            )
            == 0
        )

    def test_section_with_groups_is_not_empty(self) -> None:
        """分区只有分组、无字段引用时不算空分区。"""
        layout = normalize_layout({"main": {"sections": [{"groups": [{"fields": ["a"]}]}]}})

        assert (
            len(
                validate_layout_refs(
                    layout,
                    known_keys=ConcurrentStableFrozenList(("a",)),
                    disabled_keys=ConcurrentStableFrozenList(()),
                )
            )
            == 0
        )


class TestResolveLayoutForLevel(UnitCase):
    """三级解析：角色视图 → 租户覆盖 → 平台默认。"""

    def _levels(self) -> ConcurrentStableFrozenDict[str, FormLayout]:
        return ConcurrentStableFrozenDict(
            {
                "role": empty_layout(),
                "tenant": normalize_layout({"main": {"sections": [{"fields": ["a"]}]}}),
                "platform": normalize_layout({"main": {"sections": [{"fields": ["b"]}]}}),
            }
        )

    def test_role_level_skips_empty_role_layout(self) -> None:
        """角色层为空布局时继续回退到租户层。"""
        layout, source = resolve_layout_for_level(self._levels(), "role")

        assert source == "tenant"
        assert list(collect_field_keys(layout)) == ["a"]

    def test_tenant_level_prefers_tenant_over_platform(self) -> None:
        """租户层解析顺序为租户 → 平台。"""
        layout, source = resolve_layout_for_level(self._levels(), "tenant")

        assert source == "tenant"
        assert layout is not None

    def test_platform_level_only_considers_platform(self) -> None:
        """平台层只认平台布局。"""
        layout, source = resolve_layout_for_level(self._levels(), "platform")

        assert source == "platform"
        assert list(collect_field_keys(layout)) == ["b"]

    def test_all_levels_missing_returns_empty_source(self) -> None:
        """三层皆缺（或皆空）时返回 None 与 `empty`。"""
        layout, source = resolve_layout_for_level(ConcurrentStableFrozenDict({}), "role")

        assert layout is None
        assert source == "empty"


class TestLayoutEdges(UnitCase):
    """边界：不可解析的标签宽度、非列表分区、只有空分组的分区。"""

    def test_bool_and_unsupported_label_width(self) -> None:
        """布尔宽度不被当数值（回落缺省），列表等无法解析的宽度同样回落。"""
        boolean = normalize_layout({"main": {"sections": [], "labelWidth": True}})
        unsupported = normalize_layout({"main": {"sections": [], "labelWidth": []}})

        assert boolean.main.label_width == DEFAULT_LABEL_WIDTH
        assert unsupported.main.label_width == DEFAULT_LABEL_WIDTH

    def test_non_list_sections_are_ignored(self) -> None:
        """`sections` 不是列表时按无分区处理（不抛错）。"""
        layout = normalize_layout({"main": {"sections": "s1"}})

        assert len(list(layout.main.sections)) == 0

    def test_section_with_empty_group_stays_empty(self) -> None:
        """分区只有空分组时仍判为空布局。"""
        layout = normalize_layout({"main": {"sections": [{"groups": [{"fields": []}]}]}})

        assert is_layout_empty(layout) is True
