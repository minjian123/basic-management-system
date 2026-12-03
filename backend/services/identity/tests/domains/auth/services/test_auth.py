"""本地登录 / 刷新 / 登出编排（`LoginService`）与当前用户概要。

三条主链路的分支都不多，但每一步的**失败语义**决定安全口径：凭据无效要计失败并按阈值锁定、
账号停用不进失败计数、下游不可用必须是 10007（不能伪装成密码错误）；刷新链路的每一次校验失败
都必须是 20001（统一「请重新登录」），不得泄露「会话存在但令牌不对」。
"""

from __future__ import annotations

import pytest

from bms_core.core.config import LoginSettings, SessionSettings
from bms_core.core.exceptions import (
    AccountDisabledError,
    AccountLockedError,
    AuthError,
    CaptchaVerifyError,
    LoginFailedError,
    ParamError,
    RateLimitError,
)
from bms_core.ratelimit.base import RateLimitDecision
from bms_identity.domains.auth.repositories.session import SessionRepository
from bms_identity.domains.auth.schemas.auth import CaptchaInput, LoginRequest
from bms_identity.domains.auth.services.auth import CurrentUserService, LoginService
from bms_identity.domains.auth.services.session_issuer import hash_refresh_token
from bms_identity.services.platform_client import PlatformCredentialClient
from tests_support.identity import (
    TEST_PASSWORD,
    RecordingPublisher,
    RecordingSessionStore,
    ScriptedCaptcha,
    ScriptedRateLimiter,
    ScriptedServiceClient,
    ScriptedSessionSecurity,
    ScriptedUserTokenIssuer,
    expired_at,
    utc_now,
)
from tests_support.service_cases import IdentityDbCase

pytestmark = pytest.mark.kiwi_id(3464)

_VERIFY = "/api/v1/platform/internal/credentials/verify"
_LOGIN_STATE = "/api/v1/platform/internal/credentials/login-state"
_PROFILE = "/api/v1/platform/internal/users/profile"

_USER = {"id": "1001", "username": "alice", "name": "爱丽丝", "locale": "zh-CN", "timezone": "Asia/Shanghai"}
_PROFILE_USER = {**_USER, "status": "enabled"}
"""用户概要（`/internal/users/profile`）比凭据校验多一个 `status` 字段。"""


def _verify_body(
    *, found: bool = True, valid: bool = True, locked: bool = False, status: str = "enabled", user_id: int = 1001
) -> object:
    """构造凭据校验响应体。

    Args:
        found: 账号是否存在。
        valid: 口令是否匹配。
        locked: 是否锁定。
        status: 账号状态。
        user_id: 命中用户主键（用例传本用例专属 id，避免扫到他人会话）。

    Returns:
        object: 统一响应体。
    """
    user = {**_USER, "id": str(user_id)}
    return {
        "code": 0,
        "data": {
            "found": found,
            "valid": valid,
            "locked": locked,
            "status": status,
            "user": user if found else None,
            "pwd_reset_required": False,
        },
    }


