"""导出服务（Kiwi 3279）：意图 / 执行核心 / API 编排。

三条口径必须锁住：

- **同源取数**：`count` 与 `fetch` 用同一查询（行数上限按 `count` 判一次、分批中再判一次）；
- **明文权限在提交时固化**：`ExportPayload.plain` 进作业负载，作业期按它构造掩码器，不读请求快照；
- **零行不建作业**：0 行直接回空结果（不生成空文件、不落对象存储）。

PDF 与打印出口一律用记录型替身（真实 reportlab 渲染另有 print 域用例覆盖）；Excel 用真 openpyxl。
"""

# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# 理由：openpyxl 无类型存根；且作业提交器 / 打印导出是业务端口替身。

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import get_settings
from bms_core.core.exceptions import (
    ExportBizNotRegisteredError,
    ExportJobNotFoundError,
    ExportRowLimitExceededError,
    ParamError,
)
from bms_core.db.session import DbSession
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.spec import JobSubmission
from bms_core.masking.base import BaseMasker
from bms_core.models.job import JOB_STATUS_FAILED, JOB_STATUS_QUEUED, JOB_STATUS_SUCCEEDED, SysJob
from bms_core.print.base import BasePrintExporter, PrintBatchResult, PrintDocument, PrintExportResult, PrintOptions
from bms_core.storage.base import PresignedUrl
from bms_core.storage.local import LocalObjectStorage
from bms_core.transfer.artifacts import ObjectStorageExportArtifactStore
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.export_definition import BaseExportDefinition, ExportDefinitionRegistry, ExportQuery
from bms_core.transfer.export_limits import ExportLimits
from bms_core.transfer.openpyxl_exporter import OpenpyxlExporter
from bms_platform.domains.import_export.services.exports import (
    KIND_EXCEL,
    KIND_PDF,
    ExportArtifactData,
    ExportExecutor,
    ExportPayload,
    ExportService,
    as_int,
    build_export_masker,
    cleanup_targets,
    validate_print_options,
)
from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3279)

_COLUMNS: ConcurrentStableFrozenList[ColumnSpec] = ConcurrentStableFrozenList(
    (ColumnSpec(key="name", title="姓名"), ColumnSpec(key="phone", title="手机号"))
)

_ROWS: ConcurrentStableFrozenList[ConcurrentStableDict[str, object]] = ConcurrentStableFrozenList(
    (
        ConcurrentStableDict({"name": "甲", "phone": "13800000000"}),
        ConcurrentStableDict({"name": "乙", "phone": "13900000000"}),
    )
)
_CROSSING_ROWS: ConcurrentStableFrozenList[ConcurrentStableDict[str, object]] = ConcurrentStableFrozenList(
    (
        ConcurrentStableDict({"name": "甲", "phone": "13800000000"}),
        ConcurrentStableDict({"name": "乙", "phone": "13900000000"}),
        ConcurrentStableDict({"name": "丙", "phone": "13700000000"}),
    )
)
"""三行样本：驱动「分批累计超限」分支（count 未超限、fetch 一次返回超限行数）。"""


