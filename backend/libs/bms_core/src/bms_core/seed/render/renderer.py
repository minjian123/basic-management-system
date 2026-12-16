"""语句渲染器（16-4）：声明 + 数据文件 → 目标方言的可执行脚本。

**管线**：解析（引用闭合 / 父行先行）→ 指纹（与执行器同源）→ 按 policy 生成语句计划 →
方言字面量 → 幂等守卫 → 单种子文本。本模块**不连库、不写文件**。

**幂等口径**（与 16-2 执行器逐条对齐）：

| policy | 脚本语句 | 与执行器对齐点 |
| --- | --- | --- |
| `insert_only` | 存在即跳过：`INSERT ... SELECT ... WHERE NOT EXISTS (自然键)` | 已存在不更新 |
| `correct` | 先按自然键校正（跳过 `preserve`、值无变化不更新），再不存在才插入 | `update_when` / 无变化跳过 |
| `retirable` | 同上，末尾清退清单外行（仅独占表单列自然键） | 清退是软删除 |

**跳过守卫**：每个数据语句都追加「台账已记录同一指纹」时跳过——第二次执行整份脚本零写入，
与执行器 `SKIP` 一致。

**冲突守卫**：每个种子文件首条语句向台账非空列 `content_hash` 写 NULL；冲突（内容已变但版本未升 /
版本回退）即触发非空约束失败并中止，PostgreSQL / SQLite 同语义。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping, Sequence
from typing import Any, cast

from sqlalchemy.sql.schema import Column, ColumnDefault, Table

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ConfigError
from bms_core.seed.datafile import DataPackage, DataRef, DataRow, DataSecret
from bms_core.seed.fingerprint import canonical, effective_db_kind, seed_fingerprint
from bms_core.seed.render.dialects import BaseDialect, get_dialect
from bms_core.seed.render.model import RenderedSeed
from bms_core.services.module_registry import SeedRecord

__all__ = ["RenderError", "render_seed", "script_row_id"]

POLICIES = ("insert_only", "correct", "retirable")
"""三类幂等口径（与 16-1 声明校验、16-2 执行器同源）。"""

LEDGER_TABLE = "sys_seed_ledger"
"""应用台账表（16-3；脚本与数据同库同事务）。"""

RESERVED_ID_BASE = 1 << 125
"""脚本保留高位 ID 起点：用雪花 126 位空间的上半区，运行期雪花要到约公元 6580 年才会触及。"""

RESERVED_ID_MODULUS = 1 << 125
"""区段宽度（`[2^125, 2^126-1]`，恒在雪花上限内）。"""

SECRET_PLACEHOLDER = "__BMS_SECRET__"
"""敏感值占位（脚本不写真实凭据）。"""

_SYSTEM_INSERT_COLUMNS = ("id", "created_at", "created_by", "updated_at", "updated_by", "deleted_at", "version")
"""插入时由渲染器统一处理的系统列（不做默认值推导）。"""


class RenderError(ConfigError):
    """渲染失败（数据文件 / 元数据 / 引用非法；CLI 退出码 `2`）。"""


def script_row_id(table: str, key: ConcurrentStableFrozenDict[str, object]) -> int:
    """按「表 + 自然键」派生脚本行主键（确定性、落在保留高位区段）。

    Args:
        table: 目标表。
        key: 自然键（可含 `$ref`，按声明结构参与哈希）。

    Returns:
        int: 38 位主键，恒在 `[2^125, 2^126-1]`。
    """
    payload = json.dumps([table, canonical(dict(key))], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(payload.encode("utf-8")).digest()
    return RESERVED_ID_BASE + (int.from_bytes(digest, "big") % RESERVED_ID_MODULUS)


def render_seed(
    record: SeedRecord,
    package: DataPackage,
    *,
    dialect_name: str,
    tables: ConcurrentStableFrozenDict[str, Table],
) -> RenderedSeed:
    """渲染一个数据种子为指定方言的脚本。

    Args:
        record: 种子声明（`kind=data`）。
        package: 数据文件解析结果。
        dialect_name: 目标方言名。
        tables: 表名 → SQLAlchemy 表元数据。

    Returns:
        RenderedSeed: 脚本文本与逐条语句。

    Raises:
        RenderError: 非数据载体 / 口径非法 / 表列不存在 / 引用不在包内或父行后置 / 缺少非空默认值。
        UnknownDialectError: 未知方言名。
        DialectNotImplementedError: 已登记扩展位但未实现。
    """
    if record.kind != "data":
        raise RenderError(f"种子 {record.name} 不是数据载体（kind={record.kind}），不能渲染脚本")
    if record.policy not in POLICIES:
        raise RenderError(f"种子 {record.name} 的幂等口径非法：{record.policy!r}（应为 {'/'.join(POLICIES)}）")
    if package.seed and package.seed != record.name:
        raise RenderError(f"数据文件声明的种子名不一致：{package.seed}（应为 {record.name}）")
    dialect = get_dialect(dialect_name)
    _validate(tables)
    _validate_refs(package)
    fingerprint = seed_fingerprint(record, package)
    db_key = record.db_key
    statements: ConcurrentStableList[str] = ConcurrentStableList()
    statements.add(_conflict_guard(record, fingerprint, dialect))
    for row in package.rows:
        statements.extend(_row_statements(record, row, dialect, tables, fingerprint))
    if record.policy == "retirable":
        statements.extend(_retire_statements(record, package, dialect, tables, fingerprint))
    statements.add(_ledger_update(record, fingerprint, db_key, dialect))
    statements.add(_ledger_insert(record, fingerprint, db_key, dialect))
    text = _compose_text(record, dialect, fingerprint, statements)
    return RenderedSeed(
        name=record.name,
        dialect=dialect.name,
        declared_version=record.declared_version,
        content_hash=fingerprint,
        statements=ConcurrentStableFrozenList(statements),
        text=text,
    )


def _validate(tables: ConcurrentStableFrozenDict[str, Table]) -> None:
    """校验元数据里存在台账表（脚本写台账的前置）。

    Args:
        tables: 表名 → 表元数据。

    Raises:
        RenderError: 台账表缺失。
    """
    if LEDGER_TABLE not in tables:
        raise RenderError(f"元数据缺少台账表 {LEDGER_TABLE}（模型未导入或表名写错）")


def _table_of(tables: ConcurrentStableFrozenDict[str, Table], name: str) -> Table:
    """取表元数据。

    Args:
        tables: 表名 → 表元数据。
        name: 表名。

    Returns:
        Table: 表元数据。

    Raises:
        RenderError: 表未注册。
    """
    table = tables.get(name)
    if table is None:
        raise RenderError(f"数据文件引用了未注册的表：{name}（模型未导入或表名写错）")
    return table


def _column_of(table: Table, name: str, *, context: str) -> Column[Any]:
    """取列元数据。

    Args:
        table: 表元数据。
        name: 列名。
        context: 错误信息里的位置说明。

    Returns:
        Column[Any]: 列元数据。

    Raises:
        RenderError: 列不存在。
    """
    column = table.c.get(name)
    if column is None:
        raise RenderError(f"{context}：表 {table.name} 不存在列 {name}")
    return column


def _marker(table: str, key: ConcurrentStableFrozenDict[str, object]) -> str:
    """构造「表 + 自然键」的稳定标记（引用闭合校验用）。

    Args:
        table: 表名。
        key: 自然键。

    Returns:
        str: 规范化 JSON 文本。
    """
    return json.dumps([table, canonical(dict(key))], sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _iter_refs(value: object) -> Iterator[DataRef]:
    """递归产出值里的全部 `$ref`（引用键内可再嵌套引用）。

    Args:
        value: 声明值。

    Yields:
        DataRef: 引用。
    """
    if isinstance(value, DataRef):
        yield value
        for item in value.key.values():
            yield from _iter_refs(item)
    elif isinstance(value, Mapping):
        for item in cast("Mapping[str, object]", value).values():
            yield from _iter_refs(item)
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for item in cast("Sequence[object]", value):
            yield from _iter_refs(item)


def _validate_refs(package: DataPackage) -> None:
    """校验引用闭合与「父行必须先于子行」。

    Args:
        package: 数据文件解析结果。

    Raises:
        RenderError: 引用目标不在同包 / 父行出现在子行之后。
    """
    index_of: ConcurrentStableDict[str, int] = ConcurrentStableDict()
    for index, row in enumerate(package.rows):
        marker = _marker(row.table, row.key)
        if marker in index_of:
            raise RenderError(f"数据文件自然键重复：{row.table}（第 {index + 1} 行）")
        index_of.set(marker, index)
    for index, row in enumerate(package.rows):
        for value in (*row.key.values(), *row.values.values(), *row.update_when.values()):
            for ref in _iter_refs(value):
                target = _marker(ref.table, ref.key)
                target_index = index_of.get(target)
                if target_index is None:
                    raise RenderError(
                        f"引用目标不在同包声明：{ref.table}"
                        f"（引用键 {dict(ref.key)}，出现在 {row.table} 第 {index + 1} 行）"
                    )
                if target_index >= index:
                    raise RenderError(
                        f"父行必须先于子行：{row.table}（第 {index + 1} 行）"
                        f"引用了后置的 {ref.table}（第 {target_index + 1} 行）"
                    )


def _render_value(
    value: object, column: Column[Any], dialect: BaseDialect, tables: ConcurrentStableFrozenDict[str, Table]
) -> str:
    """渲染单个值（引用 / 敏感占位 / 方言字面量）。

    Args:
        value: 声明值。
        column: 目标列元数据（决定字面量形态）。
        dialect: 方言。
        tables: 表名 → 表元数据（解析引用用）。

    Returns:
        str: 字面量 / 子查询片段。

    Raises:
        RenderError: 引用列不存在。
    """
    if isinstance(value, DataRef):
        return _render_ref(value, dialect, tables)
    if isinstance(value, DataSecret):
        return dialect.text_literal(SECRET_PLACEHOLDER)
    if isinstance(value, Mapping):
        plain_mapping = cast("Mapping[str, object]", value)
        _reject_nested_special(plain_mapping)
        return dialect.literal(plain_mapping, column)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        plain_sequence = cast("Sequence[object]", value)
        _reject_nested_special(plain_sequence)
        return dialect.literal(plain_sequence, column)
    return dialect.literal(value, column)


def _reject_nested_special(value: object) -> None:
    """拒绝 JSON 结构内嵌的引用 / 敏感占位（静态 SQL 无法把子查询塞进 JSON 字面量）。

    Args:
        value: JSON 结构。

    Raises:
        RenderError: 结构内出现 `$ref` / `$secret`。
    """
    if isinstance(value, (DataRef, DataSecret)):
        raise RenderError("JSON 结构内嵌 $ref / $secret 暂不支持脚本渲染（请改为顶层列或拆表）")
    if isinstance(value, Mapping):
        for item in cast("Mapping[str, object]", value).values():
            _reject_nested_special(item)
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for item in cast("Sequence[object]", value):
            _reject_nested_special(item)


def _render_ref(ref: DataRef, dialect: BaseDialect, tables: ConcurrentStableFrozenDict[str, Table]) -> str:
    """把 `$ref` 渲染为按自然键取列的子查询（不硬编码父行主键）。

    Args:
        ref: 引用。
        dialect: 方言。
        tables: 表名 → 表元数据。

    Returns:
        str: `(SELECT ... LIMIT 1)` 子查询。

    Raises:
        RenderError: 目标表 / 列不存在。
    """
    table = _table_of(tables, ref.table)
    _column_of(table, ref.column, context="引用列")
    conditions: ConcurrentStableList[str] = ConcurrentStableList()
    for name, item in ref.key.items():
        column = _column_of(table, name, context="引用自然键")
        literal = _render_value(item, column, dialect, tables)
        conditions.add(dialect.null_equal(dialect.quote(name), literal))
    if "deleted_at" in table.c:
        conditions.add(f"{dialect.quote('deleted_at')} IS NULL")
    condition_text = "\n   AND ".join(conditions)
    order = f" ORDER BY {dialect.quote('id')}"
    return (
        f"(SELECT {dialect.quote(ref.column)} FROM {dialect.quote(ref.table)}\n WHERE {condition_text}{order} LIMIT 1)"
    )


def _key_conditions(
    row: DataRow, table: Table, dialect: BaseDialect, tables: ConcurrentStableFrozenDict[str, Table]
) -> str:
    """构造自然键条件（含软删除过滤）。

    Args:
        row: 数据行。
        table: 目标表。
        dialect: 方言。
        tables: 表名 → 表元数据。

    Returns:
        str: 条件表达式（`AND` 连接）。
    """
    conditions: ConcurrentStableList[str] = ConcurrentStableList()
    for name, value in row.key.items():
        column = _column_of(table, name, context=f"表 {row.table} 自然键")
        conditions.add(dialect.null_equal(dialect.quote(name), _render_value(value, column, dialect, tables)))
    if "deleted_at" in table.c:
        conditions.add(f"{dialect.quote('deleted_at')} IS NULL")
    return "\n  AND ".join(conditions)


def _applied_guard(record: SeedRecord, fingerprint: str, dialect: BaseDialect) -> str:
    """构造「台账已记录同一指纹」守卫（命中即跳过全部数据语句）。

    Args:
        record: 种子声明。
        fingerprint: 内容指纹。
        dialect: 方言。

    Returns:
        str: `NOT EXISTS (...)` 条件。
    """
    ledger = dialect.quote(LEDGER_TABLE)
    return (
        f"NOT EXISTS (SELECT 1 FROM {ledger}"
        f" WHERE {dialect.quote('name')} = {dialect.text_literal(record.name)}"
        f" AND {dialect.quote('deleted_at')} IS NULL"
        f" AND {dialect.quote('content_hash')} = {dialect.text_literal(fingerprint)})"
    )


def _conflict_guard(record: SeedRecord, fingerprint: str, dialect: BaseDialect) -> str:
    """渲染冲突守卫（首条语句；冲突即触发非空约束失败）。

    Args:
        record: 种子声明。
        fingerprint: 内容指纹。
        dialect: 方言。

    Returns:
        str: `UPDATE ... SET content_hash = NULL WHERE <冲突>`。
    """
    ledger = dialect.quote(LEDGER_TABLE)
    version = dialect.int_literal(record.declared_version)
    conflict = (
        f"{dialect.quote('declared_version')} < {version}"
        f" OR ({dialect.quote('content_hash')} <> {dialect.text_literal(fingerprint)}"
        f" AND {dialect.quote('declared_version')} <= {version})"
    )
    return (
        f"UPDATE {ledger}\nSET {dialect.quote('content_hash')} = NULL"
        f"\nWHERE {dialect.quote('name')} = {dialect.text_literal(record.name)}"
        f"\n  AND {dialect.quote('deleted_at')} IS NULL"
        f"\n  AND ({conflict});"
    )


def _insert_plan(
    row: DataRow, table: Table, dialect: BaseDialect, tables: ConcurrentStableFrozenDict[str, Table]
) -> tuple[ConcurrentStableList[str], ConcurrentStableList[str], ConcurrentStableList[str]]:
    """构造插入列 / 值 / 敏感值注释。

    Args:
        row: 数据行。
        table: 目标表。
        dialect: 方言。
        tables: 表名 → 表元数据。

    Returns:
        tuple: （列名, 字面量, 敏感值引用）。

    Raises:
        RenderError: 非空列缺少可复现默认值。
    """
    columns: ConcurrentStableList[str] = ConcurrentStableList()
    values: ConcurrentStableList[str] = ConcurrentStableList()
    secrets: ConcurrentStableList[str] = ConcurrentStableList()

    def add(name: str, literal: str) -> None:
        """追加一列（去重，保持首次出现位置）。"""
        if name in columns:
            return
        columns.add(name)
        values.add(literal)

    if "id" in table.c:
        add("id", dialect.id_literal(script_row_id(row.table, row.key)))
    for name, value in row.key.items():
        column = _column_of(table, name, context=f"表 {row.table} 自然键")
        add(name, _render_value(value, column, dialect, tables))
        if isinstance(value, DataSecret):  # pragma: no branch - 自然键不含 $secret（契约只允许值列），本分支恒不成立
            secrets.add(value.reference)  # pragma: no cover - 同上，键内密钥属数据文件非法形态
    for name, value in row.values.items():
        column = _column_of(table, name, context=f"表 {row.table} 值列")
        add(name, _render_value(value, column, dialect, tables))
        if isinstance(value, DataSecret):
            secrets.add(value.reference)
    for column in table.c:
        if column.name in columns or column.name in _SYSTEM_INSERT_COLUMNS:
            continue
        if column.nullable or column.server_default is not None:
            continue
        default = column.default
        if not isinstance(default, ColumnDefault) or not default.is_scalar:
            raise RenderError(f"表 {table.name} 的非空列 {column.name} 既未在数据文件给出、也没有可复现的标量默认值")
        add(column.name, dialect.literal(default.arg, column))
    for name in ("created_at", "updated_at"):
        if name in table.c:
            add(name, dialect.now_expr())
    if "version" in table.c:
        add("version", dialect.int_literal(1))
    return columns, values, secrets


def _row_statements(
    record: SeedRecord,
    row: DataRow,
    dialect: BaseDialect,
    tables: ConcurrentStableFrozenDict[str, Table],
    fingerprint: str,
) -> ConcurrentStableList[str]:
    """渲染一行的校正 / 插入语句。

    Args:
        record: 种子声明。
        row: 数据行。
        dialect: 方言。
        tables: 表名 → 表元数据。
        fingerprint: 内容指纹。

    Returns:
        ConcurrentStableList[str]: 语句（校正在前、插入在后）。
    """
    table = _table_of(tables, row.table)
    key_conditions = _key_conditions(row, table, dialect, tables)
    applied = _applied_guard(record, fingerprint, dialect)
    preserve = row.preserve if row.preserve else record.preserve
    statements: ConcurrentStableList[str] = ConcurrentStableList()
    assignments: ConcurrentStableList[str] = ConcurrentStableList()
    changes: ConcurrentStableList[str] = ConcurrentStableList()
    for name, value in row.values.items():
        if name in preserve:
            continue
        column = _column_of(table, name, context=f"表 {row.table} 值列")
        literal = _render_value(value, column, dialect, tables)
        assignments.add(f"{dialect.quote(name)} = {literal}")
        changes.add(dialect.null_differs(dialect.quote(name), literal))
    if record.policy != "insert_only" and assignments:
        if "updated_at" in table.c:
            assignments.add(f"{dialect.quote('updated_at')} = {dialect.now_expr()}")
        guard_parts: ConcurrentStableList[str] = ConcurrentStableList(
            [key_conditions, applied, "(" + " OR ".join(changes) + ")"]
        )
        for name, value in row.update_when.items():
            column = _column_of(table, name, context=f"表 {row.table} 行级条件列")
            guard_parts.add(dialect.null_equal(dialect.quote(name), _render_value(value, column, dialect, tables)))
        statements.add(
            dialect.update_by_key(
                table=row.table,
                assignments=assignments,
                guard="\n  AND ".join(guard_parts),
            )
        )
    columns, values, secrets = _insert_plan(row, table, dialect, tables)
    exists_guard = f"NOT EXISTS (SELECT 1 FROM {dialect.quote(row.table)} WHERE {key_conditions})"
    insert = dialect.insert_select_where_not_exists(
        table=row.table,
        columns=columns,
        values=values,
        guard=f"{exists_guard}\n  AND {applied}",
    )
    if secrets:
        insert = insert + "\n-- 敏感值：" + "、".join(secrets) + " 由执行器生成（脚本不写真实凭据）"
    statements.add(insert)
    return statements


def _retire_statements(
    record: SeedRecord,
    package: DataPackage,
    dialect: BaseDialect,
    tables: ConcurrentStableFrozenDict[str, Table],
    fingerprint: str,
) -> ConcurrentStableList[str]:
    """渲染清退语句（仅 `retirable`、仅单列自然键的独占表）。

    Args:
        record: 种子声明。
        package: 数据文件解析结果。
        dialect: 方言。
        tables: 表名 → 表元数据。
        fingerprint: 内容指纹。

    Returns:
        ConcurrentStableList[str]: 每个目标表一条清退语句。

    Raises:
        RenderError: 非单列自然键 / 目标表无软删除列。
    """
    by_table: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
    keys: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for row in package.rows:
        if len(row.key) != 1:
            raise RenderError(f"retirable 仅支持单列自然键：{row.table}")
        name, value = next(iter(row.key.items()))
        keys.set(row.table, name)
        bucket = by_table.get(row.table)
        if bucket is None:
            bucket = ConcurrentStableList[str]()
            by_table.set(row.table, bucket)
        table = _table_of(tables, row.table)
        bucket.add(_render_value(value, _column_of(table, name, context="清退自然键"), dialect, tables))
    statements: ConcurrentStableList[str] = ConcurrentStableList()
    for table_name, literals in by_table.items():
        table = _table_of(tables, table_name)
        if "deleted_at" not in table.c:
            raise RenderError(f"retirable 目标表无软删除列：{table_name}")
        statements.add(
            dialect.retire_not_in(
                table=table_name,
                column=keys[table_name],
                literals=literals,
                set_updated_at="updated_at" in table.c,
                guard=_applied_guard(record, fingerprint, dialect),
            )
        )
    return statements


def _ledger_update(record: SeedRecord, fingerprint: str, db_key: str, dialect: BaseDialect) -> str:
    """渲染台账更新（内容或版本与已应用不同才写，重复执行零写入）。

    Args:
        record: 种子声明。
        fingerprint: 内容指纹。
        db_key: 声明里的目标库键模板。
        dialect: 方言。

    Returns:
        str: 更新语句。
    """
    assignments: ConcurrentStableList[str] = ConcurrentStableList(
        [
            f"{dialect.quote('db_key')} = {dialect.text_literal(db_key)}",
            f"{dialect.quote('declared_version')} = {dialect.int_literal(record.declared_version)}",
            f"{dialect.quote('content_hash')} = {dialect.text_literal(fingerprint)}",
            f"{dialect.quote('applied_at')} = {dialect.now_expr()}",
            f"{dialect.quote('source')} = {dialect.text_literal('script')}",
            f"{dialect.quote('inserted_count')} = 0",
            f"{dialect.quote('updated_count')} = 0",
            f"{dialect.quote('skipped_count')} = 0",
            f"{dialect.quote('retired_count')} = 0",
            f"{dialect.quote('updated_at')} = {dialect.now_expr()}",
            f"{dialect.quote('version')} = {dialect.quote('version')} + 1",
        ]
    )
    guard = (
        f"{dialect.quote('name')} = {dialect.text_literal(record.name)}"
        f"\n  AND {dialect.quote('deleted_at')} IS NULL"
        f"\n  AND ({dialect.quote('declared_version')} <> {dialect.int_literal(record.declared_version)}"
        f" OR {dialect.quote('content_hash')} <> {dialect.text_literal(fingerprint)})"
    )
    return dialect.update_by_key(table=LEDGER_TABLE, assignments=assignments, guard=guard)


def _ledger_insert(record: SeedRecord, fingerprint: str, db_key: str, dialect: BaseDialect) -> str:
    """渲染台账新建（本库无存活台账行时插入；不新增行则 0 行）。

    Args:
        record: 种子声明。
        fingerprint: 内容指纹。
        db_key: 声明里的目标库键模板。
        dialect: 方言。

    Returns:
        str: 插入语句。
    """
    columns: ConcurrentStableList[str] = ConcurrentStableList(
        [
            "id",
            "name",
            "db_key",
            "declared_version",
            "content_hash",
            "applied_at",
            "source",
            "inserted_count",
            "updated_count",
            "skipped_count",
            "retired_count",
            "version",
            "created_at",
            "updated_at",
        ]
    )
    now = dialect.now_expr()
    values: ConcurrentStableList[str] = ConcurrentStableList(
        [
            dialect.id_literal(script_row_id(LEDGER_TABLE, ConcurrentStableFrozenDict({"name": record.name}))),
            dialect.text_literal(record.name),
            dialect.text_literal(db_key),
            dialect.int_literal(record.declared_version),
            dialect.text_literal(fingerprint),
            now,
            dialect.text_literal("script"),
            "0",
            "0",
            "0",
            "0",
            dialect.int_literal(1),
            now,
            now,
        ]
    )
    guard = (
        f"NOT EXISTS (SELECT 1 FROM {dialect.quote(LEDGER_TABLE)}"
        f" WHERE {dialect.quote('name')} = {dialect.text_literal(record.name)}"
        f" AND {dialect.quote('deleted_at')} IS NULL)"
    )
    return dialect.insert_select_where_not_exists(table=LEDGER_TABLE, columns=columns, values=values, guard=guard)


def _compose_text(
    record: SeedRecord,
    dialect: BaseDialect,
    fingerprint: str,
    statements: ConcurrentStableList[str],
) -> str:
    """拼装交付文本（中文注释头 + 语句；不写生成时间，保证同内容同字节）。

    Args:
        record: 种子声明。
        dialect: 方言。
        fingerprint: 内容指纹。
        statements: 语句。

    Returns:
        str: 交付文本（末尾换行）。
    """
    header: ConcurrentStableList[str] = ConcurrentStableList(
        [
            f"-- 种子：{record.name}",
            f"-- 方言：{dialect.name}",
            f"-- 版本：{record.declared_version}",
            f"-- 指纹：{fingerprint}",
            f"-- 库类别 / 归属：{effective_db_kind(record)} / {record.owner_level}",
            "-- 生成：python -m ops.render_seed_sql（渲染产物，勿手工编辑）",
            "-- 执行：须在单库事务内运行，事务边界由调用方决定（脚本不写 BEGIN / COMMIT）",
            "-- 台账：本脚本写 sys_seed_ledger（source=script，四类计数记 0）；首条为冲突守卫，冲突即中止",
        ]
    )
    body = "\n\n".join(statements)
    return "\n".join(header) + "\n\n" + body + "\n"
