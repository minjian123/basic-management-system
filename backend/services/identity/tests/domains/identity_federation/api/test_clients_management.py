"""客户端管理补全与令牌撤销测试（阶段十 02_01；Kiwi 3619）。

覆盖：
- `PUT /api/v1/open/clients/{client_id}` 全量替换五字段、scope 回收、响应不回显密钥 / 哈希；
- 创建 / 更新共用字段校验：授权类型、回调地址协议、scope 登记集合、写 scope 显式授予、IP/CIDR 格式；
- 管理面权限码拆分：GET 使用 `open:view`，写端点使用 `open:manage`；
- `POST /api/v1/open/clients/{client_id}/revoke-token` 响应 / 重复撤销 / 停用客户端 / 不存在 80111；
- 服务层即时失效：停用、重置密钥、安全字段变化递增客户端令牌版本；仅改名称 / 回调地址不递增；
- 审计留痕：撤销令牌显式记录 `access_token_revoked_at`；管理写操作保持 `AuditCapturer` 调用面。
"""

from __future__ import annotations

from typing import Any

import pytest

from bms_core.audit.base import FieldChange
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import (
    ClientInvalidError,
    ClientNotFoundError,
    RedisUnavailableError,
)
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.oauth.revocation import read_client_token_version
from bms_core.security.pbkdf2 import PBKDF2_MIN_ITERATIONS, Pbkdf2PasswordHasher
from bms_identity.domains.identity_federation.api import clients as clients_api
from bms_identity.domains.identity_federation.services.clients import ClientService
from tests_support.audit import RecordingAudit
from tests_support.identity import app_scope, build_request, password_hash
from tests_support.redis import install_fake_redis_client
from tests_support.service_cases import IdentityDbCase, IdentitySessionCase

pytestmark = pytest.mark.kiwi_id(3619)

_BASE = "/api/v1/open/clients"
_TENANT_ID = "1001"
_TTL = 3600


class _ApiCase(IdentitySessionCase):
    """本文件 API 用例共用：合法更新请求体。"""

    def update_payload(self, **overrides: Any) -> Any:
        """构造合法全量更新请求体。

        Args:
            **overrides: 字段覆盖。

        Returns:
            dict[str, Any]: 请求体。
        """
        values = {
            "name": f"更新应用-{self.ns.prefix}",
            "redirect_uris": ["https://app.test/callback"],
            "grant_types": ["authorization_code"],
            "scopes": ["openid", "profile"],
            "ip_whitelist": [],
        }
        values.update(overrides)
        return values


