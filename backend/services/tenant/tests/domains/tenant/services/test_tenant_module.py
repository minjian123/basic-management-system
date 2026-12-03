"""租户模块服务（Kiwi 3392）：目录快照读取、可勾选校验、开通与开关。

模块门禁的正确性靠这条链：目录（平台出口）→「恒开通 vs 可勾选」判定 → 开通清单。任一环判错都会
让产品模块绕开门禁（把基础模块当可勾选，或把目录里停用的模块放开）。目录不可达必须抛 503 而不是
静默当空清单——否则一次平台抖动会把所有模块写成「未开通」。
"""

from __future__ import annotations

import json

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ParamError, ServiceUnavailableError, TenantModuleUnavailableError
from bms_core.models.tenant.tenant_module import TENANT_MODULE_DISABLED, TENANT_MODULE_ENABLED
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.services.module_registry import TENANT_BASE_MODULE_KEYS, TENANT_OPTIONAL_MODULE_KEYS
from bms_core.tenant_module.remote import tenant_module_cache_key
from bms_tenant.domains.tenant.repositories.tenant_module import TenantModuleRepository
from bms_tenant.domains.tenant.services.tenant_module import (
    CatalogModule,
    ModuleCatalog,
    TenantModuleService,
    is_tenant_base_module,
)
from tests_support.service_cases import ServiceUnitCase, TenantDbCase
from tests_support.tenant import seed_tenant, seed_tenant_module

pytestmark = pytest.mark.kiwi_id(3392)

_BASE_KEY = TENANT_BASE_MODULE_KEYS[0]
_OPTIONAL_KEY = TENANT_OPTIONAL_MODULE_KEYS[0]
_OTHER_OPTIONAL = TENANT_OPTIONAL_MODULE_KEYS[1]


def _catalog_body(*, base_status: str = "enabled", optional_status: str = "enabled") -> bytes:
    """构造目录快照响应体（恒开通一件 + 两件可勾选 + 一件不可勾选基础模块）。

    Args:
        base_status: 恒开通模块的目录状态。
        optional_status: 可勾选模块的目录状态。

    Returns:
        bytes: JSON 响应体。
    """
    return json.dumps(
        {
            "code": 0,
            "data": [
                {
                    "module_key": _BASE_KEY,
                    "name": "平台基础",
                    "table_prefix": "sys_",
                    "service_group": "foundation",
                    "status": base_status,
                    "tenant_base": True,
                },
                {
                    "module_key": _OPTIONAL_KEY,
                    "name": "可勾选甲",
                    "table_prefix": "aaa_",
                    "service_group": "product",
                    "status": optional_status,
                },
                {
                    "module_key": _OTHER_OPTIONAL,
                    "name": "可勾选乙",
                    "table_prefix": "bbb_",
                    "service_group": "product",
                    "status": "enabled",
                },
                {
                    "module_key": "custom_x",
                    "name": "自定义",
                    "table_prefix": "",
                    "service_group": "capability",
                    "status": "enabled",
                },
            ],
        }
    ).encode()


