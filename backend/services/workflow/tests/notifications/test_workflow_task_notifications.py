"""待办通知请求、开关与幂等重放测试（Kiwi 3592，05_01）。

覆盖：
- 新建待办同事务写 `notification.requested`（`type=approval`、`biz_type=wf_task`、`biz_id=task_id`、
  固定中文标题正文、收件人、`aggregate_key=notification:{user_id}`、版本 1.1.0、契约字段校验）；
- 会签 / 或签多人每个待办各一条；`bms:notify=false` 跳过通知而 `wf.task.created` 仍写；
- 驳回退回重建、恢复新建待办通知；转办按快照节点开关通知目标审批人且不写 `wf.task.created`；
- 无租户上下文跳过通知不阻断业务；通知发件箱写入失败回滚主事务；
- 启动 / 审批幂等键回放不重复写通知与事件。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from typing import Any, cast

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import (
    reset_current_tenant_id,
    reset_current_user_id,
    set_current_tenant_id,
    set_current_user_id,
)
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.events.base import EventEnvelope
from bms_core.events.contracts import resolve_event_contract, validate_event_payload
from bms_core.lock.null import NullDistributedLock
from bms_core.models.outbox import SysOutbox
from bms_core.outbox.base import BaseOutboxStore
from bms_core.outbox.store import SqlOutboxStore
from bms_core.workflow.base import ProcessDefinition, WorkflowAction
from bms_workflow.domains.workflow.models.task import WfTask
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.services.assignee.clients import PlatformUser, PlatformUserPage
from bms_workflow.domains.workflow.services.engine.assignee import (
    AssigneeResolver,
    AssignmentContext,
    TaskAssignee,
)
from bms_workflow.domains.workflow.services.engine.engine_service import WorkflowEngineService
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from tests_support.service_cases import WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3592)

_NOTIFICATION_EVENT = "notification.requested"

_BPMN_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_BPMN_TAIL = "</bpmn:definitions>"


def _single_xml(*, notify: str | None = None) -> str:
    """单用户任务流程：only → end（可选节点通知开关）。"""
    attr = f' bms:notify="{notify}"' if notify is not None else ""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_single" name="单节点审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="唯一审批"{attr}/>'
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


class _MemoryIdempotency:
    """轻量内存幂等存储（启动 / 动作幂等回放断言）。"""

    auto_register = False

    def __init__(self) -> None:
        self.processing: ConcurrentStableSet[str] = ConcurrentStableSet()
        self.values: ConcurrentStableDict[str, object] = ConcurrentStableDict()

    async def begin(self, key: str, *, ttl: int = 0) -> bool:
        del ttl
        if key in self.processing or key in self.values:
            return False
        self.processing.add(key)
        return True

    async def load(self, key: str) -> object | None:
        if key in self.processing:
            return None
        return self.values.get(key)

    async def save(self, key: str, payload: object, *, ttl: int = 0) -> None:
        del ttl
        self.processing.discard(key)
        self.values.set(key, payload)

    async def release(self, key: str) -> None:
        self.processing.discard(key)
        self.values.delete(key)


class _FailOnNotificationOutbox(SqlOutboxStore):
    """在写 `notification.requested` 时抛错的发件箱替身（验证主事务回滚）。"""

    async def enqueue(self, session: DbSession, event: EventEnvelope) -> str:
        if event.event_type == _NOTIFICATION_EVENT:
            raise RuntimeError("notification outbox down")
        return await super().enqueue(session, event)


class _Case(WorkflowDbCase):
    """待办通知库级用例基类：固定用户与租户上下文。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._runners: ConcurrentStableList[AsyncThreadRunner] = ConcurrentStableList()
        self._user_token = set_current_user_id(self.user_id())
        self._tenant_token = set_current_tenant_id("1001")

    async def cleanup_layer(self) -> None:
        reset_current_user_id(self._user_token)
        reset_current_tenant_id(self._tenant_token)
        for runner in self._runners.to_list():
            await runner.aclose()
        await super().cleanup_layer()

    def _service(
        self,
        *,
        resolver: AssigneeResolver | None = None,
        gateway: Any = None,
        outbox: BaseOutboxStore | None = None,
        idempotency: Any = None,
    ) -> WorkflowEngineService:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        return WorkflowEngineService(
            sessions=_open_session,
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=10.0,
            assignee_resolver=resolver,
            capability_gateway=gateway,
            outbox=outbox if outbox is not None else SqlOutboxStore(),
            idempotency=idempotency,
            lock=NullDistributedLock(),
        )

    async def _deploy(self, service: WorkflowEngineService, suffix: str, xml: str) -> str:
        key = self.slug(suffix)
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=xml))
        return key

    async def _start(self, service: WorkflowEngineService, key: str, suffix: str, **kwargs: Any) -> int:
        started = await service.start(key, business_type="apply", business_id=self.slug(suffix), **kwargs)
        return int(started.process_id)

    async def _pending(self, instance_id: int) -> ConcurrentStableList[WfTask]:
        async with _open_session() as session:
            return ConcurrentStableList(await WfTaskRepository(session).list_pending_for_instance(instance_id))

    async def _instance_events(self, instance_id: int) -> ConcurrentStableList[SysOutbox]:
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

    async def _notifications(self, user_id: int) -> ConcurrentStableList[SysOutbox]:
        async with _open_session() as session:
            rows = (
                (
                    await session.execute(
                        select(SysOutbox)
                        .where(
                            SysOutbox.event_type == _NOTIFICATION_EVENT,
                            SysOutbox.aggregate_key == f"notification:{user_id}",
                        )
                        .order_by(SysOutbox.id.asc())
                    )
                )
                .scalars()
                .all()
            )
            return ConcurrentStableList(rows)

    async def _force_abnormal(self, instance_id: int) -> None:
        async with _open_session() as session, session.begin():
            await WfInstanceRepository(session).update(
                instance_id, status="abnormal", abnormal_reason="engine_error: test"
            )


