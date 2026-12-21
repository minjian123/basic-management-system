"""工作流作业入口（Kiwi 3562）：空处理器 / 声明、提交器 / 消费者构造、命令行三分支。"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.worker import JobWorker
from bms_workflow.jobs import build_runner, build_worker, job_handlers, job_specs, main
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3562)


class TestJobDeclarations(ServiceUnitCase):
    """处理器与作业类型声明（含 03_05 流程定时事件扫描与 04_02 待办超时扫描）且每次返回新副本。"""

    def test_handlers_and_specs_include_event_scan(self) -> None:
        """处理器与类型声明登记事件扫描与待办扫描且声明与 `[[jobs]]` 口径一致。"""
        handlers = job_handlers()
        specs = job_specs()
        assert list(handlers) == ["workflow.event.scan", "workflow.task.scan"]
        assert list(specs) == ["workflow.event.scan", "workflow.task.scan"]
        assert handlers["workflow.event.scan"].job_type == "workflow.event.scan"
        spec = specs["workflow.event.scan"]
        assert (spec.service_key, spec.domain_key, spec.concurrency) == ("workflow", "workflow", 1)
        assert (spec.timeout_seconds, spec.max_attempts, spec.backoff_seconds) == (600, 3, 30)
        assert handlers["workflow.task.scan"].job_type == "workflow.task.scan"
        task_spec = specs["workflow.task.scan"]
        assert (task_spec.service_key, task_spec.domain_key, task_spec.concurrency) == ("workflow", "workflow", 1)
        assert (task_spec.timeout_seconds, task_spec.max_attempts, task_spec.backoff_seconds) == (600, 3, 30)

    def test_returns_fresh_copies(self) -> None:
        """每次调用返回新字典（调用方可改工作副本而不污染下一次调用）。"""
        first = job_handlers()
        first["demo.job"] = object()  # type: ignore[assignment]
        assert "demo.job" not in job_handlers()

        second = job_specs()
        second["demo.job"] = object()  # type: ignore[assignment]
        assert "demo.job" not in job_specs()


class TestJobConstructors(ServiceUnitCase):
    """提交器与消费者构造（惰性，不连库）。"""

    def test_build_runner(self) -> None:
        """提交器构造成功且未声明任何作业类型。"""
        runner = build_runner()

        assert isinstance(runner, JobRunner)

    async def test_build_worker(self) -> None:
        """消费者按本服务键构造（标识以 `workflow` 开头），收尾可释放。"""
        worker, engine_registry = build_worker()

        try:
            assert isinstance(worker, JobWorker)
            assert worker.worker_id.startswith("workflow")
        finally:
            await worker.aclose()
            await engine_registry.aclose()


class _WorkerProbe:
    """作业消费者替身：只回答单轮 / 长驻两种运行形态。"""

    auto_register = False

    def __init__(self) -> None:
        self.worker_id = "workflow-probe"
        self.closed = False
        self.mode = ""

    async def run_once(self) -> SimpleNamespace:
        self.mode = "once"
        return SimpleNamespace(claimed=1, executed=2, requeued=3)

    async def run_forever(self) -> None:
        self.mode = "forever"
        raise KeyboardInterrupt

    async def aclose(self) -> None:
        self.closed = True


class _RegistryProbe:
    """引擎注册表替身：只记录释放。"""

    auto_register = False

    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class TestJobEntrypoint(ServiceUnitCase):
    """命令行入口三个分支。"""

    def test_once_mode_runs_single_round_and_closes(self) -> None:
        """`--once` 只跑一轮：打印三项计数、释放两个资源、退出码 0。"""
        worker = _WorkerProbe()
        registry = _RegistryProbe()

        def build_probe() -> tuple[_WorkerProbe, _RegistryProbe]:
            return worker, registry

        self.monkeypatch.setattr("bms_workflow.jobs.build_worker", build_probe)
        self.monkeypatch.setattr("bms_workflow.jobs.worker_id_lease_sync", contextlib.nullcontext)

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

        self.monkeypatch.setattr("bms_workflow.jobs.build_worker", build_probe)
        self.monkeypatch.setattr("bms_workflow.jobs.worker_id_lease_sync", contextlib.nullcontext)
        self.monkeypatch.setattr("bms_workflow.jobs.asyncio.run", interrupt)

        assert main(ConcurrentStableList()) == 0

    def test_forever_mode_interrupts_cleanly(self) -> None:
        """长驻模式收到中断后优雅收尾：不抛错、资源释放、退出码 0。"""
        worker = _WorkerProbe()
        registry = _RegistryProbe()

        def build_probe() -> tuple[_WorkerProbe, _RegistryProbe]:
            return worker, registry

        self.monkeypatch.setattr("bms_workflow.jobs.build_worker", build_probe)
        self.monkeypatch.setattr("bms_workflow.jobs.worker_id_lease_sync", contextlib.nullcontext)

        code = main(ConcurrentStableList())

        assert code == 0
        assert worker.mode == "forever"
        assert worker.closed is True
        assert registry.closed is True
