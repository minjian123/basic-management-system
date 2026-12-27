#!/usr/bin/env python3
"""查询治理静态护栏：表文件↔模型索引、可排序字段 / 逻辑外键最左列、命名上限与慢 SQL 埋点一致性。

口径见《数据库开发规范》索引 / 性能口径、任务 03_02 详细设计 §6.5：

1. `index_doc_mismatch`：表文件 §3 索引表 ↔ 模型索引 / 唯一约束声明（名称、类型、列序一致）；
   分片日志 4 张、暂缓表 `sys_product_contract` 仅文档，`ai_chat_log` 仅模型（沿用 03_01 例外清单）；
2. `index_budget_over`：每表索引总数（含继承 `BaseModel` 的 `deleted_at` 索引与唯一约束）≤5；
3. `index_naming`：索引名 `idx_` 开头 / 唯一约束名 `uq_` 开头、含表名、长度 ≤64、全仓唯一；
4. `index_redundant_prefix`：索引列序为另一索引 / 唯一约束的最左严格前缀（冗余观察）；
5. `sortable_not_leftmost`：仓储 `sortable_fields` 须由主键 / 单列唯一 / 某索引最左列覆盖；
6. `logical_fk_unindexed`：非主键 `*_id` 列须以最左列索引 / 主键 / 单列唯一覆盖；
7. `slow_sql_config_drift`：`[log]` 慢 SQL 配置键 / 三环境覆盖 / 观察者模块 / 指标登记与事件一致性；
8. 存量违规落 `deploy/boundaries/query_governance_baseline.json`，新增违规失败、已修复未删条目失败、
   提供 `--baseline-ref` 时基线新增条目失败（只减不增）；基准引用不可解析 / git 不可用 / 基准基线非法
   报运行环境异常（退出码 2）；基准提交中无基线文件（首次发布前）跳过只减不增条目比对。

标准库实现 + 经 `sys.path` 引入无第三方依赖的 `bms_core.core.concurrent` 并发集合（不导入 SQLAlchemy /
pytest，不依赖后端 venv）；脚本只读，不写任何文件。

用法::

    python3 scripts/tools/base_check/check_query_governance.py [仓库根] \\
        [--self-test] [--files-from -] [--baseline-ref origin/main]

退出码：0 通过 / 1 存在违规 / 2 运行环境或基线格式异常。
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

_SRC_ROOT = Path(__file__).resolve().parents[3] / "backend" / "libs" / "bms_core" / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from bms_core.core.concurrent import (  # noqa: E402
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
    ConcurrentStableSet,
)

_TABLE_DIR = Path("bms文档/设计/数据库设计/数据表设计")
_MODELS_CORE_DIR = Path("backend/libs/bms_core/src/bms_core/models")
_SERVICES_DIR = Path("backend/services")
_CONFIG = Path("backend/config.toml")
_ENV_CONFIGS: ConcurrentStableFrozenDict[str, int] = ConcurrentStableFrozenDict(
    {
        "backend/config.dev.toml": 500,
        "backend/config.test.toml": 1000,
        "backend/config.prod.toml": 2000,
    }
)
_CORE_CONFIG_PY = Path("backend/libs/bms_core/src/bms_core/core/config.py")
_OBSERVABILITY_PY = Path("backend/libs/bms_core/src/bms_core/db/observability.py")
_METRICS_BASE_PY = Path("backend/libs/bms_core/src/bms_core/metrics/base.py")
_METRICS_PROM_PY = Path("backend/libs/bms_core/src/bms_core/metrics/prometheus.py")
_ENGINE_PY = Path("backend/libs/bms_core/src/bms_core/db/engine.py")
_APPLICATION_PY = Path("backend/libs/bms_core/src/bms_core/application.py")
_BASELINE_REL = "deploy/boundaries/query_governance_baseline.json"
_MAX_STATEMENT_CHARS = 200
_DOC_ONLY_TABLES: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    {"sys_data_audit_log", "sys_login_log", "sys_open_log", "sys_operation_log", "sys_product_contract"}
)
_MODEL_ONLY_TABLES: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet({"ai_chat_log"})
_BASE_MODEL_COLUMNS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    ("id", "created_at", "created_by", "updated_at", "updated_by", "deleted_at", "version")
)

_INDEX_ROW_RE = re.compile(r"^\|\s*`(?P<name>[^`]+)`\s*\|\s*(?P<kind>唯一|普通)\s*\|\s*`(?P<cols>[^`]+)`\s*\|", re.M)
_WORD_RE = re.compile(r"[a-z_][a-z0-9_]*")
_LOGGER_SLOW_SQL_ENABLED_RE = re.compile(r"slow_sql_enabled\s*:\s*bool\s*=\s*True")
_LOGGER_SLOW_SQL_MS_RE = re.compile(r"slow_sql_ms\s*:\s*int\s*=\s*Field\(\s*default=1000\s*,\s*ge=1\s*\)")
_FIELD_RE = re.compile(r"^\|\s*`(?P<name>[^`]+)`\s*\|", re.M)


class _EnvError(RuntimeError):
    """运行环境 / 基线格式异常（退出码 2）。"""


@dataclass(frozen=True)
class _IndexDecl:
    """模型索引 / 唯一约束声明。"""

    name: str
    columns: ConcurrentStableFrozenList[str]
    unique: bool


@dataclass(frozen=True)
class _ModelTable:
    """模型表索引解析结果。"""

    table: str
    class_name: str
    base_model: bool
    pk_columns: ConcurrentStableFrozenList[str]
    columns: ConcurrentStableFrozenList[str]
    attr_to_column: ConcurrentStableFrozenDict[str, str]
    indexes: ConcurrentStableFrozenList[_IndexDecl]
    uniques: ConcurrentStableFrozenList[_IndexDecl]


def _pop_args(
    argv: ConcurrentStableList[str],
) -> tuple[Path, bool, str]:
    """解析命令行参数（位置参数为仓库根；`--files-from` 忽略其值）。

    Args:
        argv: 命令行参数（不含脚本名）。

    Returns:
        tuple[Path, bool, str]: `(仓库根, 是否自测, 基线基准引用)`。
    """
    root: Path | None = None
    self_test = False
    baseline_ref = ""
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--self-test":
            self_test = True
            index += 1
            continue
        if arg == "--baseline-ref":
            if index + 1 < len(argv):
                baseline_ref = str(argv[index + 1])
            index += 2
            continue
        if arg == "--files-from":
            index += 2
            continue
        if arg.startswith("-"):
            index += 1
            continue
        root = Path(arg)
        index += 1
    return (root or Path.cwd()).resolve(), self_test, baseline_ref


def _read_text(path: Path) -> str:
    """读取 UTF-8 文本（缺失报运行环境异常）。"""
    if not path.is_file():
        raise _EnvError(f"文件不存在：{path}")
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise _EnvError(f"读取失败：{path}（{exc}）") from exc


def _model_files(root: Path) -> ConcurrentStableList[Path]:
    """列出参与扫描的模型文件（基座模型 + 服务模型）。"""
    files: ConcurrentStableList[Path] = ConcurrentStableList()
    core_dir = root / _MODELS_CORE_DIR
    if core_dir.is_dir():
        for path in sorted(core_dir.rglob("*.py")):
            if path.as_posix().endswith("/models/platform/demo.py"):
                continue
            files.add(path)
    services_dir = root / _SERVICES_DIR
    if services_dir.is_dir():
        for path in sorted(services_dir.rglob("*.py")):
            if "models" in path.parts and "src" in path.parts and "tests" not in path.parts:
                files.add(path)
    return files


def _repo_files(root: Path) -> ConcurrentStableList[Path]:
    """列出参与扫描的仓储文件（含 `sortable_fields` 声明的目录）。"""
    files: ConcurrentStableList[Path] = ConcurrentStableList()
    for base in (
        root / "backend/libs/bms_core/src",
        root / _SERVICES_DIR,
    ):
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            if "repositories" in path.parts and "tests" not in path.parts:
                files.add(path)
    return files


def _str_constant(node: ast.AST | None) -> str | None:
    """取字符串字面量值（非字符串返回 None）。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _table_name_of(node: ast.ClassDef) -> str | None:
    """取类声明上的 `__tablename__` 字符串。"""
    for item in node.body:
        if isinstance(item, (ast.Assign, ast.AnnAssign)):
            targets = item.targets if isinstance(item, ast.Assign) else [item.target]
            if any(isinstance(target, ast.Name) and target.id == "__tablename__" for target in targets):
                return _str_constant(item.value)
    return None


