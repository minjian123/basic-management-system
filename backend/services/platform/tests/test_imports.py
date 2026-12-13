"""平台导入定义装配（Kiwi 3067）：用户 / 角色两个导入定义与其写服务工厂。

导入定义在各自域内，服务根把「定义」与「所有者域写服务」接起来；本文件守注册表内容与两个工厂
能按会话真构造（只构造、不写库）。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import cast

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.config.cache import MemoryConfigCacheRegion
from bms_core.config.null import NullConfigSource
from bms_core.outbox.null import NullOutboxStore
from bms_core.password.null import NullPasswordPolicy
from bms_core.security.null import NullPasswordHasher
from bms_core.servicecall.null import NullServiceClient
from bms_core.transfer.definition import ImportDefinitionRegistry
from bms_platform.domains.help.imports import HelpMetaImportDefinition
from bms_platform.domains.help.services.imports import HelpImportService
from bms_platform.domains.menu_form.imports import MenuImportDefinition
from bms_platform.domains.menu_form.services.menu import MenuFormService
from bms_platform.domains.platform_config.imports import ConfigImportDefinition
from bms_platform.domains.platform_config.services.config import ConfigAdminService
from bms_platform.domains.role.imports import RoleImportDefinition
from bms_platform.domains.role.services.role import RoleService
from bms_platform.domains.user.imports import UserImportDefinition
from bms_platform.domains.user.services.users_admin import UserAdminService
from bms_platform.imports import build_import_definitions
from tests_support.cases import PlatformDbCase

pytestmark = pytest.mark.kiwi_id(3067)


class TestImportDefinitions(PlatformDbCase):
    """>导入定义注册表与写服务工厂。"""

    def _registry(self) -> ImportDefinitionRegistry:
        """按占位能力实现构造注册表（无外部服务、无真实策略）。

        Returns:
            ImportDefinitionRegistry: 已登记 users / roles 的注册表。
        """
        return build_import_definitions(
            hasher=NullPasswordHasher(),
            policy=NullPasswordPolicy(),
            outbox=NullOutboxStore(),
            service_client=NullServiceClient(),
            audit=None,
            config=NullConfigSource(),
            cache=MemoryCacheRegion(),
            config_cache=MemoryConfigCacheRegion(),
            platform_session=self.session,
        )

    def test_registers_users_and_roles(self) -> None:
        """注册表含五个定义，业务键、标题与写权限固定。"""
        registry = self._registry()

        assert set(registry.all()) == {"users", "roles", "menus", "configs", "help-meta"}

        users = registry.get("users")
        assert users is not None
        assert users.title == "用户"
        assert users.write_permission == "user:create"
        assert users.columns[0].key == "username"

        roles = registry.get("roles")
        assert roles is not None
        assert roles.title == "角色"
        assert roles.write_permission == "role:create"
        assert [column.key for column in roles.columns] == ["code", "name", "status"]

    def test_service_factories_build_real_services(self) -> None:
        """五个写服务工厂都能按当前会话真构造（装配面接线正确）。"""
        registry = self._registry()
        users = cast("UserImportDefinition", registry.get("users"))
        roles = cast("RoleImportDefinition", registry.get("roles"))
        menus = cast("MenuImportDefinition", registry.get("menus"))
        configs = cast("ConfigImportDefinition", registry.get("configs"))
        helps = cast("HelpMetaImportDefinition", registry.get("help-meta"))

        # 工厂本身是装配产物（无公开出口），此处直取以验证接线
        user_service = users._service_factory(self.session, self.uow)
        role_service = roles._service_factory(self.session, self.uow)
        menu_service = menus._service_factory(self.session, self.uow)
        config_service = configs._service_factory(self.session, self.uow)
        help_service = helps._service_factory(self.session)

        assert isinstance(user_service, UserAdminService)
        assert isinstance(role_service, RoleService)
        assert isinstance(menu_service, MenuFormService)
        assert isinstance(config_service, ConfigAdminService)
        assert isinstance(help_service, HelpImportService)

    def test_unknown_biz_returns_none(self) -> None:
        """未登记的业务键返回 None。"""
        assert self._registry().get("no-such-biz") is None
