"""备份任务管理服务（05_01）：任务 CRUD / 启停 / 手动触发。

- **校验与错误码**：业务校验 `ParamError`（10001）；cron 复用 `TaskCronInvalidError`（70002）；
  重名 `BackupTaskExistsError`（94001）；不存在 `NotFoundError`（10002）；乐观锁 `ConcurrentConflictError`（10004）；
  执行中 `BackupAlreadyRunningError`（94002）；限流 `RateLimitError`（10005）；
  Redis 不可用 `RedisUnavailableError`（10012）；
- **手动触发顺序**：幂等键前置占用（结果回放 / 处理中 94002）→ 用户维度限流（5 次 / 60 秒）→
  同任务短分布式锁（30 秒、`wait=0`）→ 事务（任务存在 / `running` 检查 / 写 `sys_backup_log` /
  更新 `last_run_at` / 提交 `platform.backup.run`）→ 保存首次结果 / 释放锁与幂等键；
- **作业负载**：`{task_id, log_id, idempotency_key, trigger_source}`；作业提交幂等键 `backup:job:{task_id}:{log_id}`。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast

from sqlalchemy.exc import IntegrityError

from bms_core.config.backup_config import BackupConfig
from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import BackupSettings, get_settings
from bms_core.core.exceptions import (
    BackupAlreadyRunningError,
    BackupTaskExistsError,
    ConcurrentConflictError,
    NotFoundError,
    ParamError,
    RedisUnavailableError,
)
from bms_core.core.logging import get_logger
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.idempotency.base import IdempotencyStore, build_idempotency_key
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.spec import JobSubmission
from bms_core.lock.base import BaseDistributedLock, build_lock_key
from bms_core.models.platform.backup import (
    BACKUP_LOG_STATUS_RUNNING,
    BACKUP_TARGETS,
    BACKUP_TASK_STATUS_DISABLED,
    BACKUP_TASK_STATUS_ENABLED,
    BACKUP_TRIGGER_MANUAL,
    SysBackupLog,
    SysBackupTask,
)
from bms_core.ratelimit.base import BaseRateLimiter, RateLimitRule, build_rate_limit_key
from bms_core.tasks.cron import next_fire, parse_cron
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from bms_platform.domains.backup.schemas.backup import (
    BackupTaskCreateRequest,
    BackupTaskItem,
    BackupTaskPage,
    BackupTaskUpdateRequest,
    BackupTriggerResult,
)

__all__ = [
    "BACKUP_RUN_JOB_TYPE",
    "BACKUP_TASK_LOCK_TTL",
    "BACKUP_TRIGGER_IDEMPOTENCY_TTL",
    "BACKUP_TRIGGER_RATE_LIMIT",
    "BACKUP_TRIGGER_RATE_WINDOW",
    "BackupTaskService",
    "backup_task_lock_key",
]

_LOGGER = get_logger("bms")

BACKUP_RUN_JOB_TYPE = "platform.backup.run"
"""备份执行作业类型（05_01 预登记，05_02 替换真实执行器）。"""

BACKUP_TASK_STATUSES = (BACKUP_TASK_STATUS_ENABLED, BACKUP_TASK_STATUS_DISABLED)
"""任务状态取值域。"""

BACKUP_TASK_LOCK_TTL = 30
"""同任务触发 / 派发短锁 TTL（秒）。"""

BACKUP_TRIGGER_IDEMPOTENCY_TTL = 86400
"""手动触发幂等结果保留时长（秒，24 小时）。"""

BACKUP_TRIGGER_RATE_LIMIT = 5
"""手动触发单用户限流阈值（次 / 窗口）。"""

BACKUP_TRIGGER_RATE_WINDOW = 60
"""手动触发限流窗口（秒）。"""

_NAME_MAX_LENGTH = 128
_REMARK_MAX_LENGTH = 4000
_RETENTION_MIN_DAYS = 1
_RETENTION_MAX_DAYS = 3650
_IDEMPOTENCY_KEY_MAX_LENGTH = 64
_IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]+$")


def backup_task_lock_key(task_id: int) -> str:
    """构造同任务触发 / 派发短分布式锁键。

    Args:
        task_id: 备份任务主键。

    Returns:
        str: 锁键（`bms:global:lock:backup:task:{task_id}`）。
    """
    return build_lock_key(tenant=None, resource=f"backup:task:{task_id}")


def _utc_now() -> datetime:
    """当前 UTC 时间（naive，与表列同形）。

    Returns:
        datetime: 当前时刻。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def _compute_next_run_at(cron: str, now: datetime) -> datetime:
    """按 cron 计算严格晚于当前时刻的下次到期时间（naive UTC）。

    Args:
        cron: 标准 5 段 cron 表达式。
        now: 当前时刻（naive UTC）。

    Returns:
        datetime: 下次到期时间（naive UTC）。

    Raises:
        TaskCronInvalidError: cron 语法非法或 4 年内永不触发（`70002`）。
    """
    spec = parse_cron(cron)
    return next_fire(spec, now.replace(tzinfo=UTC)).replace(tzinfo=None)