class _Case(IdentityDbCase):
    """本文件共用的服务构造。"""

    def track(self, value: int) -> str:
        """派生本用例专属的会话 id（雪花量级十进制串，跨用例 / 跨轮不撞）。

        Args:
            value: 期望的会话编号。

        Returns:
            str: 会话 id。
        """
        return str(self.user_id() * 100000 + value)

    def sid(self) -> str:
        """派生本用例专属的会话 id（雪花量级十进制串，跨用例不撞）。

        Returns:
            str: 会话 id。
        """
        return str(self.user_id() * 100 + 91)

    def _service(
        self,
        *,
        verify: object | None = None,
        captcha: ScriptedCaptcha | None = None,
        limiter: ScriptedRateLimiter | None = None,
        store: RecordingSessionStore | None = None,
        tokens: ScriptedUserTokenIssuer | None = None,
        login: LoginSettings | None = None,
    ) -> tuple[LoginService, ScriptedServiceClient, RecordingSessionStore, ScriptedUserTokenIssuer]:
        """构造登录服务与替身。

        Args:
            verify: 凭据校验响应体（缺省命中且有效）。
            captcha: 验证码替身。
            limiter: 限流替身。
            store: 会话存储替身。
            tokens: 令牌签发替身。
            login: 登录配置。

        Returns:
            tuple: （服务, 平台客户端替身, 会话存储替身, 令牌签发替身）。
        """
        client = ScriptedServiceClient()
        client.respond(_VERIFY, body=verify if verify is not None else _verify_body(user_id=self.user_id()))
        client.respond(_LOGIN_STATE, body={"code": 0, "data": {"failed_count": 0}})
        store = store or RecordingSessionStore()
        tokens = tokens or ScriptedUserTokenIssuer()
        security = ScriptedSessionSecurity(session_ids=(self.sid(),))
        service = LoginService(
            session=self.session,
            uow=self.uow,
            user_token_issuer=tokens,
            session_security=security,
            session_store=store,
            captcha=captcha or ScriptedCaptcha(),
            rate_limiter=limiter or ScriptedRateLimiter(),
            platform_client=PlatformCredentialClient(client),
            login_settings=login or LoginSettings(),
            session_settings=SessionSettings(max_active=5),
            realtime_publisher=RecordingPublisher(),
        )
        return service, client, store, tokens


