"""开放接口客户端凭证换令牌端点测试（阶段十 02_02；Kiwi 3620）。

覆盖：
- 系统档 HTTP（真实 identity 服务）：`POST /api/open/token` 成功（标准 OAuth2 顶层 JSON / `no-store` /
  `expires_in` / `scope`）、表单与 Basic（Basic 优先）、租户参数与租户头、错误码全分支
  （81101 / 81102 / 81106 / 81107 / 81111 / 81112 与平台统一错误体）、IP 白名单（非可信边缘忽略转发头）；
- 局部服务层 `OpenTokenService`：限流键 / 授权类型 / 凭证 / 状态 / IP 白名单（IPv4、IPv6、IPv4-mapped、
  脏条目）/ scope 子集与未登记 / 版本读取与 Redis 不可用；
- 直调端点：审计记录（成功 / 业务失败 / 未知异常 / 记录器异常不影响响应）、`NullOAuthServer` 占位切换、
  租户解析分支、参数形态；
- `resolve_open_client_ip` / 客户端凭证解析辅助分支；配置与契约快照断言。
"""

from __future__ import annotations

import json
from base64 import b64encode
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode

import pytest
from starlette.requests import Request

from bms_core.audit.open_call import OpenCallAuditRecord, OpenCallAuditRecorder
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import TenantSettings, get_settings
from bms_core.core.exceptions import (
    OpenClientCredentialInvalidError,
    OpenClientDisabledError,
    OpenGrantTypeUnsupportedError,
    OpenIpNotAllowedError,
    OpenRateLimitedError,
    OpenScopeNotGrantedError,
    OpenTokenRequestInvalidError,
    RedisUnavailableError,
)
from bms_core.db.tenant import TenantContext
from bms_core.edge.headers import DEFAULT_EDGE_EXEMPT_PATHS
from bms_core.oauth.base import BaseOAuthServer, ClientCredentials, OAuthToken
from bms_core.oauth.keys import TokenKey
from bms_core.oauth.null import NULL_ACCESS_TOKEN, NullOAuthServer
from bms_core.oauth.open_jwt import JwtOAuthServer
from bms_core.oauth.revocation import bump_client_token_version
from bms_core.ratelimit.base import RateLimitDecision, RateLimitRule
from bms_core.security.pbkdf2 import PBKDF2_MIN_ITERATIONS, Pbkdf2PasswordHasher
from bms_identity.domains.identity_federation.api import open_token as open_token_api
from bms_identity.domains.identity_federation.services.open_token import OpenTokenIssued, OpenTokenService
from tests_support.identity import (
    TEST_PASSWORD,
    ScriptedRateLimiter,
    app_scope,
    build_request,
    create_client_row,
    password_hash,
)
from tests_support.jwt_keys import pem_pair
from tests_support.redis import install_fake_redis_client
from tests_support.service_cases import IdentityDbCase, IdentitySessionCase, ServiceUnitCase
from tests_support.tenant_source import FakeTenantSource

pytestmark = pytest.mark.kiwi_id(3620)

_BACKEND_ROOT = Path(__file__).resolve().parents[6]
_IDENTITY_CONTRACT = _BACKEND_ROOT.parent / "deploy" / "contracts" / "identity.json"
_OPEN_CONTRACT = _BACKEND_ROOT.parent / "deploy" / "contracts" / "open.json"
_TOKEN_PATH = "/api/open/token"
_TENANT_CODE = "demo"
_TENANT_ID = "1001"
_GRANT = "client_credentials"
_RULE = RateLimitRule(limit=600, window=60)
_DEMO_CTX = TenantContext(
    code=_TENANT_CODE,
    db_key="tenant_demo",
    name="演示租户",
    domain="demo.bms.example.com",
    tenant_id=int(_TENANT_ID),
)


def _key() -> TokenKey:
    """构造测试用 `usr-*` 密钥。"""
    private_pem, public_pem = pem_pair("RS256")
    return TokenKey(kid="usr-test", algorithm="RS256", public_key=public_pem, private_key=private_pem)


def _oauth_server() -> JwtOAuthServer:
    """构造真实开放令牌 provider（测试密钥、单进程共享假 Redis）。"""
    return JwtOAuthServer(issuer="bms", keys=[_key()], active_kid="usr-test")


class RecordingOpenCallAudit(OpenCallAuditRecorder):
    """记录型开放调用审计记录器替身（可注入记录失败）。"""

    def __init__(self, *, fail: bool = False) -> None:
        self.records: Any = []
        self._fail = fail

    async def record(self, record: OpenCallAuditRecord) -> None:
        """记录审计条目；`fail=True` 时抛错。"""
        if self._fail:
            raise RuntimeError("audit down")
        self.records.append(record)


