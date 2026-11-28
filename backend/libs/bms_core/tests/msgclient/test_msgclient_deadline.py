"""RPC 预算（Kiwi 2662）：校验、锚点、已用 / 剩余 / 耗尽与下游预算。

为什么这层要测：预算是**跨跳传播**的时间量，判错只会以「下游莫名 350004」的形式出现：
① `bool` 不排掉 → `True` 被当成 1ms 静默接受，调用直接必超时；
② 用墙钟做锚点 → NTP 回拨时「已用毫秒」变负，预算永不耗尽；
③ 剩余不夹取 → 响应头出现负数，调用方按负数算下游预算直接溢出；
④ 下游预算不扣返回余量 → 派下去的活连回程时间都没有，纯白跑。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import pytest

from bms_core.core.exceptions import ParamError
from bms_core.msgclient.constants import RPC_DEADLINE_MAX_MS, RPC_DEFAULT_TIMEOUT_MS, RPC_RETURN_RESERVE_MS
from bms_core.msgclient.deadline import OUTCOME_UNKNOWN, Deadline, validate_budget_ms
from bms_core.msgclient.errors import Outcome
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2662)


class TestBudgetValidation(UnitCase):
    """预算值校验与归一。"""

    def test_missing_uses_default(self) -> None:
        assert validate_budget_ms(None) == RPC_DEFAULT_TIMEOUT_MS
        assert validate_budget_ms(None, default=123) == 123

    def test_valid_values(self) -> None:
        assert validate_budget_ms(0) == 0
        assert validate_budget_ms(RPC_DEADLINE_MAX_MS) == RPC_DEADLINE_MAX_MS
        assert validate_budget_ms(1500) == 1500

    @pytest.mark.parametrize("raw", [True, False])
    def test_bool_rejected(self, raw: bool) -> None:
        with pytest.raises(ParamError) as caught:
            validate_budget_ms(raw)

        assert "必须是整数" in str(caught.value)

    @pytest.mark.parametrize("raw", [1.5, "100", [100]])
    def test_non_integer_rejected(self, raw: object) -> None:
        with pytest.raises(ParamError):
            validate_budget_ms(raw)

    @pytest.mark.parametrize("raw", [-1, RPC_DEADLINE_MAX_MS + 1])
    def test_out_of_range_rejected(self, raw: int) -> None:
        with pytest.raises(ParamError) as caught:
            validate_budget_ms(raw)

        assert "超出范围" in str(caught.value)


class TestDeadlineArithmetic(UnitCase):
    """锚点、已用、剩余、耗尽与下游预算。"""

    def test_start_pins_anchor(self) -> None:
        deadline = Deadline.start(1000, now=10.0)

        assert deadline.budget_ms == 1000
        assert deadline.entered_at == 10.0

    def test_start_uses_default_budget(self) -> None:
        assert Deadline.start(None, now=0.0).budget_ms == RPC_DEFAULT_TIMEOUT_MS

    def test_start_rejects_invalid_budget(self) -> None:
        with pytest.raises(ParamError):
            Deadline.start(True, now=0.0)

    def test_spent_floors_milliseconds(self) -> None:
        deadline = Deadline.start(1000, now=10.0)

        assert deadline.spent_ms(now=10.0) == 0
        assert deadline.spent_ms(now=10.0009) == 0
        assert deadline.spent_ms(now=10.5) == 500

    def test_remaining_is_clamped(self) -> None:
        deadline = Deadline.start(100, now=10.0)

        assert deadline.remaining_ms(now=10.05) == 50
        assert deadline.remaining_ms(now=11.0) == 0

    def test_is_exhausted_at_boundary(self) -> None:
        deadline = Deadline.start(100, now=10.0)

        assert deadline.is_exhausted(now=10.05) is False
        assert deadline.is_exhausted(now=10.125) is True
        assert deadline.is_exhausted(now=20.0) is True

    def test_downstream_subtracts_return_reserve(self) -> None:
        deadline = Deadline.start(1000, now=0.0)

        assert deadline.downstream_ms(now=0.0) == 1000 - RPC_RETURN_RESERVE_MS
        assert deadline.downstream_ms(now=0.98) == 0

    def test_zero_budget_is_immediately_exhausted(self) -> None:
        deadline = Deadline.start(0, now=5.0)

        assert deadline.is_exhausted(now=5.0) is True
        assert deadline.downstream_ms(now=5.0) == 0

    def test_outcome_alias(self) -> None:
        assert OUTCOME_UNKNOWN is Outcome.UNKNOWN
        assert OUTCOME_UNKNOWN == "unknown"
