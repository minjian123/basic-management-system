"""种子 SQL 生成命令（16-4）：声明 + 数据文件 → `deploy/initdata/sql/**` 与渲染清单。

用法：

```bash
cd backend
uv run python -m ops.render_seed_sql                     # 渲染全部已实现方言
uv run python -m ops.render_seed_sql --dialect postgres  # 只渲一种（可重复）
uv run python -m ops.render_seed_sql --check             # 只比对，不写盘；漂移退出码 1
uv run python -m ops.render_seed_sql --only seed-config  # 只把指定种子打到标准输出
uv run python -m ops.render_seed_sql --self-test         # 内存 SQLite 真执行自测
```

口径：

- 生成物落 `deploy/initdata/sql/<方言>/<库类别>/<归属层级>/<种子>.sql`，与数据文件分树；
- 渲染清单落 `deploy/initdata/sql/render-manifest.json`（16-1 的 `manifest.json` 不动）；
- 同内容同字节（不写生成时间），`--check` 按内容判定漂移；
- 退出码：`0` 成功 / `1` 漂移 / `2` 生成失败 / `3` 前置错误 / `64` 用法。
"""

from __future__ import annotations

import argparse
import importlib
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from sqlalchemy import Table
from sqlalchemy.dialects import sqlite as sqlite_dialect
from sqlalchemy.schema import CreateTable

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import CatalogError, ConfigError
from bms_core.core.objects import BaseValueObject
from bms_core.core.paths import resolve_backend_root
from bms_core.db.migration import BASE_MODEL_MODULES, COMMON_MODEL_MODULES
from bms_core.models.base import Base
from bms_core.registry.products import load_product_manifests
from bms_core.seed.datafile import (
    DataFileError,
    DataPackage,
    DataRow,
    data_seed_path,
    load_data_file,
)
from bms_core.seed.fingerprint import effective_db_kind, seed_fingerprint
from bms_core.seed.render import (
    IMPLEMENTED_DIALECTS,
    PLANNED_DIALECTS,
    DialectNotImplementedError,
    RenderedSeed,
    RenderError,
    RenderManifestEntry,
    UnknownDialectError,
    dumps_render_manifest,
    render_seed,
    text_sha256,
)
from bms_core.seed.render.literal import ScriptLiteralError
from bms_core.services.module_registry import SeedRecord, seed_catalog_view

RUN_IMAGE = "*"
"""本脚本只依赖 `bms_core` 与 `ops`（不导入任何服务包），任意服务镜像均可运行。"""

EXIT_OK = 0
"""成功或清单一致。"""

EXIT_DRIFT = 1
"""生成物 / 清单漂移（需要重新生成）。"""

EXIT_GENERATE = 2
"""数据文件 / 声明 / 渲染失败。"""

EXIT_PRECONDITION = 3
"""前置错误（未实现方言 / 声明装载 / 模型导入 / 指名不存在）。"""

EXIT_USAGE = 64
"""用法错误（参数非法）。"""

INITDATA_RELATIVE = "deploy/initdata"
"""数据包根（相对仓库根）。"""

RENDER_SUBDIR = "sql"
"""生成物子目录（与数据文件分树）。"""

MANIFEST_NAME = "render-manifest.json"
"""渲染清单文件名。"""

SELF_TEST_TABLE = "sys_archive_policy"
"""自测用表（列少、无外键、现有用例同款）。"""


@dataclass(frozen=True)
class Artifact(BaseValueObject):
    """一个待写盘的生成物。"""

    relative: str
    """相对 `deploy/initdata/` 的路径（以 `sql/` 开头）。"""

    text: str
    """脚本全文（LF、末尾换行）。"""


@dataclass(frozen=True)
class SeedSource(BaseValueObject):
    """一个种子及其数据包（`kind=code` 无数据包）。"""

    record: SeedRecord
    package: DataPackage | None


def initdata_root() -> Path:
    """数据包根绝对路径。

    Returns:
        Path: `<仓库根>/deploy/initdata`。
    """
    return resolve_backend_root("alembic.ini").parent / INITDATA_RELATIVE


def render_root() -> Path:
    """生成物根绝对路径。

    Returns:
        Path: `<仓库根>/deploy/initdata/sql`。
    """
    return initdata_root() / RENDER_SUBDIR


def manifest_path() -> Path:
    """渲染清单绝对路径。

    Returns:
        Path: `<仓库根>/deploy/initdata/sql/render-manifest.json`。
    """
    return render_root() / MANIFEST_NAME


