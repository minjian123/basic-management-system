"""邮件发送作业：负载校验、幂等命中、通道结果回写与异常分类。

作业是 SMTP 外发的唯一执行点，因此「重复执行不再发一封」（日志已 success 直接返回）与
「失败原因截断落日志」都在这里；通道结果的可重试标记会被作业中心用来决定退避重试还是判死。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_notification.domains.notification.channels.base import BaseMailChannel, ChannelResult
from bms_notification.domains.notification.delivery_constants import MAIL_JOB_TYPE
from bms_notification.domains.notification.services.mail_jobs import MailSendJob
from tests_support.job import job_context
from tests_support.notification import seed_mail_log
from tests_support.service_cases import NotificationDbCase

pytestmark = pytest.mark.kiwi_id(3439)


class _Channel(BaseMailChannel):
    """邮件通道替身：回固定结果或抛异常，并记录被调用次数。"""

    def __init__(self, result: ChannelResult | None = None, *, error: BaseException | None = None) -> None:
        """初始化。

        Args:
            result: 要回的结果（None 时视为成功）。
            error: 调用时抛出的异常。
        """
        self.result = result or ChannelResult(delivered=True)
        self.error = error
        self.calls = 0

    async def send(self, *, recipient: str, subject: str, content: str, html: bool) -> ChannelResult:
        """回固定结果或抛异常。

        Args:
            recipient: 收件邮箱。
            subject: 主题。
            content: 正文。
            html: 是否 HTML。

        Returns:
            ChannelResult: 通道结果。

        Raises:
            BaseException: 构造时配置的异常。
        """
        del recipient, subject, content, html
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


class _JobCase(NotificationDbCase):
    """作业用例共用：payload 与上下文构造。"""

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
                "recipient": "to@example.com",
                "title": "主题",
                "content": "<p>正文</p>",
                "html": True,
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
            job_id=1,
            job_type=MAIL_JOB_TYPE,
            service_key="notification",
            db_key="tenant_demo",
            payload=payload,
            tenant_id=1001,
            attempt=attempt,
            max_attempts=max_attempts,
        )


class TestPayload(_JobCase):
    """负载校验（非法负载不可重试）。"""

    @pytest.mark.parametrize(
        "payload",
        [
            ConcurrentStableDict({"recipient": "a@b.c", "title": "t"}),
            ConcurrentStableDict({"log_id": "1", "title": "t"}),
            ConcurrentStableDict({"log_id": "1", "recipient": "a@b.c"}),
            ConcurrentStableDict({"log_id": "abc", "recipient": "a@b.c", "title": "t"}),
        ],
        ids=["缺记录主键", "缺收件人", "缺主题", "主键非数字"],
    )
    async def test_invalid_payload(self, payload: ConcurrentStableDict[str, object]) -> None:
        """四类非法负载按永久失败（重试也不会成功）。"""
        result = await MailSendJob(_Channel()).run(self.context(payload))

        assert result.status == "failed"
        assert result.retryable is False

    async def test_missing_log(self) -> None:
        """记录不存在按永久失败（被清理 / 越权引用）。"""
        result = await MailSendJob(_Channel()).run(self.context(self.payload(10**15)))

        assert result.status == "failed"
        assert result.retryable is False


class TestExecution(_JobCase):
    """发送与状态回写。"""

    async def test_success_marks_log(self) -> None:
        """成功：日志置 success、清空错误、写发送时间、回作业结果。"""
        row = await seed_mail_log(self.session, recipient="to@example.com", subject="主题")
        await self.session.commit()

        result = await MailSendJob(_Channel()).run(self.context(self.payload(int(row.id))))
        await self.session.commit()
        await self.session.refresh(row)

        assert result.status == "succeeded"
        assert row.status == "success"
        assert row.sent_at is not None
        assert row.error_msg is None
        assert row.attempts == 1

    async def test_idempotent_when_already_success(self) -> None:
        """已成功的日志直接返回成功，不再调用通道（防重复发送）。"""
        row = await seed_mail_log(self.session, recipient="to@example.com", status="success")
        await self.session.commit()
        channel = _Channel()

        result = await MailSendJob(channel).run(self.context(self.payload(int(row.id))))

        assert result.status == "succeeded"
        assert channel.calls == 0

    async def test_channel_failure_marks_log(self) -> None:
        """通道回失败：日志置 failed 并记原因，可重试按通道标记与次数上限。"""
        row = await seed_mail_log(self.session, recipient="to@example.com")
        await self.session.commit()
        channel = _Channel(ChannelResult(delivered=False, error="SMTP 认证失败", retryable=False))

        result = await MailSendJob(channel).run(self.context(self.payload(int(row.id))))
        await self.session.flush()

        assert result.status == "failed"
        assert result.retryable is False
        assert row.status == "failed"
        assert row.error_msg == "SMTP 认证失败"

    async def test_retryable_when_attempts_left(self) -> None:
        """可重试且未到上限时标记可重试（交由作业中心退避）。"""
        row = await seed_mail_log(self.session, recipient="to@example.com")
        await self.session.commit()
        channel = _Channel(ChannelResult(delivered=False, error="连接失败", retryable=True))

        result = await MailSendJob(channel).run(self.context(self.payload(int(row.id)), attempt=1, max_attempts=3))

        assert result.retryable is True

    async def test_channel_exception_recorded(self) -> None:
        """通道实现抛异常：按当前次数判可重试，日志记「通道异常」。"""
        row = await seed_mail_log(self.session, recipient="to@example.com")
        await self.session.commit()

        result = await MailSendJob(_Channel(error=RuntimeError("boom"))).run(
            self.context(self.payload(int(row.id)), attempt=3, max_attempts=3)
        )
        await self.session.flush()

        assert result.status == "failed"
        assert result.retryable is False
        assert row.status == "failed"
        assert "通道异常" in (row.error_msg or "")


class TestIntLogId(_JobCase):
    """整数主键负载（作业中心反序列化后可能是 int）。"""

    async def test_int_log_id_accepted(self) -> None:
        """负载里的 log_id 为整数时同样命中记录。"""
        row = await seed_mail_log(self.session, recipient="to@example.com")
        await self.session.commit()
        payload = self.payload(int(row.id))
        payload.set("log_id", int(row.id))

        result = await MailSendJob(_Channel()).run(self.context(payload))

        assert result.status == "succeeded"
