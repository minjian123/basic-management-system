"""帮助覆盖率台账引擎（Kiwi 2920）。

为什么钉住：本模块是「声明面覆盖率」的唯一判定引擎（命令行与接口共用，保证数字一致），纯函数、
同一输入两次输出逐字节一致。六处错了都会得出错误结论且不报错：
① **基准**：动作=启用且有权限码的按钮；菜单=启用、有组件、挂表单且业务码有权限码——
   基准放宽一格，覆盖率就会被「目录节点」和「无权限码业务」稀释；
② **豁免**：只认未过期且键在基准内的条目；过期仍计缺口、基准外即陈旧（陈旧不进分母但要报出来）；
③ **产品段**：豁免可声明 `product_key`，给出时必须与台账推导值一致（防止豁免串到别的产品）；
④ **对账**：已覆盖数 + 孤儿数必须等于 08_01 登记的锚点总数，且跨表锚点不得重复；
⑤ **强档阻断**：豁免后仍有缺口或对账不一致即阻断（不能只看原始覆盖率）；
⑥ **确定性**：固定排序、固定浮点格式、`as_of` 显式入参，无隐式时间戳。
"""

# pyright: reportPrivateUsage=false, reportIndexIssue=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.help.anchors import HelpAnchorKind
from bms_core.help.coverage import (
    COVERAGE_KIND_ACTION,
    COVERAGE_KIND_MENU,
    HELP_COVERAGE_SCHEMA_VERSION,
    HelpCoverageAction,
    HelpCoverageAnchor,
    HelpCoverageBaselineError,
    HelpCoverageExemption,
    HelpCoverageExemptionError,
    HelpCoverageExemptionSet,
    HelpCoverageFallback,
    HelpCoverageMenu,
    HelpCoverageModule,
    HelpCoverageReferenceRow,
    HelpCoverageScope,
    HelpCoverageSnapshot,
    build_baseline_diff,
    build_help_coverage_ledger,
    ledger_is_blocked,
    ledger_payload,
    load_help_coverage_exemptions,
    render_json,
    render_markdown,
    render_text,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2920)

_AS_OF = date(2026, 11, 29)
"""判定日期（豁免过期以它为准；不取系统时间）。"""


def _exemptions(*entries: HelpCoverageExemption) -> HelpCoverageExemptionSet:
    """构造豁免集合（读取路径固定为一条留痕）。

    Args:
        entries: 豁免条目。

    Returns:
        HelpCoverageExemptionSet: 豁免集合。
    """
    return HelpCoverageExemptionSet(
        entries=ConcurrentStableFrozenList(entries),
        paths=ConcurrentStableFrozenList(("test.json",)),
    )


def _snapshot() -> HelpCoverageSnapshot:
    """构造标准快照：两个模块、三个动作、四个菜单。

    Returns:
        HelpCoverageSnapshot: 平台元数据快照。
    """
    return HelpCoverageSnapshot(
        actions=ConcurrentStableFrozenList(
            (
                HelpCoverageAction(
                    model_id=101,
                    business_code="user",
                    action_code="create",
                    button_name="新建",
                    menu_paths=ConcurrentStableFrozenList(("/user",)),
                    help_key="platform:user::create",
                    fallback_help_key="platform::::create",
                ),
                HelpCoverageAction(
                    model_id=102,
                    business_code="user",
                    action_code="delete",
                    button_name="删除",
                    menu_paths=ConcurrentStableFrozenList(("/user/list",)),
                    help_key=None,
                    fallback_help_key=None,
                ),
                HelpCoverageAction(
                    model_id=201,
                    business_code="order",
                    action_code="create",
                    button_name="新建订单",
                    menu_paths=ConcurrentStableFrozenList(("/order",)),
                    help_key=None,
                    fallback_help_key="platform::::create",
                ),
            )
        ),
        menus=ConcurrentStableFrozenList(
            (
                HelpCoverageMenu(
                    model_id=301,
                    path="/user",
                    business_codes=ConcurrentStableFrozenList(("user",)),
                    help_key="platform:user:::",
                ),
                HelpCoverageMenu(
                    model_id=302,
                    path="/user/list",
                    business_codes=ConcurrentStableFrozenList(("user",)),
                    help_key=None,
                ),
                HelpCoverageMenu(
                    model_id=303,
                    path="/dir",
                    business_codes=ConcurrentStableFrozenList(),
                    help_key=None,
                ),
                HelpCoverageMenu(
                    model_id=304,
                    path="/order",
                    business_codes=ConcurrentStableFrozenList(("order",)),
                    help_key=None,
                ),
            )
        ),
        modules=ConcurrentStableFrozenList(
            (
                HelpCoverageModule(business_code="user", product_key="platform", module_key="user", registered=True),
                HelpCoverageModule(business_code="order", product_key="biz", module_key="order", registered=True),
            )
        ),
        reference_rows=ConcurrentStableFrozenList(
            (
                HelpCoverageReferenceRow(business_code="user", kind="form", help_key="platform:user:form::"),
                HelpCoverageReferenceRow(business_code="user", kind="field", help_key=None),
                HelpCoverageReferenceRow(business_code="order", kind="form", help_key=None),
            )
        ),
        action_fallbacks=ConcurrentStableFrozenList(
            (HelpCoverageFallback(action_code="create", help_key="platform::::create"),)
        ),
        anchors=ConcurrentStableFrozenList(
            (
                HelpCoverageAnchor(
                    kind=HelpAnchorKind.MENU, table="sys_menu", model_id=301, help_key="platform:user:::"
                ),
                HelpCoverageAnchor(kind=HelpAnchorKind.BUTTON, table="sys_button", model_id=101, help_key="x"),
                HelpCoverageAnchor(
                    kind=HelpAnchorKind.FORM,
                    table="sys_form",
                    model_id=401,
                    help_key="platform:user:form::",
                ),
                HelpCoverageAnchor(kind=HelpAnchorKind.FIELD, table="sys_field", model_id=402, help_key="y"),
                HelpCoverageAnchor(kind=HelpAnchorKind.ACTION, table="sys_action", model_id=403, help_key="z"),
            )
        ),
        business_codes_with_permission=ConcurrentStableFrozenList(("user",)),
    )


def _ledger(*, exemptions: HelpCoverageExemptionSet | None = None, scope: HelpCoverageScope | None = None):
    """按标准快照构建台账。

    Args:
        exemptions: 豁免集合。
        scope: 过滤范围。

    Returns:
        HelpCoverageLedger: 台账。
    """
    return build_help_coverage_ledger(_snapshot(), as_of=_AS_OF, exemptions=exemptions, scope=scope)


