"""菜单元数据种子 CLI（数据文件在 `deploy/initdata/platform/platform/seed-menu.toml`；16-1 第四批）。

命令、参数与退出码**不变**：

```bash
cd backend
uv run python -m ops.seed_menu --dry-run
uv run python -m ops.seed_menu
```

口径：`ops/` 属运维通道，本脚本只做命令行与排障入口；数据与读取归基座
（`bms_core.tenant.seed.menu`），避免运维包与基座两份实现漂移。

**内部单步**：本命令仅供排障（自建连接并提交）；统一编排请用 `python -m ops.seed_platform`
（编排路径走通用执行器，按声明读同一份数据文件）。

**前提**：目标库须已建表（结构归初始化通道）。空库先跑
`uv run python -m ops.init_schema --target platform --url "<目标串>"`，否则数据包首行
`sys_business` 即报 `no such table`（2026-12-14 起明确；16-1 迁数据文件前由本命令自建表）。
"""

from __future__ import annotations

import argparse
import asyncio
from typing import Any

from sqlalchemy.engine import make_url

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.db.keys import PLATFORM_SERVICE_KEY
from bms_core.tenant.seed import menu as menu_seed
from bms_core.tenant.seed.tenant import resolve_url
from ops._worker import worker_id_lease_sync

RUN_IMAGE = "*"
"""本脚本只依赖 `bms_core` 与 `ops`（不导入任何服务包），任意服务镜像均可运行。"""

__all__ = ["build_parser", "main"]


def _table_counts() -> ConcurrentStableDict[str, int]:
    """按表统计数据文件行数（dry-run 展示用）。"""
    counts: ConcurrentStableDict[str, int] = ConcurrentStableDict()
    for row in menu_seed.load_package().rows:
        counts.set(row.table, counts.get(row.table, 0) + 1)
    return counts


def build_parser() -> argparse.ArgumentParser:
    """构建命令行解析器。

    Returns:
        argparse.ArgumentParser: 解析器。
    """
    parser = argparse.ArgumentParser(description="菜单元数据种子（平台库，数据文件 + 只增不改）")
    parser.add_argument("--url", default="", help="平台库连接串（缺省读 BMS_MIGRATION_URL / 配置）")
    parser.add_argument("--dry-run", action="store_true", help="仅输出目标库与数据文件规模")
    return parser


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """入口。

    Args:
        argv: 命令行参数。

    Returns:
        int: 退出码。
    """
    args = build_parser().parse_args(argv)
    url = resolve_url(args.url, service=PLATFORM_SERVICE_KEY)
    if args.dry_run:
        target = make_url(url).render_as_string(hide_password=True)
        counts = _table_counts()
        detail = " / ".join(f"{table} {count}" for table, count in counts.items())
        print(f"[seed_menu] 目标库：{target}")
        print(f"[seed_menu] 数据文件：{menu_seed.DATA_FILE}（{sum(counts.values())} 行：{detail}；dry-run）")
        return 0
    rows = asyncio.run(menu_seed.seed(url))
    print(f"[seed_menu] 数据文件 {rows} 行执行完成（只增不改：已存在即跳过）")
    return 0


def __getattr__(name: str) -> Any:
    """把未显式导入的属性转发到基座实现模块（含辅助函数，供测试 monkeypatch）。

    Args:
        name: 属性名。

    Returns:
        Any: 基座模块中的同名属性。

    Raises:
        AttributeError: 基座模块无该属性。
    """
    return getattr(menu_seed, name)


if __name__ == "__main__":
    with worker_id_lease_sync():
        raise SystemExit(main())