class TestLogin(_Case):
    """登录：成功路径与六类失败。"""

    async def test_success_persists_session(self) -> None:
        """成功：签发 → 落库 → 写标记 → 清失败计数 → 写回成功登录态。"""
        service, client, store, _ = self._service()

        outcome = await service.login(
            LoginRequest(account="alice", password=TEST_PASSWORD, remember_me=True),
            tenant_id="1001",
            tenant_code="demo",
            ip="10.0.0.1",
            user_agent="pytest",
        )

        record = await SessionRepository(self.session).get_by_session_id(self.sid())
        assert record is not None
        assert record.user_id == self.user_id()
        assert store.saved[0] == self.sid()
        assert outcome.refresh_token == f"refresh-{self.sid()}"
        assert outcome.result.user.username == "alice"
        assert outcome.result.user.tenant == "demo"
        paths = [request.path for request in client.requests]
        assert paths == [_VERIFY, _LOGIN_STATE]
        assert client.requests[1].json_body is not None
        assert client.requests[1].json_body["success"] is True

    async def test_locked_account(self) -> None:
        """锁定 → 20003（先于任何失败计数）。"""
        service, _, _, _ = self._service(verify=_verify_body(locked=True))

        with pytest.raises(AccountLockedError) as exc:
            await service.login(
                LoginRequest(account="alice", password=TEST_PASSWORD),
                tenant_id="1001",
                tenant_code="demo",
                ip=None,
                user_agent=None,
            )

        self.assert_error(exc.value, code=20003)

    async def test_bad_credentials_counts_failure(self) -> None:
        """凭据无效 → 20002，且写回失败登录态。"""
        service, client, _, _ = self._service(verify=_verify_body(found=False))

        with pytest.raises(LoginFailedError) as exc:
            await service.login(
                LoginRequest(account="alice", password="wrong"),
                tenant_id="1001",
                tenant_code="demo",
                ip=None,
                user_agent=None,
            )

        self.assert_error(exc.value, code=20002)
        state_request = client.requests[-1]
        assert state_request.path == _LOGIN_STATE
        assert state_request.json_body is not None
        assert state_request.json_body["success"] is False

    async def test_failure_reaching_threshold_locks(self) -> None:
        """失败次数达阈值 → 20003，并把锁定时长写回 platform。"""
        limiter = ScriptedRateLimiter(
            decisions=lambda key, rule: RateLimitDecision(allowed=True, limit=rule.limit, remaining=0, reset_after=0)
        )
        service, client, _, _ = self._service(verify=_verify_body(found=False), limiter=limiter)

        with pytest.raises(AccountLockedError):
            await service.login(
                LoginRequest(account="alice", password="wrong"),
                tenant_id="1001",
                tenant_code="demo",
                ip=None,
                user_agent=None,
            )

        body = client.requests[-1].json_body
        assert body is not None
        assert body["lock_seconds"] == LoginSettings().lock_seconds

    async def test_disabled_account(self) -> None:
        """停用账号 → 20004（不写失败计数）。"""
        service, _, _, _ = self._service(verify=_verify_body(status="disabled"))

        with pytest.raises(AccountDisabledError) as exc:
            await service.login(
                LoginRequest(account="alice", password=TEST_PASSWORD),
                tenant_id="1001",
                tenant_code="demo",
                ip=None,
                user_agent=None,
            )

        self.assert_error(exc.value, code=20004)

    async def test_rate_limit_blocks_before_verify(self) -> None:
        """请求限流命中 → 10005，且不发起凭据校验。"""
        limiter = ScriptedRateLimiter(
            decisions=lambda key, rule: RateLimitDecision(allowed=False, limit=rule.limit, remaining=0, reset_after=9)
        )
        service, client, _, _ = self._service(limiter=limiter)

        with pytest.raises(RateLimitError):
            await service.login(
                LoginRequest(account="alice", password=TEST_PASSWORD),
                tenant_id="1001",
                tenant_code="demo",
                ip="10.0.0.1",
                user_agent=None,
            )

        assert [request.path for request in client.requests] == []
        assert len(limiter.checked) == 1

    async def test_ip_dimension_skipped_without_ip(self) -> None:
        """无 IP 时跳过 IP 维度，只校验账号维度。"""
        limiter = ScriptedRateLimiter()
        service, _, _, _ = self._service(limiter=limiter)

        await service.login(
            LoginRequest(account="alice", password=TEST_PASSWORD),
            tenant_id="1001",
            tenant_code="demo",
            ip=None,
            user_agent=None,
        )

        assert len(limiter.checked) == 1

    async def test_captcha_required_but_missing(self) -> None:
        """策略强制且未携带 → 20101。"""
        service, client, _, _ = self._service(captcha=ScriptedCaptcha(required=True))

        with pytest.raises(CaptchaVerifyError) as exc:
            await service.login(
                LoginRequest(account="alice", password=TEST_PASSWORD),
                tenant_id="1001",
                tenant_code="demo",
                ip=None,
                user_agent=None,
            )

        self.assert_error(exc.value, code=20101)
        assert [request.path for request in client.requests] == []

    async def test_captcha_required_after_failures(self) -> None:
        """连续失败达策略阈值后强制验证码（即使策略未开强制）。"""
        limiter = ScriptedRateLimiter()
        limiter.peek_value = 3
        service, _, _, _ = self._service(captcha=ScriptedCaptcha(required=False), limiter=limiter)

        with pytest.raises(CaptchaVerifyError):
            await service.login(
                LoginRequest(account="alice", password=TEST_PASSWORD),
                tenant_id="1001",
                tenant_code="demo",
                ip=None,
                user_agent=None,
            )

    async def test_captcha_invalid_kind_is_param_error(self) -> None:
        """验证码形态非法 → 10001（不是验证码校验失败）。"""
        service, _, _, _ = self._service(captcha=ScriptedCaptcha(required=False))

        with pytest.raises(ParamError) as exc:
            await service.login(
                LoginRequest(account="alice", password=TEST_PASSWORD, captcha=CaptchaInput(kind="ghost")),
                tenant_id="1001",
                tenant_code="demo",
                ip=None,
                user_agent=None,
            )

        self.assert_error(exc.value, code=10001)

    async def test_captcha_rejected(self) -> None:
        """凭证校验不通过 → 20101，且不发凭据校验。"""
        captcha = ScriptedCaptcha(required=False, reject=True)
        service, client, _, _ = self._service(captcha=captcha)

        with pytest.raises(CaptchaVerifyError):
            await service.login(
                LoginRequest(account="alice", password=TEST_PASSWORD, captcha=CaptchaInput(code="0000")),
                tenant_id="1001",
                tenant_code="demo",
                ip=None,
                user_agent=None,
            )

        assert [request.path for request in client.requests] == []
        assert len(captcha.verified) == 1


