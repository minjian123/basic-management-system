"""阶段九（工作流引擎）收口断言（07_01，Kiwi 3611）：门禁 / 需求逐条结论 / 报告与台账 / 口径对齐。

文档断言（不接库、不起服务）：盯住「计划 §5 门禁 12 行与报告 §5 同构、20 条需求逐条三态、
遗留台账无无归口、报告八节 + 三附录齐备、口径已回写、证据路径可解析、界面原型对照结论」。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3611)

_PROJECT = Path(__file__).resolve().parents[5] / "bms文档" / "项目" / "09_工作流引擎"
_REPORT = _PROJECT / "01_测试报告_工作流引擎.md"
_PLAN = _PROJECT / "计划" / "01_计划_工作流引擎.md"
_TASK = (
    _PROJECT
    / "任务"
    / "07_阶段验收与测试报告"
    / "07_阶段验收与测试报告_01_阶段九验收与测试报告"
    / "07_阶段验收与测试报告_01_阶段九验收与测试报告.md"
)
_TEST_RECORD = (
    _PROJECT
    / "任务"
    / "07_阶段验收与测试报告"
    / "07_阶段验收与测试报告_01_阶段九验收与测试报告"
    / "测试"
    / "01_测试_01_阶段九验收与测试报告.md"
)
_REQ7 = _PROJECT / "需求" / "07_需求_阶段验收与测试报告.md"
_README = _PROJECT / "README.md"

_EXPECTED_REQ_IDS = (
    "01-1",
    "01-2",
    "02-1",
    "02-2",
    "02-3",
    "02-4",
    "03-1",
    "03-2",
    "03-3",
    "03-4",
    "03-5",
    "03-6",
    "04-1",
    "04-2",
    "05-1",
    "05-2",
    "05-3",
    "06-1",
    "06-2",
    "07-1",
)
_HEADER_CELLS = ("编号", "#", "验收点", "项")


def _section(text: str, heading_prefix: str) -> str:
    """取以指定标题前缀开头的二级节全文（到下一个二级标题为止）。

    Args:
        text: 文档全文。
        heading_prefix: 二级标题前缀（如 `## 5.`）。

    Returns:
        str: 节文本；未找到时返回空串。
    """
    index = text.find(heading_prefix)
    if index < 0:
        return ""
    rest = text[index:]
    end = rest.find("\n## ", 4)
    return rest if end < 0 else rest[:end]


def _cells(row: str) -> ConcurrentStableList[str]:
    """拆分 Markdown 表格行单元格。

    Args:
        row: 表格行文本。

    Returns:
        ConcurrentStableList[str]: 单元格列表。
    """
    return ConcurrentStableList(cell.strip() for cell in row.strip().strip("|").split("|"))


def _table_rows(section: str) -> ConcurrentStableList[ConcurrentStableList[str]]:
    """解析节内全部 Markdown 表格数据行（跳过表头与分隔行）。

    Args:
        section: 节文本。

    Returns:
        ConcurrentStableList[ConcurrentStableList[str]]: 数据行列表。
    """
    rows: ConcurrentStableList[ConcurrentStableList[str]] = ConcurrentStableList()
    for raw in section.splitlines():
        line = raw.strip()
        if not (line.startswith("|") and line.endswith("|")):
            continue
        cells = _cells(line)
        if not cells or all(set(cell) <= {"-", ":", " "} for cell in cells):
            continue
        if cells[0] in _HEADER_CELLS:
            continue
        rows.add(cells)
    return rows


def _gate_status(cell: str) -> str:
    """提取门禁结论三态（达标 / 限定达标 / 未达标）。

    Args:
        cell: 结论单元格文本。

    Returns:
        str: 结论状态；无法识别返回空串。
    """
    text = cell.lstrip("*")
    for status in ("限定达标", "未达标", "达标"):
        if text.startswith(status):
            return status
    return ""


class TestM9Closure(UnitCase):
    """阶段九收口断言。"""

    def test_plan_gate_table_has_twelve_rows_and_conclusions(self) -> None:
        """计划 §5 门禁表恰 12 行；每行有结论；限定 / 未达标行写明归口；含达成日期。"""
        text = _PLAN.read_text(encoding="utf-8")
        gate = _section(text, "## 5.")
        assert gate, "计划缺 §5 验收门禁"
        main = gate.split("**门禁对照**", 1)[0]
        rows = _table_rows(main)
        assert len(rows) == 12, f"计划 §5 门禁行数应为 12，实际 {len(rows)}"
        for row in rows:
            assert len(row) >= 3, row
            status = _gate_status(row[-1])
            assert status in ("达标", "限定达标", "未达标"), row[-1]
            if status in ("限定达标", "未达标"):
                assert "归口" in row[-1] or "§7" in row[-1], row[-1]
        assert "2026-12-22" in gate, "计划 §5 缺达成日期"
        assert "**门禁对照**" in gate

    def test_plan_closure_state(self) -> None:
        """计划头部计数与 §2 行数一致；§3 无剩余任务；含 07_01 已完成行。"""
        text = _PLAN.read_text(encoding="utf-8")
        match = re.search(r"已完成\s*(\d+)\s*项，剩余\s*(\d+)\s*项", text)
        assert match is not None, "计划头部缺完成计数"
        done = int(match.group(1))
        remaining = int(match.group(2))
        done_rows = _table_rows(_section(text, "## 2."))
        todo_rows = _table_rows(_section(text, "## 3."))
        assert done == len(done_rows), f"头部已完成 {done} ≠ §2 行数 {len(done_rows)}"
        assert remaining == 0, f"剩余任务应为 0，实际 {remaining}"
        assert not todo_rows, f"§3 应为空，实际 {len(todo_rows)} 行"
        hit = [row for row in done_rows if row and row[0] == "07_01"]
        assert len(hit) == 1, "§2 缺 07_01 已完成行"
        assert "2026-12-22" in hit[0][2], "07_01 完成日期应为 2026-12-22"

    def test_report_sections_and_structure(self) -> None:
        """报告归档且八节 + 三附录齐备；头部含 20 条需求 / 7 域 / 20 项。"""
        text = _REPORT.read_text(encoding="utf-8")
        for needle in ("20 条需求", "7 域", "20 项"):
            assert needle in text, f"报告头部缺：{needle}"
        headings = (
            "## 1. 结论",
            "## 2. 用例执行统计",
            "## 3. 缺陷统计",
            "## 4. 覆盖率",
            "## 5. 门禁逐条核对",
            "## 6. 界面交付 ↔ 原型 / 布局一致性",
            "## 7. 风险与遗留",
            "## 8. 复盘与经验教训",
            "## 附录 A",
            "## 附录 B",
            "## 附录 C",
        )
        for heading in headings:
            assert heading in text, f"报告缺节：{heading}"

    def test_report_gate_rows_match_plan(self) -> None:
        """报告 §5 门禁表 12 行，与计划 §5 逐行同构（验收点 / 对应任务 / 结论）；声明结论单一事实源。"""
        plan_gate = _section(_PLAN.read_text(encoding="utf-8"), "## 5.").split("**门禁对照**", 1)[0]
        report_gate = _section(_REPORT.read_text(encoding="utf-8"), "## 5.")
        plan_rows = _table_rows(plan_gate)
        report_rows = _table_rows(report_gate)
        assert len(plan_rows) == 12 and len(report_rows) == 12
        assert len(report_rows) == len(plan_rows)
        assert "单一事实源" in report_gate
        for index, (plan_row, report_row) in enumerate(zip(plan_rows, report_rows, strict=True), start=1):
            assert len(plan_row) >= 3, plan_row
            assert len(report_row) >= 4, report_row
            assert report_row[0] == str(index), report_row
            assert plan_row[0].startswith(f"{index} "), plan_row
            assert plan_row[0].split(" ", 1)[1] == report_row[1], (plan_row[0], report_row[1])
            assert plan_row[1] == report_row[2], (plan_row[1], report_row[2])
            assert _gate_status(plan_row[2]) == _gate_status(report_row[3]), (plan_row[2], report_row[3])
            assert _gate_status(report_row[3]) in ("达标", "限定达标", "未达标"), report_row[3]

    def test_report_requirement_conclusions(self) -> None:
        """报告附录 B 恰含 20 条需求，结论三态、无待定；限定项写明限定与 §7 归口；§1 三态计数一致。"""
        text = _REPORT.read_text(encoding="utf-8")
        rows = _table_rows(_section(text, "## 附录 B"))
        assert len(rows) == 20, f"附录 B 应 20 行，实际 {len(rows)}"
        ids: ConcurrentStableSet[str] = ConcurrentStableSet(row[0] for row in rows)
        assert ids == ConcurrentStableSet(_EXPECTED_REQ_IDS), "附录 B 需求编号与现行 20 条不一致"
        plan_rows = _table_rows(_section(_PLAN.read_text(encoding="utf-8"), "## 7."))
        plan_ids = ConcurrentStableSet(row[0].strip("*") for row in plan_rows)
        done_count = 0
        limited_count = 0
        undone_count = 0
        for row in rows:
            assert len(row) >= 5, row
            conclusion = row[2]
            assert conclusion in ("达标", "限定达标", "未达标"), f"{row[0]} 结论非三态：{conclusion}"
            assert "待定" not in conclusion
            if conclusion == "限定达标":
                assert "限定" in row[4], row
                assert "§7" in row[4], row
                numbers = re.findall(r"第\s*(\d+)\s*项", row[4])
                assert numbers, f"{row[0]} 限定项缺计划 §7 归口编号"
                assert all(number in plan_ids for number in numbers), f"{row[0]} 归口编号不存在：{numbers}"
            if conclusion == "达标":
                done_count += 1
            elif conclusion == "限定达标":
                limited_count += 1
            else:
                undone_count += 1
        stat = _section(text, "## 1.")
        match = re.search(r"(\d+)\s*条达标\s*\+\s*(\d+)\s*条限定达标\s*\+\s*(\d+)\s*条未达标", stat)
        assert match is not None, "报告 §1 缺三态统计"
        assert (int(match.group(1)), int(match.group(2)), int(match.group(3))) == (
            done_count,
            limited_count,
            undone_count,
        )

    def test_legacy_ledger_has_owner(self) -> None:
        """计划 §7 台账逐条来源 + 归口，编号 1 起连续、无无归口条目；报告引用同一台账。"""
        text = _PLAN.read_text(encoding="utf-8")
        ledger = _section(text, "## 7.")
        rows = _table_rows(ledger)
        assert len(rows) >= 11, f"计划 §7 台账应至少 11 行，实际 {len(rows)}"
        assert "无归口" not in ledger.replace("无「无归口」", "")
        for row in rows:
            assert len(row) >= 4, row
            assert row[2] and row[3], row
            assert "无归口" not in row[3], row
        ids = ConcurrentStableList(row[0].strip("*") for row in rows)
        assert ids == ConcurrentStableList(str(number) for number in range(1, len(rows) + 1)), "台账编号应从 1 起连续"
        report = _REPORT.read_text(encoding="utf-8")
        report_risk = _section(report, "## 7.")
        assert "唯一台账" in report_risk
        assert f"{len(rows)} 行" in report_risk
        assert "无「无归口」" in report_risk
        for number in range(1, len(rows) + 1):
            assert f"#{number}" in report_risk or f"| {number} |" in report_risk, f"报告 §7 未覆盖台账编号 {number}"

    def test_help_coverage_appendix(self) -> None:
        """报告附录 C 含 2026-12-22 台账快照、对账与强档结果；测试记录含生成命令。"""
        report = _REPORT.read_text(encoding="utf-8")
        appendix = _section(report, "## 附录 C")
        for needle in (
            "帮助覆盖率台账（2026-12-22）",
            "动作（按钮） | 46 | 46 | 0 | 0 | 100.0% | 100.0%",
            "菜单（功能菜单） | 22 | 22 | 0 | 0 | 100.0% | 100.0%",
            "豁免：生效 0 / 过期 0 / 陈旧 0。",
            "对账",
            "强档",
            "退出码 **0**",
            "100.0%",
        ):
            assert needle in appendix, f"附录 C 缺：{needle}"
        test_record = _TEST_RECORD.read_text(encoding="utf-8")
        assert "ops.help_coverage" in test_record
        assert "2026-12-22" in test_record

    def test_requirement_and_task_docs_aligned(self) -> None:
        """任务书 / 需求 07-1 / 阶段 README 已回写 20 条 / 12 行 / 报告索引与收口记录。"""
        task = _TASK.read_text(encoding="utf-8")
        req7 = _REQ7.read_text(encoding="utf-8")
        readme = _README.read_text(encoding="utf-8")
        for name, content in (("任务书", task), ("需求 07-1", req7)):
            assert "20 条" in content, f"{name} 缺 20 条"
            assert "12 行" in content or "12 项" in content or "门禁 12" in content, f"{name} 缺 12 行门禁口径"
        assert "01_测试报告_工作流引擎.md" in readme
        assert "07_01" in readme or "收口" in readme

    def test_evidence_links_parseable(self) -> None:
        """报告本地证据链接全部可解析；含收口断言 Kiwi 3611。"""
        report = _REPORT.read_text(encoding="utf-8")
        assert "test_m9_closure.py" in report
        assert "3611" in report
        links = ConcurrentStableList(re.findall(r"\[[^\]]+\]\(([^)]+)\)", report))
        assert links, "报告未发现证据链接"
        for raw in links:
            target = raw.strip().strip("<>").split("#", 1)[0]
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (_REPORT.parent / target).resolve()
            assert resolved.exists(), f"报告链接目标不存在：{target}"

    def test_frontend_prototype_review_section(self) -> None:
        """报告 §6 含 06_01 / 06_02 原型对照结论与原型文件引用。"""
        report = _REPORT.read_text(encoding="utf-8")
        ui = _section(report, "## 6.")
        for needle in (
            "06_原型设计_流程建模器.html",
            "06_01",
            "06_02",
            "对照方式与结论",
        ):
            assert needle in ui, f"界面一致性节缺：{needle}"
        for task_dir in (
            "任务/06_组件回补与真实联调/06_组件回补与真实联调_01_审批流展示与流程建模器真实接口适配/测试/01_测试_01_审批流展示与流程建模器真实接口适配.md",
            "任务/06_组件回补与真实联调/06_组件回补与真实联调_02_流程建模器全量元素扩展与原型更新/测试/01_测试_02_流程建模器全量元素扩展与原型更新.md",
        ):
            assert (_PROJECT / task_dir).is_file(), f"缺记录：{task_dir}"
        assert (
            _PROJECT.parents[1]
            / "设计"
            / "组件设计"
            / "08_交互类"
            / "06_组件设计_流程建模器"
            / "06_原型设计_流程建模器.html"
        ).is_file()
        test_record = _TEST_RECORD.read_text(encoding="utf-8")
        assert "原型对照结论" in test_record
