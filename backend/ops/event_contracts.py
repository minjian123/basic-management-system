"""事件契约快照命令行：导出 / 校验事件契约与订阅（平台默认声明为单一来源）。

用法::

    uv run python -m ops.event_contracts export          # 校验兼容后写入快照
    uv run python -m ops.event_contracts export --print  # 导出并打印
    uv run python -m ops.event_contracts check           # 零漂移 + 兼容校验（CI / 预检用）
    uv run python -m ops.event_contracts check --root .  # 指定仓库根
    uv run python -m ops.event_contracts check --product-contracts {产品包}.events  # 并入产品侧声明

- 注册表：`register_platform_event_contracts()` 登记平台默认契约（现行 38 条）；产品侧契约经
  `register_product_event_contracts()`（bms 侧空清单）或 `--product-contracts <模块路径>` 注入
  （产品侧声明模块须暴露 `register_product_event_contracts(registry)`，缺件即拒、不静默降级）；
  校验与兼容判定在 `bms_core/events/contracts.py`。
- 快照：`deploy/events/contracts.json`（确定性 JSON，缩进 2 / 键排序 / 非 ASCII 直出 + 尾换行；
  同代码 → 同文本，供 Git 比对与零漂移校验；每条契约含 `subscribable` 可订阅布尔元数据）。
- `export` 先做兼容校验（字段只增不删 / 新增可选 / 破坏性升主版本 / 事件类型不删除 /
  主版本升级订阅覆盖），违规不写文件并退出 1；`check` 用于 CI 与本地预检。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import cast

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import EventContractError
from bms_core.events.contracts import (
    EVENT_SNAPSHOT_PATH,
    EventContract,
    EventContractRegistry,
    EventSubscription,
    check_snapshot_compatibility,
    default_event_contract_registry,
    parse_event_snapshot,
    render_event_snapshot,
    validate_event_registry,
)
from bms_core.events.platform_events import register_platform_event_contracts
from bms_core.events.product_events import register_product_event_contracts
from bms_core.services.module_registry import known_event_domains

RUN_IMAGE = "*"
"""本脚本只依赖 `bms_core` 与 `ops`（不导入任何服务包），任意服务镜像均可运行。"""
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = _BACKEND_ROOT.parent
"""仓库根（`backend/` 的父目录）。"""


def snapshot_path(root: Path) -> Path:
    """快照文件绝对路径。

    Args:
        root: 仓库根。

    Returns:
        Path: `<root>/deploy/events/contracts.json`。
    """
    return root / EVENT_SNAPSHOT_PATH


PRODUCT_CONTRACT_HOOK = "register_product_event_contracts"
"""产品事件契约声明模块须暴露的登记入口函数名（`--product-contracts` 导入后调用）。"""


def build_registry(product_contracts: str | None = None) -> EventContractRegistry:
    """构建现行事件契约注册表（平台默认声明 + 可选产品侧声明）。

    Args:
        product_contracts: 产品事件契约声明模块路径（点分，如 `{产品包}.events.contracts`）；
            None 只登记平台默认声明（bms 侧产品清单为空清单）。

    Returns:
        EventContractRegistry: 注册表实例。

    Raises:
        EventContractError: 产品契约模块不可导入或缺少登记入口（fail-closed）。
    """
    registry = default_event_contract_registry()
    register_platform_event_contracts(registry)
    register_product_event_contracts(registry=registry)
    if product_contracts:
        load_product_contracts(registry, product_contracts)
    return registry


def load_product_contracts(registry: EventContractRegistry, module_path: str) -> None:
    """导入产品事件契约声明模块并调用其登记入口（缺件即拒，不静默降级）。

    Args:
        registry: 目标注册表。
        module_path: 产品侧声明模块路径（点分）。

    Raises:
        EventContractError: 模块不可导入或缺少 `register_product_event_contracts(registry)` 入口。
    """
    try:
        module = import_module(module_path)
    except ModuleNotFoundError as exc:
        raise EventContractError(f"产品事件契约模块不可导入：{module_path}（{exc}）") from exc
    hook = getattr(module, PRODUCT_CONTRACT_HOOK, None)
    if not callable(hook):
        raise EventContractError(f"产品事件契约模块缺少 {PRODUCT_CONTRACT_HOOK}(registry)：{module_path}")
    cast("Callable[[EventContractRegistry], None]", hook)(registry)


def load_snapshot(
    root: Path,
) -> tuple[ConcurrentStableList[EventContract], ConcurrentStableList[EventSubscription]] | None:
    """读取已提交快照（缺件 None）。

    Args:
        root: 仓库根。

    Returns:
        tuple[tuple[EventContract, ...], tuple[EventSubscription, ...]] | None: （契约清单，订阅清单）。

    Raises:
        EventContractError: 快照结构非法。
    """
    path = snapshot_path(root)
    if not path.is_file():
        return None
    return parse_event_snapshot(json.loads(path.read_text(encoding="utf-8")))


def _registry_errors(registry: EventContractRegistry) -> ConcurrentStableList[str]:
    """注册表校验明细。

    Args:
        registry: 事件契约注册表。

    Returns:
        ConcurrentStableList[str]: 违规明细。
    """
    return ConcurrentStableList(validate_event_registry(registry, domains=known_event_domains()))


def export(root: Path, *, to_stdout: bool = False, product_contracts: str | None = None) -> int:
    """校验兼容后导出快照。

    Args:
        root: 仓库根。
        to_stdout: 是否同时打印快照内容。
        product_contracts: 产品事件契约声明模块路径（点分）；None 只导出平台默认声明。

    Returns:
        int: 退出码（0 成功；1 有违规 / 产品契约声明不可用）。
    """
    try:
        registry = build_registry(product_contracts)
    except EventContractError as exc:
        print("事件契约导出失败（产品契约声明不可用）：")
        print(f"  - {exc}")
        return 1
    errors = _registry_errors(registry)
    try:
        previous = load_snapshot(root)
    except (EventContractError, json.JSONDecodeError) as exc:
        errors.add(f"已提交快照不可解析：{EVENT_SNAPSHOT_PATH}（{exc}）")
        previous = None
    if previous is not None:
        errors.update(check_snapshot_compatibility(ConcurrentStableList(previous[0]), registry))
    if errors:
        print("事件契约导出失败（兼容校验未通过）：")
        for error in errors:
            print(f"  - {error}")
        return 1
    text = render_event_snapshot(registry)
    path = snapshot_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(
        f"事件契约快照已写入：{EVENT_SNAPSHOT_PATH}"
        f"（契约 {len(registry.contracts())} 条 / 订阅 {len(registry.subscriptions())} 条）"
    )
    if to_stdout:
        print(text)
    return 0


INPUT_PREFIXES = ("backend/libs/bms_core/src/bms_core/events/", "deploy/events/")
"""事件契约判据的输入面：平台事件声明 / 契约实现 / 快照文件。

