"""导入预检端点与定义列集（16-5）：不写库 / 截断 / 权限 / 按定义选库。"""

# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownParameterType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false
# 理由：端点直调路径用动态依赖壳（`SimpleNamespace`）与路由对象，openpyxl 无类型存根。

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy import func, select

from bms_core.audit.null import NullAuditCapturer
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.config.cache import MemoryConfigCacheRegion
from bms_core.config.models import SysConfig
from bms_core.config.null import NullConfigSource
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ImportFileInvalidError, ImportFileTooLargeError
from bms_core.core.exceptions import PermissionError as BmsPermissionError
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.idempotency.null import NullIdempotencyStore
from bms_core.jobs.runner import JobRunner
from bms_core.models.job import SysJob
from bms_core.models.platform.help import SysHelpArticle
from bms_core.outbox.store import SqlOutboxStore
from bms_core.password.null import NullPasswordPolicy
from bms_core.permission.null import NullPermissionChecker
from bms_core.ratelimit.null import NullRateLimiter
from bms_core.security.null import NullPasswordHasher
from bms_core.servicecall.null import NullServiceClient
from bms_core.storage.local import LocalObjectStorage
from bms_core.transfer.definition import ImportDefinitionRegistry
from bms_core.transfer.limits import ImportLimits
from bms_core.transfer.openpyxl import OpenpyxlImporter
from bms_core.transfer.source import ObjectStorageImportSourceStore
from bms_platform.domains.help.imports import HelpMetaImportDefinition
from bms_platform.domains.help.services.imports import HelpImportService
from bms_platform.domains.import_export.api.imports import build_import_router
from bms_platform.domains.import_export.services.imports import ImportExecutor, ImportService
from bms_platform.domains.menu_form.imports import MenuImportDefinition
from bms_platform.domains.menu_form.repositories.menu import MenuRepository
from bms_platform.domains.platform_config.imports import ConfigImportDefinition
from bms_platform.domains.platform_config.repositories.config import ConfigRepository
from bms_platform.domains.platform_config.services.config import ConfigAdminService
from bms_platform.wiring import build_menu_service
from tests_support.cases import PlatformDualDbCase
from tests_support.import_export import build_import_rows_file

pytestmark = pytest.mark.kiwi_id(3537)


def _unused_runner() -> JobRunner:
    """预检不应提交作业：被调用即失败。"""
    raise AssertionError("预检不得提交作业")


