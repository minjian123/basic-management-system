"""帮助包命令行（Kiwi 3123）：子命令解析、校验和、退出码推导、输出形态与结果结构。

覆盖口径（2026-12-01 业主拍板）：`checksum` 全链路与全部纯函数真跑；`load` / `unload` 的
多租户编排（`_run_lifecycle` / `_run_load` / `_run_unload` / `_load_for_tenant` /
`_unload_for_tenant` / `_load_anchors` / `_resolve_tenants`）要自建引擎、读租户注册表并逐租户
写库，属运维通道，登记 `deploy/boundaries/coverage_pending_modules.json`，随初始化与装载立项补齐。
"""

# pyright: reportPrivateUsage=false
# 理由：本文件按「纯函数逐层覆盖」把命令行的内部步骤（退出码推导 / 打印 / JSON 结构）逐一验证，
# 这些步骤不对外暴露任何入口，只能经模块私有函数驱动。

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_platform.domains.help import cli, package_spec
from bms_platform.domains.help.services.package import (
    HelpLoadCounts,
    HelpLoadOutcome,
    HelpUnloadCounts,
    HelpUnloadOutcome,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3123)

_EXIT_OK = 0
_EXIT_REFUSED = 1
_EXIT_FAILED = 2
_EXIT_USAGE = 64


def _write_package(root: Path) -> Path:
    """在临时目录造一个最小合法帮助包。

    Args:
        root: 包目录。

    Returns:
        Path: 包目录。
    """
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 1,
        "product_key": "demo",
        "package_version": "1.0.0",
        "checksum": "sha256:" + "0" * 64,
        "includes": {"articles": ["articles/a.yaml"]},
    }
    article = {
        "source_key": "demo.getting_started",
        "title": "快速开始",
        "category_path": "指南",
        "status": "published",
        "targets": [{"type": "global"}],
        "locales": {"zh-CN": {"title": "快速开始", "content": "<p>正文</p>"}},
        "provenance": {"author": "manual"},
    }
    (root / "package.yaml").write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8")
    articles = root / "articles"
    articles.mkdir(parents=True, exist_ok=True)
    (articles / "a.yaml").write_text(yaml.safe_dump(article, allow_unicode=True, sort_keys=False), encoding="utf-8")
    package_spec.write_checksum(root)
    return root


def _load_outcome(*, applied: bool, action: str = "created") -> HelpLoadOutcome:
    """造一个装载结果。

    Args:
        applied: 是否实跑。
        action: 包状态迁移。

    Returns:
        HelpLoadOutcome: 装载结果。
    """
    return HelpLoadOutcome(
        counts=HelpLoadCounts(
            articles_new=1,
            articles_updated=2,
            articles_offline=3,
            articles_skipped_override=4,
            articles_skipped_conflict=5,
            articles_unchanged=6,
            categories_created=7,
            categories_updated=8,
            categories_unchanged=9,
        ),
        package_action=action,
        warnings=ConcurrentStableFrozenList(("跳过一篇",)),
        applied=applied,
    )


class TestParser(PlatformUnitCase):
    """子命令解析器（用法错误统一退出码 64）。"""

    async def test_load_arguments(self) -> None:
        """`load` 解析出包路径、租户目标与三档开关。"""
        args = cli.build_parser().parse_args(["load", "--package", "pkg", "--tenant", "demo", "--apply", "--lenient"])

        assert args.command == "load"
        assert args.package == "pkg"
        assert list(args.tenant) == ["demo"]
        assert args.all_tenants is False
        assert args.apply is True
        assert args.lenient is True
        assert args.json is False

    async def test_unload_arguments(self) -> None:
        """`unload` 解析出产品键与全租户开关。"""
        args = cli.build_parser().parse_args(["unload", "--product", "bms", "--all-tenants", "--json"])

        assert args.command == "unload"
        assert args.product == "bms"
        assert args.all_tenants is True
        assert args.json is True

    async def test_checksum_arguments(self) -> None:
        """`checksum` 解析出包路径与回写开关。"""
        args = cli.build_parser().parse_args(["checksum", "--package", "pkg", "--write"])

        assert args.command == "checksum"
        assert args.write is True

    async def test_missing_subcommand_exits_with_usage_code(self) -> None:
        """缺子命令即用法错误（64）。"""
        with pytest.raises(SystemExit) as caught:
            cli.build_parser().parse_args([])

        assert caught.value.code == _EXIT_USAGE

    async def test_unknown_subcommand_exits_with_usage_code(self) -> None:
        """未知子命令即用法错误（64）。"""
        with pytest.raises(SystemExit) as caught:
            cli.build_parser().parse_args(["unknown"])

        assert caught.value.code == _EXIT_USAGE

    async def test_missing_required_option_exits_with_usage_code(self) -> None:
        """`checksum` 缺 `--package` 即用法错误（64）。"""
        with pytest.raises(SystemExit) as caught:
            cli.build_parser().parse_args(["checksum"])

        assert caught.value.code == _EXIT_USAGE


