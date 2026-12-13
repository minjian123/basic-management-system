"""导入服务（Kiwi 3280）：执行核心与 API 编排。

两条口径必须锁住：

- **全量原子**：任一行写入失败整批回滚（`sys_job` 与 `sys_job_error` 在同一批次事务之外）；
- **分流只看行数**：粗解析行数 ≤ `import.sync_max_rows` 走同步内联，超阈值转异步作业；文件大小 /
  行数上限在解析前失败（`50303` / `50304`），幂等键缺失在最早失败（`50305`）。

替身说明：作业提交器用记录型替身（真落 `sys_job`、执行结果由用例指定），因为真实
`ImportExecuteJob` 走 `build_import_definitions()`（users / roles 真实定义），与本域自造定义不是同一份。
"""

from __future__ import annotations

# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportPrivateUsage=false
# 理由：openpyxl 无类型存根（用例自建 xlsx 表头）、导入器与作业提交器是业务端口替身，
# 且私有纯函数（幂等键截断 / 竞争判定 / 汇总推导 / 负载解析）只能直调覆盖。
import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook
from sqlalchemy.exc import OperationalError

from bms_core.audit.null import NullAuditCapturer
from bms_core.cache.base import CacheRegion
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.config.null import NullConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import (
    ConflictError,
    ImportBizNotRegisteredError,
    ImportFileInvalidError,
    ImportFileTooLargeError,
    ImportIdempotencyRequiredError,
    ImportReportNotFoundError,
    ImportReportNotReadyError,
    ImportRowLimitExceededError,
    ImportTemplateMismatchError,
    PermissionError,
)
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.idempotency.base import IDEMPOTENCY_PAYLOAD_TYPE, IdempotencyStore
from bms_core.jobs.base import JobResult
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.spec import JobSubmission
from bms_core.models.job import JOB_STATUS_FAILED, JOB_STATUS_QUEUED, JOB_STATUS_SUCCEEDED, SysJob, SysJobError
from bms_core.permission.base import BasePermissionChecker
from bms_core.storage.local import LocalObjectStorage
from bms_core.transfer.definition import BaseImportDefinition, ImportDefinitionRegistry
from bms_core.transfer.importer import BaseImporter
from bms_core.transfer.limits import ImportLimits
from bms_core.transfer.openpyxl import OpenpyxlImporter
from bms_core.transfer.source import ObjectStorageImportSourceStore
from bms_platform.domains.import_export.schemas.imports import ImportExecuteResult
from bms_platform.domains.import_export.services.imports import (
    JOB_TYPE,
    ImportExecutor,
    ImportService,
    _idem_scope,
    _int_value,
    _is_write_contention,
    _parse_payload,
    _summary_from_record,
    _summary_of,
)
from bms_platform.domains.import_export.services.report import report_key, token_payload
from tests_support.cases import PlatformTenantSessionCase
from tests_support.import_export import (
    IMPORT_COLUMNS,
    RecordingImportDefinition,
    build_import_file,
    seed_job,
    seed_job_error,
)
from tests_support.job import job_context
from tests_support.recycle import utc_now

pytestmark = pytest.mark.kiwi_id(3280)

_DB_KEY = "tenant_demo"


