"""规则与阈值复核（Kiwi 3667）：业务链路 SLO 规则 / 规则单测 / 看板静态校验。

阶段十四 05_01：只校验本任务新增的 `bms-business-slo` 组规则表达式、标签、注解、规则单测结构、
看板查询、配置 / Alertmanager 基线未变与阈值复核口径；不连真实可观测栈、不启容器，真实
`promtool test rules` 与可观测栈加载归 CI / 部署阶段（阶段计划 §7 第 8 项）。
"""

# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3667)

_REPO_ROOT = Path(__file__).resolve().parents[5]
"""仓库根（`bms/`）。"""

_BACKEND_ROOT = _REPO_ROOT / "backend"
_OBSERVABILITY = _REPO_ROOT / "deploy" / "observability"
_RULES = _OBSERVABILITY / "rules" / "bms-slo.yml"
_RULE_TEST = _OBSERVABILITY / "rules" / "tests" / "bms-business-slo.test.yml"
_DASHBOARD = _OBSERVABILITY / "grafana" / "dashboards" / "bms-business-slo.json"
_EXISTING_SLO_DASHBOARD = _OBSERVABILITY / "grafana" / "dashboards" / "bms-slo.json"
_ALERTMANAGER_TEMPLATE = _OBSERVABILITY / "alertmanager.yml.tmpl"
_PROMETHEUS_CONFIG = _OBSERVABILITY / "prometheus.yml"
_DASHBOARD_PROVISIONING = _OBSERVABILITY / "grafana" / "provisioning" / "dashboards" / "bms.yaml"
_DESIGN_DOC = (
    _REPO_ROOT
    / "bms文档"
    / "项目"
    / "14_性能加固与压测"
    / "任务"
    / "05_业务链路SLO规则"
    / "05_业务链路SLO规则_01_规则与阈值复核"
    / "设计"
    / "01_详细设计_01_规则与阈值复核.md"
)

_EXPECTED_RULES: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "BmsLoginSuccessRateWarning",
        "BmsLoginSuccessRateCritical",
        "BmsListQueryLatencyWarning",
        "BmsListQueryLatencyCritical",
        "BmsApprovalSubmitSuccessRateWarning",
        "BmsApprovalSubmitSuccessRateCritical",
    )
)
"""本任务六条业务链路 SLO 规则（三条链路 × warning / critical）。"""

_EXPECTED_ROUTES: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "(/api/v1)?/auth/login",
        "(/api/v1)?/users",
        "(/api/v1)?/wf/instances",
    )
)
"""三条链路的路由过滤正则（兼容相对模板与 /api/v1 前缀）。"""


def _load_yaml(path: Path) -> Any:
    """读取 YAML 文件。"""
    return cast("Any", yaml.safe_load(path.read_text(encoding="utf-8")))


def _norm(expr: object) -> str:
    """归一化 PromQL 空白（折叠换行与多空格）。"""
    return " ".join(str(expr).split())


def _alerts_by_name(rules_doc: Any) -> ConcurrentStableList[tuple[str, Any]]:
    """按告警名索引规则文件内全部告警规则。"""
    found: ConcurrentStableList[tuple[str, Any]] = ConcurrentStableList()
    for group in rules_doc["groups"]:
        for rule in group.get("rules", []):
            alert = rule.get("alert")
            if isinstance(alert, str):
                found.add((alert, rule))
    return found


