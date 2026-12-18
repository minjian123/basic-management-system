"""平台租户参数取数包装：把租户级 ``BaseConfigSource`` 固定到平台租户上下文。

`tenant.deletion.retention_days` 归属平台租户全局策略，注销端点与清理作业都必须读同一份
平台租户库 `sys_config`。请求态 / 作业态默认无上下文或使用业务租户上下文，直接调配置源会
读错租户（SQL 取数）或触发租户解析缺失（HTTP 取数），因此统一经本包装进入平台租户上下文，
调用结束后按令牌恢复原上下文，不污染调用方。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import (
    reset_current_tenant,
    reset_current_tenant_id,
    reset_tenant_context,
    set_current_tenant,
    set_current_tenant_id,
    set_tenant_context,
)
from bms_core.db.keys import build_tenant_db_key
from bms_core.db.tenant import TenantContext, TenantLookup
from bms_tenant.domains.tenant.repositories.tenant_registry import TenantRegistryRepository

__all__ = [
    "PlatformTenantConfigSource",
    "platform_tenant_context",
    "repository_tenant_context_provider",
    "tenant_source_context_provider",
]

TenantContextProvider = Callable[[], Awaitable[TenantContext]]
"""按需解析平台租户上下文（异步；URL / 作业内复用同形）。"""


class PlatformTenantConfigSource(BaseConfigSource):
    """把配置取数固定到平台租户上下文（保留内层实现的缓存与契约口径）。"""

    plugin_name = "platform-tenant"

    def __init__(self, inner: BaseConfigSource, context_provider: TenantContextProvider) -> None:
        """初始化。

        Args:
            inner: 真实配置源（HTTP / SQL / 测试桩）。
            context_provider: 平台租户上下文提供者（每次取数前解析，反映平台租户最新主键）。
        """
        self._inner = inner
        self._context_provider = context_provider

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """在平台租户上下文中取参数值，结束后恢复原上下文。

        Args:
            keys: 参数键序列（插入序）。

        Returns:
            ConcurrentStableDict[str, str]: 命中键 → 值（插入序）。
        """
        context = await self._context_provider()
        context_token = set_tenant_context(context)
        code_token = set_current_tenant(context.code)
        id_token = set_current_tenant_id(str(context.tenant_id) if context.tenant_id is not None else None)
        try:
            return await self._inner.get_many(keys)
        finally:
            reset_current_tenant_id(id_token)
            reset_current_tenant(code_token)
            reset_tenant_context(context_token)


async def platform_tenant_context(repo: TenantRegistryRepository, code: str) -> TenantContext:
    """按平台租户编码解析完整上下文（缺失时回落仅编码上下文，供库键派生）。

    Args:
        repo: 租户注册仓储（平台库会话绑定）。
        code: 平台租户编码（取 `[platform_tenant].code`）。

    Returns:
        TenantContext: 平台租户上下文（含主键与状态，供配置缓存 / 租户库会话使用）。
    """
    row = await repo.by_code(code)
    if row is None:
        return TenantContext(code=code, db_key=build_tenant_db_key(code), name=code)
    basis = await repo.db_basis(int(row.id)) or row.code
    return TenantContext(
        code=row.code,
        db_key=build_tenant_db_key(basis),
        name=row.name or row.code,
        tenant_id=int(row.id),
        status=row.status,
        domain=row.domain,
    )


def repository_tenant_context_provider(repo: TenantRegistryRepository, code: str) -> TenantContextProvider:
    """构造基于租户注册仓储的上下文提供者（作业无请求态复用同一平台库会话）。

    Args:
        repo: 租户注册仓储。
        code: 平台租户编码。

    Returns:
        TenantContextProvider: 异步上下文提供者。
    """

    async def _provider() -> TenantContext:
        return await platform_tenant_context(repo, code)

    return _provider


def tenant_source_context_provider(source: TenantLookup, code: str) -> TenantContextProvider:
    """构造基于租户源（请求态应用租户源）的上下文提供者。

    Args:
        source: 租户解析源（真实远程 / 本地实现，或局部组件替身）。
        code: 平台租户编码。

    Returns:
        TenantContextProvider: 异步上下文提供者。
    """

    async def _provider() -> TenantContext:
        return await source.by_code(code)

    return _provider
