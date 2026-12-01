"""工作台模板管理端点（Kiwi 3189）：列示、新建、编辑与删除。

读端点挂 `dashboard:query`、写端点挂 `dashboard:manage`；`scope=platform` 的写操作再判平台超管
（系统管理员身份不属平台超管，故该分支返回 30001）。平台默认模板全局唯一且测试库未播种，用例**不自造**
平台行，只校验权限判定。
"""

from __future__ import annotations

import pytest

from bms_platform.domains.dashboard.repositories.template import DashboardTemplateRepository
from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3189)

_TEMPLATES_PATH = "/api/v1/dashboard/templates"


class TestListTemplatesEndpoint(PlatformTenantSessionCase):
    """列示端点。"""

    async def test_lists_own_template(self) -> None:
        """列示含本用例自造角色模板（总数与条数一致）。"""
        role_id = self.user_id()
        await self.create_dashboard_template(role_id=role_id, suffix="api")

        response = await self.http.get(_TEMPLATES_PATH, params={"scope": "role"})

        payload = response.json()["data"]
        assert response.status_code == 200
        assert int(role_id) in {int(item["role_id"]) for item in payload["items"]}
        assert payload["total"] == len(payload["items"])


class TestCreateTemplateEndpoint(PlatformTenantSessionCase):
    """新建端点。"""

    async def test_platform_scope_requires_admin(self) -> None:
        """平台层级写操作对非平台超管身份返回 30001。"""
        response = await self.http.post(_TEMPLATES_PATH, json={"scope": "platform", "name": "平台默认布局"})

        assert response.json()["code"] == 30001

    async def test_rejects_bad_scope(self) -> None:
        """层级非法（10001）。"""
        response = await self.http.post(_TEMPLATES_PATH, json={"scope": "personal", "name": "模板"})

        assert response.json()["code"] == 10001

    async def test_rejects_unknown_role(self) -> None:
        """角色模板绑定无效角色（40305）。"""
        response = await self.http.post(_TEMPLATES_PATH, json={"scope": "role", "role_id": 0, "name": "模板"})

        assert response.json()["code"] == 40305

    async def test_creates_role_template(self) -> None:
        """角色模板创建成功（回卡片数与启用状态）。"""
        role = await self.create_role(suffix="tpl")
        role_id = int(role.id)

        response = await self.http.post(
            _TEMPLATES_PATH, json={"scope": "role", "role_id": str(role_id), "name": "角色模板"}
        )

        payload = response.json()["data"]
        assert response.status_code == 200
        assert (payload["scope"], int(payload["role_id"]), payload["card_count"]) == ("role", role_id, 0)


class TestUpdateAndDeleteTemplateEndpoint(PlatformTenantSessionCase):
    """编辑与删除端点。"""

    async def test_update_missing_template(self) -> None:
        """模板不存在（404 + 10002）。"""
        response = await self.http.put(f"{_TEMPLATES_PATH}/9000000000000000004", json={"name": "名"})

        assert response.status_code == 404
        assert response.json()["code"] == 10002

    async def test_update_role_template(self) -> None:
        """角色模板可改名与停用（`scope` / `role_id` 不可改）。"""
        role_id = self.user_id()
        row = await self.create_dashboard_template(role_id=role_id, suffix="upd")
        template_id = int(row.id)

        response = await self.http.put(f"{_TEMPLATES_PATH}/{template_id}", json={"name": "改后", "status": "disabled"})

        payload = response.json()["data"]
        assert (payload["name"], payload["status"]) == ("改后", "disabled")

    async def test_update_rejects_bad_status(self) -> None:
        """状态非法（10001）。"""
        role_id = self.user_id()
        row = await self.create_dashboard_template(role_id=role_id, suffix="bad")
        template_id = int(row.id)

        response = await self.http.put(f"{_TEMPLATES_PATH}/{template_id}", json={"status": "frozen"})

        assert response.json()["code"] == 10001

    async def test_delete_role_template(self) -> None:
        """角色模板删除成功（软删后按角色查不到）。"""
        role_id = self.user_id()
        row = await self.create_dashboard_template(role_id=role_id, suffix="del")
        template_id = int(row.id)

        response = await self.http.delete(f"{_TEMPLATES_PATH}/{template_id}")

        assert response.json()["data"]["applied"] is True
        assert await DashboardTemplateRepository(self.session).find_by_role(role_id) is None

    async def test_delete_missing_template(self) -> None:
        """模板不存在（404 + 10002）。"""
        response = await self.http.delete(f"{_TEMPLATES_PATH}/9000000000000000005")

        assert response.status_code == 404
        assert response.json()["code"] == 10002
