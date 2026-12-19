"""流程定义管理接口契约：请求 / 响应模型与状态常量。

字段口径见 02_01 详细设计 §5；雪花 ID 经 `SnowflakeIdStr` 内部 `int`、JSON 输出字符串。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.base import BaseSchema, SnowflakeIdStr

__all__ = [
    "PROCESS_DEFINITION_KEY_PATTERN",
    "PROCESS_STATUSES",
    "PROCESS_STATUS_DRAFT",
    "PROCESS_STATUS_OFFLINE",
    "PROCESS_STATUS_PUBLISHED",
    "ProcessDefinitionDetail",
    "ProcessDefinitionListItem",
    "ProcessDefinitionSaveRequest",
]

PROCESS_DEFINITION_KEY_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
"""流程标识形态（登记型标识 snake_case，长度 1~64）。"""

PROCESS_STATUS_DRAFT = "draft"
"""流程定义状态：草稿。"""

PROCESS_STATUS_PUBLISHED = "published"
"""流程定义状态：已发布。"""

PROCESS_STATUS_OFFLINE = "offline"
"""流程定义状态：已下架。"""

PROCESS_STATUSES: ConcurrentStableList[str] = ConcurrentStableList(
    (PROCESS_STATUS_DRAFT, PROCESS_STATUS_PUBLISHED, PROCESS_STATUS_OFFLINE)
)
"""流程定义状态闭集。"""


class ProcessDefinitionListItem(BaseSchema):
    """流程定义版本摘要（列表 / 历史版本 / 下架响应）。"""

    id: SnowflakeIdStr = Field(description="定义版本行主键（雪花 ID，字符串输出）")
    definition_key: str = Field(description="流程标识（同一流程多版本共享）")
    name: str = Field(description="流程名称")
    definition_version: int = Field(ge=1, description="业务版本号")
    status: str = Field(description="状态（draft / published / offline）")
    remark: str | None = Field(default=None, description="备注 / 版本说明")
    published_at: datetime | None = Field(default=None, description="发布时间（UTC）")
    offline_at: datetime | None = Field(default=None, description="下架时间（UTC）")
    created_at: datetime = Field(description="创建时间（UTC）")
    updated_at: datetime = Field(description="更新时间（UTC）")


class ProcessDefinitionDetail(ProcessDefinitionListItem):
    """流程定义版本详情（含 BPMN XML，只读）。"""

    bpmn_xml: str = Field(description="BPMN 2.0 定义 XML（含 DI 布局信息；只读快照）")


class ProcessDefinitionSaveRequest(BaseSchema):
    """保存流程定义草稿请求（同 `definition_key` 覆盖唯一草稿）。"""

    definition_key: str = Field(
        pattern=PROCESS_DEFINITION_KEY_PATTERN,
        max_length=64,
        description="流程标识（同一流程多版本共享；snake_case，1~64）",
    )
    name: str | None = Field(default=None, max_length=128, description="流程名称（缺省取 BPMN 流程名 / 流程标识）")
    bpmn_xml: str = Field(description="BPMN 2.0 定义 XML（非空，UTF-8 ≤ 60000 字节；校验失败 60006）")
    remark: str | None = Field(default=None, max_length=255, description="备注 / 版本说明")
