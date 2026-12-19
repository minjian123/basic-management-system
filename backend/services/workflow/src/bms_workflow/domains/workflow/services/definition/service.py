"""流程定义管理服务：草稿保存 / 发布 / 详情历史 / 下架 / 删除保护与并发幂等。

事务边界（02_01 详细设计 §6 / §9）：
- 写操作按 `definition_key` 经平台分布式锁串行 + 工作单元单写事务 + 主键/版本/状态条件更新；
  锁未取到、乐观锁与唯一约束冲突统一回滚并映射 `WorkflowDefinitionStateError(60010)`；
- 保存草稿与发布前经 `DefinitionValidator` 预解析（锁外执行，锁内只做数据库写与发件箱入队）；
- 发布成功同事务写 `wf.process.deployed` 事件（负载 `definition_key` + 字符串 `version`）；
- 删除受 `wf_instance.process_id` 引用保护（任意未删实例含终态），引用中返回 60007；
- 自然幂等：重复保存覆盖同草稿、重复发布/下架返回当前状态、重复删除幂等成功。
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator, Callable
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
    WorkflowDefinitionNotFoundError,
    WorkflowDefinitionReferencedError,
    WorkflowDefinitionStateError,
)
from bms_workflow.domains.workflow.models.process import WfProcess
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.schemas.process import (
    PROCESS_STATUS_DRAFT,
    PROCESS_STATUS_OFFLINE,
    PROCESS_STATUS_PUBLISHED,
    PROCESS_STATUSES,
    ProcessDefinitionDetail,
    ProcessDefinitionListItem,
    ProcessDefinitionSaveRequest,
)
from bms_workflow.domains.workflow.services.definition.validator import DefinitionValidator

__all__ = ["ProcessDefinitionService"]

_LOGGER = get_logger("bms.workflow.definition")

DEFINITION_LOCK_TTL = 30
"""定义写操作分布式锁租约（秒）。"""

DEFINITION_LOCK_WAIT = 3.0
"""定义写操作锁等待（秒）。"""


def _error_data(reason: str, **extra: object) -> Any:
    """构造业务异常随附数据（原因 + 标识；规整为 JSON 内置容器）。

    Args:
        reason: 原因分类。
        **extra: 额外标识字段。

    Returns:
        Any: 数据映射（内置 dict，可被统一异常响应直接序列化）。
    """
    data = ConcurrentStableDict[str, object]()
    data.set("reason", reason)
    for key, value in extra.items():
        data.set(key, value)
    return normalize_collections(data)


def _resolve_name(explicit: str | None, parsed_name: str, fallback: str) -> str:
    """解析流程名称：显式名称 → 解析流程名 → 流程标识（截断 128）。

    Args:
        explicit: 请求显式名称（可空）。
        parsed_name: BPMN 解析名称。
        fallback: 兜底流程标识。

    Returns:
        str: 生效流程名称（≤128）。
    """
    if explicit is not None and explicit.strip():
        return explicit.strip()[:128]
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


def _to_item(row: WfProcess) -> ProcessDefinitionListItem:
    """ORM 行 → 版本摘要契约。

    Args:
        row: 流程定义行。

    Returns:
        ProcessDefinitionListItem: 版本摘要。
    """
    return ProcessDefinitionListItem(
        id=int(row.id),
        definition_key=str(row.definition_key),
        name=str(row.name),
        definition_version=int(row.definition_version),
        status=str(row.status),
        remark=row.remark,
        published_at=row.published_at,
        offline_at=row.offline_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_detail(row: WfProcess) -> ProcessDefinitionDetail:
    """ORM 行 → 版本详情契约（含 BPMN XML）。

    Args:
        row: 流程定义行。

    Returns:
        ProcessDefinitionDetail: 版本详情。
    """
    return ProcessDefinitionDetail(
        id=int(row.id),
        definition_key=str(row.definition_key),
        name=str(row.name),
        definition_version=int(row.definition_version),
        status=str(row.status),
        remark=row.remark,
        published_at=row.published_at,
        offline_at=row.offline_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
        bpmn_xml=str(row.bpmn_xml),
    )


def _event_payload(definition_key: str, definition_version: int) -> ConcurrentStableDict[str, object]:
    """构造 `wf.process.deployed` 事件负载（契约字段 `version` 为字符串）。

    Args:
        definition_key: 流程标识。
        definition_version: 版本号。

    Returns:
        ConcurrentStableDict[str, object]: 事件负载。
    """
    payload = ConcurrentStableDict[str, object]()
    payload.set("definition_key", definition_key)
    payload.set("version", str(definition_version))
    return payload


def _require_updated(
    updated: WfProcess | None,
    *,
    definition_key: str,
    definition_version: int,
    reason: str,
    message: str,
) -> WfProcess:
    """断言更新命中并返回更新后行（并发消失映射 60010）。

    Args:
        updated: 仓储更新返回值（None 表示目标行已不存在）。
        definition_key: 流程标识。
        definition_version: 版本号。
        reason: 错误原因分类。
        message: 错误消息。

    Returns:
        WfProcess: 更新后的定义行。

    Raises:
        WorkflowDefinitionStateError: 目标行已不存在（60010）。
    """
    if updated is None:
        raise WorkflowDefinitionStateError(
            message,
            data=_error_data(
                reason,
                definition_key=definition_key,
                definition_version=definition_version,
            ),
        )
    return updated


def _log_event(
    event: str,
    definition_key: str,
    definition_version: int,
    started: float,
    *,
    result_value: str,
) -> None:
    """记录定义管理成功事件（不记录 XML 全文与变量）。

    Args:
        event: 事件名。
        definition_key: 流程标识。
        definition_version: 版本号。
        started: 操作起始时间（`time.perf_counter`）。
        result_value: 结果分类。
    """
    _LOGGER.info(
        event,
        definition_key=definition_key,
        definition_version=definition_version,
        result=result_value,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


class ProcessDefinitionService(BaseFrameworkObject):
    """流程定义管理服务（请求级：工作单元 + 校验器 + 发件箱 + 分布式锁）。"""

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
            validator: 定义校验器（预解析）。
            outbox: 事务性发件箱。
            lock: 分布式锁（按定义键串行）。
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
    async def _write_tx(self, definition_key: str) -> AsyncGenerator[WfProcessRepository]:
        """按定义键加锁并开启单写事务（并发冲突统一映射 60010 并回滚）。

        Args:
            definition_key: 流程标识（锁资源键）。

        Yields:
            WfProcessRepository: 定义仓储（同写事务会话）。

        Raises:
            WorkflowDefinitionStateError: 锁竞争 / 乐观锁 / 唯一约束冲突（60010，`concurrent_conflict`）。
        """
        lock_key = build_lock_key(tenant=self._tenant, resource=f"workflow:definition:{definition_key}")
        try:
            async with (
                self._lock.hold(lock_key, ttl=DEFINITION_LOCK_TTL, wait=DEFINITION_LOCK_WAIT),
                self._uow.begin(),
            ):
                yield WfProcessRepository(self._session)
        except (ConcurrentConflictError, IntegrityError) as exc:
            _LOGGER.warning(
                "workflow_definition_failed",
                definition_key=definition_key,
                error_code=WORKFLOW_DEFINITION_STATE_INVALID,
                reason="concurrent_conflict",
            )
            raise WorkflowDefinitionStateError(
                "流程定义并发更新冲突，请刷新后重试",
                data=_error_data("concurrent_conflict", definition_key=definition_key),
            ) from exc

    async def _resolve_without_draft(
        self,
        repo: WfProcessRepository,
        definition_key: str,
    ) -> ProcessDefinitionDetail:
        """无草稿时解析发布结果：无记录 60001 / 最新已发布幂等返回 / 下架报 60010。

        Args:
            repo: 定义仓储（当前事务会话）。
            definition_key: 流程标识。

        Returns:
            ProcessDefinitionDetail: 最新已发布版本详情（幂等结果）。

        Raises:
            WorkflowDefinitionNotFoundError: 该流程无任何未删版本（60001）。
            WorkflowDefinitionStateError: 最新版本非已发布（`no_draft`，60010）。
        """
        latest = await repo.get_latest(definition_key)
        if latest is None:
            raise WorkflowDefinitionNotFoundError(
                "流程定义不存在",
                data=_error_data("definition_not_found", definition_key=definition_key),
            )
        if latest.status != PROCESS_STATUS_PUBLISHED:
            raise WorkflowDefinitionStateError(
                "当前无可发布草稿",
                data=_error_data("no_draft", definition_key=definition_key),
            )
        return _to_detail(latest)

    async def list_definitions(
        self,
        query: BasePageQuery,
        *,
        definition_key: str | None = None,
        keyword: str | None = None,
        status: str | None = None,
        definition_version: int | None = None,
    ) -> BasePageResponse[ProcessDefinitionListItem]:
        """流程定义版本分页列表（跨流程，支持键/关键字/状态/版本筛选）。

        Args:
            query: 分页与排序请求。
            definition_key: 流程标识精确筛选。
            keyword: 流程标识 / 名称模糊筛选。
            status: 状态筛选（`draft` / `published` / `offline`）。
            definition_version: 版本号精确筛选。

        Returns:
            BasePageResponse[ProcessDefinitionListItem]: 分页版本摘要。

        Raises:
            ParamError: 状态不在闭集内（10001）。
        """
        if status is not None and status not in PROCESS_STATUSES:
            raise ParamError(f"流程定义状态非法：{status}")
        async with self._uow.begin():
            rows, total = await WfProcessRepository(self._session).page_filtered(
                query,
                definition_key=definition_key,
                keyword=keyword,
                status=status,
                definition_version=definition_version,
            )
            items = ConcurrentStableList(_to_item(row) for row in rows)
        return BasePageResponse[ProcessDefinitionListItem](
            list=items,
            total=total,
            page=query.page,
            size=query.size,
        )

    async def save_draft(self, req: ProcessDefinitionSaveRequest) -> ProcessDefinitionDetail:
        """保存流程定义草稿（同 `definition_key` 覆盖唯一草稿；无草稿占 `max+1` 新建）。

        Args:
            req: 保存草稿请求。

        Returns:
            ProcessDefinitionDetail: 保存后的草稿详情。

        Raises:
            WorkflowDefinitionInvalidError: XML 空 / 超 60000 字节 / 解析失败（60006）。
            WorkflowDefinitionStateError: 并发冲突（60010）或草稿并发消失。
        """
        started = time.perf_counter()
        parsed = await self._validator.validate(req.bpmn_xml, definition_key=req.definition_key)
        name = _resolve_name(req.name, parsed.name, req.definition_key)
        remark = _optional_text(req.remark)
        async with self._write_tx(req.definition_key) as repo:
            draft = await repo.get_draft(req.definition_key)
            if draft is not None:
                updated = await repo.update(
                    int(draft.id),
                    name=name,
                    bpmn_xml=req.bpmn_xml,
                    remark=remark,
                )
                row = _require_updated(
                    updated,
                    definition_key=req.definition_key,
                    definition_version=int(draft.definition_version),
                    reason="state_not_allowed",
                    message="流程定义草稿已不存在",
                )
            else:
                next_version = await repo.next_definition_version(req.definition_key)
                row = await repo.create(
                    definition_key=req.definition_key,
                    name=name,
                    bpmn_xml=req.bpmn_xml,
                    definition_version=next_version,
                    status=PROCESS_STATUS_DRAFT,
                    published_at=None,
                    offline_at=None,
                    remark=remark,
                )
        _log_event(
            "workflow_definition_saved",
            req.definition_key,
            int(row.definition_version),
            started,
            result_value="ok",
        )
        return _to_detail(row)

    async def deploy(self, definition_key: str) -> ProcessDefinitionDetail:
        """发布流程当前草稿（原地 `draft → published`，同事务写 `wf.process.deployed`）。

        Args:
            definition_key: 流程标识。

        Returns:
            ProcessDefinitionDetail: 发布后详情（或无草稿已发布时的幂等详情）。

        Raises:
            WorkflowDefinitionInvalidError: 草稿 XML 再次预解析失败（60006）。
            WorkflowDefinitionNotFoundError: 定义不存在（60001）。
            WorkflowDefinitionStateError: 无可发布草稿 / 并发冲突（60010）。
        """
        started = time.perf_counter()
        draft: WfProcess | None = None
        async with self._uow.begin():
            repo = WfProcessRepository(self._session)
            draft = await repo.get_draft(definition_key)
            if draft is None:
                detail = await self._resolve_without_draft(repo, definition_key)
                _log_event(
                    "workflow_definition_deployed",
                    definition_key,
                    detail.definition_version,
                    started,
                    result_value="idempotent",
                )
                return detail
        draft_id = int(draft.id)
        draft_row_version = int(draft.version)
        draft_definition_version = int(draft.definition_version)
        parsed = await self._validator.validate(
            str(draft.bpmn_xml),
            definition_key=definition_key,
            definition_version=draft_definition_version,
        )
        resolved_name = _resolve_name(draft.name, parsed.name, definition_key)
        target: ProcessDefinitionDetail | None = None
        outcome = ""
        async with self._write_tx(definition_key) as repo:
            fresh = await repo.get_draft(definition_key)
            if fresh is None:
                target = await self._resolve_without_draft(repo, definition_key)
                outcome = "idempotent"
            elif int(fresh.version) != draft_row_version:
                raise WorkflowDefinitionStateError(
                    "流程定义已被并发修改，请刷新后重试",
                    data=_error_data(
                        "concurrent_conflict",
                        definition_key=definition_key,
                        definition_version=draft_definition_version,
                    ),
                )
            else:
                now = self._clock()
                updated = await repo.update(
                    draft_id,
                    status=PROCESS_STATUS_PUBLISHED,
                    published_at=now,
                    offline_at=None,
                    name=resolved_name,
                )
                published_row = _require_updated(
                    updated,
                    definition_key=definition_key,
                    definition_version=draft_definition_version,
                    reason="concurrent_conflict",
                    message="流程定义已被并发修改，发布已回滚",
                )
                await self._outbox.enqueue(
                    self._session,
                    EventEnvelope(
                        event_type="wf.process.deployed",
                        payload=_event_payload(definition_key, draft_definition_version),
                        tenant_id=current_tenant_id_str(),
                        trace_id=get_current_trace_id(),
                        aggregate_key=definition_key,
                    ),
                )
                target = _to_detail(published_row)
                outcome = "deployed"
        assert target is not None  # 两个分支均赋值或已抛错；供类型收窄
        _log_event(
            "workflow_definition_deployed",
            definition_key,
            target.definition_version,
            started,
            result_value=outcome,
        )
        return target

    async def get_definition(
        self,
        definition_key: str,
        definition_version: int | None = None,
    ) -> ProcessDefinitionDetail:
        """取流程定义详情（缺省最大版本行；指定版本取历史只读行）。

        Args:
            definition_key: 流程标识。
            definition_version: 版本号（None 取最大版本行）。

        Returns:
            ProcessDefinitionDetail: 版本详情（含 BPMN XML）。

        Raises:
            WorkflowDefinitionNotFoundError: 定义版本不存在（60001）。
        """
        async with self._uow.begin():
            repo = WfProcessRepository(self._session)
            row = (
                await repo.get_by_key_version(definition_key, definition_version)
                if definition_version is not None
                else await repo.get_latest(definition_key)
            )
            if row is None:
                raise WorkflowDefinitionNotFoundError(
                    "流程定义不存在",
                    data=_error_data(
                        "definition_not_found",
                        definition_key=definition_key,
                        definition_version=definition_version,
                    ),
                )
            return _to_detail(row)

    async def list_versions(self, definition_key: str) -> ConcurrentStableList[ProcessDefinitionListItem]:
        """取流程标识下全部未删版本摘要（按版本号倒序、只读）。

        Args:
            definition_key: 流程标识。

        Returns:
            ConcurrentStableList[ProcessDefinitionListItem]: 版本摘要清单。

        Raises:
            WorkflowDefinitionNotFoundError: 该流程无未删版本行（60001）。
        """
        async with self._uow.begin():
            rows = await WfProcessRepository(self._session).list_versions(definition_key)
            if not rows:
                raise WorkflowDefinitionNotFoundError(
                    "流程定义不存在",
                    data=_error_data("definition_not_found", definition_key=definition_key),
                )
            return ConcurrentStableList(_to_item(row) for row in rows)

    async def offline(self, definition_key: str, definition_version: int) -> ProcessDefinitionListItem:
        """下架已发布版本（幂等；不改实例 / 快照；草稿不可下架）。

        Args:
            definition_key: 流程标识。
            definition_version: 版本号。

        Returns:
            ProcessDefinitionListItem: 下架后的版本摘要。

        Raises:
            WorkflowDefinitionNotFoundError: 定义版本不存在（60001）。
            WorkflowDefinitionStateError: 草稿不可下架 / 并发冲突（60010）。
        """
        started = time.perf_counter()
        async with self._write_tx(definition_key) as repo:
            row = await repo.get_by_key_version(definition_key, definition_version)
            if row is None:
                raise WorkflowDefinitionNotFoundError(
                    "流程定义不存在",
                    data=_error_data(
                        "definition_not_found",
                        definition_key=definition_key,
                        definition_version=definition_version,
                    ),
                )
            if row.status == PROCESS_STATUS_OFFLINE:
                result = _to_item(row)
            elif row.status == PROCESS_STATUS_PUBLISHED:
                updated = await repo.update(
                    int(row.id),
                    status=PROCESS_STATUS_OFFLINE,
                    offline_at=self._clock(),
                )
                offlined = _require_updated(
                    updated,
                    definition_key=definition_key,
                    definition_version=definition_version,
                    reason="concurrent_conflict",
                    message="流程定义已被并发修改，下架已回滚",
                )
                result = _to_item(offlined)
            else:
                raise WorkflowDefinitionStateError(
                    "草稿不可下架，请先发布",
                    data=_error_data(
                        "state_not_allowed",
                        definition_key=definition_key,
                        definition_version=definition_version,
                    ),
                )
        _log_event(
            "workflow_definition_offlined",
            definition_key,
            definition_version,
            started,
            result_value=result.status,
        )
        return result

    async def delete(self, definition_key: str, definition_version: int) -> None:
        """软删除流程定义版本（被任何未删实例引用返回 60007；重复删除幂等成功）。

        Args:
            definition_key: 流程标识。
            definition_version: 版本号。

        Raises:
            WorkflowDefinitionNotFoundError: 定义版本从未存在（60001）。
            WorkflowDefinitionReferencedError: 被未删流程实例引用（60007）。
            WorkflowDefinitionStateError: 并发冲突（60010）。
        """
        started = time.perf_counter()
        outcome = ""
        async with self._write_tx(definition_key) as repo:
            row = await repo.get_by_key_version(definition_key, definition_version)
            if row is None:
                any_row = await repo.get_any_by_key_version(definition_key, definition_version)
                if any_row is None:
                    raise WorkflowDefinitionNotFoundError(
                        "流程定义不存在",
                        data=_error_data(
                            "definition_not_found",
                            definition_key=definition_key,
                            definition_version=definition_version,
                        ),
                    )
                outcome = "idempotent"
            else:
                if await WfInstanceRepository(self._session).exists_for_process(int(row.id)):
                    raise WorkflowDefinitionReferencedError(
                        "流程定义已被流程实例引用，不可删除",
                        data=_error_data(
                            "referenced",
                            definition_key=definition_key,
                            definition_version=definition_version,
                            process_id=int(row.id),
                        ),
                    )
                deleted = await repo.soft_delete(int(row.id))
                if not deleted:
                    raise WorkflowDefinitionStateError(
                        "流程定义已被并发修改，删除已回滚",
                        data=_error_data(
                            "concurrent_conflict",
                            definition_key=definition_key,
                            definition_version=definition_version,
                        ),
                    )
                outcome = "deleted"
        _log_event(
            "workflow_definition_deleted",
            definition_key,
            definition_version,
            started,
            result_value=outcome,
        )
