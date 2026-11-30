"""表单字段属性归一与规则编译与默认值校验（Kiwi 3008）。

为什么钉住：属性是「前端声明什么、后端校验什么」的唯一事实源——归一放宽会让脏配置进库（渲染期再炸），
保存期校验放松会让「必填 / 长度 / 范围 / 正则 / 选项集」在网上失效，而这类失效只在业务数据出错时才暴露。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.exceptions import FormAttrInvalidError
from bms_core.formdesign.attrs import (
    COMPILED_RULE_KINDS,
    FIELD_RULE_KINDS,
    MAX_PATTERN_LENGTH,
    MAX_PLACEHOLDER_LENGTH,
    FieldAttrs,
    FieldRule,
    compile_rules,
    dump_attrs,
    dump_attrs_config,
    normalize_attrs,
    parse_attrs_config,
    resolve_default,
    validate_attrs,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3008)


class TestConstants(UnitCase):
    """规则种类白名单与上限。"""

    def test_rule_kinds(self) -> None:
        """五类规则与可编译集合同源（分列常量便于将来编译期收窄）。"""
        assert tuple(FIELD_RULE_KINDS) == ("required", "length", "range", "pattern", "options")
        assert tuple(COMPILED_RULE_KINDS) == tuple(FIELD_RULE_KINDS)
        assert MAX_PATTERN_LENGTH == 512
        assert MAX_PLACEHOLDER_LENGTH == 255


class TestNormalizeAttrs(UnitCase):
    """归一：缺省补空、未知键丢弃、规则按白名单过滤。"""

    def test_field_attrs_passes_through(self) -> None:
        """已是值对象时原样返回（幂等）。"""
        attrs = FieldAttrs(required=True)

        assert normalize_attrs(attrs) is attrs

    def test_non_mapping_degrades_to_empty(self) -> None:
        """非字典输入回落空属性（装载容错，不白屏）。"""
        assert normalize_attrs(None) == FieldAttrs()
        assert normalize_attrs("required") == FieldAttrs()

    def test_camel_case_keys_are_accepted(self) -> None:
        """camelCase 键（前端形态）被识别。"""
        attrs = normalize_attrs(
            {
                "required": "yes",
                "placeholder": "  请输入  ",
                "defaultValue": 5,
                "optionSetKey": "opt_a",
                "widget": "dropdown",
                "readonly": 1,
                "hidden": "true",
            }
        )

        assert attrs.required is True
        assert attrs.placeholder == "请输入"
        assert attrs.default_value == 5
        assert attrs.option_set_key == "opt_a"
        assert attrs.widget == "dropdown"
        assert attrs.readonly is True
        assert attrs.hidden is True

    def test_snake_case_keys_are_accepted(self) -> None:
        """snake_case 键（后端形态）被识别，且 `defaultValue` 缺失时才看 `default_value`。"""
        attrs = normalize_attrs({"default_value": 7, "option_set_key": "opt_b", "placeholder": 123, "required": "off"})

        assert attrs.default_value == 7
        assert attrs.option_set_key == "opt_b"
        assert attrs.placeholder == ""
        assert attrs.required is False

    def test_required_also_derives_from_rule_list(self) -> None:
        """`required` 也可能只以规则形式出现：两条路径合并成一个布尔。"""
        attrs = normalize_attrs({"rules": [{"kind": "required"}]})

        assert attrs.required is True

    def test_rules_are_filtered_by_whitelist(self) -> None:
        """规则列表：非列表 / 非对象 / 未知种类 / 缺种类一律丢弃，可解析项保留并归一数值。"""
        attrs = normalize_attrs(
            {
                "rules": [
                    {"kind": "length", "min": "3", "max": 8.5},
                    {"kind": "unknown"},
                    {"kind": None},
                    "not-a-mapping",
                    {"kind": "range", "min": {"bad": 1}, "max": True},
                ]
            }
        )

        rules = list(attrs.rules)
        assert [rule.kind for rule in rules] == ["length", "range"]
        assert rules[0].min == 3.0
        assert rules[0].max == 8.5
        assert rules[1].min is None
        assert rules[1].max is None

    def test_non_list_rules_degrades_to_empty(self) -> None:
        """`rules` 非列表时回落空规则集。"""
        assert len(normalize_attrs({"rules": "required"}).rules) == 0


class TestDumpAndParse(UnitCase):
    """属性 → 配置字典 → JSON 文本的往返。"""

    def test_dump_writes_all_present_fields(self) -> None:
        """有值的字段全部落盘，规则逐项写 min / max / pattern / message。"""
        attrs = FieldAttrs(
            required=True,
            placeholder="提示",
            default_value="a",
            rules=ConcurrentStableFrozenList(
                (FieldRule(kind="length", min=1.0, max=9.0, pattern="x", message="文案"),)
            ),
            option_set_key="opt_a",
            widget="radio",
            readonly=True,
            hidden=True,
        )

        dumped = dict(dump_attrs(attrs))

        assert dumped == {
            "required": True,
            "placeholder": "提示",
            "defaultValue": "a",
            "rules": [{"kind": "length", "min": 1.0, "max": 9.0, "pattern": "x", "message": "文案"}],
            "optionSetKey": "opt_a",
            "widget": "radio",
            "readonly": True,
            "hidden": True,
        }

    def test_dump_empty_attrs_writes_nothing(self) -> None:
        """空属性不写任何键（缺省即缺省，不写假值）。"""
        assert dict(dump_attrs(FieldAttrs())) == {}

    def test_dump_config_is_compact_json(self) -> None:
        """JSON 文本紧凑（无空格分隔）且中文不转义。"""
        text = dump_attrs_config(FieldAttrs(placeholder="提示"))

        assert text == '{"placeholder":"提示"}'

    def test_parse_config_round_trips(self) -> None:
        """解析回读得到等价属性。"""
        attrs = parse_attrs_config('{"required":true,"rules":[{"kind":"options"}]}')

        assert attrs.required is True
        assert [rule.kind for rule in attrs.rules] == ["options"]

    def test_parse_config_tolerates_broken_json(self) -> None:
        """库内 JSON 损坏回落空属性（渲染路径不因一条坏属性白屏）。"""
        assert parse_attrs_config("{not-json") == FieldAttrs()


class TestCompileRules(UnitCase):
    """规则编译：必填合并且恒在首位，枚举类型必有选项规则。"""

    def test_required_merges_and_skips_duplicate_rule(self) -> None:
        """`required` 由布尔合并进首位，规则列表里的同名规则不再重复。"""
        attrs = normalize_attrs({"required": True, "rules": [{"kind": "required"}, {"kind": "length", "min": 2}]})

        compiled = list(compile_rules(attrs, "text"))

        assert [rule.kind for rule in compiled] == ["required", "length"]
        assert compiled[1].min == 2.0

    def test_enum_type_gets_options_rule(self) -> None:
        """枚举类型未声明选项规则时自动补一条。"""
        assert [rule.kind for rule in compile_rules(FieldAttrs(), "option")] == ["options"]
        assert [rule.kind for rule in compile_rules(FieldAttrs(), "option_multi")] == ["options"]

    def test_enum_type_keeps_declared_options_rule(self) -> None:
        """已声明选项规则时不重复补。"""
        attrs = normalize_attrs({"rules": [{"kind": "options"}]})

        assert [rule.kind for rule in compile_rules(attrs, "option")] == ["options"]

    def test_plain_type_gets_no_options_rule(self) -> None:
        """非枚举类型不补选项规则。"""
        assert len(compile_rules(FieldAttrs(), "text")) == 0
        assert compile_rules(FieldAttrs(), "text") == ConcurrentStableFrozenList(())


class TestResolveDefault(UnitCase):
    """默认值取值。"""

    def test_returns_configured_value(self) -> None:
        """配置了默认值即返回该值。"""
        assert resolve_default(FieldAttrs(default_value=0)) == 0

    def test_returns_none_when_absent(self) -> None:
        """未配置返回 None。"""
        assert resolve_default(FieldAttrs()) is None


class TestValidateAttrs(UnitCase):
    """保存期校验：非法即抛 40408。"""

    def test_valid_attrs_pass_through(self) -> None:
        """合法属性返回归一结果。"""
        attrs = validate_attrs(
            {"required": True, "rules": [{"kind": "length", "min": 1, "max": 5}]},
            field_type="text",
            is_option_registered=False,
            option_values=ConcurrentStableFrozenList(()),
        )

        assert attrs.required is True

    def test_placeholder_too_long_is_rejected(self) -> None:
        """提示文案超长拒收。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            validate_attrs(
                {"placeholder": "x" * (MAX_PLACEHOLDER_LENGTH + 1)},
                field_type="text",
                is_option_registered=False,
                option_values=ConcurrentStableFrozenList(()),
            )

        assert "提示文案超长" in str(exc.value)

    def test_length_rule_without_bounds_is_rejected(self) -> None:
        """长度 / 范围规则缺上下限拒收。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            _validate({"rules": [{"kind": "length"}]})

        assert "缺少上下限" in str(exc.value)

    def test_negative_min_is_rejected(self) -> None:
        """规则下限为负拒收。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            _validate({"rules": [{"kind": "range", "min": -1, "max": 5}]})

        assert "下限不得为负" in str(exc.value)

    def test_min_greater_than_max_is_rejected(self) -> None:
        """规则下限大于上限拒收。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            _validate({"rules": [{"kind": "range", "min": 9, "max": 1}]})

        assert "下限大于上限" in str(exc.value)

    def test_pattern_rule_without_source_is_rejected(self) -> None:
        """正则规则缺 pattern 拒收。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            _validate({"rules": [{"kind": "pattern"}]})

        assert "缺少 pattern" in str(exc.value)

    def test_pattern_too_long_is_rejected(self) -> None:
        """正则超长拒收（防编译开销与误配）。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            _validate({"rules": [{"kind": "pattern", "pattern": "a" * (MAX_PATTERN_LENGTH + 1)}]})

        assert "正则超长" in str(exc.value)

    def test_nested_quantifier_is_rejected(self) -> None:
        """嵌套量词（回溯爆炸写法）拒收。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            _validate({"rules": [{"kind": "pattern", "pattern": "(a+)+"}]})

        assert "回溯风险" in str(exc.value)

    def test_invalid_pattern_is_rejected(self) -> None:
        """正则语法非法拒收。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            _validate({"rules": [{"kind": "pattern", "pattern": "("}]})

        assert "正则非法" in str(exc.value)

    def test_valid_pattern_passes(self) -> None:
        """合法正则通过。"""
        attrs = _validate({"rules": [{"kind": "pattern", "pattern": "^\\d{4}$"}]})

        assert [rule.kind for rule in attrs.rules] == ["pattern"]

    def test_enum_without_option_set_is_rejected(self) -> None:
        """枚举字段必须配置选项集来源。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            validate_attrs(
                {},
                field_type="option",
                is_option_registered=True,
                option_values=ConcurrentStableFrozenList(()),
            )

        assert "必须配置选项集来源" in str(exc.value)

    def test_unregistered_option_set_is_rejected(self) -> None:
        """选项集标识未在注册表登记拒收。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            validate_attrs(
                {"optionSetKey": "opt_missing"},
                field_type="option",
                is_option_registered=False,
                option_values=ConcurrentStableFrozenList(()),
            )

        assert "选项集标识未注册" in str(exc.value)

    def test_non_enum_with_option_set_is_rejected(self) -> None:
        """非枚举字段不得配置选项集来源。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            _validate({"optionSetKey": "opt_a"})

        assert "非枚举字段不得配置选项集来源" in str(exc.value)

    def test_enum_default_outside_values_is_rejected(self) -> None:
        """单选默认值不在选项集值域内拒收（含非字符串默认值）。"""
        for bad in ("c", 5):
            with pytest.raises(FormAttrInvalidError) as exc:
                validate_attrs(
                    {"optionSetKey": "opt_a", "defaultValue": bad},
                    field_type="option",
                    is_option_registered=True,
                    option_values=ConcurrentStableFrozenList(("a", "b")),
                )

            assert "默认值不在选项集值域内" in str(exc.value)

    def test_enum_multi_default_must_be_list(self) -> None:
        """多选默认值须为数组。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            validate_attrs(
                {"optionSetKey": "opt_a", "defaultValue": "a"},
                field_type="option_multi",
                is_option_registered=True,
                option_values=ConcurrentStableFrozenList(("a", "b")),
            )

        assert "多选默认值须为数组" in str(exc.value)

    def test_enum_multi_member_outside_values_is_rejected(self) -> None:
        """多选默认值成员越域拒收。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            validate_attrs(
                {"optionSetKey": "opt_a", "defaultValue": ["a", "z"]},
                field_type="option_multi",
                is_option_registered=True,
                option_values=ConcurrentStableFrozenList(("a", "b")),
            )

        assert "默认值不在选项集值域内" in str(exc.value)

    def test_enum_defaults_within_values_pass(self) -> None:
        """值域内的单选 / 多选默认值通过。"""
        single = validate_attrs(
            {"optionSetKey": "opt_a", "defaultValue": "a"},
            field_type="option",
            is_option_registered=True,
            option_values=ConcurrentStableFrozenList(("a", "b")),
        )
        multi = validate_attrs(
            {"optionSetKey": "opt_a", "defaultValue": ["a", "b"]},
            field_type="option_multi",
            is_option_registered=True,
            option_values=ConcurrentStableFrozenList(("a", "b")),
        )

        assert single.default_value == "a"
        assert multi.default_value == ["a", "b"]

    def test_enum_default_without_values_skips_domain_check(self) -> None:
        """选项集取值未提供时不做值域判定。"""
        attrs = validate_attrs(
            {"optionSetKey": "opt_a", "defaultValue": "whatever"},
            field_type="option",
            is_option_registered=True,
            option_values=ConcurrentStableFrozenList(()),
        )

        assert attrs.default_value == "whatever"

    def test_default_length_bounds_are_enforced(self) -> None:
        """默认值长度不足 / 越界拒收。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            _validate({"defaultValue": "ab", "rules": [{"kind": "length", "min": 3}]})

        assert "默认值长度不足" in str(exc.value)

        with pytest.raises(FormAttrInvalidError) as exc:
            _validate({"defaultValue": "abcd", "rules": [{"kind": "length", "max": 2}]})

        assert "默认值长度越界" in str(exc.value)

    def test_default_range_bounds_are_enforced(self) -> None:
        """默认值低于下限 / 高于上限拒收。"""
        with pytest.raises(FormAttrInvalidError) as exc:
            _validate({"defaultValue": -5, "rules": [{"kind": "range", "min": 0}]})

        assert "默认值低于下限" in str(exc.value)

        with pytest.raises(FormAttrInvalidError) as exc:
            _validate({"defaultValue": 10, "rules": [{"kind": "range", "max": 5}]})

        assert "默认值高于上限" in str(exc.value)

    def test_boolean_default_skips_range_check(self) -> None:
        """布尔默认值不参与数值范围判定（真值语义不是数值）。"""
        attrs = _validate({"defaultValue": True, "rules": [{"kind": "range", "min": 0, "max": 0}]})

        assert attrs.default_value is True


class TestAttrsEdges(UnitCase):
    """边界：不可解析的数值、无参数的规则条目、默认值在界内的放行。"""

    def test_unparsable_numeric_parameter_degrades_to_none(self) -> None:
        """规则上下限写成非数值文本时按未配置处理（不抛错）。"""
        attrs = normalize_attrs({"rules": [{"kind": "length", "min": "abc"}]})

        assert next(iter(attrs.rules)).min is None

    def test_dump_rule_without_parameters(self) -> None:
        """规则只声明种类时不写任何参数键（不产出 `null` 值）。"""
        attrs = FieldAttrs(rules=ConcurrentStableFrozenList((FieldRule(kind="required"),)))

        assert dict(dump_attrs(attrs))["rules"] == [{"kind": "required"}]

    def test_default_within_length_and_range_bounds_passes(self) -> None:
        """默认值同时落在长度与数值区间内时校验放行。"""
        attrs = _validate({"defaultValue": "ab", "rules": [{"kind": "length", "min": 1, "max": 5}]})
        numeric = _validate({"defaultValue": 2, "rules": [{"kind": "range", "min": 1, "max": 5}]})

        assert attrs.default_value == "ab"
        assert numeric.default_value == 2


def _validate(raw: object) -> FieldAttrs:
    """按非枚举口径执行保存期校验（多数用例共用）。"""
    return validate_attrs(
        raw,
        field_type="text",
        is_option_registered=False,
        option_values=ConcurrentStableFrozenList(()),
    )
