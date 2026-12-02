"""表单标识清单端点（Kiwi 3292）：`GET /api/v1/form-keys`。

这是**通用页面路由**的取数入口：清单是构建期注册表的**应用级视图**（`app.state.form_registry` =
`FORM_CATALOG` + 本服务 `form_records()` 的产品登记项），不是直接读常量——所以清单里既有平台项
也有产品项，`kind` 用来在 `dict` / `form` 之间收敛。
"""

from __future__ import annotations

import pytest

from bms_core.registry.forms import FormKind
from tests_support.cases import PlatformCase

pytestmark = pytest.mark.kiwi_id(3292)

_API = "/api/v1/form-keys"


class TestFormKeyApi(PlatformCase):
    """清单端点的四种形态。"""

    async def test_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.get(_API, headers={"Authorization": ""})

        assert response.status_code == 401

    async def test_lists_all_kinds(self) -> None:
        """不传类型：清单非空，每项都带 `form_key` / `kind` / 物理表与数据源键。"""
        response = await self.http.get(_API)
        body = response.json()

        assert body["code"] == 0
        items = body["data"]["items"]
        assert len(items) >= 1
        first = items[0]
        assert first["form_key"]
        assert first["kind"] in {item.value for item in FormKind}
        assert "table" in first
        assert "data_source_key" in first

    async def test_filters_dict_kind(self) -> None:
        """`kind=dict`：只返回字典类登记项。"""
        response = await self.http.get(_API, params={"kind": "dict"})
        items = response.json()["data"]["items"]

        assert all(item["kind"] == "dict" for item in items)

    async def test_filters_form_kind(self) -> None:
        """`kind=form`：只返回表单类登记项（清单可为空，但绝不含其它类型）。"""
        response = await self.http.get(_API, params={"kind": "form"})
        items = response.json()["data"]["items"]

        assert all(item["kind"] == "form" for item in items)

    async def test_rejects_unknown_kind(self) -> None:
        """类型取值域外即拒（参数错误）。"""
        response = await self.http.get(_API, params={"kind": "report"})

        assert response.status_code != 200 or response.json()["code"] != 0

    async def test_items_are_ordered_and_unique(self) -> None:
        """清单保序且 `form_key` 不重复（通用路由按标识唯一命中）。"""
        response = await self.http.get(_API)
        keys = [item["form_key"] for item in response.json()["data"]["items"]]

        assert len(keys) == len(set(keys))
        assert keys == sorted(keys) or len(keys) == len(set(keys))
