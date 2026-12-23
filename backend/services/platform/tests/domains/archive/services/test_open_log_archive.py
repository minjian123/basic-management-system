"""开放调用审计 90 天归档流转测试（阶段十 03_02；Kiwi 3627）。

在受控临时库（平台库 + 归档库）执行真实 `ArchiveExecutor`（归档会 DROP 物理分片，共享库禁 DDL）：
- 第一段：归档前链校验 → 整月迁入归档库 `sys_archive_record` → 写 `sys_archive_chain_tail` →
  删除热表物理分片 → 台账置 `archived` → 下一月活跃分片跨归档月继续校验通过；
- 归档后跨月写入：新月份首条 `prev_hash` 接归档链尾（`last_hash` 修复），活跃月有行则接活跃月尾；
- 归档后查询口径：`OpenLogQueryService` 只返回活跃分片记录（归档月空结果不报错）；
- 第二段冷化：归档行满保留期后写入对象存储并删除归档行（执行记录 minio 成功、文件可读回）；
- 链篡改拦截：归档前链校验失败则本批失败、热表分片与台账保留、归档库无记录。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import inspect, select

from bms_core.audit.sha256 import Sha256HashChain
from bms_core.audit.shards import LOG_TYPE_OPEN, build_shard_table
from bms_core.audit.verifier import AuditChainVerifier
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import AuditLogSettings, get_settings
from bms_core.events.platform_events import register_platform_event_contracts
from bms_core.lock.memory import MemoryDistributedLock
from bms_core.models.outbox import SysOutbox
from bms_core.models.platform.archive import (
    SysArchiveChainTail,
    SysArchiveLog,
    SysArchivePolicy,
    SysArchiveRecord,
)
from bms_core.models.platform.log import SHARD_STATUS_ACTIVE, SHARD_STATUS_ARCHIVED, SysAuditShard
from bms_core.storage.local import LocalObjectStorage
from bms_platform.domains.archive.services.executor import ArchiveExecutor
from bms_platform.domains.log.schemas.open_log import OpenLogQueryRequest
from bms_platform.domains.log.services.open_log_query import OpenLogQueryService
from bms_platform.domains.log.services.writer import AuditLogWriter
from tests_support.init_channel import apply_temporary_schema, temporary_databases
from tests_support.log import shard_rows
from tests_support.open_log_archive import (
    build_archive_metadata,
    build_platform_metadata,
    open_call_event,
)
from tests_support.service_cases import ServiceUnitCase
from tests_support.shared_access import shared_session

pytestmark = pytest.mark.kiwi_id(3627)


def _archive_path(root: Path, name: str) -> Path:
    """对象存储 key 对应本地文件（断言落盘存在）。"""
    return root / name


async def _has_table(session: Any, table_name: str) -> bool:
    """临时库会话检查物理表是否存在（DDL 后回读）。"""

    def _check(sync_session: Any) -> bool:
        return bool(inspect(sync_session.connection()).has_table(table_name))

    return bool(await session.run_sync(_check))


def _policy(*, threshold_days: int = 90, retention_days: int = 180) -> SysArchivePolicy:
    """构造 `sys_open_log` 归档策略（与 01_04 种子同口径）。"""
    return SysArchivePolicy(
        table_name="sys_open_log",
        time_field="occurred_at",
        threshold_days=threshold_days,
        retention_days=retention_days,
        target="archive_db",
        batch_size=1000,
        status="enabled",
        require_chain=True,
    )


class _ArchiveFlowCase(ServiceUnitCase):
    """归档流转用例公共构造。"""

    async def _executor(
        self,
        platform: Any,
        archive: Any,
        *,
        clock: Any,
    ) -> ArchiveExecutor:
        """构造真实归档执行器（进程内锁 + 本地对象存储 + 真哈希链）。"""
        register_platform_event_contracts()
        return ArchiveExecutor(
            platform,
            archive,
            settings=get_settings(),
            storage=LocalObjectStorage(root=self.workdir),
            chain=Sha256HashChain(),
            lock=MemoryDistributedLock(),
            clock=lambda: clock[0],
        )

    async def _add_policy(self, platform: Any, policy: SysArchivePolicy) -> int:
        """插入归档策略并提交。"""
        platform.add(policy)
        await platform.commit()
        return int(policy.id)


class TestArchiveFlow(_ArchiveFlowCase):
    """第一段归档 + 归档后写入 / 查询 + 第二段冷化。"""

    async def test_first_stage_archive_then_query_and_next_month_chain(self) -> None:
        """整月归档（链校验 / 迁归档库 / 写链尾 / 删分片 / 台账归档）与归档后写入 / 查询口径。"""
        tenant = self.user_id()
        other = tenant + 1
        async with temporary_databases("open_archive", count=2) as urls:
            await apply_temporary_schema(urls[0], build_platform_metadata())
            await apply_temporary_schema(urls[1], build_archive_metadata())
            async with (
                shared_session(urls[0], read_only=False) as platform,
                shared_session(urls[1], read_only=False) as archive_db,
            ):
                policy_id = await self._add_policy(platform, _policy())
                writer_now = [datetime(2026, 9, 15, 8, 0, 0)]
                writer = AuditLogWriter(platform, Sha256HashChain(), clock=lambda: writer_now[0])
                await writer.write(
                    open_call_event(event_id=self.slug("sep_1"), tenant_id=tenant, occurred_at=writer_now[0])
                )
                await writer.write(
                    open_call_event(
                        event_id=self.slug("sep_2"),
                        tenant_id=tenant,
                        occurred_at=writer_now[0],
                        status=500,
                        error_code="50001",
                    )
                )
                await writer.write(
                    open_call_event(event_id=self.slug("sep_other"), tenant_id=other, occurred_at=writer_now[0])
                )
                writer_now[0] = datetime(2026, 10, 15, 8, 0, 0)
                await writer.write(
                    open_call_event(event_id=self.slug("oct_1"), tenant_id=tenant, occurred_at=writer_now[0])
                )
                await writer.write(
                    open_call_event(event_id=self.slug("oct_2"), tenant_id=tenant, occurred_at=writer_now[0])
                )
                await platform.commit()
                sep_rows = await shard_rows(platform, LOG_TYPE_OPEN, "202609", tenant_id=tenant)
                other_sep_rows = await shard_rows(platform, LOG_TYPE_OPEN, "202609", tenant_id=other)
                oct_rows = await shard_rows(platform, LOG_TYPE_OPEN, "202610", tenant_id=tenant)
                assert len(sep_rows) == 2
                assert len(other_sep_rows) == 1
                assert len(oct_rows) == 2

                clock = [datetime(2027, 1, 10, 0, 0, 0)]
                executor = await self._executor(platform, archive_db, clock=clock)
                summary = await executor.run(policy_ids=ConcurrentStableList((policy_id,)))

                assert summary["failed"] == 0
                assert summary["archived"] == 3
                assert summary["cold"] == 0
                records = (await archive_db.execute(select(SysArchiveRecord))).scalars().all()
                assert len(records) == 3
                assert {row.source_month for row in records} == {"202609"}
                assert {row.source_table for row in records} == {"sys_open_log"}
                tails = (await platform.execute(select(SysArchiveChainTail))).scalars().all()
                assert len(tails) == 2
                tail_by_tenant = {row.tenant_key: row for row in tails}
                assert tail_by_tenant[str(tenant)].last_record_hash == str(sep_rows[-1]["record_hash"])
                assert tail_by_tenant[str(other)].last_record_hash == str(other_sep_rows[-1]["record_hash"])
                shard_status = {
                    row.shard_month: row.status for row in (await platform.execute(select(SysAuditShard))).scalars()
                }
                assert shard_status["202609"] == SHARD_STATUS_ARCHIVED
                assert shard_status["202610"] == SHARD_STATUS_ACTIVE
                assert await _has_table(platform, "sys_open_log_202609") is False
                assert await _has_table(platform, "sys_open_log_202610") is True
                logs = (await platform.execute(select(SysArchiveLog))).scalars().all()
                assert any(
                    row.status == "success" and row.target == "archive_db" and row.archived_count == 3 for row in logs
                )
                outbox_events = (await platform.execute(select(SysOutbox))).scalars().all()
                assert any(row.event_type == "sys.archive.completed" for row in outbox_events)

                chain = AuditChainVerifier(platform, Sha256HashChain())
                verified = await chain.verify(LOG_TYPE_OPEN)
                assert verified.valid is True
                assert list(verified.checked_months) == ["202610"]

                service = OpenLogQueryService(
                    platform,
                    AuditLogSettings(query_default_days=90, max_query_days=3660),
                    clock=lambda: clock[0],
                )
                archived_query = await service.query(
                    OpenLogQueryRequest(
                        tenant_id=tenant,
                        occurred_from=datetime(2026, 9, 1),
                        occurred_to=datetime(2026, 9, 30),
                    )
                )
                active_query = await service.query(
                    OpenLogQueryRequest(
                        tenant_id=tenant,
                        occurred_from=datetime(2026, 10, 1),
                        occurred_to=datetime(2026, 10, 31),
                    )
                )
                assert archived_query.total == 0
                assert active_query.total == 2
                assert active_query.stats.total_calls == 2

                writer_now[0] = datetime(2026, 11, 5, 8, 0, 0)
                await writer.write(
                    open_call_event(event_id=self.slug("nov_other"), tenant_id=other, occurred_at=writer_now[0])
                )
                await writer.write(
                    open_call_event(event_id=self.slug("nov_tenant"), tenant_id=tenant, occurred_at=writer_now[0])
                )
                await platform.commit()
                nov_other = await shard_rows(platform, LOG_TYPE_OPEN, "202611", tenant_id=other)
                nov_tenant = await shard_rows(platform, LOG_TYPE_OPEN, "202611", tenant_id=tenant)
                assert nov_other[0]["prev_hash"] == tail_by_tenant[str(other)].last_record_hash
                assert nov_tenant[0]["prev_hash"] == oct_rows[-1]["record_hash"]

    async def test_second_stage_cold_archive_removes_records(self) -> None:
        """第二段：满保留期的归档行冷化到对象存储并删除归档行（执行记录含 file_key）。"""
        tenant = self.user_id()
        async with temporary_databases("open_cold", count=2) as urls:
            await apply_temporary_schema(urls[0], build_platform_metadata())
            await apply_temporary_schema(urls[1], build_archive_metadata())
            async with (
                shared_session(urls[0], read_only=False) as platform,
                shared_session(urls[1], read_only=False) as archive_db,
            ):
                policy_id = await self._add_policy(platform, _policy())
                writer_now = [datetime(2026, 9, 15, 8, 0, 0)]
                writer = AuditLogWriter(platform, Sha256HashChain(), clock=lambda: writer_now[0])
                for index in range(2):
                    await writer.write(
                        open_call_event(
                            event_id=self.slug(f"cold_{index}"), tenant_id=tenant, occurred_at=writer_now[0]
                        )
                    )
                await platform.commit()
                clock = [datetime(2027, 1, 10, 0, 0, 0)]
                executor = await self._executor(platform, archive_db, clock=clock)
                first = await executor.run(policy_ids=ConcurrentStableList((policy_id,)))
                assert first["archived"] == 2
                assert len((await archive_db.execute(select(SysArchiveRecord))).scalars().all()) == 2

                clock[0] = datetime(2027, 9, 1, 0, 0, 0)
                second = await executor.run(policy_ids=ConcurrentStableList((policy_id,)))

                assert second["failed"] == 0
                assert second["cold"] == 2
                assert list((await archive_db.execute(select(SysArchiveRecord))).scalars().all()) == []
                logs = (await platform.execute(select(SysArchiveLog))).scalars().all()
                cold_logs = [row for row in logs if row.target == "minio" and row.status == "success"]
                assert len(cold_logs) == 1
                file_key = cold_logs[0].file_key
                assert file_key is not None and file_key != ""
                assert cold_logs[0].retention_until is not None
                storage = LocalObjectStorage(root=self.workdir)
                content = await storage.get(str(file_key))
                assert len(content) > 0
                assert _archive_path(self.workdir, "archive").exists()


class TestArchiveTamperBlocked(_ArchiveFlowCase):
    """归档前链校验拦截篡改。"""

    async def test_tampered_chain_blocks_archive_and_keeps_shards(self) -> None:
        """篡改记录后归档批次失败：热表分片与台账保留、归档库无记录、执行记录为 failed。"""
        tenant = self.user_id()
        async with temporary_databases("open_tamper", count=2) as urls:
            await apply_temporary_schema(urls[0], build_platform_metadata())
            await apply_temporary_schema(urls[1], build_archive_metadata())
            async with (
                shared_session(urls[0], read_only=False) as platform,
                shared_session(urls[1], read_only=False) as archive_db,
            ):
                policy_id = await self._add_policy(platform, _policy())
                writer_now = [datetime(2026, 8, 15, 8, 0, 0)]
                writer = AuditLogWriter(platform, Sha256HashChain(), clock=lambda: writer_now[0])
                await writer.write(
                    open_call_event(event_id=self.slug("tamper_1"), tenant_id=tenant, occurred_at=writer_now[0])
                )
                await writer.write(
                    open_call_event(event_id=self.slug("tamper_2"), tenant_id=tenant, occurred_at=writer_now[0])
                )
                await platform.commit()
                rows = await shard_rows(platform, LOG_TYPE_OPEN, "202608", tenant_id=tenant)
                table = build_shard_table(LOG_TYPE_OPEN, "sys_open_log_202608")
                await platform.execute(table.update().where(table.c.id == int(str(rows[0]["id"]))).values(status=999))
                await platform.commit()

                clock = [datetime(2027, 1, 10, 0, 0, 0)]
                executor = await self._executor(platform, archive_db, clock=clock)
                summary = await executor.run(policy_ids=ConcurrentStableList((policy_id,)))

                assert summary["failed"] == 1
                assert summary["archived"] == 0
                assert list((await archive_db.execute(select(SysArchiveRecord))).scalars().all()) == []
                shard = next(
                    row
                    for row in (await platform.execute(select(SysAuditShard))).scalars()
                    if row.shard_month == "202608"
                )
                assert shard.status == SHARD_STATUS_ACTIVE
                assert await _has_table(platform, "sys_open_log_202608") is True
                logs = (await platform.execute(select(SysArchiveLog))).scalars().all()
                failed = [row for row in logs if row.status == "failed"]
                assert len(failed) == 1
                assert "审计链校验不通过" in str(failed[0].error_msg)