class TestBusinessSloRules(UnitCase):
    """业务链路 SLO 规则实体与既有资产保留。"""

    def test_business_slo_group_declares_six_rules(self) -> None:
        """bms-business-slo 组 6 条规则：表达式 / for / 标签 / 注解与设计一致。"""
        rules_doc = _load_yaml(_RULES)
        groups = {group["name"]: group for group in rules_doc["groups"]}
        assert "bms-business-slo" in groups
        assert len(groups["bms-business-slo"]["rules"]) == 6
        by_name = {name: rule for name, rule in _alerts_by_name(rules_doc)}
        for name in _EXPECTED_RULES:
            assert name in by_name, f"缺少告警规则：{name}"

        expected_expr = {
            "BmsLoginSuccessRateWarning": (
                'sum by (service) (rate(bms_request_total{service="identity",method="POST",'
                'route=~"(/api/v1)?/auth/login",status!~"2.."}[5m]))'
                ' / sum by (service) (rate(bms_request_total{service="identity",method="POST",'
                'route=~"(/api/v1)?/auth/login"}[5m])) > 0.001'
            ),
            "BmsLoginSuccessRateCritical": (
                'sum by (service) (rate(bms_request_total{service="identity",method="POST",'
                'route=~"(/api/v1)?/auth/login",status!~"2.."}[5m]))'
                ' / sum by (service) (rate(bms_request_total{service="identity",method="POST",'
                'route=~"(/api/v1)?/auth/login"}[5m])) > 0.01'
            ),
            "BmsListQueryLatencyWarning": (
                "histogram_quantile(0.99, sum by (le, service) (rate(bms_request_duration_seconds_bucket"
                '{service="platform",method="GET",route=~"(/api/v1)?/users"}[5m]))) > 1'
            ),
            "BmsListQueryLatencyCritical": (
                "histogram_quantile(0.99, sum by (le, service) (rate(bms_request_duration_seconds_bucket"
                '{service="platform",method="GET",route=~"(/api/v1)?/users"}[5m]))) > 2'
            ),
            "BmsApprovalSubmitSuccessRateWarning": (
                'sum by (service) (rate(bms_request_total{service="workflow",method="POST",'
                'route=~"(/api/v1)?/wf/instances",status!~"2.."}[5m]))'
                ' / sum by (service) (rate(bms_request_total{service="workflow",method="POST",'
                'route=~"(/api/v1)?/wf/instances"}[5m])) > 0.0005'
            ),
            "BmsApprovalSubmitSuccessRateCritical": (
                'sum by (service) (rate(bms_request_total{service="workflow",method="POST",'
                'route=~"(/api/v1)?/wf/instances",status!~"2.."}[5m]))'
                ' / sum by (service) (rate(bms_request_total{service="workflow",method="POST",'
                'route=~"(/api/v1)?/wf/instances"}[5m])) > 0.005'
            ),
        }
        expected_for = {
            "BmsLoginSuccessRateWarning": "5m",
            "BmsLoginSuccessRateCritical": "2m",
            "BmsListQueryLatencyWarning": "5m",
            "BmsListQueryLatencyCritical": "2m",
            "BmsApprovalSubmitSuccessRateWarning": "5m",
            "BmsApprovalSubmitSuccessRateCritical": "2m",
        }
        expected_severity = {
            "BmsLoginSuccessRateWarning": "warning",
            "BmsLoginSuccessRateCritical": "critical",
            "BmsListQueryLatencyWarning": "warning",
            "BmsListQueryLatencyCritical": "critical",
            "BmsApprovalSubmitSuccessRateWarning": "warning",
            "BmsApprovalSubmitSuccessRateCritical": "critical",
        }
        for name in _EXPECTED_RULES:
            rule = by_name[name]
            assert _norm(rule["expr"]) == _norm(expected_expr[name])
            assert rule["for"] == expected_for[name]
            assert rule["labels"] == {"severity": expected_severity[name], "component": "business-slo"}
            annotations = cast("Any", rule["annotations"])
            assert "{{ $labels.service }}" in str(annotations["summary"])
            assert str(annotations["description"]).endswith("。")
        # 成功率规则采用未成功占比 > 错误预算，不使用 clamp_min，不设最低流量门槛。
        for name in (
            "BmsLoginSuccessRateWarning",
            "BmsLoginSuccessRateCritical",
            "BmsApprovalSubmitSuccessRateWarning",
            "BmsApprovalSubmitSuccessRateCritical",
        ):
            expr = _norm(by_name[name]["expr"])
            assert 'status!~"2.."' in expr
            assert "clamp_min" not in expr
            assert 'status=~"2.."' not in expr

    def test_alert_annotations_match_designed_text(self) -> None:
        """六条规则 summary / description 与详细设计 §6.1 逐字一致。"""
        by_name = {name: rule for name, rule in _alerts_by_name(_load_yaml(_RULES))}
        expected = {
            "BmsLoginSuccessRateWarning": (
                "登录成功率低于 SLO（{{ $labels.service }}）",
                "最近 5 分钟登录请求 HTTP 2xx 占比低于 99.9%（未成功占比高于 0.1%）且持续 5 分钟；"
                "4xx 与 5xx 均计入未成功，检查 identity 登录链路与依赖连接池。",
            ),
            "BmsLoginSuccessRateCritical": (
                "登录成功率显著低于 SLO（{{ $labels.service }}）",
                "最近 5 分钟登录请求 HTTP 2xx 占比低于 99.0%（未成功占比高于 1.0%）且持续 2 分钟；"
                "明显恶化，立即排查 identity 服务容量、依赖熔断与登录限流。",
            ),
            "BmsListQueryLatencyWarning": (
                "列表查询 P99 延迟超过 SLO（{{ $labels.service }}）",
                "最近 5 分钟列表查询（GET /users）P99 延迟超过 1 秒且持续 5 分钟；"
                "检查 platform 事件循环、响应序列化、连接池与查询索引。",
            ),
            "BmsListQueryLatencyCritical": (
                "列表查询 P99 延迟显著超过 SLO（{{ $labels.service }}）",
                "最近 5 分钟列表查询（GET /users）P99 延迟超过 2 秒且持续 2 分钟；"
                "明显恶化，立即排查 platform 容量与依赖状态。",
            ),
            "BmsApprovalSubmitSuccessRateWarning": (
                "审批提交成功率低于 SLO（{{ $labels.service }}）",
                "最近 5 分钟审批提交请求 HTTP 2xx 占比低于 99.95%（未成功占比高于 0.05%）且持续 5 分钟；"
                "4xx 与 5xx 均计入未成功，检查 workflow 审批写入事务、发件箱与连接池。",
            ),
            "BmsApprovalSubmitSuccessRateCritical": (
                "审批提交成功率显著低于 SLO（{{ $labels.service }}）",
                "最近 5 分钟审批提交请求 HTTP 2xx 占比低于 99.5%（未成功占比高于 0.5%）且持续 2 分钟；"
                "明显恶化，立即排查 workflow 连接池、幂等重放与依赖状态。",
            ),
        }
        for name in _EXPECTED_RULES:
            annotations = cast("Any", by_name[name]["annotations"])
            summary, description = expected[name]
            assert annotations["summary"] == summary
            assert annotations["description"] == description

    def test_route_regex_matches_relative_and_prefixed_paths(self) -> None:
        """路由兼容正则同时匹配相对模板与 /api/v1 完整路径，且不匹配多余前缀。"""
        rules_text = _RULES.read_text(encoding="utf-8")
        for pattern in _EXPECTED_ROUTES:
            assert f'route=~"{pattern}"' in rules_text
            relative = pattern.replace("(/api/v1)?", "")
            assert re.fullmatch(pattern, relative) is not None
            assert re.fullmatch(pattern, f"/api/v1{relative}") is not None
            assert re.fullmatch(pattern, f"/other{relative}") is None

    def test_existing_groups_and_rules_preserved(self) -> None:
        """既有 10 组与代表性规则保留；仅过时描述更新，表达式 / 阈值 / for 未变。"""
        rules_doc = _load_yaml(_RULES)
        groups = {group["name"]: group for group in rules_doc["groups"]}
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
            "bms-slow-sql",
        }
        assert existing_groups <= set(groups)
        assert len(groups["bms-http-slo"]["rules"]) == 3
        assert len(groups["bms-circuit"]["rules"]) == 3
        assert len(groups["bms-ratelimit"]["rules"]) == 2
        assert len(groups["bms-slow-sql"]["rules"]) == 1

        by_name = {name: rule for name, rule in _alerts_by_name(rules_doc)}
        high = by_name["BmsHighErrorRate"]
        assert _norm(high["expr"]) == (
            'sum by (service) (rate(bms_request_total{status=~"5.."}[5m]))'
            " / sum by (service) (rate(bms_request_total[5m])) > 0.001"
        )
        assert high["for"] == "5m"
        assert high["labels"] == {"severity": "warning", "component": "http"}

        critical = by_name["BmsCriticalErrorRate"]
        assert _norm(critical["expr"]) == (
            'sum by (service) (rate(bms_request_total{status=~"5.."}[5m]))'
            " / sum by (service) (rate(bms_request_total[5m])) > 0.05"
        )
        assert critical["for"] == "2m"
        assert critical["labels"] == {"severity": "critical", "component": "http"}

        slow_p99 = by_name["BmsSlowRequestsP99"]
        assert _norm(slow_p99["expr"]) == (
            "histogram_quantile(0.99, sum by (le, service) (rate(bms_request_duration_seconds_bucket[5m]))) > 0.8"
        )
        assert slow_p99["for"] == "5m"
        assert slow_p99["labels"] == {"severity": "warning", "component": "http"}
        slow_description = str(cast("Any", slow_p99["annotations"])["description"])
        assert "bms-business-slo" in slow_description
        assert "随阶段十四压测复核" not in slow_description

    def test_socketio_anchor_only_without_empty_rule(self) -> None:
        """Socket.IO 仅保留锚点注释，无对应规则实体。"""
        rules_text = _RULES.read_text(encoding="utf-8")
        assert "Socket.IO 待办推送延迟 P95 ≤ 2s 仅保留锚点" in rules_text
        assert "不造空规则" in rules_text
        rules_doc = _load_yaml(_RULES)
        alert_names = {name for name, _rule in _alerts_by_name(rules_doc)}
        assert not [name for name in alert_names if "socket" in name.lower() or "todo" in name.lower()]
        assert alert_names >= set(_EXPECTED_RULES)