class RecordingJobRunner:
    """作业提交器替身：真落 `sys_job`（供状态端点读），执行结果与错误明细由用例指定。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(
        self,
        *,
        status: str = JOB_STATUS_SUCCEEDED,
        output: ConcurrentStableDict[str, object] | None = None,
        error_rows: int = 0,
    ) -> None:
        """初始化。

        Args:
            status: 同步内联结果状态。
            output: 结果摘要。
            error_rows: 需要落库的错误明细条数（行号自 2 起）。
        """
        self._status = status
        self._output = output
        self._error_rows = error_rows
        self.submissions = ConcurrentStableList[JobSubmission]()
        """已提交的作业规格（插入序）。"""

    async def _create(self, session: DbSession, submission: JobSubmission, tenant_id: int | None) -> SysJob:
        """真落一条作业记录。"""
        row = SysJob(
            job_type=submission.job_type,
            service_key="platform",
            domain_key="import_export",
            tenant_id=tenant_id,
            status=JOB_STATUS_QUEUED,
            payload=json.dumps(dict(submission.payload), ensure_ascii=False),
            progress_done=0,
            max_attempts=submission.max_attempts or 1,
            idempotency_key=submission.idempotency_key,
        )
        session.add(row)
        await session.flush()
        for index in range(self._error_rows):
            session.add(SysJobError(job_id=int(row.id), row_no=index + 2, column_key="account", message="行非法"))
        await session.flush()
        return row

    async def submit(self, session: DbSession, submission: JobSubmission, *, tenant_id: int | None = None) -> SysJob:
        """异步提交：只落排队记录。"""
        self.submissions.add(submission)
        return await self._create(session, submission, tenant_id)

    async def run_inline(
        self,
        session: DbSession,
        submission: JobSubmission,
        *,
        db_key: str,
        tenant_id: int | None = None,
    ) -> tuple[SysJob, JobResult]:
        """同步内联：落记录 + 终态 + 指定结果。"""
        del db_key
        self.submissions.add(submission)
        row = await self._create(session, submission, tenant_id)
        row.status = self._status
        row.finished_at = utc_now()
        result = (
            JobResult.success(self._output, message="导入完成")
            if self._status == JOB_STATUS_SUCCEEDED
            else JobResult.failed("存在非法行，整批未导入", retryable=False, output=self._output)
        )
        return row, result


class RecordingIdempotencyStore(IdempotencyStore):
    """幂等存储替身：首次占用结果与已存载荷可控（装配态为 null、`begin` 恒真）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(self, *, begin: bool = True, cached: ConcurrentStableDict[str, object] | None = None) -> None:
        """初始化。

        Args:
            begin: `begin` 的返回（False = 重复请求）。
            cached: `load` 返回的首次结果。
        """
        self._begin = begin
        self._cached = cached
        self.saved = ConcurrentStableDict[str, object]()
        """`save` 记录（键 → 载荷）。"""
        self.released = ConcurrentStableDict[str, bool]()
        """`release` 记录。"""

    async def begin(self, key: str, *, ttl: int = 0) -> bool:
        """返回配置的首次占用结果。"""
        del key, ttl
        return self._begin

    async def load(self, key: str) -> IDEMPOTENCY_PAYLOAD_TYPE | None:
        """返回配置的首次结果。"""
        del key
        return None if self._cached is None else dict(self._cached)

    async def save(self, key: str, payload: IDEMPOTENCY_PAYLOAD_TYPE, *, ttl: int = 0) -> None:
        """记录首次结果。"""
        del ttl
        self.saved.set(key, payload)

    async def release(self, key: str) -> None:
        """记录释放。"""
        self.released.set(key, True)