class TestWorkflowTaskNotifications(_Case):
    """待办通知请求写入、开关、转办、无租户、失败回滚与幂等。"""

    async def test_task_created_enqueues_approval_notification(self) -> None:
        service = self._service()
        key = await self._deploy(service, "notify_basic", _single_xml())
        instance_id = await self._start(service, key, "biz_notify_basic")
        task = (await self._pending(instance_id))[0]
        notifications = await self._notifications(self.user_id())
        assert len(notifications) == 1
        row = notifications[0]
        assert row.event_version == "1.1.0" and row.aggregate_key == f"notification:{self.user_id()}"
        assert int(row.tenant_id or 0) == 1001
        payload = ConcurrentStableDict(row.payload)
        contract = resolve_event_contract(_NOTIFICATION_EVENT)
        assert contract is not None and validate_event_payload(contract, payload) == []
        assert payload["user_id"] == str(self.user_id())
        assert payload["type"] == "approval" and payload["biz_type"] == "wf_task"
        assert payload["biz_id"] == str(task.id)
        assert payload["title"] == "待办审批：唯一审批"
        assert (
            payload["content"]
            == f"流程 {key} 的业务单据 apply/{self.slug('biz_notify_basic')} 到达审批节点「唯一审批」，请及时处理。"
        )
        events = await self._instance_events(instance_id)
        assert [str(item.event_type) for item in events] == ["wf.instance.started", "wf.task.created"]

    async def test_countersign_each_assignee_and_notify_off(self) -> None:
        first_user = self.user_id() + 11
        second_user = self.user_id() + 12
        resolver = _FixedResolver(
            ConcurrentStableList((TaskAssignee(first_user, "甲"), TaskAssignee(second_user, "乙")))
        )
        service = self._service(resolver=resolver)
        key = await self._deploy(service, "notify_sign", _sign_xml("all"))
        instance_id = await self._start(service, key, "biz_notify_sign")
        tasks = await self._pending(instance_id)
        assert len(tasks) == 2
        task_by_user = {int(item.assignee_id): int(item.id) for item in tasks}
        for user_id in (first_user, second_user):
            rows = await self._notifications(user_id)
            assert len(rows) == 1
            assert rows[0].payload["biz_id"] == str(task_by_user[user_id])
            assert rows[0].payload["title"] == "待办审批：审批节点"

        off_service = self._service()
        off_key = await self._deploy(off_service, "notify_off", _single_xml(notify="false"))
        off_id = await off_service.start(off_key, business_type="apply", business_id=self.slug("biz_notify_off"))
        off_instance = int(off_id.process_id)
        off_events = await self._instance_events(off_instance)
        assert [str(item.event_type) for item in off_events] == ["wf.instance.started", "wf.task.created"]
        assert await self._notifications(self.user_id()) == ConcurrentStableList()

    async def test_reject_return_and_resume_emit_new_notifications(self) -> None:
        service = self._service()
        key = await self._deploy(service, "notify_seq", _seq_xml())
        instance_id = await self._start(service, key, "biz_notify_seq")
        first = (await self._pending(instance_id))[0]
        assert len(await self._notifications(self.user_id())) == 1
        await service.complete_task(str(first.id), action=WorkflowAction.APPROVE, operator_id=self.user_id())
        assert len(await self._notifications(self.user_id())) == 2
        second = (await self._pending(instance_id))[0]
        await service.complete_task(
            str(second.id),
            action=WorkflowAction.REJECT,
            operator_id=self.user_id(),
            comment="退回",
            reject_mode="node",
            target_node_id="first",
        )
        rows = await self._notifications(self.user_id())
        assert len(rows) == 3
        rebuilt = (await self._pending(instance_id))[0]
        assert rows[-1].payload["biz_id"] == str(rebuilt.id)
        assert rows[-1].payload["title"] == "待办审批：第一步"

        resume_key = await self._deploy(service, "notify_resume", _single_xml())
        resume_id = await self._start(service, resume_key, "biz_notify_resume")
        old_task = (await self._pending(resume_id))[0]
        async with _open_session() as session:
            old_node_id = int((await WfInstanceNodeRepository(session).list_for_instance(resume_id))[0].id)
        before_resume = len(await self._notifications(self.user_id()))
        await self._force_abnormal(resume_id)
        async with _open_session() as session, session.begin():
            await WfTaskRepository(session).update(int(old_task.id), status="canceled")
            await WfInstanceNodeRepository(session).update(old_node_id, status="skipped")
        await service.resume_instance(str(resume_id), operator_id=self.user_id())
        resumed_task = (await self._pending(resume_id))[0]
        rows = await self._notifications(self.user_id())
        assert len(rows) == before_resume + 1
        assert rows[-1].payload["biz_id"] == str(resumed_task.id)

    async def test_transfer_notification_respects_node_notify(self) -> None:
        target_user = self.user_id() + 21

        class _Gateway(BaseFrameworkObject):
            async def query_users(
                self,
                *,
                ids: Any = None,
                status: Any = None,
                role_id: Any = None,
                page: int = 1,
                size: int = 200,
            ) -> PlatformUserPage:
                del ids, status, role_id, page, size
                users = ConcurrentStableList((PlatformUser(user_id=target_user, name="目标", status="enabled"),))
                return PlatformUserPage(users=users, total=len(users))

        service = self._service(gateway=_Gateway())
        key = await self._deploy(service, "notify_transfer", _single_xml())
        instance_id = await self._start(service, key, "biz_notify_transfer")
        task = (await self._pending(instance_id))[0]
        before_events = [str(row.event_type) for row in await self._instance_events(instance_id)]
        await service.transfer_task(str(task.id), target_user_id=target_user, operator_id=self.user_id())
        rows = await self._notifications(target_user)
        assert len(rows) == 1
        new_task = (await self._pending(instance_id))[0]
        assert rows[0].payload["biz_id"] == str(new_task.id)
        assert rows[0].payload["title"] == "待办审批：唯一审批"
        assert [str(row.event_type) for row in await self._instance_events(instance_id)] == before_events

        off_service = self._service(gateway=_Gateway())
        off_key = await self._deploy(off_service, "notify_transfer_off", _single_xml(notify="false"))
        off_id = await off_service.start(
            off_key, business_type="apply", business_id=self.slug("biz_notify_transfer_off")
        )
        off_task = (await self._pending(int(off_id.process_id)))[0]
        before_target = len(await self._notifications(target_user))
        await off_service.transfer_task(str(off_task.id), target_user_id=target_user, operator_id=self.user_id())
        assert len(await self._notifications(target_user)) == before_target
        assert any(int(item.assignee_id) == target_user for item in await self._pending(int(off_id.process_id)))

    async def test_missing_tenant_skips_notification_but_keeps_business(self) -> None:
        service = self._service()
        key = await self._deploy(service, "notify_no_tenant", _single_xml())
        token = set_current_tenant_id(None)
        try:
            started = await service.start(key, business_type="apply", business_id=self.slug("biz_notify_no_tenant"))
        finally:
            reset_current_tenant_id(token)
        instance_id = int(started.process_id)
        assert started.status == "running"
        events = await self._instance_events(instance_id)
        assert [str(row.event_type) for row in events] == ["wf.instance.started", "wf.task.created"]
        assert await self._notifications(self.user_id()) == ConcurrentStableList()

    async def test_notification_outbox_failure_rolls_back_transaction(self) -> None:
        service = self._service(outbox=_FailOnNotificationOutbox())
        key = await self._deploy(service, "notify_fail", _single_xml())
        biz = self.slug("biz_notify_fail")
        with pytest.raises(RuntimeError, match="notification outbox down"):
            await service.start(key, business_type="apply", business_id=biz)
        async with _open_session() as session:
            assert await WfInstanceRepository(session).list_by_business("apply", biz) == ConcurrentStableList()

    async def test_idempotent_replay_does_not_duplicate_notifications(self) -> None:
        store = _MemoryIdempotency()
        service = self._service(idempotency=store)
        key = await self._deploy(service, "notify_idem", _seq_xml())
        biz = self.slug("biz_notify_idem")
        start_key = self.slug("notify_start_key")
        first = await service.start(key, business_type="apply", business_id=biz, idempotency_key=start_key)
        assert len(await self._notifications(self.user_id())) == 1
        replay = await service.start(key, business_type="apply", business_id=biz, idempotency_key=start_key)
        assert replay.process_id == first.process_id
        assert len(await self._notifications(self.user_id())) == 1

        task = (await self._pending(int(first.process_id)))[0]
        action_key = self.slug("notify_approve_key")
        await service.complete_task(
            str(task.id),
            action=WorkflowAction.APPROVE,
            operator_id=self.user_id(),
            comment="同意",
            idempotency_key=action_key,
        )
        assert len(await self._notifications(self.user_id())) == 2
        events_after = len(await self._instance_events(int(first.process_id)))
        replay_task = await service.complete_task(
            str(task.id),
            action=WorkflowAction.APPROVE,
            operator_id=self.user_id(),
            comment="同意",
            idempotency_key=action_key,
        )
        assert replay_task.process_id == first.process_id
        assert len(await self._notifications(self.user_id())) == 2
        assert len(await self._instance_events(int(first.process_id))) == events_after
