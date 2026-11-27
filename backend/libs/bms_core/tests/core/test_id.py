"""雪花 ID 生成（Kiwi 2569）：位段拼接、WorkerId 约束、序列推进与时钟回拨。

为什么用可控时钟：`next_id` 的三条分支（时间推进 / 同毫秒 / 回拨）全取决于 `time.time()`，
靠真实时钟只能碰到「时间推进」一条；把毫秒时钟换掉，回拨阈值与序列回绕才能稳定复现。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core import id as id_module
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.id import IdGeneratorFactory, SnowflakeGenerator, id_generator
from bms_core.core.id_bits import EPOCH_MS, MAX_ID, MAX_WORKER_ID, SEQ_MASK, TIMESTAMP_SHIFT, WORKER_SHIFT
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2569)

_STAMP = 1_700_000_000_000
"""用例基准毫秒（远大于自定义基点，位段取值稳定）。"""


class _Clock:
    """毫秒时钟替身：按序返回给定时刻，用尽后重复最后一个（模拟「时间不再前进」）。"""

    def __init__(self, *stamps: int) -> None:
        self._stamps = ConcurrentStableList[int](stamps)
        self.calls = 0

    def time(self) -> float:
        """返回下一个毫秒时刻（转成秒，与 `time.time()` 同单位）。

        Returns:
            float: 秒。
        """
        index = min(self.calls, len(self._stamps) - 1)
        self.calls += 1
        return self._stamps[index] / 1000


def _decode(value: int) -> tuple[int, int, int]:
    """按位段解码雪花 ID。

    Args:
        value: 雪花 ID。

    Returns:
        tuple[int, int, int]: `(毫秒时间戳, WorkerId, 序列)`。
    """
    return (
        (value >> TIMESTAMP_SHIFT) + EPOCH_MS,
        (value >> WORKER_SHIFT) & MAX_WORKER_ID,
        value & SEQ_MASK,
    )


class TestSnowflakeComposition(UnitCase):
    """位段拼接与序列推进。"""

    def _install_clock(self, *stamps: int) -> _Clock:
        """把 `core/id.py` 的 `time` 换成可控时钟（用例结束自动复原）。

        Args:
            *stamps: 依次返回的毫秒时刻。

        Returns:
            _Clock: 时钟替身（可断言调用次数）。
        """
        clock = _Clock(*stamps)
        self.monkeypatch.setattr(id_module, "time", cast("Any", SimpleNamespace(time=clock.time)))
        return clock

    async def test_composes_timestamp_worker_and_sequence(self) -> None:
        """单次生成：时间戳按基点偏移、WorkerId 独立成段、序列从 0 起。"""
        self._install_clock(_STAMP)
        generator = SnowflakeGenerator(7)

        value = generator.next_id()

        assert _decode(value) == (_STAMP, 7, 0)
        assert 0 < value <= MAX_ID

    async def test_same_millisecond_increments_sequence(self) -> None:
        """同一毫秒连续生成：序列自增，时间戳与 WorkerId 不变。"""
        self._install_clock(_STAMP)
        generator = SnowflakeGenerator(1)

        values = [generator.next_id() for _ in range(3)]

        assert [_decode(item)[2] for item in values] == [0, 1, 2]
        assert {_decode(item)[0] for item in values} == {_STAMP}
        assert {_decode(item)[1] for item in values} == {1}

    async def test_sequence_exhaustion_advances_to_next_millisecond(self) -> None:
        """序列用尽（回绕 0）：自旋等下一毫秒，不复用已发出的序列号。"""
        clock = self._install_clock(_STAMP, _STAMP, _STAMP + 1)
        generator = SnowflakeGenerator(0)
        generator._last_ts = _STAMP  # pyright: ignore[reportPrivateUsage]  # 摆位到「同毫秒且序列将回绕」
        generator._seq = SEQ_MASK  # pyright: ignore[reportPrivateUsage]

        value = generator.next_id()

        assert _decode(value) == (_STAMP + 1, 0, 0)
        assert clock.calls == 3

    async def test_clock_rollback_within_threshold_reuses_last_timestamp(self) -> None:
        """小幅回拨（≤ 5ms）：按上次时间戳继续发号（时间不回退），序列照常自增。"""
        self._install_clock(_STAMP - 5)
        generator = SnowflakeGenerator(0)
        generator._last_ts = _STAMP  # pyright: ignore[reportPrivateUsage]
        generator._seq = 5  # pyright: ignore[reportPrivateUsage]

        value = generator.next_id()

        assert _decode(value) == (_STAMP, 0, 6)

    async def test_clock_rollback_beyond_threshold_raises(self) -> None:
        """大幅回拨（> 5ms）：拒绝发号且不改内部状态（下次仍在同一基准上判断）。"""
        self._install_clock(_STAMP - 6)
        generator = SnowflakeGenerator(0)
        generator._last_ts = _STAMP  # pyright: ignore[reportPrivateUsage]
        generator._seq = 9  # pyright: ignore[reportPrivateUsage]

        with pytest.raises(RuntimeError, match="时钟回拨"):
            generator.next_id()

        assert generator._last_ts == _STAMP  # pyright: ignore[reportPrivateUsage]
        assert generator._seq == 9  # pyright: ignore[reportPrivateUsage]


class TestWorkerIdContract(UnitCase):
    """WorkerId 取值约束：构造即校验、重设保留实例身份。"""

    async def test_constructor_accepts_bounds_and_rejects_out_of_range(self) -> None:
        """边界 0 与 2^40-1 可用；负值与超上界一律 ValueError。"""
        for bad in (-1, MAX_WORKER_ID + 1):
            with pytest.raises(ValueError, match="worker_id"):
                SnowflakeGenerator(bad)

        assert SnowflakeGenerator(0)._worker_id == 0  # pyright: ignore[reportPrivateUsage]
        assert SnowflakeGenerator(MAX_WORKER_ID)._worker_id == MAX_WORKER_ID  # pyright: ignore[reportPrivateUsage]

    async def test_reconfigure_changes_worker_and_validates(self) -> None:
        """重设生效（实例身份不变）；越界拒绝且保留旧值。"""
        self.monkeypatch.setattr(id_module, "time", cast("Any", SimpleNamespace(time=lambda: _STAMP / 1000)))
        generator = SnowflakeGenerator(1)

        assert _decode(generator.next_id())[1] == 1

        generator.reconfigure(9)

        assert _decode(generator.next_id())[1] == 9
        with pytest.raises(ValueError, match="worker_id"):
            generator.reconfigure(MAX_WORKER_ID + 1)
        assert generator._worker_id == 9  # pyright: ignore[reportPrivateUsage]


class TestIdGeneratorFactory(UnitCase):
    """工厂：按键产出生成器，缺省 WorkerId 为 0。"""

    async def test_creates_generator_with_worker_and_default(self) -> None:
        """显式 WorkerId 落到实例；缺省参数等价 0。"""
        factory = IdGeneratorFactory()

        assert factory.key == "id_generator"
        assert factory.create(3)._worker_id == 3  # pyright: ignore[reportPrivateUsage]
        assert factory.create()._worker_id == 0  # pyright: ignore[reportPrivateUsage]

    async def test_validates_before_creating(self) -> None:
        """`validate` 与 `create` 共用同一约束（create 内部先校验）。"""
        factory = IdGeneratorFactory()

        with pytest.raises(ValueError, match="worker_id"):
            factory.validate(MAX_WORKER_ID + 1)
        with pytest.raises(ValueError, match="worker_id"):
            factory.create(-1)

    async def test_module_default_generator_is_usable(self) -> None:
        """进程级默认实例可直接发号（配置基座只重设 WorkerId，不换实例）。"""
        assert isinstance(id_generator, SnowflakeGenerator)
        assert id_generator.next_id() > 0