class _FileCase(UnitCase):
    """公共前置：用例临时目录写豁免文件。"""

    def write(self, name: str, payload: object) -> Path:
        """写一份 JSON 豁免文件。

        Args:
            name: 文件名。
            payload: JSON 内容。

        Returns:
            Path: 文件路径。
        """
        path = self.workdir / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def exemption(self, **overrides: object) -> dict[str, object]:  # bare-collections:allow - JSON 载荷须内置 dict
        """构造一条合法豁免条目（可覆写字段）。

        Args:
            **overrides: 字段覆写。

        Returns:
            dict[str, object]: 条目。
        """
        entry: dict[str, object] = {  # bare-collections:allow - 同上（JSON 载荷）
            "kind": COVERAGE_KIND_ACTION,
            "key": "user:delete",
            "owner": "08_04",
            "reason": "帮助文案随下个迭代补齐",
            "expires_at": "2026-12-31",
        }
        entry.update(overrides)
        return entry

    # bare-collections:allow - JSON 载荷须内置 dict
    def file(self, *entries: object, **top: object) -> dict[str, object]:
        """构造豁免文件顶层对象。

        Args:
            *entries: 条目。
            **top: 顶层字段覆写。

        Returns:
            dict[str, object]: 顶层对象。
        """
        payload: dict[str, object] = {  # bare-collections:allow - 同上（JSON 载荷）
            "schema_version": HELP_COVERAGE_SCHEMA_VERSION,
            "exemptions": list(entries),
        }
        payload.update(top)
        return payload


class TestExemptionLoading(_FileCase):
    """豁免文件解析与逐字段校验。"""

    def test_no_paths_yields_empty_set(self) -> None:
        """不给路径即无豁免（不报错）。"""
        loaded = load_help_coverage_exemptions(ConcurrentStableList())

        assert not loaded.entries
        assert not loaded.paths

    def test_missing_path_skipped_by_default(self) -> None:
        """缺省文件不存在视为空（不算错误）。"""
        loaded = load_help_coverage_exemptions(ConcurrentStableList((str(self.workdir / "absent.json"),)))

        assert not loaded.entries
        assert not loaded.paths

    def test_missing_path_strict_raises(self) -> None:
        """显式路径缺失在严格模式报错。"""
        with pytest.raises(HelpCoverageExemptionError, match="豁免文件不存在"):
            load_help_coverage_exemptions(ConcurrentStableList((str(self.workdir / "absent.json"),)), strict_paths=True)

    def test_valid_file_parsed(self) -> None:
        """合法文件解析出条目与实际路径。"""
        path = self.write("ok.json", self.file(self.exemption(product_key="platform")))

        loaded = load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

        assert len(loaded.entries) == 1
        entry = loaded.entries[0]
        assert (entry.kind, entry.key, entry.owner) == (COVERAGE_KIND_ACTION, "user:delete", "08_04")
        assert entry.expires_at == date(2026, 12, 31)
        assert entry.product_key == "platform"
        assert list(loaded.paths) == [str(path)]

    def test_invalid_json_raises(self) -> None:
        """非 JSON 报错。"""
        path = self.workdir / "bad.json"
        path.write_text("{not json", encoding="utf-8")

        with pytest.raises(HelpCoverageExemptionError, match="不可读或不是合法 JSON"):
            load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

    def test_top_level_not_object(self) -> None:
        """顶层须为对象。"""
        path = self.write("list.json", [1, 2])

        with pytest.raises(HelpCoverageExemptionError, match="顶层须为对象"):
            load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

    def test_unknown_top_level_key(self) -> None:
        """顶层未知字段报错（拼错字段名不会被忽略）。"""
        path = self.write("top.json", self.file(extra=1))

        with pytest.raises(HelpCoverageExemptionError, match="含未知字段"):
            load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

    def test_schema_version_mismatch(self) -> None:
        """结构版本不符报错。"""
        path = self.write("version.json", self.file(schema_version=99))

        with pytest.raises(HelpCoverageExemptionError, match="schema_version 非法"):
            load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

    def test_exemptions_not_array(self) -> None:
        """条目段须为数组。"""
        path = self.write("entries.json", self.file(exemptions="x"))

        with pytest.raises(HelpCoverageExemptionError, match="须为数组"):
            load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

    def test_entry_not_object(self) -> None:
        """条目须为对象。"""
        path = self.write("entry.json", self.file("x"))

        with pytest.raises(HelpCoverageExemptionError, match="须为对象"):
            load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

    def test_entry_unknown_key(self) -> None:
        """条目未知字段报错。"""
        path = self.write("entry_key.json", self.file(self.exemption(note="x")))

        with pytest.raises(HelpCoverageExemptionError, match="含未知字段"):
            load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

    def test_kind_illegal(self) -> None:
        """类别只能是动作 / 菜单。"""
        path = self.write("kind.json", self.file(self.exemption(kind="form")))

        with pytest.raises(HelpCoverageExemptionError, match="kind 非法"):
            load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

    def test_key_blank(self) -> None:
        """键缺失或为空报错。"""
        path = self.write("key.json", self.file(self.exemption(key="  ")))

        with pytest.raises(HelpCoverageExemptionError, match="key 缺失或为空"):
            load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

    def test_owner_blank(self) -> None:
        """归口缺失或为空报错。"""
        path = self.write("owner.json", self.file(self.exemption(owner="")))

        with pytest.raises(HelpCoverageExemptionError, match="owner 缺失或为空"):
            load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

    def test_reason_too_short(self) -> None:
        """理由少于 10 字报错（拒绝「暂时跳过」式空话）。"""
        path = self.write("reason.json", self.file(self.exemption(reason="暂时跳过")))

        with pytest.raises(HelpCoverageExemptionError, match="至少 10 字"):
            load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

    def test_expires_missing(self) -> None:
        """失效日期缺失（非字符串）报错。"""
        path = self.write("expires.json", self.file(self.exemption(expires_at=None)))

        with pytest.raises(HelpCoverageExemptionError, match="expires_at 缺失"):
            load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

    def test_expires_illegal(self) -> None:
        """失效日期格式非法报错。"""
        path = self.write("expires_bad.json", self.file(self.exemption(expires_at="2026/12/31")))

        with pytest.raises(HelpCoverageExemptionError, match="expires_at 非法"):
            load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

    def test_product_key_illegal(self) -> None:
        """产品段为空串或非字符串报错。"""
        for product in ("", 1):
            path = self.write(f"product_{product!r}.json", self.file(self.exemption(product_key=product)))

            with pytest.raises(HelpCoverageExemptionError, match="product_key 非法"):
                load_help_coverage_exemptions(ConcurrentStableList((str(path),)))

    def test_duplicate_entry_across_files(self) -> None:
        """同一 `类别:键` 出现在两份文件即报错（重复豁免会掩盖真实缺口）。"""
        first = self.write("a.json", self.file(self.exemption()))
        second = self.write("b.json", self.file(self.exemption()))

        with pytest.raises(HelpCoverageExemptionError, match="豁免条目重复"):
            load_help_coverage_exemptions(ConcurrentStableList((str(first), str(second))))


