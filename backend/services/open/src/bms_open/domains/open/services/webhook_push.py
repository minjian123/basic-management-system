"""网络回调推送核心：信封构建 / 脱敏截断 / 事件幂等 / 状态机 / 自动停用 / 指标日志（阶段十 04_02）。

- 推送体固定五字段 `{event_id, type, tenant_id, occurred_at, payload}`；`payload` 经 `mask_sensitive`
  脱敏；超 8192 字符将 `payload` 置换为合法 JSON 截断标记对象；正文与 `sys_webhook_log.payload`
  同源（`serialize_webhook_body` 稳定序列化），首次 / 自动重试 / 手动重试完全一致；
- 事件标识幂等：Redis 只读预判 + 建记录后标记（TTL 600 秒，不可用降级放行）+ 库内活动记录查重 +
  唯一约束兜底；重复消费不重复建记录、不重复推送；
- 失败指数退避：`retry_count` 不含首投；首败保持 0，下次 `now + base × 2^retry_count`；重试失败
  `retry_count + 1`；`retry_count ≥ max_retries` 置 `failed`；`max_retries=0` 首败即 `failed`；
- 连续失败：仅终态 `failed` 累计 `fail_count`，任意成功清零；达阈值同事务停用订阅并输出告警日志 /
  指标；密钥异常记失败退避但不计停用；停用 / 软删订阅的待重试记录终止为 `failed`；
- 重试扫描：按 `(status, next_retry_at)` 取到期 `pending`，条件更新租约抢占（`id + status + version`
  顺延 `next_retry_at` 并 `version+1`），多实例 / 重入安全；单轮批大小 100，租约余量 30 秒。
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError

from bms_core.audit.open_call import sanitize_audit_error_msg
from bms_core.cache.base import build_cache_key
from bms_core.config.open_config import OpenConfig
from bms_core.config.sql import SqlConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings, get_settings
from bms_core.core.context import (
    reset_current_tenant,
    reset_current_tenant_id,
    reset_tenant_context,
    set_current_tenant,
    set_current_tenant_id,
    set_tenant_context,
)
from bms_core.core.exceptions import ConfigError, EventConsumeError
from bms_core.core.logging import get_logger, mask_sensitive
from bms_core.core.objects import BaseFrameworkObject, BaseValueObject
from bms_core.core.plugin import resolve_plugin
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import DbSession, SessionFactory, session_scope
from bms_core.db.tenant import TenantContext
from bms_core.events.base import EventEnvelope
from bms_core.metrics.base import BaseMetrics
from bms_core.outbound.webhook import BaseWebhookSender, WebhookResult, serialize_webhook_body
from bms_core.redis.base import shared_async_client
from bms_core.security.base import BaseSecretCipher
from bms_open.domains.open.repositories.webhook import SysWebhookLogRepository, SysWebhookRepository
from bms_open.domains.open.services.webhook_matcher import WebhookSubscriptionMatcher

__all__ = [
    "WEBHOOK_AUTO_DISABLED_METRIC",
    "WEBHOOK_BACKLOG_METRIC",
    "WEBHOOK_EVENT_DEDUP_TTL_SECONDS",
    "WEBHOOK_LEASE_MARGIN_SECONDS",
    "WEBHOOK_PAYLOAD_MAX_CHARS",
    "WEBHOOK_PUSH_METRIC",
    "WEBHOOK_RETRY_BATCH_SIZE",
    "SessionOpener",
    "WebhookEventDedup",
    "WebhookPushService",
    "build_envelope",
    "envelope_text",
    "make_config_loader",
    "make_tenant_session_opener",
    "resolve_optional_metrics",
    "resolve_secret_cipher",
    "resolve_webhook_sender",
    "sanitize_error_msg",
    "tenant_scope",
]

_LOGGER = get_logger("bms")

WEBHOOK_PAYLOAD_MAX_CHARS = 8192
"""推送正文（脱敏信封 JSON）长度上限；超出置换为合法 JSON 截断标记对象。"""

WEBHOOK_EVENT_DEDUP_TTL_SECONDS = 600
"""事件标识短窗口幂等键 TTL（秒）。"""

WEBHOOK_RETRY_BATCH_SIZE = 100
"""单轮每租户到期重试扫描批大小。"""

WEBHOOK_LEASE_MARGIN_SECONDS = 30
"""重试扫描租约余量（秒；租约窗口 = 推送超时 + 本余量）。"""

WEBHOOK_PUSH_METRIC = "bms_webhook_push_total"
"""推送尝试计数指标名（标签 `result ∈ success / failed / retry`）。"""

WEBHOOK_BACKLOG_METRIC = "bms_webhook_push_backlog"
"""待重试 / 待投递积压 gauge 指标名。"""

WEBHOOK_AUTO_DISABLED_METRIC = "bms_webhook_auto_disabled_total"
"""连续失败自动停用订阅计数指标名。"""

_TENANT_LABEL = "tenant_id"

type SessionOpener = Callable[[TenantContext], AbstractAsyncContextManager[DbSession]]
"""按租户上下文开合租户库会话。"""

type ConfigLoader = Callable[[], Awaitable[OpenConfig]]
"""按当前租户上下文加载 `[open]` 生效参数。"""


@dataclass(frozen=True)
class PushEventSummary(BaseValueObject):
    """单事件推送处理汇总（消费处理器返回，供日志与测试断言）。"""

    matched: int = 0
    created: int = 0
    delivered: int = 0
    retried: int = 0
    failed: int = 0
    aborted: int = 0
    skipped_duplicates: int = 0
    conflicts: int = 0
    auto_disabled: int = 0


@dataclass(frozen=True)
class RetryScanSummary(BaseValueObject):
    """单轮到期重试扫描汇总。"""

    scanned: int = 0
    delivered: int = 0
    retried: int = 0
    failed: int = 0
    aborted: int = 0
    conflicts: int = 0
    skipped: int = 0
    auto_disabled: int = 0
    backlog: int = 0


@dataclass(frozen=True)
class _MatchedWebhook(BaseValueObject):
    """命中的启用订阅快照（脱离会话后仍可用）。"""

    webhook_id: int
    url: str


@dataclass(frozen=True)
class _LogSnapshot(BaseValueObject):
    """待投递记录快照。"""

    log_id: int
    webhook_id: int
    event_id: str
    event: str
    payload: str
    url: str
    retry_count: int


@dataclass(frozen=True)
class _WebhookSnapshot(BaseValueObject):
    """订阅密钥与状态快照。"""

    status: str
    secret: str


@dataclass(frozen=True)
class _Outcome(BaseValueObject):
    """单次投递结算结果。"""

    kind: str
    auto_disabled: bool = False


def _utc_now() -> datetime:
    """当前 UTC 时间（naive，跨库统一口径）。

    Returns:
        datetime: 当前 UTC 时间。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def _tenant_key(tenant: TenantContext) -> str:
    """租户短窗口键的租户位（主键优先，缺失回落编码）。

    Args:
        tenant: 租户上下文。

    Returns:
        str: 租户标识字符串。
    """
    if tenant.tenant_id is not None:
        return str(tenant.tenant_id)
    return tenant.code


