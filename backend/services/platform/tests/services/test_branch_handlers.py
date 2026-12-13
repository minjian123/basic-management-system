"""平台分支处理器（Kiwi 3079）：参数解包、注册表与两段写入编排。

分支处理器只做「载荷解包 → 调已有服务层」：不复制业务规则；非法载荷一律参数错误，未登记 op 由
执行器拒绝。业务写入语义（资料段 / 角色段 / 三权分立）归用户与角色域的用例。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import ParamError, RoleNotFoundError, UserNotFoundError
from bms_core.models.platform.user import SysUser
from bms_platform.domains.role.services.role_assignments import ROLE_ASSIGNMENTS_OP
from bms_platform.domains.user.services.user_assignments import USER_ASSIGNMENTS_OP
from bms_platform.services.branch_handlers import (
    BRANCH_OPS,
    _ids_arg,
    _int_arg,
    _optional_str_arg,
    _profile_arg,
    _role_profile_arg,
    build_branch_handlers,
)
from bms_platform.services.seed_branch_handlers import SEED_OPS
from tests_support.cases import PlatformSessionCase, PlatformTenantSessionCase, PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3079)


def _args(**pairs: object) -> ConcurrentStableDict[str, object]:
    """构造分支载荷。

    Args:
        **pairs: 键值对。

    Returns:
        ConcurrentStableDict[str, object]: 载荷。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for key, value in pairs.items():
        payload.set(key, value)
    return payload


class TestArgumentUnpacking(PlatformUnitCase):
    """载荷解包的接受与拒绝。"""

    def test_int_arg(self) -> None:
        """整数参数：缺失 / 布尔 / 浮点即拒；数字字符串可接受。"""
        assert _int_arg(_args(user_id=7), "user_id") == 7
        assert _int_arg(_args(user_id="7"), "user_id") == 7

        for payload in (_args(), _args(user_id=True), _args(user_id=1.5)):
            with pytest.raises(ParamError):
                _int_arg(payload, "user_id")

        # 非数字字符串落到 `int()` 抛 ValueError（源码未归一为参数错误，已登记偏差）
        with pytest.raises(ValueError):
            _int_arg(_args(user_id="abc"), "user_id")

    def test_optional_str_arg(self) -> None:
        """可选字符串：缺失 / None 返回 None，非字符串即拒。"""
        assert _optional_str_arg(_args(), "name") is None
        assert _optional_str_arg(_args(name=None), "name") is None
        assert _optional_str_arg(_args(name="n"), "name") == "n"

        with pytest.raises(ParamError):
            _optional_str_arg(_args(name=1), "name")

    def test_ids_arg(self) -> None:
        """标识集合：缺失为空集合；非列表 / 布尔元素即拒；数字字符串归一为整数。"""
        assert not _ids_arg(_args(), "ids")
        assert list(_ids_arg(_args(ids=[1, "2"]), "ids")) == [1, 2]

        for payload in (_args(ids=("a",)), _args(ids=[True]), _args(ids=1)):
            with pytest.raises(ParamError):
                _ids_arg(payload, "ids")

        # 非数字字符串元素同样落到 `int()` 抛 ValueError（源码未归一，已登记偏差）
        with pytest.raises(ValueError):
            _ids_arg(_args(ids=["x"]), "ids")

    def test_profile_segment(self) -> None:
        """基础资料分段：缺失为 None；非对象即拒；对象按字段解包（版本必填）。"""
        assert _profile_arg(_args()) is None

        with pytest.raises(ParamError):
            _profile_arg(_args(profile="x"))

        profile = _profile_arg(_args(profile={"name": "张三", "version": 2}))
        assert profile is not None
        assert profile.name == "张三"
        assert profile.version == 2

        with pytest.raises(ParamError):
            _profile_arg(_args(profile={"name": "张三"}))

    def test_role_profile_segment(self) -> None:
        """角色本体分段：缺失为 None；非对象即拒；对象按字段解包。"""
        assert _role_profile_arg(_args()) is None

        with pytest.raises(ParamError):
            _role_profile_arg(_args(role=1))

        role = _role_profile_arg(_args(role={"code": "r1", "name": "角色", "version": 1}))
        assert role is not None
        assert role.code == "r1"
        assert role.version == 1


class TestBranchRegistry(PlatformSessionCase):
    """注册表内容（业务两项 + 代码种子九项；数据种子由装配期动态登记）。"""

    def test_registry_contains_business_and_seed_ops(self) -> None:
        """业务分支与种子分支同表共存，业务分支名与常量一致。"""
        registry = build_branch_handlers(self.app)
        ops = set(registry.ops())

        assert set(BRANCH_OPS) == {USER_ASSIGNMENTS_OP, ROLE_ASSIGNMENTS_OP}
        assert set(BRANCH_OPS) <= ops
        assert set(SEED_OPS) <= ops
        # 16-6：`seed-tenant` 已迁出（演示租户改由 demo.toml 的 demo-tenant 承载），总数 11 → 10
        assert len(ops) == 10
        for op in ops:
            assert registry.resolve(op) is not None

    async def test_unknown_op_returns_none(self) -> None:
        """未登记 op 解析为 None（由执行器回 `rejected`，不静默成功）。"""
        registry = build_branch_handlers(self.app)

        assert registry.resolve("sys.no-such-op") is None


class TestUserAssignmentHandler(PlatformTenantSessionCase):
    """用户保存编排（分支内调用户域写入器）。"""

    def _handler(self) -> Any:
        """取用户分支处理器。

        Returns:
            Any: 处理器（签名 `(session, args) -> None`）。
        """
        handler = build_branch_handlers(self.app).resolve(USER_ASSIGNMENTS_OP)
        assert handler is not None
        return handler

    async def test_rejects_missing_user_id(self) -> None:
        """载荷缺 `user_id` 即参数错误。"""
        with pytest.raises(ParamError):
            await self._handler()(self.session, _args())

    async def test_rejects_unknown_user(self) -> None:
        """用户不存在由用户域写入器拒绝（不静默跳过）。"""
        with pytest.raises(UserNotFoundError):
            await self._handler()(self.session, _args(user_id=9_999_999_999))

    async def test_writes_existing_user_without_profile_or_roles(self) -> None:
        """只给用户主键时走「不改」语义：资料与角色两段都跳过，事务空提交。"""
        user = SysUser(username=self.ns.code("u"), password_hash="x", name="用户")
        self.session.add(user)
        await self.session.commit()

        await self._handler()(self.session, _args(user_id=int(user.id)))

        assert int(user.id) > 0


class TestRoleAssignmentHandler(PlatformTenantSessionCase):
    """角色保存编排（分支内调角色域写入器）。"""

    def _handler(self) -> Any:
        """取角色分支处理器。

        Returns:
            Any: 处理器（签名 `(session, args) -> None`）。
        """
        handler = build_branch_handlers(self.app).resolve(ROLE_ASSIGNMENTS_OP)
        assert handler is not None
        return cast("Any", handler)

    async def test_rejects_missing_role_id(self) -> None:
        """载荷缺 `role_id` 即参数错误。"""
        with pytest.raises(ParamError):
            await self._handler()(self.session, _args())

    async def test_rejects_unknown_role(self) -> None:
        """角色不存在由角色域写入器拒绝。"""
        with pytest.raises(RoleNotFoundError):
            await self._handler()(self.session, _args(role_id=9_999_999_999))
