"""帮助域公共出口（Kiwi 3118）：空占位——模块可导入、无运行期导出。"""

from __future__ import annotations

import pytest

from bms_platform.domains.help import public
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3118)


class TestHelpPublicExports(PlatformUnitCase):
    """域公共出口本期无跨域 DTO / 服务接口导出。"""

    async def test_module_is_documented_placeholder(self) -> None:
        """模块自带域说明，并指明跨域消费走 `help_content` 能力域端口。"""
        assert public.__doc__
        assert "help_content" in public.__doc__

    async def test_declares_no_all(self) -> None:
        """未声明 `__all__`（无导出面，避免被误读为已提供跨域契约）。"""
        assert not hasattr(public, "__all__")

    async def test_has_no_public_symbols(self) -> None:
        """除模块内建属性外无公开符号（纯声明模块）。"""
        exported = [name for name in vars(public) if not name.startswith("_")]

        assert not exported
