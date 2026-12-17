"""测试基类接线（产品仓侧）：把库地址 / 服务地址 / 身份 / 参数实现注册给基座根系。

- `db_url_for` 按生产同构测试库拓扑定位服务库（每服务平台库 / 每服务每租户库 / 归档库）；
- `service_url` 读全局测试宿主运行清单（缺失 / 过期明确报错，不回落进程内装配）；
- `headers` 产出真实用户令牌与 `X-Tenant-ID` 租户头（模拟网关注入）。

口径见《测试规范》14.4 与 15_07 详细设计 §4.1 / §8.1。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.testing.case import CaseProviders, register_case_providers
from tests_support.auth import auth_headers
from tests_support.config_values import temporary_config_values
from tests_support.permission_admin import (
    assign_role_domain_operator,
    assign_security_admin,
    assign_system_admin,
)
from tests_support.shared_access import (
    shared_archive_url,
    shared_engine,
    shared_platform_url,
    shared_tenant_url,
)

__all__ = ("install_case_providers", "service_url")

_DEFAULT_TENANT_CODE = "demo"


def _db_url(kind: str) -> str:
    """按库类型取连接串（旧共享三库；无服务归属的纯库用例兜底）。"""
    if kind == "platform":
        return shared_platform_url()
    if kind == "tenant":
        return shared_tenant_url()
    if kind == "archive":
        return shared_archive_url()
    raise ValueError(f"未登记的库类型：{kind!r}（可用：platform / tenant / archive）")


def _db_url_for(kind: str, service_key: str | None) -> str:
    """按生产同构拓扑取服务库连接串。"""
    from tests_support.system_init import database_url

    return database_url(kind, service_key or "platform", tenant=_DEFAULT_TENANT_CODE)


def service_url(service_key: str) -> str:
    """从全局测试宿主运行清单取服务真实 HTTP 基址（缺失即明确报错）。

    Raises:
        RuntimeError: 运行清单缺失 / 无效 / 无该服务；提示启动命令与日志目录。
    """
    from tests_support.system_manifest import ManifestError, read_manifest, repo_root

    try:
        manifest = read_manifest()
    except ManifestError as exc:
        raise RuntimeError(
            f"全局已启动系统不可用：{exc}；请先启动："
            "python -m tests_support.test_system_host start；"
            f"日志目录：{repo_root() / '.cache' / 'test' / 'system_host'}"
        ) from exc
    try:
        return manifest.base_url(service_key)
    except ManifestError as exc:
        raise RuntimeError(f"运行清单缺少服务 `{service_key}`：{exc}") from exc


async def _identity(name: str) -> None:
    """按身份名授权（授权与快照失效都在助手里）。"""
    if name == "system_admin":
        await assign_system_admin()
        return
    if name == "security_admin":
        await assign_security_admin()
        return
    if name == "role_domain_operator":
        await assign_role_domain_operator()
        return
    raise ValueError(f"未登记的身份：{name!r}（可用：system_admin / security_admin / role_domain_operator）")


@asynccontextmanager
async def _config(values: Mapping[str, object]) -> AsyncGenerator[None]:
    """临时改系统参数（退出按原值还原）。"""
    from tests_support.system_init import database_url

    engine = shared_engine(database_url("tenant", "platform"))
    payload: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for key, value in values.items():
        payload.set(key, str(value))
    try:
        async with temporary_config_values(engine, payload):
            yield
    finally:
        await engine.dispose()


def install_case_providers() -> None:
    """注册实现（进程内一次；重复调用以最后一次为准）。"""
    register_case_providers(
        CaseProviders(
            db_url=_db_url,
            db_url_for=_db_url_for,
            identity=_identity,
            config=_config,
            headers=auth_headers,
            service_url=service_url,
        )
    )
