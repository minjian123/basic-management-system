"""表达式变量 schema、类型系统与流程变量声明解析（02_03）。

- `ExpressionType`：六类类型（`string` / `number` / `boolean` / `list` / `object` / `any`）及嵌套
  `fields` / `item` 声明；
- `VariableSchema`：内置流程上下文（9 个只读）+ `bms:variables` 声明变量 + 表单字段命名空间 `form`；
- `parse_variables_attribute`：解析 `process/@bms:variables` JSON 字符串并返回错误文案；
- `VariableHint`：上下文目录接口 / 前端 `ExpressionEditor` 的变量提示（名称、类型、来源、只读）。
"""

from __future__ import annotations

import json
import keyword
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
)
from bms_core.core.objects import BaseValueObject
from bms_workflow.domains.workflow.services.expression.functions import FUNCTION_NAMES
from bms_workflow.domains.workflow.services.expression.limits import (
    MAX_DECLARED_VARIABLES,
    MAX_VARIABLES_JSON_LENGTH,
)

__all__ = [
    "ANY_TYPE",
    "BOOLEAN_TYPE",
    "BUILTIN_VARIABLES",
    "FORM_NAMESPACE",
    "LIST_TYPE",
    "NUMBER_TYPE",
    "OBJECT_TYPE",
    "RESERVED_NAMES",
    "STRING_TYPE",
    "TYPE_ANY",
    "TYPE_BOOLEAN",
    "TYPE_LIST",
    "TYPE_NUMBER",
    "TYPE_OBJECT",
    "TYPE_STRING",
    "VARIABLE_NAME_PATTERN",
    "ExpressionType",
    "VariableDeclarationResult",
    "VariableHint",
    "VariableSchema",
    "VariableValueCheckResult",
    "build_variable_schema",
    "empty_variable_schema",
    "parse_variables_attribute",
    "type_label",
    "validate_variable_values",
]

TYPE_STRING = "string"
TYPE_NUMBER = "number"
TYPE_BOOLEAN = "boolean"
TYPE_LIST = "list"
TYPE_OBJECT = "object"
TYPE_ANY = "any"

_FORM_NAMESPACE = "form"
FORM_NAMESPACE = _FORM_NAMESPACE
VARIABLE_NAME_PATTERN = r"^[A-Za-z][A-Za-z0-9_]{0,63}$"
_FIELD_NAME_PATTERN = r"^[A-Za-z_][A-Za-z0-9_.-]{0,127}$"
_VARIABLE_NAME_RE = re.compile(VARIABLE_NAME_PATTERN)
_FIELD_NAME_RE = re.compile(_FIELD_NAME_PATTERN)
_IDENTIFIER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_MAX_TYPE_DEPTH = 8
_ALLOWED_SIMPLE_TYPES: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    {TYPE_STRING, TYPE_NUMBER, TYPE_BOOLEAN, TYPE_LIST, TYPE_OBJECT, TYPE_ANY}
)


@dataclass(frozen=True)
class ExpressionType(BaseValueObject):
    """表达式类型（值对象；支持嵌套对象字段与列表元素类型）。"""

    kind: str
    """类型名（`string` / `number` / `boolean` / `list` / `object` / `any`）。"""

    fields: ConcurrentStableFrozenDict[str, ExpressionType] | None = None
    """对象类型字段表；None 表示开放对象（字段按 `any` 处理）。"""

    item: ExpressionType | None = None
    """列表元素类型；None 表示 `any`。"""


STRING_TYPE = ExpressionType(kind=TYPE_STRING)
NUMBER_TYPE = ExpressionType(kind=TYPE_NUMBER)
BOOLEAN_TYPE = ExpressionType(kind=TYPE_BOOLEAN)
LIST_TYPE = ExpressionType(kind=TYPE_LIST)
OBJECT_TYPE = ExpressionType(kind=TYPE_OBJECT)
ANY_TYPE = ExpressionType(kind=TYPE_ANY)

