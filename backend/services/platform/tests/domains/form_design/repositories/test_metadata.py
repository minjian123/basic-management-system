"""表单元数据只读读面（Kiwi 3173）：业务码 → 表单 → 字段，及物理表名解析。

`MetadataRepository` 只读平台库三表（业务码 / 表单 / 字段），不写、不 JOIN 租户库；物理表名来自
表单标识清单。本用例用**命名空间派生业务码 + 注入的自定义清单**，既完全隔离又能覆盖
「清单解析不到 → 表名为 None」与「同标识重复记录取首个」两条分支。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.models.platform.menu_form import SysField, SysForm
from bms_core.models.platform.permission_meta import SysBusiness
from bms_core.registry.forms import FormRecord, FormRegistry
from bms_platform.domains.form_design.repositories.metadata import (
    BusinessFormSnapshot,
    FieldSnapshot,
    MetadataRepository,
)
from tests_support.cases import PlatformDualDbCase

pytestmark = pytest.mark.kiwi_id(3173)

_EMPTY_FIELD_SUFFIXES: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList()
"""空平台字段后缀序列（方法默认值用模块常量，避免签名里调构造触发 B008）。"""


class _MetadataModels:
    """平台库三表模型集合（与装配面注入的 `_PlatformMetadataModels` 同形）。"""

    business = SysBusiness
    form = SysForm
    field = SysField


def _registry(*records: FormRecord) -> FormRegistry:
    """按给定记录构造自定义表单标识清单。

    Args:
        *records: 登记记录（插入序）。

    Returns:
        FormRegistry: 清单实例。
    """
    return FormRegistry(records=ConcurrentStableList(records))


class TestMetadataLoad(PlatformDualDbCase):
    """按业务码装载表单元数据。"""

    async def _seed_form(
        self, *, suffix: str, field_suffixes: ConcurrentStableFrozenList[str] = _EMPTY_FIELD_SUFFIXES
    ) -> tuple[str, int]:
        """造一个可定制表单（平台库）并返回（表单标识, 表单主键）。

        Args:
            suffix: 业务码后缀（同用例内不得重复）。
            field_suffixes: 平台字段后缀序列。

        Returns:
            tuple[str, int]: （表单标识, 表单主键）。
        """
        form_code = self.slug(suffix)
        business_id = await self.create_business(suffix=suffix, code=form_code)
        form = await self.create_form(business_id=business_id)
        for field_suffix in field_suffixes:
            await self.create_field(form_id=int(form.id), suffix=field_suffix, key=self.slug(field_suffix))
        return form_code, int(form.id)

    def _repository(self, registry: FormRegistry) -> MetadataRepository:
        """构造元数据仓储。

        Args:
            registry: 表单标识清单。

        Returns:
            MetadataRepository: 仓储实例。
        """
        return MetadataRepository(self.platform_session, registry=registry, models=_MetadataModels())

    async def test_load_returns_snapshot(self) -> None:
        """业务码命中时回快照：标识 / 主键 / 状态 / 表名 / 字段清单一应俱全。"""
        form_code, form_id = await self._seed_form(suffix="meta", field_suffixes=ConcurrentStableFrozenList(("b", "a")))
        repository = self._repository(_registry(FormRecord(form_key=form_code, table="sys_role", name="角色")))

        snapshot = await repository.load(form_code)

        assert isinstance(snapshot, BusinessFormSnapshot)
        assert (snapshot.form_code, snapshot.form_id, snapshot.status) == (form_code, form_id, "enabled")
        assert snapshot.table_name == "sys_role"
        assert [field.field_key for field in snapshot.fields] == [self.slug("a"), self.slug("b")]

    async def test_fields_ordered_by_sort_then_key(self) -> None:
        """字段清单按 `sort` 升序、同序按字段键升序，且逐项是字段快照。"""
        form_code, form_id = await self._seed_form(suffix="meta2")
        await self.create_field(form_id=form_id, suffix="z", key=self.slug("z"), sort=1)
        await self.create_field(form_id=form_id, suffix="y", key=self.slug("y"), sort=0)
        repository = self._repository(_registry())

        snapshot = await repository.load(form_code)

        assert snapshot is not None
        assert [field.field_key for field in snapshot.fields] == [self.slug("y"), self.slug("z")]
        assert all(isinstance(field, FieldSnapshot) for field in snapshot.fields)

    async def test_unknown_business_returns_none(self) -> None:
        """业务码不存在时回 None（不可定制）。"""
        repository = self._repository(_registry())

        assert await repository.load(self.slug("absent")) is None

    async def test_disabled_business_returns_none(self) -> None:
        """业务码停用时回 None（停用即不可定制）。"""
        form_code = self.slug("disabled")
        await self.create_business(suffix="disabled", code=form_code, status="disabled")
        repository = self._repository(_registry())

        assert await repository.load(form_code) is None

    async def test_soft_deleted_business_returns_none(self) -> None:
        """业务码软删后回 None（软删行不参与解析）。"""
        form_code = self.slug("deleted")
        business_id = await self.create_business(suffix="deleted", code=form_code)
        business = await self.platform_session.get(SysBusiness, business_id)
        assert business is not None
        business.soft_delete()
        await self.platform_session.commit()
        repository = self._repository(_registry())

        assert await repository.load(form_code) is None

    async def test_business_without_form_returns_none(self) -> None:
        """业务码存在但无表单时回 None（未建表单即不可定制）。"""
        form_code = self.slug("noform")
        await self.create_business(suffix="noform", code=form_code)
        repository = self._repository(_registry(FormRecord(form_key=form_code, table="sys_role", name="角色")))

        assert await repository.load(form_code) is None

    async def test_unregistered_table_returns_none_table_name(self) -> None:
        """清单未登记该标识时表名为 None（建列路径据此拒为 40401）。"""
        form_code, _form_id = await self._seed_form(suffix="notable")
        repository = self._repository(_registry())

        snapshot = await repository.load(form_code)

        assert snapshot is not None
        assert snapshot.table_name is None

    async def test_duplicate_records_keep_first(self) -> None:
        """同标识重复登记时取首条（清单合并口径：先到先得）。"""
        form_code, _form_id = await self._seed_form(suffix="dup")
        repository = self._repository(
            _registry(
                FormRecord(form_key=form_code, table="sys_role", name="首个"),
                FormRecord(form_key=form_code, table="sys_user", name="重复"),
            )
        )

        snapshot = await repository.load(form_code)

        assert snapshot is not None
        assert snapshot.table_name == "sys_role"

    async def test_deleted_fields_excluded(self) -> None:
        """软删字段不出现在清单里。"""
        form_code, form_id = await self._seed_form(suffix="delfield")
        field = await self.create_field(form_id=form_id, suffix="gone", key=self.slug("gone"))
        field.soft_delete()
        await self.platform_session.commit()
        repository = self._repository(_registry())

        snapshot = await repository.load(form_code)

        assert snapshot is not None
        assert [item.field_key for item in snapshot.fields] == []
