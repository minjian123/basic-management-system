# pyright: reportPrivateUsage=false
"""批量打印作业处理器（Kiwi 3369）：负载解析、取消、部分失败与进度上报。

处理器的真实依赖是「打印导出能力域」——本文件注入**记录型导出替身**（业务端口替身，
`auto_register = False`），既不渲染 PDF、也不落对象存储；渲染与落库的真实路径由
`domains/report/api/test_print.py` 的端点用例覆盖。
"""

from __future__ import annotations

from typing import cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.print.base import (
    BasePrintExporter,
    PrintBatchResult,
    PrintDocument,
    PrintExportResult,
    PrintOptions,
    PrintTemplateInfo,
)
from bms_core.transfer.base import ColumnSpec
from bms_report.domains.report.jobs import PrintBatchJob
from tests_support.job import job_context
from tests_support.report import PRINT_BATCH_JOB_TYPE, job_id_of
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3369)


class _RecordingExporter(BasePrintExporter):
    """打印导出替身：记录入参，按用例给定的计数返回批量结果。"""

    auto_register = False

    def __init__(self, *, succeeded: int | None = None, failed: int = 0) -> None:
        """初始化。

        Args:
            succeeded: 强制成功数（None 取单据键数量）。
            failed: 失败数。
        """
        self.calls = ConcurrentStableList[ConcurrentStableDict[str, object]]()
        self._succeeded = succeeded
        self._failed = failed

    async def export_pdf(
        self,
        template_key: str,
        document: PrintDocument,
        *,
        options: PrintOptions | None = None,
    ) -> PrintExportResult:
        """单条导出（处理器不调用，仅满足契约）。"""
        raise AssertionError("批量打印作业不应调用单条导出")

    async def batch_print(
        self,
        keys: ConcurrentStableList[str],
        *,
        template_key: str,
        mode: str = "separate",
        options: PrintOptions | None = None,
        documents: ConcurrentStableList[PrintDocument] | None = None,
    ) -> PrintBatchResult:
        """记录批量入参并返回给定计数。"""
        self.calls.add(
            ConcurrentStableDict(
                {
                    "keys": list(keys),
                    "template_key": template_key,
                    "mode": mode,
                    "options": options,
                    "documents": None if documents is None else list(documents),
                }
            )
        )
        succeeded = len(keys) if self._succeeded is None else self._succeeded
        items = ConcurrentStableList(
            PrintExportResult(
                object_key=f"{template_key}/{key}.pdf",
                file_name=f"{key}.pdf",
                size=10,
                content_type="application/pdf",
                url=f"http://storage.test/{key}",
                expires_in=600,
            )
            for key in keys[:succeeded]
        )
        return PrintBatchResult(total=len(keys), succeeded=succeeded, failed=self._failed, items=items)

    async def export_list(
        self,
        title: str,
        columns: ConcurrentStableList[ColumnSpec],
        rows: ConcurrentStableList[ConcurrentStableDict[str, object]],
        *,
        options: PrintOptions | None = None,
    ) -> PrintExportResult:
        """列表导出（处理器不调用，仅满足契约）。"""
        raise AssertionError("批量打印作业不应调用列表导出")


