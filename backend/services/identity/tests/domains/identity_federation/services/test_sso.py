"""SSO 登录编排：入口清单 / 授权跳转 / 流程消费 / 回调闭环。

回调是本域最重的一条链，五段各有独立失败语义：`state` 一次性（20052）→ 换码（20053 / 20052）
→ 身份解析（ID Token 验签或 userinfo 回退）→ 映射 / JIT（20054 / 20055 / 20053）→ 概要校验
（20004）与签发。任何一段都不能被上一段的异常口径吞掉。
"""

from __future__ import annotations

from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import SsoSettings
from bms_core.core.exceptions import (
    AccountDisabledError,
    RateLimitError,
    SsoCallbackError,
    SsoIdentityUnmatchedError,
    SsoProviderNotFoundError,
    SsoProviderUnavailableError,
)
from bms_core.idp.registry import IdentityProviderRegistry
from bms_core.idp.state.base import IdpFlowState
from bms_core.lock.null import NullDistributedLock
from bms_core.ratelimit.base import RateLimitDecision
from bms_identity.domains.auth.dto import IssuedSession
from bms_identity.domains.identity_federation.repositories.user_identity import UserIdentityRepository
from bms_identity.domains.identity_federation.services.provider_registry import ProviderRegistry
from bms_identity.domains.identity_federation.services.sso import SsoService
from bms_identity.services.platform_client import PlatformCredentialClient
from tests_support.identity import (
    CAS_TEST_SERVER,
    OIDC_TEST_ISSUER,
    MemoryIdpStateStore,
    RecordingOutbox,
    ScriptedRateLimiter,
    ScriptedServiceClient,
    default_idp_config,
    mock_idp_transport,
    oidc_idp_transport,
    signed_id_token,
)
from tests_support.service_cases import IdentityDualDbCase

# 回调入参由关键字字典展开（`**values`），静态无法逐项核对；`_build_service_url` 为模块私有件。
# pyright: reportPrivateUsage=false
# pyright: reportArgumentType=false
# pyright: reportUnknownMemberType=false

pytestmark = pytest.mark.kiwi_id(3485)

_TENANT = "1001"
_TENANT_CODE = "demo"
_CLIENT_ID = "case-client"
_CALLBACK_BASE = "https://gw.test"
_PROFILE_PATH = "/api/v1/platform/internal/users/profile"
_CREATE_PATH = "/api/v1/platform/internal/users/create"
_LOGIN_STATE_PATH = "/api/v1/platform/internal/credentials/login-state"


class _Issuer:
    """会话签发替身（业务端口协议实现）：记录调用并回固定双 token。"""

    def __init__(self) -> None:
        """初始化。"""
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def issue(
        self,
        *,
        user_id: int,
        tenant_id: str,
        tenant_code: str,
        ip: str | None,
        user_agent: str | None,
        remember_me: bool = True,
    ) -> IssuedSession:
        """记录签发入参并回固定结果。

        Args:
            user_id: 用户主键。
            tenant_id: 租户主键。
            tenant_code: 租户编码。
            ip: 客户端 IP。
            user_agent: 客户端 UA。
            remember_me: 是否记住我。

        Returns:
            IssuedSession: 固定双 token。
        """
        self.calls.add(
            ConcurrentStableDict(
                {
                    "user_id": user_id,
                    "tenant_id": tenant_id,
                    "tenant_code": tenant_code,
                    "ip": ip,
                    "user_agent": user_agent,
                    "remember_me": remember_me,
                }
            )
        )
        return IssuedSession(
            access_token="access-token",
            refresh_token="refresh-token",
            access_expires_in=1800,
            refresh_expires_in=1209600,
            session_id=str(user_id),
        )


class _TextState(MemoryIdpStateStore):
    """流程状态替身：`consume` 回非对象载荷（驱动「状态已损坏」分支）。"""

    plugin_name = "test-text"

    async def consume(self, state: str, *, tenant: str | None = None, namespace: str = "idpstate") -> Any:
        """恒回字符串（非法结构）。

        Args:
            state: 流程状态。
            tenant: 租户。
            namespace: 命名空间。

        Returns:
            Any: 字符串载荷。
        """
        del state, tenant, namespace
        return "broken"


