"""网络回调重试调度与端到端测试（阶段十 04_02；Kiwi 用例 3635）。

覆盖：推送记录状态机（退避公式 / 耗尽 / 失败计数 / 成功清零 / 自动停用 / 密钥异常不计停用 /
订阅停用与软删终止）；重试扫描（到期筛选 / 租约抢占 / 跳过 / 积压指标 / 状态冲突）；手动重试
由同一扫描拾取重推；`open.webhook.retry` 作业 handler 与默认服务工厂；`wf.*` 七事件端到端
（按契约构造七条真实信封写入真实 `SqlOutboxStore` 发件箱 → 真实消费处理器 → 真实 httpx 出站
→ 本机回环 HTTP 回调桩接收并验签通过；失败场景退避重试、耗尽、自动停用与重复消费不重复推送）。
"""

from __future__ import annotations

import json
import threading
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast

import pytest
from sqlalchemy import delete, select

from bms_core.circuit.null import NullCircuitBreaker
from bms_core.config.open_config import OpenConfig
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import OpenSettings, Settings
from bms_core.core.security import SignatureCodec
from bms_core.db.session import DbSession
from bms_core.db.tenant import TenantContext
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.events.base import EventEnvelope
from bms_core.events.platform_events import register_platform_event_contracts
from bms_core.jobs.base import JobContext
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_core.models.outbox import SysOutbox
from bms_core.outbound.httpx_client import HttpxHttpClient, HttpxWebhookSender
from bms_core.outbound.webhook import BaseWebhookSender, WebhookResult
from bms_core.outbox.store import SqlOutboxStore
from bms_core.schemas.pagination import BasePageQuery
from bms_core.security.aesgcm import AesGcmSecretCipher
from bms_open.domains.open.models.webhook import SysWebhook, SysWebhookLog
from bms_open.domains.open.repositories.webhook import SysWebhookLogRepository, SysWebhookRepository, serialize_events
from bms_open.domains.open.services import webhook_retry_job as job_module
from bms_open.domains.open.services.webhook_consumer import WebhookPushConsumer
from bms_open.domains.open.services.webhook_matcher import WebhookSubscriptionMatcher
from bms_open.domains.open.services.webhook_push import (
    WEBHOOK_BACKLOG_METRIC,
    RetryScanSummary,
    WebhookEventDedup,
    WebhookPushService,
    build_envelope,
    envelope_text,
)
from bms_open.domains.open.services.webhook_retry_job import (
    OPEN_WEBHOOK_RETRY_JOB_TYPE,
    WebhookRetryScanJob,
    build_webhook_push_service_for_job,
)
from bms_open.domains.open.services.webhook_service import WebhookService
from tests_support.service_cases import OpenDbCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3635)

_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
_NOW = datetime(1900, 1, 1, 0, 0, 0)
_SECRET = "whsec_retry_secret"

_WF_EVENTS: ConcurrentStableList[tuple[str, ConcurrentStableDict[str, object]]] = ConcurrentStableList(
    (
        ("wf.process.deployed", ConcurrentStableDict({"definition_key": "leave", "version": "1.0.0"})),
        (
            "wf.instance.started",
            ConcurrentStableDict(
                {"instance_id": "1", "business_type": "leave", "business_id": "b-1", "definition_key": "leave"}
            ),
        ),
        (
            "wf.task.created",
            ConcurrentStableDict(
                {
                    "instance_id": "1",
                    "task_id": "t-1",
                    "node_id": "n-1",
                    "approver": "u-1",
                    "definition_key": "leave",
                    "version": "1.0.0",
                    "business_type": "leave",
                    "business_id": "b-1",
                }
            ),
        ),
        (
            "wf.task.completed",
            ConcurrentStableDict(
                {
                    "task_id": "t-1",
                    "instance_id": "1",
                    "approver": "u-1",
                    "action": "approve",
                }
            ),
        ),
        ("wf.instance.rejected", ConcurrentStableDict({"instance_id": "1", "node_id": "n-1", "comment": "驳回"})),
        ("wf.instance.finished", ConcurrentStableDict({"instance_id": "1", "result": "approved"})),
        (
            "wf.instance.withdrawn",
            ConcurrentStableDict(
                {
                    "instance_id": "1",
                    "operator": "u-1",
                    "definition_key": "leave",
                    "version": "1.0.0",
                    "business_type": "leave",
                    "business_id": "b-1",
                }
            ),
        ),
    )
)


def _cipher() -> AesGcmSecretCipher:
    """测试加密实现（单密钥 k1）。"""
    return AesGcmSecretCipher(keys=ConcurrentStableDict({"k1": _KEY}))


def _tenant() -> TenantContext:
    """演示租户上下文。"""
    return TenantContext(code="demo", db_key="tenant_demo", name="演示租户", tenant_id=1001)


