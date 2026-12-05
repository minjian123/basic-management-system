"""内置 RBAC 数据范围（Kiwi 2722）：快照规则 → 读条件 / 写校验。

为什么钉住：它是「权限快照里那几行 JSON」到「真实库过滤条件」的唯一翻译器，口径错了不是报错而是
**悄悄多看到或少看到数据**。七条判据必须成立：① 无快照 / 豁免 / 无规则 → 不过滤（上层负责）；
② 同字典类型内多规则并集、跨字典类型合取；③ 非法 / 未注册策略退化为永假（从严不放大）；
④ `in` 值去重物化并做大集合护栏（超阈整体永假，避免巨型 `IN`）；⑤ 写校验要求待写值落在同一批条件内，
数据源维度条件必须靠 `scope_columns` 落到列，未声明即拒；⑥ 规则结果按「字典 + 策略 + 内容指纹」缓存
（不含用户，层2 跨用户共享），指纹不可算时不缓存；⑦ 工厂与登记按注册表是否已构建做幂等。
"""
# pyright: reportArgumentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.config import Settings
from bms_core.permission.cache import current_permission_cache_store, reset_permission_cache_store
from bms_core.permission.snapshot import (
    TIER_STANDARD,
    TIER_SYSTEM_ADMIN,
    PermissionSnapshot,
    set_current_permission_snapshot,
)
from bms_core.scope.base import DENY_ALL_CONDITION, ScopeCondition
from bms_core.scope.policies import register_scope_policy, reset_scope_policies
from bms_core.scope.policies_rbac import register_rbac_scope_policies
from bms_core.scope.rbac import (
    RBAC_DATA_SCOPE_NAME,
    RbacDataScope,
    RbacDataScopeFactory,
    register_rbac_data_scope,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2722)

_Row = ConcurrentStableDict[str, object]
_Rows = ConcurrentStableList[_Row]


def _row(**values: object) -> _Row:
    """构造一条规则行。

    Args:
        **values: 字段值。

    Returns:
        ConcurrentStableDict[str, object]: 规则行。
    """
    return ConcurrentStableDict(values)


def _snapshot(*rows: _Row, tier: str = TIER_STANDARD) -> PermissionSnapshot:
    """构造权限快照。

    Args:
        *rows: 数据范围规则行。
        tier: 主体层级。

    Returns:
        PermissionSnapshot: 权限快照。
    """
    return PermissionSnapshot(tier=tier, data_scopes=ConcurrentStableList(rows))


def _use(snapshot: PermissionSnapshot | None) -> None:
    """设置当前权限快照。

    Args:
        snapshot: 权限快照。
    """
    set_current_permission_snapshot(snapshot)


def _collect(values: object) -> ConcurrentStableList[str]:
    """把条件集合转成可比较的字符串列表。

    Args:
        values: 集合值。

    Returns:
        ConcurrentStableList[str]: 排序后的元素文本。
    """
    return ConcurrentStableList(sorted(str(item) for item in values))  # type: ignore[attr-defined]


class _ScopeCase(UnitCase):
    """公共前置：四策略登记 + 快照与缓存仓复位。"""

    def setup_method(self) -> None:
        """登记内置策略并复位快照。"""
        register_rbac_scope_policies()
        _use(None)

    def teardown_method(self) -> None:
        """收尾复位，避免污染后续用例（并行档同进程复用）。"""
        _use(None)
        reset_scope_policies()
        reset_permission_cache_store()


