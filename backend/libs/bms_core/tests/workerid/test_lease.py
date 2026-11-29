"""WorkerId 装配与租约上下文（Kiwi 2742）：按配置选实现、就绪校验、两种上下文形态。

为什么钉住：非应用进程（异步 ops、作业 worker、同步脚本）靠这里拿号并保证退出时释放。三处口径：
① 选实现只认 `[worker_id].enabled` 与 `provider`（关闭 / 空 / `null` → 旁路，`redis` → 租约，其余即配置错）；
② 上下文必须「取号 → 就绪校验 → 释放」，异常路径同样释放（否则号被占死到 TTL 过期）；
③ 只用 Redis 实现时才准备共享客户端（旁路实现不该连 Redis）。

共享客户端由本用例显式登记为进程级假承载（`tests_support` 的既有承载，不新增夹具、不连外部服务）；
用例结束恢复原登记，保证跨用例隔离。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError
from bms_core.redis.base import (
    BaseRedisClient,
    clear_shared_redis_client,
    current_shared_redis_client,
    set_shared_redis_client,
)
from bms_core.testing.case import UnitCase
from bms_core.workerid.base import SOURCE_NONE, BaseWorkerIdRegistry
from bms_core.workerid.lease import (
    build_worker_id_registry,
    ensure_worker_id_ready,
    worker_id_lease,
    worker_id_lease_sync,
)
from bms_core.workerid.null import NullWorkerIdRegistry
from bms_core.workerid.redis import RedisWorkerIdRegistry
from tests_support.redis import FakeSharedRedisClient

pytestmark = pytest.mark.kiwi_id(2742)


def _settings(**worker_id: object) -> Settings:
    """构造配置（缺省 dev / 平台服务 / 启用 Redis 档）。

    Args:
        **worker_id: `[worker_id]` 段覆盖项。

    Returns:
        Settings: 应用配置。
    """
    section: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"enabled": True, "provider": "redis", "lease_ttl_seconds": 30, "probe_limit": 4}
    )
    section.update(worker_id)
    return Settings.model_validate(
        {
            "app": {"env": "dev", "service": "platform", "unit": "lease", "worker_id": 0},
            "redis": {"key_prefix": "bms-test"},
            "worker_id": dict(section),
        }
    )


class TestBuild(UnitCase):
    """按配置选实现。"""

    async def test_disabled_or_null_provider_uses_bypass(self) -> None:
        """关闭 / provider 为空 / `null` 三种都落旁路实现（不连 Redis）。"""
        assert isinstance(build_worker_id_registry(_settings(enabled=False)), NullWorkerIdRegistry)
        assert isinstance(build_worker_id_registry(_settings(provider="")), NullWorkerIdRegistry)
        assert isinstance(build_worker_id_registry(_settings(provider=" null ")), NullWorkerIdRegistry)

    async def test_redis_provider_uses_lease_registry(self) -> None:
        """`redis` 落租约实现。"""
        assert isinstance(build_worker_id_registry(_settings()), RedisWorkerIdRegistry)

    async def test_illegal_provider_is_rejected(self) -> None:
        """未支持的 provider 即配置错（不静默退化成旁路）。"""
        with pytest.raises(ConfigError, match="取值非法"):
            build_worker_id_registry(_settings(provider="ghost"))

    async def test_ready_check_delegates(self) -> None:
        """就绪校验直接委托端口（生产未取号即拒启）。"""
        registry = build_worker_id_registry(_settings(enabled=False))

        ensure_worker_id_ready(registry)

        self.monkeypatch.setenv("BMS_ENV", "prod")
        with pytest.raises(ConfigError):
            ensure_worker_id_ready(build_worker_id_registry(_settings(enabled=False)))


class TestLeaseContext(UnitCase):
    """两种上下文形态：异步与同步。"""

    async def setup_layer(self) -> None:
        """登记进程级假共享客户端（并记录原登记以便恢复）。"""
        await super().setup_layer()
        self._previous: BaseRedisClient | None = current_shared_redis_client()
        self._carrier = FakeSharedRedisClient(key_prefix="bms-test")
        set_shared_redis_client(self._carrier)

    async def cleanup_layer(self) -> None:
        """恢复原共享客户端登记（跨用例隔离）。"""
        clear_shared_redis_client()
        if self._previous is not None:
            set_shared_redis_client(self._previous)
        await super().cleanup_layer()

    async def test_async_lease_acquires_and_releases(self) -> None:
        """异步上下文：取号 → 就绪 → 退出释放（来源回到空）。"""
        async with worker_id_lease(_settings()) as registry:
            assert isinstance(registry, RedisWorkerIdRegistry)
            assert registry.source == "registry"
            assert registry.worker_id >= 1
            assert registry.key_name is not None

        assert registry.source == SOURCE_NONE
        assert registry.key_name is None

    async def test_sync_lease_acquires_and_releases(self) -> None:
        """同步上下文（同步 ops 入口）：同样取号并在退出时释放。"""
        with worker_id_lease_sync(_settings()) as registry:
            assert registry.worker_id >= 1
            assert registry.source == "registry"

        assert registry.source == SOURCE_NONE

    async def test_bypass_lease_needs_no_redis(self) -> None:
        """旁路实现不准备共享客户端（不连 Redis 也能跑）。"""
        clear_shared_redis_client()
        async with worker_id_lease(_settings(enabled=False)) as registry:
            assert isinstance(registry, BaseWorkerIdRegistry)
            assert registry.source == "config"
