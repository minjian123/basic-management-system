"""共享测试库准备集（薄壳）：转发基座通用实现 `bms_core.testing.shared_db`。

口径与参数见 `bms_core.testing.shared_db`（2026-11-04 下沉：实现只依赖 `bms_core` 自身，
平台仓与产品仓共用一份，各仓只在此声明「额外模型模块 / 种子口径」）。

本仓（平台）额外声明：种服务目录与产品档案（`seed_catalog=True`）——服务目录种子取
「平台常量 + 已装载产品清单」合并视图，产品清单由种子内部按本仓清单重新装载，避免沿用
前序用例注册 / 复位后的进程态而让准备内容随执行顺序漂移。

2026-11-16：基座准备集补播种「表归属登记」（启动期接库对账的输入，缺失即拒启）；本薄壳
源码摘要即库版本戳，故在此同步 bump，确保旧共享库重建。

2026-11-17：08_03 帮助内容五表进入 platform 服务租户链（`bms_core.models.platform.help`），
再次 bump 版本戳，确保共享测试库补建 `sys_help_*` 表。

2026-11-18：12_01 新增 `sys_help_feedback` 模型（同模块），再次 bump 版本戳，确保共享测试库补建反馈表。

2026-12-03：第 77 批新增「初始化期注册本仓自持声明」——本仓内建服务清单（`platform.toml` +
`notification.toml`）在准备集里一次性落库，版本戳再 bump，旧共享库需显式重建。
"""

from __future__ import annotations

import asyncio

from sqlalchemy.ext.asyncio import AsyncSession

from bms_core.testing import shared_db as base_shared_db
from bms_core.testing.shared_db import (
    SEED_TENANT_IDS,
    align_seed_tenant_ids,
    default_model_modules,
    tenant_metadata,
)
from tests_support.auth import TEST_SUBJECT

__all__ = [
    "SEED_TENANT_IDS",
    "align_seed_tenant_ids",
    "default_model_modules",
    "prepare_archive",
    "prepare_archive_async",
    "prepare_platform",
    "prepare_platform_async",
    "prepare_tenant",
    "prepare_tenant_async",
    "prepare_tenant_writable",
    "prepare_tenant_writable_async",
    "tenant_metadata",
]


def prepare_platform(url: str) -> None:
    """准备平台库：建表 → 种子租户 → 主键对齐 → 服务目录与产品档案（幂等）。

    额外内容：
    - 测试专用表（`widget` / 自建字段探针表 `biz_ext_probe`），生产不建；
    - **结构变更声明**（`tests_support.form_design_changes`）：初始化阶段生成补列脚本并执行，
      执行语句与生成脚本逐条比对、执行后回读校验（不一致直接失败）；
    - **服务自持模型**：跨服务事务账本三表（`txn_global` / `txn_global_branch` /
      `txn_global_recovery`）归属登记写的是平台库，但模型在服务侧
      （`bms_txn.domains.txn.models.ledger`，不在 `bms_core` 的默认模型集里），故显式补入，
      否则平台库永远建不出这三张表。

    Args:
        url: 共享平台库连接串。
    """
    base_shared_db.prepare_platform(
        url,
        seed_catalog=True,
        model_modules=("bms_txn.domains.txn.models.ledger",),
    )
    from tests_support.widget_model import ensure_widget_table

    ensure_widget_table(url)
    _ensure_ext_probe_table(url)
    _ensure_audit_shards(url)
    _register_local_declarations(url)


