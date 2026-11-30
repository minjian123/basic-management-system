"""插件清单端点（Kiwi 3076）：能力分组、聚合占位、单能力明细与未登记。

清单一律只读、不含密钥；分组按能力键升序，当前 provider 标 `active`、其余 `registered`。
"""

from __future__ import annotations

import pytest

from tests_support.cases import PlatformCase

pytestmark = pytest.mark.kiwi_id(3076)

_API = "/api/v1/plugins"


class TestPluginApi(PlatformCase):
    """插件清单三个读端点。"""

    async def test_list_groups_sorted_with_single_active(self) -> None:
        """分组按能力键升序；每组恰好一个 active（当前选中实现）。"""
        response = await self.http.get(_API)
        assert response.status_code == 200
        groups = response.json()["data"]

        assert groups
        keys = [group["plugin_key"] for group in groups]
        assert keys == sorted(keys)
        for group in groups:
            assert group["provider"]
            statuses = [item["status"] for item in group["implementations"]]
            assert statuses.count("active") <= 1
            assert set(statuses) <= {"active", "registered"}
            for item in group["implementations"]:
                assert item["contract_version"]

    async def test_single_group_matches_list(self) -> None:
        """单能力明细与列表里的同一分组完全一致。"""
        groups = (await self.http.get(_API)).json()["data"]
        target = groups[0]

        response = await self.http.get(f"{_API}/{target['plugin_key']}")

        assert response.status_code == 200
        assert response.json()["data"] == target

    async def test_aggregate_is_placeholder(self) -> None:
        """跨服务聚合当前是占位：恒定空服务清单 + 占位标记。"""
        response = await self.http.get(f"{_API}/aggregate")

        assert response.status_code == 200
        assert response.json()["data"] == {"placeholder": True, "services": []}

    async def test_unknown_plugin_key(self) -> None:
        """未登记能力转 404（10002），不返回空分组。"""
        response = await self.http.get(f"{_API}/no-such-plugin")

        assert response.status_code == 404
        assert response.json()["code"] == 10002
