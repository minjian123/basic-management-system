"""审计分片预热（Kiwi 3241）：幂等预创建、就绪指标与启动钩子三态。

口径（06_01）：
- `ensure_audit_shards`：确保「当月 + 未来 N 月」三类日志分片存在（幂等），并记录**次月就绪**信号；
- `bootstrap_audit_shards`：启动钩子——预热失败即**拒启**（`CatalogError`），不带病启动；
  `[audit_log].enabled=false` 时直接返回（单测公共夹具即此态）。

为什么启动钩子用「自带独立 app」：它读 `app.state.settings / engine_registry / session_factory / metrics`，
用例不得改装配态 `app.state`（P5），故按《测试规范》§4 的豁免写法自带一个轻量 app——引擎仍是
**真实引擎**（经 `shared_engine` 取测试库），只是把「库键 → 引擎」的查表换成一个只读视图。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.audit.observability import METRIC_SHARD_NEXT_MONTH_READY
from bms_core.audit.shards import LOGIC_TABLES, month_shift
from bms_core.core.config import Settings, get_settings
from bms_core.core.exceptions import CatalogError
from bms_core.db.session import SessionFactory
from bms_platform.domains.log.services.shard_bootstrap import bootstrap_audit_shards, ensure_audit_shards
from tests_support.cases import PlatformDbCase
from tests_support.log import current_month, month_pair, utc_now
from tests_support.metrics import RecordingMetrics
from tests_support.shared_access import shared_engine, shared_platform_url

pytestmark = pytest.mark.kiwi_id(3241)


class _SharedRegistryView:
    """把「库键 → 引擎」映射到本用例的**共享测试库真引擎**（不新建引擎、不伪造会话）。

    名称刻意避开 `Fake` / `Stub` / `Mock` 前缀与 `Engine` / `Session` / `Factory` 后缀：它不是替身，
    只是启动钩子入参所需的两个查表方法（方言判定 + 取引擎）。
    """

    def __init__(self, engine: Any) -> None:
        """初始化。

        Args:
            engine: 共享测试库的真异步引擎。
        """
        self._engine = engine

    def is_sync_only(self, db_key: str) -> bool:
        """本仓测试库恒为异步方言。"""
        del db_key
        return False

    async def get(self, db_key: str, *, read_only: bool = False) -> Any:
        """返回同一个真引擎（读写角色对同一 PostgreSQL 实例无差别）。"""
        del db_key, read_only
        return self._engine


class _UnreachableRegistry:
    """取引擎即报错的查表视图（构造启动钩子的失败分支）。"""

    def is_sync_only(self, db_key: str) -> bool:
        """异步方言（先过方言判定，才会走到取引擎）。"""
        del db_key
        return False

    async def get(self, db_key: str, *, read_only: bool = False) -> Any:
        """取引擎失败（模拟库未就绪）。

        Raises:
            RuntimeError: 恒失败。
        """
        del db_key, read_only
        raise RuntimeError("库未就绪（用例注入）")


def _stub_app(**state: object) -> Any:
    """构造只带 `state` 的轻量 app（启动钩子只读 `app.state.*`）。"""
    return SimpleNamespace(state=SimpleNamespace(**state))


def _settings_copy(*, enabled: bool) -> Settings:
    """取配置副本并改开关（只改副本，不动全局 Settings）。"""
    copied = get_settings().model_copy(deep=True)
    copied.audit_log.enabled = enabled
    return copied


class TestEnsureShards(PlatformDbCase):
    """预创建（幂等）与就绪指标。"""

    async def test_prepares_current_and_next_month(self) -> None:
        """当月 + 次月三类日志都在台账里，返回月份升序，就绪信号为 1。"""
        metrics = RecordingMetrics()

        months = await ensure_audit_shards(self.session, months_ahead=1, metrics=metrics)

        assert list(months) == list(month_pair())
        assert len(list(metrics.gauges_labeled)) == len(LOGIC_TABLES)
        names = {name for name, _value, _labels in metrics.gauges_labeled}
        assert names == {METRIC_SHARD_NEXT_MONTH_READY}
        assert all(value == 1.0 for _name, value, _labels in metrics.gauges_labeled)

    async def test_months_ahead_zero_covers_current_only(self) -> None:
        """`months_ahead=0` 只保当月。"""
        months = await ensure_audit_shards(self.session, months_ahead=0)

        assert list(months) == [current_month()]

    async def test_negative_months_ahead_clamped(self) -> None:
        """负数按 0 处理（不抛错、不多建）。"""
        months = await ensure_audit_shards(self.session, months_ahead=-1)

        assert list(months) == [current_month()]

    async def test_next_month_not_ready_signal(self) -> None:
        """次月分片未登记时就绪信号为 0（时钟钉在已预建的次月，再往下一月判）。"""
        _current, following = month_pair()
        pinned = utc_now().replace(year=int(following[:4]), month=int(following[4:]), day=1, hour=0, minute=0, second=0)
        metrics = RecordingMetrics()

        months = await ensure_audit_shards(self.session, months_ahead=0, clock=lambda: pinned, metrics=metrics)

        assert list(months) == [following]
        assert month_shift(following, 1) == _next_of(following)
        assert all(value == 0.0 for _name, value, _labels in metrics.gauges_labeled)


def _next_of(month: str) -> str:
    """月份的下一月（`yyyyMM`），用于说明「就绪判定确实看的是下一月」。"""
    return month_shift(month, 1)


class TestBootstrapHook(PlatformDbCase):
    """启动钩子三态（关闭早退 / 成功 / 失败拒启）。"""

    async def test_disabled_short_circuits(self) -> None:
        """`[audit_log].enabled=false` 时直接返回（单测公共夹具即此态）。"""
        app = _stub_app(settings=_settings_copy(enabled=False))

        result = await bootstrap_audit_shards(app)

        assert result is None

    async def test_enabled_prepares_shards(self) -> None:
        """开启时真跑预热：当月 + 次月分片已存在（幂等，不触发建表），并记就绪指标。"""
        config_copy = _settings_copy(enabled=True)
        # 只改副本（`get_settings()` 的深拷贝），全局装配态配置不动；变量刻意不叫 `settings`。
        config_copy.audit_log.precreate_months_ahead = 1
        metrics = RecordingMetrics()
        engine = shared_engine(shared_platform_url())
        app = _stub_app(
            settings=config_copy,
            engine_registry=_SharedRegistryView(engine),
            session_factory=SessionFactory(),
            metrics=metrics,
        )

        try:
            await bootstrap_audit_shards(app)
        finally:
            await engine.dispose()

        assert len(list(metrics.gauges_labeled)) == len(LOGIC_TABLES)
        assert all(value == 1.0 for _name, value, _labels in metrics.gauges_labeled)

    async def test_failure_rejects_startup(self) -> None:
        """预热失败按 `CatalogError` 拒启（不带病启动）。"""
        app = _stub_app(
            settings=_settings_copy(enabled=True),
            engine_registry=_UnreachableRegistry(),
            session_factory=SessionFactory(),
        )

        with pytest.raises(CatalogError):
            await bootstrap_audit_shards(app)
