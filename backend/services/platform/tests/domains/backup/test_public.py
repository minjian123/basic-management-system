"""备份管理域公共出口（Kiwi 3638）：空占位。

本域当前无跨域使用方（备份任务与记录由平台内建模块消费），公共出口保持空占位：
`__all__` 显式声明为空清单，不导出任何公开符号。
"""

from __future__ import annotations

import pytest

from bms_platform.domains.backup import public
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3638)


class TestBackupPublic(PlatformUnitCase):
    """空占位的两条约束。"""

    async def test_all_is_declared_empty(self) -> None:
        """`__all__` 显式声明为空清单（不是缺省）。"""
        assert hasattr(public, "__all__")
        assert list(public.__all__) == []

    async def test_module_has_domain_docstring(self) -> None:
        """模块有域说明（占位不是空文件）。"""
        assert public.__doc__ is not None
        assert "备份管理" in public.__doc__
