"""工作流引擎专用线程池：把同步 SpiffWorkflow 调用放到异步栈之外并施加超时。

- `setup()` 创建专用 `ThreadPoolExecutor`（线程名前缀 `bms-wf-spiff`）；
- `aclose()` 幂等关闭线程池并释放；关闭后再次调用 `run` 会重新惰性创建（支持重复装配）；
- `run` 通过 `loop.run_in_executor` 执行纯函数工作单元并用 `asyncio.wait_for` 控制超时；
  超时抛 `WorkflowEngineError(60009)`（原因 `timeout`），后台线程结果被丢弃。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.roots import BaseFrameworkObject
from bms_core.workflow.errors import WorkflowEngineError

__all__ = ["AsyncThreadRunner"]

_THREAD_NAME_PREFIX = "bms-wf-spiff"
"""专用线程池线程名前缀。"""


class AsyncThreadRunner(BaseFrameworkObject):
    """异步栈中的同步引擎执行器（专用线程池 + 超时控制）。"""

    def __init__(self, *, max_workers: int) -> None:
        """初始化（不在构造期建线程池）。

        Args:
            max_workers: 线程池最大线程数。
        """
        self._max_workers = max_workers
        self._executor: ThreadPoolExecutor | None = None

    @property
    def executor(self) -> ThreadPoolExecutor | None:
        """当前线程池实例（未创建 / 已关闭为 None；供测试核对生命周期）。

        Returns:
            ThreadPoolExecutor | None: 线程池实例。
        """
        return self._executor

    async def setup(self) -> None:
        """创建专用线程池（幂等）。"""
        self._ensure_executor()

    async def aclose(self) -> None:
        """关闭线程池（幂等；未创建时不做事）。"""
        executor = self._executor
        if executor is None:
            return
        self._executor = None
        executor.shutdown(wait=False, cancel_futures=True)

    def _ensure_executor(self) -> ThreadPoolExecutor:
        """取线程池（未创建时惰性创建）。

        Returns:
            ThreadPoolExecutor: 线程池实例。
        """
        executor = self._executor
        if executor is None:
            executor = ThreadPoolExecutor(max_workers=self._max_workers, thread_name_prefix=_THREAD_NAME_PREFIX)
            self._executor = executor
        return executor

    async def run[ResultT](
        self,
        function: Callable[[], ResultT],
        *,
        timeout_seconds: float,
    ) -> ResultT:
        """在线程池执行同步函数并等待结果（超时抛 60009）。

        Args:
            function: 同步工作单元（纯计算 / 私有对象操作，不触碰数据库会话）。
            timeout_seconds: 超时秒数（由 `WorkflowEngineOptions` 校验为正数）。

        Returns:
            ResultT: 工作单元返回值。

        Raises:
            WorkflowEngineError: 执行超时（`reason="timeout"`）。
        """
        executor = self._ensure_executor()
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(executor, function)
        try:
            return await asyncio.wait_for(future, timeout=timeout_seconds)
        except TimeoutError as exc:
            data = ConcurrentStableDict[str, object]()
            data.set("reason", "timeout")
            data.set("timeout_seconds", timeout_seconds)
            raise WorkflowEngineError("工作流引擎执行超时", data=data) from exc
