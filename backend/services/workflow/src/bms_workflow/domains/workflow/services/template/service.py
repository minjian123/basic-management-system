"""业务流程模板登记与导入服务：产品自持模板经服务身份登记、幂等导入、升级与追溯查询。

口径（04 详细设计 §6 / §7 / §9）：
- 来源产品取调用方服务身份；按 `(product_key, template_key, template_version)` 幂等，
  摘要为原始 `bpmn_xml` UTF-8 字节的 SHA-256；
- 复用 `DefinitionValidator` 校验与预解析（60006 / 60009），失败落 `failed` 登记行且不触碰
  `wf_process`，同键同摘要可重试；
- 校验通过后按 `definition_key` 加锁 + 单写事务写 `wf_process` 新版本与登记行；
  `publish=true` 同事务写 `wf.process.deployed`，`false` 落草稿不发事件；
- 新模板版本保留历史且不改在途实例；目标有未发布草稿 / 映射冲突 / 摘要冲突 / 并发冲突
  统一映射 60010（`data.reason` 细分）。
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, cast

from sqlalchemy.exc import IntegrityError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import get_current_trace_id
from bms_core.core.exceptions import ConcurrentConflictError, ParamError
from bms_core.core.logging import get_logger
from bms_core.core.roots import BaseFrameworkObject
from bms_core.core.serialization import normalize_collections
from bms_core.db.session import DbSession
from bms_core.db.tenant import current_tenant_id_str
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.events.base import EventEnvelope
from bms_core.lock.base import BaseDistributedLock, build_lock_key
from bms_core.models.base import utc_now
from bms_core.outbox.base import BaseOutboxStore
from bms_core.schemas.pagination import BasePageQuery, BasePageResponse
from bms_core.workflow.errors import (
    WORKFLOW_DEFINITION_STATE_INVALID,
    WorkflowDefinitionInvalidError,
    WorkflowDefinitionNotFoundError,
    WorkflowDefinitionStateError,
    WorkflowEngineError,
)
from bms_workflow.domains.workflow.models.process import WfProcess, WfProcessTemplate
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.repositories.template import WfProcessTemplateRepository
from bms_workflow.domains.workflow.schemas.process import PROCESS_STATUS_DRAFT, PROCESS_STATUS_PUBLISHED
from bms_workflow.domains.workflow.schemas.template import (
    PROCESS_TEMPLATE_OUTCOME_IMPORTED,
    PROCESS_TEMPLATE_OUTCOME_SKIPPED,
    PROCESS_TEMPLATE_STATUS_FAILED,
    PROCESS_TEMPLATE_STATUS_IMPORTED,
    PROCESS_TEMPLATE_STATUSES,
    ProcessTemplateImportRequest,
    ProcessTemplateImportResult,
    ProcessTemplateRecord,
)
from bms_workflow.domains.workflow.services.definition.validator import DefinitionValidator

__all__ = ["ProcessTemplateService"]

_LOGGER = get_logger("bms.workflow.template")

TEMPLATE_LOCK_TTL = 30
"""模板导入写事务分布式锁租约（秒；与定义管理写路径共用锁键）。"""

TEMPLATE_LOCK_WAIT = 3.0
"""模板导入写事务锁等待（秒）。"""

_MAX_ERROR_MESSAGE = 512
"""失败登记 `error_message` 最大长度（与表列一致）。"""


def _error_data(reason: str, **extra: object) -> Any:
    """构造业务异常随附数据（原因 + 标识；规整为 JSON 内置容器）。

    Args:
        reason: 原因分类。
        **extra: 额外标识字段。

    Returns:
        Any: 数据映射（内置 dict，可被统一异常响应直接序列化）。
    """
    data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    data.set("reason", reason)
    for key, value in extra.items():
        data.set(key, value)
    return normalize_collections(data)


def _state_error(reason: str, message: str, fields: ConcurrentStableDict[str, object]) -> WorkflowDefinitionStateError:
    """构造定义状态 / 冲突异常（60010 + 原因 + 模板标识字段）。

    Args:
        reason: 冲突原因（`template_hash_conflict` / `template_mapping_conflict` /
            `draft_conflict` / `concurrent_conflict`）。
        message: 中文可读消息。
        fields: 模板标识字段（会被规整为内置容器）。

    Returns:
        WorkflowDefinitionStateError: 业务异常（60010）。
    """
    data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    data.set("reason", reason)
    for key, value in fields.items():
        data.set(key, value)
    return WorkflowDefinitionStateError(message, data=normalize_collections(data))


def _identity_fields(
    product_key: str,
    template_key: str,
    template_version: str,
    definition_key: str,
    content_hash: str,
) -> ConcurrentStableDict[str, object]:
    """构造模板登记标识字段（错误数据 / 并发冲突共用）。

    Args:
        product_key: 来源产品键。
        template_key: 模板键。
        template_version: 模板版本。
        definition_key: 流程定义标识。
        content_hash: 内容摘要。

    Returns:
        ConcurrentStableDict[str, object]: 标识字段映射。
    """
    fields: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    fields.set("product_key", product_key)
    fields.set("template_key", template_key)
    fields.set("template_version", template_version)
    fields.set("definition_key", definition_key)
    fields.set("content_hash", content_hash)
    return fields


def _content_hash(bpmn_xml: str) -> str:
    """计算模板内容摘要（原始 `bpmn_xml` UTF-8 字节的 SHA-256，不做归一化）。

    Args:
        bpmn_xml: BPMN 2.0 XML 文本。

    Returns:
        str: 64 位小写十六进制摘要。
    """
    return hashlib.sha256(bpmn_xml.encode("utf-8")).hexdigest()


def _resolve_name(explicit: str | None, parsed_name: str, fallback: str) -> str:
    """解析流程名称：显式名称 → XML 解析流程名 → 流程标识（截断 128）。

    Args:
        explicit: 请求显式名称（可空）。
        parsed_name: BPMN 解析名称。
        fallback: 兜底流程标识。

    Returns:
        str: 生效流程名称（≤128）。
    """
    if explicit:
        return explicit[:128]
    cleaned = parsed_name.strip()
    if cleaned:
        return cleaned[:128]
    return fallback[:128]


def _optional_text(value: str | None) -> str | None:
    """备注去首尾空白，空白按未提供处理。

    Args:
        value: 原始备注。

    Returns:
        str | None: 处理后的备注。
    """
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _event_payload(definition_key: str, definition_version: int) -> ConcurrentStableDict[str, object]:
    """构造 `wf.process.deployed` 事件负载（契约字段 `version` 为字符串）。

    Args:
        definition_key: 流程标识。
        definition_version: 版本号。

    Returns:
        ConcurrentStableDict[str, object]: 事件负载。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    payload.set("definition_key", definition_key)
    payload.set("version", str(definition_version))
    return payload