class RecordingExportDefinition(BaseExportDefinition):
    """记录型导出定义：行集由用例给定，`count` / `fetch` 只记账。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    biz = "recorded"
    title = "测试导出"
    masked_fields: ConcurrentStableDict[str, str] = ConcurrentStableDict({"phone": "phone"})

    def __init__(
        self,
        *,
        total: int = 2,
        rows: ConcurrentStableFrozenList[ConcurrentStableDict[str, object]] = _ROWS,
        empty_after_first: bool = False,
    ) -> None:
        """初始化。

        Args:
            total: `count` 返回的总条数。
            rows: 单次 `fetch` 返回的行。
            empty_after_first: 第二次 `fetch` 起返回空集（驱动「分批遇空即停」）。
        """
        self._total = total
        self._rows = rows
        self._empty_after_first = empty_after_first
        self.fetches = ConcurrentStableList[tuple[int, int]]()
        """`fetch` 调用记录 `(offset, limit)`。"""

    @property
    def columns(self) -> ConcurrentStableFrozenList[ColumnSpec]:
        """导出列集。"""
        return _COLUMNS

    async def count(self, session: DbSession, query: ExportQuery) -> int:
        """返回配置的总条数。"""
        del session, query
        return self._total

    async def fetch(
        self, session: DbSession, query: ExportQuery, *, offset: int, limit: int
    ) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
        """记录取数参数并返回配置行集。"""
        del session, query
        self.fetches.add((offset, limit))
        if self._empty_after_first and len(self.fetches) > 1:
            return ConcurrentStableList()
        return ConcurrentStableList(self._rows)


class RecordingPrintExporter(BasePrintExporter):
    """打印导出替身：返回固定产物（不渲染 PDF、不落存储）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(self) -> None:
        """初始化。"""
        self.calls = ConcurrentStableList[tuple[str, int]]()
        """`export_list` 调用记录 `(标题, 行数)`。"""

    async def export_pdf(
        self, template_key: str, document: PrintDocument, *, options: PrintOptions | None = None
    ) -> PrintExportResult:
        """未使用（本域只用列表导出）。"""
        del template_key, document, options
        raise NotImplementedError("列表导出用例不覆盖单据打印")

    async def batch_print(
        self,
        keys: ConcurrentStableList[str],
        *,
        template_key: str,
        mode: str = "separate",
        options: PrintOptions | None = None,
        documents: ConcurrentStableList[PrintDocument] | None = None,
    ) -> PrintBatchResult:
        """未使用（本域只用列表导出）。"""
        del keys, template_key, mode, options, documents
        raise NotImplementedError("列表导出用例不覆盖批量打印")

    async def export_list(
        self,
        title: str,
        columns: ConcurrentStableList[ColumnSpec],
        rows: ConcurrentStableList[ConcurrentStableDict[str, object]],
        *,
        options: PrintOptions | None = None,
    ) -> PrintExportResult:
        """记录调用并返回固定产物。"""
        del columns, options
        self.calls.add((title, len(rows)))
        return PrintExportResult(
            object_key=f"exports/{title}.pdf",
            file_name=f"{title}.pdf",
            size=1024,
            content_type="application/pdf",
            url="file:///tmp/x.pdf",
            expires_in=60,
        )


class FailingArtifactStore(ObjectStorageExportArtifactStore):
    """产物存储替身：取址恒失败（覆盖状态端点的降级分支，不落任何对象）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    async def presign(self, key: str, *, expires_in: int) -> PresignedUrl:
        """取址恒失败。

        Raises:
            RuntimeError: 恒失败。
        """
        del key, expires_in
        raise RuntimeError("预签名不可用（用例注入）")


class RecordingExportRunner:
    """作业提交器替身：只落排队记录（异步导出不真执行）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(self) -> None:
        """初始化。"""
        self.submissions = ConcurrentStableList[JobSubmission]()

    async def submit(self, session: DbSession, submission: JobSubmission, *, tenant_id: int | None = None) -> SysJob:
        """落一条排队作业记录。"""
        self.submissions.add(submission)
        row = SysJob(
            job_type=submission.job_type,
            service_key="platform",
            domain_key="import_export",
            tenant_id=tenant_id,
            status=JOB_STATUS_QUEUED,
            payload=json.dumps(dict(submission.payload), ensure_ascii=False, default=_plain_payload),
            progress_done=0,
            max_attempts=submission.max_attempts or 1,
        )
        session.add(row)
        await session.flush()
        return row


def _plain_payload(value: object) -> object:
    """把并发集合转成内置容器（作业负载内层的 params / ids）。"""
    if hasattr(value, "items"):
        return dict(value)  # type: ignore[arg-type]
    return list(value)  # type: ignore[call-overload]


def _runner_factory(runner: RecordingExportRunner) -> Callable[[], JobRunner]:
    """构造返回固定替身的工厂（`ExportService` 只调用 `submit`）。"""

    def _build() -> JobRunner:
        return runner  # type: ignore[return-value]

    return _build


