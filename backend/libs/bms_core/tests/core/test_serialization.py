"""稳定序列化（Kiwi 2575）：ID 判定、同型重组与回退、递归转换、稳定 JSON。

为什么逐函数测：这组函数是 `to_dict` / 契约快照 / 缓存序列化的共同底座——
「tuple 变 tuple 还是 list」「set 要不要原样」这类细节一旦变，跨仓快照就会整片不匹配。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.serialization import (
    is_id_key,
    normalize_collections,
    rebuild_mapping,
    rebuild_sequence,
    stable_json_dumps,
    stable_json_loads,
    stringify_ids,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2575)


class _NoIterCtor:
    """不接受的构造形态：用于验证「同型重组失败即回退内置容器」。"""

    def __init__(self) -> None:
        """无参构造（被多传一个可迭代参数时抛 TypeError）。"""


class TestIsIdKey(UnitCase):
    """ID 键判定：唯一来源，运行时与 JSON Schema 侧共用。"""

    async def test_recognises_id_and_suffix(self) -> None:
        """`id` 本身与 `*_id` 都算；大小写敏感（`ID` 不算）。"""
        assert is_id_key("id")
        assert is_id_key("owner_id")
        assert not is_id_key("ID")
        assert not is_id_key("identity")

    async def test_non_string_keys_are_not_id_keys(self) -> None:
        """非字符串键不算（映射键可能是数字）。"""
        assert not is_id_key(1)
        assert not is_id_key(None)


class TestRebuild(UnitCase):
    """同型重组与回退。"""

    async def test_mapping_rebuild_keeps_builtin_and_stable_types(self) -> None:
        """内置 `dict` 保内置；基座映射类同型重建。"""
        assert type(rebuild_mapping({}, [("a", 1)])) is dict
        assert isinstance(rebuild_mapping(cast("Any", ConcurrentStableDict()), [("a", 1)]), ConcurrentStableDict)
        assert isinstance(
            rebuild_mapping(cast("Any", ConcurrentStableFrozenDict()), [("a", 1)]), ConcurrentStableFrozenDict
        )

    async def test_mapping_falls_back_to_dict(self) -> None:
        """类型不能按可迭代构造：回退内置 dict（不抛错，序列化不因类型怪而失败）。"""
        assert rebuild_mapping(_NoIterCtor(), [("a", 1)]) == {"a": 1}

    async def test_sequence_rebuild_normalises_list_and_tuple(self) -> None:
        """`list` / `tuple` 统一按列表输出（JSON 无元组概念）；基座序列类同型。"""
        assert rebuild_sequence((1, 2), [1, 2]) == [1, 2]
        assert isinstance(rebuild_sequence(cast("Any", ConcurrentStableList()), [1, 2]), ConcurrentStableList)

    async def test_sequence_falls_back_to_list(self) -> None:
        """不能按可迭代构造：回退内置 list。"""
        assert rebuild_sequence(_NoIterCtor(), [1, 2]) == [1, 2]


class TestStringifyIds(UnitCase):
    """ID 字符串化：递归、同型重组、内置 set 原样。"""

    async def test_converts_integer_ids_recursively(self) -> None:
        """映射里 `id` / `*_id` 的整数转字符串，嵌套映射与序列一并处理。"""
        value = ConcurrentStableDict(
            {
                "id": 1,
                "owner_id": 2,
                "name": "甲",
                "child": ConcurrentStableDict({"id": 3}),
                "rows": [ConcurrentStableDict({"row_id": 4})],
            }
        )

        result = stringify_ids(value)

        assert dict(cast("Any", result)) == {
            "id": "1",
            "owner_id": "2",
            "name": "甲",
            "child": {"id": "3"},
            "rows": [{"row_id": "4"}],
        }

    async def test_non_integer_id_values_untouched(self) -> None:
        """已经是字符串 / None 的 ID 值不再转换（幂等）。"""
        assert dict(cast("Any", stringify_ids(ConcurrentStableDict({"id": "7", "owner_id": None})))) == {
            "id": "7",
            "owner_id": None,
        }

    async def test_builtin_set_kept_and_stable_set_rebuilt(self) -> None:
        """内置 set / frozenset 原样（元素是可哈希标量）；基座 Set 同型重组。"""
        builtin = {"a", "b"}
        stable = ConcurrentStableSet(["a", "b"])

        assert stringify_ids(builtin) is builtin
        assert isinstance(stringify_ids(stable), ConcurrentStableSet)

    async def test_str_bytes_and_scalars_untouched(self) -> None:
        """`str` / `bytes` / 标量不参与识别（否则字符串会被逐字符拆开）。"""
        assert stringify_ids("id") == "id"
        assert stringify_ids(b"id") == b"id"
        assert stringify_ids(3) == 3
        assert stringify_ids(None) is None


class TestNormalizeCollections(UnitCase):
    """JSON 前置规整：基座集合转内置容器，`set` 原样留给 `default=str`。"""

    async def test_mapping_and_sequences_become_builtin(self) -> None:
        """映射 → dict；list / tuple → list；基座集合 → list。"""
        value = ConcurrentStableDict(
            {"rows": ConcurrentStableList([1, 2]), "pair": (3, 4), "stable": ConcurrentStableSet(["x"])}
        )

        result = normalize_collections(value)

        assert type(result) is dict
        assert result["rows"] == [1, 2]
        assert result["pair"] == [3, 4]
        assert result["stable"] == ["x"]

    async def test_builtin_sets_and_scalars_untouched(self) -> None:
        """内置 set / frozenset 原样；`str` / `bytes` / 标量原样。"""
        tags = {"a"}
        frozen = frozenset({"b"})

        assert normalize_collections(tags) is tags
        assert normalize_collections(frozen) is frozen
        assert normalize_collections("甲") == "甲"
        assert normalize_collections(b"x") == b"x"
        assert normalize_collections(1) == 1


class TestStableJson(UnitCase):
    """稳定 JSON：中文不转义、可选排序、不可序列化降级。"""

    async def test_dumps_keeps_chinese_and_sorts(self) -> None:
        """`ensure_ascii=False` + `sort_keys=True`：同一份数据在任何机器上输出一致。"""
        raw = stable_json_dumps(ConcurrentStableDict({"b": 1, "a": "甲"}))

        assert raw == '{"a": "甲", "b": 1}'

    async def test_dumps_falls_back_to_str(self) -> None:
        """不可序列化值降级 `str`（日志与快照不因遇到自定义对象而炸）。"""

        class _Opaque:
            def __str__(self) -> str:
                return "opaque"

        assert stable_json_dumps({"x": _Opaque()}) == '{"x": "opaque"}'

    async def test_loads_accepts_bytes_and_str(self) -> None:
        """Redis 读回是 bytes：自动解码；str 直接解析。"""
        assert stable_json_loads(b'{"a": 1}') == {"a": 1}
        assert stable_json_loads('{"a": 1}') == {"a": 1}
