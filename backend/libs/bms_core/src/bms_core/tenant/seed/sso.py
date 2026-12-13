"""SSO 播种通用实现（幂等）：IdP 行、OIDC 客户端与可选用户映射。

**边界**（16-6）：本模块只保留通用播种函数，不持有演示 IdP / 演示客户端的标识与配置；
演示值（`keycloak` / `bms-backend` / `bms-demo-client` 等）集中在
`bms_core.tenant.seed.demo`，由 `deploy/registry/demo.toml` 在演示环境显式装载。

用法（演示 / 开发直跑，经 `ops` 同名薄壳）：
- `python -m ops.seed_sso`：演示 IdP 行（启用态，密钥只存引用）；
- `python -m ops.seed_sso --map-user-id 1 --map-external-id <Keycloak 用户 UUID> --tenant-id <租户雪花 ID>`。

生产不自种子：无凭据、无演示行；租户开通只写一个 `disabled` 占位（不暴露登录入口）。
"""

import argparse
import asyncio
import json
import os
from typing import cast

from sqlalchemy import Table, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.core.serialization import normalize_collections
from bms_core.db.engine import EngineFactory
from bms_core.db.keys import build_platform_db_key
from bms_core.db.sync import DbSession
from bms_core.models.identity.client import SysClient
from bms_core.models.identity.identity_provider import SysIdentityProvider
from bms_core.models.identity.user_identity import SysUserIdentity
from bms_core.security.pbkdf2 import PBKDF2_ITERATIONS, Pbkdf2PasswordHasher

__all__ = [
    "build_parser",
    "main",
    "placeholder_idp_config",
    "seed_client",
    "seed_identity_provider",
    "seed_user_mapping",
    "upsert_identity_provider",
    "upsert_oidc_client",
]


def placeholder_idp_config() -> ConcurrentStableDict[str, object]:
    """取租户开通用的中性 IdP 占位配置（不含演示客户端标识与凭据）。

    Returns:
        ConcurrentStableDict[str, object]: OIDC 行配置（issuer 取 `KEYCLOAK_PUBLIC_URL`，客户端留空）。
    """
    issuer_base = os.environ.get("KEYCLOAK_PUBLIC_URL", "").rstrip("/")
    return ConcurrentStableDict(
        {
            "issuer": f"{issuer_base}/realms/bms" if issuer_base else "",
            "client_id": "",
            "client_secret_ref": "",
            "scopes": ConcurrentStableList(["openid", "profile", "email"]),
        }
    )


