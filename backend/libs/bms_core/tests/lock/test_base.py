"""分布式锁契约与持有上下文（Kiwi 2812）：key 口径 / 上下文获取释放 / 未取到即拒。

为什么钉住：`hold` 是业务侧唯一会用的入口——它在进入临界区前必须**拿不到就抛**（`10004` / 409），
不能「拿不到也放行」（那等于没有互斥，两个副本同时改同一资源），也不能「拿到后异常退出忘记释放」
（锁要等 TTL 才回收，后续请求全被阻塞）。这两条都只在上下文实现里，各实现类不重复写。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConcurrentConflictError
from bms_core.lock import base as lock_base
from bms_core.lock.base import (
    DEFAULT_LOCK_TTL,
    DEFAULT_WAIT,
    GLOBAL_LOCK_SCOPE,
    LOCK_KEY_PREFIX,
    BaseDistributedLock,
    build_lock_key,
    get_distributed_lock,
)
from bms_core.lock.memory import MemoryDistributedLock
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2812)


class TestKeyRules(UnitCase):
    """key 口径与常量。"""

    async def test_global_and_tenant_keys(self) -> None:
        """无租户位落 `global`，有租户位原样落。"""
        assert build_lock_key(tenant=None, resource="engine:create") == "bms:global:lock:engine:create"
        assert build_lock_key(tenant="t1", resource="ddl:sys_user") == "bms:t1:lock:ddl:sys_user"

    async def test_constants_and_contract_defaults(self) -> None:
        """前缀 / 全局位 / TTL / 等待缺省与契约键名就位。"""
        assert (LOCK_KEY_PREFIX, GLOBAL_LOCK_SCOPE) == ("bms", "global")
        assert (DEFAULT_LOCK_TTL, DEFAULT_WAIT) == (30, 0.0)
        assert (BaseDistributedLock.key, BaseDistributedLock.plugin_key) == ("distributed_lock", "distributed_lock")


class TestHold(UnitCase):
    """持有上下文：进入获取、退出释放、未取到即拒。"""

    async def test_holds_and_releases(self) -> None:
        """进入拿到令牌，退出后锁已释放（可再次获取）。"""
        lock = MemoryDistributedLock()

        async with lock.hold("k", ttl=5) as token:
            assert isinstance(token, str)
            assert token

        assert await lock.acquire("k") is not None

    async def test_rejects_when_not_acquired(self) -> None:
        """已被占用时立即抛 `10004`（临界区不执行）。"""
        lock = MemoryDistributedLock()
        assert await lock.acquire("k") is not None

        with pytest.raises(ConcurrentConflictError) as exc:
            async with lock.hold("k"):
                pass

        self.assert_error(exc.value, code=10004)
        assert exc.value.http_status == 409

    async def test_releases_on_exception_inside_block(self) -> None:
        """临界区内抛错也释放（不把锁留到 TTL 到期）。"""
        lock = MemoryDistributedLock()

        with pytest.raises(RuntimeError):
            async with lock.hold("k"):
                raise RuntimeError("boom")

        assert await lock.acquire("k") is not None


class TestProvider(UnitCase):
    """依赖注入提供者：按配置实现名解析。"""

    async def test_resolves_by_configured_provider(self) -> None:
        """解析参数含能力域键、配置实现名与契约版本。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableDict[str, object] = ConcurrentStableDict()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.set("args", (plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(lock_base, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_distributed_lock(cast("Any", request)) is sentinel
        assert calls.get("args") == (
            "distributed_lock",
            settings.distributed_lock.provider,
            BaseDistributedLock.contract_version,
        )
