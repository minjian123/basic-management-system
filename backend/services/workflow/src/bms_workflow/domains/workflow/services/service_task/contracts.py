"""服务任务映射契约纯函数（03_06）：JSON 映射解析、`$var` 变量引用、类型匹配与入参 / 出参校验。

- 供定义校验器（保存 / 发布 / 模板导入，60006 明细）与执行器（执行期复检，60009 reason）共用同一口径；
- 无 IO、无数据库、不发起服务调用；集合参数与返回统一并发集合形态；
- `$var` 变量引用对象约定 `{"$var": "<路径>"}` 单键菱形，嵌套数组 / 对象递归解析；
  `inputMapping` 值为字面量或引用对象，`outputMapping` 值为扁平流程变量名。
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from typing import cast

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.serialization import normalize_collections
from bms_workflow.domains.workflow.services.service_task.descriptors import (
    FIELD_NAME_PATTERN,
    REASON_INPUT_INVALID,
    REASON_OUTPUT_INVALID,
    VAR_PATH_PATTERN,
    VARIABLE_NAME_PATTERN,
    ServiceTaskFieldSchema,
    ServiceTaskHandlerDescriptor,
)
from bms_workflow.domains.workflow.services.service_task.handlers import ServiceTaskExecutionFailure

__all__ = [
    "apply_output_mapping",
    "extract_var_reference_path",
    "is_variable_reference",
    "matches_type",
    "parse_json_mapping",
    "parse_output_mapping",
    "resolve_input_mapping",
    "resolve_variable_path",
    "validate_input_mapping_object",
    "validate_json_value_for_vars",
    "validate_output_mapping_object",
    "validate_outputs",
]

_FIELD_NAME_RE = re.compile(FIELD_NAME_PATTERN)
_VARIABLE_NAME_RE = re.compile(VARIABLE_NAME_PATTERN)
_VAR_PATH_RE = re.compile(VAR_PATH_PATTERN)
_MAX_VAR_PATH_LENGTH = 128


def parse_json_mapping(raw: str) -> ConcurrentStableDict[str, object]:
    """解析 JSON 对象映射文本（空串按空对象）。

    Args:
        raw: 原始 JSON 文本（可为空串）。

    Returns:
        ConcurrentStableDict[str, object]: 顶层映射（键为字符串）。

    Raises:
        ValueError: JSON 非法或顶层不是对象。
    """
    text = raw.strip()
    if not text:
        return ConcurrentStableDict()
    try:
        loaded: object = json.loads(text)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"不是合法 JSON：{exc}") from exc
    if not isinstance(loaded, Mapping):
        raise ValueError("须为 JSON 对象")
    mapping = cast("Mapping[str, object]", loaded)
    parsed: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for key, value in mapping.items():
        parsed.set(key, value)
    return parsed


def is_variable_reference(value: object) -> bool:
    """判断值是否为 `$var` 变量引用对象（含 `$var` 键的映射）。

    Args:
        value: 待判定值。

    Returns:
        bool: 含 `$var` 键的映射返回 True。
    """
    return isinstance(value, Mapping) and "$var" in value


def _var_reference_issue(value: ConcurrentStableDict[str, object]) -> str | None:
    """校验变量引用对象形态并返回错误说明（合法返回 None）。

    Args:
        value: 含 `$var` 键的映射。

    Returns:
        str | None: 错误说明；合法返回 None。
    """
    if len(value) != 1:
        return "变量引用对象只允许单键 $var"
    raw_path = value.get("$var")
    if not isinstance(raw_path, str):
        return "变量引用 $var 须为字符串路径"
    path = raw_path.strip()
    if not path or len(path) > _MAX_VAR_PATH_LENGTH:
        return "变量引用路径不能为空且不得超过 128 字符"
    if _VAR_PATH_RE.fullmatch(path) is None:
        return f"变量引用路径形态非法：{path[:64]}"
    return None


def extract_var_reference_path(value: object) -> str:
    """取合法变量引用对象的规范化路径（非法抛 ValueError）。

    Args:
        value: 变量引用对象。

    Returns:
        str: 去首尾空白的路径。

    Raises:
        ValueError: 非引用对象或形态非法。
    """
    if not is_variable_reference(value):
        raise ValueError("不是变量引用对象")
    source = cast("Mapping[object, object]", value)
    if len(source) != 1:
        raise ValueError("变量引用对象只允许单键 $var")
    raw_path = source.get("$var")
    if not isinstance(raw_path, str):
        raise ValueError("变量引用 $var 须为字符串路径")
    path = raw_path.strip()
    if not path or len(path) > _MAX_VAR_PATH_LENGTH:
        raise ValueError("变量引用路径不能为空且不得超过 128 字符")
    if _VAR_PATH_RE.fullmatch(path) is None:
        raise ValueError(f"变量引用路径形态非法：{path[:64]}")
    return path


def validate_json_value_for_vars(value: object) -> str | None:
    """递归校验嵌套 JSON 值中的 `$var` 引用对象形态（返回首条错误说明或 None）。

    Args:
        value: JSON 值（标量 / 数组 / 对象）。

    Returns:
        str | None: 错误说明；合法返回 None。
    """
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        if "$var" in mapping:
            raw_mapping: ConcurrentStableDict[str, object] = ConcurrentStableDict()
            for key, item in mapping.items():
                if not isinstance(key, str):
                    return "JSON 对象键须为字符串"
                raw_mapping.set(key, item)
            return _var_reference_issue(raw_mapping)
        for key, item in mapping.items():
            if not isinstance(key, str):
                return "JSON 对象键须为字符串"
            nested = validate_json_value_for_vars(item)
            if nested is not None:
                return nested
        return None
    if isinstance(value, (list, tuple)):
        items = cast("list[object] | tuple[object, ...]", value)
        for item in items:
            nested = validate_json_value_for_vars(item)
            if nested is not None:
                return nested
    return None


def matches_type(value: object, type_name: str) -> bool:
    """判断 JSON 值是否匹配声明类型（`any` 接受任意值）。

    Args:
        value: 待判定值。
        type_name: 字段类型（`string` / `number` / `boolean` / `list` / `object` / `any`）。

    Returns:
        bool: 类型匹配返回 True。
    """
    if type_name == "any":
        return True
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        return math.isfinite(float(value))
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "list":
        return isinstance(value, (list, tuple))
    if type_name == "object":
        return isinstance(value, Mapping)
    return False


def _fields_by_name(
    fields: ConcurrentStableFrozenList[ServiceTaskFieldSchema],
) -> ConcurrentStableDict[str, ServiceTaskFieldSchema]:
    """按名称索引字段契约（同名字段由描述符校验保证唯一）。

    Args:
        fields: 字段契约列表（冻结并发列表）。

    Returns:
        ConcurrentStableDict[str, ServiceTaskFieldSchema]: 名称 → 字段契约。
    """
    indexed: ConcurrentStableDict[str, ServiceTaskFieldSchema] = ConcurrentStableDict()
    for field in fields:
        indexed.set(field.name, field)
    return indexed


def validate_input_mapping_object(
    descriptor: ServiceTaskHandlerDescriptor,
    mapping: ConcurrentStableDict[str, object],
) -> ConcurrentStableList[str]:
    """校验入参映射对象的结构（键 / 必填 / `$var` 形态 / 字面量类型）。

    Args:
        descriptor: 处理器描述符。
        mapping: 已解析的入参映射对象。

    Returns:
        ConcurrentStableList[str]: 错误说明列表（空表示合法）。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    fields = _fields_by_name(descriptor.input_fields)
    for key, value in mapping.items():
        if _FIELD_NAME_RE.fullmatch(key) is None:
            errors.add(f"入参名非法：{key!r}")
            continue
        field = fields.get(key)
        if field is None:
            errors.add(f"未声明的入参字段：{key}")
            continue
        var_issue = validate_json_value_for_vars(value)
        if var_issue is not None:
            errors.add(f"入参 {key} 映射非法：{var_issue}")
            continue
        if is_variable_reference(value):
            continue
        if not matches_type(value, field.type):
            errors.add(f"入参 {key} 类型不符（期望 {field.type}）")
    for field in descriptor.input_fields:
        if field.required and field.name not in mapping:
            errors.add(f"缺少必填入参：{field.name}")
    return errors


