"""网络回调推送消费组声明与消费处理器（阶段十 04_01 / 04_02）。

- 组名 `webhook-push`（装载时补 `[event_consumer].group_prefix` 缺省 `bms` → `bms-webhook-push`），
  `ordered=False` 并行无序，与审计链组（`audit-chain`）互不影响；
- 订阅事件由可订阅事件清单动态派生（当前 18 条平台可订阅事件；产品可订阅事件在装配前登记同样纳入），
  主题由事件总线按 `topic_for(event_type)` 自动派生，不另配主题；
- 处理器边界（04_02）：解析事件租户 → 订阅匹配 → 生成 / 复用推送记录 → 首次投递（失败排退避重试）；
  对外投递失败绝不上抛，仅基础设施异常抛 `EventConsumeError` 交事件运行时重试与死信。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.core.exceptions import EventConsumeError
from bms_core.core.logging import get_logger
from bms_core.db.engine import EngineFactory
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import DbSession, SessionFactory, session_scope
from bms_core.db.tenant import TenantContext, TenantLookup
from bms_core.db.tenant_source import build_tenant_lookup
from bms_core.events.base import EventConsumer, EventEnvelope
from bms_core.events.consumer_records import EventConsumerRecord
from bms_core.events.contracts import subscribable_event_types
from bms_open.domains.open.services.webhook_matcher import WebhookSubscriptionMatcher
from bms_open.domains.open.services.webhook_push import (
    SessionOpener,
    WebhookEventDedup,
    WebhookPushService,
    make_config_loader,
    resolve_optional_metrics,
    resolve_secret_cipher,
    resolve_webhook_sender,
    tenant_scope,
)

__all__ = [
    "WEBHOOK_PUSH_GROUP",
    "WebhookPushConsumer",
    "event_consumer_records",
]

WEBHOOK_PUSH_GROUP = "webhook-push"
"""消费组名（装载时补前缀，缺省为 `bms-webhook-push`）。"""

_LOGGER = get_logger("bms")

type PushServiceFactory = Callable[[TenantContext, SessionOpener], WebhookPushService]
"""按租户与会话开合器构造推送服务（测试可注入替身）。"""

_registry_cache: EngineRegistry | None = None
"""懒建引擎注册表（消费处理器无请求态）。"""

_lookup_cache: TenantLookup | None = None
"""懒建租户源（按事件租户主键解析库键）。"""


def _registry() -> EngineRegistry:
    """取（懒建）引擎注册表。

    Returns:
        EngineRegistry: 引擎注册表。
    """
    global _registry_cache
    if _registry_cache is None:
        _registry_cache = EngineRegistry(EngineFactory(get_settings()))
    return _registry_cache


def _lookup() -> TenantLookup:
    """取（懒建）租户源。

    Returns:
        TenantLookup: 租户源。
    """
    global _lookup_cache
    if _lookup_cache is None:
        settings = get_settings()
        _lookup_cache = build_tenant_lookup(
            settings.tenant.source,
            settings=settings,
            registry=_registry(),
            cache=None,
            session_factory=SessionFactory(),
        )
    return _lookup_cache


def _default_session_opener(tenant: TenantContext) -> AbstractAsyncContextManager[DbSession]:
    """按租户库键打开租户库会话。

    Args:
        tenant: 租户上下文。

    Returns:
        AbstractAsyncContextManager[DbSession]: 会话上下文。
    """

    @asynccontextmanager
    async def _open() -> AsyncGenerator[DbSession]:
        async with session_scope(_registry(), db_key=tenant.db_key, factory=SessionFactory()) as session:
            yield session

    return _open()


def _default_push_service(tenant: TenantContext, opener: SessionOpener) -> WebhookPushService:
    """按配置装配默认推送服务（插件在应用装配 / 作业 worker 已登记）。

    Args:
        tenant: 租户上下文。
        opener: 按租户开合会话。

    Returns:
        WebhookPushService: 推送服务实例。
    """
    settings = get_settings()
    return WebhookPushService(
        tenant=tenant,
        sender=resolve_webhook_sender(settings),
        secret_cipher=resolve_secret_cipher(settings),
        session_opener=opener,
        config_loader=make_config_loader(_registry()),
        dedup=WebhookEventDedup(),
        metrics=resolve_optional_metrics(settings),
    )


class WebhookPushConsumer(EventConsumer):
    """单事件处理器：解析租户 → 匹配订阅 → 建 / 复用推送记录 → 首次投递（失败排重试）。"""

    def __init__(
        self,
        event_type: str,
        *,
        tenant_lookup: TenantLookup | None = None,
        session_opener: SessionOpener | None = None,
        matcher: WebhookSubscriptionMatcher | None = None,
        service_factory: PushServiceFactory | None = None,
    ) -> None:
        """初始化（默认按配置懒建租户源 / 会话 / 推送服务；测试可注入替身）。

        Args:
            event_type: 订阅的事件类型（处理器属性回显）。
            tenant_lookup: 租户源（None 懒建）。
            session_opener: 按租户开合会话（None 懒建）。
            matcher: 订阅匹配器（None 默认实现）。
            service_factory: 推送服务工厂（None 默认按插件装配）。
        """
        self._event_type = event_type
        self._tenant_lookup = tenant_lookup
        self._session_opener = session_opener
        self._matcher = matcher
        self._service_factory = service_factory

    @property
    def event_type(self) -> str:
        """事件类型（订阅主题）。

        Returns:
            str: 事件类型。
        """
        return self._event_type

    async def consume(self, event: EventEnvelope) -> None:
        """消费一条事件：解析租户并执行订阅推送（对外投递失败不外抛）。

        Args:
            event: 事件信封。

        Raises:
            EventConsumeError: 缺少租户位 / 租户不可解析 / 推送处理基础设施异常。
        """
        if not event.tenant_id:
            raise EventConsumeError("网络回调推送事件缺少租户位")
        lookup = self._tenant_lookup or _lookup()
        try:
            tenant = await lookup.by_id(event.tenant_id)
        except Exception as exc:
            raise EventConsumeError(f"网络回调推送事件租户不可解析：{event.tenant_id}") from exc
        opener = self._session_opener or _default_session_opener
        factory = self._service_factory or _default_push_service
        async with tenant_scope(tenant):
            service = factory(tenant, opener)
            try:
                await service.handle_event(event, matcher=self._matcher or WebhookSubscriptionMatcher())
            except EventConsumeError:
                raise
            except Exception as exc:
                raise EventConsumeError(f"网络回调推送处理失败：{event.event_type}") from exc
        _LOGGER.debug("webhook_push_consumed", event_type=self._event_type)


def _factory_for(event_type: str) -> Callable[[], WebhookPushConsumer]:
    """构造指定事件类型的处理器零参工厂（每次启动构造独立实例）。

    Args:
        event_type: 订阅事件类型。

    Returns:
        Callable[[], WebhookPushConsumer]: 处理器工厂。
    """

    def _factory() -> WebhookPushConsumer:
        return WebhookPushConsumer(event_type)

    return _factory


def event_consumer_records() -> ConcurrentStableList[EventConsumerRecord]:
    """网络回调推送消费组声明（按可订阅事件清单动态派生逐条订阅）。

    Returns:
        ConcurrentStableList[EventConsumerRecord]: 消费组声明（事件按可订阅清单顺序）。
    """
    records: ConcurrentStableList[EventConsumerRecord] = ConcurrentStableList()
    for event_type in subscribable_event_types():
        records.add(
            EventConsumerRecord(
                consumer=WEBHOOK_PUSH_GROUP,
                event_type=event_type,
                handler_factory=_factory_for(event_type),
                ordered=False,
                description=f"网络回调推送：{event_type} → 订阅精确匹配、签名投递与退避重试（04_02）",
            )
        )
    return records
