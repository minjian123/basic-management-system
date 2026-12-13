"""导入按定义选库与权限集合（16-5）：平台库 / 租户库、单码 / 双码。"""

# pyright: reportPrivateUsage=false
# 理由：`_target_uow` 是纯选择逻辑（无副作用），直接断言比经整条预检更短。

from __future__ import annotations

import pytest

from bms_core.audit.null import NullAuditCapturer
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.config.cache import MemoryConfigCacheRegion
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.outbox.store import SqlOutboxStore
from bms_platform.domains.help.imports import HelpMetaImportDefinition
from bms_platform.domains.help.services.imports import HelpImportService
from bms_platform.domains.import_export.services.imports import ImportService
from bms_platform.domains.menu_form.imports import MenuImportDefinition
from bms_platform.domains.platform_config.imports import ConfigImportDefinition
from bms_platform.domains.platform_config.repositories.config import ConfigRepository
from bms_platform.domains.platform_config.services.config import ConfigAdminService
from bms_platform.wiring import build_menu_service
from tests_support.cases import PlatformDualDbCase

pytestmark = pytest.mark.kiwi_id(3537)


class TestDbScope(PlatformDualDbCase):
    """定义目标库声明与工作单元选择。"""

    def menu_definition(self) -> MenuImportDefinition:
        """菜单定义。"""
        return MenuImportDefinition(
            service_factory=lambda session, uow: build_menu_service(
                uow=uow, outbox=SqlOutboxStore(), cache=MemoryCacheRegion(), audit=NullAuditCapturer()
            )
        )

    def config_definition(self) -> ConfigImportDefinition:
        """参数定义。"""
        return ConfigImportDefinition(
            service_factory=lambda session, uow: ConfigAdminService(
                ConfigRepository(session), uow, cache=MemoryConfigCacheRegion(), audit=NullAuditCapturer()
            )
        )

    def help_definition(self) -> HelpMetaImportDefinition:
        """帮助元数据定义。"""
        return HelpMetaImportDefinition(
            service_factory=lambda session: HelpImportService(
                session=session,
                platform_session=self.platform_session,
                cache=MemoryCacheRegion(),
                audit=NullAuditCapturer(),
            )
        )

    async def test_scope_declarations(self) -> None:
        """菜单落平台库；参数与帮助落租户库。"""
        assert self.menu_definition().db_scope == "platform"
        assert self.config_definition().db_scope == "tenant"
        assert self.help_definition().db_scope == "tenant"

    async def test_target_uow_follows_definition_scope(self) -> None:
        """编排按定义返回对应工作单元。"""
        tenant_uow = DbUnitOfWork(self.session)
        platform_uow = DbUnitOfWork(self.platform_session)

        assert ImportService._target_uow(self.menu_definition(), tenant_uow, platform_uow) is platform_uow
        assert ImportService._target_uow(self.config_definition(), tenant_uow, platform_uow) is tenant_uow
        assert ImportService._target_uow(self.help_definition(), tenant_uow, platform_uow) is tenant_uow

    async def test_permission_codes(self) -> None:
        """菜单双码、参数 / 帮助单码，去重保序。"""
        assert list(self.menu_definition().permission_codes()) == ["menu:create", "menu:update"]
        assert list(self.config_definition().permission_codes()) == ["config:manage"]
        assert list(self.help_definition().permission_codes()) == ["help:manage"]
