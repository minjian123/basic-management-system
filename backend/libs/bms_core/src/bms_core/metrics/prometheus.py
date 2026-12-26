"""metrics 能力域真实实现：Prometheus（`prometheus-client`）。

- `PrometheusMetrics`：`BaseMetrics` 真实实现（provider `prometheus`）——把 `counter` / `gauge` /
  `histogram` 落到进程内 `CollectorRegistry`，经 `render()` 暴露 Prometheus 文本格式供 `/metrics` 采集。
- `DEFAULT_BUCKETS`：请求延迟类直方图缺省桶（5ms~10s，覆盖 Web 请求量级）。
- `SERVICE_LABEL`：服务归因标签名——实现**统一注入** `service`（架构「指标采集」按服务归因），
  调用方无需重复传递；调用方若已传同值则等价。
- `METRIC_DOCS`：候选指标名 → 文档字符串（`HELP` 文本）；未登记名回退通用文案。

口径：
- 标签基数由调用方负责有界（如 HTTP `route` 用路由模板而非原始 path）；`version` 不进指标标签，
  由 Prometheus 抓取目标外部标签 / Grafana 变量归因（避免每次发布换时间线）。
- 指标对象按 `(kind, name, labelnames)` 缓存；同名跨类型 / 跨标签集冲突**早失败**（`ValueError`），
  防静默串指标。`workers=1`（一服务一容器）下无需多进程聚合；多 worker 随扩展评估（见任务设计开放项）。
"""

from typing import Any, cast

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.metrics.base import BaseMetrics, CollectorLike, MetricLabels

__all__ = [
    "DEFAULT_BUCKETS",
    "METRIC_DOCS",
    "SERVICE_LABEL",
    "PrometheusMetrics",
]

SERVICE_LABEL = "service"
"""服务归因标签名（实现统一注入）。"""

