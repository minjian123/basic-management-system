"""种子统一编排器（07B `02_03`）：一套装载 + 一个 XA 全局事务。

**核心口径**（用户拍板）：平台种子与产品种子走同一套装载注册机制，由平台统一编排，
在**一个 XA 全局事务**内**串行**执行、统一提交或整体回滚——既杜绝「产品 A 执行到一半、
产品 B 读到半成品」，也杜绝「A 成功、B 失败后 A 无法回滚留下脏数据」。

流程：冲突预检（事务外）→ 拓扑排序 → 派生分支 → 串行 execute_branch → 统一 commit / 整体 rollback。

**分支粒度**：每种子一个 XA 分支；**严格串行**——前一分支 `prepared` 完成才开下一分支，
同一时刻只有一个分支在执行，无并发干扰、无互锁。

**入口契约**：沿用既有分支处理器范式 `async def entry(session, args) -> None`
（`bms_core.transaction.base::BranchHandler`），不新增第二套执行范式。
"""

import hashlib
import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any, Protocol, cast

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.config import get_settings
from bms_core.core.exceptions import ConfigError, ParamError
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseDataContract
from bms_core.seed.diff import SeedDiff, SeedDiffReport, diff_row
from bms_core.seed.fingerprint import seed_fingerprint
from bms_core.seed.ledger import read_ledger
from bms_core.seed.state import Decision, Verdict, decide
from bms_core.services.module_registry import SeedRecord
from bms_core.tenant.seed.contract import ExpectedRow
from bms_core.transaction.base import (
    BRANCH_PREPARED,
    MAX_BRANCH_ID_LENGTH,
    TXN_COMMITTED,
    BranchOp,
    BranchSpec,
    BranchStats,
    GlobalTransaction,
)

__all__ = [
    "DEMO_SOURCE",
    "EXIT_CONFLICT",
    "EXIT_EXECUTE",
    "EXIT_OK",
    "EXIT_PRECHECK",
    "EXIT_USAGE",
    "ExpectedRow",
    "PrecheckResult",
    "SeedBranch",
    "SeedPlanItem",
    "SeedPrecheckError",
    "SeedReport",
    "branch_id_of",
    "build_group_ops",
    "detect_cycles",
    "expand_db_key",
    "expected_rows_of",
    "group_plan",
    "precheck_conflicts",
    "precheck_seeds",
    "resolve_environment",
    "select_seeds",
    "topological_order",
]

DEMO_SOURCE = "demo"
"""演示资产声明方标识（`deploy/registry/demo.toml` 的 `product_key`）。

演示种子**只由 `--with-demo` 显式选中**，与环境无关；`environments` 只作清单标记与
第二重约束，避免「环境变量未设时默认装载演示资产」。
"""

EXIT_OK = 0
"""全部成功（含 skipped）。"""

EXIT_CONFLICT = 1
"""数据冲突（预检发现异值，未进入事务）。"""

EXIT_EXECUTE = 2
"""执行失败（分支 rejected / 抛异常 / commit 失败 / 超时），已整体回滚。"""

EXIT_PRECHECK = 3
"""编排前置错误（结构未就绪 / 选种为空 / 强制前置不可兑现 / 入口不可解析）。"""

EXIT_USAGE = 64
"""参数错误（`EX_USAGE`；避开 argparse 缺省的 2，防与「执行失败」混淆）。"""


class SeedPrecheckError(ParamError):
    """选种 / 强制前置不可兑现（退 3；与「参数写错」的 64 区分）。"""


DEFAULT_TIMEOUT_SECONDS = 300.0
"""全局事务超时（秒）：防长锁窗口挂死。"""


class SeedEngineProvider(Protocol):
    """只读预检所需的引擎提供者契约（生产为 `EngineRegistry`）。

    只声明 `get`（异步引擎）：同步引擎（`get_sync`）在生产异步驱动上须换驱动并绕线程池，
    既多开销又曾是 `MissingGreenlet` 的来源，故预检只用异步路径。
    """

    async def get(self, db_key: str, *, read_only: bool = False) -> AsyncEngine:
        """取异步引擎。

        Args:
            db_key: 数据源键。
            read_only: 是否只读。

        Returns:
            AsyncEngine: 异步引擎。
        """
        ...


class SeedBranchRunner(Protocol):
    """分支执行器契约（编排器只需这两个方法；生产为 `XaTransactionParticipant`）。"""

    async def execute_branch_with_stats(
        self, *, xid: str, db_key: str, ops: ConcurrentStableList[BranchOp]
    ) -> tuple[str, BranchStats]:
        """执行分支并返回逐项统计。

        Args:
            xid: 分支事务标识。
            db_key: 目标库键。
            ops: 分支操作清单。

        Returns:
            tuple[str, BranchStats]: （分支状态, 逐项统计）。
        """
        ...


class SeedTransactionManager(Protocol):
    """事务管理器契约（编排器只需这三步；生产为 `XaTransactionManager`）。"""

    async def begin(
        self,
        *,
        caller_service: str,
        branches: ConcurrentStableList[BranchSpec],
        timeout_seconds: float | None = None,
    ) -> GlobalTransaction:
        """开启全局事务。

        Args:
            caller_service: 发起方服务键。
            branches: 分支声明。
            timeout_seconds: 全局提交截止（秒）。

        Returns:
            GlobalTransaction: 全局事务快照。
        """
        ...

    async def commit(self, global_txn_id: str) -> GlobalTransaction:
        """请求提交。

        Args:
            global_txn_id: 全局事务标识。

        Returns:
            GlobalTransaction: 提交后的快照。
        """
        ...

    async def rollback(self, global_txn_id: str) -> GlobalTransaction:
        """请求回滚。

        Args:
            global_txn_id: 全局事务标识。

        Returns:
            GlobalTransaction: 回滚后的快照。
        """
        ...


@dataclass
class SeedPlanItem(BaseDataContract):
    """编排计划中的一项（一个种子 + 其派生分支）。"""

    record: SeedRecord
    """种子记录（声明）。"""

    branch_id: str
    """XA 分支标识（种子名哈希前 16 位）。"""

    db_key: str
    """展开后的目标库键。"""


@dataclass
class SeedBranch(BaseDataContract):
    """分支执行单元：**相邻**同（执行服务, 库键）的种子合并为一次分支请求。

    合并后同一分支内按计划顺序执行——同库后置种子能看见前置种子的未提交写入（XA 分支之间不可见）。
    """

    branch_id: str
    """XA 分支标识（取组内首项，单种子分支与计划项一致）。"""

    service: str
    """执行服务键（组内相同）。"""

    db_key: str
    """展开后的目标库键（组内相同）。"""

    items: ConcurrentStableFrozenList[SeedPlanItem]
    """组内计划项（按计划顺序）。"""


@dataclass
class SeedReport(BaseDataContract):
    """逐项执行报告（一项一种子）。"""

    name: str
    """种子名。"""

    source: str
    """来源（`platform` / 产品键）。"""

    status: str = "pending"
    """状态（`pending` / `ok` / `skipped` / `rolled_back` / `failed` / `not_executed`）。"""

    created: int = 0
    """新建行数（编排器执行前后对比采集）。"""

    updated: int = 0
    """更新行数。"""

    skipped: int = 0
    """跳过行数。"""

    conflicts: int = 0
    """冲突行数（预检阶段已列出明细）。"""

    retired: int = 0
    """清退行数（`retirable` 清单外软删除；提交后从台账回填）。"""

    decision: str = ""
    """四态判定（`execute` / `skip` / `version_only` / `conflict`；空表示未判）。"""

    note: str = ""
    """说明（失败原因 / 跳过理由）。"""


