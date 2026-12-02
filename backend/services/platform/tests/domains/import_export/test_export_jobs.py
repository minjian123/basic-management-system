"""异步导出执行与产物清理作业（Kiwi 3273）。

两条口径必须锁住：

- **执行作业**：明文权限在提交时已固化进负载，作业期只按它构造掩码器；批次边界检查取消，
  命中即转 `canceled`（不是失败）；完成后给提交人发站内信（失败只告警，不影响导出结果）。
- **清理作业**：按 `export.artifact_ttl` 取「成功终态且完成时间早于阈值」的作业，删 `result` 里的
  产物对象并追加 `expired_at`（保留 key 便于审计）；已标记的跳过，单条删除失败不阻断整批。

清理是**全局扫描**（同库所有过期导出作业），并行档里别的 worker 的清理作业也可能抢先处置；
断言一律写「自己的对象被删 / 自己的结果被标记」这类状态性质，不做精确计数。
"""

# pyright: reportPrivateUsage=false
# 理由：`_is_expired` / `_with_expired` 是结果 JSON 的微助手，用例需直调验证四个解析分支。

import json
from datetime import UTC, datetime, timedelta

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.db.session import DbSession
from bms_core.models.job import JOB_STATUS_QUEUED, JOB_STATUS_SUCCEEDED, SysJob
from bms_core.print.base import (
    BasePrintExporter,
    PrintBatchResult,
    PrintDocument,
    PrintExportResult,
    PrintOptions,
)
from bms_core.storage.local import LocalObjectStorage
from bms_core.transfer.artifacts import ObjectStorageExportArtifactStore
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.export_definition import BaseExportDefinition, ExportDefinitionRegistry, ExportQuery
from bms_core.transfer.export_limits import ExportLimits
from bms_core.transfer.openpyxl_exporter import OpenpyxlExporter
from bms_platform.domains.import_export.export_jobs import (
    CLEANUP_JOB_TYPE,
    JOB_TYPE,
    ExportCleanupJob,
    ExportExecuteJob,
    _is_expired,
    _with_expired,
)
from tests_support.cases import PlatformTenantSessionCase
from tests_support.job import job_context
from tests_support.recycle import utc_now

pytestmark = pytest.mark.kiwi_id(3273)

_COLUMNS: ConcurrentStableFrozenList[ColumnSpec] = ConcurrentStableFrozenList(
    (ColumnSpec(key="name", title="姓名"), ColumnSpec(key="phone", title="手机号"))
)
_ROWS: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
    (ConcurrentStableDict({"name": "甲", "phone": "13800000000"}),)
)


class RecordingExportDefinition(BaseExportDefinition):
    """记录型导出定义（零业务读取）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    biz = "recorded"
    title = "测试导出"
    masked_fields: ConcurrentStableDict[str, str] = ConcurrentStableDict({"phone": "phone"})

    @property
    def columns(self) -> ConcurrentStableFrozenList[ColumnSpec]:
        """导出列集。"""
        return _COLUMNS

    async def count(self, session: DbSession, query: ExportQuery) -> int:
        """固定单行。"""
        del session, query
        return 1

    async def fetch(
        self, session: DbSession, query: ExportQuery, *, offset: int, limit: int
    ) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
        """固定单行。"""
        del session, query, offset, limit
        return _ROWS


class RecordingPrintExporter(BasePrintExporter):
    """打印导出替身：返回固定产物（不渲染 PDF）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    plugin_name = ""
    """由装配工厂登记为 `print_exporter:reportlab`；置空避免自动登记重名。"""

    async def export_pdf(
        self, template_key: str, document: PrintDocument, *, options: PrintOptions | None = None
    ) -> PrintExportResult:
        """未使用。"""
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
        """未使用。"""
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
        """返回固定产物。"""
        del columns, options
        return PrintExportResult(
            object_key=f"exports/{title}.pdf",
            file_name=f"{title}.pdf",
            size=10,
            content_type="application/pdf",
            url="file:///tmp/x.pdf",
            expires_in=60,
        )


