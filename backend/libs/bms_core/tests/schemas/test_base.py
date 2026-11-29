"""契约基座（Kiwi 2692）：契约集合元数据、雪花 ID 字符串化、敏感字段掩码与 JSON Schema 口径。

为什么这层要逐条钉住，而不是「导入即通过」：`schemas/base.py` 是**全部请求 / 响应契约的唯一基类**，
它一旦漂移，三件事会同时错，而且都错在「看起来正常」的地方——

- 契约集合退化成内置容器：前端按 `list[X]` 生成类型，实际下发 `uniqueItems: true` 的集合语义，
  或反过来的 `$defs` 命名漂移，契约零漂移门禁直接失效；
- 雪花 ID 以整数下发：126 位 ID 超出 JS 安全整数，前端静默丢精度（前三个字符一样、后三位变 0）；
- 敏感字段没掩码：序列化把手机号原样输出，脱敏声明形同虚设。

四组不变式对应四组断言：集合校验 / 序列化 / JSON Schema 三面一致；`id` 与 `*_id` 内部 `int`、
JSON 输出 `str`；`masked_fields` 声明后递归掩码（含嵌套模型、列表、元组、集合、映射），未注入掩码器直通；
JSON Schema 的序列化模式不塌陷（否则响应契约整片丢失字段）。
"""

# pyright: reportArgumentType=false, reportPrivateUsage=false

from __future__ import annotations

from typing import Annotated, Any, ClassVar, cast

import pytest
from pydantic import BaseModel, Field
from pydantic_core import SchemaValidator

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.context import reset_current_masker, set_current_masker
from bms_core.masking.default import DefaultMasker
from bms_core.permission.null import NullPermissionChecker
from bms_core.schemas import base as base_module
from bms_core.schemas.base import (
    CONTRACT_COLLECTION,
    CONTRACT_STABLE_DICT,
    CONTRACT_STABLE_LIST,
    CONTRACT_STABLE_SET,
    BaseSchema,
    MaskedFields,
    SnowflakeIdStr,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2692)


class _ListContract(BaseSchema):
    """列表契约：插入序列表按 `list[X]` 输出。"""

    items: Annotated[ConcurrentStableList[int], CONTRACT_COLLECTION] = Field(default_factory=CONTRACT_STABLE_LIST)


class _SetContract(BaseSchema):
    """集合契约：插入序集合按 `frozenset[X]` 输出（补 `uniqueItems`）。"""

    items: Annotated[ConcurrentStableSet[int], CONTRACT_COLLECTION] = Field(default_factory=CONTRACT_STABLE_SET)


class _DictContract(BaseSchema):
    """映射契约：插入序映射按 `dict[K, V]` 输出。"""

    items: Annotated[ConcurrentStableDict[str, int], CONTRACT_COLLECTION] = Field(default_factory=CONTRACT_STABLE_DICT)


class _NestedContract(BaseSchema):
    """嵌套集合契约：元素本身是契约集合（递归经本元数据）。"""

    items: Annotated[ConcurrentStableList[ConcurrentStableList[int]], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST
    )


class _UnionContract(BaseSchema):
    """联合形态：`Annotated[集合类[X] | None, CONTRACT_COLLECTION]` 同样适用。"""

    items: Annotated[ConcurrentStableList[int] | None, CONTRACT_COLLECTION] = Field(default=None)


class _ScalarMeta(BaseSchema):
    """非集合类型挂本元数据：回落内置 schema，不改变校验口径。"""

    value: Annotated[int, CONTRACT_COLLECTION] = 1


class _IdContract(BaseSchema):
    """ID 契约：`id` / `*_id` 内部整型、JSON 输出字符串。"""

    id: int
    owner_id: int | None = None
    name: str = "x"


class _SnowflakeContract(BaseSchema):
    """雪花 ID 契约：`SnowflakeIdStr` 与 `SnowflakeIdStr | None`。

    `ref` 用非 `*_id` 字段名：`id` / `*_id` 会被基类序列化器再字符串化一次，
    看不出 `SnowflakeIdStr` 自身「仅 JSON 模式转字符串」的口径。
    """

    ref: SnowflakeIdStr
    parent_id: SnowflakeIdStr | None = None