class _Case(IdentityDualDbCase):
    """本文件共用：服务构造、IdP 行与平台替身。"""

    def platform(self, *, found: bool = True, status: str = "enabled", created: bool = True) -> ScriptedServiceClient:
        """造平台客户端替身（概要 / 建号 / 登录态三条路径）。

        Args:
            found: 用户概要是否存在。
            status: 账号状态。
            created: JIT 建号是否成功。

        Returns:
            ScriptedServiceClient: 客户端替身。
        """
        client = ScriptedServiceClient()
        user = {"id": self.user_id(), "username": "sso-user", "name": "SSO 用户", "status": status}
        client.respond(_PROFILE_PATH, body={"code": 0, "data": {"found": found, "user": user if found else None}})
        client.respond(
            _CREATE_PATH,
            body={"code": 0, "data": {"created": created, "user": user if created else None}},
        )
        client.respond(_LOGIN_STATE_PATH, body={"code": 0, "data": {}})
        return client

    def service(
        self,
        *,
        routes: Any = None,
        state: MemoryIdpStateStore | None = None,
        limiter: ScriptedRateLimiter | None = None,
        platform: ScriptedServiceClient | None = None,
        settings: SsoSettings | None = None,
        outbox: RecordingOutbox | None = None,
    ) -> SsoService:
        """构造 SSO 编排服务。

        Args:
            routes: MockTransport 路由表（缺省 OIDC 全链可达）。
            state: 流程状态存储（缺省内存实现）。
            limiter: 限流替身（缺省恒放行）。
            platform: 平台客户端替身（缺省正常应答）。
            settings: SSO 配置（缺省取回调基址、关闭 JIT）。
            outbox: 发件箱替身（缺省记录型）。

        Returns:
            SsoService: 服务实例。
        """
        transport, _recorded = mock_idp_transport(routes) if routes is not None else oidc_idp_transport()
        registry = ProviderRegistry(
            registry=IdentityProviderRegistry(lambda _ref: "case-secret", transport=transport),
            callback_base_url=_CALLBACK_BASE,
        )
        return SsoService(
            state_store=state or MemoryIdpStateStore(),
            rate_limiter=limiter or ScriptedRateLimiter(),
            platform_client=PlatformCredentialClient(platform or self.platform()),
            provider_registry=registry,
            sso_settings=settings or SsoSettings(callback_base_url=_CALLBACK_BASE),
            lock=NullDistributedLock(),
            outbox_store=outbox or RecordingOutbox(),
        )

    async def flow(self, service: SsoService, *, idp_key: str, **overrides: Any) -> tuple[str, IdpFlowState]:
        """走一次授权跳转并消费流程状态（返回状态串与流程记录）。

        Args:
            service: 服务实例。
            idp_key: IdP 标识。
            **overrides: 授权入参覆盖（`tenant_code` / `ip`）。

        Returns:
            tuple[str, IdpFlowState]: （流程状态, 流程记录）。
        """
        values = {
            "tenant_id": _TENANT,
            "tenant_code": _TENANT_CODE,
            "ip": "127.0.0.1",
            "session": self.session,
        }
        values.update(overrides)
        result = await service.authorize_info(idp_key, **values)
        flow = await service.consume_flow(
            result.state, idp_key=idp_key, tenant_code=values["tenant_code"], ip=values["ip"]
        )
        return result.state, flow

    def flow_state(self, *, idp_key: str, tenant_code: str = _TENANT_CODE, nonce: str = "n") -> IdpFlowState:
        """手工造一份流程记录（绕过授权端点的用例用）。

        Args:
            idp_key: IdP 标识。
            tenant_code: 租户编码。
            nonce: OIDC nonce。

        Returns:
            IdpFlowState: 流程记录。
        """
        return IdpFlowState(
            tenant_code=tenant_code,
            tenant_id=_TENANT,
            idp_key=idp_key,
            nonce=nonce,
            code_verifier="verifier",
            redirect_uri=f"{_CALLBACK_BASE}/api/v1/auth/sso/{idp_key}/callback",
            created_at="2026-12-03T00:00:00+00:00",
        )


class TestListProviders(_Case):
    """入口清单。"""

    async def test_only_enabled_and_ordered(self) -> None:
        """只列启用行，按 `sort` 升序映射四字段。"""
        await self.create_identity_provider(suffix="b", sort=20, name="乙")
        await self.create_identity_provider(suffix="a", sort=10, name="甲")
        await self.create_identity_provider(suffix="c", sort=0, status="disabled")
        service = self.service()

        items = await service.list_providers(_TENANT_CODE, self.session)

        mine = [item for item in items if self.ns.owns(item.idp_key)]
        assert [item.idp_key for item in mine] == [self.key("a"), self.key("b")]
        assert mine[0].name == "甲"
        assert mine[0].icon == ""
        assert mine[0].type == "oidc"


