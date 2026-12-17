"""租户注册仓储（Kiwi 3398）：`sys_tenant` 与库名对照表的读写、分页与清理扫描。

仓储是「租户注册生命周期」的唯一写入口：软删过滤漏一处会让已注销租户继续被解析到；分页条件写错
会让管理面看到平台租户；清理扫描的条件（`status=deleted` + `purge_at` 非空且到期）决定删库时机，
错一个就会误删未到期租户。全部断言只针对本用例命名空间的行。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from bms_core.config.models import SysConfig
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.models.tenant.tenant import (
    TENANT_KIND_PLATFORM,
    TENANT_STATUS_ACTIVE,
    TENANT_STATUS_DELETED,
    TENANT_STATUS_PROVISIONING,
    TENANT_STATUS_SUSPENDED,
)
from bms_tenant.domains.tenant.repositories.tenant_registry import TenantRegistryRepository
from tests_support.service_cases import TenantDbCase
from tests_support.tenant import seed_tenant, tenant_ids

pytestmark = pytest.mark.kiwi_id(3398)

_NOW = datetime.now(UTC).replace(tzinfo=None)


class _RepositoryCase(TenantDbCase):
    """仓储用例共用：仓储实例与命名空间业务键。"""

    repo: TenantRegistryRepository

    async def setup_layer(self) -> None:
        """构造会话绑定的仓储（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.repo = TenantRegistryRepository(self.session)

    def code(self, suffix: str) -> str:
        """命名空间内的租户编码。

        Args:
            suffix: 业务后缀。

        Returns:
            str: `{前缀}-{后缀}`。
        """
        return self.ns.code(suffix)

    async def seed(self, suffix: str, **kwargs: object) -> int:
        """按命名空间造一条租户行并提交。

        Args:
            suffix: 业务后缀。
            **kwargs: 透传 `seed_tenant` 的其他字段。

        Returns:
            int: 租户主键。
        """
        row = await seed_tenant(self.session, code=self.code(suffix), **kwargs)  # type: ignore[arg-type]
        await self.session.commit()
        return int(row.id)


class TestCreateAndRead(_RepositoryCase):
    """登记与三条读路径（编码 / 域名 / 主键）。"""

    async def test_create_writes_basis_row_with_code(self) -> None:
        """登记时同事务写库名对照行，库名基缺省等于当次编码。"""
        code = self.code("new")
        row = await self.repo.create(code=code, name="新租户", domain=None, status=TENANT_STATUS_PROVISIONING)
        await self.session.commit()

        assert row.status == TENANT_STATUS_PROVISIONING
        assert await self.repo.db_basis(int(row.id)) == code

    async def test_create_honours_explicit_db_basis(self) -> None:
        """显式库名基优先（编码可改、库名不随编码变更）。"""
        row = await self.repo.create(code=self.code("keep"), name="冻结库名", domain=None, db_basis=self.code("frozen"))
        await self.session.commit()

        assert await self.repo.db_basis(int(row.id)) == self.code("frozen")

    async def test_reads_by_code_domain_and_id(self) -> None:
        """三条读路径都命中同一行；未命中一律 None。"""
        domain = f"{self.slug('dom')}.example.com"
        tenant_id = await self.seed("find", domain=domain)

        by_code = await self.repo.by_code(self.code("find"))
        by_id = await self.repo.by_id(tenant_id)
        by_domain = await self.repo.by_domain(domain)

        assert by_code is not None and int(by_code.id) == tenant_id
        assert by_id is not None and by_id.code == self.code("find")
        assert by_domain is not None and int(by_domain.id) == tenant_id
        assert await self.repo.by_code(self.code("absent")) is None
        assert await self.repo.by_domain(f"{self.slug('absent')}.example.com") is None

    async def test_soft_deleted_row_is_invisible(self) -> None:
        """软删行在三条读路径上都不可见（注销后不得再被解析到）。"""
        tenant_id = await self.seed("gone")
        row = await self.repo.by_id(tenant_id)
        assert row is not None
        row.soft_delete()
        await self.session.commit()

        assert await self.repo.by_code(self.code("gone")) is None
        assert await self.repo.by_id(tenant_id) is None

    async def test_db_basis_missing_returns_none(self) -> None:
        """没有对照行时返回 None（调用方回落当前编码）。"""
        row = await seed_tenant(self.session, code=self.code("nobasis"))
        await self.session.commit()

        assert await self.repo.db_basis(int(row.id)) is None


