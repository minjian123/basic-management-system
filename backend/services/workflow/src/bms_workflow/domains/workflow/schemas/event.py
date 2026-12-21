"""内部事件触发接口契约模型（03_05）。

请求 `EventTriggerRequest`（事件类型 / 名称 / 关联键 / 业务绑定 / 负载 / 触发引用）与
逐等待行触发结果 `WorkflowEventInstanceResult` / `WorkflowEventTriggerResult`；
雪花 ID 经 `SnowflakeIdStr` 内部 `int`、JSON 输出字符串。
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.schemas.base import CONTRACT_COLLECTION, BaseSchema, SnowflakeIdStr

__all__ = [
    "EventTriggerRequest",
    "WorkflowEventInstanceResult",
    "WorkflowEventTriggerResult",
]


def _empty_event_result_items() -> ConcurrentStableList[WorkflowEventInstanceResult]:
    """构造空逐等待行结果列表（Pydantic 默认工厂类型推断）。

    Returns:
        ConcurrentStableList[WorkflowEventInstanceResult]: 空结果列表。
    """
    return ConcurrentStableList()


class EventTriggerRequest(BaseSchema):
    """内部事件触发请求（消息定向 / 信号广播）。"""

    event_type: str = Field(
        pattern="^(message|signal)$",
        description="事件类型（message 定向消息 / signal 广播信号）",
    )
    event_name: str = Field(min_length=1, max_length=128, description="事件名（BPMN 顶层消息 / 信号声明 name）")
    correlation_key: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="消息关联键（自定义 / 业务关联键；消息时与业务绑定至少提供其一）",
    )
    business_type: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="业务类型（与 business_id 成对时按实例业务绑定匹配消息）",
    )
    business_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="业务单据标识（与 business_type 成对时按实例业务绑定匹配消息）",
    )
    payload: Annotated[ConcurrentStableDict[str, object] | None, CONTRACT_COLLECTION] = Field(
        default=None,
        description="事件负载（可选 JSON 对象；合并到捕获任务数据）",
    )
    trigger_ref: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="外部触发引用（可选；落等待行 trigger_ref，缺省取幂等键）",
    )


class WorkflowEventInstanceResult(BaseSchema):
    """单条等待行的触发结果。"""

    wait_id: SnowflakeIdStr = Field(description="等待记录主键（雪花 ID，字符串输出）")
    instance_id: SnowflakeIdStr = Field(description="流程实例主键（雪花 ID，字符串输出）")
    node_id: str = Field(default="", description="等待 BPMN 节点标识")
    outcome: str = Field(description="结果分类（triggered / expired / canceled / skipped / failed）")
    instance_status: str = Field(default="", description="处理后的实例状态（未知为空串）")
    current_node_id: str = Field(default="", description="处理后的当前节点标识（未知为空串）")


class WorkflowEventTriggerResult(BaseSchema):
    """内部事件触发结果摘要（逐等待行结果 + 计数汇总）。"""

    event_type: str = Field(description="事件类型（message / signal）")
    event_name: str = Field(description="事件名")
    status: str = Field(description="结果分类（triggered / unmatched / expired / canceled / failed / skipped）")
    matched: int = Field(default=0, ge=0, description="命中的等待行总数（受上限保护）")
    triggered: int = Field(default=0, ge=0, description="条件置 triggered 并推进的等待行数")
    skipped: int = Field(default=0, ge=0, description="锁内复判跳过 / 无需推进的等待行数")
    expired: int = Field(default=0, ge=0, description="条件置 expired 的等待行数")
    canceled: int = Field(default=0, ge=0, description="已取消的等待行数")
    failed: int = Field(default=0, ge=0, description="推进失败置实例 abnormal 的等待行数")
    truncated: bool = Field(default=False, description="候选数超过匹配上限（剩余等待行保留待下次触发）")
    instances: Annotated[ConcurrentStableList[WorkflowEventInstanceResult], CONTRACT_COLLECTION] = Field(
        default_factory=_empty_event_result_items,
        description="逐等待行结果（按等待行主键升序）",
    )