class _PlainModel(BaseModel):
    """纯 Pydantic 模型（对照：无基类序列化器时字段形态保持原样）。"""

    id: int
    owner_id: int | None = None


def _real_masker() -> DefaultMasker:
    """真实脱敏实现（占位权限检查器 ⇒ 一律不解掩码，fail-closed）。

    Returns:
        DefaultMasker: 掩码器实例。
    """
    return DefaultMasker(checker=NullPermissionChecker())


class TestContractCollection(UnitCase):
    """契约集合：校验落集合类、序列化分模式、JSON Schema 与内置容器逐字节一致。"""

    async def test_list_validates_into_collection_class(self) -> None:
        """普通数组校验后落插入序集合类（否则契约字段退化成内置 list，集合口径失效）。"""
        model = _ListContract(items=[3, 1, 3])

        assert isinstance(model.items, ConcurrentStableList)
        assert tuple(model.items) == (3, 1, 3)

    async def test_collection_instance_is_accepted_and_rebuilt(self) -> None:
        """已传入集合类实例时先落内置容器再校验，结果仍是集合类（不因类型不符报错）。"""
        model = _ListContract(items=ConcurrentStableList([2, 4]))

        assert isinstance(model.items, ConcurrentStableList)
        assert list(model.items) == [2, 4]

    async def test_python_dump_keeps_collection_type(self) -> None:
        """Python 模式序列化同型重组：内部链路（事件 / 缓存）拿到的仍是插入序集合。"""
        dumped = _ListContract(items=[1, 2]).model_dump()

        assert isinstance(dumped["items"], ConcurrentStableList)

    async def test_json_dump_emits_builtin_array(self) -> None:
        """JSON 模式输出内置 array（前端按 `list[int]` 消费）。"""
        assert _ListContract(items=[1, 2]).model_dump_json() == '{"items":[1,2]}'

    async def test_list_json_schema_matches_builtin_list(self) -> None:
        """列表契约 JSON Schema 与 `list[int]` 逐字节一致（含 title / type / items）。"""
        assert _ListContract.model_json_schema()["properties"]["items"] == {
            "items": {"type": "integer"},
            "title": "Items",
            "type": "array",
        }

    async def test_set_json_schema_adds_unique_items(self) -> None:
        """集合契约补 `uniqueItems: true`，与 `frozenset[int]` 一致（去重语义下沉到契约）。"""
        assert _SetContract.model_json_schema()["properties"]["items"] == {
            "items": {"type": "integer"},
            "title": "Items",
            "type": "array",
            "uniqueItems": True,
        }

    async def test_set_validates_and_dedups(self) -> None:
        """集合类按 `list` 校验后去重（保插入序，重复值不报错）。"""
        model = _SetContract(items=[1, 1, 2])

        assert isinstance(model.items, ConcurrentStableSet)
        assert list(model.items) == [1, 2]

    async def test_dict_json_schema_matches_builtin_dict(self) -> None:
        """映射契约 JSON Schema 与 `dict[str, int]` 逐字节一致。"""
        assert _DictContract.model_json_schema()["properties"]["items"] == {
            "additionalProperties": {"type": "integer"},
            "title": "Items",
            "type": "object",
        }

    async def test_dict_validates_into_collection_class(self) -> None:
        """映射校验后落插入序映射类。"""
        model = _DictContract(items={"a": 1})

        assert isinstance(model.items, ConcurrentStableDict)
        assert dict(model.items) == {"a": 1}

    async def test_nested_collection_is_recursively_wrapped(self) -> None:
        """嵌套契约集合逐层落集合类（只包外层会让内层退化成内置 list）。"""
        model = _NestedContract(items=[[1, 2], [3]])

        assert all(isinstance(item, ConcurrentStableList) for item in model.items)
        assert model.model_dump_json() == '{"items":[[1,2],[3]]}'

    async def test_union_accepts_none_and_sequence(self) -> None:
        """联合形态两侧都可用：`None` 直通、数组走集合类分支。"""
        assert _UnionContract().items is None
        assert isinstance(_UnionContract(items=[1]).items, ConcurrentStableList)

    async def test_non_collection_annotation_falls_back(self) -> None:
        """非集合类型挂本元数据时回落内置 schema（元数据误挂不改变校验口径）。"""
        assert _ScalarMeta(value=3).value == 3

    async def test_bare_mapping_and_sequence_accept_any_members(self) -> None:
        """无泛型实参时按 any 校验（元数据对裸集合类同样可用）。

        这两条分支在 Pydantic 注解面不可达（注解必带实参才能被识别为集合类），
        故直接对元数据调用并交 `SchemaValidator` 验证真实校验行为。
        """
        mapping_schema = base_module._ContractCollection()._container_schema(
            ConcurrentStableDict, ConcurrentStableList(), None
        )
        sequence_schema = base_module._ContractCollection()._container_schema(
            ConcurrentStableList, ConcurrentStableList(), None
        )

        mapping = SchemaValidator(mapping_schema).validate_python({"k": [1]})
        sequence = SchemaValidator(sequence_schema).validate_python([{"k": 1}])

        assert isinstance(mapping, ConcurrentStableDict)
        assert isinstance(sequence, ConcurrentStableList)


