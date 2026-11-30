"""打印模板与导出占位实现（Kiwi 3023）。

为什么钉住：缺省 `null` 打印导出的语义是「不渲染、不写存储」——一旦占位开始真出 PDF 或返回空取址，
未接真实实现的部署会在打印按钮上给出假成功；模板来源恒空且恒未命中，是为了不臆造版式。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import PrintTemplateNotFoundError
from bms_core.print.base import (
    NULL_PRINT_BIZ_KEY,
    NULL_PRINT_URL,
    PRINT_CONTENT_TYPE,
    PRINT_PLACEHOLDER_MESSAGE,
    PrintDocument,
    PrintOptions,
    build_print_object_key,
)
from bms_core.print.null import NullPrintExporter, NullPrintTemplateProvider
from bms_core.storage.base import DEFAULT_PRESIGN_TTL
from bms_core.testing.case import UnitCase
from bms_core.transfer.base import ColumnSpec

pytestmark = pytest.mark.kiwi_id(3023)


class TestNullTemplateProvider(UnitCase):
    """占位模板来源：清单恒空、取模板恒未命中。"""

    async def test_list_is_always_empty(self) -> None:
        """不区分单据类型，清单恒空（不臆造模板定义）。"""
        provider = NullPrintTemplateProvider()

        assert len(await provider.list()) == 0
        assert len(await provider.list(biz_type="invoice")) == 0

    async def test_get_always_misses(self) -> None:
        """取模板恒定未命中（50201 / 404）。"""
        with pytest.raises(PrintTemplateNotFoundError) as exc:
            await NullPrintTemplateProvider().get("generic_document")

        assert exc.value.code == 50201


class TestNullExporter(UnitCase):
    """占位导出：固定占位产物，不触存储。"""

    async def test_export_pdf_uses_biz_key(self) -> None:
        """单份导出按单据键派生对象 key，返回占位取址与占位文案。"""
        result = await NullPrintExporter().export_pdf("generic_document", PrintDocument(biz_key="b-1"))

        assert result.object_key == build_print_object_key(template_key="generic_document", biz_key="b-1")
        assert result.file_name == "generic_document.pdf"
        assert result.url == NULL_PRINT_URL
        assert result.message == PRINT_PLACEHOLDER_MESSAGE
        assert result.content_type == PRINT_CONTENT_TYPE
        assert result.expires_in == DEFAULT_PRESIGN_TTL
        assert result.size == 0

    async def test_export_pdf_falls_back_when_biz_key_absent(self) -> None:
        """单据键缺失时回落占位单据位。"""
        result = await NullPrintExporter().export_pdf("t", PrintDocument())

        assert result.object_key == build_print_object_key(template_key="t", biz_key=NULL_PRINT_BIZ_KEY)

    async def test_batch_empty_returns_placeholder_summary(self) -> None:
        """空单据键集合返回空汇总（零副作用）。"""
        result = await NullPrintExporter().batch_print(ConcurrentStableList(), template_key="t")

        assert (result.total, result.succeeded, result.failed) == (0, 0, 0)
        assert len(result.items) == 0
        assert result.message == PRINT_PLACEHOLDER_MESSAGE

    async def test_batch_separate_emits_one_artifact_per_key(self) -> None:
        """逐份模式按单据键逐个命名产物。"""
        result = await NullPrintExporter().batch_print(
            ConcurrentStableList(("a", "b")), template_key="t", options=PrintOptions()
        )

        assert [item.file_name for item in result.items] == ["t-a.pdf", "t-b.pdf"]
        assert result.total == 2

    async def test_batch_separate_prefers_document_biz_key(self) -> None:
        """带单据数据时优先用单据自身单据键（与键列表同序）。"""
        result = await NullPrintExporter().batch_print(
            ConcurrentStableList(("a", "b")),
            template_key="t",
            documents=ConcurrentStableList((PrintDocument(biz_key="doc-1"), PrintDocument())),
        )

        assert [item.file_name for item in result.items] == ["t-doc-1.pdf", "t-b.pdf"]

    async def test_batch_merged_emits_single_artifact(self) -> None:
        """合并模式只出一份产物，以批内首个单据键为标识。"""
        result = await NullPrintExporter().batch_print(
            ConcurrentStableList(("a", "b")), template_key="t", mode="merged"
        )

        assert len(result.items) == 1
        assert result.items[0].object_key == build_print_object_key(template_key="t", biz_key="a")

    async def test_export_list_uses_title(self) -> None:
        """列表导出用标题命名产物；标题为空时回落列表。"""
        columns: ConcurrentStableList[ColumnSpec] = ConcurrentStableList(
            (ColumnSpec(key="a", title="A", value_type="text"),)
        )
        rows: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (ConcurrentStableDict({"a": 1}),)
        )

        titled = await NullPrintExporter().export_list("用户列表", columns, rows)
        untitled = await NullPrintExporter().export_list("", columns, rows)

        assert titled.file_name == "用户列表.pdf"
        assert untitled.file_name == "list.pdf"
        assert untitled.object_key == build_print_object_key(template_key="list", biz_key="list")
