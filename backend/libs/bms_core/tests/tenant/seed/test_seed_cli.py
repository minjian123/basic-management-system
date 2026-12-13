"""种子统一编排 CLI（Kiwi 3534）：新参数透传、dry-run 文案与退出码。

CLI 是薄客户端：本用例只验参数解析、请求体与退出码映射，不真正发 HTTP。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.tenant.seed import cli as module
from bms_core.tenant.seed import orchestrator
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3534)


class TestSeedPlatformCli(UnitCase):
    """`ops.seed_platform` 的参数与退出码。"""

    def _run(self, argv: Any, *, data: ConcurrentStableDict[str, Any] | None = None) -> tuple[int, Any]:
        """执行 CLI，拦截 HTTP 调用并返回（退出码, 请求体）。"""
        captured: ConcurrentStableDict[str, Any] = ConcurrentStableDict()

        def _call(base_url: str, body: ConcurrentStableDict[str, Any]) -> ConcurrentStableDict[str, Any]:
            captured.set("base_url", base_url)
            captured.set("body", body)
            return data if data is not None else ConcurrentStableDict({"exitCode": 0})

        self.monkeypatch.setattr(module, "_call", _call)
        code = module.main(argv)
        return code, captured

    def test_new_filters_are_passed_through(self) -> None:
        """`--env` / `--kind` / `--owner-level` / `--with-demo` 进入请求体。"""
        code, captured = self._run(
            ConcurrentStableList(
                (
                    "--tenant",
                    "demo",
                    "--env",
                    "test",
                    "--kind",
                    "tenant",
                    "--kind",
                    "platform",
                    "--owner-level",
                    "platform",
                    "--with-demo",
                    "--dry-run",
                )
            )
        )
        assert code == 0
        body = captured.get("body")
        assert body["tenant"] == "demo"
        assert body["environment"] == "test"
        assert list(body["kinds"]) == ["tenant", "platform"]
        assert list(body["owner_levels"]) == ["platform"]
        assert body["with_demo"] is True
        assert body["dry_run"] is True

    def test_environment_defaults_to_bms_env(self) -> None:
        """未给 `--env` 时取 `BMS_ENV`。"""
        self.monkeypatch.setenv("BMS_ENV", "prod")
        _, captured = self._run(ConcurrentStableList())
        assert captured.get("body")["environment"] == "prod"

    def test_environment_falls_back_to_settings(self) -> None:
        """进程未设 `BMS_ENV` 时回退配置 `app.env`（不再留空）。"""
        self.monkeypatch.delenv("BMS_ENV", raising=False)
        self.monkeypatch.setattr(orchestrator, "get_settings", lambda: SimpleNamespace(app=SimpleNamespace(env="test")))
        _, captured = self._run(ConcurrentStableList())
        assert captured.get("body")["environment"] == "test"

    def test_dry_run_is_read_only_by_default(self) -> None:
        """未给 `--dry-run` 时请求体为 False（执行档）。"""
        _, captured = self._run(ConcurrentStableList())
        assert captured.get("body")["dry_run"] is False

    def test_exit_codes_are_propagated(self) -> None:
        """服务返回的退出码原样透出（0/1/2/3）。"""
        for expected in (0, 1, 2, 3):
            code, _ = self._run(ConcurrentStableList(), data=ConcurrentStableDict({"exitCode": expected}))
            assert code == expected

    def test_http_400_maps_to_usage(self) -> None:
        """编排端点拒绝参数（HTTP 400）→ 64，而不是执行失败 2。"""

        def _fail(base_url: str, body: ConcurrentStableDict[str, Any]) -> ConcurrentStableDict[str, Any]:
            del base_url, body
            raise RuntimeError("编排端点返回 HTTP 400：参数错误")

        self.monkeypatch.setattr(module, "_call", _fail)
        assert module.main(ConcurrentStableList()) == 64

    def test_network_failure_maps_to_execute(self) -> None:
        """网络 / 端点不可用 → 2。"""

        def _fail(base_url: str, body: ConcurrentStableDict[str, Any]) -> ConcurrentStableDict[str, Any]:
            del base_url, body
            raise RuntimeError("无法连接编排端点")

        self.monkeypatch.setattr(module, "_call", _fail)
        assert module.main(ConcurrentStableList()) == 2

    def test_invalid_choices_exit_64(self) -> None:
        """非法 `--env` / `--kind` / `--owner-level` → 64（argparse 用法错误）。"""
        with pytest.raises(SystemExit) as exc:
            module.main(ConcurrentStableList(("--env", "staging")))
        assert exc.value.code == 64
        with pytest.raises(SystemExit) as exc:
            module.main(ConcurrentStableList(("--kind", "archive")))
        assert exc.value.code == 64
        with pytest.raises(SystemExit) as exc:
            module.main(ConcurrentStableList(("--owner-level", "demo")))
        assert exc.value.code == 64

    def test_render_report_shows_counts_and_warnings(self) -> None:
        """报告渲染含新建 / 更新 / 跳过与告警段。"""
        text = module.render_report(
            ConcurrentStableDict(
                {
                    "reports": ConcurrentStableList(
                        (
                            ConcurrentStableDict(
                                {
                                    "name": "seed-a",
                                    "source": "platform",
                                    "status": "ok",
                                    "created": 2,
                                    "updated": 1,
                                    "skipped": 3,
                                }
                            ),
                        )
                    ),
                    "warnings": ConcurrentStableList(("漂移告警",)),
                    "exitCode": 0,
                }
            )
        )
        assert "2/1/3" in text
        assert "[告警]" in text
        assert "漂移告警" in text
