"""工作流八表模型（Kiwi 3561）：元数据表 / 列 / 约束 / 索引与表归属登记断言。

共 4 主表（`wf_process` / `wf_instance` / `wf_task` / `wf_record`）+ 4 辅助表
（`wf_instance_node` / `wf_process_template` / `wf_event_wait` / `wf_task_reminder`）；
全部继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），无物理外键，表归属为 `workflow` 服务租户库。
"""

from __future__ import annotations

import pytest
from sqlalchemy import Table, UniqueConstraint

from bms_core.core.concurrent import ConcurrentStableFrozenSet
from bms_core.models.base import Base, BaseModel, SnowflakeId
from bms_core.services.table_registry import Datasource, TableStatus, table_ownership_view
from bms_workflow.domains.workflow.models.instance import WfEventWait, WfInstance, WfInstanceNode
from bms_workflow.domains.workflow.models.process import WfProcess, WfProcessTemplate
from bms_workflow.domains.workflow.models.record import WfRecord
from bms_workflow.domains.workflow.models.task import WfTask, WfTaskReminder
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3561)

_TABLES = (
    "wf_process",
    "wf_instance",
    "wf_instance_node",
    "wf_task",
    "wf_record",
    "wf_process_template",
    "wf_event_wait",
    "wf_task_reminder",
)
_STANDARD_COLUMNS = ConcurrentStableFrozenSet(
    {"id", "created_at", "created_by", "updated_at", "updated_by", "deleted_at", "version"}
)
_UNIQUE_CONSTRAINTS = {
    "wf_process": {
        "uq_wf_process_definition_key_definition_version_deleted_at": (
            "definition_key",
            "definition_version",
            "deleted_at",
        )
    },
    "wf_instance": {
        "uq_wf_instance_idempotency_key_deleted_at": ("idempotency_key", "deleted_at"),
    },
    "wf_instance_node": {
        "uq_wf_instance_node_instance_id_node_id_occurrence_deleted_at": (
            "instance_id",
            "node_id",
            "occurrence",
            "deleted_at",
        )
    },
    "wf_task": {},
    "wf_record": {"uq_wf_record_idempotency_key_deleted_at": ("idempotency_key", "deleted_at")},
    "wf_process_template": {
        "uq_wf_process_template_product_template_version_deleted_at": (
            "product_key",
            "template_key",
            "template_version",
            "deleted_at",
        )
    },
    "wf_event_wait": {},
    "wf_task_reminder": {
        "uq_wf_task_reminder_task_id_reminder_key_deleted_at": ("task_id", "reminder_key", "deleted_at"),
    },
}
_BUSINESS_INDEXES = {
    "wf_process": {
        "idx_wf_process_definition_key_status_definition_version": ("definition_key", "status", "definition_version"),
        "idx_wf_process_status_updated_at": ("status", "updated_at"),
    },
    "wf_instance": {
        "idx_wf_instance_business_type_business_id_status": ("business_type", "business_id", "status"),
        "idx_wf_instance_definition_key_status": ("definition_key", "status"),
        "idx_wf_instance_initiator_id_created_at": ("initiator_id", "created_at"),
        "idx_wf_instance_status_created_at": ("status", "created_at"),
    },
    "wf_instance_node": {
        "idx_wf_instance_node_instance_id_sequence_no": ("instance_id", "sequence_no"),
        "idx_wf_instance_node_instance_id_status": ("instance_id", "status"),
    },
    "wf_task": {
        "idx_wf_task_assignee_id_status_created_at": ("assignee_id", "status", "created_at"),
        "idx_wf_task_instance_id_status": ("instance_id", "status"),
        "idx_wf_task_node_instance_id_status": ("node_instance_id", "status"),
        "idx_wf_task_status_deadline": ("status", "deadline"),
    },
    "wf_record": {
        "idx_wf_record_instance_id_created_at": ("instance_id", "created_at"),
        "idx_wf_record_instance_id_node_instance_id": ("instance_id", "node_instance_id"),
        "idx_wf_record_task_id": ("task_id",),
        "idx_wf_record_assignee_id_created_at": ("assignee_id", "created_at"),
    },
    "wf_process_template": {
        "idx_wf_process_template_definition_key": ("definition_key",),
        "idx_wf_process_template_process_id": ("process_id",),
    },
    "wf_event_wait": {
        "idx_wf_event_wait_status_due_at": ("status", "due_at"),
        "idx_wf_event_wait_status_event_type_event_name_correlation_key": (
            "status",
            "event_type",
            "event_name",
            "correlation_key",
        ),
        "idx_wf_event_wait_instance_id": ("instance_id",),
        "idx_wf_event_wait_status_updated_at": ("status", "updated_at"),
    },
    "wf_task_reminder": {
        "idx_wf_task_reminder_instance_id": ("instance_id",),
        "idx_wf_task_reminder_status_created_at": ("status", "created_at"),
        "idx_wf_task_reminder_status_reminded_at": ("status", "reminded_at"),
    },
}


