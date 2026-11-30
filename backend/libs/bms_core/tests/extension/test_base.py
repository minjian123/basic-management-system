"""扩展点声明校验与生效清单排序（Kiwi 3033）。

为什么钉住：声明是启动期输入——必需实现缺失必须拒启并一次汇总全部缺失项，否则配置错配只在某次请求
解析插件时才 500；执行序决定规则链顺序，排序错会让同 `order` 的实现按字典序而非声明序执行。
"""

from __future__ import annotations

from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import PluginError
from bms_core.extension import base as extension_base
from bms_core.extension.base import (
    AUDIT_EXTENSION_KEY,
    DEFAULT_EXTENSION_ORDER,
    ERROR_MAPPING_KEY,
    EXTENSION_POINT_KEYS,
    EXTENSION_REQUIREMENT_NAME_RE,
    MAX_EXTENSION_ORDER,
    MIN_EXTENSION_ORDER,
    QUOTA_PROJECTION_KEY,
    RESOURCE_ACL_KEY,
    SCOPE_RULE_KEY,
    ExtensionRequirement,
    requirements_by_key,
    verify_extension_requirements,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3033)


# bare-collections:allow — 插件注册表快照是被测函数的只读入参类型，与实现同口径
def _snapshot(**groups: tuple[str, ...]) -> Any:
    """构造插件注册表快照（扩展点键 → 实现名集合）。"""
    return {key: {name: object() for name in names} for key, names in groups.items()}


class TestConstants(UnitCase):
    """扩展点键与执行序区间。"""

    def test_keys(self) -> None:
        """五个扩展点键固定（四类标准扩展点 + 资源级 ACL）。"""
        assert (SCOPE_RULE_KEY, ERROR_MAPPING_KEY, QUOTA_PROJECTION_KEY, AUDIT_EXTENSION_KEY, RESOURCE_ACL_KEY) == (
            "scope_rule",
            "error_mapping",
            "quota_projection",
            "audit_extension",
            "resource_acl",
        )
        assert (
            frozenset((SCOPE_RULE_KEY, ERROR_MAPPING_KEY, QUOTA_PROJECTION_KEY, AUDIT_EXTENSION_KEY, RESOURCE_ACL_KEY))
            == EXTENSION_POINT_KEYS
        )

    def test_order_bounds(self) -> None:
        """执行序缺省 100，区间 0~999。"""
        assert DEFAULT_EXTENSION_ORDER == 100
        assert (MIN_EXTENSION_ORDER, MAX_EXTENSION_ORDER) == (0, 999)

    def test_name_pattern(self) -> None:
        """实现名形态：小写标识符，允许点分。"""
        assert EXTENSION_REQUIREMENT_NAME_RE.match("msg.namespace") is not None
        assert EXTENSION_REQUIREMENT_NAME_RE.match("Declaration") is None


class TestRequirementValidation(UnitCase):
    """声明形态校验：启动期输入非法即拒。"""

    def test_valid_requirement(self) -> None:
        """合法声明带可读标识，缺省必需且执行序 100。"""
        requirement = ExtensionRequirement(plugin_key=SCOPE_RULE_KEY, plugin_name="declaration")

        assert requirement.label == "scope_rule:declaration"
        assert requirement.required is True
        assert requirement.order == DEFAULT_EXTENSION_ORDER

    def test_unknown_point_is_rejected(self) -> None:
        """扩展点键未知拒收（错误信息列出合法取值）。"""
        with pytest.raises(PluginError) as exc:
            ExtensionRequirement(plugin_key="unknown_point", plugin_name="declaration")

        assert "扩展点键未知" in str(exc.value)
        assert SCOPE_RULE_KEY in str(exc.value)

    def test_bad_name_is_rejected(self) -> None:
        """实现名形态非法拒收。"""
        with pytest.raises(PluginError) as exc:
            ExtensionRequirement(plugin_key=SCOPE_RULE_KEY, plugin_name="Bad-Name")

        assert "形态非法" in str(exc.value)

    def test_order_out_of_range_is_rejected(self) -> None:
        """执行序越界拒收（上下界都给）。"""
        for order in (MIN_EXTENSION_ORDER - 1, MAX_EXTENSION_ORDER + 1):
            with pytest.raises(PluginError) as exc:
                ExtensionRequirement(plugin_key=SCOPE_RULE_KEY, plugin_name="declaration", order=order)

            assert "执行序越界" in str(exc.value)


