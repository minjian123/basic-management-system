"""参照拓扑模板展开（Kiwi 3043）。

为什么钉住：模板是「把已登记域一次性展开成拓扑行」的写入口径——展开错（未登记域被带出、
分组归属错、单元标识带下划线）会直接产出不可装载的拓扑。
"""

from __future__ import annotations

import dataclasses

import pytest

from bms_core.collaboration.topology_templates import (
    DEFAULT_UNIT_KEY,
    GROUPED_UNIT_PREFIX,
    TEMPLATE_GROUPED,
    TEMPLATE_ISOLATED,
    TEMPLATE_SINGLE,
    TEMPLATE_UNIT_PREFIX,
    TEMPLATES,
    TemplateRow,
    expand_template,
)
from bms_core.core.exceptions import ParamError
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3043)


class TestTemplateConstants(UnitCase):
    """模板名与单元标识常量。"""

    def test_templates_are_three_in_fixed_order(self) -> None:
        """三种模板按单体 / 分组 / 独立插入序登记。"""
        assert list(TEMPLATES) == [TEMPLATE_SINGLE, TEMPLATE_GROUPED, TEMPLATE_ISOLATED]
        assert DEFAULT_UNIT_KEY == "core"
        assert TEMPLATE_UNIT_PREFIX == "dom-"
        assert GROUPED_UNIT_PREFIX == "grp-"

    def test_template_row_is_frozen(self) -> None:
        """展开行是值对象（写入前可复制调整，不就地改写）。"""
        row = TemplateRow(domain_key="role", unit_key="core")

        with pytest.raises(dataclasses.FrozenInstanceError):
            row.unit_key = "dom-role"  # type: ignore[misc]


class TestExpandTemplate(UnitCase):
    """三种模板的展开结果。"""

    def test_single_puts_all_domains_into_core_unit(self) -> None:
        """单体型：全部已登记域落同一单元。"""
        rows = expand_template(TEMPLATE_SINGLE, ("role", "user", "tenant"))

        assert [(row.domain_key, row.unit_key) for row in rows] == [
            ("role", "core"),
            ("user", "core"),
            ("tenant", "core"),
        ]

    def test_grouped_assigns_prefix_units_by_domain_fragment(self) -> None:
        """分组型：采购独立成组，仓储与销售合并成运营组，其余落公共单元。"""
        rows = expand_template(TEMPLATE_GROUPED, ("purchase", "warehouse", "sales", "role"))

        assert [(row.domain_key, row.unit_key) for row in rows] == [
            ("purchase", "grp-purchase"),
            ("warehouse", "grp-ops"),
            ("sales", "grp-ops"),
            ("role", "core"),
        ]

    def test_grouped_matches_domain_suffix_fragment(self) -> None:
        """分组型按域标识末段片段归属（如 `biz_purchase` 归采购组）。"""
        rows = expand_template(TEMPLATE_GROUPED, ("biz_purchase", "biz_warehouse"))

        assert [row.unit_key for row in rows] == ["grp-purchase", "grp-ops"]

    def test_isolated_prefixes_each_domain_and_normalizes_underscore(self) -> None:
        """独立型：每域一个单元，下划线换连字符（单元命名不含下划线）。"""
        rows = expand_template(TEMPLATE_ISOLATED, ("role", "identity_provider"))

        assert [(row.domain_key, row.unit_key) for row in rows] == [
            ("role", "dom-role"),
            ("identity_provider", "dom-identity-provider"),
        ]

    def test_empty_domain_set_expands_to_nothing(self) -> None:
        """未登记任何域时展开为空（不凭空产出单元）。"""
        assert not expand_template(TEMPLATE_SINGLE, ())

    def test_unknown_template_is_rejected(self) -> None:
        """未知模板即拒（错误消息列出可选模板）。"""
        with pytest.raises(ParamError) as exc:
            expand_template("cluster", ("role",))

        self.assert_error(exc.value, code=10001)
        assert "single" in str(exc.value)
        assert "isolated" in str(exc.value)