class TestBusinessSloRuleTestFile(UnitCase):
    """promtool 规则单测文件结构校验。"""

    def test_rule_test_file_structure(self) -> None:
        """12 条用例覆盖六条规则触发 / 未触发，标签与注解与规则逐字一致。"""
        doc = _load_yaml(_RULE_TEST)
        rules_doc = _load_yaml(_RULES)
        rules_by_name = {name: rule for name, rule in _alerts_by_name(rules_doc)}

        assert doc["rule_files"] == ["../bms-slo.yml"]
        assert doc["evaluation_interval"] == "1m"
        tests = cast("Any", doc["tests"])
        assert len(tests) == 12
        names: ConcurrentStableList[str] = ConcurrentStableList()
        referenced: ConcurrentStableList[str] = ConcurrentStableList()
        triggered = 0
        empty = 0
        expected_names = ConcurrentStableList(
            (
                "登录成功率告警（未成功占比超0.1%持续5分钟）",
                "登录成功率正常（未成功未超阈值不触发）",
                "登录成功率严重告警（未成功占比超1%持续2分钟）",
                "登录成功率未显著恶化（未成功占比低于1%不触发严重）",
                "列表查询延迟告警（P99超1秒持续5分钟）",
                "列表查询延迟正常（P99未超1秒不触发）",
                "列表查询延迟严重告警（P99超2秒持续2分钟）",
                "列表查询延迟未显著恶化（P99低于2秒不触发严重）",
                "审批提交成功率告警（未成功占比超0.05%持续5分钟）",
                "审批提交成功率正常（未成功未超阈值不触发）",
                "审批提交成功率严重告警（未成功占比超0.5%持续2分钟）",
                "审批提交成功率未显著恶化（未成功占比低于0.5%不触发严重）",
            )
        )
        for case in tests:
            names.add(cast("str", case["name"]))
            assert case["start_timestamp"] == "2026-12-01T00:00:00Z"
            assert case["interval"] == "1m"
            series_list = cast("Any", case["input_series"])
            assert series_list
            for series in series_list:
                label = cast("str", series["series"])
                assert label.startswith("bms_request_total") or label.startswith("bms_request_duration_seconds_bucket")
                assert "route=" in label
                assert cast("str", series["values"])
            checks = cast("Any", case["alert_rule_test"])
            assert len(checks) == 1
            check = checks[0]
            assert check["eval_time"] == "10m"
            alertname = cast("str", check["alertname"])
            referenced.add(alertname)
            assert alertname in rules_by_name
            rule = rules_by_name[alertname]
            expected_alerts = cast("Any", check["exp_alerts"])
            if expected_alerts:
                triggered += 1
                first = cast("Any", expected_alerts[0])
                labels = cast("Any", first["exp_labels"])
                assert labels["severity"] == rule["labels"]["severity"]
                assert labels["component"] == "business-slo"
                assert labels["service"] in {"identity", "platform", "workflow"}
                rule_annotations = cast("Any", rule["annotations"])
                exp_annotations = cast("Any", first["exp_annotations"])
                assert exp_annotations["summary"] == str(rule_annotations["summary"]).replace(
                    "{{ $labels.service }}", str(labels["service"])
                )
                assert exp_annotations["description"] == rule_annotations["description"]
            else:
                empty += 1
        assert set(referenced) == set(_EXPECTED_RULES)
        assert triggered == 6
        assert empty == 6
        assert names == expected_names


