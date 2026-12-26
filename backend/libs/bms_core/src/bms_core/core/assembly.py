"""core 层应用插件装配：能力装配清单、平台实现登记与 lifespan 装配。

- `PluginWiring` / `PLUGIN_WIRINGS`：能力清单（plugin_key → 端口类 / 配置分区 / `app.state` 属性）。
- `register_platform_plugins`：平台内建实现登记（显式工厂，延迟导入 / 依赖注入落点；按注册表身份幂等）。
- `assemble_base_plugins`：装配**基础能力**（`BASE_PLUGIN_KEYS`）——须先于开库引导 / 接库校验，
  否则引导期消费方（如数据库引擎注册表的跨实例创建锁）取共享 Redis 客户端会 fail-closed 拒启。
- `assemble_plugins`：读取各能力 provider → 解析实例化缓存（存在性 / 契约版本校验）→ `setup()` →
  登记 `ResourceManager` → 落 `app.state` → 启动日志（不含 options）；失败 `PluginError` 拒启。
  经 `only` 限定能力键可分批装配（已装配接线跳过，可重复调用，结果在 `app.state` 累计）。
"""

from collections.abc import Awaitable, Iterable
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import cast

from fastapi import FastAPI

from bms_core.archive.base import BaseArchivePolicy, BaseArchiveQueryRouter
from bms_core.audit.base import AuditCapturer
from bms_core.audit.db_capturer import DbAuditCapturer
from bms_core.audit.hashchain import BaseHashChain
from bms_core.backup.base import BACKUP_EXECUTOR_KEY, BaseBackupExecutor
from bms_core.boundary.base import BaseDataOwnershipGuard
from bms_core.boundary.directory import known_prefixes, known_services, known_tables
from bms_core.boundary.exceptions import load_exceptions, validate_exceptions
from bms_core.boundary.table import TableOwnershipGuard
from bms_core.cache.base import CacheRegion
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.cache.redis import RedisCacheRegion
from bms_core.captcha.base import BaseCaptcha
from bms_core.captcha.default import (
    CaptchaImageOptions,
    CaptchaSliderOptions,
    CaptchaSmsOptions,
    DefaultCaptcha,
)
from bms_core.chat.base import BaseChatActionGate, BaseChatSessionStore, BaseChatStream
from bms_core.circuit.base import BaseCircuitBreaker
from bms_core.circuit.in_process import (
    IN_PROCESS_CIRCUIT_PLUGIN_NAME,
    InProcessCircuitBreakerFactory,
)
from bms_core.codecheck.base import BaseCodeValidator
from bms_core.config.base import BaseConfigSource, ConfigCacheRegion
from bms_core.config.cache import MemoryConfigCacheRegion, RedisConfigCacheRegion
from bms_core.config.http import HttpConfigSource
from bms_core.config.sql import SqlConfigSource
from bms_core.consistency.base import BaseConsistencyBarrier
from bms_core.consistency.redis import RedisConsistencyBarrier
from bms_core.core.capability import BaseAsyncResource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError, PluginError
from bms_core.core.factory import BasePluginFactory
from bms_core.core.logging import get_logger
from bms_core.core.plugin import (
    NULL_PLUGIN_NAME,
    BasePluggable,
    default_plugin_registry,
    register_plugin,
    resolve_plugin,
)
from bms_core.core.resources import ResourceManager
from bms_core.core.roots import BaseValueObject
from bms_core.dashboard.base import BaseDashboardCardRegistry
from bms_core.db.migration import BACKEND_ROOT
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import SessionFactory
from bms_core.db.tenant import TenantDirectory
from bms_core.dict.base import BaseDataSource, BaseDictTranslator, DictCacheRegion
from bms_core.dict.cache import MemoryDictCacheRegion, RedisDictCacheRegion
from bms_core.dict.http import HttpDataSource, HttpDictTranslator
from bms_core.dict.outlet import RoutedDataSource, RoutedDictTranslator, build_data_source_outlet
from bms_core.dict.providers import BuiltinDictQueryProvider
from bms_core.edge.base import BaseEdgeTrust
from bms_core.edge.headers import GATEWAY_IDENTITY_VALUE
from bms_core.edge.marker import MarkerEdgeTrust
from bms_core.edge.service_jwt import ServiceJwtEdgeTrustFactory
from bms_core.events.base import BaseEventConsumerGroup, EventPublisher
from bms_core.events.msg_consumer import MsgEventConsumerGroup, PlatformOnlyTenantDirectory
from bms_core.events.platform_events import register_platform_event_contracts
from bms_core.fallback.base import BaseFallbackPolicy
from bms_core.fallback.matrix import MATRIX_FALLBACK_PLUGIN_NAME, MatrixFallbackFactory
from bms_core.fieldtype.base import BaseFieldTypeRegistry
from bms_core.fieldtype.local import LocalFieldTypeRegistry
from bms_core.globalsearch.base import BaseAuditSearch, BaseFileContentSearch, BaseGlobalSearch
from bms_core.health.base import BaseHealthCheckRegistry
from bms_core.health.checks import CatalogHealthCheck, DatabaseHealthCheck, MinioHealthCheck, RedisHealthCheck
from bms_core.health.registry import HealthCheckRegistry
from bms_core.help.content import BaseHelpContentResolver
from bms_core.i18n.base import BaseTranslator
from bms_core.i18n.cache import I18nCacheRegion, MemoryI18nCacheRegion, RedisI18nCacheRegion
from bms_core.i18n.db import DbTranslator
from bms_core.i18n.registry import BaseLocaleRegistry
from bms_core.i18n.registry_sql import SqlLocaleRegistry
from bms_core.icon.base import BaseIconRegistry
from bms_core.idempotency.base import IdempotencyStore
from bms_core.idempotency.redis import RedisIdempotencyStore
from bms_core.idp.base import BaseIdentityProvider
from bms_core.idp.cas import CasIdentityProviderFactory
from bms_core.idp.dingtalk import DingtalkIdentityProviderFactory
from bms_core.idp.oidc import OidcIdentityProviderFactory
from bms_core.idp.state.base import BaseIdpStateStore
from bms_core.idp.state.memory import MemoryIdpStateStore
from bms_core.idp.state.redis import RedisIdpStateStore
from bms_core.idp.wecom import WecomIdentityProviderFactory
from bms_core.listing.base import BaseQuerySchemeStore
from bms_core.listing.store import SqlQuerySchemeStore
from bms_core.llm.base import BaseLlmProvider
from bms_core.lock.base import BaseDistributedLock
from bms_core.lock.memory import MemoryDistributedLock
from bms_core.lock.redis import RedisDistributedLock
from bms_core.masking.base import BaseMasker
from bms_core.masking.default import DefaultMasker, MaskerOptions
from bms_core.masking.null import NullMasker
from bms_core.metrics.base import BaseMetrics
from bms_core.metrics.prometheus import PrometheusMetrics
from bms_core.msgclient.adapter.event_publisher import MsgEventPublisher
from bms_core.msgclient.adapter.instances import (
    MSG_ENDPOINT_KEY,
    ServiceCatalogInstanceProvider,
    msg_instance_addresses,
)
from bms_core.msgclient.adapter.policy import PolicyCircuitBreaker
from bms_core.msgclient.adapter.service_client import MsgServiceClient
from bms_core.msgclient.constants import MSG_PROVIDER_NAME
from bms_core.msgclient.instances import (
    InstancePolicy,
    InstanceStrategy,
    InstanceUnavailable,
    selector_for,
)
from bms_core.msgclient.rpc import RpcClient
from bms_core.notification.base import BaseNotificationCenter
from bms_core.notification.preference import BaseNotificationPreferenceStore
from bms_core.notification.preference_http import HttpNotificationPreferenceStore
from bms_core.notify.base import BaseNotifier
from bms_core.notify.http import HttpNotifier
from bms_core.oauth.base import BaseOAuthServer, BaseScopeChecker
from bms_core.oauth.jwt import JwtServiceTokenIssuerFactory
from bms_core.oauth.oidc_jwt import JwtOidcProviderFactory
from bms_core.oauth.oidc_provider import BaseOidcProvider
from bms_core.oauth.open_jwt import JwtOAuthServerFactory
from bms_core.oauth.scope_checker import OAuthScopeChecker
from bms_core.oauth.token import BaseServiceTokenIssuer
from bms_core.oauth.user_jwt import JwtUserTokenIssuerFactory
from bms_core.oauth.user_token import BaseUserTokenIssuer
from bms_core.oauth.verify import BaseTokenVerifier, UnifiedTokenVerifierFactory
from bms_core.optionset.base import BaseOptionSetRegistry
from bms_core.optionset.local import LocalOptionSetRegistry
from bms_core.outbound.http import BaseHttpClient
from bms_core.outbound.httpx_client import HttpxHttpClientFactory, HttpxWebhookSenderFactory
from bms_core.outbound.webhook import BaseWebhookSender
from bms_core.outbox.base import BaseOutboxDispatcher, BaseOutboxStore
from bms_core.outbox.dispatcher import MsgOutboxDispatcher, PollOutboxDispatcher
from bms_core.outbox.store import SqlOutboxStore
from bms_core.password.base import BasePasswordPolicy
from bms_core.password.default import DefaultPasswordPolicy
from bms_core.permission.base import BasePermissionChecker
from bms_core.permission.rbac import register_rbac_permission
from bms_core.preference.base import BasePreferenceStore
from bms_core.preference.sql import SqlPreferenceStore
from bms_core.print.base import BasePrintExporter, BasePrintTemplateProvider
from bms_core.query.base import BaseQueryProviderRegistry
from bms_core.query.local import LocalQueryProviderRegistry
from bms_core.ratelimit.base import BaseRateLimiter
from bms_core.ratelimit.memory import MemoryRateLimiter
from bms_core.ratelimit.redis import RedisRateLimiter
from bms_core.redis.base import REDIS_CLIENT_PLUGIN_KEY, BaseRedisClient
from bms_core.redis.redis import RedisRedisClient
from bms_core.replay.base import BaseReplayGuard
from bms_core.resource_scope.acl import BaseResourceAcl
from bms_core.resource_scope.resolver import BaseScopeResolver, SourceScopeResolverFactory
from bms_core.scope.base import DataScope
from bms_core.scope.rbac import register_rbac_data_scope
from bms_core.search.base import BaseSearchIndex
from bms_core.security.aesgcm import AesGcmSecretCipherFactory
from bms_core.security.base import BasePasswordHasher, BaseSecretCipher, BaseSessionSecurity, BaseTokenCodec
from bms_core.security.jwt import JwtTokenCodecFactory
from bms_core.security.pbkdf2 import Pbkdf2PasswordHasherFactory
from bms_core.security.session import DefaultSessionSecurityFactory
from bms_core.servicecall.base import (
    DEFAULT_BASE_URL_TEMPLATE,
    SERVICE_CLIENT_OPTION_ATTACH_TOKEN,
    SERVICE_CLIENT_OPTION_BASE_URL,
    BaseServiceClient,
)
from bms_core.servicecall.http import HttpServiceClient
from bms_core.session.base import BaseSessionStore
from bms_core.session.memory import MemorySessionStore
from bms_core.session.redis import RedisSessionStore
from bms_core.sharding.base import ShardingRouter
from bms_core.storage.base import BaseMultipartUpload, BaseObjectStorage
from bms_core.tasks.base import BaseTask
from bms_core.tenant.base import BaseTenantSelfService
from bms_core.tenant.guard import BaseTenantGuard, SourceTenantGuardFactory
from bms_core.tenant.lifecycle import BaseTenantResourceHandler
from bms_core.tenant_module.base import BaseTenantModuleGate
from bms_core.tenant_module.remote import RemoteTenantModuleGate, build_remote_gate
from bms_core.tracing.base import BaseTracer
from bms_core.transaction.base import (
    TRANSACTION_MANAGER_KEY,
    TRANSACTION_PARTICIPANT_KEY,
    TRANSACTION_RECOVERY_KEY,
    BaseTransactionManager,
    BaseTransactionParticipant,
    BaseTransactionRecovery,
)
from bms_core.transaction.xa import XA_PLUGIN_NAME, XaTransactionManagerFactory, XaTransactionParticipantFactory
from bms_core.transfer.exporter import BaseExporter
from bms_core.transfer.importer import BaseImporter
from bms_core.workerid.base import WORKER_ID_PLUGIN_KEY, BaseWorkerIdRegistry
from bms_core.workerid.null import NullWorkerIdRegistry
from bms_core.workerid.redis import RedisWorkerIdRegistry
from bms_core.workflow.base import BaseWorkflowEngine
from bms_core.ws.base import BaseRealtimePublisher

__all__ = [
    "BASE_PLUGIN_KEYS",
    "PLUGIN_WIRINGS",
    "PluginWiring",
    "assemble_base_plugins",
    "assemble_plugins",
    "register_platform_plugins",
]

_LOGGER = get_logger("bms")

AUDIT_CAPTURER_DEFAULT = DbAuditCapturer.plugin_name
"""字段级审计捕获缺省实现名（导入 `db_capturer` 即完成插件登记；本常量同时作为引用锚点）。"""

