"""种子分支处理器注册与远程分支执行（07B `02_03` 拆分部署口径）。

为什么这层要测：拆分部署下每条种子只能在**声明它的服务进程**里执行——注册漏了，编排就拿到
`rejected`；远程转发写错，种子要么在错误的单元里执行（10008 拒），要么整批回滚。两条路径
都必须有用例守住。
"""

# pyright: reportPrivateUsage=false, reportUnknownArgumentType=false, reportUnknownMemberType=false

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ParamError
from bms_core.services.module_registry import SeedRecord
from bms_core.tenant.seed import handlers, orchestrator
from bms_core.testing.case import UnitCase
from bms_core.transaction.base import BRANCH_PREPARED, BranchHandlerRegistry, BranchOp


def _seed(**fields: object) -> SeedRecord:
    """造一条默认合法的种子声明（归属 platform 服务）。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "name": "seed-demo",
            "module": "bms_core.tenant.seed.handlers",
            "entry": "register_service_seed_handlers",
            "service": "platform",
            "db_key": "platform_platform",
        }
    )
    base.update(fields.items())
    return SeedRecord(**cast("Any", dict(base)))


def _patched_loader(
    records: ConcurrentStableList[SeedRecord],
) -> Any:
    """返回替换 `load_product_manifests` 的函数（忽略入参）。"""

    def _load(_records: ConcurrentStableList[SeedRecord]) -> ConcurrentStableList[SeedRecord]:
        return records

    return _load


def _patched_catalog(records: ConcurrentStableList[SeedRecord]) -> Any:
    """返回替换 `seed_catalog_view` 的函数。"""

    def _view() -> ConcurrentStableList[SeedRecord]:
        return records

    return _view


class TestServiceSeedHandlers(UnitCase):
    """按 `service` 过滤声明并动态注册入口。"""

    def test_registers_only_own_service(self, monkeypatch: pytest.MonkeyPatch) -> None:
        records: ConcurrentStableList[SeedRecord] = ConcurrentStableList(
            [
                _seed(name="seed-own", op="seed-own"),
                _seed(name="seed-other", op="seed-other", service="tenant"),
            ]
        )
        monkeypatch.setattr(handlers, "load_product_manifests", _patched_loader(records))
        monkeypatch.setattr(handlers, "seed_catalog_view", _patched_catalog(records))
        registry = BranchHandlerRegistry()

        handlers.register_service_seed_handlers(registry, service_key="platform")

        assert registry.ops().to_list() == ["seed-own"]

    def test_op_falls_back_to_name_and_skips_registered(self, monkeypatch: pytest.MonkeyPatch) -> None:
        records: ConcurrentStableList[SeedRecord] = ConcurrentStableList([_seed(name="seed-own")])
        monkeypatch.setattr(handlers, "load_product_manifests", _patched_loader(records))
        monkeypatch.setattr(handlers, "seed_catalog_view", _patched_catalog(records))
        registry = BranchHandlerRegistry()
        registry.register("seed-own", cast("Any", _seed))

        handlers.register_service_seed_handlers(registry, service_key="platform")

        assert registry.ops().to_list() == ["seed-own"]


class _FakeResponse:
    """服务调用响应替身（`payload()` + `status_code`）。"""

    def __init__(self, status_code: int, payload: object) -> None:
        self.status_code = status_code
        self._payload = payload

    def payload(self) -> object:
        return self._payload


class _FakeClient:
    """服务间调用客户端替身（记录请求、返回预设响应）。"""

    def __init__(self, response: _FakeResponse) -> None:
        self._response = response
        self.requests: ConcurrentStableList[object] = ConcurrentStableList()

    async def call(self, request: object) -> _FakeResponse:
        self.requests.add(request)
        return self._response


class TestRemoteBranch(UnitCase):
    """跨服务分支：转发到声明方进程、按状态判定。"""

    def _ops(self) -> ConcurrentStableFrozenList[BranchOp]:
        op = BranchOp(op="seed-tenant", args=ConcurrentStableFrozenDict({"tenant": "demo"}))
        return ConcurrentStableFrozenList((op,))

    async def test_prepared_returns_state(self) -> None:
        client = _FakeClient(_FakeResponse(200, {"data": {"state": BRANCH_PREPARED}}))

        state, stats = await orchestrator._run_remote_branch(
            client, service="tenant", xid="x-1", db_key="platform_tenant_demo", ops=self._ops()
        )

        assert state == BRANCH_PREPARED
        assert stats.created == 0
        request = cast("Any", client.requests[0])
        assert request.service == "tenant"
        assert request.json_body["ops"][0]["op"] == "seed-tenant"

    async def test_not_prepared_rejected(self) -> None:
        client = _FakeClient(_FakeResponse(200, {"data": {"state": "rejected"}}))

        with pytest.raises(ParamError):
            await orchestrator._run_remote_branch(
                client, service="tenant", xid="x-1", db_key="platform_tenant_demo", ops=self._ops()
            )

    async def test_http_error_rejected(self) -> None:
        client = _FakeClient(_FakeResponse(500, {"code": 50000}))

        with pytest.raises(ParamError):
            await orchestrator._run_remote_branch(
                client, service="tenant", xid="x-1", db_key="platform_tenant_demo", ops=self._ops()
            )

    async def test_invalid_payload_rejected(self) -> None:
        client = _FakeClient(_FakeResponse(200, "not-a-dict"))

        with pytest.raises(ParamError):
            await orchestrator._run_remote_branch(
                client, service="tenant", xid="x-1", db_key="platform_tenant_demo", ops=self._ops()
            )