def _occurred_at_text(value: datetime | None, *, now: datetime) -> str:
    """事件发生时间归一到 UTC ISO8601（秒精度带 Z）。

    Args:
        value: 事件发生时间（可空）。
        now: 当前 UTC 时间（naive）。

    Returns:
        str: `YYYY-MM-DDTHH:MM:SSZ`。
    """
    moment = value if value is not None else now
    if moment.tzinfo is not None:
        moment = moment.astimezone(UTC).replace(tzinfo=None)
    return moment.replace(microsecond=0).isoformat() + "Z"


def _make_envelope(
    *,
    event_id: str,
    event_type: str,
    tenant_id: str,
    occurred_at: str,
    payload: object,
) -> ConcurrentStableDict[str, object]:
    """按固定五字段与固定键序构造事件信封。

    Args:
        event_id: 事件标识。
        event_type: 事件类型。
        tenant_id: 租户主键字符串。
        occurred_at: 事件发生时间文本。
        payload: 脱敏后载荷对象。

    Returns:
        ConcurrentStableDict[str, object]: 信封对象。
    """
    envelope = ConcurrentStableDict[str, object]()
    envelope.set("event_id", event_id)
    envelope.set("type", event_type)
    envelope.set("tenant_id", tenant_id)
    envelope.set("occurred_at", occurred_at)
    envelope.set("payload", payload)
    return envelope


def _truncate_envelope(
    *,
    event_id: str,
    event_type: str,
    tenant_id: str,
    occurred_at: str,
    payload_text: str,
) -> ConcurrentStableDict[str, object]:
    """把超长脱敏信封的 `payload` 置换为合法 JSON 截断标记对象（二分求最大预览长度）。

    Args:
        event_id: 事件标识。
        event_type: 事件类型。
        tenant_id: 租户主键字符串。
        occurred_at: 事件发生时间文本。
        payload_text: 脱敏载荷序列化文本。

    Returns:
        ConcurrentStableDict[str, object]: 置换后仍 ≤ 上限的信封。
    """

    def _with_preview(length: int) -> ConcurrentStableDict[str, object]:
        marker = ConcurrentStableDict[str, object]()
        marker.set("_truncated", True)
        marker.set("original_length", len(payload_text))
        marker.set("preview", payload_text[:length])
        return _make_envelope(
            event_id=event_id,
            event_type=event_type,
            tenant_id=tenant_id,
            occurred_at=occurred_at,
            payload=marker,
        )

    low = 0
    high = len(payload_text)
    best: ConcurrentStableDict[str, object] | None = None
    while low <= high:
        middle = (low + high) // 2
        candidate = _with_preview(middle)
        text = serialize_webhook_body(candidate)
        if len(text) <= WEBHOOK_PAYLOAD_MAX_CHARS:
            best = candidate
            low = middle + 1
        else:
            high = middle - 1
    return best if best is not None else _with_preview(0)


