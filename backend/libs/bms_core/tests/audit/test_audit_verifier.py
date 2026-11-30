"""审计链校验可确定分支（Kiwi 3006）。

为什么钉住：链校验是「审计是否被篡改」的判定器，只要有一处口径漂移（字段集合 / 规范化 / 跨月衔接）
就会出现假完整或假断裂。本文件覆盖**当前数据前提可确定**的分支：台账无月份 → 零记录通过、
指定月份过滤、链尾取数（空台账）；断裂定位 / 跨月衔接 / 归档尾需要真实月度分片表，
而分片表由写入时动态建表（属结构变更初始化通道），故该三块已登记覆盖率待补清单，不写用例。

口径：共享平台库真会话（不建表、不删数据），只读台账与既有分片表。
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
    """链校验：台账为空时的可确定结论。"""

    async def setup_layer(self) -> None:
        """建校验器（共享平台库真会话 + SHA256 链）。"""
        await super().setup_layer()
        self.verifier = AuditChainVerifier(self.db, Sha256HashChain())

    async def test_empty_ledger_reports_valid_without_records(self) -> None:
        """台账没有任何月份：返回零记录完整结论（不误报断裂）。"""
        outcome = await self.verifier.verify(LOG_TYPE_OPERATION)

        assert outcome.valid is True
        assert list(outcome.checked_months) == []
        assert outcome.checked_records == 0

    async def test_months_filter_keeps_valid_when_nothing_registered(self) -> None:
        """指定月份但台账无该月：仍为零记录完整结论（按交集过滤）。"""
        outcome = await self.verifier.verify(LOG_TYPE_LOGIN, months=ConcurrentStableList(["202611", "202612"]))

        assert outcome.valid is True
        assert outcome.checked_records == 0

    async def test_tails_before_is_empty_without_shards(self) -> None:
        """链尾取数：台账为空时返回空映射（不臆造 GENESIS 之外的链尾）。"""
        tails = await self.verifier._tails_before(LOG_TYPE_OPERATION, "202611")

        assert list(tails.items()) == []
