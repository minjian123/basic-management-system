"""数据权限扩展注册表（Kiwi 2717）：描述清单 + 求值器两本册子。

为什么钉住：扩展权限是「预设 / 二次开发注册的后端筛选器」，界面**按描述清单决定显不显示该 Tab**，
运行期**按求值器决定能不能算条件**——两本册子缺一就会出现「界面能选、后端不生效」或「后端支持、
界面看不见」。两边都按 `key` 登记且登记序即展示序，故覆盖语义与保序都要钉住；空清单是「平台未注册
任何扩展」的合法态（界面不显示 Tab），不是错误。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.scope.base import ScopeCondition
from bms_core.scope.extensions import (
    DataScopeExtensionInfo,
    register_data_scope_extension,
    register_scope_extension_resolver,
    registered_data_scope_extensions,
    reset_data_scope_extensions,
    reset_scope_extension_resolvers,
    scope_extension_resolver,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2717)


class TestDescriptions(UnitCase):
    """扩展描述清单：登记、保序、覆盖、清空。"""

    def setup_method(self) -> None:
        """每条用例从空册子开始。"""
        reset_data_scope_extensions()

    def teardown_method(self) -> None:
        """收尾清空。"""
        reset_data_scope_extensions()

    async def test_empty_by_default(self) -> None:
        """平台缺省无注册项（界面因此不显示扩展权限 Tab）。"""
        assert len(registered_data_scope_extensions()) == 0

    async def test_defaults_of_description(self) -> None:
        """描述缺省不带参数（`has_params` 只有需要参数的自定义扩展才置真）。"""
        assert DataScopeExtensionInfo(key="dept_tree", label="本部门及下级").has_params is False

    async def test_registration_keeps_order_and_overrides(self) -> None:
        """登记序即展示序；同 key 覆盖不改变位置。"""
        register_data_scope_extension(DataScopeExtensionInfo(key="dept_tree", label="本部门及下级"))
        register_data_scope_extension(DataScopeExtensionInfo(key="region_custom", label="自定义区域", has_params=True))
        register_data_scope_extension(DataScopeExtensionInfo(key="dept_tree", label="本部门含下级"))

        listed = registered_data_scope_extensions()
        assert [item.key for item in listed] == ["dept_tree", "region_custom"]
        assert listed[0].label == "本部门含下级"
        assert listed[1].has_params is True


class TestResolvers(UnitCase):
    """求值器册子：登记、解析、未注册、清空。"""

    def setup_method(self) -> None:
        """每条用例从空册子开始。"""
        reset_scope_extension_resolvers()

    def teardown_method(self) -> None:
        """收尾清空。"""
        reset_scope_extension_resolvers()

    async def test_unknown_resolver_is_none(self) -> None:
        """未注册返回 None（调用方按「未注册即不生效 + 上报」处置，不静默放行）。"""
        assert scope_extension_resolver("dept_tree") is None

    async def test_registered_resolver_is_reusable(self) -> None:
        """登记的求值器按 key 取回并可反复调用（配置行整批交给它，跨行语义由扩展方解析）。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        def _resolve(
            data_source_key: str, rows: ConcurrentStableList[ConcurrentStableDict[str, object]]
        ) -> ConcurrentStableList[ScopeCondition]:
            calls.add(f"{data_source_key}:{len(rows)}")
            return ConcurrentStableList([ScopeCondition("dept_id", "eq", rows[0].get("dept_id"))])

        register_scope_extension_resolver("dept_tree", _resolve)
        resolved = scope_extension_resolver("dept_tree")

        assert resolved is not None
        conditions = resolved("bms.user", ConcurrentStableList([ConcurrentStableDict({"dept_id": 9})]))
        assert conditions[0].value == 9
        assert list(calls) == ["bms.user:1"]

    async def test_reset_clears_resolvers(self) -> None:
        """清空后回到未注册态（用例隔离口径）。"""
        register_scope_extension_resolver(
            "dept_tree", lambda data_source_key, rows: ConcurrentStableList[ScopeCondition]()
        )
        reset_scope_extension_resolvers()

        assert scope_extension_resolver("dept_tree") is None