class TestActiveQueries(_RepositoryCase):
    """启用清单（唯一启用判定用 `active_rows`，目录契约用 `active_all`）。"""

    async def test_active_rows_excludes_platform_suspended_and_deleted(self) -> None:
        """`active_rows` 只认业务 + 启用 + 未软删；平台租户不参与唯一启用判定。"""
        mine = await self.seed("ok")
        await self.seed("sus", status=TENANT_STATUS_SUSPENDED)
        platform = await self.seed("pf", kind=TENANT_KIND_PLATFORM)
        deleted = await self.seed("del", status=TENANT_STATUS_DELETED)

        # 共享库累积了大量历史启用租户（并行/他批留下的），按主键升序时自己的行排在最末；
        # 上限给足才不会被历史行挤出去（断言只看「自己的行在不在」，不做全量计数）。
        rows = await self.repo.active_rows(limit=100000)
        own = ConcurrentStableList(int(row.id) for row in rows if self.ns.owns(row.code))

        assert mine in own
        assert platform not in own
        assert deleted not in own
        assert len(own) == 1

    async def test_active_rows_respects_limit(self) -> None:
        """上限生效：`limit=1` 只回一行（唯一启用判定只要判「是否多于 1」）。"""
        await self.seed("a1")
        await self.seed("a2")

        rows = await self.repo.active_rows(limit=1)

        assert len(rows) == 1

    async def test_active_all_includes_platform(self) -> None:
        """`active_all` 含平台租户（租户目录契约要看到平台租户）。"""
        platform = await self.seed("pfa", kind=TENANT_KIND_PLATFORM)
        business = await self.seed("biz")

        rows = await self.repo.active_all()
        own = ConcurrentStableList(int(row.id) for row in rows if self.ns.owns(row.code))

        assert platform in own
        assert business in own


class TestPageBusiness(_RepositoryCase):
    """管理面分页：平台租户排除、三类过滤与分页。"""

    async def test_page_excludes_platform_tenant(self) -> None:
        """业务列表不出现平台租户（否则平台超管会被当业务租户管理）。"""
        marker = self.ns.code("pgmark")
        platform = await self.seed("pfpage", kind=TENANT_KIND_PLATFORM, name=marker)
        business = await self.seed("bizpage", name=marker)

        rows, total = await self.repo.page_business(page=1, size=50, name=marker)
        ids = ConcurrentStableList(int(row.id) for row in rows)

        assert business in ids
        assert platform not in ids
        assert total == 1

    async def test_page_filters_by_status(self) -> None:
        """状态精确过滤：停用行只在不带状态条件时出现。"""
        await self.seed("stok", name=self.ns.code("stmarker"))
        suspended = await self.seed("stsus", status=TENANT_STATUS_SUSPENDED, name=self.ns.code("stmarker"))

        rows, total = await self.repo.page_business(
            page=1, size=50, name=self.ns.code("stmarker"), status=TENANT_STATUS_SUSPENDED
        )

        assert total == 1
        assert [int(row.id) for row in rows] == [suspended]

    async def test_page_paginates(self) -> None:
        """分页切片：总数不变、当页条数按 size 收敛。"""
        for suffix in ("pg1", "pg2", "pg3"):
            await self.seed(suffix, name=self.ns.code("pgmarker"))

        first, total = await self.repo.page_business(page=1, size=2, name=self.ns.code("pgmarker"))
        second, _ = await self.repo.page_business(page=2, size=2, name=self.ns.code("pgmarker"))

        assert total == 3
        assert len(first) == 2
        assert len(second) == 1

    async def test_page_filters_by_code(self) -> None:
        """编码模糊过滤可把结果收敛到本用例的行。"""
        target = await self.seed("codeone")

        rows, total = await self.repo.page_business(page=1, size=50, code=self.code("codeone"))

        assert total == 1
        assert tenant_ids(ConcurrentStableList(rows)) == [target]


