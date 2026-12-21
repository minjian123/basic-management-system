"""待办超时扫描提醒与去重测试（Kiwi 3603，04_02）。

覆盖：
- 到期 `pending` 待办（实例 `running`）经 `notification.requested` 提醒一次（固定标题正文、`type=approval`、
  `biz_type=wf_task`、`biz_id=task_id`、收件人、租户位、1.1.0 信封、契约校验、`wf_task_reminder` `sent`）；
- 未到期 / 已办 / 已取消 / 实例异常或终态 / 两端软删不提醒；不自动通过、不改任务 / 实例 / 节点状态、
  不写 `wf_record` 与 `wf.*` 业务事件；节点 `bms:notify=false` 仍提醒；`threshold_days` 向上取整；
- `_remind_one` 直达分支（无租户、状态变化、已提醒、失败重试、`insert_if_absent` 冲突后复查）；
- 发件箱失败回滚不残留 `sent` 与通知、失败记录落 `failed` 并截断 512、下次扫描更新同记录为 `sent`、
  失败记录自身失败只告警；重启后已 `sent` 跳过、`failed` 重试；
- 保留期清理仅软删终态已提醒记录、活跃待办永不清理、`failed` 不清理；指标与摘要、通知模板纯函数。
"""

# pyright: reportPrivateUsage=false, reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, Callable
from datetime import datetime, timedelta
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
from bms_core.core.id import id_generator
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.events.base import EventEnvelope
from bms_core.events.contracts import resolve_event_contract, validate_event_payload
from bms_core.lock.null import NullDistributedLock
from bms_core.models.base import utc_now
from bms_core.models.outbox import SysOutbox
from bms_core.notification.request import NotificationRequest
from bms_core.notification.types import NOTIFICATION_TYPE_APPROVAL
from bms_core.outbox.store import SqlOutboxStore
from bms_core.workflow.base import ProcessDefinition
from bms_workflow.domains.workflow.models.record import WfRecord
from bms_workflow.domains.workflow.models.task import WfTask, WfTaskReminder
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.reminder import WfTaskReminderRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.services.engine.engine_service import WorkflowEngineService
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from bms_workflow.domains.workflow.services.publishing import (
    InstanceEventContext,
    build_task_timeout_notification,
    build_task_timeout_notification_content,
    build_task_timeout_notification_title,
)
from bms_workflow.domains.workflow.services.reminder.service import (
    TASK_REMINDER_KEY_DEADLINE,
    TaskScanSummary,
    WorkflowTaskReminderService,
    threshold_days_of,
)
from tests_support.metrics import RecordingMetrics
from tests_support.service_cases import ServiceUnitCase, WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3603)

_NOTIFICATION_EVENT = "notification.requested"
_DEFAULT_OUTBOX: object = object()
"""`_service` 未传发件箱时的默认哨兵（区分显式传 None 走默认真实发件箱）。"""
_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)