def _column_call_of(value: ast.AST | None) -> ast.Call | None:
    """识别 `mapped_column(...)` / `Column(...)` 调用。"""
    if not isinstance(value, ast.Call):
        return None
    func = value.func
    if isinstance(func, ast.Name) and func.id in ("mapped_column", "Column"):
        return value
    if isinstance(func, ast.Attribute) and func.attr in ("mapped_column", "Column"):
        return value
    return None


def _keyword_bool(call: ast.Call, name: str) -> bool:
    """取调用关键字布尔值（缺省 False）。"""
    for keyword in call.keywords:
        if keyword.arg == name and isinstance(keyword.value, ast.Constant) and keyword.value.value is True:
            return True
    return False


def _call_name(node: ast.AST) -> str:
    """取调用目标短名（Name / Attribute.attr）。"""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _parse_model_table(node: ast.ClassDef, table: str) -> _ModelTable | None:
    """解析单个模型类（无 `__tablename__` 由调用方过滤）。"""
    base_model = any("BaseModel" in ast.unparse(base) for base in node.bases)
    pk_columns: ConcurrentStableList[str] = ConcurrentStableList(["id"]) if base_model else ConcurrentStableList()
    columns: ConcurrentStableList[str] = ConcurrentStableList()
    attr_to_column: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    indexes: ConcurrentStableList[_IndexDecl] = ConcurrentStableList()
    uniques: ConcurrentStableList[_IndexDecl] = ConcurrentStableList()
    if base_model:
        for inherited in _BASE_MODEL_COLUMNS:
            attr_to_column.set(inherited, inherited)
        indexes.add(_IndexDecl(f"idx_{table}_deleted_at", ConcurrentStableFrozenList(("deleted_at",)), False))
    for item in node.body:
        target_name: str | None = None
        value: ast.AST | None = None
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            target_name = item.target.id
            value = item.value
        elif isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name):
            target_name = item.targets[0].id
            value = item.value
        call = _column_call_of(value) if target_name is not None else None
        if target_name is None or call is None:
            continue
        column_name = target_name
        if call.args:
            explicit = _str_constant(call.args[0])
            if explicit is not None:
                column_name = explicit
        attr_to_column.set(target_name, column_name)
        columns.add(column_name)
        if _keyword_bool(call, "primary_key"):
            pk_columns.add(column_name)
        if _keyword_bool(call, "index"):
            indexes.add(_IndexDecl(f"idx_{table}_{column_name}", ConcurrentStableFrozenList((column_name,)), False))
        if _keyword_bool(call, "unique"):
            uniques.add(_IndexDecl(f"uq_{table}_{column_name}", ConcurrentStableFrozenList((column_name,)), True))
    table_args: ast.AST | None = None
    for item in node.body:
        if isinstance(item, ast.Assign):
            if any(isinstance(target, ast.Name) and target.id == "__table_args__" for target in item.targets):
                table_args = item.value
        elif (
            isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name) and item.target.id == "__table_args__"
        ):
            table_args = item.value
    if table_args is not None:
        for sub in ast.walk(table_args):
            if not isinstance(sub, ast.Call):
                continue
            name = _call_name(sub.func)
            if name not in ("Index", "UniqueConstraint"):
                continue
            if name == "Index":
                index_name = _str_constant(sub.args[0]) if sub.args else None
                raw_columns = sub.args[1:]
                unique = _keyword_bool(sub, "unique")
            else:
                index_name = None
                raw_columns = tuple(sub.args)
                for keyword in sub.keywords:
                    if keyword.arg == "name":
                        index_name = _str_constant(keyword.value)
                unique = True
            if index_name is None:
                continue
            resolved: ConcurrentStableList[str] = ConcurrentStableList()
            for raw in raw_columns:
                col = _str_constant(raw)
                if col is None:
                    continue
                resolved.add(attr_to_column.get(col, col))
            decl = _IndexDecl(index_name, ConcurrentStableFrozenList(resolved), unique)
            if name == "Index":
                indexes.add(decl)
            else:
                uniques.add(decl)
    if not attr_to_column and not pk_columns and not indexes:
        return None
    return _ModelTable(
        table=table,
        class_name=node.name,
        base_model=base_model,
        pk_columns=ConcurrentStableFrozenList(pk_columns),
        columns=ConcurrentStableFrozenList(columns),
        attr_to_column=ConcurrentStableFrozenDict(attr_to_column),
        indexes=ConcurrentStableFrozenList(indexes),
        uniques=ConcurrentStableFrozenList(uniques),
    )


