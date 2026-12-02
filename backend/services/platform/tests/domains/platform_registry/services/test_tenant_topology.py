"""租户拓扑服务（Kiwi 3354）：整批替换、七类校验、默认拓扑自举、快照装载与导出。

口径：
- 用例一律用**自造租户**（命名空间派生），默认拓扑 `tenant_id=0` 是全局单行，**绝不真写**；
- `ensure_default` 的三条写分支（无版本自举 / 缺域补版 / 历史域剔除）用**仓库方法替换**驱动：
  只有 `replace` 被换成记录型返回，故「校验 + 合并 + 定价 + 快照」都真跑，但不落默认拓扑行；
- 写入即登记进程内快照 → 用例前后保存-恢复拓扑全局。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import pytest

from bms_core.collaboration.topology import (
    DEFAULT_TOPOLOGY_TENANT,
    TOPOLOGY_ENTRY_ENABLED,
    topology_snapshot,
    topology_state,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import CatalogError, ConflictError, NotFoundError, ParamError
from bms_core.models.platform.tenant_topology import SysTenantTopology
from bms_core.schemas.pagination import BasePageQuery
from bms_core.services.module_registry import domain_service_view
from bms_platform.domains.platform_registry.repositories.tenant_topology import TenantTopologyRepository
from bms_platform.domains.platform_registry.services import tenant_topology as module
from bms_platform.domains.platform_registry.services.tenant_topology import TenantTopologyService, TopologyRow
from tests_support.audit import RecordingAudit
from tests_support.cases import PlatformDbCase
from tests_support.platform_registry import (
    drop_tenant_topology,
    preserved_topology_state,
    seed_tenant_topology,
)

pytestmark = pytest.mark.kiwi_id(3354)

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


def _row_of(tenant_id: int, domain_key: str, version: int) -> SysTenantTopology:
    """构造一条内存拓扑行（仓库替身返回用，不落库）。

    Args:
        tenant_id: 租户主键。
        domain_key: 业务域标识。
        version: 拓扑版本。

    Returns:
        SysTenantTopology: 内存行。
    """
    return SysTenantTopology(
        mid=tenant_id,
        domain_key=domain_key,
        unit_key="unit-a",
        topology_version=version,
        status="enabled",
        note=None,
    )


class _TopologyServiceCase(PlatformDbCase):
    """自造租户、拓扑全局保存-恢复与收尾清理。"""

    async def setup_layer(self) -> None:
        """前置：派生自造租户与部署单元，保存拓扑全局基线。"""
        await super().setup_layer()
        self.tenant_id = int(self.ns.prefix[2:], 16)
        self.unit_key = f"u{self.ns.prefix}"
        self._state = preserved_topology_state()
        self._state.__enter__()

    async def cleanup_layer(self) -> None:
        """后置：硬删自造租户全部拓扑行、恢复拓扑全局。"""
        await drop_tenant_topology(self.session, self.tenant_id)
        self._state.__exit__(None, None, None)
        await super().cleanup_layer()

    async def seed(self, *, version: int = 1, unit_key: str | None = None) -> int:
        """造一个版本的拓扑行。

        Args:
            version: 版本号。
            unit_key: 部署单元（缺省取本用例独占单元）。

        Returns:
            int: 写入行数。
        """
        unit = self.unit_key if unit_key is None else unit_key
        return await seed_tenant_topology(
            self.session,
            tenant_id=self.tenant_id,
            rows=((domain, unit) for domain in _DOMAINS),
            version=version,
        )

    def service(self, *, audit: RecordingAudit | None = None) -> TenantTopologyService:
        """当前会话的拓扑服务。

        Args:
            audit: 审计捕获器。

        Returns:
            TenantTopologyService: 服务实例。
        """
        return TenantTopologyService(self.session, audit=audit)

    def rows_of(self, *domains: str) -> ConcurrentStableList[TopologyRow]:
        """构造整批待写入行。

        Args:
            *domains: 业务域序列。

        Returns:
            ConcurrentStableList[TopologyRow]: 待写入行。
        """
        return ConcurrentStableList(TopologyRow(domain_key=domain, unit_key=self.unit_key) for domain in domains)


class TestPageAndExport(_TopologyServiceCase):
    """分页与导出。"""

    async def test_page_filters_by_tenant(self) -> None:
        """按租户筛选收敛到自造行。"""
        await self.seed()

        rows, total = await self.service().page(_page(), tenant_id=self.tenant_id)

        assert total == len(_DOMAINS)
        assert {row.mid for row in rows} == {self.tenant_id}

    async def test_export_returns_own_version(self) -> None:
        """有自身拓扑时导出自己的版本与行。"""
        await self.seed(version=2)

        version, rows = await self.service().export(self.tenant_id)

        assert version == 2
        assert [row.domain_key for row in rows] == list(_DOMAINS)

    async def test_export_falls_back_to_default_topology(self) -> None:
        """无自身拓扑时回退默认拓扑（只读默认行）。"""
        version, rows = await self.service().export(self.tenant_id)

        assert version >= 1
        assert rows
        assert all(row.mid == DEFAULT_TOPOLOGY_TENANT for row in rows)

    async def test_export_default_topology_itself(self) -> None:
        """默认拓扑可直接导出（启动自举后必有行）。"""
        version, rows = await self.service().export(DEFAULT_TOPOLOGY_TENANT)

        assert version >= 1
        assert rows

    async def test_export_rejects_when_default_topology_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """默认拓扑无记录（库未初始化）时携带默认租户导出即 10002。"""

        async def _empty(self: TenantTopologyRepository, tenant_id: int) -> ConcurrentStableList[SysTenantTopology]:
            """仓库替身：当前版本行为空。"""
            del self, tenant_id
            return ConcurrentStableList()

        monkeypatch.setattr(TenantTopologyRepository, "list_current", _empty)

        with pytest.raises(NotFoundError) as excinfo:
            await self.service().export(DEFAULT_TOPOLOGY_TENANT)

        assert "尚无部署拓扑记录" in str(excinfo.value)

    async def test_export_rejects_when_default_not_bootstrapped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """普通租户无行且默认拓扑未自举（版本 0）即 10002。"""

        async def _empty(self: TenantTopologyRepository, tenant_id: int) -> ConcurrentStableList[SysTenantTopology]:
            """仓库替身：当前版本行为空。"""
            del self, tenant_id
            return ConcurrentStableList()

        async def _no_version(self: TenantTopologyRepository, tenant_id: int) -> int:
            """仓库替身：当前版本 0。"""
            del self, tenant_id
            return 0

        monkeypatch.setattr(TenantTopologyRepository, "list_current", _empty)
        monkeypatch.setattr(TenantTopologyRepository, "current_version", _no_version)

        with pytest.raises(NotFoundError) as excinfo:
            await self.service().export(self.tenant_id)

        assert "默认拓扑未自举" in str(excinfo.value)

    async def test_export_falls_back_when_default_has_rows(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """普通租户无行但默认拓扑有行：回退默认版本与行（不写库）。"""

        def _default_rows(tenant_id: int) -> ConcurrentStableList[SysTenantTopology]:
            """默认拓扑当前版本行（内存对象）。"""
            return ConcurrentStableList((_row_of(tenant_id, "notification", 4),))

        async def _version(self: TenantTopologyRepository, tenant_id: int) -> int:
            """仓库替身：默认拓扑版本 4。"""
            del self, tenant_id
            return 4

        async def _current(self: TenantTopologyRepository, tenant_id: int) -> ConcurrentStableList[SysTenantTopology]:
            """仓库替身：默认租户返一行、其它租户为空。"""
            del self
            if tenant_id == DEFAULT_TOPOLOGY_TENANT:
                return _default_rows(tenant_id)
            return ConcurrentStableList()

        monkeypatch.setattr(TenantTopologyRepository, "list_current", _current)
        monkeypatch.setattr(TenantTopologyRepository, "current_version", _version)

        version, rows = await self.service().export(self.tenant_id)

        assert version == 4
        assert [row.domain_key for row in rows] == ["notification"]


class TestReplace(_TopologyServiceCase):
    """整批替换与七类校验。"""

    async def test_replace_creates_next_version_and_snapshot(self) -> None:
        """首次替换写入版本 1，并把新版本登记进进程内快照。"""
        version, rows = await self.service().replace(self.tenant_id, rows=self.rows_of(*_DOMAINS))

        assert version == 1
        assert [row.domain_key for row in rows] == list(_DOMAINS)
        snapshot = topology_snapshot(self.tenant_id)
        assert snapshot is not None
        assert snapshot.version == 1
        assert snapshot.entries["notification"].status == TOPOLOGY_ENTRY_ENABLED

    async def test_replace_increments_version(self) -> None:
        """再次替换版本递增（当前版本 + 1）。"""
        await self.service().replace(self.tenant_id, rows=self.rows_of(*_DOMAINS))

        version, _rows = await self.service().replace(self.tenant_id, rows=self.rows_of(*_DOMAINS))

        assert version == 2

    async def test_replace_rejects_version_rollback(self) -> None:
        """显式版本不大于当前版本即冲突（10003）。"""
        await self.service().replace(self.tenant_id, rows=self.rows_of(*_DOMAINS), version=3)

        with pytest.raises(ConflictError):
            await self.service().replace(self.tenant_id, rows=self.rows_of(*_DOMAINS), version=2)

    async def test_replace_with_template_expands_all_domains(self) -> None:
        """模板展开为全部已登记域，说明列记模板来源。"""
        version, rows = await self.service().replace(self.tenant_id, template="single")

        assert version == 1
        assert len(rows) == len(domain_service_view())
        assert all(row.note == "模板：single" for row in rows)

    async def test_replace_applies_batch_note(self) -> None:
        """整批说明并入未带说明的行（已有说明的行保持原样）。"""
        version, rows = await self.service().replace(
            self.tenant_id,
            rows=ConcurrentStableList(
                (
                    TopologyRow(domain_key="notification", unit_key=self.unit_key, note="自定义说明"),
                    TopologyRow(domain_key="user", unit_key=self.unit_key),
                )
            ),
            note="本批次说明",
        )

        notes = {row.domain_key: row.note for row in rows}

        assert version == 1
        assert notes["notification"] == "自定义说明"
        assert notes["user"] == "本批次说明"

    async def test_replace_rejects_rows_and_template_together(self) -> None:
        """`rows` 与 `template` 只能二选一。"""
        with pytest.raises(ParamError):
            await self.service().replace(self.tenant_id, rows=self.rows_of(*_DOMAINS), template="single")

    async def test_replace_rejects_neither(self) -> None:
        """两者都不给即参数错误（并提示可用模板）。"""
        with pytest.raises(ParamError):
            await self.service().replace(self.tenant_id)

    async def test_replace_rejects_empty_rows(self) -> None:
        """空拓扑 10001。"""
        with pytest.raises(ParamError):
            await self.service().replace(self.tenant_id, rows=ConcurrentStableList())

    async def test_replace_rejects_unknown_domain(self) -> None:
        """引用未登记业务域 10001。"""
        with pytest.raises(ParamError):
            await self.service().replace(
                self.tenant_id,
                rows=ConcurrentStableList((TopologyRow(domain_key="absent_domain", unit_key=self.unit_key),)),
            )

    async def test_replace_rejects_illegal_unit_and_status(self) -> None:
        """部署单元命名非法 / 状态非法各自 10001。"""
        service = self.service()

        with pytest.raises(ParamError):
            await service.replace(
                self.tenant_id,
                rows=ConcurrentStableList((TopologyRow(domain_key="notification", unit_key="UPPER"),)),
            )
        with pytest.raises(ParamError):
            await service.replace(
                self.tenant_id,
                rows=ConcurrentStableList(
                    (TopologyRow(domain_key="notification", unit_key=self.unit_key, status="gone"),)
                ),
            )

    async def test_replace_rejects_duplicate_domain(self) -> None:
        """同一租户同一业务域映射两个单元即冲突（10003）。"""
        with pytest.raises(ConflictError):
            await self.service().replace(
                self.tenant_id,
                rows=ConcurrentStableList(
                    (
                        TopologyRow(domain_key="notification", unit_key=self.unit_key),
                        TopologyRow(domain_key="notification", unit_key=f"{self.unit_key}-b"),
                    )
                ),
            )

    async def test_default_topology_must_cover_all_domains(self) -> None:
        """默认拓扑必须覆盖全部已登记域（校验先于写入，故不落库）。"""
        with pytest.raises(ParamError):
            await self.service().replace(DEFAULT_TOPOLOGY_TENANT, rows=self.rows_of("notification"))

    async def test_replace_records_audit(self) -> None:
        """整批替换记一条审计（版本变化 + 域数），不逐行记。"""
        audit = RecordingAudit()

        await self.service(audit=audit).replace(self.tenant_id, rows=self.rows_of(*_DOMAINS), actor=1001)

        assert len(list(audit.events)) == 1
        _table, model_id, changes = audit.events[0]
        assert model_id == self.tenant_id
        assert [(change.field, change.new) for change in changes] == [
            ("topology_version", 1),
            ("domains", len(_DOMAINS)),
        ]


class TestDefaultTopology(_TopologyServiceCase):
    """默认拓扑探测、自举与快照。"""

    async def test_default_status_reports_current_version(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """默认拓扑已自举：版本取库内当前值，缺失域 = 已登记域 − 已覆盖域。"""
        registered = ConcurrentStableList(domain_service_view().keys())

        async def _version(self: TenantTopologyRepository, tenant_id: int) -> int:
            """仓库替身：当前版本 7。"""
            del self, tenant_id
            return 7

        async def _current(self: TenantTopologyRepository, tenant_id: int) -> ConcurrentStableList[SysTenantTopology]:
            """仓库替身：只覆盖第一个已登记域（其余算缺失）。"""
            del self
            return ConcurrentStableList((_row_of(tenant_id, registered[0], 7),))

        monkeypatch.setattr(TenantTopologyRepository, "current_version", _version)
        monkeypatch.setattr(TenantTopologyRepository, "list_current", _current)

        version, missing = await self.service().default_status()

        assert version == 7
        assert [domain for domain in missing] == [domain for domain in registered][1:]

    async def test_default_status_reports_zero_when_not_bootstrapped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """未自举：版本 0 且缺失域为全部已登记域。"""

        async def _no_version(self: TenantTopologyRepository, tenant_id: int) -> int:
            """仓库替身：当前版本恒 0。"""
            del self, tenant_id
            return 0

        monkeypatch.setattr(TenantTopologyRepository, "current_version", _no_version)

        version, missing = await self.service().default_status()

        assert version == 0
        assert list(missing) == list(domain_service_view().keys())

    async def test_ensure_default_read_path_registers_snapshot(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """已覆盖全部域：不开写事务，只按现状登记快照（替换以记录型返回兜底）。"""
        registered = ConcurrentStableList(domain_service_view().keys())

        async def _version(self: TenantTopologyRepository, tenant_id: int) -> int:
            """仓库替身：当前版本 7。"""
            del self, tenant_id
            return 7

        async def _current(self: TenantTopologyRepository, tenant_id: int) -> ConcurrentStableList[SysTenantTopology]:
            """仓库替身：覆盖全部已登记域（无缺失、无历史域）。"""
            del self
            return ConcurrentStableList(_row_of(tenant_id, domain, 7) for domain in registered)

        monkeypatch.setattr(TenantTopologyRepository, "current_version", _version)
        monkeypatch.setattr(TenantTopologyRepository, "list_current", _current)

        version = await self.service().ensure_default()

        snapshot = topology_snapshot(DEFAULT_TOPOLOGY_TENANT)
        assert version == 7
        assert snapshot is not None
        assert snapshot.version == 7

    async def test_ensure_default_bootstraps_when_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """探测为「无版本」时进入自举段：按全部已登记域生成行并写版本 1（替换以记录型返回）。"""
        captured: ConcurrentStableList[tuple[int, int, int]] = ConcurrentStableList()

        async def _no_version(self: TenantTopologyRepository, tenant_id: int) -> int:
            """仓库替身：当前版本恒 0。"""
            del self, tenant_id
            return 0

        async def _record_replace(
            this: TenantTopologyService,
            tenant_id: int,
            *,
            rows: Iterable[TopologyRow] | None = None,
            template: str | None = None,
            version: int | None = None,
            note: str = "",
            actor: int | None = None,
        ) -> tuple[int, ConcurrentStableList[Any]]:
            """服务替身：记录调用参数并返回版本（不落库）。"""
            del this, template, note, actor
            captured.add((tenant_id, len(list(rows or ())), version or 0))
            return 1, ConcurrentStableList()

        monkeypatch.setattr(TenantTopologyRepository, "current_version", _no_version)
        monkeypatch.setattr(TenantTopologyService, "replace", _record_replace)

        version = await self.service().ensure_default()

        assert version == 1
        assert list(captured) == [(DEFAULT_TOPOLOGY_TENANT, len(domain_service_view()), 1)]

    async def test_ensure_default_prunes_stale_and_fills_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """历史域剔除 + 缺域补齐：合并行里保留已知域、丢掉未知域（写下一版本）。"""
        registered = ConcurrentStableList(domain_service_view().keys())
        captured: ConcurrentStableList[tuple[int, ConcurrentStableFrozenList[str]]] = ConcurrentStableList()

        async def _version(self: TenantTopologyRepository, tenant_id: int) -> int:
            """仓库替身：当前版本恒 5。"""
            del self, tenant_id
            return 5

        async def _current(self: TenantTopologyRepository, tenant_id: int) -> ConcurrentStableList[SysTenantTopology]:
            """仓库替身：一份「含历史域、缺一个已登记域」的当前版本行。"""
            del self
            return ConcurrentStableList(
                (
                    SysTenantTopology(
                        mid=tenant_id,
                        domain_key=registered[0],
                        unit_key="unit-a",
                        topology_version=5,
                        status="enabled",
                        note=None,
                    ),
                    SysTenantTopology(
                        mid=tenant_id,
                        domain_key="stale-domain-probe",
                        unit_key="unit-a",
                        topology_version=5,
                        status="enabled",
                        note=None,
                    ),
                )
            )

        async def _record_replace(
            this: TenantTopologyService,
            tenant_id: int,
            *,
            rows: Iterable[TopologyRow] | None = None,
            template: str | None = None,
            version: int | None = None,
            note: str = "",
            actor: int | None = None,
        ) -> tuple[int, ConcurrentStableList[Any]]:
            """服务替身：记录合并后的域清单（不落库）。"""
            del this, template, note, actor, version
            captured.add(
                (
                    tenant_id,
                    ConcurrentStableFrozenList(row.domain_key for row in rows or ()),
                )
            )
            return 6, ConcurrentStableList()

        monkeypatch.setattr(TenantTopologyRepository, "current_version", _version)
        monkeypatch.setattr(TenantTopologyRepository, "list_current", _current)
        monkeypatch.setattr(TenantTopologyService, "replace", _record_replace)

        version = await self.service().ensure_default()

        assert version == 6
        assert len(captured) == 1
        tenant_id, domains = captured[0]
        assert tenant_id == DEFAULT_TOPOLOGY_TENANT
        assert "stale-domain-probe" not in domains
        assert set(domains) == set(registered), "补齐后应覆盖全部已登记域"

    async def test_ensure_default_rejects_empty_domain_registry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """业务域登记为空即拒启（`CatalogError`，属装配错误）。"""

        def _empty_domains() -> ConcurrentStableDict[str, str]:
            """模拟「业务域登记为空」的装配错误。

            Returns:
                ConcurrentStableDict[str, str]: 空映射。
            """
            return ConcurrentStableDict()

        monkeypatch.setattr(module, "domain_service_view", _empty_domains)

        with pytest.raises(CatalogError):
            await self.service().ensure_default()

    async def test_snapshot_groups_by_tenant(self) -> None:
        """快照装载：自造租户作为一个快照出现，条目与库内一致。"""
        await self.service().replace(self.tenant_id, rows=self.rows_of(*_DOMAINS))

        snapshots = await self.service().snapshot()

        mine = [snapshot for snapshot in snapshots if snapshot.tenant_id == self.tenant_id]
        assert len(mine) == 1
        assert mine[0].version == 1
        assert set(mine[0].entries.keys()) == set(_DOMAINS)

    async def test_snapshot_state_saved_for_restore(self) -> None:
        """拓扑全局可留存恢复（用例隔离依赖它，顺带锁定接口形状）。"""
        state = topology_state()

        assert state.snapshots is not None
