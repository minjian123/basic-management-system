"""指标占位实现（Kiwi 2982）。

为什么钉住：`NullMetrics` 是未接入真实指标时的缺省实现——它必须「什么都不做」，任何副作用
（连外部、抛错、占内存）都会在无指标环境里污染业务结果。三入口与两个可选能力都要钉住。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.metrics.base import CollectorLike
from bms_core.metrics.null import NullMetrics
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2982)


class _Collector:
    """自定义收集器最小实现。"""

    def collect(self) -> ConcurrentStableDict[str, object]:
        """产出空快照。"""
        return ConcurrentStableDict()


class TestNullMetrics(UnitCase):
    """占位指标：三入口空操作、不下发渲染、不支持收集器。"""

    async def test_three_entries_are_noop(self) -> None:
        """记录三入口不抛错、不改任何状态。"""
        metrics = NullMetrics()

        await metrics.counter("bms_request_total", value=2.0, labels={"route": "/x"})
        await metrics.gauge("bms_ws_connections", value=3.0)
        await metrics.histogram("bms_request_duration_seconds", value=0.01)

        assert metrics.render() is None

    def test_collector_registration_is_unsupported(self) -> None:
        """占位实现不支持自定义收集器。"""
        collector: CollectorLike = _Collector()

        assert NullMetrics().register_collector(collector) is False
