"""菜单表单域公共出口（Kiwi 3291）：十八个符号与源模块同一对象。

`public.py` 是 D2 唯一跨域引用面（权限元数据域做权限聚合、角色域做授权校验时使用），**只做再导出**：
符号必须与源模块同一对象（不是复制 / 包装），也不得夹带内部实现类或常量。
"""

from __future__ import annotations

import pytest

from bms_core.models.platform import menu_form as models
from bms_platform.domains.menu_form import public
from bms_platform.domains.menu_form.repositories import menu as repositories
from bms_platform.domains.menu_form.services import menu as services
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3291)

_EXPECTED = (
    "ButtonRepository",
    "FieldRepository",
    "FormRepository",
    "MenuFormRepository",
    "MenuFormService",
    "MenuRepository",
    "MenuSnapshot",
    "SnapshotButton",
    "SnapshotField",
    "SnapshotForm",
    "SnapshotMenu",
    "SysButton",
    "SysField",
    "SysFieldI18n",
    "SysForm",
    "SysMenu",
    "SysMenuForm",
    "SysMenuI18n",
)


class TestMenuFormPublic(PlatformUnitCase):
    """公共出口的导出面与来源。"""

    async def test_all_matches_expected(self) -> None:
        """`__all__` 恰为十八项且保序去重。"""
        assert tuple(public.__all__) == _EXPECTED

    async def test_models_are_same_objects(self) -> None:
        """七个模型与 `bms_core.models.platform.menu_form` 是同一对象。"""
        for name in (
            "SysButton",
            "SysField",
            "SysFieldI18n",
            "SysForm",
            "SysMenu",
            "SysMenuForm",
            "SysMenuI18n",
        ):
            assert getattr(public, name) is getattr(models, name)

    async def test_repositories_are_same_objects(self) -> None:
        """五个仓储与仓储模块是同一对象。"""
        for name in (
            "ButtonRepository",
            "FieldRepository",
            "FormRepository",
            "MenuFormRepository",
            "MenuRepository",
        ):
            assert getattr(public, name) is getattr(repositories, name)

    async def test_service_and_snapshots_are_same_objects(self) -> None:
        """服务与五个快照契约与源模块是同一对象。"""
        for name in (
            "MenuFormService",
            "MenuSnapshot",
            "SnapshotButton",
            "SnapshotField",
            "SnapshotForm",
            "SnapshotMenu",
        ):
            assert getattr(public, name) is getattr(services, name)

    async def test_no_extra_public_symbols(self) -> None:
        """模块级不夹带 `__all__` 之外的公开名字（私有名字不计）。"""
        extra = [item for item in vars(public) if not item.startswith("_") and item not in public.__all__]

        assert extra == []
