"""阶段十（系统集成与消息）收口断言（06_01，Kiwi 3637）：门禁 / 需求逐条结论 / 报告与台账 / 口径对齐。

文档断言（不接库、不起服务）：盯住「计划 §5 门禁 10 行与报告 §5 同构、14 条需求逐条三态、
遗留台账无无归口、报告八节 + 三附录齐备、口径已回写、证据路径可解析、界面不适用理由与一致性实体」。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3637)

_PROJECT = Path(__file__).resolve().parents[5] / "bms文档" / "项目" / "10_系统集成与消息"
_REPO_ROOT = _PROJECT.parents[2]
_REPORT = _PROJECT / "01_测试报告_系统集成与消息.md"
_PLAN = _PROJECT / "计划" / "01_计划_系统集成与消息.md"
_TASK = (
    _PROJECT
    / "任务"
    / "06_阶段验收与测试报告"
    / "06_阶段验收与测试报告_01_阶段十验收与测试报告"
    / "06_阶段验收与测试报告_01_阶段十验收与测试报告.md"
)
_TEST_RECORD = (
    _PROJECT
    / "任务"
    / "06_阶段验收与测试报告"
    / "06_阶段验收与测试报告_01_阶段十验收与测试报告"
    / "测试"
    / "01_测试_01_阶段十验收与测试报告.md"
)
_REQ6 = _PROJECT / "需求" / "06_需求_阶段验收与测试报告.md"
_REQ_OVERVIEW = _PROJECT / "需求" / "00_需求_系统集成与消息.md"
_README = _PROJECT / "README.md"
_TASK_DOMAIN = _PROJECT / "任务" / "06_阶段验收与测试报告" / "06_阶段验收与测试报告.md"

_EXPECTED_REQ_IDS = (
    "01-1",
    "01-2",
    "01-3",
    "01-4",
    "02-1",
    "02-2",
    "03-1",
    "03-2",
    "03-3",
    "04-1",
    "04-2",
    "05-1",
    "05-2",
    "06-1",
)
_DONE_REQ_IDS = ("05-1", "05-2", "06-1")
_LIMITED_REQ_IDS = (
    "01-1",
    "01-2",
    "01-3",
    "01-4",
    "02-1",
    "02-2",
    "03-1",
    "03-2",
    "03-3",
    "04-1",
    "04-2",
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


class TestM10Closure(UnitCase):
    """阶段十收口断言。"""

    def test_plan_gate_table_has_ten_rows_and_conclusions(self) -> None:
        """计划 §5 门禁表恰 10 行；每行有结论；限定 / 未达标行写明归口且编号存在于 §7；含达成日期。"""
        text = _PLAN.read_text(encoding="utf-8")
        gate = _section(text, "## 5.")
        assert gate, "计划缺 §5 验收门禁"
        main = gate.split("**门禁对照**", 1)[0]
        rows = _table_rows(main)
        assert len(rows) == 10, f"计划 §5 门禁行数应为 10，实际 {len(rows)}"
        ledger_rows = _table_rows(_section(text, "## 7."))
        ledger_ids = ConcurrentStableSet(row[0].strip("*") for row in ledger_rows)
        for row in rows:
            assert len(row) >= 3, row
            status = _gate_status(row[-1])
            assert status in ("达标", "限定达标", "未达标"), row[-1]
            if status in ("限定达标", "未达标"):
                assert "归口" in row[-1] or "§7" in row[-1], row[-1]
                numbers = re.findall(r"归口\s*计划\s*§7\s*第\s*(\d+)\s*项", row[-1])
                assert numbers, f"门禁行缺 §7 归口编号：{row[0]}"
                assert all(number in ledger_ids for number in numbers), (row[0], numbers)
        assert "2026-12-24" in gate, "计划 §5 缺达成日期"
        assert "**门禁对照**" in gate

    def test_plan_closure_state(self) -> None:
        """计划头部计数与 §2 行数一致；§3 无剩余任务；含 06_01 已完成行。"""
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
        hit = [row for row in done_rows if row and row[0] == "06_01"]
        assert len(hit) == 1, "§2 缺 06_01 已完成行"
        assert "2026-12-24" in hit[0][2], "06_01 完成日期应为 2026-12-24"

    def test_report_sections_and_structure(self) -> None:
        """报告归档且八节 + 三附录齐备；头部含 14 条需求 / 6 域 / 14 项。"""
        text = _REPORT.read_text(encoding="utf-8")
        for needle in ("14 条需求", "6 域", "14 项"):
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
        """报告 §5 门禁表 10 行，与计划 §5 逐行同构（验收点 / 对应任务 / 结论）；声明结论单一事实源。"""
        plan_gate = _section(_PLAN.read_text(encoding="utf-8"), "## 5.").split("**门禁对照**", 1)[0]
        report_gate = _section(_REPORT.read_text(encoding="utf-8"), "## 5.")
        plan_rows = _table_rows(plan_gate)
        report_rows = _table_rows(report_gate)
        assert len(plan_rows) == 10 and len(report_rows) == 10
        assert len(report_rows) == len(plan_rows)
        assert "单一事实源" in report_gate
        for index, (plan_row, report_row) in enumerate(zip(plan_rows, report_rows, strict=True), start=1):
            assert len(plan_row) >= 3, plan_row
            assert len(report_row) >= 5, report_row
            assert report_row[0] == str(index), report_row
            assert plan_row[0].startswith(f"{index} "), plan_row
            assert plan_row[0].split(" ", 1)[1] == report_row[1], (plan_row[0], report_row[1])
            assert plan_row[1] == report_row[2], (plan_row[1], report_row[2])
            assert _gate_status(plan_row[2]) == _gate_status(report_row[3]), (plan_row[2], report_row[3])
            assert _gate_status(report_row[3]) in ("达标", "限定达标", "未达标"), report_row[3]
            if _gate_status(report_row[3]) in ("限定达标", "未达标"):
                assert "§7" in report_row[3] or "归口" in report_row[3], report_row[3]

    def test_report_requirement_conclusions(self) -> None:
        """报告附录 B 恰含 14 条需求，结论三态、无待定；限定项写明限定与 §7 归口；§1 三态计数一致。"""
        text = _REPORT.read_text(encoding="utf-8")
        rows = _table_rows(_section(text, "## 附录 B"))
        assert len(rows) == 14, f"附录 B 应 14 行，实际 {len(rows)}"
        ids = ConcurrentStableSet(row[0] for row in rows)
        assert ids == ConcurrentStableSet(_EXPECTED_REQ_IDS), "附录 B 需求编号与现行 14 条不一致"
        plan_rows = _table_rows(_section(_PLAN.read_text(encoding="utf-8"), "## 7."))
        plan_ids = ConcurrentStableSet(row[0].strip("*") for row in plan_rows)
        done_count = 0
        limited_count = 0
        undone_count = 0
        done_ids: ConcurrentStableSet[str] = ConcurrentStableSet()
        for row in rows:
            assert len(row) >= 5, row
            conclusion = row[2]
            assert conclusion in ("达标", "限定达标", "未达标"), f"{row[0]} 结论非三态：{conclusion}"
            assert "待定" not in conclusion
            if conclusion == "限定达标":
                assert "限定" in row[4], row
                assert "§7" in row[4], row
                numbers = re.findall(r"归口\s*计划\s*§7\s*第\s*(\d+)\s*项", row[4])
                assert numbers, f"{row[0]} 限定项缺计划 §7 归口编号"
                assert all(number in plan_ids for number in numbers), f"{row[0]} 归口编号不存在：{numbers}"
            if conclusion == "达标":
                done_count += 1
                done_ids.add(row[0])
            elif conclusion == "限定达标":
                limited_count += 1
            else:
                undone_count += 1
        assert done_count == 3 and limited_count == 11 and undone_count == 0, (
            done_count,
            limited_count,
            undone_count,
        )
        assert done_ids == ConcurrentStableSet(_DONE_REQ_IDS), f"达标集合与确认口径不一致：{done_ids}"
        assert ConcurrentStableSet(row[0] for row in rows if row[2] == "限定达标") == ConcurrentStableSet(
            _LIMITED_REQ_IDS
        )
        stat = _section(text, "## 1.")
        match = re.search(r"(\d+)\s*条达标\s*\+\s*(\d+)\s*条限定达标\s*\+\s*(\d+)\s*条未达标", stat)
        assert match is not None, "报告 §1 缺三态统计"
        assert (int(match.group(1)), int(match.group(2)), int(match.group(3))) == (
            done_count,
            limited_count,
            undone_count,
        )

    def test_legacy_ledger_has_owner(self) -> None:
        """计划 §7 台账 12 行逐条来源 + 归口，编号 1~12 连续、无无归口条目；报告引用同一台账并登记既有闭环。"""
        text = _PLAN.read_text(encoding="utf-8")
        ledger = _section(text, "## 7.")
        rows = _table_rows(ledger)
        assert len(rows) == 12, f"计划 §7 台账应为 12 行，实际 {len(rows)}"
        assert "无归口" not in ledger.replace("无「无归口」", "")
        for row in rows:
            assert len(row) >= 4, row
            assert row[2] and row[3], row
            assert "无归口" not in row[3], row
        ids = ConcurrentStableList(row[0].strip("*") for row in rows)
        assert ids == ConcurrentStableList(str(number) for number in range(1, len(rows) + 1)), "台账编号应从 1 起连续"
        assert "契约" in rows[9][1] and ("推送" in rows[9][3] or "CI" in rows[9][3]), rows[9]
        assert "CI" in rows[10][1] and "触发" in rows[10][1], rows[10]
        assert "自动缺陷" in rows[11][1], rows[11]
        report = _REPORT.read_text(encoding="utf-8")
        report_risk = _section(report, "## 7.")
        assert "唯一台账" in report_risk
        assert f"{len(rows)} 行" in report_risk
        assert "无「无归口」" in report_risk
        for number in range(1, len(rows) + 1):
            assert f"#{number}" in report_risk or f"| {number} |" in report_risk, f"报告 §7 未覆盖台账编号 {number}"
        for needle in ("阶段八", "阶段九", "第 5", "第 13", "第 3"):
            assert needle in report_risk, f"报告 §7 缺既有闭环登记：{needle}"

    def test_help_coverage_appendix(self) -> None:
        """报告附录 C 含 2026-12-24 台账快照、对账与强档结果；测试记录含生成命令。"""
        report = _REPORT.read_text(encoding="utf-8")
        appendix = _section(report, "## 附录 C")
        for needle in (
            "帮助覆盖率台账（2026-12-24）",
            "动作（按钮） | 49 | 49 | 0 | 0 | 100.0% | 100.0%",
            "菜单（功能菜单） | 25 | 25 | 0 | 0 | 100.0% | 100.0%",
            "豁免：生效 0 / 过期 0 / 陈旧 0。",
            "对账",
            "强档",
            "退出码 **0**",
            "100.0%",
        ):
            assert needle in appendix, f"附录 C 缺：{needle}"
        test_record = _TEST_RECORD.read_text(encoding="utf-8")
        assert "ops.help_coverage" in test_record
        assert "2026-12-24" in test_record

    def test_requirement_and_task_docs_aligned(self) -> None:
        """任务书、需求 06-1、需求总览、阶段 README、任务域与计划已回写 14 条 / 10 行口径与收口注；无旧计数残留。"""
        docs = (
            ("任务书", _TASK),
            ("需求 06-1", _REQ6),
            ("需求总览", _REQ_OVERVIEW),
            ("阶段 README", _README),
            ("任务域文档", _TASK_DOMAIN),
            ("计划", _PLAN),
        )
        for name, path in docs:
            content = path.read_text(encoding="utf-8")
            assert "14 条" in content, f"{name} 缺 14 条口径"
            assert "13 条" not in content, f"{name} 残留 13 条表述"
        for name, path in (("任务书", _TASK), ("需求 06-1", _REQ6), ("计划", _PLAN)):
            content = path.read_text(encoding="utf-8")
            assert "10 行" in content or "10 项" in content, f"{name} 缺 10 行门禁口径"
        readme = _README.read_text(encoding="utf-8")
        assert "01_测试报告_系统集成与消息.md" in readme
        assert "06_01" in readme or "收口" in readme
        task = _TASK.read_text(encoding="utf-8")
        assert "01_测试报告_系统集成与消息.md" in task
        assert "test_m10_closure.py" in task

    def test_evidence_links_parseable(self) -> None:
        """报告本地证据链接全部可解析；含收口断言 Kiwi 3637 且与测试文件标记一致。"""
        report = _REPORT.read_text(encoding="utf-8")
        assert "test_m10_closure.py" in report
        assert "3637" in report
        own = Path(__file__).resolve().read_text(encoding="utf-8")
        assert "pytest.mark.kiwi_id(3637)" in own
        links = ConcurrentStableList(re.findall(r"\[[^\]]+\]\(([^)]+)\)", report))
        assert links, "报告未发现证据链接"
        for raw in links:
            target = raw.strip().strip("<>").split("#", 1)[0]
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (_REPORT.parent / target).resolve()
            assert resolved.exists(), f"报告链接目标不存在：{target}"

    def test_interface_prototype_and_consistency_section(self) -> None:
        """报告 §6 含界面不适用理由并归口阶段十五；附录 C.2 含一致性摘要；关键实体文件存在。"""
        report = _REPORT.read_text(encoding="utf-8")
        ui = _section(report, "## 6.")
        for needle in ("不适用", "无界面", "阶段十五", "计划 §7 第 1 项", "原型对照结论"):
            assert needle in ui, f"报告 §6 缺：{needle}"
        appendix_c = _section(report, "## 附录 C")
        for needle in (
            "C.2 收口一致性核对摘要",
            "数据库 21 / 22 与三张表文件",
            "契约快照 / 前端类型",
            "服务目录 / 领域布局",
            "事件契约快照",
            "38 条",
            "种子清单与 SQL",
            "帮助覆盖率台账",
        ):
            assert needle in appendix_c, f"附录 C.2 缺：{needle}"
        entities = (
            _REPO_ROOT / "bms文档" / "设计" / "数据库设计" / "21_数据库设计_开放接口管理.md",
            _REPO_ROOT / "bms文档" / "设计" / "数据库设计" / "22_数据库设计_网络回调管理.md",
            _REPO_ROOT / "bms文档" / "设计" / "数据库设计" / "数据表设计" / "sys_open_log.md",
            _REPO_ROOT / "bms文档" / "设计" / "数据库设计" / "数据表设计" / "sys_webhook.md",
            _REPO_ROOT / "bms文档" / "设计" / "数据库设计" / "数据表设计" / "sys_webhook_log.md",
            _REPO_ROOT / "deploy" / "contracts" / "open.json",
            _REPO_ROOT / "frontend" / "packages" / "api_types" / "src" / "open.ts",
            _REPO_ROOT / "deploy" / "registry" / "open.toml",
            _REPO_ROOT / "deploy" / "boundaries" / "domain_layout.json",
            _REPO_ROOT / "deploy" / "events" / "contracts.json",
        )
        for entity in entities:
            assert entity.is_file(), f"收口一致性实体缺失：{entity.relative_to(_REPO_ROOT)}"