_NULL_MODULES: ConcurrentStableList[str] = ConcurrentStableList(
    (
        "bms_core.archive.null",
        "bms_core.audit.null",
        "bms_core.boundary.null",
        "bms_core.cache.null",
        "bms_core.captcha.null",
        "bms_core.chat.null",
        "bms_core.circuit.null",
        "bms_core.codecheck.null",
        "bms_core.config.null",
        "bms_core.consistency.null",
        "bms_core.dashboard.null",
        "bms_core.db.null",
        "bms_core.dict.null",
        "bms_core.edge.null",
        "bms_core.error_mapper.null",
        "bms_core.events.null",
        "bms_core.fallback.null",
        "bms_core.fieldtype.null",
        "bms_core.globalsearch.null",
        "bms_core.health.null",
        "bms_core.help.null",
        "bms_core.i18n.null",
        "bms_core.icon.null",
        "bms_core.idempotency.null",
        "bms_core.idp.null",
        "bms_core.idp.state.null",
        "bms_core.listing.null",
        "bms_core.llm.null",
        "bms_core.lock.null",
        "bms_core.masking.null",
        "bms_core.metrics.null",
        "bms_core.notification.null",
        "bms_core.notification.preference_null",
        "bms_core.notify.null",
        "bms_core.oauth.null",
        "bms_core.optionset.null",
        "bms_core.outbound.null",
        "bms_core.outbox.null",
        "bms_core.password.null",
        "bms_core.permission.null",
        "bms_core.preference.null",
        "bms_core.print.null",
        "bms_core.query.null",
        "bms_core.ratelimit.null",
        "bms_core.redis.null",
        "bms_core.replay.null",
        "bms_core.resource_scope.null",
        "bms_core.scope.null",
        "bms_core.search.null",
        "bms_core.security.null",
        "bms_core.servicecall.null",
        "bms_core.session.null",
        "bms_core.sharding.null",
        "bms_core.storage.null",
        "bms_core.tasks.null",
        "bms_core.tenant.null",
        "bms_core.tenant_module.null",
        "bms_core.tracing.null",
        "bms_core.transaction.null",
        "bms_core.transfer.null",
        "bms_core.workflow.null",
        "bms_core.workerid.null",
        "bms_core.ws.null",
    )
)
"""平台缺省实现模块（同域 `null.py`）：导入即经继承自动登记（轻量、无重依赖）。"""


@dataclass(frozen=True)
class PluginWiring(BaseValueObject):
    """单个能力的装配接线。"""

    plugin_key: str
    """能力域键（注册表键）。"""

    port: type[BasePluggable]
    """能力端口类（契约版本基准）。"""

    settings_section: str
    """配置分区名（`Settings` 字段 / `config.toml` 分区）。"""

    state_attr: str | None
    """`app.state` 属性名；`None` 表示仅预热（无应用状态落点）。"""

    provider_field: str = "provider"
    """实现选择字段名（缺省 `provider`；同分区内按能力分字段时显式指定，如
    `[transaction_manager].transaction_recovery`——管理器 / 参与方 / 恢复器同区，恢复器实现名
    走独立字段，否则 `provider=xa` 会把只注册了 `null` 的恢复器一起解析成 `xa` 而拒启）。"""


PLUGIN_WIRINGS: ConcurrentStableList[PluginWiring] = ConcurrentStableList(
    (
        PluginWiring("permission", BasePermissionChecker, "permission", "permission_checker"),
        PluginWiring("preference", BasePreferenceStore, "preference", "preference_store"),
        PluginWiring("masking", BaseMasker, "masking", "masker"),
        PluginWiring("redis_client", BaseRedisClient, "redis", "redis_client"),  # 基础能力：先于各 Redis 消费域装配
        # 基础能力（03_06）：WorkerId 租约取号须在开库引导 / 建表之前生效，且依赖上面的共享 Redis 客户端
        PluginWiring("worker_id_registry", BaseWorkerIdRegistry, "worker_id", "worker_id_registry"),
        PluginWiring("distributed_lock", BaseDistributedLock, "distributed_lock", "distributed_lock"),
        PluginWiring("edge", BaseEdgeTrust, "edge", "edge"),
        PluginWiring("data_ownership_guard", BaseDataOwnershipGuard, "data_ownership", "data_ownership_guard"),
        PluginWiring("captcha", BaseCaptcha, "captcha", "captcha"),
        PluginWiring("chat_stream", BaseChatStream, "chat_stream", "chat_stream"),
        PluginWiring("chat_session_store", BaseChatSessionStore, "chat_session_store", "chat_session_store"),
        PluginWiring("chat_action_gate", BaseChatActionGate, "chat_action_gate", "chat_action_gate"),
        PluginWiring("password_policy", BasePasswordPolicy, "password_policy", "password_policy"),
        PluginWiring("fallback", BaseFallbackPolicy, "fallback", "fallback_policy"),
        PluginWiring("circuit_breaker", BaseCircuitBreaker, "circuit_breaker", "circuit_breaker"),
        PluginWiring("rate_limiter", BaseRateLimiter, "rate_limiter", "rate_limiter"),
        PluginWiring("idempotency", IdempotencyStore, "idempotency", "idempotency_store"),
        PluginWiring("replay_guard", BaseReplayGuard, "replay_guard", "replay_guard"),
        PluginWiring("consistency_barrier", BaseConsistencyBarrier, "consistency_barrier", "consistency_barrier"),
        PluginWiring("metrics", BaseMetrics, "metrics", "metrics"),
        PluginWiring("tracer", BaseTracer, "tracer", "tracer"),
        PluginWiring(
            "health_check_registry", BaseHealthCheckRegistry, "health_check_registry", "health_check_registry"
        ),
        PluginWiring("oauth_server", BaseOAuthServer, "oauth_server", "oauth_server"),
        PluginWiring("oidc_provider", BaseOidcProvider, "oidc_provider", "oidc_provider"),
        PluginWiring("scope_checker", BaseScopeChecker, "scope_checker", "scope_checker"),
        PluginWiring("service_token", BaseServiceTokenIssuer, "service_token", "service_token"),
        PluginWiring("user_token", BaseUserTokenIssuer, "user_token", "user_token"),
        PluginWiring("token_verifier", BaseTokenVerifier, "token_verifier", "token_verifier"),
        PluginWiring("password_hasher", BasePasswordHasher, "password_hasher", "password_hasher"),
        PluginWiring("token_codec", BaseTokenCodec, "token_codec", "token_codec"),
        PluginWiring("session_security", BaseSessionSecurity, "session_security", "session_security"),
        PluginWiring("secret_cipher", BaseSecretCipher, "secret_cipher", "secret_cipher"),
        PluginWiring("dict_cache_region", DictCacheRegion, "dict_cache_region", "dict_cache_region"),
        PluginWiring("i18n_cache_region", I18nCacheRegion, "i18n_cache_region", "i18n_cache_region"),
        PluginWiring("locale_registry", BaseLocaleRegistry, "locale_registry", "locale_registry"),
        PluginWiring("data_source", BaseDataSource, "data_source", "data_source"),
        PluginWiring("dict_translator", BaseDictTranslator, "dict_translator", "dict_translator"),
        PluginWiring("object_storage", BaseObjectStorage, "storage", "object_storage"),
        PluginWiring("backup_executor", BaseBackupExecutor, "backup_executor", "backup_executor"),
        PluginWiring("multipart_upload", BaseMultipartUpload, "multipart_upload", "multipart_upload"),
        PluginWiring("llm_provider", BaseLlmProvider, "llm_provider", "llm_provider"),
        PluginWiring("search_index", BaseSearchIndex, "search_index", "search_index"),
        PluginWiring("global_search", BaseGlobalSearch, "global_search", "global_search"),
        PluginWiring("help_content", BaseHelpContentResolver, "help_content", "help_content_resolver"),
        PluginWiring("audit_search", BaseAuditSearch, "audit_search", "audit_search"),
        PluginWiring("file_content_search", BaseFileContentSearch, "file_content_search", "file_content_search"),
        PluginWiring("notifier", BaseNotifier, "notifier", "notifier"),
        PluginWiring("notification_center", BaseNotificationCenter, "notification_center", "notification_center"),
        PluginWiring(
            "notification_preference",
            BaseNotificationPreferenceStore,
            "notification_preference",
            "notification_preference",
        ),
        PluginWiring("realtime_publisher", BaseRealtimePublisher, "realtime_publisher", "realtime_publisher"),
        PluginWiring("http_client", BaseHttpClient, "http_client", "http_client"),
        PluginWiring("webhook_sender", BaseWebhookSender, "webhook_sender", "webhook_sender"),
        PluginWiring("outbox_store", BaseOutboxStore, "outbox_store", "outbox_store"),
        PluginWiring("outbox_dispatcher", BaseOutboxDispatcher, "outbox", "outbox_dispatcher"),
        PluginWiring("service_client", BaseServiceClient, "service_client", "service_client"),
        PluginWiring("workflow_engine", BaseWorkflowEngine, "workflow_engine", "workflow_engine"),
        PluginWiring("identity_provider", BaseIdentityProvider, "identity_provider", "identity_provider"),
        PluginWiring("idp_state_store", BaseIdpStateStore, "idp_state_store", "idp_state_store"),
        PluginWiring("session_store", BaseSessionStore, "session_store", "session_store"),
        PluginWiring(
            "query_provider_registry", BaseQueryProviderRegistry, "query_provider_registry", "query_provider_registry"
        ),
        PluginWiring("query_scheme_store", BaseQuerySchemeStore, "query_scheme_store", "query_scheme_store"),
        PluginWiring("importer", BaseImporter, "importer", "importer"),
        PluginWiring("exporter", BaseExporter, "exporter", "exporter"),
        PluginWiring("hash_chain", BaseHashChain, "hash_chain", "hash_chain"),
        PluginWiring("archive_policy", BaseArchivePolicy, "archive_policy", "archive_policy"),
        PluginWiring("archive_query_router", BaseArchiveQueryRouter, "archive_query_router", "archive_query_router"),
        PluginWiring("field_type_registry", BaseFieldTypeRegistry, "field_type_registry", "field_type_registry"),
        PluginWiring("option_set_registry", BaseOptionSetRegistry, "option_set_registry", "option_set_registry"),
        PluginWiring("translator", BaseTranslator, "translator", "translator"),
        PluginWiring(
            "dashboard_card_registry", BaseDashboardCardRegistry, "dashboard_card_registry", "dashboard_card_registry"
        ),
        PluginWiring("data_scope", DataScope, "data_scope", None),
        PluginWiring("sharding", ShardingRouter, "sharding", "sharding_router"),
        PluginWiring("cache", CacheRegion, "cache", "cache"),
        PluginWiring("audit", AuditCapturer, "audit", "audit"),
        PluginWiring("task", BaseTask, "task", "task"),
        PluginWiring("tenant_self_service", BaseTenantSelfService, "tenant_self_service", "tenant_self_service"),
        PluginWiring("tenant_module", BaseTenantModuleGate, "tenant_module", "tenant_module_gate"),
        PluginWiring("tenant_guard", BaseTenantGuard, "tenant_guard", "tenant_guard"),
        PluginWiring("scope_resolver", BaseScopeResolver, "scope_resolver", "scope_resolver"),
        PluginWiring("resource_acl", BaseResourceAcl, "resource_acl", "resource_acl"),
        PluginWiring("tenant_resources", BaseTenantResourceHandler, "tenant_resources", "tenant_resources"),
        PluginWiring("print_template", BasePrintTemplateProvider, "print_template", "print_template"),
        PluginWiring("print_exporter", BasePrintExporter, "print_exporter", "print_exporter"),
        PluginWiring("icon_registry", BaseIconRegistry, "icon_registry", "icon_registry"),
        PluginWiring("code_validator", BaseCodeValidator, "code_validator", "code_validator"),
        PluginWiring("config_cache_region", ConfigCacheRegion, "config_cache_region", "config_cache_region"),
        PluginWiring("config_source", BaseConfigSource, "config_source", "config_source"),
        PluginWiring("event", EventPublisher, "event", "event_publisher"),
        PluginWiring("event_consumer", BaseEventConsumerGroup, "event_consumer", "event_consumer_group"),
        # 强一致专项（05_07）：管理器 / 参与方 / 恢复器共用 `[transaction_manager]` 分区（缺省 `null` ⇒ 不启用）
        PluginWiring(TRANSACTION_MANAGER_KEY, BaseTransactionManager, "transaction_manager", "transaction_manager"),
        PluginWiring(
            TRANSACTION_PARTICIPANT_KEY, BaseTransactionParticipant, "transaction_manager", "transaction_participant"
        ),
        PluginWiring(
            TRANSACTION_RECOVERY_KEY,
            BaseTransactionRecovery,
            "transaction_manager",
            "transaction_recovery",
            "transaction_recovery",
        ),
    )
)


