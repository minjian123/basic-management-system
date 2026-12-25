"""按月路由器与配置校验（Kiwi 3642）：行为矩阵、失败关闭与 [sharding] 默认 / 空串拒启。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import cast

import pytest
from pydantic import ValidationError

from bms_core.audit.shards import LOGIC_TABLES
from bms_core.core.config import ShardingSettings
from bms_core.core.exceptions import ParamError
from bms_core.db.keys import PLATFORM_DB_KEY
from bms_core.sharding.base import ShardBinding
from bms_core.sharding.monthly import MonthlyShardingRouter
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3642)


class TestMonthlyRouter(UnitCase):
    """按月解析矩阵：启用表、未登记表、缺键 / 非法 / planned 失败。"""

    async def test_resolve_enabled_tables(self) -> None:
        """四类审计日志按月份键 / 时间解析到 逻辑表_yyyyMM，库键为平台库。"""
        router = MonthlyShardingRouter()
        for logical in LOGIC_TABLES.values():
            binding = router.resolve(logical, shard_key="202612")
            assert binding == ShardBinding(db_key=PLATFORM_DB_KEY, physical_table=f"{logical}_202612")
            time_binding = router.resolve(logical, shard_key=datetime(2026, 11, 15, 12, 0))
            assert time_binding.physical_table == f"{logical}_202611"
            aware = router.resolve(
                logical,
                shard_key=datetime(2026, 12, 1, 0, 30, tzinfo=timezone(timedelta(hours=8))),
            )
            assert aware.physical_table == f"{logical}_202611"

    async def test_unregistered_table_passthrough(self) -> None:
        """未登记逻辑表原样返回 default + 逻辑表（不路由、不要求分片键）。"""
        router = MonthlyShardingRouter()
        assert router.resolve("biz_order") == ShardBinding(db_key="default", physical_table="biz_order")
        assert router.resolve("biz_order", shard_key="202611") == ShardBinding(
            db_key="default", physical_table="biz_order"
        )
        assert router.resolve("biz_order", shard_key=datetime(2026, 11, 15)) == ShardBinding(
            db_key="default", physical_table="biz_order"
        )

    async def test_enabled_rejections(self) -> None:
        """启用表缺键 / 非法类型 / 非法月份一律 ParamError（失败关闭）。"""
        router = MonthlyShardingRouter()
        with pytest.raises(ParamError, match="缺少分片键"):
            router.resolve("sys_operation_log")
        with pytest.raises(ParamError, match="分片键类型非法"):
            router.resolve("sys_operation_log", shard_key=cast("str", 202611))
        for bad in ("20261", "2026-11", "202613", "abcdef"):
            with pytest.raises(ParamError, match="月份键非法"):
                router.resolve("sys_operation_log", shard_key=bad)

    async def test_planned_table_rejected(self) -> None:
        """预留未启用 ai_chat_log（planned）拒绝解析，不建表 / 不生成 SQL。"""
        router = MonthlyShardingRouter()
        with pytest.raises(ParamError, match="分片表未启用"):
            router.resolve("ai_chat_log", shard_key="202611")
        with pytest.raises(ParamError, match="分片表未启用"):
            router.resolve("ai_chat_log")


class TestShardingSettings(UnitCase):
    """[sharding] 配置：默认 monthly、去空白、空串 / 纯空白拒启。"""

    async def test_default_and_normalize(self) -> None:
        """未配置默认 monthly；配置值去首尾空白。"""
        assert ShardingSettings().provider == "monthly"
        assert ShardingSettings(provider=" monthly ").provider == "monthly"
        assert ShardingSettings(provider="null").provider == "null"

    async def test_blank_rejected(self) -> None:
        """空串 / 纯空白校验失败（不静默降级 null）。"""
        for blank in ("", "   "):
            with pytest.raises(ValidationError, match=r"sharding\.provider 不得为空"):
                ShardingSettings(provider=blank)
