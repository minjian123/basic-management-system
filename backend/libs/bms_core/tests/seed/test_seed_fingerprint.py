"""内容指纹（16-3）：入指纹要素、规范化与拒绝分支。

口径（16-3 详设 §2）：声明要素只算**影响写入结果**的字段；数据文件行连同行级保留列与校正条件
入指纹，行序参与计算；`declared_version`、依赖顺序、适用环境、说明、`op`、数据文件路径一律不入。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
)
from bms_core.core.exceptions import ParamError
from bms_core.seed.datafile import DataPackage, DataRef, DataRow, DataSecret
from bms_core.seed.fingerprint import canonical, fingerprint_of, seed_fingerprint
from bms_core.services.module_registry import SeedRecord
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3535)


def _record(**fields: object) -> SeedRecord:
    """造一条默认合法的**代码**种子声明（写平台库、版本 1）。

    声明要素类用例用代码载体：指纹只覆盖声明，不需要数据文件。
    """
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "name": "seed-fingerprint-demo",
            "module": "bms_core.tenant.seed.codes",
            "entry": "seed_product_codes_entry",
            "service": "platform",
            "db_key": "platform_platform",
            "kind": "code",
            "policy": "",
            "declared_version": 1,
        }
    )
    base.update(fields.items())
    return SeedRecord(**cast("Any", base))


def _data_record(**fields: object) -> SeedRecord:
    """造一条默认合法的**数据**种子声明（数据行类用例用）。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "name": "seed-fingerprint-data",
            "module": "bms_core.seed.executor",
            "entry": "run_data_seed",
            "service": "platform",
            "db_key": "platform_platform",
            "kind": "data",
            "data_file": "tests/demo.toml",
            "policy": "insert_only",
            "declared_version": 1,
        }
    )
    base.update(fields.items())
    return SeedRecord(**cast("Any", base))