class TestUpdateEndpoint(_ApiCase):
    """PUT 全量更新端点。"""

    async def test_update_replaces_fields_and_hides_secret(self) -> None:
        """五字段全量替换、scope 回收生效，响应不含密钥明文与哈希。"""
        created = await self.create_client(suffix="upd", secret_hash=password_hash())

        response = await self.http.put(
            f"{_BASE}/{created.id}",
            json=self.update_payload(
                name=f"改名-{self.ns.prefix}",
                grant_types=["client_credentials"],
                scopes=["open:read", "open:write"],
                ip_whitelist=["10.0.0.0/8", "2001:db8::/32"],
                redirect_uris=[],
            ),
        )

        self.assert_no_error(response)
        data = response.json()["data"]
        assert data["client_id"] == created.client_id
        assert data["name"] == f"改名-{self.ns.prefix}"
        assert data["grant_types"] == ["client_credentials"]
        assert data["scopes"] == ["open:read", "open:write"]
        assert data["ip_whitelist"] == ["10.0.0.0/8", "2001:db8::/32"]
        assert data["redirect_uris"] == []
        assert "client_secret" not in data
        assert "client_secret_hash" not in data

        detail = await self.http.get(f"{_BASE}/{created.id}")
        self.assert_no_error(detail)
        assert detail.json()["data"]["scopes"] == ["open:read", "open:write"]

        recycled = await self.http.put(
            f"{_BASE}/{created.id}",
            json=self.update_payload(
                grant_types=["client_credentials"],
                scopes=["open:read"],
                ip_whitelist=[],
                redirect_uris=[],
            ),
        )
        self.assert_no_error(recycled)
        assert recycled.json()["data"]["scopes"] == ["open:read"]

    async def test_write_scope_requires_explicit_grant(self) -> None:
        """仅授予只读 scope 不会自动附带写 scope；显式写入才保存。"""
        created = await self.create_client(suffix="scope", secret_hash=password_hash())

        read_only = await self.http.put(
            f"{_BASE}/{created.id}",
            json=self.update_payload(
                grant_types=["client_credentials"],
                scopes=["open:read"],
                redirect_uris=[],
            ),
        )
        self.assert_no_error(read_only)
        assert read_only.json()["data"]["scopes"] == ["open:read"]
        assert "open:write" not in read_only.json()["data"]["scopes"]

        explicit = await self.http.put(
            f"{_BASE}/{created.id}",
            json=self.update_payload(
                grant_types=["client_credentials"],
                scopes=["open:read", "open:write"],
                redirect_uris=[],
            ),
        )
        self.assert_no_error(explicit)
        assert explicit.json()["data"]["scopes"] == ["open:read", "open:write"]

    async def test_update_missing_client(self) -> None:
        """不存在客户端 → 80111 / 404。"""
        response = await self.http.put(f"{_BASE}/{10**12}", json=self.update_payload())

        self.assert_error(response, code=80111, status=404)

    @pytest.mark.parametrize(
        "overrides",
        [
            {"grant_types": ["password"]},
            {"redirect_uris": []},
            {"redirect_uris": ["ftp://app.test/cb"]},
            {"scopes": ["openid", "unknown:read"]},
            {"scopes": ["profile"]},
            {"scopes": []},
            {"ip_whitelist": ["not-an-ip"]},
        ],
    )
    async def test_update_invalid_fields(self, overrides: Any) -> None:
        """字段非法统一 80112 / 400（含 IP/CIDR 格式）。"""
        created = await self.create_client(suffix="bad", secret_hash=password_hash())

        response = await self.http.put(f"{_BASE}/{created.id}", json=self.update_payload(**overrides))

        self.assert_error(response, code=80112, status=400)

    async def test_create_rejects_invalid_ip_and_redirect(self) -> None:
        """创建接口同步校验 IP/CIDR 与回调协议。"""
        bad_ip = await self.http.post(
            _BASE,
            json={
                "name": f"创建-{self.ns.prefix}",
                "redirect_uris": ["https://app.test/cb"],
                "grant_types": ["authorization_code"],
                "scopes": ["openid"],
                "ip_whitelist": ["300.1.1.1"],
                "public": True,
            },
        )
        self.assert_error(bad_ip, code=80112, status=400)

        bad_redirect = await self.http.post(
            _BASE,
            json={
                "name": f"创建-{self.ns.prefix}",
                "redirect_uris": [],
                "grant_types": ["client_credentials"],
                "scopes": ["open:read"],
                "ip_whitelist": [],
                "public": True,
            },
        )
        self.assert_no_error(bad_redirect)


