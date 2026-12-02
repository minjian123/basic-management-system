"""租户配额只读投影端点（Kiwi 3325）：结构、过滤与必填参数。

口径：
- 投影是**实时取数**（产品端点是配额单一事实源），平台不落库、不缓存、不双写；
- 单产品不可达时条目降级为不可用、HTTP 仍 200（运营视图部分可用）；
- 共享环境下配额数据源清单可能不含配额类，因此断言只判结构与过滤，不做条数。
"""

from __future__ import annotations

import pytest

from tests_support.cases import PlatformCase

pytestmark = pytest.mark.kiwi_id(3325)

_API = "/api/v1/tenant-quotas/projections"


class TestTenantQuotaProjectionApi(PlatformCase):
    """配额投影视图。"""

    async def test_projections_return_array(self) -> None:
        """按租户取投影：响应恒为数组（无配额来源时为空数组）。"""
        response = await self.http.get(_API, params={"tenant_id": int(self.ns.prefix[2:], 16)})

        assert response.status_code == 200
        assert isinstance(response.json()["data"], list)

    async def test_projections_filter_by_unknown_module(self) -> None:
        """模块键过滤到不存在的模块时为空（按模块名筛选，与库内数据无关）。"""
        response = await self.http.get(
            _API,
            params={"tenant_id": int(self.ns.prefix[2:], 16), "module_key": f"absent{self.ns.prefix}"},
        )

        assert response.status_code == 200
        assert response.json()["data"] == []  # premise: own-filter 模块键按命名空间派生，必为无来源

    async def test_projections_filter_by_resource(self) -> None:
        """资源标识过滤可用（结果每条都命中该资源）。"""
        resource_key = f"absent-{self.ns.prefix}"
        response = await self.http.get(
            _API,
            params={"tenant_id": int(self.ns.prefix[2:], 16), "resource_key": resource_key},
        )

        assert response.status_code == 200
        assert all(item["resource_key"] == resource_key for item in response.json()["data"])

    async def test_tenant_id_required(self) -> None:
        """租户主键必填（缺失按参数非法拦下）。"""
        response = await self.http.get(_API)

        assert response.status_code == 200
        assert response.json()["code"] == 10001