class TestIdStringification(UnitCase):
    """ID 字符串化：内部整型、输出字符串、schema 同步字符串化。"""

    async def test_json_output_is_string(self) -> None:
        """JSON 输出把 `id` / `*_id` 转字符串（126 位 ID 超出 JS 安全整数）。"""
        assert _IdContract(id=12, owner_id=34).model_dump_json() == '{"id":"12","owner_id":"34","name":"x"}'

    async def test_internal_dump_is_string_too(self) -> None:
        """内部 `model_dump()` 同样字符串化（与运行时 `stringify_ids` 同一判定源）。"""
        dumped = _IdContract(id=12).model_dump()

        assert (dumped["id"], dumped["owner_id"]) == ("12", None)

    async def test_numeric_string_is_accepted_on_input(self) -> None:
        """请求体兼容前端传字符串 ID（lax 模式接受数字字符串）。"""
        assert _IdContract.model_validate({"id": "12"}).id == 12

    async def test_validation_schema_keeps_integer(self) -> None:
        """校验模式 schema 保持整数（请求体契约不因输出字符串化而漂移）。"""
        properties = _IdContract.model_json_schema()["properties"]

        assert properties["id"]["type"] == "integer"

    async def test_serialization_schema_stringifies_id_fields(self) -> None:
        """序列化模式 schema 把 `id` / `*_id` 标为字符串，且保留全部字段（不塌陷成空对象）。"""
        properties = _IdContract.model_json_schema(mode="serialization")["properties"]

        assert properties["id"]["type"] == "string"
        assert properties["owner_id"]["anyOf"] == [{"type": "string"}, {"type": "null"}]
        assert properties["name"]["type"] == "string"

    async def test_plain_model_keeps_integers(self) -> None:
        """对照：无本基类的模型序列化模式仍为整数（证明改写来自本基类而非 Pydantic 默认）。"""
        properties = _PlainModel.model_json_schema(mode="serialization")["properties"]

        assert properties["id"]["type"] == "integer"

    async def test_schema_helpers_cover_non_mapping_values(self) -> None:
        """`properties` 缺失 / 字段 schema 非映射时原样返回（防御分支，Pydantic 注解面不可达）。

        这两处只可能被直接调用命中：模型 schema 恒有 `properties` 映射，字段 schema 恒为映射或布尔。
        """
        assert base_module._stringify_id_properties({"title": "X"}) == {"title": "X"}
        assert base_module._stringified_value_schema(True) is True
        assert base_module._stringify_id_properties({"properties": {"id": True}}) == {"properties": {"id": True}}

    async def test_snowflake_json_is_string_and_python_is_int(self) -> None:
        """`SnowflakeIdStr` 仅 JSON 模式转字符串，内部链路保持 `int`（看非 `*_id` 字段名才看得见）。"""
        model = _SnowflakeContract(ref=9007199254740993, parent_id=7)

        assert model.model_dump()["ref"] == 9007199254740993
        assert '"ref":"9007199254740993"' in model.model_dump_json()
        assert '"parent_id":"7"' in model.model_dump_json()
        assert _SnowflakeContract(ref="9").ref == 9