DEFAULT_BUCKETS: ConcurrentStableList[float] = ConcurrentStableList(
    (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
)
"""直方图缺省桶（秒；5ms~10s，覆盖 Web 请求延迟量级）。"""

METRIC_DOCS: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        "bms_request_total": "HTTP 请求总数（按服务 / 方法 / 路由 / 状态码）。",
        "bms_request_duration_seconds": "HTTP 请求耗时（秒；按服务 / 方法 / 路由）。",
        "bms_dependency_up": "依赖就绪状态（1 就绪 / 0 未就绪；按服务 / 依赖）。",
        "bms_catalog_degraded": "服务目录降级状态（1 快照不可达 / 0 可达；按服务）。",
        "bms_db_count": "库数量（按服务与库类别 platform / tenant / archive）。",
        "bms_boundary_cross_access_total": "跨服务边界访问次数（按服务 / 表前缀 / 归属 / 操作）。",
        "bms_outbox_delivery_total": "发件箱投递次数（按服务 / 结果）。",
        "bms_outbox_backlog": "发件箱积压（按服务 / 库键）。",
        "bms_event_consume_total": "事件消费次数（按消费组 / 结果）。",
        "bms_event_consume_duration_seconds": "事件处理器单次调用耗时（秒；按消费组 / 结果）。",
        "bms_event_consume_seconds_total": "事件消费批处理累计耗时（秒；按组 / 结果）。",
        "bms_event_dead_letter_total": "事件转死信次数（按消费组）。",
        "bms_event_dead_letter_pending": "待处置死信条数（按来源 / 库键）。",
        "bms_event_dead_letter_age_seconds": "最老待处置死信距今秒数（按来源 / 库键；无待处置为 0）。",
        "bms_audit_consume_lag_seconds": "审计日志消费时延（事件发生到落库完成，秒；按日志类型）。",
        "bms_audit_write_total": "审计日志写入条数（按日志类型 / 租户）。",
        "bms_audit_chain_valid": "审计链最近一次校验结果（1 完整 / 0 断裂；按日志类型）。",
        "bms_audit_chain_broken_total": "审计链累计检出断裂次数（按日志类型）。",
        "bms_audit_shard_next_month_ready": "次月审计分片是否就绪（1 / 0；按日志类型）。",
        "bms_audit_shard_query_rejected_total": "审计分片查询拒绝次数（按日志类型与拒绝原因）。",
        "bms_release_total": "服务发布次数（按服务 / 结果；CI 推送 Pushgateway）。",
        "bms_contract_breaking_total": "契约破坏性变更数（按服务；CI 推送 Pushgateway）。",
        "bms_txn_global_total": "全局事务数（按服务 / 状态）。",
        "bms_txn_branch_drive_total": "分支驱动次数（按服务 / 结果）。",
        "bms_txn_recovery_total": "恢复驱动次数（按服务 / 动作）。",
        "bms_txn_hung": "悬挂（非终态）全局事务数（按服务）。",
        "bms_txn_leader_switch_total": "恢复器 leader 切换次数（按服务）。",
        "bms_txn_cleaned_total": "账本清理删除行数（按服务 / 对象 global·branch·recovery）。",
        "bms_webhook_push_total": "网络回调推送尝试数（按结果 success / failed / retry）。",
        "bms_webhook_push_backlog": "网络回调待重试 / 待投递积压数（gauge）。",
        "bms_webhook_auto_disabled_total": "网络回调连续失败自动停用订阅次数。",
        "bms_backup_run_total": "备份执行次数（按服务 / 目标 / 结果）。",
        "bms_backup_run_duration_seconds": "备份执行耗时（秒；按服务 / 目标 / 结果）。",
        "bms_backup_last_success_timestamp_seconds": "最近一次备份成功完成时刻（Unix 秒；按服务 / 目标）。",
        "bms_backup_cleanup_total": "备份记录清理 / 超时回收执行次数（按服务 / 结果）。",
        "bms_cache_admin_total": "缓存管理操作次数（按服务 / 操作 / 结果）。",
        "bms_cache_readthrough_total": "缓存读穿次数（按域 / 结果；命中/空值/回源/跳过/异常/旁路）。",
        "bms_cache_readthrough_load_seconds": "缓存读穿回源耗时（秒；按域）。",
        "bms_circuit_breaker_state": "熔断器当前状态（1 当前态 / 0 其他态；按依赖与状态 closed / open / half_open）。",
        "bms_circuit_breaker_transition_total": "熔断器状态转换次数（按依赖与状态 from / to）。",
        "bms_circuit_breaker_rejected_total": "熔断器拒绝调用次数（按依赖与状态 open / half_open）。",
        "bms_fallback_action_total": "降级动作触发次数（按依赖与动作 raise / default / skip / degrade）。",
        "bms_rate_limit_degraded": "限流降级状态（1 降级后回落进程内计数 / 0 Redis 正常；按依赖）。",
        "bms_rate_limit_transition_total": "限流降级状态转换次数（按依赖与目标状态 degraded / recovered）。",
        "bms_rate_limit_fallback_total": "限流降级回落进程内实现次数（按依赖与操作 check / reset / peek）。",
        "bms_slow_sql_total": "慢 SQL 命中次数（按库类别 / 方言 / 操作类型 read / write / ddl / unknown）。",
        "bms_slow_sql_duration_seconds": "慢 SQL 执行耗时（秒；仅命中慢阈值的语句，按库类别 / 方言 / 操作类型）。",
    }
)
"""候选指标名 → HELP 文档（未登记名回退通用文案）。"""

_DEFAULT_DOC = "BMS 指标。"


