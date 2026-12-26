"""限流复核与降级指标告警及矩阵走查（Kiwi 3662）：限流覆盖簿关键入口超限与阈值读取。

为什么钉住：本轮确认不引入 slowapi、不改默认阈值 / 窗口语义，必须钉住现有 10005 / 429 拒绝语义与
各域阈值读取来源（配置节 / 代码常量 / 系统参数默认）不被观测改造带偏；覆盖簿中已接入入口的阈值
读取与默认配置不回退。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportAttributeAccessIssue=false

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, cast

import fakeredis.aioredis
import pytest

from bms_core.config.open_config import OpenConfig
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import RateLimitError
from bms_core.ratelimit.base import DEFAULT_RATE_WINDOW, RateLimitRule, build_rate_limit_key
from bms_core.ratelimit.memory import MemoryRateLimiter
from bms_core.ratelimit.redis import RedisRateLimiter
from bms_core.testing.case import UnitCase
from bms_core.transfer.export_limits import ExportLimits
from bms_core.transfer.limits import ImportLimits

pytestmark = pytest.mark.kiwi_id(3662)

_BACKEND_ROOT = Path(__file__).resolve().parents[4]
"""`bms/backend` 根（读取 `config.toml` 基线用）。"""


class _MapSource:
    """系统参数源替身：返回给定映射（用于验证阈值读取与回落）。"""

    def __init__(self, values: ConcurrentStableDict[str, str]) -> None:
        self._values = values

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """按请求键返回存在的值。"""
        result: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for key in keys:
            if key in self._values:
                result.set(key, self._values.get(key, ""))
        return result


class TestRateLimitWalkthrough(UnitCase):
    """限流覆盖簿关键口径：键空间 / 超限语义 / 阈值读取 / 默认未变。"""

    async def test_key_space_and_default_window(self) -> None:
        """限流键租户位 / 全局位与默认窗口口径不变。"""
        assert DEFAULT_RATE_WINDOW == 60
        assert build_rate_limit_key(dimension="ip", target="10.0.0.1") == "bms:global:rate:ip:10.0.0.1"
        assert build_rate_limit_key(dimension="account", target="alice", tenant="t1") == "bms:t1:rate:account:alice"
        assert build_rate_limit_key(dimension="client", target="app-1", tenant="t1") == "bms:t1:rate:client:app-1"
        assert build_rate_limit_key(dimension="service", target="platform") == "bms:global:rate:service:platform"

    async def test_require_over_limit_is_10005_429_memory_and_redis(self) -> None:
        """内存与 Redis 固定窗口 `require` 超限均抛 10005 / 429，不改变拒绝语义。"""
        rule = RateLimitRule(limit=1, window=60)
        memory = MemoryRateLimiter()
        await memory.require("bms:t1:rate:ip:10.0.0.1", rule)
        with pytest.raises(RateLimitError) as memory_exc:
            await memory.require("bms:t1:rate:ip:10.0.0.1", rule)
        self.assert_error(memory_exc.value, code=10005)
        assert memory_exc.value.http_status == 429

        fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
        redis_limiter = RedisRateLimiter(client=fake)
        await redis_limiter.require("bms:t1:rate:account:alice", rule)
        with pytest.raises(RateLimitError) as redis_exc:
            await redis_limiter.require("bms:t1:rate:account:alice", rule)
        self.assert_error(redis_exc.value, code=10005)
        assert redis_exc.value.http_status == 429
        await fake.aclose()

    def test_config_toml_rate_limit_defaults_unchanged(self) -> None:
        """基线 config.toml：限流实现与各域阈值保持既有默认，不新增配置键。"""
        content = (_BACKEND_ROOT / "config.toml").read_text(encoding="utf-8")
        data = cast("Any", tomllib.loads(content))

        assert data["rate_limiter"]["provider"] == "redis"
        assert data["metrics"]["provider"] == "prometheus"
        assert data["login"]["max_failures"] == 5
        assert data["login"]["lock_seconds"] == 900
        assert data["login"]["ip_rate_limit"] == 60
        assert data["login"]["account_rate_limit"] == 20
        assert data["password_reset"]["account_rate_limit"] == 1
        assert data["password_reset"]["account_rate_window"] == 300
        assert data["password_reset"]["ip_rate_limit"] == 5
        assert data["password_reset"]["ip_rate_window"] == 3600
        assert data["sso"]["ip_rate_limit"] == 60
        assert data["sso"]["provider_rate_limit"] == 60
        assert data["idp_manage"]["test_rate_limit"] == 10
        assert data["open"]["rate_limit_max_requests"] == 600
        assert data["open"]["rate_limit_window_seconds"] == 60
        assert data["captcha"]["options"] == {}

    async def test_settings_threshold_reads_unchanged(self) -> None:
        """Settings 读取限流 / 指标实现与各域阈值默认；不与 config.toml 基线漂移。"""
        settings = Settings()

        assert settings.rate_limiter.provider == "redis"
        assert settings.metrics.provider == "prometheus"
        assert (settings.login.max_failures, settings.login.lock_seconds) == (5, 900)
        assert (settings.login.ip_rate_limit, settings.login.account_rate_limit) == (60, 20)
        assert (settings.password_reset.account_rate_limit, settings.password_reset.account_rate_window) == (1, 300)
        assert (settings.password_reset.ip_rate_limit, settings.password_reset.ip_rate_window) == (5, 3600)
        assert (settings.sso.ip_rate_limit, settings.sso.provider_rate_limit) == (60, 60)
        assert settings.idp_manage.test_rate_limit == 10
        assert (settings.open.rate_limit_max_requests, settings.open.rate_limit_window_seconds) == (600, 60)

    async def test_runtime_limit_reads_and_fallbacks(self) -> None:
        """导入导出 / 开放接口运行时阈值读取与缺省回落。"""
        settings = Settings()
        import_defaults = await ImportLimits.load(None)
        export_defaults = await ExportLimits.load(None)
        open_defaults = await OpenConfig.load(None, defaults=settings.open)

        assert (import_defaults.rate_limit, import_defaults.rate_limit_window) == (10, 60)
        assert (export_defaults.rate_limit, export_defaults.rate_limit_window) == (20, 60)
        assert (open_defaults.rate_limit_max_requests, open_defaults.rate_limit_window_seconds) == (600, 60)

        source = cast(
            "Any",
            _MapSource(
                ConcurrentStableDict(
                    {
                        "import.rate_limit.limit": "7",
                        "import.rate_limit.window": "30",
                        "export.rate_limit.limit": "9",
                        "export.rate_limit.window": "45",
                        "open.rate_limit.max_requests": "120",
                        "open.rate_limit.window_seconds": "30",
                    }
                )
            ),
        )
        import_overridden = await ImportLimits.load(source)
        export_overridden = await ExportLimits.load(source)
        open_overridden = await OpenConfig.load(source, defaults=settings.open)

        assert (import_overridden.rate_limit, import_overridden.rate_limit_window) == (7, 30)
        assert (export_overridden.rate_limit, export_overridden.rate_limit_window) == (9, 45)
        assert (open_overridden.rate_limit_max_requests, open_overridden.rate_limit_window_seconds) == (120, 30)
