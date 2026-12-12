"""数据包清单命令（16-1 第三批）：装载声明 → 解析数据文件 → 生成 `deploy/initdata/manifest.json`。

用法：

```bash
cd backend
uv run python -m ops.seed_package            # 生成 / 覆盖清单
uv run python -m ops.seed_package --check    # 只比对，不写盘；漂移退出码 1
```

口径：

- **清单是投影**：字段全部来自种子声明与数据文件，不在此处新增口径；
- **装载即校验**：走与运行期同一装载入口（`load_product_manifests`），声明非法直接拒；
- **数据文件解析**：按模型元数据的物理列做列白名单，结构与类型非法即拒；
- **漂移判据**：`--check` 比对整份清单文本，含 `data_sha256`（数据文件字节摘要），
  改声明或改数据文件未重生成清单都会被拦住。

退出码：`0` 成功 / `1` 清单漂移 / `2` 装载或解析失败 / `64` 参数错误（argparse 固定为 2）。
"""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Sequence
from pathlib import Path

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
)
from bms_core.core.exceptions import CatalogError, ConfigError
from bms_core.core.paths import resolve_backend_root
from bms_core.db.migration import BASE_MODEL_MODULES, COMMON_MODEL_MODULES
from bms_core.models.base import Base
from bms_core.registry.products import load_product_manifests
from bms_core.seed.datafile import DataFileError, load_data_file
from bms_core.seed.executor import data_seed_path
from bms_core.seed.package import build_manifest, dumps_manifest, file_sha256
from bms_core.services.module_registry import seed_catalog_view

RUN_IMAGE = "*"
"""本脚本只依赖 `bms_core` 与 `ops`（不导入任何服务包），任意服务镜像均可运行。"""

MANIFEST_RELATIVE = "deploy/initdata/manifest.json"
"""清单相对后端工程根上级（仓库根）的路径。"""

EXIT_OK = 0
"""成功或清单一致。"""

EXIT_DRIFT = 1
"""清单漂移（需要重新生成）。"""

EXIT_LOAD = 2
"""声明装载 / 数据文件解析失败。"""


def manifest_path() -> Path:
    """取清单绝对路径。

    Returns:
        Path: `deploy/initdata/manifest.json`。
    """
    return resolve_backend_root("alembic.ini").parent / MANIFEST_RELATIVE


def build_manifest_text() -> str:
    """装载声明、解析全部数据文件并生成清单文本。

    Returns:
        str: 清单 JSON 文本（稳定排序，末尾换行）。

    Raises:
        DataFileError: 数据文件不存在 / 结构非法 / 列不存在。
        CatalogError: 声明装载或校验失败。
    """
    _import_model_modules()
    manifests = load_product_manifests(ConcurrentStableFrozenList())
    _ = manifests
    records = ConcurrentStableFrozenList(seed_catalog_view())
    columns = _columns_of()
    hashes: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for record in records:
        if record.kind != "data":
            continue
        path = data_seed_path(record.data_file)
        package = load_data_file(path, columns_of=columns)
        if package.seed and package.seed != record.name:
            raise DataFileError(f"数据文件声明的种子名不一致：{path} → {package.seed}（应为 {record.name}）")
        hashes.set(record.name, file_sha256(path))
    return dumps_manifest(build_manifest(records, data_hashes=ConcurrentStableFrozenDict(hashes)))


def main(argv: Sequence[str] | None = None) -> int:  # bare-collections:allow（argparse 入参边界）
    """入口。

    Args:
        argv: 命令行参数（None 取 `sys.argv`）。

    Returns:
        int: 退出码（0 成功 / 1 清单漂移 / 2 装载或解析失败）。
    """
    args = _build_parser().parse_args(argv)
    try:
        text = build_manifest_text()
    except (CatalogError, ConfigError, DataFileError, OSError, ValueError) as exc:
        print(f"[seed_package] 生成失败：{exc}", file=sys.stderr)
        return EXIT_LOAD
    path = manifest_path()
    if args.check:
        if not path.is_file():
            print(f"[seed_package] 清单缺失：{path}", file=sys.stderr)
            return EXIT_DRIFT
        current = path.read_bytes().decode("utf-8")
        if current == text:
            print(f"[seed_package] 清单一致：{path}")
            return EXIT_OK
        print(f"[seed_package] 清单漂移：{path}（请重跑 python -m ops.seed_package）", file=sys.stderr)
        return EXIT_DRIFT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    print(f"[seed_package] 已生成：{path}")
    return EXIT_OK


def _build_parser() -> argparse.ArgumentParser:
    """构建命令行解析器。

    Returns:
        argparse.ArgumentParser: 解析器。
    """
    parser = argparse.ArgumentParser(description="初始化数据包清单（生成 / 校验）")
    parser.add_argument("--check", action="store_true", help="只比对现有清单，不写盘；漂移退出码 1")
    return parser


def _import_model_modules() -> None:
    """导入全量共享模型，使 `Base.metadata` 具备数据文件引用的表与物理列。"""
    for module in (*COMMON_MODEL_MODULES, *BASE_MODEL_MODULES):
        importlib.import_module(module)


def _columns_of() -> ConcurrentStableFrozenDict[str, ConcurrentStableFrozenList[str]]:
    """构造「表名 → 物理列名」映射（数据文件列白名单）。"""
    mapping: ConcurrentStableDict[str, ConcurrentStableFrozenList[str]] = ConcurrentStableDict()
    for name, table in Base.metadata.tables.items():
        mapping.set(name, ConcurrentStableFrozenList(table.c.keys()))
    return ConcurrentStableFrozenDict(mapping)


if __name__ == "__main__":  # pragma: no cover - 模块直跑入口（部署与用例都走 main()）
    raise SystemExit(main())