class TestRefresh(_Case):
    """刷新轮换：每次校验失败都必须是 20001。"""

    async def test_success_rotates_hash(self) -> None:
        """命中且哈希一致：换新双 token、滚动过期时间、重写标记。"""
        tokens = ScriptedUserTokenIssuer()
        token = tokens.token_for(session_id=self.track(9201), tenant_id="1001")
        await self.create_session(
            session_id=self.track(9201),
            user_id=1001,
            refresh_token_hash=hash_refresh_token(token),
            remember_me=True,
        )
        service, _, store, _ = self._service(tokens=tokens)

        outcome = await service.refresh(token, tenant_id="1001", ip="10.0.0.1", user_agent="pytest")

        record = await SessionRepository(self.session).get_by_session_id(self.track(9201))
        assert record is not None
        assert record.refresh_token_hash == hash_refresh_token(outcome.refresh_token)
        assert record.expires_at > utc_now()
        assert store.saved[0] == self.track(9201)
        assert outcome.result.access_token == f"access-{self.track(9201)}"

    async def test_tenant_mismatch(self) -> None:
        """令牌租户与请求租户不一致 → 20001。"""
        tokens = ScriptedUserTokenIssuer()
        token = tokens.token_for(session_id=self.track(9202), tenant_id="2002")
        service, _, _, _ = self._service(tokens=tokens)

        with pytest.raises(AuthError) as exc:
            await service.refresh(token, tenant_id="1001", ip=None, user_agent=None)

        self.assert_error(exc.value, code=20001)

    async def test_missing_tenant_on_request(self) -> None:
        """请求未带租户 → 20001（无租户无法定位会话库）。"""
        tokens = ScriptedUserTokenIssuer()
        token = tokens.token_for(session_id=self.track(9203), tenant_id="1001")
        service, _, _, _ = self._service(tokens=tokens)

        with pytest.raises(AuthError):
            await service.refresh(token, tenant_id=None, ip=None, user_agent=None)

    async def test_missing_session_id_claim(self) -> None:
        """令牌缺 `jti` → 20001。"""
        from bms_core.core.concurrent import ConcurrentStableFrozenDict
        from bms_core.oauth.verify import VerifiedToken

        tokens = ScriptedUserTokenIssuer()
        token = "refresh-no-jti"
        tokens.verified[token] = VerifiedToken(
            subject="1", tenant_id="1001", payload=ConcurrentStableFrozenDict({"tenant_id": "1001"})
        )
        service, _, _, _ = self._service(tokens=tokens)

        with pytest.raises(AuthError):
            await service.refresh(token, tenant_id="1001", ip=None, user_agent=None)

    async def test_blacklisted_token(self) -> None:
        """已拉黑（登出 / 踢出）→ 20001。"""
        tokens = ScriptedUserTokenIssuer()
        token = tokens.token_for(session_id=self.track(9205), tenant_id="1001")
        store = RecordingSessionStore()
        await store.blacklist(f"bms:global:token:blacklist:{self.track(9205)}", ttl=10)
        service, _, _, _ = self._service(tokens=tokens, store=store)

        with pytest.raises(AuthError):
            await service.refresh(token, tenant_id="1001", ip=None, user_agent=None)

    async def test_missing_session_marker(self) -> None:
        """运行时标记缺失（会话已失效）→ 20001。"""
        tokens = ScriptedUserTokenIssuer()
        token = tokens.token_for(session_id=self.track(9206), tenant_id="1001")
        service, _, _, _ = self._service(tokens=tokens, store=RecordingSessionStore(present=False))

        with pytest.raises(AuthError):
            await service.refresh(token, tenant_id="1001", ip=None, user_agent=None)

    async def test_record_missing(self) -> None:
        """记录缺失 → 20001。"""
        tokens = ScriptedUserTokenIssuer()
        token = tokens.token_for(session_id=self.track(9207), tenant_id="1001")
        service, _, _, _ = self._service(tokens=tokens)

        with pytest.raises(AuthError):
            await service.refresh(token, tenant_id="1001", ip=None, user_agent=None)

    async def test_record_revoked(self) -> None:
        """记录已撤销 → 20001。"""
        tokens = ScriptedUserTokenIssuer()
        token = tokens.token_for(session_id=self.track(9208), tenant_id="1001")
        await self.create_session(
            session_id=self.track(9208), user_id=1001, refresh_token_hash=hash_refresh_token(token), revoked=True
        )
        service, _, _, _ = self._service(tokens=tokens)

        with pytest.raises(AuthError):
            await service.refresh(token, tenant_id="1001", ip=None, user_agent=None)

    async def test_record_expired(self) -> None:
        """记录已过期 → 20001。"""
        tokens = ScriptedUserTokenIssuer()
        token = tokens.token_for(session_id=self.track(9209), tenant_id="1001")
        await self.create_session(
            session_id=self.track(9209),
            user_id=1001,
            refresh_token_hash=hash_refresh_token(token),
            expires_at=expired_at(minutes=-5),
        )
        service, _, _, _ = self._service(tokens=tokens)

        with pytest.raises(AuthError):
            await service.refresh(token, tenant_id="1001", ip=None, user_agent=None)

    async def test_hash_mismatch(self) -> None:
        """哈希不一致（旧 refresh 重放）→ 20001。"""
        tokens = ScriptedUserTokenIssuer()
        token = tokens.token_for(session_id=self.track(9210), tenant_id="1001")
        await self.create_session(
            session_id=self.track(9210), user_id=1001, refresh_token_hash=hash_refresh_token("other"), remember_me=False
        )
        service, _, _, _ = self._service(tokens=tokens)

        with pytest.raises(AuthError):
            await service.refresh(token, tenant_id="1001", ip=None, user_agent=None)

    async def test_legacy_row_without_remember_me_uses_long_ttl(self) -> None:
        """历史行 `remember_me` 为 NULL 时按「记住我」处理（14 天）。"""
        tokens = ScriptedUserTokenIssuer()
        token = tokens.token_for(session_id=self.track(9211), tenant_id="1001")
        await self.create_session(
            session_id=self.track(9211), user_id=1001, refresh_token_hash=hash_refresh_token(token), remember_me=None
        )
        service, _, _, _ = self._service(tokens=tokens)

        outcome = await service.refresh(token, tenant_id="1001", ip=None, user_agent=None)

        assert outcome.remember_me is True


