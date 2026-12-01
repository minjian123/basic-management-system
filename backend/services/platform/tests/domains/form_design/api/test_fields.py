"""租户自建字段管理端点（Kiwi 3168）：列示、新建（触发建列编排）、编辑、重试。

新建要求「物理表可解析」，而表名来自装配态表单标识清单——用例不得改 app 状态，故这里用**真实登记码**
`role`（→ `sys_role`）；字段键仍由命名空间派生（`sys_field_ext` 唯一约束是 `form_code + field_key`），
并行安全。运行期建列已关闭，故新建 / 重试只落 `pending`，**不执行任何 DDL**。
"""

from __future__ import annotations

import pytest

from bms_core.models.platform.form_design import SysFieldExt
from bms_platform.domains.form_design.repositories.layout import FieldExtRepository
from tests_support.cases import PlatformDualSessionCase
from tests_support.form_design import CATALOG_FORM_CODE

pytestmark = pytest.mark.kiwi_id(3168)

_FIELDS_PATH = "/api/v1/form-design/fields"


class TestListFieldsEndpoint(PlatformDualSessionCase):
    """列示端点。"""

    async def test_unknown_form_returns_404(self) -> None:
        """业务码不可定制时 404 + 40401。"""
        response = await self.http.get(_FIELDS_PATH, params={"form_code": self.slug("absent")})

        assert response.status_code == 404
        assert response.json()["code"] == 40401

    async def test_lists_own_fields(self) -> None:
        """真实登记码下列示本用例自造的字段（包含性断言，不依赖他人行）。"""
        await self.create_catalog_form()
        await self.create_ext_field(form_code=CATALOG_FORM_CODE, suffix="keep")

        response = await self.http.get(_FIELDS_PATH, params={"form_code": CATALOG_FORM_CODE})

        keys = [item["field_key"] for item in response.json()["data"]["items"]]
        assert response.status_code == 200
        assert self.slug("keep") in keys


class TestCreateFieldEndpoint(PlatformDualSessionCase):
    """新建端点。"""

    async def test_create_keeps_pending_without_runtime_ddl(self) -> None:
        """新建成功：元数据落库、建列状态 `pending`（运行期改表结构已关闭）。"""
        await self.create_catalog_form()

        response = await self.http.post(
            _FIELDS_PATH,
            json={
                "form_code": CATALOG_FORM_CODE,
                "field_key": self.slug("new"),
                "name": "新建字段",
                "type": "text",
                "sort": 1,
            },
        )

        payload = response.json()["data"]
        assert response.status_code == 200
        assert (payload["field_key"], payload["ddl_status"]) == (self.slug("new"), "pending")
        assert payload["table_name"] == "sys_role"
        assert payload["column_name"].startswith("ext_")

    async def test_create_rejects_bad_field_key(self) -> None:
        """字段键形态非法时 10001。"""
        await self.create_catalog_form()

        response = await self.http.post(
            _FIELDS_PATH,
            json={"form_code": CATALOG_FORM_CODE, "field_key": "Bad Key", "name": "名", "type": "text"},
        )

        assert response.json()["code"] == 10001

    async def test_create_rejects_bad_type(self) -> None:
        """类型不在白名单时 40404（业务失败按 200 + 业务码）。"""
        await self.create_catalog_form()

        response = await self.http.post(
            _FIELDS_PATH,
            json={"form_code": CATALOG_FORM_CODE, "field_key": self.slug("bad"), "name": "名", "type": "rich_text"},
        )

        assert response.status_code == 200
        assert response.json()["code"] == 40404

    async def test_create_rejects_duplicate_key(self) -> None:
        """同键启用字段已存在时 40402。"""
        await self.create_catalog_form()
        await self.create_ext_field(form_code=CATALOG_FORM_CODE, suffix="dup")

        response = await self.http.post(
            _FIELDS_PATH,
            json={"form_code": CATALOG_FORM_CODE, "field_key": self.slug("dup"), "name": "名", "type": "text"},
        )

        assert response.json()["code"] == 40402


class TestUpdateFieldEndpoint(PlatformDualSessionCase):
    """编辑与重试端点。"""

    async def test_update_rejects_bad_id(self) -> None:
        """主键形态非法时 10001。"""
        response = await self.http.put(f"{_FIELDS_PATH}/not-a-number", json={"name": "名"})

        assert response.json()["code"] == 10001

    async def test_update_missing_field(self) -> None:
        """字段不存在时 404 + 10002。"""
        response = await self.http.put(f"{_FIELDS_PATH}/9000000000000000003", json={"name": "名"})

        assert response.status_code == 404
        assert response.json()["code"] == 10002

    async def test_update_disables_field(self) -> None:
        """停用不删列：状态改停用、行仍在。"""
        await self.create_catalog_form()
        row = await self.create_ext_field(form_code=CATALOG_FORM_CODE, suffix="off")

        response = await self.http.put(f"{_FIELDS_PATH}/{int(row.id)}", json={"status": "disabled"})

        payload = response.json()["data"]
        stored = await self.session.get(SysFieldExt, int(row.id), populate_existing=True)
        assert stored is not None
        assert stored.status == "disabled"
        assert payload["status"] == "disabled"
        still_there = await FieldExtRepository(self.session).get_by_key(CATALOG_FORM_CODE, self.slug("off"))
        assert still_there is not None

    async def test_retry_returns_pending(self) -> None:
        """重试复用同一元数据与列名，运行期关闭时置回 `pending`。"""
        await self.create_catalog_form()
        row = await self.create_ext_field(form_code=CATALOG_FORM_CODE, suffix="retry", ddl_status="failed")

        response = await self.http.post(f"{_FIELDS_PATH}/{int(row.id)}/retry")

        payload = response.json()["data"]
        assert payload["ddl_status"] == "pending"
        assert payload["column_name"] == row.column_name