class _CatalogClient(BaseServiceClient):
    """按预设回包的服务间调用客户端（记录调用次数与请求）。"""

    auto_register = False

    def __init__(self, *, body: bytes, status_code: int = 200) -> None:
        """初始化。

        Args:
            body: 响应体（JSON 字节）。
            status_code: HTTP 状态码。
        """
        self._body = body
        self._status_code = status_code
        self.calls = 0

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录一次调用并返回预设响应。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 预设响应。
        """
        del request
        self.calls += 1
        return ServiceResponse(status_code=self._status_code, content=self._body)


class TestModuleCatalog(ServiceUnitCase):
    """目录快照读取：解析、缓存与三类失败。"""

    async def test_parses_rows_and_flags(self) -> None:
        """目录行按字段解析，`tenant_base` 只认布尔真。"""
        client = _CatalogClient(body=_catalog_body())
        modules = await ModuleCatalog(client=client).modules()

        assert [item.module_key for item in modules][:2] == [_BASE_KEY, _OPTIONAL_KEY]
        assert modules[0].tenant_base is True
        assert modules[1].tenant_base is False
        assert modules[0].table_prefix == "sys_"

    async def test_caches_snapshot(self) -> None:
        """第二次读命中缓存（不再调平台目录出口；TTL 内平台抖动不影响开通）。"""
        cache = MemoryCacheRegion(domain="module")
        client = _CatalogClient(body=_catalog_body())
        catalog = ModuleCatalog(client=client, cache=cache)

        await catalog.modules()
        await catalog.modules()

        assert client.calls == 1
        assert isinstance(cache.get(cache.build_key("module_catalog", tenant="global")), list)

    async def test_raises_on_bad_status(self) -> None:
        """非 200 即 10007（不得当空清单）。"""
        body = json.dumps({"code": 0, "data": []}).encode()
        with pytest.raises(ServiceUnavailableError):
            await ModuleCatalog(client=_CatalogClient(body=body, status_code=503)).modules()

    async def test_raises_on_business_error(self) -> None:
        """业务码非 0 即 10007。"""
        with pytest.raises(ServiceUnavailableError):
            await ModuleCatalog(client=_CatalogClient(body=json.dumps({"code": 500, "data": []}).encode())).modules()

    async def test_raises_on_non_list_data(self) -> None:
        """`data` 不是数组即 10007。"""
        with pytest.raises(ServiceUnavailableError):
            await ModuleCatalog(client=_CatalogClient(body=json.dumps({"code": 0, "data": {}}).encode())).modules()

    async def test_raises_on_non_mapping_row(self) -> None:
        """数组元素不是对象即 10007（防止把脏数据当目录行）。"""
        with pytest.raises(ServiceUnavailableError):
            await ModuleCatalog(client=_CatalogClient(body=json.dumps({"code": 0, "data": [1]}).encode())).modules()

    async def test_raises_on_unparsable_body(self) -> None:
        """响应体不是 JSON 即 10007。"""
        with pytest.raises(ServiceUnavailableError):
            await ModuleCatalog(client=_CatalogClient(body=b"not-json")).modules()

    def test_base_module_judgement(self) -> None:
        """恒开通判定 = 目录行标记 或 基座常量（对端旧版本不返回标记时回落常量）。"""
        flagged = CatalogModule(
            module_key="custom",
            name="x",
            table_prefix="",
            errcode_segment=None,
            service_group="product",
            status="enabled",
            tenant_base=True,
        )
        constant = CatalogModule(
            module_key=_BASE_KEY,
            name="x",
            table_prefix="",
            errcode_segment=None,
            service_group="foundation",
            status="enabled",
        )
        plain = CatalogModule(
            module_key="plain",
            name="x",
            table_prefix="",
            errcode_segment=None,
            service_group="product",
            status="enabled",
        )

        assert is_tenant_base_module(flagged) is True
        assert is_tenant_base_module(constant) is True
        assert is_tenant_base_module(plain) is False


class _ModuleServiceCase(TenantDbCase):
    """模块服务用例共用：目录客户端、缓存域、服务实例与本用例租户。"""

    cache: MemoryCacheRegion
    tenant_id: int

    async def setup_layer(self) -> None:
        """开会话后造一条租户（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.cache = MemoryCacheRegion(domain="module")
        row = await seed_tenant(self.session, code=self.ns.code("mod"))
        await self.session.commit()
        self.tenant_id = int(row.id)

    def service(self, client: BaseServiceClient, *, with_cache: bool = False) -> TenantModuleService:
        """构造模块服务（缓存按需）。

        Args:
            client: 服务间调用客户端。
            with_cache: 是否挂缓存域。

        Returns:
            TenantModuleService: 模块服务。
        """
        cache = self.cache if with_cache else None
        return TenantModuleService(
            session=self.session,
            catalog=ModuleCatalog(client=client, cache=cache),
            cache=cache,
        )

    def catalog_client(self, *, base_status: str = "enabled", optional_status: str = "enabled") -> _CatalogClient:
        """构造返回标准目录的客户端。

        Args:
            base_status: 恒开通模块目录状态。
            optional_status: 可勾选模块目录状态。

        Returns:
            _CatalogClient: 客户端。
        """
        return _CatalogClient(body=_catalog_body(base_status=base_status, optional_status=optional_status))