@dataclass
class PrecheckResult(BaseDataContract):
    """预检结果（事务外）。"""

    errors: ConcurrentStableList[str] = dataclass_field(default_factory=lambda: ConcurrentStableList())
    """前置错误（重名 / 环 / 依赖 / 前缀 / 入口）。"""

    conflicts: ConcurrentStableList[str] = dataclass_field(default_factory=lambda: ConcurrentStableList())
    """数据冲突明细（键 + 现有值 + 期望值）。"""

    warnings: ConcurrentStableList[str] = dataclass_field(default_factory=lambda: ConcurrentStableList())
    """警示（不阻断）。"""

    decisions: ConcurrentStableDict[str, str] = dataclass_field(default_factory=lambda: ConcurrentStableDict())
    """种子名 → 四态判定（供计划剔除、dry-run 展示与报告回填）。"""

    diffs: ConcurrentStableList[SeedDiffReport] = dataclass_field(default_factory=lambda: ConcurrentStableList())
    """结构化差异报告（拒绝项；文本摘要另进 `conflicts`）。"""


def branch_id_of(name: str) -> str:
    """取种子名派生的 XA 分支标识（`sha1(name)[:16]`）。

    **为什么用哈希**：`branch_id` 上限 `MAX_BRANCH_ID_LENGTH`（16 字符），种子名可能超长；
    哈希保证长度合规且稳定。报告与日志仍用种子名，不用分支标识。

    Args:
        name: 种子名。

    Returns:
        str: 分支标识（16 位十六进制）。
    """
    return hashlib.sha1(name.encode("utf-8")).hexdigest()[:MAX_BRANCH_ID_LENGTH]


def expand_db_key(db_key: str, *, tenant: str) -> str:
    """展开 `db_key` 中的租户占位。

    Args:
        db_key: 声明中的库键（可能含租户占位）。
        tenant: 目标租户码。

    Returns:
        str: 展开后的库键。
    """
    return db_key.replace("{" + "tenant" + "}", tenant)


def resolve_environment(explicit: str = "") -> str:
    """解析生效环境：显式参数 → 进程 `BMS_ENV` → 配置 `[app].env`（最终缺省 `dev`）。

    **为什么不能只读进程环境变量**：CLI 未设 `--env` 且进程未注入 `BMS_ENV` 时会得到空串，
    `select_seeds` 将按「不限制」处理，演示资产（以及 dev-only 种子）会被默认选中。统一走本
    函数后，报告与运行时实际环境一致。

    Args:
        explicit: 显式环境（`--env` / 请求体）；空串表示未指定。

    Returns:
        str: 生效环境（`dev` / `test` / `prod`）。
    """
    if explicit:
        return explicit
    env = os.environ.get("BMS_ENV", "").strip()
    if env:
        return env
    return get_settings().app.env


def select_seeds(
    records: ConcurrentStableList[SeedRecord],
    *,
    only: ConcurrentStableList[str],
    skip: ConcurrentStableList[str],
    require: ConcurrentStableList[str],
    environment: str = "",
    db_kinds: ConcurrentStableList[str] | None = None,
    owner_levels: ConcurrentStableList[str] | None = None,
    with_demo: bool = False,
) -> ConcurrentStableList[SeedRecord]:
    """按环境 / 库类别 / 归属层级与 `--only` / `--skip` / `--require` 筛选执行集合。

    `--only` **不自动补依赖**（显式优于隐式）；`--require` 的目标若不在集合内即拒（约束须可兑现）。

    **演示资产硬隔离**（16-6）：来源为 `demo` 的种子只有 `with_demo=True` 才选，与环境无关；
    `environments` 只作清单标记与第二重约束。这样即使 `BMS_ENV` 未设、环境为空，也不会
    默认装载演示租户 / 演示身份源 / 演示客户端。

    Args:
        records: 全部种子记录。
        only: 只执行这些（空表示不限制）。
        skip: 跳过这些。
        require: 必须在本批之前完成（空表示无人工强制）。
        environment: 当前环境（空表示不做环境过滤；非演示种子适用）。
        db_kinds: 目标库类别集合（空表示不限制）。
        owner_levels: 归属层级集合（空表示不限制）。
        with_demo: 是否显式加载演示资产（来源 `demo`）。

    Returns:
        ConcurrentStableList[SeedRecord]: 执行集合（保持登记序）。

    Raises:
        ParamError: 引用不存在的种子名，或筛选结果为空。
        SeedPrecheckError: 演示种子未显式开启 / 强制前置不可兑现。
    """
    names = ConcurrentStableList(record.name for record in records)
    for label, group in (("--only", only), ("--skip", skip), ("--require", require)):
        for name in group:
            if name not in names:
                raise ParamError(f"{label} 引用了不存在的种子：{name}")
    if not with_demo:
        demo_names = ConcurrentStableSet(record.name for record in records if record.source == DEMO_SOURCE)
        blocked = ConcurrentStableList(name for name in (*only, *require) if name in demo_names)
        if blocked:
            raise SeedPrecheckError(f"演示种子须显式加载：{'、'.join(blocked)}（请加 --with-demo）")
    selected = ConcurrentStableList(
        record
        for record in records
        if (not only or record.name in only)
        and record.name not in skip
        and _match_environment(record, environment=environment, with_demo=with_demo)
        and _match_scope(record, db_kinds=db_kinds, owner_levels=owner_levels)
    )
    if not selected and (only or environment or (db_kinds and len(db_kinds)) or (owner_levels and len(owner_levels))):
        raise SeedPrecheckError("选种结果为空（请检查环境 / 库类别 / 归属层级 / --only 条件）")
    selected_names = ConcurrentStableList(record.name for record in selected)
    for name in require:
        if name not in selected_names:
            raise SeedPrecheckError(f"--require 的目标不在执行集合内：{name}")
    # 强制前置的依赖闭包必须可兑现（详设 §3.6.5）：require 项的 after 依赖若不在本批，
    # 提升后仍无法保证「在本批全部之前完成」，故直接拒绝而非静默降级。
    for name in require:
        record = next(item for item in selected if item.name == name)
        for dependency in record.after:
            if dependency not in selected_names:
                raise SeedPrecheckError(
                    f"--require 的目标 {name} 依赖的种子不在执行集合内：{dependency}"
                    f"（强制前置须可兑现，请一并 --only 选中或去掉 --skip）"
                )
    return selected


def seed_db_kind(record: SeedRecord) -> str:
    """取种子的目标库类别（声明优先，空则按 `db_key` 前缀派生）。"""
    return record.db_kind or record.db_key.split("_", 1)[0]


def _match_environment(record: SeedRecord, *, environment: str, with_demo: bool) -> bool:
    """环境筛选：演示种子只认 `with_demo`；非演示种子按 `environments` 匹配。"""
    if record.source == DEMO_SOURCE:
        return with_demo
    if not environment:
        return True
    if not record.environments:
        return True
    return environment in record.environments