def _register_local_declarations(url: str) -> None:
    """初始化期把本仓自持声明一次性注册进平台库（单进程执行，幂等）。

    为什么必须在初始化通道：声明注册的写入口是「平台库唯一写入方」，而跑用例时每个 xdist worker
    都会启动一次应用（`bootstrap_platform_declarations`）。本仓内建服务清单（`notification.toml`）
    若留给启动钩子做首次落库，多个 worker 会同时判「库内没有」并各插一行——声明表唯一约束都含
    `deleted_at`，PostgreSQL 下 NULL 互不相等，数据库拦不住（第 76 批已实测同类重复行）。
    准备集由 `.init.lock` 选主、单进程执行，天然只有一个写入方；worker 启动时对账为空、只投影。

    Args:
        url: 共享平台库连接串。
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from bms_core.db.sqlite import create_async_engine
    from bms_platform.domains.platform_registry.services.declaration_bootstrap import (
        local_declaration_payloads,
    )
    from bms_platform.domains.platform_registry.services.declaration_registry import (
        DeclarationRegistryService,
    )

    async def _run() -> None:
        engine = create_async_engine(url)
        try:
            factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                service = DeclarationRegistryService(session)
                for payload in local_declaration_payloads("platform"):
                    await service.register(payload)
                await session.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


def _ensure_ext_probe_table(url: str) -> None:
    """建自建字段补列用例的探针表（只存在于测试库；生产不建）。

    Args:
        url: 共享平台库连接串。
    """
    from sqlalchemy import create_engine, text

    engine = create_engine(url.replace("+aiosqlite", ""))
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE IF NOT EXISTS biz_ext_probe (id INTEGER PRIMARY KEY)"))
    finally:
        engine.dispose()


def _ensure_audit_shards(url: str) -> None:
    """初始化期预建审计分片物理表与台账行（当月 + 次月，三类日志；幂等）。

    为什么要预建：分片表原本只在产品写入时由 `LogShardRepository.ensure_shard` 动态建
    （`CREATE TABLE`）——那是**运行期结构变更**，而用例侧不得在共享平台库上执行任何 DDL
    （《测试规范》§4「结构变更只归初始化通道」）。把「每月该有哪些分片」提前到初始化通道
    （与生产启动钩子 `bootstrap_audit_shards` 同源），用例与端点就只做 DML。

    Args:
        url: 共享平台库连接串。
    """
    from datetime import UTC, datetime

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from bms_core.audit.shards import LOGIC_TABLES, build_shard_table, month_key, month_shift, shard_table_name
    from bms_core.models.platform.log import SHARD_STATUS_ACTIVE, SysAuditShard

    current = month_key(datetime.now(UTC).replace(tzinfo=None))
    months = (current, month_shift(current, 1))
    engine = create_engine(url.replace("+aiosqlite", ""))
    try:
        with engine.begin() as connection:
            for log_type in LOGIC_TABLES:
                for month in months:
                    table = build_shard_table(log_type, shard_table_name(log_type, month))
                    table.create(connection, checkfirst=True)
        with Session(engine) as session, session.begin():
            existing = {
                (row.log_type, row.shard_month)
                for row in session.scalars(select(SysAuditShard).where(SysAuditShard.deleted_at.is_(None)))
            }
            for log_type in LOGIC_TABLES:
                for month in months:
                    if (log_type, month) in existing:
                        continue
                    session.add(
                        SysAuditShard(
                            log_type=log_type,
                            shard_month=month,
                            physical_table=shard_table_name(log_type, month),
                            status=SHARD_STATUS_ACTIVE,
                        )
                    )
    finally:
        engine.dispose()


async def prepare_platform_async(url: str) -> None:
    """平台库准备集的异步入口（供异步夹具调用，避免在事件循环里 `asyncio.run`）。

    Args:
        url: 共享平台库连接串。
    """
    await base_shared_db.prepare_platform_async(url, seed_catalog=True)


def prepare_archive(url: str) -> None:
    """准备归档库：只建归档数据行表（`sys_archive_record`）。

    归档库 `bms_archive` 是独立库（不服务化），平台库的准备集不能替它建表；这里按**单表**
    建，避免把平台库的表也建进归档库。

    Args:
        url: 共享归档库连接串。
    """
    asyncio.run(prepare_archive_async(url))


async def prepare_archive_async(url: str) -> None:
    """归档库准备集的异步实现（见 `prepare_archive`）。

    Args:
        url: 共享归档库连接串。
    """
    from sqlalchemy import MetaData

    from bms_core.models.platform.archive import SysArchiveRecord
    from bms_core.testing.shared_db import create_tables

    metadata = MetaData()
    # `to_metadata` 在 SQLAlchemy 类型桩里未声明（运行期可用）：只取归档数据行表，
    # 避免把平台库的表也建进归档库。
    SysArchiveRecord.__table__.to_metadata(metadata)  # pyright: ignore[reportAttributeAccessIssue,reportUnknownMemberType]
    await create_tables(url, metadata)


def prepare_tenant(url: str) -> None:
    """准备租户库：租户侧建表集（各业务域并集 + 基础设施表）→ 系统参数种子 → 语言包种子。

    额外内容：
    - 测试专用探针表 `biz_ext_probe`（生产不建）；
    - **结构变更声明**（`tests_support.form_design_changes`）：初始化阶段生成补列脚本并执行，
      执行语句与生成脚本逐条比对、执行后回读校验（不一致直接失败），并把实际脚本落盘；
    - **语言包种子只在这里播一次**：语言清单与语言包属平台默认数据，与系统参数同等地位。
      各 i18n 用例原先在各自夹具里 `seed_i18n_in_session`（一次上百行 upsert），多个文件跨
      worker 并发写同一批行，0.1s 的 SQLite 忙等撑不住——实测 CI 全量 `database is locked`
      把某条用例的 setup 打成 error。并入准备期后，用例只读种子、只写自己命名空间的行。

    Args:
        url: 共享租户库连接串。
    """
    base_shared_db.prepare_tenant(url)
    _ensure_ext_probe_table(url)
    _seed_i18n(url)
    _seed_test_subject(url)
    import asyncio

    from tests_support.form_design_changes import apply_changes

    asyncio.run(apply_changes(url))


def _seed_test_subject(url: str) -> None:
    """准备期播种**测试登录态主体**（`sys_user` 主键 1001），幂等。

    为什么必须在准备期：权限判定按「用户 → 角色 → 类型」取数，用户行不存在时直接退回逐码校验
    （`30001 缺少权限`），与是否已授系统管理员无关。此前全仓没有任何地方建这个用户——主流水线
    （`-n 6`）里靠「同 worker 里恰好先跑过建用户的用例」蒙对，服务子流水线（单服务串行、全新库）
    就成片报 `30001`：实测 9 条（`test_role_api` / `test_tasks_api` / `test_user_extensions`）。
    主体属「业务里已有的数据」，与 `sys_tenant` / `sys_config` 同级，理应由准备集下发。

    Args:
        url: 租户库连接串。
    """
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from bms_core.db.sqlite import create_async_engine
    from bms_core.models.platform.user import SysUser

    async def _run() -> None:
        engine = create_async_engine(url)
        try:
            factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                existing = (
                    await session.execute(select(SysUser.id).where(SysUser.id == int(TEST_SUBJECT)))
                ).scalar_one_or_none()
                if existing is None:
                    session.add(
                        SysUser(
                            id=int(TEST_SUBJECT),
                            username=TEST_SUBJECT,
                            name="测试主体",
                            password_hash="x",
                            status="enabled",
                        )
                    )
                    await session.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


def _seed_i18n(url: str) -> None:
    """准备期播种语言清单与语言包（单进程执行，幂等）。

    Args:
        url: 租户库连接串。
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from bms_core.db.sqlite import create_async_engine
    from bms_core.i18n.seed import seed_i18n_in_session

    async def _run() -> None:
        engine = create_async_engine(url)
        try:
            factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                await seed_i18n_in_session(session)
                await session.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


async def prepare_tenant_async(url: str) -> None:
    """租户库准备集的异步入口（供异步夹具调用）。

    Args:
        url: 共享租户库连接串。
    """
    await base_shared_db.prepare_tenant_async(url)


def prepare_tenant_writable(url: str) -> None:
    """准备**破坏性操作用例专用**租户库（每轮一份；建表集与主测试租户库同源）。

    为什么要单独一份：按租户批量撤销会话这类操作会撤销本租户库全部在线会话，
    在主测试租户库上会波及其他用例。生产上一个租户一个库，这里按同一生产拓扑派生
    第二个租户库，只归破坏性用例使用。

    Args:
        url: 专用租户库连接串。
    """
    base_shared_db.prepare_tenant(url)


async def prepare_tenant_writable_async(url: str) -> None:
    """专用租户库准备集的异步入口（供异步夹具调用）。

    Args:
        url: 专用租户库连接串。
    """
    await base_shared_db.prepare_tenant_async(url)
