"""表单布局 / 属性 / 自建字段三仓储（Kiwi 3172）：读取排序、整份覆盖与物理删除。

三表都在租户库：布局与属性按 `(form_code, scope, role_id)` 定位层级，自建字段按 `(form_code, field_key)`
定位字段。本用例验证「取行必须显式过滤软删」「写入是整份覆盖」「删除按层级」三条仓储契约。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.form_design.repositories.layout import (
    FieldAttrRepository,
    FieldExtRepository,
    FormLayoutRepository,
)
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3172)

_NOW = datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC).replace(tzinfo=None)
"""固定时刻（仓储 upsert 的 `now` 入参；显式给定，不依赖当前时间）。"""


class TestFormLayoutRepository(PlatformTenantDbCase):
    """布局仓储。"""

    async def test_list_by_form_orders_by_scope_then_role(self) -> None:
        """同表单多层行按层级升序、同层按角色升序（插入序不作数）。"""
        form_code = self.slug("lay")
        await self.create_form_layout(form_code=form_code, scope="tenant")
        await self.create_form_layout(form_code=form_code, scope="platform")
        await self.create_form_layout(form_code=form_code, scope="role", role_id=2)
        await self.create_form_layout(form_code=form_code, scope="role", role_id=1)

        rows = await FormLayoutRepository(self.session).list_by_form(form_code)

        assert [(row.scope, row.role_id) for row in rows] == [
            ("platform", 0),
            ("role", 1),
            ("role", 2),
            ("tenant", 0),
        ]

    async def test_list_by_form_scoped(self) -> None:
        """只回本表单的层级行（他人行同表共存也不串）。"""
        mine = self.slug("lay2")
        await self.create_form_layout(form_code=mine, scope="tenant")
        await self.create_form_layout(form_code=self.slug("lay2_other"), scope="tenant")

        rows = await FormLayoutRepository(self.session).list_by_form(mine)

        assert [row.form_code for row in rows] == [mine]

    async def test_get_by_level_hit_and_miss(self) -> None:
        """按层级取行：命中回该行，错角色 / 错层级回 None。"""
        form_code = self.slug("lay3")
        await self.create_form_layout(form_code=form_code, scope="role", role_id=7)
        repository = FormLayoutRepository(self.session)

        hit = await repository.get_by_level(form_code, "role", 7)

        assert hit is not None
        assert hit.role_id == 7
        assert await repository.get_by_level(form_code, "role", 8) is None
        assert await repository.get_by_level(form_code, "tenant", 7) is None

    async def test_upsert_creates_then_overwrites(self) -> None:
        """同层级首次建行、再次整份覆盖（行数不增、配置被替换、状态回启用）。"""
        form_code = self.slug("lay4")
        repository = FormLayoutRepository(self.session)

        created = await repository.upsert(
            form_code=form_code,
            scope="tenant",
            role_id=0,
            layout_config='{"main": {"sections": []}}',
            now=_NOW,
            actor=None,
        )
        updated = await repository.upsert(
            form_code=form_code,
            scope="tenant",
            role_id=0,
            layout_config='{"main": {"sections": [{"key": "a"}]}}',
            now=_NOW,
            actor=101,
        )

        assert created.id == updated.id
        assert '"key": "a"' in updated.layout_config
        rows = await repository.list_by_form(form_code)
        assert len(rows) == 1
        assert updated.status == "enabled"

    async def test_purge_by_level_removes_row(self) -> None:
        """按层级物理删除：删到为真、再删为假（恢复默认走这里）。"""
        form_code = self.slug("lay5")
        await self.create_form_layout(form_code=form_code, scope="tenant")
        repository = FormLayoutRepository(self.session)

        assert await repository.purge_by_level(form_code, "tenant", 0) is True
        assert await repository.purge_by_level(form_code, "tenant", 0) is False
        assert not await repository.list_by_form(form_code)

    async def test_soft_deleted_layout_not_listed(self) -> None:
        """软删行不出现在读取结果里（唯一约束在 `deleted_at IS NULL` 时不生效）。"""
        form_code = self.slug("lay6")
        row = await self.create_form_layout(form_code=form_code, scope="tenant")
        row.soft_delete()
        await self.session.commit()

        assert not await FormLayoutRepository(self.session).list_by_form(form_code)
        assert await FormLayoutRepository(self.session).get_by_level(form_code, "tenant", 0) is None


class TestFieldAttrRepository(PlatformTenantDbCase):
    """字段属性仓储。"""

    async def test_list_by_form_orders_by_scope_role_key(self) -> None:
        """同表单属性按层级 / 角色 / 字段键升序。"""
        form_code = self.slug("attr")
        await self.create_form_field_attr(form_code=form_code, field_key="b", scope="tenant")
        await self.create_form_field_attr(form_code=form_code, field_key="a", scope="tenant")
        await self.create_form_field_attr(form_code=form_code, field_key="c", scope="platform")

        rows = await FieldAttrRepository(self.session).list_by_form(form_code)

        assert [(row.scope, row.field_key) for row in rows] == [
            ("platform", "c"),
            ("tenant", "a"),
            ("tenant", "b"),
        ]

    async def test_replace_level_overwrites_whole_level(self) -> None:
        """整份覆盖：旧行被删、按传入插入序重建。"""
        form_code = self.slug("attr2")
        await self.create_form_field_attr(form_code=form_code, field_key="old", scope="tenant")
        repository = FieldAttrRepository(self.session)

        rows = await repository.replace_level(
            form_code=form_code,
            scope="tenant",
            role_id=0,
            items=ConcurrentStableList((("a", '{"required": true}'), ("b", "{}"))),
        )

        assert [row.field_key for row in rows] == ["a", "b"]
        remaining = await repository.list_by_form(form_code)
        assert [row.field_key for row in remaining] == ["a", "b"]
        assert '{"required": true}' in rows[0].attrs

    async def test_replace_level_with_empty_items_clears(self) -> None:
        """空清单即清空该层属性（整份覆盖语义）。"""
        form_code = self.slug("attr3")
        await self.create_form_field_attr(form_code=form_code, field_key="only", scope="role", role_id=3)
        repository = FieldAttrRepository(self.session)

        rows = await repository.replace_level(
            form_code=form_code,
            scope="role",
            role_id=3,
            items=ConcurrentStableList(),
        )

        assert not rows
        assert not await repository.list_by_form(form_code)

    async def test_purge_level(self) -> None:
        """按层级删除：删到为真、再删为假。"""
        form_code = self.slug("attr4")
        await self.create_form_field_attr(form_code=form_code, field_key="x", scope="tenant")
        repository = FieldAttrRepository(self.session)

        assert await repository.purge_level(form_code, "tenant", 0) is True
        assert await repository.purge_level(form_code, "tenant", 0) is False


class TestFieldExtRepository(PlatformTenantDbCase):
    """自建字段仓储。"""

    async def test_list_by_form_orders_by_sort_then_key(self) -> None:
        """自建字段按 `sort` 升序、同序按字段键升序。"""
        form_code = self.slug("ext")
        await self.create_ext_field(form_code=form_code, suffix="c", sort=2)
        await self.create_ext_field(form_code=form_code, suffix="a", sort=1)
        await self.create_ext_field(form_code=form_code, suffix="b", sort=1)

        rows = await FieldExtRepository(self.session).list_by_form(form_code)

        assert [row.field_key for row in rows] == [self.slug("a"), self.slug("b"), self.slug("c")]

    async def test_get_by_key_includes_disabled(self) -> None:
        """按键取行：停用行也回（重建复用判定需要看到它）。"""
        form_code = self.slug("ext2")
        await self.create_ext_field(form_code=form_code, suffix="off", status="disabled")
        repository = FieldExtRepository(self.session)

        row = await repository.get_by_key(form_code, self.slug("off"))

        assert row is not None
        assert row.status == "disabled"
        assert await repository.get_by_key(form_code, self.slug("absent")) is None

    async def test_list_active_filters_status_and_ddl(self) -> None:
        """只回「启用且已建列」的行（pending / failed / 停用都不进合并清单）。"""
        form_code = self.slug("ext3")
        await self.create_ext_field(form_code=form_code, suffix="ok", ddl_status="active", status="enabled")
        await self.create_ext_field(form_code=form_code, suffix="pending", ddl_status="pending")
        await self.create_ext_field(form_code=form_code, suffix="failed", ddl_status="failed")
        await self.create_ext_field(form_code=form_code, suffix="disabled", status="disabled")

        rows = await FieldExtRepository(self.session).list_active(form_code)

        assert [row.field_key for row in rows] == [self.slug("ok")]

    async def test_soft_deleted_field_excluded(self) -> None:
        """软删字段三个读取面都不再返回。"""
        form_code = self.slug("ext4")
        row = await self.create_ext_field(form_code=form_code, suffix="gone")
        row.soft_delete()
        await self.session.commit()
        repository = FieldExtRepository(self.session)

        assert not await repository.list_by_form(form_code)
        assert not await repository.list_active(form_code)
        assert await repository.get_by_key(form_code, self.slug("gone")) is None