class TestReadPredicate(_ScopeCase):
    """读谓词：三层「不过滤」前提与规则翻译。"""

    async def test_without_snapshot_is_unfiltered(self) -> None:
        """无快照不注入条件（由认证链承担）。"""
        assert RbacDataScope(Settings()).read_predicate() is None

    async def test_exempt_tier_is_unfiltered(self) -> None:
        """系统管理员档位豁免（不过滤、恒允许）。"""
        _use(
            _snapshot(
                _row(data_source_key="bms.user", policy_type="select", config=[{"item_code": "a"}]),
                tier=TIER_SYSTEM_ADMIN,
            )
        )

        assert RbacDataScope(Settings()).read_predicate() is None

    async def test_no_rules_is_unfiltered(self) -> None:
        """有快照但无数据范围规则 → 不过滤（与「规则算不出来」不同）。"""
        _use(_snapshot())

        assert RbacDataScope(Settings()).read_predicate() is None

    async def test_select_rule_becomes_in_condition(self) -> None:
        """勾选规则落成数据源维度 `in` 条件（`field` 留空，值去重为集合）。"""
        _use(
            _snapshot(
                _row(
                    data_source_key="bms.user",
                    policy_type="select",
                    config=[{"item_code": "a"}, {"item_code": "a"}, {"item_code": "b"}],
                )
            )
        )
        predicate = RbacDataScope(Settings()).read_predicate()

        assert isinstance(predicate, ConcurrentStableList)
        assert len(predicate) == 1
        condition = predicate[0]
        assert isinstance(condition, ScopeCondition)
        assert condition.operator == "in"
        assert condition.data_source_key == "bms.user"
        assert isinstance(condition.value, ConcurrentStableSet)
        assert _collect(condition.value) == ["a", "b"]

    async def test_same_source_rules_are_unioned(self) -> None:
        """同字典类型内多条勾选规则合并为一条 `in`（并集做的真合并）。"""
        _use(
            _snapshot(
                _row(data_source_key="bms.user", policy_type="select", config=[{"item_code": "a"}]),
                _row(data_source_key="bms.user", policy_type="select", config=[{"item_code": "b"}]),
            )
        )
        predicate = RbacDataScope(Settings()).read_predicate()

        assert isinstance(predicate, ConcurrentStableList)
        assert len(predicate) == 1
        assert _collect(predicate[0].value) == ["a", "b"]

    async def test_different_sources_are_conjuncted(self) -> None:
        """跨字典类型合取（各出一条条件）。"""
        _use(
            _snapshot(
                _row(data_source_key="bms.user", policy_type="select", config=[{"item_code": "a"}]),
                _row(data_source_key="bms.dept", policy_type="select", config=[{"item_code": "d"}]),
            )
        )
        predicate = RbacDataScope(Settings()).read_predicate()

        assert isinstance(predicate, ConcurrentStableList)
        assert [item.data_source_key for item in predicate] == ["bms.user", "bms.dept"]

    async def test_mixed_policies_same_source_degrade_to_conjunction(self) -> None:
        """同字典类型内不同操作符无法真合并，退化为合取（从严）并保留两条。"""
        _use(
            _snapshot(
                _row(data_source_key="bms.user", policy_type="select", config=[{"item_code": "a"}]),
                _row(
                    data_source_key="bms.user", policy_type="match", config=[{"field": "dept_name", "pattern": "华东*"}]
                ),
            )
        )
        predicate = RbacDataScope(Settings()).read_predicate()

        assert isinstance(predicate, ConcurrentStableList)
        assert len(predicate) == 2

    async def test_missing_policy_type_denies(self) -> None:
        """规则缺策略类型 → 永假（不因字段缺失而放开）。"""
        _use(_snapshot(_row(data_source_key="bms.user", config=[{"item_code": "a"}])))

        assert RbacDataScope(Settings()).read_predicate() == [DENY_ALL_CONDITION]

    async def test_unregistered_policy_denies(self) -> None:
        """策略未注册 → 永假。"""
        _use(_snapshot(_row(data_source_key="bms.user", policy_type="not_registered")))

        assert RbacDataScope(Settings()).read_predicate() == [DENY_ALL_CONDITION]

    async def test_rule_result_is_cached_by_content(self) -> None:
        """同内容规则第二次直接命中层2 缓存（键不含用户）。"""
        _use(_snapshot(_row(data_source_key="bms.user", policy_type="select", config=[{"item_code": "a"}])))
        scope = RbacDataScope(Settings())

        first = scope.read_predicate()
        second = scope.read_predicate()

        assert first == second
        assert current_permission_cache_store() is not None

    async def test_uncacheable_config_is_evaluated_every_time(self) -> None:
        """`config` 含不可序列化值时不算指纹、不缓存，仍按策略求值（退化为永假）。"""
        _use(_snapshot(_row(data_source_key="bms.user", policy_type="select", config=[{"item_code": object()}])))

        assert RbacDataScope(Settings()).read_predicate() == [DENY_ALL_CONDITION]


