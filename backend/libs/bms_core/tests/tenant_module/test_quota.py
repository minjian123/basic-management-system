"""租户配额内部契约客户端（Kiwi 3048）。

为什么钉住：配额是「消费先行、失败释放」的折中口径——超限必须明确拒绝（82005），而下游不可用
必须 fail-open（不阻断业务写入）。两者混淆会造成「配额服务一抖，全站写入失败」。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false

from __future__ import annotations

import json

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ServiceUnavailableError, TenantQuotaExceededError
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.tenant_module.quota import TenantQuotaClient
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3048)


class _StubClient(BaseServiceClient):
    """按预设响应回包或抛错的客户端（记录每次请求）。"""

    auto_register = False

    def __init__(self, *, status_code: int = 200, payload: object | None = None, raises: bool = False) -> None:
        """初始化。

        Args:
            status_code: 响应状态码。
            payload: 响应体（JSON 可序列化）。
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


def _ok() -> object:
    """成功响应体。

    Returns:
        object: `{code: 0, data: {...}}`。
    """
    return {"code": 0, "data": {"remaining": 9}}


class _QuotaCase(UnitCase):
    """构造客户端（缺省带租户上下文）。"""

    def quota_client(
        self, stub: BaseServiceClient, *, tenant_id: str | None = "5", tenant_code: str | None = "demo"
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


class TestConsume(_QuotaCase):
    """占用配额。"""

    async def test_consume_posts_internal_contract(self) -> None:
        """占用请求：目标租户服务内部面，租户位与业务字段齐全。"""
        stub = _StubClient(payload=_ok())

        await self.quota_client(stub).consume("user_count", 3, ref="invite-1")

        request = stub.requests[0]
        assert request.service == "tenant"
        assert request.method == "POST"
        assert request.path == "/api/v1/tenant/internal/quotas/consume"
        assert request.tenant_id == "5"
        assert request.headers is not None
        assert dict(request.headers).get("X-Tenant-Id") == "5"
        assert request.json_body is not None
        assert dict(request.json_body) == {"tenant_id": 5, "quota_key": "user_count", "amount": 3, "ref": "invite-1"}
        assert request.policy.scopes is not None
        assert list(request.policy.scopes) == ["tenant_quota"]

    async def test_consume_without_ref_omits_field(self) -> None:
        """未给业务引用时不写该字段（不落空串）。"""
        stub = _StubClient(payload=_ok())

        await self.quota_client(stub).consume("storage_bytes", 1)

        assert stub.requests[0].json_body is not None
        assert "ref" not in stub.requests[0].json_body

    async def test_quota_exceeded_is_rejected(self) -> None:
        """配额超限（82005）：抛配额超限异常（409），带业务数据。"""
        stub = _StubClient(payload={"code": 82005, "data": {"quota_key": "user_count", "limit": 10}})

        with pytest.raises(TenantQuotaExceededError) as exc:
            await self.quota_client(stub).consume("user_count", 1)

        self.assert_error(exc.value, code=82005)
        assert exc.value.http_status == 409

    @pytest.mark.parametrize(("status_code", "payload"), ((503, None), (200, {"code": 1})))
    async def test_unavailable_service_warns_but_passes(self, status_code: int, payload: object) -> None:
        """下游非 2xx / 业务码非 0：fail-open 告警放行（不阻断业务写入）。"""
        stub = _StubClient(status_code=status_code, payload=payload)

        await self.quota_client(stub).consume("open_calls", 1)

    async def test_missing_tenant_context_is_noop(self) -> None:
        """无租户上下文：空操作（不限制）。"""
        stub = _StubClient(payload=_ok())
        client = self.quota_client(stub, tenant_id=None)

        await client.consume("user_count", 1)
        await client.release("user_count", 1)

        assert not stub.requests

    async def test_non_numeric_tenant_id_is_noop(self) -> None:
        """租户主键非数字：空操作（不发请求）。"""
        stub = _StubClient(payload=_ok())

        await self.quota_client(stub, tenant_id="demo").consume("user_count", 1)

        assert not stub.requests

    async def test_connection_error_propagates_on_consume(self) -> None:
        """占用时下游抛错原样上抛（由调用方决定是否回滚业务）。"""
        with pytest.raises(ConnectionError):
            await self.quota_client(_StubClient(raises=True)).consume("user_count", 1)


class TestRelease(_QuotaCase):
    """释放配额。"""

    async def test_release_posts_release_action(self) -> None:
        """释放请求走 release 动作（不带业务引用）。"""
        stub = _StubClient(payload=_ok())

        await self.quota_client(stub).release("user_count", 2)

        request = stub.requests[0]
        assert request.path == "/api/v1/tenant/internal/quotas/release"
        assert request.json_body is not None
        assert dict(request.json_body) == {"tenant_id": 5, "quota_key": "user_count", "amount": 2}

    async def test_release_failure_is_swallowed(self) -> None:
        """释放失败不阻断业务回滚路径（仅告警）。"""
        await self.quota_client(_StubClient(raises=True)).release("user_count", 2)

    async def test_release_unavailable_service_is_swallowed(self) -> None:
        """释放下游不可用同样不抛（与占用不同）。"""
        await self.quota_client(_StubClient(status_code=503)).release("user_count", 2)


class TestResponseParsing(_QuotaCase):
    """响应解析兜底（`_raise_if_failed` 的可达分支）。"""

    async def test_invalid_response_body_is_service_unavailable(self) -> None:
        """200 但响应体非法（非 JSON / 非对象）：按服务不可用处理并放行。"""
        await self.quota_client(_StubClient(payload=["not-an-object"])).consume("user_count", 1)

    async def test_service_unavailable_error_type_is_expected(self) -> None:
        """直接断言解析产物：非 2xx 抛服务不可用（503）。"""
        from bms_core.tenant_module.quota import _raise_if_failed

        with pytest.raises(ServiceUnavailableError) as exc:
            _raise_if_failed(ServiceResponse(status_code=500))

        assert exc.value.http_status == 503