class TestPrintBatchJob(ServiceUnitCase):
    """批量打印执行体。"""

    async def test_success_writes_summary_and_progress(self) -> None:
        """成功路径：产物清单写进结果摘要、进度按（已完成 / 总数）上报。"""
        exporter = _RecordingExporter()
        payload = ConcurrentStableDict[str, object](
            {
                "template_key": "generic_document",
                "keys": ["k1", "k2"],
                "mode": "separate",
                "documents": [{"biz_key": "k1", "fields": {"a": 1}, "rows": [{"x": 2}]}],
            }
        )
        progress = ConcurrentStableList[tuple[int, int | None]]()

        result = await PrintBatchJob(exporter=exporter).run(
            job_context(
                session=None,  # pyright: ignore[reportArgumentType]
                job_id=job_id_of("unit", "ok"),
                job_type=PRINT_BATCH_JOB_TYPE,
                payload=payload,
                progress=progress,
            )
        )

        assert result.status == "succeeded"
        assert result.output is not None
        assert result.output["total"] == 2
        assert result.output["succeeded"] == 2
        assert result.output["failed"] == 0
        assert len(cast("ConcurrentStableList[ConcurrentStableDict[str, object]]", result.output["items"])) == 2
        assert progress == [(2, 2)]
        call = exporter.calls[0]
        assert call["keys"] == ["k1", "k2"]
        assert call["template_key"] == "generic_document"
        assert call["mode"] == "separate"
        documents = cast("ConcurrentStableList[PrintDocument]", call["documents"])
        assert len(documents) == 1
        assert documents[0].fields["a"] == 1
        assert documents[0].rows[0]["x"] == 2

    async def test_partial_failure_logs_warning(self) -> None:
        """部分失败不抛错：计数写进摘要并留 warning（失败明细由导出实现给出）。"""
        exporter = _RecordingExporter(succeeded=1, failed=1)
        payload = ConcurrentStableDict[str, object](
            {"template_key": "generic_document", "keys": ["a", "b"], "mode": "separate"}
        )

        result = await PrintBatchJob(exporter=exporter).run(
            job_context(
                session=None,  # pyright: ignore[reportArgumentType]
                job_id=job_id_of("unit", "partial"),
                job_type=PRINT_BATCH_JOB_TYPE,
                payload=payload,
            )
        )

        # 失败明细由导出实现给出、作业只汇总并留告警；此处断言「不抛错 + 计数进摘要 + 消息带失败数」。
        # 告警日志的行级断言不做：structlog 控制台处理器绑定的是进程初始 stderr，
        # `capsys` 只能看到 Python 层的重定向（第 74 批同口径）。
        assert result.status == "succeeded"
        assert result.output is not None
        assert result.output["failed"] == 1
        items = cast("ConcurrentStableList[ConcurrentStableDict[str, object]]", result.output["items"])
        assert len(items) == 1
        assert "成功 1 / 失败 1" in result.message

    async def test_cancel_before_render(self) -> None:
        """批次边界取消：直接返回取消结果，不调导出。"""
        exporter = _RecordingExporter()
        payload = ConcurrentStableDict[str, object]({"template_key": "generic_document", "keys": ["a"]})

        result = await PrintBatchJob(exporter=exporter).run(
            job_context(
                session=None,  # pyright: ignore[reportArgumentType]
                job_id=job_id_of("unit", "cancel"),
                job_type=PRINT_BATCH_JOB_TYPE,
                payload=payload,
                cancel_flag=ConcurrentStableList((True,)),
            )
        )

        assert result.status == "canceled"
        assert list(exporter.calls) == []

    async def test_payload_defaults(self) -> None:
        """空负载：模板键为空串、单据键为空集合、模式取缺省 `separate`、单据数据为 None。"""
        exporter = _RecordingExporter(succeeded=0)

        result = await PrintBatchJob(exporter=exporter).run(
            job_context(
                session=None,  # pyright: ignore[reportArgumentType]
                job_id=job_id_of("unit", "empty"),
                job_type=PRINT_BATCH_JOB_TYPE,
                payload=ConcurrentStableDict[str, object](),
            )
        )

        call = exporter.calls[0]
        assert call["template_key"] == ""
        assert call["keys"] == []
        assert call["mode"] == "separate"
        assert call["options"] is None
        assert call["documents"] is None
        assert result.status == "succeeded"

    async def test_payload_parsing_skips_bad_items(self) -> None:
        """负载解析容错：非容器清单按空、非对象条目跳过、非对象明细行跳过。"""
        exporter = _RecordingExporter()
        payload = ConcurrentStableDict[str, object](
            {
                "template_key": "generic_document",
                "keys": "not-a-list",
                "documents": ["bad", {"biz_key": "d1", "rows": ["bad", {"x": 1}]}],
                "options": "not-a-dict",
            }
        )

        await PrintBatchJob(exporter=exporter).run(
            job_context(
                session=None,  # pyright: ignore[reportArgumentType]
                job_id=job_id_of("unit", "bad"),
                job_type=PRINT_BATCH_JOB_TYPE,
                payload=payload,
            )
        )

        call = exporter.calls[0]
        assert call["keys"] == []
        documents = cast("ConcurrentStableList[PrintDocument]", call["documents"])
        assert len(documents) == 1
        assert len(documents[0].rows) == 1

    async def test_options_and_mode_passed_through(self) -> None:
        """渲染选项与批量模式按负载透传（缺省字段回落平台缺省）。"""
        exporter = _RecordingExporter()
        payload = ConcurrentStableDict[str, object](
            {
                "template_key": "generic_list",
                "keys": ["m1", "m2"],
                "mode": "merged",
                "options": {"watermark": "内部", "printed_by": "u1"},
            }
        )

        await PrintBatchJob(exporter=exporter).run(
            job_context(
                session=None,  # pyright: ignore[reportArgumentType]
                job_id=job_id_of("unit", "opt"),
                job_type=PRINT_BATCH_JOB_TYPE,
                payload=payload,
            )
        )

        call = exporter.calls[0]
        options = call["options"]
        assert isinstance(options, PrintOptions)
        assert call["mode"] == "merged"
        assert options.watermark == "内部"
        assert options.printed_by == "u1"
        assert options.paper == "A4"
        assert options.orientation == "portrait"


class TestExporterResolution(ServiceUnitCase):
    """不注入导出实现时按 `[print_exporter].provider` 解析（测试装配为 reportlab 真实渲染）。"""

    def test_resolves_exporter_by_config(self) -> None:
        """缺省provider 为 `reportlab` 时解析到真实渲染实现（真渲染路径由端点用例覆盖）。"""
        from bms_core.print.exporter import StoragePrintExporter
        from bms_report.domains.report.jobs import _exporter

        _ = self.app  # 局部组件应用壳登记生产同款插件（打印导出解析依赖）
        assert isinstance(_exporter(), StoragePrintExporter)


class TestTemplateContract(ServiceUnitCase):
    """模板契约（处理器不消费模板，但结果消息与模板键口径需一致）。"""

    def test_template_info_defaults(self) -> None:
        """模板定义缺省为启用态、变量清单为空（结果消息与文件名按模板名派生）。"""
        info = PrintTemplateInfo(key="generic_document", name="通用单据")

        assert info.status == "active"
        assert info.biz_type is None
        assert list(info.variables) == []
