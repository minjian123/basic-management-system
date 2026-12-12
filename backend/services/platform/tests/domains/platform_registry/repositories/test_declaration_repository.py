"""产品声明注册表仓储（Kiwi 3341）：十类现状读取 + 原子落库（新增 / 覆盖 / 退役）。

口径：
- 注册是「读现状 → 对账 → 落库」跨多次操作，落库一律走**原子语句**（`INSERT ... WHERE NOT EXISTS` /
  `UPDATE` 不带版本谓词），故用例只按「读回的行」断言，不看返回的 rowcount（本机 psycopg 下
  `INSERT ... SELECT` 的 rowcount 恒 0，第 73 批实测）；
- 键隔离：自造 `product_key` / `module_key` 等十类业务键（命名空间派生），只碰自己的行；
  收尾按这些键硬删十表行，再按库内真值重建进程内投影；
- 退役不删行：本次未声明的记录置 `status = retired`，历史保留。
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.exceptions import CatalogError
from bms_core.db.session import DbSession
from bms_core.models.platform.declaration import (
    SysCollaboration,
    SysDataSource,
    SysProductForm,
    SysProductFormField,
    SysScopeResourceType,
)
from bms_core.registry.declarations import (
    DECLARATION_KINDS,
    DeclarationPayload,
    DeclarationReport,
    declaration_key,
)
from bms_platform.domains.platform_registry.repositories.declaration_repository import (
    DeclarationRepository,
    _frozen_int_list,
    _frozen_list,
    _frozen_mapping,
)
from bms_platform.domains.platform_registry.services.declaration_registry import DeclarationRegistryService
from tests_support.cases import PlatformDbCase
from tests_support.platform_registry import (
    DeclarationKeys,
    declaration_keys,
    declaration_payload,
    drop_declaration_rows,
    reproject_registry,
)

# pyright: reportPrivateUsage=false
# 理由：损坏 JSON 的三个解码函数是模块私有助手，直调才能在不往共享库写损坏行的前提下命中 except 分支。
pytestmark = [
    pytest.mark.kiwi_id(3341),
    pytest.mark.xdist_group("declaration-registry"),
]
"""声明注册用例自造产品会提交到共享库（错误码段位 / 域映射跨产品唯一），必须同组串行。"""


class _DeclarationCase(PlatformDbCase):
    """自造产品声明与收尾清理。"""

    async def setup_layer(self) -> None:
        """前置：派生自造标识集合。"""
        await super().setup_layer()
        self.keys: DeclarationKeys = declaration_keys(self.ns.prefix)

    async def cleanup_layer(self) -> None:
        """后置：硬删自造十类声明行并重建投影（恢复进程内视图）。"""
        await drop_declaration_rows(self.session, self.keys)
        await reproject_registry(self.session)
        await super().cleanup_layer()

    def repo(self) -> DeclarationRepository:
        """当前会话的声明仓储。

        Returns:
            DeclarationRepository: 仓储实例。
        """
        return DeclarationRepository(self.session)

    def service(self) -> DeclarationRegistryService:
        """当前会话的注册服务。

        Returns:
            DeclarationRegistryService: 注册服务实例。
        """
        return DeclarationRegistryService(self.session)

    async def register(self, payload: DeclarationPayload) -> DeclarationReport:
        """执行一次注册并提交（事务边界由调用方负责）。

        Args:
            payload: 注册载荷。

        Returns:
            object: 注册报告（`DeclarationReport`）。
        """
        report = await self.service().register(payload)
        await self.session.commit()
        return report

    def changed_collaboration(self) -> DeclarationPayload:
        """取「能力状态改为停用」的第二版载荷（内容指纹变化）。

        Returns:
            DeclarationPayload: 第二版载荷。
        """
        base = declaration_payload(self.keys)
        updated = replace(
            base.collaborations[0],
            status="disabled",
        )
        return replace(base, collaborations=ConcurrentStableFrozenList((updated,)))


class TestLoadSnapshot(_DeclarationCase):
    """现状读取：记录 / 指纹 / 主键 / 退役 / 归属。"""

    async def test_snapshot_contains_registered_rows(self) -> None:
        """注册后十类键都能在现状里查到（含指纹与主键）。"""
        await self.register(declaration_payload(self.keys))

        snapshot = await self.repo().load_snapshot()

        payload = declaration_payload(self.keys)
        for kind in DECLARATION_KINDS:
            records = payload.of(kind)
            assert records, f"{kind} 未声明（用例前提失效）"
            key = declaration_key(kind, records[0])
            assert snapshot.hash_of(kind, key) is not None, kind
            assert snapshot.row_id(kind, key) is not None, kind
            assert snapshot.owner_of(kind, key) == self.keys.product_key, kind

    async def test_platform_rows_are_owned_by_platform(self) -> None:
        """共享表里 `product_key` 为空的平台行归属 `platform`（产品 / 服务两类）。"""
        snapshot = await self.repo().load_snapshot()

        services = ConcurrentStableFrozenList(record.module_key for record in snapshot.of("services"))
        platform_service = next(
            (key for key in services if snapshot.owner_of("services", key) == "platform"),
            None,
        )

        assert platform_service is not None
        assert snapshot.owner_of("domains", "notification") == "platform"


class TestApplyCreates(_DeclarationCase):
    """新增：十张表各写一行。"""

    async def test_register_creates_each_kind_once(self) -> None:
        """首次注册逐类各新增 1 条，未变与退役为 0。"""
        report = await self.register(declaration_payload(self.keys))

        created = report.created
        unchanged = report.unchanged
        retired = report.retired

        assert {kind: created[kind] for kind in DECLARATION_KINDS} == dict.fromkeys(DECLARATION_KINDS, 1)
        assert all(unchanged[kind] == 0 for kind in DECLARATION_KINDS)
        assert all(retired[kind] == 0 for kind in DECLARATION_KINDS)

    async def test_register_second_time_is_unchanged(self) -> None:
        """同一份声明再注册：全部计为未变（不重复写）。"""
        payload = declaration_payload(self.keys)
        await self.register(payload)

        report = await self.register(payload)

        assert all(report.created[kind] == 0 for kind in DECLARATION_KINDS)
        assert all(report.updated[kind] == 0 for kind in DECLARATION_KINDS)
        assert {kind: report.unchanged[kind] for kind in DECLARATION_KINDS} == dict.fromkeys(DECLARATION_KINDS, 1)

    async def test_form_with_two_fields_groups_rows(self) -> None:
        """同一表单两个字段行：读回按（产品, 业务码）分组，第二行命中已有分组（不重复建桶）。"""
        payload = declaration_payload(self.keys)
        form = payload.product_forms[0]
        fields = ConcurrentStableFrozenList(
            (
                form.fields[0],
                replace(form.fields[0], field_key="probe_extra", name="第二列", sort=2),
            )
        )
        await self.register(replace(payload, product_forms=ConcurrentStableFrozenList((replace(form, fields=fields),))))

        await self.repo().load_snapshot()
        rows = await self.session.execute(
            select(SysProductFormField).where(SysProductFormField.form_code == self.keys.form_code)
        )
        assert len(rows.scalars().all()) == 2

    async def test_form_field_value_change_updates_existing_row(self) -> None:
        """字段值变化：字段行已存在时走覆盖（命中 update），不再插入第二行。"""
        payload = declaration_payload(self.keys)
        await self.register(payload)
        form = payload.product_forms[0]
        fields = ConcurrentStableFrozenList((replace(form.fields[0], name="改名后的列"),))
        updated = replace(payload, product_forms=ConcurrentStableFrozenList((replace(form, fields=fields),)))

        report = await self.register(updated)

        rows = await self.session.execute(
            select(SysProductFormField).where(SysProductFormField.form_code == self.keys.form_code)
        )
        rows = rows.scalars().all()
        assert report.updated["product_forms"] == 1
        assert len(rows) == 1
        assert rows[0].name == "改名后的列"


class TestApplyUpdatesAndRetires(_DeclarationCase):
    """覆盖与退役。"""

    async def test_content_change_updates_and_missing_kind_retires(self) -> None:
        """内容变化计为覆盖（状态落库），本次未声明的类别按退役置 `retired`。"""
        await self.register(declaration_payload(self.keys))
        second = replace(self.changed_collaboration(), seeds=ConcurrentStableFrozenList())

        report = await self.register(second)
        snapshot = await self.repo().load_snapshot()

        assert report.updated["collaborations"] == 1
        assert report.retired["seeds"] == 1
        collaboration = await self.session.execute(
            select(SysCollaboration).where(SysCollaboration.name == self.keys.capability)
        )
        assert collaboration.scalars().one().status == "disabled"
        assert snapshot.is_retired("seeds", self.keys.seed_name) is True

    async def test_retired_row_is_restored_by_redeclaration(self) -> None:
        """退役行重新声明时按覆盖写回（`is_retired` 为真即计入覆盖）。"""
        payload = declaration_payload(self.keys)
        await self.register(payload)
        await self.register(replace(payload, seeds=ConcurrentStableFrozenList()))

        report = await self.register(payload)
        snapshot = await self.repo().load_snapshot()

        assert report.updated["seeds"] == 1
        assert snapshot.is_retired("seeds", self.keys.seed_name) is False

    async def test_missing_forms_retires_form_and_field_rows(self) -> None:
        """本次未声明表单：表单行与字段行一并置 `retired`（两表一类的退役同步）。"""
        payload = declaration_payload(self.keys)
        await self.register(payload)

        report = await self.register(replace(payload, product_forms=ConcurrentStableFrozenList()))

        forms = (
            await self.session.execute(select(SysProductForm).where(SysProductForm.code == self.keys.form_code))
        ).scalars()
        fields = (
            await self.session.execute(
                select(SysProductFormField).where(SysProductFormField.form_code == self.keys.form_code)
            )
        ).scalars()
        assert report.retired["product_forms"] == 1
        assert {row.status for row in forms.all()} == {"retired"}
        assert {row.status for row in fields.all()} == {"retired"}

    async def test_content_change_updates_archive_kinds(self) -> None:
        """产品档案 / 服务行 / 资源类型三类内容变更都走覆盖路径（`creating=False`）。"""
        base = declaration_payload(self.keys)
        await self.register(base)
        changed = replace(
            base,
            products=ConcurrentStableFrozenList((replace(base.products[0], name="探针产品（改）"),)),
            services=ConcurrentStableFrozenList((replace(base.services[0], name="探针服务（改）"),)),
            resource_types=ConcurrentStableFrozenList((replace(base.resource_types[0], name="探针资源类型（改）"),)),
        )

        report = await self.register(changed)

        assert report.updated["products"] == 1
        assert report.updated["services"] == 1
        assert report.updated["resource_types"] == 1

    async def test_resource_type_declaration_version_increments(self) -> None:
        """作用域资源类型的声明版本：新建为 1，内容变更后由数据库侧自增到 2。"""
        await self.register(declaration_payload(self.keys))
        first = await _resource_type_version(self.session, self.keys.resource_type_key)
        base = declaration_payload(self.keys)
        changed = replace(base.resource_types[0], name="探针资源类型（改）")

        await self.register(replace(base, resource_types=ConcurrentStableFrozenList((changed,))))
        second = await _resource_type_version(self.session, self.keys.resource_type_key)

        assert (first, second) == (1, 2)

    async def test_non_empty_maps_from_roundtrip(self) -> None:
        """错误码带承接码时按整数数组落库并读回（`maps_from` 两向转换）。"""
        base = declaration_payload(self.keys)
        errcode = replace(base.errcodes[0], maps_from=ConcurrentStableFrozenList((10001,)))
        payload = replace(base, errcodes=ConcurrentStableFrozenList((errcode,)))

        await self.register(payload)
        snapshot = await self.repo().load_snapshot()

        key = declaration_key("errcodes", errcode)
        stored = next(record for record in snapshot.of("errcodes") if record.code == errcode.code)
        assert snapshot.hash_of("errcodes", key) is not None
        assert list(stored.maps_from) == [10001]

    async def test_apply_falls_back_to_insert_when_update_misses(self) -> None:
        """计划里是覆盖、但目标行已被删：原子更新命中 0 行后退回新增。"""
        payload = declaration_payload(self.keys)
        await self.register(payload)
        doomed = replace(
            payload,
            data_sources=ConcurrentStableFrozenList((replace(payload.data_sources[0], name="探针数据源（改）"),)),
        )
        plan, _warnings, _snapshot = await self.service().plan(doomed)
        assert plan.updated["data_sources"]
        await _hard_delete_data_source(self.session, self.keys.data_source_key)

        await self.repo().apply(plan, product_key=self.keys.product_key)
        await self.session.commit()

        snapshot = await self.repo().load_snapshot()
        key = declaration_key("data_sources", doomed.data_sources[0])
        assert snapshot.hash_of("data_sources", key) is not None


class TestCorruptedJson(_DeclarationCase):
    """注册表 JSON 字段损坏即抛（不回退为空）。"""

    async def test_corrupted_json_fields_raise(self) -> None:
        """`seeds.after` / `seeds.tables` / `errcodes.maps_from` 三类损坏各自报 `CatalogError`。

        为什么直调私有解码函数、而不在库里造损坏行：注册表读取是**全表**口径，落库一条损坏 JSON 会让
        并行档其他 worker 的 `load_snapshot` / 投影重建一起抛 `CatalogError`（实测过一次串扰）；
        损坏行只是「读回解码」的输入，直接喂原文本即可精确命中三个 `except` 分支。
        """
        for decode, raw in (
            (_frozen_list, "not-json"),
            (_frozen_mapping, "not-json"),
            (_frozen_int_list, "not-json"),
        ):
            with pytest.raises(CatalogError):
                decode(raw)

    async def test_empty_json_fields_fall_back_to_empty(self) -> None:
        """空值（NULL / 空串）按空集合处理，不抛错（列可空是写入侧的常态）。"""
        assert list(_frozen_list(None)) == []
        assert list(_frozen_mapping("")) == []
        assert list(_frozen_int_list(None)) == []


async def _resource_type_version(session: DbSession, resource_type_key: str) -> int:
    """读某资源类型行的声明版本。

    Args:
        session: 平台库会话。
        resource_type_key: 类型标识。

    Returns:
        int: 声明版本。
    """
    row = (
        (
            await session.execute(
                select(SysScopeResourceType).where(SysScopeResourceType.resource_type_key == resource_type_key)
            )
        )
        .scalars()
        .one()
    )
    return int(row.declaration_version)


async def _hard_delete_data_source(session: DbSession, data_source_key: str) -> None:
    """硬删自造数据源行（模拟「计划算出后目标行被并发删除」）。

    Args:
        session: 平台库会话。
        data_source_key: 数据源键。
    """
    rows = (
        await session.execute(select(SysDataSource).where(SysDataSource.data_source_key == data_source_key))
    ).scalars()
    for row in rows.all():
        await session.delete(row)
    await session.commit()
