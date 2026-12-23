"""开放接口限流与配额扣减告警测试（阶段十 03_01；Kiwi 3623）。

覆盖：
- `OpenQuotaGuard.acquire`：业务前 consume(open_calls, 1)；达阈值（含边界）写 `open_quota_alert` 日志与
  `bms_open_quota_alert_total` 计数；无配额行（`limit_value=None`）不告警不限制；82005 / `allowed=False`
  超限转 `OpenQuotaExceededError`（81110/429）并写 `open_quota_exceeded` 日志与
  `bms_open_quota_exceeded_total` 计数；配额服务不可用 10007 透传并告警日志；
- 按日惰性重置：跨日首个调用经锁执行 `check(open_calls, 1)` 读取用量（含 82005 `data.used`）→
  `release(used)` 归零 → 写当日标记 → 再 consume；同日后续仅 consume；无配额行跳过 release；
  锁未获取跳过本次重置；锁获取异常 / Redis 不可用 10012、锁释放失败只告警；重置失败 fail-closed
  且不写日标记；
- 指标器为 None 时空操作；注入固定时间 / 缺省取 UTC 今日两条路径。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import (
    OpenQuotaExceededError,
    RedisUnavailableError,
    ServiceUnavailableError,
)
from bms_core.lock.base import DEFAULT_LOCK_TTL, DEFAULT_WAIT
from bms_core.lock.memory import MemoryDistributedLock
from bms_core.metrics.base import BaseMetrics
from bms_core.tenant_module.quota import TenantQuotaClient
from bms_open.domains.open.services.open_quota import (
    OPEN_QUOTA_DAY_TTL,
    OPEN_QUOTA_RESET_LOCK_TTL,
    QUOTA_ALERT_METRIC,
    QUOTA_EXCEEDED_METRIC,
    OpenQuotaGuard,
    build_open_quota_day_key,
    build_open_quota_reset_lock_key,
)
from tests_support.identity import ScriptedServiceClient
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3623)

_TENANT = "1001"
_CHECK = "/api/v1/tenant/internal/quotas/check"
_CONSUME = "/api/v1/tenant/internal/quotas/consume"
_RELEASE = "/api/v1/tenant/internal/quotas/release"
_TODAY = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)
_TODAY_TEXT = "2026-12-23"


class _RecordingMetrics(BaseMetrics):
    """记录计数器调用的指标替身。"""

    auto_register = False

    def __init__(self) -> None:
        self.counters: ConcurrentStableList[tuple[str, float]] = ConcurrentStableList()

    async def counter(self, name: str, *, value: float = 1.0, labels: Any = None) -> None:
        """记录计数（忽略标签）。"""
        del labels
        self.counters.add((name, value))

    async def gauge(self, name: str, *, value: float, labels: Any = None) -> None:
        """未使用。"""
        del name, value, labels

    async def histogram(self, name: str, *, value: float, labels: Any = None) -> None:
        """未使用。"""
        del name, value, labels


class _FakeRedis:
    """最小异步 Redis：读日标记 / 写日标记，可预置错误。"""

    def __init__(
        self, *, value: object = None, get_error: Exception | None = None, set_error: Exception | None = None
    ) -> None:
        self.value = value
        self.get_error = get_error
        self.set_error = set_error
        self.store: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        self.ttls: ConcurrentStableDict[str, int] = ConcurrentStableDict()

    async def get(self, key: str) -> object:
        """读键（预置错误优先，其次 store，再回落初始值）。"""
        if self.get_error is not None:
            raise self.get_error
        if key in self.store:
            return self.store.get(key)
        return self.value

    async def set(self, key: str, value: str, *, ex: int | None = None) -> bool:
        """写键（可预置错误）。"""
        if self.set_error is not None:
            raise self.set_error
        self.store.set(key, value)
        if ex is not None:
            self.ttls.set(key, ex)
        return True


class _BusyLock(MemoryDistributedLock):
    """未取到锁（返回 None）的锁替身。"""

    async def acquire(self, key: str, *, ttl: int = DEFAULT_LOCK_TTL, wait: float = DEFAULT_WAIT) -> str | None:
        """恒返回 None。"""
        del key, ttl, wait
        return None


class _AcquireErrorLock(MemoryDistributedLock):
    """获取锁抛普通异常的替身。"""

    async def acquire(self, key: str, *, ttl: int = DEFAULT_LOCK_TTL, wait: float = DEFAULT_WAIT) -> str | None:
        """抛普通异常。"""
        del key, ttl, wait
        raise OSError("lock down")


class _AcquireUnavailableLock(MemoryDistributedLock):
    """获取锁抛 RedisUnavailableError 的替身。"""

    async def acquire(self, key: str, *, ttl: int = DEFAULT_LOCK_TTL, wait: float = DEFAULT_WAIT) -> str | None:
        """抛标准不可用异常。"""
        del key, ttl, wait
        raise RedisUnavailableError("lock unavailable")


class _ReleaseErrorLock(MemoryDistributedLock):
    """释放锁抛普通异常的替身。"""

    async def release(self, key: str, token: str) -> bool:
        """抛普通异常。"""
        del key, token
        raise RuntimeError("release down")


class _MarkOnAcquireLock(MemoryDistributedLock):
    """获取锁时写入今日日标记的锁替身（模拟其他实例已完成重置）。"""

    def __init__(self, day_key: str, redis: _FakeRedis) -> None:
        """初始化绑定日标记键与假 Redis。"""
        super().__init__()
        self._day_key = day_key
        self._redis = redis

    async def acquire(self, key: str, *, ttl: int = DEFAULT_LOCK_TTL, wait: float = DEFAULT_WAIT) -> str | None:
        """获取前写入今日标记再走真实锁获取。"""
        self._redis.store.set(self._day_key, _TODAY_TEXT)
        return await super().acquire(key, ttl=ttl, wait=wait)


def _data(*, allowed: bool = True, used_value: int = 1, limit_value: int | None = 10) -> Any:
    """构造合法配额响应体。"""
    return {"code": 0, "data": {"allowed": allowed, "used_value": used_value, "limit_value": limit_value}}


def _exceeded(*, used: object = 10, limit: object = 10) -> Any:
    """构造 82005 配额超限响应体。"""
    return {"code": 82005, "data": {"quota_key": "open_calls", "used": used, "limit": limit}}


def _assert_logged(capsys: Any, event: str, *fragments: str) -> None:
    """断言捕获的日志文本包含事件名与指定片段（控制台文本日志）。"""
    captured = capsys.readouterr()
    text = str(getattr(captured, "out", "")) + str(getattr(captured, "err", ""))
    assert event in text
    for fragment in fragments:
        assert fragment in text


def _guard(
    stub: ScriptedServiceClient,
    *,
    redis: Any = None,
    lock: Any = None,
    metrics: Any = None,
    now: Any = None,
) -> OpenQuotaGuard:
    """构造配额守卫（默认注入固定时间与内存 Redis / 锁）。"""
    quota = TenantQuotaClient(stub, tenant_id=_TENANT, tenant_code="demo")
    return OpenQuotaGuard(
        quota=quota,
        lock=lock if lock is not None else MemoryDistributedLock(),
        metrics=metrics,
        redis=redis if redis is not None else cast("Any", _FakeRedis(value=_TODAY_TEXT)),
        now=now if now is not None else (lambda: _TODAY),
    )


class TestQuotaAcquire(ServiceUnitCase):
    """扣减 / 超限 / 告警 / 下游不可用与指标分支。"""

    async def test_consume_under_threshold_no_alert(self) -> None:
        """未达阈值：仅 consume(1)，无告警指标；未达阈值的用量不告警。"""
        stub = ScriptedServiceClient()
        stub.respond(_CONSUME, body=_data(used_value=7, limit_value=10))
        metrics = _RecordingMetrics()
        guard = _guard(stub, metrics=metrics)

        await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        assert [request.path for request in stub.requests] == [_CONSUME]
        body = stub.requests[0].json_body
        assert body is not None
        assert body.get("quota_key") == "open_calls"
        assert body.get("amount") == 1
        assert list(metrics.counters) == []

    @pytest.mark.parametrize(("used_value", "limit_value"), ((8, 10), (9, 10), (10, 10)))
    async def test_alert_threshold_reached_logs_and_counts(self, used_value: int, limit_value: int) -> None:
        """达阈值（含边界 used*100 >= limit*threshold）写告警日志与计数指标。"""
        stub = ScriptedServiceClient()
        stub.respond(_CONSUME, body=_data(used_value=used_value, limit_value=limit_value))
        metrics = _RecordingMetrics()
        guard = _guard(stub, metrics=metrics)

        await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        assert list(metrics.counters) == [(QUOTA_ALERT_METRIC, 1.0)]
        _assert_logged(self.capsys, "open_quota_alert", _TENANT, str(used_value), str(limit_value))

    async def test_no_quota_row_no_alert_no_limit(self) -> None:
        """无配额行（limit_value=None）：放行且不告警。"""
        stub = ScriptedServiceClient()
        stub.respond(_CONSUME, body=_data(used_value=999, limit_value=None))
        metrics = _RecordingMetrics()
        guard = _guard(stub, metrics=metrics)

        await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        assert list(metrics.counters) == []

    async def test_alert_without_metrics_still_logs(self) -> None:
        """指标器为 None 时告警仍写日志、不报错。"""
        stub = ScriptedServiceClient()
        stub.respond(_CONSUME, body=_data(used_value=10, limit_value=10))
        guard = _guard(stub, metrics=None)

        await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        _assert_logged(self.capsys, "open_quota_alert", _TENANT)

    async def test_quota_exceeded_raises_and_records(self) -> None:
        """82005 超限 → OpenQuotaExceededError（81110/429）并写日志 / 计数 / data。"""
        stub = ScriptedServiceClient()
        stub.respond(_CONSUME, body=_exceeded(used=10, limit=10))
        metrics = _RecordingMetrics()
        guard = _guard(stub, metrics=metrics)

        with pytest.raises(OpenQuotaExceededError) as exc:
            await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        self.assert_error(exc.value, code=81110)
        assert exc.value.http_status == 429
        assert exc.value.data == {"quota_key": "open_calls", "limit": 10, "used": 10}
        assert list(metrics.counters) == [(QUOTA_EXCEEDED_METRIC, 1.0)]
        _assert_logged(self.capsys, "open_quota_exceeded", _TENANT, "open_calls")

    @pytest.mark.parametrize("data", (None, ["bad"], {"used": True, "limit": -1}, {"used": "x", "limit": "y"}))
    async def test_exceeded_payload_invalid_defaults_zero(self, data: object) -> None:
        """超限响应 data 缺失 / 非法：限额与用量回落 0 且仍 81110。"""
        stub = ScriptedServiceClient()
        stub.respond(_CONSUME, body={"code": 82005, "data": data})
        guard = _guard(stub, metrics=_RecordingMetrics())

        with pytest.raises(OpenQuotaExceededError) as exc:
            await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        self.assert_error(exc.value, code=81110)
        assert exc.value.http_status == 429
        assert exc.value.data == {"quota_key": "open_calls", "limit": 0, "used": 0}

    async def test_allowed_false_defensive_exceeded(self) -> None:
        """响应 code=0 但 allowed=False → 按超限拒绝（81110）并计数。"""
        stub = ScriptedServiceClient()
        stub.respond(_CONSUME, body={"code": 0, "data": {"allowed": False, "used_value": 5, "limit_value": None}})
        metrics = _RecordingMetrics()
        guard = _guard(stub, metrics=metrics)

        with pytest.raises(OpenQuotaExceededError) as exc:
            await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        self.assert_error(exc.value, code=81110)
        assert exc.value.http_status == 429
        assert exc.value.data == {"quota_key": "open_calls", "limit": 0, "used": 5}
        assert list(metrics.counters) == [(QUOTA_EXCEEDED_METRIC, 1.0)]

    async def test_quota_unavailable_fails_closed(self) -> None:
        """配额服务不可用（503）→ 10007 透传并写告警日志。"""
        stub = ScriptedServiceClient()
        stub.respond(_CONSUME, status_code=503, body={"code": 1})
        guard = _guard(stub, metrics=_RecordingMetrics())

        with pytest.raises(ServiceUnavailableError) as exc:
            await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        self.assert_error(exc.value, code=10007)
        assert exc.value.http_status == 503
        _assert_logged(self.capsys, "open_quota_unavailable", _TENANT)


class TestDailyReset(ServiceUnitCase):
    """按日惰性重置与锁 / Redis 失败语义。"""

    async def test_first_call_of_day_resets_then_consumes(self) -> None:
        """跨日首调用：check(1) 读用量 → release(used) → 写日标记 → consume；同日后续仅 consume。"""
        stub = ScriptedServiceClient()
        stub.respond(_CHECK, body=_data(used_value=5, limit_value=10))
        stub.respond(_RELEASE, body=_data(used_value=0, limit_value=10))
        stub.respond(_CONSUME, body=_data(used_value=1, limit_value=10))
        redis = _FakeRedis(value=None)
        lock = MemoryDistributedLock()
        guard = _guard(stub, redis=redis, lock=lock, metrics=_RecordingMetrics())

        await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        assert [request.path for request in stub.requests] == [_CHECK, _RELEASE, _CONSUME]
        release_body = stub.requests[1].json_body
        assert release_body is not None
        assert dict(release_body) == {"tenant_id": 1001, "quota_key": "open_calls", "amount": 5}
        day_key = build_open_quota_day_key(tenant_id=_TENANT)
        assert day_key == f"bms:{_TENANT}:open:quota:reset_day"
        assert redis.store.get(day_key) == _TODAY_TEXT
        assert redis.ttls.get(day_key) == OPEN_QUOTA_DAY_TTL == 172800
        lock_key = build_open_quota_reset_lock_key(tenant_id=_TENANT)
        assert lock_key == f"bms:{_TENANT}:lock:open:quota:reset"
        assert await lock.acquire(lock_key, ttl=OPEN_QUOTA_RESET_LOCK_TTL) is not None

        await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        assert [request.path for request in stub.requests] == [_CHECK, _RELEASE, _CONSUME, _CONSUME]

    async def test_reset_reads_used_from_exceeded_payload(self) -> None:
        """check 返回 82005 时从 data.used 读用量并 release 归零。"""
        stub = ScriptedServiceClient()
        stub.respond(_CHECK, body=_exceeded(used=10, limit=10))
        stub.respond(_RELEASE, body=_data(used_value=0, limit_value=10))
        stub.respond(_CONSUME, body=_data(used_value=1, limit_value=10))
        redis = _FakeRedis(value=None)
        guard = _guard(stub, redis=redis, metrics=_RecordingMetrics())

        await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        assert [request.path for request in stub.requests] == [_CHECK, _RELEASE, _CONSUME]
        release_body = stub.requests[1].json_body
        assert release_body is not None
        assert release_body.get("amount") == 10
        assert redis.store.get(build_open_quota_day_key(tenant_id=_TENANT)) == _TODAY_TEXT

    async def test_reset_skips_release_when_no_usage_or_no_quota_row(self) -> None:
        """check 用量 0 或无配额行（limit=None）均跳过 release；无配额行读取不触发 release。"""
        for check_body in (_data(used_value=0, limit_value=10), _data(used_value=5, limit_value=None)):
            stub = ScriptedServiceClient()
            stub.respond(_CHECK, body=check_body)
            stub.respond(_CONSUME, body=_data(used_value=1, limit_value=10))
            redis = _FakeRedis(value=None)
            guard = _guard(stub, redis=redis, metrics=_RecordingMetrics())

            await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

            assert [request.path for request in stub.requests] == [_CHECK, _CONSUME]
            assert redis.store.get(build_open_quota_day_key(tenant_id=_TENANT)) == _TODAY_TEXT

    async def test_reset_skips_when_lock_busy(self) -> None:
        """锁未获取（竞争）跳过本次重置，仅继续 consume。"""
        stub = ScriptedServiceClient()
        stub.respond(_CONSUME, body=_data(used_value=1, limit_value=10))
        redis = _FakeRedis(value=None)
        guard = _guard(stub, redis=redis, lock=_BusyLock(), metrics=_RecordingMetrics())

        await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        assert [request.path for request in stub.requests] == [_CONSUME]
        assert build_open_quota_day_key(tenant_id=_TENANT) not in redis.store
        _assert_logged(self.capsys, "open_quota_reset_skipped", _TENANT)

    async def test_day_key_recheck_skip_after_lock(self) -> None:
        """获取锁后复核日标记已为今日：跳过重置直接 consume。"""
        stub = ScriptedServiceClient()
        stub.respond(_CONSUME, body=_data(used_value=1, limit_value=10))
        redis = _FakeRedis(value=None)
        day_key = build_open_quota_day_key(tenant_id=_TENANT)
        guard = _guard(stub, redis=redis, lock=_MarkOnAcquireLock(day_key, redis), metrics=_RecordingMetrics())

        await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        assert [request.path for request in stub.requests] == [_CONSUME]

    async def test_day_marker_bytes_and_non_str_values(self) -> None:
        """日标记值为 bytes 今日 / 非字符串（转 str 后不等今日）均走对应分支。"""
        bytes_redis = _FakeRedis(value=_TODAY_TEXT.encode())
        stub_bytes = ScriptedServiceClient()
        stub_bytes.respond(_CONSUME, body=_data(used_value=1, limit_value=10))
        guard_bytes = _guard(stub_bytes, redis=bytes_redis, metrics=_RecordingMetrics())
        await guard_bytes.acquire(tenant_id=_TENANT, threshold_percent=80)
        assert [request.path for request in stub_bytes.requests] == [_CONSUME]

        int_redis = _FakeRedis(value=20261223)
        stub_int = ScriptedServiceClient()
        stub_int.respond(_CHECK, body=_data(used_value=0, limit_value=10))
        stub_int.respond(_CONSUME, body=_data(used_value=1, limit_value=10))
        guard_int = _guard(stub_int, redis=int_redis, metrics=_RecordingMetrics())
        await guard_int.acquire(tenant_id=_TENANT, threshold_percent=80)
        assert [request.path for request in stub_int.requests] == [_CHECK, _CONSUME]

    async def test_reset_redis_unavailable_and_lock_errors_fail_closed(self) -> None:
        """日标记读异常 / 写异常 / 锁异常 → 10012/503；锁释放失败仅告警不影响消费。"""
        stub = ScriptedServiceClient()
        stub.respond(_CHECK, body=_data(used_value=0, limit_value=10))
        stub.respond(_CONSUME, body=_data(used_value=1, limit_value=10))
        guard_get = _guard(stub, redis=_FakeRedis(get_error=OSError("down")), metrics=_RecordingMetrics())
        with pytest.raises(RedisUnavailableError) as exc:
            await guard_get.acquire(tenant_id=_TENANT, threshold_percent=80)
        self.assert_error(exc.value, code=10012)
        assert exc.value.http_status == 503

        guard_get_unavail = _guard(
            stub,
            redis=_FakeRedis(get_error=RedisUnavailableError("down")),
            metrics=_RecordingMetrics(),
        )
        with pytest.raises(RedisUnavailableError):
            await guard_get_unavail.acquire(tenant_id=_TENANT, threshold_percent=80)

        stub2 = ScriptedServiceClient()
        stub2.respond(_CHECK, body=_data(used_value=0, limit_value=10))
        stub2.respond(_CONSUME, body=_data(used_value=1, limit_value=10))
        guard_set = _guard(stub2, redis=_FakeRedis(set_error=OSError("down")), metrics=_RecordingMetrics())
        with pytest.raises(RedisUnavailableError) as exc_set:
            await guard_set.acquire(tenant_id=_TENANT, threshold_percent=80)
        self.assert_error(exc_set.value, code=10012)
        assert exc_set.value.http_status == 503
        assert [request.path for request in stub2.requests] == [_CHECK]

        guard_set_unavail = _guard(
            stub2,
            redis=_FakeRedis(set_error=RedisUnavailableError("down")),
            metrics=_RecordingMetrics(),
        )
        with pytest.raises(RedisUnavailableError):
            await guard_set_unavail.acquire(tenant_id=_TENANT, threshold_percent=80)

        guard_lock_err = _guard(
            stub,
            redis=_FakeRedis(value=None),
            lock=_AcquireErrorLock(),
            metrics=_RecordingMetrics(),
        )
        with pytest.raises(RedisUnavailableError) as exc_lock:
            await guard_lock_err.acquire(tenant_id=_TENANT, threshold_percent=80)
        self.assert_error(exc_lock.value, code=10012)
        assert exc_lock.value.http_status == 503

        guard_lock_unavail = _guard(
            stub,
            redis=_FakeRedis(value=None),
            lock=_AcquireUnavailableLock(),
            metrics=_RecordingMetrics(),
        )
        with pytest.raises(RedisUnavailableError):
            await guard_lock_unavail.acquire(tenant_id=_TENANT, threshold_percent=80)

        released = ScriptedServiceClient()
        released.respond(_CHECK, body=_data(used_value=0, limit_value=10))
        released.respond(_CONSUME, body=_data(used_value=1, limit_value=10))
        guard_release = _guard(
            released,
            redis=_FakeRedis(value=None),
            lock=_ReleaseErrorLock(),
            metrics=_RecordingMetrics(),
        )
        await guard_release.acquire(tenant_id=_TENANT, threshold_percent=80)
        assert [request.path for request in released.requests] == [_CHECK, _CONSUME]
        _assert_logged(self.capsys, "open_quota_reset_release_failed", _TENANT)

    async def test_reset_quota_failures_fail_closed_without_marker(self) -> None:
        """重置期间 check / release 失败 fail-closed 且不写今日标记、不进入 consume。"""
        stub_check_fail = ScriptedServiceClient()
        stub_check_fail.respond(_CHECK, status_code=503, body={"code": 1})
        redis = _FakeRedis(value=None)
        guard = _guard(stub_check_fail, redis=redis, metrics=_RecordingMetrics())
        with pytest.raises(ServiceUnavailableError) as exc:
            await guard.acquire(tenant_id=_TENANT, threshold_percent=80)
        self.assert_error(exc.value, code=10007)
        assert exc.value.http_status == 503
        assert build_open_quota_day_key(tenant_id=_TENANT) not in redis.store
        _assert_logged(self.capsys, "open_quota_reset_failed", _TENANT)

        stub_release_fail = ScriptedServiceClient()
        stub_release_fail.respond(_CHECK, body=_data(used_value=5, limit_value=10))
        stub_release_fail.respond(_RELEASE, status_code=503, body={"code": 1})
        redis_release = _FakeRedis(value=None)
        guard_release = _guard(stub_release_fail, redis=redis_release, metrics=_RecordingMetrics())
        with pytest.raises(ServiceUnavailableError) as exc_release:
            await guard_release.acquire(tenant_id=_TENANT, threshold_percent=80)
        self.assert_error(exc_release.value, code=10007)
        assert exc_release.value.http_status == 503
        assert build_open_quota_day_key(tenant_id=_TENANT) not in redis_release.store

    async def test_reset_skips_release_when_exceeded_used_zero(self) -> None:
        """check 返回 82005 但 data 缺失（used=0）：跳过 release 写日标记后继续 consume。"""
        stub = ScriptedServiceClient()
        stub.respond(_CHECK, body={"code": 82005, "data": None})
        stub.respond(_CONSUME, body=_data(used_value=1, limit_value=10))
        redis = _FakeRedis(value=None)
        guard = _guard(stub, redis=redis, metrics=_RecordingMetrics())

        await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        assert [request.path for request in stub.requests] == [_CHECK, _CONSUME]

    async def test_default_now_uses_utc_today(self) -> None:
        """未注入 now 时按 UTC 今日生成日标记（覆盖缺省分支）。"""
        stub = ScriptedServiceClient()
        stub.respond(_CHECK, body=_data(used_value=0, limit_value=10))
        stub.respond(_CONSUME, body=_data(used_value=1, limit_value=10))
        redis = _FakeRedis(value=None)
        quota = TenantQuotaClient(stub, tenant_id=_TENANT, tenant_code="demo")
        guard = OpenQuotaGuard(quota=quota, lock=MemoryDistributedLock(), metrics=None, redis=cast("Any", redis))

        await guard.acquire(tenant_id=_TENANT, threshold_percent=80)

        assert redis.store.get(build_open_quota_day_key(tenant_id=_TENANT)) == datetime.now(UTC).strftime("%Y-%m-%d")