_SIMPLE_TYPES: ConcurrentStableFrozenDict[str, ExpressionType] = ConcurrentStableFrozenDict(
    {
        TYPE_STRING: STRING_TYPE,
        TYPE_NUMBER: NUMBER_TYPE,
        TYPE_BOOLEAN: BOOLEAN_TYPE,
        TYPE_LIST: LIST_TYPE,
        TYPE_OBJECT: OBJECT_TYPE,
        TYPE_ANY: ANY_TYPE,
    }
)

BUILTIN_VARIABLES: ConcurrentStableFrozenDict[str, ExpressionType] = ConcurrentStableFrozenDict(
    {
        "business_type": STRING_TYPE,
        "business_id": STRING_TYPE,
        "initiator_id": STRING_TYPE,
        "initiator_name": STRING_TYPE,
        "current_node_id": STRING_TYPE,
        "current_node_name": STRING_TYPE,
        "instance_id": STRING_TYPE,
        "definition_key": STRING_TYPE,
        "definition_version": NUMBER_TYPE,
    }
)
"""内置流程上下文变量（9 个只读，固定类型）。"""

BUILTIN_ORDER: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(BUILTIN_VARIABLES.keys())

RESERVED_NAMES: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    {*BUILTIN_VARIABLES.keys(), FORM_NAMESPACE, *FUNCTION_NAMES}
)
"""保留名（内置上下文、`form` 命名空间与白名单函数名）。"""


def type_label(expression_type: ExpressionType) -> str:
    """输出类型的可读标签（前端提示使用）。

    Args:
        expression_type: 类型。

    Returns:
        str: 类型名（嵌套结构输出基础类型名）。
    """
    return expression_type.kind


@dataclass(frozen=True)
class VariableHint(BaseValueObject):
    """变量提示（上下文目录接口 / 前端变量面板）。"""

    name: str
    """变量或字段路径（如 `business_type`、`amount`、`order.dept`、`form["a-b"]`）。"""

    type: str
    """类型名。"""

    source: str
    """来源（`context` / `declared` / `form`）。"""

    readonly: bool
    """是否只读（内置与表单字段为 True）。"""


@dataclass(frozen=True)
class VariableDeclarationResult(BaseValueObject):
    """`bms:variables` 解析结果（声明变量表或首个错误文案）。"""

    variables: ConcurrentStableFrozenDict[str, ExpressionType]
    """解析成功的声明变量表。"""

    error: str | None = None
    """声明非法时的中文错误文案（None 表示合法）。"""


@dataclass(frozen=True)
class VariableValueCheckResult(BaseValueObject):
    """启动 / 动作流程变量值校验结果。"""

    valid: bool
    """校验通过返回 True。"""

    field: str | None = None
    """首个问题变量名 / 路径（通过时为空）。"""

    message: str | None = None
    """首个问题中文文案（有界，不包含具体变量值）。"""


@dataclass(frozen=True)
class VariableSchema(BaseValueObject):
    """表达式变量 schema（内置上下文 + 声明变量 + 表单字段命名空间）。"""

    declared: ConcurrentStableFrozenDict[str, ExpressionType]
    """`bms:variables` 声明变量表。"""

    form_fields: ConcurrentStableFrozenDict[str, ExpressionType]
    """`form` 命名空间字段表（字段名 → 类型，默认 `any`）。"""

    def resolve(self, name: str) -> ExpressionType | None:
        """按根变量名解析类型（内置 → 声明 → `form` 命名空间）。

        Args:
            name: 变量名。

        Returns:
            ExpressionType | None: 类型；未声明返回 None。
        """
        builtin = BUILTIN_VARIABLES.get(name)
        if builtin is not None:
            return builtin
        declared = self.declared.get(name)
        if declared is not None:
            return declared
        if name == FORM_NAMESPACE:
            return ExpressionType(kind=TYPE_OBJECT, fields=self.form_fields)
        return None

    def declares(self, name: str) -> bool:
        """判定变量名是否在 `bms:variables` 中显式声明（脚本赋值目标用）。

        Args:
            name: 变量名。

        Returns:
            bool: 已声明返回 True。
        """
        return name in self.declared

    def hints(self) -> ConcurrentStableFrozenList[VariableHint]:
        """输出可用变量提示清单（内置 → 声明（含嵌套字段）→ 表单字段）。

        Returns:
            ConcurrentStableFrozenList[VariableHint]: 变量提示列表。
        """
        hints: ConcurrentStableList[VariableHint] = ConcurrentStableList()
        for name in BUILTIN_ORDER:
            builtin = BUILTIN_VARIABLES[name]
            hints.add(VariableHint(name=name, type=type_label(builtin), source="context", readonly=True))
        for name, declared in self.declared.items():
            hints.add(VariableHint(name=name, type=type_label(declared), source="declared", readonly=False))
            _append_field_hints(hints, name, declared)
        for field_name, field_type in self.form_fields.items():
            path = (
                f"{FORM_NAMESPACE}.{field_name}"
                if _IDENTIFIER_RE.fullmatch(field_name)
                else f'{FORM_NAMESPACE}["{field_name}"]'
            )
            hints.add(VariableHint(name=path, type=type_label(field_type), source="form", readonly=True))
        return ConcurrentStableFrozenList(hints)


