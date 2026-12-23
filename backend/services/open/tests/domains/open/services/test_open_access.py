"""开放接口调用安全防线编排测试（阶段十 03_01；Kiwi 3622）。

覆盖：
- 防线顺序：Bearer 解析 → 令牌校验（租户 / 过期 / 撤销 / 无效 / Redis 不可用）→ 身份客户端配置
  （未找到 / 客户端或租户不符 / 停用 / 能力不可用）→ IP 白名单 → 防重放 → scope → 按客户端限流
  （键 / 档位取 OpenConfig，支持配置源覆盖）→ 配额扣减（阈值透传）→ 业务上下文；
- 任一前序拒绝不触发后续外部调用（校验顺序与无副作用）；
- `get_open_call_context` 缺失 / 存在两分支；`OpenCallContext` 默认值；
- 依赖提供者 `get_open_access_guard` 按应用装配解析各协作者。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.config.base import BaseConfigSource
from bms_core.config.open_config import (
    QUOTA_ALERT_THRESHOLD_PERCENT_KEY,
    RATE_LIMIT_MAX_REQUESTS_KEY,
    RATE_LIMIT_WINDOW_SECONDS_KEY,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import (
    AuthError,
    OpenClientCredentialInvalidError,
    OpenClientDisabledError,
    OpenIpNotAllowedError,
    OpenQuotaExceededError,
    OpenRateLimitedError,
    OpenReplayRejectedError,
    OpenScopeNotGrantedError,
    OpenTokenExpiredError,
    OpenTokenInvalidError,
    OpenTokenRevokedError,
    RedisUnavailableError,
    ServiceUnavailableError,
)
from bms_core.oauth.base import BaseScopeChecker
from bms_core.oauth.scope_checker import OAuthScopeChecker
from bms_core.ratelimit.base import BaseRateLimiter, RateLimitDecision, RateLimitRule
from bms_open.domains.open.services.open_access import (
    OpenAccessGuard,
    OpenCallContext,
    get_open_access_guard,
    get_open_call_context,
)
from bms_open.domains.open.services.open_identity_config import ClientConfig
from bms_open.domains.open.services.open_quota import OpenQuotaGuard
from bms_open.domains.open.services.open_registry import OpenEndpointSpec
from bms_open.domains.open.services.open_replay import OpenReplayGuard
from bms_open.domains.open.services.token_validator import OpenCallerIdentity, OpenTokenValidator
from tests_support.identity import build_request
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3622)

_NOW = 1_700_000_000
_TENANT = "1001"
_CLIENT = "bms_client"
_TOKEN = "open-token-value"
_NONCE = "nonce-abcdefgh"


def _identity(
    *,
    scopes: Any = ("open:read", "open:write"),
    client_id: str = _CLIENT,
    tenant_id: str = _TENANT,
) -> OpenCallerIdentity:
    """构造调用方身份。"""
    return OpenCallerIdentity(
        client_id=client_id,
        tenant_id=tenant_id,
        scopes=ConcurrentStableFrozenList(scopes),
        token_version=2,
        token_id="jti-1",
        issued_at=_NOW - 60,
        expires_at=_NOW + 300,
        issuer="bms",
        audience=ConcurrentStableFrozenList(("open",)),
    )


def _config(
    *,
    found: bool = True,
    client_id: str = _CLIENT,
    tenant_id: str = _TENANT,
    status: str = "enabled",
    ip_whitelist: Any = (),
) -> ClientConfig:
    """构造客户端配置。"""
    return ClientConfig(
        found=found,
        client_id=client_id,
        tenant_id=tenant_id,
        ip_whitelist=ConcurrentStableFrozenList(ip_whitelist),
        status=status,
        version=3,
    )


class _StubTokenValidator:
    """脚本化令牌校验器替身。"""

    def __init__(self, *, identity: OpenCallerIdentity | None = None, error: Exception | None = None) -> None:
        self._identity = identity or _identity()
        self._error = error
        self.tokens: ConcurrentStableList[str] = ConcurrentStableList()

    async def validate(self, token: str, *, tenant_id: str | None = None) -> OpenCallerIdentity:
        """记录令牌并按配置返回或抛错。"""
        del tenant_id
        self.tokens.add(token)
        if self._error is not None:
            raise self._error
        return self._identity


class _StubConfigClient:
    """脚本化身份客户端配置读取替身。"""

    def __init__(self, *, config: ClientConfig | None = None, error: Exception | None = None) -> None:
        self._config = config or _config()
        self._error = error
        self.client_ids: ConcurrentStableList[str] = ConcurrentStableList()

    async def fetch(self, *, client_id: str) -> ClientConfig:
        """记录请求 client_id 并按配置返回或抛错。"""
        self.client_ids.add(client_id)
        if self._error is not None:
            raise self._error
        return self._config


class _StubQuotaGuard:
    """记录配额调用的替身。"""

    def __init__(self, *, error: Exception | None = None) -> None:
        self._error = error
        self.calls: ConcurrentStableList[tuple[str, int]] = ConcurrentStableList()

    async def acquire(self, *, tenant_id: str, threshold_percent: int) -> None:
        """记录调用并可按配置抛错。"""
        self.calls.add((tenant_id, threshold_percent))
        if self._error is not None:
            raise self._error


class _RecordingLimiter(BaseRateLimiter):
    """记录键与规则的限流替身。"""

    auto_register = False

    def __init__(self, *, allowed: bool = True) -> None:
        self._allowed = allowed
        self.keys: ConcurrentStableList[str] = ConcurrentStableList()
        self.rules: ConcurrentStableList[RateLimitRule] = ConcurrentStableList()

    async def check(self, key: str, rule: RateLimitRule) -> RateLimitDecision:
        """记录并返回预设判定。"""
        self.keys.add(key)
        self.rules.add(rule)
        return RateLimitDecision(allowed=self._allowed, limit=rule.limit, remaining=0, reset_after=0)


class _FakeRedis:
    """最小异步 Redis（防重放 nonce SETNX EX）。"""

    def __init__(self, *, broken: bool = False) -> None:
        self._broken = broken
        self.store: ConcurrentStableDict[str, str] = ConcurrentStableDict()

    async def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool:
        """SET NX EX 语义；broken 时抛错。"""
        del ex
        if self._broken:
            raise OSError("redis down")
        if nx and key in self.store:
            return False
        self.store.set(key, value)
        return True


class _MapSource(BaseConfigSource):
    """内存参数源替身（返回预置键值）。"""

    auto_register = False

    def __init__(self, values: Any = None) -> None:
        self._values: Any = values or {}

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """返回预置键值中请求命中的项。"""
        result: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for key in keys:
            if key in self._values:
                result.set(key, str(self._values[key]))
        return result


def _spec(*, method: str = "GET", scope: str = "open:read") -> OpenEndpointSpec:
    """构造开放端点登记项。"""
    return OpenEndpointSpec(method=method, path="/demo", required_scope=scope, handler=lambda: None)


def _trace() -> ConcurrentStableDict[str, str]:
    """构造审计收集字段初值。"""
    trace: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    trace.set("tenant_id", _TENANT)
    trace.set("client_id", "")
    trace.set("ip", "")
    return trace


class _AccessCase(ServiceUnitCase):
    """防线用例共用构造。"""

    def replay_guard(self, *, broken: bool = False) -> OpenReplayGuard:
        """构造使用假 Redis 与固定时间的防重放守卫。"""
        return OpenReplayGuard(redis=cast("Any", _FakeRedis(broken=broken)), now=lambda: _NOW)

    def guard(
        self,
        *,
        validator: _StubTokenValidator | None = None,
        config_client: _StubConfigClient | None = None,
        replay: OpenReplayGuard | None = None,
        limiter: _RecordingLimiter | None = None,
        quota: _StubQuotaGuard | None = None,
        scope_checker: BaseScopeChecker | None = None,
        config_source: BaseConfigSource | None = None,
    ) -> OpenAccessGuard:
        """构造防线编排器（默认各协作者放行）。"""
        return OpenAccessGuard(
            token_validator=cast("Any", validator or _StubTokenValidator()),
            config_client=cast("Any", config_client or _StubConfigClient()),
            replay_guard=replay or self.replay_guard(),
            scope_checker=scope_checker or OAuthScopeChecker(),
            rate_limiter=limiter or _RecordingLimiter(),
            quota_guard=cast("Any", quota or _StubQuotaGuard()),
            config_source=config_source,
        )

    def request(
        self,
        *,
        headers: Any = None,
        method: str = "GET",
        with_defaults: bool = True,
    ) -> Any:
        """构造请求（默认带合法 Authorization / 时间戳 / nonce 头，可整体指定头集）。"""
        merged: Any = {}
        if with_defaults:
            merged.update(
                {
                    "Authorization": f"Bearer {_TOKEN}",
                    "X-Timestamp": str(_NOW),
                    "X-Nonce": _NONCE,
                }
            )
        if headers is not None:
            merged.update(headers)
        return build_request(app=self.app, path="/api/open/v1/demo", method=method, headers=merged)


class TestAuthenticateSuccess(_AccessCase):
    """防线全部通过：上下文 / 顺序 / 配置覆盖。"""

    async def test_success_returns_context_and_trace(self) -> None:
        """全防线通过返回上下文，trace 回填 client / tenant / ip，配额阈值取默认配置 80。"""
        validator = _StubTokenValidator()
        limiter = _RecordingLimiter()
        quota = _StubQuotaGuard()
        guard = self.guard(validator=validator, limiter=limiter, quota=quota)
        trace = _trace()

        context = await guard.authenticate(self.request(), _spec(), trace)

        assert isinstance(context, OpenCallContext)
        assert (context.client_id, context.tenant_id) == (_CLIENT, _TENANT)
        assert list(context.scopes) == ["open:read", "open:write"]
        assert context.ip == "127.0.0.1"
        assert (context.token_id, context.token_version) == ("jti-1", 2)
        assert (context.method, context.path) == ("GET", "/api/open/v1/demo")
        assert list(validator.tokens) == [_TOKEN]
        assert list(limiter.keys) == [f"bms:{_TENANT}:rate:client:{_CLIENT}"]
        assert [(rule.limit, rule.window) for rule in limiter.rules] == [(600, 60)]
        assert list(quota.calls) == [(_TENANT, 80)]
        assert (trace.get("tenant_id"), trace.get("client_id"), trace.get("ip")) == (_TENANT, _CLIENT, "127.0.0.1")

    async def test_context_defaults(self) -> None:
        """`OpenCallContext` 默认集合为空不可变列表、其余字段默认值。"""
        context = OpenCallContext(client_id=_CLIENT, tenant_id=_TENANT)

        assert isinstance(context.scopes, ConcurrentStableFrozenList)
        assert list(context.scopes) == []
        assert (context.ip, context.token_id, context.token_version) == ("", "", 0)
        assert (context.method, context.path) == ("", "")

    async def test_config_source_overrides_rate_rule_and_threshold(self) -> None:
        """限流档位与配额阈值来自 OpenConfig.load（支持配置源覆盖）。"""
        source = _MapSource(
            {
                RATE_LIMIT_MAX_REQUESTS_KEY: "5",
                RATE_LIMIT_WINDOW_SECONDS_KEY: "30",
                QUOTA_ALERT_THRESHOLD_PERCENT_KEY: "70",
            }
        )
        limiter = _RecordingLimiter()
        quota = _StubQuotaGuard()
        guard = self.guard(limiter=limiter, quota=quota, config_source=cast("Any", source))

        await guard.authenticate(self.request(), _spec(), _trace())

        assert [(rule.limit, rule.window) for rule in limiter.rules] == [(5, 30)]
        assert list(quota.calls) == [(_TENANT, 70)]


class TestAuthenticateFailures(_AccessCase):
    """防线各拒绝分支与顺序（前序拒绝不触发后续调用）。"""

    @pytest.mark.parametrize(
        "header",
        (None, "", "Basic abc", "Bearer", "Bearer   "),
    )
    async def test_missing_or_invalid_bearer_rejected(self, header: str | None) -> None:
        """Authorization 缺失 / 非 Bearer / 空令牌 → 81105/401，不调用令牌校验器。"""
        validator = _StubTokenValidator()
        guard = self.guard(validator=validator)
        headers: Any = {} if header is None else {"Authorization": header}

        with pytest.raises(OpenTokenInvalidError) as exc:
            await guard.authenticate(self.request(headers=headers, with_defaults=False), _spec(), _trace())

        self.assert_error(exc.value, code=81105)
        assert exc.value.http_status == 401
        assert not validator.tokens

    @pytest.mark.parametrize(
        ("error", "code", "status"),
        (
            (OpenTokenInvalidError("bad"), 81105, 401),
            (OpenTokenExpiredError("expired"), 81103, 401),
            (OpenTokenRevokedError("revoked"), 81104, 401),
            (RedisUnavailableError("redis down"), 10012, 503),
        ),
    )
    async def test_token_validator_errors_propagate(self, error: Exception, code: int, status: int) -> None:
        """令牌校验器异常原样透传（81103/81104/81105/10012），不调用下游。"""
        config_client = _StubConfigClient()
        guard = self.guard(validator=_StubTokenValidator(error=error), config_client=config_client)

        with pytest.raises(type(error)) as exc:
            await guard.authenticate(self.request(), _spec(), _trace())

        self.assert_error(exc.value, code=code)
        assert cast("Any", exc.value).http_status == status
        assert not config_client.client_ids

    @pytest.mark.parametrize(
        ("config", "error_type", "code", "status"),
        (
            (_config(found=False), OpenClientCredentialInvalidError, 81101, 401),
            (_config(client_id="other"), OpenClientCredentialInvalidError, 81101, 401),
            (_config(tenant_id="2002"), OpenClientCredentialInvalidError, 81101, 401),
            (_config(status="disabled"), OpenClientDisabledError, 81102, 403),
        ),
    )
    async def test_client_config_state_checks(
        self,
        config: ClientConfig,
        error_type: type[Exception],
        code: int,
        status: int,
    ) -> None:
        """配置 found=false / client 不符 / tenant 不符 → 81101；停用 → 81102；后续不执行。"""
        limiter = _RecordingLimiter()
        quota = _StubQuotaGuard()
        guard = self.guard(config_client=_StubConfigClient(config=config), limiter=limiter, quota=quota)
        trace = _trace()

        with pytest.raises(error_type) as exc:
            await guard.authenticate(self.request(), _spec(), trace)

        self.assert_error(exc.value, code=code)
        assert cast("Any", exc.value).http_status == status
        assert trace.get("client_id") == _CLIENT
        assert not limiter.keys
        assert not quota.calls

    async def test_config_unavailable_propagates(self) -> None:
        """身份配置能力不可用（10007）原样透传。"""
        guard = self.guard(config_client=_StubConfigClient(error=ServiceUnavailableError("config down")))

        with pytest.raises(ServiceUnavailableError) as exc:
            await guard.authenticate(self.request(), _spec(), _trace())

        self.assert_error(exc.value, code=10007)
        assert exc.value.http_status == 503

    async def test_ip_whitelist_rejected_without_downstream_calls(self) -> None:
        """IP 不在白名单 → 81107/403；防重放 / 限流 / 配额均不执行。"""
        limiter = _RecordingLimiter()
        quota = _StubQuotaGuard()
        redis = _FakeRedis()
        replay = OpenReplayGuard(redis=cast("Any", redis), now=lambda: _NOW)
        guard = self.guard(
            config_client=_StubConfigClient(config=_config(ip_whitelist=("10.0.0.0/8",))),
            replay=replay,
            limiter=limiter,
            quota=quota,
        )

        with pytest.raises(OpenIpNotAllowedError) as exc:
            await guard.authenticate(self.request(), _spec(), _trace())

        self.assert_error(exc.value, code=81107)
        assert exc.value.http_status == 403
        assert not redis.store
        assert not limiter.keys
        assert not quota.calls

    async def test_ip_whitelist_allows_matching_source(self) -> None:
        """来源 IP 命中白名单放行（127.0.0.0/8）。"""
        guard = self.guard(config_client=_StubConfigClient(config=_config(ip_whitelist=("127.0.0.0/8",))))

        context = await guard.authenticate(self.request(), _spec(), _trace())

        assert context.ip == "127.0.0.1"

    async def test_replay_missing_headers_and_duplicate_nonce(self) -> None:
        """防重放缺失时间戳 → 81108/409；同 nonce 重复 → 81108/409，限流 / 配额不执行。"""
        limiter = _RecordingLimiter()
        quota = _StubQuotaGuard()
        guard = self.guard(limiter=limiter, quota=quota)

        no_timestamp = self.request(headers={"X-Timestamp": ""})
        with pytest.raises(OpenReplayRejectedError) as exc:
            await guard.authenticate(no_timestamp, _spec(), _trace())
        self.assert_error(exc.value, code=81108)
        assert exc.value.http_status == 409

        await guard.authenticate(self.request(), _spec(), _trace())
        with pytest.raises(OpenReplayRejectedError) as duplicate:
            await guard.authenticate(self.request(), _spec(), _trace())
        self.assert_error(duplicate.value, code=81108)
        assert duplicate.value.http_status == 409
        assert len(limiter.keys) == 1
        assert len(quota.calls) == 1

    async def test_replay_redis_unavailable_fail_closed(self) -> None:
        """防重放 Redis 不可用 → 10012/503 fail-closed。"""
        guard = self.guard(replay=self.replay_guard(broken=True))

        with pytest.raises(RedisUnavailableError) as exc:
            await guard.authenticate(self.request(), _spec(), _trace())

        self.assert_error(exc.value, code=10012)
        assert exc.value.http_status == 503

    async def test_scope_not_granted_blocks_downstream(self) -> None:
        """只读 scope 未授予写接口 → 81106/403；限流 / 配额不执行。"""
        limiter = _RecordingLimiter()
        quota = _StubQuotaGuard()
        guard = self.guard(
            validator=_StubTokenValidator(identity=_identity(scopes=("open:read",))),
            limiter=limiter,
            quota=quota,
        )

        with pytest.raises(OpenScopeNotGrantedError) as exc:
            await guard.authenticate(self.request(method="POST"), _spec(method="POST", scope="open:write"), _trace())

        self.assert_error(exc.value, code=81106)
        assert exc.value.http_status == 403
        assert not limiter.keys
        assert not quota.calls

    async def test_scope_unknown_rejected(self) -> None:
        """未登记 scope → 81106/403（scope checker fail-closed）。"""
        guard = self.guard()

        with pytest.raises(OpenScopeNotGrantedError) as exc:
            await guard.authenticate(self.request(), _spec(scope="unknown:read"), _trace())

        self.assert_error(exc.value, code=81106)
        assert exc.value.http_status == 403

    async def test_rate_limited_blocks_quota(self) -> None:
        """按客户端限流超限 → 81109/429；配额不执行。"""
        limiter = _RecordingLimiter(allowed=False)
        quota = _StubQuotaGuard()
        guard = self.guard(limiter=limiter, quota=quota)

        with pytest.raises(OpenRateLimitedError) as exc:
            await guard.authenticate(self.request(), _spec(), _trace())

        self.assert_error(exc.value, code=81109)
        assert exc.value.http_status == 429
        assert list(limiter.keys) == [f"bms:{_TENANT}:rate:client:{_CLIENT}"]
        assert not quota.calls

    @pytest.mark.parametrize(
        ("error", "code", "status"),
        (
            (OpenQuotaExceededError("quota exceeded"), 81110, 429),
            (ServiceUnavailableError("quota down"), 10007, 503),
            (RedisUnavailableError("redis down"), 10012, 503),
        ),
    )
    async def test_quota_errors_propagate(self, error: Exception, code: int, status: int) -> None:
        """配额超限 / 配额服务不可用 / Redis 不可用均原样透传。"""
        guard = self.guard(quota=_StubQuotaGuard(error=error))

        with pytest.raises(type(error)) as exc:
            await guard.authenticate(self.request(), _spec(), _trace())

        self.assert_error(exc.value, code=code)
        assert cast("Any", exc.value).http_status == status


class TestContextAndProvider(_AccessCase):
    """调用上下文提供者与防线编排器依赖提供者。"""

    async def test_get_open_call_context_missing_and_present(self) -> None:
        """上下文缺失抛 20001；存在时返回原对象。"""
        request = self.request()
        with pytest.raises(AuthError) as exc:
            get_open_call_context(request)
        self.assert_error(exc.value, code=20001)
        assert exc.value.http_status == 401

        context = OpenCallContext(client_id=_CLIENT, tenant_id=_TENANT)
        request.state.open_call = context
        assert get_open_call_context(request) is context

    async def test_provider_builds_guard_from_app_assembly(self) -> None:
        """`get_open_access_guard` 从应用装配解析各协作者（真实类型）。"""
        _ = self.app
        request = build_request(app=self.app, path="/api/open/v1/demo")

        guard = get_open_access_guard(request)

        assert isinstance(guard, OpenAccessGuard)
        assert isinstance(guard._token_validator, OpenTokenValidator)  # pyright: ignore[reportPrivateUsage]
        assert isinstance(guard._scope_checker, OAuthScopeChecker)  # pyright: ignore[reportPrivateUsage]
        assert isinstance(guard._quota_guard, OpenQuotaGuard)  # pyright: ignore[reportPrivateUsage]
        assert guard._config_source is not None  # pyright: ignore[reportPrivateUsage]

    async def test_provider_without_app_state_service_client_raises(self) -> None:
        """应用未装配服务间客户端时提供者抛错（不返回半成品）。"""
        fake_request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
        with pytest.raises(AttributeError):
            get_open_access_guard(cast("Any", fake_request))
