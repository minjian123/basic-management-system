"""缓存能力域：Region 分域基座契约（真实实现 → 阶段六 通用能力回补）。"""

from abc import ABC, abstractmethod
from threading import Lock
from time import monotonic
from typing import cast

from fastapi import Request

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.core.keyspace import runtime_key_prefix
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION, NULL_PLUGIN_NAME, BasePluggable, resolve_plugin

CACHE_KEY_PREFIX = "bms"
GLOBAL_TENANT = "global"

_PROCESS_LOCK_GUARD = Lock()
"""默认进程内锁表的初始化 / 读改守护锁（仅本模块使用）。"""

_PROCESS_LOCK_ATTR = "_process_lock_table"
"""实例上进程内锁表的存放属性名（懒初始化，不改子类 `__init__`）。"""


def build_cache_key(*, tenant: str | None, domain: str, business_key: str) -> str:
    """构建缓存 key（规范 `{前缀}:{租户|global}:{域}:{业务键}`）。

    Args:
        tenant: 租户标识；None 表示全局（`global`）。
        domain: 业务域简称。
        business_key: 业务键。

    Returns:
        str: 缓存 key。
    """
    return f"{runtime_key_prefix()}:{tenant or GLOBAL_TENANT}:{domain}:{business_key}"


class CacheRegion(BasePluggable, ABC):
    """缓存 Region 分域基座契约：key 规范、TTL、全局版本号惰性比对。

    - 全 key 带 TTL；三防（穿透 / 击穿 / 雪崩）在基座统一。
    - 真实读写接 dogpile.cache Region（回补通用能力阶段）。
    """

    key: str = "cache"
    plugin_key: str = "cache"
    plugin_name: str = NULL_PLUGIN_NAME
    contract_version: str = DEFAULT_CONTRACT_VERSION
    default_ttl: int = 300

    @property
    @abstractmethod
    def domain(self) -> str:
        """业务域简称（用于 key 分域）。"""

    @abstractmethod
    def get(self, key: str) -> object | None:
        """读缓存；不存在返回 None。"""

    @abstractmethod
    def set(self, key: str, value: object, ttl: int | None = None) -> None:
        """写缓存（`ttl` 为空用 `default_ttl`）。"""

    @abstractmethod
    def delete(self, key: str) -> bool:
        """删缓存；不存在返回 False。"""

    @abstractmethod
    def get_global_version(self) -> int:
        """取全局版本号（跨实例一致性判定）。"""

    def build_key(self, business_key: str, *, tenant: str | None = None) -> str:
        """按域与租户拼缓存 key。

        Args:
            business_key: 业务键。
            tenant: 租户标识；None 为全局。

        Returns:
            str: 缓存 key。
        """
        return build_cache_key(tenant=tenant, domain=self.domain, business_key=business_key)

    def is_stale(self, key: str, version: int) -> bool:
        """版本陈旧判定（派生）：与当前全局版本号不一致即陈旧。

        Args:
            key: 缓存 key（预留：分层失效回补后使用）。
            version: 记录时捕获的版本号。

        Returns:
            bool: 陈旧为 True。
        """
        return version != self.get_global_version()

    async def aget(self, key: str) -> object | None:
        """读缓存（异步默认实现：委托同步 `get`；Redis Region 覆写为真异步）。

        Args:
            key: 缓存 key。

        Returns:
            object | None: 缓存值；未命中返回 None。
        """
        return self.get(key)

    async def aset(self, key: str, value: object, ttl: int | None = None) -> None:
        """写缓存（异步默认实现：委托同步 `set`；Redis Region 覆写为真异步）。

        Args:
            key: 缓存 key。
            value: 缓存值。
            ttl: 有效期（秒）；None 用 `default_ttl`。
        """
        self.set(key, value, ttl)

    async def adelete(self, key: str) -> bool:
        """删缓存（异步默认实现：委托同步 `delete`；Redis Region 覆写为真异步）。

        Args:
            key: 缓存 key。

        Returns:
            bool: 删到为 True。
        """
        return self.delete(key)

    async def aincrease(self, key: str) -> int:
        """原子自增（异步默认实现：读改写；Redis Region 覆写为原子 `INCR`）。

        版本号键**不设过期**（`ttl=0`），避免计数器到期回退导致旧键被复用。

        Args:
            key: 计数器 key。

        Returns:
            int: 自增后的值。
        """
        current = self.get(key)
        value = current + 1 if isinstance(current, int) else 1
        self.set(key, value, 0)
        return value

    async def aacquire_refill_lock(self, key: str, token: str, ttl: int) -> bool:
        """获取回源互斥锁（默认进程内实现：令牌表 + TTL 惰性过期）。

        仅用于缓存击穿防护的同进程降级（非跨实例正确性锁）；Redis 场景由
        `RedisCacheRegion` 覆写委托统一客户端 `SET NX EX`（`asetnx`）。

        Args:
            key: 锁键。
            token: 持有者令牌（释放时比对）。
            ttl: 锁有效期（秒，最小按 1 处理）。

        Returns:
            bool: 获锁为 True；已被未过期持有者占用为 False。
        """
        table = _process_lock_table(self)
        now = monotonic()
        seconds = max(1, ttl)
        with _PROCESS_LOCK_GUARD:
            current = table.get(key)
            if current is not None and current[1] > now:
                return False
            table.set(key, (token, now + seconds))
            return True

    async def arelease_refill_lock(self, key: str, token: str) -> bool:
        """释放回源互斥锁（默认进程内实现：按令牌比对释放）。

        Args:
            key: 锁键。
            token: 持有者令牌。

        Returns:
            bool: 释放到为 True；不存在 / 令牌不符返回 False。
        """
        table = _process_lock_table(self)
        with _PROCESS_LOCK_GUARD:
            current = table.get(key)
            if current is None or current[0] != token:
                return False
            table.delete(key)
            return True

    async def aset_exact(self, key: str, value: object, ttl: int) -> None:
        """按精确 TTL 写缓存（不做额外抖动；默认委托 `aset`）。

        供统一读穿辅助在自行计算抖动后写入；`RedisCacheRegion` 覆写为原样 TTL，
        避免叠加既有 `set/aset` 的固定抖动。

        Args:
            key: 缓存 key。
            value: 缓存值。
            ttl: 有效期（秒）。
        """
        await self.aset(key, value, ttl)


