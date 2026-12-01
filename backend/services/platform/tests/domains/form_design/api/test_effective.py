"""渲染路径与动态校验端点（Kiwi 3167）：登录即可访问的生效布局与校验自测。

两个端点都挂 `require_auth`（无权限码）：渲染路径按当前用户角色集解析布局并叠加字段权限，
校验端点与业务接口同源。本用例造「本用例专属业务码 + 表单 + 租户布局」，经真装配态应用打端点。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from tests_support.cases import PlatformDualSessionCase

pytestmark = pytest.mark.kiwi_id(3167)

_LAYOUT_PATH = "/api/v1/forms/{form_code}/layout-effective"
_VALIDATE_PATH = "/api/v1/forms/{form_code}/validate"


def _layout_config(*keys: str) -> ConcurrentStableDict[str, object]:
    """构造一份最小布局配置。

    Args:
        *keys: 分区内字段键。

    Returns:
        ConcurrentStableDict[str, object]: 布局配置。
    """
    return ConcurrentStableDict(
        {
            "main": ConcurrentStableDict(
                {
                    "sections": ConcurrentStableList(
                        (
                            ConcurrentStableDict(
                                {
                                    "key": "s1",
                                    "title": "基本信息",
                                    "columns": 2,
                                    "fields": ConcurrentStableList(ConcurrentStableDict({"key": key}) for key in keys),
                                }
                            ),
                        )
                    )
                }
            )
        }
    )


class TestLayoutEffectiveEndpoint(PlatformDualSessionCase):
    """生效布局端点。"""

    async def test_tenant_layer_hit(self) -> None:
        """租户覆盖命中时下发该层布局，来源与只读标记随响应。"""
        form_code, _form_id = await self.create_customizable_form(
            suffix="eff", field_suffixes=ConcurrentStableFrozenList(("eff",))
        )
        field_key = self.slug("eff")
        await self.create_form_layout(form_code=form_code, scope="tenant", layout_config=_layout_config(field_key))

        response = await self.http.get(_LAYOUT_PATH.format(form_code=form_code))

        payload = response.json()
        assert response.status_code == 200
        assert payload["data"]["source"] == "tenant"
        assert payload["data"]["readonly"] is True
        assert [item["key"] for item in payload["data"]["fields"]] == [field_key]

    async def test_empty_fallback(self) -> None:
        """无任何层级配置时回空栅格（回退标记为真、来源 empty）。"""
        form_code, _form_id = await self.create_customizable_form(suffix="eff2")

        response = await self.http.get(_LAYOUT_PATH.format(form_code=form_code))

        payload = response.json()
        assert payload["data"]["source"] == "empty"
        assert payload["data"]["fallback"] is True

    async def test_unknown_form_returns_404(self) -> None:
        """业务码不可定制时按 404 + 40401 返回。"""
        response = await self.http.get(_LAYOUT_PATH.format(form_code=self.slug("absent")))

        assert response.status_code == 404
        assert response.json()["code"] == 40401

    async def test_permission_narrowing_and_option_snapshot(self) -> None:
        """字段权限收窄（隐藏字段剔除 + 权限标记）与枚举字段选项集快照一次下发。"""
        form_code = self.slug("narrow")
        business_id = await self.create_business(suffix="narrow", code=form_code)
        form = await self.create_form(business_id=business_id)
        secret = await self.create_field(form_id=int(form.id), suffix="secret", key=self.slug("secret"))
        await self.create_field(form_id=int(form.id), suffix="kind", key=self.slug("kind"))
        role = await self.create_role(suffix="narrow")
        await self.create_user_role(role_id=int(role.id), user_id=1001)
        await self.create_role_field(
            role_id=int(role.id),
            form_id=int(form.id),
            field_id=int(secret.id),
            visible=False,
            editable=True,
        )
        await self.create_form_field_attr(
            form_code=form_code,
            field_key=self.slug("kind"),
            attrs={"optionSetKey": "bms.tenant.status"},
        )

        response = await self.http.get(_LAYOUT_PATH.format(form_code=form_code))

        payload = response.json()["data"]
        assert self.slug("secret") not in {item["key"] for item in payload["fields"]}
        assert payload["permissions"][self.slug("secret")] == {"visible": False, "editable": True}
        assert [item["option_set_key"] for item in payload["option_sets"]] == ["bms.tenant.status"]


class TestValidateEndpoint(PlatformDualSessionCase):
    """动态校验端点。"""

    async def test_passes_without_config(self) -> None:
        """无布局 / 属性配置时完全放行。"""
        form_code, _form_id = await self.create_customizable_form(suffix="val")

        response = await self.http.post(_VALIDATE_PATH.format(form_code=form_code), json={"values": {}})

        payload = response.json()
        assert response.status_code == 200
        assert payload["data"] == {"valid": True, "errors": []}

    async def test_reports_required_error(self) -> None:
        """必填缺失时回字段级错误（field_key + rule）。"""
        form_code, _form_id = await self.create_customizable_form(
            suffix="val2", field_suffixes=ConcurrentStableFrozenList(("name",))
        )
        field_key = self.slug("name")
        await self.create_form_field_attr(form_code=form_code, field_key=field_key, attrs={"required": True})

        response = await self.http.post(_VALIDATE_PATH.format(form_code=form_code), json={"values": {}})

        payload = response.json()
        assert payload["data"]["valid"] is False
        assert [(item["field_key"], item["rule"]) for item in payload["data"]["errors"]] == [(field_key, "required")]

    async def test_passes_when_value_provided(self) -> None:
        """提供值后校验通过（与业务接口同源规则）。"""
        form_code, _form_id = await self.create_customizable_form(
            suffix="val3", field_suffixes=ConcurrentStableFrozenList(("name",))
        )
        field_key = self.slug("name")
        await self.create_form_field_attr(form_code=form_code, field_key=field_key, attrs={"required": True})

        response = await self.http.post(
            _VALIDATE_PATH.format(form_code=form_code), json={"values": {field_key: "有值"}}
        )

        assert response.json()["data"]["valid"] is True