class TestTargetRequirement(PlatformUnitCase):
    """租户目标参数必须二选一。"""

    async def test_neither_target_rejected(self) -> None:
        """都没给即拒收。"""
        with pytest.raises(SystemExit) as caught:
            cli._require_target(argparse.Namespace(tenant=ConcurrentStableList(), all_tenants=False))

        assert caught.value.code == _EXIT_USAGE

    async def test_both_targets_rejected(self) -> None:
        """同时给也拒收（避免「以为只装一个租户，结果全装」）。"""
        with pytest.raises(SystemExit) as caught:
            cli._require_target(argparse.Namespace(tenant=ConcurrentStableList(("demo",)), all_tenants=True))

        assert caught.value.code == _EXIT_USAGE

    async def test_single_target_accepted(self) -> None:
        """只给一种目标时放行。"""
        cli._require_target(argparse.Namespace(tenant=ConcurrentStableList(("demo",)), all_tenants=False))
        cli._require_target(argparse.Namespace(tenant=ConcurrentStableList(), all_tenants=True))


class TestChecksumCommand(PlatformUnitCase):
    """`checksum` 子命令全链路。"""

    async def test_print_computed_checksum(self) -> None:
        """不带 `--write` 只打印计算结果，不改清单。"""
        root = _write_package(self.workdir / "pkg")
        before = (root / "package.yaml").read_text(encoding="utf-8")

        code = cli.main(ConcurrentStableList(("checksum", "--package", str(root))))
        output = self.stdout_text(self.capsys)

        assert code == _EXIT_OK
        assert output.strip().startswith("sha256:")
        assert (root / "package.yaml").read_text(encoding="utf-8") == before

    async def test_write_back(self) -> None:
        """带 `--write` 回写清单并提示，回写后包仍可解析。"""
        root = _write_package(self.workdir / "pkg")

        code = cli.main(ConcurrentStableList(("checksum", "--package", str(root), "--write")))
        output = self.stdout_text(self.capsys)

        assert code == _EXIT_OK
        assert "已回写 package.yaml" in output
        assert package_spec.load_package(root).product_key == "demo"


class TestLifecycleRefusal(PlatformUnitCase):
    """`load` 的文件层拒收在连库之前发生，可整链验证（不触任何数据源）。"""

    async def test_bad_package_path_exits_with_refused_code(self) -> None:
        """包路径不存在即业务拒收：退出码 1 且错误写 stderr（依赖已注入，包解析先于连库）。"""
        missing = self.workdir / "no-such-package"
        argv = ConcurrentStableList(("load", "--package", str(missing), "--tenant", "demo"))
        code = await asyncio.to_thread(
            cli.main,
            argv,
            registry=cast("Any", object()),
            factory=cast("Any", object()),
        )

        assert code == _EXIT_REFUSED
        assert "失败：" in self.capsys.readouterr().err


class TestExitCodes(PlatformUnitCase):
    """退出码推导：执行错误优先于业务拒收。"""

    async def test_all_ok(self) -> None:
        """全部成功为 0。"""
        assert cli._exit_code(refused=False, failed=False) == _EXIT_OK

    async def test_refused_only(self) -> None:
        """只有业务拒收为 1。"""
        assert cli._exit_code(refused=True, failed=False) == _EXIT_REFUSED

    async def test_failed_wins(self) -> None:
        """同时有执行错误与拒收时以执行错误（2）为准。"""
        assert cli._exit_code(refused=True, failed=True) == _EXIT_FAILED


