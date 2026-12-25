"""BaseObject 单轮结构转换与 ID 字符串化。"""

from collections.abc import Iterable, Iterator, Mapping
from typing import ClassVar, cast

import pytest

from bms_core.core.base import BaseObject
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3649)


class _CountingMapping(Mapping[str, object]):
    iterations: ClassVar[int] = 0
    _data: ConcurrentStableDict[str, object]

    def __init__(self, items: Iterable[tuple[str, object]]) -> None:
        self._data = ConcurrentStableDict(items)

    def __getitem__(self, key: str) -> object:
        return self._data[key]

    def __iter__(self) -> Iterator[str]:
        type(self).iterations += 1
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)


class _Owner(BaseObject):
    def __init__(self, attrs: _CountingMapping) -> None:
        self.attrs = attrs

    @classmethod
    def convert_without_id_stringification(cls, value: object) -> object:
        return cls._convert(value)


class TestSinglePassConversion(UnitCase):
    async def test_to_dict_converts_ids_during_single_mapping_pass(self) -> None:
        _CountingMapping.iterations = 0
        attrs = _CountingMapping(
            [
                ("id", 123),
                ("owner_id", 456),
                ("count", 7),
                ("existing_id", "already-string"),
                ("enabled_id", True),
            ]
        )

        result = _Owner(attrs).to_dict()

        assert _CountingMapping.iterations == 1
        converted = result["attrs"]
        assert isinstance(converted, _CountingMapping)
        assert dict(converted) == {
            "id": "123",
            "owner_id": "456",
            "count": 7,
            "existing_id": "already-string",
            "enabled_id": True,
        }

    async def test_convert_keeps_id_integers_by_default(self) -> None:
        converted = _Owner.convert_without_id_stringification(ConcurrentStableDict({"id": 123}))

        assert dict(cast("ConcurrentStableDict[str, object]", converted)) == {"id": 123}
