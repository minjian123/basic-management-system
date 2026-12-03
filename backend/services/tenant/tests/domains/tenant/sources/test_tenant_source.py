"""本地租户源（Kiwi 3402）：编码 / 域名 / 主键解析、缓存与版本、唯一启用兜底。

这是全站租户解析链的**源端**（其余服务经只读契约或远端实现取数）：解析错了会把请求路由到别人的
库；停用租户没有拒绝会把停用变成摆设；缓存版本不递增会让「改了名字 / 停了租户」在 TTL 内不生效。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.core.exceptions import MultipleActiveTenantsError, TenantNotFoundError, TenantSuspendedError
from bms_core.db.tenant_registry import snapshot_cache_key
from bms_core.db.tenant_source import build_tenant_lookup
from bms_core.models.tenant.tenant import TENANT_STATUS_ACTIVE, TENANT_STATUS_SUSPENDED
from bms_tenant.domains.tenant.repositories.tenant_registry import TenantRegistryRepository
from bms_tenant.domains.tenant.sources.tenant_source import (
    LOCAL_TENANT_SOURCE,
    LocalTenantSource,
    register_local_tenant_source,
)
from tests_support.service_cases import ServiceUnitCase, TenantDbCase
from tests_support.tenant import seed_tenant

pytestmark = pytest.mark.kiwi_id(3402)

_NOW = datetime.now(UTC).replace(tzinfo=None)


class _SourceCase(TenantDbCase):
    """租户源用例共用：带内存缓存域的租户源与本用例租户。"""

    source: LocalTenantSource
    cache: MemoryCacheRegion

    async def setup_layer(self) -> None:
        """开共享库真引擎后构造租户源（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.cache = MemoryCacheRegion(domain="tenant")
        self.source = LocalTenantSource(self.engines, cache=self.cache, cache_ttl=60)

    async def seed_active(self, suffix: str, *, domain: str | None = None, db_basis: str | None = None) -> int:
        """造一条启用的本用例租户并提交。

        Args:
            suffix: 业务后缀。
            domain: 子域名。
            db_basis: 库名基（None 不写对照行）。

        Returns:
            int: 租户主键。
        """
        row = await seed_tenant(
            self.session,
            code=self.ns.code(suffix),
            domain=domain,
            status=TENANT_STATUS_ACTIVE,
            db_basis=db_basis,
        )
        await self.session.commit()
        return int(row.id)

    async def row_of(self, tenant_id: int) -> object:
        """按主键取注册行（改名字 / 造唯一启用清单用）。

        Args:
            tenant_id: 租户主键。

        Returns:
            object: 注册行。
        """
        row = await TenantRegistryRepository(self.session).by_id(tenant_id)
        assert row is not None
        return row


class TestResolve(_SourceCase):
    """三条解析路径与两类拒绝。"""

    async def test_by_code_returns_context(self) -> None:
        """按编码解析出上下文（编码 / 名称 / 主键 / 库键）。"""
        tenant_id = await self.seed_active("hit", db_basis=self.ns.code("hit"))

        context = await self.source.by_code(self.ns.code("hit"))

        assert context.code == self.ns.code("hit")
        assert context.name == f"测试租户-{self.ns.code('hit')}"
        assert context.tenant_id == tenant_id
        assert context.db_key.endswith(self.ns.code("hit"))

    async def test_by_domain_and_id(self) -> None:
        """域名与主键两条路径同样命中；未登记的值一律 404。"""
        domain = f"{self.slug('src')}.example.com"
        tenant_id = await self.seed_active("dom", domain=domain)

        assert (await self.source.by_domain(domain)).tenant_id == tenant_id
        assert (await self.source.by_id(str(tenant_id))).code == self.ns.code("dom")

        with pytest.raises(TenantNotFoundError):
            await self.source.by_domain(f"{self.slug('none')}.example.com")
        with pytest.raises(TenantNotFoundError):
            await self.source.by_code(self.ns.code("absent"))
        with pytest.raises(TenantNotFoundError):
            await self.source.by_id("not-a-number")

    async def test_suspended_raises_unless_readonly(self) -> None:
        """停用租户默认拒绝（403）；只读通道放行（内部查询不打断）。"""
        row = await seed_tenant(self.session, code=self.ns.code("sus"), status=TENANT_STATUS_SUSPENDED)
        await self.session.commit()

        with pytest.raises(TenantSuspendedError):
            await self.source.by_code(self.ns.code("sus"))

        context = await self.source.by_code(self.ns.code("sus"), readonly=True)

        assert context.tenant_id == int(row.id)
        assert context.status == TENANT_STATUS_SUSPENDED

    async def test_missing_basis_falls_back_to_code_with_warning(self) -> None:
        """库名对照行缺失时回落当前编码（过渡容错，不阻断解析；同时记一条告警）。"""
        await self.seed_active("nobasis")

        context = await self.source.by_code(self.ns.code("nobasis"))

        assert context.db_key.endswith(self.ns.code("nobasis"))


