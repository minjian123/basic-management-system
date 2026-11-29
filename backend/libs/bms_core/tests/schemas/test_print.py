"""打印与导出契约（Kiwi 2710）：单据数据、渲染选项、单条 / 批量请求与三类响应。

为什么钉住：批量打印的 `keys` 是「至少一条」——空集合放过去会让后台任务白跑一次并回一封空产物；
`documents` 必须与 `keys` **同序等长**，不同长时缺的份数用简版页渲染（契约不报错、由实现按缺省处理）。
产物响应的 `size` / `expires_in` 不得为负，否则前端展示的下载信息直接错乱；
`task_id` 非空即表示「超阈值转后台」，前端据此从「等结果」切到「轮询任务」。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.schemas.print import (
    PrintBatchRequest,
    PrintBatchResponse,
    PrintDocumentPayload,
    PrintExportRequest,
    PrintExportResponse,
    PrintOptionsPayload,
    PrintTemplateInfoResponse,
    PrintTemplateListResponse,
    PrintVariableResponse,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2710)


def _export(**overrides: object) -> PrintExportResponse:
    """构造一条导出产物响应。

    Args:
        **overrides: 覆盖项。

    Returns:
        PrintExportResponse: 产物响应。
    """
    fields: ConcurrentStableDict[str, object] = ConcurrentStableDict[str, object](
        {
            "object_key": "bms:1:print:a.pdf",
            "file_name": "a.pdf",
            "size": 10,
            "content_type": "application/pdf",
            "expires_in": 300,
        }
    )
    for key, value in overrides.items():
        fields.set(key, value)
    return PrintExportResponse.model_validate(dict(fields))


class TestPayloads(UnitCase):
    """单据数据与渲染选项默认值。"""

    async def test_document_defaults(self) -> None:
        """单据缺省无业务键、主表字段与明细行为空集合（前端可只传部分）。"""
        document = PrintDocumentPayload()

        assert document.biz_key is None
        assert isinstance(document.fields, ConcurrentStableDict)
        assert len(document.fields) == 0
        assert isinstance(document.rows, ConcurrentStableList)
        assert len(document.rows) == 0

    async def test_document_rows_are_mappings(self) -> None:
        """明细行逐行为映射（渲染时按列取值，裸数组会取不到）。"""
        document = PrintDocumentPayload(rows=[{"name": "A"}])

        assert isinstance(document.rows[0], ConcurrentStableDict)

    async def test_options_defaults(self) -> None:
        """渲染选项缺省 A4 / 纵向 / 彩色 / 无水印 / 无打印人。"""
        options = PrintOptionsPayload()

        assert (options.paper, options.orientation, options.tone) == ("A4", "portrait", "color")
        assert options.watermark == ""
        assert options.printed_by is None


class TestRequests(UnitCase):
    """单条导出与批量打印请求。"""

    async def test_export_request_requires_template_and_document(self) -> None:
        """模板键与单据数据必填（缺模板无从渲染，缺单据无内容）。"""
        request = PrintExportRequest(template_key="order", document=PrintDocumentPayload())

        assert request.options is None
        with pytest.raises(ValidationError):
            PrintExportRequest(template_key="", document=PrintDocumentPayload())

    async def test_batch_request_defaults(self) -> None:
        """批量缺省逐份输出、无单据数据（缺省渲染简版页）。"""
        request = PrintBatchRequest.model_validate({"template_key": "order", "keys": ["a"]})

        assert request.mode == "separate"
        assert request.options is None
        assert len(request.documents) == 0

    async def test_batch_requires_at_least_one_key(self) -> None:
        """单据键至少一条（空集合会让后台任务白跑并产出空文件）。"""
        with pytest.raises(ValidationError):
            PrintBatchRequest.model_validate({"template_key": "order", "keys": []})

    async def test_batch_documents_are_payloads(self) -> None:
        """单据数据逐条校验为单据契约（与 `keys` 同序使用）。"""
        request = PrintBatchRequest(template_key="order", keys=["a"], documents=[{"biz_key": "a"}])

        assert isinstance(request.documents[0], PrintDocumentPayload)


class TestResponses(UnitCase):
    """导出 / 批量 / 模板响应。"""

    async def test_export_response_defaults(self) -> None:
        """未真实落文件时文件标识、取址与提示文案可空。"""
        response = _export()

        assert response.file_id is None
        assert response.url is None
        assert response.message is None

    async def test_response_numbers_reject_negative(self) -> None:
        """产物字节数与地址有效期不得为负（前端据此展示下载信息）。"""
        with pytest.raises(ValidationError):
            _export(size=-1)
        with pytest.raises(ValidationError):
            _export(expires_in=-1)

    async def test_batch_response_signals_background_task(self) -> None:
        """`task_id` 非空即「超阈值转后台」，前端据此切换轮询。"""
        response = PrintBatchResponse(
            task_id="t1",
            total=2,
            succeeded=1,
            failed=1,
            items=ConcurrentStableList([_export()]),
        )

        assert response.task_id == "t1"
        assert response.failed == 1
        assert isinstance(response.items, ConcurrentStableList)

    async def test_template_responses(self) -> None:
        """模板变量与模板定义响应字段。"""
        variable = PrintVariableResponse(key="order_no", label="单号")
        template = PrintTemplateInfoResponse(
            key="order",
            name="订单模板",
            variables=ConcurrentStableList([variable]),
            status="active",
        )
        listed = PrintTemplateListResponse(templates=ConcurrentStableList([template]))

        assert template.biz_type is None
        assert listed.templates[0].variables[0].key == "order_no"
