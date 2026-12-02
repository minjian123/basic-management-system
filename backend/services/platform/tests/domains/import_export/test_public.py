"""导入导出域公共出口（Kiwi 3271）：空占位，不夹带实现符号。"""

from __future__ import annotations

import pytest

from bms_platform.domains.import_export import public
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3271)


class TestImportExportPublicExports(PlatformUnitCase):
    """公共出口形状。"""

    async def test_exports_are_empty(self) -> None:
        """`__all__` 为空集合。"""
        assert list(public.__all__) == []

    async def test_no_public_symbols(self) -> None:
        """模块内除导出面外没有公开符号。

        `annotations` 是模块首行 `from __future__ import annotations` 的绑定残留（`_Feature` 对象），
        不是导出符号；除此以外不应出现任何公开名字。
        """
        visible = [name for name in vars(public) if not name.startswith("_") and name != "annotations"]

        assert visible == []