class TestCache(_SourceCase):
    """缓存命中、版本失效与显式失效。"""

    async def test_cache_hit_skips_reload(self) -> None:
        """首次解析写缓存，第二次直接命中（库里的后续改名在版本不变时不可见）。"""
        tenant_id = await self.seed_active("cache")
        await self.source.by_code(self.ns.code("cache"))

        row = await self.row_of(tenant_id)
        row.name = "改名后"  # type: ignore[attr-defined]
        await self.session.commit()

        assert (await self.source.by_code(self.ns.code("cache"))).name != "改名后"
        assert self.cache.get(snapshot_cache_key("code", self.ns.code("cache"))) is not None

    async def test_bump_version_invalidates_entries(self) -> None:
        """递增全局版本后旧条目视为陈旧，重新回源取到新值。"""
        tenant_id = await self.seed_active("bump")
        await self.source.by_code(self.ns.code("bump"))
        row = await self.row_of(tenant_id)
        row.name = "版本后改名"  # type: ignore[attr-defined]
        await self.session.commit()

        self.source.bump_version()

        assert (await self.source.by_code(self.ns.code("bump"))).name == "版本后改名"

    async def test_invalidate_removes_code_and_domain_entries(self) -> None:
        """显式失效按编码 / 域名删键（写路径不用等 TTL）。"""
        domain = f"{self.slug('inv')}.example.com"
        await self.seed_active("inv", domain=domain)
        await self.source.by_code(self.ns.code("inv"))
        await self.source.by_domain(domain)

        await self.source.invalidate(self.ns.code("inv"), domain=domain)

        assert self.cache.get(snapshot_cache_key("code", self.ns.code("inv"))) is None
        assert self.cache.get(snapshot_cache_key("domain", domain)) is None

    async def test_source_without_cache_is_supported(self) -> None:
        """不配缓存域时每次直查，`bump_version` 为空操作（不抛错）。"""
        bare = LocalTenantSource(self.engines)
        await self.seed_active("bare")

        assert (await bare.by_code(self.ns.code("bare"))).code == self.ns.code("bare")
        bare.bump_version()


