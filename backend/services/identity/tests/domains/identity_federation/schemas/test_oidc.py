"""OIDC Provider 与客户端管理契约：字段边界、缺省值与集合形态。

两类契约混在一个模块里是因为它们同源于「BMS 兼作 IdP」：客户端注册走平台统一响应体，
而 token / userinfo 是**标准 OAuth2 JSON**（不带统一包装），字段口径必须分开钉。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_identity.domains.identity_federation.schemas.oidc import (
    ClientCreated,
    ClientCreateRequest,
    ClientItem,
    ClientSecretReset,
    ClientStatusRequest,
    ClientTokenRevoked,
    ClientUpdateRequest,
    ClientVerifyRequest,
    ClientVerifyResult,
    TokenResponse,
    UserInfoResponse,
)
from tests_support.service_cases import ServiceUnitCase

# 契约用例以「缺必填 / 多传字段」为断言对象，构造期报错即预期。
# pyright: reportCallIssue=false

pytestmark = pytest.mark.kiwi_id(3478)


class TestClientCreateRequest(ServiceUnitCase):
    """客户端注册请求。"""

    async def test_defaults(self) -> None:
        """授权码客户端缺省带 `authorization_code` 与 `openid`。"""
        request = ClientCreateRequest(name="第三方应用")

        assert list(request.redirect_uris) == []
        assert list(request.grant_types) == ["authorization_code"]
        assert list(request.scopes) == ["openid"]
        assert list(request.ip_whitelist) == []
        assert request.public is False

    async def test_collections_are_independent(self) -> None:
        """两个实例的缺省集合互不共享（`default_factory` 语义）。"""
        first = ClientCreateRequest(name="a")
        second = ClientCreateRequest(name="b")

        first.scopes.add("profile")

        assert list(second.scopes) == ["openid"]

    async def test_name_bounds(self) -> None:
        """名称非空且不超过 128。"""
        assert ClientCreateRequest(name="a" * 128).name == "a" * 128
        with pytest.raises(ValidationError):
            ClientCreateRequest(name="")
        with pytest.raises(ValidationError):
            ClientCreateRequest(name="a" * 129)

    async def test_collection_type_enforced(self) -> None:
        """集合字段只接受数组（字符串会被拒，避免「逗号串」悄悄入库）。"""
        with pytest.raises(ValidationError):
            ClientCreateRequest(name="x", scopes="openid profile")  # pyright: ignore[reportArgumentType]  # 负向契约：非法入参形态


class TestClientItem(ServiceUnitCase):
    """列表 / 详情项（永不返回密钥与哈希）。"""

    async def test_defaults(self) -> None:
        """集合缺省为空，主键按字符串出。"""
        item = ClientItem(id=9, client_id="bms_abc", name="应用", status="enabled")

        assert list(item.redirect_uris) == []
        assert list(item.grant_types) == []
        assert list(item.scopes) == []
        assert list(item.ip_whitelist) == []
        assert item.model_dump(mode="json")["id"] == "9"

    async def test_secret_field_absent(self) -> None:
        """契约里没有 secret 字段（多传即拒）。"""
        with pytest.raises(ValidationError):
            ClientItem(id=1, client_id="c", name="n", status="enabled", client_secret="s")


class TestClientCreatedAndReset(ServiceUnitCase):
    """凭据响应（明文仅本次返回）。"""

    async def test_created_requires_secret(self) -> None:
        """创建响应必须带明文密钥（公共客户端为空串）。"""
        created = ClientCreated(client_id="bms_abc", client_secret="s3cret", name="应用", status="enabled")

        assert list(created.redirect_uris) == []
        assert created.client_secret == "s3cret"
        with pytest.raises(ValidationError):
            ClientCreated(client_id="bms_abc", name="应用", status="enabled")

    async def test_reset_requires_both(self) -> None:
        """重置响应只含标识与新明文。"""
        reset = ClientSecretReset(client_id="bms_abc", client_secret="new")

        assert reset.client_secret == "new"
        with pytest.raises(ValidationError):
            ClientSecretReset(client_id="bms_abc")

    async def test_status_request_requires_value(self) -> None:
        """启停请求状态必填。"""
        assert ClientStatusRequest(status="enabled").status == "enabled"
        with pytest.raises(ValidationError):
            ClientStatusRequest()


class TestClientUpdateAndVerifySchemas(ServiceUnitCase):
    """全量更新 / 撤销 / 只读能力契约模型（02_01）。"""

    async def test_update_request_requires_all_five_fields(self) -> None:
        """更新请求五项必填，缺一即拒（全量替换语义）。"""
        payload = {
            "name": "应用",
            "redirect_uris": ["https://app.test/cb"],
            "grant_types": ["authorization_code"],
            "scopes": ["openid"],
            "ip_whitelist": [],
        }
        request = ClientUpdateRequest(**payload)  # pyright: ignore[reportArgumentType]
        assert request.name == "应用"
        assert list(request.scopes) == ["openid"]
        for key in payload:
            missing = {k: v for k, v in payload.items() if k != key}
            with pytest.raises(ValidationError):
                ClientUpdateRequest(**missing)  # pyright: ignore[reportArgumentType]
        with pytest.raises(ValidationError):
            ClientUpdateRequest(**{**payload, "name": ""})  # pyright: ignore[reportArgumentType]

    async def test_token_revoked_and_verify_schemas(self) -> None:
        """撤销结果与能力校验模型：不含密钥字段，默认空配置。"""
        revoked = ClientTokenRevoked(
            client_id="bms_abc",
            revoked_at=datetime(2026, 12, 23, tzinfo=UTC),
            token_version=2,
        )
        assert revoked.token_version == 2
        verify_request = ClientVerifyRequest(client_id="bms_abc")
        assert verify_request.client_secret == ""
        result = ClientVerifyResult(
            found=False,
            verified=False,
            reason="not_found",
            client_id="bms_abc",
            tenant_id="1001",
        )
        assert list(result.grant_types) == []
        assert list(result.scopes) == []
        assert list(result.ip_whitelist) == []
        assert (result.status, result.version) == ("", 0)
        with pytest.raises(ValidationError):
            ClientVerifyResult(
                found=False,
                verified=False,
                reason="not_found",
                client_id="bms_abc",
                tenant_id="1001",
                client_secret="x",
            )


class TestOidcResponses(ServiceUnitCase):
    """标准 OAuth2 响应（无统一包装）。"""

    async def test_token_response_defaults(self) -> None:
        """令牌类型缺省 `Bearer`，scope 可空。"""
        response = TokenResponse(access_token="at", expires_in=300, id_token="idt")

        assert response.token_type == "Bearer"
        assert response.scope == ""

    async def test_token_response_requires_tokens(self) -> None:
        """访问令牌与 ID Token 必须同时给出（本期不发 refresh_token）。"""
        with pytest.raises(ValidationError):
            TokenResponse(expires_in=300, id_token="idt")
        with pytest.raises(ValidationError):
            TokenResponse(access_token="at", expires_in=300)

    async def test_userinfo_response(self) -> None:
        """`sub` 必填，名称字段可空。"""
        response = UserInfoResponse(sub="1001")

        assert response.preferred_username == ""
        assert response.name == ""
        assert list(response.model_dump(mode="json")) == ["sub", "preferred_username", "name"]
