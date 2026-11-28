"""审计哈希链（分条键、规范化计算、逐条校验、占位实现与提供者）。"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.audit import hashchain as hashchain_module
from bms_core.audit.base import FieldChange
from bms_core.audit.hashchain import (
    GENESIS_HASH,
    GLOBAL_CHAIN_TENANT,
    HASH_ALGORITHM,
    BaseHashChain,
    ChainVerifyResult,
    HashChainEntry,
    build_chain_key,
    get_hash_chain,
)
from bms_core.audit.null import NullAuditCapturer, NullHashChain
from bms_core.audit.sha256 import Sha256HashChain, canonical_json
from bms_core.collaboration.domain_scope import domain_of_table
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.config import PluginSelection, Settings
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2686)


def _entry(chain: Sha256HashChain, prev_hash: str, record: ConcurrentStableDict[str, object]) -> HashChainEntry:
    """按真链算法造一条链上记录。"""
    return HashChainEntry(
        prev_hash=prev_hash,
        record=ConcurrentStableFrozenDict(record),
        record_hash=chain.compute(prev_hash, record),
    )


class TestConstants(UnitCase):
    """链头约定与分条键。"""

    def test_constants(self) -> None:
        assert GENESIS_HASH == "0" * 64
        assert HASH_ALGORITHM == "sha256"
        assert GLOBAL_CHAIN_TENANT == "global"

    def test_chain_key(self) -> None:
        assert build_chain_key(service="platform", tenant="t-1") == "platform:t-1"
        assert build_chain_key(service="platform") == "platform:global"


class TestValues(UnitCase):
    """链上记录与校验结果值对象。"""

    def test_entry_fields(self) -> None:
        record: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict({"a": 1})
        entry = HashChainEntry(prev_hash=GENESIS_HASH, record=record, record_hash="h")

        assert (entry.prev_hash, entry.record_hash) == (GENESIS_HASH, "h")
        assert entry.record["a"] == 1

    def test_result_defaults(self) -> None:
        result = ChainVerifyResult(valid=True)

        assert result.valid is True
        assert result.broken_index is None


class TestCanonicalJson(UnitCase):
    """规范化：键排序 + 紧凑分隔符 + 非 ASCII 直出。"""

    def test_sorted_and_compact(self) -> None:
        assert canonical_json(ConcurrentStableDict({"b": 1, "a": 2})) == '{"a":2,"b":1}'

    def test_non_ascii_is_not_escaped(self) -> None:
        assert canonical_json(ConcurrentStableDict({"名": "值"})) == '{"名":"值"}'

    def test_insertion_order_does_not_matter(self) -> None:
        first: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        first.set("a", 1)
        first.set("b", 2)
        second: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        second.set("b", 2)
        second.set("a", 1)

        assert canonical_json(first) == canonical_json(second)

    def test_nested_collections_are_normalized(self) -> None:
        inner: ConcurrentStableDict[str, object] = ConcurrentStableDict({"z": 1, "a": 2})
        record: ConcurrentStableDict[str, object] = ConcurrentStableDict({"outer": inner})

        assert canonical_json(record) == '{"outer":{"a":2,"z":1}}'


class TestSha256Compute(UnitCase):
    """单条计算：链头处理、确定性、与前哈希相关。"""

    def test_empty_prev_uses_genesis(self) -> None:
        record: ConcurrentStableDict[str, object] = ConcurrentStableDict({"a": 1})
        expected = hashlib.sha256(f"{GENESIS_HASH}{canonical_json(record)}".encode()).hexdigest()

        assert Sha256HashChain().compute("", record) == expected
        assert Sha256HashChain().compute(GENESIS_HASH, record) == expected

    def test_same_input_same_hash(self) -> None:
        record: ConcurrentStableDict[str, object] = ConcurrentStableDict({"a": 1})
        chain = Sha256HashChain()

        assert chain.compute(GENESIS_HASH, record) == chain.compute(GENESIS_HASH, record)

    def test_prev_hash_changes_result(self) -> None:
        record: ConcurrentStableDict[str, object] = ConcurrentStableDict({"a": 1})
        chain = Sha256HashChain()

        assert chain.compute(GENESIS_HASH, record) != chain.compute("f" * 64, record)


class TestSha256Verify(UnitCase):
    """逐条校验与断裂定位。"""

    def test_empty_chain_is_valid(self) -> None:
        result = Sha256HashChain().verify(ConcurrentStableList())

        assert result.valid is True
        assert result.broken_index is None

    def test_single_entry_is_valid(self) -> None:
        chain = Sha256HashChain()
        entry = _entry(chain, GENESIS_HASH, ConcurrentStableDict({"a": 1}))

        assert chain.verify(ConcurrentStableList([entry])).valid is True

    def test_linked_entries_are_valid(self) -> None:
        chain = Sha256HashChain()
        first = _entry(chain, GENESIS_HASH, ConcurrentStableDict({"a": 1}))
        second = _entry(chain, first.record_hash, ConcurrentStableDict({"a": 2}))

        result = chain.verify(ConcurrentStableList([first, second]))

        assert result.valid is True
        assert result.broken_index is None

    def test_broken_prev_hash_is_located(self) -> None:
        chain = Sha256HashChain()
        first = _entry(chain, GENESIS_HASH, ConcurrentStableDict({"a": 1}))
        # 前哈希被改成别的值（记录哈希本身按该前哈希算是对的）：断裂在序号 1。
        second = _entry(chain, "f" * 64, ConcurrentStableDict({"a": 2}))

        result = chain.verify(ConcurrentStableList([first, second]))

        assert result.valid is False
        assert result.broken_index == 1

    def test_tampered_record_hash_is_located(self) -> None:
        chain = Sha256HashChain()
        record: ConcurrentStableDict[str, object] = ConcurrentStableDict({"a": 1})
        tampered = HashChainEntry(
            prev_hash=GENESIS_HASH,
            record=ConcurrentStableFrozenDict(record),
            record_hash="0" * 64,
        )

        result = chain.verify(ConcurrentStableList([tampered]))

        assert result.valid is False
        assert result.broken_index == 0


class TestNullImplementations(UnitCase):
    """两个占位实现（不外呼、不计算）。"""

    def test_null_chain_computes_fixed_hash(self) -> None:
        chain = NullHashChain()

        assert chain.compute(GENESIS_HASH, ConcurrentStableDict({"a": 1})) == "null-record-hash"
        assert chain.verify(ConcurrentStableList()).valid is True

    def test_null_capturer_never_audits(self) -> None:
        assert NullAuditCapturer().is_audited("sys_user") is False

    def test_null_capturer_returns_placeholder_event(self) -> None:
        event = NullAuditCapturer().capture(
            table="sys_user",
            model_id=1,
            changes=ConcurrentStableList([FieldChange(field="name")]),
            actor=2,
        )

        assert event.event_type == "audit.null"
        assert event.payload["table"] == "sys_user"
        # 占位事件的业务域与真实实现同口径（由表归属派生）。
        assert event.payload["domain_key"] == domain_of_table("sys_user") == "user"


class TestProvider(UnitCase):
    """依赖注入提供者按装配配置解析实现。"""

    def test_provider_is_resolved_with_contract_version(self) -> None:
        sentinel = SimpleNamespace(name="chain")
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.append((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(hashchain_module, "resolve_plugin", _resolve)
        settings = Settings(hash_chain=PluginSelection(provider="sha256"))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_hash_chain(cast(Any, request)) is sentinel
        assert list(calls) == [("hash_chain", "sha256", BaseHashChain.contract_version)]
