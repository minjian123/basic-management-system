#!/usr/bin/env python3
"""任务实施 / 测试记录采集（2026-12-13 拍板）。

开发时用它把**真实命令、退出码、结果、改动文件**直接追加到任务记录，而不是事后回忆：

```bash
python3 scripts/tools/devlog/record.py init --task "bms文档/项目/.../任务/16_.../16_..._02_..."
python3 scripts/tools/devlog/record.py run --task <任务目录> --batch 第二批 -- \
    backend/.venv/Scripts/python.exe -m pytest libs/bms_core/tests/seed/test_seed_stats.py -q
python3 scripts/tools/devlog/record.py kiwi --task <任务目录> --id 3534 --case "四类计数" \
    --file libs/bms_core/tests/seed/test_seed_stats.py --result "6 passed" --coverage "100%"
python3 scripts/tools/devlog/record.py note --task <任务目录> --problem "现象" --cause "原因" --fix "处置"
```

记录格式见《任务文档规范》§5 / §6：实施记录含「批次记录」表，测试记录含「批次记录」表
（日期 / 批次 / Kiwi / 用例 / 命令 / 结果 / 覆盖率 / 问题）。`check_task_records.py` 在提交与
完成时校验内容，只有标题或空表的记录会被拒绝。
"""

from __future__ import annotations

import argparse
import datetime as _dt
import re
import shlex
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(_ROOT / "backend"))

from bms_core.core.concurrent import ConcurrentStableList  # noqa: E402

_IMPL_HEADER = "| 日期 | 批次 | 改动文件 | 命令 | 结果 | 问题与处置 |"
_IMPL_SEP = "| --- | --- | --- | --- | --- | --- |"
_TEST_HEADER = "| 日期 | 批次 | Kiwi | 用例 / 文件 | 命令 | 结果 | 覆盖率 | 问题与处置 |"
_TEST_SEP = "| --- | --- | --- | --- | --- | --- | --- | --- |"


def _task_dir(raw: str) -> Path:
    """解析任务目录（可传任务文档或任务目录）。"""
    path = Path(raw)
    if path.is_file():
        return path.parent
    if not path.is_dir():
        raise SystemExit(f"任务目录不存在：{raw}")
    return path


def _task_name(task_dir: Path) -> tuple[str, str]:
    """取（任务序号, 任务名），如 `16_..._02_装载...` → (`02`, `装载...`）。"""
    match = re.search(r"_(\d{2})_", task_dir.name)
    if match is None:
        raise SystemExit(f"任务目录名不含两位子任务序号：{task_dir.name}")
    number = match.group(1)
    name = task_dir.name.split(f"_{number}_", 1)[1]
    return number, name


def _record_path(task_dir: Path, kind: str) -> Path:
    """取记录路径（已有取第一份；没有按命名规范生成）。"""
    folder = "实施" if kind == "impl" else "测试"
    number, name = _task_name(task_dir)
    label = "实施" if kind == "impl" else "测试"
    existing = sorted((task_dir / folder).glob("*.md")) if (task_dir / folder).is_dir() else []
    if existing:
        return existing[0]
    return task_dir / folder / f"01_{label}_{number}_{name}.md"


def _template(kind: str, task_dir: Path) -> str:
    """生成记录骨架（init 用；未填充前闸门会判骨架失败）。"""
    name = task_dir.name
    if kind == "impl":
        return (
            f"# {name} 实施记录\n\n"
            f"> 后端基座与服务化地基 · 16 初始化数据与装载 · 实施记录\n\n"
            "## 1. 实施信息\n\n| 项 | 值 |\n| --- | --- |\n| 任务 | 待填 |\n| 实施日期 | 待填 |\n"
            "| 实施人 | 待填 |\n| 提交 | 待填 |\n| 结论 | 待填 |\n\n"
            "## 2. 实施概览\n\n待填\n\n"
            "## 3. 实施过程\n\n### 3.1 批次记录\n\n"
            f"{_IMPL_HEADER}\n{_IMPL_SEP}\n\n"
            "## 4. 问题与处置\n\n| 问题 | 原因 | 处置 |\n| --- | --- | --- |\n\n"
            "## 5. 验证结果\n\n| 完成标准 | 验证方法 | 实测结果 |\n| --- | --- | --- |\n\n"
            "## 6. 偏差与遗留\n\n- 待填\n"
        )
    return (
        f"# {name} 测试记录\n\n"
        f"> 后端基座与服务化地基 · 16 初始化数据与装载 · 测试记录\n\n"
        "## 1. 测试信息\n\n| 项 | 值 |\n| --- | --- |\n| 任务 | 待填 |\n| 测试日期 | 待填 |\n"
        "| Kiwi 用例 | 待填 |\n| 结论 | 待填 |\n\n"
        "## 2. 测试范围与用例\n\n| Kiwi | 用例 | 文件 | 断言要点 |\n| --- | --- | --- | --- |\n\n"
        "## 3. 执行记录与结果\n\n### 3.1 批次记录\n\n"
        f"{_TEST_HEADER}\n{_TEST_SEP}\n\n"
        "## 4. 问题与处置\n\n| 问题 | 原因 | 处置 |\n| --- | --- | --- |\n\n"
        "## 5. 覆盖率\n\n待填\n\n## 6. 偏差与遗留\n\n- 待填\n"
    )


