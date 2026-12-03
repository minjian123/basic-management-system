"""客户端仓储（`sys_client`）：按标识取行 + 管理面筛选分页 + 排序白名单。

客户端表与 IdP 配置表同库同构：断言同样先按命名空间收敛，不做全局排序 / 全表计数。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.pagination import BasePageQuery
from bms_identity.domains.identity_federation.repositories.client import SysClientRepository
from tests_support.service_cases import IdentityDbCase

pytestmark = pytest.mark.kiwi_id(3475)


class _Case(IdentityDbCase):
    """本文件共用：取仓储 + 收敛自己的行。"""

    def repo(self) -> SysClientRepository:
        """构造仓储（绑定本用例租户库会话）。

        Returns:
            SysClientRepository: 仓储实例。
        """
        return SysClientRepository(self.session)

    def own(self, rows: object) -> Any:
        """取出属于本命名空间的客户端标识（保持返回序）。

        Args:
            rows: 仓储返回的行序列。

        Returns:
            list[str]: 本用例自己的 `client_id` 列表。
        """
        return [row.client_id for row in cast("Any", rows) if self.ns.owns(row.client_id)]


class TestGetByClientId(_Case):
    """按客户端标识取行。"""

    async def test_hit(self) -> None:
        """命中返回同一行（OIDC 授权 / 换码定位客户端）。"""
        created = await self.create_client(suffix="app")

        row = await self.repo().get_by_client_id(self.key("app"))

        assert row is not None
        assert row.id == created.id
        assert row.status == "enabled"

    async def test_miss(self) -> None:
        """未登记标识返回 None（OIDC 侧按 80101 / 80102 分档）。"""
        assert await self.repo().get_by_client_id(self.key("absent")) is None

    async def test_soft_deleted_invisible(self) -> None:
        """软删后不可见（停用与软删是两回事：停用行仍可取到）。"""
        created = await self.create_client(suffix="gone")
        assert await self.repo().soft_delete(created.id) is True

        assert await self.repo().get_by_client_id(self.key("gone")) is None


class TestFilteredPage(_Case):
    """管理面筛选分页。"""

    async def test_status_filter(self) -> None:
        """状态精确筛选（名称按命名空间收敛后计数可精确断言）。"""
        await self.create_client(suffix="on")
        await self.create_client(suffix="off", status="disabled")
        repo = self.repo()

        enabled = await repo.list_filtered(BasePageQuery(size=50), status="enabled", name=self.ns.prefix)
        total = await repo.count_filtered(status="enabled", name=self.ns.prefix)

        assert self.own(enabled) == [self.key("on")]
        assert total == 1

    async def test_name_like_and_pagination(self) -> None:
        """名称模糊筛选后按页切片。"""
        for suffix in ("a", "b", "c"):
            await self.create_client(suffix=suffix)
        repo = self.repo()

        page = await repo.list_filtered(BasePageQuery(size=2, page=2), name=self.ns.prefix)
        total = await repo.count_filtered(name=self.ns.prefix)

        assert len(page) == 1
        assert total == 3

    async def test_ordering_follows_sort_parameter(self) -> None:
        """`client_id` 在白名单内：升序与降序各自可断言。"""
        await self.create_client(suffix="a")
        await self.create_client(suffix="b")
        repo = self.repo()

        ascending = await repo.list_filtered(
            BasePageQuery(size=50, order_by="client_id", order=ConcurrentStableList(["asc"])), name=self.ns.prefix
        )
        descending = await repo.list_filtered(
            BasePageQuery(size=50, order_by="client_id", order=ConcurrentStableList(["desc"])), name=self.ns.prefix
        )

        assert self.own(ascending) == [self.key("a"), self.key("b")]
        assert self.own(descending) == [self.key("b"), self.key("a")]


class TestFilterWithoutName(_Case):
    """不传名称筛选（覆盖条件拼装的两个「空」分支）。"""

    async def test_status_only(self) -> None:
        """只按状态筛选时返回的行状态一致。"""
        await self.create_client(suffix="a")

        rows = await self.repo().list_filtered(BasePageQuery(size=200), status="enabled")

        assert {row.status for row in rows} <= {"enabled"}

    async def test_no_filter(self) -> None:
        """状态与名称都不传时按分页返回。"""
        await self.create_client(suffix="c")

        rows = await self.repo().list_filtered(BasePageQuery(size=20))

        assert len(rows) <= 20
