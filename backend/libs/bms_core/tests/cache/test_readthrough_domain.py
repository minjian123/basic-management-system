"""统一读穿辅助可选域名标签用例（Kiwi 3660；01_02）。"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest

import bms_core.cache.readthrough as readthrough_module
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.cache.readthrough import (
    CACHE_READTHROUGH_COUNTER,
    CACHE_READTHROUGH_LOAD_DURATION,
    CacheReadThrough,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3660)


class _CollectMetrics(BaseMetrics):
    """记录型指标替身（计数 / 直方图均记录标签）。"""

    plugin_name = "domain_label_metrics"
    auto_register = False

    def __init__(self, *, boom: bool = False) -> None:
        self.counters: ConcurrentStableList[tuple[str, MetricLabels | None]] = ConcurrentStableList()
        self.histograms: ConcurrentStableList[tuple[str, MetricLabels | None]] = ConcurrentStableList()
        self._boom = boom

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """记录计数器。"""
        del value
        if self._boom:
            raise RuntimeError("metrics down")
        self.counters.add((name, labels))

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """占位（不使用）。"""
        del name, value, labels

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录直方图。"""
        del value
        if self._boom:
            raise RuntimeError("metrics down")
        self.histograms.add((name, labels))


class _RecordingLogger:
    """记录型日志门面替身。"""

    def __init__(self) -> None:
        self.events: ConcurrentStableList[tuple[str, ConcurrentStableDict[str, object]]] = ConcurrentStableList()

    def warning(self, event: str, **fields: object) -> None:
        """记录 warning。"""
        self.events.add((event, ConcurrentStableDict(fields)))


def _loader(value: object | None) -> Callable[[], Awaitable[object | None]]:
    """构造固定返回值 loader。"""

    async def _load() -> object | None:
        return value

    return _load


class TestOptionalDomain(UnitCase):
    """`CacheReadThrough` 可选 `domain` 覆盖（缺省取 `cache.domain`）。"""

    async def test_default_domain_and_override_metrics(self) -> None:
        """缺省取 Region 域名；覆盖域名后指标标签使用覆盖值。"""
        cache = MemoryCacheRegion(domain="generic")
        default_rt = CacheReadThrough(cache=cache)
        assert default_rt.domain == "generic"
        assert default_rt.metrics is None

        metrics = _CollectMetrics()
        override = CacheReadThrough(cache=cache, metrics=metrics, domain="tenant")
        assert override.domain == "tenant"
        result = await override.fetch(key="k1", lock_key="lock:k1", loader=_loader({"code": "demo"}), ttl=60)
        assert result.value == {"code": "demo"}
        assert override.cache is cache
        assert override.metrics is metrics

        counter_labels = [labels for name, labels in metrics.counters if name == CACHE_READTHROUGH_COUNTER]
        assert counter_labels and counter_labels[0] == {"domain": "tenant", "result": "loaded"}
        histogram_labels = [labels for name, labels in metrics.histograms if name == CACHE_READTHROUGH_LOAD_DURATION]
        assert histogram_labels and histogram_labels[0] == {"domain": "tenant"}

    async def test_override_domain_used_in_error_and_metrics_failure_logs(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """错误日志与指标失败日志同样使用覆盖域名。"""
        recorder = _RecordingLogger()
        monkeypatch.setattr(readthrough_module, "_LOGGER", recorder)
        cache = MemoryCacheRegion(domain="generic")

        async def _broken_loader() -> object | None:
            raise ValueError("boom")

        metrics = _CollectMetrics(boom=True)
        rt = CacheReadThrough(cache=cache, metrics=metrics, domain="help")
        with pytest.raises(ValueError, match="boom"):
            await rt.fetch(key="k2", lock_key="lock:k2", loader=_broken_loader, ttl=60)

        errors = [fields for name, fields in recorder.events if name == "cache_readthrough_error"]
        assert errors and errors[0]["domain"] == "help"
        assert errors[0]["phase"] == "load"
        assert errors[0]["error_type"] == "ValueError"
        failed = [fields for name, fields in recorder.events if name == "cache_readthrough_metrics_failed"]
        assert failed and failed[0]["domain"] == "help"
