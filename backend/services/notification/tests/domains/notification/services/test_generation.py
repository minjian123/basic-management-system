"""通知生成服务：站内信落库与 `notification.sent` 同事务入发件箱。

生成服务是消费侧专属（事务归调用方）：它只 `flush` 不提交，事件必须与业务行同一事务写入，
否则「站内信存在但事件丢了」会让下游联动与审计静默缺失。
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from bms_core.models.outbox import SysOutbox
from bms_core.notification.request import NotificationRequest
from bms_notification.domains.notification.services.generation import (
    NOTIFICATION_SENT_EVENT,
    NotificationGenerationService,
)
from tests_support.notification import RecordingOutbox
from tests_support.service_cases import NotificationDbCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3431)


class _GenerationCase(NotificationDbCase):
    """生成服务用例共用：用户主键与租户主键。"""

    uid: int
    tenant_id: str = "1001"

    async def setup_layer(self) -> None:
        """开会话并派生用户主键（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.uid = self.user_id()

    def service(self, outbox: RecordingOutbox | None = None) -> NotificationGenerationService:
        """构造生成服务。

        Args:
            outbox: 发件箱替身（None 走真实 SQL 实现）。

        Returns:
            NotificationGenerationService: 服务实例。
        """
        return NotificationGenerationService(self.session, outbox=outbox)  # pyright: ignore[reportArgumentType]


class TestCreate(_GenerationCase):
    """落库与事件载荷。"""

    async def test_row_and_event_in_one_transaction(self) -> None:
        """落一条未读站内信，并在同一事务里写一条 `notification.sent`。"""
        outbox = RecordingOutbox()

        row = await self.service(outbox).create(
            NotificationRequest(user_id=self.uid, title="月结待办", type="approval", biz_type="approval", biz_id="42"),
            tenant_id=self.tenant_id,
        )

        assert row.user_id == self.uid
        assert bool(row.is_read) is False
        assert row.created_at is not None
        assert outbox.types() == [NOTIFICATION_SENT_EVENT]
        event = outbox.last()
        assert event.tenant_id == self.tenant_id
        assert event.aggregate_key == f"notification:{self.uid}"
        assert event.payload["user_id"] == str(self.uid)
        assert event.payload["type"] == "approval"
        assert event.payload["biz_type"] == "approval"

    async def test_event_payload_omits_empty_biz_type(self) -> None:
        """无业务类型时不写该键（载荷只保留有值字段）。"""
        outbox = RecordingOutbox()

        await self.service(outbox).create(
            NotificationRequest(user_id=self.uid, title="系统通知"), tenant_id=self.tenant_id
        )

        assert "biz_type" not in outbox.last().payload

    async def test_default_outbox_persists_pending_event(self) -> None:
        """未注入发件箱时用真实 SQL 实现：事件真的落进发件箱（不是丢弃）。"""
        _ = self.app  # 局部组件应用壳登记生产同款事件契约（发件箱签发校验依赖）
        await self.service().create(NotificationRequest(user_id=self.uid, title="真实发件箱"), tenant_id=self.tenant_id)
        await self.session.commit()

        rows = (
            (await self.session.execute(select(SysOutbox).where(SysOutbox.aggregate_key == f"notification:{self.uid}")))
            .scalars()
            .all()
        )

        assert len(rows) == 1
        assert rows[0].event_type == NOTIFICATION_SENT_EVENT
        assert str(rows[0].tenant_id) == self.tenant_id


class TestRequestContract(ServiceUnitCase):
    """请求契约默认值（构造期即定，服务层不重复校验）。"""

    def test_request_defaults(self) -> None:
        """类型缺省 system、正文缺省空、可选业务字段为空。"""
        request = NotificationRequest(user_id=1, title="t")

        assert request.type == "system"
        assert request.content == ""
        assert request.biz_type is None
        assert request.sms_params is None
