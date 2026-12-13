"""受控初始化通道（Kiwi 3540）：临时库的开 / 用 / 删与隔离性。

为什么单独立用例：通道是「结构类用例唯一允许动库结构」的入口，它自己不跑通就等于结构类
用例全部停在挂账。这里验证三件事——两个临时库相互隔离、临时库上能建表读写、退出后库被删掉。
"""

from __future__ import annotations

import pytest
from sqlalchemy import Column, Integer, MetaData, Table, text

from bms_core.db.admin import database_exists, resolve_target
from bms_core.testing.case import UnitCase
from bms_core.testing.shared_db import create_tables
from bms_core.testing.transaction import write_session
from tests_support.init_channel import temporary_databases
from tests_support.shared_access import shared_engine

pytestmark = pytest.mark.kiwi_id(3540)

PROBE_TABLE = "t_init_channel_probe"
"""临时库内的探针表名（只在一次性库里建，退出即随库消失）。"""


def _metadata() -> MetaData:
    """构造带一张探针表的元数据。"""
    metadata = MetaData()
    Table(PROBE_TABLE, metadata, Column("id", Integer, primary_key=True))
    return metadata


class TestTemporaryDatabases(UnitCase):
    """临时库的开 / 用 / 删。"""

    async def test_two_isolated_databases_can_be_used_and_dropped(self) -> None:
        """两个临时库互不相通（各自建表可见），退出后两个库都被删掉。"""
        async with temporary_databases("probe", count=2) as urls:
            assert len(urls) == 2
            assert len(set(urls)) == 2
            for url in urls:
                await create_tables(url, _metadata())
                engine = shared_engine(url)
                try:
                    async with write_session(engine) as session:
                        count = await session.execute(text(f"select count(*) from {PROBE_TABLE}"))
                        assert count.scalar_one() == 0
                finally:
                    await engine.dispose()

        for url in urls:
            assert await database_exists(resolve_target(url)) is False

    async def test_created_database_is_not_one_of_shared_databases(self) -> None:
        """临时库名带固定前缀与随机段，绝不落在三个常驻测试库上。"""
        async with temporary_databases("naming") as urls:
            database = resolve_target(urls[0]).name
            assert database.startswith("bms_tmp_")
            assert database not in {"bms_test_pg", "bms_test_pg_t1", "bms_test_pg_archive"}

    async def test_rejects_non_positive_count(self) -> None:
        """个数非正：直接拒开（避免「要两个库却只给一个」的静默错误）。"""
        with pytest.raises(ValueError, match="临时库个数必须为正"):
            async with temporary_databases("bad", count=0):
                pytest.fail("count=0 不应进入用例体")