class TestLedgerCounts(UnitCase):
    """台账计数：动作 / 菜单基准与双覆盖率。"""

    def test_action_counts(self) -> None:
        """三个动作：一个已声明、两个缺口；覆盖率 1/3。"""
        ledger = _ledger()

        assert ledger.actions.total == 3
        assert ledger.actions.covered == 1
        assert ledger.actions.exempt == 0
        assert ledger.actions.gap == 2
        assert ledger.actions.coverage == 0.3333
        assert ledger.actions.effective_coverage == 0.3333

    def test_menu_baseline_filters_directory_and_missing_permission(self) -> None:
        """目录节点（无业务码）与业务无权限码的菜单不进分母。"""
        ledger = _ledger()

        assert ledger.menus.total == 2
        assert ledger.menus.covered == 1
        assert ledger.menus.gap == 1
        keys = [unit.key for unit in ledger.units]

        assert "/dir" not in keys
        assert "/order" not in keys

    def test_units_carry_attribution(self) -> None:
        """明细带产品 / 模块归属、业务码与动作码。"""
        units = {unit.key: unit for unit in _ledger().units}

        assert units["user:delete"].product_key == "platform"
        assert units["user:delete"].module_key == "user"
        assert units["user:delete"].action_code == "delete"
        assert units["user:delete"].business_code == "user"
        assert list(units["user:delete"].menu_paths) == ["/user/list"]
        assert units["user:delete"].fallback_help_key is None
        assert units["order:create"].product_key == "biz"
        assert units["order:create"].fallback_help_key == "platform::::create"

    def test_multi_business_menu_takes_smallest_code(self) -> None:
        """菜单挂多个有权限码的业务码时取字典序最小并标记 multi_business。"""
        snapshot = HelpCoverageSnapshot(
            actions=ConcurrentStableFrozenList(),
            menus=ConcurrentStableFrozenList(
                (
                    HelpCoverageMenu(
                        model_id=1,
                        path="/mix",
                        business_codes=ConcurrentStableFrozenList(("zeta", "alpha")),
                        help_key=None,
                    ),
                )
            ),
            modules=ConcurrentStableFrozenList(),
            reference_rows=ConcurrentStableFrozenList(),
            action_fallbacks=ConcurrentStableFrozenList(),
            anchors=ConcurrentStableFrozenList(),
            business_codes_with_permission=ConcurrentStableFrozenList(("alpha", "zeta")),
        )

        ledger = build_help_coverage_ledger(snapshot, as_of=_AS_OF)

        unit = ledger.units[0]
        assert unit.business_code == "alpha"
        assert unit.multi_business is True
        assert unit.product_key == "platform"
        assert unit.module_key == "alpha"

    def test_unregistered_business_falls_back_to_platform(self) -> None:
        """业务码不在登记表时产品段记 platform、模块名以业务码兼作。"""
        snapshot = HelpCoverageSnapshot(
            actions=ConcurrentStableFrozenList(
                (
                    HelpCoverageAction(
                        model_id=1,
                        business_code="unknown_biz",
                        action_code="create",
                        button_name="x",
                        menu_paths=ConcurrentStableFrozenList(),
                        help_key=None,
                        fallback_help_key=None,
                    ),
                )
            ),
            menus=ConcurrentStableFrozenList(),
            modules=ConcurrentStableFrozenList(),
            reference_rows=ConcurrentStableFrozenList(),
            action_fallbacks=ConcurrentStableFrozenList(),
            anchors=ConcurrentStableFrozenList(),
            business_codes_with_permission=ConcurrentStableFrozenList(),
        )

        unit = build_help_coverage_ledger(snapshot, as_of=_AS_OF).units[0]

        assert (unit.product_key, unit.module_key) == ("platform", "unknown_biz")

    def test_module_conflict_keeps_smallest(self) -> None:
        """同一业务码两条冲突登记时保留字典序最小的一条（不静默取后者）。"""
        snapshot = HelpCoverageSnapshot(
            actions=ConcurrentStableFrozenList(
                (
                    HelpCoverageAction(
                        model_id=1,
                        business_code="shared",
                        action_code="create",
                        button_name="x",
                        menu_paths=ConcurrentStableFrozenList(),
                        help_key=None,
                        fallback_help_key=None,
                    ),
                )
            ),
            menus=ConcurrentStableFrozenList(),
            modules=ConcurrentStableFrozenList(
                (
                    HelpCoverageModule(business_code="shared", product_key="zeta", module_key="z", registered=True),
                    HelpCoverageModule(business_code="shared", product_key="alpha", module_key="a", registered=True),
                )
            ),
            reference_rows=ConcurrentStableFrozenList(),
            action_fallbacks=ConcurrentStableFrozenList(),
            anchors=ConcurrentStableFrozenList(),
            business_codes_with_permission=ConcurrentStableFrozenList(),
        )

        unit = build_help_coverage_ledger(snapshot, as_of=_AS_OF).units[0]

        assert (unit.product_key, unit.module_key) == ("alpha", "a")

    def test_identical_module_entries_keep_single(self) -> None:
        """同一业务码重复登记且归属完全相同：保留一条且不产生冲突分支。"""
        snapshot = HelpCoverageSnapshot(
            actions=ConcurrentStableFrozenList(
                (
                    HelpCoverageAction(
                        model_id=1,
                        business_code="dup",
                        action_code="create",
                        button_name="x",
                        menu_paths=ConcurrentStableFrozenList(),
                        help_key=None,
                        fallback_help_key=None,
                    ),
                )
            ),
            menus=ConcurrentStableFrozenList(),
            modules=ConcurrentStableFrozenList(
                (
                    HelpCoverageModule(business_code="dup", product_key="platform", module_key="dup", registered=True),
                    HelpCoverageModule(business_code="dup", product_key="platform", module_key="dup", registered=True),
                )
            ),
            reference_rows=ConcurrentStableFrozenList(),
            action_fallbacks=ConcurrentStableFrozenList(),
            anchors=ConcurrentStableFrozenList(),
            business_codes_with_permission=ConcurrentStableFrozenList(),
        )

        unit = build_help_coverage_ledger(snapshot, as_of=_AS_OF).units[0]

        assert (unit.product_key, unit.module_key) == ("platform", "dup")

    def test_rate_rounds_to_four_decimals(self) -> None:
        """覆盖率保留四位小数（同一输入两次输出一致）。"""
        first = _ledger().actions.coverage
        second = _ledger().actions.coverage

        assert first == second == 0.3333


