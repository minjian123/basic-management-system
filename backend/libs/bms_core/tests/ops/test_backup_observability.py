"""指标告警规则与链路可见性（Kiwi 3652）：规则 / 单测 / 面板 / 告警模板 / collector / 指标登记静态校验。

文档断言（不连真实可观测栈、不启容器）：盯住备份与缓存规则阈值、promtool 单测结构、Grafana 面板查询、
Alertmanager 备份专用抑制、otel-collector → Tempo 配置以及 03_02 指标 HELP 文案。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportMissingTypeStubs=false, reportUnnecessaryCast=false

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest
import yaml

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.metrics.base import METRIC_NAMES
from bms_core.metrics.prometheus import METRIC_DOCS, PrometheusMetrics
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3652)

_REPO_ROOT = Path(__file__).resolve().parents[5]
"""仓库根（`bms/`）。"""

_OBS = _REPO_ROOT / "deploy" / "observability"
_RULES = _OBS / "rules" / "bms-slo.yml"
_RULE_TEST = _OBS / "rules" / "tests" / "bms-backup.test.yml"
_DASHBOARD = _OBS / "grafana" / "dashboards" / "bms-backup.json"
_ALERTMANAGER_TEMPLATE = _OBS / "alertmanager.yml.tmpl"
_OTEL_COLLECTOR = _OBS / "otel-collector.yaml"
_TEMPO = _OBS / "tempo.yaml"
_DATASOURCES = _OBS / "grafana" / "provisioning" / "datasources" / "bms.yaml"
_RENDER_SCRIPT = _REPO_ROOT / "scripts" / "tools" / "observability" / "render_alertmanager.py"

_BACKUP_CACHE_ALERTS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "BmsBackupDailySuccessWarning",
        "BmsBackupDailySuccessCritical",
        "BmsBackupRunFailedWarning",
        "BmsBackupRunFailedCritical",
        "BmsCacheAdminFailedWarning",
    )
)
"""03_02 新增 5 条告警规则名。"""


def _load_yaml(path: Path) -> Any:
    """读取 YAML 文件。"""
    return cast("Any", yaml.safe_load(path.read_text(encoding="utf-8")))


def _load_render_module() -> ModuleType:
    """按文件路径加载 Alertmanager 渲染脚本（`scripts/` 不是包）。"""
    spec = importlib.util.spec_from_file_location("render_alertmanager_03_02", _RENDER_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 render_alertmanager.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["render_alertmanager_03_02"] = module
    spec.loader.exec_module(module)
    return module


def _alerts_by_name(rules_doc: Any) -> ConcurrentStableDict[str, Any]:
    """按告警名索引规则文件内全部告警规则。"""
    found: ConcurrentStableDict[str, Any] = ConcurrentStableDict()
    for group in rules_doc["groups"]:
        for rule in group.get("rules", []):
            alert = rule.get("alert")
            if isinstance(alert, str):
                found.set(alert, rule)
    return found


def _inhibit_rules(rendered: Any) -> ConcurrentStableList[Any]:
    """取 Alertmanager 渲染配置的抑制规则列表。"""
    rules: ConcurrentStableList[Any] = ConcurrentStableList()
    for rule in rendered.get("inhibit_rules", []):
        rules.add(rule)
    return rules


class TestAlertRules(UnitCase):
    """规则文件与 promtool 单测结构。"""

    def test_backup_and_cache_rules_declared(self) -> None:
        """5 条新增规则的表达式阈值 / 窗口 / 标签 / 注解齐全。"""
        rules = _alerts_by_name(_load_yaml(_RULES))

        for name in _BACKUP_CACHE_ALERTS:
            assert name in rules, f"缺少告警规则：{name}"
        daily_warning = rules["BmsBackupDailySuccessWarning"]
        daily_critical = rules["BmsBackupDailySuccessCritical"]
        assert "bms_backup_last_success_timestamp_seconds" in daily_warning["expr"]
        assert "> 93600" in daily_warning["expr"]
        assert "> 172800" in daily_critical["expr"]
        assert daily_warning["labels"] == {"severity": "warning", "component": "backup"}
        assert daily_critical["labels"] == {"severity": "critical", "component": "backup"}
        assert daily_warning["for"] == "5m"
        assert daily_critical["for"] == "5m"

        failed_warning = rules["BmsBackupRunFailedWarning"]
        failed_critical = rules["BmsBackupRunFailedCritical"]
        assert "bms_backup_run_total" in failed_warning["expr"]
        assert 'result="failed"' in failed_warning["expr"]
        assert "[1h]" in failed_warning["expr"]
        assert "[6h]" in failed_critical["expr"]
        assert ">= 4" in failed_critical["expr"]
        assert failed_warning["labels"] == {"severity": "warning", "component": "backup"}
        assert failed_critical["labels"] == {"severity": "critical", "component": "backup"}

        cache_warning = rules["BmsCacheAdminFailedWarning"]
        assert "bms_cache_admin_total" in cache_warning["expr"]
        assert 'result="failed"' in cache_warning["expr"]
        assert "[10m]" in cache_warning["expr"]
        assert cache_warning["labels"] == {"severity": "warning", "component": "cache"}
        assert cache_warning["for"] == "5m"

        for name in _BACKUP_CACHE_ALERTS:
            annotations = rules[name]["annotations"]
            assert annotations["summary"].strip()
            assert annotations["description"].strip()

    def test_promtool_rule_test_file_structure(self) -> None:
        """promtool 单测文件引用 bms-slo.yml，覆盖备份成功 / 失败与缓存失败场景。"""
        doc = _load_yaml(_RULE_TEST)
        rules_doc = _load_yaml(_RULES)
        declared = _alerts_by_name(rules_doc)

        assert doc["rule_files"] == ["../bms-slo.yml"]
        assert doc["evaluation_interval"] == "1m"
        tests = cast("Any", doc["tests"])
        assert len(tests) == 4
        names: ConcurrentStableSet[str] = ConcurrentStableSet()
        for case in tests:
            names.add(cast("str", case["name"]))
        assert names == {
            "备份每日成功阈值（警告26h/严重48h）",
            "备份失败警告（1h内任一次失败尝试）",
            "备份失败严重（6h内失败≥4次）",
            "缓存管理操作失败警告（10分钟窗口）",
        }
        referenced: ConcurrentStableSet[str] = ConcurrentStableSet()
        for case in tests:
            checks = cast("Any", case["alert_rule_test"])
            for check in checks:
                referenced.add(cast("str", check["alertname"]))
                assert "exp_alerts" in check
        assert referenced == ConcurrentStableSet(_BACKUP_CACHE_ALERTS)
        assert all(name in declared for name in referenced)


class TestAlertmanagerTemplate(UnitCase):
    """Alertmanager 模板渲染与备份专用抑制。"""

    def test_rendered_template_keeps_routing_and_adds_backup_inhibit(self) -> None:
        """无凭据可渲染为合法 YAML；保留既有抑制并新增备份专用抑制配对。"""
        render_module = _load_render_module()
        rendered_text = cast(
            "str",
            render_module.render(_ALERTMANAGER_TEMPLATE.read_text(encoding="utf-8"), ConcurrentStableDict[str, str]()),
        )
        assert "$global_smtp_block" not in rendered_text
        assert "$default_receiver_block" not in rendered_text
        assert "$critical_receiver_block" not in rendered_text
        rendered = cast("Any", yaml.safe_load(rendered_text))

        assert rendered["route"]["receiver"] == "default"
        assert rendered["route"]["group_by"] == ["alertname", "service"]
        assert rendered["route"]["routes"][0]["matchers"] == ['severity="critical"']
        assert [receiver["name"] for receiver in rendered["receivers"]] == ["default", "critical"]

        inhibits = _inhibit_rules(rendered)
        assert any(
            rule.get("source_matchers") == ['severity="critical"']
            and rule.get("target_matchers") == ['severity="warning"']
            and rule.get("equal") == ["alertname", "service"]
            for rule in inhibits
        )
        assert any(
            rule.get("source_matchers") == ['severity="critical"']
            and rule.get("target_matchers") == ['severity="warning"']
            and rule.get("equal") == ["service"]
            for rule in inhibits
        )
        assert any(
            rule.get("source_matchers") == ['severity="critical"', 'component="backup"']
            and rule.get("target_matchers") == ['severity="warning"', 'component="backup"']
            and rule.get("equal") == ["service", "target"]
            for rule in inhibits
        )


class TestGrafanaDashboard(UnitCase):
    """新增备份与缓存面板结构及查询指标。"""

    def test_backup_dashboard_declares_expected_panels(self) -> None:
        """`bms-backup.json` 合法 JSON，7 个面板覆盖备份与缓存指标。"""
        doc = cast("Any", json.loads(_DASHBOARD.read_text(encoding="utf-8")))

        assert doc["uid"] == "bms-backup"
        assert doc["title"] == "BMS 备份与缓存"
        assert doc["schemaVersion"] == 39
        variables = cast("Any", doc["templating"]["list"])
        assert [variable["name"] for variable in variables] == ["service"]
        panels = cast("Any", doc["panels"])
        assert len(panels) == 7
        panel_ids: ConcurrentStableSet[int] = ConcurrentStableSet()
        expressions: ConcurrentStableList[str] = ConcurrentStableList()
        for panel in panels:
            panel_ids.add(cast("int", panel["id"]))
            assert panel["datasource"] == {"type": "prometheus", "uid": "prometheus"}
            for target in cast("Any", panel["targets"]):
                expressions.add(cast("str", target["expr"]))
        assert len(panel_ids) == 7
        joined = "\n".join(expressions)
        for metric in (
            "bms_backup_last_success_timestamp_seconds",
            "bms_backup_run_total",
            "bms_backup_run_duration_seconds_bucket",
            "bms_backup_cleanup_total",
            "bms_cache_admin_total",
        ):
            assert metric in joined, f"面板未包含指标：{metric}"


class TestCollectorTempoConfig(UnitCase):
    """collector 指向 Tempo、保留期与 Grafana 数据源一致。"""

    def test_otel_collector_exports_traces_to_tempo(self) -> None:
        """OTLP 接收 → otlp/tempo 导出；collector 处理链路与自指标保留。"""
        collector = _load_yaml(_OTEL_COLLECTOR)

        assert collector["receivers"]["otlp"]["protocols"]["http"]["endpoint"] == "0.0.0.0:4318"
        exporter = collector["exporters"]["otlp/tempo"]
        assert exporter["endpoint"] == "tempo:4317"
        pipelines = collector["service"]["pipelines"]
        assert pipelines["traces"]["receivers"] == ["otlp"]
        assert pipelines["traces"]["processors"] == ["memory_limiter", "batch"]
        assert pipelines["traces"]["exporters"] == ["otlp/tempo"]
        assert pipelines["metrics"]["exporters"] == ["prometheus"]

    def test_tempo_retention_and_grafana_datasource(self) -> None:
        """Tempo 本地存储 72h 保留 / 端口 3200，Grafana 数据源指向 tempo 服务。"""
        tempo = _load_yaml(_TEMPO)
        assert tempo["server"]["http_listen_port"] == 3200
        assert tempo["storage"]["trace"]["backend"] == "local"
        assert tempo["compactor"]["compaction"]["block_retention"] == "72h"

        datasources = _load_yaml(_DATASOURCES)["datasources"]
        by_uid = {cast("str", item["uid"]): item for item in cast("Any", datasources)}
        assert by_uid["tempo"]["url"] == "http://tempo:3200"
        assert by_uid["tempo"]["type"] == "tempo"
        assert by_uid["prometheus"]["url"] == "http://prometheus:9090"
        assert by_uid["loki"]["url"] == "http://loki:3100"


class TestMetricsRegistration(UnitCase):
    """03_02 指标名与 HELP 文案登记。"""

    def test_metric_names_and_help_docs_registered(self) -> None:
        """备份 4 项 + 缓存 1 项登记于 METRIC_NAMES 并具备中文 HELP。"""
        expected = (
            "bms_backup_run_total",
            "bms_backup_run_duration_seconds",
            "bms_backup_last_success_timestamp_seconds",
            "bms_backup_cleanup_total",
            "bms_cache_admin_total",
        )
        for name in expected:
            assert name in METRIC_NAMES, f"未登记指标名：{name}"
            assert name in METRIC_DOCS, f"缺少 HELP 文案：{name}"
            assert METRIC_DOCS[name].endswith("。")

    async def test_prometheus_render_injects_service_label_and_help(self) -> None:
        """采集输出带 service 标签与登记 HELP（备份 / 缓存指标）。"""
        metrics = PrometheusMetrics("platform")

        await metrics.counter(
            "bms_backup_run_total",
            labels=ConcurrentStableDict({"target": "db", "result": "success"}),
        )
        await metrics.gauge(
            "bms_backup_last_success_timestamp_seconds",
            value=1796083200.0,
            labels=ConcurrentStableDict({"target": "db"}),
        )
        await metrics.histogram(
            "bms_backup_run_duration_seconds",
            value=1.5,
            labels=ConcurrentStableDict({"target": "db", "result": "success"}),
        )
        await metrics.counter(
            "bms_cache_admin_total",
            labels=ConcurrentStableDict({"operation": "clean", "result": "failed"}),
        )
        body, _content_type = metrics.render() or (b"", "")
        text = body.decode("utf-8")

        assert "HELP bms_backup_run_total 备份执行次数（按服务 / 目标 / 结果）。" in text
        assert "HELP bms_cache_admin_total 缓存管理操作次数（按服务 / 操作 / 结果）。" in text
        assert 'bms_backup_run_total{result="success",service="platform",target="db"} 1.0' in text
        assert 'bms_cache_admin_total{operation="clean",result="failed",service="platform"} 1.0' in text
        assert 'bms_backup_last_success_timestamp_seconds{service="platform",target="db"} 1.7960832e+09' in text
