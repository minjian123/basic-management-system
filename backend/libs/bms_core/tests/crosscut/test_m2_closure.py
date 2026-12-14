"""M2 阶段收口核对（Kiwi 3542）：门禁结论、域十六追加门禁、报告归档与状态一致性（文档断言）。

2026-12-14 重建说明：原用例（Kiwi 2188）在 `1cc647c20`（13_11 清空用例按结构范式重写）删除后未恢复；
本轮随「域十六 初始化数据与装载」收口按原四个断言面重建，并新增域十六追加门禁段与统计行断言。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3542)

_STAGE = Path(__file__).resolve().parents[5] / "bms文档" / "项目" / "02_后端基座与服务化地基"
_REPORT = _STAGE / "01_测试报告_后端基座与服务化地基.md"
_PLAN = _STAGE / "计划" / "01_计划_后端基座与服务化地基.md"
_TASK = (
    _STAGE
    / "任务"
    / "10_阶段验收"
    / "10_阶段验收_01_阶段验收门禁核对与测试报告"
    / "10_阶段验收_01_阶段验收门禁核对与测试报告.md"
)
_DOMAIN = _STAGE / "任务" / "10_阶段验收" / "10_阶段验收.md"

_GATES = ("S1", "S2", "S3", "S4", "S5", "S6", "S7")
"""服务化地基七项门禁（计划 §5 主表必须逐条在表）。"""

_DOMAIN16_REQ_IDS = ("16-1", "16-2", "16-3", "16-4", "16-5", "16-6")
"""域十六六条需求（计划 §5 追加门禁段必须逐条在表）。"""

_PENDING_MODULES = (
    "db.topology_migration",
    "db.sqlite",
    "testing.shared_db",
    "audit.verifier",
    "dashboard",
    "archive.executor",
)
"""域十六收口时保留的 6 条覆盖率挂账（追加门禁段须写明归口）。"""


def _table_rows(section: str, header: str) -> ConcurrentStableList[str]:
    """取 Markdown 表格数据行（去表头与分隔行）。

    Args:
        section: 片段文本。
        header: 表头首列名（如 `验收点` / `需求` / `编号`），用于剔除表头行。

    Returns:
        ConcurrentStableList[str]: 数据行列表。
    """
    return ConcurrentStableList(
        line
        for line in section.splitlines()
        if line.startswith("| ") and "---" not in line and not line.startswith(f"| {header} ")
    )


def _cells(row: str) -> ConcurrentStableList[str]:
    """拆分表格行单元格（去首尾竖线并去空白）。

    Args:
        row: 单行 Markdown 表格文本。

    Returns:
        ConcurrentStableList[str]: 单元格列表。
    """
    return ConcurrentStableList(cell.strip() for cell in row.strip().strip("|").split("|"))


def _row_ids(rows: ConcurrentStableList[str]) -> ConcurrentStableSet[str]:
    """取表格数据行的首列（任务编号）集合。

    Args:
        rows: 表格数据行。

    Returns:
        ConcurrentStableSet[str]: 编号集合。
    """
    return ConcurrentStableSet(row.strip("|").split("|")[0].strip() for row in rows)


def _gate_section() -> str:
    """取计划 §5 门禁章全文。

    Returns:
        str: 从「## 5. M2 验收门禁」到「## 6.」之间的文本。
    """
    plan_text = _PLAN.read_text(encoding="utf-8")
    return plan_text.split("## 5. M2 验收门禁", 1)[1].split("## 6.", 1)[0]


class TestM2Closure(UnitCase):
    """阶段二收口断言：门禁主表 / 域十六追加门禁 / 报告归档 / 计划与状态口径。"""

    def test_gate_table_keeps_historical_conclusions(self) -> None:
        """门禁主表 14 行历史结论不改：均有结论与证据索引，S1~S7 与里程碑对照在表。

        2026-12-14 口径：域十六以追加段扩展门禁面，历史 14 行结论与其「2026-09-24 达成」时点一律不改写。
        """
        gate_section = _gate_section()
        main_part = gate_section.split("**域十六追加门禁", 1)[0]
        gate_rows = _table_rows(main_part.split("**里程碑对照**", 1)[0], "验收点")
        assert len(gate_rows) == 14
        for row in gate_rows:
            cells = _cells(row)
            assert len(cells) == 3
            assert cells[1] != ""  # 对应任务非空
            evidence = cells[2]  # 达成路径（结论与证据）
            assert len(evidence) > 10
            assert evidence != "—"
        for gate in _GATES:
            assert f"**服务化地基 {gate} " in gate_section, f"门禁表缺 {gate} 行"
        assert "**里程碑对照**" in gate_section
        assert "2026-09-24 达成" in gate_section

    def test_gate_table_appends_domain16_conclusions(self) -> None:
        """域十六追加门禁段：六条需求逐条有结论与证据，6 条覆盖率挂账写明归口。

        追加段与 2026-09-24 主表并存（主表不改写），故断言段内 6 行、需求编号齐备、证据非空。
        """
        gate_section = _gate_section()
        assert "**域十六追加门禁" in gate_section, "计划 §5 缺域十六追加门禁段"
        domain_part = gate_section.split("**域十六追加门禁", 1)[1]
        rows = _table_rows(domain_part, "需求")
        assert len(rows) == len(_DOMAIN16_REQ_IDS)
        req_ids = ConcurrentStableList(_cells(row)[0].split(" ")[0] for row in rows)
        assert ConcurrentStableSet(req_ids) == ConcurrentStableSet(_DOMAIN16_REQ_IDS)
        for row in rows:
            cells = _cells(row)
            assert len(cells) == 3
            assert cells[1] != ""  # 对应任务非空
            assert len(cells[2]) > 10  # 结论与证据非空
            assert cells[2] != "—"
        for module in _PENDING_MODULES:
            assert module in domain_part, f"追加门禁段未写明挂账归口：{module}"
        assert "integration-dm8" in domain_part
        assert "独占库" in domain_part

    def test_stage_report_archived_with_sections(self) -> None:
        """阶段测试报告归档：六节 + 附录齐备，并含域十六收口追加段与执行数据。"""
        assert _REPORT.is_file()
        text = _REPORT.read_text(encoding="utf-8")
        for heading in (
            "用例执行统计",
            "缺陷统计",
            "覆盖率",
            "风险与遗留项",
            "复盘与经验教训",
            "附录 A",
        ):
            assert heading in text
        assert re.search(r"\d+ passed, \d+ skipped", text)
        assert "31 条需求" in text
        assert "2026-12-14" in text and "域十六" in text, "报告缺域十六收口追加段"

    def test_plan_closure_state(self) -> None:
        """计划收口状态：两表任务编号互斥、统计行按任务行实测自洽、甘特里程碑与报告引用齐备。"""
        text = _PLAN.read_text(encoding="utf-8")
        done_section = text.split("## 2. 已完成任务", 1)[1].split("## 3.", 1)[0]
        done_rows = _table_rows(done_section, "编号")
        todo_section = text.split("## 3. 剩余任务排期", 1)[1].split("## 4.", 1)[0]
        todo_rows = _table_rows(todo_section, "编号")
        assert done_rows, "已完成任务表不得为空"
        assert not (_row_ids(done_rows) & _row_ids(todo_rows)), "同一任务不得同时登记在已完成与剩余两表"
        assert "M2" in text and "milestone" in text
        hours = re.search(
            r"已完成\s*\*{0,2}(\d+)h\*{0,2}；剩余\s*\*{0,2}(\d+)h\*{0,2}.*?阶段合计\s*\*{0,2}(\d+)h\*{0,2}",
            text,
        )
        assert hours, "计划统计行应为「已完成 / 剩余 / 阶段合计」可校验形态"
        assert int(hours.group(1)) + int(hours.group(2)) == int(hours.group(3)), "统计行：已完成 + 剩余 应等于阶段合计"
        assert "01_测试报告_后端基座与服务化地基.md" in text

    def test_task_and_domain_status_consistent(self) -> None:
        """进度口径：任务文档 / 域总览不承载状态与完成日期，唯一落点为阶段计划表。"""
        task_text = _TASK.read_text(encoding="utf-8")
        assert not re.search(r"^\| 状态 \|", task_text, re.M), "任务文档不得承载状态字段（进度唯一落点为计划表）"
        assert not re.search(r"^\| 完成日期 \|", task_text, re.M), "任务文档不得承载完成日期（进度唯一落点为计划表）"
        domain_text = _DOMAIN.read_text(encoding="utf-8")
        assert not re.search(r"\|\s*01\s*\|[^|]*\|[^|]*\|\s*已完成\s*\|", domain_text), (
            "域总览子任务表不得承载状态列（进度唯一落点为计划表）"
        )
        plan_text = _PLAN.read_text(encoding="utf-8")
        assert re.search(r"^\| 10_01 \|[^|]*\|[^|]*\| 2026-09-24 \|", plan_text, re.M), (
            "阶段计划表须登记 10_01 已完成与完成日期（域十六收口回写不改该行时点）"
        )
