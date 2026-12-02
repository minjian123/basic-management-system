"""能力分配授权服务（Kiwi 3347）：声明同步、人工授予 / 撤销、派生视图与指标。

口径：
- **两层来源**：产品声明的 `default_consumers` 是基线（`source=declared`），人工授予 / 撤销是覆盖
  （`source=manual`）——人工介入过的记录，声明装载不再改动；
- **撤销不删行**：只切 `status` + `revoked_at`；
- **派生刷新**：每次变更后清授权视图快照并刷新有效授权数指标。

并行口径：**只有本文件的一条用例真跑声明同步**（其余用例都不调它）——同步会按「声明全集」撤销
未声明的声明行，多个 worker 同时同步会互相踩掉对方的自造声明行。自造行一律用 `manual` 来源。
人工授予的能力必须在能力目录里登记，故被授予组合临时追加一条自造能力声明（`extra_declaration`）。
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta

import pytest

from bms_core.collaboration.grant import METRIC_CAPABILITY_GRANT_ACTIVE, grant_view_key
from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import ConfigError, NotFoundError, ParamError
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.models.platform.capability_grant import (
    GRANT_NOTE_DECLARED,
    GRANT_NOTE_REMOVED,
    GRANT_SOURCE_DECLARED,
    GRANT_SOURCE_MANUAL,
    GRANT_STATUS_DISABLED,
    GRANT_STATUS_ENABLED,
)
from bms_core.schemas.pagination import BasePageQuery
from bms_core.services.module_registry import CollaborationRecord
from bms_platform.domains.platform_registry.repositories.capability_grant import CapabilityGrantRepository
from bms_platform.domains.platform_registry.services.capability_grant import CapabilityGrantService
from tests_support.audit import RecordingAudit
from tests_support.cases import PlatformDbCase
from tests_support.metrics import RecordingMetrics
from tests_support.platform_registry import (
    DeclarationKeys,
    declaration_keys,
    drop_capability_grant,
    drop_capability_grant_pair,
    extra_declaration,
    plain_code,
    preserved_grant_views,
    seed_capability_grant,
    seed_probe_collaboration,
)

pytestmark = pytest.mark.kiwi_id(3347)

_API_CONSUMER = "platform"
"""人工授予用的**已登记**消费方（服务键；能力由自造声明临时补进目录）。"""


def _page(*, page: int = 1, size: int = 10) -> BasePageQuery:
    """构造页码分页请求。

    Args:
        page: 页码。
        size: 每页条数。

    Returns:
        BasePageQuery: 分页请求。
    """
    return BasePageQuery(page=page, size=size)


class _GrantServiceCase(PlatformDbCase):
    """自造能力 / 组合、视图保存-恢复与收尾清理。"""

    async def setup_layer(self) -> None:
        """前置：派生自造标识，保存授权视图全局基线。"""
        await super().setup_layer()
        prefix = self.ns.prefix
        self.keys: DeclarationKeys = declaration_keys(prefix)
        self.capability = self.keys.capability
        self.restore_capability = plain_code(prefix, "rcap")
        self.restore_consumer = plain_code(prefix, "rcons")
        self.revoke_capability = plain_code(prefix, "vcap")
        self.revoke_consumer = plain_code(prefix, "vcons")
        self.restore_pair_second = (plain_code(prefix, "rcap2"), plain_code(prefix, "rcons2"))
        self.revoke_pair_second = (plain_code(prefix, "vcap2"), plain_code(prefix, "vcons2"))
        self.warn_pair = (plain_code(prefix, "wcap"), plain_code(prefix, "wcons"))
        self._ids: ConcurrentStableList[int] = ConcurrentStableList()
        self._views: AbstractContextManager[None] = preserved_grant_views()
        self._views.__enter__()

    async def cleanup_layer(self) -> None:
        """后置：硬删自造行、恢复授权视图全局。"""
        for row_id in self._ids:
            await drop_capability_grant(self.session, row_id)
        for capability, consumer in (
            (self.capability, _API_CONSUMER),
            # 声明同步按「声明的默认消费方」新建的那一条（`seed_probe_collaboration` 的默认消费方）。
            (self.keys.capability, self.keys.service_key),
            (self.restore_capability, self.restore_consumer),
            (self.revoke_capability, self.revoke_consumer),
            self.restore_pair_second,
            self.revoke_pair_second,
            self.warn_pair,
        ):
            await drop_capability_grant_pair(self.session, capability=capability, consumer=consumer)
        self._views.__exit__(None, None, None)
        await super().cleanup_layer()

    def declare(self) -> AbstractContextManager[None]:
        """把自造能力临时追加进能力目录（授予校验的判据）。

        Returns:
            AbstractContextManager[None]: 目录追加-回滚上下文。
        """
        return extra_declaration(seed_probe_collaboration(self.keys))

    def service(
        self, *, audit: RecordingAudit | None = None, metrics: RecordingMetrics | None = None
    ) -> CapabilityGrantService:
        """当前会话的授权服务（写路径带工作单元）。

        Args:
            audit: 审计捕获器。
            metrics: 指标器。

        Returns:
            CapabilityGrantService: 服务实例。
        """
        return CapabilityGrantService(
            self.session,
            audit=audit,
            metrics=metrics,
            uow=DbUnitOfWork(self.session),
        )

    async def seed(
        self,
        *,
        capability: str,
        consumer: str,
        status: str = GRANT_STATUS_ENABLED,
        source: str = GRANT_SOURCE_MANUAL,
        note: str | None = None,
    ) -> int:
        """造一条授权并登记收尾清理。

        Args:
            capability: 能力名。
            consumer: 消费方键。
            status: 状态。
            source: 来源。
            note: 说明。

        Returns:
            int: 记录主键。
        """
        row_id = await seed_capability_grant(
            self.session,
            capability_name=capability,
            consumer_key=consumer,
            status=status,
            source=source,
            note=note,
        )
        self._ids.add(row_id)
        return row_id


class TestGrant(_GrantServiceCase):
    """人工授予（幂等 UPSERT 与四类校验）。"""

    async def test_creates_manual_record(self) -> None:
        """新建：来源 manual、状态 enabled、理由回带。"""
        with self.declare():
            row = await self.service().grant(
                capability_name=self.capability,
                consumer_key=_API_CONSUMER,
                note="排障授权",
                actor=1001,
            )
        self._ids.add(int(row.id))

        assert row.source == GRANT_SOURCE_MANUAL
        assert row.status == GRANT_STATUS_ENABLED
        assert row.note == "排障授权"

    async def test_second_grant_updates_same_row(self) -> None:
        """同组合再次授予改同一行（主键不变、理由覆盖）。"""
        with self.declare():
            first = await self.service().grant(capability_name=self.capability, consumer_key=_API_CONSUMER, note="首次")
            self._ids.add(int(first.id))
            second = await self.service().grant(
                capability_name=self.capability,
                consumer_key=_API_CONSUMER,
                note="再次",
            )

        assert int(second.id) == int(first.id)
        assert second.note == "再次"

    async def test_validation_rejects(self) -> None:
        """能力未登记 / 消费方未登记 / 有效期已过 / 临时授权缺理由一律 10001。"""
        service = self.service()
        expired = datetime.now(UTC) - timedelta(minutes=1)
        future = datetime.now(UTC) + timedelta(hours=1)

        with pytest.raises(ParamError):
            await service.grant(capability_name=f"absent-{self.ns.prefix}", consumer_key=_API_CONSUMER)
        with self.declare():
            with pytest.raises(ParamError):
                await service.grant(capability_name=self.capability, consumer_key=f"absent-{self.ns.prefix}")
            with pytest.raises(ParamError):
                await service.grant(
                    capability_name=self.capability,
                    consumer_key=_API_CONSUMER,
                    expire_at=expired,
                    note="过期",
                )
            with pytest.raises(ParamError):
                await service.grant(
                    capability_name=self.capability,
                    consumer_key=_API_CONSUMER,
                    expire_at=future,
                )

    async def test_temporary_grant_with_note_accepted(self) -> None:
        """临时授权（有效期 + 理由成对）可授予；视图读回时补 UTC 时区（库列是 naive）。"""
        future = datetime.now(UTC) + timedelta(hours=1)
        with self.declare():
            row = await self.service().grant(
                capability_name=self.capability,
                consumer_key=_API_CONSUMER,
                expire_at=future,
                note="临时排障",
            )
            self._ids.add(int(row.id))
            grants = await self.service().view(consumer=_API_CONSUMER)

        assert row.expire_at is not None
        mine = next(grant for grant in grants if grant.capability_name == self.capability)
        assert mine.expire_at is not None
        assert mine.expire_at.tzinfo is not None


class TestRevoke(_GrantServiceCase):
    """撤销（软撤销 + 幂等）。"""

    async def test_revoke_disables_and_marks_manual(self) -> None:
        """首次撤销置 disabled、来源切 manual、记撤销时间。"""
        row_id = await self.seed(capability=self.capability, consumer=_API_CONSUMER, source=GRANT_SOURCE_DECLARED)

        row = await self.service().revoke(row_id, actor=1001)

        assert row.status == GRANT_STATUS_DISABLED
        assert row.source == GRANT_SOURCE_MANUAL
        assert row.revoked_at is not None

    async def test_revoke_twice_is_idempotent_without_audit(self) -> None:
        """重复撤销不再记审计（状态未变）。"""
        row_id = await self.seed(capability=self.capability, consumer=_API_CONSUMER)
        await self.service().revoke(row_id)
        audit = RecordingAudit()

        row = await self.service(audit=audit).revoke(row_id)

        assert row.status == GRANT_STATUS_DISABLED
        assert list(audit.events) == []

    async def test_revoke_unknown_raises(self) -> None:
        """记录不存在 10002。"""
        with pytest.raises(NotFoundError):
            await self.service().revoke(9000000000000000001)

    async def test_write_path_requires_uow(self) -> None:
        """写路径缺工作单元即装配错误（不允许无事务直写）。"""
        service = CapabilityGrantService(self.session)
        with self.declare(), pytest.raises(ConfigError):
            await service.grant(capability_name=self.capability, consumer_key=_API_CONSUMER)


class TestPageAndView(_GrantServiceCase):
    """分页与二选一视图。"""

    async def test_page_filters(self) -> None:
        """按能力 + 消费方筛选收敛到自造行。"""
        await self.seed(capability=self.capability, consumer=_API_CONSUMER)

        rows, total = await self.service().page(
            _page(),
            capability_name=self.capability,
            consumer_key=_API_CONSUMER,
        )

        assert total == 1
        assert [row.consumer_key for row in rows] == [_API_CONSUMER]

    async def test_view_by_consumer(self) -> None:
        """出站维：按消费方取启用记录（含已过期行，有效性由调用方判定）。"""
        await self.seed(capability=self.capability, consumer=_API_CONSUMER)

        grants = await self.service().view(consumer=_API_CONSUMER)

        assert self.capability in [grant.capability_name for grant in grants]

    async def test_view_by_provider(self) -> None:
        """入站维：按提供方业务域展开成能力清单后取启用记录。"""
        await self.seed(capability=self.capability, consumer=_API_CONSUMER)
        with self.declare():
            grants = await self.service().view(provider="notification")

        assert self.capability in [grant.capability_name for grant in grants]

    async def test_view_requires_exactly_one_dimension(self) -> None:
        """两个维度都缺 / 都给出 10001。"""
        service = self.service()

        with pytest.raises(ParamError):
            await service.view()
        with pytest.raises(ParamError):
            await service.view(provider="notification", consumer=_API_CONSUMER)

    async def test_views_all_without_consumer_dimension(self) -> None:
        """只预热提供方维（消费方为空）：不产出 `consumer:` 键（产品进程只用提供方维）。"""
        await self.seed(capability=self.capability, consumer=_API_CONSUMER)
        with self.declare():
            views = await self.service().views_all(providers=ConcurrentStableList(("notification",)))

        assert grant_view_key(provider="notification") in views
        assert not [key for key in views if key.startswith("consumer:")]

    async def test_views_all_groups_by_dimension(self) -> None:
        """批量预热：一次查询后按「提供方域 / 消费方」两个维度分组。"""
        await self.seed(capability=self.capability, consumer=_API_CONSUMER)
        with self.declare():
            views = await self.service().views_all(
                providers=ConcurrentStableList(("notification",)), consumer=_API_CONSUMER
            )

        provider_view = views[grant_view_key(provider="notification")]
        consumer_view = views[grant_view_key(consumer=_API_CONSUMER)]

        assert self.capability in [grant.capability_name for grant in provider_view]
        assert self.capability in [grant.capability_name for grant in consumer_view]


class TestSideEffects(_GrantServiceCase):
    """指标与审计。"""

    async def test_grant_refreshes_active_gauge(self) -> None:
        """授予后按能力刷新有效授权数（gauge 带 capability 标签）。"""
        metrics = RecordingMetrics()
        with self.declare():
            row = await self.service(metrics=metrics).grant(
                capability_name=self.capability,
                consumer_key=_API_CONSUMER,
            )
        self._ids.add(int(row.id))

        recorded = [
            (name, value) for name, value, _labels in metrics.gauges_labeled if name == METRIC_CAPABILITY_GRANT_ACTIVE
        ]
        assert recorded
        assert all(value >= 1.0 for _name, value in recorded)

    async def test_grant_records_single_audit(self) -> None:
        """授予记一条字段级审计（status 由无到启用）。"""
        audit = RecordingAudit()
        with self.declare():
            row = await self.service(audit=audit).grant(
                capability_name=self.capability,
                consumer_key=_API_CONSUMER,
                actor=1001,
            )
        self._ids.add(int(row.id))

        assert len(list(audit.events)) == 1
        table, _model_id, changes = audit.events[0]
        assert table == "sys_capability_grant"
        assert [(change.old, change.new) for change in changes] == [(None, GRANT_STATUS_ENABLED)]


class TestSyncDeclared(_GrantServiceCase):
    """声明同步（本文件唯一真跑同步的用例）。"""

    async def test_sync_creates_restores_warns_and_revokes(self) -> None:
        """四类差异一次收敛：声明新增、声明回归恢复、人工覆盖警示、声明移除撤销。

        每组都放两条：`plan_grant_sync` 的输出是清单，一条只能证明清单非空，两条才走完整条循环
        （同时覆盖「同一类多条」的循环回边）。
        """
        for capability, consumer in (
            (self.restore_capability, self.restore_consumer),
            self.restore_pair_second,
        ):
            await self.seed(
                capability=capability,
                consumer=consumer,
                status=GRANT_STATUS_DISABLED,
                source=GRANT_SOURCE_DECLARED,
                note="历史停用",
            )
        for capability, consumer in (
            (self.revoke_capability, self.revoke_consumer),
            self.revoke_pair_second,
        ):
            await self.seed(
                capability=capability,
                consumer=consumer,
                status=GRANT_STATUS_ENABLED,
                source=GRANT_SOURCE_DECLARED,
                note=GRANT_NOTE_DECLARED,
            )
        # 人工覆盖警示：声明仍在，但库里是人工停用（声明装载不重新打开）
        await self.seed(
            capability=self.warn_pair[0],
            consumer=self.warn_pair[1],
            status=GRANT_STATUS_DISABLED,
            source=GRANT_SOURCE_MANUAL,
            note="人工撤销",
        )
        declare_records: ConcurrentStableList[CollaborationRecord] = ConcurrentStableList()
        for capability, consumer in (
            (self.restore_capability, self.restore_consumer),
            self.restore_pair_second,
            self.warn_pair,
        ):
            declare_records.add(
                CollaborationRecord(
                    name=capability,
                    domain="notification",
                    kind="read",
                    contract_version="0.1.0",
                    path="/probe",
                    product_key=self.keys.product_key,
                    default_consumers=ConcurrentStableFrozenList((consumer,)),
                    status="enabled",
                )
            )
        with (
            self.declare(),
            extra_declaration(declare_records[0]),
            extra_declaration(declare_records[1]),
            extra_declaration(declare_records[2]),
        ):
            report = await self.service().sync_declared()
            repo = CapabilityGrantRepository(self.session)
            created = await repo.get_by_pair(self.keys.capability, self.keys.service_key)
            created_status = None if created is None else created.status
            restored_one = await repo.get_by_pair(self.restore_capability, self.restore_consumer)
            restored_two = await repo.get_by_pair(*self.restore_pair_second)
            revoked_one = await repo.get_by_pair(self.revoke_capability, self.revoke_consumer)
            revoked_two = await repo.get_by_pair(*self.revoke_pair_second)
            warn_row = await repo.get_by_pair(*self.warn_pair)

        assert report.created >= 1
        assert created is not None
        assert created_status == GRANT_STATUS_ENABLED
        assert restored_one is not None and restored_one.status == GRANT_STATUS_ENABLED
        assert restored_two is not None and restored_two.status == GRANT_STATUS_ENABLED
        assert revoked_one is not None and revoked_one.note == GRANT_NOTE_REMOVED
        assert revoked_two is not None and revoked_two.status == GRANT_STATUS_DISABLED
        assert warn_row is not None and warn_row.status == GRANT_STATUS_DISABLED, "人工撤销优先"
        assert report.revoked >= 2
        assert any("人工" in message for message in report.warnings)

    async def test_declared_plan_is_read_only_shape(self) -> None:
        """只读比对返回差异计划（不写库、不开写事务）。"""
        plan = await self.service().declared_plan()

        assert plan.creates is not None
        assert plan.warnings is not None
