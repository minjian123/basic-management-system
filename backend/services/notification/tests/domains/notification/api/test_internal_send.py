"""内部发送端点（`/api/v1/mail/internal/send`）：服务间 `notification.send` 能力面。

身份服务用它发「已渲染好的邮件 / 模板短信」：邮件接 raw 正文、短信必须带模板 code。
判定是「能力分配为主 + identity 白名单」，因此平台服务（未获分配）与用户票据都必须被拒——
这两条是跨产品调用面的边界，漏了等于把外发能力开放给任意调用方。
"""

# 本文件直调端点并注入外发调度替身（端口形状由产品代码定），故放开实参类型判定。
# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from sqlalchemy import select

from bms_notification.domains.notification.models.mail import SysMailLog
from tests_support.auth import auth_headers
from tests_support.service_cases import NotificationSessionCase
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3419)

_PATH = "/api/v1/mail/internal/send"


class TestInternalSend(NotificationSessionCase):
    """内部发送：邮件 raw / 短信模板 / 两类拒绝。"""

    async def test_email_raw_accepted(self) -> None:
        """邮件 raw：受理 pending 并落日志（模板列为空，正文进作业负载）。"""
        async with service_http("notification", "identity") as client:
            response = await client.post(
                _PATH,
                json={
                    "channel": "email",
                    "recipient": "raw@example.com",
                    "title": "内部邮件",
                    "content": "<p>正文</p>",
                    "html": True,
                },
            )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["status"] == "pending"
        row = (
            (await self.session.execute(select(SysMailLog).where(SysMailLog.id == int(data["log_id"]))))
            .scalars()
            .first()
        )
        assert row is not None
        assert row.template_code is None
        assert row.subject == "内部邮件"

    async def test_email_requires_content(self) -> None:
        """邮件正文为空按 10001（raw 发送没有模板可回退）。"""
        async with service_http("notification", "identity") as client:
            response = await client.post(
                _PATH, json={"channel": "email", "recipient": "raw@example.com", "content": "   "}
            )

        self.assert_error(response, code=10001)

    async def test_sms_requires_template_code(self) -> None:
        """短信缺模板 code 按 10001（云短信只支持模板）。"""
        async with service_http("notification", "identity") as client:
            response = await client.post(
                _PATH, json={"channel": "sms", "recipient": "13800000000", "content": "验证码 1234"}
            )

        self.assert_error(response, code=10001)

    async def test_sms_template_without_provider_id(self) -> None:
        """内置模板未配置厂商 ID：按 70305（渠道配置非法）。"""
        async with service_http("notification", "identity") as client:
            response = await client.post(
                _PATH,
                json={
                    "channel": "sms",
                    "recipient": "13800000000",
                    "template_code": "sms_captcha",
                    "params": {"code": "1234", "minutes": "5"},
                },
            )

        self.assert_error(response, code=70305)

    async def test_platform_service_rejected(self) -> None:
        """平台服务未获 `notification.send` 分配：403（能力面按分配判定）。"""
        async with service_http("notification", "platform") as client:
            response = await client.post(
                _PATH,
                json={"channel": "email", "recipient": "raw@example.com", "content": "<p>x</p>"},
            )

        assert response.status_code in (401, 403) or response.json().get("code") != 0

    async def test_user_token_rejected(self) -> None:
        """用户票据调内部面一律拒（服务身份不入用户令牌）。"""
        response = await self.http.post(
            _PATH,
            json={"channel": "email", "recipient": "raw@example.com", "content": "<p>x</p>"},
            headers=auth_headers(),
        )

        assert response.status_code in (401, 403)


class _FilteredDispatcher:
    """外发调度替身：恒回「被过滤、未生成记录」。"""

    async def dispatch(self, request: object, *, preference: object = None) -> object:
        """回未生成记录的终态。

        Args:
            request: 外发请求。
            preference: 已读偏好。

        Returns:
            object: `DispatchOutcome`。
        """
        del request, preference
        from bms_notification.domains.notification.services.outbound import DispatchOutcome

        return DispatchOutcome(log_id=None, status="filtered")


class TestMissingRecord(NotificationSessionCase):
    """内部发送未生成记录（直调端点 + 调度替身）。"""

    async def test_missing_log_raises(self) -> None:
        """未生成记录按 10001（内部面不接受「静默成功」）。"""
        from bms_core.core.exceptions import ParamError
        from bms_notification.domains.notification.api import internal_send as internal_api
        from bms_notification.domains.notification.schemas.internal_send import InternalSendRequest

        with pytest.raises(ParamError):
            await internal_api.internal_send(  # pyright: ignore[reportArgumentType]
                self.uow,
                _FilteredDispatcher(),
                InternalSendRequest(channel="email", recipient="raw@example.com", content="<p>x</p>"),
            )