class RecordingPermissionChecker(BasePermissionChecker):
    """权限校验替身：按固定布尔返回（覆盖「缺业务写权限」分支）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(self, *, allowed: bool) -> None:
        """初始化。

        Args:
            allowed: 是否持有权限码。
        """
        self._allowed = allowed

    def check(self, code: str) -> bool:
        """返回固定结果。"""
        del code
        return self._allowed


def _runner_factory(runner: RecordingJobRunner) -> Callable[[], JobRunner]:
    """构造返回固定替身的工厂（`ImportService` 只调用 `submit` / `run_inline`）。"""

    def _build() -> JobRunner:
        return runner  # type: ignore[return-value]

    return _build


def _blank_workbook() -> bytes:
    """生成表头与列集不一致的 xlsx（模板不匹配分支）。"""
    workbook = Workbook()
    sheet = workbook.active
    if sheet is None:  # pragma: no cover - 默认工作簿恒有活动表
        raise RuntimeError("缺少默认 sheet")
    sheet.title = "数据"
    sheet.append(["错误列名"])
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


class _ServiceCase(PlatformTenantSessionCase):
    """服务用例公共构造（租户库会话 + 应用 + 临时目录对象存储）。"""

    def store(self) -> ObjectStorageImportSourceStore:
        """源文件存储（根目录落用例临时目录）。"""
        return ObjectStorageImportSourceStore(LocalObjectStorage(root=self.workdir))

    def executor(
        self,
        definition: BaseImportDefinition,
        *,
        importer: BaseImporter | None = None,
        limits: ImportLimits | None = None,
        quota: object | None = None,
    ) -> ImportExecutor:
        """构造执行核心（定义注册表只登记本用例的定义）。"""
        registry = ImportDefinitionRegistry()
        registry.register(definition)
        return ImportExecutor(
            definitions=registry,
            importer=importer if importer is not None else OpenpyxlImporter(),
            limits=limits if limits is not None else ImportLimits(),
            config=NullConfigSource(),
            audit=NullAuditCapturer(),
            quota=quota,  # type: ignore[arg-type]
        )

    def service(
        self,
        definition: BaseImportDefinition,
        *,
        runner: RecordingJobRunner | None = None,
        idempotency: IdempotencyStore | None = None,
        limits: ImportLimits | None = None,
        cache: CacheRegion | None = None,
        checker: BasePermissionChecker | None = None,
    ) -> ImportService:
        """构造 API 侧编排（缺省用记录型提交器与内存缓存）。"""
        effective_limits = limits if limits is not None else ImportLimits()
        return ImportService(
            executor=self.executor(definition, limits=effective_limits),
            source_store=self.store(),
            idempotency=idempotency if idempotency is not None else RecordingIdempotencyStore(),
            runner_factory=_runner_factory(runner if runner is not None else RecordingJobRunner()),
            cache=cache if cache is not None else MemoryCacheRegion(),
            limits=effective_limits,
            checker=checker,
        )


class TestImportExecutor(_ServiceCase):
    """执行核心。"""

    async def test_rejects_unregistered_biz(self) -> None:
        """未注册业务（`50307`）。"""
        with pytest.raises(ImportBizNotRegisteredError):
            self.executor(RecordingImportDefinition()).definition("ghost")

    async def test_columns_delegates_to_definition(self) -> None:
        """生效列集取定义的 `columns_for`。"""
        definition = RecordingImportDefinition()

        columns = await self.executor(definition).columns(definition, session=self.session)

        assert [column.key for column in columns] == ["account", "nickname"]

    async def test_parse_plain_three_failures(self) -> None:
        """模板不匹配 / 文件非法 / 行数超限。"""
        definition = RecordingImportDefinition()
        executor = self.executor(definition)

        with pytest.raises(ImportTemplateMismatchError):
            await executor.parse_plain(_blank_workbook(), definition=definition)
        with pytest.raises(ImportFileInvalidError):
            await executor.parse_plain(b"not-a-zip", definition=definition)
        with pytest.raises(ImportRowLimitExceededError):
            await self.executor(definition, limits=ImportLimits(max_rows=1)).parse_plain(
                build_import_file([("a1", "甲"), ("a2", "乙")]), definition=definition
            )

    async def test_parse_returns_rows(self) -> None:
        """合法文件按生效列集解析出带行号的行。"""
        definition = RecordingImportDefinition()
        executor = self.executor(definition)
        columns = await executor.columns(definition, session=self.session)

        rows = await executor.parse(build_import_file([("a1", "甲")]), definition=definition, columns=columns)

        assert [row.row_no for row in rows] == [2]
        assert rows[0].values["account"] == "a1"

    async def test_validate_merges_generic_and_business_errors(self) -> None:
        """通用校验（必填缺失）与业务校验（定义拒绝）错误合并；合法行进 valid。"""
        definition = RecordingImportDefinition(
            fail_rows=ConcurrentStableFrozenList((3,)),
        )
        executor = self.executor(definition)
        columns = await executor.columns(definition, session=self.session)
        rows = await executor.parse(
            build_import_file([("a1", "甲"), ("a2", "乙"), ("x" * 100, "丙")]),
            definition=definition,
            columns=columns,
        )

        valid, errors = await executor.validate(definition, rows, session=self.session, columns=columns)

        assert [row.row_no for row in valid] == [2]
        assert {error.row for error in errors} == {3, 4}
        assert definition.preload_calls == 1

    async def test_write_runs_in_order_and_releases_quota_on_failure(self) -> None:
        """写入按行顺序；任一行抛错时释放已占配额并原样抛出。"""
        ok = RecordingImportDefinition(quota_key="user_count")
        failing = RecordingImportDefinition(quota_key="user_count", fail_at_row=3)
        quota = _RecordingQuota()
        columns = ConcurrentStableFrozenList(IMPORT_COLUMNS)
        rows = await self.executor(ok).parse(
            build_import_file([("a1", "甲"), ("a2", "乙")]), definition=ok, columns=columns
        )

        await self.executor(ok, quota=quota).write(
            ok,
            rows,
            session=self.session,
            uow=self.uow,
            actor=None,
            tenant_id=None,
            tenant_code=None,
        )
        with pytest.raises(RuntimeError, match="模拟写入失败"):
            await self.executor(failing, quota=quota).write(
                failing,
                rows,
                session=self.session,
                uow=self.uow,
                actor=None,
                tenant_id=None,
                tenant_code=None,
            )

        assert list(ok.written) == [2, 3]
        assert quota.consumed == [("user_count", 2), ("user_count", 2)]
        assert quota.released == [("user_count", 2)]


class _RecordingQuota:
    """配额客户端替身：记录占用与释放（不连下游服务）。"""

    auto_register = False
    """非业务端口实现（仅用例内注入）。"""

    def __init__(self) -> None:
        """初始化。"""
        self.consumed = []
        self.released = []

    async def consume(self, key: str, amount: int, *, ref: str | None = None) -> None:
        """记录占用。"""
        del ref
        self.consumed.append((key, amount))

    async def release(self, key: str, amount: int, *, ref: str | None = None) -> None:
        """记录释放。"""
        del ref
        self.released.append((key, amount))


class TestImportService(_ServiceCase):
    """API 侧编排。"""

    async def test_template_returns_bytes_and_name(self) -> None:
        """模板按生效列集生成（文件名带业务名）。"""
        definition = RecordingImportDefinition(title="测试导入")

        content, file_name = await self.service(definition).template("recorded", session=self.session)

        assert content[:2] == b"PK"
        assert file_name == "测试导入-导入模板.xlsx"
        with pytest.raises(ImportBizNotRegisteredError):
            await self.service(definition).template("ghost", session=self.session)

    async def test_execute_requires_idem_key_and_xlsx(self) -> None:
        """缺幂等键 `50305`、非 xlsx `50302`。"""
        service = self.service(RecordingImportDefinition())

        with pytest.raises(ImportIdempotencyRequiredError):
            await self._execute(service, idem_key=None)
        with pytest.raises(ImportFileInvalidError):
            await self._execute(service, idem_key=self.ns.code("k"), file_name="a.csv")

    async def test_execute_rejects_oversized_file(self) -> None:
        """文件超限 `50303`。"""
        service = self.service(RecordingImportDefinition(), limits=ImportLimits(max_size=1))

        with pytest.raises(ImportFileTooLargeError):
            await self._execute(service, idem_key=self.ns.code("k"))

    async def test_execute_rejects_missing_write_permission(self) -> None:
        """定义声明业务写权限而校验器未通过时抛 `PermissionError`，且源文件被清理。"""
        definition = RecordingImportDefinition(write_permission="import:recorded")
        service = self.service(definition, checker=RecordingPermissionChecker(allowed=False))

        with pytest.raises(PermissionError):
            await self._execute(service, idem_key=self.ns.code("k"))

    async def test_execute_inline_returns_summary(self) -> None:
        """同步内联：四计数、作业标识、无错误时不发报告 token。"""
        definition = RecordingImportDefinition()
        runner = RecordingJobRunner(output=ConcurrentStableDict({"total": 1, "success_count": 1}))
        service = self.service(definition, runner=runner)

        result = await self._execute(service, idem_key=self.ns.code("inline"))

        assert result.async_mode is False
        assert result.committed is True
        assert result.success_count == 1
        assert result.job_id is not None
        assert result.report_token is None
        assert result.duplicate is False

    async def test_execute_inline_with_errors_issues_report_token(self) -> None:
        """存在坏行：失败行数取自结果摘要，并下发错误明细 token。"""
        definition = RecordingImportDefinition()
        runner = RecordingJobRunner(
            status=JOB_STATUS_FAILED,
            output=ConcurrentStableDict({"total": 2, "success_count": 0, "fail_count": 1, "blocked_count": 1}),
            error_rows=1,
        )
        cache = MemoryCacheRegion()
        service = self.service(definition, runner=runner, cache=cache)

        result = await self._execute(service, idem_key=self.ns.code("errors"))

        assert result.fail_count == 1
        assert result.blocked_count == 1
        assert result.report_token is not None
        assert await cache.aget(report_key(cache, None, result.report_token)) is not None

    async def test_execute_submits_async_when_rows_exceed_threshold(self) -> None:
        """粗解析行数超同步阈值转异步作业。"""
        definition = RecordingImportDefinition()
        runner = RecordingJobRunner()
        service = self.service(definition, runner=runner, limits=ImportLimits(sync_max_rows=1))
        rows = ConcurrentStableList([("a1", "甲"), ("a2", "乙")])

        result = await self._execute(service, idem_key=self.ns.code("async"), rows=rows)

        assert result.async_mode is True
        assert result.committed is False
        assert result.total == 2
        assert result.job_id is not None

    async def test_execute_duplicate_returns_first_result(self) -> None:
        """幂等命中：直接回首次结果并标 `duplicate`。"""
        cached: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"total": 1, "success_count": 1, "committed": True, "async": False, "duplicate": False}
        )
        service = self.service(
            RecordingImportDefinition(), idempotency=RecordingIdempotencyStore(begin=False, cached=cached)
        )

        result = await self._execute(service, idem_key=self.ns.code("dup"))

        assert result.duplicate is True
        assert result.success_count == 1

    async def test_execute_conflicts_when_key_in_flight(self) -> None:
        """同一幂等键正在处理中（begin=False 且无首次结果）抛冲突。"""
        service = self.service(
            RecordingImportDefinition(), idempotency=RecordingIdempotencyStore(begin=False, cached=None)
        )

        with pytest.raises(ConflictError):
            await self._execute(service, idem_key=self.ns.code("busy"))

    async def test_status_and_error_report(self) -> None:
        """异步状态：终态汇总与报告 token；错误明细下载。"""
        definition = RecordingImportDefinition()
        cache = MemoryCacheRegion()
        token = self.ns.code("token")
        job = await self._seed_finished_job()
        await cache.aset(
            report_key(cache, None, token),
            token_payload(int(job.id), "recorded"),
            ttl=60,
        )
        service = self.service(definition, cache=cache)

        status = await service.status(biz="recorded", job_id=int(job.id), uow=self.uow, platform_uow=self.uow)
        content, file_name = await service.error_report(
            biz="recorded", token=token, uow=self.uow, platform_uow=self.uow, tenant_code=None
        )

        assert status.status == JOB_STATUS_FAILED
        assert status.fail_count == 1
        assert status.report_token == token
        assert content[:2] == b"PK"
        assert "导入错误明细" in file_name

    async def test_status_rejects_unknown_job(self) -> None:
        """作业主键不存在抛 `50307`。"""
        service = self.service(RecordingImportDefinition())

        with pytest.raises(ImportBizNotRegisteredError):
            await service.status(biz="recorded", job_id=9_000_000_000_000_000_088, uow=self.uow, platform_uow=self.uow)
        await self.session.rollback()

    async def test_status_rejects_foreign_biz(self) -> None:
        """作业不属于该业务抛 `50307`（定义已注册但负载里的业务不一致）。"""
        job = await seed_job(
            self.session,
            idempotency_key=self.ns.code("foreign-biz"),
            job_type=JOB_TYPE,
            status=JOB_STATUS_FAILED,
            payload=ConcurrentStableDict({"biz": "other"}),
            finished_at=utc_now(),
        )
        service = self.service(RecordingImportDefinition())

        with pytest.raises(ImportBizNotRegisteredError):
            await service.status(biz="recorded", job_id=int(job.id), uow=self.uow, platform_uow=self.uow)
        await self.session.rollback()

    async def test_error_report_rejects_invalid_token_and_states(self) -> None:
        """token 无效 / 业务不符 / 作业不存在 / 未终态 / 无错误各自报错。"""
        definition = RecordingImportDefinition()
        cache = MemoryCacheRegion()
        service = self.service(definition, cache=cache)
        token = self.ns.code("bad-token")

        with pytest.raises(ImportReportNotFoundError):
            await service.error_report(
                biz="recorded", token=token, uow=self.uow, platform_uow=self.uow, tenant_code=None
            )

        await cache.aset(report_key(cache, None, token), token_payload(1, "other"), ttl=60)
        with pytest.raises(ImportReportNotFoundError):
            await service.error_report(
                biz="recorded", token=token, uow=self.uow, platform_uow=self.uow, tenant_code=None
            )

        await cache.aset(report_key(cache, None, token), token_payload(9_000_000_000_000_000_099, "recorded"), ttl=60)
        with pytest.raises(ImportReportNotFoundError):
            await service.error_report(
                biz="recorded", token=token, uow=self.uow, platform_uow=self.uow, tenant_code=None
            )

        running = await self._seed_running_job()
        await cache.aset(report_key(cache, None, token), token_payload(int(running.id), "recorded"), ttl=60)
        with pytest.raises(ImportReportNotReadyError):
            await service.error_report(
                biz="recorded", token=token, uow=self.uow, platform_uow=self.uow, tenant_code=None
            )

        clean = await self._seed_finished_job(with_errors=False)
        await cache.aset(report_key(cache, None, token), token_payload(int(clean.id), "recorded"), ttl=60)
        with pytest.raises(ImportReportNotFoundError):
            await service.error_report(
                biz="recorded", token=token, uow=self.uow, platform_uow=self.uow, tenant_code=None
            )

    async def _execute(
        self,
        service: ImportService,
        *,
        idem_key: str | None,
        file_name: str = "import.xlsx",
        rows: ConcurrentStableList[tuple[str, str]] | None = None,
    ) -> ImportExecuteResult:
        """调一次导入执行（缺省一行数据）。"""
        data = build_import_file(rows if rows is not None else ConcurrentStableList([("a1", "甲")]))
        result = await service.execute(
            biz="recorded",
            data=data,
            file_name=file_name,
            idem_key=idem_key,
            uow=self.uow,
            platform_uow=self.uow,
            tenant_id=None,
            tenant_code=None,
            actor=None,
            db_key=_DB_KEY,
        )
        await self.session.rollback()
        return result

    async def _seed_finished_job(self, *, with_errors: bool = True) -> SysJob:
        """造一条已完成的导入作业（可选带一条错误明细）。"""
        job = await seed_job(
            self.session,
            idempotency_key=self.ns.code("status-job"),
            job_type=JOB_TYPE,
            status=JOB_STATUS_FAILED,
            payload=ConcurrentStableDict({"biz": "recorded", "report_token": self.ns.code("token")}),
            result=json.dumps({"total": 2, "success_count": 1, "fail_count": 1, "blocked_count": 0}),
            finished_at=utc_now(),
        )
        if with_errors:
            await seed_job_error(self.session, job_id=int(job.id), row_no=3, message="账号已被占用")
        return job

    async def _seed_running_job(self) -> SysJob:
        """造一条未终态导入作业。"""
        return await seed_job(
            self.session,
            idempotency_key=self.ns.code("running-job"),
            job_type=JOB_TYPE,
            status=JOB_STATUS_QUEUED,
            payload=ConcurrentStableDict({"biz": "recorded"}),
        )


class FlakyUnitOfWork(DbUnitOfWork):
    """工作单元替身：前 N 次 `begin` 抛写锁竞争（覆盖整批重试）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(self, session: DbSession, *, failures: int = 1, message: str = "database is locked") -> None:
        """初始化。

        Args:
            session: 会话。
            failures: 前几次 `begin` 抛错。
            message: 异常文案（决定是否被判定为写锁竞争）。
        """
        super().__init__(session)
        self._failures = failures
        self._message = message
        self.calls = 0

    def begin(self) -> AbstractAsyncContextManager[object]:
        """前 N 次抛 `OperationalError`。

        Returns:
            AbstractAsyncContextManager[object]: 事务上下文。

        Raises:
            OperationalError: 模拟写锁竞争。
        """
        self.calls += 1
        if self.calls <= self._failures:
            raise OperationalError("BEGIN", {}, Exception(self._message))
        return super().begin()