def _scan_models(root: Path) -> tuple[ConcurrentStableDict[str, _ModelTable], ConcurrentStableDict[str, _ModelTable]]:
    """扫描模型 AST，返回 `(表名 → 模型, 类名 → 模型)`。"""
    by_table: ConcurrentStableDict[str, _ModelTable] = ConcurrentStableDict()
    by_class: ConcurrentStableDict[str, _ModelTable] = ConcurrentStableDict()
    for path in _model_files(root):
        text = _read_text(path)
        try:
            tree = ast.parse(text, filename=str(path))
        except SyntaxError as exc:
            raise _EnvError(f"模型文件解析失败：{path}（{exc}）") from exc
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            table = _table_name_of(node)
            if table is None:
                continue
            parsed = _parse_model_table(node, table)
            if parsed is not None:
                by_table.set(table, parsed)
                by_class.set(node.name, parsed)
    return by_table, by_class


def _parse_doc_indexes(path: Path) -> ConcurrentStableDict[str, str]:
    """解析表文件 §3 索引表：名称 → `类型|列1,列2`。"""
    result: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    text = _read_text(path)
    for match in _INDEX_ROW_RE.finditer(text):
        cols = ",".join(_WORD_RE.findall(match.group("cols")))
        result.set(match.group("name"), f"{match.group('kind')}|{cols}")
    return result


def _model_doc_indexes(model: _ModelTable) -> ConcurrentStableDict[str, str]:
    """模型声明 → `名称 → 类型|列1,列2`（跳过公共软删除索引，对齐 03_01 口径）。"""
    result: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    deleted_index = f"idx_{model.table}_deleted_at"
    for index in model.indexes:
        if index.name == deleted_index:
            continue
        result.set(index.name, f"{'唯一' if index.unique else '普通'}|{','.join(index.columns)}")
    for unique in model.uniques:
        result.set(unique.name, f"唯一|{','.join(unique.columns)}")
    return result


def _leading_columns(model: _ModelTable) -> ConcurrentStableSet[str]:
    """可作为最左列覆盖的列集合（主键 + 索引首列 + 单列唯一约束）。"""
    leading: ConcurrentStableSet[str] = ConcurrentStableSet(model.pk_columns)
    for index in model.indexes:
        if index.columns:
            leading.add(index.columns[0])
    for unique in model.uniques:
        if len(unique.columns) == 1:
            leading.add(unique.columns[0])
    return leading