class BackupTaskService(BaseFrameworkObject):
    """备份任务管理与手动触发服务（事务边界由工作单元开启）。"""

    def __init__(
        self,
        task_repo: BackupTaskRepository,
        log_repo: BackupLogRepository,
        uow: UnitOfWork,
        *,
        runner: JobRunner,
        lock: BaseDistributedLock,
        idempotency: IdempotencyStore,
        limiter: BaseRateLimiter,
        config_source: BaseConfigSource | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """初始化。

        Args:
            task_repo: 任务仓储。
            log_repo: 执行记录仓储。
            uow: 平台库工作单元。
            runner: 作业提交器。
            lock: 分布式锁（同任务串行化）。
            idempotency: 幂等存储（前置去重 + 结果回放）。
            limiter: 限流器（手动触发收紧）。
            config_source: 系统参数取数来源（缺省回落 `[backup]`）。
            clock: 时钟（测试注入；缺省当前 UTC naive）。
        """
        self._tasks = task_repo
        self._logs = log_repo
        self._uow = uow
        self._runner = runner
        self._lock = lock
        self._idempotency = idempotency
        self._limiter = limiter
        self._config_source = config_source
        self._clock = clock if clock is not None else _utc_now

    async def page(
        self,
        *,
        page: int,
        size: int,
        name: str | None = None,
        status: str | None = None,
        target: str | None = None,
    ) -> BackupTaskPage:
        """分页查询备份任务（筛选 + 固定 id 倒序）。

        Args:
            page: 页码（从 1 起）。
            size: 每页条数。
            name: 名称关键字（模糊匹配）。
            status: 状态精确筛选。
            target: 目标精确筛选。

        Returns:
            BackupTaskPage: 分页结果。
        """
        async with self._uow.begin():
            rows, total = await self._tasks.page_filtered(page=page, size=size, name=name, status=status, target=target)
        items: ConcurrentStableList[BackupTaskItem] = ConcurrentStableList(
            BackupTaskItem.model_validate(row) for row in rows
        )
        return BackupTaskPage(list=items, total=total, page=page, size=size)

    async def create(self, request: BackupTaskCreateRequest) -> BackupTaskItem:
        """新增备份任务。

        Args:
            request: 新增请求。

        Returns:
            BackupTaskItem: 新建任务条目。

        Raises:
            ParamError: 名称 / 目标 / 保留期 / 状态 / 备注校验失败（`10001`）。
            TaskCronInvalidError: cron 非法或永不触发（`70002`）。
            BackupTaskExistsError: 同名任务已存在（`94001`）。
        """
        name = _validate_name(request.name)
        target = _validate_target(request.target)
        status = _validate_status(request.status)
        remark = _validate_remark(request.remark)
        now = self._clock()
        _compute_next_run_at(request.cron, now)
        if request.retention_days is None:
            config = await BackupConfig.load(self._config_source, defaults=_backup_settings())
            retention_days = _validate_retention(config.default_retention_days)
        else:
            retention_days = _validate_retention(request.retention_days)
        next_run_at = _compute_next_run_at(request.cron, now) if status == BACKUP_TASK_STATUS_ENABLED else None
        try:
            async with self._uow.begin():
                if await self._tasks.get_by_name(name) is not None:
                    raise BackupTaskExistsError(f"备份任务名称已存在：{name}")
                task = await self._tasks.add(
                    SysBackupTask(
                        name=name,
                        cron=request.cron.strip(),
                        target=target,
                        retention_days=retention_days,
                        status=status,
                        next_run_at=next_run_at,
                        last_run_at=None,
                        remark=remark,
                    )
                )
                item = BackupTaskItem.model_validate(task)
        except IntegrityError as exc:
            raise BackupTaskExistsError(f"备份任务名称已存在：{name}") from exc
        return item

    async def update(self, task_id: int, request: BackupTaskUpdateRequest) -> BackupTaskItem:
        """修改备份任务（乐观锁 `version`，含启停）。

        Args:
            task_id: 任务主键。
            request: 修改请求。

        Returns:
            BackupTaskItem: 修改后的任务条目。

        Raises:
            NotFoundError: 任务不存在 / 已软删（`10002`）。
            ConcurrentConflictError: 乐观锁版本不匹配（`10004`）。
            ParamError: 名称 / 目标 / 保留期 / 状态 / 备注校验失败（`10001`）。
            TaskCronInvalidError: cron 非法或永不触发（`70002`）。
            BackupTaskExistsError: 改名后与其它任务重名（`94001`）。
        """
        now = self._clock()
        async with self._uow.begin():
            task = await self._tasks.get(task_id)
            if task is None:
                raise NotFoundError(f"备份任务不存在：{task_id}")
            if request.version != task.version:
                raise ConcurrentConflictError(f"备份任务已被他人修改：{task_id}")
            name = _validate_name(request.name) if request.name is not None else task.name
            cron = request.cron.strip() if request.cron is not None else task.cron
            _compute_next_run_at(cron, now)
            target = _validate_target(request.target) if request.target is not None else task.target
            retention_days = (
                _validate_retention(request.retention_days)
                if request.retention_days is not None
                else task.retention_days
            )
            status = _validate_status(request.status) if request.status is not None else task.status
            remark = _validate_remark(request.remark) if request.remark is not None else task.remark
            if name != task.name and await self._tasks.get_by_name(name) is not None:
                raise BackupTaskExistsError(f"备份任务名称已存在：{name}")
            cron_changed = cron != task.cron
            if status == BACKUP_TASK_STATUS_DISABLED:
                next_run_at = None
            elif task.status != BACKUP_TASK_STATUS_ENABLED or cron_changed or task.next_run_at is None:
                next_run_at = _compute_next_run_at(cron, now)
            else:
                next_run_at = task.next_run_at
            values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
                {
                    "name": name,
                    "cron": cron,
                    "target": target,
                    "retention_days": retention_days,
                    "status": status,
                    "next_run_at": next_run_at,
                    "remark": remark,
                }
            )
            updated = await self._tasks.update_checked(
                task_id, expected_version=request.version, now=now, **dict(values)
            )
            if not updated:
                raise ConcurrentConflictError(f"备份任务已被他人修改：{task_id}")
            detail = await self._tasks.get(task_id)
            if detail is None:  # pragma: no cover - 同一事务内刚更新的未软删行必然可读
                raise NotFoundError(f"备份任务不存在：{task_id}")
            item = BackupTaskItem.model_validate(detail)
        return item

    async def trigger(
        self,
        task_id: int,
        *,
        idempotency_key: str | None = None,
        operator_id: int | None = None,
        tenant_id: str | None = None,
    ) -> BackupTriggerResult:
        """手动触发一次备份（写执行记录并提交 `platform.backup.run` 作业）。

        Args:
            task_id: 任务主键。
            idempotency_key: 请求头 `Idempotency-Key`（可选）。
            operator_id: 操作人主键（限流维度与日志用）。
            tenant_id: 当前租户主键字符串（限流键租户位）。

        Returns:
            BackupTriggerResult: 任务 / 执行记录 / 作业主键。

        Raises:
            ParamError: 幂等键形态非法（`10001`）。
            BackupAlreadyRunningError: 同任务执行中 / 处理中 / 锁被占（`94002`）。
            RateLimitError: 超出限流配额（`10005`）。
            RedisUnavailableError: 幂等存储或锁 Redis 不可用（`10012`）。
            NotFoundError: 任务不存在 / 已软删（`10002`）。
        """
        raw_key = _validate_idempotency_key(idempotency_key)
        header_idem_key = f"backup:run:{task_id}:{raw_key}" if raw_key else None
        idem_scope = build_idempotency_key(key=header_idem_key, tenant=None) if header_idem_key else None
        idem_claimed = False
        if idem_scope is not None:
            try:
                claimed = await self._idempotency.begin(idem_scope, ttl=BACKUP_TRIGGER_IDEMPOTENCY_TTL)
                if not claimed:
                    cached = await self._idempotency.load(idem_scope)
                    if cached is None:
                        raise BackupAlreadyRunningError("同一幂等键的触发正在处理中")
                    return BackupTriggerResult.model_validate(cached)
                idem_claimed = True
            except BackupAlreadyRunningError:
                raise
            except Exception as exc:
                _LOGGER.warning(
                    "backup_trigger_idempotency_unavailable",
                    task_id=task_id,
                    error_type=type(exc).__name__,
                )
                raise RedisUnavailableError("备份触发幂等存储不可用") from exc
        try:
            await self._check_rate_limit(operator_id=operator_id, tenant_id=tenant_id)
            token = await self._acquire_lock(task_id)
            try:
                result = await self._trigger_in_transaction(task_id, header_idem_key=header_idem_key)
            finally:
                await self._release_lock(task_id, token)
            if idem_scope is not None:
                try:
                    await self._idempotency.save(
                        idem_scope,
                        result.model_dump(mode="json"),
                        ttl=BACKUP_TRIGGER_IDEMPOTENCY_TTL,
                    )
                    idem_claimed = False
                except Exception as exc:  # 业务已提交：缓存写失败只告警并释放占位
                    _LOGGER.warning(
                        "backup_trigger_idempotency_save_failed",
                        task_id=task_id,
                        error_type=type(exc).__name__,
                    )
                    await self._safe_release_idempotency(idem_scope)
                    idem_claimed = False
            _LOGGER.info(
                "backup_task_triggered",
                task_id=task_id,
                log_id=result.log_id,
                job_id=result.job_id,
                operator_id=operator_id,
            )
            return result
        finally:
            if idem_claimed and idem_scope is not None:
                await self._safe_release_idempotency(idem_scope)

    async def _trigger_in_transaction(
        self,
        task_id: int,
        *,
        header_idem_key: str | None,
    ) -> BackupTriggerResult:
        """事务内校验任务 / 检查执行中 / 写记录并提交作业。

        Args:
            task_id: 任务主键。
            header_idem_key: 请求头命名空间幂等键（未携带为 None）。

        Returns:
            BackupTriggerResult: 触发结果。
        """
        now = self._clock()
        async with self._uow.begin():
            task = await self._tasks.get(task_id)
            if task is None:
                raise NotFoundError(f"备份任务不存在：{task_id}")
            if await self._logs.has_running(task_id):
                raise BackupAlreadyRunningError(f"备份任务正在执行：{task_id}")
            log = await self._logs.add(
                SysBackupLog(
                    task_id=task_id,
                    target=task.target,
                    trigger_source=BACKUP_TRIGGER_MANUAL,
                    status=BACKUP_LOG_STATUS_RUNNING,
                )
            )
            log_id = int(log.id)
            await self._tasks.touch_last_run(task_id, now)
            payload_idem_key = header_idem_key or f"backup:run:{task_id}:{log_id}"
            payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
                {
                    "task_id": task_id,
                    "log_id": log_id,
                    "idempotency_key": payload_idem_key,
                    "trigger_source": BACKUP_TRIGGER_MANUAL,
                }
            )
            session = cast("DbSession", self._uow.session)
            job = await self._runner.submit(
                session,
                JobSubmission(
                    job_type=BACKUP_RUN_JOB_TYPE,
                    payload=payload,
                    idempotency_key=f"backup:job:{task_id}:{log_id}",
                ),
                tenant_id=None,
            )
            result = BackupTriggerResult(task_id=task_id, log_id=log_id, job_id=int(job.id))
        return result

    async def _check_rate_limit(self, *, operator_id: int | None, tenant_id: str | None) -> None:
        """按登录用户维度收紧手动触发限流。

        Args:
            operator_id: 操作人主键（缺省回落 anonymous）。
            tenant_id: 当前租户主键字符串。
        """
        target = str(operator_id) if operator_id is not None else "anonymous"
        key = build_rate_limit_key(dimension="user", target=target, tenant=tenant_id)
        await self._limiter.require(
            key,
            RateLimitRule(limit=BACKUP_TRIGGER_RATE_LIMIT, window=BACKUP_TRIGGER_RATE_WINDOW),
        )

    async def _acquire_lock(self, task_id: int) -> str:
        """获取同任务短分布式锁（未获锁即 94002；Redis 不可用 10012）。

        Args:
            task_id: 任务主键。

        Returns:
            str: 锁令牌。

        Raises:
            BackupAlreadyRunningError: 同任务触发 / 派发临界区被占用（`94002`）。
            RedisUnavailableError: 分布式锁 Redis 不可用（`10012`）。
        """
        try:
            token = await self._lock.acquire(backup_task_lock_key(task_id), ttl=BACKUP_TASK_LOCK_TTL, wait=0.0)
        except Exception as exc:
            _LOGGER.warning("backup_task_lock_unavailable", task_id=task_id, error_type=type(exc).__name__)
            raise RedisUnavailableError("备份任务分布式锁不可用") from exc
        if token is None:
            raise BackupAlreadyRunningError(f"备份任务正在触发或执行：{task_id}")
        return token

    async def _release_lock(self, task_id: int, token: str) -> None:
        """释放同任务短锁（释放失败只告警，不改变已定结果）。

        Args:
            task_id: 任务主键。
            token: 锁令牌。
        """
        try:
            await self._lock.release(backup_task_lock_key(task_id), token)
        except Exception as exc:
            _LOGGER.warning("backup_task_lock_release_failed", task_id=task_id, error_type=type(exc).__name__)

    async def _safe_release_idempotency(self, key: str) -> None:
        """尽力释放幂等键（失败只告警，不掩盖原始异常）。

        Args:
            key: 幂等键。
        """
        try:
            await self._idempotency.release(key)
        except Exception as exc:
            _LOGGER.warning("backup_trigger_idempotency_release_failed", error_type=type(exc).__name__)


