"""作业运行参数解析与容错回落（Kiwi 2893）。

为什么钉住：`[jobs]` 是运维可改的配置面，改错一个值不能把作业中心拖死——非法值一律回落代码默认
并记告警（不拒启、不裸跑）。另有两条关系型约束必须守住：① 租约必须大于心跳间隔的 3 倍，否则心跳
还没发出去租约就过期，同一作业会被另一个 worker 重复抢占；② `bool` 是 `int` 的子类，`True` 当
整数配置会让间隔变成 1 秒，必须显式拒绝。
"""

from __future__ import annotations

import pytest

from bms_core.core.config import JobSettings
from bms_core.jobs.limits import DEFAULT_LIMITS, JobLimits
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2893)


class TestValidSettings(UnitCase):
    """合法配置：原值直取。"""

    def test_values_are_taken_as_is(self) -> None:
        """配置给什么就用什么（不做二次换算）。"""
        limits = JobLimits(
            JobSettings(
                poll_interval_seconds=1.5,
                claim_batch_size=3,
                global_concurrency=2,
                per_tenant_concurrency=1,
                heartbeat_interval_seconds=10,
                lease_seconds=100,
                progress_interval_seconds=0.0,
                max_attempts_default=5,
                backoff_seconds_default=0,
                backoff_max_seconds=0,
                timeout_seconds_default=60,
                result_max_chars=100,
                error_max_chars=50,
                retention_days=7,
                shutdown_grace_seconds=0,
                tenant_cache_ttl_seconds=5,
            )
        )

        assert limits.poll_interval_seconds == 1.5
        assert limits.claim_batch_size == 3
        assert limits.global_concurrency == 2
        assert limits.per_tenant_concurrency == 1
        assert limits.heartbeat_interval_seconds == 10
        assert limits.lease_seconds == 100
        assert limits.progress_interval_seconds == 0.0
        assert limits.max_attempts_default == 5
        assert limits.backoff_seconds_default == 0
        assert limits.backoff_max_seconds == 0
        assert limits.timeout_seconds_default == 60
        assert limits.result_max_chars == 100
        assert limits.error_max_chars == 50
        assert limits.retention_days == 7
        assert limits.shutdown_grace_seconds == 0
        assert limits.tenant_cache_ttl_seconds == 5
        assert not limits.warnings

    def test_defaults_come_from_code_baseline(self) -> None:
        """未给配置时取代码默认基线。"""
        limits = JobLimits()

        assert limits.poll_interval_seconds == DEFAULT_LIMITS["poll_interval_seconds"]
        assert limits.claim_batch_size == DEFAULT_LIMITS["claim_batch_size"]
        assert limits.lease_seconds >= limits.heartbeat_interval_seconds * 3 + 1


class TestFallbacks(UnitCase):
    """非法值：回落代码默认并记告警（不抛错）。"""

    def test_bool_is_rejected_for_int_fields(self) -> None:
        """`True` 不得被当成 1（否则间隔变 1 秒、批量变 1 条）。"""
        settings = JobSettings.model_construct(claim_batch_size=True, global_concurrency=False)

        limits = JobLimits(settings)

        assert limits.claim_batch_size == DEFAULT_LIMITS["claim_batch_size"]
        assert limits.global_concurrency == DEFAULT_LIMITS["global_concurrency"]
        assert len(limits.warnings) == 2

    def test_zero_and_negative_are_rejected(self) -> None:
        """0 / 负数对「必须为正」的项回落默认。"""
        settings = JobSettings.model_construct(
            poll_interval_seconds=0,
            claim_batch_size=-1,
            max_attempts_default=0,
            result_max_chars=-5,
        )

        limits = JobLimits(settings)

        assert limits.poll_interval_seconds == DEFAULT_LIMITS["poll_interval_seconds"]
        assert limits.claim_batch_size == DEFAULT_LIMITS["claim_batch_size"]
        assert limits.max_attempts_default == DEFAULT_LIMITS["max_attempts_default"]
        assert limits.result_max_chars == DEFAULT_LIMITS["result_max_chars"]
        assert len(limits.warnings) == 4

    def test_non_numeric_is_rejected(self) -> None:
        """非数值（字符串 / None）回落默认并告警。"""
        settings = JobSettings.model_construct(poll_interval_seconds="fast", claim_batch_size=None)

        limits = JobLimits(settings)

        assert limits.poll_interval_seconds == DEFAULT_LIMITS["poll_interval_seconds"]
        assert limits.claim_batch_size == DEFAULT_LIMITS["claim_batch_size"]
        assert any("poll_interval_seconds" in item for item in limits.warnings)

    def test_shutdown_grace_rejects_negative(self) -> None:
        """非负整数项（停机宽限）拒绝负数并回落默认。"""
        limits = JobLimits(JobSettings.model_construct(shutdown_grace_seconds=-1))

        assert limits.shutdown_grace_seconds == DEFAULT_LIMITS["shutdown_grace_seconds"]
        assert any("shutdown_grace_seconds" in item for item in limits.warnings)

    def test_negative_float_is_rejected(self) -> None:
        """非负浮点项拒绝负数与布尔。"""
        settings = JobSettings.model_construct(progress_interval_seconds=-1.0, heartbeat_interval_seconds=True)

        limits = JobLimits(settings)

        assert limits.progress_interval_seconds == DEFAULT_LIMITS["progress_interval_seconds"]
        assert limits.heartbeat_interval_seconds == DEFAULT_LIMITS["heartbeat_interval_seconds"]

    def test_lease_is_raised_above_heartbeat(self) -> None:
        """租约小于「心跳 × 3 + 1」时抬到下限并告警（防重复抢占）。"""
        settings = JobSettings.model_construct(heartbeat_interval_seconds=10, lease_seconds=5)

        limits = JobLimits(settings)

        assert limits.lease_seconds == 31
        assert any("lease_seconds" in item for item in limits.warnings)


class TestPlainFields(UnitCase):
    """普通字段：信道缺省、开关与执行者标识。"""

    def test_change_channel_default_and_override(self) -> None:
        """未配置信道时取缺省名，配置后原样使用。"""
        assert JobLimits().change_channel == "bms:global:job:changed"
        assert JobLimits(JobSettings(change_channel="custom")).change_channel == "custom"

    def test_enabled_and_worker_id(self) -> None:
        """开关与执行者标识原样透出（缺省空串表示按宿主派生）。"""
        assert JobLimits().worker_id == ""
        assert JobLimits(JobSettings(worker_id="w-1", enabled=False)).worker_id == "w-1"
        assert JobLimits(JobSettings(worker_id="w-1", enabled=False)).enabled is False
