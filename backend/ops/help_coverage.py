"""帮助覆盖率台账命令行薄壳（08_04）。

命令：

```bash
cd backend
uv run python -m ops.help_coverage                                    # 告警档（有缺口也退出 0）
uv run python -m ops.help_coverage --format markdown --output ../tmp/help-coverage.md
uv run python -m ops.help_coverage --strict                           # 强档（发布验收 / 阶段收口）
uv run python -m ops.help_coverage --baseline ../tmp/help-coverage-上次.json
```

口径：`ops/` 属运维通道，本脚本负责平台库会话与入口转发；参数解析、豁免 / 基线与渲染在
`bms_core.help.coverage_cli`，判定引擎在 `bms_core.help.coverage`。台账只读平台库元数据，不读写租户库。
"""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.keys import PLATFORM_SERVICE_KEY
from bms_core.help import coverage_cli as _impl
from bms_core.help.coverage import HelpCoverageBaselineError, HelpCoverageExemptionError
from bms_core.tenant.seed.tenant import resolve_url
from ops._worker import worker_id_lease_sync

RUN_IMAGE = "*"
"""本脚本只依赖 `bms_core` 与 `ops`（不导入任何服务包），任意服务镜像均可运行。"""

__all__ = ["build_parser", "main"]


def build_parser() -> Any:
    """命令行解析器（实现归基座）。

    Returns:
        Any: `argparse.ArgumentParser`。
    """
    return _impl.build_parser()


async def _run(args: Any) -> int:
    """建会话 → 生成台账 → 渲染 → 退出码。

    Args:
        args: 已解析参数。

    Returns:
        int: 退出码。
    """
    url = resolve_url(str(args.url), service=PLATFORM_SERVICE_KEY)
    engine = create_async_engine(url)
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            ledger, strict = await _impl.build_ledger(session, args)
    finally:
        await engine.dispose()
    _impl.render_output(ledger, args)
    return _impl.exit_code(ledger, strict=strict)


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """命令行入口。

    Args:
        argv: 参数（缺省取 `sys.argv`）。

    Returns:
        int: 退出码。
    """
    args = _impl.build_parser().parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except (HelpCoverageExemptionError, HelpCoverageBaselineError, ValueError, OSError) as exc:
        print(f"[help_coverage] 失败：{exc}")
        return 2


def __getattr__(name: str) -> Any:
    """把未显式导入的属性转发到基座命令行实现（供测试 monkeypatch）。

    Args:
        name: 属性名。

    Returns:
        Any: 基座命令行模块中的同名属性。

    Raises:
        AttributeError: 模块无该属性。
    """
    return getattr(_impl, name)


if __name__ == "__main__":  # pragma: no cover - 模块直跑入口（部署与用例都走 main()）
    with worker_id_lease_sync():
        raise SystemExit(main())
