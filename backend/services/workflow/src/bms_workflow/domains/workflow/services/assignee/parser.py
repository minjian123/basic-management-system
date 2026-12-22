"""审批人取值语法解析（五类来源取值与表单字段变量路径解析）。

失败一律抛 `AssigneeResolutionError(ASSIGNEE_REASON_INVALID_CONFIG)`；语法合法但取值为空由
上层解析器归 `assignee_missing`。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_workflow.domains.workflow.services.assignee.errors import (
    ASSIGNEE_REASON_INVALID_CONFIG,
    AssigneeResolutionError,
)

__all__ = [
    "extract_form_field_candidate_ids",
    "parse_dept_value",
    "parse_form_field_path",
    "parse_initiator_mode",
    "parse_subject_chain",
    "parse_user_ids",
]

_SUBJECT_CHAIN_PREFIXES: ConcurrentStableSet[str] = ConcurrentStableSet({"dept-manager", "post", "role"})
"""主体链可选目标前缀（`<前缀>:<键>`）。"""


def _invalid(message: str) -> AssigneeResolutionError:
    """构造审批人配置非法异常。

    Args:
        message: 中文描述。

    Returns:
        AssigneeResolutionError: 非法配置异常实例。
    """
    return AssigneeResolutionError(ASSIGNEE_REASON_INVALID_CONFIG, message)


def _has_control(value: str) -> bool:
    """判定字符串是否含控制字符。

    Args:
        value: 待判定文本。

    Returns:
        bool: 含控制字符返回 True。
    """
    return any(ord(character) < 32 or ord(character) == 127 for character in value)


def _positive_id(text: str, *, label: str) -> int:
    """解析十进制正整数用户 / 角色标识。

    Args:
        text: 原文（已去首尾空白）。
        label: 错误提示标签。

    Returns:
        int: 正整数标识。

    Raises:
        AssigneeResolutionError: 空串 / 非纯数字 / 非正数（配置非法）。
    """
    if not text or not text.isascii() or not text.isdigit():
        raise _invalid(f"{label}非法：{text!r}")
    parsed = int(text)
    if parsed <= 0:
        raise _invalid(f"{label}须为正整数：{text!r}")
    return parsed


def _dedupe_sorted(ids: ConcurrentStableList[int]) -> ConcurrentStableList[int]:
    """候选 ID 去重并按主键升序排列。

    Args:
        ids: 原始候选标识。

    Returns:
        ConcurrentStableList[int]: 去重升序清单。
    """
    unique: ConcurrentStableSet[int] = ConcurrentStableSet()
    for item in ids:
        unique.add(item)
    return ConcurrentStableList(sorted(unique))


def parse_user_ids(value: str) -> ConcurrentStableList[int]:
    """解析 `user` 来源的逗号分隔用户 ID 清单（禁止空项 / 非数字）。

    Args:
        value: 逗号分隔用户 ID 原文。

    Returns:
        ConcurrentStableList[int]: 去重升序用户 ID 清单。

    Raises:
        AssigneeResolutionError: 存在空项或非正整数项（配置非法）。
    """
    ids: ConcurrentStableList[int] = ConcurrentStableList()
    for raw_item in value.split(","):
        ids.add(_positive_id(raw_item.strip(), label="审批人用户标识"))
    return _dedupe_sorted(ids)


def parse_subject_chain(value: str) -> tuple[str, str]:
    """解析 `subject-chain` 来源取值（`dept-manager:` / `post:` / `role:` + 键）。

    Args:
        value: 主体链取值原文。

    Returns:
        tuple[str, str]: (组织主数据解析 kind, 键值)；`role` 键已校验为正整数。

    Raises:
        AssigneeResolutionError: 缺少冒号 / 前缀未知 / 键为空或超长（配置非法）。
    """
    text = value.strip()
    raw_prefix, sep, key = text.partition(":")
    prefix = raw_prefix.strip()
    key_text = key.strip()
    if not sep or prefix not in _SUBJECT_CHAIN_PREFIXES:
        raise _invalid(f"主体链取值非法：{value!r}")
    if not key_text or len(key_text) > 255 or _has_control(key_text):
        raise _invalid(f"主体链键值非法：{value!r}")
    if prefix == "role":
        _positive_id(key_text, label="角色标识")
    return prefix, key_text


def parse_dept_value(value: str) -> tuple[str, bool]:
    """解析 `dept` 来源取值（部门 ID / 编码，可选 `:subtree` 后缀）。

    Args:
        value: 部门取值原文。

    Returns:
        tuple[str, bool]: (部门 ID 或编码, 是否含下级部门成员)。

    Raises:
        AssigneeResolutionError: 为空 / 含未知后缀 / 超长（配置非法）。
    """
    text = value.strip()
    if not text or len(text) > 255 or _has_control(text):
        raise _invalid(f"部门取值非法：{value!r}")
    if ":" in text:
        parts = text.split(":")
        if len(parts) != 2 or parts[1].strip() != "subtree" or not parts[0].strip():
            raise _invalid(f"部门取值后缀非法：{value!r}")
        return parts[0].strip(), True
    return text, False


def parse_initiator_mode(value: str) -> str:
    """解析 `initiator-manager` 来源取值（`primary` / `all`）。

    Args:
        value: 主管解析策略原文。

    Returns:
        str: `primary` 或 `all`。

    Raises:
        AssigneeResolutionError: 取值非受支持策略（配置非法）。
    """
    mode = value.strip()
    if mode not in ("primary", "all"):
        raise _invalid(f"发起人主管解析策略非法：{value!r}")
    return mode


def parse_form_field_path(value: str) -> ConcurrentStableList[str]:
    """解析 `form-field` 来源取值（变量路径，`.` 分隔，段非空）。

    Args:
        value: 变量路径原文。

    Returns:
        ConcurrentStableList[str]: 路径段（按外层到内层顺序）。

    Raises:
        AssigneeResolutionError: 为空 / 存在空段 / 含控制字符（配置非法）。
    """
    text = value.strip()
    if not text or _has_control(text):
        raise _invalid(f"表单字段路径非法：{value!r}")
    segments: ConcurrentStableList[str] = ConcurrentStableList()
    for segment in text.split("."):
        trimmed = segment.strip()
        if not trimmed:
            raise _invalid(f"表单字段路径含空段：{value!r}")
        segments.add(trimmed)
    return segments


def _form_scalar_id(value: object) -> int:
    """解析表单字段标量用户 ID（正整数 / 十进制字符串）。

    Args:
        value: 标量值。

    Returns:
        int: 用户标识。

    Raises:
        AssigneeResolutionError: 布尔 / 非数字 / 非正数（配置非法）。
    """
    if isinstance(value, bool):
        raise _invalid("表单字段用户标识不能为布尔值")
    if isinstance(value, int):
        if value <= 0:
            raise _invalid(f"表单字段用户标识须为正整数：{value!r}")
        return value
    if isinstance(value, str):
        return _positive_id(value.strip(), label="表单字段用户标识")
    raise _invalid(f"表单字段用户标识类型非法：{type(value).__name__}")


def _form_value_ids(value: object) -> ConcurrentStableList[int]:
    """把表单字段变量值转为用户 ID 清单（空值返回空清单）。

    Args:
        value: 变量值（None / 整数 / 十进制字符串 / 用户 ID 列表 / 逗号分隔字符串）。

    Returns:
        ConcurrentStableList[int]: 用户 ID 清单（未去重）。

    Raises:
        AssigneeResolutionError: 类型非法或存在非数字项（配置非法）。
    """
    if value is None:
        return ConcurrentStableList()
    if isinstance(value, bool):
        raise _invalid("表单字段审批人不能为布尔值")
    if isinstance(value, int):
        return ConcurrentStableList((_form_scalar_id(value),))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ConcurrentStableList()
        ids: ConcurrentStableList[int] = ConcurrentStableList()
        for raw_item in text.split(","):
            ids.add(_positive_id(raw_item.strip(), label="表单字段用户标识"))
        return ids
    if isinstance(value, list | tuple | ConcurrentStableList | ConcurrentStableSet):
        ids = ConcurrentStableList()
        items = cast(
            "list[object] | tuple[object, ...] | ConcurrentStableList[object] | ConcurrentStableSet[object]",
            value,
        )
        for item in items:
            ids.add(_form_scalar_id(item))
        return ids
    raise _invalid(f"表单字段审批人取值类型非法：{type(value).__name__}")


def extract_form_field_candidate_ids(
    variables: ConcurrentStableDict[str, object],
    path: ConcurrentStableList[str],
) -> ConcurrentStableList[int]:
    """按变量路径从任务变量上下文取表单字段候选用户 ID。

    Args:
        variables: 任务变量上下文（流程数据 + 任务数据合并副本）。
        path: 变量路径段。

    Returns:
        ConcurrentStableList[int]: 候选用户 ID（去重升序；变量缺失 / 空值返回空清单）。

    Raises:
        AssigneeResolutionError: 中间路径非对象或变量值类型非法（配置非法）。
    """
    current: object = variables
    for segment in path:
        if not isinstance(current, Mapping):
            raise _invalid(f"表单字段路径中间值不是对象：{segment!r}")
        mapping = cast("Mapping[str, object]", current)
        if segment not in mapping:
            return ConcurrentStableList()
        current = mapping.get(segment)
    return _dedupe_sorted(_form_value_ids(current))