class _DenyChecker(NullPermissionChecker):
    """拒绝一切权限码（验证预检与执行同口径）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def check(self, code: str) -> bool:
        """恒拒绝。"""
        return False


class _PrecheckCase(PlatformDualDbCase):
    """预检用例共用装配。"""

    def service(
        self,
        definition: object,
        *,
        limits: ImportLimits | None = None,
        checker: NullPermissionChecker | None = None,
    ) -> ImportService:
        """构造导入编排（预检不触存储 / 幂等 / 作业）。"""
        registry = ImportDefinitionRegistry()
        registry.register(cast("object", definition))  # type: ignore[arg-type]
        effective = limits if limits is not None else ImportLimits()
        executor = ImportExecutor(
            definitions=registry,
            importer=OpenpyxlImporter(),
            limits=effective,
            config=NullConfigSource(),
            audit=NullAuditCapturer(),
            quota=None,
        )
        return ImportService(
            executor=executor,
            source_store=ObjectStorageImportSourceStore(LocalObjectStorage(root=self.workdir)),
            idempotency=NullIdempotencyStore(),
            runner_factory=_unused_runner,
            cache=MemoryCacheRegion(),
            limits=effective,
            checker=checker,
        )

    def config_definition(self) -> ConfigImportDefinition:
        """参数定义（域内服务工厂）。"""
        return ConfigImportDefinition(
            service_factory=lambda session, uow: ConfigAdminService(
                ConfigRepository(session),
                uow,
                cache=MemoryConfigCacheRegion(),
                audit=NullAuditCapturer(),
            )
        )

    def menu_definition(self) -> MenuImportDefinition:
        """菜单定义（平台库服务工厂）。"""
        return MenuImportDefinition(
            service_factory=lambda session, uow: build_menu_service(
                uow=uow,
                outbox=SqlOutboxStore(),
                cache=MemoryCacheRegion(),
                audit=NullAuditCapturer(),
            )
        )

    def help_definition(self) -> HelpMetaImportDefinition:
        """帮助元数据定义（租户库写 + 平台库锚点读）。"""
        return HelpMetaImportDefinition(
            service_factory=lambda session: HelpImportService(
                session=session,
                platform_session=self.platform_session,
                cache=MemoryCacheRegion(),
                audit=NullAuditCapturer(),
            )
        )

    async def job_count(self) -> int:
        """租户库作业行数（保留作诊断，不作为断言口径）。"""
        return int((await self.session.execute(select(func.count()).select_from(SysJob))).scalar_one())


class _Upload:
    """上传文件替身（预检端点只需 filename / read）。"""

    def __init__(self, data: bytes, filename: str) -> None:
        self._data = data
        self.filename = filename

    async def read(self) -> bytes:
        """取文件字节。"""
        return self._data


class TestPrecheckEndpoint(_PrecheckCase):
    """预检端点直调用例。"""

    def _endpoint(self) -> Any:
        """构造路由并取预检端点函数。"""
        definition = self.config_definition()

        def factory(**kwargs: object) -> ImportDefinitionRegistry:
            del kwargs
            registry = ImportDefinitionRegistry()
            registry.register(definition)
            return registry

        router = build_import_router(definitions_factory=factory, runner_factory=_unused_runner)
        for route in router.routes:
            if getattr(route, "path", "") == "/imports/{biz}/precheck":
                return route.endpoint
        raise AssertionError("预检端点未注册")

    def _deps(self) -> Any:
        """构造端点依赖（与 `_ImportDeps` 字段一致）。"""
        from types import SimpleNamespace

        return SimpleNamespace(
            uow=DbUnitOfWork(self.session),
            platform_uow=DbUnitOfWork(self.platform_session),
            importer=OpenpyxlImporter(),
            storage=LocalObjectStorage(root=self.workdir),
            idempotency=NullIdempotencyStore(),
            config=NullConfigSource(),
            cache=MemoryCacheRegion(),
            config_cache=MemoryConfigCacheRegion(),
            permission=NullPermissionChecker(),
            audit=NullAuditCapturer(),
            outbox=SqlOutboxStore(),
            hasher=NullPasswordHasher(),
            policy=NullPasswordPolicy(),
            client=NullServiceClient(),
            limiter=NullRateLimiter(),
            definitions_factory=lambda **kwargs: ImportDefinitionRegistry(),
            runner_factory=_unused_runner,
        )

    async def test_precheck_endpoint_returns_counts(self) -> None:
        """端点直调：返回统计与截断标识（薄包装与 service 同口径）。"""
        definition = self.config_definition()
        rows = ConcurrentStableList((ConcurrentStableList(("Bad-Key", "", "1", "enabled", "")),))
        data = build_import_rows_file(rows, columns=definition.columns)
        deps = self._deps()
        deps.definitions_factory = self._factory(definition)

        result = await self._endpoint()(biz="configs", file=_Upload(data, "configs.xlsx"), deps=deps)

        assert result.data.total == 1
        assert result.data.invalid_count == 1

    @staticmethod
    def _factory(definition: ConfigImportDefinition):
        """构造返回固定定义的工厂（端点与 service 共用）。"""

        def factory(**kwargs: object) -> ImportDefinitionRegistry:
            del kwargs
            registry = ImportDefinitionRegistry()
            registry.register(definition)
            return registry

        return factory


class TestPrecheck(_PrecheckCase):
    """预检：同校验链、不写库、截断、权限、按定义选库。"""

    async def test_config_precheck_reports_errors_without_writing(self) -> None:
        """参数预检：行数 / 错误行号正确，且本用例命名空间的参数行未写入。"""
        definition = self.config_definition()
        key = f"{self.ns.prefix}.precheck"
        rows = ConcurrentStableList(
            (
                ConcurrentStableList((key, "预检参数", "100", "enabled", "备注")),
                ConcurrentStableList(("Bad-Key", "", "1", "enabled", "")),
            )
        )
        data = build_import_rows_file(rows, columns=definition.columns)
        service = self.service(definition)

        result = await service.precheck(
            biz="configs",
            data=data,
            file_name="configs.xlsx",
            uow=DbUnitOfWork(self.session),
            platform_uow=DbUnitOfWork(self.platform_session),
        )

        assert result.total == 2
        assert result.valid_count == 1
        assert result.invalid_count == 1
        assert result.errors[0].row == 3
        assert result.truncated is False
        written = (await self.session.execute(select(SysConfig).where(SysConfig.config_key == key))).scalars().first()
        assert written is None

    async def test_precheck_truncates_errors_by_limit(self) -> None:
        """错误条数按 `import.precheck.error_limit` 截断并置 truncated。"""
        definition = self.config_definition()
        rows = ConcurrentStableList(
            (
                ConcurrentStableList(("Bad-1", "", "1", "enabled", "")),
                ConcurrentStableList(("Bad-2", "", "1", "enabled", "")),
            )
        )
        data = build_import_rows_file(rows, columns=definition.columns)
        service = self.service(definition, limits=ImportLimits(precheck_error_limit=1))

        result = await service.precheck(
            biz="configs",
            data=data,
            file_name="configs.xlsx",
            uow=DbUnitOfWork(self.session),
            platform_uow=DbUnitOfWork(self.platform_session),
        )

        assert result.invalid_count == 2
        assert len(result.errors) == 1
        assert result.truncated is True

    async def test_precheck_rejects_non_xlsx_and_oversized(self) -> None:
        """预检沿用上传安全口径：非 xlsx 与超限文件直接拒绝。"""
        definition = self.config_definition()
        with pytest.raises(ImportFileInvalidError):
            await self.service(definition).precheck(
                biz="configs",
                data=b"not-xlsx",
                file_name="configs.csv",
                uow=DbUnitOfWork(self.session),
                platform_uow=DbUnitOfWork(self.platform_session),
            )
        with pytest.raises(ImportFileTooLargeError):
            await self.service(definition, limits=ImportLimits(max_size=1)).precheck(
                biz="configs",
                data=b"xx",
                file_name="configs.xlsx",
                uow=DbUnitOfWork(self.session),
                platform_uow=DbUnitOfWork(self.platform_session),
            )

    async def test_precheck_with_empty_keys_reports_required_error(self) -> None:
        """全行参数键为空仍先做预取（空键列表），再按必填报行级错误。"""
        definition = self.config_definition()
        rows = ConcurrentStableList((ConcurrentStableList(("", "名", "1", "enabled", "")),))
        data = build_import_rows_file(rows, columns=definition.columns)

        result = await self.service(definition).precheck(
            biz="configs",
            data=data,
            file_name="configs.xlsx",
            uow=DbUnitOfWork(self.session),
            platform_uow=DbUnitOfWork(self.platform_session),
        )

        assert result.total == 1
        assert result.invalid_count == 1

    async def test_precheck_requires_business_write_permission(self) -> None:
        """缺业务写权限即拒绝（与执行同口径）。"""
        definition = self.config_definition()
        data = build_import_rows_file(
            ConcurrentStableList((ConcurrentStableList(("import.precheck.error_limit", "", "1", "enabled", "")),)),
            columns=definition.columns,
        )
        service = self.service(definition, checker=_DenyChecker())

        with pytest.raises(BmsPermissionError):
            await service.precheck(
                biz="configs",
                data=data,
                file_name="configs.xlsx",
                uow=DbUnitOfWork(self.session),
                platform_uow=DbUnitOfWork(self.platform_session),
            )

    async def test_menu_precheck_uses_platform_db(self) -> None:
        """菜单定义 `db_scope=platform`：预检读平台库、行序父路径可解析、不写库。"""
        definition = self.menu_definition()
        parent = f"/{self.ns.code('parent')}"
        child = f"/{self.ns.code('child')}"
        rows = ConcurrentStableList(
            (
                ConcurrentStableList((parent, "父菜单", "", "", "", "", "0", "false", "enabled", "", "", "")),
                ConcurrentStableList((child, "子菜单", "Child", parent, "", "", "1", "false", "enabled", "", "", "")),
            )
        )
        data = build_import_rows_file(rows, columns=definition.columns)
        service = self.service(definition)

        result = await service.precheck(
            biz="menus",
            data=data,
            file_name="menus.xlsx",
            uow=DbUnitOfWork(self.session),
            platform_uow=DbUnitOfWork(self.platform_session),
        )

        assert result.total == 2
        assert result.valid_count == 2
        assert result.invalid_count == 0
        repo = MenuRepository(self.platform_session)
        assert await repo.get_by_path(parent) is None
        assert await repo.get_by_path(child) is None

    async def test_help_precheck_reports_category_error_without_writing(self) -> None:
        """帮助预检：分类不存在按行号回执，本用例的文章行未写入。"""
        definition = self.help_definition()
        source_key = f"{self.ns.prefix}-art"
        rows = ConcurrentStableList(
            (
                ConcurrentStableList(
                    (
                        source_key,
                        f"{self.ns.code('ghost_cat')}",
                        "标题",
                        "",
                        "",
                        "draft",
                        "false",
                    )
                ),
            )
        )
        data = build_import_rows_file(rows, columns=definition.columns)
        service = self.service(definition)

        result = await service.precheck(
            biz="help-meta",
            data=data,
            file_name="help.xlsx",
            uow=DbUnitOfWork(self.session),
            platform_uow=DbUnitOfWork(self.platform_session),
        )

        assert result.invalid_count == 1
        assert result.errors[0].row == 2
        written = (
            (await self.session.execute(select(SysHelpArticle).where(SysHelpArticle.source_key == source_key)))
            .scalars()
            .first()
        )
        assert written is None

    async def test_menu_precheck_reports_row_number_for_missing_parent(self) -> None:
        """父路径不存在按 Excel 物理行号回执。"""
        definition = self.menu_definition()
        rows = ConcurrentStableList(
            (
                ConcurrentStableList(
                    (
                        f"/{self.ns.code('child')}",
                        "子菜单",
                        "",
                        f"/{self.ns.code('ghost')}",
                        "",
                        "",
                        "0",
                        "false",
                        "enabled",
                        "",
                        "",
                        "",
                    )
                ),
            )
        )
        data = build_import_rows_file(rows, columns=definition.columns)

        result = await self.service(definition).precheck(
            biz="menus",
            data=data,
            file_name="menus.xlsx",
            uow=DbUnitOfWork(self.session),
            platform_uow=DbUnitOfWork(self.platform_session),
        )

        assert result.invalid_count == 1
        assert result.errors[0].row == 2
        assert result.errors[0].column == "parent_path"
