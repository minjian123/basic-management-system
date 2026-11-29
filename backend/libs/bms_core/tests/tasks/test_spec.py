"""任务运行期数据契约与参数解析（Kiwi 2879）。

为什么钉住：参数解析是「任务定义里的 JSON → 执行体参数」的唯一通道，三处必须钉死——
① 空串 / 空白视为无参（不能把空串当非法 JSON 报错，历史上定时任务普遍留空）；
② 顶层必须是对象或数组（标量 JSON 直接拒，避免执行体拿到不可预期形态）；
③ 执行上下文取会话必须显式报「装配缺失」而不是静默返回 None——静默会让执行体在无会话时写出半条数据。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import TaskArgsInvalidError
from bms_core.models.platform.task import TASK_RUN_FAILED, TASK_RUN_SKIPPED, TASK_RUN_SUCCESS, TASK_TRIGGER_SCHEDULE
from bms_core.tasks.spec import TaskContext, TaskResult, TaskRunSpec, parse_task_args
from bms_core.testing.case import UnitCase

# pyright: reportDeprecated=false
# 说明：同上（`asynccontextmanager` 在 3.14 标为弃用，产品侧同为该写法）。

pytestmark = pytest.mark.kiwi_id(2879)


class TestParseTaskArgs(UnitCase):
    """参数原文解析：空值、对象、数组与两类非法。"""

    def test_blank_is_no_args(self) -> None:
        """None / 空串 / 纯空白都视为无参。"""
        assert parse_task_args(None) is None
        assert parse_task_args("") is None
        assert parse_task_args("   ") is None

    def test_object_becomes_stable_dict(self) -> None:
        """JSON 对象解析为插入序字典（嵌套值归一为稳定形态）。"""
        parsed = parse_task_args('{"limit": 200, "tags": ["a", "b"]}')

        assert isinstance(parsed, ConcurrentStableDict)
        assert parsed.get("limit") == 200
        assert list(cast("ConcurrentStableList[object]", parsed.get("tags"))) == ["a", "b"]

    def test_array_becomes_stable_list(self) -> None:
        """JSON 数组解析为插入序列表。"""
        parsed = parse_task_args('["a", 1, {"k": "v"}]')

        assert isinstance(parsed, ConcurrentStableList)
        assert list(parsed) == ["a", 1, ConcurrentStableDict({"k": "v"})]

    def test_invalid_json_is_rejected(self) -> None:
        """非 JSON 报参数非法（70004）。"""
        with pytest.raises(TaskArgsInvalidError) as exc:
            parse_task_args("{not json}")

        self.assert_error(exc.value, code=70004, message="不是合法 JSON")

    def test_scalar_top_level_is_rejected(self) -> None:
        """顶层为标量（数字 / 字符串）一律拒绝（70004）。"""
        for raw in ("1", '"text"', "true"):
            with pytest.raises(TaskArgsInvalidError) as exc:
                parse_task_args(raw)

            self.assert_error(exc.value, code=70004, message="顶层须为 JSON 对象或数组")


class TestTaskRunSpec(UnitCase):
    """运行规格：定位字段必填、触发来源缺省为调度。"""

    def test_defaults(self) -> None:
        """缺省参数原文为空、触发来源为调度、租户为空。"""
        spec = TaskRunSpec(db_key="tenant:1", task_id=1, log_id=2, run_id="r-1", code="c", handler="m:a")

        assert spec.args_json is None
        assert spec.tenant_id is None
        assert spec.trigger_source == TASK_TRIGGER_SCHEDULE


class TestTaskResult(UnitCase):
    """执行结果：三终态构造器与字段口径。"""

    def test_success(self) -> None:
        """成功结果带输出摘要。"""
        result = TaskResult.success("完成", output="rows=3")

        assert result.status == TASK_RUN_SUCCESS
        assert result.message == "完成"
        assert result.output == "rows=3"

    def test_failed(self) -> None:
        """失败结果带失败摘要。"""
        result = TaskResult.failed("下游不可用", output="detail")

        assert result.status == TASK_RUN_FAILED
        assert result.message == "下游不可用"
        assert result.output == "detail"

    def test_skipped(self) -> None:
        """跳过结果只带归口说明（无输出摘要）。"""
        result = TaskResult.skipped("无需执行")

        assert result.status == TASK_RUN_SKIPPED
        assert result.message == "无需执行"
        assert result.output is None


class TestTaskContext(UnitCase):
    """执行上下文：会话开合口的注入与缺失报错。"""

    async def test_session_returns_injected_context(self) -> None:
        """注入会话开合口时按注入口开合（执行体据此取库会话）。"""
        opened: ConcurrentStableList[str] = ConcurrentStableList()

        @asynccontextmanager
        async def _open() -> AsyncIterator[object]:
            opened.add("opened")
            yield object()

        context = TaskContext(run=TaskRunSpec(db_key="k", task_id=1, log_id=1, run_id="r", code="c", handler="m:a"))
        context.open_session = _open

        async with context.session() as session:
            assert session is not None

        assert list(opened) == ["opened"]

    def test_session_without_injection_is_rejected(self) -> None:
        """未注入会话开合口时报编码错误（装配缺失不留半条写入）。"""
        context = TaskContext(run=TaskRunSpec(db_key="k", task_id=1, log_id=1, run_id="r", code="c", handler="m:a"))

        with pytest.raises(RuntimeError) as exc:
            context.session()

        assert "open_session" in str(exc.value)

    def test_args_default_is_none(self) -> None:
        """无参任务上下文参数位为空。"""
        context = TaskContext(run=TaskRunSpec(db_key="k", task_id=1, log_id=1, run_id="r", code="c", handler="m:a"))

        assert context.args is None

    def test_args_accept_parsed_payload(self) -> None:
        """已解析参数可挂在上下文上（执行体直接读）。"""
        parsed = parse_task_args(json.dumps({"limit": 5}))
        context = TaskContext(
            run=TaskRunSpec(db_key="k", task_id=1, log_id=1, run_id="r", code="c", handler="m:a"),
            args=parsed,
        )

        assert isinstance(context.args, ConcurrentStableDict)
        assert cast("Any", context.args).get("limit") == 5