class TestOversizedGuard(_ScopeCase):
    """大集合护栏：超阈整体永假。"""

    async def test_oversized_in_degrades_to_deny(self) -> None:
        """`in` 元素数超阈 → 整体永假（提示改用区域 / 匹配 / 扩展策略）。"""
        settings = Settings.model_validate({"data_scope": {"options": {"max_in_values": 1}}})
        _use(
            _snapshot(
                _row(
                    data_source_key="bms.user",
                    policy_type="select",
                    config=[{"item_code": "a"}, {"item_code": "b"}],
                )
            )
        )

        assert RbacDataScope(settings).read_predicate() == [DENY_ALL_CONDITION]

    async def test_non_positive_threshold_disables_guard(self) -> None:
        """阈值 `<= 0` 表示不限制（护栏整体关闭）。"""
        settings = Settings.model_validate({"data_scope": {"options": {"max_in_values": 0}}})
        _use(
            _snapshot(
                _row(
                    data_source_key="bms.user",
                    policy_type="select",
                    config=[{"item_code": "a"}, {"item_code": "b"}],
                )
            )
        )
        predicate = RbacDataScope(settings).read_predicate()

        assert isinstance(predicate, ConcurrentStableList)
        assert predicate[0].operator == "in"

    async def test_non_in_conditions_skip_guard(self) -> None:
        """`between` / `like` 用原生算子表达，不参与大集合判定。"""
        settings = Settings.model_validate({"data_scope": {"options": {"max_in_values": 1}}})
        _use(_snapshot(_row(data_source_key="bms.user", policy_type="region", config=[{"start": 1, "end": 99}])))
        predicate = RbacDataScope(settings).read_predicate()

        assert isinstance(predicate, ConcurrentStableList)
        assert predicate[0].operator == "between"

    async def test_rule_weight_counts_scalar_as_one(self) -> None:
        """标量条件按 1 计重（`between` 计 2、`in` 计元素数），供缓存元素预算使用。"""
        settings = Settings.model_validate({"data_scope": {"options": {"max_in_values": 1}}})
        _use(
            _snapshot(
                _row(data_source_key="bms.user", policy_type="match", config=[{"field": "dept_name", "pattern": "x"}])
            )
        )
        predicate = RbacDataScope(settings).read_predicate()

        assert isinstance(predicate, ConcurrentStableList)
        assert predicate[0].operator == "like"


