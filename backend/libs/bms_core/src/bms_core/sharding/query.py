"""分片查询规格、跨分片查询声明注册表与分片键守卫（阶段十三 02_02）。

- `ShardQuerySpec`：冻结查询规格（逻辑表 + 显式分片键 / 时间范围 + 租户 + 排序 + 分页）；
- `CrossShardQueryRecord`：跨分片查询声明记录（逻辑表、日志类型、租户策略、时间字段、排序白名单、
  默认排序、台账范围），基座常量四条（旧三类 `ledger_scope=all` 保持阶段十遗留原口径，开放日志
  `ledger_scope=active`）；装载期幂等登记，冲突或非法字段整批原子拒绝（`ConfigError`）；
- 守卫（`require_shard_key` / `validate_shard_query_spec`）：未登记普通表不加约束；已登记表按注册表
  fail-closed，缺键 / 非法键 / 非法范围 / 未登记或未启用 / 非法排序 / 缺租户 / 非法分页统一
  `ParamError`（10001），拒绝前不查询台账、不构造物理表、不生成 SQL；
- 本模块只依赖 `bms_core.sharding.*` 与 `bms_core.core.*`，不导入审计 / 服务 / 指标实现，避免反向依赖。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Self, cast

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ConfigError, ParamError
from bms_core.core.objects import BaseRegistryRecordContract, BaseValueObject
from bms_core.sharding.months import month_key, parse_month
from bms_core.sharding.registry import SHARD_STATUS_ENABLED, get_shard_record

__all__ = [
    "CROSS_SHARD_LEDGER_ACTIVE",
    "CROSS_SHARD_LEDGER_ALL",
    "CROSS_SHARD_QUERY_RECORDS",
    "CROSS_SHARD_SORT_ORDERS",
    "CROSS_SHARD_TENANT_PLATFORM_ADMIN",
    "CROSS_SHARD_TENANT_REQUIRED",
    "SHARD_QUERY_REASON_INVALID_PAGINATION",
    "SHARD_QUERY_REASON_INVALID_RANGE",
    "SHARD_QUERY_REASON_INVALID_RESULT",
    "SHARD_QUERY_REASON_INVALID_SHARD_KEY",
    "SHARD_QUERY_REASON_INVALID_SORT",
    "SHARD_QUERY_REASON_INVALID_TENANT",
    "SHARD_QUERY_REASON_MISSING_SHARD_KEY",
    "SHARD_QUERY_REASON_TABLE_NOT_ENABLED",
    "SHARD_QUERY_REASON_UNKNOWN_DECLARATION",
    "CrossShardQueryRecord",
    "ShardQuerySpec",
    "cross_shard_query_records",
    "get_cross_shard_query_record",
    "register_cross_shard_queries",
    "require_cross_shard_query_record",
    "require_shard_key",
    "reset_cross_shard_queries",
    "shard_key_rejection_reason",
    "shard_query_spec_rejection_reason",
    "validate_shard_query_spec",
]

CROSS_SHARD_TENANT_REQUIRED = "required"
"""租户策略：强制按租户过滤（查询必须携带租户主键）。"""

CROSS_SHARD_TENANT_PLATFORM_ADMIN = "platform_admin"
"""租户策略：审计管理员平台级查询（保留跨租户能力）。"""

CROSS_SHARD_LEDGER_ACTIVE = "active"
"""台账范围：仅 `active` 月份（`active_months_between`）。"""

CROSS_SHARD_LEDGER_ALL = "all"
"""台账范围：全部未删除月份（既有 `months_between`；旧三类遗留兼容）。"""

CROSS_SHARD_SORT_ORDERS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(("asc", "desc"))
"""排序方向白名单。"""

CROSS_SHARD_TIME_FIELD = "occurred_at"
"""跨分片查询固定时间字段（四类审计日志时间列一致）。"""

_DEFAULT_SORTABLE_FIELDS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(("occurred_at", "id"))
_IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]*$")

SHARD_QUERY_REASON_MISSING_SHARD_KEY = "missing_shard_key"
"""拒绝原因：既无显式分片键也无完整时间范围。"""

SHARD_QUERY_REASON_INVALID_SHARD_KEY = "invalid_shard_key"
"""拒绝原因：分片键类型非法或月份键非法。"""

SHARD_QUERY_REASON_INVALID_RANGE = "invalid_range"
"""拒绝原因：时间范围端点缺失 / 类型非法 / 倒置。"""

SHARD_QUERY_REASON_UNKNOWN_DECLARATION = "unknown_declaration"
"""拒绝原因：跨分片查询声明未登记或与日志类型不匹配。"""

SHARD_QUERY_REASON_TABLE_NOT_ENABLED = "table_not_enabled"
"""拒绝原因：逻辑表未登记分片规则或处于 `planned` 未启用。"""

SHARD_QUERY_REASON_INVALID_SORT = "invalid_sort"
"""拒绝原因：排序字段不在白名单或排序方向非法。"""

SHARD_QUERY_REASON_INVALID_TENANT = "invalid_tenant"
"""拒绝原因：强制租户查询缺租户或租户主键类型非法。"""

SHARD_QUERY_REASON_INVALID_PAGINATION = "invalid_pagination"
"""拒绝原因：页码或每页条数非正整数。"""

SHARD_QUERY_REASON_INVALID_RESULT = "invalid_result"
"""拒绝原因：开放调用日志结果筛选值非法（仅 `success` / `failed`）。"""

_REASON_MESSAGES: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        SHARD_QUERY_REASON_MISSING_SHARD_KEY: "分片查询缺少分片键或完整时间范围",
        SHARD_QUERY_REASON_INVALID_SHARD_KEY: "分片键类型或月份键非法",
        SHARD_QUERY_REASON_INVALID_RANGE: "分片查询时间范围非法",
        SHARD_QUERY_REASON_UNKNOWN_DECLARATION: "跨分片查询声明未登记或与日志类型不匹配",
        SHARD_QUERY_REASON_TABLE_NOT_ENABLED: "分片表未登记或未启用",
        SHARD_QUERY_REASON_INVALID_SORT: "分片查询排序字段或方向非法",
        SHARD_QUERY_REASON_INVALID_TENANT: "分片查询租户主键缺失或非法",
        SHARD_QUERY_REASON_INVALID_PAGINATION: "分片查询分页参数非法",
        SHARD_QUERY_REASON_INVALID_RESULT: "开放调用日志结果筛选非法",
    }
)


@dataclass(frozen=True)
class ShardQuerySpec(BaseValueObject):
    """分片查询规格（冻结值对象；守卫校验前不触达台账 / 物理表）。"""

    logical_table: str
    occurred_from: datetime | None = None
    occurred_to: datetime | None = None
    shard_key: str | datetime | None = None
    tenant_id: int | None = None
    sort_by: str | None = None
    sort_order: str = "desc"
    page: int = 1
    size: int = 20


@dataclass(frozen=True)
class CrossShardQueryRecord(BaseRegistryRecordContract):
    """跨分片查询声明记录（冻结值对象；与分片注册表同属声明注册表模式）。"""

    logical_table: str
    log_type: str
    tenant_policy: str = CROSS_SHARD_TENANT_REQUIRED
    time_field: str = CROSS_SHARD_TIME_FIELD
    sortable_fields: ConcurrentStableFrozenList[str] = field(
        default_factory=lambda: _copy_sortable_fields(_DEFAULT_SORTABLE_FIELDS)
    )
    default_sort_by: str = CROSS_SHARD_TIME_FIELD
    default_sort_order: str = "desc"
    ledger_scope: str = CROSS_SHARD_LEDGER_ACTIVE

    @classmethod
    def from_row(cls, row: object) -> Self:
        """按声明字段从同构对象构造记录（测试 / 外部视图适配用）。

        Args:
            row: 具备声明字段的对象。

        Returns:
            Self: 跨分片查询声明记录。
        """
        data = cast("Any", row)
        raw_sortable: object = cast("object", getattr(data, "sortable_fields", _DEFAULT_SORTABLE_FIELDS))
        sortable_fields = _copy_sortable_fields(raw_sortable)
        return cls(
            logical_table=cast("str", data.logical_table),
            log_type=cast("str", data.log_type),
            tenant_policy=cast("str", getattr(data, "tenant_policy", CROSS_SHARD_TENANT_REQUIRED)),
            time_field=cast("str", getattr(data, "time_field", CROSS_SHARD_TIME_FIELD)),
            sortable_fields=sortable_fields,
            default_sort_by=cast("str", getattr(data, "default_sort_by", CROSS_SHARD_TIME_FIELD)),
            default_sort_order=cast("str", getattr(data, "default_sort_order", "desc")),
            ledger_scope=cast("str", getattr(data, "ledger_scope", CROSS_SHARD_LEDGER_ACTIVE)),
        )


def _copy_sortable_fields(value: object) -> ConcurrentStableFrozenList[str]:
    """复制可排序字段集合为冻结列表（非法类型原样返回空列表以便登记校验报错）。"""
    if not isinstance(value, Iterable) or isinstance(value, (str, bytes)):
        return ConcurrentStableFrozenList()
    return ConcurrentStableFrozenList(cast("Iterable[str]", value))


CROSS_SHARD_QUERY_RECORDS: ConcurrentStableList[CrossShardQueryRecord] = ConcurrentStableList(
    (
        CrossShardQueryRecord(
            logical_table="sys_operation_log",
            log_type="operation",
            tenant_policy=CROSS_SHARD_TENANT_PLATFORM_ADMIN,
            sortable_fields=ConcurrentStableFrozenList(("occurred_at", "id")),
            ledger_scope=CROSS_SHARD_LEDGER_ALL,
        ),
        CrossShardQueryRecord(
            logical_table="sys_login_log",
            log_type="login",
            tenant_policy=CROSS_SHARD_TENANT_PLATFORM_ADMIN,
            sortable_fields=ConcurrentStableFrozenList(("occurred_at", "id")),
            ledger_scope=CROSS_SHARD_LEDGER_ALL,
        ),
        CrossShardQueryRecord(
            logical_table="sys_data_audit_log",
            log_type="data_audit",
            tenant_policy=CROSS_SHARD_TENANT_PLATFORM_ADMIN,
            sortable_fields=ConcurrentStableFrozenList(("occurred_at", "id")),
            ledger_scope=CROSS_SHARD_LEDGER_ALL,
        ),
        CrossShardQueryRecord(
            logical_table="sys_open_log",
            log_type="open",
            tenant_policy=CROSS_SHARD_TENANT_REQUIRED,
            sortable_fields=ConcurrentStableFrozenList(("occurred_at", "cost_time", "status", "id")),
            ledger_scope=CROSS_SHARD_LEDGER_ACTIVE,
        ),
    )
)
"""基座跨分片查询声明（插入序；旧三类 `ledger_scope=all` 保持遗留边界，开放日志 `active`）。"""

_BASE_BY_NAME: ConcurrentStableDict[str, CrossShardQueryRecord] = ConcurrentStableDict(
    (record.logical_table, record) for record in CROSS_SHARD_QUERY_RECORDS
)
"""基座声明索引（按逻辑表）。"""

_REGISTERED: ConcurrentStableDict[str, CrossShardQueryRecord] = ConcurrentStableDict()
"""装载期注册的跨分片查询声明（插入序）。"""


def _reason_message(reason: str, logical_table: str) -> str:
    """按拒绝原因构造参数非法文案。

    Args:
        reason: 拒绝原因常量值。
        logical_table: 逻辑表名。

    Returns:
        str: 参数非法文案。
    """
    base = _REASON_MESSAGES.get(reason, "分片查询参数非法")
    return f"{base}：{logical_table}"


def _invalid(reason: str, logical_table: str) -> ParamError:
    """构造参数非法异常。"""
    return ParamError(_reason_message(reason, logical_table))


def _validate_cross_shard_record(record: CrossShardQueryRecord) -> None:
    """校验跨分片查询声明字段与归属（非法抛 `ConfigError`）。

    Args:
        record: 跨分片查询声明记录。

    Raises:
        ConfigError: 任一字段非法或对应逻辑表未在分片注册表启用。
    """
    raw_logical: object = cast("object", record.logical_table)
    if not isinstance(raw_logical, str) or not _IDENTIFIER_RE.fullmatch(raw_logical):
        raise ConfigError(f"跨分片查询声明逻辑表名非法：{record.logical_table!r}")
    raw_log_type: object = cast("object", record.log_type)
    if not isinstance(raw_log_type, str) or not _IDENTIFIER_RE.fullmatch(raw_log_type):
        raise ConfigError(f"跨分片查询声明日志类型非法：{record.logical_table} → {record.log_type!r}")
    shard_record = get_shard_record(raw_logical)
    if shard_record is None or shard_record.status != SHARD_STATUS_ENABLED:
        raise ConfigError(f"跨分片查询声明逻辑表未在分片注册表启用：{raw_logical}")
    if record.tenant_policy not in (CROSS_SHARD_TENANT_REQUIRED, CROSS_SHARD_TENANT_PLATFORM_ADMIN):
        raise ConfigError(f"跨分片查询租户策略非法：{raw_logical} → {record.tenant_policy!r}")
    if record.time_field != CROSS_SHARD_TIME_FIELD:
        raise ConfigError(f"跨分片查询时间字段非法：{raw_logical} → {record.time_field!r}")
    raw_fields: object = cast("object", record.sortable_fields)
    if not isinstance(raw_fields, ConcurrentStableFrozenList) or not raw_fields:
        raise ConfigError(f"跨分片查询排序白名单不得为空且须为冻结列表：{raw_logical}")
    seen: ConcurrentStableDict[str, bool] = ConcurrentStableDict()
    has_id = False
    for field_name in cast("Iterable[object]", raw_fields):
        if not isinstance(field_name, str) or not _IDENTIFIER_RE.fullmatch(field_name):
            raise ConfigError(f"跨分片查询排序字段非法：{raw_logical} → {field_name!r}")
        if field_name in seen:
            raise ConfigError(f"跨分片查询排序字段重复：{raw_logical} → {field_name}")
        seen.set(field_name, True)
        if field_name == "id":
            has_id = True
    if not has_id:
        raise ConfigError(f"跨分片查询排序白名单必须包含 id：{raw_logical}")
    raw_default_sort: object = cast("object", record.default_sort_by)
    if not isinstance(raw_default_sort, str) or raw_default_sort not in seen:
        raise ConfigError(f"跨分片查询默认排序字段不在白名单：{raw_logical} → {record.default_sort_by!r}")
    if record.default_sort_order not in CROSS_SHARD_SORT_ORDERS:
        raise ConfigError(f"跨分片查询默认排序方向非法：{raw_logical} → {record.default_sort_order!r}")
    if record.ledger_scope not in (CROSS_SHARD_LEDGER_ACTIVE, CROSS_SHARD_LEDGER_ALL):
        raise ConfigError(f"跨分片查询台账范围非法：{raw_logical} → {record.ledger_scope!r}")


def register_cross_shard_queries(records: Iterable[CrossShardQueryRecord]) -> None:
    """装载期注册跨分片查询声明（幂等；同逻辑表冲突或非法字段整批原子拒绝）。

    Args:
        records: 跨分片查询声明记录（插入序）。

    Raises:
        ConfigError: 字段非法或与基座 / 已注册 / 同批冲突；本批不写入任何条目。
    """
    pending: ConcurrentStableDict[str, CrossShardQueryRecord] = ConcurrentStableDict()
    for record in records:
        _validate_cross_shard_record(record)
        existing = get_cross_shard_query_record(record.logical_table)
        if existing is None:
            existing = pending.get(record.logical_table)
        if existing is not None:
            if existing == record:
                continue
            raise ConfigError(f"跨分片查询声明冲突：{record.logical_table}")
        pending.set(record.logical_table, record)
    for logical_table, record in pending.items():
        _REGISTERED.set(logical_table, record)


def reset_cross_shard_queries() -> None:
    """清空装载期注册（测试隔离用；不影响基座常量）。"""
    _REGISTERED.clear()


def cross_shard_query_records() -> ConcurrentStableList[CrossShardQueryRecord]:
    """取跨分片查询声明合并只读视图（基座在前、装载期注册在后，按逻辑表唯一）。

    Returns:
        ConcurrentStableList[CrossShardQueryRecord]: 声明记录列表（插入序）。
    """
    records: ConcurrentStableList[CrossShardQueryRecord] = ConcurrentStableList(CROSS_SHARD_QUERY_RECORDS)
    for record in _REGISTERED.values():
        records.add(record)
    return records


def get_cross_shard_query_record(logical_table: str) -> CrossShardQueryRecord | None:
    """按逻辑表取跨分片查询声明。

    Args:
        logical_table: 逻辑表名。

    Returns:
        CrossShardQueryRecord | None: 声明记录；未登记返回 None。
    """
    base = _BASE_BY_NAME.get(logical_table)
    if base is not None:
        return base
    return _REGISTERED.get(logical_table)


def require_cross_shard_query_record(logical_table: str) -> CrossShardQueryRecord:
    """按逻辑表取跨分片查询声明（未登记即拒绝）。

    Args:
        logical_table: 逻辑表名。

    Returns:
        CrossShardQueryRecord: 声明记录。

    Raises:
        ParamError: 逻辑表未登记跨分片查询声明（10001）。
    """
    record = get_cross_shard_query_record(logical_table)
    if record is None:
        raise _invalid(SHARD_QUERY_REASON_UNKNOWN_DECLARATION, logical_table)
    return record


def _check_shard_key(logical_table: str, shard_key: str | datetime | None) -> tuple[str | None, str | None]:
    """校验注册表级分片键（返回归一月份键或拒绝原因）。

    Args:
        logical_table: 逻辑表名。
        shard_key: 分片键（`yyyyMM` 字符串 / `datetime` / `None`）。

    Returns:
        tuple[str | None, str | None]: （归一月份键或 None, 拒绝原因或 None）；
        未登记表返回 `(None, None)`（不加约束）。
    """
    record = get_shard_record(logical_table)
    if record is None:
        return None, None
    if record.status != SHARD_STATUS_ENABLED:
        return None, SHARD_QUERY_REASON_TABLE_NOT_ENABLED
    raw_key: object = cast("object", shard_key)
    if raw_key is None:
        return None, SHARD_QUERY_REASON_MISSING_SHARD_KEY
    if isinstance(raw_key, str):
        try:
            parse_month(raw_key)
        except ValueError:
            return None, SHARD_QUERY_REASON_INVALID_SHARD_KEY
        return raw_key, None
    if isinstance(raw_key, datetime):
        return month_key(raw_key), None
    return None, SHARD_QUERY_REASON_INVALID_SHARD_KEY


def shard_key_rejection_reason(logical_table: str, shard_key: str | datetime | None) -> str | None:
    """取注册表级分片键拒绝原因（未登记表 / 合法键返回 None）。

    Args:
        logical_table: 逻辑表名。
        shard_key: 分片键。

    Returns:
        str | None: 拒绝原因常量值；未拒绝返回 None。
    """
    _month, reason = _check_shard_key(logical_table, shard_key)
    return reason


def require_shard_key(logical_table: str, shard_key: str | datetime | None) -> str | None:
    """注册表级分片键守卫：未登记普通表不加约束；已登记启用表要求合法显式键。

    Args:
        logical_table: 逻辑表名。
        shard_key: 分片键（`yyyyMM` 月份键或时间点）。

    Returns:
        str | None: 归一月份键；未登记表返回 None。

    Raises:
        ParamError: `planned` 表 / 缺键 / 类型非法 / 非法月份（10001）。
    """
    month, reason = _check_shard_key(logical_table, shard_key)
    if reason is not None:
        raise _invalid(reason, logical_table)
    return month


def _check_shard_query_spec(spec: ShardQuerySpec) -> tuple[CrossShardQueryRecord | None, str | None]:
    """校验分片查询规格（无 SQL；返回声明记录或拒绝原因）。

    Args:
        spec: 分片查询规格。

    Returns:
        tuple[CrossShardQueryRecord | None, str | None]: （声明记录或 None, 拒绝原因或 None）。
    """
    raw_logical: object = cast("object", spec.logical_table)
    if not isinstance(raw_logical, str) or not raw_logical:
        return None, SHARD_QUERY_REASON_TABLE_NOT_ENABLED
    shard_record = get_shard_record(raw_logical)
    if shard_record is None or shard_record.status != SHARD_STATUS_ENABLED:
        return None, SHARD_QUERY_REASON_TABLE_NOT_ENABLED

    raw_key: object = cast("object", spec.shard_key)
    has_shard_key = raw_key is not None
    if has_shard_key:
        if isinstance(raw_key, str):
            try:
                parse_month(raw_key)
            except ValueError:
                return None, SHARD_QUERY_REASON_INVALID_SHARD_KEY
        elif isinstance(raw_key, datetime):
            month_key(raw_key)
        else:
            return None, SHARD_QUERY_REASON_INVALID_SHARD_KEY

    raw_from: object = cast("object", spec.occurred_from)
    raw_to: object = cast("object", spec.occurred_to)
    if raw_from is not None or raw_to is not None:
        if not isinstance(raw_from, datetime) or not isinstance(raw_to, datetime):
            return None, SHARD_QUERY_REASON_INVALID_RANGE
        try:
            if raw_to < raw_from:
                return None, SHARD_QUERY_REASON_INVALID_RANGE
        except TypeError:
            return None, SHARD_QUERY_REASON_INVALID_RANGE
    elif not has_shard_key:
        return None, SHARD_QUERY_REASON_MISSING_SHARD_KEY

    declaration = get_cross_shard_query_record(raw_logical)
    if declaration is None:
        return None, SHARD_QUERY_REASON_UNKNOWN_DECLARATION

    raw_sort_by: object = cast("object", spec.sort_by)
    if raw_sort_by is None or raw_sort_by == "":
        sort_by = declaration.default_sort_by
    elif isinstance(raw_sort_by, str):
        sort_by = raw_sort_by
    else:
        return None, SHARD_QUERY_REASON_INVALID_SORT
    if sort_by not in declaration.sortable_fields:
        return None, SHARD_QUERY_REASON_INVALID_SORT
    raw_order: object = cast("object", spec.sort_order)
    if not isinstance(raw_order, str) or raw_order not in CROSS_SHARD_SORT_ORDERS:
        return None, SHARD_QUERY_REASON_INVALID_SORT

    raw_tenant: object = cast("object", spec.tenant_id)
    if raw_tenant is None:
        if declaration.tenant_policy == CROSS_SHARD_TENANT_REQUIRED:
            return None, SHARD_QUERY_REASON_INVALID_TENANT
    elif isinstance(raw_tenant, bool) or not isinstance(raw_tenant, int) or raw_tenant <= 0:
        return None, SHARD_QUERY_REASON_INVALID_TENANT

    raw_page: object = cast("object", spec.page)
    raw_size: object = cast("object", spec.size)
    if isinstance(raw_page, bool) or not isinstance(raw_page, int) or raw_page < 1:
        return None, SHARD_QUERY_REASON_INVALID_PAGINATION
    if isinstance(raw_size, bool) or not isinstance(raw_size, int) or raw_size < 1:
        return None, SHARD_QUERY_REASON_INVALID_PAGINATION
    return declaration, None


def shard_query_spec_rejection_reason(spec: ShardQuerySpec) -> str | None:
    """取分片查询规格拒绝原因（合法返回 None；无 SQL）。

    Args:
        spec: 分片查询规格。

    Returns:
        str | None: 拒绝原因常量值；通过返回 None。
    """
    _declaration, reason = _check_shard_query_spec(spec)
    return reason


def validate_shard_query_spec(spec: ShardQuerySpec) -> CrossShardQueryRecord:
    """校验分片查询规格与跨分片查询声明（纯内存，拒绝前无 SQL）。

    Args:
        spec: 分片查询规格。

    Returns:
        CrossShardQueryRecord: 校验通过的声明记录。

    Raises:
        ParamError: 未登记 / 未启用、缺键 / 非法键 / 非法范围、未登记声明、
            非法排序 / 缺租户 / 非法分页（10001）。
    """
    declaration, reason = _check_shard_query_spec(spec)
    if declaration is None:
        raise _invalid(reason or SHARD_QUERY_REASON_UNKNOWN_DECLARATION, str(spec.logical_table))
    return declaration
