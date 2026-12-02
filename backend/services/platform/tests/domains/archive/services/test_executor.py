"""归档执行器（Kiwi 3254）：编排、锁与跳过、批次留痕、冷化落盘与过期清理。

**覆盖边界**（2026-12-02 拍板，`coverage_pending` 已登记）：热表归档三段**不可**在共享库执行——
`_archive_shards` 要 `DROP TABLE` 分片物理表（结构变更只归初始化通道），`_archive_normal` /
`_direct_cold` 按时间字段全表扫描后删源行（会选中并删除他人数据）。故本文件覆盖：
`run` 编排（超时回收 / 指定策略 / 取消 / 进度 / 失败计数）、锁与两态跳过、`_start_log` /
`_finish_log` / `_fail_log`、`_insert_records` 幂等、`_write_chain_tails` 分组、
`_cold_archive` 冷化落盘与删行、`cleanup` 过期清理。

**为什么热表路径能安全地走到「无行」分支**：把策略阈值设成极大（`threshold_days=100000`），
`cutoff` 落在几百年前，源表里不可能有行命中——于是走的是「一批无行即结束」的收尾分支，而不是删数据。
"""

# pyright: reportPrivateUsage=false
# 理由：`_insert_records` / `_write_chain_tails` 是纯 DML 的私有段，直调是覆盖「幂等跳过 / 按租户
# 分组」这两个分支的唯一手段（热表归档整链已登记覆盖待补）。

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from bms_core.audit.sha256 import Sha256HashChain
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.lock.base import build_lock_key
from bms_core.lock.memory import MemoryDistributedLock
from bms_core.storage.local import LocalObjectStorage
from bms_platform.domains.archive.repositories.chain_tail import ArchiveChainTailRepository
from bms_platform.domains.archive.repositories.log import ArchiveLogRepository
from bms_platform.domains.archive.repositories.record import ArchiveRecordRepository
from bms_platform.domains.archive.services.executor import ArchiveExecutor
from tests_support.archive import derived_month, policy_table, seed_log, seed_policy, seed_record, utc_now
from tests_support.cases import PlatformArchiveDbCase

pytestmark = pytest.mark.kiwi_id(3254)

_FAR_THRESHOLD_DAYS = 100_000
"""极大阈值：`cutoff` 落在几百年前，源表不会命中任何行（避免在共享库上删数据）。"""


class _ExecutorCase(PlatformArchiveDbCase):
    """执行器用例公共构造（双库会话 + 真哈希链 + 进程内锁 + 真实本地存储）。"""

    def lock(self) -> MemoryDistributedLock:
        """进程内锁（同一实例内抢占才有效，跨 worker 互不影响）。"""
        return MemoryDistributedLock()

    def executor(self, *, lock: MemoryDistributedLock | None = None) -> ArchiveExecutor:
        """构造执行器（存储根目录落本用例临时目录）。"""
        return ArchiveExecutor(
            self.platform_session,
            self.session,
            settings=get_settings(),
            storage=LocalObjectStorage(root=self.workdir),
            chain=Sha256HashChain(),
            lock=lock or self.lock(),
        )

    async def logs_of(self, policy_id: int) -> ConcurrentStableList[Any]:
        """按策略取执行记录（按开始时间倒序）。"""
        rows, _total = await ArchiveLogRepository(self.platform_session).page(page=1, size=50, policy_id=policy_id)
        return rows


