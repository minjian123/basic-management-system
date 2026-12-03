"""全局事务与分支视图契约：四个端点共用的响应形态。

`begin` / `commit` / `rollback` / `status` 返回同一份视图；分支视图里 `last_error` 是可选字段
（当前实现不回填，属已登记观察项，本文件只断言「字段存在且默认空」）。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_txn.domains.txn.schemas.ledger import BranchView, GlobalTxnView
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3497)

_BRANCH = {
    "branch_id": "b1",
    "service": "identity",
    "db_key": "platform",
    "xid": "gt-b1",
    "state": "active",
    "retry_count": 0,
}


class TestBranchView(ServiceUnitCase):
    """分支视图七个字段。"""

    async def test_required_fields(self) -> None:
        """六个必填字段齐全即通过，`last_error` 缺省为空。"""
        view = BranchView.model_validate(_BRANCH)

        assert view.branch_id == "b1"
        assert view.service == "identity"
        assert view.db_key == "platform"
        assert view.xid == "gt-b1"
        assert view.state == "active"
        assert view.retry_count == 0
        assert view.last_error is None

    async def test_missing_field_rejected(self) -> None:
        """缺任一必填字段即拒（调用方据此判断契约是否对齐）。"""
        payload = dict(_BRANCH)
        payload.pop("xid")

        with pytest.raises(ValidationError):
            BranchView.model_validate(payload)

    async def test_last_error_accepts_message(self) -> None:
        """给出失败原因时原样保留（当前由库内行驱动，不在此处截断）。"""
        view = BranchView.model_validate({**_BRANCH, "last_error": "参与端点未接入"})

        assert view.last_error == "参与端点未接入"


class TestGlobalTxnView(ServiceUnitCase):
    """事务视图六个字段。"""

    async def test_minimal_view(self) -> None:
        """只给三个必填字段即可构造；时间可空、分支清单默认空插入序表。"""
        view = GlobalTxnView.model_validate({"global_txn_id": "gt1", "caller_service": "identity", "state": "active"})

        assert view.global_txn_id == "gt1"
        assert view.caller_service == "identity"
        assert view.state == "active"
        assert view.deadline_at is None
        assert view.decided_at is None
        assert isinstance(view.branches, ConcurrentStableList)
        assert list(view.branches) == []

    async def test_branches_preserve_order(self) -> None:
        """分支清单保序（调用方按 `branch_id` 对账，顺序漂移会导致误判）。"""
        view = GlobalTxnView.model_validate(
            {
                "global_txn_id": "gt1",
                "caller_service": "identity",
                "state": "committing",
                "branches": [
                    {**_BRANCH, "branch_id": "b2"},
                    {**_BRANCH, "branch_id": "b1"},
                ],
            }
        )

        assert [item.branch_id for item in view.branches] == ["b2", "b1"]

    async def test_missing_required_rejected(self) -> None:
        """缺状态即拒（终态 / 在途是调用方分流依据）。"""
        with pytest.raises(ValidationError):
            GlobalTxnView.model_validate({"global_txn_id": "gt1", "caller_service": "identity"})

    async def test_deadline_accepts_datetime(self) -> None:
        """截止时间接受 `datetime` 并按 ISO 形态序列化。"""
        moment = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
        view = GlobalTxnView.model_validate(
            {"global_txn_id": "gt1", "caller_service": "identity", "state": "active", "deadline_at": moment}
        )

        payload = json.loads(view.model_dump_json())
        assert payload["deadline_at"].startswith("2026-12-04T10:00:00")
        assert payload["global_txn_id"] == "gt1"
