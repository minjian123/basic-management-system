"""客户端重试（Kiwi 2663）：退避抖动、调用链预算、Retry-After 与六步判定。

为什么这层要测：重试是「放大副作用的装置」，判错一次就把一次故障放大成 N 次写入：
① 非幂等且无键仍重试 → 同一笔支付被扣两次；
② `unknown`（超时）当成普通瞬时故障 → 结果可能已生效，重试等于重复提交；
③ 预算不随调用链共享 → A→B→C 各重试 2 次凑成 8 次；
④ 退避无下限 / 无封顶 → 立即重试打满对端，或一次退避 10 分钟把请求挂死。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.msgclient.constants import (
    RPC_CIRCUIT_FAILURE_THRESHOLD,
    RPC_CIRCUIT_HALF_OPEN_MAX_CALLS,
    RPC_CIRCUIT_OPEN_MS,
    RPC_CIRCUIT_WINDOW_MS,
    RPC_RETRY_BASE_MS,
    RPC_RETRY_CAP_MS,
    RPC_RETRY_MAX_ATTEMPTS,
    RPC_RETRY_MAX_BUDGET,
    RPC_RETRY_MULTIPLIER,
)
from bms_core.msgclient.errors import ErrorCategory
from bms_core.msgclient.retry import (
    CircuitPolicy,
    JitterMode,
    RetryBudget,
    RetryPolicy,
    RpcRetryBlockedError,
    SystemClock,
    SystemJitter,
    acquire_budget,
    compute_backoff_ms,
    decide_retry,
    parse_retry_after,
    release_budget,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2663)


class _Jitter:
    """固定抖动源：记录取值区间并按给定值返回（可越界以验证夹取）。"""

    def __init__(self, value: int) -> None:
        self.value = value
        self.calls: ConcurrentStableList[tuple[int, int]] = ConcurrentStableList()

    def uniform(self, low: int, high: int) -> int:
        self.calls.add((low, high))
        return self.value


@dataclass(frozen=True)
class _Error:
    """RpcCallError 的结构替身（判定只读 category / retryable）。"""

    category: ErrorCategory
    retryable: bool = True


class TestPolicies(UnitCase):
    """策略值对象缺省值。"""

    def test_retry_policy_defaults(self) -> None:
        policy = RetryPolicy()

        assert policy.max_retries == RPC_RETRY_MAX_ATTEMPTS
        assert policy.base_ms == RPC_RETRY_BASE_MS
        assert policy.multiplier == RPC_RETRY_MULTIPLIER
        assert policy.cap_ms == RPC_RETRY_CAP_MS
        assert policy.jitter is JitterMode.FULL
        assert policy.max_budget == RPC_RETRY_MAX_BUDGET
        assert policy.auto_idempotency_key is True

    def test_circuit_policy_defaults(self) -> None:
        policy = CircuitPolicy()

        assert policy.failure_threshold == RPC_CIRCUIT_FAILURE_THRESHOLD
        assert policy.window_ms == RPC_CIRCUIT_WINDOW_MS
        assert policy.open_ms == RPC_CIRCUIT_OPEN_MS
        assert policy.half_open_max_calls == RPC_CIRCUIT_HALF_OPEN_MAX_CALLS

    def test_jitter_modes(self) -> None:
        assert JitterMode.FULL == "full"
        assert JitterMode.NONE == "none"

    def test_budget_consumes(self) -> None:
        budget = RetryBudget(2)

        budget.consume()

        assert budget.remaining == 1


class TestBudgetScope(UnitCase):
    """调用链预算：新建、复用、解绑。"""

    def test_new_budget_is_bound_and_released(self) -> None:
        policy = RetryPolicy(max_retries=3, max_budget=10)

        budget, token = acquire_budget(policy)
        try:
            assert budget.remaining == 3
            assert token is not None
            nested, nested_token = acquire_budget(policy)
            assert nested is budget
            assert nested_token is None
        finally:
            release_budget(token)

        fresh, fresh_token = acquire_budget(policy)
        try:
            assert fresh is not budget
        finally:
            release_budget(fresh_token)

    def test_budget_capped_by_max_budget(self) -> None:
        budget, token = acquire_budget(RetryPolicy(max_retries=9, max_budget=2))
        try:
            assert budget.remaining == 2
        finally:
            release_budget(token)

    def test_release_none_is_noop(self) -> None:
        release_budget(None)


class TestSystemPorts(UnitCase):
    """生产时钟与抖动源。"""

    async def test_system_clock(self) -> None:
        clock = SystemClock()

        assert clock.now_ms() >= 0
        await clock.sleep_ms(0)

    def test_system_jitter_range(self) -> None:
        jitter = SystemJitter()

        for _ in range(20):
            assert 5 <= jitter.uniform(5, 7) <= 7


class TestRetryAfter(UnitCase):
    """Retry-After 解析：只认十进制秒、大小写不敏感。"""

    def test_parses_seconds(self) -> None:
        assert parse_retry_after((("Retry-After", "2"),)) == 2000

    def test_name_is_case_insensitive(self) -> None:
        assert parse_retry_after((("retry-after", "1"),)) == 1000

    def test_ignores_other_headers(self) -> None:
        assert parse_retry_after((("X-Other", "5"), ("Retry-After", "3"))) == 3000

    @pytest.mark.parametrize("value", ["-1", "1.5", "Wed, 21 Oct 2015 07:28:00 GMT", "  "])
    def test_invalid_values_return_none(self, value: str) -> None:
        assert parse_retry_after((("Retry-After", value),)) is None

    def test_missing_header(self) -> None:
        assert parse_retry_after(()) is None


class TestBackoff(UnitCase):
    """指数退避 + 封顶 + 抖动夹取。"""

    def test_none_jitter_uses_baseline(self) -> None:
        policy = RetryPolicy(base_ms=100, multiplier=2, cap_ms=1000, jitter=JitterMode.NONE)

        assert compute_backoff_ms(1, policy, _Jitter(999)) == 100
        assert compute_backoff_ms(3, policy, _Jitter(999)) == 400

    def test_baseline_is_capped(self) -> None:
        policy = RetryPolicy(base_ms=100, multiplier=10, cap_ms=500, jitter=JitterMode.NONE)

        assert compute_backoff_ms(5, policy, _Jitter(1)) == 500

    def test_full_jitter_within_range(self) -> None:
        policy = RetryPolicy(base_ms=100, multiplier=2, cap_ms=1000)
        jitter = _Jitter(150)

        assert compute_backoff_ms(2, policy, jitter) == 150
        assert jitter.calls.to_list() == [(1, 200)]

    def test_full_jitter_clamps_out_of_range_source(self) -> None:
        policy = RetryPolicy(base_ms=100, multiplier=2, cap_ms=1000)

        assert compute_backoff_ms(2, policy, _Jitter(10_000)) == 200
        assert compute_backoff_ms(2, policy, _Jitter(0)) == 1

    def test_cap_never_zero(self) -> None:
        policy = RetryPolicy(base_ms=0, multiplier=2, cap_ms=0)

        assert compute_backoff_ms(1, policy, _Jitter(0)) == 1


class TestDecideRetry(UnitCase):
    """六步判定顺序与阻止语义。"""

    def _decide(
        self,
        error: object,
        *,
        attempts: int = 0,
        policy: RetryPolicy | None = None,
        budget: RetryBudget | None = None,
        idempotency_key: str | None = "k-1",
        idempotent: bool = False,
        retry_after_ms: int | None = None,
        jitter: _Jitter | None = None,
    ) -> Any:
        return decide_retry(
            error,
            attempts=attempts,
            policy=policy or RetryPolicy(base_ms=100, multiplier=2, cap_ms=1000, jitter=JitterMode.NONE),
            budget=budget or RetryBudget(3),
            idempotency_key=idempotency_key,
            idempotent=idempotent,
            retry_after_ms=retry_after_ms,
            jitter=jitter or _Jitter(50),
        )

    @pytest.mark.parametrize(
        "category",
        [ErrorCategory.PARAM_ERROR, ErrorCategory.BUSINESS_REJECT, ErrorCategory.SERVER_BUG],
    )
    def test_non_retryable_categories(self, category: ErrorCategory) -> None:
        assert self._decide(_Error(category)) is None

    def test_unknown_without_key_is_not_retried(self) -> None:
        assert self._decide(_Error(ErrorCategory.UNKNOWN), idempotency_key=None, idempotent=True) is None

    def test_unknown_with_key_is_retried(self) -> None:
        decision = self._decide(_Error(ErrorCategory.UNKNOWN))

        assert decision is not None
        assert decision.delay_ms == 100

    def test_transient_must_be_retryable(self) -> None:
        assert self._decide(_Error(ErrorCategory.TRANSIENT, retryable=False)) is None

    def test_transient_retryable_passes(self) -> None:
        assert self._decide(_Error(ErrorCategory.TRANSIENT)) is not None

    def test_attempts_exhausted(self) -> None:
        policy = RetryPolicy(max_retries=1, base_ms=100, multiplier=2, cap_ms=1000, jitter=JitterMode.NONE)

        assert self._decide(_Error(ErrorCategory.TRANSIENT), attempts=1, policy=policy) is None

    def test_budget_exhausted(self) -> None:
        assert self._decide(_Error(ErrorCategory.TRANSIENT), budget=RetryBudget(0)) is None

    def test_non_idempotent_without_key_is_blocked(self) -> None:
        with pytest.raises(RpcRetryBlockedError) as caught:
            self._decide(_Error(ErrorCategory.TRANSIENT), idempotency_key=None, idempotent=False)

        assert isinstance(caught.value.error, _Error)
        assert caught.value.code == 0

    def test_declared_idempotent_allows_retry_without_key(self) -> None:
        assert self._decide(_Error(ErrorCategory.TRANSIENT), idempotency_key=None, idempotent=True) is not None

    def test_retry_after_takes_max_and_caps(self) -> None:
        decision = self._decide(_Error(ErrorCategory.TRANSIENT), retry_after_ms=800)
        assert decision is not None and decision.delay_ms == 800

        capped = self._decide(_Error(ErrorCategory.TRANSIENT), retry_after_ms=99_999)
        assert capped is not None and capped.delay_ms == 1000

    def test_missing_error_attributes_default_to_server_bug(self) -> None:
        assert self._decide(object()) is None

    def test_zero_retry_after_is_ignored(self) -> None:
        decision = self._decide(_Error(ErrorCategory.TRANSIENT), retry_after_ms=0)

        assert decision is not None and decision.delay_ms == 100
