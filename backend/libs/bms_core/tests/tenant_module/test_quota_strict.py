"""租户配额客户端严格模式测试（阶段十 03_01；Kiwi 3623）。

覆盖：
- `TenantQuotaClient.check_strict / consume_strict / release_strict` 请求契约（路径 / 方法 / 请求体 /
  服务令牌 scope `tenant_quota`）与 `TenantQuotaSnapshot` 解析（含无配额行 `limit_value=None`）；
- `82005` 超限转 `TenantQuotaExceededError` 并透传 `data`（非映射 `data` 转 None）；
- 下游异常 / 非 200 / 响应非对象 / 业务码非 0 / `data` 非对象 / 字段类型非法
  （`allowed` 非布尔、`used_value` 布尔或负数或非整数、`limit_value` 布尔或负数或非整数）→
  `ServiceUnavailableError`（10007 / 503 fail-closed）；
- 缺少租户上下文 / 租户主键非数字 / 数量非正数 → 10007 fail-closed（不发请求）；
- 既有 `TenantQuotaClient` fail-open 行为不变（原 Kiwi 3048 用例另行保持）。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ServiceUnavailableError, TenantQuotaExceededError
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.tenant_module.quota import TenantQuotaClient, TenantQuotaSnapshot
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3623)


class _StubClient(BaseServiceClient):
    """按预设响应回包或抛错的客户端替身（记录每次请求）。"""

    auto_register = False

    def __init__(self, *, status_code: int = 200, payload: object | None = None, raises: bool = False) -> None:
        """初始化。

        Args:
            status_code: 响应状态码。
            payload: 响应体（JSON 可序列化；None 为空体）。
            raises: 是否直接抛错（模拟下游不可达）。
        """
        self._status_code = status_code
        self._payload = payload
        self._raises = raises
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录请求并返回预设响应。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 预设响应。

        Raises:
            ConnectionError: 预设抛错时。
        """
        self.requests.add(request)
        if self._raises:
            raise ConnectionError("tenant service down")
        content = b"" if self._payload is None else json.dumps(self._payload).encode("utf-8")
        return ServiceResponse(status_code=self._status_code, content=content)


def _data(**overrides: object) -> object:
    """构造合法配额响应 data。

    Args:
        **overrides: 覆盖字段。

    Returns:
        object: 响应 data（字典）。
    """
    values: Any = {"allowed": True, "used_value": 1, "limit_value": 10}
    values.update(overrides)
    return values


class _QuotaStrictCase(UnitCase):
    """构造严格模式配额客户端。"""

    def make_client(
        self,
        stub: BaseServiceClient,
        *,
        tenant_id: str | None = "5",
        tenant_code: str | None = "demo",
    ) -> TenantQuotaClient:
        """构造配额客户端。

        Args:
            stub: 服务间调用客户端。
            tenant_id: 租户主键（字符串形态）。
            tenant_code: 租户编码。

        Returns:
            TenantQuotaClient: 配额客户端。
        """
        return TenantQuotaClient(stub, tenant_id=tenant_id, tenant_code=tenant_code)


class TestStrictRequests(_QuotaStrictCase):
    """严格模式请求契约与成功解析。"""

    async def test_check_consume_release_request_contracts(self) -> None:
        """三条严格方法分别发往 check / consume / release，请求体与 scope 口径一致。"""
        stub = _StubClient(payload={"code": 0, "data": _data()})
        quota = self.make_client(stub)

        check = await quota.check_strict("open_calls", 1)
        consume = await quota.consume_strict("open_calls", 1, ref="req-1")
        release = await quota.release_strict("open_calls", 2)

        assert all(isinstance(item, TenantQuotaSnapshot) for item in (check, consume, release))
        assert [(item.allowed, item.used_value, item.limit_value) for item in (check, consume, release)] == [
            (True, 1, 10),
            (True, 1, 10),
            (True, 1, 10),
        ]
        assert [request.path for request in stub.requests] == [
            "/api/v1/tenant/internal/quotas/check",
            "/api/v1/tenant/internal/quotas/consume",
            "/api/v1/tenant/internal/quotas/release",
        ]
        first = stub.requests[0]
        assert (first.service, first.method, first.tenant_id) == ("tenant", "POST", "5")
        assert first.headers is not None
        assert dict(first.headers).get("X-Tenant-Id") == "5"
        assert first.policy.scopes is not None
        assert list(first.policy.scopes) == ["tenant_quota"]
        assert first.json_body is not None
        assert dict(first.json_body) == {"tenant_id": 5, "quota_key": "open_calls", "amount": 1}
        second_body = stub.requests[1].json_body
        assert second_body is not None
        assert dict(second_body) == {"tenant_id": 5, "quota_key": "open_calls", "amount": 1, "ref": "req-1"}
        third_body = stub.requests[2].json_body
        assert third_body is not None
        assert dict(third_body) == {"tenant_id": 5, "quota_key": "open_calls", "amount": 2}

    async def test_snapshot_without_quota_row(self) -> None:
        """无配额行（limit_value=None）解析为不限制定量快照。"""
        stub = _StubClient(payload={"code": 0, "data": _data(limit_value=None, used_value=0)})

        snapshot = await self.make_client(stub).consume_strict("open_calls", 1)

        assert snapshot == TenantQuotaSnapshot(allowed=True, used_value=0, limit_value=None)


