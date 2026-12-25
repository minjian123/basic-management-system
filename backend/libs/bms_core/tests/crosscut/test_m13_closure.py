"""阶段十三（分布式与监控）收口断言（08_01，Kiwi 3658）：门禁 / 需求逐条结论 / 报告与台账 / 口径对齐。

文档断言（不接库、不起服务）：盯住「计划 §5 门禁 10 行与报告 §5 同构、19 条需求逐条三态、
遗留台账 18 行无无归口、报告八节 + 三附录齐备、口径已回写、证据路径可解析、任务调度页原型对照与一致性实体」。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3658)

_PROJECT = Path(__file__).resolve().parents[5] / "bms文档" / "项目" / "13_分布式与监控"
_REPO_ROOT = _PROJECT.parents[2]
_REPORT = _PROJECT / "01_测试报告_分布式与监控.md"
_PLAN = _PROJECT / "计划" / "01_计划_分布式与监控.md"
_TASK_DIR = _PROJECT / "任务" / "08_阶段验收与测试报告" / "08_阶段验收与测试报告_01_阶段十三验收与测试报告"
_TASK = _TASK_DIR / "08_阶段验收与测试报告_01_阶段十三验收与测试报告.md"
_IMPL_RECORD = _TASK_DIR / "实施" / "01_实施记录_08_01_阶段十三验收与测试报告.md"
_TEST_RECORD = _TASK_DIR / "测试" / "01_测试记录_08_01_阶段十三验收与测试报告.md"
_REQ8 = _PROJECT / "需求" / "08_需求_阶段验收与测试报告.md"
_REQ_OVERVIEW = _PROJECT / "需求" / "00_需求_分布式与监控.md"
_README = _PROJECT / "README.md"
_TASK_DOMAIN = _PROJECT / "任务" / "08_阶段验收与测试报告" / "08_阶段验收与测试报告.md"
_PROTOTYPE_RECORD = (
    _PROJECT
    / "任务"
    / "06_任务调度与页面"
    / "06_任务调度与页面_01_任务调度页面原型与种子"
    / "测试"
    / "01_测试记录_06_01_任务调度页面原型与种子.md"
)

_EXPECTED_REQ_IDS = (
    "01-1",
    "01-2",
    "01-3",
    "02-1",
    "02-2",
    "02-3",
    "02-4",
    "03-1",
    "03-2",
    "04-1",
    "05-1",
    "05-2",
    "05-3",
    "06-1",
    "07-1",
    "07-2",
    "07-3",
    "07-4",
    "08-1",
)
_DONE_REQ_IDS = ("01-1", "01-2", "02-1", "02-2", "02-4", "05-2", "08-1")
_LIMITED_REQ_IDS = ("01-3", "02-3", "03-1", "03-2", "04-1", "05-1", "05-3", "06-1", "07-1", "07-2", "07-3", "07-4")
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


class TestM13Closure(UnitCase):
    """阶段十三收口断言。"""

    def test_plan_gate_table_has_ten_rows_and_conclusions(self) -> None:
        """计划 §5 门禁表恰 10 行；1 行达标 + 9 行限定达标；限定行写明归口且编号存在 §7；含达成日期。"""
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
                numbers = re.findall(r"第\s*(\d+)\s*项", row[-1])
                assert numbers, f"门禁行缺 §7 归口编号：{row[0]}"
                assert all(number in ledger_ids for number in numbers), (row[0], numbers)
        assert statuses.count("达标") == 1 and statuses.count("限定达标") == 9 and statuses.count("未达标") == 0
        for index, row in enumerate(rows, start=1):
            expected = "达标" if index == 2 else "限定达标"
            assert _gate_status(row[-1]) == expected, (index, row[-1])
        assert "第 1、3~10 行" in gate, "门禁对照缺限定行号列举"
        assert "第 1~7、9、10 行" not in gate, "门禁对照限定行号列举错误"
        assert "2026-12-25" in gate, "计划 §5 缺达成日期"
        assert "**门禁对照**" in gate

    def test_plan_closure_state(self) -> None:
        """计划头部计数与 §2 行数一致；§3 无剩余任务；含 08_01 已完成行。"""
        text = _PLAN.read_text(encoding="utf-8")
        match = re.search(r"已完成\s*(\d+)\s*项，剩余\s*(\d+)\s*项", text)
        assert match is not None, "计划头部缺完成计数"
        done = int(match.group(1))
        remaining = int(match.group(2))
        done_rows = _table_rows(_section(text, "## 2."))
        todo_rows = _table_rows(_section(text, "## 3."))
        assert done == 19 and done == len(done_rows), f"头部已完成 {done} ≠ §2 行数 {len(done_rows)}"
        assert remaining == 0, f"剩余任务应为 0，实际 {remaining}"
        assert not todo_rows, f"§3 应为空，实际 {len(todo_rows)} 行"
        hit = [row for row in done_rows if row and row[0] == "08_01"]
        assert len(hit) == 1, "§2 缺 08_01 已完成行"
        assert "2026-12-25" in hit[0][2], "08_01 完成日期应为 2026-12-25"

    def test_report_sections_and_structure(self) -> None:
        """报告归档且八节 + 三附录齐备；头部含 19 条需求 / 8 域 / 19 项。"""
        text = _REPORT.read_text(encoding="utf-8")
        for needle in ("19 条需求", "8 域", "19 项", "第 1、3~10 行"):
            assert needle in text, f"报告头部缺：{needle}"
        assert "第 1~7、9、10 行" not in text, "报告含错误限定行号列举"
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
        """报告附录 B 恰含 19 条需求，结论三态、无待定；限定项写明限定与 §7 归口；§1 三态计数一致。"""
        text = _REPORT.read_text(encoding="utf-8")
        rows = _table_rows(_section(text, "## 附录 B"))
        assert len(rows) == 19, f"附录 B 应 19 行，实际 {len(rows)}"
        ids = ConcurrentStableSet(row[0] for row in rows)
        assert ids == ConcurrentStableSet(_EXPECTED_REQ_IDS), "附录 B 需求编号与现行 19 条不一致"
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
                numbers = re.findall(r"第\s*(\d+)\s*项", row[4])
                assert numbers, f"{row[0]} 限定项缺计划 §7 归口编号"
                assert all(number in plan_ids for number in numbers), f"{row[0]} 归口编号不存在：{numbers}"
            if conclusion == "达标":
                done_count += 1
                done_ids.add(row[0])
            elif conclusion == "限定达标":
                limited_count += 1
            else:
                undone_count += 1
        assert done_count == 7 and limited_count == 12 and undone_count == 0, (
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
        """计划 §7 台账 18 行逐条来源 + 归口，编号 1~18 连续、无无归口条目；报告引用同一台账并覆盖全部编号。"""
        text = _PLAN.read_text(encoding="utf-8")
        ledger = _section(text, "## 7.")
        rows = _table_rows(ledger)
        assert len(rows) == 18, f"计划 §7 台账应为 18 行，实际 {len(rows)}"
        assert "无归口" not in ledger.replace("无「无归口」", "").replace("无无归口", "")
        for row in rows:
            assert len(row) >= 4, row
            assert row[2] and row[3], row
            assert "无归口" not in row[3], row
        ids = ConcurrentStableList(row[0].strip("*") for row in rows)
        assert ids == ConcurrentStableList(str(number) for number in range(1, len(rows) + 1)), "台账编号应从 1 起连续"
        assert "自动缺陷" in rows[12][1], rows[12]
        assert ("契约" in rows[14][1] or "contract_gate" in rows[14][1]) and (
            "推送" in rows[14][3] or "CI" in rows[14][3]
        ), rows[14]
        assert "CI" in rows[15][1] and ("触发" in rows[15][1] or "全量" in rows[15][1]), rows[15]
        assert "治理脚本" in rows[16][1], rows[16]
        assert "观察" in rows[17][1], rows[17]
        report = _REPORT.read_text(encoding="utf-8")
        report_risk = _section(report, "## 7.")
        assert "唯一台账" in report_risk
        assert f"{len(rows)} 行" in report_risk
        assert "无「无归口」" in report_risk
        for number in range(1, len(rows) + 1):
            assert f"#{number}" in report_risk or f"| {number} |" in report_risk, f"报告 §7 未覆盖台账编号 {number}"

    def test_help_coverage_appendix(self) -> None:
        """报告附录 C 含 2026-12-25 台账快照、对账与强档结果；测试记录含生成命令。"""
        report = _REPORT.read_text(encoding="utf-8")
        appendix = _section(report, "## 附录 C")
        for needle in (
            "帮助覆盖率台账（2026-12-25）",
            "动作（按钮） | 57 | 57 | 0 | 0 | 100.0% | 100.0%",
            "菜单（功能菜单） | 29 | 29 | 0 | 0 | 100.0% | 100.0%",
            "| platform/monitor | 2/2 | 2/2 |",
            "| platform/backup | 3/3 | 1/1 |",
            "| platform/task | 3/3 | 1/1 |",
            "豁免：生效 0 / 过期 0 / 陈旧 0。",
            "对账",
            "强档",
            "退出码 **0**",
            "100.0%",
        ):
            assert needle in appendix, f"附录 C 缺：{needle}"
        appendix_a = _section(report, "## 附录 A")
        for needle in (
            "pytest libs/bms_core/tests/crosscut/test_m13_closure.py",
            "ops.help_coverage",
            "kiwi.py register",
            "ops.check_tables --offline",
        ):
            assert needle in appendix_a, f"附录 A 缺复现命令：{needle}"
        test_record = _TEST_RECORD.read_text(encoding="utf-8")
        assert "ops.help_coverage" in test_record
        assert "2026-12-25" in test_record

    def test_requirement_and_task_docs_aligned(self) -> None:
        """任务书、需求 08-1、需求总览、阶段 README、任务域与计划含 19 条 / 10 行口径与报告索引。"""
        docs = (
            ("任务书", _TASK),
            ("需求 08-1", _REQ8),
            ("需求总览", _REQ_OVERVIEW),
            ("阶段 README", _README),
            ("任务域文档", _TASK_DOMAIN),
            ("计划", _PLAN),
        )
        for name, path in docs:
            content = path.read_text(encoding="utf-8")
            assert "19 条" in content, f"{name} 缺 19 条口径"
        for name, path in (("任务书", _TASK), ("需求 08-1", _REQ8), ("计划", _PLAN)):
            content = path.read_text(encoding="utf-8")
            assert "10 行" in content or "十行" in content, f"{name} 缺 10 行门禁口径"
        readme = _README.read_text(encoding="utf-8")
        assert "01_测试报告_分布式与监控.md" in readme
        assert "08_01" in readme or "收口" in readme
        task = _TASK.read_text(encoding="utf-8")
        assert "01_测试报告_分布式与监控.md" in task
        assert "test_m13_closure.py" in task

    def test_evidence_links_parseable(self) -> None:
        """报告本地证据链接全部可解析；含收口断言 Kiwi 3658 且与测试文件标记一致。"""
        report = _REPORT.read_text(encoding="utf-8")
        assert "test_m13_closure.py" in report
        assert "3658" in report
        own = Path(__file__).resolve().read_text(encoding="utf-8")
        assert "pytest.mark.kiwi_id(3658)" in own
        links = ConcurrentStableList(re.findall(r"\[[^\]]+\]\(([^)]+)\)", report))
        assert links, "报告未发现证据链接"
        for raw in links:
            target = raw.strip().strip("<>").split("#", 1)[0]
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (_REPORT.parent / target).resolve()
            assert resolved.exists(), f"报告链接目标不存在：{target}"

    def test_ui_prototype_and_consistency_section(self) -> None:
        """报告 §6 含任务调度页原型对照结论与截图索引；附录 C.2 含一致性摘要；关键实体文件存在。"""
        report = _REPORT.read_text(encoding="utf-8")
        ui = _section(report, "## 6.")
        for needle in (
            "任务调度页",
            "15_任务调度",
            "02_任务调度页.html",
            "10 项",
            "截图",
            "阶段十五",
            "计划 §7 第 1 项",
            "原型对照结论",
        ):
            assert needle in ui, f"报告 §6 缺：{needle}"
        prototype_records = _table_rows(_section(_PROTOTYPE_RECORD.read_text(encoding="utf-8"), "## 5. 原型对照结论"))
        numbered = [row for row in prototype_records if row and row[0] in {str(i) for i in range(1, 11)}]
        assert len(numbered) == 10, f"06_01 原型对照项应为 10 项，实际 {len(numbered)}"
        appendix_c = _section(report, "## 附录 C")
        for needle in (
            "C.2 收口一致性核对摘要",
            "数据库节点 23 / 24 / 32 与两张表文件",
            "契约快照 / 前端类型",
            "服务目录 / 领域布局",
            "事件契约快照",
            "种子清单与 SQL",
            "帮助覆盖率台账",
        ):
            assert needle in appendix_c, f"附录 C.2 缺：{needle}"
        entities = (
            _REPO_ROOT / "bms文档" / "设计" / "数据库设计" / "23_数据库设计_系统监控.md",
            _REPO_ROOT / "bms文档" / "设计" / "数据库设计" / "24_数据库设计_任务调度.md",
            _REPO_ROOT / "bms文档" / "设计" / "数据库设计" / "32_数据库设计_备份管理.md",
            _REPO_ROOT / "bms文档" / "设计" / "数据库设计" / "数据表设计" / "sys_backup_task.md",
            _REPO_ROOT / "bms文档" / "设计" / "数据库设计" / "数据表设计" / "sys_backup_log.md",
            _REPO_ROOT / "deploy" / "contracts" / "platform.json",
            _REPO_ROOT / "frontend" / "packages" / "api_types" / "src" / "platform.ts",
            _REPO_ROOT / "deploy" / "registry" / "platform.toml",
            _REPO_ROOT / "deploy" / "boundaries" / "domain_layout.json",
            _REPO_ROOT / "deploy" / "events" / "contracts.json",
            _REPO_ROOT / "deploy" / "initdata" / "platform" / "platform" / "seed-menu.toml",
        )
        for entity in entities:
            assert entity.is_file(), f"收口一致性实体缺失：{entity.relative_to(_REPO_ROOT)}"

    def test_boundary_and_closure_records(self) -> None:
        """报告边界回显完整；实施 / 测试记录含批次记录、独立复核、偏差与遗留；测试记录含原型不适用理由。"""
        report = _REPORT.read_text(encoding="utf-8")
        for needle in (
            "阶段十五",
            "工作流实例与任务归档",
            "前端模块观测真实后端上报通道",
            "阶段十计划 §7 第 8 项",
            "阶段二计划 §7 第 10 项",
            "产品自持任务 handler",
            "部署阶段",
            "真机三库",
            "手册真机实测",
        ):
            assert needle in report, f"报告缺边界回显：{needle}"
        impl = _IMPL_RECORD.read_text(encoding="utf-8")
        test_record = _TEST_RECORD.read_text(encoding="utf-8")
        for name, content in (("实施记录", impl), ("测试记录", test_record)):
            assert "批次" in content, f"{name} 缺批次记录"
            assert "偏差与遗留" in content, f"{name} 缺偏差与遗留"
            assert "独立复核" in content, f"{name} 缺独立复核记录"
            assert "4 项阻断" in content, f"{name} 缺独立复核实际发现登记"
        prototype_section = _section(test_record, "## 7. 原型对照结论")
        assert prototype_section and "不适用" in prototype_section and "未修改界面源码" in prototype_section, (
            "测试记录缺原型对照不适用理由"
        )
