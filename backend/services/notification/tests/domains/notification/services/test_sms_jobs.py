"""短信发送作业：负载校验、渠道构建、幂等命中与结果回写。

与邮件作业的差异：短信作业按**负载里的渠道**构建通道（阿里云 / 腾讯二选一），未知渠道直接判永久失败；
模板参数顺序与参数值都从负载还原（缺席按空，不报错），因为云厂商只接受模板化下发。
"""

from __future__ import annotations

from typing import cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_notification.domains.notification.channels.base import BaseSmsChannel, ChannelResult
from bms_notification.domains.notification.delivery_constants import SMS_JOB_TYPE
from bms_notification.domains.notification.services.sms_jobs import SmsSendJob
from tests_support.job import job_context
from tests_support.notification import seed_sms_log
from tests_support.service_cases import NotificationDbCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3440)


class _Channel(BaseSmsChannel):
    """短信通道替身：回固定结果或抛异常，并记录实参。"""

    def __init__(self, result: ChannelResult | None = None, *, error: BaseException | None = None) -> None:
        """初始化。

        Args:
            result: 要回的结果（None 时视为成功）。
            error: 调用时抛出的异常。
        """
        self.result = result or ChannelResult(delivered=True)
        self.error = error
        self.calls = 0
        self.last: ConcurrentStableDict[str, object] = ConcurrentStableDict()

    async def send(
        self,
        *,
        phone: str,
        provider_template_id: str,
        params: ConcurrentStableDict[str, str],
        param_keys: ConcurrentStableList[str],
    ) -> ChannelResult:
        """回固定结果或抛异常。

        Args:
            phone: 手机号。
            provider_template_id: 厂商模板 ID。
            params: 参数。
            param_keys: 参数顺序。

        Returns:
            ChannelResult: 通道结果。

        Raises:
            BaseException: 构造时配置的异常。
        """
        self.calls += 1
        self.last = ConcurrentStableDict(
            {"phone": phone, "template": provider_template_id, "params": dict(params), "keys": list(param_keys)}
        )
        if self.error is not None:
            raise self.error
        return self.result


class _JobCase(NotificationDbCase):
    """作业用例共用：负载与上下文构造。"""

    def payload(self, log_id: int, **changes: object) -> ConcurrentStableDict[str, object]:
        """构造作业负载。

        Args:
            log_id: 发送记录主键。
            **changes: 覆盖字段。

        Returns:
            ConcurrentStableDict[str, object]: 负载。
        """
        values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "log_id": str(log_id),
                "channel": "aliyun",
                "recipient": "13800000000",
                "provider_template_id": "100001",
                "provider_param_keys": ["code"],
                "params": {"code": "1234"},
            }
        )
        values.update(changes)
        return values

    def context(self, payload: ConcurrentStableDict[str, object], *, attempt: int = 1, max_attempts: int = 3):
        """构造作业上下文。

        Args:
            payload: 作业负载。
            attempt: 本次执行次数。
            max_attempts: 最大执行次数。

        Returns:
            object: 作业上下文。
        """
        return job_context(
            self.session,
            job_id=2,
            job_type=SMS_JOB_TYPE,
            service_key="notification",
            db_key="tenant_demo",
            payload=payload,
            tenant_id=1001,
            attempt=attempt,
            max_attempts=max_attempts,
        )


class TestPayload(_JobCase):
    """负载校验（缺字段永久失败）。"""

    @pytest.mark.parametrize(
        "changes",
        [
            {"recipient": ""},
            {"provider_template_id": ""},
            {"channel": ""},
            {"log_id": "abc"},
        ],
        ids=["缺收件人", "缺厂商模板", "缺渠道", "主键非数字"],
    )
    async def test_invalid_payload(self, changes: ConcurrentStableDict[str, object]) -> None:
        """四类非法负载按永久失败。"""
        payload = self.payload(1)
        payload.update(changes)

        result = await SmsSendJob(_Channel()).run(self.context(payload))

        assert result.status == "failed"
        assert result.retryable is False

    async def test_missing_log(self) -> None:
        """记录不存在按永久失败。"""
        result = await SmsSendJob(_Channel()).run(self.context(self.payload(10**15)))

        assert result.status == "failed"
        assert result.retryable is False

    async def test_unknown_channel_builds_nothing(self) -> None:
        """未登记渠道：不构建通道、日志记「渠道配置非法」并永久失败。"""
        row = await seed_sms_log(self.session, recipient="13800000000")
        await self.session.commit()

        result = await SmsSendJob().run(self.context(self.payload(int(row.id), channel="wechat")))
        await self.session.flush()

        assert result.status == "failed"
        assert result.retryable is False
        assert row.status == "failed"
        assert "渠道配置非法" in (row.error_msg or "")


