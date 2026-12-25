"""backup 能力域：外部 dump 工具命令封装公共基类（05_02）。

- 子类只声明 `plugin_name` / `expected_engine` / `display_name` 并实现 `_dump_target`（返回 dump 字节与
  扩展名）；`target=minio` 与 `local` 共用对象条目打包；`restore` 一律明确抛不支持生产恢复；
- 命令凭据不进入 argv（MySQL 经子进程环境变量 `MYSQL_PWD`、PostgreSQL 经 `PGPASSWORD`；DM8 经临时参数
  文件 `PARFILE` 并在用后删除）；stdout / stderr 不写日志与记录，失败摘要只含退出码；
- 命令缺失 / 无法启动抛 `BackupCommandUnavailableError`（不可重试）；非零退出 / 输出缺失 / 超时抛
  `BackupDumpFailedError`（可重试）。
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Callable

from bms_core.backup.base import (
    BACKUP_SCOPE_DB,
    BACKUP_SCOPE_MINIO,
    BackupArtifact,
    BackupCommandUnavailableError,
    BackupDbTarget,
    BackupDumpFailedError,
    BackupInvalidTargetError,
    BackupRequest,
    BackupRestoreUnsupportedError,
    BaseBackupExecutor,
    RestoreRequest,
    RestoreResult,
)
from bms_core.backup.packaging import (
    BackupEntry,
    build_backup_artifact,
    build_object_backup_artifact,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings, get_settings

__all__ = ["DEFAULT_DUMP_TIMEOUT_SECONDS", "DumpBackupExecutor"]

DEFAULT_DUMP_TIMEOUT_SECONDS = 1800
"""dump 子进程缺省超时（秒；单次命令执行上限）。"""


class DumpBackupExecutor(BaseBackupExecutor, ABC):
    """外部 dump 命令执行器公共基类（MySQL / PostgreSQL / DM8 共用）。"""

    plugin_name: str = ""
    auto_register: bool = False
    display_name: str = "dump"
    expected_engine: str = ""

    def __init__(
        self,
        *,
        binary: str,
        settings: Settings | None = None,
        password_lookup: Callable[[str], str] | None = None,
        workdir: str | None = None,
        dump_timeout_seconds: int = DEFAULT_DUMP_TIMEOUT_SECONDS,
    ) -> None:
        """初始化。

        Args:
            binary: dump 工具可执行文件名 / 路径（来自 `[backup_executor].options` 非敏感项）。
            settings: 应用配置（按 `credential_slot` 取 `[database].*.password`；None 取全局单例）。
            password_lookup: 口令读取替身（测试注入；参数为 `credential_slot`）。
            workdir: 临时工作目录（DM8 参数 / 输出目录；None 取系统临时目录）。
            dump_timeout_seconds: 单次命令超时（秒）。
        """
        self._binary = binary
        self._settings = settings
        self._password_lookup = password_lookup
        self._workdir = workdir
        self._timeout = dump_timeout_seconds if dump_timeout_seconds > 0 else DEFAULT_DUMP_TIMEOUT_SECONDS

    @property
    def binary(self) -> str:
        """dump 工具可执行文件名 / 路径。

        Returns:
            str: 可执行文件名 / 路径。
        """
        return self._binary

    @property
    def workdir(self) -> str | None:
        """临时工作目录（None 取系统临时目录）。

        Returns:
            str | None: 临时工作目录。
        """
        return self._workdir

    async def backup(self, request: BackupRequest) -> BackupArtifact:
        """按目标生成归档产物（`minio` 打包对象条目；`db` 调子类 dump 打包）。

        Args:
            request: 备份请求。

        Returns:
            BackupArtifact: 单产物 `tar.gz`。

        Raises:
            BackupInvalidTargetError: 目标非法 / 无目标 / 引擎不匹配。
            BackupCommandUnavailableError: dump 命令缺失 / 无法启动（不可重试）。
            BackupDumpFailedError: dump 失败 / 输出缺失 / 超时（可重试）。
        """
        if request.target == BACKUP_SCOPE_MINIO:
            return build_object_backup_artifact(request)
        if request.target != BACKUP_SCOPE_DB:
            raise BackupInvalidTargetError("不支持的备份目标")
        if not request.db_targets:
            raise BackupInvalidTargetError("没有可备份的数据库目标")
        entries: ConcurrentStableList[BackupEntry] = ConcurrentStableList()
        for target in request.db_targets:
            if target.engine != self.expected_engine:
                raise BackupInvalidTargetError("执行器与目标引擎不匹配")
            data, extension = await self._dump_target(target)
            entries.add(BackupEntry(name=f"databases/{target.db_key}.{extension}", data=data))
        manifest: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "kind": BACKUP_SCOPE_DB,
                "target": BACKUP_SCOPE_DB,
                "engine": request.engine,
                "task_id": request.task_id,
                "log_id": request.log_id,
                "created_at": request.created_at,
            }
        )
        return build_backup_artifact(entries, manifest=manifest)

    async def restore(self, request: RestoreRequest) -> RestoreResult:
        """不实现生产恢复操作（恢复为运维脚本流程）。

        Args:
            request: 恢复请求（未使用）。

        Raises:
            BackupRestoreUnsupportedError: 恒抛（不可重试）。
        """
        del request
        raise BackupRestoreUnsupportedError("不实现生产恢复操作")

    @abstractmethod
    async def _dump_target(self, target: BackupDbTarget) -> tuple[bytes, str]:
        """对单个数据库目标执行 dump（子类实现）。

        Args:
            target: 数据库备份目标。

        Returns:
            tuple[bytes, str]: （dump 字节, 扩展名）。
        """

    def _password_for(self, credential_slot: str) -> str:
        """按口令槽位取口令（不落日志；测试可注入替身）。

        Args:
            credential_slot: 口令槽位（`platform` / `tenants` / `archive`）。

        Returns:
            str: 口令（无则为空串）。
        """
        if self._password_lookup is not None:
            return self._password_lookup(credential_slot) if credential_slot else ""
        if not credential_slot:
            return ""
        settings = self._settings if self._settings is not None else get_settings()
        target = getattr(settings.database, credential_slot, None)
        password = getattr(target, "password", "")
        return str(password) if password else ""

    async def _run_command(
        self,
        argv: ConcurrentStableList[str],
        *,
        extra_env: ConcurrentStableDict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        """执行 dump 命令（不阻塞事件循环；异常统一映射）。

        Args:
            argv: 命令参数列表（不含口令）。
            extra_env: 追加给子进程的环境变量（如 `MYSQL_PWD` / `PGPASSWORD`）。

        Returns:
            subprocess.CompletedProcess[bytes]: 子进程结果（stdout / stderr 字节，不写日志）。

        Raises:
            BackupCommandUnavailableError: 命令缺失 / 无法启动（不可重试）。
            BackupDumpFailedError: 命令超时（可重试）。
        """
        env: ConcurrentStableDict[str, str] = ConcurrentStableDict(os.environ)
        if extra_env is not None:
            for key, value in extra_env.items():
                env.set(key, value)
        try:
            return await asyncio.to_thread(
                subprocess.run,
                list(argv),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=dict(env),
                check=False,
                timeout=self._timeout,
            )
        except FileNotFoundError as exc:
            raise BackupCommandUnavailableError(f"{self.display_name} dump 命令不可用") from exc
        except OSError as exc:
            raise BackupCommandUnavailableError(f"{self.display_name} dump 命令无法启动") from exc
        except subprocess.TimeoutExpired as exc:
            raise BackupDumpFailedError(f"{self.display_name} dump 超时") from exc
