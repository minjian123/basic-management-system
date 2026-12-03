"""自助找回密码服务：发起（防枚举）与重置（一次性令牌 + 会话全失效）。

防枚举是硬口径：**成功路径恒 `{sent: true}`**，账号不存在 / 停用 / 无可用通道一律不发送、也不
改变响应。重置链路必须「先消费令牌再改密」——反过来会让并发重放有窗口；平台/通知/存储不可用
一律 fail-closed（10007），不假装已发送。
"""

from __future__ import annotations

import pytest

from bms_core.core.config import PasswordResetSettings
from bms_core.core.exceptions import (
    CaptchaVerifyError,
    ParamError,
    PasswordResetTokenError,
    PasswordResetTooFrequentError,
    ServiceUnavailableError,
)
from bms_core.ratelimit.base import RateLimitDecision
from bms_identity.domains.auth.repositories.session import SessionRepository
from bms_identity.domains.auth.schemas.auth import CaptchaInput
from bms_identity.domains.auth.services.password_reset import PASSWORD_RESET_NAMESPACE, PasswordResetService
from bms_identity.domains.auth.services.session import SessionService
from bms_identity.services.platform_client import PlatformCredentialClient
from tests_support.identity import (
    MemoryIdpStateStore,
    RecordingNotifier,
    RecordingPublisher,
    RecordingSessionStore,
    ScriptedCaptcha,
    ScriptedRateLimiter,
    ScriptedServiceClient,
    ScriptedSessionSecurity,
)
from tests_support.service_cases import IdentityDbCase

pytestmark = pytest.mark.kiwi_id(3466)

_TARGET = "/api/v1/platform/internal/users/reset-target"
_UPDATE = "/api/v1/platform/internal/credentials/update-password"


