"""客户端注册与管理服务：六类字段校验 / 密钥只回一次 / 启停与重置 / 审计留痕。

密钥口径是本服务的硬约束：**明文只在创建与重置响应出现一次**，库里只留 PBKDF2 自描述哈希；
公共客户端（无哈希）不允许带密钥调用，也不允许「重置出密钥」。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ClientInvalidError, ClientNotFoundError
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.schemas.pagination import BasePageQuery
from bms_core.security.pbkdf2 import PBKDF2_MIN_ITERATIONS, Pbkdf2PasswordHasher
from bms_identity.domains.identity_federation.repositories.client import SysClientRepository
from bms_identity.domains.identity_federation.services.clients import ClientService
from tests_support.audit import RecordingAudit
from tests_support.service_cases import IdentityDbCase

pytestmark = pytest.mark.kiwi_id(3480)

_AUTH_CODE = "authorization_code"


class _Case(IdentityDbCase):
    """本文件共用：服务构造与合法入参。"""

    async def setup_layer(self) -> None:
        """装入共享测试库并安装进程内假 Redis（令牌版本键用例）。"""
        await super().setup_layer()
        from tests_support.redis import install_fake_redis_client

        self._stack.enter_context(install_fake_redis_client())

    def hasher(self) -> Pbkdf2PasswordHasher:
        """口令哈希（迭代取下限，用例只验编排不验强度）。

        Returns:
            Pbkdf2PasswordHasher: 哈希实现。
        """
        return Pbkdf2PasswordHasher(iterations=PBKDF2_MIN_ITERATIONS)

    def service(self, *, audit: RecordingAudit | None = None) -> ClientService:
        """构造客户端服务。

        Args:
            audit: 审计替身（缺省新建）。

        Returns:
            ClientService: 服务实例。
        """
        return ClientService(
            session=self.session,
            uow=DbUnitOfWork(self.session),
            password_hasher=self.hasher(),
            audit=audit or RecordingAudit(),
        )

    def payload(self, **overrides: Any) -> Any:
        """构造合法创建入参（按需覆盖）。

        Args:
            **overrides: 字段覆盖。

        Returns:
            Any: 关键字参数字典。
        """
        values = {
            "name": f"应用-{self.ns.prefix}",
            "redirect_uris": ConcurrentStableList(["https://app.test/callback"]),
            "grant_types": ConcurrentStableList([_AUTH_CODE]),
            "scopes": ConcurrentStableList(["openid", "profile"]),
            "ip_whitelist": ConcurrentStableList(),
            "public": False,
        }
        values.update(overrides)
        return values


class TestCreate(_Case):
    """注册客户端。"""

    async def test_confidential_client_returns_secret_once(self) -> None:
        """机密客户端：回明文一次，库里只有哈希。"""
        service = self.service()
        audit = RecordingAudit()
        service = self.service(audit=audit)

        created = await service.create(**self.payload())

        assert created.client.client_id.startswith("bms_")
        assert created.secret
        assert created.client.client_secret_hash is not None
        assert created.secret not in created.client.client_secret_hash
        assert self.hasher().verify(created.secret, created.client.client_secret_hash)
        assert [table for table, _id, _changes in audit.events] == ["sys_client"]

    async def test_public_client_has_no_secret(self) -> None:
        """公共客户端不生成密钥、不落哈希（授权码流程走 PKCE）。"""
        created = await self.service().create(**self.payload(public=True))

        assert created.secret == ""
        assert created.client.client_secret_hash is None

    async def test_arrays_deduped_and_trimmed(self) -> None:
        """集合字段去空白、去重、保序后按 JSON 落库。"""
        created = await self.service().create(
            **self.payload(
                redirect_uris=ConcurrentStableList([" https://app.test/cb ", "https://app.test/cb"]),
                scopes=ConcurrentStableList(["openid", " openid ", "profile"]),
                ip_whitelist=ConcurrentStableList(["10.0.0.1", "10.0.0.1"]),
            )
        )

        assert json.loads(created.client.redirect_uris) == ["https://app.test/cb"]
        assert json.loads(created.client.scopes) == ["openid", "profile"]
        assert json.loads(created.client.ip_whitelist) == ["10.0.0.1"]

    async def test_status_defaults_enabled(self) -> None:
        """新注册客户端默认启用。"""
        created = await self.service().create(**self.payload())

        assert created.client.status == "enabled"

    @pytest.mark.parametrize(
        ("overrides", "message"),
        [
            ({"grant_types": ConcurrentStableList()}, "授权类型非法"),
            ({"grant_types": ConcurrentStableList(["password"])}, "授权类型非法"),
            ({"redirect_uris": ConcurrentStableList()}, "授权码客户端须登记回调地址"),
            ({"redirect_uris": ConcurrentStableList(["ftp://app.test/cb"])}, "回调地址须为 http / https"),
            ({"scopes": ConcurrentStableList()}, "scope 集合非法"),
            ({"scopes": ConcurrentStableList([" "])}, "scope 集合非法"),
            ({"scopes": ConcurrentStableList(["profile"])}, "授权码客户端 scope 须含 openid"),
            ({"scopes": ConcurrentStableList(["openid", "unknown:read"])}, "scope 未登记"),
        ],
    )
    async def test_field_validation(self, overrides: Any, message: str) -> None:
        """六类字段校验统一 80112（含 scope 登记集合校验）。"""
        with pytest.raises(ClientInvalidError) as exc:
            await self.service().create(**self.payload(**overrides))

        self.assert_error(exc.value, code=80112, message=message)

    async def test_client_credentials_without_redirect(self) -> None:
        """非授权码流程不要求回调地址（服务间调用形态）。"""
        created = await self.service().create(
            **self.payload(
                grant_types=ConcurrentStableList(["client_credentials"]),
                redirect_uris=ConcurrentStableList(),
            )
        )

        assert json.loads(created.client.redirect_uris) == []


class TestReadAndStatus(_Case):
    """读面与启停。"""

    async def test_list_filters_by_name(self) -> None:
        """名称模糊筛选 + 总数同口径（按命名空间收敛后精确断言）。"""
        await self.create_client(suffix="a")
        service = self.service()

        rows, total = await service.list(BasePageQuery(size=50), name=self.ns.prefix)

        assert [row.client_id for row in rows] == [self.key("a")]
        assert total == 1

    async def test_get_hit(self) -> None:
        """按主键取到行。"""
        created = await self.create_client(suffix="get")

        row = await self.service().get(created.id)

        assert row.client_id == self.key("get")

    async def test_get_missing_raises(self) -> None:
        """不存在 → 80111。"""
        with pytest.raises(ClientNotFoundError) as exc:
            await self.service().get(10**12)

        self.assert_error(exc.value, code=80111)

    async def test_set_status_toggles(self) -> None:
        """启停即时落库。"""
        created = await self.create_client(suffix="toggle")

        row = await self.service().set_status(created.id, "disabled", tenant_id="1001", token_ttl_seconds=3600)

        assert row.status == "disabled"
        stored = await SysClientRepository(self.session).get(created.id)
        assert stored is not None
        assert stored.status == "disabled"

    async def test_set_status_invalid_value(self) -> None:
        """状态只接受 enabled / disabled（80112）。"""
        created = await self.create_client(suffix="bad")

        with pytest.raises(ClientInvalidError) as exc:
            await self.service().set_status(created.id, "paused", tenant_id="1001", token_ttl_seconds=3600)

        self.assert_error(exc.value, code=80112)

    async def test_set_status_missing(self) -> None:
        """启停不存在的客户端 → 80111。"""
        with pytest.raises(ClientNotFoundError) as exc:
            await self.service().set_status(10**12, "disabled", tenant_id="1001", token_ttl_seconds=3600)

        self.assert_error(exc.value, code=80111)


class TestResetSecret(_Case):
    """重置密钥。"""

    async def test_reset_rotates_hash(self) -> None:
        """新明文可用、旧明文即时失效。"""
        created = await self.create_client(suffix="rot", secret_hash=self.hasher().hash("old-secret"))
        service = self.service()

        reset = await service.reset_secret(created.id, tenant_id="1001", token_ttl_seconds=3600)

        assert reset.secret != "old-secret"
        row = await SysClientRepository(self.session).get(created.id)
        assert row is not None
        assert row.client_secret_hash is not None
        assert self.hasher().verify(reset.secret, row.client_secret_hash)
        assert not self.hasher().verify("old-secret", row.client_secret_hash)

    async def test_reset_public_client_rejected(self) -> None:
        """公共客户端无密钥可重置 → 80112。"""
        created = await self.create_client(suffix="pub", secret_hash=None)

        with pytest.raises(ClientInvalidError) as exc:
            await self.service().reset_secret(created.id, tenant_id="1001", token_ttl_seconds=3600)

        self.assert_error(exc.value, code=80112)

    async def test_reset_missing(self) -> None:
        """重置不存在的客户端 → 80111。"""
        with pytest.raises(ClientNotFoundError) as exc:
            await self.service().reset_secret(10**12, tenant_id="1001", token_ttl_seconds=3600)

        self.assert_error(exc.value, code=80111)

    async def test_reset_records_audit(self) -> None:
        """重置写操作留痕（表名 sys_client）。"""
        created = await self.create_client(suffix="aud", secret_hash=self.hasher().hash("old"))
        audit = RecordingAudit()

        await self.service(audit=audit).reset_secret(created.id, tenant_id="1001", token_ttl_seconds=3600)

        assert [table for table, _id, _changes in audit.events] == ["sys_client"]
