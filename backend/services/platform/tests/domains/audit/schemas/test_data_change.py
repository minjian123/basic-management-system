"""数据变更审计契约（Kiwi 3314）：三个模型的必填、默认可空与 ORM 直转。

列表与详情同构（同一个 `DataChangeItem`）：详情只多一层「按雪花主键反解月份定位分片」的服务逻辑，
契约本身不区分。链字段（`prev_hash` / `record_hash`）是**必填**——没有它们详情就无法复核完整性。
"""

# pyright: reportCallIssue=false, reportArgumentType=false
# 理由：负向契约用例故意省略必填列（链字段 / 时间）断言「缺了就拒」；另用 dict 字面量批量覆盖
# 列值再展开给行替身，静态层无法推断展开后的键类型。

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.audit.schemas.data_change import ChainVerifyView, DataChangeItem, DataChangePage
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3314)

_NOW = datetime(2026, 1, 1, tzinfo=UTC)


class _Row:
    """审计分片行的最小替身（只给 `from_attributes` 需要的列）。"""

    def __init__(self, **values: object) -> None:
        """按列名挂属性。"""
        for key, value in values.items():
            setattr(self, key, value)


def _row_values(**overrides: object):
    """一条审计行的合法列值。"""
    values = {
        "id": 11,
        "event_id": "evt-1",
        "tenant_id": 3,
        "table_name": "sys_demo",
        "record_id": 5,
        "field": "name",
        "old_value": '"旧"',
        "new_value": '"新"',
        "operator_id": 7,
        "domain_key": "demo",
        "occurred_at": _NOW,
        "prev_hash": "aaa",
        "record_hash": "bbb",
        "created_at": _NOW,
    }
    values.update(overrides)
    return values


class TestDataChangeItem(PlatformUnitCase):
    """审计条目。"""

    async def test_from_attributes_and_id_serialization(self) -> None:
        """分片行直转；主键与记录主键在 JSON 里都是字符串。"""
        item = DataChangeItem.model_validate(_Row(**_row_values()))
        dumped = item.model_dump(mode="json")

        assert item.id == 11
        assert dumped["id"] == "11"
        assert dumped["record_id"] == "5"
        assert dumped["tenant_id"] == "3"

    async def test_optional_columns_default_none(self) -> None:
        """租户 / 记录 / 操作人 / 新旧值可空（平台级链与新增行）。"""
        values = _row_values(tenant_id=None, record_id=None, operator_id=None, old_value=None, new_value=None)

        item = DataChangeItem.model_validate(_Row(**values))

        assert item.tenant_id is None
        assert item.record_id is None
        assert item.operator_id is None
        assert item.old_value is None

    async def test_chain_fields_and_times_required(self) -> None:
        """链字段与两个时间列必填。"""
        for missing in ("prev_hash", "record_hash", "occurred_at", "created_at"):
            values = _row_values()
            values.pop(missing)
            with pytest.raises(ValidationError):
                DataChangeItem.model_validate(_Row(**values))


class TestDataChangePage(PlatformUnitCase):
    """分页响应。"""

    async def test_carries_pagination_and_rows(self) -> None:
        """分页结构：list / total / page / size。"""
        page = DataChangePage(
            list=ConcurrentStableList([DataChangeItem.model_validate(_Row(**_row_values()))]),
            total=1,
            page=1,
            size=20,
        )

        assert page.total == 1
        assert page.list[0].field == "name"


class TestChainVerifyView(PlatformUnitCase):
    """链校验结果。"""

    async def test_valid_result_defaults(self) -> None:
        """校验通过：断裂定位三项默认可空、月份清单默认空。"""
        view = ChainVerifyView(log_type="data_audit", valid=True, checked_records=3)

        assert view.broken_month is None
        assert view.broken_index is None
        assert view.broken_record_id is None
        assert list(view.checked_months) == []

    async def test_broken_result_locates_record(self) -> None:
        """断裂定位：月份 + 月内序号 + 记录主键（JSON 里字符串）。"""
        view = ChainVerifyView(
            log_type="data_audit",
            valid=False,
            checked_months=ConcurrentStableList(["202601"]),
            checked_records=2,
            broken_month="202601",
            broken_index=1,
            broken_record_id=42,
        )
        dumped = view.model_dump(mode="json")

        assert dumped["broken_record_id"] == "42"
        assert dumped["broken_index"] == 1

    async def test_required_fields(self) -> None:
        """`log_type` / `valid` / `checked_records` 必填。"""
        with pytest.raises(ValidationError):
            ChainVerifyView(valid=True, checked_records=0)
        with pytest.raises(ValidationError):
            ChainVerifyView(log_type="data_audit", valid=True)
