"""流程实例启动、版本固定与节点推进服务测试（Kiwi 3574）。

覆盖：
- 启动取最新已发布版本并固定、业务单据 / 发起人绑定、启动变量按 `bms:variables` schema 校验；
- 9 项内置上下文预分配实例 ID 注入与推进期 current_node_* 更新、快照保留；
- 启动幂等（Redis 存储前置去重 / 首次结果回放 / 失败释放 / 唯一约束键冲突）与活跃实例查重；
- 流转与发件箱同事务（wf.instance.started / wf.instance.finished）、异常回滚无残留；
- 状态机合法迁移常量与终态保护；在途实例版本固定（发布 v2 后旧实例按 v1 推进）；
- 业务单据反查仓储方法。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
import math
from collections.abc import AsyncGenerator, Generator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.idempotency.base import IDEMPOTENCY_PAYLOAD_TYPE, IdempotencyStore
from bms_core.lock.base import DEFAULT_LOCK_TTL, DEFAULT_WAIT, BaseDistributedLock
from bms_core.lock.null import NullDistributedLock
from bms_core.models.outbox import SysOutbox
from bms_core.outbox.base import BaseOutboxStore
from bms_core.outbox.store import SqlOutboxStore
from bms_core.workflow.base import (
    ProcessDefinition,
    WorkflowAction,
    is_valid_workflow_transition,
)
from bms_core.workflow.errors import (
    WorkflowDefinitionNotFoundError,
    WorkflowDuplicateSubmissionError,
    WorkflowInstanceStartError,
    WorkflowTaskActionError,
)
from bms_workflow.domains.workflow.models.instance import WfInstance
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.services.engine import engine_service as engine_service_module
from bms_workflow.domains.workflow.services.engine.engine_service import WorkflowEngineService
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from bms_workflow.domains.workflow.services.expression.schema import (
    ExpressionType,
    VariableSchema,
    validate_variable_values,
)
from bms_workflow.domains.workflow.services.expression.xml_schema import extract_schema_from_xml
from tests_support.service_cases import ServiceUnitCase, WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3574)

_BPMN_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_BPMN_TAIL = "</bpmn:definitions>"


def _seq_xml(name: str = "请假审批", *, process_id: str = "p_seq") -> str:
    """顺序两用户任务流程：first → second → end。"""
    return (
        _BPMN_HEAD + f'<bpmn:process id="{process_id}" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="first" name="第一步"/>'
        '<bpmn:userTask id="second" name="第二步"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _single_xml(name: str = "单节点", *, process_id: str = "p_single", node_id: str = "only") -> str:
    """单用户任务流程：only → end。"""
    return (
        _BPMN_HEAD + f'<bpmn:process id="{process_id}" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="{node_id}" name="唯一审批"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="only" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _empty_xml() -> str:
    """无用户任务流程：启动即完成。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_empty" name="空流程" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _variable_xml() -> str:
    """带 bms:variables 与脚本任务的流程：启动期内置上下文可求值。"""
    variables = (
        '{"amount":"number","vip":"boolean","order":{"type":"object","fields":{"dept":"string"}},'
        '"seen_instance":"string","raw":"any"}'
    )
    return (
        _BPMN_HEAD + f'<bpmn:process id="p_vars" name="变量流程" isExecutable="true" bms:variables=\'{variables}\'>'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:scriptTask id="prep" name="准备">'
        "<bpmn:script>seen_instance = instance_id</bpmn:script>"
        "</bpmn:scriptTask>"
        '<bpmn:userTask id="first" name="审批"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="prep"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="prep" targetRef="first"/>'
        '<bpmn:sequenceFlow id="c" sourceRef="first" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _bad_variable_declaration_xml() -> str:
    """bms:variables 声明非法的定义（存量异常定义启动校验）。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_badvars" name="非法声明" isExecutable="true" bms:variables="{bad">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="first" name="审批"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="first" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _current_node_gateway_xml() -> str:
    """first 完成后按内置上下文 current_node_id 条件路由到 second。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_ctx" name="上下文路由" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="first" name="第一步"/>'
        '<bpmn:exclusiveGateway id="gw" default="flow_other"/>'
        '<bpmn:userTask id="second" name="第二步"/>'
        '<bpmn:userTask id="other" name="其他"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="first" targetRef="gw"/>'
        '<bpmn:sequenceFlow id="flow_second" sourceRef="gw" targetRef="second">'
        '<bpmn:conditionExpression xsi:type="bpmn:tFormalExpression" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">current_node_id == "first"</bpmn:conditionExpression>'
        "</bpmn:sequenceFlow>"
        '<bpmn:sequenceFlow id="flow_other" sourceRef="gw" targetRef="other"/>'
        '<bpmn:sequenceFlow id="c" sourceRef="second" targetRef="end"/>'
        '<bpmn:sequenceFlow id="d" sourceRef="other" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


@contextlib.asynccontextmanager
async def _open_session() -> AsyncGenerator[DbSession]:
    """测试用服务会话开启器：按共享租户库开新连接。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


@contextlib.contextmanager
def _as_user(user_id: int | None) -> Generator[None]:
    """在当前用户上下文内执行测试步骤。"""
    token = set_current_user_id(user_id)
    try:
        yield
    finally:
        reset_current_user_id(token)


class _MemoryIdempotency(IdempotencyStore):
    """内存幂等存储替身：记录 begin/load/save/release 与首次结果载荷。"""

    auto_register = False

    def __init__(self, *, begin: bool = True, cached: ConcurrentStableDict[str, object] | None = None) -> None:
        self._begin = begin
        self._cached = cached
        self.begun: ConcurrentStableList[str] = ConcurrentStableList()
        self.released: ConcurrentStableList[str] = ConcurrentStableList()
        self.saved: ConcurrentStableDict[str, object] = ConcurrentStableDict()

    async def begin(self, key: str, *, ttl: int = 0) -> bool:
        del ttl
        self.begun.add(key)
        return self._begin

    async def load(self, key: str) -> IDEMPOTENCY_PAYLOAD_TYPE | None:
        del key
        return None if self._cached is None else dict(self._cached)

    async def save(self, key: str, payload: IDEMPOTENCY_PAYLOAD_TYPE, *, ttl: int = 0) -> None:
        del ttl
        self.saved.set(key, payload)

    async def release(self, key: str) -> None:
        self.released.add(key)


class _ReleaseFailingIdempotency(_MemoryIdempotency):
    """幂等存储替身：释放失败（验证失败释放异常不掩盖原始业务异常）。"""

    async def release(self, key: str) -> None:
        self.released.add(key)
        raise RuntimeError("redis release down")


class _FailingLock(BaseDistributedLock):
    """锁拒绝替身：获取返回 None（最多等待立刻失败 → ConcurrentConflictError）。"""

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


class _RecordingOutbox(SqlOutboxStore):
    """真实 SQL 发件箱替身（同事务落库，可断言事件与回滚）。"""


class _InstanceCase(WorkflowDbCase):
    """流程实例服务用例基类：独立会话、线程池清理与固定用户上下文。"""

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
        runtime: SpiffRuntime | None = None,
        codec: SnapshotCodec | None = None,
        timeout_seconds: float = 10.0,
        outbox: BaseOutboxStore | None = None,
        idempotency: IdempotencyStore | None = None,
        lock: BaseDistributedLock | None = None,
    ) -> WorkflowEngineService:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        return WorkflowEngineService(
            sessions=_open_session,
            runtime=runtime or SpiffRuntime(),
            codec=codec or SnapshotCodec(),
            runner=runner,
            timeout_seconds=timeout_seconds,
            outbox=outbox,
            idempotency=idempotency,
            lock=lock if lock is not None else NullDistributedLock(),
        )

    def _key(self, suffix: str) -> str:
        return self.slug(suffix)

    def _biz(self, suffix: str) -> str:
        return self.slug(f"biz_{suffix}")

    async def _deploy(self, service: WorkflowEngineService, suffix: str, xml: str, *, version: int = 1) -> str:
        key = self._key(suffix)
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=xml, version=version))
        return key

    async def _pending_tasks(self, instance_id: int) -> ConcurrentStableList[Any]:
        async with _open_session() as session:
            return ConcurrentStableList(await WfTaskRepository(session).list_pending_for_instance(instance_id))

    async def _row(self, instance_id: int) -> WfInstance | None:
        async with _open_session() as session:
            return await WfInstanceRepository(session).get(instance_id)

    async def _mutate_instance(self, instance_id: int, **values: object) -> None:
        async with _open_session() as session, session.begin():
            await WfInstanceRepository(session).update(instance_id, **values)

    async def _events(self, aggregate_key: str) -> ConcurrentStableList[SysOutbox]:
        async with _open_session() as session, session.begin():
            rows = (
                (await session.execute(select(SysOutbox).where(SysOutbox.aggregate_key == aggregate_key)))
                .scalars()
                .all()
            )
            return ConcurrentStableList(rows)

    async def _count_instances(self, business_id: str) -> int:
        async with _open_session() as session:
            rows = await WfInstanceRepository(session).list_by_business("test_bill", business_id)
            return len(rows)


class TestStartVariablesAndContext(_InstanceCase):
    """启动变量校验、9 项内置上下文注入与快照 / 当前节点更新。"""

    async def test_start_validates_variables_and_injects_builtins(self) -> None:
        """合法变量通过并注入上下文；脚本任务可读取预分配 instance_id。"""
        service = self._service()
        key = await self._deploy(service, "vars", _variable_xml())
        variables: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        variables.set("amount", 100)
        variables.set("vip", True)
        variables.set("order", ConcurrentStableDict({"dept": "研发"}))
        variables.set("raw", ConcurrentStableList([1, "a", True]))

        with _as_user(self.user_id() + 1):
            started = await service.start(
                key,
                business_type="test_bill",
                business_id=self._biz("vars"),
                variables=variables,
                initiator_name="张三",
            )

        instance_id = int(started.process_id)
        assert started.status == "running" and started.current_node == "first"
        row = await self._row(instance_id)
        assert row is not None
        assert row.initiator_name == "张三"
        assert row.definition_key == key and row.definition_version == 1
        assert row.current_node_id == "first" and row.current_node_name == "审批"
        decoded = SnapshotCodec().decode(int(row.snapshot_version), row.engine_snapshot)
        data = decoded.workflow.data
        assert data["instance_id"] == str(instance_id)
        assert data["business_type"] == "test_bill"
        assert data["business_id"] == self._biz("vars")
        assert data["initiator_id"] == str(self.user_id() + 1)
        assert data["initiator_name"] == "张三"
        assert data["definition_key"] == key
        assert data["definition_version"] == 1
        assert data["current_node_id"] == "first"
        assert data["current_node_name"] == "审批"
        assert data["amount"] == 100 and data["vip"] is True
        ready = [task for task in decoded.workflow.get_tasks() if getattr(task.task_spec, "manual", False)]
        assert len(ready) == 1
        assert ready[0].data["seen_instance"] == str(instance_id)
        assert ready[0].data["current_node_id"] == "first"

    async def test_start_variable_validation_rejects_invalid_values(self) -> None:
        """未声明键 / 类型不符 / 闭合对象未知字段 / 保留名 / 非 JSON 值映射 60002 invalid_variables。"""
        service = self._service()
        key = await self._deploy(service, "varerr", _variable_xml())
        cases: ConcurrentStableList[tuple[ConcurrentStableDict[str, object], str]] = ConcurrentStableList(
            [
                (ConcurrentStableDict({"undeclared": 1}), "undeclared"),
                (ConcurrentStableDict({"amount": True}), "amount"),
                (ConcurrentStableDict({"vip": "yes"}), "vip"),
                (ConcurrentStableDict({"order": ConcurrentStableDict({"dept": "d", "extra": 1})}), "order"),
                (ConcurrentStableDict({"business_type": "x"}), "business_type"),
                (ConcurrentStableDict({"raw": object()}), "raw"),
            ]
        )
        for index, (variables, field) in enumerate(cases):
            with pytest.raises(WorkflowInstanceStartError) as caught:
                await service.start(
                    key,
                    business_type="test_bill",
                    business_id=self._biz(f"varerr_{index}"),
                    variables=variables,
                )
            assert caught.value.code == 60002
            assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == "invalid_variables"
            assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("field") == field
            assert await self._count_instances(self._biz(f"varerr_{index}")) == 0

    async def test_start_without_declaration_accepts_plain_json_and_rejects_bad_schema(self) -> None:
        """无 bms:variables 声明接受任意纯数据对象；声明非法映射 60002 invalid_definition。"""
        service = self._service()
        key = await self._deploy(service, "nodecl", _seq_xml())
        variables: ConcurrentStableDict[str, object] = ConcurrentStableDict({"free": 1, "nested": {"a": [True, None]}})
        started = await service.start(
            key,
            business_type="test_bill",
            business_id=self._biz("nodecl"),
            variables=variables,
        )
        assert started.status == "running"

        bad_key = await self._deploy(service, "baddecl", _bad_variable_declaration_xml())
        with pytest.raises(WorkflowInstanceStartError) as caught:
            await service.start(bad_key, business_type="test_bill", business_id=self._biz("baddecl"))
        assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == "invalid_definition"

    async def test_start_request_validation_and_errors(self) -> None:
        """参数缺失 / 无当前用户 / 非法发起人 / 定义不存在映射对应错误码。"""
        service = self._service()
        with pytest.raises(WorkflowInstanceStartError) as missing:
            await service.start("", business_type="test_bill", business_id=self._biz("p"))
        assert cast("ConcurrentStableDict[str, object]", missing.value.data).get("reason") == "invalid_param"

        with _as_user(None), pytest.raises(WorkflowInstanceStartError) as no_user:
            await service.start(self._key("nou"), business_type="test_bill", business_id=self._biz("u"))
        assert cast("ConcurrentStableDict[str, object]", no_user.value.data).get("reason") == "initiator_missing"

        with pytest.raises(WorkflowInstanceStartError) as bad_user:
            await service.start(
                self._key("badu"),
                business_type="test_bill",
                business_id=self._biz("u2"),
                initiator_id=0,
            )
        assert cast("ConcurrentStableDict[str, object]", bad_user.value.data).get("reason") == "invalid_param"

        with pytest.raises(WorkflowDefinitionNotFoundError) as missing_def:
            await service.start(self._key("missing"), business_type="test_bill", business_id=self._biz("m"))
        assert missing_def.value.code == 60001

    async def test_current_node_context_updates_on_advance(self) -> None:
        """first 完成时网关读到 first；到达 second 后快照 current_node 更新为 second；结束后为空。"""
        service = self._service()
        key = await self._deploy(service, "ctx", _current_node_gateway_xml())
        started = await service.start(key, business_type="test_bill", business_id=self._biz("ctx"))
        instance_id = int(started.process_id)

        first = (await self._pending_tasks(instance_id))[0]
        progressed = await service.complete_task(str(int(first.id)), action=WorkflowAction.APPROVE, variables=None)
        assert progressed.status == "running" and progressed.current_node == "second"
        row = await self._row(instance_id)
        assert row is not None
        decoded = SnapshotCodec().decode(int(row.snapshot_version), row.engine_snapshot)
        assert decoded.workflow.data["current_node_id"] == "second"
        assert decoded.workflow.data["current_node_name"] == "第二步"

        second = (await self._pending_tasks(instance_id))[0]
        finished = await service.complete_task(str(int(second.id)), action=WorkflowAction.APPROVE, variables=None)
        assert finished.status == "finished" and finished.current_node == ""
        row = await self._row(instance_id)
        assert row is not None and row.current_node_id == ""
        decoded = SnapshotCodec().decode(int(row.snapshot_version), row.engine_snapshot)
        assert decoded.workflow.data["current_node_id"] == ""
        assert decoded.workflow.data["current_node_name"] == ""


class TestStartIdempotencyAndDuplicate(_InstanceCase):
    """启动幂等、活跃实例查重与失败释放重试。"""

    async def test_start_idempotency_first_replay_and_release(self) -> None:
        """同幂等键回放首次结果不重复建实例；处理中报 60005；失败释放后同键可重试。"""
        store = _MemoryIdempotency()
        service = self._service(idempotency=store)
        key = await self._deploy(service, "idem", _variable_xml())
        valid_vars: ConcurrentStableDict[str, object] = ConcurrentStableDict({"amount": 1, "vip": False})

        failed_biz = self._biz("idem_fail")
        idem_key = self.slug("idem_key_1")
        with pytest.raises(WorkflowInstanceStartError):
            await service.start(
                key,
                business_type="test_bill",
                business_id=failed_biz,
                variables=ConcurrentStableDict({"amount": "bad"}),
                idempotency_key=idem_key,
            )
        assert len(store.released) == 1
        assert await self._count_instances(failed_biz) == 0

        first = await service.start(
            key,
            business_type="test_bill",
            business_id=self._biz("idem_ok"),
            variables=valid_vars,
            idempotency_key=idem_key,
        )
        assert first.status == "running"
        assert len(store.saved) == 1
        cached_payload = cast("dict[str, object]", store.saved.get(next(iter(store.saved.keys()))))
        assert cached_payload["schema"] == "wf-idem-v1"
        assert cached_payload["operation"] == "start"
        cached_result = cast("dict[str, object]", cached_payload["result"])
        assert cached_result["process_id"] == first.process_id
        assert cached_result["status"] == "running"
        cached_summary = cast("dict[str, object]", cached_payload["summary"])
        assert cached_summary["id"] == first.process_id and cached_summary["status"] == "running"

        replay_store = _MemoryIdempotency(begin=False, cached=ConcurrentStableDict(cached_payload))
        replay_service = self._service(idempotency=replay_store)
        replayed = await replay_service.start(
            key,
            business_type="test_bill",
            business_id=self._biz("idem_ok"),
            variables=valid_vars,
            idempotency_key=idem_key,
        )
        assert replayed.process_id == first.process_id
        assert replayed.current_node == "first"
        assert replayed.summary_payload is not None
        assert replayed.summary_payload.get("id") == first.process_id
        assert await self._count_instances(self._biz("idem_ok")) == 1

        processing_service = self._service(idempotency=_MemoryIdempotency(begin=False, cached=None))
        with pytest.raises(WorkflowDuplicateSubmissionError) as processing:
            await processing_service.start(
                key,
                business_type="test_bill",
                business_id=self._biz("idem_processing"),
                idempotency_key=self.slug("idem_key_2"),
            )
        assert processing.value.code == 60005
        assert cast("ConcurrentStableDict[str, object]", processing.value.data).get("reason") == "duplicate_submission"

    async def test_start_idempotency_key_db_replay_and_conflict(self) -> None:
        """同幂等键（无 Redis 兜底）同业务返回既有投影；异业务 → 60005 idempotency_conflict。"""
        service = self._service()
        key = await self._deploy(service, "idemdb", _seq_xml())
        same_key = self.slug("same_key")
        first = await service.start(
            key,
            business_type="test_bill",
            business_id=self._biz("idemdb_a"),
            idempotency_key=same_key,
        )
        replay = await service.start(
            key,
            business_type="test_bill",
            business_id=self._biz("idemdb_a"),
            idempotency_key=same_key,
        )
        assert replay.process_id == first.process_id
        assert await self._count_instances(self._biz("idemdb_a")) == 1
        with pytest.raises(WorkflowDuplicateSubmissionError) as conflict:
            await service.start(
                key,
                business_type="test_bill",
                business_id=self._biz("idemdb_b"),
                idempotency_key=same_key,
            )
        assert conflict.value.code == 60005
        assert cast("ConcurrentStableDict[str, object]", conflict.value.data).get("reason") == "idempotency_conflict"

    async def test_start_idempotency_release_failure_does_not_mask_business_error(self) -> None:
        """幂等释放自身失败只告警，原始启动校验错误仍上抛。"""
        service = self._service(idempotency=_ReleaseFailingIdempotency())
        key = await self._deploy(service, "releasefail", _variable_xml())
        with pytest.raises(WorkflowInstanceStartError) as caught:
            await service.start(
                key,
                business_type="test_bill",
                business_id=self._biz("releasefail"),
                variables=ConcurrentStableDict({"amount": "bad"}),
                idempotency_key=self.slug("release_key"),
            )
        assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == "invalid_variables"

    async def test_start_integrity_error_fallback_paths(self) -> None:
        """唯一约束冲突回退：短读同键同业务返回既有投影 / 未命中映射 60005 / 查询失败返回 None。"""
        service = self._service()
        key = await self._deploy(service, "integrity", _seq_xml())

        async def fail_create(_repo: object, _instance_id: int, **_values: object) -> object:
            raise IntegrityError("insert", {}, Exception("dup"))

        self.monkeypatch.setattr(WfInstanceRepository, "create_with_id", fail_create)
        biz = self._biz("integrity_none")
        with pytest.raises(WorkflowDuplicateSubmissionError) as conflict:
            await service.start(
                key,
                business_type="test_bill",
                business_id=biz,
                idempotency_key=self.slug("integrity_key_a"),
            )
        assert cast("ConcurrentStableDict[str, object]", conflict.value.data).get("reason") == "idempotency_conflict"

        existing = SimpleNamespace(
            id=123456,
            definition_key=key,
            business_type="test_bill",
            business_id=biz,
            current_node_id="first",
            status="running",
        )

        async def return_existing(_idem_key: str) -> object:
            return existing

        self.monkeypatch.setattr(service, "_find_idempotent_instance", return_existing)
        replayed = await service.start(
            key,
            business_type="test_bill",
            business_id=biz,
            idempotency_key=self.slug("integrity_key_b"),
        )
        assert replayed.process_id == "123456"

        async def fail_lookup(_repo: object, _idem_key: str) -> object:
            raise RuntimeError("lookup down")

        self.monkeypatch.setattr(WfInstanceRepository, "get_by_idempotency_key", fail_lookup)
        fresh = self._service()
        assert await fresh._find_idempotent_instance("any-key") is None

    async def test_start_active_business_duplicate_and_restart_after_terminal(self) -> None:
        """running / abnormal 拒绝重复启动；finished / rejected 后允许重新发起新实例。"""
        service = self._service()
        key = await self._deploy(service, "active", _single_xml())
        biz = self._biz("active")
        started = await service.start(key, business_type="test_bill", business_id=biz)
        instance_id = int(started.process_id)

        with pytest.raises(WorkflowInstanceStartError) as running_dup:
            await service.start(key, business_type="test_bill", business_id=biz)
        assert cast("ConcurrentStableDict[str, object]", running_dup.value.data).get("reason") == "duplicate_running"

        await self._mutate_instance(instance_id, status="abnormal", abnormal_reason="test: abnormal")
        with pytest.raises(WorkflowInstanceStartError) as abnormal_dup:
            await service.start(key, business_type="test_bill", business_id=biz)
        assert cast("ConcurrentStableDict[str, object]", abnormal_dup.value.data).get("reason") == "duplicate_abnormal"

        await self._mutate_instance(instance_id, status="finished")
        restarted = await service.start(key, business_type="test_bill", business_id=biz)
        assert int(restarted.process_id) != instance_id
        second_task = (await self._pending_tasks(int(restarted.process_id)))[0]
        rejected = await service.complete_task(
            str(int(second_task.id)), action=WorkflowAction.REJECT, variables=None, comment="终止流程"
        )
        assert rejected.status == "rejected"
        third = await service.start(key, business_type="test_bill", business_id=biz)
        assert int(third.process_id) not in (instance_id, int(restarted.process_id))

    async def test_start_lock_conflict_maps_60002(self) -> None:
        """分布式锁拒绝映射启动并发冲突 60002 concurrent_conflict，无实例残留。"""
        service = self._service(lock=_FailingLock())
        key = await self._deploy(service, "lockfail", _seq_xml())
        biz = self._biz("lockfail")
        with pytest.raises(WorkflowInstanceStartError) as caught:
            await service.start(key, business_type="test_bill", business_id=biz)
        assert caught.value.code == 60002
        assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == "concurrent_conflict"
        assert await self._count_instances(biz) == 0


class TestStartEventsAndStateMachine(_InstanceCase):
    """发件箱同事务事件、终态 / 状态迁移与业务反查。"""

    async def test_started_and_finished_events_in_same_transaction(self) -> None:
        """运行中启动写 started；空流程启动即完成写 started + finished；完成时写 finished。"""
        service = self._service(outbox=_RecordingOutbox())
        key = await self._deploy(service, "events", _single_xml())
        biz = self._biz("events")
        started = await service.start(key, business_type="test_bill", business_id=biz)
        instance_id = int(started.process_id)
        events = await self._events(str(instance_id))
        assert [event.event_type for event in events] == ["wf.instance.started", "wf.task.created"]
        started_payload = dict(events[0].payload)
        assert started_payload["instance_id"] == str(instance_id)
        assert started_payload["business_type"] == "test_bill" and started_payload["business_id"] == biz
        assert started_payload["definition_key"] == key and started_payload["version"] == "1"
        assert started_payload["initiator"] == str(self.user_id())
        created_payload = dict(events[1].payload)
        assert created_payload["instance_id"] == str(instance_id)
        assert created_payload["node_id"] == "only" and created_payload["approver"] == str(self.user_id())

        task = (await self._pending_tasks(instance_id))[0]
        await service.complete_task(str(int(task.id)), action=WorkflowAction.APPROVE, variables=None)
        events = await self._events(str(instance_id))
        assert [event.event_type for event in events] == [
            "wf.instance.started",
            "wf.task.created",
            "wf.task.completed",
            "wf.instance.finished",
        ]
        completed_payload = dict(events[2].payload)
        assert completed_payload["instance_id"] == str(instance_id)
        assert completed_payload["task_id"] == str(int(task.id))
        assert completed_payload["approver"] == str(self.user_id())
        assert completed_payload["action"] == "approve"
        finished_payload = dict(events[3].payload)
        assert finished_payload["instance_id"] == str(instance_id)
        assert finished_payload["result"] == "finished"
        assert finished_payload["definition_key"] == key

        empty_key = await self._deploy(service, "eventsempty", _empty_xml())
        empty = await service.start(empty_key, business_type="test_bill", business_id=self._biz("eventsempty"))
        assert empty.status == "finished"
        empty_events = await self._events(empty.process_id)
        assert [event.event_type for event in empty_events] == ["wf.instance.started", "wf.instance.finished"]

    async def test_outbox_failure_rolls_back_start_and_finish(self) -> None:
        """发件箱写失败随业务事务回滚：启动无实例残留、推进不置完成。"""
        service = self._service(outbox=cast("BaseOutboxStore", _FailingOutbox()))
        key = await self._deploy(service, "outboxfail", _single_xml())
        biz = self._biz("outboxfail")
        with pytest.raises(RuntimeError, match="outbox down"):
            await service.start(key, business_type="test_bill", business_id=biz)
        assert await self._count_instances(biz) == 0

    async def test_state_machine_transition_table_and_terminal_guard(self) -> None:
        """迁移表常量与终态保护：仅 running 可迁移，终态任务操作 60004。"""
        assert is_valid_workflow_transition("running", "finished") is True
        assert is_valid_workflow_transition("running", "rejected") is True
        assert is_valid_workflow_transition("running", "abnormal") is True
        assert is_valid_workflow_transition("finished", "running") is False
        assert is_valid_workflow_transition("abnormal", "running") is True
        assert is_valid_workflow_transition("abnormal", "finished") is True
        assert is_valid_workflow_transition("abnormal", "rejected") is True
        assert is_valid_workflow_transition("abnormal", "abnormal") is False
        assert is_valid_workflow_transition("unknown", "finished") is False

        service = self._service()
        key = await self._deploy(service, "terminal", _single_xml())
        started = await service.start(key, business_type="test_bill", business_id=self._biz("terminal"))
        instance_id = int(started.process_id)
        task = (await self._pending_tasks(instance_id))[0]
        await service.complete_task(str(int(task.id)), action=WorkflowAction.APPROVE, variables=None)
        with pytest.raises(WorkflowTaskActionError) as caught:
            await service.complete_task(str(int(task.id)), action=WorkflowAction.APPROVE, variables=None)
        assert caught.value.code == 60004

    async def test_transition_guard_branches(self) -> None:
        """非法状态迁移守卫分支（驳回 / 完成推进）拒绝并回滚 60004。"""
        service = self._service()
        key = await self._deploy(service, "guard", _single_xml())
        reject_instance = await service.start(key, business_type="test_bill", business_id=self._biz("guard_reject"))
        approve_instance = await service.start(key, business_type="test_bill", business_id=self._biz("guard_approve"))
        reject_task = (await self._pending_tasks(int(reject_instance.process_id)))[0]
        approve_task = (await self._pending_tasks(int(approve_instance.process_id)))[0]

        def deny_transition(_current: str, _target: str) -> bool:
            return False

        self.monkeypatch.setattr(engine_service_module, "is_valid_workflow_transition", deny_transition)
        with pytest.raises(WorkflowTaskActionError) as reject_error:
            await service.complete_task(
                str(int(reject_task.id)), action=WorkflowAction.REJECT, variables=None, comment="终止流程"
            )
        assert reject_error.value.code == 60004
        with pytest.raises(WorkflowTaskActionError) as approve_error:
            await service.complete_task(str(int(approve_task.id)), action=WorkflowAction.APPROVE, variables=None)
        assert approve_error.value.code == 60004
        row = await self._row(int(approve_instance.process_id))
        assert row is not None and row.status == "running"

    async def test_business_lookup_repository_methods(self) -> None:
        """按业务键查询与活跃实例查询：运行中存在活跃、完成后仅历史列表。"""
        service = self._service()
        key = await self._deploy(service, "lookup", _single_xml())
        biz = self._biz("lookup")
        started = await service.start(key, business_type="test_bill", business_id=biz)
        instance_id = int(started.process_id)
        async with _open_session() as session:
            repo = WfInstanceRepository(session)
            assert await repo.exists_running_business("test_bill", biz) is True
            assert await repo.has_active_business("test_bill", biz) is True
            active = await repo.get_active_business("test_bill", biz)
            assert active is not None and int(active.id) == instance_id
            rows = await repo.list_by_business("test_bill", biz)
            assert [int(row.id) for row in rows] == [instance_id]
            assert await repo.get_by_idempotency_key(str(active.idempotency_key)) is not None
            assert await repo.exists_for_process(int(active.process_id)) is True

        task = (await self._pending_tasks(instance_id))[0]
        await service.complete_task(str(int(task.id)), action=WorkflowAction.APPROVE, variables=None)
        async with _open_session() as session:
            repo = WfInstanceRepository(session)
            assert await repo.exists_running_business("test_bill", biz) is False
            assert await repo.has_active_business("test_bill", biz) is False
            assert await repo.get_active_business("test_bill", biz) is None
            rows = await repo.list_by_business("test_bill", biz)
            assert len(rows) == 1 and rows[0].status == "finished"


class TestVersionFixed(_InstanceCase):
    """在途实例版本固定：定义发布新版本不影响既有实例推进。"""

    async def test_new_version_does_not_affect_inflight_instance(self) -> None:
        """v1 两节点在途实例发布 v2（不同节点）后仍按 v1 推进；新实例走 v2。"""
        service = self._service()
        key = await self._deploy(service, "ver", _seq_xml("一版"), version=1)
        old = await service.start(key, business_type="test_bill", business_id=self._biz("ver_old"))
        old_id = int(old.process_id)
        assert old.current_node == "first"

        v2_xml = _single_xml("二版", process_id="p_v2", node_id="only")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=v2_xml, version=2))

        old_task = (await self._pending_tasks(old_id))[0]
        progressed = await service.complete_task(str(int(old_task.id)), action=WorkflowAction.APPROVE, variables=None)
        assert progressed.status == "running" and progressed.current_node == "second"
        old_row = await self._row(old_id)
        assert old_row is not None and old_row.definition_version == 1
        async with _open_session() as session:
            process = await WfProcessRepository(session).get(int(old_row.process_id))
            assert process is not None and process.definition_version == 1
            assert "第二步" in str(process.bpmn_xml)

        new = await service.start(key, business_type="test_bill", business_id=self._biz("ver_new"))
        assert new.status == "running" and new.current_node == "only"
        new_row = await self._row(int(new.process_id))
        assert new_row is not None and new_row.definition_version == 2
        async with _open_session() as session:
            process = await WfProcessRepository(session).get(int(new_row.process_id))
            assert process is not None and process.definition_version == 2
            assert str(process.bpmn_xml) == v2_xml


class _FailingOutbox(BaseFrameworkObject):
    """发件箱写入失败替身（使业务事务回滚）。"""

    auto_register = False

    async def enqueue(self, session: object, event: object) -> str:
        del session, event
        raise RuntimeError("outbox down")


class TestVariableValueChecker(ServiceUnitCase):
    """启动变量值校验纯函数与 XML 变量声明提取的边界覆盖。"""

    def _schema(self, *, include_unknown: bool = False) -> VariableSchema:
        declared = ConcurrentStableDict[str, ExpressionType]()
        declared.set("s", ExpressionType(kind="string"))
        declared.set("n", ExpressionType(kind="number"))
        declared.set("b", ExpressionType(kind="boolean"))
        declared.set("l", ExpressionType(kind="list", item=ExpressionType(kind="number")))
        declared.set("loose", ExpressionType(kind="list"))
        declared.set(
            "o",
            ExpressionType(
                kind="object",
                fields=ConcurrentStableFrozenDict({"x": ExpressionType(kind="string")}),
            ),
        )
        declared.set("open", ExpressionType(kind="object"))
        declared.set("any", ExpressionType(kind="any"))
        if include_unknown:
            declared.set("u", ExpressionType(kind="date"))
        return VariableSchema(
            declared=ConcurrentStableFrozenDict(declared),
            form_fields=ConcurrentStableFrozenDict(),
        )

    async def test_valid_values_and_lenient_mode(self) -> None:
        """全部声明类型合法值通过；超集未声明键在非严格模式放行、严格模式拒绝。"""
        schema = self._schema()
        values = ConcurrentStableDict[str, object](
            {
                "s": "x",
                "n": 1.5,
                "b": False,
                "l": [1, 2],
                "loose": [1, "x"],
                "o": {"x": "ok"},
                "open": {"free": [True, None, {"k": 1}]},
                "any": {"a": "b"},
            }
        )
        assert validate_variable_values(values, schema).valid is True
        result = validate_variable_values(values, schema, has_declaration=True)
        assert result.valid is True
        closed_missing_field = validate_variable_values(ConcurrentStableDict({"o": {}}), schema, has_declaration=True)
        assert closed_missing_field.valid is True

        loose = validate_variable_values(
            ConcurrentStableDict({"free": {"a": 1}}),
            VariableSchema(declared=ConcurrentStableFrozenDict(), form_fields=ConcurrentStableFrozenDict()),
        )
        assert loose.valid is True

    async def test_type_errors_and_non_json_values(self) -> None:
        """类型不符 / 嵌套字段 / 列表元素 / 非 JSON 纯数据 / 空键 / 非法声明类型均返回失败。"""
        schema = self._schema()
        cases: ConcurrentStableList[tuple[ConcurrentStableDict[str, object], str | None, str]] = ConcurrentStableList(
            [
                (ConcurrentStableDict({"s": 1}), "s", "string"),
                (ConcurrentStableDict({"n": True}), "n", "number"),
                (ConcurrentStableDict({"b": 1}), "b", "boolean"),
                (ConcurrentStableDict({"l": 1}), "l", "list"),
                (ConcurrentStableDict({"l": [1, "x"]}), "l", "number"),
                (ConcurrentStableDict({"o": 1}), "o", "object"),
                (ConcurrentStableDict({"o": {"y": 1}}), "o", "未声明字段"),
                (ConcurrentStableDict({"o": {"x": 1}}), "o", "string"),
                (ConcurrentStableDict({"any": object()}), "any", "object"),
                (ConcurrentStableDict({"any": [object()]}), "any", "list"),
                (ConcurrentStableDict({"any": {"k": object()}}), "any", "object"),
                (ConcurrentStableDict({"any": float("nan")}), "any", "JSON"),
                (ConcurrentStableDict({"": 1}), None, "非空字符串"),
                (ConcurrentStableDict({"undeclared": 1}), "undeclared", "未在流程定义中声明"),
            ]
        )
        for values, expected_field, keyword in cases:
            result = validate_variable_values(values, schema, has_declaration=True)
            assert result.valid is False
            assert result.field == expected_field
            assert keyword in (result.message or "")

        unknown = validate_variable_values(
            ConcurrentStableDict({"u": 1}), self._schema(include_unknown=True), has_declaration=True
        )
        assert unknown.valid is False and "类型声明不支持" in (unknown.message or "")

        # 非有限浮点值被拒绝（JSON 不允许 NaN / Infinity）
        assert math.isnan(float("nan"))
        bad_map = ConcurrentStableDict()
        bad_map.set(1, "value")  # type: ignore[arg-type]
        assert validate_variable_values(bad_map, schema, has_declaration=False).valid is False

    async def test_extract_schema_flags_declaration_and_skips_invalid_form_fields(self) -> None:
        """XML 变量声明提取：区分是否显式声明；非法 bms:formFields 被跳过不阻断。"""
        xml = (
            _BPMN_HEAD + '<bpmn:process id="p_x" name="X" isExecutable="true" bms:variables=\'{"a":"number"}\'>'
            '<bpmn:startEvent id="s"/>'
            '<bpmn:userTask id="t" name="审批" bms:formFields="[1,2]"/>'
            '<bpmn:endEvent id="e"/>'
            '<bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="t"/>'
            '<bpmn:sequenceFlow id="f2" sourceRef="t" targetRef="e"/>'
            "</bpmn:process>" + _BPMN_TAIL
        )
        result = extract_schema_from_xml(xml)
        assert result.issue is None
        assert result.has_declaration is True
        assert dict(result.schema.form_fields) == {}
        assert result.schema.declares("a") is True