class _ExportCase(PlatformTenantSessionCase):
    """服务用例公共构造（租户库会话 + 应用 + 临时目录产物存储）。"""

    def artifacts(self) -> ObjectStorageExportArtifactStore:
        """产物存储（根目录落用例临时目录）。"""
        return ObjectStorageExportArtifactStore(LocalObjectStorage(root=self.workdir))

    def executor(
        self,
        definition: BaseExportDefinition,
        *,
        print_exporter: BasePrintExporter | None = None,
        limits: ExportLimits | None = None,
        artifacts: ObjectStorageExportArtifactStore | None = None,
    ) -> ExportExecutor:
        """构造导出核心。"""
        registry = ExportDefinitionRegistry()
        registry.register(definition)
        return ExportExecutor(
            definitions=registry,
            excel_exporter=OpenpyxlExporter(),
            print_exporter=print_exporter if print_exporter is not None else RecordingPrintExporter(),
            artifacts=artifacts if artifacts is not None else self.artifacts(),
            limits=limits if limits is not None else ExportLimits(),
        )

    def service(
        self,
        definition: BaseExportDefinition,
        *,
        runner: RecordingExportRunner | None = None,
        limits: ExportLimits | None = None,
        print_exporter: BasePrintExporter | None = None,
        artifacts: ObjectStorageExportArtifactStore | None = None,
    ) -> ExportService:
        """构造 API 侧编排。"""
        effective = limits if limits is not None else ExportLimits()
        return ExportService(
            executor=self.executor(definition, print_exporter=print_exporter, limits=effective, artifacts=artifacts),
            runner_factory=_runner_factory(runner if runner is not None else RecordingExportRunner()),
            limits=effective,
        )

    def masker(self, *, plain: bool = False) -> BaseMasker:
        """构造掩码器（明文标志按参数固化）。"""
        return build_export_masker(get_settings(), plain)


class TestPrintOptionsAndMasker(_ExportCase):
    """渲染选项与掩码器。"""

    async def test_validate_print_options(self) -> None:
        """合法取值放行，非法纸张 / 方向报 `10001`。"""
        validate_print_options(paper="A4", orientation="portrait")

        with pytest.raises(ParamError):
            validate_print_options(paper="B5", orientation="portrait")
        with pytest.raises(ParamError):
            validate_print_options(paper="A4", orientation="sideways")

    async def test_masker_hides_phone_unless_plain(self) -> None:
        """默认按字段名内置策略脱敏；明文标志放行原值。"""
        masked = self.masker().mask("phone", "13800000000")
        plain = self.masker(plain=True).mask("phone", "13800000000")

        assert masked != "13800000000"
        assert plain == "13800000000"

    async def test_masker_reads_rule_options(self) -> None:
        """配置里的字段规则并入掩码器（`[masking].options.rules`）。"""
        configured = get_settings().model_copy(deep=True)
        configured.masking.options["rules"] = ConcurrentStableDict({"nickname": "name"})
        masker = build_export_masker(configured, False)

        masked = masker.mask("nickname", "张三")

        assert masked != "张三"


