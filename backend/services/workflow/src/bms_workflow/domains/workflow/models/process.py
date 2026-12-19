"""工作流域表模型：流程定义（`wf_process`）与产品模板登记（`wf_process_template`）。

- 单表承载定义与版本：同 `definition_key` 仅一条 `draft` 草稿并占用下一版本号，发布原地改
  `published`，下架改 `offline`；业务版本列名 `definition_version`（避免与 `BaseModel.version`
  乐观锁列重名）。
- 表结构以《数据库设计》数据表文件 `wf_process.md` / `wf_process_template.md` 为唯一事实源。
"""

from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from bms_core.models.base import BaseModel, SnowflakeId

__all__ = [
    "WfProcess",
    "WfProcessTemplate",
]


class WfProcess(BaseModel):
    """流程定义与版本（`wf_process`）：草稿 / 已发布 / 下架，同流程同版本唯一。"""

    __tablename__ = "wf_process"
    __table_args__ = (
        UniqueConstraint(
            "definition_key",
            "definition_version",
            "deleted_at",
            name="uq_wf_process_definition_key_definition_version_deleted_at",
        ),
        Index(
            "idx_wf_process_definition_key_status_definition_version",
            "definition_key",
            "status",
            "definition_version",
        ),
        Index("idx_wf_process_status_updated_at", "status", "updated_at"),
    )

    definition_key: Mapped[str] = mapped_column(String(64), comment="流程标识（同一流程多版本共享）")
    name: Mapped[str] = mapped_column(String(128), comment="流程名称")
    bpmn_xml: Mapped[str] = mapped_column(Text, comment="BPMN 2.0 定义 XML（变量声明 / 节点属性随扩展保存）")
    definition_version: Mapped[int] = mapped_column(Integer, default=1, comment="流程版本号（草稿占下一版本号）")
    status: Mapped[str] = mapped_column(String(16), default="draft", comment="状态（draft/published/offline）")
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="发布时间（UTC）")
    offline_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="下架时间（UTC）")
    remark: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="备注 / 版本说明")


class WfProcessTemplate(BaseModel):
    """产品业务流程模板登记（`wf_process_template`）：同模板同版本同摘要幂等跳过。"""

    __tablename__ = "wf_process_template"
    __table_args__ = (
        UniqueConstraint(
            "product_key",
            "template_key",
            "template_version",
            "deleted_at",
            name="uq_wf_process_template_product_template_version_deleted_at",
        ),
        Index("idx_wf_process_template_definition_key", "definition_key"),
        Index("idx_wf_process_template_process_id", "process_id"),
    )

    product_key: Mapped[str] = mapped_column(String(64), comment="来源产品键（模板自持方）")
    template_key: Mapped[str] = mapped_column(String(64), comment="模板键（产品内唯一标识）")
    template_version: Mapped[str] = mapped_column(String(32), comment="模板版本（产品声明）")
    definition_key: Mapped[str] = mapped_column(String(64), comment="导入后对应的流程定义标识")
    name: Mapped[str] = mapped_column(String(128), default="", comment="流程名称")
    content_hash: Mapped[str] = mapped_column(String(64), comment="模板内容摘要（SHA-256）")
    import_status: Mapped[str] = mapped_column(String(16), default="imported", comment="导入状态（imported/failed）")
    process_id: Mapped[int | None] = mapped_column(
        SnowflakeId, nullable=True, comment="关联的定义版本行 ID（逻辑外键 → wf_process.id，同库）"
    )
    imported_version: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="导入产生的流程版本号")
    error_message: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="导入失败原因")
    imported_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="导入 / 登记时间（UTC）")
