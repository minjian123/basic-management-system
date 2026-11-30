"""消费幂等存储（Kiwi 2941）。

为什么钉住：`mark` 是「至少一次投递」收敛成「效果一次」的唯一闸门——首次返回 `True` 才执行副作用，
重复返回 `False` 必须跳过。它先在事务内查、未命中才登记（**flush 不提交**，事务边界归调用方），
因此登记与业务副作用同事务，回滚时一并撤销（回滚语义由调用方会话承担，本文件不代替调用方提交）。
唯一约束 `(consumer, event_id)` 是并发穿透的最后兜底，消费者维度必须参与，不能只用 event_id。
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from bms_core.outbox.consumed import ProcessedEventStore
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(2941)


class _ConsumedCase(DbCase):
    """公共前置：共享租户库 + 命名空间内的消费者与事件标识。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """生成本用例命名空间内的标识（前缀 + 一次性后缀，重复执行也不撞上一轮）。"""
        await super().setup_layer()
        suffix = uuid4().hex[:8]
        self.consumer = self.ns.code(f"c{suffix}")
        self.event_id = self.ns.code(f"e{suffix}")
        self.store = ProcessedEventStore(self.db)


class TestMark(_ConsumedCase):
    """首次占位与重复跳过。"""

    async def test_first_mark_returns_true_and_repeat_returns_false(self) -> None:
        """同一消费者同一事件：首次 True，重复 False（跳过副作用）。"""
        assert await self.store.mark(consumer=self.consumer, event_id=self.event_id, event_type="order.paid") is True
        assert await self.store.mark(consumer=self.consumer, event_id=self.event_id) is False

    async def test_other_consumer_marks_same_event_independently(self) -> None:
        """唯一约束按 (消费者, 事件) —— 另一个消费者仍算首次。"""
        assert await self.store.mark(consumer=self.consumer, event_id=self.event_id) is True

        assert await self.store.mark(consumer=self.ns.code(f"c{uuid4().hex[:8]}"), event_id=self.event_id) is True
