"""帮助覆盖率台账契约（Kiwi 3296）：十七个模型与命令行 `--format json` 同构。

结构与 `bms_core.help.coverage.ledger_payload` 一一对应；本文件的用途是锁住字段必填性、默认值与
嵌套层级——真实数值口径由 `services/test_help_coverage.py` 与基座引擎用例负责。
"""

# pyright: reportCallIssue=false
# 理由：负向契约用例故意省略必填字段（覆盖计数 / 范围开关）来断言「缺了就拒」。

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.menu_form.schemas import coverage
from bms_platform.domains.menu_form.schemas.coverage import (
    HelpCoverageActionFallbackItem,
    HelpCoverageAnchorCountsItem,
    HelpCoverageCountsItem,
    HelpCoverageExemptionsItem,
    HelpCoverageGroupItem,
    HelpCoverageGroupReferenceItem,
    HelpCoverageReconciliationItem,
    HelpCoverageReferenceItem,
    HelpCoverageScopeItem,
    HelpCoverageSummaryItem,
    HelpCoverageUnitItem,
    HelpCoverageVerdictItem,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3296)


def _counts() -> HelpCoverageCountsItem:
    """一组覆盖计数。"""
    return HelpCoverageCountsItem(total=1, covered=1, exempt=0, gap=0, coverage=1.0, effective_coverage=1.0)


def _reference() -> HelpCoverageReferenceItem:
    """全局参考统计。"""
    return HelpCoverageReferenceItem(
        form=_counts(),
        field=_counts(),
        action_fallback=HelpCoverageActionFallbackItem(declared=0, total=0, gap=0),
    )


class TestCoverageDeclarations(PlatformUnitCase):
    """导出面与模型数量。"""

    async def test_declares_seventeen_models(self) -> None:
        """`__all__` 恰为十七项，且每项都是真实存在的类。"""
        assert len(coverage.__all__) == 17
        for name in coverage.__all__:
            assert isinstance(getattr(coverage, name), type)


class TestCountsAndReference(PlatformUnitCase):
    """计数与参考统计。"""

    async def test_counts_require_every_field(self) -> None:
        """计数六项全必填（少一项即拒）。"""
        with pytest.raises(ValidationError):
            HelpCoverageCountsItem(total=1, covered=1, exempt=0, gap=0, coverage=1.0)  # type: ignore[call-arg]

    async def test_group_reference_counts_form_and_field(self) -> None:
        """分组参考计数四项。"""
        reference = HelpCoverageGroupReferenceItem(form_total=2, form_declared=1, field_total=3, field_declared=3)

        assert reference.field_declared == 3

    async def test_group_nests_three_count_blocks(self) -> None:
        """分组 = 产品 / 模块 + 动作 / 菜单计数 + 参考计数。"""
        group = HelpCoverageGroupItem(
            product_key="platform",
            module_key="demo",
            action=_counts(),
            menu=_counts(),
            reference=HelpCoverageGroupReferenceItem(form_total=0, form_declared=0, field_total=0, field_declared=0),
        )

        assert group.action.total == 1


class TestUnitsAndExemptions(PlatformUnitCase):
    """明细行与豁免三态。"""

    async def test_unit_defaults_for_optional_fields(self) -> None:
        """明细行的可选字段默认值：动作码 / 锚点 / 豁免 / 兜底 / 多业务标记。"""
        unit = HelpCoverageUnitItem(
            kind="action",
            key="demo:create",
            product_key="platform",
            module_key="demo",
            business_code="demo",
            model_id=1,
            covered=False,
            status="gap",
        )

        assert unit.action_code is None
        assert unit.help_key is None
        assert unit.exempt is None
        assert unit.fallback_help_key is None
        assert unit.multi_business is False
        assert list(unit.menu_paths) == []

    async def test_unit_requires_status_and_covered(self) -> None:
        """`covered` 与 `status` 必填。"""
        with pytest.raises(ValidationError):
            HelpCoverageUnitItem(
                kind="menu",
                key="/demo",
                product_key="platform",
                module_key="demo",
                business_code="demo",
                model_id=1,
            )

    async def test_exemptions_default_empty_three_states(self) -> None:
        """豁免判定结果三态默认空清单（生效 / 过期 / 陈旧）。"""
        exemptions = HelpCoverageExemptionsItem()

        assert list(exemptions.applied) == []
        assert list(exemptions.expired) == []
        assert list(exemptions.stale) == []


