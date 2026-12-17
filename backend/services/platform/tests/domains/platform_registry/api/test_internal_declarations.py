"""产品声明注册通道端点（Kiwi 3330）：全量上报三态、身份校验与快照。

口径：
- 上报是**单次全量**：同内容重放幂等（全 `unchanged`），内容变化覆盖（`updated`），
  本次未声明者退役（`retired`）；
- 注册方身份须与请求服务键一致（谁的服务谁注册；平台可代注册自身）；
- 用例用命名空间派生的自造产品键 + 自造服务行，**不声明新业务域**（避免写默认拓扑）；
  收尾删自造声明行并重建注册投影（否则同进程后续用例会看到自造服务 / 能力）。
"""

# pyright: reportPrivateUsage=false
# 理由：覆盖注册方身份助手的空主体分支（平台自举 / 无主体令牌），只能直调私有助手。

from __future__ import annotations

import pytest

from bms_core.api.base import AuthContext
from bms_core.core.exceptions import ParamError
from bms_core.registry.declarations import DECLARATION_KINDS
from bms_core.registry.projection import project_registry
from bms_platform.domains.platform_registry.api.internal_declarations import _assert_registrant
from bms_platform.domains.platform_registry.schemas.declaration import DeclarationSubmitRequest
from bms_platform.domains.platform_registry.services.declaration_registry import DeclarationRegistryService
from tests_support.cases import PlatformSessionCase, PlatformUnitCase
from tests_support.platform_registry import (
    declaration_manifest_text,
    drop_declaration_collaboration,
    drop_declaration_module,
    plain_code,
)
from tests_support.service_token import service_http

pytestmark = [
    pytest.mark.kiwi_id(3330),
    pytest.mark.xdist_group("declaration-registry"),
]
"""声明注册用例自造产品会提交到共享库（错误码段位 / 域映射跨产品唯一），必须同组串行。"""

_API = "/api/v1/platform/internal/declarations"


class _DeclarationCase(PlatformSessionCase):
    """声明注册用例构造（自造产品 / 服务 / 能力 + 收尾清理与重投影）。"""

    async def setup_layer(self) -> None:
        """前置：派生自造产品键、服务键与能力名。"""
        await super().setup_layer()
        self.product_key = plain_code(self.ns.prefix, "prod")
        self.module_key = plain_code(self.ns.prefix, "svc")
        self.declaration_service = self.module_key
        self.capability = f"{self.product_key}.notification.probe"

    async def cleanup_layer(self) -> None:
        """后置：删自造声明行并重建注册投影。"""
        await drop_declaration_collaboration(self.session, name=self.capability)
        await drop_declaration_module(self.session, module_key=self.module_key)
        snapshot = await DeclarationRegistryService(self.session).snapshot()
        project_registry(snapshot)
        await super().cleanup_layer()

    def manifest(self, *, name: str = "自造服务", with_capability: bool = False) -> str:
        """生成自造产品清单文本。"""
        return declaration_manifest_text(
            product_key=self.product_key,
            module_key=self.module_key,
            service_key=self.declaration_service,
            name=name,
            capability=self.capability if with_capability else None,
        )

    async def submit(
        self,
        manifest: str,
        *,
        product_key: str | None = None,
        service_key: str | None = None,
        service: str | None = None,
    ):
        """以服务身份上报一次全量声明。"""
        payload = {
            "product_key": product_key or self.product_key,
            "service_key": service_key or self.declaration_service,
            "manifest_toml": manifest,
        }
        async with service_http("platform", service or self.declaration_service) as client:
            return await client.put(_API, json=payload)


class TestDeclarationSubmitApi(_DeclarationCase):
    """全量上报。"""

    async def test_create_then_unchanged(self) -> None:
        """首次上报新增服务行；同内容重放全 unchanged（幂等）。"""
        manifest = self.manifest()
        first = await self.submit(manifest)

        assert first.status_code == 200
        created = first.json()["data"]
        assert created["product_key"] == self.product_key
        assert created["created"]["services"] >= 1
        assert created["snapshot_version"].isdigit()
        # 落库成功后服务目录可经只读契约查询到新服务（系统档经真实 HTTP 契约断言，不读服务进程内部状态）。
        async with service_http("platform", "identity") as lookup_client:
            lookup = await lookup_client.get("/api/v1/modules/snapshot")

        assert lookup.status_code == 200
        service_keys = [item["service_key"] for item in lookup.json()["data"]]
        assert self.declaration_service in service_keys

        second = await self.submit(manifest)
        assert second.status_code == 200
        assert second.json()["data"]["unchanged"]["services"] >= 1
        assert second.json()["data"]["created"]["services"] == 0

    async def test_update_on_content_change(self) -> None:
        """内容变化覆盖（服务名变化计一次 updated）。"""
        await self.submit(self.manifest(name="自造服务"))

        changed = await self.submit(self.manifest(name="自造服务改名"))

        assert changed.status_code == 200
        assert changed.json()["data"]["updated"]["services"] >= 1

    async def test_retire_undeclared_capability(self) -> None:
        """本次未声明的自造能力退役（只退役本产品名下记录）。"""
        await self.submit(self.manifest(with_capability=True))

        retired = await self.submit(self.manifest())

        assert retired.status_code == 200
        assert retired.json()["data"]["retired"]["collaborations"] >= 1

    async def test_rejects_foreign_registrant(self) -> None:
        """服务身份不得代其他服务注册（10001）。"""
        response = await self.submit(self.manifest(), service="notification")

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_rejects_product_mismatch(self) -> None:
        """请求产品键与清单归属不一致（10001）。"""
        response = await self.submit(self.manifest(), product_key=plain_code(self.ns.prefix, "other"))

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_rejects_service_key_mismatch(self) -> None:
        """请求服务键与清单声明不一致（10001）：身份守卫放行后由清单比对拦下。"""
        other = plain_code(self.ns.prefix, "othersvc")
        response = await self.submit(self.manifest(), service_key=other, service=other)

        assert response.status_code == 200
        assert response.json()["code"] == 10001


class TestDeclarationSnapshotApi(_DeclarationCase):
    """注册表快照。"""

    async def test_snapshot_returns_all_kinds(self) -> None:
        """快照按八 / 十类返回完整要素。"""
        async with service_http("platform", self.declaration_service) as client:
            response = await client.get(_API + "/snapshot")

        assert response.status_code == 200
        data = response.json()["data"]
        assert set(data["declarations"]) == set(DECLARATION_KINDS)
        assert data["snapshot_version"].isdigit()


class TestDeclarationRegistrantGuard(PlatformUnitCase):
    """注册方身份助手（直调覆盖空主体分支）。"""

    def test_blank_subject_is_allowed(self) -> None:
        """令牌主体为空时不拦截（平台自举 / 无主体调用由后续校验兜底）。"""
        request = DeclarationSubmitRequest(product_key="demo", service_key="demo", manifest_toml="x")

        _assert_registrant(request, AuthContext(subject=""))

    def test_foreign_subject_rejected(self) -> None:
        """令牌主体既非请求服务键也非平台时拒绝（10001）。"""
        request = DeclarationSubmitRequest(product_key="demo", service_key="demo", manifest_toml="x")

        with pytest.raises(ParamError):
            _assert_registrant(request, AuthContext(subject="other-service"))
