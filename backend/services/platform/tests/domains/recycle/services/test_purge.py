"""回收站超期清理服务（Kiwi 3287）：逐表批删、批次记录与超时回收。

`run()` 是**全局清理**：遍历全部登记表，按 `deleted_at < 现在 − 保留天数` 物理删除。删除条件被
30 天阈值严格限定（正常业务 / 测试数据的删除时刻都是当前），故用例造一行**明确超期**的角色与
一行**未超期**的角色，只断言「超期行不在了 / 未超期行仍在」这一状态性质——并行档里别的 worker
的清理作业可能抢先处置同一行，不能断言「本次删了几条」。

单表失败用**故障注入**（让引擎第一张表抛错）覆盖：真实数据库不会凭空失败，而这条分支必须验证
「单表失败不阻断其余表、作业最终可重试」。
"""

# pyright: reportPrivateUsage=false
# 理由：`_reclaim_stale` 是超时回收的唯一实现，用例需直调验证「running → failed」。

from datetime import timedelta

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.models.platform.recycle import (
    RECYCLE_LOG_STATUS_FAILED,
    RECYCLE_LOG_STATUS_RUNNING,
    RECYCLE_LOG_STATUS_SUCCESS,
    SysRecycleLog,
)
from bms_core.models.platform.role import SysRole
from bms_core.recycle.engine import RecycleEngine
from bms_core.recycle.registry import recycle_table_specs
from bms_platform.domains.recycle.services.purge import RecyclePurgeService
from tests_support.cases import PlatformTenantSessionCase
from tests_support.recycle import days_ago, mark_deleted, seed_recycle_log, utc_now

pytestmark = pytest.mark.kiwi_id(3287)


class TestPurgeService(PlatformTenantSessionCase):
    """清理服务。"""

    def service(self) -> RecyclePurgeService:
        """构造清理服务（运行参数取装配态）。"""
        return RecyclePurgeService(self.session, get_settings().recycle_options)

    async def test_purges_expired_rows_and_keeps_fresh(self) -> None:
        """逐表遍历：超期软删行被物理删除，未超期行保留，逐表一条批次记录。"""
        expired = await self.create_role(suffix="purge-old")
        await mark_deleted(self.session, expired, at=days_ago(40))
        fresh = await self.create_role(suffix="purge-new")
        await mark_deleted(self.session, fresh)
        started = utc_now()

        summary = await self.service().run()
        gone = await self.session.get(SysRole, int(str(expired.id)), populate_existing=True)
        alive = await self.session.get(SysRole, int(str(fresh.id)), populate_existing=True)
        statement = select(SysRecycleLog).where(SysRecycleLog.table_name == "sys_role")
        logs = [row for row in (await self.session.execute(statement)).scalars().all() if row.created_at >= started]

        assert int(str(summary["tables"])) == len(recycle_table_specs())
        assert gone is None
        assert alive is not None
        assert any(row.status == RECYCLE_LOG_STATUS_SUCCESS for row in logs)
        assert all(row.retention_days == get_settings().recycle_options.retention_days for row in logs)

    async def test_reclaims_stale_running_batch(self) -> None:
        """超时未完成的 `running` 批次被回收为 `failed`。"""
        stale = await seed_recycle_log(
            self.session,
            table_name="sys_role",
            status=RECYCLE_LOG_STATUS_RUNNING,
            started_at=utc_now() - timedelta(minutes=120),
        )

        await self.service().run()
        refreshed = await self.session.get(SysRecycleLog, int(str(stale.id)), populate_existing=True)

        assert refreshed is not None
        assert refreshed.status == RECYCLE_LOG_STATUS_FAILED
        assert refreshed.error_msg is not None
        assert refreshed.cost_time is None

    async def test_single_table_failure_is_isolated(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """单表失败不阻断其余表：失败计入 `failed`，其余表照常清理并留成功记录。"""
        expired = await self.create_role(suffix="purge-flaky")
        await mark_deleted(self.session, expired, at=days_ago(40))
        original = RecycleEngine.purge_table
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        async def flaky(
            engine: RecycleEngine,
            table_name: str,
            *,
            cutoff: object = None,
            batch_size: int | None = None,
            max_rows: int | None = None,
        ) -> object:
            calls.append(table_name)
            if len(calls) == 1:
                raise RuntimeError("注入的首表失败")
            return await original(engine, table_name, cutoff=cutoff, batch_size=batch_size, max_rows=max_rows)  # type: ignore[arg-type]

        monkeypatch.setattr(RecycleEngine, "purge_table", flaky)

        summary = await self.service().run()
        gone = await self.session.get(SysRole, int(str(expired.id)), populate_existing=True)

        assert int(str(summary["failed"])) == 1
        assert int(str(summary["tables"])) == len(recycle_table_specs())
        assert gone is None
        assert len(calls) == len(recycle_table_specs())
