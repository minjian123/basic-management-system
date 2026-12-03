"""租户开通服务（Kiwi 3397）：编码 / 域名前置校验、库侧编排、收尾与失败清理。

开通是「注册行 + 建库 + 种子 + 模块清单 + 配额 + 事件」的同步长流程：任一步失败都必须把已落的
注册行清掉（否则留下永远开通不成的半成品租户），库侧清理由编排内核负责。库侧编排在用例里以
「替换模块内 `provision_infrastructure` 符号」驱动——真实建库属运维通道，用例无权真建库。
"""

from __future__ import annotations

import json

import pytest
from pytest import MonkeyPatch

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import (
    TenantCodeExistsError,
    TenantDomainConflictError,
    TenantModuleUnavailableError,
    TenantProvisionFailedError,
)
from bms_core.models.tenant.tenant import TENANT_STATUS_ACTIVE
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.services.module_registry import TENANT_BASE_MODULE_KEYS, TENANT_OPTIONAL_MODULE_KEYS
from bms_core.tenant.provisioning import ProvisionOutcome
from bms_tenant.domains.tenant.repositories.tenant_module import TenantModuleRepository
from bms_tenant.domains.tenant.repositories.tenant_registry import TenantRegistryRepository
from bms_tenant.domains.tenant.schemas.tenant_admin import TenantCreateRequest
from bms_tenant.domains.tenant.services.provisioning import TenantProvisionService
from bms_tenant.domains.tenant.services.tenant_admin import TenantAdminService
from bms_tenant.domains.tenant.services.tenant_module import ModuleCatalog, TenantModuleService
from bms_tenant.domains.tenant.services.tenant_quota import TenantQuotaService
from tests_support.service_cases import TenantSessionCase
from tests_support.tenant import RecordingOutbox, seed_tenant

pytestmark = pytest.mark.kiwi_id(3397)

_BASE_KEY = TENANT_BASE_MODULE_KEYS[0]
_OPTIONAL_KEY = TENANT_OPTIONAL_MODULE_KEYS[0]
_INFRA = "bms_tenant.domains.tenant.services.provisioning.provision_infrastructure"


class _CatalogClient(BaseServiceClient):
    """目录出口桩：按标准目录回包（恒开通一件 + 一件可勾选）。"""

    auto_register = False

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """返回固定目录快照。

        Args:
            request: 调用请求（未使用）。

        Returns:
            ServiceResponse: 目录快照。
        """
        del request
        payload = {
            "code": 0,
            "data": [
                {
                    "module_key": _BASE_KEY,
                    "name": "平台基础",
                    "table_prefix": "sys_",
                    "service_group": "foundation",
                    "status": "enabled",
                    "tenant_base": True,
                },
                {
                    "module_key": _OPTIONAL_KEY,
                    "name": "可勾选",
                    "table_prefix": "aaa_",
                    "service_group": "product",
                    "status": "enabled",
                },
            ],
        }
        return ServiceResponse(status_code=200, content=json.dumps(payload).encode())


