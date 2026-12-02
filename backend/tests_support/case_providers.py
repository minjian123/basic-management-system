"""测试基类接线（产品仓侧）：把库地址 / 身份 / 参数实现注册给基座根系。

为什么在这里：基座 `bms_core.testing.case` 不依赖产品仓（`tests_support`），只留
`register_case_providers` 注册点；产品仓在 conftest 导入时注册一次，此后用例只写声明。

口径见《测试规范》14.4 与 `tests_support/README.md`。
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

__all__ = ("install_case_providers",)


def _db_url(kind: str) -> str:
    """按库类型取连接串。

    Args:
        kind: `platform` / `tenant` / `archive`。

    Returns:
        str: 连接串。

    Raises:
        ValueError: 未登记的库类型。
    """
    if kind == "platform":
        return shared_platform_url()
    if kind == "tenant":
        return shared_tenant_url()
    if kind == "archive":
        return shared_archive_url()
    raise ValueError(f"未登记的库类型：{kind!r}（可用：platform / tenant / archive）")


async def _identity(name: str) -> None:
    """按身份名授权（授权与快照失效都在助手里）。

    Args:
        name: `system_admin` / `security_admin` / `role_domain_operator`。

    Raises:
        ValueError: 未登记的身份名。
    """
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
    """临时改系统参数（退出按原值还原）。

    Args:
        values: 参数键 → 值。

    Yields:
        None: 临时值生效期。
    """
    engine = shared_engine(shared_tenant_url())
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
    register_case_providers(CaseProviders(db_url=_db_url, identity=_identity, config=_config, headers=auth_headers))