class TestDomainAndPlatform(_RepositoryCase):
    """域名占用判定与平台租户行。"""

    async def test_domain_taken_and_exclude_self(self) -> None:
        """域名被他人占用为 True；排除自己后为 False；软删后不再占用。"""
        domain = f"{self.slug('take')}.example.com"
        tenant_id = await self.seed("taker", domain=domain)

        assert await self.repo.domain_taken(domain) is True
        assert await self.repo.domain_taken(domain, exclude_id=tenant_id) is False

        row = await self.repo.by_id(tenant_id)
        assert row is not None
        row.soft_delete()
        await self.session.commit()

        assert await self.repo.domain_taken(domain) is False

    async def test_platform_row_returns_platform_kind(self) -> None:
        """`platform_row` 取到的行必为平台租户（启动引导已建，或本用例自造）。"""
        await self.seed("pfrow", kind=TENANT_KIND_PLATFORM)

        row = await self.repo.platform_row()

        assert row is not None
        assert row.kind == TENANT_KIND_PLATFORM


class TestMutations(_RepositoryCase):
    """字段更新、状态机与物理删除。"""

    async def test_update_fields_only_touches_provided(self) -> None:
        """只改传入的字段：编码不可改、未传的字段保持原值。"""
        domain = f"{self.slug('upd')}.example.com"
        tenant_id = await self.seed("upd", name="旧名", domain=domain, expire_at=_NOW + timedelta(days=30))
        row = await self.repo.by_id(tenant_id)
        assert row is not None

        await self.repo.update_fields(row, name="新名")
        await self.session.commit()

        assert row.name == "新名"
        assert row.domain == domain
        assert row.code == self.code("upd")

    async def test_update_fields_sets_all_provided(self) -> None:
        """同时给名称 / 域名 / 到期时间时三者都落库。"""
        tenant_id = await self.seed("allupd")
        row = await self.repo.by_id(tenant_id)
        assert row is not None
        domain = f"{self.ns.code('newdom')}.example.com"
        expire_at = _NOW + timedelta(days=90)

        await self.repo.update_fields(row, name="全改", domain=domain, expire_at=expire_at)
        await self.session.commit()
        assert (row.name, row.domain, row.expire_at) == ("全改", domain, expire_at)

        # 不给名称时只改后两项（name 缺省不覆盖）
        await self.repo.update_fields(row, domain=None, expire_at=expire_at + timedelta(days=1))
        await self.session.commit()
        assert (row.name, row.domain) == ("全改", domain)

    async def test_set_deleted_and_restore(self) -> None:
        """注销只置状态与时点（不软删）；恢复清空全部注销痕迹。"""
        tenant_id = await self.seed("life", status=TENANT_STATUS_ACTIVE)
        row = await self.repo.by_id(tenant_id)
        assert row is not None

        await self.repo.set_deleted(row, requested_at=_NOW, purge_at=_NOW + timedelta(days=7))
        await self.session.commit()
        assert row.status == TENANT_STATUS_DELETED
        assert row.deleted_at is None
        assert row.deletion_requested_at == _NOW

        await self.repo.restore(row)
        await self.session.commit()
        assert row.status == TENANT_STATUS_ACTIVE
        assert row.deletion_requested_at is None
        assert row.purge_at is None

    async def test_update_status_suspended_and_back(self) -> None:
        """停用 / 启用只改状态列。"""
        tenant_id = await self.seed("tog", status=TENANT_STATUS_ACTIVE)
        row = await self.repo.by_id(tenant_id)
        assert row is not None

        await self.repo.update_status(row, TENANT_STATUS_SUSPENDED)
        assert row.status == TENANT_STATUS_SUSPENDED

        await self.repo.update_status(row, TENANT_STATUS_ACTIVE)
        assert row.status == TENANT_STATUS_ACTIVE

    async def test_purge_row_removes_registry_and_basis(self) -> None:
        """物理删除同时清掉库名对照行（不留孤儿对照）。"""
        tenant_id = await self.seed("purge", db_basis=self.code("purgeme"))

        await self.repo.purge_row(tenant_id)
        await self.session.commit()

        assert await self.repo.by_id(tenant_id) is None
        assert await self.repo.db_basis(tenant_id) is None

    async def test_delete_provisioning_same_as_purge_row(self) -> None:
        """开通失败清理与注销终态清理同一删法。"""
        tenant_id = await self.seed("fail", status=TENANT_STATUS_PROVISIONING)

        await self.repo.delete_provisioning(tenant_id)
        await self.session.commit()

        assert await self.repo.by_id(tenant_id) is None


