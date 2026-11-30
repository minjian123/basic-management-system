"""通知请求事件与发件箱助手（Kiwi 2927）。

为什么钉住：业务方**不直写通知表**，只发 `notification.requested`，且必须与业务写同事务进发件箱——
否则会出现「业务成功但通知丢失」或「业务回滚但通知已发」。
信封三处校验是防脏数据的唯一闸门：类型必须在闭集内、标题去空白后不得为空、租户位必须能解析（通知按租户库隔离）。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false

from __future__ import annotations

from datetime import datetime
from typing import cast

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.db.session import DbSession
from bms_core.events.base import EventEnvelope
from bms_core.notification import request as request_module
from bms_core.notification.request import (
    NOTIFICATION_REQUESTED_EVENT,
    NotificationRequest,
    _default_outbox,
    build_requested_envelope,
    enqueue_notification_request,
)
from bms_core.outbox.base import BaseOutboxStore, DeadLetterRecord, DeadLetterStat, OutboxRecord
from bms_core.outbox.store import SqlOutboxStore
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2927)


class _RecordingOutbox(BaseOutboxStore):
    """发件箱存储替身：记录入参并回事件 ID（业务端口替身，非引擎 / 会话替身）。"""

    auto_register = False
    plugin_name = "recording"

    def __init__(self, *, event_id: str) -> None:
        """初始化。

        Args:
            event_id: 预设事件 ID。
        """
        self.event_id = event_id
        self.sessions: ConcurrentStableList[DbSession] = ConcurrentStableList()
        self.envelopes: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()

    async def enqueue(self, session: DbSession, event: EventEnvelope) -> str:
        """记录会话与信封。

        Args:
            session: 业务事务会话。
            event: 事件信封。

        Returns:
            str: 预设事件 ID。
        """
        self.sessions.append(session)
        self.envelopes.append(event)
        return self.event_id

    async def claim_pending(
        self, session: DbSession, *, now: datetime, limit: int
    ) -> ConcurrentStableList[OutboxRecord]:
        """本用例只验证写入路径。"""
        del session, now, limit
        raise AssertionError("通知请求用例不应取待投递")

    async def mark_delivered(self, session: DbSession, event_id: str) -> None:
        """本用例只验证写入路径。"""
        del session, event_id
        raise AssertionError("通知请求用例不应标记投递")

    async def mark_failed(
        self, session: DbSession, event_id: str, error: str, *, max_retries: int, backoff: float
    ) -> bool:
        """本用例只验证写入路径。"""
        del session, event_id, error, max_retries, backoff
        raise AssertionError("通知请求用例不应标记失败")

    async def replay(
        self,
        session: DbSession,
        *,
        event_id: str | None = None,
        event_type: str | None = None,
        aggregate_key: str | None = None,
        since: datetime | None = None,
        limit: int | None = None,
    ) -> int:
        """本用例只验证写入路径。"""
        del session, event_id, event_type, aggregate_key, since, limit
        raise AssertionError("通知请求用例不应重放")

    async def list_dead_letters(
        self,
        session: DbSession,
        *,
        status: str | None = None,
        source: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[ConcurrentStableList[DeadLetterRecord], int]:
        """本用例只验证写入路径。"""
        del session, status, source, offset, limit
        raise AssertionError("通知请求用例不应查死信看板")

    async def get_dead_letter(self, session: DbSession, dead_letter_id: int) -> DeadLetterRecord | None:
        """本用例只验证写入路径。"""
        del session, dead_letter_id
        raise AssertionError("通知请求用例不应查死信详情")

    async def set_dead_letter_status(self, session: DbSession, dead_letter_id: int, status: str) -> bool:
        """本用例只验证写入路径。"""
        del session, dead_letter_id, status
        raise AssertionError("通知请求用例不应改死信状态")

    async def backlog(self, session: DbSession) -> int:
        """本用例只验证写入路径。"""
        del session
        raise AssertionError("通知请求用例不应查积压")

    async def dead_letter_stats(self, session: DbSession) -> ConcurrentStableList[DeadLetterStat]:
        """本用例只验证写入路径。"""
        del session
        raise AssertionError("通知请求用例不应查死信统计")


class TestPayload(UnitCase):
    """事件负载：只写非空可选字段。"""

    def test_minimal_request_writes_three_fields(self) -> None:
        """只有收件人 / 标题 / 类型时，其余可选字段不写（消费侧按缺失取默认）。"""
        payload = NotificationRequest(user_id=42, title="标题").to_payload()

        assert dict(payload) == {"user_id": "42", "title": "标题", "type": "system"}

    def test_full_request_writes_optional_fields(self) -> None:
        """正文与业务位 / 邮件 / 短信模板都带上；短信参数转普通字典（事件负载可 JSON 化）。"""
        payload = NotificationRequest(
            user_id=42,
            title="审批通过",
            type="approval",
            content="你的申请已通过",
            biz_type="approval",
            biz_id="100",
            email="a@example.com",
            phone="13800000000",
            sms_template_code="sms_notice",
            sms_params=ConcurrentStableFrozenDict({"no": "100"}),
        ).to_payload()

        assert dict(payload) == {
            "user_id": "42",
            "title": "审批通过",
            "type": "approval",
            "content": "你的申请已通过",
            "biz_type": "approval",
            "biz_id": "100",
            "email": "a@example.com",
            "phone": "13800000000",
            "sms_template_code": "sms_notice",
            "sms_params": {"no": "100"},
        }


class TestEnvelope(UnitCase):
    """信封：类型 / 标题 / 租户位校验与保真字段。"""

    def test_builds_envelope_with_explicit_tenant(self) -> None:
        """显式租户位优先；聚合键按收件用户保序；版本取 1.1.0。"""
        envelope = build_requested_envelope(NotificationRequest(user_id=42, title="  待办  "), tenant_id="1001")

        assert envelope.event_type == NOTIFICATION_REQUESTED_EVENT
        assert envelope.tenant_id == "1001"
        assert envelope.aggregate_key == "notification:42"
        assert envelope.event_version == "1.1.0"
        assert envelope.event_id is None
        assert envelope.occurred_at is None

    def test_uses_current_tenant_when_not_passed(self) -> None:
        """未显式传租户位时取当前上下文。"""
        self.monkeypatch.setattr(request_module, "get_current_tenant_id", lambda: "888")

        envelope = build_requested_envelope(NotificationRequest(user_id=1, title="t"), tenant_id=None)

        assert envelope.tenant_id == "888"

    def test_rejects_unknown_type(self) -> None:
        """类型不在闭集内即参数错（10001），不落发件箱。"""
        with pytest.raises(ParamError) as exc:
            build_requested_envelope(NotificationRequest(user_id=1, title="t", type="ghost"), tenant_id="1001")

        assert exc.value.code == 10001

    def test_rejects_blank_title(self) -> None:
        """标题去空白后为空即拒。"""
        with pytest.raises(ParamError):
            build_requested_envelope(NotificationRequest(user_id=1, title="   "), tenant_id="1001")

    def test_rejects_missing_tenant(self) -> None:
        """租户位缺失即拒（通知按租户库隔离，不能落到无租户库）。"""
        self.monkeypatch.setattr(request_module, "get_current_tenant_id", lambda: None)

        with pytest.raises(ParamError):
            build_requested_envelope(NotificationRequest(user_id=1, title="t"), tenant_id=None)


class TestEnqueue(UnitCase):
    """发件箱助手：写注入的存储，未注入时构造 SQL 实现。"""

    async def test_enqueues_into_injected_store(self) -> None:
        """把构造好的信封交给注入的发件箱，并原样回事件 ID。"""
        outbox = _RecordingOutbox(event_id="evt-1")
        session = cast("DbSession", object())

        event_id = await enqueue_notification_request(
            session, NotificationRequest(user_id=42, title="t"), tenant_id="1001", outbox=outbox
        )

        assert event_id == "evt-1"
        assert list(outbox.sessions) == [session]
        envelope = next(iter(outbox.envelopes))
        assert envelope.tenant_id == "1001"
        assert envelope.payload["user_id"] == "42"

    def test_default_outbox_is_sql_implementation(self) -> None:
        """未注入时按配置构造 SQL 发件箱（不静默回落空实现）。"""
        outbox = _default_outbox()

        assert isinstance(outbox, SqlOutboxStore)


class TestContracts(UnitCase):
    """常量与值对象口径。"""

    def test_event_name_and_defaults(self) -> None:
        """事件名固定；请求缺省类型为系统提示、其余可选字段为空。"""
        request = NotificationRequest(user_id=1, title="t")

        assert NOTIFICATION_REQUESTED_EVENT == "notification.requested"
        assert request.type == "system"
        assert request.content == ""
        assert (request.biz_type, request.biz_id) == (None, None)
        assert (request.email, request.phone) == (None, None)
        assert (request.sms_template_code, request.sms_params) == (None, None)
