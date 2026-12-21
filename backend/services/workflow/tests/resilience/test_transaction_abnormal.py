"""事务回滚与异常实例中止恢复语义测试（Kiwi 3585）。

覆盖：实例 / 任务 / 节点 / `wf_record` / 发件箱任一步失败注入整体回滚且释放幂等键；
异常实例人工中止（仅 abnormal、取消待办、跳过 active 节点、保留当前节点 / 快照 / 诊断、
不写记录与事件、重复调用状态错误、幂等回放）；人工恢复（快照重放、已有待办复用不重复建、
缺失待办重新物化、失效任务取消、诊断清除、引擎已完成置 finished 并写完成事件、不重放失败动作）；
恢复期快照损坏 / 超时 / 通用异常 / 审批人解析失败 / 同步异常保持 abnormal 并更新诊断截断 512；
中止 / 恢复并发 CAS 冲突回滚与参数 / 操作人 / 状态错误码。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import ParamError
from bms_core.db.session import DbSession
from bms_core.idempotency.base import IDEMPOTENCY_PAYLOAD_TYPE, IdempotencyStore
from bms_core.lock.memory import MemoryDistributedLock
from bms_core.models.outbox import SysOutbox
from bms_core.outbox.store import SqlOutboxStore
from bms_core.workflow.base import ProcessDefinition, WorkflowAction
from bms_core.workflow.errors import (
    WorkflowDefinitionNotFoundError,
    WorkflowDuplicateSubmissionError,
    WorkflowEngineError,
    WorkflowTaskActionError,
    WorkflowTaskNotFoundError,
)
from bms_workflow.domains.workflow.models.record import WfRecord
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.record import WfRecordRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.services.assignee.errors import ASSIGNEE_REASON_MISSING, AssigneeResolutionError
from bms_workflow.domains.workflow.services.engine.assignee import AssigneeResolver
from bms_workflow.domains.workflow.services.engine.engine_service import WorkflowEngineService
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from tests_support.service_cases import WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3585)

_BPMN_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_BPMN_TAIL = "</bpmn:definitions>"


def _single_xml() -> str:
    """单用户任务流程：only → end。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_single" name="单节点审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="only" name="唯一审批"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="only" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _seq_xml() -> str:
    """顺序两用户任务流程：first → second → end。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_seq" name="两步审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="first" name="第一步"/>'
        '<bpmn:userTask id="second" name="第二步"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


@contextlib.asynccontextmanager
async def _open_session() -> AsyncGenerator[DbSession]:
    """测试用服务会话开启器：按共享租户库开新连接。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


class _SwitchOutbox(SqlOutboxStore):
    """可控发件箱替身：开关打开后入队抛错（验证事务回滚）。"""

    def __init__(self) -> None:
        super().__init__()
        self.fail = False

    async def enqueue(self, session: DbSession, event: Any) -> Any:
        if self.fail:
            raise RuntimeError("outbox down")
        return await super().enqueue(session, event)


class _ReplayStore(IdempotencyStore):
    """轻量幂等替身（中止 / 恢复回放断言）。"""

    auto_register = False

    def __init__(self) -> None:
        self.processing: ConcurrentStableList[str] = ConcurrentStableList()
        self.values: ConcurrentStableDict[str, IDEMPOTENCY_PAYLOAD_TYPE] = ConcurrentStableDict()
        self.saved: ConcurrentStableDict[str, IDEMPOTENCY_PAYLOAD_TYPE] = ConcurrentStableDict()

    async def begin(self, key: str, *, ttl: int = 0) -> bool:
        del ttl
        if key in self.processing or key in self.values:
            return False
        self.processing.add(key)
        return True

    async def load(self, key: str) -> IDEMPOTENCY_PAYLOAD_TYPE | None:
        if key in self.processing:
            return None
        return self.values.get(key)

    async def save(self, key: str, payload: IDEMPOTENCY_PAYLOAD_TYPE, *, ttl: int = 0) -> None:
        del ttl
        self.processing.discard(key)
        self.values.set(key, payload)
        self.saved.set(key, payload)

    async def release(self, key: str) -> None:
        self.processing.discard(key)
        self.values.delete(key)