def _row(**fields: object) -> DataRow:
    """造一条默认合法的数据行（归档策略表）。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "table": "sys_archive_policy",
            "key": ConcurrentStableFrozenDict({"table_name": "demo"}),
            "values": ConcurrentStableFrozenDict({"threshold_days": 30}),
        }
    )
    base.update(fields.items())
    return DataRow(**cast("Any", base))


def _package(*rows: DataRow, exclusive: bool = False) -> DataPackage:
    """按行集构造数据包。"""
    return DataPackage(rows=ConcurrentStableFrozenList(rows), exclusive=exclusive)


class TestDeclarationFacts(UnitCase):
    """声明要素：只有影响写入结果的字段入指纹。"""

    def test_version_is_not_part_of_fingerprint(self) -> None:
        """升版本不改指纹（版本与内容分开）。"""
        assert seed_fingerprint(_record(declared_version=1)) == seed_fingerprint(_record(declared_version=9))

    def test_metadata_is_not_part_of_fingerprint(self) -> None:
        """依赖顺序 / 环境 / 说明 / 操作名 / 数据文件路径不入指纹。"""
        left = _record()
        right = _record(
            after=ConcurrentStableFrozenList(("other-seed",)),
            environments=ConcurrentStableFrozenList(("dev",)),
            description="改一句说明",
            op="renamed-op",
            data_file="tests/renamed.toml",
        )
        assert seed_fingerprint(left) == seed_fingerprint(right)

    def test_write_affecting_fields_change_fingerprint(self) -> None:
        """幂等口径 / 保留列 / 目标表 / 归属与库键变化都会改指纹。"""
        base = seed_fingerprint(_record())
        variants = (
            _record(policy="correct"),
            _record(preserve=ConcurrentStableFrozenList(("status",))),
            _record(tables=ConcurrentStableFrozenDict({"sys_archive_policy": "table_name"})),
            _record(owner_level="product"),
            _record(service="tenant"),
            _record(db_key="tenant_{tenant}"),
            _record(name="seed-fingerprint-other"),
        )
        for variant in variants:
            assert seed_fingerprint(variant) != base

    def test_explicit_and_derived_db_kind_match(self) -> None:
        """`db_kind` 留空与显式写同值语义相同，不因此判冲突。"""
        assert seed_fingerprint(_record(db_kind="platform")) == seed_fingerprint(_record(db_kind=""))

    def test_preserve_order_does_not_matter(self) -> None:
        """保留列是集合语义，声明顺序不同不得改指纹。"""
        left = _record(preserve=ConcurrentStableFrozenList(("status", "remark")))
        right = _record(preserve=ConcurrentStableFrozenList(("remark", "status")))
        assert seed_fingerprint(left) == seed_fingerprint(right)


class TestDataFacts(UnitCase):
    """数据文件行：内容、顺序、行级条件与占位符。"""

    def test_same_rows_any_key_order(self) -> None:
        """同一内容、映射键构造顺序不同 → 同指纹。"""
        left = _row(values=ConcurrentStableFrozenDict({"threshold_days": 30, "remark": "初版"}))
        right = _row(values=ConcurrentStableFrozenDict({"remark": "初版", "threshold_days": 30}))
        assert seed_fingerprint(_data_record(), _package(left)) == seed_fingerprint(_data_record(), _package(right))

    def test_row_order_matters(self) -> None:
        """行序参与计算：重排视为内容变化（顺序影响插入与引用解析）。"""
        first = _row(key=ConcurrentStableFrozenDict({"table_name": "a"}))
        second = _row(key=ConcurrentStableFrozenDict({"table_name": "b"}))
        assert seed_fingerprint(_data_record(), _package(first, second)) != seed_fingerprint(
            _data_record(), _package(second, first)
        )

    def test_row_level_guard_and_preserve_matter(self) -> None:
        """行级校正条件与行级保留列改变写入结果，必须改指纹。"""
        plain = _row()
        guarded = _row(update_when=ConcurrentStableFrozenDict({"status": "enabled"}))
        preserved = _row(preserve=ConcurrentStableFrozenList(("status",)))
        base = seed_fingerprint(_data_record(), _package(plain))
        assert seed_fingerprint(_data_record(), _package(guarded)) != base
        assert seed_fingerprint(_data_record(), _package(preserved)) != base

    def test_exclusive_flag_matters(self) -> None:
        """`exclusive`（独占表声明）改变清退范围，入指纹。"""
        assert seed_fingerprint(_data_record(), _package(_row())) != seed_fingerprint(
            _data_record(), _package(_row(), exclusive=True)
        )

    def test_ref_is_declaration_only(self) -> None:
        """`$ref` 只入声明（表 / 列 / 自然键），不解析为运行期主键。"""
        ref = DataRef(
            table="sys_archive_policy",
            key=ConcurrentStableFrozenDict({"table_name": "parent"}),
            column="id",
        )
        row = _row(values=ConcurrentStableFrozenDict({"remark": ref}))
        same = _row(
            values=ConcurrentStableFrozenDict(
                {
                    "remark": DataRef(
                        table="sys_archive_policy",
                        key=ConcurrentStableFrozenDict({"table_name": "parent"}),
                        column="id",
                    )
                }
            )
        )
        other_column = _row(
            values=ConcurrentStableFrozenDict(
                {
                    "remark": DataRef(
                        table="sys_archive_policy",
                        key=ConcurrentStableFrozenDict({"table_name": "parent"}),
                        column="table_name",
                    )
                }
            )
        )
        assert seed_fingerprint(_data_record(), _package(row)) == seed_fingerprint(_data_record(), _package(same))
        assert seed_fingerprint(_data_record(), _package(row)) != seed_fingerprint(
            _data_record(), _package(other_column)
        )

    def test_secret_uses_reference_only(self) -> None:
        """`$secret` 只入占位名（真实值不进指纹）。"""
        left = _row(values=ConcurrentStableFrozenDict({"remark": DataSecret(reference="demo.password")}))
        same = _row(values=ConcurrentStableFrozenDict({"remark": DataSecret(reference="demo.password")}))
        other = _row(values=ConcurrentStableFrozenDict({"remark": DataSecret(reference="demo.token")}))
        assert seed_fingerprint(_data_record(), _package(left)) == seed_fingerprint(_data_record(), _package(same))
        assert seed_fingerprint(_data_record(), _package(left)) != seed_fingerprint(_data_record(), _package(other))


class TestCanonical(UnitCase):
    """规范化：类型、时间、小数与非法值。"""

    def test_time_is_utc_to_second(self) -> None:
        """时间统一 UTC、秒级：微秒与时区写法不影响结果。"""
        moment = datetime(2026, 12, 13, 8, 30, 0)
        same = datetime(2026, 12, 13, 9, 30, 0, 123456, tzinfo=timezone(timedelta(hours=1)))
        assert canonical(moment) == canonical(same)

    def test_null_preserved(self) -> None:
        """`null` 保留（不转空串、不丢键）。"""
        assert canonical(None) is None
        assert canonical({"a": None}) == {"a": None}

    def test_date_without_time(self) -> None:
        """纯日期按当日零点归一（与时间同一口径）。"""
        assert canonical(date(2026, 12, 13)) == {"$ts": "2026-12-13T00:00:00"}

    def test_decimal_trailing_zero(self) -> None:
        """小数归一化：`1.50` 与 `1.5` 同值。"""
        assert canonical(Decimal("1.50")) == canonical(1.5)

    def test_negative_zero_normalized(self) -> None:
        """负零归一为 `0`（避免同一数值两种写法）。"""
        assert canonical(Decimal("-0")) == canonical(Decimal("0"))

    def test_bool_and_int_differ(self) -> None:
        """布尔与整数不混同（`True` 不等于 `1`）。"""
        assert fingerprint_of(True) != fingerprint_of(1)

    def test_string_trailing_whitespace_trimmed(self) -> None:
        """字符串只去行尾空白。"""
        assert canonical("abc  ") == canonical("abc")
        assert canonical(" abc") != canonical("abc")

    def test_unsupported_type_fails_closed(self) -> None:
        """不可规范化的类型直接报错，不静默转字符串。"""
        with pytest.raises(ParamError, match="无法规范化"):
            canonical({"a", "b"})


class TestShapeRules(UnitCase):
    """载体与数据包的配套关系。"""

    def test_data_requires_package(self) -> None:
        """数据载体缺数据包 → 报错（fail-closed）。"""
        with pytest.raises(ParamError, match="需要数据文件解析结果"):
            seed_fingerprint(_data_record())

    def test_code_rejects_package(self) -> None:
        """代码载体不应传数据包。"""
        record = _record(kind="code", data_file="")
        with pytest.raises(ParamError, match="不应传入数据文件"):
            seed_fingerprint(record, _package(_row()))

    def test_code_fingerprint_needs_no_rows(self) -> None:
        """代码载体只按声明要素取指纹，且稳定。"""
        record = _record(kind="code", data_file="")
        assert seed_fingerprint(record) == seed_fingerprint(record)
