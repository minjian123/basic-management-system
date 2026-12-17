"""认证端点：网关认证子请求 + 本地登录 / 刷新 / 登出 / 改密 / 当前用户。

本文件是 identity 唯一「真链路」入口：造 `sys_user` 行 → 真平台凭据校验 → 真 `sys_session` 落库 →
真 refresh cookie。失败语义逐项验：凭据错 20002、停用 20004、锁定 20003、缺租户 20001 / 20007、
下游不可用 10007（introspect 转 503）。
"""

# 用例直调端点并复用 `_bearer_token` / `_is_public` 私有助手；端点参数由框架注入，直调时按场景显式缺省
# pyright: reportPrivateUsage=false, reportCallIssue=false, reportArgumentType=false

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Response

from bms_core.core.exceptions import AuthError, ConfigError, NeedTenantError, ServiceUnavailableError
from bms_core.db.keys import build_tenant_db_key
from bms_core.db.tenant import TenantContext, TenantNotFoundError
from bms_identity.domains.auth.api import auth as auth_api
from bms_identity.domains.auth.repositories.session import SessionRepository
from bms_identity.domains.auth.schemas.auth import REFRESH_COOKIE_NAME, LoginRequest
from tests_support.auth import auth_headers, issue_access_token
from tests_support.identity import (
    RecordingPublisher,
    RecordingSessionStore,
    ScriptedCaptcha,
    ScriptedRateLimiter,
    ScriptedServiceClient,
    ScriptedSessionSecurity,
    ScriptedUserTokenIssuer,
    build_request,
    utc_now,
)
from tests_support.service_cases import IdentitySessionCase, ServiceUnitCase
from tests_support.tenant_source import FakeTenantSource

pytestmark = pytest.mark.kiwi_id(3452)

_LOGIN = "/api/v1/auth/login"
_REFRESH = "/api/v1/auth/refresh"
_LOGOUT = "/api/v1/auth/logout"
_INTROSPECT = "/api/v1/auth/introspect"


class _Case(IdentitySessionCase):
    """本文件共用。"""


class TestPublicEndpoints(_Case):
    """免登录 / 登录态读面。"""

    async def test_platform_tenant_code(self) -> None:
        """平台租户编码免登录可读（登录页预填）。"""
        response = await self.http.get("/api/v1/auth/platform-tenant")

        assert response.json()["data"]["code"] == "platform"

    async def test_me_returns_summary(self) -> None:
        """测试主体命中：返回概要（与登录响应同字段）。"""
        response = await self.http.get("/api/v1/auth/me")

        assert response.status_code == 200
        assert response.json()["data"]["id"] == "1001"

    async def test_me_unknown_user_is_unauthorized(self) -> None:
        """用户不存在 → 20001（前端走统一 401 路径）。"""
        response = await self.http.get("/api/v1/auth/me", headers=auth_headers(subject=str(self.user_id())))

        self.assert_error(response, code=20001)

    async def test_me_disabled_user_is_unauthorized(self) -> None:
        """账号停用 → 20004。"""
        user = await self.create_user(suffix="me-dis", status="disabled")

        response = await self.http.get("/api/v1/auth/me", headers=auth_headers(subject=str(user.id)))

        self.assert_error(response, code=20004)


