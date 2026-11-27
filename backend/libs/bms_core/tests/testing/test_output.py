"""输出捕获与 CLI 调用（Kiwi 2317）。

重写口径：属**纯单元**（捕获输出 + 子进程），不碰共享库；失败信息必须能自证（带实际输出尾部）。
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from bms_core.testing import CliResult, assert_exit, assert_output, run_cli, stderr_text, stdout_text
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2317)


class TestCapturedOutput(UnitCase):
    """stdout / stderr 分流读取与包含断言。"""

    async def test_stdout_and_stderr_are_read_separately(self) -> None:
        """stdout / stderr 分流读取：一次 `readouterr` 同时拿到两路。"""
        print("out-line")
        print("err-line", file=sys.stderr)

        assert stdout_text(self.capsys).strip() == "out-line"
        assert stderr_text(self.capsys).strip() == "err-line"

    async def test_assert_output_contains_and_not_contains(self) -> None:
        """断言：包含通过；不包含被违反时抛出，并在消息里带出实际输出。"""
        print("ok-marker")
        assert_output(self.capsys, contains="ok-marker", not_contains="boom")

        print("boom")
        with pytest.raises(AssertionError) as excinfo:
            assert_output(self.capsys, not_contains="boom")
        assert "boom" in str(excinfo.value)

    async def test_assert_output_without_conditions_does_not_consume(self) -> None:
        """空条件：不读取缓冲（短路），后续仍能读到本次输出。"""
        print("keep-me")

        assert_output(self.capsys)

        assert stdout_text(self.capsys).strip() == "keep-me"

    async def test_missing_marker_reports_tail(self) -> None:
        """缺片段：消息里必须带「实际输出（尾 N 行）」，否则只看到 missing 无法定位。"""
        print("actual")

        with pytest.raises(AssertionError) as excinfo:
            assert_output(self.capsys, contains="missing-marker")

        message = str(excinfo.value)
        assert "missing-marker" in message
        assert "实际输出" in message


class TestCliRunner(UnitCase):
    """CLI 调用：退出码 / 输出 / 超时 / 尾部合并。"""

    async def test_run_cli_returns_output_and_exit_code(self) -> None:
        """CLI：`-c` 片段执行，输出与退出码都回传（成功 / 非零各一次）。"""
        ok = run_cli("-c", "print('cli-ok')")
        assert ok.ok
        assert ok.exit_code == 0
        assert "cli-ok" in ok.stdout

        failed = run_cli("-c", "raise SystemExit(3)")
        assert failed.exit_code == 3
        assert failed.ok is False

    async def test_assert_exit_matches_and_mismatches(self) -> None:
        """退出码断言：相符静默；不符抛出且消息带实际值。"""
        assert_exit(CliResult(exit_code=0, stdout="", stderr=""))

        with pytest.raises(AssertionError) as excinfo:
            assert_exit(CliResult(exit_code=2, stdout="", stderr="boom"), 0)
        assert "2" in str(excinfo.value)

    async def test_cli_result_tail_merges_and_truncates(self) -> None:
        """尾部：stdout / stderr 先合并再取末 N 行；请求行数多于实际行数时返回全部。"""
        result = CliResult(exit_code=1, stdout="a\nb\n", stderr="c\n")

        assert result.tail(2) == "b\nc"
        assert result.tail(99) == "a\nb\nc"

    async def test_run_cli_timeout_raises(self) -> None:
        """超时：到点抛 `TimeoutExpired`（防测试里挂死）。"""
        with pytest.raises(subprocess.TimeoutExpired):
            run_cli("-c", "import time; time.sleep(2)", timeout=0.05)
