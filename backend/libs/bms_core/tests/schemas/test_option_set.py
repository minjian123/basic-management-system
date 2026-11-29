"""选项集只读快照契约（Kiwi 2706）：条目字段、`value` 唯一真值来源与保序清单。

为什么钉住：选项集是「字典页 / 下拉 / 标签颜色」的统一数据面。`value` 是唯一真值来源（`label` 只做展示，
`label_key` 供 i18n 回退），一旦有调用方拿 `label` 当值存储，多语言切换后数据就对不上了；
`disabled` 只拦「新增选择」而存量值仍可回显——这条语义若被实现成过滤掉条目，历史单据的标签会凭空消失。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.option_set import OptionSetItemResponse, OptionSetListResponse, OptionSetResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2706)


class TestItem(UnitCase):
    """选项条目默认值。"""

    async def test_defaults(self) -> None:
        """缺省空标签、无 i18n 键、无语义色、可新增、序为 0。"""
        item = OptionSetItemResponse(value="active")

        assert item.label == ""
        assert item.label_key is None
        assert item.color is None
        assert item.disabled is False
        assert item.sort == 0

    async def test_disabled_item_keeps_value(self) -> None:
        """停用只标记不可新增，`value` 仍在（存量数据要能回显）。"""
        item = OptionSetItemResponse(value="legacy", disabled=True)

        assert item.value == "legacy"
        assert item.disabled is True


class TestOptionSet(UnitCase):
    """选项集快照与清单。"""

    async def test_items_are_collection_and_ordered(self) -> None:
        """条目按 `sort` 升序、同序保声明顺序；落插入序集合类。"""
        option_set = OptionSetResponse(
            option_set_key="bms.datasource.kind",
            name="数据源类型",
            namespace="bms",
            version=3,
            items=[
                OptionSetItemResponse(value="dict", sort=1),
                OptionSetItemResponse(value="form", sort=2),
            ],
        )

        assert isinstance(option_set.items, ConcurrentStableList)
        assert [item.value for item in option_set.items] == ["dict", "form"]
        assert option_set.version == 3

    async def test_list_keeps_request_order(self) -> None:
        """清单按请求顺序返回（页面按声明顺序渲染分组）。"""
        response = OptionSetListResponse(
            items=[
                OptionSetResponse(
                    option_set_key="bms.b",
                    name="B",
                    namespace="bms",
                    version=1,
                    items=ConcurrentStableList([OptionSetItemResponse(value="x")]),
                ),
                OptionSetResponse(
                    option_set_key="bms.a",
                    name="A",
                    namespace="bms",
                    version=1,
                    items=ConcurrentStableList([OptionSetItemResponse(value="y")]),
                ),
            ]
        )

        assert [item.option_set_key for item in response.items] == ["bms.b", "bms.a"]
