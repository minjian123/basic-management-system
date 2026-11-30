"""导入模板列按生效布局派生（Kiwi 3010）。

为什么钉住：导入模板列必须与表单布局一致（平台字段 + 已生效自建字段），否则「页面填得进、导入填不进」；
派生顺序错乱会让导入列与页面字段错位，而错位在导入首批数据前完全不可见。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.formdesign import import_columns as import_columns_module
from bms_core.formdesign.import_columns import (
    current_layout_column_resolver,
    derive_import_columns,
    layout_columns_of,
    merge_column_specs,
    register_layout_column_resolver,
)
from bms_core.models.platform.form_design import SysFieldExt, SysFormFieldAttr, SysFormLayout
from bms_core.testing.case import DbCase, UnitCase
from bms_core.transfer.base import ColumnSpec

pytestmark = pytest.mark.kiwi_id(3010)


def _spec(key: str, title: str = "") -> ColumnSpec:
    """构造列规格（测试内复用）。"""
    return ColumnSpec(key=key, title=title or key, value_type="text")


def _specs(*keys: str) -> ConcurrentStableDict[str, ColumnSpec]:
    """按键序构造列规格映射。"""
    result: ConcurrentStableDict[str, ColumnSpec] = ConcurrentStableDict()
    for key in keys:
        result.set(key, _spec(key))
    return result


def _layout_config(keys: ConcurrentStableList[str]) -> str:
    """构造一份含单分区的布局配置文本。"""
    return json.dumps(
        {"main": {"sections": [{"key": "s1", "title": "", "columns": 3, "fields": list(keys)}]}},
        ensure_ascii=False,
    )


class TestMergeColumnSpecs(UnitCase):
    """列规格合并：布局序优先，未引用的基线列保序追加。"""

    def test_layout_order_wins(self) -> None:
        """布局引用序即列序，自建字段优先于平台字段、平台字段优先于基线列。"""
        merged = merge_column_specs(
            layout_keys=ConcurrentStableFrozenList(("ext_key", "platform_key")),
            extra_specs=ConcurrentStableDict({"ext_key": _spec("ext_key", "自建")}),
            layout_specs=ConcurrentStableDict({"platform_key": _spec("platform_key", "平台")}),
            base_specs=_specs("base_key"),
        )

        assert [item.key for item in merged] == ["ext_key", "platform_key", "base_key"]
        assert next(iter(merged)).title == "自建"

    def test_base_specs_append_in_order_without_duplicates(self) -> None:
        """布局未引用但基线存在的列保序追加，已产出的键不重复。"""
        merged = merge_column_specs(
            layout_keys=ConcurrentStableFrozenList(("a",)),
            extra_specs=ConcurrentStableDict({"a": _spec("a")}),
            layout_specs=ConcurrentStableDict(),
            base_specs=_specs("a", "b", "c"),
        )

        assert [item.key for item in merged] == ["a", "b", "c"]

    def test_unknown_layout_key_is_skipped(self) -> None:
        """布局引用了未知字段（三处都取不到规格）时跳过该键。"""
        merged = merge_column_specs(
            layout_keys=ConcurrentStableFrozenList(("ghost", "a")),
            extra_specs=ConcurrentStableDict(),
            layout_specs=ConcurrentStableDict(),
            base_specs=_specs("a"),
        )

        assert [item.key for item in merged] == ["a"]

    def test_repeated_layout_key_is_emitted_once(self) -> None:
        """布局内重复引用同一字段只产出一列。"""
        merged = merge_column_specs(
            layout_keys=ConcurrentStableFrozenList(("a", "a")),
            extra_specs=ConcurrentStableDict({"a": _spec("a")}),
            layout_specs=ConcurrentStableDict(),
            base_specs=ConcurrentStableDict(),
        )

        assert [item.key for item in merged] == ["a"]

    def test_derive_with_empty_layout_equals_base(self) -> None:
        """空布局时派生结果等于原列集（向后兼容）。"""
        merged = derive_import_columns(
            layout_keys=ConcurrentStableFrozenList(()),
            extra_specs=ConcurrentStableDict(),
            layout_specs=ConcurrentStableDict(),
            base_specs=_specs("a", "b"),
        )

        assert [item.key for item in merged] == ["a", "b"]


class TestLayoutColumnsOf(DbCase):
    """按生效布局取字段序与自建字段列规格（真库共享租户库）。"""

    db_kind = "tenant"

    async def test_tenant_layout_wins_over_platform(self) -> None:
        """租户层级布局优先于平台层级（同表单各层各一份，租户在前）。"""
        form_code = self.ns.code("form")
        self._add_layout(form_code, "platform", ConcurrentStableList(("p1", "p2")))
        self._add_layout(form_code, "tenant", ConcurrentStableList(("t1", "t2")))

        keys, specs = await self._derive(form_code)

        assert list(keys) == ["t1", "t2"]
        assert len(specs) == 0

    async def test_empty_tenant_layout_falls_back_to_platform(self) -> None:
        """租户层布局为空时继续回退平台层。"""
        form_code = self.ns.code("form")
        self._add_layout(form_code, "platform", ConcurrentStableList(("p1",)))
        self.db.add(
            SysFormLayout(
                form_code=form_code,
                scope="tenant",
                layout_config=json.dumps({"main": {"sections": []}}),
                status="enabled",
            )
        )

        keys, _ = await self._derive(form_code)

        assert list(keys) == ["p1"]

    async def test_missing_layout_returns_empty(self) -> None:
        """无任何布局配置时返回空键序与空规格集。"""
        keys, specs = await self._derive(self.ns.code("form"))

        assert len(keys) == 0
        assert len(specs) == 0

    async def test_active_ext_fields_are_mapped(self) -> None:
        """自建字段只取启用且建列成功的（待建列 / 已停用不进导入模板）。"""
        form_code = self.ns.code("form")
        self._add_layout(form_code, "tenant", ConcurrentStableList(("ext_ok",)))
        self._add_ext(form_code, "ext_ok", name="自建可用", status="enabled", ddl_status="active")
        self._add_ext(form_code, "ext_pending", name="待建列", status="enabled", ddl_status="pending")
        self._add_ext(form_code, "ext_disabled", name="已停用", status="disabled", ddl_status="active")

        _, specs = await self._derive(form_code)

        assert [spec.key for spec in specs.values()] == ["ext_ok"]
        assert specs.get("ext_ok") == ColumnSpec(
            key="ext_ok", title="自建可用", value_type="text", note="自建字段（租户）"
        )

    async def test_soft_deleted_rows_are_ignored(self) -> None:
        """软删除的布局行与自建字段行不参与派生。"""
        form_code = self.ns.code("form")
        deleted_layout = SysFormLayout(
            form_code=form_code,
            scope="tenant",
            layout_config=_layout_config(ConcurrentStableList(("ghost",))),
            status="enabled",
        )
        deleted_layout.soft_delete()
        self.db.add(deleted_layout)
        deleted_ext = SysFieldExt(
            form_code=form_code,
            field_key="ext_deleted",
            name="已删字段",
            type="text",
            column_name="ext_deleted",
            table_name="biz_demo",
            status="enabled",
            ddl_status="active",
        )
        deleted_ext.soft_delete()
        self.db.add(deleted_ext)

        keys, specs = await self._derive(form_code)

        assert len(keys) == 0
        assert len(specs) == 0

    def _add_layout(self, form_code: str, scope: str, keys: ConcurrentStableList[str]) -> None:
        """插入一条布局行（本用例命名空间）。"""
        self.db.add(
            SysFormLayout(
                form_code=form_code,
                scope=scope,
                layout_config=_layout_config(keys),
                status="enabled",
            )
        )

    def _add_ext(self, form_code: str, field_key: str, *, name: str, status: str, ddl_status: str) -> None:
        """插入一条自建字段行（本用例命名空间）。"""
        self.db.add(
            SysFieldExt(
                form_code=form_code,
                field_key=field_key,
                name=name,
                type="text",
                column_name=f"ext_{field_key.removeprefix('ext_')}",
                table_name="biz_demo",
                status=status,
                ddl_status=ddl_status,
            )
        )

    async def _derive(
        self, form_code: str
    ) -> tuple[ConcurrentStableFrozenList[str], ConcurrentStableDict[str, ColumnSpec]]:
        """按被测入口派生列集（模型由用例注入，保持跨域边界）。"""
        await self.db.flush()

        return await layout_columns_of(
            self.db,
            form_code=form_code,
            layout_model=SysFormLayout,
            attr_model=SysFormFieldAttr,
            ext_model=SysFieldExt,
        )


class TestResolverRegistration(UnitCase):
    """布局列解析回调的登记点：只保留首个、未登记返回 None。"""

    async def test_first_registration_wins_and_is_readable(self) -> None:
        """首个登记生效、后续登记被忽略；取用入口返回该回调且可调用。"""
        saved = ConcurrentStableList(cast("Any", import_columns_module._RESOLVER))
        import_columns_module._RESOLVER.clear()
        try:
            register_layout_column_resolver(cast("Any", _first_resolver))
            register_layout_column_resolver(cast("Any", _second_resolver))

            current = current_layout_column_resolver()

            assert current is not None
            keys, specs = await current(form_code="demo", session=cast("Any", None))
            assert list(keys) == ["first"]
            assert len(specs) == 0
        finally:
            import_columns_module._RESOLVER.clear()
            import_columns_module._RESOLVER.extend(saved)

    async def test_unregistered_reads_none(self) -> None:
        """未登记时取用入口返回 None（消费方按静态列集回退）。"""
        saved = ConcurrentStableList(cast("Any", import_columns_module._RESOLVER))
        import_columns_module._RESOLVER.clear()
        try:
            assert current_layout_column_resolver() is None
        finally:
            import_columns_module._RESOLVER.clear()
            import_columns_module._RESOLVER.extend(saved)


async def _first_resolver(
    *, form_code: str, session: Any
) -> tuple[ConcurrentStableFrozenList[str], ConcurrentStableDict[str, ColumnSpec]]:
    """首个登记的解析回调：返回固定键序。"""
    del form_code, session

    return ConcurrentStableFrozenList(("first",)), ConcurrentStableDict()


async def _second_resolver(
    *, form_code: str, session: Any
) -> tuple[ConcurrentStableFrozenList[str], ConcurrentStableDict[str, ColumnSpec]]:
    """第二个登记的解析回调（应被忽略）。"""
    del form_code, session

    return ConcurrentStableFrozenList(("second",)), ConcurrentStableDict()