class TestAuthorize(_Case):
    """授权跳转。"""

    async def test_oidc_authorize_url(self) -> None:
        """OIDC：回跳授权端点，带 state / nonce / PKCE 与派生回调地址。"""
        await self.create_identity_provider(suffix="idp")
        service = self.service()

        result = await service.authorize_info(
            self.key("idp"), tenant_id=_TENANT, tenant_code=_TENANT_CODE, ip="127.0.0.1", session=self.session
        )

        assert result.authorize_url.startswith(f"{OIDC_TEST_ISSUER}/authorize?")
        assert f"state={result.state}" in result.authorize_url
        assert "code_challenge_method=S256" in result.authorize_url
        assert result.expires_in == 300

    async def test_authorize_returns_url(self) -> None:
        """`authorize` 只是 `authorize_info` 的 URL 投影。"""
        await self.create_identity_provider(suffix="url")
        service = self.service()

        url = await service.authorize(
            self.key("url"), tenant_id=_TENANT, tenant_code=_TENANT_CODE, ip=None, session=self.session
        )

        assert url.startswith(f"{OIDC_TEST_ISSUER}/authorize?")

    async def test_flow_state_saved(self) -> None:
        """流程状态落存储（租户 / IdP / nonce / 回调地址齐全）。"""
        await self.create_identity_provider(suffix="flow")
        state = MemoryIdpStateStore()
        service = self.service(state=state)

        result = await service.authorize_info(
            self.key("flow"), tenant_id=_TENANT, tenant_code=_TENANT_CODE, ip=None, session=self.session
        )
        # 授权跳转发生在租户定位之前，流程状态按**无租户维度**写入（键为 global 段）
        payload = await state.consume(result.state)

        assert payload is not None
        assert payload["tenant_code"] == _TENANT_CODE
        assert payload["idp_key"] == self.key("flow")
        assert payload["nonce"]
        assert payload["code_verifier"]
        assert str(payload["redirect_uri"]).endswith(f"/api/v1/auth/sso/{self.key('flow')}/callback")

    async def test_cas_authorize_url(self) -> None:
        """CAS：登录地址带 `service`（回调地址 + state）。"""
        await self.create_identity_provider(suffix="cas", protocol="cas")
        service = self.service(routes={f"{CAS_TEST_SERVER}/p3/serviceValidate": (200, "<x/>")})

        result = await service.authorize_info(
            self.key("cas"), tenant_id=_TENANT, tenant_code=_TENANT_CODE, ip=None, session=self.session
        )

        assert result.authorize_url.startswith(f"{CAS_TEST_SERVER}/login?")
        assert "service=" in result.authorize_url

    async def test_provider_missing(self) -> None:
        """IdP 不存在 → 20051。"""
        service = self.service()

        with pytest.raises(SsoProviderNotFoundError) as exc:
            await service.authorize_info(
                self.key("absent"), tenant_id=_TENANT, tenant_code=_TENANT_CODE, ip=None, session=self.session
            )

        self.assert_error(exc.value, code=20051)

    async def test_provider_disabled(self) -> None:
        """IdP 已停用 → 20051。"""
        await self.create_identity_provider(suffix="off", status="disabled")
        service = self.service()

        with pytest.raises(SsoProviderNotFoundError):
            await service.authorize_info(
                self.key("off"), tenant_id=_TENANT, tenant_code=_TENANT_CODE, ip=None, session=self.session
            )

    async def test_config_broken(self) -> None:
        """行配置非法 JSON → 20053（实例化失败）。"""
        await self.create_identity_provider(suffix="dirty", config=ConcurrentStableDict({"issuer": "https://idp.test"}))
        service = self.service()

        with pytest.raises(SsoProviderUnavailableError) as exc:
            await service.authorize_info(
                self.key("dirty"), tenant_id=_TENANT, tenant_code=_TENANT_CODE, ip=None, session=self.session
            )

        self.assert_error(exc.value, code=20053)

    async def test_discovery_failure_clears_state(self) -> None:
        """IdP 发现失败 → 20053，且已写入的流程状态被删除（不留在存储里）。"""
        await self.create_identity_provider(suffix="down")
        state = MemoryIdpStateStore()
        service = self.service(state=state, routes={f"{OIDC_TEST_ISSUER}/.well-known/openid-configuration": (503, {})})

        with pytest.raises(SsoProviderUnavailableError) as exc:
            await service.authorize_info(
                self.key("down"), tenant_id=_TENANT, tenant_code=_TENANT_CODE, ip=None, session=self.session
            )

        self.assert_error(exc.value, code=20053)
        assert len(state.saved) == 1
        assert await state.consume(state.saved[0], tenant=_TENANT) is None

    async def test_ip_rate_limited(self) -> None:
        """IP 维度限流命中 → 10005。"""
        await self.create_identity_provider(suffix="rl-ip")
        limiter = ScriptedRateLimiter(
            decisions=lambda key, rule: RateLimitDecision(
                allowed=":ip:" not in key, limit=rule.limit, remaining=0, reset_after=1
            )
        )
        service = self.service(limiter=limiter)

        with pytest.raises(RateLimitError) as exc:
            await service.authorize_info(
                self.key("rl-ip"), tenant_id=_TENANT, tenant_code=_TENANT_CODE, ip="10.0.0.1", session=self.session
            )

        self.assert_error(exc.value, code=10005)

    async def test_provider_rate_limited(self) -> None:
        """IdP 维度限流命中 → 10005（无 IP 时仍校验客户端维度）。"""
        await self.create_identity_provider(suffix="rl-idp")
        limiter = ScriptedRateLimiter(
            decisions=lambda key, rule: RateLimitDecision(
                allowed=":client:" not in key, limit=rule.limit, remaining=0, reset_after=1
            )
        )
        service = self.service(limiter=limiter)

        with pytest.raises(RateLimitError):
            await service.authorize_info(
                self.key("rl-idp"), tenant_id=_TENANT, tenant_code=_TENANT_CODE, ip=None, session=self.session
            )


