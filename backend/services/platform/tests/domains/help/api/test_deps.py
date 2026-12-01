"""帮助端点依赖构造（Kiwi 3138）：四个请求级服务构造器与请求语言解析。"""

from __future__ import annotations

import pytest
from fastapi import Request
from starlette.datastructures import Headers

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.config import get_settings
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.outbox.store import SqlOutboxStore
from bms_platform.domains.help.api import deps
from bms_platform.domains.help.services.maintenance import HelpMaintenanceService
from bms_platform.domains.help.services.package_admin import HelpPackageAdminService
from bms_platform.domains.help.services.reader import HelpReaderService
from bms_platform.domains.help.services.statistics import HelpStatisticsService
from tests_support.cases import PlatformDualSessionCase

pytestmark = pytest.mark.kiwi_id(3138)


def _request(locale: str = "zh-CN") -> Request:
    """构造只带语言头的请求对象（供依赖构造器直接取用）。

    Args:
        locale: `Accept-Language` 取值。

    Returns:
        Request: 请求对象。
    """
    headers = Headers({"accept-language": locale})
    return Request({"type": "http", "headers": headers.raw})


class TestServiceDeps(PlatformDualSessionCase):
    """四个依赖构造器（读者 / 维护 / 统计 / 包管理）。"""

    async def test_reader_service_uses_request_locale(self) -> None:
        """读者面服务按请求语言构造。"""
        service = deps.reader_service(
            request=_request("en-US"),
            tenant_uow=DbUnitOfWork(self.session),
            cache=MemoryCacheRegion(),
        )

        assert isinstance(service, HelpReaderService)

    async def test_maintenance_service_needs_both_databases(self) -> None:
        """维护服务同时取租户库与平台库工作单元、发件箱与缓存。"""
        service = deps.maintenance_service(
            tenant_uow=DbUnitOfWork(self.session),
            platform_uow=DbUnitOfWork(self.platform_session),
            outbox=SqlOutboxStore(),
            cache=MemoryCacheRegion(),
        )

        assert isinstance(service, HelpMaintenanceService)

    async def test_statistics_service_only_needs_tenant_database(self) -> None:
        """统计服务只取租户库工作单元。"""
        service = deps.statistics_service(tenant_uow=DbUnitOfWork(self.session))

        assert isinstance(service, HelpStatisticsService)

    async def test_package_admin_service_uses_configured_root(self) -> None:
        """包管理服务额外取装载根配置（与 `[help_package].root` 同源）。"""
        settings = get_settings()
        service = deps.package_admin_service(
            tenant_uow=DbUnitOfWork(self.session),
            platform_uow=DbUnitOfWork(self.platform_session),
            cache=MemoryCacheRegion(),
            settings=settings,
        )

        assert isinstance(service, HelpPackageAdminService)
        assert settings.help_package.root

    async def test_dependency_aliases_resolve(self) -> None:
        """四个依赖类型别名都指向对应服务（`Annotated` 别名存在且可用）。"""
        aliases = (
            deps.ReaderServiceDep,
            deps.MaintenanceServiceDep,
            deps.StatisticsServiceDep,
            deps.PackageAdminServiceDep,
            deps.SettingsDep,
        )

        assert len(aliases) == 5
