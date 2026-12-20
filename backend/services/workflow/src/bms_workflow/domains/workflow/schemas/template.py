"""业务流程模板登记导入接口契约：导入请求 / 登记记录 / 导入结果与状态常量。

字段口径见 04 详细设计 §7.2；雪花 ID 经 `SnowflakeIdStr` 内部 `int`、JSON 输出字符串。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.base import BaseSchema, SnowflakeIdStr

__all__ = [
    "PROCESS_TEMPLATE_KEY_PATTERN",
    "PROCESS_TEMPLATE_OUTCOME_IMPORTED",
    "PROCESS_TEMPLATE_OUTCOME_SKIPPED",
    "PROCESS_TEMPLATE_STATUSES",
    "PROCESS_TEMPLATE_STATUS_FAILED",
    "PROCESS_TEMPLATE_STATUS_IMPORTED",
    "PROCESS_TEMPLATE_VERSION_PATTERN",
    "ProcessTemplateImportRequest",
    "ProcessTemplateImportResult",
    "ProcessTemplateRecord",
]

PROCESS_TEMPLATE_KEY_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
"""模板键 / 流程定义键形态（snake_case，1~64）。"""

PROCESS_TEMPLATE_VERSION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$"
"""模板版本形态（受限字符串，1~32，兼容语义版本与日期版本）。"""

PROCESS_TEMPLATE_STATUS_IMPORTED = "imported"
"""模板登记状态：已导入。"""

PROCESS_TEMPLATE_STATUS_FAILED = "failed"
"""模板登记状态：导入失败（可同键同摘要重试）。"""

PROCESS_TEMPLATE_STATUSES: ConcurrentStableList[str] = ConcurrentStableList(
    (PROCESS_TEMPLATE_STATUS_IMPORTED, PROCESS_TEMPLATE_STATUS_FAILED)
)
"""模板登记状态闭集。"""

PROCESS_TEMPLATE_OUTCOME_IMPORTED = "imported"
"""导入结果：本次新导入 / 重试成功。"""

PROCESS_TEMPLATE_OUTCOME_SKIPPED = "skipped"
"""导入结果：同键同摘要已导入，幂等跳过。"""


class ProcessTemplateImportRequest(BaseSchema):
    """业务流程模板登记导入请求（来源产品取服务身份，不在请求体提供）。"""

    template_key: str = Field(
        pattern=PROCESS_TEMPLATE_KEY_PATTERN,
        max_length=64,
        description="模板键（产品内唯一，snake_case 1~64）",
    )
    template_version: str = Field(
        pattern=PROCESS_TEMPLATE_VERSION_PATTERN,
        max_length=32,
        description="模板版本（去空白后 1~32，字母数字开头）",
    )
    definition_key: str | None = Field(
        default=None,
        pattern=PROCESS_TEMPLATE_KEY_PATTERN,
        max_length=64,
        description="导入后的流程定义标识（缺省等于 template_key）",
    )
    name: str | None = Field(default=None, max_length=128, description="流程名称（缺省按 XML 流程名 / 定义标识回落）")
    remark: str | None = Field(default=None, max_length=255, description="版本备注（去首尾空白）")
    bpmn_xml: str = Field(description="BPMN 2.0 定义 XML（空 / 超 60000 字节 / 非法由校验器返回 60006）")
    publish: bool = Field(default=True, description="是否导入后直接发布并写 wf.process.deployed 事件")


class ProcessTemplateRecord(BaseSchema):
    """业务模板登记记录（列表 / 详情 / 导入响应共用）。"""

    id: SnowflakeIdStr = Field(description="登记行主键（雪花 ID，字符串输出）")
    product_key: str = Field(description="来源产品键（取自服务身份）")
    template_key: str = Field(description="模板键")
    template_version: str = Field(description="模板版本")
    definition_key: str = Field(description="导入后对应的流程定义标识")
    name: str = Field(description="流程名称")
    content_hash: str = Field(description="模板内容 SHA-256 摘要（原始 UTF-8 XML）")
    import_status: str = Field(description="导入状态（imported / failed）")
    process_id: SnowflakeIdStr | None = Field(default=None, description="关联 wf_process 行主键（失败为空）")
    imported_version: int | None = Field(default=None, description="导入产生的流程版本号（失败为空）")
    error_message: str | None = Field(default=None, description="导入失败原因（≤512）")
    imported_at: datetime | None = Field(default=None, description="导入 / 失败登记时间（UTC）")
    created_at: datetime = Field(description="创建时间（UTC）")
    updated_at: datetime = Field(description="更新时间（UTC）")


class ProcessTemplateImportResult(ProcessTemplateRecord):
    """模板导入结果（登记记录 + 结果分类）。"""

    outcome: Literal["imported", "skipped"] = Field(
        description="导入结果（imported 新导入 / 重试成功，skipped 幂等跳过）"
    )
