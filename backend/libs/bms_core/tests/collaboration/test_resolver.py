"""能力取用单点入口与失败语义（Kiwi 3041）。

为什么钉住：`resolve_capability()` 是消费方唯一取用入口——「未声明 / 已禁用就抛、不返回空值」
是契约断链能早暴露的前提；一旦改成返回空对象，调用方会拿着空目标发出错址请求。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import pytest

from bms_core.collaboration.base import CapabilityEndpoint, CapabilityMode
from bms_core.collaboration.resolver import resolve_capability
from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableFrozenList
from bms_core.core.exceptions import CatalogError, ParamError
from bms_core.services.module_registry import (
    CollaborationRecord,
    register_collaboration_records,
    register_domain_services,
)
from bms_core.testing.case import UnitCase
from tests_support.collaboration import isolated_collaboration_catalogs

pytestmark = pytest.mark.kiwi_id(3041)

_CAPABILITY = "bms.identity.user.read"


def _record(*, status: str = "enabled", kind: str = "read") -> CollaborationRecord:
    """构造能力登记记录（域名 `identity`，承载服务取 `identity`）。

    Args:
        status: 能力状态。
        kind: 访问面类别。

    Returns:
        CollaborationRecord: 能力记录。
    """
    return CollaborationRecord(
        name=_CAPABILITY,
        domain="identity",
        kind=kind,
        contract_version="1.0.0",
        path="/api/v1/identity/users/{user_id}",
        product_key="bms",
        frontend_prefix="identity",
        permission_codes=ConcurrentStableFrozenList(("identity:user:read",)),
        default_consumers=ConcurrentStableFrozenList(("platform",)),
        status=status,
    )


class _ResolverCase(UnitCase):
    """协作域进程级登记隔离（保存-恢复）。"""

    async def setup_layer(self) -> None:
        """用例前保存并清空协作域登记。"""
        await super().setup_layer()
        self._stack.enter_context(isolated_collaboration_catalogs())

    def install(self, record: CollaborationRecord | None = None) -> None:
        """登记域承载与能力记录（缺省登记一条可用的读能力）。

        Args:
            record: 能力记录；None 表示登记缺省记录。
        """
        register_domain_services(ConcurrentStableFrozenDict({"identity": "identity"}))
        register_collaboration_records((record or _record(),))


class TestResolveCapability(_ResolverCase):
    """取用成功与三类拒绝。"""

    def test_returns_endpoint_with_faithful_fields(self) -> None:
        """取用结果逐字段来自能力记录，第二段解析填充目标。"""
        self.install()

        endpoint = resolve_capability(_CAPABILITY)

        assert isinstance(endpoint, CapabilityEndpoint)
        assert endpoint.name == _CAPABILITY
        assert endpoint.domain == "identity"
        assert endpoint.kind == "read"
        assert endpoint.contract_version == "1.0.0"
        assert endpoint.path == "/api/v1/identity/users/{user_id}"
        assert list(endpoint.permission_codes) == ["identity:user:read"]
        assert endpoint.product_key == "bms"
        assert endpoint.frontend_prefix == "identity"
        assert endpoint.target.service_key == "identity"
        assert endpoint.target.mode == CapabilityMode.REMOTE

    def test_deprecated_capability_remains_usable(self) -> None:
        """弃用期仍可取用（替代关系由清单校验保证）。"""
        self.install(_record(status="deprecated"))

        assert resolve_capability(_CAPABILITY).name == _CAPABILITY

    def test_empty_name_is_rejected(self) -> None:
        """空能力名即拒（调用方声明错误）。"""
        with pytest.raises(ParamError) as exc:
            resolve_capability("")

        self.assert_error(exc.value, code=10001)
        assert "不得为空" in str(exc.value)

    def test_unknown_capability_is_rejected(self) -> None:
        """未声明能力即拒，消息含能力名（不返回空值）。"""
        self.install()

        with pytest.raises(ParamError) as exc:
            resolve_capability("bms.identity.user.write")

        self.assert_error(exc.value, code=10001)
        assert "能力未声明" in str(exc.value)
        assert "bms.identity.user.write" in str(exc.value)

    def test_disabled_capability_is_rejected(self) -> None:
        """已禁用能力即拒（提示检查清单状态与装载）。"""
        self.install(_record(status="disabled"))

        with pytest.raises(ParamError) as exc:
            resolve_capability(_CAPABILITY)

        self.assert_error(exc.value, code=10001)
        assert "已禁用" in str(exc.value)

    def test_domain_missing_from_topology_raises_catalog_error(self) -> None:
        """业务域未登记承载服务：第二段解析抛目录错误（配置缺失，拒启级）。"""
        register_collaboration_records((_record(),))

        with pytest.raises(CatalogError) as exc:
            resolve_capability(_CAPABILITY)

        assert "未在部署拓扑登记" in str(exc.value)
