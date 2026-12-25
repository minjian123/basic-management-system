"""分片路由端口契约套件（Kiwi 3642）：全部已登记实现（monthly / null）跑同一组断言。

为什么放基座：分片能力跨服务共用，契约套件钉住端口面（`ShardBinding` 冻结、未登记表原样返回、
确定性、无副作用、元信息形态）；新增实现必须同时通过本套件。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.sharding.base import ShardBinding, ShardingRouter
from bms_core.sharding.monthly import MonthlyShardingRouter
from bms_core.sharding.null import NullShardingRouter
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3642)


def _implementations() -> ConcurrentStableList[ShardingRouter]:
    """全部已登记实现实例（monthly + null）。

    Returns:
        ConcurrentStableList[ShardingRouter]: 实现实例列表。
    """
    return ConcurrentStableList((MonthlyShardingRouter(), NullShardingRouter()))


class TestShardingPortContract(UnitCase):
    """端口契约：元信息、绑定结果、未登记原样返回、确定性、不可变。"""

    async def test_registry_contains_all_implementations(self) -> None:
        """默认注册表含 sharding:monthly 与 sharding:null 实现。"""
        from bms_core.core.plugin import plugin_registry_snapshot

        bucket = plugin_registry_snapshot().get("sharding")
        assert bucket is not None
        assert bucket.get("monthly") is MonthlyShardingRouter
        assert bucket.get("null") is NullShardingRouter

    async def test_identity_and_metadata(self) -> None:
        """实现类型 / 插件标识 / 端口标识 / describe 前缀。"""
        for router in _implementations():
            assert isinstance(router, ShardingRouter)
            assert router.plugin_key == "sharding"
            assert router.plugin_name in ("monthly", "null")
            assert router.describe().startswith(f"sharding:{router.plugin_name}@")

    async def test_unregistered_table_passthrough_and_frozen_binding(self) -> None:
        """未登记逻辑表原样返回 default + 逻辑表，绑定对象冻结不可写。"""
        for router in _implementations():
            for key in (None, "202611"):
                binding = router.resolve("biz_contract_table", shard_key=key)
                assert isinstance(binding, ShardBinding)
                assert (binding.db_key, binding.physical_table) == ("default", "biz_contract_table")
                with pytest.raises(FrozenInstanceError):
                    binding.db_key = "changed"  # pyright: ignore[reportAttributeAccessIssue]

    async def test_deterministic_and_no_side_effects(self) -> None:
        """同输入同输出且不修改注册表视图（无副作用）。"""
        from bms_core.sharding.registry import shard_table_records

        before = shard_table_records()
        for router in _implementations():
            first = router.resolve("biz_contract_table", shard_key="202612")
            second = router.resolve("biz_contract_table", shard_key="202612")
            assert first == second
        assert shard_table_records() == before