class _Case(WorkflowDbCase):
    """事务与异常实例服务用例基类。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._runners: ConcurrentStableList[AsyncThreadRunner] = ConcurrentStableList()
        self._token = set_current_user_id(self.user_id())

    async def cleanup_layer(self) -> None:
        reset_current_user_id(self._token)
        for runner in self._runners.to_list():
            await runner.aclose()
        await super().cleanup_layer()

    def _service(
        self,
        *,
        resolver: AssigneeResolver | None = None,
        idempotency: IdempotencyStore | None = None,
        outbox: Any = None,
        timeout_seconds: float = 10.0,
    ) -> WorkflowEngineService:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        return WorkflowEngineService(
            sessions=_open_session,
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=timeout_seconds,
            assignee_resolver=resolver,
            outbox=outbox if outbox is not None else cast("Any", SqlOutboxStore()),
            idempotency=idempotency,
            lock=MemoryDistributedLock(),
        )

    async def _deploy(self, service: WorkflowEngineService, suffix: str, xml: str) -> str:
        key = self.slug(suffix)
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=xml))
        return key

    async def _start(self, service: WorkflowEngineService, key: str, suffix: str, **kwargs: Any) -> int:
        started = await service.start(
            key,
            business_type="test_bill",
            business_id=self.slug(suffix),
            **kwargs,
        )
        return int(started.process_id)

    async def _pending(self, instance_id: int) -> ConcurrentStableList[Any]:
        async with _open_session() as session:
            return await WfTaskRepository(session).list_pending_for_instance(instance_id)

    async def _records(self, instance_id: int) -> ConcurrentStableList[WfRecord]:
        async with _open_session() as session:
            rows = (await session.execute(select(WfRecord).where(WfRecord.instance_id == instance_id))).scalars().all()
            return ConcurrentStableList(rows)

    async def _events(self, instance_id: int) -> ConcurrentStableList[SysOutbox]:
        async with _open_session() as session:
            rows = (
                (
                    await session.execute(
                        select(SysOutbox)
                        .where(SysOutbox.aggregate_key == str(instance_id))
                        .order_by(SysOutbox.id.asc())
                    )
                )
                .scalars()
                .all()
            )
            return ConcurrentStableList(rows)

    async def _force_abnormal(self, instance_id: int, *, reason: str = "engine_error: test") -> None:
        async with _open_session() as session, session.begin():
            now = await self._clock_value()
            await WfInstanceRepository(session).update(
                instance_id,
                status="abnormal",
                abnormal_reason=reason[:512],
                ended_at=now,
            )

    @staticmethod
    async def _clock_value() -> Any:
        from bms_core.models.base import utc_now

        return utc_now()


class TestTransactionRollback(_Case):
    """事务失败注入整体回滚与幂等键释放。"""

    async def test_outbox_record_and_cas_failure_rollback(self) -> None:
        outbox = _SwitchOutbox()
        service = self._service(outbox=outbox)
        key = await self._deploy(service, "tx_outbox", _single_xml())
        instance_id = await self._start(service, key, "biz_tx_outbox")
        task_id = int((await self._pending(instance_id))[0].id)
        async with _open_session() as session:
            before = await WfInstanceRepository(session).get(instance_id)
            assert before is not None
            before_snapshot = ConcurrentStableDict(before.engine_snapshot)

        outbox.fail = True
        with pytest.raises(RuntimeError, match="outbox down"):
            await service.complete_task(str(task_id), action=WorkflowAction.APPROVE, operator_id=self.user_id())
        outbox.fail = False
        async with _open_session() as session:
            after = await WfInstanceRepository(session).get(instance_id)
            task = await WfTaskRepository(session).get(task_id)
            node = (await WfInstanceNodeRepository(session).list_for_instance(instance_id))[0]
            assert after is not None
            assert after.status == "running"
            assert after.engine_snapshot == before_snapshot
            assert task is not None and task.status == "pending"
            assert node.status == "active"
        assert await self._records(instance_id) == ConcurrentStableList()
        events = await self._events(instance_id)
        assert [event.event_type for event in events] == ["wf.instance.started", "wf.task.created"]

        # wf_record 写入失败（唯一约束碰撞）整体回滚。
        async def raise_integrity(_self: object, **_kwargs: object) -> object:
            raise IntegrityError("insert wf_record", {}, Exception("duplicate key"))

        self.monkeypatch.setattr(WfRecordRepository, "record_action", raise_integrity)
        with pytest.raises(WorkflowDuplicateSubmissionError):
            await service.complete_task(str(task_id), action=WorkflowAction.APPROVE, operator_id=self.user_id())
        self.monkeypatch.undo()
        async with _open_session() as session:
            task_after = await WfTaskRepository(session).get(task_id)
            assert task_after is not None and task_after.status == "pending"
        assert await self._records(instance_id) == ConcurrentStableList()

        # 实例 CAS 冲突整体回滚（同意与评论路径）。
        async def false_cas(_self: object, _instance_id: int, _version: int, _values: object) -> bool:
            return False

        self.monkeypatch.setattr(WfInstanceRepository, "cas_update", false_cas)
        with pytest.raises(WorkflowTaskActionError) as cas_conflict:
            await service.complete_task(str(task_id), action=WorkflowAction.APPROVE, operator_id=self.user_id())
        assert cast("dict[str, object]", cas_conflict.value.data).get("reason") == "concurrent_conflict"
        with pytest.raises(WorkflowTaskActionError) as comment_conflict:
            await service.complete_task(
                str(task_id),
                action=WorkflowAction.COMMENT,
                operator_id=self.user_id(),
                comment="评论并发冲突",
            )
        assert cast("dict[str, object]", comment_conflict.value.data).get("reason") == "concurrent_conflict"
        self.monkeypatch.undo()
        async with _open_session() as session:
            task_final = await WfTaskRepository(session).get(task_id)
            node_final = (await WfInstanceNodeRepository(session).list_for_instance(instance_id))[0]
            assert task_final is not None and task_final.status == "pending"
            assert node_final.status == "active"
        assert await self._records(instance_id) == ConcurrentStableList()


class TestAbnormalAbort(_Case):
    """异常实例人工中止语义。"""

    async def test_abort_cancels_pending_skips_active_keeps_diagnosis_and_replays(self) -> None:
        store = _ReplayStore()
        service = self._service(idempotency=store)
        key = await self._deploy(service, "abort_ok", _seq_xml())
        instance_id = await self._start(service, key, "biz_abort_ok")
        first_task = int((await self._pending(instance_id))[0].id)
        await service.complete_task(str(first_task), action=WorkflowAction.APPROVE, operator_id=self.user_id())
        await self._force_abnormal(instance_id, reason="engine_error: 引擎故障")
        async with _open_session() as session:
            before = await WfInstanceRepository(session).get(instance_id)
            assert before is not None
            snapshot_before = ConcurrentStableDict(before.engine_snapshot)
            current_before = (str(before.current_node_id), str(before.current_node_name))
            nodes_before = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert [(str(node.node_id), str(node.status)) for node in nodes_before] == [
                ("first", "done"),
                ("second", "active"),
            ]
        assert len(await self._pending(instance_id)) == 1
        events_before = len(await self._events(instance_id))
        records_before = len(await self._records(instance_id))

        abort_key = self.slug("abort_key")
        aborted = await service.abort_instance(
            str(instance_id),
            operator_id=self.user_id(),
            comment="确认终止",
            idempotency_key=abort_key,
        )
        assert aborted.status == "rejected"
        assert aborted.summary_payload is not None and aborted.summary_payload.get("status") == "rejected"
        async with _open_session() as session:
            after = await WfInstanceRepository(session).get(instance_id)
            nodes_after = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert after is not None
            assert after.status == "rejected" and after.ended_at is not None
            assert str(after.abnormal_reason) == "engine_error: 引擎故障"
            assert (str(after.current_node_id), str(after.current_node_name)) == current_before
            assert after.engine_snapshot == snapshot_before
            assert [(str(node.node_id), str(node.status)) for node in nodes_after] == [
                ("first", "done"),
                ("second", "skipped"),
            ]
        assert await self._pending(instance_id) == ConcurrentStableList()
        assert len(await self._records(instance_id)) == records_before
        assert len(await self._events(instance_id)) == events_before

        replayed = await service.abort_instance(
            str(instance_id),
            operator_id=self.user_id(),
            comment="确认终止",
            idempotency_key=abort_key,
        )
        assert replayed.process_id == aborted.process_id
        assert replayed.summary_payload == aborted.summary_payload
        assert len(store.saved) == 1
        with pytest.raises(WorkflowTaskActionError) as again:
            await service.abort_instance(
                str(instance_id),
                operator_id=self.user_id(),
                idempotency_key=self.slug("abort_key_2"),
            )
        assert cast("dict[str, object]", again.value.data).get("reason") == "state_not_allowed"

        # 校验分支：非法 ID / 实例不存在 / 缺少操作人 / 参数超长 / 非异常状态。
        for bad_id in ("abc", "0"):
            with pytest.raises(WorkflowDefinitionNotFoundError) as invalid:
                await service.abort_instance(bad_id, operator_id=self.user_id())
            assert invalid.value.code == 60001
        with pytest.raises(WorkflowDefinitionNotFoundError) as missing:
            await service.abort_instance("999999999000000001", operator_id=self.user_id())
        assert cast("dict[str, object]", missing.value.data).get("reason") == "instance_not_found"
        with pytest.raises(WorkflowTaskNotFoundError) as no_operator:
            await service.abort_instance(str(instance_id), operator_id=None)
        assert cast("dict[str, object]", no_operator.value.data).get("reason") == "operator_missing"
        with pytest.raises(ParamError) as long_comment:
            await service.abort_instance(str(instance_id), operator_id=self.user_id(), comment="长" * 4001)
        assert long_comment.value.code == 10001
        key_running = await self._deploy(service, "abort_running", _single_xml())
        running_id = await self._start(service, key_running, "biz_abort_running")
        with pytest.raises(WorkflowTaskActionError) as not_abnormal:
            await service.abort_instance(str(running_id), operator_id=self.user_id())
        assert cast("dict[str, object]", not_abnormal.value.data).get("reason") == "state_not_allowed"

    async def test_abort_cas_conflict_rolls_back(self) -> None:
        service = self._service()
        key = await self._deploy(service, "abort_conflict", _single_xml())
        instance_id = await self._start(service, key, "biz_abort_conflict")
        await self._force_abnormal(instance_id)

        async def false_cas(_self: object, _instance_id: int, _version: int, _values: object) -> bool:
            return False

        self.monkeypatch.setattr(WfInstanceRepository, "cas_update", false_cas)
        with pytest.raises(WorkflowTaskActionError) as conflict:
            await service.abort_instance(str(instance_id), operator_id=self.user_id())
        self.monkeypatch.undo()
        assert cast("dict[str, object]", conflict.value.data).get("reason") == "concurrent_conflict"
        async with _open_session() as session:
            after = await WfInstanceRepository(session).get(instance_id)
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            assert after is not None and after.status == "abnormal"
            assert len(tasks) == 1 and tasks[0].status == "pending"


class TestAbnormalResume(_Case):
    """异常实例人工恢复语义：快照重放、待办对齐与失败保持异常。"""

    async def test_resume_reuses_pending_task_clears_diagnosis_and_continues(self) -> None:
        service = self._service()
        key = await self._deploy(service, "resume_ok", _seq_xml())
        instance_id = await self._start(service, key, "biz_resume_ok")
        first_task = int((await self._pending(instance_id))[0].id)
        await service.complete_task(str(first_task), action=WorkflowAction.APPROVE, operator_id=self.user_id())
        second_task = int((await self._pending(instance_id))[0].id)
        await self._force_abnormal(instance_id, reason="corrupt: snapshot broken")
        async with _open_session() as session:
            before = await WfInstanceRepository(session).get(instance_id)
            assert before is not None
            version_before = int(before.version)
        events_before = [event.event_type for event in await self._events(instance_id)]
        records_before = len(await self._records(instance_id))

        resumed = await service.resume_instance(
            str(instance_id),
            operator_id=self.user_id(),
            comment="确认恢复",
        )
        assert resumed.status == "running"
        assert resumed.current_node == "second"
        assert resumed.summary_payload is not None and resumed.summary_payload.get("status") == "running"
        async with _open_session() as session:
            after = await WfInstanceRepository(session).get(instance_id)
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert after is not None
            assert after.status == "running" and after.abnormal_reason is None and after.ended_at is None
            assert int(after.version) == version_before + 1
            assert [int(task.id) for task in tasks] == [second_task]
            assert [(str(node.node_id), str(node.status)) for node in nodes] == [
                ("first", "done"),
                ("second", "active"),
            ]
        assert len(await self._records(instance_id)) == records_before
        assert [event.event_type for event in await self._events(instance_id)] == events_before

        finished = await service.complete_task(
            str(second_task), action=WorkflowAction.APPROVE, operator_id=self.user_id()
        )
        assert finished.status == "finished"

    async def test_resume_rematerializes_missing_task_and_finishes_completed_snapshot(self) -> None:
        service = self._service()
        key = await self._deploy(service, "resume_missing", _single_xml())
        instance_id = await self._start(service, key, "biz_resume_missing")
        old_task = int((await self._pending(instance_id))[0].id)
        async with _open_session() as session:
            old_node = (await WfInstanceNodeRepository(session).list_for_instance(instance_id))[0]
            old_node_id = int(old_node.id)
        await self._force_abnormal(instance_id)
        # 模拟待办丢失：旧任务取消且节点跳过，恢复需按快照重新物化待办。
        async with _open_session() as session, session.begin():
            await WfTaskRepository(session).update(old_task, status="canceled")
            await WfInstanceNodeRepository(session).update(old_node_id, status="skipped")
        resumed = await service.resume_instance(str(instance_id), operator_id=self.user_id())
        assert resumed.status == "running" and resumed.current_node == "only"
        new_tasks = await self._pending(instance_id)
        assert len(new_tasks) == 1 and int(new_tasks[0].id) != old_task
        async with _open_session() as session:
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert any(node.status == "active" and str(node.node_id) == "only" for node in nodes)
            assert any(node.status == "skipped" for node in nodes)

        # 快照已完成场景：异常态恢复重放判定 finished 并写完成事件。
        key_done = await self._deploy(service, "resume_done", _single_xml())
        done_instance = await self._start(service, key_done, "biz_resume_done")
        done_task = int((await self._pending(done_instance))[0].id)
        await service.complete_task(str(done_task), action=WorkflowAction.APPROVE, operator_id=self.user_id())
        await self._force_abnormal(done_instance)
        events_before = len(await self._events(done_instance))
        resumed_done = await service.resume_instance(str(done_instance), operator_id=self.user_id())
        assert resumed_done.status == "finished"
        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(done_instance)
            assert row is not None and row.status == "finished" and row.abnormal_reason is None
        events_after = [event.event_type for event in await self._events(done_instance)]
        assert len(events_after) == events_before + 1 and events_after[-1] == "wf.instance.finished"

    async def test_resume_failures_keep_abnormal_and_validation_branches(self) -> None:
        service = self._service()
        key = await self._deploy(service, "resume_err", _single_xml())
        instance_id = await self._start(service, key, "biz_resume_err")
        await self._force_abnormal(instance_id)

        # 参数与前置校验分支。
        for bad_id in ("abc", "-1"):
            with pytest.raises(WorkflowDefinitionNotFoundError):
                await service.resume_instance(bad_id, operator_id=self.user_id())
        with pytest.raises(WorkflowDefinitionNotFoundError):
            await service.resume_instance("999999999000000001", operator_id=self.user_id())
        with pytest.raises(WorkflowTaskNotFoundError) as no_operator:
            await service.resume_instance(str(instance_id), operator_id=None)
        assert cast("dict[str, object]", no_operator.value.data).get("reason") == "operator_missing"
        with pytest.raises(ParamError):
            await service.resume_instance(str(instance_id), operator_id=self.user_id(), comment="长" * 4001)
        key_running = await self._deploy(service, "resume_running", _single_xml())
        running_id = await self._start(service, key_running, "biz_resume_running")
        with pytest.raises(WorkflowTaskActionError) as not_abnormal:
            await service.resume_instance(str(running_id), operator_id=self.user_id())
        assert cast("dict[str, object]", not_abnormal.value.data).get("reason") == "state_not_allowed"

        # 快照损坏 / 缺失 / 不兼容：保持 abnormal、更新诊断并抛 60009。
        for mutation in ("corrupt", "missing", "incompatible"):
            key_bad = await self._deploy(service, f"resume_bad_{mutation}", _single_xml())
            bad_instance = await self._start(service, key_bad, f"biz_resume_bad_{mutation}")
            await self._force_abnormal(bad_instance)
            async with _open_session() as session, session.begin():
                instance_repo = WfInstanceRepository(session)
                if mutation == "corrupt":
                    row = await instance_repo.get(bad_instance)
                    assert row is not None
                    broken = ConcurrentStableDict(row.engine_snapshot)
                    broken.set("workflow", "bad")
                    await instance_repo.update(bad_instance, engine_snapshot=broken)
                elif mutation == "missing":
                    await instance_repo.update(bad_instance, snapshot_version=1, engine_snapshot=ConcurrentStableDict())
                else:
                    await instance_repo.update(bad_instance, snapshot_version=99)
            with pytest.raises(WorkflowEngineError) as bad_snapshot:
                await service.resume_instance(str(bad_instance), operator_id=self.user_id())
            assert bad_snapshot.value.code == 60009
            async with _open_session() as session:
                row_after = await WfInstanceRepository(session).get(bad_instance)
                assert row_after is not None and row_after.status == "abnormal"
                assert row_after.abnormal_reason is not None and len(str(row_after.abnormal_reason)) <= 512

        # 恢复超时 / 通用异常 / 审批人解析失败 / 同步引擎异常分支。
        error_service = self._service()

        async def raise_timeout(*_args: object, **_kwargs: object) -> object:
            raise WorkflowEngineError("恢复超时", data=ConcurrentStableDict({"reason": "timeout"}))

        self.monkeypatch.setattr(error_service, "_run_resume", raise_timeout)
        with pytest.raises(WorkflowEngineError) as timeout_error:
            await error_service.resume_instance(str(instance_id), operator_id=self.user_id())
        self.monkeypatch.undo()
        assert timeout_error.value.code == 60009

        async def raise_generic(*_args: object, **_kwargs: object) -> object:
            raise ValueError("unexpected")

        self.monkeypatch.setattr(error_service, "_run_resume", raise_generic)
        with pytest.raises(WorkflowEngineError) as generic_error:
            await error_service.resume_instance(str(instance_id), operator_id=self.user_id())
        self.monkeypatch.undo()
        assert generic_error.value.code == 60009

        async def raise_assignee(*_args: object, **_kwargs: object) -> object:
            raise AssigneeResolutionError(ASSIGNEE_REASON_MISSING, "无人可审")

        self.monkeypatch.setattr(error_service, "_resolve_ready_assignees", raise_assignee)
        with pytest.raises(WorkflowEngineError) as assignee_error:
            await error_service.resume_instance(str(instance_id), operator_id=self.user_id())
        self.monkeypatch.undo()
        assert assignee_error.value.code == 60009

        async def raise_sync(*_args: object, **_kwargs: object) -> object:
            raise WorkflowEngineError("同步异常", data=ConcurrentStableDict({"reason": "engine_error"}))

        self.monkeypatch.setattr(error_service, "_sync_ready_tasks", raise_sync)
        with pytest.raises(WorkflowEngineError) as sync_error:
            await error_service.resume_instance(str(instance_id), operator_id=self.user_id())
        self.monkeypatch.undo()
        assert sync_error.value.code == 60009
        async with _open_session() as session:
            final_row = await WfInstanceRepository(session).get(instance_id)
            assert final_row is not None and final_row.status == "abnormal"

        # 并发 CAS 冲突回滚 60004。
        async def false_cas(_self: object, _instance_id: int, _version: int, _values: object) -> bool:
            return False

        self.monkeypatch.setattr(WfInstanceRepository, "cas_update", false_cas)
        with pytest.raises(WorkflowTaskActionError) as cas_conflict:
            await error_service.resume_instance(str(instance_id), operator_id=self.user_id())
        self.monkeypatch.undo()
        assert cast("dict[str, object]", cas_conflict.value.data).get("reason") == "concurrent_conflict"
        async with _open_session() as session:
            after_conflict = await WfInstanceRepository(session).get(instance_id)
            assert after_conflict is not None and after_conflict.status == "abnormal"
