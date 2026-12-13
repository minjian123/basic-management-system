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

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.services.module_registry import seed_catalog_view
from bms_core.tenant.seed.orchestrator import EXIT_CONFLICT, EXIT_PRECHECK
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
        ) -> tuple[ConcurrentStableList[str], ConcurrentStableList[str], ConcurrentStableList[str]]:
            del plan
            return (
                ConcurrentStableList(("目标库结构不可查",)),
                ConcurrentStableList(),
                ConcurrentStableList(),
            )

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
        ) -> tuple[ConcurrentStableList[str], ConcurrentStableList[str], ConcurrentStableList[str]]:
            del plan
            return (
                ConcurrentStableList(),
                ConcurrentStableList(("种子与声明不一致",)),
                ConcurrentStableList(),
            )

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
        ) -> tuple[ConcurrentStableList[str], ConcurrentStableList[str], ConcurrentStableList[str]]:
            del plan
            return (
                ConcurrentStableList(("预检读取失败",)),
                ConcurrentStableList(),
                ConcurrentStableList(),
            )

        monkeypatch.setattr(service, "_local_precheck_conflicts", _errors)
        result = await service.orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((self._first_local_seed(),)))
        )
        assert result.exit_code == EXIT_PRECHECK
        assert list(result.errors) == ["预检读取失败"]
