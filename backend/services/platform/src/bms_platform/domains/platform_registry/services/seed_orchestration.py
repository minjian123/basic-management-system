"""种子编排服务（07B `02_03`）：在 platform 服务进程内统一执行全部种子。

**为什么在服务内**：XA 分支执行需要「引擎注册表 + 分支处理器注册表 + 事务参与方」三件套，
这些由应用装配提供；CLI 进程没有这些上下文。故编排入口落本服务，CLI 只做触发与报告渲染。

**核心口径**：一套装载（平台 + 产品同构声明）+ 一个 XA 全局事务（串行 prepare、统一提交 / 整体回滚）。
"""

from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import cast

from bms_core.core.concurrent import (
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.config import get_settings
from bms_core.core.exceptions import ParamError
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseDataContract, BaseFrameworkObject
from bms_core.registry.products import load_product_manifests
from bms_core.seed.ledger import Executable, read_retired_count
from bms_core.seed.state import Decision
from bms_core.services.module_registry import (
    ModuleRecord,
    SeedRecord,
    seed_catalog_view,
    service_catalog_view,
)
from bms_core.services.service_contract import service_state
from bms_core.tenant.seed.orchestrator import (
    DEFAULT_TIMEOUT_SECONDS,
    EXIT_CONFLICT,
    EXIT_EXECUTE,
    EXIT_OK,
    EXIT_PRECHECK,
    PrecheckResult,
    SeedBranchRunner,
    SeedEngineProvider,
    SeedPlanItem,
    SeedPrecheckError,
    SeedReport,
    SeedTransactionManager,
    build_plan,
    ensure_structure,
    execute_plan,
    precheck_conflicts,
    precheck_seeds,
    resolve_environment,
    select_seeds,
)
from bms_platform.services.seed_branch_handlers import register_seed_stats

__all__ = ["SeedEngineProvider", "SeedOrchestrationRequest", "SeedOrchestrationResult", "SeedOrchestrationService"]

_ENVIRONMENTS = ("dev", "test", "prod")
"""环境取值（与声明校验同源）。"""

_DB_KINDS = ("platform", "tenant")
"""目标库类别。"""

_OWNER_LEVELS = ("platform", "service", "product")
"""归属层级。"""


@dataclass
class SeedOrchestrationRequest(BaseDataContract):
    """编排请求（内部端点入参）。"""

    tenant: str = ""
    """目标租户（展开 `db_key` 占位）；空串取 `[platform_tenant].code`。"""

    environment: str = ""
    """环境（`dev` / `test` / `prod`）；空串不过滤。"""

    kinds: ConcurrentStableList[str] = dataclass_field(default_factory=lambda: ConcurrentStableList())
    """目标库类别筛选（`platform` / `tenant`）。"""

    owner_levels: ConcurrentStableList[str] = dataclass_field(default_factory=lambda: ConcurrentStableList())
    """归属层级筛选（`platform` / `service` / `product`）。"""

    with_demo: bool = False
    """显式加载演示资产（跳过环境过滤）。"""

    only: ConcurrentStableList[str] = dataclass_field(default_factory=lambda: ConcurrentStableList())
    """只执行这些种子（空表示不限制）。"""

    skip: ConcurrentStableList[str] = dataclass_field(default_factory=lambda: ConcurrentStableList())
    """跳过这些种子。"""

    require: ConcurrentStableList[str] = dataclass_field(default_factory=lambda: ConcurrentStableList())
    """人工强制前置（这些种子必须在本批之前完成）。"""

    dry_run: bool = False
    """只做装载 + 排序 + 只读冲突预检，不开事务不执行。"""

    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    """全局事务超时。"""


@dataclass
class SeedOrchestrationResult(BaseDataContract):
    """编排结果（内部端点出参）。"""

    exit_code: int = 0
    """退出码（0 / 1 / 2 / 3 / 64）。"""

    reports: ConcurrentStableFrozenList[SeedReport] = dataclass_field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    """逐项报告。"""

    errors: ConcurrentStableFrozenList[str] = dataclass_field(default_factory=lambda: ConcurrentStableFrozenList())
    """前置错误（退出码 3 时）。"""

    conflicts: ConcurrentStableFrozenList[str] = dataclass_field(default_factory=lambda: ConcurrentStableFrozenList())
    """数据冲突明细（退出码 1 时）。"""

    warnings: ConcurrentStableFrozenList[str] = dataclass_field(default_factory=lambda: ConcurrentStableFrozenList())
    """警示。"""


class SeedOrchestrationService(BaseFrameworkObject):
    """种子统一编排服务（平台进程内）。

    继承 `BaseFrameworkObject`（与本域其他服务一致）：本服务不绑定单一仓储（跨多个库与
    种子实现），只承载编排流程，故不用 `BaseService`（那个包装仓储 CRUD）。
    """

    def __init__(
        self,
        *,
        caller_service: str,
        manager: object | None = None,
        participant: object | None = None,
        engines: object | None = None,
        service_client: object | None = None,
        service_catalog: Callable[[], ConcurrentStableList[ModuleRecord]] | None = None,
    ) -> None:
        """初始化。

        **依赖注入**（2026-10-27 修复）：事务管理器 / 参与方 / 引擎注册表由调用方（端点层，
        有请求上下文）注入——基座取用器需 FastAPI `Request`，服务层拿不到，故不能在此零参调用。

        Args:
            caller_service: 发起方服务键（写进 XA 全局事务，供 TM 审计）。
            manager: 事务管理器（缺省由端点注入）。
            participant: 事务参与方（缺省由端点注入）。
            engines: 引擎注册表（冲突预检只读查库用；缺省由端点注入）。
            service_client: 服务间调用客户端（拆分部署下跨服务种子转发给声明方进程执行）。
            service_catalog: 应用装配视图（装载注册后的服务目录快照；缺省按 `SERVICE_CATALOG` 判定）。
        """
        self._caller = caller_service
        self._manager: SeedTransactionManager | None = cast("SeedTransactionManager | None", manager)
        self._participant: SeedBranchRunner | None = cast("SeedBranchRunner | None", participant)
        self._engines: SeedEngineProvider | None = cast("SeedEngineProvider | None", engines)
        self._client = service_client
        self._service_catalog = service_catalog
        self._logger = get_logger("bms")

    def _load_records(self) -> ConcurrentStableList[SeedRecord]:
        """装载全部种子声明（本仓 `deploy/registry/*.toml` 自动发现；07B `04_02` 起无配置注入）。

        Returns:
            ConcurrentStableList[SeedRecord]: 种子记录合并视图。
        """
        load_product_manifests(ConcurrentStableList())
        return ConcurrentStableList(seed_catalog_view())

    def _skip_reason(self, record: SeedRecord) -> str:
        """取种子「不在本实例可执行」的理由（空串表示可执行）。

        三档口径（07B `02_07` 定稿）：未登记 / 已停用 / 服务目录投影为空（产品尚未上报）。
        本服务自己的种子恒可执行；无 `service` 声明的种子交给前置校验报错，不在此过滤。

        Args:
            record: 种子声明。

        Returns:
            str: 跳过理由；可执行返回空串。
        """
        if not record.service or record.service == self._caller:
            return ""
        records = self._service_catalog() if self._service_catalog is not None else service_catalog_view()
        state = service_state(record.service, records=records)
        if state == "enabled":
            return ""
        if state == "disabled":
            return f"执行服务已停用（{record.service} status 非 enabled）"
        if not records:
            return "服务目录投影为空（产品尚未向本实例上报声明）"
        return f"执行服务未登记（{record.service} 不在本实例服务目录）"

    def _validate_filters(self, request: SeedOrchestrationRequest) -> None:
        """校验环境 / 库类别 / 归属层级取值（非法即参数错误，CLI 退 64）。

        Args:
            request: 编排请求。

        Raises:
            ParamError: 取值越界。
        """
        if request.environment and request.environment not in _ENVIRONMENTS:
            raise ParamError(f"未知环境：{request.environment}（取值 {' / '.join(_ENVIRONMENTS)}）")
        for kind in request.kinds:
            if kind not in _DB_KINDS:
                raise ParamError(f"未知库类别：{kind}（取值 {' / '.join(_DB_KINDS)}）")
        for level in request.owner_levels:
            if level not in _OWNER_LEVELS:
                raise ParamError(f"未知归属层级：{level}（取值 {' / '.join(_OWNER_LEVELS)}）")

    async def _local_precheck_conflicts(self, plan: ConcurrentStableList[SeedPlanItem]) -> PrecheckResult:
        """只预检**本服务**计划项的数据冲突（别的单元由远程分支在执行时暴露）。

        Args:
            plan: 编排计划。

        Returns:
            PrecheckResult: 前置错误 / 冲突 / 告警 / 四态判定 / 结构化差异。
        """
        if self._engines is None:
            return PrecheckResult()
        local_plan: ConcurrentStableList[SeedPlanItem] = ConcurrentStableList(
            item for item in plan if not item.record.service or item.record.service == self._caller
        )
        return await precheck_conflicts(local_plan, engines=self._engines)

    async def orchestrate(self, request: SeedOrchestrationRequest) -> SeedOrchestrationResult:
        """执行编排：预检 → 排序 → 一个 XA 全局事务内串行执行 → 统一提交 / 整体回滚。

        Args:
            request: 编排请求。

        Returns:
            SeedOrchestrationResult: 编排结果（含逐项报告与退出码）。

        Raises:
            ParamError: 参数非法（`--only` / `--skip` / `--require` 引用不存在的种子）。
        """
        tenant = request.tenant or get_settings().platform_tenant.code
        environment = resolve_environment(request.environment)
        self._validate_filters(request)
        records = self._load_records()
        require = ConcurrentStableList(request.require)
        try:
            selected = select_seeds(
                records,
                only=ConcurrentStableList(request.only),
                skip=ConcurrentStableList(request.skip),
                require=require,
                environment=environment,
                db_kinds=ConcurrentStableList(request.kinds),
                owner_levels=ConcurrentStableList(request.owner_levels),
                with_demo=request.with_demo,
            )
        except SeedPrecheckError as exc:
            self._logger.error("seed_selection_rejected", detail=str(exc))
            return SeedOrchestrationResult(
                exit_code=EXIT_PRECHECK,
                errors=ConcurrentStableFrozenList((str(exc),)),
            )
        # 执行服务未接入本实例时的处置（07B `02_07` 定稿）：显式 skipped + 三档理由，不静默丢弃；
        # 被 `--require` 指名的种子一旦落在这三档里，则「强制前置不可兑现」——直接失败（退出码 3），
        # 不把「本该先完成却没做」的批次当成成功。
        skipped: ConcurrentStableList[tuple[SeedRecord, str]] = ConcurrentStableList()
        kept: ConcurrentStableList[SeedRecord] = ConcurrentStableList()
        for record in selected:
            reason = self._skip_reason(record)
            if reason:
                skipped.add((record, reason))
            else:
                kept.add(record)
        selected = kept
        skipped_names = ConcurrentStableSet(record.name for record, _ in skipped)
        blocked = ConcurrentStableList(name for name in require if name in skipped_names)
        if blocked:
            details = ConcurrentStableFrozenList(
                f"强制前置不可兑现：种子 {record.name}（{reason}）" for record, reason in skipped
            )
            self._logger.error("seed_require_unavailable", count=len(blocked))
            return SeedOrchestrationResult(
                exit_code=EXIT_PRECHECK,
                errors=ConcurrentStableFrozenList((*details,)),
                warnings=ConcurrentStableFrozenList(
                    f"--require 指名的种子不在可执行集合：{'、'.join(blocked)}",
                ),
            )
        if skipped:
            self._logger.info("seed_product_skipped", count=len(skipped))
        skipped_reports = ConcurrentStableFrozenList(
            SeedReport(name=record.name, source=record.source, status="skipped", note=reason)
            for record, reason in skipped
        )
        precheck = precheck_seeds(selected)
        if request.with_demo and environment == "prod":
            note = "演示资产已显式加载到生产环境（--with-demo），请核对执行报告与审计"
            self._logger.warning("seed_demo_in_prod", tenant=tenant)
            precheck.warnings.add(note)
        if precheck.errors:
            self._logger.error("seed_precheck_failed", count=len(precheck.errors))
            return SeedOrchestrationResult(
                exit_code=EXIT_PRECHECK,
                errors=ConcurrentStableFrozenList(precheck.errors),
                warnings=ConcurrentStableFrozenList(precheck.warnings),
            )
        # 统计探针（07B `03_03`）：取种子声明的目标表，须在记录装载后、执行前登记。
        # 只为**本地**种子登记（远端种子在声明方进程里采集；平台侧拿产品表推导会误报「未知表名」）。
        warnings = ConcurrentStableList(precheck.warnings)
        if self._participant is not None:
            local = ConcurrentStableList(item for item in selected if not item.service or item.service == self._caller)
            warnings.update(register_seed_stats(self._participant, local))
        plan = build_plan(selected, tenant=tenant, require=require)
        if request.dry_run:
            # 只读预检：不建表、不开事务；表未就绪按前置错误退 3（详设 §6）。
            checked = await self._local_precheck_conflicts(plan)
            if checked.errors:
                return SeedOrchestrationResult(
                    exit_code=EXIT_PRECHECK,
                    errors=ConcurrentStableFrozenList(checked.errors),
                    warnings=ConcurrentStableFrozenList(warnings),
                )
            if checked.conflicts:
                return SeedOrchestrationResult(
                    exit_code=EXIT_CONFLICT,
                    conflicts=ConcurrentStableFrozenList(checked.conflicts),
                    warnings=ConcurrentStableFrozenList(warnings),
                )
            warnings.update(checked.warnings)
            self._logger.info("seed_dry_run", count=len(plan), tenant=tenant)
            planned: ConcurrentStableList[SeedReport] = ConcurrentStableList()
            for item in plan:
                decision = checked.decisions.get(item.record.name, "")
                planned.add(
                    SeedReport(
                        name=item.record.name,
                        source=item.record.source,
                        status="skipped" if decision == Decision.SKIP.value else "planned",
                        decision=decision,
                        note="指纹与版本一致（将跳过）" if decision == Decision.SKIP.value else "",
                    )
                )
            planned.extend(skipped_reports)
            return SeedOrchestrationResult(
                exit_code=EXIT_OK,
                reports=ConcurrentStableFrozenList(planned),
                warnings=ConcurrentStableFrozenList(warnings),
            )
        # 结构前置阶段（07B `02_03`）：种子依赖表结构就绪，先幂等建表再播种。
        # 失败即中止，不进事务（退出码 3：编排前置错误）。
        structure_errors = await ensure_structure(plan, tenant=tenant)
        if structure_errors:
            self._logger.error("seed_structure_failed", count=len(structure_errors))
            return SeedOrchestrationResult(
                exit_code=EXIT_PRECHECK,
                errors=ConcurrentStableFrozenList(structure_errors),
                warnings=ConcurrentStableFrozenList(warnings),
            )
        # 数据冲突预检（详设 §3.5）：结构就绪之后、事务之前只读比对，一次看全全部冲突。
        # 只预检**本服务**计划项：别的单元（如 tenant）的库在 platform 进程里连只读查库也会被
        # 单元守卫拒（10008），其冲突由远程分支在执行时按本服务引擎自行暴露。
        checked = await self._local_precheck_conflicts(plan)
        if checked.errors:
            self._logger.error("seed_conflict_precheck_failed", count=len(checked.errors))
            return SeedOrchestrationResult(
                exit_code=EXIT_PRECHECK,
                errors=ConcurrentStableFrozenList(checked.errors),
                warnings=ConcurrentStableFrozenList(warnings),
            )
        warnings.update(checked.warnings)
        if checked.conflicts:
            self._logger.error("seed_conflicts_found", count=len(checked.conflicts))
            return SeedOrchestrationResult(
                exit_code=EXIT_CONFLICT,
                conflicts=ConcurrentStableFrozenList(checked.conflicts),
                warnings=ConcurrentStableFrozenList(warnings),
            )
        ledger_skipped: ConcurrentStableList[SeedReport] = ConcurrentStableList(
            SeedReport(
                name=item.record.name,
                source=item.record.source,
                status="skipped",
                decision=Decision.SKIP.value,
                note="指纹与版本一致（台账跳过）",
            )
            for item in plan
            if checked.decisions.get(item.record.name) == Decision.SKIP.value
        )
        active_plan: ConcurrentStableList[SeedPlanItem] = ConcurrentStableList(
            item for item in plan if checked.decisions.get(item.record.name) != Decision.SKIP.value
        )
        if not active_plan:
            merged = ConcurrentStableList(ledger_skipped)
            merged.extend(skipped_reports)
            return SeedOrchestrationResult(
                exit_code=EXIT_OK,
                reports=ConcurrentStableFrozenList(merged),
                warnings=ConcurrentStableFrozenList(warnings),
            )
        reports = await execute_plan(
            active_plan,
            tenant=tenant,
            caller_service=self._caller,
            timeout_seconds=request.timeout_seconds,
            branch_runner=self._participant,
            manager=self._manager,
            service_client=self._client,
        )
        for report in reports:
            report.decision = checked.decisions.get(report.name, "")
        await self._fill_retired(reports, active_plan)
        merged: ConcurrentStableList[SeedReport] = ConcurrentStableList(reports)
        merged.extend(ledger_skipped)
        merged.extend(skipped_reports)
        exit_code = EXIT_OK if all(report.status in ("ok", "skipped") for report in merged) else EXIT_EXECUTE
        return SeedOrchestrationResult(
            exit_code=exit_code,
            reports=ConcurrentStableFrozenList(merged),
            warnings=ConcurrentStableFrozenList(warnings),
        )

    async def _fill_retired(
        self, reports: ConcurrentStableFrozenList[SeedReport], plan: ConcurrentStableList[SeedPlanItem]
    ) -> None:
        """提交后从台账回填「清退」计数（不扩 XA 分支协议）。

        只回填**本服务**、本次 `ok` 的项：`retired` 由执行器单独计数并落台账，统计探针按存活行
        快照求差算不出软删除行（16-2 详设 §3.4）。

        Args:
            reports: 逐项执行报告（原地写入 `retired`）。
            plan: 本次执行的计划项（取库键与归属服务）。
        """
        if self._engines is None:
            return
        for item in plan:
            if item.record.service and item.record.service != self._caller:
                continue
            target = next((report for report in reports if report.name == item.record.name), None)
            if target is None or target.status != "ok":
                continue
            engine = await self._engines.get(item.db_key, read_only=True)
            async with engine.connect() as connection:
                target.retired = await read_retired_count(cast("Executable", connection), target.name)
