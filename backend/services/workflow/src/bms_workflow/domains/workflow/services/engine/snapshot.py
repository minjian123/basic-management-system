"""工作流运行态快照版本化编解码（`wf_instance.snapshot_version` + `engine_snapshot`）。

快照结构（03_02 详细设计 §6.3；schema v2 新增 `node_configs`）::

    {
      "schema_version": 2,
      "spiff_version": "3.2.0",
      "serializer_version": "1.5",
      "workflow": { ... SpiffWorkflow 序列化对象 ... },
      "task_index": { "<wf_task.id>": "<SpiffWorkflow task UUID>" },
      "node_configs": { "<node_id>": { "assignee_source": "...", ... } }
    }

- 外层 `schema_version`（与列 `snapshot_version` 一致）是结构版本门槛；当前支持版本 2，
  v1 旧快照经内置 1→2 迁移器补 `node_configs={}` 并推进 `schema_version=2`；列版本与快照内
  `schema_version` 不一致、无法迁移或版本高于支持集合一律归 `incompatible`；
- 缺失（None / 空映射 / 缺 `workflow`）归 `missing`；类型错误、结构缺字段、JSON 反序列化 /
  节点配置结构非法 / 任务索引无效归 `corrupt`；全部映射 `WorkflowEngineError(60009)` 并携带 `data.reason`；
- `BpmnWorkflowSerializer` 内部有可变编码态，不跨线程共享，每次编解码新建实例。
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnnecessaryIsInstance=false

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeGuard, cast
from uuid import UUID

from SpiffWorkflow.bpmn import BpmnWorkflow
from SpiffWorkflow.bpmn.script_engine.python_engine import PythonScriptEngine

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenSet, ConcurrentStableSet
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.core.serialization import normalize_collections
from bms_core.models.base import to_stable_value
from bms_core.workflow.errors import WorkflowEngineError
from bms_workflow.domains.workflow.services.engine.gateway_specs import build_workflow_serializer
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SafeWorkflowScriptEnvironment

__all__ = [
    "SERIALIZER_VERSION",
    "SNAPSHOT_REASON_CORRUPT",
    "SNAPSHOT_REASON_INCOMPATIBLE",
    "SNAPSHOT_REASON_MISSING",
    "SNAPSHOT_SCHEMA_VERSION",
    "SPIFF_ENGINE_VERSION",
    "SUPPORTED_SERIALIZER_VERSIONS",
    "DecodedSnapshot",
    "SnapshotCodec",
    "SnapshotMigration",
]

SNAPSHOT_SCHEMA_VERSION = 2
"""当前支持的快照结构版本（与 `wf_instance.snapshot_version` 列语义一致；v2 增节点配置）。"""

SPIFF_ENGINE_VERSION = "3.2.0"
"""SpiffWorkflow 引擎版本（精确锁定，升级需同步快照支持集合与迁移器）。"""

SERIALIZER_VERSION = "1.5"
"""SpiffWorkflow 序列化格式版本（3.2.0 自带）。"""

SUPPORTED_SERIALIZER_VERSIONS: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet({SERIALIZER_VERSION})
"""受支持的 SpiffWorkflow 序列化格式版本集合。"""

SNAPSHOT_REASON_MISSING = "missing"
"""快照缺失：列为空 / 空映射 / 缺 `workflow`。"""

SNAPSHOT_REASON_CORRUPT = "corrupt"
"""快照损坏：字段类型错误 / 结构缺字段 / 反序列化或任务索引失败。"""

SNAPSHOT_REASON_INCOMPATIBLE = "incompatible"
"""快照版本不兼容：结构版本 / 引擎版本 / 序列化版本不在支持集合且无迁移路径。"""

type SnapshotMigration = Callable[[ConcurrentStableDict[str, object]], ConcurrentStableDict[str, object]]
"""结构版本迁移器：输入旧版本快照映射，返回升级后的快照映射。"""

type SnapshotData = ConcurrentStableDict[str, object]
"""快照 JSON 结构（并发安全映射形态，JSON 列读写同型）。"""


def _snapshot_error(reason: str, message: str) -> WorkflowEngineError:
    """构造带原因分类的快照异常。

    Args:
        reason: 失败分类（`missing` / `corrupt` / `incompatible`）。
        message: 可读描述。

    Returns:
        WorkflowEngineError: 60009 异常（调用方 raise）。
    """
    data = ConcurrentStableDict[str, object]()
    data.set("reason", reason)
    return WorkflowEngineError(message, data=normalize_collections(data))


def _required(snapshot: SnapshotData, key: str) -> object:
    """读取必填字段（缺失按损坏处理；缺 `workflow` 单独由调用方判缺失）。

    Args:
        snapshot: 快照映射。
        key: 字段名。

    Returns:
        object: 字段值。

    Raises:
        WorkflowEngineError: 字段缺失（`reason="corrupt"`）。
    """
    if key not in snapshot:
        raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, f"工作流快照缺少字段：{key}")
    return snapshot.get(key)


def _is_int(value: object) -> TypeGuard[int]:
    """判断是否为非布尔整数。

    Args:
        value: 待判定值。

    Returns:
        bool: 非布尔整数返回 True。
    """
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class DecodedSnapshot(BaseValueObject):
    """解码后的快照内容（工作流对象 + 任务索引 + 节点配置）。"""

    workflow: BpmnWorkflow
    """恢复后的 SpiffWorkflow 工作流对象。"""

    task_index: ConcurrentStableDict[str, str]
    """`wf_task.id`（字符串）→ SpiffWorkflow 任务 UUID 字符串。"""

    node_configs: ConcurrentStableDict[str, ConcurrentStableDict[str, object]]
    """`node_id` → 节点配置映射（旧快照迁移后为空映射）。"""


def _migrate_v1_to_v2(snapshot: ConcurrentStableDict[str, object]) -> ConcurrentStableDict[str, object]:
    """结构版本 v1→v2 迁移：补空 `node_configs` 并推进 `schema_version=2`。

    Args:
        snapshot: v1 快照映射。

    Returns:
        ConcurrentStableDict[str, object]: 升级后的 v2 快照映射。
    """
    migrated = ConcurrentStableDict(snapshot)
    if "node_configs" not in migrated:
        migrated.set("node_configs", ConcurrentStableDict())
    migrated.set("schema_version", 2)
    return migrated


_DEFAULT_MIGRATIONS: ConcurrentStableDict[int, SnapshotMigration] = ConcurrentStableDict()
_DEFAULT_MIGRATIONS.set(1, _migrate_v1_to_v2)


class SnapshotCodec(BaseFrameworkObject):
    """运行态快照编解码器（版本化结构校验 + 迁移链）。"""

    def __init__(
        self,
        *,
        migrations: ConcurrentStableDict[int, SnapshotMigration] | None = None,
    ) -> None:
        """初始化编解码器。

        Args:
            migrations: 额外结构版本迁移器表（`旧版本号 → 迁移函数`；与内置 1→2 迁移合并，
                同版本键以传入迁移器为准）。
        """
        self._migrations: ConcurrentStableDict[int, SnapshotMigration] = ConcurrentStableDict(_DEFAULT_MIGRATIONS)
        if migrations is not None:
            for version, migration in migrations.items():
                self._migrations.set(version, migration)

    def encode(
        self,
        workflow: BpmnWorkflow,
        task_index: ConcurrentStableDict[str, str],
        node_configs: ConcurrentStableDict[str, ConcurrentStableDict[str, object]] | None = None,
    ) -> SnapshotData:
        """把工作流、任务索引与节点配置编码为版本化快照映射。

        Args:
            workflow: SpiffWorkflow 工作流对象。
            task_index: `wf_task.id` → SpiffWorkflow 任务 UUID 字符串。
            node_configs: `node_id` → 节点配置映射（可选；缺省空映射）。

        Returns:
            SnapshotData: 快照映射（可直接写 `wf_instance.engine_snapshot`）。
        """
        serializer = build_workflow_serializer()
        serialized = serializer.serialize_json(workflow)
        workflow_payload = cast("ConcurrentStableDict[str, object]", to_stable_value(json.loads(serialized)))
        configs_payload: ConcurrentStableDict[str, ConcurrentStableDict[str, object]] = ConcurrentStableDict()
        if node_configs is not None:
            for node_id, config in node_configs.items():
                entry: ConcurrentStableDict[str, object] = ConcurrentStableDict()
                for key, value in config.items():
                    entry.set(str(key), value)
                configs_payload.set(str(node_id), entry)
        snapshot = ConcurrentStableDict[str, object]()
        snapshot.set("schema_version", SNAPSHOT_SCHEMA_VERSION)
        snapshot.set("spiff_version", SPIFF_ENGINE_VERSION)
        snapshot.set("serializer_version", serializer.VERSION)
        snapshot.set("workflow", workflow_payload)
        snapshot.set("task_index", ConcurrentStableDict(task_index))
        snapshot.set("node_configs", configs_payload)
        return snapshot

    def decode(self, snapshot_version: int, raw: object) -> DecodedSnapshot:
        """解码并校验快照（缺失 / 损坏 / 不兼容统一映射 60009）。

        Args:
            snapshot_version: 列 `wf_instance.snapshot_version` 的值。
            raw: 列 `wf_instance.engine_snapshot` 的 JSON 值。

        Returns:
            DecodedSnapshot: 恢复后的工作流对象与任务索引。

        Raises:
            WorkflowEngineError: 快照缺失 / 损坏 / 不兼容（`data.reason` 为失败分类）。
        """
        if raw is None:
            raise _snapshot_error(SNAPSHOT_REASON_MISSING, "工作流运行态快照缺失")
        if not isinstance(raw, ConcurrentStableDict):
            raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流运行态快照类型非法")
        if not raw:
            raise _snapshot_error(SNAPSHOT_REASON_MISSING, "工作流运行态快照为空")
        if not _is_int(snapshot_version):
            raise _snapshot_error(SNAPSHOT_REASON_INCOMPATIBLE, "工作流运行态快照版本非法")
        snapshot = self._apply_migrations(snapshot_version, raw)
        spiff_version = _required(snapshot, "spiff_version")
        if not isinstance(spiff_version, str):
            raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流快照 spiff_version 类型非法")
        if spiff_version != SPIFF_ENGINE_VERSION:
            raise _snapshot_error(SNAPSHOT_REASON_INCOMPATIBLE, f"工作流引擎版本不兼容：{spiff_version}")
        serializer_version = _required(snapshot, "serializer_version")
        if not isinstance(serializer_version, str):
            raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流快照 serializer_version 类型非法")
        if serializer_version not in SUPPORTED_SERIALIZER_VERSIONS:
            raise _snapshot_error(SNAPSHOT_REASON_INCOMPATIBLE, f"工作流序列化版本不兼容：{serializer_version}")
        if "workflow" not in snapshot:
            raise _snapshot_error(SNAPSHOT_REASON_MISSING, "工作流快照缺少 workflow")
        workflow_payload = snapshot.get("workflow")
        if not isinstance(workflow_payload, ConcurrentStableDict):
            raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流快照 workflow 类型非法")
        node_configs = self._decode_node_configs(snapshot)
        workflow = self._restore_workflow(workflow_payload, serializer_version)
        task_index = self._decode_task_index(snapshot, workflow)
        return DecodedSnapshot(workflow=workflow, task_index=task_index, node_configs=node_configs)

    def _apply_migrations(self, snapshot_version: int, raw: SnapshotData) -> SnapshotData:
        """按结构版本应用迁移器链（不支持版本抛不兼容）。

        Args:
            snapshot_version: 列快照结构版本。
            raw: 原始快照映射。

        Returns:
            SnapshotData: 迁移到当前支持版本的快照映射。

        Raises:
            WorkflowEngineError: 版本高于当前或不兼容且无迁移器。
        """
        if snapshot_version > SNAPSHOT_SCHEMA_VERSION:
            raise _snapshot_error(SNAPSHOT_REASON_INCOMPATIBLE, f"工作流快照结构版本高于支持：{snapshot_version}")
        inner_version = raw.get("schema_version")
        if not _is_int(inner_version):
            raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流快照 schema_version 类型非法")
        if inner_version != snapshot_version:
            raise _snapshot_error(
                SNAPSHOT_REASON_INCOMPATIBLE,
                f"工作流快照列版本与结构版本不一致：{snapshot_version} != {inner_version}",
            )
        current_version = snapshot_version
        current = raw
        while current_version < SNAPSHOT_SCHEMA_VERSION:
            migration = self._migrations.get(current_version)
            if migration is None:
                raise _snapshot_error(
                    SNAPSHOT_REASON_INCOMPATIBLE,
                    f"工作流快照结构版本无迁移路径：{current_version}",
                )
            migrated = migration(current)
            if not isinstance(migrated, ConcurrentStableDict):
                raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流快照迁移结果类型非法")
            migrated_version = migrated.get("schema_version")
            if not _is_int(migrated_version) or migrated_version <= current_version:
                raise _snapshot_error(SNAPSHOT_REASON_INCOMPATIBLE, "工作流快照迁移未推进版本")
            current_version = migrated_version
            current = migrated
        return current

    def _decode_node_configs(
        self,
        snapshot: SnapshotData,
    ) -> ConcurrentStableDict[str, ConcurrentStableDict[str, object]]:
        """校验并解码节点配置映射（缺失 / 类型错误 / 条目非法归 corrupt）。

        Args:
            snapshot: 快照映射。

        Returns:
            ConcurrentStableDict[str, ConcurrentStableDict[str, object]]: 节点 ID → 配置映射。

        Raises:
            WorkflowEngineError: 节点配置缺失或结构非法（`reason="corrupt"`）。
        """
        raw_configs = _required(snapshot, "node_configs")
        if not isinstance(raw_configs, ConcurrentStableDict):
            raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流快照 node_configs 类型非法")
        node_configs: ConcurrentStableDict[str, ConcurrentStableDict[str, object]] = ConcurrentStableDict()
        for node_id, config in raw_configs.items():
            if not isinstance(node_id, str) or not isinstance(config, ConcurrentStableDict):
                raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流快照 node_configs 条件类型非法")
            entry: ConcurrentStableDict[str, object] = ConcurrentStableDict()
            for key, value in config.items():
                if not isinstance(key, str) or not isinstance(value, str | bool):
                    raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流快照 node_configs 配置值非法")
                entry.set(key, value)
            node_configs.set(node_id, entry)
        return node_configs

    def _restore_workflow(self, workflow_payload: SnapshotData, serializer_version: str) -> BpmnWorkflow:
        """把工作流字典恢复为 `BpmnWorkflow`（失败归损坏）。

        Args:
            workflow_payload: SpiffWorkflow 序列化字典。
            serializer_version: 外层声明的序列化版本。

        Returns:
            BpmnWorkflow: 恢复后的工作流。

        Raises:
            WorkflowEngineError: 序列化版本字段不一致或反序列化失败（`reason="corrupt"`）。
        """
        embedded_version = workflow_payload.get("serializer_version")
        if embedded_version != serializer_version:
            raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流快照序列化版本字段不一致")
        payload_json = json.dumps(normalize_collections(workflow_payload), ensure_ascii=False)
        try:
            restored = build_workflow_serializer().deserialize_json(payload_json)
        except Exception as exc:
            raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, f"工作流快照反序列化失败：{exc}") from exc
        if not isinstance(restored, BpmnWorkflow):
            raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流快照反序列化结果类型非法")
        restored.script_engine = PythonScriptEngine(environment=SafeWorkflowScriptEnvironment())
        return restored

    def _decode_task_index(
        self,
        snapshot: SnapshotData,
        workflow: BpmnWorkflow,
    ) -> ConcurrentStableDict[str, str]:
        """校验任务索引结构 / UUID 格式 / 引擎任务存在性。

        Args:
            snapshot: 快照映射。
            workflow: 恢复后的工作流。

        Returns:
            ConcurrentStableDict[str, str]: 校验后的任务索引。

        Raises:
            WorkflowEngineError: 索引缺失 / 结构错误 / UUID 非法 / 任务不存在（`reason="corrupt"`）。
        """
        raw_index = _required(snapshot, "task_index")
        if not isinstance(raw_index, ConcurrentStableDict):
            raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流快照 task_index 类型非法")
        task_index = ConcurrentStableDict[str, str]()
        known_ids = ConcurrentStableSet(task.id for task in workflow.get_tasks())
        for task_id, spiff_task_id in raw_index.items():
            if not isinstance(task_id, str) or not isinstance(spiff_task_id, str):
                raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流快照 task_index 条目类型非法")
            try:
                parsed = UUID(spiff_task_id)
            except ValueError as exc:
                raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流快照 task_index 任务标识非法") from exc
            if parsed not in known_ids:
                raise _snapshot_error(SNAPSHOT_REASON_CORRUPT, "工作流快照 task_index 指向不存在的引擎任务")
            task_index.set(task_id, str(parsed))
        return task_index
