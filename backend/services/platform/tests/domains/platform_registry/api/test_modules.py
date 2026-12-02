"""服务目录端点（Kiwi 3318）：清单分页筛选、快照两形态与明细回退。

口径：
- 数据源是平台库 `sys_module`（共享库，叠加语义）：断言用「服务键精确筛选 + 包含性」；
- 快照缺省形态是**数组**（启动对账的既有契约），带参形态（`with=`）返回 `CatalogSnapshotResponse`；
- 段名不在取值集合内按参数非法拒绝（10001），只有空串 / 全逗号才回落数组契约。
"""

# pyright: reportPrivateUsage=false
# 理由：覆盖能力段的两种「不可见」来源（空目录 / 停用与 codes 类），只能替换模块级视图并直调端点。

from __future__ import annotations

from typing import cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.module import CatalogSnapshotResponse
from bms_core.services.module_registry import (
    CollaborationKind,
    CollaborationRecord,
    CollaborationStatus,
)
from bms_platform.domains.platform_registry.api import modules as modules_api
from tests_support.cases import PlatformCase, PlatformDbCase

pytestmark = pytest.mark.kiwi_id(3318)

_API = "/api/v1/modules"


class TestModuleListApi(PlatformCase):
    """清单（分页 + 筛选）。"""

    async def test_list_filters_by_service_key(self) -> None:
        """按服务键筛选收敛到平台自身服务行。"""
        response = await self.http.get(_API, params={"service_key": "platform", "size": 10})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["total"] >= 1
        assert "sys" in [item["module_key"] for item in data["list"]]

    async def test_list_filters_by_group(self) -> None:
        """分组筛选下每条都属该分组。"""
        response = await self.http.get(_API, params={"group": "product", "size": 20})

        assert response.status_code == 200
        data = response.json()["data"]
        assert all(item["service_group"] == "product" for item in data["list"])

    async def test_list_derives_tenant_base_flag(self) -> None:
        """`tenant_base` 是派生字段（恒开通清单），响应里恒为布尔。"""
        response = await self.http.get(_API, params={"service_key": "platform", "size": 10})

        row = response.json()["data"]["list"][0]
        assert row["module_key"] == "sys"
        assert isinstance(row["tenant_base"], bool)


class TestModuleSnapshotApi(PlatformCase):
    """快照（缺省数组 / 带参分段）。"""

    async def test_snapshot_default_is_array(self) -> None:
        """缺省形态保持数组契约（含平台自身服务行）。"""
        response = await self.http.get(f"{_API}/snapshot")

        assert response.status_code == 200
        data = response.json()["data"]
        assert isinstance(data, list)
        modules = cast("list[dict[str, object]]", data)
        assert "sys" in [item["module_key"] for item in modules]

    async def test_snapshot_with_products_and_collaborations(self) -> None:
        """带参形态一并下发产品段与能力段，未请求段为空数组。"""
        response = await self.http.get(f"{_API}/snapshot", params={"with": "products,collaborations"})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["snapshot_version"] == "3"
        assert {"biz", "cw"} <= {item["product_key"] for item in data["products"]}
        assert "platform.user.query" in [item["name"] for item in data["collaborations"]]
        assert all(item["status"] != "disabled" for item in data["collaborations"])
        assert data["resource_types"] == []

    async def test_snapshot_with_resource_types(self) -> None:
        """资源类型段可单独请求（可能为空，形态恒为数组）。"""
        response = await self.http.get(f"{_API}/snapshot", params={"with": "resource_types"})

        assert response.status_code == 200
        data = response.json()["data"]
        assert isinstance(data["resource_types"], list)
        assert data["products"] == []

    async def test_snapshot_rejects_unknown_segment(self) -> None:
        """未支持的段名按参数非法拒绝（不静默回退数组）。"""
        response = await self.http.get(f"{_API}/snapshot", params={"with": "unknown"})

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_snapshot_blank_with_falls_back_to_array(self) -> None:
        """全逗号 / 空白串视为未请求，仍走缺省数组契约。"""
        response = await self.http.get(f"{_API}/snapshot", params={"with": " , "})

        assert response.status_code == 200
        assert isinstance(response.json()["data"], list)


class TestModuleDetailApi(PlatformCase):
    """明细（服务键优先、回退模块键）。"""

    async def test_detail_by_service_key(self) -> None:
        """按服务键命中平台服务行。"""
        response = await self.http.get(f"{_API}/platform")

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["module_key"] == "sys"
        assert data["service_key"] == "platform"

    async def test_detail_falls_back_to_module_key(self) -> None:
        """服务键未命中时回退模块键（`rpt` 的模块键与承载服务不同）。"""
        response = await self.http.get(f"{_API}/rpt")

        assert response.status_code == 200
        assert response.json()["data"]["service_key"] == "report"

    async def test_detail_not_found(self) -> None:
        """未登记 404 + 10002。"""
        response = await self.http.get(f"{_API}/absent-{self.ns.prefix}")

        assert response.status_code == 404
        assert response.json()["code"] == 10002


class TestModuleSnapshotHelperCoverage(PlatformDbCase):
    """能力段的两种不可见来源（视图替换 + 直调端点）。"""

    async def test_empty_catalog_adds_warning(self) -> None:
        """能力目录为空时给出警示（不静默），能力段为空。"""
        assert self.monkeypatch is not None
        self.monkeypatch.setattr(modules_api, "collaboration_catalog_view", lambda: ConcurrentStableList())

        response = await modules_api.catalog_snapshot(self.session, "collaborations")

        payload = response.data
        assert isinstance(payload, CatalogSnapshotResponse)
        assert payload.warnings.to_list()
        assert not payload.collaborations

    async def test_disabled_and_codes_records_are_hidden(self) -> None:
        """停用与 codes 类能力不下发（启用 / 弃用才可见）。"""
        assert self.monkeypatch is not None
        disabled = CollaborationRecord(
            name="probe.user.hidden",
            domain="user",
            kind=CollaborationKind.READ.value,
            contract_version="1.0.0",
            status=CollaborationStatus.DISABLED.value,
        )
        codes = CollaborationRecord(
            name="probe.user.codes",
            domain="user",
            kind=CollaborationKind.CODES.value,
            contract_version="1.0.0",
            status=CollaborationStatus.ENABLED.value,
        )
        visible = CollaborationRecord(
            name="probe.user.visible",
            domain="user",
            kind=CollaborationKind.READ.value,
            contract_version="1.0.0",
            status=CollaborationStatus.DEPRECATED.value,
            replacement="probe.user.other",
        )
        self.monkeypatch.setattr(
            modules_api,
            "collaboration_catalog_view",
            lambda: ConcurrentStableList((disabled, codes, visible)),
        )

        response = await modules_api.catalog_snapshot(self.session, "collaborations")

        payload = response.data
        assert isinstance(payload, CatalogSnapshotResponse)
        assert [item.name for item in payload.collaborations] == ["probe.user.visible"]
