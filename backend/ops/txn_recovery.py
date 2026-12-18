"""跨服务事务恢复命令行：悬挂 / 启发式对账与协议驱动（运维入口，不启 lifespan）。

用法::

    uv run python -m ops.txn_recovery list --state hung [--limit N]
    uv run python -m ops.txn_recovery drive-commit --global-txn-id ID
    uv run python -m ops.txn_recovery drive-rollback --global-txn-id ID
    uv run python -m ops.txn_recovery resolve-rollback --global-txn-id ID [--dry-run] [--yes]
    uv run python -m ops.txn_recovery resolve-rollback --all-stale [--limit N] [--dry-run] [--yes]
    uv run python -m ops.txn_recovery cleanup [--retention-days N] [--limit N] [--dry-run]
        (--caller-service SVC ... | --all)

- `list`：**直读 TM 账本**（平台侧独立基础设施库 `bms_txn`）——列出非终态（`hung`）或
  启发式完成（`heuristic`）事务及其分支，供人工对账；
- `cleanup`：**账本保留期清理**（详设 05_07 §3.5）——只删**终态且超期**的主记录（连同其分支）与超期处置台账，
   **就地物理删除**、非终态一律不动；`--dry-run` 只统计不删；**必传 `--caller-service`（按范围）
   或 `--all`（显式全表）**；
- `drive-commit` / `drive-rollback`：**只驱动协议**——调 TM 端点完成协议推进
  （决定点之后 `rollback` 由 TM **幂等吸收**，不会回滚已提交事务）；
- `resolve-rollback`：**人工启发式终结**——现场探测参与端点，只把「端点明确不存在 / 连接失败」
  的 `active` 分支置 `rolled_back`、全局置 `heuristic_rollback` 并写处置台账；**未给 `--yes`
  只预览**，恢复器仍保持自动重试、不自动判定；
- **禁止手工修改业务数据**（详设 05_07 §6 硬口径）：人的动作＝幂等重放 / 驱动协议 /
  对**账本状态**做有审计的启发式终结，全程由 TM 落 `global_txn_recovery` 台账留痕。
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from typing import cast

from fastapi import FastAPI

from bms_core.core.assembly import register_platform_plugins
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.core.plugin import build_plugin_registry, resolve_plugin
from bms_core.core.resources import ResourceManager
from bms_core.core.service_endpoints import register_service_instances
from bms_core.db.engine import PLATFORM_DB_KEY, EngineFactory
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import SessionFactory, session_scope
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.servicecall.base import (
    DEFAULT_BASE_URL_TEMPLATE,
    SERVICE_CLIENT_OPTION_BASE_URL,
    BaseServiceClient,
    ServiceRequest,
    register_service_endpoints,
)
from bms_core.transaction.base import TM_SERVICE_NAME
from bms_txn.domains.txn.repositories.ledger import (
    GlobalTxnBranchRepository,
    GlobalTxnRecoveryRepository,
    GlobalTxnRepository,
)
from bms_txn.domains.txn.services.heuristic import (
    DEFAULT_RESOLVE_LIMIT,
    HeuristicRollbackResolver,
    ResolutionBatch,
    ResolutionPlan,
)
from bms_txn.domains.txn.services.ledger_cleanup import DEFAULT_RETENTION_DAYS, LedgerCleanup
from bms_txn.domains.txn.services.probe import HttpEndpointProbe
from ops._worker import run_with_worker_id

RUN_IMAGE = "txn"
"""本脚本导入 `bms_txn.*`（TM 账本仓储与清理服务），只在 txn 镜像与运维机运行。"""
_STATE_HUNG = "hung"
"""悬挂：非终态（在途）事务。"""

_STATE_HEURISTIC = "heuristic"
"""启发式：参与方单方面提交 / 回滚形成的异常终态。"""


async def _list(args: argparse.Namespace) -> int:
    """列出待对账事务与分支并打印。

    Args:
        args: 命令行参数（`state` / `limit` / `db_key`）。

    Returns:
        int: 退出码（0 成功）。
    """
    settings = get_settings()
    registry = EngineRegistry(EngineFactory(settings))
    try:
        async with session_scope(registry, db_key=args.db_key, factory=SessionFactory()) as session:
            txns = GlobalTxnRepository(session)
            branches = GlobalTxnBranchRepository(session)
            if args.state == _STATE_HEURISTIC:
                rows = await txns.list_heuristic(limit=args.limit)
            else:
                rows = await txns.list_unsettled(limit=args.limit)
            if not rows:
                print(f"待对账事务（{args.state}）：无")
                return 0
            for row in rows:
                decided = row.decided_at.isoformat() if row.decided_at else "-"
                print(
                    f"[{row.state}] {row.global_txn_id}  caller={row.caller_service}  "
                    f"deadline={row.deadline_at.isoformat()}  decided={decided}"
                )
                for branch in await branches.list_by_txn(row.global_txn_id):
                    error = branch.last_error or "-"
                    print(
                        f"    - {branch.branch_id}  service={branch.service}  db_key={branch.db_key}  "
                        f"state={branch.state}  retry={branch.retry_count}  err={error}"
                    )
            print(f"合计 {len(rows)} 项（{args.state}）")
    finally:
        await registry.aclose()
    return 0


async def _cleanup(args: argparse.Namespace) -> int:
    """账本保留期清理（只删终态超期；`--dry-run` 只统计）。

    Args:
        args: 命令行参数（`retention_days` / `limit` / `dry_run` / `caller_service` / `all_scopes` / `db_key`）。

    Returns:
        int: 退出码（0 成功）。
    """
    settings = get_settings()
    registry = EngineRegistry(EngineFactory(settings))
    try:
        async with session_scope(registry, db_key=args.db_key, factory=SessionFactory()) as session:
            cleanup = LedgerCleanup(
                GlobalTxnRepository(session),
                GlobalTxnBranchRepository(session),
                GlobalTxnRecoveryRepository(session),
                DbUnitOfWork(session),
                retention_days=args.retention_days,
                batch_limit=args.limit,
            )
            if args.all_scopes:
                stats = await cleanup.run_all(dry_run=args.dry_run)
            else:
                stats = await cleanup.run_once(
                    dry_run=args.dry_run,
                    caller_services=ConcurrentStableList(args.caller_service),
                )
        scope = "将删除" if args.dry_run else "已删除"
        suffix = "，dry-run" if args.dry_run else ""
        print(
            f"账本清理（保留期 {args.retention_days} 天{suffix}）："
            f"{scope} 主记录 {stats.globals} / 分支 {stats.branches} / 台账 {stats.recoveries}"
        )
    finally:
        await registry.aclose()
    return 0


def _service_client() -> BaseServiceClient:
    """构造服务间调用客户端（CLI 无应用上下文，按配置自行装配）。

    Returns:
        BaseServiceClient: 服务间调用客户端。
    """
    settings = get_settings()
    app = FastAPI()
    register_platform_plugins(settings, app, ResourceManager())
    build_plugin_registry()
    return cast(
        "BaseServiceClient",
        resolve_plugin(
            "service_client",
            settings.service_client.provider or "http",
            expected_version=BaseServiceClient.contract_version,
        ),
    )


async def _drive(args: argparse.Namespace, *, commit: bool) -> int:
    """驱动协议到终态（提交 / 回滚；只调 TM，不写业务数据）。

    Args:
        args: 命令行参数（`global_txn_id`）。
        commit: True 驱动提交 / False 驱动回滚。

    Returns:
        int: 退出码（0 成功；1 失败）。
    """
    client = _service_client()
    path = f"/api/v1/txn/global/{args.global_txn_id}"
    request = (
        ServiceRequest(service=TM_SERVICE_NAME, method="POST", path=f"{path}/commit")
        if commit
        else ServiceRequest(service=TM_SERVICE_NAME, method="DELETE", path=path)
    )
    response = await client.call(request)
    payload = response.payload()
    print(f"驱动{'提交' if commit else '回滚'} {args.global_txn_id}：HTTP {response.status_code} {payload}")
    return 0 if response.status_code // 100 == 2 else 1


def _service_base_template() -> str:
    """取服务基址模板（与生产服务间调用同源；缺省 Compose DNS 形态）。

    Returns:
        str: 基址模板（占位 `{service}`）。
    """
    settings = get_settings()
    template = settings.service_client.options.get(SERVICE_CLIENT_OPTION_BASE_URL) or DEFAULT_BASE_URL_TEMPLATE
    return str(template)


def _operator(args: argparse.Namespace) -> str:
    """取操作者标识：`--operator` > 环境变量 `BMS_OPERATOR` > 系统用户名 > `unknown`。

    Args:
        args: 命令行参数（`operator`）。

    Returns:
        str: 操作者标识（写台账 `handler`）。
    """
    explicit = str(args.operator or "").strip()
    if explicit:
        return explicit
    env = os.environ.get("BMS_OPERATOR", "").strip()
    if env:
        return env
    try:
        user = getpass.getuser().strip()
    except Exception:  # 无用户数据库 / 无环境变量时 getpass 可能抛错，退化为 unknown
        user = ""
    return user or "unknown"


def _print_plan(plan: ResolutionPlan) -> None:
    """打印单笔判定计划（预览 / 已落库 / 拒绝三态）。

    Args:
        plan: 判定计划。
    """
    label = "预览" if plan.dry_run else ("已落库" if plan.applied else "未执行")
    print(
        f"[{label}] {plan.global_txn_id}  caller={plan.caller_service or '-'}  "
        f"state={plan.state or '-'}  判定={plan.judged_count}  未判定={plan.unresolved_count}"
    )
    for decision in plan.decisions:
        if decision.judged:
            mark = "判定"
        elif decision.state == "active":
            mark = "未判定"
        else:
            mark = "跳过"
        print(
            f"    - {decision.branch_id}  service={decision.service}  db_key={decision.db_key}  "
            f"state={decision.state}  {mark}：{decision.detail}"
        )
    if plan.blocked_reason:
        print(f"    结论：{plan.blocked_reason}")
    elif plan.applied:
        print("    结论：已置判定分支 rolled_back、全局 heuristic_rollback，并写处置台账")
    else:
        print("    结论：将置判定分支 rolled_back、全局 heuristic_rollback（需 --yes 落库）")


def _print_batch(batch: ResolutionBatch, *, dry_run: bool) -> None:
    """打印批量结果与汇总。

    Args:
        batch: 批量判定结果。
        dry_run: 是否仅预览。
    """
    scope = "预览" if dry_run else "已落库"
    print(f"批量扫描（{scope}）：共 {len(batch.plans)} 笔")
    for plan in batch.plans:
        _print_plan(plan)
    print(
        f"汇总（{scope}）：可终结 {batch.resolved} 笔 / 跳过 {batch.skipped} 笔 / "
        f"判定分支 {batch.judged_branches} / 未判定分支 {batch.unresolved_branches}"
    )


async def _resolve_rollback(args: argparse.Namespace) -> int:
    """人工启发式终结：预览或落库（`--all-stale` 批量 / `--global-txn-id` 单笔）。

    Args:
        args: 命令行参数（`global_txn_id` / `all_stale` / `limit` / `dry_run` / `yes` / `operator`）。

    Returns:
        int: 退出码（0 完成；1 单笔被拒绝）。
    """
    settings = get_settings()
    register_service_endpoints(settings.service_client.endpoints)
    register_service_instances(settings.service_client.instances)
    registry = EngineRegistry(EngineFactory(settings))
    probe = HttpEndpointProbe(base_url_template=_service_base_template())
    dry_run = bool(args.dry_run or not args.yes)
    handler = _operator(args)
    try:
        async with session_scope(registry, db_key=args.db_key, factory=SessionFactory()) as session:
            resolver = HeuristicRollbackResolver(
                GlobalTxnRepository(session),
                GlobalTxnBranchRepository(session),
                GlobalTxnRecoveryRepository(session),
                DbUnitOfWork(session),
                probe,
            )
            if args.all_stale:
                batch = await resolver.resolve_stale(handler=handler, dry_run=dry_run, limit=args.limit)
                _print_batch(batch, dry_run=dry_run)
                return 0
            plan = await resolver.resolve(args.global_txn_id, handler=handler, dry_run=dry_run)
            _print_plan(plan)
            return 0 if plan.applicable else 1
    finally:
        await probe.aclose()
        await registry.aclose()


def _build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器。

    Returns:
        argparse.ArgumentParser: 解析器。
    """
    parser = argparse.ArgumentParser(prog="ops.txn_recovery", description="跨服务事务对账与协议驱动")
    subparsers = parser.add_subparsers(dest="command", required=True)

    listing = subparsers.add_parser("list", help="列出待对账事务（hung 在途 / heuristic 启发式终态）")
    listing.add_argument("--state", choices=[_STATE_HUNG, _STATE_HEURISTIC], default=_STATE_HUNG, help="筛选口径")
    listing.add_argument("--limit", type=int, default=200, help="单轮上限")
    listing.add_argument("--db-key", default=PLATFORM_DB_KEY, help="数据源键（缺省平台库 = 账本库）")

    drive_commit = subparsers.add_parser("drive-commit", help="驱动提交（只驱动协议）")
    drive_commit.add_argument("--global-txn-id", required=True, help="全局事务标识")

    cleanup = subparsers.add_parser("cleanup", help="账本保留期清理（只删终态超期；就地物理删除）")
    cleanup.add_argument(
        "--retention-days", type=int, default=DEFAULT_RETENTION_DAYS, help="保留期（天；终态与台账超期即清理）"
    )
    cleanup.add_argument("--limit", type=int, default=200, help="单轮主记录上限")
    cleanup.add_argument("--dry-run", action="store_true", help="只统计不删除")
    cleanup_scope = cleanup.add_mutually_exclusive_group(required=True)
    cleanup_scope.add_argument(
        "--caller-service",
        action="append",
        metavar="SVC",
        help="只清理该发起方服务键的事务与台账（可重复；与 --all 二选一）",
    )
    cleanup_scope.add_argument(
        "--all",
        dest="all_scopes",
        action="store_true",
        help="显式全表清理（清理所有发起方的终态超期事务与台账；与 --caller-service 二选一）",
    )
    cleanup.add_argument("--db-key", default=PLATFORM_DB_KEY, help="数据源键（缺省平台库 = 账本库）")

    drive_rollback = subparsers.add_parser("drive-rollback", help="驱动回滚（决定点后由 TM 幂等吸收）")
    drive_rollback.add_argument("--global-txn-id", required=True, help="全局事务标识")

    resolve = subparsers.add_parser(
        "resolve-rollback",
        help="人工启发式终结不可驱动分支（预览默认；落库需 --yes）",
    )
    target = resolve.add_mutually_exclusive_group(required=True)
    target.add_argument("--global-txn-id", help="单笔全局事务标识")
    target.add_argument("--all-stale", action="store_true", help="批量扫描 rolling_back 事务")
    resolve.add_argument("--limit", type=int, default=DEFAULT_RESOLVE_LIMIT, help="批量单轮上限")
    resolve.add_argument("--dry-run", action="store_true", help="只预览，不写库")
    resolve.add_argument("--yes", action="store_true", help="确认落库（未给时等价于预览）")
    resolve.add_argument("--operator", default=None, help="操作者标识（缺省取 BMS_OPERATOR / 系统用户）")
    resolve.add_argument("--db-key", default=PLATFORM_DB_KEY, help="数据源键（缺省平台库 = 账本库）")
    return parser


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """入口：解析参数并执行子命令。

    Args:
        argv: 参数列表（None 取 `sys.argv`）。

    Returns:
        int: 退出码。
    """
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "list":
            return run_with_worker_id(lambda: _list(args))
        if args.command == "cleanup":
            return run_with_worker_id(lambda: _cleanup(args))
        if args.command == "resolve-rollback":
            return run_with_worker_id(lambda: _resolve_rollback(args))
        return run_with_worker_id(lambda: _drive(args, commit=args.command == "drive-commit"))
    except Exception as exc:
        print(f"跨服务事务恢复命令失败：{exc!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
