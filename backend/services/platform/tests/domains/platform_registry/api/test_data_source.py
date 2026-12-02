"""统一数据源登记清单端点（Kiwi 3319）：全量清单、类型过滤与非法取值。

口径：
- 清单是**构建期登记 + 装载注入**的只读视图（不落表）：断言用「包含性」，不做全量条数；
- 类型过滤值域来自选项集 `bms.datasource.kind`（dict / form / quota），集合外的值按参数非法拒绝；
- `is_dict` 是 `kind` 的派生字段。
"""

from __future__ import annotations

import pytest

from tests_support.cases import PlatformCase

pytestmark = pytest.mark.kiwi_id(3319)

_API = "/api/v1/data-sources"


class TestDataSourceListApi(PlatformCase):
    """登记清单。"""

    async def test_list_contains_platform_builtin_sources(self) -> None:
        """清单包含平台内建数据源（每条都有数据出口标识）。"""
        response = await self.http.get(_API)

        assert response.status_code == 200
        items = response.json()["data"]["items"]
        assert "module" in [item["data_source_key"] for item in items]
        assert all(item["data_source"] for item in items)

    async def test_derives_is_dict_flag(self) -> None:
        """`is_dict` 由 `kind` 派生（字典类为真、其它为假）。"""
        response = await self.http.get(_API)

        items = response.json()["data"]["items"]
        for item in items:
            assert item["is_dict"] is (item["kind"] == "dict")

    async def test_filter_by_dict_kind(self) -> None:
        """按字典类型过滤后每条都是字典类。"""
        response = await self.http.get(_API, params={"kind": "dict"})

        assert response.status_code == 200
        items = response.json()["data"]["items"]
        assert all(item["kind"] == "dict" and item["is_dict"] is True for item in items)

    async def test_filter_by_quota_kind(self) -> None:
        """按配额投影类型过滤（可能为空，形态恒为数组）。"""
        response = await self.http.get(_API, params={"kind": "quota"})

        assert response.status_code == 200
        assert all(item["kind"] == "quota" for item in response.json()["data"]["items"])

    async def test_illegal_kind_rejected(self) -> None:
        """选项集值域外的类型按参数非法拒绝。"""
        response = await self.http.get(_API, params={"kind": f"absent-{self.ns.prefix}"})

        assert response.status_code == 200
        assert response.json()["code"] == 10001
