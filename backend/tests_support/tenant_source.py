"""局部组件测试替身**假租户源**：固定雪花主键映射演示 / 示例租户（仅局部组件壳使用）。

系统档真实服务进程使用真实租户源（tenant 服务注册契约）；本替身只用于白盒 / 局部组件用例
（`LocalComponentAppMixin` 局部壳与直接构造局部端点的分支用例），不得注入系统档。

- 映射（与 `services/identity/tests` 口径一致）：`demo ↔ "1001"`、`acme ↔ "2002"`；
- 实现 `TenantLookup` 三路：`by_code` / `by_domain` / `by_id`。
"""

from __future__ import annotations

from bms_core.cache.base import CacheRegion
from bms_core.core.exceptions import MultipleActiveTenantsError
from bms_core.db.keys import build_tenant_db_key
from bms_core.db.tenant import TenantContext, TenantNotFoundError

DEMO_TENANT_CODE = "demo"
"""演示租户编码。"""

DEMO_TENANT_ID = "1001"
"""演示租户主键（雪花 id 字符串）。"""

ACME_TENANT_CODE = "acme"
"""示例租户编码。"""

ACME_TENANT_ID = "2002"
"""示例租户主键（雪花 id 字符串）。"""


class FakeTenantSource:
    """测试替身租户源：`demo ↔ 1001`、`acme ↔ 2002` 三路（编码 / 域名 / 主键）解析。"""

    cache: CacheRegion | None = None
    """无缓存（`clear_tenant_cache` 对 None 跳过）。"""

    def __init__(self) -> None:
        """初始化固定租户映射。"""
        self._tenants: tuple[TenantContext, ...] = (
            TenantContext(
                code=DEMO_TENANT_CODE,
                db_key=build_tenant_db_key(DEMO_TENANT_CODE),
                name="演示租户",
                domain="demo.bms.example.com",
                tenant_id=int(DEMO_TENANT_ID),
            ),
            TenantContext(
                code=ACME_TENANT_CODE,
                db_key=build_tenant_db_key(ACME_TENANT_CODE),
                name="示例租户",
                domain="acme.bms.example.com",
                tenant_id=int(ACME_TENANT_ID),
            ),
        )

    async def by_code(self, code: str, *, readonly: bool = False) -> TenantContext:
        """按编码取租户上下文。

        Args:
            code: 租户编码（demo / acme）。

        Returns:
            TenantContext: 租户上下文。

        Raises:
            TenantNotFoundError: 未知租户编码。
        """
        for tenant in self._tenants:
            if tenant.code == code:
                return tenant
        raise TenantNotFoundError(f"未知租户：{code}")

    async def by_domain(self, domain: str, *, readonly: bool = False) -> TenantContext:
        """按子域名取租户上下文。

        Args:
            domain: 子域名（demo / acme 域名）。

        Returns:
            TenantContext: 租户上下文。

        Raises:
            TenantNotFoundError: 未知租户域名。
        """
        for tenant in self._tenants:
            if tenant.domain == domain:
                return tenant
        raise TenantNotFoundError(f"未知租户域名：{domain}")

    async def by_id(self, tenant_id: str, *, readonly: bool = False) -> TenantContext:
        """按租户主键（雪花 id 字符串）取租户上下文。

        Args:
            tenant_id: 租户主键字符串。

        Returns:
            TenantContext: 租户上下文。

        Raises:
            TenantNotFoundError: 未知租户主键。
        """
        for tenant in self._tenants:
            if tenant.tenant_id is not None and str(tenant.tenant_id) == tenant_id:
                return tenant
        raise TenantNotFoundError(f"未知租户主键：{tenant_id}")

    async def single_active(self) -> TenantContext | None:
        """唯一启用租户解析（本替身含 2 个启用租户 → 恒多启用）。

        Returns:
            TenantContext | None: 永不为单（本替身固定 2 个租户）。

        Raises:
            MultipleActiveTenantsError: 恒抛出（2 个启用租户）。
        """
        raise MultipleActiveTenantsError("测试替身：多个启用租户")
