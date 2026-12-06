"""三库真库用例的真库断言集（三库方言档共用）。

口径：
- **不自建库、不自建引擎**：三库由 CI 的 `ops.test_db` 建空库、由**初始化阶段**建表播种，
  本模块只经 `tests_support.shared_access.shared_dialect_session`（按方言开会话）读写；
- **断言只看初始化产物**（种子租户 / 表归属登记 / 服务目录 / 归档数据行表），再用一次
  「分页排序」与一次「回滚不留痕」证明方言侧读写语义一致；
- 三档（MySQL / PostgreSQL / 达梦）跑**同一套断言**：差异归方言实现，不在这里分支。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select

from bms_core.config.models import SysConfig
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.models.ownership import SysTableOwnership
from bms_core.models.platform.archive import SysArchiveRecord
from bms_core.models.platform.catalog import SysModule
from bms_core.models.tenant.tenant import SysTenant
from tests_support.shared_access import (
    shared_archive_url,
    shared_dialect_session,
    shared_platform_url,
    shared_tenant_url,
)

__all__ = [
    "SEED_CODE_AND_ID",
    "assert_archive_table_ready",
    "assert_catalog_seeded",
    "assert_ordered_pagination",
    "assert_seed_tenants",
    "assert_table_ownership_seeded",
    "assert_write_rollback_leaves_no_row",
]

SEED_CODE_AND_ID = (("demo", 1001), ("acme", 2002))
"""初始化阶段播下的固定种子租户（编码 → 固定主键）。"""


async def _platform_count(model: Any) -> int:
    """在共享平台库上数某表行数（经按方言会话）。

    Args:
        model: ORM 模型（取其 `__table__`）。

    Returns:
        int: 行数。
    """
    async with shared_dialect_session(shared_platform_url()) as session:
        statement = select(func.count()).select_from(model)
        return int((await session.execute(statement)).scalar() or 0)


async def assert_seed_tenants() -> None:
    """种子租户已落真库，且主键对齐到测试租户源口径（1001 / 2002）。"""
    async with shared_dialect_session(shared_platform_url()) as session:
        for code, tenant_id in SEED_CODE_AND_ID:
            statement = select(SysTenant.id).where(SysTenant.code == code)
            assert (await session.execute(statement)).scalar() == tenant_id


async def assert_table_ownership_seeded() -> None:
    """表归属登记（启动期接库对账的输入）已在真库播种。"""
    assert await _platform_count(SysTableOwnership) > 0


async def assert_catalog_seeded() -> None:
    """服务目录已在真库播种（平台库准备集 `seed_catalog=True`）。"""
    assert await _platform_count(SysModule) > 0


async def assert_ordered_pagination() -> None:
    """按表名升序分页：首页行数与排序在方言侧一致（`LIMIT/OFFSET` 语法差异由方言承担）。"""
    async with shared_dialect_session(shared_platform_url()) as session:
        statement = select(SysTableOwnership.table_name).order_by(SysTableOwnership.table_name.asc()).limit(5).offset(0)
        names = ConcurrentStableList((await session.execute(statement)).scalars())
    assert 0 < len(names) <= 5
    assert list(names) == sorted(names)


async def assert_archive_table_ready() -> None:
    """归档库独立存在且建出了归档数据行表（三库拓扑的第三库；空库即 0 行）。"""
    async with shared_dialect_session(shared_archive_url()) as session:
        statement = select(func.count()).select_from(SysArchiveRecord)
        assert int((await session.execute(statement)).scalar() or 0) == 0


async def assert_write_rollback_leaves_no_row() -> None:
    """租户库写入后回滚：方言侧事务语义与异步会话一致（库里不留痕）。"""
    async with shared_dialect_session(shared_tenant_url()) as session:
        session.add(SysConfig(config_key="test.real_db.rollback_probe", value="1", remark="真库回滚探针"))
        await session.flush()
        await session.rollback()
    async with shared_dialect_session(shared_tenant_url()) as session:
        statement = (
            select(func.count()).select_from(SysConfig).where(SysConfig.config_key == "test.real_db.rollback_probe")
        )
        assert int((await session.execute(statement)).scalar() or 0) == 0