def _single_xml(
    name: str = "超时提醒单节点",
    *,
    assignee: int | str = 1001,
    notify: str | None = None,
) -> str:
    """单用户任务流程（可选节点通知开关）。"""
    attr = f' bms:notify="{notify}"' if notify is not None else ""
    return (
        _HEAD + f'<bpmn:process id="p_remind_single" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="唯一审批" bms:assigneeSource="user" '
        f'bms:assigneeValue="{assignee}" bms:multiRule="any"{attr}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="only" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


class _Clock(BaseFrameworkObject):
    """可推进 UTC 时钟替身。"""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start if start is not None else utc_now()

    def __call__(self) -> datetime:
        return self.now


class _FixedAssigneeResolver(BaseFrameworkObject):
    """固定审批人解析器替身。"""

    def __init__(self, user_id: int) -> None:
        self.user_id = user_id

    async def resolve(self, context: Any) -> ConcurrentStableList[Any]:
        del context
        from bms_workflow.domains.workflow.services.engine.assignee import TaskAssignee

        return ConcurrentStableList((TaskAssignee(user_id=self.user_id, name="审批人"),))


class _FailOnNotificationOutbox(SqlOutboxStore):
    """在写 `notification.requested` 时抛错的发件箱替身（验证主事务回滚）。"""

    def __init__(self, message: str = "notification outbox down") -> None:
        super().__init__()
        self.message = message

    async def enqueue(self, session: DbSession, event: EventEnvelope) -> str:
        if event.event_type == _NOTIFICATION_EVENT:
            raise RuntimeError(self.message)
        return await super().enqueue(session, event)


class _BrokenMetrics(RecordingMetrics):
    """指标出口抛错替身（验证指标旁路失败只告警）。"""

    auto_register = False

    async def counter(self, name: str, *, value: float = 1.0, labels: Any = None) -> None:
        del name, value, labels
        raise RuntimeError("metrics down")


@contextlib.asynccontextmanager
async def _open_session() -> AsyncGenerator[DbSession]:
    """测试用服务会话开启器：按共享租户库开新连接。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


class TestReminderPure(ServiceUnitCase):
    """纯逻辑：阈值天数换算与超时提醒模板。"""

    def test_threshold_days_round_up_and_floor(self) -> None:
        """阈值天数按实际超时时长向上取整，最小 1。"""
        created = datetime(2026, 12, 21, 8, 0, 0)
        assert threshold_days_of(deadline=created + timedelta(hours=30), created_at=created) == 2
        assert threshold_days_of(deadline=created + timedelta(hours=25), created_at=created) == 2
        assert threshold_days_of(deadline=created + timedelta(hours=24), created_at=created) == 1
        assert threshold_days_of(deadline=created + timedelta(hours=2), created_at=created) == 1
        assert threshold_days_of(deadline=created - timedelta(hours=1), created_at=created) == 1

    def test_timeout_notification_templates(self) -> None:
        """标题 / 正文 / 请求字段固定口径（超长节点名截断、审批类型与任务跳转）。"""
        context = InstanceEventContext(
            instance_id=id_generator.next_id(),
            definition_key="leave_flow",
            definition_version=2,
            business_type="leave",
            business_id="biz-001",
            initiator_id=1001,
        )
        deadline = datetime(2026, 12, 21, 12, 30, 0)
        long_name = "节" * 200
        assert build_task_timeout_notification_title("财务审批") == "待办超时提醒：财务审批"
        assert len(build_task_timeout_notification_title(long_name)) == len("待办超时提醒：") + 128
        content = build_task_timeout_notification_content(context, node_name="财务审批", deadline=deadline)
        assert "leave_flow" in content and "leave/biz-001" in content
        assert "财务审批" in content and "2026-12-21 12:30 UTC" in content and "请尽快处理" in content
        request = build_task_timeout_notification(
            context, task_id=123, node_name="财务审批", assignee_id=55, deadline=deadline
        )
        assert isinstance(request, NotificationRequest)
        assert request.user_id == 55
        assert request.title == "待办超时提醒：财务审批"
        assert request.type == NOTIFICATION_TYPE_APPROVAL
        assert request.biz_type == "wf_task" and request.biz_id == "123"
        assert request.content == content


class _ReminderCase(WorkflowDbCase):
    """扫描提醒用例基类：固定用户 / 租户上下文、引擎构造与候选查询隔离。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._runners: ConcurrentStableList[AsyncThreadRunner] = ConcurrentStableList()
        self._tracked_ids: ConcurrentStableSet[int] = ConcurrentStableSet()
        self._user_token = set_current_user_id(self.user_id())
        self._tenant_token = set_current_tenant_id("1001")
        self._scope_scan_repositories()

    def _scope_scan_repositories(self) -> None:
        """把候选与清理查询限定到本用例实例，避免并行用例共享库互相干扰。"""
        case = self
        original_due = WfTaskRepository.list_due_for_reminder
        original_cleanup = WfTaskReminderRepository.list_cleanup_candidates

        async def scoped_due(
            repo: WfTaskRepository,
            now: datetime,
            *,
            limit: int,
            reminder_key: str,
        ) -> ConcurrentStableList[Any]:
            if not case._tracked_ids:
                return ConcurrentStableList()
            rows = await original_due(repo, now, limit=max(100_000, limit), reminder_key=reminder_key)
            scoped: ConcurrentStableList[Any] = ConcurrentStableList()
            for task, instance in rows:
                if int(task.instance_id) in case._tracked_ids:
                    scoped.add((task, instance))
                    if len(scoped) >= limit:
                        break
            return scoped

        async def scoped_cleanup(
            repo: WfTaskReminderRepository,
            cutoff: datetime,
            *,
            limit: int,
        ) -> ConcurrentStableList[WfTaskReminder]:
            if not case._tracked_ids:
                return ConcurrentStableList()
            rows = await original_cleanup(repo, cutoff, limit=max(100_000, limit))
            scoped: ConcurrentStableList[WfTaskReminder] = ConcurrentStableList()
            for row in rows:
                if int(row.instance_id) in case._tracked_ids:
                    scoped.add(row)
                    if len(scoped) >= limit:
                        break
            return scoped

        self.monkeypatch.setattr(WfTaskRepository, "list_due_for_reminder", scoped_due)
        self.monkeypatch.setattr(WfTaskReminderRepository, "list_cleanup_candidates", scoped_cleanup)

    async def cleanup_layer(self) -> None:
        reset_current_user_id(self._user_token)
        reset_current_tenant_id(self._tenant_token)
        for runner in self._runners.to_list():
            await runner.aclose()
        await super().cleanup_layer()

    def _engine(self) -> WorkflowEngineService:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        return WorkflowEngineService(
            sessions=_open_session,
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=10.0,
            assignee_resolver=cast("Any", _FixedAssigneeResolver(self.user_id())),
            outbox=SqlOutboxStore(),
            lock=NullDistributedLock(),
        )

    async def _deploy(self, service: WorkflowEngineService, suffix: str, xml: str) -> str:
        key = self.slug(suffix)
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=xml))
        return key

    async def _start(self, service: WorkflowEngineService, key: str, suffix: str) -> int:
        started = await service.start(key, business_type="apply", business_id=self.slug(suffix))
        instance_id = int(started.process_id)
        self._tracked_ids.add(instance_id)
        return instance_id

    async def _pending(self, instance_id: int) -> ConcurrentStableList[WfTask]:
        async with _open_session() as session:
            return ConcurrentStableList(await WfTaskRepository(session).list_pending_for_instance(instance_id))

    async def _task(self, task_id: int) -> WfTask | None:
        async with _open_session() as session:
            return await WfTaskRepository(session).get(task_id)

    async def _set_task(self, task_id: int, **values: object) -> None:
        async with _open_session() as session, session.begin():
            updated = await WfTaskRepository(session).update(task_id, **values)
            assert updated is not None

    async def _set_instance(self, instance_id: int, **values: object) -> None:
        async with _open_session() as session, session.begin():
            updated = await WfInstanceRepository(session).update(instance_id, **values)
            assert updated is not None

    async def _reminders(
        self, instance_id: int, *, include_deleted: bool = False
    ) -> ConcurrentStableList[WfTaskReminder]:
        async with _open_session() as session:
            statement = select(WfTaskReminder).where(WfTaskReminder.instance_id == instance_id)
            if not include_deleted:
                statement = statement.where(WfTaskReminder.deleted_at.is_(None))
            rows = (await session.execute(statement.order_by(WfTaskReminder.id.asc()))).scalars().all()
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

    async def _timeout_notifications(self, task_id: int) -> ConcurrentStableList[SysOutbox]:
        """本用例某任务的超时提醒通知（按标题前缀区分于待办生成通知）。"""
        rows = await self._notifications(self.user_id())
        matched: ConcurrentStableList[SysOutbox] = ConcurrentStableList()
        for item in rows:
            payload = ConcurrentStableDict(item.payload)
            if payload.get("biz_id") == str(task_id) and str(payload.get("title", "")).startswith("待办超时提醒："):
                matched.add(item)
        return matched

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

    async def _records(self, instance_id: int) -> ConcurrentStableList[WfRecord]:
        async with _open_session() as session:
            rows = (await session.execute(select(WfRecord).where(WfRecord.instance_id == instance_id))).scalars().all()
            return ConcurrentStableList(rows)

    def _service(
        self,
        *,
        clock: Callable[[], datetime] | None = None,
        outbox: Any = _DEFAULT_OUTBOX,
        metrics: Any = None,
    ) -> WorkflowTaskReminderService:
        resolved_outbox = SqlOutboxStore() if outbox is _DEFAULT_OUTBOX else outbox
        return WorkflowTaskReminderService(
            sessions=_open_session,
            outbox=resolved_outbox,
            clock=clock if clock is not None else utc_now,
            metrics=metrics,
        )

    async def _due_task(
        self, service: WorkflowEngineService, suffix: str, *, notify: str | None = None
    ) -> tuple[int, WfTask]:
        """启动一个流程并把其待办 deadline 设为已到期（相对创建时间 +30 小时）。"""
        key = await self._deploy(service, f"due_{suffix}", _single_xml("到期提醒", notify=notify))
        instance_id = await self._start(service, key, f"biz_{suffix}")
        task = (await self._pending(instance_id))[0]
        assert task.created_at is not None
        await self._set_task(int(task.id), deadline=task.created_at + timedelta(hours=30))
        refreshed = await self._task(int(task.id))
        assert refreshed is not None
        return instance_id, refreshed