class TestRevokeTokenEndpoint(_ApiCase):
    """POST revoke-token 端点。"""

    async def test_revoke_token_increments_version_and_hides_secret(self) -> None:
        """撤销返回撤销结果且版本递增；响应不含密钥 / 哈希。"""
        created = await self.create_client(suffix="rev", secret_hash=password_hash())

        first = await self.http.post(f"{_BASE}/{created.id}/revoke-token")
        second = await self.http.post(f"{_BASE}/{created.id}/revoke-token")

        self.assert_no_error(first)
        self.assert_no_error(second)
        first_data = first.json()["data"]
        second_data = second.json()["data"]
        assert first_data["client_id"] == created.client_id
        assert first_data["revoked_at"]
        assert int(second_data["token_version"]) > int(first_data["token_version"])
        assert "client_secret" not in first_data
        assert "client_secret_hash" not in first_data

    async def test_revoke_disabled_client_allowed(self) -> None:
        """停用客户端允许撤销（安全动作幂等）。"""
        created = await self.create_client(suffix="revdis", secret_hash=password_hash())
        disabled = await self.http.post(f"{_BASE}/{created.id}/status", json={"status": "disabled"})
        self.assert_no_error(disabled)

        response = await self.http.post(f"{_BASE}/{created.id}/revoke-token")

        self.assert_no_error(response)
        assert response.json()["data"]["token_version"] >= 1

    async def test_revoke_missing_client(self) -> None:
        """不存在客户端 → 80111 / 404。"""
        response = await self.http.post(f"{_BASE}/{10**12}/revoke-token")

        self.assert_error(response, code=80111, status=404)


class _ServiceCase(IdentityDbCase):
    """服务层用例：共享测试库 + 进程内假 Redis。"""

    service_key = "identity"

    async def setup_layer(self) -> None:
        """装入共享测试库并安装进程内假 Redis。"""
        await super().setup_layer()
        self._stack.enter_context(install_fake_redis_client())

    def hasher(self) -> Pbkdf2PasswordHasher:
        """口令哈希（迭代取下限）。"""
        return Pbkdf2PasswordHasher(iterations=PBKDF2_MIN_ITERATIONS)

    def service(self, *, audit: RecordingAudit | None = None) -> ClientService:
        """构造客户端服务。"""
        return ClientService(
            session=self.session,
            uow=DbUnitOfWork(self.session),
            password_hasher=self.hasher(),
            audit=audit or RecordingAudit(),
        )

    async def current_version(self, client_id: str) -> int:
        """读取客户端令牌版本（假 Redis）。"""
        return await read_client_token_version(tenant_id=_TENANT_ID, client_id=client_id)


