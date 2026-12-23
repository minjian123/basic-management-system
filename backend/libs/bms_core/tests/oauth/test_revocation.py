"""客户端令牌撤销原语测试（阶段十 02_01；Kiwi 3619）。

覆盖 `bms_core.oauth.revocation`：
- 键形态 `bms:{tenant_id}:open:client:token_version:{client_id}`；
- `bump_client_token_version` 递增并刷新 TTL（`ttl_seconds <= 0` 按 1 秒）；
- `read_client_token_version` 缺失返回 0、非法值 fail-closed；
- `token_version_revoked` 边界；
- Redis 未配置 / 命令异常 / 非法返回统一 `RedisUnavailableError`（10012）。
"""

from __future__ import annotations

from typing import Any, cast

import fakeredis.aioredis
import pytest

from bms_core.core.exceptions import RedisUnavailableError
from bms_core.oauth import revocation as revocation_module
from bms_core.oauth.revocation import (
    CLIENT_TOKEN_VERSION_BUSINESS_PREFIX,
    CLIENT_TOKEN_VERSION_DOMAIN,
    build_client_token_version_key,
    bump_client_token_version,
    read_client_token_version,
    token_version_revoked,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3619)

_TENANT = "1001"
_CLIENT = "bms_demo_client"


def _fake_redis() -> Any:
    """构造进程内异步假 Redis（decode_responses=True）。"""
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


class _BrokenRedis:
    """命令即抛错的假客户端（验证 fail-closed 转换）。"""

    def __init__(self, *, error: Exception) -> None:
        self._error = error

    def pipeline(self, *, transaction: bool = True) -> Any:
        """返回自身（管道即抛错）。"""
        del transaction
        return self

    def incr(self, key: str) -> Any:
        """占位（不执行）。"""
        del key
        return self

    def expire(self, key: str, seconds: int) -> Any:
        """占位（不执行）。"""
        del key, seconds
        return self

    async def execute(self) -> Any:
        """抛预置异常。"""
        raise self._error

    async def get(self, key: str) -> Any:
        """抛预置异常。"""
        del key
        raise self._error


class _EmptyPipelineRedis(_BrokenRedis):
    """管道返回空结果的假客户端（覆盖非法递增结果分支）。"""

    async def execute(self) -> Any:
        """返回空结果。"""
        return []


class _ScalarRedis:
    """按预置值返回 `get` 结果的假客户端（覆盖非法值分支）。"""

    def __init__(self, raw: object) -> None:
        self._raw = raw

    async def get(self, key: str) -> Any:
        """返回预置原始值。"""
        del key
        return self._raw


class TestKeyAndJudgement(UnitCase):
    """键形态与版本判定。"""

    def test_key_shape(self) -> None:
        """键符合 `bms:{tenant}:open:client:token_version:{client_id}`。"""
        assert CLIENT_TOKEN_VERSION_DOMAIN == "open"
        assert CLIENT_TOKEN_VERSION_BUSINESS_PREFIX == "client:token_version"
        assert (
            build_client_token_version_key(tenant_id=_TENANT, client_id=_CLIENT)
            == f"bms:{_TENANT}:open:client:token_version:{_CLIENT}"
        )

    def test_token_version_revoked_boundary(self) -> None:
        """令牌版本小于当前版本即已撤销（等于当前版本仍有效）。"""
        assert token_version_revoked(0, 1) is True
        assert token_version_revoked(1, 1) is False
        assert token_version_revoked(2, 1) is False


