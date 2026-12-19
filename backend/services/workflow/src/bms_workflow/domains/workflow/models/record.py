"""工作流域表模型：审批记录（`wf_record`）。

五类审批动作 `approve / reject / withdraw / transfer / comment` 全链路记录：驳回退回目标
（`target_node_id`）、转办去向（`transfer_to_id` / `transfer_to_name` / `target_task_id`）、
审批附件（`attachments` JSON 数组，不单建附件明细表）、动作携带变量与写接口幂等键。
表结构以《数据库设计》数据表文件 `wf_record.md` 为唯一事实源。
"""

from sqlalchemy import Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.models.base import BaseModel, SnowflakeId, StableJson

__all__ = ["WfRecord"]


class WfRecord(BaseModel):
    """审批记录（`wf_record`）：全链路审批动作 / 意见 / 附件 / 驳回与转办去向。"""

    __tablename__ = "wf_record"
    __table_args__ = (
        UniqueConstraint("idempotency_key", "deleted_at", name="uq_wf_record_idempotency_key_deleted_at"),
        Index("idx_wf_record_instance_id_created_at", "instance_id", "created_at"),
        Index("idx_wf_record_instance_id_node_instance_id", "instance_id", "node_instance_id"),
        Index("idx_wf_record_task_id", "task_id"),
        Index("idx_wf_record_assignee_id_created_at", "assignee_id", "created_at"),
    )

    instance_id: Mapped[int] = mapped_column(SnowflakeId, comment="所属流程实例 ID（逻辑外键 → wf_instance.id）")
    task_id: Mapped[int | None] = mapped_column(
        SnowflakeId, nullable=True, comment="关联任务 ID（逻辑外键 → wf_task.id；实例级动作为空）"
    )
    node_instance_id: Mapped[int | None] = mapped_column(
        SnowflakeId, nullable=True, comment="关联节点实例 ID（逻辑外键 → wf_instance_node.id；可空）"
    )
    node_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="BPMN 节点 ID")
    node_name: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="节点名称（快照）")
    assignee_id: Mapped[int] = mapped_column(SnowflakeId, comment="动作执行人用户 ID")
    assignee_name: Mapped[str] = mapped_column(String(128), default="", comment="动作执行人展示名（快照）")
    action: Mapped[str] = mapped_column(String(16), comment="动作（approve/reject/withdraw/transfer/comment）")
    comment: Mapped[str | None] = mapped_column(Text, nullable=True, comment="审批意见 / 评论正文")
    attachments: Mapped[ConcurrentStableList[ConcurrentStableDict[str, object]]] = mapped_column(
        StableJson, default=list, comment="审批附件数组（文件标识与展示信息）"
    )
    target_node_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="驳回退回目标节点 ID")
    transfer_to_id: Mapped[int | None] = mapped_column(
        SnowflakeId, nullable=True, comment="转办目标审批人用户 ID（逻辑外键 → sys_user.id，跨服务）"
    )
    transfer_to_name: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="转办目标审批人展示名")
    target_task_id: Mapped[int | None] = mapped_column(
        SnowflakeId, nullable=True, comment="转办新建的目标任务 ID（逻辑外键 → wf_task.id）"
    )
    variables: Mapped[ConcurrentStableDict[str, object]] = mapped_column(
        StableJson, default=dict, comment="动作携带流程变量"
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), comment="写接口幂等键")
