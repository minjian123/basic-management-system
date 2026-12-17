"""通知请求消费处理器：载荷解析、租户解析、三渠道分流与异常降级。

一条 `notification.requested` 进来要经过：载荷校验（毒消息转死信）→ 租户解析（按主键定库）→
偏好过滤（渠道开关 / 免打扰）→ 站内信落库 + `notification.sent` → 实时推送 → 邮件 / 短信外发。
处理器无请求态，所有外部依赖都是构造入参的**业务端口**，因此这里全部注入替身、只连共享租户库。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.context import get_tenant_context
from bms_core.core.exceptions import EventConsumeError
from bms_core.db.session import DbSession
from bms_core.events.base import EventEnvelope
from bms_core.notification.preference import NotificationPreference
from bms_notification.domains.notification.consumers import (
    NOTIFICATION_GROUP,
    NotificationRequestConsumer,
    _parse_request,  # pyright: ignore[reportPrivateUsage]
    event_consumer_records,
)
from bms_notification.domains.notification.delivery_constants import MAIL_JOB_TYPE
from bms_notification.domains.notification.models.sms import SysSmsLog
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.notification import (
    FakeTenantLookup,
    RecordingJobSubmitter,
    RecordingOutbox,
    RecordingRealtime,
    StaticPreference,
    StaticRecipient,
    demo_tenant,
)
from tests_support.service_cases import NotificationCase, NotificationDbCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3413)

_EVENT = "notification.requested"


def _event(
    payload: ConcurrentStableDict[str, object],
    *,
    tenant_id: str | None = "1001",
    event_id: str | None = None,
) -> EventEnvelope:
    """构造一条通知请求事件。

    Args:
        payload: 事件载荷。
        tenant_id: 租户主键（None 表示缺租户位）。
        event_id: 事件主键（缺省随机：外发幂等键由它派生，落库用例必须逐例唯一）。

    Returns:
        EventEnvelope: 事件信封。
    """
    return EventEnvelope(event_type=_EVENT, payload=payload, tenant_id=tenant_id, event_id=event_id or uuid4().hex)


def _payload(**values: object) -> ConcurrentStableDict[str, object]:
    """构造事件载荷（`type` 是必填项，缺省补 `system`）。

    Args:
        **values: 字段键值（覆盖缺省值）。

    Returns:
        ConcurrentStableDict[str, object]: 载荷。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict({"type": "system"})
    payload.update(values)
    return payload


class _QuietPreference:
    """命中免打扰的偏好替身（时段判定与墙上时间无关，避免昼夜边界假红）。"""

    def channel_enabled(self, channel: str) -> bool:
        """渠道恒开启。

        Args:
            channel: 渠道名。

        Returns:
            bool: 恒 True。
        """
        del channel
        return True

    def in_quiet_hours(self, now_utc: object) -> bool:
        """免打扰恒命中。

        Args:
            now_utc: 当前时间（忽略）。

        Returns:
            bool: 恒 True。
        """
        del now_utc
        return True


class _FailingJobs:
    """提交即抛错的作业提交器（验证「外发异常不影响站内信」）。"""

    async def submit(
        self,
        session: DbSession,
        *,
        job_type: str,
        payload: ConcurrentStableDict[str, object],
        tenant_id: int | None,
    ) -> int:
        """一律抛错。

        Args:
            session: 会话。
            job_type: 作业类型。
            payload: 负载。
            tenant_id: 租户主键。

        Raises:
            RuntimeError: 恒抛。
        """
        del session, job_type, payload, tenant_id
        raise RuntimeError("作业中心不可用")


class TestDeclarations(ServiceUnitCase):
    """消费组声明与处理器入口。"""

    def test_records_shape(self) -> None:
        """一条声明：通知组、`notification.requested`、非强有序、按工厂独立实例。"""
        records = event_consumer_records()

        assert len(records) == 1
        record = records[0]
        assert record.consumer == NOTIFICATION_GROUP == "notification-inbox"
        assert record.event_type == _EVENT
        assert record.ordered is False
        first = record.handler_factory()
        second = record.handler_factory()
        assert isinstance(first, NotificationRequestConsumer)
        assert first is not second

    def test_event_type_property(self) -> None:
        """处理器的订阅主题与声明一致。"""
        assert NotificationRequestConsumer().event_type == _EVENT


