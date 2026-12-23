"""oauth 能力域：客户端令牌版本与撤销原语（02_01）。

- **键口径**：`bms:{tenant_id}:open:client:token_version:{client_id}`（租户位取租户主键雪花 id 字符串，
  符合《命名规范》`bms:{租户|global}:{域}:{业务键}`）；
- **语义**：客户端令牌版本为递增整数，访问令牌内嵌签发时的版本（02_02 落地）；令牌版本小于当前版本即失效；
- **TTL**：每次递增同时刷新 TTL 为访问令牌有效期（`open.access_token_ttl_seconds`），保证撤销前签发的
  令牌在自然过期前均处于被撤销判定窗口内；
- **失败语义**：Redis 未配置 / 命令异常一律抛 `RedisUnavailableError`（10012/503）fail-closed，
  不静默成功、不放行。
"""

from __future__ import annotations

from redis.asyncio import Redis as AsyncRedis

from bms_core.cache.base import build_cache_key
from bms_core.core.exceptions import RedisUnavailableError
from bms_core.redis.base import shared_async_client

__all__ = [
    "CLIENT_TOKEN_VERSION_BUSINESS_PREFIX",
    "CLIENT_TOKEN_VERSION_DOMAIN",
    "TOKEN_BLACKLIST_BUSINESS_PREFIX",
    "build_client_token_version_key",
    "build_token_blacklist_key",
    "bump_client_token_version",
    "read_client_token_version",
    "revoke_token_id",
    "token_id_revoked",
    "token_version_revoked",
]

CLIENT_TOKEN_VERSION_DOMAIN = "open"
"""客户端令牌版本键的业务域段。"""

CLIENT_TOKEN_VERSION_BUSINESS_PREFIX = "client:token_version"
"""客户端令牌版本键的业务键前缀。"""

TOKEN_BLACKLIST_BUSINESS_PREFIX = "token:revoked"
"""单令牌黑名单键的业务键前缀（`jti` 维度；TTL = 剩余有效期）。"""


def build_client_token_version_key(*, tenant_id: str, client_id: str) -> str:
    """构造客户端令牌版本键。

    Args:
        tenant_id: 租户主键（雪花 id 十进制字符串）。
        client_id: 客户端业务标识（`sys_client.client_id`）。

    Returns:
        str: `bms:{tenant_id}:open:client:token_version:{client_id}`。
    """
    return build_cache_key(
        tenant=tenant_id,
        domain=CLIENT_TOKEN_VERSION_DOMAIN,
        business_key=f"{CLIENT_TOKEN_VERSION_BUSINESS_PREFIX}:{client_id}",
    )


def _client_or_default(redis: AsyncRedis | None) -> AsyncRedis:
    """取调用方注入的客户端或进程共享异步客户端。

    Args:
        redis: 显式注入的异步客户端（None 取共享实例）。

    Returns:
        AsyncRedis: 异步 Redis 客户端。

    Raises:
        RedisUnavailableError: 共享客户端未启用 / 不可用（10012/503）。
    """
    if redis is not None:
        return redis
    return shared_async_client()


def _unavailable(message: str, exc: Exception | None = None) -> RedisUnavailableError:
    """构造 Redis 不可用异常（fail-closed）。

    Args:
        message: 中文错误说明。
        exc: 原始异常（可为 None）。

    Returns:
        RedisUnavailableError: 10012/503 异常实例。
    """
    if exc is None:
        return RedisUnavailableError(message)
    return RedisUnavailableError(message)


def _parse_version(raw: object, *, source: str) -> int:
    """解析令牌版本整数（空值 / 非法 / 负值一律 fail-closed）。

    Args:
        raw: Redis 返回的原始值。
        source: 读取来源说明（用于错误信息）。

    Returns:
        int: 非负令牌版本。

    Raises:
        RedisUnavailableError: 原始值非法（10012/503）。
    """
    if raw is None:
        return 0
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", "replace")
    elif isinstance(raw, str):
        text = raw
    elif isinstance(raw, int) and not isinstance(raw, bool):
        text = str(raw)
    else:
        raise _unavailable(f"客户端令牌版本{source}非法（类型异常）")
    try:
        version = int(text.strip())
    except ValueError as exc:
        raise _unavailable(f"客户端令牌版本{source}非法（非整数）", exc) from exc
    if version < 0:
        raise _unavailable(f"客户端令牌版本{source}非法（负数）")
    return version