def register_platform_plugins(settings: Settings, app: FastAPI, resources: ResourceManager) -> None:
    """登记平台内建实现（显式工厂：延迟导入 / 依赖注入）；同一注册表仅登记一次。

    Args:
        settings: 应用配置（工厂登记可读取能力选择）。
        app: 应用实例（依赖注入型工厂读取运行期对象，如引擎注册表）。
        resources: 应用资源登记表（工厂内需要随生命周期释放的检查项）。
    """
    registry = default_plugin_registry()
    # 幂等键取「注册表是否已构建 **且** 归属本应用」而非注册表实例：`reset()` 会把注册表解冻回
    # 未构建态，此时必须用**当前应用**的配置重新登记工厂——否则工厂沿用上一次装配捕获的配置快照
    # （例：platform / identity 在 `prepare_settings` 把 `[permission].provider` 改为 rbac，后续
    # 未登记取数实现的服务套件会解析到该 rbac 工厂并拒启）。
    # 同一进程装多个应用（全系统装配 / 用例自建应用壳）时，工厂闭包持有 `self._app`：复用第一家
    # 应用的工厂会让别家请求读别家的 `app.state`（translator / config_source 报 `engine_registry`
    # 缺失）。故归属不同即重建快照，让工厂绑定当前应用。
    if registry.is_built:
        if registry.owned_by(app):
            return
        registry.reset()
    for module in _NULL_MODULES:
        import_module(module)
    # 链路真实实现（`otel`，零参可实例化）：导入即经继承自动登记
    import_module("bms_core.tracing.otel")
    # 分片真实实现（按月路由，零参可实例化）：导入即经继承自动登记
    import_module("bms_core.sharding.monthly")
    register_platform_event_contracts()
    # 真实 RBAC 权限校验与数据范围（04_01 下沉基座）：实现随基座分发，服务侧只需登记数据来源
    register_rbac_permission(settings)
    register_rbac_data_scope(settings)
    register_plugin("masking", NULL_PLUGIN_NAME, PlaceholderMaskerFactory(settings))
    register_plugin("masking", "default", DefaultMaskerFactory(settings))
    register_plugin("importer", "openpyxl", OpenpyxlImporterFactory())
    register_plugin("exporter", "openpyxl", OpenpyxlExporterFactory())
    register_plugin("print_template", "builtin", BuiltinPrintTemplateProviderFactory())
    register_plugin("print_exporter", "reportlab", StoragePrintExporterFactory(settings))
    register_plugin("health_check_registry", "local", HealthCheckRegistryFactory(settings, app, resources))
    register_plugin("object_storage", "local", LocalObjectStorageFactory(settings))
    register_plugin("object_storage", "minio", MinioObjectStorageFactory(settings))
    register_plugin("backup_executor", "local", LocalBackupExecutorFactory(settings))
    register_plugin("backup_executor", "mysql", MysqlBackupExecutorFactory(settings))
    register_plugin("backup_executor", "postgres", PostgresBackupExecutorFactory(settings))
    register_plugin("backup_executor", "dm8", Dm8BackupExecutorFactory(settings))
    register_plugin("multipart_upload", "local", LocalMultipartUploadFactory(settings))
    register_plugin("multipart_upload", "minio", MinioMultipartUploadFactory(settings))
    register_plugin("redis_client", "redis", RedisRedisClientFactory(settings))
    register_plugin("worker_id_registry", "redis", WorkerIdRegistryFactory(settings))
    register_plugin("worker_id_registry", NULL_PLUGIN_NAME, WorkerIdNullFactory(settings))
    register_plugin("cache", "memory", MemoryCacheRegionFactory())
    register_plugin("cache", "redis", RedisCacheRegionFactory(settings))
    register_plugin("rate_limiter", "memory", MemoryRateLimiterFactory())
    register_plugin("rate_limiter", "redis", RedisRateLimiterFactory(settings))
    register_plugin("circuit_breaker", IN_PROCESS_CIRCUIT_PLUGIN_NAME, InProcessCircuitBreakerFactory(settings))
    register_plugin("fallback", MATRIX_FALLBACK_PLUGIN_NAME, MatrixFallbackFactory(settings))
    register_plugin("distributed_lock", "memory", MemoryDistributedLockFactory())
    register_plugin("distributed_lock", "redis", RedisDistributedLockFactory(settings))
    register_plugin("session_store", "memory", MemorySessionStoreFactory())
    register_plugin("session_store", "redis", RedisSessionStoreFactory(settings))
    register_plugin("dict_cache_region", "memory", MemoryDictCacheRegionFactory())
    register_plugin("dict_cache_region", "redis", RedisDictCacheRegionFactory(settings))
    register_plugin("data_source", "routed", RoutedDataSourceFactory(app))
    register_plugin("dict_translator", "routed", RoutedDictTranslatorFactory(app))
    # 跨服务读出口（06_02）：非 platform 服务经公开契约读平台服务字典接口（权威侧仍为 platform）
    register_plugin("data_source", "http", HttpDataSourceFactory(app))
    register_plugin("dict_translator", "http", HttpDictTranslatorFactory(app))
    register_plugin("config_cache_region", "memory", MemoryConfigCacheRegionFactory(settings))
    register_plugin("config_cache_region", "redis", RedisConfigCacheRegionFactory(settings))
    register_plugin("i18n_cache_region", "memory", MemoryI18nCacheRegionFactory(settings))
    register_plugin("i18n_cache_region", "redis", RedisI18nCacheRegionFactory(settings))
    register_plugin("locale_registry", "sql", SqlLocaleRegistryFactory(app))
    register_plugin("preference", "sql", SqlPreferenceStoreFactory(app))
    register_plugin("notification_preference", "http", HttpNotificationPreferenceStoreFactory(app))
    register_plugin("notifier", "http", HttpNotifierFactory(app))
    register_plugin("translator", "db", DbTranslatorFactory(app))
    register_plugin("config_source", "sql", SqlConfigSourceFactory(app))
    register_plugin("config_source", "http", HttpConfigSourceFactory(app))
    register_plugin("query_scheme_store", "sql", SqlQuerySchemeStoreFactory(app))
    register_plugin("field_type_registry", "local", LocalFieldTypeRegistryFactory())
    register_plugin("option_set_registry", "local", LocalOptionSetRegistryFactory(app))
    register_plugin("query_provider_registry", "local", LocalQueryProviderRegistryFactory(app))
    register_plugin("edge", "marker", MarkerEdgeTrustFactory(settings))
    register_plugin("edge", "service_jwt", ServiceJwtEdgeTrustFactory(settings))
    register_plugin("identity_provider", "oidc", OidcIdentityProviderFactory(settings))
    register_plugin("identity_provider", "cas", CasIdentityProviderFactory(settings))
    register_plugin("identity_provider", "wecom", WecomIdentityProviderFactory(settings))
    register_plugin("identity_provider", "dingtalk", DingtalkIdentityProviderFactory(settings))
    register_plugin("idp_state_store", "memory", MemoryIdpStateStoreFactory())
    register_plugin("idp_state_store", "redis", RedisIdpStateStoreFactory(settings))
    register_plugin("service_token", "jwt", JwtServiceTokenIssuerFactory(settings))
    register_plugin("oauth_server", "jwt", JwtOAuthServerFactory(settings))
    register_plugin("scope_checker", "scope", OAuthScopeChecker)
    register_plugin("user_token", "jwt", JwtUserTokenIssuerFactory(settings))
    register_plugin("oidc_provider", "jwt", JwtOidcProviderFactory(settings))
    register_plugin("password_hasher", "pbkdf2", Pbkdf2PasswordHasherFactory(settings))
    register_plugin("token_codec", "jwt", JwtTokenCodecFactory(settings))
    register_plugin("session_security", "default", DefaultSessionSecurityFactory(settings))
    register_plugin("secret_cipher", "aesgcm", AesGcmSecretCipherFactory(settings))
    register_plugin("captcha", "default", DefaultCaptchaFactory(settings))
    register_plugin("password_policy", "default", DefaultPasswordPolicyFactory(settings))
    register_plugin("token_verifier", "unified", UnifiedTokenVerifierFactory(settings))
    register_plugin("data_ownership_guard", "table", TableOwnershipGuardFactory(settings))
    register_plugin("service_client", "http", HttpServiceClientFactory(settings))
    register_plugin("service_client", MSG_PROVIDER_NAME, MsgServiceClientFactory(settings))
    register_plugin("tenant_module", "remote", RemoteTenantModuleGateFactory(settings, app))
    register_plugin("tenant_guard", "source", SourceTenantGuardFactory(app))
    register_plugin("scope_resolver", "source", SourceScopeResolverFactory(app))
    register_plugin("event", MSG_PROVIDER_NAME, MsgEventPublisherFactory(settings))
    register_plugin("event_consumer", MSG_PROVIDER_NAME, MsgEventConsumerGroupFactory(settings, app))
    register_plugin("http_client", "httpx", HttpxHttpClientFactory(settings))
    register_plugin("webhook_sender", "httpx", HttpxWebhookSenderFactory(settings))
    register_plugin("outbox_store", "sql", SqlOutboxStoreFactory(settings))
    register_plugin("outbox_dispatcher", "poll", PollOutboxDispatcherFactory(settings, app))
    register_plugin("outbox_dispatcher", MSG_PROVIDER_NAME, MsgOutboxDispatcherFactory(settings, app))
    register_plugin("idempotency", "redis", RedisIdempotencyStoreFactory(settings))
    register_plugin("consistency_barrier", "redis", RedisConsistencyBarrierFactory(settings))
    # 强一致专项（05_07）：真实提供者 `xa`（管理器经 TM 契约 / 参与方走分支专用同步引擎）
    register_plugin(TRANSACTION_MANAGER_KEY, XA_PLUGIN_NAME, XaTransactionManagerFactory(settings, app))
    register_plugin(TRANSACTION_PARTICIPANT_KEY, XA_PLUGIN_NAME, XaTransactionParticipantFactory(settings, app))
    register_plugin("metrics", "prometheus", PrometheusMetricsFactory(settings))
    registry.bind_owner(app)


class RemoteTenantModuleGateFactory(BasePluginFactory[RemoteTenantModuleGate]):
    """租户模块门禁真实实现工厂（`remote`：tenant 服务内部契约 + 缓存）。

    依赖经 `resolve_plugin` 解析（服务间客户端 / 缓存域均为应用级单例），不直接读 `app.state.<能力属性>`——
    与跨服务取数工厂同口径，避免测试隔离下注册表复位后工厂捕获旧应用实例。
    """

    plugin_key: str = "tenant_module"
    plugin_name: str = "remote"

    def __init__(self, settings: Settings, app: FastAPI) -> None:
        """初始化。

        Args:
            settings: 应用配置（`[tenant_module]` 分区）。
            app: 应用实例（解析服务间客户端 / 缓存域）。
        """
        self._settings = settings
        self._app = app

    def create(self, options: None = None) -> RemoteTenantModuleGate:
        """构造远端门禁。

        Args:
            options: 未使用（零参口径）。

        Returns:
            RemoteTenantModuleGate: 门禁实例。
        """
        return build_remote_gate(self._settings, _resolve_service_client(self._app), _resolve_cache_region(self._app))


class RedisRedisClientFactory(BasePluginFactory[RedisRedisClient]):
    """Redis 统一客户端工厂（`redis`：连接参数全取 `[redis]`，不建连）。"""

    plugin_key: str = "redis_client"
    plugin_name: str = "redis"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（`[redis]` 分区）。
        """
        self._settings = settings

    def create(self, options: None = None) -> RedisRedisClient:
        """构造统一客户端（惰性建连；装配 `setup()` 时登记为进程共享实例）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            RedisRedisClient: 统一客户端实例。
        """
        section = self._settings.redis
        return RedisRedisClient(
            section.url,
            db=section.db,
            pool_size=section.pool_size,
            socket_timeout_ms=section.socket_timeout_ms,
            socket_connect_timeout_ms=section.socket_connect_timeout_ms,
            health_check_interval_s=section.health_check_interval_s,
            key_prefix=section.key_prefix,
        )


class WorkerIdRegistryFactory(BasePluginFactory[BaseWorkerIdRegistry]):
    """WorkerId 租约注册工厂（`redis`：取号 / 心跳 / 释放，参数全取 `[worker_id]` 与 `[app]`）。

    `[worker_id].enabled=false` 时产出旁路实现（不访问 Redis，直接用 `[app].worker_id`）——单测公共
    夹具据此关闭注册，无需改 `provider`，也不触达外部依赖。
    """

    plugin_key: str = "worker_id_registry"
    plugin_name: str = "redis"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（`[worker_id]` / `[app]` / `[redis]`）。
        """
        self._settings = settings

    def create(self, options: None = None) -> BaseWorkerIdRegistry:
        """构造注册实现（`setup()` 时取号；不建连）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            BaseWorkerIdRegistry: 注册实现（启用 → Redis 租约；关闭 → 旁路）。
        """
        if not self._settings.worker_id.enabled:
            return NullWorkerIdRegistry(self._settings)
        return RedisWorkerIdRegistry(self._settings)


class WorkerIdNullFactory(BasePluginFactory[NullWorkerIdRegistry]):
    """WorkerId 旁路实现工厂（`null`：应急旁路，直接用 `[app].worker_id`）。"""

    plugin_key: str = "worker_id_registry"
    plugin_name: str = NULL_PLUGIN_NAME

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（`[app].worker_id`）。
        """
        self._settings = settings

    def create(self, options: None = None) -> NullWorkerIdRegistry:
        """构造旁路实现。

        Args:
            options: 未使用（零参口径）。

        Returns:
            NullWorkerIdRegistry: 旁路实现实例。
        """
        return NullWorkerIdRegistry(self._settings)


class PrometheusMetricsFactory(BasePluginFactory[PrometheusMetrics]):
    """Prometheus 指标真实实现工厂（注入服务身份，指标统一按服务归因）。"""

    plugin_key: str = "metrics"
    plugin_name: str = "prometheus"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（取 `[app].service` 作 `service` 标签）。
        """
        self._settings = settings

    def create(self, options: None = None) -> PrometheusMetrics:
        """构造 Prometheus 指标实现。

        Args:
            options: 未使用（零参口径）。

        Returns:
            PrometheusMetrics: 指标实现实例。
        """
        return PrometheusMetrics(self._settings.app.service)


class OpenpyxlImporterFactory(BasePluginFactory[BaseImporter]):
    """openpyxl 真实导入器工厂（04_01；零参构造，无外部依赖）。"""

    plugin_key: str = "importer"
    # 由 `register_platform_plugins` 显式登记为 `importer:openpyxl`；置空避免自动登记把工厂类当实现。
    plugin_name: str = ""

    def create(self, options: None = None) -> BaseImporter:
        """构造 openpyxl 导入器。

        Args:
            options: 未使用（零参口径）。

        Returns:
            BaseImporter: openpyxl 导入器实例。
        """
        from bms_core.transfer.openpyxl import OpenpyxlImporter

        return OpenpyxlImporter()


