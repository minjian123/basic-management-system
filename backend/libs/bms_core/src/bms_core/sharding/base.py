"""分片路由能力域：ShardingRouter 抽象与绑定结果（按月分表；真实实现见 `monthly.py`）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from fastapi import Request

from bms_core.core.objects import BaseValueObject
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION, NULL_PLUGIN_NAME, BasePluggable


@dataclass(frozen=True)
class ShardBinding(BaseValueObject):
    """分片解析结果：物理库键 + 物理表名（冻结值对象）。"""

    db_key: str = "default"
    physical_table: str = ""


class ShardingRouter(BasePluggable, ABC):
    """分片路由基座契约：分片键 → 物理库 / 表解析。"""

    key: str = "sharding"
    plugin_key: str = "sharding"
    plugin_name: str = NULL_PLUGIN_NAME
    contract_version: str = DEFAULT_CONTRACT_VERSION

    @abstractmethod
    def resolve(self, logical_table: str, *, shard_key: str | datetime | None = None) -> ShardBinding:
        """解析逻辑表到物理绑定。

        Args:
            logical_table: 逻辑表名。
            shard_key: 分片键（月份键 `yyyyMM` 或时间 `datetime`）；未登记逻辑表可忽略。

        Returns:
            ShardBinding: 物理库 / 表绑定。
        """


def get_sharding_router(request: Request) -> ShardingRouter:
    """依赖注入提供者：取应用装配的分片路由实现（公共依赖经 `api/deps.py` 导出）。

    Args:
        request: 应用请求（取装配落于 `app.state.sharding_router` 的实例）。

    Returns:
        ShardingRouter: 应用装配的分片路由实现。
    """
    return cast("ShardingRouter", request.app.state.sharding_router)