class TestConsumeFlow(_Case):
    """流程状态一次性消费与交叉校验。"""

    async def test_success(self) -> None:
        """正常消费返回流程记录。"""
        await self.create_identity_provider(suffix="ok")
        service = self.service()

        _state, flow = await self.flow(service, idp_key=self.key("ok"))

        assert flow.tenant_code == _TENANT_CODE
        assert flow.idp_key == self.key("ok")

    async def test_state_missing(self) -> None:
        """状态缺失 / 过期 / 已消费 → 20052。"""
        service = self.service()

        with pytest.raises(SsoCallbackError) as exc:
            await service.consume_flow(self.ns.code("no-state"), idp_key="k", tenant_code=None, ip=None)

        self.assert_error(exc.value, code=20052)

    async def test_idp_mismatch(self) -> None:
        """状态与路径 IdP 不一致 → 20052。"""
        await self.create_identity_provider(suffix="mm")
        service = self.service()
        result = await service.authorize_info(
            self.key("mm"), tenant_id=_TENANT, tenant_code=_TENANT_CODE, ip=None, session=self.session
        )

        with pytest.raises(SsoCallbackError):
            await service.consume_flow(result.state, idp_key=self.key("other"), tenant_code=None, ip=None)

    async def test_tenant_mismatch(self) -> None:
        """请求上下文租户与记录不一致 → 20052。"""
        await self.create_identity_provider(suffix="tm")
        service = self.service()
        result = await service.authorize_info(
            self.key("tm"), tenant_id=_TENANT, tenant_code=_TENANT_CODE, ip=None, session=self.session
        )

        with pytest.raises(SsoCallbackError):
            await service.consume_flow(result.state, idp_key=self.key("tm"), tenant_code="acme", ip=None)

    async def test_payload_not_mapping(self) -> None:
        """存储载荷非对象 → 20052（不按 500 崩）。"""
        service = self.service(state=_TextState())

        with pytest.raises(SsoCallbackError) as exc:
            await service.consume_flow("any", idp_key="k", tenant_code=None, ip=None)

        self.assert_error(exc.value, code=20052)

    async def test_payload_missing_keys(self) -> None:
        """载荷缺字段 → 20052。"""
        state = MemoryIdpStateStore()
        await state.save("broken", ConcurrentStableDict({"tenant_code": _TENANT_CODE}))
        service = self.service(state=state)

        with pytest.raises(SsoCallbackError):
            await service.consume_flow("broken", idp_key="k", tenant_code=None, ip=None)

    async def test_callback_ip_rate_limited(self) -> None:
        """回调 IP 限流命中 → 10005。"""
        limiter = ScriptedRateLimiter(
            decisions=lambda key, rule: RateLimitDecision(allowed=False, limit=rule.limit, remaining=0, reset_after=1)
        )
        service = self.service(limiter=limiter)

        with pytest.raises(RateLimitError):
            await service.consume_flow("any", idp_key="k", tenant_code=None, ip="10.0.0.1")


