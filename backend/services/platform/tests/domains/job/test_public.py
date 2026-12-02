"""作业中心域公共出口（Kiwi 3261）：空占位，不夹带实现符号。

本域当前无跨域使用方（作业提交 / 取消 / 重试走服务间内部端点），`public.py` 的 `__all__`
是空集合。这里锁定两件事：导出面为空、模块内除 `__all__` 外不出现公开符号——防止后续
有人把内部类「顺手」从公共出口暴露出去（D2 只允许跨域 DTO / 契约）。
"""

from __future__ import annotations

import pytest

from bms_platform.domains.job import public
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3261)


class TestJobPublicExports(PlatformUnitCase):
    """公共出口形状。"""

    async def test_exports_are_empty(self) -> None:
        """`__all__` 为空元组 / 列表且元素逐个可解析（空集天然成立）。"""
        assert list(public.__all__) == []

    async def test_no_public_symbols(self) -> None:
        """模块内除导出面外没有公开符号（`__all__` 本身以下划线开头，不在可见集里）。"""
        visible = [name for name in vars(public) if not name.startswith("_")]

        assert visible == []