class TestBumpAndRead(UnitCase):
    """递增 / 读取 / TTL 与失败分支。"""

    async def test_bump_increments_and_sets_ttl(self) -> None:
        """递增返回新版本且写入 TTL（对齐访问令牌有效期）。"""
        redis = _fake_redis()
        try:
            first = await bump_client_token_version(tenant_id=_TENANT, client_id=_CLIENT, ttl_seconds=3600, redis=redis)
            second = await bump_client_token_version(
                tenant_id=_TENANT, client_id=_CLIENT, ttl_seconds=3600, redis=redis
            )
            key = build_client_token_version_key(tenant_id=_TENANT, client_id=_CLIENT)
            ttl = await redis.ttl(key)

            assert (first, second) == (1, 2)
            assert 0 < int(ttl) <= 3600
            assert await read_client_token_version(tenant_id=_TENANT, client_id=_CLIENT, redis=redis) == 2
        finally:
            await redis.aclose()

    async def test_bump_non_positive_ttl_uses_one_second(self) -> None:
        """`ttl_seconds <= 0` 按 1 秒处理，防无 TTL 泄漏。"""
        redis = _fake_redis()
        try:
            version = await bump_client_token_version(tenant_id=_TENANT, client_id=_CLIENT, ttl_seconds=0, redis=redis)
            key = build_client_token_version_key(tenant_id=_TENANT, client_id=_CLIENT)

            assert version == 1
            assert int(await redis.ttl(key)) == 1
        finally:
            await redis.aclose()

    async def test_read_missing_returns_zero(self) -> None:
        """键缺失返回 0。"""
        redis = _fake_redis()
        try:
            assert await read_client_token_version(tenant_id=_TENANT, client_id="absent", redis=redis) == 0
        finally:
            await redis.aclose()

    async def test_parse_bytes_and_int_values(self) -> None:
        """读取兼容 bytes / int 原始值（decode_responses=False 场景）。"""
        assert (
            await read_client_token_version(tenant_id=_TENANT, client_id=_CLIENT, redis=cast("Any", _ScalarRedis(b"3")))
            == 3
        )
        assert (
            await read_client_token_version(tenant_id=_TENANT, client_id=_CLIENT, redis=cast("Any", _ScalarRedis(4)))
            == 4
        )

    @pytest.mark.parametrize("raw", ["abc", "-1", ["x"], {"x": 1}, "  "])
    async def test_read_invalid_values_fail_closed(self, raw: object) -> None:
        """非法值（非整数 / 负数 / 类型异常）统一 10012 fail-closed。"""
        with pytest.raises(RedisUnavailableError) as exc:
            await read_client_token_version(tenant_id=_TENANT, client_id=_CLIENT, redis=cast("Any", _ScalarRedis(raw)))

        self.assert_error(exc.value, code=10012)

    async def test_bump_redis_error_fail_closed(self) -> None:
        """管道命令异常统一转 10012（不静默成功）。"""
        with pytest.raises(RedisUnavailableError) as exc:
            await bump_client_token_version(
                tenant_id=_TENANT,
                client_id=_CLIENT,
                ttl_seconds=60,
                redis=cast("Any", _BrokenRedis(error=RuntimeError("boom"))),
            )

        self.assert_error(exc.value, code=10012)

    async def test_bump_empty_result_fail_closed(self) -> None:
        """管道返回空结果 / 非正版本按非法结果 fail-closed。"""
        with pytest.raises(RedisUnavailableError) as exc:
            await bump_client_token_version(
                tenant_id=_TENANT,
                client_id=_CLIENT,
                ttl_seconds=60,
                redis=cast("Any", _EmptyPipelineRedis(error=RuntimeError("unused"))),
            )

        self.assert_error(exc.value, code=10012)

    async def test_bump_non_positive_result_fail_closed(self) -> None:
        """递增结果为 0 / 非法类型统一 10012。"""

        class _ZeroPipeline(_BrokenRedis):
            async def execute(self) -> Any:
                return [0, True]

        with pytest.raises(RedisUnavailableError) as exc:
            await bump_client_token_version(
                tenant_id=_TENANT,
                client_id=_CLIENT,
                ttl_seconds=60,
                redis=cast("Any", _ZeroPipeline(error=RuntimeError("unused"))),
            )

        self.assert_error(exc.value, code=10012)

    async def test_read_redis_error_fail_closed(self) -> None:
        """读取命令异常统一转 10012。"""
        with pytest.raises(RedisUnavailableError) as exc:
            await read_client_token_version(
                tenant_id=_TENANT,
                client_id=_CLIENT,
                redis=cast("Any", _BrokenRedis(error=OSError("down"))),
            )

        self.assert_error(exc.value, code=10012)

    async def test_unconfigured_shared_client_fail_closed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """未注入客户端且共享客户端不可用时 fail-closed（10012）。"""

        def _raise() -> Any:
            raise RedisUnavailableError("共享 Redis 未配置")

        monkeypatch.setattr(revocation_module, "shared_async_client", _raise)
        with pytest.raises(RedisUnavailableError) as exc:
            await read_client_token_version(tenant_id=_TENANT, client_id=_CLIENT)

        self.assert_error(exc.value, code=10012)
        with pytest.raises(RedisUnavailableError) as bump_exc:
            await bump_client_token_version(tenant_id=_TENANT, client_id=_CLIENT, ttl_seconds=60)

        self.assert_error(bump_exc.value, code=10012)
