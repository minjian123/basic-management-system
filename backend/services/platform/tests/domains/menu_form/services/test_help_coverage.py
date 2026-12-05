"""帮助覆盖率台账服务（Kiwi 3300）：只读快照 → 纯函数引擎 → 契约，加参考统计两态。

服务本身很薄（读豁免文件、读快照、调引擎、必要时把参考统计置零），但**两态**与**过滤**是它自己的
语义：`include_reference=False` 时不是「不返回」，而是把所有参考数字**置零**（结构与命令行同构，
前端不必写两套渲染）。口径细节在基座引擎（B2 已收口），本文件只验委托与置零。
"""

from __future__ import annotations

from datetime import date

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.help.coverage import HelpCoverageExemptionError, HelpCoverageScope
from bms_platform.domains.menu_form.services.help_coverage import HelpCoverageService
from tests_support.cases import PlatformDbCase
from tests_support.role import ensure_action, ensure_business, seed_permission

pytestmark = pytest.mark.kiwi_id(3300)

_AS_OF = date.today()
"""台账判定日期：**必须取当天**。

写死过去某天时，CI 每轮重建库后所有行都是「今天」造的，一律晚于 as_of ⇒ 台账恒为空
（`len(units) >= 1` 必红，2026-12-05 服务子流水线实测）。取当天既满足「造数即生效」，
又不依赖库里是否留着历史行。
"""
_NO_PATHS: ConcurrentStableList[str] = ConcurrentStableList()
_EMPTY: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList()
"""空过滤器（方法默认值用模块常量，避免签名里调构造触发 B008）。"""


def _scope(
    *,
    product_keys: ConcurrentStableFrozenList[str] = _EMPTY,
    module_keys: ConcurrentStableFrozenList[str] = _EMPTY,
    kinds: ConcurrentStableFrozenList[str] = _EMPTY,
    include_covered: bool = False,
) -> HelpCoverageScope:
    """构造过滤范围。"""
    return HelpCoverageScope(
        product_keys=product_keys,
        module_keys=module_keys,
        kinds=kinds,
        include_covered=include_covered,
    )


class _CoverageCase(PlatformDbCase):
    """台账用例的公共构造。"""

    def service(self, paths: ConcurrentStableList[str] | None = None) -> HelpCoverageService:
        """构造覆盖率台账服务。"""
        return HelpCoverageService(session=self.session, exemption_paths=paths if paths is not None else _NO_PATHS)

    async def own_covered_business(self, *, suffix: str = "cov") -> str:
        """造一个「业务码 + 动作码 + 权限码」并返回业务码。"""
        code = self.slug(suffix)
        business_id = await ensure_business(self.session, code=code)
        action_id = await ensure_action(self.session, code=self.slug(f"{suffix}-act"))
        await seed_permission(self.session, business_id=business_id, action_id=action_id)
        return code


class TestLedgerShape(_CoverageCase):
    """台账结构与委托。"""

    async def test_returns_ledger_with_schema_and_scope(self) -> None:
        """返回结构：结构版本 / 载荷类型 / 判定日期 / 回显范围。"""
        await self.own_covered_business(suffix="shape")

        ledger = await self.service().load(as_of=_AS_OF, scope=_scope(), include_reference=True)

        assert ledger.schema_version >= 1
        assert ledger.kind == "help-coverage"
        assert ledger.as_of == _AS_OF.isoformat()
        assert list(ledger.scope.product_keys) == []
        assert ledger.scope.include_covered is False
        assert ledger.verdict.consistent is True

    async def test_groups_are_structured_on_shared_library(self) -> None:
        """不设过滤时的分组结构（分组按产品归集；空库时分组与明细都可能为空）。

        原断言是「共享库必然有登记业务码」——它依赖**平台批次先跑**造出的产品 / 模块 / 登记行；
        服务子流水线只跑本服务、或库刚由初始化阶段重建时该前提不成立（2026-12-05 实测 0 >= 1）。
        故这里只校验结构不变量：分组必带产品键、明细类别属已知取值域。
        """
        ledger = await self.service().load(as_of=_AS_OF, scope=_scope(), include_reference=True)

        assert all(group.product_key for group in ledger.groups)
        assert all(unit.kind in {"action", "menu"} for unit in ledger.units)

    async def test_unknown_product_filter_yields_empty_ledger(self) -> None:
        """过滤到不存在的产品：分组与明细为空、摘要计数归零。"""
        ledger = await self.service().load(
            as_of=_AS_OF,
            scope=_scope(product_keys=ConcurrentStableFrozenList([self.slug("absent")])),
            include_reference=True,
        )

        assert list(ledger.groups) == []
        assert list(ledger.units) == []
        assert ledger.summary.action.total == 0
        assert ledger.summary.menu.total == 0


