"""平台租户引导（Kiwi 3394）：幂等创建 / 补齐 / 失败清理与启动钩子语义。

平台租户就是「平台超管所在的租户」，全局唯一且不参与业务租户列表：引导写错会出现两个平台租户
（唯一启用兜底被打乱）或把业务租户覆盖成平台租户（配置冲突必须拒启）。建库同样以替换模块内
`provision_infrastructure` 符号驱动，用例不真建库。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pytest import MonkeyPatch

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError
from bms_core.db.session import SessionFactory
from bms_core.models.tenant.tenant import (
    TENANT_KIND_BUSINESS,
    TENANT_KIND_PLATFORM,
    TENANT_STATUS_ACTIVE,
    TENANT_STATUS_PROVISIONING,
    TENANT_STATUS_SUSPENDED,
    SysTenant,
)
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.tenant.provisioning import ProvisionOutcome
from bms_tenant.domains.tenant.repositories.tenant_registry import TenantRegistryRepository
from bms_tenant.domains.tenant.services.platform_tenant import ensure_platform_tenant, ensure_platform_tenant_row
from bms_tenant.domains.tenant.services.tenant_admin import TenantAdminService
from bms_tenant.domains.tenant.services.tenant_module import TenantModuleService
from tests_support.service_cases import TenantDbCase, TenantSessionCase
from tests_support.tenant import RecordingOutbox, seed_tenant

pytestmark = pytest.mark.kiwi_id(3394)

_INFRA = "bms_tenant.domains.tenant.services.platform_tenant.provision_infrastructure"
_PLATFORM_CODE = "platform"
_PLATFORM_NAME = "平台租户"


class _PlatformSection:
    """`[platform_tenant]` 配置桩。"""

    def __init__(self, *, auto_bootstrap: bool = True, code: str = _PLATFORM_CODE) -> None:
        """初始化。

        Args:
            auto_bootstrap: 启动钩子是否自动引导。
            code: 平台租户编码。
        """
        self.auto_bootstrap = auto_bootstrap
        self.code = code
        self.name = _PLATFORM_NAME


class _Settings:
    """应用配置桩：只提供引导读取的 `[platform_tenant]`。"""

    def __init__(self, *, auto_bootstrap: bool = True, code: str = _PLATFORM_CODE) -> None:
        """初始化。

        Args:
            auto_bootstrap: 启动钩子是否自动引导。
            code: 平台租户编码。
        """
        self.platform_tenant = _PlatformSection(auto_bootstrap=auto_bootstrap, code=code)


class _Modules:
    """模块服务桩：记录补齐调用，可按需抛错（目录不可达）。"""

    def __init__(self, *, fails: bool = False) -> None:
        """初始化。

        Args:
            fails: 补齐时是否抛错。
        """
        self._fails = fails
        self.calls: ConcurrentStableList[int] = ConcurrentStableList()

    async def open_base_modules(self, tenant_id: int, *, opened_by: int | None = None) -> None:
        """记录一次补齐（目录不可达时抛错）。

        Args:
            tenant_id: 租户主键。
            opened_by: 操作人。

        Raises:
            RuntimeError: 桩配置为失败时。
        """
        del opened_by
        if self._fails:
            raise RuntimeError("catalog unreachable")
        self.calls.add(tenant_id)


class _Admin:
    """管理服务桩：只记录事件类型（引导只用到 `enqueue_event`）。"""

    def __init__(self) -> None:
        """初始化（事件清单为空）。"""
        self.events: ConcurrentStableList[str] = ConcurrentStableList()

    async def enqueue_event(self, row: object, event_type: str, *, extra: object = None) -> None:
        """记录事件类型。

        Args:
            row: 注册行（未使用）。
            event_type: 事件类型。
            extra: 附加字段（未使用）。
        """
        del row, extra
        self.events.add(event_type)


class _Source:
    """租户源桩：记录缓存失效与版本递增调用。"""

    def __init__(self) -> None:
        """初始化（调用计数为 0）。"""
        self.invalidated: ConcurrentStableList[str] = ConcurrentStableList()
        self.bumped = 0

    async def invalidate(self, code: str | None = None, *, domain: str | None = None) -> None:
        """记录一次失效（协程口径，与本地租户源真实实现一致）。

        Args:
            code: 租户编码。
            domain: 子域名。
        """
        del domain
        self.invalidated.add(code or "")

    def bump_version(self) -> None:
        """记录一次版本递增。"""
        self.bumped += 1


class _RowCase(TenantDbCase):
    """引导内核用例共用：造数、桩与调用。"""

    source: _Source

    async def setup_layer(self) -> None:
        """开会话并清理可能存在的平台租户行（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.source = _Source()

    def settings(self, *, auto_bootstrap: bool = True, code: str = _PLATFORM_CODE) -> Settings:
        """构造配置桩（按 `Settings` 口径强转）。

        Args:
            auto_bootstrap: 启动钩子是否自动引导。
            code: 平台租户编码。

        Returns:
            Settings: 配置桩。
        """
        return cast("Settings", _Settings(auto_bootstrap=auto_bootstrap, code=code))

    async def ensure_row(
        self,
        *,
        modules: _Modules | None = None,
        admin: _Admin | None = None,
        code: str = _PLATFORM_CODE,
    ) -> tuple[bool, _Modules, _Admin]:
        """调用引导内核。

        Args:
            modules: 模块桩（None 新建）。
            admin: 管理桩（None 新建）。
            code: 平台租户编码。

        Returns:
            tuple[bool, _Modules, _Admin]: （是否完成引导, 模块桩, 管理桩）。
        """
        module_stub = modules if modules is not None else _Modules()
        admin_stub = admin if admin is not None else _Admin()
        created = await ensure_platform_tenant_row(
            session=self.session,
            settings=self.settings(code=code),
            modules=cast("TenantModuleService", module_stub),
            admin=cast("TenantAdminService", admin_stub),
            outbox=RecordingOutbox(),  # type: ignore[arg-type]
        )
        return created, module_stub, admin_stub

    async def platform_row(self, code: str = _PLATFORM_CODE) -> SysTenant | None:
        """按编码取注册行。

        Args:
            code: 租户编码。

        Returns:
            SysTenant | None: 注册行。
        """
        return await TenantRegistryRepository(self.session).by_code(code)


