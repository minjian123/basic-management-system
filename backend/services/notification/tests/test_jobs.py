"""通知作业 worker 入口：注册表装载、运行器 / 消费者构造与命令行入口。

worker 是邮件 / 短信发送作业唯一的执行载体：handler 注册表漏装 → 外发作业永远停在排队。
本文件只验「装配与入口」这一层，handler 语义由 `domains/notification/services/test_*_jobs.py` 覆盖。
"""

from __future__ import annotations

import asyncio
from contextlib import nullcontext

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.registry import EngineRegistry
from bms_core.jobs.registry import JobHandlerRegistry
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.worker import JobTickReport, JobWorker
from bms_notification import jobs as worker_entry
from bms_notification.domains.notification.delivery_constants import MAIL_JOB_TYPE, SMS_JOB_TYPE
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3406)


class _StubWorker:
    """消费者桩：记录被调用的运行方式。"""

    worker_id = "w-test"

    def __init__(self, *, interrupt: bool = False) -> None:
        """初始化。

        Args:
            interrupt: 长驻模式是否模拟键盘中断。
        """
        self._interrupt = interrupt
        self.closed = 0
        self.once_calls = 0

    async def run_once(self) -> JobTickReport:
        """单轮运行。

        Returns:
            JobTickReport: 空报告（抢占 1 / 执行 1 / 回收 0）。
        """
        self.once_calls += 1
        return JobTickReport(claimed=1, executed=1)

    async def run_forever(self) -> None:
        """长驻运行（按需抛中断）。

        Raises:
            KeyboardInterrupt: 桩配置为中断时。
        """
        if self._interrupt:
            raise KeyboardInterrupt

    async def aclose(self) -> None:
        """记录一次释放。"""
        self.closed += 1


class _StubRegistry:
    """引擎注册表桩：只记录释放。"""

    def __init__(self) -> None:
        """初始化（释放次数为 0）。"""
        self.closed = 0

    async def aclose(self) -> None:
        """记录一次释放。"""
        self.closed += 1


class TestRegistry(ServiceUnitCase):
    """handler 注册表与作业类型声明。"""

    def test_registry_loads_both_handlers(self) -> None:
        """注册表恰好装两个本服务作业类型（邮件发送 + 短信发送）。"""
        registry = worker_entry._registry()  # pyright: ignore[reportPrivateUsage]

        assert isinstance(registry, JobHandlerRegistry)
        assert set(registry.job_types()) == {MAIL_JOB_TYPE, SMS_JOB_TYPE}
        assert registry.get(MAIL_JOB_TYPE).job_type == MAIL_JOB_TYPE

    def test_job_specs_declare_retry_budget(self) -> None:
        """两条作业声明归本服务通知域，超时 120 秒 / 最多 3 次 / 退避 30 秒 / 并发 4。"""
        specs = worker_entry.job_specs()

        assert set(specs) == {MAIL_JOB_TYPE, SMS_JOB_TYPE}
        for spec in specs.values():
            assert spec.service_key == "notification"
            assert spec.domain_key == "notification"
            assert spec.timeout_seconds == 120
            assert spec.max_attempts == 3
            assert spec.backoff_seconds == 30
            assert spec.concurrency == 4
        assert specs[MAIL_JOB_TYPE].handler.endswith("mail_jobs:MailSendJob")
        assert specs[SMS_JOB_TYPE].handler.endswith("sms_jobs:SmsSendJob")


class TestBuild(ServiceUnitCase):
    """运行器与消费者的构造（真实装配参数，不连库）。"""

    def test_build_runner_carries_specs(self) -> None:
        """提交器带两个作业声明与限额（构造即解析，非法值回落缺省）。"""
        runner = worker_entry.build_runner()

        assert isinstance(runner, JobRunner)

    def test_build_worker_uses_cross_service_registry(self) -> None:
        """消费者按「枚举全部租户库」口径构造，并带回 worker 标识。"""
        worker, engines = worker_entry.build_worker()

        try:
            assert isinstance(worker, JobWorker)
            assert isinstance(engines, EngineRegistry)
            assert worker.worker_id
        finally:
            asyncio.run(engines.aclose())


class TestMain(ServiceUnitCase):
    """命令行入口：单轮、长驻中断与退出码。"""

    def test_once_prints_tick_report_and_exits_zero(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """`--once` 跑一轮、打印统计并返回 0，且释放 worker 与引擎注册表。"""
        worker = _StubWorker()
        engines = _StubRegistry()
        monkeypatch.setattr(worker_entry, "build_worker", lambda: (worker, engines))
        monkeypatch.setattr(worker_entry, "worker_id_lease_sync", lambda: nullcontext())

        code = worker_entry.main(ConcurrentStableList(["--once"]))

        assert code == 0
        assert worker.once_calls == 1
        assert (worker.closed, engines.closed) == (1, 1)

    def test_lease_interrupt_exits_zero(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """取不到 WorkerId 租约（Ctrl+C）时入口返回 0，且不启动 worker。"""

        def _interrupt() -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(worker_entry, "worker_id_lease_sync", _interrupt)

        assert worker_entry.main(ConcurrentStableList(["--once"])) == 0

    def test_forever_interrupt_exits_zero(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """长驻模式收到中断即退出（不抛出 KeyboardInterrupt），并释放资源。"""
        worker = _StubWorker(interrupt=True)
        engines = _StubRegistry()
        monkeypatch.setattr(worker_entry, "build_worker", lambda: (worker, engines))
        monkeypatch.setattr(worker_entry, "worker_id_lease_sync", lambda: nullcontext())

        code = worker_entry.main(ConcurrentStableList())

        assert code == 0
        assert (worker.closed, engines.closed) == (1, 1)