def _config(*, max_retries: int = 2, backoff: int = 2, threshold: int = 3, timeout: int = 5) -> OpenConfig:
    """构造 `[open]` 生效参数。"""
    return OpenConfig.from_settings(
        OpenSettings(
            webhook_timeout_seconds=timeout,
            webhook_backoff_base_seconds=backoff,
            webhook_max_retries=max_retries,
            webhook_fail_threshold=threshold,
        )
    )


class _Clock:
    """可变时钟替身。"""

    def __init__(self, moment: datetime = _NOW) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        """返回当前测试时刻。"""
        return self.moment


class _FakeSender(BaseWebhookSender):
    """发送器替身：脚本化返回并记录调用。"""

    auto_register = False

    def __init__(self, result: WebhookResult | None = None) -> None:
        self.result = result or WebhookResult(delivered=True, status_code=200, attempts=1)
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def send(
        self,
        url: str,
        payload: ConcurrentStableDict[str, object],
        *,
        secret: str | None = None,
        timeout: int | None = None,
    ) -> WebhookResult:
        """记录调用并按脚本返回。"""
        call = ConcurrentStableDict[str, object]()
        call.set("url", url)
        call.set("payload", payload)
        call.set("secret", secret)
        call.set("timeout", timeout)
        self.calls.add(call)
        return self.result