def _match_scope(
    record: SeedRecord,
    *,
    db_kinds: ConcurrentStableList[str] | None,
    owner_levels: ConcurrentStableList[str] | None,
) -> bool:
    """库类别与归属层级筛选（空集合表示不限制）。"""
    if db_kinds and len(db_kinds) and seed_db_kind(record) not in db_kinds:
        return False
    return not (owner_levels and len(owner_levels) and record.owner_level not in owner_levels)


def require_closure(
    records: ConcurrentStableList[SeedRecord], require: ConcurrentStableList[str]
) -> ConcurrentStableFrozenList[str]:
    """展开 `--require` 的依赖闭包（含被 require 项自身的传递依赖）。

    强制前置项要「在本批全部之前完成」，其自身依赖也必须同在该组内，否则优先级会压过依赖正确性。

    Args:
        records: 执行集合（已筛选）。
        require: 被 require 的种子名。

    Returns:
        ConcurrentStableFrozenList[str]: 强制前置组的种子名（含传递依赖）。
    """
    by_name = {record.name: record for record in records}
    closure: ConcurrentStableList[str] = ConcurrentStableList()
    pending: ConcurrentStableList[str] = ConcurrentStableList(require)
    while pending:
        name = pending.pop(0)
        if name in closure or name not in by_name:
            continue
        closure.add(name)
        for dependency in by_name[name].after:
            if dependency not in closure:
                pending.add(dependency)
    return ConcurrentStableFrozenList(closure)


def detect_cycles(records: ConcurrentStableList[SeedRecord]) -> ConcurrentStableList[str]:
    """检测 `after` 依赖环。

    Args:
        records: 种子记录。

    Returns:
        ConcurrentStableList[str]: 环上的种子名（空表示无环）。
    """
    graph: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
    known = {record.name for record in records}
    for record in records:
        graph.set(record.name, ConcurrentStableList(item for item in record.after if item in known))
    visiting: ConcurrentStableDict[str, bool] = ConcurrentStableDict()
    visited: ConcurrentStableDict[str, bool] = ConcurrentStableDict()
    path: ConcurrentStableList[str] = ConcurrentStableList()
    cycle: ConcurrentStableList[str] = ConcurrentStableList()

    def _walk(node: str) -> bool:
        """深度优先：命中回边即记录环并短路。

        Args:
            node: 当前节点。

        Returns:
            bool: 发现环为 True。
        """
        if visiting.get(node):
            start = path.index(node) if node in path else 0
            cycle.update(path[start:])
            return True
        if visited.get(node):
            return False
        visiting.set(node, True)
        path.add(node)
        for dep in graph.get(node) or ConcurrentStableList():
            if _walk(dep):
                return True
        path.remove(node)
        visiting.set(node, False)
        visited.set(node, True)
        return False

    for record in records:
        if _walk(record.name):
            break
    return cycle


def topological_order(records: ConcurrentStableList[SeedRecord]) -> ConcurrentStableList[SeedRecord]:
    """按 `after` 拓扑排序（同层按登记序稳定）。

    Args:
        records: 种子记录（已确认无环）。

    Returns:
        ConcurrentStableList[SeedRecord]: 执行顺序。
    """
    remaining = ConcurrentStableList(records)
    ordered: ConcurrentStableList[SeedRecord] = ConcurrentStableList()
    done: ConcurrentStableDict[str, bool] = ConcurrentStableDict()
    known = {record.name for record in records}
    while remaining:
        progressed = False
        for record in list(remaining):
            deps = [item for item in record.after if item in known]
            if all(done.get(dep) for dep in deps):
                ordered.add(record)
                done.set(record.name, True)
                remaining.remove(record)
                progressed = True
        if not progressed:
            break
    return ordered


def precheck_seeds(records: ConcurrentStableList[SeedRecord]) -> PrecheckResult:
    """事务**外**的前置校验：重名 / 环 / 依赖缺失 / 字段缺失 / 入口可解析。

    **为什么在事务外**：快速失败、一次看全、不浪费 XA 开销（详设 §3.5）。
    数据冲突（异值）另由 `precheck_conflicts` 承担（需连库）。

    Args:
        records: 全部种子记录（合并视图）。

    Returns:
        PrecheckResult: 前置错误与警示。
    """
    result = PrecheckResult()
    known = {record.name for record in records}
    seen: ConcurrentStableDict[str, SeedRecord] = ConcurrentStableDict()
    for record in records:
        existing = seen.get(record.name)
        if existing is not None:
            if existing != record:
                result.errors.add(f"种子重名且声明不一致：{record.name}")
            continue
        seen.set(record.name, record)
        if not record.service:
            result.errors.add(f"种子 {record.name}：缺少执行服务声明（service）")
        if not record.db_key:
            result.errors.add(f"种子 {record.name}：缺少分支目标库声明（db_key）")
        for dep in record.after:
            if dep not in known:
                result.errors.add(f"种子 {record.name}：依赖的种子不存在（after → {dep}）")
    cycle = detect_cycles(records)
    if cycle:
        result.errors.add(f"种子依赖成环：{' → '.join(cycle)}")
    return result


def _module_exists(dotted: str) -> bool:
    """判断点分模块是否存在（顶层包不存在即 False，不抛错）。

    Args:
        dotted: 点分模块路径。

    Returns:
        bool: 存在返回 True。
    """
    import importlib.util

    top = dotted.split(".")[0]
    try:
        return importlib.util.find_spec(top) is not None
    except ModuleNotFoundError:
        return False


def expected_rows_of(record: SeedRecord) -> ConcurrentStableList[ExpectedRow]:
    """取某个种子的期望行（实现模块**可选**暴露 `expected_rows()`）。

    Args:
        record: 种子记录。

    Returns:
        ConcurrentStableList[ExpectedRow]: 期望行（未实现 / 不可导入时为空列表）。
    """
    import importlib

    # 模块不可导入 = 该种子不提供期望行（**能力探测**，不是吞异常降级）：入口可解析性已由
    # `precheck_seeds` 在事务外校验并报错，故这里只判存在性、不捕获导入期异常。
    if not _module_exists(record.module):
        return ConcurrentStableList()
    module = importlib.import_module(record.module)
    factory = getattr(module, "expected_rows", None)
    if not callable(factory):
        return ConcurrentStableList()
    rows: object = factory()
    return ConcurrentStableList(cast("Iterable[ExpectedRow]", rows))


def _compare_row(existing: object, expected: ExpectedRow) -> ConcurrentStableList[str]:
    """比对现有行与期望值，返回不一致的字段明细。

    Args:
        existing: 数据库现有行（ORM 行或同构对象）。
        expected: 期望行。

    Returns:
        ConcurrentStableList[str]: 不一致明细（空表示全部一致）。
    """
    diffs: ConcurrentStableList[str] = ConcurrentStableList()
    for column, want in expected.values.items():
        actual = getattr(existing, column, None)
        if actual != want:
            diffs.add(f"{column}：现有 {actual!r} / 期望 {want!r}")
    return diffs