def _append_field_hints(
    hints: ConcurrentStableList[VariableHint], prefix: str, expression_type: ExpressionType
) -> None:
    """递归追加对象声明字段的变量提示。

    Args:
        hints: 目标提示列表。
        prefix: 父路径。
        expression_type: 父类型。
    """
    if expression_type.kind != TYPE_OBJECT or expression_type.fields is None:
        return
    for field_name, field_type in expression_type.fields.items():
        suffix = f".{field_name}" if _IDENTIFIER_RE.fullmatch(field_name) else f'["{field_name}"]'
        path = f"{prefix}{suffix}"
        hints.add(VariableHint(name=path, type=type_label(field_type), source="declared", readonly=False))
        _append_field_hints(hints, path, field_type)


def build_variable_schema(
    declaration: VariableDeclarationResult,
    form_field_keys: ConcurrentStableList[str],
) -> VariableSchema:
    """组装变量 schema（表单字段键去重、按出现顺序收录，类型 `any`）。

    Args:
        declaration: `bms:variables` 解析结果。
        form_field_keys: 表单字段键（按出现顺序）。

    Returns:
        VariableSchema: 变量 schema。
    """
    ordered: ConcurrentStableDict[str, ExpressionType] = ConcurrentStableDict()
    for key in form_field_keys:
        if key not in ordered:
            ordered.set(key, ANY_TYPE)
    return VariableSchema(
        declared=declaration.variables,
        form_fields=ConcurrentStableFrozenDict(ordered),
    )


def empty_variable_schema() -> VariableSchema:
    """构造仅含内置上下文的空 schema。

    Returns:
        VariableSchema: 空声明与空表单字段的 schema。
    """
    return VariableSchema(
        declared=ConcurrentStableFrozenDict(),
        form_fields=ConcurrentStableFrozenDict(),
    )


def _is_json_pure(value: object) -> bool:
    """判定值是否为 JSON 纯数据（有限数值、无自定义对象）。

    Args:
        value: 待判定值。

    Returns:
        bool: 纯数据返回 True。
    """
    if value is None or isinstance(value, (str, bool)):
        return True
    if isinstance(value, (int, float)):
        return not (isinstance(value, float) and (math.isnan(value) or math.isinf(value)))
    if isinstance(value, (list, tuple)):
        return all(_is_json_pure(item) for item in cast("list[object] | tuple[object, ...]", value))
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        return all(isinstance(key, str) and _is_json_pure(item) for key, item in mapping.items())
    return False


def _json_type_name(value: object) -> str:
    """输出错误提示用类型名（不暴露变量值；仅用于非 JSON 纯数据值）。

    Args:
        value: 非纯数据值。

    Returns:
        str: 类型标签。
    """
    if isinstance(value, (list, tuple)):
        return "list"
    if isinstance(value, Mapping):
        return "object"
    return type(value).__name__


