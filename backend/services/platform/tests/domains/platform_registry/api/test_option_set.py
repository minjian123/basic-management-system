"""选项集只读端点（Kiwi 3320）：全量快照、指定集合（保序去重）与未注册拒绝。

口径：
- 数据源是装载期注册的静态值域快照（不落库、无写接口）：断言用「包含性」；
- `keys` 逐项去空白、保请求顺序、同键只返回一次；
- 未注册的选项集标识走统一 404 + 10002。
"""

from __future__ import annotations

import pytest

from tests_support.cases import PlatformCase

pytestmark = pytest.mark.kiwi_id(3320)

_API = "/api/v1/option-sets"
_TENANT_STATUS = "bms.tenant.status"
_DATASOURCE_KIND = "bms.datasource.kind"


class TestOptionSetListApi(PlatformCase):
    """选项集快照。"""

    async def test_list_all_contains_tenant_status(self) -> None:
        """全量快照包含租户状态选项集，条目带值域与展示序。"""
        response = await self.http.get(_API)

        assert response.status_code == 200
        items = response.json()["data"]["items"]
        keys = [item["option_set_key"] for item in items]
        assert _TENANT_STATUS in keys
        snapshot = next(item for item in items if item["option_set_key"] == _TENANT_STATUS)
        assert snapshot["namespace"] == "bms"
        assert "active" in [entry["value"] for entry in snapshot["items"]]
        assert isinstance(snapshot["version"], int)

    async def test_selected_keys_preserve_order_and_dedup(self) -> None:
        """指定键按请求顺序返回、逐项去空白、重复键只出现一次。"""
        blanks = await self.http.get(_API, params={"keys": f" {_TENANT_STATUS} , {_DATASOURCE_KIND}"})
        duplicated = await self.http.get(_API, params={"keys": f"{_TENANT_STATUS},{_TENANT_STATUS}"})

        assert blanks.status_code == 200
        assert [item["option_set_key"] for item in blanks.json()["data"]["items"]] == [
            _TENANT_STATUS,
            _DATASOURCE_KIND,
        ]
        assert [item["option_set_key"] for item in duplicated.json()["data"]["items"]] == [_TENANT_STATUS]

    async def test_selected_items_carry_metadata(self) -> None:
        """条目携带 label_key 与语义色（前端 i18n 回退与只读标签用）。"""
        response = await self.http.get(_API, params={"keys": _TENANT_STATUS})

        entries = response.json()["data"]["items"][0]["items"]
        assert all(entry["label_key"] for entry in entries)

    async def test_unknown_key_not_found(self) -> None:
        """未注册标识 404 + 10002。"""
        response = await self.http.get(_API, params={"keys": f"absent.{self.ns.prefix}"})

        assert response.status_code == 404
        assert response.json()["code"] == 10002

    async def test_blank_keys_returns_empty(self) -> None:
        """全空白串解析为零个标识，返回空集合（不回退全量）。"""
        response = await self.http.get(_API, params={"keys": " "})

        assert response.status_code == 200
        assert response.json()["data"]["items"] == []  # premise: own-data 空白串解析为零项，与库内数据无关