class _RaisingServer(BaseOAuthServer):
    """`issue_token` 抛未知异常的 provider 替身（覆盖端点异常出口）。"""

    auto_register = False

    async def issue_token(self, credentials: ClientCredentials) -> OAuthToken:
        """抛未知异常。"""
        del credentials
        raise RuntimeError("issue exploded")

    async def revoke(self, token: str) -> None:
        """未使用。"""
        del token


def _form_body(**fields: str) -> bytes:
    """编码表单请求体（保持插入序）。"""
    return urlencode(dict(fields)).encode()


def _make_request(
    app: Any,
    *,
    body: bytes,
    headers: Any = None,
    query: str = "",
    client: Any = ("127.0.0.1", 50000),
) -> Request:
    """构造直调端点的最小 `Request`（支持查询串与来源连接地址覆盖）。"""
    request = build_request(app, path=_TOKEN_PATH, method="POST", body=body, headers=headers)
    if query:
        request.scope["query_string"] = query.encode()
    request.scope["client"] = client
    return request


class TestTokenEndpointHttp(IdentitySessionCase):
    """系统档真实 HTTP：`POST /api/open/token` 全链路。"""

    async def make_client(
        self,
        *,
        suffix: str = "tok",
        public: bool = False,
        status: str = "enabled",
        grant_types: Any = (_GRANT,),
        scopes: Any = ("open:read", "open:write"),
        ip_whitelist: Any = (),
    ) -> Any:
        """造一个 `sys_client` 行并提交到共享测试租户库。"""
        return await create_client_row(
            self.session,
            client_id=self.key(suffix),
            secret_hash=None if public else password_hash(),
            redirect_uris=(),
            grant_types=grant_types,
            scopes=scopes,
            ip_whitelist=ip_whitelist,
            status=status,
        )

    async def grant(self, client_id: str, **extra: Any) -> Any:
        """以默认表单（正确密钥）请求换令牌。"""
        data: Any = {"grant_type": _GRANT, "client_id": client_id, "client_secret": TEST_PASSWORD}
        data.update(extra)
        return await self.http.post(_TOKEN_PATH, data=data)

    async def test_success_returns_standard_oauth2_json(self) -> None:
        """成功：标准 OAuth2 顶层 JSON（无统一响应壳）+ `no-store` + 真实 JWT（非占位）。"""
        row = await self.make_client(suffix="ok")

        response = await self.grant(row.client_id)

        self.assert_no_error(response)
        body = response.json()
        assert set(body) == {"access_token", "token_type", "expires_in", "scope"}
        assert body["token_type"] == "Bearer"
        assert body["scope"] == "open:read open:write"
        assert isinstance(body["expires_in"], int) and 60 <= body["expires_in"] <= 86400
        assert body["access_token"] != NULL_ACCESS_TOKEN
        assert body["access_token"].count(".") == 2
        assert "no-store" in response.headers.get("cache-control", "")

    async def test_basic_auth_priority_and_scope_subset(self) -> None:
        """Basic 认证优先于表单密钥；请求 scope 子集按子集签发。"""
        row = await self.make_client(suffix="basic")

        response = await self.http.post(
            _TOKEN_PATH,
            auth=(row.client_id, TEST_PASSWORD),
            data={"grant_type": _GRANT, "client_secret": "wrong-form-secret", "scope": "open:read"},
        )

        self.assert_no_error(response)
        assert response.json()["scope"] == "open:read"

    async def test_missing_params_and_scope_forms_81112(self) -> None:
        """缺租户 / 未知租户 / 缺凭证字段 / scope 多值 / 超长 / 非字符串 → 81112 / 400。"""
        row = await self.make_client(suffix="params")

        missing_client = await self.http.post(_TOKEN_PATH, data={"grant_type": _GRANT, "client_secret": TEST_PASSWORD})
        self.assert_error(missing_client, code=81112, status=400)
        assert missing_client.json()["data"] is None

        missing_secret = await self.http.post(_TOKEN_PATH, data={"grant_type": _GRANT, "client_id": row.client_id})
        self.assert_error(missing_secret, code=81112, status=400)

        multi_scope = await self.http.post(
            _TOKEN_PATH,
            data={
                "grant_type": _GRANT,
                "client_id": row.client_id,
                "client_secret": TEST_PASSWORD,
                "scope": ["open:read", "open:write"],
            },
        )
        self.assert_error(multi_scope, code=81112, status=400)

        long_scope = await self.grant(row.client_id, scope="x" * 513)
        self.assert_error(long_scope, code=81112, status=400)

        no_tenant = await self.http.post(
            _TOKEN_PATH,
            headers={"X-Tenant-ID": ""},
            data={"grant_type": _GRANT, "client_id": row.client_id, "client_secret": TEST_PASSWORD},
        )
        self.assert_error(no_tenant, code=81112, status=400)

        unknown_tenant = await self.http.post(
            _TOKEN_PATH,
            params={"tenant": "ghost-tenant"},
            data={"grant_type": _GRANT, "client_id": row.client_id, "client_secret": TEST_PASSWORD},
        )
        self.assert_error(unknown_tenant, code=81112, status=400)

        multipart = await self.http.post(
            _TOKEN_PATH,
            data={"grant_type": _GRANT, "client_id": row.client_id, "client_secret": TEST_PASSWORD},
            files={"scope": ("x.txt", b"x")},
        )
        self.assert_error(multipart, code=81112, status=400)

    async def test_grant_type_errors_81111(self) -> None:
        """`grant_type` 缺失 / 非 `client_credentials` / 客户端未授予授权类型 → 81111 / 400。"""
        row = await self.make_client(suffix="grant")

        missing_grant = await self.http.post(
            _TOKEN_PATH, data={"client_id": row.client_id, "client_secret": TEST_PASSWORD}
        )
        self.assert_error(missing_grant, code=81111, status=400)

        other_grant = await self.grant(row.client_id, grant_type="authorization_code")
        self.assert_error(other_grant, code=81111, status=400)

        oidc_only = await self.make_client(
            suffix="oidc",
            grant_types=("authorization_code",),
            scopes=("openid",),
        )
        unauthorized_type = await self.grant(oidc_only.client_id)
        self.assert_error(unauthorized_type, code=81111, status=400)

    async def test_credential_and_status_errors(self) -> None:
        """未知 / 密钥错误 / 公共客户端 81101；停用（凭证正确）81102；停用 + 错密钥仍 81101。"""
        row = await self.make_client(suffix="cred")
        public = await self.make_client(suffix="pub", public=True)
        disabled = await self.make_client(suffix="off", status="disabled")

        unknown = await self.grant(self.key("ghost"))
        self.assert_error(unknown, code=81101, status=401)

        wrong_secret = await self.grant(row.client_id, client_secret="wrong-secret")
        self.assert_error(wrong_secret, code=81101, status=401)

        public_client = await self.grant(public.client_id)
        self.assert_error(public_client, code=81101, status=401)

        disabled_client = await self.grant(disabled.client_id)
        self.assert_error(disabled_client, code=81102, status=403)

        disabled_wrong_secret = await self.grant(disabled.client_id, client_secret="wrong-secret")
        self.assert_error(disabled_wrong_secret, code=81101, status=401)

    async def test_ip_whitelist_and_scope_errors(self) -> None:
        """白名单外 81107（非可信边缘忽略伪造转发头）；scope 越界 / 未登记 81106。"""
        blocked = await self.make_client(suffix="ip", ip_whitelist=("10.0.0.0/8",))
        spoofed = await self.http.post(
            _TOKEN_PATH,
            headers={"X-Real-IP": "10.1.2.3", "X-Forwarded-For": "10.1.2.3"},
            data={"grant_type": _GRANT, "client_id": blocked.client_id, "client_secret": TEST_PASSWORD},
        )
        self.assert_error(spoofed, code=81107, status=403)

        allowed = await self.make_client(suffix="ipok", ip_whitelist=("127.0.0.0/8",))
        self.assert_no_error(await self.grant(allowed.client_id))

        read_only = await self.make_client(suffix="scope", scopes=("open:read",))
        out_of_scope = await self.grant(read_only.client_id, scope="open:write")
        self.assert_error(out_of_scope, code=81106, status=403)

        unregistered = await self.grant(read_only.client_id, scope="bogus:read")
        self.assert_error(unregistered, code=81106, status=403)

    async def test_tenant_param_query_and_form(self) -> None:
        """无租户上下文时 `tenant` 查询参数 / 表单回落均解析租户成功。"""
        row = await self.make_client(suffix="tenant")

        by_query = await self.http.post(
            _TOKEN_PATH,
            headers={"X-Tenant-ID": ""},
            params={"tenant": _TENANT_CODE},
            data={"grant_type": _GRANT, "client_id": row.client_id, "client_secret": TEST_PASSWORD},
        )
        self.assert_no_error(by_query)

        by_form = await self.http.post(
            _TOKEN_PATH,
            headers={"X-Tenant-ID": ""},
            data={
                "grant_type": _GRANT,
                "client_id": row.client_id,
                "client_secret": TEST_PASSWORD,
                "tenant": _TENANT_CODE,
            },
        )
        self.assert_no_error(by_form)


