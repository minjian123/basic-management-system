"""服务任务处理器描述符、字段契约与装配期校验（03_06）。

- `ServiceTaskFieldSchema` / `ServiceTaskHandlerDescriptor`：值对象（冻结），描述处理器键、名称、
  实现方式、能力名、入参 / 出参契约、超时 / 重试 / 错误策略 / 限流、所需权限元数据与敏感字段声明；
- `validate_handler_descriptor`：装配期校验（非法 / 重复键拒启，fail-closed）；不访问数据库、不发起调用；
- 常量集中在本文档，供校验器、注册表、执行器、接口契约共用同一口径。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from bms_core.core.concurrent import (
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableSet,
)
from bms_core.core.exceptions import CatalogError
from bms_core.core.objects import BaseValueObject

__all__ = [
    "ALLOWED_VALUE_TYPES",
    "ERROR_POLICIES",
    "ERROR_POLICY_FAIL",
    "ERROR_POLICY_RETRY",
    "FIELD_NAME_PATTERN",
    "HANDLER_KEY_PATTERN",
    "IMPLEMENTATIONS",
    "IMPLEMENTATION_CAPABILITY",
    "IMPLEMENTATION_IN_PROCESS",
    "MAX_FIELD_DESCRIPTION_LENGTH",
    "MAX_HANDLER_DESCRIPTION_LENGTH",
    "MAX_HANDLER_KEY_LENGTH",
    "MAX_HANDLER_NAME_LENGTH",
    "MAX_MAX_RETRIES",
    "MAX_RATE_LIMIT_PER_MINUTE",
    "MAX_RETRY_BACKOFF_SECONDS",
    "MAX_TIMEOUT_SECONDS",
    "MIN_TIMEOUT_SECONDS",
    "PERMISSION_PATTERN",
    "REASON_FAILED",
    "REASON_INPUT_INVALID",
    "REASON_OUTPUT_INVALID",
    "REASON_TIMEOUT",
    "REASON_UNREGISTERED",
    "SERVICE_TASK_REASONS",
    "VARIABLE_NAME_PATTERN",
    "VAR_PATH_PATTERN",
    "ServiceTaskFieldSchema",
    "ServiceTaskHandlerDescriptor",
    "validate_handler_descriptor",
]

HANDLER_KEY_PATTERN = r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$"
"""处理器键形态（1～128；字母开头，允许字母 / 数字 / `_` / `.` / `-`）。"""

FIELD_NAME_PATTERN = r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$"
"""处理器入参 / 出参字段名形态（与 02_02 `bms:inputMapping` 键规则一致）。"""

VARIABLE_NAME_PATTERN = r"^[A-Za-z][A-Za-z0-9_]{0,63}$"
"""扁平流程变量名形态（与 02_03 变量声明一致；输出映射目标变量只允许此形态）。"""

VAR_PATH_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$"
"""`$var` 变量引用路径形态（点号分隔标识符；段长总长 ≤128）。"""

PERMISSION_PATTERN = r"^[a-z][a-z0-9_]{0,31}:[a-z][a-z0-9_]{0,31}$"
"""所需权限码元数据形态（`业务:动作`，与既有权限码同形）。"""

IMPLEMENTATION_IN_PROCESS = "in_process"
"""实现方式：进程内处理器。"""

IMPLEMENTATION_CAPABILITY = "capability"
"""实现方式：服务间能力契约调用。"""

IMPLEMENTATIONS: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    (IMPLEMENTATION_IN_PROCESS, IMPLEMENTATION_CAPABILITY)
)
"""允许的实现方式集合。"""

ERROR_POLICY_FAIL = "fail"
"""错误策略：首次失败即终止（不重试）。"""

ERROR_POLICY_RETRY = "retry"
"""错误策略：按 `max_retries` / `retry_backoff_seconds` 重试后终止。"""

ERROR_POLICIES: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet((ERROR_POLICY_FAIL, ERROR_POLICY_RETRY))
"""允许的错误策略集合。"""

ALLOWED_VALUE_TYPES: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    ("string", "number", "boolean", "list", "object", "any")
)
"""允许的字段值类型（与 02_03 变量类型词表一致）。"""

REASON_UNREGISTERED = "service_task_unregistered"
"""服务任务失败原因：处理器未登记（执行期复检失败，不调用）。"""

REASON_INPUT_INVALID = "service_task_input_invalid"
"""服务任务失败原因：入参映射非法 / 变量缺失 / 类型不符。"""

REASON_TIMEOUT = "service_task_timeout"
"""服务任务失败原因：单次调用超时。"""

REASON_FAILED = "service_task_failed"
"""服务任务失败原因：处理器 / 能力调用失败（不可重试或重试耗尽）。"""

REASON_OUTPUT_INVALID = "service_task_output_invalid"
"""服务任务失败原因：处理器返回非法（非对象 / 未知字段 / 缺必填 / 类型不符 / 映射非法）。"""

SERVICE_TASK_REASONS: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    (REASON_UNREGISTERED, REASON_INPUT_INVALID, REASON_TIMEOUT, REASON_FAILED, REASON_OUTPUT_INVALID)
)
"""服务任务失败原因全集（与设计 §3 决策 8 对齐）。"""

MIN_TIMEOUT_SECONDS = 0.1
"""单次尝试超时下限（秒）。"""

MAX_TIMEOUT_SECONDS = 30.0
"""单次尝试超时上限（秒）。"""

MAX_MAX_RETRIES = 5
"""最大重试次数上限（不含首次）。"""

MAX_RETRY_BACKOFF_SECONDS = 10.0
"""重试指数退避基数上限（秒）。"""

MAX_RATE_LIMIT_PER_MINUTE = 100000
"""每分钟调用侧限流上限。"""

MAX_HANDLER_KEY_LENGTH = 128
"""处理器键最大长度。"""

MAX_HANDLER_NAME_LENGTH = 128
"""处理器名称最大长度。"""

MAX_HANDLER_DESCRIPTION_LENGTH = 512
"""处理器说明最大长度。"""

MAX_FIELD_DESCRIPTION_LENGTH = 256
"""字段说明最大长度。"""

_HANDLER_KEY_RE = re.compile(HANDLER_KEY_PATTERN)
_FIELD_NAME_RE = re.compile(FIELD_NAME_PATTERN)
_PERMISSION_RE = re.compile(PERMISSION_PATTERN)


def _empty_field_list() -> ConcurrentStableFrozenList[ServiceTaskFieldSchema]:
    """构造空的字段契约列表默认值（dataclass 默认工厂类型推断）。

    Returns:
        ConcurrentStableFrozenList[ServiceTaskFieldSchema]: 空列表。
    """
    return ConcurrentStableFrozenList()


def _empty_name_set() -> ConcurrentStableFrozenSet[str]:
    """构造空的敏感字段集合默认值（dataclass 默认工厂类型推断）。

    Returns:
        ConcurrentStableFrozenSet[str]: 空集合。
    """
    return ConcurrentStableFrozenSet()


@dataclass(frozen=True)
class ServiceTaskFieldSchema(BaseValueObject):
    """服务任务处理器字段契约（入参 / 出参共用）。"""

    name: str
    """字段名（`^[A-Za-z_][A-Za-z0-9_.-]{0,63}$`）。"""

    type: str
    """值类型（`string` / `number` / `boolean` / `list` / `object` / `any`）。"""

    required: bool = False
    """是否必填（入参：映射必须提供；出参：返回对象必须包含）。"""

    description: str = ""
    """字段说明（≤256）。"""


@dataclass(frozen=True)
class ServiceTaskHandlerDescriptor(BaseValueObject):
    """服务任务处理器描述符（平台自持声明 / 注册通道的唯一元数据载体）。"""

    handler_key: str
    """处理器键（BPMN `bms:handlerKey` 引用值；1～128）。"""

    name: str
    """处理器名称（≤128）。"""

    description: str = ""
    """处理器说明（≤512）。"""

    implementation: str = IMPLEMENTATION_IN_PROCESS
    """实现方式（`in_process` / `capability`）。"""

    capability_name: str | None = None
    """关联能力名（`capability` 必填；`in_process` 可为空；须在能力使用声明中）。"""

    input_fields: ConcurrentStableFrozenList[ServiceTaskFieldSchema] = field(default_factory=_empty_field_list)
    """入参契约（按声明序）。"""

    output_fields: ConcurrentStableFrozenList[ServiceTaskFieldSchema] = field(default_factory=_empty_field_list)
    """出参契约（按声明序）。"""

    timeout_seconds: float = 5.0
    """单次尝试超时秒数（0.1～30）。"""

    error_policy: str = ERROR_POLICY_FAIL
    """错误策略（`fail` / `retry`）。"""

    max_retries: int = 0
    """最大重试次数（不含首次，0～5）。"""

    retry_backoff_seconds: float = 0.0
    """重试指数退避基数秒（0～10；第 n 次重试等待 base * 2**(n-1)）。"""

    rate_limit_per_minute: int = 0
    """capability 调用侧限流（每分钟次数；0 表示不限）。"""

    required_permission: str | None = None
    """所需权限码元数据（可空；不按操作人动态校验）。"""

    sensitive_input_fields: ConcurrentStableFrozenSet[str] = field(default_factory=_empty_name_set)
    """敏感入参字段名集合（日志脱敏声明；须为入参字段子集）。"""


def _fail(handler_key: str, message: str) -> CatalogError:
    """构造描述符校验异常。

    Args:
        handler_key: 处理器键（用于定位）。
        message: 违规说明。

    Returns:
        CatalogError: 配置异常（装配期拒启）。
    """
    return CatalogError(f"服务任务处理器描述符非法（{handler_key or '<empty>'}）：{message}")


def _is_finite_number(value: object) -> bool:
    """判断是否为有限整数 / 浮点数（排除布尔）。

    Args:
        value: 待判定值。

    Returns:
        bool: 有限数值返回 True。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _validate_fields(
    *,
    handler_key: str,
    label: str,
    fields: ConcurrentStableFrozenList[ServiceTaskFieldSchema],
) -> ConcurrentStableFrozenSet[str]:
    """校验单组字段契约并返回字段名集合。

    Args:
        handler_key: 处理器键（错误定位）。
        label: 字段组名称（入参 / 出参）。
        fields: 字段契约列表。

    Returns:
        ConcurrentStableFrozenSet[str]: 字段名集合。

    Raises:
        CatalogError: 字段契约非法（名称 / 类型 / 重复 / 描述超长）。
    """
    names: ConcurrentStableSet[str] = ConcurrentStableSet()
    for item in fields:
        if not isinstance(item, ServiceTaskFieldSchema):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise _fail(handler_key, f"{label}字段项类型非法")
        if _FIELD_NAME_RE.fullmatch(item.name) is None:
            raise _fail(handler_key, f"{label}字段名非法：{item.name!r}")
        if item.name in names:
            raise _fail(handler_key, f"{label}字段名重复：{item.name}")
        if item.type not in ALLOWED_VALUE_TYPES:
            raise _fail(handler_key, f"{label}字段 {item.name} 类型非法：{item.type!r}")
        if len(item.description) > MAX_FIELD_DESCRIPTION_LENGTH:
            raise _fail(handler_key, f"{label}字段 {item.name} 说明超过 {MAX_FIELD_DESCRIPTION_LENGTH} 字符")
        names.add(item.name)
    return ConcurrentStableFrozenSet(names)


