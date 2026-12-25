"""core 层根基类：所有可继承类的公共方法落点。"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping, Sequence, Set
from typing import TYPE_CHECKING, Any, cast

from bms_core.core.serialization import is_id_key, rebuild_mapping, rebuild_sequence, stable_json_dumps

if TYPE_CHECKING:
    # 运行期反向依赖：`core.concurrent -> core.base`（集合体系实现承 `BaseObject`），故此处仅类型期引用，
    # 构造点在使用处延迟导入，避免运行期导入成环。
    # 这里存粹是为了类型检查器能识别 `to_dict()` 返回类型位是并发集合，运行期不导入。
    from bms_core.core.concurrent import ConcurrentStableDict


class BaseObject:
    """后端根基类：字符串输出、序列化、相等与哈希的统一实现。

    - 只放方法、不放字段（字段归模型基类 BaseModel）
    - 子类自带实现优先（dataclass/Pydantic 生成的 __eq__/__repr__ 覆盖本类同名方法）
    - __eq__/__hash__：有主键（id）按 (类名, 主键)，无主键按身份
    - 普通类（非 ABC）：可被 SQLAlchemy 声明式基类等混合继承（元类兼容）
    - 静态缓存序列化：`to_dict_cached` / `to_json_cached` 首次计算后缓存（调用方保证对象不再变化，
      变更后经 `invalidate_serialization_cache` 手动清空）；动态版 `to_dict` / `to_json` 每次重算
    """

    # 运行期成环：`core.concurrent -> core.base`，须字符串前向引用（免运行期导入）。
    # 会导致循环导入，所以在前面添加TYPE_CHECKING避免循环导入。
    def to_dict(self) -> ConcurrentStableDict[str, object]:
        """公开字段字典（递归转换嵌套对象；ID 值按字符串输出）。

        Returns:
            ConcurrentStableDict[str, object]: 字段名到转换后值的映射。
        """
        # `_public_fields()` 按「Pydantic 序列化器 → dataclass 声明字段 → 实例字典」取公开字段；
        # `_convert()` 在同一轮递归中转换嵌套对象 / 集合，并将 `id` / `*_id` 下的整型值转成字符串。
        fields = self._convert(self._public_fields(), stringify_id_values=True)
        # `cast` 仅提供返回类型提示，运行期无操作。
        return cast("ConcurrentStableDict[str, object]", fields)

    def to_json(self, sort_keys: bool = True) -> str:
        """JSON 字符串（稳定序；不可序列化值降级 str）。

        Args:
            sort_keys: 是否按键排序（默认 True，保证输出稳定）。

        Returns:
            str: JSON 字符串。
        """
        return stable_json_dumps(self.to_dict(), sort_keys=sort_keys)

    def to_dict_cached(self) -> ConcurrentStableDict[str, object]:
        """公开字段字典（静态缓存版：首次调用计算一次，之后直接返回缓存）。

        **使用契约**（零风险前提）：仅用于首次调用后字段图不再变化的对象；变更对象后须先调
        `invalidate_serialization_cache()` 清空再取。**返回值即缓存本体**：按只读对待，需变更自行拷贝。

        Returns:
            ConcurrentStableDict[str, object]: 字段字典（每次调用为同一对象）。
        """
        cached = self.__dict__.get("_to_dict_cache")
        if cached is not None:
            return cast("ConcurrentStableDict[str, object]", cached)
        result = self.to_dict()
        # 经 object.__setattr__ 直写 __dict__：兼容冻结 dataclass（绕过 frozen 检查）与 Pydantic
        # （绕过 BaseModel.__setattr__ 的字段白名单）；下划线前缀被 _public_fields 三条路径
        # 天然排除，不会混进序列化输出。
        object.__setattr__(self, "_to_dict_cache", result)
        return result

    def to_json_cached(self) -> str:
        """JSON 字符串（静态缓存版：固定稳定排序；首次调用计算一次，之后直接返回缓存）。

        使用契约同 `to_dict_cached`（详见该方法）；需要非稳定排序等参数时用动态版 `to_json`。

        Returns:
            str: JSON 字符串（每次调用为同一对象）。
        """
        cached = self.__dict__.get("_to_json_cache")
        if cached is not None:
            return cast("str", cached)
        result = stable_json_dumps(self.to_dict_cached())
        object.__setattr__(self, "_to_json_cache", result)
        return result

    def invalidate_serialization_cache(self) -> None:
        """清空 `to_dict_cached` / `to_json_cached` 的缓存（变更对象后先调本方法，再取即重算）。"""
        self.__dict__.pop("_to_dict_cache", None)
        self.__dict__.pop("_to_json_cache", None)

    def __str__(self) -> str:
        """字符串输出：类名 + 公开字段字典。"""
        return f"{type(self).__name__}({dict(self.to_dict())})"

    def __repr__(self) -> str:
        """字符串输出（与 __str__ 一致，容器内展示统一）。"""
        return self.__str__()

    def __eq__(self, other: object) -> bool:
        """相等判定：同类且主键相同；无主键退化为身份比较。

        Args:
            other: 比较对象。

        Returns:
            bool: 相等 True。
        """
        if other is self:
            return True
        if type(other) is not type(self):
            return False
        item_id = getattr(self, "id", None)
        other_id = getattr(other, "id", None)
        if item_id is None or other_id is None:
            return False
        return bool(item_id == other_id)

    def __hash__(self) -> int:
        """哈希：有主键按 (类名, 主键)，无主键按身份。

        Returns:
            int: 哈希值。
        """
        item_id = getattr(self, "id", None)
        if item_id is None:
            return object.__hash__(self)
        return hash((type(self).__name__, item_id))

    def _public_fields(self) -> ConcurrentStableDict[str, object]:
        """取公开字段：Pydantic 序列化器 → dataclass 声明字段 → 实例字典兜底。

        Returns:
            ConcurrentStableDict[str, object]: 字段映射。

        Note:
            dataclass 分支要求**本类自身**由 `@dataclass` 声明（`__dataclass_fields__` 在自己的
            `__dict__` 中）：ORM 模型（`BaseModel`）继承 `@dataclass` 体系根（`BaseDataContract`）后
            会被 `dataclasses.is_dataclass` 判真，但其字段在实例字典而非 dataclass 字段 → 须走兜底分支。
        """
        from bms_core.core.concurrent import ConcurrentStableDict

        model_dump = getattr(self, "model_dump", None)
        if callable(model_dump) and getattr(type(self), "model_fields", None) is not None:
            return ConcurrentStableDict(cast("Mapping[str, object]", model_dump()))
        if dataclasses.is_dataclass(self) and not isinstance(self, type) and "__dataclass_fields__" in vars(type(self)):
            # `__dataclass_fields__` 在自身 `__dict__` 里即真 dataclass，`fields()` 不会再抛 TypeError
            # （标准库只对「非 dataclass」抛）——故不再设防御分支。
            return ConcurrentStableDict(
                {
                    field.name: getattr(self, field.name)
                    for field in dataclasses.fields(cast("Any", self))
                    if not field.name.startswith("_")
                }
            )
        return ConcurrentStableDict(
            {key: value for key, value in getattr(self, "__dict__", {}).items() if not key.startswith("_")}
        )

    @classmethod
    def _convert(cls, value: object, *, stringify_id_values: bool = False) -> object:
        """递归转换字段值（嵌套 BaseObject/映射/序列逐层转换）。

        按 `collections.abc` 只读面识别映射 / 序列 / 集合（含基座集合类并**同型重组**）；
        `str` / `bytes` / `bytearray` 不参与识别；内置 `set` / `frozenset` 按列表输出。
        `stringify_id_values` 开启时，在递归映射的同一轮中将 `id` / `*_id` 对应的精确整型值转成字符串。

        Args:
            value: 原始值。
            stringify_id_values: 是否同时字符串化 ID 值（默认 False）。

        Returns:
            object: 转换后的值。
        """
        if isinstance(value, Mapping):
            mapping = cast("Mapping[object, object]", value)
            return rebuild_mapping(
                mapping,
                (
                    (
                        key,
                        # 仅启用 ID 转换且键符合 ID 规则、值恰为 int 时转字符串（bool 不误转）；
                        # 其余值递归处理，并传递同一开关以继续处理嵌套结构。
                        str(item)
                        if stringify_id_values and is_id_key(key) and type(item) is int
                        else cls._convert(item, stringify_id_values=stringify_id_values),
                    )
                    for key, item in mapping.items()
                ),
            )
        if isinstance(value, (str, bytes, bytearray)):
            return value
        if isinstance(value, Sequence):
            sequence = cast("Sequence[object]", value)
            return rebuild_sequence(
                sequence,
                (cls._convert(item, stringify_id_values=stringify_id_values) for item in sequence),
            )
        if isinstance(value, Set):
            members = cast("Set[object]", value)
            if isinstance(members, BaseObject):
                return rebuild_sequence(
                    members,
                    (cls._convert(item, stringify_id_values=stringify_id_values) for item in members),
                )
            elements = cast("Iterable[object]", members)
            return [cls._convert(item, stringify_id_values=stringify_id_values) for item in elements]
        if isinstance(value, BaseObject):
            return value.to_dict()
        return value