class OpenpyxlExporterFactory(BasePluginFactory[BaseExporter]):
    """openpyxl 真实导出器工厂（04_02；零参构造，无外部依赖）。"""

    plugin_key: str = "exporter"
    # 由 `register_platform_plugins` 显式登记为 `exporter:openpyxl`；置空避免自动登记把工厂类当实现。
    plugin_name: str = ""

    def create(self, options: None = None) -> BaseExporter:
        """构造 openpyxl 导出器。

        Args:
            options: 未使用（零参口径）。

        Returns:
            BaseExporter: openpyxl 导出器实例。
        """
        from bms_core.transfer.openpyxl_exporter import OpenpyxlExporter

        return OpenpyxlExporter()


class BuiltinPrintTemplateProviderFactory(BasePluginFactory[BasePrintTemplateProvider]):
    """内置打印模板来源工厂（04_02；零参构造，模板来自进程内注册表）。"""

    plugin_key: str = "print_template"
    # 由 `register_platform_plugins` 显式登记为 `print_template:builtin`；置空避免自动登记。
    plugin_name: str = ""

    def create(self, options: None = None) -> BasePrintTemplateProvider:
        """构造内置模板来源。

        Args:
            options: 未使用（零参口径）。

        Returns:
            BasePrintTemplateProvider: 内置模板来源实例。
        """
        from bms_core.print.templates import BuiltinPrintTemplateProvider

        return BuiltinPrintTemplateProvider()


class StoragePrintExporterFactory(BasePluginFactory[BasePrintExporter]):
    """reportlab 真实打印导出工厂（04_02）：渲染器按 `[print]` 配置，产物落对象存储。"""

    plugin_key: str = "print_exporter"
    # 由 `register_platform_plugins` 显式登记为 `print_exporter:reportlab`；置空避免自动登记。
    plugin_name: str = ""

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（取渲染参数、对象存储与模板来源选择）。
        """
        self._settings = settings

    def create(self, options: None = None) -> BasePrintExporter:
        """构造真实打印导出（对象存储 + 模板来源 + reportlab 渲染器）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            BasePrintExporter: 真实打印导出实例。
        """
        from bms_core.print.exporter import StoragePrintExporter
        from bms_core.print.renderer import PdfRenderConfig, ReportPdfRenderer
        from bms_core.print.templates import BuiltinPrintTemplateProvider

        render_settings = self._settings.print_render
        storage = resolve_plugin(
            "object_storage",
            self._settings.storage.provider,
            expected_version=BaseObjectStorage.contract_version,
        )
        template_provider = self._settings.print_template.provider or "builtin"
        templates: BasePrintTemplateProvider = BuiltinPrintTemplateProvider()
        if template_provider != "builtin":
            templates = cast(
                "BasePrintTemplateProvider",
                resolve_plugin(
                    "print_template",
                    template_provider,
                    expected_version=BasePrintTemplateProvider.contract_version,
                ),
            )
        renderer = ReportPdfRenderer(
            PdfRenderConfig(
                font_path=render_settings.font_path,
                font_size=render_settings.font_size,
                margin_mm=render_settings.margin_mm,
                footer_enabled=render_settings.footer_enabled,
            )
        )
        return StoragePrintExporter(
            storage=cast("BaseObjectStorage", storage),
            templates=templates,
            renderer=renderer,
        )


class LocalObjectStorageFactory(BasePluginFactory[BaseObjectStorage]):
    """本地文件系统存储工厂（根目录取 `[storage].options.root`，缺省 `var/storage`）。"""

    plugin_key: str = "object_storage"
    plugin_name: str = "local"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> BaseObjectStorage:
        """构造本地存储实例（延迟导入实现模块）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            BaseObjectStorage: 本地文件系统实现。
        """
        from bms_core.storage.local import DEFAULT_ROOT, LocalObjectStorage

        root = self._settings.storage.options.get("root") or DEFAULT_ROOT
        return LocalObjectStorage(root=cast("str", root))


class MinioObjectStorageFactory(BasePluginFactory[BaseObjectStorage]):
    """MinIO 存储工厂（校验 SDK 依赖与端点 / 凭据齐备；不建连）。"""

    plugin_key: str = "object_storage"
    plugin_name: str = "minio"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> BaseObjectStorage:
        """构造 MinIO 存储实例（依赖 / 配置校验在实例化前完成）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            BaseObjectStorage: MinIO 实现。

        Raises:
            PluginError: 依赖缺失 / 配置不全。
        """
        try:
            import_module("minio")
        except ModuleNotFoundError as exc:
            raise PluginError("minio 实现依赖未安装：uv sync --extra storage-minio") from exc
        minio_settings = self._settings.minio
        if not (minio_settings.endpoint and minio_settings.access_key and minio_settings.secret_key):
            raise PluginError("minio 实现缺少端点 / 凭据配置（经 BMS_MINIO__* 环境变量注入）")
        from bms_core.storage.base import STORAGE_BUCKET
        from bms_core.storage.minio import MinioObjectStorage

        bucket = self._settings.storage.options.get("bucket") or STORAGE_BUCKET
        return MinioObjectStorage(
            endpoint=minio_settings.endpoint,
            access_key=minio_settings.access_key,
            secret_key=minio_settings.secret_key,
            bucket=cast("str", bucket),
            secure=minio_settings.secure,
        )


def _backup_executor_option_str(options: ConcurrentStableDict[str, object], key: str, default: str) -> str:
    """取 `[backup_executor].options` 非空字符串项（缺省 / 空白回落缺省值）。

    Args:
        options: 执行器选项映射。
        key: 选项键。
        default: 缺省值。

    Returns:
        str: 选项值或缺省值。
    """
    raw = options.get(key)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return default


def _backup_executor_option_int(options: ConcurrentStableDict[str, object], key: str, default: int) -> int:
    """取 `[backup_executor].options` 正整数项（非法 / 非正回落缺省值）。

    Args:
        options: 执行器选项映射。
        key: 选项键。
        default: 缺省值。

    Returns:
        int: 选项值或缺省值。
    """
    raw = options.get(key)
    if isinstance(raw, bool):
        return default
    value = 0
    if isinstance(raw, (int, float)):
        value = int(raw)
    elif isinstance(raw, str) and raw.strip():
        try:
            value = int(raw.strip())
        except ValueError:
            return default
    return value if value > 0 else default


class LocalBackupExecutorFactory(BasePluginFactory[BaseBackupExecutor]):
    """本地备份执行器工厂（SQLite / 本地文件真实实现）。"""

    plugin_key: str = BACKUP_EXECUTOR_KEY
    plugin_name: str = "local"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> BaseBackupExecutor:
        """构造本地备份执行器。

        Args:
            options: 未使用（零参口径）。

        Returns:
            BaseBackupExecutor: 本地备份执行器。
        """
        from bms_core.backup.local import LocalBackupExecutor

        return LocalBackupExecutor()


class MysqlBackupExecutorFactory(BasePluginFactory[BaseBackupExecutor]):
    """MySQL dump 执行器工厂（工具路径 / 超时取 `[backup_executor].options`）。"""

    plugin_key: str = BACKUP_EXECUTOR_KEY
    plugin_name: str = "mysql"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> BaseBackupExecutor:
        """构造 MySQL 备份执行器。

        Args:
            options: 未使用（零参口径）。

        Returns:
            BaseBackupExecutor: MySQL dump 执行器。
        """
        from bms_core.backup.dump import DEFAULT_DUMP_TIMEOUT_SECONDS
        from bms_core.backup.mysql import MysqlBackupExecutor

        raw_options = self._settings.backup_executor.options
        return MysqlBackupExecutor(
            binary=_backup_executor_option_str(raw_options, "mysqldump_bin", "mysqldump"),
            settings=self._settings,
            dump_timeout_seconds=_backup_executor_option_int(
                raw_options, "dump_timeout_seconds", DEFAULT_DUMP_TIMEOUT_SECONDS
            ),
        )


class PostgresBackupExecutorFactory(BasePluginFactory[BaseBackupExecutor]):
    """PostgreSQL dump 执行器工厂（工具路径 / 超时取 `[backup_executor].options`）。"""

    plugin_key: str = BACKUP_EXECUTOR_KEY
    plugin_name: str = "postgres"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> BaseBackupExecutor:
        """构造 PostgreSQL 备份执行器。

        Args:
            options: 未使用（零参口径）。

        Returns:
            BaseBackupExecutor: PostgreSQL dump 执行器。
        """
        from bms_core.backup.dump import DEFAULT_DUMP_TIMEOUT_SECONDS
        from bms_core.backup.postgres import PostgresBackupExecutor

        raw_options = self._settings.backup_executor.options
        return PostgresBackupExecutor(
            binary=_backup_executor_option_str(raw_options, "pg_dump_bin", "pg_dump"),
            settings=self._settings,
            dump_timeout_seconds=_backup_executor_option_int(
                raw_options, "dump_timeout_seconds", DEFAULT_DUMP_TIMEOUT_SECONDS
            ),
        )


class Dm8BackupExecutorFactory(BasePluginFactory[BaseBackupExecutor]):
    """达梦 DM8 dexp 执行器工厂（工具路径 / 临时目录 / 超时取 `[backup_executor].options`）。"""

    plugin_key: str = BACKUP_EXECUTOR_KEY
    plugin_name: str = "dm8"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> BaseBackupExecutor:
        """构造达梦 DM8 备份执行器。

        Args:
            options: 未使用（零参口径）。

        Returns:
            BaseBackupExecutor: DM8 dump 执行器。
        """
        from bms_core.backup.dm8 import Dm8BackupExecutor
        from bms_core.backup.dump import DEFAULT_DUMP_TIMEOUT_SECONDS

        raw_options = self._settings.backup_executor.options
        raw_workdir = raw_options.get("workdir")
        workdir = raw_workdir.strip() if isinstance(raw_workdir, str) and raw_workdir.strip() else None
        return Dm8BackupExecutor(
            binary=_backup_executor_option_str(raw_options, "dexp_bin", "dexp"),
            settings=self._settings,
            workdir=workdir,
            dump_timeout_seconds=_backup_executor_option_int(
                raw_options, "dump_timeout_seconds", DEFAULT_DUMP_TIMEOUT_SECONDS
            ),
        )


class LocalMultipartUploadFactory(BasePluginFactory[BaseMultipartUpload]):
    """本地分片上传工厂（根目录 / 分片参数取 `[storage].options.root` 与 `[file]`）。

    配对校验只拦「已知后端互相错配」（local 分片 + MinIO 存储）；自定义存储实现由其自身负责，
    不在基座写死名单（避免第三方实现被误拒）。
    """

    plugin_key: str = "multipart_upload"
    plugin_name: str = "local"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> BaseMultipartUpload:
        """构造本地分片实现。

        Args:
            options: 未使用（零参口径）。

        Returns:
            BaseMultipartUpload: 本地分片实现。

        Raises:
            PluginError: 与 `[storage].provider` 不配对（本地分片只能配本地存储）。
        """
        provider = self._settings.storage.provider
        if provider == "minio":
            raise PluginError("分片实现与存储实现不配对：multipart_upload=local / storage=minio")
        from bms_core.storage.local import DEFAULT_ROOT
        from bms_core.storage.multipart_local import LocalMultipartUpload

        file_settings = self._settings.file_options
        root = self._settings.storage.options.get("root") or DEFAULT_ROOT
        return LocalMultipartUpload(
            root=cast("str", root),
            part_size=file_settings.part_size,
            max_parts=file_settings.max_parts,
            session_ttl_seconds=file_settings.session_ttl_seconds,
            verify_sha256=file_settings.verify_sha256_on_merge,
        )


class MinioMultipartUploadFactory(BasePluginFactory[BaseMultipartUpload]):
    """MinIO 分片上传工厂（端点 / 凭据取 `[minio]`；与存储实现配对校验）。"""

    plugin_key: str = "multipart_upload"
    plugin_name: str = "minio"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> BaseMultipartUpload:
        """构造 MinIO 分片实现（依赖 / 配置校验在实例化前完成）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            BaseMultipartUpload: MinIO 分片实现。

        Raises:
            PluginError: 依赖缺失 / 配置不全 / 与 `[storage].provider` 不配对。
        """
        try:
            import_module("minio")
        except ModuleNotFoundError as exc:
            raise PluginError("minio 实现依赖未安装：uv sync --extra storage-minio") from exc
        provider = self._settings.storage.provider
        if provider == "local":
            raise PluginError("分片实现与存储实现不配对：multipart_upload=minio / storage=local")
        minio_settings = self._settings.minio
        if not (minio_settings.endpoint and minio_settings.access_key and minio_settings.secret_key):
            raise PluginError("minio 实现缺少端点 / 凭据配置（经 BMS_MINIO__* 环境变量注入）")
        from bms_core.storage.base import STORAGE_BUCKET
        from bms_core.storage.multipart_minio import MinioMultipartUpload

        file_settings = self._settings.file_options
        bucket = self._settings.storage.options.get("bucket") or STORAGE_BUCKET
        return MinioMultipartUpload(
            endpoint=minio_settings.endpoint,
            access_key=minio_settings.access_key,
            secret_key=minio_settings.secret_key,
            bucket=cast("str", bucket),
            secure=minio_settings.secure,
            part_size=file_settings.part_size,
            max_parts=file_settings.max_parts,
            session_ttl_seconds=file_settings.session_ttl_seconds,
            verify_sha256=file_settings.verify_sha256_on_merge,
        )


class HealthCheckRegistryFactory(BasePluginFactory[HealthCheckRegistry]):
    """真实健康检查注册表工厂（注入超时配置与 `redis` / `database` 检查项）。"""

    plugin_key: str = "health_check_registry"
    plugin_name: str = "local"

    def __init__(self, settings: Settings, app: FastAPI, resources: ResourceManager) -> None:
        """初始化。

        Args:
            settings: 应用配置。
            app: 应用实例。
            resources: 资源登记表（`redis` 检查项随生命周期释放）。
        """
        self._settings = settings
        self._app = app
        self._resources = resources

    def create(self, options: None = None) -> HealthCheckRegistry:
        """构造真实注册表并登记检查项。

        Args:
            options: 未使用（零参口径）。

        Returns:
            HealthCheckRegistry: 注册表实例。
        """
        registry = HealthCheckRegistry(
            check_timeout_ms=self._settings.health.check_timeout_ms,
            total_timeout_ms=self._settings.health.total_timeout_ms,
        )
        redis_check = RedisHealthCheck(self._settings.redis.url)
        registry.register(redis_check)
        registry.register(DatabaseHealthCheck(cast("EngineRegistry", self._app.state.engine_registry)))
        # 必需项：对象存储连通性（minio；经统一对象存储能力域 ping，null provider 明确不可用）
        registry.register(MinioHealthCheck(self._app))
        # 非必需项：服务目录快照可达性（06_01；失败只标记降级可见，不产生 503）
        registry.register(CatalogHealthCheck(self._app))
        self._resources.register(redis_check)
        return registry


class PlaceholderMaskerFactory(BasePluginFactory[BaseMasker]):
    """缺省掩码器工厂（注入权限检查器；`NullMasker` 构造需参数，不自动登记）。"""

    plugin_key: str = "masking"
    plugin_name: str = NULL_PLUGIN_NAME

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> BaseMasker:
        """构造缺省掩码器（解析权限检查器实例）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            BaseMasker: 掩码器实例。
        """
        return NullMasker(checker=_resolve_permission_checker(self._settings))


class DefaultMaskerFactory(BasePluginFactory[DefaultMasker]):
    """真实掩码器工厂（04_01）：注入权限检查器与 `[masking].options` 规则与掩码字符。"""

    plugin_key: str = "masking"
    plugin_name: str = "default"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（取 `[permission]` 与 `[masking].options`）。
        """
        self._settings = settings

    def create(self, options: None = None) -> DefaultMasker:
        """构造真实掩码器（选项校验在构造期完成）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            DefaultMasker: 掩码器实例。

        Raises:
            PluginError: 掩码字符 / 规则表非法，或权限检查器无法解析。
        """
        parsed = MaskerOptions.from_options(self._settings.masking.options)
        return DefaultMasker(
            checker=_resolve_permission_checker(self._settings),
            mask_char=parsed.mask_char,
            rules=parsed.rules,
        )


