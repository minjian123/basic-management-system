"""文件服务包形状（Kiwi 3371）：包可导入、域出口可解析、两张表模型声明一致。

`sys_file` / `sys_file_part` 的表结构以《数据库设计》表文件为唯一事实源；本文件只断言
「模型已声明该表名与关键列」，不建表、不落库。分片表的明细归属列是 `mid`（曾多次被误写成
`file_id` 导致运行期 `AttributeError`，这里把它钉成断言）。
"""

from __future__ import annotations

import importlib

import pytest

from bms_file.domains.file.models.file import SysFile, SysFilePart
from tests_support.package_shape import domain_exports, model_modules
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3371)

_PACKAGE = "bms_file"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.domains",
    f"{_PACKAGE}.domains.file",
    f"{_PACKAGE}.domains.file.api",
    f"{_PACKAGE}.domains.file.models",
    f"{_PACKAGE}.domains.file.repositories",
    f"{_PACKAGE}.domains.file.schemas",
    f"{_PACKAGE}.domains.file.services",
)
_MODULES = (
    f"{_PACKAGE}.main",
    f"{_PACKAGE}.jobs",
    f"{_PACKAGE}.api.router",
    f"{_PACKAGE}.domains.file.api.file",
    f"{_PACKAGE}.domains.file.jobs",
    f"{_PACKAGE}.domains.file.limits",
    f"{_PACKAGE}.domains.file.rules",
    f"{_PACKAGE}.domains.file.models.file",
    f"{_PACKAGE}.domains.file.public",
)


class TestFilePackageShape(ServiceUnitCase):
    """包与模块均可导入（纯声明模块的护栏覆盖面）。"""

    async def test_subpackages_importable(self) -> None:
        """九个包（服务根、api、domains、域根与四层子包）逐个可导入。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_service_modules_importable(self) -> None:
        """入口 / 作业入口 / 路由 / 域内七个模块 / 域出口均可导入。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_exports_empty_placeholder(self) -> None:
        """域出口为显式空占位（当前无跨域使用方）。"""
        exports = domain_exports(_PACKAGE)
        for module in exports.values():
            importlib.reload(module)

        assert list(exports) == [f"{_PACKAGE}.domains.file.public"]
        assert next(iter(exports.values())).__all__ == []

    async def test_model_modules_declared(self) -> None:
        """模型清单经迁移链同一入口解析，且声明的模块可导入。"""
        assert list(model_modules("file")) == ["bms_file.domains.file.models.file"]

    async def test_table_shapes(self) -> None:
        """两张表的表名与关键列（分片表的明细归属列是 `mid`）。"""
        file_columns = set(SysFile.__table__.columns.keys())
        part_columns = set(SysFilePart.__table__.columns.keys())

        assert SysFile.__tablename__ == "sys_file"
        assert {"id", "name", "object_key", "sha256", "status", "upload_id", "expires_at"} <= file_columns
        assert SysFilePart.__tablename__ == "sys_file_part"
        assert {"id", "mid", "part_no", "size", "sha256", "etag"} <= part_columns
        assert "file_id" not in part_columns
