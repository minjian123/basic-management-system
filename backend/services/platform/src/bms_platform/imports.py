"""平台导入定义装配（服务根，`shared_paths`）：把业务定义与所有者域写服务接起来。

**为什么在服务根**：导入域不能直接 import 各业务域实现（D1）；定义本身在各自域内，写服务
由本装配面构造后注入。API 与作业 worker 共用同一装配函数。

三类业务定义（菜单 / 参数 / 帮助元数据）复用既有导入框架；菜单定义目标库为平台库，
参数与帮助为租户库（`BaseImportDefinition.db_scope`），装配面同时提供两个库的会话/工作单元入口。
"""

from __future__ import annotations

from bms_core.audit.base import AuditCapturer
from bms_core.cache.base import CacheRegion
from bms_core.config.base import BaseConfigSource, ConfigCacheRegion
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.outbox.base import BaseOutboxStore
from bms_core.password.base import BasePasswordPolicy
from bms_core.security.base import BasePasswordHasher
from bms_core.servicecall.base import BaseServiceClient
from bms_core.transfer.definition import ImportDefinitionRegistry
from bms_platform.domains.help.imports import HelpMetaImportDefinition
from bms_platform.domains.help.services.imports import HelpImportService
from bms_platform.domains.menu_form.imports import MenuImportDefinition
from bms_platform.domains.menu_form.services.menu import MenuFormService
from bms_platform.domains.platform_config.imports import ConfigImportDefinition
from bms_platform.domains.platform_config.repositories.config import ConfigRepository
from bms_platform.domains.platform_config.services.config import ConfigAdminService
from bms_platform.domains.role.imports import RoleImportDefinition
from bms_platform.domains.role.repositories.role import RoleRepository, UserRoleRepository
from bms_platform.domains.role.services.role import RoleService
from bms_platform.domains.user.imports import UserImportDefinition
from bms_platform.domains.user.repositories.account_lock import AccountLockRepository
from bms_platform.domains.user.repositories.user import UserRepository
from bms_platform.domains.user.services.user_sessions import UserSessionClient
from bms_platform.domains.user.services.users_admin import UserAdminService
from bms_platform.wiring import build_menu_service, role_assignment, role_query

__all__ = ["build_import_definitions"]


def build_import_definitions(
    *,
    hasher: BasePasswordHasher,
    policy: BasePasswordPolicy,
    outbox: BaseOutboxStore,
    service_client: BaseServiceClient,
    audit: AuditCapturer | None,
    config: BaseConfigSource,
    cache: CacheRegion,
    config_cache: ConfigCacheRegion,
    platform_session: DbSession,
) -> ImportDefinitionRegistry:
    """构造平台导入定义（users / roles / menus / configs / help-meta）。

    Args:
        hasher: 口令哈希器（用户建号）。
        policy: 密码策略（用户预检 / 建号）。
        outbox: 事务性发件箱（用户 / 菜单事件）。
        service_client: 服务间调用客户端（用户会话失效）。
        audit: 审计捕获器（None 表示不记录）。
        config: 系统参数取数（角色码格式）。
        cache: 缓存域（菜单树失效、帮助内容版本）。
        config_cache: 系统参数缓存域（参数写后失效）。
        platform_session: 平台库会话（帮助锚点只读）。

    Returns:
        ImportDefinitionRegistry: 已登记五类定义的注册表。
    """

    def user_service(session: DbSession, uow: UnitOfWork) -> UserAdminService:
        """构造用户完整域服务（与 `POST /users` 同口径）。"""
        return UserAdminService(
            session,
            uow,
            UserRepository(session),
            role_assignment(session),
            role_query(session),
            AccountLockRepository(session),
            hasher,
            policy,
            outbox,
            UserSessionClient(service_client),
        )

    def role_service(session: DbSession, uow: UnitOfWork) -> RoleService:
        """构造角色服务。"""
        return RoleService(RoleRepository(session), UserRoleRepository(session), uow, config)

    def menu_service(session: DbSession, uow: UnitOfWork) -> MenuFormService:
        """构造菜单表单服务（平台库会话 / 工作单元）。"""
        del session
        return build_menu_service(uow=uow, outbox=outbox, cache=cache, audit=audit)

    def config_service(session: DbSession, uow: UnitOfWork) -> ConfigAdminService:
        """构造系统参数管理服务（租户库会话 / 工作单元）。"""
        return ConfigAdminService(ConfigRepository(session), uow, cache=config_cache, audit=audit)

    def help_service(session: DbSession) -> HelpImportService:
        """构造帮助元数据导入服务（租户库写 + 平台库锚点只读）。"""
        return HelpImportService(session=session, platform_session=platform_session, cache=cache, audit=audit)

    registry = ImportDefinitionRegistry()
    registry.register(UserImportDefinition(service_factory=user_service, policy=policy, audit=audit))
    registry.register(RoleImportDefinition(service_factory=role_service, audit=audit))
    registry.register(MenuImportDefinition(service_factory=menu_service))
    registry.register(ConfigImportDefinition(service_factory=config_service))
    registry.register(HelpMetaImportDefinition(service_factory=help_service))
    return registry
