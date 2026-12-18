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
from typing import Any, cast

from bms_core.cache.base import CacheRegion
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
    tenant_version_key,
    to_tenant_context,
)
from bms_core.db.tenant_source import register_tenant_lookup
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
        """
        self._client = client
        self._service = service
        self._cache = cache
        self._cache_ttl = cache_ttl
        self._release = release
        self._allow_fallback = allow_fallback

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

        缓存键 `default:active`（版本键失效）；恰 1 个启用租户 → 其上下文，0 个 → `None`。

        Returns:
            TenantContext | None: 唯一启用租户上下文；无启用租户返回 `None`。

        Raises:
            MultipleActiveTenantsError: ≥ 2 个启用租户（内部契约 80004 / 409）。
            ServiceUnavailableError: 契约不可达或响应非法。
        """
        key = snapshot_cache_key("default", "active")
        snapshot = self._cache_get(key)
        if snapshot is None:
            snapshot = await self._fetch_single_active()
            if snapshot is None:
                return None
            self._cache_set(key, snapshot)
        if snapshot.status != ACTIVE_STATUS:
            if self._release is not None:
                await self._release(snapshot.db_basis or snapshot.code)
            raise TenantSuspendedError(f"租户已停用：{snapshot.code}")
        return to_tenant_context(snapshot)

    async def active_tenants(self) -> ConcurrentStableList[TenantContext]:
        """枚举启用租户（含平台租户；`status == active` 且未软删，主键升序）。

        消费组按租户装载、作业中心枚举租户等场景使用；缓存口径与单条解析一致
        （域 `tenant` + 全局版本戳，TTL 取 `[tenant].resolve_cache_ttl`）。

        Returns:
            ConcurrentStableList[TenantContext]: 启用租户上下文。

        Raises:
            ServiceUnavailableError: 契约不可达或响应非法；调用方决定是否保留旧集合。
        """
        key = snapshot_cache_key("default", "active-list")
        cached = self._cache_get_list(key)
        if cached is not None:
            return cached
        snapshots = await self._fetch_active_snapshots()
        self._cache_set_list(key, snapshots)
        return ConcurrentStableList(to_tenant_context(snapshot) for snapshot in snapshots)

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
            self._cache_delete(snapshot_cache_key("code", code))
        if domain:
            self._cache_delete(snapshot_cache_key("domain", domain))
        if tenant_id:
            self._cache_delete(snapshot_cache_key("id", tenant_id))

    async def _resolve(self, kind: str, value: str, *, readonly: bool = False) -> TenantContext:
        """取数编排：缓存（版本比对）→ 契约回源 → 回填 → 状态判定。

        Args:
            kind: `code` / `domain`。
            value: 查询值。
            readonly: 只读通道（`suspended` / `deleted` 不抛错、不回收引擎）。

        Returns:
            TenantContext: 租户上下文。

        Raises:
            TenantNotFoundError: 未知租户。
            TenantSuspendedError: 租户已停用（含引擎强制回收）。
            ServiceUnavailableError: 契约不可达或响应非法。
        """
        key = snapshot_cache_key(kind, value)
        snapshot = self._cache_get(key)
        if snapshot is None:
            try:
                snapshot = await self._fetch(kind, value)
            except ServiceUnavailableError as exc:
                if not self._allow_fallback:
                    raise
                # 兜底只在来源值可作租户编码时构造上下文：域名等不可作编码的取值会派生出非法库名
                # （如 `bms_platform_demo.example.com`），必须按未命中返回 4xx 而非冒泡 5xx（06_04）。
                if kind != "code" or not is_tenant_code(value):
                    raise TenantNotFoundError(f"租户注册契约不可达且来源值不可用作租户编码（{kind}）：{value}") from exc
                _LOGGER.warning("tenant_registry_contract_unavailable", kind=kind, value=value, error=repr(exc))
                snapshot = TenantSnapshot(code=value, name=value)
            else:
                self._cache_set(key, snapshot)
        if snapshot.status != ACTIVE_STATUS and not readonly:
            if self._release is not None:
                await self._release(snapshot.db_basis or snapshot.code)
            raise TenantSuspendedError(f"租户已停用：{snapshot.code}")
        return to_tenant_context(snapshot)

    async def _fetch(self, kind: str, value: str) -> TenantSnapshot:
        """经契约取注册快照（状态码映射为业务异常）。

        Args:
            kind: `code` / `domain`。
            value: 查询值。
            readonly: 只读通道（`suspended` / `deleted` 不抛错、不回收引擎）。

        Returns:
            TenantSnapshot: 注册快照。

        Raises:
            TenantNotFoundError: 404。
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
            raise TenantNotFoundError(f"未知租户：{value}")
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

    def _cache_get(self, key: str) -> TenantSnapshot | None:
        """读缓存（版本不符视为未命中）。

        Args:
            key: 缓存 key。

        Returns:
            TenantSnapshot | None: 快照；未命中 / 陈旧返回 None。
        """
        cache = self._cache
        if cache is None:
            return None
        raw = cache.get(key)
        if not isinstance(raw, Mapping):
            return None
        payload = cast("Mapping[str, object]", raw)
        version = payload.get("version")
        if not isinstance(version, int) or cache.is_stale(tenant_version_key(), version):
            return None
        try:
            return TenantSnapshot.from_payload(ConcurrentStableDict(payload))
        except KeyError:
            return None

    def _cache_set(self, key: str, snapshot: TenantSnapshot) -> None:
        """写缓存（附当前全局版本戳）。

        Args:
            key: 缓存 key。
            snapshot: 注册快照。
        """
        cache = self._cache
        if cache is None:
            return
        version = cache.get_global_version()
        cache.set(key, dict(snapshot.to_payload(version=version)), self._cache_ttl)

    def _cache_get_list(self, key: str) -> ConcurrentStableList[TenantContext] | None:
        """读租户清单缓存（版本不符 / 结构非法视为未命中）。

        Args:
            key: 缓存 key。

        Returns:
            ConcurrentStableList[TenantContext] | None: 租户上下文；未命中返回 None。
        """
        cache = self._cache
        if cache is None:
            return None
        raw = cache.get(key)
        if not isinstance(raw, Mapping):
            return None
        payload = cast("Mapping[str, object]", raw)
        version = payload.get("version")
        if not isinstance(version, int) or cache.is_stale(tenant_version_key(), version):
            return None
        items = payload.get("items")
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

    def _cache_set_list(self, key: str, snapshots: ConcurrentStableList[TenantSnapshot]) -> None:
        """写租户清单缓存（附当前全局版本戳）。

        Args:
            key: 缓存 key。
            snapshots: 启用租户快照。
        """
        cache = self._cache
        if cache is None:
            return
        version = cache.get_global_version()
        items: ConcurrentStableList[ConcurrentStableDict[str, Any]] = ConcurrentStableList(
            snapshot.to_payload() for snapshot in snapshots
        )
        cache.set(
            key,
            {"version": version, "items": [dict(item) for item in items]},
            self._cache_ttl,
        )

    def _cache_delete(self, key: str) -> None:
        """删缓存（幂等）。

        Args:
            key: 缓存 key。
        """
        cache = self._cache
        if cache is not None:
            cache.delete(key)


def register_remote_tenant_source() -> None:
    """登记 `remote` 租户源实现（模块导入即调用；装配点见 `application.py`）。"""

    def _factory(
        *,
        settings: Settings,
        registry: EngineRegistry,
        cache: CacheRegion | None,
        session_factory: SessionFactory | None,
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
