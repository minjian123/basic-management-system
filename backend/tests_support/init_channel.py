"""受控初始化通道：结构类用例**唯一**允许动库结构的入口（16-7，2026-12-13 业主拍板）。

背景：2026-11-28 起「严禁自建库 / 禁 DDL」口径把建表、建删库、迁移、两库搬运的用例全部删除，
这些模块（`db.admin` / `db.bootstrap` / `db.migration` / `db.topology_migration` / `db.sqlite` /
`db.sync` / `testing.shared_db`）长期只能挂账。16-7 按拍板新开一条**受控**通道：结构变更只允许
发生在**本文件建出的临时库**里，用例本身不出现建库 / 建表 / SQLite 串字面量。

能力只有一项（用例不得另写建库 / 建表字面量）：

- `temporary_databases(hint, count=1)`：开 N 个唯一后缀的临时 PostgreSQL 库并给出连接串，
  退出即删（删除失败只告警并打印库名，不否定已通过的用例）。

`db.sqlite` 的 SQLite 引擎入口**暂不提供**：该模块的被测物就是 `create_async_engine` 本身，
而 G7 零基线禁止用例出现引擎工厂字面量；放开需改护栏，留业主定。

约束：

- 临时库名带 worker 号与随机段，绝不撞三个常驻测试库；用完必删。
- 临时库里允许建表 / 建删库 / 迁移 / 搬运——它是**一次性的**，不与共享库并行用例共享任何状态。
- 共享库（`shared_platform_url()` 等）上仍然禁止任何 DDL，本文件不提供该能力。
- 本文件登记在 `engkit.toml` 的 `[[rules.test_db_isolation]].base_modules`，属共享测试基座。
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy.engine import make_url

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.admin import create_database, drop_database, resolve_target
from bms_core.testing.fixtures import shared_db_url

__all__ = ["temporary_databases"]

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
async def temporary_databases(hint: str, *, count: int = 1) -> AsyncGenerator[ConcurrentStableList[str]]:
    """开 `count` 个唯一后缀的临时库，退出时逐个删除。

    用途：结构类用例（建删库 / 建表 / 迁移链 / 两库搬运）需要「空库」前提，共享库无法提供。

    Args:
        hint: 名字提示（只进库名，便于人工定位是哪条用例留下的）。
        count: 需要的库个数（跨库搬运传 2）。

    Yields:
        ConcurrentStableList[str]: 临时库连接串（插入序）。

    Raises:
        ValueError: `count` 非正。
    """
    if count < 1:
        raise ValueError(f"临时库个数必须为正：{count}")
    base = shared_db_url("platform")
    stamp = uuid.uuid4().hex[:8]
    names: ConcurrentStableList[str] = ConcurrentStableList(
        f"{_DB_PREFIX}_{_worker_tag()}_{hint}_{stamp}_{index}" for index in range(count)
    )
    urls: ConcurrentStableList[str] = ConcurrentStableList()
    created: ConcurrentStableList[str] = ConcurrentStableList()
    try:
        for name in names:
            url = _database_url(base, name.lower())
            await create_database(resolve_target(url))
            created.add(url)
            urls.add(url)
        yield urls
    finally:
        for url in created:
            try:
                await drop_database(resolve_target(url))
            except Exception as exc:  # 清理失败只告警：不让偶发网络抖动否定已通过的用例
                print(f"[init-channel] 临时库删除失败，请人工清理：{make_url(url).database}（{exc}）")
