"""打印模板与导出契约与产物键派生（Kiwi 3020）。

为什么钉住：产物对象 key 由 `build_print_object_key` 唯一派生（路径风格、分段清洗）——业务自拼会让
Windows 上的本地对象存储写盘失败（冒号非法），分段未清洗则会把用户可控内容写进路径（穿越风险）。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.cache.base import GLOBAL_TENANT
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.print import base as print_base
from bms_core.print.base import (
    DEFAULT_PAPER,
    NULL_PRINT_BIZ_KEY,
    NULL_PRINT_URL,
    PRINT_BATCH_MODES,
    PRINT_CONTENT_TYPE,
    PRINT_CONTRACT_VERSION,
    PRINT_OBJECT_DOMAIN,
    PRINT_ORIENTATIONS,
    PRINT_PAPERS,
    PRINT_PLACEHOLDER_MESSAGE,
    PRINT_TEMPLATE_STATUSES,
    PRINT_TONES,
    BasePrintExporter,
    BasePrintTemplateProvider,
    PrintBatchResult,
    PrintDocument,
    PrintExportResult,
    PrintOptions,
    PrintTemplateInfo,
    PrintVariable,
    build_print_object_key,
    get_print_exporter,
    get_print_template_provider,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3020)


class TestConstants(UnitCase):
    """取值集合与产物常量。"""

    def test_value_sets(self) -> None:
        """纸张 / 方向 / 色调 / 批量模式 / 模板状态五组取值。"""
        assert tuple(PRINT_PAPERS) == ("A4", "A5", "custom")
        assert tuple(PRINT_ORIENTATIONS) == ("portrait", "landscape")
        assert tuple(PRINT_TONES) == ("color", "mono")
        assert tuple(PRINT_BATCH_MODES) == ("separate", "merged")
        assert tuple(PRINT_TEMPLATE_STATUSES) == ("active", "disabled")

    def test_product_constants(self) -> None:
        """内容类型 / 缺省纸张 / 占位取址与文案 / 对象 key 域段 / 契约版本。"""
        assert PRINT_CONTENT_TYPE == "application/pdf"
        assert DEFAULT_PAPER == "A4"
        assert NULL_PRINT_URL == "null-print-url"
        assert NULL_PRINT_BIZ_KEY == "null"
        assert PRINT_PLACEHOLDER_MESSAGE == "导出未就绪（占位）"
        assert PRINT_OBJECT_DOMAIN == "prints"
        assert PRINT_CONTRACT_VERSION == "0.2.0"


class TestObjectKey(UnitCase):
    """产物对象 key：路径风格 + 分段清洗。"""

    def test_tenant_scope(self) -> None:
        """有租户时落租户段。"""
        assert build_print_object_key(template_key="generic_list", biz_key="b-1", tenant="acme") == (
            "acme/prints/generic_list/b-1.pdf"
        )

    def test_global_scope_when_tenant_absent(self) -> None:
        """无租户时落全局段。"""
        assert build_print_object_key(template_key="t", biz_key="b").startswith(f"{GLOBAL_TENANT}/prints/")

    def test_unsafe_segments_are_sanitized(self) -> None:
        """非法字符替换为下划线（冒号 / 斜杠 / 空格等不落路径）。"""
        key = build_print_object_key(template_key="a:b/c d", biz_key="x\\y", tenant="acme")

        assert key == "acme/prints/a_b_c_d/x_y.pdf"

    def test_dots_are_trimmed_and_empty_degrades(self) -> None:
        """分段首尾点被剥离；全为空时回落下划线（不产生隐藏文件或空段）。"""
        key = build_print_object_key(template_key="...", biz_key="...", tenant="acme")

        assert key == "acme/prints/_/_.pdf"

    def test_segment_is_truncated(self) -> None:
        """超长分段截断到 64 字符（防路径超限）。"""
        key = build_print_object_key(template_key="t", biz_key="b" * 100, tenant="acme")

        assert key == f"acme/prints/t/{'b' * 64}.pdf"


class TestSchemas(UnitCase):
    """数据契约缺省值。"""

    def test_variable_and_template_info(self) -> None:
        """变量要求键与标签；模板定义缺省不限单据类型、变量空、状态启用。"""
        variable = PrintVariable(key="amount", label="金额")
        info = PrintTemplateInfo(key="t", name="模板")

        assert (variable.key, variable.label) == ("amount", "金额")
        assert info.biz_type is None
        assert len(info.variables) == 0
        assert info.status == "active"

    def test_document_and_options_defaults(self) -> None:
        """单据缺省无单据键 / 空字段 / 空明细；选项缺省 A4 纵向彩色无水印。"""
        document = PrintDocument()
        options = PrintOptions()

        assert document.biz_key is None
        assert len(document.fields) == 0
        assert len(document.rows) == 0
        assert (options.paper, options.orientation, options.tone) == (DEFAULT_PAPER, "portrait", "color")
        assert (options.watermark, options.printed_by) == ("", None)

    def test_result_and_batch_defaults(self) -> None:
        """导出产物要求对象 key 与文件名；批量结果缺省任务标识为空且计数为 0。"""
        result = PrintExportResult(object_key="k", file_name="f.pdf")
        batch = PrintBatchResult()

        assert (result.size, result.content_type, result.url, result.expires_in) == (0, PRINT_CONTENT_TYPE, None, 0)
        assert result.message is None
        assert result.file_id is None
        assert (batch.task_id, batch.total, batch.succeeded, batch.failed, batch.message) == (None, 0, 0, 0, None)
        assert len(batch.items) == 0


class TestContracts(UnitCase):
    """两个契约的抽象性与插件身份。"""

    def test_template_provider_is_abstract(self) -> None:
        """两入口未实现不可实例化。"""
        with pytest.raises(TypeError):
            cast("Any", BasePrintTemplateProvider)()

    def test_exporter_is_abstract(self) -> None:
        """三入口未实现不可实例化。"""
        with pytest.raises(TypeError):
            cast("Any", BasePrintExporter)()

    def test_plugin_identity(self) -> None:
        """能力键 / 插件键 / 缺省实现名 / 契约版本（导出契约版本取域常量）。"""
        assert BasePrintTemplateProvider.key == "print_template"
        assert BasePrintTemplateProvider.plugin_key == "print_template"
        assert BasePrintTemplateProvider.plugin_name == "null"
        assert BasePrintExporter.key == "print_exporter"
        assert BasePrintExporter.plugin_key == "print_exporter"
        assert BasePrintExporter.contract_version == PRINT_CONTRACT_VERSION


class TestProviders(UnitCase):
    """依赖注入提供者：按装配配置解析并按契约版本校验。"""

    def test_template_provider_resolution(self) -> None:
        """取模板来源，参数为（插件键, 配置实现名, 契约版本）。"""
        sentinel = SimpleNamespace(name="templates")
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(print_base, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_print_template_provider(cast("Any", request)) is sentinel
        assert list(calls) == [
            ("print_template", settings.print_template.provider, BasePrintTemplateProvider.contract_version)
        ]

    def test_exporter_resolution(self) -> None:
        """取导出实现，参数为（插件键, 配置实现名, 契约版本）。"""
        sentinel = SimpleNamespace(name="exporter")
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(print_base, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_print_exporter(cast("Any", request)) is sentinel
        assert list(calls) == [("print_exporter", settings.print_exporter.provider, BasePrintExporter.contract_version)]
