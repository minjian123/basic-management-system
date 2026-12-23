"""开放接口服务：身份只读能力客户端（客户端凭证校验与配置读取）。

- 取用一律经 `resolve_capability(<能力名>)` + `build_capability_request(...)`，不手写服务标识 / 路径；
- 失败语义 **fail-closed**：能力未声明 / 调用异常 / 非 200 / 响应壳 `code != 0` / 响应契约非法，
  统一抛 `ServiceUnavailableError`（10007/503），绝不返回放行结果；
- 不缓存校验结果（能力响应带 `version` 供后续令牌 / 调用校验按版本缓存）；
- 不记录密钥明文（请求体仅透传给身份服务能力端点）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import cast

from bms_core.collaboration.request import build_capability_request
from bms_core.collaboration.resolver import resolve_capability
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.core.objects import BaseFrameworkObject, BaseValueObject
from bms_core.db.tenant import current_tenant_id_str
from bms_core.servicecall.base import BaseServiceClient
from bms_open.capabilities import CAPABILITY_IDENTITY_CLIENT_VERIFY

__all__ = ["ClientVerification", "OpenClientVerifier"]


def _empty_frozen_list() -> ConcurrentStableFrozenList[str]:
    """构造空不可变字符串列表默认值。"""
    return ConcurrentStableFrozenList()


@dataclass(frozen=True)
class ClientVerification(BaseValueObject):
    """客户端凭证校验与配置读取结果（来自身份服务能力，不含密钥明文与哈希）。"""

    found: bool
    """租户内是否存在该客户端。"""

    verified: bool
    """凭证与状态是否通过校验（仅 reason=ok 时为 true）。"""

    reason: str
    """校验结论（ok / not_found / invalid_credentials / disabled / public_client）。"""

    client_id: str
    """客户端标识。"""

    tenant_id: str
    """生效租户主键（雪花 id 十进制字符串）。"""

    grant_types: ConcurrentStableFrozenList[str] = field(default_factory=_empty_frozen_list)
    """授权类型。"""

    scopes: ConcurrentStableFrozenList[str] = field(default_factory=_empty_frozen_list)
    """已授予 scope 集合。"""

    ip_whitelist: ConcurrentStableFrozenList[str] = field(default_factory=_empty_frozen_list)
    """IP / CIDR 白名单。"""

    status: str = ""
    """状态（enabled / disabled；未找到为空串）。"""

    version: int = 0
    """客户端配置版本（sys_client.version；未找到为 0）。"""


class OpenClientVerifier(BaseFrameworkObject):
    """身份只读能力客户端：校验客户端凭证与状态并取回配置。"""

    def __init__(self, *, client: BaseServiceClient) -> None:
        """初始化。

        Args:
            client: 服务间同步调用客户端（附服务令牌，`aud=service`）。
        """
        self._client = client

    async def verify(self, *, client_id: str, client_secret: str) -> ClientVerification:
        """调用身份服务能力校验客户端凭证与状态。

        Args:
            client_id: 客户端标识。
            client_secret: 客户端密钥（仅经请求体传递）。

        Returns:
            ClientVerification: 结构化校验结果。

        Raises:
            ServiceUnavailableError: 能力取用 / 调用 / 响应契约失败（10007/503，fail-closed）。
        """
        body: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        body.set("client_id", client_id)
        body.set("client_secret", client_secret)
        data = await self._call(ConcurrentStableFrozenDict(body))
        return _parse_verification(data)

    async def _call(
        self,
        body: ConcurrentStableFrozenDict[str, object],
    ) -> ConcurrentStableFrozenDict[str, object]:
        """按能力名发起调用并校验统一响应外壳，返回 `data` 映射。

        Args:
            body: JSON 请求体。

        Returns:
            ConcurrentStableFrozenDict[str, object]: 统一响应 `data` 映射（不可变）。

        Raises:
            ServiceUnavailableError: 能力取用 / 调用 / 响应契约失败（10007/503）。
        """
        try:
            endpoint = resolve_capability(CAPABILITY_IDENTITY_CLIENT_VERIFY)
            request = build_capability_request(
                endpoint,
                method="POST",
                json_body=body,
                tenant_id=current_tenant_id_str(),
            )
            response = await self._client.call(request)
        except Exception as exc:
            raise ServiceUnavailableError(f"身份服务客户端校验能力不可用：{CAPABILITY_IDENTITY_CLIENT_VERIFY}") from exc
        if response.status_code != 200:
            raise ServiceUnavailableError(
                f"身份服务客户端校验能力返回非 200：{CAPABILITY_IDENTITY_CLIENT_VERIFY}（{response.status_code}）"
            )
        payload = response.payload()
        if not isinstance(payload, Mapping):
            raise ServiceUnavailableError("身份服务客户端校验能力响应体非法")
        envelope = cast("Mapping[str, object]", payload)
        if envelope.get("code") != 0:
            raise ServiceUnavailableError("身份服务客户端校验能力业务失败")
        data = envelope.get("data")
        if not isinstance(data, Mapping):
            raise ServiceUnavailableError("身份服务客户端校验能力响应 data 非法")
        return ConcurrentStableFrozenDict(cast("Mapping[str, object]", data))


def _parse_verification(data: ConcurrentStableFrozenDict[str, object]) -> ClientVerification:
    """解析能力响应 `data`（严格类型校验，非法即 fail-closed）。

    Args:
        data: 统一响应 `data` 映射。

    Returns:
        ClientVerification: 解析后的校验结果。

    Raises:
        ServiceUnavailableError: 字段类型 / 形态非法（10007/503）。
    """
    found = _require_bool(data, "found")
    verified = _require_bool(data, "verified")
    reason = _require_str(data, "reason")
    client_id = _require_str(data, "client_id")
    tenant_id = _require_str(data, "tenant_id")
    status = _require_str(data, "status")
    version = _require_int(data, "version")
    grant_types = _require_str_list(data, "grant_types")
    scopes = _require_str_list(data, "scopes")
    ip_whitelist = _require_str_list(data, "ip_whitelist")
    return ClientVerification(
        found=found,
        verified=verified,
        reason=reason,
        client_id=client_id,
        tenant_id=tenant_id,
        grant_types=grant_types,
        scopes=scopes,
        ip_whitelist=ip_whitelist,
        status=status,
        version=version,
    )


def _require_bool(data: ConcurrentStableFrozenDict[str, object], key: str) -> bool:
    """取布尔字段（缺失 / 非布尔即拒）。

    Args:
        data: 响应 `data` 映射。
        key: 字段名。

    Returns:
        bool: 字段值。

    Raises:
        ServiceUnavailableError: 字段缺失或类型非法。
    """
    value = data.get(key)
    if not isinstance(value, bool):
        raise ServiceUnavailableError(f"身份服务客户端校验能力响应字段非法：{key}")
    return value


def _require_str(data: ConcurrentStableFrozenDict[str, object], key: str) -> str:
    """取字符串字段（缺失 / 非字符串即拒）。

    Args:
        data: 响应 `data` 映射。
        key: 字段名。

    Returns:
        str: 字段值。

    Raises:
        ServiceUnavailableError: 字段缺失或类型非法。
    """
    value = data.get(key)
    if not isinstance(value, str):
        raise ServiceUnavailableError(f"身份服务客户端校验能力响应字段非法：{key}")
    return value


def _require_int(data: ConcurrentStableFrozenDict[str, object], key: str) -> int:
    """取整数字段（缺失 / 非整数 / 布尔即拒）。

    Args:
        data: 响应 `data` 映射。
        key: 字段名。

    Returns:
        int: 字段值。

    Raises:
        ServiceUnavailableError: 字段缺失或类型非法。
    """
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ServiceUnavailableError(f"身份服务客户端校验能力响应字段非法：{key}")
    return value


def _require_str_list(data: ConcurrentStableFrozenDict[str, object], key: str) -> ConcurrentStableFrozenList[str]:
    """取字符串列表字段（缺失 / 非列表 / 含非字符串即拒）。

    Args:
        data: 响应 `data` 映射。
        key: 字段名。

    Returns:
        ConcurrentStableFrozenList[str]: 不可变字符串列表。

    Raises:
        ServiceUnavailableError: 字段缺失或元素类型非法。
    """
    value = data.get(key)
    if not isinstance(value, list | tuple):
        raise ServiceUnavailableError(f"身份服务客户端校验能力响应字段非法：{key}")
    items = ConcurrentStableList[str]()
    for item in cast("list[object] | tuple[object, ...]", value):
        if not isinstance(item, str):
            raise ServiceUnavailableError(f"身份服务客户端校验能力响应字段元素非法：{key}")
        items.add(item)
    return ConcurrentStableFrozenList(items)