def resolve_variable_path(variables: ConcurrentStableFrozenDict[str, object], path: str) -> tuple[bool, object]:
    """按点号路径从变量映射取值（仅映射段，不支持下标）。

    Args:
        variables: 任务 / 流程变量合并映射（冻结并发映射，嵌套值可为映射 / 数组 / 标量）。
        path: 变量路径（`a` 或 `a.b.c`）。

    Returns:
        tuple[bool, object]: `(是否找到, 取值)`；任一段缺失返回 `(False, None)`。
    """
    current: object = variables
    for segment in path.split("."):
        if not isinstance(current, Mapping):
            return False, None
        container = cast("Mapping[str, object]", current)
        if segment not in container:
            return False, None
        current = container.get(segment)
    return True, current


def _resolve_nested_value(value: object, variables: ConcurrentStableFrozenDict[str, object]) -> object:
    """递归解析字面量 / 数组 / 对象中的 `$var` 变量引用（缺失即失败）。

    Args:
        value: 待解析值。
        variables: 变量映射。

    Returns:
        object: 已解析并规整为 JSON 纯数据的值。

    Raises:
        ServiceTaskExecutionFailure: 变量引用缺失或形态非法（入参非法，不可重试）。
    """
    if is_variable_reference(value):
        path = extract_var_reference_path(value)
        found, resolved = resolve_variable_path(variables, path)
        if not found:
            raise ServiceTaskExecutionFailure(
                REASON_INPUT_INVALID,
                f"变量引用缺失：{path}",
                retryable=False,
            )
        return normalize_collections(resolved)
    if isinstance(value, Mapping):
        mapping = cast("Mapping[str, object]", value)
        resolved_mapping: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for key, item in mapping.items():
            resolved_mapping.set(key, _resolve_nested_value(item, variables))
        return normalize_collections(resolved_mapping)
    if isinstance(value, (list, tuple)):
        items = cast("list[object] | tuple[object, ...]", value)
        resolved_items: ConcurrentStableList[object] = ConcurrentStableList()
        for item in items:
            resolved_items.add(_resolve_nested_value(item, variables))
        return normalize_collections(resolved_items)
    return value


