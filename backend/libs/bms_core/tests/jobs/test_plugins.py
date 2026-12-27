"""作业执行侧插件装配（Kiwi 2889）。

为什么钉住：作业 worker 不构造 FastAPI 应用，走不了 `register_platform_plugins`，必须自己把执行期
需要的能力实现（对象存储 / 分片上传的本地与 MinIO 两套）登记进注册表并冻结。两处口径错了会让作业
在运行时才发现：① 少登记一套实现 → 执行体按配置取到 null 实现，导出 / 上传静默失败；
② 在「服务应用已装配」的进程里重复登记 → 注册表已冻结，必须**忽略并复用**，不能抛错让 worker 起不来。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import PluginError
from bms_core.jobs import plugins as plugins_module
from bms_core.jobs.plugins import ensure_job_plugins
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2889)


def _install(
    monkeypatch: pytest.MonkeyPatch, *, frozen: bool = False
) -> tuple[ConcurrentStableList[tuple[str, str, object]], ConcurrentStableList[str]]:
    """装登记与构建记录器（不碰全局注册表）。

    Args:
        monkeypatch: pytest 补丁夹具。
        frozen: 是否模拟「注册表已冻结」（登记即抛 PluginError）。

    Returns:
        tuple: （登记记录（插件键 / 实现名 / 工厂）, 构建记录）。
    """
    recorded: ConcurrentStableList[tuple[str, str, object]] = ConcurrentStableList()
    builds: ConcurrentStableList[str] = ConcurrentStableList()

    def _register(plugin_key: str, name: str, factory: object) -> None:
        if frozen:
            raise PluginError("注册表已冻结")
        recorded.add((plugin_key, name, factory))

    def _build() -> object:
        builds.add("built")
        return object()

    monkeypatch.setattr(plugins_module, "register_plugin", _register)
    monkeypatch.setattr(plugins_module, "build_plugin_registry", _build)
    return recorded, builds


class TestRegistration(UnitCase):
    """登记：四套实现、按需冻结、冻结后忽略重复登记。"""

    def test_registers_required_implementations(self) -> None:
        """登记存储 / 备份执行器 / 分布式锁 / 分片 / 限流 / 服务令牌 / 服务间调用工厂（worker 解析依赖）。"""
        recorded, builds = _install(self.monkeypatch)

        ensure_job_plugins(Settings())

        pairs = [(plugin_key, name) for plugin_key, name, _factory in recorded]
        assert pairs == [
            ("object_storage", "local"),
            ("object_storage", "minio"),
            ("backup_executor", "local"),
            ("backup_executor", "mysql"),
            ("backup_executor", "postgres"),
            ("backup_executor", "dm8"),
            ("distributed_lock", "redis"),
            ("multipart_upload", "local"),
            ("multipart_upload", "minio"),
            ("rate_limiter", "redis"),
            ("circuit_breaker", "in_process"),
            ("fallback", "matrix"),
            ("service_token", "jwt"),
            ("service_client", "http"),
            ("http_client", "httpx"),
            ("webhook_sender", "httpx"),
            ("secret_cipher", "aesgcm"),
            ("metrics", "prometheus"),
        ]
        assert list(builds) == ["built"]

    def test_frozen_registry_is_reused(self) -> None:
        """注册表已冻结时忽略登记但照常构建（复用服务应用已装配的实现）。"""
        recorded, builds = _install(self.monkeypatch, frozen=True)

        ensure_job_plugins(Settings())

        assert not recorded
        assert list(builds) == ["built"]

    def test_global_settings_is_used_when_absent(self) -> None:
        """未传配置时取全局单例（worker 进程入口的调用方式）。"""
        _recorded, builds = _install(self.monkeypatch)
        asked: ConcurrentStableList[str] = ConcurrentStableList()

        def _settings() -> Settings:
            asked.add("called")
            return Settings()

        self.monkeypatch.setattr(plugins_module, "get_settings", _settings)

        ensure_job_plugins()

        assert list(asked) == ["called"]
        assert list(builds) == ["built"]

    def test_repeated_call_is_idempotent(self) -> None:
        """重复调用不抛错（多次装配 / 服务应用与 worker 共存）。"""
        _recorded, builds = _install(self.monkeypatch, frozen=True)

        ensure_job_plugins(Settings())
        ensure_job_plugins(Settings())

        assert len(builds) == 2


class TestFactoryInstances(UnitCase):
    """工厂实例：登记的是工厂对象（按配置实例化），不是实现实例。"""

    def test_factories_are_registered(self) -> None:
        """登记的工厂自带 `plugin_name`（注册表按实现名索引）。"""
        recorded, _builds = _install(self.monkeypatch)

        ensure_job_plugins(Settings())

        for _plugin_key, name, factory in recorded:
            assert getattr(factory, "plugin_name", name) == name

    def test_failures_are_not_swallowed(self) -> None:
        """非「已冻结」异常不吞（装配错误必须暴露）。"""
        _install(self.monkeypatch)

        def _boom(plugin_key: str, name: str, factory: object) -> None:
            del plugin_key, name, factory
            raise ValueError("工厂非法")

        self.monkeypatch.setattr(plugins_module, "register_plugin", _boom)

        with pytest.raises(ValueError):
            ensure_job_plugins(Settings())