class TestExportPayload(_ExportCase):
    """导出意图与作业负载。"""

    async def test_roundtrip(self) -> None:
        """意图 → 作业负载 → 还原，关键字段保真。"""
        payload = ExportPayload(
            biz="recorded",
            kind=KIND_EXCEL,
            params=ConcurrentStableDict({"kw": "甲", "order": "asc"}),
            ids=ConcurrentStableList(["1", "2"]),
            plain=True,
            actor=9_000_000_000_000_000_001,
            tenant_code="demo",
            title="标题",
            watermark="水印",
        )

        restored = ExportPayload.from_job_payload(payload.to_job_payload())

        assert restored.biz == "recorded"
        assert restored.kind == KIND_EXCEL
        assert dict(restored.params) == {"kw": "甲", "order": "asc"}
        assert list(restored.ids) == ["1", "2"]
        assert restored.plain is True
        assert restored.tenant_code == "demo"
        assert restored.title == "标题"
        assert restored.watermark == "水印"

    async def test_from_payload_rejects_bad_input(self) -> None:
        """缺业务标识 / 类型非法都报 `10001`；其它脏值按容错口径归一。"""
        with pytest.raises(ParamError):
            ExportPayload.from_job_payload(ConcurrentStableDict({"kind": KIND_EXCEL}))
        with pytest.raises(ParamError):
            ExportPayload.from_job_payload(ConcurrentStableDict({"biz": "x", "kind": "csv"}))

        restored = ExportPayload.from_job_payload(
            ConcurrentStableDict(
                {
                    "biz": "x",
                    "kind": KIND_PDF,
                    "params": {"a": None},
                    "ids": "not-a-list",
                    "actor": "1",
                    "tenant_code": 0,
                    "title": None,
                    "paper": None,
                    "orientation": None,
                    "watermark": None,
                }
            )
        )

        assert dict(restored.params) == {"a": ""}
        assert list(restored.ids) == []
        assert restored.actor is None
        assert restored.tenant_code is None
        assert restored.title == ""
        assert restored.paper == "A4"


