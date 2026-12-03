"""租户自助端点（Kiwi 3386）：我的租户 / 切换 / 品牌。

自助面是「用户视角」的唯一入口：`mine` 要按可达关系收敛（切到别人的租户即越权）、`switch` 必须
校验目标在可访问集合内（80003）、`brand` 免登录（登录页要品牌）。读路径自愈只补自有租户行，
不放宽越权判定。

口径说明：装配态应用的租户解析链在测试里由 `tests_support/tenant_source` 的**假租户源**承担
（只认演示租户 `demo` 与 `acme`，见 `fixtures.py`）——因此本文件以 `demo` 作为登录主体所在租户、
以 `acme` 作为「存在但不可达」的目标，用户主键仍取本用例命名空间派生值（行只归本人，不与他人交叉）。
"""

from __future__ import annotations

from typing import Any, cast

import httpx
import pytest

from bms_core.api.base import AuthContext
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.idempotency.base import IDEMPOTENCY_HEADER, build_idempotency_key
from bms_core.schemas.tenant import TenantSwitchRequest
from bms_core.tenant.base import TenantSwitchResult
from bms_tenant.domains.tenant.api import tenant as tenant_api
from bms_tenant.domains.tenant.repositories.tenant_membership import TenantMembershipRepository
from tests_support.auth import TEST_TENANT_ID, issue_access_token
from tests_support.service_cases import TenantCase, TenantSessionCase
from tests_support.tenant import RecordingIdempotency, seed_membership

pytestmark = pytest.mark.kiwi_id(3386)

_BRAND = "/api/v1/tenants/brand"
_MINE = "/api/v1/tenants/mine"
_SWITCH = "/api/v1/tenants/switch"
_OWNER_TENANT = int(TEST_TENANT_ID)
_TARGET_TENANT = 2002
"""`acme` 的固定主键（与种子租户对齐口径一致）。"""