def _validate_value_type(value: object, expected: ExpressionType, path: str) -> str | None:
    """按声明类型树递归校验 JSON 纯数据值。

    Args:
        value: 待校验值。
        expected: 期望类型。
        path: 变量路径（用于错误提示）。

    Returns:
        str | None: 校验通过返回 None；否则返回中文错误文案。
    """
    kind = expected.kind
    if kind == TYPE_ANY:
        return None
    if kind == TYPE_STRING:
        return None if isinstance(value, str) else f"流程变量 {path} 类型应为 string"
    if kind == TYPE_NUMBER:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return None
        return f"流程变量 {path} 类型应为 number"
    if kind == TYPE_BOOLEAN:
        return None if isinstance(value, bool) else f"流程变量 {path} 类型应为 boolean"
    if kind == TYPE_LIST:
        if not isinstance(value, (list, tuple)):
            return f"流程变量 {path} 类型应为 list"
        if expected.item is not None:
            items = cast("list[object] | tuple[object, ...]", value)
            for index, item in enumerate(items):
                error = _validate_value_type(item, expected.item, f"{path}[{index}]")
                if error is not None:
                    return error
        return None
    if kind == TYPE_OBJECT:
        if not isinstance(value, Mapping):
            return f"流程变量 {path} 类型应为 object"
        mapping = cast("Mapping[str, object]", value)
        if expected.fields is not None:
            for field_name in mapping:
                if field_name not in expected.fields:
                    return f"流程变量 {path} 含未声明字段：{field_name}"
            for field_name, field_type in expected.fields.items():
                if field_name in mapping:
                    error = _validate_value_type(mapping[field_name], field_type, f"{path}.{field_name}")
                    if error is not None:
                        return error
        return None
    return f"流程变量 {path} 类型声明不支持：{kind}"


def _invalid_variable(field: str | None, message: str) -> VariableValueCheckResult:
    """构造变量值校验失败结果（文案有界）。

    Args:
        field: 首个问题变量名（可空）。
        message: 中文错误文案。

    Returns:
        VariableValueCheckResult: 失败结果。
    """
    return VariableValueCheckResult(valid=False, field=field, message=message[:255])


def validate_variable_values(
    values: ConcurrentStableDict[str, object],
    schema: VariableSchema,
    *,
    has_declaration: bool | None = None,
) -> VariableValueCheckResult:
    """校验启动 / 动作流程变量值（与 02_03 类型树同源）。

    Args:
        values: 流程变量映射。
        schema: 入口流程变量 schema。
        has_declaration: 是否显式配置了 `bms:variables`（缺省按声明非空判定）。

    Returns:
        VariableValueCheckResult: 校验结果（`field` 为首个问题变量名，不包含变量值）。
    """
    strict = has_declaration if has_declaration is not None else len(schema.declared) > 0
    for raw_key, value in cast("Mapping[object, object]", values).items():
        if not isinstance(raw_key, str) or not raw_key:
            return _invalid_variable(None, "流程变量名必须为非空字符串")
        key = raw_key
        if key in RESERVED_NAMES:
            return _invalid_variable(key, f"流程变量名 {key} 为保留名，不可作为启动变量")
        if strict and key not in schema.declared:
            return _invalid_variable(key, f"流程变量 {key} 未在流程定义中声明")
        if not _is_json_pure(value):
            return _invalid_variable(key, f"流程变量 {key} 的值必须为 JSON 纯数据，实际类型：{_json_type_name(value)}")
        if strict:
            error = _validate_value_type(value, schema.declared[key], key)
            if error is not None:
                return _invalid_variable(key, error)
    return VariableValueCheckResult(valid=True)


