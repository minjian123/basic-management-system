"""数据种子通用执行器（16-2 起）：按数据文件写库，执行器不感知具体业务表。

三类幂等口径：`insert_only`（存在即跳过）、`correct`（按声明校正，跳过 `preserve` 列）、
`retirable`（校正后软删除清单外行，仅限单列自然键的独占表）。

边界：不提交事务（由编排分支统一提交 / 回滚）；`$secret` 的真实值注入归密钥源（16-3 起），
本层遇到即明确失败，不静默写入占位值。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast

from sqlalchemy import and_, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.schema import Table

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.core.id import id_generator
from bms_core.core.paths import resolve_backend_root
from bms_core.models.base import Base
from bms_core.seed.datafile import DataPackage, DataRef, DataRow, DataSecret, load_data_file
from bms_core.services.module_registry import SeedRecord, seed_catalog_view

__all__ = ["data_seed_path", "resolve_data_value", "run_data_seed"]


async def run_data_seed(session: AsyncSession, args: ConcurrentStableDict[str, object]) -> None:
    """按声明的数据文件写入目标表（分支事务内执行，不提交）。

    Args:
        session: 分支事务会话。
        args: 编排传入的参数（`seed` = 种子名，`tenant` / `db_key` 由编排填）。

    Raises:
        ParamError: 种子未声明 / 非数据载体 / 数据文件非法 / 表列不存在 / 引用或敏感值无法解析。
    """
    record = _record_of(str(args.get("seed") or ""))
    package = load_data_file(data_seed_path(record.data_file))
    preserve = ConcurrentStableFrozenList(record.preserve)
    for row in package.rows:
        table = _table_of(row.table)
        resolved = await _resolve_values(row, session)
        key_filter = _key_filter(table, row)
        current = (await session.execute(select(table).where(key_filter).limit(1))).first()
        if current is None:
            insert_values: ConcurrentStableDict[str, object] = ConcurrentStableDict(dict(row.key))
            for name, value in resolved.items():
                insert_values.set(name, value)
            await session.execute(insert(table).values(_insert_values(table, insert_values, preserve)))
            continue
        if record.policy == "insert_only":
            continue
        _ensure_columns(table, resolved, preserve)
        update_values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {name: value for name, value in resolved.items() if name not in preserve}
        )
        update_values["updated_at"] = _now()
        await session.execute(update(table).where(key_filter).values(update_values))
    if record.policy == "retirable":
        await _retire_out_of_list(session, package, preserve)


def data_seed_path(relative: str) -> str:
    """解析数据文件绝对路径（`deploy/initdata` 相对后端工程根的上层）。

    Args:
        relative: 声明里的数据文件相对路径。

    Returns:
        str: 数据文件路径。
    """
    backend_root = resolve_backend_root("alembic.ini")
    return str(backend_root.parent / "deploy" / "initdata" / relative)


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


def _key_filter(table: Table, row: DataRow) -> ColumnElement[bool]:
    """构造自然键条件（含软删除过滤）。"""
    conditions: ConcurrentStableList[ColumnElement[bool]] = ConcurrentStableList()
    for column, value in row.key.items():
        if column not in table.c:
            raise ParamError(f"表 {row.table} 不存在自然键列：{column}")
        conditions.add(table.c[column] == value)
    if "deleted_at" in table.c:
        conditions.add(table.c["deleted_at"].is_(None))
    return and_(*conditions)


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


async def _resolve_values(row: DataRow, session: AsyncSession) -> ConcurrentStableDict[str, object]:
    """解析行内引用与敏感占位。"""
    resolved: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for name, value in row.values.items():
        resolved[name] = await _resolve(value, session)
    return resolved


async def resolve_data_value(value: object, session: AsyncSession) -> object:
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


async def _resolve(value: object, session: AsyncSession) -> object:
    """递归解析 `$ref`（查父行）与 `$secret`（未支持即失败）。"""
    if isinstance(value, DataRef):
        table = _table_of(value.table)
        if value.column not in table.c:
            raise ParamError(f"引用列不存在：{value.table}.{value.column}")
        conditions = [table.c[column] == item for column, item in value.key.items()]
        if "deleted_at" in table.c:
            conditions.append(table.c["deleted_at"].is_(None))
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
    session: AsyncSession, package: DataPackage, preserve: ConcurrentStableFrozenList[str]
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
        if "updated_at" in table.c:
            values["updated_at"] = now
        await session.execute(
            update(table).where(table.c["deleted_at"].is_(None), table.c[column].not_in(list(declared))).values(values)
        )


def _now() -> datetime:
    """当前 UTC naive 时间（与审计字段口径一致）。"""
    return datetime.now(UTC).replace(tzinfo=None)
