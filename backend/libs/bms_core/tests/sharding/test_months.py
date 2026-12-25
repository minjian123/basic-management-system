"""月份工具与审计同源（Kiwi 3642）：parse_month / month_key / month_shift 与再导出兼容。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from bms_core.audit import shards as audit_shards
from bms_core.sharding import months
from bms_core.sharding.months import month_key, month_shift, parse_month
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3642)


class TestMonths(UnitCase):
    """月份解析、取月与偏移（跨年 / 非法形态）。"""

    async def test_parse_month(self) -> None:
        """合法月份解析与非法形态 / 越界拒绝。"""
        assert parse_month("202611") == (2026, 11)
        assert parse_month("202601") == (2026, 1)
        assert parse_month("202612") == (2026, 12)
        for bad in ("20261", "2026111", "abcdef", "2026-1", "20260a"):
            with pytest.raises(ValueError, match="月份键非法"):
                parse_month(bad)
        for bad in ("202600", "202613"):
            with pytest.raises(ValueError, match="月份键非法"):
                parse_month(bad)

    async def test_month_key(self) -> None:
        """naive 原样取月；带时区转 UTC 后取月（跨月边界）。"""
        assert month_key(datetime(2026, 11, 15, 8, 30)) == "202611"
        aware = datetime(2026, 12, 1, 0, 30, tzinfo=timezone(timedelta(hours=8)))
        assert month_key(aware) == "202611"
        assert month_key(datetime(2026, 11, 30, 23, 59, tzinfo=UTC)) == "202611"

    async def test_month_shift(self) -> None:
        """月份加减跨年与负偏移；起始月份非法拒绝。"""
        assert month_shift("202611", 1) == "202612"
        assert month_shift("202612", 1) == "202701"
        assert month_shift("202601", -1) == "202512"
        assert month_shift("202611", 0) == "202611"
        with pytest.raises(ValueError):
            month_shift("2026-11", 1)

    async def test_audit_reexports_same_functions(self) -> None:
        """审计域保留原导出名并转发到通用月份工具（同源对象身份）。"""
        assert audit_shards.month_key is months.month_key
        assert audit_shards.parse_month is months.parse_month
        assert audit_shards.month_shift is months.month_shift
        assert month_key is months.month_key
