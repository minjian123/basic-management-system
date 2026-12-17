"""交易服务真实系统试点（T10，15_07）。

经全局测试宿主（9 服务一服务一进程）的真实 HTTP 访问 txn 服务：开启 / 查询 / 用户票据拒绝，
并用生产同构测试库（bms_test_txn 平台库）做落库断言；不依赖进程内 `assembled_system`。
"""

from __future__ import annotations

import pytest

from bms_txn.domains.txn.repositories.ledger import GlobalTxnBranchRepository, GlobalTxnRepository
from tests_support.service_cases import TxnSessionCase
from tests_support.txn import payload_of

pytestmark = pytest.mark.kiwi_id(3551)


class TestTxnSystemModelPilot(TxnSessionCase):
    """交易服务在全局已启动真实系统上的外部 HTTP 用例。"""

    async def test_begin_via_real_http_persists_rows(self) -> None:
        """真实 HTTP 开启全局事务：返回 active 视图并经生产同构库读到主记录与分支行。"""
        async with self.service_http("identity") as client:
            response = await client.post(
                "/api/v1/txn/global",
                json={"branches": [{"branch_id": "pilot-b1", "service": "identity", "db_key": "platform"}]},
            )

        assert response.status_code == 200
        payload = payload_of(response)
        assert payload["code"] == 0
        data = payload["data"]
        txn_id = data["global_txn_id"]
        assert data["caller_service"] == "identity"
        assert data["state"] == "active"
        assert data["branches"][0]["xid"] == f"{txn_id}|pilot-b1"
        assert await GlobalTxnRepository(self.session).get_by_global_txn_id(txn_id) is not None
        assert len(await GlobalTxnBranchRepository(self.session).list_by_txn(txn_id)) == 1

    async def test_begin_user_token_rejected_by_real_http(self) -> None:
        """用户票据访问服务间端点：真实服务按边缘/服务身份校验返回 401 + 20001。"""
        response = await self.http.post(
            "/api/v1/txn/global",
            json={"branches": [{"branch_id": "pilot-b2", "service": "identity", "db_key": "platform"}]},
        )

        assert response.status_code == 401
        assert response.json()["code"] == 20001

    async def test_query_via_real_http(self) -> None:
        """真实 HTTP 开启后可经真实 HTTP 查询同一事务视图。"""
        async with self.service_http("identity") as client:
            begun = payload_of(
                await client.post(
                    "/api/v1/txn/global",
                    json={"branches": [{"branch_id": "pilot-b3", "service": "identity", "db_key": "platform"}]},
                )
            )
            txn_id = begun["data"]["global_txn_id"]
            response = await client.get(f"/api/v1/txn/global/{txn_id}")

        assert response.status_code == 200
        payload = payload_of(response)
        assert payload["code"] == 0
        assert payload["data"]["global_txn_id"] == txn_id
        assert payload["data"]["branches"][0]["branch_id"] == "pilot-b3"