def _resolve_permission_checker(settings: Settings) -> BasePermissionChecker:
    """解析已装配的权限检查器实例（脱敏明文判定依赖）。

    Args:
        settings: 应用配置（取 `[permission]` 能力选择）。

    Returns:
        BasePermissionChecker: 权限检查器实例。
    """
    return cast(
        "BasePermissionChecker",
        resolve_plugin(
            "permission",
            settings.permission.provider,
            expected_version=BasePermissionChecker.contract_version,
        ),
    )


class DefaultCaptchaFactory(BasePluginFactory[DefaultCaptcha]):
    """验证码三形态真实实现工厂（注入 Redis 连接串、出图 / 判定 / 短信选项与通知器 / 限流器）。"""

    plugin_key: str = "captcha"
    plugin_name: str = "default"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（取 `[redis].url`、`[captcha].options` 与通知 / 限流能力选择）。
        """
        self._settings = settings

    def create(self, options: None = None) -> DefaultCaptcha:
        """构造验证码实现（出图 / 判定 / 短信选项校验在构造期完成；通知器 / 限流器经能力解析注入）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            DefaultCaptcha: 验证码实例。

        Raises:
            PluginError: 出图 / 判定 / 短信选项非法或通知 / 限流能力无法解析。
        """
        settings = self._settings
        notifier = cast(
            "BaseNotifier",
            resolve_plugin("notifier", settings.notifier.provider, expected_version=BaseNotifier.contract_version),
        )
        rate_limiter = cast(
            "BaseRateLimiter",
            resolve_plugin(
                "rate_limiter", settings.rate_limiter.provider, expected_version=BaseRateLimiter.contract_version
            ),
        )
        config = cast(
            "BaseConfigSource",
            resolve_plugin(
                "config_source", settings.config_source.provider, expected_version=BaseConfigSource.contract_version
            ),
        )
        return DefaultCaptcha(
            url=settings.redis.url,
            image=CaptchaImageOptions.from_options(settings.captcha.options),
            slider=CaptchaSliderOptions.from_options(settings.captcha.options),
            sms=CaptchaSmsOptions.from_options(settings.captcha.options),
            notifier=notifier,
            rate_limiter=rate_limiter,
            config=config,
        )


class DefaultPasswordPolicyFactory(BasePluginFactory[DefaultPasswordPolicy]):
    """密码策略真实实现工厂（注入系统参数取数与口令哈希实现）。"""

    plugin_key: str = "password_policy"
    plugin_name: str = "default"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（取 `[config_source]` / `[password_hasher]` 能力选择）。
        """
        self._settings = settings

    def create(self, options: None = None) -> DefaultPasswordPolicy:
        """构造密码策略实现（策略读取经 `config_source`、历史比对经 `password_hasher`）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            DefaultPasswordPolicy: 密码策略实例。

        Raises:
            PluginError: 取数 / 哈希能力无法解析。
        """
        settings = self._settings
        config = cast(
            "BaseConfigSource",
            resolve_plugin(
                "config_source", settings.config_source.provider, expected_version=BaseConfigSource.contract_version
            ),
        )
        hasher = cast(
            "BasePasswordHasher",
            resolve_plugin(
                "password_hasher",
                settings.password_hasher.provider,
                expected_version=BasePasswordHasher.contract_version,
            ),
        )
        return DefaultPasswordPolicy(config=config, hasher=hasher)


class MemoryConfigCacheRegionFactory(BasePluginFactory[MemoryConfigCacheRegion]):
    """系统参数内存缓存域工厂（注入 L1 容量）。"""

    plugin_key: str = "config_cache_region"
    # 不声明 plugin_name：零参工厂避免被插件注册表自动收集（经 register_plugin 显式登记）

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（取 `[config].l1_max_items`）。
        """
        self._settings = settings

    def create(self, options: None = None) -> MemoryConfigCacheRegion:
        """构造内存缓存域。

        Args:
            options: 未使用（零参口径）。

        Returns:
            MemoryConfigCacheRegion: 内存缓存域实例。
        """
        return MemoryConfigCacheRegion(max_items=self._settings.config_options.l1_max_items)


class RedisConfigCacheRegionFactory(BasePluginFactory[RedisConfigCacheRegion]):
    """系统参数 Redis 缓存域工厂（注入 Redis 连接串）。"""

    plugin_key: str = "config_cache_region"
    plugin_name: str = "redis"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（取 `[redis].url`）。
        """
        self._settings = settings

    def create(self, options: None = None) -> RedisConfigCacheRegion:
        """构造 Redis 缓存域。

        Args:
            options: 未使用（零参口径）。

        Returns:
            RedisConfigCacheRegion: Redis 缓存域实例。
        """
        return RedisConfigCacheRegion(url=self._settings.redis.url)


class MemoryI18nCacheRegionFactory(BasePluginFactory[MemoryI18nCacheRegion]):
    """国际化缓存·进程内实现工厂（插件名 `memory`）。"""

    plugin_key: str = "i18n_cache_region"
    plugin_name: str = "memory"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（取 `[i18n].l1_max_items`）。
        """
        self._settings = settings

    def create(self, options: None = None) -> MemoryI18nCacheRegion:
        """构造内存缓存域。

        Args:
            options: 未使用（零参口径）。

        Returns:
            MemoryI18nCacheRegion: 内存缓存域实例。
        """
        return MemoryI18nCacheRegion(max_items=self._settings.i18n_options.l1_max_items)


class RedisI18nCacheRegionFactory(BasePluginFactory[RedisI18nCacheRegion]):
    """国际化缓存·Redis 实现工厂（注入 Redis 连接串）。"""

    plugin_key: str = "i18n_cache_region"
    plugin_name: str = "redis"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（取 `[redis].url` 与 `[i18n].l1_max_items`）。
        """
        self._settings = settings

    def create(self, options: None = None) -> RedisI18nCacheRegion:
        """构造 Redis 缓存域。

        Args:
            options: 未使用（零参口径）。

        Returns:
            RedisI18nCacheRegion: Redis 缓存域实例。
        """
        return RedisI18nCacheRegion(
            url=self._settings.redis.url,
            max_items=self._settings.i18n_options.l1_max_items,
        )


class SqlLocaleRegistryFactory(BasePluginFactory[SqlLocaleRegistry]):
    """语言清单 SQL 实现工厂（注入引擎注册表与已装配缓存域）。"""

    plugin_key: str = "locale_registry"
    plugin_name: str = "sql"

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例（取 `engine_registry` 与已装配 `i18n_cache_region`）。
        """
        self._app = app

    def create(self, options: None = None) -> SqlLocaleRegistry:
        """构造语言清单实例。

        Args:
            options: 未使用（零参口径）。

        Returns:
            SqlLocaleRegistry: 语言清单实例。
        """
        engines = cast("EngineRegistry", self._app.state.engine_registry)
        cache = cast("I18nCacheRegion | None", getattr(self._app.state, "i18n_cache_region", None))
        settings = cast("Settings", self._app.state.settings)
        return SqlLocaleRegistry(engines=engines, cache=cache, options=settings.i18n_options)


class SqlPreferenceStoreFactory(BasePluginFactory[SqlPreferenceStore]):
    """用户偏好 SQL 实现工厂（注入引擎注册表）。"""

    plugin_key: str = "preference"
    plugin_name: str = "sql"

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例（取 `engine_registry`）。
        """
        self._app = app

    def create(self, options: None = None) -> SqlPreferenceStore:
        """构造用户偏好存储。

        Args:
            options: 未使用（零参口径）。

        Returns:
            SqlPreferenceStore: 偏好存储实例。
        """
        return SqlPreferenceStore(engines=cast("EngineRegistry", self._app.state.engine_registry))


class HttpNotificationPreferenceStoreFactory(BasePluginFactory[HttpNotificationPreferenceStore]):
    """通知偏好跨服务读取工厂（注入服务间调用客户端）。"""

    plugin_key: str = "notification_preference"
    plugin_name: str = "http"

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例（取服务间调用客户端）。
        """
        self._app = app

    def create(self, options: None = None) -> HttpNotificationPreferenceStore:
        """构造通知偏好读取实现。

        Args:
            options: 未使用（零参口径）。

        Returns:
            HttpNotificationPreferenceStore: 通知偏好读取实例。
        """
        return HttpNotificationPreferenceStore(client=_resolve_service_client(self._app))


class HttpNotifierFactory(BasePluginFactory[HttpNotifier]):
    """通知发送跨服务工厂（注入服务间调用客户端）。"""

    plugin_key: str = "notifier"
    plugin_name: str = "http"

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例（取服务间调用客户端）。
        """
        self._app = app

    def create(self, options: None = None) -> HttpNotifier:
        """构造通知发送实现。

        Args:
            options: 未使用（零参口径）。

        Returns:
            HttpNotifier: 通知发送实例。
        """
        return HttpNotifier(client=_resolve_service_client(self._app))


class DbTranslatorFactory(BasePluginFactory[DbTranslator]):
    """翻译真实实现工厂（注入引擎注册表、语言清单与缓存域）。"""

    plugin_key: str = "translator"
    plugin_name: str = "db"

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例（取 `engine_registry` / `locale_registry` / `i18n_cache_region`）。
        """
        self._app = app

    def create(self, options: None = None) -> DbTranslator:
        """构造翻译实例。

        Args:
            options: 未使用（零参口径）。

        Returns:
            DbTranslator: 翻译实例。
        """
        engines = cast("EngineRegistry", self._app.state.engine_registry)
        settings = cast("Settings", self._app.state.settings)
        # `locale_registry` 可能尚未写入 `app.state`（装配顺序或子集装配）：按配置解析，
        # 不依赖 state 就位——否则翻译器工厂会在装配期抛 `AttributeError` 使服务拒启。
        registry = cast("BaseLocaleRegistry | None", getattr(self._app.state, "locale_registry", None))
        if registry is None:
            registry = cast(
                "BaseLocaleRegistry",
                resolve_plugin(
                    "locale_registry",
                    settings.locale_registry.provider,
                    expected_version=BaseLocaleRegistry.contract_version,
                ),
            )
        cache = cast("I18nCacheRegion | None", getattr(self._app.state, "i18n_cache_region", None))
        return DbTranslator(engines=engines, registry=registry, cache=cache, options=settings.i18n_options)


class SqlConfigSourceFactory(BasePluginFactory[SqlConfigSource]):
    """系统参数 SQL 取数工厂（注入引擎注册表与已装配缓存域）。"""

    plugin_key: str = "config_source"
    plugin_name: str = "sql"

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例（取 `engine_registry` 与已装配 `config_cache_region`）。
        """
        self._app = app

    def create(self, options: None = None) -> SqlConfigSource:
        """构造 SQL 取数实例。

        Args:
            options: 未使用（零参口径）。

        Returns:
            SqlConfigSource: 取数实例。
        """
        engines = cast("EngineRegistry", self._app.state.engine_registry)
        settings = cast("Settings", self._app.state.settings)
        # 缓存域按插件解析（与 `RemoteTenantModuleGateFactory` 同口径）：装配期 `app.state` 槽位可能
        # 尚未就绪，直接读槽位会拿到 None 并回退到本工厂私有的内存缓存，使参数写入后无法按版本失效。
        cache = cast(
            "ConfigCacheRegion",
            resolve_plugin(
                "config_cache_region",
                settings.config_cache_region.provider,
                expected_version=ConfigCacheRegion.contract_version,
            ),
        )
        return SqlConfigSource(engines=engines, cache=cache, options=settings.config_options)


