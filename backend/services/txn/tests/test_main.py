"""事务服务入口：应用工厂声明、插件登记与装配态探针。

TM 服务本职是对账与恢复推进，故 `configure_plugins` 会在 `[transaction_manager].transaction_recovery`
为空时下发 `poll`；多服务同进程时注册表已冻结，登记失败必须**回落不启用**而不是装配期报错。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import FastAPI

from bms_core.core.config import Settings, get_settings
from bms_core.core.plugin import PluginRegistry
from bms_txn import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_txn.api.router import api_router
from bms_txn.domains.txn.services.driver import BranchDriver, HttpBranchDriver
from bms_txn.domains.txn.services.recovery_poll import POLL_PROVIDER_NAME
from bms_txn.main import ApplicationFactory
from tests_support.service_cases import ServiceUnitCase, TxnCase

pytestmark = pytest.mark.kiwi_id(3486)


class TestFactoryDeclaration(ServiceUnitCase):
    """工厂类声明（不取应用，纯声明断言）。"""

    async def test_service_identity(self) -> None:
        """服务标识 / 标题 / 版本 / 契约版本取自包声明。"""
        factory = ApplicationFactory()

        assert factory.service_name == SERVICE_NAME == "txn"
        assert factory.service_title == SERVICE_TITLE
        assert factory.version == __version__
        assert factory.contract_version == CONTRACT_VERSION

    async def test_service_routers_only_api_router(self) -> None:
        """业务路由清单只含聚合路由（探针路由由基座统一挂载，不在此重复登记）。"""
        routers = ApplicationFactory().service_routers()

        assert list(routers) == [api_router]

    async def test_prepare_settings_keeps_registry_choice(self) -> None:
        """就绪探针缺省不启用外部依赖检查：空值保持空、显式配置原样保留。"""
        probe = get_settings().model_copy(deep=True)
        probe.health_check_registry.provider = ""

        ApplicationFactory().prepare_settings(probe)

        assert probe.health_check_registry.provider == ""

        explicit = get_settings().model_copy(deep=True)
        explicit.health_check_registry.provider = "local"

        ApplicationFactory().prepare_settings(explicit)

        assert explicit.health_check_registry.provider == "local"

    async def test_configure_plugins_installs_poll_recovery(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """注册表可登记且未显式配置时，下发 `poll`（TM 是唯一消费该端口的服务）。"""
        from bms_txn.domains.txn.services import recovery_poll

        writable = PluginRegistry()
        monkeypatch.setattr(recovery_poll, "default_plugin_registry", lambda: writable)
        monkeypatch.setattr(recovery_poll, "_REGISTERED_REGISTRIES", _empty_registries())
        monkeypatch.setattr(recovery_poll, "register_plugin", _recorder(writable))

        settings = _with_recovery("")

        ApplicationFactory().configure_plugins(cast("FastAPI", SimpleNamespace(state=SimpleNamespace())), settings)

        assert settings.transaction_manager.transaction_recovery == POLL_PROVIDER_NAME
        assert writable.is_built is False
        assert len(writable._explicit) == 1  # pyright: ignore[reportPrivateUsage]

    async def test_configure_plugins_respects_explicit_choice(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """显式配置（含 `null`）一律尊重，不覆盖为 `poll`。"""
        from bms_txn.domains.txn.services import recovery_poll

        writable = PluginRegistry()
        monkeypatch.setattr(recovery_poll, "default_plugin_registry", lambda: writable)
        monkeypatch.setattr(recovery_poll, "_REGISTERED_REGISTRIES", _empty_registries())
        monkeypatch.setattr(recovery_poll, "register_plugin", _recorder(writable))

        settings = _with_recovery("null")

        ApplicationFactory().configure_plugins(cast("FastAPI", SimpleNamespace(state=SimpleNamespace())), settings)

        assert settings.transaction_manager.transaction_recovery == "null"

    async def test_configure_plugins_is_idempotent_per_registry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """同一注册表只登记一次（按实例幂等）：重复装配不重复登记、仍下发 `poll`。"""
        from bms_txn.domains.txn.services import recovery_poll

        writable = PluginRegistry()
        monkeypatch.setattr(recovery_poll, "default_plugin_registry", lambda: writable)
        monkeypatch.setattr(recovery_poll, "_REGISTERED_REGISTRIES", _empty_registries())
        monkeypatch.setattr(recovery_poll, "register_plugin", _recorder(writable))
        settings = _with_recovery("")
        app = cast("FastAPI", SimpleNamespace(state=SimpleNamespace()))

        ApplicationFactory().configure_plugins(app, settings)
        ApplicationFactory().configure_plugins(app, _with_recovery(""))

        assert len(writable._explicit) == 1  # pyright: ignore[reportPrivateUsage]

    async def test_configure_plugins_falls_back_when_registry_frozen(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """注册表已冻结时登记失败：不下发 `poll`（回落 `null` 不启用），装配不报错。"""
        from bms_core.core.exceptions import PluginError
        from bms_txn.domains.txn.services import recovery_poll

        def _frozen(*_args: object) -> None:
            """模拟「注册表已构建」的登记拒绝。

            Args:
                *_args: 登记参数（忽略）。

            Raises:
                PluginError: 恒定抛出（真实实现同口径）。
            """
            raise PluginError("插件注册表已构建，运行期只读，禁止再登记")

        monkeypatch.setattr(recovery_poll, "default_plugin_registry", lambda: PluginRegistry())
        monkeypatch.setattr(recovery_poll, "_REGISTERED_REGISTRIES", _empty_registries())
        monkeypatch.setattr(recovery_poll, "register_plugin", _frozen)

        settings = _with_recovery("")

        ApplicationFactory().configure_plugins(cast("FastAPI", SimpleNamespace(state=SimpleNamespace())), settings)

        assert settings.transaction_manager.transaction_recovery == ""

    async def test_configure_service_builds_http_driver(self) -> None:
        """服务装配把分支驱动挂到 `state.branch_driver`（经参与端点 HTTP 驱动）。"""
        app = SimpleNamespace(state=SimpleNamespace())
        settings = get_settings().model_copy(deep=True)

        ApplicationFactory().configure_service(cast("FastAPI", app), settings)

        assert isinstance(app.state.branch_driver, HttpBranchDriver)
        assert isinstance(app.state.branch_driver, BranchDriver)


class TestAssembledApp(TxnCase):
    """装配态应用：根路由、探针与鉴权闸门。"""

    async def test_root_returns_service_info(self) -> None:
        """根路由回服务中文名与版本（装配自同一份包声明）。"""
        response = await self.http.get("/")

        assert response.status_code == 200
        assert response.json()["data"] == {"name": SERVICE_TITLE, "version": __version__}

    async def test_health_probes_ready(self) -> None:
        """`/healthz` 与 `/readyz` 均由基座挂载（就绪探针缺省不查外部依赖）。"""
        alive = await self.http.get("/healthz")
        ready = await self.http.get("/readyz")

        assert alive.status_code == 200
        assert alive.json()["service"] == SERVICE_NAME
        assert ready.status_code == 200

    async def test_user_ticket_cannot_reach_business_api(self) -> None:
        """业务面只认服务身份：用户令牌一律 401（`20001` 票据验签失败）。"""
        response = await self.http.get("/api/v1/txn/global/gt1")

        assert response.status_code == 401
        assert response.json()["code"] == 20001

    async def test_real_system_checks_use_production_providers(self) -> None:
        """真实服务进程的就绪探针检查真实 Redis / 数据库 / 服务目录（非测试关闭项）。"""
        ready = await self.http.get("/readyz")

        assert ready.status_code == 200
        checks = ready.json()["checks"]
        for name in ("redis", "database", "catalog"):
            assert name in checks
            assert checks[name]["ok"] is True


def _with_recovery(value: str) -> Settings:
    """取一份「恢复器实现已置为 `value`」的配置副本（不改全局配置）。

    Args:
        value: `[transaction_manager].transaction_recovery` 取值（空串 / `null` / `poll`）。

    Returns:
        Settings: 深拷贝配置副本。
    """
    base = get_settings()
    section = base.transaction_manager.model_copy(update={"transaction_recovery": value})
    return base.model_copy(update={"transaction_manager": section})


def _empty_registries() -> object:
    """构造空的「已登记注册表」清单（与真实实现同类型，供模块符号替换）。

    Returns:
        object: 空插入序列表。
    """
    from bms_core.core.concurrent import ConcurrentStableList

    return ConcurrentStableList()


def _recorder(registry: PluginRegistry) -> object:
    """构造「可登记」的登记函数（把实现写进给定注册表，返回 None）。

    Args:
        registry: 目标注册表（未构建即可写）。

    Returns:
        object: 三参登记函数（`plugin_key` / `plugin_name` / `impl`）。
    """

    def _register(plugin_key: str, plugin_name: str, impl: object) -> None:
        """登记实现（直接透传给给定注册表）。

        Args:
            plugin_key: 能力域键。
            plugin_name: 实现名。
            impl: 实现类或零参工厂。
        """
        registry.register(plugin_key, plugin_name, impl)  # pyright: ignore[reportArgumentType]

    return _register