class TestSingleActive(_SourceCase):
    """唯一启用租户兜底：0 个 / 恰 1 个 / 多个。

    全局口径（共享库上恒有多个启用租户）不可真写，故按「状态方法替换」驱动：把仓储的
    `active_rows` 换成本用例自造行的清单，其余取数链路（`db_basis` / 快照映射）仍走真库。
    """

    async def test_none_returns_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """0 个启用租户返回 None（调用方继续走无租户分支）。"""

        async def _empty(_self: TenantRegistryRepository, limit: int = 2) -> ConcurrentStableList[object]:
            return ConcurrentStableList()

        monkeypatch.setattr(TenantRegistryRepository, "active_rows", _empty)

        assert await self.source.single_active() is None

    async def test_single_returns_context(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """恰 1 个返回其上下文（免登录链路的兜底来源）。"""
        tenant_id = await self.seed_active("only", db_basis=self.ns.code("only"))
        row = await self.row_of(tenant_id)

        async def _one(_self: TenantRegistryRepository, limit: int = 2) -> ConcurrentStableList[object]:
            return ConcurrentStableList([row])

        monkeypatch.setattr(TenantRegistryRepository, "active_rows", _one)

        context = await self.source.single_active()

        assert context is not None
        assert context.tenant_id == tenant_id
        assert context.db_key.endswith(self.ns.code("only"))

    async def test_multiple_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """≥ 2 个启用租户抛 80004（不得猜测一个）。"""
        first = await self.seed_active("multi1")
        second = await self.seed_active("multi2")
        rows = [await self.row_of(first), await self.row_of(second)]

        async def _two(_self: TenantRegistryRepository, limit: int = 2) -> ConcurrentStableList[object]:
            return ConcurrentStableList(rows)

        monkeypatch.setattr(TenantRegistryRepository, "active_rows", _two)

        with pytest.raises(MultipleActiveTenantsError):
            await self.source.single_active()


class _PlainCache:
    """无 `bump_version` 的缓存域桩（Redis 形态：版本号存域内键）。"""

    def __init__(self) -> None:
        """初始化（数据表为空、版本从 1 起）。"""
        self.data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        self.version = 1

    def get(self, key: str) -> object | None:
        """读缓存值。

        Args:
            key: 缓存键。

        Returns:
            object | None: 缓存值。
        """
        return self.data.get(key)

    def set(self, key: str, value: object, ttl: int | None = None) -> None:
        """写缓存值。

        Args:
            key: 缓存键。
            value: 值。
            ttl: 过期秒数（桩忽略）。
        """
        del ttl
        self.data.set(key, value)

    def delete(self, key: str) -> bool:
        """删缓存值。

        Args:
            key: 缓存键。

        Returns:
            bool: 恒 True。
        """
        self.data.delete(key)
        return True

    def build_key(self, business_key: str, *, tenant: str | None = None) -> str:
        """构造带域的缓存键。

        Args:
            business_key: 业务键。
            tenant: 租户段。

        Returns:
            str: 缓存键。
        """
        return f"{business_key}:{tenant}" if tenant else business_key

    def get_global_version(self) -> int:
        """取全局版本号。

        Returns:
            int: 版本号。
        """
        return self.version

    def is_stale(self, key: str, version: int) -> bool:
        """版本是否陈旧。

        Args:
            key: 版本键。
            version: 条目版本。

        Returns:
            bool: 与当前版本不同即陈旧。
        """
        del key
        return version != self.version


class TestCacheVariants(_SourceCase):
    """缓存实现的两种形态（内存域带 `bump_version`、Redis 形态只写版本键）与坏负载。"""

    async def test_bump_version_writes_version_key_without_native_bump(self) -> None:
        """缓存域没有 `bump_version` 时改写域内版本键（写回「当前版本 + 1」）。"""
        plain = _PlainCache()
        source = LocalTenantSource(self.engines, cache=cast("Any", plain))

        source.bump_version()

        assert plain.get(plain.build_key("version")) == 2

    async def test_corrupt_cache_payload_falls_back_to_database(self) -> None:
        """缓存条目缺字段视为未命中，回源取到正确快照（不把坏负载当数据返回）。"""
        tenant_id = await self.seed_active("corrupt")
        key = snapshot_cache_key("code", self.ns.code("corrupt"))
        self.cache.set(key, {"version": self.cache.get_global_version()}, 60)

        context = await self.source.by_code(self.ns.code("corrupt"))

        assert context.tenant_id == tenant_id

    async def test_invalidate_without_cache_is_noop(self) -> None:
        """不配缓存域时失效为空操作（不抛错）；编码与域名都为空时同样空操作。"""
        bare = LocalTenantSource(self.engines)

        await bare.invalidate(self.ns.code("nocache"), domain=f"{self.slug('nocache')}.example.com")
        await bare.invalidate()
        await bare.invalidate(code=None, domain=None)


class TestRegistration(ServiceUnitCase):
    """实现登记（本服务模块导入时登记一次，幂等）。"""

    def test_register_is_idempotent(self) -> None:
        """重复登记不抛错且实现名固定为 `local`（远端实现名不同）。"""
        register_local_tenant_source()
        register_local_tenant_source()

        assert LOCAL_TENANT_SOURCE == "local"

    def test_registered_factory_builds_local_source(self) -> None:
        """按登记名构造出本地实现（基座经工厂取源，不直接 new）。"""
        register_local_tenant_source()

        source = build_tenant_lookup(
            LOCAL_TENANT_SOURCE,
            settings=get_settings(),
            registry=cast("Any", None),
            cache=None,
            session_factory=None,
        )

        assert isinstance(source, LocalTenantSource)