class TestRunOrchestration(_ExecutorCase):
    """`run` 的编排分支。"""

    async def test_skips_missing_policy(self) -> None:
        """指定策略不存在：策略数 0，无副作用。"""
        summary = await self.executor().run(policy_ids=ConcurrentStableList([9_000_000_000_000_000_060]))

        assert summary["policies"] == 0
        assert summary["archived"] == 0
        assert summary["failed"] == 0

    async def test_respects_cancel(self) -> None:
        """取消检查为真时一条策略都不执行。"""
        policy = await seed_policy(
            self.platform_session, table_name=policy_table(5), threshold_days=_FAR_THRESHOLD_DAYS
        )
        called = ConcurrentStableList[tuple[int, int]]()

        async def _progress(done: int, total: int | None) -> None:
            called.add((done, total or 0))

        async def _cancel() -> bool:
            return True

        summary = await self.executor().run(
            policy_ids=ConcurrentStableList([int(policy.id)]),
            progress=_progress,
            should_cancel=_cancel,
        )

        assert summary["policies"] == 1
        assert not called
        assert not await self.logs_of(int(policy.id))

    async def test_archive_db_policy_colds_due_rows(self) -> None:
        """`archive_db` 策略：热表无行（极大阈值）→ 冷化满保留期的归档行 + 删行 + 留痕 + 进度回调。"""
        policy = await seed_policy(
            self.platform_session,
            table_name=policy_table(5),
            threshold_days=_FAR_THRESHOLD_DAYS,
            retention_days=1,
        )
        old = utc_now() - timedelta(days=300)
        await seed_record(
            self.session,
            source_table=policy.table_name,
            source_id="a1",
            policy_id=int(policy.id),
            batch_id=1,
            archived_at=old,
        )
        await seed_record(
            self.session,
            source_table=policy.table_name,
            source_id="a2",
            tenant_id=self.user_id(),
            policy_id=int(policy.id),
            batch_id=1,
            archived_at=old,
        )
        called = ConcurrentStableList[tuple[int, int]]()

        async def _progress(done: int, total: int | None) -> None:
            called.add((done, total or 0))

        summary = await self.executor().run(
            policy_ids=ConcurrentStableList([int(policy.id)]),
            progress=_progress,
        )
        logs = await self.logs_of(int(policy.id))
        remaining = await ArchiveRecordRepository(self.session).page(page=1, size=10, source_table=policy.table_name)

        assert summary["archived"] == 0
        assert summary["cold"] == 2
        assert summary["failed"] == 0
        assert list(called) == [(1, 1)]
        assert len(list(logs)) >= 1
        assert logs[0].status == "success"
        assert logs[0].file_key is not None
        assert logs[0].retention_until is not None
        assert int(remaining[1]) == 0

    async def test_minio_policy_without_due_rows(self) -> None:
        """`minio`（直冷）策略：阈值极大时无行可冷化，批次仍成功留痕。"""
        policy = await seed_policy(
            self.platform_session,
            table_name=policy_table(5),
            target="minio",
            threshold_days=_FAR_THRESHOLD_DAYS,
        )

        summary = await self.executor().run(policy_ids=ConcurrentStableList([int(policy.id)]))
        logs = await self.logs_of(int(policy.id))

        assert summary["cold"] == 0
        assert summary["failed"] == 0
        assert logs[0].status == "success"
        assert logs[0].file_key is None

    async def test_failure_marks_log_failed(self) -> None:
        """源表无 ORM 模型（策略被直接造数绕过校验）→ 批次失败并回写失败终态。"""
        policy = await seed_policy(
            self.platform_session,
            table_name=self.slug("ghost-table"),
            threshold_days=_FAR_THRESHOLD_DAYS,
        )

        summary = await self.executor().run(policy_ids=ConcurrentStableList([int(policy.id)]))
        logs = await self.logs_of(int(policy.id))

        assert summary["failed"] == 1
        assert logs[0].status == "failed"
        assert logs[0].error_msg is not None


class TestLockAndSkip(_ExecutorCase):
    """锁与两态跳过。"""

    async def test_skip_when_policy_running(self) -> None:
        """锁被占且已有执行中批次 → 跳过并说明「策略执行中」。"""
        policy = await seed_policy(
            self.platform_session, table_name=policy_table(6), threshold_days=_FAR_THRESHOLD_DAYS
        )
        await seed_log(self.platform_session, table_name=policy.table_name, policy_id=int(policy.id), status="running")
        lock = self.lock()
        await lock.acquire(build_lock_key(tenant=None, resource=f"archive:{int(policy.id)}"), wait=0)

        summary = await self.executor(lock=lock).run(policy_ids=ConcurrentStableList([int(policy.id)]))
        logs = await self.logs_of(int(policy.id))

        assert summary["archived"] == 0
        assert any(log.status == "skipped" for log in logs)
        skipped = next(log for log in logs if log.status == "skipped")
        assert skipped.detail is not None
        assert "执行中" in skipped.detail

    async def test_skip_when_lock_unavailable(self) -> None:
        """锁被占但没有执行中批次 → 跳过并说明「未取得锁」。"""
        policy = await seed_policy(
            self.platform_session, table_name=policy_table(7), threshold_days=_FAR_THRESHOLD_DAYS
        )
        lock = self.lock()
        await lock.acquire(build_lock_key(tenant=None, resource=f"archive:{int(policy.id)}"), wait=0)

        summary = await self.executor(lock=lock).run(policy_ids=ConcurrentStableList([int(policy.id)]))
        logs = await self.logs_of(int(policy.id))

        assert summary["archived"] == 0
        skipped = next(log for log in logs if log.status == "skipped")
        assert skipped.detail is not None
        assert "未取得" in skipped.detail


