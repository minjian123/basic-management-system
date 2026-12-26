"""限流复核与降级指标告警及矩阵走查（Kiwi 3662）：指标登记 / 告警规则 / 规则单测 / 看板静态校验。

不连真实可观测栈、不启容器：只校验本任务新增的指标名与 HELP、告警规则表达式与标签、规则单测
结构与看板查询引用、默认阈值基线，以及阶段十三 / 02_01 既有资产仍保留；真实 `promtool test rules`
与可观测栈加载归 CI / 部署阶段（阶段计划 §7 第 8 项）。
"""

# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.metrics.base import METRIC_NAMES
from bms_core.metrics.prometheus import METRIC_DOCS, PrometheusMetrics
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3662)

_REPO_ROOT = Path(__file__).resolve().parents[5]
"""仓库根（`bms/`）。"""

_BACKEND_ROOT = _REPO_ROOT / "backend"
_OBSERVABILITY = _REPO_ROOT / "deploy" / "observability"
_RULES = _OBSERVABILITY / "rules" / "bms-slo.yml"
_RULE_TEST = _OBSERVABILITY / "rules" / "tests" / "bms-ratelimit.test.yml"
_DASHBOARD = _OBSERVABILITY / "grafana" / "dashboards" / "bms-ratelimit.json"
_EXISTING_CIRCUIT_DASHBOARD = _OBSERVABILITY / "grafana" / "dashboards" / "bms-circuit.json"
_EXISTING_CIRCUIT_RULE_TEST = _OBSERVABILITY / "rules" / "tests" / "bms-circuit.test.yml"
_DESIGN_DOC = (
    _REPO_ROOT
    / "bms文档"
    / "项目"
    / "14_性能加固与压测"
    / "任务"
    / "02_限流降级熔断"
    / "02_限流降级熔断_02_限流复核与降级指标告警及矩阵走查"
    / "设计"
    / "01_详细设计_02_限流复核与降级指标告警及矩阵走查.md"
)

_EXPECTED_METRICS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "bms_rate_limit_degraded",
        "bms_rate_limit_transition_total",
        "bms_rate_limit_fallback_total",
    )
)
"""本任务登记的三项指标名。"""


def _load_yaml(path: Path) -> Any:
    """读取 YAML 文件。"""
    return cast("Any", yaml.safe_load(path.read_text(encoding="utf-8")))


def _alerts_by_name(rules_doc: Any) -> ConcurrentStableList[tuple[str, Any]]:
    """按告警名索引规则文件内全部告警规则。"""
    found: ConcurrentStableList[tuple[str, Any]] = ConcurrentStableList()
    for group in rules_doc["groups"]:
        for rule in group.get("rules", []):
            alert = rule.get("alert")
            if isinstance(alert, str):
                found.add((alert, rule))
    return found


class TestRateLimitMetricsRegistration(UnitCase):
    """指标名与 HELP 登记、Prometheus 渲染。"""

    def test_metric_names_and_help_docs_registered(self) -> None:
        """三指标登记于 METRIC_NAMES 且具备中文句号结尾 HELP。"""
        for name in _EXPECTED_METRICS:
            assert name in METRIC_NAMES, f"未登记指标名：{name}"
            assert name in METRIC_DOCS, f"缺少 HELP 文案：{name}"
            assert METRIC_DOCS[name].endswith("。")
        assert METRIC_DOCS["bms_rate_limit_degraded"] == (
            "限流降级状态（1 降级后回落进程内计数 / 0 Redis 正常；按依赖）。"
        )
        assert METRIC_DOCS["bms_rate_limit_transition_total"] == (
            "限流降级状态转换次数（按依赖与目标状态 degraded / recovered）。"
        )
        assert METRIC_DOCS["bms_rate_limit_fallback_total"] == (
            "限流降级回落进程内实现次数（按依赖与操作 check / reset / peek）。"
        )

    async def test_prometheus_render_exposes_help_and_service_label(self) -> None:
        """三指标经 Prometheus 渲染带 service 标签与登记 HELP。"""
        metrics = PrometheusMetrics("platform")
        await metrics.gauge("bms_rate_limit_degraded", value=1.0, labels={"dependency": "redis"})
        await metrics.counter("bms_rate_limit_transition_total", labels={"dependency": "redis", "to": "degraded"})
        await metrics.counter("bms_rate_limit_fallback_total", labels={"dependency": "redis", "operation": "check"})
        body, content_type = metrics.render() or (b"", "")
        text = body.decode("utf-8")

        assert "text/plain" in content_type
        for name in _EXPECTED_METRICS:
            assert f"HELP {name} {METRIC_DOCS[name]}" in text
        assert 'bms_rate_limit_degraded{dependency="redis",service="platform"} 1.0' in text
        assert 'bms_rate_limit_transition_total{dependency="redis",service="platform",to="degraded"} 1.0' in text
        assert 'bms_rate_limit_fallback_total{dependency="redis",operation="check",service="platform"} 1.0' in text


