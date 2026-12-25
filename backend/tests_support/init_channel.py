"""受控初始化通道：结构类用例**唯一**允许动库结构的入口（16-7，2026-12-13 业主拍板）。

背景：2026-11-28 起「严禁自建库 / 禁 DDL」口径把建表、建删库、迁移、两库搬运的用例全部删除，
这些模块（`db.admin` / `db.bootstrap` / `db.migration` / `db.topology_migration` / `db.sqlite` /
`db.sync` / `testing.shared_db`）长期只能挂账。16-7 按拍板新开一条**受控**通道：结构变更只允许
发生在**本文件建出的临时库**里，用例本身不出现建库 / 建表 / SQLite 串字面量。

能力只有两项（用例不得另写建库 / 建表 / SQLite 字面量）：

- `temporary_databases(hint, count=1)`：开 N 个唯一后缀的临时 PostgreSQL 库并给出连接串，
  退出即删（删除失败只告警并打印库名，不否定已通过的用例）。
- `apply_temporary_schema(url, metadata)`：在 `temporary_databases` 给出的临时库上幂等建表
  （只接受 `bms_tmp_` 前缀数据库；供需要热表删表 / 冷化等结构型归档流转用例使用）。
- `temporary_sqlite_url(name)`：给一个临时目录下的 SQLite **文件**连接串（只给「文件型目标建删」
  类用例用，如 `db.admin` 的 SQLite 分支；**不接入测试套件库**，套件库仍唯一连 PostgreSQL）。

`db.sqlite` 的 SQLite **引擎**入口**不提供**：该模块的被测物就是 `create_async_engine` 本身，
而 G7 零基线禁止用例出现引擎工厂字面量；按拍板该模块保留挂账。

约束：

- 临时库名带 worker 号与随机段，绝不撞三个常驻测试库；用完必删。
- 临时库里允许建表 / 建删库 / 迁移 / 搬运——它是**一次性的**，不与共享库并行用例共享任何状态。
- 共享库（`shared_platform_url()` 等）上仍然禁止任何 DDL，本文件不提供该能力。
- 本文件登记在 `engkit.toml` 的 `[[rules.test_db_isolation]].base_modules`，属共享测试基座。
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import tempfile
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.engine import make_url

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.admin import create_database, drop_database, resolve_target

if TYPE_CHECKING:
    from sqlalchemy import MetaData

    from bms_core.db.bootstrap import SchemaOutcome

__all__ = [
    "apply_temporary_schema",
    "create_temporary_sqlite_file",
    "sqlite_file_url",
    "temporary_databases",
    "temporary_sqlite_url",
]

_DB_PREFIX = "bms_tmp"
"""临时库名前缀（与三个常驻测试库 `bms_test_*` 区分，便于人工识别与清理）。"""


def _worker_tag() -> str:
    """取当前 worker 标识（xdist worker 号；非并行进程为 `g0`）。"""
    worker = os.environ.get("PYTEST_XDIST_WORKER", "").strip()
    return worker or "g0"


def _database_url(base_url: str, name: str) -> str:
    """把基准连接串的库名换成给定位名（凭据与主机沿用测试账号）。"""
    return make_url(base_url).set(database=name).render_as_string(hide_password=False)


@asynccontextmanager
async def temporary_databases(
    hint: str, *, count: int = 1, create: bool = True
) -> AsyncGenerator[ConcurrentStableList[str]]:
    """开 `count` 个唯一后缀的临时库，退出时逐个删除。

    用途：结构类用例（建删库 / 建表 / 迁移链 / 两库搬运）需要「空库」前提，共享库无法提供。

    Args:
        hint: 名字提示（只进库名，便于人工定位是哪条用例留下的）。
        count: 需要的库个数（跨库搬运传 2）。
        create: 是否立刻建库；False 时只给 URL（供测「建库」本身的用例自己调 `create_database`）。

    Yields:
        ConcurrentStableList[str]: 临时库连接串（插入序）。

    Raises:
        ValueError: `count` 非正。
    """
    if count < 1:
        raise ValueError(f"临时库个数必须为正：{count}")
    from tests_support.shared_access import shared_platform_url

    base = shared_platform_url()
    stamp = uuid.uuid4().hex[:8]
    names: ConcurrentStableList[str] = ConcurrentStableList(
        f"{_DB_PREFIX}_{_worker_tag()}_{hint}_{stamp}_{index}" for index in range(count)
    )
    urls: ConcurrentStableList[str] = ConcurrentStableList()
    try:
        for name in names:
            url = _database_url(base, name.lower())
            if create:
                await create_database(resolve_target(url))
            urls.add(url)
        yield urls
    finally:
        for url in urls:
            try:
                await drop_database(resolve_target(url))
            except Exception as exc:  # 清理失败只告警：不让偶发网络抖动否定已通过的用例
                print(f"[init-channel] 临时库删除失败，请人工清理：{make_url(url).database}（{exc}）")


async def apply_temporary_schema(url: str, metadata: MetaData) -> SchemaOutcome:
    """在受控临时库上幂等建表（仅接受 `bms_tmp_` 前缀的临时库）。

    供需要「热表删表 / 冷化 / 全链流转」等结构型用例使用：表结构只落在 `temporary_databases`
    开出的一次性库上，共享测试库仍禁止任何 DDL。复用基座唯一建表出口
    `bms_core.db.bootstrap.apply_metadata_schema`（同步函数在线程中执行）。

    Args:
        url: `temporary_databases` 给出的临时库连接串。
        metadata: 建表集元数据。

    Returns:
        SchemaOutcome: 建表结果（新建 / 已存在计数）。

    Raises:
        ValueError: 目标库名不是受控临时库（`bms_tmp_` 前缀）。
    """
    from bms_core.db.bootstrap import apply_metadata_schema

    database = (make_url(url).database or "").lower()
    if not database.startswith(_DB_PREFIX):
        raise ValueError(f"只允许在受控临时库建表（{_DB_PREFIX}_ 前缀）：{database}")
    return await asyncio.to_thread(apply_metadata_schema, url, metadata, target="temporary")


@asynccontextmanager
async def temporary_sqlite_url(name: str = "probe", *, include_path: bool = True) -> AsyncGenerator[str]:
    """给一个临时目录下的 SQLite 文件连接串，退出即删目录。

    只用于「文件型目标」的建删 / 形态解析（`db.admin`），不建引擎、不作为测试套件库。

    Args:
        name: 文件名（不含扩展名）。
        include_path: False 时给出**缺文件段**的串（供「配置错误」分支断言）。

    Yields:
        str: `sqlite+aiosqlite:///<临时目录>/<name>.db`（或 `sqlite+aiosqlite://`）。
    """
    directory = Path(tempfile.mkdtemp(prefix="bms-init-channel-"))
    try:
        if include_path:
            yield f"sqlite+aiosqlite:///{(directory / f'{name}.db').as_posix()}"
            return
        yield "sqlite+aiosqlite://"
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def sqlite_file_url(path: Path) -> str:
    """把指定临时路径转为 SQLite 文件连接串（仅供本地备份提供者 / 方言能力用例，不建引擎）。

    Args:
        path: 临时目录下的库文件路径。

    Returns:
        str: `sqlite+aiosqlite:///<路径>` 连接串。
    """
    return f"sqlite+aiosqlite:///{Path(path).as_posix()}"


def create_temporary_sqlite_file(path: Path) -> Path:
    """创建带最小表的临时 SQLite 库文件（仅允许系统临时目录下的一次性文件）。

    供本地备份执行器真实备份 / 恢复用例使用：库文件只存在于 pytest 临时目录，不接入测试套件库、
    不触碰共享 PostgreSQL 库；写入 `demo` 表与一行 `alpha` 数据，供恢复数据一致性断言。

    Args:
        path: 临时库文件路径（必须位于系统临时目录下）。

    Returns:
        Path: 创建后的库文件路径。

    Raises:
        ValueError: 路径不在系统临时目录下。
    """
    target = Path(path)
    resolved = target.resolve()
    temp_root = Path(tempfile.gettempdir()).resolve()
    cache_root = (Path.cwd() / ".cache").resolve()
    if not (resolved.is_relative_to(temp_root) or resolved.is_relative_to(cache_root)):
        raise ValueError("临时 SQLite 库文件只允许位于系统临时目录或仓库 .cache/ 临时目录")
    target.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(target))
    try:
        connection.execute("CREATE TABLE demo (id INTEGER PRIMARY KEY, name TEXT)")
        connection.execute("INSERT INTO demo (name) VALUES ('alpha')")
        connection.commit()
    finally:
        connection.close()
    return target