def _to_record(row: WfProcessTemplate) -> ProcessTemplateRecord:
    """ORM 登记行 → 登记记录契约。

    Args:
        row: 模板登记行。

    Returns:
        ProcessTemplateRecord: 登记记录。
    """
    return ProcessTemplateRecord(
        id=int(row.id),
        product_key=str(row.product_key),
        template_key=str(row.template_key),
        template_version=str(row.template_version),
        definition_key=str(row.definition_key),
        name=str(row.name),
        content_hash=str(row.content_hash),
        import_status=str(row.import_status),
        process_id=int(row.process_id) if row.process_id is not None else None,
        imported_version=int(row.imported_version) if row.imported_version is not None else None,
        error_message=row.error_message,
        imported_at=row.imported_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_result(row: WfProcessTemplate, outcome: str) -> ProcessTemplateImportResult:
    """ORM 登记行 → 导入结果契约（登记记录 + 结果分类）。

    Args:
        row: 模板登记行。
        outcome: 结果分类（`imported` / `skipped`）。

    Returns:
        ProcessTemplateImportResult: 导入结果。
    """
    record = _to_record(row)
    if outcome == PROCESS_TEMPLATE_OUTCOME_SKIPPED:
        return ProcessTemplateImportResult(**record.model_dump(), outcome=PROCESS_TEMPLATE_OUTCOME_SKIPPED)
    return ProcessTemplateImportResult(**record.model_dump(), outcome=PROCESS_TEMPLATE_OUTCOME_IMPORTED)


def _augment_error_data(data: object, fields: ConcurrentStableDict[str, object]) -> Any:
    """合并异常原有数据与模板标识（规整为 JSON 内置容器）。

    Args:
        data: 原异常数据（映射或 None）。
        fields: 追加的模板标识字段。

    Returns:
        Any: 合并后的内置容器数据。
    """
    merged: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    if isinstance(data, Mapping):
        for key, value in cast("Mapping[object, object]", data).items():
            merged.set(str(key), value)
    for key, value in fields.items():
        merged.set(key, value)
    return normalize_collections(merged)


def _with_template_data(
    exc: WorkflowDefinitionInvalidError | WorkflowEngineError,
    fields: ConcurrentStableDict[str, object],
) -> WorkflowDefinitionInvalidError | WorkflowEngineError:
    """用原校验错误消息 + 追加模板标识重建同型异常。

    Args:
        exc: 原校验异常（60006 / 60009）。
        fields: 追加给 `data` 的模板标识字段。

    Returns:
        WorkflowDefinitionInvalidError | WorkflowEngineError: 重建异常。
    """
    data = _augment_error_data(exc.data, fields)
    if isinstance(exc, WorkflowDefinitionInvalidError):
        return WorkflowDefinitionInvalidError(exc.message, data=data)
    return WorkflowEngineError(exc.message, data=data)


def _require_template_updated(
    updated: WfProcessTemplate | None,
    fields: ConcurrentStableDict[str, object],
) -> WfProcessTemplate:
    """断言模板登记行更新命中并返回更新后行。

    Args:
        updated: 仓储更新返回值（None 表示行已并发消失）。
        fields: 模板标识字段（冲突数据）。

    Returns:
        WfProcessTemplate: 更新后的登记行。

    Raises:
        WorkflowDefinitionStateError: 目标行已不存在（60010 concurrent_conflict）。
    """
    if updated is None:
        raise _state_error("concurrent_conflict", "模板登记记录已被并发修改，请刷新后重试", fields)
    return updated


async def _ensure_mapping(
    repo: WfProcessTemplateRepository,
    product_key: str,
    template_key: str,
    definition_key: str,
    fields: ConcurrentStableDict[str, object],
) -> None:
    """校验同一产品同一模板键跨版本稳定映射同一 `definition_key`。

    Args:
        repo: 模板登记仓储。
        product_key: 来源产品键。
        template_key: 模板键。
        definition_key: 本次流程定义标识。
        fields: 模板标识字段（冲突数据）。

    Raises:
        WorkflowDefinitionStateError: 既有版本映射到不同定义标识（60010 template_mapping_conflict）。
    """
    existing_keys = await repo.list_definition_keys(product_key, template_key)
    for item in existing_keys:
        if item != definition_key:
            raise _state_error(
                "template_mapping_conflict",
                "同一模板键已映射到其他流程定义标识，禁止更改映射",
                fields,
            )


class ProcessTemplateService(BaseFrameworkObject):
    """业务流程模板登记服务（请求级：工作单元 + 校验器 + 发件箱 + 分布式锁）。"""

    def __init__(
        self,
        *,
        uow: UnitOfWork,
        validator: DefinitionValidator,
        outbox: BaseOutboxStore,
        lock: BaseDistributedLock,
        tenant: str | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        """初始化。

        Args:
            uow: 请求级工作单元（workflow 服务租户库）。
            validator: 定义校验器（复用 02_02 / 02_03 校验与预解析）。
            outbox: 事务性发件箱。
            lock: 分布式锁（与定义管理共用 `workflow:definition:{definition_key}` 锁键）。
            tenant: 当前租户编码（锁键租户位；可空）。
            clock: UTC 时钟（测试可注入固定时间）。
        """
        self._uow = uow
        self._session: DbSession = cast("DbSession", uow.session)
        self._validator = validator
        self._outbox = outbox
        self._lock = lock
        self._tenant = tenant
        self._clock = clock

    @asynccontextmanager
    async def _write_tx(self, definition_key: str) -> AsyncGenerator[WfProcessTemplateRepository]:
        """按定义键加锁并开启单写事务（并发冲突统一映射 60010 并回滚）。

        Args:
            definition_key: 流程定义标识（锁资源键；与定义管理写路径共用）。

        Yields:
            WfProcessTemplateRepository: 模板登记仓储（同写事务会话）。

        Raises:
            WorkflowDefinitionStateError: 锁竞争 / 乐观锁 / 唯一约束冲突（60010 concurrent_conflict）。
        """
        lock_key = build_lock_key(tenant=self._tenant, resource=f"workflow:definition:{definition_key}")
        try:
            async with (
                self._lock.hold(lock_key, ttl=TEMPLATE_LOCK_TTL, wait=TEMPLATE_LOCK_WAIT),
                self._uow.begin(),
            ):
                yield WfProcessTemplateRepository(self._session)
        except (ConcurrentConflictError, IntegrityError) as exc:
            _LOGGER.warning(
                "workflow_template_failed",
                definition_key=definition_key,
                error_code=WORKFLOW_DEFINITION_STATE_INVALID,
                reason="concurrent_conflict",
            )
            raise WorkflowDefinitionStateError(
                "流程模板登记并发冲突，请刷新后重试",
                data=_error_data("concurrent_conflict", definition_key=definition_key),
            ) from exc

    async def _find_template(
        self,
        product_key: str,
        template_key: str,
        template_version: str,
    ) -> WfProcessTemplate | None:
        """短读模板登记行（幂等 / 冲突预判用）。

        Args:
            product_key: 来源产品键。
            template_key: 模板键。
            template_version: 模板版本。

        Returns:
            WfProcessTemplate | None: 登记行；不存在返回 None。
        """
        async with self._uow.begin():
            return await WfProcessTemplateRepository(self._session).get_by_key(
                product_key, template_key, template_version
            )

    async def _record_failure(
        self,
        *,
        product_key: str,
        req: ProcessTemplateImportRequest,
        definition_key: str,
        content_hash: str,
        exc: WorkflowDefinitionInvalidError | WorkflowEngineError,
        started: float,
    ) -> ProcessTemplateImportResult | None:
        """记录模板导入失败（不触碰 `wf_process`；同键同摘要并发已导入则返回幂等结果）。

        Args:
            product_key: 来源产品键。
            req: 导入请求。
            definition_key: 流程定义标识。
            content_hash: 内容摘要。
            exc: 原校验异常（60006 / 60009）。
            started: 操作起始时间（`time.perf_counter`）。

        Returns:
            ProcessTemplateImportResult | None: 并发已导入时返回幂等跳过结果；已记录失败返回 None。

        Raises:
            WorkflowDefinitionStateError: 同键异摘要 / 映射冲突 / 并发冲突（60010）。
        """
        name = _resolve_name(req.name, "", definition_key)
        now = self._clock()
        failure_message = str(exc)[:_MAX_ERROR_MESSAGE]
        fields = _identity_fields(
            product_key,
            req.template_key,
            req.template_version,
            definition_key,
            content_hash,
        )
        fields.set("import_status", PROCESS_TEMPLATE_STATUS_FAILED)
        async with self._write_tx(definition_key) as repo:
            existing = await repo.get_by_key(product_key, req.template_key, req.template_version)
            if existing is not None:
                if str(existing.content_hash) != content_hash:
                    conflict_fields = _identity_fields(
                        product_key,
                        req.template_key,
                        req.template_version,
                        definition_key,
                        content_hash,
                    )
                    conflict_fields.set("existing_content_hash", str(existing.content_hash))
                    raise _state_error(
                        "template_hash_conflict",
                        "同模板版本内容摘要不一致，请递增模板版本",
                        conflict_fields,
                    )
                if str(existing.import_status) == PROCESS_TEMPLATE_STATUS_IMPORTED:
                    result = _to_result(existing, PROCESS_TEMPLATE_OUTCOME_SKIPPED)
                    _LOGGER.info(
                        "workflow_template_skipped",
                        product_key=product_key,
                        template_key=req.template_key,
                        template_version=req.template_version,
                        definition_key=definition_key,
                        outcome=PROCESS_TEMPLATE_OUTCOME_SKIPPED,
                        duration_ms=int((time.perf_counter() - started) * 1000),
                    )
                    return result
            await _ensure_mapping(repo, product_key, req.template_key, definition_key, fields)
            if existing is None:
                await repo.create(
                    product_key=product_key,
                    template_key=req.template_key,
                    template_version=req.template_version,
                    definition_key=definition_key,
                    name=name,
                    content_hash=content_hash,
                    import_status=PROCESS_TEMPLATE_STATUS_FAILED,
                    process_id=None,
                    imported_version=None,
                    error_message=failure_message,
                    imported_at=now,
                )
            else:
                updated = await repo.update(
                    int(existing.id),
                    definition_key=definition_key,
                    name=name,
                    import_status=PROCESS_TEMPLATE_STATUS_FAILED,
                    process_id=None,
                    imported_version=None,
                    error_message=failure_message,
                    imported_at=now,
                )
                _require_template_updated(updated, fields)
        _LOGGER.warning(
            "workflow_template_import_failed",
            product_key=product_key,
            template_key=req.template_key,
            template_version=req.template_version,
            definition_key=definition_key,
            error_code=int(exc.code),
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        return None

    async def import_template(
        self,
        product_key: str,
        req: ProcessTemplateImportRequest,
    ) -> ProcessTemplateImportResult:
        """登记并导入产品自持业务流程模板（幂等；草稿或直接发布）。

        Args:
            product_key: 来源产品键（调用方服务身份）。
            req: 模板导入请求。

        Returns:
            ProcessTemplateImportResult: 登记记录与结果分类（`imported` / `skipped`）。

        Raises:
            WorkflowDefinitionInvalidError: BPMN 校验失败（60006；已落 failed 登记行）。
            WorkflowEngineError: 预解析超时（60009；已落 failed 登记行）。
            WorkflowDefinitionStateError: 摘要 / 映射 / 草稿 / 并发冲突（60010）。
        """
        started = time.perf_counter()
        definition_key = req.definition_key or req.template_key
        content_hash = _content_hash(req.bpmn_xml)
        outer_existing = await self._find_template(product_key, req.template_key, req.template_version)
        if outer_existing is not None:
            if str(outer_existing.content_hash) != content_hash:
                conflict_fields = _identity_fields(
                    product_key,
                    req.template_key,
                    req.template_version,
                    definition_key,
                    content_hash,
                )
                conflict_fields.set("existing_content_hash", str(outer_existing.content_hash))
                raise _state_error(
                    "template_hash_conflict",
                    "同模板版本内容摘要不一致，请递增模板版本",
                    conflict_fields,
                )
            if str(outer_existing.import_status) == PROCESS_TEMPLATE_STATUS_IMPORTED:
                result = _to_result(outer_existing, PROCESS_TEMPLATE_OUTCOME_SKIPPED)
                _LOGGER.info(
                    "workflow_template_skipped",
                    product_key=product_key,
                    template_key=req.template_key,
                    template_version=req.template_version,
                    definition_key=definition_key,
                    outcome=PROCESS_TEMPLATE_OUTCOME_SKIPPED,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                )
                return result

        try:
            parsed = await self._validator.validate(req.bpmn_xml, definition_key=definition_key)
        except (WorkflowDefinitionInvalidError, WorkflowEngineError) as exc:
            concurrent = await self._record_failure(
                product_key=product_key,
                req=req,
                definition_key=definition_key,
                content_hash=content_hash,
                exc=exc,
                started=started,
            )
            if concurrent is not None:
                return concurrent
            failure_fields = _identity_fields(
                product_key,
                req.template_key,
                req.template_version,
                definition_key,
                content_hash,
            )
            failure_fields.set("import_status", PROCESS_TEMPLATE_STATUS_FAILED)
            raise _with_template_data(exc, failure_fields) from exc

        name = _resolve_name(req.name, parsed.name, definition_key)
        remark = _optional_text(req.remark)
        now = self._clock()
        template_row: WfProcessTemplate
        outcome: str
        async with self._write_tx(definition_key) as repo:
            existing = await repo.get_by_key(product_key, req.template_key, req.template_version)
            if existing is not None:
                if str(existing.content_hash) != content_hash:
                    conflict_fields = _identity_fields(
                        product_key,
                        req.template_key,
                        req.template_version,
                        definition_key,
                        content_hash,
                    )
                    conflict_fields.set("existing_content_hash", str(existing.content_hash))
                    raise _state_error(
                        "template_hash_conflict",
                        "同模板版本内容摘要不一致，请递增模板版本",
                        conflict_fields,
                    )
                if str(existing.import_status) == PROCESS_TEMPLATE_STATUS_IMPORTED:
                    skipped = _to_result(existing, PROCESS_TEMPLATE_OUTCOME_SKIPPED)
                    _LOGGER.info(
                        "workflow_template_skipped",
                        product_key=product_key,
                        template_key=req.template_key,
                        template_version=req.template_version,
                        definition_key=definition_key,
                        outcome=PROCESS_TEMPLATE_OUTCOME_SKIPPED,
                        duration_ms=int((time.perf_counter() - started) * 1000),
                    )
                    return skipped
            fields = _identity_fields(
                product_key,
                req.template_key,
                req.template_version,
                definition_key,
                content_hash,
            )
            await _ensure_mapping(repo, product_key, req.template_key, definition_key, fields)
            process_repo = WfProcessRepository(self._session)
            draft = await process_repo.get_draft(definition_key)
            if draft is not None:
                draft_fields = _identity_fields(
                    product_key,
                    req.template_key,
                    req.template_version,
                    definition_key,
                    content_hash,
                )
                draft_fields.set("draft_definition_version", int(draft.definition_version))
                raise _state_error(
                    "draft_conflict",
                    "流程定义存在未发布草稿，请先发布或删除草稿后再导入新模板版本",
                    draft_fields,
                )
            next_version = await process_repo.next_definition_version(definition_key)
            process_row: WfProcess
            if req.publish:
                process_row = await process_repo.create(
                    definition_key=definition_key,
                    name=name,
                    bpmn_xml=req.bpmn_xml,
                    definition_version=next_version,
                    status=PROCESS_STATUS_PUBLISHED,
                    published_at=now,
                    offline_at=None,
                    remark=remark,
                )
                await self._outbox.enqueue(
                    self._session,
                    EventEnvelope(
                        event_type="wf.process.deployed",
                        payload=_event_payload(definition_key, next_version),
                        tenant_id=current_tenant_id_str(),
                        trace_id=get_current_trace_id(),
                        aggregate_key=definition_key,
                    ),
                )
            else:
                process_row = await process_repo.create(
                    definition_key=definition_key,
                    name=name,
                    bpmn_xml=req.bpmn_xml,
                    definition_version=next_version,
                    status=PROCESS_STATUS_DRAFT,
                    published_at=None,
                    offline_at=None,
                    remark=remark,
                )
            if existing is None:
                template_row = await repo.create(
                    product_key=product_key,
                    template_key=req.template_key,
                    template_version=req.template_version,
                    definition_key=definition_key,
                    name=name,
                    content_hash=content_hash,
                    import_status=PROCESS_TEMPLATE_STATUS_IMPORTED,
                    process_id=int(process_row.id),
                    imported_version=next_version,
                    error_message=None,
                    imported_at=now,
                )
            else:
                updated = await repo.update(
                    int(existing.id),
                    definition_key=definition_key,
                    name=name,
                    content_hash=content_hash,
                    import_status=PROCESS_TEMPLATE_STATUS_IMPORTED,
                    process_id=int(process_row.id),
                    imported_version=next_version,
                    error_message=None,
                    imported_at=now,
                )
                template_row = _require_template_updated(updated, fields)
            outcome = PROCESS_TEMPLATE_OUTCOME_IMPORTED
        result = _to_result(template_row, outcome)
        _LOGGER.info(
            "workflow_template_imported",
            product_key=product_key,
            template_key=req.template_key,
            template_version=req.template_version,
            definition_key=definition_key,
            outcome=outcome,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        return result

    async def list_templates(
        self,
        query: BasePageQuery,
        *,
        product_key: str | None = None,
        template_key: str | None = None,
        definition_key: str | None = None,
        template_version: str | None = None,
        import_status: str | None = None,
    ) -> BasePageResponse[ProcessTemplateRecord]:
        """分页查询模板登记记录（来源 / 版本 / 摘要 / 导入结果）。

        Args:
            query: 分页与排序请求。
            product_key: 来源产品键精确筛选。
            template_key: 模板键精确筛选。
            definition_key: 流程定义标识精确筛选。
            template_version: 模板版本精确筛选。
            import_status: 导入状态精确筛选（`imported` / `failed`）。

        Returns:
            BasePageResponse[ProcessTemplateRecord]: 登记记录分页。

        Raises:
            ParamError: 导入状态不在闭集内（10001）。
        """
        if import_status is not None and import_status not in PROCESS_TEMPLATE_STATUSES:
            raise ParamError(f"模板登记状态非法：{import_status}")
        async with self._uow.begin():
            rows, total = await WfProcessTemplateRepository(self._session).page_filtered(
                query,
                product_key=product_key,
                template_key=template_key,
                definition_key=definition_key,
                template_version=template_version,
                import_status=import_status,
            )
            items = ConcurrentStableList(_to_record(row) for row in rows)
        return BasePageResponse[ProcessTemplateRecord](
            list=items,
            total=total,
            page=query.page,
            size=query.size,
        )

    async def get_template(self, template_id: int) -> ProcessTemplateRecord:
        """按主键取模板登记详情。

        Args:
            template_id: 登记行主键。

        Returns:
            ProcessTemplateRecord: 登记记录。

        Raises:
            WorkflowDefinitionNotFoundError: 登记记录不存在或已软删（60001）。
        """
        async with self._uow.begin():
            row = await WfProcessTemplateRepository(self._session).get_by_id(template_id)
            if row is None:
                raise WorkflowDefinitionNotFoundError(
                    "模板登记记录不存在",
                    data=_error_data("template_not_found", template_id=template_id),
                )
            return _to_record(row)
