"""参与端点路由器（Kiwi 2833）：五条路由 / 鉴权口径 / 委派参与方。

为什么钉住：这五条端点是「谁挂端点谁参与」的接入面——执行端点只做协议翻译（请求 → 分支操作 →
参与方已有服务层方法），**不复制业务逻辑**；提交 / 回滚 / 状态 / 悬挂列举四条只接受 TM 服务身份
（否则任何服务都能单方面驱动别人的分支，两阶段就失去了「唯一权威决定点」）。
"""

# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false

from __future__ import annotations

from typing import Any

import pytest
from fastapi.routing import APIRoute

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.schemas.common import ApiResponse
from bms_core.testing.case import UnitCase
from bms_core.transaction.api import BranchExecuteRequest, BranchOpRequest, build_branch_router
from bms_core.transaction.base import BaseTransactionParticipant, BranchOp

pytestmark = pytest.mark.kiwi_id(2833)


class _RecordingParticipant(BaseTransactionParticipant):
    """参与方替身：记录调用并回固定分支状态（只验端点委派，不触引擎）。"""

    auto_register = False
    plugin_name = "recording"

    def __init__(self) -> None:
        """初始化空调用记录。"""
        self.calls: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()
        self.ops: ConcurrentStableList[BranchOp] = ConcurrentStableList()

    @property
    def enabled(self) -> bool:
        """恒定具备两阶段能力。

        Returns:
            bool: True。
        """
        return True

    async def execute_branch(self, *, xid: str, db_key: str, ops: ConcurrentStableList[BranchOp]) -> str:
        """记录分支操作并回 `prepared`。"""
        self.calls.add((f"execute:{xid}", db_key))
        self.ops.update(ops)
        return "prepared"

    async def commit_branch(self, *, xid: str, db_key: str) -> str:
        """记录提交并回 `committed`。"""
        self.calls.add((f"commit:{xid}", db_key))
        return "committed"

    async def rollback_branch(self, *, xid: str, db_key: str) -> str:
        """记录回滚并回 `rolled_back`。"""
        self.calls.add((f"rollback:{xid}", db_key))
        return "rolled_back"

    async def branch_state(self, *, xid: str, db_key: str) -> str:
        """记录状态核验并回 `prepared`。"""
        self.calls.add((f"state:{xid}", db_key))
        return "prepared"

    async def recover_branches(self, *, db_key: str) -> ConcurrentStableList[str]:
        """记录悬挂列举并回单个 `xid`。"""
        self.calls.add(("recover", db_key))
        return ConcurrentStableList(("x1",))


def _endpoints(key: str = "txn_branches", prefix: str = "/txn/branches") -> ConcurrentStableDict[tuple[str, str], Any]:
    """按（方法, 路径）取端点函数（直接调用，免起 ASGI 服务器）。

    Args:
        key: 路由登记键。
        prefix: 挂载前缀。

    Returns:
        ConcurrentStableDict[tuple[str, str], Any]: 端点映射。
    """
    found: ConcurrentStableDict[tuple[str, str], Any] = ConcurrentStableDict()
    for route in build_branch_router(key=key, prefix=prefix).routes:
        if not isinstance(route, APIRoute):
            continue
        for method in route.methods or set():
            found.set((method, route.path), route.endpoint)
    return found


class TestRouterShape(UnitCase):
    """路由形状与鉴权口径。"""

    async def test_five_routes_with_expected_methods(self) -> None:
        """五条路由（执行 / 提交 / 回滚 / 状态 / 悬挂列举）与路径就位。"""
        router = build_branch_router()
        routes = sorted(
            (sorted(route.methods or set()).pop(), route.path) for route in router.routes if isinstance(route, APIRoute)
        )

        assert routes == [
            ("GET", "/txn/branches"),
            ("GET", "/txn/branches/{xid}"),
            ("POST", "/txn/branches"),
            ("POST", "/txn/branches/{xid}/commit"),
            ("POST", "/txn/branches/{xid}/rollback"),
        ]

    async def test_prefix_is_configurable(self) -> None:
        """挂载前缀可按服务配置（端点路径随之变化）。"""
        found = _endpoints(key="custom_branches", prefix="/custom/branches")

        assert ("POST", "/custom/branches") in found
        assert ("GET", "/custom/branches/{xid}") in found


class TestDelegation(UnitCase):
    """端点委派：翻译请求并回统一响应。"""

    async def test_execute_translates_ops(self) -> None:
        """执行端点把请求操作按序翻成分支操作（载荷冻结）并委派参与方。"""
        participant = _RecordingParticipant()
        request = BranchExecuteRequest(
            xid="1|b1",
            db_key="platform",
            ops=ConcurrentStableList((BranchOpRequest(op="user.create", args=ConcurrentStableDict({"code": "u1"})),)),
        )

        response = await _endpoints()[("POST", "/txn/branches")](request, participant)

        assert isinstance(response, ApiResponse)
        assert response.data is not None
        assert (response.data.xid, response.data.state) == ("1|b1", "prepared")
        assert [(op.op, dict(op.args)) for op in participant.ops] == [("user.create", {"code": "u1"})]
        assert isinstance(participant.ops[0].args, ConcurrentStableFrozenDict)

    async def test_driven_endpoints_delegate(self) -> None:
        """提交 / 回滚 / 状态 / 悬挂列举四条端点逐一委派并回统一响应。"""
        endpoints = _endpoints()
        participant = _RecordingParticipant()

        committed = await endpoints[("POST", "/txn/branches/{xid}/commit")]("1|b1", participant, "platform")
        rolled_back = await endpoints[("POST", "/txn/branches/{xid}/rollback")]("1|b1", participant, "platform")
        state = await endpoints[("GET", "/txn/branches/{xid}")]("1|b1", participant, "platform")
        recovered = await endpoints[("GET", "/txn/branches")](participant, "platform")

        assert committed.data is not None and committed.data.state == "committed"
        assert rolled_back.data is not None and rolled_back.data.state == "rolled_back"
        assert state.data is not None and state.data.state == "prepared"
        assert recovered.data is not None
        assert (recovered.data.db_key, list(recovered.data.xids)) == ("platform", ["x1"])
        assert list(participant.calls) == [
            ("commit:1|b1", "platform"),
            ("rollback:1|b1", "platform"),
            ("state:1|b1", "platform"),
            ("recover", "platform"),
        ]
