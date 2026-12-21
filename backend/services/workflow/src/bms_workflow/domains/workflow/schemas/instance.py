"""流程实例接口契约模型（03_01 / 03_03）：启动请求、摘要、详情、节点序列与撤回请求。

字段口径见 03_01 详细设计 §5 与 03_03 详细设计 §5.3；雪花 ID 经 `SnowflakeIdStr` 内部 `int`、JSON 输出字符串。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.schemas.base import CONTRACT_COLLECTION, BaseSchema, SnowflakeIdStr
from bms_workflow.domains.workflow.schemas.process import PROCESS_DEFINITION_KEY_PATTERN
from bms_workflow.domains.workflow.schemas.record import ATTACHMENT_MAX_COUNT, ApprovalAttachment
from bms_workflow.domains.workflow.schemas.task import COMMENT_MAX_LENGTH

__all__ = [
    "InstanceAssignee",
    "InstanceNodeItem",
    "ProcessInstanceDetail",
    "ProcessInstanceInternalStartRequest",
    "ProcessInstanceManageRequest",
    "ProcessInstanceStartRequest",
    "ProcessInstanceSummary",
    "ProcessInstanceWithdrawRequest",
]


class ProcessInstanceStartRequest(BaseSchema):
    """流程实例启动请求（管理端；发起人取当前登录用户）。"""

    definition_key: str = Field(
        pattern=PROCESS_DEFINITION_KEY_PATTERN,
        max_length=64,
        description="流程标识（按最新已发布版本启动；snake_case，1~64）",
    )
    business_type: str = Field(min_length=1, max_length=64, description="业务类型")
    business_id: str = Field(min_length=1, max_length=64, description="业务单据标识（字符串）")
    variables: Annotated[ConcurrentStableDict[str, object] | None, CONTRACT_COLLECTION] = Field(
        default=None,
        description="启动流程变量（可选 JSON 对象；按定义 bms:variables schema 校验）",
    )
    initiator_name: str | None = Field(
        default=None,
        max_length=128,
        description="发起人展示名（可选；缺省空串）",
    )


class ProcessInstanceInternalStartRequest(ProcessInstanceStartRequest):
    """内部服务身份启动请求（发起人由请求体提供）。"""

    initiator_id: SnowflakeIdStr = Field(description="发起人用户标识（必填，正整数雪花 ID 字符串）")


class ProcessInstanceSummary(BaseSchema):
    """流程实例摘要（启动响应 / 详情公共字段）。"""

    id: SnowflakeIdStr = Field(description="实例主键（雪花 ID，字符串输出）")
    definition_key: str = Field(description="流程标识")
    definition_version: int = Field(ge=1, description="固定引用的流程版本号")
    business_type: str = Field(description="业务类型")
    business_id: str = Field(description="业务单据标识")
    initiator_id: SnowflakeIdStr = Field(description="发起人用户标识")
    initiator_name: str = Field(default="", description="发起人展示名")
    status: str = Field(description="实例状态（running / finished / rejected / abnormal）")
    current_node_id: str = Field(default="", description="当前节点标识")
    current_node_name: str = Field(default="", description="当前节点名称")
    started_at: datetime = Field(description="启动时间（UTC）")
    ended_at: datetime | None = Field(default=None, description="终态时间（UTC）")


class InstanceAssignee(BaseSchema):
    """节点审批人（标识 + 名称快照）。"""

    user_id: SnowflakeIdStr = Field(description="审批人用户标识（雪花 ID 字符串）")
    name: str = Field(default="", description="审批人展示名")


class InstanceNodeItem(BaseSchema):
    """结构化节点序列条目（仅人工审批节点，按流程推进顺序展示）。"""

    node_id: str = Field(description="BPMN 节点标识（同一节点多次进入合并为一条）")
    name: str = Field(default="", description="节点名称")
    node_type: str = Field(default="userTask", description="节点类型（userTask / manualTask）")
    status: str = Field(description="节点状态（done / active / pending / rejected / skipped）")
    assignees: Annotated[ConcurrentStableList[InstanceAssignee], CONTRACT_COLLECTION] = Field(
        description="审批人清单（未进入节点为空列表）"
    )
    signed: bool = Field(default=False, description="是否会签节点")
    signed_done: int = Field(default=0, ge=0, description="已签人数（会签聚合）")
    signed_total: int = Field(default=0, ge=0, description="应签人数（会签聚合）")
    time: datetime | None = Field(default=None, description="处理时间 / 进入时间（UTC；未进入为空）")
    deadline: datetime | None = Field(
        default=None, description="节点待办截止时间（UTC；取该节点最新进入任务中最早的非空截止时间，空表示未启用）"
    )
    rejected_target: str | None = Field(default=None, description="被驳回节点指向的退回目标节点 ID")


class ProcessInstanceWithdrawRequest(BaseSchema):
    """实例撤回请求（仅发起人且实例运行中可撤回；不推进引擎、不接收变量）。"""

    comment: str | None = Field(
        default=None,
        max_length=COMMENT_MAX_LENGTH,
        description="撤回意见（可选；不翻译用户输入）",
    )
    attachments: Annotated[ConcurrentStableList[ApprovalAttachment] | None, CONTRACT_COLLECTION] = Field(
        default=None,
        max_length=ATTACHMENT_MAX_COUNT,
        description=f"附件对象数组（可选，最多 {ATTACHMENT_MAX_COUNT} 个）",
    )


class ProcessInstanceManageRequest(BaseSchema):
    """异常实例人工中止 / 恢复请求（可选意见仅入操作日志参数，不写审批记录）。"""

    comment: str | None = Field(
        default=None,
        max_length=COMMENT_MAX_LENGTH,
        description="管理操作意见（可选；不翻译、不裁剪，仅用于操作审计留痕）",
    )


class ProcessInstanceDetail(ProcessInstanceSummary):
    """流程实例详情（固定版本定义 XML、异常原因、人工节点序列与当前用户可操作标记）。"""

    bpmn_xml: str = Field(description="固定版本 BPMN 2.0 定义 XML（含 DI 布局信息）")
    abnormal_reason: str | None = Field(default=None, description="异常原因（status=abnormal 时记录）")
    nodes: Annotated[ConcurrentStableList[InstanceNodeItem], CONTRACT_COLLECTION] = Field(
        description="人工审批节点序列（含未走节点与驳回目标）"
    )
    withdrawable: bool = Field(default=False, description="当前登录用户可撤回（发起人且实例运行中）")
    approvable: bool = Field(default=False, description="当前登录用户可审批（存在该实例待办且实例运行中）")
