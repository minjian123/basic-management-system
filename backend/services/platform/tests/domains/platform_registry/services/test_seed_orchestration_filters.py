"""编排服务的筛选校验与预检分支（Kiwi 3534）：新参数的退 3 / 退 1 路径。

覆盖本轮新增的：
- `_validate_filters` 越界 → `ParamError`（CLI 退 64）；
- 选种为空 → `SeedPrecheckError` → 退 3；
- dry-run 的只读预检错误 / 冲突 → 退 3 / 退 1；
- 执行前预检错误 → 退 3。
"""

# pyright: reportPrivateUsage=false
# 理由：`_validate_filters` 是编排服务的纯校验助手，合法取值路径只能经它直接驱动。

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.services.module_registry import SeedRecord, seed_catalog_view
from bms_core.tenant.seed.orchestrator import (
    EXIT_CONFLICT,
    EXIT_PRECHECK,
    PrecheckResult,
    SeedPlanItem,
    SeedReport,
)
from bms_platform.domains.platform_registry.services import seed_orchestration as module
from bms_platform.domains.platform_registry.services.seed_orchestration import (
    SeedOrchestrationRequest,
    SeedOrchestrationService,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3534)


class TestSeedOrchestrationFilters(PlatformUnitCase):
    """筛选校验与预检分支。"""

    def _service(self) -> SeedOrchestrationService:
        """构造编排服务（无事务依赖；分支由用例注入）。"""
        return SeedOrchestrationService(caller_service="platform")

    def _first_local_seed(self) -> str:
        """取一条本服务可执行种子名。"""
        record = next(record for record in seed_catalog_view() if record.service == "platform" and record.db_key)
        return record.name

    async def test_with_demo_in_prod_adds_warning(self) -> None:
        """`prod + --with-demo` 在报告告警（演示资产进入生产环境）。"""
        service = self._service()
        record = SeedRecord(
            name="demo-tenant",
            module="m",
            entry="e",
            service="platform",
            db_key="platform_platform",
            source="demo",
            kind="code",
            environments=ConcurrentStableFrozenList(("dev",)),
        )
        self.monkeypatch.setattr(service, "_load_records", lambda: ConcurrentStableList((record,)))

        async def _empty(plan: object) -> PrecheckResult:
            del plan
            return PrecheckResult()

        self.monkeypatch.setattr(service, "_local_precheck_conflicts", _empty)
        result = await service.orchestrate(SeedOrchestrationRequest(environment="prod", with_demo=True, dry_run=True))

        assert any("生产环境" in item for item in result.warnings)

    async def test_invalid_filters_raise_param_error(self) -> None:
        """环境 / 库类别 / 归属层级越界 → `ParamError`（不经预检）。"""
        service = self._service()
        with pytest.raises(ParamError, match="未知环境"):
            await service.orchestrate(SeedOrchestrationRequest(environment="staging"))
        with pytest.raises(ParamError, match="未知库类别"):
            await service.orchestrate(SeedOrchestrationRequest(kinds=ConcurrentStableList(("archive",))))
        with pytest.raises(ParamError, match="未知归属层级"):
            await service.orchestrate(SeedOrchestrationRequest(owner_levels=ConcurrentStableList(("demo",))))

    async def test_valid_filters_pass(self) -> None:
        """合法环境 / 库类别 / 归属层级走完校验（覆盖循环回边）。"""
        service = self._service()
        service._validate_filters(
            SeedOrchestrationRequest(
                kinds=ConcurrentStableList(("platform",)),
                owner_levels=ConcurrentStableList(("platform",)),
            )
        )

    async def test_empty_selection_returns_precheck(self) -> None:
        """归属层级筛不到任何种子 → 退 3（不是参数错误 64）。"""
        result = await self._service().orchestrate(
            SeedOrchestrationRequest(owner_levels=ConcurrentStableList(("product",)))
        )
        assert result.exit_code == EXIT_PRECHECK
        assert any("选种结果为空" in item for item in result.errors)

    async def test_dry_run_precheck_errors_return_precheck(self) -> None:
        """dry-run 只读预检报错 → 退 3。"""
        service = self._service()

        async def _errors(
            plan: object,
        ) -> PrecheckResult:
            del plan
            return PrecheckResult(errors=ConcurrentStableList(("目标库结构不可查",)))

        self.monkeypatch.setattr(service, "_local_precheck_conflicts", _errors)
        result = await service.orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((self._first_local_seed(),)), dry_run=True)
        )
        assert result.exit_code == EXIT_PRECHECK
        assert list(result.errors) == ["目标库结构不可查"]

    async def test_dry_run_conflicts_return_conflict(self) -> None:
        """dry-run 只读预检发现冲突 → 退 1。"""
        service = self._service()

        async def _conflicts(
            plan: object,
        ) -> PrecheckResult:
            del plan
            return PrecheckResult(conflicts=ConcurrentStableList(("种子与声明不一致",)))

        self.monkeypatch.setattr(service, "_local_precheck_conflicts", _conflicts)
        result = await service.orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((self._first_local_seed(),)), dry_run=True)
        )
        assert result.exit_code == EXIT_CONFLICT
        assert list(result.conflicts) == ["种子与声明不一致"]

    async def test_execute_precheck_errors_return_precheck(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """执行前结构就绪后预检报错 → 退 3（不进事务）。"""

        async def _ok_structure(plan: object, *, tenant: str) -> ConcurrentStableList[str]:
            del plan, tenant
            return ConcurrentStableList()

        monkeypatch.setattr(module, "ensure_structure", _ok_structure)
        service = self._service()

        async def _errors(
            plan: object,
        ) -> PrecheckResult:
            del plan
            return PrecheckResult(errors=ConcurrentStableList(("预检读取失败",)))

        monkeypatch.setattr(service, "_local_precheck_conflicts", _errors)
        result = await service.orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((self._first_local_seed(),)))
        )
        assert result.exit_code == EXIT_PRECHECK
        assert list(result.errors) == ["预检读取失败"]


