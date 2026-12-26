"""core 装配接线（Kiwi 2610）：平台插件登记矩阵、各工厂配置驱动构造、装配流程拒绝分支。

为什么这个模块要按局部组件应用壳写：`assembly` 不是纯单元模块——一半以上的工厂在 `create()`
里读 `app.state`（引擎注册表 / 配置 / 语言清单 / 缓存域 / 服务间客户端），另有拒绝分支只在
「依赖缺失 / 配置不全 / 实现不配对 / 注册表解析失败」时可达。用例经 `LocalComponentAppMixin`
惰性取得按生产同构测试库构造的局部组件应用壳（真实引擎注册表 / 配置 / 资源表），验证
「槽位缺失 / 装配失败」等防御分支时另用最小状态替身；不写任何共享装配态槽位。

覆盖口径（逐条对应工厂的 `create()` 分支）：memory/redis 两态、worker_id 开/关、
local/minio 两态与三条配对拒绝、print_template 非 builtin 的解析、装配流程的
「Redis 必选无 provider / 解析失败包装 / setup 失败包装 / 分批累计与已装配跳过 / 缺分区回落」。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI, Request

from bms_core.audit.db_capturer import DbAuditCapturer
from bms_core.boundary.table import TableOwnershipGuard
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.cache.redis import RedisCacheRegion
from bms_core.captcha.default import DefaultCaptcha
from bms_core.circuit.in_process import InProcessCircuitBreakerFactory
from bms_core.config.cache import MemoryConfigCacheRegion, RedisConfigCacheRegion
from bms_core.config.http import HttpConfigSource
from bms_core.config.sql import SqlConfigSource
from bms_core.consistency.redis import RedisConsistencyBarrier
from bms_core.core import assembly as assembly_module
from bms_core.core.assembly import (
    AUDIT_CAPTURER_DEFAULT,
    BASE_PLUGIN_KEYS,
    MSG_INSTANCE_STRATEGY_OPTION,
    MSG_NAMESPACE_OPTION,
    PLUGIN_WIRINGS,
    BuiltinPrintTemplateProviderFactory,
    DbTranslatorFactory,
    DefaultCaptchaFactory,
    DefaultMaskerFactory,
    DefaultPasswordPolicyFactory,
    Dm8BackupExecutorFactory,
    HealthCheckRegistryFactory,
    HttpConfigSourceFactory,
    HttpDataSourceFactory,
    HttpDictTranslatorFactory,
    HttpNotificationPreferenceStoreFactory,
    HttpNotifierFactory,
    HttpServiceClientFactory,
    LocalBackupExecutorFactory,
    LocalFieldTypeRegistryFactory,
    LocalMultipartUploadFactory,
    LocalObjectStorageFactory,
    LocalOptionSetRegistryFactory,
    LocalQueryProviderRegistryFactory,
    MarkerEdgeTrustFactory,
    MemoryCacheRegionFactory,
    MemoryConfigCacheRegionFactory,
    MemoryDictCacheRegionFactory,
    MemoryDistributedLockFactory,
    MemoryI18nCacheRegionFactory,
    MemoryIdpStateStoreFactory,
    MemoryRateLimiterFactory,
    MemorySessionStoreFactory,
    MinioMultipartUploadFactory,
    MinioObjectStorageFactory,
    MsgEventConsumerGroupFactory,
    MsgEventPublisherFactory,
    MsgOutboxDispatcherFactory,
    MsgServiceClientFactory,
    MysqlBackupExecutorFactory,
    OpenpyxlExporterFactory,
    OpenpyxlImporterFactory,
    PlaceholderMaskerFactory,
    PollOutboxDispatcherFactory,
    PostgresBackupExecutorFactory,
    PrometheusMetricsFactory,
    RedisCacheRegionFactory,
    RedisConfigCacheRegionFactory,
    RedisConsistencyBarrierFactory,
    RedisDictCacheRegionFactory,
    RedisDistributedLockFactory,
    RedisI18nCacheRegionFactory,
    RedisIdempotencyStoreFactory,
    RedisIdpStateStoreFactory,
    RedisRateLimiterFactory,
    RedisRedisClientFactory,
    RedisSessionStoreFactory,
    RemoteTenantModuleGateFactory,
    RoutedDataSourceFactory,
    RoutedDictTranslatorFactory,
    SqlConfigSourceFactory,
    SqlLocaleRegistryFactory,
    SqlOutboxStoreFactory,
    SqlPreferenceStoreFactory,
    SqlQuerySchemeStoreFactory,
    StoragePrintExporterFactory,
    TableOwnershipGuardFactory,
    WorkerIdNullFactory,
    WorkerIdRegistryFactory,
    assemble_base_plugins,
    assemble_plugins,
    msg_base_url,
    msg_instance_policy,
    msg_namespace,
    register_platform_plugins,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError, PluginError
from bms_core.core.plugin import NULL_PLUGIN_NAME, BasePluggable, default_plugin_registry
from bms_core.core.resources import ResourceManager
from bms_core.dict.cache import MemoryDictCacheRegion, RedisDictCacheRegion
from bms_core.dict.http import HttpDataSource, HttpDictTranslator
from bms_core.dict.outlet import RoutedDataSource, RoutedDictTranslator
from bms_core.edge.marker import MarkerEdgeTrust
from bms_core.events.msg_consumer import MsgEventConsumerGroup
from bms_core.fallback.matrix import MatrixFallbackFactory
from bms_core.fieldtype.local import LocalFieldTypeRegistry
from bms_core.health.registry import HealthCheckRegistry
from bms_core.i18n.cache import MemoryI18nCacheRegion, RedisI18nCacheRegion
from bms_core.i18n.db import DbTranslator
from bms_core.i18n.registry_sql import SqlLocaleRegistry
from bms_core.idempotency.redis import RedisIdempotencyStore
from bms_core.idp.state.memory import MemoryIdpStateStore
from bms_core.idp.state.redis import RedisIdpStateStore
from bms_core.listing.store import SqlQuerySchemeStore
from bms_core.lock.memory import MemoryDistributedLock
from bms_core.lock.redis import RedisDistributedLock
from bms_core.masking.default import DefaultMasker
from bms_core.masking.null import NullMasker
from bms_core.metrics.prometheus import PrometheusMetrics
from bms_core.msgclient.adapter.event_publisher import MsgEventPublisher
from bms_core.msgclient.adapter.service_client import MsgServiceClient
from bms_core.msgclient.instances import InstanceStrategy, InstanceUnavailable
from bms_core.notification.preference_http import HttpNotificationPreferenceStore
from bms_core.notify.http import HttpNotifier
from bms_core.optionset.local import LocalOptionSetRegistry
from bms_core.outbox.dispatcher import MsgOutboxDispatcher, PollOutboxDispatcher
from bms_core.outbox.store import SqlOutboxStore
from bms_core.password.default import DefaultPasswordPolicy
from bms_core.preference.sql import SqlPreferenceStore
from bms_core.print.exporter import StoragePrintExporter
from bms_core.print.templates import BuiltinPrintTemplateProvider
from bms_core.query.local import LocalQueryProviderRegistry
from bms_core.ratelimit.memory import MemoryRateLimiter
from bms_core.ratelimit.redis import RedisRateLimiter
from bms_core.redis.redis import RedisRedisClient
from bms_core.servicecall.base import (
    SERVICE_CLIENT_OPTION_ATTACH_TOKEN,
    SERVICE_CLIENT_OPTION_BASE_URL,
)
from bms_core.servicecall.http import HttpServiceClient
from bms_core.session.memory import MemorySessionStore
from bms_core.session.redis import RedisSessionStore
from bms_core.sharding.base import get_sharding_router
from bms_core.sharding.monthly import MonthlyShardingRouter
from bms_core.sharding.null import NullShardingRouter
from bms_core.storage.base import STORAGE_BUCKET
from bms_core.storage.local import DEFAULT_ROOT, LocalObjectStorage
from bms_core.storage.minio import MinioObjectStorage
from bms_core.storage.multipart_local import LocalMultipartUpload
from bms_core.storage.multipart_minio import MinioMultipartUpload
from bms_core.tenant_module.remote import RemoteTenantModuleGate
from bms_core.testing.case import UnitCase
from bms_core.transfer.openpyxl import OpenpyxlImporter
from bms_core.transfer.openpyxl_exporter import OpenpyxlExporter
from bms_core.workerid.null import NullWorkerIdRegistry
from bms_core.workerid.redis import RedisWorkerIdRegistry
from tests_support.component_app import LocalComponentAppMixin, build_local_component_app

pytestmark = pytest.mark.kiwi_id(2610)

PLATFORM_KEY = "platform"
"""局部组件应用壳的服务键（服务目录首个，能力槽位最全）。"""

IDENTITY_KEY = "identity"
"""换应用重建注册表归属时使用的第二个局部组件服务键。"""

MINIO_MODULE = "minio"
"""MinIO SDK 模块名（依赖缺失分支要按名拦截导入）。"""


def _deny_minio_import(real: Callable[..., Any]) -> Callable[..., Any]:
    """构造「只拦 minio」的导入函数（其余模块原样转发真实实现）。

    Args:
        real: 真实的 `import_module`。

    Returns:
        Callable[..., Any]: 拦截版导入函数。
    """

    def _import(name: str, package: str | None = None) -> Any:
        """按名拦截 minio 导入。

        Args:
            name: 模块名。
            package: 相对导入的包名。

        Returns:
            Any: 真实导入结果。

        Raises:
            ModuleNotFoundError: 目标为 minio 时恒抛（模拟未装 SDK）。
        """
        if name == MINIO_MODULE:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return real(name, package)

    return _import


class _RefreshingLocaleRegistry:
    """语言清单注册表替身（记录 `refresh` 是否被调用）。"""

    def __init__(self) -> None:
        self.refreshed = False

    async def refresh(self) -> None:
        """记录预热调用。"""
        self.refreshed = True


def _state_app(**slots: object) -> FastAPI:
    """构造「槽位最小」的状态替身（只用于验证槽位缺失 / 装配失败分支）。

    真实运行里该槽位必有（或该能力不装配）；这里把「缺失」这一防御分支显式造出来，
    不触碰任何装配态应用的槽位，也不进入任何服务应用的生命周期。

    Args:
        **slots: 需要预置的 `app.state` 槽位。

    Returns:
        FastAPI: 类型化的状态替身（仅承载 `state`）。
    """
    return cast("FastAPI", SimpleNamespace(state=SimpleNamespace(**slots)))


class AssemblyCase(LocalComponentAppMixin, UnitCase):
    """装配接线用例基类：统一取局部组件应用壳与其配置对象。"""

    _other_app: Any = None

    @property
    def platform(self) -> FastAPI:
        """局部组件平台应用。

        Returns:
            FastAPI: 局部组件应用壳（真实引擎注册表 / 配置 / 资源表）。
        """
        return cast("FastAPI", self.app)

    @property
    def other_app(self) -> FastAPI:
        """另一个局部组件服务应用（用于验证注册表按应用重建归属）。

        注意不能命名为 `identity`：那是测试基类的身份声明字段，覆盖后会破坏基类生命周期。

        Returns:
            FastAPI: 局部组件的第二个服务应用（身份服务键）。
        """
        if self._other_app is None:
            self._other_app = build_local_component_app(service_key=IDENTITY_KEY)
        return cast("FastAPI", self._other_app)

    async def cleanup_layer(self) -> None:
        """先释放第二个局部组件应用，再交给局部组件基类清理。"""
        other = self._other_app
        if other is not None:
            self._other_app = None
            await other.aclose()
        await super().cleanup_layer()

    def slot(self, name: str) -> Any:
        """取平台应用的状态槽位值（装配期写入的实例）。

        Args:
            name: 槽位名（如 `engine_registry`）。

        Returns:
            Any: 槽位值。
        """
        return getattr(cast("Any", self.platform.state), name)

    @property
    def cfg(self) -> Settings:
        """平台应用装配期固化的配置对象（运行期读到的就是它）。

        Returns:
            Settings: 该应用的配置实例。
        """
        return cast("Settings", self.slot("settings"))

    @property
    def registry_resources(self) -> ResourceManager:
        """平台应用的异步资源登记表（登记工厂按原样持有，不另造）。

        Returns:
            ResourceManager: 装配期创建的资源表。
        """
        return cast("ResourceManager", self.slot("resources"))

    def register_platform(self) -> None:
        """以平台应用为归属登记平台插件（并建快照，回到「已构建 + 归属本应用」稳态）。"""
        register_platform_plugins(self.cfg, self.platform, self.registry_resources)
        default_plugin_registry().snapshot()


class TestWiringDeclaration(AssemblyCase):
    """能力接线清单自洽：键唯一、端口合法、配置分区存在、状态槽位不重名。"""

    async def test_wirings_are_self_consistent(self) -> None:
        """接线清单与配置 / 端口 / 槽位三处对齐，基础能力清单是接线子集。"""
        cfg = self.cfg
        keys = ConcurrentStableList(wiring.plugin_key for wiring in PLUGIN_WIRINGS)
        assert len(keys) == len(set(keys)), "同一能力键在接线清单里重复"
        slots = ConcurrentStableList(wiring.state_attr for wiring in PLUGIN_WIRINGS if wiring.state_attr)
        assert len(slots) == len(set(slots)), "同一 app.state 槽位被两个能力占用"
        for wiring in PLUGIN_WIRINGS:
            assert issubclass(wiring.port, BasePluggable), f"{wiring.plugin_key} 端口不在可插拔基类体系"
            assert getattr(cfg, wiring.settings_section, None) is not None, (
                f"{wiring.plugin_key} 的配置分区 {wiring.settings_section} 不在 Settings"
            )
        assert set(BASE_PLUGIN_KEYS) <= set(keys)
        assert DbAuditCapturer.plugin_name == AUDIT_CAPTURER_DEFAULT


class TestPlatformRegistration(AssemblyCase):
    """平台插件登记：矩阵一致、同应用幂等、换应用重建归属且不重名。"""

    async def test_registration_matrix_matches_factories(self) -> None:
        """每个 (能力键, 实现名) 登记的工厂自报键名一致，且覆盖全部平台内建实现。"""
        self.register_platform()
        snapshot = default_plugin_registry().snapshot()
        expected = ConcurrentStableDict[tuple[str, str], type[Any]](
            {
                ("masking", NULL_PLUGIN_NAME): PlaceholderMaskerFactory,
                ("masking", "default"): DefaultMaskerFactory,
                ("importer", "openpyxl"): OpenpyxlImporterFactory,
                ("exporter", "openpyxl"): OpenpyxlExporterFactory,
                ("print_template", "builtin"): BuiltinPrintTemplateProviderFactory,
                ("print_exporter", "reportlab"): StoragePrintExporterFactory,
                ("health_check_registry", "local"): HealthCheckRegistryFactory,
                ("object_storage", "local"): LocalObjectStorageFactory,
                ("object_storage", "minio"): MinioObjectStorageFactory,
                ("backup_executor", "local"): LocalBackupExecutorFactory,
                ("backup_executor", "mysql"): MysqlBackupExecutorFactory,
                ("backup_executor", "postgres"): PostgresBackupExecutorFactory,
                ("backup_executor", "dm8"): Dm8BackupExecutorFactory,
                ("multipart_upload", "local"): LocalMultipartUploadFactory,
                ("multipart_upload", "minio"): MinioMultipartUploadFactory,
                ("redis_client", "redis"): RedisRedisClientFactory,
                ("worker_id_registry", "redis"): WorkerIdRegistryFactory,
                ("worker_id_registry", NULL_PLUGIN_NAME): WorkerIdNullFactory,
                ("cache", "memory"): MemoryCacheRegionFactory,
                ("cache", "redis"): RedisCacheRegionFactory,
                ("rate_limiter", "memory"): MemoryRateLimiterFactory,
                ("rate_limiter", "redis"): RedisRateLimiterFactory,
                ("circuit_breaker", "in_process"): InProcessCircuitBreakerFactory,
                ("fallback", "matrix"): MatrixFallbackFactory,
                ("distributed_lock", "memory"): MemoryDistributedLockFactory,
                ("distributed_lock", "redis"): RedisDistributedLockFactory,
                ("session_store", "memory"): MemorySessionStoreFactory,
                ("session_store", "redis"): RedisSessionStoreFactory,
                ("dict_cache_region", "memory"): MemoryDictCacheRegionFactory,
                ("dict_cache_region", "redis"): RedisDictCacheRegionFactory,
                ("data_source", "routed"): RoutedDataSourceFactory,
                ("dict_translator", "routed"): RoutedDictTranslatorFactory,
                ("data_source", "http"): HttpDataSourceFactory,
                ("dict_translator", "http"): HttpDictTranslatorFactory,
                ("config_cache_region", "memory"): MemoryConfigCacheRegionFactory,
                ("config_cache_region", "redis"): RedisConfigCacheRegionFactory,
                ("i18n_cache_region", "memory"): MemoryI18nCacheRegionFactory,
                ("i18n_cache_region", "redis"): RedisI18nCacheRegionFactory,
                ("locale_registry", "sql"): SqlLocaleRegistryFactory,
                ("preference", "sql"): SqlPreferenceStoreFactory,
                ("notification_preference", "http"): HttpNotificationPreferenceStoreFactory,
                ("notifier", "http"): HttpNotifierFactory,
                ("translator", "db"): DbTranslatorFactory,
                ("config_source", "sql"): SqlConfigSourceFactory,
                ("config_source", "http"): HttpConfigSourceFactory,
                ("query_scheme_store", "sql"): SqlQuerySchemeStoreFactory,
                ("field_type_registry", "local"): LocalFieldTypeRegistryFactory,
                ("option_set_registry", "local"): LocalOptionSetRegistryFactory,
                ("query_provider_registry", "local"): LocalQueryProviderRegistryFactory,
                ("edge", "marker"): MarkerEdgeTrustFactory,
                ("data_ownership_guard", "table"): TableOwnershipGuardFactory,
                ("service_client", "http"): HttpServiceClientFactory,
                ("tenant_module", "remote"): RemoteTenantModuleGateFactory,
                ("event_consumer", "msg"): MsgEventConsumerGroupFactory,
                ("event", "msg"): MsgEventPublisherFactory,
                ("outbox_store", "sql"): SqlOutboxStoreFactory,
                ("outbox_dispatcher", "poll"): PollOutboxDispatcherFactory,
                ("outbox_dispatcher", "msg"): MsgOutboxDispatcherFactory,
                ("idempotency", "redis"): RedisIdempotencyStoreFactory,
                ("consistency_barrier", "redis"): RedisConsistencyBarrierFactory,
                ("metrics", "prometheus"): PrometheusMetricsFactory,
            }
        )
        for (key, name), factory_cls in expected.items():
            bucket = snapshot.get(key)
            assert bucket is not None, f"能力键 {key} 未登记"
            factory = cast("Any", bucket.get(name))
            assert isinstance(factory, factory_cls), f"{key}:{name} 登记的不是 {factory_cls.__name__}"
            assert factory.plugin_key == key
            assert factory.plugin_name in (name, "")

    async def test_registration_is_idempotent_for_same_app(self) -> None:
        """同一应用重复登记不重建快照（归属一致即跳过）。"""
        self.register_platform()
        registry = default_plugin_registry()
        before = registry.snapshot()
        register_platform_plugins(self.cfg, self.platform, self.registry_resources)
        assert registry.snapshot() is before

    async def test_registration_rebuilds_when_registry_unbuilt(self) -> None:
        """注册表被复位（未构建）时按当前应用重新登记并绑定归属。"""
        platform = self.platform
        cfg = self.cfg
        resources = self.registry_resources
        registry = default_plugin_registry()
        registry.reset()
        assert registry.is_built is False
        register_platform_plugins(cfg, platform, resources)
        assert registry.owned_by(platform) is True
        assert registry.is_built is False, "登记本身不应触发构建（构建由装配流程显式调用）"
        rebuilt = registry.snapshot()
        locale_bucket = cast("Any", rebuilt.get("locale_registry"))
        assert locale_bucket is not None and locale_bucket.get("sql") is not None

    async def test_registration_rebinds_owner_without_renames(self) -> None:
        """换应用登记：归属迁到新应用，键名集合不变（同键同名替换，不产生重名）。"""
        self.register_platform()
        registry = default_plugin_registry()
        before = ConcurrentStableSet((key, name) for key, name, _ in registry._explicit)
        other_cfg = cast("Settings", cast("Any", self.other_app.state).settings)
        other_resources = cast("ResourceManager", cast("Any", self.other_app.state).resources)
        try:
            register_platform_plugins(other_cfg, self.other_app, other_resources)
            assert registry.owned_by(self.other_app) is True
            assert registry.owned_by(self.platform) is False
            after = ConcurrentStableSet((key, name) for key, name, _ in registry._explicit)
            assert after == before
        finally:
            self.register_platform()


class TestStorageFactories(AssemblyCase):
    """存储与分片：local/minio 两态、根目录配置、三条依赖与配对拒绝。"""

    async def test_local_object_storage_root_follows_options(self) -> None:
        """根目录取 `[storage].options.root`，缺配置回落内置缺省根。"""
        cfg = self.cfg
        root = self.workdir / "objects"
        self.monkeypatch.setitem(cfg.storage.options, "root", str(root))
        built = LocalObjectStorageFactory(cfg).create()
        assert isinstance(built, LocalObjectStorage)
        assert built._root == root
        self.monkeypatch.delitem(cfg.storage.options, "root", raising=False)
        fallback = LocalObjectStorageFactory(cfg).create()
        assert isinstance(fallback, LocalObjectStorage)
        assert fallback._root == Path(DEFAULT_ROOT)

    async def test_minio_object_storage_rejects_missing_sdk(self) -> None:
        """SDK 未安装即拒启（提示安装 extras，不静默回落本地实现）。"""
        self.monkeypatch.setattr(assembly_module, "import_module", _deny_minio_import(assembly_module.import_module))
        with pytest.raises(PluginError, match="minio 实现依赖未安装"):
            MinioObjectStorageFactory(self.cfg).create()

    async def test_minio_object_storage_requires_endpoint_and_credentials(self) -> None:
        """端点 / 凭据三者缺一即拒启（密钥只经环境变量注入）。"""
        cfg = self.cfg
        for field in ("endpoint", "access_key", "secret_key"):
            self.monkeypatch.setattr(cfg.minio, field, "")
        with pytest.raises(PluginError, match="minio 实现缺少端点 / 凭据配置"):
            MinioObjectStorageFactory(cfg).create()

    async def test_minio_object_storage_builds_with_bucket_and_default(self) -> None:
        """配置齐备时构造 MinIO 实现：桶名取配置，缺配置回落内置桶（不建连）。"""
        cfg = self.cfg
        self.monkeypatch.setattr(cfg.minio, "endpoint", "minio.internal:9000")
        self.monkeypatch.setattr(cfg.minio, "access_key", "test-access")
        self.monkeypatch.setattr(cfg.minio, "secret_key", "test-secret")
        self.monkeypatch.setattr(cfg.minio, "secure", True)
        self.monkeypatch.setitem(cfg.storage.options, "bucket", "objects-test")
        built = MinioObjectStorageFactory(cfg).create()
        assert isinstance(built, MinioObjectStorage)
        assert built._bucket == "objects-test"
        assert built._secure is True
        self.monkeypatch.delitem(cfg.storage.options, "bucket", raising=False)
        fallback = MinioObjectStorageFactory(cfg).create()
        assert isinstance(fallback, MinioObjectStorage)
        assert fallback._bucket == STORAGE_BUCKET

    async def test_local_multipart_rejects_minio_storage(self) -> None:
        """本地分片只配本地存储：`storage=minio` 直接拒启。"""
        self.monkeypatch.setattr(self.cfg.storage, "provider", "minio")
        with pytest.raises(PluginError, match="分片实现与存储实现不配对"):
            LocalMultipartUploadFactory(self.cfg).create()

    async def test_local_multipart_builds_with_root_and_default(self) -> None:
        """本地分片构造：根目录与分片参数取配置，缺配置回落内置根。"""
        cfg = self.cfg
        root = self.workdir / "uploads"
        self.monkeypatch.setattr(cfg.storage, "provider", "local")
        self.monkeypatch.setitem(cfg.storage.options, "root", str(root))
        built = LocalMultipartUploadFactory(cfg).create()
        assert isinstance(built, LocalMultipartUpload)
        assert built._storage._root == root
        self.monkeypatch.delitem(cfg.storage.options, "root", raising=False)
        fallback = LocalMultipartUploadFactory(cfg).create()
        assert isinstance(fallback, LocalMultipartUpload)
        assert fallback._storage._root == Path(DEFAULT_ROOT)

    async def test_minio_multipart_rejects_sdk_missing_and_local_storage(self) -> None:
        """MinIO 分片：SDK 缺失先拒，其次拒绝与本地存储配对。"""
        cfg = self.cfg
        real = assembly_module.import_module
        self.monkeypatch.setattr(assembly_module, "import_module", _deny_minio_import(real))
        with pytest.raises(PluginError, match="minio 实现依赖未安装"):
            MinioMultipartUploadFactory(cfg).create()
        self.monkeypatch.setattr(assembly_module, "import_module", real)
        self.monkeypatch.setattr(cfg.storage, "provider", "local")
        with pytest.raises(PluginError, match="分片实现与存储实现不配对"):
            MinioMultipartUploadFactory(cfg).create()

    async def test_minio_multipart_requires_credentials_and_builds(self) -> None:
        """凭据不全拒启；齐备时构造 MinIO 分片实现（桶名取配置）。"""
        cfg = self.cfg
        self.monkeypatch.setattr(cfg.storage, "provider", "minio")
        for field in ("endpoint", "access_key", "secret_key"):
            self.monkeypatch.setattr(cfg.minio, field, "")
        with pytest.raises(PluginError, match="minio 实现缺少端点 / 凭据配置"):
            MinioMultipartUploadFactory(cfg).create()
        self.monkeypatch.setattr(cfg.minio, "endpoint", "minio.internal:9000")
        self.monkeypatch.setattr(cfg.minio, "access_key", "test-access")
        self.monkeypatch.setattr(cfg.minio, "secret_key", "test-secret")
        self.monkeypatch.setitem(cfg.storage.options, "bucket", "objects-test")
        built = MinioMultipartUploadFactory(cfg).create()
        assert isinstance(built, MinioMultipartUpload)
        assert built._bucket == "objects-test"


class TestPrintFactories(AssemblyCase):
    """打印：内置模板来源与「非 builtin 必须已登记」的解析口径。"""

    async def test_builtin_template_provider_is_constructible(self) -> None:
        """内置模板来源零参可构造。"""
        assert isinstance(BuiltinPrintTemplateProviderFactory().create(), BuiltinPrintTemplateProvider)

    async def test_print_exporter_uses_builtin_template(self) -> None:
        """`print_template.provider=builtin` 时导出器持有内置来源与对象存储。"""
        self.monkeypatch.setattr(self.cfg.print_template, "provider", "builtin")
        built = StoragePrintExporterFactory(self.cfg).create()
        assert isinstance(built, StoragePrintExporter)
        assert isinstance(built._templates, BuiltinPrintTemplateProvider)
        assert built._storage is not None

    async def test_print_exporter_rejects_unregistered_template_provider(self) -> None:
        """非 builtin 时按插件解析：未登记即拒启（不静默回落内置来源）。"""
        self.monkeypatch.setattr(self.cfg.print_template, "provider", "custom-pdf")
        with pytest.raises(PluginError, match="未注册的 print_template 实现"):
            StoragePrintExporterFactory(self.cfg).create()


class TestCapabilityFactories(AssemblyCase):
    """能力工厂：memory/redis 两态、缓存容量、指标与传输、脱敏与数据归属、健康检查。"""

    async def test_worker_id_registry_switches_on_enabled(self) -> None:
        """`[worker_id].enabled` 开 → Redis 租约实现；关 → 旁路实现。"""
        cfg = self.cfg
        self.monkeypatch.setattr(cfg.worker_id, "enabled", False)
        assert isinstance(WorkerIdRegistryFactory(cfg).create(), NullWorkerIdRegistry)
        self.monkeypatch.setattr(cfg.worker_id, "enabled", True)
        assert isinstance(WorkerIdRegistryFactory(cfg).create(), RedisWorkerIdRegistry)

    async def test_worker_id_null_factory_is_bypass(self) -> None:
        """显式 `null` 工厂恒产出旁路实现。"""
        assert isinstance(WorkerIdNullFactory(self.cfg).create(), NullWorkerIdRegistry)

    async def test_redis_backed_factories_build_redis_impls(self) -> None:
        """Redis 口径的十一个工厂都产出 Redis 实现，连接串取 `[redis].url`。"""
        cfg = self.cfg
        self.monkeypatch.setattr(cfg.redis, "url", "redis://sentinel:6379/3")
        client = RedisRedisClientFactory(cfg).create()
        assert isinstance(client, RedisRedisClient)
        assert client._url == "redis://sentinel:6379/3"
        assert isinstance(RedisConfigCacheRegionFactory(cfg).create(), RedisConfigCacheRegion)
        assert isinstance(RedisI18nCacheRegionFactory(cfg).create(), RedisI18nCacheRegion)
        assert isinstance(RedisCacheRegionFactory(cfg).create(), RedisCacheRegion)
        assert isinstance(RedisDistributedLockFactory(cfg).create(), RedisDistributedLock)
        assert isinstance(RedisRateLimiterFactory(cfg).create(), RedisRateLimiter)
        assert isinstance(RedisSessionStoreFactory(cfg).create(), RedisSessionStore)
        assert isinstance(RedisIdpStateStoreFactory(cfg).create(), RedisIdpStateStore)
        assert isinstance(RedisDictCacheRegionFactory(cfg).create(), RedisDictCacheRegion)
        assert isinstance(RedisIdempotencyStoreFactory(cfg).create(), RedisIdempotencyStore)
        assert isinstance(RedisConsistencyBarrierFactory(cfg).create(), RedisConsistencyBarrier)

    async def test_memory_backed_factories_build_process_impls(self) -> None:
        """无 Redis 口径的工厂产出进程内实现（缓存域按 `generic` 分域）。"""
        region = MemoryCacheRegionFactory().create()
        assert isinstance(region, MemoryCacheRegion)
        assert region.domain == "generic"
        assert isinstance(MemoryDictCacheRegionFactory().create(), MemoryDictCacheRegion)
        assert isinstance(MemoryDistributedLockFactory().create(), MemoryDistributedLock)
        assert isinstance(MemoryRateLimiterFactory().create(), MemoryRateLimiter)
        assert isinstance(MemorySessionStoreFactory().create(), MemorySessionStore)
        assert isinstance(MemoryIdpStateStoreFactory().create(), MemoryIdpStateStore)

    async def test_region_factories_follow_l1_capacity(self) -> None:
        """配置缓存域与国际化缓存域的 L1 容量取 `[config]` / `[i18n]` 的 `l1_max_items`。"""
        cfg = self.cfg
        self.monkeypatch.setattr(cfg.config_options, "l1_max_items", 7)
        self.monkeypatch.setattr(cfg.i18n_options, "l1_max_items", 9)
        config_region = MemoryConfigCacheRegionFactory(cfg).create()
        assert isinstance(config_region, MemoryConfigCacheRegion)
        assert config_region._memory._max_items == 7
        i18n_region = MemoryI18nCacheRegionFactory(cfg).create()
        assert isinstance(i18n_region, MemoryI18nCacheRegion)
        assert i18n_region._memory._max_items == 9

    async def test_metrics_and_transfer_factories(self) -> None:
        """指标按服务归因；导入 / 导出 / 字段类型 / 查询提供者 / 选项集注册表可构造。"""
        cfg = self.cfg
        metrics = PrometheusMetricsFactory(cfg).create()
        assert isinstance(metrics, PrometheusMetrics)
        assert metrics._service == cfg.app.service
        assert isinstance(OpenpyxlImporterFactory().create(), OpenpyxlImporter)
        assert isinstance(OpenpyxlExporterFactory().create(), OpenpyxlExporter)
        assert isinstance(LocalFieldTypeRegistryFactory().create(), LocalFieldTypeRegistry)
        assert isinstance(LocalQueryProviderRegistryFactory(self.platform).create(), LocalQueryProviderRegistry)

    async def test_option_set_registry_uses_platform_manifests(self) -> None:
        """选项集注册表：无应用时取基座内建清单；有应用时取装配期装载的平台 / 产品清单。"""
        without_app = LocalOptionSetRegistryFactory().create()
        assert isinstance(without_app, LocalOptionSetRegistry)
        assert not without_app.keys(), "本期基座内建选项集清单为空"
        with_app = LocalOptionSetRegistryFactory(self.platform).create()
        assert isinstance(with_app, LocalOptionSetRegistry)
        manifests = self.slot("platform_option_sets")
        assert len(with_app.keys()) == len(manifests) > 0
        keys = with_app.keys()
        assert all(with_app.origin_of(key) == "platform" for key in keys)

    async def test_edge_and_masking_factories(self) -> None:
        """边缘信任标记取配置期望值（缺配置回落常量）；两种掩码器均可构造。"""
        cfg = self.cfg
        self.monkeypatch.setitem(cfg.edge.options, "gateway_identity", "test-gateway")
        marker = MarkerEdgeTrustFactory(cfg).create()
        assert isinstance(marker, MarkerEdgeTrust)
        assert marker._expected == "test-gateway"
        self.monkeypatch.delitem(cfg.edge.options, "gateway_identity", raising=False)
        assert isinstance(MarkerEdgeTrustFactory(cfg).create(), MarkerEdgeTrust)
        self.monkeypatch.setitem(cfg.masking.options, "mask_char", "#")
        # 两种掩码器的权限检查器都按 `[permission]` 解析：装配态置 rbac 时要「进程内已登记数据源」，
        # 那是环境状态、不该由单测承担（宽批并行时谁先跑决定成败，2026-12-05 CI 实测）。
        # 本用例只验「工厂能构造出掩码器且带上配置的掩码字符」，故统一用 null 检查器的配置副本
        # （`model_copy`，不改全局 Settings）。
        masker_cfg = cfg.model_copy(update={"permission": cfg.permission.model_copy(update={"provider": "null"})})
        placeholder = PlaceholderMaskerFactory(masker_cfg).create()
        assert isinstance(placeholder, NullMasker)
        real = DefaultMaskerFactory(masker_cfg).create()
        assert isinstance(real, DefaultMasker)
        assert real._mask_char == "#"

    async def test_data_ownership_guard_loads_exception_whitelist(self) -> None:
        """实际配置的例外白名单（相对仓库根）可加载并通过语义校验。"""
        guard = TableOwnershipGuardFactory(self.cfg).create()
        assert isinstance(guard, TableOwnershipGuard)

    async def test_data_ownership_guard_rejects_invalid_entries(self) -> None:
        """白名单结构非法即拒（加载期 ValueError）；语义非法即拒启（校验期聚合为 PluginError）。

        绝对路径分支与错误聚合分支都在这里跑到；配置侧允许绝对路径，相对路径按仓库根解析。
        """
        structural = self.workdir / "exceptions-structural.json"
        structural.write_text(
            '{"version": 1, "exceptions": [{"service": "platform", "target_prefix": "sys_",'
            ' "access": "write", "exit": "service_dto", "consumer": "x", "reason": "y",'
            ' "alternative": "z", "expiry": "w", "registered_at": "2026-01-01"}]}',
            encoding="utf-8",
        )
        self.monkeypatch.setattr(self.cfg.data_ownership, "exceptions_file", str(structural))
        with pytest.raises(ValueError, match="access 只允许"):
            TableOwnershipGuardFactory(self.cfg).create()
        semantic = self.workdir / "exceptions-semantic.json"
        semantic.write_text(
            '{"version": 1, "exceptions": [{"service": "no-such-service", "target_prefix": "sys_",'
            ' "access": "read", "exit": "service_dto", "consumer": "x", "reason": "y",'
            ' "alternative": "z", "expiry": "w", "registered_at": "2026-01-01"}]}',
            encoding="utf-8",
        )
        self.monkeypatch.setattr(self.cfg.data_ownership, "exceptions_file", str(semantic))
        with pytest.raises(PluginError, match="数据所有权例外白名单非法"):
            TableOwnershipGuardFactory(self.cfg).create()

    async def test_captcha_and_password_policy_factories(self) -> None:
        """验证码与密码策略工厂解析依赖能力后构造（选项校验在构造期完成）。"""
        built = DefaultCaptchaFactory(self.cfg).create()
        assert isinstance(built, DefaultCaptcha)
        assert isinstance(DefaultPasswordPolicyFactory(self.cfg).create(), DefaultPasswordPolicy)

    async def test_health_registry_registers_four_checks(self) -> None:
        """健康检查注册表：redis / database / minio / catalog 四项检查全部登记（资源表另给，不动装配态）。"""
        resources = ResourceManager()
        built = HealthCheckRegistryFactory(self.cfg, self.platform, resources).create()
        assert isinstance(built, HealthCheckRegistry)
        assert len(built.checks()) == 4
        assert len({check.key for check in built.checks()}) == 4
        assert "minio" in {check.key for check in built.checks()}


class TestStateSlotFactories(AssemblyCase):
    """依赖 `app.state` 槽位的工厂：一律取装配态实例，缺槽位时按契约回落。"""

    async def test_repository_factories_use_assembled_engine_registry(self) -> None:
        """偏好 / 查询方案 / 语言清单 / 系统参数取数都注入同一个引擎注册表实例。"""
        engines = self.slot("engine_registry")
        preference = SqlPreferenceStoreFactory(self.platform).create()
        assert isinstance(preference, SqlPreferenceStore)
        assert preference._engines is engines
        schemes = SqlQuerySchemeStoreFactory(self.platform).create()
        assert isinstance(schemes, SqlQuerySchemeStore)
        assert schemes._engines is engines
        locale = SqlLocaleRegistryFactory(self.platform).create()
        assert isinstance(locale, SqlLocaleRegistry)
        source = SqlConfigSourceFactory(self.platform).create()
        assert isinstance(source, SqlConfigSource)
        assert source._engines is engines

    async def test_translator_prefers_state_registry_and_falls_back(self) -> None:
        """语言清单槽位就位时直接用装配实例；槽位缺失时按插件解析（不抛 AttributeError）。"""
        assembled = DbTranslatorFactory(self.platform).create()
        assert isinstance(assembled, DbTranslator)
        assert assembled._registry is self.slot("locale_registry")
        stub = _state_app(
            engine_registry=self.slot("engine_registry"),
            settings=self.cfg,
        )
        fallback = DbTranslatorFactory(stub).create()
        assert isinstance(fallback, DbTranslator)
        assert isinstance(fallback._registry, SqlLocaleRegistry)

    async def test_service_client_bound_factories(self) -> None:
        """跨服务读出口（通知 / 偏好 / 系统参数 / 字典）构造时注入服务间客户端。"""
        assert isinstance(HttpNotifierFactory(self.platform).create(), HttpNotifier)
        assert isinstance(
            HttpNotificationPreferenceStoreFactory(self.platform).create(), HttpNotificationPreferenceStore
        )
        assert isinstance(HttpConfigSourceFactory(self.platform).create(), HttpConfigSource)
        assert isinstance(HttpDataSourceFactory(self.platform).create(), HttpDataSource)
        assert isinstance(HttpDictTranslatorFactory(self.platform).create(), HttpDictTranslator)

    async def test_http_service_client_follows_options(self) -> None:
        """服务间客户端：基址模板与「附服务令牌」两处配置驱动。"""
        cfg = self.cfg
        self.monkeypatch.setitem(cfg.service_client.options, SERVICE_CLIENT_OPTION_BASE_URL, "http://{service}:9999")
        self.monkeypatch.setitem(cfg.service_client.options, SERVICE_CLIENT_OPTION_ATTACH_TOKEN, True)
        attached = HttpServiceClientFactory(cfg).create()
        assert isinstance(attached, HttpServiceClient)
        assert attached._base_url_template == "http://{service}:9999"
        assert attached._attach_service_token is True
        assert attached._caller == cfg.app.service
        self.monkeypatch.delitem(cfg.service_client.options, SERVICE_CLIENT_OPTION_BASE_URL, raising=False)
        self.monkeypatch.delitem(cfg.service_client.options, SERVICE_CLIENT_OPTION_ATTACH_TOKEN, raising=False)
        plain = HttpServiceClientFactory(cfg).create()
        assert isinstance(plain, HttpServiceClient)
        assert plain._base_url_template != "http://{service}:9999"
        assert plain._attach_service_token is False

    async def test_dict_outlet_factories_share_assembled_cache(self) -> None:
        """字典统一出口的取数与翻译共用装配态字典缓存域。"""
        cache = self.slot("dict_cache_region")
        source = RoutedDataSourceFactory(self.platform).create()
        assert isinstance(source, RoutedDataSource)
        assert source._cache is cache
        translator = RoutedDictTranslatorFactory(self.platform).create()
        assert isinstance(translator, RoutedDictTranslator)
        assert translator._cache is cache

    async def test_tenant_gate_degrades_without_cache(self) -> None:
        """模块门禁按插件解析缓存域；缓存解析失败按「不缓存」处理（不拒启）。"""
        gate = RemoteTenantModuleGateFactory(self.cfg, self.platform).create()
        assert isinstance(gate, RemoteTenantModuleGate)
        self.monkeypatch.setattr(self.cfg.cache, "provider", "no-such-cache")
        degraded = RemoteTenantModuleGateFactory(self.cfg, self.platform).create()
        assert isinstance(degraded, RemoteTenantModuleGate)

    async def test_consumer_group_prefers_tenant_directory(self) -> None:
        """租户源支持清单时按清单消费；不支持时退化为「仅平台租户」。"""
        group = MsgEventConsumerGroupFactory(self.cfg, self.platform).create()
        assert isinstance(group, MsgEventConsumerGroup)
        engines = self.slot("engine_registry")
        directory = SimpleNamespace(active_tenants=lambda: ConcurrentStableList())
        stub = _state_app(engine_registry=engines, tenant_source=directory)
        listed = MsgEventConsumerGroupFactory(self.cfg, stub).create()
        assert isinstance(listed, MsgEventConsumerGroup)

    async def test_msg_publisher_and_service_client(self) -> None:
        """消息平台地址 / 命名空间 / 实例策略解析；客户端与发布器按配置构造。"""
        cfg = self.cfg
        assert msg_base_url(cfg).startswith("http")
        self.monkeypatch.setitem(cfg.event.options, MSG_NAMESPACE_OPTION, "demo")
        assert msg_namespace(cfg) == "demo"
        self.monkeypatch.delitem(cfg.event.options, MSG_NAMESPACE_OPTION, raising=False)
        assert msg_namespace(cfg) == ""
        assert msg_instance_policy(cfg).strategy is InstanceStrategy.ROUND_ROBIN
        self.monkeypatch.setitem(cfg.service_client.options, MSG_INSTANCE_STRATEGY_OPTION, "least_inflight")
        assert msg_instance_policy(cfg).strategy is InstanceStrategy.LEAST_INFLIGHT
        self.monkeypatch.setitem(cfg.service_client.options, MSG_INSTANCE_STRATEGY_OPTION, "no-such-strategy")
        with pytest.raises(ConfigError, match="非法"):
            msg_instance_policy(cfg)
        self.monkeypatch.delitem(cfg.service_client.options, MSG_INSTANCE_STRATEGY_OPTION, raising=False)
        assert isinstance(MsgEventPublisherFactory(cfg).create(), MsgEventPublisher)
        assert isinstance(MsgServiceClientFactory(cfg).create(), MsgServiceClient)

    async def test_msg_service_client_rejects_unavailable_instance(self) -> None:
        """实例解析失败（InstanceUnavailable）在装配期转成拒启（不静默回落 http）。"""

        class _Unavailable:
            """恒报「实例不可用」的来源替身。"""

            def __init__(self, *, settings: object) -> None:
                """保存配置。

                Args:
                    settings: 应用配置（未使用）。
                """
                self._settings = settings

            def resolve(self, service: str) -> object:
                """恒抛实例不可用。

                Args:
                    service: 来源键。

                Returns:
                    object: 不会返回。

                Raises:
                    InstanceUnavailable: 恒抛。
                """
                raise InstanceUnavailable(f"实例不可用：{service}")

        self.monkeypatch.setattr(assembly_module, "ServiceCatalogInstanceProvider", _Unavailable)
        with pytest.raises(ConfigError, match="消息平台实例不可用"):
            MsgServiceClientFactory(self.cfg).create()

    async def test_outbox_factories(self) -> None:
        """发件箱：存储取契约校验模式，poll / msg 两条投递链各自构造。"""
        cfg = self.cfg
        store = SqlOutboxStoreFactory(cfg).create()
        assert isinstance(store, SqlOutboxStore)
        poll = PollOutboxDispatcherFactory(cfg, self.platform).create()
        assert isinstance(poll, PollOutboxDispatcher)
        assert not isinstance(poll, MsgOutboxDispatcher)
        msg = MsgOutboxDispatcherFactory(cfg, self.platform).create()
        assert isinstance(msg, MsgOutboxDispatcher)


class TestAssemblyFlow(AssemblyCase):
    """装配流程：拒绝分支、错误包装、分批累计与已装配跳过、缺分区回落、基础能力范围。"""

    async def test_rejects_redis_required_without_provider(self) -> None:
        """Redis 为基础能力时 provider 不得为空（应急旁路须显式放宽 required）。"""
        cfg = self.cfg
        self.monkeypatch.setattr(cfg.redis, "required", True)
        self.monkeypatch.setattr(cfg.redis, "provider", "")
        stub = _state_app()
        with pytest.raises(PluginError, match="Redis 为基础能力"):
            await assemble_plugins(stub, cfg, ResourceManager(), only=ConcurrentStableList())

    async def test_wraps_unexpected_factory_error(self) -> None:
        """工厂异常（非 PluginError）包装为拒启并保留原因。"""

        def _boom(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            """恒抛非插件异常。

            Args:
                plugin_key: 能力键。
                provider: 实现名。
                expected_version: 期望契约版本。

            Returns:
                object: 不会返回。

            Raises:
                ValueError: 恒抛。
            """
            raise ValueError(f"工厂炸了：{plugin_key}/{provider}/{expected_version}")

        cfg = self.cfg
        self.monkeypatch.setattr(assembly_module, "resolve_plugin", _boom)
        with pytest.raises(PluginError, match="插件实例化失败"):
            await assemble_plugins(_state_app(), cfg, ResourceManager(), only=ConcurrentStableList(["cache"]))

    async def test_passes_through_plugin_error(self) -> None:
        """插件层已判定为拒启的错误原样抛出（不再包一层，保留原始定位信息）。"""

        def _reject(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            """恒抛插件错误。

            Args:
                plugin_key: 能力键。
                provider: 实现名。
                expected_version: 期望契约版本。

            Raises:
                PluginError: 恒抛。
            """
            raise PluginError(f"未注册的 {plugin_key} 实现：{provider}")

        cfg = self.cfg
        self.monkeypatch.setattr(assembly_module, "resolve_plugin", _reject)
        with pytest.raises(PluginError) as info:
            await assemble_plugins(_state_app(), cfg, ResourceManager(), only=ConcurrentStableList(["cache"]))
        assert "未注册的 cache 实现" in str(info.value)

    async def test_wraps_setup_failure(self) -> None:
        """实现 `setup()` 抛错即拒启（不带病进入运行期）。"""

        class _Broken:
            """`setup()` 恒失败的实现替身。"""

            async def setup(self) -> None:
                """恒抛。

                Raises:
                    RuntimeError: 恒抛。
                """
                raise RuntimeError("setup 炸了")

        def _resolve_broken(*args: object, **kwargs: object) -> object:
            """解析到 `setup()` 恒失败的实现。

            Args:
                *args: 位置参数（未使用）。
                **kwargs: 关键字参数（未使用）。

            Returns:
                object: 恒为同一个失败实现。
            """
            return _Broken()

        cfg = self.cfg
        self.monkeypatch.setattr(assembly_module, "resolve_plugin", _resolve_broken)
        with pytest.raises(PluginError, match="插件 setup 失败"):
            await assemble_plugins(_state_app(), cfg, ResourceManager(), only=ConcurrentStableList(["cache"]))

    async def test_tolerates_implementation_without_lifecycle_hooks(self) -> None:
        """实现既非异步资源、也无 `setup()` 时：不登记资源、不调生命周期钩子，照常落槽位。

        这是结构化 / 第三方实现的契约（端口只要求契约行为，不强制继承基座生命周期基类）。
        """
        plain = SimpleNamespace()

        def _resolve_plain(*args: object, **kwargs: object) -> object:
            """解析到无生命周期钩子的最小实现。

            Args:
                *args: 位置参数（未使用）。
                **kwargs: 关键字参数（未使用）。

            Returns:
                object: 恒为同一个裸对象。
            """
            return plain

        cfg = self.cfg
        self.monkeypatch.setattr(assembly_module, "resolve_plugin", _resolve_plain)
        stub = _state_app()
        await assemble_plugins(stub, cfg, ResourceManager(), only=ConcurrentStableList(["cache"]))
        state = cast("Any", stub.state)
        assert state.cache is plain
        assert state.plugin_instances.get("cache") is plain

    async def test_assembles_requested_keys_and_skips_assembled(self) -> None:
        """分批装配只处理指定能力；重复调用跳过已装配（实例不重建）并累计结果。"""
        cfg = self.cfg
        self.monkeypatch.setattr(cfg.cache, "provider", "memory")
        stub = _state_app()
        resources = ResourceManager()
        keys = ConcurrentStableList(["cache"])
        providers = await assemble_plugins(stub, cfg, resources, only=keys)
        state = cast("Any", stub.state)
        assert providers.get("cache") == "memory"
        assert isinstance(state.cache, MemoryCacheRegion)
        first = state.cache
        await assemble_plugins(stub, cfg, resources, only=keys)
        assert state.cache is first
        assert "cache" in state.assembled_plugin_keys
        assert state.plugin_instances.get("cache") is first

    async def test_skips_capability_without_state_attr(self) -> None:
        """无 `app.state` 落点的能力只进实例表，不写槽位。"""
        cfg = self.cfg
        self.monkeypatch.setattr(cfg.data_scope, "provider", "")
        stub = _state_app()
        providers = await assemble_plugins(stub, cfg, ResourceManager(), only=ConcurrentStableList(["data_scope"]))
        state = cast("Any", stub.state)
        assert providers.get("data_scope") == NULL_PLUGIN_NAME
        assert not hasattr(state, "data_scope")
        assert state.plugin_instances.get("data_scope") is not None

    async def test_missing_section_resolves_placeholder(self) -> None:
        """配置缺分区时按空 provider 解析（回落到占位实现，不抛 AttributeError）。"""
        cfg = self.cfg
        partial = cast(
            "Settings",
            SimpleNamespace(**{name: getattr(cfg, name) for name in Settings.model_fields if name != "permission"}),
        )
        stub = _state_app()
        providers = await assemble_plugins(stub, partial, ResourceManager(), only=ConcurrentStableList(["permission"]))
        assert providers.get("permission") == NULL_PLUGIN_NAME
        assert cast("Any", stub.state).permission_checker is not None

    async def test_warm_skips_without_locale_registry(self) -> None:
        """语言清单预热在槽位缺失时直接返回（子集装配 / 未装语言能力）。"""
        providers = await assemble_plugins(_state_app(), self.cfg, ResourceManager(), only=ConcurrentStableList())
        assert providers == {}

    async def test_warm_refreshes_locale_registry(self) -> None:
        """语言清单槽位存在时预热调用 `refresh`。"""
        registry = _RefreshingLocaleRegistry()
        app = _state_app(locale_registry=registry)
        await assembly_module._warm_locale_registry(cast("Any", app))
        assert registry.refreshed is True

    async def test_assemble_base_plugins_limits_to_base_keys(self) -> None:
        """基础能力装配只覆盖 `BASE_PLUGIN_KEYS`（Redis 客户端 + WorkerId 注册）。"""
        cfg = self.cfg
        self.monkeypatch.setattr(cfg.redis, "required", False)
        self.monkeypatch.setattr(cfg.redis, "provider", "redis")
        self.monkeypatch.setattr(cfg.worker_id, "provider", "")
        resources = ResourceManager()
        try:
            providers = await assemble_base_plugins(_state_app(), cfg, resources)
        finally:
            await resources.aclose()
        assert set(providers) == set(BASE_PLUGIN_KEYS)
        assert providers.get("redis_client") == "redis"


class TestShardingAssembly(AssemblyCase):
    """分片路由装配：默认 monthly、可切 null、未知 provider 拒启与依赖读取。"""

    async def test_default_provider_is_monthly_and_dependency_reads_state(self) -> None:
        """默认装配 monthly 并落 `app.state.sharding_router`；依赖读取返回同一实例。"""
        self.register_platform()
        app = _state_app()
        resources = ResourceManager()
        try:
            providers = await assemble_plugins(app, self.cfg, resources, only=ConcurrentStableList(["sharding"]))
            state = cast("Any", app.state)
            assert providers.get("sharding") == "monthly"
            assert isinstance(state.sharding_router, MonthlyShardingRouter)
            request = cast("Request", SimpleNamespace(app=SimpleNamespace(state=state)))
            assert get_sharding_router(request) is state.sharding_router
        finally:
            await resources.aclose()

    async def test_null_provider_switch(self) -> None:
        """显式配置 `provider="null"` 解析到占位实现。"""
        self.register_platform()
        self.monkeypatch.setattr(self.cfg.sharding, "provider", "null")
        app = _state_app()
        resources = ResourceManager()
        try:
            providers = await assemble_plugins(app, self.cfg, resources, only=ConcurrentStableList(["sharding"]))
            assert providers.get("sharding") == "null"
            assert isinstance(cast("Any", app.state).sharding_router, NullShardingRouter)
        finally:
            await resources.aclose()

    async def test_unknown_provider_rejected(self) -> None:
        """未知 provider 在装配期抛 `PluginError` 拒启。"""
        self.register_platform()
        self.monkeypatch.setattr(self.cfg.sharding, "provider", "missing")
        resources = ResourceManager()
        try:
            with pytest.raises(PluginError, match="sharding"):
                await assemble_plugins(_state_app(), self.cfg, resources, only=ConcurrentStableList(["sharding"]))
        finally:
            await resources.aclose()
