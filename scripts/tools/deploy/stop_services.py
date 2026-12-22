#!/usr/bin/env python3
"""停止开发期业务栈（应用服务 + jobs + 周边产品），保留基础设施。

为什么单独一个脚本：功能开发期只需要数据库 / GitLab / Kiwi 等基础设施常驻；9 个业务服务、
5 个 jobs 与 msg / mdm / event-worker 只在真机验收窗口需要。验收后忘记停会持续占内存，
jobs 还会空转 CPU。本脚本把「停哪些」固化成显式清单，避免误停基础设施。

口径：

- **只停显式清单内的容器**（按容器名匹配，不存在即忽略），不使用 `docker compose down`，
  不删卷、不删镜像，数据保留；
- **不碰基础设施**：MySQL / PostgreSQL / Redis / MinIO / GitLab / Runner / Kiwi /
  可观测栈 / 网关 / Keycloak 均不在清单内；
- 可重复执行：已停的容器不报错；
- `--dry-run` 只列出将停的容器；`--business-only` 跳过 msg / mdm / event-worker。

用法：

```bash
python3 scripts/tools/deploy/stop_services.py --deploy-dir deploy --dry-run
python3 scripts/tools/deploy/stop_services.py --deploy-dir deploy
```
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
"""仓库根（`scripts/tools/deploy/stop_services.py` 上溯 3 级）。"""

_SRC_ROOT = REPO_ROOT / "backend" / "libs" / "bms_core" / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from bms_core.core.concurrent import ConcurrentStableList  # noqa: E402

BUSINESS_CONTAINERS = ConcurrentStableList(
    [
        "bms-platform",
        "bms-platform-jobs",
        "bms-identity",
        "bms-tenant",
        "bms-tenant-jobs",
        "bms-file",
        "bms-file-jobs",
        "bms-notification",
        "bms-notification-jobs",
        "bms-search",
        "bms-ai",
        "bms-report",
        "bms-report-jobs",
        "bms-workflow",
        "bms-workflow-jobs",
        "bms-open",
        "bms-txn",
    ]
)
"""bms 业务服务与常驻 jobs（编排名 `bms-<服务>` / `bms-<服务>-jobs`）。"""

PRODUCT_CONTAINERS = ConcurrentStableList(["msg", "msg-1", "msg-2", "msg-3", "mdm", "bms-event-worker", "event-worker"])
"""产品服务与事件 worker（未部署时按不存在忽略）。"""


def running_containers() -> ConcurrentStableList[str]:
    """取当前运行中的容器名。

    Returns:
        ConcurrentStableList[str]: 容器名（插入序）。

    Raises:
        RuntimeError: Docker 不可用或命令失败（不静默当作「没有容器」）。
    """
    result = subprocess.run(
        ["docker", "ps", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"docker ps 失败（退出码 {result.returncode}）：{detail}")
    return ConcurrentStableList(line.strip() for line in result.stdout.splitlines() if line.strip())


def select_targets(*, business_only: bool) -> ConcurrentStableList[str]:
    """按显式清单挑选当前存在的容器。

    Args:
        business_only: 是否跳过产品服务 / 事件 worker。

    Returns:
        ConcurrentStableList[str]: 需要停止的容器名（清单顺序）。
    """
    running = running_containers()
    candidates = (
        BUSINESS_CONTAINERS if business_only else ConcurrentStableList((*BUSINESS_CONTAINERS, *PRODUCT_CONTAINERS))
    )
    return ConcurrentStableList(name for name in candidates if name in running)


def stop(targets: ConcurrentStableList[str], *, timeout: int) -> None:
    """停止目标容器（不删卷 / 镜像）。

    Args:
        targets: 容器名。
        timeout: 每个容器的优雅停止超时（秒）。

    Raises:
        RuntimeError: `docker stop` 失败。
    """
    result = subprocess.run(
        ["docker", "stop", "--time", str(timeout), *targets],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.stdout.strip():
        print(result.stdout.strip())
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"docker stop 失败（退出码 {result.returncode}）：{detail}")


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """入口。

    Args:
        argv: 命令行参数（None 取进程参数）。

    Returns:
        int: 0 成功；1 Docker 不可用或停止失败。
    """
    parser = argparse.ArgumentParser(description="停止开发期业务栈（保留基础设施）")
    parser.add_argument("--deploy-dir", type=Path, default=Path("deploy"), help="部署目录（仅用于提示，不再读取 .env）")
    parser.add_argument("--dry-run", action="store_true", help="只列出将停的容器")
    parser.add_argument("--business-only", action="store_true", help="跳过 msg / mdm / event-worker")
    parser.add_argument("--timeout", type=int, default=30, help="优雅停止超时（秒，缺省 30）")
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        targets = select_targets(business_only=args.business_only)
    except RuntimeError as exc:
        print(f"[stop] {exc}", file=sys.stderr)
        return 1

    print(f"[stop] 部署目录：{args.deploy_dir.resolve()}")
    if not targets:
        print("[stop] 清单内的业务容器均未运行，无需停止")
        return 0
    print(f"[stop] 将停止 {len(targets)} 个容器：")
    for name in targets:
        print(f"  - {name}")
    if args.dry_run:
        print("[stop] --dry-run：未执行停止")
        return 0
    try:
        stop(targets, timeout=args.timeout)
    except RuntimeError as exc:
        print(f"[stop] {exc}", file=sys.stderr)
        return 1
    print("[stop] 完成：业务栈已停；基础设施未触碰")
    return 0


if __name__ == "__main__":
    sys.exit(main())
