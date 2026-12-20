"""流程实例接口契约模型（03_01）：启动请求 / 实例摘要 / 实例详情。

字段口径见 03_01 详细设计 §5；雪花 ID 经 `SnowflakeIdStr` 内部 `int`、JSON 输出字符串。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.schemas.base import CONTRACT_COLLECTION, BaseSchema, SnowflakeIdStr
from bms_workflow.domains.workflow.schemas.process import PROCESS_DEFINITION_KEY_PATTERN

__all__ = [
    "ProcessInstanceDetail",
    "ProcessInstanceInternalStartRequest",
    "ProcessInstanceStartRequest",
    "ProcessInstanceSummary",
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


class ProcessInstanceDetail(ProcessInstanceSummary):
    """流程实例详情（含固定版本定义 XML 与异常原因）。"""

    bpmn_xml: str = Field(description="固定版本 BPMN 2.0 定义 XML（含 DI 布局信息）")
    abnormal_reason: str | None = Field(default=None, description="异常原因（status=abnormal 时记录）")
