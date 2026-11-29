"""选项集 → 公开契约派生（Kiwi 2777）：`enum` / `x-extensible-enum`、组件生成与标记清理。

为什么钉住：契约导出的值域决定前端类型的可选值集合——闭集写成可增长会让前端漏掉「新增值即破坏性
变更」的告警，可增长写成闭集会在加值时让客户端校验失败。标记位 `optionSetKey` 必须在改写后移除，
否则会以未知键泄漏进公开契约。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.optionset.base import BaseOptionSet, OptionItem
from bms_core.optionset.contract import apply_option_set_contracts
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2777)


class _Set(BaseOptionSet):
    """最小选项集（可配置契约组件名与可增长标记）。"""

    auto_register = False

    def __init__(
        self,
        option_set_key: str,
        values: ConcurrentStableList[str],
        *,
        contract_name: str | None = None,
        extensible: bool = False,
    ) -> None:
        self._key = option_set_key
        self._values = values
        self.contract_name = contract_name
        self.extensible = extensible

    @property
    def key(self) -> str:
        """选项集标识。"""
        return self._key

    def describe(self) -> str:
        """元信息描述。"""
        return self._key

    def items(self) -> ConcurrentStableList[OptionItem]:
        """条目清单。"""
        return ConcurrentStableList(OptionItem(value=value, label=value) for value in self._values)

    def get(self, value: str) -> OptionItem | None:
        """按值取条目。"""
        return next((item for item in self.items() if item.value == value), None)

    def validate_value(self, value: str) -> ConcurrentStableList[str]:
        """值域判定。"""
        return ConcurrentStableList() if self.get(value) is not None else ConcurrentStableList(["非法值"])


def _document(schemas: object) -> object:
    """构造最小契约文档。

    Args:
        schemas: `components.schemas` 内容。

    Returns:
        object: 契约文档。
    """
    return {"components": {"schemas": schemas}}


class TestGuards(UnitCase):
    """结构不合法时原样返回（不抛错、不改写）。"""

    async def test_non_mapping_root(self) -> None:
        """根不是对象时直接返回。"""
        document: object = ["not-a-mapping"]
        apply_option_set_contracts(document, ConcurrentStableList(()))

        assert document == ["not-a-mapping"]

    async def test_missing_components_or_schemas(self) -> None:
        """缺 components / schemas 时直接返回。"""
        no_components: object = {"paths": {}}
        apply_option_set_contracts(no_components, ConcurrentStableList(()))
        assert no_components == {"paths": {}}

        no_schemas: object = {"components": {}}
        apply_option_set_contracts(no_schemas, ConcurrentStableList(()))
        assert no_schemas == {"components": {}}

    async def test_schemas_is_not_dict(self) -> None:
        """`schemas` 不是普通对象时不改写。"""
        document: object = {"components": {"schemas": [1, 2]}}
        apply_option_set_contracts(document, ConcurrentStableList(()))

        assert document == {"components": {"schemas": [1, 2]}}


class TestRewrite(UnitCase):
    """值域改写：闭集 / 可增长 / 组件生成 / 未登记标记清理。"""

    async def test_closed_set_becomes_enum(self) -> None:
        """闭集写 `enum`。"""
        schemas: object = {"UserStatus": {"type": "string", "optionSetKey": "bms.user.status"}}

        apply_option_set_contracts(_document(schemas), ConcurrentStableList((_Set("bms.user.status", ("a", "b")),)))

        assert schemas["UserStatus"] == {"type": "string", "enum": ["a", "b"]}

    async def test_extensible_set_becomes_extensible_enum(self) -> None:
        """可增长写 `x-extensible-enum`。"""
        schemas: object = {"OrderState": {"type": "string", "optionSetKey": "bms.order.state"}}

        apply_option_set_contracts(
            _document(schemas),
            ConcurrentStableList((_Set("bms.order.state", ("new", "paid"), extensible=True),)),
        )

        assert schemas["OrderState"] == {"type": "string", "x-extensible-enum": ["new", "paid"]}

    async def test_named_component_is_generated_with_ref(self) -> None:
        """有契约组件名时生成独立组件并改为 `$ref`（描述保留）。"""
        schemas: object = {
            "UserStatus": {"type": "string", "description": "用户状态", "optionSetKey": "bms.user.status"}
        }

        apply_option_set_contracts(
            _document(schemas),
            ConcurrentStableList((_Set("bms.user.status", ("a",), contract_name="UserStatusEnum"),)),
        )

        assert schemas["UserStatus"] == {
            "$ref": "#/components/schemas/UserStatusEnum",
            "description": "用户状态",
        }
        assert schemas["UserStatusEnum"] == {"type": "string", "title": "UserStatusEnum", "enum": ["a"]}

    async def test_named_component_without_description(self) -> None:
        """无描述时只留 `$ref`。"""
        schemas: object = {"UserStatus": {"type": "string", "optionSetKey": "bms.user.status"}}

        apply_option_set_contracts(
            _document(schemas),
            ConcurrentStableList((_Set("bms.user.status", ("a",), contract_name="UserStatusEnum"),)),
        )

        assert schemas["UserStatus"] == {"$ref": "#/components/schemas/UserStatusEnum"}

    async def test_unregistered_marker_is_removed(self) -> None:
        """标记指向未登记选项集时移除标记且不写值域。"""
        schemas: object = {"X": {"type": "string", "optionSetKey": "bms.unknown"}}

        apply_option_set_contracts(_document(schemas), ConcurrentStableList(()))

        assert schemas["X"] == {"type": "string"}

    async def test_list_valued_schema_nodes_are_visited(self) -> None:
        """schema 值是数组时逐项递归（列表形态的组定义也能命中）。"""
        schemas: object = {"Group": [{"type": "string", "optionSetKey": "bms.user.status"}]}

        apply_option_set_contracts(
            _document(schemas), ConcurrentStableList((_Set("bms.user.status", ConcurrentStableList(("a",))),))
        )

        assert schemas["Group"][0] == {"type": "string", "enum": ["a"]}

    async def test_nested_objects_and_arrays_are_visited(self) -> None:
        """对象属性与数组元素里的标记都能命中。"""
        schemas: object = {
            "Payload": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "optionSetKey": "bms.user.status"},
                    "states": {"type": "array", "items": {"type": "string", "optionSetKey": "bms.order.state"}},
                },
            }
        }

        apply_option_set_contracts(
            _document(schemas),
            ConcurrentStableList((_Set("bms.user.status", ("a",)), _Set("bms.order.state", ("new",), extensible=True))),
        )

        properties = schemas["Payload"]["properties"]
        assert properties["status"]["enum"] == ["a"]
        assert properties["states"]["items"]["x-extensible-enum"] == ["new"]
