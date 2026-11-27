"""覆盖率入口守卫（Kiwi 2404）：允许 / 拒绝两路，以及配置缺失时的宽容口径。

重写口径：守卫的价值是「违规立即终止、不跑任何用例」，因此拒绝路径必须断言
`pytest.exit` 与退出码；而配置读不到时**不误伤**（跳过落点校验）也要钉住。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing import coverage_guard
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2404)


class _Params:
    """`pytest.InvocationParams` 的最小替身。"""

    def __init__(self, args: ConcurrentStableList[str]) -> None:
        """保存命令行参数。"""
        self.args = args


class _Config:
    """`pytest.Config` 的最小替身（只用到 `invocation_params`）。"""

    def __init__(self, *args: str) -> None:
        """按参数构造：`"<missing>"` 表示没有 `invocation_params`。"""
        self.invocation_params: Any = None if args == ("<missing>",) else _Params(ConcurrentStableList(args))


class TestExpectedDataDir(UnitCase):
    """合法落点：只认 `[coverage].data_file` 的父目录。"""

    async def test_reads_repo_config(self) -> None:
        """真实仓配置：落点目录 = `[coverage].data_file` 的父目录。"""
        expected = coverage_guard.expected_data_dir()

        assert expected is not None
        assert expected.name == "coverage"
        assert expected.parent.name == ".cache"

    async def test_none_without_config(self) -> None:
        """配置缺失 → None（跳过落点校验，不误伤单仓 CI）。"""
        self._pin_repo_root()

        assert coverage_guard.expected_data_dir() is None

    async def test_none_on_broken_toml(self) -> None:
        """配置解析失败 → None：读不了配置就不做落点判定。"""
        config = self._pin_repo_root()
        config.write_text("[coverage\nbroken =", encoding="utf-8")

        assert coverage_guard.expected_data_dir() is None

    async def test_none_without_data_file(self) -> None:
        """`[coverage]` 段在但没写 `data_file` → None。"""
        config = self._pin_repo_root()
        config.write_text("[coverage]\nfail_under = 100\n", encoding="utf-8")

        assert coverage_guard.expected_data_dir() is None

    def _pin_repo_root(self) -> Path:
        """把守卫的仓根指到用例临时目录，返回其下的 `engkit.toml` 路径。"""
        self.monkeypatch.setattr(coverage_guard, "_REPO_ROOT", self.workdir)
        return self.workdir / "engkit.toml"


class TestArgumentScan(UnitCase):
    """命令行参数扫描：`--cov*` 全变体命中。"""

    async def test_args_of_handles_missing_invocation_params(self) -> None:
        """没有 `invocation_params`（嵌入式调用）时返回空清单，不抛错。"""
        assert tuple(coverage_guard._args_of(_Config("<missing>"))) == ()  # pyright: ignore[reportPrivateUsage]
        assert tuple(coverage_guard._args_of(_Config())) == ()  # pyright: ignore[reportPrivateUsage]
        assert tuple(coverage_guard._args_of(_Config("-q", "--cov=x"))) == ("-q", "--cov=x")  # pyright: ignore[reportPrivateUsage]

    async def test_forbidden_args_matches_every_cov_variant(self) -> None:
        """`--cov` 前缀覆盖 `--cov=` / `--cov-report` / `--cov-fail-under` 等全部变体。"""
        config = _Config(
            "-q", "--cov=bms_core", "--cov-report=term", "--cov-config=x", "--cov-fail-under=1", "--cov-json"
        )

        hits = coverage_guard._forbidden_args(config)  # pyright: ignore[reportPrivateUsage]

        assert tuple(hits) == (
            "--cov=bms_core",
            "--cov-report=term",
            "--cov-config=x",
            "--cov-fail-under=1",
            "--cov-json",
        )


class TestAssertEntrypoint(UnitCase):
    """入口校验：放行、拒绝、逃生口三条路。"""

    async def test_allows_clean_run(self) -> None:
        """无违规参数、无落点错位：直接放行。"""
        expected = self.workdir / ".cache" / "coverage"
        expected.mkdir(parents=True)
        self.monkeypatch.setattr(coverage_guard, "_REPO_ROOT", self.workdir)
        (self.workdir / "engkit.toml").write_text(
            '[coverage]\ndata_file = ".cache/coverage/.coverage"\n', encoding="utf-8"
        )
        self.monkeypatch.delenv("CI", raising=False)
        self.monkeypatch.delenv(coverage_guard._BYPASS_ENV, raising=False)  # pyright: ignore[reportPrivateUsage]
        self.monkeypatch.setenv("BMS_COVERAGE_DATA", str(expected / ".coverage"))

        coverage_guard.assert_entrypoint(_Config("-q"))

    async def test_rejects_manual_cov(self) -> None:
        """命中 `--cov*`：立即终止（退出码 2），提示走 `coverage_report.py`。"""
        self.monkeypatch.setattr(coverage_guard, "_REPO_ROOT", self.workdir)
        self.monkeypatch.delenv("CI", raising=False)
        self.monkeypatch.delenv(coverage_guard._BYPASS_ENV, raising=False)  # pyright: ignore[reportPrivateUsage]

        with pytest.raises(pytest.exit.Exception) as excinfo:
            coverage_guard.assert_entrypoint(_Config("--cov=bms_core"))

        assert excinfo.value.returncode == 2
        assert "coverage_report.py" in str(excinfo.value)

    async def test_rejects_misplaced_data_file(self) -> None:
        """落点不在 `[coverage].data_file` 目录：立即终止，并给出唯一合法目录。"""
        self.monkeypatch.setattr(coverage_guard, "_REPO_ROOT", self.workdir)
        (self.workdir / "engkit.toml").write_text(
            '[coverage]\ndata_file = ".cache/coverage/.coverage"\n', encoding="utf-8"
        )
        self.monkeypatch.delenv("CI", raising=False)
        self.monkeypatch.delenv(coverage_guard._BYPASS_ENV, raising=False)  # pyright: ignore[reportPrivateUsage]
        self.monkeypatch.setenv("COVERAGE_FILE", str(self.workdir / "elsewhere" / ".coverage"))

        with pytest.raises(pytest.exit.Exception) as excinfo:
            coverage_guard.assert_entrypoint(_Config())

        assert excinfo.value.returncode == 2
        assert "覆盖率落点错位" in str(excinfo.value)

    async def test_skips_checks_when_bypassed(self) -> None:
        """逃生口与 CI 环境放行：CI 需要 `--cov-json` 产出显式证据。"""
        self.monkeypatch.setenv(coverage_guard._BYPASS_ENV, "1")  # pyright: ignore[reportPrivateUsage]
        coverage_guard.assert_entrypoint(_Config("--cov=bms_core"))

        self.monkeypatch.delenv(coverage_guard._BYPASS_ENV)  # pyright: ignore[reportPrivateUsage]
        self.monkeypatch.setenv("CI", "1")
        coverage_guard.assert_entrypoint(_Config("--cov=bms_core"))

    async def test_misplaced_envs_is_empty_without_config(self) -> None:
        """配置缺失时不做落点判定（即使环境变量指到别处）。"""
        self.monkeypatch.setattr(coverage_guard, "_REPO_ROOT", self.workdir)
        self.monkeypatch.setenv("BMS_COVERAGE_DATA", str(self.workdir / "anywhere" / ".coverage"))

        assert tuple(coverage_guard._misplaced_envs()) == ()  # pyright: ignore[reportPrivateUsage]