class TestOptionsAndItems(_ModuleServiceCase):
    """开通向导选项与租户模块清单（三态）。"""

    async def test_options_marks_optional(self) -> None:
        """可勾选 = 产品模块清单内且目录启用；基础模块不可勾选。"""
        options = await self.service(self.catalog_client()).options()

        by_key = {item.module_key: item for item in options}
        assert by_key[_BASE_KEY].optional is False
        assert by_key[_OPTIONAL_KEY].optional is True
        assert by_key["custom_x"].optional is False

    async def test_list_items_three_states(self) -> None:
        """清单覆盖可勾选模块的三种状态：未开通 / 启用 / 停用。"""
        await seed_tenant_module(
            self.session, mid=self.tenant_id, module_key=_OPTIONAL_KEY, status=TENANT_MODULE_ENABLED
        )
        await seed_tenant_module(
            self.session, mid=self.tenant_id, module_key=_OTHER_OPTIONAL, status=TENANT_MODULE_DISABLED
        )
        await self.session.commit()

        items = await self.service(self.catalog_client()).list_items(self.tenant_id)
        status_by_key = {item.module_key: item.status for item in items}

        assert status_by_key[_OPTIONAL_KEY] == TENANT_MODULE_ENABLED
        assert status_by_key[_OTHER_OPTIONAL] == TENANT_MODULE_DISABLED
        assert status_by_key[TENANT_OPTIONAL_MODULE_KEYS[2]] == "not_opened"

    async def test_list_items_falls_back_when_catalog_missing(self) -> None:
        """目录缺行时用模块标识兜底展示（不因平台目录裁剪而丢条目）。"""
        client = _CatalogClient(body=json.dumps({"code": 0, "data": []}).encode())

        items = await self.service(client).list_items(self.tenant_id)

        assert [item.name for item in items] == sorted(TENANT_OPTIONAL_MODULE_KEYS)
        assert all(item.table_prefix == "" for item in items)


class TestOpen(_ModuleServiceCase):
    """开通基础模块与勾选模块。"""

    async def test_open_base_modules_only_enabled_base(self) -> None:
        """基础模块只写目录启用者（目录停用的基础模块不写清单）。"""
        await self.service(self.catalog_client(base_status="disabled")).open_base_modules(self.tenant_id)
        await self.session.commit()

        items = await self.service(self.catalog_client(base_status="disabled")).list_items(self.tenant_id)
        enabled = [item.module_key for item in items if item.status == TENANT_MODULE_ENABLED]

        assert enabled == []

    async def test_open_base_modules_writes_enabled_base(self) -> None:
        """目录启用的恒开通模块写入清单。"""
        await self.service(self.catalog_client()).open_base_modules(self.tenant_id, opened_by=1001)
        await self.session.commit()

        rows = await self.service(self.catalog_client()).status(self.tenant_id)

        assert _BASE_KEY in list(rows.enabled)

    async def test_open_modules_writes_selected(self) -> None:
        """勾选清单校验通过后写入并返回实际开通清单。"""
        opened = await self.service(self.catalog_client()).open_modules(
            self.tenant_id, ConcurrentStableList([_OPTIONAL_KEY])
        )
        await self.session.commit()

        assert list(opened) == [_OPTIONAL_KEY]
        status = await self.service(self.catalog_client()).status(self.tenant_id)
        assert _OPTIONAL_KEY in list(status.enabled)

    async def test_open_modules_rejects_base_module(self) -> None:
        """基础模块恒开通、不参与勾选（10001）。"""
        with pytest.raises(ParamError):
            await self.service(self.catalog_client()).open_modules(self.tenant_id, ConcurrentStableList([_BASE_KEY]))

    async def test_open_modules_rejects_unknown_module(self) -> None:
        """未注册模块即 82007。"""
        with pytest.raises(TenantModuleUnavailableError):
            await self.service(self.catalog_client()).open_modules(self.tenant_id, ConcurrentStableList(["nope"]))

    async def test_open_modules_rejects_catalog_disabled(self) -> None:
        """目录停用的模块不可开通（82007）。"""
        with pytest.raises(TenantModuleUnavailableError):
            await self.service(self.catalog_client(optional_status="disabled")).open_modules(
                self.tenant_id, ConcurrentStableList([_OPTIONAL_KEY])
            )

    async def test_open_modules_rejects_non_optional_module(self) -> None:
        """目录里存在但既非恒开通、也不属可勾选产品模块的不可开通（82007）。"""
        with pytest.raises(TenantModuleUnavailableError):
            await self.service(self.catalog_client()).open_modules(self.tenant_id, ConcurrentStableList(["custom_x"]))

    async def test_validate_deduplicates(self) -> None:
        """同键重复只保留一次（调用方不必自己去重）。"""
        validated = await self.service(self.catalog_client()).validate_optional(
            ConcurrentStableList([_OPTIONAL_KEY, _OPTIONAL_KEY])
        )

        assert list(validated) == [_OPTIONAL_KEY]


