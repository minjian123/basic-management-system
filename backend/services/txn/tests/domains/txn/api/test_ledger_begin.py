"""全局事务开启端点：服务身份闸门、落库与分支 `xid` 回传。

开启是 TM 唯一「只写一次」的入口：分支声明在这里定型（`xid` 由 TM 生成），后续提交 / 回滚都按
这份账本推进。端点层只做参数转发与视图转换，业务校验在协调器。
"""

# 本文件直调端点的私有取用助手（覆盖「驱动未装配」的缺省分支），故放开私有访问。
# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.oauth.verify import VerifiedToken
from bms_core.transaction.base import TXN_ACTIVE
from bms_txn.domains.txn.api import ledger as api
from bms_txn.domains.txn.schemas.ledger import BeginGlobalTxnRequest
from tests_support.service_cases import TxnSessionCase
from tests_support.txn import RecordingBranchDriver, direct_request, payload_of

pytestmark = pytest.mark.kiwi_id(3489)


def _token(service: str = "identity") -> VerifiedToken:
    """构造服务身份令牌声明（`caller_service` 取自它）。

    Args:
        service: 服务标识。

    Returns:
        VerifiedToken: 令牌声明。
    """
    return VerifiedToken(subject=service, service=service, token_type="service")


class TestBeginEndpoint(TxnSessionCase):
    """开启端点的真链路（ASGI + 服务令牌）。"""

    async def test_begin_returns_view_with_branches(self) -> None:
        """合法声明：返回 `active` 视图与分支 `xid`，`caller_service` 取服务身份。"""
        async with self.service_http("identity") as client:
            response = await client.post(
                "/api/v1/txn/global",
                json={"branches": [{"branch_id": "b1", "service": "identity", "db_key": "platform"}]},
            )

        assert response.status_code == 200
        payload = payload_of(response)
        assert payload["code"] == 0
        data = payload["data"]
        assert data["state"] == TXN_ACTIVE
        assert data["caller_service"] == "identity"
        assert data["branches"][0]["xid"] == f"{data['global_txn_id']}|b1"
        assert data["branches"][0]["state"] == "active"

    async def test_begin_rejects_empty_branches(self) -> None:
        """空分支清单 ⇒ 业务码 10001（参数错误，不落库）。"""
        async with self.service_http("identity") as client:
            response = await client.post("/api/v1/txn/global", json={"branches": []})

        payload = payload_of(response)
        assert payload["code"] == 10001
        assert "至少需要一个分支" in str(payload["message"])

    async def test_begin_rejects_duplicate_branch(self) -> None:
        """分支标识重复 ⇒ 10001。"""
        async with self.service_http("identity") as client:
            response = await client.post(
                "/api/v1/txn/global",
                json={
                    "branches": [
                        {"branch_id": "b1", "service": "identity", "db_key": "platform"},
                        {"branch_id": "b1", "service": "file", "db_key": "platform"},
                    ]
                },
            )

        payload = payload_of(response)
        assert payload["code"] == 10001
        assert "分支标识重复" in str(payload["message"])

    async def test_begin_requires_service_identity(self) -> None:
        """用户票据 / 无票据一律 401（`20001` 票据验签失败）。"""
        response = await self.http.post(
            "/api/v1/txn/global",
            json={"branches": [{"branch_id": "b1", "service": "identity", "db_key": "platform"}]},
        )

        assert response.status_code == 401
        assert response.json()["code"] == 20001

    async def test_begin_persists_rows(self) -> None:
        """端点落库：主记录与分支行都可从库中读到。"""
        from bms_txn.domains.txn.repositories.ledger import GlobalTxnBranchRepository, GlobalTxnRepository

        async with self.service_http("identity") as client:
            response = await client.post(
                "/api/v1/txn/global",
                json={"branches": [{"branch_id": "b1", "service": "identity", "db_key": "platform"}]},
            )
        txn_id = payload_of(response)["data"]["global_txn_id"]

        assert await GlobalTxnRepository(self.session).get_by_global_txn_id(txn_id) is not None
        assert len(await GlobalTxnBranchRepository(self.session).list_by_txn(txn_id)) == 1

    async def test_begin_direct_with_recording_driver(self) -> None:
        """直调端点并注入记录型驱动：返回视图与快照一致（不经过装配态 `app.state`）。"""
        driver = RecordingBranchDriver()
        request = direct_request(driver)

        response = await api.begin_global_txn(
            BeginGlobalTxnRequest.model_validate(
                {"branches": [{"branch_id": "b2", "service": "notification", "db_key": "tenant:1001"}]}
            ),
            self.uow,
            _token("notification"),
            request,
        )

        assert response.code == 0
        assert response.data is not None
        assert response.data.caller_service == "notification"
        assert [item.branch_id for item in response.data.branches] == ["b2"]
        assert response.data.branches[0].db_key == "tenant:1001"
        assert driver.actions() == []

    async def test_begin_direct_applies_timeout(self) -> None:
        """直调时显式超时透传到协调器（截止时间按它计算）。"""
        request = direct_request(RecordingBranchDriver())

        response = await api.begin_global_txn(
            BeginGlobalTxnRequest.model_validate(
                {"branches": [{"branch_id": "b3", "service": "identity", "db_key": "platform"}], "timeout_seconds": 15}
            ),
            self.uow,
            _token(),
            request,
        )

        assert response.data is not None
        assert response.data.deadline_at is not None

    async def test_driver_falls_back_when_not_assembled(self) -> None:
        """应用未装配分支驱动 ⇒ 明确失败的不可用实现（不静默成功）。"""
        from bms_txn.domains.txn.services.driver import UnavailableBranchDriver

        request = direct_request(None)

        driver = api._driver(request)

        assert isinstance(driver, UnavailableBranchDriver)

    async def test_view_maps_branch_fields(self) -> None:
        """视图字段逐一映射（库键 / 状态 / 重试次数），不丢字段。"""
        request = direct_request(RecordingBranchDriver())

        response = await api.begin_global_txn(
            BeginGlobalTxnRequest.model_validate(
                {"branches": [{"branch_id": "b4", "service": "file", "db_key": "archive"}]}
            ),
            self.uow,
            _token("file"),
            request,
        )

        branch = response.data.branches[0]  # pyright: ignore[reportOptionalMemberAccess]
        assert branch.service == "file"
        assert branch.db_key == "archive"
        assert branch.retry_count == 0
        assert branch.last_error is None