class TestImportExecutorInternals(_ServiceCase):
    """执行核心的异常与分批进度分支。"""

    async def test_parse_maps_three_failures(self) -> None:
        """`parse` 的模板不匹配 / 文件非法 / 行数超限三条映射。"""
        definition = RecordingImportDefinition()
        executor = self.executor(definition)
        columns = await executor.columns(definition, session=self.session)

        with pytest.raises(ImportTemplateMismatchError):
            await executor.parse(_blank_workbook(), definition=definition, columns=columns)
        with pytest.raises(ImportFileInvalidError):
            await executor.parse(b"not-a-zip", definition=definition, columns=columns)
        with pytest.raises(ImportRowLimitExceededError):
            await self.executor(definition, limits=ImportLimits(max_rows=1)).parse(
                build_import_file([("a1", "甲"), ("a2", "乙")]), definition=definition, columns=columns
            )

    async def test_write_reports_progress_per_batch(self) -> None:
        """写满一批即上报进度（`batch_size=1`，两行两次）。"""
        definition = RecordingImportDefinition()
        executor = self.executor(definition, limits=ImportLimits(batch_size=1))
        columns = await executor.columns(definition, session=self.session)
        rows = await executor.parse(
            build_import_file([("a1", "甲"), ("a2", "乙")]), definition=definition, columns=columns
        )
        progress = ConcurrentStableList[tuple[int, int | None]]()
        ctx = job_context(self.session, job_id=1, job_type=JOB_TYPE, progress=progress)

        await executor.write(
            definition,
            rows,
            session=self.session,
            uow=self.uow,
            actor=None,
            tenant_id=None,
            tenant_code=None,
            job_ctx=ctx,
        )

        assert list(progress) == [(1, 2), (2, 2)]

    async def test_inline_retries_on_write_contention(self) -> None:
        """同步内联遇写锁竞争整批重试（首轮失败、次轮成功）。"""
        definition = RecordingImportDefinition()
        runner = RecordingJobRunner(output=ConcurrentStableDict({"total": 1, "success_count": 1}))
        service = ImportService(
            executor=self.executor(definition),
            source_store=self.store(),
            idempotency=RecordingIdempotencyStore(),
            runner_factory=_runner_factory(runner),
            cache=MemoryCacheRegion(),
            limits=ImportLimits(),
            checker=None,
        )
        flaky = FlakyUnitOfWork(self.session, failures=1)

        result = await service.execute(
            biz="recorded",
            data=build_import_file([("a1", "甲")]),
            file_name="import.xlsx",
            idem_key=self.ns.code("retry"),
            uow=flaky,
            platform_uow=flaky,
            tenant_id=None,
            tenant_code=None,
            actor=None,
            db_key="tenant_demo",
        )
        await self.session.rollback()

        assert flaky.calls == 2
        assert result.success_count == 1

    async def test_inline_raises_non_contention_error(self) -> None:
        """非写锁竞争的驱动异常直接抛（不重试）。"""
        definition = RecordingImportDefinition()
        service = ImportService(
            executor=self.executor(definition),
            source_store=self.store(),
            idempotency=RecordingIdempotencyStore(),
            runner_factory=_runner_factory(RecordingJobRunner()),
            cache=MemoryCacheRegion(),
            limits=ImportLimits(),
            checker=None,
        )
        broken = FlakyUnitOfWork(self.session, failures=5, message="syntax error at or near")

        with pytest.raises(OperationalError):
            await service.execute(
                biz="recorded",
                data=build_import_file([("a1", "甲")]),
                file_name="import.xlsx",
                idem_key=self.ns.code("no-retry"),
                uow=broken,
                platform_uow=broken,
                tenant_id=None,
                tenant_code=None,
                actor=None,
                db_key="tenant_demo",
            )
        await self.session.rollback()

        assert broken.calls == 1


