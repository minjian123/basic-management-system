"""安全表达式白名单函数注册表与受控实现（02_03）。

- `FUNCTION_SPECS`：函数名 → 签名 / 参数类型 / 返回类型 / 中文说明（静态类型检查与前端目录同源）；
- 仅允许确定性、无副作用、不触网 / 文件 / 进程 / 时间 / 随机的安全函数；
- 运行期 `call_function` 再次校参数数量与类型，调用实现采用显式分支，不调用任意可调用对象。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
)
from bms_core.core.objects import BaseValueObject
from bms_workflow.domains.workflow.services.expression.issues import ExpressionError
from bms_workflow.domains.workflow.services.expression.limits import (
    EXPRESSION_EVALUATION_ERROR,
    EXPRESSION_TYPE_MISMATCH,
)

__all__ = [
    "FUNCTION_NAMES",
    "FUNCTION_SPECS",
    "FunctionSpec",
    "call_function",
    "runtime_kind",
]

_STRING: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet({"string"})
_NUMBER: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet({"number"})
_BOOLEAN: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet({"boolean"})
_ANY: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet({"any"})
_LIST: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet({"list"})
_OBJECT: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet({"object"})
_CONTAINER: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet({"string", "list", "object"})
_INT_CONVERT: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet({"number", "string", "boolean"})
_INTEGER_TEXT = re.compile(r"^[+-]?[0-9]+$")


@dataclass(frozen=True)
class FunctionSpec(BaseValueObject):
    """白名单函数规格（值对象）。"""

    name: str
    """函数名（同时为保留名）。"""

    signature: str
    """可读签名（前端提示与接口目录输出）。"""

    return_type: str
    """返回类型（`string` / `number` / `boolean`）。"""

    description: str
    """中文说明。"""

    arg_types: ConcurrentStableFrozenList[ConcurrentStableFrozenSet[str]]
    """各固定位置实参允许的类型集合（按位置）。"""

    min_args: int
    """最少实参数量。"""

    variadic: ConcurrentStableFrozenSet[str] | None = None
    """变参允许类型（None 表示不允许超出 `arg_types` 的实参）。"""


def _arg_spec(*allowed: ConcurrentStableFrozenSet[str]) -> ConcurrentStableFrozenList[ConcurrentStableFrozenSet[str]]:
    """构造固定位置参数类型清单。

    Args:
        *allowed: 各位置允许的类型集合。

    Returns:
        ConcurrentStableFrozenList[ConcurrentStableFrozenSet[str]]: 位置类型清单。
    """
    return ConcurrentStableFrozenList(allowed)


def _spec(
    name: str,
    signature: str,
    return_type: str,
    description: str,
    arg_types: ConcurrentStableFrozenList[ConcurrentStableFrozenSet[str]],
    min_args: int,
    variadic: ConcurrentStableFrozenSet[str] | None = None,
) -> FunctionSpec:
    """构造单个函数规格。

    Args:
        name: 函数名。
        signature: 签名。
        return_type: 返回类型。
        description: 中文说明。
        arg_types: 位置参数类型。
        min_args: 最少参数数。
        variadic: 变参类型（可空）。

    Returns:
        FunctionSpec: 函数规格。
    """
    return FunctionSpec(
        name=name,
        signature=signature,
        return_type=return_type,
        description=description,
        arg_types=arg_types,
        min_args=min_args,
        variadic=variadic,
    )


FUNCTION_SPECS: ConcurrentStableFrozenDict[str, FunctionSpec] = ConcurrentStableFrozenDict(
    {
        "len": _spec(
            "len",
            "len(x: string|list|object) -> number",
            "number",
            "返回字符 / 元素 / 键数量",
            _arg_spec(_CONTAINER),
            1,
        ),
        "abs": _spec("abs", "abs(x: number) -> number", "number", "返回数值的绝对值", _arg_spec(_NUMBER), 1),
        "min": _spec(
            "min",
            "min(a: number, b: number, ...) -> number",
            "number",
            "返回至少两个数值中的最小值",
            _arg_spec(),
            2,
            _NUMBER,
        ),
        "max": _spec(
            "max",
            "max(a: number, b: number, ...) -> number",
            "number",
            "返回至少两个数值中的最大值",
            _arg_spec(),
            2,
            _NUMBER,
        ),
        "round": _spec(
            "round",
            "round(x: number, digits?: number) -> number",
            "number",
            "四舍五入，digits 为非负整数（缺省 0）",
            _arg_spec(_NUMBER, _NUMBER),
            1,
        ),
        "int": _spec(
            "int",
            "int(x: number|string|boolean) -> number",
            "number",
            "转换为整数；字符串仅接受十进制整数文本",
            _arg_spec(_INT_CONVERT),
            1,
        ),
        "float": _spec(
            "float",
            "float(x: number|string|boolean) -> number",
            "number",
            "转换为浮点数；字符串仅接受有限十进制数字文本",
            _arg_spec(_INT_CONVERT),
            1,
        ),
        "str": _spec("str", "str(x: any) -> string", "string", "转换为字符串（纯数据类型）", _arg_spec(_ANY), 1),
        "bool": _spec("bool", "bool(x: any) -> boolean", "boolean", "按纯数据类型真值规则转换布尔", _arg_spec(_ANY), 1),
        "lower": _spec("lower", "lower(s: string) -> string", "string", "字符串转小写", _arg_spec(_STRING), 1),
        "upper": _spec("upper", "upper(s: string) -> string", "string", "字符串转大写", _arg_spec(_STRING), 1),
        "contains": _spec(
            "contains",
            "contains(container: string|list|object, item: any) -> boolean",
            "boolean",
            "判断字符串子串 / 列表元素 / 对象键是否存在",
            _arg_spec(_CONTAINER, _ANY),
            2,
        ),
        "startswith": _spec(
            "startswith",
            "startswith(s: string, prefix: string) -> boolean",
            "boolean",
            "判断字符串是否以指定前缀开头",
            _arg_spec(_STRING, _STRING),
            2,
        ),
        "endswith": _spec(
            "endswith",
            "endswith(s: string, suffix: string) -> boolean",
            "boolean",
            "判断字符串是否以指定后缀结尾",
            _arg_spec(_STRING, _STRING),
            2,
        ),
    }
)
"""白名单函数注册表（单一来源）。"""

FUNCTION_NAMES: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(FUNCTION_SPECS.keys())
"""全部白名单函数名（保留名集合）。"""


def runtime_kind(value: object) -> str:
    """判定运行期纯数据类型（bool 优先于 int，映射按 object）。

    Args:
        value: 运行期值。

    Returns:
        str: 类型名（`none` / `boolean` / `number` / `string` / `list` / `object` / `unknown`）。
    """
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (list, tuple)):
        return "list"
    if isinstance(value, Mapping):
        return "object"
    return "unknown"


def _check_args(name: str, spec: FunctionSpec, args: ConcurrentStableList[object]) -> None:
    """运行期校验函数实参数量与类型。

    Args:
        name: 函数名。
        spec: 函数规格。
        args: 实参列表。

    Raises:
        ExpressionError: 参数数量或类型不符（`EXPRESSION_TYPE_MISMATCH`）。
    """
    count = len(args)
    if count < spec.min_args or (spec.variadic is None and count > len(spec.arg_types)):
        raise ExpressionError(EXPRESSION_TYPE_MISMATCH, f"表达式求值失败：函数 {name} 参数数量不符")
    for index in range(count):
        allowed = spec.arg_types[index] if index < len(spec.arg_types) else spec.variadic
        if allowed is None:  # pragma: no cover - 数量校验已排除超出固定参数且无变参的情况
            raise ExpressionError(EXPRESSION_TYPE_MISMATCH, f"表达式求值失败：函数 {name} 参数数量不符")
        kind = runtime_kind(args[index])
        if "any" in allowed or kind in allowed:
            continue
        raise ExpressionError(
            EXPRESSION_TYPE_MISMATCH,
            f"表达式求值失败：函数 {name} 第 {index + 1} 个参数类型不兼容",
        )


def _truthy(value: object) -> bool:
    """纯数据类型真值判断（未知对象类型拒绝）。

    Args:
        value: 运行期值。

    Returns:
        bool: 真值结果。

    Raises:
        ExpressionError: 未知对象类型（`EXPRESSION_TYPE_MISMATCH`）。
    """
    kind = runtime_kind(value)
    if kind == "unknown":
        raise ExpressionError(EXPRESSION_TYPE_MISMATCH, "表达式求值失败：bool 参数类型不兼容")
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return len(value) > 0
    if isinstance(value, (list, tuple)):
        return len(cast("list[object] | tuple[object, ...]", value)) > 0
    return len(cast("Mapping[object, object]", value)) > 0


def _safe_text(value: object) -> str:
    """受控字符串转换（只接受纯数据类型，避免触发任意对象方法）。

    Args:
        value: 运行期值。

    Returns:
        str: 字符串结果。

    Raises:
        ExpressionError: 未知对象类型（`EXPRESSION_TYPE_MISMATCH`）。
    """
    if value is None:
        return "None"
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (str, int, float)):
        return str(value)
    kind = runtime_kind(value)
    if kind in ("list", "object"):
        parts: ConcurrentStableList[str] = ConcurrentStableList()
        if kind == "list":
            for item in cast("list[object] | tuple[object, ...]", value):
                parts.add(_safe_text(item))
            return "[" + ", ".join(parts) + "]"
        mapping = cast("Mapping[object, object]", value)
        for key in mapping:
            parts.add(f"{_safe_text(key)}: {_safe_text(mapping[key])}")
        return "{" + ", ".join(parts) + "}"
    raise ExpressionError(EXPRESSION_TYPE_MISMATCH, "表达式求值失败：str 参数类型不兼容")


def _to_int(value: object) -> int:
    """整数转换（字符串仅十进制整数文本）。

    Args:
        value: 运行期值。

    Returns:
        int: 整数结果。

    Raises:
        ExpressionError: 文本非法（`EXPRESSION_EVALUATION_ERROR`）。
    """
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if _INTEGER_TEXT.fullmatch(text) is None:
        raise ExpressionError(EXPRESSION_EVALUATION_ERROR, "表达式求值失败：int 参数不是合法整数文本")
    return int(text)


def _to_float(value: object) -> float:
    """浮点转换（拒绝非有限数）。

    Args:
        value: 运行期值。

    Returns:
        float: 浮点结果。

    Raises:
        ExpressionError: 文本非法或非有限数（`EXPRESSION_EVALUATION_ERROR`）。
    """
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        result = float(value)
    else:
        try:
            result = float(str(value).strip())
        except ValueError as exc:
            raise ExpressionError(EXPRESSION_EVALUATION_ERROR, "表达式求值失败：float 参数不是合法数字文本") from exc
    if not math.isfinite(result):
        raise ExpressionError(EXPRESSION_EVALUATION_ERROR, "表达式求值失败：float 参数不是有限数")
    return result


def call_function(name: str, args: ConcurrentStableList[object]) -> object:
    """按白名单调用函数并做运行期参数校验。

    Args:
        name: 白名单函数名（调用前已由安全白名单确认）。
        args: 求值后的实参列表。

    Returns:
        object: 函数返回值（纯数据类型）。

    Raises:
        ExpressionError: 参数类型 / 数量不符或值非法。
    """
    spec = FUNCTION_SPECS[name]
    _check_args(name, spec, args)
    if name == "len":
        return len(args[0])  # type: ignore[arg-type]
    if name == "abs":
        return abs(args[0])  # type: ignore[arg-type]
    if name in ("min", "max"):
        numbers: ConcurrentStableList[float | int] = ConcurrentStableList()
        for item in args:
            numbers.add(cast("float | int", item))
        return min(numbers) if name == "min" else max(numbers)
    if name == "round":
        x = args[0]
        if len(args) == 1:
            return round(x)  # type: ignore[arg-type]
        digits = args[1]
        if isinstance(digits, bool) or not isinstance(digits, int) or digits < 0:
            raise ExpressionError(EXPRESSION_EVALUATION_ERROR, "表达式求值失败：round 小数位数须为非负整数")
        return round(x, digits)  # type: ignore[arg-type]
    if name == "int":
        return _to_int(args[0])
    if name == "float":
        return _to_float(args[0])
    if name == "str":
        return _safe_text(args[0])
    if name == "bool":
        return _truthy(args[0])
    if name == "lower":
        return str(args[0]).lower()
    if name == "upper":
        return str(args[0]).upper()
    if name == "contains":
        container = args[0]
        item = args[1]
        try:
            return item in container  # type: ignore[operator]
        except TypeError as exc:
            raise ExpressionError(EXPRESSION_EVALUATION_ERROR, "表达式求值失败：contains 参数类型不兼容") from exc
    if name == "startswith":
        return str(args[0]).startswith(str(args[1]))
    return str(args[0]).endswith(str(args[1]))