async def precheck_conflicts(
    plan: ConcurrentStableList[SeedPlanItem],
    *,
    engines: SeedEngineProvider,
) -> PrecheckResult:
    """事务**外**的数据冲突预检（详设 §3.5）：按数据文件行 / 期望行只读比对目标表。

    **为什么在事务外**：快速失败、一次看全、不浪费 XA 开销。**为什么在结构前置之后**：
    表须先就绪才能查（故调用点在 `ensure_structure` 之后、`TM.begin()` 之前）。

    **为什么走异步引擎**：本函数运行在异步请求路径内。同步引擎（`get_sync`）在 MySQL 上须
    额外换驱动 + 线程池，既多一层开销又曾因异步方言误用触发 `MissingGreenlet`
    （07C `11_02` 部署复现）。只读比对用异步引擎即可，与事务内的执行路径同源。

    **数据种子按 policy 分流**（详设 §4）：`correct` / `retirable` 的已有行与声明不一致判冲突
    （跳过 `preserve` 列、`update_when` 不满足的行不判）；`insert_only` 命中即跳过、不覆盖客户
    改动，漂移只记告警。`$ref` 解析不到 / 表或列未登记一律 fail-closed 计入冲突。

    Args:
        plan: 编排计划（已展开库键）。
        engines: 异步引擎提供者（具备 `get(db_key, read_only=...)`；生产为 `EngineRegistry`）。

    Returns:
        PrecheckResult: `conflicts` 为阻断项（退 1）、`warnings` 为不阻断的漂移、
        `errors` 为目标库结构不可查等前置错误（退 3）。
    """
    result = PrecheckResult()
    for item in plan:
        if item.record.kind == "data":
            await _precheck_data_seed(item, engines=engines, result=result)
            continue
        verdict, first = await _precheck_code_seed(item, engines=engines, result=result)
        if verdict is not None and verdict.decision is Decision.CONFLICT:
            continue
        rows = expected_rows_of(item.record)
        if not rows or not first:
            continue
        engine = await engines.get(item.db_key, read_only=True)
        async with engine.connect() as connection:
            for expected in rows:
                found = await _fetch_row(connection, expected)
                if found is None:
                    continue
                diffs = _compare_row(found, expected)
                if diffs:
                    key_text = "、".join(f"{column}={value!r}" for column, value in expected.key.items())
                    result.conflicts.add(
                        f"种子 {item.record.name}：{expected.table}（{key_text}）与声明不一致 → {'；'.join(diffs)}"
                    )
    return result


async def _precheck_data_seed(
    item: SeedPlanItem,
    *,
    engines: SeedEngineProvider,
    result: PrecheckResult,
) -> None:
    """按数据文件行做只读冲突预检（`kind=data`），并叠四态判定。

    口径（16-2 详设 §4 + 16-3 详设 §4）：

    - 先按「声明指纹 + 台账版本」判四态：`SKIP` 直接跳过；`CONFLICT`（内容变但版本未升 /
      版本回退）拒绝并输出结构化差异；
    - 行级漂移的阻断按「首次应用 / 版本已升」分流：**首次应用**沿用 16-2 口径
      （`correct` / `retirable` 漂移退 1、`insert_only` 只告警）；**版本已升**属预期变更，
      漂移只记告警（执行时按声明校正），不阻断。

    Args:
        item: 编排计划项。
        engines: 异步引擎提供者。
        result: 预检结果收集器（原地写入）。
    """
    from sqlalchemy.exc import SQLAlchemyError

    from bms_core.seed.datafile import DataFileError, data_seed_path, load_data_file
    from bms_core.seed.ledger import Executable

    record = item.record
    try:
        package = load_data_file(data_seed_path(record.data_file))
    except DataFileError as exc:
        result.conflicts.add(f"种子 {record.name}：数据文件非法 → {exc}")
        return
    if not package.rows:
        return
    try:
        fingerprint = seed_fingerprint(record, package)
    except ParamError as exc:  # pragma: no cover - 数据文件解析已拒绝不支持的值类型，本分支为防御
        result.conflicts.add(f"种子 {record.name}：指纹计算失败 → {exc}")
        return
    try:
        engine = await engines.get(item.db_key, read_only=True)
        async with engine.connect() as connection:
            applied = await read_ledger(cast("Executable", connection), record.name)
            verdict = decide(applied=applied, content_hash=fingerprint, declared_version=record.declared_version)
            result.decisions.set(record.name, verdict.decision.value)
            if verdict.decision is Decision.SKIP:
                return
            report, failures = await _collect_data_diff(connection, record, package)
            for failure in failures:
                result.conflicts.add(failure)
            if verdict.decision is Decision.CONFLICT:
                _record_conflict(result, report, verdict_reason=verdict.reason)
                return
            # 版本已升 / 首次应用：漂移是否阻断按 policy 与是否首次应用分流。
            # **只看已有行的逐列差异**：缺失行是首次应用的正常现象，不构成冲突。
            blocking = applied is None and record.policy != "insert_only"
            if blocking and report.diffs:
                _record_conflict(result, report, verdict_reason="首次应用，库中已有行与声明不一致")
                return
            suffix = "（insert_only 不覆盖）" if record.policy == "insert_only" else "（按声明校正）"
            for line in report.render():
                result.warnings.add(f"{line}{suffix}")
    except (SQLAlchemyError, ConfigError) as exc:
        result.errors.add(f"种子 {record.name}：目标库结构不可查（{item.db_key}）→ {type(exc).__name__}: {exc}")


async def _precheck_code_seed(
    item: SeedPlanItem,
    *,
    engines: SeedEngineProvider,
    result: PrecheckResult,
) -> tuple[Verdict | None, bool]:
    """按「声明指纹 + 台账」判代码种子（`kind=code`）的四态。

    代码种子的指纹只覆盖声明要素（不含代码行为），故 `CONFLICT` 只可能是声明要素变化
    （policy / preserve / tables / 归属 / 库键），没有行值差异可列。

    Args:
        item: 编排计划项。
        engines: 异步引擎提供者。
        result: 预检结果收集器（原地写入）。

    Returns:
        tuple[Any, bool]: （判定结论，`None` 表示目标库结构不可查；是否首次应用）。
    """
    from sqlalchemy.exc import SQLAlchemyError

    from bms_core.seed.ledger import Executable

    record = item.record
    try:
        fingerprint = seed_fingerprint(record)
    except ParamError as exc:  # pragma: no cover - 声明装载校验已保证字段可规范化，本分支为防御
        result.conflicts.add(f"种子 {record.name}：指纹计算失败 → {exc}")
        return None, False
    try:
        engine = await engines.get(item.db_key, read_only=True)
        async with engine.connect() as connection:
            applied = await read_ledger(cast("Executable", connection), record.name)
            verdict = decide(applied=applied, content_hash=fingerprint, declared_version=record.declared_version)
            result.decisions.set(record.name, verdict.decision.value)
            if verdict.decision is Decision.CONFLICT:
                result.conflicts.add(f"种子 {record.name}：{verdict.reason}（声明要素变化，无行值差异）")
            return verdict, applied is None
    except (SQLAlchemyError, ConfigError) as exc:
        result.errors.add(f"种子 {record.name}：目标库结构不可查（{item.db_key}）→ {type(exc).__name__}: {exc}")
        return None, False


def _record_conflict(result: PrecheckResult, report: SeedDiffReport, *, verdict_reason: str) -> None:
    """把结构化差异写进预检结果（结构化字段 + 文本摘要）。

    Args:
        result: 预检结果收集器。
        report: 结构化差异报告。
        verdict_reason: 四态判定理由（拼在摘要末尾，说明为何拒绝）。
    """
    result.diffs.add(report)
    rendered = report.render()
    if not rendered:
        result.conflicts.add(f"种子 {report.name}：{verdict_reason}（声明要素变化，无行值差异）")
        return
    for line in rendered:
        result.conflicts.add(f"{line}（{verdict_reason}）")


