"""backup 能力域：可替换备份执行器契约、值对象、异常、对象 key 与错误摘要脱敏（05_02）。

- `BaseBackupExecutor`：备份执行器契约（`key = plugin_key = "backup_executor"`）——异步 `backup(request)`
  产出归档字节与元数据、`restore(request)` 做临时目标恢复；具体引擎实现按配置（`[backup_executor].provider`）
  经统一插件注册表解析，未知 / 空实现由装配期拒启；
- 值对象（frozen dataclass，集合字段用 `ConcurrentStableFrozenList`）：`BackupDbTarget` /
  `BackupObjectEntry` / `BackupRequest` / `BackupArtifact` / `RestoreRequest` / `RestoreResult`；
- 无码异常层次（不新增错误码）：`BackupExecutorError` 及不可重试 / 可重试子类，由上层按可重试性映射
  作业中心重试语义与失败摘要；
- `build_backup_object_key`：备份产物对象 key 统一助手（`bms:global:backups:{task_id}/{log_id}.tar.gz`）；
- `sanitize_error_summary`：失败摘要脱敏与 512 截断（连接串凭据 / 口令参数 / DM8 USERID 掩码）。

口径：本模块不读取配置、不落库、不写日志、不携带口令；口令由提供者按需从环境变量 / 设置读取。
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.exceptions import NotFoundError
from bms_core.core.objects import BaseValueObject
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION, NULL_PLUGIN_NAME, BasePluggable
from bms_core.core.roots import BaseFrameworkObject

__all__ = [
    "BACKUP_ARCHIVE_CONTENT_TYPE",
    "BACKUP_ENGINE_DM8",
    "BACKUP_ENGINE_LOCAL",
    "BACKUP_ENGINE_MYSQL",
    "BACKUP_ENGINE_NAMES",
    "BACKUP_ENGINE_POSTGRES",
    "BACKUP_ERROR_SUMMARY_MAX_LENGTH",
    "BACKUP_EXECUTOR_KEY",
    "BACKUP_OBJECT_KEY_PREFIX",
    "BACKUP_SCOPE_DB",
    "BACKUP_SCOPE_MINIO",
    "BACKUP_TARGET_KINDS",
    "BackupArtifact",
    "BackupCommandUnavailableError",
    "BackupDbTarget",
    "BackupDumpFailedError",
    "BackupExecutorError",
    "BackupInvalidTargetError",
    "BackupObjectEntry",
    "BackupRequest",
    "BackupRestoreConflictError",
    "BackupRestoreUnsupportedError",
    "BaseBackupExecutor",
    "RestoreRequest",
    "RestoreResult",
    "build_backup_object_key",
    "is_retryable_backup_error",
    "sanitize_error_summary",
]

BACKUP_EXECUTOR_KEY = "backup_executor"
"""备份执行器插件键（`PLUGIN_WIRINGS` / 配置分区 `[backup_executor]`）。"""

BACKUP_ENGINE_LOCAL = "local"
"""执行器实现名：SQLite / 本地文件真实实现。"""

BACKUP_ENGINE_MYSQL = "mysql"
"""执行器实现名：MySQL dump 封装。"""

BACKUP_ENGINE_POSTGRES = "postgres"
"""执行器实现名：PostgreSQL dump 封装。"""

BACKUP_ENGINE_DM8 = "dm8"
"""执行器实现名：达梦 DM8 dexp 封装。"""

BACKUP_ENGINE_NAMES: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (BACKUP_ENGINE_LOCAL, BACKUP_ENGINE_MYSQL, BACKUP_ENGINE_POSTGRES, BACKUP_ENGINE_DM8)
)
"""执行器实现名清单（`[backup_executor].provider` 可选值）。"""

BACKUP_SCOPE_DB = "db"
"""备份目标：数据库（平台服务链 + 归档库）。"""

BACKUP_SCOPE_MINIO = "minio"
"""备份目标：对象存储数据。"""

BACKUP_TARGET_KINDS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList((BACKUP_SCOPE_DB, BACKUP_SCOPE_MINIO))
"""备份目标可选值。"""

BACKUP_OBJECT_KEY_PREFIX = "bms:global:backups:"
"""备份产物对象 key 统一前缀（`bms:global:backups:{task_id}/{log_id}.tar.gz`）。"""

BACKUP_ARCHIVE_CONTENT_TYPE = "application/gzip"
"""备份归档产物内容类型（单产物 `tar.gz`）。"""

BACKUP_ERROR_SUMMARY_MAX_LENGTH = 512
"""失败摘要最大长度（与 `sys_backup_log.error_msg` 表列一致）。"""

_URL_CREDENTIAL_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)([^:@/\s]+):([^@/\s]+)@")
"""连接串内嵌凭据（`scheme://user:pass@host`）。"""

_USERID_RE = re.compile(r"(?i)\buserid\s*=\s*([^/\s;]+)/[^\s@;]+@")
"""达梦 `USERID=user/pass@host` 形态凭据。"""

_SENSITIVE_KEY_RE = re.compile(
    r"(?i)\b([a-z0-9_]*(?:password|passwd|pwd|secret|token)[a-z0-9_]*)\s*([=:])\s*(\"[^\"]*\"|'[^']*'|\S+)"
)
"""口令 / 密钥类键值（`password=xxx` / `MYSQL_PWD=xxx` / `token: xxx` 等）。"""


class BackupExecutorError(BaseFrameworkObject, Exception):
    """备份执行器异常基类（无码框架异常；不继承带码业务异常，不触发错误码映射）。"""

    def __init__(self, message: str = "") -> None:
        """初始化。

        Args:
            message: 异常说明（不得含凭据 / 连接串）。
        """
        Exception.__init__(self, message)

    def __str__(self) -> str:
        """字符串输出：仅异常说明（不沿用框架对象的字段字典展示）。

        Returns:
            str: 异常说明。
        """
        return str(self.args[0]) if self.args else ""


class BackupCommandUnavailableError(BackupExecutorError):
    """dump 命令缺失 / 无法启动（不可重试）。"""


class BackupDumpFailedError(BackupExecutorError):
    """dump 命令失败 / 输出缺失 / 归档校验失败（可重试）。"""


class BackupRestoreUnsupportedError(BackupExecutorError):
    """提供者不支持生产恢复操作（不可重试）。"""


class BackupInvalidTargetError(BackupExecutorError):
    """备份目标 / 范围非法或无可用目标（不可重试）。"""


class BackupRestoreConflictError(BackupExecutorError):
    """临时目标已存在且不允许覆盖（不可重试）。"""


@dataclass(frozen=True)
class BackupDbTarget(BaseValueObject):
    """数据库备份目标（不含口令；口令由提供者按 `credential_slot` 从环境变量 / 设置读取）。"""

    db_key: str
    """数据源键（`platform_platform` / `tenant_platform_{code}` / `archive`）。"""

    kind: str
    """库类别（`platform` / `tenant` / `archive`）。"""

    engine: str
    """引擎（`sqlite` / `mysql` / `postgres` / `dm8`）。"""

    database: str
    """库名（非 SQLite）或数据库文件路径（SQLite）。"""

    host: str = ""
    """主机（非 SQLite；SQLite 为空）。"""

    port: int | None = None
    """端口（非 SQLite；SQLite 为空）。"""

    username: str = ""
    """用户名（非 SQLite；SQLite 为空）。"""

    credential_slot: str = ""
    """口令槽位（`platform` / `tenants` / `archive`；SQLite / 测试可空）。"""


@dataclass(frozen=True)
class BackupObjectEntry(BaseValueObject):
    """对象存储备份条目（对象数据备份时由范围枚举收集）。"""

    key: str
    """对象 key。"""

    data: bytes
    """对象内容字节。"""


@dataclass(frozen=True)
class BackupRequest(BaseValueObject):
    """备份执行请求（不含口令 / 连接串）。"""

    task_id: int
    """备份任务主键。"""

    log_id: int
    """备份执行记录主键。"""

    target: str
    """备份目标（`db` / `minio`）。"""

    trigger_source: str
    """触发来源（`schedule` / `manual`）。"""

    engine: str
    """当前执行器实现名（`local` / `mysql` / `postgres` / `dm8`）。"""

    db_targets: ConcurrentStableFrozenList[BackupDbTarget] = field(
        default_factory=lambda: ConcurrentStableFrozenList[BackupDbTarget]()
    )
    """数据库目标清单（`target=db` 时必填；按平台库 → 租户库 → 归档库顺序）。"""

    object_entries: ConcurrentStableFrozenList[BackupObjectEntry] = field(
        default_factory=lambda: ConcurrentStableFrozenList[BackupObjectEntry]()
    )
    """对象条目清单（`target=minio` 时由范围枚举收集）。"""

    created_at: str = ""
    """创建时刻（UTC ISO 字符串；写入 manifest）。"""


@dataclass(frozen=True)
class BackupArtifact(BaseValueObject):
    """备份产物（单 `tar.gz` 归档）。"""

    payload: bytes
    """归档字节。"""

    size: int
    """归档字节数。"""

    sha256: str
    """归档内容 SHA256（十六进制）。"""

    entry_names: ConcurrentStableFrozenList[str] = field(default_factory=lambda: ConcurrentStableFrozenList[str]())
    """归档内成员名（按名称升序；不含 `manifest.json`）。"""

    content_type: str = BACKUP_ARCHIVE_CONTENT_TYPE
    """内容类型。"""


@dataclass(frozen=True)
class RestoreRequest(BaseValueObject):
    """临时目标恢复请求。"""

    payload: bytes
    """备份归档字节。"""

    target_dir: str
    """临时目标目录（不得覆盖在用目标；由调用方保证为临时目录）。"""

    target_kind: str = BACKUP_SCOPE_DB
    """恢复目标类别（`db` / `minio`）。"""

    allow_overwrite: bool = False
    """目标目录非空时是否允许覆盖（默认拒绝）。"""


@dataclass(frozen=True)
class RestoreResult(BaseValueObject):
    """临时目标恢复结果。"""

    target_dir: str
    """恢复目标目录。"""

    restored_entries: ConcurrentStableFrozenList[str] = field(default_factory=lambda: ConcurrentStableFrozenList[str]())
    """已恢复成员名（按名称升序）。"""

    verified: bool = False
    """恢复后是否通过校验（SQLite 完整性检查等）。"""


class BaseBackupExecutor(BasePluggable, ABC):
    """备份执行器契约：按目标生成归档产物与临时目标恢复。"""

    key: str = BACKUP_EXECUTOR_KEY
    plugin_key: str = BACKUP_EXECUTOR_KEY
    plugin_name: str = NULL_PLUGIN_NAME
    contract_version: str = DEFAULT_CONTRACT_VERSION

    @abstractmethod
    async def backup(self, request: BackupRequest) -> BackupArtifact:
        """执行备份并返回归档产物。

        Args:
            request: 备份请求（范围 / 目标 / 元数据；不含口令与连接串）。

        Returns:
            BackupArtifact: 单产物 `tar.gz` 与元数据。

        Raises:
            BackupInvalidTargetError: 目标 / 范围非法（不可重试）。
            BackupCommandUnavailableError: dump 命令缺失 / 无法启动（不可重试）。
            BackupDumpFailedError: 归档生成 / dump 失败（可重试）。
        """

    @abstractmethod
    async def restore(self, request: RestoreRequest) -> RestoreResult:
        """恢复到临时目标并校验（不实现生产恢复操作）。

        Args:
            request: 恢复请求（归档字节 / 临时目标目录 / 目标类别）。

        Returns:
            RestoreResult: 恢复结果（成员清单与校验结论）。

        Raises:
            BackupRestoreUnsupportedError: 提供者不支持恢复（不可重试）。
            BackupRestoreConflictError: 临时目标非空且不允许覆盖（不可重试）。
            BackupDumpFailedError: 归档损坏 / 校验失败（可重试）。
        """


def build_backup_object_key(task_id: int, log_id: int) -> str:
    """构建备份产物对象 key（`bms:global:backups:{task_id}/{log_id}.tar.gz`）。

    Args:
        task_id: 备份任务主键。
        log_id: 备份执行记录主键。

    Returns:
        str: 对象 key。
    """
    return f"{BACKUP_OBJECT_KEY_PREFIX}{int(task_id)}/{int(log_id)}.tar.gz"


def is_retryable_backup_error(exc: BaseException) -> bool:
    """判定备份执行异常是否可重试（交作业中心统一退避重试）。

    命令缺失 / 不支持恢复 / 目标非法 / 覆盖冲突 / 对象或记录不存在为不可重试；
    其余（dump 失败、对象存储不可用、未知异常）默认可重试。

    Args:
        exc: 捕获到的异常。

    Returns:
        bool: 可重试 True。
    """
    return not isinstance(
        exc,
        (
            BackupCommandUnavailableError,
            BackupRestoreUnsupportedError,
            BackupInvalidTargetError,
            BackupRestoreConflictError,
            NotFoundError,
        ),
    )


def sanitize_error_summary(message: str, *, limit: int = BACKUP_ERROR_SUMMARY_MAX_LENGTH) -> str:
    """脱敏并截断错误摘要（写入 `sys_backup_log.error_msg` 与结构化日志前统一调用）。

    掩码顺序：连接串内嵌凭据 → DM8 USERID 凭据 → 口令 / 密钥类键值 → 去首尾空白 → 截断。

    Args:
        message: 原始错误摘要。
        limit: 最大长度（默认 512）。

    Returns:
        str: 脱敏后的摘要（空消息回落「备份执行失败」）。
    """
    text = _URL_CREDENTIAL_RE.sub(r"\1***:***@", message)
    text = _USERID_RE.sub(r"userid=\1/***@", text)
    text = _SENSITIVE_KEY_RE.sub(r"\1\2***", text)
    text = text.strip()
    if not text:
        return "备份执行失败"
    max_length = max(1, int(limit))
    return text if len(text) <= max_length else text[:max_length]