def _table(name: str) -> Table:
    """按表名取元数据中的表对象。"""
    return Base.metadata.tables[name]


class TestWorkflowModelMetadata(ServiceUnitCase):
    """8 张表元数据：表集合、公共字段、主键 / 无物理外键与唯一约束 / 业务索引。"""

    async def test_eight_tables_registered_and_importable(self) -> None:
        """模型模块导入后 8 张 wf_* 表均在 `Base.metadata` 中（版本列与乐观锁列并存）。"""
        tables = Base.metadata.tables
        for name in _TABLES:
            assert name in tables, f"缺表 {name}"
            assert isinstance(tables[name], Table)

        process_model = tables["wf_process"]
        assert process_model.c.definition_version.type.python_type is int
        assert "version" in process_model.c
        assert process_model.c.version is not process_model.c.definition_version

    async def test_standard_columns_and_snowflake_primary_key(self) -> None:
        """每张表含 `BaseModel` 七个标准列，主键 `id` 为雪花 ID 单列，且无物理外键。"""
        for name in _TABLES:
            table = _table(name)
            assert set(table.c.keys()) >= _STANDARD_COLUMNS, name
            assert isinstance(table.c.id.type, SnowflakeId)
            assert list(table.primary_key.columns.keys()) == ["id"]
            assert not table.foreign_keys, name

    async def test_unique_constraints_match_design(self) -> None:
        """每张表的唯一约束集合与列序与数据库设计一致。"""
        for name, expected in _UNIQUE_CONSTRAINTS.items():
            table = _table(name)
            actual = {
                constraint.name: tuple(column.name for column in constraint.columns)
                for constraint in table.constraints
                if isinstance(constraint, UniqueConstraint)
            }
            assert actual == expected, name

    async def test_business_indexes_match_design(self) -> None:
        """每张表的业务索引（显式 `Index`）集合与列序与数据库设计一致；公共软删除索引由基类生成。"""
        for name, expected in _BUSINESS_INDEXES.items():
            table = _table(name)
            actual = {
                index.name: tuple(column.name for column in index.columns)
                for index in table.indexes
                if index.name != f"idx_{name}_deleted_at"
            }
            assert actual == expected, name

    async def test_models_inherit_base_model(self) -> None:
        """8 个 ORM 模型均继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁）。"""
        models = (
            WfProcess,
            WfInstance,
            WfInstanceNode,
            WfTask,
            WfRecord,
            WfProcessTemplate,
            WfEventWait,
            WfTaskReminder,
        )
        for model in models:
            assert issubclass(model, BaseModel)
            assert model.__tablename__ in _TABLES


class TestWorkflowTableOwnership(ServiceUnitCase):
    """表归属登记：8 条 `owner=workflow`、`domain=workflow`、`datasource=tenant`、`status=enabled`。"""

    def test_ownership_records_registered_and_enabled(self) -> None:
        """表归属清单含 8 张 wf_* 表且字段口径一致。"""
        records = {record.table_name: record for record in table_ownership_view() if record.table_name in _TABLES}

        assert list(records) == list(_TABLES)
        for name, record in records.items():
            assert record.owner == "workflow", name
            assert record.domain == "workflow", name
            assert record.datasource == Datasource.TENANT, name
            assert record.status == TableStatus.ENABLED, name
