"""表归属登记（Kiwi 2652）：记录、注入合并、归属派生、校验与接库对账。

为什么这层要测：表归属是迁移链、建表集与运行时越权守卫的共同输入——一条错记录的直接后果：
① 迁移链多一张 / 少一张表：少表 = 线上缺列，多表 = 把别的库的表建到本库；
② 归属域错：部署单元建表集算错，合并部署时两域互抢同一张表；
③ `sys_` 共享前缀按表级判定，前缀校验放宽就会让任意服务「认领」平台表。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.services import table_registry as tables
from bms_core.services.table_registry import (
    DOMAIN_NONE,
    OWNER_EVERY_SERVICE,
    Datasource,
    TableOwnershipRegistry,
    TableRecord,
    TableStatus,
    validate_table_ownership,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2652)


def _table(**fields: object) -> TableRecord:
    """造一条默认合法的平台表归属记录。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "table_name": "sys_demo_item",
            "owner": "platform",
            "domain": "platform_registry",
            "datasource": Datasource.PLATFORM,
            "status": TableStatus.ENABLED,
        }
    )
    base.update(fields.items())
    return TableRecord(**base)


class _InjectionCase(UnitCase):
    """注入类用例：进出都复位进程级注入清单。"""

    async def setup_layer(self) -> None:
        self._snapshot: ConcurrentStableList[TableRecord] = ConcurrentStableList(tables.injected_table_records())

    async def cleanup_layer(self) -> None:
        tables.reset_table_records()
        for record in self._snapshot:
            tables.register_table_records([record])


class TestRecordConstruction(UnitCase):
    """表归属记录构造（接库行 → 记录）。"""

    def test_from_row_reads_all_fields(self) -> None:
        row = SimpleNamespace(
            table_name="sys_demo",
            owner="platform",
            domain="platform_registry",
            datasource="platform",
            status="enabled",
            note="说明",
        )

        record = TableRecord.from_row(row)

        assert record.table_name == "sys_demo"
        assert record.domain == "platform_registry"
        assert record.note == "说明"

    def test_from_row_falls_back_for_missing_domain_and_note(self) -> None:
        row = SimpleNamespace(
            table_name="sys_demo",
            owner="platform",
            domain=None,
            datasource="platform",
            status="enabled",
            note=None,
        )

        record = TableRecord.from_row(row)

        assert record.domain == DOMAIN_NONE
        assert record.note == ""


class TestInjectionAndMerge(_InjectionCase):
    """产品表归属注入、合并与复位。"""

    async def test_register_same_value_twice_is_noop(self) -> None:
        record = _table(table_name="demo_item", owner="platform", domain="dept")

        tables.register_table_records([record, record])

        assert tables.injected_table_records().to_list() == [record]

    async def test_merge_dedupes_equal_and_keeps_conflicts(self) -> None:
        platform: ConcurrentStableList[TableRecord] = ConcurrentStableList([_table()])
        injected: ConcurrentStableList[TableRecord] = ConcurrentStableList(
            [_table(), _table(owner="file"), _table(table_name="sys_other")]
        )

        merged = tables.merge_table_records(platform, injected)

        assert [item.table_name for item in merged] == ["sys_demo_item", "sys_demo_item", "sys_other"]

    async def test_reset_clears_injected_only(self) -> None:
        platform_count = len(tables.TABLE_OWNERSHIP)
        tables.register_table_records([_table(table_name="demo_item", domain="dept")])

        tables.reset_table_records()

        assert tables.injected_table_records().to_list() == []
        assert len(tables.TABLE_OWNERSHIP) == platform_count

    async def test_view_keeps_platform_first_then_injected(self) -> None:
        tables.register_table_records([_table(table_name="demo_item", domain="dept")])

        view = tables.table_ownership_view()

        assert view[0].table_name == tables.TABLE_OWNERSHIP[0].table_name
        assert view[-1].table_name == "demo_item"


