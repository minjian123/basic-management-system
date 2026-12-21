"""幂等回放、并发撮合与锁冲突语义测试（Kiwi 3584）。

覆盖：幂等信封纯函数（构建 / 解析非法 / 匹配 / 投影与摘要还原）；服务层动作与启动的
Redis 信封回放、冲突、处理中、失败释放、提交成功后保存失败兜底、数据库双向兜底与唯一约束
碰撞回放；实例级分布式锁竞争、同任务同键 / 异键真实并发、会签多人并发最后一人推进（不触发
60008）、并行分支顺序推进、转办并发仅一成功、评论并发 CAS 兜底；任务 / 节点条件更新冲突回滚
以及会签部分完成写事务重判分支。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import get_current_tenant, reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import ParamError
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.idempotency.base import IDEMPOTENCY_PAYLOAD_TYPE, IdempotencyStore, build_idempotency_key
from bms_core.lock.base import DEFAULT_LOCK_TTL, DEFAULT_WAIT, BaseDistributedLock
from bms_core.lock.memory import MemoryDistributedLock
from bms_core.models.outbox import SysOutbox
from bms_core.outbox.store import SqlOutboxStore
from bms_core.workflow.base import ProcessDefinition, ProcessInstance, WorkflowAction
from bms_core.workflow.errors import (
    WorkflowDuplicateSubmissionError,
    WorkflowEngineError,
    WorkflowTaskActionError,
)
from bms_workflow.domains.workflow.models.record import WfRecord
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.record import WfRecordRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.services.assignee.clients import PlatformUser, PlatformUserPage
from bms_workflow.domains.workflow.services.engine.assignee import (
    AssigneeResolver,
    AssignmentContext,
    TaskAssignee,
)
from bms_workflow.domains.workflow.services.engine.engine_service import (
    WorkflowEngineService,
    _IdempotencyLease,
)
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from bms_workflow.domains.workflow.services.idempotency.envelope import (
    IDEMPOTENCY_ENVELOPE_SCHEMA,
    OP_ABORT,
    OP_APPROVE,
    OP_COMMENT,
    OP_REJECT,
    OP_RESUME,
    OP_START,
    OP_TRANSFER,
    OP_WITHDRAW,
    OP_WITHDRAW_TASK,
    SCOPE_START,
    SCOPE_TASK,
    build_idempotency_envelope,
    compute_request_fingerprint,
    envelope_matches,
    envelope_to_instance,
    parse_idempotency_envelope,
    projection_from_payload,
    projection_to_payload,
)
from tests_support.service_cases import ServiceUnitCase, WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3584)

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


def _sign_xml(rule: str) -> str:
    """单用户任务会签 / 或签流程。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_sign" name="会签审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="sign" name="审批节点" bms:multiRule="{rule}"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="sign"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="sign" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _parallel_xml() -> str:
    """并行网关两用户任务流程：fork → (a1, b1) → join → end。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_par" name="并行审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:parallelGateway id="fork"/>'
        '<bpmn:userTask id="a1" name="甲分支"/>'
        '<bpmn:userTask id="b1" name="乙分支"/>'
        '<bpmn:parallelGateway id="join"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="fork"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="fork" targetRef="a1"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="fork" targetRef="b1"/>'
        '<bpmn:sequenceFlow id="f4" sourceRef="a1" targetRef="join"/>'
        '<bpmn:sequenceFlow id="f5" sourceRef="b1" targetRef="join"/>'
        '<bpmn:sequenceFlow id="f6" sourceRef="join" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


@contextlib.asynccontextmanager
async def _open_session() -> AsyncGenerator[DbSession]:
    """测试用服务会话开启器：按共享租户库开新连接。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


class _FixedResolver(BaseFrameworkObject):
    """固定审批人解析器。"""

    def __init__(self, assignees: ConcurrentStableList[TaskAssignee]) -> None:
        self.assignees = assignees

    async def resolve(self, context: AssignmentContext) -> ConcurrentStableList[TaskAssignee]:
        del context
        return ConcurrentStableList(self.assignees)


class _UserGateway(BaseFrameworkObject):
    """平台用户查询替身。"""

    def __init__(self, users: ConcurrentStableList[PlatformUser]) -> None:
        self.users = users

    async def query_users(
        self,
        *,
        ids: ConcurrentStableList[int] | None = None,
        status: str | None = None,
        role_id: int | None = None,
        page: int = 1,
        size: int = 200,
    ) -> PlatformUserPage:
        del role_id, page, size
        selected: ConcurrentStableList[PlatformUser] = ConcurrentStableList()
        for user in self.users:
            if ids is not None and user.user_id not in ids:
                continue
            if status is not None and user.status != status:
                continue
            selected.add(user)
        return PlatformUserPage(users=selected, total=len(selected))


