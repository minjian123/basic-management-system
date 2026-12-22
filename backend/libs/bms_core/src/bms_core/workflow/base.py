"""工作流能力域：统一引擎适配契约（真实 SpiffWorkflow + BPMN 解析随工作流阶段回补）。

- `WORKFLOW_STATUS` / `NULL_INSTANCE_ID` / `NULL_TASK_ID`：实例状态清单与占位 id。
- `WorkflowAction`：审批动作枚举（`approve` / `reject` / `withdraw` / `transfer` / `comment` 五类）。
- `ProcessDefinition` / `ProcessInstance` / `WorkflowTask`：定义 / 实例 / 任务数据契约（frozen dataclass）。
- `BaseWorkflowEngine`：能力域中间层契约（`key = "workflow_engine"`）——异步 `deploy` / `start` / `complete_task`。
- `get_workflow_engine`：依赖注入提供者（应用级单例；公共依赖经 `app/api/deps.py` 统一导出）。

口径：真实实现用 SpiffWorkflow（同步引擎在异步栈中以线程池运行）；引擎本身不持久化，流程 / 实例 / 任务 /
审批记录由 BMS 自建表（`wf_process` / `wf_instance` / `wf_task` / `wf_record`）维护，归实现与上层；
待办站内信 / 邮件取 02-4-4 `BaseNotifier`、待办实时提醒 `approval.todo` 取 02-4-5 `BaseRealtimePublisher`。
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum
from typing import cast

from fastapi import Request

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import Settings
from bms_core.core.objects import BaseProcessContract, BaseValueObject
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION, NULL_PLUGIN_NAME, BasePluggable, resolve_plugin

__all__ = [
    "NULL_INSTANCE_ID",
    "NULL_TASK_ID",
    "WORKFLOW_STATUS",
    "WORKFLOW_STATUS_TRANSITIONS",
    "BaseWorkflowEngine",
    "ProcessDefinition",
    "ProcessInstance",
    "WorkflowAction",
    "WorkflowEventInstanceResultValue",
    "WorkflowEventTriggerResultValue",
    "WorkflowTask",
    "get_workflow_engine",
    "is_valid_workflow_transition",
]

WORKFLOW_STATUS: ConcurrentStableList[str] = ConcurrentStableList(("running", "finished", "rejected", "abnormal"))
"""实例状态清单（四态）：运行中 / 已完成 / 已驳回 / 异常。"""

WORKFLOW_STATUS_TRANSITIONS: ConcurrentStableFrozenDict[str, ConcurrentStableFrozenList[str]] = (
    ConcurrentStableFrozenDict(
        {
            "running": ConcurrentStableFrozenList(("finished", "rejected", "abnormal")),
            "finished": ConcurrentStableFrozenList(),
            "rejected": ConcurrentStableFrozenList(),
            "abnormal": ConcurrentStableFrozenList(("running", "finished", "rejected")),
        }
    )
)
"""实例状态合法迁移表（运行中可进入各终态；异常可恢复为运行中 / 完成或人工中止为已驳回；完成与已驳回为终态）。"""


def is_valid_workflow_transition(current: str, target: str) -> bool:
    """判定实例状态迁移是否合法。

    Args:
        current: 当前状态。
        target: 目标状态。

    Returns:
        bool: 合法迁移返回 True；未知状态或不允许迁移返回 False。
    """
    allowed = WORKFLOW_STATUS_TRANSITIONS.get(current)
    return allowed is not None and target in allowed


NULL_INSTANCE_ID = "null-instance-id"
"""占位实例 id（NullWorkflowEngine 固定返回）。"""

NULL_TASK_ID = "null-task-id"
"""占位任务 id。"""


class WorkflowAction(StrEnum):
    """审批动作。"""

    APPROVE = "approve"
    """同意。"""

    REJECT = "reject"
    """驳回。"""

    WITHDRAW = "withdraw"
    """撤回。"""

    TRANSFER = "transfer"
    """转办。"""

    COMMENT = "comment"
    """评论。"""


@dataclass(frozen=True)
class ProcessDefinition(BaseProcessContract):
    """流程定义（BPMN 2.0）。"""

    definition_key: str
    """流程标识（同一流程多版本共享；`definition_key` + `version` 唯一）。"""

    bpmn_xml: str
    """BPMN XML 定义内容。"""

    version: int = 1
    """版本号。"""


@dataclass(frozen=True)
class ProcessInstance(BaseProcessContract):
    """流程实例。"""

    process_id: str
    """实例 id。"""

    definition_key: str = ""
    """流程标识。"""

    business_type: str = ""
    """业务类型（如 `pur_purchase_apply`）。"""

    business_id: str = ""
    """业务单据 id。"""

    current_node: str = ""
    """当前节点。"""

    status: str = "running"
    """实例状态（四态：`running` / `finished` / `rejected` / `abnormal`，取值见 `WORKFLOW_STATUS`）。"""

    summary_payload: ConcurrentStableDict[str, object] | None = None
    """首次完整实例摘要载荷（幂等回放与 HTTP 首结果一致；缺省 None 由调用方回落读库）。"""


def _empty_event_instance_results() -> ConcurrentStableList[WorkflowEventInstanceResultValue]:
    """构造空的逐等待行触发结果列表（供 dataclass 默认工厂类型推断）。

    Returns:
        ConcurrentStableList[WorkflowEventInstanceResultValue]: 空结果列表。
    """
    return ConcurrentStableList()


@dataclass(frozen=True)
class WorkflowEventInstanceResultValue(BaseValueObject):
    """内部事件触发的逐等待行结果（消息 / 信号触发摘要条目）。"""

    wait_id: str
    """等待记录主键（`wf_event_wait.id` 字符串）。"""

    instance_id: str
    """所属流程实例主键字符串。"""

    node_id: str
    """等待 BPMN 节点标识。"""

    outcome: str
    """结果分类（`triggered` / `expired` / `canceled` / `skipped` / `failed`）。"""

    instance_status: str = ""
    """处理后的实例状态（未知为空串）。"""

    current_node_id: str = ""
    """处理后的当前节点标识（未知为空串）。"""


@dataclass(frozen=True)
class WorkflowEventTriggerResultValue(BaseValueObject):
    """内部事件触发结果（逐等待行摘要与计数汇总）。"""

    event_type: str
    """事件类型（`message` / `signal`）。"""

    event_name: str
    """事件名（BPMN 顶层消息 / 信号声明 name）。"""

    status: str
    """结果分类（`triggered` / `unmatched` / `expired` / `canceled` / `failed` / `skipped`）。"""

    matched: int = 0
    """命中的等待行总数（含后续判定过期 / 取消 / 跳过的行）。"""

    triggered: int = 0
    """条件更新为 `triggered` 并推进的等待行数。"""

    skipped: int = 0
    """锁内复判已被并发处理 / 无需推进的等待行数。"""

    expired: int = 0
    """条件置 `expired` 的等待行数。"""

    canceled: int = 0
    """锁内复判已为 `canceled` 的等待行数。"""

    failed: int = 0
    """引擎 / 快照 / 审批人解析失败导致实例置 `abnormal` 的等待行数。"""

    truncated: bool = False
    """候选数超过匹配上限时为 True（剩余等待行保留待下次触发）。"""

    instances: ConcurrentStableList[WorkflowEventInstanceResultValue] = field(
        default_factory=_empty_event_instance_results
    )
    """逐等待行结果（按等待行主键升序）。"""


@dataclass(frozen=True)
class WorkflowTask(BaseValueObject):
    """流程任务（待办）。"""

    task_id: str
    """任务 id。"""

    instance_id: str
    """所属实例 id。"""

    node_id: str
    """节点 id。"""

    assignee: str
    """处理人（用户 id）。"""

    status: str = "pending"
    """任务状态。"""


class BaseWorkflowEngine(BasePluggable, ABC):
    """工作流引擎适配契约：部署定义 / 启动实例 / 完成任务。"""

    key: str = "workflow_engine"
    plugin_key: str = "workflow_engine"
    plugin_name: str = NULL_PLUGIN_NAME
    contract_version: str = DEFAULT_CONTRACT_VERSION

    @abstractmethod
    async def deploy(self, definition: ProcessDefinition) -> None:
        """部署流程定义（真实实现落 `wf_process` 并发布 `wf.process.deployed`）。

        Args:
            definition: 流程定义。
        """

    @abstractmethod
    async def start(
        self,
        definition_key: str,
        *,
        business_type: str,
        business_id: str,
        variables: ConcurrentStableDict[str, object] | None = None,
        idempotency_key: str | None = None,
        initiator_id: int | None = None,
        initiator_name: str | None = None,
    ) -> ProcessInstance:
        """启动流程实例（按最新版本）。

        Args:
            definition_key: 流程标识。
            business_type: 业务类型。
            business_id: 业务单据 id。
            variables: 启动流程变量（可选）。
            idempotency_key: 启动幂等键（可选；缺省自动生成）。
            initiator_id: 发起人用户标识（可选；缺省取当前用户上下文）。
            initiator_name: 发起人展示名（可选）。

        Returns:
            ProcessInstance: 新实例。
        """

    @abstractmethod
    async def complete_task(
        self,
        task_id: str,
        *,
        action: WorkflowAction,
        variables: ConcurrentStableDict[str, object] | None = None,
        comment: str | None = None,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]] | None = None,
        reject_mode: str | None = None,
        target_node_id: str | None = None,
        operator_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """完成待办任务并推进 / 驳回 / 评论 / 撤回（03_03 扩展可选参数，旧调用兼容）。

        Args:
            task_id: 任务 id。
            action: 审批动作（同意 / 驳回 / 撤回 / 评论；转办走 `transfer_task`）。
            variables: 推进变量（可选）。
            comment: 审批意见 / 评论原文（可选；驳回与评论必填）。
            attachments: 审批附件对象列表（可选）。
            reject_mode: 驳回去向（`previous` / `node` / `terminate`，可选，缺省上一节点）。
            target_node_id: 驳回退回目标节点 ID（`reject_mode=node` 时必填）。
            operator_id: 操作人用户标识（可选；传入时校验任务归属）。
            idempotency_key: 写接口幂等键（可选；落 `wf_record` 并拦截重复）。

        Returns:
            ProcessInstance: 操作后的实例投影。
        """

    @abstractmethod
    async def withdraw_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]] | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """撤回流程实例（仅发起人且实例运行中；取消待办、节点跳过、实例置已驳回）。

        Args:
            instance_id: 实例 id。
            operator_id: 操作人用户标识（可选；传入时校验发起人）。
            comment: 撤回意见（可选）。
            attachments: 附件对象列表（可选）。
            idempotency_key: 写接口幂等键（可选；落 `wf_record` 并拦截重复）。

        Returns:
            ProcessInstance: 撤回后的实例投影。
        """

    @abstractmethod
    async def transfer_task(
        self,
        task_id: str,
        *,
        target_user_id: int,
        comment: str | None = None,
        operator_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """转办待办任务（旧任务取消、同节点新建目标任务并留痕）。

        Args:
            task_id: 任务 id。
            target_user_id: 目标审批人用户标识。
            comment: 转办意见（可选）。
            operator_id: 操作人用户标识（可选；缺省回落当前用户上下文）。
            idempotency_key: 写接口幂等键（可选；落转办记录并拦截重复）。

        Returns:
            ProcessInstance: 实例投影（不推进引擎）。
        """

    @abstractmethod
    async def abort_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """人工中止异常流程实例（仅异常态可中止；取消待办、跳过节点、置已驳回并保留诊断）。

        Args:
            instance_id: 实例 id。
            operator_id: 操作人用户标识（可选；传入时校验非空）。
            comment: 管理操作意见（可选；仅用于审计留痕）。
            idempotency_key: 写接口幂等键（可选）。

        Returns:
            ProcessInstance: 中止后的实例投影（`status="rejected"`）。
        """

    @abstractmethod
    async def resume_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """人工恢复异常流程实例（基于固定版本快照重放并对待办）。

        Args:
            instance_id: 实例 id。
            operator_id: 操作人用户标识（可选；传入时校验非空）。
            comment: 管理操作意见（可选；仅用于审计留痕）。
            idempotency_key: 写接口幂等键（可选）。

        Returns:
            ProcessInstance: 恢复后的实例投影（`status="running"` / `"finished"`）。
        """

    @abstractmethod
    async def trigger_event(
        self,
        event_type: str,
        event_name: str,
        *,
        correlation_key: str | None = None,
        business_type: str | None = None,
        business_id: str | None = None,
        payload: ConcurrentStableDict[str, object] | None = None,
        trigger_ref: str | None = None,
        idempotency_key: str | None = None,
    ) -> WorkflowEventTriggerResultValue:
        """内部事件触发（消息定向匹配 / 信号广播唤醒等待中的捕获事件）。

        Args:
            event_type: 事件类型（`message` / `signal`）。
            event_name: 事件名（BPMN 顶层消息 / 信号声明 name）。
            correlation_key: 关联键（消息自定义关联键 / 业务关联键；可空）。
            business_type: 业务类型（与 business_id 成对时按业务绑定匹配消息）。
            business_id: 业务单据标识（与 business_type 成对时按业务绑定匹配消息）。
            payload: 事件负载（JSON 对象；可空）。
            trigger_ref: 外部触发引用（可空；缺省取幂等键）。
            idempotency_key: 幂等键（可选；HTTP 入口必填）。

        Returns:
            WorkflowEventTriggerResultValue: 逐等待行结果与计数汇总（未匹配返回 `status="unmatched"`）。
        """


def get_workflow_engine(request: Request) -> BaseWorkflowEngine:
    """取应用级工作流引擎（依赖注入提供者）。

    Args:
        request: 请求对象。

    Returns:
        BaseWorkflowEngine: 应用装配的引擎实例。
    """
    settings = cast("Settings", request.app.state.settings)
    return cast(
        "BaseWorkflowEngine",
        resolve_plugin(
            "workflow_engine",
            settings.workflow_engine.provider,
            expected_version=BaseWorkflowEngine.contract_version,
        ),
    )