class HttpConfigSourceFactory(BasePluginFactory[HttpConfigSource]):
    """系统参数跨服务取数工厂（注入服务间调用客户端）。"""

    plugin_key: str = "config_source"
    plugin_name: str = "http"

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例（取服务间调用客户端）。
        """
        self._app = app

    def create(self, options: None = None) -> HttpConfigSource:
        """构造跨服务取数实例。

        Args:
            options: 未使用（零参口径）。

        Returns:
            HttpConfigSource: 取数实例。
        """
        return HttpConfigSource(client=_resolve_service_client(self._app))


class HttpServiceClientFactory(BasePluginFactory[HttpServiceClient]):
    """服务间调用真实实现工厂（注入熔断 / 降级 / 限流实例与基址模板）。"""

    plugin_key: str = "service_client"
    plugin_name: str = "http"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（含 `[service_client]` 与各韧性能力选择）。
        """
        self._settings = settings

    def create(self, options: None = None) -> HttpServiceClient:
        """构造服务间调用实现（解析韧性三件套与基址模板）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            HttpServiceClient: 服务间调用实现。
        """
        template = (
            self._settings.service_client.options.get(SERVICE_CLIENT_OPTION_BASE_URL) or DEFAULT_BASE_URL_TEMPLATE
        )
        circuit = cast(
            "BaseCircuitBreaker",
            resolve_plugin(
                "circuit_breaker",
                self._settings.circuit_breaker.provider,
                expected_version=BaseCircuitBreaker.contract_version,
            ),
        )
        fallback = cast(
            "BaseFallbackPolicy",
            resolve_plugin(
                "fallback",
                self._settings.fallback.provider,
                expected_version=BaseFallbackPolicy.contract_version,
            ),
        )
        rate_limiter = cast(
            "BaseRateLimiter",
            resolve_plugin(
                "rate_limiter",
                self._settings.rate_limiter.provider,
                expected_version=BaseRateLimiter.contract_version,
            ),
        )
        service_token = cast(
            "BaseServiceTokenIssuer",
            resolve_plugin(
                "service_token",
                self._settings.service_token.provider,
                expected_version=BaseServiceTokenIssuer.contract_version,
            ),
        )
        attach_service_token = bool(
            self._settings.service_client.options.get(SERVICE_CLIENT_OPTION_ATTACH_TOKEN) or False
        )
        return HttpServiceClient(
            circuit_breaker=circuit,
            fallback_policy=fallback,
            rate_limiter=rate_limiter,
            base_url_template=cast("str", template),
            token_issuer=service_token,
            attach_service_token=attach_service_token,
            caller=self._settings.app.service or "",
        )


# `MSG_PROVIDER_NAME` 已上移 `bms_core.msgclient.constants`（8B_04 01-8-1），
# 装配 / 发件箱 / CLI 三处共用单一事实源；本模块自顶部导入，不再本地定义。

MSG_NAMESPACE_OPTION = "namespace"
"""事件命名空间显式覆盖键（`[event].options.namespace`；空串 = 按事件类型首段取事件域）。"""

MSG_INSTANCE_STRATEGY_OPTION = "instance_strategy"
"""实例选择策略配置键（`[service_client].options.instance_strategy`；`round_robin` / `least_inflight`）。"""


def msg_base_url(settings: Settings) -> str:
    """解析消息平台实例基址（instances → 端点覆盖 → 基址模板），不可用即拒启。

    多实例时取**第一个**实例：事件发布侧（JSON `/api/v1/msg/publish`）的负载均衡 / 故障切换不在
    04-6 范围；RPC 侧由 `InstanceSelector` 轮询 / 最少在途。单实例行为与引入多实例前完全一致。

    Args:
        settings: 应用配置。

    Returns:
        str: 实例基址（不含尾斜线）。

    Raises:
        ConfigError: 地址不可用 / 非法（provider = "msg" 时属配置缺失，不静默回落到 `http`）。
    """
    return msg_instance_addresses(settings)[0]


def msg_namespace(settings: Settings) -> str:
    """解析事件命名空间的**显式覆盖**（`[event].options.namespace`）。

    缺省空串表示不覆盖：发布器按事件类型首段（事件域 = 已启用 `module_key`）取命名空间，
    这样不同服务发布同一事件会落同一主题，跨服务消费才能对上。

    Args:
        settings: 应用配置。

    Returns:
        str: 显式覆盖值；空串表示按事件域。
    """
    return str(settings.event.options.get(MSG_NAMESPACE_OPTION) or "").strip()


def msg_instance_policy(settings: Settings) -> InstancePolicy:
    """解析实例选择策略（`[service_client].options.instance_strategy`）。

    Args:
        settings: 应用配置。

    Returns:
        InstancePolicy: 选择 / 摘除参数（缺省轮询 + 仓内常量）。

    Raises:
        ConfigError: 策略取值非法（拒启，不静默回落轮询）。
    """
    raw = str(settings.service_client.options.get(MSG_INSTANCE_STRATEGY_OPTION) or InstanceStrategy.ROUND_ROBIN.value)
    try:
        strategy = InstanceStrategy(raw)
    except ValueError as exc:
        allowed = " / ".join(item.value for item in InstanceStrategy)
        raise ConfigError(
            f"[service_client].options.{MSG_INSTANCE_STRATEGY_OPTION} = {raw!r} 非法（可选 {allowed}）"
        ) from exc
    return InstancePolicy(strategy=strategy)


class MsgServiceClientFactory(BasePluginFactory[MsgServiceClient]):
    """消息平台服务间调用实现工厂（注入 RPC 客户端与韧性件）。

    构造需 `settings` ⇒ 不参与插件注册表自动收集，只经 `register_plugin` 显式登记
    （与 `HttpServiceClientFactory` 同款）。
    """

    plugin_key: str = "service_client"
    plugin_name: str = MSG_PROVIDER_NAME

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（含 `[service_client]` 与各韧性能力选择）。
        """
        self._settings = settings

    def create(self, options: None = None) -> MsgServiceClient:
        """构造服务间调用实现（解析实例地址、限流器与服务 JWT 签发者）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            MsgServiceClient: 服务间调用实现。

        Raises:
            ConfigError: 消息平台实例地址不可用（装配期即拒启，不静默回落 `http`）。
        """
        provider = ServiceCatalogInstanceProvider(settings=self._settings)
        try:
            # 启动期校验：模板缺占位 / 实例列表为空 / 地址非法都在装配期拒启。
            provider.resolve(MSG_ENDPOINT_KEY)
        except InstanceUnavailable as exc:
            raise ConfigError(f"消息平台实例不可用：{exc}") from exc
        selector = selector_for(provider, policy=msg_instance_policy(self._settings))
        rate_limiter = cast(
            "BaseRateLimiter",
            resolve_plugin(
                "rate_limiter",
                self._settings.rate_limiter.provider,
                expected_version=BaseRateLimiter.contract_version,
            ),
        )
        service_token = cast(
            "BaseServiceTokenIssuer",
            resolve_plugin(
                "service_token",
                self._settings.service_token.provider,
                expected_version=BaseServiceTokenIssuer.contract_version,
            ),
        )
        circuit = cast(
            "BaseCircuitBreaker",
            resolve_plugin(
                "circuit_breaker",
                self._settings.circuit_breaker.provider,
                expected_version=BaseCircuitBreaker.contract_version,
            ),
        )
        attach_service_token = bool(
            self._settings.service_client.options.get(SERVICE_CLIENT_OPTION_ATTACH_TOKEN) or False
        )
        return MsgServiceClient(
            rpc_client=RpcClient(
                selector,
                circuit=PolicyCircuitBreaker(circuit),
            ),
            rate_limiter=rate_limiter,
            token_issuer=service_token,
            attach_service_token=attach_service_token,
            caller=self._settings.app.service or "",
        )


class MarkerEdgeTrustFactory(BasePluginFactory[MarkerEdgeTrust]):
    """边缘信任标记实现工厂（期望值取 `[edge].options.gateway_identity`，缺省基座常量）。"""

    plugin_key: str = "edge"
    plugin_name: str = "marker"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> MarkerEdgeTrust:
        """构造网关标记头信任实现。

        Args:
            options: 未使用（零参口径）。

        Returns:
            MarkerEdgeTrust: 标记头信任实现。
        """
        expected = self._settings.edge.options.get("gateway_identity") or GATEWAY_IDENTITY_VALUE
        return MarkerEdgeTrust(expected=cast("str", expected))


class TableOwnershipGuardFactory(BasePluginFactory[TableOwnershipGuard]):
    """数据所有权守卫工厂（`table` 真实实现）：载入例外白名单并注入服务身份 / 模式 / 指标器。"""

    plugin_key: str = "data_ownership_guard"
    plugin_name: str = "table"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（服务身份、`[data_ownership]` 与各能力选择）。
        """
        self._settings = settings

    def create(self, options: None = None) -> TableOwnershipGuard:
        """构造表前缀归属守卫。

        Args:
            options: 未使用（零参口径）。

        Returns:
            TableOwnershipGuard: 数据所有权守卫实例。

        Raises:
            PluginError: 例外白名单结构非法。
        """
        settings = self._settings
        path = Path(settings.data_ownership.exceptions_file)
        if not path.is_absolute():
            path = BACKEND_ROOT.parent / path
        entries = load_exceptions(path)
        errors = validate_exceptions(
            entries,
            known_tables=known_tables(),
            known_prefixes=known_prefixes(),
            known_services=known_services(),
        )
        if errors:
            raise PluginError("数据所有权例外白名单非法：" + "；".join(errors))
        metrics = cast(
            "BaseMetrics",
            resolve_plugin("metrics", settings.metrics.provider, expected_version=BaseMetrics.contract_version),
        )
        return TableOwnershipGuard(
            settings.app.service,
            mode=settings.data_ownership.mode,
            exceptions=entries,
            metrics=metrics,
        )


class MsgEventConsumerGroupFactory(BasePluginFactory[MsgEventConsumerGroup]):
    """消息平台消费组实现工厂（`event_consumer` 端口，插件名 `msg`）。

    依赖从应用装配产物取：引擎注册表 / 会话工厂 / 指标器 / 租户源；
    实例地址与发布器同源（`[service_client].instances.msg` → 端点覆盖 → 基址模板）。
    租户源不支持清单时退化为「仅平台租户」并告警（不静默假装业务租户存在）。
    """

    plugin_key: str = "event_consumer"
    plugin_name: str = MSG_PROVIDER_NAME

    def __init__(self, settings: Settings, app: FastAPI) -> None:
        """初始化。

        Args:
            settings: 应用配置（`[event_consumer]` / `[platform_tenant]`）。
            app: 应用实例（取引擎注册表 / 会话工厂 / 指标器 / 租户源）。
        """
        self._settings = settings
        self._app = app

    def create(self, options: None = None) -> MsgEventConsumerGroup:
        """构造消费组运行时。

        Args:
            options: 未使用（零参口径）。

        Returns:
            MsgEventConsumerGroup: 消费组运行时。
        """
        source = getattr(self._app.state, "tenant_source", None)
        directory: TenantDirectory = (
            cast("TenantDirectory", source)
            if callable(getattr(source, "active_tenants", None))
            else PlatformOnlyTenantDirectory(self._settings.platform_tenant.code)
        )
        return MsgEventConsumerGroup(
            settings=self._settings,
            engine_registry=cast("EngineRegistry", self._app.state.engine_registry),
            session_factory=cast("SessionFactory | None", getattr(self._app.state, "session_factory", None)),
            endpoints=ConcurrentStableList(msg_instance_addresses(self._settings)),
            tenant_directory=directory,
            platform_tenant=self._settings.platform_tenant.code,
            service=self._settings.app.service,
            metrics=cast("BaseMetrics | None", getattr(self._app.state, "metrics", None)),
        )


class MsgEventPublisherFactory(BasePluginFactory[MsgEventPublisher]):
    """消息平台事件发布实现工厂（数据面 `/api/v1/msg/publish`）。

    地址与命名空间在装配期解析：缺失即拒启（不静默回落 `null` 发布器——那会让「事件发不出去」
    变成运行期静默丢事件）。构造需 `settings` ⇒ 只经 `register_plugin` 显式登记。
    """

    plugin_key: str = "event"
    plugin_name: str = MSG_PROVIDER_NAME

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（含 `[event]` 与 `[service_client]`）。
        """
        self._settings = settings

    def create(self, options: None = None) -> MsgEventPublisher:
        """构造发布实例。

        Args:
            options: 未使用（零参口径）。

        Returns:
            MsgEventPublisher: 发布实例。

        Raises:
            ConfigError: 实例地址不可用（装配期即拒启）。
        """
        return MsgEventPublisher(
            base_url=msg_base_url(self._settings),
            namespace=msg_namespace(self._settings),
            tenant=self._settings.platform_tenant.code or None,
        )


class SqlOutboxStoreFactory(BasePluginFactory[SqlOutboxStore]):
    """发件箱存储真实实现工厂（`sql`：SQLAlchemy 会话绑定 + 签发契约校验模式）。

    零参工厂**不声明 `plugin_name`**（避免被插件注册表自动收集）；经 `register_plugin` 显式登记。
    """

    plugin_key: str = "outbox_store"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（`[event].contract_mode` 签发契约校验模式）。
        """
        self._settings = settings

    def create(self, options: None = None) -> SqlOutboxStore:
        """构造发件箱存储。

        Args:
            options: 未使用（零参口径）。

        Returns:
            SqlOutboxStore: 发件箱存储实例。
        """
        return SqlOutboxStore(contract_mode=self._settings.event.contract_mode)


