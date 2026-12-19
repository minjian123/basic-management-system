"""工作流服务包形状（Kiwi 3559）：包可导入、域出口与模型清单可解析。

纯声明模块（`public.py` / 各层 `__init__.py`、入口 `asgi` / `__main__`）不承载运行期逻辑，业务用例
天然不触达；本文件按《AI开发规范》「纯声明模块用可导入 / 可解析护栏用例覆盖」口径补齐覆盖。
"""

from __future__ import annotations

import importlib

import pytest

from bms_workflow.domains import DOMAINS
from tests_support.package_shape import domain_exports, model_modules
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3559)

_PACKAGE = "bms_workflow"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.models",
    f"{_PACKAGE}.domains",
    f"{_PACKAGE}.domains.workflow",
    f"{_PACKAGE}.domains.workflow.api",
    f"{_PACKAGE}.domains.workflow.models",
    f"{_PACKAGE}.domains.workflow.repositories",
    f"{_PACKAGE}.domains.workflow.schemas",
    f"{_PACKAGE}.domains.workflow.services",
)
_MODULES = (
    f"{_PACKAGE}.__main__",
    f"{_PACKAGE}.api.router",
    f"{_PACKAGE}.asgi",
    f"{_PACKAGE}.jobs",
    f"{_PACKAGE}.main",
    f"{_PACKAGE}.domains.workflow.models.instance",
    f"{_PACKAGE}.domains.workflow.models.process",
    f"{_PACKAGE}.domains.workflow.models.record",
    f"{_PACKAGE}.domains.workflow.models.task",
    f"{_PACKAGE}.domains.workflow.public",
)


class TestWorkflowPackageShape(ServiceUnitCase):
    """包与模块均可导入（纯声明模块的护栏覆盖面）。"""

    async def test_subpackages_importable(self) -> None:
        """十个包（服务根 / 顶层三层 / 域根与域内五层）逐个可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_service_modules_importable(self) -> None:
        """入口、路由聚合、ASGI、作业入口、域出口与四个模型模块十个模块可导入。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_asgi_entry_builds_application(self) -> None:
        """ASGI 入口在导入期即构造应用（`hypercorn bms_workflow.asgi:app` 的唯一依赖）。"""
        module = importlib.import_module(f"{_PACKAGE}.asgi")

        assert module.app.title

    async def test_main_guard_does_not_start_service(self) -> None:
        """`__main__` 模块导入不触发 `run_service`（守卫由 `if __name__` 承担）。"""
        module = importlib.import_module(f"{_PACKAGE}.__main__")

        assert module.__name__ == f"{_PACKAGE}.__main__"

    async def test_domain_exports_single_empty_placeholder(self) -> None:
        """只有一个域出口（workflow），且当前为显式空占位。"""
        exports = domain_exports(_PACKAGE)

        assert list(exports) == [f"{_PACKAGE}.domains.workflow.public"]
        assert list(next(iter(exports.values())).__all__) == []

    async def test_domains_declaration(self) -> None:
        """本服务承载的业务域为 `workflow`（与域布局反向一致）。"""
        assert list(DOMAINS) == ["workflow"]

    async def test_model_modules_declared(self) -> None:
        """四个私有模型模块（流程 / 实例 / 任务 / 记录）可导入且顺序固定。"""
        assert list(model_modules("workflow")) == [
            "bms_workflow.domains.workflow.models.process",
            "bms_workflow.domains.workflow.models.instance",
            "bms_workflow.domains.workflow.models.task",
            "bms_workflow.domains.workflow.models.record",
        ]
