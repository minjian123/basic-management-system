"""真实打印导出渲染落存储与限时取址（Kiwi 3021）。

为什么钉住：本实现是「按下打印就真出一份能下载的 PDF」的唯一路径——对象 key 派生、内容类型、限时取址与
批量失败分档都在这里；单份失败若整体中断，用户批量打 50 份时前面 49 份的产物也会白丢。
"""

from __future__ import annotations

import re

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ParamError, PrintTemplateNotFoundError
from bms_core.db.tenant import DEMO_TENANT
from bms_core.print.base import (
    NULL_PRINT_BIZ_KEY,
    PRINT_CONTENT_TYPE,
    PrintDocument,
    PrintOptions,
    build_print_object_key,
)
from bms_core.print.exporter import StoragePrintExporter
from bms_core.print.templates import BuiltinPrintTemplateProvider
from bms_core.storage.base import PresignedUrl, StoredObject
from bms_core.storage.null import NullObjectStorage
from bms_core.testing.case import UnitCase
from bms_core.transfer.base import ColumnSpec

pytestmark = pytest.mark.kiwi_id(3021)


class _RecordingStorage(NullObjectStorage):
    """对象存储端口替身：记录写入与取址，可按单据键注入写失败（不进默认注册表）。"""

    auto_register = False

    def __init__(self, *, fail_suffix: str = "") -> None:
        """初始化。

        Args:
            fail_suffix: 命中该后缀的对象 key 在写入时抛错（模拟单份失败）。
        """
        self.put_keys: ConcurrentStableList[str] = ConcurrentStableList()
        self._fail_suffix = fail_suffix

    async def put(self, key: str, data: bytes, *, content_type: str | None = None) -> StoredObject:
        """记录写入；命中失败后缀时抛错。

        Args:
            key: 对象 key。
            data: 对象内容。
            content_type: 内容类型。

        Returns:
            StoredObject: 对象元数据。

        Raises:
            RuntimeError: 命中失败后缀。
        """
        if self._fail_suffix and key.endswith(self._fail_suffix):
            raise RuntimeError("存储写入失败（用例注入）")
        self.put_keys.add(key)

        return StoredObject(key=key, size=len(data), content_type=content_type, etag="etag")

    async def presign(
        self,
        key: str,
        *,
        method: str = "GET",
        expires_in: int = 3600,
    ) -> PresignedUrl:
        """返回固定限时取址。

        Args:
            key: 对象 key。
            method: HTTP 方法。
            expires_in: 有效期。

        Returns:
            PresignedUrl: 预签名结果。
        """
        return PresignedUrl(url=f"https://files.test/{key}", expires_in=expires_in, method=method)


def _exporter(storage: _RecordingStorage | None = None) -> StoragePrintExporter:
    """构造真实导出（真渲染 + 内置模板来源 + 存储端口替身）。"""
    return StoragePrintExporter(
        storage=storage or _RecordingStorage(),
        templates=BuiltinPrintTemplateProvider(),
        presign_ttl=60,
    )


class TestExportPdf(UnitCase):
    """单份导出：产物落存储并生成限时取址。"""

    async def test_artifact_metadata(self) -> None:
        """对象 key 按统一助手派生（租户位 + 模板键 + 单据键），元数据与取址正确。"""
        storage = _RecordingStorage()

        result = await _exporter(storage).export_pdf(
            "generic_document", PrintDocument(biz_key="SO-1", fields=ConcurrentStableDict({"a": "甲"}))
        )

        expected_key = build_print_object_key(template_key="generic_document", biz_key="SO-1", tenant=DEMO_TENANT.code)
        assert result.object_key == expected_key
        assert list(storage.put_keys) == [expected_key]
        assert result.file_name == "通用单据_SO-1.pdf"
        assert result.content_type == PRINT_CONTENT_TYPE
        assert result.size > 0
        assert result.url == f"https://files.test/{expected_key}"
        assert result.expires_in == 60

    async def test_missing_biz_key_falls_back(self) -> None:
        """单据键缺失时产物 key 末段回落占位单据位。"""
        result = await _exporter().export_pdf("generic_document", PrintDocument())

        assert result.object_key.endswith(f"/{NULL_PRINT_BIZ_KEY}.pdf")

    async def test_unknown_template_is_rejected(self) -> None:
        """模板键未命中抛打印模板未找到（50201），不产出空产物。"""
        with pytest.raises(PrintTemplateNotFoundError) as exc:
            await _exporter().export_pdf("ghost", PrintDocument())

        assert exc.value.code == 50201

    async def test_options_are_passed_to_renderer(self) -> None:
        """渲染选项透传到 PDF（A5 横向不报错）。"""
        result = await _exporter().export_pdf(
            "generic_list", PrintDocument(), options=PrintOptions(paper="A5", orientation="landscape")
        )

        assert result.size > 0


