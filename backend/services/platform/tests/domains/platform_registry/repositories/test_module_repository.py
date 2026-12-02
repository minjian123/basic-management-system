"""服务目录仓储（Kiwi 3341）：分组 / 状态 / 服务维度取数与分页。

`sys_module` 是平台自己拥有的服务目录表，由初始化通道播种（`SERVICE_CATALOG` 投影），本仓储**只读**。
共享库里有全部服务的行，故断言一律用「包含性 + 结构」口径：挑一条登记视图里的真实行作为命中基准，
未命中用命名空间派生的不存在键。
"""

from __future__ import annotations

import pytest

from bms_core.schemas.pagination import BasePageQuery
from bms_core.services.module_registry import service_catalog_view
from bms_platform.domains.platform_registry.repositories.module_repository import ModuleRepository
from tests_support.cases import PlatformDbCase

pytestmark = pytest.mark.kiwi_id(3341)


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


def _first_service() -> tuple[str, str]:
    """取登记视图里第一条有服务键的行（命中基准）。

    Returns:
        tuple[str, str]: （模块键, 服务键）。
    """
    for record in service_catalog_view():
        if record.service_key:
            return record.module_key, record.service_key
    raise AssertionError("服务目录视图里没有服务行（初始化通道未播种？）")


class TestCatalogLists(PlatformDbCase):
    """清单取数。"""

    async def test_list_all_contains_registered_service(self) -> None:
        """不带筛选时清单含登记视图里的服务行，且按主键升序。"""
        module_key, _service_key = _first_service()

        rows = await ModuleRepository(self.session).list_catalog()

        assert any(row.module_key == module_key for row in rows)
        assert [row.id for row in rows] == sorted(row.id for row in rows)

    async def test_list_filters_by_group_and_status(self) -> None:
        """分组 / 状态筛选生效（每条命中行都满足条件）。"""
        rows = await ModuleRepository(self.session).list_catalog(group="foundation", status="enabled")

        assert rows
        assert all(row.service_group == "foundation" for row in rows)
        assert all(row.status == "enabled" for row in rows)

    async def test_service_only_excludes_module_rows(self) -> None:
        """`service_only=True` 只回服务行（`service_key` 非空）。"""
        rows = await ModuleRepository(self.session).list_catalog(service_only=True)

        assert rows
        assert all(row.service_key for row in rows)


class TestCatalogPaging(PlatformDbCase):
    """分页与单条取数。"""

    async def test_page_filters_by_service_key(self) -> None:
        """按服务键筛选：总数与行数一致、行即该服务。"""
        _module_key, service_key = _first_service()

        rows, total = await ModuleRepository(self.session).page_catalog(_page(), service_key=service_key)

        assert total >= 1
        assert [row.service_key for row in rows] == [service_key]

    async def test_page_respects_size(self) -> None:
        """分页条数生效，总数是筛选后总数。"""
        rows, total = await ModuleRepository(self.session).page_catalog(_page(size=1))

        assert len(rows) == 1
        assert total >= 1

    async def test_page_ignores_unknown_sort_field(self) -> None:
        """白名单外排序字段被忽略、查询仍成功（回落主键升序）。"""
        rows, total = await ModuleRepository(self.session).page_catalog(_page(size=3, order_by="not_a_column"))

        assert len(rows) <= 3
        assert total >= 1
        assert [row.id for row in rows] == sorted(row.id for row in rows)

    async def test_get_by_key_hit_and_miss(self) -> None:
        """按模块键命中返回行，未命中返回 None。"""
        module_key, _service_key = _first_service()
        repo = ModuleRepository(self.session)

        hit = await repo.get_by_key(module_key)

        assert hit is not None
        assert hit.module_key == module_key
        assert await repo.get_by_key(f"{module_key}missing") is None

    async def test_get_by_service_key_hit_and_miss(self) -> None:
        """按服务键命中返回行，未命中返回 None。"""
        _module_key, service_key = _first_service()
        repo = ModuleRepository(self.session)

        hit = await repo.get_by_service_key(service_key)

        assert hit is not None
        assert hit.service_key == service_key
        assert await repo.get_by_service_key(f"{service_key}missing") is None
