"""认证与身份服务 schemas 层：OIDC Provider 与客户端管理契约。

- OIDC 端点（token / userinfo）为标准 JSON，响应体契约仅作类型提示与文档；
- 客户端管理接口走平台统一响应体（`ApiResponse`）。
"""

from datetime import datetime
from typing import Annotated

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.base import CONTRACT_COLLECTION, CONTRACT_STABLE_LIST, BaseSchema, SnowflakeIdStr


class ClientCreateRequest(BaseSchema):
    """客户端注册请求。"""

    name: str = Field(min_length=1, max_length=128, description="应用名称")
    redirect_uris: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="回调地址白名单（精确匹配）"
    )
    grant_types: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableList(["authorization_code"]),
        description="授权类型（client_credentials/authorization_code）",
    )
    scopes: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableList(["openid"]), description="允许申请的 scope 集合"
    )
    ip_whitelist: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="来源 IP / CIDR 白名单（开放接口阶段十用）"
    )
    public: bool = Field(default=False, description="是否公共客户端（不生成 secret；授权码流程强制 PKCE）")


class ClientItem(BaseSchema):
    """客户端列表 / 详情项（永不包含 secret 与哈希）。"""

    id: SnowflakeIdStr = Field(description="主键")
    client_id: str = Field(description="客户端标识")
    name: str = Field(description="应用名称")
    redirect_uris: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="回调地址白名单"
    )
    grant_types: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="授权类型"
    )
    scopes: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="scope 集合"
    )
    ip_whitelist: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="IP / CIDR 白名单"
    )
    status: str = Field(description="状态（enabled/disabled）")


class ClientCreated(BaseSchema):
    """客户端创建 / 重置凭据响应（`client_secret` 仅本次明文返回）。"""

    client_id: str = Field(description="客户端标识")
    client_secret: str = Field(description="客户端密钥明文（仅本次返回；请妥善保存）")
    name: str = Field(description="应用名称")
    redirect_uris: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="回调地址白名单"
    )
    grant_types: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="授权类型"
    )
    scopes: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="scope 集合"
    )
    ip_whitelist: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="IP / CIDR 白名单"
    )
    status: str = Field(description="状态")


class ClientStatusRequest(BaseSchema):
    """客户端启停请求。"""

    status: str = Field(description="目标状态（enabled/disabled）")


class ClientSecretReset(BaseSchema):
    """客户端密钥重置响应（新明文仅本次返回）。"""

    client_id: str = Field(description="客户端标识")
    client_secret: str = Field(description="新密钥明文（仅本次返回；旧密钥即时失效）")


class ClientUpdateRequest(BaseSchema):
    """客户端全量更新请求（PUT 替换五项配置字段）。"""

    name: str = Field(min_length=1, max_length=128, description="应用名称")
    redirect_uris: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        description="回调地址白名单（精确匹配）"
    )
    grant_types: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        description="授权类型（client_credentials/authorization_code）"
    )
    scopes: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(description="允许申请的 scope 集合")
    ip_whitelist: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        description="来源 IP / CIDR 白名单（空数组表示不限制）"
    )


class ClientTokenRevoked(BaseSchema):
    """客户端全部访问令牌撤销响应（不含密钥明文与哈希）。"""

    client_id: str = Field(description="客户端标识")
    revoked_at: datetime = Field(description="撤销时间（UTC）")
    token_version: int = Field(ge=0, description="递增后的客户端令牌版本（既有令牌版本小于该值即失效）")


class ClientVerifyRequest(BaseSchema):
    """身份只读能力：客户端凭证校验与配置读取请求。"""

    client_id: str = Field(min_length=1, max_length=64, description="客户端标识（业务标识 bms_...）")
    client_secret: str = Field(default="", description="客户端密钥（仅经请求体传递；公共客户端 / 无密钥时为空串）")


class ClientVerifyResult(BaseSchema):
    """身份只读能力：客户端凭证校验与配置读取结果（不含密钥明文与哈希）。"""

    found: bool = Field(description="租户内是否存在该客户端（软删不可见）")
    verified: bool = Field(description="凭证与状态是否通过校验（仅 reason=ok 时为 true）")
    reason: str = Field(description="校验结论（ok / not_found / invalid_credentials / disabled / public_client）")
    client_id: str = Field(description="回显请求客户端标识")
    tenant_id: str = Field(description="生效租户主键（雪花 id 十进制字符串）")
    grant_types: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="授权类型（未找到为空列表）"
    )
    scopes: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="已授予 scope 集合（未找到为空列表）"
    )
    ip_whitelist: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="IP / CIDR 白名单（未找到为空列表）"
    )
    status: str = Field(default="", description="状态（enabled / disabled；未找到为空串）")
    version: int = Field(default=0, description="客户端配置版本（sys_client.version；未找到为 0）")


class ClientConfigRequest(BaseSchema):
    """身份只读能力：客户端配置读取请求（按 `client_id`，不含密钥）。"""

    client_id: str = Field(min_length=1, max_length=64, description="客户端标识（业务标识 bms_...）")


class ClientConfigResult(BaseSchema):
    """身份只读能力：客户端配置读取结果（不含密钥明文与哈希）。"""

    found: bool = Field(description="租户内是否存在该客户端（软删不可见）")
    client_id: str = Field(description="回显请求客户端标识")
    tenant_id: str = Field(description="生效租户主键（雪花 id 十进制字符串）")
    grant_types: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="授权类型（未找到为空列表）"
    )
    scopes: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="已授予 scope 集合（未找到为空列表）"
    )
    ip_whitelist: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="IP / CIDR 白名单（未找到为空列表）"
    )
    status: str = Field(default="", description="状态（enabled / disabled；未找到为空串）")
    version: int = Field(default=0, ge=0, description="客户端配置版本（sys_client.version；未找到为 0）")


class TokenGrantResponse(BaseSchema):
    """开放接口令牌端点成功响应（标准 OAuth2 顶层 JSON，非统一响应壳）。"""

    access_token: str = Field(description="访问令牌（JWT 紧凑串）")
    token_type: str = Field(default="Bearer", description="令牌类型")
    expires_in: int = Field(ge=0, description="有效期（秒）")
    scope: str = Field(default="", description="生效 scope（空格分隔；空集为空串）")


class TokenResponse(BaseSchema):
    """OIDC 令牌响应（标准 OAuth2；本期无 `refresh_token`）。"""

    access_token: str = Field(description="IdP access token（供 /userinfo）")
    token_type: str = Field(default="Bearer", description="令牌类型")
    expires_in: int = Field(description="access token 有效期（秒）")
    id_token: str = Field(description="ID Token（JWT）")
    scope: str = Field(default="", description="生效 scope（空格分隔）")


class UserInfoResponse(BaseSchema):
    """OIDC userinfo 响应（标准字段；本期不含 email）。"""

    sub: str = Field(description="用户主体（BMS 用户 id）")
    preferred_username: str = Field(default="", description="偏好用户名")
    name: str = Field(default="", description="显示名")
