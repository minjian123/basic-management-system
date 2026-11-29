"""限流契约与判定值对象（Kiwi 2820）：key 口径 / 规则与判定 / 强制放行。

为什么钉住：`require` 是接口层「一行接入」的唯一入口——它必须在超限时**抛 `10005` / 429**，
由全局处理器统一转响应；若它「返回判定让调用方自己判」，总有接口忘了判，限流就形同虚设。
`peek` 则相反：必须**不自增**读计数，否则「看一眼有没有超阈值」这个动作本身会把计数推上去。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.core.exceptions import RateLimitError
from bms_core.ratelimit import base as ratelimit_base
from bms_core.ratelimit.base import (
    DEFAULT_RATE_WINDOW,
    GLOBAL_RATE_SCOPE,
    RATE_KEY_PREFIX,
    RATE_LIMIT_DIMENSIONS,
    BaseRateLimiter,
    RateLimitDecision,
    RateLimitRule,
    build_rate_limit_key,
    get_rate_limiter,
)
from bms_core.ratelimit.memory import MemoryRateLimiter
from bms_core.ratelimit.null import NullRateLimiter
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2820)


class TestKeyRules(UnitCase):
    """key 口径与常量。"""

    async def test_global_and_tenant_keys(self) -> None:
        """无租户位落 `global`，有租户位原样落。"""
        assert build_rate_limit_key(dimension="ip", target="10.0.0.1") == "bms:global:rate:ip:10.0.0.1"
        assert build_rate_limit_key(dimension="client", target="app-1", tenant="t1") == "bms:t1:rate:client:app-1"

    async def test_constants_and_dimensions(self) -> None:
        """前缀 / 全局位 / 缺省窗口 / 三个维度就位（内部按 IP 与用户、开放接口按 client）。"""
        assert (RATE_KEY_PREFIX, GLOBAL_RATE_SCOPE) == ("bms", "global")
        assert DEFAULT_RATE_WINDOW == 60
        assert list(RATE_LIMIT_DIMENSIONS) == ["ip", "user", "client"]
        assert (BaseRateLimiter.key, BaseRateLimiter.plugin_key) == ("rate_limiter", "rate_limiter")


class TestValueObjects(UnitCase):
    """规则与判定值对象。"""

    async def test_rule_defaults_and_immutability(self) -> None:
        """窗口缺省 60 秒；规则是不可变值对象（改字段即拒）。"""
        rule = RateLimitRule(limit=5)

        assert (rule.limit, rule.window) == (5, DEFAULT_RATE_WINDOW)
        with pytest.raises(FrozenInstanceError):
            rule.limit = 1  # type: ignore[misc]

    async def test_decision_carries_header_fields(self) -> None:
        """判定结果带 `X-RateLimit-*` 三项回显字段。"""
        decision = RateLimitDecision(allowed=False, limit=10, remaining=0, reset_after=30)

        assert list(decision.COMMON_FIELDS) == ["allowed"]
        assert (decision.allowed, decision.limit, decision.remaining, decision.reset_after) == (False, 10, 0, 30)


class TestRequire(UnitCase):
    """强制放行：放行返回判定，超限抛 `10005`。"""

    async def test_passes_within_limit(self) -> None:
        """配额内直接返回判定（不抛错）。"""
        limiter = MemoryRateLimiter()

        decision = await limiter.require("k", RateLimitRule(limit=2))

        assert decision.allowed is True
        assert decision.remaining == 1

    async def test_raises_when_exceeded(self) -> None:
        """超出配额抛 `10005` / 429。"""
        limiter = MemoryRateLimiter()

        with pytest.raises(RateLimitError) as exc:
            await limiter.require("k", RateLimitRule(limit=0))

        self.assert_error(exc.value, code=10005)
        assert exc.value.http_status == 429


class TestDefaultsAndProvider(UnitCase):
    """缺省实现与依赖注入提供者。"""

    async def test_base_reset_and_peek_are_noops(self) -> None:
        """未覆写的 `reset` 为空操作、`peek` 恒 0（占位实现不计数）。"""
        limiter = NullRateLimiter()

        await limiter.reset("k")

        assert await limiter.peek("k") == 0

    async def test_resolves_by_configured_provider(self) -> None:
        """解析参数含能力域键、配置实现名与契约版本。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableDict[str, object] = ConcurrentStableDict()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.set("args", (plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(ratelimit_base, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_rate_limiter(cast("Any", request)) is sentinel
        assert calls.get("args") == ("rate_limiter", settings.rate_limiter.provider, BaseRateLimiter.contract_version)