class TestExportExecutor(_ExportCase):
    """执行核心。"""

    async def test_definition_and_query(self) -> None:
        """未注册业务报 `50401`；排序方向非法报 `10001`。"""
        definition = RecordingExportDefinition()
        executor = self.executor(definition)

        with pytest.raises(ExportBizNotRegisteredError):
            executor.definition("ghost")

        query = executor.query_of(
            ExportPayload(
                biz="recorded",
                kind=KIND_EXCEL,
                params=ConcurrentStableDict({"kw": "甲", "order": "desc", "order_by": "name", "extra": "v"}),
                ids=ConcurrentStableList(["3"]),
            )
        )
        with pytest.raises(ParamError):
            executor.query_of(
                ExportPayload(biz="recorded", kind=KIND_EXCEL, params=ConcurrentStableDict({"order": "up"}))
            )

        assert query.keyword == "甲"
        assert query.order == "desc"
        assert query.order_by == "name"
        assert list(query.ids) == [3]
        assert dict(query.params) == {"extra": "v"}

    async def test_collect_masks_and_reports_progress(self) -> None:
        """分批取数、逐行脱敏并按批上报进度。"""
        definition = RecordingExportDefinition()
        executor = self.executor(definition)
        progress = ConcurrentStableList[tuple[int, int]]()
        query = executor.query_of(ExportPayload(biz="recorded", kind=KIND_EXCEL))

        async def report(done: int, total: int) -> None:
            progress.add((done, total))

        rows, total = await executor.collect(self.session, definition, query, masker=self.masker(), progress=report)

        assert total == 2
        assert len(rows) == 2
        assert rows[0]["phone"] != "13800000000"
        assert list(progress) == [(2, 2)]

    async def test_collect_rejects_row_limit(self) -> None:
        """`count` 超限与分批累计超限都报 `50404`。"""
        definition = RecordingExportDefinition(total=5)
        executor = self.executor(definition, limits=ExportLimits(max_rows=4))
        query = executor.query_of(ExportPayload(biz="recorded", kind=KIND_EXCEL))

        with pytest.raises(ExportRowLimitExceededError):
            await executor.collect(self.session, definition, query, masker=self.masker())

        crossing = RecordingExportDefinition(total=2, rows=_CROSSING_ROWS)
        crossing_executor = self.executor(crossing, limits=ExportLimits(max_rows=2))
        with pytest.raises(ExportRowLimitExceededError):
            await crossing_executor.collect(
                self.session,
                crossing,
                crossing_executor.query_of(ExportPayload(biz="recorded", kind=KIND_EXCEL)),
                masker=self.masker(),
            )

    async def test_collect_stops_on_empty_batch(self) -> None:
        """分批取数遇到空集即停（总数与实取行数不一致时不死循环）。"""
        definition = RecordingExportDefinition(total=5, rows=_ROWS, empty_after_first=True)
        executor = self.executor(definition)
        query = executor.query_of(ExportPayload(biz="recorded", kind=KIND_EXCEL))

        rows, total = await executor.collect(self.session, definition, query, masker=self.masker())

        assert total == 5
        assert len(rows) == 2
        assert len(list(definition.fetches)) == 2

    async def test_render_excel_and_file_name(self) -> None:
        """Excel 字节为合法 xlsx；文件名带定义标题与 xlsx 后缀。"""
        definition = RecordingExportDefinition()
        executor = self.executor(definition)

        data = await executor.render_excel(definition, ConcurrentStableList(_ROWS))

        assert data[:2] == b"PK"
        file_name = executor.excel_file_name(definition)
        assert file_name.startswith("测试导出_")
        assert file_name.endswith(".xlsx")

    async def test_render_list_pdf_uses_title_and_options(self) -> None:
        """列表 PDF 走打印出口（标题缺省取定义、水印截断、非法纸张前置拒绝）。"""
        printer = RecordingPrintExporter()
        definition = RecordingExportDefinition()
        executor = self.executor(definition, print_exporter=printer)
        payload = ExportPayload(
            biz="recorded", kind=KIND_PDF, title="", paper="A4", orientation="landscape", watermark="x" * 100
        )

        artifact = await executor.render_list_pdf(definition, payload, ConcurrentStableList(_ROWS))

        assert list(printer.calls) == [("测试导出", 2)]
        assert artifact.object_key == "exports/测试导出.pdf"
        assert artifact.expires_in == 60

        with pytest.raises(ParamError):
            executor.print_options(ExportPayload(biz="recorded", kind=KIND_PDF, paper="B5"))

    async def test_execute_and_store_excel_and_pdf(self) -> None:
        """作业体：Excel 落对象存储并取址；PDF 走打印出口。"""
        definition = RecordingExportDefinition()
        printer = RecordingPrintExporter()
        executor = self.executor(definition, print_exporter=printer)

        excel_artifact, excel_total = await executor.execute_and_store(
            self.session, ExportPayload(biz="recorded", kind=KIND_EXCEL), masker=self.masker()
        )
        pdf_artifact, pdf_total = await executor.execute_and_store(
            self.session,
            ExportPayload(biz="recorded", kind=KIND_PDF),
            masker=self.masker(),
        )

        assert excel_total == 2
        assert excel_artifact.object_key.endswith(".xlsx")
        assert excel_artifact.size > 0
        assert (self.workdir / excel_artifact.object_key).is_file()
        assert pdf_total == 2
        assert pdf_artifact.object_key == "exports/测试导出.pdf"

    async def test_presign_returns_local_uri(self) -> None:
        """状态端点复用：为既存产物重新取址（本地实现为 `file://`）。"""
        definition = RecordingExportDefinition()
        executor = self.executor(definition)
        artifact, _total = await executor.execute_and_store(
            self.session, ExportPayload(biz="recorded", kind=KIND_EXCEL), masker=self.masker()
        )

        presigned = await executor.presign(artifact.object_key)

        assert presigned.url.startswith("file://")
        assert presigned.expires_in > 0


