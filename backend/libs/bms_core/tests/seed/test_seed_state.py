"""四态判定（16-3）：未应用 / 跳过 / 版本刷新 / 执行 / 内容冲突 / 版本回退。

判定表见 16-3 详设 §4：指纹与版本两个维度分开，版本回退单独成一种拒绝原因（不当普通漂移）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableFrozenList
from bms_core.seed.diff import SeedDiffReport, diff_row, mask_value
from bms_core.seed.state import Decision, LedgerState, decide
from bms_core.tenant.seed.cli import render_report
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3535)

_HASH = "a" * 64
_OTHER = "b" * 64


def _frozen(**items: object) -> ConcurrentStableFrozenDict[str, object]:
    """造冻结映射（显式 `object` 值类型，避免与形参推断冲突）。"""
    return ConcurrentStableFrozenDict(items)


def _applied(version: int, content_hash: str = _HASH) -> LedgerState:
    """造一条库中台账（已应用版本 + 指纹）。"""
    return LedgerState(declared_version=version, content_hash=content_hash)


class TestDecide(UnitCase):
    """六种输入组合的判定与理由。"""

    def test_not_applied_executes(self) -> None:
        """库中无台账 → 执行（首次应用）。"""
        verdict = decide(applied=None, content_hash=_HASH, declared_version=1)
        assert verdict.decision is Decision.EXECUTE
        assert "首次应用" in verdict.reason

    def test_same_hash_same_version_skips(self) -> None:
        """指纹一致且版本相同 → 跳过（不写库、不写台账）。"""
        verdict = decide(applied=_applied(3), content_hash=_HASH, declared_version=3)
        assert verdict.decision is Decision.SKIP
        assert "v3" in verdict.reason

    def test_same_hash_higher_version_refreshes(self) -> None:
        """指纹一致但版本已升 → 版本刷新（幂等执行，数据不变）。"""
        verdict = decide(applied=_applied(2), content_hash=_HASH, declared_version=3)
        assert verdict.decision is Decision.VERSION_ONLY
        assert "2 → 3" in verdict.reason

    def test_changed_hash_higher_version_executes(self) -> None:
        """内容已变且版本已升 → 执行（写入并更新台账）。"""
        verdict = decide(applied=_applied(2, _OTHER), content_hash=_HASH, declared_version=3)
        assert verdict.decision is Decision.EXECUTE
        assert "2 → 3" in verdict.reason

    def test_changed_hash_same_version_conflicts(self) -> None:
        """内容已变但版本未升 → 拒绝（要求升版本后重试）。"""
        verdict = decide(applied=_applied(2, _OTHER), content_hash=_HASH, declared_version=2)
        assert verdict.decision is Decision.CONFLICT
        assert "版本未升" in verdict.reason

    def test_version_rollback_conflicts_with_hint(self) -> None:
        """声明版本低于已应用版本 → 拒绝并提示恢复 / 提升版本。"""
        verdict = decide(applied=_applied(5, _OTHER), content_hash=_HASH, declared_version=4)
        assert verdict.decision is Decision.CONFLICT
        assert "版本回退" in verdict.reason
        assert "恢复版本或提升" in verdict.reason

    def test_rollback_checked_before_hash(self) -> None:
        """版本回退优先于指纹判定（即使指纹一致也拒绝）。"""
        verdict = decide(applied=_applied(5), content_hash=_HASH, declared_version=4)
        assert verdict.decision is Decision.CONFLICT
        assert "版本回退" in verdict.reason

    def test_first_application_ignores_version(self) -> None:
        """未应用时无论版本高低都执行（版本只用于已应用项的比较）。"""
        high = decide(applied=None, content_hash=_HASH, declared_version=99)
        low = decide(applied=None, content_hash=_HASH, declared_version=1)
        assert high.decision is Decision.EXECUTE
        assert low.decision is Decision.EXECUTE


class TestDiffReport(UnitCase):
    """差异报告：逐列差异、缺失行、待清退行与敏感列掩码。"""

    def test_diff_row_lists_changed_columns(self) -> None:
        """只列值不同的声明列，保留列不参与。"""
        key = _frozen(table_name="demo")
        declared = _frozen(remark="声明值", status="enabled")
        db_row = _frozen(remark="库中值", status="disabled")
        diffs = diff_row(
            table="sys_archive_policy",
            key=key,
            declared=declared,
            db_row=db_row,
            preserve=ConcurrentStableFrozenList(("status",)),
        )
        assert [item.column for item in diffs] == ["remark"]
        assert diffs[0].db_value == "库中值"
        assert diffs[0].declared_value == "声明值"

    def test_sensitive_columns_are_masked(self) -> None:
        """口令 / 密钥类列两侧都掩码（值不进日志）。"""
        key = _frozen(code="demo")
        declared = _frozen(password_hash="new")
        db_row = _frozen(password_hash="old")
        diffs = diff_row(
            table="sys_user",
            key=key,
            declared=declared,
            db_row=db_row,
            preserve=ConcurrentStableFrozenList(),
        )
        assert diffs[0].db_value == "***"
        assert diffs[0].declared_value == "***"
        assert mask_value("remark", "x") == "x"

    def test_report_render_covers_all_kinds(self) -> None:
        """渲染包含逐列差异、缺失行与待清退行。"""
        report = SeedDiffReport(
            name="seed-demo",
            diffs=diff_row(
                table="sys_archive_policy",
                key=_frozen(table_name="demo"),
                declared=_frozen(remark="新"),
                db_row=_frozen(remark="旧"),
                preserve=ConcurrentStableFrozenList(),
            ),
            missing_rows=ConcurrentStableFrozenList((_frozen(table_name="missing"),)),
            unexpected_rows=ConcurrentStableFrozenList((_frozen(table_name="extra"),)),
        )
        lines = report.render()
        assert len(lines) == 3
        assert "remark" in lines[0]
        assert "库中缺行" in lines[1]
        assert "清单外行待清退" in lines[2]

    def test_empty_report_renders_nothing(self) -> None:
        """无差异时渲染为空（不输出空行）。"""
        assert not SeedDiffReport(name="seed-demo").render()


class TestReportRendering(UnitCase):
    """CLI 报告：判定列、清退列与退出码提示。"""

    def test_lists_decision_and_retired(self) -> None:
        """报告表头含「判定 / 清退」，并显示中文判定与四类计数。"""
        payload = {
            "reports": [
                {
                    "name": "seed-demo",
                    "source": "platform",
                    "status": "ok",
                    "decision": "version_only",
                    "created": 0,
                    "updated": 0,
                    "skipped": 2,
                    "retired": 3,
                }
            ],
            "exitCode": 0,
        }
        text = render_report(payload)
        assert "判定" in text
        assert "清退" in text
        assert "版本刷新" in text
        assert "0/0/2/3" in text

    def test_unknown_decision_printed_as_is(self) -> None:
        """未识别的判定取值原样输出（不吞字段）。"""
        payload = {"reports": [{"name": "seed-demo", "status": "ok", "decision": "future"}]}
        assert "future" in render_report(payload)

    def test_conflicts_and_exit_hint(self) -> None:
        """冲突明细与退 1 处理提示都渲染。"""
        payload = {"conflicts": ["种子 seed-demo：与声明不一致"], "exitCode": 1}
        text = render_report(payload)
        assert "数据冲突" in text
        assert "未进入事务" in text

    def test_plain_mapping_payload(self) -> None:
        """非映射载荷按空结果渲染（不抛错）。"""
        assert "全部成功" in render_report(ConcurrentStableDict({"exitCode": 0}))
