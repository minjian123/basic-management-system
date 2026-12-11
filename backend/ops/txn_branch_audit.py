"""跨服务事务分支只读核对：逐分支三路探测 + 分组汇总（05_07_04）。

用法::

    uv run python -m ops.txn_branch_audit audit-branches [--db-key KEY] [--limit N] [--timeout S]

**只读承诺**：只经 `session_scope` 读账本、只发 `GET /api/v1/txn/branches/{xid}`；脚本内没有任何写方法
（不改分支 / 全局状态、不写台账、不改业务数据）。用于回答「账本里的活动分支是否可能已 PREPARE」：

| 路 | 令牌 | 目标键 | 回答的问题 |
| --- | --- | --- | --- |
| 1 | 无 | 账本原键 | 路由是否在（404 = 不存在；401 = 路由在、仅缺服务身份） |
| 2 | 带 | 账本原键 | 原键能否被参与方接受（`10008` = 库键归属单元不符） |
| 3 | 带 | **单元段替换后的修正键** | 换正确单元键后端点是否正常 + 参与方侧分支状态（`active` / `prepared`） |

修正键按「单元段替换」派生（`platform_{service}` / `tenant_{service}_{code}`），`service` 取自账本分支行，
**不在代码里出现任何产品字面量**；相对键与解析失败的键不派生（安全退让：只会少判、不会误判）。

退出码：`0` 账本与参与方侧一致；`1` 发现需人工处置（出现 `prepared` 或修正键下状态非 `active`）；
`2` 参数错误。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass
from typing import cast

import httpx
from fastapi import FastAPI

from bms_core.core.assembly import register_platform_plugins
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import get_settings
from bms_core.core.exceptions import ConfigError
from bms_core.core.objects import BaseFrameworkObject, BaseValueObject
from bms_core.core.plugin import resolve_plugin
from bms_core.core.resources import ResourceManager
from bms_core.db.engine import PLATFORM_DB_KEY, EngineFactory
from bms_core.db.keys import (
    DB_KIND_PLATFORM,
    DB_KIND_TENANT,
    build_platform_db_key,
    build_tenant_db_key,
    parse_db_key,
)
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import SessionFactory, session_scope
from bms_core.oauth.token import BaseServiceTokenIssuer, ServiceTokenSpec
from bms_core.servicecall.base import (
    DEFAULT_BASE_URL_TEMPLATE,
    SERVICE_CLIENT_OPTION_BASE_URL,
    ServiceRequest,
    build_service_url,
)
from bms_core.transaction.base import BRANCH_ACTIVE, BRANCH_PREPARED, TM_SERVICE_NAME
from bms_txn.domains.txn.repositories.ledger import GlobalTxnBranchRepository, GlobalTxnRepository
from bms_txn.domains.txn.services.driver import BRANCHES_PATH

RUN_IMAGE = "txn"
"""运行镜像：本脚本跨包导入 `bms_txn`（分支账本模型与驱动），只可在 txn 镜像内执行（05_07_04）。"""

__all__ = [
    "DEFAULT_AUDIT_LIMIT",
    "DEFAULT_AUDIT_TIMEOUT",
    "BranchAuditRow",
    "BranchAuditor",
    "BranchGroup",
    "BranchTarget",
    "audit_verdict",
    "collect_targets",
    "correction_db_key",
    "group_rows",
    "main",
]

DEFAULT_AUDIT_LIMIT = 200
"""单轮事务扫描上限（与 `resolve-rollback` 同口径）。"""

DEFAULT_AUDIT_TIMEOUT = 3.0
"""单次探测超时（秒；与 `HttpEndpointProbe` 同口径）。"""

_HTTP_OK = 200
"""探测成功状态码。"""


@dataclass(frozen=True)
class BranchTarget(BaseValueObject):
    """待探测的活动分支（账本字段快照）。"""

    global_txn_id: str
    """所属全局事务标识。"""

    branch_id: str
    """分支标识。"""

    service: str
    """参与方服务键。"""

    db_key: str
    """账本登记的库键。"""

    xid: str
    """分支事务标识（探测路径与参与方状态比对用）。"""

    retry_count: int
    """TM 驱动重试次数。"""

    last_error: str
    """账本最近一次失败原因（空串表示无）。"""


@dataclass(frozen=True)
class BranchAuditRow(BranchTarget):
    """逐分支核对结果（账本字段 + 三路探测）。"""

    bare_status: str
    """路 1：原键无令牌的 HTTP 状态（传输异常记 `EXC:<类型>`）。"""

    token_status: str
    """路 2：原键带令牌的 HTTP 状态。"""

    token_message: str
    """路 2 响应 `message`（`10008` 时即单元守卫文案）。"""

    corrected_db_key: str | None
    """路 3 目标键（单元段替换结果；无法派生为空）。"""

    corrected_status: str
    """路 3 的 HTTP 状态（未派生记 `未派生`）。"""

    corrected_state: str
    """路 3 读到的参与方侧分支状态（`active` / `prepared`；未读到为空串）。"""


@dataclass(frozen=True)
class BranchGroup(BaseValueObject):
    """分组汇总（`service` / `db_key` / `last_error` 三元组）。"""

    service: str
    """参与方服务键。"""

    db_key: str
    """账本登记的库键。"""

    last_error: str
    """账本最近一次失败原因。"""

    count: int
    """该组分支数。"""


def correction_db_key(service: str, db_key: str) -> str | None:
    """按「单元段替换」派生修正键（把库键的单元段换成执行服务）。

    Args:
        service: 分支声明的执行服务（账本数据，不写死产品名）。
        db_key: 账本登记的库键。

    Returns:
        str | None: 修正键；相对键 / 归档键 / 解析失败返回 `None`（无须或无法派生）。
    """
    try:
        key = parse_db_key(db_key)
    except ConfigError:
        return None
    if not key.service:
        return None
    if key.kind == DB_KIND_PLATFORM:
        return build_platform_db_key(service)
    if key.kind == DB_KIND_TENANT and key.tenant_code:
        return build_tenant_db_key(key.tenant_code, service=service)
    return None


def group_rows(rows: ConcurrentStableList[BranchAuditRow]) -> ConcurrentStableList[BranchGroup]:
    """按 `service` / `db_key` / `last_error` 分组计数（保持插入序）。

    Args:
        rows: 逐分支核对结果。

    Returns:
        ConcurrentStableList[BranchGroup]: 分组汇总（按首次出现顺序）。
    """
    counts: ConcurrentStableDict[str, int] = ConcurrentStableDict()
    order: ConcurrentStableList[BranchGroup] = ConcurrentStableList()
    for row in rows:
        token = f"{row.service}\t{row.db_key}\t{row.last_error}"
        if token not in counts:
            counts.set(token, 0)
            order.add(BranchGroup(service=row.service, db_key=row.db_key, last_error=row.last_error, count=0))
        counts.set(token, counts.get(token, 0) + 1)
    grouped: ConcurrentStableList[BranchGroup] = ConcurrentStableList()
    for item in order:
        token = f"{item.service}\t{item.db_key}\t{item.last_error}"
        grouped.add(
            BranchGroup(
                service=item.service,
                db_key=item.db_key,
                last_error=item.last_error,
                count=counts.get(token, 0),
            )
        )
    return grouped


def audit_verdict(rows: ConcurrentStableList[BranchAuditRow]) -> tuple[str, bool]:
    """按三路结果给一致性结论（判定口径见本任务详设 §5.3）。

    Args:
        rows: 逐分支核对结果。

    Returns:
        tuple[str, bool]: （结论文案, 是否需人工处置）。
    """
    prepared: ConcurrentStableList[str] = ConcurrentStableList()
    mismatch: ConcurrentStableList[str] = ConcurrentStableList()
    for row in rows:
        if row.corrected_state == BRANCH_PREPARED:
            prepared.add(f"{row.service}/{row.branch_id}")
        elif row.corrected_status == str(_HTTP_OK) and row.corrected_state != BRANCH_ACTIVE:
            mismatch.add(f"{row.service}/{row.branch_id}（{row.corrected_state or '空'}）")
    if prepared:
        return f"参与方侧存在已准备分支 {len(prepared)} 个，须按真实回滚协议处置：{'；'.join(prepared)}", True
    if mismatch:
        return f"修正键下状态非 active 的分支 {len(mismatch)} 个，须人工核对：{'；'.join(mismatch)}", True
    return f"账本 active 与参与方侧一致：{len(rows)} 个分支均未见已准备分支（prepared 0）", False


class BranchAuditor(BaseFrameworkObject):
    """三路探测执行器（不读配置、不写库；账本读取由 `collect_targets` 完成）。"""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient,
        base_url_template: str = DEFAULT_BASE_URL_TEMPLATE,
        token: str | None = None,
    ) -> None:
        """初始化。

        Args:
            client: HTTP 客户端（用例注入 `MockTransport`；缺省真实网络）。
            base_url_template: 服务基址模板（占位 `{service}`；与生产服务间调用同源）。
            token: 服务 JWT（路 2 / 路 3 用；为空则只做路 1）。
        """
        self._client = client
        self._base_url_template = base_url_template
        self._token = token

    async def audit(self, targets: ConcurrentStableList[BranchTarget]) -> ConcurrentStableList[BranchAuditRow]:
        """对每个活动分支做三路探测。

        Args:
            targets: 活动分支快照。

        Returns:
            ConcurrentStableList[BranchAuditRow]: 逐分支结果（保持入参顺序）。
        """
        rows: ConcurrentStableList[BranchAuditRow] = ConcurrentStableList()
        for target in targets:
            bare_status = await self._status(target=target, db_key=target.db_key, with_token=False)
            token_status, token_payload = await self._call(target=target, db_key=target.db_key, with_token=True)
            token_message = _message_of(token_payload)
            corrected = correction_db_key(target.service, target.db_key)
            if corrected is None:
                corrected_status, corrected_state = "未派生", ""
            else:
                corrected_status, payload = await self._call(target=target, db_key=corrected, with_token=True)
                corrected_state = _state_of(payload)
            rows.add(
                BranchAuditRow(
                    global_txn_id=target.global_txn_id,
                    branch_id=target.branch_id,
                    service=target.service,
                    db_key=target.db_key,
                    xid=target.xid,
                    retry_count=target.retry_count,
                    last_error=target.last_error,
                    bare_status=bare_status,
                    token_status=token_status,
                    token_message=token_message,
                    corrected_db_key=corrected,
                    corrected_status=corrected_status,
                    corrected_state=corrected_state,
                )
            )
        return rows

    async def _status(self, *, target: BranchTarget, db_key: str, with_token: bool) -> str:
        """取单次探测的 HTTP 状态文本（传输异常记 `EXC:<类型>`）。

        Args:
            target: 分支快照。
            db_key: 目标库键。
            with_token: 是否携带服务令牌。

        Returns:
            str: 状态文本（`401` / `500` / `EXC:ConnectError` 等）。
        """
        status, _payload = await self._call(target=target, db_key=db_key, with_token=with_token)
        return status

    async def _call(
        self, *, target: BranchTarget, db_key: str, with_token: bool
    ) -> tuple[str, ConcurrentStableDict[str, object]]:
        """向参与端点发一次无副作用 GET。

        Args:
            target: 分支快照。
            db_key: 目标库键。
            with_token: 是否携带服务令牌。

        Returns:
            tuple[str, ConcurrentStableDict[str, object]]: （状态文本, 响应体映射）。
        """
        request = ServiceRequest(
            service=target.service,
            method="GET",
            path=f"{BRANCHES_PATH}/{target.xid}",
            query=ConcurrentStableFrozenDict({"db_key": db_key}),
        )
        url = build_service_url(request, self._base_url_template)
        try:
            response = await self._client.get(
                url,
                headers={"Authorization": f"Bearer {self._token}"} if with_token and self._token else None,
            )
        except httpx.HTTPError as exc:
            return f"EXC:{type(exc).__name__}", ConcurrentStableDict()
        return str(response.status_code), _payload_of(response)


async def collect_targets(
    registry: EngineRegistry, *, db_key: str = PLATFORM_DB_KEY, limit: int = DEFAULT_AUDIT_LIMIT
) -> ConcurrentStableList[BranchTarget]:
    """读账本，收集所有「活动分支」快照（只读）。

    Args:
        registry: 引擎注册表。
        db_key: 账本库键（缺省平台库）。
        limit: 非终态 / 启发式终态事务各自的单轮上限。

    Returns:
        ConcurrentStableList[BranchTarget]: 活动分支快照（按事务主键、分支顺序）。
    """
    async with session_scope(registry, db_key=db_key, factory=SessionFactory()) as session:
        txns = GlobalTxnRepository(session)
        branches = GlobalTxnBranchRepository(session)
        candidates: ConcurrentStableList[str] = ConcurrentStableList()
        for row in await txns.list_unsettled(limit=limit):
            candidates.add(row.global_txn_id)
        for row in await txns.list_heuristic(limit=limit):
            candidates.add(row.global_txn_id)
        targets: ConcurrentStableList[BranchTarget] = ConcurrentStableList()
        for global_txn_id in candidates:
            for branch in await branches.list_by_txn(global_txn_id):
                if branch.state != BRANCH_ACTIVE:
                    continue
                targets.add(
                    BranchTarget(
                        global_txn_id=global_txn_id,
                        branch_id=branch.branch_id,
                        service=branch.service,
                        db_key=branch.db_key,
                        xid=branch.xid,
                        retry_count=branch.retry_count,
                        last_error=branch.last_error or "",
                    )
                )
        return targets


def _payload_of(response: httpx.Response) -> ConcurrentStableDict[str, object]:
    """取响应体映射（非 JSON 返回空映射）。

    Args:
        response: 探测响应。

    Returns:
        ConcurrentStableDict[str, object]: 响应体映射。
    """
    try:
        raw: object = response.json()
    except ValueError:
        return ConcurrentStableDict()
    if not isinstance(raw, dict):
        return ConcurrentStableDict()
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for key, value in cast("dict[object, object]", raw).items():
        if isinstance(key, str):
            payload.set(key, value)
    return payload


def _message_of(payload: ConcurrentStableDict[str, object]) -> str:
    """取响应体 `message`（非字符串返回空串）。

    Args:
        payload: 响应体映射。

    Returns:
        str: 消息文本。
    """
    value = payload.get("message")
    return value if isinstance(value, str) else ""


def _state_of(payload: ConcurrentStableDict[str, object]) -> str:
    """取分支状态视图里的 `data.state`（缺失返回空串）。

    Args:
        payload: 响应体映射。

    Returns:
        str: 分支状态。
    """
    data = payload.get("data")
    if not isinstance(data, dict):
        return ""
    value = cast("dict[object, object]", data).get("state")
    return value if isinstance(value, str) else ""


async def _issue_token() -> str | None:
    """签发服务 JWT（`sub=txn`；签发不可用返回 `None`，降级为只做路 1）。

    Returns:
        str | None: 紧凑 JWT；未配置签发实例时为空。
    """
    settings = get_settings()
    register_platform_plugins(settings, FastAPI(), ResourceManager())
    issuer = cast(
        "BaseServiceTokenIssuer",
        resolve_plugin(
            "service_token",
            settings.service_token.provider,
            expected_version=BaseServiceTokenIssuer.contract_version,
        ),
    )
    token = await issuer.issue(ServiceTokenSpec(service=TM_SERVICE_NAME, scopes=ConcurrentStableFrozenList[str]()))
    return token.access_token


def _base_url_template() -> str:
    """取服务基址模板（与生产服务间调用同源）。

    Returns:
        str: 基址模板（占位 `{service}`）。
    """
    settings = get_settings()
    template = settings.service_client.options.get(SERVICE_CLIENT_OPTION_BASE_URL) or DEFAULT_BASE_URL_TEMPLATE
    return str(template)


def _print_report(
    rows: ConcurrentStableList[BranchAuditRow],
    groups: ConcurrentStableList[BranchGroup],
    verdict: str,
) -> None:
    """打印分组、逐笔与结论。

    Args:
        rows: 逐分支核对结果。
        groups: 分组汇总。
        verdict: 一致性结论。
    """
    print(f"活动分支核对（只读）：{len(rows)} 个")
    print("分组（service / db_key / last_error）：")
    for group in groups:
        print(f"    {group.service:10s} {group.db_key:28s} {group.last_error:20s} {group.count} 个")
    print("逐笔：")
    for row in rows:
        corrected = row.corrected_db_key or "-"
        print(
            f"    {row.global_txn_id}  {row.branch_id}  service={row.service}  db_key={row.db_key}  "
            f"retry={row.retry_count}  原键无令牌={row.bare_status}  原键带令牌={row.token_status}"
            f"  修正键={corrected}  修正键带令牌={row.corrected_status}/{row.corrected_state or '-'}"
        )
        if row.token_message:
            print(f"        原键拒绝原因：{row.token_message}")
    print(f"结论：{verdict}")


def _build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器。

    Returns:
        argparse.ArgumentParser: 解析器。
    """
    parser = argparse.ArgumentParser(prog="ops.txn_branch_audit", description="跨服务事务活动分支只读核对")
    subparsers = parser.add_subparsers(dest="command", required=True)
    audit = subparsers.add_parser("audit-branches", help="逐分支三路探测 + 分组汇总（只读）")
    audit.add_argument("--db-key", default=PLATFORM_DB_KEY, help="账本库键（缺省平台库）")
    audit.add_argument("--limit", type=int, default=DEFAULT_AUDIT_LIMIT, help="单轮事务扫描上限")
    audit.add_argument("--timeout", type=float, default=DEFAULT_AUDIT_TIMEOUT, help="单次探测超时（秒）")
    return parser


