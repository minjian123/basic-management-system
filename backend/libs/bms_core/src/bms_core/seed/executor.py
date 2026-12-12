"""数据种子通用执行器（16-2 起）：按数据文件写库，执行器不感知具体业务表。

三类幂等口径：`insert_only`（存在即跳过）、`correct`（按声明校正，跳过 `preserve` 列）、
`retirable`（校正后软删除清单外行，仅限单列自然键的独占表）。行级 `update_when` 不满足时
只跳过该行校正（插入不受影响）；自然键可含 `$ref`（附表主键用父行自然键解析）。

边界：不提交事务（由编排分支统一提交 / 回滚）；`$secret` 的真实值注入归密钥源（16-3 起），
本层遇到即明确失败，不静默写入占位值。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast

from sqlalchemy import and_, insert, select, update
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.schema import Table

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ParamError
from bms_core.core.id import id_generator
from bms_core.db.sync import DbSession
from bms_core.models.base import Base
from bms_core.seed.datafile import (
    DataPackage,
    DataRef,
    DataRow,
    DataSecret,
    data_seed_path,
    load_data_file,
)
from bms_core.services.module_registry import SeedRecord, seed_catalog_view

__all__ = ["data_seed_path", "resolve_data_value", "run_data_package", "run_data_seed"]

_POLICIES = ("insert_only", "correct", "retirable")
"""三类幂等口径（与声明校验同源）。"""


async def run_data_seed(session: DbSession, args: ConcurrentStableDict[str, object]) -> None:
    """按声明的数据文件写入目标表（分支事务内执行，不提交）。

    Args:
        session: 分支事务会话（异步或同步门面）。
        args: 编排传入的参数（`seed` = 种子名，`tenant` / `db_key` 由编排填）。

    Raises:
        ParamError: 种子未声明 / 非数据载体 / 数据文件非法 / 表列不存在 / 引用或敏感值无法解析。
    """
    record = _record_of(str(args.get("seed") or ""))
    await run_data_package(
        session,
        data_file=record.data_file,
        policy=record.policy,
        preserve=ConcurrentStableFrozenList(record.preserve),
    )


async def run_data_package(
    session: DbSession,
    *,
    data_file: str,
    policy: str,
    preserve: ConcurrentStableFrozenList[str] | None = None,
) -> None:
    """按数据文件写入目标表（不查声明注册表；供初始化通道的薄封装复用）。

    Args:
        session: 目标库会话（异步或同步门面）。
        data_file: 数据文件相对路径（相对 `deploy/initdata/`）。
        policy: 幂等口径（`insert_only` / `correct` / `retirable`）。
        preserve: 种子级保留列（行级 `preserve` 覆盖本值）。

    Raises:
        ParamError: 口径非法 / 数据文件非法 / 表列不存在 / 引用或敏感值无法解析。
    """
    if policy not in _POLICIES:
        raise ParamError(f"未知的幂等口径：{policy}")
    package = load_data_file(data_seed_path(data_file))
    seed_preserve = preserve or ConcurrentStableFrozenList()
    for row in package.rows:
        table = _table_of(row.table)
        _ensure_guard(table, row)
        row_preserve = _effective_preserve(row, seed_preserve)
        resolved_key = await _resolve_mapping(row.key, session)
        resolved = await _resolve_values(row, session)
        resolved_guard = await _resolve_mapping(row.update_when, session)
        key_filter = _key_filter(table, row, resolved_key)
        current = (await session.execute(select(table).where(key_filter).limit(1))).first()
        if current is None:
            insert_values: ConcurrentStableDict[str, object] = ConcurrentStableDict(dict(resolved_key))
            for name, value in resolved.items():
                insert_values.set(name, value)
            await session.execute(insert(table).values(_insert_values(table, insert_values, row_preserve)))
            continue
        if policy == "insert_only" or not _guard_holds(current, resolved_guard):
            continue
        _ensure_columns(table, resolved, row_preserve)
        update_values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {name: value for name, value in resolved.items() if name not in row_preserve}
        )
        update_values["updated_at"] = _now()
        await session.execute(update(table).where(key_filter).values(update_values))
    if policy == "retirable":
        await _retire_out_of_list(session, package, seed_preserve)


def _record_of(name: str) -> SeedRecord:
    """按种子名取声明记录。"""
    for record in seed_catalog_view():
        if record.name == name:
            if record.kind != "data":
                raise ParamError(f"种子 {name} 不是数据载体（kind={record.kind}），不能走通用执行器")
            return record
    raise ParamError(f"未找到种子声明：{name}（数据种子须先经装载注册）")


def _table_of(name: str) -> Table:
    """按表名取元数据表。"""
    table = Base.metadata.tables.get(name)
    if table is None:
        raise ParamError(f"数据文件引用了未注册的表：{name}（模型未导入或表名写错）")
    return table


def _key_filter(table: Table, row: DataRow, values: ConcurrentStableDict[str, object]) -> ColumnElement[bool]:
    """构造自然键条件（含软删除过滤）。"""
    conditions: ConcurrentStableList[ColumnElement[bool]] = ConcurrentStableList()
    for column, value in values.items():
        if column not in table.c:
            raise ParamError(f"表 {row.table} 不存在自然键列：{column}")
        conditions.add(table.c[column] == value)
    if "deleted_at" in table.c:
        conditions.add(table.c["deleted_at"].is_(None))
    return and_(*conditions)


def _effective_preserve(
    row: DataRow, seed_preserve: ConcurrentStableFrozenList[str]
) -> ConcurrentStableFrozenList[str]:
    """取生效的保留列（行级声明覆盖种子级）。"""
    return row.preserve if row.preserve else seed_preserve


def _ensure_guard(table: Table, row: DataRow) -> None:
    """校验行级条件列存在（不满足条件的行只跳过校正，故在查行前统一校验防拼写错误）。"""
    for name in row.update_when:
        if name not in table.c:
            raise ParamError(f"表 {row.table} 不存在行级条件列：{name}")


def _guard_holds(current: object, guard: ConcurrentStableDict[str, object]) -> bool:
    """判断现有行是否满足行级校正条件（空条件恒真）。"""
    if not guard:
        return True
    mapping = cast("dict[str, object]", current._mapping)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
    return all(mapping[column] == value for column, value in guard.items())


def _ensure_columns(
    table: Table, values: ConcurrentStableDict[str, object], preserve: ConcurrentStableFrozenList[str]
) -> None:
    """校验值列与保留列存在。"""
    for name in values:
        if name not in table.c:
            raise ParamError(f"表 {table.name} 不存在列：{name}")
    for name in preserve:
        if name not in table.c:
            raise ParamError(f"表 {table.name} 不存在保留列：{name}")


def _insert_values(
    table: Table, values: ConcurrentStableDict[str, object], preserve: ConcurrentStableFrozenList[str]
) -> ConcurrentStableDict[str, object]:
    """补主键与审计字段（Core 插入不走 ORM 默认值）。"""
    _ensure_columns(table, values, preserve)
    now = _now()
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(dict(values))
    if "id" in table.c:
        payload["id"] = id_generator.next_id()
    for name in ("created_at", "updated_at"):
        if name in table.c:
            payload[name] = now
    if "version" in table.c:
        payload["version"] = 1
    return payload


async def _resolve_values(row: DataRow, session: DbSession) -> ConcurrentStableDict[str, object]:
    """解析行内引用与敏感占位。"""
    return await _resolve_mapping(row.values, session)


async def _resolve_mapping(
    values: ConcurrentStableFrozenDict[str, object], session: DbSession
) -> ConcurrentStableDict[str, object]:
    """解析映射中的引用与敏感占位（自然键 / 条件 / 值共用）。"""
    resolved: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for name, value in values.items():
        resolved[name] = await _resolve(value, session)
    return resolved


async def resolve_data_value(value: object, session: DbSession) -> object:
    """解析单个数据值（`$ref` 查父行 / `$secret` 拒绝 / 容器递归）。

    Args:
        value: 数据文件中的值。
        session: 目标库会话。

    Returns:
        object: 解析后的值。

    Raises:
        ParamError: 引用无法解析或敏感值未注入。
    """
    return await _resolve(value, session)


async def _resolve(value: object, session: DbSession) -> object:
    """递归解析 `$ref`（查父行）与 `$secret`（未支持即失败）。

    引用键的值本身也可以是引用（`$ref` 的键内再放 `$ref`）：表单 / 菜单表单关联 / 按钮 / 字段这类表
    的自然键是父行**运行期主键**，只能先按父行的自然键（业务码 / 路径）找到父行再取主键。
    """
    if isinstance(value, DataRef):
        table = _table_of(value.table)
        if value.column not in table.c:
            raise ParamError(f"引用列不存在：{value.table}.{value.column}")
        conditions: ConcurrentStableList[ColumnElement[bool]] = ConcurrentStableList()
        for column, item in value.key.items():
            if column not in table.c:
                raise ParamError(f"引用自然键列不存在：{value.table}.{column}")
            conditions.add(table.c[column] == await _resolve(item, session))
        if "deleted_at" in table.c:
            conditions.add(table.c["deleted_at"].is_(None))
        result = (await session.execute(select(table.c[value.column]).where(*conditions).limit(1))).scalar_one_or_none()
        if result is None:
            raise ParamError(f"引用无法解析：{value.table}.{value.column}（key={dict(value.key)}）")
        return result
    if isinstance(value, DataSecret):
        raise ParamError(f"敏感值需由密钥源注入（{value.reference}），通用执行器暂不支持")
    if isinstance(value, dict):
        return {key: await _resolve(item, session) for key, item in cast("dict[str, object]", value).items()}
    if isinstance(value, list):
        return [await _resolve(item, session) for item in cast("list[object]", value)]
    return value


async def _retire_out_of_list(
    session: DbSession, package: DataPackage, preserve: ConcurrentStableFrozenList[str]
) -> None:
    """清退清单外行（仅单列自然键；独占表由声明方保证）。"""
    by_table: ConcurrentStableDict[str, ConcurrentStableList[object]] = ConcurrentStableDict()
    keys: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for row in package.rows:
        if len(row.key) != 1:
            raise ParamError(f"retirable 仅支持单列自然键：{row.table}")
        column, value = next(iter(row.key.items()))
        keys.set(row.table, column)
        bucket: ConcurrentStableList[object] | None = by_table.get(row.table)
        if bucket is None:
            bucket = ConcurrentStableList[object]()
            by_table.set(row.table, bucket)
        bucket.add(value)
    now = _now()
    for table_name, declared in by_table.items():
        table = _table_of(table_name)
        column = keys[table_name]
        if "deleted_at" not in table.c:
            raise ParamError(
                f"retirable 目标表无软删除列：{table_name}"
            )  # pragma: no cover - BaseModel 派生表恒有 deleted_at
        values: ConcurrentStableDict[str, object] = ConcurrentStableDict({"deleted_at": now})
        if "updated_at" in table.c:  # pragma: no cover - 有软删列的初始化表均为 BaseModel 派生，恒有 updated_at
            values["updated_at"] = now
        await session.execute(
            update(table).where(table.c["deleted_at"].is_(None), table.c[column].not_in(list(declared))).values(values)
        )


def _now() -> datetime:
    """当前 UTC naive 时间（与审计字段口径一致）。"""
    return datetime.now(UTC).replace(tzinfo=None)
