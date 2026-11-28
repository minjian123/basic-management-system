"""权限基座小件（Kiwi 2635）：占位校验、主体链收敛、角色优先级、三张注册表、档位校验。

为什么这层要测：这七个模块单独看都很小，但它们是权限引擎的接缝——主体链的并集语义错一处，
用户就会多出或少掉角色；角色优先级规则要是两处实现（表单视图 + 工作台各一套），必然漂移；
档位校验必须 fail-closed，否则 `enterprise` 配上了却按 `smb` 跑，是最难发现的降级。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportAttributeAccessIssue=false

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.core.exceptions import ConfigError
from bms_core.permission import field as field_module
from bms_core.permission import guard as guard_module
from bms_core.permission import resolver as resolver_module
from bms_core.permission.field import (
    DEFAULT_FIELD_PERMISSION_PROVIDER_KEY,
    FieldPermission,
    current_field_permission_provider_factory,
    register_field_permission_provider_factory,
    reset_field_permission_provider_factories,
)
from bms_core.permission.guard import (
    BasePermissionGuard,
    PermissionGuardContext,
    guards_allow,
    register_permission_guard,
    registered_permission_guards,
    reset_permission_guards,
)
from bms_core.permission.null import NullPermissionChecker
from bms_core.permission.profile import (
    DEFAULT_PROFILE,
    IMPLEMENTED_PROFILES,
    PERMISSION_PROFILES,
    PROFILE_ENTERPRISE,
    PROFILE_ENTERPRISE_HR,
    PROFILE_SMB,
    ensure_profile_supported,
    normalize_profile,
)
from bms_core.permission.resolver import (
    DEFAULT_RESOLVER_ORDER,
    BaseRoleResolver,
    register_role_resolver,
    registered_role_resolvers,
    reset_role_resolvers,
)
from bms_core.permission.role_priority import ROLE_TYPE_PRIORITY, pick_role_candidate, role_rank
from bms_core.permission.subject import PermissionSubjectService
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2635)


class _Resolver(BaseRoleResolver):
    """角色解析器替身（固定返回 + 可记录调用）。"""

    def __init__(self, key: str, roles: ConcurrentStableSet[int], *, order: int = DEFAULT_RESOLVER_ORDER) -> None:
        """初始化。

        Args:
            key: 标识。
            roles: 固定返回的角色集合。
            order: 执行次序。
        """
        self.key = key
        self.order = order
        self._roles = roles
        self.calls = ConcurrentStableList[int]()

    async def resolve(self, *, user_id: int) -> ConcurrentStableSet[int]:
        """返回固定角色集合。

        Args:
            user_id: 用户主键。

        Returns:
            ConcurrentStableSet[int]: 角色集合。
        """
        self.calls.add(user_id)
        return self._roles


class _Guard(BasePermissionGuard):
    """校验链环节替身。"""

    def __init__(self, key: str, allowed: bool, *, order: int = guard_module.DEFAULT_GUARD_ORDER) -> None:
        """初始化。

        Args:
            key: 标识。
            allowed: 是否放行。
            order: 执行次序。
        """
        self.key = key
        self.order = order
        self.allowed = allowed
        self.seen = ConcurrentStableList[str]()

    def allow(self, context: PermissionGuardContext) -> bool:
        """记录权限码并返回预置结论。

        Args:
            context: 校验上下文。

        Returns:
            bool: 预置结论。
        """
        self.seen.add(context.code)
        return self.allowed


class TestNullChecker(UnitCase):
    """占位校验：恒允许（未接 RBAC 时使用）。"""

    async def test_always_allows(self) -> None:
        """任意权限码都放行，不读任何数据。"""
        checker = NullPermissionChecker()
        assert checker.check("sys:user:create") is True
        assert checker.check("") is True


class TestSubjectChain(UnitCase):
    """主体链：多解析器并集去重、注册表构造。"""

    async def test_merges_all_resolvers_without_duplicates(self) -> None:
        """各来源角色取并集去重，解析器各被调用一次。"""
        first = _Resolver("direct", ConcurrentStableSet({1, 2}))
        second = _Resolver("post", ConcurrentStableSet({2, 3}))
        service = PermissionSubjectService(ConcurrentStableList([first, second]))
        roles = await service.resolve_role_ids(42)
        assert set(roles) == {1, 2, 3}
        assert (list(first.calls), list(second.calls)) == ([42], [42])

    async def test_empty_chain_yields_no_role(self) -> None:
        """空链即「无角色」（不报错）。"""
        assert await PermissionSubjectService(ConcurrentStableList()).resolve_role_ids(1) == ConcurrentStableSet()

    async def test_from_registry_uses_registered_resolvers(self) -> None:
        """按注册表构造：登记过的解析器参与收敛。"""
        reset_role_resolvers()
        try:
            register_role_resolver(_Resolver("demo", ConcurrentStableSet({7}), order=10))
            service = PermissionSubjectService.from_registry()
            assert set(await service.resolve_role_ids(1)) == {7}
        finally:
            reset_role_resolvers()


class TestRolePriority(UnitCase):
    """角色命中规则：类型优先级 + 同类型主键升序 + 只取非空。"""

    async def test_rank_known_and_unknown_types(self) -> None:
        """内置类型按固定序，未登记类型排最后。"""
        assert [role_rank(item) for item in ROLE_TYPE_PRIORITY] == list(range(len(ROLE_TYPE_PRIORITY)))
        assert role_rank("unknown") == len(ROLE_TYPE_PRIORITY)
        assert ROLE_TYPE_PRIORITY[0] == "platform_admin"

    async def test_picks_highest_priority_non_empty(self) -> None:
        """类型优先于主键；同类型按主键升序。"""
        candidates: ConcurrentStableList[tuple[str, int, Any]] = ConcurrentStableList(
            [
                ("custom", 1, "custom-1"),
                ("system", 9, "system-9"),
                ("system", 3, "system-3"),
            ]
        )
        assert pick_role_candidate(candidates) == (3, "system-3")

    async def test_skips_empty_payloads(self) -> None:
        """None 与「空配置」（is_empty 为真）都跳过，取下一个角色。"""
        candidates: ConcurrentStableList[tuple[str, int, Any]] = ConcurrentStableList(
            [
                ("system", 1, None),
                ("system", 2, ConcurrentStableList()),
                ("custom", 5, "fallback"),
            ]
        )
        # 不传 is_empty：只跳过 None，空列表仍算命中
        picked, picked_payload = pick_role_candidate(candidates)
        assert (picked, list(cast("Any", picked_payload))) == (2, [])
        # 传 is_empty：空配置视为未命中，继续看下一个角色
        assert pick_role_candidate(candidates, is_empty=lambda item: len(item) == 0) == (5, "fallback")

    async def test_returns_none_when_all_empty(self) -> None:
        """全部候选为空配置时返回 (None, None)。"""
        candidates: ConcurrentStableList[tuple[str, int, Any]] = ConcurrentStableList(
            [("system", 1, None), ("custom", 2, None)]
        )
        assert pick_role_candidate(candidates) == (None, None)
        assert pick_role_candidate(ConcurrentStableList()) == (None, None)


class TestResolverRegistry(UnitCase):
    """解析器注册表：同 key 覆盖、按 order 排序、同序保登记序、清空。"""

    async def test_register_overwrites_and_orders(self) -> None:
        """同 key 覆盖；order 小者先，同 order 保持登记顺序。"""
        reset_role_resolvers()
        try:
            late = _Resolver("late", ConcurrentStableSet(), order=200)
            early_a = _Resolver("early-a", ConcurrentStableSet(), order=10)
            early_b = _Resolver("early-b", ConcurrentStableSet(), order=10)
            for item in (late, early_a, early_b):
                register_role_resolver(item)
            assert [item.key for item in registered_role_resolvers()] == ["early-a", "early-b", "late"]
            register_role_resolver(_Resolver("late", ConcurrentStableSet(), order=200))
            assert len(registered_role_resolvers()) == 3
        finally:
            reset_role_resolvers()

    async def test_registry_defends_against_vanished_value(self) -> None:
        """键还在但值已被并发取走时跳过该键（不抛 AttributeError）。"""
        reset_role_resolvers()
        try:
            resolver_module._RESOLVERS.set("ghost", cast("Any", None))
            assert registered_role_resolvers() == ConcurrentStableList()
        finally:
            reset_role_resolvers()

    async def test_reset_clears_all(self) -> None:
        """清空后注册表为空（用例隔离用）。"""
        register_role_resolver(_Resolver("tmp", ConcurrentStableSet()))
        reset_role_resolvers()
        assert registered_role_resolvers() == ConcurrentStableList()


class TestProfile(UnitCase):
    """引擎档位：归一与 fail-closed 校验。"""

    async def test_constants(self) -> None:
        """三档位、仅 smb 已实现。"""
        assert list(PERMISSION_PROFILES) == [PROFILE_SMB, PROFILE_ENTERPRISE, PROFILE_ENTERPRISE_HR]
        assert list(IMPLEMENTED_PROFILES) == [PROFILE_SMB]
        assert DEFAULT_PROFILE == PROFILE_SMB

    async def test_normalize_falls_back_to_smb(self) -> None:
        """缺省 / 空串 / 纯空白都回落 smb；未知值原样返回。"""
        assert normalize_profile(None) == PROFILE_SMB
        assert normalize_profile("") == PROFILE_SMB
        assert normalize_profile("   ") == PROFILE_SMB
        assert normalize_profile(" enterprise ") == PROFILE_ENTERPRISE

    async def test_ensure_rejects_unknown_and_unimplemented(self) -> None:
        """非法取值与未实现档位都抛错（不静默降级）。"""
        assert ensure_profile_supported(PROFILE_SMB) == PROFILE_SMB
        with pytest.raises(ConfigError, match="取值非法"):
            ensure_profile_supported("nope")
        with pytest.raises(ConfigError, match="尚未实现"):
            ensure_profile_supported(PROFILE_ENTERPRISE)
        with pytest.raises(ConfigError, match="大型企业（人事）"):
            ensure_profile_supported(PROFILE_ENTERPRISE_HR)


class TestFieldPermissionRegistry(UnitCase):
    """字段权限：契约默认值与工厂注册表。"""

    async def test_field_permission_defaults(self) -> None:
        """未出现的字段默认可见可编辑。"""
        permission = FieldPermission(form_id=1, field_key="name")
        assert (permission.visible, permission.editable) == (True, True)

    async def test_latest_factory_wins(self) -> None:
        """同 key 覆盖、多个 key 时取最后登记（登记顺序即输出顺序）。"""
        reset_field_permission_provider_factories()
        try:
            assert current_field_permission_provider_factory() is None
            first = SimpleFactory("first")
            second = SimpleFactory("second")
            register_field_permission_provider_factory(DEFAULT_FIELD_PERMISSION_PROVIDER_KEY, cast("Any", first))
            register_field_permission_provider_factory("other", cast("Any", second))
            assert current_field_permission_provider_factory() is second
        finally:
            reset_field_permission_provider_factories()
        assert current_field_permission_provider_factory() is None


class SimpleFactory:
    """工厂替身（只带标签，不真构造 provider）。"""

    def __init__(self, label: str) -> None:
        """初始化。

        Args:
            label: 标签。
        """
        self.label = label


class TestGuardChain(UnitCase):
    """校验链：空链恒通过、任一拒即拒、按 order 执行。"""

    async def test_context_defaults(self) -> None:
        """上下文默认未登录、无快照。"""
        context = PermissionGuardContext(code="sys:user:create")
        assert (context.user_id, context.tenant_id, context.snapshot) == (None, None, None)

    async def test_empty_chain_allows(self) -> None:
        """基础版空链恒通过。"""
        reset_permission_guards()
        assert guards_allow(PermissionGuardContext(code="x")) is True

    async def test_any_denial_blocks(self) -> None:
        """链上任意环节拒即整体拒，且按 order 先后执行。"""
        reset_permission_guards()
        try:
            order_log = ConcurrentStableList[str]()

            class _Recorder(_Guard):
                """记录执行顺序的环节。"""

                def allow(self, context: PermissionGuardContext) -> bool:
                    """记录并放行。

                    Args:
                        context: 校验上下文。

                    Returns:
                        bool: 恒 True。
                    """
                    order_log.add(self.key)
                    return True

            register_permission_guard(_Recorder("second", True, order=200))
            register_permission_guard(_Recorder("first", True, order=10))
            register_permission_guard(_Guard("deny", False, order=300))
            assert guards_allow(PermissionGuardContext(code="x")) is False
            assert list(order_log) == ["first", "second"]
            assert [item.key for item in registered_permission_guards()] == ["first", "second", "deny"]
        finally:
            reset_permission_guards()

    async def test_chain_defends_against_vanished_value(self) -> None:
        """校验链注册表同样跳过已被取走的值（空链仍恒通过）。"""
        reset_permission_guards()
        try:
            guard_module._GUARDS.set("ghost", cast("Any", None))
            assert registered_permission_guards() == ConcurrentStableList()
            assert guards_allow(PermissionGuardContext(code="x")) is True
        finally:
            reset_permission_guards()

    async def test_register_overwrites_same_key(self) -> None:
        """同 key 覆盖，不产生重复环节。"""
        reset_permission_guards()
        try:
            register_permission_guard(_Guard("same", True, order=1))
            register_permission_guard(_Guard("same", False, order=1))
            chains = registered_permission_guards()
            assert len(chains) == 1
            assert chains[0].allowed is False
        finally:
            reset_permission_guards()


class TestModuleSurface(UnitCase):
    """模块常量与命名空间（防止误删导出）。"""

    async def test_constants(self) -> None:
        """提供者标识与模块可访问。"""
        assert DEFAULT_FIELD_PERMISSION_PROVIDER_KEY == "static_field_permission"
        assert field_module.__name__ == "bms_core.permission.field"
        assert guard_module.DEFAULT_GUARD_ORDER == 100
        assert resolver_module.DEFAULT_RESOLVER_ORDER == 100
