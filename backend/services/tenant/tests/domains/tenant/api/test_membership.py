"""租户关系端点（Kiwi 3388）：`/api/v1/tenant/internal/memberships` 的读写与鉴权。

关系端点只接受**签发方为 org / identity** 的服务令牌（用户票据与网关票据一律拒）：放宽这一层
等于让任意服务改写「谁能看哪个租户」。三个方法统一回「操作后该用户的有效目标集合」。
"""

from __future__ import annotations

from typing import Any

import pytest

from tests_support.service_cases import TenantCase, TenantSessionCase
from tests_support.service_token import service_client
from tests_support.tenant import seed_membership, seed_tenant

pytestmark = pytest.mark.kiwi_id(3388)

_PATH = "/api/v1/tenant/internal/memberships"
_SOURCE = "admin_create"


class _MembershipCase(TenantSessionCase):
    """关系端点用例共用：归属 / 目标租户与用户主键。"""

    owner_id: int
    target_id: int
    actor_id: int

    async def setup_layer(self) -> None:
        """造归属与目标两个租户（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        owner = await seed_tenant(self.session, code=self.ns.code("own"))
        target = await seed_tenant(self.session, code=self.ns.code("tgt"))
        await self.session.commit()
        self.owner_id = int(owner.id)
        self.target_id = int(target.id)
        self.actor_id = int(self.ns.prefix[2:], 16) * 10 + 1

    def query(self, **overrides: object) -> Any:
        """默认查询参数（归属租户 / 用户）。

        Args:
            **overrides: 覆盖项。

        Returns:
            Any: 查询参数（交给 httpx 编码，无需在本层声明集合形态）。
        """
        params: Any = {"owner_tenant_id": self.owner_id, "user_id": self.actor_id}
        params.update(overrides)
        return params


class TestAuth(TenantCase):
    """鉴权：只认 org / identity 服务令牌。"""

    async def test_org_and_identity_tokens_accepted(self) -> None:
        """签发方 org 与 identity 都能调（读路径返回空清单即通过鉴权）。"""
        for service in ("org", "identity"):
            async with service_client(self.app, service) as client:
                response = await client.get(_PATH, params={"owner_tenant_id": 1001, "user_id": 1001})

            assert response.status_code == 200

    async def test_other_service_token_rejected(self) -> None:
        """其他服务的令牌被拒（模块级 `require_service("org", "identity")`）。"""
        async with service_client(self.app, "platform") as client:
            response = await client.get(_PATH, params={"owner_tenant_id": 1001, "user_id": 1001})

        assert response.status_code in (401, 403)

    async def test_user_token_rejected(self) -> None:
        """用户票据同样被拒。"""
        response = await self.http.get(_PATH, params={"owner_tenant_id": 1001, "user_id": 1001})

        assert response.status_code in (401, 403)


class TestList(_MembershipCase):
    """读目标集合。"""

    async def test_empty_then_rows(self) -> None:
        """未建关系时为空；建行后返回目标条目。"""
        async with service_client(self.app, "org") as client:
            empty = await client.get(_PATH, params=self.query())

            await seed_membership(
                self.session,
                tenant_id=self.owner_id,
                user_id=self.actor_id,
                target_tenant_id=self.target_id,
                source=_SOURCE,
            )
            await self.session.commit()
            filled = await client.get(_PATH, params=self.query())

        assert empty.json()["data"]["targets"] == []
        assert [item["code"] for item in filled.json()["data"]["targets"]] == [self.ns.code("tgt")]

    async def test_include_disabled(self) -> None:
        """`include_disabled` 打开时带回已回收行（读路径自愈判据）。"""
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
            status="disabled",
        )
        await self.session.commit()

        async with service_client(self.app, "org") as client:
            strict = await client.get(_PATH, params=self.query())
            loose = await client.get(_PATH, params=self.query(include_disabled=True))

        assert strict.json()["data"]["targets"] == []
        assert [item["status"] for item in loose.json()["data"]["targets"]] == ["disabled"]

    async def test_rejects_non_positive_ids(self) -> None:
        """归属租户主键须为正（0 / 负数直接拒）。"""
        async with service_client(self.app, "org") as client:
            response = await client.get(_PATH, params={"owner_tenant_id": 0, "user_id": 1})

        body = response.json()
        assert response.status_code != 200 or body.get("code") != 0


class TestEnsure(_MembershipCase):
    """建立 / 复活关系。"""

    async def test_ensure_returns_targets(self) -> None:
        """建立后回该用户有效目标集合。"""
        async with service_client(self.app, "org") as client:
            response = await client.post(
                _PATH,
                json={
                    "owner_tenant_id": self.owner_id,
                    "user_id": self.actor_id,
                    "target_tenant_id": self.target_id,
                    "source": _SOURCE,
                },
            )

        assert response.status_code == 200
        assert [item["tenant_id"] for item in response.json()["data"]["targets"]] == [str(self.target_id)]

    async def test_ensure_is_idempotent(self) -> None:
        """重复建立不新增行（唯一键命中复用）。"""
        body = {
            "owner_tenant_id": self.owner_id,
            "user_id": self.actor_id,
            "target_tenant_id": self.target_id,
            "source": _SOURCE,
        }
        async with service_client(self.app, "org") as client:
            await client.post(_PATH, json=body)
            second = await client.post(_PATH, json=body)

        assert len(second.json()["data"]["targets"]) == 1

    async def test_ensure_rejects_unknown_source(self) -> None:
        """来源非法即 10001。"""
        async with service_client(self.app, "org") as client:
            response = await client.post(
                _PATH,
                json={
                    "owner_tenant_id": self.owner_id,
                    "user_id": self.actor_id,
                    "target_tenant_id": self.target_id,
                    "source": "unknown",
                },
            )

        self.assert_error(response, code=10001)

    async def test_ensure_unknown_target_returns_82001(self) -> None:
        """目标租户不存在即 404 / 80001。"""
        async with service_client(self.app, "org") as client:
            response = await client.post(
                _PATH,
                json={
                    "owner_tenant_id": self.owner_id,
                    "user_id": self.actor_id,
                    "target_tenant_id": self.target_id + 1,
                    "source": _SOURCE,
                },
            )

        self.assert_error(response, code=80001, status=404)


class TestRevoke(_MembershipCase):
    """回收单个目标与回收全部。"""

    async def test_revoke_single_target(self) -> None:
        """指定目标租户时只回收该条。"""
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
        )
        await self.session.commit()

        async with service_client(self.app, "identity") as client:
            response = await client.delete(_PATH, params=self.query(target_tenant_id=self.target_id))

        assert response.status_code == 200
        assert response.json()["data"]["targets"] == []

    async def test_revoke_all_when_target_omitted(self) -> None:
        """省略目标租户即回收该用户全部关系。"""
        other = await seed_tenant(self.session, code=self.ns.code("tgt2"))
        await self.session.commit()
        for target in (self.target_id, int(other.id)):
            await seed_membership(
                self.session, tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=target, source=_SOURCE
            )
        await self.session.commit()

        async with service_client(self.app, "identity") as client:
            response = await client.delete(_PATH, params=self.query())

        assert response.status_code == 200
        assert response.json()["data"]["targets"] == []