def resolve_input_mapping(
    descriptor: ServiceTaskHandlerDescriptor,
    raw: str,
    variables: ConcurrentStableFrozenDict[str, object],
) -> ConcurrentStableDict[str, object]:
    """执行期解析入参映射（解析 JSON → 结构复检 → 变量引用解析 → 类型复检）。

    Args:
        descriptor: 处理器描述符。
        raw: `bms:inputMapping` 原始 JSON 文本（空串按空对象）。
        variables: 任务数据与流程数据合并映射。

    Returns:
        ConcurrentStableDict[str, object]: 解析后的处理器入参。

    Raises:
        ServiceTaskExecutionFailure: 映射非法 / 必填缺失 / 变量缺失 / 类型不符（`service_task_input_invalid`）。
    """
    try:
        mapping = parse_json_mapping(raw)
    except ValueError as exc:
        raise ServiceTaskExecutionFailure(
            REASON_INPUT_INVALID,
            f"入参映射解析失败：{exc}",
            retryable=False,
        ) from exc
    errors = validate_input_mapping_object(descriptor, mapping)
    if len(errors) > 0:
        raise ServiceTaskExecutionFailure(
            REASON_INPUT_INVALID,
            "；".join(errors.to_list()),
            retryable=False,
        )
    fields = _fields_by_name(descriptor.input_fields)
    resolved: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for key, value in mapping.items():
        field = fields.get(key)
        if field is None:  # pragma: no cover - 上一步校验已拒绝未声明键
            raise ServiceTaskExecutionFailure(REASON_INPUT_INVALID, f"未声明的入参字段：{key}", retryable=False)
        if is_variable_reference(value):
            found, resolved_value = resolve_variable_path(variables, extract_var_reference_path(value))
            if not found:
                if field.required:
                    raise ServiceTaskExecutionFailure(
                        REASON_INPUT_INVALID,
                        f"必填入参变量引用缺失：{key}",
                        retryable=False,
                    )
                continue
            value = normalize_collections(resolved_value)
        else:
            value = _resolve_nested_value(value, variables)
        if not matches_type(value, field.type):
            raise ServiceTaskExecutionFailure(
                REASON_INPUT_INVALID,
                f"入参 {key} 类型不符（期望 {field.type}）",
                retryable=False,
            )
        resolved.set(key, value)
    return resolved


