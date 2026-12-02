"""业务码动作码权限码端点（Kiwi 3202）：三组只读与写端点、停用连带、删除引用校验。

平台库三张表 + 跨域只读探测（按钮挂接在平台库、角色授权在**租户库**）都要在请求里就位，故用双库会话
基类：先造数提交，再经端点断言。共享库里业务码已有历史用例留下的数百行，列表断言一律按「自己造的主键」
定位，不做条数断言。
"""

from __future__ import annotations

import httpx
import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.models.platform.role import PERM_TYPE_PERMISSION
from tests_support.cases import PlatformDualSessionCase
from tests_support.role import ensure_action

pytestmark = pytest.mark.kiwi_id(3202)

_BUSINESS_API = "/api/v1/businesses"
_ACTION_API = "/api/v1/actions"
_PERMISSION_API = "/api/v1/permissions"
_ABSENT_ID = 9_000_000_000_000_000_001
_NAMES: ConcurrentStableDict[str, str] = ConcurrentStableDict({"zh-CN": "测试文案"})


class TestBusinessApi(PlatformDualSessionCase):
    """业务码端点。"""

    async def test_list_contains_own_row(self) -> None:
        """清单包含自造业务码，并回带权限码数。"""
        business_id = await self.create_business(suffix="api-list")
        await self.create_permission_code(business_id=business_id, action_code=self.slug("api-list-act"))

        response = await self.http.get(_BUSINESS_API)
        row = next(item for item in response.json()["data"]["items"] if item["id"] == str(business_id))

        assert row["code"] == self.slug("api-list")
        assert row["permission_count"] == 1

    async def test_create_and_conflict(self) -> None:
        """新增成功回带行；同码再建 40209。"""
        payload = {"code": self.slug("api-create"), "i18n": {"zh-CN": "端点新建"}}

        created = await self.http.post(_BUSINESS_API, json=payload)
        conflict = await self.http.post(_BUSINESS_API, json=payload)

        assert created.json()["data"]["code"] == self.slug("api-create")
        assert conflict.json()["code"] == 40209

    async def test_create_rejects_bad_code(self) -> None:
        """契约层拒绝非 snake_case 键（10001）。"""
        response = await self.http.post(_BUSINESS_API, json={"code": "Bad-Code", "i18n": {"zh-CN": "非法"}})

        assert response.json()["code"] == 10001

    async def test_update_renames_and_disables_permissions(self) -> None:
        """改名与停用：停用后其权限码连带停用。"""
        business_id = await self.create_business(suffix="api-upd")
        await self.create_permission_code(business_id=business_id, action_code=self.slug("api-upd-act"))

        renamed = await self.http.put(
            f"{_BUSINESS_API}/{business_id}", json={"i18n": {"zh-CN": "改后名"}, "status": "enabled"}
        )
        disabled = await self.http.put(
            f"{_BUSINESS_API}/{business_id}", json={"i18n": {"zh-CN": "改后名"}, "status": "disabled"}
        )
        listing = await self.http.get(_PERMISSION_API, params={"business_id": business_id})

        assert renamed.json()["data"]["name"] == "改后名"
        assert disabled.json()["data"]["status"] == "disabled"
        assert [item["status"] for item in listing.json()["data"]["items"]] == ["disabled"]

    async def test_update_missing(self) -> None:
        """更新不存在（40201）。"""
        response = await self.http.put(f"{_BUSINESS_API}/{_ABSENT_ID}", json={"i18n": {"zh-CN": "无"}})

        assert response.json()["code"] == 40201

    async def test_delete_blocked_then_succeeds(self) -> None:
        """仍有权限码时删除 40206；删掉权限码后可删。"""
        business_id = await self.create_business(suffix="api-del")
        permission_id = await self.create_permission_code(business_id=business_id, action_code=self.slug("api-del-act"))

        blocked = await self.http.delete(f"{_BUSINESS_API}/{business_id}")
        await self.http.delete(f"{_PERMISSION_API}/{permission_id}")
        deleted = await self.http.delete(f"{_BUSINESS_API}/{business_id}")
        listing = await self.http.get(_BUSINESS_API)

        assert blocked.json()["code"] == 40206
        assert deleted.json()["code"] == 0
        assert str(business_id) not in [item["id"] for item in listing.json()["data"]["items"]]

    async def test_delete_blocked_by_form(self) -> None:
        """被表单挂接时删除 40206。"""
        business_id = await self.create_business(suffix="api-del-form")
        await self.create_form(business_id=business_id)

        response = await self.http.delete(f"{_BUSINESS_API}/{business_id}")

        assert response.json()["code"] == 40206

    async def test_delete_missing(self) -> None:
        """删除不存在（40201）。"""
        response = await self.http.delete(f"{_BUSINESS_API}/{_ABSENT_ID}")

        assert response.json()["code"] == 40201


