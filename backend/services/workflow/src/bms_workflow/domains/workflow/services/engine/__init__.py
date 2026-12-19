"""工作流引擎适配真实实现（提供者 / 工厂 / 编排 / 快照 / 执行器 / 审批人解析接缝）。"""

from bms_workflow.domains.workflow.services.engine.assignee import (
    AssigneeResolver,
    AssignmentContext,
    CurrentUserAssigneeResolver,
    TaskAssignee,
)
from bms_workflow.domains.workflow.services.engine.engine_service import (
    WorkflowEngineService,
)
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.factory import (
    SPIFF_PROVIDER_NAME,
    SpiffWorkflowEngine,
    SpiffWorkflowEngineFactory,
    register_spiff_workflow_engine,
)
from bms_workflow.domains.workflow.services.engine.options import WorkflowEngineOptions
from bms_workflow.domains.workflow.services.engine.snapshot import DecodedSnapshot, SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import (
    ParsedDefinition,
    ReadyUserTask,
    SafeWorkflowScriptEnvironment,
    SpiffRuntime,
)

__all__ = [
    "SPIFF_PROVIDER_NAME",
    "AssigneeResolver",
    "AssignmentContext",
    "AsyncThreadRunner",
    "CurrentUserAssigneeResolver",
    "DecodedSnapshot",
    "ParsedDefinition",
    "ReadyUserTask",
    "SafeWorkflowScriptEnvironment",
    "SnapshotCodec",
    "SpiffRuntime",
    "SpiffWorkflowEngine",
    "SpiffWorkflowEngineFactory",
    "TaskAssignee",
    "WorkflowEngineOptions",
    "WorkflowEngineService",
    "register_spiff_workflow_engine",
]
