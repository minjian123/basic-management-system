"""占位幂等存储（Kiwi 2829）：恒定首次、不缓存结果。

为什么钉住：占位实现必须**恒定返回首次**——它表示「本部署没有幂等去重能力」，重复请求会照常执行业务。
反过来它也不能假装有缓存（`load` 恒空、`save` 空操作）：若它记住了结果却不真的去重，就会出现
「第二次请求拿到一份凭空的首次响应」这种更难查的错误。缺能力就明确缺，不留半套。
"""

from __future__ import annotations

import pytest

from bms_core.idempotency.null import NullIdempotencyStore
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2829)


class TestNullStore(UnitCase):
    """占位实现的行为面。"""

    async def test_begin_always_first(self) -> None:
        """同一键连续占用都返回真（占位不去重）。"""
        store = NullIdempotencyStore()

        assert await store.begin("bms:global:idem:x") is True
        assert await store.begin("bms:global:idem:x") is True

    async def test_payload_is_never_cached(self) -> None:
        """写入后读取仍为空（占位不缓存首次结果）。"""
        store = NullIdempotencyStore()

        await store.save("bms:global:idem:x", {"ok": True})

        assert await store.load("bms:global:idem:x") is None

    async def test_placeholder_metadata(self) -> None:
        """占位标记与实现名就位。"""
        store = NullIdempotencyStore()

        assert store.placeholder is True
        assert store.plugin_name == "null"