class TestMasking(UnitCase):
    """敏感字段掩码：声明 → 递归掩码；未注入掩码器 / 未声明 → 直通。"""

    async def test_passthrough_without_masker(self) -> None:
        """未注入掩码器时直通（脱敏未接入的环境行为与既有实现一致）。"""

        class _Phone(BaseSchema):
            masked_fields: ClassVar[MaskedFields] = ConcurrentStableSet[str]({"phone"})
            phone: str

        assert _Phone(phone="13800000000").model_dump()["phone"] == "13800000000"

    async def test_passthrough_without_declaration(self) -> None:
        """无声明字段时直通（即便注入了掩码器）。"""
        token = set_current_masker(_real_masker())
        try:
            assert _IdContract(id=1, name="x").model_dump()["name"] == "x"
        finally:
            reset_current_masker(token)

    async def test_declared_scalar_is_masked(self) -> None:
        """声明字段按策略掩码：集合写法（字段名同名内置策略）走 `phone` 规则。"""

        class _Phone(BaseSchema):
            masked_fields: ClassVar[MaskedFields] = ConcurrentStableSet[str]({"phone"})
            phone: str

        token = set_current_masker(_real_masker())
        try:
            assert _Phone(phone="13800000000").model_dump()["phone"] == "138****0000"
        finally:
            reset_current_masker(token)

    async def test_mapping_declaration_carries_strategy(self) -> None:
        """映射写法（字段 → 策略）显式指定策略，非内置字段名同样被掩码。"""

        class _Secret(BaseSchema):
            masked_fields: ClassVar[MaskedFields] = ConcurrentStableDict[str, str]({"secret": "custom"})
            secret: str

        token = set_current_masker(_real_masker())
        try:
            assert _Secret(secret="abcdef").model_dump()["secret"] == "***"
        finally:
            reset_current_masker(token)

    async def test_sequence_of_declared_field_masks_every_element(self) -> None:
        """声明字段是列表时逐元素掩码（列表退化成「只看字段名」会把元素原样放过）。"""

        class _Phones(BaseSchema):
            masked_fields: ClassVar[MaskedFields] = ConcurrentStableSet[str]({"phone"})
            phone: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION]

        token = set_current_masker(_real_masker())
        try:
            dumped = _Phones(phone=["13800000000", "13900000000"]).model_dump()
            phone = cast("ConcurrentStableList[str]", dumped["phone"])

            assert isinstance(phone, ConcurrentStableList)
            assert list(phone) == ["138****0000", "139****0000"]
        finally:
            reset_current_masker(token)

    async def test_opaque_containers_keep_their_type(self) -> None:
        """列表 / 冻结集合 / 集合形态的声明字段：掩码后容器类型保持（不静默换容器）。"""

        class _Opaque(BaseSchema):
            masked_fields: ClassVar[MaskedFields] = ConcurrentStableSet[str]({"phone"})
            phone: object = None

        token = set_current_masker(_real_masker())
        try:
            plain_list = _Opaque(phone=["13800000000"]).model_dump()["phone"]
            assert isinstance(plain_list, list)
            assert plain_list == ["138****0000"]

            frozen = _Opaque(phone=frozenset({"13800000000"})).model_dump()["phone"]
            assert isinstance(frozen, frozenset)
            assert frozen == frozenset({"138****0000"})

            plain_set = _Opaque(phone={"13800000000"}).model_dump()["phone"]
            assert isinstance(plain_set, set)
            assert plain_set == {"138****0000"}

            stable_set = cast(
                "ConcurrentStableSet[str]",
                _Opaque(phone=ConcurrentStableSet[str]({"13800000000"})).model_dump()["phone"],
            )
            assert isinstance(stable_set, ConcurrentStableSet)
            assert list(stable_set) == ["138****0000"]
        finally:
            reset_current_masker(token)

    async def test_tuple_sequence_keeps_tuple(self) -> None:
        """元组形态掩码后仍是元组（该形态在序列化链上已先转 list，故直接调掩码函数验证）。"""
        masked = base_module._normalize_masked_fields(ConcurrentStableSet[str]({"phone"}))
        result = base_module._mask_sequence(masked, "phone", ("13800000000",), _real_masker(), 0)

        assert result == ("138****0000",)
        assert isinstance(result, tuple)

    async def test_nested_mapping_is_masked_and_keeps_type(self) -> None:
        """嵌套映射继续下钻：契约映射类保持集合类，内置字典仍是内置字典。"""

        class _Nested(BaseSchema):
            masked_fields: ClassVar[MaskedFields] = ConcurrentStableSet[str]({"phone"})
            label: str = "x"
            contract: Annotated[ConcurrentStableDict[str, object], CONTRACT_COLLECTION]
            plain: object = None

        token = set_current_masker(_real_masker())
        try:
            model = _Nested(contract={"phone": "13800000000"}, plain={"phone": "13800000000"})
            dumped = model.model_dump()

            assert isinstance(dumped["contract"], ConcurrentStableDict)
            assert dumped["contract"]["phone"] == "138****0000"
            assert type(dumped["plain"]) is dict
            assert dumped["plain"]["phone"] == "138****0000"
            assert dumped["label"] == "x"
        finally:
            reset_current_masker(token)

    async def test_depth_limit_stops_recursion(self) -> None:
        """嵌套超过深度上限即停止下钻（防深层 / 循环结构拖垮序列化）。"""

        class _Deep(BaseSchema):
            masked_fields: ClassVar[MaskedFields] = ConcurrentStableSet[str]({"phone"})
            payload: object = None

        token = set_current_masker(_real_masker())
        try:
            deep_mapping = _Deep(payload={"a": {"b": {"c": {"d": {"phone": "13800000000"}}}}}).model_dump()
            assert deep_mapping["payload"]["a"]["b"]["c"]["d"]["phone"] == "13800000000"

            deep_sequence = _Deep(payload={"a": {"b": {"c": ["13800000000"]}}}).model_dump()
            assert deep_sequence["payload"]["a"]["b"]["c"] == ["13800000000"]
        finally:
            reset_current_masker(token)


