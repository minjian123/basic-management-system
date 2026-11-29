"""流程状态存储（Kiwi 2792）：键形 / 进程内实现 / Redis 实现（含降级）/ 占位实现 / 依赖注入。

为什么钉住：SSO 流程状态（state + nonce + PKCE verifier）是一次性凭据，读取语义必须是「取出即删」——
改成读后不删就等于 state 可重放（CSRF 防护失效）；Redis 异常若不按未命中处理，回调会 500 而不是
「校验失败」；键形漏掉租户段会让两个租户的 state 互相覆盖。Redis 侧走进程内假客户端（fakeredis），
不连真实 Redis、不替换引擎 / 会话。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import fakeredis.aioredis
import pytest

import bms_core.idp.state as state_package
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.idp.state import base as state_base
from bms_core.idp.state.base import (
    DEFAULT_IDP_STATE_TTL,
    IDP_STATE_DEFAULT_NAMESPACE,
    BaseIdpStateStore,
    IdpFlowState,
    build_idp_state_key,
    get_idp_state_store,
)
from bms_core.idp.state.memory import MemoryIdpStateStore
from bms_core.idp.state.null import NullIdpStateStore
from bms_core.idp.state.redis import RedisIdpStateStore, _load
from bms_core.testing.case import UnitCase
from tests_support.redis import install_fake_redis_client

pytestmark = pytest.mark.kiwi_id(2792)


def _payload(tenant: str = "1001") -> ConcurrentStableDict[str, object]:
    """拼一份流程状态载荷（字段与 IdpFlowState 对应）。"""
    return ConcurrentStableDict(
        {
            "tenant_code": "demo",
            "tenant_id": tenant,
            "idp_key": "idp-oidc",
            "nonce": "n-1",
            "code_verifier": "v-1",
            "redirect_uri": "https://bms.example.com/callback",
            "created_at": "2026-11-29T00:00:00Z",
        }
    )


class _RawRedis:
    """最小 Redis 客户端替身：按调用返回预设原始值（覆盖非字符串 / 异常两条读取分支）。"""

    def __init__(self, value: object = None, *, error: Exception | None = None) -> None:
        self._value = value
        self._error = error
        self.closed = False

    async def getdel(self, key: str) -> object:
        """返回预设原始值或抛预设异常。"""
        del key
        if self._error is not None:
            raise self._error
        return self._value

    async def aclose(self) -> None:
        """记录关闭调用。"""
        self.closed = True


class _BadCloseRedis(_RawRedis):
    """关闭即失败的客户端替身（验证关闭失败只记日志、不把异常抛给调用方）。"""

    async def aclose(self) -> None:
        """关闭失败。"""
        raise RuntimeError("关闭失败")


class TestKeyAndPayload(UnitCase):
    """键形与载荷契约。"""

    def test_key_includes_tenant_and_namespace(self) -> None:
        """键形为 前缀:租户:命名空间:state；无租户落 global 域。"""
        assert build_idp_state_key("st-1", tenant="1001") == "bms:1001:idpstate:st-1"
        assert build_idp_state_key("st-1") == "bms:global:idpstate:st-1"
        assert build_idp_state_key("code-1", tenant="1001", namespace="oidccode") == "bms:1001:oidccode:code-1"

    def test_defaults_are_five_minutes(self) -> None:
        """默认 TTL 5 分钟、默认命名空间 idpstate（与 SSO state 有效期口径一致）。"""
        assert DEFAULT_IDP_STATE_TTL == 300
        assert IDP_STATE_DEFAULT_NAMESPACE == "idpstate"
        assert BaseIdpStateStore.plugin_key == "idp_state_store"

    def test_flow_state_defaults(self) -> None:
        """载荷各字段缺省空串（回调按缺省即视为未携带，不静默当合法）。"""
        state = IdpFlowState()

        assert (state.tenant_code, state.tenant_id, state.idp_key) == ("", "", "")
        assert (state.nonce, state.code_verifier, state.redirect_uri, state.created_at) == ("", "", "", "")

    def test_package_documents_store_family(self) -> None:
        """子包入口声明三类实现（导入即覆盖）。"""
        doc = state_package.__doc__ or ""

        assert "流程状态存储" in doc and "memory" in doc and "redis" in doc and "null" in doc


class TestMemoryStore(UnitCase):
    """进程内实现：一次性消费 / 过期 / 覆盖 / 删除。"""

    async def test_save_then_consume_is_one_shot(self) -> None:
        """写入后可消费一次，第二次消费未命中（取出即删）。"""
        store = MemoryIdpStateStore()
        await store.save("st-1", _payload(), tenant="1001")

        first = await store.consume("st-1", tenant="1001")
        second = await store.consume("st-1", tenant="1001")

        assert first is not None
        assert dict(first) == dict(_payload())
        assert second is None

    async def test_save_overwrites_same_state(self) -> None:
        """同 state 覆盖写（重试授权流程时不应残留旧 nonce）。"""
        store = MemoryIdpStateStore()
        await store.save("st-1", ConcurrentStableDict({"idp_key": "old"}))
        await store.save("st-1", ConcurrentStableDict({"idp_key": "new"}))

        consumed = await store.consume("st-1")

        assert consumed is not None
        assert consumed.get("idp_key") == "new"

    async def test_expired_state_is_not_returned(self) -> None:
        """过期（TTL 已过）按未命中处理（回调走校验失败，不放行）。"""
        store = MemoryIdpStateStore()
        await store.save("st-1", _payload(), ttl=-1)

        assert await store.consume("st-1") is None

    async def test_tenant_and_namespace_isolate_entries(self) -> None:
        """租户 / 命名空间不同互不可见（state 串用即 CSRF 缺口）。"""
        store = MemoryIdpStateStore()
        await store.save("st-1", ConcurrentStableDict({"idp_key": "a"}), tenant="1001")
        await store.save("st-1", ConcurrentStableDict({"idp_key": "b"}), tenant="1002")
        await store.save("st-1", ConcurrentStableDict({"idp_key": "c"}), tenant="1001", namespace="oidccode")

        a = cast("Any", await store.consume("st-1", tenant="1001"))
        b = cast("Any", await store.consume("st-1", tenant="1002"))
        c = cast("Any", await store.consume("st-1", tenant="1001", namespace="oidccode"))
        assert (a.get("idp_key"), b.get("idp_key"), c.get("idp_key")) == ("a", "b", "c")

    async def test_delete_is_idempotent_and_clear_empties(self) -> None:
        """删除幂等（不存在不报错）；clear 清空全部（测试 / 调试用）。"""
        store = MemoryIdpStateStore()
        await store.delete("missing")
        await store.save("st-1", _payload())
        await store.delete("st-1")
        assert await store.consume("st-1") is None

        await store.save("st-2", _payload())
        store.clear()

        assert await store.consume("st-2") is None


class TestRedisStore(UnitCase):
    """Redis 实现：一次性消费 / 过期语义 / 降级 / 脏值 / 关闭。"""

    def _store(self, *, decode: bool = True) -> tuple[RedisIdpStateStore, Any]:
        """构造带进程内假客户端的存储。"""
        client = fakeredis.aioredis.FakeRedis(decode_responses=decode)
        return RedisIdpStateStore(client=cast("Any", client)), client

    async def test_consume_is_one_shot_and_json_encoded(self) -> None:
        """值以 JSON 写入，消费一次后键被删除（GETDEL 语义）。"""
        store, client = self._store()

        await store.save("st-1", _payload(), tenant="1001", ttl=60)
        raw = await client.get("bms:1001:idpstate:st-1")
        consumed = await store.consume("st-1", tenant="1001")
        again = await store.consume("st-1", tenant="1001")

        assert isinstance(raw, str) and "tenant_code" in raw
        assert consumed is not None and consumed.get("nonce") == "n-1"
        assert again is None

    async def test_zero_ttl_skips_expiry(self) -> None:
        """ttl 非正数时不设过期，写入仍成功。"""
        store, client = self._store()

        await store.save("st-1", _payload(), ttl=0)

        assert await client.get("bms:global:idpstate:st-1") is not None

    async def test_delete_is_idempotent(self) -> None:
        """删除幂等。"""
        store, client = self._store()
        await store.save("st-1", _payload())

        await store.delete("st-1")
        await store.delete("st-1")

        assert await client.get("bms:global:idpstate:st-1") is None

    async def test_bytes_value_is_decoded(self) -> None:
        """字节值按 UTF-8 解码（未开 decode_responses 的客户端形态）。"""
        store, _client = self._store(decode=False)
        await store.save("st-1", _payload())

        consumed = await store.consume("st-1")

        assert consumed is not None and consumed.get("idp_key") == "idp-oidc"

    async def test_client_error_degrades_to_miss(self) -> None:
        """Redis 异常按未命中处理（回调走校验失败，而不是 500）。"""
        store = RedisIdpStateStore(client=cast("Any", _RawRedis(error=RuntimeError("连接断了"))))

        assert await store.consume("st-1") is None

    async def test_non_string_raw_value_is_miss(self) -> None:
        """原始值既非字节也非字符串即未命中。"""
        store = RedisIdpStateStore(client=cast("Any", _RawRedis(5)))

        assert await store.consume("st-1") is None

    def test_dirty_and_non_object_values_are_miss(self) -> None:
        """非 JSON / 非对象 JSON / 空值一律按未命中（不让脏值变成异常）。"""
        assert _load(b"{not-json") is None
        assert _load("[1,2]") is None
        assert _load(None) is None

    async def test_lazy_client_uses_shared_fake(self) -> None:
        """不给 client 时懒建共享客户端（进程级假客户端承载，覆盖懒建分支）。"""
        with install_fake_redis_client():
            store = RedisIdpStateStore()

            await store.save("st-1", _payload())
            consumed = await store.consume("st-1")

        assert consumed is not None

    async def test_aclose_releases_client(self) -> None:
        """关闭后客户端置空；无客户端时关闭是空操作；关闭失败只记日志。"""
        store, _client = self._store()
        await store.aclose()

        assert cast("Any", store)._client is None
        await store.aclose()

        bad = RedisIdpStateStore(client=cast("Any", _BadCloseRedis()))
        await bad.aclose()

        assert cast("Any", bad)._client is None


class TestNullStoreAndProvider(UnitCase):
    """占位实现与依赖注入提供者。"""

    async def test_null_store_never_hits(self) -> None:
        """占位实现写入 / 删除空操作，消费恒未命中（未接 Redis 即不可用）。"""
        store = NullIdpStateStore()
        await store.save("st-1", _payload())

        assert await store.consume("st-1") is None
        await store.delete("st-1")
        assert await store.consume("st-1") is None

    def test_provider_resolves_with_contract_version(self) -> None:
        """提供者按配置解析并校验契约版本。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableDict[str, object] = ConcurrentStableDict()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.set("args", (plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(state_base, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_idp_state_store(cast("Any", request)) is cast("Any", sentinel)
        assert calls.get("args") == (
            "idp_state_store",
            settings.idp_state_store.provider,
            BaseIdpStateStore.contract_version,
        )