class TestActionApi(PlatformDualSessionCase):
    """动作码端点。"""

    async def test_list_contains_own_row(self) -> None:
        """清单包含自造动作码（帮助锚点原样回显）。"""
        code = self.slug("api-act-list")
        action_id = await ensure_action(self.platform_session, code=code)

        response = await self.http.get(_ACTION_API)
        row = next(item for item in response.json()["data"]["items"] if item["id"] == str(action_id))

        assert row["code"] == code
        assert row["help_key"] is None

    async def test_create_with_help_key_and_conflict(self) -> None:
        """带锚点新增成功；同码再建 40209（二次不带锚点，避免先命中锚点唯一校验）。"""
        anchor = f"platform::::{self.slug('api-act-anchor')}"
        payload = {"code": self.slug("api-act"), "i18n": {"zh-CN": "端点动作"}, "help_key": anchor}

        created = await self.http.post(_ACTION_API, json=payload)
        conflict = await self.http.post(_ACTION_API, json={"code": self.slug("api-act"), "i18n": {"zh-CN": "端点动作"}})

        assert created.json()["data"]["help_key"] == anchor
        assert conflict.json()["code"] == 40209

    async def test_create_rejects_conflicting_help_key(self) -> None:
        """同一锚点已被占用（40211）。"""
        anchor = f"platform::::{self.slug('api-act-shared')}"
        await self.http.post(
            _ACTION_API, json={"code": self.slug("api-act-a"), "i18n": {"zh-CN": "先占"}, "help_key": anchor}
        )

        response = await self.http.post(
            _ACTION_API, json={"code": self.slug("api-act-b"), "i18n": {"zh-CN": "后占"}, "help_key": anchor}
        )

        assert response.json()["code"] == 40211

    async def test_update_disable_blocked_by_role_grant(self) -> None:
        """停用动作码：其权限码被角色授权引用时 40206。"""
        business_id = await self.create_business(suffix="api-act-ref")
        action_id = await ensure_action(self.platform_session, code=self.slug("api-act-ref"))
        permission_id = await self.create_permission_code(business_id=business_id, action_code=self.slug("api-act-ref"))
        role = await self.create_role(suffix="api-act-ref")
        await self.create_role_permission(role_id=int(role.id), target_id=permission_id, perm_type=PERM_TYPE_PERMISSION)

        response = await self.http.put(
            f"{_ACTION_API}/{action_id}", json={"i18n": {"zh-CN": "动作"}, "status": "disabled"}
        )

        assert response.json()["code"] == 40206

    async def test_update_renames(self) -> None:
        """改名成功回带行（动作名随请求语言刷新）。"""
        action_id = await ensure_action(self.platform_session, code=self.slug("api-act-upd"))

        response = await self.http.put(
            f"{_ACTION_API}/{action_id}", json={"i18n": {"zh-CN": "改后动作"}, "status": "enabled"}
        )

        assert response.json()["data"]["name"] == "改后动作"

    async def test_delete_after_permissions_removed(self) -> None:
        """有权限码时删除 40206，清空后可删。"""
        business_id = await self.create_business(suffix="api-act-del")
        action_id = await ensure_action(self.platform_session, code=self.slug("api-act-del"))
        permission_id = await self.create_permission_code(business_id=business_id, action_code=self.slug("api-act-del"))

        blocked = await self.http.delete(f"{_ACTION_API}/{action_id}")
        await self.http.delete(f"{_PERMISSION_API}/{permission_id}")
        deleted = await self.http.delete(f"{_ACTION_API}/{action_id}")

        assert blocked.json()["code"] == 40206
        assert deleted.json()["code"] == 0


