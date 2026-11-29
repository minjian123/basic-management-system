"""幂等存储契约与键口径（Kiwi 2828）：键规范 / TTL / 释放缺省 / 提供者。

为什么钉住：幂等键是「同一请求重复提交只生效一次」的唯一凭据。键必须带租户位——否则 A 租户的
订单号与 B 租户撞成同一键，重复提交会被判成「已处理」而**静默丢弃一方**；TTL 必须够长（24 小时），
否则窗口外的重试会二次执行（收付款场景即重复扣款）。`release` 的缺省空实现是给
「首次请求内部失败」留的回退口：不实现它也不能影响既有实现编译。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.idempotency import base as idempotency_base
from bms_core.idempotency.base import (
    DEFAULT_IDEMPOTENCY_TTL,
    GLOBAL_IDEM_SCOPE,
    IDEM_KEY_PREFIX,
    IDEMPOTENCY_HEADER,
    IDEMPOTENCY_PAYLOAD_TYPE,
    IdempotencyStore,
    build_idempotency_key,
    get_idempotency_store,
)
from bms_core.idempotency.null import NullIdempotencyStore
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2828)


class TestKeyRules(UnitCase):
    """键口径与常量。"""

    async def test_global_and_tenant_keys(self) -> None:
        """无租户位落 `global`，有租户位原样落。"""
        assert build_idempotency_key(key="order-1") == "bms:global:idem:order-1"
        assert build_idempotency_key(key="order-1", tenant="t1") == "bms:t1:idem:order-1"

    async def test_constants_and_payload_type(self) -> None:
        """请求头 / TTL / 前缀 / 全局位 / 载荷类型别名就位。"""
        assert IDEMPOTENCY_HEADER == "Idempotency-Key"
        assert DEFAULT_IDEMPOTENCY_TTL == 86400
        assert (IDEM_KEY_PREFIX, GLOBAL_IDEM_SCOPE) == ("bms", "global")
        assert dict[str, object] == IDEMPOTENCY_PAYLOAD_TYPE

    async def test_contract_defaults(self) -> None:
        """契约键名与实现名缺省就位。"""
        assert (IdempotencyStore.key, IdempotencyStore.plugin_key) == ("idempotency", "idempotency")
        assert IdempotencyStore.plugin_name == "null"


class TestReleaseDefault(UnitCase):
    """释放的缺省实现。"""

    async def test_release_default_is_noop(self) -> None:
        """未覆写 `release` 的实现调用它不报错（保持契约兼容）。"""
        store = NullIdempotencyStore()

        await store.release("bms:global:idem:x")


class TestProvider(UnitCase):
    """依赖注入提供者。"""

    async def test_resolves_by_configured_provider(self) -> None:
        """解析参数含能力域键、配置实现名与契约版本。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableDict[str, object] = ConcurrentStableDict()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.set("args", (plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(idempotency_base, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_idempotency_store(cast("Any", request)) is sentinel
        assert calls.get("args") == (
            "idempotency",
            settings.idempotency.provider,
            IdempotencyStore.contract_version,
        )