class TestBatchPrint(UnitCase):
    """批量打印：模式校验、逐份容错、合并单份。"""

    async def test_invalid_mode_is_rejected(self) -> None:
        """批量模式非法抛参数错误（10001）。"""
        with pytest.raises(ParamError) as exc:
            await _exporter().batch_print(ConcurrentStableList(("a",)), template_key="generic_document", mode="zip")

        assert exc.value.code == 10001

    async def test_empty_keys_return_zero_summary(self) -> None:
        """空单据键集合返回全 0 汇总，不触模板与存储。"""
        storage = _RecordingStorage()

        result = await _exporter(storage).batch_print(ConcurrentStableList(), template_key="generic_document")

        assert (result.total, result.succeeded, result.failed) == (0, 0, 0)
        assert len(storage.put_keys) == 0

    async def test_documents_length_mismatch_is_rejected(self) -> None:
        """单据数据与单据键数量不符抛参数错误。"""
        with pytest.raises(ParamError) as exc:
            await _exporter().batch_print(
                ConcurrentStableList(("a", "b")),
                template_key="generic_document",
                documents=ConcurrentStableList((PrintDocument(),)),
            )

        assert "数量与单据键不一致" in str(exc.value)

    async def test_separate_emits_one_artifact_per_document(self) -> None:
        """逐份模式每份一产物，单个失败不影响其余（失败计数 + 首错摘要）。"""
        storage = _RecordingStorage(fail_suffix="/b.pdf")

        result = await _exporter(storage).batch_print(ConcurrentStableList(("a", "b")), template_key="generic_document")

        assert (result.total, result.succeeded, result.failed) == (2, 1, 1)
        assert result.message is not None
        assert "存储写入失败" in result.message
        assert [item.file_name for item in result.items] == ["通用单据_a.pdf"]

    async def test_separate_prefers_document_biz_key(self) -> None:
        """带单据数据时以单据自身单据键命名产物。"""
        documents = ConcurrentStableList((PrintDocument(biz_key="doc-1"), PrintDocument(biz_key="doc-2")))

        result = await _exporter().batch_print(
            ConcurrentStableList(("a", "b")), template_key="generic_document", documents=documents
        )

        assert [item.file_name for item in result.items] == ["通用单据_doc-1.pdf", "通用单据_doc-2.pdf"]

    async def test_merged_emits_single_artifact(self) -> None:
        """合并模式出一份产物，以首单据键加 `-merged` 标识（不与同键逐份产物相撞）。"""
        storage = _RecordingStorage()

        result = await _exporter(storage).batch_print(
            ConcurrentStableList(("a", "b")), template_key="generic_document", mode="merged"
        )

        assert (result.total, result.succeeded, result.failed) == (2, 2, 0)
        assert len(result.items) == 1
        assert result.items[0].object_key.endswith("/a-merged.pdf")
        assert re.fullmatch(r"通用单据_\d{14}\.pdf", result.items[0].file_name) is not None


class TestExportList(UnitCase):
    """列表导出：表格产物与时间戳文件名。"""

    async def test_list_artifact(self) -> None:
        """按列定义渲染表格，产物落 `list` 段并以标题与时间戳命名。"""
        storage = _RecordingStorage()
        columns: ConcurrentStableList[ColumnSpec] = ConcurrentStableList(
            (ColumnSpec(key="code", title="编号", value_type="text"),)
        )
        rows: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (ConcurrentStableDict({"code": "A1"}),)
        )

        result = await _exporter(storage).export_list("用户列表", columns, rows)

        assert result.object_key.startswith(f"{DEMO_TENANT.code}/prints/list/")
        assert re.fullmatch(r"用户列表_\d{14}\.pdf", result.file_name) is not None
        assert result.size > 0
        assert len(storage.put_keys) == 1

    async def test_list_without_title(self) -> None:
        """标题为空时文件名回落列表。"""
        result = await _exporter().export_list("", ConcurrentStableList(), ConcurrentStableList())

        assert re.fullmatch(r"列表_\d{14}\.pdf", result.file_name) is not None