def _row_identity(table: str, key: ConcurrentStableFrozenDict[str, object]) -> str:
    """把「表名 + 自然键」规范化为比对用字符串（包内引用判据的键）。

    Args:
        table: 表名。
        key: 自然键映射（值可能是标量或 `$ref` 解出的内容）。

    Returns:
        str: 规范化标识（同键恒同串）。
    """
    payload = json.dumps(
        {str(column): value for column, value in key.items()},
        sort_keys=True,
        ensure_ascii=False,
        default=repr,
    )
    return f"{table}\u0000{payload}"


def _iter_refs(value: object) -> ConcurrentStableList[object]:
    """递归取出值里嵌套的全部 `$ref` 节点（映射 / 列表内任意深度）。

    Args:
        value: 行内取值（键 / 值 / 行级条件均可）。

    Returns:
        ConcurrentStableList[object]: `DataRef` 列表。
    """
    from bms_core.seed.datafile import DataRef

    refs: ConcurrentStableList[object] = ConcurrentStableList()
    if isinstance(value, DataRef):
        refs.add(value)
    elif isinstance(value, Mapping):
        for nested in cast("Mapping[str, object]", value).values():
            refs.extend(_iter_refs(nested))
    elif isinstance(value, (list, tuple)):
        for nested in cast("Iterable[object]", value):
            refs.extend(_iter_refs(nested))
    return refs


def _declared_row_indexes(rows: Iterable[object]) -> ConcurrentStableDict[str, int]:
    """取本数据包已声明行的首次出现位置（同包 `$ref` 的解析依据）。

    Args:
        rows: 数据文件行（按文件顺序）。

    Returns:
        ConcurrentStableDict[str, int]: 「表 + 自然键」标识 → 首次出现序号。
    """
    from bms_core.seed.datafile import DataRow

    indexes: ConcurrentStableDict[str, int] = ConcurrentStableDict()
    for position, row in enumerate(rows):
        if not isinstance(row, DataRow):
            continue
        identity = _row_identity(row.table, row.key)
        if indexes.get(identity) is None:
            indexes.set(identity, position)
    return indexes


def _refs_declared_in_package(
    row: object,
    declared: ConcurrentStableDict[str, int],
    *,
    position: int,
) -> bool:
    """判断该行是否引用了**本包前序行**（此时库中查不到属正常，不能判冲突）。

    口径（2026-12-14）：`kind=data` 的包内自引用（如 `seed-menu` 的 `sys_business_i18n.mid`
    指向同包先插入的 `sys_business` 行）在空库首装必然解析不到；预检只对「库里也没有、包内
    也没声明」的引用 fail-closed，包内前序引用一律放行（值差异留执行期按声明校正）。

    Args:
        row: 数据文件行。
        declared: 本包已声明行的位置索引。
        position: 当前行在包内的序号。

    Returns:
        bool: 存在指向本包前序行的引用返回 True。
    """
    from bms_core.seed.datafile import DataRow

    if not isinstance(row, DataRow):
        return False
    for ref in _iter_refs(row.key) + _iter_refs(row.values) + _iter_refs(row.update_when):
        table = getattr(ref, "table", "")
        key = getattr(ref, "key", None)
        if not isinstance(key, ConcurrentStableFrozenDict):
            continue
        target = declared.get(_row_identity(str(table), cast("ConcurrentStableFrozenDict[str, object]", key)))
        if target is not None and target < position:
            return True
    return False


async def _collect_data_diff(
    connection: AsyncConnection,
    record: SeedRecord,
    package: object,
) -> tuple[SeedDiffReport, ConcurrentStableList[str]]:
    """比对数据文件全部行与库中现状，汇总结构化差异与 fail-closed 明细。

    Args:
        connection: 只读异步连接。
        record: 种子声明（取 policy / preserve）。
        package: 数据文件解析结果。

    Returns:
        tuple[SeedDiffReport, ConcurrentStableList[str]]: （结构化差异, 结构失败明细）。
        结构失败含表未登记 / 列不存在 / 既不在库也不在本包的 `$ref`，调用方按 fail-closed 计冲突。
    """
    from sqlalchemy import and_, select

    from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableFrozenList
    from bms_core.seed.datafile import DataPackage, DataRow

    data: DataPackage = cast("DataPackage", package)
    diffs: ConcurrentStableList[SeedDiff] = ConcurrentStableList()
    missing: ConcurrentStableList[ConcurrentStableFrozenDict[str, object]] = ConcurrentStableList()
    failures: ConcurrentStableList[str] = ConcurrentStableList()
    declared = _declared_row_indexes(data.rows)
    for position, row in enumerate(data.rows):
        item: DataRow = row
        key_text = "、".join(f"{column}={value!r}" for column, value in item.key.items())
        table = _table_for(item.table)
        if table is None:
            failures.add(
                f"种子 {record.name}：{item.table}（{key_text}）引用了未登记的表（fail-closed，模型未导入或表名写错）"
            )
            continue
        invalid = _invalid_columns(table, item)
        if invalid:
            failures.add(f"种子 {record.name}：{invalid}")
            continue
        if _refs_declared_in_package(item, declared, position=position):
            # 同包前序行引用：目标行由本包先插入，库中（尤其空库首装）必然查不到，不能判冲突。
            # 该行的值差异留给执行期按声明校正，预检只登记为「待新增」。
            missing.add(ConcurrentStableFrozenDict(dict(item.key)))
            continue
        try:
            resolved_key = await _resolve_mapping_for_check(item.key, connection)
            resolved = await _resolve_mapping_for_check(item.values, connection)
            resolved_guard = await _resolve_mapping_for_check(item.update_when, connection)
        except ParamError as exc:
            failures.add(f"种子 {record.name}：{item.table}（{key_text}）{exc}")
            continue
        condition = and_(
            *(table.c[column] == value for column, value in resolved_key.items()),
            table.c["deleted_at"].is_(None),
        )
        found = (await connection.execute(select(table).where(condition).limit(1))).first()
        if found is None:
            missing.add(ConcurrentStableFrozenDict(dict(item.key)))
            continue
        if resolved_guard and not _guard_holds_row(found, resolved_guard):
            continue
        preserve: ConcurrentStableFrozenList[str] = item.preserve or ConcurrentStableFrozenList(record.preserve)
        diffs.extend(
            diff_row(
                table=item.table,
                key=ConcurrentStableFrozenDict(dict(resolved_key)),
                declared=ConcurrentStableFrozenDict(resolved),
                db_row=ConcurrentStableFrozenDict(cast("Mapping[str, object]", cast("Any", found)._mapping)),
                preserve=preserve,
            )
        )
    unexpected = await _collect_unexpected_rows(connection, record, data)
    return (
        SeedDiffReport(
            name=record.name,
            diffs=ConcurrentStableFrozenList(diffs),
            missing_rows=ConcurrentStableFrozenList(missing),
            unexpected_rows=unexpected,
        ),
        failures,
    )


