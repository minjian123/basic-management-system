"""MinIO 依赖健康检查与对象存储探活（Kiwi 3646）。

为什么钉住：
- 对象存储探活统一走 `BaseObjectStorage.ping`：MinIO 经 `bucket_exists` 做真实 HTTP 探测，
  桶不存在 / 网络异常明确失败；null 占位抛 `ServiceUnavailableError`；local / 测试替身默认可用；
- `MinioHealthCheck` 是 `/readyz` 与 `/api/v1/monitor/dependencies` 共用的必需项（`required=True`），
  异常类名由注册表聚合模板兜底回传，不泄露地址 / 凭据 / 堆栈。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.health.base import BaseHealthCheck, HealthCheckResult
from bms_core.health.checks import MinioHealthCheck
from bms_core.health.registry import HealthCheckRegistry
from bms_core.storage.local import LocalObjectStorage
from bms_core.storage.minio import MinioObjectStorage
from bms_core.storage.null import NullObjectStorage
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3646)

_BUCKET = "bms-files"


class _FakeMinioClient:
    """MinIO SDK 客户端替身：只提供 `bucket_exists`。"""

    def __init__(self, *, exists: bool = True, error: BaseException | None = None) -> None:
        self.exists = exists
        self.error = error
        self.calls: ConcurrentStableList[str] = ConcurrentStableList()

    def bucket_exists(self, bucket_name: str) -> bool:
        """按配置返回存在性或抛出网络 / 鉴权异常。"""
        self.calls.add(bucket_name)
        if self.error is not None:
            raise self.error
        return self.exists


def _minio_with(client: _FakeMinioClient) -> MinioObjectStorage:
    """构造注入假 SDK 客户端的 MinIO 实现（不建真实连接）。"""
    storage = MinioObjectStorage(endpoint="minio.test:9000", access_key="ak", secret_key="sk", bucket=_BUCKET)
    storage._client = client
    return storage


def _app_with(storage: object | None) -> Any:
    """构造含对象存储槽位的应用替身。"""
    return SimpleNamespace(state=SimpleNamespace(object_storage=storage))


def _app_without_storage() -> Any:
    """构造缺少对象存储槽位的应用替身。"""
    return SimpleNamespace(state=SimpleNamespace())


class TestObjectStoragePing(UnitCase):
    """统一对象存储能力域的 ping 探测分支。"""

    async def test_minio_ping_ok_when_bucket_exists(self) -> None:
        """桶存在：真实调用 `bucket_exists` 并正常返回。"""
        client = _FakeMinioClient(exists=True)
        storage = _minio_with(client)

        await storage.ping()

        assert list(client.calls) == [_BUCKET]

    async def test_minio_ping_fails_when_bucket_missing(self) -> None:
        """桶不存在：明确抛 `ServiceUnavailableError`。"""
        client = _FakeMinioClient(exists=False)

        with pytest.raises(ServiceUnavailableError):
            await _minio_with(client).ping()

    async def test_minio_ping_propagates_network_error(self) -> None:
        """网络 / 鉴权异常原样上抛（由聚合层回传异常类名）。"""
        client = _FakeMinioClient(error=ConnectionError("minio down"))

        with pytest.raises(ConnectionError, match="minio down"):
            await _minio_with(client).ping()

    async def test_null_ping_is_unavailable(self) -> None:
        """null 占位明确不可用（不静默假装健康）。"""
        with pytest.raises(ServiceUnavailableError):
            await NullObjectStorage().ping()

    async def test_local_ping_uses_default_ok(self) -> None:
        """本地实现沿用默认：视为可用（无远端依赖）。"""
        assert await LocalObjectStorage().ping() is None


class TestMinioHealthCheck(UnitCase):
    """`minio` 检查项与注册表聚合分支。"""

    async def test_check_ok_with_local_provider(self) -> None:
        """注入本地 provider：检查项就绪且为必需项。"""
        check = MinioHealthCheck(_app_with(LocalObjectStorage()))

        result = await check.check()

        assert check.key == "minio"
        assert check.name == "minio"
        assert check.required is True
        assert result.ok is True
        assert result.name == "minio"
        assert result.error is None
        assert check.describe().startswith("对象存储健康检查")

    async def test_check_raises_when_provider_null(self) -> None:
        """null provider：检查项抛 `ServiceUnavailableError`（聚合层兜底）。"""
        with pytest.raises(ServiceUnavailableError):
            await MinioHealthCheck(_app_with(NullObjectStorage())).check()

    async def test_check_raises_when_storage_not_assembled(self) -> None:
        """对象存储槽位缺失 / 非法：明确抛 `ServiceUnavailableError`。"""
        with pytest.raises(ServiceUnavailableError):
            await MinioHealthCheck(_app_with(None)).check()
        with pytest.raises(ServiceUnavailableError):
            await MinioHealthCheck(_app_without_storage()).check()

    async def test_registry_marks_null_provider_unavailable(self) -> None:
        """注册表聚合：null provider 结果 `ok=false` + 异常类名，并影响必需项整判定。"""
        registry = HealthCheckRegistry()
        registry.register(MinioHealthCheck(_app_with(NullObjectStorage())))

        report = await registry.aggregate()

        assert report.ok is False
        assert len(report.checks) == 1
        assert report.checks[0].name == "minio"
        assert report.checks[0].ok is False
        assert report.checks[0].error == "ServiceUnavailableError"

    async def test_registry_reports_network_error_class_name(self) -> None:
        """注册表聚合：网络异常回传异常类名（不透传消息 / 地址）。"""
        client = _FakeMinioClient(error=TimeoutError("secret endpoint"))
        registry = HealthCheckRegistry()
        registry.register(MinioHealthCheck(_app_with(_minio_with(client))))

        report = await registry.aggregate()

        result = report.checks[0]
        assert result.ok is False
        assert result.error == "TimeoutError"
        assert "secret" not in (result.error or "")


class _FailingCheck(BaseHealthCheck):
    """恒失败的必需检查项（验证注册表聚合与 monitor 依赖状态复用同源）。"""

    def __init__(self, key: str) -> None:
        self._key = key

    @property
    def key(self) -> str:
        """检查项键。"""
        return self._key

    def describe(self) -> str:
        """元信息描述。"""
        return self._key

    async def check(self) -> HealthCheckResult:
        """恒抛连接错误。"""
        raise ConnectionError("down")


class TestRegistryAggregateRequired(UnitCase):
    """必需项失败语义。"""

    async def test_failing_required_check_marks_report_down(self) -> None:
        """必需项失败 → report.ok False（与 /dependencies 的 ok 同源）。"""
        registry = HealthCheckRegistry()
        registry.register(_FailingCheck("database"))

        report = await registry.aggregate()

        assert report.ok is False
        assert report.checks[0].ok is False
        assert report.checks[0].error == "ConnectionError"