class PollOutboxDispatcherFactory(BasePluginFactory[PollOutboxDispatcher]):
    """投递器真实实现工厂（`poll`：注入存储 / 发布器 / 引擎注册表 / 指标 / 配置）。"""

    plugin_key: str = "outbox_dispatcher"
    plugin_name: str = "poll"
    _dispatcher_type: type[PollOutboxDispatcher] = PollOutboxDispatcher

    def __init__(self, settings: Settings, app: FastAPI) -> None:
        """初始化。

        Args:
            settings: 应用配置（`[outbox]` 与各能力选择）。
            app: 应用实例（取引擎注册表与会话工厂）。
        """
        self._settings = settings
        self._app = app

    def _resolve_publisher(self) -> EventPublisher:
        """解析最后一跳的事件发布实现（子类可覆写以固定 msg 实现）。

        Returns:
            EventPublisher: 按 `[event].provider` 解析出的发布实现。
        """
        return cast(
            "EventPublisher",
            resolve_plugin(
                "event",
                self._settings.event.provider,
                expected_version=EventPublisher.contract_version,
            ),
        )

    def create(self, options: None = None) -> PollOutboxDispatcher:
        """构造轮询投递器。

        Args:
            options: 未使用（零参口径）。

        Returns:
            PollOutboxDispatcher: 投递器实例。
        """
        store = cast(
            "BaseOutboxStore",
            resolve_plugin(
                "outbox_store",
                self._settings.outbox_store.provider,
                expected_version=BaseOutboxStore.contract_version,
            ),
        )
        publisher = self._resolve_publisher()
        metrics = cast(
            "BaseMetrics",
            resolve_plugin(
                "metrics",
                self._settings.metrics.provider,
                expected_version=BaseMetrics.contract_version,
            ),
        )
        registry = cast("EngineRegistry", self._app.state.engine_registry)
        session_factory = cast("SessionFactory | None", getattr(self._app.state, "session_factory", None))
        return self._dispatcher_type.from_settings(
            self._settings,
            store=store,
            publisher=publisher,
            engine_registry=registry,
            session_factory=session_factory,
            metrics=metrics,
        )


class MsgOutboxDispatcherFactory(PollOutboxDispatcherFactory):
    """消息平台版发件箱投递器工厂（`[outbox].provider = "msg"`，8B_04 01-8-1）。

    与 `poll` 版共用全部装配口径，只覆写两处：投递器实现类、最后一跳的发布实现。
    **不读 `[event].provider`**：固定解析 `MSG_PROVIDER_NAME`，避免运维漏改一个键时
    「relay 已切、发布器仍在原实现」的假切换；`msg` 配置不全由 `MsgEventPublisherFactory`
    在装配期抛 `ConfigError`，不静默回落。
    """

    plugin_name: str = MSG_PROVIDER_NAME
    _dispatcher_type: type[PollOutboxDispatcher] = MsgOutboxDispatcher

    def _resolve_publisher(self) -> EventPublisher:
        """固定解析 msg 事件发布实现。

        Returns:
            EventPublisher: `MsgEventPublisher` 实例。
        """
        return cast(
            "EventPublisher",
            resolve_plugin(
                "event",
                MSG_PROVIDER_NAME,
                expected_version=EventPublisher.contract_version,
            ),
        )


class RedisIdempotencyStoreFactory(BasePluginFactory[RedisIdempotencyStore]):
    """Redis 幂等存储工厂（`redis`：读取 Redis 连接串，惰性建连）。"""

    plugin_key: str = "idempotency"
    plugin_name: str = "redis"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（Redis 连接串）。
        """
        self._settings = settings

    def create(self, options: None = None) -> RedisIdempotencyStore:
        """构造 Redis 幂等存储。

        Args:
            options: 未使用（零参口径）。

        Returns:
            RedisIdempotencyStore: 幂等存储实例。
        """
        return RedisIdempotencyStore(self._settings.redis.url)


class RedisConsistencyBarrierFactory(BasePluginFactory[RedisConsistencyBarrier]):
    """Redis 一致性屏障工厂（`redis`：注入 Redis 连接串与等待 / 轮询缺省）。"""

    plugin_key: str = "consistency_barrier"
    plugin_name: str = "redis"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（Redis 连接串与 `[consistency_barrier]`）。
        """
        self._settings = settings

    def create(self, options: None = None) -> RedisConsistencyBarrier:
        """构造 Redis 一致性屏障。

        Args:
            options: 未使用（零参口径）。

        Returns:
            RedisConsistencyBarrier: 一致性屏障实例。
        """
        section = self._settings.consistency_barrier
        return RedisConsistencyBarrier(
            self._settings.redis.url,
            default_timeout_ms=section.default_timeout_ms,
            default_poll_ms=section.default_poll_ms,
        )


BASE_PLUGIN_KEYS: ConcurrentStableList[str] = ConcurrentStableList((REDIS_CLIENT_PLUGIN_KEY, WORKER_ID_PLUGIN_KEY))
"""基础能力插件键（经 `assemble_base_plugins` 先于开库引导 / 接库校验装配）。

开库引导（`ensure_service_schema`）与接库服务目录校验都要取数据库引擎，而 `EngineRegistry` 的
**跨实例创建锁**经分布式锁基座取**进程共享 Redis 客户端**；共享实例由 `redis_client` 实现
（`RedisRedisClient`）在 `setup()` 期登记，未登记时 `shared_redis_client()` 回退 `null` 实现
（fail-closed），引导期取锁即抛 `RedisUnavailableError` 而拒启。故该能力先行装配；其余能力仍在
接库校验后装配（顺序口径不变）。扩展本清单时须同步确认消费方确实发生在装配之前。

`worker_id_registry`（03_06）同列本清单：WorkerId 须在**任何雪花 ID 生成之前**生效（建表引导与
`bootstrap_declarations` 都会写入行），其取号走上面的共享 Redis 客户端，故紧随 `redis_client` 装配。
"""


async def assemble_base_plugins(
    app: FastAPI, settings: Settings, resources: ResourceManager
) -> ConcurrentStableDict[str, str]:
    """装配基础能力（先于开库引导 / 接库校验；清单见 `BASE_PLUGIN_KEYS`）。

    Args:
        app: 应用实例（装配结果落 `app.state`）。
        settings: 应用配置（各能力 provider 选择）。
        resources: 异步资源登记表（`aclose` 逆序统一回收）。

    Returns:
        ConcurrentStableDict[str, str]: 已装配基础能力的 provider（`plugin_key → 实现名`）。

    Raises:
        PluginError: 存在性 / 契约版本校验失败，或实例化 / `setup()` 失败（拒启）。
    """
    return await assemble_plugins(app, settings, resources, only=BASE_PLUGIN_KEYS)


async def assemble_plugins(
    app: FastAPI,
    settings: Settings,
    resources: ResourceManager,
    *,
    only: Iterable[str] | None = None,
) -> ConcurrentStableDict[str, str]:
    """按清单装配各能力（lifespan 调用）：解析实例化缓存 → `setup()` → 资源登记 → `app.state` → 日志。

    Args:
        app: 应用实例（装配结果落 `app.state`）。
        settings: 应用配置（各能力 provider 选择）。
        resources: 异步资源登记表（`aclose` 逆序统一回收）。
        only: 限定装配的能力键（`plugin_key`），`None` = 全部；分批装配时**已装配接线自动跳过**
            （实例不重复解析、`setup()` 不重复执行），累计结果落 `app.state.plugin_providers` 与
            `app.state.assembled_plugin_keys`。

    Returns:
        ConcurrentStableDict[str, str]: 各能力当前 provider（`plugin_key → 实现名`，供启动日志 / 测试核对）。

    Raises:
        PluginError: 存在性 / 契约版本校验失败，或实例化 / `setup()` 失败（拒启）。
    """
    raw_providers = getattr(app.state, "plugin_providers", None)
    providers: ConcurrentStableDict[str, str] = (
        cast("ConcurrentStableDict[str, str]", raw_providers)
        if isinstance(raw_providers, ConcurrentStableDict)
        else ConcurrentStableDict()
    )
    raw_assembled = getattr(app.state, "assembled_plugin_keys", None)
    assembled: ConcurrentStableSet[str] = (
        cast("ConcurrentStableSet[str]", raw_assembled)
        if isinstance(raw_assembled, ConcurrentStableSet)
        else ConcurrentStableSet()
    )
    raw_instances = getattr(app.state, "plugin_instances", None)
    instances: ConcurrentStableDict[str, object] = (
        cast("ConcurrentStableDict[str, object]", raw_instances)
        if isinstance(raw_instances, ConcurrentStableDict)
        else ConcurrentStableDict()
    )
    redis_section = settings.redis
    if redis_section.required and not (redis_section.provider or "").strip():
        raise PluginError(
            "Redis 为基础能力（`[redis].required=true`），provider 不得为空；"
            "如确需应急旁路，请显式置 `[redis].required=false`（届时依赖 Redis 的能力将报 10012）"
        )
    for wiring in PLUGIN_WIRINGS:
        if only is not None and wiring.plugin_key not in only:
            continue
        if wiring.plugin_key in assembled:
            continue
        selection = getattr(settings, wiring.settings_section, None)
        # 能力选择分区约定为 `PluginSelection`；「连接参数 + 实现选择」同区的分区（如 `[redis]`）
        # 直接携带 `provider` 字段（鸭子类型读取，缺省空串 → 解析到 `null`）。
        # 同分区内按能力分字段（如事务恢复器）时读 `wiring.provider_field` 指定的字段。
        provider = getattr(selection, wiring.provider_field, "") if selection is not None else ""
        instance = _resolve_or_reject(wiring, provider)
        await _setup_or_reject(wiring, provider, instance)
        if isinstance(instance, BaseAsyncResource):
            resources.register(instance)
        if wiring.state_attr:
            setattr(app.state, wiring.state_attr, instance)
        instances.set(wiring.plugin_key, instance)
        providers.set(wiring.plugin_key, provider or NULL_PLUGIN_NAME)
        assembled.add(wiring.plugin_key)
    app.state.plugin_providers = providers
    app.state.plugin_instances = instances
    app.state.assembled_plugin_keys = assembled
    await _warm_locale_registry(app)
    _LOGGER.info("插件装配完成", keys=",".join(assembled), providers=providers)
    return providers


async def _warm_locale_registry(app: FastAPI) -> None:
    """预热语言清单进程内快照（同步解析路径依赖它；失败只告警并回退种子清单）。

    Args:
        app: 应用实例（已装配能力落 `app.state`）。
    """
    registry = getattr(app.state, "locale_registry", None)
    if registry is None:
        return
    try:
        await cast("BaseLocaleRegistry", registry).refresh()
    except Exception as exc:  # pragma: no cover - 预热失败不拒启（`resolve_locale` 回退种子清单），需注入故障才可达
        _LOGGER.warning("语言清单预热失败", error=repr(exc))


def _resolve_or_reject(wiring: PluginWiring, provider: str) -> object:
    """解析实现实例（未注册 / 版本不兼容 / 工厂异常统一拒启）。

    Args:
        wiring: 装配接线。
        provider: 配置选定的实现名（空串 → `null`）。

    Returns:
        object: 实现实例。

    Raises:
        PluginError: 解析失败。
    """
    name = provider or NULL_PLUGIN_NAME
    try:
        return resolve_plugin(wiring.plugin_key, provider, expected_version=wiring.port.contract_version)
    except PluginError:
        raise
    except Exception as exc:  # 工厂导入 / 实例化失败（含实现依赖缺失）
        _LOGGER.critical("插件实例化失败", plugin_key=wiring.plugin_key, provider=name, error=repr(exc))
        raise PluginError(f"插件实例化失败：{wiring.plugin_key} → {name}（{exc!r}）") from exc


async def _setup_or_reject(wiring: PluginWiring, provider: str, instance: object) -> None:
    """调用实现 `setup()`（存在时；失败拒启）。

    Args:
        wiring: 装配接线。
        provider: 配置选定的实现名（空串 → `null`）。
        instance: 实现实例。

    Raises:
        PluginError: `setup()` 抛错。
    """
    setup = getattr(instance, "setup", None)
    if not callable(setup):
        return
    try:
        await cast("Awaitable[None]", setup())
    except Exception as exc:
        name = provider or NULL_PLUGIN_NAME
        _LOGGER.critical("插件 setup 失败", plugin_key=wiring.plugin_key, provider=name, error=repr(exc))
        raise PluginError(f"插件 setup 失败：{wiring.plugin_key} → {name}（{exc!r}）") from exc


class MemoryCacheRegionFactory(BasePluginFactory[MemoryCacheRegion]):
    """通用内存缓存 Region 工厂（无 Redis 环境 / 测试用）。"""

    plugin_key: str = "cache"
    # 不声明 plugin_name：零参工厂避免被插件注册表自动收集（经 register_plugin 显式登记）

    def create(self, options: None = None) -> MemoryCacheRegion:
        """构造内存 Region。

        Args:
            options: 未使用（零参口径）。

        Returns:
            MemoryCacheRegion: 内存 Region 实例。
        """
        return MemoryCacheRegion(domain="generic")


