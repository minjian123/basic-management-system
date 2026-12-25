"""内置任务：清单登记 + 执行体（全部落地，执行体做真实动作或提交真实作业）。

内置任务在 `sys_task` 里有定义（种子入库）、有 cron、有执行记录：

- **孤儿分片清理**（03_01 已落地）：执行体为**触发型**——经服务间调用驱动 file 服务的内部清理端点
  （扫描 / 清理 / 置 `orphan` 全在 file 域，基座不跨库写文件表），返回执行摘要；
- **导出产物清理** / **打印产物清理**（04_03 落地）：同为触发型，分别向 platform / report 服务提交
  `platform.export.cleanup` 与 `print.artifact.cleanup` 作业；两者业务目的同族但数据零耦合
  （不同服务、不同 key 空间、不同保留期参数），故拆为两条独立任务，各自 cron 与任务日志；
- **审计链巡检**（06_01 落地）：触发型——向 platform 服务提交校验请求，逐类日志校验当前保留期内分片链。
- **注销租户清理**（04_03 落地）：提交型——向 tenant 服务提交 `tenant.purge.scan`；扫描 / 删库 / 发事件全在
  tenant 服务（基座不跨库删库），本执行体只负责「按日触发一次」。
- **审计日志归档** / **归档文件清理**（14_01 落地）：提交型——分别向 platform 服务提交
  `platform.archive.run` 与 `platform.archive.cleanup`；扫描 / 迁移 / 冷化 / 清理全在归档域，
  作业按日全局幂等（多租户任务行重复触发只落一条）；
- **软删除残留物理清理**（13_01 落地）：提交型——向 platform 服务提交
  `platform.recycle.purge`；扫描 / 批删 / 清理批次记录全在回收站域，按任务行的租户库执行。
- **网络回调推送重试扫描**（阶段十 04_02 落地）：提交型——向 open 服务提交 `open.webhook.retry`；
  扫描 / 签名投递 / 退避 / 自动停用全在 open 服务租户库，本执行体只负责按分钟窗口幂等提交一次作业。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.config import get_settings
from bms_core.core.exceptions import ConfigError, JobError, ServiceUnavailableError
from bms_core.core.paths import resolve_backend_root
from bms_core.core.roots import BaseValueObject
from bms_core.jobs.client import JobInternalClient, build_service_client
from bms_core.seed.datafile import DataFileError, DataPackage, load_data_file
from bms_core.servicecall.base import ServiceRequest
from bms_core.tasks.spec import TaskContext, TaskResult

__all__ = [
    "BUILTIN_TASK_SPECS",
    "BuiltinTaskSpec",
    "build_builtin_task_specs",
    "builtin_spec_of",
    "load_builtin_task_specs",
    "run_archive_audit_logs",
    "run_cleanup_archive_files",
    "run_cleanup_export_artifacts",
    "run_cleanup_orphan_parts",
    "run_cleanup_print_artifacts",
    "run_daily_full_backup",
    "run_expire_notices",
    "run_precreate_shard_tables",
    "run_purge_deleted_tenants",
    "run_purge_soft_deleted",
    "run_scan_webhook_retries",
    "run_scan_workflow_events",
    "run_scan_workflow_task_timeouts",
    "run_verify_audit_chain",
]

_HANDLER_MODULE = "bms_core.tasks.builtin"
"""内置执行体所在模块（handler 白名单前缀的唯一来源）。"""

FILE_SERVICE_KEY = "file"
"""文件服务标识（孤儿回收作业的提供方）。"""

PLATFORM_SERVICE_KEY = "platform"
"""平台服务标识（导出产物清理作业的提供方）。"""

REPORT_SERVICE_KEY = "report"
"""报表打印服务标识（打印产物清理作业的提供方）。"""

TENANT_SERVICE_KEY = "tenant"
"""租户服务标识（注销租户清理作业的提供方）。"""

NOTIFICATION_SERVICE_KEY = "notification"
"""通知服务标识（公告过期下线内部端点的提供方）。"""

WORKFLOW_SERVICE_KEY = "workflow"
"""工作流服务标识（流程定时事件扫描作业的提供方）。"""

WORKFLOW_EVENT_SCAN_JOB_TYPE = "workflow.event.scan"
"""流程定时事件扫描作业类型（与 `deploy/registry/platform.toml` `[[jobs]]` 一致）。"""

WORKFLOW_TASK_SCAN_JOB_TYPE = "workflow.task.scan"
"""待办超时提醒扫描作业类型（与 `deploy/registry/platform.toml` `[[jobs]]` 一致）。"""

WEBHOOK_SERVICE_KEY = "open"
"""开放接口服务标识（网络回调推送重试扫描作业的提供方）。"""

OPEN_WEBHOOK_RETRY_JOB_TYPE = "open.webhook.retry"
"""网络回调推送重试扫描作业类型（与 `deploy/registry/platform.toml` `[[jobs]]` 一致）。"""

NOTICE_EXPIRE_PATH = "/api/v1/notices/internal/expire"
"""公告过期下线内部端点（07_02，通知服务）。"""

AUDIT_VERIFY_PATH = "/api/v1/platform/internal/audit/verify"
"""审计链校验内部端点（06_01，platform 服务）。"""

AUDIT_SHARD_ENSURE_PATH = "/api/v1/platform/internal/audit/shards/ensure"
"""审计分片预创建内部端点（06_01，platform 服务；兼容保留，不再由内置任务调用）。"""

SHARD_PRECREATE_PATH = "/api/v1/platform/internal/shards/precreate"
"""分片表通用预创建内部端点（02_03，platform 服务；按分片注册表已启用项驱动）。"""

BACKUP_DISPATCH_PATH = "/api/v1/platform/internal/backups/dispatch"
"""备份任务到期派发内部端点（05_01，platform 服务；05_03 每日备份任务调用）。"""

BACKUP_CLEANUP_JOB_TYPE = "platform.backup.cleanup"
"""备份过期清理作业类型（05_02 登记；05_03 每日备份任务提交）。"""

AUDIT_LOG_TYPES: ConcurrentStableList[str] = ConcurrentStableList(("operation", "login", "data_audit", "open"))
"""巡检覆盖的审计日志类型（06_01 操作 / 登录；06_02 字段级变更；01_02 开放接口调用）。"""


@dataclass(frozen=True)
class BuiltinTaskSpec(BaseValueObject):
    """内置任务定义（种子入库依据）。"""

    code: str
    """任务代码（`sys_task.code`，同时是 handler 注册键）。"""

    name: str
    """任务名（`sys_task.name`，运营可见）。"""

    cron: str
    """默认调度表达式（5 段 UTC）。"""

    handler: str
    """执行体点分路径（`module:attr`）。"""

    owner: str
    """真实逻辑的归口任务（占位期写入执行记录，防遗漏）。"""

    summary: str
    """职责一句话（进 `sys_task.remark`）。"""


_TASK_DATA_FILE = "tenant/platform/seed-tasks.toml"
"""内置任务数据文件（相对 `deploy/initdata/`；16-1 起为任务目录唯一源）。"""

_TASK_OWNERS: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        "cleanup_orphan_parts": "03_01（文件管理，经 file.cleanup_orphans 作业执行）",
        "cleanup_export_artifacts": "04_03（经 platform.export.cleanup 作业执行）",
        "cleanup_print_artifacts": "04_03（经 print.artifact.cleanup 作业执行）",
        "archive_audit_logs": "14_01（归档管理，经 platform.archive.run 作业执行）",
        "cleanup_archive_files": "14_01（归档管理，经 platform.archive.cleanup 作业执行）",
        "precreate_shard_tables": "13（分片规则与租户演练；按分片注册表已启用项通用预创建，覆盖四类审计日志）",
        "verify_audit_chain": "06_01 / 06_02（日志与审计）",
        "purge_soft_deleted": "13（回收站）、14（归档）",
        "purge_deleted_tenants": "04_03（经 tenant.purge.scan 作业执行）",
        "expire_notices": "07_02（公告管理，经通知服务内部端点执行）",
        "scan_workflow_events": "03_05（经 workflow.event.scan 作业执行）",
        "scan_workflow_task_timeouts": "04_02（经 workflow.task.scan 作业执行）",
        "scan_webhook_retries": "04_02（经 open.webhook.retry 作业执行）",
        "daily_full_backup": "13（备份管理；派发到期备份任务并提交清理作业）",
    }
)
"""任务代码 → 归口任务（追溯元数据，不进 `sys_task`、不进数据文件）。"""


def build_builtin_task_specs(package: DataPackage) -> ConcurrentStableList[BuiltinTaskSpec]:
    """把数据包行投影成任务定义（纯函数，便于用例逐分支校验）。

    Args:
        package: 数据文件解析结果。

    Returns:
        ConcurrentStableList[BuiltinTaskSpec]: 任务定义（文件顺序）。

    Raises:
        ConfigError: 目标表非法 / 缺少任务代码 / 执行体越界。
    """
    specs: ConcurrentStableList[BuiltinTaskSpec] = ConcurrentStableList()
    for row in package.rows:
        if row.table != "sys_task":
            raise ConfigError(f"内置任务数据文件目标表非法：{row.table}（应为 sys_task）")
        code = str(row.key.get("code") or "").strip()
        handler = str(row.values.get("handler") or "").strip()
        if not code:
            raise ConfigError("内置任务数据文件缺少任务代码（key.code）")
        if not handler.startswith(f"{_HANDLER_MODULE}:"):
            raise ConfigError(f"内置任务执行体越界：{code} → {handler}（须在 {_HANDLER_MODULE}）")
        specs.add(
            BuiltinTaskSpec(
                code=code,
                name=str(row.values.get("name") or ""),
                cron=str(row.values.get("cron") or ""),
                handler=handler,
                owner=_TASK_OWNERS.get(code, ""),
                summary=str(row.values.get("remark") or ""),
            )
        )
    return specs


def load_builtin_task_specs() -> ConcurrentStableList[BuiltinTaskSpec]:
    """从数据文件加载内置任务目录（任务目录唯一源）。

    Returns:
        ConcurrentStableList[BuiltinTaskSpec]: 任务定义（文件顺序）。

    Raises:
        ConfigError: 数据文件缺失 / 解析失败 / 内容非法。
    """
    path = resolve_backend_root("alembic.ini").parent / "deploy" / "initdata" / _TASK_DATA_FILE
    try:
        package = load_data_file(path)
    except DataFileError as exc:
        raise ConfigError(f"内置任务数据文件非法：{exc}") from exc
    return build_builtin_task_specs(package)


BUILTIN_TASK_SPECS: ConcurrentStableList[BuiltinTaskSpec] = load_builtin_task_specs()
"""内置任务清单（唯一来源：`deploy/initdata/tenant/platform/seed-tasks.toml`）。"""


def builtin_spec_of(code: str) -> BuiltinTaskSpec | None:
    """按任务代码取内置任务定义。

    Args:
        code: 任务代码。

    Returns:
        BuiltinTaskSpec | None: 命中返回定义；非内置任务返回 None。
    """
    for spec in BUILTIN_TASK_SPECS:
        if spec.code == code:
            return spec
    return None


async def _submit_cleanup(*, service_key: str, job_type: str, label: str, ctx: TaskContext) -> TaskResult:
    """向目标服务提交一条清理作业（三条清理任务共用同一提交口径）。

    Args:
        service_key: 作业提供方服务键。
        job_type: 作业类型（须属于该服务声明）。
        label: 中文文案（用于成功 / 失败消息）。
        ctx: 执行上下文。

    Returns:
        TaskResult: 成功带作业标识；下游不可用为失败（由调度器按策略重试提交）。
    """
    today = datetime.now(UTC).date().isoformat()
    tenant_part = ctx.run.tenant_id if ctx.run.tenant_id is not None else "platform"
    try:
        client = JobInternalClient(build_service_client())
        job_id = await client.submit(
            service_key=service_key,
            job_type=job_type,
            payload=ConcurrentStableDict[str, object](),
            idempotency_key=f"{job_type}:{tenant_part}:{today}",
            tenant_id=ctx.run.tenant_id,
        )
    except ServiceUnavailableError as exc:
        return TaskResult.failed(f"{label}作业提交失败：{exc}")
    return TaskResult.success(f"已提交{label}作业 {job_id}", output=f"job_id={job_id}")


async def run_cleanup_orphan_parts(ctx: TaskContext) -> TaskResult:
    """孤儿分片清理（提交型：向 file 服务提交 `file.cleanup_orphans` 作业）。

    Args:
        ctx: 执行上下文（本执行体只提交作业，扫描 / 清理 / 置 `orphan` 全在 file 域）。

    Returns:
        TaskResult: 成功带作业标识；下游不可用为失败（由调度器按策略重试提交）。
    """
    return await _submit_cleanup(
        service_key=FILE_SERVICE_KEY, job_type="file.cleanup_orphans", label="孤儿回收", ctx=ctx
    )


async def run_cleanup_export_artifacts(ctx: TaskContext) -> TaskResult:
    """导出产物清理（提交型：向 platform 服务提交 `platform.export.cleanup` 作业）。

    Args:
        ctx: 执行上下文（本执行体只提交作业，扫描 / 删对象 / 标记全在 platform 域）。

    Returns:
        TaskResult: 成功带作业标识；下游不可用为失败（由调度器按策略重试提交）。
    """
    return await _submit_cleanup(
        service_key=PLATFORM_SERVICE_KEY, job_type="platform.export.cleanup", label="导出产物清理", ctx=ctx
    )


async def run_cleanup_print_artifacts(ctx: TaskContext) -> TaskResult:
    """打印产物清理（提交型：向 report 服务提交 `print.artifact.cleanup` 作业）。

    Args:
        ctx: 执行上下文（本执行体只提交作业，扫描 / 删对象 / 标记全在 report 域）。

    Returns:
        TaskResult: 成功带作业标识；下游不可用为失败（由调度器按策略重试提交）。
    """
    return await _submit_cleanup(
        service_key=REPORT_SERVICE_KEY, job_type="print.artifact.cleanup", label="打印产物清理", ctx=ctx
    )


async def run_archive_audit_logs(ctx: TaskContext) -> TaskResult:
    """审计日志归档（提交型：向 platform 提交 `platform.archive.run` 作业）。

    归档是平台治理动作（策略 / 执行记录在平台库），作业按日全局幂等：多租户任务行
    重复触发也只落一条作业。

    Args:
        ctx: 执行上下文（本执行体只提交作业，扫描 / 迁移 / 冷化在 platform 归档域）。

    Returns:
        TaskResult: 成功带作业标识；下游不可用为失败（由调度器按策略重试提交）。
    """
    today = datetime.now(UTC).date().isoformat()
    try:
        client = JobInternalClient(build_service_client())
        job_id = await client.submit(
            service_key=PLATFORM_SERVICE_KEY,
            job_type="platform.archive.run",
            payload=ConcurrentStableDict[str, object](),
            idempotency_key=f"platform.archive.run:global:{today}",
            tenant_id=None,
        )
    except ServiceUnavailableError as exc:
        return TaskResult.failed(f"归档作业提交失败：{exc}")
    _ = ctx
    return TaskResult.success(f"已提交归档作业 {job_id}", output=f"job_id={job_id}")


async def run_cleanup_archive_files(ctx: TaskContext) -> TaskResult:
    """归档文件清理（提交型：向 platform 提交 `platform.archive.cleanup` 作业）。

    Args:
        ctx: 执行上下文（本执行体只提交作业，删除对象 / 回销记录在 platform 归档域）。

    Returns:
        TaskResult: 成功带作业标识；下游不可用为失败（由调度器按策略重试提交）。
    """
    today = datetime.now(UTC).date().isoformat()
    try:
        client = JobInternalClient(build_service_client())
        job_id = await client.submit(
            service_key=PLATFORM_SERVICE_KEY,
            job_type="platform.archive.cleanup",
            payload=ConcurrentStableDict[str, object](),
            idempotency_key=f"platform.archive.cleanup:global:{today}",
            tenant_id=None,
        )
    except ServiceUnavailableError as exc:
        return TaskResult.failed(f"归档清理作业提交失败：{exc}")
    _ = ctx
    return TaskResult.success(f"已提交归档清理作业 {job_id}", output=f"job_id={job_id}")


async def _post_platform(
    *, path: str, body: ConcurrentStableDict[str, object], ctx: TaskContext, label: str
) -> tuple[bool, str, ConcurrentStableDict[str, object]]:
    """调用 platform 内部端点（服务间调用）。

    Args:
        path: 目标路径（`/api/v1/...`）。
        body: JSON 请求体。
        ctx: 执行上下文（取租户主键）。
        label: 中文文案（用于失败消息）。

    Returns:
        tuple[bool, str, ConcurrentStableDict[str, object]]: （成功, 消息, data）。
    """
    return await _post_service(service_key=PLATFORM_SERVICE_KEY, path=path, body=body, ctx=ctx, label=label)


async def _post_service(
    *,
    service_key: str,
    path: str,
    body: ConcurrentStableDict[str, object],
    ctx: TaskContext,
    label: str,
) -> tuple[bool, str, ConcurrentStableDict[str, object]]:
    """调用目标服务内部端点（服务间调用）。

    Args:
        service_key: 目标服务标识。
        path: 目标路径（`/api/v1/...`）。
        body: JSON 请求体。
        ctx: 执行上下文（取租户主键）。
        label: 中文文案（用于失败消息）。

    Returns:
        tuple[bool, str, ConcurrentStableDict[str, object]]: （成功, 消息, data）。
    """
    try:
        client = build_service_client()
        response = await client.call(
            ServiceRequest(
                service=service_key,
                method="POST",
                path=path,
                json_body=ConcurrentStableFrozenDict(dict(body)),
                tenant_id=None if ctx.run.tenant_id is None else str(ctx.run.tenant_id),
            )
        )
    except ServiceUnavailableError as exc:
        return False, f"{label}调用失败：{exc}", ConcurrentStableDict[str, object]()
    if response.status_code >= 400:
        return False, f"{label}调用失败：HTTP {response.status_code}", ConcurrentStableDict[str, object]()
    payload = response.payload()
    if not isinstance(payload, dict):
        return False, f"{label}响应非法（非 JSON 对象）", ConcurrentStableDict[str, object]()
    mapping = ConcurrentStableDict[str, object](cast("dict[str, object]", payload))
    if int(str(mapping.get("code", -1))) != 0:
        return False, f"{label}失败：{mapping.get('message') or mapping.get('code')}", mapping
    data = mapping.get("data")
    if not isinstance(data, dict):
        return True, "", ConcurrentStableDict[str, object]()
    return True, "", ConcurrentStableDict[str, object](cast("dict[str, object]", data))


def _data_csv(data: ConcurrentStableDict[str, object], key: str) -> str:
    """把响应 data 中的列表 / 标量字段拼成 CSV 摘要。

    Args:
        data: 响应 data（JSON 对象）。
        key: 字段名（`types` / `months`）。

    Returns:
        str: CSV 文本（缺失或 None 返回空串）。
    """
    raw = data.get(key)
    if isinstance(raw, (list, tuple)):
        return ",".join(str(item) for item in cast("list[object] | tuple[object, ...]", raw))
    if raw is None:
        return ""
    return str(raw)


def _failure_summary(data: ConcurrentStableDict[str, object], failed: int) -> str:
    """拼装预创建失败摘要（类型@月份（错误））。

    Args:
        data: 响应 data（含 `failures` 列表）。
        failed: 失败项计数（无明细时回落文本）。

    Returns:
        str: 失败摘要文本。
    """
    raw = data.get("failures")
    if isinstance(raw, (list, tuple)):
        parts = [
            f"{item.get('type_key') or item.get('logical_table')}@{item.get('month')}（{item.get('error')}）"
            for item in cast("list[dict[str, object]]", raw)
        ]
        if parts:
            return "；".join(parts)
    return f"{failed} 个类型失败"


async def run_precreate_shard_tables(ctx: TaskContext) -> TaskResult:
    """分片表预创建（触发型：按分片注册表已启用项通用预创建，02_03）。

    Args:
        ctx: 执行上下文（本执行体只提交请求，建表 / 台账 / 汇总在 platform 日志域）。

    Returns:
        TaskResult: 成功带新建 / 已存在计数与摘要；任一类型失败返回失败并保留摘要与
        失败明细；下游不可用为失败（由调度器按策略重试提交）。
    """
    ahead = get_settings().audit_log.precreate_months_ahead
    body: ConcurrentStableDict[str, object] = ConcurrentStableDict({"months_ahead": ahead})
    ok, message, data = await _post_platform(path=SHARD_PRECREATE_PATH, body=body, ctx=ctx, label="分片表预创建")
    if not ok:
        return TaskResult.failed(message, output=message)
    types = _data_csv(data, "types")
    months = _data_csv(data, "months")
    created = int(str(data.get("created", 0) or 0))
    existing = int(str(data.get("existing", 0) or 0))
    failed = int(str(data.get("failed", 0) or 0))
    summary = f"types={types}; months={months}; created={created}; existing={existing}; failed={failed}"
    if failed:
        return TaskResult.failed(f"分片表预创建失败：{_failure_summary(data, failed)}", output=summary)
    return TaskResult.success(f"分片表已预创建（新建 {created} / 已存在 {existing}）", output=summary)


async def run_verify_audit_chain(ctx: TaskContext) -> TaskResult:
    """审计链巡检（触发型：操作 / 登录 / 字段级变更 / 开放接口四类日志，06_01 / 06_02 / 01_02）。

    Args:
        ctx: 执行上下文（本执行体只提交请求，逐条重算在 platform 日志域）。

    Returns:
        TaskResult: 全部通过为成功；任一断裂为失败（消息含断裂定位，接监控告警）。
    """
    checked: ConcurrentStableList[str] = ConcurrentStableList()
    for log_type in AUDIT_LOG_TYPES:
        body: ConcurrentStableDict[str, object] = ConcurrentStableDict({"log_type": log_type})
        ok, message, data = await _post_platform(
            path=AUDIT_VERIFY_PATH, body=body, ctx=ctx, label=f"审计链校验（{log_type}）"
        )
        if not ok:
            return TaskResult.failed(message, output=message)
        if not bool(data.get("valid", False)):
            broken = (
                f"month={data.get('broken_month')} index={data.get('broken_index')} "
                f"record_id={data.get('broken_record_id')}"
            )
            return TaskResult.failed(f"审计链断裂（{log_type}）：{broken}", output=broken)
        checked.add(f"{log_type}:{data.get('checked_records', 0)}")
    return TaskResult.success("审计链校验通过", output=";".join(checked))


async def run_purge_deleted_tenants(ctx: TaskContext) -> TaskResult:
    """注销租户清理（提交型：向 tenant 服务提交 `tenant.purge.scan` 作业）。

    扫描 / 回填 / 逐库删 / 发 `tenant.purged` 全在 tenant 服务（基座不跨库删库）；本执行体只做
    「按日触发一次」，作业侧按到期租户逐个提交 `tenant.purge`，单租户失败互不影响。

    Args:
        ctx: 执行上下文（平台级任务，无租户）。

    Returns:
        TaskResult: 成功带作业标识；下游不可用为失败（由调度器按策略重试提交）。
    """
    return await _submit_cleanup(
        service_key=TENANT_SERVICE_KEY, job_type="tenant.purge.scan", label="注销租户清理", ctx=ctx
    )


async def run_purge_soft_deleted(ctx: TaskContext) -> TaskResult:
    """软删除残留物理清理（提交型：向 platform 提交 `platform.recycle.purge` 作业）。

    清理按任务行的租户库执行：作业负载与幂等键带租户位，多租户各自一条任务、互不干扰。

    Args:
        ctx: 执行上下文（本执行体只提交作业，扫描 / 批删 / 批次记录在 platform 回收站域）。

    Returns:
        TaskResult: 成功带作业标识；下游不可用为失败（由调度器按策略重试提交）。
    """
    return await _submit_cleanup(
        service_key=PLATFORM_SERVICE_KEY,
        job_type="platform.recycle.purge",
        label="软删除残留清理",
        ctx=ctx,
    )


async def run_scan_workflow_events(ctx: TaskContext) -> TaskResult:
    """流程定时事件扫描（提交型：向 workflow 服务提交 `workflow.event.scan` 作业）。

    扫描到期定时事件、唤醒等待中的流程实例并清理终态等待行全在 workflow 域；
    本执行体只负责按分钟窗口幂等提交一次作业，失败由调度器按策略重试提交。

    Args:
        ctx: 执行上下文（取租户主键）。

    Returns:
        TaskResult: 成功带作业标识；下游不可用为失败。
    """
    tenant_part = str(ctx.run.tenant_id) if ctx.run.tenant_id is not None else "platform"
    minute_window = datetime.now(UTC).strftime("%Y%m%d%H%M")
    try:
        client = JobInternalClient(build_service_client())
        job_id = await client.submit(
            service_key=WORKFLOW_SERVICE_KEY,
            job_type=WORKFLOW_EVENT_SCAN_JOB_TYPE,
            payload=ConcurrentStableDict[str, object](),
            idempotency_key=f"{WORKFLOW_EVENT_SCAN_JOB_TYPE}:{tenant_part}:{minute_window}",
            tenant_id=ctx.run.tenant_id,
        )
    except ServiceUnavailableError as exc:
        return TaskResult.failed(f"流程事件扫描作业提交失败：{exc}")
    return TaskResult.success(f"已提交流程事件扫描作业 {job_id}", output=f"job_id={job_id}")


async def run_scan_workflow_task_timeouts(ctx: TaskContext) -> TaskResult:
    """待办超时提醒扫描（提交型：向 workflow 服务提交 `workflow.task.scan` 作业）。

    扫描到期未处理待办、登记提醒记录并发送通知全在 workflow 域；
    本执行体只负责按分钟窗口幂等提交一次作业，失败由调度器按策略重试提交。

    Args:
        ctx: 执行上下文（取租户主键）。

    Returns:
        TaskResult: 成功带作业标识；下游不可用为失败。
    """
    tenant_part = str(ctx.run.tenant_id) if ctx.run.tenant_id is not None else "platform"
    minute_window = datetime.now(UTC).strftime("%Y%m%d%H%M")
    try:
        client = JobInternalClient(build_service_client())
        job_id = await client.submit(
            service_key=WORKFLOW_SERVICE_KEY,
            job_type=WORKFLOW_TASK_SCAN_JOB_TYPE,
            payload=ConcurrentStableDict[str, object](),
            idempotency_key=f"{WORKFLOW_TASK_SCAN_JOB_TYPE}:{tenant_part}:{minute_window}",
            tenant_id=ctx.run.tenant_id,
        )
    except ServiceUnavailableError as exc:
        return TaskResult.failed(f"待办超时提醒扫描作业提交失败：{exc}")
    return TaskResult.success(f"已提交待办超时提醒扫描作业 {job_id}", output=f"job_id={job_id}")


async def run_scan_webhook_retries(ctx: TaskContext) -> TaskResult:
    """网络回调推送重试扫描（提交型：向 open 服务提交 `open.webhook.retry` 作业）。

    到期重试扫描、签名投递、退避、连续失败自动停用全在 open 服务租户库；
    本执行体只负责按分钟窗口幂等提交一次作业，失败由调度器按策略重试提交。

    Args:
        ctx: 执行上下文（取租户主键）。

    Returns:
        TaskResult: 成功带作业标识；下游不可用为失败。
    """
    tenant_part = str(ctx.run.tenant_id) if ctx.run.tenant_id is not None else "platform"
    minute_window = datetime.now(UTC).strftime("%Y%m%d%H%M")
    try:
        client = JobInternalClient(build_service_client())
        job_id = await client.submit(
            service_key=WEBHOOK_SERVICE_KEY,
            job_type=OPEN_WEBHOOK_RETRY_JOB_TYPE,
            payload=ConcurrentStableDict[str, object](),
            idempotency_key=f"{OPEN_WEBHOOK_RETRY_JOB_TYPE}:{tenant_part}:{minute_window}",
            tenant_id=ctx.run.tenant_id,
        )
    except ServiceUnavailableError as exc:
        return TaskResult.failed(f"网络回调重试扫描作业提交失败：{exc}")
    return TaskResult.success(f"已提交网络回调重试扫描作业 {job_id}", output=f"job_id={job_id}")


async def run_expire_notices(ctx: TaskContext) -> TaskResult:
    """公告过期下线（触发型：调通知服务内部端点）。

    扫描 / 状态更新 / 下线事件全在通知服务公告域；本执行体只按小时触发一次，
    租户取自任务执行上下文（每租户一行内置任务）。

    Args:
        ctx: 执行上下文（取租户主键）。

    Returns:
        TaskResult: 成功带下线条数；下游不可用为失败（由调度器按策略重试）。
    """
    body: ConcurrentStableDict[str, object] = ConcurrentStableDict({"limit": 200})
    ok, message, data = await _post_service(
        service_key=NOTIFICATION_SERVICE_KEY,
        path=NOTICE_EXPIRE_PATH,
        body=body,
        ctx=ctx,
        label="公告过期下线",
    )
    if not ok:
        return TaskResult.failed(message, output=message)
    expired = int(str(data.get("expired", 0)))
    return TaskResult.success(f"公告过期下线 {expired} 条", output=f"expired={expired}")


async def run_daily_full_backup(ctx: TaskContext) -> TaskResult:
    """每日全量备份（触发型：派发到期备份任务并提交备份过期清理作业）。

    ① 调平台内部派发端点：扫描到期启用 `sys_backup_task`、条件抢占并提交
    `platform.backup.run` 作业；无启用任务时由派发服务兜底创建 / 启用默认每日全量备份任务；
    ② 向平台提交 `platform.backup.cleanup` 作业（UTC 日全局幂等键，多租户任务行重复触发
    只落一条作业）；派发部分失败仍照常提交清理并返回失败，交任务调度按策略重试。

    Args:
        ctx: 执行上下文（取租户主键透传服务调用）。

    Returns:
        TaskResult: 成功带派发计数与清理作业主键；下游不可用或派发部分失败为失败。
    """
    body: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    ok, message, data = await _post_platform(
        path=BACKUP_DISPATCH_PATH,
        body=body,
        ctx=ctx,
        label="备份任务派发",
    )
    if not ok:
        return TaskResult.failed(message, output=message)
    scanned = int(str(data.get("scanned", 0) or 0))
    dispatched = int(str(data.get("dispatched", 0) or 0))
    skipped = int(str(data.get("skipped", 0) or 0))
    failed = int(str(data.get("failed", 0) or 0))
    summary = f"scanned={scanned}; dispatched={dispatched}; skipped={skipped}; failed={failed}"
    today = datetime.now(UTC).date().isoformat()
    try:
        client = JobInternalClient(build_service_client())
        cleanup_job_id = await client.submit(
            service_key=PLATFORM_SERVICE_KEY,
            job_type=BACKUP_CLEANUP_JOB_TYPE,
            payload=ConcurrentStableDict[str, object](),
            idempotency_key=f"{BACKUP_CLEANUP_JOB_TYPE}:global:{today}",
            tenant_id=None,
        )
    except (ServiceUnavailableError, JobError) as exc:
        return TaskResult.failed(f"备份清理作业提交失败：{exc}", output=summary)
    summary = f"{summary}; cleanup_job_id={cleanup_job_id}"
    if failed:
        return TaskResult.failed(f"备份任务派发部分失败：{failed} 个任务派发失败", output=summary)
    return TaskResult.success(
        f"已派发备份任务（派发 {dispatched} / 扫描 {scanned}）并提交清理作业 {cleanup_job_id}",
        output=summary,
    )
