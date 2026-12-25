"""审计分片预创建适配（阶段十三 02_03）：逻辑表与审计日志类型互查。

- 映射唯一来源为 `bms_core.audit.shards.LOGIC_TABLES`（不另立第二套对应表）；
- 平台通用预创建入口据此把注册表已启用逻辑表映射为 `LogShardRepository` 日志类型；
- 非审计分片表回落逻辑表名作为展示标识（预留后续阶段接入自身执行器与指标）。
"""

from __future__ import annotations

from bms_core.audit.shards import LOGIC_TABLES
from bms_core.core.concurrent import ConcurrentStableDict

__all__ = ["audit_log_type_of", "audit_shard_type_label"]

_AUDIT_LOG_TYPES: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {logical_table: log_type for log_type, logical_table in LOGIC_TABLES.items()}
)
"""逻辑表名 → 审计日志类型（由 `LOGIC_TABLES` 反向派生）。"""


def audit_log_type_of(logical_table: str) -> str | None:
    """按逻辑表取审计日志类型。

    Args:
        logical_table: 逻辑表名。

    Returns:
        str | None: 四类审计日志返回 `log_type`；非审计表返回 None。
    """
    return _AUDIT_LOG_TYPES.get(logical_table)


def audit_shard_type_label(logical_table: str) -> str:
    """取分片类型展示标识（审计取 `log_type`，非审计回落逻辑表名）。

    Args:
        logical_table: 逻辑表名。

    Returns:
        str: 展示标识。
    """
    log_type = audit_log_type_of(logical_table)
    return logical_table if log_type is None else log_type
