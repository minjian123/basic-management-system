"""backup 能力域：PostgreSQL dump 提供者（`pg_dump` 真实封装，05_02）。

- 连接信息来自范围枚举组装的 `BackupDbTarget`（`[database]` 解析，不含口令）；
- 口令仅经子进程环境变量 `PGPASSWORD` 传入，不进入 argv / 日志 / 记录；
- 命令缺失 → `BackupCommandUnavailableError`；非零退出 / 空输出 → `BackupDumpFailedError`。
"""

from __future__ import annotations

from bms_core.backup.base import BackupDbTarget, BackupDumpFailedError
from bms_core.backup.dump import DumpBackupExecutor
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList

__all__ = ["PostgresBackupExecutor"]


class PostgresBackupExecutor(DumpBackupExecutor):
    """PostgreSQL dump 执行器（`pg_dump` 封装）。"""

    plugin_name: str = "postgres"
    auto_register: bool = False
    display_name: str = "PostgreSQL"
    expected_engine: str = "postgres"

    async def _dump_target(self, target: BackupDbTarget) -> tuple[bytes, str]:
        """执行 `pg_dump` 并返回 SQL 字节。

        Args:
            target: PostgreSQL 数据库备份目标。

        Returns:
            tuple[bytes, str]: （SQL 字节, `sql`）。

        Raises:
            BackupCommandUnavailableError: 命令缺失 / 无法启动（不可重试）。
            BackupDumpFailedError: 退出码非 0 / 输出为空 / 超时（可重试）。
        """
        port = target.port or 5432
        argv: ConcurrentStableList[str] = ConcurrentStableList(
            (
                self.binary,
                f"--host={target.host or 'localhost'}",
                f"--port={port}",
                f"--username={target.username}",
                f"--dbname={target.database}",
                "--no-owner",
                "--no-privileges",
            )
        )
        extra_env: ConcurrentStableDict[str, str] = ConcurrentStableDict(
            {"PGPASSWORD": self._password_for(target.credential_slot)}
        )
        result = await self._run_command(argv, extra_env=extra_env)
        if result.returncode != 0 or not result.stdout:
            raise BackupDumpFailedError(f"PostgreSQL dump 失败（exit={result.returncode}）")
        return result.stdout, "sql"
