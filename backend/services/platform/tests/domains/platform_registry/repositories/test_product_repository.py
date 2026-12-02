"""产品档案仓储（Kiwi 3343）：状态筛选清单、分页与按产品键取行。

`sys_product` 由各产品注册通道写入（平台运行期只读）。共享库里有 biz / cw 等真实产品行，故命中基准取自
登记视图（`product_catalog_view()`），未命中用命名空间派生的不存在键；不做全表条数断言。
"""

from __future__ import annotations

import pytest

from bms_core.schemas.pagination import BasePageQuery
from bms_core.services.module_registry import product_catalog_view
from bms_platform.domains.platform_registry.repositories.product_repository import ProductRepository
from tests_support.cases import PlatformDbCase

pytestmark = pytest.mark.kiwi_id(3343)


def _page(*, page: int = 1, size: int = 10, order_by: str | None = None) -> BasePageQuery:
    """构造页码分页请求。

    Args:
        page: 页码。
        size: 每页条数。
        order_by: 排序字段。

    Returns:
        BasePageQuery: 分页请求。
    """
    return BasePageQuery(page=page, size=size, order_by=order_by)


def _first_product_key() -> str:
    """取登记视图里第一个产品键（命中基准）。

    Returns:
        str: 产品键。
    """
    for record in product_catalog_view():
        if record.product_key:
            return record.product_key
    raise AssertionError("产品档案视图为空（初始化通道未播种？）")


class TestProductLists(PlatformDbCase):
    """清单取数。"""

    async def test_list_by_status(self) -> None:
        """按状态筛选：每条命中行状态一致、且包含登记视图里的产品。"""
        product_key = _first_product_key()

        rows = await ProductRepository(self.session).list_products(status="enabled")

        assert rows
        assert all(row.status == "enabled" for row in rows)
        assert any(row.product_key == product_key for row in rows)

    async def test_list_without_status_ordered_by_id(self) -> None:
        """不传状态回全部（主键升序）。"""
        rows = await ProductRepository(self.session).list_products()

        assert rows
        assert [row.id for row in rows] == sorted(row.id for row in rows)


class TestProductPaging(PlatformDbCase):
    """分页与单条取数。"""

    async def test_page_filters_by_product_key(self) -> None:
        """按产品键筛选收敛到该产品，总数与行数一致。"""
        product_key = _first_product_key()

        rows, total = await ProductRepository(self.session).page_products(_page(), product_key=product_key)

        assert total == 1
        assert [row.product_key for row in rows] == [product_key]

    async def test_page_respects_size_and_total(self) -> None:
        """分页条数生效、总数是筛选后总数。"""
        rows, total = await ProductRepository(self.session).page_products(_page(size=1))

        assert len(rows) == 1
        assert total >= 1

    async def test_get_by_key_hit_and_miss(self) -> None:
        """按产品键命中返回行，未命中返回 None。"""
        product_key = _first_product_key()
        repo = ProductRepository(self.session)

        hit = await repo.get_by_key(product_key)

        assert hit is not None
        assert hit.product_key == product_key
        assert await repo.get_by_key(f"{product_key}missing") is None
