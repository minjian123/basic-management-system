"""任务调度域公共出口（Kiwi 3304）：空占位。

本域当前无跨域使用方（调度执行体经服务目录登记，属运行期装配），故公共出口保持**空占位**：
`__all__` 显式声明为空清单，模块本身不导出任何公开符号——将来若有跨域消费方，再按需增补。
"""

from __future__ import annotations

import pytest

from bms_platform.domains.task import public
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3304)


class TestTaskPublic(PlatformUnitCase):
    """空占位的三条约束。"""

    async def test_all_is_declared_empty(self) -> None:
        """`__all__` 显式声明为空清单（不是缺省）。"""
        assert hasattr(public, "__all__")
        assert list(public.__all__) == []

    async def test_no_public_symbols_exported(self) -> None:
        """模块级没有任何公开名字（私有名字不计）。"""
        exported = [item for item in vars(public) if not item.startswith("_")]

        assert exported == []

    async def test_module_has_domain_docstring(self) -> None:
        """模块有域说明（占位不是空文件）。"""
        assert public.__doc__ is not None
        assert "任务调度" in public.__doc__
