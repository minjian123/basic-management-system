"""发布清单仓储（Kiwi 3344）：版本定位、清单查询与追加写。

两表 `sys_release_manifest` / `sys_release_manifest_domain` 归平台库；仓储只 `flush` 不 `commit`
（主从必须同事务落盘）。用例一律用命名空间派生的**自造部署单元 + 自造作用范围**，收尾硬删主从行。

口径提示：`insert_if_absent` 在本机 psycopg 下对 `INSERT ... SELECT` 的 `rowcount` 恒 0（第 73 批实测），
故追加类断言一律按「读回的行」判，不看返回计数。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.models.platform.release_manifest import (
    RELEASE_STATUS_FAILED,
    RELEASE_STATUS_RELEASED,
    RELEASE_STATUS_ROLLED_BACK,
    SysReleaseManifestDomain,
)
from bms_core.schemas.pagination import BasePageQuery
from bms_platform.domains.platform_registry.repositories.release_manifest import (
    ReleaseManifestDomainRepository,
    ReleaseManifestRepository,
)
from tests_support.cases import PlatformDbCase
from tests_support.platform_registry import drop_release_manifest, plain_code, seed_release_manifest, utc_now

_DEFAULT_DOMAINS: ConcurrentStableFrozenList[tuple[str, str, str, str | None]] = ConcurrentStableFrozenList(
    (("notification", "0.1.0", "0.1.0", None),)
)
"""缺省明细（一次发布一个域）。"""

pytestmark = pytest.mark.kiwi_id(3344)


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


class _ManifestCase(PlatformDbCase):
    """自造部署单元、自造作用范围与收尾清理。"""

    async def setup_layer(self) -> None:
        """前置：派生部署单元与作用范围。"""
        await super().setup_layer()
        self.unit_key = plain_code(self.ns.prefix, "unit")
        self.tenant_scope = int(self.ns.prefix[2:], 16)
        self._ids: ConcurrentStableList[int] = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """后置：硬删自造主从行。"""
        for manifest_id in self._ids:
            await drop_release_manifest(self.session, manifest_id)
        await super().cleanup_layer()

    async def seed(
        self,
        *,
        version: int = 1,
        status: str = RELEASE_STATUS_RELEASED,
        domains: ConcurrentStableFrozenList[tuple[str, str, str, str | None]] | None = None,
    ) -> int:
        """造一次发布并登记收尾清理。

        Args:
            version: 批次号。
            status: 状态。
            domains: 明细序列。

        Returns:
            int: 主表主键。
        """
        manifest_id = await seed_release_manifest(
            self.session,
            unit_key=self.unit_key,
            tenant_scope=self.tenant_scope,
            version=version,
            status=status,
            domains=domains if domains is not None else _DEFAULT_DOMAINS,
        )
        self._ids.add(manifest_id)
        return manifest_id

    def repo(self) -> ReleaseManifestRepository:
        """当前会话的主表仓储。

        Returns:
            ReleaseManifestRepository: 仓储实例。
        """
        return ReleaseManifestRepository(self.session)


class TestVersionLookups(_ManifestCase):
    """批次号与最近发布定位。"""

    async def test_max_version_returns_latest(self) -> None:
        """同单元同范围取最大批次号；未登记单元为 0。"""
        await self.seed(version=2)
        await self.seed(version=5)
        repo = self.repo()

        assert await repo.max_version(self.unit_key, self.tenant_scope) == 5
        assert await repo.max_version(f"{self.unit_key}miss", self.tenant_scope) == 0

    async def test_latest_respects_status_and_before_version(self) -> None:
        """最近成功发布：只看 `released`，可按批次上限排除当前发布。"""
        await self.seed(version=1)
        await self.seed(version=2, status=RELEASE_STATUS_ROLLED_BACK)
        await self.seed(version=3)
        repo = self.repo()

        latest = await repo.latest(self.unit_key, self.tenant_scope)
        previous = await repo.latest(self.unit_key, self.tenant_scope, before_version=3)

        assert latest is not None
        assert latest.manifest_version == 3
        assert previous is not None
        assert previous.manifest_version == 1

    async def test_latest_can_include_other_statuses(self) -> None:
        """显式给状态集合时按集合取（回滚行可参与）。"""
        await self.seed(version=1)
        await self.seed(version=2, status=RELEASE_STATUS_ROLLED_BACK)
        repo = self.repo()

        row = await repo.latest(
            self.unit_key,
            self.tenant_scope,
            statuses=(RELEASE_STATUS_RELEASED, RELEASE_STATUS_ROLLED_BACK),
        )

        assert row is not None
        assert row.manifest_version == 2

    async def test_find_version_hit_and_miss(self) -> None:
        """按批次号精确取行，未命中返回 None。"""
        await self.seed(version=4)
        repo = self.repo()

        row = await repo.find_version(self.unit_key, self.tenant_scope, 4)

        assert row is not None
        assert row.manifest_version == 4
        assert await repo.find_version(self.unit_key, self.tenant_scope, 99) is None

    async def test_list_recent_ordered_desc_and_limited(self) -> None:
        """最近若干次按批次号降序，`limit` 生效。"""
        await self.seed(version=1)
        await self.seed(version=2)
        await self.seed(version=3)

        rows = await self.repo().list_recent(self.unit_key, self.tenant_scope, limit=2)

        assert [row.manifest_version for row in rows] == [3, 2]


class TestPageRows(_ManifestCase):
    """分页三筛选。"""

    async def test_page_filters_by_unit_and_scope(self) -> None:
        """按单元 + 作用范围收敛；失败行也可按状态筛出。"""
        await self.seed(version=1)
        await self.seed(version=2, status=RELEASE_STATUS_FAILED)
        repo = self.repo()

        rows, total = await repo.page_rows(_page(), unit_key=self.unit_key, tenant_scope=self.tenant_scope)
        failed, failed_total = await repo.page_rows(_page(), unit_key=self.unit_key, status=RELEASE_STATUS_FAILED)

        assert total == 2
        assert len(rows) == 2
        assert failed_total == 1
        assert [row.manifest_version for row in failed] == [2]

    async def test_page_size_and_unknown_sort(self) -> None:
        """分页条数生效；白名单外排序字段被忽略（仍按主键兜底）。"""
        await self.seed(version=1)
        await self.seed(version=2)

        rows, total = await self.repo().page_rows(_page(size=1, order_by="not_a_column"), unit_key=self.unit_key)

        assert len(rows) == 1
        assert total == 2

    async def test_page_by_tenant_scope_only(self) -> None:
        """只给作用范围（不传单元）也可用：筛选条件逐项可选。"""
        await self.seed(version=1)

        rows, total = await self.repo().page_rows(_page(), tenant_scope=self.tenant_scope)

        assert total >= 1
        assert all(row.tenant_scope == self.tenant_scope for row in rows)


class TestAppendWrites(_ManifestCase):
    """主表追加与明细批量追加（同事务）。"""

    async def test_create_manifest_and_append_entries(self) -> None:
        """追加主表 + 明细后可按主键读回明细（按域升序）。"""
        repo = self.repo()
        domains = ReleaseManifestDomainRepository(self.session)

        manifest = await repo.create_manifest(
            unit_key=self.unit_key,
            tenant_scope=self.tenant_scope,
            manifest_version=7,
            topology_version=1,
            status=RELEASE_STATUS_RELEASED,
            released_at=utc_now(),
            released_by=None,
            rolled_back_from=None,
            note="探针发布",
        )
        self._ids.add(int(manifest.id))
        written = await domains.append_entries(
            int(manifest.id),
            ConcurrentStableList(
                (
                    _domain_row(int(manifest.id), "user"),
                    _domain_row(int(manifest.id), "notification"),
                )
            ),
        )
        rows = await domains.list_by_manifest(int(manifest.id))

        assert written == 2
        assert [row.domain_key for row in rows] == ["notification", "user"]
        assert all(row.mid == int(manifest.id) for row in rows)

    async def test_append_entries_empty_is_noop(self) -> None:
        """空明细不写库、返回 0。"""
        domains = ReleaseManifestDomainRepository(self.session)

        assert await domains.append_entries(1, ConcurrentStableList()) == 0


def _domain_row(manifest_id: int, domain_key: str) -> SysReleaseManifestDomain:
    """构造一条明细行（主表已存在时用）。

    Args:
        manifest_id: 清单主键。
        domain_key: 业务域标识。

    Returns:
        SysReleaseManifestDomain: 明细 ORM 行。
    """
    return SysReleaseManifestDomain(
        mid=manifest_id,
        domain_key=domain_key,
        schema_revision=None,
        service_version="0.1.0",
        contract_version="0.1.0",
        status=RELEASE_STATUS_RELEASED,
        note="探针明细",
    )
