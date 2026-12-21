"""工作流事件载荷与待办通知内容构造（纯值对象 / 纯函数，无 IO）。

- 七事件常量与字段口径见 05_01 详细设计 §5.1；
- 可选字段为空串 / None 时省略；
- 审批意见 `comment` 按码点截断 ≤512 并经 `mask_sensitive` 脱敏；
- 通知模板集中常量定义（固定中文，符合 `notification.requested`「生产方已渲染」契约）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.logging import mask_sensitive
from bms_core.core.objects import BaseValueObject
from bms_core.notification.request import NotificationRequest
from bms_core.notification.types import NOTIFICATION_TYPE_APPROVAL

__all__ = [
    "EVENT_COMMENT_MAX_CHARS",
    "INSTANCE_FINISHED_EVENT",
    "INSTANCE_REJECTED_EVENT",
    "INSTANCE_STARTED_EVENT",
    "INSTANCE_WITHDRAWN_EVENT",
    "NOTIFICATION_BIZ_TYPE",
    "NOTIFICATION_TITLE_PREFIX",
    "PROCESS_DEPLOYED_EVENT",
    "TASK_COMPLETED_EVENT",
    "TASK_CREATED_EVENT",
    "TASK_TIMEOUT_TITLE_PREFIX",
    "InstanceEventContext",
    "build_instance_finished_payload",
    "build_instance_rejected_payload",
    "build_instance_started_payload",
    "build_instance_withdrawn_payload",
    "build_process_deployed_payload",
    "build_task_completed_payload",
    "build_task_created_payload",
    "build_task_notification",
    "build_task_notification_content",
    "build_task_notification_title",
    "build_task_timeout_notification",
    "build_task_timeout_notification_content",
    "build_task_timeout_notification_title",
    "node_notify_enabled",
    "sanitize_event_comment",
]

PROCESS_DEPLOYED_EVENT = "wf.process.deployed"
"""流程定义发布事件类型（契约 1.0.0，字段不变）。"""

INSTANCE_STARTED_EVENT = "wf.instance.started"
"""流程实例启动事件类型（契约 1.1.0）。"""

TASK_CREATED_EVENT = "wf.task.created"
"""待办任务生成事件类型（契约 1.0.0，新增）。"""

TASK_COMPLETED_EVENT = "wf.task.completed"
"""审批任务完成事件类型（契约 1.1.0）。"""

INSTANCE_REJECTED_EVENT = "wf.instance.rejected"
"""流程被驳回事件类型（契约 1.1.0）。"""

INSTANCE_FINISHED_EVENT = "wf.instance.finished"
"""流程实例结束事件类型（契约 1.1.0）。"""

INSTANCE_WITHDRAWN_EVENT = "wf.instance.withdrawn"
"""流程实例撤回事件类型（契约 1.0.0，新增）。"""

EVENT_COMMENT_MAX_CHARS = 512
"""事件载荷 `comment` 截断上限（码点）。"""

NOTIFICATION_BIZ_TYPE = "wf_task"
"""待办通知业务类型（供通知中心跳转任务详情）。"""

NOTIFICATION_TITLE_PREFIX = "待办审批："
"""待办通知标题前缀（后接节点名称）。"""

TASK_TIMEOUT_TITLE_PREFIX = "待办超时提醒："
"""待办超时提醒标题前缀（后接节点名称）。"""


@dataclass(frozen=True)
class InstanceEventContext(BaseValueObject):
    """实例事件上下文（载荷公共字段来源）。"""

    instance_id: int
    """流程实例主键。"""

    definition_key: str
    """流程定义标识。"""

    definition_version: int
    """流程定义版本号（事件载荷 `version` 为字符串）。"""

    business_type: str
    """业务类型。"""

    business_id: str
    """业务单据标识。"""

    initiator_id: int | None = None
    """发起人用户主键（可空，仅启动事件可选写入）。"""


def sanitize_event_comment(comment: str | None) -> str | None:
    """事件载荷审批意见脱敏：码点截断 ≤512 后再经全局敏感规则脱敏。

    Args:
        comment: 审批意见原文（可空）。

    Returns:
        str | None: 脱敏截断后的文本；空串 / None 返回 None（载荷省略可选字段）。
    """
    if not comment:
        return None
    truncated = comment[:EVENT_COMMENT_MAX_CHARS]
    return cast("str", mask_sensitive(truncated))


def _put_optional(payload: ConcurrentStableDict[str, object], key: str, value: str | None) -> None:
    """写入非空可选字段（None / 空串省略）。

    Args:
        payload: 事件载荷。
        key: 字段名。
        value: 可选文本。
    """
    if value:
        payload.set(key, value)


def _put_context(payload: ConcurrentStableDict[str, object], context: InstanceEventContext) -> None:
    """写入事件公共上下文可选字段（definition_key / version / business_type / business_id）。

    Args:
        payload: 事件载荷。
        context: 实例事件上下文。
    """
    payload.set("definition_key", context.definition_key)
    payload.set("version", str(context.definition_version))
    payload.set("business_type", context.business_type)
    payload.set("business_id", context.business_id)


def build_process_deployed_payload(definition_key: str, definition_version: int) -> ConcurrentStableDict[str, object]:
    """构造 `wf.process.deployed` 载荷。

    Args:
        definition_key: 流程定义标识。
        definition_version: 版本号。

    Returns:
        ConcurrentStableDict[str, object]: 事件载荷。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    payload.set("definition_key", definition_key)
    payload.set("version", str(definition_version))
    return payload


