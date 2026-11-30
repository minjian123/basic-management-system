"""回收站表规格登记与追加注册与完整性校验（Kiwi 3028）。

为什么钉住：规格白名单决定「哪些表能被恢复、展示哪几列」；登记口是同表同值幂等、异值即拒的唯一防线——
放宽一处就会让两个服务对同一张表给出不同级联，恢复出来的数据就不完整。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.recycle import registry as recycle_registry
from bms_core.recycle.registry import (
    RECYCLE_TABLES,
    recycle_spec_of,
    recycle_table_specs,
    register_recycle_tables,
    reset_recycle_tables,
    validate_recycle_specs,
    visible_recycle_specs,
)
from bms_core.recycle.spec import RecycleCascade, RecycleField, RecycleTableSpec
from bms_core.services.table_registry import TableStatus
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3028)


def _spec(
    table: str = "sys_role",
    *,
    label: str = "角色",
    module_label: str = "角色与授权",
    title_field: str = "name",
    fields: ConcurrentStableFrozenList[RecycleField] | None = None,
    keywords: ConcurrentStableFrozenList[str] | None = None,
    cascades: ConcurrentStableFrozenList[RecycleCascade] | None = None,
    visible: bool = True,
    restorable: bool = True,
) -> RecycleTableSpec:
    """构造表规格（校验用例按需覆盖各字段）。"""
    return RecycleTableSpec(
        table=table,
        label=label,
        module_key="role",
        module_label=module_label,
        title_field=title_field,
        visible_fields=ConcurrentStableFrozenList(()) if fields is None else fields,
        keyword_fields=ConcurrentStableFrozenList(("name",)) if keywords is None else keywords,
        cascades=ConcurrentStableFrozenList(()) if cascades is None else cascades,
        visible=visible,
        restorable=restorable,
    )


class TestPlatformSpecs(UnitCase):
    """平台首批规格口径。"""

    def test_counts_and_split(self) -> None:
        """18 张表：12 张可见主表 + 6 张隐藏级联子表。"""
        visible = visible_recycle_specs()

        assert len(RECYCLE_TABLES) == 18
        assert len(visible) == 12
        assert all(spec.visible for spec in visible)
        assert [spec.table for spec in RECYCLE_TABLES][:3] == ["sys_user", "sys_user_extension", "sys_role"]

    def test_hidden_children_are_cascade_only(self) -> None:
        """隐藏子表可见性关闭且不可单独恢复，但仍带标题列参与清理。"""
        hidden = [spec for spec in RECYCLE_TABLES if not spec.visible]

        assert len(hidden) == 6
        assert all(not spec.restorable for spec in hidden)
        assert all(spec.title_field for spec in hidden)

    def test_visible_tables_have_keyword_fields(self) -> None:
        """可见表都登记了关键字列（列表关键字过滤依赖它）。"""
        assert all(len(spec.keyword_fields) > 0 for spec in visible_recycle_specs())

    def test_cascades_reference_registered_tables(self) -> None:
        """级联子表本身也在规格里（否则恢复会漏行）。"""
        for spec in RECYCLE_TABLES:
            for cascade in spec.cascades:
                assert recycle_spec_of(cascade.table) is not None


class TestLookup(UnitCase):
    """查询视图：按表名取、可见过滤、合并保序。"""

    def test_known_and_unknown_table(self) -> None:
        """已登记表返回规格，未登记返回 None。"""
        assert recycle_spec_of("sys_role") is not None
        assert recycle_spec_of("sys_not_registered") is None

    def test_merged_view_keeps_order(self) -> None:
        """无追加注册时合并视图等于平台首批规格（保序）。"""
        assert list(recycle_table_specs()) == list(RECYCLE_TABLES)


class TestRegistration(UnitCase):
    """追加注册：同表同值幂等、异值即拒、复位清空。"""

    def test_registering_platform_spec_again_is_idempotent(self) -> None:
        """重复登记平台既有规格（同表同值）幂等，不产生追加项。"""
        existing = recycle_spec_of("sys_role")
        assert existing is not None

        try:
            register_recycle_tables((existing,))

            assert ConcurrentStableFrozenList(()) == recycle_registry._INJECTED
            assert len(recycle_table_specs()) == len(RECYCLE_TABLES)
        finally:
            reset_recycle_tables()

    def test_new_table_is_added_once(self) -> None:
        """未登记的表被追加，重复登记同值幂等。"""
        try:
            register_recycle_tables((_spec("sys_archive_record", title_field="table_name"),))
            register_recycle_tables((_spec("sys_archive_record", title_field="table_name"),))

            assert len(recycle_registry._INJECTED) == 1
            assert recycle_spec_of("sys_archive_record") is not None
        finally:
            reset_recycle_tables()

    def test_conflicting_registration_is_rejected(self) -> None:
        """同表不同内容拒收（不静默取一侧）。"""
        try:
            register_recycle_tables((_spec("sys_archive_record", title_field="table_name"),))

            with pytest.raises(ValueError) as exc:
                register_recycle_tables((_spec("sys_archive_record", title_field="note"),))

            assert "sys_archive_record" in str(exc.value)
        finally:
            reset_recycle_tables()

    def test_conflict_with_platform_specs_is_rejected(self) -> None:
        """与平台首批规格同表但内容不同拒收。"""
        with pytest.raises(ValueError):
            register_recycle_tables((_spec("sys_role", label="别的角色"),))

    def test_second_new_table_scans_existing_injections(self) -> None:
        """追加第二张新表时逐个比对已有追加项（同表才拒重）。"""
        try:
            register_recycle_tables((_spec("sys_archive_record", title_field="table_name"),))
            register_recycle_tables((_spec("sys_job", title_field="job_type"),))

            assert [spec.table for spec in recycle_registry._INJECTED] == ["sys_archive_record", "sys_job"]
        finally:
            reset_recycle_tables()

    def test_reset_clears_injected_only(self) -> None:
        """复位只清追加注册，平台首批规格不受影响。"""
        register_recycle_tables((_spec("sys_archive_record", title_field="table_name"),))

        reset_recycle_tables()

        assert len(recycle_table_specs()) == len(RECYCLE_TABLES)


class TestValidation(UnitCase):
    """完整性校验：现有规格零违规，坏规格逐项可检出。"""

    def test_platform_specs_are_clean(self) -> None:
        """平台首批规格全部通过校验（护栏用例基线）。"""
        assert list(validate_recycle_specs()) == []

    def test_duplicate_and_missing_model(self) -> None:
        """重复登记与模型缺失都可检出。"""
        errors = self._validate(
            (
                _spec("sys_role"),
                _spec("sys_role"),
                _spec("sys_not_exist"),
            )
        )

        assert "sys_role：表规格重复登记" in errors
        assert "sys_not_exist：ORM 模型不存在" in errors

    def test_missing_deleted_at_and_empty_labels(self) -> None:
        """缺 `deleted_at` 列与空中文名可检出（归档表就是裸 Base 表）。"""
        errors = self._validate((_spec("sys_archive_record", label="  ", module_label=""),))

        assert "sys_archive_record：缺少 deleted_at 列" in errors
        assert "sys_archive_record：中文名 / 模块名不能为空" in errors

    def test_bad_title_and_display_columns(self) -> None:
        """标题列 / 展示列 / 关键字列不存在与缺标签都可检出。"""
        errors = self._validate(
            (
                _spec(
                    "sys_role",
                    title_field="ghost",
                    fields=ConcurrentStableFrozenList((RecycleField(column="ghost", label=""),)),
                    keywords=ConcurrentStableFrozenList(("ghost",)),
                ),
            )
        )

        assert "sys_role：标题列不存在（ghost）" in errors
        assert "sys_role：展示列不存在（ghost）" in errors
        assert "sys_role：展示列缺少中文标签（ghost）" in errors
        assert "sys_role：关键字列不存在（ghost）" in errors

    def test_bad_cascades(self) -> None:
        """级联子表不存在 / 级联列不存在 / 子表未登记规格都可检出。"""
        errors = self._validate(
            (
                _spec(
                    "sys_role",
                    cascades=ConcurrentStableFrozenList(
                        (
                            RecycleCascade(table="sys_not_exist", column="x"),
                            RecycleCascade(table="sys_user_extension", column="ghost"),
                        )
                    ),
                ),
            )
        )

        assert "sys_role：级联子表不存在（sys_not_exist）" in errors
        assert "sys_role：级联子表未登记规格（sys_not_exist）" in errors
        assert "sys_role：级联列不存在（sys_user_extension.ghost）" in errors

    def test_visibility_flags(self) -> None:
        """可见表必须可恢复、隐藏子表不可单独恢复、可见表必须有关键字列。"""
        errors = self._validate(
            (
                _spec("sys_role", restorable=False),
                _spec("sys_user_extension", visible=False, restorable=True),
                _spec("sys_icon", keywords=ConcurrentStableFrozenList(())),
            )
        )

        assert "sys_role：可见表必须可恢复" in errors
        assert "sys_user_extension：隐藏子表不可单独恢复" in errors
        assert any(error.startswith("sys_icon：可见表必须登记关键字列") for error in errors)

    def test_ownership_record_missing(self) -> None:
        """表归属未登记可检出（归属登记缺失属配置错配）。"""
        errors = self._validate((_spec("sys_role"),), table_record=_missing_table_record)

        assert "sys_role：未登记表归属" in errors

    def test_ownership_not_enabled(self) -> None:
        """表归属未启用可检出（计划中的表不进迁移链）。"""
        record = SimpleNamespace(status=TableStatus.PLANNED)
        errors = self._validate((_spec("sys_role"),), table_record=_planned_table_record(record))

        assert "sys_role：表归属未启用（planned）" in errors

    def _validate(
        self,
        specs: Any,
        *,
        table_record: Any = None,
    ) -> ConcurrentStableList[str]:
        """把给定规格注入追加注册后执行校验，并恢复现场。"""
        recycle_registry._INJECTED.clear()
        self.monkeypatch.setattr(recycle_registry, "RECYCLE_TABLES", ConcurrentStableList(specs))
        if table_record is not None:
            self.monkeypatch.setattr(recycle_registry, "table_record", table_record)
        try:
            return ConcurrentStableList(cast("Any", validate_recycle_specs()))
        finally:
            recycle_registry._INJECTED.clear()


def _missing_table_record(_table: str) -> None:
    """表归属替身：恒表示未登记。"""
    del _table

    return None


def _planned_table_record(record: SimpleNamespace) -> Any:
    """表归属替身：恒返回给定记录（用于覆盖「未启用」分支）。"""

    def _lookup(_table: str) -> SimpleNamespace:
        del _table

        return record

    return _lookup
