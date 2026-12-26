"""读穿三防观测资产静态校验（Kiwi 3659）：指标登记 / 告警规则 / 规则单测结构 / 看板。

不连真实可观测栈、不启容器：只校验本任务新增的登记、规则表达式与面板引用，
真实 `promtool test rules` 与可观测栈加载归 CI / 部署阶段（阶段计划 §7 第 8 项）。
"""

# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.metrics.base import METRIC_NAMES
from bms_core.metrics.prometheus import METRIC_DOCS, PrometheusMetrics
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3659)

_REPO_ROOT = Path(__file__).resolve().parents[5]
"""仓库根（`bms/`）。"""

_OBSERVABILITY = _REPO_ROOT / "deploy" / "observability"
_RULES = _OBSERVABILITY / "rules" / "bms-slo.yml"
_RULE_TEST = _OBSERVABILITY / "rules" / "tests" / "bms-cache.test.yml"
_DASHBOARD = _OBSERVABILITY / "grafana" / "dashboards" / "bms-cache.json"

_EXPECTED_METRICS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "bms_cache_readthrough_total",
        "bms_cache_readthrough_load_seconds",
    )
)
"""本任务登记的两个指标名。"""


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
    """指标名与 HELP 登记。"""

    def test_metric_names_and_help_docs_registered(self) -> None:
        """两指标登记于 METRIC_NAMES 且具备中文句号结尾 HELP。"""
        for name in _EXPECTED_METRICS:
            assert name in METRIC_NAMES, f"未登记指标名：{name}"
            assert name in METRIC_DOCS, f"缺少 HELP 文案：{name}"
            assert METRIC_DOCS[name].endswith("。")
        assert (
            METRIC_DOCS["bms_cache_readthrough_total"] == "缓存读穿次数（按域 / 结果；命中/空值/回源/跳过/异常/旁路）。"
        )
        assert METRIC_DOCS["bms_cache_readthrough_load_seconds"] == "缓存读穿回源耗时（秒；按域）。"

    async def test_prometheus_render_exposes_help_and_service_label(self) -> None:
        """Prometheus 渲染输出带 service 标签与登记 HELP。"""
        metrics = PrometheusMetrics("platform")

        await metrics.counter(
            "bms_cache_readthrough_total",
            labels={"domain": "dict", "result": "loaded"},
        )
        await metrics.histogram(
            "bms_cache_readthrough_load_seconds",
            value=0.12,
            labels={"domain": "dict"},
        )
        body, content_type = metrics.render() or (b"", "")
        text = body.decode("utf-8")

        assert "text/plain" in content_type
        assert f"HELP bms_cache_readthrough_total {METRIC_DOCS['bms_cache_readthrough_total']}" in text
        assert f"HELP bms_cache_readthrough_load_seconds {METRIC_DOCS['bms_cache_readthrough_load_seconds']}" in text
        assert 'bms_cache_readthrough_total{domain="dict",result="loaded",service="platform"} 1.0' in text
        assert 'bms_cache_readthrough_load_seconds_count{domain="dict",service="platform"} 1.0' in text


class TestAlertRules(UnitCase):
    """告警规则与 promtool 结构单测资产。"""

    def test_readthrough_alert_rule_declared(self) -> None:
        """bms-cache 组存在读穿异常 warning 规则且表达式 / 窗口 / 标签 / 注解齐全。"""
        rules = _alerts_by_name(_load_yaml(_RULES))
        by_name = {name: rule for name, rule in rules}

        assert "BmsCacheReadThroughErrorWarning" in by_name
        rule = by_name["BmsCacheReadThroughErrorWarning"]
        expr = cast("str", rule["expr"])
        assert "bms_cache_readthrough_total" in expr
        assert 'result="error"' in expr
        assert "[10m]" in expr
        assert "> 0" in expr
        assert "sum by (service, domain)" in expr
        assert rule["for"] == "5m"
        assert rule["labels"] == {"severity": "warning", "component": "cache"}
        annotations = cast("Any", rule["annotations"])
        assert "{{ $labels.service }}" in str(annotations["summary"])
        assert "{{ $labels.domain }}" in str(annotations["summary"])
        assert str(annotations["description"]).strip()
        existing_names = {name for name, _rule in rules}
        assert "BmsCacheAdminFailedWarning" in existing_names

    def test_promtool_case_file_structure(self) -> None:
        """规则单测文件引用 bms-slo.yml，覆盖读穿异常触发与未触发两类断言。"""
        doc = _load_yaml(_RULE_TEST)
        rules_doc = _load_yaml(_RULES)
        declared = {name for name, _rule in _alerts_by_name(rules_doc)}

        assert doc["rule_files"] == ["../bms-slo.yml"]
        assert doc["evaluation_interval"] == "1m"
        tests = cast("Any", doc["tests"])
        assert len(tests) == 2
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
                    assert first["exp_labels"]["component"] == "cache"
                    assert first["exp_labels"]["domain"] == "dict"
                else:
                    empty += 1
        assert names == ConcurrentStableList(
            (
                "读穿异常告警（10分钟窗口内 error>0 持续5分钟）",
                "读穿正常（无 error 不触发）",
            )
        )
        assert set(referenced) == {"BmsCacheReadThroughErrorWarning"}
        assert referenced[0] in declared
        assert triggered == 1
        assert empty == 1


class TestGrafanaDashboard(UnitCase):
    """缓存三防看板结构校验。"""

    def test_cache_dashboard_declares_expected_panels(self) -> None:
        """bms-cache.json 合法 JSON，含服务变量与覆盖读穿结果 / 空值 / 跳过 / 耗时 / 异常的面板。"""
        doc = cast("Any", json.loads(_DASHBOARD.read_text(encoding="utf-8")))

        assert doc["uid"] == "bms-cache"
        assert doc["title"] == "BMS 缓存三防"
        assert doc["schemaVersion"] == 39
        assert "cache" in doc["tags"]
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
        for metric in (
            "bms_cache_readthrough_total",
            "bms_cache_readthrough_load_seconds_bucket",
        ):
            assert metric in joined, f"看板未包含指标：{metric}"
        assert 'result="error"' in joined
        assert 'result="lock_skip"' in joined
        assert 'result="empty_hit"' in joined