class TestOwnershipDerivation(UnitCase):
    """归属 / 域 / 前缀 / 建表集派生。"""

    def test_table_owner_for_registered_infrastructure_and_unknown(self) -> None:
        assert tables.table_owner("sys_module") == "platform"
        assert tables.table_owner("sys_outbox") == OWNER_EVERY_SERVICE
        assert tables.table_owner("no_such_table") is None

    def test_table_record_and_domain(self) -> None:
        assert tables.table_record("sys_outbox") is not None
        assert tables.table_record("no_such_table") is None
        assert tables.table_domain("sys_module") == "platform_registry"
        assert tables.table_domain("sys_outbox") == DOMAIN_NONE
        assert tables.table_domain("no_such_table") is None

    def test_registered_domains_excludes_empty(self) -> None:
        domains = tables.registered_domains()

        assert "platform_registry" in domains
        assert DOMAIN_NONE not in domains

    def test_owned_tables_for_domain_filters(self) -> None:
        platform_rows = tables.owned_tables_for_domain("platform_registry", datasource=Datasource.PLATFORM)

        assert "sys_module" in platform_rows
        assert all(
            record.datasource == Datasource.PLATFORM
            for record in tables.table_ownership_view()
            if record.table_name in platform_rows
        )

    def test_owned_tables_for_domain_can_exclude_planned(self) -> None:
        included = tables.owned_tables_for_domain("platform_registry")
        enabled_only = tables.owned_tables_for_domain("platform_registry", include_planned=False)

        assert len(enabled_only) <= len(included)
        assert all(
            record.status == TableStatus.ENABLED
            for record in tables.table_ownership_view()
            if record.table_name in enabled_only
        )

    def test_owned_tables_for_service(self) -> None:
        owned = tables.owned_tables_for("tenant", datasource=Datasource.PLATFORM)

        assert "sys_tenant" in owned
        assert all(record.owner == "tenant" for record in tables.table_ownership_view() if record.table_name in owned)

    def test_infrastructure_tables(self) -> None:
        infra = tables.infrastructure_tables()

        assert "sys_outbox" in infra
        assert "sys_module" not in infra

    def test_series_tables_empty_domain_returns_empty(self) -> None:
        assert tables.series_tables(DOMAIN_NONE, Datasource.PLATFORM).to_list() == []

    def test_series_tables_only_enabled_of_domain(self) -> None:
        result = tables.series_tables("platform_registry", Datasource.PLATFORM)

        assert "sys_module" in result
        assert "sys_outbox" not in result

    def test_unit_tables_skips_infrastructure_for_archive(self) -> None:
        archive = tables.unit_tables(["platform_registry"], Datasource.ARCHIVE)

        assert "sys_outbox" not in archive

    def test_unit_tables_appends_infrastructure(self) -> None:
        platform_tables = tables.unit_tables(["platform_registry"], Datasource.PLATFORM)
        tenant_tables = tables.unit_tables(["tenant"], Datasource.PLATFORM)

        assert "sys_outbox" in platform_tables
        assert "sys_tenant" in tenant_tables

    def test_table_names_and_registered_services(self) -> None:
        assert "sys_module" in tables.table_names()
        assert "platform" in tables.registered_services()
        assert OWNER_EVERY_SERVICE not in tables.registered_services()

    def test_known_service_keys_include_reserved(self) -> None:
        keys = tables.known_service_keys()

        assert "platform" in keys
        assert "permission" in keys

    def test_service_table_prefixes_groups_by_service(self) -> None:
        prefixes = tables.service_table_prefixes()

        assert "sys_" in prefixes.get("platform", set())


class TestRegistryListing(UnitCase):
    """归属清单筛选。"""

    def test_list_tables_filters(self) -> None:
        registry = TableOwnershipRegistry(
            ConcurrentStableList(
                [
                    _table(),
                    _table(table_name="sys_other", domain="dept", datasource=Datasource.TENANT),
                ]
            )
        )

        assert [item.table_name for item in registry.list_tables()] == ["sys_demo_item", "sys_other"]
        assert [item.table_name for item in registry.list_tables(datasource=Datasource.TENANT)] == ["sys_other"]
        assert [item.table_name for item in registry.list_tables(owner="platform", status="enabled")] == [
            "sys_demo_item",
            "sys_other",
        ]