class TestRateLimitAlertRules(UnitCase):
    """告警规则与 promtool 结构单测资产。"""

    def test_rate_limit_alert_rules_declared(self) -> None:
        """bms-ratelimit 组存在两条 warning 规则且表达式 / 窗口 / 标签 / 注解齐全。"""
        rules_doc = _load_yaml(_RULES)
        rules = _alerts_by_name(rules_doc)
        by_name = {name: rule for name, rule in rules}
        groups = {group["name"]: group for group in rules_doc["groups"]}
        assert "bms-ratelimit" in groups
        assert len(groups["bms-ratelimit"]["rules"]) == 2

        for name in ("BmsRateLimitDegradedWarning", "BmsRateLimitFallbackWarning"):
            assert name in by_name, f"缺少告警规则：{name}"
            rule = by_name[name]
            assert rule["labels"] == {"severity": "warning", "component": "ratelimit"}
            annotations = cast("Any", rule["annotations"])
            assert "{{ $labels.service }}" in str(annotations["summary"])
            assert "{{ $labels.dependency }}" in str(annotations["summary"])
            assert str(annotations["description"]).strip()

        degraded = by_name["BmsRateLimitDegradedWarning"]
        assert cast("str", degraded["expr"]).strip() == 'bms_rate_limit_degraded{dependency="redis"} == 1'
        assert degraded["for"] == "1m"

        fallback = by_name["BmsRateLimitFallbackWarning"]
        fallback_expr = cast("str", fallback["expr"])
        assert "sum by (service, dependency, operation)" in fallback_expr
        assert "bms_rate_limit_fallback_total" in fallback_expr
        assert "[5m]" in fallback_expr
        assert "> 0" in fallback_expr
        assert fallback["for"] == "2m"

        # 阶段十三与 02_01 既有规则组保持存在（本任务不改其结论）。
        existing_names = {name for name, _rule in rules}
        for name in (
            "BmsDependencyNotReady",
            "BmsHighErrorRate",
            "BmsBackupDailySuccessWarning",
            "BmsCacheAdminFailedWarning",
            "BmsCacheReadThroughErrorWarning",
            "BmsCircuitBreakerOpenWarning",
            "BmsCircuitBreakerRejectedWarning",
            "BmsFallbackActionWarning",
        ):
            assert name in existing_names
        assert len(groups["bms-circuit"]["rules"]) == 3

    def test_promtool_case_file_structure(self) -> None:
        """规则单测文件引用 bms-slo.yml，覆盖两条规则触发与未触发断言。"""
        doc = _load_yaml(_RULE_TEST)
        rules_doc = _load_yaml(_RULES)
        declared = {name for name, _rule in _alerts_by_name(rules_doc)}

        assert doc["rule_files"] == ["../bms-slo.yml"]
        assert doc["evaluation_interval"] == "1m"
        tests = cast("Any", doc["tests"])
        assert len(tests) == 4
        names: ConcurrentStableList[str] = ConcurrentStableList()
        referenced: ConcurrentStableList[str] = ConcurrentStableList()
        triggered = 0
        empty = 0
        for case in tests:
            names.add(cast("str", case["name"]))
            checks = cast("Any", case["alert_rule_test"])
            assert checks
            for check in checks:
                referenced.add(cast("str", check["alertname"]))
                expected = cast("Any", check["exp_alerts"])
                if len(expected) > 0:
                    triggered += 1
                    first = cast("Any", expected[0])
                    assert first["exp_labels"]["severity"] == "warning"
                    assert first["exp_labels"]["component"] == "ratelimit"
                else:
                    empty += 1
        assert names == ConcurrentStableList(
            (
                "限流 Redis 降级告警（持续1分钟）",
                "限流正常（未降级不触发）",
                "限流回落进程内计数告警（5分钟窗口内增量>0持续2分钟）",
                "限流回落正常（无回落不触发）",
            )
        )
        assert set(referenced) == {
            "BmsRateLimitDegradedWarning",
            "BmsRateLimitFallbackWarning",
        }
        assert all(name in declared for name in referenced)
        assert triggered == 2
        assert empty == 2