class TestLogout(_Case):
    """登出（幂等，尽力而为）。"""

    async def test_without_token_is_noop(self) -> None:
        """没有 refresh 票据：直接返回（路由已清 cookie）。"""
        service, _, store, _ = self._service()

        await service.logout(None, tenant_id="1001")

        assert store.blacklisted == []

    async def test_invalid_token_is_noop(self) -> None:
        """验签失败：视为已登出，不抛错。"""
        tokens = ScriptedUserTokenIssuer()
        tokens.verify_error = AuthError("bad token")
        service, _, store, _ = self._service(tokens=tokens)

        await service.logout("broken", tenant_id="1001")

        assert store.blacklisted == []

    async def test_token_without_session_is_noop(self) -> None:
        """缺 `jti`：无从撤销，直接返回。"""
        from bms_core.core.concurrent import ConcurrentStableFrozenDict
        from bms_core.oauth.verify import VerifiedToken

        tokens = ScriptedUserTokenIssuer()
        token = "refresh-no-jti"
        tokens.verified[token] = VerifiedToken(subject="1", payload=ConcurrentStableFrozenDict({"tenant_id": "1001"}))
        service, _, store, _ = self._service(tokens=tokens)

        await service.logout(token, tenant_id="1001")

        assert store.blacklisted == []

    async def test_tenant_mismatch_is_noop(self) -> None:
        """令牌租户与请求租户不一致：不撤销（避免跨租户误踢）。"""
        tokens = ScriptedUserTokenIssuer()
        token = tokens.token_for(session_id=self.track(9302), tenant_id="2002")
        await self.create_session(
            session_id=self.track(9302), user_id=1001, refresh_token_hash=hash_refresh_token(token)
        )
        service, _, store, _ = self._service(tokens=tokens)

        await service.logout(token, tenant_id="1001")

        assert store.blacklisted == []

    async def test_revokes_session_without_broadcast(self) -> None:
        """有效票据：撤销会话 + 拉黑 + 删标记，且不广播。"""
        tokens = ScriptedUserTokenIssuer()
        token = tokens.token_for(session_id=self.track(9303), tenant_id="1001")
        await self.create_session(
            session_id=self.track(9303), user_id=1001, refresh_token_hash=hash_refresh_token(token)
        )
        publisher = RecordingPublisher()
        store = RecordingSessionStore()
        service = LoginService(
            session=self.session,
            uow=self.uow,
            user_token_issuer=tokens,
            session_security=ScriptedSessionSecurity(),
            session_store=store,
            captcha=ScriptedCaptcha(),
            rate_limiter=ScriptedRateLimiter(),
            platform_client=PlatformCredentialClient(ScriptedServiceClient()),
            login_settings=LoginSettings(),
            session_settings=SessionSettings(),
            realtime_publisher=publisher,
        )

        await service.logout(token, tenant_id="1001")

        record = await SessionRepository(self.session).get_by_session_id(self.track(9303))
        assert record is not None
        assert record.revoked_at is not None
        assert store.blacklisted
        assert publisher.events == []

    async def test_cleanup_failure_is_swallowed(self) -> None:
        """运行时清理异常不抛出（登出尽力而为）。"""
        tokens = ScriptedUserTokenIssuer()
        token = tokens.token_for(session_id=self.track(9304), tenant_id="1001")
        await self.create_session(
            session_id=self.track(9304), user_id=1001, refresh_token_hash=hash_refresh_token(token)
        )
        service = LoginService(
            session=self.session,
            uow=self.uow,
            user_token_issuer=tokens,
            session_security=ScriptedSessionSecurity(),
            session_store=RecordingSessionStore(fail_on="blacklist"),
            captcha=ScriptedCaptcha(),
            rate_limiter=ScriptedRateLimiter(),
            platform_client=PlatformCredentialClient(ScriptedServiceClient()),
            login_settings=LoginSettings(),
            session_settings=SessionSettings(),
            realtime_publisher=RecordingPublisher(),
        )

        await service.logout(token, tenant_id="1001")

        record = await SessionRepository(self.session).get_by_session_id(self.track(9304))
        assert record is not None
        assert record.revoked_at is not None


