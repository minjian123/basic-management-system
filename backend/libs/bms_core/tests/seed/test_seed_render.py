"""双形态交付与脚本渲染（16-4）：渲染管线、方言字面量、幂等守卫与两形态一致性。

口径见 16-4 详细设计；用例编号 3536 由平台登记取得。
真库部分只连共享 PostgreSQL：两形态写同一张表、按测试命名空间清理自造行，不整表清空、不重建库。
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import Column, DateTime, MetaData, String, Table, delete, select, text, update
from sqlalchemy.exc import IntegrityError

from bms_core.config.models import SysConfig
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.models.base import Base
from bms_core.models.platform.permission_meta import SysBusiness, SysBusinessI18n
from bms_core.models.platform.role import SysDataScope
from bms_core.models.platform.seed_ledger import SysSeedLedger
from bms_core.registry.products import parse_seed_record
from bms_core.seed.datafile import DataPackage, DataRef, DataRow, DataSecret, load_data_file
from bms_core.seed.executor import run_data_package
from bms_core.seed.render import (
    DialectNotImplementedError,
    RenderedSeed,
    RenderError,
    RenderManifestEntry,
    UnknownDialectError,
    dumps_render_manifest,
    get_dialect,
    render_seed,
    script_row_id,
)
from bms_core.seed.render.dialects.base import BaseDialect
from bms_core.seed.render.dialects.postgres import PostgresDialect
from bms_core.seed.render.dialects.sqlite import SqliteDialect
from bms_core.seed.render.literal import ScriptLiteralError, decimal_text, sqlite_id_text
from bms_core.services.module_registry import SeedRecord
from bms_core.testing.case import DbCase, UnitCase

pytestmark = pytest.mark.kiwi_id(3536)

_RESERVED_BASE = 1 << 125
_RESERVED_MAX = (1 << 126) - 1


def _tables() -> ConcurrentStableFrozenDict[str, Table]:
    """取当前元数据里的全部表（渲染器入参）。

    Returns:
        ConcurrentStableFrozenDict[str, Table]: 表名 → 表元数据。
    """
    return ConcurrentStableFrozenDict(Base.metadata.tables)


def _record(
    name: str = "test-render",
    *,
    policy: str = "correct",
    kind: str = "data",
    data: str = "test/placeholder.toml",
    version: int = 1,
    preserve: ConcurrentStableFrozenList[str] | None = None,
) -> SeedRecord:
    """构造种子声明（走装载期同一解析入口）。

    Args:
        name: 种子名。
        policy: 幂等口径。
        kind: 载体。
        data: 数据文件相对路径。
        version: 声明版本。
        preserve: 种子级保留列。

    Returns:
        SeedRecord: 声明记录。
    """
    raw: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "name": name,
            "kind": kind,
            "data": data,
            "module": "test.seed",
            "entry": "run",
            "code_reason": "用例派生" if kind == "code" else "",
            "service": "platform",
            "db_key": "platform_platform",
            "db_kind": "platform",
            "owner_level": "platform",
            "declared_version": version,
            "policy": policy,
            "preserve": list(preserve or ConcurrentStableFrozenList()),
        }
    )
    return parse_seed_record(raw, scope="用例")


def _row(
    table: str,
    key: ConcurrentStableFrozenDict[str, object],
    values: ConcurrentStableFrozenDict[str, object],
    *,
    preserve: ConcurrentStableFrozenList[str] | None = None,
    update_when: ConcurrentStableFrozenDict[str, object] | None = None,
) -> DataRow:
    """构造一行数据（跳过文件解析，直接验证渲染分支）。

    Args:
        table: 目标表。
        key: 自然键。
        values: 期望值。
        preserve: 行级保留列。
        update_when: 行级校正条件。

    Returns:
        DataRow: 数据行。
    """
    return DataRow(
        table=table,
        key=key,
        values=values,
        preserve=preserve or ConcurrentStableFrozenList(),
        update_when=update_when or ConcurrentStableFrozenDict(),
    )


def _package(seed: str, rows: ConcurrentStableFrozenList[DataRow] | None = None) -> DataPackage:
    """构造数据包。

    Args:
        seed: 种子名。
        rows: 行。

    Returns:
        DataPackage: 数据包。
    """
    return DataPackage(seed=seed, rows=rows or ConcurrentStableFrozenList())


def _probe_table() -> Table:
    """构造无 `updated_at` / `deleted_at` 的探针表（覆盖渲染器的审计列分支）。"""
    metadata = MetaData()
    return Table(
        "t6_probe",
        metadata,
        Column("id", String(64), primary_key=True),
        Column("code", String(64), nullable=False),
        Column("value", String(128), nullable=False),
    )


def _with_probe_tables() -> ConcurrentStableFrozenDict[str, Table]:
    """在现有表集合上追加探针表。"""
    merged: ConcurrentStableDict[str, Table] = ConcurrentStableDict(dict(_tables()))
    merged.set("t6_probe", _probe_table())
    return ConcurrentStableFrozenDict(merged)


def _config_row(code: str = "test.key", *, status: str = "enabled") -> DataRow:
    """构造 sys_config 行。
    Args:
        code: 参数键。
        status: 状态。

    Returns:
        DataRow: 数据行。
    """
    return _row(
        "sys_config",
        ConcurrentStableFrozenDict({"code": code}),
        ConcurrentStableFrozenDict(
            {"form_key": "config", "name": "", "status": status, "value": "1", "is_overridden": False, "remark": "用例"}
        ),
    )


class TestLiteralRendering(UnitCase):
    """字面量边界：引号 / 布尔 / JSON / 38 位 ID / 时间 / NULL。"""

    config_table: Table
    data_scope_table: Table
    pg: BaseDialect
    sqlite: BaseDialect

    async def setup_layer(self) -> None:
        """取列元数据。"""
        await super().setup_layer()
        self.config_table = Base.metadata.tables[SysConfig.__tablename__]
        self.data_scope_table = Base.metadata.tables[SysDataScope.__tablename__]
        self.pg: BaseDialect = PostgresDialect()
        self.sqlite: BaseDialect = SqliteDialect()

    def test_string_quote_and_null(self) -> None:
        """字符串单引号双写；NULL 直出。"""
        assert self.pg.literal("O'Reilly", self.config_table.c["code"]) == "'O''Reilly'"
        assert self.pg.literal(None, self.config_table.c["code"]) == "NULL"

    def test_boolean_differs_by_dialect(self) -> None:
        """布尔：PostgreSQL `TRUE/FALSE`，SQLite `1/0`。"""
        column = self.config_table.c["is_overridden"]
        assert self.pg.literal(True, column) == "TRUE"
        assert self.pg.literal(False, column) == "FALSE"
        assert self.sqlite.literal(True, column) == "1"
        assert self.sqlite.literal(False, column) == "0"

    def test_snowflake_id_shape_differs_by_dialect(self) -> None:
        """38 位 ID：PostgreSQL 数字、SQLite 补零文本。"""
        column = self.config_table.c["id"]
        assert self.pg.literal(123, column) == "123"
        assert self.sqlite.literal(123, column) == f"'{sqlite_id_text(123)}'"
        assert len(sqlite_id_text(123)) == 38

    def test_json_literal_with_and_without_cast(self) -> None:
        """JSON：PostgreSQL 显式 `::json`，SQLite 纯文本。"""
        value = ConcurrentStableFrozenList([ConcurrentStableFrozenDict({"a": 1})])
        column = self.data_scope_table.c["config"]
        assert self.pg.literal(value, column) == "'[{\"a\": 1}]'::json"
        assert self.sqlite.literal(value, column) == "'[{\"a\": 1}]'"

    def test_timestamp_and_decimal(self) -> None:
        """时间统一 UTC 秒级文本；小数去尾零。"""
        moment = datetime(2026, 1, 2, 3, 4, 5, 999999, tzinfo=UTC)
        assert self.pg.literal(moment, self.config_table.c["created_at"]) == "'2026-01-02 03:04:05'"
        assert self.pg.literal(Decimal("1.50"), self.config_table.c["value"]) == "1.5"

    def test_unknown_value_type_is_rejected(self) -> None:
        """无法渲染的类型 fail-closed。"""
        with pytest.raises(ScriptLiteralError, match="无法渲染"):
            self.pg.literal(object(), self.config_table.c["value"])

    def test_integer_and_negative_zero(self) -> None:
        """整数走十进制；负零归一为 0。"""
        assert self.pg.literal(5, self.config_table.c["is_overridden"]) == "5"
        assert decimal_text(Decimal("-0")) == "0"

    def test_base_dialect_contract_is_fail_closed(self) -> None:
        """基类未覆写的方言能力一律抛 NotImplementedError（子类必须实现）。"""
        base = BaseDialect()
        with pytest.raises(NotImplementedError):
            base.bool_literal(True)
        with pytest.raises(NotImplementedError):
            base.json_literal({"a": 1})
        with pytest.raises(NotImplementedError):
            base.id_literal(1)
        with pytest.raises(NotImplementedError):
            base.now_expr()
        with pytest.raises(NotImplementedError):
            base.null_equal("c", "1")
        with pytest.raises(NotImplementedError):
            base.null_differs("c", "1")


class TestStatementShape(UnitCase):
    """语句模板：守卫顺序、preserve、默认值、敏感值、引用与失败分支。"""

    def test_correct_policy_statement_order_and_guards(self) -> None:
        """correct：冲突守卫在前，校正跳过 preserve，插入带存在性守卫与标量默认值。"""
        record = _record("test-correct", policy="correct", preserve=ConcurrentStableFrozenList(["status"]))
        rendered = render_seed(
            record,
            _package(record.name, ConcurrentStableFrozenList([_config_row()])),
            dialect_name="postgres",
            tables=_tables(),
        )
        statements = list(rendered.statements)
        assert statements[0].startswith('UPDATE "sys_seed_ledger"')
        assert 'SET "content_hash" = NULL' in statements[0]
        update_statement = next(item for item in statements if item.startswith('UPDATE "sys_config"'))
        assert '"status" =' not in update_statement
        assert "IS DISTINCT FROM" in update_statement
        assert "IS NOT DISTINCT FROM 'test.key'" in update_statement
        insert_statement = next(item for item in statements if item.startswith('INSERT INTO "sys_config"'))
        assert 'WHERE NOT EXISTS (SELECT 1 FROM "sys_config"' in insert_statement
        assert "'enabled'" in insert_statement
        assert rendered.text.startswith("-- 种子：test-correct")
        assert "生成时间" not in rendered.text
        assert rendered.content_hash in rendered.text
        ledger_update = statements[-2]
        assert "\"source\" = 'script'" in ledger_update
        assert '"inserted_count" = 0' in ledger_update
        assert statements[-1].startswith('INSERT INTO "sys_seed_ledger"')

    def test_insert_only_has_no_update(self) -> None:
        """insert_only 只生成插入语句。"""
        record = _record("test-insert", policy="insert_only")
        rendered = render_seed(
            record,
            _package(record.name, ConcurrentStableFrozenList([_config_row()])),
            dialect_name="sqlite",
            tables=_tables(),
        )
        assert not any(item.startswith('UPDATE "sys_config"') for item in rendered.statements)
        assert any(item.startswith('INSERT INTO "sys_config"') for item in rendered.statements)

    def test_retirable_appends_retire_statement(self) -> None:
        """retirable 末尾追加清退语句（单列自然键、软删除）。"""
        record = _record("test-retire", policy="retirable")
        row = _row(
            "sys_archive_policy",
            ConcurrentStableFrozenDict({"table_name": "sys_operation_log"}),
            ConcurrentStableFrozenDict(
                {
                    "time_field": "occurred_at",
                    "threshold_days": 30,
                    "retention_days": 60,
                    "target": "archive_db",
                    "batch_size": 500,
                    "require_chain": False,
                    "remark": None,
                }
            ),
        )
        second = _row(
            "sys_archive_policy",
            ConcurrentStableFrozenDict({"table_name": "sys_login_log"}),
            ConcurrentStableFrozenDict(
                {
                    "time_field": "occurred_at",
                    "threshold_days": 30,
                    "retention_days": 60,
                    "target": "archive_db",
                    "batch_size": 500,
                    "require_chain": False,
                    "remark": None,
                }
            ),
        )
        rendered = render_seed(
            record,
            _package(record.name, ConcurrentStableFrozenList([row, second])),
            dialect_name="postgres",
            tables=_tables(),
        )
        retire = next(item for item in rendered.statements if 'SET "deleted_at"' in item)
        assert "'sys_operation_log'" in retire
        assert "'sys_login_log'" in retire
        assert '"deleted_at" IS NULL' in retire
        assert list(rendered.statements).index(retire) < len(rendered.statements) - 2

    def test_all_preserved_values_skip_update(self) -> None:
        """值列全在 preserve 内时不生成校正语句（与执行器「无变化即跳过」一致）。"""
        row = _row(
            "sys_config",
            ConcurrentStableFrozenDict({"code": "test.preserve"}),
            ConcurrentStableFrozenDict(
                {
                    "form_key": "config",
                    "name": "",
                    "status": "enabled",
                    "value": "1",
                    "is_overridden": False,
                    "remark": None,
                }
            ),
            preserve=ConcurrentStableFrozenList(["form_key", "name", "status", "value", "is_overridden", "remark"]),
        )
        record = _record("test-preserve", policy="correct")
        rendered = render_seed(
            record, _package(record.name, ConcurrentStableFrozenList([row])), dialect_name="postgres", tables=_tables()
        )
        assert not any(item.startswith('UPDATE "sys_config"') for item in rendered.statements)
        assert any(item.startswith('INSERT INTO "sys_config"') for item in rendered.statements)

    def test_retirable_rejects_multi_column_key(self) -> None:
        """retirable 仅支持单列自然键。"""
        row = _row(
            "sys_business_i18n",
            ConcurrentStableFrozenDict({"mid": 1, "locale": "zh-CN"}),
            ConcurrentStableFrozenDict({"name": "子行"}),
        )
        with pytest.raises(RenderError, match="仅支持单列自然键"):
            render_seed(
                _record("test-retire-multi", policy="retirable"),
                _package("test-retire-multi", ConcurrentStableFrozenList([row])),
                dialect_name="postgres",
                tables=_tables(),
            )

    def test_retirable_requires_soft_delete_column(self) -> None:
        """目标表无软删除列时拒绝清退。"""
        fake = Table("fake_no_soft_delete", MetaData(), Column("code", String(32), primary_key=True))
        mapping: ConcurrentStableDict[str, Table] = ConcurrentStableDict(Base.metadata.tables)
        mapping.set("fake_no_soft_delete", fake)
        row = _row("fake_no_soft_delete", ConcurrentStableFrozenDict({"code": "x"}), ConcurrentStableFrozenDict())
        with pytest.raises(RenderError, match="无软删除列"):
            render_seed(
                _record("test-retire-soft", policy="retirable"),
                _package("test-retire-soft", ConcurrentStableFrozenList([row])),
                dialect_name="postgres",
                tables=ConcurrentStableFrozenDict(mapping),
            )

    def test_retirable_without_updated_at_sets_only_deleted_at(self) -> None:
        """目标表无 `updated_at` 时清退只写 `deleted_at`。"""
        fake = Table(
            "fake_soft_delete_only",
            MetaData(),
            Column("code", String(32), primary_key=True),
            Column("deleted_at", DateTime, nullable=True),
        )
        mapping: ConcurrentStableDict[str, Table] = ConcurrentStableDict(Base.metadata.tables)
        mapping.set("fake_soft_delete_only", fake)
        row = _row("fake_soft_delete_only", ConcurrentStableFrozenDict({"code": "x"}), ConcurrentStableFrozenDict())
        rendered = render_seed(
            _record("test-retire-soft-only", policy="retirable"),
            _package("test-retire-soft-only", ConcurrentStableFrozenList([row])),
            dialect_name="sqlite",
            tables=ConcurrentStableFrozenDict(mapping),
        )
        retire = next(item for item in rendered.statements if 'SET "deleted_at"' in item)
        assert '"updated_at"' not in retire

    def test_missing_non_null_and_dynamic_defaults_fail(self) -> None:
        """非空列缺值 / 缺可复现标量默认值时生成期失败。"""
        missing = _row(
            "sys_data_scope",
            ConcurrentStableFrozenDict({"mid": 1, "data_source_key": "x"}),
            ConcurrentStableFrozenDict({"config": ConcurrentStableFrozenList()}),
        )
        with pytest.raises(RenderError, match="既未在数据文件给出"):
            render_seed(
                _record("test-missing"),
                _package("test-missing", ConcurrentStableFrozenList([missing])),
                dialect_name="postgres",
                tables=_tables(),
            )
        dynamic = _row(
            "sys_data_scope",
            ConcurrentStableFrozenDict({"mid": 1, "data_source_key": "x"}),
            ConcurrentStableFrozenDict({"policy_type": "select"}),
        )
        with pytest.raises(RenderError, match="没有可复现的标量默认值"):
            render_seed(
                _record("test-dynamic"),
                _package("test-dynamic", ConcurrentStableFrozenList([dynamic])),
                dialect_name="postgres",
                tables=_tables(),
            )

    def test_secret_placeholder_has_comment_and_no_plaintext(self) -> None:
        """敏感值只写占位并附注释，不落真实凭据。"""
        row = _row(
            "sys_config",
            ConcurrentStableFrozenDict({"code": "test.secret"}),
            ConcurrentStableFrozenDict(
                {
                    "form_key": "config",
                    "name": "",
                    "status": "enabled",
                    "value": DataSecret(reference="demo.client_secret"),
                    "is_overridden": False,
                    "remark": None,
                }
            ),
        )
        record = _record("test-secret", policy="correct")
        rendered = render_seed(
            record, _package(record.name, ConcurrentStableFrozenList([row])), dialect_name="postgres", tables=_tables()
        )
        assert "'__BMS_SECRET__'" in rendered.text
        assert "-- 敏感值：demo.client_secret 由执行器生成" in rendered.text
        assert "s3cr3t" not in rendered.text

    def test_ref_renders_subquery_and_nested_ref(self) -> None:
        """`$ref` 渲染为按自然键取列的子查询；引用键内可再嵌套引用。"""
        parent = _row(
            "sys_business",
            ConcurrentStableFrozenDict({"code": "test-parent"}),
            ConcurrentStableFrozenDict({"form_key": "test-parent", "name": "父行", "status": "enabled"}),
        )
        child = _row(
            "sys_business_i18n",
            ConcurrentStableFrozenDict(
                {
                    "mid": DataRef(
                        table="sys_business", key=ConcurrentStableFrozenDict({"code": "test-parent"}), column="id"
                    ),
                    "locale": "zh-CN",
                }
            ),
            ConcurrentStableFrozenDict({"name": "子行"}),
        )
        nested = _row(
            "sys_business_i18n",
            ConcurrentStableFrozenDict(
                {
                    "mid": DataRef(
                        table="sys_business_i18n",
                        key=ConcurrentStableFrozenDict(
                            {
                                "mid": DataRef(
                                    table="sys_business",
                                    key=ConcurrentStableFrozenDict({"code": "test-parent"}),
                                    column="id",
                                ),
                                "locale": "zh-CN",
                            }
                        ),
                        column="name",
                    ),
                    "locale": "en-US",
                }
            ),
            ConcurrentStableFrozenDict({"name": "嵌套引用"}),
        )
        record = _record("test-ref", policy="insert_only")
        rendered = render_seed(
            record,
            _package(record.name, ConcurrentStableFrozenList([parent, child, nested])),
            dialect_name="postgres",
            tables=_tables(),
        )
        assert rendered.text.count('(SELECT "id" FROM "sys_business"') == 4
        assert rendered.text.count('(SELECT "name" FROM "sys_business_i18n"') == 2
        assert "WHERE \"code\" IS NOT DISTINCT FROM 'test-parent'" in rendered.text

    def test_parent_must_precede_child(self) -> None:
        """父行后置即生成失败（与执行器逐行解析口径一致）。"""
        child = _row(
            "sys_business_i18n",
            ConcurrentStableFrozenDict(
                {
                    "mid": DataRef(table="sys_business", key=ConcurrentStableFrozenDict({"code": "late"}), column="id"),
                    "locale": "zh-CN",
                }
            ),
            ConcurrentStableFrozenDict({"name": "子行"}),
        )
        parent = _row(
            "sys_business",
            ConcurrentStableFrozenDict({"code": "late"}),
            ConcurrentStableFrozenDict({"form_key": "late", "name": "父行", "status": "enabled"}),
        )
        with pytest.raises(RenderError, match="父行必须先于子行"):
            render_seed(
                _record("test-order"),
                _package("test-order", ConcurrentStableFrozenList([child, parent])),
                dialect_name="postgres",
                tables=_tables(),
            )

    def test_duplicate_and_missing_ref_target_are_rejected(self) -> None:
        """自然键重复 / 引用目标不在同包均 fail-closed。"""
        row = _config_row()
        with pytest.raises(RenderError, match="自然键重复"):
            render_seed(
                _record("test-dup"),
                _package("test-dup", ConcurrentStableFrozenList([row, row])),
                dialect_name="postgres",
                tables=_tables(),
            )
        orphan = _row(
            "sys_business_i18n",
            ConcurrentStableFrozenDict(
                {
                    "mid": DataRef(
                        table="sys_business", key=ConcurrentStableFrozenDict({"code": "absent"}), column="id"
                    ),
                    "locale": "zh-CN",
                }
            ),
            ConcurrentStableFrozenDict({"name": "子行"}),
        )
        with pytest.raises(RenderError, match="引用目标不在同包"):
            render_seed(
                _record("test-orphan"),
                _package("test-orphan", ConcurrentStableFrozenList([orphan])),
                dialect_name="postgres",
                tables=_tables(),
            )

    def test_nested_ref_or_secret_in_json_is_rejected(self) -> None:
        """JSON 结构内嵌引用 / 敏感值暂不支持脚本渲染，生成期失败。"""
        parent = _row(
            "sys_business",
            ConcurrentStableFrozenDict({"code": "json-parent"}),
            ConcurrentStableFrozenDict({"form_key": "json-parent", "name": "父行", "status": "enabled"}),
        )
        nested_ref = _row(
            "sys_data_scope",
            ConcurrentStableFrozenDict(
                {
                    "mid": DataRef(
                        table="sys_business", key=ConcurrentStableFrozenDict({"code": "json-parent"}), column="id"
                    ),
                    "data_source_key": "x",
                    "policy_type": "select",
                }
            ),
            ConcurrentStableFrozenDict(
                {
                    "config": ConcurrentStableFrozenList(
                        [
                            ConcurrentStableFrozenDict(
                                {
                                    "ref": DataRef(
                                        table="sys_business",
                                        key=ConcurrentStableFrozenDict({"code": "json-parent"}),
                                        column="name",
                                    )
                                }
                            )
                        ]
                    )
                }
            ),
        )
        with pytest.raises(RenderError, match="JSON 结构内嵌"):
            render_seed(
                _record("test-json-ref"),
                _package("test-json-ref", ConcurrentStableFrozenList([parent, nested_ref])),
                dialect_name="postgres",
                tables=_tables(),
            )
        nested_secret = _row(
            "sys_data_scope",
            ConcurrentStableFrozenDict({"mid": 1, "data_source_key": "x", "policy_type": "select"}),
            ConcurrentStableFrozenDict(
                {
                    "config": ConcurrentStableFrozenList(
                        [ConcurrentStableFrozenDict({"secret": DataSecret(reference="x")})]
                    )
                }
            ),
        )
        with pytest.raises(RenderError, match="JSON 结构内嵌"):
            render_seed(
                _record("test-json-secret"),
                _package("test-json-secret", ConcurrentStableFrozenList([nested_secret])),
                dialect_name="postgres",
                tables=_tables(),
            )

    def test_plain_json_and_no_audit_columns(self) -> None:
        """普通 JSON 对象 / 数组按字面量渲染；无审计列的表不补 `updated_at`。"""
        record = _record("test-probe", policy="correct")
        row = _row(
            "t6_probe",
            ConcurrentStableFrozenDict({"code": "x"}),
            ConcurrentStableFrozenDict({"code": "x", "value": {"a": [1, 2]}}),
        )
        rendered = render_seed(
            record,
            _package(record.name, ConcurrentStableFrozenList([row])),
            dialect_name="postgres",
            tables=_with_probe_tables(),
        )

        update = next(item for item in rendered.statements if item.startswith('UPDATE "t6_probe"'))
        assert '"updated_at"' not in update
        insert = next(item for item in rendered.statements if item.startswith('INSERT INTO "t6_probe"'))
        assert insert.startswith('INSERT INTO "t6_probe" ("id", "code", "value")')
        assert '"value"' in insert

    def test_ref_to_table_without_deleted_at(self) -> None:
        """引用目标表无 `deleted_at` 时子查询不补软删条件。"""
        record = _record("test-ref-probe", policy="insert_only")
        target = _row(
            "t6_probe",
            ConcurrentStableFrozenDict({"code": "p"}),
            ConcurrentStableFrozenDict({"value": "v"}),
        )
        row = _row(
            "sys_config",
            ConcurrentStableFrozenDict({"code": "x"}),
            ConcurrentStableFrozenDict(
                {
                    "value": DataRef(
                        table="t6_probe",
                        key=ConcurrentStableFrozenDict({"code": "p"}),
                        column="value",
                    )
                }
            ),
        )
        rendered = render_seed(
            record,
            _package(record.name, ConcurrentStableFrozenList([target, row])),
            dialect_name="postgres",
            tables=_with_probe_tables(),
        )

        insert = next(item for item in rendered.statements if item.startswith('INSERT INTO "sys_config"'))
        start = insert.index("(SELECT")
        end = insert.index("LIMIT 1)", start) + len("LIMIT 1)")
        assert '"deleted_at"' not in insert[start:end]

    def test_declaration_and_metadata_failures(self) -> None:
        """非数据载体 / 口径非法 / 种子名不一致 / 缺表缺列 / 缺台账表均 fail-closed。"""
        package = _package("test-x", ConcurrentStableFrozenList([_config_row()]))
        with pytest.raises(RenderError, match="不是数据载体"):
            render_seed(_record("test-x", kind="code"), package, dialect_name="postgres", tables=_tables())
        with pytest.raises(RenderError, match="幂等口径非法"):
            render_seed(_record("test-x", policy="bogus"), package, dialect_name="postgres", tables=_tables())
        with pytest.raises(RenderError, match="种子名不一致"):
            render_seed(_record("other"), package, dialect_name="postgres", tables=_tables())
        missing_ledger = ConcurrentStableFrozenDict({"sys_config": Base.metadata.tables["sys_config"]})
        with pytest.raises(RenderError, match="台账表"):
            render_seed(_record("test-x"), package, dialect_name="postgres", tables=missing_ledger)
        unknown_table = _row(
            "no_such_table", ConcurrentStableFrozenDict({"code": "x"}), ConcurrentStableFrozenDict({"name": "x"})
        )
        with pytest.raises(RenderError, match="未注册的表"):
            render_seed(
                _record("test-x"),
                _package("test-x", ConcurrentStableFrozenList([unknown_table])),
                dialect_name="postgres",
                tables=_tables(),
            )
        unknown_column = _row(
            "sys_config", ConcurrentStableFrozenDict({"code": "x"}), ConcurrentStableFrozenDict({"nope": "x"})
        )
        with pytest.raises(RenderError, match="不存在列"):
            render_seed(
                _record("test-x"),
                _package("test-x", ConcurrentStableFrozenList([unknown_column])),
                dialect_name="postgres",
                tables=_tables(),
            )

    def test_unimplemented_and_unknown_dialect(self) -> None:
        """MySQL / 达梦为扩展位；未知方言名单独报错。"""
        with pytest.raises(DialectNotImplementedError, match="尚未实现"):
            get_dialect("mysql")
        with pytest.raises(DialectNotImplementedError, match="尚未实现"):
            get_dialect("dm")
        with pytest.raises(UnknownDialectError, match="未知方言"):
            get_dialect("oracle")

    def test_script_row_id_reserved_band_and_stability(self) -> None:
        """脚本 ID 恒落在 126 位上半区、同键稳定、异键不同。"""
        first = script_row_id("sys_config", ConcurrentStableFrozenDict({"code": "a"}))
        again = script_row_id("sys_config", ConcurrentStableFrozenDict({"code": "a"}))
        other = script_row_id("sys_config", ConcurrentStableFrozenDict({"code": "b"}))
        assert first == again
        assert first != other
        assert _RESERVED_BASE <= first <= _RESERVED_MAX
        assert _RESERVED_BASE <= other <= _RESERVED_MAX

    def test_manifest_dumps_is_readable_and_marks_code_exception(self) -> None:
        """渲染清单可独立读取；代码例外 `renderable=false` 且带原因。"""
        code = _record("test-code", kind="code")
        entry = RenderManifestEntry(
            name=code.name,
            dialect="",
            db_kind="platform",
            owner_level="platform",
            declared_version=code.declared_version,
            policy=code.policy,
            content_hash="0" * 64,
            sql_file="",
            sql_sha256="",
            renderable=False,
            code_reason=code.code_reason,
        )
        payload = dumps_render_manifest(ConcurrentStableFrozenList([entry]))
        assert '"renderable": false' in payload
        assert '"code_reason": "用例派生"' in payload
        assert payload.endswith("\n")


class TestTwoFormsConsistency(DbCase):
    """两形态一致性：同一份声明分别经执行器与脚本写 PostgreSQL 真库，按自然键逐行业务字段一致。"""

    db_kind = "platform"

    _pcode: str
    _seed: str
    _data_file: Path
    _record: SeedRecord

    async def setup_layer(self) -> None:
        """准备命名空间。"""
        await super().setup_layer()
        self._pcode = f"zz-{self.ns.prefix}-p"
        self._seed = f"test-two-forms-{self.ns.prefix}"
        self._data_file = self._write_data_file()
        self._record = _record(self._seed, policy="correct", data=str(self._data_file))

    async def cleanup_layer(self) -> None:
        """恢复事务并清理自造行（父 / 子 / 台账）。"""
        await self.db.rollback()
        await self._delete_rows()
        await super().cleanup_layer()

    def _write_data_file(self) -> Path:
        """写合成数据文件（父行 + 子行，子行经 `$ref` 指向父行）。"""
        path = self.workdir / "two-forms.toml"
        path.write_text(
            "\n".join(
                [
                    f'seed = "{self._seed}"',
                    "[[rows]]",
                    'table = "sys_business"',
                    f'key = {{ code = "{self._pcode}" }}',
                    f'values = {{ form_key = "{self._pcode}", name = "父行", status = "enabled" }}',
                    "[[rows]]",
                    'table = "sys_business_i18n"',
                    'key = { mid = { "$ref" = { table = "sys_business", '
                    f'key = {{ code = "{self._pcode}" }}, column = "id" }} }}, locale = "zh-CN" }}',
                    'values = { name = "子行" }',
                    "",
                ]
            ),
            encoding="utf-8",
        )
        return path

    async def _delete_rows(self) -> None:
        """按命名空间删除自造父 / 子行与台账行。"""
        parent = await self._parent()
        if parent is not None:
            await self.db.execute(delete(SysBusinessI18n).where(SysBusinessI18n.mid == parent.id))
            await self.db.execute(delete(SysBusiness).where(SysBusiness.code == self._pcode))
        await self.db.execute(delete(SysSeedLedger).where(SysSeedLedger.name == self._seed))
        await self.db.commit()

    async def _parent(self) -> SysBusiness | None:
        """按自然键取父行。"""
        return (await self.db.execute(select(SysBusiness).where(SysBusiness.code == self._pcode))).scalar_one_or_none()

    async def _snapshot(self, *, with_audit: bool) -> ConcurrentStableFrozenList[object]:
        """按自然键取业务字段快照（`$ref` 列解引用为父行自然键）。"""
        parent = await self._parent()
        assert parent is not None
        child = (
            await self.db.execute(
                select(SysBusinessI18n).where(SysBusinessI18n.mid == parent.id, SysBusinessI18n.locale == "zh-CN")
            )
        ).scalar_one()
        business: ConcurrentStableList[object] = ConcurrentStableList(
            [
                ("parent", parent.form_key, parent.code, parent.name, parent.status),
                ("child", child.locale, child.name, parent.code),
            ]
        )
        if with_audit:
            business.add(("parent_audit", parent.updated_at))
            business.add(("child_audit", child.updated_at))
        return ConcurrentStableFrozenList(business)

    async def _run_executor(self) -> None:
        """跑执行器形态。"""
        await run_data_package(self.db, data_file=str(self._data_file), policy="correct")
        await self.db.commit()

    async def _run_script(self, *, dialect_name: str = "postgres") -> RenderedSeed:
        """跑脚本形态（逐条执行渲染语句）。"""
        package = load_data_file(self._data_file)
        rendered = render_seed(self._record, package, dialect_name=dialect_name, tables=_tables())
        for statement in rendered.statements:
            await self.db.execute(text(statement))
        await self.db.commit()
        return rendered

    async def test_executor_and_script_produce_same_business_rows(self) -> None:
        """执行器与脚本写库结果一致；两形态重复执行都不改任何列。"""
        await self._run_executor()
        executor_first = await self._snapshot(with_audit=True)
        await self._run_executor()
        executor_second = await self._snapshot(with_audit=True)
        assert executor_first == executor_second
        await self._delete_rows()

        rendered = await self._run_script()
        script_first = await self._snapshot(with_audit=True)
        await self._run_script()
        script_second = await self._snapshot(with_audit=True)
        assert script_first == script_second
        assert await self._snapshot(with_audit=False) == executor_first[:2]
        ledger = (await self.db.execute(select(SysSeedLedger).where(SysSeedLedger.name == self._seed))).scalar_one()
        assert ledger.source == "script"
        assert ledger.content_hash == rendered.content_hash
        assert (ledger.inserted_count, ledger.updated_count, ledger.skipped_count, ledger.retired_count) == (0, 0, 0, 0)
        assert ledger.db_key == "platform_platform"

    async def test_conflict_guard_aborts_on_changed_content_without_version_bump(self) -> None:
        """内容已变但版本未升：冲突守卫触发非空约束失败并中止。"""
        rendered = await self._run_script()
        await self.db.execute(
            update(SysSeedLedger).where(SysSeedLedger.name == self._seed).values(content_hash="0" * 64)
        )
        await self.db.commit()
        with pytest.raises(IntegrityError):
            await self.db.execute(text(rendered.statements[0]))
        await self.db.rollback()


class TestScriptRendersSqliteShape(UnitCase):
    """SQLite 方言脚本形态（执行验证由 `ops.render_seed_sql --self-test` 真库承担）。"""

    def test_sqlite_script_uses_text_ids_and_datetime_now(self) -> None:
        """SQLite 脚本：ID 补零文本、当前时间 `datetime('now')`、无 `::json`。"""
        record = _record("test-sqlite", policy="correct")
        rendered = render_seed(
            record,
            _package(record.name, ConcurrentStableFrozenList([_config_row()])),
            dialect_name="sqlite",
            tables=_tables(),
        )
        assert "datetime('now')" in rendered.text
        assert "::json" not in rendered.text
        assert "SELECT '" in rendered.text