def select_dialects(names: ConcurrentStableFrozenList[str]) -> ConcurrentStableFrozenList[str]:
    """校验并归一 `--dialect`（去重保序；未实现方言报前置错误、未知方言报用法错误）。

    Args:
        names: 命令行传入的方言名（空表示全部已实现方言）。

    Returns:
        ConcurrentStableFrozenList[str]: 生效方言名。

    Raises:
        DialectNotImplementedError: 已登记扩展位但未实现。
        UnknownDialectError: 未知方言名。
    """
    chosen: ConcurrentStableList[str] = ConcurrentStableList()
    for name in names or IMPLEMENTED_DIALECTS:
        if name in chosen:
            continue
        if name in PLANNED_DIALECTS:
            raise DialectNotImplementedError(name)
        if name not in IMPLEMENTED_DIALECTS:
            raise UnknownDialectError(name)
        chosen.add(name)
    return ConcurrentStableFrozenList(chosen)


def load_sources() -> ConcurrentStableFrozenList[SeedSource]:
    """装载声明并解析全部数据文件（与运行期同一装载入口）。

    Returns:
        ConcurrentStableFrozenList[SeedSource]: 按（库类别, 归属, 种子名）稳定排序的种子源。

    Raises:
        CatalogError: 声明装载或校验失败。
        ConfigError: 配置错误。
        DataFileError: 数据文件不存在 / 结构非法 / 列不存在。
    """
    _import_model_modules()
    manifests = load_product_manifests(ConcurrentStableFrozenList())
    _ = manifests
    records = ConcurrentStableFrozenList(seed_catalog_view())
    columns = _columns_of()
    sources: ConcurrentStableList[SeedSource] = ConcurrentStableList()
    for record in sorted(records, key=lambda item: (effective_db_kind(item), item.owner_level, item.name)):
        if record.kind != "data":
            sources.add(SeedSource(record=record, package=None))
            continue
        path = data_seed_path(record.data_file)
        package = load_data_file(path, columns_of=columns)
        if package.seed and package.seed != record.name:
            raise DataFileError(f"数据文件声明的种子名不一致：{path} → {package.seed}（应为 {record.name}）")
        sources.add(SeedSource(record=record, package=package))
    return ConcurrentStableFrozenList(sources)


def build_artifacts(
    dialect_names: ConcurrentStableFrozenList[str],
    sources: ConcurrentStableFrozenList[SeedSource] | None = None,
) -> tuple[ConcurrentStableFrozenList[Artifact], str]:
    """渲染全部可渲染种子并生成渲染清单。

    Args:
        dialect_names: 目标方言（已校验、去重）。
        sources: 已装载的种子源（None 时现装载，便于用例复用）。

    Returns:
        tuple: （生成物, 清单文本）。

    Raises:
        DataFileError: 数据文件非法。
        RenderError: 表列 / 引用 / 默认值不满足。
        ScriptLiteralError: 值无法渲染。
        UnknownDialectError: 未知方言。
        DialectNotImplementedError: 未实现方言。
    """
    items = sources if sources is not None else load_sources()
    tables: ConcurrentStableFrozenDict[str, Table] = ConcurrentStableFrozenDict(Base.metadata.tables)
    artifacts: ConcurrentStableList[Artifact] = ConcurrentStableList()
    entries: ConcurrentStableList[RenderManifestEntry] = ConcurrentStableList()
    for source in items:
        record = source.record
        db_kind = effective_db_kind(record)
        if record.kind != "data" or source.package is None:
            entries.add(
                RenderManifestEntry(
                    name=record.name,
                    dialect="",
                    db_kind=db_kind,
                    owner_level=record.owner_level,
                    declared_version=record.declared_version,
                    policy=record.policy,
                    content_hash=seed_fingerprint(record),
                    sql_file="",
                    sql_sha256="",
                    renderable=False,
                    code_reason=record.code_reason,
                )
            )
            continue
        for dialect_name in dialect_names:
            rendered = render_seed(record, source.package, dialect_name=dialect_name, tables=tables)
            relative = _artifact_relative(record, db_kind, rendered)
            artifacts.add(Artifact(relative=relative, text=rendered.text))
            entries.add(
                RenderManifestEntry(
                    name=record.name,
                    dialect=rendered.dialect,
                    db_kind=db_kind,
                    owner_level=record.owner_level,
                    declared_version=record.declared_version,
                    policy=record.policy,
                    content_hash=rendered.content_hash,
                    sql_file=relative,
                    sql_sha256=text_sha256(rendered.text),
                    renderable=True,
                    code_reason="",
                )
            )
    ordered_artifacts = ConcurrentStableFrozenList(sorted(artifacts, key=lambda item: item.relative))
    ordered_entries = ConcurrentStableFrozenList(
        sorted(entries, key=lambda item: (item.dialect, item.db_kind, item.owner_level, item.name))
    )
    return ordered_artifacts, dumps_render_manifest(ordered_entries)