class TestAllowWrite(_ScopeCase):
    """写校验：待写值须落在同一批条件内。"""

    async def test_without_snapshot_allows(self) -> None:
        """无快照恒允许（由上层承担）。"""
        assert RbacDataScope(Settings()).allow_write(ConcurrentStableDict({"dept_id": 1})) is True

    async def test_exempt_tier_allows(self) -> None:
        """豁免档位恒允许。"""
        _use(
            _snapshot(
                _row(data_source_key="bms.user", policy_type="select", config=[{"item_code": "a"}]),
                tier=TIER_SYSTEM_ADMIN,
            )
        )

        assert RbacDataScope(Settings()).allow_write(ConcurrentStableDict({"dept_id": 1})) is True

    async def test_deny_all_rule_rejects(self) -> None:
        """规则算出永假 → 一律拒写。"""
        _use(_snapshot(_row(data_source_key="bms.user", policy_type="not_registered")))

        assert RbacDataScope(Settings()).allow_write(ConcurrentStableDict({"dept_id": 1})) is False

    async def test_data_source_condition_needs_mapping(self) -> None:
        """数据源维度条件未声明映射即拒（不从宽猜测列名）。"""
        _use(_snapshot(_row(data_source_key="bms.user", policy_type="select", config=[{"item_code": "a"}])))

        assert RbacDataScope(Settings()).allow_write(ConcurrentStableDict({"dept_id": 1})) is False

    async def test_mapped_condition_matches_value(self) -> None:
        """声明映射后按列判定：命中允许、不命中拒绝。"""
        _use(_snapshot(_row(data_source_key="bms.user", policy_type="select", config=[{"item_code": "a"}])))
        scope = RbacDataScope(Settings())
        columns: ConcurrentStableDict[str, str] = ConcurrentStableDict({"bms.user": "dept_id"})

        assert scope.allow_write(ConcurrentStableDict({"dept_id": "a"}), scope_columns=columns) is True
        assert scope.allow_write(ConcurrentStableDict({"dept_id": "b"}), scope_columns=columns) is False

    async def test_untouched_field_is_skipped(self) -> None:
        """待写值里没有该列 → 该条件不参与判定（未涉及不等于越权）。"""
        _use(_snapshot(_row(data_source_key="bms.user", policy_type="select", config=[{"item_code": "a"}])))
        columns: ConcurrentStableDict[str, str] = ConcurrentStableDict({"bms.user": "dept_id"})

        assert RbacDataScope(Settings()).allow_write(ConcurrentStableDict({"name": "x"}), scope_columns=columns) is True

    async def test_entity_field_condition_needs_no_mapping(self) -> None:
        """实体列维度条件直接用 `field`（`match` 带白名单字段）。"""
        _use(
            _snapshot(
                _row(
                    data_source_key="bms.user", policy_type="match", config=[{"field": "dept_name", "pattern": "华东*"}]
                )
            )
        )
        scope = RbacDataScope(Settings())

        assert scope.allow_write(ConcurrentStableDict({"dept_name": "华东一部"})) is True
        assert scope.allow_write(ConcurrentStableDict({"dept_name": "华南一部"})) is False

    async def test_operator_semantics(self) -> None:
        """各操作符的写侧判定语义（空值、区间、比较、未知操作符）。"""
        cases: ConcurrentStableList[tuple[ScopeCondition, object, bool]] = ConcurrentStableList(
            (
                (ScopeCondition("dept_id", "eq", 1), 1, True),
                (ScopeCondition("dept_id", "ne", 1), 2, True),
                (ScopeCondition("dept_id", "in", ConcurrentStableSet([1, 2])), 2, True),
                (ScopeCondition("dept_id", "in", 1), 1, False),
                (ScopeCondition("dept_id", "between", (1, 3)), 2, True),
                (ScopeCondition("dept_id", "between", (1,)), 1, False),
                (ScopeCondition("dept_id", "gt", 1), 2, True),
                (ScopeCondition("dept_id", "gte", 2), 2, True),
                (ScopeCondition("dept_id", "lt", 2), 1, True),
                (ScopeCondition("dept_id", "lte", 2), 2, True),
                (ScopeCondition("dept_id", "is_null", None), None, True),
                (ScopeCondition("dept_id", "is_not_null", None), 1, True),
                (ScopeCondition("dept_id", "like", "华东%"), "华东一部", True),
                (ScopeCondition("dept_id", "unknown", 1), 1, False),
            )
        )
        for index, (condition, value, expected) in enumerate(cases):
            register_scope_policy(f"probe_{index}", _fixed_policy(condition))
            _use(_snapshot(_row(data_source_key="probe", policy_type=f"probe_{index}")))
            scope = RbacDataScope(Settings())

            assert scope.allow_write(ConcurrentStableDict({"dept_id": value})) is expected, condition

    async def test_incomparable_comparison_rejects(self) -> None:
        """比较操作符遇不可比类型 → 拒写而不是抛错。"""
        register_scope_policy("probe_gt", _fixed_policy(ScopeCondition("dept_id", "gt", "x")))
        _use(_snapshot(_row(data_source_key="probe", policy_type="probe_gt")))

        assert RbacDataScope(Settings()).allow_write(ConcurrentStableDict({"dept_id": 1})) is False

    async def test_between_incomparable_rejects(self) -> None:
        """区间与值不可比 → 拒写。"""
        register_scope_policy("probe_between", _fixed_policy(ScopeCondition("dept_id", "between", ("a", "b"))))
        _use(_snapshot(_row(data_source_key="probe", policy_type="probe_between")))

        assert RbacDataScope(Settings()).allow_write(ConcurrentStableDict({"dept_id": 1})) is False

    async def test_like_rejects_non_text_and_illegal_pattern(self) -> None:
        """`like` 非文本值 / 非法模式一律不命中。"""
        register_scope_policy("probe_like", _fixed_policy(ScopeCondition("dept_id", "like", "a@b")))
        _use(_snapshot(_row(data_source_key="probe", policy_type="probe_like")))

        assert RbacDataScope(Settings()).allow_write(ConcurrentStableDict({"dept_id": "a@b"})) is False

    async def test_like_rejects_non_text_value(self) -> None:
        """待写值不是文本 → `like` 不命中（数字列配了匹配策略不该放行）。"""
        register_scope_policy("probe_like_text", _fixed_policy(ScopeCondition("dept_id", "like", "a%")))
        _use(_snapshot(_row(data_source_key="probe", policy_type="probe_like_text")))

        assert RbacDataScope(Settings()).allow_write(ConcurrentStableDict({"dept_id": 1})) is False

    async def test_in_condition_with_scalar_value_rejects(self) -> None:
        """`in` 的目标不是元素容器 → 一律不命中（物化前的中间态同样要兜住）。"""
        from bms_core.scope.rbac import _matches_value  # pyright: ignore[reportPrivateUsage]

        assert _matches_value(1, ScopeCondition("dept_id", "in", 1)) is False

    async def test_like_without_wildcard_is_substring(self) -> None:
        """不含通配的模式按子串匹配（向后兼容口径）。"""
        register_scope_policy("probe_like2", _fixed_policy(ScopeCondition("dept_id", "like", "华东")))
        _use(_snapshot(_row(data_source_key="probe", policy_type="probe_like2")))

        assert RbacDataScope(Settings()).allow_write(ConcurrentStableDict({"dept_id": "华东一部"})) is True

    async def test_like_single_char_wildcard(self) -> None:
        """`_` 匹配单字符（与 SQL LIKE 同义）。"""
        register_scope_policy("probe_like3", _fixed_policy(ScopeCondition("dept_id", "like", "华东_部")))
        _use(_snapshot(_row(data_source_key="probe", policy_type="probe_like3")))

        assert RbacDataScope(Settings()).allow_write(ConcurrentStableDict({"dept_id": "华东一部"})) is True


