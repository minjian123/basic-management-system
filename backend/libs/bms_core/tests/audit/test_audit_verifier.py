"""审计链校验可确定分支（Kiwi 3006）。

为什么钉住：链校验是「审计是否被篡改」的判定器，只要有一处口径漂移（字段集合 / 规范化 / 跨月衔接）
就会出现假完整或假断裂。本文件覆盖**当前数据前提可确定**的分支：按台账全部活跃月份校验并通过、
指定月份与台账取交集、链尾取数；断裂定位 / 跨月衔接 / 归档尾需要真实月度分片表，
而分片表由写入时动态建表（属结构变更初始化通道），故该三块已登记覆盖率待补清单，不写用例。

口径：共享平台库真会话（不建表、不删数据），只读台账与既有分片表。**台账月份不是空集**——
初始化通道已预建「当月 + 次月」分片（2026-12-02 起），断言必须与台账实际月份对齐，
不得再假设「台账没有任何月份」（B6 全仓并行档实测的过期前提）。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.audit.hashchain import GENESIS_HASH
from bms_core.audit.sha256 import Sha256HashChain
from bms_core.audit.shards import LOG_TYPE_DATA_AUDIT, LOG_TYPE_LOGIN, LOG_TYPE_OPERATION
from bms_core.audit.verifier import LOG_TYPES, AuditChainVerifier, ChainVerifyOutcome
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(3006)


class TestChainVerifyOutcome(DbCase):
    """校验结果契约：默认值与断裂定位字段。"""

    def test_defaults(self) -> None:
        """完整结果：无断裂位置，记录数与月份如实回显。"""
        outcome = ChainVerifyOutcome(valid=True, checked_months=ConcurrentStableList(["202611"]), checked_records=3)

        assert outcome.broken_month is None
        assert outcome.broken_index is None
        assert outcome.broken_record_id is None

    def test_chain_constants(self) -> None:
        """可校验日志类型清单与链头常量。"""
        assert list(LOG_TYPES) == [LOG_TYPE_OPERATION, LOG_TYPE_LOGIN, LOG_TYPE_DATA_AUDIT]
        assert GENESIS_HASH == "0" * 64


class TestVerifier(DbCase):
    """链校验：按台账实际月份得出的可确定结论。"""

    async def setup_layer(self) -> None:
        """建校验器（共享平台库真会话 + SHA256 链）。"""
        await super().setup_layer()
        self.verifier = AuditChainVerifier(self.db, Sha256HashChain())

    async def test_verify_covers_all_ledger_months_without_breaking(self) -> None:
        """台账已预建分片：校验覆盖台账全部活跃月份，且结论为完整（不误报断裂）。"""
        ledger_months = await self.verifier._repo.active_months(LOG_TYPE_OPERATION)
        outcome = await self.verifier.verify(LOG_TYPE_OPERATION)

        assert outcome.valid is True
        assert outcome.broken_month is None
        assert list(outcome.checked_months) == list(ledger_months)
        assert len(outcome.checked_months) >= 1

    async def test_months_filter_is_intersected_with_ledger(self) -> None:
        """指定月份与台账取交集：不在台账的月份被忽略（不臆造分片、不误报断裂）。"""
        outcome = await self.verifier.verify(LOG_TYPE_LOGIN, months=ConcurrentStableList(["199901"]))

        assert outcome.valid is True
        assert list(outcome.checked_months) == []
        assert outcome.checked_records == 0

    async def test_tails_before_is_empty_without_shards(self) -> None:
        """链尾取数：目标月份之前没有更早分片时返回空映射（不臆造 GENESIS 之外的链尾）。"""
        tails = await self.verifier._tails_before(LOG_TYPE_OPERATION, "199901")

        assert list(tails.items()) == []
