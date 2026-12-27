"""慢查询观测与校验脚本（Kiwi 3664）：静态校验脚本、指标登记、告警 / 规则单测 / 看板与配置基线。

不连真实可观测栈、不启容器：真实 `promtool test rules` 与可观测栈加载归 CI / 部署阶段（计划 §7 第 8 项）。
"""

# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportPrivateUsage=false, reportUnnecessaryCast=false, reportUnknownLambdaType=false

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest
import yaml

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.metrics.base import METRIC_NAMES
from bms_core.metrics.prometheus import METRIC_DOCS, PrometheusMetrics
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3664)

_REPO_ROOT = Path(__file__).resolve().parents[5]
_BACKEND_ROOT = _REPO_ROOT / "backend"
_OBSERVABILITY = _REPO_ROOT / "deploy" / "observability"
_RULES = _OBSERVABILITY / "rules" / "bms-slo.yml"
_RULE_TEST = _OBSERVABILITY / "rules" / "tests" / "bms-slow-sql.test.yml"
_DASHBOARD = _OBSERVABILITY / "grafana" / "dashboards" / "bms-slow-sql.json"
_BASELINE = _REPO_ROOT / "deploy" / "boundaries" / "query_governance_baseline.json"
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "tools" / "base_check" / "check_query_governance.py"
_ENGKIT_TOML = _REPO_ROOT / "engkit.toml"
_CI_YAML = _REPO_ROOT / ".gitlab-ci.yml"
_PRECOMMIT = _REPO_ROOT / "scripts" / "tools" / "preflight" / "提交前预检.py"

_EXPECTED_METRICS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    ("bms_slow_sql_total", "bms_slow_sql_duration_seconds")
)


def _load_yaml(path: Path) -> Any:
    """读取 YAML 文件。"""
    return cast("Any", yaml.safe_load(path.read_text(encoding="utf-8")))


def _load_script() -> ModuleType:
    """按文件路径加载查询治理静态脚本（`scripts/` 不是包）。"""
    spec = importlib.util.spec_from_file_location("base_check_query_governance", _SCRIPT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 check_query_governance.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["base_check_query_governance"] = module
    spec.loader.exec_module(module)
    return module


check_query_governance = _load_script()


def _write_baseline(root: Path, entries: Any) -> None:
    """写入临时基线 JSON。"""
    target = root / "deploy" / "boundaries" / "query_governance_baseline.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "entries": [dict(entry) for entry in entries]}
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _git(root: Path, *args: str) -> None:
    """在临时目录执行 git 命令（失败即断言失败）。"""
    completed = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def _init_git_repo(root: Path) -> None:
    """初始化临时 git 仓库并提交当前全部文件。"""
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "-c", "user.name=tester", "-c", "user.email=tester@example.com", "commit", "-q", "-m", "fixture")


class TestSlowSqlMetrics(UnitCase):
    """慢 SQL 指标登记与 Prometheus 渲染。"""

    async def test_metrics_registered_with_help_and_rendered(self) -> None:
        """两指标登记于 METRIC_NAMES / METRIC_DOCS 且渲染含 HELP、service 与低基数标签。"""
        for name in _EXPECTED_METRICS:
            assert name in METRIC_NAMES, f"未登记指标名：{name}"
            assert name in METRIC_DOCS, f"缺少 HELP 文案：{name}"
            assert METRIC_DOCS[name].endswith("。")
        assert METRIC_DOCS["bms_slow_sql_total"] == (
            "慢 SQL 命中次数（按库类别 / 方言 / 操作类型 read / write / ddl / unknown）。"
        )
        assert METRIC_DOCS["bms_slow_sql_duration_seconds"] == (
            "慢 SQL 执行耗时（秒；仅命中慢阈值的语句，按库类别 / 方言 / 操作类型）。"
        )

        metrics = PrometheusMetrics("platform")
        await metrics.counter(
            "bms_slow_sql_total",
            labels={"db_kind": "platform", "dialect": "postgresql", "operation": "read"},
        )
        await metrics.histogram(
            "bms_slow_sql_duration_seconds",
            value=1.25,
            labels={"db_kind": "tenant", "dialect": "dm", "operation": "write"},
        )
        body, content_type = metrics.render() or (b"", "")
        text = body.decode("utf-8")
        assert "text/plain" in content_type
        for name in _EXPECTED_METRICS:
            assert f"HELP {name} {METRIC_DOCS[name]}" in text
        assert (
            'bms_slow_sql_total{db_kind="platform",dialect="postgresql",operation="read",service="platform"} 1.0'
            in text
        )
        assert (
            'bms_slow_sql_duration_seconds_sum{db_kind="tenant",dialect="dm",operation="write",service="platform"} 1.25'
            in text
        )