def _invalid_columns(table: object, row: object) -> str:
    """校验数据行的自然键 / 值 / 条件列都在目标表上（返回中文明细，空表示合法）。

    Args:
        table: 目标表对象（具备 `c`）。
        row: 数据行（`DataRow`）。

    Returns:
        str: 非法的列说明（空表示全部存在）。
    """
    from bms_core.seed.datafile import DataRow

    item: DataRow = cast("DataRow", row)
    columns = cast("Any", table).c
    key_text = "、".join(f"{column}={value!r}" for column, value in item.key.items())
    for label, entries in (("自然键", item.key), ("值", item.values), ("条件", item.update_when)):
        for column in entries:
            if column not in columns:
                return f"{item.table}（{key_text}）{label}列不存在 → {column}（fail-closed）"
    return ""


async def _collect_unexpected_rows(
    connection: AsyncConnection,
    record: SeedRecord,
    package: object,
) -> ConcurrentStableFrozenList[ConcurrentStableFrozenDict[str, object]]:
    """取 `retirable` 口径下库中有、声明无的行（待清退）。

    只支持单列自然键（与执行器清退口径一致）；非 `retirable` 返回空集。

    Args:
        connection: 只读异步连接。
        record: 种子声明（取 policy）。
        package: 数据文件解析结果。

    Returns:
        ConcurrentStableFrozenList[ConcurrentStableFrozenDict[str, object]]: 待清退行的自然键。
    """
    from sqlalchemy import select

    from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict
    from bms_core.seed.datafile import DataPackage

    if record.policy != "retirable":
        return ConcurrentStableFrozenList()
    data: DataPackage = cast("DataPackage", package)
    by_table: ConcurrentStableDict[str, ConcurrentStableList[object]] = ConcurrentStableDict()
    keys: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for row in data.rows:
        if len(row.key) != 1:
            return ConcurrentStableFrozenList()
        column, value = next(iter(row.key.items()))
        keys.set(row.table, column)
        bucket = by_table.get(row.table)
        if bucket is None:
            bucket = ConcurrentStableList[object]()
            by_table.set(row.table, bucket)
        bucket.add(value)
    unexpected: ConcurrentStableList[ConcurrentStableFrozenDict[str, object]] = ConcurrentStableList()
    for table_name, declared in by_table.items():
        table = _table_for(table_name)
        if table is None:
            continue
        column = keys[table_name]
        statement = select(table.c[column]).where(
            table.c["deleted_at"].is_(None), table.c[column].not_in(list(declared))
        )
        for (value,) in (await connection.execute(statement)).all():
            unexpected.add(ConcurrentStableFrozenDict({column: value}))
    return ConcurrentStableFrozenList(unexpected)


async def _resolve_mapping_for_check(
    values: object,
    connection: AsyncConnection,
) -> ConcurrentStableDict[str, object]:
    """按数据行解析引用 / 敏感占位（预检只读连接）。

    Args:
        values: 列 → 值映射（`ConcurrentStableFrozenDict`）。
        connection: 只读异步连接。

    Returns:
        ConcurrentStableDict[str, object]: 解析后的映射。

    Raises:
        ParamError: 引用无法解析 / 敏感值未注入。
    """
    from bms_core.db.sync import DbSession
    from bms_core.seed.executor import resolve_data_value

    resolved: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    entries = cast("ConcurrentStableFrozenDict[str, object]", values)
    for column, value in entries.items():
        resolved.set(column, await resolve_data_value(value, cast("DbSession", connection)))
    return resolved


def _guard_holds_row(found: object, guard: ConcurrentStableDict[str, object]) -> bool:
    """判断现有行是否满足行级校正条件（空条件恒真）。

    Args:
        found: 库中现有行（`Row`）。
        guard: 列 → 期望值。

    Returns:
        bool: 满足返回 True。
    """
    mapping = cast("Mapping[str, object]", cast("Any", found)._mapping)
    return all(mapping.get(column) == value for column, value in guard.items())


async def _fetch_row(connection: AsyncConnection, expected: ExpectedRow) -> Any:
    """按期望行的自然键查目标表（异步连接；供只读预检调用）。

    Args:
        connection: 异步连接（`AsyncConnection`）。
        expected: 期望行。

    Returns:
        Any: 命中的行（无行 / 表未登记时 None）。
    """
    from sqlalchemy import select

    table = _table_for(expected.table)
    if table is None:
        return None
    statement = select(table)
    for column, value in expected.key.items():
        if column in table.c:
            statement = statement.where(table.c[column] == value)
    result = await connection.execute(statement)
    return result.first()


def _table_for(table_name: str) -> Any:
    """按真实表名取目标表对象。

    说明：声明 `tables` 段是「**逻辑名 → 自然键列**」（如 `module = "module_key"`），供统计口径用；
    `expected_rows()` 给出的 `table` 是**真实表名**（如 `sys_module`），故这里直接按元数据解析，
    不经 `tables` 段。两者分工：声明段给统计、期望行给预检。

    Args:
        table_name: 真实表名。

    Returns:
        Any: SQLAlchemy 表对象（未登记时 None）。
    """
    from bms_core.models.base import Base

    return Base.metadata.tables.get(table_name)


def build_plan(
    records: ConcurrentStableList[SeedRecord],
    *,
    tenant: str,
    require: ConcurrentStableList[str] | None = None,
) -> ConcurrentStableList[SeedPlanItem]:
    """派生编排计划：排序 + 每种子一分支。

    **`--require` 排序口径**（详设 §3.6.5，Q12）：强制前置组（require 项 + 其传递依赖）排在
    常规组之前，两组**各自**按 `after` 拓扑排序——优先级不压过依赖正确性。

    Args:
        records: 已筛选的执行集合（无环）。
        tenant: 目标租户（展开 `db_key` 占位）。
        require: 人工强制前置的种子名（空表示无强制）。

    Returns:
        ConcurrentStableList[SeedPlanItem]: 按执行顺序的计划项。
    """
    forced = require_closure(records, require or ConcurrentStableList())
    if forced:
        front = ConcurrentStableList(record for record in records if record.name in forced)
        rest = ConcurrentStableList(record for record in records if record.name not in forced)
        ordered = ConcurrentStableList((*topological_order(front), *topological_order(rest)))
    else:
        ordered = topological_order(records)
    plan: ConcurrentStableList[SeedPlanItem] = ConcurrentStableList()
    for record in ordered:
        plan.add(
            SeedPlanItem(
                record=record,
                branch_id=branch_id_of(record.name),
                db_key=expand_db_key(record.db_key, tenant=tenant),
            )
        )
    return plan


def _source_of(record: SeedRecord) -> str:
    """取种子来源（`platform` 或产品键）。

    **来源是装载期事实**：由 `products.py` 按清单 `product_key` 注入 `record.source`。
    原实现按种子名首段推断，会把 `seed-module` 误判为 `seed`（详设 §8 #25）。
    未注入时回退 `platform`（仅旧清单 / 单测构造的记录会如此）。

    Args:
        record: 种子记录。

    Returns:
        str: 来源标识。
    """
    return record.source or "platform"


def build_branch_specs(plan: ConcurrentStableList[SeedPlanItem]) -> ConcurrentStableList[BranchSpec]:
    """按计划派生 XA 分支声明（**相邻同库种子合并为一个分支**）.

    为什么要合并：一个分支＝一条连接，`XA_PREPARE` 后写入**对其他连接不可见**；同一库上的后置种子
    （如 `seed-platform-role` 建角色、`seed-platform-grant` 读角色授权）若各开一个分支，后者看不到
    前者的未提交行（2026-12-08 mjbk 实测：授权种子报「角色不存在」）。合并后同一分支内按计划顺序
    执行，连接与事务一致，依赖可见。

    Args:
        plan: 编排计划。

    Returns:
        ConcurrentStableList[BranchSpec]: 分支声明（顺序与计划一致；按相邻库键合并）。
    """
    return ConcurrentStableList(
        BranchSpec(branch_id=branch.branch_id, service=branch.service, db_key=branch.db_key)
        for branch in group_plan(plan)
    )


