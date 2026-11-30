"""demo 端点（Kiwi 3073）：新增 / 列表 / 详情 / 更新 / 删除与未命中。

demo 服务是进程级内存仓储（装配一次、全 worker 共用一个应用实例），列表断言一律「包含本用例
造的那条」，不对全表口径下结论。
"""

from __future__ import annotations

import pytest

from tests_support.cases import PlatformCase

pytestmark = pytest.mark.kiwi_id(3073)

_API = "/api/v1/demos"


class TestDemoApi(PlatformCase):
    """五层样板的端点链路。"""

    async def test_full_crud_flow(self) -> None:
        """新增 → 列表可见 → 详情 → 更新 → 删除 → 再取即未命中。"""
        name = self.ns.code("demo")
        created = await self.http.post(_API, json={"name": name})
        assert created.status_code == 200
        body = created.json()
        assert body["code"] == 0
        demo_id = body["data"]["id"]
        assert body["data"]["name"] == name

        listed = await self.http.get(_API)
        assert listed.json()["code"] == 0
        assert any(item["id"] == demo_id for item in listed.json()["data"])

        detail = await self.http.get(f"{_API}/{demo_id}")
        assert detail.json()["data"] == {"id": demo_id, "name": name}

        updated = await self.http.put(f"{_API}/{demo_id}", json={"name": self.ns.code("demo-new")})
        assert updated.json()["code"] == 0
        assert updated.json()["data"]["name"] == self.ns.code("demo-new")

        deleted = await self.http.delete(f"{_API}/{demo_id}")
        assert deleted.json()["code"] == 0
        assert deleted.json()["data"] is None

        missing = await self.http.get(f"{_API}/{demo_id}")
        assert missing.status_code == 404
        assert missing.json()["code"] == 10002

    async def test_missing_record_paths(self) -> None:
        """更新 / 删除未命中同样转 404（服务层未找到由全局处理器统一转）。"""
        updated = await self.http.put(f"{_API}/99999999", json={"name": "x"})
        deleted = await self.http.delete(f"{_API}/99999999")

        assert updated.status_code == 404
        assert updated.json()["code"] == 10002
        assert deleted.status_code == 404
        assert deleted.json()["code"] == 10002

    async def test_name_validation(self) -> None:
        """名称为空即参数错误（10001），不落库。"""
        rejected = await self.http.post(_API, json={"name": ""})

        assert rejected.json()["code"] == 10001
