"""归档策略仓储（Kiwi 3248）：按主键 / 表名取、启用清单、分页、执行中判定与新增。

`sys_archive_policy` 在**平台库**，唯一约束是 `(table_name, deleted_at)`。仓储层不做登记校验，
故本文件一律用**命名空间派生**的表名造数（不占用真实登记表，也不与他人撞唯一键）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.models.platform.archive import SysArchivePolicy
from bms_platform.domains.archive.repositories.policy import ArchivePolicyRepository
from tests_support.archive import seed_log, seed_policy
from tests_support.cases import PlatformDbCase

pytestmark = pytest.mark.kiwi_id(3248)


class _PolicyRepoCase(PlatformDbCase):
    """仓储用例公共构造。"""

    def repo(self) -> ArchivePolicyRepository:
        """真库仓储。"""
        return ArchivePolicyRepository(self.session)


class TestPolicyLookup(_PolicyRepoCase):
    """按主键与表名取。"""

    async def test_get_hit_and_miss(self) -> None:
        """命中按主键返回；未命中返回 None。"""
        policy = await seed_policy(self.session, table_name=self.slug("repo-get"))

        hit = await self.repo().get(int(policy.id))
        miss = await self.repo().get(9_000_000_000_000_000_001)

        assert hit is not None
        assert hit.table_name == self.slug("repo-get")
        assert miss is None

    async def test_get_hides_soft_deleted(self) -> None:
        """软删行按主键取不到。"""
        policy = await seed_policy(self.session, table_name=self.slug("repo-soft"))
        policy.soft_delete()
        await self.session.commit()

        assert await self.repo().get(int(policy.id)) is None

    async def test_by_table_hit_and_miss(self) -> None:
        """按表名取活动行；软删后取不到。"""
        table_name = self.slug("repo-by-table")
        policy = await seed_policy(self.session, table_name=table_name)

        hit = await self.repo().by_table(table_name)
        policy.soft_delete()
        await self.session.commit()
        miss = await self.repo().by_table(table_name)

        assert hit is not None
        assert int(hit.id) == int(policy.id)
        assert miss is None


class TestPolicyListing(_PolicyRepoCase):
    """启用清单与分页。"""

    async def test_enabled_only_returns_enabled_rows(self) -> None:
        """启用清单按主键升序，且不含停用行。"""
        enabled = await seed_policy(self.session, table_name=self.slug("repo-en"))
        disabled = await seed_policy(self.session, table_name=self.slug("repo-dis"), status="disabled")

        rows = await self.repo().enabled()
        ids = [int(row.id) for row in rows]

        assert int(enabled.id) in ids
        assert int(disabled.id) not in ids
        assert ids == sorted(ids)

    async def test_page_filters_and_total(self) -> None:
        """按表名 + 状态筛选：总数与当前页一致。"""
        table_name = self.slug("repo-page")
        await seed_policy(self.session, table_name=table_name)
        await seed_policy(self.session, table_name=table_name, status="disabled")

        rows, total = await self.repo().page(page=1, size=10, table_name=table_name, status="disabled")

        assert total == 1
        assert [row.table_name for row in rows] == [table_name]
        assert rows[0].status == "disabled"

    async def test_page_without_table_filter(self) -> None:
        """不给表名筛选时按表名升序分页（覆盖「表名条件为空」分支）。

        共享库的全局行数不可预估（并行档里别的用例也在写），故只断言「排序契约 + 下界」，
        不断言本用例那行一定落在前 `size` 条里。
        """
        await seed_policy(self.session, table_name=self.slug("repo-page-all"))

        rows, total = await self.repo().page(page=1, size=200)

        names = [row.table_name for row in rows]
        assert isinstance(rows, ConcurrentStableList)
        assert total >= 1
        assert names == sorted(names)


class TestPolicyRunningAndAdd(_PolicyRepoCase):
    """执行中判定与新增。"""

    async def test_running_follows_log_status(self) -> None:
        """存在 `running` 批次即真；批次完成后为假。"""
        policy = await seed_policy(self.session, table_name=self.slug("repo-running"))
        repo = self.repo()

        before = await repo.running(int(policy.id))
        log = await seed_log(self.session, table_name=policy.table_name, policy_id=int(policy.id), status="running")
        during = await self.repo().running(int(policy.id))
        log.status = "success"
        await self.session.commit()
        after = await self.repo().running(int(policy.id))

        assert before is False
        assert during is True
        assert after is False

    async def test_add_persists_row(self) -> None:
        """仓储 `add` 只入会话，提交后按主键可取。"""
        repo = self.repo()
        policy = SysArchivePolicy(
            table_name=self.slug("repo-add"),
            time_field="created_at",
            threshold_days=1,
            retention_days=1,
            target="archive_db",
            batch_size=10,
            status="enabled",
            require_chain=False,
        )

        repo.add(policy)
        await self.session.commit()
        stored = await self.repo().get(int(policy.id))

        assert stored is not None
        assert stored.table_name == self.slug("repo-add")