def _scan_index_rules(
    root: Path,
    models: ConcurrentStableDict[str, _ModelTable],
    violations: ConcurrentStableDict[tuple[str, str], str],
) -> None:
    """检查表文件↔模型索引、上限、命名与冗余前缀。"""
    table_dir = root / _TABLE_DIR
    if not table_dir.is_dir():
        raise _EnvError(f"表文件目录不存在：{table_dir}")
    seen_names: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for table in sorted(models):
        model = models[table]
        doc_path = table_dir / f"{table}.md"
        if doc_path.is_file():
            doc_map = _parse_doc_indexes(doc_path)
            model_map = _model_doc_indexes(model)
            if doc_map != model_map:
                doc_items = "; ".join(f"{name}={doc_map.get(name, '—')}" for name in sorted(doc_map))
                model_items = "; ".join(f"{name}={model_map.get(name, '—')}" for name in sorted(model_map))
                violations.set(
                    ("index_doc_mismatch", table),
                    f"模型索引（{model_items}）与表文件索引（{doc_items}）不一致",
                )
        elif table not in _MODEL_ONLY_TABLES:
            violations.set(("index_doc_mismatch", table), "模型表缺表文件")
        total = len(model.indexes) + len(model.uniques)
        if total > 5:
            violations.set(("index_budget_over", table), f"索引 / 唯一约束总数 {total} 超过上限 5")
        all_decls: ConcurrentStableList[_IndexDecl] = ConcurrentStableList()
        all_decls.extend(model.indexes)
        all_decls.extend(model.uniques)
        for decl in all_decls:
            prefix = "uq_" if decl.unique else "idx_"
            object_key = f"{table}.{decl.name}"
            owner = seen_names.get(decl.name)
            if owner is not None and owner != object_key:
                violations.set(("index_naming", object_key), f"索引名 {decl.name} 与 {owner} 重复")
            else:
                seen_names.set(decl.name, object_key)
            problems: ConcurrentStableList[str] = ConcurrentStableList()
            if not decl.name.startswith(prefix):
                problems.add(f"须以 {prefix} 开头")
            if table not in decl.name:
                problems.add("未包含表名")
            if len(decl.name) > 64:
                problems.add(f"长度 {len(decl.name)} 超过 64")
            if problems:
                violations.set(("index_naming", object_key), "；".join(problems))
        for index in model.indexes:
            if not index.columns:
                continue
            prefix_cols = tuple(index.columns)
            for other in all_decls:
                if other.name == index.name or len(prefix_cols) >= len(other.columns):
                    continue
                if tuple(other.columns[: len(prefix_cols)]) == prefix_cols:
                    violations.set(
                        ("index_redundant_prefix", f"{table}.{index.name}"),
                        f"索引列 {','.join(prefix_cols)} 是 {other.name} 的最左前缀",
                    )
                    break


def _scan_repositories(
    root: Path,
    by_class: ConcurrentStableDict[str, _ModelTable],
    violations: ConcurrentStableDict[tuple[str, str], str],
) -> None:
    """检查仓储可排序字段最左列索引覆盖。"""
    for path in _repo_files(root):
        text = _read_text(path)
        try:
            tree = ast.parse(text, filename=str(path))
        except SyntaxError as exc:
            raise _EnvError(f"仓储文件解析失败：{path}（{exc}）") from exc
        relative = path.relative_to(root).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            fields: ConcurrentStableList[str] = ConcurrentStableList()
            for item in node.body:
                if (
                    isinstance(item, ast.AnnAssign)
                    and isinstance(item.target, ast.Name)
                    and item.target.id == "sortable_fields"
                ) or (
                    isinstance(item, ast.Assign)
                    and len(item.targets) == 1
                    and isinstance(item.targets[0], ast.Name)
                    and item.targets[0].id == "sortable_fields"
                ):
                    value = item.value
                else:
                    continue
                if value is not None:
                    for sub in ast.walk(value):
                        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                            fields.add(sub.value)
            if not fields:
                continue
            model_name = ""
            for base in node.bases:
                candidates: ConcurrentStableList[ast.AST] = ConcurrentStableList()
                if isinstance(base, ast.Subscript):
                    if isinstance(base.slice, ast.Tuple) and base.slice.elts:
                        candidates.add(base.slice.elts[0])
                    else:
                        candidates.add(base.slice)
                for candidate in candidates:
                    if isinstance(candidate, ast.Name):
                        model_name = candidate.id
                    elif isinstance(candidate, ast.Attribute):
                        model_name = candidate.attr
            model = by_class.get(model_name) if model_name else None
            if model is None:
                continue
            leading = _leading_columns(model)
            for field_name in fields:
                column = model.attr_to_column.get(field_name, field_name)
                if column not in leading:
                    violations.set(
                        ("sortable_not_leftmost", f"{model.table}.{column}"),
                        f"{relative}:{node.name}.{field_name} 未由最左列索引 / 主键 / 单列唯一覆盖",
                    )