class TestPrinting(PlatformUnitCase):
    """四种打印形态（预演 / 执行、装载 / 卸载）。"""

    def spec(self) -> Any:
        """取一个最小包规格。

        Returns:
            Any: 包规格。
        """
        return package_spec.load_package(_write_package(self.workdir / "pkg"))

    async def test_print_load_dry_run(self) -> None:
        """预演模式标题写明「未写入」，逐租户打印计数与告警。"""
        results = ConcurrentStableList([("demo", _load_outcome(applied=False))])

        cli._print_load(results, spec=self.spec(), applied=False)

        output = self.stdout_text(self.capsys)
        assert "预演（未写入）" in output
        assert "产品 demo 1.0.0（1 篇）" in output
        assert "租户 demo：包状态 created" in output
        assert "跳过 9（本地覆盖 4、目标冲突 5）" in output
        assert "告警：跳过一篇" in output

    async def test_print_load_applied(self) -> None:
        """实跑模式标题为「执行」。"""
        results = ConcurrentStableList([("demo", _load_outcome(applied=True, action="upgraded"))])

        cli._print_load(results, spec=self.spec(), applied=True)

        output = self.stdout_text(self.capsys)
        assert "[执行]" in output
        assert "包状态 upgraded" in output

    async def test_print_unload(self) -> None:
        """卸载打印产品键与三类计数。"""
        outcome = HelpUnloadOutcome(
            counts=HelpUnloadCounts(articles_offline=3, articles_unchanged=1, packages_unloaded=2), applied=False
        )

        cli._print_unload(ConcurrentStableList([("demo", outcome)]), product="bms", applied=False)

        output = self.stdout_text(self.capsys)
        assert "预演（未写入）" in output
        assert "卸载产品 bms" in output
        assert "下线文章 3 / 不变 1 / 包行 2" in output


class TestJsonPayloads(PlatformUnitCase):
    """JSON 输出结构（`--json`）。"""

    async def test_load_json_structure(self) -> None:
        """装载 JSON 逐租户给出动作、是否落库、十项计数与告警。"""
        payload = cast(
            "list[dict[str, Any]]", cli._load_json(ConcurrentStableList([("demo", _load_outcome(applied=True))]))
        )

        entry = payload[0]
        assert entry["tenant"] == "demo"
        assert entry["package_action"] == "created"
        assert entry["applied"] is True
        assert entry["counts"]["articles_skipped"] == 9
        assert entry["counts"]["categories_unchanged"] == 9
        assert entry["warnings"] == ["跳过一篇"]

    async def test_unload_json_structure(self) -> None:
        """卸载 JSON 给出三类计数。"""
        outcome = HelpUnloadOutcome(
            counts=HelpUnloadCounts(articles_offline=1, articles_unchanged=2, packages_unloaded=3), applied=True
        )

        payload = cast("list[dict[str, Any]]", cli._unload_json(ConcurrentStableList([("demo", outcome)])))

        assert payload[0]["tenant"] == "demo"
        assert payload[0]["applied"] is True
        assert payload[0]["counts"] == {"articles_offline": 1, "articles_unchanged": 2, "packages_unloaded": 3}


class TestFailurePlaceholders(PlatformUnitCase):
    """失败占位结果（汇总打印用）。"""

    async def test_failed_load_placeholder(self) -> None:
        """装载失败占位：动作 failed、计数全 0、错误进告警、标记未落库。"""
        outcome = cli._failed_load("锚点不可解析")

        assert outcome.package_action == "failed"
        assert outcome.applied is False
        assert outcome.counts.articles_new == 0
        assert outcome.counts.articles_skipped == 0
        assert list(outcome.warnings) == ["锚点不可解析"]

    async def test_failed_unload_placeholder(self) -> None:
        """卸载失败占位：计数全 0、标记未落库。"""
        outcome = cli._failed_unload("帮助包未装载")

        assert outcome.applied is False
        assert outcome.counts.articles_offline == 0
        assert outcome.counts.packages_unloaded == 0