class TestCurrentUser(_Case):
    """当前用户概要（首屏静默续期恢复上下文）。"""

    async def test_success(self) -> None:
        """命中且启用：映射为用户概要（含强制改密标记）。"""
        client = ScriptedServiceClient()
        client.respond(_PROFILE, body={"code": 0, "data": {"found": True, "user": _PROFILE_USER}})

        summary = await CurrentUserService(PlatformCredentialClient(client)).current_user(
            user_id=1001, tenant_id="1001", tenant_code="demo"
        )

        assert summary.id == 1001
        assert summary.tenant == "demo"
        assert summary.must_change_password is False

    async def test_missing_user_id(self) -> None:
        """缺用户标识 → 20001。"""
        service = CurrentUserService(PlatformCredentialClient(ScriptedServiceClient()))

        with pytest.raises(AuthError):
            await service.current_user(user_id=None, tenant_id="1001", tenant_code="demo")

    async def test_user_not_found(self) -> None:
        """用户不存在 → 20001（按登录态失效处理）。"""
        client = ScriptedServiceClient()
        client.respond(_PROFILE, body={"code": 0, "data": {"found": False, "user": None}})

        with pytest.raises(AuthError):
            await CurrentUserService(PlatformCredentialClient(client)).current_user(
                user_id=1001, tenant_id="1001", tenant_code="demo"
            )

    async def test_user_disabled(self) -> None:
        """账号停用 → 20004（按登录态失效处理，前端走统一 401 路径）。"""
        client = ScriptedServiceClient()
        client.respond(
            _PROFILE, body={"code": 0, "data": {"found": True, "user": {**_PROFILE_USER, "status": "disabled"}}}
        )
        service = CurrentUserService(PlatformCredentialClient(client))

        with pytest.raises(AccountDisabledError) as exc:
            await service.current_user(user_id=1001, tenant_id="1001", tenant_code="demo")

        self.assert_error(exc.value, code=20004)