def _section(text: str, title: str) -> str:
    """取二级标题到下一个二级标题之间的内容。"""
    match = re.search(rf"^##\s+\d+\.\s*{re.escape(title)}(?:\s*<a\b.*)?\s*$", text, re.MULTILINE)
    if match is None:
        return ""
    rest = text[match.end() :]
    end = re.search(r"^##\s+\d+\.", rest, re.MULTILINE)
    return rest if end is None else rest[: end.start()]


def _append_row(text: str, title: str, header: str, separator: str, row: str) -> str:
    """把一行追加到指定章节的批次表；无表则在章节末尾新建。"""
    section = _section(text, title)
    if not section:
        raise SystemExit(f"记录缺章节：{title}（先跑 init 或手工补章节）")
    start = text.find(section)
    lines = section.splitlines()
    header_index = next((i for i, line in enumerate(lines) if line.strip().startswith("|") and "批次" in line), -1)
    if header_index < 0:
        insert = f"\n\n### 3.1 批次记录\n\n{header}\n{separator}\n{row}\n"
        end = start + len(section.rstrip())
        return text[:end] + insert + text[end:]
    end_index = header_index
    for i in range(header_index + 1, len(lines)):
        if lines[i].strip().startswith("|"):
            end_index = i
        else:
            break
    lines.insert(end_index + 1, row)
    if end_index + 2 >= len(lines) or lines[end_index + 2].strip():
        lines.insert(end_index + 2, "")
    new_section = "\n".join(lines).rstrip("\n") + "\n\n"
    return text[:start] + new_section + text[start + len(section) :]