def _target_body(*, found: bool = True, deliverable: bool = True, channel: str = "email") -> object:
    """构造重置目标响应体。

    Args:
        found: 账号是否存在。
        deliverable: 是否可送达。
        channel: 投递通道。

    Returns:
        object: 统一响应体。
    """
    return {
        "code": 0,
        "data": {
            "found": found,
            "user_id": "1001" if found else None,
            "account": "alice" if found else "",
            "deliverable": deliverable,
            "channel": channel if deliverable else "",
            "target": "a***@example.com" if deliverable else "",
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

    def _service(
        self,
        *,
        target: object | None = None,
        update: object | None = None,
        captcha: ScriptedCaptcha | None = None,
        limiter: ScriptedRateLimiter | None = None,
        state: MemoryIdpStateStore | None = None,
        notifier: RecordingNotifier | None = None,
        settings: PasswordResetSettings | None = None,
    ) -> tuple[
        PasswordResetService,
        ScriptedServiceClient,
        MemoryIdpStateStore,
        RecordingNotifier,
        RecordingSessionStore,
    ]:
        """构造找回密码服务与替身。

        Args:
            target: 重置目标响应体。
            update: 改密响应体。
            captcha: 验证码替身。
            limiter: 限流替身。
            state: 流程状态替身。
            notifier: 通知替身。
            settings: 找回密码配置。

        Returns:
            tuple: 服务、平台客户端、状态存储、通知、会话存储五个替身。
        """
        client = ScriptedServiceClient()
        client.respond(_TARGET, body=target if target is not None else _target_body())
        client.respond(_UPDATE, body=update if update is not None else {"code": 0, "data": {"updated": True}})
        state = state or MemoryIdpStateStore()
        notifier = notifier or RecordingNotifier()
        store = RecordingSessionStore()
        session_service = SessionService(
            session=self.session,
            uow=self.uow,
            security=ScriptedSessionSecurity(),
            store=store,
            publisher=RecordingPublisher(),
        )
        service = PasswordResetService(
            platform_client=PlatformCredentialClient(client),
            captcha=captcha or ScriptedCaptcha(),
            rate_limiter=limiter or ScriptedRateLimiter(),
            state_store=state,
            notifier=notifier,
            session_service=session_service,
            settings=settings or PasswordResetSettings(),
        )
        return service, client, state, notifier, store


class TestRequestReset(_Case):
    """发起找回：恒成功响应，差异只在「发不发」。"""

    async def test_success_saves_token_and_sends_mail(self) -> None:
        """可送达：写令牌（命名空间 `pwdreset`）+ 发邮件，响应恒 `sent=True`。"""
        service, client, state, notifier, _ = self._service()

        result = await service.request_reset("alice", None, tenant_id="1001", tenant_code="demo", ip="10.0.0.1")

        assert result.sent is True
        assert state.saved
        message = notifier.messages[0]
        assert message.channel.value == "email"
        assert message.recipient == "a***@example.com"
        assert message.biz_type == "password_reset"
        paths = [request.path for request in client.requests]
        assert paths == [_TARGET]

    async def test_sms_channel_uses_template(self) -> None:
        """短信通道带模板 code 与参数（真实渠道必带模板）。"""
        service, _, _, notifier, _ = self._service(target=_target_body(channel="sms"))

        await service.request_reset("13800000000", None, tenant_id="1001", tenant_code="demo", ip=None)

        message = notifier.messages[0]
        assert message.channel.value == "sms"
        assert message.template_code == "sms_password_reset"
        assert message.params is not None
        assert message.params["account"] == "alice"

    async def test_not_deliverable_returns_sent_without_sending(self) -> None:
        """账号存在但无可用通道：不发送、不写令牌，响应仍 `sent=True`。"""
        service, _, state, notifier, _ = self._service(target=_target_body(deliverable=False))

        result = await service.request_reset("alice", None, tenant_id="1001", tenant_code="demo", ip=None)

        assert result.sent is True
        assert state.saved == []
        assert notifier.messages == []

    async def test_unknown_account_returns_sent(self) -> None:
        """账号不存在：同响应（防枚举），不发任何东西。"""
        service, _, state, notifier, _ = self._service(target=_target_body(found=False, deliverable=False))

        result = await service.request_reset("ghost", None, tenant_id="1001", tenant_code="demo", ip=None)

        assert result.sent is True
        assert state.saved == []
        assert notifier.messages == []

    async def test_ip_limit_hit(self) -> None:
        """IP 维度限流命中 → 20006，且不再解析目标。"""
        limiter = ScriptedRateLimiter(
            decisions=lambda key, rule: RateLimitDecision(allowed=False, limit=rule.limit, remaining=0, reset_after=5)
        )
        service, client, _, _, _ = self._service(limiter=limiter)

        with pytest.raises(PasswordResetTooFrequentError) as exc:
            await service.request_reset("alice", None, tenant_id="1001", tenant_code="demo", ip="10.0.0.1")

        self.assert_error(exc.value, code=20006)
        assert [request.path for request in client.requests] == []

    async def test_ip_limit_skipped_without_ip(self) -> None:
        """无 IP 时跳过 IP 维度限流（标识 + 用户两维照常校验）。"""
        limiter = ScriptedRateLimiter()
        service, _, _, _, _ = self._service(limiter=limiter)

        await service.request_reset("alice", None, tenant_id="1001", tenant_code="demo", ip=None)

        assert len(limiter.checked) == 2
        assert all("password-reset-ip" not in key for key in limiter.checked)

    async def test_user_dimension_checked_after_hit(self) -> None:
        """命中账号后追加用户维度限流（防多标识绕过）。"""
        limiter = ScriptedRateLimiter()
        service, _, _, _, _ = self._service(limiter=limiter)

        await service.request_reset("alice", None, tenant_id="1001", tenant_code="demo", ip=None)

        assert len(limiter.checked) == 2

    async def test_captcha_required_but_missing(self) -> None:
        """策略强制且未携带 → 20101。"""
        service, _, _, _, _ = self._service(captcha=ScriptedCaptcha(required=True))

        with pytest.raises(CaptchaVerifyError) as exc:
            await service.request_reset("alice", None, tenant_id="1001", tenant_code="demo", ip=None)

        self.assert_error(exc.value, code=20101)

    async def test_captcha_invalid_kind(self) -> None:
        """验证码形态非法 → 10001。"""
        service, _, _, _, _ = self._service(captcha=ScriptedCaptcha(required=False))

        with pytest.raises(ParamError) as exc:
            await service.request_reset(
                "alice", CaptchaInput(kind="ghost"), tenant_id="1001", tenant_code="demo", ip=None
            )

        self.assert_error(exc.value, code=10001)

    async def test_captcha_rejected(self) -> None:
        """凭证不通过 → 20101。"""
        service, _, _, _, _ = self._service(captcha=ScriptedCaptcha(required=False, reject=True))

        with pytest.raises(CaptchaVerifyError):
            await service.request_reset(
                "alice", CaptchaInput(code="0000"), tenant_id="1001", tenant_code="demo", ip=None
            )

    async def test_state_store_failure_is_service_unavailable(self) -> None:
        """令牌写入失败 → 10007（不假报已发送）。"""
        service, _, _, _, _ = self._service(state=MemoryIdpStateStore(fail_save=True))

        with pytest.raises(ServiceUnavailableError) as exc:
            await service.request_reset("alice", None, tenant_id="1001", tenant_code="demo", ip=None)

        self.assert_error(exc.value, code=10007)

    async def test_reset_url_renders_link(self) -> None:
        """配置了重置页基址时，通知正文带完整链接（而非纯令牌）。"""
        service, _, _, notifier, _ = self._service(
            settings=PasswordResetSettings(reset_url="https://example.com/reset")
        )

        await service.request_reset("alice", None, tenant_id="1001", tenant_code="demo", ip=None)

        content = notifier.messages[0].content
        assert "https://example.com/reset?token=" in content
        assert "tenant=demo" in content

    async def test_notifier_failure_is_service_unavailable(self) -> None:
        """通知渠道抛错 → 10007。"""
        service, _, _, _, _ = self._service(notifier=RecordingNotifier(raise_error=True))

        with pytest.raises(ServiceUnavailableError):
            await service.request_reset("alice", None, tenant_id="1001", tenant_code="demo", ip=None)

    async def test_notifier_undelivered_is_service_unavailable(self) -> None:
        """渠道未送达 → 10007。"""
        service, _, _, _, _ = self._service(notifier=RecordingNotifier(delivered=False))

        with pytest.raises(ServiceUnavailableError):
            await service.request_reset("alice", None, tenant_id="1001", tenant_code="demo", ip=None)


class TestResetPassword(_Case):
    """提交重置：一次性消费 → 改密 → 会话全失效。"""

    async def _seed_token(self, state: MemoryIdpStateStore, payload: object) -> str:
        """写入一枚重置令牌。

        Args:
            state: 流程状态替身。
            payload: 载荷。

        Returns:
            str: 令牌原文。
        """
        from bms_core.core.concurrent import ConcurrentStableDict

        token = "reset-token-1"
        await state.save(
            token,
            ConcurrentStableDict(payload),  # type: ignore[arg-type]
            tenant="1001",
            ttl=900,
            namespace=PASSWORD_RESET_NAMESPACE,
        )
        return token

    async def test_success_updates_password_and_revokes_sessions(self) -> None:
        """成功：改密 + 该用户所有会话失效 + `reset=True`。"""
        state = MemoryIdpStateStore()
        user_id = self.user_id()
        token = await self._seed_token(state, {"user_id": user_id, "account": "alice"})
        await self.create_session(session_id=self.track(9401), user_id=user_id)
        service, client, _, _, store = self._service(state=state)

        result = await service.reset_password(token, "NewPassw0rd!", tenant_id="1001", tenant_code="demo")

        record = await SessionRepository(self.session).get_by_session_id(self.track(9401))
        assert result.reset is True
        assert record is not None
        assert record.revoked_at is not None
        assert store.blacklisted
        assert [request.path for request in client.requests] == [_UPDATE]

    async def test_token_is_single_use(self) -> None:
        """令牌只能消费一次（第二次即 20005）。"""
        state = MemoryIdpStateStore()
        token = await self._seed_token(state, {"user_id": self.user_id(), "account": "alice"})
        service, _, _, _, _ = self._service(state=state)

        await service.reset_password(token, "NewPassw0rd!", tenant_id="1001", tenant_code="demo")

        with pytest.raises(PasswordResetTokenError) as exc:
            await service.reset_password(token, "NewPassw0rd!", tenant_id="1001", tenant_code="demo")

        self.assert_error(exc.value, code=20005)

    async def test_missing_token(self) -> None:
        """令牌未命中 → 20005。"""
        service, _, _, _, _ = self._service()

        with pytest.raises(PasswordResetTokenError):
            await service.reset_password("ghost", "NewPassw0rd!", tenant_id="1001", tenant_code="demo")

    async def test_dirty_payload(self) -> None:
        """载荷脏值（用户主键非整数）→ 20005。"""
        state = MemoryIdpStateStore()
        token = await self._seed_token(state, {"user_id": "not-int", "account": "alice"})
        service, _, _, _, _ = self._service(state=state)

        with pytest.raises(PasswordResetTokenError):
            await service.reset_password(token, "NewPassw0rd!", tenant_id="1001", tenant_code="demo")

    async def test_account_gone(self) -> None:
        """平台侧账号已不存在（`updated=False`）→ 20005。"""
        state = MemoryIdpStateStore()
        token = await self._seed_token(state, {"user_id": self.user_id(), "account": "alice"})
        service, _, _, _, _ = self._service(
            state=state, update={"code": 0, "data": {"updated": False, "reason": "not_found"}}
        )

        with pytest.raises(PasswordResetTokenError):
            await service.reset_password(token, "NewPassw0rd!", tenant_id="1001", tenant_code="demo")
