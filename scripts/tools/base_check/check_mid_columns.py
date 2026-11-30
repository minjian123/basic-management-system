#!/usr/bin/env python3
"""明细归属列护栏：明细表（含 `*_i18n` 附表）的归属列必须固定 `mid`。

口径见《数据库开发规范》「系统字段（基础 / 表单 / 字典统一口径）」节：
`mid` 只给明细表（从属单一主表、随主表整体保存 / 删除的子表）；多对多关联表、
日志 / 流水表、按业务码关联的子表不设 `mid`。三条断言：

1. 模型层声明了 `mid` 列的表，其表文件「字段」节必须有 `| `mid` |` 行；
2. 模型层每张 `*_i18n` 表都必须有 `mid` 列；
3. 关联表 / 日志表 / 按码关联表（白名单）**不得**出现 `mid` 列（防误改）。

用法::

    python3 scripts/tools/base_check/check_mid_columns.py [仓库根] [--files-from -]

退出码：0 通过 / 1 存在问题 / 2 运行环境异常。
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

_MODELS_RELATIVES = (
    Path("backend/libs/bms_core/src/bms_core/models"),
    Path("backend/services"),
)
_TABLE_DIR = Path("bms文档/设计/数据库设计/数据表设计")
_IGNORED_ARGS = ("--files-from",)
_MID_ROW = re.compile(r"^\|\s*`mid`\s*\|", re.MULTILINE)
_KEPT_NAMED_TABLES: frozenset[str] = frozenset(  # bare-collections:allow（独立护栏脚本，不依赖后端基类）
    {
        "sys_user_role",
        "sys_user_tenant",
        "sys_role_permission",
        "sys_role_field",
        "sys_menu_form",
        "sys_permission",
        "sys_help_article_target",
        "sys_task_log",
        "sys_job_error",
        "sys_job_monitor",
        "sys_notice_read",
        "sys_notification",
        "sys_help_feedback",
        "sys_mail_log",
        "sys_sms_log",
        "sys_archive_log",
        "sys_archive_record",
        "sys_archive_chain_tail",
        "txn_global_recovery",
        "sys_login_log",
        "sys_operation_log",
        "sys_data_audit_log",
        "sys_audit_shard",
        "sys_session",
        "sys_event_consumed",
        "sys_event_dead_letter",
        "sys_form",
        "sys_field_ext",
        "sys_form_layout",
        "sys_form_field_attr",
        "txn_global_branch",
        "sys_release_manifest",
    }
)


def _pop_args(argv: list[str]) -> Path:  # bare-collections:allow（argv 为 sys.argv 切片）
    """解析参数（位置参数为仓库根；`--files-from` 为增量传参，本脚本做全局一致性检查）。

    Args:
        argv: 命令行参数（不含脚本名）。

    Returns:
        Path: 仓库根。
    """
    root: Path | None = None
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in _IGNORED_ARGS:
            index += 2
            continue
        if arg.startswith("-"):
            index += 1
            continue
        root = Path(arg)
        index += 1
    return (root or Path.cwd()).resolve()


def _iter_model_files(root: Path) -> list[Path]:  # bare-collections:allow（脚本内文件清单）
    """列出参与扫描的模型文件。

    Args:
        root: 仓库根。

    Returns:
        list[Path]: 模型文件。
    """
    files: list[Path] = []  # bare-collections:allow（脚本内文件清单）
    for relative in _MODELS_RELATIVES:
        base = root / relative
        if not base.is_dir():
            continue
        if relative.name == "services":
            files.extend(path for path in base.glob("*/src/*/**/models/**/*.py"))
        else:
            files.extend(base.rglob("*.py"))
    return sorted(set(files))  # bare-collections:allow（脚本内文件清单）


def _scan_models(root: Path) -> dict[str, set[str]]:  # bare-collections:allow（脚本内表字段快照）
    """扫描模型层的「表名 → 声明字段名集合」。

    Args:
        root: 仓库根。

    Returns:
        dict[str, set[str]]: 表名 → 字段名集合。
    """
    tables: dict[str, set[str]] = {}  # bare-collections:allow（脚本内表字段快照）
    for path in _iter_model_files(root):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            table = _table_name(node)
            if table is None:
                continue
            tables[table] = _declared_fields(node)
    return tables


def _table_name(node: ast.ClassDef) -> str | None:
    """取类上的 `__tablename__` 字面量。

    Args:
        node: 类定义节点。

    Returns:
        str | None: 表名；无声明时 None。
    """
    for item in node.body:
        if not isinstance(item, ast.Assign) or len(item.targets) != 1:
            continue
        target = item.targets[0]
        if isinstance(target, ast.Name) and target.id == "__tablename__":
            value = item.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return value.value
    return None


def _declared_fields(node: ast.ClassDef) -> set[str]:  # bare-collections:allow（脚本内临时集合）
    """取类体里带注解声明的字段名。

    Args:
        node: 类定义节点。

    Returns:
        set[str]: 字段名集合。
    """
    names: set[str] = set()  # bare-collections:allow（脚本内临时集合）
    for item in node.body:
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            names.add(item.target.id)
    return names


def main(argv: list[str] | None = None) -> int:  # bare-collections:allow（argv 为 sys.argv 切片）
    """入口。

    Args:
        argv: 命令行参数（缺省取 `sys.argv[1:]`）。

    Returns:
        int: 退出码。
    """
    root = _pop_args(list(sys.argv[1:] if argv is None else argv))
    table_dir = root / _TABLE_DIR
    if not table_dir.is_dir():
        print(f"[mid-columns] 表文件目录不存在：{table_dir}")
        return 2
    tables = _scan_models(root)
    if not tables:
        print("[mid-columns] 未扫描到任何模型表（路径或解析失败）")
        return 2

    problems: list[str] = []  # bare-collections:allow（脚本内问题收集）
    for table, fields in sorted(tables.items()):
        has_mid = "mid" in fields
        if table.endswith("_i18n") and not has_mid:
            problems.append(f"i18n 附表缺 mid 列（归属列须固定 mid）：{table}")
        if table in _KEPT_NAMED_TABLES and has_mid:
            problems.append(f"关联 / 日志 / 按码关联表不得有 mid 列：{table}")
        if not has_mid:
            continue
        path = table_dir / f"{table}.md"
        if not path.is_file():
            problems.append(f"有 mid 列但缺表文件：{table}.md")
            continue
        if not _MID_ROW.search(path.read_text(encoding="utf-8")):
            problems.append(f"表文件缺 mid 行：{table}.md")

    if problems:
        print(f"[mid-columns] 失败 {len(problems)} 项：")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    mid_tables = sum(1 for fields in tables.values() if "mid" in fields)
    print(f"[mid-columns] 通过：扫描 {len(tables)} 张表，其中 {mid_tables} 张明细表归属列为 mid")
    return 0


if __name__ == "__main__":
    sys.exit(main())