class TestCallback(_Case):
    """回调闭环（五段失败语义 + 两形态身份解析）。"""

    async def _callback(self, service: SsoService, *, flow: IdpFlowState | None = None, **overrides: Any) -> Any:
        """走一次回调（参数基线可覆盖）。

        Args:
            service: 服务实例。
            flow: 流程记录（缺省按默认 IdP 派生）。
            **overrides: 参数覆盖。

        Returns:
            Any: `SsoLoginResult`。
        """
        issuer = overrides.pop("session_issuer", None) or _Issuer()
        values = {
            "idp_key": self.key("idp"),
            "code": "auth-code",
            "error": None,
            "ip": "127.0.0.1",
            "user_agent": "pytest-agent",
            "session": self.session,
            "platform_session": self.platform_session,
            "session_issuer": issuer,
            "state": "state",
        }
        values.update(overrides)
        resolved = flow or self.flow_state(idp_key=values["idp_key"])
        return await service.callback(resolved, **values)

    async def test_idp_rejected(self) -> None:
        """IdP 回传 error → 20052。"""
        await self.create_identity_provider(suffix="idp")
        service = self.service()

        with pytest.raises(SsoCallbackError) as exc:
            await self._callback(service, error="access_denied")

        self.assert_error(exc.value, code=20052)

    async def test_missing_code(self) -> None:
        """缺授权码 → 20052。"""
        await self.create_identity_provider(suffix="idp")
        service = self.service()

        with pytest.raises(SsoCallbackError):
            await self._callback(service, code=None)

    async def test_provider_missing(self) -> None:
        """回调时 IdP 行已不存在 → 20051。"""
        service = self.service()

        with pytest.raises(SsoProviderNotFoundError):
            await self._callback(service, idp_key=self.key("absent"))

    async def test_provider_disabled(self) -> None:
        """回调时 IdP 已停用 → 20051。"""
        await self.create_identity_provider(suffix="idp", status="disabled")
        service = self.service()

        with pytest.raises(SsoProviderNotFoundError):
            await self._callback(service)

    async def test_config_broken(self) -> None:
        """回调时行配置不可用 → 20053。"""
        await self.create_identity_provider(suffix="idp", config=ConcurrentStableDict({"issuer": "https://idp.test"}))
        service = self.service()

        with pytest.raises(SsoProviderUnavailableError):
            await self._callback(service)

    async def test_token_exchange_unavailable(self) -> None:
        """换码端点不可达 → 20053。"""
        await self.create_identity_provider(suffix="idp")
        routes: Any = {
            f"{OIDC_TEST_ISSUER}/.well-known/openid-configuration": (200, _discovery()),
            f"{OIDC_TEST_ISSUER}/token": (503, {"error": "down"}),
        }
        service = self.service(routes=routes)

        with pytest.raises(SsoProviderUnavailableError) as exc:
            await self._callback(service)

        self.assert_error(exc.value, code=20053)

    async def test_cas_ticket_failure(self) -> None:
        """CAS 票据校验失败（`authenticationFailure`）→ 20052。"""
        await self.create_identity_provider(suffix="cas", protocol="cas")
        xml = (
            '<cas:serviceResponse xmlns:cas="http://www.yale.edu/tp/cas">'
            '<cas:authenticationFailure code="INVALID_TICKET">bad</cas:authenticationFailure>'
            "</cas:serviceResponse>"
        )
        service = self.service(routes={f"{CAS_TEST_SERVER}/p3/serviceValidate": (200, xml)})

        with pytest.raises(SsoCallbackError) as exc:
            await self._callback(service, idp_key=self.key("cas"))

        self.assert_error(exc.value, code=20052)

    async def test_cas_identity_flow(self) -> None:
        """CAS 主体随票据一次取回（无 id_token / userinfo 时序）→ 签发会话。"""
        await self.create_identity_provider(suffix="cas", protocol="cas")
        await self.create_user_identity(suffix="map", idp_suffix="cas", external_id="cas-user")
        xml = (
            '<cas:serviceResponse xmlns:cas="http://www.yale.edu/tp/cas">'
            "<cas:authenticationSuccess><cas:user>cas-user</cas:user></cas:authenticationSuccess>"
            "</cas:serviceResponse>"
        )
        issuer = _Issuer()
        service = self.service(routes={f"{CAS_TEST_SERVER}/p3/serviceValidate": (200, xml)})

        result = await self._callback(
            service,
            idp_key=self.key("cas"),
            flow=self.flow_state(idp_key=self.key("cas")),
            session_issuer=issuer,
        )

        assert result.issued.session_id == str(self.user_id())
        assert len(issuer.calls) == 1

    async def test_userinfo_fallback(self) -> None:
        """换码响应无 `id_token` → 回退 userinfo 取主体。"""
        await self.create_identity_provider(suffix="idp")
        await self.create_user_identity(suffix="map", idp_suffix="idp", external_id="case-external-subject")
        issuer = _Issuer()
        service = self.service()

        result = await self._callback(service, session_issuer=issuer)

        assert result.tenant_code == _TENANT_CODE
        assert len(issuer.calls) == 1

    async def test_userinfo_unavailable(self) -> None:
        """userinfo 不可达 → 20053。"""
        await self.create_identity_provider(suffix="idp")
        routes: Any = {
            f"{OIDC_TEST_ISSUER}/.well-known/openid-configuration": (200, _discovery()),
            f"{OIDC_TEST_ISSUER}/token": (200, {"access_token": "at", "expires_in": 300}),
            f"{OIDC_TEST_ISSUER}/userinfo": (503, None),
        }
        service = self.service(routes=routes)

        with pytest.raises(SsoProviderUnavailableError):
            await self._callback(service)

    async def test_id_token_verified(self) -> None:
        """ID Token 真验签（iss / nonce 校验通过）→ 取声明里的主体。"""
        await self.create_identity_provider(suffix="idp")
        await self.create_user_identity(suffix="map", idp_suffix="idp", external_id="case-ext-user")
        token, jwks = signed_id_token(subject="case-ext-user", nonce="flow-nonce")
        routes: Any = {
            f"{OIDC_TEST_ISSUER}/.well-known/openid-configuration": (200, _discovery()),
            f"{OIDC_TEST_ISSUER}/token": (
                200,
                {"access_token": "at", "id_token": token, "expires_in": 300},
            ),
            f"{OIDC_TEST_ISSUER}/jwks": (200, dict(jwks)),
        }
        issuer = _Issuer()
        service = self.service(routes=routes)

        result = await self._callback(
            service,
            flow=self.flow_state(idp_key=self.key("idp"), nonce="flow-nonce"),
            session_issuer=issuer,
        )

        assert len(issuer.calls) == 1
        assert result.issued.session_id == str(self.user_id())

    async def test_id_token_nonce_mismatch(self) -> None:
        """ID Token nonce 与流程记录不符 → 20052。"""
        await self.create_identity_provider(suffix="idp")
        token, jwks = signed_id_token(nonce="other-nonce")
        routes: Any = {
            f"{OIDC_TEST_ISSUER}/.well-known/openid-configuration": (200, _discovery()),
            f"{OIDC_TEST_ISSUER}/token": (200, {"access_token": "at", "id_token": token, "expires_in": 300}),
            f"{OIDC_TEST_ISSUER}/jwks": (200, dict(jwks)),
        }
        service = self.service(routes=routes)

        with pytest.raises(SsoCallbackError) as exc:
            await self._callback(service, flow=self.flow_state(idp_key=self.key("idp"), nonce="flow-nonce"))

        self.assert_error(exc.value, code=20052)

    async def test_id_token_bad_signature(self) -> None:
        """ID Token 验签失败（JWKS 空键集）→ 20052。"""
        await self.create_identity_provider(suffix="idp")
        token, _jwks = signed_id_token()
        routes: Any = {
            f"{OIDC_TEST_ISSUER}/.well-known/openid-configuration": (200, _discovery()),
            f"{OIDC_TEST_ISSUER}/token": (200, {"access_token": "at", "id_token": token, "expires_in": 300}),
            f"{OIDC_TEST_ISSUER}/jwks": (200, {"keys": ConcurrentStableList()}),
        }
        service = self.service(routes=routes)

        with pytest.raises(SsoCallbackError):
            await self._callback(service)

    async def test_jwks_unavailable(self) -> None:
        """JWKS 不可达 → 20053。"""
        await self.create_identity_provider(suffix="idp")
        token, _jwks = signed_id_token()
        routes: Any = {
            f"{OIDC_TEST_ISSUER}/.well-known/openid-configuration": (200, _discovery()),
            f"{OIDC_TEST_ISSUER}/token": (200, {"access_token": "at", "id_token": token, "expires_in": 300}),
            f"{OIDC_TEST_ISSUER}/jwks": (503, None),
        }
        service = self.service(routes=routes)

        with pytest.raises(SsoProviderUnavailableError):
            await self._callback(service)

    async def test_mapping_hit_issues_session(self) -> None:
        """映射命中 → 取概要 → 签发会话 → 写回登录态成功。"""
        await self.create_identity_provider(suffix="idp")
        await self.create_user_identity(suffix="map", idp_suffix="idp", external_id="case-external-subject")
        platform = self.platform()
        issuer = _Issuer()
        service = self.service(platform=platform)

        result = await self._callback(service, session_issuer=issuer)

        assert result.tenant_code == _TENANT_CODE
        assert result.issued.access_token == "access-token"
        assert [call["user_id"] for call in issuer.calls] == [self.user_id()]
        assert [call["tenant_id"] for call in issuer.calls] == [_TENANT]
        assert [call["tenant_code"] for call in issuer.calls] == [_TENANT_CODE]
        login_state = [request for request in platform.requests if request.path == _LOGIN_STATE_PATH]
        assert len(login_state) == 1
        payload = login_state[0].json_body
        assert payload is not None
        assert payload["success"] is True

    async def test_unmatched_without_jit(self) -> None:
        """映射未命中且 JIT 关闭 → 20054。"""
        await self.create_identity_provider(suffix="idp")
        service = self.service()

        with pytest.raises(SsoIdentityUnmatchedError) as exc:
            await self._callback(service)

        self.assert_error(exc.value, code=20054)

    async def test_jit_provision_creates_user(self) -> None:
        """JIT 启用：建号 + 写映射（平台会话）→ 签发会话并发出首登事件。"""
        await self.create_identity_provider(suffix="idp", config=default_idp_config("oidc", jit_enabled=True))
        outbox = RecordingOutbox()
        issuer = _Issuer()
        service = self.service(outbox=outbox)

        result = await self._callback(service, session_issuer=issuer)

        assert result.issued.session_id == str(self.user_id())
        assert [event.event_type for event in outbox.events] == ["identity.user.jit_created"]
        mapping = await UserIdentityRepository(self.platform_session).get_by_key_external(
            f"{_TENANT}:{self.key('idp')}", "case-external-subject"
        )
        assert mapping is not None

    async def test_profile_missing(self) -> None:
        """映射命中但平台概要不存在 → 20054。"""
        await self.create_identity_provider(suffix="idp")
        await self.create_user_identity(suffix="map", idp_suffix="idp", external_id="case-external-subject")
        service = self.service(platform=self.platform(found=False))

        with pytest.raises(SsoIdentityUnmatchedError):
            await self._callback(service)

    async def test_account_disabled(self) -> None:
        """本地账号停用 → 20004。"""
        await self.create_identity_provider(suffix="idp")
        await self.create_user_identity(suffix="map", idp_suffix="idp", external_id="case-external-subject")
        service = self.service(platform=self.platform(status="disabled"))

        with pytest.raises(AccountDisabledError) as exc:
            await self._callback(service)

        self.assert_error(exc.value, code=20004)


