"""表归属查询门面（Kiwi 2725）：单一来源的前缀 / 归属 / 清单查询。

为什么钉住：Static 校验、例外白名单校验与运行时守卫**共用这一处**取表归属——各自查表就会漂移，
表现是「静态检查通过、运行时拦下」这类最难查的错。门面还要保证返回形态是集合类（下游按集合判包含），
并区分三种「没有归属」：未登记（None）、基础设施（`*`）、不归域（空串）。
"""

from __future__ import annotations

import pytest

from bms_core.boundary.directory import (
    is_infrastructure,
    known_prefixes,
    known_services,
    known_tables,
    owned_tables_for,
    owned_tables_for_domain,
    table_domain,
    table_owner,
    table_owners_map,
    table_prefix_of,
    table_records,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2725)


class TestPrefix(UnitCase):
    """表名前缀提取。"""

    async def test_takes_first_segment(self) -> None:
        """首个 `_` 前段加回下划线。"""
        assert table_prefix_of("sys_user") == "sys_"
        assert table_prefix_of("pur_order_item") == "pur_"

    async def test_without_underscore_returns_itself(self) -> None:
        """无下划线时原样返回（前导临时表 / 方言内部表）。"""
        assert table_prefix_of("users") == "users"


class TestOwnership(UnitCase):
    """归属查询与三种「无归属」。"""

    async def test_owner_of_registered_table(self) -> None:
        """平台表归属平台服务。"""
        assert table_owner("sys_user") == "platform"

    async def test_unknown_table_has_no_owner(self) -> None:
        """未登记表无归属（`None` 表示无从判定）。"""
        assert table_owner("bms_unknown_table") is None

    async def test_infrastructure_tables_are_star_owned(self) -> None:
        """基础设施表归属 `*`（每服务自有），且能显式识别。"""
        assert table_owner("sys_outbox") == "*"
        assert is_infrastructure("sys_outbox") is True
        assert is_infrastructure("sys_user") is False

    async def test_domain_of_registered_and_domainless(self) -> None:
        """归属域：已登记表返回域标识，不归域返回空串，未登记返回 None。"""
        assert table_domain("sys_user") == "user"
        assert table_domain("sys_outbox") == ""
        assert table_domain("bms_unknown_table") is None

    async def test_owner_map_is_snapshot_mapping(self) -> None:
        """表名 → 归属映射快照（集合类，可直接按下标取）。"""
        mapping = table_owners_map()

        assert isinstance(mapping, ConcurrentStableDict)
        assert mapping.get("sys_user") == "platform"

    async def test_records_snapshot(self) -> None:
        """归属记录快照与登记表名数量一致。"""
        records = table_records()

        assert isinstance(records, ConcurrentStableList)
        assert len(records) == len(known_tables())


class TestCatalogQueries(UnitCase):
    """清单查询：表 / 前缀 / 服务。"""

    async def test_known_tables_contains_owned_table(self) -> None:
        """已登记表名集合包含平台表。"""
        tables = known_tables()

        assert isinstance(tables, ConcurrentStableSet)
        assert "sys_user" in tables

    async def test_known_prefixes_cover_catalog_and_owned(self) -> None:
        """前缀集合由服务目录前缀与归属表前缀合并而来。"""
        prefixes = known_prefixes()

        assert "sys_" in prefixes
        assert "txn_" in prefixes

    async def test_known_services_are_service_keys(self) -> None:
        """服务标识集合来自服务目录（含平台）。"""
        services = known_services()

        assert "platform" in services
        assert "txn" in services

    async def test_owned_tables_for_service(self) -> None:
        """按服务取表：平台表在列，且可按「是否含预留」收窄。"""
        all_tables = owned_tables_for("platform")
        actual = owned_tables_for("platform", include_planned=False)

        assert "sys_user" in all_tables
        assert actual <= all_tables

    async def test_owned_tables_for_domain(self) -> None:
        """按业务域取表：用户域含 `sys_user`。"""
        tables = owned_tables_for_domain("user")

        assert "sys_user" in tables
        assert "sys_role" not in tables
