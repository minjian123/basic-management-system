"""平台注册与目录域造数助手（只造数、不建表、不自建会话）。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库**：本域九张表（发布清单主从、作用域资源类型、能力授权、租户拓扑、声明表族）
  全部由初始化通道建好，本模块只造用例自己的行；
- **只写自己的行**：发布清单按命名空间派生部署单元、作用域资源类型按命名空间派生类型键、
  租户拓扑按命名空间派生自造租户（**绝不写 `tenant_id=0` 默认拓扑**）、能力授权按
  「能力 × 消费方」组合池分配（能力名由产品清单自持，不可自造）；
- **只回主键**：造数函数返回整型主键而不是 ORM 对象——写入即提交会让对象过期，收尾再读属性
  会在异步上下文外触发 IO（`MissingGreenlet`）；
- **写入即提交**：端点另开会话读取，未提交的行它看不到。
"""

from __future__ import annotations

import itertools
import os
import re
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select

from bms_core.boundary.domains import DomainEntry
from bms_core.collaboration.grant import register_capability_grant_source, reset_capability_grants
from bms_core.collaboration.usage import CapabilityUsage
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.objects import BaseValueObject
from bms_core.datasource.registry import DataSourceRecord
from bms_core.db.session import DbSession
from bms_core.models.platform.capability_grant import (
    GRANT_SOURCE_MANUAL,
    GRANT_STATUS_ENABLED,
    SysCapabilityGrant,
)
from bms_core.models.platform.catalog import SysModule, SysProduct
from bms_core.models.platform.declaration import (
    SysCollaboration,
    SysCollaborationUsage,
    SysDataSource,
    SysDomain,
    SysErrcode,
    SysProductForm,
    SysProductFormField,
    SysProductRoute,
    SysScopeResourceType,
    SysSeed,
)
from bms_core.models.platform.release_manifest import (
    RELEASE_STATUS_RELEASED,
    SysReleaseManifest,
    SysReleaseManifestDomain,
)
from bms_core.models.platform.tenant_topology import SysTenantTopology
from bms_core.registry.declarations import DeclarationPayload
from bms_core.registry.projection import project_registry
from bms_core.resource_scope.base import (
    DEFAULT_RESOURCE_KEY_MAX_LENGTH,
    REMOVAL_POLICY_ARCHIVE,
    RESOURCE_KEY_PATTERN_DEFAULT,
    ScopeResourceTypeRecord,
)
from bms_core.services.module_registry import (
    COLLABORATION_CATALOG,
    CollaborationRecord,
    ErrorCodeRecord,
    ModuleRecord,
    ProductFormFieldRecord,
    ProductFormRecord,
    ProductRecord,
    ProductRouteRecord,
    SeedRecord,
    collaboration_catalog_view,
    register_collaboration_records,
    reset_collaboration_records,
)
from bms_core.tenant.seed.contract import ExpectedRow
from bms_platform.domains.platform_registry.repositories.declaration_repository import DeclarationRepository

__all__ = [
    "DeclarationKeys",
    "declaration_keys",
    "declaration_manifest_text",
    "declaration_payload",
    "drop_business",
    "drop_capability_grant",
    "drop_capability_grant_pair",
    "drop_declaration_collaboration",
    "drop_declaration_module",
    "drop_declaration_rows",
    "drop_release_manifest",
    "drop_scope_resource_type",
    "drop_tenant_topology",
    "expected_rows",
    "extra_declaration",
    "grant_view_keys",
    "plain_code",
    "preserved_grant_views",
    "preserved_topology_state",
    "reproject_registry",
    "seed_business",
    "seed_capability_grant",
    "seed_probe_collaboration",
    "seed_release_manifest",
    "seed_scope_resource_type",
    "seed_tenant_topology",
    "set_expected_rows",
    "utc_now",
]

_PLAIN_RE = re.compile(r"[^a-z0-9]")
"""纯字母数字清洗（`module_key` / `table_prefix` / `event_domain` 白名单形态）。"""


