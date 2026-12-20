"""审批任务接口契约模型（03_02 / 03_03）：转办请求、任务审批请求与动作常量。

- 复用 03_01 `ProcessInstanceSummary` 作为动作响应；
- 审批动作统一入口 `POST /tasks/{task_id}/approve`：`action=approve/reject/comment`，
  驳回用 `reject_mode` + `target_node_id` 表达三种去向；转办仍走独立请求 `TaskTransferRequest`。
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.schemas.base import CONTRACT_COLLECTION, BaseSchema, SnowflakeIdStr
from bms_workflow.domains.workflow.schemas.record import (
    ATTACHMENT_MAX_COUNT,
    ApprovalAttachment,
)

__all__ = [
    "APPROVE_ACTION_APPROVE",
    "APPROVE_ACTION_COMMENT",
    "APPROVE_ACTION_PATTERN",
    "APPROVE_ACTION_REJECT",
    "COMMENT_MAX_LENGTH",
    "REJECT_MODE_NODE",
    "REJECT_MODE_PATTERN",
    "REJECT_MODE_PREVIOUS",
    "REJECT_MODE_TERMINATE",
    "TaskApproveRequest",
    "TaskTransferRequest",
]

COMMENT_MAX_LENGTH = 4000
"""意见 / 评论长度上限（Unicode 码点；与前端 `countCodePoints` 及 Python `len()` 同口径）。"""

APPROVE_ACTION_APPROVE = "approve"
"""任务审批入口动作：同意。"""

APPROVE_ACTION_REJECT = "reject"
"""任务审批入口动作：驳回。"""

APPROVE_ACTION_COMMENT = "comment"
"""任务审批入口动作：评论。"""

APPROVE_ACTION_PATTERN = r"^(approve|reject|comment)$"
"""任务审批入口动作闭集（转办走独立端点、撤回走实例端点）。"""

REJECT_MODE_PREVIOUS = "previous"
"""驳回去向：退回上一节点（缺省；无上一节点按终止处置）。"""

REJECT_MODE_NODE = "node"
"""驳回去向：退回指定先前节点（`target_node_id` 必填）。"""

REJECT_MODE_TERMINATE = "terminate"
"""驳回去向：终止实例。"""

REJECT_MODE_PATTERN = r"^(previous|node|terminate)$"
"""驳回去向闭集。"""


class TaskApproveRequest(BaseSchema):
    """任务审批动作请求（同意 / 驳回 / 评论；归属与状态校验在服务层）。"""

    action: str = Field(
        pattern=APPROVE_ACTION_PATTERN,
        description="动作（approve 同意 / reject 驳回 / comment 评论）",
    )
    comment: str | None = Field(
        default=None,
        max_length=COMMENT_MAX_LENGTH,
        description="审批意见 / 评论原文（驳回与评论必填非空；不翻译、不改写、不裁剪）",
    )
    reject_mode: str | None = Field(
        default=None,
        pattern=REJECT_MODE_PATTERN,
        description="驳回去向（previous 上一节点 / node 指定节点 / terminate 终止实例；仅 action=reject 可用）",
    )
    target_node_id: str | None = Field(
        default=None,
        max_length=64,
        description="驳回退回目标节点 ID（仅 reject_mode=node 必填）",
    )
    attachments: Annotated[ConcurrentStableList[ApprovalAttachment] | None, CONTRACT_COLLECTION] = Field(
        default=None,
        max_length=ATTACHMENT_MAX_COUNT,
        description=f"审批附件对象数组（可选，最多 {ATTACHMENT_MAX_COUNT} 个）",
    )
    variables: Annotated[ConcurrentStableDict[str, object] | None, CONTRACT_COLLECTION] = Field(
        default=None,
        description="动作携带流程变量（可选 JSON 对象；同意 / 驳回转入引擎，评论只落记录）",
    )


class TaskTransferRequest(BaseSchema):
    """转办待办请求（当前登录用户须为原任务审批人）。"""

    target_user_id: SnowflakeIdStr = Field(description="目标审批人用户标识（正整数雪花 ID 字符串）")
    comment: str | None = Field(
        default=None,
        max_length=COMMENT_MAX_LENGTH,
        description="转办意见（可选，不翻译用户输入）",
    )
