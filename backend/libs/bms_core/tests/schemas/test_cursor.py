"""游标契约（Kiwi 2698）：keyset 载荷编解码、规格指纹比对与非法游标一律拒绝。

为什么逐条钉住：游标是「大数据量列表」的唯一翻页凭据，它一旦静默降级就有两类灾难性后果——
编码侧放过不支持的类型（`Decimal` / 自定义对象）会在取数时才炸，且炸在翻页中途；
解码侧对非法游标「回落到首页」，会让客户端在同一次滚动里重复拉第一页，表现为**漏行 / 重行**。
因此本模块的口径是「要么正确，要么 `ParamError`」，不存在第三种结果；规格指纹比对则保证
换了排序不能再复用旧游标（否则键集比较跨排序成立，翻页必然错位）。
"""

from __future__ import annotations

import base64
import json
from datetime import date, datetime
from decimal import Decimal

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.schemas.cursor import (
    CURSOR_VERSION,
    decode_cursor,
    decode_cursor_for,
    encode_cursor,
    spec_fingerprint,
)
from bms_core.schemas.sorting import SortDirection, SortSpec
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2698)


def _sort(*pairs: tuple[str, SortDirection]) -> ConcurrentStableList[SortSpec]:
    """构造排序规格列表。

    Args:
        *pairs: `(字段, 方向)` 序列。

    Returns:
        ConcurrentStableList[SortSpec]: 规格列表。
    """
    return ConcurrentStableList(SortSpec(field=field, direction=direction) for field, direction in pairs)