class _ServiceCase(IdentityDbCase):
    """局部服务层 / 直调端点用例：共享测试库 + 进程内假 Redis。"""

    service_key = "identity"

    async def setup_layer(self) -> None:
        """装入共享测试库并安装进程内假 Redis。"""
        await super().setup_layer()
        self._stack.enter_context(install_fake_redis_client())

    def hasher(self) -> Pbkdf2PasswordHasher:
        """口令哈希（迭代取下限）。"""
        return Pbkdf2PasswordHasher(iterations=PBKDF2_MIN_ITERATIONS)

    async def make_row(
        self,
        *,
        suffix: str,
        public: bool = False,
        status: str = "enabled",
        grant_types: Any = (_GRANT,),
        scopes: Any = ("open:read", "open:write"),
        ip_whitelist: Any = (),
    ) -> Any:
        """按命名空间造一个 `sys_client` 行并提交。"""
        return await create_client_row(
            self.session,
            client_id=self.key(suffix),
            secret_hash=None if public else password_hash(),
            redirect_uris=(),
            grant_types=grant_types,
            scopes=scopes,
            ip_whitelist=ip_whitelist,
            status=status,
        )

    def service(
        self,
        *,
        limiter: ScriptedRateLimiter | None = None,
        oauth_server: BaseOAuthServer | None = None,
    ) -> OpenTokenService:
        """构造换令牌编排服务。"""
        return OpenTokenService(
            session=self.session,
            password_hasher=self.hasher(),
            oauth_server=oauth_server or _oauth_server(),
            rate_limiter=limiter or ScriptedRateLimiter(),
        )

    async def issue(
        self,
        client_id: str,
        *,
        client_secret: str = TEST_PASSWORD,
        grant_type: str = _GRANT,
        scopes: Any = None,
        client_ip: str = "127.0.0.1",
        ttl_seconds: int = 120,
        limiter: ScriptedRateLimiter | None = None,
        oauth_server: BaseOAuthServer | None = None,
    ) -> Any:
        """调用服务层签发。"""
        return await self.service(limiter=limiter, oauth_server=oauth_server).issue(
            tenant_id=_TENANT_ID,
            client_id=client_id,
            client_secret=client_secret,
            grant_type=grant_type,
            scopes=ConcurrentStableList(scopes or ()),
            client_ip=client_ip,
            ttl_seconds=ttl_seconds,
            rule=_RULE,
        )


