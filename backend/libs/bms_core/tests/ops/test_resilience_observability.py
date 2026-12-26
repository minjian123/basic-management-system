"""真实熔断器与降级策略（Kiwi 3661）：指标登记 / 告警规则 / 规则单测 / 看板静态校验。

不连真实可观测栈、不启容器：只校验本任务新增的指标名与 HELP、告警规则表达式与标签、规则单测
结构与看板查询引用；真实 `promtool test rules` 与可观测栈加载归 CI / 部署阶段（阶段计划 §7 第 8 项）。
"""

# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from bms_core.circuit.in_process import CircuitBreakerPolicy, InProcessCircuitBreaker
from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.fallback.matrix import MatrixFallbackPolicy
from bms_core.metrics.base import METRIC_NAMES
from bms_core.metrics.prometheus import METRIC_DOCS, PrometheusMetrics
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3661)

_REPO_ROOT = Path(__file__).resolve().parents[5]
"""仓库根（`bms/`）。"""

_BACKEND_ROOT = _REPO_ROOT / "backend"
_OBSERVABILITY = _REPO_ROOT / "deploy" / "observability"
_RULES = _OBSERVABILITY / "rules" / "bms-slo.yml"
_RULE_TEST = _OBSERVABILITY / "rules" / "tests" / "bms-circuit.test.yml"
_DASHBOARD = _OBSERVABILITY / "grafana" / "dashboards" / "bms-circuit.json"

_EXPECTED_METRICS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "bms_circuit_breaker_state",
        "bms_circuit_breaker_transition_total",
        "bms_circuit_breaker_rejected_total",
        "bms_fallback_action_total",
    )
)
"""本任务登记的四项指标名。"""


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


class TestMetricsRegistration(UnitCase):
    """指标名与 HELP 登记、Prometheus 渲染。"""

    def test_metric_names_and_help_docs_registered(self) -> None:
        """四指标登记于 METRIC_NAMES 且具备中文句号结尾 HELP。"""
        for name in _EXPECTED_METRICS:
            assert name in METRIC_NAMES, f"未登记指标名：{name}"
            assert name in METRIC_DOCS, f"缺少 HELP 文案：{name}"
            assert METRIC_DOCS[name].endswith("。")
        assert METRIC_DOCS["bms_circuit_breaker_state"] == (
            "熔断器当前状态（1 当前态 / 0 其他态；按依赖与状态 closed / open / half_open）。"
        )
        assert METRIC_DOCS["bms_circuit_breaker_transition_total"] == ("熔断器状态转换次数（按依赖与状态 from / to）。")
        assert METRIC_DOCS["bms_circuit_breaker_rejected_total"] == (
            "熔断器拒绝调用次数（按依赖与状态 open / half_open）。"
        )
        assert METRIC_DOCS["bms_fallback_action_total"] == (
            "降级动作触发次数（按依赖与动作 raise / default / skip / degrade）。"
        )

    async def test_prometheus_render_exposes_help_and_service_label(self) -> None:
        """熔断与降级指标经 Prometheus 渲染带 service 标签与登记 HELP。"""
        metrics = PrometheusMetrics("platform")
        breaker = InProcessCircuitBreaker(policy=CircuitBreakerPolicy(failure_threshold=1), metrics=metrics)
        fallback = MatrixFallbackPolicy(metrics=metrics)

        await breaker.record_failure("external_api")
        assert await breaker.allow("external_api") is False
        await fallback.resolve("redis")
        body, content_type = metrics.render() or (b"", "")
        text = body.decode("utf-8")

        assert "text/plain" in content_type
        for name in _EXPECTED_METRICS:
            assert f"HELP {name} {METRIC_DOCS[name]}" in text
        assert 'bms_circuit_breaker_state{dependency="external_api",service="platform",state="open"} 1.0' in text
        transition_line = (
            'bms_circuit_breaker_transition_total{dependency="external_api",'
            'from="closed",service="platform",to="open"} 1.0'
        )
        assert transition_line in text
        assert (
            'bms_circuit_breaker_rejected_total{dependency="external_api",service="platform",state="open"} 1.0' in text
        )
        assert 'bms_fallback_action_total{action="degrade",dependency="redis",service="platform"} 1.0' in text


