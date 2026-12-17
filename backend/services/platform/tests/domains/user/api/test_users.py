"""用户管理端点（Kiwi 3089）。

覆盖：列表筛选分页 / 新建含幂等与配额 / 详情 / 修改乐观锁 / 启停 / 软删 / 重置密码 /
角色查看 / 分配编排。
"""

from __future__ import annotations

from typing import cast

import pytest

from bms_core.audit.base import AuditCapturer
from bms_core.core.exceptions import ConflictError
from bms_core.idempotency.base import IdempotencyStore
from bms_core.models.platform.role import SysRole, SysUserRole
from bms_core.outbox.null import NullOutboxStore
from bms_core.password.null import NullPasswordPolicy
from bms_core.security.pbkdf2 import PBKDF2_MIN_ITERATIONS, Pbkdf2PasswordHasher
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest
from bms_platform.domains.user.api.users import create_user as create_user_endpoint
from bms_platform.domains.user.repositories.user import UserRepository
from bms_platform.domains.user.schemas.users import UserAdminCreateRequest
from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3089)

_API = "/api/v1/users"
_PASSWORD = "Passw0rd!"


class _Response:
    """服务间调用响应替身。"""

    auto_register = False

    def __init__(self) -> None:
        self.status_code = 200

    def payload(self) -> object:
        """回带成功载荷。

        Returns:
            object: JSON 载荷。
        """
        return {"code": 0, "data": {"revoked": 0}}


class _ClientProbe:
    """服务间客户端替身：配额占用与释放恒成功。"""

    auto_register = False

    async def call(self, request: ServiceRequest) -> _Response:
        """回带成功响应。

        Args:
            request: 服务间请求。

        Returns:
            _Response: 响应。
        """
        del request
        return _Response()


class _IdempotencyProbe:
    """幂等存储替身：可配「是否首次占用」与首次结果载荷。"""

    auto_register = False

    def __init__(self, *, acquired: bool, payload: object) -> None:
        self._acquired = acquired
        self._payload = payload

    async def begin(self, key: str) -> bool:
        """返回预设占用结果。

        Args:
            key: 幂等键。

        Returns:
            bool: 是否首次占用。
        """
        del key
        return self._acquired

    async def load(self, key: str) -> object:
        """返回预设首次结果。

        Args:
            key: 幂等键。

        Returns:
            object: 首次结果载荷。
        """
        del key
        return self._payload

    async def save(self, key: str, payload: object) -> None:
        """占位保存。

        Args:
            key: 幂等键。
            payload: 结果载荷。
        """
        del key, payload


class _AuditProbe:
    """审计捕获替身（不落库）。"""

    auto_register = False

    def capture(self, **kwargs: object) -> None:
        """占位留痕。

        Args:
            **kwargs: 留痕参数。
        """
        del kwargs


class TestUserListApi(PlatformTenantSessionCase):
    """列表端点：筛选 / 分页 / 参数校验。"""

    async def test_list_by_ids_returns_own_rows(self) -> None:
        """按主键清单取数只回带本用例用户（包含性断言）。"""
        first = await self.create_user(suffix="api-list-a")
        second = await self.create_user(suffix="api-list-b")

        response = await self.http.get(_API, params={"ids": f"{first.id},{second.id}"})

        assert response.status_code == 200
        data = response.json()["data"]
        assert {item["id"] for item in data["list"]} == {str(first.id), str(second.id)}
        assert data["total"] == 2
        assert {item["username"] for item in data["list"]} == {first.username, second.username}
        assert "password_hash" not in data["list"][0]

    async def test_list_keyword_and_status(self) -> None:
        """关键字（账号）与状态筛选同时生效。"""
        user = await self.create_user(suffix="api-kw", status="disabled")

        response = await self.http.get(_API, params={"kw": user.username, "status": "disabled"})

        assert [item["id"] for item in response.json()["data"]["list"]] == [str(user.id)]

    async def test_list_rejects_invalid_status(self) -> None:
        """状态取值非法（10001）。"""
        response = await self.http.get(_API, params={"status": "frozen"})

        assert response.json()["code"] == 10001

    async def test_list_requires_login(self) -> None:
        """未登录（401）。"""
        async with self.new_http(headers={"X-Tenant-ID": "1001"}) as anonymous:
            response = await anonymous.get(_API)

        assert response.status_code == 401