class TestParseRequest(ServiceUnitCase):
    """载荷解析（毒消息在落库前拦下）。"""

    def test_valid_payload_fills_all_fields(self) -> None:
        """合法载荷逐字段映射（用户主键转整数、短信参数转冻结字典）。"""
        request = _parse_request(  # pyright: ignore[reportPrivateUsage]
            _event(
                _payload(
                    user_id="1001",
                    title="  待办提醒  ",
                    type="approval",
                    content="正文",
                    biz_type="approval",
                    biz_id="42",
                    email="a@example.com",
                    phone="13800000000",
                    sms_template_code="sms_captcha",
                    sms_params={"code": "1234"},
                )
            )
        )

        assert request.user_id == 1001
        assert request.title == "待办提醒"
        assert request.type == "approval"
        assert request.email == "a@example.com"
        assert request.sms_template_code == "sms_captcha"
        assert request.sms_params == ConcurrentStableFrozenDict({"code": "1234"})

    def test_empty_optional_text_becomes_none(self) -> None:
        """可选文本给空串按「没给」处理（不落空字符串）。"""
        request = _parse_request(  # pyright: ignore[reportPrivateUsage]
            _event(_payload(user_id="1001", title="标题", email="", phone=""))
        )

        assert request.email is None
        assert request.phone is None

    @pytest.mark.parametrize(
        "payload",
        [
            _payload(title="标题"),
            _payload(user_id="abc", title="标题"),
            _payload(user_id="1001"),
            _payload(user_id="1001", title="   "),
            _payload(user_id="1001", title="x" * 257),
            _payload(user_id="1001", title="标题", type="unknown"),
            _payload(user_id="1001", title="标题", content="x" * 10001),
            _payload(user_id="1001", title="标题", biz_type="x" * 65),
            _payload(user_id="1001", title="标题", phone="1" * 33),
            _payload(user_id="1001", title="标题", sms_params=["a"]),
            _payload(user_id="1001", title="标题", sms_params={f"k{index}": "v" for index in range(51)}),
            _payload(user_id="1001", title="标题", sms_params={"code": 1234}),
            _payload(user_id="1001", title="标题", sms_params={"code": "x" * 513}),
        ],
        ids=[
            "缺用户",
            "用户非数字",
            "缺标题",
            "标题空白",
            "标题超长",
            "类型非法",
            "正文超长",
            "业务类型超长",
            "手机号超长",
            "短信参数非对象",
            "短信参数过多",
            "短信参数值非字符串",
            "短信参数值超长",
        ],
    )
    def test_invalid_payload_rejected(self, payload: ConcurrentStableDict[str, object]) -> None:
        """十三类非法载荷一律 `EventConsumeError`（毒消息转死信，不重试）。"""
        with pytest.raises(EventConsumeError):
            _parse_request(_event(payload))  # pyright: ignore[reportPrivateUsage]


