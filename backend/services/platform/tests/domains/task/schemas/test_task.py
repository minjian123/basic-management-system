"""任务调度契约（Kiwi 3308）：七个模型的边界、默认值与 ORM 直转。

`TaskItem` / `TaskLogItem` 声明 `from_attributes`：服务直接把 `sys_task` / `sys_task_log` 行交给
契约校验，故字段名必须与模型列同名（改列名会在这里先红）。
"""

# pyright: reportCallIssue=false
# 理由：负向契约用例故意省略必填字段（`version` / `run_id` / `log_id`）来断言「缺了就拒」，
# 静态层把它当调用错误，与用例意图冲突。

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.task.schemas.task import (
    TaskCreateRequest,
    TaskItem,
    TaskLogItem,
    TaskLogPage,
    TaskPage,
    TaskTriggerResult,
    TaskUpdateRequest,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3308)

_NOW = datetime(2026, 1, 1, tzinfo=UTC)


class _Row:
    """ORM 行的最小替身（只给 `from_attributes` 需要的列）。"""

    def __init__(self, **values: object) -> None:
        """按列名挂属性。"""
        for key, value in values.items():
            setattr(self, key, value)


class TestTaskItem(PlatformUnitCase):
    """任务定义条目。"""

    async def test_from_attributes_and_id_serialization(self) -> None:
        """ORM 行直转；主键在 JSON 里是字符串、内部是整型。"""
        row = _Row(
            id=7,
            code="demo",
            name="演示任务",
            handler="bms_core.tasks.builtin:run_cleanup_export_artifacts",
            cron=None,
            args=None,
            status="enabled",
            last_run_at=None,
            next_run_at=None,
            remark=None,
            version=1,
        )

        item = TaskItem.model_validate(row)

        assert item.id == 7
        assert item.model_dump(mode="json")["id"] == "7"
        assert item.cron is None
        assert item.last_run_at is None

    async def test_version_required(self) -> None:
        """乐观锁版本必填。"""
        with pytest.raises(ValidationError):
            TaskItem.model_validate(
                _Row(
                    id=1,
                    code="demo",
                    name="演示",
                    handler="h",
                    cron=None,
                    args=None,
                    status="enabled",
                    last_run_at=None,
                    next_run_at=None,
                    remark=None,
                )
            )


class TestTaskRequests(PlatformUnitCase):
    """新建与修改请求。"""

    async def test_create_defaults(self) -> None:
        """新建：状态默认启用、cron / args / remark 可空。"""
        request = TaskCreateRequest(code="demo", name="演示", handler="mod:func")

        assert request.status == "enabled"
        assert request.cron is None
        assert request.args is None

    async def test_create_length_bounds(self) -> None:
        """代码 ≤64、名称 ≤128、执行体 ≥3。"""
        with pytest.raises(ValidationError):
            TaskCreateRequest(code="c" * 65, name="演示", handler="mod:func")
        with pytest.raises(ValidationError):
            TaskCreateRequest(code="demo", name="n" * 129, handler="mod:func")
        with pytest.raises(ValidationError):
            TaskCreateRequest(code="demo", name="演示", handler="ab")

    async def test_update_requires_version_at_least_one(self) -> None:
        """修改请求的 `version` 必填且 ≥1，其余字段可空（None = 不改）。"""
        request = TaskUpdateRequest(version=2)

        assert request.name is None
        assert request.handler is None
        with pytest.raises(ValidationError):
            TaskUpdateRequest()
        with pytest.raises(ValidationError):
            TaskUpdateRequest(version=0)


class TestTaskLogContracts(PlatformUnitCase):
    """执行记录与触发结果。"""

    async def test_log_item_from_attributes(self) -> None:
        """执行记录 ORM 直转，可空列默认 None。"""
        row = _Row(
            id=9,
            task_id=7,
            run_id=None,
            trigger_source="manual",
            status="running",
            retry_count=0,
            started_at=_NOW,
            finished_at=None,
            cost_time=None,
            result=None,
            error_msg=None,
        )

        item = TaskLogItem.model_validate(row)

        assert item.status == "running"
        assert item.finished_at is None
        assert item.model_dump(mode="json")["task_id"] == "7"

    async def test_trigger_result_requires_both_fields(self) -> None:
        """触发结果的两个字段都必填。"""
        result = TaskTriggerResult(log_id=1, run_id="abc")

        assert result.model_dump(mode="json")["log_id"] == "1"
        with pytest.raises(ValidationError):
            TaskTriggerResult(log_id=1)


class TestPages(PlatformUnitCase):
    """两个分页响应。"""

    async def test_task_page_carries_pagination(self) -> None:
        """分页结构：list / total / page / size。"""
        page = TaskPage(
            list=ConcurrentStableList(
                [
                    TaskItem(
                        id=1,
                        code="demo",
                        name="演示",
                        handler="h",
                        cron=None,
                        args=None,
                        status="enabled",
                        last_run_at=None,
                        next_run_at=None,
                        remark=None,
                        version=1,
                    )
                ]
            ),
            total=1,
            page=1,
            size=20,
        )

        assert page.total == 1
        assert page.list[0].code == "demo"

    async def test_log_page_accepts_empty_list(self) -> None:
        """执行记录分页可表达空页（`list` 显式给空清单）。"""
        page = TaskLogPage(list=ConcurrentStableList(), total=0, page=1, size=20)

        assert list(page.list) == []
