"""菜单表单契约（Kiwi 3298）：请求与响应模型的边界、默认值与树形递归。

契约口径（《后端开发规范》契约章）：`extra="forbid"` 拒未知字段；雪花主键**入参接受数字字符串、
JSON 输出字符串、内部 `int`**；集合字段一律带 `default_factory`（不共享实例）；递归模型在模块
末尾 `model_rebuild()` 后可直接解析嵌套。
"""

# pyright: reportCallIssue=false, reportArgumentType=false
# 理由：负向契约用例故意省略 / 越界必填字段；请求载荷用 dict 字面量按需覆盖后展开，
# 静态层无法推断展开后的键类型。

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.menu_form.schemas.menu import (
    ButtonCreateRequest,
    ButtonItem,
    ButtonUpdateRequest,
    FieldCreateRequest,
    FieldItem,
    FieldUpdateRequest,
    FormCreateRequest,
    FormItem,
    FormUpdateRequest,
    MenuCreateRequest,
    MenuItem,
    MenuTree,
    MenuUpdateRequest,
    MyMenuButton,
    MyMenuField,
    MyMenuForm,
    MyMenuNode,
    MyMenuResponse,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3298)

_NAMES: ConcurrentStableDict[str, str] = ConcurrentStableDict({"zh-CN": "测试菜单"})
_NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _menu_kwargs(**overrides: object):
    """菜单请求的合法载荷（按需覆盖单项）。"""
    payload = {
        "parent_id": 0,
        "path": "/demo",
        "component": "demo/index",
        "icon": "custom:demo",
        "sort": 1,
        "hidden": False,
        "status": "enabled",
        "help_key": None,
        "i18n": _NAMES,
    }
    payload.update(overrides)
    return payload


def _menu_item(**overrides: object) -> MenuItem:
    """菜单响应行的最小合法实例。"""
    payload = {
        "id": 1,
        "parent_id": 0,
        "name": "测试菜单",
        "path": "/demo",
        "component": None,
        "icon": None,
        "sort": 0,
        "hidden": False,
        "status": "enabled",
        "help_key": None,
        "i18n": _NAMES,
    }
    payload.update(overrides)
    return MenuItem(**payload)


class TestMenuRequests(PlatformUnitCase):
    """菜单请求模型。"""

    async def test_create_defaults_and_string_id(self) -> None:
        """缺省值生效：`parent_id` 接受数字字符串并转 `int`，`hidden` 默认 False。"""
        payload = _menu_kwargs(parent_id="12")
        payload.pop("hidden")
        request = MenuCreateRequest(**payload)  # type: ignore[arg-type]

        assert request.parent_id == 12
        assert request.hidden is False

    async def test_create_rejects_bad_status_and_unknown_field(self) -> None:
        """状态取值域外与未知字段一律拒。"""
        with pytest.raises(ValidationError):
            MenuCreateRequest(**_menu_kwargs(status="paused"))
        with pytest.raises(ValidationError):
            MenuCreateRequest(**{**_menu_kwargs(), "unknown": 1})

    async def test_create_rejects_blank_path_and_overlong_icon(self) -> None:
        """路径空串与图标超长拒（长度边界）。"""
        with pytest.raises(ValidationError):
            MenuCreateRequest(**_menu_kwargs(path=""))
        with pytest.raises(ValidationError):
            MenuCreateRequest(**_menu_kwargs(icon="x" * 65))

    async def test_create_requires_i18n(self) -> None:
        """多语言映射必填。"""
        payload = _menu_kwargs()
        payload.pop("i18n")
        with pytest.raises(ValidationError):
            MenuCreateRequest(**payload)  # type: ignore[arg-type]

    async def test_update_requires_parent_and_i18n(self) -> None:
        """更新请求缺少 `parent_id` / `i18n` 即拒（整体替换语义）。"""
        payload = _menu_kwargs()
        payload.pop("parent_id")
        with pytest.raises(ValidationError):
            MenuUpdateRequest(**payload)  # type: ignore[arg-type]
        payload = _menu_kwargs()
        payload.pop("i18n")
        with pytest.raises(ValidationError):
            MenuUpdateRequest(**payload)  # type: ignore[arg-type]

    async def test_string_ids_are_trimmed(self) -> None:
        """字符串字段去首尾空白（`str_strip_whitespace`）。"""
        request = MenuCreateRequest(**_menu_kwargs(path="  /trimmed  "))

        assert request.path == "/trimmed"


