"""开放接口服务：入站防重放（`X-Timestamp` 时间窗 + `X-Nonce` 随机串去重）。

- 时间窗固定沿用架构常量 `REPLAY_WINDOW = 300` 秒（服务器时间 ±5 分钟），不新增配置键；
- `X-Timestamp` 须为整型 Unix 秒；`X-Nonce` 去空白后 8~128 位可见 ASCII 安全字符（`[A-Za-z0-9._~-]`）；
  缺失 / 非法 / 超窗 / 重复统一 `OpenReplayRejectedError`（81108 / 409）；
- 去重键 `bms:{tenant_id}:open:nonce:{client_id}:{nonce}`，Redis `SET key "1" NX EX 600`（2×窗口，
  覆盖时间戳双向偏移）；Redis 不可用 fail-closed `RedisUnavailableError`（10012 / 503）；
- 不记录 nonce / 令牌明文。
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable

from redis.asyncio import Redis as AsyncRedis

from bms_core.cache.base import build_cache_key
from bms_core.core.exceptions import OpenReplayRejectedError, RedisUnavailableError
from bms_core.core.objects import BaseFrameworkObject
from bms_core.redis.base import shared_async_client
from bms_core.replay.base import NONCE_HEADER, REPLAY_WINDOW, TIMESTAMP_HEADER

__all__ = [
    "NONCE_HEADER",
    "NONCE_MAX_LENGTH",
    "NONCE_MIN_LENGTH",
    "OPEN_NONCE_TTL",
    "REPLAY_WINDOW",
    "TIMESTAMP_HEADER",
    "OpenReplayGuard",
    "build_open_nonce_key",
]

OPEN_NONCE_TTL = 600
"""nonce 去重键有效期（秒，= 2 × `REPLAY_WINDOW`，覆盖时间戳双向偏移的最长可重放窗口）。"""

NONCE_MIN_LENGTH = 8
"""`X-Nonce` 去空白后的最小长度。"""

NONCE_MAX_LENGTH = 128
"""`X-Nonce` 去空白后的最大长度。"""

_TIMESTAMP_PATTERN = re.compile(r"^[0-9]+$")
_NONCE_PATTERN = re.compile(r"^[A-Za-z0-9._~-]+$")


def build_open_nonce_key(*, tenant_id: str, client_id: str, nonce: str) -> str:
    """构造防重放 nonce 去重键。

    Args:
        tenant_id: 租户主键（雪花 id 十进制字符串）。
        client_id: 客户端业务标识。
        nonce: 请求随机串（已通过格式校验）。

    Returns:
        str: `bms:{tenant_id}:open:nonce:{client_id}:{nonce}`。
    """
    return build_cache_key(tenant=tenant_id, domain="open", business_key=f"nonce:{client_id}:{nonce}")


class OpenReplayGuard(BaseFrameworkObject):
    """开放接口入站防重放守卫（时间窗校验 + Redis SETNX nonce 去重，fail-closed）。"""

    def __init__(
        self,
        *,
        redis: AsyncRedis | None = None,
        now: Callable[[], int] | None = None,
    ) -> None:
        """初始化。

        Args:
            redis: 显式注入的异步客户端（None 取共享实例）。
            now: 服务器当前时间（Unix 秒）提供者（测试注入；None 取系统时间）。
        """
        self._redis = redis
        self._now = now

    async def verify(
        self,
        *,
        tenant_id: str,
        client_id: str,
        timestamp: str | None,
        nonce: str | None,
    ) -> None:
        """校验时间窗与 nonce 去重。

        Args:
            tenant_id: 租户主键（雪花 id 十进制字符串）。
            client_id: 客户端业务标识。
            timestamp: `X-Timestamp` 头原文（可为 None）。
            nonce: `X-Nonce` 头原文（可为 None）。

        Raises:
            OpenReplayRejectedError: 时间戳缺失 / 非法 / 超窗、nonce 缺失 / 非法或重复（81108 / 409）。
            RedisUnavailableError: Redis 未配置 / 命令异常（10012 / 503 fail-closed）。
        """
        current = int(time.time()) if self._now is None else int(self._now())
        parsed_timestamp = _parse_timestamp(timestamp)
        if abs(current - parsed_timestamp) > REPLAY_WINDOW:
            raise OpenReplayRejectedError("请求重放或时间戳超出有效窗口")
        clean_nonce = _parse_nonce(nonce)
        key = build_open_nonce_key(tenant_id=tenant_id, client_id=client_id, nonce=clean_nonce)
        try:
            client = self._redis if self._redis is not None else shared_async_client()
            claimed = await client.set(key, "1", nx=True, ex=OPEN_NONCE_TTL)
        except RedisUnavailableError:
            raise
        except Exception as exc:
            raise RedisUnavailableError("防重放去重失败：Redis 不可用", data={"op": "nonce_claim"}) from exc
        if not claimed:
            raise OpenReplayRejectedError("请求重放或时间戳超出有效窗口")


def _parse_timestamp(raw: str | None) -> int:
    """解析 `X-Timestamp`（必填、非负整型 Unix 秒）。

    Args:
        raw: 请求头原文（可为 None）。

    Returns:
        int: 时间戳（Unix 秒）。

    Raises:
        OpenReplayRejectedError: 缺失 / 非整型（81108 / 409）。
    """
    text = (raw or "").strip()
    if not text or not _TIMESTAMP_PATTERN.fullmatch(text):
        raise OpenReplayRejectedError("请求重放或时间戳超出有效窗口")
    return int(text)


def _parse_nonce(raw: str | None) -> str:
    """校验 `X-Nonce`（8~128 位安全字符）。

    Args:
        raw: 请求头原文（可为 None）。

    Returns:
        str: 去空白后的 nonce。

    Raises:
        OpenReplayRejectedError: 缺失 / 长度或字符非法（81108 / 409）。
    """
    text = (raw or "").strip()
    if not (NONCE_MIN_LENGTH <= len(text) <= NONCE_MAX_LENGTH) or not _NONCE_PATTERN.fullmatch(text):
        raise OpenReplayRejectedError("请求重放或时间戳超出有效窗口")
    return text
