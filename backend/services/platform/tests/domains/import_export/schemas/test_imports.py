"""导入契约（Kiwi 3278）：错误项 / 执行结果 / 作业状态。

执行结果是同步 / 异步 / 幂等命中**共用**的响应体：四计数互不替代（`fail_count` 按行去重、
`blocked_count` 是「合法但因整批拒绝未落库」），`duplicate` 标记幂等命中。契约层只锁字段口径，
业务取值由服务层用例覆盖。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.import_export.schemas.imports import (
    ImportErrorItem,
    ImportExecuteResult,
    ImportJobStatus,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3278)


class TestImportErrorItem(PlatformUnitCase):
    """行错误项。"""

    async def test_column_optional(self) -> None:
        """行号必填、字段键可空（整批错误的 `item_ref` 场景）。"""
        item = ImportErrorItem(row=2, message="账号已被占用")

        assert item.row == 2
        assert item.column is None

    async def test_row_required(self) -> None:
        """缺行号即拒收。"""
        with pytest.raises(ValidationError):
            ImportErrorItem.model_validate({"message": "x"})


class TestImportExecuteResult(PlatformUnitCase):
    """执行结果。"""

    async def test_defaults(self) -> None:
        """四计数默认 0、集合默认空、`async` / `duplicate` 默认 false。"""
        result = ImportExecuteResult()

        assert (result.total, result.success_count, result.fail_count, result.blocked_count) == (0, 0, 0, 0)
        assert result.committed is False
        assert list(result.errors) == []
        assert result.async_mode is False
        assert result.duplicate is False
        assert result.job_id is None
        assert result.report_token is None

    async def test_async_alias_and_errors(self) -> None:
        """`async` 别名进出；错误项保序；作业标识字符串化。"""
        result = ImportExecuteResult.model_validate(
            {
                "async": True,
                "job_id": "9000000000000000003",
                "total": 3,
                "errors": [{"row": 2, "column": "account", "message": "非法"}],
            }
        )

        assert result.async_mode is True
        assert result.job_id == 9_000_000_000_000_000_003
        assert isinstance(result.errors, ConcurrentStableList)
        assert result.errors[0].message == "非法"

    async def test_rejects_negative_counts(self) -> None:
        """计数非负。"""
        with pytest.raises(ValidationError):
            ImportExecuteResult(total=-1)
        with pytest.raises(ValidationError):
            ImportExecuteResult(fail_count=-1, committed=True)


class TestImportJobStatus(PlatformUnitCase):
    """异步导入状态。"""

    async def test_nullable_progress_and_summary(self) -> None:
        """未终态时总量与汇总可空。"""
        status = ImportJobStatus.model_validate(
            {"job_id": "9000000000000000004", "status": "queued", "progress_done": 0}
        )

        assert status.progress_total is None
        assert status.total is None
        assert status.success_count is None
        assert status.message is None
        assert list(status.errors) == []

    async def test_rejects_negative_progress(self) -> None:
        """进度非负。"""
        with pytest.raises(ValidationError):
            ImportJobStatus.model_validate({"job_id": "1", "status": "running", "progress_done": -1})