def _discovery() -> ConcurrentStableDict[str, object]:
    """OIDC Discovery 文档（与 `oidc_idp_transport` 同源，供自定义路由表复用）。

    Returns:
        dict[str, object]: Discovery 文档。
    """
    return ConcurrentStableDict(
        {
            "issuer": OIDC_TEST_ISSUER,
            "authorization_endpoint": f"{OIDC_TEST_ISSUER}/authorize",
            "token_endpoint": f"{OIDC_TEST_ISSUER}/token",
            "userinfo_endpoint": f"{OIDC_TEST_ISSUER}/userinfo",
            "jwks_uri": f"{OIDC_TEST_ISSUER}/jwks",
        }
    )


class TestCoverageExtra(_Case):
    """映射租户不一致 / 企微专用失败 / 换码与验签的配置类失败 / 空回调地址。"""

    async def _callback(self, service: SsoService, *, flow: IdpFlowState | None = None, **overrides: Any) -> Any:
        """走一次回调（参数基线可覆盖）。

        Args:
            service: 服务实例。
            flow: 流程记录（缺省按默认 IdP 派生）。
            **overrides: 参数覆盖。

        Returns:
            Any: `SsoLoginResult`。
        """
        issuer = _Issuer()
        values = {
            "idp_key": self.key("idp"),
            "code": "auth-code",
            "error": None,
            "ip": "127.0.0.1",
            "user_agent": "pytest-agent",
            "session": self.session,
            "platform_session": self.platform_session,
            "session_issuer": issuer,
            "state": "state",
        }
        values.update(overrides)
        resolved = flow or self.flow_state(idp_key=values["idp_key"])
        return await service.callback(resolved, **values)

    async def test_mapping_tenant_mismatch(self) -> None:
        """映射行存在但租户主键与流程不符 → 20054（不跨租户复用身份）。

        映射键由流程租户派生、行内租户列却指向别家：这是「同一外部身份被挪租户」的脏数据形态，
        用例直接改列（键不能改，否则命中不到该行）。
        """
        await self.create_identity_provider(suffix="idp")
        mapping = await self.create_user_identity(suffix="idp", external_id="case-external-subject")
        mapping.tenant_id = 2002
        await self.session.commit()
        service = self.service()

        with pytest.raises(SsoIdentityUnmatchedError) as exc:
            await self._callback(service)

        self.assert_error(exc.value, code=20054)

    async def test_wecom_special_error_passthrough(self) -> None:
        """企微专用失败（凭据无效）不被包成 20053（`EnterpriseIdpError` 原样透传）。"""
        await self.create_identity_provider(suffix="wecom", protocol="wecom")

        from tests_support.identity import WECOM_TEST_BASE

        service = self.service(routes={f"{WECOM_TEST_BASE}/cgi-bin/gettoken": (200, {"errcode": 40001})})

        with pytest.raises(Exception) as exc:
            await self._callback(service, idp_key=self.key("wecom"), flow=self.flow_state(idp_key=self.key("wecom")))

        assert getattr(exc.value, "code", None) in {20057, 20058, 20059, 20060, 20061, 20062}

    async def test_token_endpoint_contract_broken(self) -> None:
        """换码响应非对象（契约非法）→ 20053。"""
        await self.create_identity_provider(suffix="idp")
        routes: Any = {
            f"{OIDC_TEST_ISSUER}/.well-known/openid-configuration": (
                200,
                {
                    "issuer": OIDC_TEST_ISSUER,
                    "authorization_endpoint": f"{OIDC_TEST_ISSUER}/authorize",
                    "token_endpoint": f"{OIDC_TEST_ISSUER}/token",
                    "userinfo_endpoint": f"{OIDC_TEST_ISSUER}/userinfo",
                    "jwks_uri": f"{OIDC_TEST_ISSUER}/jwks",
                },
            ),
            f"{OIDC_TEST_ISSUER}/token": (200, ["not-an-object"]),
        }
        service = self.service(routes=routes)

        with pytest.raises(SsoProviderUnavailableError) as exc:
            await self._callback(service)

        self.assert_error(exc.value, code=20053)

    async def test_jwks_uri_missing_is_config_error(self) -> None:
        """Discovery 缺 `jwks_uri` → 20053（配置类失败，不按验签失败）。"""
        await self.create_identity_provider(suffix="idp")
        token, _jwks = signed_id_token()
        routes: Any = {
            f"{OIDC_TEST_ISSUER}/.well-known/openid-configuration": (
                200,
                {
                    "issuer": OIDC_TEST_ISSUER,
                    "authorization_endpoint": f"{OIDC_TEST_ISSUER}/authorize",
                    "token_endpoint": f"{OIDC_TEST_ISSUER}/token",
                },
            ),
            f"{OIDC_TEST_ISSUER}/token": (200, {"access_token": "at", "id_token": token, "expires_in": 300}),
        }
        service = self.service(routes=routes)

        with pytest.raises(SsoProviderUnavailableError) as exc:
            await self._callback(service)

        self.assert_error(exc.value, code=20053)

    async def test_empty_redirect_service_url(self) -> None:
        """无回调地址时 CAS `service` 为空串（不拼出 `?state=`）。"""
        from bms_identity.domains.identity_federation.services.sso import _build_service_url

        assert _build_service_url("", "state") == ""