def build_instance_started_payload(
    context: InstanceEventContext,
    *,
    node_id: str = "",
    node_name: str = "",
) -> ConcurrentStableDict[str, object]:
    """构造 `wf.instance.started` 载荷。

    Args:
        context: 实例事件上下文。
        node_id: 首个就绪人工任务节点标识（启动即完成 / 事件等待为空）。
        node_name: 首个就绪人工任务节点名称。

    Returns:
        ConcurrentStableDict[str, object]: 事件载荷。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    payload.set("instance_id", str(context.instance_id))
    payload.set("business_type", context.business_type)
    payload.set("business_id", context.business_id)
    payload.set("definition_key", context.definition_key)
    payload.set("version", str(context.definition_version))
    if context.initiator_id is not None:
        payload.set("initiator", str(context.initiator_id))
    _put_optional(payload, "node_id", node_id)
    _put_optional(payload, "node_name", node_name[:128])
    return payload


def build_task_created_payload(
    context: InstanceEventContext,
    *,
    task_id: int,
    node_id: str,
    node_name: str,
    approver_id: int,
) -> ConcurrentStableDict[str, object]:
    """构造 `wf.task.created` 载荷。

    Args:
        context: 实例事件上下文。
        task_id: 新建任务主键。
        node_id: BPMN 节点标识。
        node_name: 节点名称。
        approver_id: 审批人用户主键。

    Returns:
        ConcurrentStableDict[str, object]: 事件载荷。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    payload.set("instance_id", str(context.instance_id))
    payload.set("task_id", str(task_id))
    payload.set("node_id", node_id)
    payload.set("approver", str(approver_id))
    _put_context(payload, context)
    _put_optional(payload, "node_name", node_name[:128])
    return payload


def build_task_completed_payload(
    context: InstanceEventContext,
    *,
    task_id: int,
    node_id: str,
    node_name: str,
    approver_id: int,
    action: str,
    comment: str | None,
) -> ConcurrentStableDict[str, object]:
    """构造 `wf.task.completed` 载荷。

    Args:
        context: 实例事件上下文。
        task_id: 任务主键。
        node_id: BPMN 节点标识。
        node_name: 节点名称。
        approver_id: 审批人用户主键。
        action: 动作（`approve` / `reject`）。
        comment: 审批意见（脱敏截断后写入，可空）。

    Returns:
        ConcurrentStableDict[str, object]: 事件载荷。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    payload.set("task_id", str(task_id))
    payload.set("instance_id", str(context.instance_id))
    payload.set("approver", str(approver_id))
    payload.set("action", action)
    _put_optional(payload, "node_id", node_id)
    _put_optional(payload, "node_name", node_name[:128])
    _put_context(payload, context)
    _put_optional(payload, "comment", sanitize_event_comment(comment))
    return payload


def build_instance_rejected_payload(
    context: InstanceEventContext,
    *,
    task_id: int,
    node_id: str,
    comment: str | None,
    approver_id: int,
) -> ConcurrentStableDict[str, object]:
    """构造 `wf.instance.rejected` 载荷。

    Args:
        context: 实例事件上下文。
        task_id: 驳回动作任务主键。
        node_id: 被驳回节点标识。
        comment: 驳回意见原文（脱敏截断后写入）。
        approver_id: 驳回审批人用户主键。

    Returns:
        ConcurrentStableDict[str, object]: 事件载荷。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    payload.set("instance_id", str(context.instance_id))
    payload.set("node_id", node_id)
    _put_optional(payload, "comment", sanitize_event_comment(comment))
    payload.set("task_id", str(task_id))
    _put_context(payload, context)
    payload.set("action", "reject")
    payload.set("approver", str(approver_id))
    return payload


def build_instance_finished_payload(context: InstanceEventContext, *, result: str) -> ConcurrentStableDict[str, object]:
    """构造 `wf.instance.finished` 载荷。

    Args:
        context: 实例事件上下文。
        result: 结束结果（`finished`）。

    Returns:
        ConcurrentStableDict[str, object]: 事件载荷。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    payload.set("instance_id", str(context.instance_id))
    payload.set("result", result)
    _put_context(payload, context)
    return payload


def build_instance_withdrawn_payload(
    context: InstanceEventContext,
    *,
    operator_id: int,
    node_id: str,
    node_name: str,
    comment: str | None,
) -> ConcurrentStableDict[str, object]:
    """构造 `wf.instance.withdrawn` 载荷。

    Args:
        context: 实例事件上下文。
        operator_id: 撤回操作人用户主键。
        node_id: 撤回前当前 / 任务节点标识（可空）。
        node_name: 节点名称（可空）。
        comment: 撤回意见（脱敏截断后写入，可空）。

    Returns:
        ConcurrentStableDict[str, object]: 事件载荷。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    payload.set("instance_id", str(context.instance_id))
    payload.set("operator", str(operator_id))
    _put_context(payload, context)
    _put_optional(payload, "node_id", node_id)
    _put_optional(payload, "node_name", node_name[:128])
    _put_optional(payload, "comment", sanitize_event_comment(comment))
    return payload