def _backup_settings() -> BackupSettings:
    """取 `[backup]` 部署级配置（供缺省保留期回落）。

    Returns:
        BackupSettings: 备份设置。
    """
    return get_settings().backup


def _validate_name(raw: str) -> str:
    """校验任务名称（去首尾空白后 1~128 字符）。

    Args:
        raw: 原始名称。

    Returns:
        str: 归一化名称。

    Raises:
        ParamError: 名称为空或超长（`10001`）。
    """
    name = raw.strip()
    if not name or len(name) > _NAME_MAX_LENGTH:
        raise ParamError(f"备份任务名称须为 1~{_NAME_MAX_LENGTH} 个字符")
    return name


def _validate_target(raw: str) -> str:
    """校验备份目标（仅 `db` / `minio`）。

    Args:
        raw: 原始目标。

    Returns:
        str: 目标值。

    Raises:
        ParamError: 目标非法（`10001`）。
    """
    if raw not in BACKUP_TARGETS:
        raise ParamError(f"备份目标非法：{raw}（仅支持 db / minio）")
    return raw


def _validate_status(raw: str) -> str:
    """校验任务状态（仅 `enabled` / `disabled`）。

    Args:
        raw: 原始状态。

    Returns:
        str: 状态值。

    Raises:
        ParamError: 状态非法（`10001`）。
    """
    if raw not in BACKUP_TASK_STATUSES:
        raise ParamError(f"备份任务状态非法：{raw}")
    return raw