class TestVerify(UnitCase):
    """核对：必需缺失一次性汇总、可选缺失跳过、生效清单保序。"""

    def test_registered_requirements_enter_effective_list(self) -> None:
        """已登记的实现进入生效清单，顺序保持声明序。"""
        requirements = (
            ExtensionRequirement(plugin_key=SCOPE_RULE_KEY, plugin_name="a"),
            ExtensionRequirement(plugin_key=ERROR_MAPPING_KEY, plugin_name="b"),
        )

        effective = verify_extension_requirements(
            requirements, snapshot=_snapshot(scope_rule=("a",), error_mapping=("b",))
        )

        assert [item.label for item in effective] == ["scope_rule:a", "error_mapping:b"]

    def test_missing_required_is_aggregated(self) -> None:
        """必需实现缺失一次性汇总全部缺失项（含产品标识）。"""
        requirements = (
            ExtensionRequirement(plugin_key=SCOPE_RULE_KEY, plugin_name="a"),
            ExtensionRequirement(plugin_key=RESOURCE_ACL_KEY, plugin_name="b"),
        )

        with pytest.raises(PluginError) as exc:
            verify_extension_requirements(requirements, snapshot={}, product_label="biz")

        message = str(exc.value)
        assert message.startswith("biz｜")
        assert "scope_rule:a" in message
        assert "resource_acl:b" in message

    def test_missing_optional_is_skipped(self) -> None:
        """可选实现缺失时按声明跳过，不阻断启动。"""
        requirements = (
            ExtensionRequirement(plugin_key=SCOPE_RULE_KEY, plugin_name="a", required=False),
            ExtensionRequirement(plugin_key=ERROR_MAPPING_KEY, plugin_name="b"),
        )

        effective = verify_extension_requirements(requirements, snapshot=_snapshot(error_mapping=("b",)))

        assert [item.label for item in effective] == ["error_mapping:b"]

    def test_default_snapshot_is_used_when_absent(self) -> None:
        """未传快照时取默认注册表快照（构建期已冻结的那份）。"""
        self.monkeypatch.setattr(extension_base, "plugin_registry_snapshot", lambda: _snapshot(scope_rule=("a",)))
        requirements = (ExtensionRequirement(plugin_key=SCOPE_RULE_KEY, plugin_name="a"),)

        effective = verify_extension_requirements(requirements)

        assert [item.label for item in effective] == ["scope_rule:a"]


class TestRequirementsByKey(UnitCase):
    """按扩展点键筛选并按（执行序, 声明序）排序。"""

    def test_filters_and_sorts(self) -> None:
        """同键多实现按执行序升序，同序保持声明序。"""
        requirements: ConcurrentStableList[ExtensionRequirement] = ConcurrentStableList(
            (
                ExtensionRequirement(plugin_key=SCOPE_RULE_KEY, plugin_name="late", order=50),
                ExtensionRequirement(plugin_key=ERROR_MAPPING_KEY, plugin_name="other"),
                ExtensionRequirement(plugin_key=SCOPE_RULE_KEY, plugin_name="early", order=10),
                ExtensionRequirement(plugin_key=SCOPE_RULE_KEY, plugin_name="same_a", order=20),
                ExtensionRequirement(plugin_key=SCOPE_RULE_KEY, plugin_name="same_b", order=20),
            )
        )

        selected = requirements_by_key(requirements, SCOPE_RULE_KEY)

        assert [item.plugin_name for item in selected] == ["early", "same_a", "same_b", "late"]

    def test_empty_when_key_absent(self) -> None:
        """没有该键的声明时返回空清单。"""
        assert list(requirements_by_key(ConcurrentStableList(), SCOPE_RULE_KEY)) == []