class TestFormRequests(PlatformUnitCase):
    """表单请求模型。"""

    async def test_menu_ids_default_empty_and_not_shared(self) -> None:
        """`menu_ids` 默认空清单，且两次构造不共享实例。"""
        first = FormCreateRequest(business_id=1)
        second = FormCreateRequest(business_id=2)

        assert list(first.menu_ids) == []
        assert first.menu_ids is not second.menu_ids

    async def test_business_id_must_be_positive(self) -> None:
        """业务码主键必须为正。"""
        with pytest.raises(ValidationError):
            FormCreateRequest(business_id=0)

    async def test_menu_ids_accept_string_items(self) -> None:
        """`menu_ids` 内的数字字符串转 `int`（雪花主键契约）。"""
        request = FormCreateRequest(business_id=1, menu_ids=ConcurrentStableList(["3", "4"]))  # type: ignore[list-item]

        assert list(request.menu_ids) == [3, 4]

    async def test_update_keeps_full_replacement_semantics(self) -> None:
        """更新请求的 `menu_ids` 可为空（空 = 解除全部入口）。"""
        request = FormUpdateRequest(business_id=1, menu_ids=ConcurrentStableList())

        assert list(request.menu_ids) == []


class TestButtonAndFieldRequests(PlatformUnitCase):
    """按钮与字段请求模型。"""

    async def test_button_accepts_two_types_only(self) -> None:
        """按钮形态取值域只有 toolbar / interface。"""
        request = ButtonCreateRequest(form_id=1, permission_id=2, name="保存", type="interface")

        assert request.type == "interface"
        with pytest.raises(ValidationError):
            ButtonCreateRequest(form_id=1, permission_id=2, name="保存", type="link")

    async def test_button_name_bounds(self) -> None:
        """按钮名长度边界（1~128）。"""
        with pytest.raises(ValidationError):
            ButtonCreateRequest(form_id=1, permission_id=2, name="")
        with pytest.raises(ValidationError):
            ButtonCreateRequest(form_id=1, permission_id=2, name="x" * 129)

    async def test_update_requests_have_no_owner_fields(self) -> None:
        """更新请求不带归属字段（归属不可改：按钮不带 `form_id`、字段不带 `form_id` / `field_key`）。"""
        assert "form_id" not in ButtonUpdateRequest.model_fields
        assert "form_id" not in FieldUpdateRequest.model_fields
        assert "field_key" not in FieldUpdateRequest.model_fields

    async def test_field_key_and_type_bounds(self) -> None:
        """字段键 1~64、字段类型 1~32。"""
        with pytest.raises(ValidationError):
            FieldCreateRequest(form_id=1, field_key="", type="input", i18n=_NAMES)
        with pytest.raises(ValidationError):
            FieldCreateRequest(form_id=1, field_key="k", type="x" * 33, i18n=_NAMES)

    async def test_field_i18n_required(self) -> None:
        """字段多语言映射必填。"""
        payload = {"form_id": 1, "field_key": "k", "type": "input"}
        with pytest.raises(ValidationError):
            FieldCreateRequest(**payload)


