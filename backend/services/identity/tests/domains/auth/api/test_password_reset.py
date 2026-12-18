"""自助找回端点：`/auth/forgot-password` 与 `/auth/reset-password`（免登录）。

两个端点都走免登录租户解析（请求体 → 上下文 → 唯一启用）。响应口径是防枚举的关键：发起成功恒
`sent=true`，因此「账号不存在」与「已发送」在 HTTP 层不可区分；重置失败统一 20005，不区分
「不存在 / 过期 / 已用 / 账号已删」。
"""

# 用例直调 `_require_tenant_id` / `_build_service`，并显式构造端点参数以覆盖缺租户分支
# pyright: reportPrivateUsage=false, reportCallIssue=false, reportArgumentType=false

from __future__ import annotations

from typing import Any

import pytest

from bms_core.core.exceptions import AuthError, NeedTenantError
from bms_core.db.keys import build_tenant_db_key
from bms_core.db.tenant import TenantContext
from bms_identity.domains.auth.api import password_reset as reset_api
from bms_identity.domains.auth.schemas.password_reset import PasswordForgotRequest, PasswordResetRequest
from tests_support.identity import (
    MemoryIdpStateStore,
    RecordingNotifier,
    RecordingPublisher,
    RecordingSessionStore,
    ScriptedCaptcha,
    ScriptedRateLimiter,
    ScriptedServiceClient,
    ScriptedSessionSecurity,
    build_request,
)
from tests_support.service_cases import IdentitySessionCase
from tests_support.tenant_source import FakeTenantSource

pytestmark = pytest.mark.kiwi_id(3456)

_FORGOT = "/api/v1/auth/forgot-password"
_RESET = "/api/v1/auth/reset-password"
_CAPTCHA: Any = {"captcha_id": "c1", "kind": "image", "code": "1234", "trace": []}


class _Case(IdentitySessionCase):
    """本文件共用。"""


class TestForgotEndpoint(_Case):
    """发起找回。"""

    async def test_requires_captcha(self) -> None:
        """占位策略对找回场景强制验证码 → 20101。"""
        user = await self.create_user(suffix="forgot")

        response = await self.http.post(
            _FORGOT,
            json={"identifier": user.username, "tenant": "demo"},
            headers={"X-Forwarded-For": self.ns.code("ip")},
        )

        self.assert_error(response, code=20101)

    async def test_returns_sent_true(self) -> None:
        """带验证码且可送达 → `sent=True`（真链路：platform 解析目标 → 通知服务）。"""
        user = await self.create_user(suffix="forgot2", email="forgot2@example.com")

        captcha = await self.captcha_credential("reset_password")
        response = await self.http.post(
            _FORGOT,
            json={"identifier": user.username, "tenant": "demo", "captcha": captcha},
            headers={"X-Forwarded-For": self.ns.code("ip")},
        )

        assert response.json()["code"] == 0
        assert response.json()["data"]["sent"] is True

    async def test_unknown_account_is_indistinguishable(self) -> None:
        """未知账号同样 `sent=True`（不揭示账号是否存在）。"""
        captcha = await self.captcha_credential("reset_password")
        response = await self.http.post(
            _FORGOT,
            json={"identifier": self.ns.code("ghost"), "tenant": "demo", "captcha": captcha},
            headers={"X-Forwarded-For": self.ns.code("ip")},
        )

        assert response.json()["data"]["sent"] is True

    async def test_missing_tenant_requires_selection(self) -> None:
        """无租户来源且启用租户不唯一 → 20007（提示用户补租户）。"""
        request = build_request(self.app, path=_FORGOT)

        with pytest.raises(NeedTenantError):
            await reset_api.forgot_password(
                request,
                PasswordForgotRequest(identifier="alice"),
                ScriptedCaptcha(),
                ScriptedRateLimiter(),
                ScriptedServiceClient(),
                MemoryIdpStateStore(),
                RecordingNotifier(),
                ScriptedSessionSecurity(),
                RecordingSessionStore(),
                RecordingPublisher(),
                None,
                FakeTenantSource(),
            )


class TestResetEndpoint(_Case):
    """提交重置。"""

    async def test_invalid_token(self) -> None:
        """令牌无效 / 过期 / 已用 → 20005（统一口径）。"""
        response = await self.http.post(
            _RESET,
            json={"token": "ghost-token", "new_password": "NewPassw0rd!", "tenant": "demo"},
        )

        self.assert_error(response, code=20005)

    async def test_missing_tenant_requires_selection(self) -> None:
        """无租户来源且启用租户不唯一 → 20007。"""
        request = build_request(self.app, path=_RESET)

        with pytest.raises(NeedTenantError):
            await reset_api.reset_password(
                request,
                PasswordResetRequest(token="t", new_password="NewPassw0rd!"),
                ScriptedCaptcha(),
                ScriptedRateLimiter(),
                ScriptedServiceClient(),
                MemoryIdpStateStore(),
                RecordingNotifier(),
                ScriptedSessionSecurity(),
                RecordingSessionStore(),
                RecordingPublisher(),
                None,
                FakeTenantSource(),
            )


class TestHelpers(_Case):
    """私有助手：租户主键与服务构造。"""

    async def test_require_tenant_id_rejects_missing(self) -> None:
        """租户缺主键 → 20001。"""
        context = TenantContext(code="demo", db_key=build_tenant_db_key("demo"), name="演示租户")

        with pytest.raises(AuthError) as exc:
            reset_api._require_tenant_id(context)

        self.assert_error(exc.value, code=20001)

    async def test_build_service_wires_session_service(self) -> None:
        """服务构造带上会话服务与找回配置（重置后撤销会话要用）。"""
        request = build_request(self.app, path=_RESET)
        service = reset_api._build_service(
            request=request,
            session=self.session,
            captcha=ScriptedCaptcha(),
            limiter=ScriptedRateLimiter(),
            client=ScriptedServiceClient(),
            state_store=MemoryIdpStateStore(),
            notifier=RecordingNotifier(),
            security=ScriptedSessionSecurity(),
            store=RecordingSessionStore(),
            publisher=RecordingPublisher(),
        )

        assert service._settings.token_ttl_seconds > 0
        assert service._sessions is not None

    async def test_request_contract_defaults(self) -> None:
        """两枚请求契约都允许缺省验证码 / 租户。"""
        forgot: Any = PasswordForgotRequest(identifier="alice")
        reset: Any = PasswordResetRequest(token="t", new_password="p")

        assert forgot.captcha is None
        assert reset.tenant is None
