"""初始化数据文件（16-1）：解析「目标表 + 自然键 + 字段值 + 引用 / 敏感占位」。

**为什么需要**：初始化数据因项目而异，不能固定成代码常量。数据文件是唯一载体，
执行器（16-2）与 SQL 渲染器（16-4）读同一份；本模块只做结构与类型校验（纯函数）。

格式：

```toml
seed = "seed-config"          # 可选，须与声明名一致（由调用方核对）
exclusive = false             # 可选，retirable 口径要求独占表

[[rows]]
table = "sys_config"
key = { code = "password.min_length" }
# 引用与敏感值（同一 values 内）：
#   owner_id = { "$ref" = { table = "sys_menu", key = { path = "/x" }, column = "id" } }
#   secret = { "$secret" = "demo.secret" }
values = { value = "8", status = "enabled" }
preserve = ["status"]         # 可选，行级覆盖种子级
update_when = { is_overridden = false }  # 可选，条件不满足即跳过该行校正
```
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path
from typing import Any, cast

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.exceptions import ConfigError
from bms_core.core.objects import BaseValueObject
from bms_core.core.paths import resolve_backend_root

__all__ = [
    "DataFileError",
    "DataPackage",
    "DataRef",
    "DataRow",
    "DataSecret",
    "data_seed_path",
    "load_data_file",
]

MAX_ROWS = 10_000
"""单文件行数上限（防误贴整表导出）。"""

_FORBIDDEN_KEY_COLUMNS = ("id", "created_at", "created_by", "updated_at", "updated_by", "deleted_at", "version")
"""自然键与值列一律禁止的列（主键 / 审计 / 软删除 / 乐观锁）。"""


class DataFileError(ConfigError):
    """数据文件结构非法。"""


def data_seed_path(relative: str) -> str:
    """解析数据文件绝对路径（`deploy/initdata` 相对后端工程根的上层）。

    Args:
        relative: 声明里的数据文件相对路径。

    Returns:
        str: 数据文件路径。
    """
    backend_root = resolve_backend_root("alembic.ini")
    return str(backend_root.parent / "deploy" / "initdata" / relative)


@dataclass(frozen=True)
class DataRef(BaseValueObject):
    """父行引用：按目标表自然键取列值（通常为 `id`）。"""

    table: str
    key: ConcurrentStableFrozenDict[str, object]
    column: str


@dataclass(frozen=True)
class DataSecret(BaseValueObject):
    """敏感值占位：真实值由执行器按密钥源注入，不落数据文件。"""

    reference: str


@dataclass(frozen=True)
class DataRow(BaseValueObject):
    """一行初始化数据。"""

    table: str
    key: ConcurrentStableFrozenDict[str, object]
    values: ConcurrentStableFrozenDict[str, object] = dataclass_field(
        default_factory=lambda: ConcurrentStableFrozenDict()
    )
    preserve: ConcurrentStableFrozenList[str] = dataclass_field(default_factory=lambda: ConcurrentStableFrozenList())
    update_when: ConcurrentStableFrozenDict[str, object] = dataclass_field(
        default_factory=lambda: ConcurrentStableFrozenDict()
    )
    """行级校正条件（列 → 期望值）；空表示无条件。不满足时跳过该行校正，插入不受影响。"""


@dataclass(frozen=True)
class DataPackage(BaseValueObject):
    """一个种子的数据文件解析结果。"""

    seed: str = ""
    exclusive: bool = False
    rows: ConcurrentStableFrozenList[DataRow] = dataclass_field(default_factory=lambda: ConcurrentStableFrozenList())


def load_data_file(
    path: str | Path,
    *,
    columns_of: object | None = None,
    max_rows: int = MAX_ROWS,
) -> DataPackage:
    """解析数据文件并做结构与类型校验。

    Args:
        path: 数据文件路径。
        columns_of: 表名 → 允许列集合（普通映射即可）；None 表示跳过列白名单。
        max_rows: 行数上限。

    Returns:
        DataPackage: 解析结果（行序保持文件顺序）。

    Raises:
        DataFileError: 文件不存在 / TOML 非法 / 结构或类型非法 / 超行数。
    """
    file = Path(path)
    if not file.is_file():
        raise DataFileError(f"数据文件不存在：{file}")
    try:
        raw = tomllib.loads(file.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise DataFileError(f"数据文件解析失败：{file}：{exc}") from exc
    rows_raw: Any = raw.get("rows", [])
    if not isinstance(rows_raw, list):
        raise DataFileError(f"数据文件结构非法：{file} → rows 须为数组")
    items = cast("list[Any]", rows_raw)
    if len(items) > max_rows:
        raise DataFileError(f"数据文件行数超限：{file}（{len(items)} > {max_rows}）")
    seed = str(raw.get("seed") or "")
    exclusive = bool(raw.get("exclusive", False))
    rows: ConcurrentStableList[DataRow] = ConcurrentStableList()
    seen: ConcurrentStableSet[str] = ConcurrentStableSet()
    for index, item in enumerate(items, start=1):
        row = _parse_row(item, file=file, index=index, columns_of=columns_of)
        marker = json.dumps([row.table, sorted(row.key.items())], default=str, ensure_ascii=False)
        if marker in seen:
            raise DataFileError(f"数据文件自然键重复：{file} 第 {index} 行（{row.table}）")
        seen.add(marker)
        rows.add(row)
    return DataPackage(seed=seed, exclusive=exclusive, rows=ConcurrentStableFrozenList(rows))


def _parse_row(
    raw: object,
    *,
    file: Path,
    index: int,
    columns_of: object | None,
) -> DataRow:
    """解析单行。"""
    where = f"{file} 第 {index} 行"
    if not isinstance(raw, dict):
        raise DataFileError(f"数据行结构非法：{where} → rows 元素须为表")
    data = cast("dict[str, Any]", raw)
    table = str(data.get("table") or "").strip()
    if not table:
        raise DataFileError(f"数据行结构非法：{where} → 缺少 table")
    key_raw: Any = data.get("key")
    if not isinstance(key_raw, dict) or not key_raw:
        raise DataFileError(f"数据行结构非法：{where} → 缺少自然键 key")
    values_raw: Any = data.get("values", {})
    if not isinstance(values_raw, dict):
        raise DataFileError(f"数据行结构非法：{where} → values 须为表")
    allowed = _allowed_columns(columns_of, table)
    key = _parse_columns(cast("dict[str, Any]", key_raw), where=f"{where} key", allowed=allowed, forbid_system=True)
    values = _parse_columns(
        cast("dict[str, Any]", values_raw), where=f"{where} values", allowed=allowed, forbid_system=False
    )
    preserve_raw: Any = data.get("preserve", [])
    if not isinstance(preserve_raw, list):
        raise DataFileError(f"数据行结构非法：{where} → preserve 须为数组")
    update_when_raw: Any = data.get("update_when", {})
    if not isinstance(update_when_raw, dict):
        raise DataFileError(f"数据行结构非法：{where} → update_when 须为表")
    update_when = _parse_columns(
        cast("dict[str, Any]", update_when_raw),
        where=f"{where} update_when",
        allowed=allowed,
        forbid_system=True,
    )
    return DataRow(
        table=table,
        key=key,
        values=values,
        preserve=ConcurrentStableFrozenList(str(item) for item in cast("list[Any]", preserve_raw)),
        update_when=update_when,
    )


def _parse_columns(
    raw: object,
    *,
    where: str,
    allowed: ConcurrentStableFrozenSet[str] | None,
    forbid_system: bool,
) -> ConcurrentStableFrozenDict[str, object]:
    """解析列 → 值（含引用 / 敏感占位）。"""
    parsed: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    if not isinstance(raw, dict):  # pragma: no cover - 前置校验拦截：_parse_row 已校验三类映射为表
        raise DataFileError(f"数据行结构非法：{where} → 须为表")
    entries: Any = cast("dict[str, Any]", raw)
    for column, value in entries.items():
        if not column:
            raise DataFileError(f"数据行结构非法：{where} → 列名须为非空字符串")
        if forbid_system and column in _FORBIDDEN_KEY_COLUMNS:
            raise DataFileError(f"数据行结构非法：{where} → 自然键禁用系统列 {column}")
        if column in ("id", "created_at", "created_by", "updated_at", "updated_by", "deleted_at"):
            raise DataFileError(f"数据行结构非法：{where} → 值列禁用系统列 {column}")
        if allowed is not None and column not in allowed:
            raise DataFileError(f"数据行结构非法：{where} → 未知列 {column}")
        parsed[column] = _parse_value(value, where=f"{where}.{column}")
    return ConcurrentStableFrozenDict(dict(parsed))


def _parse_value(value: object, *, where: str) -> object:
    """解析单值：标量 / JSON / 引用 / 敏感占位。"""
    if isinstance(value, dict):
        mapping = cast("dict[str, Any]", value)
        if "$ref" in mapping:
            return _parse_ref(mapping["$ref"], where=where)
        if "$secret" in mapping:
            reference = mapping["$secret"]
            if not isinstance(reference, str) or not reference.strip():
                raise DataFileError(f"数据行结构非法：{where} → $secret 须为非空字符串")
            return DataSecret(reference=reference.strip())
        return ConcurrentStableFrozenDict(
            {str(key): _parse_value(item, where=f"{where}.{key}") for key, item in mapping.items()}
        )
    if isinstance(value, list):
        sequence = cast("list[Any]", value)
        return ConcurrentStableFrozenList(_parse_value(item, where=f"{where}[]") for item in sequence)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise DataFileError(f"数据行结构非法：{where} → 不支持的值类型 {type(value).__name__}")


def _parse_ref(raw: object, *, where: str) -> DataRef:
    """解析 `$ref`（表 + 自然键 + 列）。"""
    if not isinstance(raw, dict):
        raise DataFileError(f"数据行结构非法：{where} → $ref 须为表")
    data = cast("dict[str, Any]", raw)
    table = str(data.get("table") or "").strip()
    column = str(data.get("column") or "id").strip()
    key_raw: Any = data.get("key")
    if not table or not isinstance(key_raw, dict) or not key_raw:
        raise DataFileError(f"数据行结构非法：{where} → $ref 须含 table 与 key")
    key_entries = cast("dict[str, Any]", key_raw)
    return DataRef(
        table=table,
        key=ConcurrentStableFrozenDict(
            {str(column): _parse_value(item, where=f"{where}.$ref.{column}") for column, item in key_entries.items()}
        ),
        column=column,
    )


def _allowed_columns(columns_of: object | None, table: str) -> ConcurrentStableFrozenSet[str] | None:
    """从「表名 → 列集合」映射取允许列（无该表时返回空集，交调用方决定）。"""
    if columns_of is None:
        return None
    mapping = cast("dict[str, Iterable[str]]", columns_of)
    columns = mapping.get(table)
    if columns is None:
        return ConcurrentStableFrozenSet()
    return ConcurrentStableFrozenSet(str(column) for column in columns)
