"""能力分配授权仓储（Kiwi 3340）：四类筛选分页、三维度启用清单与原子写定位条件。

口径：
- 唯一约束是非空列 `(capability_name, consumer_key)`（本表不软删），能力名通常由产品清单自持；本文件只验仓储，
  故一律用**命名空间派生的自造组合**（不碰声明基线与他人行），收尾硬删自造行；
- 仓储只 `flush` 不 `commit`（事务边界归服务层），故写入后由仓储自身读回验证。
"""

from __future__ import annotations

import asyncio

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.models.platform.capability_grant import GRANT_SOURCE_MANUAL, GRANT_STATUS_DISABLED
from bms_core.schemas.pagination import BasePageQuery
from bms_core.testing.transaction import write_session
from bms_platform.domains.platform_registry.repositories.capability_grant import CapabilityGrantRepository
from tests_support.cases import PlatformDbCase
from tests_support.platform_registry import (
    drop_capability_grant,
    drop_capability_grant_pair,
    plain_code,
    seed_capability_grant,
)
from tests_support.shared_access import shared_engine, shared_platform_url

pytestmark = pytest.mark.kiwi_id(3340)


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


class _GrantRepoCase(PlatformDbCase):
    """造数与收尾（自造组合逐例独占）。"""

    async def setup_layer(self) -> None:
        """前置：派生本用例独占的能力名与消费方键。"""
        await super().setup_layer()
        self.capability = plain_code(self.ns.prefix, "cap")
        self.consumer = plain_code(self.ns.prefix, "cons")
        self._ids: ConcurrentStableList[int] = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """后置：硬删自造授权行。"""
        for row_id in self._ids:
            await drop_capability_grant(self.session, row_id)
        await super().cleanup_layer()

    async def seed(
        self,
        *,
        capability: str | None = None,
        consumer: str | None = None,
        status: str = "enabled",
        source: str = "manual",
        note: str | None = None,
    ) -> int:
        """造一条授权并登记收尾清理。

        Args:
            capability: 能力名（缺省取本用例独占名）。
            consumer: 消费方键（缺省取本用例独占键）。
            status: 状态。
            source: 来源。
            note: 说明。

        Returns:
            int: 记录主键。
        """
        row_id = await seed_capability_grant(
            self.session,
            capability_name=self.capability if capability is None else capability,
            consumer_key=self.consumer if consumer is None else consumer,
            status=status,
            source=source,
            note=note,
        )
        self._ids.add(row_id)
        return row_id

    def repo(self) -> CapabilityGrantRepository:
        """当前会话的授权仓储。

        Returns:
            CapabilityGrantRepository: 仓储实例。
        """
        return CapabilityGrantRepository(self.session)


class TestPageGrants(_GrantRepoCase):
    """分页与四类筛选。"""

    async def test_filters_by_pair_and_counts(self) -> None:
        """按能力 + 消费方筛选收敛到自造行，总数与行一致。"""
        await self.seed()

        rows, total = await self.repo().page_grants(_page(), capability=self.capability, consumer=self.consumer)

        assert total >= 1
        assert [row.consumer_key for row in rows] == [self.consumer]
        assert all(row.capability_name == self.capability for row in rows)

    async def test_filters_by_status_and_source(self) -> None:
        """状态与来源筛选同源生效（每条命中行都满足两个条件）。"""
        await self.seed(status=GRANT_STATUS_DISABLED, source=GRANT_SOURCE_MANUAL, note="探针停用")

        rows, total = await self.repo().page_grants(
            _page(),
            capability=self.capability,
            status=GRANT_STATUS_DISABLED,
            source=GRANT_SOURCE_MANUAL,
        )

        assert total == 1
        assert len(rows) == 1

    async def test_page_size_limits_rows(self) -> None:
        """每页条数生效：`size=1` 只回一行，总数仍为筛选后总数。"""
        await self.seed(consumer=f"{self.consumer}a")
        await self.seed(consumer=f"{self.consumer}b")

        rows, total = await self.repo().page_grants(_page(size=1), capability=self.capability)

        assert len(rows) == 1
        assert total == 2

    async def test_no_filter_returns_page(self) -> None:
        """不带筛选时分页仍可用（共享库有他人行，只判结构）。"""
        await self.seed()

        rows, total = await self.repo().page_grants(_page(size=5))

        assert len(rows) <= 5
        assert total >= 1


