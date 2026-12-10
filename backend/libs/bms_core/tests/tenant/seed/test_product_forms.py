"""平台通用表单种子（07B `02_08`）：按注册表 `product_forms` 声明落地业务码 / 表单 / 字段。

为什么这层要测：产品表单与字段的数据归**平台库**，只由平台执行；写偏了要么表单落不进去、
要么把运维改过的显示名静默覆盖。这里锁住三件事——三张主表各写一行、重复执行幂等、
声明与库内异值即报错（含差异文本）。

口径：落库用例走**共享测试库 + 唯一命名空间**（业务码取 `ns.prefix`），不建库、不删表、
不清理他人数据。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportCallIssue=false

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
)
from bms_core.core.exceptions import ParamError
from bms_core.models.platform.menu_form import SysField, SysForm
from bms_core.models.platform.permission_meta import SysBusiness
from bms_core.services.module_registry import (
    ProductFormFieldRecord,
    ProductFormRecord,
    register_product_form_records,
    reset_product_form_records,
)
from bms_core.tenant.seed import forms as forms_seed
from bms_core.tenant.seed.contract import ExpectedRow
from bms_core.testing.case import DbCase, UnitCase

pytestmark = pytest.mark.kiwi_id(3525)


def _reset_view() -> None:
    """复位进程级表单视图（用例自清理，不污染同进程其他用例）。"""
    reset_product_form_records()


def _form_record(*, code: str, name: str = "演示用量", field_name: str = "主题数") -> ProductFormRecord:
    """造一条表单声明（一个业务码 + 一个字段）。

    Args:
        code: 业务码（用例命名空间）。
        name: 业务码显示名。
        field_name: 字段显示名（异值反例用）。

    Returns:
        ProductFormRecord: 表单声明。
    """
    return ProductFormRecord(
        product_key="demo",
        code=code,
        name=name,
        form_key="business",
        component=None,
        status="enabled",
        fields=ConcurrentStableFrozenList(
            (ProductFormFieldRecord(field_key="topic_count", name=field_name, type="number", sort=1),)
        ),
    )


class TestDerivation(UnitCase):
    """声明派生：期望行只列业务码，禁用声明不进清单。"""

    def setup_method(self) -> None:
        """清空表单视图。"""
        _reset_view()

    def teardown_method(self) -> None:
        """用例结束复位视图。"""
        _reset_view()

    def test_expected_rows_list_business_code(self) -> None:
        """期望行只列 `sys_business`（表单 / 字段依赖自增主键，靠入口内比对兜底）。"""
        register_product_form_records((_form_record(code=self.ns.prefix),))

        rows = forms_seed.expected_rows()

        assert len(rows) == 1
        row: ExpectedRow = rows[0]
        assert row.table == "sys_business"
        assert row.key["code"] == self.ns.prefix
        assert row.values["form_key"] == "business"

    def test_disabled_declaration_skipped(self) -> None:
        """`status = disabled` 的声明不进待落地清单。"""
        record = _form_record(code=self.ns.prefix)
        register_product_form_records(
            (
                ProductFormRecord(
                    product_key=record.product_key,
                    code=record.code,
                    name=record.name,
                    form_key=record.form_key,
                    component=record.component,
                    status="disabled",
                    fields=record.fields,
                ),
            )
        )

        assert len(forms_seed.declared_forms()) == 0
        assert len(forms_seed.expected_rows()) == 0


class TestSeedEntry(DbCase):
    """入口写入：业务码 + 表单 + 字段（幂等 / 冲突），走共享库命名空间隔离。"""

    def setup_method(self) -> None:
        """清空表单视图。"""
        _reset_view()

    def teardown_method(self) -> None:
        """用例结束复位视图。"""
        _reset_view()

    async def _count_business(self) -> int:
        """统计本用例命名空间的业务码行数。

        Returns:
            int: 行数。
        """
        count = (
            await self.db.execute(
                select(func.count()).select_from(SysBusiness).where(SysBusiness.code == self.ns.prefix)
            )
        ).scalar_one()
        return int(count)

    async def _business(self) -> SysBusiness:
        """取本用例命名空间的业务码行。

        Returns:
            SysBusiness: 业务码行。
        """
        row = (await self.db.execute(select(SysBusiness).where(SysBusiness.code == self.ns.prefix))).scalar_one()
        return row

    async def _count_fields(self, form_id: int) -> int:
        """统计表单下的字段行数。

        Args:
            form_id: 表单主键。

        Returns:
            int: 行数。
        """
        count = (
            await self.db.execute(select(func.count()).select_from(SysField).where(SysField.mid == form_id))
        ).scalar_one()
        return int(count)

    async def test_writes_business_form_and_field(self) -> None:
        """首次写入：业务码一行 + 表单一行 + 字段一行。"""
        register_product_form_records((_form_record(code=self.ns.prefix),))

        await forms_seed.seed_product_forms_entry(self.db, ConcurrentStableDict())
        await self.db.flush()

        business = await self._business()
        assert business.name == "演示用量"
        assert business.form_key == "business"
        sys_form = (await self.db.execute(select(SysForm).where(SysForm.business_id == int(business.id)))).scalar_one()
        assert await self._count_fields(int(sys_form.id)) == 1

    async def test_is_idempotent(self) -> None:
        """重复执行幂等：业务码、表单、字段都不再新增。"""
        register_product_form_records((_form_record(code=self.ns.prefix),))
        await forms_seed.seed_product_forms_entry(self.db, ConcurrentStableDict())
        await self.db.flush()
        business = await self._business()
        sys_form = (await self.db.execute(select(SysForm).where(SysForm.business_id == int(business.id)))).scalar_one()
        before = await self._count_fields(int(sys_form.id))

        await forms_seed.seed_product_forms_entry(self.db, ConcurrentStableDict())
        await self.db.flush()

        assert await self._count_business() == 1
        assert await self._count_fields(int(sys_form.id)) == before

    async def test_rejects_conflicting_business_name(self) -> None:
        """业务码已存在且名称不同 → `ParamError`（不覆盖运维数据，差异含列名与值）。"""
        register_product_form_records((_form_record(code=self.ns.prefix),))
        self.db.add(SysBusiness(code=self.ns.prefix, name="被改过的名字", form_key="business", status="enabled"))
        await self.db.flush()

        with pytest.raises(ParamError, match="name"):
            await forms_seed.seed_product_forms_entry(self.db, ConcurrentStableDict())

    async def test_rejects_conflicting_field_name(self) -> None:
        """字段已存在且名称不同 → `ParamError`（定位到业务码与字段键）。"""
        register_product_form_records((_form_record(code=self.ns.prefix),))
        await forms_seed.seed_product_forms_entry(self.db, ConcurrentStableDict())
        await self.db.flush()
        business = await self._business()
        sys_form = (await self.db.execute(select(SysForm).where(SysForm.business_id == int(business.id)))).scalar_one()
        field = (
            await self.db.execute(
                select(SysField).where(SysField.mid == int(sys_form.id), SysField.field_key == "topic_count")
            )
        ).scalar_one()
        field.name = "被改过的字段名"
        await self.db.flush()
        _reset_view()
        register_product_form_records((_form_record(code=self.ns.prefix, field_name="主题数"),))

        with pytest.raises(ParamError, match="topic_count"):
            await forms_seed.seed_product_forms_entry(self.db, ConcurrentStableDict())
