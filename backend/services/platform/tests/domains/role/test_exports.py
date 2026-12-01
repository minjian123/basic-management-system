"""角色导出定义（Kiwi 3146）：固定列集、同源计数与分批取数。

`exports.py` 的 `count` / `fetch` 与列表接口共用一套筛选与排序（`RoleRepository._filter_conditions`
/ `_apply_sort`）。共享租户库有历史角色行，故所有断言都按本用例命名空间限定（`ns.prefix` 唯一）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.transfer.export_definition import ExportQuery
from bms_platform.domains.role.exports import ROLES_EXPORT_COLUMNS, RolesExportDefinition
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3146)


def _query(
    *,
    keyword: str | None = None,
    status: str | None = None,
    ids: ConcurrentStableFrozenList[int] | None = None,
    order_by: str | None = None,
    order: str = "asc",
) -> ExportQuery:
    """构造导出查询。

    Args:
        keyword: 关键字。
        status: 状态筛选。
        ids: 选中行集合（None = 不限定）。
        order_by: 排序字段。
        order: 排序方向。

    Returns:
        ExportQuery: 导出查询值对象。
    """
    return ExportQuery(
        keyword=keyword,
        status=status,
        ids=ids if ids is not None else ConcurrentStableFrozenList(),
        order_by=order_by,
        order=order,
    )


class TestRoleExportShape(PlatformTenantDbCase):
    """列集与定义元数据。"""

    async def test_columns_are_fixed_five(self) -> None:
        """五列固定键序，标题为中文（列集恒定，改列要动契约）。"""
        assert [column.key for column in ROLES_EXPORT_COLUMNS] == ["code", "name", "role_type", "status", "created_at"]
        assert [column.title for column in ROLES_EXPORT_COLUMNS] == [
            "角色编码",
            "角色名称",
            "角色类型",
            "状态",
            "创建时间",
        ]

    async def test_definition_metadata(self) -> None:
        """业务标识 / 标题 / 列集与模块常量同源。"""
        definition = RolesExportDefinition()

        assert definition.biz == "roles"
        assert definition.title == "角色"
        assert definition.columns is ROLES_EXPORT_COLUMNS


class TestRoleExportCount(PlatformTenantDbCase):
    """按筛选计数（与列表同源）。"""

    async def test_count_by_keyword(self) -> None:
        """关键字命中角色码前缀，只算本用例造的行。"""
        await self.create_role(suffix="a")
        await self.create_role(suffix="b")
        definition = RolesExportDefinition()

        assert await definition.count(self.session, _query(keyword=self.ns.prefix)) == 2

    async def test_count_by_status_and_keyword(self) -> None:
        """状态与关键字叠加（停用行不计入启用口径）。"""
        await self.create_role(suffix="on", status="enabled")
        await self.create_role(suffix="off", status="disabled")
        definition = RolesExportDefinition()

        assert await definition.count(self.session, _query(keyword=self.ns.prefix, status="enabled")) == 1
        assert await definition.count(self.session, _query(keyword=self.ns.prefix, status="disabled")) == 1

    async def test_count_by_ids(self) -> None:
        """选中集合限定（集合外的本用例行不计）。"""
        first = await self.create_role(suffix="x")
        await self.create_role(suffix="y")
        definition = RolesExportDefinition()

        query = _query(ids=ConcurrentStableFrozenList((int(first.id),)))

        assert await definition.count(self.session, query) == 1

    async def test_count_without_scope_only_grows(self) -> None:
        """不限定关键字 / 集合时只做包含性断言（共享库有他人历史行）。"""
        await self.create_role(suffix="z")
        definition = RolesExportDefinition()

        assert await definition.count(self.session, _query()) >= 1


class TestRoleExportFetch(PlatformTenantDbCase):
    """分批取数与行映射。"""

    async def test_fetch_maps_labels(self) -> None:
        """角色类型与状态映射为中文标签，时间格式化为可读串。"""
        role = await self.create_role(suffix="lbl", status="disabled")
        definition = RolesExportDefinition()

        rows = await definition.fetch(
            self.session, _query(ids=ConcurrentStableFrozenList((int(role.id),))), offset=0, limit=10
        )

        assert len(rows) == 1
        row = dict(next(iter(rows)))
        assert row["code"] == self.ns.code("lbl")
        assert row["name"] == "测试角色-lbl"
        assert row["role_type"] == "自定义"
        assert row["status"] == "停用"
        assert len(str(row["created_at"])) == 19

    async def test_fetch_unknown_label_falls_back_to_raw(self) -> None:
        """未登记的取值原样返回（防御 `role_type` 出现新类型）。"""
        role = await self.create_role(suffix="odd", role_type="platform_admin")
        definition = RolesExportDefinition()

        rows = await definition.fetch(
            self.session, _query(ids=ConcurrentStableFrozenList((int(role.id),))), offset=0, limit=10
        )

        assert dict(next(iter(rows)))["role_type"] == "platform_admin"

    async def test_fetch_orders_by_code_desc(self) -> None:
        """按角色码倒序，且末尾主键升序保证稳定。"""
        await self.create_role(suffix="aa")
        await self.create_role(suffix="bb")
        definition = RolesExportDefinition()

        rows = await definition.fetch(
            self.session, _query(keyword=self.ns.prefix, order_by="code", order="desc"), offset=0, limit=10
        )

        codes = [dict(row)["code"] for row in rows]

        assert codes == [self.ns.code("bb"), self.ns.code("aa")]

    async def test_fetch_paging(self) -> None:
        """offset / limit 真正分批（两页不相交且合计等于总数）。"""
        for suffix in ("p1", "p2", "p3"):
            await self.create_role(suffix=suffix)
        definition = RolesExportDefinition()
        query = _query(keyword=self.ns.prefix, order_by="code")

        first = await definition.fetch(self.session, query, offset=0, limit=2)
        second = await definition.fetch(self.session, query, offset=2, limit=2)

        first_codes = {dict(row)["code"] for row in first}
        second_codes = {dict(row)["code"] for row in second}

        assert len(first_codes) == 2
        assert len(second_codes) == 1
        assert not first_codes & second_codes

    async def test_fetch_empty_ids_does_not_restrict(self) -> None:
        """选中集合为空时按筛选全量（`_ids_of` 回退 None 分支）。"""
        await self.create_role(suffix="all")
        definition = RolesExportDefinition()

        rows = await definition.fetch(self.session, _query(keyword=self.ns.prefix), offset=0, limit=50)

        assert len(rows) == 1
