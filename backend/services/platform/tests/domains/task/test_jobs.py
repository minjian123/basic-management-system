"""任务执行作业处理器（Kiwi 3305）：三态映射、异常重试语义与完成事件。

`sys.task.run` 执行体的结果映射是本域最容易出错的一段：

- 执行体解析失败 / 参数非法 → **不可重试**失败（重试只会重复同一次错误）；
- 执行体抛异常 → **可重试**失败，且**不回写任务日志**（保持 `running`，由下次尝试或租约回收兜底）；
- `success` / `skipped` → 作业成功（跳过也算作业成功，只是任务记录标记 `skipped`）；
- `failed` → 作业失败且不重试。

成功路径要真跑内置执行体就得外呼服务（装配态 `[service_client].provider=http`），故用
`monkeypatch` 把 `resolve_handler` 换成返回自造执行体——白名单校验仍在真实调用方之前完成，
被替换的只是「导入并返回可调用对象」这一步。
"""

# pyright: reportUnknownLambdaType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
# 理由：`monkeypatch.setattr` 写入的是返回执行体的 lambda，静态层无法推断其签名（运行时由
# `TaskJobHandler.run` 按 `TaskHandler` 协议调用）。
# pyright: reportPrivateUsage=false
# 理由：`_optional_int` / `_elapsed_ms` 是模块级纯函数助手，本批按「直调覆盖私有助手」口径覆盖
# （它们只做类型转换与耗时换算，不值得为可测性改公开面）。

from __future__ import annotations

import time

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.models.outbox import SysOutbox
from bms_core.models.platform.task import TASK_RUN_FAILED, TASK_RUN_RUNNING, TASK_RUN_SKIPPED, TASK_RUN_SUCCESS
from bms_core.tasks.spec import TaskContext, TaskResult
from bms_platform.domains.task import jobs as task_jobs
from bms_platform.domains.task.jobs import TASK_COMPLETED_EVENT, TaskJobHandler
from bms_platform.domains.task.repositories.task import TaskLogRepository
from tests_support.cases import PlatformTenantDbCase
from tests_support.job import job_context
from tests_support.task import seed_task, seed_task_log

pytestmark = pytest.mark.kiwi_id(3305)

_HANDLER = "bms_core.tasks.builtin:run_cleanup_export_artifacts"
_ABSENT_HANDLER = "bms_core.tasks.builtin:not_exists"


