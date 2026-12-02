"""产品档案端点（Kiwi 3316）：清单分页筛选与明细只读。

口径：
- 数据源是平台库 `sys_product`（共享库，叠加语义）：断言一律「按产品键精确筛选」或
  「包含性」，不做全表条数；
- 明细未登记走统一 404 + 业务码 10002；
- 排序白名单只有主键，白名单外字段被忽略而不报错。
"""

from __future__ import annotations

import pytest

from tests_support.cases import PlatformCase

pytestmark = pytest.mark.kiwi_id(3316)

_API = "/api/v1/products"


class TestProductListApi(PlatformCase):
    """清单（分页 + 筛选）。"""

    async def test_list_filters_by_product_key(self) -> None:
        """按产品键精确筛选收敛到该产品。"""
        response = await self.http.get(_API, params={"product_key": "biz"})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["total"] >= 1
        assert data["list"][0]["product_key"] == "biz"
        assert data["page"] == 1

    async def test_list_filters_by_status(self) -> None:
        """状态筛选下每条都符合该状态（不依赖条数）。"""
        response = await self.http.get(_API, params={"status": "retired", "size": 5})

        assert response.status_code == 200
        data = response.json()["data"]
        assert all(item["status"] == "retired" for item in data["list"])

    async def test_list_ignores_unknown_sort_field(self) -> None:
        """白名单外排序字段被忽略（返回 200，不报错）。"""
        response = await self.http.get(_API, params={"order_by": "name", "order": "desc", "size": 5})

        assert response.status_code == 200
        assert isinstance(response.json()["data"]["list"], list)

    async def test_list_limits_by_size(self) -> None:
        """页长生效（返回条数不超过 size）。"""
        response = await self.http.get(_API, params={"page": 1, "size": 1})

        assert response.status_code == 200
        data = response.json()["data"]
        assert len(data["list"]) <= 1
        assert data["size"] == 1


class TestProductDetailApi(PlatformCase):
    """明细（只读）。"""

    async def test_detail_returns_fixed_field_set(self) -> None:
        """命中时字段集固定（不含构建期 / 敏感项）。"""
        response = await self.http.get(f"{_API}/biz")

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["product_key"] == "biz"
        assert set(data) == {"product_key", "name", "frontend_package_source", "status"}

    async def test_detail_not_found(self) -> None:
        """未登记 404 + 10002。"""
        response = await self.http.get(f"{_API}/absent-{self.ns.prefix}")

        assert response.status_code == 404
        assert response.json()["code"] == 10002
