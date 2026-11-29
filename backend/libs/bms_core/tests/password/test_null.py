"""密码策略占位实现（Kiwi 2863）。

为什么钉住：占位策略**恒定通过**——未接入真实策略时改密入口不能崩，但也不能假装校验过；此处钉住
「不读配置、不查历史、三方法各返回什么」，避免后续把占位改成「顺手做点校验」而与真实策略口径分叉。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.password.base import PASSWORD_HISTORY_COUNT
from bms_core.password.null import NullPasswordPolicy
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2863)


class TestNullPasswordPolicy(UnitCase):
    """占位策略：复杂度 / 有效期 / 历史三方法恒定放行。"""

    async def test_validate_passes_everything(self) -> None:
        """任意口令（含空串）都不报违规。"""
        policy = NullPasswordPolicy()

        for password in ("", "1", "Passw0rd!"):
            assert list(await policy.validate(password)) == []

        assert list(await policy.validate("1", username="admin")) == []

    async def test_expired_is_always_false(self) -> None:
        """有效期恒定未过期。"""
        assert await NullPasswordPolicy().expired(datetime(2000, 1, 1)) is False

    async def test_reused_is_always_false(self) -> None:
        """历史恒定未命中（不比对）。"""
        history = ConcurrentStableList(["hash"])

        assert await NullPasswordPolicy().reused("Passw0rd!", history=history) is False

    async def test_history_count_uses_platform_default(self) -> None:
        """历史条数取父类缺省（占位不读配置）。"""
        assert await NullPasswordPolicy().history_count() == PASSWORD_HISTORY_COUNT

    def test_is_placeholder(self) -> None:
        """标记为占位实现。"""
        assert isinstance(NullPasswordPolicy(), BaseNullObject)