class TestReferenceToggle(_CoverageCase):
    """参考统计两态。"""

    async def test_reference_kept_when_requested(self) -> None:
        """`include_reference=True`：摘要与分组都带参考统计。"""
        ledger = await self.service().load(as_of=_AS_OF, scope=_scope(), include_reference=True)

        if ledger.groups:
            assert ledger.groups[0].reference.form_total >= 0
        assert ledger.summary.reference.action_fallback.total >= 0

    async def test_reference_zeroed_when_not_requested(self) -> None:
        """`include_reference=False`：参考数字全部置零、有效率记 1.0，结构不变。"""
        ledger = await self.service().load(as_of=_AS_OF, scope=_scope(), include_reference=False)

        assert ledger.summary.reference.form.total == 0
        assert ledger.summary.reference.form.covered == 0
        assert ledger.summary.reference.form.coverage == 1.0
        assert ledger.summary.reference.field.total == 0
        assert ledger.summary.reference.action_fallback.declared == 0
        assert ledger.summary.reference.action_fallback.gap == 0
        for group in ledger.groups:
            assert group.reference.form_total == 0
            assert group.reference.field_declared == 0


class TestFilters(_CoverageCase):
    """明细过滤。"""

    async def test_kinds_filter_limits_units(self) -> None:
        """只留动作类明细时，明细里不再出现菜单类。"""
        await self.own_covered_business(suffix="kind")

        ledger = await self.service().load(
            as_of=_AS_OF,
            scope=_scope(kinds=ConcurrentStableFrozenList(["action"]), include_covered=True),
            include_reference=False,
        )

        assert all(unit.kind == "action" for unit in ledger.units)

    async def test_include_covered_exposes_covered_rows(self) -> None:
        """`include_covered=True` 的明细是默认口径的超集（默认只给缺口与豁免）。"""
        await self.own_covered_business(suffix="covered")

        with_covered = await self.service().load(
            as_of=_AS_OF,
            scope=_scope(kinds=ConcurrentStableFrozenList(["action"]), include_covered=True),
            include_reference=False,
        )
        without_covered = await self.service().load(
            as_of=_AS_OF,
            scope=_scope(kinds=ConcurrentStableFrozenList(["action"]), include_covered=False),
            include_reference=False,
        )

        # 明细是**全表**口径：并行档里别的 worker 同时增删自己的行，而且它们可能落在「豁免」类别、
        # 只出现在默认口径里——两种视图的全局包含关系根本不成立（2026-12-05 实测两轮翻转）。
        # 口径收敛到「自己造的那条业务码」：默认口径是含已覆盖口径的子集。
        own = self.slug("covered")
        mine = {unit.key for unit in with_covered.units if unit.business_code == own}
        assert {unit.key for unit in without_covered.units if unit.business_code == own} <= mine
        assert all(not unit.covered for unit in without_covered.units)

    async def test_scope_is_echoed_back(self) -> None:
        """过滤范围原样回显（便于前端标注当前视图）。"""
        module_key = self.slug("mod")

        ledger = await self.service().load(
            as_of=_AS_OF,
            scope=_scope(
                module_keys=ConcurrentStableFrozenList([module_key]),
                kinds=ConcurrentStableFrozenList(["menu"]),
                include_covered=True,
            ),
            include_reference=False,
        )

        assert list(ledger.scope.module_keys) == [module_key]
        assert list(ledger.scope.kinds) == ["menu"]
        assert ledger.scope.include_covered is True


class TestExemptions(_CoverageCase):
    """豁免文件（服务委托基座读取器）。"""

    async def test_missing_file_is_treated_as_empty(self) -> None:
        """路径不存在视为无豁免（部署态缺省文件）。"""
        paths: ConcurrentStableList[str] = ConcurrentStableList([str(self.workdir / "not-there.json")])

        ledger = await self.service(paths).load(as_of=_AS_OF, scope=_scope(), include_reference=False)

        assert list(ledger.exemptions.applied) == []
        assert list(ledger.exemptions.expired) == []

    async def test_invalid_json_raises(self) -> None:
        """非法 JSON 即报错（豁免口径不可静默失效）。"""
        path = self.workdir / "bad-exemption.json"
        path.write_text("{bad", encoding="utf-8")
        paths: ConcurrentStableList[str] = ConcurrentStableList([str(path)])

        with pytest.raises(HelpCoverageExemptionError):
            await self.service(paths).load(as_of=_AS_OF, scope=_scope(), include_reference=False)
