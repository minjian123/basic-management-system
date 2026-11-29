"""配额投影契约与四态判定（Kiwi 2826）：同一形状 + 四态口径。

为什么钉住：配额是「平台只读、产品自维护」的跨仓契约，四态的语义直接决定运营看到的结论——
① 产品没提供该维度是 `default`（不是 0，也不是不可用）；
② 提供了但没用量是 `unavailable`（**不得用 0 冒充**，否则运营以为一切正常）；
③ 用量达硬限是 `exceeded`；其余才是 `ok`。这四条一旦混淆，「配额超限」会被静默吞掉。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.quota.schemas import (
    DEFAULT_QUOTA_CALL_TIMEOUT,
    QuotaProjectionItem,
    QuotaProjectionState,
    judge_quota_state,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2826)


def _item(**overrides: object) -> QuotaProjectionItem:
    """构造投影条目（只给必填项，其余按需覆盖）。

    Args:
        **overrides: 字段覆盖。

    Returns:
        QuotaProjectionItem: 投影条目。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "quota_key": "topic_count",
            "product_key": "alpha",
            "module_key": "alpha",
            "unit": "count",
            "period": "month",
            "source": "alpha.alpha_quota",
            "state": QuotaProjectionState.OK,
        }
    )
    payload.update(overrides)
    return QuotaProjectionItem.model_validate(dict(payload))


class TestStateMachine(UnitCase):
    """四态判定。"""

    async def test_not_provided_is_default(self) -> None:
        """产品未提供该维度即 `default`（缺省无限制，与「不可用」区分）。"""
        assert judge_quota_state(provided=False, usage=None, hard_limit=100) is QuotaProjectionState.DEFAULT

    async def test_provided_without_usage_is_unavailable(self) -> None:
        """提供了但无用量即 `unavailable`（不得用 0 冒充）。"""
        assert judge_quota_state(provided=True, usage=None, hard_limit=100) is QuotaProjectionState.UNAVAILABLE

    async def test_reaching_hard_limit_is_exceeded(self) -> None:
        """用量达到或超过硬限即 `exceeded`（相等也算）。"""
        assert judge_quota_state(provided=True, usage=100, hard_limit=100) is QuotaProjectionState.EXCEEDED
        assert judge_quota_state(provided=True, usage=101, hard_limit=100) is QuotaProjectionState.EXCEEDED

    async def test_within_limit_or_unlimited_is_ok(self) -> None:
        """未达硬限为 `ok`；硬限为空（不限）同样为 `ok`。"""
        assert judge_quota_state(provided=True, usage=5, hard_limit=100) is QuotaProjectionState.OK
        assert judge_quota_state(provided=True, usage=10_000, hard_limit=None) is QuotaProjectionState.OK


class TestItemShape(UnitCase):
    """投影条目字段语义。"""

    async def test_optional_fields_default_to_none(self) -> None:
        """限额 / 用量 / 软硬限 / 更新时间 / 资源标识缺省为空（不是 0）。"""
        item = _item()

        assert (item.limit, item.usage, item.soft_limit, item.hard_limit) == (None, None, None, None)
        assert (item.updated_at, item.resource_type, item.resource_key) == (None, None, None)
        assert item.state is QuotaProjectionState.OK

    async def test_required_fields_are_enforced(self) -> None:
        """必填字段缺失即拒绝构造（契约形状不允许缺项）。"""
        with pytest.raises(ValidationError):
            QuotaProjectionItem.model_validate({"product_key": "alpha"})

    async def test_states_and_timeout_constants(self) -> None:
        """四态取值与取数超时就位。"""
        assert [state.value for state in QuotaProjectionState] == ["ok", "default", "unavailable", "exceeded"]
        assert DEFAULT_QUOTA_CALL_TIMEOUT == 5.0
