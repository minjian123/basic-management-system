"""内容指纹（16-3）：对「声明要素 + 目标行值」做稳定序列化后取 SHA-256。

**为什么需要指纹**：版本戳只表达「这一项被有意更新过」，识别不了「内容改了但版本没动」。
指纹由内容计算，用来识别这种漂移——库中已应用指纹与声明指纹不一致、版本又没升，即冲突。

**入指纹的要素**（影响写入结果的才入）：

| 要素 | 是否入 | 说明 |
| --- | --- | --- |
| `name` / 生效库类别 / `owner_level` / `service` / `db_key` 模板 | 是 | 换库 / 换执行方即视为不同项 |
| `policy` / `preserve` | 是 | 改变写入行为（`preserve` 按集合语义升序） |
| `tables`（目标表 → 自然键） | 是 | 统计与判定依据（键升序） |
| 数据文件行（`table` / `key` / `values` / `preserve` / `update_when`） | 是 | 行序参与；`$ref` 只入声明 |
| `$secret` | 是（只入占位名） | 真实值由密钥源注入，不进指纹、不进日志 |
| `declared_version` | **否** | 版本与内容分开；升版本不改指纹 |
| `after` / `environments` / `description` / `op` / `data_file` 路径 | **否** | 不影响写入结果 |

**规范化**：对象键升序、数组保持声明顺序；字符串去行尾空白；整数按十进制、布尔 `true`/`false`；
时间统一 UTC 到秒（`YYYY-MM-DDTHH:MM:SS`）；小数归一化十进制文本；`null` 保留；UTF-8 编码后
取 SHA-256 小写十六进制（64 位，与 `sys_seed_ledger.content_hash` 等宽）。

**两形态共用**：执行器与 16-4 的 SQL 渲染器调用同一个 `seed_fingerprint()`，保证同一库、同一内容
得到同一指纹。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import cast

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.seed.datafile import DataPackage, DataRef, DataRow, DataSecret
from bms_core.services.module_registry import SeedRecord

__all__ = [
    "FINGERPRINT_VERSION",
    "canonical",
    "effective_db_kind",
    "fingerprint_of",
    "seed_fingerprint",
]

FINGERPRINT_VERSION = "seed-fingerprint-v1"
"""指纹口径版本（口径变更即换版本号，旧台账指纹自然判为不一致）。"""


def effective_db_kind(record: SeedRecord) -> str:
    """取种子的**生效**库类别（声明优先，空则按 `db_key` 前缀派生）。

    入指纹取生效值而不是声明原样：`db_kind` 留空与显式写同值语义相同，不该因此判冲突。

    Args:
        record: 种子声明。

    Returns:
        str: 库类别（`platform` / `tenant`）。
    """
    return record.db_kind or record.db_key.split("_", 1)[0]


def seed_fingerprint(record: SeedRecord, package: DataPackage | None = None) -> str:
    """计算一个种子的内容指纹（声明要素 + 数据文件行）。

    Args:
        record: 种子声明。
        package: 数据文件解析结果（`kind=data` 必填；`kind=code` 传 None）。

    Returns:
        str: 64 位小写十六进制 SHA-256。

    Raises:
        ParamError: `kind=data` 未给数据包，或值类型无法规范化。
    """
    facts: ConcurrentStableList[object] = ConcurrentStableList()
    facts.add(_declaration_facts(record))
    if record.kind == "data":
        if package is None:
            raise ParamError(f"种子 {record.name} 为数据载体，计算指纹需要数据文件解析结果")
        facts.add(_data_facts(package))
    elif package is not None:
        raise ParamError(f"种子 {record.name} 不是数据载体，不应传入数据文件")
    return fingerprint_of(facts)


def fingerprint_of(value: object) -> str:
    """对任意已声明结构取指纹（供测试与脚本形态复用）。

    Args:
        value: 可规范化的结构（映射 / 序列 / 标量 / 数据文件值对象）。

    Returns:
        str: 64 位小写十六进制 SHA-256。
    """
    payload = json.dumps(canonical(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def canonical(value: object) -> object:
    """把值规范化为**稳定可序列化**结构（同一内容必得同一结果）。

    Args:
        value: 任意声明值（含数据文件值对象与并发集合）。

    Returns:
        object: 规范化后的 JSON 原生结构。

    Raises:
        ParamError: 出现无法规范化的类型（fail-closed，不静默转字符串）。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, DataRef):
        return {
            "$ref": {
                "table": value.table,
                "column": value.column,
                "key": canonical(dict(value.key)),
            }
        }
    if isinstance(value, DataSecret):
        return {"$secret": value.reference}
    if isinstance(value, str):
        return value.rstrip()
    if isinstance(value, int):
        return value
    if isinstance(value, (float, Decimal)):
        return {"$num": _decimal_text(value)}
    if isinstance(value, (datetime, date)):
        return {"$ts": _timestamp(value)}
    if value is None:
        return None
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        return {str(key): canonical(item) for key, item in mapping.items()}
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return [canonical(item) for item in cast("Sequence[object]", value)]
    raise ParamError(f"指纹无法规范化值：{type(value).__name__}（数据文件含不支持的类型）")


def _declaration_facts(record: SeedRecord) -> object:
    """取声明要素（只含影响写入结果的字段）。"""
    return {
        "name": record.name,
        "db_kind": effective_db_kind(record),
        "owner_level": record.owner_level,
        "service": record.service,
        "db_key": record.db_key,
        "policy": record.policy,
        "preserve": sorted(record.preserve),
        "tables": dict(record.tables),
    }


def _data_facts(package: DataPackage) -> object:
    """取数据文件行（保持声明顺序；行级保留列按集合语义升序）。"""
    rows: ConcurrentStableList[object] = ConcurrentStableList()
    for row in package.rows:
        rows.add(_row_facts(row))
    return {"exclusive": package.exclusive, "rows": rows}


def _row_facts(row: DataRow) -> object:
    """取单行要素（自然键 / 值 / 行级保留列 / 校正条件）。"""
    return {
        "table": row.table,
        "key": dict(row.key),
        "values": dict(row.values),
        "preserve": sorted(row.preserve),
        "update_when": dict(row.update_when),
    }


def _decimal_text(value: float | Decimal) -> str:
    """把小数归一化成十进制文本（去尾零、不用科学计数法、负零归一为 0）。"""
    decimal = Decimal(str(value))
    text = format(decimal.normalize(), "f")
    return "0" if text == "-0" else text


def _timestamp(value: datetime | date) -> str:
    """把时间统一成 UTC、秒级、无时区后缀的文本（纯日期按当日零点）。"""
    moment = datetime(
        value.year,
        value.month,
        value.day,
        getattr(value, "hour", 0),
        getattr(value, "minute", 0),
        getattr(value, "second", 0),
        getattr(value, "microsecond", 0),
        tzinfo=getattr(value, "tzinfo", None),
    )
    normalized = moment.replace(tzinfo=moment.tzinfo or UTC).astimezone(UTC)
    return normalized.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S")
