"""分支台账结论文案（单层）与活动分支核对脚本的纯函数契约（05_07_04）。"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.transaction.base import (
    BRANCH_ACTIVE,
    BRANCH_PREPARED,
    BRANCH_ROLLED_BACK,
    TXN_ROLLING_BACK,
)
from bms_txn.domains.txn.models.ledger import GlobalTxnRecovery
from bms_txn.domains.txn.repositories.ledger import GlobalTxnBranchRepository, GlobalTxnRecoveryRepository
from bms_txn.domains.txn.services.probe import BranchEndpointProbe, EndpointVerdict, ProbeResult
from ops.txn_branch_audit import (
    BranchAuditRow,
    audit_verdict,
    correction_db_key,
    group_rows,
)
from tests_support.service_cases import ServiceUnitCase, TxnDbCase

pytestmark = pytest.mark.kiwi_id(3524)

_LONG_ERROR = "连接失败：" + "x" * 300


class ScriptedProbe(BranchEndpointProbe):
    """按 `xid` 回放探测结果（不触网）。"""

    plugin_name = "test-conclusion-scripted"

    def __init__(self, results: ConcurrentStableDict[str, ProbeResult]) -> None:
        """初始化。

        Args:
            results: `xid` → 探测结果。
        """
        self.results = results

    async def probe(self, *, service: str, db_key: str, xid: str) -> ProbeResult:
        """回放探测结果（缺省「端点存在」）。"""
        return self.results.get(xid, ProbeResult(EndpointVerdict.PRESENT, "端点存在（HTTP 200）", 200))


class TestBranchConclusionCopy(TxnDbCase):
    """分支级 / 整事务级台账结论的文案契约（落库后回读）。"""

    async def test_missing_404_conclusion_is_single_layer(self) -> None:
        """404 判定分支的结论只出现一次「端点不存在」，且判据为纯 `HTTP 404`。"""
        txn = await self.create_txn(suffix="copy404", state=TXN_ROLLING_BACK)
        branch = await self.create_branch(global_txn_id=txn.global_txn_id, service="msg", db_key="platform_platform")
        probe = ScriptedProbe(ConcurrentStableDict({branch.xid: ProbeResult(EndpointVerdict.MISSING, "HTTP 404", 404)}))

        await self.heuristic(probe).resolve(txn.global_txn_id, handler="op", dry_run=False)

        row = next(row for row in await self._recoveries(txn.global_txn_id) if row.branch_id is not None)
        conclusion = str(row.conclusion)
        assert conclusion == "端点不存在（HTTP 404）；分支 active→rolled_back"
        assert conclusion.count("端点不存在") == 1
        assert "端点不存在（端点不存在" not in conclusion
        assert await self._branch_state(txn.global_txn_id, branch.branch_id) == BRANCH_ROLLED_BACK

    async def test_connect_error_conclusion_keeps_single_prefix(self) -> None:
        """连接失败判定分支：前缀只由结论层加一次。"""
        txn = await self.create_txn(suffix="copyconn", state=TXN_ROLLING_BACK)
        branch = await self.create_branch(global_txn_id=txn.global_txn_id, service="msg")
        probe = ScriptedProbe(
            ConcurrentStableDict({branch.xid: ProbeResult(EndpointVerdict.MISSING, "连接失败：拒绝连接", None)})
        )

        await self.heuristic(probe).resolve(txn.global_txn_id, handler="op", dry_run=False)

        row = next(row for row in await self._recoveries(txn.global_txn_id) if row.branch_id is not None)
        conclusion = str(row.conclusion)
        assert conclusion == "端点不存在（连接失败：拒绝连接）；分支 active→rolled_back"
        assert conclusion.count("端点不存在") == 1

    async def test_conclusion_truncated_to_255(self) -> None:
        """超长判据仍截断到 255 字符，且开头保留结论措辞。"""
        txn = await self.create_txn(suffix="copytrunc", state=TXN_ROLLING_BACK)
        branch = await self.create_branch(global_txn_id=txn.global_txn_id, service="msg")
        probe = ScriptedProbe(
            ConcurrentStableDict({branch.xid: ProbeResult(EndpointVerdict.MISSING, _LONG_ERROR, None)})
        )

        await self.heuristic(probe).resolve(txn.global_txn_id, handler="op", dry_run=False)

        row = next(row for row in await self._recoveries(txn.global_txn_id) if row.branch_id is not None)
        conclusion = str(row.conclusion)
        assert len(conclusion) == 255
        assert conclusion.startswith("端点不存在（连接失败：xxx")
        assert conclusion.count("端点不存在") == 1

    async def test_txn_row_unjudged_uses_raw_detail(self) -> None:
        """整事务行「未判定」列仍是探测层判据原样，不套「端点不存在」前缀。"""
        txn = await self.create_txn(suffix="copytxn", state=TXN_ROLLING_BACK)
        judged = await self.create_branch(global_txn_id=txn.global_txn_id, service="msg")
        untouched = await self.create_branch(global_txn_id=txn.global_txn_id, service="mdm", db_key="platform_platform")
        probe = ScriptedProbe(
            ConcurrentStableDict(
                {
                    judged.xid: ProbeResult(EndpointVerdict.MISSING, "HTTP 404", 404),
                    untouched.xid: ProbeResult(EndpointVerdict.PRESENT, "端点存在（HTTP 401，鉴权拒绝）", 401),
                }
            )
        )

        await self.heuristic(probe).resolve(txn.global_txn_id, handler="op", dry_run=False)

        row = next(row for row in await self._recoveries(txn.global_txn_id) if row.branch_id is None)
        conclusion = str(row.conclusion)
        assert f"{untouched.service}/{untouched.branch_id}:端点存在（HTTP 401，鉴权拒绝）" in conclusion
        assert "端点不存在（端点不存在" not in conclusion
        assert await self._branch_state(txn.global_txn_id, untouched.branch_id) == BRANCH_ACTIVE

    async def _recoveries(self, global_txn_id: str) -> ConcurrentStableList[GlobalTxnRecovery]:
        """读本用例事务的处置台账行（只读自己的行）。

        Args:
            global_txn_id: 全局事务标识。

        Returns:
            ConcurrentStableList[GlobalTxnRecovery]: 台账行（按最近写入顺序）。
        """
        rows = await GlobalTxnRecoveryRepository(self.session).list_recent(limit=500)
        return ConcurrentStableList(row for row in rows if row.global_txn_id == global_txn_id)

    async def _branch_state(self, global_txn_id: str, branch_id: str) -> str | None:
        """读分支状态（刷新口径，避免读到过期 ORM 实例）。

        Args:
            global_txn_id: 全局事务标识。
            branch_id: 分支标识。

        Returns:
            str | None: 分支状态；不存在为空。
        """
        row = await GlobalTxnBranchRepository(self.session).get_branch(global_txn_id, branch_id)
        if row is None:
            return None
        await self.session.refresh(row)
        return str(row.state)


class TestBranchAuditFunctions(ServiceUnitCase):
    """核对脚本的键变换 / 分组汇总 / 一致性结论（纯函数，不触网、不取库）。"""

    def test_correction_db_key_replaces_unit_segment(self) -> None:
        """全限定键按执行服务替换单元段，保留库类别与租户编码。"""
        assert correction_db_key("mdm", "platform_platform") == "platform_mdm"
        assert correction_db_key("tenant", "platform_platform") == "platform_tenant"
        assert correction_db_key("mdm", "tenant_platform_demo") == "tenant_mdm_demo"
        assert correction_db_key("tenant", "tenant_platform_acme") == "tenant_tenant_acme"

    def test_correction_db_key_skips_relative_and_invalid(self) -> None:
        """相对键 / 归档键 / 非法键不派生（安全退让）。"""
        assert correction_db_key("mdm", "tenant_demo") is None
        assert correction_db_key("mdm", "platform") is None
        assert correction_db_key("mdm", "archive") is None
        assert correction_db_key("mdm", "不是合法键") is None

    def test_group_rows_keeps_insert_order_and_counts(self) -> None:
        """分组按三元组计数并保持首次出现顺序。"""
        rows = ConcurrentStableList(
            [
                _row(service="mdm", db_key="platform_platform", last_error="服务不可用：mdm（status）"),
                _row(service="tenant", db_key="tenant_platform_demo", last_error="服务不可用：tenant（status）"),
                _row(service="mdm", db_key="platform_platform", last_error="服务不可用：mdm（status）"),
            ]
        )

        groups = group_rows(rows)

        assert len(groups) == 2
        assert (groups[0].service, groups[0].db_key, groups[0].count) == (
            "mdm",
            "platform_platform",
            2,
        )
        assert (groups[1].service, groups[1].db_key, groups[1].count) == (
            "tenant",
            "tenant_platform_demo",
            1,
        )

    def test_group_rows_empty_is_safe(self) -> None:
        """空清单不抛错。"""
        assert list(group_rows(ConcurrentStableList[BranchAuditRow]())) == []

    def test_audit_verdict_consistent(self) -> None:
        """全部修正键下 active 时判定一致、无需人工。"""
        rows = ConcurrentStableList([_row(corrected_state=BRANCH_ACTIVE), _row(corrected_state=BRANCH_ACTIVE)])

        verdict, needs_attention = audit_verdict(rows)

        assert not needs_attention
        assert "prepared 0" in verdict

    def test_audit_verdict_prepared_needs_attention(self) -> None:
        """修正键下出现 prepared 即需人工处置。"""
        rows = ConcurrentStableList([_row(corrected_state=BRANCH_PREPARED)])

        verdict, needs_attention = audit_verdict(rows)

        assert needs_attention
        assert "已准备分支 1 个" in verdict

    def test_audit_verdict_mismatch_needs_attention(self) -> None:
        """修正键下 200 但状态为空即需人工核对。"""
        rows = ConcurrentStableList([_row(corrected_state="")])

        verdict, needs_attention = audit_verdict(rows)

        assert needs_attention
        assert "状态非 active" in verdict


def _row(
    *,
    service: str = "mdm",
    db_key: str = "platform_platform",
    last_error: str = "",
    corrected_state: str = BRANCH_ACTIVE,
    corrected_status: str = "200",
) -> BranchAuditRow:
    """构造一行核对结果（只覆盖断言关心的字段）。

    Args:
        service: 参与方服务键。
        db_key: 账本登记的库键。
        last_error: 账本最近一次失败原因。
        corrected_state: 修正键下参与方侧状态。
        corrected_status: 修正键探测状态。

    Returns:
        BranchAuditRow: 核对结果行。
    """
    return BranchAuditRow(
        global_txn_id="gt",
        branch_id="b1",
        service=service,
        db_key=db_key,
        xid="gt|b1",
        retry_count=1,
        last_error=last_error,
        bare_status="401",
        token_status="500",
        token_message="禁止访问他单元数据库",
        corrected_db_key="platform_mdm",
        corrected_status=corrected_status,
        corrected_state=corrected_state,
    )