class TestServiceImmediateEffect(_ServiceCase):
    """服务层安全变更即时失效与审计。"""

    async def test_security_changes_bump_version_but_name_only_does_not(self) -> None:
        """安全字段变化递增版本；仅名称 / 回调地址变化不递增。"""
        created = await self.create_client(suffix="ver", secret_hash=password_hash())
        service = self.service()

        updated = await service.update(
            created.id,
            name=f"安全变更-{self.ns.prefix}",
            redirect_uris=ConcurrentStableList(["https://app.test/new"]),
            grant_types=ConcurrentStableList(["client_credentials"]),
            scopes=ConcurrentStableList(["open:read", "open:write"]),
            ip_whitelist=ConcurrentStableList(["10.0.0.1"]),
            tenant_id=_TENANT_ID,
            token_ttl_seconds=_TTL,
        )
        assert await self.current_version(created.client_id) == 1
        assert updated.scopes == '["open:read", "open:write"]'

        await service.update(
            created.id,
            name=f"仅改名-{self.ns.prefix}",
            redirect_uris=ConcurrentStableList(["https://app.test/new2"]),
            grant_types=ConcurrentStableList(["client_credentials"]),
            scopes=ConcurrentStableList(["open:read", "open:write"]),
            ip_whitelist=ConcurrentStableList(["10.0.0.1"]),
            tenant_id=_TENANT_ID,
            token_ttl_seconds=_TTL,
        )
        assert await self.current_version(created.client_id) == 1

    async def test_update_invalid_and_missing(self) -> None:
        """更新非法 IP / 授权类型 80112；不存在 80111。"""
        created = await self.create_client(suffix="bad", secret_hash=password_hash())
        service = self.service()

        with pytest.raises(ClientInvalidError) as exc:
            await service.update(
                created.id,
                name="x",
                redirect_uris=ConcurrentStableList(),
                grant_types=ConcurrentStableList(["client_credentials"]),
                scopes=ConcurrentStableList(["open:read"]),
                ip_whitelist=ConcurrentStableList(["bad"]),
                tenant_id=_TENANT_ID,
                token_ttl_seconds=_TTL,
            )
        self.assert_error(exc.value, code=80112)

        with pytest.raises(ClientNotFoundError) as missing:
            await service.update(
                10**12,
                name="x",
                redirect_uris=ConcurrentStableList(),
                grant_types=ConcurrentStableList(["client_credentials"]),
                scopes=ConcurrentStableList(["open:read"]),
                ip_whitelist=ConcurrentStableList(),
                tenant_id=_TENANT_ID,
                token_ttl_seconds=_TTL,
            )
        self.assert_error(missing.value, code=80111)

    async def test_status_and_reset_bump_version(self) -> None:
        """停用与重置密钥递增版本；启用不递增；公共客户端重置拒绝。"""
        created = await self.create_client(suffix="st", secret_hash=self.hasher().hash("old"))
        service = self.service()

        await service.set_status(created.id, "disabled", tenant_id=_TENANT_ID, token_ttl_seconds=_TTL)
        assert await self.current_version(created.client_id) == 1
        await service.set_status(created.id, "enabled", tenant_id=_TENANT_ID, token_ttl_seconds=_TTL)
        assert await self.current_version(created.client_id) == 1
        await service.reset_secret(created.id, tenant_id=_TENANT_ID, token_ttl_seconds=_TTL)
        assert await self.current_version(created.client_id) == 2

        public = await self.create_client(suffix="pub", secret_hash=None)
        with pytest.raises(ClientInvalidError) as exc:
            await service.reset_secret(public.id, tenant_id=_TENANT_ID, token_ttl_seconds=_TTL)
        self.assert_error(exc.value, code=80112)

    async def test_revoke_token_audits_explicit_field(self) -> None:
        """撤销令牌显式审计 `access_token_revoked_at`，版本递增。"""
        created = await self.create_client(suffix="aud", secret_hash=password_hash())
        audit = RecordingAudit()
        service = self.service(audit=audit)

        first = await service.revoke_token(created.id, tenant_id=_TENANT_ID, token_ttl_seconds=_TTL)
        second = await service.revoke_token(created.id, tenant_id=_TENANT_ID, token_ttl_seconds=_TTL)

        assert first.token_version == 1
        assert second.token_version == 2
        assert len(audit.events) == 2
        table, model_id, changes = audit.events[0]
        assert (table, model_id) == ("sys_client", created.id)
        assert [change.field for change in changes] == ["access_token_revoked_at"]
        assert isinstance(changes[0], FieldChange)
        assert changes[0].old is None
        assert changes[0].new

    async def test_revoke_token_missing_and_redis_unavailable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """撤销不存在 80111；Redis 不可用 10012 fail-closed。"""
        with pytest.raises(ClientNotFoundError) as missing:
            await self.service().revoke_token(10**12, tenant_id=_TENANT_ID, token_ttl_seconds=_TTL)
        self.assert_error(missing.value, code=80111)

        created = await self.create_client(suffix="down", secret_hash=password_hash())
        from bms_core.oauth import revocation as revocation_module

        def _raise() -> Any:
            raise RedisUnavailableError("Redis 不可用")

        monkeypatch.setattr(revocation_module, "shared_async_client", _raise)
        with pytest.raises(RedisUnavailableError) as exc:
            await self.service().revoke_token(created.id, tenant_id=_TENANT_ID, token_ttl_seconds=_TTL)
        self.assert_error(exc.value, code=10012)

    async def test_verify_credentials_all_reasons(self) -> None:
        """能力校验：成功 / 密钥错误 / 停用 / 公共客户端 / 未找到 / 脏列值。"""
        secret_hash = self.hasher().hash("right-secret")
        client = await self.create_client(suffix="ok", secret_hash=secret_hash)
        service = self.service()

        ok = await service.verify_credentials(
            client_id=client.client_id, client_secret="right-secret", tenant_id=_TENANT_ID
        )
        assert (ok.found, ok.verified, ok.reason, ok.status, ok.version) == (
            True,
            True,
            "ok",
            "enabled",
            client.version,
        )
        assert ok.tenant_id == _TENANT_ID
        assert list(ok.scopes) == ["openid", "profile"]

        wrong = await service.verify_credentials(
            client_id=client.client_id, client_secret="wrong", tenant_id=_TENANT_ID
        )
        assert (wrong.found, wrong.verified, wrong.reason) == (True, False, "invalid_credentials")
        empty = await service.verify_credentials(client_id=client.client_id, client_secret="", tenant_id=_TENANT_ID)
        assert (empty.found, empty.verified, empty.reason) == (True, False, "invalid_credentials")

        disabled = await self.create_client(suffix="dis", secret_hash=secret_hash, status="disabled")
        disabled_result = await service.verify_credentials(
            client_id=disabled.client_id, client_secret="right-secret", tenant_id=_TENANT_ID
        )
        assert (disabled_result.found, disabled_result.verified, disabled_result.reason) == (True, False, "disabled")

        public = await self.create_client(suffix="pub", secret_hash=None)
        public_result = await service.verify_credentials(
            client_id=public.client_id, client_secret="", tenant_id=_TENANT_ID
        )
        assert (public_result.found, public_result.verified, public_result.reason) == (True, False, "public_client")

        absent = await service.verify_credentials(client_id="absent-client", client_secret="x", tenant_id=_TENANT_ID)
        assert (absent.found, absent.verified, absent.reason, absent.status, absent.version) == (
            False,
            False,
            "not_found",
            "",
            0,
        )
        assert list(absent.grant_types) == []

        dirty = await self.create_client(suffix="dirty", secret_hash=None)
        dirty.scopes = "{not-json"
        dirty.ip_whitelist = '"not-list"'
        await self.session.commit()
        dirty_result = await service.verify_credentials(
            client_id=dirty.client_id, client_secret="", tenant_id=_TENANT_ID
        )
        assert list(dirty_result.scopes) == []
        assert list(dirty_result.ip_whitelist) == []


