"""打印导出域包出口与符号一致性（Kiwi 3019）。

为什么钉住：打印 / 导出只经本域出口取用（业务与前端不得自接 PDF 引擎），包出口漏导出会让消费方绕过
能力域直连渲染器或对象存储，产物 key 派生与限时取址的口径就失去唯一来源。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3019)

_EXPECTED_EXPORTS = (
    "BUILTIN_CID_FONT",
    "BUILTIN_PRINT_TEMPLATES",
    "DEFAULT_DOCUMENT_TEMPLATE_KEY",
    "DEFAULT_LIST_TEMPLATE_KEY",
    "PRINT_BATCH_MODES",
    "PRINT_CONTENT_TYPE",
    "PRINT_CONTRACT_VERSION",
    "PRINT_OBJECT_DOMAIN",
    "PRINT_ORIENTATIONS",
    "PRINT_PAPERS",
    "PRINT_TEMPLATE_STATUSES",
    "PRINT_TONES",
    "BasePrintExporter",
    "BasePrintTemplateProvider",
    "BuiltinPrintTemplateProvider",
    "PdfRenderConfig",
    "PrintBatchResult",
    "PrintDocument",
    "PrintExportResult",
    "PrintOptions",
    "PrintTemplateInfo",
    "PrintVariable",
    "ReportPdfRenderer",
    "StoragePrintExporter",
    "build_print_object_key",
    "get_print_exporter",
    "get_print_template_provider",
    "register_builtin_template",
)


class TestPrintPackage(UnitCase):
    """包级出口：导出符号与子模块可导入。"""

    def test_all_matches_exported_symbols(self) -> None:
        """`__all__` 与导出集合一致，且每个符号都能取到。"""
        package = importlib.import_module("bms_core.print")

        assert tuple(package.__all__) == _EXPECTED_EXPORTS
        for name in _EXPECTED_EXPORTS:
            assert getattr(package, name) is not None

    def test_submodules_are_importable(self) -> None:
        """七个子模块按包路径可导入（契约 / 模板 / 渲染 / 导出 / 参数 / 占位）。"""
        for name in ("base", "templates", "renderer", "exporter", "limits", "null"):
            module = importlib.import_module(f"bms_core.print.{name}")

            assert module.__name__ == f"bms_core.print.{name}"

    def test_package_docstring_mentions_contracts(self) -> None:
        """包说明点明模板来源与导出两契约（装配排障时据此确认域身份）。"""
        package = importlib.import_module("bms_core.print")

        assert package.__doc__ is not None
        assert "模板来源" in package.__doc__
