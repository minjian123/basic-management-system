"""platform 内部接口客户端：凭据校验 / 改密 / 登录态 / 用户概要 / 找回目标 / JIT 建号。

本模块是 identity 与 platform 之间唯一的同步契约出口，两条口径必须守住：① 出站带服务 JWT 与
租户位（否则 platform 解析不到租户库）；② **失败一律 fail-closed**（10007），绝不把「下游不可用」
降级成「密码错误」或「账号不存在」——那会把可用性故障伪装成用户输入错误。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import PasswordPolicyViolationError, PasswordReusedError, ServiceUnavailableError
from bms_identity.services.platform_client import PLATFORM_SERVICE, PlatformCredentialClient
from tests_support.identity import ScriptedServiceClient
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3449)

_VERIFY = "/api/v1/platform/internal/credentials/verify"
_UPDATE = "/api/v1/platform/internal/credentials/update-password"
_LOGIN_STATE = "/api/v1/platform/internal/credentials/login-state"
_PROFILE = "/api/v1/platform/internal/users/profile"
_RESET_TARGET = "/api/v1/platform/internal/users/reset-target"
_CREATE_USER = "/api/v1/platform/internal/users/create"

_USER = {"id": "1001", "username": "alice", "name": "爱丽丝", "locale": "zh-CN", "timezone": "Asia/Shanghai"}


class TestVerify(ServiceUnitCase):
    """凭据校验。"""

    async def test_parses_result(self) -> None:
        """命中且有效时逐字段映射（含强制改密标记与用户概要）。"""
        client = ScriptedServiceClient()
        client.respond(
            _VERIFY,
            body={
                "code": 0,
                "data": {
                    "found": True,
                    "valid": True,
                    "locked": False,
                    "status": "enabled",
                    "rehashed": True,
                    "pwd_reset_required": True,
                    "user": _USER,
                },
            },
        )

        result = await PlatformCredentialClient(client).verify("1001", "alice", "secret")

        assert result.found is True
        assert result.valid is True
        assert result.rehashed is True
        assert result.pwd_reset_required is True
        assert result.user is not None
        assert result.user.username == "alice"
        assert result.user.id == 1001

    async def test_request_carries_tenant_and_scope(self) -> None:
        """出站带租户位与 `credential` scope（platform 据此解析租户库）。"""
        client = ScriptedServiceClient()

        await PlatformCredentialClient(client).verify("1001", "alice", "secret")

        request = client.requests[0]
        assert request.service == PLATFORM_SERVICE
        assert request.path == _VERIFY
        assert request.tenant_id == "1001"
        assert list(request.policy.scopes) == ["credential"]
        assert request.json_body is not None
        assert request.json_body["account"] == "alice"

    async def test_non_2xx_fails_closed(self) -> None:
        """下游 5xx → 10007（不是「密码错误」）。"""
        client = ScriptedServiceClient()
        client.respond(_VERIFY, status_code=503, body={})

        with pytest.raises(ServiceUnavailableError) as exc:
            await PlatformCredentialClient(client).verify("1001", "alice", "secret")

        self.assert_error(exc.value, code=10007)

    async def test_malformed_body_fails_closed(self) -> None:
        """统一响应体非对象 / 业务码非 0 / `data` 非对象三态都算契约非法。"""
        bodies: ConcurrentStableList[object] = ConcurrentStableList(
            (["oops"], {"code": 40300, "data": {}}, {"code": 0, "data": None})
        )
        for body in bodies:
            client = ScriptedServiceClient()
            client.respond(_VERIFY, body=body)

            with pytest.raises(ServiceUnavailableError):
                await PlatformCredentialClient(client).verify("1001", "alice", "secret")

    async def test_client_error_propagates(self) -> None:
        """客户端自身抛错（不可达）原样上抛，由上层统一映射。"""
        client = ScriptedServiceClient()
        client.raise_error = True

        with pytest.raises(RuntimeError):
            await PlatformCredentialClient(client).verify("1001", "alice", "secret")


class TestUpdatePassword(ServiceUnitCase):
    """改密（策略闸门的结果映射）。"""

    async def test_updated_returns_true(self) -> None:
        """更新成功 → True。"""
        client = ScriptedServiceClient()
        client.respond(_UPDATE, body={"code": 0, "data": {"updated": True, "reason": ""}})

        assert await PlatformCredentialClient(client).update_password("1001", "alice", "new") is True

    async def test_policy_violation_raises_with_violations(self) -> None:
        """复杂度不符 → 30005，并把违规清单带上去（前端逐条提示）。"""
        client = ScriptedServiceClient()
        client.respond(
            _UPDATE,
            body={"code": 0, "data": {"updated": False, "reason": "policy_violation", "violations": ["too_short"]}},
        )

        with pytest.raises(PasswordPolicyViolationError) as exc:
            await PlatformCredentialClient(client).update_password("1001", "alice", "1")

        self.assert_error(exc.value, code=30005)
        payload = exc.value.data
        assert isinstance(payload, dict)
        assert list(payload["violations"]) == ["too_short"]  # pyright: ignore[reportUnknownArgumentType]

    async def test_history_reused_raises(self) -> None:
        """命中历史密码 → 30006。"""
        client = ScriptedServiceClient()
        client.respond(_UPDATE, body={"code": 0, "data": {"updated": False, "reason": "history_reused"}})

        with pytest.raises(PasswordReusedError) as exc:
            await PlatformCredentialClient(client).update_password("1001", "alice", "old")

        self.assert_error(exc.value, code=30006)

    async def test_not_found_returns_false(self) -> None:
        """账号不存在 → False（由调用侧映射成令牌无效，不额外抛错）。"""
        client = ScriptedServiceClient()
        client.respond(_UPDATE, body={"code": 0, "data": {"updated": False, "reason": "not_found"}})

        assert await PlatformCredentialClient(client).update_password("1001", "ghost", "new") is False


class TestLoginState(ServiceUnitCase):
    """登录态写回（成功清零 / 失败累计 / 达阈值锁定）。"""

    async def test_success_omits_failure_fields(self) -> None:
        """成功写回只带 `success`（不带失败计数与锁定时长）。"""
        client = ScriptedServiceClient()

        await PlatformCredentialClient(client).login_state("1001", "alice", success=True)

        body = client.requests[0].json_body
        assert body is not None
        assert body["success"] is True
        assert "failed_count" not in body
        assert "lock_seconds" not in body

    async def test_failure_carries_count_and_lock(self) -> None:
        """失败写回带失败计数与锁定时长。"""
        client = ScriptedServiceClient()

        await PlatformCredentialClient(client).login_state(
            "1001", "alice", success=False, failed_count=5, lock_seconds=900
        )

        body = client.requests[0].json_body
        assert body is not None
        assert body["failed_count"] == 5
        assert body["lock_seconds"] == 900

    async def test_parses_state(self) -> None:
        """回读登录态字段（失败计数 / 锁定到期 / 最近登录）。"""
        client = ScriptedServiceClient()
        client.respond(
            _LOGIN_STATE,
            body={"code": 0, "data": {"failed_count": 2, "locked_until": "2026-01-01T00:00:00"}},
        )

        state = await PlatformCredentialClient(client).login_state("1001", "alice", success=False, failed_count=2)

        assert state.failed_count == 2
        assert state.locked_until == "2026-01-01T00:00:00"


class TestReadPaths(ServiceUnitCase):
    """用户概要 / 找回目标 / JIT 建号（统一走 `user_profile` scope）。"""

    async def test_user_profile(self) -> None:
        """用户概要：路径与 scope 正确，结果原样映射。"""
        client = ScriptedServiceClient()
        client.respond(_PROFILE, body={"code": 0, "data": {"found": True, "user": _USER}})

        result = await PlatformCredentialClient(client).user_profile("1001", 1001)

        request = client.requests[0]
        assert request.path == _PROFILE
        assert list(request.policy.scopes) == ["user_profile"]
        assert request.json_body is not None
        assert request.json_body["user_id"] == 1001
        assert result.found is True

    async def test_reset_target(self) -> None:
        """找回目标：投递通道与目标原样回带（内部用，不对外回显）。"""
        client = ScriptedServiceClient()
        client.respond(
            _RESET_TARGET,
            body={
                "code": 0,
                "data": {
                    "found": True,
                    "user_id": "1001",
                    "account": "alice",
                    "deliverable": True,
                    "channel": "email",
                    "target": "a***@example.com",
                },
            },
        )

        result = await PlatformCredentialClient(client).reset_target("1001", "alice")

        assert result.deliverable is True
        assert result.channel == "email"
        assert result.target == "a***@example.com"

    async def test_create_user(self) -> None:
        """JIT 建号：撞名时回 `created=False` + 原因（调用侧换后缀重试）。"""
        client = ScriptedServiceClient()
        client.respond(_CREATE_USER, body={"code": 0, "data": {"created": False, "reason": "duplicate"}})

        result = await PlatformCredentialClient(client).create_user(
            "1001", username="alice", name="爱丽丝", locale="zh-CN", timezone=None
        )

        body = client.requests[0].json_body
        assert body is not None
        assert body["username"] == "alice"
        assert body["timezone"] is None
        assert result.created is False
        assert result.reason == "duplicate"