class TestTaskTimeoutReminder(_ReminderCase):
    """到期扫描、提醒一次与状态边界。"""

    async def test_due_task_reminded_once_with_notification_payload(self) -> None:
        """到期待办提醒一次：提醒记录 `sent`、通知载荷与契约、状态不变、重复扫描 / 重启幂等。"""
        engine = self._engine()
        instance_id, task = await self._due_task(engine, "once")
        deadline = task.deadline
        assert deadline is not None
        clock = _Clock(deadline + timedelta(minutes=1))
        service = self._service(clock=clock)

        before_events = len(await self._instance_events(instance_id))
        before_reminders = len(await self._reminders(instance_id))
        assert before_reminders == 0  # premise: own-data 按本用例唯一实例过滤
        summary = await service.scan_due_tasks(job_ref="job-once", tenant_id="1001", limit=50, retention_days=30)
        assert summary == TaskScanSummary(scanned=1, reminded=1, skipped=0, failed=0, cleaned=0)

        rows = await self._reminders(instance_id)
        assert len(rows) == 1
        row = rows[0]
        assert int(row.task_id) == int(task.id) and int(row.instance_id) == instance_id
        assert row.reminder_key == TASK_REMINDER_KEY_DEADLINE == "deadline"
        assert row.status == "sent" and row.reminded_at == clock.now
        assert row.threshold_days == 2 and row.error_message is None and row.deleted_at is None

        notifications = await self._timeout_notifications(int(task.id))
        assert len(notifications) == 1
        outbox = notifications[0]
        assert outbox.event_version == "1.1.0" and outbox.aggregate_key == f"notification:{self.user_id()}"
        assert int(outbox.tenant_id or 0) == 1001
        payload = ConcurrentStableDict(outbox.payload)
        contract = resolve_event_contract(_NOTIFICATION_EVENT)
        assert contract is not None and validate_event_payload(contract, payload) == []
        assert payload["user_id"] == str(self.user_id())
        assert payload["type"] == "approval" and payload["biz_type"] == "wf_task"
        assert payload["title"] == f"待办超时提醒：{task.node_name}"
        content = str(payload["content"])
        assert "apply" in content and str(task.node_name) in content and "请尽快处理" in content
        assert deadline.strftime("%Y-%m-%d %H:%M") in content
        assert "UTC" in content

        # 不自动通过、不改任务 / 实例 / 节点状态、不写审批记录与业务事件
        task_after = await self._task(int(task.id))
        assert task_after is not None
        assert task_after.status == "pending" and task_after.completed_at is None
        async with _open_session() as session:
            instance_row = await WfInstanceRepository(session).get(instance_id)
            node_rows = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
        assert instance_row is not None and instance_row.status == "running"
        assert len(node_rows) == 1 and node_rows[0].status == "active"
        assert len(await self._records(instance_id)) == 0  # premise: own-data 本用例实例无审批动作
        assert len(await self._instance_events(instance_id)) == before_events

        # 重复扫描与重启后再次扫描均不重复提醒
        again = await service.scan_due_tasks(job_ref="job-once-2", tenant_id="1001", limit=50, retention_days=30)
        assert again.reminded == 0 and again.failed == 0
        restarted = self._service(clock=clock)
        after_restart = await restarted.scan_due_tasks(job_ref="job-once-3", tenant_id="1001")
        assert after_restart.reminded == 0
        assert len(await self._reminders(instance_id)) == 1
        assert len(await self._timeout_notifications(int(task.id))) == 1

    async def test_not_due_and_inactive_tasks_not_reminded(self) -> None:
        """未到期、已办 / 取消、实例异常 / 终态 / 软删、任务软删均不提醒；节点通知关闭仍提醒。"""
        engine = self._engine()
        now = utc_now()

        # 未到期
        key = await self._deploy(engine, "nd_future", _single_xml("未到期"))
        future_instance = await self._start(engine, key, "biz_future")
        future_task = (await self._pending(future_instance))[0]
        await self._set_task(int(future_task.id), deadline=now + timedelta(days=10))
        reloaded_future = await self._task(int(future_task.id))
        assert reloaded_future is not None and reloaded_future.deadline is not None

        # 已办 / 取消
        done_instance, done_task = await self._due_task(engine, "done")
        await self._set_task(int(done_task.id), status="done", completed_at=now)
        canceled_instance, canceled_task = await self._due_task(engine, "canceled")
        await self._set_task(int(canceled_task.id), status="canceled")

        # 实例异常 / 终态
        abnormal_instance, _ = await self._due_task(engine, "abnormal")
        await self._set_instance(abnormal_instance, status="abnormal", abnormal_reason="engine_error: test")
        finished_instance, _ = await self._due_task(engine, "finished")
        await self._set_instance(finished_instance, status="finished")
        deleted_instance, _ = await self._due_task(engine, "deleted_inst")
        async with _open_session() as session, session.begin():
            assert await WfInstanceRepository(session).soft_delete(deleted_instance)
        soft_instance, soft_task = await self._due_task(engine, "soft_task")
        async with _open_session() as session, session.begin():
            assert await WfTaskRepository(session).soft_delete(int(soft_task.id))

        # 节点通知关闭仍提醒
        notify_off_instance, notify_off_task = await self._due_task(engine, "notify_off", notify="false")
        assert notify_off_instance in self._tracked_ids

        clock = _Clock(now + timedelta(days=5))
        summary = await self._service(clock=clock).scan_due_tasks(
            job_ref="job-inactive", tenant_id="1001", limit=50, retention_days=30
        )
        assert summary.scanned == 1 and summary.reminded == 1 and summary.failed == 0

        for instance_id in (
            future_instance,
            done_instance,
            canceled_instance,
            abnormal_instance,
            finished_instance,
            deleted_instance,
            soft_instance,
        ):
            assert len(await self._reminders(instance_id)) == 0  # premise: own-data 按本用例唯一实例过滤
        reminded_rows = await self._reminders(notify_off_instance)
        assert len(reminded_rows) == 1 and reminded_rows[0].status == "sent"
        notified = await self._timeout_notifications(int(notify_off_task.id))
        assert len(notified) == 1
        _ = (future_task, done_task, soft_instance)

    async def test_scan_with_tenant_missing_skips_candidates(self) -> None:
        """缺租户主键：候选计入跳过，不写提醒记录与通知。"""
        engine = self._engine()
        instance_id, task = await self._due_task(engine, "no_tenant")
        assert task.deadline is not None
        summary = await self._service(clock=_Clock(task.deadline + timedelta(minutes=1))).scan_due_tasks(
            job_ref="job-no-tenant", tenant_id=None, limit=50, retention_days=30
        )
        assert summary.scanned == 1 and summary.reminded == 0 and summary.skipped == 1 and summary.failed == 0
        assert len(await self._reminders(instance_id)) == 0  # premise: own-data 本用例实例无提醒记录
        assert len(await self._timeout_notifications(int(task.id))) == 0  # premise: own-data 本用例任务无超时提醒

    async def test_direct_remind_branches(self) -> None:
        """直达 `_remind_one`：无租户 / 状态变化 / 已提醒 / 失败行重试 / 并发插入后复查各分支。"""
        engine = self._engine()
        now = utc_now()
        clock = _Clock(now)
        service = self._service(clock=clock)
        instance_id, task = await self._due_task(engine, "direct")
        task_id = int(task.id)

        assert await service._remind_one(task_id=task_id, tenant_id="", now=now) == "skipped"
        assert await service._remind_one(task_id=id_generator.next_id(), tenant_id="1001", now=now) == "skipped"

        # 任务状态 / deadline 变化
        await self._set_task(task_id, status="done")
        assert await service._remind_one(task_id=task_id, tenant_id="1001", now=now) == "skipped"
        await self._set_task(task_id, status="pending", deadline=None)
        assert await service._remind_one(task_id=task_id, tenant_id="1001", now=now) == "skipped"
        await self._set_task(task_id, deadline=now + timedelta(hours=1))
        assert await service._remind_one(task_id=task_id, tenant_id="1001", now=now) == "skipped"

        # 实例非 running
        await self._set_task(task_id, deadline=now - timedelta(minutes=1))
        await self._set_instance(instance_id, status="abnormal", abnormal_reason="test")
        assert await service._remind_one(task_id=task_id, tenant_id="1001", now=now) == "skipped"
        await self._set_instance(instance_id, status="running")

        # 首次提醒成功；再次直达因已 sent 跳过
        assert await service._remind_one(task_id=task_id, tenant_id="1001", now=now) == "reminded"
        assert await service._remind_one(task_id=task_id, tenant_id="1001", now=now) == "skipped"
        rows = await self._reminders(instance_id)
        assert len(rows) == 1 and rows[0].status == "sent"

        # 已 sent 的记录再次记失败不覆盖（保留成功结果）
        task_sent = await self._task(task_id)
        assert task_sent is not None
        await service._record_failure(task_sent, ValueError("late failure"), now=now)
        rows_sent = await self._reminders(instance_id)
        assert len(rows_sent) == 1 and rows_sent[0].status == "sent" and rows_sent[0].error_message is None

        # failed 行重试：直接写入 failed 记录后直达提醒更新为 sent
        instance2, task2 = await self._due_task(engine, "direct_failed")
        task2_id = int(task2.id)
        await self._set_task(task2_id, deadline=now - timedelta(minutes=1))
        async with _open_session() as session, session.begin():
            repo = WfTaskReminderRepository(session)
            values: ConcurrentStableDict[str, object] = ConcurrentStableDict()
            values.set("task_id", task2_id)
            values.set("instance_id", instance2)
            values.set("reminder_key", TASK_REMINDER_KEY_DEADLINE)
            values.set("threshold_days", 2)
            values.set("status", "failed")
            values.set("reminded_at", None)
            values.set("error_message", "previous failure")
            await repo.insert_if_absent(values, match=repo.task_key_where(task2_id, TASK_REMINDER_KEY_DEADLINE))
        assert await service._remind_one(task_id=task2_id, tenant_id="1001", now=now) == "reminded"
        rows2 = await self._reminders(instance2)
        assert len(rows2) == 1 and rows2[0].status == "sent" and rows2[0].error_message is None

        # 原子插入后重读：落库结果为空 → 抛错（由外层计失败）；已有 sent 行（并发写入）→ 跳过
        _instance3, task3 = await self._due_task(engine, "direct_race_none")
        task3_id = int(task3.id)
        await self._set_task(task3_id, deadline=now - timedelta(minutes=1))
        original_insert = WfTaskReminderRepository.insert_if_absent
        original_get = WfTaskReminderRepository.get_by_task_key

        async def insert_noop(repo: WfTaskReminderRepository, values: Any, *, match: Any) -> bool:
            del repo, values, match
            return False

        self.monkeypatch.setattr(WfTaskReminderRepository, "insert_if_absent", insert_noop)

        async def get_none(repo: WfTaskReminderRepository, task_id: int, reminder_key: str) -> WfTaskReminder | None:
            del repo, task_id, reminder_key
            return None

        self.monkeypatch.setattr(WfTaskReminderRepository, "get_by_task_key", get_none)
        with pytest.raises(RuntimeError, match="待办提醒记录写入失败"):
            await service._remind_one(task_id=task3_id, tenant_id="1001", now=now)
        self.monkeypatch.setattr(WfTaskReminderRepository, "get_by_task_key", original_get)
        self.monkeypatch.setattr(WfTaskReminderRepository, "insert_if_absent", original_insert)

        instance4, task4 = await self._due_task(engine, "direct_race_sent")
        task4_id = int(task4.id)
        await self._set_task(task4_id, deadline=now - timedelta(minutes=1))
        async with _open_session() as session, session.begin():
            repo = WfTaskReminderRepository(session)
            values4: ConcurrentStableDict[str, object] = ConcurrentStableDict()
            values4.set("task_id", task4_id)
            values4.set("instance_id", instance4)
            values4.set("reminder_key", TASK_REMINDER_KEY_DEADLINE)
            values4.set("threshold_days", 2)
            values4.set("status", "sent")
            values4.set("reminded_at", now - timedelta(hours=1))
            await repo.insert_if_absent(values4, match=repo.task_key_where(task4_id, TASK_REMINDER_KEY_DEADLINE))
        calls = 0

        async def get_none_then_row(
            repo: WfTaskReminderRepository, task_id: int, reminder_key: str
        ) -> WfTaskReminder | None:
            nonlocal calls
            calls += 1
            if calls == 1:
                return None
            return await original_get(repo, task_id, reminder_key)

        self.monkeypatch.setattr(WfTaskReminderRepository, "get_by_task_key", get_none_then_row)
        assert await service._remind_one(task_id=task4_id, tenant_id="1001", now=now) == "skipped"
        self.monkeypatch.setattr(WfTaskReminderRepository, "get_by_task_key", original_get)

        # failed 行推进 sent 时条件更新未命中（并发已 sent）→ 跳过
        instance5, task5 = await self._due_task(engine, "direct_mark_miss")
        task5_id = int(task5.id)
        await self._set_task(task5_id, deadline=now - timedelta(minutes=1))
        async with _open_session() as session, session.begin():
            repo = WfTaskReminderRepository(session)
            values5: ConcurrentStableDict[str, object] = ConcurrentStableDict()
            values5.set("task_id", task5_id)
            values5.set("instance_id", instance5)
            values5.set("reminder_key", TASK_REMINDER_KEY_DEADLINE)
            values5.set("threshold_days", 2)
            values5.set("status", "failed")
            values5.set("reminded_at", None)
            values5.set("error_message", "old")
            await repo.insert_if_absent(values5, match=repo.task_key_where(task5_id, TASK_REMINDER_KEY_DEADLINE))

        async def mark_miss(
            self_: WfTaskReminderRepository, reminder_id: int, *, threshold_days: int, reminded_at: datetime
        ) -> bool:
            del self_, reminder_id, threshold_days, reminded_at
            return False

        self.monkeypatch.setattr(WfTaskReminderRepository, "mark_sent", mark_miss)
        assert await service._remind_one(task_id=task5_id, tenant_id="1001", now=now) == "skipped"
        _ = (task, rows)

    async def test_failure_records_retry_and_truncation(self) -> None:
        """发件箱失败回滚不残留 sent 与通知、失败记录落 failed 截断 512、重试更新同记录、失败记录自身失败只告警。"""
        engine = self._engine()
        instance_id, task = await self._due_task(engine, "fail")
        deadline = task.deadline
        assert deadline is not None
        clock = _Clock(deadline + timedelta(minutes=1))
        failing = self._service(clock=clock, outbox=_FailOnNotificationOutbox())
        summary = await failing.scan_due_tasks(job_ref="job-fail", tenant_id="1001", limit=50, retention_days=30)
        assert summary.scanned == 1 and summary.reminded == 0 and summary.failed == 1

        rows = await self._reminders(instance_id)
        assert len(rows) == 1
        failed_row = rows[0]
        assert failed_row.status == "failed" and failed_row.reminded_at is None
        assert failed_row.error_message is not None and "notification outbox down" in failed_row.error_message
        assert len(await self._timeout_notifications(int(task.id))) == 0  # premise: own-data 本用例任务无超时提醒
        task_after = await self._task(int(task.id))
        assert task_after is not None and task_after.status == "pending"

        # 再次失败：更新同一条 failed 记录的错误摘要（不新插记录）
        second_fail = await self._service(
            clock=clock, outbox=_FailOnNotificationOutbox("second failure")
        ).scan_due_tasks(job_ref="job-fail-1b", tenant_id="1001", limit=50, retention_days=30)
        assert second_fail.scanned == 1 and second_fail.reminded == 0 and second_fail.failed == 1
        rows_second = await self._reminders(instance_id)
        assert len(rows_second) == 1 and int(rows_second[0].id) == int(failed_row.id)
        assert rows_second[0].status == "failed" and rows_second[0].reminded_at is None
        assert rows_second[0].error_message is not None and "second failure" in rows_second[0].error_message

        # 正常发件箱重试：更新同一条 failed 记录为 sent，不新插记录
        retried = await self._service(clock=clock).scan_due_tasks(
            job_ref="job-fail-2", tenant_id="1001", limit=50, retention_days=30
        )
        assert retried.scanned == 1 and retried.reminded == 1 and retried.failed == 0
        rows_after = await self._reminders(instance_id)
        assert len(rows_after) == 1
        assert int(rows_after[0].id) == int(failed_row.id)
        assert rows_after[0].status == "sent" and rows_after[0].reminded_at == clock.now
        assert rows_after[0].error_message is None
        notified = await self._timeout_notifications(int(task.id))
        assert len(notified) == 1

        # 失败原因超长截断 512
        instance_long, task_long = await self._due_task(engine, "fail_long")
        long_deadline = task_long.deadline
        assert long_deadline is not None
        long_clock = _Clock(long_deadline + timedelta(minutes=1))
        long_failing = self._service(clock=long_clock, outbox=_FailOnNotificationOutbox("x" * 700))
        long_summary = await long_failing.scan_due_tasks(
            job_ref="job-fail-long", tenant_id="1001", limit=50, retention_days=30
        )
        assert long_summary.failed == 1
        long_rows = await self._reminders(instance_long)
        assert len(long_rows) == 1 and long_rows[0].status == "failed"
        assert long_rows[0].error_message is not None and len(long_rows[0].error_message) == 512

        # 失败记录写库自身失败：只告警不抛出，摘要仍计 failed
        instance_broken, _ = await self._due_task(engine, "fail_record")
        broken_deadline = await self._task((await self._pending(instance_broken))[0].id)
        assert broken_deadline is not None and broken_deadline.deadline is not None

        async def broken_get(repo: WfTaskReminderRepository, task_id: int, reminder_key: str) -> WfTaskReminder | None:
            del repo, task_id, reminder_key
            raise RuntimeError("reminder db down")

        self.monkeypatch.setattr(WfTaskReminderRepository, "get_by_task_key", broken_get)
        broken_summary = await self._service(
            clock=_Clock(broken_deadline.deadline + timedelta(minutes=1)), outbox=_FailOnNotificationOutbox()
        ).scan_due_tasks(job_ref="job-broken", tenant_id="1001", limit=50, retention_days=30)
        assert broken_summary.failed >= 1 and broken_summary.reminded == 0
        assert len(await self._reminders(instance_broken)) == 0  # premise: own-data 本用例实例无提醒记录