class TestRecordsAndChainTails(_ExecutorCase):
    """归档行批量写入（幂等）与链尾分组（均为纯 DML）。"""

    async def test_insert_records_skips_existing(self) -> None:
        """同一源主键第二次写入返回 0（已归档跳过）。"""
        policy = await seed_policy(self.platform_session, table_name=self.slug("ins-table"))
        rows = ConcurrentStableList[Any](
            (
                ConcurrentStableDict({"id": "301", "tenant_id": None, "name": "旧行"}),
                ConcurrentStableDict({"id": "302", "tenant_id": 7, "name": "旧行二"}),
            )
        )
        executor = self.executor()

        first = await executor._insert_records(
            policy=policy, batch_id=1, source_table=self.slug("ins-table"), source_month="202611", rows=rows
        )
        await self.session.commit()
        second = await executor._insert_records(
            policy=policy, batch_id=1, source_table=self.slug("ins-table"), source_month="202611", rows=rows
        )

        assert first == 2
        assert second == 0

    async def test_write_chain_tails_groups_by_tenant(self) -> None:
        """链尾按租户分组：平台级落 `global`、租户行落主键字符串，且各取首条 `prev_hash` / 末条 `record_hash`。"""
        month = derived_month(f"{self.ns.prefix}-tail")
        rows = ConcurrentStableList[Any](
            (
                ConcurrentStableDict({"tenant_id": None, "prev_hash": "a" * 64, "record_hash": "b" * 64}),
                ConcurrentStableDict({"tenant_id": 7, "prev_hash": "c" * 64, "record_hash": "d" * 64}),
            )
        )

        await self.executor()._write_chain_tails(log_type="operation", month=month, rows=rows, batch_id=1)
        await self.platform_session.commit()
        tails = await ArchiveChainTailRepository(self.platform_session).list_month("operation", month)

        assert [tail.tenant_key for tail in tails] == ["7", "global"]
        assert {tail.record_count for tail in tails} == {1}
        assert {tail.first_prev_hash for tail in tails} == {"a" * 64, "c" * 64}


class TestCleanup(_ExecutorCase):
    """过期冷化文件清理。"""

    async def test_cleanup_scans_due_rows_and_keeps_future_ones(self) -> None:
        """清理只回销到期记录：给上限与取缺省上限两条路径都能跑通，未到期记录原样保留。

        清理是**全局口径**（按 `retention_until` 回销、无命名空间筛选）：并行档里同批的清理作业
        可能抢先处置本用例的到期记录，其对象存储根目录又是各自的临时目录，故「本条被处置」不能
        作为稳定判据（会让断言变成竞态）。这里断言**未到期记录不被触碰**（确定性），到期记录的
        「删文件 + 置处置」由 `test_cold.py::TestDeleteColdFile`（删除语义）与仓储用例
        `test_mark_disposed`（处置语义）各自覆盖，本用例负责执行编排本身。
        """
        now = utc_now()
        due_key = f"archive/{self.ns.prefix}/due.ndjson.gz"
        later_key = f"archive/{self.ns.prefix}/later.ndjson.gz"
        storage = LocalObjectStorage(root=self.workdir)
        await storage.put(due_key, b"data")
        await storage.put(later_key, b"data")
        await seed_log(
            self.platform_session,
            table_name=self.slug("clean-due"),
            target="minio",
            file_key=due_key,
            retention_until=now - timedelta(days=1),
        )
        later = await seed_log(
            self.platform_session,
            table_name=self.slug("clean-later"),
            target="minio",
            file_key=later_key,
            retention_until=now + timedelta(days=10),
        )

        cleaned = await self.executor().cleanup(limit=200)
        default_cleaned = await self.executor().cleanup()
        await self.platform_session.commit()
        repo = ArchiveLogRepository(self.platform_session)
        later_row = await repo.get(int(later.id))

        assert isinstance(cleaned, int)
        assert isinstance(default_cleaned, int)
        assert later_row is not None
        assert later_row.disposed_at is None
        assert later_row.dispose_type is None


class TestSummaryShape(_ExecutorCase):
    """执行摘要形状。"""

    async def test_summary_contains_all_counters(self) -> None:
        """摘要恒带五项计数（策略 / 归档 / 冷化 / 失败 / 回收）。"""
        summary = await self.executor().run(policy_ids=ConcurrentStableList())

        assert set(summary) == {"policies", "archived", "cold", "failed", "reclaimed"}