class TestExemptions(UnitCase):
    """豁免：生效 / 过期 / 陈旧与产品段校验。"""

    def test_applied_exemption_turns_gap_into_exempt(self) -> None:
        """生效豁免进「已豁免」计数，缺口相应减少。"""
        exemptions = _exemptions(
            HelpCoverageExemption(
                kind=COVERAGE_KIND_ACTION,
                key="user:delete",
                owner="08_04",
                reason="帮助文案随下个迭代补齐",
                expires_at=date(2026, 12, 31),
            )
        )

        ledger = _ledger(exemptions=exemptions)

        assert ledger.actions.exempt == 1
        assert ledger.actions.gap == 1
        assert ledger.actions.effective_coverage == 0.6667
        assert [entry.key for entry in ledger.applied_exemptions] == ["user:delete"]
        assert {unit.key: unit.status for unit in ledger.units}["user:delete"] == "exempt"

    def test_expired_exemption_still_gap(self) -> None:
        """过期豁免仍计缺口，但进「过期」清单（便于催办）。"""
        exemptions = _exemptions(
            HelpCoverageExemption(
                kind=COVERAGE_KIND_ACTION,
                key="user:delete",
                owner="08_04",
                reason="帮助文案随下个迭代补齐",
                expires_at=date(2026, 1, 1),
            )
        )

        ledger = _ledger(exemptions=exemptions)

        assert ledger.actions.exempt == 0
        assert ledger.actions.gap == 2
        assert [entry.key for entry in ledger.expired_exemptions] == ["user:delete"]

    def test_exemption_on_coverage_day_is_valid(self) -> None:
        """失效日期当日仍有效（含当日）。"""
        exemptions = _exemptions(
            HelpCoverageExemption(
                kind=COVERAGE_KIND_ACTION,
                key="user:delete",
                owner="08_04",
                reason="帮助文案随下个迭代补齐",
                expires_at=_AS_OF,
            )
        )

        assert _ledger(exemptions=exemptions).actions.exempt == 1

    def test_stale_exemption_reported(self) -> None:
        """基准内不存在的键记陈旧（不进分母，但要报出来清理）。"""
        exemptions = _exemptions(
            HelpCoverageExemption(
                kind=COVERAGE_KIND_ACTION,
                key="user:absent",
                owner="08_04",
                reason="历史缺口已随重构消除",
                expires_at=date(2026, 12, 31),
            )
        )

        ledger = _ledger(exemptions=exemptions)

        assert [entry.key for entry in ledger.stale_exemptions] == ["user:absent"]
        assert not ledger.applied_exemptions

    def test_product_key_mismatch_raises(self) -> None:
        """豁免声明的产品段与台账推导值不一致即报错（防止串到别的产品）。"""
        exemptions = _exemptions(
            HelpCoverageExemption(
                kind=COVERAGE_KIND_ACTION,
                key="user:delete",
                owner="08_04",
                reason="帮助文案随下个迭代补齐",
                expires_at=date(2026, 12, 31),
                product_key="biz",
            )
        )

        with pytest.raises(HelpCoverageExemptionError, match="product_key 与台账不一致"):
            _ledger(exemptions=exemptions)

    def test_product_key_match_accepted(self) -> None:
        """产品段一致时正常生效。"""
        exemptions = _exemptions(
            HelpCoverageExemption(
                kind=COVERAGE_KIND_ACTION,
                key="user:delete",
                owner="08_04",
                reason="帮助文案随下个迭代补齐",
                expires_at=date(2026, 12, 31),
                product_key="platform",
            )
        )

        assert _ledger(exemptions=exemptions).actions.exempt == 1

    def test_product_key_for_absent_unit_ignored(self) -> None:
        """陈旧豁免的产品段不做一致性校验（无对应单元）。"""
        exemptions = _exemptions(
            HelpCoverageExemption(
                kind=COVERAGE_KIND_MENU,
                key="/absent",
                owner="08_04",
                reason="历史菜单已下线",
                expires_at=date(2026, 12, 31),
                product_key="biz",
            )
        )

        assert [entry.key for entry in _ledger(exemptions=exemptions).stale_exemptions] == ["/absent"]

    def test_exemptions_sorted(self) -> None:
        """豁免三组均按类别 / 键 / 日期排序（输出确定）。"""
        exemptions = _exemptions(
            HelpCoverageExemption(
                kind=COVERAGE_KIND_MENU,
                key="/user/list",
                owner="08_04",
                reason="菜单帮助文案待补",
                expires_at=date(2026, 12, 31),
            ),
            HelpCoverageExemption(
                kind=COVERAGE_KIND_ACTION,
                key="user:delete",
                owner="08_04",
                reason="帮助文案随下个迭代补齐",
                expires_at=date(2026, 12, 31),
            ),
        )

        ledger = _ledger(exemptions=exemptions)

        assert [entry.kind for entry in ledger.applied_exemptions] == [COVERAGE_KIND_ACTION, COVERAGE_KIND_MENU]


