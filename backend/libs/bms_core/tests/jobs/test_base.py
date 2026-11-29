"""作业基类与执行上下文（Kiwi 2887）。

为什么钉住：`JobContext` 是执行体唯一的能力入口——会话、进度、取消、行级错误都从它取。
三个注入位若在缺失时**静默返回**而不是报错，执行体会在没有会话时写出半条数据、在没有进度回调时
以为进度已上报，最终表现为「作业显示成功但数据不完整」。三态结果（成功 / 失败 / 取消）则是
消费者收敛终态的唯一依据，状态字符串写错会把失败落成成功。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.jobs.base import BaseJobHandler, JobContext, JobResult
from bms_core.testing.case import UnitCase

# pyright: reportDeprecated=false
# 说明：Python 3.14 把 `contextlib.asynccontextmanager` 标为弃用，本文件仍用它构造会话开合口，
# 与产品侧同一写法（待基座统一切换后再改）。

pytestmark = pytest.mark.kiwi_id(2887)


def _context() -> JobContext:
    """构造最小执行上下文。

    Returns:
        JobContext: 上下文实例。
    """
    return JobContext(job_id=1, job_type="demo", service_key="platform", db_key="platform_platform")


class TestSessionAccess(UnitCase):
    """会话开合口：注入即用、缺失即报。"""

    async def test_session_opens_injected_provider(self) -> None:
        """注入的会话提供者被原样开合（执行体据此读写业务数据）。"""
        opened: ConcurrentStableList[str] = ConcurrentStableList()

        @asynccontextmanager
        async def _open() -> AsyncIterator[str]:
            opened.add("opened")
            yield "session"

        context = _context()
        context.open_session = _open

        async with context.session() as session:
            assert session == "session"

        assert list(opened) == ["opened"]

    def test_session_without_provider_is_rejected(self) -> None:
        """未注入会话开合口时报编码错误（不留半条写入）。"""
        with pytest.raises(RuntimeError) as exc:
            _context().session()

        assert "open_session" in str(exc.value)


class TestProgress(UnitCase):
    """进度上报：注入即用、缺失即报、总量可空。"""

    async def test_progress_forwarded(self) -> None:
        """进度值与总量原样传给回调。"""
        recorded: ConcurrentStableList[tuple[int, int | None]] = ConcurrentStableList()

        async def _report(done: int, total: int | None) -> None:
            recorded.add((done, total))

        context = _context()
        context.progress_reporter = _report

        await context.report_progress(3, 10)
        await context.report_progress(5)

        assert list(recorded) == [(3, 10), (5, None)]

    async def test_progress_without_reporter_is_rejected(self) -> None:
        """未注入进度回调时报错（装配缺失）。"""
        with pytest.raises(RuntimeError) as exc:
            await _context().report_progress(1)

        assert "progress_reporter" in str(exc.value)


class TestCancelAndErrors(UnitCase):
    """取消检查与行级错误写入。"""

    async def test_should_cancel_defaults_false(self) -> None:
        """未注入检查器时不取消（执行体可安全轮询）。"""
        assert await _context().should_cancel() is False

    async def test_should_cancel_uses_checker(self) -> None:
        """注入检查器后按其返回值判定。"""

        async def _checker() -> bool:
            return True

        context = _context()
        context.cancel_checker = _checker

        assert await context.should_cancel() is True

    async def test_add_error_forwards_fields(self) -> None:
        """行级错误按行号 / 列键 / 条目标识原样写入。"""
        recorded: ConcurrentStableList[tuple[str, int | None, str | None, str | None]] = ConcurrentStableList()

        async def _write(
            message: str,
            *,
            row_no: int | None = None,
            column_key: str | None = None,
            item_ref: str | None = None,
        ) -> None:
            recorded.add((message, row_no, column_key, item_ref))

        context = _context()
        context.error_writer = _write

        await context.add_error("行非法", row_no=2, column_key="amount", item_ref="r-1")

        assert list(recorded) == [("行非法", 2, "amount", "r-1")]

    async def test_add_error_without_writer_is_rejected(self) -> None:
        """未注入错误写入回调时报错。"""
        with pytest.raises(RuntimeError) as exc:
            await _context().add_error("行非法")

        assert "error_writer" in str(exc.value)


class TestResult(UnitCase):
    """执行结果：三态构造与字段口径。"""

    def test_success(self) -> None:
        """成功结果带输出摘要。"""
        result = JobResult.success(ConcurrentStableDict({"rows": 3}), message="完成")

        assert (result.status, result.message) == ("succeeded", "完成")
        assert result.output is not None and result.output.get("rows") == 3
        assert result.retryable is True

    def test_failed_defaults_to_retryable(self) -> None:
        """失败默认可重试（异常与系统故障占多数）。"""
        result = JobResult.failed("下游不可用")

        assert result.status == "failed"
        assert result.retryable is True

    def test_failed_can_be_non_retryable(self) -> None:
        """业务判定失败可标记不可重试（不再回队空转）。"""
        result = JobResult.failed("数据非法", retryable=False, output=ConcurrentStableDict({"row": 2}))

        assert result.retryable is False
        assert result.output is not None

    def test_canceled(self) -> None:
        """取消结果带原因。"""
        result = JobResult.canceled("用户取消")

        assert (result.status, result.message) == ("canceled", "用户取消")


class TestHandlerShape(UnitCase):
    """处理器基类：插件键与抽象契约。"""

    def test_plugin_keys(self) -> None:
        """能力域键与插件键同为 `job_handler`。"""
        assert (BaseJobHandler.key, BaseJobHandler.plugin_key) == ("job_handler", "job_handler")

    def test_handler_is_abstract(self) -> None:
        """处理器不可直接实例化（必须实现 `run`）。"""
        with pytest.raises(TypeError):
            cast("Any", BaseJobHandler)()

    def test_default_declarations_are_empty(self) -> None:
        """缺省不声明作业类型与说明（由实现或清单给出）。"""
        assert BaseJobHandler.job_type == ""
        assert BaseJobHandler.description == ""
