"""发布清单服务（Kiwi 3351）：六条前置校验、清单写入、批次回滚与查询。

口径：
- **发布单元 = 部署单元**，清单是回滚的原子单位；用例一律用**自造部署单元 + 自造作用范围**，
  拓扑行也只造自己的那份（默认拓扑只读）；
- **结构 revision 读面与契约破坏读面按业务端口替身注入**（跨库读 / 外部判定都不在本进程，协议就是
  为注入而设）：替身只回预设值，不碰引擎与会话；
- **清单不可变**：回滚另起一行 `rolled_back`（`rolled_back_from` 指向被回滚清单）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ConfigError, ConflictError, NotFoundError, ParamError
from bms_core.models.platform.release_manifest import (
    RELEASE_STATUS_FAILED,
    RELEASE_STATUS_RELEASED,
    RELEASE_STATUS_ROLLED_BACK,
)
from bms_core.schemas.pagination import BasePageQuery
from bms_platform.domains.platform_registry.dto import ReleaseDomainEntry
from bms_platform.domains.platform_registry.services.release import ReleaseService
from tests_support.audit import RecordingAudit
from tests_support.cases import PlatformDbCase
from tests_support.platform_registry import (
    drop_release_manifest,
    drop_tenant_topology,
    plain_code,
    seed_release_manifest,
    seed_tenant_topology,
)

pytestmark = pytest.mark.kiwi_id(3351)

_DOMAINS = ("notification", "user")


def _page(*, page: int = 1, size: int = 10) -> BasePageQuery:
    """构造页码分页请求。

    Args:
        page: 页码。
        size: 每页条数。

    Returns:
        BasePageQuery: 分页请求。
    """
    return BasePageQuery(page=page, size=size)


class _RevisionReader:
    """结构 revision 读面的记录型实现（业务端口实现，非引擎 / 会话替身）。"""

    def __init__(self, revisions: ConcurrentStableDict[str, str | None] | None = None) -> None:
        """初始化。

        Args:
            revisions: 域 → revision 预设（缺省全部返回统一 revision）。
        """
        self._revisions: ConcurrentStableDict[str, str | None] = (
            revisions if revisions is not None else ConcurrentStableDict()
        )
        self.calls: ConcurrentStableList[str] = ConcurrentStableList()

    async def current(self, domain_key: str) -> str | None:
        """读取某域的结构 revision。

        Args:
            domain_key: 业务域标识。

        Returns:
            str | None: 预设 revision。
        """
        self.calls.add(domain_key)
        return self._revisions.get(domain_key, "rev-1")


class _ReleaseCase(PlatformDbCase):
    """自造部署单元 / 拓扑 / 发布行与收尾清理。"""

    async def setup_layer(self) -> None:
        """前置：派生部署单元与作用范围，造本单元的拓扑行。"""
        await super().setup_layer()
        self.unit_key = plain_code(self.ns.prefix, "u")
        self.tenant_scope = int(self.ns.prefix[2:], 16)
        self._ids: ConcurrentStableList[int] = ConcurrentStableList()
        await seed_tenant_topology(
            self.session,
            tenant_id=self.tenant_scope,
            rows=((domain, self.unit_key) for domain in _DOMAINS),
        )

    async def cleanup_layer(self) -> None:
        """后置：硬删自造发布主从行与拓扑行。"""
        for manifest_id in self._ids:
            await drop_release_manifest(self.session, manifest_id)
        await drop_tenant_topology(self.session, self.tenant_scope)
        await super().cleanup_layer()

    async def seed_release(
        self,
        *,
        version: int = 1,
        status: str = RELEASE_STATUS_RELEASED,
        revisions: ConcurrentStableDict[str, str | None] | None = None,
        contract_version: str = "0.1.0",
    ) -> int:
        """造一次发布（每个自造域一行明细）。

        Args:
            version: 批次号。
            status: 状态。
            revisions: 域 → 结构 revision。
            contract_version: 明细契约版本。

        Returns:
            int: 主表主键。
        """
        mapping: ConcurrentStableDict[str, str | None] = revisions if revisions is not None else ConcurrentStableDict()
        manifest_id = await seed_release_manifest(
            self.session,
            unit_key=self.unit_key,
            tenant_scope=self.tenant_scope,
            version=version,
            status=status,
            domains=tuple((domain, "0.1.0", contract_version, mapping.get(domain, "rev-1")) for domain in _DOMAINS),
        )
        self._ids.add(manifest_id)
        return manifest_id

    def revisions_of(self, suffix: str) -> ConcurrentStableDict[str, str | None]:
        """构造「全部自造域同一 revision」的映射（结构回退判定用）。

        Args:
            suffix: revision 串。

        Returns:
            ConcurrentStableDict[str, str | None]: 域 → revision。
        """
        return ConcurrentStableDict({domain: suffix for domain in _DOMAINS})

    def service(
        self,
        *,
        revisions: object | None = None,
        contract_breaches: object | None = None,
        audit: RecordingAudit | None = None,
    ) -> ReleaseService:
        """构造发布服务（端口按用例注入）。

        Args:
            revisions: 结构 revision 读面。
            contract_breaches: 契约破坏读面。
            audit: 审计捕获器。

        Returns:
            ReleaseService: 服务实例。
        """
        return ReleaseService(
            self.session,
            revisions=revisions,  # type: ignore[arg-type]
            contract_breaches=contract_breaches,  # type: ignore[arg-type]
            audit=audit,
        )


class TestPrecheck(_ReleaseCase):
    """六条前置校验。"""

    async def test_all_checks_pass(self) -> None:
        """六项结论全部通过，明细按域升序派生。"""
        result = await self.service(revisions=_RevisionReader()).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope
        )

        assert result.passed is True
        assert len(list(result.items)) == 6
        assert [entry.domain_key for entry in result.entries] == list(_DOMAINS)
        assert result.manifest_version == 1
        assert result.topology_version == 1

    async def test_requires_revision_port(self) -> None:
        """缺结构 revision 读面即装配错误（跨库读不能由领域服务直连）。"""
        with pytest.raises(ConfigError):
            await self.service().precheck(unit_key=self.unit_key, tenant_scope=self.tenant_scope)

    async def test_unknown_unit_rejected(self) -> None:
        """单元在拓扑里没有承载任何域 10001。"""
        with pytest.raises(ParamError):
            await self.service(revisions=_RevisionReader()).precheck(
                unit_key=f"{self.unit_key}absent", tenant_scope=self.tenant_scope
            )

    async def test_falls_back_to_default_topology(self) -> None:
        """租户无自身拓扑时按默认拓扑校验（只读默认行）。"""
        from bms_core.collaboration.topology import DEFAULT_TOPOLOGY_TENANT
        from bms_platform.domains.platform_registry.repositories.tenant_topology import TenantTopologyRepository

        default_rows = await TenantTopologyRepository(self.session).list_current(DEFAULT_TOPOLOGY_TENANT)
        unit = default_rows[0].unit_key
        absent_tenant = self.tenant_scope + 101

        result = await self.service(revisions=_RevisionReader()).precheck(unit_key=unit, tenant_scope=absent_tenant)

        assert result.passed is True
        assert set(entry.domain_key for entry in result.entries) == {
            row.domain_key for row in default_rows if row.unit_key == unit
        }

    async def test_declared_mismatch_fails_unit_and_version_checks(self) -> None:
        """声明多出域 + 版本不一致：单元完整与三方一致两项都不通过。"""
        declared = ConcurrentStableList(
            (
                ReleaseDomainEntry(
                    domain_key="notification",
                    service_key="",
                    service_version="9.9.9",
                    contract_version="9.9.9",
                    schema_revision="rev-other",
                ),
                ReleaseDomainEntry(
                    domain_key="absent-domain",
                    service_key="",
                    service_version="0.1.0",
                    contract_version="0.1.0",
                ),
            )
        )

        result = await self.service(revisions=_RevisionReader()).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope, declared=declared
        )
        failed = {item.key for item in result.failures()}

        assert result.passed is False
        assert {"unit_complete", "version_consistent"} <= failed

    async def test_topology_version_mismatch_fails(self) -> None:
        """绑定的拓扑版本与库中当前版本不一致即不通过。"""
        result = await self.service(revisions=_RevisionReader()).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope, topology_version=99
        )
        failed = {item.key for item in result.failures()}

        assert failed == {"topology_current"}

    async def test_declared_matching_unit_domains_passes(self) -> None:
        """声明域集与单元域集一致（不多不少）时单元完整校验通过。"""
        baseline = await self.service(revisions=_RevisionReader()).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope
        )
        declared = ConcurrentStableList(ReleaseDomainEntry(**entry.__dict__) for entry in baseline.entries)

        result = await self.service(revisions=_RevisionReader()).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope, declared=declared
        )

        assert result.passed is True
        assert any("与拓扑一致" in item.detail for item in result.items)

    async def test_declared_missing_domain_only(self) -> None:
        """声明缺一个域（没有多余域）：单元完整校验判失败并列出缺失域。"""
        baseline = await self.service(revisions=_RevisionReader()).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope
        )
        declared = ConcurrentStableList((ReleaseDomainEntry(**baseline.entries[0].__dict__),))

        result = await self.service(revisions=_RevisionReader()).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope, declared=declared
        )
        failed = {item.key: item.detail for item in result.failures()}

        assert set(failed) == {"unit_complete"}
        assert "清单缺少域" in failed["unit_complete"]

    async def test_declared_extra_domain_only(self) -> None:
        """声明多出一个域（没有缺失域）：单元完整校验判失败并列出多余域。"""
        baseline = await self.service(revisions=_RevisionReader()).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope
        )
        extra = ReleaseDomainEntry(domain_key="role", service_key="", service_version="", contract_version="")
        declared = ConcurrentStableList((*[ReleaseDomainEntry(**entry.__dict__) for entry in baseline.entries], extra))

        result = await self.service(revisions=_RevisionReader()).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope, declared=declared
        )
        failed = {item.key: item.detail for item in result.failures()}

        assert set(failed) == {"unit_complete"}
        assert "清单多出域" in failed["unit_complete"]

    async def test_declared_single_field_mismatches_listed(self) -> None:
        """服务版本 / 契约版本 / 结构 revision 三处单字段不一致各自列出（互不吞并）。"""
        base = {"domain_key": "notification", "service_key": ""}
        variants = (
            ReleaseDomainEntry(**base, service_version="9.9.9", contract_version="0.1.0", schema_revision="rev-1"),
            ReleaseDomainEntry(**base, service_version="0.1.0", contract_version="9.9.9", schema_revision="rev-1"),
            ReleaseDomainEntry(**base, service_version="0.1.0", contract_version="0.1.0", schema_revision="rev-other"),
        )

        details: ConcurrentStableList[str] = ConcurrentStableList()
        for variant in variants:
            result = await self.service(revisions=_RevisionReader()).precheck(
                unit_key=self.unit_key,
                tenant_scope=self.tenant_scope,
                declared=ConcurrentStableList(
                    (
                        variant,
                        ReleaseDomainEntry(
                            domain_key="user", service_key="", service_version="0.1.0", contract_version="0.1.0"
                        ),
                    )
                ),
            )
            details.append(next(item.detail for item in result.failures() if item.key == "version_consistent"))

        assert "服务版本" in details[0]
        assert "契约版本" in details[1]
        assert "结构 revision" in details[2]

    async def test_manifest_version_must_beat_current_max(self) -> None:
        """批次号必须大于当前最大值（不允许回退 / 重复）。"""
        await self.seed_release(version=3)

        result = await self.service(revisions=_RevisionReader()).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope, manifest_version=3
        )
        failed = {item.key for item in result.failures()}

        assert failed == {"manifest_version_monotonic"}

    async def test_contract_breach_blocks_then_allow_breaking_passes(self) -> None:
        """契约破坏性变更默认拒绝，显式放行后通过（并注明已放行）。"""
        await self.seed_release(version=1)

        async def _breaches(service_key: str) -> ConcurrentStableList[str]:
            """记录型契约破坏读面：每个服务都报一条破坏。"""
            return ConcurrentStableList((f"breaking:{service_key}",))

        blocked = await self.service(revisions=_RevisionReader(), contract_breaches=_breaches).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope
        )
        allowed = await self.service(revisions=_RevisionReader(), contract_breaches=_breaches).precheck(
            unit_key=self.unit_key,
            tenant_scope=self.tenant_scope,
            allow_breaking=True,
        )

        assert {item.key for item in blocked.failures()} == {"contract_compatible"}
        assert allowed.passed is True
        assert any("已显式放行" in item.detail for item in allowed.items)

    async def test_structure_not_ready_blocks(self) -> None:
        """结构记录表未初始化（该域有表集但 revision 为空）即不通过。"""
        from bms_core.db.migration import domain_series

        with_tables = next(
            (domain for domain in _DOMAINS if any(series.tables for series in domain_series(domain))),
            None,
        )
        assert with_tables is not None, "自造单元的两个域都没有表集，无法构造结构未就绪分支"
        revisions = _RevisionReader(ConcurrentStableDict({with_tables: None}))

        result = await self.service(revisions=revisions).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope
        )

        assert {item.key for item in result.failures()} == {"structure_ready"}

    async def test_contract_skips_domain_absent_from_previous(self) -> None:
        """上一版没有某个域的记录时跳过该域（不回退为失败，也不臆造基线）。"""
        first = await seed_release_manifest(
            self.session,
            unit_key=self.unit_key,
            tenant_scope=self.tenant_scope,
            version=1,
            domains=(("notification", "0.1.0", "0.1.0", "rev-1"),),
        )
        self._ids.add(first)

        result = await self.service(revisions=_RevisionReader()).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope
        )

        assert result.passed is True

    async def test_contract_empty_previous_version_has_no_major(self) -> None:
        """上一版契约版本为空串：主版本取空（与当前 0.x 不等）即判破坏。"""
        await self.seed_release(version=1, contract_version="")

        result = await self.service(revisions=_RevisionReader()).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope
        )

        assert {item.key for item in result.failures()} == {"contract_compatible"}

    async def test_contract_reader_returning_empty_means_compatible(self) -> None:
        """破坏性变更读面回空清单即视为兼容（跳过该域、不累加问题）。"""
        await self.seed_release(version=1)

        async def _no_breach(service_key: str) -> ConcurrentStableList[str]:
            """记录型契约破坏读面：恒回空清单。"""
            del service_key
            return ConcurrentStableList()

        result = await self.service(revisions=_RevisionReader(), contract_breaches=_no_breach).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope
        )

        assert result.passed is True

    async def test_contract_major_change_detected_without_reader(self) -> None:
        """未注入破坏读面时按契约主版本判定（上一版 9.x 与当前 0.x 不同）。"""
        await self.seed_release(version=1, contract_version="9.9.9")

        result = await self.service(revisions=_RevisionReader()).precheck(
            unit_key=self.unit_key, tenant_scope=self.tenant_scope
        )

        assert result.passed is False
        assert {item.key for item in result.failures()}


class TestRecord(_ReleaseCase):
    """清单写入与失败留痕。"""

    async def test_record_writes_manifest_and_domains(self) -> None:
        """校验通过后写主表 + 明细（同事务），快照回带明细与审计一条。"""
        audit = RecordingAudit()

        snapshot = await self.service(revisions=_RevisionReader(), audit=audit).record(
            unit_key=self.unit_key,
            tenant_scope=self.tenant_scope,
            note="探针发布",
            actor=1001,
        )
        self._ids.add(snapshot.id)

        assert snapshot.status == RELEASE_STATUS_RELEASED
        assert snapshot.manifest_version == 1
        assert [entry.domain_key for entry in snapshot.domains] == list(_DOMAINS)
        assert snapshot.note == "探针发布"
        assert len(list(audit.events)) == 1

    async def test_record_rejects_when_precheck_fails(self) -> None:
        """前置校验未通过即拒绝写入（逐项原因聚合在消息里）。"""
        declared = ConcurrentStableList(
            (
                ReleaseDomainEntry(
                    domain_key="notification",
                    service_key="",
                    service_version="9.9.9",
                    contract_version="9.9.9",
                ),
            )
        )

        with pytest.raises(ConflictError) as excinfo:
            await self.service(revisions=_RevisionReader()).record(
                unit_key=self.unit_key,
                tenant_scope=self.tenant_scope,
                declared=declared,
            )

        assert "发布被拒绝" in str(excinfo.value)

    async def test_record_failure_writes_header_only(self) -> None:
        """执行阶段失败只写主表（无明细），批次号为当前最大值 + 1。"""
        await self.seed_release(version=2)

        snapshot = await self.service().record_failure(
            unit_key=self.unit_key,
            tenant_scope=self.tenant_scope,
            topology_version=1,
            note="部署中断",
        )
        self._ids.add(snapshot.id)

        assert snapshot.status == RELEASE_STATUS_FAILED
        assert snapshot.manifest_version == 3
        assert list(snapshot.domains) == []
        assert snapshot.note == "部署中断"


class TestRollbackPlan(_ReleaseCase):
    """回滚计划（不写库）。"""

    async def test_plan_between_two_releases(self) -> None:
        """默认取「最近一次成功发布」与它的上一版，逐域列出回退步骤。"""
        await self.seed_release(version=1, revisions=self.revisions_of("rev-1"))
        await self.seed_release(version=2, revisions=self.revisions_of("rev-2"))

        plan = await self.service().plan_rollback(unit_key=self.unit_key, tenant_scope=self.tenant_scope)

        assert plan.source.manifest_version == 2
        assert plan.target.manifest_version == 1
        assert [step.domain_key for step in plan.steps] == list(_DOMAINS)
        assert plan.requires_confirmation is True
        assert plan.executable is True

    async def test_plan_without_revision_change_needs_no_confirmation(self) -> None:
        """两版结构 revision 相同即无需人工确认。"""
        await self.seed_release(version=1)
        await self.seed_release(version=2)

        plan = await self.service().plan_rollback(unit_key=self.unit_key, tenant_scope=self.tenant_scope)

        assert plan.requires_confirmation is False

    async def test_plan_blocked_when_target_lacks_domain(self) -> None:
        """目标发布缺某域记录即阻断（不可逐域回退）。"""
        first = await seed_release_manifest(
            self.session,
            unit_key=self.unit_key,
            tenant_scope=self.tenant_scope,
            version=1,
            domains=(("notification", "0.1.0", "0.1.0", "rev-1"),),
        )
        self._ids.add(first)
        await self.seed_release(version=2)

        plan = await self.service().plan_rollback(unit_key=self.unit_key, tenant_scope=self.tenant_scope)

        assert plan.executable is False
        assert len(list(plan.blocked_reasons)) == 1
        assert [step.domain_key for step in plan.steps] == ["notification"]

    async def test_plan_requires_successful_source(self) -> None:
        """没有可回滚的成功发布即 10002。"""
        with pytest.raises(NotFoundError):
            await self.service().plan_rollback(unit_key=self.unit_key, tenant_scope=self.tenant_scope)

    async def test_plan_requires_earlier_release(self) -> None:
        """只有一次成功发布时没有回退目标（10002）。"""
        await self.seed_release(version=1)

        with pytest.raises(NotFoundError) as excinfo:
            await self.service().plan_rollback(unit_key=self.unit_key, tenant_scope=self.tenant_scope)

        assert "无法回滚" in str(excinfo.value)

    async def test_plan_rejects_target_not_earlier(self) -> None:
        """目标批次不早于当前发布即 10001。"""
        await self.seed_release(version=1)
        await self.seed_release(version=2)

        with pytest.raises(ParamError):
            await self.service().plan_rollback(unit_key=self.unit_key, tenant_scope=self.tenant_scope, target_version=2)

    async def test_plan_rejects_failed_source_version(self) -> None:
        """指定批次指向失败行即视为不存在（10002）。"""
        await self.seed_release(version=1, status=RELEASE_STATUS_FAILED)

        with pytest.raises(NotFoundError):
            await self.service().plan_rollback(unit_key=self.unit_key, tenant_scope=self.tenant_scope, source_version=1)


class TestRollback(_ReleaseCase):
    """批次回滚执行（新增 rolled_back 行，不改原行）。"""

    async def test_rollback_requires_confirmation_for_structure_change(self) -> None:
        """涉及结构回退未确认即拒绝（默认不自动回退）。"""
        await self.seed_release(version=1, revisions=self.revisions_of("rev-1"))
        await self.seed_release(version=2, revisions=self.revisions_of("rev-2"))

        with pytest.raises(ConflictError):
            await self.service().rollback(unit_key=self.unit_key, tenant_scope=self.tenant_scope)

    async def test_rollback_confirmed_creates_rolled_back_row(self) -> None:
        """确认后新增一行 `rolled_back`，明细取目标版本内容。"""
        await self.seed_release(version=1, revisions=self.revisions_of("rev-1"))
        source_id = await self.seed_release(version=2, revisions=self.revisions_of("rev-2"))

        snapshot = await self.service().rollback(
            unit_key=self.unit_key,
            tenant_scope=self.tenant_scope,
            confirmed=True,
            note="线上异常回退",
            actor=1001,
        )
        self._ids.add(snapshot.id)

        assert snapshot.status == RELEASE_STATUS_ROLLED_BACK
        assert snapshot.manifest_version == 3
        assert snapshot.rolled_back_from == source_id
        assert all(entry.schema_revision == "rev-1" for entry in snapshot.domains)

    async def test_rollback_without_structure_change_needs_no_confirmation(self) -> None:
        """结构 revision 未变时无需确认即可回滚。"""
        await self.seed_release(version=1)
        await self.seed_release(version=2)

        snapshot = await self.service().rollback(unit_key=self.unit_key, tenant_scope=self.tenant_scope)
        self._ids.add(snapshot.id)

        assert snapshot.status == RELEASE_STATUS_ROLLED_BACK

    async def test_rollback_blocked_plan_rejected(self) -> None:
        """计划有阻断原因即拒绝执行。"""
        first = await seed_release_manifest(
            self.session,
            unit_key=self.unit_key,
            tenant_scope=self.tenant_scope,
            version=1,
            domains=(("notification", "0.1.0", "0.1.0", "rev-1"),),
        )
        self._ids.add(first)
        await self.seed_release(version=2)

        with pytest.raises(ConflictError) as excinfo:
            await self.service().rollback(unit_key=self.unit_key, tenant_scope=self.tenant_scope, confirmed=True)

        assert "阻断" in str(excinfo.value)


class TestQueries(_ReleaseCase):
    """查询（最近 / 按主键 / 分页）。"""

    async def test_recent_returns_desc_snapshots(self) -> None:
        """最近若干次按批次号降序，带明细。"""
        await self.seed_release(version=1)
        await self.seed_release(version=2)

        snapshots = await self.service().recent(self.unit_key, self.tenant_scope, limit=5)

        assert [snapshot.manifest_version for snapshot in snapshots] == [2, 1]
        assert all(snapshot.domains for snapshot in snapshots)

    async def test_get_hit_and_miss(self) -> None:
        """按主键取快照；不存在 10002。"""
        manifest_id = await self.seed_release(version=1)

        snapshot = await self.service().get(manifest_id)

        assert snapshot.id == manifest_id
        assert snapshot.unit_key == self.unit_key

        with pytest.raises(NotFoundError):
            await self.service().get(9000000000000000001)

    async def test_page_filters(self) -> None:
        """分页按单元 + 作用范围筛选，行数与总数一致。"""
        await self.seed_release(version=1)
        await self.seed_release(version=2)

        rows, total = await self.service().page(_page(), unit_key=self.unit_key, tenant_scope=self.tenant_scope)

        assert total == 2
        assert [row.manifest_version for row in rows] == [1, 2]
