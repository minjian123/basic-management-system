"""演示资产种子（16-6）：演示租户 / 演示 IdP / 演示 OIDC 客户端。

**归属**：演示资产只为演示与开发存在，不进产品初始化数据；声明只在
`deploy/registry/demo.toml`（`product_key = "demo"`、`environments = "dev"`），
默认任何环境都不选种，只有显式 `--with-demo` 才装载（架构 43 §3 / §9）。

**范围**：演示租户（`demo` / `acme` 注册行）、演示 IdP（Keycloak）、演示 OIDC 客户端。
库开通仍归 `ops.provision_tenant` / 开通编排，本模块只写注册行，不做 DDL。

**边界**：本模块只依赖 `bms_core`，可被 tenant / identity 服务镜像加载；演示凭据
（OIDC 客户端密钥）只从环境变量 `OIDC_DEMO_CLIENT_SECRET` 读取，声明与代码零明文。
"""

import argparse
import asyncio
import os

from sqlalchemy.engine import make_url

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.db.sync import DbSession
from bms_core.tenant.seed.sso import upsert_identity_provider, upsert_oidc_client
from bms_core.tenant.seed.tenant import TenantSeed, resolve_url, seed_tenants, seed_tenants_from

__all__ = [
    "DEMO_CLIENT_ID",
    "DEMO_CLIENT_NAME",
    "DEMO_CLIENT_REDIRECT_URI",
    "DEMO_CLIENT_SECRET_ENV",
    "DEMO_IDP_KEY",
    "DEMO_IDP_NAME",
    "DEMO_IDP_SORT",
    "DEMO_TENANT_SEEDS",
    "build_tenant_parser",
    "demo_idp_config",
    "seed_demo_client_entry",
    "seed_demo_idp_entry",
    "seed_demo_tenants_entry",
    "tenant_main",
]

DEMO_TENANT_SEEDS: ConcurrentStableList[TenantSeed] = ConcurrentStableList(
    (
        TenantSeed(code="demo", name="演示租户", domain="demo.bms.example.com"),
        TenantSeed(code="acme", name="示例租户", domain="acme.bms.example.com"),
    )
)
"""演示租户注册行（demo / acme）；库开通由 provisioning 负责，本种子只写注册表。"""

DEMO_IDP_KEY = "keycloak"
"""演示 IdP 标识（`sys_identity_provider.idp_key`）。"""

DEMO_IDP_NAME = "Keycloak"
"""演示 IdP 显示名。"""

DEMO_IDP_SORT = 10
"""演示 IdP 排序。"""

DEMO_CLIENT_ID = "bms-demo-client"
"""演示 OIDC 客户端标识。"""

DEMO_CLIENT_NAME = "BMS Demo Client"
"""演示 OIDC 客户端显示名。"""

DEMO_CLIENT_REDIRECT_URI = "http://localhost:8080/callback"
"""演示 OIDC 客户端缺省回调（仅开发 / 演示环境）。"""

DEMO_CLIENT_SECRET_ENV = "OIDC_DEMO_CLIENT_SECRET"
"""演示 OIDC 客户端密钥的环境变量名（声明与脚本不落明文）。"""


def demo_idp_config() -> ConcurrentStableDict[str, object]:
    """取演示 IdP 行配置（issuer 取 `KEYCLOAK_PUBLIC_URL`，密钥只存引用）。

    Returns:
        ConcurrentStableDict[str, object]: OIDC 行配置 JSON。
    """
    issuer_base = os.environ.get("KEYCLOAK_PUBLIC_URL", "http://localhost:8090").rstrip("/")
    return ConcurrentStableDict(
        {
            "issuer": f"{issuer_base}/realms/bms",
            "client_id": "bms-backend",
            "client_secret_ref": "env:KEYCLOAK_CLIENT_SECRET",
            "scopes": ConcurrentStableList(["openid", "profile", "email"]),
        }
    )


async def seed_demo_tenants_entry(session: DbSession, args: ConcurrentStableDict[str, object]) -> None:
    """XA 分支入口：在给定会话内幂等写入演示租户注册行（demo / acme）。

    Args:
        session: 已绑定连接的会话（异步会话或同步门面）。
        args: 分支参数（本种子不消费）。
    """
    del args
    await seed_tenants_from(session, DEMO_TENANT_SEEDS)


async def seed_demo_idp_entry(session: DbSession, args: ConcurrentStableDict[str, object]) -> None:
    """XA 分支入口：幂等写入演示 IdP 行（启用态，密钥只存引用）。

    Args:
        session: 已绑定连接的会话。
        args: 分支参数（本种子不消费）。
    """
    del args
    await upsert_identity_provider(
        session,
        idp_key=DEMO_IDP_KEY,
        name=DEMO_IDP_NAME,
        idp_type="oidc",
        config=demo_idp_config(),
        status="enabled",
        sort=DEMO_IDP_SORT,
    )


async def seed_demo_client_entry(session: DbSession, args: ConcurrentStableDict[str, object]) -> None:
    """XA 分支入口：幂等写入演示 OIDC 客户端（密钥取环境变量并哈希落库）。

    Args:
        session: 已绑定连接的会话。
        args: 分支参数（本种子不消费）。

    Raises:
        ParamError: 未注入演示客户端密钥（点名环境变量，不回退明文）。
    """
    del args
    secret = os.environ.get(DEMO_CLIENT_SECRET_ENV, "").strip()
    if not secret:
        raise ParamError(f"演示 OIDC 客户端缺少密钥：请设置环境变量 {DEMO_CLIENT_SECRET_ENV}")
    await upsert_oidc_client(
        session,
        client_id=DEMO_CLIENT_ID,
        name=DEMO_CLIENT_NAME,
        redirect_uris=ConcurrentStableList((DEMO_CLIENT_REDIRECT_URI,)),
        scopes=ConcurrentStableList(("openid",)),
        secret=secret,
    )


def build_tenant_parser() -> argparse.ArgumentParser:
    """构建演示租户直跑命令解析器（`ops.seed_tenant`）。

    Returns:
        argparse.ArgumentParser: 解析器。
    """
    parser = argparse.ArgumentParser(description="演示租户注册种子（平台库 sys_tenant，仅开发 / 演示）")
    parser.add_argument("--url", default="", help="平台库连接串（缺省读 BMS_MIGRATION_URL / 配置）")
    parser.add_argument("--dry-run", action="store_true", help="仅输出目标库与种子清单")
    return parser


def tenant_main(argv: ConcurrentStableList[str] | None = None) -> int:
    """演示租户直跑入口（显式运维动作，不进入产品初始化数据）。

    Args:
        argv: 命令行参数。

    Returns:
        int: 退出码。
    """
    args = build_tenant_parser().parse_args(argv)
    url = resolve_url(args.url)
    if args.dry_run:
        target = make_url(url).render_as_string(hide_password=True)
        print(f"[seed_tenant] 目标库：{target}")
        for seed in DEMO_TENANT_SEEDS:
            print(f"[seed_tenant] 演示租户：{seed.code}（{seed.name} / {seed.domain}）（dry-run）")
        return 0
    created = asyncio.run(seed_tenants(url, DEMO_TENANT_SEEDS))
    print(f"[seed_tenant] 新增 {created} 行（幂等；重复执行输出 0）")
    return 0
