"""SMTP 邮件通道：未配置短路、报文组装与五类失败分类。

失败分类决定作业是否重试：认证 / 收件人被拒是不可重试（改配置才有用），连接断开与 4xx 可重试，
5xx 不可重试。分类错了要么把配置问题重试到死信，要么把瞬时故障直接判死。
本文件把 `aiosmtplib.send` 当**传输层函数**替身（不打网络、不开端口）。
"""

# 本文件把 `aiosmtplib.send` 当传输层函数替身、并直接读 `EmailMessage` 头部（对象形状由标准库定），
# 故放开成员类型与实参类型判定。
# pyright: reportUnknownMemberType=false, reportArgumentType=false

from __future__ import annotations

from typing import Any

import aiosmtplib
import pytest

from bms_core.core.config import MailSettings
from bms_notification.domains.notification.channels.base import ChannelResult
from bms_notification.domains.notification.channels.smtp import SmtpMailChannel
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3422)


class _RecordingSend:
    """`aiosmtplib.send` 的函数替身：记录报文与参数，按需抛异常。"""

    def __init__(self, error: BaseException | None = None) -> None:
        """初始化。

        Args:
            error: 调用时抛出的异常（None 表示成功）。
        """
        self.error = error
        self.calls: Any = []

    async def __call__(self, message: object, **kwargs: object) -> None:
        """记录一次发送。

        Args:
            message: `email.message.EmailMessage`。
            **kwargs: 连接参数。

        Raises:
            BaseException: 构造时配置的异常。
        """
        self.calls.append((message, kwargs))
        if self.error is not None:
            raise self.error


def _settings(
    *, smtp_host: str = "smtp.example.com", smtp_from: str = "noreply@example.com", **changes: Any
) -> MailSettings:
    """构造邮件配置（显式给出 host / from，避免读到本机环境）。

    Args:
        smtp_host: SMTP 主机。
        smtp_from: 发件邮箱。
        **changes: 覆盖其余字段。

    Returns:
        MailSettings: 配置。
    """
    return MailSettings(smtp_host=smtp_host, smtp_from=smtp_from, **changes)


class _SmtpCase(ServiceUnitCase):
    """通道用例共用：装配替身并取通道。"""

    async def send(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        error: BaseException | None = None,
        html: bool = True,
        **changes: Any,
    ) -> tuple[ChannelResult, _RecordingSend]:
        """用配置与替身发一封邮件，回（结果, 替身）。

        Args:
            monkeypatch: pytest 夹具（替换 `aiosmtplib.send`）。
            error: 替身抛出的异常。
            **changes: 覆盖邮件配置字段。

        Returns:
            tuple[object, _RecordingSend]: （发送结果, 替身）。
        """
        fake = _RecordingSend(error)
        monkeypatch.setattr(aiosmtplib, "send", fake)
        channel = SmtpMailChannel(_settings(**changes))
        result = await channel.send(recipient="to@example.com", subject="主题", content="<p>正文</p>", html=html)
        return result, fake


class TestNotConfigured(_SmtpCase):
    """未配置即短路（不可重试）。"""

    async def test_missing_host(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """缺主机不回落到默认服务器（不可重试，报配置缺失）。"""
        result, fake = await self.send(monkeypatch, smtp_host="")

        assert result.delivered is False
        assert result.retryable is False
        assert "未配置" in (result.error or "")
        assert fake.calls == []

    async def test_missing_from(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """缺发件邮箱同样短路。"""
        result, fake = await self.send(monkeypatch, smtp_from="")

        assert result.delivered is False
        assert fake.calls == []


class TestAssembly(_SmtpCase):
    """报文组装与安全方式映射。"""

    async def test_builds_html_message_with_ssl(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """HTML 正文、发件人显示名与 `use_tls` 按配置组装。"""
        result, fake = await self.send(monkeypatch, smtp_security="ssl", smtp_from_name="BMS 通知")
        message = fake.calls[0][0]

        assert result.delivered is True
        assert message["To"] == "to@example.com"
        assert message["Subject"] == "主题"
        assert "noreply@example.com" in message["From"]
        assert "BMS" in message["From"]
        assert message.get_content_type() == "text/html"
        assert fake.calls[0][1]["use_tls"] is True
        assert fake.calls[0][1]["start_tls"] is False

    async def test_starttls_and_plain(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """`starttls` 走 STARTTLS；其余按明文（两者互斥）。"""
        _, starttls = await self.send(monkeypatch, smtp_security="STARTTLS ", html=False)
        _, plain = await self.send(monkeypatch, smtp_security="plain")

        assert starttls.calls[0][1]["start_tls"] is True
        assert starttls.calls[0][1]["use_tls"] is False
        assert plain.calls[0][1]["use_tls"] is False
        assert plain.calls[0][1]["start_tls"] is False


class TestFailureClassification(_SmtpCase):
    """五类失败的可重试判定。"""

    async def test_authentication_error_not_retryable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """认证失败不可重试（凭据错，重试无意义）。"""
        error = aiosmtplib.SMTPAuthenticationError(535, b"auth failed")

        result, _ = await self.send(monkeypatch, error=error)

        assert result.retryable is False
        assert "认证失败" in (result.error or "")

    async def test_recipients_refused_not_retryable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """收件人被拒不可重试（地址错）。"""
        error = aiosmtplib.SMTPRecipientsRefused({"to@example.com": (550, b"no such user")})

        result, _ = await self.send(monkeypatch, error=error)

        assert result.delivered is False
        assert result.retryable is False
        assert "收件人被拒绝" in (result.error or "")

    async def test_response_exception_5xx_not_retryable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """5xx 响应不可重试；4xx 可重试（同一分支按状态码分流）。"""
        server_error = aiosmtplib.SMTPResponseException(550, b"mailbox unavailable")
        client_error = aiosmtplib.SMTPResponseException(451, b"try again later")

        hard, _ = await self.send(monkeypatch, error=server_error)
        soft, _ = await self.send(monkeypatch, error=client_error)

        assert hard.retryable is False
        assert soft.retryable is True
        assert "550" in (hard.error or "")

    async def test_connection_errors_retryable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """连接断开 / 超时 / 网络错误一律可重试。"""
        for error in (aiosmtplib.SMTPServerDisconnected("bye"), TimeoutError("timeout"), OSError("network")):
            result, _ = await self.send(monkeypatch, error=error)

            assert result.retryable is True
            assert "连接失败" in (result.error or "")

    async def test_generic_smtp_exception_retryable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """其余 SMTP 异常按可重试（瞬时故障居多）。"""
        result, _ = await self.send(monkeypatch, error=aiosmtplib.SMTPException("unexpected"))

        assert result.retryable is True
        assert "发送失败" in (result.error or "")