def _process_lock_table(region: CacheRegion) -> ConcurrentStableDict[str, tuple[str, float]]:
    """取 Region 实例的进程内锁表（懒建、按实例隔离，不依赖子类 `__init__`）。

    Args:
        region: 缓存 Region 实例。

    Returns:
        ConcurrentStableDict[str, tuple[str, float]]: `key → (token, 过期时刻)`。
    """
    existing = getattr(region, _PROCESS_LOCK_ATTR, None)
    if isinstance(existing, ConcurrentStableDict):
        return cast("ConcurrentStableDict[str, tuple[str, float]]", existing)
    with _PROCESS_LOCK_GUARD:
        existing = getattr(region, _PROCESS_LOCK_ATTR, None)
        if isinstance(existing, ConcurrentStableDict):
            return cast("ConcurrentStableDict[str, tuple[str, float]]", existing)
        created: ConcurrentStableDict[str, tuple[str, float]] = ConcurrentStableDict()
        setattr(region, _PROCESS_LOCK_ATTR, created)
        return created


def get_cache_region(request: Request) -> CacheRegion:
    """依赖注入提供者（应用级单例；公共依赖经 `app/api/deps.py` 统一导出）。

    Args:
        request: 应用请求（取装配 settings）。

    Returns:
        CacheRegion: 应用装配的缓存 Region 实例。
    """
    settings = cast("Settings", request.app.state.settings)
    assembled = getattr(request.app.state, "cache", None)
    if isinstance(assembled, CacheRegion):
        return assembled
    return cast(
        "CacheRegion",
        resolve_plugin(
            "cache",
            settings.cache.provider,
            expected_version=CacheRegion.contract_version,
        ),
    )
