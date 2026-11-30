"""审计查询时间范围收敛（Kiwi 3004）。

为什么钉住：日志查询的时间范围是跨租户取数的唯一护栏，三处错了会放大查询成本或漏查：
① 未给范围按默认回看天数（不能默认全表扫）；
② 只给一端时另一端取当前（不能把空当零）；
③ 跨度超上限即拒（90203 / 400），否则一次查询可能压垮分片。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from bms_core.audit.query_range import resolve_query_range, to_naive
from bms_core.core.config import AuditLogSettings
from bms_core.core.exceptions import LogTimeRangeExceededError
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3004)

_NOW = datetime(2026, 11, 30, 12, 0, 0)


def _settings(*, default_days: int = 7, max_days: int = 30) -> AuditLogSettings:
    """构造审计日志参数。

    Args:
        default_days: 默认回看天数。
        max_days: 最大查询跨度（天）。

    Returns:
        AuditLogSettings: 参数。
    """
    return AuditLogSettings(query_default_days=default_days, max_query_days=max_days)


class TestToNaive(UnitCase):
    """时间归一：带时区转 UTC naive，naive 原样。"""

    def test_none_passes_through(self) -> None:
        """None 原样返回。"""
        assert to_naive(None) is None

    def test_aware_is_converted_to_utc(self) -> None:
        """东八区时间转 UTC naive（跨月分片按 UTC 判）。"""
        value = datetime(2026, 12, 1, 7, 0, tzinfo=timezone(timedelta(hours=8)))

        assert to_naive(value) == datetime(2026, 11, 30, 23, 0)

    def test_naive_is_kept(self) -> None:
        """naive 时间不做二次换算。"""
        value = datetime(2026, 11, 30, 8, 0)

        assert to_naive(value) is value


class TestResolveRange(UnitCase):
    """三段口径：都空、只给一端、非法跨度。"""

    def test_both_missing_uses_default_days(self) -> None:
        """未给范围：回看默认天数。"""
        start, end = resolve_query_range(_settings(), None, None, now=_NOW)

        assert end == _NOW
        assert start == _NOW - timedelta(days=7)

    def test_only_from_given(self) -> None:
        """只给起始：结束取当前时刻。"""
        start_in = _NOW - timedelta(days=2)

        start, end = resolve_query_range(_settings(), start_in, None, now=_NOW)

        assert start == start_in
        assert end == _NOW

    def test_only_to_given(self) -> None:
        """只给结束：起始按其回看默认天数。"""
        end_in = _NOW - timedelta(days=1)

        start, end = resolve_query_range(_settings(), None, end_in, now=_NOW)

        assert end == end_in
        assert start == end_in - timedelta(days=7)

    def test_aware_inputs_are_normalized(self) -> None:
        """两端带时区时按 UTC naive 收敛。"""
        start_in = datetime(2026, 11, 29, 8, 0, tzinfo=timezone(timedelta(hours=8)))
        end_in = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)

        start, end = resolve_query_range(_settings(), start_in, end_in, now=_NOW)

        assert start == datetime(2026, 11, 29, 0, 0)
        assert end == datetime(2026, 11, 30, 8, 0)

    def test_end_before_start_is_rejected(self) -> None:
        """结束早于开始：90203 / 400。"""
        with pytest.raises(LogTimeRangeExceededError) as exc:
            resolve_query_range(
                _settings(),
                _NOW,
                _NOW - timedelta(days=1),
                now=_NOW,
            )

        assert exc.value.http_status == 400
        assert "早于" in str(exc.value)

    def test_span_over_limit_is_rejected(self) -> None:
        """跨度超过上限天数即拒（边界值 30 天放行、31 天拒绝）。"""
        start = _NOW - timedelta(days=31)

        with pytest.raises(LogTimeRangeExceededError) as exc:
            resolve_query_range(_settings(max_days=30), start, _NOW, now=_NOW)

        assert exc.value.code == 90203

    def test_span_at_limit_is_allowed(self) -> None:
        """恰好等于上限放行（判据是「大于」）。"""
        start = _NOW - timedelta(days=30)

        resolved_start, resolved_end = resolve_query_range(_settings(max_days=30), start, _NOW, now=_NOW)

        assert (resolved_end - resolved_start).days == 30