def _token(payload: object) -> str:
    """把任意载荷编码成游标令牌（用于构造非法游标）。

    Args:
        payload: 任意 JSON 可序列化载荷。

    Returns:
        str: base64url 令牌（无填充）。
    """
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _custom_token(**overrides: object) -> str:
    """按覆盖项编码游标令牌（构造非法游标用）。

    Args:
        **overrides: 载荷字段覆盖项（缺省为一份合法载荷）。

    Returns:
        str: 令牌。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict[str, object](
        {
            "version": CURSOR_VERSION,
            "specs": [["created_at", "desc"]],
            "values": ["2026-01-01"],
            "id": 7,
        }
    )
    for key, value in overrides.items():
        payload.set(key, value)
    return _token(dict(payload))


class TestRoundTrip(UnitCase):
    """编解码往返：标量与时间类值不变形。"""

    async def test_scalar_values_round_trip(self) -> None:
        """标量（含 `None` / 布尔 / 浮点）原值往返，主键保持整型。"""
        sort = _sort(
            ("c1", SortDirection.DESC),
            ("c2", SortDirection.DESC),
            ("c3", SortDirection.DESC),
            ("c4", SortDirection.DESC),
            ("c5", SortDirection.DESC),
        )
        token = encode_cursor(sort, ConcurrentStableList[object]([1, "a", True, 2.5, None]), 7)
        payload = decode_cursor(token)

        assert list(payload.values) == [1, "a", True, 2.5, None]
        assert payload.item_id == 7
        assert list(payload.specs) == [("c1", "desc"), ("c2", "desc"), ("c3", "desc"), ("c4", "desc"), ("c5", "desc")]

    async def test_temporal_values_carry_type_marker(self) -> None:
        """`datetime` / `date` 带类型标记往返，解码还原成同一类型而非字符串。"""
        sort = _sort(("created_at", SortDirection.ASC), ("day", SortDirection.ASC))
        moment = datetime(2026, 1, 2, 3, 4, 5)
        day = date(2026, 1, 2)
        payload = decode_cursor(encode_cursor(sort, ConcurrentStableList[object]([moment, day]), 1))

        assert list(payload.values) == [moment, day]
        assert isinstance(payload.values[0], datetime)
        assert isinstance(payload.values[1], date)

    async def test_token_is_urlsafe_without_padding(self) -> None:
        """令牌为 base64url 且去掉 `=` 填充（可直接放进查询串，无需再转义）。"""
        token = encode_cursor(_sort(("id", SortDirection.DESC)), ConcurrentStableList[object]([1]), 1)

        assert "=" not in token
        assert all(char.isalnum() or char in "-_" for char in token)

    async def test_unsupported_value_type_is_rejected_on_encode(self) -> None:
        """编码侧拒绝不支持的类型（`Decimal` 写进游标只在翻页时才炸，必须前置拒绝）。"""
        with pytest.raises(ParamError, match="游标排序键类型不支持"):
            encode_cursor(_sort(("amount", SortDirection.DESC)), ConcurrentStableList[object]([Decimal("1.5")]), 1)


class TestDecodeRejects(UnitCase):
    """非法游标一律 `ParamError`（不静默回落首页，否则同一次滚动重复拉第一页）。"""

    async def test_broken_encoding_and_json(self) -> None:
        """编码非法 / JSON 非法 / 非 UTF-8 字节统一拒绝。"""
        invalid_utf8 = base64.urlsafe_b64encode(b"\xff\xfe").decode("ascii").rstrip("=")
        for token in ("!!!", base64.urlsafe_b64encode(b"{not json").decode("ascii").rstrip("="), invalid_utf8):
            with pytest.raises(ParamError, match="游标格式非法"):
                decode_cursor(token)

    async def test_payload_must_be_object(self) -> None:
        """载荷必须是对象（数组 / 标量都不是本契约形态）。"""
        for payload in ([1, 2], "text", 3):
            with pytest.raises(ParamError, match="游标载荷非法（应为对象）"):
                decode_cursor(_token(payload))

    async def test_version_must_match(self) -> None:
        """版本不符即拒绝（结构变更后旧游标自然失效，不得按新结构硬解）。"""
        with pytest.raises(ParamError, match="游标版本不支持"):
            decode_cursor(_custom_token(version=CURSOR_VERSION + 1))

    async def test_incomplete_payload_is_rejected(self) -> None:
        """`specs` / `values` / `id` 缺失或类型错位即拒绝。"""
        for token in (
            _custom_token(specs="x"),
            _custom_token(values="x"),
            _custom_token(id="7"),
        ):
            with pytest.raises(ParamError, match="游标载荷不完整"):
                decode_cursor(token)

    async def test_spec_shape_is_validated(self) -> None:
        """规格项必须是 `[字段, 方向]` 两元组，方向只认 asc / desc。"""
        with pytest.raises(ParamError, match="游标排序规格非法"):
            decode_cursor(_custom_token(specs=["x"]))
        with pytest.raises(ParamError, match="游标排序规格非法"):
            decode_cursor(_custom_token(specs=[["a"]]))
        with pytest.raises(ParamError, match="游标排序方向非法"):
            decode_cursor(_custom_token(specs=[["a", "up"]]))

    async def test_spec_and_value_count_must_agree(self) -> None:
        """排序键数量与规格不一致即拒绝（否则键集比较会取到空值）。"""
        with pytest.raises(ParamError, match="游标排序键数量与规格不一致"):
            decode_cursor(_custom_token(specs=[["a", "asc"], ["b", "desc"]]))

    async def test_value_marker_and_text_are_validated(self) -> None:
        """值类型标记 / 时间文本非法即拒绝（不把非法时间静默当字符串）。"""
        with pytest.raises(ParamError, match="游标排序键类型标记非法"):
            decode_cursor(_custom_token(values=[{"__type__": "weird", "value": "x"}]))
        with pytest.raises(ParamError, match="游标排序键值非法"):
            decode_cursor(_custom_token(values=[{"__type__": "datetime", "value": "not-a-time"}]))

    async def test_unsupported_value_shape_is_rejected(self) -> None:
        """值既非标量也非标记映射即拒绝。"""
        with pytest.raises(ParamError, match="游标排序键值类型非法"):
            decode_cursor(_custom_token(values=[[1, 2]]))


class TestFingerprint(UnitCase):
    """规格指纹：随排序字段与方向变化，并据此拒绝跨排序复用游标。"""

    async def test_fingerprint_follows_sort_specs(self) -> None:
        """指纹逐项取 `(字段, 方向值)`，顺序即排序优先级。"""
        fingerprint = spec_fingerprint(_sort(("status", SortDirection.ASC), ("created_at", SortDirection.DESC)))

        assert list(fingerprint) == [("status", "asc"), ("created_at", "desc")]

    async def test_same_sort_is_accepted(self) -> None:
        """同一排序解码通过（正常翻页路径）。"""
        sort = _sort(("created_at", SortDirection.DESC))
        payload = decode_cursor_for(encode_cursor(sort, ConcurrentStableList[object]([1]), 9), sort)

        assert payload.item_id == 9

    async def test_changed_sort_is_rejected(self) -> None:
        """换了排序即拒绝（跨排序复用游标必然漏行 / 重行）。"""
        token = encode_cursor(_sort(("created_at", SortDirection.DESC)), ConcurrentStableList[object]([1]), 9)

        with pytest.raises(ParamError, match="游标与当前排序不一致"):
            decode_cursor_for(token, _sort(("created_at", SortDirection.ASC)))
