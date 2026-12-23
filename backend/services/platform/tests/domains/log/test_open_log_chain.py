"""开放调用审计跨月链、篡改定位与归档链尾读取测试（阶段十 03_02；Kiwi 3627）。

在受控初始化通道开出的**一次性临时库**执行（归档会删物理分片，共享库不可 DDL）：
- 跨月写入 `open.call.logged` 事件：跨月 `prev_hash` 首尾衔接、`AuditChainVerifier.verify("open")` 通过；
- 篡改记录字段 / 跨月首条 `prev_hash`：`verify` 返回 `valid=False` 并定位月份 / 序号 / 记录 ID；
- `LogShardRepository.last_hash` 归档链尾：已归档分片读 `sys_archive_chain_tail`（无链尾继续更早月份），
  不再访问已删除的物理分片表。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from bms_core.audit.hashchain import GENESIS_HASH
from bms_core.audit.sha256 import Sha256HashChain
from bms_core.audit.shard_repository import LogShardRepository
from bms_core.audit.shards import LOG_TYPE_OPEN, build_shard_table
from bms_core.audit.verifier import AuditChainVerifier
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.models.platform.archive import SysArchiveChainTail
from bms_core.models.platform.log import SHARD_STATUS_ARCHIVED, SysAuditShard
from bms_platform.domains.log.services.writer import AuditLogWriter
from tests_support.init_channel import apply_temporary_schema, temporary_databases
from tests_support.log import shard_rows
from tests_support.open_log_archive import build_platform_metadata, open_call_event
from tests_support.service_cases import ServiceUnitCase
from tests_support.shared_access import shared_session

pytestmark = pytest.mark.kiwi_id(3627)


class TestCrossMonthChain(ServiceUnitCase):
    """跨月写入与篡改定位。"""

    async def test_cross_month_chain_and_tamper_location(self) -> None:
        """三个月连续写入链校验通过；篡改中间记录与跨月首条 `prev_hash` 定位到月 / 序号 / 记录 ID。"""
        tenant = self.user_id()
        async with temporary_databases("open_chain", count=1) as urls:
            await apply_temporary_schema(urls[0], build_platform_metadata())
            async with shared_session(urls[0], read_only=False) as session:
                now = [datetime(2026, 4, 10, 8, 0, 0)]
                writer = AuditLogWriter(session, Sha256HashChain(), clock=lambda: now[0])
                event_ids = (
                    self.slug("chain_apr1"),
                    self.slug("chain_apr2"),
                    self.slug("chain_may"),
                    self.slug("chain_jun"),
                )
                await writer.write(open_call_event(event_id=event_ids[0], tenant_id=tenant, occurred_at=now[0]))
                await writer.write(
                    open_call_event(event_id=event_ids[1], tenant_id=tenant, occurred_at=now[0], status=500)
                )
                now[0] = datetime(2026, 5, 10, 8, 0, 0)
                await writer.write(open_call_event(event_id=event_ids[2], tenant_id=tenant, occurred_at=now[0]))
                now[0] = datetime(2026, 6, 10, 8, 0, 0)
                await writer.write(open_call_event(event_id=event_ids[3], tenant_id=tenant, occurred_at=now[0]))
                await session.commit()

                verifier = AuditChainVerifier(session, Sha256HashChain())
                outcome = await verifier.verify(LOG_TYPE_OPEN)

                assert outcome.valid is True
                assert list(outcome.checked_months) == ["202604", "202605", "202606"]
                assert outcome.checked_records == 4
                april = await shard_rows(session, LOG_TYPE_OPEN, "202604", tenant_id=tenant)
                may = await shard_rows(session, LOG_TYPE_OPEN, "202605", tenant_id=tenant)
                june = await shard_rows(session, LOG_TYPE_OPEN, "202606", tenant_id=tenant)
                assert may[0]["prev_hash"] == april[-1]["record_hash"]
                assert june[0]["prev_hash"] == may[-1]["record_hash"]

                repo = LogShardRepository(session)
                months = ConcurrentStableList(("202604", "202605", "202606"))
                rows, total = await repo.page_open(
                    months,
                    tenant_id=tenant,
                    occurred_from=datetime(2026, 4, 1),
                    occurred_to=datetime(2026, 6, 30, 23, 59, 59),
                    sort_by="occurred_at",
                    sort_order="asc",
                    offset=0,
                    limit=10,
                )
                aggregate = await repo.aggregate_open(
                    months,
                    tenant_id=tenant,
                    occurred_from=datetime(2026, 4, 1),
                    occurred_to=datetime(2026, 6, 30, 23, 59, 59),
                )
                assert (total, len(rows)) == (4, 4)
                assert (aggregate.total_calls, aggregate.failed_calls) == (4, 1)

                may_row_id = int(str(may[0]["id"]))
                may_table = build_shard_table(LOG_TYPE_OPEN, "sys_open_log_202605")
                await session.execute(may_table.update().where(may_table.c.id == may_row_id).values(status=999))
                await session.commit()
                broken = await verifier.verify(LOG_TYPE_OPEN)
                assert broken.valid is False
                assert broken.broken_month == "202605"
                assert broken.broken_index == 0
                assert broken.broken_record_id == may_row_id

                await session.execute(may_table.update().where(may_table.c.id == may_row_id).values(status=200))
                june_row_id = int(str(june[0]["id"]))
                june_table = build_shard_table(LOG_TYPE_OPEN, "sys_open_log_202606")
                await session.execute(
                    june_table.update().where(june_table.c.id == june_row_id).values(prev_hash="0" * 64)
                )
                await session.commit()
                cross_month = await verifier.verify(LOG_TYPE_OPEN)
                assert cross_month.valid is False
                assert cross_month.broken_month == "202606"
                assert cross_month.broken_index == 0
                assert cross_month.broken_record_id == june_row_id

    async def test_global_chain_appends_when_tenant_absent(self) -> None:
        """无租户事件落平台级链（`tenant_id` 为空），同月第二条接第一条尾哈希。"""
        async with temporary_databases("open_global", count=1) as urls:
            await apply_temporary_schema(urls[0], build_platform_metadata())
            async with shared_session(urls[0], read_only=False) as session:
                now = datetime(2026, 7, 10, 8, 0, 0)
                writer = AuditLogWriter(session, Sha256HashChain(), clock=lambda: now)
                first_id = self.slug("global_1")
                second_id = self.slug("global_2")
                await writer.write(open_call_event(event_id=first_id, tenant_id=None, occurred_at=now, status=401))
                await writer.write(open_call_event(event_id=second_id, tenant_id=None, occurred_at=now, status=401))
                await session.commit()

                rows = await shard_rows(session, LOG_TYPE_OPEN, "202607", tenant_id=None)

                assert [row["event_id"] for row in rows] == [first_id, second_id]
                assert all(row["tenant_id"] is None for row in rows)
                assert rows[0]["prev_hash"] == GENESIS_HASH
                assert rows[1]["prev_hash"] == rows[0]["record_hash"]


class TestArchiveTailLastHash(ServiceUnitCase):
    """`last_hash` 对已归档分片改读归档链尾。"""

    async def test_last_hash_reads_archived_tail_and_falls_back(self) -> None:
        """归档月份命中链尾即返回；无该租户链尾则继续更早活跃分片。"""
        tenant = self.user_id()
        other = tenant + 1
        async with temporary_databases("open_tail", count=1) as urls:
            await apply_temporary_schema(urls[0], build_platform_metadata())
            async with shared_session(urls[0], read_only=False) as session:
                repo = LogShardRepository(session)
                now = [datetime(2026, 1, 10, 8, 0, 0)]
                writer = AuditLogWriter(session, Sha256HashChain(), clock=lambda: now[0])
                await writer.write(
                    open_call_event(event_id=self.slug("tail_jan"), tenant_id=tenant, occurred_at=now[0])
                )
                now[0] = datetime(2026, 1, 11, 8, 0, 0)
                await writer.write(
                    open_call_event(event_id=self.slug("tail_jan_other"), tenant_id=other, occurred_at=now[0])
                )
                session.add(
                    SysAuditShard(
                        log_type=LOG_TYPE_OPEN,
                        shard_month="202602",
                        physical_table="sys_open_log_202602",
                        status=SHARD_STATUS_ARCHIVED,
                    )
                )
                session.add(
                    SysArchiveChainTail(
                        log_type=LOG_TYPE_OPEN,
                        shard_month="202602",
                        tenant_key=str(tenant),
                        first_prev_hash="a" * 64,
                        last_record_hash="f" * 64,
                        record_count=3,
                        archive_log_id=None,
                    )
                )
                await session.commit()

                assert await repo.last_hash(LOG_TYPE_OPEN, "202603", tenant) == "f" * 64
                other_rows = await shard_rows(session, LOG_TYPE_OPEN, "202601", tenant_id=other)
                assert await repo.last_hash(LOG_TYPE_OPEN, "202603", other) == other_rows[-1]["record_hash"]
                assert await repo.last_hash(LOG_TYPE_OPEN, "202603", None) == ""