def build_task_notification_title(node_name: str) -> str:
    """待办通知标题：`待办审批：{节点名称}`。

    Args:
        node_name: 节点名称。

    Returns:
        str: 标题（≤256 码点）。
    """
    return f"{NOTIFICATION_TITLE_PREFIX}{node_name[:128]}"


def build_task_notification_content(context: InstanceEventContext, *, node_name: str) -> str:
    """待办通知正文（固定中文模板）。

    Args:
        context: 实例事件上下文。
        node_name: 节点名称。

    Returns:
        str: 正文。
    """
    return (
        f"流程 {context.definition_key} 的业务单据 {context.business_type}/{context.business_id} "
        f"到达审批节点「{node_name[:128]}」，请及时处理。"
    )


def build_task_notification(
    context: InstanceEventContext,
    *,
    task_id: int,
    node_name: str,
    assignee_id: int,
) -> NotificationRequest:
    """构造待办通知请求（`notification.requested` 1.1.0 生产侧载体）。

    Args:
        context: 实例事件上下文。
        task_id: 待办任务主键（`biz_id`）。
        node_name: 节点名称。
        assignee_id: 收件审批人用户主键。

    Returns:
        NotificationRequest: 通知请求。
    """
    return NotificationRequest(
        user_id=assignee_id,
        title=build_task_notification_title(node_name),
        type=NOTIFICATION_TYPE_APPROVAL,
        content=build_task_notification_content(context, node_name=node_name),
        biz_type=NOTIFICATION_BIZ_TYPE,
        biz_id=str(task_id),
    )


def build_task_timeout_notification_title(node_name: str) -> str:
    """待办超时提醒标题：`待办超时提醒：{节点名称}`。

    Args:
        node_name: 节点名称。

    Returns:
        str: 标题（≤256 码点）。
    """
    return f"{TASK_TIMEOUT_TITLE_PREFIX}{node_name[:128]}"


def build_task_timeout_notification_content(
    context: InstanceEventContext,
    *,
    node_name: str,
    deadline: datetime,
) -> str:
    """待办超时提醒正文（固定中文模板，截止时间按 UTC 展示）。

    Args:
        context: 实例事件上下文。
        node_name: 节点名称。
        deadline: 截止时间（UTC naive）。

    Returns:
        str: 正文。
    """
    deadline_text = deadline.strftime("%Y-%m-%d %H:%M")
    return (
        f"流程 {context.definition_key} 的业务单据 {context.business_type}/{context.business_id} "
        f"在审批节点「{node_name[:128]}」的待办已超过截止时间 {deadline_text} UTC，请尽快处理。"
    )


def build_task_timeout_notification(
    context: InstanceEventContext,
    *,
    task_id: int,
    node_name: str,
    assignee_id: int,
    deadline: datetime,
) -> NotificationRequest:
    """构造待办超时提醒请求（复用 `notification.requested` 载体与审批类型）。

    Args:
        context: 实例事件上下文。
        task_id: 待办任务主键（`biz_id`）。
        node_name: 节点名称。
        assignee_id: 收件审批人用户主键。
        deadline: 截止时间（UTC naive）。

    Returns:
        NotificationRequest: 通知请求。
    """
    return NotificationRequest(
        user_id=assignee_id,
        title=build_task_timeout_notification_title(node_name),
        type=NOTIFICATION_TYPE_APPROVAL,
        content=build_task_timeout_notification_content(context, node_name=node_name, deadline=deadline),
        biz_type=NOTIFICATION_BIZ_TYPE,
        biz_id=str(task_id),
    )


def node_notify_enabled(raw_snapshot: object, node_id: str) -> bool:
    """读取运行态快照某节点的待办通知开关（缺快照 / 缺配置 / 非布尔均缺省开启）。

    Args:
        raw_snapshot: 运行态快照原文（JSON 映射）。
        node_id: BPMN 节点标识。

    Returns:
        bool: 开启通知 True；显式关闭 False。
    """
    if not isinstance(raw_snapshot, Mapping):
        return True
    snapshot = cast("Mapping[str, object]", raw_snapshot)
    raw_configs = snapshot.get("node_configs")
    if not isinstance(raw_configs, Mapping):
        return True
    configs = cast("Mapping[str, object]", raw_configs)
    raw_config = configs.get(node_id)
    if not isinstance(raw_config, Mapping):
        return True
    config = cast("Mapping[str, object]", raw_config)
    value = config.get("notify", True)
    return value if isinstance(value, bool) else True
