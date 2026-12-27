"""阶段十四（性能加固与压测）收口断言（06_01，Kiwi 3668）：门禁 / 需求逐条结论 / 报告与台账 / 口径对齐。

文档断言（不接库、不起服务）：盯住「计划 §5 门禁 10 行与报告 §5 同构、10 条需求逐条三态、
遗留台账 21 行无无归口、报告八节 + 三附录齐备、口径已回写、压测报告 §9 勘误对齐、
证据路径可解析、未执行项不写成达标、阶段十三归档关键结论未变」。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3668)

_PROJECT = Path(__file__).resolve().parents[5] / "bms文档" / "项目" / "14_性能加固与压测"
_REPO_ROOT = _PROJECT.parents[2]
_REPORT = _PROJECT / "02_测试报告_性能加固与压测.md"
_PLAN = _PROJECT / "计划" / "01_计划_性能加固与压测.md"
_STRESS_REPORT = _PROJECT / "01_压测报告_性能加固与压测.md"
_TASK_DIR = _PROJECT / "任务" / "06_阶段验收与测试报告" / "06_阶段验收与测试报告_01_阶段十四验收与测试报告"
_TASK = _TASK_DIR / "06_阶段验收与测试报告_01_阶段十四验收与测试报告.md"
_DESIGN = _TASK_DIR / "设计" / "01_详细设计_01_阶段十四验收与测试报告.md"
_IMPL_RECORD = _TASK_DIR / "实施" / "01_实施记录_01_阶段十四验收与测试报告.md"
_TEST_RECORD = _TASK_DIR / "测试" / "01_测试记录_01_阶段十四验收与测试报告.md"
_REQ6 = _PROJECT / "需求" / "06_需求_阶段验收与测试报告.md"
_REQ_OVERVIEW = _PROJECT / "需求" / "00_需求_性能加固与压测.md"
_README = _PROJECT / "README.md"
_TASK_DOMAIN = _PROJECT / "任务" / "06_阶段验收与测试报告" / "06_阶段验收与测试报告.md"
_STRESS_IMPL_0402 = (
    _PROJECT
    / "任务"
    / "04_压测与压测报告"
    / "04_压测与压测报告_02_压测执行优化与压测报告"
    / "实施"
    / "01_实施记录_02_压测执行优化与压测报告.md"
)
_STRESS_TEST_0402 = (
    _PROJECT
    / "任务"
    / "04_压测与压测报告"
    / "04_压测与压测报告_02_压测执行优化与压测报告"
    / "测试"
    / "01_测试记录_02_压测执行优化与压测报告.md"
)
_STAGE13_DIR = _PROJECT.parent / "13_分布式与监控"
_STAGE13_REPORT = _STAGE13_DIR / "01_测试报告_分布式与监控.md"
_STAGE13_PLAN = _STAGE13_DIR / "计划" / "01_计划_分布式与监控.md"

_EXPECTED_REQ_IDS = (
    "01-1",
    "01-2",
    "02-1",
    "02-2",
    "03-1",
    "03-2",
    "04-1",
    "04-2",
    "05-1",
    "06-1",
)
_DONE_REQ_IDS = ("01-1", "01-2", "02-1", "02-2", "04-1", "05-1", "06-1")
_LIMITED_REQ_IDS = ("03-1", "03-2", "04-2")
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


def _ledger_numbers(text: str) -> ConcurrentStableList[str]:
    """解析文本中「第 N 项 / 第 N~M 项 / 第 N / M 项」等 §7 归口编号。

    Args:
        text: 文本片段（门禁行、需求限定说明等）。

    Returns:
        ConcurrentStableList[str]: 展开后的台账编号列表。
    """
    numbers: ConcurrentStableList[str] = ConcurrentStableList()
    for group in re.findall(r"第\s*([0-9][0-9\s~/、,，]*?)\s*项", text):
        for part in re.split(r"[/、,，]", group):
            token = part.strip()
            if not token:
                continue
            if "~" in token:
                start_text, end_text = token.split("~", 1)
                if start_text.strip().isdigit() and end_text.strip().isdigit():
                    for number in range(int(start_text.strip()), int(end_text.strip()) + 1):
                        numbers.add(str(number))
            elif token.isdigit():
                numbers.add(token)
    return numbers


class TestM14Closure(UnitCase):
    """阶段十四收口断言。"""

    def test_plan_gate_table_has_ten_rows_and_conclusions(self) -> None:
        """计划 §5 门禁表恰 10 行；7 达标 + 3 限定达标 + 0 未达标；限定行写明归口且编号存在 §7。"""
        text = _PLAN.read_text(encoding="utf-8")
        gate = _section(text, "## 5.")
        assert gate, "计划缺 §5 验收门禁"
        main = gate.split("**门禁对照**", 1)[0]
        rows = _table_rows(main)
        assert len(rows) == 10, f"计划 §5 门禁行数应为 10，实际 {len(rows)}"
        ledger_rows = _table_rows(_section(text, "## 7."))
        ledger_ids = ConcurrentStableSet(row[0].strip("*") for row in ledger_rows)
        statuses: ConcurrentStableList[str] = ConcurrentStableList()
        for row in rows:
            assert len(row) >= 3, row
            status = _gate_status(row[-1])
            assert status in ("达标", "限定达标", "未达标"), row[-1]
            statuses.add(status)
            if status in ("限定达标", "未达标"):
                assert "归口" in row[-1] or "§7" in row[-1], row[-1]
                numbers = _ledger_numbers(row[-1])
                assert numbers, f"门禁行缺 §7 归口编号：{row[0]}"
                assert all(number in ledger_ids for number in numbers), (row[0], numbers)
        assert statuses.count("达标") == 7 and statuses.count("限定达标") == 3 and statuses.count("未达标") == 0
        done_rows = (True, True, True, False, False, True, True, False, True, True)
        for index, (row, is_done) in enumerate(zip(rows, done_rows, strict=True), start=1):
            expected = "达标" if is_done else "限定达标"
            assert _gate_status(row[-1]) == expected, (index, row[-1])
        assert "第 4、5、8 行" in gate, "门禁对照缺限定行号列举"
        assert "第 1、3~10 行" not in gate, "门禁对照限定行号列举错误"
        assert "2026-12-27" in gate, "计划 §5 缺收口日期"
        assert "**门禁对照**" in gate
        assert "未达 M13" in rows[7][-1], "第 8 行未写明三库有限压测未达 M13"
        row8_numbers = ConcurrentStableSet(_ledger_numbers(rows[7][-1]))
        for number in ("1", "2", "15", "16", "17", "18", "19", "21"):
            assert number in row8_numbers, f"第 8 行 §7 归口编号不全：{row8_numbers}"

    def test_plan_closure_state(self) -> None:
        """计划头部计数与 §2 行数一致；§3 无剩余任务；含 06_01 已完成行与 Kiwi 3668。"""
        text = _PLAN.read_text(encoding="utf-8")
        match = re.search(r"已完成\s*(\d+)\s*项，剩余\s*(\d+)\s*项", text)
        assert match is not None, "计划头部缺完成计数"
        done = int(match.group(1))
        remaining = int(match.group(2))
        done_rows = _table_rows(_section(text, "## 2."))
        todo_rows = _table_rows(_section(text, "## 3."))
        assert done == 10 and done == len(done_rows), f"头部已完成 {done} ≠ §2 行数 {len(done_rows)}"
        assert remaining == 0, f"剩余任务应为 0，实际 {remaining}"
        assert not todo_rows, f"§3 应为空，实际 {len(todo_rows)} 行"
        ids = ConcurrentStableSet(row[0] for row in done_rows)
        expected_ids = ConcurrentStableSet(
            ("01_01", "01_02", "02_01", "02_02", "03_01", "03_02", "04_01", "04_02", "05_01", "06_01")
        )
        assert ids == expected_ids, f"§2 任务编号与 10 项基线不一致：{ids}"
        hit = [row for row in done_rows if row and row[0] == "06_01"]
        assert len(hit) == 1, "§2 缺 06_01 已完成行"
        assert "2026-12-27" in hit[0][2], "06_01 完成日期应为 2026-12-27"
        assert "3668" in hit[0][4] and "test_m14_closure.py" in hit[0][4], "06_01 行缺 Kiwi 或收口断言索引"

    def test_report_sections_and_structure(self) -> None:
        """报告归档且八节 + 三附录齐备；头部含 10 条需求 / 6 域 / 10 项；§6 与 C.1 写不适用。"""
        text = _REPORT.read_text(encoding="utf-8")
        for needle in ("10 条需求", "6 域", "10 项", "第 4、5、8 行"):
            assert needle in text, f"报告头部缺：{needle}"
        assert "第 1、3~10 行" not in text, "报告含错误限定行号列举"
        assert "第 4、5、8、10 行" not in text, "报告仍含旧的限定行号列举（第 10 行已转达标）"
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
        ui = _section(text, "## 6.")
        for needle in ("不适用", "无页面", "界面源码"):
            assert needle in ui, f"报告 §6 缺：{needle}"
        appendix_c = _section(text, "## 附录 C")
        for needle in ("C.1 帮助覆盖率说明（不适用）", "不适用", "无页面", "种子变更", "C.2 收口一致性核对摘要"):
            assert needle in appendix_c, f"报告附录 C 缺：{needle}"

    def test_report_gate_rows_match_plan(self) -> None:
        """报告 §5 门禁表 10 行，与计划 §5 逐行同构；声明结论单一事实源。"""
        plan_gate = _section(_PLAN.read_text(encoding="utf-8"), "## 5.").split("**门禁对照**", 1)[0]
        report_gate = _section(_REPORT.read_text(encoding="utf-8"), "## 5.")
        plan_rows = _table_rows(plan_gate)
        report_rows = _table_rows(report_gate)
        assert len(plan_rows) == 10 and len(report_rows) == 10
        assert "单一事实源" in report_gate
        grant_ids = ConcurrentStableSet(
            row[0].strip("*") for row in _table_rows(_section(_PLAN.read_text(encoding="utf-8"), "## 7."))
        )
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
                numbers = _ledger_numbers(report_row[3])
                assert numbers, f"报告门禁行缺 §7 归口编号：{report_row[0]}"
                assert all(number in grant_ids for number in numbers), (report_row[0], numbers)

    def test_report_requirement_conclusions(self) -> None:
        """报告附录 B 恰含 10 条需求，结论三态、无待定；限定项写明限定与 §7 归口；§1 计数一致。"""
        text = _REPORT.read_text(encoding="utf-8")
        rows = _table_rows(_section(text, "## 附录 B"))
        assert len(rows) == 10, f"附录 B 应 10 行，实际 {len(rows)}"
        ids = ConcurrentStableSet(row[0] for row in rows)
        assert ids == ConcurrentStableSet(_EXPECTED_REQ_IDS), "附录 B 需求编号与现行 10 条不一致"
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
                numbers = _ledger_numbers(row[4])
                assert numbers, f"{row[0]} 限定项缺计划 §7 归口编号"
                assert all(number in plan_ids for number in numbers), f"{row[0]} 归口编号不存在：{numbers}"
            if conclusion == "达标":
                done_count += 1
                done_ids.add(row[0])
            elif conclusion == "限定达标":
                limited_count += 1
            else:
                undone_count += 1
        assert done_count == 7 and limited_count == 3 and undone_count == 0, (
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
        row_04_2 = [row for row in rows if row[0] == "04-2"]
        assert len(row_04_2) == 1 and row_04_2[0][2] == "限定达标"
        assert "M13" in row_04_2[0][4] and "未达" in row_04_2[0][4], "04-2 限定行未写明 M13 未达"
        row_04_2_numbers = ConcurrentStableSet(_ledger_numbers(row_04_2[0][4]))
        for number in ("1", "2", "15", "16", "17", "18", "19", "20", "21"):
            assert number in row_04_2_numbers, f"04-2 限定归口编号不全：{row_04_2_numbers}"

    def test_legacy_ledger_has_owner(self) -> None:
        """计划 §7 台账 21 行逐条来源 + 归口，编号 1~21 连续、无无归口；报告引用同一台账并覆盖全部编号。"""
        text = _PLAN.read_text(encoding="utf-8")
        ledger = _section(text, "## 7.")
        rows = _table_rows(ledger)
        assert len(rows) == 21, f"计划 §7 台账应为 21 行，实际 {len(rows)}"
        assert "无归口" not in ledger.replace("无「无归口」", "").replace("无无归口", "")
        for row in rows:
            assert len(row) >= 4, row
            assert row[2] and row[3], row
            assert "无归口" not in row[3], row
        ids = ConcurrentStableList(row[0].strip("*") for row in rows)
        assert ids == ConcurrentStableList(str(number) for number in range(1, len(rows) + 1)), "台账编号应从 1 起连续"
        assert "已完成" in rows[2][3], rows[2]
        assert "已完成" in rows[13][3], rows[13]
        assert "04_02 已完成" in rows[12][3] and "慢 SQL" in rows[12][3], rows[12]
        assert ("推送" in rows[19][1] or "CI" in rows[19][1]) and "已完成" in rows[19][3], rows[19]
        assert "#2282" in rows[19][3], rows[19]
        assert "Redis" in rows[20][1] and "500" in rows[20][1], rows[20]
        report = _REPORT.read_text(encoding="utf-8")
        report_risk = _section(report, "## 7.")
        assert "唯一台账" in report_risk
        assert "21 行" in report_risk
        assert "无「无归口」" in report_risk
        for number in range(1, len(rows) + 1):
            assert f"#{number}" in report_risk or f"| {number} |" in report_risk, f"报告 §7 未覆盖台账编号 {number}"

    def test_stress_report_erratum_aligned(self) -> None:
        """压测报告 §9 归口编号与计划 §7 现行编号对齐；04_02 实施 / 测试记录收口登记齐备。"""
        stress = _STRESS_REPORT.read_text(encoding="utf-8")
        rows = _table_rows(_section(stress, "## 9."))
        by_id = {row[0].strip("*"): row for row in rows if row}
        expected = {
            "1": ("第 15 / 18 项", "第 16 项"),
            "2": ("第 15 / 18 项", "第 19 项"),
            "3": ("第 15 / 18 / 19 项", "第 16 项"),
            "4": ("第 15 / 18 项", "第 19 项"),
            "5": ("第 16 项", "第 17 项"),
            "11": ("第 17 项", "第 18 项"),
            "12": ("第 18 项", "第 19 项"),
        }
        for key, (needle, forbidden) in expected.items():
            assert key in by_id, f"压测报告 §9 缺第 {key} 行"
            owner = by_id[key][-1]
            assert needle in owner, f"压测报告 §9 第 {key} 行归口未对齐：{owner}"
            assert forbidden not in owner, f"压测报告 §9 第 {key} 行仍含错误编号：{owner}"
        assert "2026-12-27 06_01 收口勘误" in stress
        impl_section = _section(_STRESS_IMPL_0402.read_text(encoding="utf-8"), "## 7. 收口登记")
        assert impl_section, "04_02 实施记录缺 §7 收口登记节"
        impl_numbers = ConcurrentStableSet(_ledger_numbers(impl_section))
        for number in ("17", "18", "20", "21"):
            assert number in impl_numbers, f"04_02 实施记录收口登记缺编号：{number}"
        test_section = _section(_STRESS_TEST_0402.read_text(encoding="utf-8"), "## 9. 收口登记")
        assert test_section, "04_02 测试记录缺 §9 收口登记节"
        test_numbers = ConcurrentStableSet(_ledger_numbers(test_section))
        for number in ("17", "18", "20", "21"):
            assert number in test_numbers, f"04_02 测试记录收口登记缺编号：{number}"

    def test_requirement_and_task_docs_aligned(self) -> None:
        """任务书、需求 06-1、需求总览、阶段 README、任务域、计划含 10 条 / 6 域 / 10 行口径与报告索引。"""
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
            assert "10 条" in content, f"{name} 缺 10 条口径"
        for name, path in (("任务书", _TASK), ("需求 06-1", _REQ6), ("计划", _PLAN)):
            content = path.read_text(encoding="utf-8")
            assert "10 行" in content, f"{name} 缺 10 行门禁口径"
        for name, path in (
            ("需求 06-1", _REQ6),
            ("需求总览", _REQ_OVERVIEW),
            ("阶段 README", _README),
            ("任务域文档", _TASK_DOMAIN),
            ("计划", _PLAN),
        ):
            content = path.read_text(encoding="utf-8")
            assert "6 域" in content or "6 个需求域" in content, f"{name} 缺 6 域口径"
        for name, path in (("任务书", _TASK), ("阶段 README", _README), ("计划", _PLAN)):
            content = path.read_text(encoding="utf-8")
            assert "02_测试报告_性能加固与压测.md" in content, f"{name} 缺阶段测试报告索引"
        for name, path in (("任务书", _TASK), ("需求 06-1", _REQ6), ("计划", _PLAN)):
            content = path.read_text(encoding="utf-8")
            assert "test_m14_closure.py" in content, f"{name} 缺收口断言索引"
        for name, path in docs:
            content = path.read_text(encoding="utf-8")
            assert re.search(r"7\s*条?达标\s*\+\s*3\s*条?限定达标\s*\+\s*0\s*条?未达标", content), (
                f"{name} 缺需求三态 7 / 3 / 0 口径"
            )
            assert re.search(r"7\s*行?达标", content) and re.search(r"3\s*行?限定达标", content), (
                f"{name} 缺门禁 7 / 3 口径"
            )
            assert re.search(r"0\s*行?未达标", content), f"{name} 缺 0 未达标口径"
            assert "21 行" in content, f"{name} 缺 §7 台账 21 行口径"
        report = _REPORT.read_text(encoding="utf-8")
        assert "7 条达标 + 3 条限定达标 + 0 条未达标" in report
        assert "7 行达标（第 1、2、3、6、7、9、10 行）+ 3 行限定达标（第 4、5、8 行）+ 0 行未达标" in report
        assert "已完成 10 项，剩余 0 项" in _PLAN.read_text(encoding="utf-8")
        assert _DESIGN.is_file() and _IMPL_RECORD.is_file() and _TEST_RECORD.is_file()

    def test_evidence_links_parseable(self) -> None:
        """报告本地证据链接全部可解析；含收口断言 Kiwi 3668 且与测试文件标记一致。"""
        report = _REPORT.read_text(encoding="utf-8")
        assert "test_m14_closure.py" in report
        assert "3668" in report
        own = Path(__file__).resolve().read_text(encoding="utf-8")
        assert "pytest.mark.kiwi_id(3668)" in own
        links = ConcurrentStableList(re.findall(r"\[[^\]]+\]\(([^)]+)\)", report))
        assert links, "报告未发现证据链接"
        for raw in links:
            target = raw.strip().strip("<>").split("#", 1)[0]
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (_REPORT.parent / target).resolve()
            assert resolved.exists(), f"报告链接目标不存在：{target}"

    def test_report_boundaries_and_limitations(self) -> None:
        """报告边界回显完整；真实未执行项（promtool / EXPLAIN / 真机）如实登记，不写成已通过；推送与全量 CI 已闭环。"""
        report = _REPORT.read_text(encoding="utf-8")
        for needle in (
            "M13",
            "未达",
            "Socket.IO",
            "唯一台账",
            "计划 §7 第 1 / 2 项",
            "§7 第 20 项",
            "§7 第 21 项",
            "未执行",
            "阶段十三已归档结论",
            "全量 CI",
            "#2282",
            "7 行达标",
            "3 行限定达标",
        ):
            assert needle in report, f"报告缺边界 / 限制回显：{needle}"
        for item in ("promtool", "EXPLAIN", "真机"):
            assert item in report, f"报告缺未执行项登记：{item}"
        for done in ("全量测试", "推送", "全量 CI", "#2282", "success"):
            assert done in report, f"报告缺推送 / 全量 CI 已闭环回显：{done}"
        for forbidden in (
            "promtool 已验证",
            "真实 EXPLAIN 已通过",
            "三库真机压测已通过",
            "M13 达标",
        ):
            assert forbidden not in report, f"报告把未执行 / 未达项写成通过：{forbidden}"

    def test_closure_records_and_review(self) -> None:
        """实施 / 测试记录含批次记录、独立复核、偏差与遗留；测试记录含原型对照不适用理由与最终校验。"""
        impl = _IMPL_RECORD.read_text(encoding="utf-8")
        test_record = _TEST_RECORD.read_text(encoding="utf-8")
        for name, content in (("实施记录", impl), ("测试记录", test_record)):
            assert "批次" in content, f"{name} 缺批次记录"
            assert "偏差与遗留" in content, f"{name} 缺偏差与遗留"
            assert "独立复核" in content, f"{name} 缺独立复核记录"
        prototype_section = _section(test_record, "## 7. 原型对照结论")
        assert prototype_section and "不适用" in prototype_section and "未修改界面源码" in prototype_section, (
            "测试记录缺原型对照不适用理由"
        )
        assert "待独立复核后登记" not in test_record, "测试记录仍含未填写的独立复核占位"
        assert "待复核结果登记" not in test_record, "测试记录仍含未填写的复核结论占位"
        assert "12 passed" in test_record, "测试记录缺收口断言 12 passed 结果"
        assert "3668" in test_record

    def test_stage13_archived_conclusions_unchanged(self) -> None:
        """阶段十三已归档测试报告与计划关键结论保持原样，未被本阶段收口改动。"""
        report = _STAGE13_REPORT.read_text(encoding="utf-8")
        for needle in (
            "1 行达标（第 2 行）+ 9 行限定达标（第 1、3~10 行）+ 0 行未达标",
            "7 条达标 + 12 条限定达标 + 0 条未达标",
            "Kiwi 3658",
            "test_m13_closure.py",
        ):
            assert needle in report, f"阶段十三归档测试报告关键结论缺失 / 被修改：{needle}"
        plan = _STAGE13_PLAN.read_text(encoding="utf-8")
        for needle in (
            "已完成 19 项，剩余 0 项",
            "1 行达标（第 2 行）+ 9 行限定达标（第 1、3~10 行）+ 0 行未达标",
            "本表共 **18 行**",
            "3658",
        ):
            assert needle in plan, f"阶段十三归档计划关键结论缺失 / 被修改：{needle}"
        assert _REPO_ROOT.is_dir()
