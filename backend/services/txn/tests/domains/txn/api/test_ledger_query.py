"""全局事务查询端点与鉴权：快照形态、时区差异与四端点统一闸门。

开批实测两处形态差异（已登记观察项，不改源码）：
1. `begin` 返回的 `deadline_at` 带 UTC 时区（内存快照），`status` 读库后为 naive（库列无时区）——
   两者相差 8 小时语义，因此本文件只断言「非空 + 可解析」，不做跨端点等值比较；
2. `last_error` 库内有值但视图恒 `null`（快照未回填），端点断言按现状描述。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from bms_core.oauth.verify import VerifiedToken
from bms_core.transaction.base import TXN_COMMITTED, TXN_ROLLING_BACK
from bms_txn.domains.txn.api import ledger as api
from bms_txn.domains.txn.schemas.ledger import BeginGlobalTxnRequest
from tests_support.service_cases import TxnSessionCase
from tests_support.txn import RecordingBranchDriver, direct_request, payload_of

pytestmark = pytest.mark.kiwi_id(3491)


def _token(service: str = "identity") -> VerifiedToken:
    """构造服务身份令牌声明。

    Args:
        service: 服务标识。

    Returns:
        VerifiedToken: 令牌声明。
    """
    return VerifiedToken(subject=service, service=service, token_type="service")


class TestQueryEndpoint(TxnSessionCase):
    """查询端点与鉴权。"""

    async def test_status_returns_snapshot(self) -> None:
        """查询命中：回状态、分支清单与发起方。"""
        async with self.service_http("identity") as client:
            begin = await client.post(
                "/api/v1/txn/global",
                json={"branches": [{"branch_id": "b1", "service": "identity", "db_key": "platform"}]},
            )
            txn_id = payload_of(begin)["data"]["global_txn_id"]
            response = await client.get(f"/api/v1/txn/global/{txn_id}")

        payload = payload_of(response)
        assert payload["code"] == 0
        assert payload["data"]["global_txn_id"] == txn_id
        assert payload["data"]["caller_service"] == "identity"
        assert [item["branch_id"] for item in payload["data"]["branches"]] == ["b1"]

    async def test_status_missing_txn_returns_param_error(self) -> None:
        """查询不存在的事务 ⇒ 10001（不返回空视图）。"""
        async with self.service_http("identity") as client:
            response = await client.get("/api/v1/txn/global/999999999999999999")

        payload = payload_of(response)
        assert payload["code"] == 10001
        assert "全局事务不存在" in str(payload["message"])

    async def test_status_rejects_user_ticket(self) -> None:
        """用户票据被拒：四端点共用服务身份闸门。"""
        response = await self.http.get("/api/v1/txn/global/gt1")

        assert response.status_code == 401
        assert response.json()["code"] == 20001

    async def test_begin_and_status_time_shape_differ(self) -> None:
        """开启返回带时区、查询读回 naive：形态差异按现状断言（观察项，不改源码）。"""
        async with self.service_http("identity") as client:
            begin = await client.post(
                "/api/v1/txn/global",
                json={"branches": [{"branch_id": "b1", "service": "identity", "db_key": "platform"}]},
            )
            begin_payload = payload_of(begin)
            txn_id = begin_payload["data"]["global_txn_id"]
            status = await client.get(f"/api/v1/txn/global/{txn_id}")

        begin_deadline = str(begin_payload["data"]["deadline_at"])
        status_deadline = str(payload_of(status)["data"]["deadline_at"])

        assert datetime.fromisoformat(begin_deadline.replace("Z", "+00:00")) is not None
        assert datetime.fromisoformat(status_deadline) is not None
        assert begin_deadline != status_deadline

    async def test_last_error_stays_null_in_view(self) -> None:
        """分支失败原因库内有值、视图恒 `null`（快照未回填该字段，观察项）。"""
        driver = RecordingBranchDriver()
        row = await self.create_txn(suffix="err", state=TXN_ROLLING_BACK)
        await self.create_branch(
            global_txn_id=row.global_txn_id, branch_id="b1", retry_count=2, last_error="参与端点未接入"
        )

        response = await api.get_global_txn(row.global_txn_id, self.uow, _token(), direct_request(driver))

        assert response.data is not None
        assert response.data.branches[0].retry_count == 2
        assert response.data.branches[0].last_error is None

    async def test_status_direct_returns_terminal_state(self) -> None:
        """直调查询：终态事务原样回 `committed`。"""
        driver = RecordingBranchDriver()
        row = await self.create_txn(suffix="direct", state=TXN_COMMITTED)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", state="committed")

        response = await api.get_global_txn(row.global_txn_id, self.uow, _token(), direct_request(driver))

        assert response.code == 0
        assert response.data is not None
        assert response.data.state == TXN_COMMITTED
        assert driver.actions() == []

    async def test_status_direct_reports_branch_order(self) -> None:
        """直调查询：分支按主键升序（调用方按 `branch_id` 对账，顺序须稳定）。"""
        driver = RecordingBranchDriver()
        row = await self.create_txn(suffix="order")
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b2")
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")

        response = await api.get_global_txn(row.global_txn_id, self.uow, _token(), direct_request(driver))

        assert response.data is not None
        assert [item.branch_id for item in response.data.branches] == ["b2", "b1"]

    async def test_direct_begin_view_has_timezone(self) -> None:
        """直调开启返回的截止时间带时区（与真链路一致的内存快照形态）。"""
        driver = RecordingBranchDriver()

        response = await api.begin_global_txn(
            BeginGlobalTxnRequest.model_validate(
                {"branches": [{"branch_id": "b1", "service": "identity", "db_key": "platform"}]}
            ),
            self.uow,
            _token(),
            direct_request(driver),
        )

        assert response.data is not None
        assert response.data.deadline_at is not None
        assert response.data.deadline_at.tzinfo is not None
