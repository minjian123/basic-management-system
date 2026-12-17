"""阶段八（通用能力）收口断言（16_01，Kiwi 3546）：门禁 / 需求逐条结论 / 报告与台账 / 口径对齐。

文档断言（不接库、不起服务）：盯住「计划 §5 门禁 10 行与报告 §5 同构、29 条需求逐条三态、
遗留台账无无归口、报告三附录齐备、旧计数已回写、证据路径可解析」。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3546)

_PROJECT = Path(__file__).resolve().parents[5] / "bms文档" / "项目" / "08_通用能力"
_REPORT = _PROJECT / "01_测试报告_通用能力.md"
_PLAN = _PROJECT / "计划" / "01_计划_通用能力.md"
_TASK = _PROJECT / "任务" / "16_阶段验收" / "16_阶段验收_01_阶段验收与测试报告" / "16_阶段验收_01_阶段验收与测试报告.md"
_TEST_RECORD = (
    _PROJECT
    / "任务"
    / "16_阶段验收"
    / "16_阶段验收_01_阶段验收与测试报告"
    / "测试"
    / "01_测试记录_16_01_阶段验收与测试报告.md"
)
_REQ12 = _PROJECT / "需求" / "12_需求_阶段验收.md"
_README = _PROJECT / "README.md"

_EXPECTED_REQ_IDS = (
    "01-1",
    "01-2",
    "02-1",
    "02-2",
    "02-3",
    "03-1",
    "03-2",
    "03-3",
    "04-1",
    "04-2",
    "04-3",
    "05-1",
    "05-2",
    "06-1",
    "06-2",
    "07-1",
    "07-2",
    "08-1",
    "08-2",
    "08-3",
    "08-4",
    "09-1",
    "09-2",
    "09-3",
    "09-4",
    "10-1",
    "11-1",
    "12-1",
    "13-1",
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


class TestM8Closure(UnitCase):
    """阶段八收口断言。"""

    def test_plan_gate_table_has_ten_rows_and_conclusions(self) -> None:
        """计划 §5 门禁表恰 10 行；每行有结论；限定行写明归口；含达成日期。"""
        text = _PLAN.read_text(encoding="utf-8")
        gate = _section(text, "## 5.")
        assert gate, "计划缺 §5 验收门禁"
        main = gate.split("**门禁对照**", 1)[0]
        rows = _table_rows(main)
        assert len(rows) == 10, f"计划 §5 门禁行数应为 10，实际 {len(rows)}"
        for row in rows:
            assert len(row) >= 3, row
            conclusion = row[-1].lstrip("*")
            assert conclusion.startswith(("达标", "限定达标")), conclusion
            if conclusion.startswith("限定达标"):
                assert "归口" in conclusion or "§7" in conclusion, conclusion
        assert "2026-12-16" in gate, "计划 §5 缺达成日期"
        assert "**门禁对照**" in gate

    def test_plan_closure_state(self) -> None:
        """计划头部计数与 §2 行数一致；§3 无剩余任务；含 16_01 已完成行。"""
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
        hit = [row for row in done_rows if row and row[0] == "16_01"]
        assert len(hit) == 1, "§2 缺 16_01 已完成行"
        assert "2026-12-16" in hit[0][2], "16_01 完成日期应为 2026-12-16"

    def test_report_sections_and_structure(self) -> None:
        """报告归档且七节 + 界面一致性 + 三附录齐备；头部含 29 条 / 13 域 / 33 项。"""
        text = _REPORT.read_text(encoding="utf-8")
        for needle in ("29 条需求", "13 域", "33 项"):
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
        """报告 §5 门禁表 10 行，与计划 §5 同构；声明结论单一事实源。"""
        plan_gate = _section(_PLAN.read_text(encoding="utf-8"), "## 5.").split("**门禁对照**", 1)[0]
        report_gate = _section(_REPORT.read_text(encoding="utf-8"), "## 5.")
        plan_rows = _table_rows(plan_gate)
        report_rows = _table_rows(report_gate)
        assert len(plan_rows) == 10 and len(report_rows) == 10
        assert len(report_rows) == len(plan_rows)
        assert "单一事实源" in report_gate
        for row in report_rows:
            assert len(row) >= 4, row
            assert row[3].lstrip("*").startswith(("达标", "限定达标")), row[3]

    def test_report_requirement_conclusions(self) -> None:
        """报告附录 B 恰含 29 条需求，结论三态、无待定；§1 三态计数与附录一致。"""
        text = _REPORT.read_text(encoding="utf-8")
        rows = _table_rows(_section(text, "## 附录 B"))
        assert len(rows) == 29, f"附录 B 应 29 行，实际 {len(rows)}"
        ids: ConcurrentStableSet[str] = ConcurrentStableSet(row[0] for row in rows)
        assert ids == ConcurrentStableSet(_EXPECTED_REQ_IDS), "附录 B 需求编号与现行 29 条不一致"
        done_count = 0
        limited_count = 0
        undone_count = 0
        for row in rows:
            assert len(row) >= 4, row
            conclusion = row[2]
            assert conclusion in ("达标", "限定达标", "未达标"), f"{row[0]} 结论非三态：{conclusion}"
            assert "待定" not in conclusion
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
        """计划 §7 台账 66 行逐条来源 + 归口，无无归口条目；报告引用同一台账。"""
        text = _PLAN.read_text(encoding="utf-8")
        ledger = _section(text, "## 7.")
        rows = _table_rows(ledger)
        assert len(rows) == 66, f"计划 §7 台账应 66 行，实际 {len(rows)}"
        assert "无归口" not in ledger.replace("无「无归口」", "")
        for row in rows:
            assert len(row) >= 4, row
            assert row[2] and row[3], row
            assert "无归口" not in row[3], row
        ids = ConcurrentStableSet(row[0].strip("*") for row in rows)
        for number in list(range(1, 67)):
            assert str(number) in ids, f"台账缺编号 {number}"
        report = _REPORT.read_text(encoding="utf-8")
        report_risk = _section(report, "## 7.")
        assert "唯一台账" in report_risk
        assert "66 行" in report_risk
        assert "无「无归口」" in report_risk

    def test_help_coverage_appendix(self) -> None:
        """报告附录 C 含 2026-12-17 台账快照、对账与强档结果；测试记录含生成命令。"""
        report = _REPORT.read_text(encoding="utf-8")
        appendix = _section(report, "## 附录 C")
        for needle in (
            "帮助覆盖率台账（2026-12-17）",
            "动作（按钮）",
            "菜单（功能菜单）",
            "对账",
            "强档",
            "退出码 **0**",
            "100.0%",
        ):
            assert needle in appendix, f"附录 C 缺：{needle}"
        test_record = _TEST_RECORD.read_text(encoding="utf-8")
        assert "ops.help_coverage" in test_record
        assert "2026-12-16" in test_record

    def test_requirement_and_task_docs_counts_aligned(self) -> None:
        """任务书 / 需求 12 / 阶段 README 已回写 29 条 / 10 行 / 33 项；旧计数不再出现。"""
        task = _TASK.read_text(encoding="utf-8")
        req12 = _REQ12.read_text(encoding="utf-8")
        readme = _README.read_text(encoding="utf-8")
        for name, content in (("任务书", task), ("需求 12", req12)):
            assert "26 条" not in content, f"{name} 仍有旧计数 26 条"
            assert "29 条" in content, f"{name} 缺 29 条"
            assert "10 行" in content or "10 项" in content or "门禁 10" in content, f"{name} 缺 10 行门禁口径"
        assert "门禁 9" not in task and "9 行" not in task
        assert "门禁 9" not in req12 and "9 行" not in req12
        assert "17 个任务域 / 33 个子任务" in readme
        assert "33 项" in readme
        assert "10 行门禁" in readme
        assert "30 个子任务" not in readme

    def test_evidence_links_parseable(self) -> None:
        """报告本地证据链接全部可解析；含收口断言 Kiwi 3546。"""
        report = _REPORT.read_text(encoding="utf-8")
        assert "test_m8_closure.py" in report
        assert "3546" in report
        links = ConcurrentStableList(re.findall(r"\[[^\]]+\]\(([^)]+)\)", report))
        assert links, "报告未发现证据链接"
        for raw in links:
            target = raw.strip().strip("<>").split("#", 1)[0]
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (_REPORT.parent / target).resolve()
            assert resolved.exists(), f"报告链接目标不存在：{target}"

    def test_frontend_prototype_review_section(self) -> None:
        """报告 §6 含 09_01 / 09_02 / 10_02 原型对照结论与原型文件引用。"""
        report = _REPORT.read_text(encoding="utf-8")
        ui = _section(report, "## 6.")
        for needle in (
            "02_表单设计器.html",
            "03_新建自定义字段.html",
            "13_原型设计_工具栏.html",
            "01_原型设计_弹窗抽屉表单.html",
            "对照方式与结论",
            "不适用",
        ):
            assert needle in ui, f"界面一致性节缺：{needle}"
        for task_dir in (
            "任务/10_表单定制/10_表单定制_02_表单定制前端/测试/01_测试记录_10_02_表单定制前端.md",
            "任务/09_组件回补/09_组件回补_02_页面内帮助与工具栏基类/测试/01_测试记录_09_02_页面内帮助与工具栏基类.md",
        ):
            assert (_PROJECT / task_dir).is_file(), f"缺记录：{task_dir}"
