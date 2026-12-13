"""租户注册种子通用实现（幂等）：建 `sys_tenant` 表并写入给定租户注册行。

**边界**：本模块只提供通用租户注册行写入与库键解析，不再持有任何演示租户常量
（16-6：`demo` / `acme` 等演示资产迁入 `bms_core.tenant.seed.demo`）；
演示资产的声明与入口见 `deploy/registry/demo.toml` 与 `demo.py`。

- URL 解析：`--url` 参数 > `BMS_MIGRATION_URL` 环境变量 > 按库键 `platform_tenant` 解析
  （`sys_tenant` 归属租户服务，06_03 / 06_01；`url_template` 为空时回落 `database.platform.url`）；
- 幂等：租户按 `code` + 未软删除判存，对照行按 `tenant_id` + 未软删除判存跳过；
- `db_key` 列**已废弃不再写入**（06_01）：租户库键一律由 `tenant_{service}_{db_basis}` 派生；
- 对照表 `sys_tenant_database` 随种子写入（`db_basis = 当前 code`；10_04），保证解析链库键稳定。
"""

import os
from dataclasses import dataclass
from typing import cast

from sqlalchemy import Table, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.core.objects import BaseValueObject
from bms_core.db.engine import EngineFactory
from bms_core.db.keys import build_platform_db_key
from bms_core.db.sync import DbSession
from bms_core.db.tenant_source import TENANT_SERVICE_KEY

__all__ = [
    "TenantSeed",
    "resolve_url",
    "seed_tenants",
    "seed_tenants_entry",
    "seed_tenants_from",
    "upsert_tenant",
]


@dataclass(frozen=True)
class TenantSeed(BaseValueObject):
    """租户注册行（编码 / 显示名 / 域名 / 状态）。"""

    code: str
    name: str
    domain: str
    status: str = "active"


def resolve_url(url: str = "", *, service: str = TENANT_SERVICE_KEY) -> str:
    """解析目标**平台服务库** URL（参数 > 环境变量 > 按库键 `platform_{service}` 解析）。

    Args:
        url: 命令行传入的 URL（空串表示未指定）。
        service: 目标服务标识（缺省租户服务：`sys_tenant` 归属方）。

    Returns:
        str: 平台服务库连接串。
    """
    if url:
        return url
    env_url = os.environ.get("BMS_MIGRATION_URL", "")
    if env_url:
        return env_url
    settings = get_settings()
    # 运维通道：允许跨服务库键（种子脚本按归属服务写库，不以运行服务为限）
    return EngineFactory(settings, allow_cross_service=True).resolved_url(build_platform_db_key(service))


async def upsert_tenant(session: DbSession, seed: TenantSeed) -> None:
    """在给定会话内幂等写入一条租户注册行与库名对照行（不提交）。

    Args:
        session: 已绑定连接的会话（异步会话或同步门面）。
        seed: 租户注册行。
    """
    from bms_core.models.tenant.tenant import SysTenant
    from bms_core.models.tenant.tenant_database import SysTenantDatabase

    statement = select(SysTenant).where(SysTenant.code == seed.code, SysTenant.deleted_at.is_(None))
    row = (await session.execute(statement)).scalar_one_or_none()
    if row is None:
        row = SysTenant(code=seed.code, name=seed.name, domain=seed.domain, status=seed.status)
        session.add(row)
        await session.flush()
    basis = select(SysTenantDatabase).where(SysTenantDatabase.mid == row.id, SysTenantDatabase.deleted_at.is_(None))
    if (await session.execute(basis)).scalar_one_or_none() is None:
        session.add(SysTenantDatabase(mid=row.id, db_basis=row.code))


async def seed_tenants_from(session: DbSession, seeds: ConcurrentStableList[TenantSeed]) -> None:
    """在给定会话内幂等写入一组租户注册行（不提交）。

    Args:
        session: 已绑定连接的会话。
        seeds: 租户注册行集合。
    """
    for seed in seeds:
        await upsert_tenant(session, seed)


async def seed_tenants_entry(session: DbSession, args: ConcurrentStableDict[str, object]) -> None:
    """兼容入口：在给定会话内幂等播种演示租户注册行（16-6 起演示资产集中在 `demo.py`）。

    **为什么保留本名称**：共享测试库准备集按「种子租户入口」调用它（测试拓扑自造数据）；
    产品编排不再登记 `seed-tenant`，演示租户由 `demo.toml` 的 `demo-tenant` 显式装载。

    Args:
        session: 已绑定连接的会话。
        args: 分支参数（本入口不消费）。
    """
    del args
    from bms_core.tenant.seed.demo import DEMO_TENANT_SEEDS

    await seed_tenants_from(session, DEMO_TENANT_SEEDS)


async def seed_tenants(url: str, seeds: ConcurrentStableList[TenantSeed]) -> int:
    """建表并写入一组租户注册行（幂等；供演示租户直跑命令）。

    Args:
        url: 平台库连接串。
        seeds: 租户注册行集合。

    Returns:
        int: 新增行数（重复执行为 0）。
    """
    from bms_core.models.tenant.tenant import SysTenant
    from bms_core.models.tenant.tenant_database import SysTenantDatabase

    engine = create_async_engine(url)
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    created = 0
    try:
        async with engine.begin() as connection:
            await connection.run_sync(cast("Table", SysTenant.__table__).create, checkfirst=True)
            await connection.run_sync(cast("Table", SysTenantDatabase.__table__).create, checkfirst=True)
        async with factory() as session:
            for seed in seeds:
                statement = select(SysTenant).where(SysTenant.code == seed.code, SysTenant.deleted_at.is_(None))
                row = (await session.execute(statement)).scalar_one_or_none()
                if row is None:
                    row = SysTenant(
                        code=seed.code,
                        name=seed.name,
                        domain=seed.domain,
                        status=seed.status,
                    )
                    session.add(row)
                    await session.flush()
                    created += 1
                basis = select(SysTenantDatabase).where(
                    SysTenantDatabase.mid == row.id, SysTenantDatabase.deleted_at.is_(None)
                )
                if (await session.execute(basis)).scalar_one_or_none() is None:
                    session.add(SysTenantDatabase(mid=row.id, db_basis=row.code))
                    created += 1
            await session.commit()
    finally:
        await engine.dispose()
    return created
