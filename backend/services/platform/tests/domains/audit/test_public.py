"""审计域公共出口（Kiwi 3311）：纯说明占位。

本域本期无跨域 DTO / 服务接口导出：数据变更审计的查询与校验面在本域内自洽，分片结构 / 仓储 /
链校验一律取自基座。故 `public.py` 只有域说明，**不声明 `__all__`、不导出任何符号**。
"""

from __future__ import annotations

import pytest

from bms_platform.domains.audit import public
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3311)


class TestAuditPublic(PlatformUnitCase):
    """空出口的三条约束。"""

    async def test_does_not_declare_all(self) -> None:
        """不声明导出面（与 task 域的「空 `__all__`」区分：这里连声明都没有）。"""
        assert not hasattr(public, "__all__")

    async def test_no_public_symbols_exported(self) -> None:
        """模块级没有任何公开名字。"""
        exported = [item for item in vars(public) if not item.startswith("_")]

        assert exported == []

    async def test_docstring_explains_scope(self) -> None:
        """域说明写明「分片 / 仓储 / 链校验均取自基座」。"""
        assert public.__doc__ is not None
        assert "基座" in public.__doc__