def _scan_logical_fks(
    models: ConcurrentStableDict[str, _ModelTable],
    violations: ConcurrentStableDict[tuple[str, str], str],
) -> None:
    """检查非主键 `*_id` 逻辑外键列最左列索引覆盖。"""
    for table in sorted(models):
        model = models[table]
        leading = _leading_columns(model)
        for column in model.columns:
            if column == "id" or not column.endswith("_id"):
                continue
            if column in leading or column in model.pk_columns:
                continue
            violations.set(
                ("logical_fk_unindexed", f"{table}.{column}"),
                "非主键 *_id 逻辑外键列未以最左列索引覆盖",
            )


def _log_value(config_path: Path) -> ConcurrentStableDict[str, Any]:
    """读取 TOML 的 `[log]` 表（缺失或格式非法报环境异常）。"""
    text = _read_text(config_path)
    try:
        data = cast("dict[str, Any]", tomllib.loads(text))
    except tomllib.TOMLDecodeError as exc:
        raise _EnvError(f"配置解析失败：{config_path}（{exc}）") from exc
    log_table = data.get("log")
    if not isinstance(log_table, dict):
        raise _EnvError(f"配置缺 [log] 段：{config_path}")
    result: ConcurrentStableDict[str, Any] = ConcurrentStableDict()
    for key, value in cast("dict[str, Any]", log_table).items():
        result.set(str(key), value)
    return result


def _scan_slow_sql_config(
    root: Path,
    violations: ConcurrentStableDict[tuple[str, str], str],
) -> None:
    """检查慢 SQL 配置键 / 三环境阈值 / 观察者埋点 / 指标登记一致性。"""
    base_log = _log_value(root / _CONFIG)
    if base_log.get("slow_sql_enabled") is not True:
        violations.set(
            ("slow_sql_config_drift", "config.toml:[log].slow_sql_enabled"),
            "基线须为 true",
        )
    if base_log.get("slow_sql_ms") != 1000:
        violations.set(
            ("slow_sql_config_drift", "config.toml:[log].slow_sql_ms"),
            f"基线阈值须为 1000，实际 {base_log.get('slow_sql_ms')!r}",
        )
    for relative, expected in _ENV_CONFIGS.items():
        env_log = _log_value(root / relative)
        if env_log.get("slow_sql_ms") != expected:
            violations.set(
                ("slow_sql_config_drift", f"{relative}:[log].slow_sql_ms"),
                f"环境阈值须为 {expected}，实际 {env_log.get('slow_sql_ms')!r}",
            )
    config_py = _read_text(root / _CORE_CONFIG_PY)
    if not _LOGGER_SLOW_SQL_ENABLED_RE.search(config_py):
        violations.set(
            ("slow_sql_config_drift", "core/config.py:slow_sql_enabled"),
            "LogSettings 缺 slow_sql_enabled: bool = True",
        )
    if not _LOGGER_SLOW_SQL_MS_RE.search(config_py):
        violations.set(
            ("slow_sql_config_drift", "core/config.py:slow_sql_ms"),
            "LogSettings 缺 slow_sql_ms: int = Field(default=1000, ge=1)",
        )
    observability = _read_text(root / _OBSERVABILITY_PY)
    for token in (
        'SLOW_SQL_EVENT = "slow_sql"',
        'SLOW_SQL_METRIC_TOTAL = "bms_slow_sql_total"',
        'SLOW_SQL_METRIC_DURATION = "bms_slow_sql_duration_seconds"',
    ):
        if token not in observability:
            violations.set(
                ("slow_sql_config_drift", f"db/observability.py:{token.split('=')[0].strip()}"),
                f"观察者模块缺常量：{token}",
            )
    metrics_base = _read_text(root / _METRICS_BASE_PY)
    for name in ("bms_slow_sql_total", "bms_slow_sql_duration_seconds"):
        if f'"{name}"' not in metrics_base:
            violations.set(("slow_sql_config_drift", f"metrics/base.py:{name}"), "METRIC_NAMES 未登记指标")
    prometheus = _read_text(root / _METRICS_PROM_PY)
    for name in ("bms_slow_sql_total", "bms_slow_sql_duration_seconds"):
        if not re.search(rf'"{name}"\s*:\s*"[^"]*。"', prometheus):
            violations.set(
                ("slow_sql_config_drift", f"metrics/prometheus.py:{name}"),
                "METRIC_DOCS 缺该指标或 HELP 未以中文句号结尾",
            )
    engine_py = _read_text(root / _ENGINE_PY)
    if "SlowSqlObserver" not in engine_py or "install(" not in engine_py:
        violations.set(("slow_sql_config_drift", "db/engine.py:SlowSqlObserver"), "引擎工厂未装配慢 SQL 观察者")
    application_py = _read_text(root / _APPLICATION_PY)
    if "set_slow_sql_metrics" not in application_py:
        violations.set(
            ("slow_sql_config_drift", "application.py:set_slow_sql_metrics"),
            "应用装配未注入慢 SQL 指标器",
        )