class TestOpenTokenService(_ServiceCase):
    """服务层编排：限流 / 校验顺序 / IP 白名单 / scope / 版本。"""

    async def test_issued_defaults_hide_token_in_repr(self) -> None:
        """`OpenTokenIssued` 缺省 Bearer / 0 / 空 scope（默认工厂覆盖）；repr 遮蔽令牌。"""
        issued = OpenTokenIssued(access_token="secret-token-value")

        assert (issued.token_type, issued.expires_in, list(issued.scopes)) == ("Bearer", 0, [])
        assert "secret-token-value" not in repr(issued)

    async def test_success_embeds_claims_and_rate_limit_key(self) -> None:
        """签发成功：生效 scope 全量、版本内嵌、`OpenTokenIssued` repr 遮蔽令牌、限流键按 client。"""
        row = await self.make_row(suffix="svc")
        await bump_client_token_version(tenant_id=_TENANT_ID, client_id=row.client_id, ttl_seconds=3600)
        limiter = ScriptedRateLimiter()
        server = _oauth_server()

        issued = await self.issue(row.client_id, limiter=limiter, oauth_server=server)

        assert (issued.token_type, issued.expires_in) == ("Bearer", 120)
        assert list(issued.scopes) == ["open:read", "open:write"]
        assert issued.access_token not in repr(issued)
        claims = server.verify(issued.access_token)
        assert (claims.client_id, claims.tenant_id, claims.token_version) == (row.client_id, _TENANT_ID, 1)
        assert list(claims.scopes) == ["open:read", "open:write"]
        assert list(limiter.checked) == [f"bms:{_TENANT_ID}:rate:client:{row.client_id}:token"]

    async def test_requested_scope_subset_and_validation(self) -> None:
        """请求 scope 子集 / 空白重复归一化；未授予 / 已授予但未登记均 81106。"""
        row = await self.make_row(suffix="scope")

        subset = await self.issue(row.client_id, scopes=[" open:read ", "open:read"])
        assert list(subset.scopes) == ["open:read"]

        only_read = await self.make_row(suffix="r", scopes=("open:read",))
        with pytest.raises(OpenScopeNotGrantedError) as exc:
            await self.issue(only_read.client_id, scopes=["open:write"])
        assert (exc.value.code, exc.value.http_status) == (81106, 403)

        dirty = await self.make_row(suffix="dirty", scopes=("open:read", "unknown:read"))
        with pytest.raises(OpenScopeNotGrantedError) as exc:
            await self.issue(dirty.client_id, scopes=["unknown:read"])
        assert exc.value.code == 81106

        empty_requested = await self.issue(only_read.client_id, scopes=["   "])
        assert list(empty_requested.scopes) == ["open:read"]

    async def test_grant_type_and_rate_limit(self) -> None:
        """服务层 `grant_type` 防御 81111；限流命中 81109。"""
        row = await self.make_row(suffix="lim")

        with pytest.raises(OpenGrantTypeUnsupportedError) as exc:
            await self.issue(row.client_id, grant_type="authorization_code")
        assert (exc.value.code, exc.value.http_status) == (81111, 400)

        blocked = ScriptedRateLimiter(
            decisions=lambda key, rule: RateLimitDecision(allowed=False, limit=rule.limit, remaining=0, reset_after=9)
        )
        with pytest.raises(OpenRateLimitedError) as exc:
            await self.issue(row.client_id, limiter=blocked)
        assert (exc.value.code, exc.value.http_status) == (81109, 429)
        assert len(blocked.checked) == 1

    async def test_credential_status_and_dirty_grant_types(self) -> None:
        """不存在 / 公共客户端 / 空密钥 / 错误密钥 81101；停用 81102；脏 grant_types 81111。"""
        row = await self.make_row(suffix="cred")

        with pytest.raises(OpenClientCredentialInvalidError):
            await self.issue(self.key("ghost"))
        public = await self.make_row(suffix="pub", public=True)
        with pytest.raises(OpenClientCredentialInvalidError):
            await self.issue(public.client_id)
        with pytest.raises(OpenClientCredentialInvalidError):
            await self.issue(row.client_id, client_secret="")
        with pytest.raises(OpenClientCredentialInvalidError):
            await self.issue(row.client_id, client_secret="wrong")

        disabled = await self.make_row(suffix="off", status="disabled")
        with pytest.raises(OpenClientDisabledError) as exc:
            await self.issue(disabled.client_id)
        assert (exc.value.code, exc.value.http_status) == (81102, 403)

        bad_json = await self.make_row(suffix="badjson")
        bad_json.grant_types = "not-json"
        await self.session.commit()
        with pytest.raises(OpenGrantTypeUnsupportedError):
            await self.issue(bad_json.client_id)

        non_list = await self.make_row(suffix="nonlist")
        non_list.grant_types = json.dumps("client_credentials")
        await self.session.commit()
        with pytest.raises(OpenGrantTypeUnsupportedError):
            await self.issue(non_list.client_id)

    async def test_ip_whitelist_branches(self) -> None:
        """白名单：空放行 / IPv4 与 CIDR / IPv6 / IPv4-mapped / 脏条目跳过 / 非法来源拒绝 81107。"""
        open_row = await self.make_row(suffix="ipopen")
        assert await self.issue(open_row.client_id, client_ip="")

        row = await self.make_row(suffix="ip", ip_whitelist=("10.0.0.0/8", "2001:db8::/32"))
        assert await self.issue(row.client_id, client_ip="10.1.2.3")
        assert await self.issue(row.client_id, client_ip="2001:db8::1")
        assert await self.issue(row.client_id, client_ip="::ffff:10.1.2.3")

        for client_ip in ("192.168.1.1", "", "not-an-ip"):
            with pytest.raises(OpenIpNotAllowedError) as exc:
                await self.issue(row.client_id, client_ip=client_ip)
            assert (exc.value.code, exc.value.http_status) == (81107, 403)

        dirty = await self.make_row(suffix="ipdirty", ip_whitelist=("bad-entry", "10.0.0.0/8"))
        assert await self.issue(dirty.client_id, client_ip="10.1.2.3")
        with pytest.raises(OpenIpNotAllowedError):
            await self.issue(dirty.client_id, client_ip="2001:db8::1")

    async def test_version_read_redis_unavailable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Redis 不可用读取版本 → 10012 / 503 fail-closed。"""
        row = await self.make_row(suffix="redis")

        def _raise() -> Any:
            raise RedisUnavailableError("down")

        from bms_core.oauth import revocation as revocation_module

        monkeypatch.setattr(revocation_module, "shared_async_client", _raise)
        with pytest.raises(RedisUnavailableError) as exc:
            await self.issue(row.client_id)
        assert (exc.value.code, exc.value.http_status) == (10012, 503)


class TestEndpointDirect(_ServiceCase):
    """直调端点：审计记录 / 占位切换 / 租户与参数解析分支。"""

    def endpoint_request(self, body: bytes, *, headers: Any = None, query: str = "", client: Any = None) -> Request:
        """构造指向局部应用壳的端点请求。"""
        effective_client = ("127.0.0.1", 50000) if client is None else client
        app = self.app
        return _make_request(app, body=body, headers=headers, query=query, client=effective_client)

    async def call_endpoint(
        self,
        request: Request,
        *,
        tenant_ctx: TenantContext | None = _DEMO_CTX,
        auditor: OpenCallAuditRecorder | None = None,
        oauth_server: BaseOAuthServer | None = None,
        limiter: ScriptedRateLimiter | None = None,
    ) -> Any:
        """在局部应用上下文内直调端点（显式注入依赖）。"""
        with app_scope(self.app):
            return await open_token_api.issue_token(
                request=request,
                tenant_ctx=tenant_ctx,
                tenant_source=FakeTenantSource(),
                hasher=self.hasher(),
                rate_limiter=limiter or ScriptedRateLimiter(),
                oauth_server=oauth_server or _oauth_server(),
                config_source=None,
                auditor=auditor or RecordingOpenCallAudit(),
            )

    async def test_audit_success_and_business_failure(self) -> None:
        """成功 / 业务失败各产出一条审计记录（字段齐全、不含密钥与令牌明文）。"""
        row = await self.make_row(suffix="aud")
        ok_audit = RecordingOpenCallAudit()
        request = self.endpoint_request(
            _form_body(grant_type=_GRANT, client_id=row.client_id, client_secret=TEST_PASSWORD)
        )

        before = datetime.now(UTC).replace(tzinfo=None)
        response = await self.call_endpoint(request, auditor=ok_audit)
        after = datetime.now(UTC).replace(tzinfo=None)

        assert response.status_code == 200
        assert len(ok_audit.records) == 1
        record = ok_audit.records[0]
        assert isinstance(record, OpenCallAuditRecord)
        assert (record.method, record.path, record.status) == ("POST", _TOKEN_PATH, 200)
        assert (record.tenant_id, record.client_id, record.ip) == (_TENANT_ID, row.client_id, "127.0.0.1")
        assert (record.error_code, record.error_msg) == ("", "")
        assert record.event_id and record.cost_time >= 0
        assert before <= record.occurred_at <= after
        assert TEST_PASSWORD not in record.error_msg
        assert response.body is not None and TEST_PASSWORD.encode() not in response.body

        bad_audit = RecordingOpenCallAudit()
        bad_request = self.endpoint_request(
            _form_body(grant_type="authorization_code", client_id=row.client_id, client_secret=TEST_PASSWORD)
        )
        with pytest.raises(OpenGrantTypeUnsupportedError):
            await self.call_endpoint(bad_request, auditor=bad_audit)
        assert len(bad_audit.records) == 1
        failure = bad_audit.records[0]
        assert (failure.status, failure.error_code) == (400, "81111")
        assert failure.error_msg

        param_audit = RecordingOpenCallAudit()
        param_request = self.endpoint_request(_form_body(grant_type=_GRANT))
        with pytest.raises(OpenTokenRequestInvalidError):
            await self.call_endpoint(param_request, auditor=param_audit)
        assert (param_audit.records[0].status, param_audit.records[0].error_code) == (400, "81112")

    async def test_audit_unexpected_error_and_recorder_failure(self) -> None:
        """未知异常记录 500 并重抛；审计记录器失败不影响令牌响应。"""
        row = await self.make_row(suffix="err")
        unknown_audit = RecordingOpenCallAudit()
        request = self.endpoint_request(
            _form_body(grant_type=_GRANT, client_id=row.client_id, client_secret=TEST_PASSWORD)
        )

        with pytest.raises(RuntimeError):
            await self.call_endpoint(request, auditor=unknown_audit, oauth_server=_RaisingServer())
        record = unknown_audit.records[0]
        assert (record.status, record.error_code, record.error_msg) == (500, "", "服务异常")

        failing_audit = RecordingOpenCallAudit(fail=True)
        ok_request = self.endpoint_request(
            _form_body(grant_type=_GRANT, client_id=row.client_id, client_secret=TEST_PASSWORD)
        )
        response = await self.call_endpoint(ok_request, auditor=failing_audit)
        assert response.status_code == 200

    async def test_null_provider_returns_placeholder_token(self) -> None:
        """配置切 null（`NullOAuthServer`）时端点返回占位令牌（占位语义可断言）。"""
        row = await self.make_row(suffix="null")
        request = self.endpoint_request(
            _form_body(grant_type=_GRANT, client_id=row.client_id, client_secret=TEST_PASSWORD)
        )

        response = await self.call_endpoint(request, oauth_server=NullOAuthServer())

        assert response.status_code == 200
        payload = json.loads(cast("bytes", response.body))
        assert payload == {
            "access_token": NULL_ACCESS_TOKEN,
            "token_type": "Bearer",
            "expires_in": 0,
            "scope": "",
        }

    async def test_tenant_resolution_branches(self) -> None:
        """租户参数：查询 / 表单回落、未知租户、缺租户、同码复用上下文、缺主键拒绝。"""
        row = await self.make_row(suffix="ten")
        body = _form_body(grant_type=_GRANT, client_id=row.client_id, client_secret=TEST_PASSWORD)

        by_query = await self.call_endpoint(
            self.endpoint_request(body, query=f"tenant={_TENANT_CODE}"), tenant_ctx=None
        )
        assert by_query.status_code == 200

        by_form = await self.call_endpoint(
            self.endpoint_request(
                _form_body(
                    grant_type=_GRANT,
                    client_id=row.client_id,
                    client_secret=TEST_PASSWORD,
                    tenant=_TENANT_CODE,
                )
            ),
            tenant_ctx=None,
        )
        assert by_form.status_code == 200

        reused = await self.call_endpoint(
            self.endpoint_request(body, query=f"tenant={_TENANT_CODE}"), tenant_ctx=_DEMO_CTX
        )
        assert reused.status_code == 200

        with pytest.raises(OpenTokenRequestInvalidError):
            await self.call_endpoint(self.endpoint_request(body, query="tenant=ghost"), tenant_ctx=None)

        with pytest.raises(OpenTokenRequestInvalidError):
            await self.call_endpoint(self.endpoint_request(body), tenant_ctx=None)

        no_id = TenantContext(code=_TENANT_CODE, db_key="tenant_demo", name="演示租户", tenant_id=None)
        with pytest.raises(OpenTokenRequestInvalidError):
            await self.call_endpoint(self.endpoint_request(body), tenant_ctx=no_id)

    async def test_basic_header_fallback_and_scope_shapes(self) -> None:
        """非法 Basic 头回落表单；表单缺授权范围 / 授权范围非法形状按参数错误。"""
        row = await self.make_row(suffix="basic")
        body = _form_body(grant_type=_GRANT, client_id=row.client_id, client_secret=TEST_PASSWORD)

        no_colon = "Basic " + b64encode(b"nocolon").decode()
        fallback = await self.call_endpoint(self.endpoint_request(body, headers={"Authorization": no_colon}))
        assert fallback.status_code == 200

        bad_utf8 = "Basic " + b64encode(b"\xff\xfe").decode()
        utf8_fallback = await self.call_endpoint(self.endpoint_request(body, headers={"Authorization": bad_utf8}))
        assert utf8_fallback.status_code == 200

        broken_b64 = await self.call_endpoint(self.endpoint_request(body, headers={"Authorization": "Basic !!!"}))
        assert broken_b64.status_code == 200

        with pytest.raises(OpenTokenRequestInvalidError):
            await self.call_endpoint(self.endpoint_request(body + b"&scope=open:read&scope=open:write"))

        blank_scope = await self.call_endpoint(self.endpoint_request(body + b"&scope=%20open:read%20"))
        assert blank_scope.status_code == 200

        with pytest.raises(OpenTokenRequestInvalidError):
            await self.call_endpoint(self.endpoint_request(body + b"&scope=" + b"x" * 513))


class TestClientIp(ServiceUnitCase):
    """来源 IP 解析（可信边缘取转发头，否则连接地址）分支。"""

    def _request(self, *, headers: Any = None, client: Any = None, edge_trusted: bool = False) -> Request:
        """构造只含连接地址 / 头 / 边缘信任标记的最小请求。"""
        raw: Any = [(b"host", b"test")]
        raw_headers: Any = headers or {}
        for key in raw_headers:
            raw.append((str(key).lower().encode(), str(raw_headers[key]).encode()))
        scope: Any = {
            "type": "http",
            "method": "POST",
            "path": _TOKEN_PATH,
            "headers": raw,
            "client": client,
            "state": {"edge_trusted": edge_trusted},
        }
        return Request(scope)

    def test_connection_address_when_untrusted(self) -> None:
        """非可信边缘：忽略转发头取连接地址（防伪造）；缺失 / 非法为空串。"""
        resolver = open_token_api.resolve_open_client_ip

        assert resolver(self._request(client=("127.0.0.1", 1), headers={"X-Real-IP": "10.1.2.3"})) == "127.0.0.1"
        assert resolver(self._request(client=("bad", 1))) == ""
        assert resolver(self._request(client=None)) == ""

    def test_trusted_edge_prefers_real_ip_then_forwarded(self) -> None:
        """可信边缘：`X-Real-IP` 优先，其次 `X-Forwarded-For` 首值，均非法回落连接地址。"""
        resolver = open_token_api.resolve_open_client_ip

        real_ip = self._request(
            client=("127.0.0.1", 1),
            headers={"X-Real-IP": "10.1.2.3", "X-Forwarded-For": "10.9.9.9, 10.8.8.8"},
            edge_trusted=True,
        )
        assert resolver(real_ip) == "10.1.2.3"

        forwarded = self._request(
            client=("127.0.0.1", 1), headers={"X-Forwarded-For": "10.9.9.9, 10.8.8.8"}, edge_trusted=True
        )
        assert resolver(forwarded) == "10.9.9.9"

        fallback = self._request(
            client=("127.0.0.1", 1), headers={"X-Real-IP": "bad", "X-Forwarded-For": "bad"}, edge_trusted=True
        )
        assert resolver(fallback) == "127.0.0.1"

        no_headers = self._request(client=("127.0.0.1", 1), edge_trusted=True)
        assert resolver(no_headers) == "127.0.0.1"

    def test_parse_helpers(self) -> None:
        """辅助函数：`_first_forwarded(None)` 空串；`_parse_ip` 空 / 非法为空串。"""
        assert open_token_api._first_forwarded(None) == ""  # pyright: ignore[reportPrivateUsage]
        assert open_token_api._parse_ip(None) == ""  # pyright: ignore[reportPrivateUsage]
        assert open_token_api._parse_ip(" 10.0.0.1 ") == "10.0.0.1"  # pyright: ignore[reportPrivateUsage]


class TestConfigAndContract(ServiceUnitCase):
    """配置基线与公开契约快照/前端类型归属断言。"""

    async def test_config_defaults_and_public_paths(self) -> None:
        """`config.toml` 默认真实 provider、`/api/open/token` 进入 deferred / edge 豁免与 Settings 默认值。"""
        settings = get_settings()

        assert settings.oauth_server.provider == "jwt"
        assert settings.scope_checker.provider == "scope"
        assert _TOKEN_PATH in settings.tenant.deferred_paths
        assert _TOKEN_PATH in settings.edge.exempt_paths
        assert _TOKEN_PATH in TenantSettings().deferred_paths
        assert _TOKEN_PATH in DEFAULT_EDGE_EXEMPT_PATHS

    async def test_contract_snapshot_owns_token_path(self) -> None:
        """`deploy/contracts/identity.json` 含令牌路径与响应模型；`open.json` 不含该路径。"""
        identity = cast("dict[str, Any]", json.loads(_IDENTITY_CONTRACT.read_text(encoding="utf-8")))
        schemas = cast("dict[str, Any]", identity["components"]["schemas"])
        paths = cast("dict[str, Any]", identity["paths"])

        assert _TOKEN_PATH in paths
        assert "post" in cast("dict[str, Any]", paths[_TOKEN_PATH])
        assert "TokenGrantResponse" in schemas

        open_contract = cast("dict[str, Any]", json.loads(_OPEN_CONTRACT.read_text(encoding="utf-8")))
        assert _TOKEN_PATH not in cast("dict[str, Any]", open_contract["paths"])

    async def test_identity_application_mounts_token_route(self) -> None:
        """服务路由聚合挂载 `/api/open/token` 且路由前缀为 `/api/open`。"""
        app = self.app
        with app_scope(app):
            paths = self.openapi_paths(open_token_api.router)
        assert _TOKEN_PATH in paths
        assert open_token_api.router.prefix == "/api/open"