class _ConsumeCase(NotificationDbCase):
    """消费用例共用：会话开合口 + 当天幂等键 + 各端口替身。"""

    uid: int
    outbox: RecordingOutbox
    realtime: RecordingRealtime
    jobs: RecordingJobSubmitter

    async def setup_layer(self) -> None:
        """开会话并派生用户主键（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.uid = self.user_id()
        self.outbox = RecordingOutbox()
        self.realtime = RecordingRealtime()
        self.jobs = RecordingJobSubmitter()

    def opener(self):
        """返回绑定本用例会话的开合口。

        Returns:
            可调用对象：租户上下文 → 异步上下文管理器。
        """
        session = self.session

        def _open(tenant: object):
            del tenant

            @asynccontextmanager
            async def _scope() -> AsyncGenerator[DbSession]:
                yield session

            return _scope()

        return _open

    def consumer(self, **overrides: object) -> NotificationRequestConsumer:
        """构造注入了全部替身的处理器。

        Args:
            **overrides: 覆盖默认替身（如偏好 / 实时推送 / 作业提交器）。

        Returns:
            NotificationRequestConsumer: 处理器。
        """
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
        options.update(overrides)
        return NotificationRequestConsumer(**options)  # pyright: ignore[reportArgumentType]

    async def sms_logs(self) -> ConcurrentStableList[SysSmsLog]:
        """取本用例用户的短信日志（按状态断言用）。

        Returns:
            ConcurrentStableList[SysSmsLog]: 短信日志行。
        """
        from sqlalchemy import select

        rows = (await self.session.execute(select(SysSmsLog).where(SysSmsLog.user_id == self.uid))).scalars().all()
        return ConcurrentStableList(rows)


class TestInboxDelivery(_ConsumeCase):
    """站内信落库 + 事件 + 实时推送。"""

    async def test_inbox_row_event_and_push(self) -> None:
        """默认全渠道开启：落一条未读站内信、发 `notification.sent`、推 `notification.new`。"""
        await self.consumer().consume(_event(_payload(user_id=str(self.uid), title=f"{self.ns.code('in')} 标题")))

        assert self.outbox.types() == ["notification.sent"]
        assert self.outbox.last().payload["user_id"] == str(self.uid)
        assert self.realtime.names() == ["notification.new"]

    async def test_approval_type_pushes_todo_event(self) -> None:
        """审批类通知额外推 `approval.todo`（前端角标据此点亮待办）。"""
        await self.consumer().consume(_event(_payload(user_id=str(self.uid), title="审批待办", type="approval")))

        assert self.realtime.names() == ["notification.new", "approval.todo"]

    async def test_quiet_hours_skip_push_but_keep_row(self) -> None:
        """免打扰只跳过实时推送，站内信仍落库（不得因偏好丢事实）。"""
        consumer = self.consumer(preference=StaticPreference(_QuietPreference()))

        await consumer.consume(_event(_payload(user_id=str(self.uid), title="免打扰")))

        assert self.realtime.names() == []
        assert self.outbox.types() == ["notification.sent"]

    async def test_inbox_channel_disabled_writes_nothing(self) -> None:
        """站内信渠道关闭：不落库、不发事件；其余渠道也关则整体无动作。"""
        preference = NotificationPreference(
            channels=ConcurrentStableFrozenDict({"inbox": False, "email": False, "sms": False})
        )

        await self.consumer(preference=StaticPreference(preference)).consume(
            _event(_payload(user_id=str(self.uid), title="全关"))
        )

        assert len(self.outbox.events) == 0
        assert len(await self.sms_logs()) == 0


class TestExternalDelivery(_ConsumeCase):
    """邮件 / 短信外发（渠道过滤 / 免责 / 失败落日志）。"""

    async def test_email_dispatched_and_sms_failed_without_template(self) -> None:
        """邮件落 pending 并提交作业；短信缺模板记 failed（云短信只支持模板）。"""
        await self.consumer().consume(
            _event(
                _payload(
                    user_id=str(self.uid),
                    title=f"{self.ns.code('mail')} 邮件",
                    email="a@example.com",
                    phone="13800000000",
                )
            )
        )

        assert self.jobs.types() == [MAIL_JOB_TYPE]
        logs = await self.sms_logs()
        assert [row.status for row in logs] == ["failed"]
        assert "template_code" in (logs[0].error_msg or "")

    async def test_sms_template_without_provider_id_records_failure(self) -> None:
        """模板缺厂商 ID 即记失败（配置未就绪时不外呼、不重试）。"""
        await self.consumer().consume(
            _event(
                _payload(
                    user_id=str(self.uid),
                    title="短信",
                    phone="13800000000",
                    sms_template_code="sms_captcha",
                    sms_params={"code": "1234", "minutes": "5"},
                )
            )
        )

        logs = await self.sms_logs()
        assert [row.status for row in logs] == ["failed"]
        assert "厂商模板 ID" in (logs[0].error_msg or "") or "未配置" in (logs[0].error_msg or "")

    async def test_missing_recipient_records_failed_logs(self) -> None:
        """渠道开启但没地址：邮件 / 短信各记一条 failed，不抛错。"""
        await self.consumer().consume(_event(_payload(user_id=str(self.uid), title="无地址")))

        logs = await self.sms_logs()
        assert [row.status for row in logs] == ["failed"]
        assert "收件地址缺失" in (logs[0].error_msg or "")
        assert len(self.jobs.records) == 0

    async def test_dispatch_exception_only_warns(self) -> None:
        """外发是副作用：作业中心异常只告警，站内信照常落库。"""
        await self.consumer(outbound_jobs=_FailingJobs()).consume(
            _event(_payload(user_id=str(self.uid), title="作业不可用", email="a@example.com"))
        )

        assert self.outbox.types() == ["notification.sent"]


class TestResilience(_ConsumeCase):
    """租户解析与失败降级。"""

    async def test_missing_tenant_rejected(self) -> None:
        """缺租户位即 71001 类消费错误（不猜测默认租户）。"""
        with pytest.raises(EventConsumeError):
            await self.consumer().consume(_event(_payload(user_id=str(self.uid), title="x"), tenant_id=None))

    async def test_unknown_tenant_rejected(self) -> None:
        """租户不可解析包成消费错误（含主键，便于定位）。"""
        with pytest.raises(EventConsumeError):
            await self.consumer().consume(_event(_payload(user_id=str(self.uid), title="x"), tenant_id="999999"))

    async def test_preference_failure_falls_back_to_default(self) -> None:
        """偏好读取异常回落默认全开（不得因偏好抖动丢通知）。"""
        consumer = self.consumer(preference=StaticPreference(error=RuntimeError("偏好不可达")))

        await consumer.consume(_event(_payload(user_id=str(self.uid), title="偏好异常")))

        assert self.outbox.types() == ["notification.sent"]

    async def test_realtime_failure_only_warns(self) -> None:
        """推送失败不回滚、不重试（靠重连补偿）。"""
        consumer = self.consumer(realtime=RecordingRealtime(error=RuntimeError("连接已断")))

        await consumer.consume(_event(_payload(user_id=str(self.uid), title="推送失败")))

        assert self.outbox.types() == ["notification.sent"]

    async def test_tenant_context_restored(self) -> None:
        """消费结束后租户上下文复位（处理器无请求态，不得把上下文留给下一条事件）。"""
        before = get_tenant_context()

        await self.consumer().consume(_event(_payload(user_id=str(self.uid), title="上下文")))

        assert get_tenant_context() is before


class TestDefaultHelpers(NotificationCase):
    """按配置懒建的三处进程级单例（不落库、不外呼）。"""

    def test_registry_getter_is_cached(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """引擎注册表懒建且进程内复用。"""
        from bms_core.db.registry import EngineRegistry
        from bms_notification.domains.notification import consumers

        monkeypatch.setattr(consumers, "_registry_cache", None)

        first = consumers._registry()  # pyright: ignore[reportPrivateUsage]
        second = consumers._registry()  # pyright: ignore[reportPrivateUsage]

        assert isinstance(first, EngineRegistry)
        assert first is second

    def test_lookup_getter_is_cached(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """租户源懒建且进程内复用（按 `[tenant].source` 构造，不连库）。"""
        from bms_notification.domains.notification import consumers

        _ = self.app  # 局部组件应用壳登记生产同款插件（租户源解析依赖）
        monkeypatch.setattr(consumers, "_lookup_cache", None)

        first = consumers._lookup()  # pyright: ignore[reportPrivateUsage]
        second = consumers._lookup()  # pyright: ignore[reportPrivateUsage]

        assert first is second
        assert hasattr(first, "by_id")

    async def test_session_opener_opens_by_db_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """默认开合口按租户库键开会话（此处路由到共享库真引擎，不新建引擎）。"""
        from bms_notification.domains.notification import consumers
        from tests_support.shared_access import shared_engine, shared_tenant_url

        engine = shared_engine(shared_tenant_url())
        try:
            monkeypatch.setattr(consumers, "_registry_cache", ExistingEngineRouter(engine))

            async with consumers._default_session_opener(demo_tenant()) as session:  # pyright: ignore[reportPrivateUsage]
                assert session is not None
        finally:
            await engine.dispose()

    def test_default_realtime_resolves_configured_plugin(self) -> None:
        """实时推送按 `[realtime_publisher].provider` 解析（装配态已登记实现）。"""
        from bms_core.ws.base import BaseRealtimePublisher
        from bms_notification.domains.notification import consumers

        _ = self.app  # 局部组件应用壳登记生产同款插件（实时推送解析依赖）
        publisher = consumers._default_realtime()  # pyright: ignore[reportPrivateUsage]

        assert isinstance(publisher, BaseRealtimePublisher)

    def test_default_preference_resolves_configured_plugin(self) -> None:
        """通知偏好按 `[notification_preference].provider` 解析（通知服务自动置 http）。"""
        from bms_core.notification.preference import BaseNotificationPreferenceStore
        from bms_notification.domains.notification import consumers

        store = consumers._default_preference()  # pyright: ignore[reportPrivateUsage]

        assert isinstance(store, BaseNotificationPreferenceStore)

    def test_default_recipient_resolver_is_cached(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """收件人解析器按服务调用客户端构造并缓存（构造即完成，不外呼）。"""
        from bms_notification.domains.notification import consumers
        from bms_notification.domains.notification.services.recipient import RecipientResolver

        _ = self.app  # 局部组件应用壳登记生产同款插件（服务客户端解析依赖）
        monkeypatch.setattr(consumers, "_recipient_resolver_cache", None)

        first = consumers._default_recipient_resolver()  # pyright: ignore[reportPrivateUsage]
        second = consumers._default_recipient_resolver()  # pyright: ignore[reportPrivateUsage]

        assert isinstance(first, RecipientResolver)
        assert first is second