async def upsert_identity_provider(
    session: DbSession,
    *,
    idp_key: str,
    name: str,
    idp_type: str,
    config: ConcurrentStableDict[str, object],
    status: str,
    sort: int = 10,
) -> tuple[int, int]:
    """在给定会话内按 `idp_key` 幂等写入 IdP 行（不提交）。

    Args:
        session: 已绑定连接的会话。
        idp_key: 租户内稳定标识（DB 列 `code`）。
        name: 显示名。
        idp_type: 协议类型（如 `oidc`）。
        config: 协议配置（密钥类只存引用）。
        status: 行状态（`enabled` / `disabled`）。
        sort: 登录页排序。

    Returns:
        tuple[int, int]: (新增行数, 更新行数)；重复执行为 (0, 0)。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "name": name,
            "type": idp_type,
            "config": json.dumps(normalize_collections(config), ensure_ascii=False),
            "status": status,
            "sort": sort,
        }
    )
    statement = select(SysIdentityProvider).where(
        SysIdentityProvider.idp_key == idp_key, SysIdentityProvider.deleted_at.is_(None)
    )
    existing = (await session.execute(statement)).scalar_one_or_none()
    if existing is None:
        session.add(
            SysIdentityProvider(
                name=name,
                idp_key=idp_key,
                type=idp_type,
                icon="",
                config=str(payload["config"]),
                status=status,
                sort=sort,
            )
        )
        return 1, 0
    changed = 0
    for field_name, value in payload.items():
        if getattr(existing, field_name) != value:
            setattr(existing, field_name, value)
            changed = 1
    return 0, changed


async def seed_identity_provider(
    url: str,
    *,
    status: str = "disabled",
    idp_key: str = "keycloak",
    name: str = "Keycloak",
    idp_type: str = "oidc",
    config: ConcurrentStableDict[str, object] | None = None,
    sort: int = 10,
) -> tuple[int, int]:
    """建表并按 `idp_key` 幂等写入 IdP 行（供开通占位与运维直跑）。

    Args:
        url: identity 租户库连接串。
        status: 行状态（缺省 `disabled` 开通占位；演示直跑传 `enabled`）。
        idp_key: 租户内稳定标识。
        name: 显示名。
        idp_type: 协议类型。
        config: 协议配置；None 取中性占位（不含演示客户端标识）。
        sort: 登录页排序。

    Returns:
        tuple[int, int]: (新增行数, 更新行数)；重复执行为 (0, 0)。
    """
    engine = create_async_engine(url)
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(cast("Table", SysIdentityProvider.__table__).create, checkfirst=True)
        async with factory() as session:
            outcome = await upsert_identity_provider(
                session,
                idp_key=idp_key,
                name=name,
                idp_type=idp_type,
                config=placeholder_idp_config() if config is None else config,
                status=status,
                sort=sort,
            )
            await session.commit()
    finally:
        await engine.dispose()
    return outcome


async def upsert_oidc_client(
    session: DbSession,
    *,
    client_id: str,
    name: str,
    redirect_uris: ConcurrentStableList[str],
    scopes: ConcurrentStableList[str],
    secret: str,
) -> tuple[int, int]:
    """在给定会话内按 `client_id` 幂等写入 OIDC 客户端（密钥只落哈希；不提交）。

    Args:
        session: 已绑定连接的会话。
        client_id: 客户端标识。
        name: 应用名称。
        redirect_uris: 回调地址白名单。
        scopes: scope 集合。
        secret: 客户端密钥明文（落库只存哈希）。

    Returns:
        tuple[int, int]: (新增行数, 更新行数)；重复执行为 (0, 0)。
    """
    hasher = Pbkdf2PasswordHasher(iterations=PBKDF2_ITERATIONS)
    statement = select(SysClient).where(SysClient.client_id == client_id, SysClient.deleted_at.is_(None))
    existing = (await session.execute(statement)).scalar_one_or_none()
    payload = {
        "name": name,
        "redirect_uris": json.dumps(list(redirect_uris), ensure_ascii=False),
        "grant_types": json.dumps(["authorization_code"], ensure_ascii=False),
        "scopes": json.dumps(list(scopes), ensure_ascii=False),
        "ip_whitelist": "[]",
        "status": "enabled",
    }
    if existing is None:
        session.add(SysClient(client_id=client_id, client_secret_hash=hasher.hash(secret), **payload))
        return 1, 0
    changed = 0
    for field, value in payload.items():
        if getattr(existing, field) != value:
            setattr(existing, field, value)
            changed = 1
    if not hasher.verify(secret, existing.client_secret_hash or ""):
        existing.client_secret_hash = hasher.hash(secret)
        changed = 1
    return 0, changed


async def seed_client(
    url: str,
    *,
    client_id: str,
    name: str,
    redirect_uris: ConcurrentStableList[str],
    scopes: ConcurrentStableList[str],
    secret: str,
) -> tuple[int, int]:
    """建表并按 `client_id` 幂等写入 OIDC 客户端（供运维直跑）。

    Args:
        url: identity 租户库连接串。
        client_id: 客户端标识。
        name: 应用名称。
        redirect_uris: 回调地址白名单。
        scopes: scope 集合。
        secret: 客户端密钥明文（落库只存哈希）。

    Returns:
        tuple[int, int]: (新增行数, 更新行数)；重复执行为 (0, 0)。
    """
    engine = create_async_engine(url)
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(cast("Table", SysClient.__table__).create, checkfirst=True)
        async with factory() as session:
            outcome = await upsert_oidc_client(
                session,
                client_id=client_id,
                name=name,
                redirect_uris=redirect_uris,
                scopes=scopes,
                secret=secret,
            )
            await session.commit()
    finally:
        await engine.dispose()
    return outcome


async def seed_user_mapping(
    url: str,
    *,
    tenant_id: str,
    tenant_code: str,
    user_id: int,
    external_id: str,
    idp_key: str = "keycloak",
) -> tuple[int, int]:
    """建表并按 `(idp_key, external_id)` 幂等写入用户映射（`user_id` 变化则更新）。

    Args:
        url: identity 平台库连接串。
        tenant_id: 映射归属租户 ID（雪花 ID 十进制串，写 `sys_user_identity.tenant_id`）。
        tenant_code: 映射归属租户码（拼 `idp_key` 前缀）。
        user_id: BMS 用户 ID。
        external_id: 外部 IdP 用户标识。
        idp_key: IdP 标识（缺省 `keycloak`；演示调用方显式传演示标识）。

    Returns:
        tuple[int, int]: (新增行数, 更新行数)；重复执行为 (0, 0)。
    """
    qualified = f"{tenant_code}:{idp_key}"
    engine = create_async_engine(url)
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    created = 0
    updated = 0
    try:
        async with engine.begin() as connection:
            await connection.run_sync(cast("Table", SysUserIdentity.__table__).create, checkfirst=True)
        async with factory() as session:
            statement = select(SysUserIdentity).where(
                SysUserIdentity.idp_key == qualified,
                SysUserIdentity.external_id == external_id,
                SysUserIdentity.deleted_at.is_(None),
            )
            existing = (await session.execute(statement)).scalar_one_or_none()
            if existing is None:
                session.add(
                    SysUserIdentity(idp_key=qualified, external_id=external_id, tenant_id=tenant_id, user_id=user_id)
                )
                created = 1
            elif existing.user_id != user_id:
                existing.user_id = user_id
                updated = 1
            await session.commit()
    finally:
        await engine.dispose()
    return created, updated


def build_parser() -> argparse.ArgumentParser:
    """构建演示 SSO 直跑命令解析器（`ops.seed_sso`）。

    Returns:
        argparse.ArgumentParser: 解析器。
    """
    parser = argparse.ArgumentParser(description="SSO 演示种子（sys_identity_provider + 可选 sys_user_identity，幂等）")
    parser.add_argument("--url", default="", help="identity 租户库连接串（缺省读 BMS_MIGRATION_URL / 配置）")
    parser.add_argument(
        "--platform-url", default="", help="identity 平台库连接串（缺省读 BMS_PLATFORM_MIGRATION_URL / 配置）"
    )
    parser.add_argument("--tenant", default="demo", help="映射归属租户码（用于 idp_key 前缀，缺省 demo）")
    parser.add_argument(
        "--tenant-id",
        default="",
        help="映射归属租户 ID（雪花 ID 十进制串，写 sys_user_identity.tenant_id；--map-user-id 时必填）",
    )
    parser.add_argument("--map-user-id", type=int, default=0, help="映射的 BMS 用户 ID（>0 时写平台库映射）")
    parser.add_argument("--map-external-id", default="", help="外部 IdP 用户标识（如 Keycloak subject）")
    parser.add_argument("--dry-run", action="store_true", help="仅输出目标库与种子清单")
    return parser


def _tenant_url(url: str) -> str:
    """解析租户库 URL（参数 > `BMS_MIGRATION_URL` > 配置租户库模板）。

    Args:
        url: 命令行传入的 URL（空串表示未指定）。

    Returns:
        str: 租户库连接串。
    """
    if url:
        return url
    env_url = os.environ.get("BMS_MIGRATION_URL", "")
    if env_url:
        return env_url
    return get_settings().database.tenants.url


def _platform_url(url: str) -> str:
    """解析平台库 URL（参数 > `BMS_PLATFORM_MIGRATION_URL` > 按库键 `platform_identity`）。

    Args:
        url: 命令行传入的 URL（空串表示未指定）。

    Returns:
        str: 平台库连接串。
    """
    if url:
        return url
    env_url = os.environ.get("BMS_PLATFORM_MIGRATION_URL", "")
    if env_url:
        return env_url
    settings = get_settings()
    return EngineFactory(settings, allow_cross_service=True).resolved_url(build_platform_db_key("identity"))


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """入口（演示 / 开发直跑；生产不自种子）。

    Args:
        argv: 命令行参数。

    Returns:
        int: 退出码。
    """
    from bms_core.tenant.seed.demo import (
        DEMO_IDP_KEY,
        DEMO_IDP_NAME,
        DEMO_IDP_SORT,
        demo_idp_config,
    )

    args = build_parser().parse_args(argv)
    if args.map_user_id > 0 and not args.map_external_id:
        print("[seed_sso] --map-user-id 需与 --map-external-id 同时提供")
        return 2
    if args.map_user_id > 0 and not args.tenant_id:
        print("[seed_sso] --map-user-id 需同时提供 --tenant-id（雪花 ID 十进制串）")
        return 2
    tenant_url = _tenant_url(args.url)
    if args.dry_run:
        print(f"[seed_sso] 租户库：{make_url(tenant_url).render_as_string(hide_password=True)}")
        print(f"[seed_sso] 种子：sys_identity_provider[{DEMO_IDP_KEY}]（dry-run）")
        if args.map_user_id > 0:
            platform_url = _platform_url(args.platform_url)
            print(f"[seed_sso] 平台库：{make_url(platform_url).render_as_string(hide_password=True)}")
            print(
                f"[seed_sso] 种子：sys_user_identity[{args.tenant}:{DEMO_IDP_KEY} / {args.map_external_id}]（dry-run）"
            )
        return 0
    created, updated = asyncio.run(
        seed_identity_provider(
            tenant_url,
            status="enabled",
            idp_key=DEMO_IDP_KEY,
            name=DEMO_IDP_NAME,
            config=demo_idp_config(),
            sort=DEMO_IDP_SORT,
        )
    )
    print(f"[seed_sso] IdP 行新增 {created} 行 / 更新 {updated} 行（幂等；重复执行输出 0 / 0）")
    if args.map_user_id > 0:
        platform_url = _platform_url(args.platform_url)
        map_created, map_updated = asyncio.run(
            seed_user_mapping(
                platform_url,
                tenant_id=args.tenant_id,
                tenant_code=args.tenant,
                user_id=args.map_user_id,
                external_id=args.map_external_id,
                idp_key=DEMO_IDP_KEY,
            )
        )
        print(f"[seed_sso] 用户映射新增 {map_created} 行 / 更新 {map_updated} 行（幂等；重复执行输出 0 / 0）")
    return 0