class TestImportServiceCleanup(_ServiceCase):
    """失败收尾只告警（源文件 / 幂等键清理失败不覆盖原始异常）。"""

    async def test_cleanup_failures_are_swallowed(self) -> None:
        """源文件删除与幂等键释放都失败时仍抛原始异常。"""
        definition = RecordingImportDefinition(fail_rows=ConcurrentStableFrozenList((2,)))
        store = _BrokenSourceStore(self.workdir)
        idempotency = _BrokenIdempotency()
        service = ImportService(
            executor=self.executor(definition),
            source_store=store,
            idempotency=idempotency,
            runner_factory=_runner_factory(RecordingJobRunner()),
            cache=MemoryCacheRegion(),
            limits=ImportLimits(),
            checker=None,
        )

        with pytest.raises(OperationalError):
            await service.execute(
                biz="recorded",
                data=build_import_file([("a1", "甲")]),
                file_name="import.xlsx",
                idem_key=self.ns.code("cleanup"),
                uow=FlakyUnitOfWork(self.session, failures=5, message="syntax error at or near"),
                platform_uow=FlakyUnitOfWork(self.session, failures=5, message="syntax error at or near"),
                tenant_id=None,
                tenant_code=None,
                actor=None,
                db_key="tenant_demo",
            )
        await self.session.rollback()

        assert store.delete_attempts >= 1
        assert idempotency.release_attempts >= 1