def validate_handler_descriptor(
    descriptor: ServiceTaskHandlerDescriptor,
    *,
    allowed_capabilities: ConcurrentStableFrozenSet[str],
) -> None:
    """装配期校验处理器描述符（非法即抛 `CatalogError` 拒启）。

    Args:
        descriptor: 服务任务处理器描述符。
        allowed_capabilities: 允许的能力名集合（来自 workflow 消费使用声明中 `degrade=none` 的能力）。

    Raises:
        CatalogError: 描述符任一字段非法 / 能力名未声明 / 敏感字段不属于入参字段。
    """
    handler_key = descriptor.handler_key
    if _HANDLER_KEY_RE.fullmatch(handler_key) is None:
        raise _fail(handler_key, "处理器键须匹配字母开头的 1～128 位标识")
    if not descriptor.name.strip() or len(descriptor.name) > MAX_HANDLER_NAME_LENGTH:
        raise _fail(handler_key, f"名称须非空且不超过 {MAX_HANDLER_NAME_LENGTH} 字符")
    if len(descriptor.description) > MAX_HANDLER_DESCRIPTION_LENGTH:
        raise _fail(handler_key, f"说明不得超过 {MAX_HANDLER_DESCRIPTION_LENGTH} 字符")
    if descriptor.implementation not in IMPLEMENTATIONS:
        raise _fail(handler_key, f"实现方式非法：{descriptor.implementation!r}")
    capability_name = descriptor.capability_name
    if capability_name is not None and not capability_name.strip():
        raise _fail(handler_key, "能力名须为非空字符串或 null")
    if descriptor.implementation == IMPLEMENTATION_CAPABILITY and capability_name is None:
        raise _fail(handler_key, "capability 实现方式必须声明能力名")
    if capability_name is not None and capability_name not in allowed_capabilities:
        raise _fail(handler_key, f"能力名未在 workflow 消费使用声明（degrade=none）中：{capability_name}")
    input_names = _validate_fields(handler_key=handler_key, label="入参", fields=descriptor.input_fields)
    _validate_fields(handler_key=handler_key, label="出参", fields=descriptor.output_fields)
    for sensitive in descriptor.sensitive_input_fields:
        if sensitive not in input_names:
            raise _fail(handler_key, f"敏感入参字段未在入参契约声明：{sensitive!r}")
    if not _is_finite_number(descriptor.timeout_seconds):
        raise _fail(handler_key, "超时须为有限数值")
    timeout = float(descriptor.timeout_seconds)
    if timeout < MIN_TIMEOUT_SECONDS or timeout > MAX_TIMEOUT_SECONDS:
        raise _fail(handler_key, f"超时须在 [{MIN_TIMEOUT_SECONDS:g}, {MAX_TIMEOUT_SECONDS:g}] 秒内")
    if descriptor.error_policy not in ERROR_POLICIES:
        raise _fail(handler_key, f"错误策略非法：{descriptor.error_policy!r}")
    if descriptor.max_retries < 0 or descriptor.max_retries > MAX_MAX_RETRIES:
        raise _fail(handler_key, f"最大重试次数须在 [0, {MAX_MAX_RETRIES}] 内")
    if descriptor.error_policy == ERROR_POLICY_FAIL and descriptor.max_retries != 0:
        raise _fail(handler_key, "fail 错误策略下最大重试次数必须为 0")
    if not _is_finite_number(descriptor.retry_backoff_seconds):
        raise _fail(handler_key, "重试退避须为有限数值")
    backoff = float(descriptor.retry_backoff_seconds)
    if backoff < 0 or backoff > MAX_RETRY_BACKOFF_SECONDS:
        raise _fail(handler_key, f"重试退避须在 [0, {MAX_RETRY_BACKOFF_SECONDS:g}] 秒内")
    if descriptor.rate_limit_per_minute < 0 or descriptor.rate_limit_per_minute > MAX_RATE_LIMIT_PER_MINUTE:
        raise _fail(handler_key, f"每分钟限流须在 [0, {MAX_RATE_LIMIT_PER_MINUTE}] 内")
    permission = descriptor.required_permission
    if permission is not None and _PERMISSION_RE.fullmatch(permission) is None:
        raise _fail(handler_key, f"所需权限码形态非法：{permission!r}")