class _ProvisionCase(TenantSessionCase):
    """开通服务用例共用：装配服务链与造数助手。"""

    outbox: RecordingOutbox
    cache: MemoryCacheRegion

    async def setup_layer(self) -> None:
        """开会话、准备发件箱与缓存（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.outbox = RecordingOutbox()
        self.cache = MemoryCacheRegion(domain="module")

    def service(self) -> TenantProvisionService:
        """构造开通服务（模块 / 配额 / 管理服务共用同一会话）。

        Returns:
            TenantProvisionService: 开通服务。
        """
        modules = TenantModuleService(
            session=self.session,
            catalog=ModuleCatalog(client=_CatalogClient(), cache=self.cache),
            cache=self.cache,
        )
        quotas = TenantQuotaService(self.session, self.app.state.settings)
        admin = TenantAdminService(
            session=self.session,
            modules=modules,
            quotas=quotas,
            outbox=self.outbox,  # type: ignore[arg-type]
        )
        return TenantProvisionService(
            session=self.session,
            settings=self.app.state.settings,
            modules=modules,
            quotas=quotas,
            outbox=self.outbox,  # type: ignore[arg-type]
            admin=admin,
        )

    @staticmethod
    def stub_infra(monkeypatch: MonkeyPatch, *, fails: bool = False) -> None:
        """替换库侧编排：成功返回固定结果，失败抛错。

        Args:
            monkeypatch: pytest 补丁工具。
            fails: 是否模拟建库失败。
        """

        async def _ok(*, db_basis: str, **kwargs: object) -> ProvisionOutcome:
            del kwargs
            return ProvisionOutcome(db_basis=db_basis, admin_username="admin", initial_password="Init#2026")

        async def _fail(*, db_basis: str, **kwargs: object) -> ProvisionOutcome:
            del db_basis, kwargs
            raise RuntimeError("create database failed")

        monkeypatch.setattr(_INFRA, _fail if fails else _ok)

    async def registry_row(self, code: str) -> object | None:
        """按编码取注册行。

        Args:
            code: 租户编码。

        Returns:
            object | None: 注册行；不存在为 None。
        """
        return await TenantRegistryRepository(self.session).by_code(code)


class TestPreconditions(_ProvisionCase):
    """前置校验：编码重复、域名冲突、模块不可开通。"""

    async def test_rejects_existing_code(self) -> None:
        """编码已存在即 82001（注册行不动）。"""
        code = self.slug("dup")
        await seed_tenant(self.session, code=code)
        await self.session.commit()

        with pytest.raises(TenantCodeExistsError) as excinfo:
            await self.service().create(TenantCreateRequest(code=code, name="重复租户"))

        self.assert_error(excinfo.value, code=82001)

    async def test_rejects_taken_domain(self) -> None:
        """域名已被他人占用即 82004。"""
        domain = f"{self.slug('dom')}.example.com"
        await seed_tenant(self.session, code=self.slug("holder"), domain=domain)
        await self.session.commit()

        with pytest.raises(TenantDomainConflictError) as excinfo:
            await self.service().create(TenantCreateRequest(code=self.slug("newdom"), name="新租户", domain=domain))

        self.assert_error(excinfo.value, code=82004)

    async def test_rejects_unavailable_module(self) -> None:
        """模块未注册 / 未启用即 82007（在落注册行之前拦下）。"""
        code = self.slug("badmod")

        with pytest.raises(TenantModuleUnavailableError) as excinfo:
            await self.service().create(
                TenantCreateRequest(code=code, name="坏模块", modules=ConcurrentStableList(["nope"]))
            )

        self.assert_error(excinfo.value, code=82007)
        assert await self.registry_row(code) is None


class TestCreate(_ProvisionCase):
    """开通成功路径与失败清理。"""

    async def test_creates_active_tenant_with_modules_and_quotas(self, monkeypatch: MonkeyPatch) -> None:
        """成功后：注册行启用、基础模块 + 勾选模块写入清单、默认配额播种、`tenant.created` 事件。"""
        self.stub_infra(monkeypatch)
        code = self.slug("ok")

        result = await self.service().create(
            TenantCreateRequest(code=code, name="新租户", modules=ConcurrentStableList([_OPTIONAL_KEY])),
            actor_id=1001,
        )

        assert result.tenant.code == code
        assert result.tenant.status == TENANT_STATUS_ACTIVE
        assert result.admin_username == "admin"
        assert result.initial_password == "Init#2026"
        assert list(self.outbox.types()) == ["tenant.created"]
        opened = [item.module_key for item in result.tenant.modules if item.status == "enabled"]
        assert _OPTIONAL_KEY in opened
        base_row = await TenantModuleRepository(self.session).get(int(result.tenant.id), _BASE_KEY)
        assert base_row is not None
        assert base_row.status == "enabled"
        assert [item.quota_key for item in result.tenant.quotas] != []

    async def test_infra_failure_cleans_registry_row(self, monkeypatch: MonkeyPatch) -> None:
        """建库失败即 82006，且注册行被清掉（不留半开通租户）。"""
        self.stub_infra(monkeypatch, fails=True)
        code = self.slug("fail")

        with pytest.raises(TenantProvisionFailedError) as excinfo:
            await self.service().create(TenantCreateRequest(code=code, name="建库失败"))

        self.assert_error(excinfo.value, code=82006)
        assert await self.registry_row(code) is None

    async def test_cleanup_failure_is_only_logged(self, monkeypatch: MonkeyPatch) -> None:
        """建库失败且清理注册行也失败：仍抛 82006（清理异常不掩盖原始失败）。"""
        self.stub_infra(monkeypatch, fails=True)

        async def _explode(self: object, tenant_id: int) -> None:
            del self, tenant_id
            raise RuntimeError("delete failed")

        monkeypatch.setattr(TenantRegistryRepository, "delete_provisioning", _explode)

        with pytest.raises(TenantProvisionFailedError) as excinfo:
            await self.service().create(TenantCreateRequest(code=self.slug("stuck"), name="清理失败"))

        self.assert_error(excinfo.value, code=82006)

    async def test_lowercases_code_and_domain(self, monkeypatch: MonkeyPatch) -> None:
        """编码与域名统一小写落库（库名基与域名唯一性都按小写判定）。"""
        self.stub_infra(monkeypatch)
        code = self.slug("case")

        result = await self.service().create(
            TenantCreateRequest(code=f" {code} ", name="大小写", domain=f"{self.slug('mix')}.Example.com")
        )

        assert result.tenant.code == code
        assert result.tenant.domain == f"{self.slug('mix')}.example.com"
