"""锁定契约（Kiwi 3102）：扫描与手动锁定请求默认值 / 锁定行契约。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.user.schemas.account_lock import (
    InactiveScanRequest,
    InactiveScanResult,
    LockItem,
    ManualLockRequest,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3102)

_SNOWFLAKE = 1234567890123456789


class TestAccountLockContract(PlatformUnitCase):
    """锁定契约默认值与必填项。"""

    async def test_scan_request_defaults_to_full_scan(self) -> None:
        """缺省空集合表示全量扫描；可显式限定范围。"""
        assert not InactiveScanRequest().user_ids
        scoped = InactiveScanRequest(user_ids=ConcurrentStableList((1, 2)))
        assert list(scoped.user_ids) == [1, 2]

    async def test_scan_result_counts(self) -> None:
        """扫描结果只承载候选数与锁定数。"""
        result = InactiveScanResult(scanned=3, locked=1)

        assert result.scanned == 3
        assert result.locked == 1

    async def test_manual_lock_reason_default_and_limit(self) -> None:
        """手动锁定原因可空（服务侧取默认文案），超长即拒。"""
        request = ManualLockRequest(user_id=_SNOWFLAKE)

        assert request.reason == ""
        with pytest.raises(ValidationError):
            ManualLockRequest(user_id=_SNOWFLAKE, reason="x" * 256)

    async def test_lock_item_requires_core_fields(self) -> None:
        """锁定行必填主键 / 用户主键 / 类型 / 锁定时间；账号与姓名默认为空串。"""
        item = LockItem(
            id=_SNOWFLAKE,
            user_id=_SNOWFLAKE + 1,
            lock_type="manual",
            locked_at=datetime.now(UTC).replace(tzinfo=None),
        )

        assert item.username == ""
        assert item.name == ""
        assert item.unlock_at is None
        assert item.unlock_mode is None
        with pytest.raises(ValidationError):
            LockItem(id=_SNOWFLAKE, user_id=_SNOWFLAKE, lock_type="manual")  # pyright: ignore[reportCallIssue]
