"""根基类 `BaseObject`（Kiwi 2562）：序列化、ID 字符串化、相等与哈希、字段取用三路径、静态缓存。

为什么值得细测：它是**全仓所有可继承类的公共方法落点**——`to_dict` 少转一层嵌套、
`__eq__` 少判一种形态，都会在业务侧以「偶发不等 / 缓存键错乱」的形式出现，很难回推到基类。
"""

from __future__ import annotations

import dataclasses
import json
from typing import Any, ClassVar, cast

import pytest

from bms_core.core.base import BaseObject
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.roots import BaseDataContract, BaseValueObject
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2562)


class _Item(BaseObject):
    """带主键的普通对象（`__dict__` 兜底 + ID 字符串化）。"""

    def __init__(self, item_id: int, name: str, *, owner_id: int | None = None) -> None:
        """保存主键、名称与可选外键。"""
        self.id = item_id
        self.name = name
        if owner_id is not None:
            self.owner_id = owner_id
        self._secret = "hidden"


@dataclasses.dataclass(frozen=True)
class _Point(BaseValueObject):
    """dataclass 分支：`__dataclass_fields__` 在自身 `__dict__` 里。"""

    x: int
    y: int


class _PydanticLike(BaseObject):
    """Pydantic 分支：有 `model_dump` 且类上有 `model_fields`。"""

    model_fields: ClassVar[ConcurrentStableDict[str, object]] = ConcurrentStableDict({"value": None})

    def __init__(self, value: int) -> None:
        """保存值。"""
        self._value = value

    def model_dump(self) -> ConcurrentStableDict[str, object]:
        """模拟 Pydantic 序列化器（返回下划线字段的公开名）。"""
        return ConcurrentStableDict({"value": self._value})


class _OrmLike(BaseDataContract):
    """ORM 分支：继承 `@dataclass` 体系根但自身不声明，字段在实例字典。

    这类对象 `dataclasses.is_dataclass` 判真、`__dataclass_fields__` 却不在自身 `__dict__`
    ——必须走兜底分支，按 dataclass 字段取会得到空字典。
    """

    def __init__(self, title: str) -> None:
        """字段直接落实例字典。"""
        self.title = title


class TestToDict(UnitCase):
    """`to_dict`：公开字段、嵌套转换、ID 字符串化。"""

    async def test_public_fields_only(self) -> None:
        """下划线字段不输出（敏感 / 内部状态不进序列化）。"""
        item = _Item(7, "甲")

        assert dict(item.to_dict()) == {"id": "7", "name": "甲"}

    async def test_integer_ids_become_strings(self) -> None:
        """`id` 与 `*_id` 的整型值转字符串（雪花 ID 超出 JS 安全整数范围）。"""
        item = _Item(7, "甲", owner_id=9)

        result = item.to_dict()

        assert result["id"] == "7"
        assert result["owner_id"] == "9"
        assert item.to_dict()["name"] == "甲"

    async def test_nested_object_and_collections(self) -> None:
        """嵌套 `BaseObject` 转字典；列表 / 元组 / 集合按各自形态输出。"""

        class _Bag(BaseObject):
            def __init__(self) -> None:
                self.child = _Item(1, "子")
                self.items = [_Item(2, "孙")]
                self.pair = (_Item(3, "曾"),)
                self.tags = {"a"}
                self.stable = ConcurrentStableSet(["b"])
                self.raw = b"bin"

        result = _Bag().to_dict()

        assert result["child"] == {"id": "1", "name": "子"}
        assert result["items"] == [{"id": "2", "name": "孙"}]
        assert result["pair"] == [{"id": "3", "name": "曾"}]
        assert result["tags"] == ["a"]
        assert list(cast("Any", result["stable"])) == ["b"]
        assert result["raw"] == b"bin"

    async def test_stable_mapping_is_rebuilt_same_type(self) -> None:
        """基座映射类同型重组（调用方拿到仍是并发集合，不会悄悄退化成内置 dict）。"""

        class _WithMapping(BaseObject):
            def __init__(self) -> None:
                self.attrs = ConcurrentStableDict({"k": _Item(5, "v")})

        attrs = _WithMapping().to_dict()["attrs"]

        assert isinstance(attrs, ConcurrentStableDict)
        assert dict(cast("Any", attrs)) == {"k": {"id": "5", "name": "v"}}

    async def test_stable_sequence_is_rebuilt_same_type(self) -> None:
        """基座序列类同型重组。"""

        class _WithList(BaseObject):
            def __init__(self) -> None:
                self.rows = ConcurrentStableList([_Item(6, "行")])

        rows = _WithList().to_dict()["rows"]

        assert isinstance(rows, ConcurrentStableList)
        assert list(cast("Any", rows)) == [{"id": "6", "name": "行"}]


class TestJsonAndText(UnitCase):
    """`to_json` / `__str__` / `__repr__`。"""

    async def test_json_is_sorted_and_unicode_preserved(self) -> None:
        """稳定序 + 中文不转义（日志与契约快照都按这个口径比对）。"""
        raw = _Item(7, "甲").to_json()

        assert raw == '{"id": "7", "name": "甲"}'
        assert json.loads(raw) == {"id": "7", "name": "甲"}

    async def test_json_without_sorting(self) -> None:
        """`sort_keys=False` 保留插入序（供需要保持字段顺序的展示）。"""
        raw = _Item(7, "甲").to_json(sort_keys=False)

        assert raw.startswith('{"id"')

    async def test_str_and_repr_show_class_and_fields(self) -> None:
        """文本输出带类名与公开字段，容器里打印即可读。"""
        item = _Item(7, "甲")

        assert str(item) == "_Item({'id': '7', 'name': '甲'})"
        assert repr(item) == str(item)


