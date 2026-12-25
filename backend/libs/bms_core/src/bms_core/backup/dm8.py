"""backup 能力域：达梦 DM8 dump 提供者（`dexp` 真实封装，05_02）。

- 连接信息来自范围枚举组装的 `BackupDbTarget`（`[database]` 解析）；口令仅写入临时参数文件
  （`PARFILE`，权限尽力收紧 `0o600`，`finally` 删除）而不进入 argv / 日志 / 记录；
- 命令形如 `dexp PARFILE=<临时参数文件>`，导出产物落临时目录 `.dmp`，读取后清理临时目录；
- 命令缺失 → `BackupCommandUnavailableError`；非零退出 / 无产物 / 空产物 → `BackupDumpFailedError`。
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import tempfile
from pathlib import Path

from bms_core.backup.base import BackupDbTarget, BackupDumpFailedError
from bms_core.backup.dump import DumpBackupExecutor
from bms_core.core.concurrent import ConcurrentStableList

__all__ = ["Dm8BackupExecutor"]


class Dm8BackupExecutor(DumpBackupExecutor):
    """达梦 DM8 dump 执行器（`dexp` 封装）。"""

    plugin_name: str = "dm8"
    auto_register: bool = False
    display_name: str = "DM8"
    expected_engine: str = "dm8"

    async def _dump_target(self, target: BackupDbTarget) -> tuple[bytes, str]:
        """执行 `dexp` 并返回 `.dmp` 字节。

        Args:
            target: 达梦 DM8 数据库备份目标。

        Returns:
            tuple[bytes, str]: （dmp 字节, `dmp`）。

        Raises:
            BackupCommandUnavailableError: 命令缺失 / 无法启动（不可重试）。
            BackupDumpFailedError: 退出码非 0 / 无产物 / 空产物 / 超时（可重试）。
        """
        temp_dir = ""
        try:
            temp_dir = await asyncio.to_thread(_make_temp_dir, self.workdir)
            safe_key = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in target.db_key) or "database"
            dmp_name = f"backup_{safe_key}.dmp"
            log_name = f"backup_{safe_key}.log"
            parfile = Path(temp_dir) / f"backup_{safe_key}.par"
            port = target.port or 5236
            password = self._password_for(target.credential_slot)
            content = (
                f"USERID={target.username}/{password}@{target.host or 'localhost'}:{port}\n"
                f"FILE={dmp_name}\n"
                f"LOG={log_name}\n"
                f"DIRECTORY={temp_dir}\n"
                "FULL=Y\n"
            )
            await asyncio.to_thread(_write_parfile, parfile, content)
            argv: ConcurrentStableList[str] = ConcurrentStableList((self.binary, f"PARFILE={parfile}"))
            result = await self._run_command(argv)
            data = await asyncio.to_thread(_read_dmp, temp_dir, dmp_name)
            if result.returncode != 0 or not data:
                raise BackupDumpFailedError(f"DM8 dump 失败（exit={result.returncode}）")
            return data, "dmp"
        finally:
            if temp_dir:
                await asyncio.to_thread(shutil.rmtree, temp_dir, ignore_errors=True)


def _make_temp_dir(workdir: str | None) -> str:
    """创建临时工作目录（优先落在 `[backup_executor].options.workdir`）。

    Args:
        workdir: 工作根目录（None 取系统临时目录）。

    Returns:
        str: 新建临时目录路径。
    """
    if workdir:
        Path(workdir).mkdir(parents=True, exist_ok=True)
    return tempfile.mkdtemp(prefix="bms-backup-dm8-", dir=workdir)


def _write_parfile(path: Path, content: str) -> None:
    """写入 DM8 参数文件并尽力收紧权限（仅当前进程内存 / 临时文件，用后删除）。

    Args:
        path: 参数文件路径。
        content: 参数文件内容（含临时凭据，不得写入日志）。
    """
    path.write_text(content, encoding="utf-8")
    with contextlib.suppress(OSError):
        path.chmod(0o600)


def _read_dmp(temp_dir: str, dmp_name: str) -> bytes:
    """读取导出目录下的 `.dmp` 产物（不存在返回空字节）。

    Args:
        temp_dir: 临时导出目录。
        dmp_name: 产物文件名。

    Returns:
        bytes: 产物字节（缺失为空字节）。
    """
    path = Path(temp_dir) / dmp_name
    if not path.is_file():
        return b""
    return path.read_bytes()
