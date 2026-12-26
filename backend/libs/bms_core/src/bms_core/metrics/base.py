"""指标能力域：数值采集契约（真实 Prometheus 接入随分布式与监控阶段回补）。

- `METRIC_KINDS`：指标类型清单（计数器 / 瞬时值 / 直方图，对应 Prometheus counter / gauge / histogram）。
- `METRIC_NAMES`：候选指标名清单（按《架构设计 · 可观测性》「指标采集」节六类登记，前缀 `bms_` 统一）；
  占位期**仅登记不校验**，真实实现按此登记并允许按需扩展。
- `DEPENDENCIES`：依赖标识清单**单向复用** `app/fallback/base.py`（metrics → fallback，不反向），
  使 `bms_dependency_up` 等依赖状态类指标的 `dependency` 标签口径与降级矩阵 / 熔断域一致。
- `BaseMetrics`：能力域中间层契约（`key = "metrics"`）——异步 `counter` / `gauge` / `histogram` 三入口。
- `get_metrics`：依赖注入提供者（应用级单例；公共依赖经 `app/api/deps.py` 统一导出）。

口径：基座只**记录**数值（不聚合、不暴露 HTTP 端点、不做业务判定）；Prometheus 采集端点（`/metrics`）、
标签维度与分位口径随回补阶段落地，调用面零改动。
"""

from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from typing import Protocol, cast

from fastapi import Request

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION, NULL_PLUGIN_NAME, BasePluggable, resolve_plugin
from bms_core.fallback.base import DEPENDENCIES

__all__ = [
    "DEPENDENCIES",
    "METRIC_KINDS",
    "METRIC_NAMES",
    "BaseMetrics",
    "CollectorLike",
    "MetricLabels",
    "get_metrics",
]

METRIC_KINDS: ConcurrentStableList[str] = ConcurrentStableList(("counter", "gauge", "histogram"))
"""指标类型清单：计数器（单调递增）/ 瞬时值 / 直方图（延迟等分布）。"""

METRIC_NAMES: ConcurrentStableList[str] = ConcurrentStableList(
    (
        "bms_request_total",
        "bms_request_duration_seconds",
        "bms_dependency_up",
        "bms_catalog_degraded",
        "bms_ws_connections",
        "bms_mq_backlog",
        "bms_ai_cost",
        "bms_boundary_cross_access_total",
        "bms_outbox_delivery_total",
        "bms_outbox_backlog",
        "bms_event_consume_total",
        "bms_event_consume_duration_seconds",
        "bms_event_consume_seconds_total",
        "bms_event_dead_letter_total",
        "bms_event_dead_letter_pending",
        "bms_event_dead_letter_age_seconds",
        "bms_audit_consume_lag_seconds",
        "bms_audit_write_total",
        "bms_audit_chain_valid",
        "bms_audit_chain_broken_total",
        "bms_audit_shard_next_month_ready",
        "bms_audit_shard_query_rejected_total",
        "bms_task_dispatch_total",
        "bms_task_run_total",
        "bms_task_retry_total",
        "bms_task_running",
        "bms_db_count",
        "bms_release_total",
        "bms_contract_breaking_total",
        "bms_txn_global_total",
        "bms_txn_branch_drive_total",
        "bms_txn_recovery_total",
        "bms_txn_hung",
        "bms_txn_leader_switch_total",
        "bms_txn_cleaned_total",
        "bms_capability_degrade_total",
        "bms_capability_resolve_error_total",
        "bms_capability_call_total",
        "bms_capability_denied_total",
        "bms_capability_grant_active",
        "bms_error_code_unknown_total",
        "bms_error_code_unresolved_total",
        "bms_workflow_engine_execute_total",
        "bms_workflow_engine_execute_seconds",
        "bms_workflow_snapshot_error_total",
        "bms_open_call_total",
        "bms_open_call_failed_total",
        "bms_open_rate_limited_total",
        "bms_open_call_failure_alert_total",
        "bms_open_quota_alert_total",
        "bms_open_quota_exceeded_total",
        "bms_webhook_push_total",
        "bms_webhook_push_backlog",
        "bms_webhook_auto_disabled_total",
        "bms_backup_run_total",
        "bms_backup_run_duration_seconds",
        "bms_backup_last_success_timestamp_seconds",
        "bms_backup_cleanup_total",
        "bms_cache_admin_total",
        "bms_cache_readthrough_total",
        "bms_cache_readthrough_load_seconds",
        "bms_circuit_breaker_state",
        "bms_circuit_breaker_transition_total",
        "bms_circuit_breaker_rejected_total",
        "bms_fallback_action_total",
        "bms_rate_limit_degraded",
        "bms_rate_limit_transition_total",
        "bms_rate_limit_fallback_total",
        "bms_slow_sql_total",
        "bms_slow_sql_duration_seconds",
    )
)
"""候选指标名清单（架构「指标采集」节六类 + 服务边界跨库访问计数 + 发件箱投递 + 库数量 + 阶段度量）：
请求量 / 延迟 / 依赖状态 / 服务目录降级 / 实时连接数 / 消息积压 / AI 成本 / 跨库访问数 /
发件箱投递与积压（积压按库键 `db_key` 出明细） /
库数量（`kind` ∈ platform / tenant / archive，标签含 `service`；06_02）/
审计链路容量（15_01）：消费时延直方图与按租户写入计数、链完整性（valid / broken）、次月分片就绪、
分片查询拒绝计数（按日志类型与拒绝原因）、
死信待处置数与最老未处置时长（按来源 + 库键）/
阶段度量（`bms_release_total` / `bms_contract_breaking_total` 由 CI 推送 Pushgateway、应用侧不记录；08_02）/
跨服务事务（05_07）：全局事务状态迁移、分支驱动结果、恢复驱动与悬挂、恢复器 leader 取得 /
跨产品能力寻址（07B `02_02`）：读侧降级（`{capability, consumer, mode}`）与能力取用失败（`{capability, consumer}`）/
跨产品能力分配（07B `02_04`）：调用计数（`{capability, consumer, result}`，覆盖调用量 / 失败率 / 越权）、
越权尝试（`{capability, consumer}`）与有效授权数（gauge，`{capability}`）/
跨产品错误码（07B `02_05`）：未登记码（`{code}`）与文案回退（`{code}`）计数 /
工作流引擎（01_02）：执行计数与延迟（`operation` / `result`）、快照错误计数（`reason`）/
开放接口调用（03_02）：调用量 / 失败 / 限流（`method` / `status`）、失败率告警计数与配额告警 / 超限计数 /
网络回调推送（04_02）：投递尝试计数（`result` ∈ success / failed / retry，成功率与失败率由此派生）、
积压待重试数（gauge）与连续失败自动停用计数 /
备份执行（05_02）：执行计数（`target` / `result`）、耗时直方图（`target` / `result`）、
最近成功完成时间（gauge，`target`）与清理结果计数（`result`，供备份成功 SLO 规则消费）/
缓存管理（03_02）：操作计数（`operation` ∈ stats / clean / refresh、`result` ∈ success / failed）/
熔断与降级（14_02_01）：熔断状态 gauge（`dependency` / `state`）、状态转换计数（`dependency` / `from` / `to`）、
拒绝调用计数（`dependency` / `state`）与降级动作计数（`dependency` / `action`）/
限流降级（14_02_02）：降级状态 gauge（`dependency`）、状态转换计数（`dependency` / `to`）与
回落计数（`dependency` / `operation`）/
慢 SQL 观测（14_03_02）：慢 SQL 命中计数（`db_kind` / `dialect` / `operation`）与耗时直方图
（仅命中慢阈值样本，同标签）。"""