class TestEqualityAndHash(UnitCase):
    """相等与哈希：有主键按主键，无主键按身份。"""

    async def test_same_instance_is_equal(self) -> None:
        """同一实例恒等（不读字段，短路返回）。"""
        item = _Item(7, "甲")

        assert item == item

    async def test_same_primary_key_is_equal(self) -> None:
        """同类同主键相等且同哈希；字段不同不影响（主键才是身份）。"""
        assert _Item(7, "甲") == _Item(7, "乙")
        assert hash(_Item(7, "甲")) == hash(_Item(7, "乙"))

    async def test_different_primary_key_is_not_equal(self) -> None:
        """主键不同即不等。"""
        assert _Item(7, "甲") != _Item(8, "甲")

    async def test_different_type_is_not_equal(self) -> None:
        """异类不等（即使字段同名）。"""

        class _Other(BaseObject):
            def __init__(self) -> None:
                self.id = 7

        assert _Item(7, "甲") != _Other()

    async def test_missing_primary_key_falls_back_to_identity(self) -> None:
        """无主键：不同实例不等，哈希按对象身份（可作集合元素，但不参与「业务相等」）。"""

        class _NoId(BaseObject):
            def __init__(self) -> None:
                self.name = "x"

        left = _NoId()
        right = _NoId()

        assert left == left
        assert left != right
        assert hash(left) == object.__hash__(left)


class TestPublicFieldPaths(UnitCase):
    """`_public_fields` 三条取用路径。"""

    async def test_pydantic_path_prefers_model_dump(self) -> None:
        """有 `model_dump` + `model_fields`：用序列化器结果（Pydantic 的别名 / 排除规则生效）。"""
        assert dict(_PydanticLike(3).to_dict()) == {"value": 3}

    async def test_dataclass_path_uses_declared_fields(self) -> None:
        """dataclass 分支：按声明字段取（不读实例字典里的临时属性）。"""
        assert dict(_Point(1, 2).to_dict()) == {"x": 1, "y": 2}

    async def test_orm_like_subclass_falls_back_to_instance_dict(self) -> None:
        """`@dataclass` 体系根的子类若字段在实例字典：必须走兜底，不能按 dataclass 字段取（会得到空）。"""
        assert dict(_OrmLike("标题").to_dict()) == {"title": "标题"}


class TestCachedSerialization(UnitCase):
    """`to_dict_cached` / `to_json_cached` / `invalidate_serialization_cache`：静态缓存契约。"""

    async def test_cached_dict_is_same_object(self) -> None:
        """重复调用返回同一缓存对象（契约：返回值按只读对待）。"""
        item = _Item(7, "甲")

        first = item.to_dict_cached()
        second = item.to_dict_cached()

        assert first is second
        assert dict(first) == {"id": "7", "name": "甲"}

    async def test_cached_json_matches_dynamic_and_is_cached(self) -> None:
        """to_json_cached 输出与 to_json 一致（固定稳定排序）；字符串被缓存（同一对象）。"""
        item = _Item(7, "甲")

        first = item.to_json_cached()
        second = item.to_json_cached()

        assert first == item.to_json()
        assert first is second

    async def test_invalidate_recomputes_after_change(self) -> None:
        """变更对象后：未清空仍返回旧缓存（契约知悉）；清空后重算。"""
        item = _Item(7, "甲")
        item.to_dict_cached()

        item.name = "乙"
        assert dict(item.to_dict_cached()) == {"id": "7", "name": "甲"}

        item.invalidate_serialization_cache()
        assert dict(item.to_dict_cached()) == {"id": "7", "name": "乙"}

    async def test_cache_attributes_not_leaked(self) -> None:
        """缓存属性不混进动态 to_dict 输出（下划线前缀被三路径排除）。"""
        item = _Item(7, "甲")
        item.to_dict_cached()
        item.to_json_cached()

        result = item.to_dict()

        assert dict(result) == {"id": "7", "name": "甲"}
        assert "_to_dict_cache" not in result
        assert "_to_json_cache" not in result

    async def test_cached_on_frozen_value_object(self) -> None:
        """冻结值对象：缓存写入绕过 frozen 检查（object.__setattr__ 直写 __dict__）。"""
        point = _Point(1, 2)

        first = point.to_dict_cached()

        assert first is point.to_dict_cached()
        assert dict(first) == {"x": 1, "y": 2}

    async def test_cached_on_pydantic_like(self) -> None:
        """Pydantic 样对象：走 model_dump 路径，缓存同样命中且不混进输出。"""
        obj = _PydanticLike(3)

        first = obj.to_dict_cached()

        assert first is obj.to_dict_cached()
        assert dict(first) == {"value": 3}
        assert "_to_dict_cache" not in dict(obj.to_dict())

    async def test_cached_on_orm_like(self) -> None:
        """ORM 样对象：字段在实例字典，缓存属性不混进兜底输出。"""
        obj = _OrmLike("标题")

        first = obj.to_dict_cached()

        assert first is obj.to_dict_cached()
        assert dict(first) == {"title": "标题"}
        assert "_to_dict_cache" not in dict(obj.to_dict())
