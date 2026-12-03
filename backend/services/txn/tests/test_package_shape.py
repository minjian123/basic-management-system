"""事务服务包形状：包可导入、域出口与模型清单可解析。

纯声明模块（`public.py` 与各层 `__init__.py`、入口 `asgi` / `__main__`）不承载运行期逻辑，业务用例
天然不触达；本文件按《AI开发规范》「纯声明模块用可导入 / 可解析护栏用例覆盖」口径补齐覆盖。
"""

from __future__ import annotations

import importlib

import pytest

from bms_txn.domains import DOMAINS
from tests_support.package_shape import domain_exports, model_modules
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3487)

_PACKAGE = "bms_txn"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.domains",
    f"{_PACKAGE}.domains.txn",
    f"{_PACKAGE}.domains.txn.api",
    f"{_PACKAGE}.domains.txn.models",
    f"{_PACKAGE}.domains.txn.repositories",
    f"{_PACKAGE}.domains.txn.schemas",
    f"{_PACKAGE}.domains.txn.services",
    f"{_PACKAGE}.models",
    f"{_PACKAGE}.repositories",
    f"{_PACKAGE}.schemas",
    f"{_PACKAGE}.services",
)
_MODULES = (
    f"{_PACKAGE}.api.router",
    f"{_PACKAGE}.domains.txn.public",
    f"{_PACKAGE}.main",
)


class TestTxnPackageShape(ServiceUnitCase):
    """包与模块均可导入（纯声明模块的护栏覆盖面）。"""

    async def test_subpackages_importable(self) -> None:
        """十三个包（服务根 / 顶层四层 / 单域与域内五层）逐个可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_service_modules_importable(self) -> None:
        """路由聚合、域出口与应用工厂三个模块可导入。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_asgi_entry_builds_application(self) -> None:
        """ASGI 入口在导入期即构造应用（`hypercorn bms_txn.asgi:app` 的唯一依赖）。"""
        module = importlib.import_module(f"{_PACKAGE}.asgi")

        assert module.app.title

    async def test_main_guard_does_not_start_service(self) -> None:
        """`__main__` 模块导入不触发 `run_service`（守卫由 `if __name__` 承担）。"""
        module = importlib.import_module(f"{_PACKAGE}.__main__")

        assert module.__name__ == f"{_PACKAGE}.__main__"

    async def test_domain_exports_stay_empty_placeholder(self) -> None:
        """本域当前无跨域使用方：出口保持空 `__all__`（形态与其余域一致）。"""
        exports = domain_exports(_PACKAGE)

        assert list(exports) == [f"{_PACKAGE}.domains.txn.public"]
        assert list(exports[f"{_PACKAGE}.domains.txn.public"].__all__) == []

    async def test_model_modules_point_to_ledger(self) -> None:
        """模型清单经迁移链同一入口解析，且只含账本模型模块。"""
        assert list(model_modules("txn")) == ["bms_txn.domains.txn.models.ledger"]

    async def test_domains_declaration_matches_directory(self) -> None:
        """域清单只声明 `txn` 一个域（与域布局反向校验一致）。"""
        assert list(DOMAINS) == ["txn"]
