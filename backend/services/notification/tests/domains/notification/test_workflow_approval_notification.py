"""通知组消费审批通知与 approval.todo 联动测试（Kiwi 3593，05_01）。

覆盖：
- 以 workflow 契约形状的 `notification.requested`（`type=approval`、`biz_type=wf_task`、
  `biz_id=<task_id>`、标题 / 正文 / 收件人 / 租户位）经既有 `NotificationRequestConsumer` 消费：
  落 `sys_notification`、写 `notification.sent`、推送 `notification.new` 与 `approval.todo`；
- 记录替身断言推送事件名、目标用户与负载字段（title / type / biz_type / biz_id / created_at）；
- 免打扰时段站内信仍落库但跳过实时推送；站内信渠道关闭不落库不发事件不推送；
  非审批类型不发布 `approval.todo`；
- 同一事件重复投递经既有 `EventConsumeDedup` 去重语义只消费一次（只落一条 / 只推一次）。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.db.session import DbSession
from bms_core.events.base import EventEnvelope
from bms_core.events.dedup import EventConsumeDedup
from bms_core.notification.preference import NotificationPreference
from bms_notification.domains.notification.consumers import NOTIFICATION_GROUP, NotificationRequestConsumer
from bms_notification.domains.notification.models.notification import SysNotification
from tests_support.notification import (
    FakeTenantLookup,
    RecordingJobSubmitter,
    RecordingOutbox,
    RecordingRealtime,
    StaticPreference,
    StaticRecipient,
)
from tests_support.service_cases import NotificationDbCase

pytestmark = pytest.mark.kiwi_id(3593)

_EVENT = "notification.requested"


class _QuietPreference:
    """命中免打扰的偏好替身（不依赖当前时间）。"""

    def channel_enabled(self, channel: str) -> bool:
        del channel
        return True

    def in_quiet_hours(self, now_utc: object) -> bool:
        del now_utc
        return True


class _FakeRedis:
    """最小 Redis 替身（只支撑 `EventConsumeDedup.seen` / `remember` 的 EXISTS / SET）。"""

    def __init__(self) -> None:
        self.keys: ConcurrentStableDict[str, str] = ConcurrentStableDict()

    async def exists(self, key: str) -> int:
        return 1 if key in self.keys else 0

    async def set(self, key: str, value: str, *, ex: int | None = None) -> bool:
        del ex
        self.keys.set(key, value)
        return True


def _workflow_payload(
    uid: int, *, event_type: str = "approval", task_id: str = "123456789"
) -> ConcurrentStableDict[str, object]:
    """workflow 审批待办通知契约形状载荷。"""
    return ConcurrentStableDict(
        {
            "user_id": str(uid),
            "title": "待办审批：唯一审批",
            "type": event_type,
            "content": "流程 leave 的业务单据 apply/B-1 到达审批节点「唯一审批」，请及时处理。",
            "biz_type": "wf_task",
            "biz_id": task_id,
        }
    )


def _event(
    payload: ConcurrentStableDict[str, object],
    *,
    tenant_id: str | None = "1001",
    event_id: str | None = None,
) -> EventEnvelope:
    return EventEnvelope(event_type=_EVENT, payload=payload, tenant_id=tenant_id, event_id=event_id or uuid4().hex)


class _ConsumeCase(NotificationDbCase):
    """消费用例基类：共享租户库会话 + 各业务端口替身。"""

    uid: int
    outbox: RecordingOutbox
    realtime: RecordingRealtime
    jobs: RecordingJobSubmitter

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self.uid = self.user_id()
        self.outbox = RecordingOutbox()
        self.realtime = RecordingRealtime()
        self.jobs = RecordingJobSubmitter()

    def opener(self) -> Any:
        session = self.session

        def _open(tenant: object) -> Any:
            del tenant

            @asynccontextmanager
            async def _scope() -> AsyncGenerator[DbSession]:
                yield session

            return _scope()

        return _open

    def consumer(self, **overrides: object) -> NotificationRequestConsumer:
        options: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "preference": StaticPreference(),
                "realtime": self.realtime,
                "recipient_resolver": StaticRecipient(),
                "outbound_jobs": self.jobs,
                "outbox": self.outbox,
                "tenant_lookup": FakeTenantLookup(),
                "session_opener": self.opener(),
            }
        )
        for key, value in overrides.items():
            options.set(key, value)
        return NotificationRequestConsumer(**options)  # pyright: ignore[reportArgumentType]

    async def _inbox_rows(self) -> ConcurrentStableList[SysNotification]:
        rows = (
            (await self.session.execute(select(SysNotification).where(SysNotification.user_id == self.uid)))
            .scalars()
            .all()
        )
        return ConcurrentStableList(rows)


class TestWorkflowApprovalNotificationConsumption(_ConsumeCase):
    """workflow 审批通知消费、偏好过滤与去重。"""

    async def test_consumes_workflow_approval_request_and_pushes_todo(self) -> None:
        await self.consumer().consume(_event(_workflow_payload(self.uid)))

        rows = await self._inbox_rows()
        assert len(rows) == 1
        row = rows[0]
        assert row.title == "待办审批：唯一审批" and row.type == "approval"
        assert row.biz_type == "wf_task" and row.biz_id == "123456789"
        assert "到达审批节点「唯一审批」" in row.content and row.is_read is False
        assert self.outbox.types() == ["notification.sent"]
        assert self.outbox.last().payload["user_id"] == str(self.uid)
        assert self.realtime.names() == ["notification.new", "approval.todo"]
        for pushed in self.realtime.events:
            assert pushed.user_id == str(self.uid)
            data = dict(pushed.data)
            assert data["title"] == "待办审批：唯一审批"
            assert data["type"] == "approval" and data["biz_type"] == "wf_task"
            assert data["biz_id"] == "123456789" and "created_at" in data

    async def test_quiet_hours_skip_push_but_keep_inbox(self) -> None:
        consumer = self.consumer(preference=StaticPreference(_QuietPreference()))

        await consumer.consume(_event(_workflow_payload(self.uid)))

        rows = await self._inbox_rows()
        assert len(rows) == 1
        assert self.outbox.types() == ["notification.sent"]
        assert self.realtime.events == ConcurrentStableList()

    async def test_inbox_channel_disabled_skips_all(self) -> None:
        preference = NotificationPreference(
            channels=ConcurrentStableFrozenDict({"inbox": False, "email": False, "sms": False})
        )

        await self.consumer(preference=StaticPreference(preference)).consume(_event(_workflow_payload(self.uid)))

        assert await self._inbox_rows() == ConcurrentStableList()
        assert self.outbox.events == ConcurrentStableList()
        assert self.realtime.events == ConcurrentStableList()

    async def test_non_approval_type_only_pushes_notification_new(self) -> None:
        await self.consumer().consume(_event(_workflow_payload(self.uid, event_type="system")))

        rows = await self._inbox_rows()
        assert len(rows) == 1 and rows[0].type == "system"
        assert self.realtime.names() == ["notification.new"]

    async def test_duplicate_delivery_dedup_uses_existing_mechanism(self) -> None:
        dedup = EventConsumeDedup(ttl=600, client=cast("Any", _FakeRedis()))
        consumer = self.consumer()
        event = _event(_workflow_payload(self.uid), event_id=self.slug("dup_event"))

        async def deliver(item: EventEnvelope) -> None:
            if await dedup.seen(group=NOTIFICATION_GROUP, event_id=item.event_id or ""):
                return
            await consumer.consume(item)
            await dedup.remember(group=NOTIFICATION_GROUP, event_id=item.event_id or "")

        await deliver(event)
        await deliver(event)

        rows = await self._inbox_rows()
        assert len(rows) == 1
        assert self.outbox.types() == ["notification.sent"]
        assert self.realtime.names() == ["notification.new", "approval.todo"]