def build_envelope(
    event: EventEnvelope,
    tenant_id: str,
    *,
    now: datetime | None = None,
) -> ConcurrentStableDict[str, object]:
    """构建事件信封（脱敏 + 超长合法 JSON 截断）。

    Args:
        event: 事件信封。
        tenant_id: 租户主键字符串。
        now: 当前 UTC 时间（None 取当前）。

    Returns:
        ConcurrentStableDict[str, object]: 推送体 / 快照信封。

    Raises:
        EventConsumeError: 事件缺少 `event_id`。
    """
    raw_event_id = event.event_id or ""
    event_id = raw_event_id.strip()
    if not event_id:
        raise EventConsumeError("网络回调事件缺少 event_id")
    current = now if now is not None else _utc_now()
    occurred_at = _occurred_at_text(event.occurred_at, now=current)
    masked = mask_sensitive(event.payload)
    envelope = _make_envelope(
        event_id=event_id,
        event_type=event.event_type,
        tenant_id=tenant_id,
        occurred_at=occurred_at,
        payload=masked,
    )
    text = serialize_webhook_body(envelope)
    if len(text) <= WEBHOOK_PAYLOAD_MAX_CHARS:
        return envelope
    payload_text = serialize_webhook_body(masked)
    return _truncate_envelope(
        event_id=event_id,
        event_type=event.event_type,
        tenant_id=tenant_id,
        occurred_at=occurred_at,
        payload_text=payload_text,
    )


def envelope_text(envelope: ConcurrentStableDict[str, object]) -> str:
    """事件信封稳定序列化（推送正文与日志快照同源）。

    Args:
        envelope: 事件信封对象。

    Returns:
        str: 紧凑 JSON 文本。
    """
    return serialize_webhook_body(envelope)


def sanitize_error_msg(message: str | None) -> str:
    """失败摘要脱敏并截断（≤512 字符；复用审计脱敏口径）。

    Args:
        message: 原始失败摘要。

    Returns:
        str: 脱敏截断后的摘要。
    """
    return sanitize_audit_error_msg(message)


def _load_payload(raw: str) -> ConcurrentStableDict[str, object] | None:
    """从日志快照文本还原信封对象（非法 JSON / 非对象返回 None）。

    Args:
        raw: `sys_webhook_log.payload` 文本。

    Returns:
        ConcurrentStableDict[str, object] | None: 信封对象或 None。
    """
    try:
        parsed = json.loads(raw)
    except ValueError, TypeError:
        return None
    if not isinstance(parsed, dict):
        return None
    result = ConcurrentStableDict[str, object]()
    for key, value in cast("dict[str, object]", parsed).items():
        result.set(str(key), value)
    return result


@asynccontextmanager
async def tenant_scope(tenant: TenantContext) -> AsyncGenerator[None]:
    """在租户上下文内执行后台操作（退出复位）。

    Args:
        tenant: 租户上下文。

    Yields:
        None: 上下文作用域。
    """
    context_token = set_tenant_context(tenant)
    code_token = set_current_tenant(tenant.code)
    id_token = set_current_tenant_id(str(tenant.tenant_id) if tenant.tenant_id is not None else None)
    try:
        yield
    finally:
        reset_tenant_context(context_token)
        reset_current_tenant(code_token)
        reset_current_tenant_id(id_token)


class WebhookEventDedup(BaseFrameworkObject):
    """事件标识短窗口幂等（Redis 只读预判 + 建记录后标记；不可用降级放行）。"""

    def __init__(self, *, ttl: int = WEBHOOK_EVENT_DEDUP_TTL_SECONDS, client: Redis | None = None) -> None:
        """初始化。

        Args:
            ttl: 键有效期（秒）。
            client: 注入的异步 Redis 客户端（测试用）；None 取共享客户端。
        """
        self._ttl = ttl
        self._client = client

    @property
    def client(self) -> Redis:
        """取异步客户端（显式注入优先，否则取共享客户端）。

        Returns:
            Redis: Redis 异步客户端。
        """
        if self._client is None:
            self._client = shared_async_client()
        return self._client

    @staticmethod
    def key(*, tenant_id: str, webhook_id: int, event_id: str) -> str:
        """构造短窗口幂等键（`bms:{tenant}:open:webhook:{id}:event:{event_id}`）。

        Args:
            tenant_id: 租户标识。
            webhook_id: 订阅主键。
            event_id: 事件标识。

        Returns:
            str: Redis 键。
        """
        return build_cache_key(
            tenant=tenant_id,
            domain="open",
            business_key=f"webhook:{webhook_id}:event:{event_id}",
        )

    async def seen(self, *, tenant_id: str, webhook_id: int, event_id: str) -> bool:
        """只读预判窗口内是否已受理（Redis 不可用降级放行）。

        Args:
            tenant_id: 租户标识。
            webhook_id: 订阅主键。
            event_id: 事件标识。

        Returns:
            bool: 已受理返回 True；未命中或不可用返回 False。
        """
        key = self.key(tenant_id=tenant_id, webhook_id=webhook_id, event_id=event_id)
        try:
            return bool(await self.client.exists(key))
        except Exception as exc:  # Redis 抖动 / 未启用：降级放行，由库内查重与唯一约束兜底
            _LOGGER.warning("webhook_dedup_degraded", op="seen", webhook_id=webhook_id, error=repr(exc))
            return False

    async def remember(self, *, tenant_id: str, webhook_id: int, event_id: str) -> None:
        """标记事件已被该订阅受理（仅记录提交成功后调用；失败只告警不影响正确性）。

        Args:
            tenant_id: 租户标识。
            webhook_id: 订阅主键。
            event_id: 事件标识。
        """
        key = self.key(tenant_id=tenant_id, webhook_id=webhook_id, event_id=event_id)
        try:
            await self.client.set(key, "1", ex=self._ttl)
        except Exception as exc:
            _LOGGER.warning("webhook_dedup_degraded", op="remember", webhook_id=webhook_id, error=repr(exc))


