"""种子统一编排服务（Kiwi 3353）：试运行、预检 / 结构 / 冲突三档失败与执行编排。

口径（第 76 批拍板）：
- **结构前置阶段以符号替换驱动**：真跑 `ensure_structure` 会按全局配置调 `ensure_unit_schema` 做建表
  判定，而「结构变更只归初始化通道」——用例把它换成记录型返回（零 DDL），覆盖成功与失败两态；
- **XA 管理器 / 分支执行器按业务端口替身注入**：本机测试库无 2PC 语义，且用例禁真开两阶段事务；
  两个替身只记录调用与返回状态，不碰引擎 / 会话（G7 不适用）；
- **数据冲突预检走真引擎只读查询**：期望行由本用例造的业务码提供（`sys_business`），比对的是自己的行。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ParamError
from bms_core.registry.products import load_product_manifests
from bms_core.servicecall.base import ServiceResponse
from bms_core.services.module_registry import (
    SeedRecord,
    register_seed_records,
    reset_seed_records,
    seed_catalog_view,
)
from bms_core.tenant.seed.contract import ExpectedRow
from bms_core.tenant.seed.orchestrator import (
    EXIT_CONFLICT,
    EXIT_EXECUTE,
    EXIT_OK,
    EXIT_PRECHECK,
)
from bms_core.transaction.base import (
    BRANCH_PREPARED,
    TXN_ACTIVE,
    TXN_COMMITTED,
    BranchRef,
    BranchStats,
    GlobalTransaction,
)
from bms_platform.domains.platform_registry.services import seed_orchestration as module
from bms_platform.domains.platform_registry.services.seed_orchestration import (
    SeedOrchestrationRequest,
    SeedOrchestrationService,
)
from tests_support.cases import PlatformDbCase
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.platform_registry import (
    drop_business,
    plain_code,
    seed_business,
    set_expected_rows,
)
from tests_support.shared_access import shared_engine, shared_platform_url

pytestmark = pytest.mark.kiwi_id(3353)


class _RecordingManager:
    """事务管理器业务端口替身：记录调用并按分支声明回传快照（不连库、不开 2PC）。"""

    def __init__(self) -> None:
        """初始化。"""
        self.calls: ConcurrentStableList[str] = ConcurrentStableList()
        self._snapshot: GlobalTransaction | None = None

    async def begin(
        self,
        *,
        caller_service: str,
        branches: ConcurrentStableList[Any],
        timeout_seconds: float | None = None,
    ) -> GlobalTransaction:
        """开启全局事务（按入参分支生成带 `xid` 的引用）。

        Args:
            caller_service: 发起方服务键。
            branches: 分支声明。
            timeout_seconds: 超时（替身忽略）。

        Returns:
            GlobalTransaction: 全局事务快照。
        """
        del timeout_seconds
        self.calls.add("begin")
        refs = ConcurrentStableFrozenList(
            BranchRef(
                branch_id=spec.branch_id,
                service=spec.service,
                db_key=spec.db_key,
                xid=f"xid-{index}",
            )
            for index, spec in enumerate(branches)
        )
        self._snapshot = GlobalTransaction(
            global_txn_id="gt-probe",
            caller_service=caller_service,
            state=TXN_ACTIVE,
            branches=refs,
        )
        return self._snapshot

    async def commit(self, global_txn_id: str) -> GlobalTransaction:
        """请求提交。

        Args:
            global_txn_id: 全局事务标识。

        Returns:
            GlobalTransaction: 提交后的快照。
        """
        self.calls.add("commit")
        assert self._snapshot is not None
        return GlobalTransaction(
            global_txn_id=global_txn_id,
            caller_service=self._snapshot.caller_service,
            state=TXN_COMMITTED,
            branches=self._snapshot.branches,
        )

    async def rollback(self, global_txn_id: str) -> GlobalTransaction:
        """请求回滚。

        Args:
            global_txn_id: 全局事务标识。

        Returns:
            GlobalTransaction: 回滚后的快照。
        """
        self.calls.add("rollback")
        assert self._snapshot is not None
        return GlobalTransaction(
            global_txn_id=global_txn_id,
            caller_service=self._snapshot.caller_service,
            state="rolled_back",
            branches=self._snapshot.branches,
        )


class _RecordingRunner:
    """分支执行器业务端口替身：按构造给定状态返回逐项统计。"""

    def __init__(self, *, state: str = BRANCH_PREPARED, created: int = 1) -> None:
        """初始化。

        Args:
            state: 每个分支的返回状态。
            created: 统计中的新建行数。
        """
        self.branch_state = state
        self.created = created
        self.calls: ConcurrentStableList[str] = ConcurrentStableList()

    async def execute_branch_with_stats(
        self,
        *,
        xid: str,
        db_key: str,
        ops: ConcurrentStableList[Any],
    ) -> tuple[str, BranchStats]:
        """执行分支（只记录，不写库）。

        Args:
            xid: 分支事务标识。
            db_key: 目标库键。
            ops: 分支操作清单。

        Returns:
            tuple[str, BranchStats]: （分支状态, 逐项统计）。
        """
        self.calls.add(f"{xid}:{db_key}:{len(list(ops))}")
        return self.branch_state, BranchStats(created=self.created)


def _state_except_product(key: str, *, records: object = None) -> str:
    """服务目录状态替身：除产品服务外均视为启用。"""
    del records
    return "unregistered" if key == "product-offline" else "enabled"


def _state_disabled(key: str, *, records: object = None) -> str:
    """服务目录状态替身：产品服务已停用。"""
    del records
    return "disabled" if key == "product-offline" else "enabled"


def _state_all_enabled(key: str, *, records: object = None) -> str:
    """服务目录状态替身：全部视为已登记且启用（跨服务下发用例用）。

    Args:
        key: 服务键（未使用）。

    Returns:
        str: 恒为 `enabled`。
    """
    del key, records
    return "enabled"


class _OrchestrationCase(PlatformDbCase):
    """种子目录保存-恢复、自造种子登记与收尾清理。"""

    async def setup_layer(self) -> None:
        """前置：记录种子目录基线并派生自造业务码。"""
        await super().setup_layer()
        load_product_manifests(ConcurrentStableList())
        self._seeds_baseline = ConcurrentStableList(seed_catalog_view())
        self.business_code = plain_code(self.ns.prefix, "biz")
        self.seed_name = plain_code(self.ns.prefix, "seed")
        self._engine = shared_engine(shared_platform_url())

    async def cleanup_layer(self) -> None:
        """后置：恢复种子目录、清期望行、删自造业务码并释放引擎。"""
        reset_seed_records()
        if self._seeds_baseline:
            register_seed_records(self._seeds_baseline)
        set_expected_rows(())
        await drop_business(self.session, code=self.business_code)
        await self._engine.dispose()
        await super().cleanup_layer()

    def service(
        self,
        *,
        manager: object | None = None,
        participant: object | None = None,
        engines: object | None = None,
        service_client: object | None = None,
    ) -> SeedOrchestrationService:
        """构造编排服务（依赖按用例注入）。

        Args:
            manager: 事务管理器。
            participant: 分支执行器。
            engines: 引擎注册表。
            service_client: 服务间调用客户端（跨服务种子下发用）。

        Returns:
            SeedOrchestrationService: 服务实例。
        """
        return SeedOrchestrationService(
            caller_service="platform",
            manager=manager,
            participant=participant,
            engines=engines,
            service_client=service_client,
        )

    def register_seed(self, record: SeedRecord) -> None:
        """把自造种子登记进种子目录。

        Args:
            record: 种子记录。
        """
        register_seed_records((record,))

    def probe_seed(self, *, service: str | None = None) -> SeedRecord:
        """构造一条指向本用例期望行出口的自造种子。

        Args:
            service: 执行服务键（None 用自造服务键，空串用于构造前置错误）。

        Returns:
            SeedRecord: 种子记录。
        """
        return SeedRecord(
            name=self.seed_name,
            module="tests_support.platform_registry",
            entry="expected_rows",
            service="platform" if service is None else service,
            db_key="platform_platform",
            op=self.seed_name,
            tables=ConcurrentStableFrozenDict({"sys_business": "code"}),
            after=ConcurrentStableFrozenList(),
            description="探针种子",
            status="enabled",
            source="platform",
        )


class TestDryRun(_OrchestrationCase):
    """试运行与参数校验。"""

    async def test_dry_run_plans_without_executing(self) -> None:
        """试运行只做装载 + 排序 + 预检，报告状态为 `planned`，不碰事务管理器。"""
        manager = _RecordingManager()
        first = next(
            record for record in seed_catalog_view() if record.service and record.db_key and record.source != "demo"
        )

        result = await self.service(manager=manager).orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((first.name,)), dry_run=True)
        )

        assert result.exit_code == EXIT_OK
        assert [report.status for report in result.reports] == ["planned"]
        assert list(manager.calls) == []

    async def test_dry_run_lists_disabled_product_as_skipped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """试运行也把未启用的产品种子标为 skipped（不静默丢失）。"""
        monkeypatch.setattr(module, "service_state", _state_except_product)
        self.register_seed(self.probe_seed(service="product-offline"))

        result = await self.service().orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((self.seed_name,)), dry_run=True)
        )

        assert result.exit_code == EXIT_OK
        assert [(report.name, report.status) for report in result.reports] == [(self.seed_name, "skipped")]

    async def test_unknown_seed_rejected(self) -> None:
        """`--only` 引用不存在的种子即参数错误（10001）。"""
        with pytest.raises(ParamError):
            await self.service().orchestrate(
                SeedOrchestrationRequest(only=ConcurrentStableList((f"absent-{self.ns.prefix}",)))
            )


class TestPrecheckErrors(_OrchestrationCase):
    """预检错误与结构前置失败（退出码 3）。"""

    async def test_missing_service_declaration_aborts_precheck(self) -> None:
        """种子缺执行服务声明：预检阶段即中止，不进事务。"""
        self.register_seed(self.probe_seed(service=""))

        result = await self.service(manager=_RecordingManager()).orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((self.seed_name,)))
        )

        assert result.exit_code == EXIT_PRECHECK
        assert any(self.seed_name in message for message in result.errors)

    async def test_structure_failure_aborts_before_transaction(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """结构前置失败：退出码 3、错误明细带原因，且不进事务。"""

        async def _failing_structure(plan: object, *, tenant: str) -> ConcurrentStableList[str]:
            """模拟结构就绪失败。"""
            del plan, tenant
            return ConcurrentStableList(("结构就绪失败：探针",))

        monkeypatch.setattr(module, "ensure_structure", _failing_structure)
        manager = _RecordingManager()
        self.register_seed(self.probe_seed())

        result = await self.service(manager=manager).orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((self.seed_name,)))
        )

        assert result.exit_code == EXIT_PRECHECK
        assert list(result.errors) == ["结构就绪失败：探针"]
        assert list(manager.calls) == []


class TestConflictPrecheck(_OrchestrationCase):
    """数据冲突预检（退出码 1）。"""

    async def test_conflicting_row_reported(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """期望值与库内自造行不一致：冲突明细列出该行，且不进事务。"""

        async def _ok_structure(plan: object, *, tenant: str) -> ConcurrentStableList[str]:
            """结构就绪成功（不建表）。"""
            del plan, tenant
            return ConcurrentStableList()

        monkeypatch.setattr(module, "ensure_structure", _ok_structure)
        await seed_business(self.session, code=self.business_code, name="实际名称")
        set_expected_rows(
            (
                ExpectedRow(
                    table="sys_business",
                    key=ConcurrentStableFrozenDict({"code": self.business_code}),
                    values=ConcurrentStableFrozenDict({"name": "期望名称（不一致）"}),
                ),
            )
        )
        manager = _RecordingManager()
        self.register_seed(self.probe_seed())

        result = await self.service(manager=manager, engines=ExistingEngineRouter(self._engine)).orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((self.seed_name,)))
        )

        assert result.exit_code == EXIT_CONFLICT
        assert any(self.business_code in message for message in result.conflicts)
        assert list(manager.calls) == []


class TestConflictPrecheckPasses(_OrchestrationCase):
    """期望行与库内一致：预检放行并进入执行。"""

    async def test_matching_row_passes_precheck(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """期望值与自造行完全一致时空冲突清单，执行段照常跑完。"""

        async def _ok_structure(plan: object, *, tenant: str) -> ConcurrentStableList[str]:
            """结构就绪成功。"""
            del plan, tenant
            return ConcurrentStableList()

        monkeypatch.setattr(module, "ensure_structure", _ok_structure)
        await seed_business(self.session, code=self.business_code, name="一致名称")
        set_expected_rows(
            (
                ExpectedRow(
                    table="sys_business",
                    key=ConcurrentStableFrozenDict({"code": self.business_code}),
                    values=ConcurrentStableFrozenDict({"name": "一致名称"}),
                ),
            )
        )
        self.register_seed(self.probe_seed())

        result = await self.service(
            manager=_RecordingManager(),
            participant=_RecordingRunner(),
            engines=ExistingEngineRouter(self._engine),
        ).orchestrate(SeedOrchestrationRequest(only=ConcurrentStableList((self.seed_name,))))

        assert result.exit_code == EXIT_OK
        assert list(result.conflicts) == []


class TestExecute(_OrchestrationCase):
    """执行编排：成功与分支未就绪两态。"""

    async def test_execute_commits_and_reports_ok(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """全部分支就绪：报告 `ok`、统计回带、提交一次。"""

        async def _ok_structure(plan: object, *, tenant: str) -> ConcurrentStableList[str]:
            """结构就绪成功。"""
            del plan, tenant
            return ConcurrentStableList()

        monkeypatch.setattr(module, "ensure_structure", _ok_structure)
        manager = _RecordingManager()
        runner = _RecordingRunner(created=3)
        self.register_seed(self.probe_seed())

        result = await self.service(manager=manager, participant=runner).orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((self.seed_name,)))
        )

        assert result.exit_code == EXIT_OK
        assert [report.status for report in result.reports] == ["ok"]
        assert result.reports[0].created == 3
        assert list(manager.calls) == ["begin", "commit"]
        assert list(runner.calls) == ["xid-0:platform_platform:1"]

    async def test_unregistered_product_seed_is_skipped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """执行服务未登记：显式 skipped + 「未登记」理由，不进事务。"""

        async def _ok_structure(plan: object, *, tenant: str) -> ConcurrentStableList[str]:
            """结构就绪成功。"""
            del plan, tenant
            return ConcurrentStableList()

        monkeypatch.setattr(module, "ensure_structure", _ok_structure)
        monkeypatch.setattr(module, "service_state", _state_except_product)
        monkeypatch.setattr(module, "service_catalog_view", lambda: ConcurrentStableList((object(),)))
        manager = _RecordingManager()
        runner = _RecordingRunner()
        self.register_seed(self.probe_seed(service="product-offline"))

        result = await self.service(manager=manager, participant=runner).orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((self.seed_name,)))
        )

        assert result.exit_code == EXIT_OK
        assert [(report.name, report.status) for report in result.reports] == [(self.seed_name, "skipped")]
        assert "未登记" in result.reports[0].note
        assert list(manager.calls) == []
        assert list(runner.calls) == []

    async def test_disabled_product_seed_is_skipped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """执行服务已停用：显式 skipped + 「已停用」理由。"""

        async def _ok_structure(plan: object, *, tenant: str) -> ConcurrentStableList[str]:
            """结构就绪成功。"""
            del plan, tenant
            return ConcurrentStableList()

        monkeypatch.setattr(module, "ensure_structure", _ok_structure)
        monkeypatch.setattr(module, "service_state", _state_disabled)
        manager = _RecordingManager()
        self.register_seed(self.probe_seed(service="product-offline"))

        result = await self.service(manager=manager, participant=_RecordingRunner()).orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((self.seed_name,)))
        )

        assert result.exit_code == EXIT_OK
        assert "已停用" in result.reports[0].note
        assert list(manager.calls) == []

    async def test_empty_catalog_projection_is_skipped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """目录投影为空（产品未上报）：理由区分「未上报」而非「键拼错」。"""

        async def _ok_structure(plan: object, *, tenant: str) -> ConcurrentStableList[str]:
            """结构就绪成功。"""
            del plan, tenant
            return ConcurrentStableList()

        monkeypatch.setattr(module, "ensure_structure", _ok_structure)
        monkeypatch.setattr(module, "service_state", _state_except_product)
        monkeypatch.setattr(module, "service_catalog_view", lambda: ConcurrentStableList())
        self.register_seed(self.probe_seed(service="product-offline"))

        result = await self.service(manager=_RecordingManager(), participant=_RecordingRunner()).orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((self.seed_name,)))
        )

        assert result.exit_code == EXIT_OK
        assert "服务目录投影为空" in result.reports[0].note

    async def test_require_unavailable_aborts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """`--require` 指名被跳过的种子：强制前置不可兑现 → 退出码 3、不进事务。"""
        monkeypatch.setattr(module, "service_state", _state_except_product)
        monkeypatch.setattr(module, "service_catalog_view", lambda: ConcurrentStableList((object(),)))
        manager = _RecordingManager()
        self.register_seed(self.probe_seed(service="product-offline"))

        result = await self.service(manager=manager, participant=_RecordingRunner()).orchestrate(
            SeedOrchestrationRequest(
                only=ConcurrentStableList((self.seed_name,)),
                require=ConcurrentStableList((self.seed_name,)),
            )
        )

        assert result.exit_code == EXIT_PRECHECK
        assert any("强制前置不可兑现" in item for item in result.errors)
        assert list(manager.calls) == []

    async def test_branch_not_prepared_rolls_back(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """分支未就绪：整体回滚、退出码 2，失败项标注根因。"""

        async def _ok_structure(plan: object, *, tenant: str) -> ConcurrentStableList[str]:
            """结构就绪成功。"""
            del plan, tenant
            return ConcurrentStableList()

        monkeypatch.setattr(module, "ensure_structure", _ok_structure)
        manager = _RecordingManager()
        runner = _RecordingRunner(state="failed")
        self.register_seed(self.probe_seed())

        result = await self.service(manager=manager, participant=runner).orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((self.seed_name,)))
        )

        assert result.exit_code == EXIT_EXECUTE
        assert [report.status for report in result.reports] == ["rolled_back"]
        assert "失败" in result.reports[0].note
        assert list(manager.calls) == ["begin", "rollback"]


class TestRemoteBranch(_OrchestrationCase):
    """产品种子下发到声明方进程（07B `02_07`：可寻址 → 远端执行，平台不代写）。"""

    async def test_product_seed_dispatched_to_declarer(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """已登记启用的产品服务：分支经服务间调用下发，本地执行器零调用。"""

        async def _ok_structure(plan: object, *, tenant: str) -> ConcurrentStableList[str]:
            """结构就绪成功。"""
            del plan, tenant
            return ConcurrentStableList()

        monkeypatch.setattr(module, "ensure_structure", _ok_structure)
        monkeypatch.setattr(module, "service_state", _state_all_enabled)
        requests: ConcurrentStableList[Any] = ConcurrentStableList()

        class _Client:
            """服务间调用客户端替身：记录请求并回「分支已就绪」。"""

            async def call(self, request: Any) -> ServiceResponse:
                """记录请求并返回 prepared。"""
                requests.add(request)
                return ServiceResponse(
                    status_code=200,
                    content=json.dumps({"data": {"state": BRANCH_PREPARED}}).encode("utf-8"),
                )

        manager = _RecordingManager()
        runner = _RecordingRunner()
        self.register_seed(
            SeedRecord(
                name=self.seed_name,
                module="tests_support.platform_registry",
                entry="expected_rows",
                service="product",
                db_key="platform_product",
                op=self.seed_name,
                tables=ConcurrentStableFrozenDict({"sys_business": "code"}),
                after=ConcurrentStableFrozenList(),
                description="跨服务探针种子",
                status="enabled",
                source="product",
            )
        )

        result = await self.service(manager=manager, participant=runner, service_client=_Client()).orchestrate(
            SeedOrchestrationRequest(only=ConcurrentStableList((self.seed_name,)))
        )

        assert result.exit_code == EXIT_OK
        assert [report.status for report in result.reports] == ["ok"]
        assert list(manager.calls) == ["begin", "commit"]
        assert list(runner.calls) == []
        assert len(requests) == 1
        request = requests[0]
        assert request.service == "product"
        assert request.method == "POST"
        body = request.json_body
        assert body["db_key"] == "platform_product"
        assert [op["op"] for op in body["ops"]] == [self.seed_name]
