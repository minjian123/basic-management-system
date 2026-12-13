#!/usr/bin/env python3
"""任务实施 / 测试记录随批与完成闸门（2026-12-13 拍板）。

为什么需要：规范原先把实施 / 测试记录写成「任务完成后生成」，开发时的命令、失败与处置容易丢失，
事后补写只剩结论。本闸门强制两件事：

1. **同提交**：推送环按 `origin/main..HEAD` **逐个提交**校验——某提交 scope 是任务编号（如
   `feat(16)`）且改了后端 / 前端 / 脚本 / 运行期部署配置，却没在同一提交里更新该任务树的
   `实施/` 或 `测试/` 记录，即失败；后补记录另起提交不能补救。提交环先跑完成闸门与内容下限。
2. **内容下限**：计划表标「已完成」的任务必须有实施 + 测试记录，且含批次 / 命令 / 结果 /
   改动文件 / 问题等实质内容；只有标题、空表或占位词（待填 / TODO / 略 / 同上 / 见提交）判失败。

窄豁免：提交信息含 `task-record:allow <至少 8 字理由>` 时跳过同提交判定（只允许工具链 / 跨仓
改动，业务改动不得使用）；完成闸门与内容下限不受豁免。

用法::

    python3 scripts/tools/base_check/check_task_records.py [仓库根] [--files-from -]
    python3 scripts/tools/base_check/check_task_records.py --self-test

`--files-from -` 从标准输入读改动清单（每行一个仓根相对路径）；提交环由预检自动喂入。

退出码：0 通过 / 1 违规 / 2 参数或规则错误。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import cast

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(_ROOT / "backend"))

from bms_core.core.concurrent import (  # noqa: E402
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)

_REQUIRED_IMPL = ConcurrentStableFrozenList(
    ("实施信息", "实施概览", "实施过程", "问题与处置", "验证结果", "偏差与遗留")
)
_REQUIRED_TEST = ConcurrentStableFrozenList(
    ("测试信息", "测试范围与用例", "执行记录与结果", "问题与处置", "覆盖率", "偏差与遗留")
)
_PLACEHOLDER = re.compile(r"^(?:待填|TODO|待补|略|同上|见提交|待定)(?:[（(].*[）)])?$", re.IGNORECASE)
_RESULT = re.compile(r"通过|失败|passed|failed|退出码|\d+(?:\.\d+)?%", re.IGNORECASE)
_COMMAND = re.compile(r"pytest|ruff|pyright|python|uv |node |npm |pnpm |git |ops\.", re.IGNORECASE)
_CODE_PREFIXES = (
    "backend/",
    "frontend/",
    "scripts/",
    "deploy/compose/",
    "deploy/registry/",
    "deploy/ci/",
    "deploy/gateway/",
    "deploy/keycloak/",
    "deploy/observability/",
    "deploy/postgres/",
    "deploy/setup/",
    "deploy/initdata/",
)
_CODE_SUFFIXES = (".py", ".toml", ".yml", ".yaml", ".ts", ".tsx", ".vue", ".mjs", ".js", ".json", ".sql")
_TASK_ID = re.compile(r"^\d{2}_\d{2}$")
_SCOPE = re.compile(r"^[a-z]+\(([^)]+)\)", re.IGNORECASE)


def _read_files(root: Path, files_from: str) -> ConcurrentStableList[str]:
    """读取改动清单（`-` 为标准输入；空表示全仓扫描）。"""
    if not files_from:
        return ConcurrentStableList()
    raw = sys.stdin.read() if files_from == "-" else Path(files_from).read_text(encoding="utf-8")
    return ConcurrentStableList(line.strip().replace("\\", "/") for line in raw.splitlines() if line.strip())


def _section(text: str, title: str) -> str:
    """取某个二级标题（按标题名，不锁章节号）到下一个二级标题之间的内容。"""
    pattern = re.compile(rf"^##\s+\d+\.\s*{re.escape(title)}(?:\s*<a\b.*)?\s*$", re.MULTILINE)
    match = pattern.search(text)
    if match is None:
        return ""
    rest = text[match.end() :]
    end = re.search(r"^##\s+\d+\.", rest, re.MULTILINE)
    return rest if end is None else rest[: end.start()]


def _has_heading(text: str, title: str) -> bool:
    """判断是否存在指定二级标题（不锁章节号）。"""
    return re.search(rf"^##\s+\d+\.\s*{re.escape(title)}(?:\s*<a\b.*)?\s*$", text, re.MULTILINE) is not None


def _tables(section: str) -> ConcurrentStableList[ConcurrentStableList[ConcurrentStableList[str]]]:
    """解析 markdown 表格（每张表为行列表，每行为单元格列表）。"""
    tables: ConcurrentStableList[ConcurrentStableList[ConcurrentStableList[str]]] = ConcurrentStableList()
    rows: ConcurrentStableList[ConcurrentStableList[str]] = ConcurrentStableList()
    for line in section.splitlines():
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = ConcurrentStableList(cell.strip() for cell in stripped.strip("|").split("|"))
            rows.add(cells)
            continue
        if rows:
            tables.add(rows)
            rows = ConcurrentStableList()
    if rows:
        tables.add(rows)
    return tables


def _data_rows(
    table: ConcurrentStableList[ConcurrentStableList[str]],
) -> ConcurrentStableList[ConcurrentStableList[str]]:
    """去掉表头与分隔行后的数据行。"""
    data: ConcurrentStableList[ConcurrentStableList[str]] = ConcurrentStableList()
    for index, row in enumerate(table):
        if index == 0 or all(set(cell) <= {"-", ":", " "} for cell in row):
            continue
        data.add(row)
    return data


def _has_placeholder(values: ConcurrentStableList[str]) -> bool:
    """判断单元格是否只有占位词（`策略` 等正常词不误伤）。"""
    return any(_PLACEHOLDER.match(value.strip()) for value in values)


def _impl_problems(text: str) -> ConcurrentStableList[str]:
    """实施记录内容下限。"""
    problems: ConcurrentStableList[str] = ConcurrentStableList()
    for heading in _REQUIRED_IMPL:
        if not _has_heading(text, heading):
            problems.add(f"缺章节：{heading}")
    process = _section(text, "实施过程")
    problems_section = _section(text, "问题与处置")
    verify = _section(text, "验证结果")
    if len((process + problems_section + verify).strip()) < 300:
        problems.add("实施过程 / 问题 / 验证三节合计不足 300 字（疑似空模板）")
    batch_ok = False
    for table in _tables(process):
        if not table:
            continue
        header = "|".join(cell.lower() for cell in table[0])
        if "批次" not in header or "命令" not in header or "结果" not in header:
            continue
        rows = _data_rows(table)
        if not rows:
            problems.add("批次记录表为空")
            continue
        for row in rows:
            if len(row) < 6:
                problems.add(f"批次记录列不足 6 列：{row}")
                continue
            if _has_placeholder(row):
                problems.add(f"批次记录含占位词：{row[1]}")
            if not _COMMAND.search(row[3]):
                problems.add(f"批次记录缺实际命令：{row[1]}")
            if not _RESULT.search(row[4]):
                problems.add(f"批次记录结果不具体：{row[1]}")
            if not row[2].strip():
                problems.add(f"批次记录缺改动文件：{row[1]}")
        batch_ok = True
    if not batch_ok:
        # 兼容既有记录：无批次表时，必须有命令 + 问题表 + 实质内容
        problem_tables = _tables(problems_section)
        has_problem_rows = any(_data_rows(table) for table in problem_tables)
        if not _COMMAND.search(process) or not has_problem_rows:
            problems.add("无批次记录表，且实施过程缺命令或问题与处置表")
    return problems


def _test_problems(text: str) -> ConcurrentStableList[str]:
    """测试记录内容下限。"""
    problems: ConcurrentStableList[str] = ConcurrentStableList()
    for heading in _REQUIRED_TEST:
        if not _has_heading(text, heading):
            problems.add(f"缺章节：{heading}")
    scope = _section(text, "测试范围与用例")
    run = _section(text, "执行记录与结果")
    coverage = _section(text, "覆盖率")
    if not re.search(r"\b\d{3,}\b", scope):
        problems.add("测试范围缺 Kiwi 编号")
    if "tests/" not in scope or ".py" not in scope:
        problems.add("测试范围缺自动化文件路径")
    if not _COMMAND.search(run):
        problems.add("执行记录缺实际命令")
    if not _RESULT.search(run):
        problems.add("执行记录缺具体结果")
    if "%" not in coverage and "100" not in coverage:
        problems.add("覆盖率缺具体百分比")
    for table in _tables(scope):
        for row in _data_rows(table):
            if _has_placeholder(row):
                problems.add(f"用例表含占位词：{row[0]}")
    return problems


def _validate_record(path: Path, *, kind: str) -> ConcurrentStableList[str]:
    """校验单份记录（kind = impl / test）。"""
    text = path.read_text(encoding="utf-8", errors="replace")
    return _impl_problems(text) if kind == "impl" else _test_problems(text)


def _find_task_dirs(root: Path, task_id: str) -> ConcurrentStableList[Path]:
    """按计划表任务编号找任务目录（`16_02` → `16_.../16_..._02_...`）。"""
    top, sub = task_id.split("_")
    found: ConcurrentStableList[Path] = ConcurrentStableList()
    for task_root in (root / "bms文档" / "项目").glob("*/任务"):
        for candidate in task_root.rglob(f"{top}_*"):
            if candidate.is_dir() and f"_{sub}_" in candidate.name:
                found.add(candidate)
    return found


def _baseline(root: Path) -> ConcurrentStableSet[str]:
    """读取旧格式记录基线（2026-12-13 前完成的记录；只减不增）。"""
    path = root / "deploy" / "boundaries" / "task_record_baseline.json"
    if not path.is_file():
        return ConcurrentStableSet()
    raw = json.loads(path.read_text(encoding="utf-8"))
    mapping = cast("dict[str, object]", raw) if isinstance(raw, dict) else cast("dict[str, object]", {})
    entries = mapping.get("entries", [])
    items = cast("list[object]", entries) if isinstance(entries, list) else []
    found: ConcurrentStableSet[str] = ConcurrentStableSet()
    for item in items:
        entry = cast("dict[str, object]", item) if isinstance(item, dict) else cast("dict[str, object]", {})
        task_id = entry.get("task_id")
        if task_id:
            found.add(str(task_id))
    return found


def _completion_problems(root: Path) -> ConcurrentStableList[str]:
    """计划表已完成任务的记录存在性与内容下限。"""
    problems: ConcurrentStableList[str] = ConcurrentStableList()
    baseline = _baseline(root)
    for plan in (root / "bms文档" / "项目").glob("*/计划/01_计划_*.md"):
        text = plan.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            if not line.startswith("|"):
                continue
            cells = ConcurrentStableList(cell.strip() for cell in line.strip().strip("|").split("|"))
            if len(cells) < 3 or not _TASK_ID.fullmatch(cells[0]) or cells[2] != "已完成":
                continue
            task_id = cells[0]
            if task_id in baseline:
                continue
            dirs = _find_task_dirs(root, task_id)
            if not dirs:
                problems.add(f"{plan.name}：已完成任务 {task_id} 找不到任务目录")
                continue
            impl = ConcurrentStableList(next(iter(d.glob("实施/*.md")), None) for d in dirs)
            test = ConcurrentStableList(next(iter(d.glob("测试/*.md")), None) for d in dirs)
            impl_paths = ConcurrentStableList(path for path in impl if path is not None)
            test_paths = ConcurrentStableList(path for path in test if path is not None)
            if not impl_paths or not test_paths:
                problems.add(f"{task_id}：已完成但缺实施或测试记录（{dirs[0]}）")
                continue
            for path in impl_paths:
                for detail in _validate_record(path, kind="impl"):
                    problems.add(f"{task_id} 实施记录 {path.name}：{detail}")
            for path in test_paths:
                for detail in _validate_record(path, kind="test"):
                    problems.add(f"{task_id} 测试记录 {path.name}：{detail}")
    return problems


def _same_commit_problems(files: ConcurrentStableList[str], message: str) -> ConcurrentStableList[str]:
    """代码 / 配置提交必须同时更新任务记录。"""
    problems: ConcurrentStableList[str] = ConcurrentStableList()
    allow = re.search(r"task-record:allow\s+(\S.{7,})", message)
    if allow:
        return problems
    match = _SCOPE.search(message.strip())
    if not match:
        return problems
    scope = match.group(1).strip()
    if not re.fullmatch(r"\d{2}", scope):
        return problems
    code = ConcurrentStableList(rel for rel in files if rel.startswith(_CODE_PREFIXES) and rel.endswith(_CODE_SUFFIXES))
    if not code:
        return problems
    records = ConcurrentStableList(
        rel
        for rel in files
        if rel.startswith("bms文档/项目/") and f"/任务/{scope}_" in rel and ("/实施/" in rel or "/测试/" in rel)
    )
    if not records:
        problems.add(
            f"提交 scope={scope} 改了 {len(code)} 个代码 / 配置文件，但暂存区没有同时更新"
            f"该任务树的 实施/ 或 测试/ 记录；请补记录后再提交（工具链改动可用 task-record:allow <理由>）"
        )
    return problems


def _commit_range_problems(root: Path) -> ConcurrentStableList[str]:
    """按待推提交逐个校验「代码 / 配置提交同提交更新记录」。

    提交钩子拿不到当前提交信息（`.git/COMMIT_EDITMSG` 在钩子后才写入），故同提交判定放在
    推送环按 `origin/main..HEAD` 逐提交做：某提交改了任务 scope 的代码 / 配置，却没在该提交里
    改对应任务树的记录，即失败；后补记录另起提交不能补救。
    """
    problems: ConcurrentStableList[str] = ConcurrentStableList()
    log = subprocess.run(
        ["git", "-C", str(root), "log", "--format=%H%x1f%s", "origin/main..HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if log.returncode != 0:
        return problems
    for line in log.stdout.splitlines():
        if "\x1f" not in line:
            continue
        commit, subject = line.split("\x1f", 1)
        if re.search(r"task-record:allow\s+\S.{7,}", subject):
            continue
        match = _SCOPE.search(subject.strip())
        if not match or not re.fullmatch(r"\d{2}", match.group(1).strip()):
            continue
        scope = match.group(1).strip()
        changed = subprocess.run(
            ["git", "-C", str(root), "-c", "core.quotepath=false", "show", "--name-only", "--format=", commit],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        ).stdout
        files = ConcurrentStableList(item.strip().replace("\\", "/") for item in changed.splitlines() if item.strip())
        code = ConcurrentStableList(
            rel for rel in files if rel.startswith(_CODE_PREFIXES) and rel.endswith(_CODE_SUFFIXES)
        )
        if not code:
            continue
        records = ConcurrentStableList(
            rel
            for rel in files
            if rel.startswith("bms文档/项目/") and f"/任务/{scope}_" in rel and ("/实施/" in rel or "/测试/" in rel)
        )
        if not records:
            problems.add(
                f"提交 {commit[:8]}「{subject}」改了 {len(code)} 个代码 / 配置文件，"
                f"但同一提交没有更新任务 {scope} 的 实施/ 或 测试/ 记录；"
                "请把记录与代码放在同一提交（工具链改动可用 task-record:allow <理由>）"
            )
    return problems


def _self_test() -> int:
    """自测：有效 / 骨架记录与同提交判定。"""
    valid_impl = (
        "## 1. 实施信息\n\n| 任务 | x |\n| --- | --- |\n| 实施日期 | 2026-12-13 |\n\n"
        "## 2. 实施概览\n\n本批实现数据种子预检、执行器计数与 CLI 收口。\n\n"
        "## 3. 实施过程\n\n本批实现数据种子预检、执行器计数与 CLI 收口，"
        "命令与结果见批次表；预检覆盖漂移 / 引用缺失 / 表列未登记；执行器覆盖值变才计 updated、"
        "`preserve` 与 `update_when`；真库全链覆盖提交与回滚。问题与处置表登记 1 条，验证表逐项映射。\n\n"
        "### 3.1 批次记录\n\n| 日期 | 批次 | 改动文件 | 命令 | 结果 | 问题与处置 |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| 2026-12-13 | 第 1 批 | backend/a.py | `pytest a.py -q` | 通过（5 passed） | 无异常 |\n\n"
        "## 4. 问题与处置\n\n| 问题 | 原因 | 处置 |\n| --- | --- | --- |\n| 无 | 无 | 无 |\n\n"
        "## 5. 验证结果\n\n| 完成标准 | 结果 |\n| --- | --- |\n| 用例 | 通过（5 passed） |\n\n"
        "## 6. 偏差与遗留\n\n- 无\n"
    )
    skeleton = "## 1. 实施信息\n\n## 3. 实施过程\n\n## 4. 问题与处置\n\n## 5. 验证结果\n\n## 6. 偏差与遗留\n"
    valid_test = (
        "## 1. 测试信息\n\n| Kiwi | 3534 |\n\n## 2. 测试范围与用例\n\n| Kiwi | 用例 | 文件 |\n"
        "| --- | --- | --- |\n| 3534 | 预检 | `libs/tests/seed/test_seed_precheck.py` |\n\n"
        "## 3. 执行记录与结果\n\n```bash\npytest libs/tests/seed -q\n```\n\n5 passed\n\n"
        "## 4. 问题与处置\n\n| 问题 | 原因 | 处置 |\n| --- | --- | --- |\n| 无 | 无 | 无 |\n\n"
        "## 5. 覆盖率\n\n100%\n\n## 6. 偏差与遗留\n\n- 无\n"
    )
    problems: ConcurrentStableList[str] = ConcurrentStableList()
    problems.extend(_impl_problems(valid_impl))
    problems.extend(_test_problems(valid_test))
    if _impl_problems(skeleton):
        pass
    else:
        problems.add("自测失败：骨架实施记录未被拒绝")
    if _test_problems(skeleton):
        pass
    else:
        problems.add("自测失败：骨架测试记录未被拒绝")
    if _same_commit_problems(ConcurrentStableList(("backend/a.py",)), "feat(16): 改动") == []:
        problems.add("自测失败：同提交缺记录未被拒绝")
    if _same_commit_problems(
        ConcurrentStableList(("backend/a.py", "bms文档/项目/02/任务/16_x/16_x_02_y/实施/a.md")), "feat(16): 改动"
    ):
        problems.add("自测失败：同提交有记录仍被拒绝")
    if problems:
        for item in problems:
            print(f"[自测失败] {item}")
        return 1
    print("[check_task_records self-test] 通过")
    return 0


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """入口。"""
    parser = argparse.ArgumentParser(description="任务实施 / 测试记录随批与完成闸门")
    parser.add_argument("root", nargs="?", default=".", help="仓库根")
    parser.add_argument("--files-from", default="", help="改动清单（`-` 为标准输入；手工核对用）")
    parser.add_argument("--commit-msg", default="", help="提交信息文件（手工核对用）")
    parser.add_argument("--self-test", action="store_true", help="只跑自测")
    args = parser.parse_args(argv)
    if args.self_test:
        return _self_test()
    root = Path(args.root).resolve()
    problems: ConcurrentStableList[str] = ConcurrentStableList()
    if args.commit_msg:
        files = _read_files(root, args.files_from)
        message = Path(args.commit_msg).read_text(encoding="utf-8", errors="replace")
        problems.extend(_same_commit_problems(files, message))
    else:
        problems.extend(_commit_range_problems(root))
    problems.extend(_completion_problems(root))
    if problems:
        print(f"[check_task_records] 不通过：{len(problems)} 项")
        for item in problems:
            print(f"  - {item}")
        return 1
    print("[check_task_records] 通过：同提交记录与已完成任务记录内容下限均满足")
    return 0


if __name__ == "__main__":
    sys.exit(main())