class TestSlowSqlAlertAssets(UnitCase):
    """告警规则、规则单测结构与看板静态校验。"""

    async def test_slow_sql_alert_rule_declared_and_existing_groups_preserved(self) -> None:
        """bms-slow-sql 组 1 条 warning 规则；既有 9 组与代表性规则保留。"""
        rules_doc = _load_yaml(_RULES)
        groups = {group["name"]: group for group in cast("Any", rules_doc)["groups"]}
        assert "bms-slow-sql" in groups
        assert len(groups["bms-slow-sql"]["rules"]) == 1
        rule = cast("Any", groups["bms-slow-sql"]["rules"][0])
        assert rule["alert"] == "BmsSlowSqlWarning"
        assert str(rule["expr"]).strip() == "sum by (service, db_kind) (increase(bms_slow_sql_total[5m])) > 0"
        assert rule["for"] == "2m"
        assert rule["labels"] == {"severity": "warning", "component": "database"}
        annotations = cast("Any", rule["annotations"])
        assert annotations["summary"] == "慢 SQL 持续命中（{{ $labels.service }} / {{ $labels.db_kind }}）"
        assert "event=slow_sql" in str(annotations["description"])
        assert str(annotations["description"]).endswith("。")

        existing_groups = {
            "bms-probes",
            "bms-dependencies",
            "bms-http-slo",
            "bms-outbox",
            "bms-capacity",
            "bms-backup",
            "bms-cache",
            "bms-circuit",
            "bms-ratelimit",
        }
        assert existing_groups <= set(groups)
        assert len(groups["bms-ratelimit"]["rules"]) == 2
        assert len(groups["bms-circuit"]["rules"]) == 3

    async def test_rule_test_file_structure(self) -> None:
        """规则单测引用 bms-slo.yml，覆盖触发与未触发两条用例且注解与规则一致。"""
        doc = _load_yaml(_RULE_TEST)
        assert doc["rule_files"] == ["../bms-slo.yml"]
        assert doc["evaluation_interval"] == "1m"
        tests = cast("Any", doc["tests"])
        assert len(tests) == 2
        names: ConcurrentStableList[str] = ConcurrentStableList()
        triggered = 0
        empty = 0
        for case in tests:
            names.add(cast("str", case["name"]))
            checks = cast("Any", case["alert_rule_test"])
            assert len(checks) == 1
            check = checks[0]
            assert check["alertname"] == "BmsSlowSqlWarning"
            assert check["eval_time"] == "8m"
            expected = cast("Any", check["exp_alerts"])
            if expected:
                triggered += 1
                labels = expected[0]["exp_labels"]
                assert labels == {
                    "severity": "warning",
                    "component": "database",
                    "service": "platform",
                    "db_kind": "platform",
                }
                annotations = expected[0]["exp_annotations"]
                assert annotations["summary"] == "慢 SQL 持续命中（platform / platform）"
                assert "event=slow_sql" in annotations["description"]
            else:
                empty += 1
        assert names == ConcurrentStableList(
            (
                "慢 SQL 持续命中告警（5分钟窗口内增量>0持续2分钟）",
                "慢 SQL 正常（无慢 SQL 不触发）",
            )
        )
        assert (triggered, empty) == (1, 1)
        for case in tests:
            for series in cast("Any", case["input_series"]):
                assert "bms_slow_sql_total" in series["series"]
        rules_doc = _load_yaml(_RULES)
        assert any(
            rule.get("alert") == "BmsSlowSqlWarning"
            for group in cast("Any", rules_doc)["groups"]
            for rule in group.get("rules", [])
        )

    async def test_dashboard_declares_expected_panels(self) -> None:
        """bms-slow-sql.json 合法 JSON，含 service 变量与覆盖两指标的 3 个面板。"""
        doc = cast("Any", json.loads(_DASHBOARD.read_text(encoding="utf-8")))
        assert doc["uid"] == "bms-slow-sql"
        assert doc["title"] == "BMS 慢查询观测"
        assert doc["schemaVersion"] == 39
        assert {"bms", "observability", "slow-sql"} <= set(doc["tags"])
        variables = cast("Any", doc["templating"]["list"])
        assert [variable["name"] for variable in variables] == ["service"]
        assert variables[0]["query"]["query"] == "label_values(bms_request_total, service)"
        panels = cast("Any", doc["panels"])
        assert len(panels) == 3
        panel_ids: ConcurrentStableList[int] = ConcurrentStableList()
        expressions: ConcurrentStableList[str] = ConcurrentStableList()
        for panel in panels:
            panel_ids.add(cast("int", panel["id"]))
            assert panel["datasource"] == {"type": "prometheus", "uid": "prometheus"}
            targets = cast("Any", panel["targets"])
            assert targets
            for target in targets:
                assert target["datasource"] == {"type": "prometheus", "uid": "prometheus"}
                expressions.add(cast("str", target["expr"]))
        assert len(set(panel_ids)) == len(panel_ids)
        joined = "\n".join(expressions)
        for metric in _EXPECTED_METRICS:
            assert metric in joined
        assert "bms_slow_sql_duration_seconds_bucket" in joined
        # 既有看板保留存在
        for name in ("bms-backup.json", "bms-cache.json", "bms-circuit.json", "bms-ratelimit.json"):
            assert (_OBSERVABILITY / "grafana" / "dashboards" / name).is_file()

    async def test_config_baseline_and_preflight_wiring(self) -> None:
        """config.toml 默认慢 SQL 阈值 / 开关与三环境覆盖存在，预检 / CI 已接入新护栏。"""
        config = cast("Any", tomllib.loads((_BACKEND_ROOT / "config.toml").read_text(encoding="utf-8")))
        assert config["log"]["slow_sql_enabled"] is True
        assert config["log"]["slow_sql_ms"] == 1000
        for name, expected in (
            ("config.dev.toml", 500),
            ("config.test.toml", 1000),
            ("config.prod.toml", 2000),
        ):
            env_config = cast("Any", tomllib.loads((_BACKEND_ROOT / name).read_text(encoding="utf-8")))
            assert env_config["log"]["slow_sql_ms"] == expected
        assert "check_query_governance.py" in _ENGKIT_TOML.read_text(encoding="utf-8")
        assert "check_query_governance.py" in _CI_YAML.read_text(encoding="utf-8")
        assert "check_query_governance.py" in _PRECOMMIT.read_text(encoding="utf-8")
        assert "scripts/tools/base_check/check_query_governance.py" in _PRECOMMIT.read_text(encoding="utf-8")


