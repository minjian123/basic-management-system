"""分页契约（Kiwi 2707）：页码限深、条数上下界、游标分页请求与两种响应形状。

为什么逐条钉住：页码分页是「用户能把系统拖慢」的最短路径——`page=1000000` 会让数据库做一次
超大 OFFSET 扫描，所以页码有**硬上限**且超限按参数非法拒绝（不是截断到上限，静默截断等于给用户
返回错误数据）。大数据量列表必须走游标分页，那条路径不受页码限深影响。响应两种形状（页码 / 游标）
的字段名被前端直接消费，改一个名字就断一片列表页。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.schemas.pagination import BaseCursorQuery, BaseCursorResponse, BasePageQuery, BasePageResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2707)


class TestPageQuery(UnitCase):
    """页码分页请求：缺省值、条数上下界与页码限深。"""

    async def test_defaults(self) -> None:
        """缺省第一页、每页 20 条。"""
        query = BasePageQuery()

        assert (query.page, query.size) == (1, 20)

    async def test_size_bounds(self) -> None:
        """每页条数 1 ~ 200（下界防 0 条的死循环，上界防一次拉全表）。"""
        with pytest.raises(ValidationError, match="greater than or equal to 1"):
            BasePageQuery(size=0)
        with pytest.raises(ValidationError, match="less than or equal to 200"):
            BasePageQuery(size=201)

    async def test_page_must_be_positive(self) -> None:
        """页码从 1 起（0 / 负数不是合法页码）。"""
        with pytest.raises(ValidationError, match="greater than or equal to 1"):
            BasePageQuery(page=0)

    async def test_page_depth_limit_comes_from_settings(self) -> None:
        """页码上限取 `[pagination].max_page`：等于上限放行、超一格即参数非法。"""
        max_page = get_settings().pagination.max_page

        assert BasePageQuery(page=max_page).page == max_page
        with pytest.raises(ValidationError, match="页码超出上限"):
            BasePageQuery(page=max_page + 1)

    async def test_query_keeps_sort_parameters(self) -> None:
        """分页请求天然带排序参数（列表接口统一排序入口）。"""
        query = BasePageQuery(order_by="created_at")

        assert query.order_by == "created_at"
        assert len(query.specs()) == 1


class TestPageResponse(UnitCase):
    """页码分页响应：列表字段落插入序集合类，JSON 输出内置数组。"""

    async def test_list_field_is_collection_class(self) -> None:
        """列表字段校验后落插入序集合类（契约集合口径）。"""
        response = BasePageResponse[int](list=ConcurrentStableList[int]([1, 2]), total=2, page=1, size=20)

        assert isinstance(response.list, ConcurrentStableList)
        assert list(response.list) == [1, 2]

    async def test_json_shape(self) -> None:
        """JSON 输出 `list` / `total` / `page` / `size` 四字段（前端分页器直接消费）。"""
        response = BasePageResponse[int](list=ConcurrentStableList[int]([1]), total=1, page=1, size=20)

        assert response.model_dump_json() == '{"list":[1],"total":1,"page":1,"size":20}'


class TestCursorQuery(UnitCase):
    """游标分页请求 / 响应：首页无游标、每批条数有界、响应带 `next_cursor` 与 `has_more`。"""

    async def test_query_defaults(self) -> None:
        """首页不传游标、每批 20 条。"""
        query = BaseCursorQuery()

        assert query.cursor is None
        assert query.limit == 20

    async def test_limit_bounds(self) -> None:
        """每批条数与页码分页同口径（1 ~ 200）。"""
        with pytest.raises(ValidationError, match="greater than or equal to 1"):
            BaseCursorQuery(limit=0)
        with pytest.raises(ValidationError, match="less than or equal to 200"):
            BaseCursorQuery(limit=201)

    async def test_response_shape(self) -> None:
        """响应带下一批游标与「还有更多」标记（无游标即到底，不留空页）。"""
        response = BaseCursorResponse[int](list=ConcurrentStableList[int]([1]), next_cursor="abc", has_more=True)

        assert response.next_cursor == "abc"
        assert response.has_more is True
        assert response.model_dump_json() == '{"list":[1],"next_cursor":"abc","has_more":true}'