class _MemoryIdempotency(IdempotencyStore):
    """进程内幂等存储替身：SET 语义前置占用 + 首次结果保存 / 读取 / 释放。"""

    auto_register = False

    def __init__(self, *, fail_save_once: bool = False) -> None:
        self.processing: ConcurrentStableSet[str] = ConcurrentStableSet()
        self.values: ConcurrentStableDict[str, IDEMPOTENCY_PAYLOAD_TYPE] = ConcurrentStableDict()
        self.begun: ConcurrentStableList[str] = ConcurrentStableList()
        self.released: ConcurrentStableList[str] = ConcurrentStableList()
        self.saved: ConcurrentStableDict[str, IDEMPOTENCY_PAYLOAD_TYPE] = ConcurrentStableDict()
        self.fail_save_once = fail_save_once

    async def begin(self, key: str, *, ttl: int = 0) -> bool:
        del ttl
        self.begun.add(key)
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
        if self.fail_save_once:
            self.fail_save_once = False
            raise RuntimeError("save down")
        self.processing.discard(key)
        self.values.set(key, payload)
        self.saved.set(key, payload)

    async def release(self, key: str) -> None:
        self.released.add(key)
        self.processing.discard(key)
        self.values.delete(key)


class _DenyLock(BaseDistributedLock):
    """锁拒绝替身：立即返回 None（锁竞争映射 60004）。"""

    auto_register = False

    async def acquire(self, key: str, *, ttl: int = DEFAULT_LOCK_TTL, wait: float = DEFAULT_WAIT) -> str | None:
        del key, ttl, wait
        return None

    async def release(self, key: str, token: str) -> bool:
        del key, token
        return False

    async def extend(self, key: str, token: str, *, ttl: int = DEFAULT_LOCK_TTL) -> bool:
        del key, token, ttl
        return False


class _Case(WorkflowDbCase):
    """幂等与并发服务用例基类。"""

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
        gateway: Any = None,
        idempotency: IdempotencyStore | None = None,
        lock: BaseDistributedLock | None = None,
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
            capability_gateway=gateway,
            outbox=outbox if outbox is not None else cast("Any", SqlOutboxStore()),
            idempotency=idempotency,
            lock=lock,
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

    async def _instance(self, instance_id: int) -> Any:
        async with _open_session() as session:
            return await WfInstanceRepository(session).get(instance_id)


class TestEnvelopePure(ServiceUnitCase):
    """幂等信封纯函数：构建 / 解析非法 / 匹配 / 投影与摘要还原。"""

    async def test_build_parse_match_and_projection_roundtrip(self) -> None:
        fields: ConcurrentStableDict[str, object] = ConcurrentStableDict({"a": 1, "b": "x"})
        changed: ConcurrentStableDict[str, object] = ConcurrentStableDict({"a": 2, "b": "x"})
        fingerprint = compute_request_fingerprint(fields)
        assert len(fingerprint) == 64
        assert fingerprint == compute_request_fingerprint(fields)
        assert fingerprint != compute_request_fingerprint(changed)

        projection = ProcessInstance(
            process_id="11",
            definition_key="def",
            business_type="biz",
            business_id="1",
            current_node="n1",
            status="running",
        )
        projection_fields = projection_to_payload(projection)
        summary: ConcurrentStableDict[str, object] = ConcurrentStableDict({"id": "11", "status": "running"})
        payload = build_idempotency_envelope(
            operation=OP_APPROVE,
            scope_kind=SCOPE_TASK,
            scope_id="t1",
            actor_id="7",
            fingerprint=fingerprint,
            result=projection_fields,
            summary=summary,
        )
        parsed = parse_idempotency_envelope(payload)
        assert parsed is not None
        assert parsed.operation == OP_APPROVE
        assert parsed.scope_kind == SCOPE_TASK and parsed.scope_id == "t1"
        assert parsed.actor_id == "7" and parsed.fingerprint == fingerprint
        assert envelope_matches(
            parsed,
            operation=OP_APPROVE,
            scope_kind=SCOPE_TASK,
            scope_id="t1",
            actor_id="7",
            fingerprint=fingerprint,
        )
        assert not envelope_matches(
            parsed,
            operation=OP_START,
            scope_kind=SCOPE_TASK,
            scope_id="t1",
            actor_id="7",
            fingerprint=fingerprint,
        )
        assert not envelope_matches(
            parsed,
            operation=OP_APPROVE,
            scope_kind=SCOPE_START,
            scope_id="t1",
            actor_id="7",
            fingerprint=fingerprint,
        )
        assert not envelope_matches(
            parsed,
            operation=OP_APPROVE,
            scope_kind=SCOPE_TASK,
            scope_id="t2",
            actor_id="7",
            fingerprint=fingerprint,
        )
        assert not envelope_matches(
            parsed,
            operation=OP_APPROVE,
            scope_kind=SCOPE_TASK,
            scope_id="t1",
            actor_id="8",
            fingerprint=fingerprint,
        )
        assert not envelope_matches(
            parsed,
            operation=OP_APPROVE,
            scope_kind=SCOPE_TASK,
            scope_id="t1",
            actor_id="7",
            fingerprint="other",
        )
        restored = envelope_to_instance(parsed)
        assert restored.process_id == "11" and restored.current_node == "n1"
        assert restored.summary_payload == summary

        empty_projection = projection_from_payload(ConcurrentStableDict())
        assert empty_projection == ProcessInstance(process_id="", status="running")
        no_summary = build_idempotency_envelope(
            operation=OP_START,
            scope_kind=SCOPE_START,
            scope_id="biz:1",
            actor_id="",
            fingerprint=fingerprint,
            result=projection_fields,
            summary=None,
        )
        parsed_no_summary = parse_idempotency_envelope(no_summary)
        assert parsed_no_summary is not None and parsed_no_summary.summary is None
        assert envelope_to_instance(parsed_no_summary).summary_payload is None

    async def test_parse_rejects_every_invalid_shape(self) -> None:
        base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "schema": IDEMPOTENCY_ENVELOPE_SCHEMA,
                "operation": OP_APPROVE,
                "scope": ConcurrentStableDict({"kind": SCOPE_TASK, "id": "t1"}),
                "actor_id": "7",
                "fingerprint": "f",
                "result": ConcurrentStableDict({"process_id": "1"}),
                "summary": None,
            }
        )
        assert parse_idempotency_envelope(None) is None
        for key, value in (
            ("schema", "bad"),
            ("operation", 1),
            ("actor_id", None),
            ("fingerprint", 3),
            ("scope", "bad"),
            ("result", "bad"),
            ("summary", "bad"),
        ):
            broken = ConcurrentStableDict(base)
            broken.set(key, value)
            assert parse_idempotency_envelope(broken) is None
        invalid_scopes: ConcurrentStableList[object] = ConcurrentStableList(
            (
                ConcurrentStableDict({"kind": 1, "id": "t1"}),
                ConcurrentStableDict({"kind": SCOPE_TASK, "id": 2}),
            )
        )
        for scope_value in invalid_scopes:
            broken = ConcurrentStableDict(base)
            broken.set("scope", scope_value)
            assert parse_idempotency_envelope(broken) is None
        assert parse_idempotency_envelope(base) is not None