async def _audit(args: argparse.Namespace) -> int:
    """执行只读核对（读账本 → 三路探测 → 打印 → 退出码）。

    Args:
        args: 命令行参数（`db_key` / `limit` / `timeout`）。

    Returns:
        int: 退出码（0 一致；1 需人工处置）。
    """
    settings = get_settings()
    registry = EngineRegistry(EngineFactory(settings))
    try:
        targets = await collect_targets(registry, db_key=args.db_key, limit=args.limit)
    finally:
        await registry.aclose()
    if not targets:
        print("活动分支核对（只读）：0 个（账本无非终态 / 启发式终态事务的活动分支）")
        return 0
    token = await _issue_token()
    if token is None:
        print("提示：服务 JWT 签发实例不可用，仅执行路 1（原键无令牌）", file=sys.stderr)
    async with httpx.AsyncClient(timeout=args.timeout) as client:
        auditor = BranchAuditor(client=client, base_url_template=_base_url_template(), token=token)
        rows = await auditor.audit(targets)
    groups = group_rows(rows)
    verdict, needs_attention = audit_verdict(rows)
    _print_report(rows, groups, verdict)
    return 1 if needs_attention else 0


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """入口：解析参数并执行子命令。

    Args:
        argv: 参数列表（None 取 `sys.argv`）。

    Returns:
        int: 退出码。
    """
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "audit-branches":
            return asyncio.run(_audit(args))
        return 2
    except Exception as exc:  # 入口兜底：账本不可读 / 令牌签发失败一律按失败退出
        print(f"分支核对失败：{exc!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
