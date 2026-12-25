"""缓存管理辅助能力（04_01）：前缀登记表与安全扫描 / 统计 / 删除 / 版本递增。

- **登记表代码固化**：11 个可重建缓存域白名单、13 个持久状态前缀硬拒绝、9 个热数据刷新域；
  配置只能收窄白名单 / 刷新域，持久状态前缀永不进入。
- **安全命令**：只用 `SCAN` 游标、`INFO memory`、`DBSIZE`、批量 `UNLINK` 与版本键 `INCR`，
  不使用 `KEYS` / `FLUSHDB` / 逐键 `MEMORY USAGE`。
- **统一客户端**：缺省经 `shared_async_client()` 取进程共享 Redis 客户端（fail-closed），
  测试可显式注入 fakeredis 异步客户端；本模块不注册插件端口、不新增配置键。
- **租户口径**：缓存 key 租户位统一取 `current_tenant_id_str()`（无主键回落 `global`），
  扫描 / 清理 / 刷新只作用于当前租户与 `global` 段，不触及其他租户键。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import cast

from redis.asyncio import Redis as AsyncRedis
from redis.exceptions import AuthenticationError, AuthorizationError, BusyLoadingError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from bms_core.cache.base import build_cache_key
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.exceptions import RedisUnavailableError
from bms_core.core.keyspace import runtime_key_prefix
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.tenant_registry import tenant_version_key
from bms_core.help.cache import content_version_key
from bms_core.menu.base import menu_version_key
from bms_core.permission.version import permission_version_key
from bms_core.redis.base import shared_async_client

__all__ = [
    "CACHE_PERSISTENT_PREFIXES",
    "CACHE_PREFIX_MAX_LENGTH",
    "CACHE_REFRESH_DOMAINS",
    "CACHE_SCAN_BATCH",
    "CACHE_STATS_SCAN_LIMIT",
    "CACHE_WHITELIST_DOMAINS",
    "CacheAdminClient",
    "CacheDeleteResult",
    "CacheDomainCount",
    "CacheMemoryStats",
    "CacheStatsSnapshot",
    "build_domain_version_keys",
    "classify_key_domain",
    "is_persistent_prefix",
    "is_redis_unavailable_error",
    "is_refresh_domain",
    "is_skipped_domain_key",
    "is_valid_cache_prefix",
    "is_whitelist_domain",
    "parse_config_tokens",
]

CACHE_WHITELIST_DOMAINS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "dict",
        "config",
        "i18n",
        "menu",
        "help",
        "tenant",
        "permission",
        "perm",
        "dashboard",
        "form",
        "generic",
    )
)
"""可清理缓存域白名单（全部可重建缓存类 key 前缀；顺序固定）。"""

CACHE_PERSISTENT_PREFIXES: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "sess",
        "token",
        "lock",
        "idem",
        "rate",
        "captcha",
        "files",
        "worker_id",
        "idpstate",
        "consistency",
        "event",
        "task",
        "open",
    )
)
"""持久状态类前缀硬拒绝登记表（93103；顺序固定）。"""

CACHE_REFRESH_DOMAINS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "dict",
        "config",
        "i18n",
        "menu",
        "help",
        "tenant",
        "permission",
        "dashboard",
        "form",
    )
)
"""热数据刷新域登记表（9 个；顺序固定）。"""

CACHE_STATS_SCAN_LIMIT = 10000
"""统计接口有界 SCAN 上限（达到即截断并标记 `truncated=true`）。"""

CACHE_SCAN_BATCH = 200
"""单次 SCAN `COUNT` 与单批 UNLINK 批量上限。"""

CACHE_PREFIX_MAX_LENGTH = 32
"""缓存域前缀最大长度（含在正则 `^[a-z][a-z0-9_]{0,31}$` 内）。"""

_PREFIX_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
"""缓存域前缀形态：小写字母开头、小写字母 / 数字 / 下划线、总长 ≤ 32。"""

_GLOBAL_SCOPE = "global"
"""全局作用域段（无租户维度的键）。"""

_VERSION_BUSINESS_KEY = "version"
"""通用版本计数器业务键。"""

_CONTENT_VERSION_BUSINESS_KEY = "content_version"
"""帮助内容版本计数器业务键。"""


@dataclass(frozen=True)
class CacheMemoryStats(BaseValueObject):
    """Redis `INFO memory` 内存统计（实例级）。"""

    used_memory_bytes: int
    """已用内存（字节）。"""

    used_memory_human: str
    """已用内存（人类可读）。"""

    maxmemory_bytes: int
    """最大内存配置（字节；0 表示未限制）。"""

    maxmemory_human: str
    """最大内存配置（人类可读）。"""

    maxmemory_policy: str
    """内存淘汰策略。"""


@dataclass(frozen=True)
class CacheDomainCount(BaseValueObject):
    """单个域名的 key 计数。"""

    domain: str
    """缓存域标识（缓存域 / 持久状态前缀 / 未知域）。"""

    key_count: int
    """该域命中的 key 数量。"""


@dataclass(frozen=True)
class CacheStatsSnapshot(BaseValueObject):
    """缓存统计快照（分布 + 实例级内存 / 总键数）。"""

    scanned_keys: int
    """有界 SCAN 扫描到的唯一键数。"""

    truncated: bool
    """是否因达到扫描上限而截断。"""

    total_keys: int
    """Redis `DBSIZE`（实例级总键数）。"""

    memory: CacheMemoryStats
    """实例级内存统计。"""

    domains: ConcurrentStableFrozenList[CacheDomainCount]
    """按域聚合计数（代码登记顺序 → 未知域字典序）。"""


@dataclass(frozen=True)
class CacheDeleteResult(BaseValueObject):
    """按前缀清理 / 刷新删键结果。"""

    scanned: int
    """扫描命中的键总数。"""

    deleted: int
    """实际删除的键数。"""

    skipped: int
    """因版本计数器 / 域内互斥锁而跳过的键数。"""

    failed: int
    """非连接类删除失败批次的键数。"""


def is_valid_cache_prefix(raw: str) -> bool:
    """校验缓存域前缀形态（小写字母开头、仅小写字母 / 数字 / 下划线、总长 ≤ 32）。

    Args:
        raw: 待校验前缀。

    Returns:
        bool: 合法为 True。
    """
    if not raw or len(raw) > CACHE_PREFIX_MAX_LENGTH:
        return False
    return _PREFIX_PATTERN.fullmatch(raw) is not None


def is_whitelist_domain(token: str) -> bool:
    """是否为代码登记的可清理缓存域。

    Args:
        token: 域前缀。

    Returns:
        bool: 命中白名单为 True。
    """
    return token in CACHE_WHITELIST_DOMAINS


def is_persistent_prefix(token: str) -> bool:
    """是否为持久状态类前缀（硬拒绝）。

    Args:
        token: 域前缀。

    Returns:
        bool: 命中持久状态登记表为 True。
    """
    return token in CACHE_PERSISTENT_PREFIXES


def is_refresh_domain(token: str) -> bool:
    """是否为已登记热数据刷新域。

    Args:
        token: 域前缀。

    Returns:
        bool: 命中刷新域登记表为 True。
    """
    return token in CACHE_REFRESH_DOMAINS


def parse_config_tokens(raw: str) -> ConcurrentStableList[str]:
    """解析逗号分隔配置为规范化令牌清单（去空白、小写、去空项、去重保序）。

    Args:
        raw: 配置原字符串（允许空串）。

    Returns:
        ConcurrentStableList[str]: 规范化令牌清单。
    """
    tokens: ConcurrentStableList[str] = ConcurrentStableList()
    for part in raw.split(","):
        token = part.strip().lower()
        if token and token not in tokens:
            tokens.add(token)
    return tokens


def _strip_key_prefix(key: str, *, key_prefix: str | None = None) -> str:
    """剥掉运行级键前缀。

    Args:
        key: 完整 Redis key。
        key_prefix: 显式键前缀（None 取 runtime_key_prefix()）。

    Returns:
        str: 去掉 `{前缀}:` 后的剩余部分。
    """
    prefix = key_prefix if key_prefix is not None else runtime_key_prefix()
    marker = f"{prefix}:"
    if key.startswith(marker):
        return key[len(marker) :]
    return key


def classify_key_domain(key: str, *, key_prefix: str | None = None) -> str:
    """从缓存 key 解析域标识（用于统计分布聚合）。

    - 标准形态 `{root}:{scope}:{domain}:{业务键...}` 取第 2 段（0 基）为域；
    - WorkerId 特殊形态 `{root}:{env}:{unit}:worker_id:v2:{id}` 识别为 `worker_id`；
    - 无法识别返回 `unknown`。

    Args:
        key: 完整 Redis key。
        key_prefix: 显式键前缀（None 取 runtime_key_prefix()）。

    Returns:
        str: 域标识。
    """
    rest = _strip_key_prefix(key, key_prefix=key_prefix)
    parts = rest.split(":")
    if len(parts) >= 4 and parts[2] == "worker_id":
        return "worker_id"
    if len(parts) >= 2 and parts[1]:
        return parts[1]
    if parts and parts[0]:
        return parts[0]
    return "unknown"


def is_skipped_domain_key(key: str, *, key_prefix: str | None = None) -> bool:
    """判定是否应在清理 / 刷新时跳过（版本计数器与域内互斥锁键）。

    Args:
        key: 完整 Redis key。
        key_prefix: 显式键前缀（None 取 runtime_key_prefix()）。

    Returns:
        bool: 需要跳过为 True。
    """
    rest = _strip_key_prefix(key, key_prefix=key_prefix)
    parts = rest.split(":")
    business = parts[2] if len(parts) >= 3 else ""
    if business in (_VERSION_BUSINESS_KEY, _CONTENT_VERSION_BUSINESS_KEY):
        return True
    return business == "lock" or business.startswith("lock:")


def is_redis_unavailable_error(exc: BaseException) -> bool:
    """判定异常是否属于 Redis 依赖不可用（映射 93104 而非清理 / 刷新失败）。

    Args:
        exc: 捕获的异常。

    Returns:
        bool: 属于依赖不可用为 True。
    """
    return isinstance(
        exc,
        (
            RedisUnavailableError,
            RedisConnectionError,
            RedisTimeoutError,
            AuthenticationError,
            AuthorizationError,
            BusyLoadingError,
            ConnectionError,
            TimeoutError,
            OSError,
        ),
    )


def build_domain_version_keys(domain: str, *, tenant: str | None) -> ConcurrentStableFrozenList[str]:
    """构造指定热数据刷新域的既有版本键清单（复用各域既有 key 构造器）。

    Args:
        domain: 刷新域标识。
        tenant: 当前租户标识（None 表示全局）。

    Returns:
        ConcurrentStableFrozenList[str]: 版本键清单（`menu` 为 menu + permission 双版本）。
    """
    if domain == "dict":
        return _single_key(build_cache_key(tenant=tenant, domain="dict", business_key=_VERSION_BUSINESS_KEY))
    if domain == "config":
        return _single_key(build_cache_key(tenant=tenant, domain="config", business_key=_VERSION_BUSINESS_KEY))
    if domain == "i18n":
        return _single_key(build_cache_key(tenant=tenant, domain="i18n", business_key=_VERSION_BUSINESS_KEY))
    if domain == "menu":
        return ConcurrentStableFrozenList((menu_version_key(), permission_version_key(tenant)))
    if domain == "help":
        return _single_key(content_version_key(tenant=tenant))
    if domain == "tenant":
        return _single_key(tenant_version_key())
    if domain == "permission":
        return _single_key(permission_version_key(tenant))
    if domain == "dashboard":
        return _single_key(build_cache_key(tenant=tenant, domain="dashboard", business_key=_VERSION_BUSINESS_KEY))
    if domain == "form":
        return _single_key(build_cache_key(tenant=tenant, domain="form", business_key=_VERSION_BUSINESS_KEY))
    return ConcurrentStableFrozenList(())


def _single_key(key: str) -> ConcurrentStableFrozenList[str]:
    """包装单键版本清单。

    Args:
        key: 版本键。

    Returns:
        ConcurrentStableFrozenList[str]: 单元素冻结清单。
    """
    return ConcurrentStableFrozenList((key,))


def _cursor_done(cursor: object) -> bool:
    """判定 SCAN 游标是否结束。

    Args:
        cursor: Redis 返回的游标。

    Returns:
        bool: 已结束为 True。
    """
    if isinstance(cursor, bytes):
        return cursor in (b"0", b"")
    if isinstance(cursor, str):
        return cursor == "0"
    return int(cast("int", cursor)) == 0


def _as_str(raw: object) -> str | None:
    """把 Redis 返回的键转为字符串（非法类型返回 None）。

    Args:
        raw: Redis 原始键。

    Returns:
        str | None: 字符串键；不可解析为 None。
    """
    if isinstance(raw, str):
        return raw
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return None


def _to_int(value: object) -> int:
    """把 INFO 字段转整数（失败回落 0）。

    Args:
        value: 原始值。

    Returns:
        int: 整数值。
    """
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except TypeError, ValueError:
        return 0


def _to_text(value: object) -> str:
    """把 INFO 字段转字符串（None 回落空串）。

    Args:
        value: 原始值。

    Returns:
        str: 文本值。
    """
    if value is None:
        return ""
    return str(value)


class CacheAdminClient(BaseFrameworkObject):
    """缓存管理 Redis 操作辅助客户端（统一共享客户端 / 安全命令）。"""

    def __init__(self, client: AsyncRedis | None = None, *, key_prefix: str | None = None) -> None:
        """初始化。

        Args:
            client: 异步 Redis 客户端（None 表示经共享客户端懒取）。
            key_prefix: 显式运行级键前缀（None 取 runtime_key_prefix()）。
        """
        self._client = client
        self._key_prefix = key_prefix

    def _redis(self) -> AsyncRedis:
        """取异步 Redis 客户端（显式注入优先，否则取共享实例）。

        Returns:
            AsyncRedis: 异步客户端实例。

        Raises:
            RedisUnavailableError: 共享客户端未启用 / 不可用。
        """
        if self._client is not None:
            return self._client
        return shared_async_client()

    def _prefix(self) -> str:
        """取当前运行级键前缀。

        Returns:
            str: 键前缀。
        """
        return self._key_prefix if self._key_prefix is not None else runtime_key_prefix()

    def _scopes(self, tenant: str | None) -> ConcurrentStableList[str]:
        """构造作用域清单（global + 当前租户，去重保序）。

        Args:
            tenant: 当前租户标识（None / global 只取 global）。

        Returns:
            ConcurrentStableList[str]: 作用域清单。
        """
        scopes: ConcurrentStableList[str] = ConcurrentStableList((_GLOBAL_SCOPE,))
        if tenant is not None and tenant != _GLOBAL_SCOPE:
            scopes.add(tenant)
        return scopes

    async def ping(self) -> None:
        """连通性预检（`PING`）。"""
        await self._redis().ping()  # pyright: ignore[reportUnknownMemberType]

    async def total_keys(self) -> int:
        """Redis 实例总键数（`DBSIZE`）。

        Returns:
            int: 总键数。
        """
        return int(await self._redis().dbsize())  # pyright: ignore[reportUnknownMemberType]

    async def memory_stats(self) -> CacheMemoryStats:
        """读取实例级内存统计（`INFO memory`）。

        Returns:
            CacheMemoryStats: 内存统计。
        """
        raw = await self._redis().info(section="memory")  # pyright: ignore[reportUnknownMemberType]
        data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for key, value in raw.items():
            data.set(str(key), value)
        return CacheMemoryStats(
            used_memory_bytes=_to_int(data.get("used_memory")),
            used_memory_human=_to_text(data.get("used_memory_human")),
            maxmemory_bytes=_to_int(data.get("maxmemory")),
            maxmemory_human=_to_text(data.get("maxmemory_human")),
            maxmemory_policy=_to_text(data.get("maxmemory_policy")),
        )

    async def stats(self, *, tenant: str | None, scan_limit: int = CACHE_STATS_SCAN_LIMIT) -> CacheStatsSnapshot:
        """统计当前租户 + global 键分布与实例级内存 / 总键数。

        Args:
            tenant: 当前租户标识（None 只扫描 global）。
            scan_limit: 有界扫描上限。

        Returns:
            CacheStatsSnapshot: 统计快照。
        """
        client = self._redis()
        memory = await self.memory_stats()
        total = int(await client.dbsize())  # pyright: ignore[reportUnknownMemberType]
        prefix = self._prefix()
        patterns: ConcurrentStableList[str] = ConcurrentStableList()
        for scope in self._scopes(tenant):
            patterns.add(f"{prefix}:{scope}:*")
        keys, truncated = await self._scan_keys(patterns, limit=scan_limit)
        counts: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        for key in keys:
            domain = classify_key_domain(key, key_prefix=prefix)
            counts.set(domain, counts.get(domain, 0) + 1)
        return CacheStatsSnapshot(
            scanned_keys=len(keys),
            truncated=truncated,
            total_keys=total,
            memory=memory,
            domains=_ordered_domain_counts(counts),
        )

    async def _scan_keys(
        self,
        patterns: ConcurrentStableList[str],
        *,
        limit: int | None,
    ) -> tuple[ConcurrentStableList[str], bool]:
        """按模式清单有界扫描唯一键。

        Args:
            patterns: MATCH 模式清单（互不重叠）。
            limit: 上限（None 表示不限）。

        Returns:
            tuple[ConcurrentStableList[str], bool]: （唯一键清单，是否截断）。
        """
        client = self._redis()
        collected: ConcurrentStableSet[str] = ConcurrentStableSet()
        for index, pattern in enumerate(patterns):
            cursor: object = 0
            while True:
                cursor, raw_keys = await client.scan(  # pyright: ignore[reportUnknownMemberType]
                    cursor=cursor,
                    match=pattern,
                    count=CACHE_SCAN_BATCH,
                )
                batch = cast("list[object]", raw_keys)
                for position, raw in enumerate(batch):
                    key = _as_str(raw)
                    if key is None:
                        continue
                    collected.add(key)
                    if limit is not None and len(collected) >= limit:
                        is_last = _cursor_done(cursor) and index == len(patterns) - 1 and position == len(batch) - 1
                        if not is_last:
                            return ConcurrentStableList(collected), True
                if _cursor_done(cursor):
                    break
        return ConcurrentStableList(collected), False

    async def clean_domain(self, domain: str, *, tenant: str | None) -> CacheDeleteResult:
        """按域清理当前租户 + global 键（跳过版本计数器与域内互斥锁）。

        Args:
            domain: 已校验的缓存域前缀。
            tenant: 当前租户标识（None 只扫描 global）。

        Returns:
            CacheDeleteResult: 扫描 / 删除 / 跳过 / 失败计数。
        """
        client = self._redis()
        prefix = self._prefix()
        patterns: ConcurrentStableList[str] = ConcurrentStableList()
        for scope in self._scopes(tenant):
            patterns.add(f"{prefix}:{scope}:{domain}:*")
        scanned = 0
        deleted = 0
        skipped = 0
        failed = 0
        for pattern in patterns:
            cursor: object = 0
            while True:
                cursor, raw_keys = await client.scan(  # pyright: ignore[reportUnknownMemberType]
                    cursor=cursor,
                    match=pattern,
                    count=CACHE_SCAN_BATCH,
                )
                keys: ConcurrentStableList[str] = ConcurrentStableList()
                for raw in cast("list[object]", raw_keys):
                    key = _as_str(raw)
                    if key is not None:
                        keys.add(key)
                scanned += len(keys)
                eligible: ConcurrentStableList[str] = ConcurrentStableList()
                for key in keys:
                    if is_skipped_domain_key(key, key_prefix=prefix):
                        skipped += 1
                    else:
                        eligible.add(key)
                if eligible:
                    try:
                        deleted += int(await client.unlink(*eligible))  # pyright: ignore[reportUnknownMemberType]
                    except Exception as exc:
                        if is_redis_unavailable_error(exc):
                            raise
                        failed += len(eligible)
                if _cursor_done(cursor):
                    break
        return CacheDeleteResult(scanned=scanned, deleted=deleted, skipped=skipped, failed=failed)

    async def bump_domain_version(self, domain: str, *, tenant: str | None) -> int:
        """递增指定刷新域的既有版本键（`INCR`）。

        Args:
            domain: 已登记热数据刷新域。
            tenant: 当前租户标识（None 表示全局）。

        Returns:
            int: 主版本号（首个键递增后的值；无版本键返回 0）。
        """
        keys = build_domain_version_keys(domain, tenant=tenant)
        if not keys:
            return 0
        client = self._redis()
        primary = 0
        for index, key in enumerate(keys):
            value = int(await client.incr(key))  # pyright: ignore[reportUnknownMemberType]
            if index == 0:
                primary = value
        return primary


def _ordered_domain_counts(counts: ConcurrentStableDict[str, int]) -> ConcurrentStableFrozenList[CacheDomainCount]:
    """按登记表顺序整理域计数（白名单 → 持久状态 → 未知域字典序）。

    Args:
        counts: 域 → 计数映射。

    Returns:
        ConcurrentStableFrozenList[CacheDomainCount]: 有序计数清单。
    """
    ordered: ConcurrentStableList[CacheDomainCount] = ConcurrentStableList()
    for domain in CACHE_WHITELIST_DOMAINS:
        count = counts.get(domain)
        if count:
            ordered.add(CacheDomainCount(domain=domain, key_count=count))
    for domain in CACHE_PERSISTENT_PREFIXES:
        count = counts.get(domain)
        if count:
            ordered.add(CacheDomainCount(domain=domain, key_count=count))
    known: ConcurrentStableSet[str] = ConcurrentStableSet(CACHE_WHITELIST_DOMAINS)
    known.update(CACHE_PERSISTENT_PREFIXES)
    unknown: ConcurrentStableList[str] = ConcurrentStableList()
    for domain in counts:
        if domain not in known:
            unknown.add(domain)
    for domain in sorted(unknown):
        ordered.add(CacheDomainCount(domain=domain, key_count=counts.get(domain, 0)))
    return ConcurrentStableFrozenList(ordered)
