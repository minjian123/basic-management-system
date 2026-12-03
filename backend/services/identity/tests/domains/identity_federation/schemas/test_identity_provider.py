"""外部 IdP 配置管理面契约：字段边界、缺省值与非法值拒收。

契约是**写入口的第一道闸**：`idp_key` 形态由请求契约拦（非法即 10001 参数错误），
而 `type` / `status` 的语义校验在服务层（20064）——两侧分工不同，逐项钉住。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict
from bms_identity.domains.identity_federation.schemas.identity_provider import (
    IdpProviderCreateRequest,
    IdpProviderItem,
    IdpProviderStatusRequest,
    IdpProviderTestRequest,
    IdpProviderTestResult,
    IdpProviderUpdateRequest,
)
from tests_support.service_cases import ServiceUnitCase

# 契约用例以「缺必填 / 多传字段」为断言对象，构造期报错即预期。
# pyright: reportCallIssue=false

pytestmark = pytest.mark.kiwi_id(3477)


class TestProviderItem(ServiceUnitCase):
    """列表 / 详情项（`config` 已脱敏）。"""

    async def test_defaults_and_snowflake_serialization(self) -> None:
        """可选字段有缺省值，主键按十进制字符串出。"""
        item = IdpProviderItem(id=7, name="企业微信", idp_key="wecom", type="wecom", status="enabled")

        assert item.icon == ""
        assert dict(item.config) == {}
        assert item.secret_configured is False
        assert item.sort == 0
        assert item.model_dump(mode="json")["id"] == "7"

    async def test_accepts_config_object(self) -> None:
        """脱敏后的配置对象按原样承载（键值不做二次校验）。"""
        config: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"client_id": "abc", "client_secret_ref": "env:***"}
        )

        item = IdpProviderItem(
            id=1, name="x", idp_key="x", type="oidc", status="enabled", config=config, secret_configured=True
        )

        assert dict(item.config)["client_secret_ref"] == "env:***"
        assert item.secret_configured is True

    async def test_extra_field_rejected(self) -> None:
        """契约禁止多余字段（防前端把明文密钥塞进响应契约）。"""
        with pytest.raises(ValidationError):
            IdpProviderItem(id=1, name="x", idp_key="x", type="oidc", status="enabled", secret="plain")


class TestCreateRequest(ServiceUnitCase):
    """新建请求。"""

    async def test_defaults(self) -> None:
        """名称 / 标识 / 类型必填，其余取缺省。"""
        request = IdpProviderCreateRequest(name="统一认证", idp_key="corp-oidc", type="oidc")

        assert request.icon == ""
        assert dict(request.config) == {}
        assert request.status == "enabled"
        assert request.sort == 0

    @pytest.mark.parametrize("idp_key", ["Corp", "corp.oidc", "corp oidc", "_corp", "corp/"])
    async def test_idp_key_pattern(self, idp_key: str) -> None:
        """标识只接受小写字母 / 数字开头，允许 `-` / `_`（路由参数形态）。"""
        with pytest.raises(ValidationError):
            IdpProviderCreateRequest(name="x", idp_key=idp_key, type="oidc")

    async def test_idp_key_length_limit(self) -> None:
        """标识上限 64（与数据库列宽一致）。"""
        assert IdpProviderCreateRequest(name="x", idp_key="a" * 64, type="oidc").idp_key == "a" * 64
        with pytest.raises(ValidationError):
            IdpProviderCreateRequest(name="x", idp_key="a" * 65, type="oidc")

    async def test_blank_name_rejected(self) -> None:
        """名称去空白后为空即拒（`str_strip_whitespace` 生效）。"""
        with pytest.raises(ValidationError):
            IdpProviderCreateRequest(name="   ", idp_key="x", type="oidc")

    async def test_name_length_limit(self) -> None:
        """名称上限 64（登录页入口文案）。"""
        with pytest.raises(ValidationError):
            IdpProviderCreateRequest(name="名" * 65, idp_key="x", type="oidc")


class TestUpdateRequest(ServiceUnitCase):
    """修改请求（局部更新，全可选）。"""

    async def test_all_optional(self) -> None:
        """五项全空是合法请求（服务层按 None 跳过）。"""
        request = IdpProviderUpdateRequest()

        assert request.name is None
        assert request.icon is None
        assert request.config is None
        assert request.sort is None

    async def test_blank_name_rejected(self) -> None:
        """显式改名时不得为空白串。"""
        with pytest.raises(ValidationError):
            IdpProviderUpdateRequest(name=" ")


class TestStatusAndTestContracts(ServiceUnitCase):
    """启停与连通性测试契约。"""

    async def test_status_requires_value(self) -> None:
        """状态必填（语义取值由服务层判 20064）。"""
        assert IdpProviderStatusRequest(status="disabled").status == "disabled"
        with pytest.raises(ValidationError):
            IdpProviderStatusRequest()

    async def test_test_request_defaults(self) -> None:
        """草稿测试的类型必填，标识可占位。"""
        request = IdpProviderTestRequest(type="cas")

        assert request.idp_key == "draft"
        assert dict(request.config) == {}
        with pytest.raises(ValidationError):
            IdpProviderTestRequest()

    async def test_test_result_defaults(self) -> None:
        """结果只要求 `reachable`，诊断字段可空。"""
        result = IdpProviderTestResult(reachable=True)

        assert result.protocol == ""
        assert result.status is None
        assert result.detail == ""