class TestExecution(_JobCase):
    """发送与状态回写。"""

    async def test_success_marks_log_and_passes_params(self) -> None:
        """成功：通道拿到模板 / 参数 / 顺序，日志置 success。"""
        row = await seed_sms_log(self.session, recipient="13800000000")
        await self.session.commit()
        channel = _Channel()

        result = await SmsSendJob(channel).run(self.context(self.payload(int(row.id))))
        await self.session.commit()
        await self.session.refresh(row)

        assert result.status == "succeeded"
        assert row.status == "success"
        assert row.sent_at is not None
        assert channel.last["template"] == "100001"
        assert channel.last["keys"] == ["code"]
        assert channel.last["params"] == {"code": "1234"}

    async def test_dirty_param_fields_fall_back_to_empty(self) -> None:
        """参数顺序 / 参数值非期望类型时按空处理（不因脏负载判死）。"""
        row = await seed_sms_log(self.session, recipient="13800000000")
        await self.session.commit()
        channel = _Channel()

        await SmsSendJob(channel).run(self.context(self.payload(int(row.id), provider_param_keys="code", params=["x"])))

        assert len(cast("ConcurrentStableList[str]", channel.last["keys"])) == 0
        assert len(cast("ConcurrentStableDict[str, str]", channel.last["params"])) == 0

    async def test_idempotent_when_already_success(self) -> None:
        """已成功的记录直接返回成功，不再调用通道。"""
        row = await seed_sms_log(self.session, recipient="13800000000", status="success")
        await self.session.commit()
        channel = _Channel()

        result = await SmsSendJob(channel).run(self.context(self.payload(int(row.id))))

        assert result.status == "succeeded"
        assert channel.calls == 0

    async def test_failure_marks_log(self) -> None:
        """通道回失败：日志置 failed、记原因，按标记与次数判可重试。"""
        row = await seed_sms_log(self.session, recipient="13800000000")
        await self.session.commit()
        channel = _Channel(ChannelResult(delivered=False, error="腾讯云短信返回 LimitExceeded", retryable=True))

        result = await SmsSendJob(channel).run(self.context(self.payload(int(row.id)), attempt=2, max_attempts=3))
        await self.session.flush()

        assert result.status == "failed"
        assert result.retryable is True
        assert row.status == "failed"
        assert "LimitExceeded" in (row.error_msg or "")

    async def test_exception_recorded_and_attempts_exhausted(self) -> None:
        """通道异常：日志记「通道异常」，次数用尽即不可重试。"""
        row = await seed_sms_log(self.session, recipient="13800000000")
        await self.session.commit()

        result = await SmsSendJob(_Channel(error=RuntimeError("boom"))).run(
            self.context(self.payload(int(row.id)), attempt=3, max_attempts=3)
        )
        await self.session.flush()

        assert result.retryable is False
        assert "通道异常" in (row.error_msg or "")


class TestChannelBuilder(ServiceUnitCase):
    """按负载渠道构建真实通道（只构造，不外呼）。"""

    def test_known_and_unknown_channels(self) -> None:
        """阿里云 / 腾讯各回对应通道实例；未登记渠道回 None。"""
        from bms_notification.domains.notification.channels.aliyun import AliyunSmsChannel
        from bms_notification.domains.notification.channels.tencent import TencentSmsChannel
        from bms_notification.domains.notification.services import sms_jobs as sms_jobs_module

        builder = sms_jobs_module._build_channel  # pyright: ignore[reportPrivateUsage]

        assert isinstance(builder("aliyun"), AliyunSmsChannel)
        assert isinstance(builder("tencent"), TencentSmsChannel)
        assert builder("wechat") is None


class TestIntLogId(_JobCase):
    """整数主键负载（作业中心反序列化后可能是 int）。"""

    async def test_int_log_id_accepted(self) -> None:
        """负载里的 log_id 为整数时同样命中记录。"""
        row = await seed_sms_log(self.session, recipient="13800000000")
        await self.session.commit()
        payload = self.payload(int(row.id))
        payload.set("log_id", int(row.id))

        result = await SmsSendJob(_Channel()).run(self.context(payload))

        assert result.status == "succeeded"