class TestUserCrudApi(PlatformTenantSessionCase):
    """新建 / 详情 / 修改 / 启停 / 删除 / 重置密码。"""

    async def test_create_returns_generated_password(self) -> None:
        """新建成功回带详情与后端生成的初始密码。"""
        username = self.ns.code("api-create")

        response = await self.http.post(_API, json={"username": username, "name": "张三", "email": "z@example.com"})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["user"]["username"] == username
        assert data["user"]["status"] == "enabled"
        assert data["initial_password"] is not None
        assert len(data["initial_password"]) == 16

    async def test_create_rejects_duplicate_username(self) -> None:
        """账号重复（30003 / 409）。"""
        user = await self.create_user(suffix="api-dup")

        response = await self.http.post(_API, json={"username": user.username, "name": "重复"})

        assert response.status_code == 409
        assert response.json()["code"] == 30003

    async def test_create_with_key_rejects_duplicate(self) -> None:
        """带幂等键：同键同体重放返回同一结果，换键撞账号拒绝 409。"""
        username = self.ns.code("api-idem")
        headers = {"Idempotency-Key": self.ns.code("idem-key")}

        first = await self.http.post(_API, json={"username": username, "name": "幂等"}, headers=headers)
        replay = await self.http.post(_API, json={"username": username, "name": "幂等"}, headers=headers)
        conflict = await self.http.post(
            _API, json={"username": username, "name": "幂等"}, headers={"Idempotency-Key": self.ns.code("idem-key-2")}
        )

        assert first.json()["code"] == 0
        assert replay.json()["code"] == 0
        assert replay.json()["data"]["user"]["id"] == first.json()["data"]["user"]["id"]
        assert conflict.status_code == 409
        assert conflict.json()["code"] == 30003

    async def test_detail_and_absent(self) -> None:
        """详情回带版本；不存在（10002 / 404）。"""
        user = await self.create_user(suffix="api-detail")

        found = await self.http.get(f"{_API}/{user.id}")
        absent = await self.http.get(f"{_API}/9000000000000000001")

        assert found.json()["data"]["username"] == user.username
        assert found.json()["data"]["version"] >= 1
        assert absent.status_code == 404
        assert absent.json()["code"] == 30002

    async def test_update_and_version_conflict(self) -> None:
        """修改成功版本递增；版本不符（10003）。"""
        user = await self.create_user(suffix="api-update")
        detail = (await self.http.get(f"{_API}/{user.id}")).json()["data"]

        updated = await self.http.put(
            f"{_API}/{user.id}", json={"name": "改名", "phone": "", "version": detail["version"]}
        )
        conflict = await self.http.put(f"{_API}/{user.id}", json={"name": "再改", "version": detail["version"] + 9})

        assert updated.json()["data"]["name"] == "改名"
        assert updated.json()["data"]["phone"] is None
        assert conflict.json()["code"] == 10004

    async def test_status_toggle(self) -> None:
        """停用返回新状态与会话撤销标记（跨服务失败不阻断）。"""
        user = await self.create_user(suffix="api-status")

        response = await self.http.put(f"{_API}/{user.id}/status", json={"status": "disabled"})

        assert response.status_code == 200
        assert response.json()["data"]["user"]["status"] == "disabled"
        assert isinstance(response.json()["data"]["session_revoked"], bool)

    async def test_delete_user_and_referenced(self) -> None:
        """无角色分配可删；有角色分配（30011）。"""
        deletable = await self.create_user(suffix="api-del")
        referenced = await self.create_user(suffix="api-del-ref")
        role = SysRole(code=self.ns.code("api-role"), name="角色")
        self.db.add(role)
        await self.db.flush()
        self.db.add(SysUserRole(role_id=int(role.id), user_id=int(referenced.id)))
        await self.db.commit()

        deleted = await self.http.delete(f"{_API}/{deletable.id}")
        blocked = await self.http.delete(f"{_API}/{referenced.id}")

        assert deleted.json()["data"]["deleted"] is True
        assert blocked.status_code == 409
        assert blocked.json()["code"] == 30011
        assert await UserRepository(self.session).get_by_id(int(deletable.id)) is None

    async def test_reset_password(self) -> None:
        """重置密码成功（不回显新密码）。"""
        user = await self.create_user(suffix="api-reset")

        response = await self.http.put(
            f"{_API}/{user.id}/password", json={"new_password": _PASSWORD, "force_change": True}
        )

        assert response.status_code == 200
        assert response.json()["data"]["reset"] is True
        assert "new_password" not in response.json()["data"]


