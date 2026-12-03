"""外发调度：渠道过滤 / 免打扰 / 地址解析 / 渲染 / 日志 / 作业提交的唯一入口。

调度器只负责「受理」，不负责发送（发送在 worker）：它要做的是**判定一次**（渠道开关与免打扰
只判一次，通知组把已读偏好传进来避免二次跨服务读）、落一条终态或待发日志、提交一个作业。
本文件把作业提交器与收件人解析都换成记录型业务端口替身，库仍是共享租户库。
"""

# 本文件断言作业负载里的嵌套字段（负载值类型由产品代码决定），故放开下标判定。
# pyright: reportIndexIssue=false

from __future__ import annotations

from datetime import datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict
from bms_core.core.config import AliyunSmsSettings, SmsSettings
from bms_core.core.context import reset_current_tenant_id, set_current_tenant_id
from bms_core.core.exceptions import (
    ChannelConfigInvalidError,
    MailTemplateNotFoundError,
    ParamError,
)
from bms_core.i18n.base import get_default_locale
from bms_core.notification.preference import NotificationPreference
from bms_notification.domains.notification.delivery_constants import (
    DELIVERY_STATUS_FAILED,
    DELIVERY_STATUS_PENDING,
    DELIVERY_STATUS_SKIPPED,
    MAIL_JOB_TYPE,
    SMS_JOB_TYPE,
)
from bms_notification.domains.notification.services.outbound import (
    CHANNEL_EMAIL,
    CHANNEL_SMS,
    DefaultJobSubmitter,
    DispatchRequest,
    OutboundDispatchService,
    mask_sensitive,
)
from bms_notification.domains.notification.services.recipient import RecipientInfo
from tests_support.notification import (
    RecordingJobSubmitter,
    StaticPreference,
    StaticRecipient,
    seed_mail_template,
    seed_sms_template,
)
from tests_support.service_cases import NotificationDbCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3438)

_NOW = datetime(2026, 3, 1, 12, 0)


def _preference(*, email: bool = True, sms: bool = True, quiet: bool = False) -> NotificationPreference:
    """构造通知偏好（可指定渠道开关与免打扰）。

    Args:
        email: 邮件渠道开关。
        sms: 短信渠道开关。
        quiet: 是否落在 11:00-13:00 的免打扰时段（配合 `_NOW`）。

    Returns:
        NotificationPreference: 偏好。
    """
    return NotificationPreference(
        channels=ConcurrentStableFrozenDict({"inbox": True, "email": email, "sms": sms}),
        dnd_enabled=quiet,
        dnd_start="11:00" if quiet else "00:00",
        dnd_end="13:00" if quiet else "00:00",
        timezone="UTC",
    )


def _email(**changes: object) -> DispatchRequest:
    """构造一次邮件外发请求。

    Args:
        **changes: 覆盖字段。

    Returns:
        DispatchRequest: 外发请求。
    """
    values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"channel": CHANNEL_EMAIL, "title": "主题", "content": "<p>正文</p>", "recipient": "to@example.com"}
    )
    values.update(changes)
    return DispatchRequest(**values)  # pyright: ignore[reportArgumentType]


def _sms(**changes: object) -> DispatchRequest:
    """构造一次短信外发请求。

    Args:
        **changes: 覆盖字段。

    Returns:
        DispatchRequest: 外发请求。
    """
    values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"channel": CHANNEL_SMS, "recipient": "13800000000", "template_code": "b80_absent"}
    )
    values.update(changes)
    return DispatchRequest(**values)  # pyright: ignore[reportArgumentType]


class TestMaskSensitive(ServiceUnitCase):
    """短信正文脱敏（连续 4 位以上数字）。"""

    def test_masks_digit_runs(self) -> None:
        """4 位及以上数字打码，短数字保持。"""
        assert mask_sensitive("验证码 123456，订单 123") == "验证码 ****，订单 123"

    def test_none_passthrough(self) -> None:
        """None 原样返回（日志列可空）。"""
        assert mask_sensitive(None) is None


