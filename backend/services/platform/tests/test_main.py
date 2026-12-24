"""平台应用工厂（Kiwi 3069）：声明、配置钩子两态、路由与消费组、专属 state。

配置钩子只做「缺省即补、显式配置一律尊重」——联调期要能经配置文件回退占位实现，所以显式值
（含 `null`）必须原样保留。用例在**配置副本**上验证两态，不碰进程级 `get_settings()`。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.audit.db_capturer import DbAuditCapturer
from bms_core.audit.tables import is_audited_table, reset_audited_tables
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings, get_settings
from bms_core.events.consumer_records import EventConsumerRecord
from bms_core.permission.rbac import RBAC_PROVIDER_NAME
from bms_core.scope.rbac import RBAC_DATA_SCOPE_NAME
from bms_platform import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_platform.api.router import api_router
from bms_platform.domains.permission_meta.icon.registry import DB_ICON_PROVIDER
from bms_platform.main import AUDITED_TABLES_PLATFORM, ApplicationFactory
from bms_platform.services.demo_service import DemoService
from tests_support.cases import PlatformCase, PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3069)

_ALL_PROVIDER_SECTIONS = (
    "permission",
    "data_scope",
    "icon_registry",
    "hash_chain",
    "audit",
    "preference",
    "help_content",
)
"""配置钩子会补齐 provider 的七个配置段。"""


def _settings_with(**providers: str) -> Settings:
    """按「配置段 → provider」构造配置副本（不改进程级设置）。

    Args:
        **providers: 配置段名 → provider 值。

    Returns:
        Settings: 配置副本。
    """
    base = get_settings()
    update: ConcurrentStableDict[str, Any] = ConcurrentStableDict()
    for section_name, provider in providers.items():
        section = getattr(base, section_name).model_copy(update={"provider": provider})
        update.set(section_name, section)
    return base.model_copy(update=dict(update))


class TestFactoryDeclaration(PlatformUnitCase):
    """工厂类声明。"""

    def test_service_identity(self) -> None:
        """服务标识 / 标题 / 版本 / 契约版本取自包声明。"""
        factory = ApplicationFactory()

        assert factory.service_name == SERVICE_NAME == "platform"
        assert factory.service_title == SERVICE_TITLE
        assert factory.version == __version__
        assert factory.contract_version == CONTRACT_VERSION

    def test_service_routers_have_api_router(self) -> None:
        """业务路由清单只含平台聚合路由（探针由基座挂载）。"""
        routers = ApplicationFactory().service_routers()

        assert list(routers) == [api_router]

    def test_startup_hooks_order(self) -> None:
        """校验前只做平台声明自举；启动钩子五项按声明 → 授权 → 拓扑 → 分片 → 表单定制排列。"""
        factory = ApplicationFactory()
        pre = list(factory.pre_validation_hooks())
        hooks = list(factory.startup_hooks())

        assert len(pre) == 1
        assert pre[0].__name__ == "bootstrap_platform_declarations"
        assert [hook.__name__ for hook in hooks] == [
            "bootstrap_job_types",
            "bootstrap_capability_grants",
            "bootstrap_tenant_topologies",
            "bootstrap_audit_shards",
            "bind_form_design_resolvers",
        ]

    def test_event_consumer_records(self) -> None:
        """平台自持两个消费组（作业监控投影 + 审计链落库），每条声明都有组名与事件类型。"""
        records = list(ApplicationFactory().event_consumer_records())

        assert records
        for record in records:
            assert isinstance(record, EventConsumerRecord)
            assert record.consumer
            assert record.event_type
            assert callable(record.handler_factory)


class TestConfigHooks(PlatformUnitCase):
    """两个配置钩子的缺省 / 显式两态。"""

    def test_prepare_settings_fills_defaults(self) -> None:
        """provider 为空时补齐平台缺省实现。"""
        settings = _settings_with(**{name: "" for name in _ALL_PROVIDER_SECTIONS})

        ApplicationFactory().prepare_settings(settings)

        assert settings.permission.provider == RBAC_PROVIDER_NAME
        assert settings.data_scope.provider == RBAC_DATA_SCOPE_NAME
        assert settings.icon_registry.provider == DB_ICON_PROVIDER
        assert settings.hash_chain.provider == "sha256"
        assert settings.audit.provider == DbAuditCapturer.plugin_name
        assert settings.preference.provider == "sql"
        reset_audited_tables()

    def test_prepare_settings_keeps_explicit(self) -> None:
        """显式配置（含 `null`）一律尊重，不被缺省值覆盖。"""
        settings = _settings_with(**{name: "null" for name in _ALL_PROVIDER_SECTIONS})

        ApplicationFactory().prepare_settings(settings)

        assert settings.permission.provider == "null"
        assert settings.data_scope.provider == "null"
        assert settings.icon_registry.provider == "null"
        assert settings.hash_chain.provider == "null"
        assert settings.audit.provider == "null"
        assert settings.preference.provider == "null"
        reset_audited_tables()

    def test_prepare_settings_registers_sys_backup_task_audit(self) -> None:
        """装载期把 `sys_backup_task` 纳入字段级审计；`sys_backup_log` 不纳入。"""
        factory = ApplicationFactory()
        probe = get_settings().model_copy(deep=True)
        try:
            factory.prepare_settings(probe)
            assert list(AUDITED_TABLES_PLATFORM) == ["sys_backup_task"]
            assert is_audited_table("sys_backup_task") is True
            assert is_audited_table("sys_backup_log") is False
        finally:
            reset_audited_tables()

    def test_configure_plugins_help_content_two_states(self) -> None:
        """帮助内容侧实现：缺省置 `db`，显式值原样保留。"""
        factory = ApplicationFactory()
        empty = _settings_with(help_content="")
        explicit = _settings_with(help_content="null")

        factory.configure_plugins(cast("Any", None), empty)
        factory.configure_plugins(cast("Any", None), explicit)

        assert empty.help_content.provider == "db"
        assert explicit.help_content.provider == "null"


class TestAssembledState(PlatformCase):
    """装配期已落地的平台专属 state（只读断言，不改装配结果）。"""

    def test_service_state_is_platform_specific(self) -> None:
        """demo 服务、分支处理器与角色工厂都已挂到平台应用 state（按服务工厂真实装配一次）。"""
        app = ApplicationFactory().create()
        state = app.state

        assert isinstance(state.demo_service, DemoService)
        assert state.branch_handlers.ops()
        assert callable(state.role_resolvers_factory)
        assert callable(state.role_grant_factory)

    def test_plugin_providers_frozen_snapshot(self) -> None:
        """插件 provider 快照含存储与权限等关键能力键。"""
        providers = self.app.state.plugin_providers

        assert providers["outbox_store"]
        assert providers["permission"]
