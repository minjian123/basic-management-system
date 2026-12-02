"""归档域包形状（Kiwi 3244）：四个零字节包声明、域根四模型再导出与十五个模块可导入。

本域四个子包（`api` / `repositories` / `schemas` / `services`）的 `__init__.py` 是**零字节**文件——
只有目录占位、没有任何声明；域根则用四行再导出把归档四模型暴露给同域内其他层。两类都要能导入，
否则「按层同构」的选测会漏掉它们（导入期错误要等真跑才暴露）。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.models.platform import archive as models_archive
from bms_platform.domains import archive as domain_root
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3244)

_PACKAGE = "bms_platform.domains.archive"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.repositories",
    f"{_PACKAGE}.schemas",
    f"{_PACKAGE}.services",
)
_MODULES = (
    f"{_PACKAGE}.public",
    f"{_PACKAGE}.jobs",
    f"{_PACKAGE}.api.data",
    f"{_PACKAGE}.api.logs",
    f"{_PACKAGE}.api.policies",
    f"{_PACKAGE}.repositories.chain_tail",
    f"{_PACKAGE}.repositories.log",
    f"{_PACKAGE}.repositories.policy",
    f"{_PACKAGE}.repositories.record",
    f"{_PACKAGE}.schemas.archive",
    f"{_PACKAGE}.services.cold",
    f"{_PACKAGE}.services.dispose",
    f"{_PACKAGE}.services.executor",
    f"{_PACKAGE}.services.policy",
    f"{_PACKAGE}.services.query",
)


class TestArchivePackageShape(PlatformUnitCase):
    """包与模块均可导入。"""

    async def test_packages_importable(self) -> None:
        """五个包可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_modules_importable(self) -> None:
        """十五个逻辑模块逐个可导入且模块名一致。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_root_reexports_models(self) -> None:
        """域根四项再导出与模型模块**同一对象**（不是同名的第二份定义）。"""
        assert sorted(domain_root.__all__) == sorted(
            ["SysArchiveChainTail", "SysArchiveLog", "SysArchivePolicy", "SysArchiveRecord"]
        )
        for name in domain_root.__all__:
            assert getattr(domain_root, name) is getattr(models_archive, name), name

    async def test_subpackages_are_empty_placeholders(self) -> None:
        """四个子包不声明导出面、不定义函数 / 类（零字节占位）。"""
        for name in _PACKAGES[1:]:
            module = importlib.import_module(name)

            assert not hasattr(module, "__all__"), f"{name} 不应声明导出面"
            defined = [
                item
                for item, value in vars(module).items()
                if getattr(value, "__module__", None) == name and not item.startswith("_")
            ]
            assert defined == [], f"{name} 不应定义函数 / 类：{defined}"
