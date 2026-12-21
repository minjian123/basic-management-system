"""服务任务处理器清单接口契约模型（03_06）。

- `ServiceTaskFieldItem`：入参 / 出参字段契约项；
- `ServiceTaskHandlerItem`：处理器完整描述符（名称 / 实现方式 / 能力名 / 契约 / 策略 / 权限元数据 / 敏感字段）；
- `ServiceTaskHandlerListResult`：清单响应 `{handlers, total}`（非分页全量，按处理器键升序）。
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.base import CONTRACT_COLLECTION, BaseSchema

__all__ = [
    "ServiceTaskFieldItem",
    "ServiceTaskHandlerItem",
    "ServiceTaskHandlerListResult",
]


def _empty_fields() -> ConcurrentStableList[ServiceTaskFieldItem]:
    """构造空字段契约列表（Pydantic 默认工厂类型推断）。

    Returns:
        ConcurrentStableList[ServiceTaskFieldItem]: 空列表。
    """
    return ConcurrentStableList()


def _empty_handlers() -> ConcurrentStableList[ServiceTaskHandlerItem]:
    """构造空处理器列表（Pydantic 默认工厂类型推断）。

    Returns:
        ConcurrentStableList[ServiceTaskHandlerItem]: 空列表。
    """
    return ConcurrentStableList()


def _empty_names() -> ConcurrentStableList[str]:
    """构造空字段名列表（Pydantic 默认工厂类型推断）。

    Returns:
        ConcurrentStableList[str]: 空列表。
    """
    return ConcurrentStableList()


class ServiceTaskFieldItem(BaseSchema):
    """服务任务处理器字段契约项。"""

    name: str = Field(max_length=64, description="字段名（字母 / 下划线开头，1～64）")
    type: str = Field(description="值类型（string / number / boolean / list / object / any）")
    required: bool = Field(default=False, description="是否必填")
    description: str = Field(default="", max_length=256, description="字段说明")


class ServiceTaskHandlerItem(BaseSchema):
    """服务任务处理器描述符项（清单接口响应行）。"""

    handler_key: str = Field(max_length=128, description="处理器键（BPMN bms:handlerKey 引用值）")
    name: str = Field(max_length=128, description="处理器名称")
    description: str = Field(default="", max_length=512, description="处理器说明")
    implementation: str = Field(description="实现方式（in_process 进程内 / capability 服务间能力契约调用）")
    capability_name: str | None = Field(default=None, max_length=128, description="关联能力名（可空）")
    input_fields: Annotated[ConcurrentStableList[ServiceTaskFieldItem], CONTRACT_COLLECTION] = Field(
        default_factory=_empty_fields,
        description="入参契约字段列表",
    )
    output_fields: Annotated[ConcurrentStableList[ServiceTaskFieldItem], CONTRACT_COLLECTION] = Field(
        default_factory=_empty_fields,
        description="出参契约字段列表",
    )
    timeout_seconds: float = Field(description="单次尝试超时秒数（0.1～30）")
    error_policy: str = Field(description="错误策略（fail 首次失败终止 / retry 按策略重试）")
    max_retries: int = Field(description="最大重试次数（不含首次，0～5）")
    retry_backoff_seconds: float = Field(description="重试指数退避基数秒（0～10）")
    rate_limit_per_minute: int = Field(description="capability 调用每分钟限流（0 表示不限）")
    required_permission: str | None = Field(default=None, max_length=64, description="所需权限码元数据（可空）")
    sensitive_input_fields: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=_empty_names,
        description="敏感入参字段名列表（日志脱敏声明）",
    )


class ServiceTaskHandlerListResult(BaseSchema):
    """服务任务处理器清单响应（非分页全量，按处理器键升序）。"""

    handlers: Annotated[ConcurrentStableList[ServiceTaskHandlerItem], CONTRACT_COLLECTION] = Field(
        default_factory=_empty_handlers,
        description="处理器描述符列表",
    )
    total: int = Field(default=0, ge=0, description="处理器总数")