def make_tenant_session_opener(
    registry: EngineRegistry,
    *,
    factory: SessionFactory | None = None,
) -> SessionOpener:
    """按引擎注册表构造租户库会话开合器。

    Args:
        registry: 引擎注册表。
        factory: 异步会话工厂（None 新建）。

    Returns:
        SessionOpener: 会话开合器。
    """

    @asynccontextmanager
    async def _open(tenant: TenantContext) -> AsyncGenerator[DbSession]:
        async with session_scope(
            registry, db_key=tenant.db_key, factory=factory if factory is not None else SessionFactory()
        ) as session:
            yield session

    return _open


def make_config_loader(registry: EngineRegistry) -> ConfigLoader:
    """按引擎注册表构造 `[open]` 生效参数加载器（当前租户上下文 → sys_config → [open] 回落）。

    Args:
        registry: 引擎注册表。

    Returns:
        ConfigLoader: 异步零参加载器。
    """

    async def _load() -> OpenConfig:
        source = SqlConfigSource(engines=registry)
        return await OpenConfig.load(source)

    return _load


def resolve_secret_cipher(settings: Settings | None = None) -> BaseSecretCipher:
    """解析敏感数据加密实现（按 `[secret_cipher].provider`）。

    Args:
        settings: 应用配置（None 取全局单例）。

    Returns:
        BaseSecretCipher: 加密实现。
    """
    resolved = settings if settings is not None else get_settings()
    return cast(
        "BaseSecretCipher",
        resolve_plugin(
            "secret_cipher",
            resolved.secret_cipher.provider,
            expected_version=BaseSecretCipher.contract_version,
        ),
    )


def resolve_webhook_sender(settings: Settings | None = None) -> BaseWebhookSender:
    """解析 Webhook 发送器实现（按 `[webhook_sender].provider`）。

    Args:
        settings: 应用配置（None 取全局单例）。

    Returns:
        BaseWebhookSender: 发送器实现。
    """
    resolved = settings if settings is not None else get_settings()
    return cast(
        "BaseWebhookSender",
        resolve_plugin(
            "webhook_sender",
            resolved.webhook_sender.provider,
            expected_version=BaseWebhookSender.contract_version,
        ),
    )


def resolve_optional_metrics(settings: Settings | None = None) -> BaseMetrics | None:
    """解析指标实现（provider 为空时返回 None，不阻断业务）。

    Args:
        settings: 应用配置（None 取全局单例）。

    Returns:
        BaseMetrics | None: 指标实现或 None。
    """
    resolved = settings if settings is not None else get_settings()
    if not resolved.metrics.provider:
        return None
    return cast(
        "BaseMetrics",
        resolve_plugin(
            "metrics",
            resolved.metrics.provider,
            expected_version=BaseMetrics.contract_version,
        ),
    )