class TestMenuResponses(PlatformUnitCase):
    """菜单与表单响应模型。"""

    async def test_menu_item_children_default_empty(self) -> None:
        """子节点默认空清单且不共享。"""
        first = _menu_item()
        second = _menu_item()

        assert list(first.children) == []
        assert first.children is not second.children

    async def test_menu_tree_nests_recursively(self) -> None:
        """树形递归：子节点可再嵌孙节点（`model_rebuild` 后直接解析）。"""
        leaf = _menu_item(id=3, parent_id=2)
        middle = _menu_item(id=2, parent_id=1, children=ConcurrentStableList([leaf]))
        root = _menu_item(id=1, children=ConcurrentStableList([middle]))

        tree = MenuTree(items=ConcurrentStableList([root]))

        assert tree.items[0].children[0].children[0].id == 3

    async def test_menu_item_serializes_ids_as_strings(self) -> None:
        """JSON 模式主键输出字符串（126 位雪花超出 JS 安全整数）。"""
        dumped = _menu_item().model_dump(mode="json")

        assert dumped["id"] == "1"
        assert dumped["parent_id"] == "0"

    async def test_form_item_requires_timestamps(self) -> None:
        """表单行的创建 / 更新时间必填。"""
        with pytest.raises(ValidationError):
            FormItem(
                id=1, menu_ids=ConcurrentStableList(), business_id=2, component=None, status="enabled", help_key=None
            )
        item = FormItem(
            id=1,
            menu_ids=ConcurrentStableList(),
            business_id=2,
            component=None,
            status="enabled",
            help_key=None,
            created_at=_NOW,
            updated_at=_NOW,
        )

        assert list(item.menu_ids) == []

    async def test_button_and_field_items_require_owner(self) -> None:
        """按钮 / 字段行的所属表单主键必填（响应契约字段名仍是 `form_id`）。"""
        button = ButtonItem(
            id=1,
            form_id=2,
            permission_id=3,
            name="保存",
            type="toolbar",
            sort=0,
            status="enabled",
            help_key=None,
        )
        field = FieldItem(
            id=1,
            form_id=2,
            field_key="k",
            name="字段",
            type="input",
            sort=0,
            status="enabled",
            help_key=None,
            i18n=_NAMES,
        )

        assert button.model_dump(mode="json")["form_id"] == "2"
        assert field.model_dump(mode="json")["form_id"] == "2"


class TestMyMenuContracts(PlatformUnitCase):
    """动态菜单嵌套契约。"""

    async def test_response_collections_default_empty(self) -> None:
        """权限码与菜单树默认空清单。"""
        response = MyMenuResponse(locale="zh-CN", version=1)

        assert list(response.permissions) == []
        assert list(response.menus) == []

    async def test_node_nests_forms_buttons_fields(self) -> None:
        """节点 → 表单元数据 → 按钮 / 字段三层嵌套可解析。"""
        button = MyMenuButton(
            id=1,
            permission_id=2,
            permission_code="demo:create",
            name="新建",
            type="toolbar",
            sort=0,
            visible=True,
            help_key=None,
        )
        field = MyMenuField(
            id=1,
            field_key="k",
            name="字段",
            type="input",
            sort=0,
            visible=True,
            editable=False,
            help_key=None,
        )
        form = MyMenuForm(
            id=1,
            menu_id=2,
            business_id=3,
            business_code="demo",
            component=None,
            help_key=None,
            buttons=ConcurrentStableList([button]),
            fields=ConcurrentStableList([field]),
        )
        node = MyMenuNode(
            id=2,
            parent_id=0,
            name="菜单",
            path="/demo",
            component=None,
            icon=None,
            sort=0,
            hidden=False,
            help_key=None,
            forms=ConcurrentStableList([form]),
        )

        assert node.forms[0].buttons[0].visible is True
        assert node.forms[0].fields[0].editable is False

    async def test_button_visible_and_help_key_can_be_empty(self) -> None:
        """按钮的 `help_key` 可为空（未登记锚点即不显示帮助按钮），但字段本身必填。"""
        button = MyMenuButton(
            id=1,
            permission_id=2,
            permission_code="demo:query",
            name="查询",
            type="toolbar",
            sort=0,
            visible=False,
            help_key=None,
        )

        assert button.help_key is None
        with pytest.raises(ValidationError):
            MyMenuButton(
                id=1,
                permission_id=2,
                permission_code="demo:query",
                name="查询",
                type="toolbar",
                sort=0,
                visible=False,
            )