class RedisCacheRegionFactory(BasePluginFactory[RedisCacheRegion]):
    """Redis 缓存 Region 工厂（连接串取 `settings.redis.url`，不建连）。"""

    plugin_key: str = "cache"
    plugin_name: str = "redis"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> RedisCacheRegion:
        """构造 Redis Region。

        Args:
            options: 未使用（零参口径）。

        Returns:
            RedisCacheRegion: Redis Region 实例。
        """
        return RedisCacheRegion(domain="generic", url=self._settings.redis.url)


class MemoryDistributedLockFactory(BasePluginFactory[MemoryDistributedLock]):
    """进程内分布式锁工厂（测试 / 单副本 / Redis 降级用）。"""

    plugin_key: str = "distributed_lock"
    # 不声明 plugin_name：零参工厂避免被插件注册表自动收集（经 register_plugin 显式登记）

    def create(self, options: None = None) -> MemoryDistributedLock:
        """构造进程内分布式锁。

        Args:
            options: 未使用（零参口径）。

        Returns:
            MemoryDistributedLock: 锁实例。
        """
        return MemoryDistributedLock()


class RedisDistributedLockFactory(BasePluginFactory[RedisDistributedLock]):
    """Redis 分布式锁工厂（连接串取 `settings.redis.url`，不建连）。"""

    plugin_key: str = "distributed_lock"
    plugin_name: str = "redis"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> RedisDistributedLock:
        """构造 Redis 分布式锁（异常内置降级 memory）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            RedisDistributedLock: 锁实例。
        """
        return RedisDistributedLock(url=self._settings.redis.url)


class MemoryRateLimiterFactory(BasePluginFactory[MemoryRateLimiter]):
    """进程内限流工厂（无 Redis 环境 / 测试用）。"""

    plugin_key: str = "rate_limiter"
    # 不声明 plugin_name：零参工厂避免被插件注册表自动收集（经 register_plugin 显式登记）

    def create(self, options: None = None) -> MemoryRateLimiter:
        """构造进程内限流器。

        Args:
            options: 未使用（零参口径）。

        Returns:
            MemoryRateLimiter: 限流器实例。
        """
        return MemoryRateLimiter()


class RedisRateLimiterFactory(BasePluginFactory[RedisRateLimiter]):
    """Redis 限流工厂（连接串取 `settings.redis.url`，解析 `[metrics].provider` 注入，不建连）。"""

    plugin_key: str = "rate_limiter"
    plugin_name: str = "redis"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（取 `[redis].url` 与 `[metrics].provider`）。
        """
        self._settings = settings

    def create(self, options: None = None) -> RedisRateLimiter:
        """构造 Redis 限流器（异常内置降级 memory；注入指标器）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            RedisRateLimiter: 限流器实例。
        """
        _ = options
        metrics = cast(
            "BaseMetrics",
            resolve_plugin(
                "metrics",
                self._settings.metrics.provider,
                expected_version=BaseMetrics.contract_version,
            ),
        )
        return RedisRateLimiter(url=self._settings.redis.url, metrics=metrics)


class MemorySessionStoreFactory(BasePluginFactory[MemorySessionStore]):
    """进程内会话存储工厂（测试 / 无 Redis 降级用）。"""

    plugin_key: str = "session_store"
    # 不声明 plugin_name：零参工厂避免被插件注册表自动收集（经 register_plugin 显式登记）

    def create(self, options: None = None) -> MemorySessionStore:
        """构造进程内会话存储。

        Args:
            options: 未使用（零参口径）。

        Returns:
            MemorySessionStore: 会话存储实例。
        """
        return MemorySessionStore()


class RedisSessionStoreFactory(BasePluginFactory[RedisSessionStore]):
    """Redis 会话标记工厂（连接串取 `settings.redis.url`，不建连）。"""

    plugin_key: str = "session_store"
    plugin_name: str = "redis"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> RedisSessionStore:
        """构造 Redis 会话存储。

        Args:
            options: 未使用（零参口径）。

        Returns:
            RedisSessionStore: 会话存储实例。
        """
        return RedisSessionStore(url=self._settings.redis.url)


class MemoryIdpStateStoreFactory(BasePluginFactory[MemoryIdpStateStore]):
    """进程内流程状态存储工厂（测试 / 无 Redis 降级用）。"""

    plugin_key: str = "idp_state_store"
    # 不声明 plugin_name：零参工厂避免被插件注册表自动收集（经 register_plugin 显式登记）

    def create(self, options: None = None) -> MemoryIdpStateStore:
        """构造进程内流程状态存储。

        Args:
            options: 未使用（零参口径）。

        Returns:
            MemoryIdpStateStore: 流程状态存储实例。
        """
        return MemoryIdpStateStore()


class RedisIdpStateStoreFactory(BasePluginFactory[RedisIdpStateStore]):
    """Redis 流程状态存储工厂（连接串取 `settings.redis.url`，不建连）。"""

    plugin_key: str = "idp_state_store"
    plugin_name: str = "redis"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> RedisIdpStateStore:
        """构造 Redis 流程状态存储。

        Args:
            options: 未使用（零参口径）。

        Returns:
            RedisIdpStateStore: 流程状态存储实例。
        """
        return RedisIdpStateStore(url=self._settings.redis.url)


class MemoryDictCacheRegionFactory(BasePluginFactory[MemoryDictCacheRegion]):
    """字典域内存缓存工厂（L1 双分区 + 进程内版本）。"""

    plugin_key: str = "dict_cache_region"
    # 不声明 plugin_name：零参工厂避免被插件注册表自动收集（经 register_plugin 显式登记）

    def create(self, options: None = None) -> MemoryDictCacheRegion:
        """构造字典域内存缓存。

        Args:
            options: 未使用（零参口径）。

        Returns:
            MemoryDictCacheRegion: 字典域内存缓存实例。
        """
        return MemoryDictCacheRegion()


class RedisDictCacheRegionFactory(BasePluginFactory[RedisDictCacheRegion]):
    """字典域 Redis 缓存工厂（Redis 共享层 + 进程内 L1）。"""

    plugin_key: str = "dict_cache_region"
    plugin_name: str = "redis"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> RedisDictCacheRegion:
        """构造字典域 Redis 缓存。

        Args:
            options: 未使用（零参口径）。

        Returns:
            RedisDictCacheRegion: 字典域 Redis 缓存实例。
        """
        return RedisDictCacheRegion(url=self._settings.redis.url)


class RoutedDataSourceFactory(BasePluginFactory[RoutedDataSource]):
    """字典统一出口取数工厂（02_09）：按登记路由到平台内建数据源 + 缓存。"""

    plugin_key: str = "data_source"
    plugin_name: str = "routed"

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例（取已装配 `dict_cache_region`）。
        """
        self._app = app

    def create(self, options: None = None) -> RoutedDataSource:
        """构造统一出口取数实例。

        Args:
            options: 未使用（零参口径）。

        Returns:
            RoutedDataSource: 取数实例。
        """
        cache = cast("DictCacheRegion | None", getattr(self._app.state, "dict_cache_region", None))
        return RoutedDataSource(build_data_source_outlet(), cache)


class HttpDataSourceFactory(BasePluginFactory[HttpDataSource]):
    """字典跨服务取数工厂（06_02）：注入服务间调用客户端（读平台服务字典接口）。"""

    plugin_key: str = "data_source"
    plugin_name: str = "http"

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例（取配置以解析服务间调用客户端）。
        """
        self._app = app

    def create(self, options: None = None) -> HttpDataSource:
        """构造跨服务取数实例。

        Args:
            options: 未使用（零参口径）。

        Returns:
            HttpDataSource: 取数实例。
        """
        return HttpDataSource(client=_resolve_service_client(self._app))


class HttpDictTranslatorFactory(BasePluginFactory[HttpDictTranslator]):
    """字典跨服务翻译工厂（06_02）：注入服务间调用客户端与已装配字典缓存域。"""

    plugin_key: str = "dict_translator"
    plugin_name: str = "http"

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例（取服务间调用客户端与 `dict_cache_region`）。
        """
        self._app = app

    def create(self, options: None = None) -> HttpDictTranslator:
        """构造跨服务翻译实例。

        Args:
            options: 未使用（零参口径）。

        Returns:
            HttpDictTranslator: 翻译实例。
        """
        cache = cast("DictCacheRegion | None", getattr(self._app.state, "dict_cache_region", None))
        return HttpDictTranslator(client=_resolve_service_client(self._app), cache=cache)


def _resolve_service_client(app: FastAPI) -> BaseServiceClient:
    """解析已装配的服务间调用客户端（跨服务读出口依赖）。

    Args:
        app: 应用实例（取装配配置）。

    Returns:
        BaseServiceClient: 服务间调用客户端。
    """
    settings = cast("Settings", app.state.settings)
    return cast(
        "BaseServiceClient",
        resolve_plugin(
            "service_client",
            settings.service_client.provider,
            expected_version=BaseServiceClient.contract_version,
        ),
    )


def _resolve_cache_region(app: FastAPI) -> CacheRegion | None:
    """解析已装配的缓存域（模块门禁状态缓存；不可用返回 None）。

    Args:
        app: 应用实例（取装配配置）。

    Returns:
        CacheRegion | None: 缓存域。
    """
    settings = cast("Settings", app.state.settings)
    try:
        return cast(
            "CacheRegion",
            resolve_plugin("cache", settings.cache.provider, expected_version=CacheRegion.contract_version),
        )
    except Exception:  # 缓存为可降级依赖：解析失败按不缓存处理
        return None


class RoutedDictTranslatorFactory(BasePluginFactory[RoutedDictTranslator]):
    """字典统一出口翻译工厂（02_09）：与取数共用同一份字典缓存域。"""

    plugin_key: str = "dict_translator"
    plugin_name: str = "routed"

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例（取已装配 `dict_cache_region`）。
        """
        self._app = app

    def create(self, options: None = None) -> RoutedDictTranslator:
        """构造统一出口翻译实例。

        Args:
            options: 未使用（零参口径）。

        Returns:
            RoutedDictTranslator: 翻译实例。
        """
        cache = cast("DictCacheRegion | None", getattr(self._app.state, "dict_cache_region", None))
        return RoutedDictTranslator(build_data_source_outlet(), cache)


class SqlQuerySchemeStoreFactory(BasePluginFactory[SqlQuerySchemeStore]):
    """查询方案真实存储工厂（租户库落库）。"""

    plugin_key: str = "query_scheme_store"
    plugin_name: str = "sql"

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例（取 `engine_registry`）。
        """
        self._app = app

    def create(self, options: None = None) -> SqlQuerySchemeStore:
        """构造查询方案存储。

        Args:
            options: 未使用（零参口径）。

        Returns:
            SqlQuerySchemeStore: 存储实例。
        """
        engines = cast("EngineRegistry", self._app.state.engine_registry)
        return SqlQuerySchemeStore(engines=engines)


class LocalFieldTypeRegistryFactory(BasePluginFactory[LocalFieldTypeRegistry]):
    """字段类型真实注册表工厂（内建类型随构造注册）。"""

    plugin_key: str = "field_type_registry"
    # 不声明 plugin_name：零参工厂避免被插件注册表自动收集（经 register_plugin 显式登记）

    def create(self, options: None = None) -> LocalFieldTypeRegistry:
        """构造字段类型注册表。

        Args:
            options: 未使用（零参口径）。

        Returns:
            LocalFieldTypeRegistry: 注册表实例。
        """
        return LocalFieldTypeRegistry()


class LocalOptionSetRegistryFactory(BasePluginFactory[LocalOptionSetRegistry]):
    """选项集真实注册表工厂（平台清单 + 产品清单，均为装载期声明）。"""

    plugin_key: str = "option_set_registry"
    # 不声明 plugin_name：零参工厂避免被插件注册表自动收集（经 register_plugin 显式登记）

    def __init__(self, app: FastAPI | None = None) -> None:
        """初始化。

        Args:
            app: 应用实例（取平台 / 产品选项集）；缺省为空清单，供单测零参构造。
        """
        self._app = app

    def create(self, options: None = None) -> LocalOptionSetRegistry:
        """构造选项集注册表。

        Args:
            options: 未使用（零参口径）。

        Returns:
            LocalOptionSetRegistry: 注册表实例（平台清单 + 产品清单）。
        """
        if self._app is None:
            return LocalOptionSetRegistry()
        return LocalOptionSetRegistry(
            builtin=self._app.state.platform_option_sets,
            injected=self._app.state.product_option_sets,
        )


class LocalQueryProviderRegistryFactory(BasePluginFactory[LocalQueryProviderRegistry]):
    """查询提供者真实注册表工厂（注册字典域内建示例提供者）。"""

    plugin_key: str = "query_provider_registry"
    plugin_name: str = "local"

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例（取 `engine_registry`）。
        """
        self._app = app

    def create(self, options: None = None) -> LocalQueryProviderRegistry:
        """构造查询提供者注册表并注册内建提供者。

        Args:
            options: 未使用（零参口径）。

        Returns:
            LocalQueryProviderRegistry: 注册表实例。
        """
        cache = cast("DictCacheRegion | None", getattr(self._app.state, "dict_cache_region", None))
        registry = LocalQueryProviderRegistry()
        registry.register(BuiltinDictQueryProvider(source=RoutedDataSource(build_data_source_outlet(), cache)))
        return registry
