"""作业 worker 进程的插件装配辅助：只登记执行侧需要的能力实现。

worker 进程不构造 FastAPI 应用，无法走 `register_platform_plugins`；本模块按需登记
对象存储 / 分片上传工厂并冻结注册表（已由服务应用装配时重复调用无副作用）。
"""

from __future__ import annotations

from bms_core.core.config import Settings, get_settings
from bms_core.core.exceptions import PluginError
from bms_core.core.plugin import build_plugin_registry, register_plugin

__all__ = ["ensure_job_plugins"]


def ensure_job_plugins(settings: Settings | None = None) -> None:
    """登记作业执行侧所需插件并构建注册表（幂等）。

    Args:
        settings: 应用配置；None 取全局单例。
    """
    resolved = settings if settings is not None else get_settings()
    from importlib import import_module

    # 服务端非零参工厂依赖的 null 实现经导入登记（worker 不构造应用，不走 register_platform_plugins）
    for module in (
        "bms_core.circuit.null",
        "bms_core.fallback.null",
        "bms_core.ratelimit.null",
        "bms_core.servicecall.null",
        "bms_core.oauth.null",
    ):
        import_module(module)
    from bms_core.circuit.in_process import IN_PROCESS_CIRCUIT_PLUGIN_NAME, InProcessCircuitBreakerFactory
    from bms_core.core.assembly import (
        Dm8BackupExecutorFactory,
        HttpServiceClientFactory,
        HttpxHttpClientFactory,
        HttpxWebhookSenderFactory,
        LocalBackupExecutorFactory,
        LocalMultipartUploadFactory,
        LocalObjectStorageFactory,
        MinioMultipartUploadFactory,
        MinioObjectStorageFactory,
        MysqlBackupExecutorFactory,
        PostgresBackupExecutorFactory,
        PrometheusMetricsFactory,
        RedisDistributedLockFactory,
        RedisRateLimiterFactory,
    )
    from bms_core.fallback.matrix import MATRIX_FALLBACK_PLUGIN_NAME, MatrixFallbackFactory
    from bms_core.oauth.jwt import JwtServiceTokenIssuerFactory
    from bms_core.security.aesgcm import AesGcmSecretCipherFactory

    registrations = (
        ("object_storage", "local", LocalObjectStorageFactory(resolved)),
        ("object_storage", "minio", MinioObjectStorageFactory(resolved)),
        ("backup_executor", "local", LocalBackupExecutorFactory(resolved)),
        ("backup_executor", "mysql", MysqlBackupExecutorFactory(resolved)),
        ("backup_executor", "postgres", PostgresBackupExecutorFactory(resolved)),
        ("backup_executor", "dm8", Dm8BackupExecutorFactory(resolved)),
        ("distributed_lock", "redis", RedisDistributedLockFactory(resolved)),
        ("multipart_upload", "local", LocalMultipartUploadFactory(resolved)),
        ("multipart_upload", "minio", MinioMultipartUploadFactory(resolved)),
        ("rate_limiter", "redis", RedisRateLimiterFactory(resolved)),
        ("circuit_breaker", IN_PROCESS_CIRCUIT_PLUGIN_NAME, InProcessCircuitBreakerFactory(resolved)),
        ("fallback", MATRIX_FALLBACK_PLUGIN_NAME, MatrixFallbackFactory(resolved)),
        ("service_token", "jwt", JwtServiceTokenIssuerFactory(resolved)),
        ("service_client", "http", HttpServiceClientFactory(resolved)),
        ("http_client", "httpx", HttpxHttpClientFactory(resolved)),
        ("webhook_sender", "httpx", HttpxWebhookSenderFactory(resolved)),
        ("secret_cipher", "aesgcm", AesGcmSecretCipherFactory(resolved)),
        ("metrics", "prometheus", PrometheusMetricsFactory(resolved)),
    )
    for plugin_key, name, factory in registrations:
        try:
            register_plugin(plugin_key, name, factory)
        except PluginError:  # 服务应用已装配：注册表已冻结，直接复用
            break
    build_plugin_registry()
