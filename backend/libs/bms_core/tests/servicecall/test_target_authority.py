"""服务间调用目标权威（Kiwi 3521）：业务调用按目录校验、台账寻址只跳过目录校验。

为什么钉住：TM 的分支驱动目标（参与方服务键）来自**已持久化台账**，而产品服务由部署期注册通道落库，
不在 TM 本进程的服务目录里。若走缺省「声明式」权威，TM 会在**出站前**被 `10001` 拦下——核验被判否决、
整笔全局事务回滚、已 PREPARE 的产品分支无人回滚（2026-12-09 mjbk 实测：种子零落库 + 悬挂分支累积）。
同时必须钉住「台账寻址不是万能钥匙」：公开契约面、方法、基址与韧性策略一律照旧校验。
"""

from __future__ import annotations

import httpx
import pytest

from bms_core.circuit.base import BaseCircuitBreaker, CircuitState
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.fallback.base import BaseFallbackPolicy, FallbackAction
from bms_core.ratelimit.base import BaseRateLimiter, RateLimitDecision, RateLimitRule
from bms_core.servicecall.base import (
    DEFAULT_BASE_URL_TEMPLATE,
    ServiceCallPolicy,
    ServiceRequest,
    ServiceTargetAuthority,
    validate_service_request,
)
from bms_core.servicecall.http import HttpServiceClient
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3521)

_DECLARED_SERVICE = "platform"
"""服务目录常量里登记启用的平台服务。"""

_LEDGER_SERVICE = "mdm"
"""只在账本里存在、不在本进程服务目录的产品服务（台账寻址目标）。"""


def _request(
    *,
    service: str = _DECLARED_SERVICE,
    method: str = "POST",
    path: str = "/api/v1/txn/branches/gt|b1",
    authority: ServiceTargetAuthority = ServiceTargetAuthority.DECLARED,
    **overrides: object,
) -> ServiceRequest:
    """构造一次调用请求（只覆盖用例关心的字段）。"""
    fields: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "service": service,
            "method": method,
            "path": path,
            "target_authority": authority,
        }
    )
    for key, value in overrides.items():
        fields.set(key, value)
    return ServiceRequest(**dict(fields.items()))  # pyright: ignore[reportArgumentType]


class _Circuit(BaseCircuitBreaker):
    """熔断替身：恒放行并记录依赖。"""

    auto_register = False

    async def allow(self, dependency: str) -> bool:
        del dependency
        return True

    async def record_success(self, dependency: str) -> None:
        del dependency

    async def record_failure(self, dependency: str) -> None:
        del dependency

    async def state(self, dependency: str) -> CircuitState:
        del dependency
        return CircuitState.CLOSED


class _Fallback(BaseFallbackPolicy):
    """降级替身：恒上抛（用例不触发传输失败）。"""

    auto_register = False

    async def resolve(self, dependency: str, *, exc: BaseException | None = None) -> FallbackAction:
        del dependency, exc
        return FallbackAction.RAISE


class _Limiter(BaseRateLimiter):
    """限流替身：恒放行。"""

    auto_register = False

    async def check(self, key: str, rule: RateLimitRule) -> RateLimitDecision:
        del key
        return RateLimitDecision(allowed=True, limit=rule.limit, remaining=0, reset_after=1)


def _client(
    requests: ConcurrentStableList[httpx.Request], *, records: ConcurrentStableList[object]
) -> HttpServiceClient:
    """装配带空目录的 HTTP 客户端（传输替身记录出站请求）。"""

    def _handle(request: httpx.Request) -> httpx.Response:
        requests.add(request)
        return httpx.Response(200, content=b'{"code": 0, "data": {"state": "prepared"}}')

    client = HttpServiceClient(
        circuit_breaker=_Circuit(),
        fallback_policy=_Fallback(),
        rate_limiter=_Limiter(),
        base_url_template=DEFAULT_BASE_URL_TEMPLATE,
        transport=httpx.MockTransport(_handle),
    )
    client.catalog_provider = lambda: records  # pyright: ignore[reportAttributeAccessIssue]
    return client


