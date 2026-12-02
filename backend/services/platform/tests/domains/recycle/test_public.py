"""回收站域公共出口（Kiwi 3283）：纯文档占位。

`public.py` 只有一行模块说明，连 `__all__` 都没有（本域无跨域 DTO / 服务接口）。这里锁定
「不声明导出面、不夹带实现」两件事，防止后续有人把内部服务类从这里放出去（D2 唯一引用面）。
"""

from __future__ import annotations

import pytest

from bms_platform.domains.recycle import public
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3283)


class TestRecyclePublicExports(PlatformUnitCase):
    """公共出口形状。"""

    async def test_has_no_export_surface(self) -> None:
        """不声明 `__all__`（纯文档占位）。"""
        assert not hasattr(public, "__all__")

    async def test_no_public_symbols(self) -> None:
        """模块内没有公开符号。"""
        visible = [name for name in vars(public) if not name.startswith("_")]

        assert visible == []