class TestEnsureRow(_RowCase):
    """引导内核的三条主路径与两条失败路径。"""

    async def test_creates_platform_tenant_when_absent(self, monkeypatch: MonkeyPatch) -> None:
        """缺行时新建：置启用、补基础模块、发 `tenant.created`。"""
        monkeypatch.setattr(_INFRA, _ok_infra)
        code = self.slug("pf")

        created, modules, admin = await self.ensure_row(code=code)

        row = await self.platform_row(code)
        assert created is True
        assert row is not None
        assert row.kind == TENANT_KIND_PLATFORM
        assert row.status == TENANT_STATUS_ACTIVE
        assert list(modules.calls) == [int(row.id)]
        assert list(admin.events) == ["tenant.created"]

    async def test_existing_active_row_is_stable(self, monkeypatch: MonkeyPatch) -> None:
        """已启用且类型正确：不重复编排（不建库、不发事件），只补基础模块。"""
        monkeypatch.setattr(_INFRA, _ok_infra)
        code = self.slug("ready")
        row = await seed_tenant(self.session, code=code, kind=TENANT_KIND_PLATFORM, status=TENANT_STATUS_ACTIVE)
        await self.session.commit()

        created, modules, admin = await self.ensure_row(code=code)

        assert created is False
        assert list(modules.calls) == [int(row.id)]
        assert list(admin.events) == []

    async def test_reprovisions_when_not_active(self, monkeypatch: MonkeyPatch) -> None:
        """已存在但被误停用：重新走编排并置回启用。"""
        monkeypatch.setattr(_INFRA, _ok_infra)
        code = self.slug("back")
        row = await seed_tenant(self.session, code=code, kind=TENANT_KIND_PLATFORM, status=TENANT_STATUS_SUSPENDED)
        await self.session.commit()

        created, _modules, admin = await self.ensure_row(code=code)
        await self.session.refresh(row)

        assert created is True
        assert row.status == TENANT_STATUS_ACTIVE
        assert list(admin.events) == ["tenant.created"]

    async def test_rejects_code_taken_by_business_tenant(self) -> None:
        """编码被业务租户占用即配置错误（拒启，不得把业务租户当平台租户）。"""
        code = self.slug("clash")
        await seed_tenant(self.session, code=code, kind=TENANT_KIND_BUSINESS, status=TENANT_STATUS_ACTIVE)
        await self.session.commit()

        with pytest.raises(ConfigError):
            await self.ensure_row(code=code)

    async def test_infra_failure_cleans_row(self, monkeypatch: MonkeyPatch) -> None:
        """建库失败：返回 False 且注册行被清掉（可重跑引导）。"""
        monkeypatch.setattr(_INFRA, _fail_infra)
        code = self.slug("broken")

        created, _modules, _admin = await self.ensure_row(code=code)

        assert created is False
        assert await self.platform_row(code) is None

    async def test_existing_provisioning_row_needs_no_status_write(self, monkeypatch: MonkeyPatch) -> None:
        """已处于 `provisioning` 的行直接续跑编排（不重复改状态）。"""
        monkeypatch.setattr(_INFRA, _ok_infra)
        code = self.slug("prov")
        row = await seed_tenant(self.session, code=code, kind=TENANT_KIND_PLATFORM, status=TENANT_STATUS_PROVISIONING)
        await self.session.commit()

        created, _modules, _admin = await self.ensure_row(code=code)

        assert created is True
        assert row.status == TENANT_STATUS_ACTIVE

    async def test_cleanup_failure_is_only_logged(self, monkeypatch: MonkeyPatch) -> None:
        """建库失败且清理也失败：仍返回 False（清理异常不掩盖原始失败）。"""
        monkeypatch.setattr(_INFRA, _fail_infra)
        code = self.slug("stuck")

        async def _explode(self: object, tenant_id: int) -> None:
            del self, tenant_id
            raise RuntimeError("delete failed")

        monkeypatch.setattr(TenantRegistryRepository, "delete_provisioning", _explode)

        created, _modules, _admin = await self.ensure_row(code=code)

        assert created is False

    async def test_base_module_failure_only_warns(self, monkeypatch: MonkeyPatch) -> None:
        """目录不可达时补齐失败只告警：引导本身已就绪（基础模块门禁恒放行）。"""
        monkeypatch.setattr(_INFRA, _ok_infra)
        code = self.slug("warn")
        row = await seed_tenant(self.session, code=code, kind=TENANT_KIND_PLATFORM, status=TENANT_STATUS_ACTIVE)
        await self.session.commit()

        created, modules, _admin = await self.ensure_row(modules=_Modules(fails=True), code=code)

        assert created is False
        assert list(modules.calls) == []
        assert await self.platform_row(code) is not None
        assert int(row.id) > 0


