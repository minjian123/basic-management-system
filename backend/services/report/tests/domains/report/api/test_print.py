"""打印与导出 PDF 端点（Kiwi 3367）：模板清单 / 单条导出 / 批量打印（含超阈值转后台）。

测试装配里 `[print_exporter].provider = reportlab`、`[print_template].provider = builtin`——本文件因此
走**真实渲染链路**：reportlab 出 PDF 字节 → 落本地对象存储 → 限时取址；批量超阈值时真提交
`print.batch.execute` 作业行（`sys_job` 在租户库，由本用例自己的会话回读验证）。
单据内容一律用 ASCII 关键字，避免字体缺失影响渲染结论。
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.models.job import SysJob
from bms_core.print.base import (
    BasePrintExporter,
    PrintBatchResult,
    PrintDocument,
    PrintExportResult,
    PrintOptions,
)
from bms_core.print.null import NullPrintExporter
from bms_core.schemas.print import (
    PrintBatchRequest,
    PrintBatchResponse,
    PrintDocumentPayload,
    PrintExportRequest,
    PrintExportResponse,
)
from bms_core.transfer.base import ColumnSpec
from bms_report.domains.report.api.print import batch_print, export_pdf
from tests_support.report import PRINT_BATCH_JOB_TYPE
from tests_support.service_cases import ReportSessionCase

pytestmark = pytest.mark.kiwi_id(3367)

_batch_endpoint = cast("Any", batch_print)
"""批量打印端点（直调以覆盖幂等重放分支；FastAPI 依赖注解会干扰静态签名匹配）。"""

_TEMPLATES = "/api/v1/prints/templates"
_EXPORTS = "/api/v1/prints/exports"
_BATCH = "/api/v1/prints/batch"
_SYNC_THRESHOLD = 50
"""批量打印同步份数上限的代码缺省（`print.pdf.sync_max_docs` 未配置时生效）。"""


class TestTemplates(ReportSessionCase):
    """模板清单与详情（内置模板注册表）。"""

    async def test_lists_builtin_templates(self) -> None:
        """清单含内置的单据模板与列表模板。"""
        response = await self.http.get(_TEMPLATES)

        body = response.json()
        assert body["code"] == 0
        keys = {item["key"] for item in body["data"]["templates"]}
        assert {"generic_document", "generic_list"} <= keys

    async def test_biz_type_filter_passes_through(self) -> None:
        """单据类型过滤参数透传（内置模板不限单据类型，清单一视同仁）。"""
        response = await self.http.get(_TEMPLATES, params={"biz_type": self.slug("biz")})

        assert response.json()["code"] == 0
        assert response.json()["data"]["templates"]

    async def test_template_detail(self) -> None:
        """详情回显模板键 / 名称 / 启用态与变量清单。"""
        response = await self.http.get(f"{_TEMPLATES}/generic_document")

        data = response.json()["data"]
        assert data["key"] == "generic_document"
        assert data["name"]
        assert data["status"] == "active"
        assert isinstance(data["variables"], list)

    async def test_unknown_template_is_404(self) -> None:
        """未登记模板键 → 404 + 50201（打印子段错误码）。"""
        response = await self.http.get(f"{_TEMPLATES}/{self.slug('absent')}")

        assert response.status_code == 404
        assert response.json()["code"] == 50201

    async def test_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.get(_TEMPLATES, headers={"Authorization": ""})

        assert response.status_code == 401


class _ReplayStore:
    """幂等存储替身：`begin` 判重命中（False）、`load` 回既存结果；`save` 只记录。"""

    auto_register = False

    def __init__(self, payload: ConcurrentStableDict[str, object] | None) -> None:
        """初始化（payload 为首次结果的 JSON 形态；None 表示判重命中但无可复用结果）。"""
        self._payload = payload
        self.saved = ConcurrentStableList[str]()

    async def begin(self, key: str, *, ttl: int = 0) -> bool:
        """判重恒命中。"""
        return False

    async def load(self, key: str) -> ConcurrentStableDict[str, object] | None:
        """回既存结果。"""
        return self._payload

    async def save(self, key: str, payload: ConcurrentStableDict[str, object], *, ttl: int = 0) -> None:
        """记录写入（「判重命中但无结果」路径会走到）。"""
        self.saved.add(key)

    async def release(self, key: str) -> None:
        """占位（重放路径不释放）。"""


class _FirstRequestStore(_ReplayStore):
    """幂等存储替身：`begin` 判重未命中（首次请求），`load` 不会被调用。"""

    def __init__(self) -> None:
        """初始化（无既存结果）。"""
        super().__init__(None)

    async def begin(self, key: str, *, ttl: int = 0) -> bool:
        """判重未命中。"""
        return True

    async def load(self, key: str) -> ConcurrentStableDict[str, object] | None:
        """首次请求不应读取既存结果。"""
        raise AssertionError("首次请求不应读取重放结果")


class _StubExporter(BasePrintExporter):
    """打印导出替身：只回答批量结果，不渲染、不落存储。"""

    auto_register = False

    async def export_pdf(
        self, template_key: str, document: PrintDocument, *, options: PrintOptions | None = None
    ) -> PrintExportResult:
        """单条导出（重放路径不触达）。"""
        raise AssertionError("重放路径不应渲染单条")

    async def batch_print(
        self,
        keys: ConcurrentStableList[str],
        *,
        template_key: str,
        mode: str = "separate",
        options: PrintOptions | None = None,
        documents: ConcurrentStableList[PrintDocument] | None = None,
    ) -> PrintBatchResult:
        """按单据数返回空产物汇总。"""
        return PrintBatchResult(total=len(keys), succeeded=len(keys), failed=0)

    async def export_list(
        self,
        title: str,
        columns: ConcurrentStableList[ColumnSpec],
        rows: ConcurrentStableList[ConcurrentStableDict[str, object]],
        *,
        options: PrintOptions | None = None,
    ) -> PrintExportResult:
        """列表导出（重放路径不触达）。"""
        raise AssertionError("重放路径不应渲染列表")


class TestIdempotentReplay(ReportSessionCase):
    """幂等重放分支（装配态幂等存储为占位，只能直调端点验证）。"""

    async def test_export_replays_cached_result(self) -> None:
        """同一幂等键重复导出直接回首次产物。"""
        cached = PrintExportResponse(
            object_key="cached/key.pdf",
            file_name="cached.pdf",
            size=10,
            content_type="application/pdf",
            expires_in=60,
        ).model_dump(mode="json")
        store = _ReplayStore(ConcurrentStableDict(cached))

        response = await export_pdf(
            exporter=cast("Any", _StubExporter()),
            idempotency=cast("Any", store),
            tenant=cast("Any", None),
            req=PrintExportRequest(template_key="generic_document", document=PrintDocumentPayload(biz_key="b")),
            idempotency_key=self.slug("replay"),
        )

        assert response.code == 0
        assert response.data is not None
        assert response.data.object_key == "cached/key.pdf"

    async def test_batch_replays_cached_result(self) -> None:
        """批量打印同样按幂等键复用首次结果。"""
        cached = PrintBatchResponse(
            total=1,
            succeeded=1,
            failed=0,
            items=ConcurrentStableList(),
            message="cached",
        ).model_dump(mode="json")
        store = _ReplayStore(ConcurrentStableDict(cached))

        response = await _batch_endpoint(
            exporter=cast("Any", _StubExporter()),
            idempotency=cast("Any", store),
            tenant=cast("Any", None),
            uow=cast("Any", None),
            config=cast("Any", None),
            req=PrintBatchRequest(
                template_key="generic_document",
                keys=ConcurrentStableList(("k",)),
                documents=ConcurrentStableList(),
            ),
            idempotency_key=self.slug("replay"),
        )

        assert response.code == 0
        assert response.data is not None
        assert response.data.message == "cached"

    async def test_export_proceeds_when_replay_missing(self) -> None:
        """导出：判重命中但无既存结果时按首次请求渲染并回写。"""
        store = _ReplayStore(None)

        response = await export_pdf(
            exporter=cast("Any", NullPrintExporter()),
            idempotency=cast("Any", store),
            tenant=cast("Any", None),
            req=PrintExportRequest(template_key="generic_document", document=PrintDocumentPayload(biz_key="b")),
            idempotency_key=self.slug("export-miss"),
        )

        assert response.code == 0
        assert response.data is not None
        assert len(store.saved) == 1

    async def test_batch_skips_replay_on_first_request(self) -> None:
        """批量打印：首次请求（判重未命中）直接渲染，不进重放分支。"""
        store = _FirstRequestStore()

        response = await _batch_endpoint(
            exporter=cast("Any", _StubExporter()),
            idempotency=cast("Any", store),
            tenant=cast("Any", None),
            uow=cast("Any", None),
            config=cast("Any", None),
            req=PrintBatchRequest(
                template_key="generic_document",
                keys=ConcurrentStableList(("k1",)),
                documents=ConcurrentStableList(),
            ),
            idempotency_key=self.slug("first"),
        )

        assert response.code == 0
        assert response.data is not None
        assert response.data.total == 1

    async def test_batch_saves_result_after_render(self) -> None:
        """无既存结果时正常渲染并回写结果（`begin` 判重命中但结果缺失）。"""
        store = _ReplayStore(None)

        response = await _batch_endpoint(
            exporter=cast("Any", _StubExporter()),
            idempotency=cast("Any", store),
            tenant=cast("Any", None),
            uow=cast("Any", None),
            config=cast("Any", None),
            req=PrintBatchRequest(
                template_key="generic_document",
                keys=ConcurrentStableList(("k1", "k2")),
                documents=ConcurrentStableList(),
            ),
            idempotency_key=self.slug("save"),
        )

        assert response.code == 0
        assert response.data is not None
        assert response.data.total == 2
        assert len(store.saved) == 1


class TestExportPdf(ReportSessionCase):
    """单条导出。"""

    async def test_export_returns_real_artifact(self) -> None:
        """真实渲染：产物 key 按「租户/prints/模板/单据.pdf」派生，且回带字节数与非空取址。"""
        biz_key = self.slug("doc")
        response = await self.http.post(
            _EXPORTS,
            json={
                "template_key": "generic_document",
                "document": {"biz_key": biz_key, "fields": {"no": "A-1"}, "rows": [{"item": "pen", "qty": 2}]},
            },
        )

        body = response.json()
        assert body["code"] == 0
        data = body["data"]
        assert data["object_key"].endswith(f"/prints/generic_document/{biz_key}.pdf")
        assert data["content_type"] == "application/pdf"
        assert data["size"] > 0
        assert data["file_name"].endswith(".pdf")
        assert data["url"]
        assert data["expires_in"] > 0

    async def test_export_with_options_and_idempotency_key(self) -> None:
        """渲染选项与幂等键同时给出时仍正常出产物（测试装配的幂等存储为占位，恒放行）。"""
        response = await self.http.post(
            _EXPORTS,
            headers={"Idempotency-Key": self.slug("idem")},
            json={
                "template_key": "generic_document",
                "document": {"biz_key": self.slug("doc2"), "fields": {"no": "B-2"}},
                "options": {"paper": "A5", "orientation": "landscape", "tone": "mono", "watermark": "INTERNAL"},
            },
        )

        assert response.json()["code"] == 0
        assert response.json()["data"]["size"] > 0

    async def test_unknown_template_is_404(self) -> None:
        """模板键未命中即 404 + 50201（导出链不静默降级）。"""
        response = await self.http.post(
            _EXPORTS,
            json={"template_key": self.slug("absent"), "document": {"biz_key": self.slug("doc3")}},
        )

        assert response.status_code == 404
        assert response.json()["code"] == 50201

    async def test_missing_document_is_param_error(self) -> None:
        """缺单据数据即参数错误（10001）。"""
        response = await self.http.post(_EXPORTS, json={"template_key": "generic_document"})

        assert response.json()["code"] == 10001


class TestBatchPrint(ReportSessionCase):
    """批量打印。"""

    async def test_separate_mode_returns_one_artifact_per_key(self) -> None:
        """逐份模式：每个单据键一份产物，任务标识为空（同步完成）。"""
        keys = [self.slug("b1"), self.slug("b2"), self.slug("b3")]
        response = await self.http.post(
            _BATCH,
            json={"template_key": "generic_document", "keys": keys, "mode": "separate"},
        )

        data = response.json()["data"]
        assert data["task_id"] is None
        assert data["total"] == 3
        assert data["succeeded"] == 3
        assert data["failed"] == 0
        assert len(data["items"]) == 3

    async def test_merged_mode_returns_single_artifact(self) -> None:
        """合并模式：整批一份产物，总数仍按单据数计。"""
        response = await self.http.post(
            _BATCH,
            json={"template_key": "generic_document", "keys": [self.slug("m1"), self.slug("m2")], "mode": "merged"},
        )

        data = response.json()["data"]
        assert data["total"] == 2
        assert data["succeeded"] == 2
        assert len(data["items"]) == 1

    async def test_documents_must_match_keys(self) -> None:
        """单据数据条数与单据键不一致即参数错误（导出实现拒绝）。"""
        response = await self.http.post(
            _BATCH,
            json={
                "template_key": "generic_document",
                "keys": [self.slug("x1"), self.slug("x2")],
                "documents": [{"biz_key": self.slug("x1")}],
            },
        )

        assert response.json()["code"] == 10001

    async def test_invalid_mode_is_param_error(self) -> None:
        """批量模式取值非法即参数错误。"""
        response = await self.http.post(
            _BATCH,
            json={"template_key": "generic_document", "keys": [self.slug("y1")], "mode": "zip"},
        )

        assert response.json()["code"] == 10001

    async def test_empty_keys_rejected_by_contract(self) -> None:
        """单据键集合为空由契约拒绝（至少一条）。"""
        response = await self.http.post(_BATCH, json={"template_key": "generic_document", "keys": []})

        assert response.json()["code"] == 10001

    async def test_over_threshold_submits_background_job(self) -> None:
        """超过同步份数上限转后台：回 `task_id`，并真落一条 `print.batch.execute` 作业行。"""
        keys = [self.slug(f"t{index}") for index in range(_SYNC_THRESHOLD + 1)]
        response = await self.http.post(
            _BATCH,
            json={"template_key": "generic_document", "keys": keys, "mode": "separate"},
        )

        data = response.json()["data"]
        assert data["task_id"] is not None
        assert data["total"] == _SYNC_THRESHOLD + 1
        assert data["items"] == []  # premise: own-data 转后台时本端点不回产物明细，与库内数据无关
        assert "后台" in data["message"]

        row = (await self.session.execute(select(SysJob).where(SysJob.id == int(data["task_id"])))).scalars().first()
        assert row is not None
        assert row.job_type == PRINT_BATCH_JOB_TYPE
        assert row.service_key == "report"
        assert row.max_attempts == 1
        assert '"keys"' in row.payload
