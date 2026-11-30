"""回收站表规格与引擎输出值对象（Kiwi 3029）。

为什么钉住：规格是「哪些表进回收站、怎么展示、怎么级联」的唯一载体，输出值对象是接口与作业之间的
数据契约——两者若变成可变对象，调用方一改就会串到别的用例 / 别的请求里。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableFrozenList
from bms_core.recycle.spec import (
    RecycleCascade,
    RecycleDetail,
    RecycleField,
    RecycleModule,
    RecyclePageRow,
    RecyclePurgeOutcome,
    RecycleRestoreOutcome,
    RecycleTableInfo,
    RecycleTableSpec,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3029)


class TestFieldAndCascade(UnitCase):
    """展示列与级联关系。"""

    def test_field(self) -> None:
        """展示列只带列名与中文标签。"""
        field = RecycleField(column="code", label="登录账号")

        assert (field.column, field.label) == ("code", "登录账号")

    def test_cascade_defaults_to_non_recursive(self) -> None:
        """级联默认不递归（自引用树表才显式开启）。"""
        cascade = RecycleCascade(table="sys_user_extension", column="user_id")

        assert cascade.recursive is False


class TestTableSpec(UnitCase):
    """表规格：缺省值口径与冻结语义。"""

    def test_defaults(self) -> None:
        """缺省可见可恢复、三个集合字段为空冻结集。"""
        spec = RecycleTableSpec(
            table="sys_role",
            label="角色",
            module_key="role",
            module_label="角色与授权",
            title_field="name",
        )

        assert spec.visible is True
        assert spec.restorable is True
        assert spec.visible_fields == ConcurrentStableFrozenList(())
        assert spec.keyword_fields == ConcurrentStableFrozenList(())
        assert spec.cascades == ConcurrentStableFrozenList(())

    def test_spec_is_frozen(self) -> None:
        """值对象不可变（改字段即抛错）。"""
        spec = RecycleTableSpec(
            table="sys_role",
            label="角色",
            module_key="role",
            module_label="角色与授权",
            title_field="name",
        )

        with pytest.raises(FrozenInstanceError):
            spec.visible = False  # type: ignore[misc]


class TestOutputValueObjects(UnitCase):
    """引擎输出值对象：字段口径。"""

    def test_table_info_and_module(self) -> None:
        """模块分组带表计数与表清单。"""
        info = RecycleTableInfo(table="sys_role", label="角色", deleted_count=2)
        module = RecycleModule(
            module_key="role",
            module_label="角色与授权",
            deleted_count=2,
            tables=ConcurrentStableFrozenList((info,)),
        )

        assert module.deleted_count == 2
        assert list(module.tables) == [info]

    def test_page_row_optional_deleted_by(self) -> None:
        """列表行的删除人可缺省。"""
        row = RecyclePageRow(table="sys_role", id=1, title="角色A", deleted_at=datetime.now(UTC))

        assert row.deleted_by is None

    def test_detail_fields_are_frozen_dict(self) -> None:
        """详情展示列为冻结字典（值对象语义，调用方不可回写）。"""
        now = datetime.now(UTC)
        detail = RecycleDetail(
            table="sys_role",
            id=1,
            title="角色A",
            deleted_at=now,
            deleted_by=9,
            created_at=now,
            updated_at=now,
            fields=ConcurrentStableFrozenDict({"角色标识": "r1"}),
        )

        assert dict(detail.fields) == {"角色标识": "r1"}
        with pytest.raises(TypeError):
            detail.fields.set("x", "y")

    def test_restore_and_purge_outcomes(self) -> None:
        """恢复结果带级联计数，清理结果带条数与批次数。"""
        outcome = RecycleRestoreOutcome(
            table="sys_user",
            id=1,
            title="用户A",
            old_deleted_at=datetime.now(UTC),
            cascaded=ConcurrentStableFrozenDict({"sys_user_extension": 1}),
        )
        purge = RecyclePurgeOutcome(table="sys_role", deleted_count=3, batches=2)

        assert dict(outcome.cascaded) == {"sys_user_extension": 1}
        assert (purge.deleted_count, purge.batches) == (3, 2)
