"""布局与字段属性管理端点（Kiwi 3169）：三层列示、整份覆盖保存、按主键恢复默认。

读写端点分别挂 `formdesign:query` / `formdesign:manage`（系统管理员身份豁免逐码校验）；
`scope=platform` 的写操作再判平台超管。本用例造本用例专属业务码与表单，经装配态应用打端点。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from tests_support.cases import PlatformDualSessionCase

pytestmark = pytest.mark.kiwi_id(3169)

_LAYOUTS_PATH = "/api/v1/form-design/layouts"
_ATTRS_PATH = "/api/v1/form-design/attrs"


def _layout_body(*keys: str) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
    """构造布局分区字段引用清单。

    Args:
        *keys: 字段键。

    Returns:
        ConcurrentStableList[ConcurrentStableDict[str, object]]: 字段引用。
    """
    return ConcurrentStableList(ConcurrentStableDict({"key": key}) for key in keys)


def _layout_payload(form_code: str, *, scope: str = "tenant", keys: ConcurrentStableList[str] | None = None) -> object:
    """构造保存布局的请求体。

    Args:
        form_code: 表单标识。
        scope: 层级。
        keys: 分区内字段键（None 表示空分区）。

    Returns:
        dict[str, object]: 请求体。
    """
    field_keys = keys if keys is not None else ConcurrentStableList()
    return {
        "form_code": form_code,
        "scope": scope,
        "role_id": 0,
        "layout_config": {
            "main": {
                "sections": [
                    {
                        "key": "s1",
                        "title": "基本信息",
                        "columns": 2,
                        "fields": [dict(item) for item in _layout_body(*list(field_keys))],
                    }
                ]
            }
        },
    }


class TestLayoutsEndpoint(PlatformDualSessionCase):
    """布局读写端点。"""

    async def test_list_levels(self) -> None:
        """三层列示：已配置层级、布局行与属性行都随响应。"""
        form_code, _form_id = await self.create_customizable_form(
            suffix="lay", field_suffixes=ConcurrentStableFrozenList(("a",))
        )
        await self.create_form_layout(form_code=form_code, scope="tenant")
        await self.create_form_field_attr(form_code=form_code, field_key=self.slug("a"))

        response = await self.http.get(_LAYOUTS_PATH, params={"form_code": form_code})

        payload = response.json()["data"]
        assert response.status_code == 200
        assert payload["levels"] == ["tenant"]
        assert payload["layouts"][0]["scope"] == "tenant"
        assert payload["attrs"][0]["field_key"] == self.slug("a")

    async def test_list_requires_customizable_form(self) -> None:
        """业务码不可定制时 404 + 40401。"""
        response = await self.http.get(_LAYOUTS_PATH, params={"form_code": self.slug("absent")})

        assert response.status_code == 404
        assert response.json()["code"] == 40401

    async def test_list_levels_deduplicates_scope(self) -> None:
        """同层级多行（角色视图多份）时 `levels` 只列一次。"""
        form_code, _form_id = await self.create_customizable_form(suffix="lay5")
        await self.create_form_layout(form_code=form_code, scope="tenant")
        await self.create_form_layout(form_code=form_code, scope="role", role_id=1)
        await self.create_form_layout(form_code=form_code, scope="role", role_id=2)

        response = await self.http.get(_LAYOUTS_PATH, params={"form_code": form_code})

        assert response.json()["data"]["levels"] == ["role", "tenant"]

    async def test_save_layout(self) -> None:
        """整份覆盖保存租户层布局并回主键。"""
        form_code, _form_id = await self.create_customizable_form(
            suffix="lay2", field_suffixes=ConcurrentStableFrozenList(("a",))
        )

        response = await self.http.put(
            _LAYOUTS_PATH, json=_layout_payload(form_code, keys=ConcurrentStableList((self.slug("a"),)))
        )

        payload = response.json()["data"]
        assert response.status_code == 200
        assert payload["applied"] is True
        assert payload["scope"] == "tenant"

    async def test_save_platform_layer_requires_admin(self) -> None:
        """平台层级写操作对非超管身份返回 30001。"""
        form_code, _form_id = await self.create_customizable_form(suffix="lay3")

        response = await self.http.put(_LAYOUTS_PATH, json=_layout_payload(form_code, scope="platform"))

        assert response.json()["code"] == 30001

    async def test_delete_layout_rejects_bad_id(self) -> None:
        """主键形态非法时 10001。"""
        response = await self.http.delete(f"{_LAYOUTS_PATH}/not-a-number")

        assert response.json()["code"] == 10001

    async def test_delete_layout_missing(self) -> None:
        """主键不存在时 404 + 10002。"""
        response = await self.http.delete(f"{_LAYOUTS_PATH}/9000000000000000001")

        assert response.status_code == 404
        assert response.json()["code"] == 10002

    async def test_delete_layout_restores_default(self) -> None:
        """删本层后回退下一级（删到既有行时 applied 为真）。"""
        form_code, _form_id = await self.create_customizable_form(suffix="lay4")
        row = await self.create_form_layout(form_code=form_code, scope="tenant")

        response = await self.http.delete(f"{_LAYOUTS_PATH}/{int(row.id)}")

        assert response.json()["data"]["applied"] is True


class TestAttrsEndpoint(PlatformDualSessionCase):
    """字段属性端点。"""

    async def test_save_attrs(self) -> None:
        """整份覆盖保存属性并回层级首个属性行主键。"""
        form_code, _form_id = await self.create_customizable_form(
            suffix="atr", field_suffixes=ConcurrentStableFrozenList(("a",))
        )

        response = await self.http.put(
            _ATTRS_PATH,
            json={
                "form_code": form_code,
                "scope": "tenant",
                "role_id": 0,
                "fields": [
                    {"field_key": self.slug("a"), "field_type": "input", "attrs": {"required": True}},
                ],
            },
        )

        payload = response.json()["data"]
        assert response.status_code == 200
        assert payload["applied"] is True
        assert payload["id"] != "0"

    async def test_save_empty_attrs_clears_level(self) -> None:
        """空清单即清空该层属性（回主键 0）。"""
        form_code, _form_id = await self.create_customizable_form(suffix="atr2")

        response = await self.http.put(
            _ATTRS_PATH,
            json={"form_code": form_code, "scope": "tenant", "role_id": 0, "fields": []},
        )

        assert response.json()["data"]["id"] == "0"

    async def test_delete_attrs_rejects_bad_id(self) -> None:
        """主键形态非法时 10001。"""
        response = await self.http.delete(f"{_ATTRS_PATH}/abc")

        assert response.json()["code"] == 10001

    async def test_delete_attrs_missing(self) -> None:
        """主键不存在时 404 + 10002。"""
        response = await self.http.delete(f"{_ATTRS_PATH}/9000000000000000002")

        assert response.status_code == 404
        assert response.json()["code"] == 10002

    async def test_delete_attrs_clears_level(self) -> None:
        """删本层属性（删到既有行时 applied 为真）。"""
        form_code, _form_id = await self.create_customizable_form(suffix="atr3")
        row = await self.create_form_field_attr(form_code=form_code, field_key=self.slug("a"))

        response = await self.http.delete(f"{_ATTRS_PATH}/{int(row.id)}")

        assert response.json()["data"]["applied"] is True