class TestQueryGovernanceScript(UnitCase):
    """校验脚本自测、真实仓库基线通过、违规 / 基线 / 环境异常退出码。"""

    async def test_script_self_test_passes(self) -> None:
        """`--self-test` 夹具自测通过并输出通过摘要。"""
        self.capsys.readouterr()
        code = check_query_governance.main(["--self-test"])
        output = self.capsys.readouterr().out
        assert code == 0
        assert "自测通过" in output

    async def test_script_passes_real_repo_with_baseline(self) -> None:
        """当前仓库运行通过（无新增违规、基线条目与现状一致）。"""
        self.capsys.readouterr()
        code = check_query_governance.main([str(_REPO_ROOT), "--baseline-ref", "origin/main"])
        output = self.capsys.readouterr().out
        assert code == 0, output
        assert "通过" in output
        baseline = cast("Any", json.loads(_BASELINE.read_text(encoding="utf-8")))
        assert baseline["version"] == 1
        assert baseline["entries"]

    async def test_script_reports_new_violation_and_baseline_states(self) -> None:
        """新增违规退出码 1；基线覆盖后通过；基线陈旧与环境异常分别退出 1 / 2。"""
        root = cast("Path", self.tmp_path)
        check_query_governance._write_fixture(root, mutation="sortable")
        self.capsys.readouterr()
        assert check_query_governance.main([str(root)]) == 1
        output = self.capsys.readouterr().out
        assert "新增违规 sortable_not_leftmost" in output
        assert "sys_demo.created_at" in output

        _write_baseline(
            root,
            ConcurrentStableList(
                [
                    {
                        "rule": "sortable_not_leftmost",
                        "object": "sys_demo.created_at",
                        "reason": "夹具",
                    }
                ]
            ),
        )
        assert check_query_governance.main([str(root)]) == 0
        self.capsys.readouterr()

        _write_baseline(
            root,
            ConcurrentStableList(
                [
                    {
                        "rule": "sortable_not_leftmost",
                        "object": "sys_demo.created_at",
                        "reason": "夹具",
                    },
                    {"rule": "logical_fk_unindexed", "object": "sys_demo.user_id", "reason": "陈旧"},
                ]
            ),
        )
        assert check_query_governance.main([str(root)]) == 1
        stale_output = self.capsys.readouterr().out
        assert "基线陈旧（已修复未删）" in stale_output

        (root / "deploy" / "boundaries" / "query_governance_baseline.json").write_text("{bad json", encoding="utf-8")
        assert check_query_governance.main([str(root)]) == 2
        assert "运行环境异常" in self.capsys.readouterr().out

        missing = root / "missing-root"
        assert check_query_governance.main([str(missing)]) == 2
        assert "运行环境异常" in self.capsys.readouterr().out

    async def test_script_rejects_baseline_growth_against_ref(self) -> None:
        """提供基线基准引用时，基线新增条目（非基准子集）报错退出 1。"""
        root = cast("Path", self.tmp_path)
        check_query_governance._write_fixture(root, mutation="sortable")
        entries = ConcurrentStableList(
            [
                {
                    "rule": "sortable_not_leftmost",
                    "object": "sys_demo.created_at",
                    "reason": "夹具",
                }
            ]
        )
        _write_baseline(root, entries)
        ref_entries = cast("Any", ConcurrentStableDict())
        self.monkeypatch.setattr(check_query_governance, "_load_ref_baseline", lambda _root, _ref: ref_entries)
        assert check_query_governance.main([str(root), "--baseline-ref", "origin/main"]) == 1
        output = self.capsys.readouterr().out
        assert "基线新增条目（只减不增）" in output

    async def test_baseline_ref_strict_git_checks(self) -> None:
        """真实 git 基准：合法基线严格只减不增；缺文件跳过；引用无效 / 基准非法 / git 异常退 2。"""
        root = cast("Path", self.tmp_path) / "repo"
        check_query_governance._write_fixture(root, mutation="sortable")
        base_entries = ConcurrentStableList(
            [{"rule": "sortable_not_leftmost", "object": "sys_demo.created_at", "reason": "夹具"}]
        )
        _write_baseline(root, base_entries)
        _init_git_repo(root)
        self.capsys.readouterr()
        assert check_query_governance.main([str(root), "--baseline-ref", "HEAD"]) == 0
        self.capsys.readouterr()

        grown = ConcurrentStableList(
            [
                {"rule": "sortable_not_leftmost", "object": "sys_demo.created_at", "reason": "夹具"},
                {"rule": "logical_fk_unindexed", "object": "sys_demo.user_id", "reason": "新增"},
            ]
        )
        _write_baseline(root, grown)
        assert check_query_governance.main([str(root), "--baseline-ref", "HEAD"]) == 1
        growth_output = self.capsys.readouterr().out
        assert "基线新增条目（只减不增）" in growth_output
        _write_baseline(root, base_entries)

        assert check_query_governance.main([str(root), "--baseline-ref", "no-such-ref"]) == 2
        invalid_ref_output = self.capsys.readouterr().out
        assert "基线基准引用不可解析" in invalid_ref_output

        no_baseline_root = cast("Path", self.tmp_path) / "no_baseline"
        check_query_governance._write_fixture(no_baseline_root)
        (no_baseline_root / "deploy" / "boundaries" / "query_governance_baseline.json").unlink()
        _init_git_repo(no_baseline_root)
        _write_baseline(no_baseline_root, ConcurrentStableList())
        self.capsys.readouterr()
        assert check_query_governance.main([str(no_baseline_root), "--baseline-ref", "HEAD"]) == 0
        self.capsys.readouterr()

        bad_json_root = cast("Path", self.tmp_path) / "bad_json"
        check_query_governance._write_fixture(bad_json_root)
        bad_baseline = bad_json_root / "deploy" / "boundaries" / "query_governance_baseline.json"
        bad_baseline.write_text("{bad json", encoding="utf-8")
        _init_git_repo(bad_json_root)
        bad_baseline.write_text('{"version": 1, "entries": []}', encoding="utf-8")
        assert check_query_governance.main([str(bad_json_root), "--baseline-ref", "HEAD"]) == 2
        bad_json_output = self.capsys.readouterr().out
        assert "基准基线 JSON 非法" in bad_json_output

        bad_structure_root = cast("Path", self.tmp_path) / "bad_structure"
        check_query_governance._write_fixture(bad_structure_root)
        structure_baseline = bad_structure_root / "deploy" / "boundaries" / "query_governance_baseline.json"
        structure_baseline.write_text('{"version": 2, "entries": []}', encoding="utf-8")
        _init_git_repo(bad_structure_root)
        structure_baseline.write_text('{"version": 1, "entries": []}', encoding="utf-8")
        assert check_query_governance.main([str(bad_structure_root), "--baseline-ref", "HEAD"]) == 2
        self.capsys.readouterr()

    async def test_baseline_ref_git_failures_raise_env_errors(self) -> None:
        """`_run_git` 捕获 git 不可用；基准目录树 / 显示命令失败与基准结构非法均抛环境异常。"""
        root = cast("Path", self.tmp_path)

        def _raise_os_error(*_args: object, **_kwargs: object) -> object:
            raise OSError("git missing")

        self.monkeypatch.setattr(check_query_governance.subprocess, "run", _raise_os_error)
        with pytest.raises(check_query_governance._EnvError, match="无法执行 git"):
            check_query_governance._run_git(root, ConcurrentStableList(["status"]))
        self.monkeypatch.undo()

        def _completed(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(args=["git"], returncode=returncode, stdout=stdout, stderr=stderr)

        responses = iter(
            ConcurrentStableList(
                [
                    _completed(0, stdout="HEAD\n"),
                    _completed(128, stderr="ls-tree boom"),
                ]
            )
        )
        self.monkeypatch.setattr(check_query_governance, "_run_git", lambda _root, _args: next(responses))
        with pytest.raises(check_query_governance._EnvError, match="读取基准基线目录树失败"):
            check_query_governance._load_ref_baseline(root, "HEAD")

        list_responses = iter(
            ConcurrentStableList(
                [
                    _completed(0),
                    _completed(0, stdout="deploy/boundaries/query_governance_baseline.json\n"),
                    _completed(128, stderr="show boom"),
                ]
            )
        )
        self.monkeypatch.setattr(check_query_governance, "_run_git", lambda _root, _args: next(list_responses))
        with pytest.raises(check_query_governance._EnvError, match="读取基准基线失败"):
            check_query_governance._load_ref_baseline(root, "HEAD")

        bad_structure = iter(
            ConcurrentStableList(
                [
                    _completed(0),
                    _completed(0, stdout="deploy/boundaries/query_governance_baseline.json\n"),
                    _completed(0, stdout='{"version": 2, "entries": []}'),
                ]
            )
        )
        self.monkeypatch.setattr(check_query_governance, "_run_git", lambda _root, _args: next(bad_structure))
        with pytest.raises(check_query_governance._EnvError, match="基线 version 须为 1"):
            check_query_governance._load_ref_baseline(root, "HEAD")

    async def test_script_self_test_helpers_and_invalid_baseline(self) -> None:
        """基线校验非法结构报环境异常；文件缺失 / 语法错误路径可判。"""
        for raw in (
            [],
            {"version": 2, "entries": []},
            {"version": 1, "entries": "x"},
            {"version": 1, "entries": [{"rule": ""}]},
        ):
            with pytest.raises(check_query_governance._EnvError):
                check_query_governance._load_baseline_entries(raw)
        duplicate = {
            "version": 1,
            "entries": [
                {"rule": "a", "object": "b"},
                {"rule": "a", "object": "b"},
            ],
        }
        with pytest.raises(check_query_governance._EnvError):
            check_query_governance._load_baseline_entries(duplicate)
        root = cast("Path", self.tmp_path)
        check_query_governance._write_fixture(root)
        (root / "backend" / "config.toml").unlink()
        assert check_query_governance.main([str(root)]) == 2
        assert "运行环境异常" in self.capsys.readouterr().out

    async def test_rule_codes_cover_expected_fixture_violations(self) -> None:
        """逐规则违规夹具均能被脚本识别（与详细设计规则码一致）。"""
        root = cast("Path", self.tmp_path)
        expected_codes = ConcurrentStableList(
            (
                ("doc_mismatch", "index_doc_mismatch"),
                ("fk", "logical_fk_unindexed"),
                ("naming", "index_naming"),
                ("budget", "index_budget_over"),
                ("redundant", "index_redundant_prefix"),
                ("slow_sql_drift", "slow_sql_config_drift"),
            )
        )
        for mutation, code_name in expected_codes:
            case_root = root / mutation
            check_query_governance._write_fixture(case_root, mutation=mutation)
            assert check_query_governance.main([str(case_root)]) == 1
            output = self.capsys.readouterr().out
            assert code_name in output, (mutation, output)
