"""backup 能力域：MySQL dump 提供者（`mysqldump` 真实封装，05_02）。

- 连接信息来自范围枚举组装的 `BackupDbTarget`（`[database]` 解析，不含口令）；
- 口令仅经子进程环境变量 `MYSQL_PWD` 传入，不进入 argv / 日志 / 记录；
- 命令缺失 → `BackupCommandUnavailableError`；非零退出 / 空输出 → `BackupDumpFailedError`。
"""

from __future__ import annotations

from bms_core.backup.base import BackupDbTarget, BackupDumpFailedError
from bms_core.backup.dump import DumpBackupExecutor
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList

__all__ = ["MysqlBackupExecutor"]


class MysqlBackupExecutor(DumpBackupExecutor):
    """MySQL dump 执行器（`mysqldump` 封装）。"""

    plugin_name: str = "mysql"
    auto_register: bool = False
    display_name: str = "MySQL"
    expected_engine: str = "mysql"

    async def _dump_target(self, target: BackupDbTarget) -> tuple[bytes, str]:
        """执行 `mysqldump` 并返回 SQL 字节。

        Args:
            target: MySQL 数据库备份目标。

        Returns:
            tuple[bytes, str]: （SQL 字节, `sql`）。

        Raises:
            BackupCommandUnavailableError: 命令缺失 / 无法启动（不可重试）。
            BackupDumpFailedError: 退出码非 0 / 输出为空 / 超时（可重试）。
        """
        port = target.port or 3306
        argv: ConcurrentStableList[str] = ConcurrentStableList(
            (
                self.binary,
                f"--host={target.host or 'localhost'}",
                f"--port={port}",
                f"--user={target.username}",
                "--single-transaction",
                "--routines",
                "--triggers",
                "--events",
                "--no-tablespaces",
                "--default-character-set=utf8mb4",
                "--databases",
                target.database,
            )
        )
        extra_env: ConcurrentStableDict[str, str] = ConcurrentStableDict(
            {"MYSQL_PWD": self._password_for(target.credential_slot)}
        )
        result = await self._run_command(argv, extra_env=extra_env)
        if result.returncode != 0 or not result.stdout:
            raise BackupDumpFailedError(f"MySQL dump 失败（exit={result.returncode}）")
        return result.stdout, "sql"
