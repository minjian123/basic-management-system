"""归档链尾仓储（Kiwi 3251）：按唯一键取、写入与校正、按月列出租户链尾。

`sys_archive_chain_tail` 在**平台库**，唯一约束 `(log_type, shard_month, tenant_key)`；它是审计分片
被删表后的**唯一校验依据**（整月归档时先写链尾再删物理表），故「写入即校正」这条路径必须真跑：
第二次 upsert 是更新而不是新增第二行。
"""

from __future__ import annotations

import pytest

from bms_platform.domains.archive.repositories.chain_tail import ArchiveChainTailRepository
from tests_support.archive import derived_month, seed_chain_tail
from tests_support.cases import PlatformDbCase

pytestmark = pytest.mark.kiwi_id(3251)


class _ChainTailCase(PlatformDbCase):
    """仓储用例公共构造（平台库会话）。"""

    def repo(self) -> ArchiveChainTailRepository:
        """真库仓储。"""
        return ArchiveChainTailRepository(self.session)

    def month(self, suffix: str = "m") -> str:
        """本用例专用的形似月份键（6 位数字，年份段固定 9，永不与真实月份相撞）。"""
        return derived_month(f"{self.ns.prefix}-{suffix}")


class TestChainTailUpsert(_ChainTailCase):
    """按唯一键取与写入校正。"""

    async def test_get_missing(self) -> None:
        """未登记返回 None。"""
        assert await self.repo().get(self.slug("absent"), self.month(), "global") is None

    async def test_upsert_inserts_then_corrects(self) -> None:
        """首次写入新建行；再次写入按唯一键校正同一条（主键不变）。"""
        month = self.month()
        tenant_key = self.slug("tenant")
        repo = self.repo()

        created = await repo.upsert(
            log_type="operation",
            month=month,
            tenant_key=tenant_key,
            first_prev_hash="a" * 64,
            last_record_hash="b" * 64,
            record_count=2,
            archive_log_id=1,
        )
        await self.session.commit()
        corrected = await repo.upsert(
            log_type="operation",
            month=month,
            tenant_key=tenant_key,
            first_prev_hash="c" * 64,
            last_record_hash="d" * 64,
            record_count=5,
            archive_log_id=2,
        )
        await self.session.commit()
        stored = await repo.get("operation", month, tenant_key)

        assert int(corrected.id) == int(created.id)
        assert stored is not None
        assert stored.first_prev_hash == "c" * 64
        assert stored.record_count == 5
        assert stored.archive_log_id == 2


class TestChainTailListMonth(_ChainTailCase):
    """按月列出租户链尾。"""

    async def test_list_month_orders_by_tenant_key(self) -> None:
        """同月两条按租户键升序；他月与本月的其它日志类型不混入。"""
        month = self.month("list")
        other_month = self.month("other")
        await seed_chain_tail(self.session, log_type="login", month=month, tenant_key="tenant-b")
        await seed_chain_tail(self.session, log_type="login", month=month, tenant_key="tenant-a")
        await seed_chain_tail(self.session, log_type="login", month=other_month, tenant_key="tenant-c")
        await seed_chain_tail(self.session, log_type="operation", month=month, tenant_key="tenant-d")

        rows = await self.repo().list_month("login", month)

        assert [row.tenant_key for row in rows] == ["tenant-a", "tenant-b"]

    async def test_list_month_empty_for_unknown_month(self) -> None:
        """无登记的月份返回空。"""
        rows = await self.repo().list_month("login", self.month("none"))

        assert not rows
