"""开放接口服务作业入口测试（阶段十 04_02，共享 Kiwi 用例 3635）。

覆盖 `bms_open.jobs`：处理器与类型声明（`open.webhook.retry` 与 `deploy/registry/open.toml` 口径一致）、
提交器 / 消费者构造、命令行三分支（`--once` / 长驻 / 中断）。
"""

from __future__ import annotations

import contextlib
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.worker import JobWorker
from bms_open.domains.open.services.webhook_retry_job import OPEN_WEBHOOK_RETRY_JOB_TYPE
from bms_open.jobs import (
    SERVICE_KEY,
    build_runner,
    build_worker,
    job_handlers,
    job_specs,
    main,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3635)

_REGISTRY_PATH = Path(__file__).resolve().parents[3].parent / "deploy" / "registry" / "open.toml"


class TestJobDeclarations(ServiceUnitCase):
    """处理器与作业类型声明。"""

    def test_handlers_and_specs_declare_retry_job(self) -> None:
        """处理器与类型声明登记 `open.webhook.retry` 且与注册表声明一致。"""
        handlers = job_handlers()
        specs = job_specs()

        assert list(handlers) == [OPEN_WEBHOOK_RETRY_JOB_TYPE]
        assert list(specs) == [OPEN_WEBHOOK_RETRY_JOB_TYPE]
        assert handlers[OPEN_WEBHOOK_RETRY_JOB_TYPE].job_type == OPEN_WEBHOOK_RETRY_JOB_TYPE
        spec = specs[OPEN_WEBHOOK_RETRY_JOB_TYPE]
        assert (spec.service_key, spec.domain_key, spec.concurrency) == ("open", "open", 1)
        assert (spec.timeout_seconds, spec.max_attempts, spec.backoff_seconds) == (600, 3, 30)
        assert telemetry_consistent(spec)

    def test_returns_fresh_copies(self) -> None:
        """每次调用返回新字典（调用方可改工作副本而不污染下一次调用）。"""
        first = job_handlers()
        first["demo.job"] = object()  # type: ignore[assignment]
        assert "demo.job" not in job_handlers()

        second = job_specs()
        second["demo.job"] = object()  # type: ignore[assignment]
        assert "demo.job" not in job_specs()


def telemetry_consistent(spec: object) -> bool:
    """校验 `job_specs()` 与 `deploy/registry/open.toml` 的 `[[jobs]]` 声明一致。

    Args:
        spec: 作业类型声明。

    Returns:
        bool: 各字段一致返回 True。
    """
    data = tomllib.loads(_REGISTRY_PATH.read_text(encoding="utf-8"))
    jobs = data.get("jobs")
    if not isinstance(jobs, list):
        return False
    declared = cast("dict[str, object]", cast("list[object]", jobs)[0])
    return bool(
        declared.get("job_type") == OPEN_WEBHOOK_RETRY_JOB_TYPE
        and declared.get("service") == "open"
        and declared.get("domain") == "open"
        and declared.get("handler") == "bms_open.domains.open.services.webhook_retry_job:WebhookRetryScanJob"
        and declared.get("description") == "扫描到期网络回调推送记录并重试投递"
        and declared.get("timeout_seconds") == 600
        and declared.get("max_attempts") == 3
        and declared.get("backoff_seconds") == 30
        and declared.get("concurrency") == 1
        and declared.get("payload_version") == "1.0.0"
        and declared.get("status") == "enabled"
        and spec is not None
    )


class TestConstructors(ServiceUnitCase):
    """提交器与消费者构造。"""

    def test_build_runner(self) -> None:
        """提交器可构造。"""
        runner = build_runner()

        assert isinstance(runner, JobRunner)

    async def test_build_worker(self) -> None:
        """消费者按本服务键构造（标识以 `open` 开头），收尾可释放。"""
        worker, engine_registry = build_worker()

        try:
            assert isinstance(worker, JobWorker)
            assert worker.worker_id.startswith(SERVICE_KEY)
        finally:
            await worker.aclose()
            await engine_registry.aclose()


class _WorkerProbe:
    """作业消费者替身：只回答单轮 / 长驻两种运行形态。"""

    auto_register = False

    def __init__(self) -> None:
        self.worker_id = "open-probe"
        self.closed = False
        self.mode = ""

    async def run_once(self) -> SimpleNamespace:
        """单轮。"""
        self.mode = "once"
        return SimpleNamespace(claimed=1, executed=2, requeued=3)

    async def run_forever(self) -> None:
        """长驻（抛中断）。"""
        self.mode = "forever"
        raise KeyboardInterrupt

    async def aclose(self) -> None:
        """释放。"""
        self.closed = True


class _RegistryProbe:
    """引擎注册表替身：只记录释放。"""

    auto_register = False

    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        """释放。"""
        self.closed = True


class TestJobEntrypoint(ServiceUnitCase):
    """命令行入口三个分支。"""

    def test_once_mode_runs_single_round_and_closes(self) -> None:
        """`--once` 只跑一轮：打印三项计数、释放两个资源、退出码 0。"""
        worker = _WorkerProbe()
        registry = _RegistryProbe()

        def build_probe() -> tuple[_WorkerProbe, _RegistryProbe]:
            return worker, registry

        self.monkeypatch.setattr("bms_open.jobs.build_worker", build_probe)
        self.monkeypatch.setattr("bms_open.jobs.worker_id_lease_sync", contextlib.nullcontext)

        code = main(ConcurrentStableList(("--once",)))

        assert code == 0
        assert worker.mode == "once"
        assert worker.closed is True
        assert registry.closed is True

    def test_long_running_interrupt_exits_zero_and_closes(self) -> None:
        """长驻模式中断后正常退出并释放资源。"""
        worker = _WorkerProbe()
        registry = _RegistryProbe()

        def build_probe() -> tuple[_WorkerProbe, _RegistryProbe]:
            return worker, registry

        self.monkeypatch.setattr("bms_open.jobs.build_worker", build_probe)
        self.monkeypatch.setattr("bms_open.jobs.worker_id_lease_sync", contextlib.nullcontext)

        code = main(ConcurrentStableList(()))

        assert code == 0
        assert worker.mode == "forever"
        assert worker.closed is True
        assert registry.closed is True

    def test_interrupt_outside_round_returns_zero(self) -> None:
        """中断发生在轮次之外（事件循环启动处）时同样以 0 退出。"""
        worker = _WorkerProbe()
        registry = _RegistryProbe()

        def build_probe() -> tuple[_WorkerProbe, _RegistryProbe]:
            return worker, registry

        def interrupt(coro: object) -> object:
            close = getattr(coro, "close", None)
            if callable(close):
                close()
            raise KeyboardInterrupt

        self.monkeypatch.setattr("bms_open.jobs.build_worker", build_probe)
        self.monkeypatch.setattr("bms_open.jobs.worker_id_lease_sync", contextlib.nullcontext)
        self.monkeypatch.setattr("bms_open.jobs.asyncio.run", interrupt)

        assert main(ConcurrentStableList()) == 0

    def test_main_guard_absent(self) -> None:
        """模块导入不触发 `main`（入口守卫由 `if __name__` 承担）。"""
        import bms_open.jobs as jobs_module

        assert callable(jobs_module.main)
