"""本地租户源：租户与配置服务直读自身平台服务库 `sys_tenant`（06_03 由共享基座库迁入实现）。

- 数据所有权：本服务是 `sys_tenant` 的**唯一写方**；其他服务经租户注册只读契约取数（`RemoteTenantSource`）。
- 缓存：域 `tenant`（平台数据），接入统一读穿三防辅助（版本键 `bms:global:tenant:version`、
  未知租户负缓存、同键互斥锁）；写路径异步递增版本键，读方按版本惰性重载。
"""

from collections.abc import Awaitable, Callable, Mapping
from typing import cast

from sqlalchemy import select

from bms_core.cache.base import CacheRegion
from bms_core.cache.readthrough import (
    CacheGuardOptions,
    CacheReadResult,
    CacheReadState,
    CacheReadThrough,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import MultipleActiveTenantsError, TenantNotFoundError, TenantSuspendedError
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseFrameworkObject
from bms_core.db.registry import PLATFORM_DB_KEY, EngineRegistry
from bms_core.db.session import SessionFactory, session_scope
from bms_core.db.tenant import TenantContext
from bms_core.db.tenant_registry import (
    ACTIVE_STATUS,
    TenantSnapshot,
    snapshot_cache_key,
    tenant_lock_key,
    tenant_version_key,
    to_tenant_context,
)
from bms_core.db.tenant_source import register_tenant_lookup
from bms_core.metrics.base import BaseMetrics
from bms_core.models.tenant.tenant import SysTenant
from bms_core.models.tenant.tenant_database import SysTenantDatabase
from bms_tenant.domains.tenant.repositories.tenant_registry import TenantRegistryRepository

__all__ = ["LOCAL_TENANT_SOURCE", "LocalTenantSource", "register_local_tenant_source"]

LOCAL_TENANT_SOURCE = "local"
"""本地租户源实现名。"""

_LOGGER = get_logger("bms.tenant_source")


class LocalTenantSource(BaseFrameworkObject):
    """本地租户源：查本服务平台库 + 缓存 + 版本键（实现 `TenantLookup` 契约）。"""

    def __init__(
        self,
        registry: EngineRegistry,
        *,
        cache: CacheRegion | None = None,
        session_factory: SessionFactory | None = None,
        cache_ttl: int = 60,
        metrics: BaseMetrics | None = None,
        options: CacheGuardOptions | None = None,
    ) -> None:
        """初始化。

        Args:
            registry: 引擎注册表（经平台服务库取数）。
            cache: 缓存 Region（None 表示不缓存、每次直查）。
            session_factory: 会话工厂（缺省 `SessionFactory()`）。
            cache_ttl: 缓存 TTL（秒）。
            metrics: 可选指标器（读穿三防指标记录）。
            options: 读穿三防运行参数（缺省取内置默认值）。
        """
        self._registry = registry
        self.cache = cache
        self._session_factory = session_factory or SessionFactory()
        self._cache_ttl = cache_ttl
        self._metrics = metrics
        self._options = options
        self._readthrough = (
            CacheReadThrough(cache=cache, options=options, metrics=metrics, domain="tenant")
            if cache is not None
            else None
        )

    async def by_code(self, code: str, *, readonly: bool = False) -> TenantContext:
        """按租户编码取上下文。

        Args:
            code: 租户编码（全小写）。

        Returns:
            TenantContext: 租户上下文。

        Raises:
            TenantNotFoundError: 租户不存在（404 / 80001）。
            TenantSuspendedError: 租户已停用（403 / 80002）。
        """
        return await self._resolve("code", code, readonly=readonly)

    async def by_domain(self, domain: str, *, readonly: bool = False) -> TenantContext:
        """按子域名取上下文。

        Args:
            domain: 子域名（如 `demo.bms.example.com`）。

        Returns:
            TenantContext: 租户上下文。

        Raises:
            TenantNotFoundError: 域名未注册租户（404 / 80001）。
            TenantSuspendedError: 租户已停用（403 / 80002）。
        """
        return await self._resolve("domain", domain, readonly=readonly)

    async def by_id(self, tenant_id: str, *, readonly: bool = False) -> TenantContext:
        """按租户主键（雪花 id 字符串）取上下文。

        Args:
            tenant_id: 租户主键十进制字符串。

        Returns:
            TenantContext: 租户上下文。

        Raises:
            TenantNotFoundError: 租户不存在（404 / 80001）。
            TenantSuspendedError: 租户已停用（403 / 80002）。
        """
        return await self._resolve("id", tenant_id, readonly=readonly)

    async def single_active(self) -> TenantContext | None:
        """解析唯一启用租户（免登录链路无来源时兜底）。

        恰 1 个启用租户 → 其上下文；0 个 → `None`；≥ 2 个 → `MultipleActiveTenantsError`。

        Returns:
            TenantContext | None: 唯一启用租户上下文；无启用租户返回 `None`。

        Raises:
            MultipleActiveTenantsError: ≥ 2 个启用租户（`80004` / 409）。
        """
        snapshot = await self._resolve_single_active()
        if snapshot is None:
            return None
        return to_tenant_context(snapshot)

    async def active_tenants(self) -> ConcurrentStableList[TenantContext]:
        """枚举启用租户（`status == active` 且未软删，含平台租户；主键升序）。

        缓存口径与单条解析一致（域 `tenant` + 全局版本键；空清单按未命中负缓存短 TTL）。

        Returns:
            ConcurrentStableList[TenantContext]: 启用租户上下文。
        """
        key = snapshot_cache_key("default", "active-list")
        loader: Callable[[], Awaitable[object | None]] = self._load_active_list_payload
        rt = self._readthrough
        if rt is None:
            return await self._load_active_contexts()
        version = await self._version()
        result = await rt.fetch(
            key=key,
            lock_key=tenant_lock_key("default", "active-list"),
            loader=loader,
            ttl=self._cache_ttl,
            version=version,
        )
        payload = await self._fallback_value(result, loader=loader)
        contexts = self._list_contexts(payload)
        if contexts is not None:
            return contexts
        if payload is None:
            return ConcurrentStableList()
        await self._cache_delete(key)
        contexts = self._list_contexts(await loader())
        return contexts if contexts is not None else ConcurrentStableList()

    async def invalidate(self, code: str | None = None, *, domain: str | None = None) -> None:
        """失效缓存（开通 / 停用 / 改名后调用）。

        Args:
            code: 租户编码。
            domain: 子域名。
        """
        if code:
            await self._cache_delete(snapshot_cache_key("code", code))
        if domain:
            await self._cache_delete(snapshot_cache_key("domain", domain))

    async def bump_version(self) -> int:
        """递增租户全局版本键（写路径变更后调用；各消费方惰性重载）。

        统一原子 `INCR` `bms:global:tenant:version`；无缓存或缓存异常返回 0。

        Returns:
            int: 递增后的版本号。
        """
        cache = self.cache
        if cache is None:
            return 0
        try:
            return int(await cache.aincrease(tenant_version_key()))
        except Exception as exc:
            _LOGGER.warning("tenant_version_bump_failed", error_type=type(exc).__name__)
            return 0

    async def _resolve(self, kind: str, value: str, *, readonly: bool = False) -> TenantContext:
        """取数编排：读穿缓存（版本比对 / 负缓存 / 互斥锁）→ 库查询 → 状态判定。

        Args:
            kind: `code` / `domain` / `id`。
            value: 查询值。
            readonly: 只读通道（`suspended` / `deleted` 不抛错、不回收引擎）。

        Returns:
            TenantContext: 租户上下文。

        Raises:
            TenantNotFoundError: 租户不存在。
            TenantSuspendedError: 租户已停用（含引擎强制回收）。
        """
        snapshot = await self._resolve_snapshot(kind, value)
        if snapshot is None:
            raise TenantNotFoundError(f"未知租户：{value}")
        if snapshot.status != ACTIVE_STATUS and not readonly:
            await self._registry.release(f"tenant_{snapshot.db_basis or snapshot.code}")
            raise TenantSuspendedError(f"租户已停用：{snapshot.code}")
        return to_tenant_context(snapshot)

    async def _resolve_snapshot(self, kind: str, value: str) -> TenantSnapshot | None:
        """按编码 / 域名 / 主键取注册快照（未知返回 None）。

        Args:
            kind: `code` / `domain` / `id`。
            value: 查询值。

        Returns:
            TenantSnapshot | None: 注册快照；未知租户返回 None。
        """
        key = snapshot_cache_key(kind, value)

        async def _loader() -> object | None:
            return await self._load_payload(kind, value)

        loader: Callable[[], Awaitable[object | None]] = _loader
        rt = self._readthrough
        if rt is None:
            return await self._load(kind, value)
        version = await self._version()
        result = await rt.fetch(
            key=key,
            lock_key=tenant_lock_key(kind, value),
            loader=loader,
            ttl=self._cache_ttl,
            version=version,
        )
        payload = await self._fallback_value(result, loader=loader)
        snapshot = self._snapshot_of(payload)
        if snapshot is not None or payload is None:
            return snapshot
        await self._cache_delete(key)
        return self._snapshot_of(await self._load_payload(kind, value))

    async def _resolve_single_active(self) -> TenantSnapshot | None:
        """取唯一启用租户快照（无启用租户返回 None）。

        Returns:
            TenantSnapshot | None: 快照；无启用租户返回 None。
        """
        key = snapshot_cache_key("default", "active")
        loader: Callable[[], Awaitable[object | None]] = self._load_single_active_payload
        rt = self._readthrough
        if rt is None:
            return await self._load_single_active()
        version = await self._version()
        result = await rt.fetch(
            key=key,
            lock_key=tenant_lock_key("default", "active"),
            loader=loader,
            ttl=self._cache_ttl,
            version=version,
        )
        payload = await self._fallback_value(result, loader=loader)
        snapshot = self._snapshot_of(payload)
        if snapshot is not None or payload is None:
            return snapshot
        await self._cache_delete(key)
        return self._snapshot_of(await self._load_single_active_payload())

    async def _version(self) -> int:
        """读当前租户全局版本号（缓存异常降级 0）。

        Returns:
            int: 版本号；缺失 / 非法 / 读取异常返回 0。
        """
        cache = cast("CacheRegion", self.cache)
        try:
            raw = await cache.aget(tenant_version_key())
        except Exception as exc:
            _LOGGER.warning("tenant_version_read_failed", error_type=type(exc).__name__)
            return 0
        return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0

    async def _fallback_value(
        self, result: CacheReadResult, *, loader: Callable[[], Awaitable[object | None]]
    ) -> object | None:
        """读穿结果等待超时跳过锁时直接调 loader 一次（不写缓存）。

        Args:
            result: 读穿结果。
            loader: 回源载荷加载器。

        Returns:
            object | None: 命中 / 回源载荷；确认不存在返回 None。
        """
        if result.state == CacheReadState.LOCK_SKIP:
            return await loader()
        return result.value

    def _snapshot_of(self, payload: object) -> TenantSnapshot | None:
        """把缓存载荷解码为快照（结构非法 / 缺字段返回 None）。

        Args:
            payload: 缓存载荷。

        Returns:
            TenantSnapshot | None: 快照；未命中 / 脏载荷为 None。
        """
        if not isinstance(payload, Mapping):
            return None
        try:
            return TenantSnapshot.from_payload(ConcurrentStableDict(cast("Mapping[str, object]", payload)))
        except KeyError:
            return None

    def _list_contexts(self, payload: object) -> ConcurrentStableList[TenantContext] | None:
        """把启用清单载荷解码为上下文清单（结构非法返回 None）。

        Args:
            payload: 缓存载荷。

        Returns:
            ConcurrentStableList[TenantContext] | None: 上下文清单；脏载荷为 None。
        """
        if not isinstance(payload, Mapping):
            return None
        items = cast("Mapping[str, object]", payload).get("items")
        if not isinstance(items, list):
            return None
        contexts: ConcurrentStableList[TenantContext] = ConcurrentStableList()
        for item in cast("list[object]", items):
            if not isinstance(item, Mapping):
                return None
            try:
                snapshot = TenantSnapshot.from_payload(ConcurrentStableDict(cast("Mapping[str, object]", item)))
            except KeyError:
                return None
            contexts.add(to_tenant_context(snapshot))
        return contexts

    async def _load_payload(self, kind: str, value: str) -> object | None:
        """回源注册快照并转缓存载荷（未知返回 None）。

        Args:
            kind: `code` / `domain` / `id`。
            value: 查询值。

        Returns:
            object | None: 快照载荷；未知租户返回 None。
        """
        snapshot = await self._load(kind, value)
        return None if snapshot is None else dict(snapshot.to_payload())

    async def _load_single_active_payload(self) -> object | None:
        """回源唯一启用租户快照载荷（无启用租户返回 None）。

        Returns:
            object | None: 快照载荷；无启用租户返回 None。
        """
        snapshot = await self._load_single_active()
        return None if snapshot is None else dict(snapshot.to_payload())

    async def _load_active_list_payload(self) -> object | None:
        """回源启用租户清单载荷（空清单返回 None 写短 TTL 负缓存）。

        Returns:
            object | None: 清单载荷；空清单返回 None。
        """
        snapshots = await self._load_active_snapshots()
        if not len(snapshots):
            return None
        return {"items": [dict(snapshot.to_payload()) for snapshot in snapshots]}

    async def _load(self, kind: str, value: str) -> TenantSnapshot | None:
        """平台服务库查询（软删除过滤；未命中返回 None）。

        经统一会话入口取平台库会话：异步方言走异步会话，达梦等同步方言走同步门面。
        库名基 `db_basis` 经对照表 `sys_tenant_database` 取数（左联；缺行回落当前 code 并记 WARNING）。
        """
        if kind == "code":
            column = SysTenant.code
            bound: object = value
        elif kind == "domain":
            column = SysTenant.domain
            bound = value
        else:
            if not value.isdigit():
                return None
            column = SysTenant.id
            bound = int(value)
        statement = (
            select(SysTenant, SysTenantDatabase.db_basis)
            .outerjoin(
                SysTenantDatabase,
                (SysTenantDatabase.mid == SysTenant.id) & (SysTenantDatabase.deleted_at.is_(None)),
            )
            .where(column == bound, SysTenant.deleted_at.is_(None))
            .limit(1)
        )
        async with session_scope(self._registry, db_key=PLATFORM_DB_KEY, factory=self._session_factory) as session:
            row = (await session.execute(statement)).first()
        if row is None:
            return None
        tenant, db_basis = row
        return _snapshot(tenant, db_basis)

    async def _load_single_active(self) -> TenantSnapshot | None:
        """直查唯一启用租户（无启用租户返回 None；多个抛 80004）。

        Returns:
            TenantSnapshot | None: 唯一启用租户快照；无启用租户返回 None。

        Raises:
            MultipleActiveTenantsError: 多个启用租户。
        """
        async with session_scope(self._registry, db_key=PLATFORM_DB_KEY, factory=self._session_factory) as session:
            repository = TenantRegistryRepository(session)
            rows = await repository.active_rows()
            if not rows:
                return None
            if len(rows) > 1:
                raise MultipleActiveTenantsError("当前部署存在多个启用租户")
            basis = await repository.db_basis(int(rows[0].id))
        return _snapshot(rows[0], basis)

    async def _load_active_snapshots(self) -> ConcurrentStableList[TenantSnapshot]:
        """直查全部启用租户快照（含平台租户；主键升序）。

        Returns:
            ConcurrentStableList[TenantSnapshot]: 启用租户快照。
        """
        async with session_scope(self._registry, db_key=PLATFORM_DB_KEY, factory=self._session_factory) as session:
            repository = TenantRegistryRepository(session)
            rows = await repository.active_all()
            snapshots: ConcurrentStableList[TenantSnapshot] = ConcurrentStableList()
            for row in rows:
                basis = await repository.db_basis(int(row.id))
                snapshots.add(_snapshot(row, basis))
        return snapshots

    async def _load_active_contexts(self) -> ConcurrentStableList[TenantContext]:
        """无缓存时直查启用租户上下文清单。

        Returns:
            ConcurrentStableList[TenantContext]: 启用租户上下文。
        """
        snapshots = await self._load_active_snapshots()
        return ConcurrentStableList(to_tenant_context(snapshot) for snapshot in snapshots)

    async def _cache_delete(self, key: str) -> None:
        """删缓存（幂等）。

        Args:
            key: 缓存 key。
        """
        cache = self.cache
        if cache is not None:
            await cache.adelete(key)


def register_local_tenant_source() -> None:
    """向共享基座登记 `local` 实现（本服务模块导入时调用，幂等）。"""

    def _factory(
        *,
        settings: Settings,
        registry: EngineRegistry,
        cache: CacheRegion | None,
        session_factory: SessionFactory | None,
        metrics: BaseMetrics | None = None,
    ) -> LocalTenantSource:
        """构造本地租户源。"""
        return LocalTenantSource(
            registry,
            cache=cache,
            session_factory=session_factory,
            cache_ttl=settings.tenant.resolve_cache_ttl,
            metrics=metrics,
            options=CacheGuardOptions.from_settings(settings),
        )

    register_tenant_lookup(LOCAL_TENANT_SOURCE, _factory)


def _snapshot(row: SysTenant, db_basis: str | None = None) -> TenantSnapshot:
    """注册记录 → 快照（时间转 ISO 串，跨缓存实现序列化安全）。

    库名基取对照表 `db_basis`；缺对照行回落当前 `code` 并记 WARNING（仅过渡容错，不阻断）。
    """
    basis = db_basis or row.code
    if not db_basis:
        _LOGGER.warning("tenant_db_basis_missing", tenant_id=int(row.id), code=row.code)
    return TenantSnapshot(
        code=row.code,
        name=row.name,
        domain=row.domain,
        status=row.status,
        expire_at=row.expire_at.isoformat() if row.expire_at else None,
        tenant_id=int(row.id),
        db_basis=basis,
    )
