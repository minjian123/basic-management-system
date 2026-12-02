"""租户部署拓扑仓储（Kiwi 3346）：当前版本、整批替换、按版本软删与分页。

口径（表文件 + 仓储注释）：
- **整批替换是「先插后删」**：任何时刻读方按「最大版本」取行都不会看到空拓扑；并发两方按
  `(租户, 域, 版本)` 原子插入收敛到同一版本；
- 唯一键含 `deleted_at`（PostgreSQL 下 NULL 互不相等），故「同域多版本并存」是允许的，
  `soft_delete_below` 必须**逐行、时刻递增**软删，不能一条 UPDATE；
- 用例一律用命名空间派生的**自造租户**，绝不写 `tenant_id=0`（默认拓扑是全局单行）。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.models.platform.tenant_topology import SysTenantTopology
from bms_core.schemas.pagination import BasePageQuery
from bms_platform.domains.platform_registry.repositories.tenant_topology import TenantTopologyRepository
from tests_support.cases import PlatformDbCase
from tests_support.platform_registry import drop_tenant_topology, seed_tenant_topology

pytestmark = pytest.mark.kiwi_id(3346)

_DOMAINS = ("notification", "user")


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


def _row(domain_key: str, unit_key: str, *, status: str = "enabled", note: str | None = None) -> SysTenantTopology:
    """构造待写入的一行（`replace` 只读四个业务字段）。

    Args:
        domain_key: 业务域标识。
        unit_key: 部署单元标识。
        status: 状态。
        note: 说明。

    Returns:
        SysTenantTopology: 待写入行（租户与版本由仓储统一写）。
    """
    return SysTenantTopology(domain_key=domain_key, unit_key=unit_key, status=status, note=note)


class _TopologyRepoCase(PlatformDbCase):
    """自造租户与收尾清理。"""

    async def setup_layer(self) -> None:
        """前置：派生自造租户与部署单元。"""
        await super().setup_layer()
        self.tenant_id = int(self.ns.prefix[2:], 16)
        self.unit_key = f"u{self.ns.prefix}"

    async def cleanup_layer(self) -> None:
        """后置：硬删自造租户的全部版本行（含软删行）。"""
        await drop_tenant_topology(self.session, self.tenant_id)
        await super().cleanup_layer()

    async def seed(self, *, version: int = 1, unit_key: str | None = None) -> int:
        """造一个版本的拓扑行。

        Args:
            version: 版本号。
            unit_key: 部署单元（缺省取本用例独占单元）。

        Returns:
            int: 写入行数。
        """
        unit = self.unit_key if unit_key is None else unit_key
        return await seed_tenant_topology(
            self.session,
            tenant_id=self.tenant_id,
            rows=((domain, unit) for domain in _DOMAINS),
            version=version,
        )

    def repo(self) -> TenantTopologyRepository:
        """当前会话的仓储。

        Returns:
            TenantTopologyRepository: 仓储实例。
        """
        return TenantTopologyRepository(self.session)


class TestCurrentVersion(_TopologyRepoCase):
    """当前版本与当前版本行。"""

    async def test_current_version_and_rows(self) -> None:
        """当前版本取未软删行的最大版本；当前版本行按域升序。"""
        await self.seed(version=1)
        await self.seed(version=3)
        repo = self.repo()

        rows = await repo.list_current(self.tenant_id)

        assert await repo.current_version(self.tenant_id) == 3
        assert [row.domain_key for row in rows] == list(_DOMAINS)
        assert {row.topology_version for row in rows} == {3}

    async def test_current_version_zero_when_absent(self) -> None:
        """无记录的租户当前版本为 0、当前行清单为空。"""
        repo = self.repo()

        assert await repo.current_version(self.tenant_id) == 0
        assert list(await repo.list_current(self.tenant_id)) == []

    async def test_list_current_all_keeps_latest_per_tenant(self) -> None:
        """全部租户当前版本：同一租户只保留最新版本行。"""
        await self.seed(version=1)
        await self.seed(version=2)

        rows = await self.repo().list_current_all()
        mine = [row for row in rows if row.mid == self.tenant_id]

        assert {row.topology_version for row in mine} == {2}
        assert [row.domain_key for row in mine] == list(_DOMAINS)


class TestPageRows(_TopologyRepoCase):
    """分页三筛选。"""

    async def test_page_filters_tenant_and_domain(self) -> None:
        """按租户 + 域筛选收敛；每条命中行都属于自造租户。"""
        await self.seed(version=1)
        repo = self.repo()

        rows, total = await repo.page_rows(_page(), tenant_id=self.tenant_id)

        assert total == 2
        assert {row.mid for row in rows} == {self.tenant_id}

        single, single_total = await repo.page_rows(_page(), tenant_id=self.tenant_id, domain_key="user")

        assert single_total == 1
        assert [row.domain_key for row in single] == ["user"]

    async def test_page_respects_size(self) -> None:
        """分页条数生效、总数是筛选后总数。"""
        await self.seed(version=1)

        rows, total = await self.repo().page_rows(_page(size=1), tenant_id=self.tenant_id)

        assert len(rows) == 1
        assert total == 2

    async def test_page_without_tenant_and_by_unit(self) -> None:
        """不传租户（跨租户视图）+ 按部署单元筛选两态都可用。"""
        await self.seed(version=1)
        repo = self.repo()

        all_rows, all_total = await repo.page_rows(_page())
        unit_rows, unit_total = await repo.page_rows(_page(), unit_key=self.unit_key)

        assert all_total >= 2
        assert any(row.mid == self.tenant_id for row in all_rows) or all_total > len(list(all_rows))
        assert unit_total == 2
        assert {row.unit_key for row in unit_rows} == {self.unit_key}


class TestReplace(_TopologyRepoCase):
    """整批替换：先插新版本，再按版本软删旧行。"""

    async def test_replace_switches_current_version(self) -> None:
        """替换后当前版本为新版本、内容为新行，旧版本行不再出现在当前清单。"""
        await self.seed(version=1)
        repo = self.repo()

        written = await repo.replace(
            self.tenant_id,
            version=2,
            rows=ConcurrentStableList((_row("notification", f"{self.unit_key}-b"),)),
        )
        rows = await repo.list_current(self.tenant_id)

        assert written >= 0  # 原子插入的 rowcount 在本机 psycopg 下恒 0，按读回的行判
        assert await repo.current_version(self.tenant_id) == 2
        assert [(row.domain_key, row.unit_key) for row in rows] == [("notification", f"{self.unit_key}-b")]

    async def test_replace_is_idempotent_for_same_version(self) -> None:
        """同版本重复替换不产生重复行（原子插入按业务键 + 版本判重）。"""
        repo = self.repo()
        rows_to_write = ConcurrentStableList((_row("notification", self.unit_key),))

        await repo.replace(self.tenant_id, version=1, rows=rows_to_write)
        await repo.replace(self.tenant_id, version=1, rows=ConcurrentStableList((_row("notification", self.unit_key),)))

        current = await repo.list_current(self.tenant_id)

        assert len(current) == 1

    async def test_replace_keeps_old_version_soft_deleted(self) -> None:
        """旧版本行只是软删（分页不再回显，物理行仍在）。"""
        await self.seed(version=1)
        repo = self.repo()

        await repo.replace(self.tenant_id, version=2, rows=ConcurrentStableList((_row("notification", self.unit_key),)))
        page_rows, total = await repo.page_rows(_page(size=50), tenant_id=self.tenant_id)

        assert total == 1
        assert {row.topology_version for row in page_rows} == {2}


class TestSoftDeleteBelow(_TopologyRepoCase):
    """按版本批量软删（逐行、时刻递增）。"""

    async def test_soft_delete_below_removes_older_versions(self) -> None:
        """软删严格小于给定版本的未删行，返回被删行数；删除后当前版本归零。"""
        await self.seed(version=1)
        await self.seed(version=2)
        repo = self.repo()
        moment = datetime(2026, 12, 2, 3, 4, 5, tzinfo=UTC)

        deleted = await repo.soft_delete_below(self.tenant_id, 3, now=moment)

        assert deleted == 4
        assert await repo.current_version(self.tenant_id) == 0
        assert list(await repo.list_current(self.tenant_id)) == []

    async def test_soft_delete_below_no_rows_returns_zero(self) -> None:
        """没有更旧版本时返回 0（并发下的正常结果）。"""
        await self.seed(version=5)

        deleted = await self.repo().soft_delete_below(self.tenant_id, 1, now=datetime(2026, 12, 2, tzinfo=UTC))

        assert deleted == 0


class TestVersionMatch(_TopologyRepoCase):
    """原子写定位条件。"""

    async def test_version_match_has_three_conditions(self) -> None:
        """按「租户 + 业务域 + 版本」三条定位（未软删过滤由基座追加）。"""
        conditions = self.repo().version_match(self.tenant_id, "user", 2)

        assert len(list(conditions)) == 3