class TestPairLookup(_GrantRepoCase):
    """按组合取行。"""

    async def test_get_by_pair_hit_and_miss(self) -> None:
        """命中返回行，未命中返回 None。"""
        await self.seed()

        hit = await self.repo().get_by_pair(self.capability, self.consumer)

        assert hit is not None
        assert hit.source == GRANT_SOURCE_MANUAL
        assert await self.repo().get_by_pair(self.capability, f"{self.consumer}x") is None

    async def test_pair_and_id_where_conditions(self) -> None:
        """原子写定位条件：组合两条、主键一条（未软删过滤由基座追加）。"""
        repo = self.repo()

        assert len(list(repo.pair_where(self.capability, self.consumer))) == 2
        assert len(list(repo.id_where(1))) == 1


class TestEnabledViews(_GrantRepoCase):
    """启动预热与出站 / 入站视图取数。"""

    async def test_list_all_includes_disabled(self) -> None:
        """全量清单包含停用行（声明同步的现状基线）。"""
        await self.seed(status=GRANT_STATUS_DISABLED)

        rows = await self.repo().list_all()

        assert any(row.consumer_key == self.consumer for row in rows)

    async def test_list_enabled_all_excludes_disabled(self) -> None:
        """全量启用清单不含停用行。"""
        await self.seed(status=GRANT_STATUS_DISABLED)

        rows = await self.repo().list_enabled_all()

        assert all(row.status != GRANT_STATUS_DISABLED for row in rows)
        assert not any(row.consumer_key == self.consumer for row in rows)

    async def test_list_enabled_by_consumer(self) -> None:
        """按消费方取启用行：自造行在列表内。"""
        await self.seed()

        rows = await self.repo().list_enabled_by_consumer(self.consumer)

        assert [row.capability_name for row in rows] == [self.capability]

    async def test_list_enabled_by_capabilities(self) -> None:
        """空清单直接回空；非空按能力名收敛。"""
        await self.seed()
        repo = self.repo()

        assert list(await repo.list_enabled_by_capabilities(ConcurrentStableList())) == []

        rows = await repo.list_enabled_by_capabilities(ConcurrentStableList((self.capability,)))

        assert [row.consumer_key for row in rows] == [self.consumer]


class TestFlush(_GrantRepoCase):
    """`flush` 与会话可见性。"""

    async def test_flush_makes_update_visible(self) -> None:
        """直接改 ORM 属性后 `flush`，仓储读回即新值（同事务内可见）。"""
        await self.seed()
        repo = self.repo()
        row = await repo.get_by_pair(self.capability, self.consumer)
        assert row is not None

        row.note = "探针新说明"
        await repo.flush()

        refreshed = await repo.get_by_pair(self.capability, self.consumer)
        assert refreshed is not None
        assert refreshed.note == "探针新说明"


class TestAtomicPairInsert(_GrantRepoCase):
    """同键原子插入：并发启动收敛为单行（非空复合唯一 + 保存点冲突兜底）。"""

    async def test_concurrent_insert_if_absent_keeps_single_row(self) -> None:
        """两个独立会话并发插同一组合：不抛错、最终库内仅 1 行（后到者按跳过或冲突兜底返回）。"""
        values = ConcurrentStableDict[str, object](
            {
                "capability_name": self.capability,
                "consumer_key": self.consumer,
                "source": GRANT_SOURCE_MANUAL,
                "status": "enabled",
            }
        )

        async def _insert_once() -> bool:
            """独立引擎 / 会话做一次同键原子插入并提交（退出即释放引擎）。"""
            engine = shared_engine(shared_platform_url())
            try:
                async with write_session(engine) as session:
                    repo = CapabilityGrantRepository(session)
                    return await repo.insert_if_absent(values, match=repo.pair_where(self.capability, self.consumer))
            finally:
                await engine.dispose()

        try:
            results = await asyncio.gather(_insert_once(), _insert_once())
            assert all(isinstance(item, bool) for item in results)
            query_engine = shared_engine(shared_platform_url())
            try:
                async with write_session(query_engine) as session:
                    rows = [
                        row
                        for row in await CapabilityGrantRepository(session).list_all()
                        if row.capability_name == self.capability and row.consumer_key == self.consumer
                    ]
                    assert len(rows) == 1
            finally:
                await query_engine.dispose()
        finally:
            await drop_capability_grant_pair(self.session, capability=self.capability, consumer=self.consumer)
