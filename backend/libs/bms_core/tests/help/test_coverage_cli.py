"""帮助覆盖率台账 CLI（Kiwi 3534）：会话注入后的纯函数与输出。

口径（16-2 详设 §5）：基座模块不再自建引擎，只接收会话；本用例用空快照验证
参数解析、豁免 / 基线读取、渲染与退出码推导，不连平台库。
"""

# pyright: reportPrivateUsage=false
# 理由：`_parse_as_of` 是 CLI 参数的纯解析助手，公共入口只经 main / build_ledger。

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.help import coverage_cli as module
from bms_core.help.coverage import HELP_COVERAGE_SCHEMA_VERSION, HelpCoverageSnapshot
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3534)


def _empty_snapshot() -> HelpCoverageSnapshot:
    """空快照（所有集合为空；台账缺口由引擎按空集推导）。"""
    return HelpCoverageSnapshot(
        actions=ConcurrentStableFrozenList(),
        menus=ConcurrentStableFrozenList(),
        modules=ConcurrentStableFrozenList(),
        reference_rows=ConcurrentStableFrozenList(),
        action_fallbacks=ConcurrentStableFrozenList(),
        anchors=ConcurrentStableFrozenList(),
        business_codes_with_permission=ConcurrentStableFrozenList(),
    )


def _baseline_text() -> str:
    """合法的最小基线台账（供 `--baseline` 解析）。"""
    return json.dumps(
        {
            "schema_version": HELP_COVERAGE_SCHEMA_VERSION,
            "kind": "help-coverage",
            "as_of": "2026-01-01",
            "summary": {"action": {"coverage": 0}, "menu": {"coverage": 0}},
            "units": [],
        },
        ensure_ascii=False,
    )


class TestHelpCoverageCli(UnitCase):
    """参数解析、台账构建与输出。"""

    def _patch_snapshot(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """把快照读取替换为空快照（不连库）。"""

        async def _load(session: object) -> HelpCoverageSnapshot:
            del session
            return _empty_snapshot()

        monkeypatch.setattr(module, "load_help_coverage_snapshot", _load)

    async def test_build_ledger_with_as_of_and_strict(self) -> None:
        """`--as-of` 与 `--strict` 进入台账与返回值。"""
        self._patch_snapshot(self.monkeypatch)
        args = module.build_parser().parse_args(ConcurrentStableList(("--as-of", "2026-01-02", "--strict")))
        ledger, strict = await module.build_ledger(None, args)  # type: ignore[arg-type]
        assert ledger.as_of == date(2026, 1, 2)
        assert strict is True
        assert ledger.baseline_diff is None

    async def test_build_ledger_rejects_baseline_with_filters(self) -> None:
        """`--baseline` 与过滤参数同用 → ValueError（对比须全量口径）。"""
        self._patch_snapshot(self.monkeypatch)
        baseline = self.workdir / "baseline.json"
        baseline.write_text(_baseline_text(), encoding="utf-8")
        args = module.build_parser().parse_args(
            ConcurrentStableList(("--baseline", str(baseline), "--product-key", "bms"))
        )
        with pytest.raises(ValueError, match="不能与过滤参数同用"):
            await module.build_ledger(None, args)  # type: ignore[arg-type]

    async def test_build_ledger_reads_baseline(self) -> None:
        """`--baseline` 读取 JSON 并挂到台账（无过滤参数）。"""
        self._patch_snapshot(self.monkeypatch)
        baseline = self.workdir / "baseline.json"
        baseline.write_text(_baseline_text(), encoding="utf-8")
        args = module.build_parser().parse_args(ConcurrentStableList(("--baseline", str(baseline))))
        ledger, _ = await module.build_ledger(None, args)  # type: ignore[arg-type]
        assert ledger.baseline_diff is not None

    def test_parse_as_of_rejects_invalid_date(self) -> None:
        """`--as-of` 非法日期 → ValueError。"""
        with pytest.raises(ValueError, match="YYYY-MM-DD"):
            module._parse_as_of("2026/01/02")  # pyright: ignore[reportPrivateUsage]

    def test_render_output_writes_file(self) -> None:
        """渲染结果同时打印与落文件。"""
        args = module.build_parser().parse_args(
            ConcurrentStableList(("--format", "json", "--output", str(self.workdir / "out.json")))
        )
        args.as_of = "2026-01-02"
        ledger = module.build_help_coverage_ledger(_empty_snapshot(), as_of=date(2026, 1, 2))
        rendered = module.render_output(ledger, args)
        target = Path(args.output)
        assert target.read_text(encoding="utf-8") == rendered
        assert "help-coverage" in rendered

    def test_exit_code_only_blocks_in_strict_mode(self) -> None:
        """非强档恒 0；强档且阻断时 1（判定函数可注入验证）。"""
        ledger = module.build_help_coverage_ledger(_empty_snapshot(), as_of=date(2026, 1, 2))
        assert module.exit_code(ledger, strict=False) == 0

        def _blocked(_ledger: object) -> bool:
            del _ledger
            return True

        self.monkeypatch.setattr(module, "ledger_is_blocked", _blocked)
        assert module.exit_code(ledger, strict=True) == 1