def write_artifacts(artifacts: ConcurrentStableFrozenList[Artifact], manifest_text: str) -> ConcurrentStableList[str]:
    """写生成物与清单，并清掉不再生成的旧 `.sql`。

    Args:
        artifacts: 生成物。
        manifest_text: 清单文本。

    Returns:
        ConcurrentStableList[str]: 已删除的旧文件（相对路径，供输出）。
    """
    root = render_root()
    root.mkdir(parents=True, exist_ok=True)
    expected: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for artifact in artifacts:
        expected.set(artifact.relative, artifact.text)
        path = initdata_root() / artifact.relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(artifact.text.encode("utf-8"))
    removed: ConcurrentStableList[str] = ConcurrentStableList()
    base = initdata_root()
    for path in sorted(root.rglob("*.sql")):
        relative = path.relative_to(base).as_posix()
        if relative not in expected:
            path.unlink()
            removed.add(relative)
    manifest_path().write_bytes(manifest_text.encode("utf-8"))
    return removed


def check_artifacts(artifacts: ConcurrentStableFrozenList[Artifact], manifest_text: str) -> ConcurrentStableList[str]:
    """比对内存生成物与磁盘（不写盘）。

    Args:
        artifacts: 生成物。
        manifest_text: 清单文本。

    Returns:
        ConcurrentStableList[str]: 漂移说明（空表示一致）。
    """
    drift: ConcurrentStableList[str] = ConcurrentStableList()
    base = initdata_root()
    expected: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for artifact in artifacts:
        expected.set(artifact.relative, artifact.text)
        path = base / artifact.relative
        if not path.is_file():
            drift.add(f"缺失：{artifact.relative}")
            continue
        if path.read_bytes() != artifact.text.encode("utf-8"):
            drift.add(f"内容漂移：{artifact.relative}")
    root = render_root()
    if root.is_dir():
        for path in sorted(root.rglob("*.sql")):
            relative = path.relative_to(base).as_posix()
            if relative not in expected:
                drift.add(f"多余：{relative}")
    path = manifest_path()
    if not path.is_file():
        drift.add(f"缺失：{RENDER_SUBDIR}/{MANIFEST_NAME}")
    elif path.read_bytes() != manifest_text.encode("utf-8"):
        drift.add(f"内容漂移：{RENDER_SUBDIR}/{MANIFEST_NAME}")
    return drift


def main(argv: Sequence[str] | None = None) -> int:  # bare-collections:allow（argparse 入参边界）
    """入口。

    Args:
        argv: 命令行参数（None 取 `sys.argv`）。

    Returns:
        int: 退出码（0 成功 / 1 漂移 / 2 生成失败 / 3 前置错误 / 64 用法）。
    """
    args = _build_parser().parse_args(argv)
    if args.self_test:
        return _self_test()
    try:
        dialect_names = select_dialects(ConcurrentStableFrozenList(args.dialect or []))
        sources = load_sources()
        artifacts, manifest_text = build_artifacts(dialect_names, sources)
        if args.only:
            return _print_only(args.only, sources, dialect_names)
        if args.check:
            drift = check_artifacts(artifacts, manifest_text)
            if drift:
                print("[render_seed_sql] 生成物漂移：", file=sys.stderr)
                for item in drift:
                    print(f"  - {item}", file=sys.stderr)
                print("[render_seed_sql] 请重跑 python -m ops.render_seed_sql 重新生成", file=sys.stderr)
                return EXIT_DRIFT
            print(f"[render_seed_sql] 生成物一致：{len(artifacts)} 个脚本")
            return EXIT_OK
        removed = write_artifacts(artifacts, manifest_text)
        print(f"[render_seed_sql] 已生成：{len(artifacts)} 个脚本 → {render_root()}")
        for item in removed:
            print(f"[render_seed_sql] 已清理旧文件：{item}")
        return EXIT_OK
    except UnknownDialectError as exc:
        print(f"[render_seed_sql] 用法错误：{exc}", file=sys.stderr)
        return EXIT_USAGE
    except DialectNotImplementedError as exc:
        print(f"[render_seed_sql] 前置错误：{exc}", file=sys.stderr)
        return EXIT_PRECONDITION
    except (DataFileError, RenderError, ScriptLiteralError, ValueError) as exc:
        print(f"[render_seed_sql] 生成失败：{exc}", file=sys.stderr)
        return EXIT_GENERATE
    except (CatalogError, ConfigError, ImportError, OSError) as exc:
        print(f"[render_seed_sql] 前置错误：{exc}", file=sys.stderr)
        return EXIT_PRECONDITION