def _parse_type_declaration(value: object, depth: int) -> ExpressionType:
    """解析单个类型声明（简单类型名或结构化 object / list 声明）。

    Args:
        value: JSON 值。
        depth: 当前嵌套深度（从 1 起）。

    Returns:
        ExpressionType: 解析后的类型。

    Raises:
        ValueError: 声明形态非法（中文文案）。
    """
    if depth > _MAX_TYPE_DEPTH:
        raise ValueError("流程变量声明 bms:variables 类型嵌套过深")
    if isinstance(value, str):
        simple = _SIMPLE_TYPES.get(value)
        if simple is None:
            raise ValueError(f"流程变量声明 bms:variables 类型不支持：{value}")
        return simple
    if not isinstance(value, dict):
        raise ValueError("流程变量声明 bms:variables 类型声明形态非法")
    typed = cast("Any", value)
    raw_kind = typed.get("type")
    if not isinstance(raw_kind, str) or raw_kind not in (TYPE_OBJECT, TYPE_LIST):
        raise ValueError("流程变量声明 bms:variables 结构化类型仅支持 object / list")
    if raw_kind == TYPE_OBJECT:
        if any(key not in ("type", "fields") for key in typed):
            raise ValueError("流程变量声明 bms:variables 对象类型含未知字段")
        raw_fields = typed.get("fields")
        if not isinstance(raw_fields, dict):
            raise ValueError("流程变量声明 bms:variables 对象类型必须提供 fields 对象")
        fields: ConcurrentStableDict[str, ExpressionType] = ConcurrentStableDict()
        field_items = cast("Any", raw_fields).items()
        for field_name, field_value in field_items:
            if not isinstance(field_name, str) or _FIELD_NAME_RE.fullmatch(field_name) is None:
                raise ValueError(f"流程变量声明 bms:variables 字段名非法：{field_name}")
            fields.set(field_name, _parse_type_declaration(field_value, depth + 1))
        return ExpressionType(kind=TYPE_OBJECT, fields=ConcurrentStableFrozenDict(fields))
    if any(key not in ("type", "item") for key in typed):
        raise ValueError("流程变量声明 bms:variables 列表类型含未知字段")
    if "item" not in typed:
        raise ValueError("流程变量声明 bms:variables 列表类型必须提供 item")
    return ExpressionType(kind=TYPE_LIST, item=_parse_type_declaration(typed["item"], depth + 1))


def _validate_variable_name(name: object) -> str:
    """校验变量名合法性（形态、关键字、保留名）。

    Args:
        name: 待校验键。

    Returns:
        str: 合法变量名。

    Raises:
        ValueError: 变量名非法。
    """
    if not isinstance(name, str) or _VARIABLE_NAME_RE.fullmatch(name) is None:
        raise ValueError(f"流程变量声明 bms:variables 变量名非法：{name}")
    if keyword.iskeyword(name) or name in RESERVED_NAMES:
        raise ValueError(f"流程变量声明 bms:variables 变量名为保留名：{name}")
    return name


def parse_variables_attribute(
    raw: str | None,
    *,
    max_length: int = MAX_VARIABLES_JSON_LENGTH,
    max_variables: int = MAX_DECLARED_VARIABLES,
) -> VariableDeclarationResult:
    """解析 `process/@bms:variables` JSON 字符串。

    Args:
        raw: 属性原文（None 表示未配置）。
        max_length: 文本长度上限（字符）。
        max_variables: 最多声明变量数。

    Returns:
        VariableDeclarationResult: 声明变量表或首个错误文案。
    """
    if raw is None:
        return VariableDeclarationResult(variables=ConcurrentStableFrozenDict())
    if len(raw) > max_length:
        return VariableDeclarationResult(
            variables=ConcurrentStableFrozenDict(),
            error=f"流程变量声明 bms:variables 超过 {max_length} 字符",
        )
    try:
        parsed = json.loads(raw)
    except ValueError:
        return VariableDeclarationResult(
            variables=ConcurrentStableFrozenDict(),
            error="流程变量声明 bms:variables 不是合法 JSON",
        )
    if not isinstance(parsed, dict):
        return VariableDeclarationResult(
            variables=ConcurrentStableFrozenDict(),
            error="流程变量声明 bms:variables 必须为 JSON 对象",
        )
    parsed_any = cast("Any", parsed)
    if len(parsed_any) > max_variables:
        return VariableDeclarationResult(
            variables=ConcurrentStableFrozenDict(),
            error=f"流程变量声明 bms:variables 变量数超过 {max_variables} 个",
        )
    variables: ConcurrentStableDict[str, ExpressionType] = ConcurrentStableDict()
    try:
        for name, declaration in parsed_any.items():
            valid_name = _validate_variable_name(name)
            variables.set(valid_name, _parse_type_declaration(declaration, 1))
    except ValueError as exc:
        return VariableDeclarationResult(
            variables=ConcurrentStableFrozenDict(),
            error=str(exc),
        )
    return VariableDeclarationResult(variables=ConcurrentStableFrozenDict(variables))