def group_plan(plan: ConcurrentStableList[SeedPlanItem]) -> ConcurrentStableList[SeedBranch]:
    """把计划按**相邻**（执行服务, 库键）合并为分支执行单元。

    只合并相邻项（不重排）：拓扑顺序保持不变，跨库依赖仍由计划顺序保证；同库种子需在声明中
    相邻（`after` 只约束先后，不保证相邻，故声明侧应把同库种子排在一起）。

    Args:
        plan: 编排计划（已按依赖排序）。

    Returns:
        ConcurrentStableList[SeedBranch]: 分支执行单元（插入序）。
    """
    groups: ConcurrentStableList[SeedBranch] = ConcurrentStableList()
    current: ConcurrentStableList[SeedPlanItem] = ConcurrentStableList()
    for item in plan:
        if current and (current[-1].record.service != item.record.service or current[-1].db_key != item.db_key):
            groups.add(_to_branch(current))
            current = ConcurrentStableList()
        current.add(item)
    if current:
        groups.add(_to_branch(current))
    return groups


def _to_branch(items: ConcurrentStableList[SeedPlanItem]) -> SeedBranch:
    """把一组相邻同库计划项收成分支执行单元（分支标识取组内首项，保持单种子分支标识不变）。"""
    return SeedBranch(
        branch_id=items[0].branch_id,
        service=items[0].record.service,
        db_key=items[0].db_key,
        items=ConcurrentStableFrozenList(items),
    )