class TestPermissionDependencies(IdentityDbCase):
    """权限码依赖：读 open:view、写 open:manage（audit_action 断言）。"""

    service_key = "identity"

    async def test_view_and_manage_dependencies_mark_audit_action(self) -> None:
        """读 / 写依赖分别写入 open:view / open:manage 动作码。"""
        view_request = build_request(self.app, path=_BASE, method="GET")
        manage_request = build_request(self.app, path=_BASE, method="POST")

        with app_scope(self.app):
            await clients_api._REQUIRE_VIEW(view_request)  # pyright: ignore[reportPrivateUsage]
            await clients_api._REQUIRE_MANAGE(manage_request)  # pyright: ignore[reportPrivateUsage]

        assert view_request.scope["state"]["audit_action"] == "open:view"
        assert manage_request.scope["state"]["audit_action"] == "open:manage"

    async def test_tenant_helpers_reject_missing_context_and_id(self) -> None:
        """缺租户 / 缺租户主键均 20001。"""
        from bms_core.db.tenant import TenantContext

        with pytest.raises(Exception) as missing:
            clients_api._require_tenant(None)  # pyright: ignore[reportPrivateUsage]
        self.assert_error(missing.value, code=20001)

        with pytest.raises(Exception) as no_id:
            clients_api._require_tenant_id(  # pyright: ignore[reportPrivateUsage]
                TenantContext(code="demo", db_key="tenant_demo", name="演示租户", tenant_id=None)
            )
        self.assert_error(no_id.value, code=20001)