class TestIdempotencyService(_Case):
    """动作 / 启动幂等信封、数据库兜底、碰撞回放与并发撮合。"""

    async def test_action_replay_conflict_release_and_processing(self) -> None:
        store = _MemoryIdempotency()
        service = self._service(idempotency=store, lock=MemoryDistributedLock())
        key = await self._deploy(service, "idem_act", _single_xml())
        instance_id = await self._start(service, key, "biz_idem_act")
        task_id = int((await self._pending(instance_id))[0].id)
        idem_key = self.slug("idem_action")

        first = await service.complete_task(
            str(task_id),
            action=WorkflowAction.APPROVE,
            operator_id=self.user_id(),
            comment="同意",
            idempotency_key=idem_key,
        )
        assert first.status == "finished"
        assert first.summary_payload is not None and first.summary_payload.get("status") == "finished"
        assert len(store.saved) == 1
        cached = next(iter(store.saved.values()))
        assert cached["schema"] == IDEMPOTENCY_ENVELOPE_SCHEMA
        assert cached["operation"] == OP_APPROVE
        records_before = len(await self._records(instance_id))

        replayed = await service.complete_task(
            str(task_id),
            action=WorkflowAction.APPROVE,
            operator_id=self.user_id(),
            comment="同意",
            idempotency_key=idem_key,
        )
        assert replayed.process_id == first.process_id
        assert replayed.summary_payload == first.summary_payload
        assert len(await self._records(instance_id)) == records_before

        with pytest.raises(WorkflowDuplicateSubmissionError) as conflict:
            await service.complete_task(
                str(task_id),
                action=WorkflowAction.APPROVE,
                operator_id=self.user_id(),
                comment="参数不同",
                idempotency_key=idem_key,
            )
        assert conflict.value.code == 60005
        assert cast("dict[str, object]", conflict.value.data).get("reason") == "idempotency_conflict"

        # 提交前失败释放键：同键修正后可重试成功。
        key2 = await self._deploy(service, "idem_act_release", _single_xml())
        instance2 = await self._start(service, key2, "biz_idem_release")
        task2 = int((await self._pending(instance2))[0].id)
        release_key = self.slug("idem_release")
        with pytest.raises(ParamError):
            await service.complete_task(
                str(task2),
                action=WorkflowAction.COMMENT,
                operator_id=self.user_id(),
                idempotency_key=release_key,
            )
        assert len(store.released) >= 1
        retried = await service.complete_task(
            str(task2),
            action=WorkflowAction.COMMENT,
            operator_id=self.user_id(),
            comment="补评",
            idempotency_key=release_key,
        )
        assert retried.status == "running"

        # 处理中占位与损坏缓存信封分别映射 60005。
        key3 = await self._deploy(service, "idem_act_processing", _single_xml())
        instance3 = await self._start(service, key3, "biz_idem_processing")
        task3 = int((await self._pending(instance3))[0].id)
        process_key = self.slug("idem_processing")
        redis_key = build_idempotency_key(key=process_key, tenant=get_current_tenant())
        assert await store.begin(redis_key) is True
        with pytest.raises(WorkflowDuplicateSubmissionError) as processing:
            await service.complete_task(
                str(task3),
                action=WorkflowAction.APPROVE,
                operator_id=self.user_id(),
                idempotency_key=process_key,
            )
        assert cast("dict[str, object]", processing.value.data).get("reason") == "duplicate_submission"
        store.values.set(
            redis_key,
            cast("IDEMPOTENCY_PAYLOAD_TYPE", ConcurrentStableDict({"schema": "broken"})),
        )
        store.processing.discard(redis_key)
        with pytest.raises(WorkflowDuplicateSubmissionError) as broken:
            await service.complete_task(
                str(task3),
                action=WorkflowAction.APPROVE,
                operator_id=self.user_id(),
                idempotency_key=process_key,
            )
        assert cast("dict[str, object]", broken.value.data).get("reason") == "idempotency_conflict"

    async def test_db_fallback_replay_conflicts_and_cross_table(self) -> None:
        service = self._service(lock=MemoryDistributedLock())
        key = await self._deploy(service, "idem_db", _single_xml())
        instance_id = await self._start(service, key, "biz_idem_db")
        task_id = int((await self._pending(instance_id))[0].id)
        idem_key = self.slug("idem_db_key")

        first = await service.complete_task(
            str(task_id),
            action=WorkflowAction.APPROVE,
            operator_id=self.user_id(),
            idempotency_key=idem_key,
        )
        replay = await service.complete_task(
            str(task_id),
            action=WorkflowAction.APPROVE,
            operator_id=self.user_id(),
            idempotency_key=idem_key,
        )
        assert replay.process_id == first.process_id and replay.status == first.status
        assert len(await self._records(instance_id)) == 1

        with pytest.raises(WorkflowDuplicateSubmissionError) as action_conflict:
            await service.complete_task(
                str(task_id),
                action=WorkflowAction.COMMENT,
                operator_id=self.user_id(),
                comment="跨动作",
                idempotency_key=idem_key,
            )
        assert cast("dict[str, object]", action_conflict.value.data).get("reason") == "idempotency_conflict"
        with pytest.raises(WorkflowDuplicateSubmissionError) as actor_conflict:
            await service.complete_task(
                str(task_id),
                action=WorkflowAction.APPROVE,
                operator_id=999999,
                idempotency_key=idem_key,
            )
        assert cast("dict[str, object]", actor_conflict.value.data).get("reason") == "idempotency_conflict"

        # 启动同键跨表撞动作记录：动作键被启动复用即冲突。
        key2 = await self._deploy(service, "idem_cross", _single_xml())
        with pytest.raises(WorkflowDuplicateSubmissionError) as start_conflict:
            await service.start(
                key2,
                business_type="test_bill",
                business_id=self.slug("biz_cross_start"),
                idempotency_key=idem_key,
            )
        assert cast("dict[str, object]", start_conflict.value.data).get("reason") == "idempotency_conflict"

        # 动作同键跨表撞启动幂等键：动作入口双向查询拦截。
        start_key = self.slug("idem_cross_start_key2")
        instance2 = await self._start(service, key2, "biz_cross_start2", idempotency_key=start_key)
        task2 = int((await self._pending(instance2))[0].id)
        with pytest.raises(WorkflowDuplicateSubmissionError) as action_start_conflict:
            await service.complete_task(
                str(task2),
                action=WorkflowAction.APPROVE,
                operator_id=self.user_id(),
                idempotency_key=start_key,
            )
        assert cast("dict[str, object]", action_start_conflict.value.data).get("reason") == "idempotency_conflict"

    async def test_start_envelope_conflict_and_invalid_keys(self) -> None:
        store = _MemoryIdempotency()
        service = self._service(idempotency=store, lock=MemoryDistributedLock())
        key = await self._deploy(service, "idem_start", _single_xml())
        start_key = self.slug("idem_start_key")
        first = await service.start(
            key,
            business_type="test_bill",
            business_id=self.slug("biz_start_replay"),
            idempotency_key=start_key,
        )
        cached = next(iter(store.saved.values()))
        assert cached["operation"] == OP_START
        replayed = await service.start(
            key,
            business_type="test_bill",
            business_id=self.slug("biz_start_replay"),
            idempotency_key=start_key,
        )
        assert replayed.process_id == first.process_id and replayed.summary_payload == first.summary_payload
        with pytest.raises(WorkflowDuplicateSubmissionError) as mismatch:
            await service.start(
                key,
                business_type="test_bill",
                business_id=self.slug("biz_start_other"),
                idempotency_key=start_key,
            )
        assert cast("dict[str, object]", mismatch.value.data).get("reason") == "idempotency_conflict"
        corrupt_key = self.slug("idem_start_corrupt")
        redis_key = build_idempotency_key(key=corrupt_key, tenant=get_current_tenant())
        store.values.set(
            redis_key,
            cast("IDEMPOTENCY_PAYLOAD_TYPE", ConcurrentStableDict({"schema": "broken"})),
        )
        with pytest.raises(WorkflowDuplicateSubmissionError) as corrupt:
            await service.start(
                key,
                business_type="test_bill",
                business_id=self.slug("biz_start_corrupt"),
                idempotency_key=corrupt_key,
            )
        assert cast("dict[str, object]", corrupt.value.data).get("reason") == "idempotency_conflict"

        for bad_key in ("   ", "k" * 129):
            with pytest.raises(ParamError) as invalid:
                await service.start(
                    key,
                    business_type="test_bill",
                    business_id=self.slug("biz_start_bad_key"),
                    idempotency_key=bad_key,
                )
            assert invalid.value.code == 10001
            assert cast("dict[str, object]", invalid.value.data).get("reason") == "idempotency_key_invalid"
        with pytest.raises(ParamError) as action_invalid:
            await service.complete_task("1", action=WorkflowAction.APPROVE, idempotency_key=" ")
        assert action_invalid.value.code == 10001

    async def test_save_failure_releases_key_and_collision_replay(self) -> None:
        store = _MemoryIdempotency(fail_save_once=True)
        service = self._service(idempotency=store, lock=MemoryDistributedLock())
        key = await self._deploy(service, "idem_save_fail", _single_xml())
        instance_id = await self._start(service, key, "biz_save_fail")
        task_id = int((await self._pending(instance_id))[0].id)
        idem_key = self.slug("idem_save_once")
        with pytest.raises(RuntimeError, match="save down"):
            await service.complete_task(
                str(task_id),
                action=WorkflowAction.APPROVE,
                operator_id=self.user_id(),
                idempotency_key=idem_key,
            )
        assert len(store.released) >= 1
        recovered = await service.complete_task(
            str(task_id),
            action=WorkflowAction.APPROVE,
            operator_id=self.user_id(),
            idempotency_key=idem_key,
        )
        assert recovered.status == "finished"
        assert len(await self._records(instance_id)) == 1

        # 唯一约束碰撞回滚后命中既有记录 → 回放成功（覆盖碰撞回放分支）。
        key2 = await self._deploy(service, "idem_collision_replay", _single_xml())
        instance2 = await self._start(service, key2, "biz_collision_replay")
        task2 = int((await self._pending(instance2))[0].id)
        collision_key = self.slug("idem_collision")
        replay_instance = ProcessInstance(
            process_id=str(instance2),
            definition_key=key2,
            business_type="test_bill",
            business_id=self.slug("biz_collision_replay"),
            current_node="only",
            status="running",
        )
        summary = await service._summary_payload_for(instance2)
        replay_instance = ProcessInstance(
            process_id=replay_instance.process_id,
            definition_key=replay_instance.definition_key,
            business_type=replay_instance.business_type,
            business_id=replay_instance.business_id,
            current_node=replay_instance.current_node,
            status=replay_instance.status,
            summary_payload=summary,
        )
        calls = {"count": 0}

        async def lookup_sequence(**kwargs: object) -> ProcessInstance | None:
            del kwargs
            calls["count"] += 1
            if calls["count"] == 1:
                return None
            return replay_instance

        async def raise_integrity(_self: object, **_kwargs: object) -> object:
            raise IntegrityError("insert wf_record", {}, Exception("duplicate key"))

        self.monkeypatch.setattr(service, "_lookup_db_action_replay", lookup_sequence)
        self.monkeypatch.setattr(WfRecordRepository, "record_action", raise_integrity)
        replayed_collision = await service.complete_task(
            str(task2),
            action=WorkflowAction.APPROVE,
            operator_id=self.user_id(),
            idempotency_key=collision_key,
        )
        self.monkeypatch.undo()
        assert replayed_collision.process_id == str(instance2)
        async with _open_session() as session:
            task_after = await WfTaskRepository(session).get(task2)
            assert task_after is not None and task_after.status == "pending"
        assert await self._records(instance2) == ConcurrentStableList()

    async def test_concurrent_same_task_same_key_and_different_key(self) -> None:
        store = _MemoryIdempotency()
        lock = MemoryDistributedLock()
        service = self._service(idempotency=store, lock=lock)
        key = await self._deploy(service, "conc_task", _single_xml())
        instance_id = await self._start(service, key, "biz_conc_task")
        task_id = int((await self._pending(instance_id))[0].id)
        same_key = self.slug("conc_same")
        results = await asyncio.gather(
            service.complete_task(
                str(task_id),
                action=WorkflowAction.APPROVE,
                operator_id=self.user_id(),
                idempotency_key=same_key,
            ),
            service.complete_task(
                str(task_id),
                action=WorkflowAction.APPROVE,
                operator_id=self.user_id(),
                idempotency_key=same_key,
            ),
            return_exceptions=True,
        )
        successes = [item for item in results if isinstance(item, ProcessInstance)]
        assert len(successes) == 1 and successes[0].status == "finished"
        other = next(item for item in results if not isinstance(item, ProcessInstance))
        if isinstance(other, WorkflowDuplicateSubmissionError):
            assert other.code == 60005
        else:
            assert isinstance(other, ProcessInstance) and other.process_id == successes[0].process_id
        assert len(await self._records(instance_id)) == 1
        assert len(await self._events(instance_id)) == 4

        # 同任务不同幂等键并发：先到成功，后到等锁后 60004 state_not_allowed。
        key2 = await self._deploy(service, "conc_task_diff", _single_xml())
        instance2 = await self._start(service, key2, "biz_conc_task_diff")
        task2 = int((await self._pending(instance2))[0].id)
        results2 = await asyncio.gather(
            service.complete_task(
                str(task2),
                action=WorkflowAction.APPROVE,
                operator_id=self.user_id(),
                idempotency_key=self.slug("conc_diff_a"),
            ),
            service.complete_task(
                str(task2),
                action=WorkflowAction.APPROVE,
                operator_id=self.user_id(),
                idempotency_key=self.slug("conc_diff_b"),
            ),
            return_exceptions=True,
        )
        ok_count = sum(1 for item in results2 if isinstance(item, ProcessInstance))
        errors = [item for item in results2 if isinstance(item, WorkflowTaskActionError)]
        assert ok_count == 1 and len(errors) == 1
        assert cast("dict[str, object]", errors[0].data).get("reason") == "state_not_allowed"
        assert len(await self._records(instance2)) == 1

    async def test_concurrent_countersign_parallel_and_transfer(self) -> None:
        lock = MemoryDistributedLock()
        resolver = _FixedResolver(ConcurrentStableList((TaskAssignee(1001, "甲"), TaskAssignee(1002, "乙"))))
        service = self._service(resolver=resolver, lock=lock)
        key = await self._deploy(service, "conc_sign", _sign_xml("all"))
        instance_id = await self._start(service, key, "biz_conc_sign")
        tasks = await self._pending(instance_id)
        results = await asyncio.gather(
            service.complete_task(
                str(int(tasks[0].id)),
                action=WorkflowAction.APPROVE,
                operator_id=1001,
                idempotency_key=self.slug("sign_a"),
            ),
            service.complete_task(
                str(int(tasks[1].id)),
                action=WorkflowAction.APPROVE,
                operator_id=1002,
                idempotency_key=self.slug("sign_b"),
            ),
            return_exceptions=True,
        )
        assert all(isinstance(item, ProcessInstance) for item in results)
        assert sorted(cast("ProcessInstance", item).status for item in results) == ["finished", "running"]
        async with _open_session() as session:
            node = (await WfInstanceNodeRepository(session).list_for_instance(instance_id))[0]
            assert (node.status, int(node.signed_done), int(node.signed_total)) == ("done", 2, 2)
        assert len(await self._records(instance_id)) == 2
        events = await self._events(instance_id)
        assert [event.event_type for event in events] == [
            "wf.instance.started",
            "wf.task.created",
            "wf.task.created",
            "wf.task.completed",
            "wf.task.completed",
            "wf.instance.finished",
        ]

        # 并行分支顺序串行推进，最终汇聚完成，快照不丢更新。
        default_service = self._service(lock=lock)
        key_par = await self._deploy(default_service, "conc_parallel", _parallel_xml())
        instance_par = await self._start(default_service, key_par, "biz_conc_parallel")
        par_tasks = await self._pending(instance_par)
        assert len(par_tasks) == 2
        par_results = await asyncio.gather(
            default_service.complete_task(
                str(int(par_tasks[0].id)),
                action=WorkflowAction.APPROVE,
                operator_id=self.user_id(),
                idempotency_key=self.slug("par_a"),
            ),
            default_service.complete_task(
                str(int(par_tasks[1].id)),
                action=WorkflowAction.APPROVE,
                operator_id=self.user_id(),
                idempotency_key=self.slug("par_b"),
            ),
            return_exceptions=True,
        )
        assert all(isinstance(item, ProcessInstance) for item in par_results)
        assert sorted(cast("ProcessInstance", item).status for item in par_results) == ["finished", "running"]
        assert len(await self._records(instance_par)) == 2

        # 并发转办同一待办仅一成功，另一等锁后 60004 state_not_allowed。
        target = PlatformUser(user_id=self.user_id() + 1, name="目标审批人", status="enabled")
        gateway = _UserGateway(ConcurrentStableList((target,)))
        transfer_service = self._service(gateway=gateway, lock=lock)
        key_tr = await self._deploy(transfer_service, "conc_transfer", _single_xml())
        instance_tr = await self._start(transfer_service, key_tr, "biz_conc_transfer")
        task_tr = int((await self._pending(instance_tr))[0].id)
        tr_results = await asyncio.gather(
            transfer_service.transfer_task(
                str(task_tr),
                target_user_id=target.user_id,
                operator_id=self.user_id(),
                idempotency_key=self.slug("tr_a"),
            ),
            transfer_service.transfer_task(
                str(task_tr),
                target_user_id=target.user_id,
                operator_id=self.user_id(),
                idempotency_key=self.slug("tr_b"),
            ),
            return_exceptions=True,
        )
        assert sum(1 for item in tr_results if isinstance(item, ProcessInstance)) == 1
        tr_errors = [item for item in tr_results if isinstance(item, WorkflowTaskActionError)]
        assert len(tr_errors) == 1
        assert cast("dict[str, object]", tr_errors[0].data).get("reason") == "state_not_allowed"
        assert len(await self._records(instance_tr)) == 1
        assert len(await self._pending(instance_tr)) == 1

    async def test_lock_denied_conditional_update_conflicts_and_helpers(self) -> None:
        store = _MemoryIdempotency()
        setup_service = self._service(lock=MemoryDistributedLock())
        key = await self._deploy(setup_service, "lock_deny", _single_xml())
        instance_id = await self._start(setup_service, key, "biz_lock_deny")
        task_id = int((await self._pending(instance_id))[0].id)
        deny_service = self._service(idempotency=store, lock=_DenyLock())
        with pytest.raises(WorkflowTaskActionError) as denied:
            await deny_service.complete_task(
                str(task_id),
                action=WorkflowAction.APPROVE,
                operator_id=self.user_id(),
                idempotency_key=self.slug("lock_denied"),
            )
        assert cast("dict[str, object]", denied.value.data).get("reason") == "concurrent_conflict"
        assert len(store.released) >= 1

        service = self._service(lock=MemoryDistributedLock())

        async def false_task_update(_self: object, _task_id: int, *, values: object) -> bool:
            del values
            return False

        self.monkeypatch.setattr(WfTaskRepository, "update_if_pending", false_task_update)
        with pytest.raises(WorkflowTaskActionError) as task_conflict:
            await service.complete_task(str(task_id), action=WorkflowAction.APPROVE, operator_id=self.user_id())
        assert cast("dict[str, object]", task_conflict.value.data).get("reason") == "concurrent_conflict"
        self.monkeypatch.undo()
        assert len(await self._records(instance_id)) == 0

        async def false_node_update(_self: object, _node_id: int, *, values: object) -> bool:
            del values
            return False

        self.monkeypatch.setattr(WfInstanceNodeRepository, "update_if_active", false_node_update)
        with pytest.raises(WorkflowTaskActionError) as node_conflict:
            await service.complete_task(str(task_id), action=WorkflowAction.APPROVE, operator_id=self.user_id())
        assert cast("dict[str, object]", node_conflict.value.data).get("reason") == "concurrent_conflict"
        self.monkeypatch.undo()
        async with _open_session() as session:
            task_after = await WfTaskRepository(session).get(task_id)
            node_after = (await WfInstanceNodeRepository(session).list_for_instance(instance_id))[0]
            assert task_after is not None and task_after.status == "pending"
            assert node_after.status == "active"

        # 会签部分完成写事务内已无其他待办分支：拒绝并回滚（由最后一人路径推进）。
        resolver = _FixedResolver(ConcurrentStableList((TaskAssignee(1001), TaskAssignee(1002))))
        sign_service = self._service(resolver=resolver, lock=MemoryDistributedLock())
        key_sign = await self._deploy(sign_service, "partial_recheck", _sign_xml("all"))
        sign_instance = await self._start(sign_service, key_sign, "biz_partial_recheck")
        sign_tasks = await self._pending(sign_instance)
        target_task = int(sign_tasks[0].id)
        peer_task = int(sign_tasks[1].id)
        async with _open_session() as session, session.begin():
            await WfTaskRepository(session).update(peer_task, status="done")
        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(sign_instance)
            node_row = (await WfInstanceNodeRepository(session).list_for_instance(sign_instance))[0]
            assert row is not None
            instance_version = int(row.version)
            definition_version = int(row.definition_version)
            node_instance_id = int(node_row.id)
        with pytest.raises(WorkflowTaskActionError) as recheck:
            await sign_service._complete_partial_countersign(
                task_id=target_task,
                instance_id=sign_instance,
                instance_version=instance_version,
                instance_status="running",
                definition_key=key_sign,
                definition_version=definition_version,
                business_type="test_bill",
                business_id=self.slug("biz_partial_recheck"),
                current_node_id="sign",
                task_node_instance_id=node_instance_id,
                task_node_id="sign",
                task_node_name="审批节点",
                task_assignee_id=1001,
                task_assignee_name="甲",
                comment=None,
                attachments=ConcurrentStableList(),
                variables=ConcurrentStableDict(),
                idempotency_key=None,
                started=0.0,
            )
        assert cast("dict[str, object]", recheck.value.data).get("reason") == "concurrent_conflict"

        # 记录匹配辅助分支（任务 / 实例范围 / 操作人 / 动作）。
        matching_task = SimpleNamespace(action="approve", task_id=10, instance_id=20, assignee_id=1001)
        assert (
            service._record_matches(
                cast("Any", matching_task), record_action="approve", scope_kind=SCOPE_TASK, scope_id="10", actor_id=1001
            )
            is True
        )
        assert (
            service._record_matches(
                cast("Any", matching_task), record_action="approve", scope_kind=SCOPE_TASK, scope_id="10", actor_id=None
            )
            is True
        )
        assert (
            service._record_matches(
                cast("Any", matching_task), record_action="reject", scope_kind=SCOPE_TASK, scope_id="10", actor_id=1001
            )
            is False
        )
        assert (
            service._record_matches(
                cast("Any", matching_task), record_action="approve", scope_kind=SCOPE_TASK, scope_id="11", actor_id=1001
            )
            is False
        )
        assert (
            service._record_matches(
                cast("Any", SimpleNamespace(action="withdraw", task_id=None, instance_id=20, assignee_id=1001)),
                record_action="withdraw",
                scope_kind="instance",
                scope_id="20",
                actor_id=1001,
            )
            is True
        )
        assert (
            service._record_matches(
                cast("Any", SimpleNamespace(action="withdraw", task_id=10, instance_id=20, assignee_id=1001)),
                record_action="withdraw",
                scope_kind="instance",
                scope_id="20",
                actor_id=1001,
            )
            is False
        )
        assert (
            service._record_matches(
                cast("Any", SimpleNamespace(action="withdraw", task_id=None, instance_id=20, assignee_id=1001)),
                record_action="withdraw",
                scope_kind="instance",
                scope_id="21",
                actor_id=1001,
            )
            is False
        )
        assert (
            service._record_matches(
                cast("Any", matching_task),
                record_action="approve",
                scope_kind=SCOPE_TASK,
                scope_id="10",
                actor_id=999,
            )
            is False
        )

        # 信封解析 / 回放辅助直接分支：非法参数与无匹配记录抛 60005。
        with pytest.raises(WorkflowDuplicateSubmissionError):
            await service._replay_after_record_collision(
                cast(
                    "Any",
                    SimpleNamespace(
                        operation="approve",
                        scope_kind=SCOPE_TASK,
                        scope_id="999999999000000001",
                        actor_id=None,
                        db_key=self.slug("missing_collision_key"),
                    ),
                )
            )
        with pytest.raises(ParamError):
            await service.complete_task("1", action=WorkflowAction.APPROVE, idempotency_key="k" * 129)

    async def test_helper_branches_withdraw_collision_and_transfer_cas(self) -> None:
        """摘要无法解析 / 记录动作映射 / 兜底实例缺失 / 撤回碰撞 / 转办 CAS 冲突分支。"""
        service = self._service(lock=MemoryDistributedLock())
        lease = _IdempotencyLease(
            operation=OP_APPROVE,
            scope_kind=SCOPE_TASK,
            scope_id="1",
            actor_key="",
            actor_id=None,
            fingerprint="f",
            db_key="k",
            redis_key=None,
            acquired=False,
        )
        empty = await service._finish_idempotency(lease, ProcessInstance(process_id="not-a-number", status="running"))
        assert empty.summary_payload is None
        mapping = (
            (OP_APPROVE, "approve"),
            (OP_REJECT, "reject"),
            (OP_COMMENT, "comment"),
            (OP_TRANSFER, "transfer"),
            (OP_WITHDRAW, "withdraw"),
            (OP_WITHDRAW_TASK, "withdraw"),
            (OP_START, None),
            (OP_ABORT, None),
            (OP_RESUME, None),
        )
        for operation, expected in mapping:
            assert service._record_action_for_operation(operation) == expected

        key = await self._deploy(service, "lookup_missing_inst", _single_xml())
        instance_id = await self._start(service, key, "biz_lookup_missing")
        task_id = int((await self._pending(instance_id))[0].id)
        action_key = self.slug("lookup_existing")
        await service.complete_task(
            str(task_id),
            action=WorkflowAction.APPROVE,
            operator_id=self.user_id(),
            idempotency_key=action_key,
        )

        async def missing_instance_get(_repo: object, _instance_id: int) -> object:
            return None

        self.monkeypatch.setattr(WfInstanceRepository, "get", missing_instance_get)
        looked = await service._lookup_db_action_replay(
            operation=OP_APPROVE,
            scope_kind=SCOPE_TASK,
            scope_id=str(task_id),
            actor_id=self.user_id(),
            record_action="approve",
            db_key=action_key,
        )
        self.monkeypatch.undo()
        assert looked is None

        # 撤回实例记录写入唯一约束碰撞 → 回滚后数据库兜底无匹配记录报 60005。
        key_wd = await self._deploy(service, "withdraw_collision", _single_xml())
        instance_wd = await self._start(service, key_wd, "biz_withdraw_collision")

        async def raise_integrity(_self: object, **_kwargs: object) -> object:
            raise IntegrityError("insert wf_record", {}, Exception("duplicate key"))

        self.monkeypatch.setattr(WfRecordRepository, "record_action", raise_integrity)
        with pytest.raises(WorkflowDuplicateSubmissionError):
            await service.withdraw_instance(
                str(instance_wd),
                operator_id=self.user_id(),
                idempotency_key=self.slug("withdraw_collision"),
            )
        self.monkeypatch.undo()
        async with _open_session() as session:
            row_wd = await WfInstanceRepository(session).get(instance_wd)
            assert row_wd is not None and row_wd.status == "running"
            assert len(await WfTaskRepository(session).list_pending_for_instance(instance_wd)) == 1
        assert await self._records(instance_wd) == ConcurrentStableList()

        # 转办实例 CAS 冲突整体回滚。
        target = PlatformUser(user_id=self.user_id() + 1, name="目标审批人", status="enabled")
        gateway = _UserGateway(ConcurrentStableList((target,)))
        transfer_service = self._service(gateway=gateway, lock=MemoryDistributedLock())
        key_tr = await self._deploy(transfer_service, "transfer_cas", _single_xml())
        instance_tr = await self._start(transfer_service, key_tr, "biz_transfer_cas")
        task_tr = int((await self._pending(instance_tr))[0].id)

        async def false_cas(*_args: object, **_kwargs: object) -> bool:
            return False

        self.monkeypatch.setattr(WfInstanceRepository, "cas_update", false_cas)
        with pytest.raises(WorkflowTaskActionError) as cas_conflict:
            await transfer_service.transfer_task(
                str(task_tr),
                target_user_id=target.user_id,
                operator_id=self.user_id(),
            )
        self.monkeypatch.undo()
        assert cast("dict[str, object]", cas_conflict.value.data).get("reason") == "concurrent_conflict"
        async with _open_session() as session:
            task_after = await WfTaskRepository(session).get(task_tr)
            node_after = (await WfInstanceNodeRepository(session).list_for_instance(instance_tr))[0]
            assert task_after is not None and task_after.status == "pending"
            assert node_after.status == "active"
        assert await self._records(instance_tr) == ConcurrentStableList()


class TestEngineImportGuard(ServiceUnitCase):
    """保证测试模块不依赖未引用引擎错误符号（导入整洁）。"""

    async def test_error_symbol_available(self) -> None:
        assert WorkflowEngineError is not None