def _load_baseline_entries(raw: object) -> ConcurrentStableDict[tuple[str, str], str]:
    """校验并解析基线 JSON 条目为 `(rule, object) → reason`。"""
    if not isinstance(raw, dict):
        raise _EnvError("基线文件须为 JSON 对象")
    payload = cast("dict[str, Any]", raw)
    if payload.get("version") != 1:
        raise _EnvError("基线 version 须为 1")
    entries = payload.get("entries")
    if not isinstance(entries, list):
        raise _EnvError("基线 entries 须为数组")
    result: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
    for raw_entry in cast("list[Any]", entries):
        if not isinstance(raw_entry, dict):
            raise _EnvError("基线条目须为对象")
        entry = cast("dict[str, Any]", raw_entry)
        rule = entry.get("rule")
        object_key = entry.get("object")
        reason = entry.get("reason", "")
        if not isinstance(rule, str) or not rule or not isinstance(object_key, str) or not object_key:
            raise _EnvError("基线条目缺 rule / object")
        key = (rule, object_key)
        if key in result:
            raise _EnvError(f"基线条目重复：{rule}:{object_key}")
        result.set(key, str(reason))
    return result


def _load_baseline(root: Path) -> ConcurrentStableDict[tuple[str, str], str]:
    """读取仓库基线文件。"""
    text = _read_text(root / _BASELINE_REL)
    try:
        raw = cast("object", json.loads(text))
    except json.JSONDecodeError as exc:
        raise _EnvError(f"基线 JSON 非法：{exc}") from exc
    return _load_baseline_entries(raw)


def _run_git(root: Path, args: ConcurrentStableList[str]) -> subprocess.CompletedProcess[str]:
    """运行只读 git 命令（git 不可用时抛运行环境异常）。"""
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    except OSError as exc:
        raise _EnvError(f"无法执行 git：{exc}") from exc