class TestPermissionApi(PlatformDualSessionCase):
    """权限码端点（含补生成）。"""

    async def test_list_filters_by_business(self) -> None:
        """按业务码过滤只回本业务码的组合。"""
        business_id = await self.create_business(suffix="api-perm-list")
        await self.create_permission_code(business_id=business_id, action_code=self.slug("api-perm-list-act"))

        response = await self.http.get(_PERMISSION_API, params={"business_id": business_id})
        items = response.json()["data"]["items"]

        assert [item["code"] for item in items] == [f"{self.slug('api-perm-list')}:{self.slug('api-perm-list-act')}"]
        assert all(item["business_id"] == str(business_id) for item in items)

    async def test_create_and_duplicate(self) -> None:
        """手工新增成功；同组合再建 40210。"""
        business_id = await self.create_business(suffix="api-perm-new")
        action_id = await ensure_action(self.platform_session, code=self.slug("api-perm-new-act"))
        payload = {"business_id": str(business_id), "action_id": str(action_id)}

        created = await self.http.post(_PERMISSION_API, json=payload)
        duplicate = await self.http.post(_PERMISSION_API, json=payload)

        assert created.json()["data"]["business_id"] == str(business_id)
        assert duplicate.json()["code"] == 40210

    async def test_create_requires_business(self) -> None:
        """业务码不存在（40201）。"""
        action_id = await ensure_action(self.platform_session, code=self.slug("api-perm-nobiz"))

        response = await self.http.post(
            _PERMISSION_API, json={"business_id": str(_ABSENT_ID), "action_id": str(action_id)}
        )

        assert response.json()["code"] == 40201

    async def test_generate_scoped(self) -> None:
        """补生成限定范围：首次新建、再次跳过。"""
        business_id = await self.create_business(suffix="api-perm-gen")
        action_id = await ensure_action(self.platform_session, code=self.slug("api-perm-gen-act"))
        payload = {"business_ids": [str(business_id)], "action_ids": [str(action_id)]}

        first = await self.http.post(f"{_PERMISSION_API}/generate", json=payload)
        second = await self.http.post(f"{_PERMISSION_API}/generate", json=payload)

        assert (first.json()["data"]["created"], first.json()["data"]["skipped"]) == (1, 0)
        assert (second.json()["data"]["created"], second.json()["data"]["skipped"]) == (0, 1)

    async def test_update_status_and_delete(self) -> None:
        """改状态成功后删除。"""
        business_id = await self.create_business(suffix="api-perm-status")
        permission_id = await self.create_permission_code(
            business_id=business_id, action_code=self.slug("api-perm-status-act")
        )

        updated = await self.http.put(f"{_PERMISSION_API}/{permission_id}", json={"status": "disabled"})
        deleted = await self.http.delete(f"{_PERMISSION_API}/{permission_id}")

        assert updated.json()["data"]["status"] == "disabled"
        assert deleted.json()["code"] == 0

    async def test_update_missing(self) -> None:
        """更新不存在（40201）。"""
        response = await self.http.put(f"{_PERMISSION_API}/{_ABSENT_ID}", json={"status": "disabled"})

        assert response.json()["code"] == 40201

    async def test_requires_login(self) -> None:
        """未登录访问清单被拒（401）。"""
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(_BUSINESS_API)

        assert response.status_code == 401