class TestDefaultAuthority(UnitCase):
    """缺省仍是「声明式」：业务调用口径零变化。"""

    def test_default_is_declared(self) -> None:
        """不显式给权威时按声明式（业务调用）。"""
        assert _request().target_authority is ServiceTargetAuthority.DECLARED

    def test_declared_registered_service_passes(self) -> None:
        """目录内已登记启用的目标放行。"""
        validate_service_request(_request())

    def test_declared_unregistered_service_is_rejected(self) -> None:
        """目录里没有的目标一律 10001（业务侧不得借台账寻址绕行）。"""
        with pytest.raises(ParamError) as caught:
            validate_service_request(_request(service=_LEDGER_SERVICE))

        assert caught.value.code == 10001
        assert "未登记" in str(caught.value.message)


class TestLedgerAuthority(UnitCase):
    """台账寻址：只跳过目录校验，其余边界照旧。"""

    def test_ledger_unregistered_service_passes(self) -> None:
        """目标不在本进程目录（产品服务）也放行——权威来自已持久化台账。"""
        validate_service_request(_request(service=_LEDGER_SERVICE, authority=ServiceTargetAuthority.LEDGER))

    def test_ledger_registered_service_still_passes(self) -> None:
        """目录内目标在台账寻址下同样放行（两种权威不冲突）。"""
        validate_service_request(_request(authority=ServiceTargetAuthority.LEDGER))

    def test_ledger_still_rejects_non_public_surface(self) -> None:
        """公开契约面不因台账寻址放开。"""
        for path in ("/internal/demo", "/api/v2/demo", "/api/v1x/demo"):
            with pytest.raises(ParamError):
                validate_service_request(_request(path=path, authority=ServiceTargetAuthority.LEDGER))

    def test_ledger_still_rejects_invalid_method_and_base_url(self) -> None:
        """空方法与非法基址照旧拒。"""
        with pytest.raises(ParamError):
            validate_service_request(_request(method="", authority=ServiceTargetAuthority.LEDGER))
        with pytest.raises(ParamError):
            validate_service_request(_request(base_url="mdm:8000", authority=ServiceTargetAuthority.LEDGER))

    def test_ledger_still_rejects_invalid_policy(self) -> None:
        """超时非正数 / 重试为负照旧拒（韧性策略与权威无关）。"""
        for policy in (ServiceCallPolicy(timeout=0.0), ServiceCallPolicy(max_retries=-1)):
            with pytest.raises(ParamError):
                validate_service_request(_request(policy=policy, authority=ServiceTargetAuthority.LEDGER))

    def test_empty_service_rejected_in_both_authorities(self) -> None:
        """空目标在任何权威下都无从寻址。"""
        for authority in (ServiceTargetAuthority.DECLARED, ServiceTargetAuthority.LEDGER):
            with pytest.raises(ParamError):
                validate_service_request(_request(service="", authority=authority))


class TestHttpClientAddressing(UnitCase):
    """HTTP 客户端：台账寻址穿透目录校验，声明式仍在出站前拦下。"""

    async def test_ledger_request_reaches_transport(self) -> None:
        """目录缺目标时，带台账权威的请求真实发出并回响应。"""
        requests: ConcurrentStableList[httpx.Request] = ConcurrentStableList()
        client = _client(requests, records=ConcurrentStableList())

        response = await client.call(
            ServiceRequest(
                service=_LEDGER_SERVICE,
                method="GET",
                path="/api/v1/txn/branches/gt|b1",
                target_authority=ServiceTargetAuthority.LEDGER,
            )
        )
        await client.aclose()

        assert response.status_code == 200
        assert len(requests) == 1
        assert requests[0].url.host == _LEDGER_SERVICE
        assert requests[0].url.path == "/api/v1/txn/branches/gt|b1"

    async def test_declared_request_blocked_before_transport(self) -> None:
        """同一空目录下，声明式在出站前即拒（零请求）。"""
        requests: ConcurrentStableList[httpx.Request] = ConcurrentStableList()
        client = _client(requests, records=ConcurrentStableList())

        with pytest.raises(ParamError):
            await client.call(ServiceRequest(service=_LEDGER_SERVICE, method="GET", path="/api/v1/txn/branches/gt|b1"))
        await client.aclose()

        assert len(requests) == 0