class TestExportService(_ExportCase):
    """API 侧编排。"""

    async def test_export_excel_zero_rows_returns_empty(self) -> None:
        """0 行直接回空结果（不建作业、不落存储）。"""
        service = self.service(RecordingExportDefinition(total=0))
        outcome = await service.export_excel(
            payload=ExportPayload(biz="recorded", kind=KIND_EXCEL),
            uow=self.uow,
            masker=self.masker(),
            tenant_id=None,
        )

        assert outcome.empty is True
        assert outcome.async_mode is False
        assert outcome.job_id is None

    async def test_export_excel_sync_returns_bytes(self) -> None:
        """未超阈值：同步回 xlsx 字节与文件名。"""
        service = self.service(RecordingExportDefinition())
        outcome = await service.export_excel(
            payload=ExportPayload(biz="recorded", kind=KIND_EXCEL),
            uow=self.uow,
            masker=self.masker(),
            tenant_id=None,
        )
        await self.session.rollback()

        assert outcome.async_mode is False
        assert outcome.content is not None
        assert outcome.content[:2] == b"PK"
        assert outcome.total == 2

    async def test_export_excel_async_submits_job(self) -> None:
        """超阈值：提交异步作业并回作业标识（`max_attempts=1`、负载带总数）。"""
        runner = RecordingExportRunner()
        service = self.service(RecordingExportDefinition(), runner=runner, limits=ExportLimits(sync_max_rows=1))

        outcome = await service.export_excel(
            payload=ExportPayload(biz="recorded", kind=KIND_EXCEL),
            uow=self.uow,
            masker=self.masker(),
            tenant_id=None,
        )
        await self.session.rollback()

        assert outcome.async_mode is True
        assert outcome.job_id is not None
        assert list(runner.submissions)
        assert runner.submissions[0].max_attempts == 1
        assert runner.submissions[0].payload["total"] == 2

    async def test_export_pdf_sync_and_async(self) -> None:
        """PDF：未超份数同步回产物取址；超阈值转异步。"""
        printer = RecordingPrintExporter()
        service = self.service(RecordingExportDefinition(), print_exporter=printer)
        sync = await service.export_pdf(
            payload=ExportPayload(biz="recorded", kind=KIND_PDF),
            uow=self.uow,
            masker=self.masker(),
            tenant_id=None,
        )
        await self.session.rollback()

        async_service = self.service(
            RecordingExportDefinition(), print_exporter=printer, limits=ExportLimits(pdf_sync_max_docs=0)
        )
        accepted = await async_service.export_pdf(
            payload=ExportPayload(biz="recorded", kind=KIND_PDF),
            uow=self.uow,
            masker=self.masker(),
            tenant_id=None,
        )
        await self.session.rollback()

        assert sync.async_mode is False
        assert sync.artifact is not None
        assert sync.artifact.object_key == "exports/测试导出.pdf"
        assert accepted.async_mode is True

    async def test_status_reports_artifact_and_degrades(self) -> None:
        """状态查询：不存在 `50402`；有产物重新取址；取址失败降级为空取址。"""
        definition = RecordingExportDefinition()
        executor = self.executor(definition)
        artifact, _total = await executor.execute_and_store(
            self.session, ExportPayload(biz="recorded", kind=KIND_EXCEL), masker=self.masker()
        )
        job = await self._seed_export_job(result=artifact.to_result())
        service = self.service(definition)

        status = await service.status(job_id=int(job.id), uow=self.uow)
        await self.session.rollback()

        broken = await self._seed_export_job(result=ConcurrentStableDict({"object_key": "exports/missing.xlsx"}))
        broken_id = int(broken.id)
        failing = self.service(definition, artifacts=FailingArtifactStore(LocalObjectStorage(root=self.workdir)))

        assert status["status"] == JOB_STATUS_SUCCEEDED
        assert status["kind"] == KIND_EXCEL
        stored = cast("ExportArtifactData", status["artifact"])
        assert stored.url is not None

        degraded = await failing.status(job_id=broken_id, uow=self.uow)
        await self.session.rollback()
        degraded_artifact = cast("ExportArtifactData", degraded["artifact"])

        assert degraded_artifact.url is None
        assert degraded_artifact.expires_in == 0

    async def test_status_rejects_unknown_job(self) -> None:
        """作业主键不存在报 `50402`（独立用例：抛错后会话已不可复用）。"""
        service = self.service(RecordingExportDefinition())

        with pytest.raises(ExportJobNotFoundError):
            await service.status(job_id=9_000_000_000_000_000_077, uow=self.uow)
        await self.session.rollback()

    async def test_status_without_result_has_no_artifact(self) -> None:
        """作业结果为空 / 无产物 key 时 artifact 为 None。"""
        definition = RecordingExportDefinition()
        empty = await self._seed_export_job(result=None)
        keyless = await self._seed_export_job(result=ConcurrentStableDict({"object_key": ""}))
        empty_id = int(empty.id)
        keyless_id = int(keyless.id)
        service = self.service(definition)

        status = await service.status(job_id=empty_id, uow=self.uow)
        await self.session.rollback()
        status_keyless = await service.status(job_id=keyless_id, uow=self.uow)
        await self.session.rollback()

        assert status["artifact"] is None
        assert status["message"] is None
        assert status_keyless["artifact"] is None

    async def test_export_rejects_rows_over_limit(self) -> None:
        """单次导出行数超上限直接 `50404`（不生成产物、不建作业）。"""
        service = self.service(RecordingExportDefinition(total=2), limits=ExportLimits(max_rows=0))

        with pytest.raises(ExportRowLimitExceededError):
            await service.export_excel(
                payload=ExportPayload(biz="recorded", kind=KIND_EXCEL),
                uow=self.uow,
                masker=self.masker(),
                tenant_id=None,
            )
        await self.session.rollback()

    async def test_status_ignores_foreign_job_type(self) -> None:
        """非导出类型的作业视为不存在（`50402`）。"""
        other = await self._seed_export_job(result=None, job_type="platform.import.execute")
        service = self.service(RecordingExportDefinition())

        with pytest.raises(ExportJobNotFoundError):
            await service.status(job_id=int(other.id), uow=self.uow)
        await self.session.rollback()

    async def _seed_export_job(
        self,
        *,
        result: ConcurrentStableDict[str, object] | None,
        job_type: str = "platform.export.execute",
    ) -> SysJob:
        """造一条导出作业（结果 JSON 由用例给定）。"""
        row = SysJob(
            job_type=job_type,
            service_key="platform",
            domain_key="import_export",
            status=JOB_STATUS_SUCCEEDED,
            payload=json.dumps(
                {"biz": "recorded", "kind": KIND_EXCEL, "params": {}, "ids": [], "plain": False, "actor": None},
                ensure_ascii=False,
            ),
            result=None if result is None else json.dumps(dict(result), ensure_ascii=False),
            progress_done=2,
            progress_total=2,
            finished_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1),
        )
        self.session.add(row)
        await self.session.commit()
        return row


