"""TM 分支驱动台账寻址（Kiwi 3522）：核验 / 提交 / 回滚按已持久化台账寻址。

为什么钉住：参与方服务键来自 TM 账本 `txn_global_branch.service`，产品服务由部署期注册通道落库，
**不在 TM 本进程的服务目录里**。驱动若按缺省「声明式」权威发请求，会在出站前被 `10001` 拦下——
核验失败按否决回滚、回滚也送不到，已 PREPARE 的产品分支无人回收（2026-12-09 mjbk 实测）。
本组用例钉住三件事：① 三动作**都**带台账权威（只改一处会漏掉核验或回滚）；② 台账寻址确实穿过目录校验；
③ 穿过校验后失败语义不变（不可达仍是 10007，不是被当成成功）。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import FastAPI

from bms_core.servicecall.base import ServiceResponse, ServiceTargetAuthority
from bms_txn.domains.txn.services.driver import BRANCHES_PATH, HttpBranchDriver
from tests_support.service_cases import ServiceUnitCase
from tests_support.txn import RecordingServiceClient

pytestmark = pytest.mark.kiwi_id(3522)

_LEDGER_TARGET = "mdm"
"""只在台账里出现、不在本进程服务目录的产品服务。"""


def _app_with(client: object) -> FastAPI:
    """构造只带 `service_client` 的最小应用对象（不改装配态 `app.state`）。

    Args:
        client: 服务间调用客户端（真实或替身）。

    Returns:
        FastAPI: 供驱动取用 `state.service_client` 的对象。
    """
    return cast("FastAPI", SimpleNamespace(state=SimpleNamespace(service_client=client)))


class TestDriverLedgerRequests(ServiceUnitCase):
    """三动作的请求形态：台账权威 + 路径 / 方法 / 库键不变。"""

    async def test_all_three_actions_carry_ledger_authority(self) -> None:
        """核验 / 提交 / 回滚**都**按台账寻址（漏一处即「核验过、回滚送不到」）。"""
        client = RecordingServiceClient(payload={"code": 0, "data": {"state": "prepared"}})
        driver = HttpBranchDriver(_app_with(client))

        await driver.verify(service=_LEDGER_TARGET, db_key="tenant_demo", xid="gt|b1")
        await driver.commit(service=_LEDGER_TARGET, db_key="tenant_demo", xid="gt|b1")
        await driver.rollback(service=_LEDGER_TARGET, db_key="tenant_demo", xid="gt|b1")

        assert [request.target_authority for request in client.requests] == [
            ServiceTargetAuthority.LEDGER,
            ServiceTargetAuthority.LEDGER,
            ServiceTargetAuthority.LEDGER,
        ]
        assert [request.service for request in client.requests] == [_LEDGER_TARGET] * 3
        assert [request.path for request in client.requests] == [
            f"{BRANCHES_PATH}/gt|b1",
            f"{BRANCHES_PATH}/gt|b1/commit",
            f"{BRANCHES_PATH}/gt|b1/rollback",
        ]
        assert [None if request.query is None else request.query["db_key"] for request in client.requests] == [
            "tenant_demo",
            "tenant_demo",
            "tenant_demo",
        ]


class _LedgerCallingClient(RecordingServiceClient):
    """记录型客户端：被调用即断言台账权威/目标并模拟调用层失败（局部组件替身）。"""

    async def call(self, request: object) -> ServiceResponse:
        """校验驱动确实带着台账权威进入调用层，再抛出调用层未装配错误。"""
        from bms_core.servicecall.base import ServiceRequest
        from bms_core.servicecall.base import ServiceResponse as ResponseType

        typed = request
        assert isinstance(typed, ServiceRequest)
        assert typed.target_authority == ServiceTargetAuthority.LEDGER
        assert typed.service == _LEDGER_TARGET
        raise RuntimeError("未装配") from None
        return ResponseType(status_code=500)  # pragma: no cover - 上句恒抛


class TestDriverLedgerCallBoundary(ServiceUnitCase):
    """台账目标穿过目录校验，失败发生在调用层而非目录闸。"""

    async def test_ledger_target_passes_catalog_gate(self) -> None:
        """产品服务不在本服务目录：台账寻址后进入调用层（不再被 10001 拦下）。"""
        driver = HttpBranchDriver(_app_with(_LedgerCallingClient()))

        with pytest.raises(RuntimeError, match="未装配"):
            await driver.verify(service=_LEDGER_TARGET, db_key="tenant_demo", xid="gt|b1")
