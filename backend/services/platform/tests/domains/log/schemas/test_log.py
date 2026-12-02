"""审计日志接口契约（Kiwi 3236）：八项模型、雪花主键两态、集合形态与边界。

契约用例只校验模型口径（不涉库）。两条口径值得记住：
- **雪花主键**：入参接受字符串、模型内是整型、JSON 导出又是字符串——契约断言写 int，端点断言写 str；
- **集合字段**：`months` / `checked_months` 落插入序并发集合，判空用 `assert not x`（不是 `== []`）。
"""

# pyright: reportArgumentType=false
# 理由：契约用例刻意用「字面量映射 / 字符串化雪花主键 / 非法取值」构造入参——静态类型拒绝这些形态，
# 而它们正是运行期校验要拦的边界（口径同第 71 批契约用例）。

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.log.schemas.log import (
    EnsureShardsRequest,
    EnsureShardsResult,
    LoginLogItem,
    LoginLogPage,
    OperationLogItem,
    OperationLogPage,
    VerifyRequest,
    VerifyResult,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3236)

_NOW = datetime(2026, 12, 2, 3, 4, 5, tzinfo=UTC).replace(tzinfo=None)

_OPERATION_BASE = {
    "id": 1,
    "event_id": "evt-op",
    "module": "user",
    "action": "user:create",
    "method": "POST",
    "path": "/api/v1/users",
    "status": 200,
    "occurred_at": _NOW,
    "prev_hash": "0" * 64,
    "record_hash": "f" * 64,
    "created_at": _NOW,
}
"""操作日志条目的必备字段。"""

_LOGIN_BASE = {
    "id": 2,
    "event_id": "evt-login",
    "username": "tester",
    "status": "success",
    "occurred_at": _NOW,
    "prev_hash": "0" * 64,
    "record_hash": "f" * 64,
    "created_at": _NOW,
}
"""登录日志条目的必备字段。"""


class TestOperationLogItem(PlatformUnitCase):
    """操作日志条目。"""

    async def test_optional_fields_default_to_none(self) -> None:
        """可选字段（租户 / 操作人 / 查询串 / 错误摘要等）缺省为空。"""
        item = OperationLogItem.model_validate(_OPERATION_BASE)

        assert item.tenant_id is None
        assert item.user_id is None
        assert item.query_params is None
        assert item.params is None
        assert item.error_msg is None
        assert item.cost_time is None

    async def test_requires_core_fields(self) -> None:
        """主键 / 事件键 / 模块 / 动作 / 方法 / 路径 / 状态 / 时间 / 双哈希 / 写入时间必填。"""
        for missing in ("id", "event_id", "module", "action", "method", "path", "status", "occurred_at"):
            payload = {key: value for key, value in _OPERATION_BASE.items() if key != missing}
            with pytest.raises(ValidationError):
                OperationLogItem.model_validate(payload)

    async def test_snowflake_id_accepts_string_and_exports_string(self) -> None:
        """主键入参字符串 → 模型内整型 → JSON 导出又回字符串。"""
        item = OperationLogItem.model_validate({**_OPERATION_BASE, "id": "1800000000000000001", "user_id": "42"})

        assert item.id == 1800000000000000001
        assert item.user_id == 42
        assert item.model_dump(mode="json")["id"] == "1800000000000000001"
        assert item.model_dump(mode="json")["user_id"] == "42"


class TestLoginLogItem(PlatformUnitCase):
    """登录日志条目。"""

    async def test_requires_username_and_status(self) -> None:
        """登录名与结果必填（失败原因可空）。"""
        for missing in ("username", "status"):
            payload = {key: value for key, value in _LOGIN_BASE.items() if key != missing}
            with pytest.raises(ValidationError):
                LoginLogItem.model_validate(payload)

    async def test_failed_status_keeps_reason(self) -> None:
        """失败结果带原因。"""
        item = LoginLogItem.model_validate({**_LOGIN_BASE, "status": "failed", "fail_reason": "口令错误"})

        assert item.status == "failed"
        assert item.fail_reason == "口令错误"


class TestLogPages(PlatformUnitCase):
    """两类分页响应继承统一分页契约。"""

    async def test_operation_page_shape(self) -> None:
        """`list` / `total` / `page` / `size` 四字段，列表元素为条目模型。"""
        page = OperationLogPage(
            list=ConcurrentStableList([OperationLogItem.model_validate(_OPERATION_BASE)]),
            total=1,
            page=1,
            size=20,
        )

        assert page.total == 1
        assert int(page.list[0].id) == 1
        assert isinstance(page.list, ConcurrentStableList)

    async def test_login_page_shape(self) -> None:
        """登录分页同构。"""
        page = LoginLogPage(
            list=ConcurrentStableList([LoginLogItem.model_validate(_LOGIN_BASE)]),
            total=1,
            page=2,
            size=5,
        )

        assert page.page == 2
        assert page.size == 5
        assert page.list[0].username == "tester"

    async def test_items_read_from_orm_like_objects(self) -> None:
        """条目按 `from_attributes` 可从行对象取数（仓储返回行映射同构）。"""
        assert OperationLogItem.model_config.get("from_attributes") is True
        assert LoginLogItem.model_config.get("from_attributes") is True


class TestVerifyContracts(PlatformUnitCase):
    """链校验请求与结果。"""

    async def test_request_months_optional(self) -> None:
        """月份可空（空 = 台账全部），给了则按插入序保留。"""
        default = VerifyRequest(log_type="operation")
        explicit = VerifyRequest(log_type="operation", months=["202612", "202611"])

        assert default.months is None
        assert list(explicit.months) == ["202612", "202611"]
        assert isinstance(explicit.months, ConcurrentStableList)

    async def test_request_requires_log_type(self) -> None:
        """日志类型必填。"""
        with pytest.raises(ValidationError):
            VerifyRequest.model_validate({})

    async def test_result_defaults_and_json_shape(self) -> None:
        """月份清单缺省为空集合；雪花主键导出字符串。"""
        result = VerifyResult(log_type="login", valid=True, checked_records=0)

        assert not result.checked_months
        assert result.broken_month is None
        assert result.broken_index is None
        broken = VerifyResult(
            log_type="login",
            valid=False,
            checked_records=3,
            broken_month="202612",
            broken_index=2,
            broken_record_id=1800000000000000009,
        )
        assert broken.broken_record_id == 1800000000000000009
        assert broken.model_dump(mode="json")["broken_record_id"] == "1800000000000000009"


class TestEnsureShardsContracts(PlatformUnitCase):
    """分片预创建请求与结果。"""

    async def test_request_bounds(self) -> None:
        """提前月数缺省 1，允许 0（仅当月），负数拒绝。"""
        assert EnsureShardsRequest().months_ahead == 1
        assert EnsureShardsRequest(months_ahead=0).months_ahead == 0
        with pytest.raises(ValidationError):
            EnsureShardsRequest(months_ahead=-1)

    async def test_result_defaults_to_empty(self) -> None:
        """结果月份缺省为空集合（端点总回填，构造期可空）。"""
        result = EnsureShardsResult()

        assert not result.months
        assert isinstance(EnsureShardsResult(months=["202612"]).months, ConcurrentStableList)
