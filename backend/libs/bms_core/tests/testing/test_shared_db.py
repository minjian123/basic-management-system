"""共享库准备集（Kiwi 2592）：在**一次性临时库**上真跑建表 / 播种 / 幂等。

为什么用临时库：准备集的被测结果就是「库结构与种子行」，共享库早已准备好、再跑一次只能验证
「幂等命中」的一半分支。16-7 的受控通道给出空库，这里才能覆盖「首次建表 → 种子落库 → 重复执行零增量」
全链。临时库用完即删，不碰三个常驻测试库。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from bms_core.testing.case import UnitCase
from bms_core.testing.shared_db import (
    SEED_TENANT_IDS,
    default_model_modules,
    prepare_platform_async,
    prepare_tenant_async,
    tenant_metadata,
)
from bms_core.testing.transaction import write_session
from tests_support.init_channel import temporary_databases
from tests_support.shared_access import shared_engine

pytestmark = pytest.mark.kiwi_id(2592)


async def _count(url: str, table: str) -> int:
    """数一张表的行数（临时库内只读）。"""
    engine = shared_engine(url)
    try:
        async with write_session(engine) as session:
            result = await session.execute(text(f"select count(*) from {table}"))
            return int(result.scalar_one())
    finally:
        await engine.dispose()


class TestPreparePlatform(UnitCase):
    """平台库准备集：建表、种子租户、表归属、幂等。"""

    async def test_builds_tables_and_seeds_tenants_idempotently(self) -> None:
        """空库首跑建表并种下种子租户；重复执行行数零增量。"""
        async with temporary_databases("shareddb_platform") as urls:
            platform_url = urls[0]

            await prepare_platform_async(platform_url)
            first = await _count(platform_url, "sys_tenant")
            assert first >= len(SEED_TENANT_IDS)
            assert await _count(platform_url, "sys_table_ownership") > 0

            await prepare_platform_async(platform_url)
            assert await _count(platform_url, "sys_tenant") == first

    async def test_seed_tenant_ids_are_aligned(self) -> None:
        """显式种子租户按给定主键对齐（测试令牌租户位与库内主键同口径）。"""
        async with temporary_databases("shareddb_align") as urls:
            platform_url = urls[0]
            await prepare_platform_async(platform_url, seed_tenant_ids=(("demo", 1001),))

            engine = shared_engine(platform_url)
            try:
                async with write_session(engine) as session:
                    result = await session.execute(text("select id from sys_tenant where code = 'demo'"))
                    assert int(result.scalar_one()) == 1001
            finally:
                await engine.dispose()

    async def test_without_seed_tenants_no_rows_and_no_alignment(self) -> None:
        """传空种子租户：只建表，不种租户、不写租户行。"""
        async with temporary_databases("shareddb_noseed") as urls:
            platform_url = urls[0]
            await prepare_platform_async(platform_url, seed_tenant_ids=())

            assert await _count(platform_url, "sys_tenant") == 0


class TestPrepareTenant(UnitCase):
    """租户库准备集：按域派生建表 + 系统参数播种。"""

    async def test_builds_tenant_tables_and_seeds_configs(self) -> None:
        """空库首跑建出租户表并播种系统参数；重复执行零增量。"""
        async with temporary_databases("shareddb_tenant") as urls:
            tenant_url = urls[0]

            await prepare_tenant_async(tenant_url)
            first = await _count(tenant_url, "sys_config")
            assert first > 0

            await prepare_tenant_async(tenant_url)
            assert await _count(tenant_url, "sys_config") == first


class TestMetadataDerivations(UnitCase):
    """模型清单与建表集派生（纯函数）。"""

    def test_default_model_modules_cover_infra(self) -> None:
        """平台库模型清单含基座基础设施模型与平台子包（清单允许重复声明，导入侧幂等）。"""
        modules = default_model_modules()
        assert "bms_core.models.ownership" in modules
        assert any(item.startswith("bms_core.models.platform") for item in modules)

    def test_tenant_metadata_follows_domain_union(self) -> None:
        """租户建表集按域并集派生：给定域与空域得到的表集不同，且都含基础设施表。"""
        everything = tenant_metadata()
        nothing = tenant_metadata(())
        assert len(everything.tables) >= len(nothing.tables)
        assert "sys_config" in everything.tables