class TestScope(UnitCase):
    """范围过滤：产品 / 模块 / 类别 / 是否含已覆盖。"""

    def test_product_filter(self) -> None:
        """按产品过滤后只剩该产品单元，计数同步收敛。"""
        ledger = _ledger(
            scope=HelpCoverageScope(
                product_keys=ConcurrentStableFrozenList(("biz",)),
                module_keys=ConcurrentStableFrozenList(),
                kinds=ConcurrentStableFrozenList(),
                include_covered=False,
            )
        )

        assert ledger.actions.total == 1
        assert [unit.key for unit in ledger.units] == ["order:create"]
        assert ledger.menus.total == 0
        assert ledger.reference.form.total == 1

    def test_module_filter(self) -> None:
        """按模块过滤（同产品不同模块分开看）。"""
        ledger = _ledger(
            scope=HelpCoverageScope(
                product_keys=ConcurrentStableFrozenList(),
                module_keys=ConcurrentStableFrozenList(("user",)),
                kinds=ConcurrentStableFrozenList(),
                include_covered=False,
            )
        )

        assert ledger.actions.total == 2
        assert {unit.module_key for unit in ledger.units} == {"user"}

    def test_kind_filter_on_units_only(self) -> None:
        """类别过滤只影响明细，不影响计数（计数是「分母口径」）。"""
        ledger = _ledger(
            scope=HelpCoverageScope(
                product_keys=ConcurrentStableFrozenList(),
                module_keys=ConcurrentStableFrozenList(),
                kinds=ConcurrentStableFrozenList((COVERAGE_KIND_MENU,)),
                include_covered=False,
            )
        )

        assert ledger.actions.total == 3
        assert {unit.kind for unit in ledger.units} == {COVERAGE_KIND_MENU}

    def test_include_covered_adds_covered_units(self) -> None:
        """含已覆盖时明细出现 covered 行（基线对比需要全量明细）。"""
        ledger = _ledger(
            scope=HelpCoverageScope(
                product_keys=ConcurrentStableFrozenList(),
                module_keys=ConcurrentStableFrozenList(),
                kinds=ConcurrentStableFrozenList(),
                include_covered=True,
            )
        )

        statuses = {unit.status for unit in ledger.units}
        assert statuses == {"covered", "gap"}
        assert len(ledger.units) == 5

    def test_units_sorted_by_kind_then_keys(self) -> None:
        """明细固定排序：动作先于菜单，再按产品 / 模块 / 键。"""
        ledger = _ledger(
            scope=HelpCoverageScope(
                product_keys=ConcurrentStableFrozenList(),
                module_keys=ConcurrentStableFrozenList(),
                kinds=ConcurrentStableFrozenList(),
                include_covered=True,
            )
        )

        keys = [(unit.kind, unit.product_key, unit.module_key, unit.key) for unit in ledger.units]

        assert keys == sorted(keys)

    def test_default_scope_excludes_covered(self) -> None:
        """默认范围为「全部产品 / 全部模块 / 全部类别、不含已覆盖」。"""
        ledger = _ledger()

        assert not ledger.scope.product_keys
        assert not ledger.scope.module_keys
        assert not ledger.scope.kinds
        assert ledger.scope.include_covered is False
        assert all(unit.status != "covered" for unit in ledger.units)


class TestGroupsAndReference(UnitCase):
    """分组与参考统计（表单 / 字段不计入分母）。"""

    def test_groups_by_product_and_module(self) -> None:
        """按产品 / 模块聚合，动作与菜单分别计数。"""
        ledger = _ledger()

        groups = {(group.product_key, group.module_key): group for group in ledger.groups}

        assert set(groups) == {("platform", "user"), ("biz", "order")}
        user = groups[("platform", "user")]
        assert user.actions.total == 2
        assert user.actions.covered == 1
        assert user.menus.total == 2
        assert user.menus.covered == 1

    def test_group_reference_counts(self) -> None:
        """分组参考计数含表单 / 字段的声明数与总数。"""
        ledger = _ledger()

        user = next(group for group in ledger.groups if group.module_key == "user")

        assert (user.reference.form_total, user.reference.form_declared) == (1, 1)
        assert (user.reference.field_total, user.reference.field_declared) == (1, 0)

    def test_group_without_reference_rows_defaults_zero(self) -> None:
        """无参考行的分组补零（不留 None）。"""
        snapshot = HelpCoverageSnapshot(
            actions=ConcurrentStableFrozenList(
                (
                    HelpCoverageAction(
                        model_id=1,
                        business_code="user",
                        action_code="create",
                        button_name="x",
                        menu_paths=ConcurrentStableFrozenList(),
                        help_key=None,
                        fallback_help_key=None,
                    ),
                )
            ),
            menus=ConcurrentStableFrozenList(),
            modules=ConcurrentStableFrozenList(),
            reference_rows=ConcurrentStableFrozenList(),
            action_fallbacks=ConcurrentStableFrozenList(),
            anchors=ConcurrentStableFrozenList(),
            business_codes_with_permission=ConcurrentStableFrozenList(),
        )

        group = build_help_coverage_ledger(snapshot, as_of=_AS_OF).groups[0]

        assert (group.reference.form_total, group.reference.field_total) == (0, 0)

    def test_global_reference_counts(self) -> None:
        """全局参考统计：表单 2 声明 1、字段 1 声明 0、动作码兜底 1/1。"""
        ledger = _ledger()

        assert (ledger.reference.form.total, ledger.reference.form.covered) == (2, 1)
        assert (ledger.reference.field.total, ledger.reference.field.covered) == (1, 0)
        assert ledger.reference.action_fallback_total == 1
        assert ledger.reference.action_fallback_declared == 1

    def test_reference_scope_filtered(self) -> None:
        """参考统计同样按范围过滤。"""
        ledger = _ledger(
            scope=HelpCoverageScope(
                product_keys=ConcurrentStableFrozenList(("biz",)),
                module_keys=ConcurrentStableFrozenList(),
                kinds=ConcurrentStableFrozenList(),
                include_covered=False,
            )
        )

        assert (ledger.reference.form.total, ledger.reference.form.covered) == (1, 0)
        assert ledger.reference.field.total == 0

    def test_reference_scope_module_filtered(self) -> None:
        """模块过滤也作用于分组的参考计数。"""
        ledger = _ledger(
            scope=HelpCoverageScope(
                product_keys=ConcurrentStableFrozenList(),
                module_keys=ConcurrentStableFrozenList(("order",)),
                kinds=ConcurrentStableFrozenList(),
                include_covered=False,
            )
        )

        assert ledger.reference.form.total == 1
        assert {group.module_key for group in ledger.groups} == {"order"}


