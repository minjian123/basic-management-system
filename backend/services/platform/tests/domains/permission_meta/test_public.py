"""权限元数据域公共出口（Kiwi 3201）：九个符号与源模块同一对象、不夹带实现类。

`public.py` 是 D2 唯一跨域引用面，只做再导出——若导出对象与源模块不是同一个，跨域拿到的类型判定 /
单例语义就会与域内不一致（`isinstance` 失败、进程级注册表各自一份），故按 `is` 逐一比对。
"""

from __future__ import annotations

import importlib
from types import ModuleType

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3201)

_PACKAGE = "bms_platform.domains.permission_meta"
_PUBLIC = f"{_PACKAGE}.public"

_SOURCES: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        "ActionRepository": f"{_PACKAGE}.repositories.business",
        "BusinessRepository": f"{_PACKAGE}.repositories.business",
        "PermissionRepository": f"{_PACKAGE}.repositories.business",
        "PermissionMetadataService": f"{_PACKAGE}.services.permission_meta",
        "SysAction": "bms_core.models.platform.permission_meta",
        "SysActionI18n": "bms_core.models.platform.permission_meta",
        "SysBusiness": "bms_core.models.platform.permission_meta",
        "SysBusinessI18n": "bms_core.models.platform.permission_meta",
        "SysPermission": "bms_core.models.platform.permission_meta",
    }
)


def _public() -> ModuleType:
    return importlib.import_module(_PUBLIC)


class TestPermissionMetaPublic(PlatformUnitCase):
    """出口符号与源模块同源（再导出不得复制 / 包装）。"""

    async def test_exports_are_same_objects(self) -> None:
        """九个导出符号与各自源模块中的对象是同一个。"""
        module = _public()
        for symbol, source in _SOURCES.items():
            source_module = importlib.import_module(source)
            assert getattr(module, symbol) is getattr(source_module, symbol), f"{symbol} 与源模块不同源"

    async def test_all_matches_sources(self) -> None:
        """`__all__` 恰好等于声明的九个符号（不含私有名、不重复）。"""
        module = _public()
        symbols = list(module.__all__)

        assert sorted(symbols) == sorted(_SOURCES)
        assert all(not symbol.startswith("_") for symbol in symbols)

    async def test_does_not_reexport_other_domains(self) -> None:
        """出口不夹带他域实现（跨域引用面只允许本域仓储 / 服务与基座模型）。"""
        module = _public()
        for name in ("IconRepository", "IconStore", "DbIconRegistry", "PlatformPermissionDataSource"):
            assert not hasattr(module, name), f"公共出口不应导出 {name}"
