"""SHA256 审计哈希链（Kiwi 3005）。

为什么钉住：链校验依赖「写入算一次、校验再算一次」得到同字节结果，三处错了会让链假断裂或假完整：
① 规范化必须键排序且紧凑（字典序不同即不同哈希）；
② 中文直出（`\\uXXXX` 转义会让同一内容在不同入口算出不同哈希）；
③ 空前序按链头处理（首月首条不因空串与零串差异误判断裂）。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.audit.hashchain import GENESIS_HASH, HashChainEntry
from bms_core.audit.sha256 import Sha256HashChain, canonical_json
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3005)


def _record(**values: object) -> ConcurrentStableDict[str, object]:
    """构造规范化记录内容。

    Args:
        **values: 字段与取值。

    Returns:
        ConcurrentStableDict[str, object]: 记录内容。
    """
    return ConcurrentStableDict(values)


def _entry(prev_hash: str, record: ConcurrentStableDict[str, object], chain: Sha256HashChain) -> HashChainEntry:
    """构造一条自洽的链上记录。

    Args:
        prev_hash: 前序哈希。
        record: 记录内容。
        chain: 计算实现。

    Returns:
        HashChainEntry: 链上记录。
    """
    return HashChainEntry(
        prev_hash=prev_hash,
        record=ConcurrentStableFrozenDict(record),
        record_hash=chain.compute(prev_hash, record),
    )


class TestCanonicalJson(UnitCase):
    """规范化 JSON：键排序、紧凑分隔符、中文直出。"""

    def test_keys_are_sorted_and_compact(self) -> None:
        """键排序 + 无空格分隔（同值同字节）。"""
        first = canonical_json(_record(zeta=1, alpha="x"))
        second = canonical_json(_record(alpha="x", zeta=1))

        assert first == second
        assert first == '{"alpha":"x","zeta":1}'

    def test_chinese_is_not_escaped(self) -> None:
        """中文直出（不转义）。"""
        assert canonical_json(_record(name="张三")) == '{"name":"张三"}'


class TestCompute(UnitCase):
    """单条哈希计算：空前序按链头。"""

    def test_hash_is_hex_and_stable(self) -> None:
        """64 位小写 hex，且同输入同结果。"""
        chain = Sha256HashChain()
        record = _record(id="1", field="name")

        first = chain.compute(GENESIS_HASH, record)

        assert len(first) == 64
        assert first == chain.compute(GENESIS_HASH, record)
        assert first != chain.compute("f" * 64, record)

    def test_empty_prev_uses_genesis(self) -> None:
        """空串前序等价链头（首月首条不因空串差异误判）。"""
        chain = Sha256HashChain()
        record = _record(id="1")

        assert chain.compute("", record) == chain.compute(GENESIS_HASH, record)


class TestVerify(UnitCase):
    """逐条校验：完整、前序不符、记录哈希不符。"""

    def test_valid_chain(self) -> None:
        """自洽链条校验通过。"""
        chain = Sha256HashChain()
        first = _entry(GENESIS_HASH, _record(id="1"), chain)
        second = _entry(first.record_hash, _record(id="2"), chain)

        result = chain.verify(ConcurrentStableList([first, second]))

        assert result.valid is True
        assert result.broken_index is None

    def test_prev_hash_mismatch_is_broken(self) -> None:
        """前序哈希与上一条不符即在第 2 条断裂（索引从 0 起）。"""
        chain = Sha256HashChain()
        first = _entry(GENESIS_HASH, _record(id="1"), chain)
        broken = HashChainEntry(
            prev_hash="f" * 64,
            record=ConcurrentStableFrozenDict(_record(id="2")),
            record_hash=chain.compute("f" * 64, _record(id="2")),
        )

        result = chain.verify(ConcurrentStableList([first, broken]))

        assert result.valid is False
        assert result.broken_index == 1

    def test_record_hash_mismatch_is_broken(self) -> None:
        """记录哈希与重算结果不符即断裂。"""
        chain = Sha256HashChain()
        tampered = HashChainEntry(
            prev_hash=GENESIS_HASH,
            record=ConcurrentStableFrozenDict(_record(id="1")),
            record_hash="0" * 64,
        )

        result = chain.verify(ConcurrentStableList([tampered]))

        assert result.valid is False
        assert result.broken_index == 0
