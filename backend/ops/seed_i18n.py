"""国际化种子单跑入口（08 `05_01`）：语言清单与固定文案语言包（平台默认，幂等）。

实现与数据全部归基座 `bms_core.i18n.seed`；本模块只负责命令行参数、目标库解析与一次性会话，
便于运维单跑与测试 monkeypatch（与 `ops/seed_menu.py` 同形）。统一编排请用
`python -m ops.seed_platform`（走 XA 分支，不经过本脚本）。
"""

from __future__ import annotations

import argparse
import asyncio
import os
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.tenant_source import TENANT_SERVICE_KEY
from bms_core.i18n.seed import (
    MESSAGE_SEEDS,
    seed_i18n_entry,
    seed_i18n_in_session,
)
from bms_core.tenant.seed.tenant import resolve_url
from ops._worker import worker_id_lease_sync

RUN_IMAGE = "*"
"""本脚本只依赖 `bms_core` 与 `ops`（不导入任何服务包），任意服务镜像均可运行。"""

__all__ = [
    "MESSAGE_SEEDS",
    "build_parser",
    "main",
    "seed_i18n_entry",
    "seed_i18n_in_session",
]


def _database_url() -> str:
    """取种子目标 URL（环境变量 > 配置租户库模板）。

    Returns:
        str: 数据库 URL。
    """
    return resolve_url(os.environ.get("BMS_MIGRATION_URL", ""), service=TENANT_SERVICE_KEY)


async def _run() -> int:
    """单跑写入（自建一次性引擎并提交；编排路径不经过本函数）。

    Returns:
        int: 新增行数。
    """
    engine = create_async_engine(_database_url())
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            created = await seed_i18n_in_session(session)
            await session.commit()
            return created
    finally:
        await engine.dispose()


def build_parser() -> argparse.ArgumentParser:
    """构建命令行解析器。

    Returns:
        argparse.ArgumentParser: 解析器。
    """
    parser = argparse.ArgumentParser(description="语言清单与语言包种子（幂等）")
    parser.add_argument("--dry-run", action="store_true", help="仅输出目标库（不建连）")
    return parser


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """入口。

    Args:
        argv: 命令行参数。

    Returns:
        int: 退出码。
    """
    args = build_parser().parse_args(argv)
    if args.dry_run:
        print(f"[seed_i18n] 目标库：{_database_url()}（dry-run）")
        return 0
    created = asyncio.run(_run())
    print(f"[seed_i18n] 新增 {created} 行（幂等；重复执行输出 0）")
    return 0


def __getattr__(name: str) -> Any:
    """把未显式导入的属性转发到基座实现模块（含内部辅助函数，供测试 monkeypatch）。

    Args:
        name: 属性名。

    Returns:
        Any: 基座模块同名属性。
    """
    from bms_core.i18n import seed as _impl

    return getattr(_impl, name)


if __name__ == "__main__":  # pragma: no cover - 模块直跑入口（部署与用例都走 main()）
    with worker_id_lease_sync():
        raise SystemExit(main())
