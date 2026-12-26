"""工作流域表模型：流程实例（`wf_instance`）、节点实例（`wf_instance_node`）与事件等待（`wf_event_wait`）。

- `wf_instance`：启动时固定流程定义版本（`process_id` + `definition_key` + `definition_version`），
  四态 `running / finished / rejected / abnormal`，版本化 JSON 运行态快照（`snapshot_version` +
  `engine_snapshot`，含流程变量与引擎运行态），启动幂等键唯一。
- `wf_instance_node`：结构化节点序列（按 `sequence_no` 下发，不要求前端解析 BPMN XML）。
- `wf_event_wait`：定时 / 消息 / 信号事件等待与触发记录。
- 表结构以《数据库设计》数据表文件为唯一事实源。
"""

from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.models.base import BaseModel, SnowflakeId, StableJson

__all__ = [
    "WfEventWait",
    "WfInstance",
    "WfInstanceNode",
]


class WfInstance(BaseModel):
    """流程实例（`wf_instance`）：固定定义版本、四态状态机、版本化引擎快照。"""

    __tablename__ = "wf_instance"
    __table_args__ = (
        UniqueConstraint("idempotency_key", "deleted_at", name="uq_wf_instance_idempotency_key_deleted_at"),
        Index("idx_wf_instance_business_type_business_id_status", "business_type", "business_id", "status"),
        Index("idx_wf_instance_definition_key_status", "definition_key", "status"),
        Index("idx_wf_instance_initiator_id_created_at", "initiator_id", "created_at"),
        Index("idx_wf_instance_status_created_at", "status", "created_at"),
    )

    process_id: Mapped[int] = mapped_column(
        SnowflakeId, comment="启动时固定的流程定义版本行 ID（逻辑外键 → wf_process.id，同库）"
    )
    definition_key: Mapped[str] = mapped_column(String(64), comment="流程标识")
    definition_version: Mapped[int] = mapped_column(Integer, comment="固定引用的流程版本号")
    business_type: Mapped[str] = mapped_column(String(64), comment="业务类型")
    business_id: Mapped[str] = mapped_column(String(64), comment="业务单据 ID")
    initiator_id: Mapped[int] = mapped_column(SnowflakeId, comment="发起人用户 ID")
    initiator_name: Mapped[str] = mapped_column(String(128), default="", comment="发起人展示名（快照）")
    current_node_id: Mapped[str] = mapped_column(String(64), default="", comment="当前节点 ID")
    current_node_name: Mapped[str] = mapped_column(String(128), default="", comment="当前节点名（快照）")
    status: Mapped[str] = mapped_column(
        String(16), default="running", comment="状态（running/finished/rejected/abnormal）"
    )
    snapshot_version: Mapped[int] = mapped_column(Integer, default=1, comment="引擎快照结构版本")
    engine_snapshot: Mapped[ConcurrentStableDict[str, object]] = mapped_column(
        StableJson, default=dict, comment="版本化引擎运行态 JSON（变量 / 令牌 / 分支 / 子流程 / 多实例）"
    )
    abnormal_reason: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="异常原因")
    idempotency_key: Mapped[str] = mapped_column(String(128), comment="启动幂等键")
    started_at: Mapped[datetime] = mapped_column(DateTime, comment="启动时间（UTC）")
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="终态时间（UTC）")


class WfInstanceNode(BaseModel):
    """节点实例 / 结构化节点序列（`wf_instance_node`）：进入序号、状态、会签聚合与驳回目标。"""

    __tablename__ = "wf_instance_node"
    __table_args__ = (
        UniqueConstraint(
            "instance_id",
            "node_id",
            "occurrence",
            "deleted_at",
            name="uq_wf_instance_node_instance_id_node_id_occurrence_deleted_at",
        ),
        Index("idx_wf_instance_node_instance_id_sequence_no", "instance_id", "sequence_no"),
        Index("idx_wf_instance_node_instance_id_status", "instance_id", "status"),
    )

    instance_id: Mapped[int] = mapped_column(SnowflakeId, comment="所属流程实例 ID（逻辑外键 → wf_instance.id）")
    node_id: Mapped[str] = mapped_column(String(64), comment="BPMN 节点 ID")
    node_name: Mapped[str] = mapped_column(String(128), default="", comment="节点名称（快照）")
    node_type: Mapped[str] = mapped_column(String(32), comment="节点类型")
    occurrence: Mapped[int] = mapped_column(Integer, default=1, comment="循环 / 多实例进入序号")
    sequence_no: Mapped[int] = mapped_column(Integer, comment="节点序列号（按进入顺序递增）")
    status: Mapped[str] = mapped_column(
        String(16), default="pending", comment="状态（pending/active/done/rejected/skipped）"
    )
    sign_type: Mapped[str] = mapped_column(String(16), default="any", comment="会签 / 或签类型（any/all）")
    signed_total: Mapped[int] = mapped_column(Integer, default=0, comment="应签人数（会签聚合）")
    signed_done: Mapped[int] = mapped_column(Integer, default=0, comment="已签人数（会签聚合）")
    assignees: Mapped[ConcurrentStableList[object]] = mapped_column(StableJson, default=list, comment="审批人快照数组")
    rejected_target_node_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="驳回退回目标节点 ID"
    )
    entered_at: Mapped[datetime] = mapped_column(DateTime, comment="进入节点时间（UTC）")
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="完成时间（UTC）")


class WfEventWait(BaseModel):
    """事件等待记录（`wf_event_wait`）：定时 / 消息 / 信号等待与触发记录。"""

    __tablename__ = "wf_event_wait"
    __table_args__ = (
        Index("idx_wf_event_wait_status_due_at", "status", "due_at"),
        Index(
            "idx_wf_event_wait_status_event_type_event_name_correlation_key",
            "status",
            "event_type",
            "event_name",
            "correlation_key",
        ),
        Index("idx_wf_event_wait_instance_id", "instance_id"),
        Index("idx_wf_event_wait_status_updated_at", "status", "updated_at"),
    )

    instance_id: Mapped[int] = mapped_column(SnowflakeId, comment="所属流程实例 ID（逻辑外键 → wf_instance.id）")
    node_instance_id: Mapped[int] = mapped_column(
        SnowflakeId, comment="等待所在节点实例 ID（逻辑外键 → wf_instance_node.id）"
    )
    node_id: Mapped[str] = mapped_column(String(64), comment="BPMN 节点 ID")
    event_type: Mapped[str] = mapped_column(String(16), comment="事件类型（timer/message/signal）")
    event_name: Mapped[str] = mapped_column(String(128), default="", comment="消息 / 信号名（定时为空串）")
    correlation_key: Mapped[str] = mapped_column(String(128), default="", comment="业务关联键（如 business_id）")
    due_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="定时到期时刻（UTC）")
    status: Mapped[str] = mapped_column(
        String(16), default="waiting", comment="状态（waiting/triggered/expired/canceled）"
    )
    triggered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="触发时间（UTC）")
    trigger_ref: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="外部触发引用")
    payload: Mapped[ConcurrentStableDict[str, object]] = mapped_column(StableJson, default=dict, comment="触发负载")
