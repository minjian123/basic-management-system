"""作用域资源归属值对象与注册视图（Kiwi 2744）：三级标识形态、类型记录约束与只读视图。

为什么钉住：`ResourceScopeKey` 是「这条资源属于谁」的唯一载体，构造期只做形态校验（非法即
`ParamError`），任何放宽都会让脏标识一路带到归属判定与审计；寄存器则要求「同键同值合并、同键异值即拒」——
静默覆盖会让两个产品各自的同名类型互相顶掉。命名规则校验最容易被忽视：能编译不等于安全，
必须同时拒绝「接受空串」「不限长度」「嵌套无界量词」三类形同虚设 / 回溯爆炸的规则。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.exceptions import CatalogError, ParamError
from bms_core.resource_scope.base import (
    DEFAULT_RESOURCE_KEY_MAX_LENGTH,
    MAX_NAME_PATTERN_LENGTH,
    MAX_PATTERN_QUANTIFIERS,
    MAX_RESOURCE_KEY_LENGTH,
    REMOVAL_POLICIES,
    RESOURCE_KEY_PATTERN_DEFAULT,
    SCOPE_RESOURCE_ADMIN_STATUSES,
    SCOPE_RESOURCE_DISABLED,
    SCOPE_RESOURCE_ENABLED,
    SCOPE_RESOURCE_RETIRED,
    SCOPE_RESOURCE_STATUSES,
    ResourceScopeKey,
    ScopeResourceTypeRecord,
    find_scope_resource_type,
    register_scope_resource_types,
    reset_scope_resource_types,
    scope_resource_type_issues,
    scope_resource_type_key,
    scope_resource_type_view,
    scope_resource_types_of,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2744)


def _record(**overrides: object) -> ScopeResourceTypeRecord:
    """构造一条资源类型注册记录。

    Args:
        **overrides: 覆盖字段。

    Returns:
        ScopeResourceTypeRecord: 注册记录。
    """
    values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"resource_type_key": "bms.user", "name": "用户", "max_length": 8, "name_pattern": "^[a-z]{1,8}$"}
    )
    values.update(overrides)
    return ScopeResourceTypeRecord(**dict(values))  # type: ignore[arg-type]


class TestConstants(UnitCase):
    """常量口径。"""

    async def test_status_and_policy_lists(self) -> None:
        """声明态三种、运营态两种（退役不走运营态）、到期处置两种。"""
        assert list(SCOPE_RESOURCE_STATUSES) == [
            SCOPE_RESOURCE_ENABLED,
            SCOPE_RESOURCE_DISABLED,
            SCOPE_RESOURCE_RETIRED,
        ]
        assert list(SCOPE_RESOURCE_ADMIN_STATUSES) == [SCOPE_RESOURCE_ENABLED, SCOPE_RESOURCE_DISABLED]
        assert list(REMOVAL_POLICIES) == ["archive", "purge"]

    async def test_length_limits(self) -> None:
        """key 缺省 64、上限 255；命名规则正则与量词都有上限。"""
        assert (DEFAULT_RESOURCE_KEY_MAX_LENGTH, MAX_RESOURCE_KEY_LENGTH) == (64, 255)
        assert (MAX_NAME_PATTERN_LENGTH, MAX_PATTERN_QUANTIFIERS) == (128, 16)
        assert RESOURCE_KEY_PATTERN_DEFAULT == r"^[a-z][a-z0-9_]{0,63}$"

    async def test_type_key_shape(self) -> None:
        """类型标识为 `{模块键}.{类型短名}`。"""
        assert scope_resource_type_key("bms", "user") == "bms.user"


class TestScopeKey(UnitCase):
    """三级作用域值对象。"""

    async def test_valid_key_and_helpers(self) -> None:
        """合法标识可构造；派生资源位不改原实例；文本形态空资源位留空段。"""
        key = ResourceScopeKey(tenant_id=1, module_key="bms")

        assert key.as_text() == "1/bms/"
        derived = key.with_resource("user")
        assert derived.resource_key == "user"
        assert key.resource_key is None
        assert derived.as_text() == "1/bms/user"

    async def test_illegal_tenant_id(self) -> None:
        """租户主键必须为正的雪花 id（0 / 负数即拒）。"""
        with pytest.raises(ParamError, match="租户主键非法"):
            ResourceScopeKey(tenant_id=0, module_key="bms")

    async def test_illegal_module_key(self) -> None:
        """模块键必须 snake_case（`Bms` / `bms-user` 均拒）。"""
        with pytest.raises(ParamError, match="模块键形态非法"):
            ResourceScopeKey(tenant_id=1, module_key="Bms")

    async def test_illegal_resource_key(self) -> None:
        """资源标识必须 snake_case（空串 / 大写 / 连字符均拒）。"""
        with pytest.raises(ParamError, match="资源标识形态非法"):
            ResourceScopeKey(tenant_id=1, module_key="bms", resource_key="user-1")


class TestRecord(UnitCase):
    """类型注册记录：派生字段、有效态与取值判定。"""

    async def test_derived_module_and_kind(self) -> None:
        """模块键 / 类型短名由标识派生；无点标识整串回落。"""
        assert (_record().module_key, _record().resource_kind) == ("bms", "user")

        plain = _record(resource_type_key="user")
        assert (plain.module_key, plain.resource_kind) == ("user", "user")

    async def test_is_active_requires_both_states(self) -> None:
        """声明态与运营态同时启用才算有效（运营期停用即失效）。"""
        assert _record().is_active() is True
        assert _record(admin_status=SCOPE_RESOURCE_DISABLED).is_active() is False
        assert _record(status=SCOPE_RESOURCE_DISABLED).is_active() is False

    async def test_accepts_enforces_length_and_pattern(self) -> None:
        """取值须同时满足长度与命名规则。"""
        record = _record()

        assert record.accepts("user") is True
        assert record.accepts("user_1") is False
        assert record.accepts("toolongkey") is False

    async def test_from_row_reads_optional_columns(self) -> None:
        """从行构造：运营态 / 声明版本缺失时取缺省，其余字段原样读取。"""
        row = SimpleNamespace(
            resource_type_key="bms.user",
            name="用户",
            name_pattern="^[a-z]+$",
            max_length=8,
            retention_days=30,
            removal_policy="purge",
            product_key="biz",
            status=SCOPE_RESOURCE_ENABLED,
        )

        record = ScopeResourceTypeRecord.from_row(row)

        assert (record.admin_status, record.declaration_version) == (SCOPE_RESOURCE_ENABLED, 1)
        assert (record.retention_days, record.removal_policy, record.product_key) == (30, "purge", "biz")


class TestRegistry(UnitCase):
    """只读视图：装载合并、冲突拒绝与查询入口。"""

    async def setup_layer(self) -> None:
        """每个用例从空视图开始（视图是进程级状态）。"""
        await super().setup_layer()
        reset_scope_resource_types()

    async def cleanup_layer(self) -> None:
        """复位视图，避免污染其它用例。"""
        reset_scope_resource_types()
        await super().cleanup_layer()

    async def test_register_same_value_is_idempotent(self) -> None:
        """同键同值重复装载即合并（投影重放不报错）。"""
        register_scope_resource_types([_record()])
        register_scope_resource_types([_record()])

        assert len(scope_resource_type_view()) == 1

    async def test_register_conflicting_value_is_rejected(self) -> None:
        """同键异值即拒（两产品同名类型不得互相顶掉）。"""
        register_scope_resource_types([_record()])

        with pytest.raises(CatalogError, match="装载冲突"):
            register_scope_resource_types([_record(name="用户2")])

    async def test_view_is_a_copy(self) -> None:
        """视图返回副本：调用方写入不影响内部状态（运行期只读）。"""
        register_scope_resource_types([_record()])

        view = scope_resource_type_view()
        view.clear()

        assert find_scope_resource_type("bms", "user") is not None

    async def test_queries(self) -> None:
        """按模块键 + 短名查记录；按模块取清单（未登记为空）。"""
        register_scope_resource_types([_record(), _record(resource_type_key="bms.role", name="角色")])

        assert find_scope_resource_type("bms", "user") is not None
        assert find_scope_resource_type("bms", "ghost") is None
        assert [item.resource_kind for item in scope_resource_types_of("bms")] == ["user", "role"]
        assert len(scope_resource_types_of("txn")) == 0

    async def test_reset_clears_view(self) -> None:
        """复位后视图为空（投影整表重建与用例隔离用）。"""
        register_scope_resource_types([_record()])

        reset_scope_resource_types()

        assert isinstance(scope_resource_type_view(), ConcurrentStableDict)
        assert len(scope_resource_type_view()) == 0


class TestIssues(UnitCase):
    """装载期形态校验（V1 / V2 / V5 / V6 / V7）。"""

    async def test_valid_record_has_no_issue(self) -> None:
        """合法记录零问题。"""
        assert len(scope_resource_type_issues(_record(), module_keys=ConcurrentStableSet({"bms"}))) == 0

    async def test_illegal_key_form_returns_early(self) -> None:
        """标识形态非法即单条问题并提前返回（后续校验不再堆叠）。"""
        issues = scope_resource_type_issues(
            _record(resource_type_key="Bms.User"), module_keys=ConcurrentStableSet({"bms"})
        )

        assert len(issues) == 1
        assert "类型标识形态非法" in issues[0]

    async def test_overlong_key_is_rejected(self) -> None:
        """标识超过 128 位即拒。"""
        issues = scope_resource_type_issues(
            _record(resource_type_key="bms." + "a" * 130), module_keys=ConcurrentStableSet({"bms"})
        )

        assert "类型标识形态非法" in issues[0]

    async def test_module_key_must_be_declared(self) -> None:
        """模块键不在本产品可声明集合内即报问题（V3 的前置一半）。"""
        issues = scope_resource_type_issues(_record(), module_keys=ConcurrentStableSet({"txn"}))

        assert any("不属于本产品" in item for item in issues)

    async def test_name_bounds(self) -> None:
        """显示名不得为空或超 64 位。"""
        assert any(
            "显示名为空或超长" in item
            for item in scope_resource_type_issues(_record(name=""), module_keys=ConcurrentStableSet({"bms"}))
        )
        assert any(
            "显示名为空或超长" in item
            for item in scope_resource_type_issues(_record(name="名" * 65), module_keys=ConcurrentStableSet({"bms"}))
        )

    async def test_numeric_bounds(self) -> None:
        """`max_length` 1~255、保留期非负、到期处置与声明态取值受限。"""
        keys = ConcurrentStableSet({"bms"})

        assert any(
            "max_length 越界" in item for item in scope_resource_type_issues(_record(max_length=0), module_keys=keys)
        )
        assert any(
            "max_length 越界" in item for item in scope_resource_type_issues(_record(max_length=256), module_keys=keys)
        )
        assert any(
            "保留期非法" in item for item in scope_resource_type_issues(_record(retention_days=-1), module_keys=keys)
        )
        assert any(
            "到期处置非法" in item
            for item in scope_resource_type_issues(_record(removal_policy="ghost"), module_keys=keys)
        )
        assert any(
            "声明态非法" in item
            for item in scope_resource_type_issues(_record(status=SCOPE_RESOURCE_RETIRED), module_keys=keys)
        )


class TestPatternIssues(UnitCase):
    """命名规则校验：形同虚设与回溯风险都要拦。"""

    async def _issues(self, pattern: str, *, max_length: int = 8) -> ConcurrentStableList[str]:
        """取命名规则校验结果。

        Args:
            pattern: 命名规则。
            max_length: 声明最大长度。

        Returns:
            ConcurrentStableList[str]: 问题明细。
        """
        return scope_resource_type_issues(
            _record(name_pattern=pattern, max_length=max_length), module_keys=ConcurrentStableSet({"bms"})
        )

    async def test_empty_or_overlong_pattern(self) -> None:
        """空规则 / 超长规则即报问题并提前返回。"""
        assert any("命名规则为空或超长" in item for item in await self._issues(""))
        assert any("命名规则为空或超长" in item for item in await self._issues("a" * 129))

    async def test_uncompilable_pattern(self) -> None:
        """无法编译的规则直接报问题。"""
        assert any("无法编译" in item for item in await self._issues("([a-z"))  # type: ignore[arg-type]

    async def test_too_many_quantifiers(self) -> None:
        """量词过多即报问题（防回溯爆炸）。"""
        assert any("量词过多" in item for item in await self._issues("a*" * 17))

    async def test_nested_unbounded_quantifier(self) -> None:
        """分组内无界量词再套无界量词即报问题。"""
        assert any("嵌套无界量词" in item for item in await self._issues("(a*)*"))
        assert any("嵌套无界量词" in item for item in await self._issues("(a+){2,}"))

    async def test_pattern_accepting_empty(self) -> None:
        """接受空串的规则形同虚设。"""
        assert any("接受空串" in item for item in await self._issues("a*"))

    async def test_pattern_not_bounding_length(self) -> None:
        """未约束长度的规则（超长取值仍命中）即报问题。"""
        assert any("未约束长度" in item for item in await self._issues("a+"))

    async def test_sane_pattern_passes(self) -> None:
        """正常的长度约束规则不报问题。"""
        assert len(await self._issues("^[a-z]{1,8}$")) == 0

    async def test_issue_text_is_list(self) -> None:
        """问题明细为集合类（可直接迭代与判空）。"""
        assert isinstance(cast("Any", await self._issues("")), ConcurrentStableList)
