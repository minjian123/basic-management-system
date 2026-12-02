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

import re
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.session import DbSession
from bms_core.models.platform.capability_grant import (
    GRANT_SOURCE_MANUAL,
    GRANT_STATUS_ENABLED,
    SysCapabilityGrant,
)
from bms_core.models.platform.catalog import SysModule
from bms_core.models.platform.declaration import SysCollaboration, SysScopeResourceType
from bms_core.models.platform.release_manifest import (
    RELEASE_STATUS_RELEASED,
    SysReleaseManifest,
    SysReleaseManifestDomain,
)
from bms_core.models.platform.tenant_topology import SysTenantTopology
from bms_core.resource_scope.base import (
    DEFAULT_RESOURCE_KEY_MAX_LENGTH,
    REMOVAL_POLICY_ARCHIVE,
    RESOURCE_KEY_PATTERN_DEFAULT,
)

__all__ = [
    "declaration_manifest_text",
    "drop_capability_grant",
    "drop_declaration_collaboration",
    "drop_declaration_module",
    "drop_release_manifest",
    "drop_scope_resource_type",
    "drop_tenant_topology",
    "plain_code",
    "seed_capability_grant",
    "seed_release_manifest",
    "seed_scope_resource_type",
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