MetricLabels = Mapping[str, str]
"""指标标签集（维度键值，如 `{"route": "/api/v1/users", "method": "GET"}`）。"""


class CollectorLike(Protocol):
    """自定义指标收集器的最小接口（`prometheus_client.core.Collector` 结构上满足）。

    只约束 `collect()` 一个方法，避免契约层直接依赖 `prometheus_client` 类型；
    快照式实现（产品侧采集器）由注册表拉取，而不是在事件点写入。
    """

    def collect(self) -> Iterable[object]:
        """产出当前指标快照。

        Returns:
            Iterable[object]: 指标家族集合（具体类型由实现决定）。
        """
        ...


class BaseMetrics(BasePluggable, ABC):
    """指标契约：计数器 / 瞬时值 / 直方图三入口。"""

    key: str = "metrics"
    plugin_key: str = "metrics"
    plugin_name: str = NULL_PLUGIN_NAME
    contract_version: str = DEFAULT_CONTRACT_VERSION

    @abstractmethod
    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """记录计数器（单调递增，如请求量）。

        Args:
            name: 指标名（建议取 `METRIC_NAMES` 之一）。
            value: 增量（默认 1.0）。
            labels: 标签集（可选）。
        """

    @abstractmethod
    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录瞬时值（可增可减，如实时连接数、依赖状态）。

        Args:
            name: 指标名（建议取 `METRIC_NAMES` 之一）。
            value: 当前值。
            labels: 标签集（可选）。
        """

    @abstractmethod
    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录直方图观测值（如请求耗时）。

        Args:
            name: 指标名（建议取 `METRIC_NAMES` 之一）。
            value: 观测值（如秒）。
            labels: 标签集（可选）。
        """

    def render(self) -> tuple[bytes, str] | None:
        """渲染指标暴露内容（供 `/metrics` 采集端点；真实实现回补）。

        Returns:
            tuple[bytes, str] | None: `(响应体, 内容类型)`；占位实现返回 `None`（端点按不支持处理，返回 404）。
        """
        return None

    def register_collector(self, collector: CollectorLike) -> bool:
        """注册自定义收集器（快照式实现的接入通道）。

        默认不支持（返回 `False`），既有实现与测试替身无需改动；真实实现覆盖并返回 `True`。
        重复注册属于实现错误，由实现方决定是否抛出。

        Args:
            collector: 只读收集器（`collect()` 产出当前指标快照）。

        Returns:
            bool: 是否注册成功；`False` 表示该实现不支持自定义收集器。
        """
        return False


def get_metrics(request: Request) -> BaseMetrics:
    """取应用级指标器（依赖注入提供者）。

    Args:
        request: 请求对象。

    Returns:
        BaseMetrics: 应用装配的指标器实例。
    """
    settings = cast("Settings", request.app.state.settings)
    return cast(
        "BaseMetrics",
        resolve_plugin(
            "metrics",
            settings.metrics.provider,
            expected_version=BaseMetrics.contract_version,
        ),
    )