def _load_ref_baseline(root: Path, ref: str) -> ConcurrentStableDict[tuple[str, str], str] | None:
    """从 git 基准引用读取基线。

    - 基准引用不可解析 / git 不可用 / 基准文件存在但 JSON 或结构非法 → 抛 `_EnvError`（退出码 2）；
    - 基准引用有效但基准提交中无基线文件（首次发布前）→ 返回 None 跳过只减不增条目比对；
    - 基准引用有效且基线文件合法 → 返回基准基线条目。
    """
    verify = _run_git(root, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    if verify.returncode != 0:
        raise _EnvError(f"基线基准引用不可解析：{ref}")
    listing = _run_git(root, ["ls-tree", "-r", "--name-only", ref, "--", _BASELINE_REL])
    if listing.returncode != 0:
        raise _EnvError(f"读取基准基线目录树失败：{ref}（{listing.stderr.strip()}）")
    if not listing.stdout.strip():
        return None
    completed = _run_git(root, ["show", f"{ref}:{_BASELINE_REL}"])
    if completed.returncode != 0:
        raise _EnvError(f"读取基准基线失败：{ref}:{_BASELINE_REL}（{completed.stderr.strip()}）")
    try:
        raw = cast("object", json.loads(completed.stdout))
    except json.JSONDecodeError as exc:
        raise _EnvError(f"基准基线 JSON 非法：{ref}:{_BASELINE_REL}（{exc}）") from exc
    return _load_baseline_entries(raw)


def _scan_all(root: Path) -> ConcurrentStableDict[tuple[str, str], str]:
    """执行全部静态规则，返回 `(规则码, 对象) → 说明`。"""
    models_dir = root / _MODELS_CORE_DIR
    if not models_dir.is_dir():
        raise _EnvError(f"模型目录不存在：{models_dir}")
    models, by_class = _scan_models(root)
    if not models:
        raise _EnvError("未扫描到任何模型表")
    violations: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
    _scan_index_rules(root, models, violations)
    _scan_repositories(root, by_class, violations)
    _scan_logical_fks(models, violations)
    _scan_slow_sql_config(root, violations)
    return violations


def _evaluate(root: Path, baseline_ref: str) -> tuple[int, ConcurrentStableList[str]]:
    """扫描仓库并按基线评估，返回 `(退出码, 输出行)`。"""
    violations = _scan_all(root)
    baseline = _load_baseline(root)
    lines: ConcurrentStableList[str] = ConcurrentStableList()
    current_keys = ConcurrentStableSet(violations)
    baseline_keys = ConcurrentStableSet(baseline)
    for rule, object_key in sorted(current_keys - baseline_keys):
        lines.add(f"新增违规 {rule}: {object_key} — {violations.get((rule, object_key), '')}")
    for rule, object_key in sorted(baseline_keys - current_keys):
        lines.add(f"基线陈旧（已修复未删） {rule}: {object_key} — 请从基线删除该条目")
    if baseline_ref:
        ref_baseline = _load_ref_baseline(root, baseline_ref)
        if ref_baseline is not None:
            for rule, object_key in sorted(baseline_keys - ConcurrentStableSet(ref_baseline)):
                lines.add(f"基线新增条目（只减不增） {rule}: {object_key} — 基准 {baseline_ref} 中无此条目")
    if lines:
        body: ConcurrentStableList[str] = ConcurrentStableList([f"[query-governance] 失败 {len(lines)} 项："])
        body.extend(f"  - {line}" for line in lines)
        return 1, body
    summary = f"[query-governance] 通过：无新增违规，基线条目 {len(baseline)} 条"
    return 0, ConcurrentStableList([summary])


def _write_fixture(root: Path, *, mutation: str = "") -> None:
    """写入自测夹具（合规仓库 + 可选违规变异）。"""
    table_dir = root / _TABLE_DIR
    table_dir.mkdir(parents=True, exist_ok=True)
    models_dir = root / _MODELS_CORE_DIR
    models_dir.mkdir(parents=True, exist_ok=True)
    (root / "backend/libs/bms_core/src/bms_core/repositories").mkdir(parents=True, exist_ok=True)
    (root / "backend/libs/bms_core/src/bms_core/core").mkdir(parents=True, exist_ok=True)
    (root / "backend/libs/bms_core/src/bms_core/db").mkdir(parents=True, exist_ok=True)
    (root / "backend/libs/bms_core/src/bms_core/metrics").mkdir(parents=True, exist_ok=True)
    (root / "backend/services/demo/src/bms_demo/domains/demo/repositories").mkdir(parents=True, exist_ok=True)
    (root / "deploy/boundaries").mkdir(parents=True, exist_ok=True)
    (root / "backend/config.toml").write_text("[log]\nslow_sql_enabled = true\nslow_sql_ms = 1000\n", encoding="utf-8")
    for relative, value in _ENV_CONFIGS.items():
        (root / relative).write_text(f"[log]\nslow_sql_ms = {value}\n", encoding="utf-8")
    (root / _CORE_CONFIG_PY).write_text(
        "class LogSettings:\n    slow_sql_enabled: bool = True\n    slow_sql_ms: int = Field(default=1000, ge=1)\n",
        encoding="utf-8",
    )
    (root / _OBSERVABILITY_PY).write_text(
        'SLOW_SQL_EVENT = "slow_sql"\n'
        'SLOW_SQL_METRIC_TOTAL = "bms_slow_sql_total"\n'
        'SLOW_SQL_METRIC_DURATION = "bms_slow_sql_duration_seconds"\n',
        encoding="utf-8",
    )
    (root / _METRICS_BASE_PY).write_text(
        'METRIC_NAMES = ("bms_slow_sql_total", "bms_slow_sql_duration_seconds")\n', encoding="utf-8"
    )
    (root / _METRICS_PROM_PY).write_text(
        "METRIC_DOCS = {\n"
        '    "bms_slow_sql_total": "慢 SQL 命中。",\n'
        '    "bms_slow_sql_duration_seconds": "慢 SQL 耗时。",\n'
        "}\n",
        encoding="utf-8",
    )
    (root / _ENGINE_PY).write_text(
        "class EngineFactory:\n    slow_sql = SlowSqlObserver()\n    install()\n", encoding="utf-8"
    )
    (root / _APPLICATION_PY).write_text("engine_factory.set_slow_sql_metrics(metrics)\n", encoding="utf-8")

    model_lines: ConcurrentStableList[str] = ConcurrentStableList(
        [
            "from sqlalchemy import Index",
            "class SysDemo(BaseModel):",
            '    __tablename__ = "sys_demo"',
            '    __table_args__ = (Index("idx_sys_demo_name", "name"),)',
            "    id: Mapped[int] = mapped_column(SnowflakeId, primary_key=True)",
            "    name: Mapped[str] = mapped_column(String(64))",
        ]
    )
    doc_rows: ConcurrentStableList[str] = ConcurrentStableList(["| `idx_sys_demo_name` | 普通 | `(name)` |"])
    if mutation == "doc_mismatch":
        doc_rows = ConcurrentStableList(["| `idx_sys_demo_name` | 普通 | `(name, id)` |"])
    if mutation == "sortable":
        model_lines.add("    updated_at: Mapped[int] = mapped_column(Integer)")
    if mutation == "fk":
        model_lines.add("    user_id: Mapped[int] = mapped_column(SnowflakeId)")
    if mutation == "naming":
        model_lines = ConcurrentStableList([line for line in model_lines if not line.startswith("    __table_args__")])
        model_lines.add('    __table_args__ = (Index("idx_sys_demo_name", "name"), Index("bad_name", "name"))')
        doc_rows.add("| `bad_name` | 普通 | `(name)` |")
    if mutation == "budget":
        extra_names = ("a", "b", "c", "d")
        decls = ConcurrentStableList(['Index("idx_sys_demo_name", "name")'])
        for suffix in extra_names:
            decls.add(f'Index("idx_sys_demo_{suffix}", "name")')
            doc_rows.add(f"| `idx_sys_demo_{suffix}` | 普通 | `(name)` |")
        model_lines = ConcurrentStableList([line for line in model_lines if not line.startswith("    __table_args__")])
        model_lines.add(f"    __table_args__ = ({', '.join(decls)},)")
    if mutation == "redundant":
        model_lines = ConcurrentStableList([line for line in model_lines if not line.startswith("    __table_args__")])
        model_lines.add(
            '    __table_args__ = (Index("idx_sys_demo_name", "name"), '
            'Index("idx_sys_demo_name_created", "name", "created_at"))'
        )
        doc_rows.add("| `idx_sys_demo_name_created` | 普通 | `(name, created_at)` |")
    (models_dir / "demo.py").write_text("\n".join(model_lines) + "\n", encoding="utf-8")
    (table_dir / "sys_demo.md").write_text(
        '# sys_demo\n\n## 3. 索引与约束 <a id="index"></a>\n\n'
        "| 名称 | 类型 | 列 | 说明 |\n| --- | --- | --- | --- |\n" + "\n".join(doc_rows) + "\n",
        encoding="utf-8",
    )
    repo_fields = (
        'ConcurrentStableSet({"id", "name", "created_at"})'
        if mutation == "sortable"
        else 'ConcurrentStableSet({"id", "name"})'
    )
    (root / "backend/services/demo/src/bms_demo/domains/demo/repositories/demo.py").write_text(
        f"class DemoRepository(BaseDbRepository[SysDemo]):\n    sortable_fields = {repo_fields}\n",
        encoding="utf-8",
    )
    (root / "deploy/boundaries/query_governance_baseline.json").write_text(
        '{"version": 1, "generated_at": "2026-12-26", "entries": []}\n', encoding="utf-8"
    )
    if mutation == "slow_sql_drift":
        (root / _CONFIG).write_text("[log]\nslow_sql_enabled = true\nslow_sql_ms = 1200\n", encoding="utf-8")


def _self_test() -> int:
    """夹具自测：合规通过、逐规则违规报错、基线新增 / 陈旧报错、环境异常退出码 2。"""
    scenarios: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList(
        [
            ("", ""),
            ("doc_mismatch", "index_doc_mismatch"),
            ("sortable", "sortable_not_leftmost"),
            ("fk", "logical_fk_unindexed"),
            ("naming", "index_naming"),
            ("budget", "index_budget_over"),
            ("redundant", "index_redundant_prefix"),
            ("slow_sql_drift", "slow_sql_config_drift"),
        ]
    )
    checks = 0
    with tempfile.TemporaryDirectory(prefix="query-governance-") as temp:
        base = Path(temp)
        for mutation, expected in scenarios:
            root = base / (mutation or "compliant")
            _write_fixture(root, mutation=mutation)
            code, lines = _evaluate(root, "")
            output = "\n".join(lines)
            if mutation == "":
                if code != 0:
                    print(f"[query-governance] 自测失败：合规夹具未通过：{output}")
                    return 1
            elif code != 1 or expected not in output:
                print(f"[query-governance] 自测失败：{mutation} 期望 {expected}，实际 code={code} {output}")
                return 1
            checks += 1
        baseline_root = base / "baseline"
        _write_fixture(baseline_root, mutation="sortable")
        (baseline_root / _BASELINE_REL).write_text(
            json.dumps(
                {
                    "version": 1,
                    "generated_at": "2026-12-26",
                    "entries": [
                        {
                            "rule": "sortable_not_leftmost",
                            "object": "sys_demo.created_at",
                            "reason": "夹具",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        code, lines = _evaluate(baseline_root, "")
        if code != 0:
            print(f"[query-governance] 自测失败：基线覆盖后应通过：{chr(10).join(lines)}")
            return 1
        checks += 1
        stale_root = base / "stale"
        _write_fixture(stale_root)
        (stale_root / _BASELINE_REL).write_text(
            json.dumps(
                {
                    "version": 1,
                    "generated_at": "2026-12-26",
                    "entries": [{"rule": "sortable_not_leftmost", "object": "sys_demo.created_at", "reason": "陈旧"}],
                }
            ),
            encoding="utf-8",
        )
        code, lines = _evaluate(stale_root, "")
        if code != 1 or "基线陈旧" not in "\n".join(lines):
            print("[query-governance] 自测失败：基线条目已修复未删应报错")
            return 1
        checks += 1
        try:
            _evaluate(base / "missing", "")
        except _EnvError:
            checks += 1
        else:
            print("[query-governance] 自测失败：缺失目录应报环境异常")
            return 1
        try:
            _evaluate(base / "compliant", "origin/main")
        except _EnvError:
            checks += 1
        else:
            print("[query-governance] 自测失败：基准引用不可解析应报环境异常")
            return 1
    print(
        f"[query-governance] 自测通过：合规 1 组 + 违规 {len(scenarios) - 1} 组 + "
        f"基线覆盖 / 陈旧 / 环境异常（含基准引用不可解析），共 {checks} 组"
    )
    return 0


def main(argv: Iterable[str] | None = None) -> int:
    """入口。

    Args:
        argv: 命令行参数（缺省取 `sys.argv[1:]`）。

    Returns:
        int: 退出码（0 通过 / 1 违规 / 2 环境或基线异常）。
    """
    arguments: ConcurrentStableList[str] = ConcurrentStableList(sys.argv[1:] if argv is None else argv)
    root, self_test, baseline_ref = _pop_args(arguments)
    if self_test:
        return _self_test()
    try:
        code, lines = _evaluate(root, baseline_ref)
    except _EnvError as exc:
        print(f"[query-governance] 运行环境异常：{exc}")
        return 2
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