class TestBusinessSloDashboardAndBaseline(UnitCase):
    """看板结构、既有资产保留、配置 / 模板基线与阈值复核口径。"""

    def test_dashboard_declares_expected_panels(self) -> None:
        """bms-business-slo.json 合法 JSON，含 service 变量与覆盖三条链路的 3 面板。"""
        doc = cast("Any", json.loads(_DASHBOARD.read_text(encoding="utf-8")))
        assert doc["uid"] == "bms-business-slo"
        assert doc["title"] == "BMS 业务链路 SLO"
        assert doc["schemaVersion"] == 39
        assert {"bms", "observability", "business-slo"} <= set(doc["tags"])
        variables = cast("Any", doc["templating"]["list"])
        assert [variable["name"] for variable in variables] == ["service"]
        assert variables[0]["query"]["query"] == "label_values(bms_request_total, service)"

        panels = cast("Any", doc["panels"])
        assert len(panels) == 3
        panel_ids: ConcurrentStableList[int] = ConcurrentStableList()
        expressions: ConcurrentStableList[str] = ConcurrentStableList()
        titles: ConcurrentStableList[str] = ConcurrentStableList()
        descriptions: ConcurrentStableList[str] = ConcurrentStableList()
        for panel in panels:
            panel_ids.add(cast("int", panel["id"]))
            assert panel["type"] == "timeseries"
            assert panel["datasource"] == {"type": "prometheus", "uid": "prometheus"}
            titles.add(cast("str", panel["title"]))
            descriptions.add(cast("str", panel["description"]))
            targets = cast("Any", panel["targets"])
            assert targets
            for target in targets:
                assert target["datasource"] == {"type": "prometheus", "uid": "prometheus"}
                expressions.add(cast("str", target["expr"]))
        assert len(set(panel_ids)) == len(panel_ids)
        joined = "\n".join(expressions)
        for metric in ("bms_request_total", "bms_request_duration_seconds_bucket"):
            assert metric in joined
        for pattern in _EXPECTED_ROUTES:
            assert pattern in joined
        assert "histogram_quantile(0.99" in joined
        titles_text = "\n".join(titles)
        descriptions_text = "\n".join(descriptions)
        assert "SLO ≥ 99.9%" in titles_text
        assert "SLO ≤ 1s" in titles_text
        assert "SLO ≥ 99.95%" in titles_text
        assert "99.9%" in descriptions_text
        assert "1s" in descriptions_text
        assert "99.95%" in descriptions_text

    def test_existing_dashboards_and_rule_tests_preserved(self) -> None:
        """既有看板与规则单测文件保留，bms-slo.json 未被本任务改动。"""
        slo_dashboard = cast("Any", json.loads(_EXISTING_SLO_DASHBOARD.read_text(encoding="utf-8")))
        assert slo_dashboard["uid"] == "bms-slo"
        assert len(cast("Any", slo_dashboard["panels"])) == 8
        for name in ("bms-backup.json", "bms-cache.json", "bms-circuit.json", "bms-ratelimit.json"):
            assert (_OBSERVABILITY / "grafana" / "dashboards" / name).is_file()
        for name in ("bms-backup.test.yml", "bms-cache.test.yml", "bms-capacity.test.yml", "bms-circuit.test.yml"):
            assert (_OBSERVABILITY / "rules" / "tests" / name).is_file()
        for name in ("bms-ratelimit.test.yml", "bms-slow-sql.test.yml"):
            rule_test = _load_yaml(_OBSERVABILITY / "rules" / "tests" / name)
            assert rule_test["rule_files"] == ["../bms-slo.yml"]

    def test_config_and_alertmanager_baseline_unchanged(self) -> None:
        """配置默认值、Alertmanager 模板与可观测加载配置保持基线不漂移。"""
        config = cast("Any", tomllib.loads((_BACKEND_ROOT / "config.toml").read_text(encoding="utf-8")))
        assert config["metrics"]["provider"] == "prometheus"
        assert config["log"]["slow_request_ms"] == 1000
        assert config["log"]["slow_sql_ms"] == 1000
        for filename, expected_slow_request in (
            ("config.dev.toml", 500),
            ("config.test.toml", 1000),
            ("config.prod.toml", 2000),
        ):
            env_config = cast("Any", tomllib.loads((_BACKEND_ROOT / filename).read_text(encoding="utf-8")))
            assert env_config["log"]["slow_request_ms"] == expected_slow_request

        alertmanager = _ALERTMANAGER_TEMPLATE.read_text(encoding="utf-8")
        assert 'severity="critical"' in alertmanager
        assert "receiver: default" in alertmanager
        assert "receiver: critical" in alertmanager
        assert 'equal: ["service"]' in alertmanager
        assert "bms-business-slo" not in alertmanager

        prometheus = _PROMETHEUS_CONFIG.read_text(encoding="utf-8")
        assert "/etc/prometheus/rules/*.yml" in prometheus
        provisioning = _DASHBOARD_PROVISIONING.read_text(encoding="utf-8")
        assert "path: /var/lib/grafana/dashboards" in provisioning

    def test_threshold_review_and_design_decision_record_present(self) -> None:
        """详细设计含 21 项决策记录与阈值复核 / Socket.IO / 未执行归口口径。"""
        design = _DESIGN_DOC.read_text(encoding="utf-8")
        assert "### 2.3 04_02 阈值复核输入" in design
        assert "### 6.1 规则组与告警实体" in design
        assert "### 6.2 指标与阈值复核口径" in design
        assert "### 6.3 规则单测与 Python 静态校验" in design
        assert "### 6.4 看板设计" in design
        assert "### 6.5 不改项与边界" in design
        assert "### 6.6 阈值复核记录与文档回写口径" in design
        assert "| 21 | 提交与执行顺序 |" in design
        assert "bms-business-slo" in design
        assert "目标不放宽" in design
        assert "Socket.IO 待办推送延迟" in design
        assert "promtool test rules" in design
        assert "计划 §7 第 8 项" in design
