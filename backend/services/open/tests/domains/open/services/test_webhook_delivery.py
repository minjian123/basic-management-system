"""网络回调真实出站与推送消费测试（阶段十 04_02；Kiwi 用例 3634）。

覆盖：事件信封构建（固定键序 / 缺字段兜底 / 时间归一）、敏感键脱敏与超 8192 合法 JSON 截断、
错误摘要脱敏截断、事件标识短窗口幂等（只读预判 / 记住 / 降级放行）、推送消费处理器接入
（订阅命中建记录并首投、未订阅不处理、重复消费不重复推送、失败排重试、密钥异常记失败不计停用、
耗尽累计与自动停用、状态冲突与外抛边界）与插件解析辅助口径。
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from bms_core.config.open_config import OpenConfig
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import OpenSettings, Settings
from bms_core.core.exceptions import EventConsumeError
from bms_core.db.session import DbSession
from bms_core.db.tenant import TenantContext
from bms_core.events.base import EventEnvelope
from bms_core.events.platform_events import register_platform_event_contracts
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_core.outbound.webhook import BaseWebhookSender, WebhookResult
from bms_core.schemas.pagination import BasePageQuery
from bms_core.security.aesgcm import AesGcmSecretCipher
from bms_open.domains.open.models.webhook import SysWebhook, SysWebhookLog
from bms_open.domains.open.repositories.webhook import SysWebhookLogRepository, SysWebhookRepository
from bms_open.domains.open.services import webhook_push as push_module
from bms_open.domains.open.services.webhook_consumer import WebhookPushConsumer
from bms_open.domains.open.services.webhook_push import (
    WEBHOOK_AUTO_DISABLED_METRIC,
    WEBHOOK_EVENT_DEDUP_TTL_SECONDS,
    WEBHOOK_PAYLOAD_MAX_CHARS,
    WEBHOOK_PUSH_METRIC,
    WebhookEventDedup,
    WebhookPushService,
    _Outcome,  # pyright: ignore[reportPrivateUsage]
    build_envelope,
    envelope_text,
    make_config_loader,
    make_tenant_session_opener,
    resolve_optional_metrics,
    resolve_secret_cipher,
    resolve_webhook_sender,
    sanitize_error_msg,
)
from tests_support.service_cases import OpenDbCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3634)

_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
"""测试密钥（base64url 无填充 32 字节）。"""

_NOW = datetime(1900, 1, 1, 0, 0, 0)


def _cipher() -> AesGcmSecretCipher:
    """测试加密实现（单密钥 k1）。"""
    return AesGcmSecretCipher(keys=ConcurrentStableDict({"k1": _KEY}))


def _tenant() -> TenantContext:
    """演示租户上下文。"""
    return TenantContext(code="demo", db_key="tenant_demo", name="演示租户", tenant_id=1001)


def _config(
    *,
    max_retries: int = 2,
    backoff: int = 2,
    threshold: int = 3,
    timeout: int = 5,
) -> OpenConfig:
    """构造 `[open]` 生效参数（默认值上覆盖重试相关项）。"""
    settings = OpenSettings(
        webhook_timeout_seconds=timeout,
        webhook_backoff_base_seconds=backoff,
        webhook_max_retries=max_retries,
        webhook_fail_threshold=threshold,
    )
    return OpenConfig.from_settings(settings)


class _FakeSender(BaseWebhookSender):
    """发送器替身：脚本化返回并记录调用。"""

    auto_register = False

    def __init__(self, result: WebhookResult | None = None, *, error: BaseException | None = None) -> None:
        self.result = result or WebhookResult(delivered=True, status_code=200, attempts=1)
        self.error = error
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def send(
        self,
        url: str,
        payload: ConcurrentStableDict[str, object],
        *,
        secret: str | None = None,
        timeout: int | None = None,
    ) -> WebhookResult:
        """记录调用并按脚本返回或抛错。"""
        call = ConcurrentStableDict[str, object]()
        call.set("url", url)
        call.set("payload", payload)
        call.set("secret", secret)
        call.set("timeout", timeout)
        self.calls.add(call)
        if self.error is not None:
            raise self.error
        return self.result


class _MetricsProbe(BaseMetrics):
    """指标器替身：记录计数与瞬时值。"""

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
    """Redis 异步替身：内存键值与可选异常。"""

    def __init__(self, *, raises: BaseException | None = None) -> None:
        self.raises = raises
        self.values: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        self.ttls: ConcurrentStableDict[str, int | None] = ConcurrentStableDict()

    async def exists(self, key: str) -> int:
        """键是否存在。"""
        if self.raises is not None:
            raise self.raises
        return int(key in self.values)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        """写入键与可选 TTL。"""
        if self.raises is not None:
            raise self.raises
        self.values.set(key, value)
        self.ttls.set(key, ex)
        return True


class TestEnvelope(ServiceUnitCase):
    """事件信封、脱敏截断与错误摘要。"""

    def test_fixed_fields_order_and_time_normalization(self) -> None:
        """固定五字段与键序；带时区时间归一 UTC 秒精度带 Z；敏感键递归掩码。"""
        event = EventEnvelope(
            event_type="wf.task.completed",
            event_id="evt-1",
            tenant_id="1001",
            occurred_at=datetime(2026, 1, 2, 3, 4, 5, 999999, tzinfo=UTC),
            payload=ConcurrentStableDict(
                {"task_id": "1", "password": "p", "nested": ConcurrentStableDict({"token": "t"})},
            ),
        )

        envelope = build_envelope(event, "1001", now=_NOW)

        assert list(envelope.keys()) == ["event_id", "type", "tenant_id", "occurred_at", "payload"]
        assert envelope.get("event_id") == "evt-1"
        assert envelope.get("type") == "wf.task.completed"
        assert envelope.get("tenant_id") == "1001"
        assert envelope.get("occurred_at") == "2026-01-02T03:04:05Z"
        payload = cast("dict[str, object]", envelope.get("payload"))
        assert payload["task_id"] == "1"
        assert payload["password"] == "***"
        nested = cast("dict[str, object]", payload["nested"])
        assert nested["token"] == "***"

    def test_missing_event_id_and_occurred_at_fallback(self) -> None:
        """缺 event_id 拒收；缺 occurred_at 取当前 UTC；naive 时间原样格式化。"""
        base = EventEnvelope(event_type="wf.task.completed", tenant_id="1001")
        with pytest.raises(EventConsumeError, match="缺少 event_id"):
            build_envelope(base, "1001", now=_NOW)
        with pytest.raises(EventConsumeError, match="缺少 event_id"):
            build_envelope(EventEnvelope(event_type="x", event_id="   ", tenant_id="1001"), "1001", now=_NOW)

        event = EventEnvelope(
            event_type="wf.task.completed",
            event_id="evt-2",
            tenant_id="1001",
            occurred_at=_NOW,
            payload=ConcurrentStableDict({"a": 1}),
        )
        envelope = build_envelope(event, "1001", now=datetime(2026, 5, 6, 7, 8, 9))
        assert envelope.get("occurred_at") == "1900-01-01T00:00:00Z"

        no_time = EventEnvelope(
            event_type="wf.task.completed",
            event_id="evt-3",
            tenant_id="1001",
            payload=ConcurrentStableDict({"a": 1}),
        )
        filled = build_envelope(no_time, "1001", now=datetime(2026, 5, 6, 7, 8, 9, 123))
        assert filled.get("occurred_at") == "2026-05-06T07:08:09Z"

    def test_oversized_payload_replaced_by_valid_json_marker(self) -> None:
        """超 8192 字符：payload 置换为合法 JSON 截断标记对象，正文不超上限且可解析。"""
        event = EventEnvelope(
            event_type="wf.task.completed",
            event_id="evt-big",
            tenant_id="1001",
            occurred_at=_NOW,
            payload=ConcurrentStableDict({"content": "x" * (WEBHOOK_PAYLOAD_MAX_CHARS * 2)}),
        )

        envelope = build_envelope(event, "1001", now=_NOW)
        text = envelope_text(envelope)

        assert len(text) <= WEBHOOK_PAYLOAD_MAX_CHARS
        parsed = cast("dict[str, object]", json.loads(text))
        payload = cast("dict[str, object]", parsed["payload"])
        assert payload["_truncated"] is True
        assert cast("int", payload["original_length"]) > WEBHOOK_PAYLOAD_MAX_CHARS
        assert isinstance(payload["preview"], str)

    def test_small_payload_not_truncated(self) -> None:
        """未超上限时保持原载荷对象。"""
        event = EventEnvelope(
            event_type="wf.task.completed",
            event_id="evt-small",
            tenant_id="1001",
            occurred_at=_NOW,
            payload=ConcurrentStableDict({"task_id": "1"}),
        )

        envelope = build_envelope(event, "1001", now=_NOW)
        payload = cast("dict[str, object]", envelope.get("payload"))

        assert payload.get("task_id") == "1"
        assert "_truncated" not in payload

    def test_sanitize_error_msg_masks_and_truncates(self) -> None:
        """错误摘要脱敏并截断 512 字符；空值返回空串。"""
        raw = "postgresql://user:abc@host/db " + "y" * 600

        sanitized = sanitize_error_msg(raw)

        assert "abc" not in sanitized
        assert "***" in sanitized
        assert len(sanitized) == 512
        assert sanitize_error_msg(None) == ""


class TestDedup(ServiceUnitCase):
    """事件幂等短窗口原语。"""

    def test_key_and_read_only_mark(self) -> None:
        """键格式固定；只读预判 + 成功后标记带 TTL。"""
        client = _FakeRedis()
        dedup = WebhookEventDedup(client=cast("Any", client))

        assert dedup.key(tenant_id="1001", webhook_id=7, event_id="e1").endswith(":1001:open:webhook:7:event:e1")
        assert dedup.key(tenant_id="1001", webhook_id=7, event_id="e1").startswith("bms:")

    async def test_seen_remember_and_ttl(self) -> None:
        """未标记不存在；标记后命中且写入 TTL。"""
        client = _FakeRedis()
        dedup = WebhookEventDedup(client=cast("Any", client))

        assert await dedup.seen(tenant_id="1001", webhook_id=7, event_id="e1") is False
        await dedup.remember(tenant_id="1001", webhook_id=7, event_id="e1")
        assert await dedup.seen(tenant_id="1001", webhook_id=7, event_id="e1") is True
        assert list(client.ttls.values()) == [WEBHOOK_EVENT_DEDUP_TTL_SECONDS]

    async def test_degrade_when_redis_unavailable(self) -> None:
        """Redis 异常降级放行：seen 返回 False，remember 不抛错。"""
        client = _FakeRedis(raises=RuntimeError("redis down"))
        dedup = WebhookEventDedup(client=cast("Any", client))

        assert await dedup.seen(tenant_id="1001", webhook_id=7, event_id="e1") is False
        await dedup.remember(tenant_id="1001", webhook_id=7, event_id="e1")

    def test_client_property_uses_shared_client(self) -> None:
        """未注入客户端时取共享 Redis 客户端。"""
        shared = _FakeRedis()
        dedup = WebhookEventDedup()
        self.monkeypatch.setattr(push_module, "shared_async_client", lambda: shared)

        assert dedup.client is shared


class _Case(OpenDbCase):
    """数据库夹具：订阅造数、服务构造与会话开合。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        register_platform_event_contracts()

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

    async def cleanup_layer(self) -> None:
        """清理本用例创建的订阅与推送记录（共享测试库只删自己造的行）。"""
        pattern = f"{self.ns.prefix}%"
        await self.session.execute(
            delete(SysWebhookLog).where(
                SysWebhookLog.webhook_id.in_(select(SysWebhook.id).where(SysWebhook.name.like(pattern)))
            )
        )
        await self.session.execute(delete(SysWebhook).where(SysWebhook.name.like(pattern)))
        await self.session.commit()
        await super().cleanup_layer()

    async def webhook_of(self, webhook_id: int) -> SysWebhook | None:
        """刷新身份映射后读取订阅行（核心更新不自动刷新同会话实例）。"""
        cast("Any", self.session).expunge_all()
        return await SysWebhookRepository(self.session).get(webhook_id)

    def event_type(self) -> str:
        """本用例专属事件名（隔离共享测试库中的其它用例订阅）。"""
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
    ) -> int:
        """落一条订阅行并返回主键。"""
        row = SysWebhook(
            name=self.slug(suffix),
            url="https://cb.example.test/hook",
            events=events if events is not None else f'["{self.event_type()}"]',
            secret=secret if secret is not None else _cipher().encrypt("whsec_secret"),
            status=status,
            fail_count=fail_count,
        )
        self.session.add(row)
        await self.session.commit()
        row_id = int(row.id)
        if delete:
            await SysWebhookRepository(self.session).soft_delete(row_id)
            await self.session.commit()
        return row_id

    async def seed_log(
        self,
        webhook_id: int,
        suffix: str,
        *,
        event_id: str | None = None,
        status: str = "pending",
        retry_count: int = 0,
        next_retry_at: datetime | None = None,
        payload: str = '{"event_id":"e","payload":{"a":1}}',
    ) -> SysWebhookLog:
        """直接落一条推送记录。"""
        row = SysWebhookLog(
            webhook_id=webhook_id,
            event_id=event_id or self.slug(suffix),
            event="wf.task.completed",
            payload=payload,
            url="https://cb.example.test/hook",
            status=status,
            retry_count=retry_count,
            next_retry_at=next_retry_at,
            error_msg=None,
            occurred_at=_NOW,
        )
        self.session.add(row)
        await self.session.commit()
        return row

    def service(
        self,
        *,
        sender: BaseWebhookSender | None = None,
        config: Any | None = None,
        metrics: BaseMetrics | None = None,
        dedup: WebhookEventDedup | None = None,
        cipher: AesGcmSecretCipher | None = None,
        now: datetime = _NOW,
    ) -> WebhookPushService:
        """构造被测推送服务。"""
        actual_config = config if config is not None else _config()
        actual_cipher = cipher if cipher is not None else _cipher()
        actual_dedup = dedup if dedup is not None else WebhookEventDedup(client=cast("Any", _FakeRedis()))

        async def _load() -> Any:
            return actual_config

        return WebhookPushService(
            tenant=_tenant(),
            sender=sender or _FakeSender(),
            secret_cipher=actual_cipher,
            session_opener=self.opener(),
            config_loader=_load,
            dedup=actual_dedup,
            metrics=metrics,
            clock=lambda: now,
        )

    def event(
        self,
        *,
        event_type: str | None = None,
        event_id: str | None = None,
        payload: ConcurrentStableDict[str, object] | None = None,
    ) -> EventEnvelope:
        """构造事件信封。"""
        return EventEnvelope(
            event_type=event_type or self.event_type(),
            event_id=event_id or self.slug("evt"),
            tenant_id="1001",
            occurred_at=_NOW,
            payload=payload or ConcurrentStableDict({"task_id": "1"}),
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

    async def logs_of(self, webhook_id: int) -> ConcurrentStableList[SysWebhookLog]:
        """取某订阅的全部推送记录。"""
        cast("Any", self.session).expunge_all()
        logs = SysWebhookLogRepository(self.session)
        return await logs.list_filtered(BasePageQuery(size=200), webhook_id=webhook_id)


class TestHandleEvent(_Case):
    """推送消费处理：命中、幂等、首投成功 / 失败 / 异常分支。"""

    async def test_matched_subscription_creates_log_and_delivers(self) -> None:
        """订阅命中 → 建记录（脱敏信封快照）→ 首投成功 → 清 fail_count 与指标。"""
        webhook_id = await self.seed_webhook("deliver-ok", fail_count=4)
        sender = _FakeSender(WebhookResult(delivered=True, status_code=201, attempts=1))
        metrics = _MetricsProbe()
        event = self.event(payload=ConcurrentStableDict({"task_id": "1", "password": "p"}))

        summary = await self.service(sender=sender, metrics=metrics).handle_event(event)

        assert (summary.matched, summary.created, summary.delivered) == (1, 1, 1)
        rows = await self.logs_of(webhook_id)
        assert len(rows) == 1
        row = rows[0]
        assert row.status == "success"
        assert row.retry_count == 0
        assert row.next_retry_at is None
        assert row.error_msg is None
        assert row.event_id == event.event_id
        assert row.event == self.event_type()
        assert "***" in row.payload
        assert "password" in row.payload
        assert len(sender.calls) == 1
        call = sender.calls[0]
        assert call.get("url") == "https://cb.example.test/hook"
        assert call.get("secret") == "whsec_secret"
        assert call.get("timeout") == 5
        payload = cast("dict[str, object]", call.get("payload"))
        assert row.payload == envelope_text(ConcurrentStableDict(payload))
        refreshed = await self.webhook_of(webhook_id)
        assert refreshed is not None and refreshed.fail_count == 0
        assert [item[0] for item in metrics.counters] == [WEBHOOK_PUSH_METRIC]
        assert metrics.counters[0][2] == {"result": "success"}

    async def test_unmatched_event_returns_empty_summary(self) -> None:
        """无订阅命中时不建记录、不外呼。"""
        sender = _FakeSender()
        metrics = _MetricsProbe()

        summary = await self.service(sender=sender, metrics=metrics).handle_event(self.event())

        assert summary.matched == 0
        assert list(sender.calls) == []
        assert list(metrics.counters) == []

    async def test_duplicate_event_skipped_by_short_window(self) -> None:
        """短窗口已标记 → 直接跳过（不建记录、不外呼）。"""
        webhook_id = await self.seed_webhook("dup-window")
        sender = _FakeSender()
        event = self.event()
        client = _FakeRedis()
        dedup = WebhookEventDedup(client=cast("Any", client))
        service = self.service(sender=sender, dedup=dedup)

        first = await service.handle_event(event)
        second = await service.handle_event(event)

        assert (first.created, first.delivered) == (1, 1)
        assert second.skipped_duplicates == 1
        assert second.created == 0
        assert len(sender.calls) == 1
        rows = await self.logs_of(webhook_id)
        assert len([row for row in rows if row.event_id == event.event_id]) == 1

    async def test_duplicate_event_skipped_by_active_record_when_window_misses(self) -> None:
        """短窗口未命中但库内已有活动记录 → 仍跳过并补写短窗口标记。"""
        webhook_id = await self.seed_webhook("dup-db")
        event = self.event()
        await self.seed_log(webhook_id, "exists", event_id=event.event_id, status="failed")
        sender = _FakeSender()
        client = _FakeRedis()
        dedup = WebhookEventDedup(client=cast("Any", client))

        summary = await self.service(sender=sender, dedup=dedup).handle_event(event)

        assert summary.skipped_duplicates == 1
        assert list(sender.calls) == []
        assert await dedup.seen(tenant_id="1001", webhook_id=webhook_id, event_id=event.event_id or "") is True

    async def test_integrity_error_on_create_treated_as_duplicate(self) -> None:
        """并发撞唯一约束：创建异常折算重复受理并补写标记。"""
        await self.seed_webhook("dup-integrity")
        event = self.event()

        async def _boom(self: SysWebhookLogRepository, **values: object) -> Any:
            del self, values
            raise IntegrityError("insert", {}, Exception("dup"))

        self.monkeypatch.setattr(SysWebhookLogRepository, "create", _boom)
        summary = await self.service().handle_event(event)

        assert summary.matched == 1
        assert summary.skipped_duplicates == 1
        assert summary.created == 0

    async def test_first_failure_schedules_retry(self) -> None:
        """首投失败：保持 pending、retry_count=0、按 base×2^0 排下次、不改 fail_count。"""
        webhook_id = await self.seed_webhook("fail-schedule")
        sender = _FakeSender(WebhookResult(delivered=False, status_code=500, attempts=1, error="HTTP 500"))
        metrics = _MetricsProbe()

        summary = await self.service(
            sender=sender, metrics=metrics, config=_config(max_retries=2, backoff=2)
        ).handle_event(self.event())

        assert (summary.created, summary.retried) == (1, 1)
        rows = await self.logs_of(webhook_id)
        row = rows[0]
        assert row.status == "pending"
        assert row.retry_count == 0
        assert row.next_retry_at == _NOW + timedelta(seconds=2)
        assert row.error_msg == "HTTP 500"
        subscription = await self.webhook_of(webhook_id)
        assert subscription is not None and subscription.fail_count == 0
        assert [(item[0], item[2]) for item in metrics.counters] == [
            (WEBHOOK_PUSH_METRIC, {"result": "failed"}),
            (WEBHOOK_PUSH_METRIC, {"result": "retry"}),
        ]

    async def test_first_failure_exhausted_with_auto_disable(self) -> None:
        """`max_retries=0` 首败即 failed；达阈值同事务停用订阅并输出告警指标。"""
        webhook_id = await self.seed_webhook("fail-exhaust")
        sender = _FakeSender(WebhookResult(delivered=False, status_code=500, attempts=1, error="HTTP 500"))
        metrics = _MetricsProbe()

        summary = await self.service(
            sender=sender,
            metrics=metrics,
            config=_config(max_retries=0, threshold=1),
        ).handle_event(self.event())

        assert (summary.failed, summary.auto_disabled) == (1, 1)
        rows = await self.logs_of(webhook_id)
        row = rows[0]
        assert row.status == "failed"
        assert row.next_retry_at is None
        assert row.retry_count == 0
        subscription = await self.webhook_of(webhook_id)
        assert subscription is not None
        assert subscription.status == "disabled"
        assert subscription.fail_count == 1
        assert [(item[0], item[2]) for item in metrics.counters] == [
            (WEBHOOK_PUSH_METRIC, {"result": "failed"}),
            (WEBHOOK_AUTO_DISABLED_METRIC, {}),
        ]

    async def test_first_failure_exhausted_below_threshold_stays_enabled(self) -> None:
        """耗尽但未达阈值：记录 failed、fail_count 累计、订阅保持启用。"""
        webhook_id = await self.seed_webhook("fail-below")
        sender = _FakeSender(WebhookResult(delivered=False, attempts=1, error="bad"))

        summary = await self.service(sender=sender, config=_config(max_retries=0, threshold=3)).handle_event(
            self.event()
        )

        assert (summary.failed, summary.auto_disabled) == (1, 0)
        subscription = await self.webhook_of(webhook_id)
        assert subscription is not None
        assert (subscription.status, subscription.fail_count) == ("enabled", 1)

    async def test_sender_exception_converted_to_failure(self) -> None:
        """发送器抛异常折算为投递失败（不外抛）。"""
        webhook_id = await self.seed_webhook("sender-boom")
        sender = _FakeSender(error=RuntimeError("duplicate"))

        summary = await self.service(sender=sender, config=_config(max_retries=1)).handle_event(self.event())

        assert summary.retried == 1
        rows = await self.logs_of(webhook_id)
        assert "duplicate" in (rows[0].error_msg or "")

    async def test_key_unavailable_counts_no_failure_and_no_disable(self) -> None:
        """密钥不可用：记失败排退避 / 耗尽置 failed，但不计 fail_count、不停用订阅。"""
        webhook_id = await self.seed_webhook("key-bad", secret="enc:v1:unknown:abc")
        sender = _FakeSender()
        metrics = _MetricsProbe()

        summary = await self.service(
            sender=sender,
            metrics=metrics,
            config=_config(max_retries=0, threshold=1),
        ).handle_event(self.event())

        assert summary.failed == 1
        assert summary.auto_disabled == 0
        rows = await self.logs_of(webhook_id)
        assert rows[0].status == "failed"
        assert rows[0].error_msg == "密钥不可用"
        assert list(sender.calls) == []
        subscription = await self.webhook_of(webhook_id)
        assert subscription is not None
        assert (subscription.status, subscription.fail_count) == ("enabled", 0)

    async def test_invalid_payload_snapshot_counts_no_failure(self) -> None:
        """记录快照非法：折算失败但不计入 fail_count / 停用。"""
        webhook_id = await self.seed_webhook("snapshot-bad")
        await self.seed_log(
            webhook_id,
            "bad-json",
            event_id=self.slug("evt"),
            next_retry_at=_NOW - timedelta(seconds=1),
            payload="not-json",
        )
        sender = _FakeSender()
        self.restrict_due(ConcurrentStableList([webhook_id]))

        summary = await self.service(
            sender=sender,
            config=_config(max_retries=0, threshold=1),
        ).scan_due()

        assert summary.failed == 1
        rows = await self.logs_of(webhook_id)
        assert rows[0].error_msg == "事件快照非法"
        assert list(sender.calls) == []
        subscription = await self.webhook_of(webhook_id)
        assert subscription is not None and (subscription.status, subscription.fail_count) == ("enabled", 0)

    async def test_non_dict_payload_snapshot_is_invalid(self) -> None:
        """快照 JSON 非对象同样视为非法。"""
        webhook_id = await self.seed_webhook("snapshot-list")
        await self.seed_log(
            webhook_id,
            "list-json",
            next_retry_at=_NOW - timedelta(seconds=1),
            payload="[1,2]",
        )

        self.restrict_due(ConcurrentStableList([webhook_id]))
        summary = await self.service(sender=_FakeSender(), config=_config(max_retries=0, threshold=1)).scan_due()

        assert summary.failed == 1

    async def test_missing_log_returns_conflict(self) -> None:
        """结算时记录不存在（被并发清理）返回冲突结果。"""
        outcome = await self.service()._deliver(999999, initial=True, expected_version=1, config=_config())  # pyright: ignore[reportPrivateUsage]

        assert outcome.kind == "conflict"

    async def test_settle_conflict_paths(self) -> None:
        """结算条件更新 0 行（版本已变）返回冲突：成功 / 失败路径。"""
        await self.seed_webhook("settle-conflict")
        sender = _FakeSender(WebhookResult(delivered=True, attempts=1))

        async def _false_settle(self: SysWebhookLogRepository, *args: object, **kwargs: object) -> bool:
            del self, args, kwargs
            return False

        self.monkeypatch.setattr(SysWebhookLogRepository, "settle", _false_settle)
        success_summary = await self.service(sender=sender).handle_event(self.event())
        assert success_summary.conflicts == 1

        sender_fail = _FakeSender(WebhookResult(delivered=False, attempts=1, error="x"))
        fail_summary = await self.service(sender=sender_fail, config=_config(max_retries=1)).handle_event(
            self.event(event_id=self.slug("evt-fail"))
        )
        assert fail_summary.conflicts == 1

    async def test_abort_settle_conflict(self) -> None:
        """订阅停用终止记录时结算冲突返回冲突。"""
        disabled_id = await self.seed_webhook("settle-abort", status="disabled")
        await self.seed_log(disabled_id, "abort", next_retry_at=_NOW - timedelta(seconds=1))

        async def _false_settle(self: SysWebhookLogRepository, *args: object, **kwargs: object) -> bool:
            del self, args, kwargs
            return False

        self.monkeypatch.setattr(SysWebhookLogRepository, "settle", _false_settle)
        self.restrict_due(ConcurrentStableList([disabled_id]))
        aborted = await self.service(config=_config()).scan_due()
        assert aborted.scanned == 1
        assert aborted.conflicts == 1

    async def test_aborted_outcome_counted(self) -> None:
        """订阅在匹配后被停用 / 删除：终止结果为 aborted 并计入汇总。"""
        await self.seed_webhook("abort-outcome")
        service = self.service()

        async def _aborted(_self: WebhookPushService, log_id: int, **kwargs: object) -> _Outcome:
            del _self, log_id, kwargs
            return _Outcome(kind="aborted")

        self.monkeypatch.setattr(WebhookPushService, "_deliver", _aborted)
        summary = await service.handle_event(self.event())

        assert summary.matched == 1
        assert summary.aborted == 1

    async def test_tenant_without_id_uses_code_key(self) -> None:
        """租户无主键时幂等键租户位回落租户编码。"""
        webhook_id = await self.seed_webhook("tenant-noid")
        tenant = TenantContext(code="demo", db_key="tenant_demo", name="演示租户")
        service = WebhookPushService(
            tenant=tenant,
            sender=_FakeSender(),
            secret_cipher=_cipher(),
            session_opener=self.opener(),
            config_loader=lambda: _await_config(_config()),
            dedup=WebhookEventDedup(client=cast("Any", _FakeRedis())),
        )

        summary = await service.handle_event(self.event())

        assert summary.delivered == 1
        rows = await self.logs_of(webhook_id)
        assert len(rows) == 1

    async def test_consumer_propagates_event_consume_error_and_make_opener(self) -> None:
        """消费处理器透传 `EventConsumeError`；默认会话开合器按租户库键开合。"""
        from contextlib import asynccontextmanager

        class _ErrService:
            async def handle_event(self, event: EventEnvelope, *, matcher: object = None) -> Any:
                del event, matcher
                raise EventConsumeError("bad event")

        class _Lookup:
            async def by_id(self, tenant_id: str, *, readonly: bool = False) -> TenantContext:
                del tenant_id, readonly
                return _tenant()

        consumer = WebhookPushConsumer(
            "wf.task.completed",
            tenant_lookup=cast("Any", _Lookup()),
            session_opener=self.opener(),
            service_factory=lambda _tenant_ctx, _opener: cast("Any", _ErrService()),
        )
        with pytest.raises(EventConsumeError, match="bad event"):
            await consumer.consume(self.event())

        sentinel = object()

        @asynccontextmanager
        async def _fake_scope(*args: object, **kwargs: object) -> AsyncGenerator[object]:
            del args, kwargs
            yield sentinel

        import bms_open.domains.open.services.webhook_push as push_mod

        self.monkeypatch.setattr(push_mod, "session_scope", _fake_scope)
        opener = make_tenant_session_opener(cast("Any", object()))
        async with opener(_tenant()) as session:
            assert session is sentinel
        opener_with_factory = make_tenant_session_opener(cast("Any", object()), factory=cast("Any", object()))
        async with opener_with_factory(_tenant()) as session2:
            assert session2 is sentinel

    async def test_consumer_wraps_service_errors_and_passes_matcher(self) -> None:
        """消费处理器：服务基础设施异常转 `EventConsumeError`；服务工厂与匹配器传入。"""
        captured: ConcurrentStableList[str] = ConcurrentStableList()

        class _BoomService:
            async def handle_event(self, event: EventEnvelope, *, matcher: object = None) -> Any:
                del event
                captured.add(type(matcher).__name__)
                raise RuntimeError("db down")

        class _Lookup:
            async def by_id(self, tenant_id: str, *, readonly: bool = False) -> TenantContext:
                del tenant_id, readonly
                return _tenant()

        consumer = WebhookPushConsumer(
            "wf.task.completed",
            tenant_lookup=cast("Any", _Lookup()),
            session_opener=self.opener(),
            service_factory=lambda _tenant_ctx, _opener: cast("Any", _BoomService()),
        )
        with pytest.raises(EventConsumeError, match="网络回调推送处理失败"):
            await consumer.consume(self.event())

        assert list(captured) == ["WebhookSubscriptionMatcher"]


class TestResolversAndHelpers(ServiceUnitCase):
    """插件解析辅助与配置加载器。"""

    def test_resolvers_pass_provider_and_version(self) -> None:
        """解析器按配置 provider 与契约版本调用插件注册表；指标 provider 为空返回 None。"""
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()
        sentinel = object()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(push_module, "resolve_plugin", _resolve)
        settings = cast(
            "Settings",
            SimpleNamespace(
                secret_cipher=SimpleNamespace(provider="aesgcm"),
                webhook_sender=SimpleNamespace(provider="httpx"),
                metrics=SimpleNamespace(provider="prometheus"),
            ),
        )
        no_metrics = cast(
            "Settings",
            SimpleNamespace(
                secret_cipher=SimpleNamespace(provider="aesgcm"),
                webhook_sender=SimpleNamespace(provider="httpx"),
                metrics=SimpleNamespace(provider=""),
            ),
        )

        assert resolve_secret_cipher(settings) is sentinel
        assert resolve_webhook_sender(settings) is sentinel
        assert resolve_optional_metrics(settings) is sentinel
        assert resolve_optional_metrics(no_metrics) is None
        assert [item[0] for item in recorded] == ["secret_cipher", "webhook_sender", "metrics"]

    async def test_config_loader_uses_sql_source(self) -> None:
        """配置加载器经 SQL 取数并回落 `[open]` 默认值。"""

        class _Source:
            def __init__(self, *, engines: object) -> None:
                self.engines = engines

            async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
                del keys
                values = ConcurrentStableDict[str, str]()
                values.set("open.webhook.max_retries", "9")
                return values

        self.monkeypatch.setattr(push_module, "SqlConfigSource", _Source)
        loader = make_config_loader(cast("Any", object()))

        config = await loader()

        assert config.webhook_max_retries == 9
        assert config.webhook_backoff_base_seconds == OpenSettings().webhook_backoff_base_seconds


async def _await_config(value: OpenConfig) -> OpenConfig:
    """把配置对象包装为协程返回。"""
    return value
