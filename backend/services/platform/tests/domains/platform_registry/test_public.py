"""平台注册域公共出口（Kiwi 3337）：空占位，不夹带实现符号。

本域当前无跨域使用方（服务目录 / 声明注册 / 拓扑装配都由平台自身在启动期与内部端点消费），
`public.py` 的 `__all__` 是空集合。这里锁定两件事：导出面为空、模块内不出现公开符号——防止后续
有人把内部实现「顺手」从公共出口暴露出去（D2 只允许跨域 DTO / 契约）。
"""

from __future__ import annotations

import pytest

from bms_platform.domains.platform_registry import public
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3337)


class TestPlatformRegistryPublicExports(PlatformUnitCase):
    """公共出口形状。"""

    async def test_exports_are_empty(self) -> None:
        """`__all__` 为空集合（本域无跨域引用面）。"""
        assert list(public.__all__) == []

    async def test_no_public_symbols(self) -> None:
        """模块内除导出面外没有公开符号（`__all__` 以下划线开头，不在可见集里）。"""
        visible = [name for name in vars(public) if not name.startswith("_")]

        assert visible == []
