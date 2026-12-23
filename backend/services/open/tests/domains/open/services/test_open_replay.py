"""开放接口入站防重放守卫测试（阶段十 03_01；Kiwi 3622）。

覆盖：
- `OpenReplayGuard.verify`：时间戳缺失 / 非整型 / 负数 / 超 300 秒边界 → 81108/409；边界 ±300 秒放行；
  nonce 缺失 / 过短 / 超长 / 含非法字符 → 81108/409；首次占用成功、nonce 键形态正确、TTL 600 秒、
  重复 nonce → 81108/409；不同 client 同 nonce 互不影响；
- Redis 不可用（未注入共享客户端 / 命令异常 / 预置 RedisUnavailableError）→ 10012/503 fail-closed。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import OpenReplayRejectedError, RedisUnavailableError
from bms_core.redis.base import clear_shared_redis_client
from bms_open.domains.open.services.open_replay import (
    OPEN_NONCE_TTL,
    OpenReplayGuard,
    build_open_nonce_key,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3622)

_NOW = 1_700_000_000
_TENANT = "1001"
_CLIENT = "bms_client_a"
_NONCE = "nonce_ABC-123.~_"


class _BrokenRedis:
    """读写即抛错的假 Redis。"""

    async def set(self, *args: Any, **kwargs: Any) -> Any:
        """写入即抛错。"""
        del args, kwargs
        raise OSError("redis down")


class _PreRaisedRedis:
    """直接抛 `RedisUnavailableError` 的假 Redis（覆盖透传分支）。"""

    async def set(self, *args: Any, **kwargs: Any) -> Any:
        """写入即抛标准不可用异常。"""
        del args, kwargs
        raise RedisUnavailableError("redis unavailable")


class _FakeAsyncRedis:
    """最小异步 Redis（只实现 guard 用到的 get / set NX EX / ttl）。"""

    def __init__(self) -> None:
        self.store: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        self.ttls: ConcurrentStableDict[str, int] = ConcurrentStableDict()

    async def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool:
        """SET NX EX 语义（已存在返回 False）。"""
        if nx and key in self.store:
            return False
        self.store[key] = value
        if ex is not None:
            self.ttls[key] = ex
        return True


async def _verify(
    guard: OpenReplayGuard,
    *,
    tenant_id: str = _TENANT,
    client_id: str = _CLIENT,
    timestamp: str | None = str(_NOW),
    nonce: str | None = _NONCE,
) -> None:
    """调用守卫校验（收窄参数默认值）。"""
    await guard.verify(tenant_id=tenant_id, client_id=client_id, timestamp=timestamp, nonce=nonce)


class TestReplayGuard(ServiceUnitCase):
    """防重放时间窗 / nonce 格式 / 去重 / 失败语义。"""

    async def test_valid_request_claims_nonce_with_expected_key_and_ttl(self) -> None:
        """合法请求写入 nonce 键（形态 + TTL 600）；同 nonce 重放 81108/409。"""
        client = _FakeAsyncRedis()
        guard = OpenReplayGuard(redis=cast("Any", client), now=lambda: _NOW)

        await _verify(guard)

        expected_key = build_open_nonce_key(tenant_id=_TENANT, client_id=_CLIENT, nonce=_NONCE)
        assert expected_key == f"bms:{_TENANT}:open:nonce:{_CLIENT}:{_NONCE}"
        assert dict(client.store) == {expected_key: "1"}
        assert client.ttls[expected_key] == OPEN_NONCE_TTL == 600

        with pytest.raises(OpenReplayRejectedError) as exc:
            await _verify(guard)
        self.assert_error(exc.value, code=81108)
        assert exc.value.http_status == 409

    async def test_different_client_same_nonce_independent(self) -> None:
        """不同客户端使用同一 nonce 互不影响（键含 client_id）。"""
        client = _FakeAsyncRedis()
        guard = OpenReplayGuard(redis=cast("Any", client), now=lambda: _NOW)

        await _verify(guard, client_id="client-a")
        await _verify(guard, client_id="client-b")

        assert len(client.store) == 2

    @pytest.mark.parametrize("timestamp", (None, "", "  ", "abc", "-1", "1.5", "+1700000000"))
    async def test_invalid_timestamp_rejected(self, timestamp: str | None) -> None:
        """时间戳缺失 / 非整型 / 负数 / 小数 → 81108/409。"""
        guard = OpenReplayGuard(redis=cast("Any", _FakeAsyncRedis()), now=lambda: _NOW)

        with pytest.raises(OpenReplayRejectedError) as exc:
            await _verify(guard, timestamp=timestamp)
        self.assert_error(exc.value, code=81108)
        assert exc.value.http_status == 409

    @pytest.mark.parametrize(("offset", "allowed"), ((0, True), (300, True), (-300, True), (301, False), (-301, False)))
    async def test_timestamp_window_boundaries(self, offset: int, allowed: bool) -> None:
        """时间窗 ±300 秒内放行、超出 1 秒拒绝。"""
        guard = OpenReplayGuard(redis=cast("Any", _FakeAsyncRedis()), now=lambda: _NOW)
        nonce = f"nonce-boundary-{offset}-{'ok' if allowed else 'no'}"

        if allowed:
            await _verify(guard, timestamp=str(_NOW + offset), nonce=nonce)
        else:
            with pytest.raises(OpenReplayRejectedError) as exc:
                await _verify(guard, timestamp=str(_NOW + offset), nonce=nonce)
            self.assert_error(exc.value, code=81108)
            assert exc.value.http_status == 409

    @pytest.mark.parametrize(
        "nonce",
        (None, "", "  ", "short", "a" * 129, "has space 12345", "colon:1234567", "中文nonce123456", "semi;1234567"),
    )
    async def test_invalid_nonce_rejected(self, nonce: str | None) -> None:
        """nonce 缺失 / 长度 8~128 之外 / 非法字符 → 81108/409。"""
        guard = OpenReplayGuard(redis=cast("Any", _FakeAsyncRedis()), now=lambda: _NOW)

        with pytest.raises(OpenReplayRejectedError) as exc:
            await _verify(guard, nonce=nonce)
        self.assert_error(exc.value, code=81108)
        assert exc.value.http_status == 409

    async def test_nonce_trim_and_limits_accepted(self) -> None:
        """nonce 去空白后恰好 8 位 / 128 位与允许字符集边界放行。"""
        guard = OpenReplayGuard(redis=cast("Any", _FakeAsyncRedis()), now=lambda: _NOW)

        await _verify(guard, nonce="  abcdefgh  ")
        await _verify(guard, nonce="A" * 128)

    async def test_redis_errors_fail_closed(self) -> None:
        """Redis 命令异常 → 10012/503；预置 RedisUnavailableError 透传；共享客户端不可用 → 10012。"""
        guard = OpenReplayGuard(redis=cast("Any", _BrokenRedis()), now=lambda: _NOW)
        with pytest.raises(RedisUnavailableError) as exc:
            await _verify(guard)
        self.assert_error(exc.value, code=10012)
        assert exc.value.http_status == 503

        guard_pre = OpenReplayGuard(redis=cast("Any", _PreRaisedRedis()), now=lambda: _NOW)
        with pytest.raises(RedisUnavailableError):
            await _verify(guard_pre)

        clear_shared_redis_client()
        guard_shared = OpenReplayGuard(now=lambda: _NOW)
        with pytest.raises(RedisUnavailableError):
            await _verify(guard_shared)