class PrometheusMetrics(BaseMetrics):
    """Prometheus 指标实现：三入口落到独立 `CollectorRegistry`，`render()` 暴露采集文本。"""

    plugin_name = "prometheus"

    def __init__(self, service: str, *, registry: CollectorRegistry | None = None) -> None:
        """初始化。

        Args:
            service: 服务身份（`settings.app.service`；作为统一注入的 `service` 标签值）。
            registry: 采集注册表；缺省新建独立注册表（隔离全局默认注册表，便于多服务同进程测试）。
        """
        self._service = service
        self._registry = registry if registry is not None else CollectorRegistry()
        self._metrics: ConcurrentStableDict[tuple[str, str, ConcurrentStableFrozenList[str]], Any] = (
            ConcurrentStableDict()
        )

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """记录计数器（单调递增）。

        Args:
            name: 指标名。
            value: 增量（默认 1.0）。
            labels: 标签集（可选；`service` 由实现统一注入）。
        """
        self._record("counter", name, labels).inc(value)

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录瞬时值（可增可减）。

        Args:
            name: 指标名。
            value: 当前值。
            labels: 标签集（可选；`service` 由实现统一注入）。
        """
        self._record("gauge", name, labels).set(value)

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录直方图观测值（如请求耗时）。

        Args:
            name: 指标名。
            value: 观测值（如秒）。
            labels: 标签集（可选；`service` 由实现统一注入）。
        """
        self._record("histogram", name, labels).observe(value)

    def render(self) -> tuple[bytes, str] | None:
        """渲染 Prometheus 文本格式。

        Returns:
            tuple[bytes, str]: `(响应体, 内容类型)`。
        """
        return generate_latest(self._registry), CONTENT_TYPE_LATEST

    def register_collector(self, collector: CollectorLike) -> bool:
        """注册自定义收集器（快照式实现，与写入式指标共用同一注册表）。

        Args:
            collector: 只读收集器（`collect()` 产出当前指标快照）。

        Returns:
            bool: 恒为 `True`（Prometheus 实现支持自定义收集器）。

        Raises:
            ValueError: 同一收集器重复注册（`prometheus_client` 的早失败语义）。
        """
        self._registry.register(cast("Any", collector))
        return True

    def _record(self, kind: str, name: str, labels: MetricLabels | None) -> Any:
        """取带标签的指标子对象（惰性建指标并按标签集固定标签名）。

        Args:
            kind: 指标类型（counter / gauge / histogram）。
            name: 指标名。
            labels: 调用方标签集（`service` 由实现注入）。

        Returns:
            Any: 已绑定标签的指标子对象（`.inc` / `.set` / `.observe`）。
        """
        merged: ConcurrentStableDict[str, str] = ConcurrentStableDict({SERVICE_LABEL: self._service})
        if labels:
            merged.update(labels.items())
        metric = self._metric(kind, name, ConcurrentStableFrozenList(sorted(merged)))
        return metric.labels(**merged)

    def _metric(self, kind: str, name: str, labelnames: ConcurrentStableFrozenList[str]) -> Any:
        """取 / 建指标对象（同名跨类型或跨标签集冲突早失败）。

        Args:
            kind: 指标类型。
            name: 指标名。
            labelnames: 已排序标签名（含注入的 `service`；**作字典键须内容哈希**，故落不可变形态）。

        Returns:
            Any: `prometheus_client` 指标对象。

        Raises:
            ValueError: 同名指标已按不同类型或不同标签集登记。
        """
        key = (kind, name, labelnames)
        existing = self._metrics.get(key)
        if existing is not None:
            return existing
        for other_kind, other_name, other_labels in self._metrics:
            if other_name == name and (other_kind != kind or other_labels != labelnames):
                raise ValueError(
                    f"指标 {name} 定义冲突：已登记 {other_kind}{list(other_labels)}，"
                    f"现为 {kind}{list(labelnames)}（同名指标的类型与标签集必须一致）"
                )
        doc = METRIC_DOCS.get(name, _DEFAULT_DOC)
        metric: Any
        if kind == "counter":
            metric = Counter(name, doc, labelnames=list(labelnames), registry=self._registry)
        elif kind == "gauge":
            metric = Gauge(name, doc, labelnames=list(labelnames), registry=self._registry)
        elif kind == "histogram":
            metric = Histogram(name, doc, labelnames=list(labelnames), buckets=DEFAULT_BUCKETS, registry=self._registry)
        else:  # pragma: no cover - 类型白名单由 METRIC_KINDS 约束
            raise ValueError(f"未知指标类型：{kind}")
        self._metrics.set(key, metric)
        return metric