class TestReconciliation(UnitCase):
    """对账：覆盖数 + 孤儿数 = 锚点总数，且锚点不重复。"""

    def test_consistent_when_equation_holds(self) -> None:
        """菜单 / 按钮锚点全部落在基准内时对账一致。"""
        ledger = _ledger()

        reconciliation = ledger.reconciliation
        assert reconciliation.consistent is True
        assert reconciliation.covered_menus == 1
        assert reconciliation.covered_actions == 1
        assert not reconciliation.duplicate_help_keys
        assert (reconciliation.anchors.menu, reconciliation.anchors.button) == (1, 1)
        assert (reconciliation.anchors.form, reconciliation.anchors.field) == (1, 1)
        assert reconciliation.anchors.action == 1

    def test_orphans_counted(self) -> None:
        """基准外的菜单 / 按钮锚点记孤儿并说明原因（仍一致）。"""
        snapshot = _snapshot()
        snapshot = HelpCoverageSnapshot(
            actions=snapshot.actions,
            menus=snapshot.menus,
            modules=snapshot.modules,
            reference_rows=snapshot.reference_rows,
            action_fallbacks=snapshot.action_fallbacks,
            anchors=ConcurrentStableFrozenList(
                (
                    HelpCoverageAnchor(
                        kind=HelpAnchorKind.MENU, table="sys_menu", model_id=301, help_key="platform:user:::"
                    ),
                    HelpCoverageAnchor(
                        kind=HelpAnchorKind.BUTTON, table="sys_button", model_id=101, help_key="platform:user::create"
                    ),
                    HelpCoverageAnchor(
                        kind=HelpAnchorKind.MENU, table="sys_menu", model_id=999, help_key="platform:gone:::"
                    ),
                    HelpCoverageAnchor(
                        kind=HelpAnchorKind.BUTTON, table="sys_button", model_id=998, help_key="platform::gone:"
                    ),
                )
            ),
            business_codes_with_permission=snapshot.business_codes_with_permission,
        )

        reconciliation = build_help_coverage_ledger(snapshot, as_of=_AS_OF).reconciliation

        assert reconciliation.consistent is True
        assert {orphan.model_id for orphan in reconciliation.orphans} == {998, 999}
        assert {orphan.kind for orphan in reconciliation.orphans} == {COVERAGE_KIND_ACTION, COVERAGE_KIND_MENU}

    def test_duplicate_anchor_breaks_consistency(self) -> None:
        """跨表重复锚点即不一致（同一锚点两行说明登记出错）。"""
        snapshot = _snapshot()
        snapshot = HelpCoverageSnapshot(
            actions=snapshot.actions,
            menus=snapshot.menus,
            modules=ConcurrentStableFrozenList(),
            reference_rows=ConcurrentStableFrozenList(),
            action_fallbacks=ConcurrentStableFrozenList(),
            anchors=ConcurrentStableFrozenList(
                (
                    HelpCoverageAnchor(kind=HelpAnchorKind.MENU, table="sys_menu", model_id=301, help_key="same"),
                    HelpCoverageAnchor(kind=HelpAnchorKind.BUTTON, table="sys_button", model_id=101, help_key="same"),
                )
            ),
            business_codes_with_permission=snapshot.business_codes_with_permission,
        )

        reconciliation = build_help_coverage_ledger(snapshot, as_of=_AS_OF).reconciliation

        assert list(reconciliation.duplicate_help_keys) == ["same"]
        assert reconciliation.consistent is False


class TestBlocked(UnitCase):
    """强档阻断判定。"""

    def test_blocked_when_gap(self) -> None:
        """豁免后仍有缺口即阻断。"""
        assert ledger_is_blocked(_ledger()) is True

    def test_not_blocked_when_all_covered_or_exempt(self) -> None:
        """全部已声明或已豁免即放行。"""
        snapshot = _snapshot()
        covered = HelpCoverageSnapshot(
            actions=ConcurrentStableFrozenList(
                (
                    HelpCoverageAction(
                        model_id=101,
                        business_code="user",
                        action_code="create",
                        button_name="新建",
                        menu_paths=ConcurrentStableFrozenList(),
                        help_key="platform:user::create",
                        fallback_help_key=None,
                    ),
                )
            ),
            menus=ConcurrentStableFrozenList(
                (
                    HelpCoverageMenu(
                        model_id=301,
                        path="/user",
                        business_codes=ConcurrentStableFrozenList(("user",)),
                        help_key="platform:user:::",
                    ),
                )
            ),
            modules=snapshot.modules,
            reference_rows=ConcurrentStableFrozenList(),
            action_fallbacks=ConcurrentStableFrozenList(),
            anchors=ConcurrentStableFrozenList(
                (
                    HelpCoverageAnchor(kind=HelpAnchorKind.MENU, table="sys_menu", model_id=301, help_key="m"),
                    HelpCoverageAnchor(kind=HelpAnchorKind.BUTTON, table="sys_button", model_id=101, help_key="b"),
                )
            ),
            business_codes_with_permission=snapshot.business_codes_with_permission,
        )

        ledger = build_help_coverage_ledger(covered, as_of=_AS_OF)

        assert ledger.actions.gap == 0
        assert ledger.menus.gap == 0
        assert ledger_is_blocked(ledger) is False

    def test_blocked_when_reconciliation_inconsistent(self) -> None:
        """缺口为零但对账不一致仍阻断（数字对不上不能放行）。"""
        snapshot = HelpCoverageSnapshot(
            actions=ConcurrentStableFrozenList(),
            menus=ConcurrentStableFrozenList(),
            modules=ConcurrentStableFrozenList(),
            reference_rows=ConcurrentStableFrozenList(),
            action_fallbacks=ConcurrentStableFrozenList(),
            anchors=ConcurrentStableFrozenList(
                (
                    HelpCoverageAnchor(kind=HelpAnchorKind.MENU, table="sys_menu", model_id=1, help_key="same"),
                    HelpCoverageAnchor(kind=HelpAnchorKind.BUTTON, table="sys_button", model_id=2, help_key="same"),
                )
            ),
            business_codes_with_permission=ConcurrentStableFrozenList(),
        )

        ledger = build_help_coverage_ledger(snapshot, as_of=_AS_OF)

        assert ledger_is_blocked(ledger) is True