class TestTaskJobHandler(PlatformTenantDbCase):
    """执行体解析、三态映射与完成事件。"""

    async def _seed(self, *, suffix: str = "job", args: str | None = None) -> tuple[int, int]:
        """造任务定义与执行记录，返回（任务主键, 记录主键）。"""
        task = await seed_task(self.session, code=self.slug(suffix), name=f"{self.slug('name')}-{suffix}")
        log = await seed_task_log(self.session, task_id=int(task.id), status=TASK_RUN_RUNNING)
        return int(task.id), int(log.id)

    def _context(self, *, task_id: int, log_id: int, handler: str = _HANDLER, args_json: str | None = None):
        """构造作业上下文（负载字段与派发端一致）。"""
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "task_id": str(task_id),
                "log_id": str(log_id),
                "run_id": "run-1",
                "code": "demo",
                "handler": handler,
                "args_json": args_json,
                "tenant_id": None,
            }
        )
        return job_context(self.session, job_id=task_id + 1, job_type="sys.task.run", payload=payload)

    async def _log(self, log_id: int):
        """重取执行记录。"""
        return await TaskLogRepository(self.session).get(log_id)

    async def test_unresolvable_handler_fails_without_retry(self) -> None:
        """执行体不可解析：作业不可重试失败，任务日志落 failed 与错误摘要。"""
        task_id, log_id = await self._seed(suffix="noresolve")
        handler = TaskJobHandler()

        result = await handler.run(self._context(task_id=task_id, log_id=log_id, handler=_ABSENT_HANDLER))
        row = await self._log(log_id)

        assert result.status == "failed"
        assert result.retryable is False
        assert row is not None
        assert row.status == TASK_RUN_FAILED
        assert row.error_msg is not None

    async def test_invalid_args_fails_without_retry(self) -> None:
        """参数不可解析：同属不可重试失败。"""
        task_id, log_id = await self._seed(suffix="badargs")
        handler = TaskJobHandler()

        result = await handler.run(self._context(task_id=task_id, log_id=log_id, args_json="{bad"))
        row = await self._log(log_id)

        assert result.status == "failed"
        assert result.retryable is False
        assert row is not None
        assert row.status == TASK_RUN_FAILED

    async def test_handler_exception_is_retryable_and_keeps_running(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """执行体抛异常：作业可重试，任务日志保持 `running`（不落终态）。"""

        async def _boom(ctx: TaskContext) -> TaskResult:
            del ctx
            raise RuntimeError("执行体崩溃")

        monkeypatch.setattr(task_jobs, "resolve_handler", lambda path, prefixes: _boom)
        task_id, log_id = await self._seed(suffix="boom")

        result = await TaskJobHandler().run(self._context(task_id=task_id, log_id=log_id))
        row = await self._log(log_id)

        assert result.status == "failed"
        assert result.retryable is True
        assert row is not None
        assert row.status == TASK_RUN_RUNNING

    async def test_success_writes_log_and_event(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """成功：作业成功、日志落 success / 耗时 / 结果摘要，完成事件入发件箱。"""

        async def _ok(ctx: TaskContext) -> TaskResult:
            del ctx
            return TaskResult.success("清理完成", output="job_id=1")

        monkeypatch.setattr(task_jobs, "resolve_handler", lambda path, prefixes: _ok)
        task_id, log_id = await self._seed(suffix="ok")

        result = await TaskJobHandler().run(self._context(task_id=task_id, log_id=log_id))
        row = await self._log(log_id)
        events = await self._event_types(f"task:{task_id}")

        assert result.status == "succeeded"
        assert result.output is not None
        assert result.output["log_id"] == str(log_id)
        assert row is not None
        assert row.status == TASK_RUN_SUCCESS
        assert row.result == "job_id=1"
        assert row.cost_time is not None
        assert TASK_COMPLETED_EVENT in events

    async def test_skipped_maps_to_success_with_flag(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """跳过：作业成功但载荷标 `skipped`，日志落 skipped。"""

        async def _skip(ctx: TaskContext) -> TaskResult:
            del ctx
            return TaskResult.skipped("无需执行")

        monkeypatch.setattr(task_jobs, "resolve_handler", lambda path, prefixes: _skip)
        task_id, log_id = await self._seed(suffix="skip")

        result = await TaskJobHandler().run(self._context(task_id=task_id, log_id=log_id))
        row = await self._log(log_id)

        assert result.status == "succeeded"
        assert result.output is not None
        assert result.output["skipped"] is True
        assert row is not None
        assert row.status == TASK_RUN_SKIPPED

    async def test_failed_result_without_retry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """执行体判定失败：作业失败且不重试，错误摘要落日志。"""

        async def _fail(ctx: TaskContext) -> TaskResult:
            del ctx
            return TaskResult.failed("下游不可用")

        monkeypatch.setattr(task_jobs, "resolve_handler", lambda path, prefixes: _fail)
        task_id, log_id = await self._seed(suffix="fail")

        result = await TaskJobHandler().run(self._context(task_id=task_id, log_id=log_id))
        row = await self._log(log_id)

        assert result.status == "failed"
        assert result.retryable is False
        assert row is not None
        assert row.status == TASK_RUN_FAILED
        assert row.error_msg == "下游不可用"

    async def test_finish_reuses_open_transaction(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """上下文会话已开事务时直接在同一事务内回写（不再另开）。"""

        async def _ok(ctx: TaskContext) -> TaskResult:
            del ctx
            return TaskResult.success("完成")

        monkeypatch.setattr(task_jobs, "resolve_handler", lambda path, prefixes: _ok)
        task_id, log_id = await self._seed(suffix="intx")
        context = self._context(task_id=task_id, log_id=log_id)
        await self.session.execute(select(SysOutbox.id).limit(1))

        result = await TaskJobHandler().run(context)
        row = await self._log(log_id)

        assert result.status == "succeeded"
        assert row is not None
        assert row.status == TASK_RUN_SUCCESS

    async def test_helpers_parse_optional_int(self) -> None:
        """负载可选租户主键：None / 空串为空，数字字符串转整型。"""
        assert task_jobs._optional_int(None) is None
        assert task_jobs._optional_int("") is None
        assert task_jobs._optional_int("42") == 42

    async def test_elapsed_is_non_negative(self) -> None:
        """耗时换算：起点之后非负（毫秒）。"""
        started = time.monotonic()

        assert task_jobs._elapsed_ms(started) >= 0

    async def _event_types(self, aggregate_key: str) -> ConcurrentStableList[str]:
        """取某聚合键的完成事件类型（租户库发件箱）。"""
        result = await self.session.execute(
            select(SysOutbox.event_type).where(SysOutbox.aggregate_key == aggregate_key)
        )
        return ConcurrentStableList(str(item) for item in result.scalars().all())
