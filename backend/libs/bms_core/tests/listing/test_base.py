"""列表偏好与查询方案契约（Kiwi 2734）：偏好键、密度取值与三级作用域。

为什么钉住：列表偏好键 `list.{form_key}` 是读写同一份偏好的唯一坐标，前缀写错就变成「设置没保存」；
查询方案作用域（个人 / 租户 / 平台）与目标（字典条目 / 列表筛选）决定「谁的方案、管哪个界面」，
枚举值进了库就是存量数据，改名等于静默丢方案；默认方案解析优先级（个人 > 租户 > 平台）也由这层约定。
方案契约的 `conditions` / `params` / `layout` 缺省为 None（不是空对象），实现侧据此区分「未配置」与「配空」。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION
from bms_core.listing.base import (
    LIST_DENSITIES,
    LIST_PREF_KEY_PREFIX,
    BaseQuerySchemeStore,
    ListColumnPreference,
    ListPreference,
    QueryScheme,
    QuerySchemeScope,
    QuerySchemeTarget,
    build_list_pref_key,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2734)


class TestPreferenceKey(UnitCase):
    """偏好键与密度取值。"""

    async def test_prefix_and_builder(self) -> None:
        """键形态固定为 `list.{form_key}`（偏好基座按前缀分域）。"""
        assert LIST_PREF_KEY_PREFIX == "list"
        assert build_list_pref_key("bms.user") == "list.bms.user"

    async def test_densities(self) -> None:
        """密度取值两种（对齐用户喜好口径）。"""
        assert list(LIST_DENSITIES) == ["default", "small"]


class TestPreferences(UnitCase):
    """列偏好与列表偏好。"""

    async def test_column_defaults(self) -> None:
        """列缺省可见、序 0、无宽度。"""
        column = ListColumnPreference(prop="name")

        assert column.visible is True
        assert column.order == 0
        assert column.width is None

    async def test_list_preference_defaults(self) -> None:
        """缺省每页 20、密度 default、列与筛选为空集合。"""
        preference = ListPreference()

        assert preference.page_size == 20
        assert preference.density == "default"
        assert isinstance(preference.columns, ConcurrentStableList)
        assert isinstance(preference.query, ConcurrentStableDict)

    async def test_page_size_bounds(self) -> None:
        """每页条数 1 ~ 200（下限防空页、上限防拖库）。"""
        with pytest.raises(Exception, match="greater than or equal to 1"):
            ListPreference(page_size=0)
        with pytest.raises(Exception, match="less than or equal to 200"):
            ListPreference(page_size=201)

    async def test_columns_are_nested_contracts(self) -> None:
        """列偏好逐条校验为列契约（不是裸映射）。"""
        preference = ListPreference.model_validate({"columns": [{"prop": "name", "visible": False}]})

        assert isinstance(preference.columns[0], ListColumnPreference)
        assert preference.columns[0].visible is False


class TestScheme(UnitCase):
    """查询方案：作用域 / 目标枚举与契约缺省。"""

    async def test_enums(self) -> None:
        """作用域与目标取值固定（存量数据按值匹配）。"""
        assert [item.value for item in QuerySchemeScope] == ["user", "tenant", "platform"]
        assert [item.value for item in QuerySchemeTarget] == ["items", "business"]

    async def test_defaults(self) -> None:
        """缺省个人方案、无归属、非默认、非共享、启用、三份 JSON 未配置为 None。"""
        scheme = QueryScheme(name="常用", target=QuerySchemeTarget.BUSINESS)

        assert scheme.scope is QuerySchemeScope.USER
        assert scheme.id is None
        assert scheme.owner_id is None
        assert scheme.is_default is False
        assert scheme.shared is False
        assert scheme.status == "enabled"
        assert scheme.conditions is None
        assert scheme.params is None
        assert scheme.layout is None

    async def test_conditions_are_collections(self) -> None:
        """条件 / 参数 / 展示配置落插入序集合类（读写两侧同形）。"""
        scheme = QueryScheme(
            name="常用",
            target=QuerySchemeTarget.ITEMS,
            data_source_key="bms.user",
            conditions=ConcurrentStableDict({"dept_id": 1}),
        )

        assert isinstance(scheme.conditions, ConcurrentStableDict)
        assert scheme.data_source_key == "bms.user"


class TestInjection(UnitCase):
    """依赖注入口：按装配配置解析存储实现。"""

    async def test_resolves_from_assembly_settings(self) -> None:
        """从请求装配配置解析（测试基座声明 null 档即得占位存储）。"""
        from types import SimpleNamespace
        from typing import Any, cast

        from fastapi import Request

        from bms_core.core.config import Settings
        from bms_core.listing.base import get_query_scheme_store

        settings = Settings.model_validate({"query_scheme_store": {"provider": "null"}})
        request = cast("Request", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings))))

        store: Any = get_query_scheme_store(request)

        assert isinstance(store, BaseQuerySchemeStore)
        assert await store.get(1) is None


class TestPort(UnitCase):
    """存储端口：标识与抽象面。"""

    async def test_identity(self) -> None:
        """端口标识与契约版本（装配按 `[query_scheme_store].provider` 解析）。"""
        assert BaseQuerySchemeStore.key == "query_scheme_store"
        assert BaseQuerySchemeStore.plugin_key == "query_scheme_store"
        assert BaseQuerySchemeStore.contract_version == DEFAULT_CONTRACT_VERSION

    async def test_abstract_surface(self) -> None:
        """端口面五项：列表 / 详情 / 保存 / 删除 / 默认解析。"""
        assert BaseQuerySchemeStore.__abstractmethods__ == frozenset(
            {"list", "get", "save", "delete", "resolve_default"}
        )