class TestRateLimitDashboardAndBaseline(UnitCase):
    """看板结构、配置基线与台账关键口径。"""

    def test_rate_limit_dashboard_declares_expected_panels(self) -> None:
        """bms-ratelimit.json 合法 JSON，含服务变量与覆盖三指标的面板。"""
        doc = cast("Any", json.loads(_DASHBOARD.read_text(encoding="utf-8")))

        assert doc["uid"] == "bms-ratelimit"
        assert doc["title"] == "BMS 限流与降级"
        assert doc["schemaVersion"] == 39
        assert "ratelimit" in doc["tags"]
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
            assert metric in joined, f"看板未包含指标：{metric}"

    def test_existing_circuit_and_stage13_assets_preserved(self) -> None:
        """02_01 与阶段十三既有规则单测 / 看板资产保持存在（本任务不修改）。"""
        circuit_doc = cast("Any", json.loads(_EXISTING_CIRCUIT_DASHBOARD.read_text(encoding="utf-8")))
        assert circuit_doc["uid"] == "bms-circuit"
        assert len(circuit_doc["panels"]) >= 4
        circuit_test = _load_yaml(_EXISTING_CIRCUIT_RULE_TEST)
        assert circuit_test["rule_files"] == ["../bms-slo.yml"]
        for name in ("bms-backup.json", "bms-cache.json"):
            assert (_OBSERVABILITY / "grafana" / "dashboards" / name).is_file()
        for name in ("bms-backup.test.yml", "bms-cache.test.yml"):
            assert (_OBSERVABILITY / "rules" / "tests" / name).is_file()

    def test_config_baseline_and_design_ledger_present(self) -> None:
        """config.toml 默认阈值保持且详细设计台账 / 矩阵段落与口径齐全。"""
        config = cast("Any", tomllib.loads((_BACKEND_ROOT / "config.toml").read_text(encoding="utf-8")))
        assert config["rate_limiter"]["provider"] == "redis"
        assert config["metrics"]["provider"] == "prometheus"
        assert config["login"]["ip_rate_limit"] == 60
        assert config["login"]["account_rate_limit"] == 20
        assert config["password_reset"]["account_rate_limit"] == 1
        assert config["password_reset"]["account_rate_window"] == 300
        assert config["sso"]["provider_rate_limit"] == 60
        assert config["idp_manage"]["test_rate_limit"] == 10
        assert config["open"]["rate_limit_max_requests"] == 600

        design = _DESIGN_DOC.read_text(encoding="utf-8")
        assert "### 2.2 应用层限流覆盖台账" in design
        assert "### 2.3 网关 `limit-count` 只读声明台账" in design
        assert "### 2.4 降级矩阵与超时资源逐项走查初稿" in design
        assert "bms-ratelimit" in design
        assert "| 19 | 文档回写范围 |" in design
