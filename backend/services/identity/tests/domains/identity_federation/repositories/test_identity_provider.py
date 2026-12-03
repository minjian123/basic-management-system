"""外部 IdP 配置仓储（`sys_identity_provider`）：入口清单 / 按标识取行 / 管理面筛选分页。

共享库叠加语义：本文件造的每一行都用命名空间命名，断言一律先按 `ns.owns()` 收敛到自己的行
（并行档同表还有其它用例的行，全局排序与总数都不能当判据）。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.schemas.pagination import BasePageQuery
from bms_identity.domains.identity_federation.repositories.identity_provider import IdentityProviderRepository
from tests_support.service_cases import IdentityDbCase

pytestmark = pytest.mark.kiwi_id(3474)


class _Case(IdentityDbCase):
    """本文件共用：取仓储 + 按命名空间收敛行。"""

    def repo(self) -> IdentityProviderRepository:
        """构造仓储（绑定本用例租户库会话）。

        Returns:
            IdentityProviderRepository: 仓储实例。
        """
        return IdentityProviderRepository(self.session)

    def own(self, rows: object) -> Any:
        """取出属于本命名空间的标识（保持返回序）。

        Args:
            rows: 仓储返回的行序列。

        Returns:
            list[str]: 本用例自己的 `idp_key` 列表。
        """
        return [row.idp_key for row in cast("Any", rows) if self.ns.owns(row.idp_key)]


class TestListEnabled(_Case):
    """登录入口清单。"""

    async def test_only_enabled_ordered_by_sort(self) -> None:
        """只取启用行，按 `sort` 升序（同值按主键）。"""
        await self.create_identity_provider(suffix="b", sort=20)
        await self.create_identity_provider(suffix="a", sort=10)
        await self.create_identity_provider(suffix="c", sort=0, status="disabled")

        rows = await self.repo().list_enabled()

        assert self.own(rows) == [self.key("a"), self.key("b")]

    async def test_same_sort_falls_back_to_primary_key(self) -> None:
        """同 `sort` 时按主键升序（插入序即主键序）。"""
        await self.create_identity_provider(suffix="x", sort=5)
        await self.create_identity_provider(suffix="y", sort=5)

        rows = await self.repo().list_enabled()

        assert self.own(rows) == [self.key("x"), self.key("y")]


class TestGetByKey(_Case):
    """按租户内标识取行。"""

    async def test_hit_returns_same_row(self) -> None:
        """命中返回同一行（主键一致）。"""
        created = await self.create_identity_provider(suffix="hit")

        row = await self.repo().get_by_key(self.key("hit"))

        assert row is not None
        assert row.id == created.id

    async def test_miss_returns_none(self) -> None:
        """未登记标识返回 None（回调侧据此判 20051）。"""
        assert await self.repo().get_by_key(self.key("absent")) is None

    async def test_soft_deleted_invisible(self) -> None:
        """软删后按标识取不到（标识可复用）。"""
        created = await self.create_identity_provider(suffix="del")
        assert await self.repo().soft_delete(created.id) is True

        assert await self.repo().get_by_key(self.key("del")) is None


class TestFilteredPage(_Case):
    """管理面筛选分页。"""

    async def test_status_and_type_filters(self) -> None:
        """状态 / 协议精确筛选，名称按命名空间收敛后计数可精确断言。"""
        await self.create_identity_provider(suffix="a", protocol="oidc")
        await self.create_identity_provider(suffix="b", protocol="oidc", status="disabled")
        await self.create_identity_provider(suffix="c", protocol="cas")

        query = BasePageQuery(size=50)
        repo = self.repo()
        enabled = await repo.list_filtered(query, status="enabled", name=self.ns.prefix)
        enabled_total = await repo.count_filtered(status="enabled", name=self.ns.prefix)
        cas_rows = await repo.list_filtered(query, type="cas", name=self.ns.prefix)

        assert self.own(enabled) == [self.key("a"), self.key("c")]
        assert enabled_total == 2
        assert self.own(cas_rows) == [self.key("c")]

    async def test_pagination_walks_own_rows(self) -> None:
        """分页按 `size` 切片，总数与行数同口径。"""
        for suffix in ("p", "q", "r"):
            await self.create_identity_provider(suffix=suffix)
        repo = self.repo()

        first = await repo.list_filtered(BasePageQuery(size=2, page=1), name=self.ns.prefix)
        second = await repo.list_filtered(BasePageQuery(size=2, page=2), name=self.ns.prefix)

        assert len(first) == 2
        assert len(second) == 1
        assert set(self.own(first)) | set(self.own(second)) == {
            self.key("p"),
            self.key("q"),
            self.key("r"),
        }

    async def test_sort_whitelist_applies(self) -> None:
        """白名单外字段被忽略（仍返回本命名空间的行）。"""
        await self.create_identity_provider(suffix="s")
        repo = self.repo()

        rows = await repo.list_filtered(BasePageQuery(size=50, order_by="not_a_column"), name=self.ns.prefix)

        assert self.own(rows) == [self.key("s")]

    async def test_name_like_filter(self) -> None:
        """名称模糊筛选命中本命名空间的两行。"""
        await self.create_identity_provider(suffix="m1")
        await self.create_identity_provider(suffix="m2")
        await self.create_identity_provider(suffix="other-name", name="外部名称-不匹配")

        rows = await self.repo().list_filtered(BasePageQuery(size=50), name=self.ns.prefix)

        assert self.own(rows) == [self.key("m1"), self.key("m2")]


class TestFilterWithoutName(_Case):
    """不传名称筛选（覆盖条件拼装的两个「空」分支）。

    页容量有限且共享库有他人行，故不做「自己的行必在本页」的断言，只断言筛选语义与分页边界。
    """

    async def test_status_only_filter(self) -> None:
        """只按状态筛选时返回的行状态一致。"""
        await self.create_identity_provider(suffix="s1")

        rows = await self.repo().list_filtered(BasePageQuery(size=200), status="enabled")

        assert {row.status for row in rows} <= {"enabled"}

    async def test_no_filter_at_all(self) -> None:
        """三个筛选全空（条件列表为空）时按分页返回。"""
        await self.create_identity_provider(suffix="n1")

        rows = await self.repo().list_filtered(BasePageQuery(size=20))

        assert len(rows) <= 20
