"""消息平台实例来源（Kiwi 2673）：配置三级取址、快照缓存与版本递增、映射表回落。

为什么这层要测：它把「bms 配置」翻译成「实例快照」，翻译错的表现是「本地能起、容器里打不通」：

① 三级取址次序反了 → 本机裸跑配的 `endpoints` 覆盖被模板派生盖掉，请求发到不存在的服务名；
② 模板缺 `{service}` 占位 / 派生结果不是 http(s) 悄悄放过 → 运行时每次调用都建连失败；
③ 地址变化不递增 `revision` → 选择器不清理旧 origin，已下线实例的状态与在途计数永久残留；
④ TTL 缓存把「过期地址」当成新地址 → 换实例后要等缓存过期才生效；
⑤ 映射表只认精确键 → 未显式配置的服务全部解析失败。

实现取向：配置用**独立 `Settings` 实例**构造（不碰装配态、不改全局 settings），时钟注入虚拟时钟，
「同一来源键换了地址表」用模块函数替身按顺序给出——因此版本递增与 TTL 都能精确摆位。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import pytest

import bms_core.msgclient.adapter.instances as adapter_module
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import ServiceClientSettings, Settings
from bms_core.core.exceptions import ConfigError
from bms_core.msgclient.adapter.instances import (
    MSG_ENDPOINT_KEY,
    ServiceCatalogInstanceProvider,
    _addresses_of,
    _base_url_template,
    msg_instance_addresses,
)
from bms_core.msgclient.instances import InstanceSnapshot, InstanceUnavailable
from bms_core.servicecall.base import DEFAULT_BASE_URL_TEMPLATE, SERVICE_CLIENT_OPTION_BASE_URL
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2673)

_MSG_A = "http://msg-a:8000"
_MSG_B = "http://msg-b:8000"


def _settings(
    *,
    instances: ConcurrentStableDict[str, ConcurrentStableList[str]] | None = None,
    endpoints: ConcurrentStableDict[str, str] | None = None,
    options: ConcurrentStableDict[str, object] | None = None,
) -> Settings:
    """构造独立配置实例（不读装配态、不改全局 settings）。"""
    client = ServiceClientSettings(
        instances=instances if instances is not None else ConcurrentStableDict(),
        endpoints=endpoints if endpoints is not None else ConcurrentStableDict(),
        options=options if options is not None else ConcurrentStableDict(),
    )
    return Settings(service_client=client)


def _instances(**pairs: list[str]) -> ConcurrentStableDict[str, ConcurrentStableList[str]]:
    """按「来源键 → 地址列表」构造多实例表。"""
    return ConcurrentStableDict((key, ConcurrentStableList(value)) for key, value in pairs.items())


def _endpoints(**pairs: str) -> ConcurrentStableDict[str, str]:
    """按「来源键 → 基址」构造端点覆盖表。"""
    return ConcurrentStableDict(pairs)


class _Clock:
    """虚拟时钟（毫秒）。"""

    def __init__(self, now_ms: int = 0) -> None:
        self.current = now_ms

    def now_ms(self) -> int:
        return self.current

    async def sleep_ms(self, ms: int) -> None:
        self.current += ms

    def advance(self, ms: int) -> None:
        self.current += ms


class _Addresses:
    """按顺序给出地址表（模拟「同一来源键重新解析后地址变了」）。"""

    def __init__(self, *batches: list[str]) -> None:
        self.batches: ConcurrentStableList[ConcurrentStableFrozenList[str]] = ConcurrentStableList(
            ConcurrentStableFrozenList(batch) for batch in batches
        )
        self.calls = 0

    def __call__(self, settings: Settings, source_key: str) -> ConcurrentStableFrozenList[str]:
        del settings, source_key
        index = min(self.calls, len(self.batches) - 1)
        self.calls += 1
        return self.batches[index]


class TestBaseUrlTemplate(UnitCase):
    """基址模板：配置优先、缺省回落 Compose DNS。"""

    def test_configured_option_wins(self) -> None:
        settings = _settings(options=ConcurrentStableDict({SERVICE_CLIENT_OPTION_BASE_URL: "http://{service}:9000"}))

        assert _base_url_template(settings) == "http://{service}:9000"

    def test_default_template_when_absent(self) -> None:
        assert _base_url_template(_settings()) == DEFAULT_BASE_URL_TEMPLATE


class TestAddresses(UnitCase):
    """三级取址：instances → endpoints → 模板派生。"""

    def test_instances_take_precedence(self) -> None:
        settings = _settings(
            instances=_instances(msg=[_MSG_A, _MSG_B]),
            endpoints=_endpoints(msg="http://ignored:8000"),
        )

        assert list(_addresses_of(settings, MSG_ENDPOINT_KEY)) == [_MSG_A, _MSG_B]

    def test_endpoints_used_when_instances_absent(self) -> None:
        settings = _settings(endpoints=_endpoints(msg=f"{_MSG_A}/"))

        # 端点覆盖按单地址处理，尾斜线在归一阶段去掉。
        assert list(_addresses_of(settings, MSG_ENDPOINT_KEY)) == [_MSG_A]

    def test_template_derives_from_service_key(self) -> None:
        settings = _settings(options=ConcurrentStableDict({SERVICE_CLIENT_OPTION_BASE_URL: "http://{service}:8000/"}))

        assert list(_addresses_of(settings, MSG_ENDPOINT_KEY)) == ["http://msg:8000"]

    def test_template_without_placeholder_is_config_error(self) -> None:
        settings = _settings(options=ConcurrentStableDict({SERVICE_CLIENT_OPTION_BASE_URL: "http://fixed:8000"}))

        with pytest.raises(ConfigError):
            _addresses_of(settings, MSG_ENDPOINT_KEY)

    def test_non_http_derived_address_is_config_error(self) -> None:
        settings = _settings(options=ConcurrentStableDict({SERVICE_CLIENT_OPTION_BASE_URL: "{service}:8000"}))

        with pytest.raises(ConfigError):
            _addresses_of(settings, MSG_ENDPOINT_KEY)

    def test_public_entry_matches_msg_source_key(self) -> None:
        settings = _settings(instances=_instances(msg=[_MSG_A]))

        assert list(msg_instance_addresses(settings)) == list(_addresses_of(settings, MSG_ENDPOINT_KEY))
        assert MSG_ENDPOINT_KEY == "msg"


class TestProviderMapping(UnitCase):
    """来源键映射：精确命中 → 通配 → 缺省。"""

    def test_mapping_hit_uses_its_source_key(self) -> None:
        settings = _settings(instances=_instances(other=[_MSG_B]))
        provider = ServiceCatalogInstanceProvider(
            settings=settings,
            mapping=ConcurrentStableDict({"svc": "other"}),
            clock=_Clock(),
        )

        snapshot = provider.resolve("svc")

        assert snapshot.pool_key == "other"
        assert list(snapshot.addresses) == [_MSG_B]

    def test_wildcard_mapping_is_used(self) -> None:
        settings = _settings(instances=_instances(msg=[_MSG_A]))
        provider = ServiceCatalogInstanceProvider(settings=settings, clock=_Clock())

        assert provider.resolve("any-service").pool_key == MSG_ENDPOINT_KEY

    def test_default_source_key_is_used_when_mapping_is_empty(self) -> None:
        settings = _settings(instances=_instances(msg=[_MSG_A]))
        provider = ServiceCatalogInstanceProvider(
            settings=settings,
            mapping=ConcurrentStableDict(),
            default_source_key=MSG_ENDPOINT_KEY,
            clock=_Clock(),
        )

        assert list(provider.resolve("svc").addresses) == [_MSG_A]


class TestProviderCache(UnitCase):
    """TTL 缓存与版本递增。"""

    def test_within_ttl_returns_cached_snapshot(self) -> None:
        settings = _settings(instances=_instances(msg=[_MSG_A]))
        clock = _Clock()
        provider = ServiceCatalogInstanceProvider(settings=settings, clock=clock, ttl_ms=1000)

        first = provider.resolve("svc")
        clock.advance(999)
        second = provider.resolve("svc")

        # TTL 内直接给同一个快照对象：不重复解析、版本不动。
        assert second is first

    def test_expired_snapshot_is_re_resolved(self) -> None:
        settings = _settings(instances=_instances(msg=[_MSG_A]))
        clock = _Clock()
        provider = ServiceCatalogInstanceProvider(settings=settings, clock=clock, ttl_ms=1000)
        first = provider.resolve("svc")

        clock.advance(1000)
        second = provider.resolve("svc")

        assert second is not first
        assert second.fetched_at_ms == 1000
        # 地址没变 → 版本不递增（选择器不需要清理状态）。
        assert second.revision == first.revision

    def test_zero_ttl_always_re_resolves(self) -> None:
        settings = _settings(instances=_instances(msg=[_MSG_A]))
        provider = ServiceCatalogInstanceProvider(settings=settings, clock=_Clock(), ttl_ms=0)

        assert provider.resolve("svc") is not provider.resolve("svc")

    def test_address_change_increments_revision(self) -> None:
        addresses = _Addresses([_MSG_A], [_MSG_A, _MSG_B])
        self.monkeypatch.setattr(adapter_module, "_addresses_of", addresses)
        provider = ServiceCatalogInstanceProvider(settings=_settings(), clock=_Clock(), ttl_ms=0)

        first = provider.resolve("svc")
        second = provider.resolve("svc")

        assert (first.revision, second.revision) == (1, 2)
        assert list(second.addresses) == [_MSG_A, _MSG_B]

    def test_empty_addresses_raise_unavailable(self) -> None:
        self.monkeypatch.setattr(adapter_module, "_addresses_of", _Addresses([]))
        provider = ServiceCatalogInstanceProvider(settings=_settings(), clock=_Clock(), ttl_ms=0)

        with pytest.raises(InstanceUnavailable) as caught:
            provider.resolve("svc")

        assert caught.value.reason == "empty_snapshot"
        assert caught.value.pool_key == MSG_ENDPOINT_KEY

    def test_snapshot_shape(self) -> None:
        settings = _settings(instances=_instances(msg=[_MSG_A]))
        provider = ServiceCatalogInstanceProvider(settings=settings, clock=_Clock(now_ms=7), ttl_ms=0)

        snapshot: InstanceSnapshot = provider.resolve("svc")

        assert (snapshot.pool_key, snapshot.revision, snapshot.fetched_at_ms, snapshot.stale) == (
            MSG_ENDPOINT_KEY,
            1,
            7,
            False,
        )