class _MetricsProbe(BaseMetrics):
    """指标器替身。"""

    auto_register = False

    def __init__(self) -> None:
        self.counters: ConcurrentStableList[tuple[str, float, ConcurrentStableDict[str, str]]] = ConcurrentStableList()
        self.gauges: ConcurrentStableList[tuple[str, float, ConcurrentStableDict[str, str]]] = ConcurrentStableList()

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """记录计数。"""
        self.counters.add((name, value, ConcurrentStableDict(dict(labels or {}))))

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录瞬时值。"""
        self.gauges.add((name, value, ConcurrentStableDict(dict(labels or {}))))

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """直方图（本测试不使用）。"""
        del name, value, labels


class _FakeRedis:
    """Redis 异步替身（仅内存去重）。"""

    def __init__(self) -> None:
        self.values: ConcurrentStableDict[str, str] = ConcurrentStableDict()

    async def exists(self, key: str) -> int:
        """键是否存在。"""
        return int(key in self.values)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        """写入键。"""
        del ex
        self.values.set(key, value)
        return True


class _Case(OpenDbCase):
    """数据库夹具：订阅与推送记录造数、服务构造与清理。"""

    async def setup_layer(self) -> None:
        self.created_webhooks: ConcurrentStableList[int] = ConcurrentStableList()
        self.created_event_ids: ConcurrentStableList[str] = ConcurrentStableList()
        self.clock = _Clock()
        await super().setup_layer()
        register_platform_event_contracts()

    async def cleanup_layer(self) -> None:
        """清理本用例创建的订阅、推送记录与发件箱行（只删自己造的行）。"""
        webhooks = getattr(self, "created_webhooks", ConcurrentStableList())
        event_ids = getattr(self, "created_event_ids", ConcurrentStableList())
        if webhooks:
            ids = list(webhooks)
            await self.session.execute(delete(SysWebhookLog).where(SysWebhookLog.webhook_id.in_(ids)))
            await self.session.execute(delete(SysWebhook).where(SysWebhook.id.in_(ids)))
        if event_ids:
            await self.session.execute(delete(SysOutbox).where(SysOutbox.event_id.in_(list(event_ids))))
        await self.session.commit()
        await super().cleanup_layer()

    def opener(self) -> Callable[[TenantContext], Any]:
        """返回产出当前用例会话的上下文管理器工厂。"""

        @asynccontextmanager
        async def _open(tenant: TenantContext) -> AsyncGenerator[DbSession]:
            del tenant
            session = cast("Any", self.session)
            if session.in_transaction():
                await session.rollback()
            yield self.session

        return _open

    def event_type(self) -> str:
        """本用例专属事件名。"""
        return f"wf.{self.slug('task')}.completed"

    async def seed_webhook(
        self,
        suffix: str,
        *,
        events: str | None = None,
        status: str = "enabled",
        secret: str | None = None,
        fail_count: int = 0,
        delete: bool = False,
        url: str = "https://cb.example.test/hook",
    ) -> int:
        """落一条订阅行并登记清理。"""
        row = SysWebhook(
            name=self.slug(suffix),
            url=url,
            events=events if events is not None else f'["{self.event_type()}"]',
            secret=secret if secret is not None else _cipher().encrypt(_SECRET),
            status=status,
            fail_count=fail_count,
        )
        self.session.add(row)
        await self.session.commit()
        row_id = int(row.id)
        self.created_webhooks.add(row_id)
        if delete:
            await SysWebhookRepository(self.session).soft_delete(row_id)
            await self.session.commit()
        return row_id

    def event(self, *, event_type: str | None = None, event_id: str | None = None) -> EventEnvelope:
        """构造事件信封并登记事件标识清理。"""
        actual_id = event_id or self.slug("evt")
        self.created_event_ids.add(actual_id)
        return EventEnvelope(
            event_type=event_type or self.event_type(),
            event_id=actual_id,
            tenant_id="1001",
            occurred_at=_NOW,
            payload=ConcurrentStableDict({"task_id": "1"}),
        )

    async def seed_log(
        self,
        webhook_id: int,
        suffix: str,
        *,
        event_id: str | None = None,
        status: str = "pending",
        retry_count: int = 0,
        next_retry_at: datetime | None = None,
        error_msg: str | None = None,
        payload: str | None = None,
    ) -> int:
        """直接落一条推送记录并登记清理。"""
        actual_event_id = event_id or self.slug(suffix)
        self.created_event_ids.add(actual_event_id)
        payload_text = payload
        if payload_text is None:
            payload_text = envelope_text(build_envelope(self.event(event_id=actual_event_id), "1001", now=_NOW))
        row = SysWebhookLog(
            webhook_id=webhook_id,
            event_id=actual_event_id,
            event=self.event_type(),
            payload=payload_text,
            url="https://cb.example.test/hook",
            status=status,
            retry_count=retry_count,
            next_retry_at=next_retry_at,
            error_msg=error_msg,
            occurred_at=_NOW,
        )
        self.session.add(row)
        await self.session.commit()
        return int(row.id)

    def service(
        self,
        *,
        sender: BaseWebhookSender | None = None,
        config: OpenConfig | None = None,
        metrics: BaseMetrics | None = None,
        cipher: AesGcmSecretCipher | None = None,
    ) -> WebhookPushService:
        """构造被测推送服务。"""
        actual_config = config if config is not None else _config()
        actual_cipher = cipher if cipher is not None else _cipher()

        async def _load() -> OpenConfig:
            return actual_config

        return WebhookPushService(
            tenant=_tenant(),
            sender=sender or _FakeSender(),
            secret_cipher=actual_cipher,
            session_opener=self.opener(),
            config_loader=_load,
            dedup=WebhookEventDedup(client=cast("Any", _FakeRedis())),
            metrics=metrics,
            clock=self.clock,
        )

    def restrict_due(self, webhook_ids: ConcurrentStableList[int]) -> None:
        """只让扫描器拾取指定订阅的到期记录（隔离共享测试库其它用例数据）。"""
        original = SysWebhookLogRepository.list_due
        allowed = set(webhook_ids)

        async def _list_due(
            self: SysWebhookLogRepository, now: datetime, *, limit: int
        ) -> ConcurrentStableList[SysWebhookLog]:
            rows = await original(self, now, limit=limit)
            return ConcurrentStableList(row for row in rows if int(row.webhook_id) in allowed)

        self.monkeypatch.setattr(SysWebhookLogRepository, "list_due", _list_due)

    async def log_of(self, log_id: int) -> SysWebhookLog | None:
        """刷新身份映射后读取推送记录。"""
        cast("Any", self.session).expunge_all()
        return await SysWebhookLogRepository(self.session).get(log_id)

    async def webhook_of(self, webhook_id: int) -> SysWebhook | None:
        """刷新身份映射后读取订阅。"""
        cast("Any", self.session).expunge_all()
        return await SysWebhookRepository(self.session).get(webhook_id)


class TestRetryStateMachine(_Case):
    """重试状态机：退避 / 耗尽 / 失败计数 / 自动停用 / 密钥异常 / 终止 / 冲突。"""

    async def test_retry_success_clears_error_and_fail_count(self) -> None:
        """到期重试成功：记录 success、retry_count 记 1、error 清空、订阅 fail_count 清零。"""
        webhook_id = await self.seed_webhook("retry-ok", fail_count=2)
        log_id = await self.seed_log(webhook_id, "ok", next_retry_at=_NOW)
        self.restrict_due(ConcurrentStableList([webhook_id]))
        sender = _FakeSender(WebhookResult(delivered=True, status_code=200, attempts=1))
        metrics = _MetricsProbe()
        self.clock.moment = _NOW + timedelta(seconds=1)

        summary = await self.service(sender=sender, metrics=metrics).scan_due()

        assert (summary.scanned, summary.delivered) == (1, 1)
        assert summary.retried == 0
        row = await self.log_of(log_id)
        assert row is not None
        assert (row.status, row.retry_count, row.error_msg, row.next_retry_at) == ("success", 1, None, None)
        subscription = await self.webhook_of(webhook_id)
        assert subscription is not None and subscription.fail_count == 0
        assert metrics.gauges[-1][0] == WEBHOOK_BACKLOG_METRIC
        assert metrics.gauges[-1][2].get("tenant_id") == "1001"
        assert ("result", "success") in [(k, v) for _, _, labels in metrics.counters for k, v in labels.items()]

    async def test_retry_failure_backoff_then_exhausted(self) -> None:
        """重试失败：retry_count +1、下次 `now + base×2^retry_count`；达 max_retries 置 failed 并累计。"""
        webhook_id = await self.seed_webhook("retry-fail", fail_count=0)
        log_id = await self.seed_log(webhook_id, "f1", next_retry_at=_NOW, retry_count=0)
        self.restrict_due(ConcurrentStableList([webhook_id]))
        sender = _FakeSender(WebhookResult(delivered=False, status_code=500, attempts=1, error="HTTP 500"))
        service = self.service(sender=sender, config=_config(max_retries=2, backoff=2, threshold=3))
        self.clock.moment = _NOW

        first = await service.scan_due()
        assert first.retried == 1
        row = await self.log_of(log_id)
        assert row is not None
        assert row.status == "pending"
        assert row.retry_count == 1
        assert row.next_retry_at == _NOW + timedelta(seconds=4)
        assert row.error_msg == "HTTP 500"

        # 推进时钟到到期时间再扫一次 → 重试再次失败，达到 max_retries 耗尽
        self.clock.moment = _NOW + timedelta(seconds=4)
        second = await service.scan_due()
        assert second.failed == 1
        row = await self.log_of(log_id)
        assert row is not None
        assert (row.status, row.retry_count, row.next_retry_at) == ("failed", 2, None)
        subscription = await self.webhook_of(webhook_id)
        assert subscription is not None
        assert (subscription.status, subscription.fail_count) == ("enabled", 1)

    async def test_retry_exhausted_hits_threshold_and_disables(self) -> None:
        """重试耗尽且达阈值：同事务停用订阅并输出告警日志 / 指标。"""
        webhook_id = await self.seed_webhook("retry-disable", fail_count=0)
        log_id = await self.seed_log(webhook_id, "d1", next_retry_at=_NOW, retry_count=1)
        self.restrict_due(ConcurrentStableList([webhook_id]))
        sender = _FakeSender(WebhookResult(delivered=False, attempts=1, error="down"))
        metrics = _MetricsProbe()

        summary = await self.service(
            sender=sender,
            metrics=metrics,
            config=_config(max_retries=2, backoff=1, threshold=1),
        ).scan_due()

        assert (summary.failed, summary.auto_disabled) == (1, 1)
        row = await self.log_of(log_id)
        assert row is not None
        assert (row.status, row.retry_count) == ("failed", 2)
        subscription = await self.webhook_of(webhook_id)
        assert subscription is not None
        assert (subscription.status, subscription.fail_count) == ("disabled", 1)
        assert any(name == "bms_webhook_auto_disabled_total" for name, _, _ in metrics.counters)

    async def test_key_unavailable_on_retry_exhausted_not_counted(self) -> None:
        """密钥不可用重试耗尽：记录 failed 但不计 fail_count、不停用。"""
        webhook_id = await self.seed_webhook("retry-key", fail_count=1, secret="enc:v1:bad:x")
        log_id = await self.seed_log(webhook_id, "k1", next_retry_at=_NOW, retry_count=0)
        self.restrict_due(ConcurrentStableList([webhook_id]))
        sender = _FakeSender()

        summary = await self.service(
            sender=sender,
            config=_config(max_retries=0, backoff=1, threshold=1),
        ).scan_due()

        assert summary.failed == 1 and summary.auto_disabled == 0
        assert list(sender.calls) == []
        row = await self.log_of(log_id)
        assert row is not None and row.error_msg == "密钥不可用"
        subscription = await self.webhook_of(webhook_id)
        assert subscription is not None
        assert (subscription.status, subscription.fail_count) == ("enabled", 1)

    async def test_disabled_and_deleted_subscriptions_abort_pending(self) -> None:
        """停用 / 软删订阅的待重试记录：扫描终止为 failed 并写原因、不累计 fail_count。"""
        disabled_id = await self.seed_webhook("abort-disabled", status="disabled", fail_count=2)
        disabled_log = await self.seed_log(disabled_id, "a1", next_retry_at=_NOW)
        deleted_id = await self.seed_webhook("abort-deleted", delete=True)
        deleted_log = await self.seed_log(deleted_id, "a2", next_retry_at=_NOW)
        self.restrict_due(ConcurrentStableList([disabled_id, deleted_id]))
        sender = _FakeSender()

        summary = await self.service(sender=sender).scan_due()

        assert summary.scanned == 2
        assert summary.aborted == 2
        assert list(sender.calls) == []
        disabled_row = await self.log_of(disabled_log)
        deleted_row = await self.log_of(deleted_log)
        assert disabled_row is not None and disabled_row.status == "failed"
        assert disabled_row.error_msg == "订阅已停用"
        assert deleted_row is not None and deleted_row.status == "failed"
        assert deleted_row.error_msg == "订阅已删除"
        disabled_sub = await self.webhook_of(disabled_id)
        assert disabled_sub is not None and (disabled_sub.status, disabled_sub.fail_count) == ("disabled", 2)

    async def test_claim_miss_skips_record(self) -> None:
        """抢占条件更新 0 行（被其它实例抢走 / 版本已变）计跳过。"""
        webhook_id = await self.seed_webhook("claim-miss")
        await self.seed_log(webhook_id, "m1", next_retry_at=_NOW)
        self.restrict_due(ConcurrentStableList([webhook_id]))

        async def _no_claim(self: SysWebhookLogRepository, *args: object, **kwargs: object) -> bool:
            del self, args, kwargs
            return False

        self.monkeypatch.setattr(SysWebhookLogRepository, "claim_due", _no_claim)

        summary = await self.service().scan_due()

        assert summary.scanned == 1
        assert summary.skipped == 1
        assert summary.delivered == 0

    async def test_manual_retry_log_picked_by_same_scan(self) -> None:
        """手动重试状态流转（pending / next_retry_at=now / retry_count=0 / error_msg=None）由同一扫描重推。"""
        webhook_id = await self.seed_webhook("manual-ok")
        log_id = await self.seed_log(
            webhook_id,
            "man1",
            status="failed",
            retry_count=3,
            next_retry_at=None,
            error_msg="old error",
        )
        service_write = WebhookService(
            session=self.session,
            uow=DbUnitOfWork(self.session),
            secret_cipher=_cipher(),
            allow_private_hosts=True,
        )
        updated = await service_write.retry_log(webhook_id, log_id)
        assert updated.status == "pending"
        assert updated.retry_count == 0
        assert updated.error_msg is None

        target = await self.log_of(log_id)
        assert target is not None

        async def _list_due(
            self: SysWebhookLogRepository, now: datetime, *, limit: int
        ) -> ConcurrentStableList[SysWebhookLog]:
            del now, limit
            row = await self.get(log_id)
            return ConcurrentStableList([row]) if row is not None else ConcurrentStableList()

        self.monkeypatch.setattr(SysWebhookLogRepository, "list_due", _list_due)
        summary = await self.service().scan_due()

        assert summary.scanned == 1
        assert summary.delivered == 1
        row = await self.log_of(log_id)
        assert row is not None
        assert (row.status, row.retry_count, row.error_msg) == ("success", 1, None)

    async def test_settle_conflict_on_retry_scan(self) -> None:
        """重试结算版本已变：记冲突不改写。"""
        webhook_id = await self.seed_webhook("retry-conflict")
        log_id = await self.seed_log(webhook_id, "c1", next_retry_at=_NOW)
        self.restrict_due(ConcurrentStableList([webhook_id]))

        async def _false_settle(self: SysWebhookLogRepository, *args: object, **kwargs: object) -> bool:
            del self, args, kwargs
            return False

        self.monkeypatch.setattr(SysWebhookLogRepository, "settle", _false_settle)

        summary = await self.service().scan_due()

        assert summary.scanned == 1
        assert summary.conflicts == 1
        row = await self.log_of(log_id)
        assert row is not None and row.status == "pending"

    async def test_state_conflict_on_initial_sender_failure(self) -> None:
        """首次失败结算冲突：记冲突不改写记录（冲突分支）。"""
        webhook_id = await self.seed_webhook("initial-conflict")
        sender = _FakeSender(WebhookResult(delivered=False, attempts=1, error="x"))

        async def _false_settle(self: SysWebhookLogRepository, *args: object, **kwargs: object) -> bool:
            del self, args, kwargs
            return False

        self.monkeypatch.setattr(SysWebhookLogRepository, "settle", _false_settle)
        summary = await self.service(sender=sender, config=_config(max_retries=1)).handle_event(self.event())

        assert summary.conflicts == 1
        _ = webhook_id


class TestRepositoryRetryQueries(_Case):
    """仓储扩展：到期扫描 / 条件抢占 / 结算 / 积压统计与订阅计数原子更新。"""

    async def test_list_due_and_claim_settle_and_pending_count(self) -> None:
        """到期记录被 `list_due` 选中；条件抢占 / 结算按版本判成功失败；积压统计可用。"""
        webhook_id = await self.seed_webhook("repo-due")
        due_log = await self.seed_log(webhook_id, "due", next_retry_at=_NOW - timedelta(seconds=1))
        future_log = await self.seed_log(webhook_id, "future", next_retry_at=_NOW + timedelta(seconds=60))
        repo = SysWebhookLogRepository(self.session)
        async with self.session.begin():
            rows = await repo.list_due(_NOW, limit=500)
            due_ids = {int(row.id) for row in rows}
            assert due_log in due_ids
            assert future_log not in due_ids
            assert await repo.count_pending() >= 1

        async with self.session.begin():
            claimed = await repo.claim_due(due_log, expected_version=1, lease_until=_NOW + timedelta(seconds=35))
            assert claimed is True
            assert await repo.claim_due(due_log, expected_version=1, lease_until=_NOW + timedelta(seconds=35)) is False
            settled = await repo.settle(
                due_log,
                expected_version=2,
                status="failed",
                retry_count=1,
                next_retry_at=None,
                error_msg="gone",
            )
            assert settled is True
            assert (
                await repo.settle(
                    due_log,
                    expected_version=2,
                    status="success",
                    retry_count=1,
                    next_retry_at=None,
                    error_msg=None,
                )
                is False
            )

    async def test_increment_reset_and_disable_counters(self) -> None:
        """订阅 `fail_count` 累加 / 清零 / 达阈值停用分支（含不存在订阅返回 None）。"""
        webhook_id = await self.seed_webhook("repo-count", fail_count=0)
        repo = SysWebhookRepository(self.session)

        async with self.session.begin():
            assert await repo.increment_fail_count(webhook_id) == 1
            assert await repo.increment_fail_count(999999) is None
            assert await repo.disable_if_threshold(webhook_id, 5) is False
            assert await repo.increment_fail_count(webhook_id) == 2
            assert await repo.disable_if_threshold(webhook_id, 2) is True
            assert await repo.disable_if_threshold(webhook_id, 2) is False
            await repo.reset_fail_count(webhook_id)
        cast("Any", self.session).expunge_all()
        refreshed = await SysWebhookRepository(self.session).get(webhook_id)
        assert refreshed is not None
        assert (refreshed.status, refreshed.fail_count) == ("disabled", 0)


class _ScopedMatcher(WebhookSubscriptionMatcher):
    """只保留本命名空间订阅的匹配器（共享测试库隔离；内部仍走真实匹配查询）。"""

    def __init__(self, prefix: str) -> None:
        super().__init__()
        self._prefix = prefix

    async def match(self, session: DbSession, event_type: str) -> ConcurrentStableList[SysWebhook]:
        """真实匹配后按订阅名称前缀过滤到本用例数据。"""
        rows = await super().match(session, event_type)
        return ConcurrentStableList(row for row in rows if row.name.startswith(self._prefix))


class _CallbackStub:
    """本地回环 HTTP 回调桩：记录请求、验签并脚本化响应码。"""

    def __init__(self, *, secret: str, status: int = 200) -> None:
        self.secret = secret
        self.status = status
        self.records: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
        self.verified: ConcurrentStableList[bool] = ConcurrentStableList()
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:
                """接收推送：记录头 / 原始 body 并用共享密钥验签后回状态码。"""
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                signature = self.headers.get("X-Webhook-Signature") or ""
                verified = SignatureCodec().verify_body(outer.secret, body, signature)
                record = ConcurrentStableDict[str, object]()
                record.set("path", self.path)
                record.set("body", body)
                record.set("signature", signature)
                record.set("event", self.headers.get("X-Webhook-Event") or "")
                record.set("delivery", self.headers.get("X-Webhook-Delivery") or "")
                outer.records.add(record)
                outer.verified.add(verified)
                payload = b'{"ok":true}'
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: object) -> None:
                """静默访问日志。"""
                del format, args

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        """回调地址。"""
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/hook"

    def __enter__(self) -> _CallbackStub:
        """启动桩服务线程。"""
        self._thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        """停止桩服务并回收线程。"""
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)


class TestEndToEnd(_Case):
    """`wf.*` 七事件端到端与本机回调桩验签 / 失败场景。"""

    async def _seed_all_wf_subscription(self, url: str) -> int:
        events = ConcurrentStableList(name for name, _ in _WF_EVENTS)
        return await self.seed_webhook(
            "e2e",
            events=serialize_events(events),
            url=url,
            secret=_cipher().encrypt(_SECRET),
        )

    async def _enqueue_wf_events(self, prefix: str) -> ConcurrentStableList[EventEnvelope]:
        store = SqlOutboxStore(contract_mode="enforce")
        envelopes: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()
        for index, (event_type, payload) in enumerate(_WF_EVENTS):
            event_id = f"{prefix}-{index}"
            self.created_event_ids.add(event_id)
            event = EventEnvelope(
                event_type=event_type,
                event_id=event_id,
                tenant_id="1001",
                occurred_at=_NOW,
                payload=payload,
            )
            envelopes.add(event)
            async with self.session.begin():
                await store.enqueue(self.session, event)
        return envelopes

    async def _read_outbox_envelopes(self, event_ids: ConcurrentStableList[str]) -> ConcurrentStableList[EventEnvelope]:
        """读取本用例写入真实 `sys_outbox` 的行并重建事件信封（真实发件箱投递侧数据）。"""
        statement = select(SysOutbox).where(SysOutbox.event_id.in_(list(event_ids)))
        rows = (await self.session.execute(statement)).scalars().all()
        envelopes: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()
        for row in sorted(rows, key=lambda item: item.event_id):
            envelopes.add(
                EventEnvelope(
                    event_type=row.event_type,
                    event_id=row.event_id,
                    tenant_id=None if row.tenant_id is None else str(row.tenant_id),
                    occurred_at=row.occurred_at,
                    payload=ConcurrentStableDict(row.payload),
                )
            )
        return envelopes

    def _consumer_for(self, service: WebhookPushService) -> WebhookPushConsumer:
        class _Lookup:
            async def by_id(self, tenant_id: str, *, readonly: bool = False) -> TenantContext:
                del tenant_id, readonly
                return _tenant()

        matcher = _ScopedMatcher(self.ns.prefix)
        return WebhookPushConsumer(
            "wf.task.completed",
            tenant_lookup=cast("Any", _Lookup()),
            session_opener=self.opener(),
            matcher=matcher,
            service_factory=lambda _tenant_ctx, _opener: service,
        )

    def _real_sender(self) -> HttpxWebhookSender:
        return HttpxWebhookSender(
            http_client=HttpxHttpClient(circuit_breaker=NullCircuitBreaker()),
            signature_codec=SignatureCodec(),
            allow_private_hosts=True,
            default_timeout=5,
        )

    async def test_wf_seven_events_end_to_end_signature_verified(self) -> None:
        """七条 wf.* 事件：发件箱 → 消费处理器 → 真实 httpx → 本机回调桩验签通过；重复消费不重推。"""
        with _CallbackStub(secret=_SECRET) as stub:
            webhook_id = await self._seed_all_wf_subscription(stub.url)
            envelopes = await self._enqueue_wf_events(self.slug("wf"))
            outbox_envelopes = await self._read_outbox_envelopes(
                ConcurrentStableList(event.event_id or "" for event in envelopes)
            )
            assert len(outbox_envelopes) == 7

            service = self.service(sender=self._real_sender(), config=_config())
            consumer = self._consumer_for(service)
            for envelope in outbox_envelopes:
                await consumer.consume(envelope)
            # 重复消费同一批事件：幂等拦截，不重复推送
            for envelope in outbox_envelopes:
                await consumer.consume(envelope)
            store = SqlOutboxStore(contract_mode="enforce")
            for envelope in outbox_envelopes:
                async with self.session.begin():
                    await store.mark_delivered(self.session, envelope.event_id or "")
            rows = (
                (
                    await self.session.execute(
                        select(SysOutbox).where(
                            SysOutbox.event_id.in_([item.event_id or "" for item in outbox_envelopes])
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert {row.status for row in rows} == {"delivered"}

            assert len(stub.records) == 7
            assert all(stub.verified)
            received_events = {cast("str", record.get("event")) for record in stub.records}
            assert received_events == {name for name, _ in _WF_EVENTS}
            for record in stub.records:
                body = cast("bytes", record.get("body"))
                parsed = cast("dict[str, object]", json.loads(body))
                assert list(parsed.keys()) == ["event_id", "type", "tenant_id", "occurred_at", "payload"]
                assert record.get("delivery") == parsed["event_id"]
            cast("Any", self.session).expunge_all()
            logs = await SysWebhookLogRepository(self.session).list_filtered(
                BasePageQuery(size=200),
                webhook_id=webhook_id,
            )
            assert {row.status for row in logs} == {"success"}
            assert len(logs) == 7

    async def test_failure_retry_recovers_and_exhaustion_auto_disables(self) -> None:
        """回调桩 500 → 排退避重试 → 恢复 200 成功；持续失败耗尽自动停用且后续事件不推送。"""
        with _CallbackStub(secret=_SECRET, status=500) as stub:
            webhook_id = await self._seed_all_wf_subscription(stub.url)
            # 为 E2E 聚焦单事件：订阅事件集合改为该用例专属事件名
            cast("Any", self.session).expunge_all()
            row = await SysWebhookRepository(self.session).get(webhook_id)
            assert row is not None
            row.events = f'["{self.event_type()}"]'
            await self.session.commit()

            clock = _Clock()
            config = _config(max_retries=1, backoff=2, threshold=1)
            metrics = _MetricsProbe()

            async def _load() -> OpenConfig:
                return config

            service = WebhookPushService(
                tenant=_tenant(),
                sender=self._real_sender(),
                secret_cipher=_cipher(),
                session_opener=self.opener(),
                config_loader=_load,
                dedup=WebhookEventDedup(client=cast("Any", _FakeRedis())),
                metrics=metrics,
                clock=clock,
            )
            consumer = self._consumer_for(service)

            # 首次投递失败 500 → 记录 pending rc0，下次 now + base
            await consumer.consume(self.event(event_id=self.slug("evt1")))
            assert len(stub.records) == 1
            row_log = await self.log_of((await self._log_rows(webhook_id))[0].id)
            assert row_log is not None
            assert (row_log.status, row_log.retry_count) == ("pending", 0)
            assert row_log.next_retry_at == clock.moment + timedelta(seconds=2)

            # 第一次重试仍 500 → 耗尽 failed + fail_count=1 → 自动停用
            clock.moment = clock.moment + timedelta(seconds=2)
            self.restrict_due(ConcurrentStableList([webhook_id]))
            summary = await service.scan_due()
            assert (summary.scanned, summary.failed, summary.auto_disabled) == (1, 1, 1)
            assert len(stub.records) == 2
            subscription = await self.webhook_of(webhook_id)
            assert subscription is not None
            assert (subscription.status, subscription.fail_count) == ("disabled", 1)

            # 停用后后续事件不再推送
            await consumer.consume(self.event(event_id=self.slug("evt2")))
            assert len(stub.records) == 2

    async def _log_rows(self, webhook_id: int) -> ConcurrentStableList[SysWebhookLog]:
        cast("Any", self.session).expunge_all()
        return await SysWebhookLogRepository(self.session).list_filtered(
            BasePageQuery(size=200),
            webhook_id=webhook_id,
        )


class TestJobAndFactory(_Case):
    """作业 handler、默认服务工厂与任务上下文口径。"""

    async def test_retry_scan_job_runs_service_and_reports_summary(self) -> None:
        """`open.webhook.retry` handler：产出扫描摘要字段与可读消息。"""
        summary = RetryScanSummary(
            scanned=3,
            delivered=1,
            retried=1,
            failed=1,
            aborted=0,
            conflicts=0,
            skipped=0,
            auto_disabled=1,
            backlog=4,
        )

        class _Service:
            async def scan_due(self, *, limit: int) -> RetryScanSummary:
                assert limit == 100
                return summary

        @asynccontextmanager
        async def _factory(ctx: JobContext, settings: Settings) -> AsyncGenerator[Any]:
            del ctx, settings
            yield _Service()

        job = WebhookRetryScanJob(service_factory=_factory)
        ctx = JobContext(
            job_id=1,
            job_type=OPEN_WEBHOOK_RETRY_JOB_TYPE,
            service_key="open",
            db_key="tenant_open_demo",
            tenant_id=1001,
        )
        result = await job.run(ctx)

        assert result.status == "succeeded"
        assert result.output is not None
        assert "扫描 3" in result.message
        assert cast("dict[str, object]", result.output).get("delivered") == 1

    async def test_default_service_factory_constructs_service_and_closes_registry(self) -> None:
        """默认作业服务工厂：构造推送服务并在退出释放引擎注册表。"""
        closed = ConcurrentStableList[str]()

        class _Registry:
            def __init__(self, _factory: object) -> None:
                self.closed = False

            async def aclose(self) -> None:
                self.closed = True
                closed.add("registry")

        def _noop_settings(_settings: Settings) -> None:
            return None

        def _sender_for(_settings: Settings) -> BaseWebhookSender:
            return _FakeSender()

        def _cipher_for(_settings: Settings) -> AesGcmSecretCipher:
            return _cipher()

        def _metrics_for(_settings: Settings) -> None:
            return None

        def _loader_for(_registry: object) -> Callable[[], Any]:
            return lambda: _async_value(_config())

        self.monkeypatch.setattr(job_module, "ensure_job_plugins", _noop_settings)
        self.monkeypatch.setattr(job_module, "EngineRegistry", _Registry)
        self.monkeypatch.setattr(job_module, "resolve_webhook_sender", _sender_for)
        self.monkeypatch.setattr(job_module, "resolve_secret_cipher", _cipher_for)
        self.monkeypatch.setattr(job_module, "resolve_optional_metrics", _metrics_for)
        self.monkeypatch.setattr(job_module, "make_config_loader", _loader_for)
        ctx = JobContext(
            job_id=1,
            job_type=OPEN_WEBHOOK_RETRY_JOB_TYPE,
            service_key="open",
            db_key="tenant_open_demo",
            tenant_id=1001,
        )
        settings = Settings()

        async with build_webhook_push_service_for_job(ctx, settings) as service:
            assert isinstance(service, WebhookPushService)

        assert list(closed) == ["registry"]


async def _async_value(value: OpenConfig) -> OpenConfig:
    """把值包装为协程返回。"""
    return value


class TestConfigAndDocsConsistency(ServiceUnitCase):
    """配置与文档口径一致。"""

    def test_config_and_docs_record_signature_and_retry(self) -> None:
        """`config.toml` 出站默认 httpx；概要 / 表文件 / 基类清单记录签名头与重试口径。"""
        from pathlib import Path

        backend_root = Path(__file__).resolve().parents[6]
        repo_root = backend_root.parent
        config = (backend_root / "config.toml").read_text(encoding="utf-8")
        overview = (repo_root / "bms文档" / "设计" / "概要设计" / "21_概要设计_Webhook管理.md").read_text(
            encoding="utf-8"
        )
        table_doc = (repo_root / "bms文档" / "设计" / "数据库设计" / "数据表设计" / "sys_webhook_log.md").read_text(
            encoding="utf-8"
        )
        base_doc = (repo_root / "bms文档" / "后端基类清单.md").read_text(encoding="utf-8")

        assert "[http_client]" in config and "[webhook_sender]" in config
        assert "X-Webhook-Signature" in overview
        assert "open.webhook.retry" in overview
        assert "脱敏信封" in table_doc
        assert "SignatureCodec" in base_doc
