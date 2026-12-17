"""平台装配面构造器（Kiwi 3070）：十六个构造器真构建、可选依赖两态、角色解析。

装配面是唯一允许跨域组合的地方（域实现只依赖 Protocol）：本文件守「每个出口都能按真会话构造出
正确类型」，不深入域内业务语义（那是各域用例的事）。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.config.null import NullConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.formdesign.import_columns import current_layout_column_resolver
from bms_core.help.null import NullHelpContentResolver
from bms_core.lock.null import NullDistributedLock
from bms_core.optionset.null import NullOptionSetRegistry
from bms_core.outbox.null import NullOutboxStore
from bms_core.permission.field import reset_field_permission_provider_factories
from bms_core.preference.null import NullPreferenceStore
from bms_core.servicecall.null import NullServiceClient
from bms_platform.domains.dashboard.services.dashboard import DashboardService
from bms_platform.domains.form_design.services.layout import FormDesignService
from bms_platform.domains.form_design.services.validator import LocalFormValidator
from bms_platform.domains.help.services.maintenance import HelpMaintenanceService
from bms_platform.domains.help.services.package_admin import HelpPackageAdminService
from bms_platform.domains.help.services.reader import HelpReaderService
from bms_platform.domains.help.services.statistics import HelpStatisticsService
from bms_platform.domains.menu_form.services.help_context import HelpContextService
from bms_platform.domains.menu_form.services.help_coverage import HelpCoverageService
from bms_platform.domains.menu_form.services.menu import MenuFormService
from bms_platform.domains.permission_meta.permission.checker import register_platform_permission
from bms_platform.domains.permission_meta.services.permission_meta import PermissionMetadataService
from bms_platform.domains.role.services.role_assignments import RoleAssignmentWriter
from bms_platform.domains.role.services.separation import SeparationGuard
from bms_platform.domains.user.repositories.user import UserRepository
from bms_platform.wiring import (
    bind_form_design_resolvers,
    build_dashboard_role_port,
    build_dashboard_service,
    build_form_design_service,
    build_help_context_service,
    build_help_coverage_service,
    build_help_maintenance_service,
    build_help_package_admin_service,
    build_help_reader_service,
    build_help_statistics_service,
    build_local_form_validator,
    build_menu_service,
    build_permission_service,
    current_form_role_types,
    role_assignment,
    role_assignment_writer,
    role_grant,
    role_query,
    role_reference,
    role_resolvers,
    separation_guard,
)
from tests_support.cases import PlatformDbCase, PlatformTenantDbCase, PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3070)

_EMPTY_PATHS: ConcurrentStableList[str] = ConcurrentStableList()
"""覆盖率台账的豁免文件清单（本文件不判豁免内容）。"""


class TestMetadataAndMenuConstructors(PlatformDbCase):
    """权限元数据与菜单表单两个装配出口（可选的租户会话两态）。"""

    def _cache(self) -> MemoryCacheRegion:
        """每用例独立缓存 Region（不串版本）。

        Returns:
            MemoryCacheRegion: 缓存 Region。
        """
        return MemoryCacheRegion(domain="wiring-test", max_items=16)

    def test_permission_service_with_and_without_tenant_session(self) -> None:
        """不探测租户引用与带了租户会话两态都能构造。"""
        plain = build_permission_service(uow=self.uow, outbox=NullOutboxStore(), cache=self._cache())
        probing = build_permission_service(
            uow=self.uow,
            outbox=NullOutboxStore(),
            cache=self._cache(),
            tenant_session=self.session,
        )

        assert isinstance(plain, PermissionMetadataService)
        assert isinstance(probing, PermissionMetadataService)

    def test_menu_service_with_and_without_tenant_session(self) -> None:
        """菜单表单服务同样按租户会话有无两态构造。"""
        plain = build_menu_service(uow=self.uow, outbox=NullOutboxStore(), cache=self._cache())
        probing = build_menu_service(
            uow=self.uow,
            outbox=NullOutboxStore(),
            cache=self._cache(),
            tenant_session=self.session,
        )

        assert isinstance(plain, MenuFormService)
        assert isinstance(probing, MenuFormService)


class TestHelpConstructors(PlatformDbCase):
    """帮助域六个构造出口（锚点索引 / 台账 / 读者 / 维护 / 统计 / 包管理）。"""

    def test_context_and_coverage(self) -> None:
        """页面内解析与覆盖率台账都按平台库会话构造。"""
        context = build_help_context_service(
            uow=self.uow,
            cache=MemoryCacheRegion(domain="wiring-help", max_items=8),
            resolver=NullHelpContentResolver(),
        )
        coverage = build_help_coverage_service(uow=self.uow, exemption_paths=_EMPTY_PATHS)

        assert isinstance(context, HelpContextService)
        assert isinstance(coverage, HelpCoverageService)

    def test_reader_maintenance_statistics_package(self) -> None:
        """读者面 / 维护 / 统计 / 包管理四个出口按租户库会话构造。"""
        cache = MemoryCacheRegion(domain="wiring-help-tenant", max_items=8)
        reader = build_help_reader_service(tenant_uow=self.uow, cache=cache, locale="zh-CN", default_locale="zh-CN")
        maintenance = build_help_maintenance_service(
            tenant_uow=self.uow, platform_uow=self.uow, outbox=NullOutboxStore(), cache=cache
        )
        statistics = build_help_statistics_service(tenant_uow=self.uow)
        package = build_help_package_admin_service(
            tenant_uow=self.uow, platform_uow=self.uow, cache=cache, root=str(self.workdir)
        )

        assert isinstance(reader, HelpReaderService)
        assert isinstance(maintenance, HelpMaintenanceService)
        assert isinstance(statistics, HelpStatisticsService)
        assert isinstance(package, HelpPackageAdminService)


class TestRoleConstructors(PlatformTenantDbCase):
    """角色域五个出入口与解析器组。"""

    def test_ports(self) -> None:
        """读面 / 授权读面 / 引用面 / 分配面四个端口实现（分配面含带守卫态）。"""
        # 端口是 Protocol（非 runtime_checkable），按实现类名断言
        assert type(role_query(self.session)).__name__ == "RoleQueryService"
        assert type(role_grant(self.session)).__name__ == "RoleGrantReader"
        assert type(role_reference(self.session)).__name__ == "RoleReferenceService"
        assert type(role_assignment(self.session)).__name__ == "RoleAssignmentService"
        guarded = role_assignment(self.session, guard=separation_guard(self.session))
        assert type(guarded).__name__ == "RoleAssignmentService"

    def test_writer_and_guard(self) -> None:
        """写入器与三权分立校验器按会话构造（校验器可无审计）。"""
        writer = role_assignment_writer(
            session=self.session,
            uow=self.uow,
            users=UserRepository(self.session),
            config=NullConfigSource(),
        )
        guard = separation_guard(self.session)

        assert isinstance(writer, RoleAssignmentWriter)
        assert isinstance(guard, SeparationGuard)

    def test_resolvers_order(self) -> None:
        """解析器组按「直接角色 → 部门 / 岗位链」顺序排列（严格开关不改变顺序）。"""
        resolvers = role_resolvers(self.session, service_client=NullServiceClient())
        strict = role_resolvers(self.session, service_client=NullServiceClient(), require_dept_post=True)

        assert [type(resolver).__name__ for resolver in resolvers] == [
            "DirectRoleResolver",
            "DeptPostRoleResolver",
        ]
        assert len(strict) == 2

    async def test_current_form_role_types(self) -> None:
        """无用户上下文返回空；有用户上下文按真实角色表取（新用户无角色）。"""
        assert not await current_form_role_types(self.uow)

        token = set_current_user_id(self.user_id())
        try:
            assert not await current_form_role_types(self.uow)
        finally:
            reset_current_user_id(token)


class TestFormDesignConstructors(PlatformTenantDbCase):
    """表单定制两个出口与导入列派生回调。"""

    def _build_service(self) -> FormDesignService:
        """按当前会话构造表单定制服务。

        Returns:
            FormDesignService: 服务实例。
        """
        return build_form_design_service(
            tenant_uow=self.uow,
            platform_uow=self.uow,
            cache=MemoryCacheRegion(domain="wiring-form", max_items=8),
            outbox=NullOutboxStore(),
            lock=NullDistributedLock(),
            option_set_registry=NullOptionSetRegistry(),
        )

    def test_form_design_service(self) -> None:
        """表单定制服务按租户库 + 平台库两会话构造（字段权限工厂已登记态）。"""
        assert isinstance(self._build_service(), FormDesignService)

    def test_form_design_service_without_field_permission_factory(self) -> None:
        """字段权限工厂未登记时服务仍可构造（该能力可选，缺省即不做字段级收窄）。"""
        reset_field_permission_provider_factories()
        try:
            assert isinstance(self._build_service(), FormDesignService)
        finally:
            register_platform_permission(get_settings())

    def test_local_form_validator(self) -> None:
        """动态校验器按同一会话构造（角色视图可为空）。"""
        validator = build_local_form_validator(
            tenant_uow=self.uow,
            platform_uow=self.uow,
            option_set_registry=NullOptionSetRegistry(),
            role_types=ConcurrentStableList(),
        )

        assert isinstance(validator, LocalFormValidator)

    async def test_layout_column_resolver_registered(self) -> None:
        """导入列派生回调由装配期登记，可按表单取列（无布局表单返回基线列集）。"""
        await bind_form_design_resolvers(None)
        resolver = current_layout_column_resolver()
        assert resolver is not None

        _keys, specs = await resolver(form_code="user", session=self.session)

        assert isinstance(specs, ConcurrentStableDict)


class TestDashboardConstructors(PlatformDbCase):
    """首页工作台两个出口。"""

    def test_dashboard_service(self) -> None:
        """工作台服务注入偏好存储与服务客户端（端口实现由装配面提供）。"""
        service = build_dashboard_service(
            tenant_uow=self.uow,
            cache=MemoryCacheRegion(domain="wiring-dashboard", max_items=8),
            preferences=NullPreferenceStore(),
            service_client=NullServiceClient(),
        )

        assert isinstance(service, DashboardService)

    def test_dashboard_role_port(self) -> None:
        """角色读面端口为工作台专用适配器（可按用户取角色）。"""
        port = build_dashboard_role_port(self.uow)

        assert callable(cast("Any", port).roles_of_user)


class TestWiringTypes(PlatformUnitCase):
    """装配出口的类型面（静态自检：导出面不全即装配期漏构造）。"""

    def test_all_builders_are_callable(self) -> None:
        """每个装配出口都是可调用对象（导出面与实现一致）。"""
        builders = (
            build_permission_service,
            build_menu_service,
            build_help_context_service,
            build_help_coverage_service,
            build_help_reader_service,
            build_help_maintenance_service,
            build_help_statistics_service,
            build_help_package_admin_service,
            build_form_design_service,
            build_local_form_validator,
            build_dashboard_service,
            build_dashboard_role_port,
            role_query,
            role_assignment,
            role_assignment_writer,
            role_grant,
            role_reference,
            separation_guard,
            role_resolvers,
        )

        assert all(callable(builder) for builder in builders)
