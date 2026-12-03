"""报表打印作业入口（Kiwi 3366）：处理器与声明对齐、提交器 / 消费者构造、命令行三分支。

口径与平台作业入口一致：声明漏一条 → 该作业永不执行；处理器多一条 → 声明校验期红；
命令行入口只覆盖 `--once` / 长驻 / 轮次外中断三种分支，消费者与引擎注册表一律用替身承接。
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.worker import JobWorker
from bms_report.jobs import build_runner, build_worker, job_handlers, job_specs, main
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3366)

_EXPECTED_JOB_TYPES = ("print.batch.execute", "print.artifact.cleanup")


class TestJobDeclarations(ServiceUnitCase):
    """处理器与类型声明。"""

    def test_handlers_and_specs_aligned(self) -> None:
        """两个处理器与两条声明同名同数，声明字段与本服务一致。"""
        handlers = job_handlers()
        specs = job_specs()

        assert tuple(specs) == _EXPECTED_JOB_TYPES
        assert set(handlers) == set(specs)
        for job_type, spec in specs.items():
            assert spec.job_type == job_type
            assert spec.service_key == "report"
            assert spec.domain_key == "report"
            assert spec.handler.rsplit(":", 1)[-1] == type(handlers[job_type]).__name__
            assert spec.timeout_seconds > 0
            assert spec.max_attempts >= 1
            assert spec.concurrency >= 1

    def test_specs_are_fresh_copies(self) -> None:
        """每次取声明都是新字典（调用方可改工作副本而不污染模块级清单）。"""
        first = job_specs()
        first.pop("print.batch.execute")

        assert "print.batch.execute" in job_specs()

    def test_batch_and_cleanup_specs(self) -> None:
        """批量打印不自动重跑（`max_attempts=1`）、清理单并发（全局扫描不宜并发）。"""
        specs = job_specs()

        assert specs["print.batch.execute"].max_attempts == 1
        assert specs["print.batch.execute"].concurrency == 2
        assert specs["print.artifact.cleanup"].concurrency == 1


class TestJobConstructors(ServiceUnitCase):
    """提交器与消费者构造（惰性，不连库）。"""

    def test_build_runner(self) -> None:
        """提交器持有两条类型声明，且可按类型取声明。"""
        runner = build_runner()

        assert isinstance(runner, JobRunner)
        assert runner.spec_of("print.batch.execute").domain_key == "report"
        assert runner.spec_of("print.artifact.cleanup").service_key == "report"

    async def test_build_worker(self) -> None:
        """消费者按本服务键构造（标识以 `report` 开头），收尾可释放。"""
        worker, engine_registry = build_worker()

        try:
            assert isinstance(worker, JobWorker)
            assert worker.worker_id.startswith("report")
        finally:
            await worker.aclose()
            await engine_registry.aclose()


class _WorkerProbe:
    """作业消费者替身：只回答单轮 / 长驻两种运行形态。"""

    auto_register = False

    def __init__(self) -> None:
        """初始化。"""
        self.worker_id = "report-probe"
        self.closed = False
        self.mode = ""

    async def run_once(self) -> SimpleNamespace:
        """单轮执行。

        Returns:
            SimpleNamespace: 含抢占 / 执行 / 回收三项计数。
        """
        self.mode = "once"
        return SimpleNamespace(claimed=1, executed=2, requeued=3)

    async def run_forever(self) -> None:
        """长驻运行（替身直接抛中断，模拟收到 SIGINT）。

        Raises:
            KeyboardInterrupt: 恒抛（用例要覆盖中断收尾分支）。
        """
        self.mode = "forever"
        raise KeyboardInterrupt

    async def aclose(self) -> None:
        """释放（记录已释放）。"""
        self.closed = True


class _RegistryProbe:
    """引擎注册表替身：只记录释放。"""

    auto_register = False

    def __init__(self) -> None:
        """初始化。"""
        self.closed = False

    async def aclose(self) -> None:
        """释放（记录已释放）。"""
        self.closed = True


class TestJobEntrypoint(ServiceUnitCase):
    """命令行入口三个分支。"""

    def test_once_mode_runs_single_round_and_closes(self) -> None:
        """`--once` 只跑一轮：打印三项计数、释放两个资源、退出码 0。"""
        worker = _WorkerProbe()
        registry = _RegistryProbe()

        def build_probe() -> tuple[_WorkerProbe, _RegistryProbe]:
            return worker, registry

        self.monkeypatch.setattr("bms_report.jobs.build_worker", build_probe)
        self.monkeypatch.setattr("bms_report.jobs.worker_id_lease_sync", contextlib.nullcontext)

        code = main(ConcurrentStableList(("--once",)))

        assert code == 0
        assert worker.mode == "once"
        assert worker.closed is True
        assert registry.closed is True
        assert "单轮抢占 1 条" in self.stdout_text(self.capsys)

    def test_interrupt_outside_round_returns_zero(self) -> None:
        """中断发生在轮次之外（事件循环启动处）时同样以 0 退出。"""
        worker = _WorkerProbe()
        registry = _RegistryProbe()

        def build_probe() -> tuple[_WorkerProbe, _RegistryProbe]:
            return worker, registry

        def interrupt(coro: Any) -> Any:
            coro.close()
            raise KeyboardInterrupt

        self.monkeypatch.setattr("bms_report.jobs.build_worker", build_probe)
        self.monkeypatch.setattr("bms_report.jobs.worker_id_lease_sync", contextlib.nullcontext)
        self.monkeypatch.setattr("bms_report.jobs.asyncio.run", interrupt)

        assert main(ConcurrentStableList()) == 0

    def test_forever_mode_interrupts_cleanly(self) -> None:
        """长驻模式收到中断后优雅收尾：不抛错、资源释放、退出码 0。"""
        worker = _WorkerProbe()
        registry = _RegistryProbe()

        def build_probe() -> tuple[_WorkerProbe, _RegistryProbe]:
            return worker, registry

        self.monkeypatch.setattr("bms_report.jobs.build_worker", build_probe)
        self.monkeypatch.setattr("bms_report.jobs.worker_id_lease_sync", contextlib.nullcontext)

        code = main(ConcurrentStableList())

        assert code == 0
        assert worker.mode == "forever"
        assert worker.closed is True
        assert registry.closed is True