class TestReconciliationAndScope(PlatformUnitCase):
    """对账与过滤范围。"""

    async def test_anchor_counts_cover_five_kinds(self) -> None:
        """五类锚点计数（菜单 / 表单 / 字段 / 按钮 / 动作）。"""
        counts = HelpCoverageAnchorCountsItem(menu=1, form=2, field=3, button=4, action=5)

        assert counts.action == 5

    async def test_reconciliation_requires_consistency_flag(self) -> None:
        """对账结果含锚点计数、覆盖数、孤儿、重复锚点与一致性标记。"""
        reconciliation = HelpCoverageReconciliationItem(
            anchors=HelpCoverageAnchorCountsItem(menu=0, form=0, field=0, button=0, action=0),
            covered=coverage.HelpCoverageCoveredItem(menu=0, action=0),
            reference_anchor_counts=HelpCoverageAnchorCountsItem(menu=0, form=0, field=0, button=0, action=0),
            consistent=True,
        )

        assert reconciliation.consistent is True
        assert list(reconciliation.orphans) == []
        assert list(reconciliation.duplicate_help_keys) == []

    async def test_scope_defaults_empty_filters(self) -> None:
        """范围三组过滤默认空、`include_covered` 必填。"""
        scope = HelpCoverageScopeItem(include_covered=False)

        assert list(scope.product_keys) == []
        assert list(scope.module_keys) == []
        assert list(scope.kinds) == []
        with pytest.raises(ValidationError):
            HelpCoverageScopeItem()


class TestLedgerAndVerdict(PlatformUnitCase):
    """台账主体与阻断判定。"""

    async def test_summary_nests_counts(self) -> None:
        """摘要 = 动作计数 + 菜单计数 + 参考统计。"""
        summary = HelpCoverageSummaryItem(action=_counts(), menu=_counts(), reference=_reference())

        assert summary.reference.form.total == 1

    async def test_verdict_requires_four_fields(self) -> None:
        """阻断判定四项必填。"""
        verdict = HelpCoverageVerdictItem(blocked=False, action_gap=0, menu_gap=0, consistent=True)

        assert verdict.blocked is False
        with pytest.raises(ValidationError):
            HelpCoverageVerdictItem(blocked=False, action_gap=0, menu_gap=0)  # type: ignore[call-arg]

    async def test_response_serializes_ids_and_keeps_groups(self) -> None:
        """台账响应：雪花主键在 JSON 里是字符串，分组与明细保序。"""
        response = coverage.HelpCoverageResponse(
            schema_version=1,
            kind="help-coverage",
            as_of="2026-01-01",
            scope=HelpCoverageScopeItem(include_covered=False),
            summary=HelpCoverageSummaryItem(action=_counts(), menu=_counts(), reference=_reference()),
            groups=ConcurrentStableList(
                [
                    HelpCoverageGroupItem(
                        product_key="platform",
                        module_key="demo",
                        action=_counts(),
                        menu=_counts(),
                        reference=HelpCoverageGroupReferenceItem(
                            form_total=0, form_declared=0, field_total=0, field_declared=0
                        ),
                    )
                ]
            ),
            units=ConcurrentStableList(
                [
                    HelpCoverageUnitItem(
                        kind="action",
                        key="demo:create",
                        product_key="platform",
                        module_key="demo",
                        business_code="demo",
                        model_id=7,
                        covered=True,
                        status="covered",
                    )
                ]
            ),
            exemptions=HelpCoverageExemptionsItem(),
            reconciliation=HelpCoverageReconciliationItem(
                anchors=HelpCoverageAnchorCountsItem(menu=0, form=0, field=0, button=0, action=0),
                covered=coverage.HelpCoverageCoveredItem(menu=0, action=0),
                reference_anchor_counts=HelpCoverageAnchorCountsItem(menu=0, form=0, field=0, button=0, action=0),
                consistent=True,
            ),
            verdict=HelpCoverageVerdictItem(blocked=False, action_gap=0, menu_gap=0, consistent=True),
        )

        dumped = response.model_dump(mode="json")

        assert dumped["units"][0]["model_id"] == "7"
        assert dumped["groups"][0]["module_key"] == "demo"
        assert dumped["baseline_diff"] is None