def validate_output_mapping_object(
    descriptor: ServiceTaskHandlerDescriptor | None,
    mapping: ConcurrentStableDict[str, object],
) -> ConcurrentStableList[str]:
    """校验输出映射对象的结构（键属于出参契约 / 目标为扁平流程变量名）。

    Args:
        descriptor: 处理器描述符（None 仅校验通用形态）。
        mapping: 已解析的输出映射对象。

    Returns:
        ConcurrentStableList[str]: 错误说明列表（空表示合法）。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    output_names: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    if descriptor is not None:
        for field in descriptor.output_fields:
            output_names.set(field.name, field.name)
    for key, value in mapping.items():
        if _FIELD_NAME_RE.fullmatch(key) is None:
            errors.add(f"输出映射键非法：{key!r}")
            continue
        if descriptor is not None and key not in output_names:
            errors.add(f"未声明的出参映射字段：{key}")
            continue
        if not isinstance(value, str) or _VARIABLE_NAME_RE.fullmatch(value) is None:
            errors.add(f"输出映射目标变量名非法：{key}")
    return errors


def parse_output_mapping(descriptor: ServiceTaskHandlerDescriptor, raw: str) -> ConcurrentStableDict[str, str]:
    """执行期解析出参映射文本（空串按空对象）。

    Args:
        descriptor: 处理器描述符。
        raw: `bms:outputMapping` 原始 JSON 文本。

    Returns:
        ConcurrentStableDict[str, str]: 出参名 → 目标流程变量名。

    Raises:
        ServiceTaskExecutionFailure: 映射非法（`service_task_output_invalid`，不可重试）。
    """
    try:
        parsed = parse_json_mapping(raw)
    except ValueError as exc:
        raise ServiceTaskExecutionFailure(
            REASON_OUTPUT_INVALID,
            f"输出映射解析失败：{exc}",
            retryable=False,
        ) from exc
    errors = validate_output_mapping_object(descriptor, parsed)
    if len(errors) > 0:
        raise ServiceTaskExecutionFailure(
            REASON_OUTPUT_INVALID,
            "；".join(errors.to_list()),
            retryable=False,
        )
    mapping: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for key, value in parsed.items():
        if not isinstance(value, str):  # pragma: no cover - 上一步校验已拦截
            raise ServiceTaskExecutionFailure(REASON_OUTPUT_INVALID, "输出映射值非法", retryable=False)
        mapping.set(key, value)
    return mapping


def validate_outputs(
    descriptor: ServiceTaskHandlerDescriptor, raw_outputs: object
) -> ConcurrentStableDict[str, object]:
    """校验处理器返回对象是否符合出参契约（未知字段 / 缺必填 / 类型不符拒绝）。

    Args:
        descriptor: 处理器描述符。
        raw_outputs: 处理器原始返回（须为映射）。

    Returns:
        ConcurrentStableDict[str, object]: 校验并规整后的出参映射。

    Raises:
        ServiceTaskExecutionFailure: 返回非法（`service_task_output_invalid`，不可重试）。
    """
    if not isinstance(raw_outputs, Mapping):
        raise ServiceTaskExecutionFailure(REASON_OUTPUT_INVALID, "处理器返回须为对象", retryable=False)
    fields = _fields_by_name(descriptor.output_fields)
    outputs: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for key, value in cast("Mapping[str, object]", raw_outputs).items():
        if key not in fields:
            raise ServiceTaskExecutionFailure(
                REASON_OUTPUT_INVALID,
                f"处理器返回未声明的出参字段：{key!r}",
                retryable=False,
            )
        field = fields.get(key)
        if field is None:  # pragma: no cover - 上方已判 key in fields
            raise ServiceTaskExecutionFailure(REASON_OUTPUT_INVALID, f"未声明的出参字段：{key}", retryable=False)
        if not matches_type(value, field.type):
            raise ServiceTaskExecutionFailure(
                REASON_OUTPUT_INVALID,
                f"出参 {key} 类型不符（期望 {field.type}）",
                retryable=False,
            )
        outputs.set(key, normalize_collections(value))
    for field in descriptor.output_fields:
        if field.required and field.name not in outputs:
            raise ServiceTaskExecutionFailure(
                REASON_OUTPUT_INVALID,
                f"缺少必填出参：{field.name}",
                retryable=False,
            )
    return outputs


def apply_output_mapping(
    descriptor: ServiceTaskHandlerDescriptor,
    outputs: ConcurrentStableDict[str, object],
    mapping: ConcurrentStableDict[str, str],
) -> ConcurrentStableDict[str, object]:
    """按输出映射（缺省同名）得到目标流程变量映射。

    Args:
        descriptor: 处理器描述符（按出参声明顺序生成稳定结果）。
        outputs: 已校验出参映射。
        mapping: 输出映射（出参名 → 目标变量名；可为空）。

    Returns:
        ConcurrentStableDict[str, object]: 目标流程变量名 → 值。
    """
    result: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for field in descriptor.output_fields:
        if field.name not in outputs:
            continue
        target = mapping.get(field.name, field.name)
        result.set(target, outputs.get(field.name))
    return result
