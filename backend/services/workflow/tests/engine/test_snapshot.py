"""工作流运行态快照版本化编解码与异常校验（Kiwi 3564）。

覆盖：编码 / 解码往返、任务索引校验、缺失 / 损坏 / 不兼容分类、迁移器链、
序列化版本字段一致性与反序列化结果类型保护。
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from SpiffWorkflow.bpmn import BpmnWorkflow

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.workflow.errors import WorkflowEngineError
from bms_workflow.domains.workflow.services.engine.snapshot import (
    SNAPSHOT_REASON_CORRUPT,
    SNAPSHOT_REASON_INCOMPATIBLE,
    SNAPSHOT_REASON_MISSING,
    SNAPSHOT_SCHEMA_VERSION,
    SnapshotCodec,
    SnapshotMigration,
)
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3564)

_BPMN = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
    '<bpmn:process id="p_snap" name="快照测试" isExecutable="true">'
    '<bpmn:startEvent id="start"/>'
    '<bpmn:userTask id="apply" name="申请"/>'
    '<bpmn:endEvent id="end"/>'
    '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="apply"/>'
    '<bpmn:sequenceFlow id="f2" sourceRef="apply" targetRef="end"/>'
    "</bpmn:process></bpmn:definitions>"
)


def _valid() -> tuple[SnapshotCodec, ConcurrentStableDict[str, object], str]:
    """构造合法快照与对应引擎任务标识。"""
    runtime = SpiffRuntime()
    workflow = runtime.create_workflow(_BPMN)
    ready = runtime.ready_user_tasks(workflow)
    codec = SnapshotCodec()
    index: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    index.set("101", ready[0].spiff_task_id)
    return codec, codec.encode(workflow, index), ready[0].spiff_task_id


def _copy(snapshot: ConcurrentStableDict[str, object]) -> ConcurrentStableDict[str, object]:
    """浅拷贝快照映射（测试改字段用）。"""
    return ConcurrentStableDict(snapshot)


def _reason(error: WorkflowEngineError) -> object:
    """取异常 data 中的 reason。"""
    data = cast("ConcurrentStableDict[str, object]", error.data)
    return data.get("reason")


class TestEncodeDecode(ServiceUnitCase):
    """编码 / 解码往返与任务索引。"""

    async def test_roundtrip_with_task_index(self) -> None:
        """编码快照包含版本信封与工作流字典，解码恢复工作流与任务索引。"""
        codec, snapshot, spiff_task_id = _valid()

        assert snapshot.get("schema_version") == SNAPSHOT_SCHEMA_VERSION
        assert snapshot.get("spiff_version") == "3.2.0"
        assert snapshot.get("serializer_version") == "1.5"
        index = cast("ConcurrentStableDict[str, str]", snapshot.get("task_index"))
        assert dict(index) == {"101": spiff_task_id}

        decoded = codec.decode(SNAPSHOT_SCHEMA_VERSION, snapshot)

        assert isinstance(decoded.workflow, BpmnWorkflow)
        assert dict(decoded.task_index) == {"101": spiff_task_id}
        assert decoded.workflow.is_completed() is False

    async def test_empty_task_index_allowed(self) -> None:
        """空任务索引合法（完成态实例或仅等待事件实例）。"""
        runtime = SpiffRuntime()
        workflow = runtime.create_workflow(_BPMN)
        codec = SnapshotCodec()
        snapshot = codec.encode(workflow, ConcurrentStableDict())

        decoded = codec.decode(SNAPSHOT_SCHEMA_VERSION, snapshot)

        assert dict(decoded.task_index) == {}
        assert decoded.workflow is not None

    async def test_nonempty_migrations_injected(self) -> None:
        """注入迁移器表后可解码旧结构版本快照。"""
        _codec, snapshot, _task_id = _valid()
        migrations: ConcurrentStableDict[int, SnapshotMigration] = ConcurrentStableDict()
        calls: ConcurrentStableList[int] = ConcurrentStableList()

        def migrate(old: ConcurrentStableDict[str, object]) -> ConcurrentStableDict[str, object]:
            calls.add(1)
            migrated = _copy(old)
            migrated.set("schema_version", 1)
            return migrated

        migrations.set(0, migrate)
        codec = SnapshotCodec(migrations=migrations)

        decoded = codec.decode(0, snapshot)

        assert dict(decoded.task_index) == {"101": _task_id}
        assert calls.to_list() == [1]


class TestMissingAndCorrupt(ServiceUnitCase):
    """缺失 / 损坏分类。"""

    async def test_missing_variants(self) -> None:
        """None / 空映射 / 缺 workflow 均归 missing（60009）。"""
        codec, snapshot, _ = _valid()
        without_workflow = _copy(snapshot)
        without_workflow.delete("workflow")

        for raw in (None, ConcurrentStableDict(), without_workflow):
            with pytest.raises(WorkflowEngineError) as caught:
                codec.decode(1, raw)
            assert caught.value.code == 60009
            assert _reason(caught.value) == SNAPSHOT_REASON_MISSING

    async def test_raw_type_invalid_is_corrupt(self) -> None:
        """顶层类型非映射归 corrupt。"""
        codec, _, _ = _valid()

        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(1, "not-a-mapping")

        assert caught.value.code == 60009
        assert _reason(caught.value) == SNAPSHOT_REASON_CORRUPT

    async def test_snapshot_version_not_int_is_incompatible(self) -> None:
        """列快照版本非整数归 incompatible。"""
        codec, snapshot, _ = _valid()

        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(cast("Any", "1"), snapshot)

        assert _reason(caught.value) == SNAPSHOT_REASON_INCOMPATIBLE

    async def test_higher_snapshot_version_is_incompatible(self) -> None:
        """列快照版本高于当前支持归 incompatible。"""
        codec, snapshot, _ = _valid()

        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(99, snapshot)

        assert _reason(caught.value) == SNAPSHOT_REASON_INCOMPATIBLE

    async def test_missing_migration_is_incompatible(self) -> None:
        """旧版本无迁移器归 incompatible。"""
        codec, snapshot, _ = _valid()

        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(0, snapshot)

        assert _reason(caught.value) == SNAPSHOT_REASON_INCOMPATIBLE

    async def test_migration_wrong_type_is_corrupt(self) -> None:
        """迁移器返回非映射归 corrupt。"""
        _codec, snapshot, _ = _valid()
        migrations: ConcurrentStableDict[int, SnapshotMigration] = ConcurrentStableDict()
        migrations.set(0, cast("SnapshotMigration", lambda _old: ConcurrentStableList()))
        codec = SnapshotCodec(migrations=migrations)

        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(0, snapshot)

        assert _reason(caught.value) == SNAPSHOT_REASON_CORRUPT

    async def test_migration_not_advancing_is_incompatible(self) -> None:
        """迁移器未推进 schema_version 归 incompatible（防死循环）。"""
        _codec, snapshot, _ = _valid()
        migrations: ConcurrentStableDict[int, SnapshotMigration] = ConcurrentStableDict()

        def stuck(old: ConcurrentStableDict[str, object]) -> ConcurrentStableDict[str, object]:
            migrated = _copy(old)
            migrated.set("schema_version", 0)
            return migrated

        migrations.set(0, stuck)
        codec = SnapshotCodec(migrations=migrations)

        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(0, snapshot)

        assert _reason(caught.value) == SNAPSHOT_REASON_INCOMPATIBLE

    async def test_required_field_missing_is_corrupt(self) -> None:
        """必填信封字段缺失归 corrupt。"""
        codec, snapshot, _ = _valid()
        for field in ("schema_version", "spiff_version", "serializer_version", "task_index"):
            broken = _copy(snapshot)
            broken.delete(field)
            with pytest.raises(WorkflowEngineError) as caught:
                codec.decode(1, broken)
            assert _reason(caught.value) == SNAPSHOT_REASON_CORRUPT, field

    async def test_schema_version_invalid_type_and_value(self) -> None:
        """schema_version 类型错误归 corrupt，版本不匹配归 incompatible。"""
        codec, snapshot, _ = _valid()
        bad_type = _copy(snapshot)
        bad_type.set("schema_version", True)
        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(1, bad_type)
        assert _reason(caught.value) == SNAPSHOT_REASON_CORRUPT

        bad_value = _copy(snapshot)
        bad_value.set("schema_version", 2)
        with pytest.raises(WorkflowEngineError) as caught_value:
            codec.decode(1, bad_value)
        assert _reason(caught_value.value) == SNAPSHOT_REASON_INCOMPATIBLE

    async def test_spiff_version_type_and_value(self) -> None:
        """spiff_version 类型错误归 corrupt，不兼容归 incompatible。"""
        codec, snapshot, _ = _valid()
        bad_type = _copy(snapshot)
        bad_type.set("spiff_version", 320)
        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(1, bad_type)
        assert _reason(caught.value) == SNAPSHOT_REASON_CORRUPT

        bad_value = _copy(snapshot)
        bad_value.set("spiff_version", "3.1.0")
        with pytest.raises(WorkflowEngineError) as caught_value:
            codec.decode(1, bad_value)
        assert _reason(caught_value.value) == SNAPSHOT_REASON_INCOMPATIBLE

    async def test_serializer_version_type_and_value(self) -> None:
        """serializer_version 类型错误归 corrupt，不支持版本归 incompatible。"""
        codec, snapshot, _ = _valid()
        bad_type = _copy(snapshot)
        bad_type.set("serializer_version", 15)
        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(1, bad_type)
        assert _reason(caught.value) == SNAPSHOT_REASON_CORRUPT

        bad_value = _copy(snapshot)
        bad_value.set("serializer_version", "9.9")
        with pytest.raises(WorkflowEngineError) as caught_value:
            codec.decode(1, bad_value)
        assert _reason(caught_value.value) == SNAPSHOT_REASON_INCOMPATIBLE

    async def test_workflow_type_invalid_is_corrupt(self) -> None:
        """workflow 字段非映射归 corrupt。"""
        codec, snapshot, _ = _valid()
        broken = _copy(snapshot)
        broken.set("workflow", "not-a-dict")

        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(1, broken)

        assert _reason(caught.value) == SNAPSHOT_REASON_CORRUPT

    async def test_embedded_serializer_version_mismatch(self) -> None:
        """外层与工作流字典内序列化版本不一致归 corrupt。"""
        codec, snapshot, _ = _valid()
        broken = _copy(snapshot)
        workflow = cast("ConcurrentStableDict[str, object]", snapshot.get("workflow"))
        wrong_workflow = _copy(workflow)
        wrong_workflow.set("serializer_version", "9.9")
        broken.set("workflow", wrong_workflow)

        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(1, broken)

        assert _reason(caught.value) == SNAPSHOT_REASON_CORRUPT

    async def test_deserialize_failure_is_corrupt(self) -> None:
        """工作流字典反序列化失败归 corrupt。"""
        codec, snapshot, _ = _valid()
        broken = _copy(snapshot)
        workflow = cast("ConcurrentStableDict[str, object]", snapshot.get("workflow"))
        bad_workflow = _copy(workflow)
        bad_workflow.set("tasks", "bad-tasks")
        broken.set("workflow", bad_workflow)

        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(1, broken)

        assert _reason(caught.value) == SNAPSHOT_REASON_CORRUPT

    async def test_restored_not_workflow_is_corrupt(self) -> None:
        """反序列化结果非 BpmnWorkflow 归 corrupt（保护性分支）。"""
        codec, snapshot, _ = _valid()
        self.monkeypatch.setattr(
            "bms_workflow.domains.workflow.services.engine.snapshot.build_workflow_serializer",
            lambda: SimpleNamespace(deserialize_json=lambda _payload: object()),
        )

        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(1, snapshot)

        assert _reason(caught.value) == SNAPSHOT_REASON_CORRUPT


class TestTaskIndex(ServiceUnitCase):
    """任务索引校验分支。"""

    async def test_task_index_wrong_type_is_corrupt(self) -> None:
        """任务索引非映射归 corrupt。"""
        codec, snapshot, _ = _valid()
        broken = _copy(snapshot)
        broken.set("task_index", "bad")

        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(1, broken)

        assert _reason(caught.value) == SNAPSHOT_REASON_CORRUPT

    async def test_task_index_entry_type_invalid(self) -> None:
        """索引键 / 值非字符串归 corrupt。"""
        codec, snapshot, _ = _valid()
        broken = _copy(snapshot)
        bad_index: ConcurrentStableDict[Any, Any] = ConcurrentStableDict()
        bad_index.set(1, "not-a-uuid")
        broken.set("task_index", bad_index)

        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(1, broken)

        assert _reason(caught.value) == SNAPSHOT_REASON_CORRUPT

    async def test_task_index_invalid_uuid_is_corrupt(self) -> None:
        """索引值非合法 UUID 归 corrupt。"""
        codec, snapshot, _ = _valid()
        broken = _copy(snapshot)
        bad_index: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        bad_index.set("101", "not-a-uuid")
        broken.set("task_index", bad_index)

        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(1, broken)

        assert _reason(caught.value) == SNAPSHOT_REASON_CORRUPT

    async def test_task_index_uuid_missing_from_workflow(self) -> None:
        """索引 UUID 在恢复的工作流中不存在归 corrupt。"""
        codec, snapshot, _ = _valid()
        broken = _copy(snapshot)
        bad_index: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        bad_index.set("101", "00000000-0000-0000-0000-000000000001")
        broken.set("task_index", bad_index)

        with pytest.raises(WorkflowEngineError) as caught:
            codec.decode(1, broken)

        assert _reason(caught.value) == SNAPSHOT_REASON_CORRUPT