class WebhookPushService(BaseFrameworkObject):
    """绑定单个租户的推送服务：事件处理 / 到期重试扫描 / 状态机结算 / 可观测输出。"""

    def __init__(
        self,
        *,
        tenant: TenantContext,
        sender: BaseWebhookSender,
        secret_cipher: BaseSecretCipher,
        session_opener: SessionOpener,
        config_loader: ConfigLoader,
        dedup: WebhookEventDedup,
        metrics: BaseMetrics | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """初始化。

        Args:
            tenant: 当前租户上下文。
            sender: 出站发送器（单次尝试）。
            secret_cipher: 密钥解密实现。
            session_opener: 按租户开合会话。
            config_loader: `[open]` 生效参数加载器。
            dedup: 事件标识短窗口幂等原语。
            metrics: 指标实现（None 不记指标）。
            clock: 当前 UTC 时间提供者（None 取当前时间）。
        """
        self._tenant = tenant
        self._sender = sender
        self._cipher = secret_cipher
        self._opener = session_opener
        self._config_loader = config_loader
        self._dedup = dedup
        self._metrics = metrics
        self._clock = clock if clock is not None else _utc_now

    async def handle_event(
        self,
        event: EventEnvelope,
        *,
        matcher: WebhookSubscriptionMatcher | None = None,
    ) -> PushEventSummary:
        """处理一条事件：订阅匹配 → 幂等 → 建推送记录 → 首次投递（失败排重试）。

        Args:
            event: 事件信封。
            matcher: 订阅匹配器（None 取默认无缓存实现）。

        Returns:
            PushEventSummary: 处理汇总。

        Raises:
            EventConsumeError: 事件缺 `event_id`（基础设施异常由调用方转换上抛）。
        """
        config = await self._config_loader()
        active_matcher = matcher or WebhookSubscriptionMatcher()
        matched_rows: ConcurrentStableList[_MatchedWebhook] = ConcurrentStableList()
        async with self._opener(self._tenant) as session, session.begin():
            rows = await active_matcher.match(session, event.event_type)
            for row in rows:
                matched_rows.add(_MatchedWebhook(webhook_id=int(row.id), url=row.url))
        _LOGGER.debug("webhook_push_matched", event_type=event.event_type, matched=len(matched_rows))
        if not matched_rows:
            return PushEventSummary()
        now = self._clock()
        envelope = build_envelope(event, _tenant_key(self._tenant), now=now)
        event_id = cast("str", envelope.get("event_id") or "")
        body_text = envelope_text(envelope)
        occurred_at = event.occurred_at if event.occurred_at is not None else now
        occurred_at = (
            occurred_at.astimezone(UTC).replace(tzinfo=None) if occurred_at.tzinfo is not None else occurred_at
        )
        tenant_key = _tenant_key(self._tenant)
        summary = PushEventSummary(matched=len(matched_rows))
        for webhook in matched_rows:
            if await self._dedup.seen(tenant_id=tenant_key, webhook_id=webhook.webhook_id, event_id=event_id):
                summary = _bump(summary, "skipped_duplicates")
                continue
            created = await self._create_log(
                webhook_id=webhook.webhook_id,
                event_id=event_id,
                event_type=event.event_type,
                body_text=body_text,
                url=webhook.url,
                occurred_at=occurred_at,
            )
            if created is None:
                await self._dedup.remember(tenant_id=tenant_key, webhook_id=webhook.webhook_id, event_id=event_id)
                summary = _bump(summary, "skipped_duplicates")
                continue
            log_id, log_version = created
            await self._dedup.remember(tenant_id=tenant_key, webhook_id=webhook.webhook_id, event_id=event_id)
            summary = _bump(summary, "created")
            outcome = await self._deliver(log_id, initial=True, expected_version=log_version, config=config)
            summary = _apply_outcome(summary, outcome)
        return summary

    async def scan_due(self, *, limit: int = WEBHOOK_RETRY_BATCH_SIZE) -> RetryScanSummary:
        """执行一轮到期重试扫描（条件更新租约防重，逐条结算，统计积压）。

        Args:
            limit: 单轮每租户批大小上限。

        Returns:
            RetryScanSummary: 扫描汇总。
        """
        config = await self._config_loader()
        candidates: ConcurrentStableList[tuple[int, int]] = ConcurrentStableList()
        async with self._opener(self._tenant) as session, session.begin():
            rows = await SysWebhookLogRepository(session).list_due(self._clock(), limit=limit)
            for row in rows:
                candidates.add((int(row.id), int(row.version)))
        scanned = len(candidates)
        delivered = 0
        retried = 0
        failed = 0
        aborted = 0
        conflicts = 0
        skipped = 0
        auto_disabled = 0
        for log_id, version in candidates:
            lease_until = self._clock() + timedelta(
                seconds=config.webhook_timeout_seconds + WEBHOOK_LEASE_MARGIN_SECONDS
            )
            claimed = False
            async with self._opener(self._tenant) as session, session.begin():
                claimed = await SysWebhookLogRepository(session).claim_due(
                    log_id, expected_version=version, lease_until=lease_until
                )
            if not claimed:
                skipped += 1
                continue
            outcome = await self._deliver(log_id, initial=False, expected_version=version + 1, config=config)
            if outcome.kind == "delivered":
                delivered += 1
            elif outcome.kind == "retried":
                retried += 1
            elif outcome.kind == "failed":
                failed += 1
            elif outcome.kind == "aborted":
                aborted += 1
            else:
                conflicts += 1
            if outcome.auto_disabled:
                auto_disabled += 1
        backlog = 0
        async with self._opener(self._tenant) as session, session.begin():
            backlog = await SysWebhookLogRepository(session).count_pending()
        await self._safe_gauge(
            WEBHOOK_BACKLOG_METRIC,
            float(backlog),
            labels=_tenant_labels(_tenant_key(self._tenant)),
        )
        _LOGGER.info(
            "webhook_retry_scan",
            tenant_id=_tenant_key(self._tenant),
            scanned=scanned,
            delivered=delivered,
            retried=retried,
            failed=failed,
            aborted=aborted,
            skipped=skipped,
            conflicts=conflicts,
            auto_disabled=auto_disabled,
            backlog=backlog,
        )
        return RetryScanSummary(
            scanned=scanned,
            delivered=delivered,
            retried=retried,
            failed=failed,
            aborted=aborted,
            conflicts=conflicts,
            skipped=skipped,
            auto_disabled=auto_disabled,
            backlog=backlog,
        )

    async def _create_log(
        self,
        *,
        webhook_id: int,
        event_id: str,
        event_type: str,
        body_text: str,
        url: str,
        occurred_at: datetime,
    ) -> tuple[int, int] | None:
        """创建推送记录（已存在活动记录 / 并发撞唯一约束返回 None）。

        Args:
            webhook_id: 订阅主键。
            event_id: 事件标识。
            event_type: 事件类型。
            body_text: 脱敏后的推送正文 / 快照文本。
            url: 推送目标地址。
            occurred_at: 事件发生时间（UTC）。

        Returns:
            tuple[int, int] | None: 新建记录的（主键, 版本）；重复受理返回 None。
        """
        now = self._clock()
        try:
            async with self._opener(self._tenant) as session, session.begin():
                logs = SysWebhookLogRepository(session)
                existing = await logs.find_active(webhook_id, event_id)
                if existing is not None:
                    return None
                created = await logs.create(
                    webhook_id=webhook_id,
                    event_id=event_id,
                    event=event_type,
                    payload=body_text,
                    url=url,
                    status="pending",
                    retry_count=0,
                    next_retry_at=now,
                    error_msg=None,
                    occurred_at=occurred_at,
                )
                return int(created.id), int(created.version)
        except IntegrityError:
            return None

    async def _deliver(
        self,
        log_id: int,
        *,
        initial: bool,
        expected_version: int,
        config: OpenConfig,
    ) -> _Outcome:
        """执行一次投递并结算记录 / 订阅 / 状态机（对外投递失败不外抛）。

        Args:
            log_id: 推送记录主键。
            initial: 是否首次投递。
            expected_version: 结算时的期望乐观锁版本。
            config: `[open]` 生效参数。

        Returns:
            _Outcome: 结算结果。
        """
        snapshot: _LogSnapshot | None = None
        webhook: _WebhookSnapshot | None = None
        async with self._opener(self._tenant) as session, session.begin():
            logs = SysWebhookLogRepository(session)
            row = await logs.get(log_id)
            if row is None:
                return _Outcome(kind="conflict")
            snapshot = _LogSnapshot(
                log_id=int(row.id),
                webhook_id=int(row.webhook_id),
                event_id=row.event_id,
                event=row.event,
                payload=row.payload,
                url=row.url,
                retry_count=int(row.retry_count),
            )
            webhook_row = await SysWebhookRepository(session).get(int(row.webhook_id))
            if webhook_row is not None:
                webhook = _WebhookSnapshot(status=webhook_row.status, secret=webhook_row.secret)
        if webhook is None:
            return await self._abort(snapshot, expected_version=expected_version, reason="订阅已删除")
        if webhook.status != "enabled":
            return await self._abort(snapshot, expected_version=expected_version, reason="订阅已停用")
        result: WebhookResult
        count_failure = True
        try:
            secret = self._cipher.decrypt(webhook.secret)
        except ConfigError:
            count_failure = False
            _LOGGER.warning(
                "webhook_push_problem",
                webhook_id=snapshot.webhook_id,
                event_id=snapshot.event_id,
                reason="key_unavailable",
            )
            result = WebhookResult(delivered=False, attempts=1, error="密钥不可用")
        else:
            payload = _load_payload(snapshot.payload)
            if payload is None:
                count_failure = False
                _LOGGER.warning(
                    "webhook_push_problem",
                    webhook_id=snapshot.webhook_id,
                    event_id=snapshot.event_id,
                    reason="payload_invalid",
                )
                result = WebhookResult(delivered=False, attempts=1, error="事件快照非法")
            else:
                try:
                    result = await self._sender.send(
                        snapshot.url,
                        payload,
                        secret=secret,
                        timeout=config.webhook_timeout_seconds,
                    )
                except Exception as exc:  # 兜底：发送器异常一律折算为投递失败，不外抛
                    result = WebhookResult(delivered=False, attempts=1, error=repr(exc))
        if result.delivered:
            return await self._settle_success(
                snapshot,
                expected_version=expected_version,
                retry_count=snapshot.retry_count if initial else snapshot.retry_count + 1,
                status_code=result.status_code,
                config=config,
            )
        return await self._settle_failure(
            snapshot,
            expected_version=expected_version,
            initial=initial,
            error_text=sanitize_error_msg(result.error or "投递失败"),
            status_code=result.status_code,
            count_failure=count_failure,
            config=config,
        )

    async def _abort(self, snapshot: _LogSnapshot, *, expected_version: int, reason: str) -> _Outcome:
        """订阅停用 / 已删除：不再投递，记录终止为 `failed`（不计 `fail_count`）。

        Args:
            snapshot: 记录快照。
            expected_version: 期望版本。
            reason: 终止原因。

        Returns:
            _Outcome: 结算结果（aborted 或 conflict）。
        """
        settled = False
        async with self._opener(self._tenant) as session, session.begin():
            settled = await SysWebhookLogRepository(session).settle(
                snapshot.log_id,
                expected_version=expected_version,
                status="failed",
                retry_count=snapshot.retry_count,
                next_retry_at=None,
                error_msg=sanitize_error_msg(reason),
            )
        if not settled:
            _LOGGER.warning("webhook_push_state_conflict", webhook_id=snapshot.webhook_id, event_id=snapshot.event_id)
            return _Outcome(kind="conflict")
        _LOGGER.warning(
            "webhook_push_problem",
            webhook_id=snapshot.webhook_id,
            event_id=snapshot.event_id,
            reason=reason,
        )
        return _Outcome(kind="aborted")

    async def _settle_success(
        self,
        snapshot: _LogSnapshot,
        *,
        expected_version: int,
        retry_count: int,
        status_code: int | None,
        config: OpenConfig,
    ) -> _Outcome:
        """成功结算：记录成功、订阅 `fail_count` 清零、指标与日志。

        Args:
            snapshot: 记录快照。
            expected_version: 期望版本。
            retry_count: 本次结算后的已重试次数。
            status_code: 响应状态码。
            config: 生效参数（保留供后续扩展）。

        Returns:
            _Outcome: 结算结果。
        """
        _ = config
        settled = False
        async with self._opener(self._tenant) as session, session.begin():
            settled = await SysWebhookLogRepository(session).settle(
                snapshot.log_id,
                expected_version=expected_version,
                status="success",
                retry_count=retry_count,
                next_retry_at=None,
                error_msg=None,
            )
            if settled:
                await SysWebhookRepository(session).reset_fail_count(snapshot.webhook_id)
        if not settled:
            _LOGGER.warning("webhook_push_state_conflict", webhook_id=snapshot.webhook_id, event_id=snapshot.event_id)
            return _Outcome(kind="conflict")
        await self._safe_counter(WEBHOOK_PUSH_METRIC, labels=_result_labels("success"))
        _LOGGER.info(
            "webhook_push_succeeded",
            webhook_id=snapshot.webhook_id,
            event_id=snapshot.event_id,
            event_type=snapshot.event,
            status_code=status_code,
            retry_count=retry_count,
        )
        return _Outcome(kind="delivered")

    async def _settle_failure(
        self,
        snapshot: _LogSnapshot,
        *,
        expected_version: int,
        initial: bool,
        error_text: str,
        status_code: int | None,
        count_failure: bool,
        config: OpenConfig,
    ) -> _Outcome:
        """失败结算：指数退避 / 耗尽 / 自动停用 / 指标与日志。

        Args:
            snapshot: 记录快照。
            expected_version: 期望版本。
            initial: 是否首次投递。
            error_text: 已脱敏截断的失败摘要。
            status_code: 响应状态码（可空）。
            count_failure: 是否计入 `fail_count` 与自动停用（密钥 / 快照异常为 False）。
            config: 生效参数。

        Returns:
            _Outcome: 结算结果。
        """
        now = self._clock()
        new_retry_count = snapshot.retry_count if initial else snapshot.retry_count + 1
        exhausted = new_retry_count >= config.webhook_max_retries
        next_retry_at: datetime | None = None
        if not exhausted:
            delay_seconds = config.webhook_backoff_base_seconds * (2**new_retry_count)
            next_retry_at = now + timedelta(seconds=delay_seconds)
        settled = False
        auto_disabled = False
        new_fail_count: int | None = None
        async with self._opener(self._tenant) as session, session.begin():
            settled = await SysWebhookLogRepository(session).settle(
                snapshot.log_id,
                expected_version=expected_version,
                status="failed" if exhausted else "pending",
                retry_count=new_retry_count,
                next_retry_at=next_retry_at,
                error_msg=error_text,
            )
            if settled and exhausted and count_failure:
                webhooks = SysWebhookRepository(session)
                new_fail_count = await webhooks.increment_fail_count(snapshot.webhook_id)
                if new_fail_count is not None and new_fail_count >= config.webhook_fail_threshold:
                    auto_disabled = await webhooks.disable_if_threshold(
                        snapshot.webhook_id, config.webhook_fail_threshold
                    )
        if not settled:
            _LOGGER.warning("webhook_push_state_conflict", webhook_id=snapshot.webhook_id, event_id=snapshot.event_id)
            return _Outcome(kind="conflict")
        await self._safe_counter(WEBHOOK_PUSH_METRIC, labels=_result_labels("failed"))
        _LOGGER.warning(
            "webhook_push_failed",
            webhook_id=snapshot.webhook_id,
            event_id=snapshot.event_id,
            event_type=snapshot.event,
            status_code=status_code,
            retry_count=new_retry_count,
            error=error_text,
        )
        if not exhausted:
            await self._safe_counter(WEBHOOK_PUSH_METRIC, labels=_result_labels("retry"))
            _LOGGER.info(
                "webhook_push_retry_scheduled",
                webhook_id=snapshot.webhook_id,
                event_id=snapshot.event_id,
                retry_count=new_retry_count,
                next_retry_at=next_retry_at.isoformat() if next_retry_at is not None else None,
            )
            return _Outcome(kind="retried")
        _LOGGER.warning(
            "webhook_push_exhausted",
            webhook_id=snapshot.webhook_id,
            event_id=snapshot.event_id,
            event_type=snapshot.event,
            retry_count=new_retry_count,
            fail_count=new_fail_count,
        )
        if auto_disabled:
            await self._safe_counter(WEBHOOK_AUTO_DISABLED_METRIC)
            _LOGGER.error(
                "webhook_subscription_auto_disabled",
                webhook_id=snapshot.webhook_id,
                event_id=snapshot.event_id,
                fail_count=new_fail_count,
                fail_threshold=config.webhook_fail_threshold,
            )
        return _Outcome(kind="failed", auto_disabled=auto_disabled)

    async def _safe_counter(self, name: str, *, labels: ConcurrentStableDict[str, str] | None = None) -> None:
        """记录计数指标（异常只告警，不阻断推送流程）。

        Args:
            name: 指标名。
            labels: 标签集。
        """
        if self._metrics is None:
            return
        try:
            await self._metrics.counter(name, labels=labels)
        except Exception as exc:  # pragma: no cover - 指标实现异常不影响业务
            _LOGGER.warning("webhook_metric_failed", metric=name, error=repr(exc))

    async def _safe_gauge(
        self, name: str, value: float, *, labels: ConcurrentStableDict[str, str] | None = None
    ) -> None:
        """记录瞬时指标（异常只告警，不阻断扫描）。

        Args:
            name: 指标名。
            value: 当前值。
            labels: 标签集。
        """
        if self._metrics is None:
            return
        try:
            await self._metrics.gauge(name, value=value, labels=labels)
        except Exception as exc:  # pragma: no cover - 指标实现异常不影响业务
            _LOGGER.warning("webhook_metric_failed", metric=name, error=repr(exc))


def _result_labels(result: str) -> ConcurrentStableDict[str, str]:
    """构造推送结果指标标签集。

    Args:
        result: 结果取值（success / failed / retry）。

    Returns:
        ConcurrentStableDict[str, str]: 标签集。
    """
    labels = ConcurrentStableDict[str, str]()
    labels.set("result", result)
    return labels


def _tenant_labels(tenant_id: str) -> ConcurrentStableDict[str, str]:
    """构造积压指标租户标签集。

    Args:
        tenant_id: 租户标识。

    Returns:
        ConcurrentStableDict[str, str]: 标签集。
    """
    labels = ConcurrentStableDict[str, str]()
    labels.set(_TENANT_LABEL, tenant_id)
    return labels


def _bump(summary: PushEventSummary, field: str) -> PushEventSummary:
    """按字段名累加汇总计数。

    Args:
        summary: 原汇总。
        field: 字段名。

    Returns:
        PushEventSummary: 新汇总。
    """
    current = cast("int", getattr(summary, field))
    values: ConcurrentStableDict[str, int] = ConcurrentStableDict(
        {
            "matched": summary.matched,
            "created": summary.created,
            "delivered": summary.delivered,
            "retried": summary.retried,
            "failed": summary.failed,
            "aborted": summary.aborted,
            "skipped_duplicates": summary.skipped_duplicates,
            "conflicts": summary.conflicts,
            "auto_disabled": summary.auto_disabled,
        }
    )
    values.set(field, current + 1)
    return PushEventSummary(**values)


def _apply_outcome(summary: PushEventSummary, outcome: _Outcome) -> PushEventSummary:
    """把单次结算结果归并进事件处理汇总。

    Args:
        summary: 当前汇总。
        outcome: 结算结果。

    Returns:
        PushEventSummary: 更新后汇总。
    """
    if outcome.kind == "delivered":
        result = _bump(summary, "delivered")
    elif outcome.kind == "retried":
        result = _bump(summary, "retried")
    elif outcome.kind == "failed":
        result = _bump(summary, "failed")
    elif outcome.kind == "aborted":
        result = _bump(summary, "aborted")
    else:
        result = _bump(summary, "conflicts")
    if outcome.auto_disabled:
        result = _bump(result, "auto_disabled")
    return result
