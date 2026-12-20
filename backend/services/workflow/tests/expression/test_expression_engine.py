# ruff: noqa: E501
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownParameterType=false, reportUnknownLambdaType=false
"""条件表达式、流程变量校验、网关求值与脚本任务复用（Kiwi 3572）。

覆盖：
- 安全表达式子集正反例（字面量、变量路径、比较 / 逻辑 / 算术 / 布尔 / 括号、14 个白名单函数）；
- 变量声明 `bms:variables`、内置 9 项上下文、表单 `form` 命名空间、静态类型检查与脚本赋值规则；
- 受控 AST 解释器、步数 / 耗时上限、脚本原子写回、运行期异常分类；
- BPMN 校验器全部表达式位置接入与 60006 明细码映射；
- 严格排他 / 包容网关与默认流语义、快照往返、引擎服务内置上下文注入与 60002 / 60009 映射。
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, Generator
from typing import Any, cast

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
)
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.workflow.base import ProcessDefinition, WorkflowAction
from bms_core.workflow.errors import WorkflowEngineError, WorkflowInstanceStartError
from bms_workflow.domains.workflow.models.instance import WfInstance
from bms_workflow.domains.workflow.services.definition.bpmn_validator import BpmnDefinitionValidator
from bms_workflow.domains.workflow.services.engine.assignee import (
    AssignmentContext,
    TaskAssignee,
)
from bms_workflow.domains.workflow.services.engine.engine_service import WorkflowEngineService
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.gateway_specs import (
    ExclusiveGateway,
    GatewayRoutingError,
    InclusiveGateway,
)
from bms_workflow.domains.workflow.services.engine.snapshot import SNAPSHOT_SCHEMA_VERSION, SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import (
    SafeWorkflowScriptEnvironment,
    SpiffRuntime,
    classify_expression_error,
)
from bms_workflow.domains.workflow.services.expression import (
    DEFAULT_LIMITS,
    EXPRESSION_EVALUATION_ERROR,
    EXPRESSION_FORBIDDEN_SYNTAX,
    EXPRESSION_INVALID_ASSIGNMENT,
    EXPRESSION_SYNTAX_ERROR,
    EXPRESSION_TIMEOUT,
    EXPRESSION_TOO_COMPLEX,
    EXPRESSION_TOO_DEEP,
    EXPRESSION_TOO_LONG,
    EXPRESSION_TYPE_MISMATCH,
    EXPRESSION_UNKNOWN_FUNCTION,
    EXPRESSION_UNKNOWN_VARIABLE,
    EXPRESSION_UNSAFE,
    ExpressionError,
    ExpressionIssue,
    ExpressionLimits,
    ExpressionType,
    SafeExpressionEngine,
    VariableSchema,
    analyze_condition,
    analyze_numeric,
    analyze_script,
    build_variable_schema,
    call_function,
    empty_variable_schema,
    extract_process_schema,
    extract_schema_from_xml,
    parse_expression_text,
    parse_script_text,
    parse_variables_attribute,
)
from tests_support.service_cases import ServiceUnitCase, WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3572)

_DECL = (
    '{"amount":"number","vip":"boolean","name":"string","items":{"type":"list","item":"number"},'
    '"order":{"type":"object","fields":{"dept":"string","budget":"number","a-b":"string"}},'
    '"payload":"object","raw":"any","x":"number","obj":{"type":"object","fields":{"inner":"string"}}}'
)
_FORMS = ("amount", "amount-total", "nested")


def _schema(declaration: str = _DECL, forms: ConcurrentStableList[str] | None = None) -> VariableSchema:
    """构造测试用变量 schema。"""
    form_keys: ConcurrentStableList[str] = forms if forms is not None else ConcurrentStableList()
    return build_variable_schema(parse_variables_attribute(declaration), form_keys)


def _codes(issues: Any) -> ConcurrentStableList[str]:
    """取问题码列表。"""
    codes: ConcurrentStableList[str] = ConcurrentStableList()
    for item in issues.to_list():
        codes.add(item.code)
    return codes


def _first(issues: Any) -> ExpressionIssue:
    """取首个问题。"""
    return issues.to_list()[0]


def _ns_xml(body: str, *, attrs: str = "", root_extra: str = "") -> str:
    """构造带 bms 命名空间的定义 XML。"""
    attrs_xml = "" if not attrs else " " + attrs
    return (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
        'xmlns:bms="http://bms.local/schema/bpmn" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        f'id="D1" targetNamespace="http://bms.local/bpmn"{root_extra}>'
        f'<bpmn:process id="p1" name="测试流程" isExecutable="true"{attrs_xml}>{body}</bpmn:process>'
        "</bpmn:definitions>"
    )


class TestVariableSchema(ServiceUnitCase):
    """`bms:variables` 解析、变量提示与表单字段 schema。"""

    async def test_parse_variables_attribute_valid(self) -> None:
        """合法声明（简单 / 嵌套对象 / 列表 item）解析结果。"""
        assert parse_variables_attribute(None).variables.to_list() == []
        assert parse_variables_attribute(None).error is None
        result = parse_variables_attribute(_DECL)
        assert result.error is None
        assert list(result.variables.keys()) == [
            "amount",
            "vip",
            "name",
            "items",
            "order",
            "payload",
            "raw",
            "x",
            "obj",
        ]
        items_type = result.variables["items"]
        assert items_type.kind == "list" and items_type.item is not None and items_type.item.kind == "number"
        order_type = result.variables["order"]
        assert order_type.fields is not None and order_type.fields["budget"].kind == "number"
        assert result.variables["raw"].kind == "any"

    async def test_parse_variables_attribute_errors(self) -> None:
        """声明非法分支：超长 / JSON / 形态 / 数量 / 变量名 / 保留名 / 类型形态 / 嵌套过深。"""
        assert "超过" in str(parse_variables_attribute("x" * 5000).error)
        assert "合法 JSON" in str(parse_variables_attribute("{bad").error)
        assert "必须为 JSON 对象" in str(parse_variables_attribute("[]").error)
        assert "变量数超过" in str(parse_variables_attribute('{"a":"number","b":"number"}', max_variables=1).error)
        assert "变量名非法" in str(parse_variables_attribute('{"1x":"number"}').error)
        assert "保留名" in str(parse_variables_attribute('{"business_type":"string"}').error)
        assert "保留名" in str(parse_variables_attribute('{"form":"object"}').error)
        assert "保留名" in str(parse_variables_attribute('{"len":"number"}').error)
        assert "保留名" in str(parse_variables_attribute('{"if":"number"}').error)
        assert "类型不支持" in str(parse_variables_attribute('{"a":"date"}').error)
        assert "形态非法" in str(parse_variables_attribute('{"a":1}').error)
        assert "仅支持 object / list" in str(parse_variables_attribute('{"a":{"type":"string"}}').error)
        assert "未知字段" in str(parse_variables_attribute('{"a":{"type":"object","fields":{},"x":1}}').error)
        assert "必须提供 fields" in str(parse_variables_attribute('{"a":{"type":"object"}}').error)
        assert "字段名非法" in str(
            parse_variables_attribute('{"a":{"type":"object","fields":{"1bad":"string"}}}').error
        )
        assert "列表类型含未知字段" in str(
            parse_variables_attribute('{"a":{"type":"list","item":"number","x":1}}').error
        )
        assert "必须提供 item" in str(parse_variables_attribute('{"a":{"type":"list"}}').error)
        nested = '"string"'
        for _ in range(9):
            nested = '{"type":"object","fields":{"a":' + nested + "}}"
        assert "嵌套过深" in str(parse_variables_attribute('{"root":' + nested + "}").error)

    async def test_schema_hints_resolve_and_form(self) -> None:
        """变量提示顺序 / 来源 / 只读，解析内置、声明、表单与未知字段。"""
        schema = _schema(forms=ConcurrentStableList(_FORMS))
        duplicate_schema = _schema(forms=ConcurrentStableList(("amount", "amount")))
        assert len(duplicate_schema.form_fields) == 1
        assert schema.resolve("business_type") is not None
        assert schema.resolve("amount") is not None
        assert schema.resolve("form") is not None
        assert schema.resolve("missing") is None
        assert schema.declares("amount") is True
        assert schema.declares("business_type") is False
        hints = schema.hints().to_list()
        names = [hint.name for hint in hints]
        assert names[:9] == [
            "business_type",
            "business_id",
            "initiator_id",
            "initiator_name",
            "current_node_id",
            "current_node_name",
            "instance_id",
            "definition_key",
            "definition_version",
        ]
        by_name = {hint.name: hint for hint in hints}
        assert by_name["business_type"].source == "context" and by_name["business_type"].readonly is True
        assert by_name["order.dept"].type == "string" and by_name["order.dept"].source == "declared"
        assert by_name['order["a-b"]'].source == "declared"
        assert by_name["form.amount"].source == "form" and by_name["form.amount"].readonly is True
        assert 'form["amount-total"]' in by_name
        assert empty_variable_schema().hints().to_list()[:9] == hints[:9]

    async def test_schema_open_object_hints(self) -> None:
        """开放对象声明不展开字段提示，但字段访问仍可行。"""
        schema = _schema('{"p":"object"}')
        names = [hint.name for hint in schema.hints().to_list()]
        assert "p" in names
        assert not any(name.startswith("p.") for name in names)


class TestStaticValidation(ServiceUnitCase):
    """静态校验：正例、语法 / 安全 / 类型 / 脚本赋值与限制。"""

    async def _engine(self, limits: ExpressionLimits | None = None) -> SafeExpressionEngine:
        return SafeExpressionEngine(limits=limits) if limits is not None else SafeExpressionEngine()

    async def test_condition_and_numeric_positives(self) -> None:
        """合法条件 / 数值表达式覆盖运算符、路径、下标、列表字面量与全部白名单函数。"""
        schema = _schema(forms=ConcurrentStableList(_FORMS))
        conditions = [
            "True",
            "amount > 100 and vip",
            "amount * 2 + 3 - 1 / 4 // 2 % 3 > 0",
            "+amount >= -1",
            "name + 'x' == 'ax'",
            "items + items == items",
            "0 < amount < 100",
            "name in ['a', 'b']",
            "name in 'abc'",
            "name not in ('c', 'd')",
            "raw is None",
            "raw is not None",
            "order.dept == 'd'",
            "order.budget > 1",
            'order["a-b"] == "x"',
            "order['dept'] == 'd'",
            "payload.k == 1",
            'payload["k"] == 1',
            "items[0] > 0",
            "items[-1] > 0",
            "name[0] == 'a'",
            "payload.anything == 1",
            "raw.anything == 1",
            "raw['k'] == 1",
            "form.amount > 1",
            'form["amount-total"] == "x"',
            "len(name) > 0 and len(items) == 0 and len(order) >= 0",
            "abs(amount) > 0",
            "min(1, 2, 3) > 0 and max(1, 2, 3) > 0",
            "round(amount) > 0 and round(amount, 2) >= 0",
            "int('12') == 12 and int(1.2) == 1 and int(True) == 1",
            "float('1.5') == 1.5 and float(1) == 1.0 and float(False) == 0.0",
            "str(1) == '1' and str(True) == 'True' and str(None) == 'None'",
            "bool(0) == False and bool(name) == True",
            "lower(name) == 'a' and upper(name) == 'A'",
            "contains(name, 'a') and contains(items, 1) and contains(order, 'dept')",
            "startswith(name, 'a') and endswith(name, 'a')",
            "not vip or vip",
            "vip and (amount > 1 or amount < 1)",
            "len([]) == 0 and len([raw, 1]) == 2 and len([1, raw]) == 2",
        ]
        for text in conditions:
            issues = analyze_condition(text, schema)
            assert issues.to_list() == [], (text, _codes(issues))
        assert analyze_numeric("amount + len(items)", schema).to_list() == []
        assert analyze_numeric("raw", schema).to_list() == []
        assert analyze_condition("raw", schema).to_list() == []

    async def test_parse_limits_and_syntax_errors(self) -> None:
        """长度 / 空 / 语法错误 / 节点数 / 深度上限。"""
        engine = await self._engine(ExpressionLimits(max_expression_length=5))
        issues = engine.validate_condition("amount > 0", _schema())
        assert _codes(issues) == [EXPRESSION_TOO_LONG]
        assert analyze_condition("   ", _schema()).to_list()[0].code == EXPRESSION_SYNTAX_ERROR
        parsed = parse_expression_text("amount >")
        assert parsed.tree is None and parsed.issues.to_list()[0].code == EXPRESSION_SYNTAX_ERROR
        assert parsed.issues.to_list()[0].line == 1 and parsed.issues.to_list()[0].column is not None
        complex_limits = ExpressionLimits(max_ast_nodes=2)
        assert (
            analyze_condition("amount > 1", _schema(), limits=complex_limits).to_list()[0].code
            == EXPRESSION_TOO_COMPLEX
        )
        deep_limits = ExpressionLimits(max_nesting_depth=2)
        assert (
            analyze_condition("not not not vip", _schema(), limits=deep_limits).to_list()[0].code == EXPRESSION_TOO_DEEP
        )

    async def test_security_whitelist_rejections(self) -> None:
        """禁止构造：导入 / 私有名称与字段 / 危险调用 / 推导式 / 字面量类型 / 下标 / is 比较。"""
        schema = _schema()
        cases = {
            "obj.__class__": EXPRESSION_UNSAFE,
            "obj.nope == 1": EXPRESSION_UNKNOWN_VARIABLE,
            "_hidden": EXPRESSION_UNSAFE,
            '"a".upper()': EXPRESSION_UNSAFE,
            "open(name)": EXPRESSION_UNKNOWN_FUNCTION,
            "__import__('os')": EXPRESSION_UNKNOWN_FUNCTION,
            "b'x'": EXPRESSION_FORBIDDEN_SYNTAX,
            "3j": EXPRESSION_FORBIDDEN_SYNTAX,
            "[x for x in items]": EXPRESSION_FORBIDDEN_SYNTAX,
            "(lambda: 1)()": EXPRESSION_UNSAFE,
            "lambda: 1": EXPRESSION_FORBIDDEN_SYNTAX,
            "f'{amount}'": EXPRESSION_FORBIDDEN_SYNTAX,
            "1 if vip else 2": EXPRESSION_FORBIDDEN_SYNTAX,
            "{1: 2}": EXPRESSION_FORBIDDEN_SYNTAX,
            "{1, 2}": EXPRESSION_FORBIDDEN_SYNTAX,
            "items[:1]": EXPRESSION_FORBIDDEN_SYNTAX,
            "items[0:1]": EXPRESSION_FORBIDDEN_SYNTAX,
            "items[True]": EXPRESSION_FORBIDDEN_SYNTAX,
            "items[amount]": EXPRESSION_FORBIDDEN_SYNTAX,
            "round(amount, digits=2)": EXPRESSION_FORBIDDEN_SYNTAX,
            "min(*items)": EXPRESSION_FORBIDDEN_SYNTAX,
            "vip is True": EXPRESSION_FORBIDDEN_SYNTAX,
            "vip is not vip": EXPRESSION_FORBIDDEN_SYNTAX,
        }
        for text, expected in cases.items():
            issues = analyze_condition(text, schema)
            assert _codes(issues) == [expected], (text, _codes(issues))
        assert "不允许的语法" in _first(analyze_condition("open(name)", schema)).message
        parsed = parse_script_text("import os")
        assert _codes(parsed.issues) == [EXPRESSION_UNSAFE]
        assert "禁止导入" in _first(parsed.issues).message

    async def test_type_checking_errors_matrix(self) -> None:
        """类型不兼容、未知变量 / 字段 / 函数、成员判断与期望结果类型。"""
        schema = _schema(forms=ConcurrentStableList(_FORMS))
        cases = {
            "missing > 1": EXPRESSION_UNKNOWN_VARIABLE,
            "amount.flag": EXPRESSION_TYPE_MISMATCH,
            "order.nope == 1": EXPRESSION_UNKNOWN_VARIABLE,
            'order["nope"] == 1': EXPRESSION_UNKNOWN_VARIABLE,
            "order[0] == 1": EXPRESSION_TYPE_MISMATCH,
            'items["a"] == 1': EXPRESSION_TYPE_MISMATCH,
            'name["a"] == "a"': EXPRESSION_TYPE_MISMATCH,
            "amount[0] == 1": EXPRESSION_TYPE_MISMATCH,
            "not amount": EXPRESSION_TYPE_MISMATCH,
            "-name > 0": EXPRESSION_TYPE_MISMATCH,
            "amount and vip": EXPRESSION_TYPE_MISMATCH,
            "vip or name": EXPRESSION_TYPE_MISMATCH,
            "amount + name > 0": EXPRESSION_TYPE_MISMATCH,
            "raw + vip == 1": EXPRESSION_TYPE_MISMATCH,
            "vip + raw == 1": EXPRESSION_TYPE_MISMATCH,
            "amount - name > 0": EXPRESSION_TYPE_MISMATCH,
            "amount == name": EXPRESSION_TYPE_MISMATCH,
            "amount < name": EXPRESSION_TYPE_MISMATCH,
            "amount in name": EXPRESSION_TYPE_MISMATCH,
            "name in items": EXPRESSION_TYPE_MISMATCH,
            "amount in amount": EXPRESSION_TYPE_MISMATCH,
            "len() == 0": EXPRESSION_TYPE_MISMATCH,
            "len(name, name) == 0": EXPRESSION_TYPE_MISMATCH,
            "abs(name) > 0": EXPRESSION_TYPE_MISMATCH,
            "min(1) > 0": EXPRESSION_TYPE_MISMATCH,
            "amount": EXPRESSION_TYPE_MISMATCH,
        }
        for text, expected in cases.items():
            issues = analyze_condition(text, schema)
            assert expected in _codes(issues), (text, _codes(issues))
        assert "条件表达式结果类型必须为 boolean" in _first(analyze_condition("amount", schema)).message
        assert _codes(analyze_numeric("vip", schema)) == [EXPRESSION_TYPE_MISMATCH]
        assert "数值表达式结果类型必须为 number" in _first(analyze_numeric("vip", schema)).message
        # `any` 渐进放行与开放对象 / 列表拼接分支
        assert analyze_condition("raw + amount > 0 and amount + raw > 0 and raw + name == 'a'", schema).to_list() == []
        assert analyze_condition("raw + raw ==" + "raw", schema).to_list() == []
        assert analyze_condition("items + items == items", schema).to_list() == []
        assert analyze_condition("raw in raw", schema).to_list() == []
        assert analyze_condition("raw in items", schema).to_list() == []
        assert analyze_condition("amount in order", schema).to_list() == []
        assert analyze_condition("len(raw) > 0", schema).to_list() == []
        assert analyze_condition("items[0] == 1", schema).to_list() == []
        membership_schema = _schema('{"plain":"list","anylist":{"type":"list","item":"any"},"n":"number","raw":"any"}')
        assert analyze_condition("n in plain and n in anylist and raw in plain", membership_schema).to_list() == []
        assert analyze_numeric("amount >", schema).to_list()[0].code == EXPRESSION_SYNTAX_ERROR

    async def test_issue_position_and_truncation(self) -> None:
        """问题定位（行 / 列 / 偏移 / 长度 / 变量名）与条数上限。"""
        schema = _schema()
        issue = _first(analyze_condition("1 + missing > 1", schema))
        assert issue.code == EXPRESSION_UNKNOWN_VARIABLE
        assert issue.variable == "missing"
        assert issue.line == 1 and issue.column == 5 and issue.offset == 4 and issue.length == 7
        limits = ExpressionLimits(max_issues=1)
        issues = analyze_condition("aa + bb + cc > 0", schema, limits=limits)
        assert len(issues.to_list()) == 1

    async def test_script_static_rules(self) -> None:
        """脚本正文：赋值目标声明 / 类型 / 保留名 / 多目标 / 控制流 / 语句数与长度。"""
        schema = _schema()
        assert analyze_script("x = amount + 1\nx > 0", schema).to_list() == []
        undeclared = _first(analyze_script("y = 1", schema))
        assert undeclared.code == EXPRESSION_INVALID_ASSIGNMENT and "未在 bms:variables 中声明" in undeclared.message
        mismatch = _first(analyze_script("x = name", schema))
        assert mismatch.code == EXPRESSION_TYPE_MISMATCH and "赋值类型不兼容" in mismatch.message
        assert analyze_script("x = raw", schema).to_list() == []
        assert analyze_script("raw > 0", schema).to_list() == []
        for bad, expected in (
            ("business_type = 'x'", EXPRESSION_INVALID_ASSIGNMENT),
            ("a = b = 1", EXPRESSION_INVALID_ASSIGNMENT),
            ("x.y = 1", EXPRESSION_INVALID_ASSIGNMENT),
            ("if vip:\n    x = 1", EXPRESSION_FORBIDDEN_SYNTAX),
            ("x =", EXPRESSION_SYNTAX_ERROR),
            ("", EXPRESSION_SYNTAX_ERROR),
        ):
            issues = analyze_script(bad, schema)
            assert expected in _codes(issues), (bad, _codes(issues))
        too_many = analyze_script("x = 1\nx = 2", schema, limits=ExpressionLimits(max_script_statements=1))
        assert _codes(too_many) == [EXPRESSION_TOO_COMPLEX]
        too_long = analyze_script("x = 1" + " " * 8000, schema)
        assert _codes(too_long) == [EXPRESSION_TOO_LONG]
        parsed = parse_script_text("x = 1")
        assert parsed.tree is not None and parsed.issues.to_list() == []

    async def test_engine_validation_methods(self) -> None:
        """引擎门面三个静态校验方法与上限属性。"""
        engine = SafeExpressionEngine()
        schema = _schema()
        assert engine.limits is DEFAULT_LIMITS or engine.limits.max_expression_length == 2000
        assert engine.validate_condition("amount > 1", schema).to_list() == []
        assert engine.validate_numeric("amount + 1", schema).to_list() == []
        assert engine.validate_script("x = 1", schema).to_list() == []

    async def test_expression_type_model(self) -> None:
        """类型值对象与标签。"""
        custom = ExpressionType(kind="object", fields=None)
        assert custom.kind == "object" and custom.fields is None and custom.item is None


class TestExpressionEvaluator(ServiceUnitCase):
    """受控解释器：正例、运行期错误、脚本执行与保护。"""

    async def test_evaluate_positive_matrix(self) -> None:
        """运行期正例：运算符、路径 / 下标、函数与短路。"""
        engine = SafeExpressionEngine()
        context: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "amount": 5,
                "vip": True,
                "name": "abc",
                "items": [1, 2, 3],
                "order": ConcurrentStableDict({"dept": "d", "budget": 10, "a-b": "x"}),
                "obj": {"inner": "x"},
                "raw": {"k": 1},
                "form": {"amount": 7, "amount-total": 9},
                "none_value": None,
            }
        )
        checks = {
            "amount + 2 - 1 * 3 / 2 // 1 % 2": 5 + 2 - 1 * 3 / 2 // 1 % 2,
            "+amount": 5,
            "-amount": -5,
            "name + 'd'": "abcd",
            "items + items": [1, 2, 3, 1, 2, 3],
            "amount > 1 and vip": True,
            "amount < 1 or vip": True,
            "not vip": False,
            "amount == 5 and amount != 4": True,
            "name <= 'b' and name > 'A'": True,
            "amount < 6 and amount <= 5 and amount > 4 and amount >= 5": True,
            "name < 'b' and name >= 'a'": True,
            "name in 'xabc' and name not in 'xyz'": True,
            "items[0] == 1 and items[-1] == 3 and name[0] == 'a'": True,
            "order.dept == 'd' and order['budget'] == 10 and order['a-b'] == 'x'": True,
            "form.amount == 7 and form['amount-total'] == 9": True,
            "raw.k == 1 and raw['k'] == 1": True,
            "none_value is None and raw is not None": True,
            "[1, 2] == [1, 2] and (1, 2) == [1, 2]": True,
            "len(name) == 3 and len(items) == 3 and len(order) == 3": True,
            "abs(-3) == 3": True,
            "min(1, 2, 3) == 1 and max(1, 2, 3) == 3": True,
            "round(1.5) == 2 and round(1.234, 2) == 1.23": True,
            "int('12') == 12 and int(1.9) == 1 and int(True) == 1 and int(False) == 0": True,
            "float('1.5') == 1.5 and float(2) == 2.0 and float(True) == 1.0 and float(False) == 0.0": True,
            "str(None) == 'None' and str(True) == 'True' and str(False) == 'False' and str(1) == '1' and str(name) == 'abc' and str(items) == '[1, 2, 3]' and str(raw) == '{k: 1}'": True,
            "bool(None) == False and bool(True) == True and bool(0) == False and bool(1) == True and bool('') == False and bool(name) == True and bool(items) == True and bool(order) == True": True,
            "obj.inner == 'x'": True,
            "lower('AbC') == 'abc' and upper('AbC') == 'ABC'": True,
            "contains('abc', 'b') and contains(items, 2) and contains(raw, 'k')": True,
            "startswith('abc', 'a') and endswith('abc', 'c')": True,
            "vip or missing_short_circuit": True,
            "not vip and missing_short_circuit": False,
        }
        for expression, expected in checks.items():
            assert engine.evaluate(expression, context) == expected, expression
        assert engine.evaluate("1", None) == 1
        assert engine.evaluate("1", context, expected_type="number") == 1
        assert engine.evaluate("1", context, expected_type="any") == 1
        assert engine.evaluate("1", context, expected_type=None) == 1

    async def test_evaluate_runtime_errors(self) -> None:
        """运行期错误：缺变量 / 字段 / 越界 / 类型 / 比较 / 成员 / 上下文与结果类型。"""
        engine = SafeExpressionEngine()
        context: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"amount": 5, "name": "a", "items": [1], "order": {"dept": "d"}, "vip": True, "raw": None}
        )
        cases = {
            "missing > 1": EXPRESSION_EVALUATION_ERROR,
            "amount.flag > 0": EXPRESSION_TYPE_MISMATCH,
            "order.nope == 1": EXPRESSION_EVALUATION_ERROR,
            "order['nope'] == 1": EXPRESSION_EVALUATION_ERROR,
            "order[0] == 1": EXPRESSION_TYPE_MISMATCH,
            "items['a'] == 1": EXPRESSION_TYPE_MISMATCH,
            "items[9] == 1": EXPRESSION_EVALUATION_ERROR,
            "name['a'] == 'a'": EXPRESSION_TYPE_MISMATCH,
            "name[9] == 'a'": EXPRESSION_EVALUATION_ERROR,
            "amount[0] == 1": EXPRESSION_TYPE_MISMATCH,
            "not amount": EXPRESSION_TYPE_MISMATCH,
            "-name": EXPRESSION_TYPE_MISMATCH,
            "1 and vip": EXPRESSION_TYPE_MISMATCH,
            "vip and 1": EXPRESSION_TYPE_MISMATCH,
            "1 or vip": EXPRESSION_TYPE_MISMATCH,
            "vp or vip": EXPRESSION_EVALUATION_ERROR,
            "1 + 'a'": EXPRESSION_TYPE_MISMATCH,
            "amount + name": EXPRESSION_TYPE_MISMATCH,
            "'a' - 1": EXPRESSION_TYPE_MISMATCH,
            "amount / 0": EXPRESSION_EVALUATION_ERROR,
            "amount // 0": EXPRESSION_EVALUATION_ERROR,
            "amount % 0": EXPRESSION_EVALUATION_ERROR,
            "amount == name": EXPRESSION_TYPE_MISMATCH,
            "amount < name": EXPRESSION_TYPE_MISMATCH,
            "amount in name": EXPRESSION_TYPE_MISMATCH,
            "amount in amount": EXPRESSION_TYPE_MISMATCH,
            "amount in raw": EXPRESSION_TYPE_MISMATCH,
            "order in raw": EXPRESSION_TYPE_MISMATCH,
            "len() == 0": EXPRESSION_TYPE_MISMATCH,
            "len(1) == 0": EXPRESSION_TYPE_MISMATCH,
            "abs(name) > 0": EXPRESSION_TYPE_MISMATCH,
            "min(1) > 0": EXPRESSION_TYPE_MISMATCH,
            "min(1, 'a') > 0": EXPRESSION_TYPE_MISMATCH,
            "round(1, -1) > 0": EXPRESSION_EVALUATION_ERROR,
            "round(1, 1.5) > 0": EXPRESSION_EVALUATION_ERROR,
            "int('x') == 1": EXPRESSION_EVALUATION_ERROR,
            "float('x') == 1": EXPRESSION_EVALUATION_ERROR,
            "float('inf') == 1": EXPRESSION_EVALUATION_ERROR,
            "str(vip) == 'True'": None,
            "bool(raw) == False": None,
            "contains(1, 1)": EXPRESSION_TYPE_MISMATCH,
            "amount in order": None,
        }
        for expression, code in cases.items():
            if code is None:
                engine.evaluate(expression, context)
                continue
            with pytest.raises(ExpressionError) as caught:
                engine.evaluate(expression, context)
            assert caught.value.code == code, (expression, caught.value.code)
        context.set("raw", 1)
        assert engine.evaluate("raw + raw == 2", context) is True
        with pytest.raises(ExpressionError) as caught:
            engine.evaluate("[1] in order", context)
        assert caught.value.code == EXPRESSION_TYPE_MISMATCH
        # 未知对象类型进入 str / bool / 成员判断错误分支
        context.set("amount", object())
        for expression in ("str(amount)", "bool(amount)", "1 in amount"):
            with pytest.raises(ExpressionError) as caught:
                engine.evaluate(expression, context)
            assert caught.value.code in (EXPRESSION_TYPE_MISMATCH, EXPRESSION_EVALUATION_ERROR)
        with pytest.raises(ExpressionError) as caught:
            engine.evaluate("1", "not-a-mapping")
        assert caught.value.code == EXPRESSION_EVALUATION_ERROR
        with pytest.raises(ExpressionError) as caught:
            engine.evaluate("1", context, expected_type="boolean")
        assert caught.value.code == EXPRESSION_TYPE_MISMATCH
        # 运行期 `contains` 中字典键不可哈希
        with pytest.raises(ExpressionError) as caught:
            engine.evaluate("contains(order, [1, 2])", context)
        assert caught.value.code == EXPRESSION_EVALUATION_ERROR

    async def test_function_runtime_edge_cases(self) -> None:
        """函数实现边界与运行期参数校验。"""
        args_none: ConcurrentStableList[object] = ConcurrentStableList()
        with pytest.raises(ExpressionError) as caught:
            call_function("min", args_none)
        assert caught.value.code == EXPRESSION_TYPE_MISMATCH
        weird = ConcurrentStableList((object(),))
        for name in ("str", "bool"):
            with pytest.raises(ExpressionError) as caught:
                call_function(name, weird)
            assert caught.value.code == EXPRESSION_TYPE_MISMATCH
        with pytest.raises(ExpressionError) as caught:
            call_function("contains", ConcurrentStableList(({"a": 1}, [1])))
        assert caught.value.code == EXPRESSION_EVALUATION_ERROR
        assert call_function("round", ConcurrentStableList((1.6,))) == 2
        assert call_function("max", ConcurrentStableList((1, 5, 3))) == 5
        assert call_function("int", ConcurrentStableList((" -12 ",))) == -12
        assert call_function("float", ConcurrentStableList(("1.5",))) == 1.5
        assert call_function("str", ConcurrentStableList((None,))) == "None"
        assert call_function("str", ConcurrentStableList((False,))) == "False"
        assert call_function("bool", ConcurrentStableList(([],))) is False
        assert call_function("bool", ConcurrentStableList(({"a": 1},))) is True

    async def test_steps_and_timeout_protection(self) -> None:
        """求值步数与单调时钟耗时上限保护。"""
        step_engine = SafeExpressionEngine(limits=ExpressionLimits(max_evaluation_steps=1))
        with pytest.raises(ExpressionError) as caught:
            step_engine.evaluate("1 + 2", {})
        assert caught.value.code == EXPRESSION_TOO_COMPLEX
        calls = 0

        def clock() -> float:
            nonlocal calls
            calls += 1
            return 0.0 if calls == 1 else 1.0

        timeout_engine = SafeExpressionEngine(clock=clock)
        with pytest.raises(ExpressionError) as caught:
            timeout_engine.evaluate("1", {})
        assert caught.value.code == EXPRESSION_TIMEOUT

    async def test_script_execution_and_atomicity(self) -> None:
        """脚本受控执行：ConcurrentStableDict 与普通 dict、外部上下文、原子写回。"""
        engine = SafeExpressionEngine()
        stable: ConcurrentStableDict[str, object] = ConcurrentStableDict({"x": 1})
        assert engine.execute_script("x = x + 1\ny = 2\nx > 0", stable, ConcurrentStableDict({"ext": 9})) is True
        assert stable.get("x") == 2 and stable.get("y") == 2
        plain = {"x": 1}
        assert engine.execute_script("x = 3", plain) is True
        assert plain["x"] == 3
        before: ConcurrentStableDict[str, object] = ConcurrentStableDict({"x": 1})
        with pytest.raises(ExpressionError):
            engine.execute_script("x = 99\nx = missing", before)
        assert before.get("x") == 1
        with pytest.raises(ExpressionError) as caught:
            engine.execute_script("x = 1", "not-writable")
        assert caught.value.code == EXPRESSION_EVALUATION_ERROR
        with pytest.raises(ExpressionError) as caught:
            engine.execute_script("import os", before)
        assert caught.value.code == EXPRESSION_UNSAFE

    async def test_environment_and_error_classification(self) -> None:
        """Spiff 环境委托与异常链原因分类。"""
        environment = SafeWorkflowScriptEnvironment()
        context: ConcurrentStableDict[str, object] = ConcurrentStableDict({"amount": 5})
        assert environment.evaluate("amount > 1", context) is True
        assert (
            environment.evaluate("amount > 3", ConcurrentStableDict({"vip": True}), ConcurrentStableDict({"amount": 1}))
            is False
        )
        assert environment.evaluate("amount > 3", context, ConcurrentStableDict({"amount": 1})) is True
        assert environment.evaluate("amount > 3", context, "ignored") is True
        with pytest.raises(ValueError, match="语法非法"):
            environment.evaluate("amount >", context)
        with pytest.raises(ValueError, match="不允许的语法"):
            environment.evaluate("__import__('os')", context)
        with pytest.raises(ValueError, match="求值失败"):
            environment.evaluate("missing > 1", context)
        assert environment.execute("x = 1", ConcurrentStableDict()) is True
        assert classify_expression_error(ExpressionError(EXPRESSION_TIMEOUT, "timeout")) == "expression_timeout"
        assert classify_expression_error(ExpressionError(EXPRESSION_EVALUATION_ERROR, "err")) == "expression_error"
        assert classify_expression_error(GatewayRoutingError("gateway_no_match", "g", "no")) == "gateway_no_match"
        assert (
            classify_expression_error(GatewayRoutingError("gateway_multi_match", "g", "multi")) == "gateway_multi_match"
        )
        assert classify_expression_error(RuntimeError("other")) is None
        cause = ExpressionError(EXPRESSION_EVALUATION_ERROR, "inner")
        wrapper = RuntimeError("outer")
        wrapper.__cause__ = cause
        assert classify_expression_error(wrapper) == "expression_error"
        context_err = RuntimeError("outer2")
        context_err.__context__ = cause
        assert classify_expression_error(context_err) == "expression_error"


class TestExpressionXmlAndDocumentValidation(ServiceUnitCase):
    """XML schema 提取与 BPMN 校验器表达式位置集成。"""

    async def test_extract_schema_from_xml_variants(self) -> None:
        """XML 非法 / 不安全 / 根错误 / 无可执行流程 / 入口选择 / 声明非法与表单字段收集。"""
        assert extract_schema_from_xml("<!DOCTYPE x><bpmn:definitions/>").issue is not None
        unsafe = extract_schema_from_xml("<!DOCTYPE x><bpmn:definitions/>").issue
        assert unsafe is not None and unsafe.code == "XML_UNSAFE"
        bad = extract_schema_from_xml("<bad")
        assert bad.issue is not None and bad.issue.code == "XML_INVALID"
        wrong_root = extract_schema_from_xml("<foo/>")
        assert wrong_root.issue is not None and wrong_root.issue.code == "UNSUPPORTED_ELEMENT"
        no_proc = extract_schema_from_xml(
            '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"/>'
        )
        assert no_proc.issue is not None and no_proc.issue.code == "NO_EXECUTABLE_PROCESS"
        xml = _ns_xml(
            '<bpmn:userTask id="u" name="审批" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any" '
            'bms:formFields=\'{"amount":"readonly","a-b":"editable"}\'/>'
            '<bpmn:userTask id="u2" name="审批2" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any" '
            "bms:formFields='not-json'/>",
            attrs='bms:variables=\'{"amount":"number"}\'',
        )
        result = extract_schema_from_xml(xml)
        assert result.issue is None and result.process_id == "p1"
        assert result.schema.resolve("amount") is not None
        assert result.schema.resolve("form") is not None
        invalid_decl = _ns_xml(
            '<bpmn:userTask id="u" name="审批" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any"/>',
            attrs='bms:variables=\'{"business_type":"string"}\'',
        )
        invalid = extract_schema_from_xml(invalid_decl)
        assert invalid.issue is not None and invalid.issue.code == "INVALID_ATTRIBUTE_VALUE"
        assert invalid.process_id == "p1"
        multi = (
            '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
            'xmlns:bms="http://bms.local/schema/bpmn" id="D" targetNamespace="http://bms.local/bpmn">'
            '<bpmn:process id="p_call" isExecutable="true" bms:variables=\'{"caller":"string"}\'><bpmn:startEvent id="s"/>'
            '<bpmn:callActivity id="c" calledElement="p_main"/><bpmn:endEvent id="e"/>'
            '<bpmn:sequenceFlow id="a" sourceRef="s" targetRef="c"/>'
            '<bpmn:sequenceFlow id="b" sourceRef="c" targetRef="e"/></bpmn:process>'
            '<bpmn:process id="p_main" isExecutable="true" bms:variables=\'{"amount":"number"}\'>'
            '<bpmn:startEvent id="ms"/><bpmn:endEvent id="me"/>'
            '<bpmn:sequenceFlow id="ma" sourceRef="ms" targetRef="me"/></bpmn:process>'
            "</bpmn:definitions>"
        )
        picked = extract_schema_from_xml(multi)
        assert picked.issue is None and picked.process_id == "p_call"
        assert picked.schema.resolve("caller") is not None
        assert picked.schema.resolve("amount") is None
        cycle = (
            '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
            'id="D" targetNamespace="http://bms.local/bpmn">'
            '<bpmn:process id="p1" isExecutable="true"><bpmn:startEvent id="s1"/>'
            '<bpmn:callActivity id="c1" calledElement="p2"/><bpmn:endEvent id="e1"/>'
            '<bpmn:sequenceFlow id="f1" sourceRef="s1" targetRef="c1"/>'
            '<bpmn:sequenceFlow id="f2" sourceRef="c1" targetRef="e1"/></bpmn:process>'
            '<bpmn:process id="p2" isExecutable="true"><bpmn:startEvent id="s2"/>'
            '<bpmn:callActivity id="c2" calledElement="p1"/><bpmn:endEvent id="e2"/>'
            '<bpmn:sequenceFlow id="g1" sourceRef="s2" targetRef="c2"/>'
            '<bpmn:sequenceFlow id="g2" sourceRef="c2" targetRef="e2"/></bpmn:process>'
            "</bpmn:definitions>"
        )
        assert extract_schema_from_xml(cycle).process_id == "p1"
        default_xml = (
            '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
            'id="D" targetNamespace="http://bms.local/bpmn">'
            '<bpmn:message id="m" name="M"/>'
            '<bpmn:process id="p_off" isExecutable="false"><bpmn:startEvent id="s"/></bpmn:process>'
            '<bpmn:process id="p_on"><bpmn:startEvent id="os"/><bpmn:callActivity id="c"/>'
            '<bpmn:endEvent id="oe"/><bpmn:sequenceFlow id="of1" sourceRef="os" targetRef="c"/>'
            '<bpmn:sequenceFlow id="of2" sourceRef="c" targetRef="oe"/></bpmn:process>'
            "</bpmn:definitions>"
        )
        default_picked = extract_schema_from_xml(default_xml)
        assert default_picked.issue is None and default_picked.process_id == "p_on"
        # 直接提取 process schema
        import xml.etree.ElementTree as ET

        root = ET.fromstring(_ns_xml("<bpmn:startEvent id='s'/>", attrs='bms:variables=\'{"a":"string"}\''))
        process = root[0]
        assert extract_process_schema(process).schema.resolve("a") is not None

    async def test_bpmn_validator_expression_integration(self) -> None:
        """全部表达式位置：条件 / 条件事件 / 循环 / 多实例 / ad hoc / 脚本与变量声明错误。"""

        def check(
            body: str,
            attrs: str = 'bms:variables=\'{"amount":"number","items":{"type":"list","item":"number"},"flag":"boolean","loop":"number","x":"number"}\'',
        ) -> Any:
            return BpmnDefinitionValidator().validate(_ns_xml(body, attrs=attrs))

        def has(report: Any, code: str, element_id: str | None = None, prop: str | None = None) -> bool:
            for issue in report.issues.to_list():
                if issue.code != code:
                    continue
                if element_id is not None and issue.element_id != element_id:
                    continue
                if prop is not None and issue.property != prop:
                    continue
                return True
            return False

        valid_report = check(
            '<bpmn:startEvent id="s"/><bpmn:exclusiveGateway id="g" default="fd"/>'
            '<bpmn:userTask id="u" name="审批" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any">'
            '<bpmn:standardLoopCharacteristics loopMaximum="2"><bpmn:loopCondition>amount &lt; 10</bpmn:loopCondition></bpmn:standardLoopCharacteristics>'
            "</bpmn:userTask>"
            '<bpmn:userTask id="u2" name="审批2" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any">'
            "<bpmn:multiInstanceLoopCharacteristics><bpmn:loopCardinality>2</bpmn:loopCardinality>"
            "<bpmn:completionCondition>flag == True</bpmn:completionCondition></bpmn:multiInstanceLoopCharacteristics>"
            "</bpmn:userTask>"
            '<bpmn:scriptTask id="st"><bpmn:script>x = amount + 1</bpmn:script></bpmn:scriptTask>'
            '<bpmn:intermediateCatchEvent id="ce"><bpmn:conditionalEventDefinition><bpmn:condition>flag</bpmn:condition></bpmn:conditionalEventDefinition></bpmn:intermediateCatchEvent>'
            '<bpmn:endEvent id="e"/>'
            '<bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="g"/>'
            '<bpmn:sequenceFlow id="f2" sourceRef="g" targetRef="u"><bpmn:conditionExpression>amount &gt; 10</bpmn:conditionExpression></bpmn:sequenceFlow>'
            '<bpmn:sequenceFlow id="fd" sourceRef="g" targetRef="u2"/>'
            '<bpmn:sequenceFlow id="f3" sourceRef="u" targetRef="u2"/>'
            '<bpmn:sequenceFlow id="f4" sourceRef="u2" targetRef="st"/>'
            '<bpmn:sequenceFlow id="f5" sourceRef="st" targetRef="ce"/>'
            '<bpmn:sequenceFlow id="f6" sourceRef="ce" targetRef="e"/>'
        )
        assert valid_report.issues.to_list() == []
        invalid_decl = check(
            '<bpmn:startEvent id="s"/><bpmn:endEvent id="e"/><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e"/>',
            attrs="bms:variables='{bad'",
        )
        assert has(invalid_decl, "INVALID_ATTRIBUTE_VALUE", "p1", "bms:variables")
        bad_cond = check(
            '<bpmn:startEvent id="s"/><bpmn:exclusiveGateway id="g"/>'
            '<bpmn:endEvent id="e1"/><bpmn:endEvent id="e2"/>'
            '<bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="g"/>'
            '<bpmn:sequenceFlow id="f2" sourceRef="g" targetRef="e1"><bpmn:conditionExpression>missing &gt; 1</bpmn:conditionExpression></bpmn:sequenceFlow>'
            '<bpmn:sequenceFlow id="f3" sourceRef="g" targetRef="e2"><bpmn:conditionExpression>amount</bpmn:conditionExpression></bpmn:sequenceFlow>'
        )
        assert has(bad_cond, EXPRESSION_UNKNOWN_VARIABLE, "f2", "conditionExpression")
        assert has(bad_cond, EXPRESSION_TYPE_MISMATCH, "f3", "conditionExpression")
        bad_event = check(
            '<bpmn:startEvent id="s"/><bpmn:intermediateCatchEvent id="ce"><bpmn:conditionalEventDefinition><bpmn:condition>missing</bpmn:condition></bpmn:conditionalEventDefinition></bpmn:intermediateCatchEvent>'
            '<bpmn:endEvent id="e"/><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="ce"/><bpmn:sequenceFlow id="f2" sourceRef="ce" targetRef="e"/>'
        )
        assert has(bad_event, EXPRESSION_UNKNOWN_VARIABLE, "ce", "condition")
        bad_loops = check(
            '<bpmn:startEvent id="s"/><bpmn:userTask id="u" name="审批" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any">'
            '<bpmn:standardLoopCharacteristics loopMaximum="missing + 1"><bpmn:loopCondition>flag</bpmn:loopCondition></bpmn:standardLoopCharacteristics>'
            "</bpmn:userTask>"
            '<bpmn:userTask id="u2" name="审批2" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any">'
            "<bpmn:multiInstanceLoopCharacteristics><bpmn:loopDataInputRef>missing_items</bpmn:loopDataInputRef>"
            "<bpmn:completionCondition>flag</bpmn:completionCondition></bpmn:multiInstanceLoopCharacteristics>"
            "</bpmn:userTask>"
            '<bpmn:userTask id="u3" name="审批3" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any">'
            "<bpmn:multiInstanceLoopCharacteristics><bpmn:loopDataInputRef>amount</bpmn:loopDataInputRef></bpmn:multiInstanceLoopCharacteristics>"
            "</bpmn:userTask>"
            '<bpmn:userTask id="u4" name="审批4" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any">'
            "<bpmn:multiInstanceLoopCharacteristics><bpmn:loopCardinality>missing + 1</bpmn:loopCardinality>"
            "<bpmn:completionCondition>missing_flag</bpmn:completionCondition></bpmn:multiInstanceLoopCharacteristics>"
            "</bpmn:userTask>"
            '<bpmn:adHocSubProcess id="ah"><bpmn:completionCondition>missing_flag</bpmn:completionCondition>'
            '<bpmn:userTask id="u5" name="审批5" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any"/></bpmn:adHocSubProcess>'
            '<bpmn:endEvent id="e"/><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="u"/>'
            '<bpmn:sequenceFlow id="f2" sourceRef="u" targetRef="u2"/><bpmn:sequenceFlow id="f3" sourceRef="u2" targetRef="u3"/>'
            '<bpmn:sequenceFlow id="f4" sourceRef="u3" targetRef="u4"/><bpmn:sequenceFlow id="f5" sourceRef="u4" targetRef="ah"/>'
            '<bpmn:sequenceFlow id="f6" sourceRef="ah" targetRef="e"/>'
        )
        assert has(bad_loops, EXPRESSION_UNKNOWN_VARIABLE, "u", "loopMaximum")
        assert has(bad_loops, EXPRESSION_UNKNOWN_VARIABLE, "u2", "loopDataInputRef")
        assert has(bad_loops, EXPRESSION_TYPE_MISMATCH, "u3", "loopDataInputRef")
        assert has(bad_loops, EXPRESSION_UNKNOWN_VARIABLE, "u4", "loopCardinality")
        assert has(bad_loops, EXPRESSION_UNKNOWN_VARIABLE, "u4", "completionCondition")
        assert has(bad_loops, EXPRESSION_UNKNOWN_VARIABLE, "ah", "completionCondition")
        bad_script = check(
            '<bpmn:startEvent id="s"/><bpmn:scriptTask id="st"><bpmn:script>y = missing + 1</bpmn:script></bpmn:scriptTask>'
            '<bpmn:endEvent id="e"/><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="st"/><bpmn:sequenceFlow id="f2" sourceRef="st" targetRef="e"/>'
        )
        assert has(bad_script, "SCRIPT_UNSAFE", "st", "script")
        assert "脚本任务受控安全表达式校验失败" in next(
            issue.message for issue in bad_script.issues.to_list() if issue.code == "SCRIPT_UNSAFE"
        )
        # 循环基数纯数字 / 最大次数纯数字走原结构分支
        numeric_ok = check(
            '<bpmn:startEvent id="s"/><bpmn:userTask id="u" name="审批" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any">'
            '<bpmn:standardLoopCharacteristics loopMaximum="3"/><bpmn:multiInstanceLoopCharacteristics/>'
            "</bpmn:userTask><bpmn:endEvent id='e'/>"
            '<bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="u"/><bpmn:sequenceFlow id="f2" sourceRef="u" targetRef="e"/>'
        )
        assert has(numeric_ok, "LOOP_CONFIG_INVALID", "u")
        numeric_mi = check(
            '<bpmn:startEvent id="s"/><bpmn:userTask id="u" name="审批" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any">'
            "<bpmn:multiInstanceLoopCharacteristics><bpmn:loopCardinality>3</bpmn:loopCardinality></bpmn:multiInstanceLoopCharacteristics>"
            "</bpmn:userTask><bpmn:endEvent id='e'/>"
            '<bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="u"/><bpmn:sequenceFlow id="f2" sourceRef="u" targetRef="e"/>'
        )
        assert numeric_mi.issues.to_list() == []


class TestGatewayAndRuntime(ServiceUnitCase):
    """严格网关语义、快照兼容与异常原因映射单元测试。"""

    async def test_strict_gateway_routing_and_snapshot(self) -> None:
        """排他 / 包容：单命中、默认流兜底、无命中、排他多命中、条件非布尔与快照往返。"""
        runtime = SpiffRuntime()
        codec = SnapshotCodec()
        exclusive_ok = _ns_xml(
            '<bpmn:startEvent id="s"/><bpmn:exclusiveGateway id="g" default="fd"/>'
            '<bpmn:endEvent id="e1"/><bpmn:endEvent id="e2"/>'
            '<bpmn:sequenceFlow id="f0" sourceRef="s" targetRef="g"/>'
            '<bpmn:sequenceFlow id="f1" sourceRef="g" targetRef="e1"><bpmn:conditionExpression>amount &gt; 5</bpmn:conditionExpression></bpmn:sequenceFlow>'
            '<bpmn:sequenceFlow id="fd" sourceRef="g" targetRef="e2"/>'
        )
        wf = runtime.create_workflow(exclusive_ok, context=ConcurrentStableDict({"amount": 10}))
        assert runtime.is_completed(wf) is True
        spec = wf.spec.task_specs["g"]
        assert isinstance(spec, ExclusiveGateway)
        snapshot = codec.encode(wf, ConcurrentStableDict())
        decoded = codec.decode(SNAPSHOT_SCHEMA_VERSION, snapshot)
        assert isinstance(decoded.workflow.spec.task_specs["g"], ExclusiveGateway)
        assert runtime.is_completed(decoded.workflow) is True
        fallback = runtime.create_workflow(exclusive_ok, context=ConcurrentStableDict({"amount": 1}))
        assert runtime.is_completed(fallback) is True
        multi = _ns_xml(
            '<bpmn:startEvent id="s"/><bpmn:exclusiveGateway id="g"/>'
            '<bpmn:endEvent id="e1"/><bpmn:endEvent id="e2"/>'
            '<bpmn:sequenceFlow id="f0" sourceRef="s" targetRef="g"/>'
            '<bpmn:sequenceFlow id="f1" sourceRef="g" targetRef="e1"><bpmn:conditionExpression>amount &gt; 1</bpmn:conditionExpression></bpmn:sequenceFlow>'
            '<bpmn:sequenceFlow id="f2" sourceRef="g" targetRef="e2"><bpmn:conditionExpression>amount &gt; 2</bpmn:conditionExpression></bpmn:sequenceFlow>'
        )
        with pytest.raises(GatewayRoutingError) as caught:
            runtime.create_workflow(multi, context=ConcurrentStableDict({"amount": 5}))
        assert caught.value.reason == "gateway_multi_match"
        no_default = exclusive_ok.replace(' default="fd"', "").replace(
            '<bpmn:sequenceFlow id="fd" sourceRef="g" targetRef="e2"/>', ""
        )
        with pytest.raises(GatewayRoutingError) as caught:
            runtime.create_workflow(no_default, context=ConcurrentStableDict({"amount": 1}))
        assert caught.value.reason == "gateway_no_match"
        non_bool = exclusive_ok.replace("amount &gt; 5", "amount")
        with pytest.raises(ExpressionError) as caught:
            runtime.create_workflow(non_bool, context=ConcurrentStableDict({"amount": 10}))
        assert caught.value.code == EXPRESSION_TYPE_MISMATCH
        inclusive = _ns_xml(
            '<bpmn:startEvent id="s"/><bpmn:inclusiveGateway id="g" default="fd"/>'
            '<bpmn:endEvent id="e1"/><bpmn:endEvent id="e2"/><bpmn:endEvent id="ed"/>'
            '<bpmn:sequenceFlow id="f0" sourceRef="s" targetRef="g"/>'
            '<bpmn:sequenceFlow id="f1" sourceRef="g" targetRef="e1"><bpmn:conditionExpression>amount &gt; 1</bpmn:conditionExpression></bpmn:sequenceFlow>'
            '<bpmn:sequenceFlow id="f2" sourceRef="g" targetRef="e2"><bpmn:conditionExpression>amount &gt; 2</bpmn:conditionExpression></bpmn:sequenceFlow>'
            '<bpmn:sequenceFlow id="fd" sourceRef="g" targetRef="ed"/>'
        )
        inc_wf = runtime.create_workflow(inclusive, context=ConcurrentStableDict({"amount": 5}))
        assert runtime.is_completed(inc_wf) is True
        assert isinstance(inc_wf.spec.task_specs["g"], InclusiveGateway)
        inc_default = runtime.create_workflow(inclusive, context=ConcurrentStableDict({"amount": 0}))
        assert runtime.is_completed(inc_default) is True
        inc_none = inclusive.replace(' default="fd"', "").replace(
            '<bpmn:sequenceFlow id="fd" sourceRef="g" targetRef="ed"/>', ""
        )
        with pytest.raises(GatewayRoutingError) as caught:
            runtime.create_workflow(inc_none, context=ConcurrentStableDict({"amount": 0}))
        assert caught.value.reason == "gateway_no_match"

    async def test_scripts_and_context_in_create_workflow(self) -> None:
        """创建流程时的上下文注入与脚本任务执行。"""
        runtime = SpiffRuntime()
        xml = _ns_xml(
            '<bpmn:startEvent id="s"/><bpmn:scriptTask id="st"><bpmn:script>total = amount + 1</bpmn:script></bpmn:scriptTask>'
            '<bpmn:endEvent id="e"/><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="st"/>'
            '<bpmn:sequenceFlow id="f2" sourceRef="st" targetRef="e"/>'
        )
        wf = runtime.create_workflow(xml, context=ConcurrentStableDict({"amount": 4}))
        assert runtime.is_completed(wf) is True
        assert wf.data.get("total") == 5


@contextlib.asynccontextmanager
async def _open_session() -> AsyncGenerator[DbSession]:
    """测试会话开启器（共享租户库）。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


