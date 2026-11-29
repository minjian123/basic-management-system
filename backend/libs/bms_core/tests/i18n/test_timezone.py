"""用户时区校验与换算格式化（Kiwi 2905）。

为什么钉住：时间一律按 UTC 存储、展示按用户偏好时区换算。三处错了会直接错开用户看到的时刻：
① 时区白名单只认 **IANA 标识**（`UTC+08:00` 这类固定偏移一律非法——无夏令时、无法反推 IANA 名）；
② 未设置时区时按「生效语言 → 时区」映射派生，映射键大小写不敏感，映射值必须自身合法才采用；
③ naive 时间**视为 UTC**（库内存的就是 UTC），aware 时间先转 UTC 再换算——不能把本地时间当 UTC 加偏移。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.i18n.timezone import (
    DEFAULT_DATETIME_PATTERN,
    format_datetime,
    is_valid_timezone,
    resolve_timezone,
    to_local,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2905)


class TestIsValidTimezone(UnitCase):
    """IANA 时区白名单校验。"""

    def test_accepts_iana_names(self) -> None:
        """IANA 标识合法。"""
        assert is_valid_timezone("Asia/Shanghai") is True
        assert is_valid_timezone("UTC") is True

    def test_strips_surrounding_space(self) -> None:
        """首尾空白不参与判定。"""
        assert is_valid_timezone("  Asia/Shanghai ") is True

    def test_rejects_fixed_offset(self) -> None:
        """固定偏移非法（无夏令时、无法反推 IANA 名）。"""
        assert is_valid_timezone("UTC+08:00") is False
        assert is_valid_timezone("+08:00") is False

    def test_rejects_empty(self) -> None:
        """空值与空串非法（「未设置」语义由调用方决定）。"""
        assert is_valid_timezone(None) is False
        assert is_valid_timezone("") is False
        assert is_valid_timezone("   ") is False


class TestResolveTimezone(UnitCase):
    """按语言派生缺省时区。"""

    def test_matches_case_insensitively(self) -> None:
        """映射键大小写不敏感。"""
        mapping: ConcurrentStableDict[str, str] = ConcurrentStableDict({"zh-cn": "Asia/Shanghai"})

        assert resolve_timezone("zh-CN", mapping, "UTC") == "Asia/Shanghai"
        assert resolve_timezone(" ZH-CN ", mapping, "UTC") == "Asia/Shanghai"

    def test_skips_illegal_mapping_value(self) -> None:
        """映射值非法时跳过（不把非法时区派生给用户）。"""
        mapping: ConcurrentStableDict[str, str] = ConcurrentStableDict({"zh-CN": "UTC+08:00"})

        assert resolve_timezone("zh-CN", mapping, "UTC") == "UTC"

    def test_unknown_locale_falls_back_to_default(self) -> None:
        """未命中映射回落兜底时区。"""
        mapping: ConcurrentStableDict[str, str] = ConcurrentStableDict({"zh-CN": "Asia/Shanghai"})

        assert resolve_timezone("en-US", mapping, "UTC") == "UTC"
        assert resolve_timezone("", ConcurrentStableDict(), "UTC") == "UTC"


class TestToLocal(UnitCase):
    """UTC 换算到指定时区。"""

    def test_naive_is_treated_as_utc(self) -> None:
        """naive 时间视为 UTC。"""
        local = to_local(datetime(2026, 1, 1, 0, 0), "Asia/Shanghai")

        assert local.utcoffset() == timedelta(hours=8)
        assert (local.year, local.month, local.day, local.hour) == (2026, 1, 1, 8)

    def test_aware_is_converted_not_relabelled(self) -> None:
        """aware 时间先转 UTC 再换算（不是简单换标签）。"""
        source = datetime(2026, 1, 1, 8, 0, tzinfo=timezone(timedelta(hours=8)))

        local = to_local(source, "UTC")

        assert local.hour == 0
        assert local.utcoffset() == timedelta(0)

    def test_illegal_timezone_raises(self) -> None:
        """非法时区抛 `ValueError`（业务码 44009 由 API 层抛）。"""
        with pytest.raises(ValueError, match="非法时区"):
            to_local(datetime(2026, 1, 1), "UTC+08:00")


class TestFormatDatetime(UnitCase):
    """后端产物时间渲染。"""

    def test_uses_default_pattern(self) -> None:
        """缺省格式 `%Y-%m-%d %H:%M`。"""
        assert DEFAULT_DATETIME_PATTERN == "%Y-%m-%d %H:%M"
        assert format_datetime(datetime(2026, 1, 1, 0, 0), "Asia/Shanghai") == "2026-01-01 08:00"

    def test_custom_pattern(self) -> None:
        """显式格式串生效。"""
        assert format_datetime(datetime(2026, 1, 1, 0, 0), "UTC", pattern="%Y%m%d") == "20260101"

    def test_illegal_timezone_raises(self) -> None:
        """非法时区同样报错（不静默回退 UTC）。"""
        with pytest.raises(ValueError, match="非法时区"):
            format_datetime(datetime(2026, 1, 1), "Nowhere/Zone")