class TestPurgeScans(_RepositoryCase):
    """清理扫描：待回填与已到期两类，条件收在本用例编码内。"""

    async def test_purge_pending_only_scans_own_codes(self) -> None:
        """待回填只取 `status=deleted` 且 `purge_at` 为空的行，并按注销时刻升序。"""
        late = await self.seed("pend2", status=TENANT_STATUS_DELETED, deletion_requested_at=_NOW)
        early = await self.seed("pend1", status=TENANT_STATUS_DELETED, deletion_requested_at=_NOW - timedelta(days=1))
        await self.seed("pend3", status=TENANT_STATUS_ACTIVE)

        rows = await self.repo.purge_pending(
            limit=50, only_codes=ConcurrentStableList([self.code("pend1"), self.code("pend2"), self.code("pend3")])
        )

        assert [int(row.id) for row in rows] == [early, late]

    async def test_purge_due_requires_expired_and_deleted(self) -> None:
        """到期清理只认 `deleted` + `purge_at` 非空且已过；未到期与启用态都不进目标。"""
        due = await self.seed("due1", status=TENANT_STATUS_DELETED, purge_at=_NOW - timedelta(minutes=1))
        await self.seed("due2", status=TENANT_STATUS_DELETED, purge_at=_NOW + timedelta(days=1))
        await self.seed("due3", status=TENANT_STATUS_ACTIVE, purge_at=_NOW - timedelta(days=1))

        rows = await self.repo.purge_due(
            now=_NOW,
            limit=50,
            only_codes=ConcurrentStableList([self.code("due1"), self.code("due2"), self.code("due3")]),
        )

        assert [int(row.id) for row in rows] == [due]

    async def test_purge_due_skips_soft_deleted_rows(self) -> None:
        """已软删的注销行不再参与清理（说明已不在注册视图内）。"""
        tenant_id = await self.seed("duegone", status=TENANT_STATUS_DELETED, purge_at=_NOW - timedelta(days=1))
        row = await self.repo.by_id(tenant_id)
        assert row is not None
        row.soft_delete()
        await self.session.commit()

        rows = await self.repo.purge_due(now=_NOW, limit=50, only_codes=ConcurrentStableList([self.code("duegone")]))

        assert list(rows) == []

    async def test_scans_without_code_filter_include_own_rows(self) -> None:
        """不给编码收敛时也扫到本用例的行（作业按全量扫描口径跑，断言只看「自己在结果里」）。"""
        pending = await self.seed("pendall", status=TENANT_STATUS_DELETED, deletion_requested_at=_NOW)
        due = await self.seed("dueall", status=TENANT_STATUS_DELETED, purge_at=_NOW - timedelta(minutes=1))

        pending_rows = await self.repo.purge_pending(limit=100000)
        due_rows = await self.repo.purge_due(now=_NOW, limit=100000)

        assert pending in {int(row.id) for row in pending_rows}
        assert due in {int(row.id) for row in due_rows}

    async def test_backfill_purge_at(self) -> None:
        """回填保留期截止（归档就绪后从当下起算）。"""
        tenant_id = await self.seed("back", status=TENANT_STATUS_DELETED, deletion_requested_at=_NOW)
        row = await self.repo.by_id(tenant_id)
        assert row is not None
        purge_at = _NOW + timedelta(days=30)

        await self.repo.backfill_purge_at(row, purge_at=purge_at)
        await self.session.commit()

        assert row.purge_at == purge_at


class TestConfigValue(_RepositoryCase):
    """系统参数直读（清理作业在 worker 内无请求态，只能按会话读）。

    `sys_config` 属 platform 服务租户库表集（按修正后的生产拓扑落在每租户共用库），
    故本层改开租户库会话（`TenantDbCase` 的平台库会话没有该表）。
    """

    db_kind = "tenant"

    async def test_reads_config_value_or_none(self) -> None:
        """命中返回原值、缺失返回 None（调用方回落代码缺省）。"""
        key = self.ns.code("retention")
        self.session.add(SysConfig(config_key=key, value="7"))
        await self.session.commit()

        assert await self.repo.config_value(key) == "7"
        assert await self.repo.config_value(self.ns.code("absent")) is None
