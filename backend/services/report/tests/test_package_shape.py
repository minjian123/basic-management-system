"""报表打印服务包形状（Kiwi 3364）：包可导入、域出口可解析、模型清单为空。

本服务不持有私有 ORM 模型（打印产物记录在文件域 `sys_file`、作业记录在 `sys_job`），
`models` 子包只声明空清单；`domains/report/public.py` 为显式空占位。
"""

from __future__ import annotations

import importlib

import pytest

from tests_support.package_shape import domain_exports, model_modules
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3364)

_PACKAGE = "bms_report"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.domains",
    f"{_PACKAGE}.domains.report",
    f"{_PACKAGE}.domains.report.api",
    f"{_PACKAGE}.domains.report.repositories",
)
_MODULES = (
    f"{_PACKAGE}.main",
    f"{_PACKAGE}.jobs",
    f"{_PACKAGE}.api.router",
    f"{_PACKAGE}.domains.report.api.print",
    f"{_PACKAGE}.domains.report.jobs",
    f"{_PACKAGE}.domains.report.artifact_cleanup",
    f"{_PACKAGE}.domains.report.repositories.job",
    f"{_PACKAGE}.domains.report.public",
)


class TestReportPackageShape(ServiceUnitCase):
    """包与模块均可导入（纯声明模块的护栏覆盖面）。"""

    async def test_subpackages_importable(self) -> None:
        """六个包（服务根、api、domains、域根、域 api、域 repositories）逐个可导入。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_service_modules_importable(self) -> None:
        """入口 / 作业入口 / 路由聚合 / 端点 / 两个执行体 / 仓储 / 域出口均可导入。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_exports_empty_placeholder(self) -> None:
        """域出口为显式空占位（当前无跨域使用方）。"""
        exports = domain_exports(_PACKAGE)
        for module in exports.values():
            importlib.reload(module)

        assert list(exports) == [f"{_PACKAGE}.domains.report.public"]
        assert next(iter(exports.values())).__all__ == []

    async def test_model_modules_empty(self) -> None:
        """无私有模型：模型清单为空（产物与作业记录分别归文件域 / 基座作业表）。"""
        assert list(model_modules("report")) == []