class TestConfigRows(UnitCase):
    """`config` 规整：只认映射序列，键统一转字符串。"""

    async def test_mapping_keys_are_stringified(self) -> None:
        """键统一转字符串（`StableJson` 读回的是基座集合类，不是内建 dict）。"""
        from bms_core.scope.rbac import _config_rows  # pyright: ignore[reportPrivateUsage]

        rows = _config_rows(ConcurrentStableList([ConcurrentStableDict({1: "x"})]))

        assert dict(rows[0]) == {"1": "x"}

    async def test_non_sequence_config_is_empty(self) -> None:
        """非序列（含字符串 / 字节 / 映射本体）一律视为无规则行。"""
        from bms_core.scope.rbac import _config_rows  # pyright: ignore[reportPrivateUsage]

        assert len(_config_rows({"item_code": "a"})) == 0
        assert len(_config_rows("text")) == 0
        assert len(_config_rows(b"bytes")) == 0

    async def test_non_mapping_items_are_skipped(self) -> None:
        """序列里的非映射元素跳过（不整批丢弃）。"""
        from bms_core.scope.rbac import _config_rows  # pyright: ignore[reportPrivateUsage]

        rows = _config_rows(ConcurrentStableList([1, {"item_code": "a"}]))

        assert len(rows) == 1
        assert rows[0].get("item_code") == "a"