def utc_now() -> datetime:
    """当前 UTC 时间（naive，与库列一致）。

    Returns:
        datetime: 去掉时区的时间。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def plain_code(prefix: str, suffix: str) -> str:
    """按命名空间派生「纯字母数字」业务键（服务行白名单形态）。

    为什么不用 `slug()`：`module_key` / `table_prefix` / `event_domain` 的正则是
    `^[a-z][a-z0-9]*$` / `^[a-z][a-z0-9]*_$`，含下划线与连字符的形态一律非法；
    命名空间前缀 `w{worker}{8hex}` 本身已是合法小写字母数字，拼接后再清洗即可保证全局唯一。

    Args:
        prefix: 命名空间前缀（`ns.prefix`）。
        suffix: 业务后缀（小写字母 / 数字）。

    Returns:
        str: `{prefix}{suffix}` 的纯字母数字形态（首字符为字母）。
    """
    raw = _PLAIN_RE.sub("", f"{prefix}{suffix}".lower())
    if not raw or not raw[0].isalpha():
        return f"p{raw}"
    return raw


async def seed_release_manifest(
    session: DbSession,
    *,
    unit_key: str,
    tenant_scope: int,
    version: int = 1,
    topology_version: int = 1,
    status: str = RELEASE_STATUS_RELEASED,
    note: str | None = None,
    domains: Iterable[tuple[str, str, str, str | None]] = (),
) -> int:
    """造一次发布（主表一行 + 逐域明细），写入即提交。

    Args:
        session: 平台库会话（由用例传入）。
        unit_key: 部署单元标识（用例按命名空间派生）。
        tenant_scope: 作用范围（0 = 全局；用例一律用非 0 的自造租户）。
        version: 批次号。
        topology_version: 绑定的拓扑版本。
        status: 状态（released / rolled_back / failed）。
        note: 说明。
        domains: 明细序列 `(domain_key, service_version, contract_version, schema_revision)`。

    Returns:
        int: 主表主键。
    """
    manifest = SysReleaseManifest(
        unit_key=unit_key,
        tenant_scope=tenant_scope,
        manifest_version=version,
        topology_version=topology_version,
        status=status,
        released_at=utc_now(),
        released_by=None,
        rolled_back_from=None,
        note=note,
    )
    session.add(manifest)
    await session.flush()
    manifest_id = int(manifest.id)
    for domain_key, service_version, contract_version, schema_revision in domains:
        session.add(
            SysReleaseManifestDomain(
                mid=manifest_id,
                domain_key=domain_key,
                schema_revision=schema_revision,
                service_version=service_version,
                contract_version=contract_version,
                status=status,
                note=note,
            )
        )
    await session.commit()
    return manifest_id


async def drop_release_manifest(session: DbSession, manifest_id: int) -> None:
    """硬删自造发布（明细 + 主表），收尾用。

    Args:
        session: 平台库会话。
        manifest_id: 造数返回的主表主键。
    """
    session.expire_all()
    details = (
        await session.execute(select(SysReleaseManifestDomain).where(SysReleaseManifestDomain.mid == manifest_id))
    ).scalars()
    for row in details.all():
        await session.delete(row)
    fresh = await session.get(SysReleaseManifest, manifest_id)
    if fresh is not None:
        await session.delete(fresh)
    await session.commit()


async def seed_scope_resource_type(
    session: DbSession,
    *,
    resource_type_key: str,
    name: str = "探针资源类型",
    product_key: str = "",
    status: str = "enabled",
    admin_status: str = "enabled",
    retention_days: int = 0,
    removal_policy: str = REMOVAL_POLICY_ARCHIVE,
) -> int:
    """造一条作用域资源类型（声明行，运营态可改），写入即提交。

    Args:
        session: 平台库会话。
        resource_type_key: 类型标识（`{module_key}.{kind}`，用例按命名空间派生 module_key）。
        name: 显示名。
        product_key: 声明方产品键（自造为空串）。
        status: 声明态（enabled / disabled / retired）。
        admin_status: 运营态（enabled / disabled）。
        retention_days: 保留期（天）。
        removal_policy: 到期处置（archive / purge）。

    Returns:
        int: 记录主键。
    """
    row = SysScopeResourceType(
        resource_type_key=resource_type_key,
        name=name,
        name_pattern=RESOURCE_KEY_PATTERN_DEFAULT,
        max_length=DEFAULT_RESOURCE_KEY_MAX_LENGTH,
        retention_days=retention_days,
        removal_policy=removal_policy,
        product_key=product_key,
        status=status,
        admin_status=admin_status,
        declaration_version=1,
        content_hash="0" * 64,
    )
    session.add(row)
    await session.flush()
    row_id = int(row.id)
    await session.commit()
    return row_id


async def drop_scope_resource_type(session: DbSession, row_id: int) -> None:
    """硬删自造作用域资源类型行，收尾用。

    Args:
        session: 平台库会话。
        row_id: 造数返回的主键。
    """
    session.expire_all()
    fresh = await session.get(SysScopeResourceType, row_id)
    if fresh is not None:
        await session.delete(fresh)
    await session.commit()


async def drop_tenant_topology(session: DbSession, tenant_id: int) -> None:
    """硬删自造租户的全部拓扑行（含软删行），收尾用。

    Args:
        session: 平台库会话。
        tenant_id: 自造租户主键（**不得传 0**）。
    """
    rows = (await session.execute(select(SysTenantTopology).where(SysTenantTopology.mid == tenant_id))).scalars()
    for row in rows.all():
        await session.delete(row)
    await session.commit()


async def seed_capability_grant(
    session: DbSession,
    *,
    capability_name: str,
    consumer_key: str,
    source: str = GRANT_SOURCE_MANUAL,
    status: str = GRANT_STATUS_ENABLED,
    note: str | None = None,
) -> int:
    """造一条能力授权（组合由用例按池领取），写入即提交。

    组合池位独占：造数前先清掉该「能力 × 消费方」的历史残行——唯一约束含 `deleted_at`，
    PostgreSQL 下 NULL 互不相等（多行可并存），残行会让端点内 `scalar_one_or_none` 撞多行。

    Args:
        session: 平台库会话。
        capability_name: 能力名（须为产品清单已登记的能力）。
        consumer_key: 消费方键（须为已登记服务键或产品键）。
        source: 来源（declared / manual）。
        status: 状态（enabled / disabled）。
        note: 说明。

    Returns:
        int: 记录主键。
    """
    stale = (
        await session.execute(
            select(SysCapabilityGrant).where(
                SysCapabilityGrant.capability_name == capability_name,
                SysCapabilityGrant.consumer_key == consumer_key,
            )
        )
    ).scalars()
    for row in stale.all():
        await session.delete(row)
    await session.commit()
    row = SysCapabilityGrant(
        capability_name=capability_name,
        consumer_key=consumer_key,
        source=source,
        status=status,
        expire_at=None,
        granted_by=None,
        granted_at=utc_now(),
        revoked_at=None,
        note=note,
    )
    session.add(row)
    await session.flush()
    row_id = int(row.id)
    await session.commit()
    return row_id


async def drop_capability_grant(session: DbSession, row_id: int) -> None:
    """硬删自造能力授权行，收尾用。

    Args:
        session: 平台库会话。
        row_id: 造数返回的主键。
    """
    session.expire_all()
    fresh = await session.get(SysCapabilityGrant, row_id)
    if fresh is not None:
        await session.delete(fresh)
    await session.commit()


def declaration_manifest_text(
    *,
    product_key: str,
    module_key: str,
    service_key: str,
    name: str,
    capability: str | None = None,
) -> str:
    """生成「最小合法产品清单」文本（服务行 + 可选能力行，不含业务域 / 种子）。

    为什么不带 `[[domains]]`：注册通道会为「新业务域」补齐默认拓扑（写 `tenant_id=0` 的
    全局唯一行），本批口径是**绝不写默认拓扑**，故清单只声明自造产品的一行服务；
    能力行的提供方业务域取已登记的 `notification`（只声明能力、不新造域）。

    Args:
        product_key: 产品键（用例按命名空间派生）。
        module_key: 模块键（纯字母数字形态）。
        service_key: 服务键。
        name: 服务显示名。
        capability: 可选能力名（给出时追加 `[[collaborations]]` 段，用于退役语义）。

    Returns:
        str: TOML 文本。
    """
    lines: ConcurrentStableList[str] = ConcurrentStableList(
        (
            f'product_key = "{product_key}"',
            "",
            "[[services]]",
            f'module_key = "{module_key}"',
            f'service_key = "{service_key}"',
            f'name = "{name}"',
            f'table_prefix = "{module_key}_"',
            f'event_domain = "{module_key}"',
            "build_batch = 0",
            "tenant_base = false",
            'service_group = "product"',
            "",
        )
    )
    if capability is not None:
        lines.update(
            (
                "[[collaborations]]",
                f'name = "{capability}"',
                'domain = "notification"',
                'kind = "read"',
                'path = "/probe"',
                'frontend_prefix = "/probe"',
                'contract_version = "1.0.0"',
                'status = "enabled"',
                "",
            )
        )
    return "\n".join(lines)


async def drop_declaration_module(session: DbSession, *, module_key: str) -> None:
    """硬删自造服务行，收尾用（调用方随后须重建注册投影）。

    Args:
        session: 平台库会话。
        module_key: 造数时登记的服务模块键。
    """
    rows = (await session.execute(select(SysModule).where(SysModule.module_key == module_key))).scalars()
    for row in rows.all():
        await session.delete(row)
    await session.commit()


async def drop_declaration_collaboration(session: DbSession, *, name: str) -> None:
    """硬删自造能力声明行，收尾用（调用方随后须重建注册投影）。

    Args:
        session: 平台库会话。
        name: 造数时声明的能力名。
    """
    rows = (await session.execute(select(SysCollaboration).where(SysCollaboration.name == name))).scalars()
    for row in rows.all():
        await session.delete(row)
    await session.commit()


async def seed_tenant_topology(
    session: DbSession,
    *,
    tenant_id: int,
    rows: Iterable[tuple[str, str]],
    version: int = 1,
) -> int:
    """造某租户一个版本的拓扑行（域 → 部署单元），写入即提交。

    为什么不走 `TenantTopologyService.replace`：本函数是**其他模块用例**的造数入口，用生产服务
    会把被测实现（整批替换 / 软删 / 原子插入）一起带进来；发布清单与导出类用例只需要「库里已有
    一个版本」，故直写 ORM 行。拓扑服务自身的替换语义由 `test_tenant_topology` 覆盖。

    Args:
        session: 平台库会话。
        tenant_id: 租户主键（**不得传 0**：默认拓扑是全局单行，只能由初始化通道自举）。
        rows: `(domain_key, unit_key)` 序列。
        version: 拓扑版本号。

    Returns:
        int: 写入行数。
    """
    written = 0
    for domain_key, unit_key in rows:
        session.add(
            SysTenantTopology(
                mid=tenant_id,
                domain_key=domain_key,
                unit_key=unit_key,
                topology_version=version,
                status="enabled",
                note=None,
            )
        )
        written += 1
    await session.commit()
    return written


async def drop_capability_grant_pair(session: DbSession, *, capability: str, consumer: str) -> None:
    """按「能力 × 消费方」硬删自造授权行（含声明同步写出的行），收尾用。

    Args:
        session: 平台库会话。
        capability: 能力名。
        consumer: 消费方键。
    """
    rows = (
        await session.execute(
            select(SysCapabilityGrant).where(
                SysCapabilityGrant.capability_name == capability,
                SysCapabilityGrant.consumer_key == consumer,
            )
        )
    ).scalars()
    for row in rows.all():
        await session.delete(row)
    await session.commit()


async def seed_business(
    session: DbSession,
    *,
    code: str,
    name: str = "探针业务",
    status: str = "enabled",
) -> int:
    """在平台库造一个业务码（种子冲突预检的期望行对象），写入即提交。

    Args:
        session: 平台库会话。
        code: 业务码（白名单形态，用例按命名空间派生）。
        name: 名称（冲突用例会故意与表内值不一致）。
        status: 状态。

    Returns:
        int: 主键。
    """
    from bms_core.models.platform.permission_meta import SysBusiness

    row = SysBusiness(form_key=code, code=code, name=name, status=status)
    session.add(row)
    await session.flush()
    row_id = int(row.id)
    await session.commit()
    return row_id


async def drop_business(session: DbSession, *, code: str) -> None:
    """硬删自造业务码，收尾用。

    Args:
        session: 平台库会话。
        code: 业务码。
    """
    from bms_core.models.platform.permission_meta import SysBusiness

    session.expire_all()
    rows = (await session.execute(select(SysBusiness).where(SysBusiness.code == code))).scalars()
    for row in rows.all():
        await session.delete(row)
    await session.commit()


def seed_probe_collaboration(keys: DeclarationKeys) -> CollaborationRecord:
    """构造一条「自造产品能力」的登记记录（供声明差异 / 授权同步用例临时追加到能力目录）。

    Args:
        keys: 自造标识集合。

    Returns:
        CollaborationRecord: 能力记录（提供方业务域取已登记的 `notification`）。
    """
    return CollaborationRecord(
        name=keys.capability,
        domain="notification",
        kind="read",
        contract_version="0.1.0",
        path="/probe",
        product_key=keys.product_key,
        default_consumers=ConcurrentStableFrozenList((keys.service_key,)),
        status="enabled",
    )


@contextmanager
def extra_declaration(record: CollaborationRecord) -> Generator[None]:
    """把一条能力记录临时追加进能力目录，用例结束按原样恢复（不整表清空）。

    为什么不直接 `isolated_collaboration_catalogs()`：那会把目录清成基线，而「声明同步」会按
    「声明全集」撤销其余声明行的授权——清空目录等于把平台真实声明一起撤销。本助手只追加、
    只回滚自己那一条，不改变其余声明。

    Args:
        record: 待追加的能力记录。

    Yields:
        None: 用例运行期。
    """
    builtin = ConcurrentStableFrozenList(item.name for item in COLLABORATION_CATALOG)
    saved = ConcurrentStableList(item for item in collaboration_catalog_view() if item.name not in builtin)
    register_collaboration_records((record,))
    try:
        yield
    finally:
        reset_collaboration_records()
        if saved:
            register_collaboration_records(saved)


@contextmanager
def preserved_topology_state() -> Generator[None]:
    """保存-恢复进程内拓扑状态（快照 / 当前版本 / 实例上下文）。

    带审计的整批替换会「写入即登记快照」，用例改完不恢复，后继用例会看到多出来的租户快照。

    Yields:
        None: 用例运行期。
    """
    from bms_core.collaboration.topology import restore_topology_state, topology_state

    state = topology_state()
    try:
        yield
    finally:
        restore_topology_state(state)


@contextmanager
def preserved_grant_views() -> Generator[None]:
    """保存-恢复授权视图来源与快照（进程级全局；用例改写后复位）。

    授权视图是**进程级可变全局**：声明同步会按维度失效快照、启动钩子会登记来源。用例改完不恢复，
    同 worker 的后继用例会看到被改过的来源与快照（表现为「首访拿到别人维度的授权」）。
    口径与 `tests_support/collaboration.py` 一致：留存而非清空，恢复时按插入序写回。

    Yields:
        None: 用例运行期。
    """
    from bms_core.collaboration import grant as grant_module

    source = grant_module._SOURCE_HOLDER.get(grant_module._SOURCE_KEY)  # pyright: ignore[reportPrivateUsage]
    snapshots = ConcurrentStableList(grant_module._SNAPSHOTS.to_list())  # pyright: ignore[reportPrivateUsage]
    try:
        yield
    finally:
        reset_capability_grants()
        if source is not None:
            register_capability_grant_source(source)
        for key, snapshot in snapshots:
            grant_module._SNAPSHOTS.set(key, snapshot)  # pyright: ignore[reportPrivateUsage]


def grant_view_keys() -> ConcurrentStableList[tuple[str, object]]:
    """取当前授权视图快照键（用例断言「某维度已被预热 / 失效」用）。

    Returns:
        ConcurrentStableList[tuple[str, object]]: （视图键, 快照）序列。
    """
    from bms_core.collaboration import grant as grant_module

    return ConcurrentStableList(grant_module._SNAPSHOTS.to_list())  # pyright: ignore[reportPrivateUsage]


@dataclass(frozen=True)
class DeclarationKeys(BaseValueObject):
    """自造产品声明的十类业务键（全部按用例命名空间派生，跨用例不撞）。"""

    product_key: str
    """产品键。"""

    module_key: str
    """服务 / 模块键（纯字母数字形态）。"""

    service_key: str
    """服务键（与本产品同键）。"""

    route_domain: str
    """产品路由域段。"""

    data_source_key: str
    """数据源键。"""

    capability: str
    """能力名。"""

    seed_name: str
    """种子名。"""

    form_code: str
    """表单业务码（第十一类声明）。"""

    usage_name: str
    """使用声明名（等于能力名）。"""

    domain_key: str
    """业务域标识。"""

    resource_type_key: str
    """作用域资源类型标识（`{module_key}.{kind}`）。"""

    errcode: int
    """错误码（6 位 = 2 位段 + 4 位序号）。"""

    errcode_segment: str
    """错误码段位（2 位数字；用例侧固定 `99`，服务行**不声明**段位）。"""


_ERRCODE_BASE = 990000
"""用例侧错误码基数（段位 `99` + 4 位序号）。"""

_ERRCODE_SLOTS_PER_WORKER = 1000
"""每个并行 worker 的错误码序号区间（6 worker × 1000 = 6000，互不重叠）。"""

_ERRCODE_ALLOCATED: ConcurrentStableDict[str, int] = ConcurrentStableDict()
"""命名空间前缀 → 已分配错误码（同一前缀重复取键必须拿到同一码）。"""

_ERRCODE_NEXT = itertools.count()
"""进程内自增序号（跨 worker 由区间隔离）。"""


def _worker_slot_base() -> int:
    """取本 worker 的错误码区间起点。

    Returns:
        int: 4 位序号的区间起点（非 xdist 环境为 0）。
    """
    raw = os.environ.get("PYTEST_XDIST_WORKER", "")
    index = int(raw[2:]) if raw.startswith("gw") and raw[2:].isdigit() else 0
    return (index * _ERRCODE_SLOTS_PER_WORKER) % 10000


def _errcode_for(prefix: str) -> int:
    """按命名空间前缀取一个**本次运行内唯一**的错误码。

    为什么不用命名空间哈希取 4 位：并行档多个自造产品可能落到同一序号，一方已提交的行会让另一方
    被判「跨产品撞码」（实测 8 文件同批 3 跑 2 红）。按 worker 分段 + 进程内自增可保证互不重叠。

    Args:
        prefix: 命名空间前缀（`ns.prefix`）。

    Returns:
        int: 6 位错误码（`99` 段 + 4 位序号）。
    """
    existing = _ERRCODE_ALLOCATED.get(prefix)
    if existing is not None:
        return existing
    serial = next(_ERRCODE_NEXT)
    code = _ERRCODE_BASE + (_worker_slot_base() + serial) % 10000
    _ERRCODE_ALLOCATED.set(prefix, code)
    return code


def declaration_keys(prefix: str) -> DeclarationKeys:
    """按命名空间前缀派生一套自造产品标识。

    Args:
        prefix: 命名空间前缀（`ns.prefix`）。

    Returns:
        DeclarationKeys: 十类业务键（含互相引用的派生值）。
    """
    product_key = plain_code(prefix, "prod")
    module_key = plain_code(prefix, "svc")
    # 段位固定 `99`、服务行**不声明** `errcode_segment`：段位是「跨产品唯一」字段（实测平台与产品已占
    # 01~05、10~15），而并行档有多个自造产品同时注册，用哈希抢段位会撞掉。
    #
    # 错误码序号**按 worker 分段 + 进程内自增**分配（2026-12-12 修正）：原先由命名空间 sha1 取 4 位，
    # 并行档多个自造产品落到同一序号时，一方已提交的行会让另一方被判「跨产品撞码」（实测 8 文件同批
    # 3 跑 2 红，失败用例在声明 API / 仓储之间漂移）。分段区间见 `_ERRCODE_SLOTS_PER_WORKER`。
    segment = "99"
    return DeclarationKeys(
        product_key=product_key,
        module_key=module_key,
        service_key=module_key,
        route_domain=module_key,
        data_source_key=plain_code(prefix, "ds"),
        capability=plain_code(prefix, "cap"),
        # 产品种子名须以「{产品键}-」开头（`02_07` 定稿；与清单写法一致，否则注册期即拒）
        seed_name=f"{product_key}-seed",
        form_code=plain_code(prefix, "form"),
        usage_name=plain_code(prefix, "cap"),
        domain_key=plain_code(prefix, "dom"),
        resource_type_key=f"{module_key}.probe",
        errcode=_errcode_for(prefix),
        errcode_segment=segment,
    )


def declaration_payload(keys: DeclarationKeys, *, omit: str | None = None) -> DeclarationPayload:
    """构造「十类各一条」的最小合法产品声明。

    用途：
    - 注册服务用例驱动 `plan` / `register`（新增、未变、覆盖、退役四态）；
    - 落库用例驱动 `DeclarationRepository.apply`（十张表各写一行）。

    Args:
        keys: 自造标识集合。
        omit: 要省略的声明类别（`seeds` 等；用于驱动「未声明即退役」）。

    Returns:
        DeclarationPayload: 注册载荷。
    """

    def kept(kind: str, record: object) -> bool:
        """该类别是否保留（`omit` 命中的类别返回空）。"""
        return omit != kind and record is not None

    products = ConcurrentStableFrozenList(
        item
        for item in (
            ProductRecord(
                product_key=keys.product_key, name="探针产品", frontend_package_source=None, status="enabled"
            ),
        )
        if kept("products", item)
    )
    services = ConcurrentStableFrozenList(
        item
        for item in (
            ModuleRecord(
                module_key=keys.module_key,
                name="探针服务",
                table_prefix=f"{keys.module_key}_",
                event_domain=keys.module_key,
                # 服务行不声明段位：`errcode_segment` 是跨产品唯一字段，并行档多个自造产品会互撞。
                errcode_segment=None,
                service_key=keys.service_key,
                business_code=None,
                service_group="product",
                build_batch=0,
                service_version="0.1.0",
                contract_version="0.1.0",
                product_key=keys.product_key,
                status="enabled",
                tenant_base=False,
            ),
        )
        if kept("services", item)
    )
    routes = ConcurrentStableFrozenList(
        item
        for item in (
            ProductRouteRecord(
                product_key=keys.product_key,
                domain=keys.route_domain,
                service_key=keys.service_key,
                description="探针路由",
            ),
        )
        if kept("product_routes", item)
    )
    data_sources = ConcurrentStableFrozenList(
        item
        for item in (
            DataSourceRecord(
                data_source_key=keys.data_source_key,
                name="探针数据源",
                data_source="platform",
                kind="dict",
                origin="product",
                product_key=keys.product_key,
                path="/probe",
                allowlist=ConcurrentStableFrozenList(("code",)),
                cascade=False,
                strategies=ConcurrentStableFrozenList(("select",)),
                status="enabled",
            ),
        )
        if kept("data_sources", item)
    )
    collaborations = ConcurrentStableFrozenList(
        item for item in (seed_probe_collaboration(keys),) if kept("collaborations", item)
    )
    seeds = ConcurrentStableFrozenList(
        item
        for item in (
            SeedRecord(
                name=keys.seed_name,
                module="tests_support.platform_registry",
                entry="expected_rows",
                service=keys.service_key,
                # 归属单元必须等于执行服务（`02_07` 定稿）：产品种子写本单元库，不写平台库
                db_key=f"platform_{keys.service_key}",
                # `op` 与清单写法一致（清单省略时落库按 `name` 补），否则对账会把「同一条声明」
                # 判成内容变化（读回值 name ≠ 声明值空串），幂等性测试永远不收敛。
                op=keys.seed_name,
                tables=ConcurrentStableFrozenDict({"sys_business": "code"}),
                after=ConcurrentStableFrozenList(),
                description="探针种子",
                status="enabled",
                source=keys.product_key,
            ),
        )
        if kept("seeds", item)
    )
    product_forms = ConcurrentStableFrozenList(
        item
        for item in (
            ProductFormRecord(
                product_key=keys.product_key,
                code=keys.form_code,
                name="探针表单",
                form_key="business",
                component=None,
                status="enabled",
                fields=ConcurrentStableFrozenList(
                    (ProductFormFieldRecord(field_key="probe_count", name="探针列", type="number", sort=1),)
                ),
            ),
        )
        if kept("product_forms", item)
    )
    errcodes = ConcurrentStableFrozenList(
        item
        for item in (
            ErrorCodeRecord(
                code=keys.errcode,
                domain=keys.domain_key,
                http_status=200,
                message_key=f"{keys.product_key}.error.probe",
                severity="error",
                description="探针错误码",
                product_key=keys.product_key,
                segment=keys.errcode_segment,
                status="enabled",
                maps_from=ConcurrentStableFrozenList(),
            ),
        )
        if kept("errcodes", item)
    )
    usages = ConcurrentStableFrozenList(
        item for item in (CapabilityUsage(name=keys.usage_name, degrade="none", reason=""),) if kept("usages", item)
    )
    domains = ConcurrentStableFrozenList(
        item
        for item in (
            DomainEntry(
                domain_key=keys.domain_key,
                service_key=keys.service_key,
                status="enabled",
                paths=ConcurrentStableFrozenList(),
                public_api=ConcurrentStableFrozenList(),
            ),
        )
        if kept("domains", item)
    )
    resource_types = ConcurrentStableFrozenList(
        item
        for item in (
            ScopeResourceTypeRecord(
                resource_type_key=keys.resource_type_key,
                name="探针资源类型",
                name_pattern=RESOURCE_KEY_PATTERN_DEFAULT,
                max_length=DEFAULT_RESOURCE_KEY_MAX_LENGTH,
                retention_days=0,
                removal_policy=REMOVAL_POLICY_ARCHIVE,
                product_key=keys.product_key,
                status="enabled",
                admin_status="enabled",
                declaration_version=1,
            ),
        )
        if kept("resource_types", item)
    )
    return DeclarationPayload(
        product_key=keys.product_key,
        service_key=keys.service_key,
        contract_version="0.1.0",
        products=products,
        services=services,
        product_routes=routes,
        data_sources=data_sources,
        collaborations=collaborations,
        seeds=seeds,
        errcodes=errcodes,
        usages=usages,
        domains=domains,
        resource_types=resource_types,
        product_forms=product_forms,
    )


async def drop_declaration_rows(session: DbSession, keys: DeclarationKeys) -> None:
    """硬删自造产品名下的十类声明行（含已退役行），收尾用；调用方随后须重建投影。

    Args:
        session: 平台库会话。
        keys: 造数时使用的标识集合。
    """
    session.expire_all()
    for model, column, value in (
        (SysProductFormField, SysProductFormField.form_code, keys.form_code),
        (SysProductForm, SysProductForm.code, keys.form_code),
        (SysSeed, SysSeed.name, keys.seed_name),
        (SysCollaborationUsage, SysCollaborationUsage.capability_name, keys.usage_name),
        (SysCollaboration, SysCollaboration.name, keys.capability),
        (SysErrcode, SysErrcode.code, keys.errcode),
        (SysDataSource, SysDataSource.data_source_key, keys.data_source_key),
        (SysProductRoute, SysProductRoute.domain, keys.route_domain),
        (SysScopeResourceType, SysScopeResourceType.resource_type_key, keys.resource_type_key),
        (SysDomain, SysDomain.domain_key, keys.domain_key),
        (SysModule, SysModule.module_key, keys.module_key),
        (SysProduct, SysProduct.product_key, keys.product_key),
    ):
        rows = (await session.execute(select(model).where(column == value))).scalars()
        for row in rows.all():
            await session.delete(row)
    await session.commit()


async def reproject_registry(session: DbSession) -> None:
    """按库内真值重建进程内注册视图（硬删自造行之后调用）。

    Args:
        session: 平台库会话。
    """
    project_registry(await DeclarationRepository(session).load_snapshot())


_EXPECTED_ROWS: ConcurrentStableList[ExpectedRow] = ConcurrentStableList()
"""种子冲突预检用的期望行（由用例经 `set_expected_rows` 注入，收尾清空）。"""


def set_expected_rows(rows: Iterable[ExpectedRow]) -> None:
    """设置本模块作为「种子实现」暴露的期望行（供冲突预检用例构造不一致）。

    Args:
        rows: 期望行序列（空序列即清空）。
    """
    _EXPECTED_ROWS.clear()
    _EXPECTED_ROWS.update(rows)


def expected_rows() -> ConcurrentStableList[ExpectedRow]:
    """种子实现契约要求的期望行出口（`SeedRecord.module` 指向本模块时被调用）。

    Returns:
        ConcurrentStableList[ExpectedRow]: 当前设置的期望行副本。
    """
    return ConcurrentStableList(_EXPECTED_ROWS)