判据是「注册表 ↔ 快照零漂移」，本质是全量产物对账，无法只判单个文件；因此增量模式只按**输入面**
收敛——业务代码（服务实现、接口、迁移）改动不触发本判据，命中输入面时按全量判（只读这几处，秒级）。
"""


def touched_by(listed: ConcurrentStableList[str]) -> bool:
    """判断改动是否触及事件契约的输入面。

    Args:
        listed: 改动文件清单（仓根相对）。

    Returns:
        bool: 触及返回 True。
    """
    return any(rel.startswith(INPUT_PREFIXES) for rel in listed)


def read_changed(path: str) -> ConcurrentStableList[str]:
    """读取改动文件清单。

    Args:
        path: 清单路径；`-` 表示从标准输入读取（门禁直接传参，不落临时清单）。

    Returns:
        ConcurrentStableList[str]: 相对路径清单（空行与注释略过）。

    Raises:
        OSError: 清单不可读。
    """
    listed: ConcurrentStableList[str] = ConcurrentStableList()
    content = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    for line in content.splitlines():
        text = line.strip()
        if text and not text.startswith("#"):
            listed.add(text)
    return listed


def check(root: Path, *, product_contracts: str | None = None, files_from: str = "") -> int:
    """注册表校验 + 兼容校验 + 快照零漂移（CI / 预检门禁）。

    Args:
        root: 仓库根。
        product_contracts: 产品事件契约声明模块路径（点分）；None 只校验平台默认声明。
        files_from: 改动文件清单（增量只在触及输入面时判；空串全量）。

    Returns:
        int: 退出码（0 一致 / 本次不涉及；1 不一致 / 产品契约声明不可用；2 清单不可读）。
    """
    if files_from:
        try:
            listed = read_changed(files_from)
        except OSError as exc:
            print(f"事件契约校验：改动清单不可读（{exc}）")
            return 2
        if not touched_by(listed):
            print("事件契约校验通过：本次改动未触及事件声明 / 契约实现 / 快照，跳过")
            return 0
        print("事件契约增量模式：改动触及输入面，按全量校验")
    try:
        registry = build_registry(product_contracts)
    except EventContractError as exc:
        print("事件契约校验失败（产品契约声明不可用）：")
        print(f"  - {exc}")
        return 1
    errors = _registry_errors(registry)
    try:
        previous = load_snapshot(root)
    except (EventContractError, json.JSONDecodeError) as exc:
        errors.add(f"已提交快照不可解析：{EVENT_SNAPSHOT_PATH}（{exc}）")
        previous = None
    if previous is None:
        errors.add(f"事件契约快照缺失：{EVENT_SNAPSHOT_PATH}（请运行 export）")
    else:
        errors.update(check_snapshot_compatibility(ConcurrentStableList(previous[0]), registry))
        path = snapshot_path(root)
        if path.read_text(encoding="utf-8") != render_event_snapshot(registry):
            errors.add(f"事件契约快照与现行注册表漂移：{EVENT_SNAPSHOT_PATH}（请运行 export 重导出）")
    if errors:
        print("事件契约校验失败：")
        for error in errors:
            print(f"  - {error}")
        return 1
    print(
        f"事件契约校验通过：契约 {len(registry.contracts())} 条 / 订阅 {len(registry.subscriptions())} 条，"
        f"快照零漂移（{EVENT_SNAPSHOT_PATH}）"
    )
    return 0


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """命令行入口。

    Args:
        argv: 参数列表（缺省取进程参数）。

    Returns:
        int: 退出码。
    """
    parser = argparse.ArgumentParser(description="事件契约快照（导出 / 校验）")
    subcommands = parser.add_subparsers(dest="command", required=True)
    export_parser = subcommands.add_parser("export", help="校验兼容后写入快照")
    export_parser.add_argument("--print", dest="to_stdout", action="store_true", help="同时打印快照内容")
    export_parser.add_argument("--root", default=str(REPO_ROOT), help="仓库根（默认 backend 的父目录）")
    export_parser.add_argument(
        "--product-contracts",
        default=None,
        help="产品事件契约声明模块路径（点分；该模块须暴露 register_product_event_contracts(registry)）",
    )
    check_parser = subcommands.add_parser("check", help="零漂移 + 兼容校验")
    check_parser.add_argument("--root", default=str(REPO_ROOT), help="仓库根（默认 backend 的父目录）")
    check_parser.add_argument(
        "--files-from",
        default="",
        help="改动文件清单（增量只在触及事件声明 / 契约实现 / 快照时判）",
    )
    check_parser.add_argument(
        "--product-contracts",
        default=None,
        help="产品事件契约声明模块路径（点分；该模块须暴露 register_product_event_contracts(registry)）",
    )
    args = parser.parse_args(argv)
    if args.command == "export":
        return export(Path(args.root), to_stdout=bool(args.to_stdout), product_contracts=args.product_contracts)
    return check(Path(args.root), product_contracts=args.product_contracts, files_from=str(args.files_from))


if __name__ == "__main__":
    sys.exit(main())
