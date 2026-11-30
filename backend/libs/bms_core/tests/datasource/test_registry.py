"""统一数据源登记与离线校验（Kiwi 3053）。

为什么钉住：登记项是数据权限左列与通用页面取数的唯一来源——装载冲突静默择一会让产品数据源
被平台清单覆盖；离线校验漏项会让错标识 / 错策略的条目一路装到运行期才炸。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false

from __future__ import annotations

import dataclasses
from collections.abc import Iterable

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import CatalogError
from bms_core.datasource.keys import DataSourceKey
from bms_core.datasource.registry import (
    DATA_SOURCE_CATALOG,
    DATA_SOURCE_KEY_PATTERN,
    DATA_SOURCE_KIND_DICT,
    DATA_SOURCE_KIND_FORM,
    DATA_SOURCE_KIND_QUOTA,
    QUOTA_PERIODS,
    QUOTA_UNITS,
    DataSourceOrigin,
    DataSourceRecord,
    DataSourceRegistry,
    DataSourceStatus,
    DataSourceStrategy,
    data_source_records_view,
    merge_data_source_records,
    register_data_source_records,
    reset_data_source_records,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3053)


def _record(
    key: str = "demo",
    *,
    name: str = "演示数据源",
    data_source: str = "platform",
    kind: str = DATA_SOURCE_KIND_DICT,
    origin: str = DataSourceOrigin.PLATFORM.value,
    product_key: str | None = None,
    path: str | None = None,
    allowlist: Iterable[str] = ("code",),
    strategies: Iterable[str] = (DataSourceStrategy.SELECT.value,),
) -> DataSourceRecord:
    """构造登记记录（缺省为合法条目）。

    Args:
        key: 数据源标识。
        name: 名称。
        data_source: 数据出口标识。
        kind: 类型。
        origin: 来源。
        product_key: 产品标识。
        path: 产品取数路径。
        allowlist: 字段白名单。
        strategies: 可用策略。

    Returns:
        DataSourceRecord: 登记记录。
    """
    return DataSourceRecord(
        data_source_key=key,
        name=name,
        data_source=data_source,
        kind=kind,
        origin=origin,
        product_key=product_key,
        path=path,
        allowlist=ConcurrentStableFrozenList(allowlist),
        strategies=ConcurrentStableFrozenList(strategies),
    )


def _quota_record() -> DataSourceRecord:
    """构造合法的配额投影条目（产品声明）。

    Returns:
        DataSourceRecord: 配额条目。
    """
    return DataSourceRecord(
        data_source_key="biz_ops_quota",
        name="运营配额",
        data_source="biz.ops.quota",
        kind=DATA_SOURCE_KIND_QUOTA,
        origin=DataSourceOrigin.PRODUCT.value,
        product_key="biz",
        path="/api/v1/biz/v1/ops/quota",
        quota_dimensions=ConcurrentStableFrozenList(("topic_count",)),
        quota_unit="count",
        quota_period="none",
        quota_soft_limit=5,
        quota_hard_limit=10,
    )


def _validate(records: ConcurrentStableList[DataSourceRecord], *, kinds: object = None) -> ConcurrentStableList[str]:
    """对给定记录跑离线校验。

    Args:
        records: 登记记录。
        kinds: 合法类型值域（None 表示不校验类型）。

    Returns:
        ConcurrentStableList[str]: 问题清单。
    """
    registry = DataSourceRegistry(records)
    if kinds is None:
        return registry.validate()
    return registry.validate(valid_kinds=kinds)  # type: ignore[arg-type]


def _issues(records: ConcurrentStableList[DataSourceRecord]) -> ConcurrentStableList[str]:
    """对给定记录跑离线校验（不校验类型）。

    Args:
        records: 登记记录。

    Returns:
        ConcurrentStableList[str]: 问题清单。
    """
    return DataSourceRegistry(records).validate()


class _RegistryCase(UnitCase):
    """产品注入记录隔离（装载是进程级全局）。"""

    async def setup_layer(self) -> None:
        """用例前清空已装载产品记录。"""
        await super().setup_layer()
        reset_data_source_records()

    async def cleanup_layer(self) -> None:
        """用例后清空已装载产品记录。"""
        reset_data_source_records()
        await super().cleanup_layer()


class TestConstants(_RegistryCase):
    """常量与枚举取值。"""

    def test_kinds_and_pattern(self) -> None:
        """三种类型与标识形态固定。"""
        assert DATA_SOURCE_KEY_PATTERN == "^[a-z][a-z0-9_]*$"
        assert DATA_SOURCE_KIND_DICT == "dict"
        assert DATA_SOURCE_KIND_FORM == "form"
        assert DATA_SOURCE_KIND_QUOTA == "quota"

    def test_enums(self) -> None:
        """状态 / 来源 / 策略取值固定。"""
        assert [item.value for item in DataSourceStatus] == ["enabled", "disabled"]
        assert [item.value for item in DataSourceOrigin] == ["platform", "product"]
        assert [item.value for item in DataSourceStrategy] == ["select", "region", "match", "extension"]
        assert list(QUOTA_UNITS) == ["count", "bytes", "qps", "rpm", "percent"]
        assert list(QUOTA_PERIODS) == ["none", "hour", "day", "month"]

    def test_builtin_catalog_shape(self) -> None:
        """平台内建清单：全部字典表、平台出口、与标识枚举同量。"""
        assert len(DATA_SOURCE_CATALOG) == len(DataSourceKey)
        for record in DATA_SOURCE_CATALOG:
            assert record.kind == DATA_SOURCE_KIND_DICT
            assert record.data_source == "platform"
            assert record.origin == DataSourceOrigin.PLATFORM.value
            assert record.status == DataSourceStatus.ENABLED.value
            assert record.name

    def test_record_defaults(self) -> None:
        """登记项缺省：字典类型 / 平台来源 / 无白名单 / 不级联 / 只选策略 / 启用。"""
        record = DataSourceRecord(data_source_key="demo", name="演示", data_source="platform")

        assert record.kind == DATA_SOURCE_KIND_DICT
        assert record.origin == DataSourceOrigin.PLATFORM.value
        assert not record.allowlist
        assert record.cascade is False
        assert list(record.strategies) == ["select"]
        assert record.status == DataSourceStatus.ENABLED.value
        assert record.product_key is None
        assert record.path is None

    def test_record_is_frozen(self) -> None:
        """登记项不可变（构建期清单只读）。"""
        record = _record()

        with pytest.raises(dataclasses.FrozenInstanceError):
            record.name = "改名"  # type: ignore[misc]


class TestInjection(_RegistryCase):
    """产品条目装载与合并视图。"""

    def test_register_is_idempotent_for_same_value(self) -> None:
        """同键同值重复装载：幂等。"""
        record = _record("biz_dept", origin="product", product_key="biz")

        register_data_source_records((record,))
        register_data_source_records((record,))

        assert [item.data_source_key for item in data_source_records_view()][-1] == "biz_dept"
        assert len(data_source_records_view()) == len(DATA_SOURCE_CATALOG) + 1

    def test_register_conflict_is_rejected(self) -> None:
        """同键异值：拒（不静默取一侧）。"""
        register_data_source_records((_record("biz_dept", name="甲"),))

        with pytest.raises(CatalogError) as exc:
            register_data_source_records((_record("biz_dept", name="乙"),))

        assert "同键异值" in str(exc.value)

    def test_view_puts_builtin_first(self) -> None:
        """合并视图：平台内建在前、产品注入在后。"""
        register_data_source_records((_record("biz_dept", origin="product", product_key="biz"),))

        view = data_source_records_view()

        assert [item.data_source_key for item in view[:2]] == ["module", "product"]
        assert view[-1].data_source_key == "biz_dept"

    def test_merge_defaults_to_builtin_only(self) -> None:
        """合并函数缺省只拼接内建清单（注入为空）。"""
        merged = merge_data_source_records()

        assert [item.data_source_key for item in merged] == [item.data_source_key for item in DATA_SOURCE_CATALOG]

    def test_merge_appends_injected(self) -> None:
        """显式给出注入记录：内建在前、注入顺延。"""
        merged = merge_data_source_records(
            ConcurrentStableList((_record("a"),)),
            ConcurrentStableList((_record("b"),)),
        )

        assert [item.data_source_key for item in merged] == ["a", "b"]

    def test_reset_clears_injected(self) -> None:
        """复位后只剩平台内建清单。"""
        register_data_source_records((_record("biz_dept"),))
        reset_data_source_records()

        assert len(data_source_records_view()) == len(DATA_SOURCE_CATALOG)


class TestRegistryQuery(_RegistryCase):
    """注册表的取数与标识集合。"""

    def test_default_records_use_merged_view(self) -> None:
        """缺省取合并视图（含已装载产品条目）。"""
        register_data_source_records((_record("biz_dept"),))

        registry = DataSourceRegistry()

        assert registry.get("biz_dept") is not None

    def test_catalog_records_is_copy(self) -> None:
        """全量记录返回副本（调用方增删不影响注册表）。"""
        registry = DataSourceRegistry(ConcurrentStableList((_record("a"),)))
        records = registry.catalog_records()

        records.add(_record("b"))

        assert [item.data_source_key for item in registry.catalog_records()] == ["a"]

    def test_keys_and_lookup(self) -> None:
        """标识集合去重保序；未命中返回 None。"""
        registry = DataSourceRegistry(ConcurrentStableList((_record("a"), _record("b"))))

        assert list(registry.keys()) == ["a", "b"]
        assert registry.get("b") is not None
        assert registry.get("missing") is None


class TestValidateRecords(_RegistryCase):
    """离线校验：标识 / 名称 / 出口 / 类型 / 来源 / 白名单 / 策略。"""

    def test_valid_record_passes(self) -> None:
        """合法条目：无问题。"""
        assert not _issues(ConcurrentStableList((_record(),)))

    def test_invalid_key_format(self) -> None:
        """标识格式非法（大写 / 数字开头）。"""
        issues = _issues(ConcurrentStableList((_record("Demo"),)))

        assert len(issues) == 1
        assert "标识格式非法" in issues[0]

    def test_duplicate_key(self) -> None:
        """标识重复登记。"""
        issues = _issues(ConcurrentStableList((_record("dup"), _record("dup", name="另一条"))))

        assert len(issues) == 1
        assert "标识重复" in issues[0]

    def test_missing_name_or_outlet(self) -> None:
        """名称或数据出口缺失。"""
        issues = _issues(ConcurrentStableList((_record(name="", data_source=""),)))

        assert len(issues) == 2
        assert any("名称缺失" in item for item in issues)
        assert any("出口标识缺失" in item for item in issues)

    def test_kind_outside_given_domain(self) -> None:
        """类型不在给定值域（清单未装载时跳过，装载时必须拦）。"""
        record = _record("custom", kind="report")

        assert not _issues(ConcurrentStableList((record,)))

        issues = _validate(ConcurrentStableList((record,)), kinds=("dict", "form"))

        assert len(issues) == 1
        assert "类型取值非法" in issues[0]

    def test_invalid_origin(self) -> None:
        """来源取值非法。"""
        issues = _issues(ConcurrentStableList((_record(origin="vendor"),)))

        assert len(issues) == 1
        assert "来源取值非法" in issues[0]

    def test_product_origin_requires_product_key(self) -> None:
        """产品来源必须带产品标识。"""
        issues = _issues(ConcurrentStableList((_record(origin="product"),)))

        assert len(issues) == 1
        assert "产品来源缺产品标识" in issues[0]

    def test_invalid_allowlist_field(self) -> None:
        """白名单字段名格式非法。"""
        issues = _issues(ConcurrentStableList((_record(allowlist=("code", "Bad")),)))

        assert len(issues) == 1
        assert "白名单字段名格式非法" in issues[0]

    def test_invalid_strategy(self) -> None:
        """策略取值非法。"""
        issues = _issues(ConcurrentStableList((_record(strategies=("delete",)),)))

        assert len(issues) == 1
        assert "策略取值非法" in issues[0]

    def test_form_kind_is_accepted(self) -> None:
        """表单类型条目合法（类型不限于字典）。"""
        assert not _validate(ConcurrentStableList((_record(kind=DATA_SOURCE_KIND_FORM),)), kinds=("dict", "form"))


class TestValidateQuota(_RegistryCase):
    """配额投影条目的专项校验。"""

    def test_valid_quota_record_passes(self) -> None:
        """合法配额条目：无问题。"""
        assert not _issues(ConcurrentStableList((_quota_record(),)))

    def test_platform_origin_is_rejected(self) -> None:
        """配额投影须由产品声明（平台不得代声明）。"""
        issues = _issues(ConcurrentStableList((dataclasses.replace(_quota_record(), origin="platform"),)))

        assert any("配额投影须由产品声明" in item for item in issues)

    def test_path_must_be_internal_contract(self) -> None:
        """取数路径须为内部公开契约完整路径。"""
        issues = _issues(ConcurrentStableList((dataclasses.replace(_quota_record(), path="/ops/quota"),)))

        assert any("取数路径须为内部公开契约完整路径" in item for item in issues)

    def test_dimensions_required(self) -> None:
        """配额维度缺失。"""
        issues = _issues(
            ConcurrentStableList((dataclasses.replace(_quota_record(), quota_dimensions=ConcurrentStableFrozenList()),))
        )

        assert any("配额维度缺失" in item for item in issues)

    def test_dimension_keys_are_validated(self) -> None:
        """维度键格式非法与重复。"""
        issues = _issues(
            ConcurrentStableList(
                (
                    dataclasses.replace(
                        _quota_record(),
                        quota_dimensions=ConcurrentStableFrozenList(("Bad", "dup", "dup")),
                    ),
                )
            )
        )

        assert any("配额维度键格式非法" in item for item in issues)
        assert any("配额维度键重复" in item for item in issues)

    def test_unit_and_period_are_validated(self) -> None:
        """单位与周期取值非法（未给也算非法）。"""
        issues = _issues(
            ConcurrentStableList((dataclasses.replace(_quota_record(), quota_unit="items", quota_period="week"),))
        )

        assert any("配额单位取值非法" in item for item in issues)
        assert any("配额周期取值非法" in item for item in issues)

    def test_limits_must_be_non_negative(self) -> None:
        """软限与硬限不得为负。"""
        issues = _issues(
            ConcurrentStableList((dataclasses.replace(_quota_record(), quota_soft_limit=-1, quota_hard_limit=-2),))
        )

        assert any("配额软限不得为负" in item for item in issues)
        assert any("配额硬限不得为负" in item for item in issues)

    def test_soft_limit_must_not_exceed_hard(self) -> None:
        """软限不得大于硬限。"""
        issues = _issues(
            ConcurrentStableList((dataclasses.replace(_quota_record(), quota_soft_limit=20, quota_hard_limit=10),))
        )

        assert any("配额软限不得大于硬限" in item for item in issues)

    def test_outlet_first_segment_must_be_product_key(self) -> None:
        """取数实现首段须为声明方产品键。"""
        issues = _issues(ConcurrentStableList((dataclasses.replace(_quota_record(), data_source="mdm.ops.quota"),)))

        assert any("取数实现首段须为声明方产品键" in item for item in issues)
