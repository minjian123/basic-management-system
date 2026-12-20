"""审批任务接口契约模型（03_02）：转办请求。

复用 03_01 `ProcessInstanceSummary` 作为转办响应；本模块只新增转办请求模型。
"""

from __future__ import annotations

from pydantic import Field

from bms_core.schemas.base import BaseSchema, SnowflakeIdStr

__all__ = ["TaskTransferRequest"]


class TaskTransferRequest(BaseSchema):
    """转办待办请求（当前登录用户须为原任务审批人）。"""

    target_user_id: SnowflakeIdStr = Field(description="目标审批人用户标识（正整数雪花 ID 字符串）")
    comment: str | None = Field(default=None, max_length=4000, description="转办意见（可选，不翻译用户输入）")
