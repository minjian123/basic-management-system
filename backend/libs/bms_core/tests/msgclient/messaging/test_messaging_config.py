"""消息客户端配置（Kiwi 2675）：地址池校验、通道取值、数值预算。

为什么这层要测：配置错在构造期就该拒——放到第一次发布才炸，故障现场会变成「消息发不出去」，
而真实原因是「地址带了路径」拼出了 `/msg/msg/publish`：

① 地址允许带路径 / 查询串 → 拼串后端点重复，服务端 404，排障只看得到「路由不存在」；
② 协议允许非 http(s) → httpx 直到发送时才抛 `UnsupportedProtocol`；
③ 租户允许空 → `X-Tenant-ID` 为空，服务端按「无租户」拒绝，错误还看不出是配置；
④ 数值预算允许 0 / 负数 → 超时为 0 秒、改投次数 0 次，表现为「立刻就超时」「永不改投」；
⑤ 通道字符串没规整成枚举 → 与枚举比较恒不等，配置写了 `json` 却走了帧。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from dataclasses import replace

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.exceptions import ParamError
from bms_core.msgclient.messaging.config import MessagingConfig, TransportChannel
from bms_core.msgclient.retry import RetryPolicy, SystemClock, SystemJitter
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2675)


def _endpoints(*items: str) -> ConcurrentStableFrozenList[str]:
    """造地址池。"""
    return ConcurrentStableFrozenList(items)


def _config(
    *,
    endpoints: ConcurrentStableFrozenList[str] | None = None,
    tenant: str = "t1",
    channel: TransportChannel = TransportChannel.FRAME,
) -> MessagingConfig:
    """造最小合法配置。"""
    return MessagingConfig(
        endpoints=endpoints if endpoints is not None else _endpoints("http://msg:8000"),
        tenant=tenant,
        channel=channel,
    )


class TestChannel(UnitCase):
    """通道取值：枚举两值 + 字符串规整 + 非法拒绝。"""

    def test_values(self) -> None:
        assert (TransportChannel.FRAME, TransportChannel.JSON) == ("frame", "json")

    def test_string_values_are_normalized(self) -> None:
        assert _config(channel="json").channel is TransportChannel.JSON  # type: ignore[arg-type]
        assert _config(channel="frame").channel is TransportChannel.FRAME  # type: ignore[arg-type]

    def test_invalid_value_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            _config(channel="grpc")  # type: ignore[arg-type]


class TestEndpoints(UnitCase):
    """地址池形态：至少一个、http(s)、有主机、不带路径。"""

    def test_empty_pool_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            _config(endpoints=_endpoints())

    def test_missing_pool_uses_empty_default(self) -> None:
        with pytest.raises(ParamError):
            MessagingConfig(tenant="t1")

    def test_bad_scheme_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            _config(endpoints=_endpoints("msg:8000"))

    def test_missing_host_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            _config(endpoints=_endpoints("http://"))

    def test_path_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            _config(endpoints=_endpoints("http://msg:8000/msg"))

    def test_query_and_fragment_are_rejected(self) -> None:
        for endpoint in ("http://msg:8000?a=1", "http://msg:8000#frag"):
            with pytest.raises(ParamError):
                _config(endpoints=_endpoints(endpoint))

    def test_root_path_is_allowed(self) -> None:
        # 根路径等于不带路径：配置里写 `http://msg:8000/` 是常见写法，不该被判错。
        assert _config(endpoints=_endpoints("http://msg:8000/")).endpoints == ["http://msg:8000/"]


class TestTenant(UnitCase):
    """租户必填（空串与纯空白都拒）。"""

    def test_empty_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            _config(tenant="")

    def test_whitespace_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            _config(tenant="   ")


class TestNumericBudgets(UnitCase):
    """数值预算逐项非正即拒。"""

    def test_non_positive_values_are_rejected(self) -> None:
        names = (
            "connect_timeout_ms",
            "request_timeout_ms",
            "refresh_min_interval_ms",
            "max_redirects",
            "idempotency_ttl_ms",
            "idempotency_capacity",
            "publish_concurrency",
        )
        for name in names:
            with pytest.raises(ParamError):
                replace(_config(), **{name: 0})


class TestDefaults(UnitCase):
    """缺省值：最小入参即可用，重试 / 时钟 / 抖动都是真实现。"""

    def test_defaults_are_usable(self) -> None:
        config = _config()

        assert config.channel is TransportChannel.FRAME
        assert (config.connect_timeout_ms, config.request_timeout_ms) == (3_000, 10_000)
        assert (config.max_redirects, config.publish_concurrency) == (3, 8)
        assert config.retry_ambiguous is False
        assert isinstance(config.retry, RetryPolicy)
        assert isinstance(config.clock, SystemClock)
        assert isinstance(config.jitter, SystemJitter)
        assert config.headers_provider is None
        assert config.auth_provider is None

    def test_multiple_endpoints_are_kept_in_order(self) -> None:
        config = _config(endpoints=_endpoints("http://msg-a:8000", "http://msg-b:8000"))

        assert list(config.endpoints) == ["http://msg-a:8000", "http://msg-b:8000"]
