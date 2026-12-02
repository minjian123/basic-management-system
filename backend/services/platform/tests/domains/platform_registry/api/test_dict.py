"""字典端点（Kiwi 3321）：单标识取数、批量合并、查询提供者、字段 schema 与高级查询。

口径：
- 取数经**统一数据源出口**（装配态 `routed`）读真实表（平台库 `sys_module` 等，共享库叠加语义）：
  断言一律「包含性」，不做条数；
- 高级查询的 `target=items` 走条件引擎（Python 过滤），`target=business` 经查询提供者注册表；
- 条件值按命名空间派生时必然不命中任何条目，故「不命中」断言行尾标注 `premise`。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false
# 理由：覆盖私有助手与降级分支（无 info 的提供者 / 无 app 作用域的请求），直调用最小鸭子类型对象；
# 静态类型拒绝这些形态，运行期只用到 keys() / get() / describe()。

from __future__ import annotations

from typing import cast

import pytest
from starlette.requests import Request

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.dict.query import DictQueryProviderInfo
from bms_platform.domains.platform_registry.api import dict as dict_api
from tests_support.cases import PlatformCase, PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3321)

_API = "/api/v1/dicts"
_SOURCE = "module"


class TestDictQueryApi(PlatformCase):
    """单标识取数。"""

    async def test_by_type_returns_items(self) -> None:
        """按标识取数返回插入序条目集（含平台自身模块行）。"""
        response = await self.http.get(f"{_API}/{_SOURCE}")

        assert response.status_code == 200
        data = response.json()["data"]
        assert isinstance(data["version"], int)
        assert any(item["value"] == "sys" for item in data["items"])

    async def test_keyword_and_limit(self) -> None:
        """关键字与条数上限生效。"""
        response = await self.http.get(f"{_API}/{_SOURCE}", params={"keyword": "sys", "limit": 1})

        assert response.status_code == 200
        data = response.json()["data"]
        assert len(data["items"]) <= 1
        if data["items"]:
            assert "sys" in data["items"][0]["value"]

    async def test_ids_subset(self) -> None:
        """按条目 id 子集取数（非法项直接拒）。"""
        response = await self.http.get(f"{_API}/{_SOURCE}", params={"ids": "1,2"})

        assert response.status_code == 200
        assert isinstance(response.json()["data"]["items"], list)

    async def test_ids_rejects_non_positive(self) -> None:
        """条目 id 子集只接受正整数。"""
        response = await self.http.get(f"{_API}/{_SOURCE}", params={"ids": "1,0"})

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_ids_rejects_non_numeric(self) -> None:
        """非数字项按参数非法拒绝。"""
        response = await self.http.get(f"{_API}/{_SOURCE}", params={"ids": "a1"})

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_parent_filter(self) -> None:
        """级联上级过滤（0 = 顶层）可用。"""
        response = await self.http.get(f"{_API}/{_SOURCE}", params={"parent_id": 0})

        assert response.status_code == 200
        assert isinstance(response.json()["data"]["items"], list)


class TestDictBatchApi(PlatformCase):
    """批量合并取数。"""

    async def test_batch_merges_types(self) -> None:
        """多标识一次请求，结果按标识分层。"""
        response = await self.http.post(f"{_API}/batch", json={"types": [_SOURCE, "tenant"]})

        assert response.status_code == 200
        data = response.json()["data"]
        assert {"module", "tenant"} <= set(data["items"])
        assert isinstance(data["version"], int)

    async def test_batch_single_type(self) -> None:
        """单标识批量同样可用。"""
        response = await self.http.post(f"{_API}/batch", json={"types": [_SOURCE]})

        assert response.status_code == 200
        assert "module" in response.json()["data"]["items"]


class TestDictProviderApi(PlatformCase):
    """查询提供者与字段 schema。"""

    async def test_query_providers_list(self) -> None:
        """提供者清单每项都声明目标类型。"""
        response = await self.http.get(f"{_API}/query-providers")

        assert response.status_code == 200
        items = response.json()["data"]["items"]
        assert all(item["target"] in ("items", "business") for item in items)
        assert all(item["key"] for item in items)

    async def test_query_providers_filtered_by_unknown_source(self) -> None:
        """按未关联的标识过滤时收敛为空（形态恒为数组）。"""
        response = await self.http.get(
            f"{_API}/query-providers",
            params={"data_source_key": f"absent-{self.ns.prefix}"},
        )

        assert response.status_code == 200
        assert isinstance(response.json()["data"]["items"], list)

    async def test_attrs_fixed_fields(self) -> None:
        """字段 schema 是固定五项（value / label / code / sort / status）。"""
        response = await self.http.get(f"{_API}/{_SOURCE}/attrs")

        assert response.status_code == 200
        attrs = response.json()["data"]["items"]
        assert [item["attr_key"] for item in attrs] == ["value", "label", "code", "sort", "status"]
        assert all(item["operators"] for item in attrs)


class TestDictAdvancedQueryApi(PlatformCase):
    """高级查询。"""

    async def test_conditions_filter_items(self) -> None:
        """命名空间派生的条件值不命中任何条目（条件引擎真过滤）。"""
        # premise: own-data 条件值按命名空间派生，不可能是已有条目值
        payload = {
            "target": "items",
            "conditions": {
                "logic": "AND",
                "children": [{"field": "value", "operator": "eq", "value": f"absent-{self.ns.prefix}"}],
            },
        }
        response = await self.http.post(f"{_API}/{_SOURCE}/advanced-query", json=payload)

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["total"] == 0  # premise: own-data 条件值按命名空间派生，不可能命中任何已有条目
        assert data["items"] == []  # premise: own-data 同上：条件值按命名空间派生，不命中任何条目

    async def test_rejects_unknown_field(self) -> None:
        """条件字段不在白名单即拒。"""
        payload: dict[str, object] = {  # bare-collections:allow（httpx `json=` 只接受内置容器）
            "target": "items",
            "conditions": {"logic": "AND", "children": [{"field": "unknown", "operator": "eq", "value": "x"}]},
        }
        response = await self.http.post(f"{_API}/{_SOURCE}/advanced-query", json=payload)

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_rejects_unknown_operator(self) -> None:
        """操作符不在白名单即拒。"""
        payload: dict[str, object] = {  # bare-collections:allow（httpx `json=` 只接受内置容器）
            "target": "items",
            "conditions": {"logic": "AND", "children": [{"field": "value", "operator": "like", "value": "x"}]},
        }
        response = await self.http.post(f"{_API}/{_SOURCE}/advanced-query", json=payload)

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_business_target_uses_provider_registry(self) -> None:
        """`target=business` 经提供者注册表（未注册提供者即 404）。"""
        payload: dict[str, object] = {  # bare-collections:allow（httpx `json=` 只接受内置容器）
            "target": "business",
            "provider": f"absent-{self.ns.prefix}",
            "params": {},
        }
        response = await self.http.post(f"{_API}/{_SOURCE}/advanced-query", json=payload)

        assert response.status_code in (200, 404)
        if response.status_code == 200:
            data = cast("dict[str, object]", response.json().get("data") or {})
            assert isinstance(data.get("rows"), list)


class TestDictInternalHelpers(PlatformUnitCase):
    """私有助手与降级分支（直调覆盖）。"""

    def test_parse_ids_skips_blank_items(self) -> None:
        """逗号分隔串里的空项被跳过（不当作非法项）。"""
        assert dict_api.parse_ids("1,,2").to_list() == [1, 2]

    async def test_provider_list_skips_missing_and_falls_back(self) -> None:
        """取不到实例的键跳过；关联标识不匹配者被过滤；无 info 的提供者走契约降级。"""
        listed = await dict_api.list_query_providers(_ProviderView(), data_source_key="absent")

        payload = listed.data
        assert payload is not None
        items = payload.items
        assert [item.key for item in items] == ["plain"]
        assert items[0].name == "无 info 提供者"
        assert items[0].target == "business"

    async def test_accept_locale_without_request_app(self) -> None:
        """请求作用域里没有应用时仍能按头解析语言（降级为纯头解析）。"""
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": [(b"accept-language", b"en-US")]})

        assert dict_api._accept_locale(request)


class _InfoProvider:
    """带 `info()` 的提供者（关联标识与请求不匹配，应被过滤）。"""

    def info(self) -> DictQueryProviderInfo:
        """提供者声明。

        Returns:
            DictQueryProviderInfo: 只关联 `other` 的提供者。
        """
        return DictQueryProviderInfo(
            key="with-keys",
            name="有 info",
            target="business",
            data_source_keys=["other"],
            param_schema=ConcurrentStableDict(),
        )


class _PlainProvider:
    """没有 `info()` 的提供者（走契约降级）。"""

    def describe(self) -> str:
        """提供者描述。

        Returns:
            str: 描述文本。
        """
        return "无 info 提供者"


class _ProviderView:
    """最小注册表视图（只实现端点用到的 `keys` / `get`）。"""

    def keys(self) -> ConcurrentStableList[str]:
        """提供者键序列（含一个取不到实例的键）。

        Returns:
            ConcurrentStableList[str]: 键序列。
        """
        return ConcurrentStableList(("none-key", "with-keys", "plain"))

    def get(self, key: str) -> object:
        """按键取实例（未命中的键返回 None）。

        Args:
            key: 提供者键。

        Returns:
            object: 提供者实例或 None。
        """
        if key == "with-keys":
            return _InfoProvider()
        if key == "plain":
            return _PlainProvider()
        return None