class TestHelpers(_ExportCase):
    """公开助手与纯函数。"""

    async def test_as_int(self) -> None:
        """布尔按 0/1、数字直取、数字串解析、其余回落默认。"""
        assert as_int(True) == 1
        assert as_int(7) == 7
        assert as_int("12") == 12
        assert as_int("x", 5) == 5
        assert as_int(None, 3) == 3

    async def test_cleanup_targets(self) -> None:
        """从作业结果取产物 key（空 / 非法 / 缺键都为空）。"""
        assert cleanup_targets(None) is None
        assert cleanup_targets("{bad") is None
        assert cleanup_targets('{"file_name": "a"}') is None
        assert cleanup_targets('{"object_key": "exports/a.xlsx"}') == "exports/a.xlsx"

    async def test_failed_job_status_carries_message(self) -> None:
        """失败作业的状态回带错误摘要（前端直接展示）。"""
        job = await self._seed_failed_job()
        service = self.service(RecordingExportDefinition())

        status = await service.status(job_id=int(job.id), uow=self.uow)
        await self.session.rollback()

        assert status["status"] == JOB_STATUS_FAILED
        assert status["message"] == "取数失败"

    async def _seed_failed_job(self) -> SysJob:
        """造一条失败导出作业。"""
        row = SysJob(
            job_type="platform.export.execute",
            service_key="platform",
            domain_key="import_export",
            status=JOB_STATUS_FAILED,
            payload=json.dumps({"biz": "recorded", "kind": KIND_EXCEL}),
            error="取数失败",
        )
        self.session.add(row)
        await self.session.commit()
        return row
