"""全局事务提交与回滚端点：真链路失败面 + 直调成功面。

参与端点（`/api/v1/txn/branches/...`）本仓无人挂载 ⇒ ASGI 真链路上提交必然驱动失败并落
`rolling_back`（这正是「参与端点未接入即明确失败」的现场）；提交成功与「决定点后回滚被吸收」
这两条正向路径用直调 + 记录型驱动覆盖。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.oauth.verify import VerifiedToken
from bms_core.transaction.base import BRANCH_PREPARED, TXN_COMMITTED, TXN_COMMITTING, TXN_ROLLED_BACK, BranchSpec
from bms_txn.domains.txn.api import ledger as api
from bms_txn.domains.txn.repositories.ledger import GlobalTxnRepository
from bms_txn.domains.txn.schemas.ledger import BeginGlobalTxnRequest
from tests_support.service_cases import TxnSessionCase
from tests_support.txn import RecordingBranchDriver, direct_request, payload_of

pytestmark = pytest.mark.kiwi_id(3490)


def _token(service: str = "identity") -> VerifiedToken:
    """构造服务身份令牌声明。

    Args:
        service: 服务标识。

    Returns:
        VerifiedToken: 令牌声明。
    """
    return VerifiedToken(subject=service, service=service, token_type="service")


class TestDecideEndpointsRealChain(TxnSessionCase):
    """ASGI 真链路：参与端点未挂载时的失败定位。"""

    async def test_commit_fails_when_participant_missing(self) -> None:
        """提交真链路：核验失败 ⇒ 按否决回滚且回滚也失败 ⇒ 停在 `rolling_back`（不落终态）。"""
        async with self.service_http("identity") as client:
            begin = await client.post(
                "/api/v1/txn/global",
                json={"branches": [{"branch_id": "b1", "service": "identity", "db_key": "platform"}]},
            )
            txn_id = payload_of(begin)["data"]["global_txn_id"]
            response = await client.post(f"/api/v1/txn/global/{txn_id}/commit")

        payload = payload_of(response)
        assert payload["code"] == 0
        assert payload["data"]["state"] == "rolling_back"
        assert payload["data"]["branches"][0]["retry_count"] >= 1

    async def test_rollback_fails_when_participant_missing(self) -> None:
        """回滚真链路：驱动失败 ⇒ 停在 `rolling_back`，等恢复器重驱动。"""
        async with self.service_http("identity") as client:
            begin = await client.post(
                "/api/v1/txn/global",
                json={"branches": [{"branch_id": "b1", "service": "identity", "db_key": "platform"}]},
            )
            txn_id = payload_of(begin)["data"]["global_txn_id"]
            response = await client.delete(f"/api/v1/txn/global/{txn_id}")

        payload = payload_of(response)
        assert payload["code"] == 0
        assert payload["data"]["state"] == "rolling_back"

    async def test_commit_missing_txn_returns_param_error(self) -> None:
        """提交不存在的事务 ⇒ 10001。"""
        async with self.service_http("identity") as client:
            response = await client.post("/api/v1/txn/global/999999999999999999/commit")

        assert payload_of(response)["code"] == 10001

    async def test_rollback_missing_txn_returns_param_error(self) -> None:
        """回滚不存在的事务 ⇒ 10001。"""
        async with self.service_http("identity") as client:
            response = await client.delete("/api/v1/txn/global/999999999999999999")

        assert payload_of(response)["code"] == 10001

    async def test_decide_requires_service_identity(self) -> None:
        """提交流程只认服务身份：用户票据 401。"""
        response = await self.http.post("/api/v1/txn/global/gt1/commit")

        assert response.status_code == 401
        assert response.json()["code"] == 20001


class TestDecideEndpointsDirect(TxnSessionCase):
    """直调端点 + 记录型驱动：正向路径与决定点语义。"""

    async def _begin(self, driver: RecordingBranchDriver) -> str:
        """直调开启端点并回全局事务标识。

        Args:
            driver: 记录型驱动（直调端点注入用）。

        Returns:
            str: 全局事务标识。
        """
        request = direct_request(driver)
        response = await api.begin_global_txn(
            BeginGlobalTxnRequest.model_validate(
                {"branches": [{"branch_id": "b1", "service": "identity", "db_key": "platform"}]}
            ),
            self.uow,
            _token(),
            request,
        )
        assert response.data is not None
        return response.data.global_txn_id

    async def test_commit_direct_reaches_committed(self) -> None:
        """直调提交（全票 `prepared`）⇒ `committed` 且回快照。"""
        driver = RecordingBranchDriver()
        txn_id = await self._begin(driver)

        response = await api.commit_global_txn(txn_id, self.uow, _token(), direct_request(driver))

        assert response.code == 0
        assert response.data is not None
        assert response.data.state == TXN_COMMITTED
        assert [item.state for item in response.data.branches] == ["committed"]

    async def test_rollback_direct_before_decision_point(self) -> None:
        """直调回滚（决定点前）⇒ `rolled_back`。"""
        driver = RecordingBranchDriver()
        txn_id = await self._begin(driver)

        response = await api.rollback_global_txn(txn_id, self.uow, _token(), direct_request(driver))

        assert response.data is not None
        assert response.data.state == TXN_ROLLED_BACK

    async def test_rollback_direct_after_decision_point_commits(self) -> None:
        """已过决定点再回滚 ⇒ 被幂等吸收，改为提交并落 `committed`。"""
        driver = RecordingBranchDriver()
        row = await self.create_txn(suffix="post", state=TXN_COMMITTING)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", state=BRANCH_PREPARED)

        response = await api.rollback_global_txn(row.global_txn_id, self.uow, _token(), direct_request(driver))

        assert response.data is not None
        assert response.data.state == TXN_COMMITTED

    async def test_commit_direct_on_terminal_is_idempotent(self) -> None:
        """终态事务再提交：回原快照、不重复驱动。"""
        driver = RecordingBranchDriver()
        row = await self.create_txn(suffix="done", state=TXN_COMMITTED)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", state="committed")

        response = await api.commit_global_txn(row.global_txn_id, self.uow, _token(), direct_request(driver))

        assert response.data is not None
        assert response.data.state == TXN_COMMITTED
        assert driver.actions() == []

    async def test_commit_direct_persists_state(self) -> None:
        """直调提交后库内状态同步为 `committed`（端点不只在内存改）。"""
        driver = RecordingBranchDriver()
        txn_id = await self._begin(driver)

        await api.commit_global_txn(txn_id, self.uow, _token(), direct_request(driver))

        self.session.expire_all()
        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(txn_id)
        assert stored is not None
        assert stored.state == TXN_COMMITTED

    async def test_commit_direct_multiple_branches(self) -> None:
        """多分支一起提交：视图按声明顺序回全部 `committed`。"""
        driver = RecordingBranchDriver()
        request = direct_request(driver)
        begin = await api.begin_global_txn(
            BeginGlobalTxnRequest.model_validate(
                {
                    "branches": [
                        {"branch_id": "b1", "service": "identity", "db_key": "platform"},
                        {"branch_id": "b2", "service": "file", "db_key": "tenant:1001"},
                    ]
                }
            ),
            self.uow,
            _token(),
            request,
        )
        txn_id = begin.data.global_txn_id  # pyright: ignore[reportOptionalMemberAccess]

        response = await api.commit_global_txn(txn_id, self.uow, _token(), request)

        assert [item.branch_id for item in response.data.branches] == ["b1", "b2"]  # pyright: ignore[reportOptionalMemberAccess]
        assert [item.state for item in response.data.branches] == ["committed", "committed"]  # pyright: ignore[reportOptionalMemberAccess]

    async def test_begin_then_commit_with_spec_list(self) -> None:
        """开启 → 提交的完整直调链路（分支声明由契约对象承载）。"""
        driver = RecordingBranchDriver()
        request = direct_request(driver)
        begin = await api.begin_global_txn(
            BeginGlobalTxnRequest.model_validate(
                {"branches": [BranchSpec(branch_id="b9", service="report", db_key="platform").__dict__]}
            ),
            self.uow,
            _token("report"),
            request,
        )
        assert begin.data is not None

        response = await api.commit_global_txn(begin.data.global_txn_id, self.uow, _token("report"), request)

        assert response.data is not None
        assert response.data.state == TXN_COMMITTED
        assert isinstance(response.data.branches, ConcurrentStableList)
