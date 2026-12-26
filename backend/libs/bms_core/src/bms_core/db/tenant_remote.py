"""远程租户源：非租户服务经**租户注册只读契约**取数 + 服务侧缓存 + 版本键惰性比对（06_03）。

- 取数：`GET /api/v1/tenant-registry?code=…`（或 `?domain=…`，租户服务提供）；经 `service_client` 调用。
- 缓存：域 `tenant`（平台数据），载荷带**全局版本戳** `bms:global:tenant:version`；版本不符即重载
  （租户开通 / 停用 / 改名后由租户服务 INCR 版本键，即时生效）。
- 失败分支：未知租户 → `TenantNotFoundError`；停用 → 先**强制回收**该租户引擎（回调）再抛
  `TenantSuspendedError`；契约不可达 → `ServiceUnavailableError`（降级口径见详细设计 §5）；
  契约不可达且来源值不可作租户编码（如子域名）→ `TenantNotFoundError`（4xx，不冒泡 5xx，06_04）。
- 三段解析：网关注入的租户编码（可信边缘）由中间件写入请求态，本实现只负责「按编码 / 域名取注册快照」。
"""

from collections.abc import Awaitable, Callable, Mapping
from typing import cast

from bms_core.cache.base import CacheRegion
from bms_core.cache.readthrough import (
    CacheGuardOptions,
    CacheReadResult,
    CacheReadState,
    CacheReadThrough,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import (
    MultipleActiveTenantsError,
    ServiceUnavailableError,
    TenantNotFoundError,
    TenantSuspendedError,
)
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseFrameworkObject
from bms_core.core.plugin import resolve_plugin
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import SessionFactory
from bms_core.db.tenant import TenantContext, is_tenant_code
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
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse

__all__ = ["ACTIVE_TENANTS_PATH", "TENANT_REGISTRY_PATH", "RemoteTenantSource"]

TENANT_REGISTRY_PATH = "/api/v1/tenant-registry"
"""租户注册只读契约路径（租户服务提供）。"""

SINGLE_ACTIVE_PATH = "/api/v1/tenant-registry/active-single"
"""唯一启用租户只读契约路径（租户服务提供；免登录链路兜底）。"""

ACTIVE_TENANTS_PATH = "/api/v1/tenant-registry/active"
"""启用租户清单只读契约路径（租户服务提供；含平台租户、主键升序、不分页）。"""

_TENANT_SERVICE = "tenant"
"""契约提供方服务标识。"""

_UNAUTHORIZED = 403
_NOT_FOUND = 404

_LOGGER = get_logger("bms.tenant_remote")

REMOTE_TENANT_SOURCE = "remote"
"""远程租户源实现名（登记到共享基座装配点）。"""


class RemoteTenantSource(BaseFrameworkObject):
    """远程租户源：契约取数 + 缓存 + 版本键（实现 `TenantLookup` 契约）。"""

    def __init__(
        self,
        *,
        client: BaseServiceClient,
        service: str = _TENANT_SERVICE,
        cache: CacheRegion | None = None,
        cache_ttl: int = 60,
        release: Callable[[str], Awaitable[None]] | None = None,
        allow_fallback: bool = False,
        metrics: BaseMetrics | None = None,
        options: CacheGuardOptions | None = None,
    ) -> None:
        """初始化。

        Args:
            client: 服务间调用客户端（`service_client` 能力域）。
            service: 契约提供方服务标识。
            cache: 缓存 Region（None 表示不缓存、每次回源）。
            cache_ttl: 缓存 TTL（秒）。
            release: 停用租户的引擎回收回调（None 表示不回收；由应用装配注入）。
            allow_fallback: 契约不可达时是否按请求值构造兜底上下文（**仅开发 / 测试**，
                由装配方按 `[app].env` 与 `[tenant].allow_demo_fallback` 计算，生产为 False）。
            metrics: 可选指标器（读穿三防指标记录）。
            options: 读穿三防运行参数（缺省取内置默认值）。
        """
        self._client = client
        self._service = service
        self._cache = cache
        self._cache_ttl = cache_ttl
        self._release = release
        self._allow_fallback = allow_fallback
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
            ServiceUnavailableError: 契约不可达或响应非法。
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
            ServiceUnavailableError: 契约不可达或响应非法。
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
            ServiceUnavailableError: 契约不可达或响应非法。
        """
        return await self._resolve("id", tenant_id, readonly=readonly)

    async def single_active(self) -> TenantContext | None:
        """解析唯一启用租户（免登录链路无来源时兜底）。

        缓存键 `default:active`（版本键失效 + 读穿负缓存 / 互斥锁）；恰 1 个启用租户 →
        其上下文，0 个 → `None`。

        Returns:
            TenantContext | None: 唯一启用租户上下文；无启用租户返回 `None`。

        Raises:
            MultipleActiveTenantsError: ≥ 2 个启用租户（内部契约 80004 / 409）。
            ServiceUnavailableError: 契约不可达或响应非法。
        """
        snapshot = await self._resolve_single_active()
        if snapshot is None:
            return None
        if snapshot.status != ACTIVE_STATUS:
            if self._release is not None:
                await self._release(snapshot.db_basis or snapshot.code)
            raise TenantSuspendedError(f"租户已停用：{snapshot.code}")
        return to_tenant_context(snapshot)

    async def active_tenants(self) -> ConcurrentStableList[TenantContext]:
        """枚举启用租户（含平台租户；`status == active` 且未软删，主键升序）。

        消费组按租户装载、作业中心枚举租户等场景使用；缓存口径与单条解析一致
        （域 `tenant` + 全局版本戳，TTL 取 `[tenant].resolve_cache_ttl`；空清单按未命中
        负缓存短 TTL，调用方得到空列表）。

        Returns:
            ConcurrentStableList[TenantContext]: 启用租户上下文。

        Raises:
            ServiceUnavailableError: 契约不可达或响应非法；调用方决定是否保留旧集合。
        """
        key = snapshot_cache_key("default", "active-list")
        loader: Callable[[], Awaitable[object | None]] = self._load_active_list_payload
        rt = self._readthrough
        if rt is None:
            snapshots = await self._fetch_active_snapshots()
            return ConcurrentStableList(to_tenant_context(snapshot) for snapshot in snapshots)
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

    async def invalidate(
        self, code: str | None = None, *, domain: str | None = None, tenant_id: str | None = None
    ) -> None:
        """失效本地缓存（租户服务写路径亦可经版本键全局失效）。

        Args:
            code: 租户编码。
            domain: 子域名。
            tenant_id: 租户主键字符串。
        """
        if code:
            await self._cache_delete(snapshot_cache_key("code", code))
        if domain:
            await self._cache_delete(snapshot_cache_key("domain", domain))
        if tenant_id:
            await self._cache_delete(snapshot_cache_key("id", tenant_id))

    async def _resolve(self, kind: str, value: str, *, readonly: bool = False) -> TenantContext:
        """取数编排：读穿缓存（版本比对 / 负缓存 / 互斥锁）→ 契约回源 → 状态判定。

        Args:
            kind: `code` / `domain` / `id`。
            value: 查询值。
            readonly: 只读通道（`suspended` / `deleted` 不抛错、不回收引擎）。

        Returns:
            TenantContext: 租户上下文。

        Raises:
            TenantNotFoundError: 未知租户。
            TenantSuspendedError: 租户已停用（含引擎强制回收）。
            ServiceUnavailableError: 契约不可达或响应非法。
        """
        snapshot = await self._resolve_snapshot(kind, value)
        if snapshot is None:
            raise TenantNotFoundError(f"未知租户：{value}")
        if snapshot.status != ACTIVE_STATUS and not readonly:
            if self._release is not None:
                await self._release(snapshot.db_basis or snapshot.code)
            raise TenantSuspendedError(f"租户已停用：{snapshot.code}")
        return to_tenant_context(snapshot)

    async def _resolve_snapshot(self, kind: str, value: str) -> TenantSnapshot | None:
        """按编码 / 域名 / 主键取注册快照（未命中 / 未知返回 None）。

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
            return await self._load_snapshot(kind, value)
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
        """取唯一启用租户快照（0 个 / 未知返回 None）。

        Returns:
            TenantSnapshot | None: 快照；无启用租户返回 None。
        """
        key = snapshot_cache_key("default", "active")
        loader: Callable[[], Awaitable[object | None]] = self._load_single_active_payload
        rt = self._readthrough
        if rt is None:
            return await self._fetch_single_active()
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
        cache = cast("CacheRegion", self._cache)
        try:
            raw = await cache.aget(tenant_version_key())
        except Exception as exc:
            _LOGGER.warning("tenant_version_read_failed", error_type=type(exc).__name__)
            return 0
        return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0

    async def bump_version(self) -> int:
        """递增租户全局版本号（写路径变更后调用；各消费方按版本重载）。

        Returns:
            int: 递增后的版本号；无缓存（或缓存异常）返回 0。
        """
        cache = self._cache
        if cache is None:
            return 0
        try:
            return int(await cache.aincrease(tenant_version_key()))
        except Exception as exc:
            _LOGGER.warning("tenant_version_bump_failed", error_type=type(exc).__name__)
            return 0

    async def _fallback_value(
        self, result: CacheReadResult, *, loader: Callable[[], Awaitable[object | None]]
    ) -> object | None:
        """读穿结果遇等待超时跳过锁时，直接调用 loader 一次（不写缓存）。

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
        """回源注册快照并转缓存载荷（未找到返回 None）。

        Args:
            kind: `code` / `domain` / `id`。
            value: 查询值。

        Returns:
            object | None: 快照载荷；未知租户返回 None。
        """
        snapshot = await self._load_snapshot(kind, value)
        return None if snapshot is None else dict(snapshot.to_payload())

    async def _load_single_active_payload(self) -> object | None:
        """回源唯一启用租户快照载荷（无启用租户返回 None）。

        Returns:
            object | None: 快照载荷；无启用租户返回 None。
        """
        snapshot = await self._fetch_single_active()
        return None if snapshot is None else dict(snapshot.to_payload())

    async def _load_active_list_payload(self) -> object | None:
        """回源启用租户清单载荷（空清单返回 None 以写短 TTL 负缓存）。

        Returns:
            object | None: 清单载荷；空清单返回 None。
        """
        snapshots = await self._fetch_active_snapshots()
        if not len(snapshots):
            return None
        return {"items": [dict(snapshot.to_payload()) for snapshot in snapshots]}

    async def _load_snapshot(self, kind: str, value: str) -> TenantSnapshot | None:
        """经契约取快照并应用开发兜底策略（未知租户返回 None）。

        Args:
            kind: `code` / `domain` / `id`。
            value: 查询值。

        Returns:
            TenantSnapshot | None: 注册快照；未知租户返回 None。
        """
        try:
            return await self._fetch(kind, value)
        except ServiceUnavailableError as exc:
            if not self._allow_fallback:
                raise
            # 兜底只在来源值可作租户编码时构造上下文：域名等不可作编码的取值会派生出非法库名
            # （如 `bms_platform_demo.example.com`），必须按未命中返回 4xx 而非冒泡 5xx（06_04）。
            if kind != "code" or not is_tenant_code(value):
                raise TenantNotFoundError(f"租户注册契约不可达且来源值不可用作租户编码（{kind}）：{value}") from exc
            _LOGGER.warning("tenant_registry_contract_unavailable", kind=kind, value=value, error=repr(exc))
            return TenantSnapshot(code=value, name=value)

    async def _fetch(self, kind: str, value: str) -> TenantSnapshot | None:
        """经契约取注册快照（未知租户返回 None；状态码映射为业务异常）。

        Args:
            kind: `code` / `domain` / `id`。
            value: 查询值。

        Returns:
            TenantSnapshot | None: 注册快照；404 未知租户返回 None。

        Raises:
            TenantSuspendedError: 403（契约侧已按停用拒绝）。
            ServiceUnavailableError: 其余非 2xx 或响应体非法。
        """
        request = ServiceRequest(
            service=self._service,
            method="GET",
            path=TENANT_REGISTRY_PATH,
            query=ConcurrentStableFrozenDict({"tenant_id": value} if kind == "id" else {kind: value}),
        )
        response = await self._client.call(request)
        if response.status_code == _NOT_FOUND:
            return None
        if response.status_code == _UNAUTHORIZED:
            raise TenantSuspendedError(f"租户不可用：{value}")
        if not 200 <= response.status_code < 300:
            raise ServiceUnavailableError(f"租户注册契约调用失败（{response.status_code}）")
        payload = _payload_data(response)
        try:
            return TenantSnapshot.from_payload(payload)
        except KeyError as exc:
            raise ServiceUnavailableError(f"租户注册契约响应非法：{exc}") from exc

    async def _fetch_single_active(self) -> TenantSnapshot | None:
        """经契约取「唯一启用租户」快照（按业务码归一失败分支）。

        Returns:
            TenantSnapshot | None: 唯一启用租户快照；无启用租户（80001）返回 `None`。

        Raises:
            MultipleActiveTenantsError: 多启用租户（业务码 80004）。
            ServiceUnavailableError: 其余非 2xx / 响应体非法（含泛 404 等非业务码响应）。
        """
        request = ServiceRequest(service=self._service, method="GET", path=SINGLE_ACTIVE_PATH)
        response = await self._client.call(request)
        if 200 <= response.status_code < 300:
            payload = _payload_data(response)
            try:
                return TenantSnapshot.from_payload(payload)
            except KeyError as exc:
                raise ServiceUnavailableError(f"租户注册契约响应非法：{exc}") from exc
        code = _payload_code(response)
        if code == int(ErrorCode.TENANT_NOT_FOUND):
            return None
        if code == int(ErrorCode.TENANT_SCOPE_AMBIGUOUS):
            raise MultipleActiveTenantsError("多个启用租户，无法唯一解析")
        raise ServiceUnavailableError(f"租户注册契约调用失败（{response.status_code}）")

    async def _fetch_active_snapshots(self) -> ConcurrentStableList[TenantSnapshot]:
        """经契约取全部启用租户快照（`items` 数组；逐项宽松解析）。

        Returns:
            ConcurrentStableList[TenantSnapshot]: 启用租户快照（主键升序，由服务端保证）。

        Raises:
            ServiceUnavailableError: 非 2xx、响应体缺 `items` 或元素非法。
        """
        request = ServiceRequest(service=self._service, method="GET", path=ACTIVE_TENANTS_PATH)
        response = await self._client.call(request)
        if not 200 <= response.status_code < 300:
            raise ServiceUnavailableError(f"租户清单契约调用失败（{response.status_code}）")
        payload = _payload_data(response)
        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            raise ServiceUnavailableError("租户清单契约响应缺少 items 数组")
        snapshots: ConcurrentStableList[TenantSnapshot] = ConcurrentStableList()
        for item in cast("list[object]", raw_items):
            if not isinstance(item, Mapping):
                raise ServiceUnavailableError("租户清单契约响应元素不是对象")
            try:
                snapshots.add(TenantSnapshot.from_payload(ConcurrentStableDict(cast("Mapping[str, object]", item))))
            except KeyError as exc:
                raise ServiceUnavailableError(f"租户清单契约响应非法：{exc}") from exc
        return snapshots

    async def _cache_delete(self, key: str) -> None:
        """删缓存（幂等）。

        Args:
            key: 缓存 key。
        """
        cache = self._cache
        if cache is not None:
            await cache.adelete(key)


def register_remote_tenant_source() -> None:
    """登记 `remote` 租户源实现（模块导入即调用；装配点见 `application.py`）。"""

    def _factory(
        *,
        settings: Settings,
        registry: EngineRegistry,
        cache: CacheRegion | None,
        session_factory: SessionFactory | None,
        metrics: BaseMetrics | None = None,
    ) -> RemoteTenantSource:
        """构造远程租户源（服务客户端经插件解析；停用租户回收走引擎注册表）。"""
        del session_factory
        client = cast(
            "BaseServiceClient",
            resolve_plugin(
                "service_client",
                settings.service_client.provider,
                expected_version=BaseServiceClient.contract_version,
            ),
        )
        return RemoteTenantSource(
            client=client,
            cache=cache,
            cache_ttl=settings.tenant.resolve_cache_ttl,
            release=registry.release,
            allow_fallback=settings.app.env in ("dev", "test") and settings.tenant.allow_demo_fallback,
            metrics=metrics,
            options=CacheGuardOptions.from_settings(settings),
        )

    register_tenant_lookup(REMOTE_TENANT_SOURCE, _factory)


def _payload_data(response: ServiceResponse) -> ConcurrentStableDict[str, object]:
    """取统一响应包裹的 `data` 字段。

    Args:
        response: 契约响应。

    Returns:
        ConcurrentStableDict[str, object]: `data` 字典（缺失或非对象时抛 `ServiceUnavailableError`）。

    Raises:
        ServiceUnavailableError: 响应体非法。
    """
    raw = response.payload()
    body = cast("Mapping[str, object]", raw) if isinstance(raw, Mapping) else None
    data: object = body.get("data") if body is not None else None
    if not isinstance(data, Mapping):
        raise ServiceUnavailableError("租户注册契约响应缺少 data")
    return ConcurrentStableDict(cast("Mapping[str, object]", data))


def _payload_code(response: ServiceResponse) -> int | None:
    """取统一响应包裹的业务码（缺失 / 非整数返回 `None`）。

    Args:
        response: 契约响应。

    Returns:
        int | None: 业务码；缺失或非整数为 `None`。
    """
    raw = response.payload()
    body = cast("Mapping[str, object]", raw) if isinstance(raw, Mapping) else None
    code: object = body.get("code") if body is not None else None
    return int(code) if isinstance(code, int) else None


register_remote_tenant_source()