class _SelfCase(TenantSessionCase):
    """自助端点用例共用：本用例用户主键与带该主体的客户端。"""

    actor_id: int

    async def setup_layer(self) -> None:
        """派生本用例用户主键（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.actor_id = int(self.ns.prefix[2:], 16) * 10 + 1

    def actor(self) -> httpx.AsyncClient:
        """按演示租户 + 本用例用户构造登录态客户端。

        Returns:
            httpx.AsyncClient: 客户端（调用方负责 `aclose`）。
        """
        token = issue_access_token(subject=str(self.actor_id), tenant=TEST_TENANT_ID)
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token}", "Accept-Language": "zh-CN"},
        )

    async def grant(self, target_id: int) -> None:
        """给本用例用户授予目标租户可达关系。

        Args:
            target_id: 目标租户主键。
        """
        await seed_membership(
            self.session,
            tenant_id=_OWNER_TENANT,
            user_id=self.actor_id,
            target_tenant_id=target_id,
            source="admin_create",
        )
        await self.session.commit()


class TestBrand(TenantCase):
    """品牌端点免登录。"""

    async def test_brand_is_public(self) -> None:
        """匿名也能取品牌（登录页渲染依赖它），未配置品牌时回平台默认主色。"""
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test")
        try:
            response = await client.get(_BRAND, params={"code": "demo"})
        finally:
            await client.aclose()

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["primary_color"]
        assert data["default_mode"] == "system"


class TestMine(_SelfCase):
    """我的租户：按可达关系收敛 + 读路径自愈。"""

    async def test_lists_own_and_target_tenants(self) -> None:
        """可达集合里的租户都出现，多租户标记为真。"""
        await self.grant(_OWNER_TENANT)
        await self.grant(_TARGET_TENANT)

        client = self.actor()
        try:
            response = await client.get(_MINE)
        finally:
            await client.aclose()

        assert response.status_code == 200
        data = response.json()["data"]
        codes = [item["code"] for item in data["tenants"]]
        assert codes == ["demo", "acme"]
        assert data["multi_tenant"] is True
        assert data["current_code"] == "demo"

    async def test_self_heals_own_membership(self) -> None:
        """没有任何关系时自愈补建自有租户行，只出现自己那一条。"""
        client = self.actor()
        try:
            response = await client.get(_MINE)
        finally:
            await client.aclose()

        codes = [item["code"] for item in response.json()["data"]["tenants"]]

        assert codes == ["demo"]
        rows = await TenantMembershipRepository(self.session).list_rows(tenant_id=_OWNER_TENANT, user_id=self.actor_id)
        assert [row.source for row in rows] == ["self_heal"]

    async def test_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.get(_MINE, headers={"Authorization": ""})

        assert response.status_code == 401


class TestSwitch(_SelfCase):
    """切换：越权 / 未知 / 幂等键。"""

    async def test_switch_to_reachable_tenant(self) -> None:
        """切到可达租户：返回目标编码 / 库键与「需重发令牌」语义。"""
        await self.grant(_OWNER_TENANT)

        client = self.actor()
        try:
            response = await client.post(_SWITCH, json={"code": "demo"})
        finally:
            await client.aclose()

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["tenant_code"] == "demo"
        assert data["db_key"]
        assert data["reissue_token"] is True

    async def test_switch_to_unreachable_tenant_is_403(self) -> None:
        """目标存在但不在可达集合即 403 / 80003（不得靠猜编码越权）。"""
        await self.grant(_OWNER_TENANT)

        client = self.actor()
        try:
            response = await client.post(_SWITCH, json={"code": "acme"})
        finally:
            await client.aclose()

        self.assert_error(response, code=80003, status=403)

    async def test_switch_to_unknown_tenant_is_404(self) -> None:
        """编码不存在即 404 / 80001（先解析租户再判可达）。"""
        client = self.actor()
        try:
            response = await client.post(_SWITCH, json={"code": self.ns.code("ghost")})
        finally:
            await client.aclose()

        self.assert_error(response, code=80001, status=404)

    async def test_switch_replays_with_idempotency_key(self) -> None:
        """同一幂等键重放返回首次结果（不重复写关系）。"""
        await self.grant(_OWNER_TENANT)
        headers = {IDEMPOTENCY_HEADER: self.ns.code("idem")}

        client = self.actor()
        try:
            first = await client.post(_SWITCH, json={"code": "demo"}, headers=headers)
            second = await client.post(_SWITCH, json={"code": "demo"}, headers=headers)
        finally:
            await client.aclose()

        assert first.status_code == 200
        assert second.json()["data"]["tenant_code"] == first.json()["data"]["tenant_code"]

    @pytest.mark.parametrize("payload", [{}, {"code": ""}])
    async def test_switch_requires_code(self, payload: Any) -> None:
        """空编码即参数错误（由请求契约拦下）。"""
        client = self.actor()
        try:
            response = await client.post(_SWITCH, json=payload)
        finally:
            await client.aclose()

        body = response.json()
        assert response.status_code != 200 or body.get("code") != 0
        assert body.get("code") == 10001


class _SwitchService:
    """自助服务桩：切换恒成功（用于幂等重放分支的直调用例）。"""

    async def switch(
        self, code: str, *, tenant_id: int | None = None, user_id: int | None = None
    ) -> TenantSwitchResult:
        """返回固定切换结果。

        Args:
            code: 目标租户编码。
            tenant_id: 当前租户主键（未使用）。
            user_id: 用户主键（未使用）。

        Returns:
            TenantSwitchResult: 切换结果。
        """
        del tenant_id, user_id
        return TenantSwitchResult(
            tenant_code=code,
            db_key=f"tenant_{code}",
            applied=True,
            mode="token",
            reissue_token=True,
        )


class TestSwitchIdempotency(TenantCase):
    """切换的幂等重放（装配态幂等存储是占位实现，故作「直调端点 + 存储替身」）。"""

    async def test_replays_saved_result(self) -> None:
        """同一幂等键第二次直调回放首次结果（不重复走切换）。"""
        store = RecordingIdempotency()
        endpoint = cast("Any", tenant_api.switch_tenant)
        service = _SwitchService()
        auth = AuthContext(subject="7", user_id=7)
        req = TenantSwitchRequest(code="demo")
        key = self.ns.code("k")

        first = await endpoint(service=service, idempotency=store, tenant=None, auth=auth, req=req, idempotency_key=key)
        second = await endpoint(
            service=service, idempotency=store, tenant=None, auth=auth, req=req, idempotency_key=key
        )

        assert first.data.tenant_code == second.data.tenant_code == "demo"

    async def test_in_progress_key_still_switches(self) -> None:
        """幂等键已占用但无结果（首请求进行中）：本次仍照常切换，不静默返回空结果。"""
        raw = self.ns.code("busy")
        store = RecordingIdempotency(preload=ConcurrentStableDict({build_idempotency_key(key=raw): None}))
        endpoint = cast("Any", tenant_api.switch_tenant)

        result = await endpoint(
            service=_SwitchService(),
            idempotency=store,
            tenant=None,
            auth=AuthContext(subject="7", user_id=7),
            req=TenantSwitchRequest(code="demo"),
            idempotency_key=raw,
        )

        assert result.data.tenant_code == "demo"
