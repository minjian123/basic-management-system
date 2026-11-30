"""用户域公共出口（Kiwi 3116）：再导出符号与模型常量一致。"""

from __future__ import annotations

import pytest

from bms_core.models.platform.user import SysAccountLock as ModelAccountLock
from bms_core.models.platform.user import SysUser as ModelUser
from bms_platform.domains.user import public
from bms_platform.domains.user.repositories import user as user_repository
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3116)


class TestUserPublicExports(PlatformUnitCase):
    """域公共出口只做再导出（跨域唯一引用面）。"""

    async def test_all_declares_every_export(self) -> None:
        """`__all__` 与模块属性一一对应，无遗漏也无多余。"""
        declared = set(public.__all__)

        assert declared == {
            "LOCK_TYPES",
            "LOCK_TYPE_FAIL_LIMIT",
            "LOCK_TYPE_INACTIVE",
            "LOCK_TYPE_MANUAL",
            "UNLOCK_MODES",
            "UNLOCK_MODE_AUTO",
            "UNLOCK_MODE_MANUAL",
            "SysAccountLock",
            "SysUser",
            "UserRepository",
        }
        for name in declared:
            assert hasattr(public, name)

    async def test_reexports_same_objects(self) -> None:
        """再导出的模型与仓储是同一对象（不复制、不包装）。"""
        assert public.SysUser is ModelUser
        assert public.SysAccountLock is ModelAccountLock
        assert public.UserRepository is user_repository.UserRepository

    async def test_lock_constants_match_model(self) -> None:
        """锁定类型 / 解锁方式常量与模型定义同源同值。"""
        assert list(public.LOCK_TYPES) == ["fail_limit", "inactive", "manual"]
        assert list(public.UNLOCK_MODES) == ["manual", "auto"]
        assert public.LOCK_TYPE_FAIL_LIMIT == "fail_limit"
        assert public.LOCK_TYPE_INACTIVE == "inactive"
        assert public.LOCK_TYPE_MANUAL == "manual"
        assert public.UNLOCK_MODE_MANUAL == "manual"
        assert public.UNLOCK_MODE_AUTO == "auto"
