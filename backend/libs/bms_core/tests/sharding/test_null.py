"""分片路由占位实现（Kiwi 2739）：不路由、原样返回逻辑表。

为什么钉住：未开启分片时装配的是它。它必须**保持逻辑表名不变**且落到缺省库——
若把逻辑表名改写成别的形态，所有未分片表的取数都会指向不存在的表；若返回空表名，
上层拼出的 SQL 直接语法错误。
"""

from __future__ import annotations

import pytest

from bms_core.sharding.base import ShardBinding, ShardingRouter
from bms_core.sharding.null import NullShardingRouter
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2739)


class TestNullRouter(UnitCase):
    """占位路由的解析结果。"""

    async def test_keeps_logical_table(self) -> None:
        """逻辑表名原样返回，落 `default` 库。"""
        binding = NullShardingRouter().resolve("biz_order")

        assert isinstance(binding, ShardBinding)
        assert (binding.db_key, binding.physical_table) == ("default", "biz_order")

    async def test_shard_key_is_ignored(self) -> None:
        """给了分片键也不改变结果（占位不路由）。"""
        router = NullShardingRouter()

        assert router.resolve("biz_order", shard_key="202611").physical_table == "biz_order"

    async def test_is_sharding_port(self) -> None:
        """是合法分片端口实现（装配可直接取用）。"""
        assert isinstance(NullShardingRouter(), ShardingRouter)
