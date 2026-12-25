"""分片注册表（规则单一来源）：逻辑表 → 分片键类型 + 物理表名模板 + 归属 + 状态。

- 基座常量 `SHARD_TABLE_RECORDS` 登记现有四类审计日志（`enabled`）与预留 `ai_chat_log`（`planned`，
  本阶段不建表 / 模型）；`register_shard_tables()` 供产品仓 / 后续阶段在装载期幂等追加。
- 运行期只读合并视图 `shard_table_records()`（基座在前、装载期登记在后，按逻辑表唯一）；
  `get_shard_record()` 按逻辑表取记录；`render_physical_table()` 校验月份与模板后渲染物理表名。
- 与 `bms_core/services/table_registry.py` 同模式但语义独立：`owner` / `domain` 与表归属登记同值，
  `status` 管「分片是否启用」（`enabled` / `planned`），不比较表归属登记状态（表状态管是否进迁移链）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from string import Formatter
from typing import Any, Self, cast

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ConfigError, ParamError
from bms_core.core.objects import BaseRegistryRecordContract
from bms_core.sharding.months import parse_month

__all__ = [
    "SHARD_KEY_TYPE_TIME",
    "SHARD_STATUS_ENABLED",
    "SHARD_STATUS_PLANNED",
    "SHARD_TABLE_RECORDS",
    "SHARD_TABLE_TEMPLATE",
    "ShardTableRecord",
    "get_shard_record",
    "physical_table_name",
    "register_shard_tables",
    "render_physical_table",
    "require_shard_record",
    "reset_shard_tables",
    "shard_table_records",
]

SHARD_KEY_TYPE_TIME = "time"
"""分片键类型：时间（按月 `yyyyMM`）。"""

SHARD_STATUS_ENABLED = "enabled"
"""分片已启用（可解析 / 可预创建）。"""

SHARD_STATUS_PLANNED = "planned"
"""分片预留未启用（只登记位，不解析、不预创建）。"""

SHARD_TABLE_TEMPLATE = "{logical_table}_{yyyyMM}"
"""缺省物理表名模板（具名占位符 `{logical_table}` / `{yyyyMM}`）。"""

_IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]*$")
"""逻辑表名 / 渲染结果标识符规则（与表归属登记同口径）。"""

_ALLOWED_TEMPLATE_FIELDS: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(("logical_table", "yyyyMM"))
"""模板允许的具名占位符集合。"""

_REQUIRED_TEMPLATE_FIELD = "yyyyMM"
"""模板必须包含的月份占位符。"""


@dataclass(frozen=True)
class ShardTableRecord(BaseRegistryRecordContract):
    """分片表登记记录（规则单一来源；冻结值对象）。"""

    logical_table: str
    owner: str
    domain: str
    key_type: str = SHARD_KEY_TYPE_TIME
    table_template: str = SHARD_TABLE_TEMPLATE
    status: str = SHARD_STATUS_ENABLED
    note: str = ""

    @classmethod
    def from_row(cls, row: object) -> Self:
        """按登记字段从同构对象构造记录（测试 / 外部视图适配用）。

        Args:
            row: 具备登记字段的对象。

        Returns:
            Self: 分片表登记记录。

        Raises:
            AttributeError: 对象缺少必需登记字段。
        """
        data = cast("Any", row)
        return cls(
            logical_table=cast("str", data.logical_table),
            owner=cast("str", data.owner),
            domain=cast("str", data.domain),
            key_type=cast("str", getattr(data, "key_type", SHARD_KEY_TYPE_TIME)),
            table_template=cast("str", getattr(data, "table_template", SHARD_TABLE_TEMPLATE)),
            status=cast("str", getattr(data, "status", SHARD_STATUS_ENABLED)),
            note=cast("str", getattr(data, "note", "")),
        )


SHARD_TABLE_RECORDS: ConcurrentStableList[ShardTableRecord] = ConcurrentStableList(
    (
        ShardTableRecord(
            logical_table="sys_operation_log",
            owner="platform",
            domain="log",
            note="操作日志（06_01；逻辑表名，物理按月分片）",
        ),
        ShardTableRecord(
            logical_table="sys_login_log",
            owner="platform",
            domain="log",
            note="登录日志（06_01；逻辑表名，物理按月分片）",
        ),
        ShardTableRecord(
            logical_table="sys_data_audit_log",
            owner="platform",
            domain="audit",
            note="字段级变更审计（06_02；逻辑表名，物理按月分片）",
        ),
        ShardTableRecord(
            logical_table="sys_open_log",
            owner="platform",
            domain="log",
            note="开放接口调用审计（01_02；逻辑表名，物理按月分片）",
        ),
        ShardTableRecord(
            logical_table="ai_chat_log",
            owner="ai",
            domain="ai",
            status=SHARD_STATUS_PLANNED,
            note="预留登记位（阶段十九启用；本阶段不建表 / 模型 / 表文件）",
        ),
    )
)
"""基座分片表登记（插入序；四类审计日志 enabled + `ai_chat_log` planned）。"""

_BASE_BY_NAME: ConcurrentStableDict[str, ShardTableRecord] = ConcurrentStableDict(
    (record.logical_table, record) for record in SHARD_TABLE_RECORDS
)
"""基座登记索引（按逻辑表）。"""

_REGISTERED: ConcurrentStableDict[str, ShardTableRecord] = ConcurrentStableDict()
"""装载期注册的分片表（产品仓 / 后续阶段启用；插入序）。"""


def _validate_template(record: ShardTableRecord) -> None:
    """校验物理表名模板（具名占位符白名单 + 必须含 `{yyyyMM}`）。

    Args:
        record: 分片表登记记录。

    Raises:
        ConfigError: 模板非法或缺少月份占位符。
    """
    raw_template: object = cast("object", record.table_template)
    if not isinstance(raw_template, str) or not raw_template:
        raise ConfigError(f"分片表物理表模板不得为空：{record.logical_table}")
    template = raw_template
    try:
        parts = list(Formatter().parse(template))
    except ValueError as exc:
        raise ConfigError(f"分片表物理表模板语法非法：{record.logical_table} → {template!r}") from exc
    has_month = False
    for _, field_name, format_spec, conversion in parts:
        if field_name is None:
            continue
        if field_name not in _ALLOWED_TEMPLATE_FIELDS:
            raise ConfigError(f"分片表物理表模板含未登记占位符：{record.logical_table} → {field_name!r}")
        if format_spec or conversion:
            raise ConfigError(f"分片表物理表模板不支持格式说明 / 转换：{record.logical_table} → {template!r}")
        if field_name == _REQUIRED_TEMPLATE_FIELD:
            has_month = True
    if not has_month:
        raise ConfigError(f"分片表物理表模板必须包含 {{{_REQUIRED_TEMPLATE_FIELD}}}：{record.logical_table}")


def _validate_record(record: ShardTableRecord) -> None:
    """校验分片表登记记录（字段 / 归属 / 键类型 / 状态 / 模板）。

    Args:
        record: 分片表登记记录。

    Raises:
        ConfigError: 任一字段非法。
    """
    raw_logical: object = cast("object", record.logical_table)
    if not isinstance(raw_logical, str) or not _IDENTIFIER_RE.fullmatch(raw_logical):
        raise ConfigError(f"分片表逻辑表名非法：{record.logical_table!r}")
    raw_owner: object = cast("object", record.owner)
    if not isinstance(raw_owner, str) or not raw_owner.strip():
        raise ConfigError(f"分片表归属服务不得为空：{record.logical_table}")
    raw_domain: object = cast("object", record.domain)
    if not isinstance(raw_domain, str) or not raw_domain.strip():
        raise ConfigError(f"分片表归属业务域不得为空：{record.logical_table}")
    if record.key_type != SHARD_KEY_TYPE_TIME:
        raise ConfigError(
            f"分片键类型非法：{record.logical_table} → {record.key_type!r}（当前仅支持 {SHARD_KEY_TYPE_TIME}）"
        )
    if record.status not in (SHARD_STATUS_ENABLED, SHARD_STATUS_PLANNED):
        raise ConfigError(f"分片表状态非法：{record.logical_table} → {record.status!r}")
    _validate_template(record)


def register_shard_tables(records: Iterable[ShardTableRecord]) -> None:
    """装载期注册分片表（幂等；同逻辑表冲突或字段非法即整体拒绝）。

    Args:
        records: 分片表登记记录列表（插入序）。

    Raises:
        ConfigError: 字段非法或与既有（基座 / 已注册 / 本批）冲突；本批不写入任何条目。
    """
    pending: ConcurrentStableDict[str, ShardTableRecord] = ConcurrentStableDict()
    for record in records:
        _validate_record(record)
        existing = get_shard_record(record.logical_table)
        if existing is None:
            existing = pending.get(record.logical_table)
        if existing is not None:
            if existing == record:
                continue
            raise ConfigError(f"分片表登记冲突：{record.logical_table}")
        pending.set(record.logical_table, record)
    for logical_table, record in pending.items():
        _REGISTERED.set(logical_table, record)


def reset_shard_tables() -> None:
    """清空装载期注册（测试隔离用；不影响基座常量）。"""
    _REGISTERED.clear()


def shard_table_records() -> ConcurrentStableList[ShardTableRecord]:
    """取分片表合并只读视图（基座在前、装载期注册在后，按逻辑表唯一）。

    Returns:
        ConcurrentStableList[ShardTableRecord]: 登记记录列表（插入序）。
    """
    records: ConcurrentStableList[ShardTableRecord] = ConcurrentStableList(SHARD_TABLE_RECORDS)
    for record in _REGISTERED.values():
        records.add(record)
    return records


def get_shard_record(logical_table: str) -> ShardTableRecord | None:
    """按逻辑表取分片表登记记录。

    Args:
        logical_table: 逻辑表名。

    Returns:
        ShardTableRecord | None: 登记记录；未登记返回 None。
    """
    base = _BASE_BY_NAME.get(logical_table)
    if base is not None:
        return base
    return _REGISTERED.get(logical_table)


def require_shard_record(logical_table: str) -> ShardTableRecord:
    """按逻辑表取登记记录（未登记即拒绝）。

    Args:
        logical_table: 逻辑表名。

    Returns:
        ShardTableRecord: 登记记录。

    Raises:
        ParamError: 逻辑表未登记分片规则（10001）。
    """
    record = get_shard_record(logical_table)
    if record is None:
        raise ParamError(f"未登记的分片表：{logical_table}")
    return record


def render_physical_table(record: ShardTableRecord, month: str) -> str:
    """按模板渲染物理表名（月份与渲染结果双校验）。

    Args:
        record: 分片表登记记录。
        month: 月份键（`yyyyMM`）。

    Returns:
        str: 物理表名。

    Raises:
        ParamError: 月份键非法或渲染结果不是合法标识符（10001）。
    """
    raw_month: object = cast("object", month)
    if not isinstance(raw_month, str):
        raise ParamError(f"月份键须为 yyyyMM 字符串：{month!r}")
    try:
        parse_month(raw_month)
    except ValueError as exc:
        raise ParamError(f"月份键非法（应为 yyyyMM）：{month!r}") from exc
    rendered = record.table_template.format(logical_table=record.logical_table, yyyyMM=raw_month)
    if not _IDENTIFIER_RE.fullmatch(rendered):
        raise ParamError(f"分片物理表名非法：{rendered!r}")
    return rendered


def physical_table_name(logical_table: str, month: str) -> str:
    """按逻辑表与月份取物理表名（未登记表拒绝）。

    Args:
        logical_table: 逻辑表名。
        month: 月份键（`yyyyMM`）。

    Returns:
        str: 物理表名。

    Raises:
        ParamError: 未登记表 / 月份非法 / 渲染结果非法（10001）。
    """
    return render_physical_table(require_shard_record(logical_table), month)