class TestBaseSchemaConfig(UnitCase):
    """基类配置：属性校验、去空白、禁多余字段（请求体契约的唯一口径）。"""

    async def test_strip_whitespace_and_forbid_extra(self) -> None:
        """字符串去首尾空白；多余字段一律拒绝（默认忽略会让拼错的字段静默丢失）。"""
        assert _IdContract(id=1, name="  x  ").name == "x"
        with pytest.raises(Exception, match="Extra inputs are not permitted"):
            _IdContract.model_validate({"id": 1, "unknown": 1})

    async def test_from_attributes_allows_orm_objects(self) -> None:
        """`from_attributes` 打开：响应模型可直接吃 ORM / 实体对象。"""

        class _Row:
            def __init__(self) -> None:
                self.id = 5
                self.owner_id = None
                self.name = "row"

        assert _IdContract.model_validate(_Row()).id == 5

    async def test_empty_model_serialization_schema_keeps_object_shape(self) -> None:
        """无字段模型在序列化模式下仍是对象（不塌陷成 `any`）。"""

        class _Empty(BaseSchema):
            pass

        assert _Empty.model_json_schema(mode="serialization")["type"] == "object"

    async def test_any_typed_id_keeps_open_schema(self) -> None:
        """`id: Any` 的字段 schema 无类型约束，字符串化改写不误加 `type`。"""

        class _AnyId(BaseSchema):
            id: Any = None

        assert _AnyId.model_json_schema(mode="serialization")["properties"]["id"] == {"default": None, "title": "Id"}