def _artifact_relative(record: SeedRecord, db_kind: str, rendered: RenderedSeed) -> str:
    """生成物相对路径（相对 `deploy/initdata/`）。

    Args:
        record: 种子声明。
        db_kind: 生效库类别。
        rendered: 渲染结果。

    Returns:
        str: `sql/<方言>/<库类别>/<归属>/<种子>.sql`。
    """
    return f"{RENDER_SUBDIR}/{rendered.dialect}/{db_kind}/{record.owner_level}/{record.name}.sql"


def _print_only(
    name: str,
    sources: ConcurrentStableFrozenList[SeedSource],
    dialect_names: ConcurrentStableFrozenList[str],
) -> int:
    """把指定种子渲染到标准输出（不写盘、不动清单）。

    Args:
        name: 种子名。
        sources: 已装载的种子源。
        dialect_names: 目标方言。

    Returns:
        int: 退出码（0 成功 / 3 指名不存在）。
    """
    source = next((item for item in sources if item.record.name == name), None)
    if source is None:
        print(f"[render_seed_sql] 前置错误：未找到种子 {name}", file=sys.stderr)
        return EXIT_PRECONDITION
    if source.package is None:
        print(f"[render_seed_sql] 种子 {name} 为代码例外，不渲染：{source.record.code_reason}")
        return EXIT_OK
    tables: ConcurrentStableFrozenDict[str, Table] = ConcurrentStableFrozenDict(Base.metadata.tables)
    for dialect_name in dialect_names:
        rendered = render_seed(source.record, source.package, dialect_name=dialect_name, tables=tables)
        print(f"-- ===== {name} / {dialect_name} =====")
        print(rendered.text, end="")
    return EXIT_OK


def _build_parser() -> argparse.ArgumentParser:
    """构建命令行解析器（用法错误退 64）。

    Returns:
        argparse.ArgumentParser: 解析器。
    """
    parser = _UsageParser(description="初始化种子 SQL 渲染（生成 / 校验）")
    parser.add_argument("--check", action="store_true", help="只比对生成物，不写盘；漂移退出码 1")
    parser.add_argument("--only", default="", help="只把指定种子渲染到标准输出（不写盘）")
    parser.add_argument(
        "--dialect",
        action="append",
        default=[],
        help="目标方言，可重复（缺省渲染全部已实现方言）",
    )
    parser.add_argument("--self-test", action="store_true", help="内存 SQLite 真执行自测")
    return parser