class _OutboundCase(NotificationDbCase):
    """外发用例共用：三端口替身与调度器工厂。"""

    jobs: RecordingJobSubmitter
    recipient: StaticRecipient

    async def setup_layer(self) -> None:
        """开会话并装配作业提交器与收件人替身（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.jobs = RecordingJobSubmitter()
        self.recipient = StaticRecipient(RecipientInfo(phone="13900000000", locale="en-US"))

    def service(
        self,
        *,
        preference: StaticPreference | None = None,
        jobs: RecordingJobSubmitter | None = None,
        sms_settings: SmsSettings | None = None,
        recipient: StaticRecipient | None = None,
    ) -> OutboundDispatchService:
        """构造调度器。

        Args:
            preference: 偏好读取替身（缺省全开）。
            jobs: 作业提交器替身（缺省本用例的记录型）。
            sms_settings: 短信配置（缺省阿里云、无内置模板 ID）。

        Returns:
            OutboundDispatchService: 调度器。
        """
        return OutboundDispatchService(
            self.session,
            preference=preference or StaticPreference(),  # pyright: ignore[reportArgumentType]
            recipient_resolver=recipient or self.recipient,  # pyright: ignore[reportArgumentType]
            sms_settings=sms_settings or SmsSettings(aliyun=AliyunSmsSettings(sign_name="BMS")),
            jobs=jobs or self.jobs,
            now=_NOW,
        )


class TestMailDispatch(_OutboundCase):
    """邮件受理（raw / 模板 / 缺模板）。"""

    async def test_raw_mail_creates_pending_log_and_job(self) -> None:
        """raw 邮件：落 pending 日志、提交作业（正文进负载，日志不存正文）。"""
        outcome = await self.service().dispatch(_email())

        assert outcome.status == DELIVERY_STATUS_PENDING
        assert outcome.log_id is not None
        payload = self.jobs.records[0]["payload"]
        assert payload["kind"] == "mail"
        assert payload["title"] == "主题"
        assert payload["content"] == "<p>正文</p>"
        assert payload["html"] is False
        assert self.jobs.types() == [MAIL_JOB_TYPE]

    async def test_template_mail_renders_html(self) -> None:
        """模板邮件：按语言渲染后以 HTML 提交（主题带渲染结果）。"""
        code = f"b80.{self.ns.code('tpl')}".lower()
        await seed_mail_template(self.session, code=code, name=code, subject="主题 {{ title }}")
        await self.session.commit()

        outcome = await self.service().dispatch(
            _email(template_code=code, params=ConcurrentStableFrozenDict({"title": "月结"}), html=False)
        )

        assert outcome.status == DELIVERY_STATUS_PENDING
        assert self.jobs.records[0]["payload"]["title"] == "主题 月结"
        assert self.jobs.records[0]["payload"]["html"] is True

    async def test_missing_template_and_empty_title(self) -> None:
        """模板不存在按 70301；raw 主题为空按 10001。"""
        with pytest.raises(MailTemplateNotFoundError):
            await self.service().dispatch(_email(template_code="b80.absent"))

        with pytest.raises(ParamError):
            await self.service().dispatch(_email(title="   "))

    async def test_locale_falls_back_to_recipient_and_default(self) -> None:
        """未显式给语言时取收件人语言；显式地址时取系统默认。"""
        resolver = StaticRecipient(RecipientInfo(email="a@example.com", locale="en-US"))

        await self.service(recipient=resolver).dispatch(_email(recipient=None, user_id=self.user_id()))
        assert self.jobs.records[0]["payload"]["locale"] == "en-US"

        await self.service().dispatch(_email(recipient="x@example.com"))
        assert self.jobs.records[-1]["payload"]["locale"] == get_default_locale()


class TestSmsDispatch(_OutboundCase):
    """短信受理（模板必填 / 厂商 ID / 脱敏）。"""

    async def test_tenant_template_dispatched(self) -> None:
        """租户模板：落 pending 日志（正文脱敏）并以厂商模板要素提交作业。"""
        code = f"b80{self.ns.code('sms')}".replace("-", "_").lower()
        await seed_sms_template(
            self.session,
            code=code,
            channel="aliyun",
            name=code,
            content="验证码 {{ code }}",
            provider_template_id="100002",
        )
        await self.session.commit()

        outcome = await self.service().dispatch(
            _sms(template_code=code, params=ConcurrentStableFrozenDict({"code": "123456"}))
        )

        assert outcome.status == DELIVERY_STATUS_PENDING
        payload = self.jobs.records[0]["payload"]
        assert payload["kind"] == "sms"
        assert payload["provider_template_id"] == "100002"
        assert payload["content"] == "验证码 123456"
        assert self.jobs.types() == [SMS_JOB_TYPE]

    async def test_requires_template_code(self) -> None:
        """短信缺模板 code 按 10001（云短信只支持模板）。"""
        with pytest.raises(ParamError):
            await self.service().dispatch(_sms(template_code=None))

    async def test_builtin_without_provider_id(self) -> None:
        """内置模板未配厂商 ID 按 70305。"""
        with pytest.raises(ChannelConfigInvalidError):
            await self.service().dispatch(_sms(template_code="sms_captcha"))


class TestFiltering(_OutboundCase):
    """渠道开关 / 免打扰 / 事务性消息。"""

    async def test_disabled_channel_records_skipped(self) -> None:
        """渠道关闭且要求落日志：写 skipped 终态、不提交作业。"""
        outcome = await self.service().dispatch(_email(), preference=_preference(email=False))

        assert outcome.status == DELIVERY_STATUS_SKIPPED
        assert outcome.log_id is not None
        assert len(self.jobs.records) == 0

    async def test_disabled_channel_without_record_is_filtered(self) -> None:
        """不要求落日志时直接 filtered（通知组口径：渠道关就不留痕）。"""
        outcome = await self.service().dispatch(
            _email(record_skipped_when_disabled=False), preference=_preference(email=False)
        )

        assert outcome.log_id is None
        assert outcome.status == "filtered"

    async def test_quiet_hours_records_skipped(self) -> None:
        """免打扰命中：skipped 终态、不提交作业。"""
        outcome = await self.service().dispatch(_email(), preference=_preference(quiet=True))

        assert outcome.status == DELIVERY_STATUS_SKIPPED

    async def test_transactional_bypasses_both(self) -> None:
        """事务性消息跳过渠道开关与免打扰（验证码 / 密码重置）。"""
        outcome = await self.service().dispatch(
            _email(transactional=True), preference=_preference(email=False, quiet=True)
        )

        assert outcome.status == DELIVERY_STATUS_PENDING


class TestRecipient(_OutboundCase):
    """收件地址解析与缺失处置。"""

    async def test_missing_recipient_raises_for_api(self) -> None:
        """API 口径：地址缺失按 10001。"""
        with pytest.raises(ParamError):
            await self.service().dispatch(_email(recipient=None, user_id=self.user_id()))

    async def test_missing_recipient_records_failed_for_consumer(self) -> None:
        """消费口径：地址缺失落 failed 终态、不外呼（通知组不因缺地址中断）。"""
        outcome = await self.service().dispatch(
            _email(recipient=None, user_id=self.user_id() + 1, fail_on_missing_recipient=False)
        )

        assert outcome.status == DELIVERY_STATUS_FAILED
        assert outcome.log_id is not None

    async def test_explicit_recipient_skips_resolver(self) -> None:
        """显式地址时不去问平台用户出口（少一次跨服务调用）。"""
        await self.service().dispatch(_email())

        assert len(self.recipient.requested) == 0


class TestIdempotency(_OutboundCase):
    """幂等键回放与失败记录。"""

    async def test_replay_returns_existing(self) -> None:
        """同幂等键重放：回既有记录、不重复落日志、不重复提交作业。"""
        request = _email(idempotency_key=f"{self.ns.code('idem')}-1")

        first = await self.service().dispatch(request)
        await self.session.commit()
        second = await self.service().dispatch(request)

        assert first.log_id == second.log_id
        assert len(self.jobs.records) == 1

    async def test_record_failure_writes_failed_log(self) -> None:
        """失败记录落 failed 终态（原因截断到 512）。"""
        outcome = await self.service().record_failure(_email(), reason="x" * 600)

        assert outcome.status == DELIVERY_STATUS_FAILED
        assert outcome.log_id is not None


class TestTenantKey(_OutboundCase):
    """作业租户主键（从上下文取）。"""

    async def test_valid_tenant_id_passed(self) -> None:
        """上下文租户主键转整数后随作业提交。"""
        token = set_current_tenant_id("1001")
        try:
            await self.service().dispatch(_email())
        finally:
            reset_current_tenant_id(token)

        assert self.jobs.records[0]["tenant_id"] == 1001

    async def test_invalid_and_missing_tenant_id(self) -> None:
        """非法 / 缺失租户主键按空（平台链作业）。"""
        token = set_current_tenant_id("abc")
        try:
            await self.service().dispatch(_email())
        finally:
            reset_current_tenant_id(token)
        token = set_current_tenant_id(None)
        try:
            await self.service().dispatch(_email())
        finally:
            reset_current_tenant_id(token)

        assert [record["tenant_id"] for record in self.jobs.records] == [None, None]


class TestDefaultSubmitter(ServiceUnitCase):
    """真实作业提交器（懒建 runner）。"""

    def test_runner_is_cached(self) -> None:
        """提交器只构建一次 runner（重复提交复用同一实例）。"""
        submitter = DefaultJobSubmitter()

        assert submitter._get_runner() is submitter._get_runner()  # pyright: ignore[reportPrivateUsage]


class TestRecipientResolution(_OutboundCase):
    """收件人解析的短路分支。"""

    async def test_without_user_and_recipient(self) -> None:
        """既无显式地址也无用户主键：直接回空信息（不触发跨服务调用）。"""
        info = await self.service()._resolve_recipient(DispatchRequest(channel=CHANNEL_SMS))  # pyright: ignore[reportPrivateUsage]

        assert info.email is None
        assert info.phone is None
        assert len(self.recipient.requested) == 0