def _changed_files(root: Path) -> str:
    """取当前工作树改动文件（含未跟踪）。"""
    result = subprocess.run(
        ["git", "-C", str(root), "-c", "core.quotepath=false", "status", "--porcelain=v1", "-uall"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    files: ConcurrentStableList[str] = ConcurrentStableList()
    for line in result.stdout.splitlines():
        if len(line) > 3:
            files.add(line[3:].strip().replace("\\", "/"))
    return "、".join(files) if files else "（无改动）"


def _summary(output: str, code: int) -> str:
    """从输出提取通过 / 失败摘要。"""
    passed = re.search(r"(\d+)\s+passed", output)
    failed = re.search(r"(\d+)\s+failed", output)
    skipped = re.search(r"(\d+)\s+skipped", output)
    parts: ConcurrentStableList[str] = ConcurrentStableList()
    if passed:
        parts.add(f"{passed.group(1)} passed")
    if failed:
        parts.add(f"{failed.group(1)} failed")
    if skipped:
        parts.add(f"{skipped.group(1)} skipped")
    prefix = "通过" if code == 0 else f"失败（退出码 {code}）"
    return f"{prefix}（{' / '.join(parts)}）" if parts else f"{prefix}（退出码 {code}）"


def _cell(value: str) -> str:
    """表格单元格转义（竖线与换行）。"""
    return value.replace("|", "\\|").replace("\n", " ").strip()


def _command_text(command: ConcurrentStableList[str]) -> str:
    """命令展示文本（Windows 用 list2cmdline，其余用 shlex.join）。"""
    return subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command)


def _run(args: argparse.Namespace) -> int:
    """执行命令并追加实施批次行。"""
    root = Path(args.root).resolve()
    task_dir = _task_dir(args.task)
    record = _record_path(task_dir, "impl")
    if not record.is_file():
        raise SystemExit(f"实施记录不存在：{record}（先跑 init）")
    if not args.command:
        raise SystemExit("run 需要 `-- <命令>`")
    started = _dt.datetime.now()
    result = subprocess.run(
        args.command,
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=args.shell,
    )
    output = (result.stdout or "") + (result.stderr or "")
    date = (args.date or started.strftime("%Y-%m-%d %H:%M")).strip()
    row = (
        f"| {_cell(date)} | {_cell(args.batch or '本批')} | {_cell(_changed_files(root))} | "
        f"`{_cell(_command_text(args.command))}` | {_cell(_summary(output, result.returncode))} | "
        f"{_cell(args.problem or '无异常')} |"
    )
    text = _append_row(record.read_text(encoding="utf-8"), "实施过程", _IMPL_HEADER, _IMPL_SEP, row)
    record.write_text(text, encoding="utf-8")
    print(f"[record] 已追加实施批次：{record}")
    print(f"[record] 结果：{_summary(output, result.returncode)}")
    return 0


def _kiwi(args: argparse.Namespace) -> int:
    """追加测试批次行。"""
    task_dir = _task_dir(args.task)
    record = _record_path(task_dir, "test")
    if not record.is_file():
        raise SystemExit(f"测试记录不存在：{record}（先跑 init）")
    date = (args.date or _dt.datetime.now().strftime("%Y-%m-%d %H:%M")).strip()
    row = (
        f"| {_cell(date)} | {_cell(args.batch or '本批')} | {_cell(str(args.id))} | "
        f"{_cell(args.case or '')} {_cell(args.file or '')} | `{_cell(args.command or 'pytest ...')}` | "
        f"{_cell(args.result or '通过')} | {_cell(args.coverage or '100%')} | {_cell(args.problem or '无异常')} |"
    )
    text = _append_row(record.read_text(encoding="utf-8"), "执行记录与结果", _TEST_HEADER, _TEST_SEP, row)
    record.write_text(text, encoding="utf-8")
    print(f"[record] 已追加测试批次：{record}")
    return 0


def _note(args: argparse.Namespace) -> int:
    """追加问题与处置行。"""
    task_dir = _task_dir(args.task)
    record = _record_path(task_dir, "impl")
    text = record.read_text(encoding="utf-8")
    header = "| 问题 | 原因 | 处置 |"
    row = f"| {_cell(args.problem)} | {_cell(args.cause)} | {_cell(args.fix)} |"
    section = _section(text, "问题与处置")
    start = text.find(section)
    lines = section.splitlines()
    header_index = next((i for i, line in enumerate(lines) if line.strip().startswith("|")), -1)
    if header_index < 0:
        insert = f"\n{header}\n| --- | --- | --- |\n{row}\n"
        end = start + len(section.rstrip())
        text = text[:end] + insert + text[end:]
    else:
        end_index = header_index
        for i in range(header_index + 1, len(lines)):
            if lines[i].strip().startswith("|"):
                end_index = i
            else:
                break
        lines.insert(end_index + 1, row)
        text = text[:start] + "\n".join(lines) + text[start + len(section) :]
    record.write_text(text, encoding="utf-8")
    print(f"[record] 已追加问题与处置：{record}")
    return 0


def _init(args: argparse.Namespace) -> int:
    """创建实施 / 测试记录骨架（已存在则跳过）。"""
    task_dir = _task_dir(args.task)
    for kind in ("impl", "test"):
        path = _record_path(task_dir, kind)
        if path.is_file():
            print(f"[record] 已存在，跳过：{path}")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_template(kind, task_dir), encoding="utf-8")
        print(f"[record] 已创建：{path}")
    return 0


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """入口。"""
    parser = argparse.ArgumentParser(description="任务实施 / 测试记录采集")
    parser.add_argument("--root", default=str(_ROOT), help="仓库根")
    sub = parser.add_subparsers(dest="command_name", required=True)
    init = sub.add_parser("init", help="创建记录骨架")
    init.add_argument("--task", required=True)
    run = sub.add_parser("run", help="执行命令并追加实施批次")
    run.add_argument("--task", required=True)
    run.add_argument("--batch", default="")
    run.add_argument("--date", default="")
    run.add_argument("--problem", default="")
    run.add_argument("--shell", action="store_true")
    run.add_argument("command", nargs=argparse.REMAINDER)
    kiwi = sub.add_parser("kiwi", help="追加测试批次")
    kiwi.add_argument("--task", required=True)
    kiwi.add_argument("--id", required=True, type=int)
    kiwi.add_argument("--case", default="")
    kiwi.add_argument("--file", default="")
    kiwi.add_argument("--command", default="")
    kiwi.add_argument("--result", default="")
    kiwi.add_argument("--coverage", default="")
    kiwi.add_argument("--batch", default="")
    kiwi.add_argument("--date", default="")
    kiwi.add_argument("--problem", default="")
    note = sub.add_parser("note", help="追加问题与处置")
    note.add_argument("--task", required=True)
    note.add_argument("--problem", required=True)
    note.add_argument("--cause", default="")
    note.add_argument("--fix", default="")
    args = parser.parse_args(argv)
    if args.command_name == "init":
        return _init(args)
    if args.command_name == "run":
        if args.command and args.command[0] == "--":
            args.command = args.command[1:]
        return _run(args)
    if args.command_name == "kiwi":
        return _kiwi(args)
    return _note(args)


if __name__ == "__main__":
    sys.exit(main())