class TestAlertRules(UnitCase):
    """告警规则与 promtool 结构单测资产。"""

    def test_circuit_alert_rules_declared(self) -> None:
        """bms-circuit 组存在三条熔断 / 降级 warning 规则且表达式 / 窗口 / 标签 / 注解齐全。"""
        rules = _alerts_by_name(_load_yaml(_RULES))
        by_name = {name: rule for name, rule in rules}

        for name in ("BmsCircuitBreakerOpenWarning", "BmsCircuitBreakerRejectedWarning", "BmsFallbackActionWarning"):
            assert name in by_name, f"缺少告警规则：{name}"
            rule = by_name[name]
            assert rule["for"] in ("1m", "2m", "5m")
            assert rule["labels"] == {"severity": "warning", "component": "circuit"}
            annotations = cast("Any", rule["annotations"])
            assert "{{ $labels.service }}" in str(annotations["summary"])
            assert "{{ $labels.dependency }}" in str(annotations["summary"])
            assert str(annotations["description"]).strip()

        opened = by_name["BmsCircuitBreakerOpenWarning"]
        assert cast("str", opened["expr"]).strip() == 'bms_circuit_breaker_state{state="open"} == 1'
        assert opened["for"] == "1m"

        rejected = by_name["BmsCircuitBreakerRejectedWarning"]
        rejected_expr = cast("str", rejected["expr"])
        assert "sum by (service, dependency, state)" in rejected_expr
        assert "bms_circuit_breaker_rejected_total" in rejected_expr
        assert "[5m]" in rejected_expr
        assert "> 0" in rejected_expr
        assert rejected["for"] == "2m"

        fallback = by_name["BmsFallbackActionWarning"]
        fallback_expr = cast("str", fallback["expr"])
        assert "sum by (service, dependency, action)" in fallback_expr
        assert 'bms_fallback_action_total{action!="raise"}' in fallback_expr
        assert "[10m]" in fallback_expr
        assert "> 0" in fallback_expr
        assert fallback["for"] == "5m"

        # 阶段十三既有规则组保持存在（不被本任务改写）。
        existing_names = {name for name, _rule in rules}
        for name in (
            "BmsDependencyNotReady",
            "BmsHighErrorRate",
            "BmsBackupDailySuccessWarning",
            "BmsCacheAdminFailedWarning",
            "BmsCacheReadThroughErrorWarning",
        ):
            assert name in existing_names

    def test_promtool_case_file_structure(self) -> None:
        """规则单测文件引用 bms-slo.yml，覆盖三条规则触发与未触发断言。"""
        doc = _load_yaml(_RULE_TEST)
        rules_doc = _load_yaml(_RULES)
        declared = {name for name, _rule in _alerts_by_name(rules_doc)}

        assert doc["rule_files"] == ["../bms-slo.yml"]
        assert doc["evaluation_interval"] == "1m"
        tests = cast("Any", doc["tests"])
        assert len(tests) == 6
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
                    assert first["exp_labels"]["component"] == "circuit"
                else:
                    empty += 1
        assert names == ConcurrentStableList(
            (
                "熔断打开告警（持续1分钟）",
                "熔断正常（未打开不触发）",
                "熔断拒绝调用告警（5分钟窗口内拒绝>0持续2分钟）",
                "熔断正常（无拒绝不触发）",
                "非不降级动作触发告警（10分钟窗口内非raise>0持续5分钟）",
                "不降级动作不触发告警",
            )
        )
        assert set(referenced) == {
            "BmsCircuitBreakerOpenWarning",
            "BmsCircuitBreakerRejectedWarning",
            "BmsFallbackActionWarning",
        }
        assert referenced[0] in declared
        assert triggered == 3
        assert empty == 3


class TestGrafanaDashboardAndConfig(UnitCase):
    """熔断与降级看板结构校验与配置基线。"""

    def test_circuit_dashboard_declares_expected_panels(self) -> None:
        """bms-circuit.json 合法 JSON，含服务变量与覆盖四指标的面板。"""
        doc = cast("Any", json.loads(_DASHBOARD.read_text(encoding="utf-8")))

        assert doc["uid"] == "bms-circuit"
        assert doc["title"] == "BMS 熔断与降级"
        assert doc["schemaVersion"] == 39
        assert "circuit" in doc["tags"]
        variables = cast("Any", doc["templating"]["list"])
        assert [variable["name"] for variable in variables] == ["service"]

        panels = cast("Any", doc["panels"])
        assert len(panels) >= 4
        panel_ids: ConcurrentStableList[int] = ConcurrentStableList()
        expressions: ConcurrentStableList[str] = ConcurrentStableList()
        for panel in panels:
            panel_ids.add(cast("int", panel["id"]))
            assert panel["datasource"] == {"type": "prometheus", "uid": "prometheus"}
            targets = cast("Any", panel["targets"])
            assert targets
            for target in targets:
                expressions.add(cast("str", target["expr"]))
        assert len(set(panel_ids)) == len(panel_ids)
        joined = "\n".join(expressions)
        for metric in _EXPECTED_METRICS:
            assert metric in joined, f"看板未包含指标：{metric}"

    def test_config_baseline_enables_real_providers(self) -> None:
        """config.toml 默认启用真实熔断 / 降级提供者并含关键配置段。"""
        content = (_BACKEND_ROOT / "config.toml").read_text(encoding="utf-8")
        assert "[circuit_breaker]" in content
        assert 'provider = "in_process"' in content
        assert "failure_threshold = 5" in content
        assert "half_open_probe_timeout_seconds = 30" in content
        assert "[fallback]" in content
        assert 'provider = "matrix"' in content
        assert 'default_action = "raise"' in content
        assert "extra_protected_dependencies = []" in content
