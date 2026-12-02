"""查询方案端点（Kiwi 3219）：真实落库下列表与详情与存取与删除、默认方案三级优先级。

测试装配态 `[query_scheme_store]` 由装配层缺省置为 `sql`（`assembly.PluginWiring` 的缺省实现名），故这里
是**真实落库**：表 `sys_query_scheme` 在**租户库**、归属本域。方案用命名空间派生的 `field_key` 隔离；个人方案
按当前用户过滤（他人个人方案不出现在我调用的清单里），默认方案按「个人 > 租户 > 平台」解析。
"""

from __future__ import annotations

import httpx
import pytest

from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3219)

_SCHEME_API = "/api/v1/query-schemes"


class TestQuerySchemeApi(PlatformTenantSessionCase):
    """六个端点（清单 / 默认 / 详情 / 保存 / 更新 / 删除）。"""

    async def test_save_then_detail(self) -> None:
        """保存落库回带主键；详情能按主键取回同一方案。"""
        field_key = self.slug("qs-detail")
        payload = {
            "name": "我的筛选",
            "target": "business",
            "field_key": field_key,
            "conditions": {"keyword": "x"},
        }

        saved = await self.http.post(_SCHEME_API, json=payload)
        scheme_id = saved.json()["data"]["id"]
        detail = await self.http.get(f"{_SCHEME_API}/{scheme_id}")

        data = detail.json()["data"]
        assert data["name"] == "我的筛选"
        assert data["field_key"] == field_key
        assert data["conditions"] == {"keyword": "x"}
        assert data["scope"] == "user"

    async def test_list_is_scoped_by_field_key(self) -> None:
        """清单按表单标识收敛：只回本用例造的方案。"""
        field_key = self.slug("qs-list")
        await self.http.post(_SCHEME_API, json={"name": "方案A", "target": "business", "field_key": field_key})

        response = await self.http.get(_SCHEME_API, params={"target": "business", "field_key": field_key})

        names = [item["name"] for item in response.json()["data"]]
        assert names == ["方案A"]

    async def test_list_hides_other_users_personal_schemes(self) -> None:
        """他人个人方案不出现在我调用的清单里（个人方案按当前用户过滤）。"""
        field_key = self.slug("qs-others")
        await self.http.post(
            _SCHEME_API,
            json={"name": "他人方案", "target": "business", "field_key": field_key, "owner_id": 4242},
        )
        await self.http.post(
            _SCHEME_API,
            json={"name": "我的方案", "target": "business", "field_key": field_key},
        )

        response = await self.http.get(_SCHEME_API, params={"target": "business", "field_key": field_key})

        assert [item["name"] for item in response.json()["data"]] == ["我的方案"]

    async def test_default_scheme_priority(self) -> None:
        """默认方案三级优先级：个人 > 租户 > 平台。"""
        field_key = self.slug("qs-default")
        await self.http.post(
            _SCHEME_API,
            json={
                "name": "平台默认",
                "target": "business",
                "field_key": field_key,
                "scope": "platform",
                "is_default": True,
            },
        )
        platform_default = await self.http.get(
            _SCHEME_API + "/default", params={"target": "business", "field_key": field_key}
        )
        await self.http.post(
            _SCHEME_API,
            json={
                "name": "租户默认",
                "target": "business",
                "field_key": field_key,
                "scope": "tenant",
                "is_default": True,
            },
        )
        tenant_default = await self.http.get(
            _SCHEME_API + "/default", params={"target": "business", "field_key": field_key}
        )
        await self.http.post(
            _SCHEME_API,
            json={
                "name": "个人默认",
                "target": "business",
                "field_key": field_key,
                "scope": "user",
                "is_default": True,
            },
        )
        personal_default = await self.http.get(
            _SCHEME_API + "/default", params={"target": "business", "field_key": field_key}
        )

        assert platform_default.json()["data"]["name"] == "平台默认"
        assert tenant_default.json()["data"]["name"] == "租户默认"
        assert personal_default.json()["data"]["name"] == "个人默认"

    async def test_default_scheme_absent(self) -> None:
        """该表单标识下没有任何默认方案时返回 null。"""
        response = await self.http.get(
            _SCHEME_API + "/default", params={"target": "business", "field_key": self.slug("qs-nodefault")}
        )

        assert response.json()["data"] is None

    async def test_update_overrides_path_id(self) -> None:
        """更新：以路径主键为准（请求体里的 id 被覆盖），落库回读一致。"""
        field_key = self.slug("qs-upd")
        saved = await self.http.post(_SCHEME_API, json={"name": "旧名", "target": "business", "field_key": field_key})
        scheme_id = saved.json()["data"]["id"]

        updated = await self.http.put(
            f"{_SCHEME_API}/{scheme_id}", json={"id": 999, "name": "新名", "target": "business"}
        )
        detail = await self.http.get(f"{_SCHEME_API}/{scheme_id}")

        assert updated.json()["data"]["id"] == scheme_id
        assert detail.json()["data"]["name"] == "新名"

    async def test_update_missing(self) -> None:
        """更新不存在（10002 / 404）。"""
        response = await self.http.put(f"{_SCHEME_API}/424242", json={"name": "无", "target": "business"})

        assert response.json()["code"] == 10002

    async def test_detail_missing(self) -> None:
        """详情未命中（10002 / 404）。"""
        response = await self.http.get(f"{_SCHEME_API}/424242")

        assert response.json()["code"] == 10002

    async def test_delete_is_soft_and_idempotent(self) -> None:
        """删除是软删：删除后详情取不到；再删同主键仍返回成功（data 为空）。"""
        field_key = self.slug("qs-del")
        saved = await self.http.post(_SCHEME_API, json={"name": "待删", "target": "business", "field_key": field_key})
        scheme_id = saved.json()["data"]["id"]

        first = await self.http.delete(f"{_SCHEME_API}/{scheme_id}")
        detail = await self.http.get(f"{_SCHEME_API}/{scheme_id}")
        second = await self.http.delete(f"{_SCHEME_API}/{scheme_id}")

        assert first.json()["data"] is None
        assert detail.json()["code"] == 10002
        assert second.json()["data"] is None

    async def test_list_requires_target(self) -> None:
        """目标参数必填且取值域固定（缺失 / 非法都 10001）。"""
        missing = await self.http.get(_SCHEME_API)
        invalid = await self.http.get(_SCHEME_API, params={"target": "unknown"})

        assert missing.json()["code"] == 10001
        assert invalid.json()["code"] == 10001

    async def test_rejects_unknown_field(self) -> None:
        """契约禁止未知字段（避免前端把旧字段名当新字段传而被静默忽略）。"""
        response = await self.http.post(_SCHEME_API, json={"name": "x", "target": "items", "query": {"keyword": "x"}})

        assert response.json()["code"] == 10001

    async def test_requires_login(self) -> None:
        """未登录访问被拒（401）。"""
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(_SCHEME_API, params={"target": "items"})

        assert response.status_code == 401