def build_branch_ops(item: SeedPlanItem, *, tenant: str) -> ConcurrentStableFrozenList[BranchOp]:
    """构造单个种子的分支操作清单（一个 op = 一个种子）。

    Args:
        item: 计划项。
        tenant: 目标租户。

    Returns:
        ConcurrentStableFrozenList[BranchOp]: 分支操作（`op` 缺省取种子名）。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    payload.set("tenant", tenant)
    payload.set("db_key", item.db_key)
    payload.set("seed", item.record.name)
    frozen: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict(payload)
    op = BranchOp(op=item.record.op or item.record.name, args=frozen)
    return ConcurrentStableFrozenList((op,))


def build_group_ops(branch: SeedBranch, *, tenant: str) -> ConcurrentStableFrozenList[BranchOp]:
    """构造分支执行单元的操作清单（同库多个种子按计划顺序一次请求执行）。

    Args:
        branch: 分支执行单元。
        tenant: 目标租户。

    Returns:
        ConcurrentStableFrozenList[BranchOp]: 按计划顺序的操作清单。
    """
    ops: ConcurrentStableList[BranchOp] = ConcurrentStableList()
    for item in branch.items:
        ops.extend(build_branch_ops(item, tenant=tenant))
    return ConcurrentStableFrozenList(ops)


async def execute_plan(
    plan: ConcurrentStableList[SeedPlanItem],
    *,
    tenant: str,
    caller_service: str,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    branch_runner: SeedBranchRunner | None = None,
    manager: SeedTransactionManager | None = None,
    service_client: object | None = None,
) -> ConcurrentStableFrozenList[SeedReport]:
    """在**一个 XA 全局事务**内串行执行全部种子，统一提交或整体回滚。

    **串行约束**：前一分支 `prepared` 完成才开下一分支（同一时刻只有一个分支在执行）。
    任一分支未达 `prepared` → 立即 `rollback` 全部已 prepare 分支，**零脏数据**。

    **依赖注入（2026-10-27 修复）**：`manager` / `branch_runner` 由调用方注入——基座取用器
    （`get_transaction_manager` / `get_transaction_participant`）需 FastAPI `Request`，编排器
    在服务层被调用时没有请求上下文，故不能在此零参调用（原实现必抛 `TypeError`，编排端点从未跑通）。

    Args:
        plan: 编排计划（按执行顺序）。
        tenant: 目标租户。
        caller_service: 发起方服务键。
        timeout_seconds: 全局事务超时。
        branch_runner: 分支执行器（参与方；须具备 `execute_branch_with_stats`）。
        manager: 事务管理器（须具备 `begin` / `commit` / `rollback`）。
        service_client: 服务间调用客户端（拆分部署下**跨服务种子**经它转发给声明方进程执行；
            缺省 None 时全部按本地分支执行——单进程 / 单测口径）。

    Returns:
        ConcurrentStableFrozenList[SeedReport]: 逐项报告（失败时全部标「已回滚」）。

    Raises:
        ParamError: 未注入 `manager` 或 `branch_runner`（编排器不自行解析依赖）。
        Exception: 分支执行异常（已回滚后原样抛出，由调用方转退出码）。
    """
    if manager is None or branch_runner is None:
        raise ParamError("编排执行缺少依赖注入：须由调用方提供事务管理器与分支执行器")
    logger = get_logger("bms")
    reports: ConcurrentStableList[SeedReport] = ConcurrentStableList(
        SeedReport(name=item.record.name, source=_source_of(item.record)) for item in plan
    )
    if not plan:
        return ConcurrentStableFrozenList(reports)
    specs = build_branch_specs(plan)
    txn: GlobalTransaction = await manager.begin(
        caller_service=caller_service, branches=specs, timeout_seconds=timeout_seconds
    )
    xid_of: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for branch in txn.branches:
        xid_of.set(branch.branch_id, branch.xid)
    position: ConcurrentStableDict[str, int] = ConcurrentStableDict()
    for index, item in enumerate(plan):
        position.set(item.record.name, index)
    failed_index: int = -1
    failure_note: str = ""
    try:
        for branch in group_plan(plan):
            ops = build_group_ops(branch, tenant=tenant)
            target_service = branch.service
            if target_service and target_service != caller_service and service_client is None:
                raise ParamError(f"跨服务种子缺少服务间调用客户端（{target_service}）：无法在声明方进程执行")
            if service_client is not None and target_service and target_service != caller_service:
                state, stats = await _run_remote_branch(
                    service_client,
                    service=target_service,
                    xid=xid_of.get(branch.branch_id) or "",
                    db_key=branch.db_key,
                    ops=ops,
                )
            else:
                state, stats = await _run_branch(
                    branch_runner,
                    xid=xid_of.get(branch.branch_id) or "",
                    db_key=branch.db_key,
                    ops=ops,
                )
            if state != BRANCH_PREPARED:
                first = branch.items[0]
                failed_index = position.get(first.record.name) or 0
                failure_note = f"分支未就绪（{state}）"
                logger.error("seed_branch_rejected", seed=first.record.name, state=state)
                break
            # 单种子分支带统计；合并分支由执行器按单 op 采集，多 op 时为空（统计仍以报告 0 呈现）
            for item in branch.items:
                reports[position.get(item.record.name) or 0].status = "prepared"
            first_report = reports[position.get(branch.items[0].record.name) or 0]
            first_report.created = stats.created
            first_report.updated = stats.updated
            first_report.skipped = stats.skipped
        if failed_index >= 0:
            await manager.rollback(txn.global_txn_id)
            return _rolled_back(reports, failed_index=failed_index, note=failure_note)
        committed = await manager.commit(txn.global_txn_id)
        # 提交**必须校验终态**：TM 在决定点前会把「未就绪 / 已回滚」的分支按幂等回滚，
        # 全局仍可能回 200；不看 state 就会把「分支全回滚、零数据落库」报成成功
        # （2026-12-09 mjbk 实测：16 条全 ok，但库中一行未落、XA RECOVER 残留悬挂）。
        if committed.state != TXN_COMMITTED:
            raise ParamError(f"全局事务未提交（state={committed.state}）：分支已回滚或未就绪，零数据落库")
    except Exception as exc:
        logger.error("seed_orchestration_failed", detail=f"{type(exc).__name__}: {exc}")
        await manager.rollback(txn.global_txn_id)
        return _rolled_back(reports, failed_index=_first_unfinished(reports), note=f"{type(exc).__name__}: {exc}")
    for report in reports:
        report.status = "ok"
    return ConcurrentStableFrozenList(reports)


async def _run_branch(
    runner: SeedBranchRunner, *, xid: str, db_key: str, ops: ConcurrentStableFrozenList[BranchOp]
) -> tuple[str, BranchStats]:
    """调用分支执行器执行一个分支（带逐项统计）。

    **兼容**：执行器只实现 `execute_branch`（无统计能力，如既有参与方替身）时仍可编排，
    统计按 0 处理——不因「拿不到统计」而让整批种子失败。

    Args:
        runner: 分支执行器（优先 `execute_branch_with_stats`，回退 `execute_branch`）。
        xid: 分支事务标识。
        db_key: 目标库键。
        ops: 分支操作清单。

    Returns:
        tuple[str, BranchStats]: （分支状态, 逐项统计）。

    Raises:
        ParamError: 执行器两个方法都没有。
    """
    payload = ConcurrentStableList(ops)
    with_stats = getattr(runner, "execute_branch_with_stats", None)
    if with_stats is not None:
        outcome: tuple[str, BranchStats] = await with_stats(xid=xid, db_key=db_key, ops=payload)
        return str(outcome[0]), outcome[1]
    plain = getattr(runner, "execute_branch", None)
    if plain is not None:
        raw_state: str = await plain(xid=xid, db_key=db_key, ops=payload)
        return str(raw_state), BranchStats()
    raise ParamError("分支执行器既未实现 execute_branch_with_stats，也未实现 execute_branch")


BRANCHES_PATH = "/api/v1/txn/branches"
"""参与端点路径（`build_branch_router` 挂载口径；拆分部署下跨服务种子经它转发）。"""


async def _run_remote_branch(
    client: object,
    *,
    service: str,
    xid: str,
    db_key: str,
    ops: ConcurrentStableFrozenList[BranchOp],
) -> tuple[str, BranchStats]:
    """调目标服务的参与端点执行分支（种子在**声明方进程**内 prepare，绕开单元守卫）。

    拆分部署下每条种子只能在声明它的服务进程里执行（库键归属该单元）；发起方（platform 编排）
    对非本服务的分支改为远程调用，由目标服务在自己的引擎上 `XA_START → 写 → XA_END → XA_PREPARE`，
    提交 / 回滚仍由 TM 统一驱动（MySQL XA 的 `xid` 全局可见，见 `transaction/xa.py`）。

    Args:
        client: 服务间调用客户端（须具备 `call`）。
        service: 目标服务标识（种子声明的执行服务键）。
        xid: 分支事务标识（TM 已分配）。
        db_key: 目标库键。
        ops: 分支操作清单。

    Returns:
        tuple[str, BranchStats]: （分支状态, 逐项统计——远端不回报统计，按 0 处理）。

    Raises:
        ParamError: 远端不可用 / 响应非法 / 分支未 prepared。
    """
    from bms_core.servicecall.base import BaseServiceClient, ServiceRequest

    items: ConcurrentStableList[object] = ConcurrentStableList()
    for op in ops:
        items.add(ConcurrentStableDict({"op": op.op, "args": dict(op.args)}))
    body: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict(
        {"xid": xid, "db_key": db_key, "ops": list(items)}
    )
    caller = cast("BaseServiceClient", client)
    response = await caller.call(ServiceRequest(service=service, method="POST", path=BRANCHES_PATH, json_body=body))
    raw = response.payload()
    if response.status_code >= 400 or not isinstance(raw, dict):
        raise ParamError(f"远程种子分支执行失败（{service}）：HTTP {response.status_code}")
    payload = cast("ConcurrentStableDict[str, object]", raw)
    data = payload.get("data")
    state = str(cast("ConcurrentStableDict[str, object]", data).get("state", "")) if isinstance(data, dict) else ""
    if state != BRANCH_PREPARED:
        raise ParamError(f"远程种子分支未就绪（{service}）：{state or '无状态'}")
    return state, BranchStats()


def _first_unfinished(reports: ConcurrentStableList[SeedReport]) -> int:
    """取第一个未完成的报告下标（异常定位用）。

    Args:
        reports: 报告列表。

    Returns:
        int: 下标（全部完成返回 -1）。
    """
    for index, report in enumerate(reports):
        if report.status == "prepared":
            continue
        return index
    return -1


def _rolled_back(
    reports: ConcurrentStableList[SeedReport], *, failed_index: int, note: str
) -> ConcurrentStableFrozenList[SeedReport]:
    """把报告整体标记为「已回滚」，并突出失败项根因（详设 §3.8）。

    Args:
        reports: 报告列表。
        failed_index: 失败项下标（-1 表示未定位）。
        note: 失败原因。

    Returns:
        ConcurrentStableFrozenList[SeedReport]: 标记后的报告。
    """
    for index, report in enumerate(reports):
        if report.status == "prepared":
            report.status = "rolled_back"
        elif report.status == "pending":
            report.status = "not_executed"
        if index == failed_index:
            report.status = "rolled_back"
            report.note = f"← 失败：{note}"
    return ConcurrentStableFrozenList(reports)


async def ensure_structure(
    plan: ConcurrentStableList[SeedPlanItem],
    *,
    tenant: str,
) -> ConcurrentStableList[str]:
    """**结构前置阶段**（07B `02_03`）：种子执行前确保目标库表结构就绪。

    **为什么必须在种子之前**：种子写的是具体表（`sys_business` / `sys_menu` / …），
    表不存在时种子直接失败。故编排在 `TM.begin()` **之前**先做幂等建表。

    **只建表、不跑迁移**（拍板）：当前阶段迁移脚本已清空（`06_05`），建表是唯一落地路径；
    迁移机制保留，等需要「既有库在线升级」时再接（开放项）。

    Args:
        plan: 编排计划（取涉及的库键）。
        tenant: 目标租户（展开库键占位）。

    Returns:
        ConcurrentStableList[str]: 错误明细（空表示结构就绪）。
    """
    from bms_core.db.bootstrap import ensure_unit_schema

    del plan, tenant  # 建表按「单元 × 数据源 × 租户」矩阵，不逐种子推导
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    try:
        created = await ensure_unit_schema(get_settings())
    except Exception as exc:  # 建表失败即中止，不进种子
        errors.add(f"结构就绪失败：{type(exc).__name__}: {exc}")
        return errors
    if created:
        get_logger("bms").info("seed_structure_ready", tables=len(created))
    return errors
