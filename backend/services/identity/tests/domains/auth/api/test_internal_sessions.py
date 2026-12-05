"""内部会话端点：按用户 / 按租户撤销（服务间调用，不经网关）。

鉴权口径是「仅接受 platform / tenant 服务令牌」：用户票据与网关票据一律拒——这两个端点能一键踢人，
被用户票据调到等于给了越权踢人能力。按租户撤销的目标租户由 `tenant_code` 经租户源解析（服务 JWT
租户位是调用方，不是目标）。
"""

# 用例直调 `_require_tenant` 助手，并以替身服务身份直调端点（参数由框架注入）
# pyright: reportPrivateUsage=false, reportCallIssue=false, reportArgumentType=false

from __future__ import annotations

from typing import Any

import pytest

from bms_core.db.keys import build_tenant_db_key
from bms_core.db.tenant import TenantContext
from bms_identity.domains.auth.api import internal_sessions as internal_api
from bms_identity.domains.auth.repositories.session import SessionRepository
from bms_identity.domains.auth.schemas.session import RevokeTenantSessionsRequest, RevokeUserSessionsRequest
from tests_support.service_cases import IdentitySessionCase

pytestmark = pytest.mark.kiwi_id(3455)

_REVOKE_USER = "/api/v1/identity/internal/sessions/revoke-user"
_REVOKE_TENANT = "/api/v1/identity/internal/sessions/revoke-tenant"


class _Case(IdentitySessionCase):
    """本文件共用。"""


class TestRevokeUser(_Case):
    """按用户撤销。"""

    async def test_revokes_online_sessions(self) -> None:
        """有效会话被撤销并计入返回数量。"""
        user_id = self.user_id()
        await self.create_session(session_id=str(user_id * 100 + 1), user_id=user_id)

        from bms_core.testing.system import get_assembled_system
        from tests_support.service_token import service_client

        async with service_client(get_assembled_system().app("identity"), "platform") as client:
            response = await client.post(
                _REVOKE_USER,
                json={"user_id": str(user_id), "reason": "user_disabled"},
                headers={"X-Tenant-Id": "demo"},
            )

        assert response.status_code == 200
        assert response.json()["data"]["revoked"] >= 1

        # 撤销结果从**本用例自己的会话**读回：详情端点挂 `session:query` 权限，RBAC 就绪后
        # 默认测试主体不再天然持有该权限（权限判据属另一主题），断言「自己的行被撤销」即可。
        self.session.expire_all()
        row = await SessionRepository(self.session).get_by_session_id(str(user_id * 100 + 1))
        assert row is not None
        assert row.revoked_at is not None

    async def test_rejects_user_token(self) -> None:
        """用户票据 → 拒绝（401/403，不进业务）。"""
        response = await self.http.post(
            _REVOKE_USER,
            json={"user_id": str(self.user_id()), "reason": "user_disabled"},
        )

        assert response.status_code in (401, 403)

    async def test_missing_tenant_is_unauthorized(self) -> None:
        """缺租户上下文 → 20001。"""
        from tests_support.identity import (
            RecordingPublisher,
            RecordingSessionStore,
            ScriptedSessionSecurity,
            build_request,
        )

        request = build_request(self.app, path=_REVOKE_USER)

        with pytest.raises(Exception) as exc:
            await internal_api.revoke_user_sessions(
                request,
                RevokeUserSessionsRequest(user_id=self.user_id(), reason="user_disabled"),
                ScriptedSessionSecurity(),
                RecordingSessionStore(),
                RecordingPublisher(),
                None,
            )

        self.assert_error(exc.value, code=20001)


class TestRevokeTenant(_Case):
    """按租户撤销。"""

    async def test_endpoint_runs_in_isolated_transaction(self) -> None:
        """端点全链路（会话作用域替换为回滚事务会话，避免全局撤销污染并行用例）。"""
        from tests_support.identity import (
            RecordingPublisher,
            RecordingSessionStore,
            ScriptedSessionSecurity,
            build_request,
            create_session_row,
            rolled_back_session,
        )
        from tests_support.tenant_source import FakeTenantSource

        target = str(self.user_id() * 100 + 2)
        async with rolled_back_session() as session:
            await create_session_row(session, session_id=target, user_id=self.user_id(), commit=False)
            await session.commit()

            class _Scope:
                """会话作用域替身：进出都返回同一个回滚事务会话。"""

                async def __aenter__(self) -> Any:
                    return session

                async def __aexit__(self, *_args: object) -> None:
                    return None

            def _scope_factory(*_args: object, **_kwargs: object) -> Any:
                """构造作用域替身（签名与 `session_scope` 一致）。"""
                return _Scope()

            self.monkeypatch.setattr(internal_api, "session_scope", _scope_factory)
            response = await internal_api.revoke_tenant_sessions(
                build_request(self.app, path=_REVOKE_TENANT),
                RevokeTenantSessionsRequest(tenant_code="acme"),
                ScriptedSessionSecurity(),
                RecordingSessionStore(),
                RecordingPublisher(),
                FakeTenantSource(),
            )

            assert response.data is not None
            assert response.data.revoked >= 1

    async def test_unknown_tenant_code_is_not_found(self) -> None:
        """目标租户编码未知 → 80001（租户不存在）。"""
        from bms_core.testing.system import get_assembled_system
        from tests_support.service_token import service_client

        async with service_client(get_assembled_system().app("identity"), "platform") as client:
            response = await client.post(
                _REVOKE_TENANT,
                json={"tenant_code": "ghost"},
                headers={"X-Tenant-Id": "demo"},
            )

        self.assert_error(response, code=80001)

    async def test_require_tenant_rejects_missing_id(self) -> None:
        """租户缺主键 → 20001。"""
        context = TenantContext(code="demo", db_key=build_tenant_db_key("demo"), name="演示租户")

        with pytest.raises(Exception) as exc:
            internal_api._require_tenant(context)

        self.assert_error(exc.value, code=20001)

    async def test_target_tenant_without_id_is_unauthorized(self) -> None:
        """目标租户缺主键 → 20001（无法定位会话库）。"""
        from tests_support.identity import (
            RecordingPublisher,
            RecordingSessionStore,
            ScriptedSessionSecurity,
            build_request,
        )

        class _NoIdSource:
            """租户源替身：解析出的上下文没有主键。"""

            async def by_code(self, code: str, *, readonly: bool = False) -> TenantContext:
                """返回无主键的租户上下文。

                Args:
                    code: 租户编码。
                    readonly: 只读通道（未使用）。

                Returns:
                    TenantContext: 无主键上下文。
                """
                del readonly
                return TenantContext(code=code, db_key=build_tenant_db_key(code), name="演示")

        with pytest.raises(Exception) as exc:
            await internal_api.revoke_tenant_sessions(
                build_request(self.app, path=_REVOKE_TENANT),
                RevokeTenantSessionsRequest(tenant_code="demo"),
                ScriptedSessionSecurity(),
                RecordingSessionStore(),
                RecordingPublisher(),
                _NoIdSource(),
            )

        self.assert_error(exc.value, code=20001)

    async def test_request_contract_requires_code(self) -> None:
        """请求契约要求目标租户编码非空。"""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            RevokeTenantSessionsRequest(tenant_code="")