async def bump_client_token_version(
    *,
    tenant_id: str,
    client_id: str,
    ttl_seconds: int,
    redis: AsyncRedis | None = None,
) -> int:
    """递增客户端令牌版本并刷新 TTL（撤销该客户端既有访问令牌）。

    Args:
        tenant_id: 租户主键（雪花 id 十进制字符串）。
        client_id: 客户端业务标识。
        ttl_seconds: 键有效期（秒；<=0 按 1 秒处理，防无 TTL 泄漏）。
        redis: 显式注入的异步客户端（None 取共享实例）。

    Returns:
        int: 递增后的客户端令牌版本（正整数）。

    Raises:
        RedisUnavailableError: Redis 未配置 / 命令异常 / 返回值非法（10012/503）。
    """
    key = build_client_token_version_key(tenant_id=tenant_id, client_id=client_id)
    seconds = max(1, int(ttl_seconds))
    try:
        client = _client_or_default(redis)
        pipe = client.pipeline(transaction=True)
        pipe.incr(key)
        pipe.expire(key, seconds)
        results = await pipe.execute()
    except RedisUnavailableError:
        raise
    except Exception as exc:
        raise _unavailable("客户端令牌版本递增失败（Redis 不可用）", exc) from exc
    raw = results[0] if results else None
    version = _parse_version(raw, source="递增结果")
    if version <= 0:
        raise _unavailable("客户端令牌版本递增结果非法")
    return version


async def read_client_token_version(
    *,
    tenant_id: str,
    client_id: str,
    redis: AsyncRedis | None = None,
) -> int:
    """读取客户端当前令牌版本（键缺失返回 0）。

    Args:
        tenant_id: 租户主键（雪花 id 十进制字符串）。
        client_id: 客户端业务标识。
        redis: 显式注入的异步客户端（None 取共享实例）。

    Returns:
        int: 当前令牌版本；键缺失为 0。

    Raises:
        RedisUnavailableError: Redis 未配置 / 命令异常 / 值非法（10012/503）。
    """
    key = build_client_token_version_key(tenant_id=tenant_id, client_id=client_id)
    try:
        client = _client_or_default(redis)
        raw = await client.get(key)
    except RedisUnavailableError:
        raise
    except Exception as exc:
        raise _unavailable("客户端令牌版本读取失败（Redis 不可用）", exc) from exc
    return _parse_version(raw, source="读取结果")


def token_version_revoked(token_version: int, current_version: int) -> bool:
    """判定令牌内嵌版本是否已被客户端当前版本撤销。

    Args:
        token_version: 访问令牌签发时内嵌的客户端令牌版本。
        current_version: 客户端当前令牌版本。

    Returns:
        bool: 令牌版本小于当前版本（已撤销）为 True。
    """
    return token_version < current_version


def build_token_blacklist_key(*, tenant_id: str, token_id: str) -> str:
    """构造单令牌黑名单键。

    Args:
        tenant_id: 租户主键（雪花 id 十进制字符串）。
        token_id: 令牌 id（JWT `jti`）。

    Returns:
        str: `bms:{tenant_id}:open:token:revoked:{token_id}`。
    """
    return build_cache_key(
        tenant=tenant_id,
        domain=CLIENT_TOKEN_VERSION_DOMAIN,
        business_key=f"{TOKEN_BLACKLIST_BUSINESS_PREFIX}:{token_id}",
    )


async def revoke_token_id(
    *,
    tenant_id: str,
    token_id: str,
    ttl_seconds: int,
    redis: AsyncRedis | None = None,
) -> None:
    """写入单令牌黑名单（TTL 对齐令牌剩余有效期，过期后自然失效）。

    Args:
        tenant_id: 租户主键（雪花 id 十进制字符串）。
        token_id: 令牌 id（JWT `jti`）。
        ttl_seconds: 键有效期（秒；<=0 按 1 秒处理，防无 TTL 泄漏）。
        redis: 显式注入的异步客户端（None 取共享实例）。

    Raises:
        RedisUnavailableError: Redis 未配置 / 命令异常（10012/503 fail-closed）。
    """
    key = build_token_blacklist_key(tenant_id=tenant_id, token_id=token_id)
    seconds = max(1, int(ttl_seconds))
    try:
        client = _client_or_default(redis)
        await client.set(key, "1", ex=seconds)
    except RedisUnavailableError:
        raise
    except Exception as exc:
        raise _unavailable("单令牌黑名单写入失败（Redis 不可用）", exc) from exc


async def token_id_revoked(
    *,
    tenant_id: str,
    token_id: str,
    redis: AsyncRedis | None = None,
) -> bool:
    """判定单令牌是否已撤销（任意非空值视为已撤销，fail-closed）。

    Args:
        tenant_id: 租户主键（雪花 id 十进制字符串）。
        token_id: 令牌 id（JWT `jti`）。
        redis: 显式注入的异步客户端（None 取共享实例）。

    Returns:
        bool: 黑名单键命中为 True（缺失 / 空值为 False）。

    Raises:
        RedisUnavailableError: Redis 未配置 / 命令异常（10012/503 fail-closed）。
    """
    key = build_token_blacklist_key(tenant_id=tenant_id, token_id=token_id)
    try:
        client = _client_or_default(redis)
        raw = await client.get(key)
    except RedisUnavailableError:
        raise
    except Exception as exc:
        raise _unavailable("单令牌黑名单读取失败（Redis 不可用）", exc) from exc
    if raw is None:
        return False
    if isinstance(raw, bytes):
        return bool(raw.strip())
    return bool(raw)