class TestStrictFailures(_QuotaStrictCase):
    """严格模式失败分支（82005 / 下游不可用 / 响应非法 / 上下文缺失）。"""

    async def test_quota_exceeded_passes_data(self) -> None:
        """业务码 82005 → TenantQuotaExceededError（82005 / 409）并透传 data。"""
        payload = {"code": 82005, "data": {"quota_key": "open_calls", "limit": 10, "used": 10}}
        stub = _StubClient(payload=payload)

        with pytest.raises(TenantQuotaExceededError) as exc:
            await self.make_client(stub).consume_strict("open_calls", 1)

        self.assert_error(exc.value, code=82005)
        assert exc.value.http_status == 409
        assert exc.value.data == {"quota_key": "open_calls", "limit": 10, "used": 10}

    async def test_quota_exceeded_non_mapping_data_becomes_none(self) -> None:
        """82005 但 data 非映射：data 置 None 仍抛配额超限。"""
        stub = _StubClient(payload={"code": 82005, "data": ["bad"]})

        with pytest.raises(TenantQuotaExceededError) as exc:
            await self.make_client(stub).consume_strict("open_calls", 1)

        assert exc.value.data is None

    @pytest.mark.parametrize(
        ("status_code", "payload"),
        (
            (503, None),
            (200, {"code": 0, "data": ["not-object"]}),
            (200, {"code": 0}),
            (200, {"code": 0, "data": _data(allowed="yes")}),
            (200, {"code": 0, "data": _data(used_value=True)}),
            (200, {"code": 0, "data": _data(used_value=-1)}),
            (200, {"code": 0, "data": _data(used_value="1")}),
            (200, {"code": 0, "data": _data(limit_value=True)}),
            (200, {"code": 0, "data": _data(limit_value=-1)}),
            (200, {"code": 0, "data": _data(limit_value="10")}),
            (500, {"code": 0, "data": _data()}),
            (200, {"code": 1, "data": _data()}),
        ),
    )
    async def test_invalid_response_fails_closed(self, status_code: int, payload: Any) -> None:
        """非 2xx / 非对象响应 / 业务码非 0 / data 与字段类型非法统一 10007/503。"""
        stub = _StubClient(status_code=status_code, payload=payload)

        with pytest.raises(ServiceUnavailableError) as exc:
            await self.make_client(stub).consume_strict("open_calls", 1)

        self.assert_error(exc.value, code=10007)
        assert exc.value.http_status == 503

    async def test_empty_non_json_body_fails_closed(self) -> None:
        """空响应体（非 JSON 对象）→ 10007/503。"""
        stub = _StubClient(status_code=200, payload=None)

        with pytest.raises(ServiceUnavailableError) as exc:
            await self.make_client(stub).check_strict("open_calls", 1)

        self.assert_error(exc.value, code=10007)
        assert exc.value.http_status == 503

    async def test_client_exception_fails_closed(self) -> None:
        """下游调用异常 → 10007/503。"""
        with pytest.raises(ServiceUnavailableError) as exc:
            await self.make_client(_StubClient(raises=True)).consume_strict("open_calls", 1)

        self.assert_error(exc.value, code=10007)
        assert exc.value.http_status == 503

    async def test_invalid_tenant_context_or_amount_fails_closed_without_request(self) -> None:
        """缺租户 / 租户主键非数字 / 数量非正 → 10007 且不发请求。"""
        stub = _StubClient(payload={"code": 0, "data": _data()})

        for quota, amount in (
            (self.make_client(stub, tenant_id=None), 1),
            (self.make_client(stub, tenant_id="demo"), 1),
            (self.make_client(stub), 0),
        ):
            with pytest.raises(ServiceUnavailableError) as exc:
                await quota.consume_strict("open_calls", amount)
            self.assert_error(exc.value, code=10007)
            assert exc.value.http_status == 503
        assert not stub.requests