class TestBaselineDiff(UnitCase):
    """基线对比：结构校验与缺口增减。"""

    def _baseline(self, **overrides: object) -> dict[str, object]:  # bare-collections:allow - JSON 载荷须内置 dict
        """构造合法基线台账。

        Args:
            **overrides: 顶层字段覆写。

        Returns:
            dict[str, object]: 基线。
        """
        payload: dict[str, object] = {  # bare-collections:allow - 同上（JSON 载荷）
            "schema_version": HELP_COVERAGE_SCHEMA_VERSION,
            "kind": "help-coverage",
            "as_of": "2026-11-01",
            "summary": {
                "action": {"total": 2, "covered": 0, "exempt": 0, "gap": 2, "coverage": 0.0, "effective_coverage": 0.0},
                "menu": {"total": 2, "covered": 0, "exempt": 0, "gap": 2, "coverage": 0.0, "effective_coverage": 0.0},
            },
            "units": [
                {"kind": COVERAGE_KIND_ACTION, "key": "user:delete", "status": "gap"},
                {"kind": COVERAGE_KIND_ACTION, "key": "user:absent", "status": "gap"},
                {"kind": COVERAGE_KIND_ACTION, "key": "user:create", "status": "covered"},
            ],
        }
        payload.update(overrides)
        return payload

    def test_new_cleared_and_still_gaps(self) -> None:
        """新增 / 已消除 / 仍存在的缺口分别列出。"""
        ledger = _ledger(
            scope=HelpCoverageScope(
                product_keys=ConcurrentStableFrozenList(),
                module_keys=ConcurrentStableFrozenList(),
                kinds=ConcurrentStableFrozenList(),
                include_covered=True,
            )
        )

        diff = build_baseline_diff(ledger, self._baseline())

        assert diff.baseline_as_of == "2026-11-01"
        assert list(diff.new_gaps) == ["action:order:create", "menu:/user/list"]
        assert "action:user:absent" in diff.cleared_gaps
        assert list(diff.still_gaps) == ["action:user:delete"]
        assert diff.action_coverage_delta == round(0.3333 - 0.0, 4)

    def test_non_object_baseline_raises(self) -> None:
        """基线顶层须为对象。"""
        with pytest.raises(HelpCoverageBaselineError, match="顶层须为对象"):
            build_baseline_diff(_ledger(), ["x"])

    def test_wrong_kind_or_version_raises(self) -> None:
        """不是本任务输出的台账即报错。"""
        with pytest.raises(HelpCoverageBaselineError, match="不是本任务输出"):
            build_baseline_diff(_ledger(), self._baseline(schema_version=2))
        with pytest.raises(HelpCoverageBaselineError, match="不是本任务输出"):
            build_baseline_diff(_ledger(), self._baseline(kind="other"))

    def test_missing_summary_or_units_raises(self) -> None:
        """缺 summary / units 报错。"""
        with pytest.raises(HelpCoverageBaselineError, match="缺少 summary 或 units"):
            build_baseline_diff(_ledger(), self._baseline(summary=None))
        with pytest.raises(HelpCoverageBaselineError, match="缺少 summary 或 units"):
            build_baseline_diff(_ledger(), self._baseline(units=None))

    def test_summary_structure_illegal_raises(self) -> None:
        """summary 缺类别 / coverage 非法报错。"""
        with pytest.raises(HelpCoverageBaselineError, match="缺少 action / menu"):
            build_baseline_diff(_ledger(), self._baseline(summary={"action": {"coverage": 0.0}}))
        with pytest.raises(HelpCoverageBaselineError, match="coverage 非法"):
            build_baseline_diff(
                _ledger(),
                self._baseline(
                    summary={"action": {"coverage": "x"}, "menu": {"coverage": 0.0}},
                ),
            )

    def test_units_entry_illegal_raises(self) -> None:
        """units 条目非对象 / 缺 kind / key 报错。"""
        with pytest.raises(HelpCoverageBaselineError, match="须为对象"):
            build_baseline_diff(_ledger(), self._baseline(units=["x"]))
        with pytest.raises(HelpCoverageBaselineError, match="kind / key 非法"):
            build_baseline_diff(_ledger(), self._baseline(units=[{"status": "gap"}]))

    def test_non_gap_rows_ignored(self) -> None:
        """非缺口行不进缺口集合（状态缺失按空串处理）。"""
        baseline = self._baseline(units=[{"kind": COVERAGE_KIND_ACTION, "key": "user:delete"}])

        diff = build_baseline_diff(_ledger(), baseline)

        assert "action:user:delete" in diff.new_gaps