class TestReminderCleanupAndMetrics(_ReminderCase):
    """保留期清理与指标 / 可观测分支。"""

    async def test_cleanup_retention_only_terminal_sent(self) -> None:
        """只软删已 sent、超保留期且关联任务非 pending 或实例终态的提醒记录；活跃与 failed 不清理。"""
        engine = self._engine()
        clock = _Clock(utc_now())
        service = self._service(clock=clock)
        old = clock.now - timedelta(days=40)
        now = clock.now + timedelta(days=2)

        # a 活跃待办已提醒（提醒时间设为旧值，但任务 pending 且实例 running）→ 永不清理
        active_instance, active_task = await self._due_task(engine, "clean_active")
        assert await service._remind_one(task_id=int(active_task.id), tenant_id="1001", now=now) == "reminded"

        # b 任务 done 且已提醒超期 → 清理
        done_instance, done_task = await self._due_task(engine, "clean_done")
        assert await service._remind_one(task_id=int(done_task.id), tenant_id="1001", now=now) == "reminded"
        await self._set_task(int(done_task.id), status="done", completed_at=now)

        # c 实例终态（任务仍 pending）且已提醒超期 → 清理
        finished_instance, finished_task = await self._due_task(engine, "clean_finished")
        assert await service._remind_one(task_id=int(finished_task.id), tenant_id="1001", now=now) == "reminded"
        await self._set_instance(finished_instance, status="finished")

        # d failed 记录（任务 done）→ 不自动清理
        failed_instance, failed_task = await self._due_task(engine, "clean_failed")
        async with _open_session() as session, session.begin():
            repo = WfTaskReminderRepository(session)
            values: ConcurrentStableDict[str, object] = ConcurrentStableDict()
            values.set("task_id", int(failed_task.id))
            values.set("instance_id", failed_instance)
            values.set("reminder_key", TASK_REMINDER_KEY_DEADLINE)
            values.set("threshold_days", 2)
            values.set("status", "failed")
            values.set("reminded_at", None)
            values.set("error_message", "old failure")
            await repo.insert_if_absent(
                values, match=repo.task_key_where(int(failed_task.id), TASK_REMINDER_KEY_DEADLINE)
            )
        await self._set_task(int(failed_task.id), status="done", completed_at=now)

        # e 任务 canceled 且已提醒但未超期 → 不清理
        canceled_instance, canceled_task = await self._due_task(engine, "clean_canceled")
        assert await service._remind_one(task_id=int(canceled_task.id), tenant_id="1001", now=now) == "reminded"
        await self._set_task(int(canceled_task.id), status="canceled")

        # 把 a / b / c / d 的提醒记录时间调旧（e 保持当前时间）
        for instance_id in (active_instance, done_instance, finished_instance, failed_instance):
            async with _open_session() as session, session.begin():
                rows = await self._reminders(instance_id)
                for row in rows:
                    updated = await WfTaskReminderRepository(session).update_where(
                        ConcurrentStableList((WfTaskReminder.id == int(row.id),)),
                        values=ConcurrentStableDict({"reminded_at": old}),
                    )
                    assert updated == 1

        original_soft_delete = WfTaskReminderRepository.soft_delete

        async def miss_delete(repo: WfTaskReminderRepository, item_id: int) -> bool:
            del repo, item_id
            return False

        self.monkeypatch.setattr(WfTaskReminderRepository, "soft_delete", miss_delete)
        assert await service.cleanup_sent_reminders(retention_days=30, limit=100) == 0
        self.monkeypatch.setattr(WfTaskReminderRepository, "soft_delete", original_soft_delete)

        cleaned = await service.cleanup_sent_reminders(retention_days=30, limit=100)
        assert cleaned == 2

        def _row(rows: ConcurrentStableList[WfTaskReminder], task_id: int) -> WfTaskReminder:
            return next(row for row in rows if int(row.task_id) == task_id)

        active_row = _row(await self._reminders(active_instance, include_deleted=True), int(active_task.id))
        done_row = _row(await self._reminders(done_instance, include_deleted=True), int(done_task.id))
        finished_row = _row(await self._reminders(finished_instance, include_deleted=True), int(finished_task.id))
        failed_row = _row(await self._reminders(failed_instance, include_deleted=True), int(failed_task.id))
        canceled_row = _row(await self._reminders(canceled_instance, include_deleted=True), int(canceled_task.id))
        assert active_row.deleted_at is None
        assert done_row.deleted_at is not None
        assert finished_row.deleted_at is not None
        assert failed_row.deleted_at is None and failed_row.status == "failed"
        assert canceled_row.deleted_at is None

        # 活跃任务已提醒，后续扫描不重复
        rescan = await service.scan_due_tasks(job_ref="job-clean-rescan", tenant_id="1001", limit=50, retention_days=30)
        assert rescan.reminded == 0

    async def test_metrics_ok_error_and_broken_branch(self) -> None:
        """指标：正常 ok、失败 error、指标出口抛错只告警；默认发件箱分支（outbox=None）。"""
        engine = self._engine()
        now = utc_now()

        ok_metrics = RecordingMetrics()
        ok_instance, ok_task = await self._due_task(engine, "metric_ok")
        ok_clock = _Clock(ok_task.deadline + timedelta(minutes=1)) if ok_task.deadline is not None else _Clock(now)
        ok_service = self._service(clock=ok_clock, metrics=ok_metrics, outbox=None)
        ok_summary = await ok_service.scan_due_tasks(job_ref="metric-ok", tenant_id="1001", limit=50, retention_days=30)
        assert ok_summary.reminded == 1
        names = [item[0] for item in ok_metrics.counters]
        assert "bms_workflow_engine_execute_total" in names
        ok_entry = next(item for item in ok_metrics.counters if item[0] == "bms_workflow_engine_execute_total")
        labels = cast("Any", ok_entry[2])
        assert labels.get("operation") == "task_scan" and labels.get("result") == "ok"
        _ = ok_instance

        err_metrics = RecordingMetrics()
        err_instance, err_task = await self._due_task(engine, "metric_err")
        assert err_task.deadline is not None
        err_clock = _Clock(err_task.deadline + timedelta(minutes=1))
        err_summary = await self._service(
            clock=err_clock, metrics=err_metrics, outbox=_FailOnNotificationOutbox()
        ).scan_due_tasks(job_ref="metric-err", tenant_id="1001", limit=50, retention_days=30)
        assert err_summary.failed == 1
        err_entry = next(item for item in err_metrics.counters if item[0] == "bms_workflow_engine_execute_total")
        err_labels = cast("Any", err_entry[2])
        assert err_labels.get("operation") == "task_scan" and err_labels.get("result") == "error"
        _ = err_instance

        # 指标出口抛错只告警，不影响扫描返回
        broken_instance, broken_task = await self._due_task(engine, "metric_broken")
        assert broken_task.deadline is not None
        broken_summary = await self._service(
            clock=_Clock(broken_task.deadline + timedelta(minutes=1)),
            metrics=_BrokenMetrics(),
        ).scan_due_tasks(job_ref="metric-broken", tenant_id="1001", limit=50, retention_days=30)
        assert broken_summary.reminded >= 1
        _ = broken_instance

        # 无指标出口分支
        none_instance, none_task = await self._due_task(engine, "metric_none")
        assert none_task.deadline is not None
        none_summary = await self._service(
            clock=_Clock(none_task.deadline + timedelta(minutes=1)), metrics=None
        ).scan_due_tasks(job_ref="metric-none", tenant_id="1001", limit=50, retention_days=30)
        assert none_summary.reminded >= 1
        _ = none_instance