class _UsageParser(argparse.ArgumentParser):
    """用法错误按统一退出码 64 返回（不用 argparse 缺省的 2，避免与「生成失败」混淆）。"""

    def error(self, message: str) -> NoReturn:
        """打印用法错误并退出 64。

        Args:
            message: argparse 的错误消息。

        Raises:
            SystemExit: 恒抛（退出码 64）。
        """
        print(f"[render_seed_sql] 用法错误：{message}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)


def _import_model_modules() -> None:
    """导入全量共享模型，使 `Base.metadata` 具备数据文件引用的表与物理列。"""
    for module in (*COMMON_MODEL_MODULES, *BASE_MODEL_MODULES):
        importlib.import_module(module)


def _columns_of() -> ConcurrentStableFrozenDict[str, ConcurrentStableFrozenList[str]]:
    """构造「表名 → 物理列名」映射（数据文件列白名单）。

    Returns:
        ConcurrentStableFrozenDict[str, ConcurrentStableFrozenList[str]]: 列白名单。
    """
    mapping: ConcurrentStableDict[str, ConcurrentStableFrozenList[str]] = ConcurrentStableDict()
    for name, table in Base.metadata.tables.items():
        mapping.set(name, ConcurrentStableFrozenList(table.c.keys()))
    return ConcurrentStableFrozenDict(mapping)


def _self_test() -> int:
    """内存 SQLite 真执行自测：渲染 → 建最小表 → 连跑两遍 → 冲突守卫生效。

    Returns:
        int: 退出码（0 通过 / 2 失败）。
    """
    try:
        _import_model_modules()
        tables: ConcurrentStableFrozenDict[str, Table] = ConcurrentStableFrozenDict(Base.metadata.tables)
        table = tables[SELF_TEST_TABLE]
        ledger = tables["sys_seed_ledger"]
        record = SeedRecord(
            name="render-self-test",
            module="",
            entry="",
            service="platform",
            db_key="platform_platform",
            kind="data",
            policy="correct",
            owner_level="platform",
            db_kind="platform",
        )
        row = DataRow(
            table=SELF_TEST_TABLE,
            key=ConcurrentStableFrozenDict({"table_name": "render-self-test"}),
            values=ConcurrentStableFrozenDict(
                {
                    "time_field": "occurred_at",
                    "threshold_days": 30,
                    "retention_days": 60,
                    "target": "archive_db",
                    "batch_size": 500,
                    "status": "enabled",
                    "require_chain": False,
                    "remark": "自测行",
                }
            ),
        )
        package = DataPackage(seed=record.name, rows=ConcurrentStableFrozenList([row]))
        rendered = render_seed(record, package, dialect_name="sqlite", tables=tables)
        for statement in rendered.statements:
            if statement.lstrip().upper().startswith(("BEGIN", "COMMIT")):
                print("[render_seed_sql] 自测失败：脚本不应包含事务控制语句", file=sys.stderr)
                return EXIT_GENERATE
        connection = sqlite3.connect(":memory:")
        try:
            connection.executescript(_sqlite_ddl(table))
            connection.executescript(_sqlite_ddl(ledger))
            _run_statements(connection, rendered)
            first = _select_policy(connection)
            ledger_first = _select_ledger(connection)
            _run_statements(connection, rendered)
            second = _select_policy(connection)
            ledger_second = _select_ledger(connection)
            if first != second:
                print("[render_seed_sql] 自测失败：重复执行改动了业务字段", file=sys.stderr)
                return EXIT_GENERATE
            if ledger_first != ledger_second:
                print("[render_seed_sql] 自测失败：重复执行改动了台账", file=sys.stderr)
                return EXIT_GENERATE
            connection.execute(
                'UPDATE "sys_seed_ledger" SET "content_hash" = ? WHERE "name" = ?',
                ("0" * 64, record.name),
            )
            try:
                connection.execute(rendered.statements[0])
            except sqlite3.IntegrityError:
                connection.rollback()
            else:
                print("[render_seed_sql] 自测失败：冲突守卫未中止执行", file=sys.stderr)
                return EXIT_GENERATE
        finally:
            connection.close()
        print(f"[render_seed_sql] 自测通过：SQLite 内存库执行 {len(rendered.statements)} 条语句，重复执行幂等")
        return EXIT_OK
    except (KeyError, OSError, sqlite3.Error, ValueError) as exc:
        print(f"[render_seed_sql] 自测失败：{exc}", file=sys.stderr)
        return EXIT_GENERATE


def _sqlite_ddl(table: Table) -> str:
    """编译 SQLite 表结构（自测建最小表用）。

    Args:
        table: 表元数据。

    Returns:
        str: `CREATE TABLE` 文本。
    """
    return str(CreateTable(table).compile(dialect=sqlite_dialect.dialect())) + ";"


def _run_statements(connection: sqlite3.Connection, rendered: RenderedSeed) -> None:
    """逐条执行脚本语句。

    Args:
        connection: 内存 SQLite 连接。
        rendered: 渲染结果。
    """
    for statement in rendered.statements:
        connection.execute(statement)


def _select_policy(connection: sqlite3.Connection) -> ConcurrentStableFrozenList[object]:
    """读取自测业务行（业务字段快照）。

    Args:
        connection: 内存 SQLite 连接。

    Returns:
        ConcurrentStableFrozenList[object]: 行值。
    """
    cursor = connection.execute(
        'SELECT "table_name", "time_field", "threshold_days", "retention_days", "target", '
        '"batch_size", "status", "require_chain", "remark" FROM "sys_archive_policy" '
        'WHERE "table_name" = ?',
        ("render-self-test",),
    )
    return ConcurrentStableFrozenList(cursor.fetchall())


def _select_ledger(connection: sqlite3.Connection) -> ConcurrentStableFrozenList[object]:
    """读取自测台账行（版本 / 指纹 / 形态 / 计数快照）。

    Args:
        connection: 内存 SQLite 连接。

    Returns:
        ConcurrentStableFrozenList[object]: 行值。
    """
    cursor = connection.execute(
        'SELECT "declared_version", "content_hash", "source", "inserted_count", "updated_count", '
        '"skipped_count", "retired_count", "version" FROM "sys_seed_ledger" WHERE "name" = ?',
        ("render-self-test",),
    )
    return ConcurrentStableFrozenList(cursor.fetchall())


if __name__ == "__main__":  # pragma: no cover - 模块直跑入口（部署与用例都走 main()）
    raise SystemExit(main())
