"""审批记录与附件接口契约模型（03_03）：`ApprovalAttachment` 与 `WorkflowRecordItem`。

字段口径见 03_03 详细设计 §5.2 / §5.3；雪花 ID 经 `SnowflakeIdStr` 内部 `int`、JSON 输出字符串。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.base import CONTRACT_COLLECTION, BaseSchema, SnowflakeIdStr

__all__ = [
    "ATTACHMENT_FILE_ID_MAX_LENGTH",
    "ATTACHMENT_MAX_COUNT",
    "ATTACHMENT_NAME_MAX_LENGTH",
    "ATTACHMENT_URL_MAX_LENGTH",
    "ApprovalAttachment",
    "WorkflowRecordItem",
]

ATTACHMENT_FILE_ID_MAX_LENGTH = 128
"""附件文件标识长度上限。"""

ATTACHMENT_NAME_MAX_LENGTH = 255
"""附件展示名长度上限。"""

ATTACHMENT_URL_MAX_LENGTH = 512
"""附件预览地址长度上限。"""

ATTACHMENT_MAX_COUNT = 20
"""单条审批记录附件数量上限。"""


class ApprovalAttachment(BaseSchema):
    """审批附件对象（文件标识与展示信息，不存文件内容）。"""

    file_id: str = Field(
        min_length=1,
        max_length=ATTACHMENT_FILE_ID_MAX_LENGTH,
        description="文件标识（文件服务返回）",
    )
    name: str = Field(min_length=1, max_length=ATTACHMENT_NAME_MAX_LENGTH, description="附件文件名（展示）")
    url: str | None = Field(default=None, max_length=ATTACHMENT_URL_MAX_LENGTH, description="预览地址（可选）")
    size: int | None = Field(default=None, ge=0, description="文件大小（字节，可选）")


class WorkflowRecordItem(BaseSchema):
    """审批记录条目（实例全链路轨迹，`action` 覆盖五类动作）。"""

    id: SnowflakeIdStr = Field(description="记录主键（雪花 ID，字符串输出）")
    instance_id: SnowflakeIdStr = Field(description="所属流程实例")
    task_id: SnowflakeIdStr | None = Field(default=None, description="关联审批任务（实例级动作为空）")
    node_instance_id: SnowflakeIdStr | None = Field(default=None, description="关联节点实例（实例级动作为空）")
    node_id: str = Field(default="", description="BPMN 节点标识（可空，归一为空串）")
    node_name: str = Field(default="", description="节点名称（快照）")
    assignee_id: SnowflakeIdStr = Field(description="动作执行人用户 ID")
    assignee_name: str = Field(default="", description="动作执行人展示名（快照）")
    action: str = Field(description="动作（approve / reject / withdraw / transfer / comment）")
    comment: str | None = Field(default=None, description="审批意见 / 评论原文（不翻译、不裁剪）")
    attachments: Annotated[ConcurrentStableList[ApprovalAttachment], CONTRACT_COLLECTION] = Field(
        description="审批附件对象数组（缺省空列表）"
    )
    target_node_id: str | None = Field(default=None, description="驳回退回目标节点 ID（终止驳回为空）")
    transfer_to_id: SnowflakeIdStr | None = Field(default=None, description="转办目标审批人用户 ID")
    transfer_to_name: str | None = Field(default=None, description="转办目标审批人展示名")
    target_task_id: SnowflakeIdStr | None = Field(default=None, description="转办新建目标任务 ID")
    created_at: datetime = Field(description="记录创建时间（UTC）")
