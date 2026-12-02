"""导出域作业：异步导出执行（`platform.export.execute`）与产物过期清理（`platform.export.cleanup`）。

- 执行作业：读负载（明文权限在提交时已固化）→ 同源取数 → 脱敏 → 生成产物 → 落对象存储 →
  结果摘要写 `sys_job.result`（供状态端点取址与清理作业回销）。
- 清理作业：按 `export.artifact_ttl` 取「成功终态且完成时间早于阈值」的导出作业，删除 `result` 里记录的
  产物对象并在 `result` 追加 `expired_at`（保留 key 便于审计）；对象存储契约无 `list`，故按作业记录回销。
- 取消：取数批次边界检查 `ctx.should_cancel()`，命中抛 `CancelledError` 由执行器转 `canceled` 终态。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import select, update

from bms_core.config.base import BaseConfigSource
from bms_core.config.http import HttpConfigSource
from bms_core.config.null import NullConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings, get_settings
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject
from bms_core.core.plugin import resolve_plugin
from bms_core.db.session import DbSession
from bms_core.jobs.base import BaseJobHandler, JobContext, JobResult
from bms_core.jobs.client import build_service_client
from bms_core.jobs.plugins import ensure_job_plugins
from bms_core.models.job import SysJob
from bms_core.notification.request import NotificationRequest, enqueue_notification_request
from bms_core.print.base import BasePrintExporter
from bms_core.servicecall.base import BaseServiceClient
from bms_core.servicecall.null import NullServiceClient
from bms_core.storage.base import BaseObjectStorage
from bms_core.transfer.artifacts import ExportArtifactStore, ObjectStorageExportArtifactStore
from bms_core.transfer.export_definition import ExportDefinitionRegistry
from bms_core.transfer.export_limits import ExportLimits
from bms_core.transfer.exporter import BaseExporter
from bms_platform.domains.import_export.repositories.job import ImportJobRepository
from bms_platform.domains.import_export.services.exports import (
    CLEANUP_JOB_TYPE,
    JOB_TYPE,
    ExportExecutor,
    ExportPayload,
    build_export_masker,
    cleanup_targets,
)
from bms_platform.domains.user.public import UserRepository
from bms_platform.exports import build_export_definitions

__all__ = ["ExportCleanupJob", "ExportExecuteJob"]

_LOGGER = get_logger("bms")


@dataclass(frozen=True)
class _ExpiredJob(BaseValueObject):
    """过期作业清理项（作业主键 + 产物 key + 是否已标记）。"""

    job_id: int
    """作业主键。"""

    object_key: str | None
    """产物对象 key（None 表示该作业未记产物）。"""

    expired: bool
    """是否已标记 `expired_at`（已标记只跳过，不重复删对象）。"""


_EXPIRED_FIELD = "expired_at"
"""`sys_job.result` 里表示「产物已清理」的时间字段。"""


class ExportExecuteJob(BaseJobHandler):
    """异步导出作业：取数 → 脱敏 → 生成产物 → 落存储。"""

    job_type = JOB_TYPE
    description = "执行列表导出（Excel / 列表 PDF），产物落对象存储并记入作业结果"

    def __init__(
        self,
        *,
        definitions_factory: Callable[[], ExportDefinitionRegistry] = build_export_definitions,
        excel_exporter: BaseExporter | None = None,
        print_exporter: BasePrintExporter | None = None,
        artifacts: ExportArtifactStore | None = None,
        limits: ExportLimits | None = None,
    ) -> None:
        """初始化（测试可注入替身；生产按配置解析）。

        Args:
            definitions_factory: 定义装配函数（默认平台 users / roles）。
            excel_exporter: Excel 导出器（None 按配置解析）。
            print_exporter: 打印导出（None 按配置解析）。
            artifacts: 产物存储端口（None 按对象存储构造）。
            limits: 生效参数（None 从参数源加载）。
        """
        self._definitions_factory = definitions_factory
        self._excel_exporter = excel_exporter
        self._print_exporter = print_exporter
        self._artifacts = artifacts
        self._limits = limits

    async def run(self, ctx: JobContext) -> JobResult:
        """执行异步导出。

        Args:
            ctx: 作业上下文。

        Returns:
            JobResult: 成功（产物摘要 + 条数）/ 取消。
        """
        settings = get_settings()
        ensure_job_plugins(settings)
        payload = ExportPayload.from_job_payload(ctx.payload)
        limits = self._limits if self._limits is not None else await ExportLimits.load(_config_source())
        executor = ExportExecutor(
            definitions=self._definitions_factory(),
            excel_exporter=self._excel_exporter if self._excel_exporter is not None else _excel_exporter(settings),
            print_exporter=(self._print_exporter if self._print_exporter is not None else _print_exporter(settings)),
            artifacts=self._artifacts if self._artifacts is not None else _artifacts(settings),
            limits=limits,
        )
        masker = build_export_masker(settings, payload.plain)

        async def progress(done: int, total: int) -> None:
            """批次边界上报进度并检查取消。

            Args:
                done: 已完成条数。
                total: 总条数。

            Raises:
                CancelledError: 已请求取消。
            """
            if await ctx.should_cancel():
                raise asyncio.CancelledError
            await ctx.report_progress(done, total)

        try:
            async with ctx.session() as session:
                artifact, total = await executor.execute_and_store(
                    cast("DbSession", session), payload, masker=masker, progress=progress
                )
        except asyncio.CancelledError:
            return JobResult.canceled("导出已取消")
        await _notify_export_completed(ctx, payload, total)
        output = ConcurrentStableDict(artifact.to_result())
        output.set("total", total)
        return JobResult.success(output, message=f"导出完成：{total} 条")


async def _notify_export_completed(ctx: JobContext, payload: ExportPayload, total: int) -> None:
    """异步导出成功后给提交人发站内信（失败不影响导出结果）。

    Args:
        ctx: 作业上下文。
        payload: 导出意图（含提交人）。
        total: 导出行数。
    """
    if payload.actor is None:
        return
    try:
        async with ctx.session() as session:
            user = await UserRepository(session).get(payload.actor)
            locale = user.locale if user is not None else None
        english = bool(locale and locale.lower().startswith("en"))
        title = f"Export completed: {payload.biz}" if english else f"导出完成：{payload.biz}"
        content = (
            f"{total} rows. Open export history to view or download."
            if english
            else f"共 {total} 条，请到导出记录查看或下载。"
        )
        request = NotificationRequest(
            user_id=payload.actor,
            title=title,
            type="import",
            content=content,
            biz_type="export",
            biz_id=str(ctx.job_id),
        )
        async with ctx.session() as session:
            # 上方读用户已开隐式只读事务：先结束它再开写事务，否则 begin 抛「already begun」被
            # 本函数的兜底 except 吞掉，表现成「通知静默不发」（2026-12-02 本批实测）
            in_transaction = getattr(session, "in_transaction", None)
            # 上方读用户必开隐式事务，正常链路恒真；保留防御以兼容不暴露 in_transaction 的会话实现
            if callable(in_transaction) and in_transaction():  # pragma: no cover - 正常链路恒真
                await session.rollback()
            async with session.begin():
                await enqueue_notification_request(
                    session,
                    request,
                    tenant_id=str(ctx.tenant_id) if ctx.tenant_id is not None else None,
                )
    except Exception as exc:  # 通知是副作用，失败只告警
        _LOGGER.warning("导出完成通知入队失败", job_id=ctx.job_id, error=str(exc))


class ExportCleanupJob(BaseJobHandler):
    """导出产物过期清理：按作业结果里的产物 key 回销对象（幂等）。"""

    job_type = CLEANUP_JOB_TYPE
    description = "清理过期导出产物（按 export.artifact_ttl 与作业结果里的对象 key）"

    def __init__(
        self,
        *,
        artifacts: ExportArtifactStore | None = None,
        limits: ExportLimits | None = None,
    ) -> None:
        """初始化。

        Args:
            artifacts: 产物存储端口（None 按对象存储构造）。
            limits: 生效参数（None 从参数源加载）。
        """
        self._artifacts = artifacts
        self._limits = limits

    async def run(self, ctx: JobContext) -> JobResult:
        """执行清理（按批读取 → 删对象 → 单独事务标记）。

        Args:
            ctx: 作业上下文。

        Returns:
            JobResult: 成功（扫描 / 清理 / 失败条数）。
        """
        settings = get_settings()
        ensure_job_plugins(settings)
        limits = self._limits if self._limits is not None else await ExportLimits.load(_config_source())
        artifacts = self._artifacts if self._artifacts is not None else _artifacts(settings)
        before = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=limits.artifact_ttl)
        scanned = 0
        cleaned = 0
        failed = 0
        offset = 0
        batch_size = limits.fetch_batch_size
        while True:
            batch = await _expired_batch(ctx, before, limit=batch_size, offset=offset)
            if not batch:
                break
            offset += batch_size
            marked: ConcurrentStableList[int] = ConcurrentStableList()
            for item in batch:
                if item.expired:
                    continue
                scanned += 1
                if item.object_key:
                    try:
                        await artifacts.delete(item.object_key)
                        cleaned += 1
                    except Exception as exc:  # 单条失败不阻断整批（幂等，下轮再试）
                        failed += 1
                        _LOGGER.warning("导出产物清理失败", object_key=item.object_key, error=str(exc))
                        continue
                marked.add(item.job_id)
            await _mark_expired(ctx, marked)
            await ctx.report_progress(scanned, None)
            if await ctx.should_cancel():
                break
        return JobResult.success(
            ConcurrentStableDict({"scanned": scanned, "cleaned": cleaned, "failed": failed}),
            message=f"导出产物清理完成：扫描 {scanned} / 清理 {cleaned} / 失败 {failed}",
        )


async def _expired_batch(
    ctx: JobContext,
    before: datetime,
    *,
    limit: int,
    offset: int,
) -> ConcurrentStableList[_ExpiredJob]:
    """取一批过期导出作业的 `(主键, 产物 key, 是否已标记)`（事务内取值到局部，避免事务后读 ORM 属性）。

    Args:
        ctx: 作业上下文。
        before: 完成时间上界。
        limit: 单批上限。
        offset: 偏移。

    Returns:
        ConcurrentStableList[_ExpiredJob]: 批内作业、产物 key 与已标记状态。
    """
    async with ctx.session() as raw:
        session = cast("DbSession", raw)
        async with session.begin():
            rows = await ImportJobRepository(session).list_succeeded_before(
                JOB_TYPE, before, limit=limit, offset=offset
            )
            batch: ConcurrentStableList[_ExpiredJob] = ConcurrentStableList()
            for row in rows:
                batch.add(
                    _ExpiredJob(
                        job_id=int(row.id),
                        object_key=cleanup_targets(row.result),
                        expired=_is_expired(row.result),
                    )
                )
            return batch


async def _mark_expired(ctx: JobContext, job_ids: ConcurrentStableList[int]) -> None:
    """把 `expired_at` 写入作业结果（保留原 key 便于审计；已标记的跳过）。

    **改动纪律（2026-12-02，与第 72 批归档同口径）**：这里必须用**带条件的单语句 UPDATE**，
    不能「先 `get` 再改属性」——同一行被两个清理方同时扫到时，各自带同一 `version` 回写会抛
    `StaleDataError`（UPDATE expected 1 row, 0 matched），并行档必红。

    Args:
        ctx: 作业上下文。
        job_ids: 已处理作业主键。
    """
    if not job_ids:
        return
    async with ctx.session() as raw:
        session = cast("DbSession", raw)
        async with session.begin():
            statement = select(SysJob.id, SysJob.result).where(SysJob.id.in_(list(job_ids)))
            rows = (await session.execute(statement)).all()
            for job_id, raw_result in rows:
                if _is_expired(raw_result):
                    continue
                await session.execute(
                    update(SysJob)
                    .where(SysJob.id == job_id, SysJob.deleted_at.is_(None))
                    .values(result=_with_expired(raw_result), version=SysJob.version + 1)
                )


def _is_expired(raw: str | None) -> bool:
    """结果里是否已标记 `expired_at`。

    Args:
        raw: 结果文本。

    Returns:
        bool: 已标记为 True。
    """
    if not raw:
        return False
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return False
    return isinstance(loaded, dict) and bool(cast("dict[str, object]", loaded).get(_EXPIRED_FIELD))


def _with_expired(raw: str | None) -> str:
    """在结果 JSON 上追加 `expired_at`（已存在原样返回）。

    Args:
        raw: 原结果文本。

    Returns:
        str: 新结果文本。
    """
    parsed: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    if raw:
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError:
            loaded = None
        if isinstance(loaded, dict):
            for key, value in cast("dict[str, object]", loaded).items():
                parsed.set(key, value)
    if parsed.get(_EXPIRED_FIELD):
        return raw or "{}"
    parsed.set(_EXPIRED_FIELD, datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    return json.dumps(dict(parsed), ensure_ascii=False)


def _service_client() -> BaseServiceClient:
    """解析服务间客户端（未启用用空实现）。

    Returns:
        BaseServiceClient: 调用客户端。
    """
    try:
        return build_service_client()
    except ServiceUnavailableError:
        return NullServiceClient()


def _config_source() -> BaseConfigSource:
    """解析参数取数（worker 无请求库会话，优先 HTTP，不可用回落占位）。

    Returns:
        BaseConfigSource: 参数源。
    """
    client = _service_client()
    if isinstance(client, NullServiceClient):
        return NullConfigSource()
    return HttpConfigSource(client=client)


def _artifacts(settings: Settings) -> ExportArtifactStore:
    """解析产物存储端口（worker 进程按需装配插件）。

    Args:
        settings: 应用配置。

    Returns:
        ExportArtifactStore: 产物存储端口。
    """
    storage = cast(
        "BaseObjectStorage",
        resolve_plugin(
            "object_storage", settings.storage.provider, expected_version=BaseObjectStorage.contract_version
        ),
    )
    return ObjectStorageExportArtifactStore(storage)


def _excel_exporter(settings: Settings) -> BaseExporter:
    """解析 Excel 导出器。

    Args:
        settings: 应用配置。

    Returns:
        BaseExporter: 导出器实例。
    """
    return cast(
        "BaseExporter",
        resolve_plugin("exporter", settings.exporter.provider, expected_version=BaseExporter.contract_version),
    )


def _print_exporter(settings: Settings) -> BasePrintExporter:
    """解析打印导出（列表 PDF）。

    Args:
        settings: 应用配置。

    Returns:
        BasePrintExporter: 打印导出实例。
    """
    return cast(
        "BasePrintExporter",
        resolve_plugin(
            "print_exporter", settings.print_exporter.provider, expected_version=BasePrintExporter.contract_version
        ),
    )