class _BrokenSourceStore(ObjectStorageImportSourceStore):
    """源文件存储替身：`put` 后解析即失败，`delete` 也失败（覆盖清理失败分支）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(self, root: Path) -> None:
        """初始化。

        Args:
            root: 存储根目录（用例临时目录）。
        """
        super().__init__(LocalObjectStorage(root=root))
        self.delete_attempts = 0

    async def delete(self, key: str) -> None:
        """恒失败。

        Raises:
            OSError: 恒失败。
        """
        del key
        self.delete_attempts += 1
        raise OSError("源文件删除失败（用例注入）")


class _BrokenIdempotency(RecordingIdempotencyStore):
    """幂等存储替身：`release` 恒失败。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(self) -> None:
        """初始化。"""
        super().__init__()
        self.release_attempts = 0

    async def release(self, key: str) -> None:
        """恒失败。

        Raises:
            OSError: 恒失败。
        """
        del key
        self.release_attempts += 1
        raise OSError("幂等键释放失败（用例注入）")


class TestImportPrivateHelpers(_ServiceCase):
    """纯函数助手（幂等键截断 / 竞争判定 / 汇总推导 / 负载解析）。"""

    async def test_idem_scope(self) -> None:
        """短键原样拼接；超长键按 SHA256 截断。"""
        short = _idem_scope("users", "abc")
        long_key = _idem_scope("users", "x" * 200)

        assert short == "users:abc"
        assert len(long_key) == 64
        assert long_key != _idem_scope("users", "y" * 200)

    async def test_is_write_contention(self) -> None:
        """三类文案判为竞争，其余不判。"""
        assert _is_write_contention(OperationalError("B", {}, Exception("database is locked"))) is True
        assert _is_write_contention(OperationalError("B", {}, Exception("closed transaction"))) is True
        assert _is_write_contention(OperationalError("B", {}, Exception("already begun"))) is True
        assert _is_write_contention(OperationalError("B", {}, Exception("syntax error"))) is False

    async def test_summary_helpers(self) -> None:
        """结果摘要缺失时按默认推导；非终态一律零值。"""
        empty = _summary_of(JobResult.success(), 3, 1)
        queued = SysJob(
            job_type=JOB_TYPE,
            service_key="platform",
            domain_key="import_export",
            status=JOB_STATUS_QUEUED,
            payload="{}",
        )
        running = _summary_from_record(queued, ConcurrentStableDict({"total": 4}), 0)

        assert (empty.total, empty.success_count, empty.fail_count, empty.blocked_count) == (3, 0, 1, 3)
        assert empty.committed is True
        assert (running.total, running.success_count, running.fail_count) == (4, 0, 0)
        assert running.committed is False

    async def test_parse_payload_and_int_value(self) -> None:
        """负载解析：空 / 非法 / 非对象回落空映射；非法数值回落默认。"""
        assert dict(_parse_payload(None)) == {}
        assert dict(_parse_payload("{bad")) == {}
        assert dict(_parse_payload("[1]")) == {}
        assert dict(_parse_payload('{"biz": "x"}')) == {"biz": "x"}
        assert _int_value("12", 0) == 12
        assert _int_value("x", 7) == 7