class TestUserRolesAndAssignmentsApi(PlatformTenantSessionCase):
    """角色查看与分配编排端点。"""

    async def test_list_user_roles(self) -> None:
        """查看直接角色（只读）。"""
        user = await self.create_user(suffix="api-roles")
        role = SysRole(code=self.ns.code("api-bound"), name="角色")
        self.db.add(role)
        await self.db.flush()
        self.db.add(SysUserRole(role_id=int(role.id), user_id=int(user.id)))
        await self.db.commit()

        response = await self.http.get(f"{_API}/{user.id}/roles")

        assert response.status_code == 200
        items = response.json()["data"]["items"]
        assert [item["role_id"] for item in items] == [str(role.id)]
        assert items[0]["role_code"] == role.code

    async def test_assignments_profile_segment(self) -> None:
        """分配编排：只给基础资料段，回带 applied 与生效后详情。"""
        user = await self.create_user(suffix="api-assign")
        detail = (await self.http.get(f"{_API}/{user.id}")).json()["data"]

        response = await self.http.put(
            f"{_API}/{user.id}/assignments",
            json={"profile": {"name": "编排改名", "version": detail["version"]}},
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["user"]["name"] == "编排改名"
        assert list(data["applied"]) == ["profile"]

    async def test_assignments_requires_segment(self) -> None:
        """未提供任何分段（10001）。"""
        user = await self.create_user(suffix="api-assign-empty")

        response = await self.http.put(f"{_API}/{user.id}/assignments", json={})

        assert response.json()["code"] == 10001


class TestCreateIdempotencyBranch(PlatformTenantSessionCase):
    """幂等命中分支（装配为占位存储，故直调端点并注入幂等替身）。"""

    async def test_replays_cached_user(self) -> None:
        """幂等键已占用且存有 user_id：直接回带该用户详情（不重复建号）。"""
        user = await self.create_user(suffix="api-idem-hit")
        probe = _IdempotencyProbe(acquired=False, payload={"user_id": int(user.id)})

        response = await create_user_endpoint(
            UserAdminCreateRequest(username=self.ns.code("api-idem-new"), name="幂等"),
            uow=self.uow,
            hasher=Pbkdf2PasswordHasher(iterations=PBKDF2_MIN_ITERATIONS),
            policy=NullPasswordPolicy(),
            outbox=NullOutboxStore(),
            client=cast("BaseServiceClient", _ClientProbe()),
            idempotency=cast("IdempotencyStore", probe),
            audit=cast("AuditCapturer", _AuditProbe()),
            idem_key="k-hit",
        )

        assert response.data is not None
        assert response.data.user.id == user.id
        assert response.data.initial_password is None

    async def test_rejects_in_flight_request(self) -> None:
        """幂等键已占用但无结果：视为正在处理（10003）。"""
        probe = _IdempotencyProbe(acquired=False, payload=None)

        with pytest.raises(ConflictError):
            await create_user_endpoint(
                UserAdminCreateRequest(username=self.ns.code("api-idem-flight"), name="幂等"),
                uow=self.uow,
                hasher=Pbkdf2PasswordHasher(iterations=PBKDF2_MIN_ITERATIONS),
                policy=NullPasswordPolicy(),
                outbox=NullOutboxStore(),
                client=cast("BaseServiceClient", _ClientProbe()),
                idempotency=cast("IdempotencyStore", probe),
                audit=cast("AuditCapturer", _AuditProbe()),
                idem_key="k-flight",
            )

    async def test_rejects_unparsable_cached_payload(self) -> None:
        """幂等结果载荷不可解析（非字典 / 非整数主键）同样视为正在处理。"""
        for payload in ("oops", {"user_id": "not-int"}, {"user_id": True}):
            probe = _IdempotencyProbe(acquired=False, payload=payload)

            with pytest.raises(ConflictError):
                await create_user_endpoint(
                    UserAdminCreateRequest(username=self.ns.code("api-idem-bad"), name="幂等"),
                    uow=self.uow,
                    hasher=Pbkdf2PasswordHasher(iterations=PBKDF2_MIN_ITERATIONS),
                    policy=NullPasswordPolicy(),
                    outbox=NullOutboxStore(),
                    client=cast("BaseServiceClient", _ClientProbe()),
                    idempotency=cast("IdempotencyStore", probe),
                    audit=cast("AuditCapturer", _AuditProbe()),
                    idem_key="k-bad",
                )

    async def test_first_request_consumes_key(self) -> None:
        """首次占用：正常建号并写入幂等结果。"""
        probe = _IdempotencyProbe(acquired=True, payload=None)

        response = await create_user_endpoint(
            UserAdminCreateRequest(username=self.ns.code("api-idem-first"), name="首次"),
            uow=self.uow,
            hasher=Pbkdf2PasswordHasher(iterations=PBKDF2_MIN_ITERATIONS),
            policy=NullPasswordPolicy(),
            outbox=NullOutboxStore(),
            client=cast("BaseServiceClient", _ClientProbe()),
            idempotency=cast("IdempotencyStore", probe),
            audit=cast("AuditCapturer", _AuditProbe()),
            idem_key="k-first",
        )

        assert response.data is not None
        assert response.data.user.username.endswith("api-idem-first")
