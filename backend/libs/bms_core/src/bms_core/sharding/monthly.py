"""按月分片路由器（真实实现）：逻辑表 + 分片键（月份 / 时间）→ 物理表绑定。

- 未登记逻辑表原样返回（`default` + 逻辑表，普通表零影响）；
- 已登记 `planned` 表（如预留的 `ai_chat_log`）拒绝解析（`ParamError`，不建表、不生成 SQL）；
- 已登记 `enabled` 表要求显式分片键（`yyyyMM` 字符串或 `datetime`），按注册表模板渲染物理表名，
  库键默认平台服务库（`PLATFORM_DB_KEY`）；缺键 / 类型非法 / 非法月份均抛 `ParamError`（10001）；
- 不查台账、不建表、不推断当前时间（显式解析，不做透明代理）。
"""

from __future__ import annotations

from datetime import datetime
from typing import cast

from bms_core.core.exceptions import ParamError
from bms_core.db.keys import PLATFORM_DB_KEY
from bms_core.sharding.base import ShardBinding, ShardingRouter
from bms_core.sharding.months import month_key
from bms_core.sharding.registry import (
    SHARD_STATUS_ENABLED,
    get_shard_record,
    render_physical_table,
)

__all__ = ["MonthlyShardingRouter"]


class MonthlyShardingRouter(ShardingRouter):
    """按月分片路由器（`plugin_key="sharding"`、实现名 `monthly`，零参自动登记）。"""

    plugin_name: str = "monthly"

    def resolve(self, logical_table: str, *, shard_key: str | datetime | None = None) -> ShardBinding:
        """按逻辑表与分片键解析物理绑定。

        Args:
            logical_table: 逻辑表名。
            shard_key: 分片键（`yyyyMM` 字符串或 `datetime`；已登记启用表必填）。

        Returns:
            ShardBinding: 物理库键 + 物理表名。

        Raises:
            ParamError: 已登记表未启用、缺分片键、分片键类型 / 月份非法或渲染结果非法（10001）。
        """
        record = get_shard_record(logical_table)
        if record is None:
            return ShardBinding(db_key="default", physical_table=logical_table)
        if record.status != SHARD_STATUS_ENABLED:
            raise ParamError(f"分片表未启用：{logical_table}")
        if shard_key is None:
            raise ParamError(f"分片表解析缺少分片键：{logical_table}")
        raw_key: object = cast("object", shard_key)
        if isinstance(raw_key, str):
            month = raw_key
        elif isinstance(raw_key, datetime):
            month = month_key(raw_key)
        else:
            raise ParamError(f"分片键类型非法：{type(raw_key).__name__}（应为 yyyyMM 或 datetime）")
        return ShardBinding(
            db_key=PLATFORM_DB_KEY,
            physical_table=render_physical_table(record, month),
        )
