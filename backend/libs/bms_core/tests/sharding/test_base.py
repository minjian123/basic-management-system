"""分片路由契约（Kiwi 2738）：绑定结果与端口标识。

为什么钉住：分片是「逻辑表 → 物理库 / 物理表」的唯一翻译点。绑定结果必须有可用的缺省值
（`default` + 空表名），否则未接入分片的实现返回半成品时会把它当成真实物理表去拼 SQL；
端口标识与契约版本是装配解析的键，改了等于装配拿不到实现。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import Request

from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION, NULL_PLUGIN_NAME
from bms_core.sharding.base import ShardBinding, ShardingRouter, get_sharding_router
from bms_core.sharding.null import NullShardingRouter
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2738)


class TestBinding(UnitCase):
    """分片绑定结果。"""

    async def test_defaults(self) -> None:
        """缺省落 `default` 库、物理表名为空。"""
        binding = ShardBinding()

        assert binding.db_key == "default"
        assert binding.physical_table == ""

    async def test_carries_resolved_pair(self) -> None:
        """解析结果同时给出库键与物理表名。"""
        binding = ShardBinding(db_key="tenant_t1", physical_table="biz_order_202611")

        assert (binding.db_key, binding.physical_table) == ("tenant_t1", "biz_order_202611")

    async def test_is_frozen_value_object(self) -> None:
        """绑定结果冻结不可写（值对象）。"""
        binding = ShardBinding()

        with pytest.raises(FrozenInstanceError):
            binding.db_key = "changed"  # pyright: ignore[reportAttributeAccessIssue]


class TestPort(UnitCase):
    """端口：标识与抽象面。"""

    async def test_identity(self) -> None:
        """端口标识与插件默认名（装配按 `[sharding].provider` 解析）。"""
        assert ShardingRouter.key == "sharding"
        assert ShardingRouter.plugin_key == "sharding"
        assert ShardingRouter.plugin_name == NULL_PLUGIN_NAME
        assert ShardingRouter.contract_version == DEFAULT_CONTRACT_VERSION

    async def test_abstract_surface(self) -> None:
        """端口面只有 `resolve` 一个方法。"""
        assert ShardingRouter.__abstractmethods__ == frozenset({"resolve"})

    async def test_dependency_reads_app_state(self) -> None:
        """依赖读取取应用装配的 `app.state.sharding_router`，公共依赖导出同源。"""
        from bms_core.api.deps import get_sharding_router as exported_getter

        router = NullShardingRouter()
        request = cast(
            "Request",
            SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(sharding_router=router))),
        )

        assert get_sharding_router(request) is router
        assert exported_getter is get_sharding_router