class TestPayloadAndRender(UnitCase):
    """台账载荷与三种渲染器。"""

    def test_payload_structure(self) -> None:
        """载荷含 schema / kind / 摘要 / 明细 / 豁免 / 对账 / 结论。"""
        payload = ledger_payload(_ledger())

        assert payload["schema_version"] == HELP_COVERAGE_SCHEMA_VERSION
        assert payload["kind"] == "help-coverage"
        assert payload["as_of"] == _AS_OF.isoformat()
        assert payload["summary"]["action"]["total"] == 3
        assert payload["verdict"]["blocked"] is True
        assert payload["baseline_diff"] is None
        assert payload["units"][0]["kind"] == COVERAGE_KIND_ACTION
        assert payload["units"][0]["exempt"] is None

    def test_payload_with_exemption_and_baseline(self) -> None:
        """明细带豁免、载荷带基线对比。"""
        exemptions = _exemptions(
            HelpCoverageExemption(
                kind=COVERAGE_KIND_ACTION,
                key="user:delete",
                owner="08_04",
                reason="帮助文案随下个迭代补齐",
                expires_at=date(2026, 12, 31),
            )
        )
        ledger = build_help_coverage_ledger(
            _snapshot(),
            as_of=_AS_OF,
            exemptions=exemptions,
            baseline_diff=build_baseline_diff(
                build_help_coverage_ledger(
                    _snapshot(),
                    as_of=_AS_OF,
                    exemptions=exemptions,
                    scope=HelpCoverageScope(
                        product_keys=ConcurrentStableFrozenList(),
                        module_keys=ConcurrentStableFrozenList(),
                        kinds=ConcurrentStableFrozenList(),
                        include_covered=True,
                    ),
                ),
                {
                    "schema_version": 1,
                    "kind": "help-coverage",
                    "as_of": "2026-11-01",
                    "summary": {"action": {"coverage": 0.0}, "menu": {"coverage": 0.0}},
                    "units": [],
                },
            ),
        )

        payload = ledger_payload(ledger)
        exempt_units = [unit for unit in payload["units"] if unit["exempt"] is not None]

        assert len(exempt_units) == 1
        assert exempt_units[0]["exempt"]["owner"] == "08_04"
        assert payload["baseline_diff"]["baseline_as_of"] == "2026-11-01"

    def test_render_json_is_stable_and_parsable(self) -> None:
        """JSON 渲染可解析、键排序、结尾换行（两次一致）。"""
        first = render_json(_ledger())
        second = render_json(_ledger())

        assert first == second
        assert first.endswith("\n")
        assert json.loads(first)["kind"] == "help-coverage"

    def test_render_text_with_gaps(self) -> None:
        """文本渲染含缺口明细、归属与对账结论。"""
        text = render_text(_ledger())

        assert "帮助覆盖率台账（as_of 2026-11-29）" in text
        assert "[action] user:delete @ /user/list（platform/user）" in text
        assert "缺口明细：" in text
        assert "对账：" in text
        assert "一致" in text
        assert "基线对比" not in text

    def test_render_text_without_gaps(self) -> None:
        """无缺口时输出「无」而不是空段。"""
        snapshot = HelpCoverageSnapshot(
            actions=ConcurrentStableFrozenList(),
            menus=ConcurrentStableFrozenList(),
            modules=ConcurrentStableFrozenList(),
            reference_rows=ConcurrentStableFrozenList(),
            action_fallbacks=ConcurrentStableFrozenList(),
            anchors=ConcurrentStableFrozenList(),
            business_codes_with_permission=ConcurrentStableFrozenList(),
        )

        text = render_text(build_help_coverage_ledger(snapshot, as_of=_AS_OF))

        assert "- 无（全部已声明或已登记豁免）" in text

    def test_render_text_with_expired_stale_and_duplicates(self) -> None:
        """过期 / 陈旧豁免与重复锚点在文本里都露出来。"""
        exemptions = _exemptions(
            HelpCoverageExemption(
                kind=COVERAGE_KIND_ACTION,
                key="user:delete",
                owner="08_04",
                reason="帮助文案随下个迭代补齐",
                expires_at=date(2026, 1, 1),
            ),
            HelpCoverageExemption(
                kind=COVERAGE_KIND_ACTION,
                key="user:absent",
                owner="08_04",
                reason="历史缺口已随重构消除",
                expires_at=date(2026, 12, 31),
            ),
        )
        snapshot = _snapshot()
        snapshot = HelpCoverageSnapshot(
            actions=snapshot.actions,
            menus=snapshot.menus,
            modules=snapshot.modules,
            reference_rows=snapshot.reference_rows,
            action_fallbacks=snapshot.action_fallbacks,
            anchors=ConcurrentStableFrozenList(
                (
                    HelpCoverageAnchor(kind=HelpAnchorKind.MENU, table="sys_menu", model_id=301, help_key="same"),
                    HelpCoverageAnchor(kind=HelpAnchorKind.BUTTON, table="sys_button", model_id=101, help_key="same"),
                    HelpCoverageAnchor(kind=HelpAnchorKind.MENU, table="sys_menu", model_id=999, help_key="gone"),
                )
            ),
            business_codes_with_permission=snapshot.business_codes_with_permission,
        )

        text = render_text(build_help_coverage_ledger(snapshot, as_of=_AS_OF, exemptions=exemptions))

        assert "- 过期：action:user:delete（2026-01-01，08_04）" in text
        assert "- 陈旧：action:user:absent（08_04）" in text
        assert "- 孤儿：" in text
        assert "- 重复锚点：same" in text
        assert "不一致" in text

    def test_render_text_with_baseline(self) -> None:
        """文本渲染带基线对比时输出增减行。"""
        ledger = build_help_coverage_ledger(
            _snapshot(),
            as_of=_AS_OF,
            baseline_diff=build_baseline_diff(
                build_help_coverage_ledger(
                    _snapshot(),
                    as_of=_AS_OF,
                    scope=HelpCoverageScope(
                        product_keys=ConcurrentStableFrozenList(),
                        module_keys=ConcurrentStableFrozenList(),
                        kinds=ConcurrentStableFrozenList(),
                        include_covered=True,
                    ),
                ),
                {
                    "schema_version": HELP_COVERAGE_SCHEMA_VERSION,
                    "kind": "help-coverage",
                    "as_of": "2026-11-01",
                    "summary": {"action": {"coverage": 0.0}, "menu": {"coverage": 0.0}},
                    "units": [{"kind": COVERAGE_KIND_ACTION, "key": "user:absent", "status": "gap"}],
                },
            ),
        )

        text = render_text(ledger)

        assert "基线对比（2026-11-01）" in text
        assert "+ action:order:create" in text
        assert "- action:user:absent" in text

    def test_render_text_exempt_unit_marked(self) -> None:
        """已豁免单元在明细里标注「已豁免」。"""
        exemptions = _exemptions(
            HelpCoverageExemption(
                kind=COVERAGE_KIND_ACTION,
                key="user:delete",
                owner="08_04",
                reason="帮助文案随下个迭代补齐",
                expires_at=date(2026, 12, 31),
            )
        )

        text = render_text(_ledger(exemptions=exemptions))

        assert "（已豁免）" in text

    def test_render_markdown_with_gaps(self) -> None:
        """Markdown 渲染含摘要表、分组表与缺口表。"""
        text = render_markdown(_ledger())

        assert "### 帮助覆盖率台账（2026-11-29）" in text
        assert "| 动作（按钮） |" in text
        assert "| platform/user |" in text
        assert "| action | `user:delete` | /user/list | platform/user | 缺口 |" in text
        assert "结论 一致。" in text

    def test_render_markdown_without_gaps(self) -> None:
        """无缺口时缺口表输出占位行。"""
        snapshot = HelpCoverageSnapshot(
            actions=ConcurrentStableFrozenList(),
            menus=ConcurrentStableFrozenList(),
            modules=ConcurrentStableFrozenList(),
            reference_rows=ConcurrentStableFrozenList(),
            action_fallbacks=ConcurrentStableFrozenList(),
            anchors=ConcurrentStableFrozenList(),
            business_codes_with_permission=ConcurrentStableFrozenList(),
        )

        text = render_markdown(build_help_coverage_ledger(snapshot, as_of=_AS_OF))

        assert "| — | 无 | — | — | — |" in text

    def test_render_markdown_with_baseline(self) -> None:
        """Markdown 渲染带基线对比结论。"""
        ledger = build_help_coverage_ledger(
            _snapshot(),
            as_of=_AS_OF,
            baseline_diff=build_baseline_diff(
                build_help_coverage_ledger(
                    _snapshot(),
                    as_of=_AS_OF,
                    scope=HelpCoverageScope(
                        product_keys=ConcurrentStableFrozenList(),
                        module_keys=ConcurrentStableFrozenList(),
                        kinds=ConcurrentStableFrozenList(),
                        include_covered=True,
                    ),
                ),
                {
                    "schema_version": HELP_COVERAGE_SCHEMA_VERSION,
                    "kind": "help-coverage",
                    "as_of": "",
                    "summary": {"action": {"coverage": 0.0}, "menu": {"coverage": 0.0}},
                    "units": [],
                },
            ),
        )

        text = render_markdown(ledger)

        assert "基线对比（未知日期）" in text