@contextlib.contextmanager
def _as_user(user_id: int) -> Generator[None]:
    """用户上下文切换。"""
    token = set_current_user_id(user_id)
    try:
        yield
    finally:
        reset_current_user_id(token)


class _FixedResolver(BaseFrameworkObject):
    """固定审批人解析器。"""

    def __init__(self, assignees: ConcurrentStableList[TaskAssignee]) -> None:
        self._assignees = assignees

    async def resolve(self, context: AssignmentContext) -> ConcurrentStableList[TaskAssignee]:
        del context
        return ConcurrentStableList(self._assignees)


def _error_reason(error: Any) -> object:
    """取业务异常 data.reason（测试辅助）。"""
    data = cast("ConcurrentStableDict[str, object]", error.data)
    return data.get("reason")


class TestEngineServiceIntegration(WorkflowDbCase):
    """引擎服务：启动内置上下文注入、网关 / 表达式异常映射 60002 / 60009 与实例 abnormal。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._runners: ConcurrentStableList[AsyncThreadRunner] = ConcurrentStableList()
        self._token = set_current_user_id(self.user_id())

    async def cleanup_layer(self) -> None:
        reset_current_user_id(self._token)
        for runner in self._runners.to_list():
            await runner.aclose()
        await super().cleanup_layer()

    def _service(self) -> WorkflowEngineService:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        resolver = _FixedResolver(ConcurrentStableList((TaskAssignee(user_id=self.user_id()),)))
        return WorkflowEngineService(
            sessions=_open_session,
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=10.0,
            assignee_resolver=resolver,
        )

    async def _deploy(self, service: WorkflowEngineService, xml: str) -> str:
        key = self.slug("expr")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=xml))
        return key

    async def test_start_context_and_expression_error_mapping(self) -> None:
        """启动期业务上下文注入条件分支；无命中 / 多命中 / 类型错误映射 60002。"""
        service = self._service()
        ctx_xml = _ns_xml(
            '<bpmn:startEvent id="s"/><bpmn:exclusiveGateway id="g" default="fd"/>'
            '<bpmn:userTask id="u" name="通过" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any"/>'
            '<bpmn:endEvent id="ed"/>'
            '<bpmn:sequenceFlow id="f0" sourceRef="s" targetRef="g"/>'
            '<bpmn:sequenceFlow id="f1" sourceRef="g" targetRef="u"><bpmn:conditionExpression>business_type == "order" and str(definition_version) == "1"</bpmn:conditionExpression></bpmn:sequenceFlow>'
            '<bpmn:sequenceFlow id="fd" sourceRef="g" targetRef="ed"/>'
            '<bpmn:sequenceFlow id="f2" sourceRef="u" targetRef="ed"/>'
        )
        key = await self._deploy(service, ctx_xml)
        instance = await service.start(key, business_type="order", business_id=self.slug("b1"))
        assert instance.status == "running" and instance.current_node == "u"
        instance2 = await service.start(key, business_type="other", business_id=self.slug("b2"))
        assert instance2.status == "finished"
        no_match = _ns_xml(
            '<bpmn:startEvent id="s"/><bpmn:exclusiveGateway id="g"/>'
            '<bpmn:endEvent id="e1"/><bpmn:endEvent id="e2"/>'
            '<bpmn:sequenceFlow id="f0" sourceRef="s" targetRef="g"/>'
            '<bpmn:sequenceFlow id="f1" sourceRef="g" targetRef="e1"><bpmn:conditionExpression>business_type == "x"</bpmn:conditionExpression></bpmn:sequenceFlow>'
            '<bpmn:sequenceFlow id="f2" sourceRef="g" targetRef="e2"><bpmn:conditionExpression>business_type == "y"</bpmn:conditionExpression></bpmn:sequenceFlow>'
        )
        key2 = await self._deploy(service, no_match)
        with pytest.raises(WorkflowInstanceStartError) as caught:
            await service.start(key2, business_type="z", business_id=self.slug("b3"))
        assert caught.value.code == 60002 and _error_reason(caught.value) == "gateway_no_match"
        multi_xml = no_match.replace('business_type == "x"', 'business_type == "z"').replace(
            'business_type == "y"', 'business_type == "z"'
        )
        key3 = await self._deploy(service, multi_xml)
        with pytest.raises(WorkflowInstanceStartError) as caught:
            await service.start(key3, business_type="z", business_id=self.slug("b4"))
        assert _error_reason(caught.value) == "gateway_multi_match"
        bad_type = no_match.replace('business_type == "x"', "business_type > 1")
        key4 = await self._deploy(service, bad_type)
        with pytest.raises(WorkflowInstanceStartError) as caught:
            await service.start(key4, business_type="z", business_id=self.slug("b5"))
        assert _error_reason(caught.value) == "expression_error"

    async def test_advance_expression_failures_mark_abnormal(self) -> None:
        """推进期多命中 / 无命中 / 类型错误映射 60009 并置实例 abnormal。"""
        service = self._service()
        base = (
            '<bpmn:startEvent id="s"/>'
            '<bpmn:userTask id="u" name="审批" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any"/>'
            '<bpmn:exclusiveGateway id="g"/>'
            '<bpmn:endEvent id="e1"/><bpmn:endEvent id="e2"/>'
            '<bpmn:sequenceFlow id="f0" sourceRef="s" targetRef="u"/>'
            '<bpmn:sequenceFlow id="f1" sourceRef="u" targetRef="g"/>'
            '<bpmn:sequenceFlow id="f2" sourceRef="g" targetRef="e1"><bpmn:conditionExpression>amount &gt; 0</bpmn:conditionExpression></bpmn:sequenceFlow>'
            '<bpmn:sequenceFlow id="f3" sourceRef="g" targetRef="e2"><bpmn:conditionExpression>amount &gt; 5</bpmn:conditionExpression></bpmn:sequenceFlow>'
        )
        key = await self._deploy(service, _ns_xml(base))
        instance = await service.start(key, business_type="t", business_id=self.slug("a1"))
        async with _open_session() as session:
            row = (
                (await session.execute(select(WfInstance).where(WfInstance.id == int(instance.process_id))))
                .scalars()
                .one()
            )
        from bms_workflow.domains.workflow.repositories.task import WfTaskRepository

        async with _open_session() as session:
            tasks = await WfTaskRepository(session).list_pending_for_instance(int(row.id))
        with pytest.raises(WorkflowEngineError) as caught:
            await service.complete_task(
                str(tasks.to_list()[0].id),
                action=WorkflowAction.APPROVE,
                variables=ConcurrentStableDict({"amount": 9}),
            )
        assert caught.value.code == 60009 and _error_reason(caught.value) == "gateway_multi_match"
        async with _open_session() as session:
            row = (
                (await session.execute(select(WfInstance).where(WfInstance.id == int(instance.process_id))))
                .scalars()
                .one()
            )
        assert row.status == "abnormal" and "gateway_multi_match" in str(row.abnormal_reason)
        # 条件类型错误 -> expression_error
        bad_type_key = await self._deploy(
            service,
            _ns_xml(base.replace("amount &gt; 0", 'amount &gt; "x"').replace("amount &gt; 5", "amount &gt; 6")),
        )
        inst2 = await service.start(bad_type_key, business_type="t", business_id=self.slug("a2"))
        async with _open_session() as session:
            row2 = (
                (await session.execute(select(WfInstance).where(WfInstance.id == int(inst2.process_id))))
                .scalars()
                .one()
            )
            tasks2 = await WfTaskRepository(session).list_pending_for_instance(int(row2.id))
        with pytest.raises(WorkflowEngineError) as caught:
            await service.complete_task(
                str(tasks2.to_list()[0].id),
                action=WorkflowAction.APPROVE,
                variables=ConcurrentStableDict({"amount": 1}),
            )
        assert _error_reason(caught.value) == "expression_error"
        async with _open_session() as session:
            row2 = (
                (await session.execute(select(WfInstance).where(WfInstance.id == int(inst2.process_id))))
                .scalars()
                .one()
            )
        assert row2.status == "abnormal"