def _validate_retention(raw: int) -> int:
    """校验保留天数范围（1~3650）。

    Args:
        raw: 保留天数。

    Returns:
        int: 保留天数。

    Raises:
        ParamError: 越界（`10001`）。
    """
    if raw < _RETENTION_MIN_DAYS or raw > _RETENTION_MAX_DAYS:
        raise ParamError(f"备份保留天数须在 {_RETENTION_MIN_DAYS}~{_RETENTION_MAX_DAYS} 之间")
    return raw


def _validate_remark(raw: str | None) -> str | None:
    """校验备注长度（最长 4000 字符）。

    Args:
        raw: 备注原文。

    Returns:
        str | None: 备注。

    Raises:
        ParamError: 超长（`10001`）。
    """
    if raw is not None and len(raw) > _REMARK_MAX_LENGTH:
        raise ParamError(f"备份备注最长 {_REMARK_MAX_LENGTH} 个字符")
    return raw


def _validate_idempotency_key(raw: str | None) -> str | None:
    """校验请求头幂等键（去空白后 1~64、字符集受限）。

    Args:
        raw: 原始请求头值。

    Returns:
        str | None: 归一化幂等键；空表示未携带。

    Raises:
        ParamError: 形态非法（`10001`）。
    """
    if raw is None:
        return None
    key = raw.strip()
    if not key:
        return None
    if len(key) > _IDEMPOTENCY_KEY_MAX_LENGTH or not _IDEMPOTENCY_KEY_PATTERN.fullmatch(key):
        raise ParamError("幂等键须为 1~64 位字母数字或 . _ : -")
    return key
