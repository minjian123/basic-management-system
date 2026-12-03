"""通知服务作业 worker 入口：`python -m bms_notification.jobs`。

- 声明邮件 / 短信发送 handler 与类型参数；
- 扫描通知服务平台链 + 租户链，抢占并执行本服务声明的作业；
- `--once` 只跑一轮（诊断 / 冒烟）；长驻由容器命令承载（compose `notification-jobs`）。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings, get_settings
from bms_core.db.engine import EngineFactory
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import SessionFactory
from bms_core.jobs.base import BaseJobHandler
from bms_core.jobs.keys import JobDbKeys
from bms_core.jobs.limits import JobLimits
from bms_core.jobs.registry import JobHandlerRegistry
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.signal import JobChangeSignal
from bms_core.jobs.spec import JobTypeSpec
from bms_core.jobs.worker import JobWorker
from bms_core.workerid.lease import worker_id_lease_sync
from bms_notification.domains.notification.delivery_constants import MAIL_JOB_TYPE, SMS_JOB_TYPE
from bms_notification.domains.notification.services.mail_jobs import MailSendJob
from bms_notification.domains.notification.services.sms_jobs import SmsSendJob

__all__ = ["build_runner", "build_worker", "job_handlers", "job_specs", "main"]

SERVICE_KEY = "notification"
"""本服务标识。"""


def job_handlers() -> ConcurrentStableDict[str, BaseJobHandler]:
    """本服务作业处理器（代码侧唯一登记点）。

    Returns:
        ConcurrentStableDict[str, BaseJobHandler]: 作业类型 → 处理器。
    """
    return ConcurrentStableDict(
        {
            MailSendJob.job_type: MailSendJob(),
            SmsSendJob.job_type: SmsSendJob(),
        }
    )


def job_specs() -> ConcurrentStableDict[str, JobTypeSpec]:
    """本服务作业类型声明（与 `deploy/registry/platform.toml` 的 `[[jobs]]` 一致）。

    Returns:
        ConcurrentStableDict[str, JobTypeSpec]: 作业类型 → 声明。
    """
    return ConcurrentStableDict(
        {
            MAIL_JOB_TYPE: JobTypeSpec(
                job_type=MAIL_JOB_TYPE,
                service_key=SERVICE_KEY,
                domain_key="notification",
                handler="bms_notification.domains.notification.services.mail_jobs:MailSendJob",
                description="发送一封邮件（读取作业负载，SMTP 发送并回写 sys_mail_log）",
                timeout_seconds=120,
                max_attempts=3,
                backoff_seconds=30,
                concurrency=4,
            ),
            SMS_JOB_TYPE: JobTypeSpec(
                job_type=SMS_JOB_TYPE,
                service_key=SERVICE_KEY,
                domain_key="notification",
                handler="bms_notification.domains.notification.services.sms_jobs:SmsSendJob",
                description="发送一条模板短信（读取作业负载，云渠道发送并回写 sys_sms_log）",
                timeout_seconds=120,
                max_attempts=3,
                backoff_seconds=30,
                concurrency=4,
            ),
        }
    )


def _registry() -> JobHandlerRegistry:
    """构造并装载本服务 handler 注册表。

    Returns:
        JobHandlerRegistry: 注册表。
    """
    registry = JobHandlerRegistry()
    registry.load(job_handlers())
    return registry


def build_runner() -> JobRunner:
    """构造通知服务作业提交器（外发调度器提交发送作业）。

    Returns:
        JobRunner: 作业提交器。
    """
    return JobRunner(
        registry=_registry(),
        specs=dict(job_specs()),
        limits=JobLimits(get_settings().jobs),
    )


def build_worker(settings: Settings | None = None) -> tuple[JobWorker, EngineRegistry]:
    """构造作业消费者与引擎注册表（调用方负责释放）。

    Args:
        settings: 应用配置；None 取全局单例。

    Returns:
        tuple[JobWorker, EngineRegistry]: worker 与引擎注册表。
    """
    resolved = settings if settings is not None else get_settings()
    factory = EngineFactory(resolved)
    engine_registry = EngineRegistry(factory)
    registry_factory = EngineFactory(resolved, allow_cross_service=True)
    worker = JobWorker(
        service_key=SERVICE_KEY,
        registry=_registry(),
        specs=dict(job_specs()),
        limits=JobLimits(resolved.jobs),
        engine_registry=engine_registry,
        db_keys=JobDbKeys(
            registry_factory=registry_factory,
            service_key=SERVICE_KEY,
            ttl_seconds=resolved.jobs.tenant_cache_ttl_seconds,
        ),
        session_factory=SessionFactory(),
        signal=JobChangeSignal(channel=resolved.jobs.change_channel),
        worker_id=resolved.jobs.worker_id or None,
        heartbeat_path=resolved.jobs.heartbeat_path,
    )
    return worker, engine_registry


async def _run(args: argparse.Namespace) -> int:
    """运行 worker（单轮或长驻）。

    Args:
        args: 命令行参数。

    Returns:
        int: 退出码。
    """
    worker, engine_registry = build_worker()
    try:
        if args.once:
            report = await worker.run_once()
            print(f"单轮抢占 {report.claimed} 条 / 执行 {report.executed} 条 / 回收 {report.requeued} 条")
            return 0
        print(f"作业 worker 启动：{worker.worker_id}")
        await worker.run_forever()
    except KeyboardInterrupt:
        print("作业 worker 收到中断，已退出")
    finally:
        await worker.aclose()
        await engine_registry.aclose()
    return 0


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """入口。

    Args:
        argv: 命令行参数（None 取 `sys.argv`）。

    Returns:
        int: 退出码。
    """
    parser = argparse.ArgumentParser(prog="bms_notification.jobs", description="通知服务作业 worker")
    parser.add_argument("--once", action="store_true", help="只跑一轮即退出（诊断 / 冒烟）")
    args = parser.parse_args(None if argv is None else list(argv))
    with contextlib.suppress(KeyboardInterrupt), worker_id_lease_sync():
        return asyncio.run(_run(args))
    return 0


if __name__ == "__main__":  # pragma: no cover - 直接执行才生效（测试内导入会真启消费者）
    raise SystemExit(main())