class _EmptyResult:
    """空结果集（台账未应用）。"""

    def first(self) -> None:
        """无行。"""
        return None


class _EmptyConnection:
    """只读连接桩：执行任意语句都返回空结果。"""

    async def execute(self, statement: object) -> _EmptyResult:
        """执行语句（不查库）。

        Args:
            statement: SQLAlchemy 语句（未使用）。

        Returns:
            _EmptyResult: 空结果集。
        """
        del statement
        return _EmptyResult()


class _ConnectionScope:
    """`async with engine.connect()` 的上下文桩。"""

    async def __aenter__(self) -> _EmptyConnection:
        """进入上下文。

        Returns:
            _EmptyConnection: 只读连接。
        """
        return _EmptyConnection()

    async def __aexit__(self, *args: object) -> None:
        """退出上下文（无资源释放）。"""
        del args


class _ReadOnlyRoute:
    """只读引擎路由桩（回填清退计数用；不连真实库）。"""

    async def get(self, db_key: str = "", *, read_only: bool = False) -> object:
        """返回连接作用域。

        Args:
            db_key: 库键（未使用）。
            read_only: 只读标记（未使用）。

        Returns:
            object: 具备 `connect()` 的路由对象。
        """
        del db_key, read_only
        return self

    def connect(self) -> _ConnectionScope:
        """取只读连接作用域。

        Returns:
            _ConnectionScope: 上下文。
        """
        return _ConnectionScope()


class TestRetiredBackfill(PlatformUnitCase):
    """报告「清退」列：提交后从台账只读回填（不扩 XA 协议）。"""

    async def test_retired_backfilled_from_ledger(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """执行成功的项按台账读回清退数（未应用记 0）。"""
        name = next(record.name for record in seed_catalog_view() if record.service == "platform" and record.db_key)

        async def _ok_structure(plan: object, *, tenant: str) -> ConcurrentStableList[str]:
            del plan, tenant
            return ConcurrentStableList()

        async def _no_conflicts(plan: object) -> PrecheckResult:
            del plan
            return PrecheckResult()

        async def _execute(plan: object, **kwargs: object) -> ConcurrentStableFrozenList[SeedReport]:
            del plan, kwargs
            return ConcurrentStableFrozenList((SeedReport(name=name, source="platform", status="ok"),))

        monkeypatch.setattr(module, "ensure_structure", _ok_structure)
        monkeypatch.setattr(module, "execute_plan", _execute)
        service = SeedOrchestrationService(caller_service="platform", engines=_ReadOnlyRoute())
        monkeypatch.setattr(service, "_local_precheck_conflicts", _no_conflicts)
        result = await service.orchestrate(SeedOrchestrationRequest(only=ConcurrentStableList((name,))))
        assert result.exit_code == 0
        assert result.reports[0].retired == 0

    async def test_fill_retired_skips_remote_and_unreported(self) -> None:
        """回填只处理本服务、且有 ok 报告的项（远端 / 无报告项跳过）。"""
        records = seed_catalog_view()
        local = next(record for record in records if record.service == "platform" and record.db_key)
        local_second = next(
            record for record in records if record.service == "platform" and record.db_key and record.name != local.name
        )
        remote = next(record for record in records if record.service and record.service != "platform")
        plan: ConcurrentStableList[SeedPlanItem] = ConcurrentStableList(
            (
                SeedPlanItem(record=remote, branch_id="remote-branch", db_key="tenant_x"),
                SeedPlanItem(record=local, branch_id="local-branch", db_key="platform_platform"),
                SeedPlanItem(record=local_second, branch_id="local-branch-2", db_key="platform_platform"),
            )
        )
        reports: ConcurrentStableFrozenList[SeedReport] = ConcurrentStableFrozenList(
            (SeedReport(name=local.name, source="platform", status="ok"),)
        )
        service = SeedOrchestrationService(caller_service="platform", engines=_ReadOnlyRoute())
        await service._fill_retired(reports, plan)
        assert reports[0].retired == 0