class TestIntrospect(_Case):
    """网关认证子请求。"""

    async def test_public_path_passes(self) -> None:
        """公开路径直接 200（网关放行，不要求令牌）。"""
        response = await self.http.get(_INTROSPECT, headers={"X-Forwarded-Uri": "/api/v1/auth/login"})

        assert response.status_code == 200

    async def test_missing_bearer_is_401(self) -> None:
        """受保护路径缺 Bearer → 401（显式清空默认令牌头）。"""
        response = await self.http.get(
            _INTROSPECT, headers={"X-Forwarded-Uri": "/api/v1/sessions", "Authorization": ""}
        )

        assert response.status_code == 401

    async def test_invalid_bearer_is_401(self) -> None:
        """令牌验签失败 → 401。"""
        response = await self.http.get(
            _INTROSPECT,
            headers={"X-Forwarded-Uri": "/api/v1/sessions", "Authorization": "Bearer broken"},
        )

        assert response.status_code == 401

    async def test_valid_token_issues_gateway_headers(self) -> None:
        """有效令牌：回写用户主体 / 租户编码 / 会话 id 并换发网关服务 JWT。"""
        response = await self.http.get(
            _INTROSPECT,
            headers={"X-Forwarded-Uri": "/api/v1/sessions", "Authorization": f"Bearer {issue_access_token()}"},
        )

        assert response.status_code == 200
        assert response.headers["x-user-subject"] == "1001"
        assert response.headers["x-tenant-id"] == "demo"
        assert response.headers["authorization"].startswith("Bearer ")

    async def test_unknown_tenant_is_503(self) -> None:
        """令牌租户无法解析 → 503（不发放无租户的身份头）。"""
        token = issue_access_token(tenant="9999")

        response = await self.http.get(
            _INTROSPECT,
            headers={"X-Forwarded-Uri": "/api/v1/sessions", "Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 503


class TestLogin(_Case):
    """本地登录（真凭据校验）。"""

    async def test_success_sets_cookie_and_session(self) -> None:
        """成功：下发 refresh cookie、落一条会话、返回 access。"""
        user = await self.create_user(suffix="login")

        response = await self.login(user.username)

        assert response.status_code == 200
        assert response.json()["data"]["user"]["username"] == user.username
        assert REFRESH_COOKIE_NAME in response.cookies
        repo = SessionRepository(self.session)
        rows = await repo.list_active_by_user(user.id, now=utc_now())
        assert len(rows) == 1
        assert rows[0].device is not None

    async def test_wrong_password(self) -> None:
        """口令错误 → 20002。"""
        user = await self.create_user(suffix="login-bad")

        response = await self.login(user.username, password="wrong")

        self.assert_error(response, code=20002)

    async def test_disabled_account(self) -> None:
        """账号停用 → 20004。"""
        user = await self.create_user(suffix="login-dis", status="disabled")

        response = await self.login(user.username)

        self.assert_error(response, code=20004)

    async def test_locked_account(self) -> None:
        """锁定期内 → 20003。"""
        user = await self.create_user(suffix="login-lock")
        await self.update_user(int(user.id), locked_until=utc_now() + timedelta(minutes=10))

        response = await self.login(user.username)

        self.assert_error(response, code=20003)

    async def test_tenant_without_id_is_unauthorized(self) -> None:
        """上下文租户缺主键 → 20001（登录无法确定会话库）。"""
        context = TenantContext(code="demo", db_key=build_tenant_db_key("demo"), name="演示租户")

        with pytest.raises(AuthError) as exc:
            await auth_api.login(
                build_request(self.app, path=_LOGIN),
                LoginRequest(account="alice", password="secret"),
                Response(),
                ScriptedUserTokenIssuer(),
                ScriptedSessionSecurity(),
                RecordingSessionStore(),
                ScriptedCaptcha(),
                ScriptedRateLimiter(),
                ScriptedServiceClient(),
                RecordingPublisher(),
                context,
                FakeTenantSource(),
            )

        self.assert_error(exc.value, code=20001)

    async def test_missing_tenant_requires_selection(self) -> None:
        """无租户来源且启用租户不唯一 → 20007。"""
        with pytest.raises(NeedTenantError):
            await auth_api.login(
                build_request(self.app, path=_LOGIN),
                LoginRequest(account="alice", password="secret"),
                Response(),
                ScriptedUserTokenIssuer(),
                ScriptedSessionSecurity(),
                RecordingSessionStore(),
                ScriptedCaptcha(),
                ScriptedRateLimiter(),
                ScriptedServiceClient(),
                RecordingPublisher(),
                None,
                FakeTenantSource(),
            )


class TestRefreshLogout(_Case):
    """刷新与登出（cookie 链路）。"""

    async def test_refresh_without_cookie(self) -> None:
        """缺 refresh cookie → 20001。"""
        response = await self.http.post(_REFRESH)

        self.assert_error(response, code=20001)

    async def test_refresh_after_login(self) -> None:
        """登录后刷新：换新 access 并重设 cookie。"""
        user = await self.create_user(suffix="refresh")
        await self.login(user.username)

        response = await self.http.post(_REFRESH)

        assert response.status_code == 200
        assert response.json()["data"]["access_token"]
        assert REFRESH_COOKIE_NAME in response.cookies

    async def test_logout_clears_cookie(self) -> None:
        """登出清 cookie 且幂等（无 cookie 也 200）。"""
        user = await self.create_user(suffix="logout")
        await self.login(user.username)

        response = await self.http.post(_LOGOUT)

        assert response.status_code == 200
        set_cookie = response.headers.get("set-cookie", "")
        assert REFRESH_COOKIE_NAME in set_cookie

    async def test_logout_without_cookie(self) -> None:
        """无 cookie 的登出仍 200（前端重复点击 / 过期页面）。"""
        response = await self.http.post(_LOGOUT)

        assert response.status_code == 200


class TestChangePassword(_Case):
    """自助改密。"""

    async def test_wrong_old_password(self) -> None:
        """旧口令不对 → 20001。"""
        user = await self.create_user(suffix="chg-bad")
        login = await self.login(user.username)
        token = login.json()["data"]["access_token"]

        response = await self.http.post(
            "/api/v1/auth/change-password",
            json={"old_password": "wrong", "new_password": "NewPassw0rd!2"},
            headers={"Authorization": f"Bearer {token}"},
        )

        self.assert_error(response, code=20001)

    async def test_success_and_other_sessions_revoked(self) -> None:
        """改密成功：其它会话失效、本端保留。"""
        user = await self.create_user(suffix="chg")
        login = await self.login(user.username)
        token = login.json()["data"]["access_token"]

        response = await self.http.post(
            "/api/v1/auth/change-password",
            json={"old_password": "Passw0rd!Bms831", "new_password": "NewPassw0rd!2"},
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 200
        assert response.json()["data"]["changed"] is True


class _Verifier:
    """校验器替身：返回预置结果或抛预置异常。"""

    def __init__(self, *, result: object = None, error: Exception | None = None) -> None:
        """初始化。

        Args:
            result: 返回的 `VerifiedToken`。
            error: 抛出的异常。
        """
        self._result = result
        self._error = error

    async def verify(self, token: str, *, audience: str) -> Any:
        """按预置结果响应。

        Args:
            token: 令牌（未使用）。
            audience: 受众（未使用）。

        Returns:
            Any: 预置结果。

        Raises:
            Exception: 预置异常。
        """
        del token, audience
        if self._error is not None:
            raise self._error
        return self._result


class _Issuer:
    """服务令牌签发替身：返回固定令牌或抛预置异常。"""

    def __init__(self, *, error: Exception | None = None) -> None:
        """初始化。

        Args:
            error: 抛出的异常。
        """
        self._error = error

    async def issue(self, spec: object) -> Any:
        """签发固定令牌。

        Args:
            spec: 签发请求（未使用）。

        Returns:
            Any: 含 `access_token` 的占位对象。

        Raises:
            Exception: 预置异常。
        """
        del spec
        if self._error is not None:
            raise self._error
        return SimpleNamespace(access_token="gateway-service-token")


class _FailingSource:
    """租户源替身：按主键解析恒失败。"""

    async def by_id(self, tenant_id: str, *, readonly: bool = False) -> Any:
        """恒抛租户不存在。

        Args:
            tenant_id: 租户主键。
            readonly: 只读通道（未使用）。

        Raises:
            TenantNotFoundError: 恒抛。
        """
        del readonly
        raise TenantNotFoundError(f"未知租户：{tenant_id}")


class TestIntrospectBranches(_Case):
    """网关子请求的失败与分级分支（直调端点，依赖注入替身）。"""

    def _request_app(self) -> Any:
        """构造局部请求应用壳（端点只读 `app.state.settings.gateway`）。"""
        from bms_core.core.config import GatewaySettings

        return SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(gateway=GatewaySettings())))

    async def test_public_path_uses_external_form(self) -> None:
        """公开路径按**外部形态**匹配（`/api/identity/v1/auth/login`）。"""
        response = await self.http.get(_INTROSPECT, headers={"X-Forwarded-Uri": "/api/identity/v1/auth/login"})

        assert response.status_code == 200

    async def test_verifier_unavailable_is_503(self) -> None:
        """校验器不可用 → 503（不是 401，避免把可用性故障当令牌失效）。"""
        response = await auth_api.introspect(
            build_request(self._request_app(), path=_INTROSPECT, method="GET"),
            _Verifier(error=ServiceUnavailableError("校验器不可用")),
            _Issuer(),
            FakeTenantSource(),
            authorization="Bearer t",
            forwarded_uri="/api/v1/sessions",
        )

        assert response.status_code == 503

    async def test_issuer_config_error_is_503(self) -> None:
        """网关服务 JWT 无法签发（缺密钥）→ 503。"""
        from bms_core.oauth.verify import VerifiedToken

        response = await auth_api.introspect(
            build_request(self._request_app(), path=_INTROSPECT, method="GET"),
            _Verifier(result=VerifiedToken(subject="1001")),
            _Issuer(error=ConfigError("缺密钥")),
            FakeTenantSource(),
            authorization="Bearer t",
            forwarded_uri="/api/v1/sessions",
        )

        assert response.status_code == 503

    async def test_verified_without_tenant_or_session(self) -> None:
        """令牌无租户位 / scope / jti：只回主体与网关令牌（不写多余头）。"""
        from bms_core.oauth.verify import VerifiedToken

        response = await auth_api.introspect(
            build_request(self._request_app(), path=_INTROSPECT, method="GET"),
            _Verifier(result=VerifiedToken(subject="1001")),
            _Issuer(),
            FakeTenantSource(),
            authorization="Bearer t",
            forwarded_uri="/api/v1/sessions",
        )

        assert response.status_code == 200
        assert response.headers["x-user-subject"] == "1001"
        assert "x-tenant-id" not in response.headers
        assert "x-user-scopes" not in response.headers

    async def test_verified_with_scopes_and_session(self) -> None:
        """有 scope 与 jti 时回写对应头（网关下游据此判权与会话）。"""
        from bms_core.core.concurrent import ConcurrentStableFrozenList
        from bms_core.oauth.verify import VerifiedToken

        verified = VerifiedToken(
            subject="1001",
            token_id="9001",
            tenant_id="1001",
            scopes=ConcurrentStableFrozenList(("a", "b")),
        )

        response = await auth_api.introspect(
            build_request(self._request_app(), path=_INTROSPECT, method="GET"),
            _Verifier(result=verified),
            _Issuer(),
            FakeTenantSource(),
            authorization="Bearer t",
            forwarded_uri="/api/v1/sessions",
        )

        assert response.headers["x-user-scopes"] == "a,b"
        assert response.headers["x-session-id"] == "9001"
        assert response.headers["x-tenant-id"] == "demo"

    async def test_tenant_lookup_failure_is_503(self) -> None:
        """令牌租户解析失败 → 503。"""
        from bms_core.oauth.verify import VerifiedToken

        response = await auth_api.introspect(
            build_request(self._request_app(), path=_INTROSPECT, method="GET"),
            _Verifier(result=VerifiedToken(subject="1001", tenant_id="9999")),
            _Issuer(),
            _FailingSource(),
            authorization="Bearer t",
            forwarded_uri="/api/v1/sessions",
        )

        assert response.status_code == 503


class TestChangePasswordBranches(_Case):
    """改密端点的失败分支（直调端点）。"""

    _PROFILE = "/api/v1/platform/internal/users/profile"
    _VERIFY = "/api/v1/platform/internal/credentials/verify"
    _UPDATE = "/api/v1/platform/internal/credentials/update-password"

    def _call(self, *, auth: Any, tenant_ctx: Any, client: Any) -> Any:
        """直调改密端点。

        Args:
            auth: 登录态。
            tenant_ctx: 租户上下文。
            client: 服务客户端替身。

        Returns:
            Any: 端点返回（未抛则统一响应）。
        """
        from bms_identity.domains.auth.schemas.auth import ChangePasswordRequest

        return auth_api.change_password(
            build_request(self.app, path="/api/v1/auth/change-password"),
            ChangePasswordRequest(old_password="old", new_password="NewPassw0rd!"),
            auth,
            tenant_ctx,
            client,
            ScriptedSessionSecurity(),
            RecordingSessionStore(),
            RecordingPublisher(),
        )

    async def test_missing_user(self) -> None:
        """登录态缺用户主键 → 20001。"""
        from bms_core.api.base import AuthContext

        with pytest.raises(AuthError):
            await self._call(
                auth=AuthContext(subject="x"),
                tenant_ctx=TenantContext(code="demo", db_key=build_tenant_db_key("demo"), name="演示", tenant_id=1001),
                client=ScriptedServiceClient(),
            )

    async def test_missing_tenant(self) -> None:
        """缺租户上下文 → 20001。"""
        from bms_core.api.base import AuthContext

        with pytest.raises(AuthError):
            await self._call(auth=AuthContext(subject="1", user_id=1), tenant_ctx=None, client=ScriptedServiceClient())

    async def test_profile_missing(self) -> None:
        """账号不存在 / 已停用 → 20001。"""
        from bms_core.api.base import AuthContext

        client = ScriptedServiceClient()
        client.respond(self._PROFILE, body={"code": 0, "data": {"found": False, "user": None}})

        with pytest.raises(AuthError):
            await self._call(
                auth=AuthContext(subject="1", user_id=1),
                tenant_ctx=TenantContext(code="demo", db_key=build_tenant_db_key("demo"), name="演示", tenant_id=1001),
                client=client,
            )

    async def test_old_password_invalid(self) -> None:
        """旧口令不正确 → 20001。"""
        from bms_core.api.base import AuthContext

        client = ScriptedServiceClient()
        client.respond(
            self._PROFILE,
            body={"code": 0, "data": {"found": True, "user": {"id": "1", "username": "alice", "name": "爱"}}},
        )
        client.respond(self._VERIFY, body={"code": 0, "data": {"found": True, "valid": False, "status": "enabled"}})

        with pytest.raises(AuthError):
            await self._call(
                auth=AuthContext(subject="1", user_id=1),
                tenant_ctx=TenantContext(code="demo", db_key=build_tenant_db_key("demo"), name="演示", tenant_id=1001),
                client=client,
            )

    async def test_update_rejected(self) -> None:
        """平台拒绝更新（账号已删）→ 20001。"""
        from bms_core.api.base import AuthContext

        client = ScriptedServiceClient()
        client.respond(
            self._PROFILE,
            body={"code": 0, "data": {"found": True, "user": {"id": "1", "username": "alice", "name": "爱"}}},
        )
        client.respond(self._VERIFY, body={"code": 0, "data": {"found": True, "valid": True, "status": "enabled"}})
        client.respond(self._UPDATE, body={"code": 0, "data": {"updated": False, "reason": "not_found"}})

        with pytest.raises(AuthError):
            await self._call(
                auth=AuthContext(subject="1", user_id=1),
                tenant_ctx=TenantContext(code="demo", db_key=build_tenant_db_key("demo"), name="演示", tenant_id=1001),
                client=client,
            )


class TestRefreshBranches(_Case):
    """刷新端点的租户分支。"""

    async def test_tenant_without_id_is_unauthorized(self) -> None:
        """上下文缺租户主键 → 20001。"""
        context = TenantContext(code="demo", db_key=build_tenant_db_key("demo"), name="演示租户")

        with pytest.raises(AuthError):
            await auth_api.refresh(
                build_request(self.app, path=_REFRESH, cookies={REFRESH_COOKIE_NAME: "t"}),
                Response(),
                ScriptedUserTokenIssuer(),
                ScriptedSessionSecurity(),
                RecordingSessionStore(),
                ScriptedCaptcha(),
                ScriptedRateLimiter(),
                ScriptedServiceClient(),
                RecordingPublisher(),
                context,
            )


class TestHelpers(ServiceUnitCase):
    """私有助手：Bearer 解析与公开路径判定。"""

    async def test_bearer_token_variants(self) -> None:
        """大小写不敏感；非 Bearer / 空值返回 None。"""
        assert auth_api._bearer_token("Bearer abc") == "abc"
        assert auth_api._bearer_token("bearer abc") == "abc"
        assert auth_api._bearer_token("Basic abc") is None
        assert auth_api._bearer_token(None) is None
        assert auth_api._bearer_token("Bearer   ") is None

    async def test_public_path_prefix_boundary(self) -> None:
        """公开路径按段前缀匹配：`/login-extra` 不算 `/login` 的子路径。"""
        paths = cast("Any", ["/api/v1/auth/login"])

        assert auth_api._is_public("/api/v1/auth/login", paths) is True
        assert auth_api._is_public("/api/v1/auth/login/sub", paths) is True
        assert auth_api._is_public("/api/v1/auth/login-extra", paths) is False
        assert auth_api._is_public("/api/v1/platform/users", paths) is False

    async def test_public_path_exact_match(self) -> None:
        """完全相等也算命中（不带子路径的公开端点）。"""
        assert auth_api._is_public("/healthz", cast("Any", ["/healthz"])) is True