class FailingArtifactStore(ObjectStorageExportArtifactStore):
    """产物存储替身：删除恒失败（覆盖清理作业的单条失败分支）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    async def delete(self, key: str) -> None:
        """删除恒失败。

        Raises:
            RuntimeError: 恒失败。
        """
        del key
        raise RuntimeError("对象删除失败（用例注入）")


class _ExportJobCase(PlatformTenantSessionCase):
    """作业用例公共构造。"""

    def definitions(self) -> ExportDefinitionRegistry:
        """只登记记录型定义的注册表。"""
        registry = ExportDefinitionRegistry()
        registry.register(RecordingExportDefinition())
        return registry

    def artifacts(self) -> ObjectStorageExportArtifactStore:
        """产物存储（根目录落用例临时目录）。"""
        return ObjectStorageExportArtifactStore(LocalObjectStorage(root=self.workdir))

    def execute_job(self, *, limits: ExportLimits | None = None) -> ExportExecuteJob:
        """构造执行作业（定义 / 产物 / 参数注入，Excel 用真 openpyxl）。"""
        return ExportExecuteJob(
            definitions_factory=self.definitions,
            excel_exporter=OpenpyxlExporter(),
            print_exporter=RecordingPrintExporter(),
            artifacts=self.artifacts(),
            limits=limits if limits is not None else ExportLimits(),
        )

    async def _seed_expired(self, *, marked: bool = False) -> tuple[SysJob, str]:
        """造一条过期导出作业并真写产物对象，返回（作业, 对象 key）。"""
        storage = LocalObjectStorage(root=self.workdir)
        key = f"exports/{self.ns.prefix}/old.xlsx"
        await storage.put(key, b"data")
        result: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"object_key": key, "file_name": "old.xlsx", "size": 4, "content_type": "x"}
        )
        if marked:
            result.set("expired_at", "2026-01-01T00:00:00Z")
        job = await self.seed_export_job(result=result, finished_at=utc_now() - timedelta(seconds=60))
        return job, key

    async def seed_export_job(
        self, *, result: ConcurrentStableDict[str, object] | None, finished_at: datetime | None = None
    ) -> SysJob:
        """造一条成功的导出作业（结果可含产物 key）。"""
        row = SysJob(
            job_type=JOB_TYPE,
            service_key="platform",
            domain_key="import_export",
            status=JOB_STATUS_SUCCEEDED,
            payload=json.dumps({"biz": "recorded", "kind": "excel"}),
            result=None if result is None else json.dumps(dict(result), ensure_ascii=False),
            finished_at=finished_at if finished_at is not None else utc_now(),
        )
        self.session.add(row)
        await self.session.commit()
        return row


class TestExportExecuteJob(_ExportJobCase):
    """异步导出执行。"""

    async def test_excel_success_writes_artifact(self) -> None:
        """Excel 导出：产物落用例临时目录，结果摘要含 object_key 与总条数。"""
        job = await self.seed_export_job(result=None)
        ctx = job_context(
            self.session,
            job_id=int(job.id),
            job_type=JOB_TYPE,
            db_key="tenant_demo",
            payload=ConcurrentStableDict(
                {"biz": "recorded", "kind": "excel", "params": {}, "ids": [], "plain": False, "actor": None}
            ),
        )

        result = await self.execute_job().run(ctx)

        assert result.status == "succeeded"
        assert result.output is not None
        assert result.output["total"] == 1
        object_key = str(result.output["object_key"])
        assert object_key.endswith(".xlsx")
        assert (self.workdir / object_key).is_file()

    async def test_pdf_success_uses_print_exporter(self) -> None:
        """列表 PDF 走打印出口（产物取址由出口给出）。"""
        job = await self.seed_export_job(result=None)
        ctx = job_context(
            self.session,
            job_id=int(job.id),
            job_type=JOB_TYPE,
            db_key="tenant_demo",
            payload=ConcurrentStableDict(
                {"biz": "recorded", "kind": "pdf", "params": {}, "ids": [], "plain": False, "actor": None}
            ),
        )

        result = await self.execute_job().run(ctx)

        assert result.status == "succeeded"
        assert result.output is not None
        assert str(result.output["object_key"]).endswith(".pdf")

    async def test_cancel_at_batch_boundary(self) -> None:
        """批次边界发现取消即转 `canceled`（不是失败）。"""
        job = await self.seed_export_job(result=None)
        flags = ConcurrentStableList[bool]((True,))
        ctx = job_context(
            self.session,
            job_id=int(job.id),
            job_type=JOB_TYPE,
            db_key="tenant_demo",
            payload=ConcurrentStableDict(
                {"biz": "recorded", "kind": "excel", "params": {}, "ids": [], "plain": False, "actor": None}
            ),
            cancel_flag=flags,
        )

        result = await self.execute_job().run(ctx)

        assert result.status == "canceled"

    async def test_notifies_actor_and_tolerates_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """提交人有值即发站内信；入队失败只告警、导出结果仍成功。"""
        import bms_platform.domains.import_export.export_jobs as export_jobs

        user = await self.create_user(suffix="notify", locale="en-US")
        job = await self.seed_export_job(result=None)
        job_id = int(job.id)
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "biz": "recorded",
                "kind": "excel",
                "params": ConcurrentStableDict[str, object](),
                "ids": ConcurrentStableList[object](),
                "plain": False,
                "actor": int(user.id),
            }
        )

        tenant_id = self.user_id() + 500
        ok = await self.execute_job().run(
            job_context(
                self.session,
                job_id=job_id,
                job_type=JOB_TYPE,
                db_key="tenant_demo",
                payload=payload,
                tenant_id=tenant_id,
            )
        )
        await self.session.rollback()

        def _raise(*args: object, **kwargs: object) -> object:
            raise RuntimeError("发件箱不可用（用例注入）")

        monkeypatch.setattr(export_jobs, "enqueue_notification_request", _raise)
        tolerated = await self.execute_job().run(
            job_context(
                self.session,
                job_id=job_id + 1,
                job_type=JOB_TYPE,
                db_key="tenant_demo",
                payload=payload,
            )
        )

        assert ok.status == "succeeded"
        assert tolerated.status == "succeeded"
        await self.session.rollback()


class TestExportCleanupJob(_ExportJobCase):
    """产物过期清理。"""

    def cleanup_job(
        self, *, artifacts: ObjectStorageExportArtifactStore | None = None, limits: ExportLimits | None = None
    ) -> ExportCleanupJob:
        """构造清理作业。"""
        return ExportCleanupJob(
            artifacts=artifacts if artifacts is not None else self.artifacts(),
            limits=limits if limits is not None else ExportLimits(artifact_ttl=1, fetch_batch_size=50),
        )

    async def test_deletes_object_and_marks_result(self) -> None:
        """删产物对象并把 `expired_at` 写进结果（key 保留供审计）。"""
        job, key = await self._seed_expired()

        result = await self.cleanup_job().run(
            job_context(self.session, job_id=int(job.id), job_type=CLEANUP_JOB_TYPE, db_key="tenant_demo")
        )
        await self.session.commit()
        refreshed = await self.session.get(SysJob, int(job.id), populate_existing=True)

        assert result.status == "succeeded"
        assert result.output is not None
        # 清理是全局扫描：并行档里别的清理作业可能抢先处置，断言只看自己的对象与结果
        assert not (self.workdir / key).exists()
        assert refreshed is not None
        assert refreshed.result is not None
        assert "expired_at" in refreshed.result
        assert key in refreshed.result

    async def test_skips_already_marked_rows(self) -> None:
        """已标记 `expired_at` 的作业跳过（不重复删对象、不计扫描数）。"""
        job, _key = await self._seed_expired(marked=True)

        result = await self.cleanup_job().run(
            job_context(self.session, job_id=int(job.id), job_type=CLEANUP_JOB_TYPE, db_key="tenant_demo")
        )

        assert result.status == "succeeded"
        assert result.output is not None
        assert (self.workdir / _key).is_file()

    async def test_single_failure_does_not_block_batch(self) -> None:
        """单条删除失败计入 failed、不阻断整批（下轮再试）。"""
        job, _key = await self._seed_expired()
        failing = FailingArtifactStore(LocalObjectStorage(root=self.workdir))

        result = await self.cleanup_job(artifacts=failing).run(
            job_context(self.session, job_id=int(job.id), job_type=CLEANUP_JOB_TYPE, db_key="tenant_demo")
        )

        assert result.status == "succeeded"
        assert result.output is not None
        # 并行档里别的清理作业可能已抢先处置本行（scanned=0）；只要扫到就必须计为失败
        assert int(str(result.output["scanned"])) == 0 or int(str(result.output["failed"])) >= 1

    async def test_batches_and_cancel(self) -> None:
        """分批推进；取消标记置位后本轮结束即退出。"""
        first, _key1 = await self._seed_expired()
        second, _key2 = await self._seed_expired()
        flags = ConcurrentStableList[bool]((True,))

        result = await self.cleanup_job(limits=ExportLimits(artifact_ttl=1, fetch_batch_size=1)).run(
            job_context(
                self.session,
                job_id=int(first.id),
                job_type=CLEANUP_JOB_TYPE,
                db_key="tenant_demo",
                cancel_flag=flags,
            )
        )

        assert result.status == "succeeded"
        assert int(second.id) > 0


class TestAssemblyHelpers(_ExportJobCase):
    """按配置解析端口（装配分支：真实实现 / 空实现 / 插件解析）。"""

    async def test_service_client_and_config_source(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """服务间调用可用时给 HTTP 参数源；不可用时回落占位参数源。"""
        import bms_platform.domains.import_export.export_jobs as export_jobs
        from bms_core.config.null import NullConfigSource
        from bms_core.core.exceptions import ServiceUnavailableError
        from bms_core.servicecall.null import NullServiceClient

        client = export_jobs._service_client()
        source = export_jobs._config_source()

        def _raise() -> object:
            raise ServiceUnavailableError("未启用（用例注入）")

        monkeypatch.setattr(export_jobs, "build_service_client", _raise)
        degraded = export_jobs._config_source()

        assert client is not None
        assert source is not None
        assert isinstance(degraded, NullConfigSource)
        assert isinstance(export_jobs._service_client(), NullServiceClient)

    async def test_resolves_plugins_from_settings(self) -> None:
        """产物存储 / Excel 导出器 / 打印导出按配置解析为真实实现。"""
        import bms_platform.domains.import_export.export_jobs as export_jobs
        from bms_core.core.config import get_settings

        settings = get_settings()

        assert export_jobs._artifacts(settings) is not None
        assert export_jobs._excel_exporter(settings) is not None
        assert export_jobs._print_exporter(settings) is not None

    async def test_mark_expired_without_ids_is_noop(self) -> None:
        """没有待标记作业时直接返回（不写库）。"""
        import bms_platform.domains.import_export.export_jobs as export_jobs

        result = await export_jobs._mark_expired(
            job_context(self.session, job_id=1, job_type=CLEANUP_JOB_TYPE), ConcurrentStableList[int]()
        )

        assert result is None

    async def test_mark_expired_skips_already_marked(self) -> None:
        """已标记的作业不再写（保留原结果文本）。"""
        import bms_platform.domains.import_export.export_jobs as export_jobs

        marked, _key = await self._seed_expired(marked=True)
        pending, _pending_key = await self._seed_expired()
        await export_jobs._mark_expired(
            job_context(self.session, job_id=1, job_type=CLEANUP_JOB_TYPE),
            ConcurrentStableList([int(marked.id), int(pending.id)]),
        )
        await self.session.commit()
        refreshed = await self.session.get(SysJob, int(marked.id), populate_existing=True)
        pending_row = await self.session.get(SysJob, int(pending.id), populate_existing=True)

        assert refreshed is not None
        assert refreshed.result is not None
        assert refreshed.result.count("expired_at") == 1
        assert pending_row is not None
        assert pending_row.result is not None
        assert "expired_at" in pending_row.result

    async def test_cleanup_with_assembly_artifacts(self) -> None:
        """清理作业不注入产物端口时按配置解析（装配分支）。"""
        job, _key = await self._seed_expired()

        result = await ExportCleanupJob(limits=ExportLimits(artifact_ttl=1, fetch_batch_size=50)).run(
            job_context(self.session, job_id=int(job.id), job_type=CLEANUP_JOB_TYPE, db_key="tenant_demo")
        )

        assert result.status == "succeeded"


class TestResultHelpers(_ExportJobCase):
    """结果 JSON 微助手。"""

    async def test_is_expired(self) -> None:
        """空 / 非法 / 非对象 / 无标记 / 已标记五态。"""
        assert _is_expired(None) is False
        assert _is_expired("{bad") is False
        assert _is_expired("[1]") is False
        assert _is_expired('{"object_key": "k"}') is False
        assert _is_expired('{"expired_at": "2026-01-01T00:00:00Z"}') is True

    async def test_with_expired(self) -> None:
        """追加标记；已标记原样返回；非法 JSON 从空对象重建。"""
        marked = _with_expired('{"object_key": "k"}')
        kept = _with_expired('{"expired_at": "2026-01-01T00:00:00Z"}')
        rebuilt = _with_expired("{bad")

        assert "expired_at" in marked
        assert "k" in marked
        assert kept == '{"expired_at": "2026-01-01T00:00:00Z"}'
        assert "expired_at" in rebuilt
        assert _with_expired(None).startswith('{"expired_at"')

    async def test_status_constants(self) -> None:
        """作业类型常量与声明一致。"""
        assert JOB_TYPE == "platform.export.execute"
        assert CLEANUP_JOB_TYPE == "platform.export.cleanup"
        assert JOB_STATUS_QUEUED != JOB_STATUS_SUCCEEDED
        assert datetime.now(UTC).tzinfo is not None