class TestSwitchAndStatus(_ModuleServiceCase):
    """模块开关与状态集。"""

    async def test_switch_creates_then_disables(self) -> None:
        """未开通即开通、再切停用。"""
        service = self.service(self.catalog_client())

        await service.switch(self.tenant_id, _OPTIONAL_KEY, TENANT_MODULE_ENABLED, opened_by=1001)
        await self.session.commit()
        assert _OPTIONAL_KEY in list((await service.status(self.tenant_id)).enabled)

        await service.switch(self.tenant_id, _OPTIONAL_KEY, TENANT_MODULE_DISABLED)
        await self.session.commit()
        status = await service.status(self.tenant_id)

        assert _OPTIONAL_KEY in list(status.disabled)
        assert status.version == 1

    async def test_switch_rejects_unknown_module(self) -> None:
        """未注册模块的开关即 82007。"""
        with pytest.raises(TenantModuleUnavailableError):
            await self.service(self.catalog_client()).switch(self.tenant_id, "nope", TENANT_MODULE_ENABLED)

    async def test_switch_drops_module_cache(self) -> None:
        """开关后删模块状态缓存键（跨实例即删，门禁立刻生效）。"""
        service = self.service(self.catalog_client(), with_cache=True)
        cache_key = tenant_module_cache_key(self.tenant_id, self.cache)
        self.cache.set(cache_key, {"enabled": [], "disabled": [], "version": 0})

        await service.switch(self.tenant_id, _OPTIONAL_KEY, TENANT_MODULE_ENABLED)
        await self.session.commit()

        assert self.cache.get(cache_key) is None

    async def test_switch_tolerates_row_vanishing_after_open(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """开通后仍取不到行（并发删除等）：只删缓存、不抛错（开关幂等）。"""
        service = self.service(self.catalog_client(), with_cache=True)

        async def _none(_self: object, tenant_id: int, module_key: str) -> None:
            del _self, tenant_id, module_key
            return None

        async def _noop_open(
            _self: object, *, tenant_id: int, module_keys: ConcurrentStableList[str], opened_by: int | None = None
        ) -> ConcurrentStableList[object]:
            del _self, tenant_id, module_keys, opened_by
            return ConcurrentStableList()

        monkeypatch.setattr(TenantModuleRepository, "get", _none)
        monkeypatch.setattr(TenantModuleRepository, "open", _noop_open)

        await service.switch(self.tenant_id, _OPTIONAL_KEY, TENANT_MODULE_ENABLED)

        assert self.cache.get(tenant_module_cache_key(self.tenant_id, self.cache)) is None

    async def test_status_counts_version(self) -> None:
        """状态集按清单行数作版本号（变更即变，供门禁判新旧）。"""
        await seed_tenant_module(
            self.session, mid=self.tenant_id, module_key=_OPTIONAL_KEY, status=TENANT_MODULE_ENABLED
        )
        await seed_tenant_module(
            self.session, mid=self.tenant_id, module_key=_OTHER_OPTIONAL, status=TENANT_MODULE_DISABLED
        )
        await self.session.commit()

        status = await self.service(self.catalog_client()).status(self.tenant_id)

        assert list(status.enabled) == [_OPTIONAL_KEY]
        assert list(status.disabled) == [_OTHER_OPTIONAL]
        assert status.version == 2
