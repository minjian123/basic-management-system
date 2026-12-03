"""SSO 入口 / 回调与服务间概要契约：字段边界、缺省值与主键字符串化。

`PlatformProfile*` 三个契约是**服务间**（identity → platform）的只读口径：字段名与 platform 侧
内部端点一致，缺字段时按 `found=False` / `created=False` 语义回落，不得抛错。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_identity.domains.identity_federation.schemas.sso import (
    PlatformProfileResult,
    PlatformProfileUser,
    PlatformUserCreateResult,
    SsoAuthorizeInfo,
    SsoCallbackResult,
    SsoIdentityItem,
    SsoIdentityList,
    SsoProviderItem,
    SsoProviderList,
)
from tests_support.service_cases import ServiceUnitCase

# 契约用例以「缺必填」为断言对象，构造期报错即预期。
# pyright: reportCallIssue=false

pytestmark = pytest.mark.kiwi_id(3479)


class TestProviderContracts(ServiceUnitCase):
    """登录入口清单。"""

    async def test_item_defaults(self) -> None:
        """图标可空、排序缺省 0；协议类型必填（前端按类型选渲染方式）。"""
        item = SsoProviderItem(idp_key="corp-oidc", name="统一认证", type="oidc")

        assert item.icon == ""
        assert item.sort == 0
        with pytest.raises(ValidationError):
            SsoProviderItem(idp_key="x", name="n")  # pyright: ignore[reportCallIssue]  # 负向契约：缺必填

    async def test_list_defaults_empty(self) -> None:
        """缺省清单为空（无启用 IdP 时照常回响应）。"""
        assert list(SsoProviderList().items) == []

    async def test_authorize_info_requires_three(self) -> None:
        """授权信息三段必填（URL / 状态 / 有效期）。"""
        info = SsoAuthorizeInfo(authorize_url="https://idp.test/authorize?x=1", state="s", expires_in=300)

        assert info.expires_in == 300
        with pytest.raises(ValidationError):
            SsoAuthorizeInfo(authorize_url="u", state="s")

    async def test_callback_result_requires_tenant(self) -> None:
        """回调结果只回生效租户编码（会话经 cookie 下发）。"""
        assert SsoCallbackResult(tenant="demo").tenant == "demo"
        with pytest.raises(ValidationError):
            SsoCallbackResult()


class TestPlatformContracts(ServiceUnitCase):
    """platform 内部只读契约。"""

    async def test_profile_user_defaults(self) -> None:
        """语言 / 时区可空，状态缺省空串，强制改密缺省 False。"""
        user = PlatformProfileUser(id=1001, username="zhangsan", name="张三")

        assert user.status == ""
        assert user.locale is None
        assert user.timezone is None
        assert user.pwd_reset_required is False
        assert user.model_dump(mode="json")["id"] == "1001"

    async def test_profile_result_defaults(self) -> None:
        """未命中也走契约（`found=False`），不抛错。"""
        result = PlatformProfileResult()

        assert result.found is False
        assert result.user is None

    async def test_create_result_defaults(self) -> None:
        """撞名走 `created=False` + 原因，不抛错。"""
        result = PlatformUserCreateResult()

        assert result.created is False
        assert result.reason is None
        assert result.user is None

    async def test_create_result_carries_reason(self) -> None:
        """撞名原因按契约原样承载（JIT 据此换后缀重试）。"""
        result = PlatformUserCreateResult(created=False, reason="username_conflict")

        assert result.reason == "username_conflict"


class TestIdentityBindingContracts(ServiceUnitCase):
    """`sso:bind` 只读端点契约。"""

    async def test_item_serializes_tenant_id(self) -> None:
        """租户主键按十进制字符串出（雪花 id 不进 JSON 数字）。"""
        item = SsoIdentityItem(idp_key="1001:corp-oidc", external_id="sub-1", tenant_id=1001)

        dumped = item.model_dump(mode="json")
        assert dumped["tenant_id"] == "1001"
        assert dumped["idp_key"] == "1001:corp-oidc"

    async def test_list_defaults_empty(self) -> None:
        """无绑定返回空清单。"""
        assert list(SsoIdentityList().items) == []

    async def test_item_requires_all_three(self) -> None:
        """映射键 / 外部主体 / 租户主键三段必填。"""
        with pytest.raises(ValidationError):
            SsoIdentityItem(idp_key="k", external_id="e")  # pyright: ignore[reportCallIssue]  # 负向契约：缺必填