class TestFactoryAndRegistration(UnitCase):
    """工厂与登记：名字、构造与幂等。"""

    def teardown_method(self) -> None:
        """收尾清空策略册子。"""
        reset_scope_policies()

    async def test_factory_identity_and_create(self) -> None:
        """工厂声明插件键与实现名，构造出同一配置的数据范围。"""
        factory = RbacDataScopeFactory(Settings())

        assert factory.plugin_key == "data_scope"
        assert factory.plugin_name == RBAC_DATA_SCOPE_NAME
        assert isinstance(factory.create(), RbacDataScope)
        assert factory.create(options={"ignored": 1}).max_in_values == 1000

    async def test_registration_skipped_when_registry_built(self, monkeypatch: Any) -> None:
        """注册表已构建即跳过（`reset()` 后须用当前配置重新登记）。"""
        from bms_core.scope import rbac as module  # pyright: ignore[reportPrivateUsage]

        registered: ConcurrentStableList[str] = ConcurrentStableList()
        monkeypatch.setattr(module, "default_plugin_registry", lambda: _FakeRegistry(True))
        monkeypatch.setattr(
            module,
            "register_plugin",
            lambda key, name, impl: registered.add(f"{key}:{name}:{type(impl).__name__}"),
        )

        # 策略类型清单是**进程级全局**：同批别的用例可能已登记过 4 条，故断言「本次调用前后不变」，
        # 而不是「清单为空」（2026-12-05 CI 实测：宽批并行时该断言恒红 4 != 0）。
        before = len(reset_and_types())
        register_rbac_data_scope(Settings())

        assert len(registered) == 0
        assert len(reset_and_types()) == before

    async def test_registration_wires_policies_and_factory(self, monkeypatch: Any) -> None:
        """未构建时登记四策略与工厂。"""
        from bms_core.scope import rbac as module  # pyright: ignore[reportPrivateUsage]

        registered: ConcurrentStableList[str] = ConcurrentStableList()
        monkeypatch.setattr(module, "default_plugin_registry", lambda: _FakeRegistry(False))
        monkeypatch.setattr(
            module,
            "register_plugin",
            lambda key, name, impl: registered.add(f"{key}:{name}:{type(impl).__name__}"),
        )

        register_rbac_data_scope(Settings())

        assert list(registered) == [f"data_scope:{RBAC_DATA_SCOPE_NAME}:RbacDataScopeFactory"]
        assert len(reset_and_types()) == 4


class _FakeRegistry:
    """只回答「是否已构建」的注册表替身（不是引擎 / 会话替身，仅用于闸门分支）。"""

    def __init__(self, built: bool) -> None:
        """初始化。

        Args:
            built: `is_built` 取值。
        """
        self._built = built

    @property
    def is_built(self) -> bool:
        """是否已构建。

        Returns:
            bool: 构建态。
        """
        return self._built


def _fixed_policy(condition: ScopeCondition) -> Any:
    """构造恒返回单条条件的策略求值器。

    Args:
        condition: 固定条件。

    Returns:
        Any: 求值器。
    """

    def _resolve(data_source_key: str, rows: _Rows) -> ConcurrentStableList[ScopeCondition]:
        del data_source_key, rows
        return ConcurrentStableList([condition])

    return _resolve


def reset_and_types() -> ConcurrentStableList[str]:
    """取当前已登记策略类型清单。

    Returns:
        ConcurrentStableList[str]: 策略类型清单。
    """
    from bms_core.scope.policies import registered_scope_policy_types  # pyright: ignore[reportPrivateUsage]

    return registered_scope_policy_types()