class TestOwnershipValidation(UnitCase):
    """离线校验：形态 / 归属 / 库类别 / 状态 / 域 / 前缀 / 重复。"""

    def _errors(
        self,
        *records: TableRecord,
        domain_services: ConcurrentStableDict[str, str] | None = None,
    ) -> ConcurrentStableList[str]:
        return TableOwnershipRegistry(ConcurrentStableList(records)).validate(domain_services=domain_services)

    def test_clean_record_passes(self) -> None:
        assert self._errors(_table()) == []

    def test_invalid_table_name(self) -> None:
        assert any("表名非法" in item for item in self._errors(_table(table_name="Sys-Demo")))

    def test_unregistered_owner(self) -> None:
        assert any("归属服务未登记" in item for item in self._errors(_table(owner="ghost")))

    def test_every_service_owner_requires_both(self) -> None:
        errors = self._errors(
            _table(table_name="sys_outbox2", owner=OWNER_EVERY_SERVICE, domain=DOMAIN_NONE, datasource="tenant")
        )

        assert any("须为 `both` 库类别" in item for item in errors)

    def test_invalid_datasource(self) -> None:
        assert any("库类别非法" in item for item in self._errors(_table(datasource="memory")))

    def test_both_datasource_limited_to_every_service(self) -> None:
        errors = self._errors(_table(datasource=Datasource.BOTH))

        assert any("仅限「每服务自有」基础设施表" in item for item in errors)

    def test_invalid_status(self) -> None:
        assert any("状态非法" in item for item in self._errors(_table(status="gone")))

    def test_infrastructure_must_not_declare_domain(self) -> None:
        errors = self._errors(
            _table(table_name="sys_outbox2", owner=OWNER_EVERY_SERVICE, domain="dept", datasource=Datasource.BOTH)
        )

        assert any("不得登记业务域" in item for item in errors)

    def test_no_domain_table_must_not_declare_domain(self) -> None:
        errors = self._errors(_table(table_name="demo", domain="dept", datasource=Datasource.TENANT))

        assert any("不得登记业务域" in item for item in errors)

    def test_missing_domain(self) -> None:
        errors = self._errors(_table(domain=DOMAIN_NONE))

        assert any("未登记归属业务域" in item for item in errors)

    def test_invalid_domain_format(self) -> None:
        assert any("归属业务域标识非法" in item for item in self._errors(_table(domain="Dept")))

    def test_domain_not_registered(self) -> None:
        errors = self._errors(_table(domain="dept"), domain_services=ConcurrentStableDict({"other": "platform"}))

        assert any("归属业务域未登记" in item for item in errors)

    def test_domain_carrier_mismatch(self) -> None:
        errors = self._errors(_table(domain="dept"), domain_services=ConcurrentStableDict({"dept": "file"}))

        assert any("承载，与归属服务" in item for item in errors)

    def test_domain_carrier_match_passes(self) -> None:
        errors = self._errors(_table(domain="dept"), domain_services=ConcurrentStableDict({"dept": "platform"}))

        assert errors == []

    def test_domain_services_none_only_checks_format(self) -> None:
        assert self._errors(_table(domain="dept")) == []

    def test_prefix_belongs_to_other_service(self) -> None:
        errors = self._errors(_table(table_name="other_item", domain="dept"))

        assert any("表前缀 other_ 不属于归属服务 platform" in item for item in errors)

    def test_prefix_check_skipped_for_owned_prefix(self) -> None:
        errors = self._errors(_table(table_name="file_item", owner="file", domain=DOMAIN_NONE))

        assert not any("表前缀" in item for item in errors)

    def test_duplicate_table_name(self) -> None:
        errors = self._errors(_table(), _table())

        assert any("表名重复登记：sys_demo_item" in item for item in errors)


class TestOwnershipReconciliation(UnitCase):
    """接库对账：缺行 / 清单外行 / 字段不符。"""

    def test_clean_pair_passes(self) -> None:
        rows: ConcurrentStableList[TableRecord] = ConcurrentStableList([_table()])

        assert validate_table_ownership(rows, ConcurrentStableList([_table()])) == []

    def test_missing_row_in_db(self) -> None:
        errors = validate_table_ownership(ConcurrentStableList([_table()]), ConcurrentStableList())

        assert any("库中缺登记行：sys_demo_item" in item for item in errors)

    def test_row_outside_catalog(self) -> None:
        records: ConcurrentStableList[TableRecord] = ConcurrentStableList(
            [_table(), _table(table_name="sys_extra", domain="dept")]
        )

        errors = validate_table_ownership(ConcurrentStableList([_table()]), records)

        assert any("库中登记行不在清单：sys_extra" in item for item in errors)

    def test_field_drift_reported(self) -> None:
        records: ConcurrentStableList[TableRecord] = ConcurrentStableList(
            [_table(note="库里的说明", datasource=Datasource.TENANT)]
        )

        errors = validate_table_ownership(ConcurrentStableList([_table()]), records)

        assert any("datasource 与清单不一致" in item for item in errors)
        assert any("note 与清单不一致" in item for item in errors)


class TestEveryServiceInfrastructure(UnitCase):
    """基础设施表口径（每服务自有、两链各一份）。"""

    def test_infrastructure_records_are_both(self) -> None:
        infra: Any = [record for record in tables.table_ownership_view() if record.owner == OWNER_EVERY_SERVICE]

        assert infra
        for record in infra:
            assert record.datasource == Datasource.BOTH
            assert record.domain == DOMAIN_NONE
