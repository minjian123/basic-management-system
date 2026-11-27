"""雪花 ID 位段常量（Kiwi 2558）：常量是单一事实源，用例守「自洽」。

位段一旦改错（位数、掩码、移位数）不会当场报错，而是让 ID 撞车或溢出——故用关系断言
把「48 + 40 + 38 = 126」「掩码 = 2^n - 1」「移位 = 右侧段位和」钉住，改常量必须同步改口径。
"""

from __future__ import annotations

import pytest

from bms_core.core import id_bits
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2558)


class TestIdBits(UnitCase):
    """位段常量自洽性。"""

    async def test_bit_layout_sums_to_126(self) -> None:
        """三段位宽相加 = 126（48 时间 + 40 机器 + 38 序列）。"""
        assert id_bits.TIMESTAMP_BITS == 48
        assert id_bits.WORKER_BITS == 40
        assert id_bits.SEQ_BITS == 38
        assert id_bits.TIMESTAMP_BITS + id_bits.WORKER_BITS + id_bits.SEQ_BITS == 126

    async def test_masks_match_bit_width(self) -> None:
        """掩码与上界都按 `2^n - 1` 派生（写死数字会与位宽脱钩）。"""
        assert id_bits.MAX_WORKER_ID == (1 << id_bits.WORKER_BITS) - 1
        assert id_bits.MAX_ID == (1 << 126) - 1
        assert id_bits.SEQ_MASK == (1 << id_bits.SEQ_BITS) - 1

    async def test_shifts_match_neighbour_widths(self) -> None:
        """移位数等于右侧相邻段位宽之和（机器段右移序列位、时间戳段右移机器+序列）。"""
        assert id_bits.WORKER_SHIFT == id_bits.SEQ_BITS
        assert id_bits.TIMESTAMP_SHIFT == id_bits.SEQ_BITS + id_bits.WORKER_BITS

    async def test_epoch_is_fixed(self) -> None:
        """自定义基点固定（改基点会让历史 ID 的时间解析整体漂移）。"""
        assert id_bits.EPOCH_MS == 1_600_000_000_000
