"""查询方案表声明（Kiwi 2735）：表名、唯一约束、查询索引与列默认值。

为什么钉住：一份 `sys_query_scheme` 同时供字典高级查询与列表筛选使用，唯一键必须把「作用域 + 归属 +
目标 + 字典/表单标识 + 名称 + 软删时间」全部纳入——少了任何一项，不同人 / 不同界面的同名方案就会互相
覆盖；`(target, field_key, status, scope)` 索引则是列表页与默认解析的取数路径，缺索引会退化成全表扫。
软删行的唯一键把 `deleted_at` 也算进去，保证「删掉同名方案后能再建同名的」。
"""
# pyright: reportArgumentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import pytest
from sqlalchemy import UniqueConstraint

from bms_core.listing.models import SysQueryScheme
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2735)


class TestTable(UnitCase):
    """表声明。"""

    async def test_table_name(self) -> None:
        """表名固定（初始化通道按它建表）。"""
        assert SysQueryScheme.__tablename__ == "sys_query_scheme"

    async def test_unique_constraint_covers_scope_and_soft_delete(self) -> None:
        """唯一键含作用域 / 归属 / 目标 / 字典 / 表单 / 名称 / 软删时间。"""
        constraint = next(
            item
            for item in SysQueryScheme.__table__.constraints
            if isinstance(item, UniqueConstraint) and item.name == "uq_scheme_scope_name_deleted_at"
        )

        assert [column.name for column in constraint.columns] == [
            "scope",
            "owner_id",
            "target",
            "data_source_key",
            "field_key",
            "name",
            "deleted_at",
        ]

    async def test_lookup_index_columns(self) -> None:
        """查询索引列为 `target` / `field_key` / `status` / `scope`（列表页与默认解析取数路径）。"""
        index = next(item for item in SysQueryScheme.__table__.indexes if item.name == "idx_scheme_lookup")

        assert [column.name for column in index.columns] == ["target", "field_key", "status", "scope"]


class TestColumns(UnitCase):
    """列口径：必填、可空与默认值。"""

    async def test_required_columns(self) -> None:
        """名称 / 作用域 / 目标必填（无法确定归属的方案不该落库）。"""
        for name in ("name", "scope", "target"):
            assert SysQueryScheme.__table__.columns[name].nullable is False

    async def test_optional_columns(self) -> None:
        """归属 / 字典 / 表单 / 查询提供者 / 三份 JSON 可空。"""
        for name in ("owner_id", "data_source_key", "field_key", "provider_key", "conditions", "params", "layout"):
            assert SysQueryScheme.__table__.columns[name].nullable is True

    async def test_boolean_and_status_defaults(self) -> None:
        """默认方案 / 共享缺省为假，状态缺省启用。"""
        assert SysQueryScheme.__table__.columns["is_default"].default.arg is False
        assert SysQueryScheme.__table__.columns["shared"].default.arg is False
        assert SysQueryScheme.__table__.columns["status"].default.arg == "enabled"