class TestStartupHook(_RowCase):
    """启动钩子：开关关闭即跳过、成功路径做缓存失效、异常不阻断启动。"""

    def app_stub(self, settings: Settings, *, source: Any = None) -> Any:
        """构造最小应用桩（只含钩子读取的 `state` 槽位）。

        Args:
            settings: 配置桩。
            source: 租户源桩（None 取带失效能力的那份）。

        Returns:
            Any: 应用桩。
        """

        class _Client(BaseServiceClient):
            auto_register = False

            async def call(self, request: ServiceRequest) -> ServiceResponse:
                del request
                return ServiceResponse(status_code=200, content=json.dumps({"code": 0, "data": []}).encode())

        return SimpleNamespace(
            state=SimpleNamespace(
                settings=settings,
                engine_registry=self.engines,
                session_factory=SessionFactory(),
                service_client=_Client(),
                cache=None,
                outbox_store=RecordingOutbox(),
                tenant_source=self.source if source is None else source,
            )
        )

    async def test_skips_when_auto_bootstrap_disabled(self) -> None:
        """`auto_bootstrap=False` 时直接返回，不建行（生产由运维显式引导）。"""
        code = self.slug("skip")

        await ensure_platform_tenant(self.app_stub(self.settings(auto_bootstrap=False, code=code)))

        assert await self.platform_row(code) is None
        assert list(self.source.invalidated) == []

    async def test_bootstraps_and_invalidates_cache(self, monkeypatch: MonkeyPatch) -> None:
        """成功引导后失效租户源缓存并递增版本（下一个请求即读到平台租户）。"""
        monkeypatch.setattr(_INFRA, _ok_infra)
        code = self.slug("boot")

        await ensure_platform_tenant(self.app_stub(self.settings(code=code)))

        assert await self.platform_row(code) is not None
        assert list(self.source.invalidated) == [code]
        assert self.source.bumped == 1

    async def test_swallows_unexpected_failure(self, monkeypatch: MonkeyPatch) -> None:
        """意外失败只记 ERROR、不阻断启动（引导可重跑）。"""
        monkeypatch.setattr(_INFRA, _fail_infra)
        code = self.slug("soft")

        await ensure_platform_tenant(self.app_stub(self.settings(code=code)))

        assert await self.platform_row(code) is None

    async def test_config_error_bubbles_up(self) -> None:
        """编码被业务租户占用属配置错误：钩子**向上抛**（拒启），不得静默跳过。"""
        code = self.slug("clashup")
        await seed_tenant(self.session, code=code, kind=TENANT_KIND_BUSINESS, status=TENANT_STATUS_ACTIVE)
        await self.session.commit()

        with pytest.raises(ConfigError):
            await ensure_platform_tenant(self.app_stub(self.settings(code=code)))

    async def test_unexpected_error_is_logged_not_raised(self, monkeypatch: MonkeyPatch) -> None:
        """引导内核抛意外异常：钩子吞掉并记 ERROR（启动不因引导失败而崩）。"""
        code = self.slug("boom")

        async def _explode(**kwargs: object) -> bool:
            del kwargs
            raise RuntimeError("unexpected")

        monkeypatch.setattr("bms_tenant.domains.tenant.services.platform_tenant.ensure_platform_tenant_row", _explode)

        await ensure_platform_tenant(self.app_stub(self.settings(code=code)))

        assert await self.platform_row(code) is None

    async def test_hook_tolerates_source_without_cache_hooks(self, monkeypatch: MonkeyPatch) -> None:
        """租户源没有失效 / 版本递增方法时钩子照常完成（只跳过这两步）。"""
        monkeypatch.setattr(_INFRA, _ok_infra)
        code = self.slug("plain")

        await ensure_platform_tenant(self.app_stub(self.settings(code=code), source=SimpleNamespace()))

        assert await self.platform_row(code) is not None


class TestSettingsSurface(TenantSessionCase):
    """配置面：真实装配配置下 `[platform_tenant]` 可读（钩子以它为唯一来源）。"""

    async def test_real_settings_expose_platform_tenant(self) -> None:
        """装配态配置里平台租户编码非空（引导与租户解析链共用同一取值）。"""
        assert self.app.state.settings.platform_tenant.code != ""


async def _ok_infra(*, db_basis: str, **kwargs: object) -> ProvisionOutcome:
    """库侧编排桩：成功并返回固定开通结果。

    Args:
        db_basis: 库名基。
        **kwargs: 其它参数（未使用）。

    Returns:
        ProvisionOutcome: 开通结果。
    """
    del kwargs
    return ProvisionOutcome(db_basis=db_basis, admin_username="admin", initial_password="Init#2026")


async def _fail_infra(*, db_basis: str, **kwargs: object) -> ProvisionOutcome:
    """库侧编排桩：模拟建库失败。

    Args:
        db_basis: 库名基（未使用）。
        **kwargs: 其它参数（未使用）。

    Raises:
        RuntimeError: 恒抛。
    """
    del db_basis, kwargs
    raise RuntimeError("create database failed")
